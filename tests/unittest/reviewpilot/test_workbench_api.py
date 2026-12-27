"""Exercise both entry points with the same bounded GitHub transport as a real capture."""
import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from pr_agent import cli
from pr_agent.reviewpilot import api, github_fetch
from tests.unittest.reviewpilot.test_github_fetch import HEAD, URL, Server

JOBS = "/api/v1/jobs"


def test_workbench_serves_modules_despite_windows_file_associations(tmp_path, monkeypatch):
    import mimetypes

    dist = tmp_path / "web" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text('<script type="module" src="/main.js"></script>', encoding="utf8")
    (dist / "main.js").write_text("export default true", encoding="utf8")
    monkeypatch.setattr(api, "ROOT", tmp_path)
    monkeypatch.setitem(mimetypes.types_map, ".js", "text/plain")
    with TestClient(api.create_app(tmp_path, seed=False), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 1000)) as web:
        assert web.get("/").status_code == 200
        assert web.get("/main.js").headers["content-type"].startswith("text/javascript")


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setattr(github_fetch, "ENV_FILE", tmp_path / "no-env")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    backend = Server()
    backend.change("lib.py")
    fetch = github_fetch.fetch_public_pr

    async def local(url, root):
        return await fetch(url, tmp_path / "cache", transport=httpx.MockTransport(backend.serve))

    monkeypatch.setattr(api, "fetch_public_pr", local)
    monkeypatch.setattr(github_fetch, "fetch_public_pr", local)
    return backend


@pytest.fixture
def client(tmp_path, server):
    with TestClient(api.create_app(tmp_path, seed=False), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 1000)) as client:
        yield client


def submit(client):
    reply = client.post(JOBS, json=dict(pr_url=URL, rules_only=True))
    assert reply.status_code == 202
    assert reply.json()["review_gate"] is None
    url = JOBS + "/" + reply.json()["id"]
    for _ in range(200):
        state = client.get(url).json()
        if state["status"] not in ("running", "queued"):
            return url, state
        time.sleep(0.02)
    raise AssertionError("job did not complete")


def test_stages_decisions_and_repeated_head(client):
    url, state = submit(client)
    assert state["status"] == "completed"
    assert state["stages"] == ["queued", "fetch", "validate", "preflight", "compress", "investigate",
                               "verify", "reconcile", "done"]
    first = client.get(url + "/plan").json()
    assert first["snapshot"]["head_sha"] == HEAD
    assert first["readiness"] == "unknown"
    assert first["claim_excerpt"] is None and state["review_gate"] == first["review_gate"]
    body = dict(head_sha=HEAD, expected_revision=1, states=[dict(path="lib.py", status="reviewed")])
    result = client.post(url + "/decisions", json=body)
    assert result.status_code == 200
    assert result.json()["iteration"]["states"][0]["status"] == "reviewed"
    assert client.post(url + "/decisions", json=body).status_code == 409
    url2, state = submit(client)
    second = client.get(url2 + "/plan").json()
    assert second["iteration"]["revision"] == 3
    assert second["iteration"]["run_id"] == second["run_id"] != first["run_id"]
    assert client.post(url + "/decisions", json=dict(body, expected_revision=2)).status_code == 409
    assert client.post(url2 + "/decisions", json=dict(body, expected_revision=3, head_sha="c"*40)).status_code == 409


