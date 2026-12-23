"""The page fallback must prove the captured base actually is the merge base."""

import hashlib
import json

import pytest

from pr_agent.reviewpilot.snapshot import load_snapshot
from scripts.reviewpilot_pages import observe


def _save(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


@pytest.fixture
def capture(tmp_path):
    root = tmp_path / "snapshot"
    root.mkdir()
    web = "https://github.com/org/p"
    old, new = "a" * 40, "b" * 40
    pr = dict(url="https://api.github.com/repos/org/p/pulls/8", number=8, title="PR title ", body="foo\r\n&bar",
              base=dict(sha=old, repo=dict(full_name="org/p")), head=dict(sha=new), commits=1,
              changed_files=1, additions=1, deletions=1)
    _save(root / "pr.json", pr)
    layout = dict(number=8, title=pr["title"], baseSha=old, headSha=new, commitsCount=1)
    data = json.dumps({"payload": {"pullRequestsLayoutRoute": {"pullRequest": layout}}})
    page = tmp_path / "pr.html"
    page.write_bytes((f'<meta property="og:url" content="{web}/pull/8">'
                      '<clipboard-copy data-dd-action-name="pr.description.copy_markdown" value="foo\r\n&amp;bar">'
                      f'<script type="application/json">{data}</script>').encode())
    commit = dict(oid=new, url="/org/p/commit/" + new, parents=[old])
    detail = json.dumps({"payload": {"commitRoute": {"commit": commit}}})
    head = tmp_path / "head.html"
    head.write_text(f'<script type="application/json">{detail}</script>', encoding="utf-8")
    state = observe(page, [head])
    _save(root / "github-pages.json", state)
    sources = []
    for side, text, sha in (("base", b"old\n", old), ("head", b"new\n", new)):
        (root / side).write_bytes(text)
        blob = hashlib.sha1(b"blob 4\0" + text, usedforsecurity=False).hexdigest()
        sources.append(dict(side=side, path="x", blob_sha=blob, local=side, commit_sha=sha))
    _save(root / "sources.json", sources)
    patch = "@@ -1 +1 @@\n-old\n+new"
    _save(root / "files.json", [dict(sha=sources[1]["blob_sha"], filename="x", status="modified", additions=1,
                                     deletions=1, changes=2, patch=patch)])
    (root / "review.diff").write_text(f"diff --git a/x b/x\n--- a/x\n+++ b/x\n{patch}\n", encoding="utf-8")
    return root, state


def test_page_observation_records_distinct_provenance(capture):
    root, _ = capture
    snap = load_snapshot(root)
    assert snap.identity["merge_base_sha"] == snap.identity["base_sha"]
    assert snap.warnings and snap.files[0]["acquisition"] == "complete"


@pytest.mark.parametrize("fault", ["missing", "branch", "base", "body", "count", "source", "mixed", "patch"])
def test_page_observation_fails_closed(capture, fault):
    root, state = capture
    if fault == "missing":
        state["commits"].clear()
    elif fault == "branch":
        state["commits"][0]["parents"].append("f" * 40)
    elif fault == "base":
        state["commits"][0]["parents"][0] = "f" * 40
    elif fault == "body":
        state["pull_request"]["body"] = "changed"
    elif fault == "count":
        state["pull_request"]["commitsCount"] = 2
    elif fault == "source":
        _save(root / "sources.json", [])
    elif fault == "mixed":
        _save(root / "compare.json", {})
    elif fault == "patch":
        (root / "review.diff").write_text("", encoding="utf-8")
    _save(root / "github-pages.json", state)
    with pytest.raises(ValueError):
        load_snapshot(root)
