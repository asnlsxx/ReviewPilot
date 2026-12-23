"""No real network, inherited credentials, or downloaded repositories are used by these tests."""

import hashlib
import json

import httpx
import pytest

from pr_agent.reviewpilot import github_capture, github_fetch
from pr_agent.reviewpilot.github_fetch import GitHubFetchError, fetch_public_pr, parse_pr_url
from pr_agent.reviewpilot.snapshot import load_snapshot

URL = "https://github.com/Org/demo/pull/12"
API = "https://api.github.com/repos/Org/demo"
HEAD = "a" * 40
BASE = "b" * 40
TOKEN = "fake-non-secret-test-value"


def blob(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()


class Server:
    """GitHub-shaped immutable data with controllable pagination and failure cases."""

    def __init__(self):
        self.requests = []
        self.items = []
        self.blocks = []
        self.raw = {}
        self.headers = {"x-ratelimit-remaining": "34", "x-ratelimit-reset": "1893456789"}
        self.private = False
        self.moved = False
        self.diff_status = 200

    def change(self, path, before=b"old\n", after=b"new\n", *, binary=False, added=False):
        item = dict(filename=path, status="added" if added else "modified", sha=blob(after),
                    additions=0, deletions=0, changes=0)
        block = f"diff --git a/{path} b/{path}\n"
        if binary:
            block += f"Binary files a/{path} and b/{path} differ\n"
        else:
            if added:
                block += "new file mode 100644\n"
            old = "/dev/null" if added else f"a/{path}"
            patch = f"@@ -{'0,0' if added else '1'} +1 @@\n"
            if not added:
                patch += "-" + before.decode()
            patch += "+" + after.decode()
            block += f"--- {old}\n+++ b/{path}\n" + patch
            item.update(additions=1, deletions=int(not added), changes=1 + int(not added), patch=patch.rstrip("\n"))
        if not added:
            self.raw[BASE, path] = before
        self.raw[HEAD, path] = after
        self.items.append(item)
        self.blocks.append(block.encode())

    def serve(self, request):
        self.requests.append(request)
        assert request.method == "GET"
        host = request.url.host
        if host == "raw.githubusercontent.com":
            assert "authorization" not in request.headers
            _, _, _, revision, path = request.url.path.split("/", 4)
            body = self.raw.get((revision, path))
            return httpx.Response(200, content=body) if body is not None else httpx.Response(404)
        assert host == "api.github.com"
        if request.url.path.endswith("/files"):
            assert request.url.params["per_page"] == "100"
            start = (int(request.url.params["page"]) - 1) * 100
            data = self.items[start:start + 100]
        elif "/compare/" in request.url.path:
            assert request.url.path.endswith(f"/{BASE}...{HEAD}")
            data = dict(url=f"{API}/compare/{BASE}...{HEAD}", base_commit={"sha": BASE},
                        merge_base_commit={"sha": BASE}, files=self.items[:3])
        elif request.headers.get("accept") == "application/vnd.github.diff":
            return httpx.Response(self.diff_status, content=b"".join(self.blocks))
        else:
            sha = "c" * 40 if self.moved and request.url.query else HEAD
            repo = dict(full_name="Org/demo", private=self.private)
            data = dict(url=API + "/pulls/12", base=dict(repo=repo, sha=BASE), head=dict(repo=repo, sha=sha),
                        number=12, title="A change", body="", changed_files=len(self.items),
                        additions=sum(r["additions"] for r in self.items),
                        deletions=sum(r["deletions"] for r in self.items))
        return httpx.Response(200, json=data, headers=self.headers)


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(github_fetch, "ENV_FILE", tmp_path / "mock.env")
    return Server()


@pytest.mark.parametrize("url", [
    "https://github.com/a/b/pull/3", "https://github.com/a/b/pull/3/files?diff=split#x",
    "https://github.com/a/b/pull/3/commits/", "https://github.com/a/b/pull/3#issuecomment-44",
])
def test_url_normalization(url):
    assert parse_pr_url(url) == ("a/b", 3)


@pytest.mark.parametrize("url", [
    "http://github.com/a/b/pull/1", "https://github.com.evil.tld/a/b/pull/1",
    "https://username@github.com/a/b/pull/1", "https://github.com/a/../pull/1",
    "https://gitHub.com:443/a/b/pull/1", "https://github.com/a/b%2fother/pull/2",
    "https://github.com/a/b/pull/0", "https://github.com/a/b/issues/3", "https://[x",
    "https://github.com/a/b/pull/1\\x", "https://github.com/\na/b/pull/1", None,
])
def test_url_rejected_before_network(url):
    with pytest.raises(GitHubFetchError) as error:
        parse_pr_url(url)
    assert error.value.code == "invalid_url"


async def test_api_auth_is_host_bound_and_not_persisted(tmp_path, monkeypatch, server, caplog):
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    server.change("src/foo.py")
    server.change("tests/test_foo.py")
    server.change("client/package-lock.json", after=b"{}\n", added=True)
    server.raw[BASE, "package.json"] = b'{"workspaces":["client"]}\n'
    transport = httpx.MockTransport(server.serve)
    captured = await fetch_public_pr(URL + "/files?viewed=1", tmp_path, transport=transport)
    snap = load_snapshot(captured.directory)
    assert snap.contents["base", "package.json"].startswith("{")
    assert snap.contents["head", "client/package-lock.json"] == "{}\n"
    assert snap.contents["head", "tests/test_foo.py"] == "new\n"
    assert snap.contents["merge_base", "src/foo.py"] == "old\n"
    assert snap.expected_files == 3 and len(snap.patches) == 3
    assert captured.requests == len(server.requests) and captured.rate_remaining == 34
    assert captured.rate_reset == 1893456789
    assert all(req.headers.get("authorization") == "Bearer " + TOKEN for req in server.requests
               if req.url.host == "api.github.com")
    assert TOKEN not in caplog.text
    for file in captured.directory.iterdir():
        assert TOKEN.encode() not in file.read_bytes()
    again = await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(server.serve))
    assert again.directory != captured.directory
    assert load_snapshot(again.directory).identity == snap.identity


