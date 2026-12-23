"""A single English PR comment. Never publish model prose or unverified line numbers."""

import ast
import os
import re
from urllib.parse import quote

from pr_agent.reviewpilot.comments import _code, build_comments
from pr_agent.reviewpilot.coverage import plan_coverage
from pr_agent.reviewpilot.evidence.dispute import _anchor
from pr_agent.reviewpilot.evidence.native import _changed_lines
from pr_agent.reviewpilot.evidence.tools import ReadOnlyTools

MARKER = "<!-- reviewpilot:review-plan -->"
GATE = {"ready": "🟢 Ready for review", "needs_context": "🟡 Needs context",
        "rework": "🔴 Changes requested", "unknown": "⚪ Incomplete review"}


def _verified(snapshot, path, side, number, text):
    args = dict(path=path, side=side, start_line=number, end_line=number)
    tools = ReadOnlyTools(snapshot)
    try:
        result = tools.verify(tools.call("read_file", args))
    except ValueError:
        return False
    return result["excerpt"] == text


def _link(snapshot, path, citation=None):
    """Re-read each target. A missing source always falls back to the filename."""
    if citation:
        path = citation["path"]
        anchor = citation["start_line"], citation["excerpt"].split("\n")[0]
    else:
        anchor = _anchor(snapshot, path, "head")
    if not anchor or not _verified(snapshot, path, "head", *anchor):
        return _code(path)
    number = anchor[0]
    url = f"https://github.com/{snapshot.identity['repo']}/blob/{snapshot.identity['head_sha']}/{quote(path)}"
    return f"[`{quote(path)}:{number}`]({url}#L{number})"


