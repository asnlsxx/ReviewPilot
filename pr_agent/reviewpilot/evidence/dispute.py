"""Bounded evidence packets for one second opinion. Only verified reads may be referenced."""

import json
import re
from pathlib import PurePosixPath

from pr_agent.reviewpilot import deepseek
from pr_agent.reviewpilot.evidence.native import _changed_lines
from pr_agent.reviewpilot.evidence.references import has_locator, select_reads
from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools, readable
from pr_agent.reviewpilot.preflight import INJECTION
from pr_agent.reviewpilot.runtime import Stop

SIGNATURE = re.compile(r"\b(?:function|interface|type|def|class|func|trait|struct|fn)\s+\w+|"
                       r"\b(?:export|public|protected)\s+|\w+\??:\s*(?:string|boolean|number)\b")
CONTROL = re.compile(r"\b(?:if|return|raise|throw|await|except|catch|switch|while|retry)\b")
CALL = re.compile(r"^\s*([a-zA-Z_]\w*(?:\.\w+)*)\s*\(")
TEST_NAME = re.compile(
    r"""^\s*(?:(?:async\s+)?def\s+(test_\w+)|(?:pub\s+)?(?:async\s+)?fn\s+(\w*test\w*)"""
    r"""|func\s+(Test\w+)|(?:it|test)\s*\(\s*['"]([^'"]{1,180})['"])"""
)
GENERIC = {"init", "create", "setup", "configure", "update", "handle", "process", "build", "self", "test"}
PROSE = ("observation", "impact", "uncertainty", "next_step")


def _anchor(snapshot, path, side, hints=None):
    rows = [(n, text) for s, n, text in _changed_lines(snapshot, path) if side == s and text.strip()]
    if not rows:
        return None
    if hints is not None:
        from pr_agent.reviewpilot.behavior import _DISABLED

        # Hints only select a changed line. They are never sent as quotations or treated as source.
        names = {s.partition("(")[0].split(".")[-1] for s in hints.get("signatures", [])}
        if names:
            declaration = re.compile(r"\b(?:def|function|fn|func)\s+(\w+)\s*\(")
            for row in rows:
                m = declaration.search(row[1])
                if m and m[1] in names:
                    return row
            source = snapshot.contents.get((side, path))
            if (side == "merge_base" and not source
                    and snapshot.identity["merge_base_sha"] == snapshot.identity["base_sha"]):
                source = snapshot.contents.get(("base", path))
            lines = (source or "").splitlines()
            for row in rows:
                # A change to a multiline default may leave the def line outside the hunk.
                if any((m := declaration.search(t)) and m[1] in names
                       for t in lines[max(0, row[0] - 5):row[0]]):
                    return row
        disabled = {m[0].lower().split('"')[0].split("'")[0].split(":")[0].split("=")[0].strip()
                    for s, _, line in _changed_lines(snapshot, path) if s == "head" and (m := _DISABLED.search(line))}
        for row in rows:
            if ((side == "head" and _DISABLED.search(row[1]))
                    or (side == "merge_base" and any(
                        re.search(rf"\b{re.escape(k)}\b", row[1], re.IGNORECASE) for k in disabled))):
                return row
            if hints.get("operator") and re.search(r"[\w)\]]\s*\+\s*[\w(\[]|[\[(,]\s*\*\w", row[1]):
                return row
    return max(rows, key=lambda r: (bool(SIGNATURE.search(r[1])), bool(CONTROL.search(r[1])),
                                    bool(CALL.search(r[1]))))


def _terms(name):
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return {t.lower() for t in re.findall("[a-zA-Z0-9]{4,}", words)} - GENERIC


def _nearest_test(snapshot, target, hits):
    # Only rank declarations. A match in comments, fixtures or project boilerplate has no weight.
    terms = set()
    for _, _, text in _changed_lines(snapshot, target):
        match = CALL.search(text)
        if match:
            terms.update(_terms(match[1]))
    best, rank = None, 0
    for hit in hits:
        lines = snapshot.contents["head", hit["path"]][:100_000].split("\n")
        for line_no, line in enumerate(lines, 1):
            match = TEST_NAME.match(line)
            if not match:
                continue
            score = len(terms & _terms(next(v for v in match.groups() if v)))
            if score > rank:
                best, rank = (hit["path"], line_no), score
    return best


