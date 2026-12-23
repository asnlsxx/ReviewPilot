"""Exercise the composite action's GitHub boundary without a token, network or runner."""

import json
import sys
from unittest.mock import Mock

import pytest

from pr_agent.reviewpilot import ci
from pr_agent.reviewpilot.ci_card import MARKER
from scripts import reviewpilot_actions as bridge
from tests.unittest.reviewpilot.test_ci import FIRST, SECOND, args, capture
from tests.unittest.reviewpilot.test_ci import infer as infer

REPO = "Org/demo"
PIN = "a" * 40
CARD = MARKER + "\n### ReviewPilot · Updated review\n"


@pytest.fixture
def event(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge, "github", Mock(side_effect=AssertionError("Unexpected GitHub call")))
    monkeypatch.setattr(bridge.time, "sleep", lambda _: None)
    for name, value in dict(GITHUB_REPOSITORY=REPO, GITHUB_RUN_ID="121", GITHUB_ACTOR="Org",
                            GITHUB_TRIGGERING_ACTOR="Org", GITHUB_EVENT_NAME="pull_request",
                            GITHUB_EVENT_PATH=tmp_path / "event.json", GITHUB_OUTPUT=tmp_path / "output",
                            GITHUB_STEP_SUMMARY=tmp_path / "summary", RUNNER_TEMP=tmp_path, ENGINE_SHA=PIN,
                            PORTABLE="true", RP_BEFORE=FIRST).items():
        monkeypatch.setenv(name, str(value))
    return dict(action="synchronize", before=FIRST,
                repository=dict(full_name=REPO, owner=dict(login="Org"), private=False),
                pull_request=dict(number=12, user=dict(login="Org"), base=dict(repo=dict(full_name=REPO)),
                                  head=dict(sha=SECOND, ref="fix", repo=dict(full_name=REPO))))


@pytest.mark.parametrize("problem", ["repo", "fork", "private", "author", "rerun", "event"])
def test_main_rejects_untrusted_inputs(event, tmp_path, monkeypatch, problem):
    if problem == "repo":
        event["repository"]["full_name"] = "Other/demo"
    elif problem == "fork":
        event["pull_request"]["head"]["repo"]["full_name"] = "Other/demo"
    elif problem == "private":
        event["repository"]["private"] = True
    elif problem == "author":
        event["pull_request"]["user"]["login"] = "Other"
    elif problem == "rerun":
        monkeypatch.setenv("GITHUB_TRIGGERING_ACTOR", "Other")
    else:
        monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    (tmp_path / "event.json").write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["reviewpilot_actions.py", "publish"])
    with pytest.raises(SystemExit, match="owner"):
        bridge.main()


@pytest.mark.parametrize("count,field", [(1, "body"), (2, "body"), (1, "title")])
def test_owner_can_retry_initial_description_only(event, tmp_path, monkeypatch, count, field):
    event.update(action="edited", changes={field: {"from": "initial"}})
    event["pull_request"]["commits"] = count
    (tmp_path / "event.json").write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["reviewpilot_actions.py", "prepare"])
    prepare = Mock()
    monkeypatch.setattr(bridge, "prepare", prepare)
    if count == 1 and field == "body":
        bridge.main()
        prepare.assert_called_once_with(event)
    else:
        with pytest.raises(SystemExit, match="owner"):
            bridge.main()


