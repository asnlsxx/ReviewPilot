"""Derive bounded review hints from verified changes. Hints never count as full diff reads."""
import ast
import json
import re
from collections import defaultdict
from pathlib import PurePosixPath

from pr_agent.reviewpilot.evidence.tools import readable
from pr_agent.reviewpilot.preflight import INJECTION
from pr_agent.reviewpilot.rewrites import changed, versions

_NAME = r"[@a-zA-Z0-9_.+-]+(?:/[\w.+-]+)*"
_VER = r"v?\d[\w.+-]*"
_EDGE = re.compile(r'^\s*"(' + _NAME + r') (' + _VER + r')"[,]?$')
_MANIFEST = {"cargo.toml", "package.json", "pyproject.toml", "go.mod", "requirements.txt"}
_STRUCTURED = {"package-lock.json", "cargo.lock", "poetry.lock", "uv.lock"}
_NPM_SEGMENT = re.compile(r"[a-zA-Z0-9_~-][a-zA-Z0-9_.+~-]*")
_NPM_META = re.compile(r'"(?:peer|dev|devOptional|optional|inBundle|hasInstallScript)":\s*(?:true|false),?')
# Only lock syntax and constrained atoms, never arbitrary text, URLs, hashes or credentials.
_LOCK_ATOM = re.compile(
    r"""["']?(?:lockfileVersion|version)["']?\s*[:=]\s*["']?v?[0-9][a-zA-Z0-9.+_-]{0,59}["']?,?"""
    r"""|["']?name["']?\s*[:=]\s*["'](?:@[\w.-]+/)?[\w.+-]+["'],?"""
    r"""|["'](?:@[\w.-]+/)?[\w.+-]+["']:\s*["'][~^]?v?[0-9][a-zA-Z0-9.+_-]{0,59}["'],?"""
)


def _manifest_keys(snapshot, folder):
    names = set()
    for path, patch in snapshot.patches.items():
        if folder not in PurePosixPath(path).parents or PurePosixPath(path).name.lower() not in _MANIFEST:
            continue
        if not readable(path):
            continue
        for line in changed(patch):
            m = re.match(r'\s*"?(' + _NAME + r')(?:"?\s*[:=<>~]|\s+v\d)', line[1:])
            if m and len(m[1]) <= 128 and m[1].isascii():
                names.add(m[1])
    return names


def _npm_location(loc):
    """Validate workspace prefix and each installed package, preserving its full location."""
    parts = loc.split("/")
    if "node_modules" not in parts:
        return False
    start = parts.index("node_modules")
    if any(not _NPM_SEGMENT.fullmatch(p.removeprefix("@")) for p in parts[:start]):
        return False
    i = start
    while i < len(parts):
        if parts[i] != "node_modules" or i + 1 == len(parts):
            return False
        i += 1
        if parts[i].startswith("@"):
            if not _NPM_SEGMENT.fullmatch(parts[i][1:]) or i + 1 == len(parts):
                return False
            i += 1
        if not _NPM_SEGMENT.fullmatch(parts[i]) or parts[i] == "node_modules":
            return False
        i += 1
    return True


def _lock_excerpts(patch):
    """Keep signed fragments in diff order, reserving room for both sides."""
    result, seen = [], set()
    for line in changed(patch):
        text = line[1:].strip()
        if (not text or len(text) > 180 or not text.isascii() or not text.isprintable() or INJECTION.search(text)
                or re.search(r"(?i)(?:token|passw|credential|secret|_auth|api.?key)", text)):
            continue
        package = re.fullmatch(r'"([^"]+)":\s*\{', text)
        if not (_NPM_META.fullmatch(text) or _LOCK_ATOM.fullmatch(text)
                or (package and _npm_location(package[1]))):
            continue
        snippet = line[0] + text
        if snippet not in seen and sum(x[0] == line[0] for x in result) < 3:
            seen.add(snippet)
            result.append(snippet)
        if len(result) == 6:
            break
    return result


