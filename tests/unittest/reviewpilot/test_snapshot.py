import hashlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from pr_agent.reviewpilot import snapshot

BASE = "a" * 40
HEAD = "b" * 40
MERGE = "c" * 40
API = "https://api.github.com/repos/owner/demo"
PATCH = "diff --git a/app.txt b/app.txt\n--- a/app.txt\n+++ b/app.txt\n@@ -1 +1 @@\n-old\n+new\n"


def _blob(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()


@pytest.fixture
def capture(monkeypatch):
    pr = {
        "url": f"{API}/pulls/42", "number": 42, "title": "A change", "body": None,
        "base": {"sha": BASE, "repo": {"full_name": "owner/demo"}}, "head": {"sha": HEAD},
        "changed_files": 1, "additions": 1, "deletions": 1,
    }
    data = {
        "pr.json": pr, "pr-verify.json": deepcopy(pr),
        "compare.json": {"url": f"{API}/compare/{BASE}...{HEAD}", "base_commit": {"sha": BASE},
                         "merge_base_commit": {"sha": MERGE}},
        "files.json": [{"filename": "app.txt", "sha": _blob(b"new\n"), "status": "modified",
                        "additions": 1, "deletions": 1, "changes": 2}],
        "review.diff": PATCH.encode(),
        "sources.json": [],
    }
    # In a three-dot diff, the old side can differ from the current target branch.
    for side, commit, raw in (("base", BASE, b"later\n"), ("merge_base", MERGE, b"old\n"), ("head", HEAD, b"new\n")):
        data[side] = raw
        data["sources.json"].append({"side": side, "commit_sha": commit, "path": "app.txt",
                                     "local": side, "blob_sha": _blob(raw)})

    def read(root, name):
        value = data[name]
        return value if isinstance(value, bytes) else json.dumps(value).encode()

    monkeypatch.setattr(snapshot, "_read", read)
    return data


def test_verify_sources_and_raw_patch_without_api_patch(capture):
    capture["review.diff"] = PATCH.replace("\n", "\r\n").encode()
    result = snapshot.load_snapshot(".")
    assert result.expected_files == 1
    assert result.body == ""
    assert result.identity["merge_base_sha"] == MERGE
    assert result.identity["metadata_sha256"] == hashlib.sha256(b"A change\n\n").hexdigest()
    assert result.contents["base", "app.txt"] == "later\n"
    assert result.patches == {"app.txt": PATCH}
    assert result.files == [{"path": "app.txt", "change": "modified", "old_blob": _blob(b"old\n"),
                             "new_blob": _blob(b"new\n"), "patch_sha256": hashlib.sha256(PATCH.encode()).hexdigest(),
                             "added": 1, "removed": 1, "acquisition": "complete"}]
    assert "omitted patch" in result.warnings[0]


@pytest.mark.parametrize(("file", "field", "value"), [
    ("pr-verify.json", "body", "new description"),
    ("pr-verify.json", "changed_files", 2),
    ("pr-verify.json", "number", 43),
    ("pr-verify.json", "head", {"sha": "d" * 40}),
    ("compare.json", "base_commit", {"sha": MERGE}),
    ("compare.json", "url", f"{API}/compare/{BASE}...{MERGE}"),
    ("compare.json", "files", [{"filename": "other.txt"}]),
    ("files.json", "filename", "other.txt"),
    ("files.json", "filename", "a/../app.txt"),
    ("files.json", "changes", 3),
    ("files.json", "sha", "d" * 40),
    ("files.json", "patch", "@@ -1 +1 @@\n-old\n+altered"),
    ("sources.json", "commit_sha", HEAD),
    ("sources.json", "blob_sha", "0" * 40),
    ("sources.json", "side", "outside"),
    ("sources.json", "local", "pr.json"),
])
def test_inconsistent_capture_is_rejected(capture, file, field, value):
    target = capture[file]
    if isinstance(target, list):
        target = target[0]
    target[field] = value
    with pytest.raises(ValueError):
        snapshot.load_snapshot(".")


@pytest.mark.parametrize("raw", [
    PATCH * 2, PATCH + "injected text\n", PATCH.replace("a/app.txt", "a/other.txt", 1),
    PATCH.replace("--- a/app", "--- a/x"), PATCH.replace("+new", "+wrong"), PATCH.replace("-old", "-unrelated"),
    PATCH.replace("+new\n", ""), PATCH.replace("--- a/app", "index abcd..abcd 100644\n--- a/app"),
    PATCH.replace("--- a/app", "unexpected metadata\n--- a/app"),
])
def test_reject_unmatched_truncated_or_modified_patch(capture, raw):
    capture["review.diff"] = raw.encode()
    with pytest.raises(ValueError):
        snapshot.load_snapshot(".")


def test_missing_raw_diff_keeps_inventory(capture):
    capture["review.diff"] = b""
    result = snapshot.load_snapshot(".")
    assert result.files[0]["acquisition"] == "missing"
    assert result.files[0]["patch_sha256"] is None
    assert result.warnings and not result.patches


def test_cannot_verify_missing_api_patch_without_captured_blob(capture):
    capture["sources.json"].pop()
    result = snapshot.load_snapshot(".")
    assert result.files[0]["acquisition"] == "partial"
    assert not result.patches and result.warnings


@pytest.mark.parametrize("change", ["renamed", "removed", "added"])
def test_non_modified_files_keep_history(capture, change):
    file = capture["files.json"][0]
    added, removed = int(change == "added"), int(change == "removed")
    file.update(status=change, additions=added, deletions=removed, changes=added + removed)
    for name in ("pr.json", "pr-verify.json"):
        capture[name].update(additions=added, deletions=removed)
    if change == "renamed":
        file.update(previous_filename="old.txt", sha=_blob(b"old\n"))
        capture["sources.json"][1]["path"] = "old.txt"
        capture["sources.json"][2]["blob_sha"] = file["sha"]
        capture["head"] = b"old\n"
        capture["review.diff"] = (b"diff --git a/old.txt b/app.txt\nsimilarity index 100%\n"
                                  b"rename from old.txt\nrename to app.txt\n")
    elif change == "removed":
        file["sha"] = _blob(b"old\n")
        capture["sources.json"].pop()
        capture["review.diff"] = (b"diff --git a/app.txt b/app.txt\ndeleted file mode 100644\n"
                                  b"--- a/app.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n")
    else:
        capture["sources.json"].pop(1)
        capture["review.diff"] = (b"diff --git a/app.txt b/app.txt\nnew file mode 100644\n"
                                  b"--- /dev/null\n+++ b/app.txt\n@@ -0,0 +1 @@\n+new\n")
    entry = snapshot.load_snapshot(".").files[0]
    assert entry["acquisition"] == "complete"
    assert (entry["old_blob"] is None) == (change == "added")
    assert (entry["new_blob"] is None) == (change == "removed")
    if change == "renamed":
        assert entry["previous_path"] == "old.txt"


@pytest.mark.parametrize("file", ["sources.json", "files.json"])
def test_duplicate_manifest_path(capture, file):
    capture[file].append(capture[file][0].copy())
    if file == "files.json":
        for meta in ("pr.json", "pr-verify.json"):
            capture[meta]["changed_files"] = 2
    with pytest.raises(ValueError, match="Duplicate"):
        snapshot.load_snapshot(".")


def test_duplicate_json_field(capture):
    capture["pr.json"] = b'{"number": 1, "number": 2}'
    with pytest.raises(ValueError, match="Duplicate JSON field"):
        snapshot.load_snapshot(".")


@pytest.mark.parametrize("name", ["../x", r"..\x", "/etc", r"C:\file", "alias:stream", "a\nx", "nested/name", "NUL"])
def test_reject_unsafe_local_name_before_open(name):
    with pytest.raises(ValueError):
        snapshot._read(Path("."), name)


def test_reject_linked_source(monkeypatch):
    monkeypatch.setattr(Path, "lstat", lambda self: SimpleNamespace(st_mode=0o120777))
    with pytest.raises(ValueError, match="without links"):
        snapshot._read(Path("."), "local")
