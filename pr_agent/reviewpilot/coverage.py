"""Account for each patch exactly once, independently of risk and human approval."""

import re
from collections import Counter

KINDS = ("full", "reused", "sampled", "folded", "uncovered")


def plan_coverage(plan, *, verified=True):
    """Resolve direct and cached reads before crediting peers. A planned shortcut is not a model read."""
    files = {f["path"]: f for f in plan["files"]}
    stats = plan.get("compression", {})
    inc = stats.get("incremental", {})
    prior = inc.get("previous_head_sha")
    reused = set(stats.get("reused", []))
    invalid = set(inc.get("invalidated", {})) | set(inc.get("changed_paths", [])) | set(inc.get("submitted_files", []))
    head = plan["snapshot"]["head_sha"]
    can_reuse = (inc.get("mode") == "incremental" and prior and prior != head
                 and plan.get("iteration", {}).get("previous_head_sha", prior) == prior)
    active = verified and plan["mode"] == "replay"
    result = dict.fromkeys(files, "uncovered")
    if active:
        for path, f in files.items():
            if f["acquisition"] != "complete" or not f.get("patch_sha256"):
                continue
            if f["analysis"] == "succeeded":
                if f["model_input"] == "full_diff":
                    result[path] = "full"
                elif (f["model_input"] == "metadata_only" and f["method"] == "fold"
                      and f["role"] in {"generated", "lockfile"}):
                    result[path] = "folded"
            elif (can_reuse and f["analysis"] == "not_run" and f["model_input"] == "none"
                  and f["method"] == "inspect" and f["reason"] and path in reused and path not in invalid
                  and f["scope"] in {"core", "supporting"}):
                origin = inc.get("origins", {}).get(path)
                if origin and origin != head and re.fullmatch("[0-9a-f]{40}", origin):
                    result[path] = "reused"

        peers = stats.get("representatives", {})
        for group in plan["groups"]:
            if not group["samples"]:
                continue
            samples = set(group["samples"])
            exceptions = set(group["exceptions"])
            if samples & exceptions or not all(
                result.get(p) in {"full", "reused"} and p in group["paths"]
                and files[p]["method"] == "inspect" and files[p]["scope"] in {"core", "supporting"}
                for p in samples
            ):
                continue
            for path in group["paths"]:
                lead = peers.get(path)
                if lead not in samples or path in exceptions or path in samples:
                    continue
                f = files[path]
                if (f["method"] == "sample" and f["acquisition"] == "complete" and f.get("patch_sha256")
                        and f["analysis"] == "not_run" and f["model_input"] == "none"
                        and f["scope"] == files[lead]["scope"]):
                    result[path] = "sampled"

    counts = Counter(result.values())
    total = max(len(plan["files"]), plan["expected_files"])
    covered = len(result) - counts["uncovered"]
    counts["uncovered"] = total - covered
    complete = (verified and plan["inventory"] == "complete" and total > 0
                and covered == total == plan["expected_files"])
    return dict(complete=complete, total=total, covered=covered,
                counts={k: counts[k] for k in KINDS}, by_path=result)