def test_prepare_uses_pinned_checkout_and_verified_history(event, tmp_path, monkeypatch):
    git = Mock(side_effect=[SECOND, PIN, b"dirty", PIN, b""])
    monkeypatch.setattr(bridge.subprocess, "check_output", git)
    with pytest.raises(SystemExit, match="pin"):
        bridge.prepare(event)
    with pytest.raises(SystemExit, match="clean"):
        bridge.prepare(event)
    assert not (tmp_path / "output").exists()

    good = dict(workflow_id=7, event="pull_request", conclusion="success", head_sha=FIRST,
                head_repository=dict(full_name=REPO), head_branch="fix", actor=dict(login="Org"))
    mutations = [dict(workflow_id=8), dict(event="push"), dict(conclusion="failure"), dict(head_sha=SECOND),
                 dict(head_repository=dict(full_name="Other/demo")), dict(head_branch="other"),
                 dict(actor=dict(login="Other")), {}]
    rows = {f"actions/runs/{i}": dict(good, id=i) | changes for i, changes in enumerate(mutations, 1)}
    rows["actions/runs/121"] = dict(workflow_id=7)
    rows[f"actions/artifacts?name=reviewpilot-{FIRST}"] = dict(artifacts=[
        dict(name=f"reviewpilot-{FIRST}", expired=i == 0, workflow_run=dict(id=i))
        for i in range(len(mutations) + 1)
    ])
    monkeypatch.setattr(bridge, "github", rows.__getitem__)
    bridge.prepare(event)
    assert (tmp_path / "output").read_text().splitlines() == [f"head={SECOND}", f"before={FIRST}", "run=8"]
    rows["actions/runs/8"]["conclusion"] = "cancelled"
    with pytest.raises(SystemExit, match="No trusted"):
        bridge.trusted_run(event, FIRST)
    event["repository"]["default_branch"] = "main"
    retry = rows["actions/runs/2"]
    retry.update(head_branch="main", head_sha=PIN, display_title=f"ReviewPilot retry #12 @ {FIRST}",
                 event="workflow_dispatch")
    assert bridge.trusted_run(event, FIRST) == 2
    retry["display_title"] = f"ReviewPilot retry #13 @ {FIRST}"
    with pytest.raises(SystemExit, match="No trusted"):
        bridge.trusted_run(event, FIRST)


@pytest.mark.parametrize("problem", ["ref", "head", "commits", "owner", "fork", "closed", None])
def test_dispatch_is_bound_to_one_owner_revision(event, tmp_path, monkeypatch, problem):
    pr = event.pop("pull_request")
    pr["base"].update(ref="main", sha=PIN)
    pr.update(state="closed" if problem == "closed" else "open", commits=2 if problem == "commits" else 1)
    if problem == "fork":
        pr["head"]["repo"]["full_name"] = "Elsewhere/demo"
    if problem == "owner":
        pr["user"]["login"] = "Someone"
    event["repository"]["default_branch"] = "main"
    event["inputs"] = dict(pr_number="12", expected_head=FIRST if problem == "head" else SECOND)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/untrusted" if problem == "ref" else "refs/heads/main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setattr(bridge, "github", Mock(return_value=pr))
    monkeypatch.setattr(bridge.subprocess, "check_output", Mock(side_effect=[PIN, b""]))
    (tmp_path / "event.json").write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["reviewpilot_actions.py", "prepare"])
    if problem:
        with pytest.raises(SystemExit):
            bridge.main()
        return
    bridge.main()
    assert (tmp_path / "output").read_text().splitlines() == [f"head={SECOND}", "number=12"]
    bridge.github.assert_called_once_with("pulls/12")
    bridge.first_review_retry(event, "package")
    assert event["pull_request"]["head"]["sha"] == SECOND
    assert bridge.github.call_count == 1


