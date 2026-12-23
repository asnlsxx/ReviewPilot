"""SQLite integration, immutable history, rework progress and sample invalidation."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools
from pr_agent.reviewpilot.store import ReviewStore
from tests.unittest.reviewpilot.test_rework import SOURCE, TEST, fixture, request

A, B, C, EXCEPTION = ("a.py", "b.py", "c.py", "extra.py")


def plan_for(snap, samples=False):
    files = [dict(item, scope="core", method="sample" if samples and item["path"] in {B, C} else "inspect")
             for item in snap.files]
    groups = []
    if samples:
        groups.append(dict(id="sample", paths=[A, B, C, EXCEPTION], samples=[A], exceptions=[EXCEPTION]))
    return dict(snapshot=snap.identity.copy(), run_id="run-" + snap.identity["head_sha"][0],
                files=files, groups=groups, inventory="complete", signals=[], evidence=[])


def decisions(snap, *, requests=None, **statuses):
    return dict(head_sha=snap.identity["head_sha"], states=[dict(path=p, status=s) for p, s in statuses.items()],
                requests=requests or [])


def statuses(iteration):
    return {s["path"]: s["status"] for s in iteration["states"]}


@pytest.fixture
def db(tmp_path):
    return ReviewStore(tmp_path / "iterations.sqlite")


def test_version_history_and_new_scope(db):
    assert db.latest("demo/lib", 8) is None
    assert db.last_plan("demo/lib", 8) is None
    first = fixture(1, {A: "old", B: "same", C: "gone"})
    plan = plan_for(first)
    plan["iteration"] = {"stale_placeholder": True}
    original = deepcopy(plan)
    v1 = db.record(first, plan, decisions(first, **dict.fromkeys([A, B, C], "reviewed")))
    assert plan == original
    assert v1["revision"] == 1 and v1["previous_head_sha"] is None
    assert "iteration" not in db.last_plan("demo/lib", 8)
    second = fixture(2, {A: "new", B: "same", EXCEPTION: "surprise"})
    plan = plan_for(second)
    plan["files"][-1]["scope"] = "possibly_unrelated"
    v2 = db.record(second, plan)
    assert v2["previous_head_sha"] == v1["head_sha"]
    assert statuses(v2) == {A: "stale", B: "reviewed", EXCEPTION: "pending"}
    assert v2["changes"] == dict(added=[EXCEPTION], modified=[A], unchanged=[B], removed=[C],
                                 inherited=[B], stale=[A])
    assert v2["new_scope"] == [EXCEPTION]
    assert ReviewStore(db.path).latest("DEMO/LIB", 8) == v2
    assert db.last_plan("demo/lib", 8) == plan
    assert db.record(second, plan) == v2
    assert db.latest("other/lib", 8) is None and db.latest("demo/lib", 9) is None
    with sqlite3.connect(db.path) as conn:
        assert conn.execute("SELECT count(*) FROM review_versions").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM review_files").fetchone()[0] == 6
    refreshed = db.record(second, dict(plan, run_id="refreshed"))
    assert refreshed["revision"] == 3
    assert refreshed["run_id"] == "refreshed" and all(f["run_id"] == "refreshed" for f in refreshed["states"])
    with pytest.raises(ValueError, match="revision changed"):
        db.record(second, plan, expected_revision=2)


def test_rework_is_confirmed_by_a_human_and_keeps_the_source_pending_review(db):
    first = fixture(1, {SOURCE: "parse()", B: "same"})
    change = decisions(first, requests=[request(test_path=TEST, contains="parse(")], **{B: "reviewed"})
    v1 = db.record(first, plan_for(first), change)
    assert v1["requests"][0]["status"] == "open"
    assert statuses(v1)[SOURCE] == "needs_evidence"
    assert db.record(first, plan_for(first), change) == v1
    second = fixture(2, {SOURCE: "parse()", B: "same", TEST: "def test_bug(): pass"})
    v2 = db.record(second, plan_for(second))
    assert v2["requests"][0]["status"] == "partial"
    assert statuses(v2) == {SOURCE: "stale", B: "reviewed", TEST: "pending"}
    third = fixture(3, {SOURCE: "parse()", B: "same", TEST: "def test_bug():\n    assert parse('é')"})
    v3 = db.record(third, plan_for(third))
    assert v3["requests"][0]["status"] == "resolved"
    assert v3["requests"][0]["citations"][0]["commit_sha"] == v3["head_sha"]
    assert statuses(v3)[SOURCE] == "stale" and statuses(v3)[TEST] == "pending"
    assert db.record(third, plan_for(third)) == v3
    explicit = db.record(third, plan_for(third), decisions(third, **{SOURCE: "reviewed"}))
    assert statuses(explicit)[SOURCE] == "reviewed"
    assert explicit["changes"]["stale"] == [] and explicit["previous_head_sha"] == v2["head_sha"]
    reverted = fixture(4, {SOURCE: "parse()", B: "same"})
    v4 = db.record(reverted, plan_for(reverted))
    assert v4["requests"][0]["status"] == "unresolved"
    assert statuses(v4)[SOURCE] == "stale"


def test_multiple_requests_and_explicit_status(db):
    first = fixture(1, {SOURCE: "mode='old'", C: "extra"})
    specs = [request("change_text", contains="new"), dict(id="q2", path=C, kind="remove_change")]
    v1 = db.record(first, plan_for(first), decisions(first, requests=specs, **{SOURCE: "reviewed"}))
    assert statuses(v1) == {SOURCE: "reviewed", C: "needs_evidence"}
    second = fixture(2, {SOURCE: "mode='new'"})
    v2 = db.record(second, plan_for(second))
    assert [row["status"] for row in v2["requests"]] == ["resolved", "resolved"]
    assert v2["requests"][1]["inventory_proof"]["commit_sha"] == v2["head_sha"]


@pytest.mark.parametrize("target", [A, EXCEPTION, B])
def test_cannot_accept_representative_exception_or_unreviewed_sample(db, target):
    version = fixture(1, {A: "same", B: "same", C: "same", EXCEPTION: "diff"})
    with pytest.raises(ValueError, match="representative"):
        db.record(version, plan_for(version, True), decisions(version, **{target: "accepted"}))
    assert db.latest("demo/lib", 8) is None


def test_sample_acceptance_is_bound_to_verified_representative(db):
    first = fixture(1, {A: "same", B: "same", C: "same", EXCEPTION: "diff"})
    actions = decisions(first, **{B: "accepted", A: "reviewed", C: "accepted", EXCEPTION: "reviewed"})
    v1 = db.record(first, plan_for(first, True), actions)
    assert statuses(v1)[C] == "accepted"
    second = fixture(2, {A: "same", B: "same", C: "same", EXCEPTION: "diff", SOURCE: "other"})
    v2 = db.record(second, plan_for(second, True))
    assert statuses(v2)[B] == "accepted"
    third = fixture(3, {A: "changed", B: "same", C: "same", EXCEPTION: "diff"})
    v3 = db.record(third, plan_for(third, True))
    assert v3["changes"]["stale"] == [A, B, C]
    assert statuses(v3)[EXCEPTION] == "reviewed"


def test_revoking_representative_invalidates_peers_even_without_new_commit(db):
    snap = fixture(1, {A: "same", B: "same", C: "same", EXCEPTION: "diff"})
    plan = plan_for(snap, True)
    db.record(snap, plan, decisions(snap, **{A: "reviewed", B: "accepted"}))
    updated = db.record(snap, plan, decisions(snap, **{A: "pending"}))
    assert statuses(updated)[B] == "stale"


def test_rename_preserves_audit_but_never_reuses_decision(db):
    first = fixture(1, {A: "same"})
    db.record(first, plan_for(first), decisions(first, **{A: "reviewed"}))
    second = fixture(2, {B: "same"})
    second.files[0].update(previous_path=A, change="renamed")
    current = db.record(second, plan_for(second))
    assert current["states"][0]["previous_status"] == "reviewed"
    assert current["changes"]["removed"] == [A] and current["changes"]["stale"] == [B]


def test_priority_change_does_not_invalidate_related_review(db):
    first = fixture(1, {A: "same", B: "same"})
    db.record(first, plan_for(first), decisions(first, **{A: "reviewed", B: "reviewed"}))
    second = fixture(2, {A: "same", B: "same"})
    plan = plan_for(second)
    plan["files"][0]["scope"] = "supporting"
    plan["files"][1]["scope"] = "possibly_unrelated"
    result = db.record(second, plan)
    assert result["changes"]["inherited"] == [A] and result["changes"]["stale"] == [B]


def test_patch_gap_never_permits_cross_commit_inheritance(db):
    first = fixture(1, {A: "same"})
    first.files[0].update(patch_sha256=None, acquisition="partial")
    row = db.record(first, plan_for(first), decisions(first, **{A: "reviewed"}))
    assert db.record(first, plan_for(first)) == row
    second = fixture(2, {A: "same"})
    second.files[0].update(patch_sha256=None, acquisition="partial")
    assert statuses(db.record(second, plan_for(second)))[A] == "stale"


def evidence(snap, value):
    snap.contents["head", "config.toml"] = value
    tools = ReadOnlyTools(snap)
    ref = tools.verify(tools.call("read_file", dict(path="config.toml", side="head", start_line=1, end_line=1)))
    return dict(plan_for(snap), signals=[dict(id="s", paths=[A], rule="config")],
                evidence=[dict(id="ev", signal_id="s", verdict="supported", citations=[ref])])


def test_reference_depends_on_content_not_commit_id(db):
    first = fixture(1, {A: "same", B: "same"})
    db.record(first, evidence(first, "enabled=true"), decisions(first, **{A: "reviewed", B: "reviewed"}))
    second = fixture(2, {A: "same", B: "same"})
    assert statuses(db.record(second, evidence(second, "enabled=true")))[A] == "reviewed"
    third = fixture(3, {A: "same", B: "same"})
    assert statuses(db.record(third, evidence(third, "enabled=false"))) == {A: "stale", B: "reviewed"}
    fourth = fixture(4, {A: "same", B: "same"})
    forged = evidence(fourth, "enabled=false")
    forged["evidence"][0]["citations"][0]["excerpt"] = "fake"
    with pytest.raises(ValueError, match="evidence"):
        db.record(fourth, forged)


@pytest.mark.parametrize("fault", ["head", "old", "duplicate", "incomplete", "files", "status", "revision", "request"])
def test_invalid_updates_rollback_atomically(db, fault):
    first = fixture(1, {A: "initial"})
    db.record(first, plan_for(first))
    second = fixture(2, {A: "current"})
    current = db.record(second, plan_for(second))
    third = fixture(3, {A: "next"})
    plan = plan_for(third)
    actions = decisions(third, **{A: "reviewed"})
    if fault == "head":
        actions["head_sha"] = "1" * 40
    elif fault == "old":
        third, plan, actions = first, plan_for(first), None
    elif fault == "duplicate":
        actions["states"] *= 2
    elif fault == "incomplete":
        plan["inventory"] = "incomplete"
    elif fault == "files":
        plan["files"][0]["new_blob"] = "bad"
    elif fault == "status":
        actions["states"][0]["status"] = "stale"
    elif fault == "revision":
        actions["expected_revision"] = 1
    elif fault == "request":
        actions["requests"] = [dict(id="x", path="other.py", kind="remove_change")]
    with pytest.raises(ValueError):
        db.record(third, plan, actions)
    assert db.latest("demo/lib", 8) == current


def test_racing_decisions_use_optimistic_lock(db):
    first = fixture(1, {A: "initial"})
    db.record(first, plan_for(first))

    def update(status):
        actions = dict(decisions(first, **{A: status}), expected_revision=1)
        try:
            return db.record(first, plan_for(first), actions)["revision"]
        except ValueError:
            return 0

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(update, ["needs_evidence", "reviewed"])) == [0, 2]
    assert db.latest("demo/lib", 8)["revision"] == 2


def test_reject_sensitive_database_target(tmp_path):
    with pytest.raises(ValueError):
        ReviewStore(tmp_path / ".env")
