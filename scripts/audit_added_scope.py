"""Offline check for an earlier PR prefix ending immediately before a disjoint, additive commit.

Use a recorded GitHub PR mailbox and REST history. Reject overlapping, deleted, renamed, ambiguous
or truncated path histories. This comparison exercises the state transition without a new model run.
"""

import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from pr_agent.reviewpilot.preflight import preflight
from pr_agent.reviewpilot.snapshot import Snapshot, load_snapshot
from pr_agent.reviewpilot.store import ReviewStore
from scripts.audit_reviewpilot import audit, require


def prior_prefix(directory, mailbox, current):
    history = json.loads((directory / "commits.json").read_bytes())
    raw = mailbox.read_bytes().decode("utf-8")
    messages = re.split(r"(?m)^From ([0-9a-f]{40}) Mon Sep 17 00:00:00 2001\r?$", raw)
    require(messages[1::2] == [row["sha"] for row in history], "Mailbox and commit history differ")
    sha = current.identity["head_sha"]
    position = messages[1::2].index(sha)
    require(position > 0, "No earlier PR prefix")
    files = {f["path"]: f for f in current.files}
    seen, last = {}, set()
    parent = current.identity["merge_base_sha"]
    for n, row in enumerate(history[:position + 1]):
        require([x["sha"] for x in row["parents"]] == [parent], "Non-linear history")
        parent = row["sha"]
        parts = re.split(r"(?m)(?=^diff --git )", messages[2 * n + 2])[1:]
        require(bool(parts), "Empty or truncated commit")
        for part in parts:
            match = re.match(r"diff --git a/([^\r\n]+) b/\1\r?\n", part)
            index = re.search(r"(?m)^index ([0-9a-f]{7,40})\.\.([0-9a-f]{7,40})", part)
            require(match and index and match[1] in files, "Unsupported rename or ambiguous file")
            path = match[1]
            require(not re.fullmatch("0+", index[2]), "Deletion requires a full comparison")
            if n == position:
                require(path not in seen, "New commit overlaps an earlier path")
                last.add(path)
            previous = seen.get(path, files[path]["old_blob"] or "0" * 40)
            require(previous.startswith(index[1]) or index[1].startswith(previous), "Broken blob chain")
            seen[path] = index[2]
    require(set(seen) == set(files) and all(files[p]["new_blob"].startswith(h) for p, h in seen.items()),
            "Mailbox does not end at the observed inventory")
    kept = [f for f in current.files if f["path"] not in last]
    text = "\n".join(row["commit"]["message"] for row in history[:position])
    title, _, body = text.partition("\n")
    identity = dict(current.identity, head_sha=history[position - 1]["sha"],
                    metadata_sha256=hashlib.sha256((title + "\n\n" + body).encode()).hexdigest())
    patches = {f["path"]: current.patches[f["path"]] for f in kept}
    return Snapshot(identity, title, body, kept, patches, {}, ["Offline mailbox prefix"], len(kept))


def check(directory, mailbox, plan_file):
    current = load_snapshot(directory)
    plan = json.loads(plan_file.read_bytes())
    audit(plan, current)
    prior = prior_prefix(directory, mailbox, current)
    files, signals = preflight(prior)
    # No earlier model opinion or human approval is assumed. All earlier files begin pending.
    baseline = dict(snapshot=prior.identity, inventory="complete", files=files, signals=signals,
                    run_id="offline-prefix-" + prior.identity["head_sha"], groups=[], evidence=[])
    with tempfile.TemporaryDirectory() as temp:
        db = ReviewStore(Path(temp) / "scope.sqlite3")
        db.record(prior, baseline)
        outcome = db.record(current, plan)
    return dict(source="offline_mailbox_prefix", mailbox_sha256=hashlib.sha256(mailbox.read_bytes()).hexdigest(),
                previous=prior.identity["head_sha"], head=current.identity["head_sha"],
                unchanged=outcome["changes"]["unchanged"], added=outcome["changes"]["added"],
                new_scope=outcome["new_scope"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("mailbox", type=Path)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    print(json.dumps(check(args.snapshot, args.mailbox, args.plan), indent=2, ensure_ascii=False))