@pytest.mark.parametrize(("title", "body", "expected"), [
    ("[Docs only] fix examples", "This PR only changes documentation.", "[Docs only] fix examples"),
    ("Small update", "> Docs-only change\n```\nDocumentation-only change\n```\n- **Only updates the README!**",
     "- **Only updates the README!**"),
    ("Small update", "<!--\nDocs-only change\n-->\n> Only updates docs", None),
])
def test_contract_excerpt_uses_verified_author_text(client, server, monkeypatch, tmp_path, title, body, expected):
    server.change("api.py", after=b"def export(): pass\n")
    original = server.serve

    def serve(request):
        response = original(request)
        if request.url.path.endswith("/pulls/12") and "json" in response.headers.get("content-type", ""):
            return httpx.Response(200, json=dict(response.json(), title=title, body=body), headers=server.headers)
        return response

    monkeypatch.setattr(server, "serve", serve)
    url, job = submit(client)
    assert client.get(url + "/plan").json()["claim_excerpt"] == expected
    if expected is not None:
        plan, directory, *_ = api.JobStore(tmp_path).read(job["id"])
        assert "claim_excerpt" not in plan
        next(s for s in plan["signals"] if s["rule"] == "docs_contract")["paths"] = ["missing.py"]
        assert api.claim_excerpt(directory, plan) is None
        # Both GitHub observations agree with one another, but no longer with this saved job's metadata.
        for name in ("pr.json", "pr-verify.json"):
            path = directory / name
            changed = dict(json.loads(path.read_bytes()), body="Only changes documentation.")
            path.write_text(json.dumps(changed), encoding="utf-8")
        response = client.get(url + "/plan").json()
        assert response["claim_excerpt"] is None
        assert not response["snapshot_verified"] and not response["coverage"]["complete"]
        assert not response["comments"]["items"] and not response["comments"]["facts"]


def test_benchmark_matches_only_exact_visible_revisions(client, tmp_path):
    raw = json.loads((api.ROOT / "design/examples/m35/audit.json").read_bytes())
    result = client.get("/api/v1/benchmark").json()
    for name, record in raw["records"].items():
        assert result["records"][name] == dict(record, review_gate=record["gate"], job_id=None)
    assert result["records"]["zod"]["review_gate"] != result["records"]["zod-missing"]["review_gate"]
    _, job = submit(client)
    record = dict(repo=job["repo"].swapcase(), pr=job["pr"], head=HEAD, gate="ready")
    audit = dict(records=dict(match=record, other_repo=dict(record, repo="other/demo"),
                              other_number=dict(record, pr=46), other_head=dict(record, head="d"*40)))
    linked = api.JobStore(tmp_path).benchmark(audit)["records"]
    assert linked["match"]["job_id"] == job["id"]
    assert linked["match"]["review_gate"] == job["review_gate"]
    assert "job_id" not in record
    assert all(linked[name]["job_id"] is None for name in ("other_repo", "other_number", "other_head"))


def test_missing_patch_control_never_borrows_live_gate(tmp_path):
    raw = json.loads((api.ROOT / "design/examples/m35/audit.json").read_bytes())
    plan = json.loads((api.ROOT / "design/examples/m35/zod.json").read_bytes())
    store = api.JobStore(tmp_path)
    store.start()
    job_id = store.enqueue(plan["snapshot"]["repo"], plan["snapshot"]["pr"])
    store.finish(job_id, tmp_path, "Regular capture", plan, False)
    records = store.benchmark(raw)["records"]
    assert records["zod"]["job_id"] == job_id and records["zod"]["review_gate"] == "ready"
    assert records["zod-missing"]["job_id"] is None and records["zod-missing"]["review_gate"] == "unknown"


def test_errors_do_not_expose_secrets_or_internal_paths(client, monkeypatch):
    async def throttled(*args):
        raise github_fetch.GitHubFetchError("rate_limited", 42)
    monkeypatch.setattr(api, "fetch_public_pr", throttled)
    url, state = submit(client)
    assert state["stage"] == "fetch" and state["error"] == dict(code="rate_limited", retry_after=42)
    assert state["review_gate"] is None
    assert client.get(url + "/plan").status_code == 409
    assert client.get(JOBS + "/unknown").status_code == 404
    reply = client.post(JOBS, json=dict(pr_url=URL, github_token="user-secret"))
    assert reply.status_code == 422 and "user-secret" not in reply.text
    assert client.post(JOBS, json=dict(pr_url="file:///repo")).status_code == 422
    assert client.post(JOBS, json=dict(pr_url=URL), headers={"origin": "https://example.org"}).status_code == 403
    assert client.get(JOBS + "/unknown", headers={"host": "other.example"}).status_code == 400


