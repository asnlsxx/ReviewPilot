"""Replay GitHub-shaped snapshots through the actual planner. Model counts here are synthetic."""

import hashlib
import json

import httpx
import pytest

from pr_agent.reviewpilot import ci, deepseek, github_fetch
from pr_agent.reviewpilot.ci_card import MARKER
from tests.unittest.reviewpilot import test_github_fetch as gh

FIRST = "d" * 40
SECOND = "e" * 40


@pytest.fixture
def infer(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(github_fetch, "ENV_FILE", tmp_path / "absent")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "Org/demo")
    monkeypatch.setenv("GITHUB_RUN_ID", "121")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")

    async def chat(model, messages, meter, *, tools=None, output=0, reasoning=False, stage=None):
        assert model == deepseek.DEFAULT_MODEL and not tools
        data = json.loads(messages[1]["content"])
        if stage == "investigate":
            assert data["task"] == "behavior_test" and data["kind"] == "contract"
            meter.reserve(model_calls=1, input_tokens=100, output_tokens=30)
            meter.finish(reserved=(100, 30), actual=(100, 30))
            return dict(content=json.dumps(dict(
                status="gap", scenario="省略计价单位时，应明确拒绝调用还是沿用默认币种。",
                source_read_ids=[c["read_id"] for c in data["source"]], test_read_ids=[])))
        rows = data["files"]
        # Keep the planner submission list separate from the investigator's ledger.
        sent.append([r["path"] for r in rows])
        count = 90 * len(rows)
        meter.reserve(model_calls=1, input_tokens=count, output_tokens=10)
        meter.finish(reserved=(count, 10), actual=(count, 10))
        return dict(content=json.dumps({r["id"]: dict(scope="core", reason="更新事件处理。") for r in rows}))

    monkeypatch.setattr(deepseek, "chat", chat)
    return sent


async def capture(monkeypatch, tmp_path, head):
    monkeypatch.setattr(gh, "HEAD", head)
    server = gh.Server()
    server.change("app.py", after=b"result = handle(delivery)\n")
    if head == FIRST:
        server.change("quote.py", before=b"def quote(amount, unit='EUR'):\n", after=b"def quote(amount, unit):\n")
        server.change("web/pnpm-lock.yaml", after=b"lockfileVersion: 9\n", added=True)
    else:
        server.change("tests/test_app.py", after=b"self.assertTrue(handle(delivery))\n", added=True)
    result = await github_fetch.fetch_public_pr(gh.URL, tmp_path, transport=httpx.MockTransport(server.serve))
    return result.directory


def args(out, head, directory, *extra):
    return ci.parser().parse_args(["--pr-url", gh.URL, "--output", str(out), "--head", head,
                                   "--snapshot", str(directory), *map(str, extra)])


def read(path):
    return path.read_text(encoding="utf-8")


async def test_artifacts_rebuild_history_and_meter_same_commit_control(tmp_path, monkeypatch, infer):
    v1, v2 = tmp_path / "first", tmp_path / "second"
    decision = tmp_path / "approved.json"
    decision.write_text(json.dumps(dict(requests=[
        dict(id="retry", kind="add_test", path="app.py", test_path="tests/test_app.py",
             contains="self.assertTrue(handle(delivery))"),
        dict(id="lock", kind="remove_change", path="web/pnpm-lock.yaml"),
        dict(id="defaults", kind="add_test", path="quote.py", test_path="tests/test_app.py", contains="quote(1)"),
    ])), encoding="utf-8")
    snap = await capture(monkeypatch, tmp_path, FIRST)
    (snap / "unrelated.txt").write_text("Never package this", encoding="utf-8")
    initial = await ci.run(args(v1, FIRST, snap, "--decisions", decision))
    assert initial["routing"]["ledger"][1]["usage"]["model_calls"] == 1
    assert any(a["code"] == "test_gap" and a["paths"] == ["quote.py"] for a in initial["alerts"])
    assert not (v1 / "capture/unrelated.txt").exists()
    assert not list(v1.rglob("*.sqlite3"))
    assert json.loads(read(v1 / "decisions.json"))["expected_revision"] == 0
    card = read(v1 / "comment.md")
    assert card.startswith(MARKER) and card.count(MARKER) == 1
    assert "`quote` now requires `unit`" in card
    assert "checks `handle(delivery)` returns `True`" in card
    assert f"/blob/{FIRST}/quote.py#L1" in card
    assert f"reviewpilot-{FIRST}" in card and "/actions/runs/121" in card
    assert "--sha256 " + hashlib.sha256((v1 / "review-plan.json").read_bytes()).hexdigest() in card
    updated = await capture(monkeypatch, tmp_path, SECOND)
    plan = await ci.run(args(v2, SECOND, updated, "--previous", v1, "--previous-head", FIRST, "--compare-full"))
    full = json.loads(read(v2 / "full-plan.json"))
    comparison = json.loads(read(v2 / "compare.json"))
    assert ci.compare(plan, full) == comparison
    assert comparison["reused"] == ["app.py"] and comparison["submitted"] == ["tests/test_app.py"]
    assert comparison["incremental_tokens"] == 100 and comparison["full_tokens"] == 190
    assert comparison["saved_percent"] == 47.37
    assert [r["status"] for r in plan["iteration"]["requests"]] == ["resolved", "resolved", "partial"]
    assert "app.py" in plan["iteration"]["changes"]["stale"]
    assert len(infer) == 3
    assert not list(v2.rglob("*.sqlite3"))
    card = read(v2 / "comment.md")
    assert "2/3 follow-ups matched" in card and "47.37% fewer" in card
    assert f"/blob/{SECOND}/tests/test_app.py#L1" in card
    assert "`web/pnpm-lock.yaml` is no longer in the diff" in card
    assert "Partially addressed" in card
    full["usage"]["metering"] = "estimated"
    with pytest.raises(ValueError, match="provider usage"):
        ci.compare(plan, full)


async def test_wrong_head_or_modified_previous_decisions_fail_before_model(tmp_path, monkeypatch, infer):
    snap = await capture(monkeypatch, tmp_path, FIRST)
    with pytest.raises(ValueError, match="event"):
        await ci.run(args(tmp_path / "wrong", SECOND, snap))
    assert not infer
    v1 = tmp_path / "v1"
    await ci.run(args(v1, FIRST, snap))
    second = await capture(monkeypatch, tmp_path, SECOND)
    with pytest.raises(ValueError, match="event"):
        await ci.run(args(tmp_path / "wrong-parent", SECOND, second, "--previous", v1, "--previous-head", "f" * 40))
    (v1 / "decisions.json").write_text(json.dumps(dict(
        head_sha=FIRST, states=[dict(path="app.py", status="reviewed")],
    )), encoding="utf-8")
    with pytest.raises(ValueError, match="decisions"):
        await ci.run(args(tmp_path / "changed", SECOND, second, "--previous", v1, "--previous-head", FIRST))
    assert len(infer) == 1


async def test_no_inference_rehearsal_keeps_card_honest(tmp_path, monkeypatch, infer):
    snap = await capture(monkeypatch, tmp_path, SECOND)
    out = tmp_path / "out"
    await ci.run(args(out, SECOND, snap, "--rules-only"))
    card = read(out / "comment.md")
    assert "Incomplete review" in card and "not fully read" in card and not infer
    assert "Ready for review" not in card and "fewer tokens" not in card
    with pytest.raises(ValueError, match="empty"):
        await ci.run(args(out, SECOND, snap))
