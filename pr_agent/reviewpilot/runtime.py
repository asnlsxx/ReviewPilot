"""Shared budget accounting and the localhost-only client for archived Ollama runs."""

import asyncio
import json
import re
import time
from dataclasses import dataclass, field

import httpx

# Reserve conservatively using UTF-8 bytes for text and a margin for the chat template.
# Actual counts come from the provider. A failed request keeps its reservation.
CONTEXT = 6144
TASK_LIMITS = dict(model_calls=3, tool_calls=4, input_tokens=8000, output_tokens=1200, elapsed_ms=30000)
AGENT_LIMITS = dict(model_calls=6, tool_calls=10, input_tokens=18000, output_tokens=2400, elapsed_ms=90000)
PLAN_LIMITS = dict(model_calls=4, tool_calls=0, input_tokens=18000, output_tokens=1600, elapsed_ms=90000)


class Stop(Exception):
    """Bounded reason codes only, never pass raw model errors to artifacts."""


def degraded_run(plan, model_requested):
    """Report execution quality separately from the readiness of the proposed change."""
    return (plan["inventory"] != "complete" or (model_requested and plan["mode"] != "replay")
            or any(f["acquisition"] != "complete" or f.get("analysis") == "failed"
                   for f in plan.get("files", []))
            or (model_requested and any(a["code"] == "limited_coverage" for a in plan.get("alerts", [])))
            or plan.get("routing", {}).get("dispute", {}).get("stop_reason") not in (None, "complete"))


def local_name(model: str) -> str:
    if not re.fullmatch(r"ollama/[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}(?::[a-zA-Z0-9._-]{1,64})?", model):
        raise ValueError("Expected deepseek-flash, deepseek-v4-pro or ollama/<local-model>[:tag]")
    if "cloud" in model.lower():
        raise ValueError("Cloud models are disabled")
    return model.removeprefix("ollama/")


def usage() -> dict:
    return dict(model_calls=0, tool_calls=0, input_tokens=0, output_tokens=0, elapsed_ms=0, metering="not_run")


@dataclass
class Meter:
    limits: dict
    parent: "Meter | None" = None
    counters: dict = field(default_factory=usage)
    start: float = field(default_factory=time.monotonic)
    responses: int = 0
    valid_answers: int = 0

    def accept(self):
        self.valid_answers += 1
        if self.parent:
            self.parent.accept()

    def export(self):
        return {**self.counters, "elapsed_ms": int((time.monotonic() - self.start) * 1000)}

    def remaining(self):
        own = (self.limits["elapsed_ms"] - self.export()["elapsed_ms"]) / 1000
        return min(own, self.parent.remaining()) if self.parent else own

    def reserve(self, **cost):
        if self.remaining() <= 0:
            raise Stop("timeout")
        if any(self.counters[k] + n > self.limits[k] for k, n in cost.items()):
            raise Stop("budget")
        if self.parent:
            self.parent.reserve(**cost)
        for key, value in cost.items():
            self.counters[key] += value

    def finish(self, *, reserved, actual=None):
        if self.parent:
            self.parent.finish(reserved=reserved, actual=actual)
        if actual is None:
            self.counters["metering"] = "estimated"
            return
        self.responses += 1
        for key, value, initial in zip(("input_tokens", "output_tokens"), actual, reserved, strict=True):
            self.counters[key] += value - initial
        if self.counters["metering"] != "estimated":
            self.counters["metering"] = "reported"


def total_usage(*meters: Meter) -> dict:
    totals = usage()
    for m in meters:
        for key in totals.keys() - {"metering", "elapsed_ms"}:
            totals[key] += m.counters[key]
    totals["elapsed_ms"] = meters[0].export()["elapsed_ms"]
    totals["metering"] = max((m.counters["metering"] for m in meters),
                             key=("not_run", "reported", "estimated").index)
    return totals


async def choose(model: str, system: str, data: dict, options: dict[str, list[str]], meter: Meter) -> dict:
    """Constrain each generated field to pre-approved values. Never render free-form model output."""
    user = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    inputs = len(system.encode()) + len(user.encode()) + 256
    output = min(400, 64 + 32 * len(options))
    if inputs + output > CONTEXT:
        raise Stop("budget")
    payload = {
        "model": local_name(model),
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "format": {"type": "object", "required": list(options), "additionalProperties": False,
                   "properties": {k: {"type": "string", "enum": v} for k, v in options.items()}},
        "options": {"temperature": 0, "seed": 42, "num_ctx": CONTEXT, "num_predict": output},
        "keep_alive": "60s",
    }
    meter.reserve(model_calls=1, input_tokens=inputs, output_tokens=output)
    actual = None
    try:
        async with asyncio.timeout(meter.remaining()):
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=None) as client:
                response = await client.post("http://127.0.0.1:11434/api/chat", json=payload)
                result = response.raise_for_status().json()
        if not isinstance(result, dict):
            raise Stop("model_error")
        counts = (result.get("prompt_eval_count"), result.get("eval_count"))
        if not all(type(n) is int and n > 0 for n in counts):
            raise Stop("model_error")
        actual = counts
        if counts[0] > inputs or counts[1] > output:
            raise Stop("budget")
        if meter.remaining() <= 0:
            raise Stop("timeout")
        if result.get("done_reason") == "length" or result.get("done") is not True:
            raise Stop("model_error")
        answer = json.loads(result["message"]["content"])
        if not isinstance(answer, dict) or answer.keys() != options.keys():
            raise Stop("model_error")
        if any(answer[k] not in choices for k, choices in options.items()):
            raise Stop("model_error")
        meter.accept()
        return answer
    except TimeoutError as exc:
        raise Stop("timeout") from exc
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise Stop("model_error") from exc
    finally:
        meter.finish(reserved=(inputs, output), actual=actual)
