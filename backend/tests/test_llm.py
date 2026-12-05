import json

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Base, LLMUsage, Workspace
from app.llm.client import LLMClient, LLMProviderError


SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}


def test_primary_quota_uses_fallback_key_without_retry():
    keys = []

    def reply(request):
        keys.append(request.headers["x-goog-api-key"])
        if keys[-1] == "primary":
            return httpx.Response(429, json={"error": {"message": "quota exceeded"}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"answer":"ok"}'}]}}]})

    settings = Settings(gemini_api_key="primary", gemini_api_key_fallback="secondary")
    with httpx.Client(transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: None, settings=settings, http_client=http, retries=2)
        result = client.structured(workspace_id="test-workspace", task="test", system="test",
                                   prompt="Hello", schema=SCHEMA)
    assert result == {"answer": "ok"}
    assert keys == ["primary", "secondary"]


def test_both_keys_exhausted_reports_quota_without_exposing_keys():
    keys = []

    def reply(request):
        keys.append(request.headers["x-goog-api-key"])
        return httpx.Response(429, json={"error": {"message": "quota exceeded"}})

    settings = Settings(gemini_api_key="primary", gemini_api_key_fallback="secondary")
    with httpx.Client(transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: None, settings=settings, http_client=http)
        with pytest.raises(LLMProviderError) as raised:
            client.structured(workspace_id="test-workspace", task="test", system="test",
                              prompt="Hello", schema=SCHEMA)
    assert raised.value.status_code == 429
    assert keys == ["primary", "secondary"]
    assert "primary" not in str(raised.value)
    assert "secondary" not in str(raised.value)


def test_gemini_structured_request_and_usage_logging(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'usage.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Workspace(id="test-workspace", name="Test"))
        session.commit()

    def reply(request):
        assert request.url.path == "/v1beta/models/gemini-3.5-flash-lite:generateContent"
        assert request.headers["x-goog-api-key"] == "primary"
        body = json.loads(request.content)
        assert body["systemInstruction"] == {"parts": [{"text": "Workspace scope: test-workspace\nBe factual"}]}
        assert body["contents"] == [{"role": "user", "parts": [{"text": "Hello"}]}]
        assert body["generationConfig"]["responseJsonSchema"] == SCHEMA
        assert body["generationConfig"]["maxOutputTokens"] == 300
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": '{"answer":"ok"}'}]}}],
            "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 10,
                              "thoughtsTokenCount": 3, "cachedContentTokenCount": 5},
        })

    settings = Settings(gemini_api_key="primary", gemini_api_key_fallback="secondary")
    with httpx.Client(transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: Session(engine), settings=settings, http_client=http)
        result = client.structured(workspace_id="test-workspace", task="test", system="Be factual",
                                   prompt="Hello", schema=SCHEMA, model=settings.gemini_judge_model, max_tokens=300)
    assert result == {"answer": "ok"}
    with Session(engine) as session:
        usage = session.scalars(select(LLMUsage)).one()
        assert usage.workspace_id == "test-workspace"
        assert usage.model == settings.gemini_judge_model
        assert (usage.input_tokens, usage.output_tokens, usage.cache_read, usage.cache_write) == (25, 13, 5, 0)
        assert usage.cost_usd is None
