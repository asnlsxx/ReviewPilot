"""Explain readiness with observable reasons. No score threshold or automatic PR disposition."""

from collections import defaultdict


def calibrate(plan, *, active):
    alerts = []
    by_signal = {ev["signal_id"]: ev for ev in plan["evidence"]}
    files = plan["files"]

    def add(level, code, paths, message):
        alerts.append(dict(level=level, code=code, paths=list(paths), message=message))

    for signal in plan["signals"]:
        rule, paths = signal["rule"], signal["paths"]
        record = by_signal.get(signal["id"])
        level = "info"
        if rule in {"merge_markers", "docs_contract"}:
            level = "blocker"
        elif rule in {"new_nested_lockfile", "sensitive_path", "packaging_artifacts", "instruction_like_text"}:
            level = "check"
        elif record and record["verdict"] != "supported":
            level = "check"
        elif rule == "critical_config":
            # Exact source validation establishes what changed, not whether the runtime remains compatible.
            level = "check"
        elif rule == "independent_changes" and paths:
            level = "check"
        elif rule == "no_test_file" and sum(f["added"] + f["removed"] for f in files
                                          if f["role"] == "source" and f["method"] == "inspect") >= 20:
            level = "check"
        message = signal["observation"]
        if rule == "test_claim" and level == "info":
            message = "已定位新增测试代码，未核实执行结果。"
        add(level, rule, paths, message)

    declared = {p for a in alerts if a["code"] == "independent_changes" for p in a["paths"]}
    suspects = [f["path"] for f in files if f["scope"] == "possibly_unrelated" and f["path"] not in declared]
    if suspects:
        add("check", "scope_review", suspects, "请确认这些文件与本次范围的关系。")

    for group in plan["groups"]:
        if group["exceptions"]:
            add("info", "pattern_exception", group["exceptions"], "与重复模式有差别，请逐份核对。")
    dispute = plan["routing"]["dispute"]
    if dispute["status"] in {"check", "unverified"}:
        add("check", "dispute", dispute["paths"], "二次核对后仍需人工判断。" if dispute["status"] == "check"
            else "争议项未核实，保留人工核对。")

    excluded = set(plan["compression"]["reused"])
    unseen = [f["path"] for f in files if f["acquisition"] != "complete" or f["analysis"] == "failed"
              or (f["path"] not in excluded and f["method"] == "inspect"
                  and (f["analysis"] != "succeeded" or f["model_input"] != "full_diff"))]
    if unseen:
        add("check", "limited_coverage", unseen, "存在未读、截断或分析失败的必读项。")
    unclear = [f["path"] for f in files if f["scope"] == "unknown" and f["method"] == "inspect"]
    if unclear and active:
        add("check", "scope_unknown", unclear, "尚未确认这些变更与目标的关系。")

    # Coalesce equivalent alerts without changing the original evidence records or their paths.
    merged = defaultdict(list)
    for alert in alerts:
        merged[alert["level"], alert["code"], alert["message"]].extend(alert["paths"])
    plan["alerts"] = [dict(level=level, code=code, message=message, paths=list(dict.fromkeys(paths)))
                      for (level, code, message), paths in merged.items()]
    levels = {a["level"] for a in alerts}
    if "blocker" in levels:
        return "rework"
    if not active or not files or plan["inventory"] != "complete" or any(
        f["acquisition"] != "complete" or f["analysis"] == "failed" for f in files
    ):
        return "unknown"
    if "check" in levels:
        return "needs_context"
    if not any(f["method"] == "inspect" for f in files):
        return "unknown"
    return "ready"
