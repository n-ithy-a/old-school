"""Small Anthropic adapter. All successful calls record token usage."""

import json
import time
from collections.abc import Callable
from typing import Any

from anthropic import Anthropic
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
        if self.sdk is None:
            self.sdk = Anthropic(api_key=self.settings.anthropic_api_key)

    def structured(
        self,
        *,
        task: str,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        model: str | None = None,
        max_tokens: int = 2048,
    ) -> dict[str, Any]:
        if self.sdk is None:
            raise RuntimeError("Anthropic client is not configured")
        selected_model = model or self.settings.anthropic_sonnet_model
        for attempt in range(self.retries + 1):
            try:
                response = self.sdk.messages.create(
                    model=selected_model,
                    max_tokens=max_tokens,
                    system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                    messages=[{"role": "user", "content": prompt}],
                    output_config={"format": {"type": "json_schema", "schema": schema}},
                )
                usage = response.usage
                with self.session_factory() as session:
                    session.add(LLMUsage(
                        task=task,
                        model=selected_model,
                        input_tokens=usage.input_tokens,
                        output_tokens=usage.output_tokens,
                        cache_read=getattr(usage, "cache_read_input_tokens", 0) or 0,
                        cache_write=getattr(usage, "cache_creation_input_tokens", 0) or 0,
                        cost_usd=None,  # Pricing changes; do not invent a cost.
                    ))
                    session.commit()
                return json.loads("".join(block.text for block in response.content if block.type == "text"))
            except Exception as exc:
                # Only transient SDK errors are retried; malformed output and DB errors surface.
                if exc.__class__.__name__ not in {"RateLimitError", "APIConnectionError", "InternalServerError"} or attempt == self.retries:
                    raise
                time.sleep(min(2**attempt, 4))
        raise AssertionError("unreachable")

