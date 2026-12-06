import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import extraction
from app.api.ask import ask_client, ask_embedder
from app.connectors.base import Acl, CanonicalArtifact, CanonicalSpan
from app.db.evidence import Span
from app.db.graph import Edge, Node, NodeSource
from app.db.models import Base, Workspace
from app.db.session import get_db
from app.engines.answer import AskRequest, answer
from app.ingest.service import WorkspaceEvidence
from app.llm.client import LLMProviderError
from app.main import app
from app.retrieval.hybrid import WorkspaceRetrieval

EARLY = "The Cedar team renewed the contract for twelve months."
LATE = "The Cedar team shortened the contract to six months."
RELATED = "Demand fit within the existing operating capacity."
LIMITED = "The Cedar contract has a restricted discount."
INTRUDER = "The Cedar contract was cancelled by a different company."


def utc(day):
    return datetime(2026, 1, day, tzinfo=timezone.utc)


def artifact(key, text, day, acl=None, span_day=None):
    return CanonicalArtifact(
        native_id=key, native_location=[key], source_system="folder", title=key,
        type="document", created_at=utc(day) if day else None, acl=acl or Acl(visibility="internal"),
        spans=[CanonicalSpan(locator="paragraph:0", text=text, file=key, ts=utc(span_day) if span_day else None)],
    )


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as session:
        session.add_all([Workspace(id="a", name="A"), Workspace(id="b", name="B"), Workspace(id="empty", name="Empty")])
        session.flush()
        a = WorkspaceEvidence(session, "a")
        a.write(location="/fixture", embedder=None, directory=[], artifacts=[
            artifact("early", EARLY, 1), artifact("late", LATE, 5, span_day=2),
            artifact("related", RELATED, 1), artifact("undated", "Cedar is undated.", None),
            artifact("limited", LIMITED, 1, Acl(visibility="restricted", groups=["finance"])),
        ])
        WorkspaceEvidence(session, "b").write(location="/fixture", embedder=None, directory=[],
                                              artifacts=[artifact("other-company", INTRUDER, 1)])
    yield factory
    engine.dispose()


def test_historical_retrieval_expands_one_hop_without_using_future_or_restricted_versions(sessions):
    with sessions.begin() as session:
        by_text = {span.text: span for span in session.scalars(select(Span).where(Span.workspace_id == "a"))}
        decision = Node(id="old", entity_id="cedar", version=1, kind="decision", title="Cedar contract",
                        body={}, acl={"visibility": "internal", "groups": []}, workspace_id="a")
        current = Node(id="new", entity_id="cedar", version=2, kind="decision", title="Cedar contract",
                       body={}, acl={"visibility": "internal", "groups": []}, workspace_id="a")
        premise = Node(id="capacity", entity_id="capacity", version=1, kind="assumption", title="Capacity",
                       body={}, acl={"visibility": "internal", "groups": []}, workspace_id="a")
        session.add_all([decision, current, premise])
        session.flush()
        for node, quote in [(decision, EARLY), (current, LATE), (premise, RELATED)]:
            session.add(NodeSource(workspace_id="a", node_id=node.id, span_id=by_text[quote].id, quote=quote, role="stated"))
        session.add(Edge(workspace_id="a", src_node_id=decision.id, dst_node_id=premise.id,
                         type="depends_on", evidence_span_ids=[by_text[EARLY].id]))
        session.flush()

        historical = WorkspaceRetrieval(session, "a", set(), utc(3)).retrieve("Cedar contract", None)
        assert {item.text for item in historical} == {EARLY, RELATED}
        modern = WorkspaceRetrieval(session, "a", {"finance"}).retrieve("Cedar contract", None)
        assert {LATE, LIMITED} <= {item.text for item in modern}
        assert INTRUDER not in {item.text for item in modern}


def test_semantic_retrieval_finds_evidence_with_no_matching_words(sessions):
    class Embedder:
        def embed(self, texts):
            assert texts == ["Sufficient throughput"]
            return [[1.0] + [0.0] * 383]

    with sessions.begin() as session:
        for span in session.scalars(select(Span)):
            if span.text in {RELATED, INTRUDER, LIMITED}:
                span.embedding = [1.0] + [0.0] * 383
        session.flush()
        results = WorkspaceRetrieval(session, "a", set()).retrieve("Sufficient throughput", Embedder())
        assert [item.text for item in results] == [RELATED]


