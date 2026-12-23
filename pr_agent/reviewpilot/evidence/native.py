"""DeepSeek function calling over the five snapshot tools. Only a verified read can become evidence."""

import json
import re

from unidiff import PatchSet

from pr_agent.config_loader import get_settings
from pr_agent.reviewpilot import deepseek
from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools, readable
from pr_agent.reviewpilot.preflight import INJECTION, TEST_PATH, test_claim_kind
from pr_agent.reviewpilot.runtime import Stop

_SIDE = {"type": "string", "enum": ["head", "base", "merge_base"]}
_PATH = {"type": "string", "maxLength": 512}
_LINE = {"type": "integer", "minimum": 1}
_TEST_LINE = re.compile(
    r"^\s*(?:(?:async )?def test_|(?:it|test|expect)\s*\(|assert\b|assert[A-Z]\w*\(|func Test)"
)
_FIELDS = {
    "read_file": ("Read up to 60 lines, inclusive. Returns an exact read_id.",
                  dict(side=_SIDE, path=_PATH, start_line=_LINE, end_line=_LINE)),
    "read_diff": ("Inspect a changed path. No citable read_id.", dict(path=_PATH)),
    "find_tests": ("Locate tests among captured files only.", dict(side=_SIDE)),
    "search_code": ("Search captured files for literal text.", dict(side=_SIDE, query={"type": "string"})),
    "list_changed_files": ("List changed paths in this PR.", {}),
}
TOOLS = [
    {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": fields,
                       "required": list(fields), "additionalProperties": False},
    }} for name, (desc, fields) in _FIELDS.items()
]


def _changed_lines(snapshot, path):
    patch = snapshot.patches.get(path)
    if not patch:
        return
    for hunk in PatchSet(patch)[0]:
        for line in hunk:
            if line.is_added:
                yield "head", line.target_line_no, line.value.rstrip("\r\n")
            elif line.is_removed:
                yield "merge_base", line.source_line_no, line.value.rstrip("\r\n")


def _config_target(snapshot, path):
    """Prefer a concrete changed value on head. Never cite a context line or an unrelated key."""
    if not readable(path):
        raise Stop("policy_block")
    candidates = _changed_lines(snapshot, path)
    for side, number, text in sorted(candidates, key=lambda row: row[0] != "head"):
        if not text.strip(" \t{},[]") or text.lstrip().startswith(("#", "//")):
            continue
        if side == "merge_base" and (side, path) not in snapshot.contents:
            if snapshot.identity["base_sha"] == snapshot.identity["merge_base_sha"]:
                side = "base"
        if (side, path) not in snapshot.contents:
            continue
        lines = snapshot.contents[side, path].replace("\r\n", "\n").split("\n")
        if 1 <= number <= len(lines) and text == lines[number - 1] and len(text.encode()) <= 1024:
            return dict(path=path, side=side, start_line=number, end_line=number)
    raise Stop("read_error")


def _test_targets(snapshot):
    targets = []
    for item in snapshot.files:
        path = item["path"]
        if (not readable(path) or not readable(item.get("previous_path", path))
                or not TEST_PATH.search(path.lower()) or ("head", path) not in snapshot.contents):
            continue
        for side, line, text in _changed_lines(snapshot, path):
            if side == "head" and _TEST_LINE.search(text):
                targets.append(dict(side="head", path=path, start_line=line, end_line=line))
                break
        if len(targets) >= 10:
            break
    return targets


def _request(snapshot, signal, claim):
    task = {"claim": claim}
    if any(f["path"] in signal["paths"] and (not readable(f["path"])
           or not readable(f.get("previous_path", f["path"]))) for f in snapshot.files):
        raise Stop("policy_block")
    rule = signal["rule"]
    if rule == "new_nested_lockfile":
        text = snapshot.contents.get(("base", "package.json"))
        if not text:
            raise Stop("read_error")
        task["suggested_read"] = dict(side="base", path="package.json", start_line=1,
                                      end_line=min(16, len(text.splitlines())))
    elif rule == "critical_config":
        task["suggested_read"] = _config_target(snapshot, signal["paths"][0])
        task["instructions"] = "Read this exact single-line range. It has already been aligned to the patch."
    elif rule == "test_claim":
        task["instructions"] = ("First call find_tests on head. If a suggested read is among the hits, "
                                "read its exact range. Otherwise return null after the search.")
        task["suggested_reads"] = _test_targets(snapshot)
    else:
        raise Stop("disabled")
    return task


