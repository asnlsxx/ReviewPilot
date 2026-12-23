"""All operations are confined to an already loaded snapshot. No filesystem or shell capability."""

import hashlib
import re
from fnmatch import fnmatchcase

from pr_agent.reviewpilot.preflight import TEST_PATH

DENY = (".env*", ".git", ".ssh", ".aws", ".npmrc", ".pypirc", "credentials*", "*secret*",
        "*.pem", "*.key", "*.p12", "id_rsa*", "id_ed25519*")
SIDES = ("base", "head", "merge_base")
MAX_BYTES = 4096


def readable(path):
    if not isinstance(path, str) or len(path) > 512 or re.search(r"[\\:\x00-\x1f\x7f]", path):
        return False
    return all(p not in ("", ".", "..") and not any(fnmatchcase(p.lower(), pat) for pat in DENY)
               for p in path.split("/"))


def _check(condition):
    if not condition:
        raise ValueError("Denied or unavailable snapshot read")


def _lines(text):
    return text.replace("\r\n", "\n").removesuffix("\n").split("\n")


class ReadOnlyTools:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self._reads = {}
        self._denied_renames = {f["path"] for f in snapshot.files
                                if not readable(f.get("previous_path", f["path"]))}
        self._paths = {f["path"] for f in snapshot.files
                       if readable(f["path"]) and readable(f.get("previous_path", f["path"]))}

    def call(self, name, args):
        allowed = {
            "list_changed_files": set(),
            "read_file": {"side", "path", "start_line", "end_line"},
            "read_diff": {"path"},
            "find_tests": {"side"},
            "search_code": {"side", "query"},
        }
        _check(isinstance(name, str) and name in allowed and type(args) is dict and set(args) == allowed[name])
        if name == "list_changed_files":
            paths = sorted(self._paths)[:40]
            return {"paths": paths, "truncated": len(self.snapshot.files) > len(paths)}
        if name == "read_diff":
            path = args["path"]
            _check(readable(path) and path in self._paths and path in self.snapshot.patches)
            data = self.snapshot.patches[path].encode()
            return {"excerpt": data[:MAX_BYTES].decode("utf-8", "ignore"), "truncated": len(data) > MAX_BYTES}

        side = args["side"]
        _check(side in SIDES)
        if name == "read_file":
            path = args["path"]
            _check(readable(path) and path not in self._denied_renames and (side, path) in self.snapshot.contents)
            start, end = args["start_line"], args["end_line"]
            lines = _lines(self.snapshot.contents[side, path])
            _check(type(start) is int and type(end) is int and 1 <= start <= end <= len(lines) and end - start < 60)
            excerpt = "\n".join(lines[start - 1:end])
            _check(0 < len(excerpt.encode()) <= MAX_BYTES)
            read_id = f"r{len(self._reads) + 1}"
            self._reads[read_id] = dict(args, read_id=read_id, excerpt=excerpt)
            return self._reads[read_id].copy()

        tests = name == "find_tests"
        query = args.get("query", "")
        _check(tests or (isinstance(query, str) and 0 < len(query.strip()) <= 100 and "\n" not in query))
        hits = []
        scanned = 0
        truncated = False
        for (source, path), text in sorted(self.snapshot.contents.items()):
            if source != side or not readable(path) or path in self._denied_renames:
                continue
            if scanned >= 50 or len(hits) >= 10:
                truncated = True
                break
            scanned += 1
            if tests:
                if TEST_PATH.search(path.lower()):
                    hits.append({"path": path})
                continue
            truncated |= len(text) > 100_000
            for i, line in enumerate(_lines(text[:100_000]), start=1):
                if query in line:
                    hits.append({"path": path, "line": i})
                if len(hits) >= 10:
                    truncated = True
                    break
        return {"scope": "captured_files_only", "files_scanned": scanned, "truncated": truncated, "hits": hits}

    def verify(self, candidate):
        """Rebuild the public record from the actual read. Never display an untrusted quote."""
        _check(type(candidate) is dict and isinstance(candidate.get("read_id"), str))
        original = self._reads.get(candidate["read_id"])
        _check(original is not None and candidate == original)
        _check(type(candidate["start_line"]) is int and type(candidate["end_line"]) is int)
        side, path = original["side"], original["path"]
        text = self.snapshot.contents[side, path]
        excerpt = "\n".join(_lines(text)[original["start_line"] - 1:original["end_line"]])
        _check(excerpt == original["excerpt"])
        data = text.encode("utf-8")
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
        return dict(original, commit_sha=self.snapshot.identity[f"{side}_sha"],
                    blob_sha=blob, verification="exact_match")
