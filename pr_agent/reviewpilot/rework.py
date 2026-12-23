"""Recheck explicit, narrowly scoped human requests against the original and current PR versions."""

import hashlib
import json
import re
from collections import Counter
from pathlib import PurePosixPath

from unidiff import PatchSet

from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools, readable
from pr_agent.reviewpilot.preflight import TEST_PATH

_ASSERT = re.compile(
    r"^\s*(?:(?:self\.)?assert(?:\b|[A-Z]\w*\()|(?:await )?expect\(|(?:assert|require|t)\.\w+\(|"
    r"pytest\.raises\(|with pytest\.raises\(|assert(?:_eq|_ne)?!\()"
)
_DEFINITION = re.compile(r"^\s*(?:(?:async )?def test_|(?:it|test)\s*\(|func Test|@Test\b|#\[test\])")
_KINDS = {"add_test": {"test_path", "contains"}, "change_text": {"contains"}, "remove_change": set()}


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _eligible(item):
    return readable(item["path"]) and readable(item.get("previous_path", item["path"]))


def _targets(snapshot, spec):
    if spec["kind"] == "change_text":
        return {spec["path"]}
    if spec.get("test_path"):
        return {spec["test_path"]}
    if spec["kind"] == "add_test":
        return {f["path"] for f in snapshot.files if _eligible(f) and TEST_PATH.search(f["path"].lower())}
    return set()


def _lines(snapshot, path):
    """Extract added lines with head coordinates and exclude moved or reindented old text."""
    patch = snapshot.patches.get(path)
    if not patch:
        return
    hunks = PatchSet(patch)[0]
    removed = Counter(line.value.strip() for hunk in hunks for line in hunk if line.is_removed)
    for hunk in hunks:
        for line in hunk:
            if not line.is_added or not line.value.strip():
                continue
            key = line.value.strip()
            if removed[key]:
                removed[key] -= 1
                continue
            yield line.target_line_no, line.value.rstrip("\r\n")


def _matches(spec, text):
    if text.lstrip().startswith(("# ", "//", "/*", "* ", "<!--")):
        return False
    if spec["kind"] == "change_text":
        return spec["contains"] in text
    return bool(_DEFINITION.match(text) or _ASSERT.match(text) or (spec.get("contains") and spec["contains"] in text))