def test_no_remote_clients(tmp_path):
    with TestClient(api.create_app(tmp_path, seed=False), base_url="http://localhost",
                    client=("192.0.2.5", 4120)) as client:
        assert client.post(JOBS, json=dict(pr_url=URL)).status_code == 403


def test_duplicate_running_job_is_bounded(client, monkeypatch):
    async def wait(*args):
        await asyncio.sleep(60)
    monkeypatch.setattr(api, "fetch_public_pr", wait)
    assert client.post(JOBS, json=dict(pr_url=URL)).status_code == 202
    assert client.post(JOBS, json=dict(pr_url=URL+"/files")).status_code == 409


def test_binary_pr_degrades_without_losing_the_inventory(client, server):
    server.change("image.png", binary=True)
    url, state = submit(client)
    assert state["status"] == "degraded"
    plan = client.get(url + "/plan").json()
    assert plan["expected_files"] == 2 and plan["files"][1]["acquisition"] == "binary"


def test_cli_url_without_provider_or_push(server, tmp_path):
    out = tmp_path / "result.json"
    assert cli.run(["--pr_url", URL, "--rules-only", "--json-output", str(out), "review_plan"]) == 0
    assert json.loads(out.read_bytes())["snapshot"]["head_sha"] == HEAD
    with pytest.raises(SystemExit):
        cli.run(["--pr_url", "https://example.org/x/y/pull/1", "review_plan"])


def local_client(root, *, seed=False):
    return TestClient(api.create_app(root, seed=seed), base_url="http://127.0.0.1", client=("127.0.0.1", 1000))


def test_history_and_workspace_survive_restart(tmp_path, server):
    with local_client(tmp_path) as first:
        url, job = submit(first)
        assert job["version"] == 1 and not job["read_only"]
        assert job["title"] and job["head_sha"] == HEAD
        assert [event["stage"] for event in job["events"]] == job["stages"]
        assert first.get(url + "/diff", params=dict(path="../secret")).status_code == 404
        patch = first.get(url + "/diff", params=dict(path="lib.py")).json()
        assert patch["acquisition"] == "complete" and patch["diff"].startswith("diff --git")
        assert not patch["truncated"]
        source = dict(path="lib.py", side="head", start_line=1, end_line=1)
        assert first.get(url + "/source", params=source).status_code == 404
        initial = first.get(url + "/plan").json()["workspace"]
        assert initial == dict(revision=0, scope_overrides={}, selected_drafts=None, draft_text=None)
        save = dict(expected_revision=0, selected_drafts=["one", "two"], draft_text="**Please test**",
                    scope_overrides={"lib.py": "possibly_unrelated"})
        assert first.post(url + "/workspace", json=dict(save, scope_overrides={"missing": "core"})).status_code == 422
        result = first.post(url + "/workspace", json=save)
        assert result.status_code == 200 and result.json()["revision"] == 1
        assert first.post(url + "/workspace", json=save).status_code == 409
        manual = dict(head_sha=HEAD, expected_revision=1, states=[dict(path="lib.py", status="needs_evidence")])
        assert first.post(url + "/decisions", json=manual).status_code == 200
    with local_client(tmp_path) as second:
        assert second.get(JOBS).json()["jobs"] == [job]
        record = second.get(url + "/plan").json()
        assert record["workspace"] == result.json()
        assert record["iteration"]["states"][0]["status"] == "needs_evidence"
        clear = dict(expected_revision=1, selected_drafts=[], draft_text="", scope_overrides={})
        assert second.post(url + "/workspace", json=clear).json() == dict(
            revision=2, selected_drafts=[], draft_text="", scope_overrides={}
        )
        other, new_job = submit(second)
        assert new_job["version"] == 2 and not new_job["read_only"]
        assert second.get(url).json()["read_only"] and other != url
        assert second.post(url + "/workspace", json=dict(expected_revision=2, draft_text="old")).status_code == 409


