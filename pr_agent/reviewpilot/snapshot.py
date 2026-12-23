"""Load a pinned, offline GitHub PR capture without checking out or executing its contents."""

import hashlib
import json
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote

from unidiff import PatchSet
from unidiff.errors import UnidiffParseError

from pr_agent.git_providers.diff_parsing import parse_unified_diff, reconstruct_base_file_checked

# Live captures persist only these bounded reason codes, never arbitrary upstream error text.
CAPTURE_WARNINGS = {
    "diff_limit": "原始 Diff 超过抓取上限或 GitHub 未提供完整内容，仅保留可独立核验的补丁。",
    "patch_limit": "部分文件补丁过大，已保留清单并跳过正文。",
    "patch_invalid": "部分补丁无法与清单或原文一致核对，已隔离这些文件。",
    "patch_recovered": "部分补丁使用文件接口的变更行和固定版本原文独立还原。",
    "path_policy": "已按只读路径策略跳过受限文件的正文与原文。",
    "source_limit": "原文取证达到数量、大小或时间上限，检索范围限于已抓取文件。",
    "source_rate_limited": "GitHub 原文接口已限流，已停止追加取证，仅使用已获取的版本原文。",
    "source_unavailable": "部分固定版本原文不可读或未通过校验，相关取证可能无法完成。",
}


@dataclass
class Snapshot:
    identity: dict
    title: str
    body: str
    files: list[dict]
    patches: dict[str, str]
    contents: dict[tuple[str, str], str]
    warnings: list[str]
    expected_files: int


def _require(valid: bool, message: str) -> None:
    if not valid:
        raise ValueError(message)


def _sha(value: str) -> str:
    _require(bool(re.fullmatch("[0-9a-f]{40}", value)), "Invalid Git object ID")
    return value


def _path(value: str) -> str:
    """Reject non-canonical paths before indexing repository data, including Windows aliases."""
    _require(isinstance(value, str) and not re.search(r"[\\:\x00-\x1f\x7f]", value), "Invalid snapshot path")
    for part in value.split("/"):
        _require(bool(part) and not part.endswith((" ", ".")) and not PureWindowsPath(part).is_reserved(),
                 "Invalid snapshot path component")
    return value


def _read(root: Path, name: str) -> bytes:
    # Captured files are flat. Never open a path taken from a Git patch.
    _require("/" not in _path(name), "Expected a local filename")
    file = root / name
    info = file.lstat()
    _require(stat.S_ISREG(info.st_mode) and not file.is_junction() and info.st_nlink == 1,
             "Expected a regular snapshot file without links")
    return file.read_bytes()


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    _require(len(result) == len(pairs), "Duplicate JSON field")
    return result


def _json(root: Path, name: str):
    return json.loads(_read(root, name), object_pairs_hook=_unique)


