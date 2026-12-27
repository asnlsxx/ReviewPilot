"""Select representative diffs before inference. Skipped peers never count as model reads."""

from collections import Counter

from pr_agent.reviewpilot.change_context import build_index
from pr_agent.reviewpilot.evidence.tools import readable
from pr_agent.reviewpilot.incremental import prepare
from pr_agent.reviewpilot.patterns import organize_patterns
from pr_agent.reviewpilot.planner import SCOPES, groups_for, plan_scope


def _overview(selected):
    # Keep role context on isolated test/doc chunks without copying the whole inventory or any old patches.
    sources = [f["path"] for f in selected if f["role"] == "source" and f["scope"] != "possibly_unrelated"
               and readable(f["path"]) and readable(f.get("previous_path", f["path"]))
               and len(f["path"].encode()) <= 100]
    return dict(role_counts=dict(Counter(f["role"] for f in selected)), source_examples=sources[:4])


async def plan_representatives(snapshot, files, model, meter, warnings, previous, engine, *, previous_iteration=None,
                               full_replan=False):
    hints = build_index(snapshot, files)
    preliminary = organize_patterns(snapshot, files, groups_for(files))
    index = {f["path"]: f for f in files}
    peers, priority = {}, {}
    for group in preliminary:
        for path in group["exceptions"]:
            priority[path] = 0
        for path in group["samples"]:
            priority[path] = 1
        for path in group["paths"]:
            if index[path]["method"] == "sample":
                peers[path] = group["samples"][0]

    selected, context, incremental = prepare(snapshot, files, model, engine, previous, previous_iteration, peers,
                                              full_replan=full_replan, hints=hints)
    for path, hint in hints.items():
        if "signatures" in hint or "dependencies" in hint:
            priority[path] = -2
        elif "operator" in hint and "test" in path.lower() and any(
                name in snapshot.patches.get(path, "") for name in ("__add__", "__radd__", "test_add", "test_concat")):
            priority[path] = -1
        elif "operator" in hint or "shared_output" in hint:
            priority.setdefault(path, 1)
    reused = list(incremental["origins"])
    selected.sort(key=lambda f: priority.get(f["path"], 2 if f["method"] == "inspect" else 3))
    if selected:
        if len(selected) > 12:
            context = {**(context or {}), "review_overview": _overview(selected)}
        await plan_scope(snapshot, selected, model, meter, warnings, review_context=context, hints=hints)
        incremental["submitted_files"] = [f["path"] for f in selected if f["model_input"] != "none"]
        missing = sum(p not in incremental["submitted_files"] and p not in reused and p not in peers for p in hints)
        omitted = sum(h.get("omitted", 0) + h.get("dependencies", {}).get("omitted", 0) for h in hints.values())
        if missing or omitted:
            warnings.append(f"变更索引有 {missing} 个文件未送审，另有 {omitted} 条未展开，需对照原始补丁。")
    if incremental["invalidated"]:
        warnings.append("部分未改文件缺少可靠的历史意见或目标已变化，保留当前规则并提示确认。")
    if incremental["context_truncated"] and selected:
        warnings.append("描述差量或待核验清单过长或含受限内容，仅发送了部分上下文。")

    for path, representative in peers.items():
        lead = index[representative]
        if lead["scope"] in {"core", "supporting"} and (
            lead["model_input"] == "full_diff" and lead["analysis"] == "succeeded" or representative in reused
        ):
            index[path].update(scope=lead["scope"], reason="同模式改写。模型未单独读取，请人工确认抽样。")
        else:
            index[path].update(reason="代表文件未充分核实，请单独审阅。")

    # Keep outliers attached even when the model flags them as independent work.
    patterns = [group for group in preliminary if group["samples"]]
    grouped = {path for group in patterns for path in group["paths"]}
    groups = groups_for([f for f in files if f["path"] not in grouped])
    for group in patterns:
        lead = index[group["samples"][0]]
        group["topic"] = group["topic"].replace(SCOPES["unknown"], SCOPES[lead["scope"]], 1)
        if any(p in peers for p in group["paths"]) and (
            lead["scope"] not in {"core", "supporting"}
            or lead["path"] not in reused and (lead["analysis"] != "succeeded" or lead["model_input"] != "full_diff")
        ):
            for path in group["paths"]:
                index[path]["method"] = "inspect"
            group["topic"] = "代表项未充分核实，逐份检查。"
        groups.append(group)
    groups.sort(key=lambda g: min(list(SCOPES).index(index[p]["scope"]) for p in g["paths"]))
    return groups, {
        "representatives": peers, "reused": reused, "incremental": incremental, "change_index": hints,
        "total_diff_bytes": sum(len(raw.encode()) for raw in snapshot.patches.values()),
        "repeated_diff_bytes_omitted": sum(len(snapshot.patches[p].encode()) for p in peers),
    }
