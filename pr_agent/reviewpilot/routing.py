"""Bounded escalation after the ordinary checks. The model never invents evidence or a blocking verdict."""

import hashlib
import json
import re
from pathlib import PurePosixPath

from pr_agent.config_loader import get_settings
from pr_agent.reviewpilot import deepseek
from pr_agent.reviewpilot.evidence.agent import _confirm, investigate
from pr_agent.reviewpilot.evidence.dispute import CALL, CONTROL, PROSE, SIGNATURE, Packet, bind
from pr_agent.reviewpilot.evidence.native import _changed_lines, _config_target, _test_targets
from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools, readable
from pr_agent.reviewpilot.preflight import INJECTION, preflight
from pr_agent.reviewpilot.runtime import Meter, Stop

PRO = "deepseek-v4-pro"


def dispute_model(route):
    return PRO if route == "pro" else deepseek.DEFAULT_MODEL


def dispute_limits(route):
    return deepseek.MANUAL_LIMITS if route == "pro" else deepseek.DISPUTE_LIMITS


def _batch_key(snapshot, task):
    if task["rule"] != "critical_config":
        return None
    path = task["paths"][0]
    if not readable(path) or path not in snapshot.patches:
        return None
    changes = [(side, text) for side, _, text in _changed_lines(snapshot, path)]
    if not 1 <= len(changes) <= 8:
        return None
    # Only normalize indentation for an isolated workflow action pin, never for general YAML.
    if path.startswith(".github/workflows/") and all(
        re.fullmatch(r"\s*-?\s*uses:\s*[\w./-]+@[\w.-]+\s*", text) for _, text in changes
    ):
        return "action", tuple((side, text.strip()) for side, text in changes)
    return PurePosixPath(path).name, tuple(changes)


async def _verify_peer(snapshot, run_id, signal, model, parent, leader):
    """Reuse the decision to check one config line. Re-read and bind the peer independently."""
    record = await investigate(snapshot, run_id, signal, model, parent, "disabled")
    record["batch_from"] = leader["id"]
    meter = Meter(deepseek.TASK_LIMITS, parent)
    try:
        args = _config_target(snapshot, signal["paths"][0])
        tools = ReadOnlyTools(snapshot)
        meter.reserve(tool_calls=1)
        read = tools.call("read_file", args)
        record["trace"].append(dict(tool="read_file", origin="verifier", args=args, read_id=read["read_id"]))
        cite = tools.verify(read)
        original = leader["citations"][0]
        if cite["side"] != original["side"] or cite["excerpt"].strip() != original["excerpt"].strip():
            raise Stop("insufficient_evidence")
        record.update(verdict="supported", citations=[cite], stop_reason="complete")
    except Stop as exc:
        record["stop_reason"] = str(exc)
    except (ValueError, KeyError):
        record["stop_reason"] = "read_error"
    record["usage"] = meter.export()
    return record


async def _revalidate(snapshot, run_id, signal, model, parent, previous, changed):
    """Re-read an unchanged proof at the new head. A cached quotation is never itself evidence."""
    if not previous or set(signal["paths"]) & set(changed):
        return None
    ids = {s["id"] for s in previous["signals"] if s["rule"] == signal["rule"] and s["paths"] == signal["paths"]}
    old = next((e for e in previous["evidence"] if e["signal_id"] in ids and e["verdict"] == "supported"), None)
    if not old:
        return None
    record = await investigate(snapshot, run_id, signal, model, parent, "disabled")
    if old["claim"] != record["claim"]:
        return None
    cite = old["citations"][0]
    args = {k: cite[k] for k in ("path", "side", "start_line", "end_line")}
    if (args["side"], args["path"]) not in snapshot.contents or args["path"] in changed:
        return None
    if signal["rule"] == "test_claim" and args not in _test_targets(snapshot):
        return None
    if signal["rule"] == "critical_config":
        try:
            if args != _config_target(snapshot, args["path"]):
                return None
        except Stop:
            return None
    meter, tools = Meter(deepseek.TASK_LIMITS, parent), ReadOnlyTools(snapshot)
    try:
        meter.reserve(tool_calls=1)
        read = tools.call("read_file", args)
        record["trace"].append(dict(tool="read_file", origin="verifier", args=args, read_id=read["read_id"]))
        current = tools.verify(read)
        if current["blob_sha"] != cite["blob_sha"] or current["excerpt"] != cite["excerpt"]:
            raise Stop("invalid_reference")
        if signal["rule"] == "new_nested_lockfile":
            package = str(PurePosixPath(signal["paths"][0]).parent)
            current = _confirm(snapshot, tools, read, package, meter, record["trace"])
        record.update(verdict="supported", citations=[current], stop_reason="complete",
                      revalidated_from=previous["snapshot"]["head_sha"])
    except Stop as exc:
        record["stop_reason"] = str(exc)
    except (ValueError, KeyError):
        record["stop_reason"] = "invalid_reference"
    record["usage"] = meter.export()
    return record


