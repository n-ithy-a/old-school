"""Gemini structured output with a second API key for provider failures."""

import json
import time
from collections.abc import Callable
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import LLMUsage


class LLMProviderError(Exception):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"Gemini request failed with HTTP {status_code}")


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
        self.http = http_client or httpx.Client(timeout=httpx.Timeout(180.0, connect=20.0))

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
        keys = list(dict.fromkeys(key for key in (
            self.settings.gemini_api_key, self.settings.gemini_api_key_fallback,
        ) if key))
        if not keys:
            raise RuntimeError("GEMINI_API_KEY is required for model calls")
        selected_model = model or self.settings.gemini_extraction_model
        payload = {
            "systemInstruction": {"parts": [{"text": f"Workspace scope: {workspace_id}\n{system}"}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": schema,
                "maxOutputTokens": max_tokens,
            },
        }
        for key_index, key in enumerate(keys):
            for attempt in range(self.retries + 1):
                try:
                    response = self.http.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{selected_model}:generateContent",
                        json=payload, headers={"x-goog-api-key": key},
                    )
                except httpx.TransportError:
                    if attempt == self.retries:
                        raise
                else:
                    if response.is_success:
                        return self._read_response(response, workspace_id, task, selected_model)
                    if response.status_code in {400, 401, 402, 403, 429}:
                        if key_index + 1 < len(keys):
                            break
                        raise LLMProviderError(response.status_code)
                    if response.status_code not in {408, 500, 502, 503, 504} or attempt == self.retries:
                        raise LLMProviderError(response.status_code)
                time.sleep(min(2**attempt, 4))
        raise AssertionError("No Gemini request completed")

    def _read_response(self, response: httpx.Response, workspace_id: str,
                       task: str, model: str) -> dict[str, Any]:
        data = response.json()
        candidates = data.get("candidates") or []
        parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
        content = [part["text"] for part in parts if isinstance(part.get("text"), str)]
        if not content:
            raise ValueError("Gemini returned no structured JSON text")
        result = json.loads("".join(content))
        if not isinstance(result, dict):
            raise ValueError("Gemini returned JSON that was not an object")
        usage = data.get("usageMetadata")
        if isinstance(usage, dict):
            cache_read = usage.get("cachedContentTokenCount", 0) or 0
            with self.session_factory() as session:
                session.add(LLMUsage(
                    workspace_id=workspace_id, task=task, model=model,
                    input_tokens=max(0, (usage.get("promptTokenCount", 0) or 0) - cache_read),
                    output_tokens=(usage.get("candidatesTokenCount", 0) or 0)
                    + (usage.get("thoughtsTokenCount", 0) or 0),
                    cache_read=cache_read, cache_write=0, cost_usd=None,
                ))
                session.commit()
        return result
