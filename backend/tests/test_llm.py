import json

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Base, LLMUsage, Workspace
from app.llm.client import LLMClient, LLMProviderError


def test_quota_error_is_not_retried():
    calls = []

    def reply(request):
        calls.append(request)
        return httpx.Response(429, json={"error": {"message": "quota exceeded"}})

    with httpx.Client(base_url="https://api.x.ai/v1/", transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: None, settings=Settings(xai_api_key="test"), http_client=http, retries=2)
        with pytest.raises(LLMProviderError) as raised:
            client.structured(workspace_id="test-workspace", task="test", system="test",
                              prompt="Hello", schema={"type": "object"})
    assert raised.value.status_code == 429
    assert len(calls) == 1


def test_xai_invalid_key_error_is_identified_without_exposing_key():
    def reply(request):
        return httpx.Response(400, json={"code": "invalid-argument", "error": "Incorrect API key provided."})

    with httpx.Client(base_url="https://api.x.ai/v1/", transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: None, settings=Settings(xai_api_key="test"), http_client=http)
        with pytest.raises(LLMProviderError) as raised:
            client.structured(workspace_id="test-workspace", task="test", system="test",
                              prompt="Hello", schema={"type": "object"})
    assert raised.value.status_code == 400
    assert raised.value.invalid_api_key is True
    assert "test" not in str(raised.value)


def test_grok_structured_request_and_usage_logging(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'usage.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Workspace(id="test-workspace", name="Test"))
        session.commit()

    schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}

    def reply(request):
        assert request.url.path == "/v1/responses"
        assert request.headers["Authorization"] == "Bearer test"
        body = json.loads(request.content)
        assert body["model"] == "grok-4.3"
        assert body["input"] == [
            {"role": "system", "content": "Workspace scope: test-workspace\nBe factual"},
            {"role": "user", "content": "Hello"},
        ]
        assert body["text"]["format"] == {"type": "json_schema", "name": "test", "schema": schema}
        assert body["max_output_tokens"] == 300
        assert body["store"] is False
        return httpx.Response(200, json={
            "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"answer":"ok"}'}]}],
            "usage": {"input_tokens": 30, "output_tokens": 13, "input_tokens_details": {"cached_tokens": 5}},
        })

    settings = Settings(xai_api_key="test")
    with httpx.Client(base_url="https://api.x.ai/v1/", transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: Session(engine), settings=settings, http_client=http)
        result = client.structured(workspace_id="test-workspace", task="test", system="Be factual",
                                   prompt="Hello", schema=schema, model=settings.xai_judge_model, max_tokens=300)
    assert result == {"answer": "ok"}
    with Session(engine) as session:
        usage = session.scalars(select(LLMUsage)).one()
        assert usage.workspace_id == "test-workspace"
        assert usage.model == settings.xai_judge_model
        assert (usage.input_tokens, usage.output_tokens, usage.cache_read, usage.cache_write) == (25, 13, 5, 0)
        assert usage.cost_usd is None