def _pr_identity(pr: dict, merge: str) -> dict:
    repo, number = pr["base"]["repo"]["full_name"], pr["number"]
    _require(bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", _path(repo))), "Invalid repository")
    _require(type(number) is int and number > 0, "Invalid PR number")
    base, head = _sha(pr["base"]["sha"]), _sha(pr["head"]["sha"])
    api = f"https://api.github.com/repos/{repo}"
    _require(pr["url"] == f"{api}/pulls/{number}", "PR URL mismatch")
    text = pr["title"] + "\n\n" + (pr["body"] if pr["body"] is not None else "")
    return {"repo": repo, "pr": number, "base_sha": base, "head_sha": head, "merge_base_sha": _sha(merge),
            "metadata_sha256": hashlib.sha256(text.encode()).hexdigest()}


def _identity(pr: dict, compare: dict) -> dict:
    identity = _pr_identity(pr, compare["merge_base_commit"]["sha"])
    base, head, merge = (identity[k] for k in ("base_sha", "head_sha", "merge_base_sha"))
    api = f"https://api.github.com/repos/{identity['repo']}"
    _require(compare["url"].split("?")[0] == f"{api}/compare/{base}...{head}", "Wrong comparison revision")
    _require(compare["base_commit"]["sha"] == base, "Wrong base revision")
    for key, sha in (("base_commit", base), ("merge_base_commit", merge)):
        url = compare[key].get("url")
        _require(url is None or url == f"{api}/commits/{sha}", "Wrong comparison commit")
    return identity


def _earlier_version(root, pr, final, comparison):
    """Bind a previous PR commit to its actual GitHub comparison, excluding future PR text."""
    commits = _json(root, "commits.json")
    _require(isinstance(commits, list) and 1 < len(commits) == pr["commits"] <= 250,
             "Incomplete PR commit list")
    revisions = {_sha(row["sha"]): row for row in commits}
    _require(len(revisions) == len(commits) and commits[-1]["sha"] == final["head_sha"],
             "Commit history does not match PR")
    anchor = final["merge_base_sha"]
    prefix = f"https://api.github.com/repos/{final['repo']}/compare/{anchor}..."
    url = comparison["url"].split("?")[0]
    _require(url.startswith(prefix), "Comparison is not pinned to PR merge base")
    head = _sha(url[len(prefix):])
    _require(head != final["head_sha"] and head in revisions, "Expected an earlier PR revision")
    _require(comparison["base_commit"]["sha"] == comparison["merge_base_commit"]["sha"] == anchor,
             "Historical comparison has a different merge base")
    pending, seen = [final["head_sha"]], set()
    while pending:
        current = pending.pop()
        if current in revisions and current not in seen:
            seen.add(current)
            pending.extend(_sha(parent["sha"]) for parent in revisions[current]["parents"])
    _require(head in seen, "Historical revision is not an ancestor of PR head")
    changes = comparison["files"]
    _require(isinstance(changes, list) and 0 < len(changes) < 300, "Missing or potentially capped change list")
    history = []
    current = head
    while current in revisions:
        row = revisions[current]
        _require(len(history) < len(revisions) and len(row["parents"]) == 1, "Ambiguous historical context")
        history.append(row["commit"]["message"])
        current = row["parents"][0]["sha"]
    _require(current == anchor, "Historical prefix does not start at the merge base")
    title, _, body = "\n".join(reversed(history)).partition("\n")
    historical = dict(pr, title=title, body=body, head={"sha": head}, changed_files=len(changes),
                      additions=sum(row["additions"] for row in changes),
                      deletions=sum(row["deletions"] for row in changes))
    return historical, _pr_identity(historical, anchor), changes


def _page_identity(pr, observation):
    """Independent GitHub page observation. Only a complete, linear head-to-base chain is accepted."""
    identity = _pr_identity(pr, pr["base"]["sha"])
    web = f"https://github.com/{identity['repo']}"
    page = observation["pull_request"]
    _require(page["url"] == f"{web}/pull/{identity['pr']}" and page["number"] == identity["pr"]
             and page["title"] == pr["title"] and page["body"] == pr["body"]
             and page["baseSha"] == identity["base_sha"] and page["headSha"] == identity["head_sha"],
             "PR changed between REST and page observations")
    chain = observation["commits"]
    _require(len(chain) == page["commitsCount"] == pr["commits"] and 0 < len(chain) <= 100,
             "Incomplete commit chain")
    current = identity["head_sha"]
    seen = set()
    for commit in chain:
        _require(commit["url"] == f"{web}/commit/{current}" and commit["oid"] == current
                 and current not in seen and len(commit["parents"]) == 1, "Ambiguous commit chain")
        seen.add(current)
        current = _sha(commit["parents"][0])
    _require(current == identity["base_sha"] and current not in seen, "Base is not a proven ancestor")
    return identity


def _sources(root: Path, identity: dict) -> tuple[dict, dict]:
    contents, blobs = {}, {}
    used = {"pr.json", "pr-verify.json", "compare.json", "files.json", "sources.json", "review.diff",
            "sha256sums", "github-pages.json", "final-compare.json", "commits.json", "capture.json"}
    sources = _json(root, "sources.json")
    _require(isinstance(sources, list), "Invalid source manifest")
    for source in sources:
        side, path, local = source["side"], _path(source["path"]), source["local"]
        _require(side in ("base", "head", "merge_base"), "Unknown source side")
        commit = identity[f"{side}_sha"]
        _require(source.get("commit_sha", commit) == commit, "Wrong source revision")
        _require((side, path) not in contents and local.casefold() not in used, "Duplicate source")
        used.add(local.casefold())
        data = _read(root, local)
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
        _require(blob == source["blob_sha"] and b"\0" not in data, "Source blob mismatch or binary source")
        _require(blobs.setdefault((commit, path), blob) == blob, "Conflicting source versions")
        contents[side, path] = data.decode("utf-8")
    return contents, blobs


def _inventory(entries: list[dict], pr: dict, compare: dict, identity: dict, blobs: dict) -> dict:
    _require(isinstance(entries, list) and len(entries) == pr["changed_files"], "Incomplete PR file inventory")
    result = {}
    head, old = identity["head_sha"], identity["merge_base_sha"]
    for item in entries:
        path, change, sha = _path(item["filename"]), item["status"], _sha(item["sha"])
        _require(path not in result, "Duplicate inventory path")
        _require(change in ("added", "modified", "renamed", "removed", "copied", "other"), "Unknown file status")
        added, removed = item["additions"], item["deletions"]
        _require(all(type(n) is int and n >= 0 for n in (added, removed)), "Invalid file counts")
        _require(item["changes"] == added + removed, "File count mismatch")
        entry = {"path": path, "change": change, "added": added, "removed": removed,
                 "patch_sha256": None, "acquisition": "missing"}
        if change in ("renamed", "copied"):
            entry["previous_path"] = _path(item["previous_filename"])
            _require(entry["previous_path"] != path, "Identical rename or copy paths")
        else:
            _require("previous_filename" not in item, "Unexpected previous filename")
        before = blobs.get((old, entry.get("previous_path", path)))
        after = blobs.get((head, path))
        if change == "removed":
            _require(after is None and before in (None, sha) and not added, "Removed file version mismatch")
            entry.update(old_blob=sha, new_blob=None)
        else:
            _require(after in (None, sha), "Head file version mismatch")
            _require(change != "added" or (before is None and not removed), "Added file version mismatch")
            entry.update(old_blob=before, new_blob=sha)
        if "blob_url" in item:
            ref = old if change == "removed" else head
            expected = f"https://github.com/{identity['repo']}/blob/{ref}/{path}"
            _require(unquote(item["blob_url"]) == expected, "Wrong file URL")
        result[path] = entry

    for key, field in (("additions", "added"), ("deletions", "removed")):
        _require(sum(f[field] for f in result.values()) == pr[key], "PR line count mismatch")
    # Compare responses may be paginated. Check their overlap, never use them as the denominator.
    by_path = {entry["filename"]: entry for entry in entries}
    seen = set()
    for item in compare.get("files", []):
        path = item["filename"]
        _require(path in by_path and path not in seen, "Unexpected comparison path")
        seen.add(path)
        keys = ("sha", "filename", "status", "previous_filename", "additions", "deletions")
        _require(all(item.get(k) == by_path[path].get(k) for k in keys), "Comparison file mismatch")
    return result


def _explicit_lengths(raw):
    explicit = re.sub(r"(?m)^(@@ -[0-9]+)(?= )", r"\g<1>,1", raw)
    return re.sub(r"(?m)^(@@ -[0-9]+,[0-9]+ \+[0-9]+)(?= )", r"\g<1>,1", explicit)


def _edit_coordinates(raw):
    files = PatchSet(raw)
    _require(len(files) == 1 and str(files[0]) == _explicit_lengths(raw), "Unexpected patch content")
    return [(line.line_type, line.source_line_no, line.target_line_no, line.value)
            for hunk in files[0] for line in hunk if not line.is_context]


def _verify_patch(raw: str, entry: dict, api_patch: str | None, contents: dict, same_base: bool) -> str:
    path, change = entry["path"], entry["change"]
    previous = entry.get("previous_path", path)
    header, _, hunks = raw.partition("\n@@ ")
    index = re.search(r"(?m)^index ([0-9a-f]{4,40})\.\.([0-9a-f]{4,40})(?: [0-7]{6})?$", header)
    if index:
        for side, prefix in zip(("old_blob", "new_blob"), index.groups(), strict=True):
            blob = entry[side]
            if blob is not None or change in ("added", "removed"):
                _require((blob or "0" * 40).startswith(prefix), "Diff index mismatch")
    if not hunks and re.search(r"(?m)^(Binary files |GIT binary patch$)", raw):
        _require(not entry["added"] and not entry["removed"], "Binary file count mismatch")
        return "binary"
    old_name = "/dev/null" if change == "added" else f"a/{previous}"
    new_name = "/dev/null" if change == "removed" else f"b/{path}"
    metadata = header.rstrip("\n").split("\n")[1:]
    if hunks:
        _require([s.rstrip("\t") for s in metadata[-2:]] == [f"--- {old_name}", f"+++ {new_name}"],
                 "Diff hunk paths mismatch")
        metadata = metadata[:-2]
    allowed = {index[0]} if index else set()
    if change in ("renamed", "copied"):
        verb = "rename" if change == "renamed" else "copy"
        allowed.update((f"{verb} from {previous}", f"{verb} to {path}"))
    for line in metadata:
        mode = re.fullmatch(r"(?:new file|deleted file|old|new) mode [0-7]{6}", line)
        similarity = re.fullmatch(r"(?:dis)?similarity index [0-9]{1,3}%", line)
        _require(line in allowed or bool(mode or similarity), "Unexpected diff metadata")
    parsed = parse_unified_diff(raw)
    _require(len(parsed) == 1 and parsed[0].filename == path, "Diff path mismatch")
    patch = parsed[0]
    # unidiff writes implicit one-line hunk lengths explicitly and can ignore trailing garbage.
    _require(patch.patch == _explicit_lengths(raw), "Unexpected content in raw diff")
    status = {"DELETED": "removed"}.get(patch.edit_type.name, patch.edit_type.name.lower())
    _require(status == change or (status == "renamed" and change == "copied"), "Diff status mismatch")
    _require((patch.old_filename or path) == previous, "Diff old path mismatch")
    _require((patch.num_plus_lines, patch.num_minus_lines) == (entry["added"], entry["removed"]),
             "Incomplete or mismatched diff")
    before = contents.get(("merge_base", previous), contents.get(("base", previous)) if same_base else None)
    after = contents.get(("head", path))
    if api_patch:
        api_body = api_patch.replace("\r\n", "\n").removesuffix("\n")
        if api_body != ("@@ " + hunks).removesuffix("\n"):
            # GitHub's two renderers can use different context gaps. Require both original blobs,
            # identical edits at identical coordinates, and independent reverse application of both.
            other = header + "\n" + api_body + "\n"
            _require(before is not None and after is not None and api_body.startswith("@@ ")
                     and _edit_coordinates(other) == _edit_coordinates(raw)
                     and reconstruct_base_file_checked(after, other) == before.replace("\r\n", "\n"),
                     "File API and raw diff disagree")
    if change == "added":
        before = ""
    if change == "removed":
        after = ""
    if after is not None:
        restored = reconstruct_base_file_checked(after, raw)
        _require(restored is not None and (before is None or restored == before.replace("\r\n", "\n")),
                 "Diff does not match the captured source")
    if not api_patch and (before is None or after is None):
        return "partial"
    return "complete"


def load_snapshot(directory: str | Path) -> Snapshot:
    """Read a flat capture and reconcile its two metadata observations, file list, sources and raw diff."""
    try:
        root = Path(directory).absolute()
        _require(root.is_dir(), "Invalid snapshot directory")
        _require(not any(p.is_symlink() or p.is_junction() for p in (root, *root.parents)), "Linked snapshot directory")
        pr = _json(root, "pr.json")
        pages = (root / "github-pages.json").exists()
        historical = (root / "final-compare.json").exists()
        _require(not (historical and (pages or (root / "files.json").exists())), "Ambiguous historical snapshot")
        if pages:
            _require(not any((root / n).exists() for n in ("pr-verify.json", "compare.json")),
                     "Ambiguous snapshot provenance")
            identity = _page_identity(pr, _json(root, "github-pages.json"))
            compare = {}
        else:
            verify = _json(root, "pr-verify.json")
            compare = _json(root, "final-compare.json" if historical else "compare.json")
            identity = _identity(pr, compare)
            _require(identity == _identity(verify, compare), "PR changed during capture")
            for key in ("changed_files", "additions", "deletions"):
                _require(type(pr[key]) is int and type(verify[key]) is int and pr[key] == verify[key],
                         "PR counts changed during capture")
        if historical:
            compare = _json(root, "compare.json")
            pr, identity, entries = _earlier_version(root, pr, identity, compare)
        else:
            entries = _json(root, "files.json")
        contents, blobs = _sources(root, identity)
        files = _inventory(entries, pr, compare, identity, blobs)
        headers = {f"diff --git a/{f.get('previous_path', path)} b/{path}": path for path, f in files.items()}
        _require(len(headers) == len(files), "Ambiguous diff paths")
        api = {item["filename"]: item.get("patch") for item in entries}
        same_base = identity["base_sha"] == identity["merge_base_sha"]
        patches, warnings = {}, []
        if (root / "capture.json").exists():
            codes = _json(root, "capture.json")["warnings"]
            _require(isinstance(codes, list) and len(codes) <= len(CAPTURE_WARNINGS)
                     and all(isinstance(c, str) and c in CAPTURE_WARNINGS for c in codes),
                     "Unexpected capture warnings")
            warnings.extend(CAPTURE_WARNINGS[code] for code in codes)
        if historical:
            warnings.append("历史版本仅使用当时已有的提交说明和固定合并基点的比较结果，未采用最终 PR 描述。")
        if pages:
            warnings.append("使用 GitHub 页面复核描述和线性提交链。变更计数由文件清单及双侧原文交叉核验。")
            _require(all(type(pr[k]) is int for k in ("changed_files", "additions", "deletions")),
                     "Invalid PR counts")
            for path, item in files.items():
                _require(item["change"] == "modified" and ("base", path) in contents and ("head", path) in contents,
                         "Page verification requires both source versions for every modified path")
        diff = _read(root, "review.diff").decode("utf-8").replace("\r\n", "\n")
        for raw in re.split(r"(?m)(?=^diff --git )", diff):
            if not raw:
                continue
            path = headers.get(raw.partition("\n")[0])
            _require(path in files and files[path]["acquisition"] == "missing", "Unexpected or duplicate diff path")
            entry = files[path]
            acquisition = _verify_patch(raw, entry, api[path], contents, same_base)
            entry["acquisition"] = acquisition
            if acquisition == "complete":
                entry["patch_sha256"] = hashlib.sha256(raw.encode()).hexdigest()
                patches[path] = raw
        for path, entry in files.items():
            if historical:
                _require(entry["acquisition"] == "complete", "Incomplete historical comparison")
            if pages:
                _require(entry["acquisition"] == "complete" and api[path], "Page verification needs full patches")
            if entry["acquisition"] != "complete":
                warnings.append(f"{path}: diff {entry['acquisition']}")
            elif not api[path]:
                warnings.append(f"{path}: file API omitted patch, verified the raw diff against captured sources")
        return Snapshot(identity, pr["title"], pr["body"] or "", list(files.values()), patches, contents,
                        warnings, pr["changed_files"])
    except (OSError, UnicodeError, KeyError, AttributeError, IndexError, TypeError, RecursionError,
            UnidiffParseError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid or unreadable snapshot ({type(exc).__name__})") from exc
