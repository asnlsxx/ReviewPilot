"""Filter GitHub's diff at file boundaries and choose a bounded, version-pinned source context."""

import hashlib
import re
from pathlib import PurePosixPath

from unidiff.errors import UnidiffParseError

from pr_agent.reviewpilot.evidence.tools import readable
from pr_agent.reviewpilot.patterns import organize_patterns
from pr_agent.reviewpilot.planner import groups_for
from pr_agent.reviewpilot.preflight import preflight
from pr_agent.reviewpilot.snapshot import Snapshot, _inventory, _verify_patch

PATCH_LIMIT = 1_500_000
SOURCE_LIMIT = 32


def _readable(item):
    return readable(item["path"]) and readable(item.get("previous_path", item["path"]))


def _api_patch(row, body):
    """Reframe a complete files API hunk. Callers must also verify against all applicable source blobs."""
    if not body or not body.startswith("@@ ") or row["change"] not in ("added", "removed", "modified"):
        return None
    path = row["path"]
    old = "/dev/null" if row["change"] == "added" else f"a/{path}"
    new = "/dev/null" if row["change"] == "removed" else f"b/{path}"
    return (f"diff --git a/{path} b/{path}\n--- {old}\n+++ {new}\n"
            + body.replace("\r\n", "\n").removesuffix("\n") + "\n")


def _status(raw, item, api, contents, same_base):
    try:
        return _verify_patch(raw, item, api, contents, same_base)
    except (ValueError, UnidiffParseError, IndexError, KeyError, TypeError, AttributeError):
        return "invalid"


class Capture:
    """Build a preliminary inventory before fetching source. Re-verify retained patches at publication."""

    def __init__(self, pr, identity, compare, entries, raw, warnings):
        self.warnings = warnings
        self.identity = identity
        self.same_base = identity["base_sha"] == identity["merge_base_sha"]
        self.files = _inventory(entries, pr, compare, identity, {})
        self.api = {f["filename"]: f.get("patch") for f in entries}
        self.parts = {}
        self.recovery = set()
        self.contents = {}
        names = {f"diff --git a/{f.get('previous_path', path)} b/{path}": path for path, f in self.files.items()}
        if len(names) != len(self.files):
            raise ValueError("Ambiguous diff paths")
        for block in re.split(rb"(?m)(?=^diff --git )", raw):
            if not block:
                continue
            name = block.partition(b"\n")[0].rstrip(b"\r").decode("utf-8", "replace")
            path = names.get(name)
            if not path:
                warnings.add("patch_invalid")
                continue
            if path in self.parts:
                raise ValueError("Duplicate diff path")
            if len(block) > PATCH_LIMIT:
                warnings.add("patch_limit")
                self.parts[path] = None
                continue
            try:
                self.parts[path] = block.decode("utf-8").replace("\r\n", "\n")
            except UnicodeDecodeError:
                warnings.add("patch_invalid")
                self.parts[path] = None

        patches = {}
        self.needed = []
        for entry in entries:
            path = entry["filename"]
            item = self.files[path]
            if not _readable(item):
                warnings.add("path_policy")
                self.parts.pop(path, None)
                entry.pop("patch", None)
                continue
            api = self.api[path]
            if api is not None and not isinstance(api, str):
                raise ValueError("Invalid file patch")
            if api and len(api.encode()) > PATCH_LIMIT:
                warnings.add("patch_limit")
                self.parts.pop(path, None)
                entry.pop("patch", None)
                continue
            if path not in self.parts:
                warnings.add("diff_limit")
                self.parts[path] = _api_patch(item, api)
                self.recovery.add(path)
            block = self.parts.get(path)
            if not block:
                continue
            status = _status(block, item, api, {}, self.same_base)
            if status in {"invalid", "partial"} or path in self.recovery:
                self.needed.append(path)
            if status == "complete":
                item.update(acquisition=status, patch_sha256=hashlib.sha256(block.encode()).hexdigest())
                patches[path] = block
            elif status == "binary":
                item["acquisition"] = status

        snapshot = Snapshot(identity, pr["title"], pr["body"] or "", list(self.files.values()),
                            patches, {}, [], len(entries))
        self.selected = self._context(snapshot)

    def _context(self, snapshot):
        files, signals = preflight(snapshot)
        groups = organize_patterns(snapshot, files, groups_for(files))
        wanted = {}

        def include(side, path):
            if readable(path) and (path not in self.files or _readable(self.files[path])):
                wanted[side, path] = None

        def pair(path):
            item = self.files[path]
            if item["change"] != "removed":
                include("head", path)
            if item["change"] != "added":
                include("merge_base", item.get("previous_path", path))

        nested = [s["paths"][0] for s in signals if s["rule"] == "new_nested_lockfile"]
        if nested:
            include("base", "package.json")
            include("base", "package-lock.json")
            include("head", str(PurePosixPath(nested[0]).with_name("package.json")))
        for path in [f["path"] for f in files if f["role"] == "lockfile" and f["change"] == "added"][:3]:
            include("head", path)
        exceptions = [p for group in groups for p in group["exceptions"]]
        for path in exceptions:
            if path.endswith((".ts", ".tsx")):
                src = next((p for p in PurePosixPath(path).parents if p.name == "src"), None)
                include("head", str(src.parent / "tsconfig.json") if src else "tsconfig.json")
                break
        for path in self.needed[:5]:
            pair(path)
        for path in exceptions[:6]:
            pair(path)
        eligible = [f for f in files if f["path"] in self.parts and f["acquisition"] != "binary" and _readable(f)]
        for item in [f for f in eligible if f["role"] == "config"][:4]:
            pair(item["path"])
        for item in [f for f in eligible if f["role"] == "test" and f["change"] != "removed"][:5]:
            include("head", item["path"])
        for item in [f for f in eligible if f["role"] == "source" and f["method"] == "inspect"][:3]:
            pair(item["path"])
        for path in self.needed:
            pair(path)
        for item in eligible:
            if item["role"] in ("config", "test", "source") and item["method"] == "inspect":
                pair(item["path"])
        if len(wanted) > SOURCE_LIMIT:
            self.warnings.add("source_limit")
        return list(wanted)[:SOURCE_LIMIT]

    def add_source(self, side, path, data):
        if b"\0" in data:
            raise ValueError("Binary source")
        text = data.decode("utf-8")
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
        if side == "head" and path in self.files and blob != self.files[path]["new_blob"]:
            self.parts.pop(path, None)
            self.warnings.add("patch_invalid")
            raise ValueError("Source does not match head")
        self.contents[side, path] = text
        return blob

    def verified_diff(self):
        kept = []
        for path, block in self.parts.items():
            if not block:
                continue
            item = self.files[path]
            if path in self.recovery:
                if ((item["change"] != "removed" and ("head", path) not in self.contents)
                        or (item["change"] != "added" and ("merge_base", path) not in self.contents)):
                    continue
            status = _status(block, item, self.api[path], self.contents, self.same_base)
            if status == "invalid":
                self.warnings.add("patch_invalid")
                continue
            if path in self.recovery:
                self.warnings.add("patch_recovered")
            kept.append(block)
        return "".join(kept).encode("utf-8")
