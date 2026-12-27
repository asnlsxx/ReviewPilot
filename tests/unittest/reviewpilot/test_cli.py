import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from pr_agent import cli
from pr_agent.agent import pr_agent
from pr_agent.agent.command_registry import resolve_command
from pr_agent.commands.review_plan import ReviewPlanCommand


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    monkeypatch.delenv("PR_AGENT_EXTRA_CONFIG_URL", raising=False)
    directory = tmp_path / "PR 快照"
    directory.mkdir()
    return str(directory)


@pytest.fixture
def build_plan(monkeypatch):
    build = AsyncMock(return_value={"kind": "ReviewPlan", "mode": "rules_only", "inventory": "complete"})
    monkeypatch.setitem(sys.modules, "pr_agent.reviewpilot.pipeline", SimpleNamespace(build_plan=build))
    return build


def test_snapshot_command_is_separate():
    spec = resolve_command("/review_plan")
    assert spec.command is ReviewPlanCommand
    assert spec.command is not resolve_command("/review").command
    assert spec.snapshot_only and spec.json_output == "review_plan"
    assert spec.check_run is None


def test_default_is_deepseek(snapshot, build_plan):
    build_plan.return_value.update(mode="replay")
    assert cli.run(["--snapshot", snapshot, "review_plan"]) == 0
    build_plan.assert_awaited_once_with(snapshot, model="deepseek-flash")


@pytest.mark.parametrize("flags", [["--rules-only"]])
def test_local_rules_never_dispatch_to_a_provider(flags, snapshot, build_plan, monkeypatch, capsys):
    monkeypatch.setattr(cli, "PRAgent", Mock(side_effect=AssertionError("Unexpected provider dispatch")))
    monkeypatch.setattr(cli, "inject_artifact_context", Mock(side_effect=AssertionError("Unexpected artifact")))
    assert cli.run(["--snapshot", snapshot, *flags, "review_plan"]) == 0
    assert json.loads(capsys.readouterr().out) == build_plan.return_value
    build_plan.assert_awaited_once_with(snapshot, model=None)


def test_startup_warnings_and_pipeline_logs_stay_off_stdout(snapshot):
    script = """
import os
import sys
from types import SimpleNamespace
os.environ.pop("LITELLM_LOCAL_MODEL_COST_MAP", None)
def no_external_access(event, args):
    if event == "socket.getaddrinfo" and args[0] not in ("127.0.0.1", "::1", "localhost"):
        raise SystemExit("Attempted name resolution")
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in ("127.0.0.1", "::1"):
        raise SystemExit("Attempted network access")
sys.addaudithook(no_external_access)
async def mock_plan(directory, model):
    print("diagnostic")
    return {"kind": "ReviewPlan", "mode": "rules_only", "inventory": "complete"}
sys.modules["pr_agent.reviewpilot.pipeline"] = SimpleNamespace(build_plan=mock_plan)
from pr_agent.cli import run
raise SystemExit(run())
"""
    result = subprocess.run(
        [sys.executable, "-c", script, "--snapshot", snapshot, "--rules-only", "review_plan"],
        capture_output=True, timeout=45, check=True,
    )
    assert b"diagnostic" in result.stderr
    assert json.loads(result.stdout)["kind"] == "ReviewPlan"


def test_explicit_model_and_file(snapshot, tmp_path, build_plan, capsys):
    target = tmp_path / "计划.json"
    target.write_text("old", encoding="utf-8")
    build_plan.return_value.update(mode="replay", warnings=["证据不足"])
    args = ["--snapshot", snapshot, "--model", "ollama/qwen2.5:7b", "--json-output", str(target), "review_plan"]
    assert cli.run(args) == 0
    build_plan.assert_awaited_once_with(snapshot, model="ollama/qwen2.5:7b")
    assert json.loads(target.read_text(encoding="utf-8")) == build_plan.return_value
    assert not capsys.readouterr().out


@pytest.mark.parametrize("flags", [
    ["--pr_url", "https://github.com/org/repo/pull/1"],
    ["--issue_url", "https://github.com/org/repo/issues/1"],
    ["--stdin"], ["--diff-file", "x.diff"], ["--output", "x.md"], ["--json-output="],
    ["--extra_config_url", "host.toml"], ["--config-branch", "dev"], ["--unknown"],
    ["--rules-only", "--model", "ollama/qwen"], ["--model", "openai/gpt-4"],
    ["--model", "deepseek-v4-pro"], ["--focus-path", "x.py"], ["--pro-review-of", "plan.json"],
    ["--model=ollama/"], ["--model=ollama/../qwen"], ["--model=ollama/gpt:cloud"],
    ["--model=ollama/remote:7b-cloud"], ["--model=ollama/http://localhost/x"],
])
def test_snapshot_rejects_incompatible_flags(flags, snapshot, build_plan):
    with pytest.raises(SystemExit) as error:
        cli.run(["--snapshot", snapshot, *flags, "review_plan"])
    assert error.value.code == 2
    build_plan.assert_not_called()


