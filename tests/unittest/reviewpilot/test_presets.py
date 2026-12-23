"""Pin the offline M3.5 source and verify transitions without using API keys or a network."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from pr_agent.reviewpilot.presets import EXAMPLES, LIBRARY, _capture_files, _recording, load_presets
from pr_agent.reviewpilot.preview import source_preview
from pr_agent.reviewpilot.rework import digest
from pr_agent.reviewpilot.snapshot import load_snapshot
from pr_agent.reviewpilot.store import ReviewStore

MANIFEST = json.loads((EXAMPLES / "m4/presets.json").read_bytes())


def test_frozen_m35_recordings_and_baselines():
    assert set(MANIFEST) == {"django", "goose", "autogpt", "hermes", "click", "poetry"}
    versions = 0
    for key, rows in MANIFEST.items():
        for entry in rows:
            plan, full, decisions = _recording(EXAMPLES, key, entry)
            assert plan["kind"] == "ReviewPlan" and plan["inventory"] == "complete"
            assert bool(full) == entry["name"].endswith("-v2")
            assert bool(decisions) == entry["name"].endswith("-v1")
            versions += 1
    assert versions == 9


def test_corrupt_read_does_not_receive_verified_status(tmp_path):
    key = "goose"
    entry = MANIFEST[key][0]
    plan, _, _ = _recording(EXAMPLES, key, entry)
    plan["routing"]["dispute"]["citations"][0]["excerpt"] = "wrong text"
    (tmp_path / "m35").mkdir()
    (tmp_path / "m35/goose.json").write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(ValueError, match="Unrecognized recording"):
        _recording(tmp_path, key, entry)


def test_capture_hash_binds_names_and_bytes(tmp_path):
    raw = b"checked data"
    expected = digest({"review.diff": hashlib.sha256(raw).hexdigest()})
    source = tmp_path / "review.diff"
    source.write_bytes(raw)
    assert _capture_files(tmp_path, expected) == {"review.diff": raw}
    source.write_bytes(raw + b"changed")
    with pytest.raises(ValueError, match="Unrecognized capture"):
        _capture_files(tmp_path, expected)
    (tmp_path / ".env").write_text("never read", encoding="utf-8")
    with pytest.raises(ValueError, match="Unexpected capture"):
        _capture_files(tmp_path, expected)


def test_absent_source_does_not_create_fictitious_reviews(tmp_path):
    root = tmp_path / "workbench"
    assert not load_presets(root, library=tmp_path / "missing")
    assert not (root / "demo.sqlite3").exists()
    assert not (root / "history.sqlite3").exists()


@pytest.fixture
def demo_root():
    # Goose uses 64-character source hashes. Long pytest directory names can exceed Windows MAX_PATH.
    with TemporaryDirectory() as directory:
        yield Path(directory)


@pytest.mark.skipif(
    not all((LIBRARY / row["folder"]).is_dir() for entries in MANIFEST.values() for row in entries),
    reason="Full local M3.5 capture library is not installed",
)
def test_actual_presets_replay_and_survive_restart(demo_root):
    first = {p.id: p for p in load_presets(demo_root)}
    assert len(first) == 9
    assert {p.id for p in first.values() if p.readonly} == {
        "demo-django-v1", "demo-poetry-v1", "demo-click-v1",
    }
    django = first["demo-django-v2"]
    assert len(django.comparison["reused"]) == 26 and django.comparison["saved_percent"] == 92.54
    assert django.comparison["full_tokens"] == 21837 and django.comparison["incremental_tokens"] == 1630
    click = first["demo-click-v2"].plan["iteration"]
    assert len(click["requests"]) == 6 and all(r["status"] == "resolved" for r in click["requests"])
    assert first["demo-poetry-v2"].plan["iteration"]["requests"][0]["citations"]
    assert first["demo-autogpt"].plan["readiness"] == "rework"
    assert first["demo-hermes"].plan["routing"]["dispute"]["citations"]
    for case in first.values():
        plan = case.plan
        for record in [*plan["evidence"], plan["routing"]["dispute"], *plan["iteration"]["requests"]]:
            for cite in record.get("citations", []):
                params = {key: cite[key] for key in ("side", "path", "start_line", "end_line")}
                source = source_preview(case.directory, plan, **params)
                start = cite["start_line"] - source["start_line"]
                stop = cite["end_line"] - source["start_line"] + 1
                assert "\n".join(source["lines"][start:stop]) == cite["excerpt"]
                assert source["commit_sha"] == cite["commit_sha"]
    goose = first["demo-goose"]
    store = ReviewStore(goose.db)
    snapshot = load_snapshot(goose.directory)
    group = next(g for g in goose.plan["groups"] if g["samples"] and g["exceptions"])
    sample = group["samples"][0]
    verified = store.record(snapshot, goose.plan, dict(
        head_sha=snapshot.identity["head_sha"], expected_revision=1, states=[dict(path=sample, status="reviewed")],
    ))
    assert verified["revision"] == 2
    again = {p.id: p for p in load_presets(demo_root, library=demo_root / "missing")}
    assert again["demo-goose"].plan["iteration"] == verified
    assert all(again[k] == v for k, v in first.items() if k != "demo-goose")
    assert not (demo_root / "history.sqlite3").exists()
    with closing(sqlite3.connect(goose.db)) as conn:
        assert conn.execute("SELECT count(*) FROM review_versions").fetchone()[0] == 10
    # Do not silently repair a modified capture, serve it, or take unrelated presets offline.
    (goose.directory / "review.diff").write_bytes(b"truncated")
    available = {p.id for p in load_presets(demo_root)}
    assert available == set(first) - {"demo-goose"}