def _versions(name, text):
    found = {}
    if not text:
        return found
    if name == "package-lock.json":
        packages = json.loads(text)
        if not isinstance(packages, dict) or not isinstance(packages.get("packages"), dict):
            raise ValueError("Unsupported npm lock layout")
        for loc, obj in packages["packages"].items():
            if "node_modules" not in loc.split("/"):
                continue
            # A symlink to a workspace does not itself carry a package version.
            if isinstance(obj, dict) and obj.get("link") is True:
                continue
            ver = obj.get("version") if isinstance(obj, dict) else None
            if not _npm_location(loc) or not isinstance(ver, str) or not re.fullmatch(_VER, ver, re.ASCII):
                # Never turn an invalid entry on one side into a fabricated addition/removal.
                found[loc] = None
            else:
                found[loc] = ver
        return found
    elif name in {"cargo.lock", "poetry.lock", "uv.lock"}:
        # Keep duplicates with different versions. Do not confuse transitive edges with packages.
        for block in re.split(r"(?m)^\[\[package\]\]\s*$", text)[1:]:
            package = re.search(r'(?m)^name = "(' + _NAME + ')"', block)
            version = re.search(r'(?m)^version = "(' + _VER + ')"', block)
            if package and version:
                found[package[1] + " " + version[1]] = version[1]
    return {loc: ver for loc, ver in found.items() if isinstance(ver, str) and
            re.fullmatch(_VER, ver) and re.fullmatch(_NAME + r"(?: " + _VER + ")?", loc)}


def dependency_delta(snapshot, path, *, incomplete=False):
    lock = PurePosixPath(path)
    name = lock.name.lower()
    patch = snapshot.patches.get(path, "")
    before, after = versions(snapshot, path)
    limits = set()
    if incomplete:
        limits.add("incomplete_patch")
    a, b = {}, {}
    try:
        if name in _STRUCTURED:
            if not before or not after:
                limits.add("missing_versions")
            else:
                a, b = [_versions(name, text) for text in (before, after)]
    except (ValueError, RecursionError):
        limits.add("parse_error")
    changes = defaultdict(lambda: [set(), set()])
    for i, (left, right) in enumerate(((a, b), (b, a))):
        for loc, ver in left.items():
            if ver is None or (loc in right and right[loc] is None):
                limits.add("invalid_package")
                continue
            if right.get(loc) != ver:
                changes[loc.split(" ")[0]][i].add(ver)
    metadata_only = name == "package-lock.json" and not incomplete
    edited = False
    for line in changed(patch):
        text = line[1:].strip()
        edited = True
        if name == "package-lock.json":
            metadata_only = metadata_only and bool(_NPM_META.fullmatch(text))
            continue
        if len(text) > 512:
            limits.add("long_line")
            continue
        edge = _EDGE.fullmatch(text)
        if edge:
            changes["ref:" + edge[1]][line.startswith("+")].add(edge[2])
        else:
            m = re.match(r'["\x27/]*(' + _NAME + r')(?:@(?:npm:)?|\s+)(' + _VER + r')(?=["\x27\s:(/]|$)', text)
            if m:
                changes[m[1]][line.startswith("+")].add(m[2])
    hints = _manifest_keys(snapshot, lock.parent)

    def show(vs):
        values = ", ".join(sorted(vs)[:3])
        if len(vs) > 3 or len(values) > 80:
            limits.add("versions_truncated")
            return values[:79] + "…"
        return values or "∅"

    rows = []
    for loc, (removed, added) in sorted(changes.items()):
        if removed == added:
            continue
        if len(loc) > 220:
            limits.add("long_location")
            continue
        leaf = loc.split("node_modules/")[-1].removeprefix("ref:")
        rows.append((leaf in hints, loc.startswith("ref:"), f"{loc}: {show(removed-added)} → {show(added-removed)}"))
    rows.sort()
    if not rows and patch.strip():
        limits.add("no_version_delta")
    if len(rows) > 10:
        limits.add("preview_truncated")
    if len(hints) > 20:
        limits.add("manifest_truncated")
    kind = "metadata_only" if metadata_only and edited and not rows else "undetermined"
    if rows:
        kind = "references_only" if all(row[1] for row in rows) else "version_delta"
    excerpts = _lock_excerpts(patch) if limits else []
    if edited and limits and not excerpts:
        limits.add("no_safe_excerpts")
    return dict(manifest_keys=sorted(hints)[:20], entries=len(rows),
                limited=bool(limits), limitations=sorted(limits), change_kind=kind,
                excerpts=excerpts,
                unmatched=sum(not row[0] for row in rows),
                preview=[r[2] for r in rows[:10]], omitted=max(0, len(rows)-10))


