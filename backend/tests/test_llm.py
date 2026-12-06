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
        client = LLMClient(lambda: None, settings=Settings(llm_provider="xai", xai_api_key="test"), http_client=http, retries=2)
        with pytest.raises(LLMProviderError) as raised:
            client.structured(workspace_id="test-workspace", task="test", system="test",
                              prompt="Hello", schema={"type": "object"})
    assert raised.value.status_code == 429
    assert len(calls) == 1


def test_xai_invalid_key_error_is_identified_without_exposing_key():
    def reply(request):
        return httpx.Response(400, json={"code": "invalid-argument", "error": "Incorrect API key provided."})

    with httpx.Client(base_url="https://api.x.ai/v1/", transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: None, settings=Settings(llm_provider="xai", xai_api_key="test"), http_client=http)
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

    settings = Settings(llm_provider="xai", xai_api_key="test")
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


def test_groq_is_the_default_live_provider_and_uses_openai_compatible_json(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'groq-usage.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Workspace(id="test-workspace", name="Test"))
        session.commit()

    schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
    seen = []

    def reply(request):
        seen.append(request)
        assert request.url.path == "/openai/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-groq"
        body = json.loads(request.content)
        assert body["model"] == "mock/groq-success"
        assert body["messages"][0]["content"] == "Workspace scope: test-workspace\nBe factual"
        assert body["response_format"]["type"] == "json_schema"
        return httpx.Response(200, headers={
            "x-ratelimit-limit-requests": "30", "x-ratelimit-remaining-requests": "29",
            "x-ratelimit-reset-requests": "1s", "x-ratelimit-limit-tokens": "6000",
            "x-ratelimit-remaining-tokens": "5800", "x-ratelimit-reset-tokens": "1s",
        }, json={
            "choices": [{"message": {"content": '{"answer":"ok"}'}}],
            "usage": {"prompt_tokens": 31, "completion_tokens": 7},
        })

    settings = Settings(groq_api_key="test-groq", groq_base_url="https://api.groq.com/openai/v1",
                        groq_model_main="mock/groq-success", llm_cache_dir=str(tmp_path / "cache"))
    with httpx.Client(base_url="https://api.groq.com/openai/v1/", transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: Session(engine), settings=settings, http_client=http)
        assert client.provider == "groq"
        assert client.structured(workspace_id="test-workspace", task="draft", system="Be factual", prompt="Hello",
                                 schema=schema) == {"answer": "ok"}
    assert len(seen) == 1
    with Session(engine) as session:
        usage = session.scalars(select(LLMUsage)).one()
        assert (usage.model, usage.input_tokens, usage.output_tokens) == ("mock/groq-success", 31, 7)


def test_groq_does_not_cache_a_draft_decline(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'decline.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Workspace(id="w", name="Test"))
        session.commit()

    def reply(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"claims":[]}'}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 2},
        })

    settings = Settings(groq_api_key="test-groq", groq_model_main="mock/groq-decline",
                        llm_cache_dir=str(tmp_path / "cache"))
    schema = {"type": "object", "properties": {"claims": {"type": "array"}}, "required": ["claims"]}
    with httpx.Client(base_url="https://api.groq.com/openai/v1/", transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: Session(engine), settings=settings, http_client=http)
        result = client.structured(workspace_id="w", task="draft_answer", system="s", prompt="no evidence",
                                   schema=schema)
    assert result == {"claims": []}
    path = client._cache_path("mock/groq-decline", "Workspace scope: w\ns", "no evidence", schema)
    assert path is not None and not path.exists()


