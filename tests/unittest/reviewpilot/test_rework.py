"""Evidence must come from the new pinned patch and the matching head file."""

import hashlib

import pytest

from pr_agent.reviewpilot.rework import confirm, recheck
from pr_agent.reviewpilot.snapshot import Snapshot

SOURCE = "src/codec.py"
TEST = "tests/test_codec.py"
OTHER = "tests/test_router.py"


def fixture(n, documents, merge="f"):
    identity = dict(repo="demo/lib", pr=8, head_sha=str(n) * 40, merge_base_sha=merge * 40, base_sha=merge * 40,
                    metadata_sha256="e" * 64)
    files, patches, contents = [], {}, {}
    for path, body in documents.items():
        lines = body.splitlines()
        patch = (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
                 f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines))
        patches[path] = patch
        contents["head", path] = body
        raw = body.encode()
        blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False).hexdigest()
        files.append(dict(path=path, acquisition="complete", change="added", added=len(lines), removed=0,
                          new_blob=blob, old_blob=None, patch_sha256=hashlib.sha256(patch.encode()).hexdigest()))
    return Snapshot(identity, "Change", "", files, patches, contents, [], len(files))


def request(kind="add_test", **kwargs):
    return dict(path=SOURCE, id="q1", kind=kind, **kwargs)


@pytest.mark.parametrize("spec", [
    None, {}, request(kind="run_shell"), request(unknown="bad"), request("change_text"),
    request("change_text", contains=" "), request("change_text", contains="x\nx"),
    request("remove_change", contains="x"), request(test_path="../test_codec.py"),
    request(test_path=".env"), request(test_path="src/main.py"), request(test_path="tests/.env"),
    dict(id="x", kind="remove_change", path="other.py"), dict(id="", path=SOURCE, kind="add_test"),
])
def test_invalid_spec(spec):
    with pytest.raises(ValueError):
        confirm(fixture(1, {SOURCE: "parse()"}), spec)


def test_open_partial_resolved_then_regression():
    first = fixture(1, {SOURCE: "parse()"})
    origin = confirm(first, request(test_path=TEST, contains="parse("))
    assert recheck(first, origin)["status"] == "open"
    second = fixture(2, {SOURCE: "parse()", TEST: "def test_utf8():\n    pass"})
    row = recheck(second, origin)
    assert row["status"] == "partial"
    assert row["citations"][0]["excerpt"] == "def test_utf8():"
    third = fixture(3, {SOURCE: "parse()", TEST: "def test_utf8():\n    assert parse('é')"})
    row = recheck(third, origin)
    assert row["status"] == "resolved"
    cite, = row["citations"]
    assert (cite["commit_sha"], cite["path"], cite["start_line"]) == ("3" * 40, TEST, 2)
    assert cite["excerpt"] == "    assert parse('é')"
    reverted = fixture(4, {SOURCE: "parse()"})
    assert recheck(reverted, origin)["status"] == "unresolved"


def test_requires_new_test_code_and_does_not_join_different_test_files():
    first = fixture(1, {SOURCE: "parse()", TEST: "assert parse('old')"})
    origin = confirm(first, request(contains="parse"))
    second = fixture(2, {SOURCE: "parse()", TEST: "\nassert parse('old')\n# assert parse('new')"})
    assert recheck(second, origin)["status"] == "unresolved"
    third = fixture(3, {SOURCE: "parse()", TEST: "output = parse('hello')", OTHER: "assert ok"})
    assert recheck(third, origin)["status"] == "partial"
    fourth = fixture(4, {SOURCE: "parse()", TEST: "output = parse('hello')\nassert output"})
    row = recheck(fourth, origin)
    assert row["status"] == "resolved"
    assert sorted(c["start_line"] for c in row["citations"]) == [1, 2]


def test_unrelated_path_cannot_confirm():
    origin = confirm(fixture(1, {SOURCE: "parse()"}), request())
    second = fixture(2, {SOURCE: "parse()", OTHER: "assert foo()"})
    assert recheck(second, origin)["status"] == "unresolved"


def test_duplicate_assertion_requires_an_increased_count():
    same = "def test_one():\n    assert parse('A')"
    first = fixture(1, {SOURCE: "parse()", TEST: same})
    origin = confirm(first, request(test_path=TEST, contains="assert parse('A')"))
    moved = fixture(2, {SOURCE: "parse()", TEST: "\n" + same})
    assert recheck(moved, origin)["status"] == "unresolved"
    extra = fixture(3, {SOURCE: "parse()", TEST: same + "\ndef test_two():\n    assert parse('A')"})
    row = recheck(extra, origin)
    assert row["status"] == "resolved"
    assert row["citations"][0]["start_line"] == 4


@pytest.mark.parametrize("conflict", ["blob", "missing", "line", "basis", "count", "incomplete", "sensitive"])
def test_invalid_or_missing_proof_never_resolves(conflict):
    origin = confirm(fixture(1, {SOURCE: "parse()"}), request(test_path=TEST))
    second = fixture(2, {SOURCE: "parse()", TEST: "assert parse('é')"})
    if conflict == "blob":
        second.files[1]["new_blob"] = "0" * 40
    elif conflict == "missing":
        second.contents.clear()
    elif conflict == "line":
        second.contents["head", TEST] = "assert other()"
    elif conflict == "basis":
        second.identity["merge_base_sha"] = "b" * 40
    elif conflict == "count":
        second.expected_files = 5
    elif conflict == "incomplete":
        second.files[1]["acquisition"] = "partial"
    elif conflict == "sensitive":
        second.files[1]["previous_path"] = ".env"
    row = recheck(second, origin)
    assert row["status"] == "unresolved"
    assert not row["citations"]


def test_new_literal_line_only():
    first = fixture(1, {SOURCE: "mode = 'old'"})
    origin = confirm(first, request("change_text", contains="mode = 'new'"))
    for body in ["# mode = 'new'", "mode = 'old'", "MODE = 'new'"]:
        assert recheck(fixture(2, {SOURCE: body}), origin)["status"] == "unresolved"
    assert recheck(fixture(2, {SOURCE: "mode = 'new'"}), origin)["status"] == "resolved"


def test_path_removal_requires_complete_unchanged_comparison_base_and_no_rename():
    origin = confirm(fixture(1, {SOURCE: "new"}), request("remove_change"))
    revised = fixture(2, {OTHER: "assert url"})
    row = recheck(revised, origin)
    assert row["status"] == "resolved" and not row["citations"]
    assert row["inventory_proof"]["absent_path"] == SOURCE
    revised.files[0]["previous_path"] = SOURCE
    assert recheck(revised, origin)["status"] == "unresolved"
    assert recheck(fixture(2, {}, merge="e"), origin)["status"] == "unresolved"
