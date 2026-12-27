"""Official DeepSeek endpoint. No provider fallback, repository settings, proxy or redirects."""

import asyncio
import json
import os
import re
import time
from contextvars import ContextVar
from pathlib import Path

import httpx

from pr_agent.reviewpilot.runtime import Meter, Stop, local_name

BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
MODELS = {DEFAULT_MODEL, "deepseek-v4-pro"}
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
# Request-local, numeric telemetry only. Never forward prompts, headers or response content.
call_observer = ContextVar("reviewpilot_call_observer", default=None)
request_stage = ContextVar("reviewpilot_request_stage", default=None)

# Budget includes tool schemas, all repeated messages and failed attempts.
PLAN_LIMITS = dict(model_calls=13, tool_calls=0, input_tokens=110000, output_tokens=17600, elapsed_ms=240000)
DISPUTE_LIMITS = dict(model_calls=1, tool_calls=12, input_tokens=24000, output_tokens=6144, elapsed_ms=120000)
MANUAL_LIMITS = dict(DISPUTE_LIMITS, output_tokens=12288, elapsed_ms=180000)
TASK_LIMITS = dict(model_calls=4, tool_calls=5, input_tokens=28000, output_tokens=1600, elapsed_ms=45000)
AGENT_LIMITS = dict(model_calls=10, tool_calls=12, input_tokens=65000, output_tokens=4000, elapsed_ms=120000)


def validate_model(model):
    if model not in MODELS:
        local_name(model)
    return model


def _key():
    """Read only the intended value. Never load arbitrary project variables into the process."""
    value = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not value:
        try:
            if ENV_FILE.is_symlink() or ENV_FILE.stat().st_size > 65536:
                raise Stop("missing_key")
            text = ENV_FILE.read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeError):
            raise Stop("missing_key") from None
        match = re.search(
            r"(?m)^[ \t]*(?:export[ \t]+)?DEEPSEEK_API_KEY[ \t]*=[ \t]*"
            r"""(['"]?)([a-zA-Z0-9_-]+)\1[ \t]*(?:#.*)?$""",
            text,
        )
        # An older installation may have one bare key before the newly added GITHUB_TOKEN line.
        legacy = re.findall(r"(?m)^(sk-[A-Za-z0-9_-]{20,})[ \t]*$", text)
        value = match[2] if match else legacy[0] if len(legacy) == 1 else ""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", value):
        raise Stop("missing_key")
    return value


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


async def chat(model, messages, meter: Meter, *, tools=None, output=384, reasoning=False, stage=None):
    """Tag the local call, including any experimental transport. Never send our stage to the provider."""
    stage = stage or ("arbitrate" if reasoning else "investigate" if tools else "plan")
    if stage not in {"arbitrate", "investigate", "plan"}:
        raise ValueError("Unknown inference stage")
    token = request_stage.set(stage)
    try:
        return await _chat(model, messages, meter, tools=tools, output=output, reasoning=reasoning)
    finally:
        request_stage.reset(token)


async def _chat(model, messages, meter: Meter, *, tools, output, reasoning):
    """Return only the assistant message. Stop with a safe code on provider or budget failure."""
    if model not in MODELS:
        raise Stop("model_error")
    key = _key()
    payload = dict(model=model, messages=messages, max_tokens=output, temperature=0, stream=False,
                   thinking={"type": "disabled"})
    if reasoning:
        payload.pop("temperature")
        payload.update(thinking={"type": "enabled"}, reasoning_effort="high")
    if tools:
        payload.update(tools=tools, tool_choice="auto")
    else:
        payload.update(response_format={"type": "json_object"})
    inputs = len(encode(payload).encode()) + 512
    meter.reserve(model_calls=1, input_tokens=inputs, output_tokens=output)
    actual = None
    observe = call_observer.get()
    stage = request_stage.get()
    if observe:
        observe(stage, None)
    started = time.monotonic()
    try:
        async with asyncio.timeout(meter.remaining()):
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=None) as client:
                response = await client.post(BASE_URL + "/chat/completions", json=payload,
                                             headers={"Authorization": "Bearer " + key})
                if response.status_code in (401, 402, 403, 404, 429):
                    raise Stop({401: "unauthorized", 402: "insufficient_balance", 403: "forbidden",
                                404: "model_not_found", 429: "rate_limited"}[response.status_code])
                result = response.raise_for_status().json()
        counts = result["usage"]["prompt_tokens"], result["usage"]["completion_tokens"]
        if not all(type(n) is int and n >= 0 for n in counts) or counts[0] == 0:
            raise Stop("model_error")
        actual = counts
        if counts[0] > inputs or counts[1] > output:
            raise Stop("budget")
        if meter.remaining() <= 0:
            raise Stop("timeout")
        choice = result["choices"][0]
        if choice["finish_reason"] == "length":
            raise Stop("budget")
        if choice["finish_reason"] not in {"stop", "tool_calls"} or not isinstance(choice["message"], dict):
            raise Stop("model_error")
        if result.get("model", model) != model:
            raise Stop("model_error")
        return {k: v for k, v in choice["message"].items() if k in {"role", "content", "tool_calls"}}
    except (TimeoutError, httpx.TimeoutException):
        raise Stop("timeout") from None
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        raise Stop("model_error") from None
    finally:
        meter.finish(reserved=(inputs, output), actual=actual)
        if observe:
            billed_in, billed_out = actual or (inputs, output)
            observe(stage, dict(stage=stage, model=model, input_tokens=billed_in, output_tokens=billed_out,
                                elapsed_ms=int((time.monotonic() - started) * 1000),
                                metering="reported" if actual else "estimated"))
