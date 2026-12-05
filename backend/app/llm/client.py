"""xAI Grok structured output and workspace usage logging."""

import json
import time
from collections.abc import Callable
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import LLMUsage


class LLMProviderError(Exception):
    def __init__(self, status_code: int, *, invalid_api_key: bool = False):
        self.status_code = status_code
        self.invalid_api_key = invalid_api_key
        super().__init__(f"xAI request failed with HTTP {status_code}")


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
        self.http = http_client or httpx.Client(
            base_url=self.settings.xai_base_url.rstrip("/") + "/",
            timeout=httpx.Timeout(180.0, connect=20.0),
        )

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
        if not self.settings.xai_api_key:
            raise RuntimeError("XAI_API_KEY is required for model calls")
        selected_model = model or self.settings.xai_extraction_model
        payload = {
            "model": selected_model,
            "input": [
                {"role": "system", "content": f"Workspace scope: {workspace_id}\n{system}"},
                {"role": "user", "content": prompt},
            ],
            "text": {"format": {"type": "json_schema", "name": task, "schema": schema}},
            "max_output_tokens": max_tokens,
            "store": False,
        }
        for attempt in range(self.retries + 1):
            try:
                response = self.http.post("responses", json=payload, headers={
                    "Authorization": f"Bearer {self.settings.xai_api_key}",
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
        result = json.loads(content[0])
        if not isinstance(result, dict):
            raise ValueError("xAI returned JSON that was not an object")

        usage = data.get("usage")
        if isinstance(usage, dict):
            input_tokens = usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0
            output_tokens = usage.get("output_tokens", usage.get("completion_tokens", 0)) or 0
            input_details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
            cache_read = input_details.get("cached_tokens", 0) or 0
            with self.session_factory() as session:
                session.add(LLMUsage(
                    workspace_id=workspace_id,
                    task=task,
                    model=selected_model,
                    input_tokens=max(0, input_tokens - cache_read),
                    output_tokens=output_tokens,
                    cache_read=cache_read,
                    cache_write=0,
                    cost_usd=None,
                ))
                session.commit()
        return result
