"""Offline validation of paired runs. No provider or network access."""

import argparse
import json
import os
import sqlite3
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from pr_agent.reviewpilot.pipeline import source_fingerprint, with_iteration
from pr_agent.reviewpilot.snapshot import load_snapshot
from pr_agent.reviewpilot.store import ReviewStore
from scripts.audit_reviewpilot import audit, require

PAIRS = ("poetry", "click", "django")
COHORT_ENGINE = "2c5cfd11012c24f6074f2ff6812da7e6f486bb2276ea51195e85b540a277c6f6"
SINGLE = ("gitea", "zod", "elastic", "erpnext", "autogpt", "goose", "hermes", "python-sdk", "zod-missing")


def _read(path):
    return json.loads(path.read_bytes())


def _snapshot(root, name, plan):
    ident = plan["snapshot"]
    pattern = f"*-{ident['pr']}/{ident['head_sha'][:8]}"
    locations = list((root / "m35/snapshots").glob(pattern)) or list((root / "snapshots").glob(pattern))
    require(len(locations) == 1, "Ambiguous snapshot")
    folder = locations[0]
    if name == "zod-missing":
        control = root / "m35/failure-checks/zod-missing"
        data = (folder / "review.diff").read_bytes()
        require((control / "review.diff").read_bytes() == data[:data.index(b"\ndiff --git ")+1], "Wrong fault")
        folder = control
    return load_snapshot(folder)


def _tokens(plan):
    return plan["usage"]["input_tokens"] + plan["usage"]["output_tokens"]


def compare(first, inc, full):
    require(inc["snapshot"] == full["snapshot"] and inc["model_id"] == full["model_id"], "Different control")
    cache = inc["compression"]["incremental"]
    control = full["compression"]["incremental"]
    require(cache["mode"] == "incremental" and control["mode"] == "full_replan", "Missing control")
    require(cache["metadata_changed"] and control["metadata_changed"], "No description change")
    require(cache["pending_request_count"] == control["pending_request_count"], "Different rework inputs")
    require(cache["previous_head_sha"] == control["previous_head_sha"] == first["snapshot"]["head_sha"],
            "Different history")
    require(not full["compression"]["reused"] and set(cache["submitted_files"]) == set(cache["changed_paths"]),
            "Unexpected model coverage")
    prior, current, baseline = [{f["path"]: f for f in p["files"]} for p in (first, inc, full)]
    require(current.keys() == baseline.keys(), "Different inventory")
    for path in inc["compression"]["reused"]:
        require(all(prior[path][key] == current[path][key] for key in
                    ("scope", "reason", "patch_sha256", "new_blob", "old_blob")), "Wrong cached opinion")
        require(cache["origins"][path] == first["snapshot"]["head_sha"], "Wrong cache provenance")
    a, b = inc["iteration"], full["iteration"]
    return dict(full_tokens=_tokens(full), incremental_tokens=_tokens(inc),
                saved_percent=round(100 * (1 - _tokens(inc)/_tokens(full)), 2),
                reused=inc["compression"]["reused"], submitted=cache["submitted_files"],
                changes_equal=a["changes"] == b["changes"],
                human_states_equal={f["path"]: f["status"] for f in a["states"]} ==
                                   {f["path"]: f["status"] for f in b["states"]},
                requests_equal=a["requests"] == b["requests"], requests=len(a["requests"]),
                scope_differences=[dict(path=p, incremental=current[p]["scope"], full=baseline[p]["scope"])
                                   for p in current if current[p]["scope"] != baseline[p]["scope"]])


def replay(root, source, folder, *, check_engine=True):
    totals, bills, versions = Counter(), defaultdict(Counter), set()
    records, pairs, seen = {}, {}, set()

    def check(name, store, decisions=None):
        plan = _read(source / f"{name}.json")
        snap = _snapshot(root, name, plan)
        versions.add(plan["engine_source_sha256"])
        seen.add((snap.identity["repo"], snap.identity["pr"]))
        totals.update(audit(plan, snap))
        for stage in plan["routing"]["ledger"]:
            usage = stage["usage"]
            if usage["model_calls"]:
                require(usage["metering"] == "reported", "Estimated billing in cloud comparison")
                bills[stage["model"]].update({k: n for k, n in usage.items() if type(n) is int})
        state = store.record(snap, plan, decisions)
        require(state == plan["iteration"] and with_iteration(plan, state)["review_gate"] == plan["review_gate"],
                f"Different SQLite replay for {name}")
        records[name] = dict(repo=snap.identity["repo"], pr=snap.identity["pr"], head=snap.identity["head_sha"],
                             files=snap.expected_files, readiness=plan["readiness"], gate=plan["review_gate"],
                             tokens=_tokens(plan), draft_count=len(plan["draft"]))
        return plan, snap

    db = ReviewStore(folder / "runs.db")
    baseline = ReviewStore(folder / "baseline.db")
    for name in SINGLE:
        plan, snap = check(name, ReviewStore(folder / "fault.db") if name == "zod-missing" else db)
        if name == "zod":
            events = _read(source / "api.json")
            state = db.record(snap, plan, events["decisions"])
            require(state["revision"] == events["revision"], "Decision revision mismatch")
            try:
                db.record(snap, plan, events["decisions"])
            except ValueError as exc:
                require("revision changed" in str(exc), "Unexpected decision failure")
            else:
                raise ValueError("Stale update accepted")
    for name in PAIRS:
        decisions = _read((source if name == "django" else source.parent / "m3") / f"{name}-v1.decisions.json")
        first, snap = check(name+"-v1", db, decisions)
        require(baseline.record(snap, first, decisions) == first["iteration"], "Different V1")
        inc, _ = check(name+"-v2", db)
        full, _ = check(name+"-full", baseline)
        pairs[name] = compare(first, inc, full)
    for store in (db, baseline):
        with closing(sqlite3.connect(store.path)) as conn:
            require(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "Database integrity")
            require(not conn.execute("PRAGMA foreign_key_check").fetchall(), "Database references")
    require(versions == {COHORT_ENGINE}, "Unexpected or mixed cohort recordings")
    # Subsequent correction to test-name retrieval. Keep the original failure and bill it separately.
    retry = _read(source / "python-sdk-recheck.json")
    before = _read(source / "python-sdk.json")
    require(before["snapshot"] == retry["snapshot"], "Different SDK snapshot on recheck")
    snapshot = _snapshot(root, "python-sdk-recheck", retry)
    retry_totals = audit(retry, snapshot)
    retry_db = ReviewStore(folder / "recheck.db")
    require(retry_db.record(snapshot, retry) == retry["iteration"], "Different recheck states")
    if check_engine:
        require(source_fingerprint() == retry["engine_source_sha256"], "Engine fingerprint differs")
    return dict(engine=next(iter(versions)), pull_requests=len(seen), recorded_runs=len(records),
                separate_recheck=dict(engine=retry["engine_source_sha256"], totals=dict(retry_totals),
                                      ledger=retry["routing"]["ledger"]),
                ledger=dict(bills), totals=dict(totals), comparisons=pairs, records=records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Local .reviewpilot directory")
    parser.add_argument("--source", type=Path, default=Path("design/examples/m35"))
    parser.add_argument("--allow-new-engine", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        result = replay(args.root, args.source, Path(temp), check_engine=not args.allow_new_engine)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
