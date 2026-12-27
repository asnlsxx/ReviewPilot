"""Single-worker, loopback-only API. No remote writes, raw local paths, or caller-provided credentials."""

import asyncio
import json
import mimetypes
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from pr_agent.reviewpilot.comments import build_comments
from pr_agent.reviewpilot.coverage import plan_coverage
from pr_agent.reviewpilot.deepseek import DEFAULT_MODEL, call_observer
from pr_agent.reviewpilot.github_fetch import GitHubFetchError, fetch_public_pr, parse_pr_url
from pr_agent.reviewpilot.pipeline import ROOT, build_plan, with_iteration
from pr_agent.reviewpilot.preview import claim_excerpt, diff_preview, source_preview
from pr_agent.reviewpilot.routing import manual_review
from pr_agent.reviewpilot.runtime import degraded_run
from pr_agent.reviewpilot.snapshot import _json, load_snapshot
from pr_agent.reviewpilot.store import ReviewStore, _check_input
from pr_agent.reviewpilot.workbench import JobStore

PREFIX = "/api/v1"
MAX_ACTIVE = 6


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Start(Input):
    pr_url: str = Field(min_length=1, max_length=2048)
    routing: Literal["auto", "single"] = "auto"
    rules_only: bool = False


class Decision(Input):
    path: str = Field(max_length=1024)
    status: Literal["pending", "reviewed", "accepted", "needs_evidence"]


class SecondOpinion(Input):
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    path: str = Field(min_length=1, max_length=512)
    confirm_pro: bool


class Rework(Input):
    id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,80}$")
    path: str = Field(max_length=512)
    kind: Literal["add_test", "change_text", "remove_change"]
    test_path: str | None = Field(default=None, max_length=512)
    contains: str | None = Field(default=None, max_length=256)


class Decisions(Input):
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    expected_revision: int = Field(ge=1)
    states: list[Decision] = Field(default_factory=list, max_length=3000)
    requests: list[Rework] = Field(default_factory=list, max_length=100)


class Workspace(Input):
    expected_revision: int = Field(ge=0)
    scope_overrides: dict[str, Literal["core", "supporting", "possibly_unrelated", "unknown"]] = Field(
        default_factory=dict, max_length=3000
    )
    selected_drafts: list[str] | None = Field(default=None, max_length=6000)
    draft_text: str | None = Field(default=None, max_length=200_000)
    draft_en: str | None = Field(default=None, max_length=200_000)
    draft_language: Literal["en", "zh"] | None = None


def check_samples(plan, decisions):
    """Representatives must be reviewed in an earlier save, not in the batch itself."""
    accepting = {s.path for s in decisions if s.status == "accepted"}
    if not accepting:
        return
    statuses = {s["path"]: s["status"] for s in plan["iteration"]["states"]}
    eligible = {f["path"] for f in plan["files"] if f["method"] == "sample"
                and statuses[f["path"]] in {"pending", "stale"}}
    for group in plan["groups"]:
        if group["samples"] and all(statuses[p] == "reviewed" for p in group["samples"]):
            accepting.difference_update(eligible.intersection(group["paths"]).difference(group["exceptions"]))
    if accepting:
        raise ValueError("not_eligible")