async def test_full_pagination_and_bounded_source_budget(tmp_path, server):
    for i in range(102):
        server.change(f"docs/page{i}.md")
    server.change("application.py")
    captured = await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(server.serve))
    snap = load_snapshot(captured.directory)
    pages = [req.url.params["page"] for req in server.requests if req.url.path.endswith("/files")]
    assert pages == ["1", "2"] and snap.expected_files == len(snap.patches) == 103
    assert captured.requests <= github_capture.SOURCE_LIMIT + 6


async def test_type_outlier_captures_closest_config_and_both_versions(tmp_path, server):
    for path in ("Alpha", "Beta", "Gamma"):
        server.change(f"ui/web/src/components/{path}.tsx")
    path = "ui/web/src/components/Theta.tsx"
    server.change(path, after=b"new\nextra\n")
    server.blocks[-1] = server.blocks[-1].replace(b"+1 @@", b"+1,2 @@").replace(b"\nextra", b"\n+extra")
    server.items[-1].update(additions=2, changes=3, patch="@@ -1 +1,2 @@\n-old\n+new\n+extra")
    server.raw[HEAD, "ui/web/tsconfig.json"] = b"{}\n"
    result = await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(server.serve))
    snap = load_snapshot(result.directory)
    assert snap.contents["head", "ui/web/tsconfig.json"] == "{}\n"
    assert snap.contents["head", path] == "new\nextra\n"
    assert snap.contents["merge_base", path] == "old\n"


async def test_binary_metadata_limit_and_sensitive_paths(tmp_path, server):
    server.change(".env", after=b"hidden-content-must-not-be-stored\n")
    server.change("asset.png", after=b"\0", binary=True)
    captured = await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(server.serve))
    snap = load_snapshot(captured.directory)
    assert [f["acquisition"] for f in snap.files] == ["missing", "binary"]
    assert not snap.patches and not snap.contents
    assert all(req.url.host == "api.github.com" for req in server.requests)
    for file in captured.directory.iterdir():
        assert b"hidden-content-must-not-be-stored" not in file.read_bytes()
    assert any("binary" in msg for msg in captured.warnings)


async def test_too_large_diff_recovers_verified_hunks_only(tmp_path, server):
    server.change("available.py")
    server.change("missing.py")
    del server.raw[BASE, "missing.py"]
    server.diff_status = 406
    result = await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(server.serve))
    snap = load_snapshot(result.directory)
    assert list(snap.patches) == ["available.py"]
    assert snap.files[1]["acquisition"] == "missing"
    assert any("独立还原" in msg for msg in snap.warnings)


async def test_truncated_response_drops_entire_last_file(tmp_path, monkeypatch, server):
    server.change("a.py")
    server.change("b.py")
    monkeypatch.setattr(github_fetch, "DIFF_LIMIT", len(server.blocks[0]) + 19)
    monkeypatch.setattr(github_capture, "SOURCE_LIMIT", 0)
    result = await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(server.serve))
    snap = load_snapshot(result.directory)
    assert list(snap.patches) == ["a.py"]
    assert not snap.contents and snap.files[1]["acquisition"] == "missing"
    assert any("Diff" in msg for msg in result.warnings)


async def test_file_patch_does_not_match_raw(tmp_path, server):
    server.change("mismatch.py")
    server.items[0]["patch"] = server.items[0]["patch"].replace("new", "fake")
    result = await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(server.serve))
    snap = load_snapshot(result.directory)
    assert not snap.patches and snap.files[0]["acquisition"] == "missing"
    assert any("隔离" in msg for msg in snap.warnings)


