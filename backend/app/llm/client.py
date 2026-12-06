"""Structured model output (Groq by default), disk caching and workspace usage logging.

Every successful response is cached on disk keyed by sha256(provider + model + system + prompt + schema), so re-runs
and live demos make no API calls. Gemini calls are paced per model and 429s wait for the delay the API asks for.
"""

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from collections.abc import Callable
from typing import Any

import httpx
from jsonschema import ValidationError as JsonSchemaValidationError, validate as validate_json
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import LLMUsage


class LLMProviderError(Exception):
    def __init__(self, status_code: int, *, invalid_api_key: bool = False, daily: bool = False,
                 throttled: bool = False, detail: str = ""):
        self.status_code = status_code
        self.invalid_api_key = invalid_api_key
        self.daily = daily
        self.throttled = throttled
        self.detail = detail[:300]
        super().__init__(f"Model provider request failed with HTTP {status_code}")


def retry_delay(response: httpx.Response) -> float | None:
    """Seconds a Gemini 429 asks us to wait (RetryInfo), if stated."""
    try:
        details = response.json().get("error", {}).get("details", []) or []
    except (ValueError, AttributeError):
        return None
    for item in details:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("RetryInfo"):
            match = re.fullmatch(r"([\d.]+)s", str(item.get("retryDelay", "")))
            if match:
                return float(match.group(1))
    return None


class RateLimiter:
    """Spaces calls to one model at least 60 / requests_per_minute seconds apart."""

    def __init__(self, requests_per_minute: float) -> None:
        self.interval = 60 / requests_per_minute if requests_per_minute and requests_per_minute > 0 else 0
        self.next_slot: dict[str, float] = {}
        self.lock = threading.Lock()

    def wait(self, model: str) -> None:
        if not self.interval:
            return
        with self.lock:
            now = time.monotonic()
            slot = max(now, self.next_slot.get(model, now))
            self.next_slot[model] = slot + self.interval
        if slot > now:
            time.sleep(slot - now)


_LIMITERS: dict[float, RateLimiter] = {}
# Models whose daily quota ran out in this process; requests move to the next fallback model.
_EXHAUSTED: set[str] = set()
# Per-request record of which model served each structured call, so callers can report it and evict weak results.
_TRACE = threading.local()


