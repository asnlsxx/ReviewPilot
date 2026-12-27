"""Durable workbench queue, event history and local annotations. No provider credentials."""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pr_agent.reviewpilot.pipeline import with_iteration
from pr_agent.reviewpilot.runtime import degraded_run

SCHEMA = """
CREATE TABLE IF NOT EXISTS review_jobs (
    job_id TEXT PRIMARY KEY, repo TEXT NOT NULL COLLATE NOCASE, pr INTEGER NOT NULL,
    status TEXT NOT NULL, stage TEXT NOT NULL, created_at TEXT NOT NULL, error_json TEXT,
    title TEXT NOT NULL DEFAULT '', head_sha TEXT, directory TEXT, plan_json TEXT, readiness TEXT,
    version INTEGER NOT NULL, preset TEXT, read_only INTEGER NOT NULL DEFAULT 0, comparison_json TEXT,
    workspace_json TEXT NOT NULL, calls_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS job_history ON review_jobs (repo, pr, preset, version);
CREATE TABLE IF NOT EXISTS review_events (
    id INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES review_jobs(job_id),
    stage TEXT NOT NULL, at TEXT NOT NULL, detail TEXT NOT NULL, expected_seconds INTEGER
);
CREATE INDEX IF NOT EXISTS events_for_job ON review_events (job_id, id);
CREATE TABLE IF NOT EXISTS manual_opinions (
    id INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES review_jobs(job_id), run_id TEXT NOT NULL,
    focus_path TEXT NOT NULL, created_at TEXT NOT NULL, result_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS opinion_history ON manual_opinions (job_id, run_id, focus_path, id);
"""

STAGES = {
    "queued": "任务已入队，等待本地工作进程。",
    "fetch": "从 GitHub 获取公开 PR、分页文件清单与固定版本原文。",
    "validate": "核对版本、文件数量和补丁完整性。",
    "preflight": "检查声明、敏感配置、测试与目录分布。",
    "compress": "归纳机械修改，选出代表样本和偏离文件。",
    "plan": "Flash 正在分块规划文件范围与阅读顺序。",
    "investigate": "筛选高价值疑点，按需调用受限只读工具。",
    "arbitrate": "Flash 正在复核争议证据，预计约 45 秒。超时后保留未核实状态。",
    "verify": "汇总并校验原文引文、提交版本及证据绑定。",
    "reconcile": "核对上一轮返工条件并保存审阅状态。",
    "done": "审阅计划已保存。",
}


def _now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _blank():
    return _encode(dict(revision=0, scope_overrides={}, selected_drafts=None, draft_text=None))


def _event(conn, job_id, stage, detail=None):
    conn.execute("INSERT INTO review_events(job_id, stage, at, detail, expected_seconds) VALUES (?, ?, ?, ?, ?)",
                 (job_id, stage, _now(), detail or STAGES[stage], 45 if stage == "arbitrate" else None))


def _job(row, events):
    comparison = json.loads(row["comparison_json"] or "null")
    return dict(id=row["job_id"], repo=row["repo"], pr=row["pr"], title=row["title"], head_sha=row["head_sha"],
                status=row["status"], stage=row["stage"], stages=[event["stage"] for event in events],
                events=events, calls=json.loads(row["calls_json"]), error=json.loads(row["error_json"] or "null"),
                preset=row["preset"], version=row["version"], read_only=bool(row["read_only"]),
                created_at=row["created_at"], readiness=row["readiness"], review_gate=row["review_gate"],
                comparison=comparison, full_tokens=(comparison or {}).get("full_tokens"))