def test_workspace_keeps_both_languages_after_restart(tmp_path, server):
    with local_client(tmp_path) as first:
        url, _ = submit(first)
        save = dict(expected_revision=0, draft_text="请跑一下测试。", draft_en="Please run the tests.")
        assert first.post(url + "/workspace", json=dict(save, draft_language="other")).status_code == 422
        assert first.post(url + "/workspace", json=dict(save, draft_language="zh")).status_code == 200
        update = dict(expected_revision=1, draft_language="en", draft_en="Could you share the test output?")
        assert first.post(url + "/workspace", json=update).status_code == 200
    with local_client(tmp_path) as second:
        current = second.get(url + "/plan").json()["workspace"]
        assert current["draft_language"] == "en" and current["draft_en"] == update["draft_en"]
        assert current["draft_text"] == save["draft_text"] and current["revision"] == 2


def test_restart_restores_decision_committed_before_queue_update(tmp_path, server):
    with local_client(tmp_path) as first:
        url, job = submit(first)
        plan, directory, db, *_ = api.JobStore(tmp_path).read(job["id"])
        # Simulate a process exit between appending to ReviewStore and refreshing the task cache.
        api.ReviewStore(db).record(
            api.load_snapshot(directory), plan,
            dict(head_sha=HEAD, expected_revision=1, states=[dict(path="lib.py", status="reviewed")])
        )
        assert first.get(url + "/plan").json()["iteration"]["revision"] == 1
    with local_client(tmp_path) as second:
        iteration = second.get(url + "/plan").json()["iteration"]
        assert iteration["revision"] == 2 and iteration["states"][0]["status"] == "reviewed"


def test_restart_does_not_resubmit_interrupted_jobs(tmp_path):
    store = api.JobStore(tmp_path)
    store.start()
    running = store.enqueue("repo/demo", 123)
    store.progress(running, "arbitrate")
    queued = store.enqueue("repo/demo", 124)
    failure = store.enqueue("repo/demo", 125)
    store.fail(failure, "rate_limited", 1234)
    with local_client(tmp_path) as client:
        for job_id in (running, queued):
            data = client.get(f"{JOBS}/{job_id}").json()
            assert data["status"] == "failed" and data["error"]["code"] == "interrupted"
        data = client.get(f"{JOBS}/{running}").json()
        assert data["events"][1]["expected_seconds"] == 45
        assert "Flash" in data["events"][1]["detail"] and data["stage"] == "arbitrate"
        data = client.get(f"{JOBS}/{failure}").json()
        assert data["error"] == {"code": "rate_limited", "retry_after": 1234}


def test_live_call_observer_only_persists_safe_usage(monkeypatch, tmp_path):
    from pr_agent.reviewpilot import deepseek

    store = api.JobStore(tmp_path)
    store.start()
    job_id = store.enqueue("org/demo", 1)
    monkeypatch.setattr(deepseek, "_key", lambda: "private-test-value")

    async def respond(*args, **kwargs):
        body = dict(usage=dict(prompt_tokens=24, completion_tokens=12), choices=[
            dict(finish_reason="stop", message=dict(role="assistant", content="NOT FOR THE JOB LOG"))
        ])
        return httpx.Response(200, request=httpx.Request("POST", "https://example.org"), json=body)

    monkeypatch.setattr(httpx.AsyncClient, "post", respond)

    async def simulate():
        observer = api.call_observer.set(lambda stage, usage: store.record_call(job_id, stage, usage))
        try:
            for options in ({}, dict(tools=[{}]), dict(reasoning=True)):
                model = "deepseek-v4-pro" if options.get("reasoning") else deepseek.DEFAULT_MODEL
                await deepseek.chat(model, [], deepseek.Meter(deepseek.PLAN_LIMITS), **options)
        finally:
            api.call_observer.reset(observer)

    asyncio.run(simulate())
    data = store.list()[0]
    assert data["stages"] == ["queued", "plan", "investigate", "arbitrate"]
    assert [c["stage"] for c in data["calls"]] == data["stages"][1:]
    for call in data["calls"]:
        assert call["elapsed_ms"] >= 0 and call["metering"] == "reported"
        assert call["input_tokens"] == 24 and call["output_tokens"] == 12
    assert "NOT FOR THE JOB LOG" not in str(data) and "private-test-value" not in str(data)


