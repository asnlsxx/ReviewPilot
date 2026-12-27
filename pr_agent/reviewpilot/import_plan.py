"""Import an extracted Actions review into the local workbench without running a model.

Only use artifacts from a trusted workflow. The external --sha256 check pins the plan
bytes. Replaying the captured reads and decisions checks consistency, not authorship.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from pr_agent.reviewpilot.calibration import calibrate
from pr_agent.reviewpilot.github_fetch import (
    MAX_FILES,
    TOTAL_LIMIT,
    GitHubFetchError,
    _public,
    fetch_public_pr,
    parse_pr_url,
)
from pr_agent.reviewpilot.incremental import prepare
from pr_agent.reviewpilot.patterns import organize_patterns
from pr_agent.reviewpilot.pipeline import ROOT, validate_plan, with_iteration
from pr_agent.reviewpilot.planner import groups_for
from pr_agent.reviewpilot.preflight import preflight
from pr_agent.reviewpilot.snapshot import Snapshot, _json, _read, _unique, load_snapshot
from pr_agent.reviewpilot.store import ReviewStore, _build, _check_input
from pr_agent.reviewpilot.workbench import JobStore
from scripts.audit_reviewpilot import audit

_CAPTURE = {"pr.json", "pr-verify.json", "compare.json", "files.json", "capture.json", "review.diff", "sources.json"}
_MAX_PLAN = 24_000_000


class ImportProblem(ValueError):
    """Only fixed, local diagnostics can be printed to a terminal."""


@dataclass
class Artifact:
    directory: Path
    snapshot: Snapshot
    plan: dict
    decisions: dict | None
    full: dict | None
    comparison: dict | None


def _require(condition, reason):
    if not condition:
        raise ImportProblem(reason)


def _unlinked(path):
    _require(not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)), "Linked path refused")


def _document(path, checksum=None):
    _unlinked(path)
    _require(path.lstat().st_size <= _MAX_PLAN, "Oversized document")
    raw = _read(path.parent, path.name)
    _require(checksum is None or hashlib.sha256(raw).hexdigest() == checksum.lower(), "Plan digest mismatch")
    data = json.loads(raw, object_pairs_hook=_unique)
    _require(isinstance(data, dict), "Expected a JSON object")
    json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")  # Reject NaN and unpaired surrogates.
    return data


def _copy_capture(source, dest):
    """Copy only the flat files produced by github_fetch. Never unpack archives or consume an external database."""
    _unlinked(source)
    dest.mkdir()
    total, hashes = 0, []
    for item in sorted(source.iterdir()):
        name = item.name
        _require(name in _CAPTURE or name == "sha256sums" or re.fullmatch(r"source-[0-9]{3}\.txt", name),
                 "Unexpected capture file")
        total += item.lstat().st_size
        _require(total <= TOTAL_LIMIT and len(hashes) <= 40, "Capture limits exceeded")
        raw = _read(source, name)
        (dest / name).write_bytes(raw)
        if name != "sha256sums":
            hashes.append(f"{hashlib.sha256(raw).hexdigest()}  {name}")
    if (dest / "sha256sums").exists():
        _require(_read(dest, "sha256sums").decode("ascii").splitlines() == hashes, "Capture digest mismatch")
    locals_ = {row["local"] for row in _json(dest, "sources.json")}
    _require(locals_ == {p.name for p in dest.glob("source-*.txt")}, "Unexpected source mapping")


async def _stage(path, temp, source=None, checksum=None):
    plan = _document(path, checksum)
    validate_plan(plan)
    identity = plan["snapshot"]
    repo, pr = identity["repo"], identity["pr"]
    url = f"https://github.com/{repo}/pull/{pr}"
    _require(parse_pr_url(url) == (repo, pr) and plan["expected_files"] <= MAX_FILES, "Invalid GitHub identity")
    folder = path.parent
    capture = Path(source).absolute() if source is not None else folder / "capture"
    _unlinked(capture)
    if source is not None or capture.exists():
        directory = temp / uuid.uuid4().hex
        _copy_capture(capture, directory)
    else:
        directory = (await fetch_public_pr(url, temp)).directory
    for name in ("pr.json", "pr-verify.json"):
        _public(_json(directory, name), repo, pr)
    snap = load_snapshot(directory)
    _require(snap.identity == identity, "PR changed. Use the original capture or a matching review-plan.json")
    decisions = _document(folder / "decisions.json") if (folder / "decisions.json").exists() else None
    full = comparison = None
    if (folder / "compare.json").exists() or (folder / "full-plan.json").exists():
        full = _document(folder / "full-plan.json")
        comparison = _document(folder / "compare.json")
    return Artifact(directory, snap, plan, decisions, full, comparison)


def _verify(plan, artifact, old, previous, origins, *, full=False):
    """Reconstruct immutable decisions against the recorded parent, not the user's later annotations."""
    snap = artifact.snapshot
    _require(plan["policy_version"] in {"m4.6", "v2"} and "iteration" in plan, "Unsupported review plan")
    audit(plan, snap)
    files = _check_input(snap, plan)
    rows, signals = preflight(snap)
    if plan["policy_version"] == "v2" and not any(s["rule"] == "instruction_like_text" for s in signals):
        from pr_agent.reviewpilot.behavior import planned_signal
        from pr_agent.reviewpilot.deepseek import MODELS

        if plan.get("model_id") in MODELS:
            extra = planned_signal(snap, plan["files"], signals)
            if extra:
                signals.append(extra)
    _require(signals == plan["signals"] and all(f["role"] == files[f["path"]]["role"] for f in rows),
             "Different preflight facts")
    copy = dict(plan)
    gate = calibrate(copy, active=plan["mode"] == "replay")
    _require(copy["alerts"] == plan["alerts"] and gate == plan["readiness"], "Different readiness")
    stats = plan["compression"]
    groups = organize_patterns(snap, rows, groups_for(rows))
    index = {f["path"]: f for f in rows}
    _require(all(f["method"] in (index[path]["method"], "inspect") for path, f in files.items()),
             "Unsupported sample or fold")

    def signature(order):
        return {g["id"]: (g["paths"], g["samples"], g["exceptions"]) for g in order if g["samples"]}

    _require(signature(groups) == signature(plan["groups"]), "Different mechanical groups")
    if "incremental" in stats:
        peers = {p: g["samples"][0] for g in groups for p in g["paths"] if index[p]["method"] == "sample"}
        _require(peers == stats["representatives"], "Different mechanical sampling")
        _, _, expected = prepare(snap, rows, plan["model_id"], plan["engine_source_sha256"],
                                 old, previous, peers, full_replan=full, hints=stats.get("change_index"))
        inc = stats["incremental"]
        _require(all(expected[k] == inc[k] for k in expected if k != "submitted_files"), "Invalid cache provenance")
        _require(set(inc["submitted_files"]) == {p for p, f in files.items() if f["model_input"] != "none"},
                 "Different input coverage")
        _require(all(all(index[p][k] == files[p][k] for k in ("scope", "reason")) for p in expected["origins"]),
                 "Different cached opinion")
    else:
        _require(not stats["reused"] and not stats["representatives"], "Missing cache provenance")
    iteration = _build(snap, plan, files, previous, old, dict(origins), artifact.decisions)
    _require(with_iteration(plan, iteration) == plan, "Review decisions or rework evidence differ")