def confirm(snapshot, spec):
    """Freeze the original comparison point. Never store entire repository files."""
    if not isinstance(spec, dict):
        raise ValueError("Expected a structured rework request")
    kind, path, request_id = spec.get("kind"), spec.get("path"), spec.get("id")
    if (not isinstance(kind, str) or kind not in _KINDS or not isinstance(request_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", request_id)
            or set(spec) - {"path", "kind", "id"} - _KINDS[kind]):
        raise ValueError("Invalid rework request")
    if not any(f["path"] == path and _eligible(f) for f in snapshot.files):
        raise ValueError("Request must refer to a readable PR file")
    if "test_path" in spec and (not readable(spec["test_path"]) or not TEST_PATH.search(spec["test_path"].lower())):
        raise ValueError("Expected a test path")
    if "contains" in spec or kind == "change_text":
        text = spec.get("contains")
        if not isinstance(text, str) or not text.strip() or len(text) > 240 or not text.isprintable():
            raise ValueError("Expected a short, single-line literal")
    prior = {}
    for target in _targets(snapshot, spec):
        # Compare net occurrences on the same merge base. A second, identical assertion in a new
        # test is progress, while relocating the original assertion alone is not.
        prior[target] = dict(Counter(digest(line.strip()) for _, line in _lines(snapshot, target)
                                     if _matches(spec, line)))
    return dict(spec=spec, original_head=snapshot.identity["head_sha"],
                merge_base=snapshot.identity["merge_base_sha"], prior=prior)


def _related(spec, path):
    if "test_path" in spec or spec["path"] == path or "contains" in spec:
        return True
    stem = PurePosixPath(spec["path"]).stem.lower()
    test = PurePosixPath(path.lower()).stem
    return test in {f"test_{stem}", f"{stem}_test", f"{stem}.test", f"{stem}.spec", f"{stem}-test"}


def _verified_rows(snapshot, request):
    spec = request["spec"]
    targets = _targets(snapshot, spec)
    tools = ReadOnlyTools(snapshot)
    for item in snapshot.files:
        path = item["path"]
        if (path not in targets or not _eligible(item) or item["acquisition"] != "complete"
                or ("head", path) not in snapshot.contents):
            continue
        prior = Counter(request["prior"].get(path, {}))
        for number, text in _lines(snapshot, path):
            if not _matches(spec, text):
                continue
            key = digest(text.strip())
            if prior[key]:
                prior[key] -= 1
                continue
            args = dict(path=path, side="head", start_line=number, end_line=number)
            try:
                read = tools.call("read_file", args)
                citation = tools.verify(read)
            except ValueError:
                continue
            if citation["excerpt"] == text and citation["blob_sha"] == item["new_blob"]:
                yield citation


def recheck(snapshot, request):
    """Report only observable facts. Never mark a human decision reviewed or a test executed."""
    spec = request["spec"]
    identity = snapshot.identity
    row = dict(spec, original_head=request["original_head"], checked_head=identity["head_sha"],
               status="unresolved", citations=[])

    def finish(reason, status="unresolved", citations=()):
        return dict(row, reason=reason, status=status, citations=list(citations))

    if request["original_head"] == identity["head_sha"]:
        return finish("返工项已由人确认，等待新的提交。", "open")
    if request["merge_base"] != identity["merge_base_sha"]:
        return finish("比较基线已变化，需重新确认请求的适用范围。")
    if len({f["path"] for f in snapshot.files}) != snapshot.expected_files:
        return finish("变更清单不完整，无法核验。")
    if spec["kind"] == "remove_change":
        if any(spec["path"] in (f["path"], f.get("previous_path")) for f in snapshot.files):
            return finish("该路径仍在改动或重命名清单中。")
        # An absence proof is a complete pinned inventory, never a fabricated source quote.
        row["inventory_proof"] = dict(commit_sha=identity["head_sha"], merge_base_sha=identity["merge_base_sha"],
                                      expected_files=snapshot.expected_files, inventory_sha256=digest(snapshot.files),
                                      absent_path=spec["path"])
        return finish("同一基线的完整改动清单已无该路径及其重命名记录。", "resolved")

    if spec["kind"] == "change_text":
        citation = next(_verified_rows(snapshot, request), None)
        if citation:
            return finish("目标文件新增了包含指定文本的变更行，已对照新版本原文。", "resolved", [citation])
        return finish("未核实目标文件中有符合要求的新行。")

    # Assertions and optional anchors must come from the same related test file.
    per_file = {}
    for cite in _verified_rows(snapshot, request):
        path, text = cite["path"], cite["excerpt"]
        if not _related(spec, path):
            continue
        facts = per_file.setdefault(path, {})
        if _DEFINITION.match(text):
            facts.setdefault("test", cite)
        if _ASSERT.match(text):
            facts.setdefault("assertion", cite)
        if "contains" in spec and spec["contains"] in text:
            facts.setdefault("literal", cite)
            if _ASSERT.match(text):
                facts.update(assertion=cite, literal=cite)
        if "assertion" in facts and ("contains" not in spec or "literal" in facts):
            refs = [facts["assertion"]]
            if "literal" in facts and facts["literal"] not in refs:
                refs.append(facts["literal"])
            return finish("已核实目标测试文件中新增的断言及指定条件。未验证测试执行或语义覆盖。", "resolved", refs)
    for facts in per_file.values():
        if "assertion" in facts or "test" in facts:
            cite = facts.get("assertion") or facts["test"]
            return finish("已见新增测试代码，尚未核实目标断言或指定条件。", "partial", [cite])
    return finish("未核实与请求关联的新测试断言。已有文件或测试通过声明均不足以确认。")
