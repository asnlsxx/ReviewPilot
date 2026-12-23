"""GitHub.com boundary for the local composite action. Standard library, no PR code imports."""

import argparse
import http.client
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

MARKER = "<!-- reviewpilot:review-plan -->"
CAPTURE = re.compile(
    r"(?:pr|pr-verify|files|capture|sources|compare)\.json|review\.diff|sha256sums|source-\d{3,4}\.txt"
)
BOT = "github-actions[bot]"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def github(path, method="GET", body=None):
    repo = os.environ["GITHUB_REPOSITORY"]
    conn = http.client.HTTPSConnection("api.github.com", timeout=30)
    headers = {"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "User-Agent": "reviewpilot-action",
               "Accept": "application/vnd.github+json", "Content-Type": "application/json"}
    try:
        conn.request(method, f"/repos/{repo}/{path}", json.dumps(body) if body else None, headers)
        response = conn.getresponse()
        require(200 <= response.status < 300, f"GitHub {method} failed with HTTP {response.status}")
        return json.loads(response.read())
    finally:
        conn.close()


def revision(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value), "Expected a full commit SHA")
    return value


def trusted_run(event, before):
    """Only trust a prior successful run of this workflow for this same branch, repository and actor."""
    repo = os.environ["GITHUB_REPOSITORY"]
    workflow = github("actions/runs/" + str(int(os.environ["GITHUB_RUN_ID"])))["workflow_id"]
    for delay in (0, 3, 8):
        time.sleep(delay)
        for art in github("actions/artifacts?name=reviewpilot-" + before)["artifacts"]:
            if art["expired"] or art["name"] != "reviewpilot-" + before:
                continue
            run = github(f"actions/runs/{int(art['workflow_run']['id'])}")
            pr = event["pull_request"]
            matched_push = (run["event"] == "pull_request" and run["head_sha"] == before
                            and run["head_branch"] == pr["head"]["ref"])
            # A dispatch runs at the trusted base, so bind the requested PR/head
            # through the run title, then verify the downloaded plan again in CI.
            matched_retry = (
                run["event"] == "workflow_dispatch"
                and run["head_branch"] == event["repository"].get("default_branch")
                and run.get("display_title") == f"ReviewPilot retry #{pr['number']} @ {before}"
            )
            if (run["workflow_id"] == workflow and (matched_push or matched_retry)
                    and run["conclusion"] == "success"
                    and (run.get("head_repository") or {}).get("full_name") == repo
                    and run["actor"]["login"] == event["repository"]["owner"]["login"]):
                return int(run["id"])
    raise SystemExit("No trusted review for the preceding PR head. Check the previous run and artifact retention.")


def prepare(event):
    engine = revision(os.environ["ENGINE_SHA"])
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    require(sha == engine, "The checked-out engine differs from the requested pin")
    require(not subprocess.check_output(["git", "status", "--porcelain"]), "Expected a clean engine checkout")
    print("ReviewPilot engine", sha)
    outputs = {"head": revision(event["pull_request"]["head"]["sha"])}
    if event["action"] == "retry":
        outputs["number"] = int(event["pull_request"]["number"])
    if event["action"] == "synchronize" and os.environ["PORTABLE"] == "true":
        outputs["before"] = revision(event["before"])
        outputs["run"] = trusted_run(event, outputs["before"])
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        for key, value in outputs.items():
            print(f"{key}={value}", file=output)


def copy_review(source, target, portable, depth=0):
    require(depth < 12 and not source.is_symlink(), "Invalid archive ancestry")
    target.mkdir()
    names = ["review-plan.json", "decisions.json"]
    if depth == 0:
        names += ["comment.md", "compare.json", "full-plan.json"]
    for name in names:
        item = source / name
        if item.is_file():
            require(not item.is_symlink(), "Invalid artifact file")
            shutil.copyfile(item, target / name)
    if portable:
        capture = source / "capture"
        require(not capture.is_symlink(), "Invalid capture directory")
        (target / "capture").mkdir()
        for item in capture.iterdir():
            require(CAPTURE.fullmatch(item.name) and item.is_file() and not item.is_symlink(),
                    "Unexpected file in capture")
            shutil.copyfile(item, target / "capture" / item.name)
        if depth and (source / "previous").exists():
            copy_review(source / "previous", target / "previous", True, depth + 1)


