"""Check interactive replay and failure isolation with extracted two-revision Actions artifacts."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pr_agent.reviewpilot import api, ci, import_plan
from pr_agent.reviewpilot.store import ReviewStore
from pr_agent.reviewpilot.workbench import JobStore
from tests.unittest.reviewpilot.test_ci import FIRST, SECOND, args, capture
from tests.unittest.reviewpilot.test_ci import infer as infer

ROOT = "/api/v1/jobs"


@pytest.fixture
async def pair(tmp_path, monkeypatch, infer):
    first, last = tmp_path / "first", tmp_path / "last"
    decision = tmp_path / "approved.json"
    decision.write_text(json.dumps(dict(requests=[
        dict(id="retry", kind="add_test", path="app.py", test_path="tests/test_app.py",
             contains="self.assertTrue(handle(delivery))"),
        dict(id="lock", kind="remove_change", path="web/pnpm-lock.yaml"),
    ])), encoding="utf-8")
    await ci.run(args(first, FIRST, await capture(monkeypatch, tmp_path, FIRST), "--decisions", decision))
    await ci.run(args(last, SECOND, await capture(monkeypatch, tmp_path, SECOND), "--previous", first,
                      "--previous-head", FIRST, "--compare-full"))
    first.rename(last / "previous")
    assert len(infer) == 3

    async def deny(*args, **kwargs):
        pytest.fail("No requests permitted during an offline import")

    monkeypatch.setattr(import_plan, "fetch_public_pr", deny)
    return last / "review-plan.json", tmp_path / "home"


def client(home):
    return TestClient(api.create_app(home, seed=False), base_url="http://127.0.0.1", client=("127.0.0.1", 1000))


def read(path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


async def test_one_command_two_versions_working_diff_sources_and_editing(pair, infer):
    path, home = pair
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    first, last = await import_plan.import_plan(path, home=home, sha256=checksum)
    assert len(infer) == 3
    # The workbench must not retain paths into the user's extracted ZIP.
    path.parent.rename(path.parent.with_name("archived"))
    with client(home) as web:
        current, prior = web.get(ROOT).json()["jobs"]
        assert (current["id"], current["version"], current["read_only"]) == (last, 2, False)
        assert (prior["id"], prior["version"], prior["read_only"]) == (first, 1, True)
        assert current["comparison"]["reused"] == ["app.py"]
        assert web.get(f"{ROOT}/{first}/diff", params={"path": "quote.py"}).json()["diff"]
        prefix = f"{ROOT}/{last}"
        plan = web.get(prefix + "/plan").json()
        assert plan["snapshot_verified"] and plan["coverage"]["complete"]
        test, lock = plan["iteration"]["requests"]
        assert test["status"] == lock["status"] == "resolved"
        cite = test["citations"][0]
        query = {k: cite[k] for k in ("path", "side", "start_line", "end_line")}
        assert web.get(prefix + "/source", params=query).json()["commit_sha"] == SECOND
        body = dict(head_sha=SECOND, expected_revision=2, states=[dict(path="app.py", status="reviewed")])
        assert web.post(prefix + "/decisions", json=body).status_code == 200
        assert web.post(f"{ROOT}/{first}/decisions", json=body).status_code == 409
    with client(home) as web:
        assert web.get(prefix + "/plan").json()["iteration"]["revision"] == 3


async def test_idempotence_and_live_writer_keep_existing_local_edits(pair):
    path, home = pair
    original = path.parent / "previous/review-plan.json"
    with client(home) as web:
        queue = JobStore(home)
        pending = queue.enqueue("Other/tool", 21)
        first, = await import_plan.import_plan(original, home=home)
        prefix = f"{ROOT}/{first}"
        note = dict(expected_revision=0, draft_en="My local note")
        assert web.post(prefix + "/workspace", json=note).status_code == 200
        body = dict(head_sha=FIRST, expected_revision=1, states=[dict(path="app.py", status="reviewed")])
        assert web.post(prefix + "/decisions", json=body).status_code == 200
        ids = await import_plan.import_plan(path, home=home)
        assert ids[0] == first and await import_plan.import_plan(path, home=home) == ids
        assert web.get(prefix + "/plan").json()["workspace"]["draft_en"] == "My local note"
        assert web.get(f"{ROOT}/{pending}").json()["status"] == "queued"
        assert len(web.get(ROOT).json()["jobs"]) == 3
        latest = web.get(f"{ROOT}/{ids[-1]}/plan").json()["iteration"]
        assert latest["revision"] == 3
        assert next(s for s in latest["states"] if s["path"] == "app.py")["previous_status"] == "reviewed"


async def test_sequential_restore_requires_matching_parent_and_rejects_backwards_import(pair, tmp_path):
    path, home = pair
    first = tmp_path / "prior"
    (path.parent / "previous").rename(first)
    with pytest.raises(ValueError, match="preceding"):
        await import_plan.import_plan(path, home=home)
    v1, = await import_plan.import_plan(first / path.name, home=home)
    v2, = await import_plan.import_plan(path, home=home)
    assert await import_plan.import_plan(first / path.name, home=home) == [v1]
    latest, old = JobStore(home).list()
    assert old["read_only"] and latest["id"] == v2 and not latest["read_only"]


@pytest.mark.parametrize("variant", ["gate", "request", "proof", "cost", "cache", "parent"])
async def test_bad_second_review_never_leaves_partial_import(pair, variant):
    path, home = pair
    record = read(path)
    if variant == "gate":
        record["review_gate"] = "rework"
    if variant == "request":
        record["iteration"]["requests"][0]["citations"][0]["excerpt"] = "not the source"
    if variant == "proof":
        record["iteration"]["requests"][1]["inventory_proof"]["absent_path"] = "not_the_file.md"
    if variant == "cache":
        record["compression"]["incremental"]["origins"]["app.py"] = SECOND
    if variant == "parent":
        record["iteration"]["previous_head_sha"] = "f" * 40
    if variant == "cost":
        comparison = path.parent / "compare.json"
        save(comparison, dict(read(comparison), full_tokens=900000))
    save(path, record)
    with pytest.raises(ValueError):
        await import_plan.import_plan(path, home=home)
    assert not list((home / "snapshots").iterdir())
    if (home / "workbench.sqlite3").exists():
        assert not JobStore(home).list()
        assert ReviewStore(home / "history.sqlite3").latest("Org/demo", 12) is None


async def test_reject_digests_foreign_files_and_busy_jobs(pair, tmp_path):
    path, home = pair
    with pytest.raises(ValueError, match="digest"):
        await import_plan.import_plan(path, sha256="0" * 64, home=home)
    queue = JobStore(home)
    queue.initialize()
    pending = queue.enqueue("org/demo", 12)
    with pytest.raises(ValueError, match="in progress"):
        await import_plan.import_plan(path, home=home)
    assert queue.list()[0]["id"] == pending
    checkout = path.parent / "capture"
    # No sqlite from the artifact is ever attached to the local workbench.
    with closing(sqlite3.connect(checkout / "history.sqlite3")) as connection:
        connection.execute("CREATE TABLE alien (item)")
    with pytest.raises(ValueError, match="Unexpected capture"):
        await import_plan.import_plan(path, home=tmp_path / "other")
    (checkout / "history.sqlite3").rename(path.parent / "history.sqlite3")
    (checkout / "review.diff").write_bytes(b"forged")
    with pytest.raises(ValueError, match="Capture digest"):
        await import_plan.import_plan(path, home=tmp_path / "other")


async def test_refetch_only_matching_public_head_and_reject_unsafe_paths(pair, tmp_path, monkeypatch):
    path, home = pair
    folder = path.parent / "previous"
    original = folder / path.name
    plan = read(original)
    capture = tmp_path / "archived"
    (folder / "capture").rename(capture)
    calls = []

    async def fresh(url, root):
        assert url == "https://github.com/Org/demo/pull/12"
        calls.append(url)
        return import_plan_fetch(path.parent / "capture" if len(calls) == 1 else capture, root)

    def import_plan_fetch(source, root):
        from types import SimpleNamespace
        target = Path(root) / "fresh"
        import_plan._copy_capture(source, target)
        return SimpleNamespace(directory=target)

    monkeypatch.setattr(import_plan, "fetch_public_pr", fresh)
    bad = dict(plan, snapshot=dict(plan["snapshot"], repo="Org/../secret"))
    save(original, bad)
    with pytest.raises(ValueError):
        await import_plan.import_plan(original, home=home)
    assert not calls
    save(original, plan)
    with pytest.raises(ValueError, match="PR changed"):
        await import_plan.import_plan(original, home=home)
    assert await import_plan.import_plan(original, home=home)
    assert len(calls) == 2
