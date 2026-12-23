"""Run the checked-out planner on a pinned public PR; GitHub writes belong to the caller.

History must come from a trusted run on the same PR. Replay the preceding capture and
decisions into fresh local databases. Never execute, check out, or import code from the PR.
"""

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from pr_agent.reviewpilot.ci_card import render
from pr_agent.reviewpilot.coverage import plan_coverage
from pr_agent.reviewpilot.deepseek import DEFAULT_MODEL
from pr_agent.reviewpilot.github_fetch import GitHubFetchError, fetch_public_pr, parse_pr_url
from pr_agent.reviewpilot.pipeline import build_plan, source_fingerprint, validate_plan, with_iteration
from pr_agent.reviewpilot.snapshot import _json, _read, _sha, load_snapshot
from pr_agent.reviewpilot.store import ReviewStore
from scripts.audit_reviewpilot import audit


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _write(path, data):
    raw = (json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _tokens(plan):
    usage = plan["usage"]
    _require(usage["metering"] == "reported" or not usage["model_calls"], "No actual provider usage")
    return usage["input_tokens"] + usage["output_tokens"]


def compare(incremental, full):
    """Compare total usage on the same revision. The paid control never enters review history."""
    for plan in (incremental, full):
        validate_plan(plan)
        _require(plan["mode"] == "replay" and plan_coverage(plan)["complete"], "Incomplete comparison")
    _require(all(incremental.get(k) == full.get(k) for k in (
        "model_id", "snapshot", "engine_sha", "engine_source_sha256", "policy_version"
    )) and incremental["routing"]["dispute"]["policy"] == full["routing"]["dispute"]["policy"],
        "Different comparison input")
    inc, control = (p["compression"]["incremental"] for p in (incremental, full))
    _require(inc["mode"] == "incremental" and control["mode"] == "full_replan"
             and not full["compression"]["reused"], "Invalid control mode")
    current, baseline = incremental["iteration"], full["iteration"]
    _require(inc["previous_head_sha"] == control["previous_head_sha"] == current["previous_head_sha"]
             == baseline["previous_head_sha"] and inc["previous_head_sha"]
             and inc["pending_request_count"] == control["pending_request_count"]
             and current["revision"] == baseline["revision"], "Different comparison history")
    paths, other = ({f["path"]: f for f in p["files"]} for p in (incremental, full))
    _require(paths.keys() == other.keys() and all(
        paths[p].get(k) == other[p].get(k) for p in paths for k in ("patch_sha256", "old_blob", "new_blob")
    ), "Different comparison patches")
    cost, total = _tokens(incremental), _tokens(full)
    _require(total > 0, "Missing control token count")
    states = [{s["path"]: s["status"] for s in it["states"]} for it in (current, baseline)]
    return dict(full_tokens=total, incremental_tokens=cost, saved_percent=round(100 * (1 - cost / total), 2),
                reused=incremental["compression"]["reused"], submitted=inc["submitted_files"],
                changes_equal=current["changes"] == baseline["changes"], human_states_equal=states[0] == states[1],
                requests_equal=current["requests"] == baseline["requests"], requests=len(current["requests"]),
                scope_differences=[dict(path=p, incremental=f["scope"], full=other[p]["scope"])
                                   for p, f in paths.items() if f["scope"] != other[p]["scope"]])


def _identity(snapshot, url, head):
    owner, number = parse_pr_url(url)
    current = snapshot.identity
    _require(current["repo"].lower() == owner.lower() and current["pr"] == number
             and current["head_sha"] == _sha(head), "Captured revision differs from the event")


def _restore(previous, url, head, db):
    # Artifact selection must ALSO pin a trusted workflow/run. An internal checksum alone
    # does not establish who produced a report or approved its requested changes.
    store = ReviewStore(db)
    items = []
    while True:
        _require(len(items) < 12, "History chain too long")
        snapshot = load_snapshot(previous / "capture")
        _identity(snapshot, url, head)
        plan = _json(previous, "review-plan.json")
        _require(plan["engine_source_sha256"] == source_fingerprint(), "Previous engine does not match")
        audit(plan, snapshot)
        decisions = _json(previous, "decisions.json") if (previous / "decisions.json").exists() else None
        items.append((plan, snapshot, decisions))
        head = plan["iteration"]["previous_head_sha"]
        if head is None:
            break
        previous = previous / "previous"
    for plan, snapshot, decisions in reversed(items):
        iteration = store.record(snapshot, plan, decisions)
        _require(with_iteration(plan, iteration) == plan, "Previous decisions or rework differ")
    return len(items)


async def _capture(url, head, source, destination):
    if source is None:
        result = await fetch_public_pr(url, destination.parent)
        result.directory.rename(destination)
    else:
        original = load_snapshot(source)
        _identity(original, url, head)
        # Copy only captured inputs. Other files in a local source directory are never artifacts.
        destination.mkdir()
        names = {"pr.json", "pr-verify.json", "compare.json", "files.json", "review.diff", "capture.json",
                 "sources.json", "final-compare.json", "commits.json", "github-pages.json"}
        names.update(record["local"] for record in _json(source, "sources.json"))
        for name in sorted(names):
            if (source / name).exists():
                contents = _read(source, name)
                (destination / name).write_bytes(contents)
        checksums = "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                            for path in sorted(destination.iterdir()))
        (destination / "sha256sums").write_text(checksums, encoding="utf-8", newline="\n")
    snapshot = load_snapshot(destination)
    _identity(snapshot, url, head)
    return snapshot


async def run(args):
    parse_pr_url(args.pr_url)
    head = _sha(args.head)
    _require(bool(args.previous) == bool(args.previous_head), "Supply both previous artifact and previous head")
    _require(not args.compare_full or (args.previous and not args.rules_only),
             "Full comparison requires cloud inference and a previous run")
    out = args.output.absolute()
    _require(not any(p.is_symlink() or p.is_junction() for p in (out, *out.parents)), "Linked output")
    out.mkdir(parents=True, exist_ok=True)
    _require(not any(out.iterdir()), "Expected an empty output directory")
    model = None if args.rules_only else DEFAULT_MODEL
    with tempfile.TemporaryDirectory(dir=out) as temp:
        db = Path(temp) / "review.sqlite3"
        baseline = Path(temp) / "control.sqlite3"
        revision = 0
        if args.previous:
            _require(_sha(args.previous_head) != head, "Expected an earlier head")
            revision = _restore(args.previous, args.pr_url, args.previous_head, db)
            if args.compare_full:
                shutil.copyfile(db, baseline)  # fresh, closed, runner-owned database
        snapshot = await _capture(args.pr_url, head, args.snapshot, out / "capture")
        decisions = None
        if args.decisions:
            path = args.decisions
            config = _json(path.parent, path.name)
            _require(isinstance(config, dict), "Invalid reviewer configuration")
            decisions = {"head_sha": head, "expected_revision": revision, **config}
            _require(decisions["head_sha"] == head and decisions["expected_revision"] == revision,
                     "Stale reviewer configuration")

        async def analyze(database, *, full=False):
            plan = await build_plan(out / "capture", model, db=database, decisions=decisions, full_replan=full)
            audit(plan, snapshot)
            return plan

        plan = await analyze(db)
        summary = None
        if args.compare_full:
            control = await analyze(baseline, full=True)
            summary = compare(plan, control)
            _write(out / "full-plan.json", control)
            _write(out / "compare.json", summary)
        if decisions is not None:
            _write(out / "decisions.json", decisions)
        checksum = _write(out / "review-plan.json", plan)
        card = render(plan, snapshot, checksum, summary)
        (out / "comment.md").write_text(card, encoding="utf-8", newline="\n")
        return plan


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pr-url", required=True)
    p.add_argument("--head", required=True, help="Expected PR head SHA, not the merge commit")
    p.add_argument("--output", required=True, type=Path, help="New or empty output directory")
    p.add_argument("--previous", type=Path, help="Extracted artifact from a trusted prior review")
    p.add_argument("--previous-head", help="Expected head of that review")
    p.add_argument("--snapshot", type=Path, help="Use a pinned capture instead of fetching GitHub")
    p.add_argument("--decisions", type=Path, help="Approved review conditions from outside the PR")
    p.add_argument("--rules-only", action="store_true", help="Do not send changes to a model")
    p.add_argument("--compare-full", action="store_true", help="Pay for a second full plan on this revision")
    return p


def main():
    args = parser().parse_args()
    try:
        plan = asyncio.run(run(args))
    except GitHubFetchError as exc:
        raise SystemExit("GitHub capture failed: " + exc.code) from None
    except (KeyError, TypeError, ValueError, OSError) as exc:
        # The underlying error may contain untrusted PR text, local paths or configuration.
        raise SystemExit(f"Could not verify the pinned PR or previous artifact ({type(exc).__name__})") from None
    print(f"ReviewPilot {plan['engine_sha']} reviewed {plan['snapshot']['head_sha']}: {plan['review_gate']}")


if __name__ == "__main__":
    main()