def _python_args(source):
    results = {}
    def walk(node, prefix):
        for n in node.body:
            if isinstance(n, ast.ClassDef):
                walk(n, prefix + n.name + ".")
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            # Keep /, *, defaults and variadic markers. An annotation cleanup alone has lower priority.
            for arg in ast.walk(n.args):
                if isinstance(arg, ast.arg):
                    arg.annotation = None
            results[prefix + n.name] = ast.unparse(n.args)
    walk(ast.parse(source), "")
    return results


def _contracts(path, before, after, lines):
    if path.endswith((".py", ".pyi")) and before and after and max(len(before), len(after)) < 650000:
        try:
            a, b = _python_args(before), _python_args(after)
            for name in sorted(a.keys() & b.keys()):
                if a[name] != b[name]:
                    cut = next((i for i, (x, y) in enumerate(zip(a[name], b[name], strict=False)) if x != y),
                               min(len(a[name]), len(b[name])))
                    start = max(0, cut - 52)
                    yield f"{name}({a[name][start:start+160]}) → ({b[name][start:start+160]})"
            return
        except (ValueError, TypeError, SyntaxError, RecursionError):
            pass
    groups = defaultdict(dict)
    for line in lines:
        if m := re.search(r"\b(?:fn|func|function|def)\s+(\w+)\s*(\([^)]*\))", line):
            groups[m[1]][line[0]] = m[2]
    for name, g in groups.items():
        if len(g) == 2 and g["-"] != g["+"]:
            yield f"{name}{g['-'][:120]} → {g['+'][:120]}"


def _fields(snapshot, items):
    # A snapshot and a changed serializer must both contain the same new, specific field.
    definitions = defaultdict(list)
    outputs = defaultdict(list)
    for f in items:
        path = f["path"]
        if f["role"] not in {"source", "test", "generated"}:
            continue
        before, head = versions(snapshot, path)
        if not head or (before is None and f["change"] != "added"):
            continue
        for line in changed(snapshot.patches[path]):
            if not line.startswith("+"):
                continue
            m = re.match(r'^\s*(["\x27]?)([A-Za-z_]\w{7,63})\1:\s+(.+)', line[1:])
            if not m or m[2] in (before or "") or line[1:].rstrip("\r") not in head:
                continue
            if not m[1] and re.match(r"[\w$]+[.,(]", m[3]):
                definitions[m[2]].append(path)
            if m[1] and (f["role"] == "test" or path.endswith(".snap")):
                outputs[m[2]].append(path)
    for symbol, paths in outputs.items():
        other = sorted(set(definitions[symbol]) - set(paths))
        if other:
            for path in set(paths):
                yield path, dict(field=symbol, producer=other[0], snapshots=len(set(paths)))


def build_index(snapshot, files):
    eligible = [f for f in files if f["acquisition"] == "complete" and readable(f["path"])
                and readable(f.get("previous_path", f["path"])) and f["path"] in snapshot.patches]
    index = defaultdict(dict)
    for item in files:
        path = item["path"]
        if item["role"] == "lockfile" and readable(path) and readable(item.get("previous_path", path)):
            index[path]["dependencies"] = dependency_delta(snapshot, path, incomplete=item["acquisition"] != "complete")
    for item in eligible:
        path = item["path"]
        if item["role"] in {"source", "test"} and item["change"] == "modified":
            lines = list(changed(snapshot.patches[path]))
            contracts = [s for s in _contracts(path, *versions(snapshot, path), lines) if not INJECTION.search(s)]
            if contracts:
                index[path]["signatures"] = contracts[:5]
                index[path]["omitted"] = max(0, len(contracts) - 5)
            if any(line.startswith("-") and re.search(r"[\w)\]]\s*\+\s*(?:[\[(]|\w)", line) for line in lines
                   ) and any(re.search(r"^\+.*[\[(,]\s*\*\w", line) for line in lines):
                index[path]["operator"] = "Check whether replacing + by unpacking bypasses an overloaded operator."
    for path, link in sorted(_fields(snapshot, eligible), key=lambda row: (row[0], row[1]["field"])):
        index[path]["shared_output"] = link
    return dict(index)