def test_ask_retries_a_paraphrased_question_with_search_terms(sessions):
    asks = []
    question = "Can it handle that workload?"

    class Model:
        settings = SimpleNamespace(judge_model="judge")

        def structured(self, *, task, prompt, **kwargs):
            asks.append(task)
            data = json.loads(prompt)
            if task == "expand_ask_search":
                assert data["question"] == question
                return {"query": "existing operating capacity demand"}
            if task == "draft_answer":
                assert data["standalone_question"] == question
                evidence, = data["evidence"]
                assert evidence["text"] == RELATED
                return {"claims": [{"text": RELATED,
                                    "citations": [{"span_id": evidence["span_id"], "quote": RELATED}]}]}
            assert task == "verify_answer"
            return {"verdicts": [{"claim_id": 0, "supported": True}]}

    with sessions() as session:
        retrieval = WorkspaceRetrieval(session, "a", set(), utc(3))
        assert retrieval.retrieve(question, None) == []
        response = answer(AskRequest(question=question, as_of=utc(3)), retrieval, Model(), None)
    assert asks == ["expand_ask_search", "draft_answer", "verify_answer"]
    assert not response["abstained"]
    assert response["claims"][0]["citations"][0]["quote"] == RELATED


def test_dated_ask_explains_why_undated_sources_are_unavailable(sessions):
    class NoModelCalls:
        def structured(self, **kwargs):
            raise AssertionError("No evidence should be sent to the model")

    as_of = datetime(2025, 12, 31, tzinfo=timezone.utc)
    with sessions() as session:
        current = WorkspaceRetrieval(session, "a", set())
        assert any(item.date is None for item in current.retrieve("Cedar", None))
        historical = WorkspaceRetrieval(session, "a", set(), as_of)
        result = answer(AskRequest(question="What happened to Cedar?", as_of=as_of),
                        historical, NoModelCalls(), None)
    assert result["abstained"] is True
    assert "Undated sources are excluded" in result["message"]


def test_ask_turns_model_quota_into_search_only_sources(sessions, monkeypatch):
    class QuotaModel:
        settings = SimpleNamespace(api_key="test")

        def structured(self, **kwargs):
            raise LLMProviderError(429, daily=True, detail="tokens per day")

    def db():
        with sessions() as session:
            yield session

    monkeypatch.setattr(extraction, "get_settings", lambda: SimpleNamespace(echo_review_tokens={
        "token-a": {"workspace_id": "a", "admin": True},
    }))
    app.dependency_overrides.update({get_db: db, ask_client: QuotaModel, ask_embedder: lambda: None})
    try:
        with TestClient(app) as api:
            response = api.post("/ask", headers={"Authorization": "Bearer token-a"},
                                json={"question": "What happened to the Cedar contract?"})
            assert response.status_code == 200
            body = response.json()
            assert body["search_only"] is True
            assert body["message"] == "AI answers paused: showing most relevant sources"
            assert body["admin_notice"] == (
                "Groq daily limit reached. Update GROQ_API_KEY in .env and run: "
                "docker compose up -d --force-recreate backend"
            )
            assert body["sources"]
            citation = body["sources"][0]
            opened = api.get(f"/evidence/spans/{citation['span_id']}", headers={"Authorization": "Bearer token-a"})
            assert opened.status_code == 200
            assert citation["quote"] in opened.json()["text"]
    finally:
        app.dependency_overrides.clear()


