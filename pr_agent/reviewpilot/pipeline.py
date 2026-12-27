"""The CLI and future workbench share a single, read-only analysis pipeline."""

import asyncio
import hashlib
import json
import uuid
from pathlib import Path

from git import Repo
from jsonschema import Draft202012Validator

from pr_agent.reviewpilot import deepseek
from pr_agent.reviewpilot.behavior import investigate_behavior
from pr_agent.reviewpilot.calibration import calibrate
from pr_agent.reviewpilot.compression import plan_representatives
from pr_agent.reviewpilot.narrative import describe
from pr_agent.reviewpilot.patterns import organize_patterns
from pr_agent.reviewpilot.planner import groups_for, plan_scope
from pr_agent.reviewpilot.preflight import preflight
from pr_agent.reviewpilot.routing import arbitrate, dispute_limits, dispute_model, investigate_tasks
from pr_agent.reviewpilot.runtime import AGENT_LIMITS, PLAN_LIMITS, Meter, total_usage
from pr_agent.reviewpilot.snapshot import load_snapshot

# M1 runs in a source checkout. A released wheel will require the schema and a stamped revision.
ROOT = Path(__file__).resolve().parents[2]


def source_fingerprint():
    """Disambiguate development runs that share a Git HEAD but use different worktree edits."""
    root = ROOT / "pr_agent"
    paths = [*root.joinpath("reviewpilot").rglob("*.py"), root / "commands/review_plan.py",
             root / "settings/reviewpilot_prompts.toml", root / "cli.py",
             ROOT / "design/contracts/reviewpilot.v1.schema.json"]
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda p: p.as_posix()):
        digest.update(path.relative_to(ROOT).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def validate_plan(plan):
    schema = json.loads((ROOT / "design/contracts/reviewpilot.v1.schema.json").read_text(encoding="utf-8"))
    if not Draft202012Validator(schema).is_valid(plan):
        raise ValueError("Plan does not satisfy the v1 contract")
    files = {f["path"] for f in plan["files"]}
    grouped = [path for group in plan["groups"] for path in group["paths"]]
    if (len(files) != plan["expected_files"] or len(plan["files"]) != len(files)
            or len(grouped) != len(files) or files != set(grouped)):
        raise ValueError("Plan has missing or duplicated files")
    methods = {f["path"]: f["method"] for f in plan["files"]}
    for group in plan["groups"]:
        pinned = group["samples"] + group["exceptions"]
        if (len(pinned) != len(set(pinned)) or not set(pinned).issubset(group["paths"])
                or any(methods[p] != "inspect" for p in pinned)
                or (not group["samples"] and any(methods[p] == "sample" for p in group["paths"]))):
            raise ValueError("Invalid review sample or exception")
    signals = {s["id"] for s in plan["signals"] if s["request_evidence"]}
    if len(plan["evidence"]) != len(signals) or {e["signal_id"] for e in plan["evidence"]} != signals:
        raise ValueError("Missing evidence outcome")
    supported = {ev["id"] for ev in plan["evidence"] if ev["verdict"] == "supported"}
    for comment in plan.get("draft", []):
        if not set(comment["paths"]) <= files or not set(comment["evidence_ids"]) <= supported:
            raise ValueError("Unsupported reference in draft")
    for ev in plan["evidence"]:
        if ev["run_id"] != plan["run_id"] or ev["snapshot"] != plan["snapshot"]:
            raise ValueError("Evidence belongs to a different run")
        if "batch_from" in ev and (ev["batch_from"] not in supported or ev["batch_from"] == ev["id"]
                                   or ev["usage"]["model_calls"]):
            raise ValueError("Invalid evidence reuse")
    if "routing" in plan:
        ledger = plan["routing"]["ledger"]
        if [r["stage"] for r in ledger] != ["plan", "investigate", "arbitrate"]:
            raise ValueError("Invalid inference stages")
        for field in ("model_calls", "tool_calls", "input_tokens", "output_tokens"):
            if plan["usage"][field] != sum(row["usage"][field] for row in ledger):
                raise ValueError("Inconsistent model ledger")
        dispute = plan["routing"]["dispute"]
        if not set(dispute["paths"]) <= files or not set(dispute["evidence_ids"]) <= supported:
            raise ValueError("Unbound arbitration")
        if len(dispute.get("trace", [])) != ledger[-1]["usage"]["tool_calls"]:
            raise ValueError("Incomplete arbitration trace")
        if "trace" in dispute:
            cites = dispute["citations"]
            reads = {step["read_id"] for step in dispute["trace"] if step["tool"] == "read_file"}
            if (dispute.get("read_ids", []) != [c["read_id"] for c in cites]
                    or any(c["read_id"] not in reads or c["commit_sha"] != plan["snapshot"][c["side"] + "_sha"]
                           for c in cites) or (dispute["status"] in ("check", "informational") and not cites)):
                raise ValueError("Unverified arbitration evidence")
        stats = plan["compression"]
        if "incremental" in stats:
            inc = stats["incremental"]
            cached = set(stats["reused"])
            if (cached != set(inc["origins"]) or not set(inc["submitted_files"]) <= files
                    or set(inc["submitted_files"]) & cached
                    or any(f["path"] in cached and (f["analysis"] != "not_run" or f["model_input"] != "none")
                           for f in plan["files"])):
                raise ValueError("Inconsistent incremental coverage")
        if not (set(stats["reused"]) | set(stats["representatives"]) |
                set(stats["representatives"].values())) <= files:
            raise ValueError("Unknown compression path")
    if "iteration" in plan:
        it = plan["iteration"]
        if (any(it[k] != plan["snapshot"][k] for k in ("repo", "pr", "head_sha"))
                or {s["path"] for s in it["states"]} != files or len(it["states"]) != len(files)
                or it["run_id"] != plan["run_id"]
                or any(s["snapshot"] != plan["snapshot"] or s["run_id"] != plan["run_id"]
                       or not set(s["evidence_ids"]) <= {ev["id"] for ev in plan["evidence"]} for s in it["states"])):
            raise ValueError("State belongs to another version")
        for request in it["requests"]:
            if request["checked_head"] != it["head_sha"] or any(
                c["commit_sha"] != it["head_sha"] or c["side"] != "head" for c in request["citations"]
            ):
                raise ValueError("Stale rework evidence")
            if request["status"] == "resolved" and not request["citations"] and not request.get("inventory_proof"):
                raise ValueError("Missing rework evidence")


async def build_plan(directory: str, model: str | None = None, *, route="auto", db=None, decisions=None,
                     progress=None, full_replan=False) -> dict:
    def report(stage):
        if progress:
            progress(stage)

    if route not in {"auto", "single"}:
        raise ValueError("Invalid routing policy")
    if decisions is not None and db is None:
        raise ValueError("Review decisions require a database")
    cloud = model in deepseek.MODELS
    if model:
        deepseek.validate_model(model)
    report("validate")
    snapshot = await asyncio.to_thread(load_snapshot, directory)
    store, previous, previous_iteration = None, None, None
    if db is not None:
        from pr_agent.reviewpilot.store import ReviewStore

        store = ReviewStore(db)
        previous_iteration = store.latest(snapshot.identity["repo"], snapshot.identity["pr"])
        previous = store.last_plan(snapshot.identity["repo"], snapshot.identity["pr"])
        if decisions is not None and decisions.get("head_sha") != snapshot.identity["head_sha"]:
            raise ValueError("Decisions belong to another commit")
    report("preflight")
    files, signals = preflight(snapshot)
    warnings = list(snapshot.warnings)
    engine = source_fingerprint()
    plan_meter = Meter(deepseek.PLAN_LIMITS if cloud else PLAN_LIMITS)
    stats = dict(representatives={}, reused=[], repeated_diff_bytes_omitted=0,
                 total_diff_bytes=sum(len(p.encode()) for p in snapshot.patches.values()))
    groups = None
    policy_block = any(s["rule"] == "instruction_like_text" for s in signals)
    report("compress")
    if policy_block:
        warnings.append("检测到可疑指令。保留静态事实，本次停用模型。")
    elif cloud:
        groups, stats = await plan_representatives(snapshot, files, model, plan_meter, warnings, previous, engine,
                                                   previous_iteration=previous_iteration, full_replan=full_replan)
    elif model:
        await plan_scope(snapshot, files, model, plan_meter, warnings)
    else:
        warnings.append("仅执行确定性规则，范围归属和取证结论未核实。")

    run_id = uuid.uuid4().hex
    if groups is None:
        groups = organize_patterns(snapshot, files, groups_for(files))
    plan_usage = plan_meter.export()
    report("investigate")
    agent_meter = Meter(deepseek.AGENT_LIMITS if cloud else AGENT_LIMITS)
    inc = stats.get("incremental", {})
    history = previous if inc.get("mode") == "incremental" else None
    evidence = await investigate_tasks(snapshot, run_id, signals, model, agent_meter, policy_block, warnings,
                                       previous=history, changed=inc.get("changed_paths", []))
    await investigate_behavior(snapshot, run_id, signals, files, evidence, model, agent_meter,
                               policy_block, warnings, previous=history)
    agent_usage = agent_meter.export()
    active = bool(model and (plan_meter.valid_answers or stats["reused"]))
    pro_meter = Meter(dispute_limits(route))
    dispute = await arbitrate(snapshot, model if active else None, route, signals, evidence, groups, files, pro_meter,
                              previous=history)
    report("verify")
    ledger = [dict(stage="plan", model=model, usage=plan_usage),
              dict(stage="investigate", model=model, usage=agent_usage),
              dict(stage="arbitrate", model=dispute_model(route), usage=pro_meter.export())]
    if dispute["status"] == "unverified":
        warnings.append("升级核验未确认：" + dispute["stop_reason"])
    with Repo(ROOT) as repo:
        revision = repo.head.commit.hexsha
    result = dict(
        kind="ReviewPlan", schema_version="1.0", run_id=run_id, snapshot=snapshot.identity,
        mode="replay" if active else "rules_only", engine_sha=revision, policy_version="v2",
        engine_source_sha256=engine, routing=dict(dispute=dispute, ledger=ledger), compression=stats,
        expected_files=snapshot.expected_files, inventory="complete",
        files=files, groups=groups, signals=signals, evidence=evidence,
        warnings=list(dict.fromkeys(warnings)), agent_limits=agent_meter.limits,
        usage=total_usage(plan_meter, agent_meter, pro_meter),
    )
    if model:
        result["model_id"] = model
    result["readiness"] = calibrate(result, active=active)
    result["review_summary"], result["draft"] = describe(result, snapshot)
    validate_plan(result)
    report("reconcile")
    if store is not None:
        revision = previous_iteration["revision"] if previous_iteration else 0
        if store.path == ":memory:":
            iteration = store.record(snapshot, result, decisions, expected_revision=revision)
        else:
            iteration = await asyncio.to_thread(store.record, snapshot, result, decisions, expected_revision=revision)
        return with_iteration(result, iteration)
    return result


def with_iteration(plan, iteration):
    outstanding = any(s["status"] in {"stale", "needs_evidence"} for s in iteration["states"])
    outstanding |= any(r["status"] != "resolved" for r in iteration["requests"])
    gate = "needs_context" if plan["readiness"] == "ready" and outstanding else plan["readiness"]
    result = dict(plan, iteration=iteration, review_gate=gate)
    validate_plan(result)
    return result
