"""Import the frozen, verified M3.5 PRs without network calls or changes to the live review database."""

import hashlib
import logging
import re
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from pr_agent.reviewpilot.pipeline import ROOT, with_iteration
from pr_agent.reviewpilot.rework import digest
from pr_agent.reviewpilot.snapshot import Snapshot, _json, _read, load_snapshot
from pr_agent.reviewpilot.store import ReviewStore
from scripts.audit_m35 import compare
from scripts.audit_reviewpilot import audit, require

LOG = logging.getLogger(__name__)
EXAMPLES = ROOT / "design/examples"
LIBRARY = ROOT.parent / ".reviewpilot"


@dataclass(frozen=True)
class Preset:
    id: str
    preset: str
    version: int
    title: str
    directory: Path
    plan: dict
    db: Path
    comparison: dict | None
    readonly: bool


def _trusted(path):
    require(not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)), "Linked capture directory")


def _capture_files(path, fingerprint):
    """Pin every source byte including the source mapping, which predates some checksum manifests."""
    _trusted(path)
    files = {}
    for item in path.iterdir():
        if item.name.lower() == "sha256sums":
            continue
        require(re.fullmatch(r"[a-zA-Z0-9_-]+\.(?:txt|json|diff)", item.name), "Unexpected capture file")
        files[item.name] = _read(path, item.name)
    actual = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    require(digest(actual) == fingerprint, "Unrecognized capture")
    return files


def _materialize(library, directory, entry):
    """Publish a complete capture atomically. Never refresh an existing demo from mutable PR URLs."""
    _trusted(directory)
    if directory.exists():
        _capture_files(directory, entry["capture_sha256"])
    else:
        folder = entry["folder"]
        require(re.fullmatch(r"(?:m35/)?snapshots/[a-zA-Z0-9_.-]+-\d+/[0-9a-f]{8}", folder), "Invalid source")
        files = _capture_files(library / folder, entry["capture_sha256"])
        with TemporaryDirectory(dir=directory.parent) as tmp:
            staged = Path(tmp) / "snapshot"
            staged.mkdir()
            for name, data in files.items():
                (staged / name).write_bytes(data)
            staged.rename(directory)
    return load_snapshot(directory)


def _recording(examples, key, entry):
    label = entry["name"]
    require(label in (key, f"{key}-v1", f"{key}-v2"), "Unexpected recording")
    plan = _json(examples / "m35", f"{label}.json")
    full = _json(examples / "m35", f"{key}-full.json") if label.endswith("-v2") else None
    decisions = None
    if label.endswith("-v1"):
        decisions = _json(examples / ("m35" if key == "django" else "m3"), f"{label}.decisions.json")
    require(digest([plan, full, decisions]) == entry["recording_sha256"], "Unrecognized recording")
    return plan, full, decisions


def _verify(store: ReviewStore, snapshot: Snapshot, plan: dict, decisions):
    """Reconstruct actual read IDs, quotes, rework checks and state inheritance on a clean history."""
    audit(plan, snapshot)
    iteration = store.record(snapshot, plan, decisions)
    require(iteration == plan["iteration"], "Different recorded review states")
    require(with_iteration(plan, iteration)["review_gate"] == plan["review_gate"], "Different review gate")


def _load_case(root, library, examples, key, entries):
    require(key in {"django", "goose", "autogpt", "hermes", "click", "poetry"}, "Unknown preset")
    labels = [e["name"] for e in entries]
    require(labels in ([key], [f"{key}-v1", f"{key}-v2"]), "Incomplete case")
    db = root / "demo.sqlite3"
    versions = []
    writes = []
    # Replaying into a scratch database avoids rolling a visitor's decisions back to the recorded V1 state.
    with TemporaryDirectory(dir=root) as tmp:
        replay = ReviewStore(Path(tmp) / "recorded.db")
        baseline = ReviewStore(Path(tmp) / "control.db")
        for version, entry in enumerate(entries, 1):
            job_id = "demo-" + entry["name"]
            directory = root / "snapshots" / job_id
            plan, full, decisions = _recording(examples, key, entry)
            snapshot = _materialize(library, directory, entry)
            _verify(replay, snapshot, plan, decisions)
            comparison = None
            if decisions:
                baseline.record(snapshot, plan, decisions)
            if full:
                _verify(baseline, snapshot, full, None)
                comparison = compare(versions[0].plan, plan, full)
            versions.append(Preset(job_id, key, version, snapshot.title, directory, plan, db,
                                   comparison, version < len(entries)))
            writes.append((snapshot, plan, decisions))

    store = ReviewStore(db)
    ident = versions[-1].plan["snapshot"]
    latest = store.latest(ident["repo"], ident["pr"])
    if latest:
        require(any(v.plan["run_id"] == latest["run_id"] and v.plan["snapshot"]["head_sha"] == latest["head_sha"]
                    for v in versions), "Unexpected demonstration history")
    for snapshot, plan, decisions in writes:
        if latest and latest["revision"] >= plan["iteration"]["revision"]:
            continue
        latest = store.record(snapshot, plan, decisions, expected_revision=plan["iteration"]["revision"] - 1)
        require(latest == plan["iteration"], "Demo history mismatch")
    current = versions[-1]
    versions[-1] = replace(current, plan=with_iteration(current.plan, latest))
    return versions


def load_presets(root: Path, *, library: Path = LIBRARY, examples: Path = EXAMPLES) -> list[Preset]:
    """Return only verified cases. Missing local data must not disable online jobs."""
    root, library = Path(root).absolute(), Path(library).absolute()
    try:
        _trusted(root / "snapshots")
        (root / "snapshots").mkdir(parents=True, exist_ok=True)
        manifest = _json(examples / "m4", "presets.json")
        require(isinstance(manifest, dict), "Invalid preset registry")
    except (OSError, ValueError):
        LOG.warning("ReviewPilot demo registry unavailable")
        return []
    cases = []
    for key, entries in manifest.items():
        try:
            cases.extend(_load_case(root, library, examples, key, entries))
        except (OSError, ValueError, LookupError, TypeError, AttributeError, sqlite3.Error, RecursionError) as exc:
            # Avoid leaking untrusted snapshot content, absolute paths, or any provider response.
            LOG.warning("ReviewPilot demo skipped (%s)", type(exc).__name__)
    return cases
