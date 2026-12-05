"""Gemini structured-output client. Every successful call records token usage for its workspace.

Calls are paced per model (`GEMINI_REQUESTS_PER_MINUTE`). A 429 response waits for the delay the API asks for and
retries, so per-minute limits pause a run instead of failing it. When the requested wait is longer than
`GEMINI_MAX_RETRY_WAIT` seconds, as with a daily quota, the error is raised so callers can stop and resume later.
"""

import json
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import LLMUsage

TRANSIENT = {"ServerError", "TransportError", "ConnectError", "ReadTimeout", "RemoteProtocolError"}
RATE_LIMIT_RETRIES = 6


def is_rate_limited(error: Exception) -> bool:
    return getattr(error, "code", None) == 429


def retry_delay(error: Exception) -> float | None:
    """Seconds the API asked us to wait, from RetryInfo or the error message."""
    details = getattr(error, "details", None) or {}
    for item in (details.get("error", {}) if isinstance(details, dict) else {}).get("details", []) or []:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("RetryInfo"):
            match = re.fullmatch(r"([\d.]+)s", str(item.get("retryDelay", "")))
            if match:
                return float(match.group(1))
    match = re.search(r"retry in (?:(\d+)h)?(?:(\d+)m)?([\d.]+)s", str(error))
    if match:
        hours, minutes, seconds = match.groups()
        return int(hours or 0) * 3600 + int(minutes or 0) * 60 + float(seconds)
    return None


class RateLimiter:
    """Spaces calls to the same model at least 60 / requests_per_minute seconds apart."""

    def __init__(self, requests_per_minute: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.interval = 60 / requests_per_minute if requests_per_minute > 0 else 0
        self.clock, self.sleep = clock, sleep
        self.next_slot: dict[str, float] = {}
        self.lock = threading.Lock()

    def wait(self, model: str) -> None:
        if not self.interval:
            return
        with self.lock:
            now = self.clock()
            slot = max(now, self.next_slot.get(model, now))
            self.next_slot[model] = slot + self.interval
        if slot > now:
            self.sleep(slot - now)


class LLMClient:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        settings: Settings | None = None,
        sdk: Any | None = None,
        retries: int = 2,
        sleep: Callable[[float], None] = time.sleep,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.session_factory = session_factory
        self.retries = retries
        self.sleep = sleep
        self.limiter = limiter or RateLimiter(getattr(self.settings, "gemini_requests_per_minute", 0), sleep=sleep)
        self.sdk = sdk
        if self.sdk is None and self.settings.gemini_api_key:
            from google import genai

            self.sdk = genai.Client(api_key=self.settings.gemini_api_key)

    def structured(
        self,
        *,
        task: str,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        workspace_id: str | None = None,
        model: str | None = None,
        max_tokens: int = 2048,
    ) -> dict[str, Any]:
        if self.sdk is None:
            raise RuntimeError("The Gemini client is not configured. Set GEMINI_API_KEY.")
        selected_model = model or self.settings.gemini_extraction_model
        max_wait = getattr(self.settings, "gemini_max_retry_wait", 120)
        failures = limited = 0
        while True:
            self.limiter.wait(selected_model)
            try:
                text, usage = self._generate(selected_model, system, prompt, schema, max_tokens)
                break
            except Exception as exc:
                if is_rate_limited(exc):
                    delay = retry_delay(exc)
                    delay = min(2 ** limited * 5, 60) if delay is None else delay
                    if delay > max_wait or limited >= RATE_LIMIT_RETRIES:
                        raise
                    limited += 1
                    self.sleep(delay + 1)
                    continue
                # Other transient provider errors are retried briefly; malformed output and DB errors surface.
                if exc.__class__.__name__ not in TRANSIENT or failures >= self.retries:
                    raise
                failures += 1
                self.sleep(min(2 ** failures, 8))
        with self.session_factory() as session:
            session.add(LLMUsage(workspace_id=workspace_id, task=task, model=selected_model,
                                 cost_usd=None,  # Pricing changes; do not invent a cost.
                                 **usage))
            session.commit()
        return json.loads(text)

    def _generate(self, model, system, prompt, schema, max_tokens) -> tuple[str, dict[str, int]]:
        from google.genai import types

        response = self.sdk.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_json_schema=schema,
                max_output_tokens=max_tokens,
                temperature=0,
            ),
        )
        if not response.text:
            raise ValueError(f"{model} returned no structured output")
        usage = response.usage_metadata
        return response.text, {
            "input_tokens": getattr(usage, "prompt_token_count", 0) or 0,
            # Thinking tokens are billed as output.
            "output_tokens": (getattr(usage, "candidates_token_count", 0) or 0)
            + (getattr(usage, "thoughts_token_count", 0) or 0),
            "cache_read": getattr(usage, "cached_content_token_count", 0) or 0,
            "cache_write": 0,
        }