def create_app(root: Path | None = None, *, seed=True):
    root = Path(root or os.environ.get("REVIEWPILOT_HOME") or ROOT.parent / ".reviewpilot" / "workbench")
    db = root / "history.sqlite3"
    jobs = JobStore(root)
    tasks = set()
    worker = asyncio.Lock()
    writing = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(_app):
        jobs.start()
        if db.is_file():
            await asyncio.to_thread(jobs.sync_decisions, ReviewStore(db))
        if seed:
            from pr_agent.reviewpilot.presets import load_presets
            jobs.add_presets(await asyncio.to_thread(load_presets, root))
        try:
            yield
        finally:
            pending = list(tasks)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    app = FastAPI(title="ReviewPilot", version="4.0", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
            return JSONResponse({"detail": "local_only"}, status_code=403)
        host = request.headers.get("host", "")
        if request.headers.get("origin") not in (None, "http://" + host, "https://" + host):
            return JSONResponse({"detail": "origin_denied"}, status_code=403)
        if request.method == "POST" and request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"detail": "json_required"}, status_code=415)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def malformed(_request, _exc):
        return JSONResponse({"detail": "invalid_request"}, status_code=422)

    def data(job_id):
        try:
            return jobs.read(job_id)
        except KeyError:
            raise HTTPException(404, "unknown_job") from None
        except ValueError:
            raise HTTPException(409, "no_result") from None

    # The queue is single-worker by design. Restart preserves IDs and data, never re-bills a request.
    async def run(job_id, spec):
        try:
            async with worker:
                jobs.progress(job_id, "fetch")
                capture = await fetch_public_pr(spec.pr_url, root / "snapshots")
                title = _json(capture.directory, "pr.json")["title"]
                observer = call_observer.set(lambda stage, usage: jobs.record_call(job_id, stage, usage))
                try:
                    plan = await build_plan(
                        str(capture.directory), model=None if spec.rules_only else DEFAULT_MODEL,
                        route=spec.routing, db=db, progress=lambda stage: jobs.progress(job_id, stage)
                    )
                finally:
                    call_observer.reset(observer)
                jobs.finish(job_id, capture.directory, title, plan, degraded_run(plan, not spec.rules_only))
        except asyncio.CancelledError:
            jobs.fail(job_id, "interrupted")
            raise
        except GitHubFetchError as exc:
            jobs.fail(job_id, exc.code, exc.retry_after)
        except Exception:
            # Never serialize arbitrary exceptions, provider payloads or request headers.
            jobs.fail(job_id, "analysis_failed")

    @app.post(PREFIX + "/jobs", status_code=202)
    async def start(spec: Start):
        try:
            repo, pr = parse_pr_url(spec.pr_url)
        except GitHubFetchError as exc:
            raise HTTPException(422, exc.code) from None
        async with writing:
            if jobs.busy(repo, pr):
                raise HTTPException(409, "already_running")
            if len(tasks) >= MAX_ACTIVE:
                raise HTTPException(429, "queue_full")
            job_id = jobs.enqueue(repo, pr)
            task = asyncio.create_task(run(job_id, spec))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            return jobs.list(job_id)[0]

    @app.get(PREFIX + "/jobs")
    def history():
        return dict(jobs=jobs.list())

    @app.get(PREFIX + "/jobs/{job_id}")
    def status(job_id: str):
        records = jobs.list(job_id)
        if not records:
            raise HTTPException(404, "unknown_job")
        return records[0]

    @app.get(PREFIX + "/jobs/{job_id}/plan")
    def plan(job_id: str):
        current, directory, _, workspace, _ = data(job_id)
        # Do not rewrite archived output or users' saved drafts. Project both
        # languages from the pinned input, including for plans created before M4.6.
        try:
            snapshot = load_snapshot(directory)
            comments = build_comments(snapshot, current)  # also checks identity and file inventory
        except (ValueError, KeyError, TypeError, OSError):
            return dict(current, workspace=workspace, claim_excerpt=None, snapshot_verified=False,
                        coverage=plan_coverage(current, verified=False),
                        comments=dict(language="en", items=[], facts={}))
        return dict(current, workspace=workspace, claim_excerpt=claim_excerpt(directory, current, snapshot),
                    manual_reviews=jobs.opinions(job_id, current["run_id"]),
                    snapshot_verified=True, coverage=plan_coverage(current), comments=comments)

    @app.post(PREFIX + "/jobs/{job_id}/second-opinion")
    async def second_opinion(job_id: str, body: SecondOpinion):
        if not body.confirm_pro:
            raise HTTPException(422, "confirmation_required")
        if worker.locked():
            raise HTTPException(409, "review_busy")
        async with worker:
            current, directory, *_ = data(job_id)
            if current["snapshot"]["head_sha"] != body.head_sha:
                raise HTTPException(409, "stale_revision")
            try:
                snapshot = await asyncio.to_thread(load_snapshot, directory)
                _check_input(snapshot, current)
                previous = jobs.opinions(job_id, current["run_id"])
                for row in reversed(previous):
                    if row["path"] == body.path and row["dispute"]["status"] in {"check", "informational"}:
                        return row
                result = await manual_review(snapshot, current, body.path)
                return jobs.add_opinion(job_id, current["run_id"], body.path, result)
            except (ValueError, OSError, KeyError, TypeError):
                raise HTTPException(422, "opinion_unavailable") from None

    @app.post(PREFIX + "/jobs/{job_id}/decisions")
    async def decisions(job_id: str, body: Decisions):
        async with writing:
            current, directory, store_path, _, read_only = data(job_id)
            snap = current["snapshot"]
            if (read_only or (store_path.name == db.name and jobs.busy(snap["repo"], snap["pr"]))
                    or snap["head_sha"] != body.head_sha or current["iteration"]["revision"] != body.expected_revision):
                raise HTTPException(409, "stale_revision")
            try:
                check_samples(current, body.states)
                snapshot = await asyncio.to_thread(load_snapshot, directory)
                iteration = await asyncio.to_thread(
                    ReviewStore(store_path).record, snapshot, current, body.model_dump(exclude_none=True)
                )
                updated = with_iteration(current, iteration)
                jobs.update_plan(job_id, updated)
            except (ValueError, KeyError):
                raise HTTPException(409, "stale_or_invalid_decision") from None
            return dict(iteration=iteration, review_gate=updated["review_gate"])

    @app.post(PREFIX + "/jobs/{job_id}/workspace")
    async def workspace(job_id: str, body: Workspace):
        async with writing:
            current, _, _, _, read_only = data(job_id)
            if read_only:
                raise HTTPException(409, "stale_revision")
            if not set(body.scope_overrides).issubset(f["path"] for f in current["files"]):
                raise HTTPException(422, "unknown_path")
            if any(not 0 < len(item) <= 2048 for item in body.selected_drafts or []):
                raise HTTPException(422, "invalid_selection")
            try:
                return jobs.annotate(job_id, body.model_dump(exclude_unset=True))
            except ValueError:
                raise HTTPException(409, "stale_revision") from None

    @app.get(PREFIX + "/jobs/{job_id}/diff")
    def diff(job_id: str, path: str):
        current, directory, *_ = data(job_id)
        try:
            return diff_preview(directory, current, path)
        except KeyError:
            raise HTTPException(404, "unknown_path") from None
        except ValueError:
            raise HTTPException(409, "invalid_snapshot") from None

    @app.get(PREFIX + "/jobs/{job_id}/source")
    def source(job_id: str, path: str, side: str, start_line: int, end_line: int):
        current, directory, *_ = data(job_id)
        try:
            manual = [row["dispute"] for row in jobs.opinions(job_id, current["run_id"])]
            return source_preview(directory, current, path=path, side=side, start_line=start_line, end_line=end_line,
                                  manual=manual)
        except KeyError:
            raise HTTPException(404, "unknown_citation") from None
        except ValueError:
            raise HTTPException(409, "invalid_citation") from None

    @app.get(PREFIX + "/benchmark")
    def benchmark():
        try:
            return jobs.benchmark(json.loads((ROOT / "design/examples/m35/audit.json").read_bytes()))
        except (OSError, ValueError):
            raise HTTPException(404, "no_benchmark") from None

    dist = ROOT / "web" / "dist"
    if (dist / "index.html").is_file():
        # Windows file associations can register .js as text/plain, which browsers refuse for ES modules.
        mimetypes.add_type("text/javascript", ".js")
        mimetypes.add_type("text/css", ".css")
        mimetypes.add_type("image/svg+xml", ".svg")
        app.mount("/", StaticFiles(directory=dist, html=True), name="web")
    return app


app = create_app()