class JobStore:
    """Only the local single-worker API owns this database. Never attempt automatic paid retries."""

    def __init__(self, root):
        self.root = Path(root).absolute()
        self.path = self.root / "workbench.sqlite3"
        self._verified_presets = set()

    @contextmanager
    def _db(self, *, write=False):
        if (self.path.is_symlink() or (self.path.exists() and (
                not self.path.is_file() or self.path.stat().st_nlink != 1))):
            raise ValueError("Unsafe workbench database")
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def initialize(self):
        """Open or create the local schema without interrupting a live server's queue."""
        if any(p.is_symlink() or p.is_junction() for p in (self.root, *self.root.parents)):
            raise ValueError("Unsafe workbench directory")
        self.root.mkdir(parents=True, exist_ok=True)
        with self._db(write=True) as db:
            db.executescript(SCHEMA)

    def start(self):
        self._verified_presets.clear()
        self.initialize()
        with self._db(write=True) as db:
            for row in db.execute("SELECT job_id, stage FROM review_jobs WHERE status IN ('queued','running')"):
                _event(db, row["job_id"], row["stage"], "服务已重启，上次任务已中断。请手动重新发起分析。")
            db.execute("UPDATE review_jobs SET status='failed', error_json=? WHERE status IN ('queued','running')",
                       (_encode(dict(code="interrupted", retry_after=None)),))

    def sync_decisions(self, store):
        """A crash after ReviewStore.record and before update_plan must not lose a saved review."""
        with self._db(write=True) as db:
            live = db.execute("SELECT job_id,repo,pr,plan_json FROM review_jobs "
                              "WHERE plan_json IS NOT NULL AND preset IS NULL AND read_only=0")
            for row in live:
                plan = json.loads(row["plan_json"])
                latest = store.latest(row["repo"], row["pr"])
                if not latest or latest["run_id"] != plan["run_id"]:
                    # A newer run has committed to the review database. Never edit an obsolete head.
                    db.execute("UPDATE review_jobs SET read_only=1 WHERE job_id=?", (row["job_id"],))
                elif latest["revision"] > plan["iteration"]["revision"]:
                    db.execute("UPDATE review_jobs SET plan_json=? WHERE job_id=?",
                               (_encode(with_iteration(plan, latest)), row["job_id"]))

    def add_presets(self, presets):
        with self._db(write=True) as db:
            for item in presets:
                plan = item.plan
                snap = plan["snapshot"]
                # The immutable recording and its source capture are reverified on every startup.
                # Manual work is held separately in demo.sqlite3 and the workspace overlay.
                state = "degraded" if degraded_run(plan, True) else "completed"
                db.execute(
                    "INSERT INTO review_jobs(job_id, repo, pr, status, stage, created_at, title, head_sha, directory, "
                    "plan_json, readiness, version, preset, read_only, comparison_json, workspace_json) "
                    "VALUES (?, ?, ?, ?, 'done', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(job_id) DO UPDATE SET plan_json=excluded.plan_json, directory=excluded.directory, "
                    "status=excluded.status, comparison_json=excluded.comparison_json, read_only=excluded.read_only",
                    (item.id, snap["repo"], snap["pr"], state, _now(), item.title, snap["head_sha"],
                     self._relative(item.directory), _encode(plan), plan["readiness"], item.version,
                     item.preset, int(item.readonly), _encode(item.comparison), _blank()),
                )
                if not db.execute("SELECT 1 FROM review_events WHERE job_id=?", (item.id,)).fetchone():
                    _event(db, item.id, "done", "已从历史记录加载，未发起新请求。")
        # Never expose a stale recording if the source vanished or failed verification on this boot.
        # Keep the user's workspace on disk for when an intact capture is available again.
        self._verified_presets = {item.id for item in presets}

    def _available(self, row):
        return row and (row["preset"] is None or row["job_id"] in self._verified_presets)

    def _relative(self, directory):
        return str(Path(directory).resolve().relative_to(self.root.resolve()))

    def enqueue(self, repo, pr):
        job_id = uuid.uuid4().hex
        with self._db(write=True) as db:
            version = db.execute(
                "SELECT COALESCE(MAX(version),0) + 1 FROM review_jobs WHERE repo=? AND pr=? "
                "AND preset IS NULL AND plan_json IS NOT NULL", (repo, pr)
            ).fetchone()[0]
            db.execute(
                "INSERT INTO review_jobs(job_id, repo, pr, status, stage, created_at, version, workspace_json) "
                "VALUES (?, ?, ?, 'queued', 'queued', ?, ?, ?)", (job_id, repo, pr, _now(), version, _blank())
            )
            _event(db, job_id, "queued")
        return job_id

    def progress(self, job_id, stage):
        with self._db(write=True) as db:
            updated = db.execute(
                "UPDATE review_jobs SET status='running', stage=? WHERE job_id=? AND stage<>? "
                "AND status IN ('queued','running')", (stage, job_id, stage)
            )
            if updated.rowcount:
                _event(db, job_id, stage)

    def record_call(self, job_id, stage, usage):
        if usage is None:
            self.progress(job_id, stage)
            return
        with self._db(write=True) as db:
            calls = json.loads(db.execute("SELECT calls_json FROM review_jobs WHERE job_id=?", (job_id,)).fetchone()[0])
            calls.append(usage)
            db.execute("UPDATE review_jobs SET calls_json=? WHERE job_id=?", (_encode(calls), job_id))

    def finish(self, job_id, directory, title, plan, degraded):
        snap = plan["snapshot"]
        with self._db(write=True) as db:
            row = db.execute("SELECT repo, pr FROM review_jobs WHERE job_id=?", (job_id,)).fetchone()
            if (row["repo"].lower(), row["pr"]) != (snap["repo"].lower(), snap["pr"]):
                raise ValueError("Unexpected PR snapshot")
            db.execute("UPDATE review_jobs SET read_only=1 WHERE repo=? AND pr=? AND preset IS NULL AND job_id<>? "
                       "AND plan_json IS NOT NULL", (row["repo"], row["pr"], job_id))
            db.execute(
                "UPDATE review_jobs SET status=?, stage='done', title=?, head_sha=?, directory=?, "
                "plan_json=?, readiness=?, repo=? WHERE job_id=?",
                ("degraded" if degraded else "completed", title, snap["head_sha"], self._relative(directory),
                 _encode(plan), plan["readiness"], snap["repo"], job_id)
            )
            _event(db, job_id, "done", "部分信息未核实，已保留可用结果。" if degraded else None)

    def add_import(self, conn, job_id, directory, title, plan, comparison):
        """Insert a verified CI run in the caller's transaction with workbench.sqlite3 attached."""
        snap = plan["snapshot"]
        key = (snap["repo"], snap["pr"])
        where = "repo=? AND pr=? AND preset IS NULL AND plan_json IS NOT NULL"
        version = conn.execute("SELECT COALESCE(MAX(version),0)+1 FROM workbench.review_jobs WHERE " + where,
                               key).fetchone()[0]
        conn.execute("UPDATE workbench.review_jobs SET read_only=1 WHERE " + where, key)
        status = "degraded" if degraded_run(plan, "model_id" in plan) else "completed"
        conn.execute(
            "INSERT INTO workbench.review_jobs(job_id, repo, pr, status, stage, created_at, title, head_sha, "
            "directory, plan_json, readiness, version, comparison_json, workspace_json) "
            "VALUES (?, ?, ?, ?, 'done', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (job_id, *key, status, _now(), title, snap["head_sha"], self._relative(directory), _encode(plan),
             plan["readiness"], version, _encode(comparison), _blank())
        )
        conn.execute("INSERT INTO workbench.review_events(job_id, stage, at, detail) VALUES (?, 'done', ?, ?)",
                     (job_id, _now(), "已导入 GitHub Actions 审阅记录，未调用模型。"))

    def fail(self, job_id, code, retry_after=None):
        with self._db(write=True) as db:
            db.execute("UPDATE review_jobs SET status='failed', error_json=? WHERE job_id=? "
                       "AND status IN ('queued','running')",
                       (_encode(dict(code=code, retry_after=retry_after)), job_id))

    def list(self, job_id=None):
        # Read the effective gate from the same committed plan returned by /plan, including pre-M4.5 jobs.
        # Keep the plan's original model readiness separate, even after the reviewer requests evidence.
        query = ("SELECT job_id, repo, pr, title, head_sha, status, stage, created_at, error_json, calls_json, "
                 "preset, version, read_only, readiness, comparison_json, "
                 "json_extract(plan_json, '$.review_gate') AS review_gate FROM review_jobs")
        events = "SELECT job_id, stage, at, detail, expected_seconds FROM review_events"
        args = ()
        if job_id is not None:
            query += " WHERE job_id=?"
            events += " WHERE job_id=?"
            args = (job_id,)
        with self._db() as db:
            rows = db.execute(query + " ORDER BY rowid DESC", args).fetchall()
            timeline = {r["job_id"]: [] for r in rows}
            for row in db.execute(events + " ORDER BY id", args):
                event = dict(row)
                timeline[event.pop("job_id")].append(event)
        return [_job(r, timeline[r["job_id"]]) for r in rows if self._available(r)]

    def benchmark(self, audit):
        """Link exact revisions without replacing the original measurements or creating control jobs."""
        by_head = {}
        # Prefer a verified demo, then the latest available live run. Full controls share their V2 head.
        for job in sorted(self.list(), key=lambda j: j["preset"] is None):
            if job["status"] in ("completed", "degraded") and job["review_gate"] is not None:
                by_head.setdefault((job["repo"].casefold(), job["pr"], job["head_sha"]), job)
        records = {}
        for name, record in audit["records"].items():
            # The audit's "-missing" control deliberately removed a patch from an otherwise identical
            # head. An ordinary capture of that SHA is not a replay of the degraded input.
            key = (record["repo"].casefold(), record["pr"], record["head"])
            job = None if name.endswith("-missing") else by_head.get(key)
            # audit_m35 projects each frozen plan's review_gate to 'gate', even for runs sharing a head.
            records[name] = dict(record, review_gate=job["review_gate"] if job else record["gate"],
                                 job_id=job["id"] if job else None)
        return dict(audit, records=records)

    def busy(self, repo, pr):
        with self._db() as db:
            return bool(db.execute("SELECT 1 FROM review_jobs WHERE repo=? AND pr=? AND preset IS NULL "
                                   "AND status IN ('queued','running')", (repo, pr)).fetchone())

    def read(self, job_id):
        with self._db() as db:
            row = db.execute("SELECT * FROM review_jobs WHERE job_id=?", (job_id,)).fetchone()
        if not self._available(row):
            raise KeyError("unknown_job")
        if not row["plan_json"]:
            raise ValueError("no_result")
        directory = self.root / row["directory"]
        self._relative(directory)
        name = "demo.sqlite3" if row["preset"] else "history.sqlite3"
        return (json.loads(row["plan_json"]), directory, self.root / name,
                json.loads(row["workspace_json"]), bool(row["read_only"]))

    def update_plan(self, job_id, plan):
        with self._db(write=True) as db:
            db.execute("UPDATE review_jobs SET plan_json=? WHERE job_id=? AND read_only=0", (_encode(plan), job_id))

    def opinions(self, job_id, run_id):
        """Keep separate receipts, including failed manual calls. Never change the original plan or its bill."""
        with self._db() as db:
            rows = db.execute("SELECT focus_path,created_at,result_json FROM manual_opinions "
                              "WHERE job_id=? AND run_id=? ORDER BY id", (job_id, run_id))
            return [dict(path=r["focus_path"], created_at=r["created_at"], **json.loads(r["result_json"]))
                    for r in rows]

    def add_opinion(self, job_id, run_id, path, result):
        created = _now()
        with self._db(write=True) as db:
            db.execute("INSERT INTO manual_opinions (job_id,run_id,focus_path,created_at,result_json) "
                       "VALUES (?,?,?,?,?)", (job_id, run_id, path, created, _encode(result)))
        return dict(path=path, created_at=created, **result)

    def annotate(self, job_id, updates):
        with self._db(write=True) as db:
            row = db.execute("SELECT workspace_json,read_only FROM review_jobs WHERE job_id=?", (job_id,)).fetchone()
            workspace = json.loads(row["workspace_json"])
            if row["read_only"] or workspace["revision"] != updates.pop("expected_revision"):
                raise ValueError("stale_revision")
            workspace.update(updates)
            workspace["revision"] += 1
            db.execute("UPDATE review_jobs SET workspace_json=? WHERE job_id=?", (_encode(workspace), job_id))
        return workspace