class LLMClient:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        settings: Settings | None = None,
        http_client: httpx.Client | None = None,
        retries: int = 2,
    ) -> None:
        self.settings = settings or get_settings()
        self.session_factory = session_factory
        self.retries = retries
        self.provider = self.settings.provider
        base_url = {"groq": self.settings.groq_base_url, "gemini": self.settings.gemini_base_url,
                    "xai": self.settings.xai_base_url}[self.provider]
        self.http = http_client or httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            timeout=httpx.Timeout(180.0, connect=20.0),
        )
        rpm = float(getattr(self.settings, "gemini_requests_per_minute", 0) or 0) if self.provider == "gemini" else 0
        self.limiter = _LIMITERS.setdefault(rpm, RateLimiter(rpm))

    def _cache_path(self, model: str, system: str, prompt: str, schema: dict[str, Any]) -> Path | None:
        directory = getattr(self.settings, "llm_cache_dir", "off")
        if not directory or directory == "off":
            return None
        key = hashlib.sha256("\0".join([self.provider, model, system, prompt,
                                         json.dumps(schema, sort_keys=True)]).encode("utf-8")).hexdigest()
        return Path(directory) / f"{key}.json"

    def structured(
        self,
        *,
        workspace_id: str,
        task: str,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        model: str | None = None,
        max_tokens: int = 2048,
    ) -> dict[str, Any]:
        api_key = self.settings.llm_api_key
        fast_tasks = {"rewrite_ask", "expand_ask_search", "verify_answer"}
        selected_model = model or (self.settings.fast_model if task in fast_tasks else self.settings.extraction_model)
        system_text = f"Workspace scope: {workspace_id}\n{system}"

        def cached(model_name: str) -> dict | None:
            path = self._cache_path(model_name, system_text, prompt, schema)
            if path is not None and path.is_file():
                try:
                    return json.loads(path.read_text(encoding="utf-8"))
                except ValueError:
                    return None
            return None

        hit = cached(selected_model)
        if hit is not None:
            self._record(task, selected_model, selected_model, None)
            return hit
        if not api_key:
            if self.provider == "groq":
                from app.llm.groq import _set_status

                _set_status("offline", selected_model, "GROQ_API_KEY is not configured")
            raise RuntimeError(f"An API key for {self.settings.provider_label} is required for model calls")
        served = selected_model
        if self.provider == "groq":
            from app.llm.groq import chat_json

            text, usage = chat_json(
                self.http, api_key, selected_model, system_text, prompt, schema, task, max_tokens,
                max_wait=float(self.settings.groq_max_throttle_wait), error_type=LLMProviderError,
                retries=self.retries,
            )
        elif self.provider == "gemini":
            text, usage, served = self._gemini_with_fallback(api_key, selected_model, system_text, prompt, schema,
                                                             max_tokens, cached)
            if text is None:  # a fallback model's cached answer, used only while the configured model is unavailable
                hit = cached(served)
                self._record(task, selected_model, served, None)
                return hit
        else:
            text, usage = self._xai(api_key, selected_model, system_text, prompt, schema, task, max_tokens)
        try:
            result = _first_json(text)
            if self.provider == "groq":
                validate_json(instance=result, schema=schema)
        except (ValueError, JsonSchemaValidationError) as first_error:
            if self.provider != "groq":
                raise
            from app.llm.groq import chat_json

            repair_system = (f"{system_text}\n\nThe previous response failed JSON parsing or schema validation. "
                            f"Correct it once. Return exactly one JSON object matching this schema, with no prose:\n"
                            f"{json.dumps(schema, separators=(',', ':'))}")
            repair_prompt = json.dumps({"task": task, "requested_input": prompt, "validation_error": str(first_error),
                                        "invalid_response": text}, ensure_ascii=False)
            text, repair_usage = chat_json(
                self.http, api_key, selected_model, repair_system, repair_prompt, schema, f"{task}_repair",
                max_tokens, max_wait=float(self.settings.groq_max_throttle_wait), error_type=LLMProviderError,
                retries=self.retries,
            )
            usage = tuple((usage or (0, 0, 0))[i] + (repair_usage or (0, 0, 0))[i] for i in range(3))
            result = _first_json(text)
            validate_json(instance=result, schema=schema)
        if not isinstance(result, dict):
            raise ValueError("The model returned JSON that was not an object")
        # The cache key names the model that actually answered: a fallback answer never stands in for the main model.
        cache_path = self._cache_path(served, system_text, prompt, schema)
        if usage is not None:
            input_tokens, output_tokens, cache_read = usage
            with self.session_factory() as session:
                session.add(LLMUsage(
                    workspace_id=workspace_id,
                    task=task,
                    model=served,
                    input_tokens=max(0, input_tokens - cache_read),
                    output_tokens=output_tokens,
                    cache_read=cache_read,
                    cache_write=0,
                    cost_usd=None,
                ))
                session.commit()
        # A model-generated decline is not a successful answer and must be regenerated when quota returns.
        cache_decline = task == "draft_answer" and isinstance(result.get("claims"), list) and not result["claims"]
        if cache_path is not None and not cache_decline:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            temp = cache_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            temp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            os.replace(temp, cache_path)
        self._record(task, selected_model, served, cache_path if not cache_decline else None, live=True, usage=usage)
        return result

    @staticmethod
    def start_trace() -> None:
        """Begin recording the model behind each structured call made by this thread (e.g. for one Ask request)."""
        _TRACE.calls = []

    @staticmethod
    def trace() -> list[dict]:
        """The calls recorded since start_trace(); recording stops here."""
        calls = getattr(_TRACE, "calls", None) or []
        _TRACE.calls = None
        return list(calls)

    @staticmethod
    def _record(task: str, configured: str, served: str, written: Path | None, *, live: bool = False,
                usage: tuple[int, int, int] | None = None) -> None:
        calls = getattr(_TRACE, "calls", None)
        if calls is not None:
            calls.append({"task": task, "configured": configured, "served": served,
                          "fallback": served != configured, "live": live,
                          "input_tokens": max(0, (usage or (0, 0, 0))[0] - (usage or (0, 0, 0))[2]),
                          "output_tokens": (usage or (0, 0, 0))[1],
                          "path": str(written) if written else None})

    @staticmethod
    def forget_fallback_results(calls: list[dict]) -> int:
        """Drop cache entries a fallback model wrote, so the question is asked again when a better model is back."""
        removed = 0
        for call in calls:
            if call["fallback"] and call["path"]:
                Path(call["path"]).unlink(missing_ok=True)
                removed += 1
        return removed

    @staticmethod
    def forget_results(calls: list[dict]) -> int:
        """Remove intermediate model outputs when Ask declines; only verified answers remain reusable."""
        removed = 0
        for call in calls:
            if call.get("path"):
                Path(call["path"]).unlink(missing_ok=True)
                removed += 1
        return removed

    def _gemini_with_fallback(self, api_key, model, system, prompt, schema, max_tokens, cached=None):
        """Try the configured model, then GEMINI_FALLBACK_MODELS when a model's daily quota is exhausted.

        Returns (text, usage, served_model). Before calling a fallback model, its own cached answer is reused; then
        text is None and the caller reads that cache entry."""
        fallbacks = [item.strip() for item in str(getattr(self.settings, "gemini_fallback_models", "") or "").split(",")
                     if item.strip()]
        chain = [item for item in dict.fromkeys([model, *fallbacks]) if item not in _EXHAUSTED] or [model]
        last_error = None
        for candidate in chain:
            if candidate != model and cached is not None and cached(candidate) is not None:
                return None, None, candidate
            try:
                text, usage = self._gemini(api_key, candidate, system, prompt, schema, max_tokens)
                return text, usage, candidate
            except LLMProviderError as error:
                if error.status_code not in {404, 429, 503}:
                    raise
                _EXHAUSTED.add(candidate)
                last_error = error
        raise last_error

    def _gemini(self, api_key, model, system, prompt, schema, max_tokens):
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": schema,
                                 "maxOutputTokens": max(max_tokens, 1024) * 2, "temperature": 0},
        }
        max_wait = float(getattr(self.settings, "gemini_max_retry_wait", 90))
        failures = limited = 0
        while True:
            self.limiter.wait(model)
            try:
                response = self.http.post(f"models/{model}:generateContent", json=payload,
                                          headers={"x-goog-api-key": api_key, "Content-Type": "application/json"})
            except httpx.TransportError:
                if failures >= self.retries:
                    raise
                failures += 1
                time.sleep(min(2 ** failures, 8))
                continue
            if response.is_success:
                break
            if response.status_code == 429:
                delay = retry_delay(response)
                delay = min(2 ** limited * 5, 60) if delay is None else delay
                if delay > max_wait or limited >= 12:
                    try:
                        detail = str(response.json().get("error", {}).get("message", ""))
                    except (ValueError, AttributeError):
                        detail = ""
                    raise LLMProviderError(429, detail=f"retry in {delay:.0f}s: {detail}")
                limited += 1
                time.sleep(delay + 1)
                continue
            # Overloaded models (503) usually recover within a minute: retry longer than other errors.
            if response.status_code in {408, 500, 502, 503, 504} and failures < (6 if response.status_code == 503 else self.retries):
                failures += 1
                time.sleep(min(2 ** failures, 30))
                continue
            # Some models (e.g. Gemma) cannot serve a large response schema. Ask for plain JSON instead, with the
            # schema in the instructions; the caller still validates the result against its model.
            if (response.status_code == 400 and "too many states" in response.text
                    and "responseJsonSchema" in payload["generationConfig"]):
                payload["generationConfig"].pop("responseJsonSchema")
                payload["systemInstruction"]["parts"][0]["text"] = (
                    f"{system}\n\nReturn only one JSON object (no prose, no code fence) that matches this JSON "
                    f"Schema:\n{json.dumps(schema, separators=(',', ':'))}")
                continue
            invalid = response.status_code in {400, 401, 403} and "api key" in response.text.lower()
            raise LLMProviderError(response.status_code, invalid_api_key=invalid)
        data = response.json()
        parts = [part.get("text", "") for candidate in data.get("candidates", [])[:1]
                 for part in (candidate.get("content") or {}).get("parts", []) if not part.get("thought")]
        text = "".join(parts).strip()
        if not text:
            raise ValueError(f"{model} returned no structured output")
        usage = data.get("usageMetadata")
        if not isinstance(usage, dict):
            return text, None
        return text, (usage.get("promptTokenCount", 0) or 0,
                      (usage.get("candidatesTokenCount", 0) or 0) + (usage.get("thoughtsTokenCount", 0) or 0),
                      usage.get("cachedContentTokenCount", 0) or 0)

    def _xai(self, api_key, model, system, prompt, schema, task, max_tokens):
        payload = {
            "model": model,
            "input": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "text": {"format": {"type": "json_schema", "name": task, "schema": schema}},
            "max_output_tokens": max_tokens,
            "store": False,
        }
        for attempt in range(self.retries + 1):
            try:
                response = self.http.post("responses", json=payload, headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                })
            except httpx.TransportError:
                if attempt == self.retries:
                    raise
            else:
                if response.is_success:
                    break
                # A 429 may reflect quota exhaustion; immediate retries do not help.
                if response.status_code not in {408, 500, 502, 503, 504} or attempt == self.retries:
                    invalid_api_key = False
                    if response.status_code == 400:
                        try:
                            provider_error = response.json().get("error", "")
                            message = provider_error if isinstance(provider_error, str) else provider_error.get("message", "")
                            invalid_api_key = "incorrect api key" in message.lower()
                        except (ValueError, AttributeError):
                            pass
                    raise LLMProviderError(response.status_code, invalid_api_key=invalid_api_key)
            time.sleep(min(2**attempt, 4))
        else:
            raise AssertionError("No xAI request attempted")

        data = response.json()
        if not isinstance(data, dict) or data.get("status") != "completed":
            raise ValueError("xAI did not complete the structured response")
        content = [part.get("text") for item in data.get("output", []) if item.get("type") == "message"
                   for part in item.get("content", []) if part.get("type") == "output_text"]
        if len(content) != 1 or not isinstance(content[0], str):
            raise ValueError("xAI returned no structured JSON text")
        usage = data.get("usage")
        if not isinstance(usage, dict):
            return content[0], None
        input_tokens = usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0
        output_tokens = usage.get("output_tokens", usage.get("completion_tokens", 0)) or 0
        details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
        return content[0], (input_tokens, output_tokens, details.get("cached_tokens", 0) or 0)


def _first_json(text: str):
    """Parse the model's JSON; open-weight models sometimes add a code fence or trailing text after the object."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        if start < 0:
            raise
        return json.JSONDecoder().raw_decode(text[start:])[0]
