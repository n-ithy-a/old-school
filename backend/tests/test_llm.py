import json
from types import SimpleNamespace

import pytest
from google.genai import errors
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Base, LLMUsage, Workspace
from app.llm.client import LLMClient, RateLimiter, retry_delay
from app.llm.fake import FakeLLMClient


def settings(**values):
    return Settings(_env_file=None, gemini_api_key="test", gemini_extraction_model="extract-model",
                    gemini_requests_per_minute=0, **values)


def response(payload, prompt=25, output=10, thoughts=3, cached=5):
    return SimpleNamespace(text=json.dumps(payload), usage_metadata=SimpleNamespace(
        prompt_token_count=prompt, candidates_token_count=output, thoughts_token_count=thoughts,
        cached_content_token_count=cached))


def quota_error(delay="7s"):
    return errors.ClientError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED",
                                              "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo",
                                                           "retryDelay": delay}]}})


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'usage.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Workspace(id="w", name="W"))
        session.commit()
    return engine


def client_for(engine, outcomes, **options):
    calls, sleeps = [], []

    def generate_content(**kwargs):
        calls.append(kwargs)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    sdk = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    client = LLMClient(lambda: Session(engine), settings=options.pop("settings", settings()), sdk=sdk,
                       sleep=sleeps.append, **options)
    return client, calls, sleeps


def test_structured_call_requests_json_schema_and_logs_usage_per_workspace(engine):
    client, calls, _ = client_for(engine, [response({"answer": "ok"})])
    result = client.structured(workspace_id="w", task="test", system="Be factual", prompt="Hello",
                               schema={"type": "object"})
    assert result == {"answer": "ok"}
    config = calls[0]["config"]
    assert calls[0]["model"] == "extract-model" and calls[0]["contents"] == "Hello"
    assert (config.system_instruction, config.response_mime_type, config.response_json_schema) == (
        "Be factual", "application/json", {"type": "object"})
    with Session(engine) as session:
        usage = session.scalars(select(LLMUsage)).one()
        assert (usage.workspace_id, usage.task, usage.model) == ("w", "test", "extract-model")
        # Thinking tokens count as output; implicit cache hits are recorded as cache reads.
        assert (usage.input_tokens, usage.output_tokens, usage.cache_read, usage.cache_write) == (25, 13, 5, 0)
        assert usage.cost_usd is None


def test_explicit_model_overrides_default(engine):
    client, calls, _ = client_for(engine, [response({})])
    client.structured(workspace_id="w", task="judge", system="s", prompt="p", schema={}, model="judge-model")
    assert calls[0]["model"] == "judge-model"


def test_missing_key_and_malformed_output_raise_without_logging_usage(engine):
    unconfigured = LLMClient(lambda: Session(engine), settings=Settings(_env_file=None, gemini_api_key=None))
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        unconfigured.structured(task="t", system="s", prompt="p", schema={})
    client, _, _ = client_for(engine, [SimpleNamespace(text=None, usage_metadata=None)])
    with pytest.raises(ValueError, match="no structured output"):
        client.structured(workspace_id="w", task="t", system="s", prompt="p", schema={})
    with Session(engine) as session:
        assert session.scalars(select(LLMUsage)).all() == []


def test_rate_limits_wait_for_the_requested_delay_then_resume(engine):
    client, calls, sleeps = client_for(engine, [quota_error("7s"), quota_error("3s"), response({"ok": True})])
    assert client.structured(workspace_id="w", task="t", system="s", prompt="p", schema={}) == {"ok": True}
    assert len(calls) == 3 and sleeps == [8, 4]


def test_long_quota_waits_and_other_client_errors_are_raised(engine):
    client, calls, sleeps = client_for(engine, [quota_error("68034s")])
    with pytest.raises(errors.ClientError) as raised:
        client.structured(workspace_id="w", task="t", system="s", prompt="p", schema={})
    assert raised.value.code == 429 and retry_delay(raised.value) == 68034 and sleeps == []
    client, calls, _ = client_for(engine, [errors.ClientError(400, {"error": {"message": "bad request"}})])
    with pytest.raises(errors.ClientError):
        client.structured(workspace_id="w", task="t", system="s", prompt="p", schema={})
    assert len(calls) == 1


def test_server_errors_are_retried_briefly(engine):
    client, calls, sleeps = client_for(engine, [errors.ServerError(503, {"error": {}}), response({"ok": 1})])
    assert client.structured(workspace_id="w", task="t", system="s", prompt="p", schema={}) == {"ok": 1}
    assert sleeps == [2]


def test_rate_limiter_spaces_calls_per_model():
    now = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(30, clock=lambda: now[0], sleep=sleep)
    for model in ["a", "a", "b", "a"]:
        limiter.wait(model)
    assert sleeps == [2.0, 2.0]


def test_fake_client_records_calls_without_a_key():
    fake = FakeLLMClient(lambda task, payload: {"task": task, "echo": payload["x"]})
    assert fake.structured(workspace_id="w", task="draft", system="s", prompt='{"x": 1}', schema={}) == {
        "task": "draft", "echo": 1}
    assert fake.calls == [("w", "draft", {"x": 1})]
    assert fake.settings.gemini_judge_model
