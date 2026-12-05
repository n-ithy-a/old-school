import json

import httpx
from google import genai
from google.genai import types
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Base, LLMUsage, Workspace
from app.llm.client import LLMClient


def test_gemini_structured_request_and_usage_logging(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'usage.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Workspace(id="test-workspace", name="Test"))
        session.commit()

    schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}

    def reply(request):
        assert request.url.path.endswith("/models/gemini-3.5-flash-lite:generateContent")
        body = json.loads(request.content)
        assert body["contents"][0]["parts"][0]["text"] == "Hello"
        assert body["systemInstruction"]["parts"][0]["text"] == "Workspace scope: test-workspace\nBe factual"
        config = body["generationConfig"]
        assert config["responseMimeType"] == "application/json"
        assert config["responseJsonSchema"] == schema
        assert config["maxOutputTokens"] == 300
        return httpx.Response(200, json={
            "candidates": [{"content": {"role": "model", "parts": [{"text": '{"answer":"ok"}'}]},
                            "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 30, "cachedContentTokenCount": 5,
                              "candidatesTokenCount": 10, "thoughtsTokenCount": 3},
        })

    settings = Settings(gemini_api_key="test")
    transport = httpx.MockTransport(reply)
    options = types.HttpOptions(client_args={"transport": transport})
    with genai.Client(api_key="test", vertexai=False, http_options=options) as sdk:
        client = LLMClient(lambda: Session(engine), settings=settings, sdk=sdk)
        result = client.structured(workspace_id="test-workspace", task="test", system="Be factual",
                                   prompt="Hello", schema=schema, model=settings.gemini_judge_model, max_tokens=300)
    assert result == {"answer": "ok"}
    with Session(engine) as session:
        usage = session.scalars(select(LLMUsage)).one()
        assert usage.workspace_id == "test-workspace"
        assert usage.model == settings.gemini_judge_model
        assert (usage.input_tokens, usage.output_tokens, usage.cache_read, usage.cache_write) == (25, 13, 5, 0)
        assert usage.cost_usd is None

