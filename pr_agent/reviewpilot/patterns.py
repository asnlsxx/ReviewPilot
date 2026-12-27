"""Group exact mechanical edits and keep deviations visible for individual review."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from itertools import groupby
from pathlib import PurePosixPath

from pr_agent.algo.deterministic_risk import matches_sensitive_path, scan_file_diff
from pr_agent.algo.types import FilePatchInfo
from pr_agent.reviewpilot.evidence.tools import readable
from pr_agent.reviewpilot.preflight import INJECTION
from pr_agent.reviewpilot.rewrites import changed as edited_lines
from pr_agent.reviewpilot.rewrites import witness
from pr_agent.reviewpilot.snapshot import Snapshot

MIN_REPEAT = 3
MAX_EXTRA_LINES = 4
_RISK = re.compile(r"(?<![^\W_])(?:auth|authentication|authorization|oauth\d*|permissions?|passwords?|"
                   r"secrets?|credentials?|security|privileges?|access[\s_-]?token)(?![^\W_])", re.IGNORECASE)
_GENERATED = re.compile(r"@generated\b|code generated\b|do not edit\b|automatically generated\b", re.IGNORECASE)
_GENERATED_PATH = re.compile(r"(?:^|[./_-])(?:gen|generated)(?:[./_-]|$)", re.IGNORECASE)
_CONTENT = re.compile(r"[^\W\d_]{3}")


def _signature(item: dict, patch: str) -> tuple[str, ...]:
    """Retain signed lines and edit boundaries. Ignore offsets, paths and unchanged context."""
    path = item["path"]
    if (item["change"] != "modified" or item["acquisition"] != "complete" or not item["patch_sha256"]
            or item["role"] not in {"source", "test", "docs", "config"} or item["scope"] == "possibly_unrelated"
            or item["method"] == "fold" or item["analysis"] in {"failed", "partial"}
            or item["model_input"] in {"metadata_only", "partial_diff"}
            or not readable(path) or _GENERATED_PATH.search(path)
            or hashlib.sha256(patch.encode()).hexdigest() != item["patch_sha256"]
            or INJECTION.search(patch) or _GENERATED.search(patch)):
        return ()

    header, _, body = patch.partition("\n@@ ")
    if not body or re.search(r"(?m)^(?:old mode |new mode |index \S+ (?:120000|160000))", header):
        return ()
    lines = []
    added = removed = 0
    gap = False
    # Split only on LF, preserving literal Unicode separators and whitespace in file contents.
    for line in body.split("\n")[1:]:
        if line.startswith("\\"):  # Missing final newline is an additional change.
            return ()
        if not line.startswith(("+", "-")):
            gap = True
            continue
        if gap and lines:
            lines.append("")  # A signed blank line is "+" or "-", never "".
        lines.append(line)
        added += line.startswith("+")
        removed += line.startswith("-")
        gap = False
    if (added, removed) != (item["added"], item["removed"]) or not any(_CONTENT.search(s) for s in lines):
        return ()
    return tuple(lines)


def _sensitive(text):
    return _RISK.search(re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", text))


def _can_sample(item, patch):
    path = item["path"]
    return (item["role"] != "config" and not matches_sensitive_path(path)
            and not _sensitive(path) and not any(_sensitive(s) for s in edited_lines(patch))
            and not scan_file_diff(FilePatchInfo("", "", patch, path)))


def _unindent(signature):
    return tuple(line[:1] + line[1:].lstrip(" \t") for line in signature)


def _deviation(signature, anchors):
    """Require all reference lines in order and a unique match. Never sample a near match."""
    normalized = _unindent(signature)
    lines = tuple(filter(None, normalized))
    candidates = set()
    for line in set(lines):
        related = anchors.get(line, ())
        if len(candidates) + len(related) > 16:  # Bound work on ambiguous boilerplate.
            return None
        candidates.update(related)
    match = None
    for candidate in candidates:
        if len(candidate) > 2 * len(lines):  # At most one gap marker between signed lines.
            continue
        reference = _unindent(candidate)
        expected = tuple(filter(None, reference))
        extra = len(lines) - len(expected)
        remaining = iter(lines)
        if reference == normalized or (1 <= extra <= MAX_EXTRA_LINES and all(line in remaining for line in expected)):
            if match is not None:
                return None
            match = candidate, f"另含 {extra} 行改动" if extra else "缩进不同"
    return match


def _inline_key(signature):
    """Match repeated inline edits only for side-by-side comparison, never for sampling."""
    edits, extra = [], 0
    for changed, run in groupby(signature, bool):
        if not changed:
            continue
        block = list(run)
        old = [s[1:].lstrip(" \t") for s in block if s[0] == "-"]
        new = [s[1:].lstrip(" \t") for s in block if s[0] == "+"]
        if len(old) != len(new):
            extra += len(block)
            continue
        for before, after in zip(old, new, strict=True):
            left = 0
            while left < min(len(before), len(after)) and before[left] == after[left]:
                left += 1
            right = 0
            while right < min(len(before), len(after)) - left and before[-1 - right] == after[-1 - right]:
                right += 1
            removed = before[left:len(before) - right]
            added = after[left:len(after) - right]
            if not _CONTENT.search(removed) and not _CONTENT.search(added):
                return None
            # Require identical edits and their surrounding anchors. Never erase operators or literals in the edit.
            operation = before.partition("(")[0]
            edits.append((operation, before[:left][-5:], removed, added, before[len(before) - right:][:5]))
    if len(edits) >= 2 and extra <= MAX_EXTRA_LINES:
        return tuple(edits), extra
    return None


def _repeat_groups(variants, minimum):
    anchors = defaultdict(list)
    repeats = {sig: paths for sig, paths in variants.items() if len(paths) >= minimum}
    if not repeats:
        return
    for signature in repeats:
        anchor = max((line for line in _unindent(signature) if _CONTENT.search(line)), key=len)
        anchors[anchor].append(signature)
    exceptions = defaultdict(dict)
    for signature, paths in variants.items():
        if signature not in repeats and (match := _deviation(signature, anchors)):
            ref, detail = match
            exceptions[ref].update(dict.fromkeys(paths, detail))

    for signature, paths in repeats.items():
        extra = exceptions[signature]
        if len(paths) + len(extra) >= MIN_REPEAT:
            yield signature, paths, extra


def _cohorts(variants, snapshot):
    """Prefer exact repeats. Use weaker structure only to expose comparisons that still require inspection."""
    for minimum in (MIN_REPEAT, 2):
        if sum(map(len, variants.values())) < MIN_REPEAT:
            return
        assigned = set()
        for signature, paths, extra in _repeat_groups(variants, minimum):
            assigned.update(paths)
            assigned.update(extra)
            yield signature, paths, extra, "增删行完全相同", len(paths) >= MIN_REPEAT
        variants = {sig: paths for sig, paths in variants.items() if paths[0] not in assigned}

    proven = defaultdict(list)
    for paths in variants.values():
        for path in paths:
            if key := witness(snapshot, path):
                proven[key].append(path)
    assigned = set()
    for key, paths in proven.items():
        if len(paths) >= MIN_REPEAT:
            yield ("rewrite", key), paths, {}, f"同模式改写：{key}", True
            assigned.update(paths)

    comparisons = defaultdict(list)
    for signature, paths in variants.items():
        if match := _inline_key(signature):
            edits, count = match
            comparisons[edits].extend((path, count) for path in paths if path not in assigned)
    for edits, rows in comparisons.items():
        paths = [path for path, count in rows if not count]
        if len(rows) >= MIN_REPEAT and len(paths) >= 2:
            extra = {path: f"另含 {count} 行改动" for path, count in rows if count}
            yield edits, paths, extra, f"均有 {len(edits)} 处相同行内编辑，上下文不同", False


def _partitions(variants, snapshot, items):
    """Only split proven repeats. Risky files stay in the ordinary, individually reviewed inventory."""
    for key, same, extra, detail, proven in _cohorts(variants, snapshot):
        if not proven:
            yield key, same, extra, f"{len(same)} 份{detail}", False
            continue

        safe = defaultdict(list)
        for path in sorted(same):
            item = items[path]
            if _can_sample(item, snapshot.patches[path]):
                safe[item["scope"]].append(path)

        eligible = {scope: paths for scope, paths in safe.items() if len(paths) >= MIN_REPEAT}
        if not eligible:
            # Mixed scopes or too few safe peers may still be compared, never accepted in bulk.
            peers = [path for paths in safe.values() for path in paths]
            if len(peers) >= 2 and len(peers) + len(extra) >= MIN_REPEAT:
                yield key, peers, extra, f"{len(peers)} 份{detail}", False
            continue

        # Keep each deviation pinned exactly once, preferring its scope. It never counts toward quorum.
        pins = defaultdict(dict)
        first = next(iter(eligible))
        for path, reason in extra.items():
            scope = items[path]["scope"]
            pins[scope if scope in eligible else first][path] = reason
        for scope, paths in eligible.items():
            identity = (key, scope) if len(eligible) > 1 else key
            yield identity, paths, pins[scope], f"{len(paths)} 份{detail}", True


def organize_patterns(snapshot: Snapshot, files: list[dict], groups: list[dict]) -> list[dict]:
    """Refine scope groups in reading order. Only update the suggested method, never model coverage."""
    items = {f["path"]: f for f in files}
    ranks = {path: i for i, group in enumerate(groups) for path in group["paths"]}
    families = defaultdict(lambda: defaultdict(list))
    for path, item in sorted(items.items()):
        if item["method"] == "sample":
            item["method"] = "inspect"
        signature = _signature(item, snapshot.patches.get(path, ""))
        if signature:
            families[item["role"], PurePosixPath(path).suffix][signature].append(path)

    grouped, patterns = set(), defaultdict(list)
    for family, variants in families.items():
        for key, same, extra, detail, sample_ok in _partitions(variants, snapshot, items):
            sample, *others = sorted(same)
            paths = [sample, *sorted(extra), *others]
            rank = min(ranks[p] for p in paths)
            # A flagged outlier must be inspected. Its distinct scope cannot demote the exact-match peers.
            mixed = len({items[p]["scope"] for p in same}) > 1
            title = "范围归属不同" if mixed else groups[ranks[sample]]["topic"]
            topic = f"{title} · {detail}"
            for reason, n in sorted(Counter(extra.values()).items()):
                topic += f"，{n} 份{reason}"
            if sample_ok:
                topic += "。先亲审样本和偏离项。" if extra else "。先亲审代表样本。"
            else:
                topic += "。仅供对照，逐份亲审。"
            digest = hashlib.sha256(json.dumps([family, key], ensure_ascii=False).encode()).hexdigest()
            patterns[rank].append(dict(id="pattern-" + digest[:16], topic=topic, paths=paths,
                                       samples=[sample], exceptions=sorted(extra)))
            grouped.update(paths)
            if sample_ok:
                for path in others:
                    items[path]["method"] = "sample"

    result = []
    for i, group in enumerate(groups):
        remaining = [path for path in group["paths"] if path not in grouped]
        if remaining:
            result.append(dict(group, paths=remaining))
        result.extend(patterns[i])
    return result
