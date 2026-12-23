"""Offline replay of saved plans and explicit human decisions. Never reissue a model request."""

import argparse
import json
import os
import sqlite3
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from pr_agent.reviewpilot.pipeline import source_fingerprint, validate_plan
from pr_agent.reviewpilot.snapshot import load_snapshot
from pr_agent.reviewpilot.store import ReviewStore
from scripts.audit_reviewpilot import audit, require


def load(directory, name):
    path = (directory / name).resolve()
    require(path.is_relative_to(directory.resolve()) and path.suffix == ".json", "Invalid recording path")
    return json.loads(path.read_bytes())


def replay(snapshots, recording, db, *, check_engine=True):
    require(not db.exists() and db.suffix in {".db", ".sqlite3"}, "Use a new local database")
    store = ReviewStore(db)
    runs = load(recording, "manifest.json")
    versions = set()
    totals = Counter()
    bills = defaultdict(Counter)
    seen, events = set(), []
    for step in runs:
        plan = load(recording, step["plan"])
        ident = plan["snapshot"]
        key = ident["repo"], ident["pr"], ident["head_sha"]
        require(key not in seen, "Duplicate snapshot")
        seen.add(key)
        versions.add(plan["engine_source_sha256"])
        if check_engine:
            require(source_fingerprint() in versions and len(versions) == 1, "Recording requires another engine")
        folders = list(snapshots.glob(f"*-{ident['pr']}/{ident['head_sha'][:8]}"))
        require(len(folders) == 1, "Missing or ambiguous local snapshot")
        snap = load_snapshot(folders[0])
        totals.update(audit(plan, snap))
        before = load(recording, step["decisions"]) if "decisions" in step else None
        state = store.record(snap, plan, before)
        require(state == plan["iteration"], "Different file states or rework evidence")
        if "after" in step:
            after = load(recording, step["after"])
            state = store.record(snap, plan, after)
            validate_plan({**plan, "iteration": state})
            exceptions = {path for group in plan["groups"] for path in group["exceptions"]}
            require(all(s["status"] == "pending" for s in state["states"] if s["path"] in exceptions),
                    "An outlier was automatically accepted")
        require(store.latest(*key[:2]) == state, "Database roundtrip failed")
        for row in plan["routing"]["ledger"]:
            if row["model"]:
                bills[row["model"]].update({k: v for k, v in row["usage"].items() if type(v) is int})
        events.append(dict(plan=step["plan"], gate=plan["review_gate"], revision=state["revision"],
                           statuses=dict(Counter(f["status"] for f in state["states"])),
                           exceptions=sum(len(g["exceptions"]) for g in plan["groups"]),
                           inherited=state["changes"]["inherited"], stale=state["changes"]["stale"],
                           new_scope=state["new_scope"],
                           requests=dict(Counter(r["status"] for r in state["requests"]))))
    require(len(versions) == 1, "Multiple engine versions")
    # The sqlite3 context manager ends transactions but does not close the handle.
    # Release it before TemporaryDirectory tries to remove the file on Windows.
    with closing(sqlite3.connect(db)) as conn:
        require(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "Database integrity error")
        require(not conn.execute("PRAGMA foreign_key_check").fetchall(), "Database references are broken")
    return dict(engine=next(iter(versions)), pull_requests=len({k[:2] for k in seen}), versions=len(seen),
                totals=dict(totals), ledger=dict(bills), events=events)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshots", type=Path)
    parser.add_argument("recording", type=Path)
    parser.add_argument("--db", type=Path, help="Optional fresh database to keep after replay")
    parser.add_argument("--allow-new-engine", action="store_true", help="Compare behavior after code changes")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        result = replay(args.snapshots, args.recording, args.db or Path(directory) / "audit.db",
                        check_engine=not args.allow_new_engine)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