async def investigate_tasks(snapshot, run_id, signals, model, meter, block, warnings, *, previous=None, changed=()):
    tasks = [s for s in signals if s["request_evidence"]]
    order = {"new_nested_lockfile": 0, "test_claim": 1, "critical_config": 2}
    records, leaders = [], {}
    attempts = 0
    for signal in sorted(tasks, key=lambda s: order.get(s["rule"], 3)):
        key = _batch_key(snapshot, signal) if model in deepseek.MODELS and not block else None
        record = await _revalidate(snapshot, run_id, signal, model, meter, previous, changed) if not block else None
        if record is not None:
            if key and record["verdict"] == "supported":
                leaders[key] = record
        elif key in leaders:
            record = await _verify_peer(snapshot, run_id, signal, model, meter, leaders[key])
        else:
            stop = "policy_block" if block else "disabled" if not model else "budget" if attempts >= 3 else None
            record = await investigate(snapshot, run_id, signal, model, meter, stop)
            attempts += 1
            if key and record["verdict"] == "supported":
                leaders[key] = record
        records.append(record)
        if record["verdict"] == "unverified":
            warnings.append(f"{signal['id']} 证据未核实：{record['stop_reason']}")
    return records


def _candidate(signals, evidence, groups, files, snapshot, *, focus_path=None):
    by_signal = {s["id"]: s for s in signals}
    for ev in evidence:
        signal = by_signal[ev["signal_id"]]
        if focus_path is not None and focus_path not in signal["paths"]:
            continue
        if ev["verdict"] != "supported":
            continue
        if signal["rule"] == "new_nested_lockfile":
            return "workspace_lock_conflict", signal["paths"], ev
        if signal["rule"] == "critical_config" and re.search(
            r"(?i)permissions:|write-all|id-token:|pull_request_target|privileged:", ev["citations"][0]["excerpt"]
        ):
            return "privileged_config", signal["paths"], ev
    # A broad edit must have a real exception. Prioritize a changed production signature over
    # a coincidental formatting difference, independent of filename and repository.
    candidates = []
    source = {f["path"] for f in files if f["role"] == "source"}
    for group in groups:
        if not group["samples"] or not group["exceptions"]:
            continue
        sample = group["samples"][0]

        def changes(path):
            return [(side, line.strip()) for side, _, line in _changed_lines(snapshot, path) if line.strip()]

        expected = changes(sample)
        for path in group["exceptions"]:
            if focus_path is not None and path != focus_path:
                continue
            edits = changes(path)
            if edits == expected:
                continue
            signature = path in source and any(SIGNATURE.search(t) for side, t in edits
                                               if side == "head" and (side, t) not in expected)
            if signature or len(files) >= 20:
                candidates.append((0 if signature else 1, sample, path))
    if candidates:
        _, sample, path = min(candidates, key=lambda entry: entry[0])
        return "bulk_outlier", [sample, path], None

    missing = any(s["rule"] == "no_test_file" for s in signals)
    disputed = any(by_signal[e["signal_id"]]["rule"] == "test_claim" and e["verdict"] == "unverified"
                   for e in evidence)
    if missing and disputed:
        for item in files:
            path = item["path"]
            if focus_path is not None and path != focus_path:
                continue
            if path not in source or item["scope"] != "core" or item["method"] != "inspect":
                continue
            edits = list(_changed_lines(snapshot, path))
            moved_calls = {text.strip() for side, _, text in edits if side == "merge_base" and CALL.match(text)}
            if any(CONTROL.search(text) or (side == "head" and text.strip() in moved_calls)
                   for side, _, text in edits):
                return "test_gap", [path], None
    return None


