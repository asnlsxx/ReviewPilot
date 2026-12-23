from unittest.mock import AsyncMock, patch

import pytest

from pr_agent.reviewpilot.evidence.agent import investigate
from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools
from pr_agent.reviewpilot.runtime import AGENT_LIMITS, Meter
from pr_agent.reviewpilot.snapshot import Snapshot


@pytest.fixture
def snap():
    identity = {"head_sha": "a" * 40, "base_sha": "b" * 40}
    return Snapshot(identity, "", "", [{"path": "one.ts"}], {"one.ts": "+foo"}, {
        ("base", "package.json"): '{\n  "workspaces": ["one"]\n}\n',
        ("head", "package.json"): '{"workspaces":["two"]}',
        ("base", ".env"): "secret",
        ("head", "test_one.py"): "something",
    }, [], 1)


def test_five_tools_share_no_host_or_write_capability(snap):
    tools = ReadOnlyTools(snap)
    assert tools.call("list_changed_files", {})["paths"] == ["one.ts"]
    assert tools.call("read_diff", {"path": "one.ts"})["excerpt"] == "+foo"
    assert tools.call("find_tests", {"side": "head"})["hits"] == [{"path": "test_one.py"}]
    assert tools.call("search_code", {"side": "base", "query": "secret"})["hits"] == []
    assert tools.call("search_code", {"side": "base", "query": "workspaces"})["hits"][0]["line"] == 2
    for name in ("bash", "write_file", "exec", "fetch", "submit_evidence"):
        with pytest.raises(ValueError):
            tools.call(name, {})


@pytest.mark.parametrize("bad", ["/abs", "../one", "c:\\one", ".git/config", ".env", "a/secrets.txt",
                                 "http://example.org", "one/../two", "one.key", ".ssh/id_rsa", ".npmrc"])
def test_disallowed_paths_even_if_in_capture(snap, bad):
    snap.contents["base", bad] = "private"
    with pytest.raises(ValueError):
        ReadOnlyTools(snap).call("read_file", dict(side="base", path=bad, start_line=1, end_line=1))


@pytest.mark.parametrize("edit", [{"side": "head"}, {"read_id": "fiction"}, {"start_line": 1},
                                  {"end_line": 3}, {"excerpt": "made up"}, {"path": ".env"},
                                  {"commit_sha": "e" * 40}, {"end_line": 2.0}])
def test_each_citation_field_is_bound_to_the_actual_read(snap, edit):
    tools = ReadOnlyTools(snap)
    ref = tools.call("read_file", dict(side="base", path="package.json", start_line=2, end_line=2))
    assert tools.verify(ref)["commit_sha"] == "b" * 40
    with pytest.raises(ValueError):
        tools.verify({**ref, **edit})
    with pytest.raises(ValueError):
        ReadOnlyTools(snap).verify(ref)


async def test_hallucinated_workspace_is_not_supported_by_an_unrelated_read(snap):
    model = AsyncMock(side_effect=[{"action": "read_manifest"}, {"action": "confirm_r1"}])
    signal = {"id": "s1", "rule": "new_nested_lockfile", "paths": ["two/package-lock.json"]}
    with patch("pr_agent.reviewpilot.evidence.agent.choose", model):
        ev = await investigate(snap, "run", signal, "ollama/demo", Meter(AGENT_LIMITS))
    assert ev["verdict"] == "unverified"
    assert ev["citations"] == []


async def test_agent_can_follow_search_then_read_then_verify(snap):
    choices = [{"action": k} for k in ("search_workspace", "read_declaration", "confirm_r1")]
    signal = {"id": "s1", "rule": "new_nested_lockfile", "paths": ["one/package-lock.json"]}
    with patch("pr_agent.reviewpilot.evidence.agent.choose", AsyncMock(side_effect=choices)):
        ev = await investigate(snap, "run", signal, "ollama/demo", Meter(AGENT_LIMITS))
    assert ev["verdict"] == "supported"
    assert ev["citations"][0]["excerpt"] == '  "workspaces": ["one"]'
    assert ev["trace"][0]["tool"] == "search_code"
    assert ev["usage"]["tool_calls"] == 3
