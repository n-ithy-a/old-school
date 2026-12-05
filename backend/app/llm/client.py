"""Gemini structured output and workspace usage logging."""

import json
import time
from collections.abc import Callable
from typing import Any

from google import genai
from google.genai import errors, types
from httpx import TransportError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import LLMUsage


class LLMClient:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        settings: Settings | None = None,
        sdk: Any | None = None,
        retries: int = 2,
    ) -> None:
        self.settings = settings or get_settings()
        self.session_factory = session_factory
        self.retries = retries
        self.sdk = sdk
        if self.sdk is None and self.settings.gemini_api_key:
            self.sdk = genai.Client(api_key=self.settings.gemini_api_key, vertexai=False)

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
        if self.sdk is None:
            raise RuntimeError("GEMINI_API_KEY is required for model calls")
        selected_model = model or self.settings.gemini_extraction_model
        config = types.GenerateContentConfig(
            system_instruction=f"Workspace scope: {workspace_id}\n{system}",
            response_mime_type="application/json",
            response_json_schema=schema,
            max_output_tokens=max_tokens,
        )
        for attempt in range(self.retries + 1):
            try:
                response = self.sdk.models.generate_content(
                    model=selected_model,
                    contents=prompt,
                    config=config,
                )
                break
            except (errors.APIError, TransportError) as exc:
                if isinstance(exc, errors.APIError) and exc.code not in {408, 429, 500, 502, 503, 504}:
                    raise
                if attempt == self.retries:
                    raise
                time.sleep(min(2**attempt, 4))
        else:
            raise AssertionError("No Gemini request attempted")

        usage = response.usage_metadata
        if usage is not None:
            cache_read = usage.cached_content_token_count or 0
            with self.session_factory() as session:
                session.add(LLMUsage(
                    workspace_id=workspace_id,
                    task=task,
                    model=selected_model,
                    input_tokens=max(0, (usage.prompt_token_count or 0) - cache_read),
                    output_tokens=(usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0),
                    cache_read=cache_read,
                    cache_write=0,
                    cost_usd=None,
                ))
                session.commit()
        if not response.text:
            raise ValueError("Gemini returned no JSON text")
        result = json.loads(response.text)
        if not isinstance(result, dict):
            raise ValueError("Gemini returned JSON that was not an object")
        return result

