"""Groq (OpenAI-compatible chat completions): Echo's live model provider.

Free-tier limits are per model: requests and tokens per minute, plus daily caps. Per-minute throttling is waited out
(at most GROQ_MAX_THROTTLE_WAIT seconds, honouring Retry-After). A daily limit or an invalid key is raised at once, so
Ask can fall back to cached answers or sources and background jobs can pause and resume later.
"""

import json
import re
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

# Last known provider state, shown by /health/llm and the UI status line.
STATUS: dict[str, Any] = {"state": "unknown", "detail": "", "model": None, "at": None, "limits": {}}
_LOCK = threading.Lock()
# Per model: requests/tokens left in the current minute and when each window resets.
_BUCKETS: dict[str, dict[str, float]] = {}
DEFAULT_TPM = 6000


def _set_status(state: str, model: str | None = None, detail: str = "") -> None:
    with _LOCK:
        STATUS.update(state=state, model=model or STATUS.get("model"), detail=detail[:300],
                      at=datetime.now(timezone.utc).isoformat())


def status_snapshot() -> dict[str, Any]:
    with _LOCK:
        return {**STATUS, "limits": {key: dict(value) for key, value in STATUS["limits"].items()}}


def _duration(value: str | None) -> float | None:
    """Parse Groq durations such as "7.5s", "1m26.4s", "2h3m" or a plain number of seconds."""
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass
    total, found = 0.0, False
    for amount, unit in re.findall(r"([\d.]+)\s*(ms|h|m|s)", value):
        found = True
        total += float(amount) * {"ms": 0.001, "h": 3600, "m": 60, "s": 1}[unit]
    return total if found else None


def _remember_limits(model: str, headers: httpx.Headers) -> None:
    limits = {key[len("x-ratelimit-"):]: value for key, value in headers.items() if key.lower().startswith("x-ratelimit-")}
    if not limits:
        return
    with _LOCK:
        STATUS["limits"][model] = limits
        try:
            _BUCKETS[model] = {
                "token_limit": float(limits.get("limit-tokens", DEFAULT_TPM)),
                "token_remaining": float(limits.get("remaining-tokens", DEFAULT_TPM)),
                "token_reset_at": time.monotonic() + (_duration(limits.get("reset-tokens")) or 60),
                "request_limit": float(limits.get("limit-requests", 30)),
                "request_remaining": float(limits.get("remaining-requests", 30)),
                "request_reset_at": time.monotonic() + (_duration(limits.get("reset-requests")) or 60),
            }
        except ValueError:
            pass


def estimate_tokens(*texts: str) -> int:
    return int(sum(len(text) for text in texts) / 3.2) + 50


class GroqLimit(Exception):
    """Internal: a per-minute throttle that may be waited out."""