def test_real_presets_and_verified_sources_across_restart():
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from pr_agent.reviewpilot.presets import EXAMPLES, LIBRARY

    manifest = json.loads((EXAMPLES / "m4/presets.json").read_bytes())
    if not all((LIBRARY / e["folder"]).is_dir() for entries in manifest.values() for e in entries):
        pytest.skip("M3.5 public captures not installed")
    goose = JOBS + "/demo-goose"
    with TemporaryDirectory() as directory:
        root = Path(directory)
        with local_client(root, seed=True) as client:
            rows = client.get(JOBS).json()["jobs"]
            assert len(rows) == 9
            assert {r["preset"] for r in rows} == set(manifest)
            records = client.get("/api/v1/benchmark").json()["records"]
            for key in ("django", "click", "poetry"):
                assert records[key + "-full"]["job_id"] == records[key + "-v2"]["job_id"] == "demo-" + key + "-v2"
                assert records[key + "-v1"]["job_id"] == "demo-" + key + "-v1"
            assert records["poetry-v2"]["review_gate"] == "needs_context"
            assert records["poetry-v2"]["readiness"] == "ready"
            total = 0
            for row in rows:
                url = JOBS + "/" + row["id"]
                plan = client.get(url + "/plan").json()
                assert plan["snapshot"]["head_sha"] == row["head_sha"]
                assert row["review_gate"] == plan["review_gate"]
                assert plan["snapshot_verified"] and plan["comments"]["language"] == "en"
                assert len(plan["comments"]["facts"]) == plan["expected_files"]
                assert plan["coverage"]["total"] == plan["expected_files"]
                if row["preset"] == "autogpt":
                    assert plan["claim_excerpt"] == "- **Docs-only change** - No code modifications or breaking changes"
                assert row["read_only"] == row["id"].endswith("-v1")
                if row["read_only"]:
                    assert client.post(url + "/workspace", json=dict(expected_revision=0)).status_code == 409
                if row["version"] == 2:
                    assert row["comparison"]["full_tokens"] == row["full_tokens"]
                    state = plan["iteration"]["states"][0]
                    status = "reviewed" if state["status"] != "reviewed" else "needs_evidence"
                    if row["preset"] == "django":
                        status = "needs_evidence"
                    manual = dict(head_sha=row["head_sha"], expected_revision=plan["iteration"]["revision"],
                                  states=[dict(path=state["path"], status=status)])
                    saved = client.post(url + "/decisions", json=manual)
                    assert saved.status_code == 200 and saved.json()["iteration"]["states"][0]["status"] == status
                    assert saved.json()["iteration"]["changes"]["added"] == plan["iteration"]["changes"]["added"]
                    if row["preset"] == "django":
                        job = client.get(url).json()
                        assert job["review_gate"] == "needs_context" and job["readiness"] == "ready"
                        assert job in client.get(JOBS).json()["jobs"]
                if row["preset"] == "hermes":
                    lock = next(f for f in plan["files"] if f["role"] == "lockfile")
                    diff = client.get(url + "/diff", params=dict(path=lock["path"])).json()
                    assert not diff["truncated"] and len(diff["diff"].splitlines()) >= 8866
                for record in [*plan["evidence"], plan["routing"]["dispute"], *plan["iteration"]["requests"]]:
                    for cite in record.get("citations", []):
                        args = {k: cite[k] for k in ("path", "side", "start_line", "end_line")}
                        response = client.get(url + "/source", params=args)
                        assert response.status_code == 200
                        context = response.json()
                        assert context["commit_sha"] == cite["commit_sha"] and cite["commit_sha"] in context["url"]
                        start = args["start_line"] - context["start_line"]
                        end = args["end_line"] - context["start_line"] + 1
                        assert "\n".join(context["lines"][start:end]) == cite["excerpt"]
                        total += 1
            assert total >= 10
            plan = client.get(goose + "/plan").json()
            group = max(plan["groups"], key=lambda g: len(g["paths"]))
            sample = group["samples"][0]
            peers = [p for p in group["paths"] if p not in group["samples"] + group["exceptions"]]
            head = plan["snapshot"]["head_sha"]

            def post(revision, states):
                body = dict(head_sha=head, expected_revision=revision, states=states)
                return client.post(goose + "/decisions", json=body)

            inspect = [dict(path=sample, status="reviewed")]
            batch = [dict(path=p, status="accepted") for p in peers]
            assert post(1, batch).status_code == 409
            assert post(1, inspect + batch).status_code == 409
            assert post(1, inspect).status_code == 200
            assert post(2, batch + [dict(path=group["exceptions"][0], status="accepted")]).status_code == 409
            final = post(2, batch)
            assert final.status_code == 200
            states = final.json()["iteration"]["states"]
            assert {s["path"] for s in states if s["status"] == "accepted"} == set(peers)
        with local_client(root, seed=True) as client:
            assert client.get(goose + "/plan").json()["iteration"]["states"] == states
            current = client.get(JOBS + "/demo-django-v2").json()
            assert current["review_gate"] == "needs_context" and current["readiness"] == "ready"
            records = client.get("/api/v1/benchmark").json()["records"]
            assert records["django-v2"]["review_gate"] == "needs_context"
            assert records["django-v2"]["gate"] == "ready"
        (root / "snapshots/demo-goose/review.diff").write_bytes(b"corrupt")
        with local_client(root, seed=True) as client:
            assert len(client.get(JOBS).json()["jobs"]) == 8
            assert client.get("/api/v1/benchmark").json()["records"]["goose"]["job_id"] is None
            assert client.get(goose).status_code == 404
            assert client.get(goose + "/plan").status_code == 404


