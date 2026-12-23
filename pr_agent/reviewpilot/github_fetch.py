"""Capture one public GitHub PR through bounded GETs. No checkout, provider dispatch or publication."""

import asyncio
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from pr_agent.reviewpilot.github_capture import Capture
from pr_agent.reviewpilot.preflight import LOCKS
from pr_agent.reviewpilot.snapshot import _identity, _sha, _unique, load_snapshot

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
MAX_FILES = 3000
DIFF_LIMIT = 8_000_000
JSON_LIMIT = 8_000_000
TOTAL_LIMIT = 56_000_000
SOURCE_BYTES = 1_500_000
SOURCE_TOTAL = 10_000_000
_REPO = r"[A-Za-z0-9_-]{1,100}/[A-Za-z0-9_.-]{1,100}"
_ERRORS = {
    "invalid_url": "请输入 https://github.com/owner/repo/pull/编号 格式的公开 PR 链接。",
    "invalid_token": "GITHUB_TOKEN 无效，请检查本地配置。",
    "private": "仅支持公开仓库的 PR。",
    "not_found": "GitHub 未找到该公开 PR。",
    "forbidden": "GitHub 拒绝访问。请确认公开可见性或令牌权限。",
    "rate_limited": "GitHub 已限流。请等待额度恢复或配置本地 GITHUB_TOKEN。",
    "redirect": "已拒绝重定向。请使用仓库当前的 GitHub PR 链接。",
    "inventory_limit": "变更清单过大，无法安全获取完整清单，已停止分析。",
    "too_large": "下载超过安全上限，未生成不完整清单。",
    "inconsistent_snapshot": "PR 版本、文件清单或补丁未通过一致性校验，请重新抓取。",
    "network": "GitHub 当前不可用，请稍后重试。",
    "timeout": "抓取 GitHub PR 超时，请稍后重试。",
    "storage": "无法写入可信快照目录，请检查本地权限。",
}


class GitHubFetchError(ValueError):
    def __init__(self, code, retry_after=None):
        self.code = code
        self.retry_after = retry_after
        super().__init__(_ERRORS[code])


@dataclass(frozen=True)
class FetchResult:
    directory: Path
    warnings: list[str]
    requests: int
    rate_remaining: int | None
    rate_reset: int | None


def parse_pr_url(url: str) -> tuple[str, int]:
    if isinstance(url, str) and len(url) <= 2048 and url.isascii() and all(" " < c < "\x7f" for c in url):
        try:
            parsed = urlsplit(url)
        except ValueError:
            raise GitHubFetchError("invalid_url") from None
        match = re.fullmatch(rf"/({_REPO})/pull/([1-9]\d{{0,11}})(?:/(?:files|commits|checks|changes))?/?",
                             parsed.path)
        if (parsed.scheme == "https" and parsed.netloc.lower() == "github.com" and match
                and match[1].split("/")[1] not in (".", "..") and "\\" not in url):
            return match[1], int(match[2])
    raise GitHubFetchError("invalid_url")


def _token():
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        try:
            if not ENV_FILE.is_symlink() and ENV_FILE.stat().st_size <= 65536:
                match = re.search(r"(?m)^[ \t]*(?:export[ \t]+)?GITHUB_TOKEN[ \t]*=[ \t]*"
                                  r"""(['"]?)([A-Za-z0-9_-]+)\1[ \t]*(?:#.*)?$""",
                                  ENV_FILE.read_text(encoding="utf-8-sig"))
                token = match[2] if match else ""
        except (OSError, UnicodeError):
            pass
    # Installation tokens can be stateless (JWT). Treat them as opaque
    # bearer credentials, keeping the header bounded and free of whitespace.
    if token and not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,4096}={0,2}", token):
        raise GitHubFetchError("invalid_token")
    return token


def _int_header(headers, name):
    value = headers.get(name, "")
    return int(value) if re.fullmatch("[0-9]{1,12}", value) else None