def _append(conn, jobs, history, item, rollback):
    plan, snap = item.plan, item.snapshot
    repo, pr, head = (snap.identity[k] for k in ("repo", "pr", "head_sha"))
    key = (repo, pr)
    _require(not conn.execute("SELECT 1 FROM workbench.review_jobs WHERE repo=? AND pr=? "
                              "AND status IN ('queued','running')", key).fetchone(), "Review in progress, retry later")
    latest = history._row(conn, *key)
    prior = plan["iteration"]["previous_head_sha"]
    old, previous, origins = {}, {}, {}
    if prior:
        row = conn.execute("SELECT * FROM review_versions WHERE repo=? AND pr=? AND head_sha=? "
                           "ORDER BY revision LIMIT 1", (*key, prior)).fetchone()
        _require(row and prior != head, "Import the preceding artifact first, or include previous/ beside the plan")
        old = json.loads(row["plan_json"])
        previous, origins = history._load(conn, row)
    _verify(plan, item, old, previous, origins)
    if item.full is not None:
        from pr_agent.reviewpilot.ci import compare
        _verify(item.full, item, old, previous, origins, full=True)
        _require(compare(plan, item.full) == item.comparison, "Full comparison does not match the two runs")

    existing = conn.execute("SELECT job_id,plan_json,comparison_json FROM workbench.review_jobs WHERE repo=? AND pr=? "
                            "AND head_sha=? AND preset IS NULL AND plan_json IS NOT NULL ORDER BY rowid DESC LIMIT 1",
                            (*key, head)).fetchone()
    if existing:
        local = json.loads(existing["plan_json"])
        _require(existing["job_id"].startswith("ci-") and json.loads(existing["comparison_json"]) == item.comparison
                 and with_iteration(local, plan["iteration"]) == plan, "Local review exists. Use another --home")
        return existing["job_id"]

    _require((latest["head_sha"] if latest else None) == prior, "Different local history. Use another --home")
    # Keep extra local review decisions on V1, including the user's own pending checks.
    iteration = history._record(conn, snap, plan, item.decisions)
    job_id = "ci-" + uuid.uuid4().hex
    target = jobs.root / "snapshots" / job_id
    jobs.add_import(conn, job_id, target, snap.title, with_iteration(plan, iteration), item.comparison)
    item.directory.rename(target)
    rollback.callback(target.rename, item.directory)
    return job_id