def test_manual_opinion_bills_once_and_never_replaces_plan(tmp_path, client, monkeypatch):
    from pr_agent.reviewpilot import deepseek
    from tests.unittest.reviewpilot.test_dispute import judgment

    calls = []

    async def send(model, messages, meter, *, output, reasoning):
        packet = json.loads(messages[-1]["content"])
        assert packet["target"] == "lib.py" and packet["required_read_ids"]
        assert model == "deepseek-v4-pro" and output == 12288 and reasoning
        calls.append(model)
        meter.reserve(model_calls=1, input_tokens=20, output_tokens=80)
        meter.finish(reserved=(20, 80), actual=(10, 50))
        return {"content": json.dumps(judgment(["required"]))}

    monkeypatch.setattr(deepseek, "chat", send)
    url, _ = submit(client)
    original = client.get(url + "/plan").json()
    endpoint = url + "/second-opinion"
    body = dict(head_sha=HEAD, path="lib.py", confirm_pro=True)
    assert client.post(endpoint, json=dict(body, confirm_pro=False)).status_code == 422
    assert client.post(endpoint, json=dict(body, head_sha="f"*40)).status_code == 409
    assert client.post(endpoint, json=dict(body, path="../hidden")).status_code == 422
    assert not calls
    result = client.post(endpoint, json=body).json()
    assert result["dispute"]["status"] == "check" and result["ledger"][0]["usage"]["input_tokens"] == 10
    cite = result["dispute"]["citations"][0]
    params = {k: cite[k] for k in ("path", "side", "start_line", "end_line")}
    assert client.get(url + "/source", params=params).status_code == 200
    assert client.post(endpoint, json=body).json() == result and len(calls) == 1
    after = client.get(url + "/plan").json()
    assert after == dict(original, manual_reviews=[result])
    store = api.JobStore(tmp_path)
    assert store.opinions(url.split("/")[-1], original["run_id"]) == [result]