class _Downloads:
    def __init__(self, client):
        self.client = client
        self.token = _token()
        self.requests = self.received = 0
        self.source_rate_limited = False
        self.rate_remaining = self.rate_reset = None

    def _status(self, response, official, diff):
        status = response.status_code
        if official:
            self.rate_remaining = _int_header(response.headers, "x-ratelimit-remaining")
            self.rate_reset = _int_header(response.headers, "x-ratelimit-reset")
        if status == 200:
            return
        retry = _int_header(response.headers, "retry-after")
        if status == 429 or (status == 403 and (self.rate_remaining == 0 or retry is not None)):
            if not official:
                self.source_rate_limited = True
            if retry is None and self.rate_reset:
                retry = max(0, self.rate_reset - int(time.time()))
            raise GitHubFetchError("rate_limited", retry)
        if 300 <= status < 400:
            raise GitHubFetchError("redirect")
        if diff and status in (406, 413, 422):
            raise GitHubFetchError("too_large")
        raise GitHubFetchError({401: "invalid_token", 403: "forbidden", 404: "not_found",
                                413: "too_large"}.get(status, "network"))

    async def get(self, url, *, limit=JSON_LIMIT, diff=False):
        official = url.startswith(API + "/")
        if not official and not url.startswith(RAW + "/"):
            raise GitHubFetchError("invalid_url")
        headers = {"Accept-Encoding": "identity"}
        if official:
            headers["Accept"] = "application/vnd.github.diff" if diff else "application/vnd.github+json"
            if self.token:
                headers["Authorization"] = "Bearer " + self.token
        self.requests += 1
        body = bytearray()
        async with self.client.stream("GET", url, headers=headers) as response:
            self._status(response, official, diff)
            async for data in response.aiter_bytes(chunk_size=65536):
                self.received += len(data)
                if self.received > TOTAL_LIMIT:
                    raise GitHubFetchError("too_large")
                if len(body) + len(data) > limit:
                    if not diff:
                        raise GitHubFetchError("too_large")
                    body.extend(data[:limit - len(body)])
                    break
                body.extend(data)
        if self.token and self.token.encode() in body:
            raise GitHubFetchError("inconsistent_snapshot")
        return bytes(body)

    async def json(self, url):
        return json.loads(await self.get(url), object_pairs_hook=_unique)


def _public(pr, repo, number):
    base = pr["base"]["repo"]
    head = pr["head"].get("repo")
    if base["private"] is not False or (head is not None and head.get("private") is not False):
        raise GitHubFetchError("private")
    name = base["full_name"]
    if name.lower() != repo.lower() or not re.fullmatch(_REPO, name) or pr["number"] != number:
        raise GitHubFetchError("inconsistent_snapshot")
    if type(pr["changed_files"]) is not int or not 0 <= pr["changed_files"] <= MAX_FILES:
        raise GitHubFetchError("inventory_limit")
    if not isinstance(pr["title"], str) or not isinstance(pr["body"] or "", str):
        raise GitHubFetchError("inconsistent_snapshot")
    return name


async def _diff(download, url, warnings):
    try:
        data = await download.get(url, limit=DIFF_LIMIT, diff=True)
    except GitHubFetchError as exc:
        if exc.code != "too_large" or download.received > TOTAL_LIMIT:
            raise
        data = b""
    if len(data) >= DIFF_LIMIT:
        boundary = data.rfind(b"\ndiff --git ")
        data = data[:boundary + 1] if boundary >= 0 else b""
        warnings.add("diff_limit")
    if not data:
        warnings.add("diff_limit")
    return data


async def _sources(download, capture, folder):
    records, used = [], 0

    async def source(side, path):
        if download.source_rate_limited:
            return None
        commit = capture.identity[side + "_sha"]
        url = f"{RAW}/{capture.identity['repo']}/{commit}/{quote(path, safe='/')}"
        try:
            limit = 4_000_000 if path.rsplit("/", 1)[-1].lower() in LOCKS else SOURCE_BYTES
            data = await download.get(url, limit=limit)
        except (httpx.HTTPError, GitHubFetchError) as exc:
            reason = {"rate_limited": "source_rate_limited", "too_large": "source_limit"}
            capture.warnings.add(reason.get(getattr(exc, "code", None), "source_unavailable"))
            return None
        return side, path, commit, data

    # Bound both request concurrency and total source bytes. Keep deterministic priority order.
    try:
        async with asyncio.timeout(30):
            for offset in range(0, len(capture.selected), 4):
                chunk = capture.selected[offset:offset + 4]
                results = await asyncio.gather(*(source(*pair) for pair in chunk))
                for result in results:
                    if result is None:
                        continue
                    side, path, commit, data = result
                    if used + len(data) > SOURCE_TOTAL:
                        capture.warnings.add("source_limit")
                        return records
                    try:
                        blob = capture.add_source(side, path, data)
                    except ValueError:
                        capture.warnings.add("source_unavailable")
                        continue
                    used += len(data)
                    local = f"source-{len(records):03d}.txt"
                    (folder / local).write_bytes(data)
                    records.append(dict(side=side, path=path, local=local, commit_sha=commit, blob_sha=blob))
                if download.source_rate_limited:
                    break
    except TimeoutError:
        capture.warnings.add("source_limit")
    return records