@pytest.mark.parametrize("args", [
    ["review_plan"], ["--snapshot", "https://example.org", "review_plan"],
    ["--snapshot", ".", "review_plan", "--config.publish_output=true"],
    ["--snapshot", ".", "review_plan", "--json-output=x.json"],
    ["--snapshot", ".", "review"], ["--rules-only", "doctor"], ["--model", "ollama/qwen", "ask"],
])
def test_snapshot_requires_unambiguous_cli_invocation(args, build_plan):
    with pytest.raises(SystemExit) as error:
        cli.run(args)
    assert error.value.code == 2
    build_plan.assert_not_called()


@pytest.mark.parametrize("request_body", ["/REVIEW_PLAN --snapshot=sensitive", ["review_plan", "--snapshot=sensitive"]])
async def test_provider_dispatch_cannot_read_local_files(request_body, build_plan, monkeypatch):
    monkeypatch.setattr(pr_agent, "apply_repo_settings", lambda _: None)
    monkeypatch.setattr(pr_agent, "enforce_request_policy", lambda _: True)
    notify = Mock()
    assert await pr_agent.PRAgent().handle_request("https://example.org/pr/1", request_body, notify) is False
    notify.assert_not_called()
    build_plan.assert_not_called()


def test_snapshot_input_preserved(snapshot, build_plan, tmp_path):
    source = tmp_path / "PR 快照" / "pr.json"
    source.write_text("original", encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        cli.run(["--snapshot", snapshot, "--json-output", str(source), "review_plan"])
    assert error.value.code == 2
    assert source.read_text(encoding="utf-8") == "original"
    build_plan.assert_not_called()


@pytest.mark.parametrize("error", ["pipeline", "serialization", "replace"])
def test_failed_run_cannot_damage_previous_result(error, snapshot, build_plan, tmp_path, monkeypatch, capsys):
    target = tmp_path / "plan.json"
    target.write_text("old", encoding="utf-8")
    if error == "pipeline":
        build_plan.side_effect = RuntimeError("snapshot rejected")
    elif error == "serialization":
        build_plan.return_value["invalid"] = float("nan")
    else:
        monkeypatch.setattr("pr_agent.commands.review_plan.os.replace", Mock(side_effect=OSError("disk full")))
    assert cli.run(["--snapshot", snapshot, "--json-output", str(target), "review_plan"]) == 1
    assert target.read_text(encoding="utf-8") == "old"
    assert not list(tmp_path.glob(".review-plan-*"))
    assert "review_plan failed" in capsys.readouterr().err


@pytest.mark.parametrize(("flags", "inventory"), [(["--model=ollama/qwen"], "complete"), ([], "incomplete")])
def test_degraded_run_still_returns_plan(flags, inventory, snapshot, build_plan, capsys):
    build_plan.return_value.update(inventory=inventory)
    assert cli.run(["--snapshot", snapshot, *flags, "review_plan"]) == 3
    capture = capsys.readouterr()
    assert "degraded" in capture.err
    assert json.loads(capture.out) == build_plan.return_value


def test_review_saved_plan_only_calls_manual_route(monkeypatch, snapshot, tmp_path, capsys):
    from pr_agent.reviewpilot import pipeline, routing
    from pr_agent.reviewpilot import snapshot as capture
    from tests.unittest.reviewpilot.test_m3 import make_snapshot

    plan = tmp_path / "saved.json"
    plan.write_text('{"run_id":"unit"}', encoding="utf8")
    snap = make_snapshot(["x.py"])
    manual = AsyncMock(return_value=dict(dispute={"status": "check"}, ledger=[]))
    build = AsyncMock()
    monkeypatch.setattr(pipeline, "build_plan", build)
    monkeypatch.setattr(pipeline, "validate_plan", lambda p: None)
    monkeypatch.setattr(capture, "load_snapshot", lambda path: snap)
    monkeypatch.setattr(routing, "manual_review", manual)
    args = ["--snapshot", snapshot, "--pro-review-of", str(plan), "--focus-path", "x.py", "review_plan"]
    assert cli.run(args) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "SecondOpinion"
    manual.assert_awaited_once_with(snap, {"run_id": "unit"}, "x.py")
    build.assert_not_awaited()
    with pytest.raises(SystemExit):
        cli.run(["--json-output", str(plan), *args])