def chat_json(http: httpx.Client, api_key: str, model: str, system: str, prompt: str, schema: dict[str, Any],
              task: str, max_tokens: int, *, max_wait: float, error_type, retries: int = 2):
    """One structured completion. Returns (text, (input_tokens, output_tokens, cached_tokens))."""
    schema_text = json.dumps(schema, separators=(",", ":"))
    prompt_tokens = estimate_tokens(system, prompt, schema_text)
    tpm = _BUCKETS.get(model, {}).get("token_limit", DEFAULT_TPM)
    budget = int(tpm * 0.92) - prompt_tokens
    if budget < 400:
        raise error_type(413, detail=f"Request of about {prompt_tokens} tokens exceeds the {int(tpm)} tokens/minute limit")
    out_tokens = max(400, min(max_tokens, budget))
    name = re.sub(r"[^A-Za-z0-9_-]", "_", task)[:60] or "output"
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "temperature": 0,
        "max_completion_tokens": out_tokens,
        "response_format": {"type": "json_schema", "json_schema": {"name": name, "schema": schema, "strict": False}},
    }
    if "gpt-oss" in model:
        payload["reasoning_effort"] = "low"
    failures = throttles = 0
    waited_total = 0.0
    while True:
        _pace(model, prompt_tokens + out_tokens, max_wait, error_type)
        try:
            response = http.post("chat/completions", json=payload, headers={
                "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
        except httpx.TransportError as error:
            if failures >= retries:
                _set_status("offline", model, type(error).__name__)
                raise
            failures += 1
            time.sleep(min(2 ** failures, 8))
            continue
        _remember_limits(model, response.headers)
        if response.is_success:
            break
        message = _error_message(response)
        if response.status_code in {401, 403}:
            _set_status("invalid", model, "The GROQ_API_KEY was rejected")
            raise error_type(response.status_code, invalid_api_key=True, detail="The GROQ_API_KEY was rejected")
        if response.status_code == 429:
            wait = _duration(response.headers.get("retry-after"))
            if wait is None:
                wait = _duration(_try_again(message))
            if wait is None:
                wait = 10
            daily = bool(re.search(r"per day|\(TPD\)|\(RPD\)|daily quota|daily limit", message, re.I))
            if daily:
                _set_status("limit", model, message)
                error = error_type(429, detail=message)
                error.daily = True
                raise error
            if waited_total + wait > max_wait or throttles >= 6:
                _set_status("throttled", model, message or f"Per-minute limit; retry after {wait:g}s")
                raise error_type(429, throttled=True, detail=message or "Per-minute rate limit")
            throttles += 1
            waited = min(wait + 0.2, max_wait - waited_total)
            time.sleep(waited)
            waited_total += waited
            continue
        if response.status_code == 400 and payload["response_format"]["type"] == "json_schema" and (
                "json_schema" in message or "response_format" in message or "json_validate_failed" in message
                or "failed_generation" in response.text):
            # Schema mode unsupported or the output failed it: ask for JSON with the schema in the instructions.
            payload["response_format"] = {"type": "json_object"}
            payload["messages"][0]["content"] = (
                f"{system}\n\nReturn only one JSON object (no prose, no code fence) matching this JSON Schema:\n"
                f"{schema_text}")
            continue
        if response.status_code in {408, 500, 502, 503, 504} and failures < retries:
            failures += 1
            time.sleep(min(2 ** failures, 8))
            continue
        _set_status("error", model, message)
        raise error_type(response.status_code, detail=message)
    data = response.json()
    choice = (data.get("choices") or [{}])[0]
    text = ((choice.get("message") or {}).get("content") or "").strip()
    if not text:
        raise ValueError(f"{model} returned no JSON content")
    _set_status("live", model)
    usage = data.get("usage") or {}
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
    return text, (usage.get("prompt_tokens", 0) or 0, usage.get("completion_tokens", 0) or 0, cached)


def _pace(model: str, needed: float, max_wait: float, error_type) -> None:
    """Reserve current-window requests/tokens, waiting briefly when known limits would be exceeded."""
    wait = 0.0
    reason = ""
    with _LOCK:
        bucket = _BUCKETS.get(model)
        if not bucket:
            return
        now = time.monotonic()
        token_wait = max(0, bucket["token_reset_at"] - now) if bucket["token_remaining"] < needed else 0
        request_wait = max(0, bucket["request_reset_at"] - now) if bucket["request_remaining"] < 1 else 0
        wait = max(token_wait, request_wait)
        if token_wait:
            reason = f"tokens reset in {token_wait:.1f}s"
        if request_wait:
            reason = f"requests reset in {request_wait:.1f}s"
        if wait <= max_wait:
            if token_wait:
                bucket["token_remaining"] = bucket["token_limit"]
                bucket["token_reset_at"] = now + 60
            if request_wait:
                bucket["request_remaining"] = bucket["request_limit"]
                bucket["request_reset_at"] = now + 60
            bucket["token_remaining"] = max(0, bucket["token_remaining"] - needed)
            bucket["request_remaining"] = max(0, bucket["request_remaining"] - 1)
    if wait > max_wait:
        detail = f"Per-minute rate limit ({reason}; max wait {max_wait:.0f}s)"
        _set_status("throttled", model, detail)
        raise error_type(429, throttled=True, detail=detail)
    if wait:
        time.sleep(wait + 0.2)


def _error_message(response: httpx.Response) -> str:
    try:
        error = response.json().get("error", {})
        return str(error.get("message", "") if isinstance(error, dict) else error)[:500]
    except (ValueError, AttributeError):
        return response.text[:300]


def _try_again(message: str) -> str | None:
    match = re.search(r"try again in ([\dhms.]+)", message)
    return match.group(1) if match else None


def check(api_key: str | None, base_url: str, models: list[str], http: httpx.Client | None = None) -> dict:
    """Key validity and model availability from /models (free), plus the last seen rate-limit headers."""
    state = status_snapshot()
    result: dict[str, Any] = {"provider": "groq", "key": "missing", "models": {}, "limits": state["limits"],
                              "state": state["state"], "detail": state["detail"]}
    if not api_key:
        return result
    client = http or httpx.Client(base_url=base_url.rstrip("/") + "/", timeout=20)
    try:
        response = client.get("models", headers={"Authorization": f"Bearer {api_key}"})
    except httpx.HTTPError as error:
        result.update(key="unknown", state="offline", detail=type(error).__name__)
        return result
    if response.status_code in {401, 403}:
        _set_status("invalid", None, "The GROQ_API_KEY was rejected")
        result.update(key="invalid", state="invalid", detail="The GROQ_API_KEY was rejected")
        return result
    if not response.is_success:
        result.update(key="unknown", state="offline", detail=f"HTTP {response.status_code}")
        return result
    available = {row.get("id") for row in response.json().get("data", [])}
    result["key"] = "ok"
    result["models"] = {model: model in available for model in models}
    _remember_limits("models", response.headers)
    # A tiny JSON completion exposes the same rate-limit headers as production requests.
    # Keep these probes intentionally small; a quota error is still useful status information.
    for model in models:
        if model not in available:
            continue
        try:
            probe = client.post("chat/completions", headers={"Authorization": f"Bearer {api_key}"}, json={
                "model": model,
                "messages": [{"role": "system", "content": "Return JSON only."},
                             {"role": "user", "content": "Return exactly this JSON object: {\"ok\":true}."}],
                "max_completion_tokens": 128,
                "response_format": {"type": "json_object"},
                **({"reasoning_effort": "low"} if "gpt-oss" in model else {}),
            })
        except httpx.HTTPError as error:
            _set_status("offline", model, type(error).__name__)
            continue
        _remember_limits(model, probe.headers)
        if probe.status_code in {401, 403}:
            _set_status("invalid", model, "The GROQ_API_KEY was rejected")
            result.update(key="invalid", state="invalid", detail="The GROQ_API_KEY was rejected")
            break
        if probe.status_code == 429:
            message = _error_message(probe)
            daily = bool(re.search(r"per day|\(TPD\)|\(RPD\)|daily quota|daily limit", message, re.I))
            _set_status("limit" if daily else "throttled", model, "Daily limit reached" if daily else "Per-minute limit reached")
            result.update(state="limit" if daily else "throttled",
                          detail="Daily limit reached" if daily else "Per-minute limit reached")
            continue
        if probe.is_success:
            _set_status("live", model)
        else:
            _set_status("error", model, f"HTTP {probe.status_code}")
    result["limits"] = status_snapshot()["limits"]
    if result["state"] in {"unknown", "invalid", "offline"} and result["key"] == "ok":
        final = status_snapshot()
        result["state"], result["detail"] = final["state"], final["detail"]
    return result
