"""Reuse only verified file-level opinions. Never send old patches as part of a new revision."""

import hashlib
import json
import re
from collections import Counter

from pr_agent.reviewpilot.evidence.tools import readable
from pr_agent.reviewpilot.preflight import INJECTION, SIDE_TASK, _author_lines

_MAX_LINES = 96
_SCOPE_CHANGE = re.compile(
    r"\b(?:docs?[- ]only|tests?[- ]only|only (?:change|update|touch|edit|modify|docs?|tests?)|"
    r"(?:goal|purpose|scope) (?:has changed|changed|is now)|no longer (?:change|modify|include))\b"
    r"|仅(?:改|涉及|修改)|只(?:改|涉及|修改)|不再(?:包含|修改)|目标(?:改为|变更)", re.IGNORECASE,
)
_FINGERPRINT = ("patch_sha256", "new_blob", "old_blob", "change", "role", "previous_path")


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _lines(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def _title(text):
    """Treat word separators and a redundant, proven expansion acronym as editorial edits."""
    words = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", " ", text)

    def redundant(match):
        abbr = match[1]
        preceding = words[:match.start()].split()[-len(abbr):]
        if (len(preceding) == len(abbr) and all(word.isalpha() for word in preceding)
                and "".join(word[0] for word in preceding).upper() == abbr):
            return " "
        return match[0]

    return " ".join(re.sub(r"\(([A-Z]{2,8})\)", redundant, words).split())


def _intent(snapshot):
    # No raw historical description, original code or reviewer text in this cache.
    lines = _lines(snapshot.body)
    return dict(title=_hash(_title(snapshot.title)),
                lines=[_hash(line)[:20] for line in lines[:_MAX_LINES]], limited=len(lines) > _MAX_LINES)


def _compatible(previous, snapshot, model, engine, iteration):
    old, current = previous["snapshot"], snapshot.identity
    if any(old[k] != current[k] for k in ("repo", "pr", "base_sha", "merge_base_sha")):
        return "different_comparison"
    if previous.get("model_id") != model or previous.get("engine_source_sha256") != engine:
        return "different_engine_or_model"
    if previous.get("mode") != "replay" or previous.get("inventory") != "complete":
        return "incomplete_previous_plan"
    if iteration and any(iteration.get(k) != old[k] for k in ("repo", "pr", "head_sha")):
        return "history_changed"
    if old["metadata_sha256"] != current["metadata_sha256"]:
        if current["metadata_sha256"] != _hash(snapshot.title + "\n\n" + snapshot.body):
            return "inconsistent_metadata"
        if not previous.get("compression", {}).get("incremental", {}).get("intent"):
            return "missing_intent"
    return None


def _delta(snapshot, prior):
    remaining = Counter(prior.get("lines", []))
    additions = []
    for line in _lines(snapshot.body):
        key = _hash(line)[:20]
        if remaining[key]:
            remaining[key] -= 1
        else:
            additions.append(line)
    return additions, sum(remaining.values())


def _requests(iteration):
    return [{key: row[key] for key in ("kind", "path", "test_path", "contains") if key in row}
            for row in (iteration or {}).get("requests", []) if row["status"] in {"open", "unresolved", "partial"}]


def _context(additions, removed, requests):
    # The standard planner supplies the current title. Bound the extra user message independently.
    raw = "\n".join(additions).encode()
    pending, removals, used = [], [], 0
    for row in requests:
        data = json.dumps(row, ensure_ascii=False)
        if INJECTION.search(data) or not all(readable(row[k]) for k in ("path", "test_path") if k in row):
            continue
        used += len(data.encode())
        if used > 1200:
            break
        if row["kind"] == "remove_change":
            removals.append(row["path"])
        else:
            if row.get("test_path") == row["path"]:
                row.pop("test_path")
            pending.append(row)
    limited = len(raw) > 1000 or len(pending) + len(removals) < len(requests)
    if removals:
        pending.append(dict(kind="remove_change", paths=removals))
    return dict(description_delta=raw[:1000].decode("utf-8", "ignore"), removed_line_count=removed,
                pending_requests=pending, context_truncated=limited)


def _scope_risk(prior, intent, additions, files):
    """A new explicit relationship must take precedence over the previous opinion."""
    if prior.get("title") != intent["title"]:
        return set(files)
    affected = set()
    for line in _author_lines("\n".join(additions)):
        if re.search(r"\b(?:if|would|should|please)\b|[?？]|如果|是否", line, re.IGNORECASE):
            continue
        if not (_SCOPE_CHANGE.search(line) or SIDE_TASK.search(line)):
            continue
        linked = {path for path in files if path in line}
        if not linked:
            return set(files)
        affected.update(linked)
    return affected


def _origin(item, previous):
    if item["method"] != "inspect" or not item["reason"] or item["scope"] not in {"core", "supporting"}:
        return None
    if item["analysis"] == "succeeded" and item["model_input"] == "full_diff":
        return previous["snapshot"]["head_sha"]
    # A prior cache hit is reusable across further revisions only if its original model read is traceable.
    stats = previous.get("compression", {})
    if (item["analysis"] == "not_run" and item["model_input"] == "none"
            and item["path"] in stats.get("reused", [])):
        return stats.get("incremental", {}).get("origins", {}).get(item["path"])
    return None


def _unchanged(item, old, snapshot):
    path = item["path"]
    if not old or item["acquisition"] != "complete" or old["acquisition"] != "complete":
        return False
    if (not item["patch_sha256"] or path not in snapshot.patches
            or _hash(snapshot.patches[path]) != item["patch_sha256"]):
        return False
    if not (item["old_blob"] if item["change"] == "removed" else item["new_blob"]):
        return False
    return all(item.get(k) == old.get(k) for k in _FINGERPRINT)


def prepare(snapshot, files, model, engine, previous, iteration, peers, *, full_replan=False, hints=None):
    """Return planning inputs, safe compact context, and a per-path cache audit."""
    current = snapshot.identity
    prior_id = previous["snapshot"] if previous else {}
    metadata_changed = bool(previous and prior_id["metadata_sha256"] != current["metadata_sha256"])
    intent = _intent(snapshot)
    stats = dict(mode="initial", previous_head_sha=prior_id.get("head_sha"), metadata_changed=metadata_changed,
                 intent=intent, origins={}, invalidated={}, reused_diff_bytes=0, changed_paths=[],
                 submitted_files=[], pending_request_count=0, context_truncated=False, fallback_reason=None)
    candidates = [f for f in files if f["path"] not in peers]
    if not previous:
        return candidates, None, stats
    if prior_id["head_sha"] == current["head_sha"]:
        stats.update(mode="same_head", fallback_reason="same_head")
        return candidates, None, stats
    failure = _compatible(previous, snapshot, model, engine, iteration)
    if failure:
        stats.update(mode="incompatible", fallback_reason=failure)
        return candidates, None, stats

    prior_intent = previous.get("compression", {}).get("incremental", {}).get("intent", {})
    old = {item["path"]: item for item in previous["files"]}
    additions, removed = _delta(snapshot, prior_intent) if metadata_changed else ([], 0)
    risk = _scope_risk(prior_intent, intent, additions, old) if metadata_changed else set()
    pending = _requests(iteration)
    context = _context(additions, removed, pending)
    if metadata_changed and prior_intent.get("limited"):
        context["context_truncated"] = True
    stats.update(mode="incremental", pending_request_count=len(pending), context_truncated=context["context_truncated"])
    if full_replan:
        # Paired baseline preserves the same history, requests and current metadata.
        stats.update(mode="full_replan", context_truncated=context["context_truncated"] and bool(pending))
        stats["changed_paths"] = [f["path"] for f in files if not _unchanged(f, old.get(f["path"]), snapshot)]
        return candidates, {"pending_requests": context["pending_requests"]} if pending else None, stats
    selected = []
    for item in files:
        path = item["path"]
        prior = old.get(path)
        changed = not _unchanged(item, prior, snapshot)
        if changed:
            stats["changed_paths"].append(path)
        if path in peers:
            continue
        if changed or (hints is not None
                       and hints.get(path) != previous["compression"].get("change_index", {}).get(path)):
            selected.append(item)
            continue
        origin = _origin(prior, previous)
        if item["scope"] != "unknown":
            stats["invalidated"][path] = "current_rule"
        elif path in risk:
            stats["invalidated"][path] = "changed_intent"
            item["reason"] = "改动未变，但当前目标或范围发生变化，需重新确认关联。"
        elif not origin or origin == current["head_sha"]:
            stats["invalidated"][path] = "no_verified_read"
            item["reason"] = "没有可复用的完整分析，未将旧补丁计为本轮模型输入。"
        else:
            item.update(scope=prior["scope"], reason=prior["reason"])
            stats["origins"][path] = origin
            stats["reused_diff_bytes"] += len(snapshot.patches[path].encode())
    return selected, context, stats