class Packet:
    """The deterministic collector has no tools beyond the five existing snapshot operations."""

    def __init__(self, snapshot, meter, trace):
        self.snapshot = snapshot
        self.tools = ReadOnlyTools(snapshot)
        self.meter = meter
        self.trace = trace
        self.reads = {}
        self.required = []
        self.limits = []

    def call(self, tool, **args):
        self.meter.reserve(tool_calls=1)
        row = dict(tool=tool, args=args, read_id=None, origin="verifier")
        self.trace.append(row)
        try:
            data = self.tools.call(tool, args)
        except (ValueError, TypeError, KeyError):
            row["unavailable"] = True
            raise Stop("read_error") from None
        if "hits" in data:
            row.update(hits=len(data["hits"]), files_scanned=data["files_scanned"], truncated=data["truncated"])
        if "read_id" in data:
            row["read_id"] = data["read_id"]
            self.reads[data["read_id"]] = self.tools.verify(data)
        if INJECTION.search(deepseek.encode(data)):
            raise Stop("policy_block")
        return data

    def window(self, side, path, line, *, required=False, radius=3, match=None, forward=False):
        text = self.snapshot.contents.get((side, path))
        if not text or not readable(path):
            if required:
                raise Stop("insufficient_evidence")
            self.limits.append("optional_source_unavailable")
            return
        lines = text.replace("\r\n", "\n").removesuffix("\n").split("\n")
        if not 1 <= line <= len(lines) or (match is not None and lines[line - 1] != match):
            raise Stop("invalid_reference")
        start, end = (line if forward else max(1, line - radius)), min(len(lines), line + radius)
        if forward:
            end = next((n for n in range(line, end) if TEST_NAME.match(lines[n])), end)
        if len("\n".join(lines[start - 1:end]).encode()) > 1500:
            start = end = line
        if len(lines[line - 1].encode()) > 1500:
            raise Stop("budget")
        read = self.call("read_file", side=side, path=path, start_line=start, end_line=end)
        if required:
            self.required.append(read["read_id"])

    def related(self, target, reason):
        name = PurePosixPath(target).stem
        if (name.lower() not in GENERIC | {"index", "main", "lib", "mod", "utils"}
                and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{2,79}", name)):
            hits = self.call("search_code", side="head", query=name)
            other = next((h for h in hits["hits"] if h["path"] != target
                          and not h["path"].lower().endswith((".md", ".rst", ".txt", ".lock"))
                          and re.search(rf"\b{re.escape(name)}\b",
                                        self.snapshot.contents["head", h["path"]].split("\n")[h["line"] - 1])), None)
            if other:
                self.window("head", other["path"], other["line"])
            else:
                self.limits.append("no_other_symbol_hit_in_captured_subset")
        tests = self.call("find_tests", side="head")
        if tests["hits"] and reason == "test_gap":
            related = _nearest_test(self.snapshot, target, tests["hits"])
            if related:
                self.window("head", *related, radius=16, forward=True)
                self.limits.append("test_name_match_only_not_coverage")
            else:
                self.limits.append("no_related_test_name_in_captured_subset")
        elif tests["hits"]:
            related = next((h for h in tests["hits"] if name.lower() in h["path"].lower()), None)
            if related:
                self.window("head", related["path"], 1, radius=6)
        else:
            self.limits.append("no_test_path_in_captured_subset")
        if target.endswith((".ts", ".tsx")):
            for parent in PurePosixPath(target).parents:
                path = (parent / "tsconfig.json").as_posix()
                config = self.snapshot.contents.get(("head", path), "")
                if config:
                    for key in ["strict", "noImplicitAny", "jsx"]:
                        number = next((i for i, line in enumerate(config.split("\n"), 1) if
                                       re.search(r'(?:^|[{,])\s*"' + key + r'"\s*:\s*(?:true|false|"[\w-]+")',
                                                 line)), None)
                        if number:
                            self.window("head", path, number, radius=1)
                    break
            else:
                self.limits.append("no_captured_compiler_options")

    def collect(self, reason, paths, evidence, *, hints=None):
        target = paths[-1]
        if not all(readable(p) for p in paths):
            raise Stop("policy_block")
        # Clipping is explicit. A diff helps locate the change but never counts as a citation.
        diffs = []
        for path in paths:
            row = self.call("read_diff", path=path)
            data = row["excerpt"].encode()
            diffs.append(dict(path=path, text=data[:1800].decode("utf-8", "ignore"),
                              truncated=row["truncated"] or len(data) > 1800))
        if evidence:
            cite = evidence["citations"][0]
            self.window(cite["side"], cite["path"], cite["start_line"], required=True,
                        radius=min(12, max(3, cite["end_line"] - cite["start_line"])))
        if reason == "workspace_lock_conflict":
            self.window("head", target, 1, radius=7, required=True)
            package = str(PurePosixPath(target).with_name("package.json"))
            side = "head" if ("head", package) in self.snapshot.contents else "base"
            self.window(side, package, 1, radius=6)
            lock = self.snapshot.contents.get(("base", "package-lock.json"))
            if lock:
                # Find a literal package entry. Its presence alone says nothing about the install command.
                folder = str(PurePosixPath(target).parent)
                needle = re.compile(r'^\s*' + re.escape(json.dumps(folder)) + r'\s*:\s*\{')
                number = next((n for n, line in enumerate(lock.split("\n"), 1) if needle.match(line)), None)
                self.window("base", "package-lock.json", number or 1, radius=3, required=True)
                if not number:
                    self.limits.append("no_literal_directory_entry_located")
            else:
                self.limits.append("root_lock_not_captured")
        elif reason != "privileged_config":
            for side in ("merge_base", "head"):
                anchor = _anchor(self.snapshot, target, side, hints)
                if not anchor:
                    continue
                if (side == "merge_base" and (side, target) not in self.snapshot.contents and
                        self.snapshot.identity["base_sha"] == self.snapshot.identity["merge_base_sha"]):
                    side = "base"
                self.window(side, target, anchor[0], match=anchor[1], required=True,
                            radius=5 if hints and hints.get("signatures") else 3)
            self.related(target, reason)
        if not self.required:
            raise Stop("insufficient_evidence")
        return dict(trigger=reason, target=target, title=self.snapshot.title[:200],
                    description=self.snapshot.body[:600],
                    diffs=diffs, reads=list(self.reads.values()), required_read_ids=self.required,
                    searches=[row for row in self.trace if "hits" in row],
                    scope="captured_files_only", limitations=self.limits)


def bind(content, packet):
    """No quotations or model-supplied paths. Bind the selected IDs to backend reads in this run."""
    decision = json.loads(content)
    if (not isinstance(decision, dict) or set(decision) != {"judgment", "focus", "risk", "read_ids", *PROSE}
            or decision["judgment"] not in ("check", "informational", "unverified")
            or decision["focus"] not in ("contract", "dependency", "permissions", "behavior", "tests",
                                         "formatting", "uncertain")
            or decision["risk"] not in ("high", "medium", "low", "unknown")):
        raise Stop("model_error")
    ids = decision["read_ids"]
    # The fixed selector names precisely this packet's mandatory source windows.
    # Expand before validation and persist only the concrete IDs. Never repair missing or invented IDs.
    if isinstance(ids, list) and ids[:1] == ["required"] and packet.required:
        ids = decision["read_ids"] = [*packet.required, *ids[1:]]
    citations = select_reads(ids, packet.reads, required=packet.required)
    for key in PROSE:
        text = decision[key]
        if (not isinstance(text, str) or not 8 <= len(text.strip()) <= 220 or has_locator(text)
                or INJECTION.search(text)):
            raise Stop("invalid_reference")
    if decision["judgment"] == "informational" and (
        decision["focus"] in ("contract", "uncertain") or decision["risk"] != "low"
    ):
        raise Stop("inconsistent_judgment")
    return dict(status=decision.pop("judgment"), citations=citations, **decision)


def replay_context(snapshot, dispute):
    """Check stored Pro citations and the tool trace again on SQLite input and during offline replay."""
    tools = ReadOnlyTools(snapshot)
    reads = {}
    for step in dispute.get("trace", []):
        try:
            data = tools.call(step["tool"], step["args"])
        except ValueError:
            if step.get("unavailable"):
                continue
            raise
        if step.get("unavailable"):
            raise ValueError("Unexpected successful read")
        if data.get("read_id") != step["read_id"]:
            raise ValueError("Inconsistent dispute trace")
        if "hits" in data and (step["hits"], step["files_scanned"], step["truncated"]) != (
                len(data["hits"]), data["files_scanned"], data["truncated"]):
            raise ValueError("Inconsistent dispute search")
        if step["read_id"]:
            reads[step["read_id"]] = tools.verify(data)
    for cite in dispute.get("citations", []):
        if reads.get(cite["read_id"]) != cite:
            raise ValueError("Dispute citation mismatch")