def test_groq_waits_and_retries_a_per_minute_throttle(monkeypatch):
    import app.llm.groq as groq

    sleeps = []
    calls = []
    monkeypatch.setattr(groq.time, "sleep", sleeps.append)

    def reply(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0.5"},
                                  json={"error": {"message": "rate limit reached per minute (TPM)"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}}], "usage": {}})

    with httpx.Client(base_url="https://api.groq.com/openai/v1/", transport=httpx.MockTransport(reply)) as http:
        text, _ = groq.chat_json(http, "test", "mock/throttle", "JSON only", "Return JSON {ok:true}",
                                 {"type": "object", "properties": {"ok": {"type": "boolean"}},
                                  "required": ["ok"]}, "throttle", 100, max_wait=20,
                                 error_type=LLMProviderError)
    assert json.loads(text) == {"ok": True}
    assert len(calls) == 2
    assert sleeps == [pytest.approx(0.7)]


def test_gemini_retries_429_and_caches_response(tmp_path, monkeypatch):
    import app.llm.client as llm_module

    monkeypatch.setattr(llm_module.time, "sleep", lambda seconds: None)
    calls = []

    def reply(request):
        calls.append(request)
        assert request.headers["x-goog-api-key"] == "g-test"
        assert request.url.path.endswith("models/gemini-3.5-flash-lite:generateContent")
        if len(calls) == 1:
            return httpx.Response(429, json={"error": {"details": [
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "1s"}]}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"answer":"ok"}'}]}}]})

    settings = Settings(llm_provider="gemini", gemini_api_key="g-test", gemini_requests_per_minute=0,
                        gemini_extraction_model="gemini-3.5-flash-lite",
                        llm_cache_dir=str(tmp_path / "cache"))
    with httpx.Client(base_url="https://example.test/v1beta/", transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: None, settings=settings, http_client=http)
        kwargs = dict(workspace_id="w", task="t", system="s", prompt="p", schema={"type": "object"})
        assert client.structured(**kwargs) == {"answer": "ok"}
        assert client.structured(**kwargs) == {"answer": "ok"}
    assert len(calls) == 2  # one 429 retry, then the second call is served from the disk cache


def test_fallback_answers_are_cached_under_the_model_that_answered(tmp_path, monkeypatch):
    import app.llm.client as llm_module

    monkeypatch.setattr(llm_module.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(llm_module, "_EXHAUSTED", set())
    primary_up = {"value": False}
    calls = []

    def reply(request):
        model = request.url.path.split("models/")[1].split(":")[0]
        calls.append(model)
        if model == "main-model" and not primary_up["value"]:
            return httpx.Response(429, json={"error": {"details": [
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "999s"}]}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": f'{{"by":"{model}"}}'}]}}]})

    settings = Settings(llm_provider="gemini", gemini_api_key="g-test", gemini_requests_per_minute=0,
                        gemini_extraction_model="main-model", gemini_fallback_models="small-model",
                        llm_cache_dir=str(tmp_path / "cache"))
    kwargs = dict(workspace_id="w", task="t", system="s", prompt="p", schema={"type": "object"})
    with httpx.Client(base_url="https://example.test/v1beta/", transport=httpx.MockTransport(reply)) as http:
        client = LLMClient(lambda: None, settings=settings, http_client=http)
        client.start_trace()
        assert client.structured(**kwargs) == {"by": "small-model"}
        trace = client.trace()
        assert trace[0]["served"] == "small-model" and trace[0]["fallback"]
        assert not client._cache_path("main-model", "Workspace scope: w\ns", "p", {"type": "object"}).exists()
        assert client._cache_path("small-model", "Workspace scope: w\ns", "p", {"type": "object"}).exists()

        # While the main model is unavailable, the fallback's own cached answer is reused without a call.
        before = len(calls)
        assert client.structured(**kwargs) == {"by": "small-model"}
        assert len(calls) == before

        # A weak result can be evicted, so the question is asked again later.
        assert client.forget_fallback_results(trace) == 1

        # Once the main model is back, it answers and that answer is cached under its own key.
        llm_module._EXHAUSTED.clear()
        primary_up["value"] = True
        assert client.structured(**kwargs) == {"by": "main-model"}
        assert client.structured(**kwargs) == {"by": "main-model"}
        assert calls.count("main-model") == 2  # one refusal (then skipped while exhausted), one answer; the repeat is cached