async def import_plan(path, *, snapshot=None, home=None, sha256=None):
    """Validate a trusted review bundle, then add it to history without starting or restarting a worker."""
    path = Path(path).absolute()
    jobs = JobStore(home or os.environ.get("REVIEWPILOT_HOME") or ROOT.parent / ".reviewpilot" / "workbench")
    captures = jobs.root / "snapshots"
    _unlinked(captures)
    captures.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=captures, prefix=".import-") as temp:
        items = [await _stage(path, Path(temp), snapshot, sha256)]
        while (path.parent / "previous").exists():
            _require(len(items) < 12, "Too many historical reviews")
            path = path.parent / "previous" / "review-plan.json"
            prior = await _stage(path, Path(temp))
            current = items[-1].plan["iteration"]
            _require(all(current[k] == prior.snapshot.identity[k] for k in ("repo", "pr"))
                     and current["previous_head_sha"] == prior.snapshot.identity["head_sha"], "Wrong previous review")
            items.append(prior)
        jobs.initialize()
        history = ReviewStore(jobs.root / "history.sqlite3")
        with ExitStack() as rollback:
            with history._connection() as conn:
                # Both databases are locally created. Never attach a path supplied by an artifact.
                conn.execute("ATTACH DATABASE ? AS workbench", (str(jobs.path),))
                conn.execute("BEGIN IMMEDIATE")
                ids = [_append(conn, jobs, history, item, rollback) for item in reversed(items)]
            rollback.pop_all()
            return ids


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="Extracted review-plan.json from a trusted Actions run")
    parser.add_argument("--home", type=Path, help="Defaults to REVIEWPILOT_HOME or the standard workbench")
    parser.add_argument("--snapshot", type=Path, help="Default: adjacent capture/ or fresh GitHub public snapshot")
    parser.add_argument("--sha256", help="Expected SHA-256 of review-plan.json from the trusted review card")
    args = parser.parse_args()
    try:
        jobs = asyncio.run(import_plan(**vars(args)))
    except ImportProblem as exc:
        raise SystemExit(str(exc)) from None
    except GitHubFetchError as exc:
        raise SystemExit(f"GitHub capture failed ({exc.code})") from None
    except (ValueError, OSError, TypeError, LookupError, AttributeError, RecursionError, sqlite3.Error) as exc:
        raise SystemExit(f"Unable to verify or store the review ({type(exc).__name__})") from None
    print(f"Review available in local workbench history ({jobs[-1]}). No model request was made.")


if __name__ == "__main__":
    main()
