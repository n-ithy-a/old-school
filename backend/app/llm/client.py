"""Structured-output LLM adapter. Every successful call records token usage for its workspace.

Gemini is the default provider. An Anthropic adapter is kept for callers that supply an Anthropic SDK.
"""

import json
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import LLMUsage

TRANSIENT = {"RateLimitError", "APIConnectionError", "InternalServerError", "ServerError", "TransportError",
             "ConnectError", "ReadTimeout", "RemoteProtocolError"}


def _transient(error: Exception) -> bool:
    if error.__class__.__name__ in TRANSIENT:
        return True
    # google.genai.errors.ClientError carries the HTTP status; 429 is a quota or rate limit.
    return error.__class__.__name__ == "ClientError" and getattr(error, "code", None) == 429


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
            from google import genai

            self.sdk = genai.Client(api_key=self.settings.gemini_api_key)

    @property
    def provider(self) -> str:
        return "anthropic" if hasattr(self.sdk, "messages") else "gemini"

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
            raise RuntimeError("The LLM client is not configured. Set GEMINI_API_KEY.")
        anthropic = self.provider == "anthropic"
        selected_model = model or (self.settings.anthropic_sonnet_model if anthropic
                                   else self.settings.gemini_extraction_model)
        call = self._anthropic if anthropic else self._gemini
        for attempt in range(self.retries + 1):
            try:
                text, usage = call(selected_model, system, prompt, schema, max_tokens)
            except Exception as exc:
                # Only transient provider errors are retried; malformed output and DB errors surface.
                if not _transient(exc) or attempt == self.retries:
                    raise
                time.sleep(min(2**attempt, 4))
                continue
            with self.session_factory() as session:
                session.add(LLMUsage(workspace_id=workspace_id, task=task, model=selected_model,
                                     cost_usd=None,  # Pricing changes; do not invent a cost.
                                     **usage))
                session.commit()
            return json.loads(text)
        raise AssertionError("unreachable")

    def _anthropic(self, model, system, prompt, schema, max_tokens) -> tuple[str, dict[str, int]]:
        response = self.sdk.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": prompt}],
            output_config={"format": {"type": "json_schema", "schema": schema}},
        )
        usage = response.usage
        return "".join(block.text for block in response.content if block.type == "text"), {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read": getattr(usage, "cache_read_input_tokens", 0) or 0,
            "cache_write": getattr(usage, "cache_creation_input_tokens", 0) or 0,
        }

    def _gemini(self, model, system, prompt, schema, max_tokens) -> tuple[str, dict[str, int]]:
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
