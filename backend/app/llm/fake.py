"""An offline stand-in for LLMClient so tests never need an API key."""
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

Handler = Callable[[str, dict[str, Any]], dict[str, Any]]


class FakeLLMClient:
    """Returns `handler(task, payload)` for each call and records `(workspace_id, task, payload)`."""

    def __init__(self, handler: Handler, **settings: Any) -> None:
        self.handler = handler
        self.calls: list[tuple[str | None, str, dict[str, Any]]] = []
        self.settings = SimpleNamespace(**{
            "gemini_api_key": "fake", "gemini_extraction_model": "fake-extract",
            "gemini_judge_model": "fake-judge", **settings,
        })

    def structured(self, *, task: str, prompt: str, workspace_id: str | None = None, **_: Any) -> dict[str, Any]:
        payload = json.loads(prompt)
        self.calls.append((workspace_id, task, payload))
        return self.handler(task, payload)
