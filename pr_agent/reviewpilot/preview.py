"""Serve the pinned patch and literal citation context, never an arbitrary filesystem path."""

from dataclasses import replace
from urllib.parse import quote

from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools, readable
from pr_agent.reviewpilot.preflight import _author_lines, _docs_promise, preflight
from pr_agent.reviewpilot.snapshot import load_snapshot
from pr_agent.reviewpilot.store import _check_input

MAX_PREVIEW = 1_500_000


def claim_excerpt(directory, plan, snapshot=None):
    """Quote only a reproducible docs-only claim. Never return a normalized or guessed sentence."""
    contracts = [s for s in plan["signals"] if s["rule"] == "docs_contract"]
    if len(contracts) != 1:
        return None
    try:
        snapshot = snapshot or load_snapshot(directory)
        _check_input(snapshot, plan)  # Includes title/body hash, revision identity and complete inventory.
        _, signals = preflight(snapshot)
        if contracts != [s for s in signals if s["rule"] == "docs_contract"]:
            return None
        # The engine gives title promises priority. Replay without the body so this endpoint need not
        # maintain a second copy of the title matcher or infer provenance from translated messages.
        _, title_signals = preflight(replace(snapshot, body=""))
        if any(s["rule"] == "docs_contract" for s in title_signals):
            return snapshot.title
        return next((line for line in _author_lines(snapshot.body)
                     if _docs_promise(line) and line in snapshot.body), None)
    except (ValueError, KeyError, TypeError, OSError):
        return None


def diff_preview(directory, plan, path):
    snapshot = load_snapshot(directory)
    files = _check_input(snapshot, plan)
    item = files.get(path)
    if not item or not readable(path) or not readable(item.get("previous_path", path)):
        raise KeyError("unknown_path")
    data = snapshot.patches.get(path, "").encode()
    return dict(path=path, diff=data[:MAX_PREVIEW].decode("utf-8", "ignore") or None,
                acquisition=item["acquisition"], truncated=len(data) > MAX_PREVIEW)


def source_preview(directory, plan, *, path, side, start_line, end_line, manual=()):
    args = dict(side=side, path=path, start_line=start_line, end_line=end_line)
    records = [*plan["evidence"], plan["routing"]["dispute"], *plan["iteration"]["requests"], *manual]
    matches = [c for row in records for c in row.get("citations", [])
               if all(c[k] == v for k, v in args.items())]
    if not matches:
        raise KeyError("unknown_citation")
    snapshot = load_snapshot(directory)
    _check_input(snapshot, plan)
    tools = ReadOnlyTools(snapshot)
    verified = tools.verify(tools.call("read_file", args))
    if any(cite.get(k) != v for cite in matches for k, v in verified.items() if k != "read_id"):
        raise ValueError("invalid_citation")
    lines = snapshot.contents[side, path].replace("\r\n", "\n").removesuffix("\n").split("\n")
    begin, end = max(1, start_line - 3), min(len(lines), end_line + 3)
    if sum(len(line) for line in lines[begin - 1:end]) > 32_768:
        begin, end = start_line, end_line
    sha = verified["commit_sha"]
    url = f"https://github.com/{snapshot.identity['repo']}/blob/{sha}/{quote(path)}#L{start_line}-L{end_line}"
    return dict(path=path, side=side, commit_sha=sha, start_line=begin, end_line=end,
                lines=lines[begin - 1:end], url=url)