def test_ask_invalid_groq_key_is_search_only_with_admin_notice(sessions, monkeypatch):
    class InvalidKeyModel:
        def structured(self, **kwargs):
            raise LLMProviderError(401, invalid_api_key=True)

    def db():
        with sessions() as session:
            yield session

    monkeypatch.setattr(extraction, "get_settings", lambda: SimpleNamespace(echo_review_tokens={
        "admin-token": {"workspace_id": "a", "admin": True},
        "review-token": {"workspace_id": "a", "admin": False},
    }))
    app.dependency_overrides.update({get_db: db, ask_client: InvalidKeyModel, ask_embedder: lambda: None})
    try:
        with TestClient(app) as api:
            admin = api.post("/ask", headers={"Authorization": "Bearer admin-token"},
                             json={"question": "What happened to the Cedar contract?"})
            assert admin.status_code == 200
            assert admin.json()["llm_status"] == "invalid"
            assert "Groq API key is invalid" in admin.json()["admin_notice"]
            reviewer = api.post("/ask", headers={"Authorization": "Bearer review-token"},
                                json={"question": "What happened to the Cedar contract?"})
            assert reviewer.status_code == 200
            assert "admin_notice" not in reviewer.json()
            assert "llm_status" not in reviewer.json()
    finally:
        app.dependency_overrides.clear()


def test_ask_filters_claims_and_scopes_sources_through_http(sessions, monkeypatch):
    calls = []

    class Model:
        settings = SimpleNamespace(judge_model="judge", llm_api_key="test")

        def structured(self, *, task, prompt, workspace_id, **kwargs):
            assert workspace_id == "a"
            payload = json.loads(prompt)
            calls.append(task)
            if task == "rewrite_ask":
                assert payload["previous_questions"] == ["What happened to the Cedar contract?"]
                return {"query": "Cedar contract renewal duration"}
            if task == "draft_answer":
                assert [item["text"] for item in payload["evidence"]] == [EARLY]
                ref = payload["evidence"][0]["span_id"]
                return {"claims": [
                    {"text": "The contract was renewed for twelve months.",
                     "citations": [{"span_id": ref, "quote": EARLY}]},
                    {"text": "The contract was renewed for free.",
                     "citations": [{"span_id": ref, "quote": EARLY}]},
                    {"text": "The contract was cancelled.",
                     "citations": [{"span_id": ref, "quote": "Made-up quote."}]},
                ]}
            assert [item["claim_id"] for item in payload["claims"]] == [0, 1]
            return {"verdicts": [{"claim_id": 0, "supported": True}, {"claim_id": 1, "supported": False}]}

    def db():
        with sessions() as session:
            yield session

    monkeypatch.setattr(extraction, "get_settings", lambda: SimpleNamespace(echo_review_tokens={
        "token-a": {"workspace_id": "a"}, "token-b": {"workspace_id": "b"},
        "token-empty": {"workspace_id": "empty"},
    }))
    app.dependency_overrides.update({get_db: db, ask_client: Model, ask_embedder: lambda: None})
    try:
        with TestClient(app) as api:
            visible = {"Authorization": "Bearer token-a"}
            data = {"question": "For how long?", "as_of": utc(3).isoformat(), "history": [
                {"role": "user", "content": "What happened to the Cedar contract?"},
                {"role": "assistant", "content": "Unsafe previous answer that must not be sent"},
            ]}
            assert api.post("/ask", json=data).status_code == 401
            response = api.post("/ask", json=data, headers=visible)
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["removed_claims"] == 2
            assert body["confidence"] == pytest.approx(1 / 3)
            assert [claim["text"] for claim in body["claims"]] == ["The contract was renewed for twelve months."]
            citation, = body["claims"][0]["citations"]
            assert citation["quote"] == EARLY
            path = f"/evidence/spans/{citation['span_id']}"
            assert api.get(path, headers=visible).json()["text"] == EARLY
            assert api.get(path, headers=visible, params={"as_of": "2025-12-31T23:59:59Z"}).status_code == 404
            assert api.get(path, headers={"Authorization": "Bearer token-b"}).status_code == 404
            empty = api.post("/ask", headers={"Authorization": "Bearer token-empty"}, json={"question": "Cedar"})
            assert empty.json()["abstained"] is True
            assert calls == ["rewrite_ask", "draft_answer", "verify_answer"]
    finally:
        app.dependency_overrides.clear()


def test_claims_that_only_say_evidence_is_silent_are_declined():
    from app.engines.answer import NON_ANSWER

    for text in ("The evidence does not say who approved the budget.",
                 "The provided sources do not mention a deadline.",
                 "There is no information about the vendor in the records."):
        assert NON_ANSWER.search(text)
    for text in ("We chose Postgres because the team already ran it.",
                 "The renewal does not include the analytics add-on."):
        assert not NON_ANSWER.search(text)
