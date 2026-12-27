"""Export a deterministic, browser-only view of the verified public example recordings.

This maintainer tool reads the original capture library, never a user's workbench.
Run from the repository root: python -m scripts.export_showcase --library <capture-library>.
The deployable output is checked in so Pages can build without the library, GitHub access
tokens, an API key or a Python backend. Run --check to validate the public package alone.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHOWCASE = ROOT / "web" / "showcase"
# UTC archive times, held stable across re-exports. The dates describe the recording,
# not a new inference or the date on which the third-party author opened the PR.
RECORDINGS = {
    "demo-django-v2": "2026-12-23T12:11:54Z",
    "demo-django-v1": "2026-12-23T12:11:53Z",
    "demo-goose": "2026-12-23T12:13:01Z",
    "demo-autogpt": "2026-12-23T12:12:12Z",
    "demo-hermes": "2026-12-23T12:12:14Z",
    "demo-parcel-v2": "2026-12-23T15:18:28Z",
    "demo-parcel-v1": "2026-12-23T15:16:32Z",
}
PARCEL = "51366603507"
# Digests from the two public Actions comment cards.
V1 = "076cfffd3cc0150821fb0292ce7aa843305aa8943ecf211ae9b8a2f47a60dea6"
V2 = "0d12fac64b1c60aba04a4617816e28356a6ce52bfddaac6216096a9949cff8ea"
CHEVRON = "ui/desktop/src/components/icons/ChevronDown.tsx"
PREVIEW_LINES = 180
AUTOGPT_LINES = 24
PRIVATE = re.compile(
    r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|github_pat_|gh[pousr]_[a-zA-Z0-9_]{32,}|sk-[A-Za-z0-9_-]{24,}"
    r"|[a-zA-Z]:\\+Users\\+|/(?:Users|home)/[^/\s]+/|(?:AKIA|ASIA)[A-Z0-9]{16}"
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def pick(row, names):
    return {k: row[k] for k in names.split() if k in row}


def source_key(cite):
    return encode([cite[k] for k in ("path", "side", "start_line", "end_line")])


def citations(plan):
    for row in [*plan["evidence"], plan["routing"]["dispute"], *plan["iteration"]["requests"]]:
        yield from row.get("citations", [])


def public_plan(directory, original):
    from pr_agent.reviewpilot.comments import build_comments
    from pr_agent.reviewpilot.coverage import plan_coverage
    from pr_agent.reviewpilot.preview import claim_excerpt
    from pr_agent.reviewpilot.snapshot import load_snapshot

    snapshot = load_snapshot(directory)
    plan = pick(
        original,
        "kind run_id model_id inventory expected_files groups usage readiness review_gate "
        "warnings review_summary alerts draft",
    )
    plan["snapshot"] = pick(original["snapshot"], "repo pr head_sha merge_base_sha base_sha")
    plan["files"] = [
        pick(f, "path previous_path change role scope reason added removed analysis model_input acquisition method")
        for f in original["files"]
    ]
    plan["iteration"] = pick(original["iteration"], "revision head_sha previous_head_sha new_scope changes requests")
    plan["iteration"]["states"] = [pick(r, "path status reason") for r in original["iteration"]["states"]]
    plan["compression"] = pick(
        original["compression"], "reused representatives total_diff_bytes repeated_diff_bytes_omitted"
    )
    incremental = original["compression"].get("incremental")
    if incremental:
        # Only paths are used to highlight reused files. Keep compact commit labels
        # here and the full parent SHA once, in iteration.previous_head_sha.
        plan["compression"]["incremental"] = dict(
            pick(incremental, "mode submitted_files invalidated"),
            origins={path: sha[:8] for path, sha in incremental["origins"].items()},
        )
    plan["routing"] = {
        "ledger": original["routing"]["ledger"],
        "dispute": pick(
            original["routing"]["dispute"],
            "paths status reason focus risk stop_reason trace citations observation impact uncertainty next_step",
        ),
    }
    plan["evidence"] = [pick(e, "id claim trace citations stop_reason verdict usage") for e in original["evidence"]]
    plan["claim_excerpt"] = claim_excerpt(directory, original, snapshot)
    plan["manual_reviews"] = []
    plan["comments"] = build_comments(snapshot, original)
    plan["coverage"] = plan_coverage(original)
    plan["snapshot_verified"] = True
    plan["workspace"] = dict(revision=0, scope_overrides={}, selected_drafts=None, draft_text=None)
    return plan


def export_record(job, directory, original):
    from pr_agent.reviewpilot.preview import diff_preview, source_preview

    plan = public_plan(directory, original)
    diffs, sources, manual = {}, {}, {}
    limit = AUTOGPT_LINES if job["id"] == "demo-autogpt" else PREVIEW_LINES
    for row in plan["files"]:
        path = row["path"]
        diff = diff_preview(directory, original, path)
        if diff["diff"]:
            lines = diff["diff"].splitlines(keepends=True)
            # One unchanged comment in this archived patch exposes a local home
            # directory. Never rewrite a cited source window or a changed line.
            if job["id"] == "demo-goose" and path == "ui/desktop/src/components/icons/TrashIcon.tsx":
                lines = [" // [local path omitted]\n" if line.startswith(" // /Users/") else line for line in lines]
                diff["diff"] = "".join(lines)
            if len(lines) > limit:
                diff.update(diff="".join(lines[:limit]), truncated=True)
        diffs[path] = diff
    for cite in citations(plan):
        key = source_key(cite)
        if key not in sources:
            # Replays the read, checks the captured blob and verifies the excerpt, then
            # returns only the original line window plus at most three lines on each side.
            sources[key] = source_preview(directory, original, **pick(cite, "path side start_line end_line"))
    if job["id"] == "demo-goose":
        # Interactive replay of the original, already billed Pro call. Do not alter
        # the historical route or invent a second receipt.
        routing = plan["routing"]
        ledger = [r for r in routing["ledger"] if r["stage"] == "arbitrate"]
        require(len(ledger) == 1 and ledger[0]["model"] == "deepseek-v4-pro", "Missing archived Pro receipt")
        require(CHEVRON in routing["dispute"]["paths"], "Missing archived focus")
        plan["replay_path"] = CHEVRON
        manual[CHEVRON] = dict(path=CHEVRON, created_at=job["created_at"], ledger=ledger, dispute=routing["dispute"])
    return dict(plan=plan, diffs=diffs, sources=sources, manual=manual)


def load_recordings(root, library):
    from pr_agent.reviewpilot.import_plan import import_plan
    from pr_agent.reviewpilot.presets import load_presets
    from pr_agent.reviewpilot.workbench import JobStore

    jobs = JobStore(root)
    jobs.initialize()
    jobs.add_presets(load_presets(root, library=library))
    archive = library / "m5" / "artifacts" / PARCEL
    for folder, digest in [(archive, V2), (archive / "previous", V1)]:
        require((folder / "capture").is_dir(), "Expected an extracted offline Actions artifact with capture/")
        require(hashlib.sha256((folder / "review-plan.json").read_bytes()).hexdigest() == digest, "Artifact mismatch")
    first, second = asyncio.run(import_plan(archive / "review-plan.json", home=root, sha256=V2))
    ids = {"demo-parcel-v1": first, "demo-parcel-v2": second}
    for name, captured in RECORDINGS.items():
        job_id = ids.get(name, name)
        (job,) = jobs.list(job_id)
        plan, directory, *_ = jobs.read(job_id)
        # The importer assigns local random IDs and current timestamps. Expose only
        # stable names, verified historical review states and blank visitor overlays.
        job.update(id=name, created_at=captured, events=[], preset=name.split("-")[1], read_only=name.endswith("-v1"))
        yield job, export_record(job, directory, plan)


def check(index, records):
    require([job["id"] for job in index["jobs"]] == list(RECORDINGS), "Unexpected demo index")
    for job in index["jobs"]:
        data = records[job["id"]]
        plan = data["plan"]
        require(plan["snapshot"]["head_sha"] == job["head_sha"], "Revision mismatch")
        require(plan["review_gate"] == job["review_gate"], "Inconsistent gate")
        require(plan["expected_files"] == len(data["diffs"]), "Missing patch")
        require(set(data["diffs"]) == {r["path"] for r in plan["files"]}, "Wrong file list")
        limit = AUTOGPT_LINES if job["id"] == "demo-autogpt" else PREVIEW_LINES
        for key, preview in data["diffs"].items():
            require(preview["path"] == key and preview["diff"], "Unavailable preview")
            require(len(preview["diff"].splitlines()) <= limit, "Unbounded diff")
        require({source_key(c) for c in citations(plan)} == set(data["sources"]), "Unexpected source window")
        for c in citations(plan):
            src = data["sources"][source_key(c)]
            begin, end = c["start_line"] - src["start_line"], c["end_line"] - src["start_line"] + 1
            require(0 <= begin < end <= len(src["lines"]), "Invalid source window")
            require(src["commit_sha"] == c["commit_sha"] and src["path"] == c["path"], "Citation mismatch")
            require(
                c["verification"] == "exact_match" and "\n".join(src["lines"][begin:end]) == c["excerpt"],
                "Unverified citation",
            )
        require(not PRIVATE.search(encode(data)), "Potential private data in recording")
    for name in ("django", "parcel"):
        prev, curr = (records[f"demo-{name}-v{n}"]["plan"] for n in (1, 2))
        require(curr["iteration"]["previous_head_sha"] == prev["snapshot"]["head_sha"], "Broken version history")
    goose = records["demo-goose"]
    require(goose["manual"][CHEVRON]["dispute"] == goose["plan"]["routing"]["dispute"], "Replay changed")
    require(records["demo-autogpt"]["plan"]["claim_excerpt"], "Missing author claim")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, default=ROOT.parent / ".reviewpilot")
    parser.add_argument("--check", action="store_true", help="Only verify the published data, no captures required")
    args = parser.parse_args()
    path = SHOWCASE / "index.json"
    if args.check:
        index = json.loads(path.read_bytes())
        records = {k: json.loads((SHOWCASE / f"{k}.json").read_bytes()) for k in RECORDINGS}
    else:
        os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
        with tempfile.TemporaryDirectory() as tmp:
            records, index = {}, {"jobs": []}
            for job, bundle in load_recordings(Path(tmp), args.library.absolute()):
                index["jobs"].append(job)
                records[job["id"]] = bundle
    check(index, records)
    require((SHOWCASE / "THIRD_PARTY_NOTICES.txt").is_file(), "Missing third-party notices")
    if not args.check:
        for name, bundle in records.items():
            (SHOWCASE / f"{name}.json").write_bytes((encode(bundle) + "\n").encode())
        path.write_bytes((encode(index) + "\n").encode())
    for name, bundle in records.items():
        print(name, len(bundle["diffs"]), "patches,", len(bundle["sources"]), "source windows")


if __name__ == "__main__":
    main()
