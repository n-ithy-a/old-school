import json
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Base, LLMUsage
from app.llm.client import LLMClient


def test_structured_call_logs_usage_and_caches_system_prompt(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'usage.db'}")
    Base.metadata.create_all(engine)
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            usage=SimpleNamespace(input_tokens=25, output_tokens=10, cache_read_input_tokens=5, cache_creation_input_tokens=20),
            content=[SimpleNamespace(type="text", text=json.dumps({"answer": "ok"}))],
        )

    sdk = SimpleNamespace(messages=SimpleNamespace(create=create))
    client = LLMClient(lambda: Session(engine), settings=Settings(anthropic_api_key="test"), sdk=sdk)
    result = client.structured(task="test", system="Be factual", prompt="Hello", schema={"type": "object"})
    assert result == {"answer": "ok"}
    assert calls[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
    with Session(engine) as session:
        usage = session.scalars(select(LLMUsage)).one()
        assert (usage.input_tokens, usage.output_tokens, usage.cache_read, usage.cache_write) == (25, 10, 5, 20)
        assert usage.cost_usd is None

