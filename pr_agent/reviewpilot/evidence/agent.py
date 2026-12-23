"""Route narrow claims to the cloud investigator or the archived local workspace workflow."""

import json
import re
from pathlib import PurePosixPath

from pr_agent.config_loader import get_settings
from pr_agent.reviewpilot import deepseek
from pr_agent.reviewpilot.evidence.native import verify_cloud
from pr_agent.reviewpilot.preflight import test_claim_kind
from pr_agent.reviewpilot.runtime import TASK_LIMITS, Meter, Stop, choose


def _confirm(snapshot, tools, read, package, meter, trace):
    """The model can only select read IDs. Rebuild its quote and verify its literal meaning."""
    source = snapshot.contents[("base", "package.json")]
    manifest = json.loads(source)
    if not isinstance(manifest, dict):
        raise Stop("insufficient_evidence")
    members = manifest.get("workspaces")
    if isinstance(members, dict):
        members = members.get("packages")
    if not isinstance(members, list) or package not in members:
        raise Stop("insufficient_evidence")
    candidate = {k: read[k] for k in ("read_id", "path", "side", "start_line", "end_line", "excerpt")}
    citation = tools.verify(candidate)
    if citation["path"] != "package.json" or citation["side"] != "base":
        raise Stop("invalid_reference")
    # Require the actual declaration in the cited range. A filename elsewhere is insufficient.
    normalized = source.replace("\r\n", "\n")
    matches = list(re.finditer(r'"workspaces"\s*:\s*', normalized))
    if len(matches) != 1:
        raise Stop("insufficient_evidence")
    match = matches[0]
    value, end = json.JSONDecoder().raw_decode(normalized, match.end())
    start_line = normalized.count("\n", 0, match.start()) + 1
    end_line = normalized.count("\n", 0, end) + 1
    if (value != manifest["workspaces"] or start_line < citation["start_line"]
            or end_line > citation["end_line"]):
        raise Stop("insufficient_evidence")
    # Re-read the minimal range. Never quote adjacent scripts or other unrelated keys.
    args = dict(side="base", path="package.json", start_line=start_line, end_line=end_line)
    meter.reserve(tool_calls=1)
    narrow = tools.call("read_file", args)
    trace.append({"tool": "read_file", "args": args, "read_id": narrow["read_id"], "origin": "verifier"})
    return tools.verify(narrow)


async def _workspace(snapshot, model, package, meter, trace):
    from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools

    tools = ReadOnlyTools(snapshot)
    source = snapshot.contents.get(("base", "package.json"))
    if not source:
        raise Stop("read_error")
    actions = {
        "read_manifest": ("read_file", dict(side="base", path="package.json", start_line=1,
                                            end_line=min(16, len(source.splitlines())))),
        "search_workspace": ("search_code", dict(side="base", query="workspaces")),
    }
    readings, observations = {}, []
    for _ in range(TASK_LIMITS["model_calls"]):
        available = {key: {"tool": name, **args} for key, (name, args) in actions.items()}
        for key in readings:
            available[key] = "Confirm exact workspace membership using this read."
        if readings:
            available["unverified"] = "End without confirmation if the path is not explicitly listed."
        prompt = dict(question="Is this exact subdirectory explicitly listed as a root npm workspace?",
                      directory=package, observations=observations, actions=available)
        result = await choose(model, get_settings().reviewpilot.investigate, prompt,
                              {"action": list(available)}, meter)
        action = result["action"]
        if action == "unverified":
            raise Stop("insufficient_evidence")
        if action in readings:
            return _confirm(snapshot, tools, readings[action], package, meter, trace)
        name, args = actions.pop(action)
        meter.reserve(tool_calls=1)
        result = tools.call(name, args)
        trace.append({"tool": name, "args": args, "read_id": result.get("read_id")})
        if name == "read_file":
            readings["confirm_" + result["read_id"]] = result
            observations.append(result)
        else:
            # Search locates candidate lines only. It never produces a citable read.
            observations.append({"search": str(result)[:480]})
            for hit in result["hits"]:
                if hit["path"] == "package.json":
                    start = hit["line"]
                    end = min(start + 24, len(source.splitlines()))
                    actions["read_declaration"] = ("read_file", dict(
                        side="base", path=hit["path"], start_line=start, end_line=end))
                    break
    raise Stop("budget")


async def investigate(snapshot, run_id, signal, model, parent, stop=None):
    package = str(PurePosixPath(signal["paths"][0]).parent) if signal["paths"] else ""
    cloud = model in deepseek.MODELS
    limits = deepseek.TASK_LIMITS if cloud else TASK_LIMITS
    meter = Meter(limits, parent)
    claims = {
        "new_nested_lockfile": f"基准提交的根 package.json 将 {package} 显式列为 workspace。",
        "critical_config": "指定配置行在本次补丁中新增或删除，且与对应提交的源文件一致。",
        "test_claim": "本次改动在测试文件中新增了可识别的测试定义或断言。此项不核实执行结果。",
    }
    kind = test_claim_kind(snapshot.title + "\n" + snapshot.body) if signal["rule"] == "test_claim" else None
    if kind == "executed":
        claims["test_claim"] = "作者报告测试已运行。仅能查找快照中的测试线索，无法据此确认执行结果。"
    record = dict(
        kind="EvidenceRecord", schema_version="1.0", id="ev-" + signal["id"], snapshot=snapshot.identity,
        run_id=run_id, source="agent", signal_id=signal["id"], verdict="unverified", citations=[],
        claim=claims.get(signal["rule"], "未知核验类型。"),
        stop_reason=stop or "insufficient_evidence", rejected_count=0, limits=limits, trace=[],
    )
    if kind:
        record["test_claim_kind"] = kind
    if not stop:
        try:
            if cloud:
                citation = await verify_cloud(snapshot, signal, model, record["claim"], meter, record["trace"],
                                              _confirm)
            elif signal["rule"] == "new_nested_lockfile":
                citation = await _workspace(snapshot, model, package, meter, record["trace"])
            else:
                raise Stop("disabled")
            if meter.remaining() <= 0:
                raise Stop("timeout")
            record.update(verdict="supported", citations=[citation], stop_reason="complete")
        except Stop as exc:
            record["stop_reason"] = str(exc)
        except (KeyError, ValueError):
            record["stop_reason"] = "invalid_reference"
        if record["stop_reason"] == "invalid_reference":
            record["rejected_count"] = 1
    record["usage"] = meter.export()
    return record