async def arbitrate(snapshot, model, route, signals, evidence, groups, files, meter, *, previous=None):
    result = dict(policy=route, status="not_needed", paths=[], evidence_ids=[])
    if model != deepseek.DEFAULT_MODEL or route != "auto":
        return {**result, "status": "disabled"}
    selected = _candidate(signals, evidence, groups, files, snapshot)
    if not selected:
        return result
    return await _assess(snapshot, selected, route, meter, previous)


async def manual_review(snapshot, plan, path):
    """One opt-in, independently billed opinion. Never run planning or change a human decision."""
    from pr_agent.reviewpilot.store import _check_input

    item = _check_input(snapshot, plan).get(path)
    if (item is None or not readable(path) or not readable(item.get("previous_path", path))
            or not snapshot.patches.get(path) or item["acquisition"] != "complete"):
        raise ValueError("Unsupported review path")
    _, signals = preflight(snapshot)
    if any(s["rule"] == "instruction_like_text" for s in signals):
        raise ValueError("Untrusted snapshot")
    meter = Meter(dispute_limits("pro"))
    selected = _candidate(plan["signals"], plan["evidence"], plan["groups"], plan["files"], snapshot,
                          focus_path=path)
    if not selected or selected[1][-1] != path:
        selected = ("manual_file", [path], None)
    hints = plan.get("compression", {}).get("change_index", {}).get(path, {})
    dispute = await _assess(snapshot, selected, "pro", meter, None, hints=hints)
    return dict(dispute=dispute, ledger=[dict(stage="arbitrate", model=PRO, usage=meter.export())])


async def _assess(snapshot, selected, route, meter, previous, *, hints=None):
    result = dict(policy=route)
    reason, paths, ev = selected
    result.update(reason=reason, paths=paths, evidence_ids=[ev["id"]] if ev else [], status="unverified",
                  trace=[], citations=[], scope="captured_files_only")
    packet = Packet(snapshot, meter, result["trace"])
    result["limitations"] = packet.limits
    try:
        data = packet.collect(reason, paths, ev, hints=hints)
        if INJECTION.search(deepseek.encode(data)):
            raise Stop("policy_block")
        # A fresh read of every dependency must yield the same context before reusing a second opinion.
        key = {**data, "reads": [{k: v for k, v in r.items() if k != "commit_sha"} for r in data["reads"]]}
        result["packet_sha256"] = hashlib.sha256(deepseek.encode(key).encode()).hexdigest()
        prior_routing = (previous or {}).get("routing", {})
        prior = prior_routing.get("dispute", {})
        if any(row["stage"] == "arbitrate" and row["model"] != dispute_model(route)
               for row in prior_routing.get("ledger", [])):
            prior = {}
        if (prior.get("packet_sha256") == result["packet_sha256"] and prior.get("status") in ("check", "informational")
                and prior.get("paths") == paths):
            raw = {k: prior[k] for k in ("focus", "risk", "read_ids", *PROSE)}
            judgment = bind(json.dumps(dict(raw, judgment=prior["status"])), packet)
            return dict(result, **judgment, stop_reason="complete", revalidated_from=previous["snapshot"]["head_sha"])
        answer = await deepseek.chat(
            dispute_model(route), [dict(role="system", content=get_settings().reviewpilot.dispute),
                  dict(role="user", content=deepseek.encode(data))], meter,
            output=meter.limits["output_tokens"], reasoning=True,
        )
        judgment = bind(answer["content"], packet)
        meter.accept()
        result.update(**judgment, stop_reason="complete")
    except Stop as exc:
        result["stop_reason"] = str(exc)
    except (TypeError, KeyError, ValueError, RecursionError):
        result["stop_reason"] = "model_error"
    return result
