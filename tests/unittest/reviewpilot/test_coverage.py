"""Coverage accounts for a reviewed patch once, without inferring any human decision."""

import json
from pathlib import Path

import pytest

from pr_agent.reviewpilot.coverage import plan_coverage


def load(name):
    return json.loads((Path(__file__).resolve().parents[3] / f"design/examples/m35/{name}.json").read_bytes())


@pytest.mark.parametrize("name,full,reused,sampled,folded,uncovered", [
    ("django-v2", 2, 26, 0, 0, 0),
    ("goose", 48, 0, 60, 0, 0),
    ("autogpt", 15, 0, 0, 1, 1),
    ("hermes", 2, 0, 0, 1, 0),
    ("zod-missing", 1, 0, 0, 0, 1),
])
def test_actual_coverage(name, full, reused, sampled, folded, uncovered):
    plan = load(name)
    view = plan_coverage(plan)
    assert view["counts"] == dict(full=full, reused=reused, sampled=sampled, folded=folded, uncovered=uncovered)
    assert view["total"] == view["covered"] + uncovered == plan["expected_files"]
    assert view["complete"] is (not uncovered)
    if name == "autogpt":
        assert [p.split("/")[-1] for p, k in view["by_path"].items() if k == "uncovered"] == ["sheets.py"]


def test_incremental_requires_history_and_distinct_unchanged_paths():
    plan = load("django-v2")
    old = plan["compression"]
    paths = old["reused"]
    old["reused"].append(paths[0])
    assert plan_coverage(plan)["covered"] == 28
    inc = old["incremental"]
    inc["origins"].pop(paths[0])
    inc["invalidated"][paths[1]] = "changed_intent"
    inc["changed_paths"].append(paths[2])
    inc["origins"][paths[3]] = plan["snapshot"]["head_sha"]
    assert plan_coverage(plan)["counts"]["uncovered"] == 4
    inc["mode"] = "incompatible"
    assert plan_coverage(plan)["covered"] == 2


def test_sampling_requires_a_valid_representative_and_never_hides_exceptions():
    plan = load("goose")
    peers = plan["compression"]["representatives"]
    group = next(g for g in plan["groups"] if g["samples"] and g["exceptions"])
    lead, exception = group["samples"][0], group["exceptions"][0]
    others = {p for p in group["paths"] if peers.get(p) == lead}
    assert others
    files = {f["path"]: f for f in plan["files"]}
    peers[exception] = lead
    files[exception].update(method="sample", analysis="not_run", model_input="none", scope=files[lead]["scope"])
    assert plan_coverage(plan)["by_path"][exception] == "uncovered"
    files[lead]["analysis"] = "failed"
    view = plan_coverage(plan)
    assert all(view["by_path"][p] == "uncovered" for p in others | {lead, exception})


@pytest.mark.parametrize("changes", [
    {"analysis": "failed"}, {"role": "source"}, {"model_input": "none"},
    {"acquisition": "binary"}, {"acquisition": "partial"}, {"patch_sha256": None},
])
def test_metadata_only_requires_successful_planned_fold(changes):
    plan = load("hermes")
    lock = next(f for f in plan["files"] if f["role"] == "lockfile")
    lock.update(changes)
    assert plan_coverage(plan)["by_path"][lock["path"]] == "uncovered"


def test_incomplete_inventory_or_untrusted_snapshot_is_never_green():
    plan = load("hermes")
    assert plan_coverage(plan, verified=False)["covered"] == 0
    assert plan_coverage(dict(plan, mode="rules_only"))["covered"] == 0
    assert not plan_coverage(dict(plan, inventory="incomplete"))["complete"]
    view = plan_coverage(dict(plan, expected_files=4))
    assert not view["complete"] and view["counts"]["uncovered"] == 1