@pytest.mark.parametrize("calls,submitted", [(0, []), (1, []), (0, ["file"])])
def test_only_pure_reuse_can_skip_metering(event, tmp_path, monkeypatch, calls, submitted):
    out = tmp_path / "rp-out"
    out.mkdir()
    plan = dict(engine_sha=PIN, snapshot=dict(head_sha=SECOND, repo=REPO, pr=12), mode="replay",
                usage=dict(metering="not_run", model_calls=calls),
                compression=dict(incremental=dict(mode="incremental", submitted_files=submitted), reused=["old"]))
    (out / "review-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (out / "comment.md").write_text(CARD, encoding="utf-8")
    monkeypatch.setattr(bridge, "copy_review", Mock())
    if calls or submitted:
        with pytest.raises(SystemExit, match="incomplete"):
            bridge.package(event, tmp_path)
    else:
        bridge.package(event, tmp_path)
        assert bridge.copy_review.call_count == 2


def comment(login=bridge.BOT, kind="Bot", body=MARKER + "\nOriginal", number=47):
    return dict(user=dict(login=login, type=kind), body=body, id=number)


@pytest.mark.parametrize("action", ["create", "update", "stale", "ambiguous"])
def test_publish_only_edits_one_owned_anchor(event, tmp_path, monkeypatch, action):
    target = tmp_path / "rp-artifact"
    target.mkdir()
    (target / "comment.md").write_text(CARD, encoding="utf-8")
    first = [comment("someone", "User"), comment(bridge.BOT, "User"), comment("else[bot]"),
             comment(body="quoted " + MARKER)] * 25
    second = [] if action == "create" else [comment()]
    if action == "ambiguous":
        second.append(comment(number=48))
    writes = []

    def github(path, method="GET", body=None):
        if method == "GET":
            return {"issues/12/comments?per_page=100&page=1": first,
                    "issues/12/comments?per_page=100&page=2": second,
                    "pulls/12": {"head": {"sha": FIRST if action == "stale" else SECOND}}}[path]
        writes.append((path, method, body))
        return dict(html_url="https://github.com/Org/demo/pull/12#issuecomment-47")

    monkeypatch.setattr(bridge, "github", github)
    if action == "ambiguous":
        with pytest.raises(SystemExit, match="Ambiguous"):
            bridge.publish(event, tmp_path)
    else:
        bridge.publish(event, tmp_path)
    expected = {"create": [("issues/12/comments", "POST", dict(body=CARD))],
                "update": [("issues/comments/47", "PATCH", dict(body=CARD))]}
    assert writes == expected.get(action, [])


async def test_package_replay_keeps_only_review_artifacts(event, tmp_path, monkeypatch, infer):
    prev, out = tmp_path / "rp-previous", tmp_path / "rp-out"
    initial = await capture(monkeypatch, tmp_path, FIRST)
    await ci.run(args(prev, FIRST, initial))
    final = await capture(monkeypatch, tmp_path, SECOND)
    plan = await ci.run(args(out, SECOND, final, "--previous", prev, "--previous-head", FIRST, "--compare-full"))
    monkeypatch.setenv("ENGINE_SHA", plan["engine_sha"])
    for folder in (prev, out):
        (folder / "ignored.sqlite3").touch()
    bridge.package(event, tmp_path)
    target = tmp_path / "rp-artifact"
    assert {p.name for p in target.iterdir()} == {
        "review-plan.json", "capture", "comment.md", "previous", "compare.json", "full-plan.json",
    }
    assert {p.name for p in (target / "previous").iterdir()} == {"review-plan.json", "capture"}
    assert (target / "previous/capture/sha256sums").read_bytes() == (prev / "capture/sha256sums").read_bytes()
    assert not list(target.rglob("*.sqlite3"))
    assert plan["engine_sha"] in (tmp_path / "summary").read_text(encoding="utf-8")
    bridge.copy_review(out, tmp_path / "compact", False)
    assert not (tmp_path / "compact/capture").exists()
    (out / "capture/debug.log").touch()
    with pytest.raises(SystemExit, match="Unexpected file"):
        bridge.copy_review(out, tmp_path / "invalid", True)


@pytest.mark.parametrize("overrides", [
    {"head_sha": FIRST}, {"repo": "Other/demo"}, {"pr": 13},
])
def test_package_rejects_wrong_origin(tmp_path, event, overrides):
    out = tmp_path / "rp-out"
    out.mkdir()
    plan = dict(engine_sha=PIN, snapshot=dict(head_sha=SECOND, repo=REPO, pr=12) | overrides)
    (out / "review-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(SystemExit, match="origin"):
        bridge.package(event, tmp_path)
    assert not (tmp_path / "rp-artifact").exists()