def _dispatch(tools, call, meter, trace):
    name = call["function"]["name"]
    args = json.loads(call["function"]["arguments"])
    meter.reserve(tool_calls=1)
    try:
        result = tools.call(name, args)
    except (ValueError, TypeError, KeyError):
        raise Stop("read_error") from None
    entry = dict(tool=name, args=args, read_id=result.get("read_id"), origin="tool_call")
    if "hits" in result:
        entry.update(files_scanned=result["files_scanned"], hits=len(result["hits"]), truncated=result["truncated"])
    trace.append(entry)
    if INJECTION.search(deepseek.encode(result)):
        raise Stop("policy_block")
    return result


def _verify_test(snapshot, tools, read, hits):
    citation = tools.verify(read)
    path = read["path"]
    if read["side"] != "head" or path not in hits or not TEST_PATH.search(path.lower()):
        raise Stop("invalid_reference")
    for side, line, text in _changed_lines(snapshot, path):
        if side != "head" or not read["start_line"] <= line <= read["end_line"]:
            continue
        if text != read["excerpt"].split("\n")[line - read["start_line"]]:
            continue
        if _TEST_LINE.search(text):
            return citation
    raise Stop("insufficient_evidence")


async def collect(snapshot, signal, model, claim, meter, trace):
    tools = ReadOnlyTools(snapshot)
    task = _request(snapshot, signal, claim)
    messages = [dict(role="system", content=get_settings().reviewpilot.tools_cloud),
                dict(role="user", content=deepseek.encode(task))]
    reads, call_ids, tests = {}, set(), set()
    for _ in range(meter.limits["model_calls"]):
        reply = await deepseek.chat(model, messages, meter, tools=TOOLS)
        try:
            calls = reply.get("tool_calls")
            if not calls:
                decision = json.loads(reply["content"])
                if not isinstance(decision, dict) or set(decision) != {"read_id"}:
                    raise Stop("model_error")
                rid = decision["read_id"]
                if rid is None:
                    meter.accept()
                    raise Stop("insufficient_evidence")
                if not isinstance(rid, str) or rid not in reads:
                    raise Stop("invalid_reference")
                meter.accept()
                return tools, reads[rid], task, tests
            if not isinstance(calls, list):
                raise Stop("model_error")
            messages.append(dict(role="assistant", content=reply.get("content"), tool_calls=calls))
            for call in calls:
                cid = call["id"]
                if call["type"] != "function" or not isinstance(cid, str) or not cid or cid in call_ids:
                    raise Stop("model_error")
                call_ids.add(cid)
                result = _dispatch(tools, call, meter, trace)
                if result.get("read_id"):
                    reads[result["read_id"]] = result
                if trace[-1]["tool"] == "find_tests" and trace[-1]["args"]["side"] == "head":
                    tests.update(hit["path"] for hit in result["hits"])
                messages.append(dict(role="tool", tool_call_id=cid, content=deepseek.encode(result)))
            meter.accept()
        except (TypeError, KeyError, ValueError, AttributeError, RecursionError):
            raise Stop("model_error") from None
    raise Stop("budget")


async def verify_cloud(snapshot, signal, model, claim, meter, trace, confirm_workspace):
    tools, read, task, tests = await collect(snapshot, signal, model, claim, meter, trace)
    if signal["rule"] == "new_nested_lockfile":
        package = signal["paths"][0].rsplit("/", 1)[0]
        return confirm_workspace(snapshot, tools, read, package, meter, trace)
    if signal["rule"] == "test_claim":
        if test_claim_kind(snapshot.title + "\n" + snapshot.body) != "added":
            raise Stop("insufficient_evidence")
        if not any(all(read[k] == v for k, v in row.items()) for row in task["suggested_reads"]):
            raise Stop("invalid_reference")
        return _verify_test(snapshot, tools, read, tests)
    if any(read[key] != expected for key, expected in task["suggested_read"].items()):
        raise Stop("invalid_reference")
    return tools.verify(read)
