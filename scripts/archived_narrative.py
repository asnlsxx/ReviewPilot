"""Frozen pre-M4.6 renderer. Replay old reports byte-for-byte for offline audits only."""

import re


def _paths(paths):
    return "、".join(f"`{path}`" if "`" not in path else f"「{path}」" for path in paths)


def describe(plan):
    files, groups = plan["files"], plan["groups"]
    suspects = [f["path"] for f in files if f["scope"] == "possibly_unrelated"]
    core = [f for f in files if f["scope"] == "core" and f["method"] == "inspect"]
    folded = sum(f["method"] == "fold" for f in files)
    sampled = sum(f["method"] == "sample" for f in files)
    skipped = sum(f["model_input"] != "full_diff" for f in files)
    lines = [f"共 {len(files)} 个文件，折叠 {folded} 个，建议抽样 {sampled} 个。"
             f"模型未收到完整补丁的文件有 {skipped} 个。"]
    if core:
        lines.append(f"先看 {_paths([core[0]['path']])}。{core[0]['reason']}")
    if suspects:
        lines.append(f"另有 {len(suspects)} 个文件需确认交付范围，包括 {_paths(suspects[:3])}。")
    stats = plan.get("compression", {})
    if stats.get("reused"):
        lines.append(f"沿用上轮 {len(stats['reused'])} 份未变补丁的范围判断，本轮未重新发送。")
    if stats.get("representatives"):
        lines.append(f"规划前省去 {len(stats['representatives'])} 份重复补丁，"
                     f"共 {stats['repeated_diff_bytes_omitted']:,} 字节。")
    dispute = plan.get("routing", {}).get("dispute", {})
    if dispute.get("reason"):
        decision = {"check": "请人工确认", "informational": "仅供参考", "unverified": "结论未核实"}
        lines.append(f"Pro 复核 {_paths(dispute['paths'])}，{decision[dispute['status']]}。")
        if dispute.get("citations"):
            lines.extend([dispute["observation"], dispute["impact"], dispute["uncertainty"], dispute["next_step"]])
    for group in groups:
        if group["samples"]:
            lines.append(f"{group['topic']}代表文件为 {_paths(group['samples'])}。")
        if group["exceptions"]:
            lines.append(f"以下文件与批量模式有差异，需单独审阅：{_paths(group['exceptions'])}。")

    signals = {s["id"]: s for s in plan["signals"]}
    comments, covered, workflows = [], set(), {}
    for signal in signals.values():
        if signal["rule"] in {"merge_markers", "docs_contract", "packaging_artifacts"}:
            targets = signal["paths"]
            comments.append(dict(paths=targets, evidence_ids=[],
                                 text=f"请核对 {_paths(targets[:4])}。{signal['observation']}"))
            covered.update(targets)
    for ev in plan["evidence"]:
        signal = signals[ev["signal_id"]]
        if ev["stop_reason"] in {"budget", "policy_block"}:
            continue
        paths = signal["paths"][:3]
        label = _paths(paths) or "本次修改"
        verified = ev["verdict"] == "supported" and ev["citations"]
        if verified:
            cite = ev["citations"][0]
            location = f"L{cite['start_line']}"
            if cite["start_line"] != cite["end_line"]:
                location += f"–L{cite['end_line']}"
            ref = f"{_paths([cite['path']])}（{cite['side']} {cite['commit_sha'][:8]}，{location}）"
        if signal["rule"] == "new_nested_lockfile":
            covered.update(paths)
            finding = f"{ref}已明确列出该子目录为 workspace。" if verified else "尚未确认根工作区声明。"
            text = (f"这次新增了 {label}。{finding}请说明子目录独立保留锁文件的原因，"
                    "以及实际安装时使用哪个锁文件。若与主修复无关，能否单独提交？")
        elif signal["rule"] == "critical_config":
            if verified and cite["side"] == "head" and paths[0].startswith(".github/workflows/"):
                dependency = re.fullmatch(r"\s*-?\s*uses:\s*([\w./-]+@[\w.-]+)\s*", cite["excerpt"])
                if dependency:
                    workflows.setdefault(dependency[1], []).append((paths[0], ref, ev["id"]))
                    continue
            finding = f"已核对补丁和 {ref} 的原文。" if verified else "当前快照尚未核实具体配置行。"
            text = f"{label} 涉及关键配置。{finding}请说明这项变更与本次目标的关系，以及如何验证其影响。"
        elif signal["rule"] == "test_claim":
            if verified:
                lines.append(f"{ref}可定位新增测试代码，未核实执行结果。")
                continue
            scope = next((row for row in ev["trace"] if row["tool"] == "find_tests"
                          and row["args"]["side"] == "head"), None)
            if scope:
                lines.append(f"仅检索了提交快照内的 {scope['files_scanned']} 个文件，命中 {scope['hits']} 个测试路径。"
                             "无法确认测试执行情况。")
            if ev.get("test_claim_kind") == "executed":
                text = (f"关于 {label}，描述中提到了测试执行情况，但改动清单里未识别到测试文件新增行。"
                        "能否指出哪个既有用例覆盖了这次行为变化，或补一条修改前失败、修改后通过的回归测试？")
            else:
                text = f"关于 {label}，尚未核实新增测试用例的位置。请补充用例位置和执行结果，或附上 CI 记录。"
        else:
            continue
        comments.append(dict(paths=paths, evidence_ids=[ev["id"]] if verified else [], text=text))
    for dependency, rows in workflows.items():
        paths, refs, ids = zip(*rows, strict=True)
        text = (f"{'、'.join(refs)}的变更行使用了 `{dependency}`。"
                "请确认运行环境兼容该版本，并附上受影响工作流的验证结果。")
        comments.append(dict(paths=list(paths), evidence_ids=list(ids), text=text))
    extra = [path for path in suspects if path not in covered][:4]
    if extra:
        comments.append(dict(paths=extra, evidence_ids=[],
                             text=f"请说明 {_paths(extra)} 与本次主要修改是否需要一起交付，若可独立发布，建议拆分。"))
    return "\n".join(lines), comments
