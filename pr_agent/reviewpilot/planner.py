"""Map bounded input chunks to the original inventory. Never let a model invent a file."""

import json
import re

from pr_agent.algo.chunk_runner import run_chunk_batch
from pr_agent.algo.pr_processing import _pack_pr_multi_diffs
from pr_agent.config_loader import get_settings
from pr_agent.reviewpilot import deepseek
from pr_agent.reviewpilot.evidence.tools import readable
from pr_agent.reviewpilot.runtime import Meter, Stop, choose

SCOPES = {
    "core": "优先检查核心修改",
    "possibly_unrelated": "确认是否单独交付",
    "supporting": "核对配套修改",
    "unknown": "待确认范围",
}


class ByteBudget:
    """Conservative upper bound for the pinned local tokenizer, not a billed token count."""

    @staticmethod
    def count_tokens(text):
        return len(text.encode("utf-8"))


def _clip(text, size):
    return text.encode("utf-8")[:size].decode("utf-8", "ignore")


def _chunks(snapshot, files, *, cloud=False):
    # One compact JSON object per line. Preserve boundaries even for diff text containing fake file headers.
    rows = {}
    capacity = 16000 if cloud else 2800
    for n, item in enumerate(files):
        path = item["path"]
        if not readable(path) or not readable(item.get("previous_path", path)):
            continue
        patch = snapshot.patches.get(path, "")
        body = "" if item["method"] == "fold" else _clip(patch, 12000 if cloud else 1800)
        record = dict(id=f"f{n}", path=path, role=item["role"], change=item["change"], diff=body)
        line = json.dumps(record, separators=(",", ":"), ensure_ascii=False)
        if cloud and ByteBudget.count_tokens(line) > capacity:
            record["diff"] = _clip(body, 4400)
            line = json.dumps(record, separators=(",", ":"), ensure_ascii=False)
            if ByteBudget.count_tokens(line) > capacity:
                record["diff"] = _clip(body, 1800)
                line = json.dumps(record, separators=(",", ":"), ensure_ascii=False)
        if ByteBudget.count_tokens(line) > capacity:
            record["diff"] = ""
            line = json.dumps(record, separators=(",", ":"), ensure_ascii=False)
        if ByteBudget.count_tokens(line) <= capacity:
            rows[path] = {"patch": line, "tokens": ByteBudget.count_tokens(line)}
    # Pinned v0.51.0 packer. The coverage denominator remains snapshot.files, including skipped rows.
    packed = _pack_pr_multi_diffs(rows, ByteBudget(), 12 if cloud else 3, True, capacity, return_coverage=True)
    chunks = [[json.loads(line) for line in chunk.split("\n")] for chunk in packed.chunks]
    if cloud:
        # Keep the response size bounded even when every row is folded.
        return [rows[i:i + 12] for rows in chunks for i in range(0, len(rows), 12)][:12]
    return chunks


def _reason(reason, scope, patch):
    # A suggestion may mention a dotted identifier or inline symbol only if present in the visible patch.
    inline = re.findall(r"\x60([^\x60]+)\x60", reason)
    dotted = re.findall(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", reason)
    if (len(reason) > 180 or re.search(r"[\\/\x00-\x1f<>#@]|[Ll]\d+|\d+\s*行|line\s+\d+", reason)
            or reason.count(chr(96)) != 2 * len(inline)
            or any(symbol not in patch for symbol in inline + dotted)):
        return SCOPES[scope] + "。"
    return reason.replace(chr(96), "")


async def _cloud_plan(model, data, options, meter):
    messages = [{"role": "system", "content": get_settings().reviewpilot.scope_cloud},
                {"role": "user", "content": deepseek.encode(data)}]
    answer = await deepseek.chat(model, messages, meter, output=128 + 120 * len(options))
    try:
        result = json.loads(answer["content"])
        if not isinstance(result, dict) or result.keys() != options.keys():
            raise Stop("model_error")
        patches = {row["id"]: row["diff"] for row in data["files"]}
        for key, item in result.items():
            if not isinstance(item, dict) or set(item) != {"scope", "reason"} or item["scope"] not in options[key]:
                raise Stop("model_error")
            reason = item["reason"]
            if not isinstance(reason, str) or not reason.strip():
                raise Stop("model_error")
            # Narrative is guidance, never a source of references or draft assertions.
            item["reason"] = _reason(reason, item["scope"], patches[key])
        meter.accept()
        return result
    except (KeyError, TypeError, ValueError):
        raise Stop("model_error") from None


async def plan_scope(snapshot, files, model: str, meter: Meter, warnings: list[str], *, review_context=None):
    cloud = model in deepseek.MODELS
    chunks = _chunks(snapshot, files, cloud=cloud)
    index = {f["path"]: f for f in files}

    async def analyze(rows):
        data = dict(title=_clip(snapshot.title, 300), files=rows)
        if review_context and "description_delta" in review_context:
            data.update(review_context)
        else:
            data["description"] = _clip(snapshot.body, 2200 if cloud else 780)
            if review_context:
                data.update(review_context)
        options = {item["id"]: list(SCOPES) for item in rows}
        previous = meter.responses
        try:
            if cloud:
                result = await _cloud_plan(model, data, options, meter)
            else:
                result = await choose(model, get_settings().reviewpilot.plan, data, options, meter)
        finally:
            if meter.responses > previous:
                for row in rows:
                    path = row["path"]
                    item = index[path]
                    if not row["diff"]:
                        item["model_input"] = "metadata_only"
                    elif row["diff"] == snapshot.patches[path] and item["acquisition"] == "complete":
                        item["model_input"] = "full_diff"
                    else:
                        item["model_input"] = "partial_diff"
                    item["analysis"] = "failed"
        for row in rows:
            item = index[row["path"]]
            item["analysis"] = "succeeded"
            if item["scope"] == "possibly_unrelated":
                # An explicit separate task stays visible even when the model collapses it into supporting work.
                continue
            answer = result[row["id"]]
            item["scope"] = answer["scope"] if cloud else answer
            item["reason"] = answer["reason"] if cloud and row["diff"] else SCOPES[item["scope"]] + "。"
            if not row["diff"]:
                item["reason"] += "仅按元数据判断。"

    results = await run_chunk_batch(chunks, analyze, parallel=False)
    for i, error in enumerate(results):
        can_retry = meter.counters["model_calls"] < meter.limits["model_calls"]
        if isinstance(error, Stop) and str(error) == "model_error" and can_retry:
            # Recover only this chunk, respecting the original meter and timeout.
            error = (await run_chunk_batch([chunks[i]], analyze, parallel=False))[0]
        if isinstance(error, Stop):
            warnings.append(f"计划分块 {i + 1} 未完成：{error}")
        elif isinstance(error, Exception):
            raise error
    if any(f["model_input"] in {"none", "partial_diff"} for f in files):
        warnings.append("存在未送入模型或仅送入部分变更的文件。")


def groups_for(files):
    groups = []
    for scope, title in SCOPES.items():
        paths = [f["path"] for f in files if f["scope"] == scope]
        if paths:
            groups.append(dict(id=scope, topic=title, paths=paths, samples=[], exceptions=[]))
    return groups