@pytest.mark.parametrize("status,code", [
    (401, "invalid_token"), (403, "forbidden"), (404, "not_found"),
    (302, "redirect"), (429, "rate_limited"), (503, "network"),
])
async def test_safe_http_errors_and_no_redirect(tmp_path, monkeypatch, status, code, server):
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    requests = []

    def fail(req):
        requests.append(req)
        headers = {"Location": "https://example.org/"}
        if status == 429:
            headers["retry-after"] = "99"
        return httpx.Response(status, headers=headers, text="sensitive " + TOKEN)

    with pytest.raises(GitHubFetchError) as error:
        await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(fail))
    assert error.value.code == code and TOKEN not in str(error.value)
    assert error.value.retry_after == (99 if status == 429 else None)
    assert len(requests) == 1 and not list(tmp_path.iterdir())


async def test_rate_limit_reset_header(tmp_path, server, monkeypatch):
    monkeypatch.setattr(github_fetch.time, "time", lambda: 900)
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "945"}
    transport = httpx.MockTransport(lambda req: httpx.Response(403, headers=headers))
    with pytest.raises(GitHubFetchError) as error:
        await fetch_public_pr(URL, tmp_path, transport=transport)
    assert error.value.code == "rate_limited" and error.value.retry_after == 45


@pytest.mark.parametrize("case", ["private", "moved", "duplicate", "short_page", "too_many", "bad_blob"])
async def test_no_snapshot_on_invalid_inventory(tmp_path, server, case):
    server.change("src/a.py")
    if case == "private":
        server.private = True
    if case == "moved":
        server.moved = True
    if case == "duplicate":
        server.change("src/a.py")
    if case == "bad_blob":
        server.items[0]["sha"] = "invalid"

    def modify(req):
        result = server.serve(req)
        if case == "short_page" and req.url.path.endswith("/files"):
            return httpx.Response(200, json=[])
        if case == "too_many":
            return httpx.Response(200, json=dict(result.json(), changed_files=3001))
        return result

    code = {"private": "private", "too_many": "inventory_limit"}.get(case, "inconsistent_snapshot")
    with pytest.raises(GitHubFetchError) as error:
        await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(modify))
    assert error.value.code == code and not list(tmp_path.iterdir())


async def test_only_safe_ingestion_warnings_are_loaded(tmp_path, server):
    server.change("one.py")
    result = await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(server.serve))
    (result.directory / "capture.json").write_text(json.dumps({"warnings": ["untrusted"]}))
    with pytest.raises(ValueError, match="Unexpected capture warnings"):
        load_snapshot(result.directory)


async def test_stale_blob_may_not_confirm_a_patch(tmp_path, server):
    server.change("src/module.py")
    server.raw[HEAD, "src/module.py"] = b"stale cached copy\n"
    result = await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(server.serve))
    snap = load_snapshot(result.directory)
    assert not snap.patches and snap.files[0]["acquisition"] == "missing"
    assert ("head", "src/module.py") not in snap.contents


async def test_optional_raw_rate_limit_preserves_verified_inventory(tmp_path, server):
    for n in range(7):
        server.change(f"src/module{n}.py", after=f"new_{n}\n".encode())
    raw = []

    def throttle(request):
        if request.url.host == "raw.githubusercontent.com":
            raw.append(request)
            return httpx.Response(429)
        return server.serve(request)

    result = await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(throttle))
    snap = load_snapshot(result.directory)
    assert len(snap.patches) == 7 and not snap.contents
    assert 1 <= len(raw) <= 4 and any("限流" in msg for msg in snap.warnings)


@pytest.mark.parametrize("network_error,code", [(httpx.ConnectTimeout, "timeout"), (httpx.ConnectError, "network")])
async def test_no_transport_error_leaks(tmp_path, server, network_error, code):
    def offline(request):
        raise network_error("transport failure " + TOKEN)

    with pytest.raises(GitHubFetchError) as error:
        await fetch_public_pr(URL, tmp_path, transport=httpx.MockTransport(offline))
    assert error.value.code == code and TOKEN not in str(error.value)


def test_read_only_designated_token(server, monkeypatch):
    github_fetch.ENV_FILE.write_text("sk-" + "x" * 32, encoding="utf-8")
    assert github_fetch._token() == ""
    github_fetch.ENV_FILE.write_text(f"export GITHUB_TOKEN='{TOKEN}' # local", encoding="utf-8-sig")
    assert github_fetch._token() == TOKEN
    monkeypatch.setenv("GITHUB_TOKEN", "env-token")
    assert github_fetch._token() == "env-token"
    jwt = "ghs_" + "42_header." + ("a" * 650) + ".signature"
    monkeypatch.setenv("GITHUB_TOKEN", jwt)
    assert github_fetch._token() == jwt
    for unsafe in ("a b", "x" * 4097, "a\rb", "a:b"):
        monkeypatch.setenv("GITHUB_TOKEN", unsafe)
        with pytest.raises(github_fetch.GitHubFetchError):
            github_fetch._token()
    monkeypatch.setenv("GITHUB_TOKEN", "bad\nheader")
    with pytest.raises(GitHubFetchError):
        github_fetch._token()
