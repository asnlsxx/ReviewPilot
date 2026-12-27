"""Select requests by evidence, then render the same local comments used by the workbench."""

import re
from urllib.parse import quote

from pr_agent.reviewpilot.comments import build_comments
from pr_agent.reviewpilot.coverage import plan_coverage


def _targets(plan):
    """Use only stable path and evidence keys. No model text enters the draft."""
    signals = {s["id"]: s for s in plan["signals"]}
    rows, workflows, covered = [], {}, set()

    def add(paths, ids):
        rows.append(dict(paths=list(paths), evidence_ids=list(ids)))
        covered.update(paths)

    for signal in signals.values():
        if signal["rule"] in {"merge_markers", "docs_contract", "packaging_artifacts"}:
            add(signal["paths"], [])
    for ev in plan["evidence"]:
        signal = signals[ev["signal_id"]]
        rule, paths = signal["rule"], signal["paths"][:3]
        if ev["stop_reason"] in {"budget", "policy_block"} or rule not in {
            "critical_config", "new_nested_lockfile", "test_claim"
        }:
            continue
        if ev["verdict"] == "supported" and ev["citations"]:
            if rule == "test_claim":
                continue
            cite = ev["citations"][0]
            if (rule == "critical_config" and cite["side"] == "head" and paths == [cite["path"]]
                    and paths[0].startswith(".github/workflows/")):
                action = re.fullmatch(r"\s*-?\s*uses:\s*([\w./-]+@[\w.-]+)\s*", cite["excerpt"])
                if action:
                    workflows.setdefault(action[1], {})[paths[0]] = ev["id"]
                    continue
            add(paths, [ev["id"]])
        else:
            add(paths, [])
    for batch in workflows.values():
        add(batch.keys(), batch.values())
    for f in plan["files"]:
        if f["scope"] == "possibly_unrelated" and f["path"] not in covered:
            add([f["path"]], [])
    return rows


def describe(plan, snapshot):
    coverage = plan_coverage(plan)
    counts = coverage["counts"]
    stats = " · ".join(f"{name} {counts[key]}" for key, name in (
        ("full", "精读"), ("reused", "复用"), ("sampled", "抽样"), ("folded", "折叠"), ("uncovered", "未完整覆盖")
    ) if counts[key])
    lines = [f"覆盖 {coverage['covered']}/{coverage['total']} 个文件" + (f" · {stats}" if stats else "")]
    core = next((f for f in plan["files"] if f["scope"] == "core" and f["method"] == "inspect"), None)
    if core:
        lines.append(f"先看 `{core['path']}`。{core['reason']}")
    for group in plan["groups"]:
        if group["samples"]:
            lines.append("抽查 " + "、".join(group["samples"]) + "。")
        if group["exceptions"]:
            lines.append("单独看 " + "、".join(group["exceptions"]) + "。")
    dispute = plan["routing"]["dispute"]
    if dispute.get("citations"):
        lines.append(dispute["observation"] + dispute["next_step"])
    evidence = {ev["id"]: ev for ev in plan["evidence"]}
    for alert in plan.get("alerts", []):
        if alert["code"] == "test_gap":
            lines.append(alert["message"])
    tests = {s["id"] for s in plan["signals"] if s["rule"] == "test_claim"}
    if any(ev["signal_id"] in tests and ev["verdict"] == "supported" for ev in evidence.values()):
        lines.append("已找到新增测试，未核实执行结果。")

    comments = build_comments(snapshot, dict(plan, draft=_targets(plan)))
    language = comments["language"]
    draft = []
    for row in comments["items"]:
        text = row[language]
        refs = row["evidence_ids"]
        if refs:
            cite = evidence[refs[0]]["citations"][0]
            loc = f"L{cite['start_line']}"
            if cite["end_line"] != cite["start_line"]:
                loc += f"-L{cite['end_line']}"
            repo = snapshot.identity["repo"]
            src = f"https://github.com/{repo}/blob/{cite['commit_sha']}/{quote(cite['path'])}#{loc}"
            text += f" [{'Source' if language == 'en' else '原文'} · {loc}]({src})"
        draft.append(dict(paths=row["paths"], evidence_ids=refs, text=text))
    return "\n".join(lines), draft
