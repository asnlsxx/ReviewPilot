"""Exercise actual wire format and evidence binding without any live credentials or network."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest

from pr_agent.reviewpilot import deepseek, pipeline
from pr_agent.reviewpilot.evidence.agent import investigate
from pr_agent.reviewpilot.preflight import preflight
from pr_agent.reviewpilot.runtime import Meter, Stop
from pr_agent.reviewpilot.snapshot import Snapshot

FLASH = "deepseek-flash"
CI = ".github/workflows/check.yml"
IDENTITY = dict(repo="example/project", pr=21, base_sha="a" * 40, merge_base_sha="a" * 40,
                head_sha="b" * 40, metadata_sha256="c" * 64)


@pytest.fixture(autouse=True)
def isolated_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(deepseek, "ENV_FILE", tmp_path / "fake.env")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unit-test-only")


def sample(path=CI, text="  - uses: vendor/tool@v2", body="Bump the runner", before="  - uses: vendor/tool@v1"):
    item = dict(path=path, change="modified", added=1, removed=1, old_blob="d" * 40, new_blob="e" * 40,
                patch_sha256="f" * 64, acquisition="complete")
    patch = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,2 +1,2 @@\n context\n-{before}\n+{text}\n"
    contents = {("base", path): f"context\n{before}\n", ("head", path): f"context\n{text}\n"}
    return Snapshot(IDENTITY, "Change", body, [item], {path: patch}, contents, [], 1)


def call(name="read_file", **args):
    return {"tool_calls": [{"type": "function", "id": "call-" + name,
                            "function": {"name": name, "arguments": json.dumps(args)}}], "content": None}


def answer(**result):
    return {"content": json.dumps(result)}


def mock_transport(monkeypatch, snapshot, replies):
    sent = []
    monkeypatch.setattr(pipeline, "load_snapshot", lambda _: snapshot)

    async def post(self, url, **kwargs):
        assert url == "https://api.deepseek.com/chat/completions"
        assert not self.trust_env and not self.follow_redirects
        assert kwargs["headers"]["Authorization"] == "Bearer unit-test-only"
        payload = kwargs["json"]
        assert payload["model"] == FLASH
        assert payload["thinking"] == {"type": "disabled"}
        assert "unit-test-only" not in json.dumps(payload)
        sent.append(json.loads(json.dumps(payload)))
        reply = replies.pop(0)
        result = {"choices": [{"message": reply, "finish_reason": "tool_calls" if "tool_calls" in reply else "stop"}],
                  "usage": {"prompt_tokens": 100, "completion_tokens": 15}, "model": FLASH}
        return httpx.Response(200, request=httpx.Request("POST", url), json=result)

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return sent


@pytest.mark.parametrize("formatting", ["DEEPSEEK_API_KEY='{}' # local", 'export DEEPSEEK_API_KEY="{}"', "{}"])
def test_credentials_are_local_and_not_exported(formatting, monkeypatch):
    value = "sk-" + "x" * 24
    deepseek.ENV_FILE.write_text(formatting.format(value), encoding="utf-8-sig")
    assert deepseek._key() == "unit-test-only"
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert deepseek._key() == value


async def test_missing_credential_never_touches_network(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    sent = mock_transport(monkeypatch, sample(), [])
    plan = await pipeline.build_plan(".", FLASH)
    assert not sent and plan["mode"] == "rules_only"
    assert plan["evidence"][0]["stop_reason"] == "missing_key"
    assert not plan["draft"][0]["evidence_ids"]


async def test_cloud_config_read_is_bound_to_actual_changed_line(monkeypatch):
    sent = mock_transport(monkeypatch, sample(), [
        answer(f0={"scope": "core", "reason": "升级工作流依赖，核对运行时兼容性。"}),
        call(path=CI, side="head", start_line=2, end_line=2), answer(read_id="r1"),
    ])
    plan = await pipeline.build_plan(".", FLASH)
    assert len(sent) == 3 and sent[0]["response_format"]["type"] == "json_object"
    assert {t["function"]["name"] for t in sent[1]["tools"]} == {
        "list_changed_files", "read_diff", "read_file", "search_code", "find_tests"}
    assert sent[2]["messages"][-1]["role"] == "tool"
    assert sent[2]["messages"][-1]["tool_call_id"] == "call-read_file"
    assert plan["usage"]["input_tokens"] == 300 and plan["usage"]["output_tokens"] == 45
    assert plan["usage"]["metering"] == "reported"
    assert "兼容性" in plan["review_summary"]
    ev, = plan["evidence"]
    assert ev["trace"][0]["origin"] == "tool_call"
    assert ev["citations"][0]["excerpt"] == "  - uses: vendor/tool@v2"
    assert plan["draft"][0]["evidence_ids"] == [ev["id"]]
    assert "L2" in plan["draft"][0]["text"]
    assert "`vendor/tool@v2`" in plan["draft"][0]["text"]
    from scripts.audit_reviewpilot import audit
    assert audit(plan, sample())["drafts"] == 1
    edited = dict(plan, draft=[dict(plan["draft"][0], text="invented")])
    with pytest.raises(ValueError, match="Draft or summary changed"):
        audit(edited, sample())
    assert "unit-test-only" not in json.dumps(plan)
    plan["draft"][0]["evidence_ids"] = ["fabricated"]
    with pytest.raises(ValueError, match="Unsupported reference"):
        pipeline.validate_plan(plan)


@pytest.mark.parametrize("bad,reason", [
    ([call("bash", command="whoami")], "read_error"),
    ([call(path=".env", side="head", start_line=1, end_line=1)], "read_error"),
    ([call(path=CI, side="head", start_line=1, end_line=1), answer(read_id="r1")], "invalid_reference"),
    ([call(path=CI, side="head", start_line=2, end_line=2), answer(read_id="r9")], "invalid_reference"),
    ([answer(read_id="r1", path="invented.py", excerpt="foo")], "model_error"),
    ([answer(read_id=None)], "insufficient_evidence"),
    ([{"tool_calls": [{}]}], "model_error"),
])
async def test_reject_spoofed_citations_or_tools(monkeypatch, bad, reason):
    snap = sample()
    mock_transport(monkeypatch, snap, bad)
    ev = await investigate(snap, "run", preflight(snap)[1][-1], FLASH, Meter(deepseek.AGENT_LIMITS))
    assert not ev["citations"] and ev["verdict"] == "unverified" and ev["stop_reason"] == reason


async def test_existing_test_never_proves_execution(monkeypatch):
    snap = sample("src/server.py", "level = 3", "Ran pytest. All tests passed.")
    snap.contents["head", "tests/test_server.py"] = "def test_old(): pass\n"
    mock_transport(monkeypatch, snap, [
        answer(f0={"scope": "core", "reason": "参见 fake.py 第 999 行"}),
        call("find_tests", side="head"), call(path="tests/test_server.py", side="head", start_line=1, end_line=1),
        answer(read_id="r1"),
    ])
    plan = await pipeline.build_plan(".", FLASH)
    ev, = plan["evidence"]
    assert ev["trace"][0]["hits"] == 1 and ev["trace"][0]["files_scanned"] == 2
    assert ev["verdict"] == "unverified" and not ev["citations"]
    comment = plan["draft"][0]["text"]
    assert "test" in comment and "result" in comment and "src/server.py" in comment
    assert "fake.py" not in str(plan)


async def test_added_test_is_detectable_but_comments_are_not(monkeypatch):
    path = "tests/test_foo.py"
    for text, expected in [("def test_size(): pass", "supported"), ("# def test_new", "unverified")]:
        snap = sample(path, text, "Added tests")
        mock_transport(monkeypatch, snap, [
            answer(f0={"scope": "supporting", "reason": "配套用例。"}),
            call("find_tests", side="head"), call(path=path, side="head", start_line=2, end_line=2),
            answer(read_id="r1"),
        ])
        plan = await pipeline.build_plan(".", FLASH)
        assert plan["evidence"][0]["verdict"] == expected
        if expected == "supported":
            assert not plan["draft"] and "未核实执行" in plan["review_summary"]


async def test_unchecked_test_claim_alone_needs_no_agent_or_automatic_comment(monkeypatch):
    # A new start() call now triggers independent behavior verification. Isolate the unchecked claim.
    snap = sample("src/start.py", "# startup", "## Test plan\n- [ ] Ran pytest", before="# start")
    sent = mock_transport(monkeypatch, snap, [answer(f0={"scope": "core", "reason": "更新注释。"})])
    plan = await pipeline.build_plan(".", FLASH)
    assert len(sent) == 1 and not plan["evidence"] and not plan["draft"]


async def test_budget_includes_function_schema_before_http(monkeypatch):
    sent = mock_transport(monkeypatch, sample(), [])
    meter = Meter({**deepseek.AGENT_LIMITS, "input_tokens": 700})
    with pytest.raises(Stop, match="budget"):
        await deepseek.chat(FLASH, [], meter, tools=[{"description": "x" * 900}])
    assert not sent


async def test_http_error_content_is_not_exposed(monkeypatch):
    error = httpx.Response(401, request=httpx.Request("POST", deepseek.BASE_URL), text="do-not-disclose")
    monkeypatch.setattr(httpx.AsyncClient, "post", AsyncMock(return_value=error))
    monkeypatch.setattr(pipeline, "load_snapshot", lambda _: sample())
    plan = await pipeline.build_plan(".", FLASH)
    assert "do-not-disclose" not in str(plan)
    assert plan["evidence"][0]["stop_reason"] == "unauthorized"
    assert plan["usage"]["metering"] == "estimated"


async def test_behavior_stage_is_local_and_resets_after_truncation(monkeypatch):
    calls = []

    async def post(self, url, **kwargs):
        assert deepseek.request_stage.get() == "investigate"
        assert "stage" not in kwargs["json"] and "tools" not in kwargs["json"]
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "usage": {"prompt_tokens": 11, "completion_tokens": 10},
            "choices": [{"message": {"content": "incomplete"}, "finish_reason": "length"}],
        })

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    token = deepseek.call_observer.set(lambda stage, row: calls.append((stage, row)))
    try:
        with pytest.raises(Stop, match="budget"):
            await deepseek.chat(FLASH, [], Meter(deepseek.AGENT_LIMITS), stage="investigate")
        assert deepseek.request_stage.get() is None
        assert calls[1][0] == "investigate" and calls[1][1]["output_tokens"] == 10
    finally:
        deepseek.call_observer.reset(token)
