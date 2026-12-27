"""Immutable PR iterations and human review decisions in a local SQLite database."""

import json
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

from pr_agent.reviewpilot.evidence.dispute import replay_context
from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools
from pr_agent.reviewpilot.rework import confirm, digest, recheck

_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_versions (
    id INTEGER PRIMARY KEY, repo TEXT NOT NULL COLLATE NOCASE, pr INTEGER NOT NULL,
    head_sha TEXT NOT NULL, revision INTEGER NOT NULL, plan_json TEXT NOT NULL,
    summary_json TEXT NOT NULL, decisions_json TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (repo, pr, revision)
);
CREATE INDEX IF NOT EXISTS review_heads ON review_versions(repo, pr, head_sha);
CREATE TABLE IF NOT EXISTS review_files (
    version_id INTEGER REFERENCES review_versions(id), path TEXT NOT NULL,
    old_blob TEXT, new_blob TEXT, patch_sha256 TEXT, status TEXT NOT NULL, state_json TEXT NOT NULL,
    PRIMARY KEY (version_id, path)
);
CREATE TABLE IF NOT EXISTS review_requests (
    version_id INTEGER REFERENCES review_versions(id), request_id TEXT NOT NULL, status TEXT NOT NULL,
    origin_json TEXT NOT NULL, outcome_json TEXT NOT NULL, PRIMARY KEY (version_id, request_id)
);
"""
_MANUAL = {"pending", "reviewed", "accepted", "needs_evidence"}


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _check_input(snapshot, plan):
    if snapshot.identity != plan["snapshot"] or plan["inventory"] != "complete":
        raise ValueError("Plan is incomplete or belongs to a different snapshot")
    raw = {f["path"]: f for f in snapshot.files}
    files = {f["path"]: f for f in plan["files"]}
    if (not len(raw) == len(files) == len(plan["files"]) == len(snapshot.files) == snapshot.expected_files
            or raw.keys() != files.keys() or any(row[k] != files[path].get(k)
                                                 for path, row in raw.items() for k in row)):
        raise ValueError("Plan does not match snapshot inventory")
    return files


def _file_key(item):
    return tuple(item.get(k) for k in ("path", "previous_path", "change", "old_blob", "new_blob", "patch_sha256"))


def _same_file(old, item, same_base):
    if (old["acquisition"] != "complete" or item["acquisition"] != "complete"
            or not item["patch_sha256"] or _file_key(old) != _file_key(item)):
        return False
    # If GitHub omitted the old blob, an unchanged merge base pins the old path.
    return ((item["change"] == "removed" or bool(item["new_blob"]))
            and (item["change"] == "added" or bool(item["old_blob"]) or same_base))


def _bases(snapshot, plan, files):
    """Only stable evidence facts affect inheritance. Ignore run IDs, costs and explanation wording."""
    bases, evidence_ids, samples = {}, defaultdict(list), {}
    for path, item in files.items():
        scope = "related" if item["scope"] in {"core", "supporting"} else item["scope"]
        deps = {"scope": digest(scope)}
        hint = plan.get("compression", {}).get("change_index", {}).get(path)
        if hint:
            deps["change_index"] = digest(hint)
        bases[path] = dict(old_blob=item["old_blob"], new_blob=item["new_blob"],
                           patch_sha256=item["patch_sha256"], dependencies=deps)
    for group in plan["groups"]:
        if not group["samples"]:
            continue
        key = digest([group["id"], sorted(group["paths"]), sorted(group["exceptions"]),
                      [_file_key(files[p]) for p in group["samples"]]])
        for path in group["paths"]:
            if files[path]["method"] == "sample" and path not in group["samples"] + group["exceptions"]:
                bases[path]["sample_group_sha256"] = key
                samples[path] = group["samples"]
    signals = {s["id"]: s for s in plan["signals"]}
    tools = ReadOnlyTools(snapshot)
    for ev in plan["evidence"]:
        signal = signals[ev["signal_id"]]
        refs = []
        for cite in ev["citations"]:
            args = {k: cite[k] for k in ("side", "path", "start_line", "end_line")}
            current = tools.verify(tools.call("read_file", args))
            if any(cite[k] != v for k, v in current.items() if k != "read_id"):
                raise ValueError("Unverified evidence dependency")
            refs.append((cite["side"], cite["path"], cite["blob_sha"], cite["start_line"], cite["end_line"]))
        for path in signal["paths"]:
            if path in files:
                evidence_ids[path].append(ev["id"])
                deps = bases[path]["dependencies"]
                deps[signal["rule"]] = digest([ev["verdict"], sorted(refs)])
                if "behavior" in ev:
                    deps["assertion_check"] = digest([ev["behavior"]["status"], ev["behavior"]["packet_sha256"]])
    dispute = plan.get("routing", {}).get("dispute", {})
    if dispute.get("trace"):
        replay_context(snapshot, dispute)
        facts = [(c["path"], c["side"], c["blob_sha"], c["start_line"], c["end_line"])
                 for c in dispute["citations"]]
        path = dispute["paths"][-1]
        bases[path]["dependencies"]["arbitration"] = digest([dispute["status"], dispute.get("focus"), sorted(facts)])
    return bases, evidence_ids, samples


def _decisions(data, head, revision, files):
    if data is None:
        return {}, []
    if (not isinstance(data, dict) or data.get("head_sha") != head
            or set(data) - {"head_sha", "expected_revision", "states", "requests"}):
        raise ValueError("Invalid decisions or stale decision head")
    if "expected_revision" in data and (type(data["expected_revision"]) is not int
                                        or data["expected_revision"] != revision):
        raise ValueError("Review revision changed")
    states, requests = data.get("states", []), data.get("requests", [])
    if not isinstance(states, list) or not isinstance(requests, list):
        raise ValueError("Expected lists of decisions and requests")
    result = {}
    for state in states:
        if (not isinstance(state, dict) or set(state) != {"path", "status"}
                or not isinstance(state["path"], str) or state["path"] not in files or state["path"] in result
                or not isinstance(state["status"], str) or state["status"] not in _MANUAL):
            raise ValueError("Unknown, duplicate or invalid human decision")
        result[state["path"]] = state["status"]
    return result, requests


def _requests(snapshot, origins, new_requests, manual):
    seen = set()
    for spec in new_requests:
        origin = confirm(snapshot, spec)
        key = spec["id"]
        if key in seen:
            raise ValueError("Duplicate request ID")
        seen.add(key)
        if key in origins:
            if origins[key]["spec"] != spec or origins[key]["original_head"] != origin["original_head"]:
                raise ValueError("Request ID belongs to a previous confirmation")
            continue
        origins[key] = origin
        manual.setdefault(spec["path"], "needs_evidence")
    return [recheck(snapshot, origin) for origin in origins.values()]


def _transition(old, basis, changed, request_changed):
    if old is None:
        return "pending", "新文件待审。"
    if old["status"] == "pending":
        return "pending", "尚未审阅。"
    if old["status"] == "stale":
        return "stale", old["reason"]
    if changed:
        return "stale", "文件路径、内容或补丁已变化，或缺少完整指纹。"
    if old["basis"]["dependencies"] != basis["dependencies"]:
        return "stale", "范围或关联证据已变化。"
    if old["status"] == "accepted" and old["basis"].get("sample_group_sha256") != basis.get("sample_group_sha256"):
        return "stale", "抽样组或代表文件已变化。"
    if request_changed:
        return "stale", "返工证据发生变化，需亲自确认。"
    return old["status"], "保留上一版本的人工决定。"


def _proof(request):
    # A missing answer remains outstanding. A previously resolved item losing its evidence must reopen.
    status = "unresolved" if request["status"] == "open" else request["status"]
    return status, [(c["path"], c["blob_sha"], c["start_line"]) for c in request["citations"]]


def _build(snapshot, plan, files, previous, old_plan, origins, decisions):
    ident = snapshot.identity
    head = ident["head_sha"]
    revision = previous.get("revision", 0)
    same_head = previous.get("head_sha") == head
    manual, new_requests = _decisions(decisions, head, revision, files)
    requests = _requests(snapshot, origins, new_requests, manual)
    prior_checks = {r["id"]: r for r in previous.get("requests", [])}
    updated = {r["path"] for r in requests if r["id"] in prior_checks and _proof(r) != _proof(prior_checks[r["id"]])}

    bases, evidence_ids, samples = _bases(snapshot, plan, files)
    old = {f["path"]: f for f in old_plan.get("files", [])}
    prior = {s["path"]: s for s in previous.get("states", [])}
    same_base = old_plan.get("snapshot", {}).get("merge_base_sha") == ident["merge_base_sha"]
    shared = files.keys() & old.keys()
    unchanged = {p for p in shared if _same_file(old[p], files[p], same_base)}
    if same_head and ident == old_plan["snapshot"]:
        unchanged.update(p for p in shared if _file_key(old[p]) == _file_key(files[p]))
    changes = dict(added=sorted(files.keys() - shared), removed=sorted(old.keys() - shared),
                   modified=sorted(shared - unchanged), unchanged=sorted(unchanged))
    new_scope = sorted(p for p, item in files.items() if previous and item["scope"] == "possibly_unrelated"
                       and (p not in unchanged or old[p]["scope"] != item["scope"]))
    states = {}
    for path, item in files.items():
        last = prior.get(path)
        if last is None and item["change"] == "renamed":
            last = prior.get(item["previous_path"])
        status, reason = _transition(last, bases[path], path not in unchanged, path in updated)
        if path in manual:
            status, reason = manual[path], "本轮人工决定。"
        state = dict(kind="ReviewState", schema_version="1.0", run_id=plan["run_id"], snapshot=ident, path=path,
                     revision=revision + 1, status=status, basis=bases[path], evidence_ids=evidence_ids[path],
                     reason=reason)
        if last:
            state["previous_status"] = last["status"]
        states[path] = state

    for path, state in states.items():
        if state["status"] != "accepted":
            continue
        if not samples.get(path) or any(states[p]["status"] != "reviewed" for p in samples[path]):
            if path in manual:
                raise ValueError("Sample acceptance requires a reviewed representative and a sample-eligible file")
            state.update(status="stale", reason="代表样本需要重新审阅。")

    same_analysis = (same_head and ident == old_plan["snapshot"] and plan["run_id"] == old_plan["run_id"])
    if same_analysis:
        # A later human action on the same version must not erase the original V1→V2 delta.
        changes, new_scope = previous["changes"], previous["new_scope"]
        if (ident == old_plan["snapshot"] and requests == previous["requests"] and states.keys() == prior.keys()
                and all((s["basis"], s["status"]) == (prior[p]["basis"], prior[p]["status"])
                        for p, s in states.items())):
            return previous
    changes["stale"] = sorted(p for p, s in states.items() if s["status"] == "stale")
    inherited = previous["changes"]["inherited"] if same_analysis else unchanged
    changes["inherited"] = sorted(p for p in inherited if p not in manual and p in states
                                  and states[p]["status"] in {"accepted", "reviewed", "needs_evidence"})
    return dict(repo=ident["repo"], pr=ident["pr"], head_sha=head, run_id=plan["run_id"],
                previous_head_sha=previous.get("previous_head_sha" if same_head else "head_sha"),
                revision=revision + 1, states=list(states.values()), changes=changes,
                requests=requests, new_scope=new_scope)


class ReviewStore:
    """One append-only history per repository and PR. Serialize read-compare-write with BEGIN IMMEDIATE."""

    def __init__(self, db_path):
        path = Path(db_path)
        if (path.name.lower().startswith(".env") or path.is_symlink()
                or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))):
            raise ValueError("Expected a local, unlinked database file")
        self.path = str(db_path)
        self._memory = sqlite3.connect(":memory:") if self.path == ":memory:" else None
        with self._connection() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _connection(self):
        conn = self._memory or sqlite3.connect(self.path, timeout=10)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            with conn:
                yield conn
        finally:
            if self._memory is None:
                conn.close()

    @staticmethod
    def _row(conn, repo, pr):
        return conn.execute(
            "SELECT * FROM review_versions WHERE repo=? AND pr=? ORDER BY revision DESC LIMIT 1", (repo, pr)
        ).fetchone()

    @staticmethod
    def _load(conn, row):
        version = (row["id"],)
        summary = json.loads(row["summary_json"])
        states = conn.execute("SELECT state_json FROM review_files WHERE version_id=? ORDER BY rowid", version)
        summary["states"] = [json.loads(state[0]) for state in states]
        requests = conn.execute("SELECT * FROM review_requests WHERE version_id=? ORDER BY rowid", version).fetchall()
        summary["requests"] = [json.loads(req["outcome_json"]) for req in requests]
        return summary, {req["request_id"]: json.loads(req["origin_json"]) for req in requests}

    def latest(self, repo, pr):
        with self._connection() as conn:
            row = self._row(conn, repo, pr)
            return self._load(conn, row)[0] if row else None

    def last_plan(self, repo, pr):
        with self._connection() as conn:
            row = self._row(conn, repo, pr)
            return json.loads(row["plan_json"]) if row else None

    def record(self, snapshot, plan, decisions=None, *, expected_revision=None):
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return self._record(conn, snapshot, plan, decisions, expected_revision=expected_revision)

    def _record(self, conn, snapshot, plan, decisions=None, *, expected_revision=None):
        """Append in an existing write transaction, including a paired CI import."""
        plan = {key: value for key, value in plan.items() if key != "iteration"}
        files = _check_input(snapshot, plan)
        repo, pr, head = (snapshot.identity[k] for k in ("repo", "pr", "head_sha"))
        row = self._row(conn, repo, pr)
        if expected_revision is not None and expected_revision != (row["revision"] if row else 0):
            raise ValueError("Review revision changed during planning")
        if row and row["head_sha"] != head and conn.execute(
                "SELECT 1 FROM review_versions WHERE repo=? AND pr=? AND head_sha=?", (repo, pr, head)
        ).fetchone():
            raise ValueError("Cannot replace current review with an older head")
        previous, origins = self._load(conn, row) if row else ({}, {})
        old_plan = json.loads(row["plan_json"]) if row else {}
        result = _build(snapshot, plan, files, previous, old_plan, origins, decisions)
        if result is previous:
            return previous
        summary = {k: v for k, v in result.items() if k not in {"states", "requests"}}
        version = conn.execute(
            "INSERT INTO review_versions(repo,pr,head_sha,revision,plan_json,summary_json,decisions_json) "
            "VALUES (?,?,?,?,?,?,?)",
            (repo, pr, head, result["revision"], _encode(plan), _encode(summary), _encode(decisions)),
        ).lastrowid
        conn.executemany(
            "INSERT INTO review_files VALUES (?,?,?,?,?,?,?)",
            [(version, s["path"], s["basis"]["old_blob"], s["basis"]["new_blob"],
              s["basis"]["patch_sha256"], s["status"], _encode(s)) for s in result["states"]],
        )
        conn.executemany(
            "INSERT INTO review_requests VALUES (?,?,?,?,?)",
            [(version, r["id"], r["status"], _encode(origins[r["id"]]), _encode(r))
             for r in result["requests"]],
        )
        return result
