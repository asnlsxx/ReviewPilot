"""Replay saved tool calls against the pinned local snapshots. No model, web or GitHub access."""

import argparse
import json
import os
from collections import Counter
from pathlib import Path

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from pr_agent.reviewpilot.evidence.dispute import replay_context
from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools
from pr_agent.reviewpilot.narrative import describe
from pr_agent.reviewpilot.pipeline import source_fingerprint, validate_plan
from pr_agent.reviewpilot.snapshot import load_snapshot
from scripts.archived_narrative import describe as archived_narrative


def require(check, reason):
    if not check:
        raise ValueError(reason)


def audit(plan, snapshot):
    validate_plan(plan)
    require(plan["snapshot"] == snapshot.identity, "Snapshot mismatch")
    expected = {f["path"]: f for f in snapshot.files}
    if plan["policy_version"] == "v2" and "incremental" in plan["compression"]:
        from pr_agent.reviewpilot.change_context import build_index
        require(build_index(snapshot, plan["files"]) == plan["compression"].get("change_index"), "Index differs")
    require(expected.keys() == {f["path"] for f in plan["files"]}, "Paths differ")
    for item in plan["files"]:
        require(all(item[k] == v for k, v in expected[item["path"]].items()), "File revision mismatch")
    totals = Counter({k: plan["usage"][k] for k in ("model_calls", "tool_calls", "input_tokens", "output_tokens")})
    totals.update(files=len(expected), drafts=len(plan["draft"]))
    for ev in plan["evidence"]:
        signal = next(s for s in plan["signals"] if s["id"] == ev["signal_id"])
        if signal["rule"] == "behavior_test":
            from pr_agent.reviewpilot.behavior import replay_behavior
            replay_behavior(snapshot, signal, ev)
        else:
            require("behavior" not in ev, "Misplaced behavior evidence")
        totals[ev["verdict"]] += 1
        tools = ReadOnlyTools(snapshot)
        reads = {}
        require(ev["usage"]["tool_calls"] == len(ev["trace"]), "Incomplete tool trace")
        for step in ev["trace"]:
            result = tools.call(step["tool"], step["args"])
            require(result.get("read_id") == step["read_id"], "Different read order")
            if step["read_id"]:
                reads[step["read_id"]] = tools.verify(result)
            if "hits" in step:
                require(step["hits"] == len(result["hits"]) and step["files_scanned"] == result["files_scanned"]
                        and step["truncated"] == result["truncated"], "Search results differ")
            totals[step["origin"]] += 1
        for cite in ev["citations"]:
            require(reads.get(cite["read_id"]) == cite, "Citation mismatch")
            totals["citations"] += 1
    dispute = plan.get("routing", {}).get("dispute", {})
    if dispute.get("trace"):
        replay_context(snapshot, dispute)
        totals["arbitration_tools"] += len(dispute["trace"])
        totals["arbitration_citations"] += len(dispute["citations"])
    require(totals["tool_calls"] == totals["tool_call"] + totals["verifier"] + totals["arbitration_tools"],
            "Counters differ")
    rendered = describe(plan, snapshot) if plan["policy_version"] in {"m4.6", "v2"} else archived_narrative(plan)
    require(rendered == (plan["review_summary"], plan["draft"]), "Draft or summary changed")
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshots", type=Path)
    parser.add_argument("plans", type=Path, nargs="+")
    parser.add_argument("--check-engine", action="store_true", help="Require the recorded code fingerprint")
    args = parser.parse_args()
    totals, seen, versions = Counter(), set(), set()
    for path in args.plans:
        plan = json.loads(path.read_bytes())
        ident = plan["snapshot"]
        key = ident["repo"], ident["pr"], ident["head_sha"]
        require(key not in seen, "Duplicate PR version in this development run")
        seen.add(key)
        versions.add(plan["engine_source_sha256"])
        validate_plan(plan)
        folders = list(args.snapshots.glob(f"*-{ident['pr']}/{ident['head_sha'][:8]}"))
        require(len(folders) == 1, "Missing or ambiguous snapshot")
        totals.update(audit(plan, load_snapshot(folders[0])))
        print(path.name, "OK")
    require(len(versions) == 1, "Different engine versions")
    if args.check_engine:
        require(source_fingerprint() in versions, "Working tree differs from the recorded run")
    print(json.dumps(dict(totals), sort_keys=True))


if __name__ == "__main__":
    main()