def _signature(snapshot, path, side):
    """Parse one short changed Python header without evaluating defaults or annotations."""
    anchor = _anchor(snapshot, path, side)
    if not anchor or len(anchor[1]) > 300 or not _verified(snapshot, path, side, *anchor):
        return None
    header = anchor[1].strip()
    if not header.startswith(("def ", "async def ")) or not header.endswith(":"):
        return None
    try:
        tree = ast.parse(header + " pass")
    except (SyntaxError, ValueError, RecursionError):
        return None
    if len(tree.body) != 1 or not isinstance(tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    node = tree.body[0]
    args = node.args
    params = [*args.posonlyargs, *args.args]
    return node.name, {p.arg: i < len(params) - len(args.defaults) for i, p in enumerate(params)}


def _new_requirement(snapshot, path):
    if not path.endswith(".py"):
        return ""
    old = _signature(snapshot, path, "merge_base")
    new = _signature(snapshot, path, "head")
    if old and new and old[0] == new[0]:
        for name, required in new[1].items():
            if required and old[1].get(name) is False:
                return f"`{new[0]}` now requires `{name}`. "
    return ""


def _request(snapshot, item, files):
    path = item["path"]
    if item["status"] == "resolved" and "inventory_proof" in item:
        return f"✓ {_code(path)} is no longer in the diff."
    if item["status"] == "resolved":
        cites = item["citations"]
        literal = item.get("contains", "")
        cite = next((c for c in cites if literal and literal in c["excerpt"]), cites[0])
        link = _link(snapshot, path, cite)
        label = "Added a test for" if item["kind"] == "add_test" else "Added"
        detail = _code(literal) if literal and literal in cite["excerpt"] else _code(path)
        if literal and literal == cite["excerpt"].strip():
            label = "Added"
        return f"✓ {link} — {label} {detail}."
    link = _link(snapshot, path)
    status = {"partial": "Partially addressed. ", "unresolved": "Still open. "}.get(item["status"], "")
    if item["kind"] == "remove_change":
        noun = "lockfile" if files.get(path, {}).get("role") == "lockfile" else "change"
        text = f"Could you move this {noun} to a separate PR?"
    elif item["kind"] == "change_text":
        text = f"Please add {_code(item['contains'])} here."
    else:
        signature = _new_requirement(snapshot, path)
        check = re.fullmatch(r"(?:self\.)?assert(True|False)\((.{1,220})\)", item.get("contains", ""))
        if signature:
            text = signature + "Could you keep the previous call working and cover it with a test?"
        elif check:
            expected, expression = check.groups()
            text = f"Please add a regression test that checks {_code(expression)} returns `{expected}`."
            # Prefer the return itself over an unrelated declaration in a multi-function patch.
            returns = [(n, t) for side, n, t in _changed_lines(snapshot, path)
                       if side == "head" and t.strip() == f"return {expected}"]
            if len(returns) == 1:
                n, t = returns[0]
                link = _link(snapshot, path, dict(path=path, start_line=n, excerpt=t))
        else:
            example = f" with {_code(item['contains'])}" if item.get("contains") else ""
            text = f"Could you add a regression test{example}?"
    return f"{link} — {status}{text}"


def _checks(plan, snapshot):
    files = {f["path"]: f for f in plan["files"]}
    requests = plan["iteration"]["requests"]
    shown = {item["path"] for item in requests}
    for item in requests[:5]:
        yield _request(snapshot, item, files)
    # Show additional conflicts even if the earlier requests have already been met.
    for item in build_comments(snapshot, plan)["items"]:
        if item["kind"] not in {"contract", "conflict"} and shown.intersection(item["paths"]):
            continue
        path = next((p for p in item["paths"] if _code(p) in item["en"]), item["paths"][0])
        yield item["en"].replace(_code(path), _link(snapshot, path), 1)
        shown.update(item["paths"])


def _download(snapshot, checksum):
    repo = snapshot.identity["repo"]
    head = snapshot.identity["head_sha"]
    run = os.getenv("GITHUB_RUN_ID", "")
    owner = os.getenv("GITHUB_REPOSITORY", "")
    if (os.getenv("GITHUB_SERVER_URL") == "https://github.com" and owner.lower() == repo.lower()
            and re.fullmatch("[0-9]{1,24}", run)):
        source = f"[this run](https://github.com/{repo}/actions/runs/{run})"
    else:
        source = f"[Actions](https://github.com/{repo}/actions)"
    return (
        "<details>\n<summary>Open this review in the local workbench</summary>\n\n"
        f"Download `reviewpilot-{head}` from {source} → **Artifacts**. "
        "Extract the whole archive, then run these commands from your ReviewPilot checkout "
        "with its virtual environment active. Replace `PATH` with the extracted folder.\n\n"
        "```sh\n"
        f"python -m pr_agent.reviewpilot.import_plan PATH/review-plan.json --sha256 {checksum}\n"
        "```\n\n"
        "Start the workbench (`start-reviewpilot.cmd` on Windows) or refresh it. "
        "Open [History](http://127.0.0.1:8765) and select this PR.\n\n</details>"
    )


def render(plan, snapshot, checksum, comparison=None):
    coverage = plan_coverage(plan)
    counts = coverage["counts"]
    iteration = plan["iteration"]
    head, old = iteration["head_sha"], iteration["previous_head_sha"]
    version = (f"`{old[:8]}` → " if old else "") + f"`{head[:8]}`"
    summary = [f"{coverage['total']} {'file' if coverage['total'] == 1 else 'files'}"]
    summary.extend(f"{counts[k]} {label}" for k, label in (("full", "read in full"), ("reused", "reused"),
                   ("sampled", "sampled"), ("folded", "folded"), ("uncovered", "not fully read")) if counts[k])
    exceptions = sum(len(g["exceptions"]) for g in plan["groups"])
    if exceptions:
        summary.append(f"{exceptions} {'outlier' if exceptions == 1 else 'outliers'}")
    gate = GATE[plan["review_gate"]]
    if plan["readiness"] == "ready" and iteration["changes"]["stale"]:
        gate = "🟡 Needs another look"
    lines = [MARKER, f"### ReviewPilot · {gate} · {version}", "", " · ".join(summary)]
    if comparison:
        change = comparison["saved_percent"]
        delta = f"{abs(change):.2f}% {'fewer' if change >= 0 else 'more'} tokens"
        lines.extend(["", f"**{comparison['incremental_tokens']:,}** incremental vs "
                      f"**{comparison['full_tokens']:,}** full on the same commit ({delta})."])
    requests = iteration["requests"]
    if requests:
        matched = sum(r["status"] == "resolved" for r in requests)
        lines.extend(["", f"**{matched}/{len(requests)} follow-ups matched**" if old else "**Follow-ups**"])
    checks = list(_checks(plan, snapshot))
    if checks:
        lines.extend(["", *["- " + text for text in checks[:5]]])
        if len(checks) > 5 or len(requests) > 5:
            lines.append("- More items in `review-plan.json`.")
    if old and iteration["changes"]["stale"]:
        lines.extend(["", "Recheck " + ", ".join(_code(p) for p in iteration["changes"]["stale"][:3]) + "."])
    if plan["review_gate"] == "ready" and not checks:
        tests = [f["path"] for f in plan["files"] if f["role"] == "test" and f["added"]]
        if tests:
            lines.extend(["", f"Tests updated in {_link(snapshot, tests[0])}."])
    lines.extend(["", _download(snapshot, checksum)])
    return "\n".join(lines) + "\n"