def package(event, temp):
    source = temp / "rp-out"
    target = temp / "rp-artifact"
    data = json.loads((source / "review-plan.json").read_bytes())
    pr = event["pull_request"]
    require(data["engine_sha"] == os.environ["ENGINE_SHA"] and data["snapshot"]["head_sha"] == pr["head"]["sha"]
            and data["snapshot"]["repo"] == os.environ["GITHUB_REPOSITORY"]
            and data["snapshot"]["pr"] == pr["number"], "Unexpected report origin")
    usage = data["usage"]
    compression = data.get("compression", {})
    inc = compression.get("incremental", {})
    reuse_only = (os.environ.get("RP_BEFORE") and inc.get("mode") == "incremental"
                  and inc.get("submitted_files") == [] and compression.get("reused")
                  and usage["metering"] == "not_run" and usage.get("model_calls") == 0)
    require(data["mode"] == "replay" and (usage["metering"] == "reported" or reuse_only),
            "Model run incomplete. Check your DeepSeek settings, network and credits.")
    portable = os.environ["PORTABLE"] == "true"
    copy_review(source, target, portable)
    if portable and os.environ.get("RP_BEFORE"):
        copy_review(temp / "rp-previous", target / "previous", True, 1)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
        print((source / "comment.md").read_text(encoding="utf-8"), file=output)
        print("\nEngine commit " + data["engine_sha"], file=output)


def publish(event, temp):
    pr = event["pull_request"]
    body = (temp / "rp-artifact" / "comment.md").read_text(encoding="utf-8")
    require(body.startswith(MARKER + "\n") and len(body) <= 60000, "Unexpected review card")
    number = int(pr["number"])
    endpoint = f"issues/{number}/comments"
    existing = []
    for page in range(1, 51):
        rows = github(f"{endpoint}?per_page=100&page={page}")
        existing.extend(row for row in rows if row["user"]["login"] == BOT and row["user"]["type"] == "Bot"
                        and row["body"].startswith(MARKER + "\n"))
        if len(rows) < 100:
            break
    else:
        raise SystemExit("Comment inventory is incomplete")
    require(len(existing) <= 1, "Ambiguous bot comment")
    if github(f"pulls/{number}")["head"]["sha"] != pr["head"]["sha"]:
        print("A newer commit is already on the PR. Skipping the stale card.")
        return
    if existing:
        output = github(f"issues/comments/{int(existing[0]['id'])}", "PATCH", {"body": body})
    else:
        output = github(endpoint, "POST", {"body": body})
    print("Review card", output["html_url"])


def first_review_retry(event, step):
    """Recover only a single-commit, open PR. Never select a revision by branch name."""
    branch = event["repository"]["default_branch"]
    require(os.environ["GITHUB_REF"] == "refs/heads/" + branch, "Dispatch must use the default branch")
    number = event["inputs"]["pr_number"]
    require(re.fullmatch(r"[1-9][0-9]{0,10}", number), "Invalid PR number")
    head = revision(event["inputs"]["expected_head"])
    path = Path(os.environ["RUNNER_TEMP"]) / "rp-retry.json"
    if step == "prepare":
        pr = github(f"pulls/{number}")
        require(pr["state"] == "open" and pr["commits"] == 1 and pr["base"]["ref"] == branch,
                "Retry only the initial review of an open PR against the default branch")
        # Only retain the fields needed by the unprivileged packaging step.
        summary = dict(number=pr["number"], user={"login": pr["user"]["login"]})
        for side in ("base", "head"):
            summary[side] = dict(repo={"full_name": pr[side]["repo"]["full_name"]}, sha=pr[side]["sha"])
        path.write_text(json.dumps(summary), encoding="utf-8")
    pr = json.loads(path.read_bytes())
    require(pr["number"] == int(number) and pr["head"]["sha"] == head, "PR head changed")
    event.update(action="retry", pull_request=pr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["prepare", "package", "publish"])
    step = parser.parse_args().step
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    repo = os.environ["GITHUB_REPOSITORY"]
    owner = event["repository"]["owner"]["login"]
    require(event["repository"]["full_name"] == repo and not event["repository"]["private"]
            and os.environ["GITHUB_ACTOR"] == owner == os.environ.get("GITHUB_TRIGGERING_ACTOR", owner),
            "Only the public repository owner can run this action")
    dispatch = os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
    if dispatch:
        first_review_retry(event, step)
    pr = event["pull_request"]
    # An owner can retry the first review by amending the PR description.
    # Later revisions always need synchronize's authenticated "before" SHA.
    supported = event["action"] in ("opened", "synchronize") or (
        event["action"] == "edited" and pr.get("commits") == 1 and "body" in event.get("changes", {})
    )
    require((dispatch or (os.environ["GITHUB_EVENT_NAME"] == "pull_request" and supported))
            and pr["base"]["repo"]["full_name"] == repo and pr["head"]["repo"]["full_name"] == repo
            and owner == pr["user"]["login"],
            "Only the owner's same-repository public PRs are supported by this demo action")
    if step == "prepare":
        prepare(event)
    else:
        (package if step == "package" else publish)(event, Path(os.environ["RUNNER_TEMP"]))


if __name__ == "__main__":
    main()