def _save(folder, docs, capture):
    (folder / "review.diff").write_bytes(capture.verified_diff())
    docs["capture.json"] = {"warnings": sorted(capture.warnings)}
    for name, data in docs.items():
        (folder / name).write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    snap = load_snapshot(folder)
    manifest = [f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n" for f in sorted(folder.iterdir())]
    (folder / "sha256sums").write_text("".join(manifest), encoding="ascii", newline="\n")
    return snap


async def _capture(download, folder, repo, number):
    url = f"{API}/repos/{repo}/pulls/{number}"
    pr = await download.json(url)
    repo = _public(pr, repo, number)
    base, head = _sha(pr["base"]["sha"]), _sha(pr["head"]["sha"])
    entries = []
    for page in range(1, (pr["changed_files"] + 99) // 100 + 1):
        batch = await download.json(f"{url}/files?per_page=100&page={page}")
        if not isinstance(batch, list) or len(batch) != min(100, pr["changed_files"] - len(entries)):
            raise GitHubFetchError("inconsistent_snapshot")
        entries.extend(batch)
    compare = await download.json(f"{API}/repos/{repo}/compare/{base}...{head}?per_page=1")
    identity = _identity(pr, compare)
    # Only comparison metadata is used by the loader. Don't retain author details or duplicate patch text.
    compare = {"url": compare["url"], "base_commit": {"sha": base},
               "merge_base_commit": {"sha": identity["merge_base_sha"]},
               "files": [{k: v for k, v in f.items() if k != "patch"} for f in compare.get("files", [])]}
    warnings = set()
    raw = await _diff(download, url, warnings)
    capture = await asyncio.to_thread(Capture, pr, identity, compare, entries, raw, warnings)
    sources = await _sources(download, capture, folder)
    # Never trust the mutable GitHub PR URL or its pagination without a final observation.
    verify = await download.json(url + "?page=1")
    _public(verify, repo, number)
    if identity != _identity(verify, compare):
        raise GitHubFetchError("inconsistent_snapshot")
    docs = {"pr.json": pr, "pr-verify.json": verify, "compare.json": compare,
            "files.json": entries, "sources.json": sources}
    return await asyncio.to_thread(_save, folder, docs, capture)


async def fetch_public_pr(
    url: str, root: str | Path, *, transport: httpx.AsyncBaseTransport | None = None
) -> FetchResult:
    """Always acquire a fresh snapshot and publish a unique directory only after full validation."""
    repo, number = parse_pr_url(url)
    try:
        root = Path(root).absolute()
        if any(p.is_symlink() or p.is_junction() for p in (root, *root.parents)):
            raise GitHubFetchError("storage")
        root.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=root, prefix=".capture-") as temp:
            folder = Path(temp) / "snapshot"
            folder.mkdir()
            async with asyncio.timeout(95), httpx.AsyncClient(
                trust_env=False, follow_redirects=False, transport=transport, timeout=httpx.Timeout(15, connect=6),
                headers={"User-Agent": "ReviewPilot-public-snapshot"},
            ) as client:
                download = _Downloads(client)
                snapshot = await _capture(download, folder, repo, number)
            output = root / f"pr-{number}-{snapshot.identity['head_sha'][:12]}-{uuid.uuid4().hex[:12]}"
            folder.rename(output)
            return FetchResult(output, snapshot.warnings, download.requests,
                               download.rate_remaining, download.rate_reset)
    except GitHubFetchError:
        raise
    except (TimeoutError, httpx.TimeoutException):
        raise GitHubFetchError("timeout") from None
    except httpx.HTTPError:
        raise GitHubFetchError("network") from None
    except OSError:
        raise GitHubFetchError("storage") from None
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        raise GitHubFetchError("inconsistent_snapshot") from None
