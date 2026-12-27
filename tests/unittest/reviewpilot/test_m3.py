"""Integration tests for M3 selection, budget, calibration and evidence reuse. No network."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from pr_agent.reviewpilot import deepseek, pipeline
from pr_agent.reviewpilot.runtime import Stop
from pr_agent.reviewpilot.snapshot import Snapshot, _earlier_version, _verify_patch


def make_snapshot(paths, extra=None):
    identity = dict(repo="demo/core", pr=42, base_sha="a" * 40, head_sha="b" * 40, merge_base_sha="a" * 40,
                    metadata_sha256="c" * 64)
    patches, files, sources = {}, [], {}
    for path in paths:
        workflow = path.startswith(".github/")
        old = "- uses: demo/check@v1" if workflow else "import old_name"
        new = "- uses: demo/check@v2" if workflow else "import new_name"
        if extra and path in extra:
            new = extra[path]
        added = new.count("\n") + 1
        header = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        body = "\n".join("+" + line for line in new.split("\n"))
        patch = f"{header}@@ -1 +1,{added} @@\n-{old}\n{body}\n"
        patches[path] = patch
        sources["head", path] = new + "\n"
        sources["base", path] = old + "\n"
        files.append(dict(path=path, change="modified", acquisition="complete", old_blob="d" * 40,
                          new_blob="e" * 40, patch_sha256=hashlib.sha256(patch.encode()).hexdigest(),
                          added=added, removed=1))
    return Snapshot(identity, "Update imports", "", files, patches, sources, [], len(files))


@pytest.fixture
def inference(monkeypatch):
    requests = []

    async def chat(model, messages, meter, *, tools=None, output=0, reasoning=False):
        requests.append((model, messages))
        meter.reserve(model_calls=1, input_tokens=50, output_tokens=10)
        meter.finish(reserved=(50, 10), actual=(50, 10))
        if reasoning:
            assert model == deepseek.DEFAULT_MODEL
            raise Stop("timeout")
        if tools:
            if messages[-1]["role"] == "tool":
                return dict(content='{"read_id":"r1"}')
            args = json.loads(messages[1]["content"])["suggested_read"]
            return dict(content=None, tool_calls=[dict(type="function", id="one",
                        function=dict(name="read_file", arguments=json.dumps(args)))])
        rows = json.loads(messages[1]["content"])["files"]
        return dict(content=json.dumps({r["id"]: dict(scope="core", reason="检查兼容性。") for r in rows}))

    monkeypatch.setattr(deepseek, "chat", chat)
    return requests


async def run(monkeypatch, snap, **kwargs):
    monkeypatch.setattr(pipeline, "load_snapshot", lambda _: snap)
    return await pipeline.build_plan(".", model=deepseek.DEFAULT_MODEL, **kwargs)


async def test_100_peers_preserve_coverage_and_budget(monkeypatch, inference):
    paths = [f"demo/module{i:03}.py" for i in range(101)]
    snap = make_snapshot(paths, {paths[-1]: "import new_name\nrun_extra()"})
    plan = await run(monkeypatch, snap)
    assert [model for model, _ in inference] == ["deepseek-flash", "deepseek-flash"]
    assert plan["routing"]["ledger"][-1]["model"] == "deepseek-flash"
    assert {f["path"] for f in json.loads(inference[0][1][1]["content"])["files"]} == {paths[0], paths[-1]}
    assert plan["groups"][0]["exceptions"] == [paths[-1]]
    assert len(plan["compression"]["representatives"]) == 99
    assert sum(f["method"] == "sample" and f["model_input"] == "none" for f in plan["files"]) == 99
    assert plan["routing"]["dispute"]["stop_reason"] == "timeout"
    assert plan["readiness"] == "needs_context"
    assert plan["usage"]["input_tokens"] == 100
    plan["usage"]["input_tokens"] += 1
    with pytest.raises(ValueError, match="ledger"):
        pipeline.validate_plan(plan)


async def test_risk_isolation_is_replayable_and_only_safe_peers_accept(monkeypatch, inference, tmp_path):
    from pr_agent.reviewpilot.api import Decision, check_samples
    from pr_agent.reviewpilot.import_plan import _verify
    from pr_agent.reviewpilot.store import ReviewStore

    risky, lead, peer, other, outlier = paths = ["auth.py", "b.py", "c.py", "d.py", "extra.py"]
    snap = make_snapshot(paths, {outlier: "import new_name\nvalidate()"})
    db = tmp_path / "states.sqlite3"
    plan = await run(monkeypatch, snap, route="single", db=db)
    assert {row["path"] for row in json.loads(inference[0][1][1]["content"])["files"]} == {lead, risky, outlier}
    assert plan["compression"]["representatives"] == {peer: lead, other: lead}
    pattern, = (g for g in plan["groups"] if g["samples"])
    assert pattern["samples"] == [lead] and pattern["exceptions"] == [outlier] and risky not in pattern["paths"]
    _verify(plan, SimpleNamespace(snapshot=snap, decisions=None), {}, {}, {})

    accept = [Decision(path=p, status="accepted") for p in (peer, other)]
    with pytest.raises(ValueError, match="not_eligible"):
        check_samples(plan, [Decision(path=lead, status="reviewed"), *accept])
    store = ReviewStore(db)
    save = dict(head_sha=snap.identity["head_sha"], states=[dict(path=lead, status="reviewed")], requests=[])
    plan["iteration"] = store.record(snap, plan, save)
    check_samples(plan, accept)
    for path in (risky, outlier, lead):
        with pytest.raises(ValueError, match="not_eligible"):
            check_samples(plan, [*accept, Decision(path=path, status="accepted")])
        with pytest.raises(ValueError, match="sample-eligible"):
            store.record(snap, plan, dict(save, states=[dict(path=path, status="accepted")]))
    iteration = store.record(snap, plan, dict(save, states=[row.model_dump() for row in accept]))
    assert {s["path"] for s in iteration["states"] if s["status"] == "accepted"} == {peer, other}


async def test_failed_representative_cannot_unlock_or_credit_omitted_peers(monkeypatch, tmp_path):
    from pr_agent.reviewpilot.coverage import plan_coverage
    from pr_agent.reviewpilot.import_plan import _verify

    async def timeout(*args, **kwargs):
        raise Stop("timeout")

    monkeypatch.setattr(deepseek, "chat", timeout)
    snap = make_snapshot(["auth.py", "b.py", "c.py", "d.py"])
    plan = await run(monkeypatch, snap, route="single", db=tmp_path / "states.sqlite3")
    # Preserve the original submission map for offline reconstruction, even on failure.
    assert plan["compression"]["representatives"] == {"c.py": "b.py", "d.py": "b.py"}
    assert all(f["method"] == "inspect" for f in plan["files"])
    assert plan_coverage(plan)["counts"]["sampled"] == 0
    _verify(plan, SimpleNamespace(snapshot=snap, decisions=None), {}, {}, {})


async def test_single_policy_does_not_escalate(monkeypatch, inference):
    paths = [f"lib/m{i}.py" for i in range(25)]
    plan = await run(monkeypatch, make_snapshot(paths, {paths[-1]: "import new_name\ncheck()"}), route="single")
    assert len(inference) == 1
    assert plan["routing"]["dispute"]["status"] == "disabled"
    assert plan["routing"]["ledger"][-1]["usage"]["model_calls"] == 0


async def test_same_kind_config_is_verified_per_path(monkeypatch, inference):
    paths = [f".github/workflows/check{i}.yml" for i in range(3)]
    snap = make_snapshot(paths)
    plan = await run(monkeypatch, snap)
    assert len(inference) == 3
    assert len(plan["draft"]) == 1
    assert [e["citations"][0]["path"] for e in plan["evidence"]] == paths
    assert [e["usage"]["model_calls"] for e in plan["evidence"]] == [2, 0, 0]
    assert len([a for a in plan["alerts"] if a["code"] == "critical_config"]) == 1
    del snap.contents["head", paths[2]]
    other = await run(monkeypatch, snap)
    # The old line still exists, but cannot corroborate a claim about the new value.
    assert other["evidence"][-1]["stop_reason"] == "insufficient_evidence"
    assert not other["evidence"][-1]["citations"]
    del snap.contents["base", paths[2]]
    other = await run(monkeypatch, snap)
    assert other["evidence"][-1]["stop_reason"] == "read_error"
    assert not other["evidence"][-1]["citations"]


async def test_different_new_config_value_never_batched(monkeypatch, inference):
    paths = [f".github/workflows/check{i}.yml" for i in range(2)]
    snap = make_snapshot(paths, {paths[-1]: "- uses: demo/check@v3"})
    plan = await run(monkeypatch, snap)
    assert len(inference) == 5
    assert not any("batch_from" in ev for ev in plan["evidence"])


async def test_real_db_reuse_requires_same_metadata_and_patch(monkeypatch, tmp_path, inference):
    snap = make_snapshot(["app.py", "tests/test_app.py"])
    db = tmp_path / "history.sqlite3"
    first = await run(monkeypatch, snap, db=db)
    assert first["readiness"] == "ready" and not first["draft"]
    snap.identity["head_sha"] = "3" * 40
    second = await run(monkeypatch, snap, db=db)
    assert second["compression"]["reused"] == ["app.py", "tests/test_app.py"]
    assert second["usage"]["model_calls"] == 0
    snap.identity.update(head_sha="4" * 40, metadata_sha256="5" * 64)
    third = await run(monkeypatch, snap, db=db)
    assert third["compression"]["reused"] == [] and len(inference) == 2


@pytest.mark.parametrize("title,content,code", [
    ("Docs-only: clarify syntax", "from another import path", "docs_contract"),
    ("Routine change", "<<<<<<< HEAD\nold()\n=======\nnew()\n>>>>>>> fix", "merge_markers"),
])
async def test_red_requires_a_concrete_conflict(monkeypatch, inference, title, content, code):
    snap = make_snapshot(["main.py"], {"main.py": content})
    snap.title = title
    plan = await run(monkeypatch, snap)
    assert plan["readiness"] == "rework"
    assert [row["code"] for row in plan["alerts"] if row["level"] == "blocker"] == [code]


def test_alternative_hunk_boundaries_require_two_sources_and_identical_coordinates():
    entry = dict(path="x", change="modified", added=1, removed=1)
    raw = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,3 +1,3 @@\n before\n-old\n+new\n end\n"
    sources = {("head", "x"): "before\nnew\nend\n", ("base", "x"): "before\nold\nend\n"}
    api = "@@ -2 +2 @@\n-old\n+new"
    assert _verify_patch(raw, entry, api, sources, True) == "complete"
    for other in (api.replace("-2", "-1"), api.replace("new", "fake"), api + "\njunk"):
        with pytest.raises(ValueError):
            _verify_patch(raw, entry, other, sources, True)
    with pytest.raises(ValueError):
        _verify_patch(raw, entry, api, {("head", "x"): sources["head", "x"]}, True)


def test_earlier_context_cannot_contain_future_messages(tmp_path):
    base, early, final = ("a" * 40, "b" * 40, "c" * 40)
    commits = [dict(sha=early, parents=[dict(sha=base)], commit=dict(message="Fix upload")),
               dict(sha=final, parents=[dict(sha=early)], commit=dict(message="Future test"))]
    api = "https://api.github.com/repos/demo/core"
    raw = dict(number=1, title="Future PR title", body="Subsequent change", commits=2, url=api + "/pulls/1",
               base=dict(repo=dict(full_name="demo/core"), sha=base), head=dict(sha=final))
    cmp = dict(url=f"{api}/compare/{base}...{early}", base_commit=dict(sha=base), merge_base_commit=dict(sha=base),
               files=[dict(additions=1, deletions=2)])
    final_id = dict(repo="demo/core", head_sha=final, merge_base_sha=base)
    path = tmp_path / "commits.json"
    path.write_text(json.dumps(commits), encoding="utf-8")
    pr, ident, _ = _earlier_version(tmp_path, raw, final_id, cmp)
    assert ident["head_sha"] == early and pr["title"] == "Fix upload" and not pr["body"]
    commits[-1]["parents"] = [dict(sha=base)]
    path.write_text(json.dumps(commits), encoding="utf-8")
    with pytest.raises(ValueError, match="ancestor"):
        _earlier_version(tmp_path, raw, final_id, cmp)
