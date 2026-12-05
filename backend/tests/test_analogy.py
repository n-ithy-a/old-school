import hashlib
import hmac
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import extraction
from app.api.analogy import analogy_reranker
from app.api.ask import ask_client, ask_embedder
from app.config import Settings, get_settings
from app.connectors.base import Acl, CanonicalArtifact, CanonicalSpan
from app.connectors.github_analogy import GitHubClient
from app.db.analogy import AnalogySuggestion, GitHubAnalogyJob
from app.db.evidence import Span
from app.db.graph import Node, NodeSource
from app.db.models import Base, Workspace
from app.db.session import get_db
from app.engines.analogy import AnalogyEngine, DeliveryPolicy, gate, vote
from app.ingest.service import WorkspaceEvidence
from app.jobs.github_analogy import deliver_one, sync_feedback
from app.main import app

SIGNATURE = {"component_class": "queue consumer", "failure_mode": "duplicate processing",
             "resource": "message delivery", "trigger_class": "retry after restart"}
FIX = "Store the stable message ID in the same transaction as the ledger update."
QUOTE = f"After a retry, the queue consumer applied the same delivery twice. {FIX}"
ISSUE = "After a restart, a retry made the shipping service increase stock twice."


class Embeddings:
    def embed(self, texts):
        return [[1.0] + [0.0] * 383 for _ in texts]


class Reranker:
    def score(self, query, candidates):
        assert "queue consumer" in query
        assert all(FIX in candidate and QUOTE in candidate for candidate in candidates)
        return [0.92] * len(candidates)


class Model:
    settings = SimpleNamespace(gemini_judge_model="judge", gemini_analogy_model="explain", gemini_api_key="test")

    def __init__(self, *, confidence=0.96, bad_quote=False, supported=True):
        self.confidence, self.bad_quote, self.supported = confidence, bad_quote, supported
        self.candidates = []
        self.tasks = []

    def structured(self, *, task, prompt, **_options):
        self.tasks.append(task)
        payload = json.loads(prompt)
        if task == "analogy_signature":
            return SIGNATURE
        if task == "analogy_explain":
            self.candidates = [row["node_id"] for row in payload["candidates"]]
            return {"matches": [
                {"node_id": row["node_id"], "confidence": self.confidence,
                 "reason": "Retries made the consumer apply a delivery twice.",
                 "differences": "The old incident affected a ledger, while this report is about stock.",
                 "past_fix": FIX,
                 "evidence_ids": ["invented-source" if self.bad_quote else next(iter(row["evidence"]))]}
                for row in payload["candidates"]
            ]}
        assert task == "analogy_verify"
        return {"findings": [{"node_id": row["node_id"], "supported": self.supported} for row in payload["matches"]]}


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as session:
        session.add_all([Workspace(id="demo", name="Demo"), Workspace(id="other", name="Other")])
        session.flush()
        for index, (native_id, visibility, kind) in enumerate([
            ("old", "public", "documented"),
            ("private", "internal", "documented"),
            ("same-thread", "public", "documented"),
            ("unapproved", "public", "documented"),
            ("proposal", "public", "proposed"),
        ]):
            artifact = CanonicalArtifact(
                type="ticket", title="Ledger duplicate", source_system="fixture", native_id=native_id,
                native_location=[f"{native_id}.txt"], acl=Acl(visibility=visibility),
                spans=[CanonicalSpan(locator="body", text=QUOTE, file=f"{native_id}.txt")],
            )
            WorkspaceEvidence(session, "demo").write(location="/sources", artifacts=[artifact], embedder=None, directory=[])
            node = Node(id=f"node-{index}", entity_id=f"entity-{index}", workspace_id="demo", version=1,
                        kind="problem", title="Ledger duplicate", acl=artifact.acl.model_dump(),
                        body={"signature": SIGNATURE, "fix_status": kind, "fix": FIX})
            session.add(node)
            session.flush()
            span = session.scalar(select(Span).where(Span.file == f"{native_id}.txt"))
            session.add(NodeSource(workspace_id="demo", node_id=node.id, span_id=span.id, role="stated", quote=QUOTE))
    yield factory
    engine.dispose()


def policy():
    return {"workspace_id": "demo", "repository_id": 41, "delivery_enabled": True,
            "source_links": {"old": "https://github.com/demo/app/issues/9",
                             "private": "https://github.com/demo/app/issues/10",
                             "same-thread": "https://github.com/demo/app/issues/42"}}


def test_gate_excludes_same_issue_private_and_unapproved_sources(sessions):
    delivery = DeliveryPolicy(policy()["source_links"], "https://github.com/demo/app/issues/42")
    with sessions.begin() as session:
        model = Model()
        result = AnalogyEngine(session, "demo", set(), model, Embeddings(), Reranker(), delivery).search(ISSUE)
        assert model.candidates == ["node-0"]
        suggestion, = result["suggestions"]
        assert result["calibrating"] and suggestion["score"] > result["threshold"]
        assert suggestion["citations"][0]["url"] == "https://github.com/demo/app/issues/9"
        assert suggestion["citations"][0]["quote"] == QUOTE
        assert suggestion["past_fix"] == FIX
        for blocked in (Model(confidence=0.05), Model(bad_quote=True), Model(supported=False)):
            assert not AnalogyEngine(session, "demo", set(), blocked, Embeddings(), Reranker(), delivery).search(ISSUE)["suggestions"]


def test_signed_webhook_posts_once_and_stays_silent_below_threshold(sessions):
    settings = Settings(github_webhook_secret="webhook-test", github_analogy_repos={"demo/app": policy()})
    posted = []

    def db():
        with sessions() as session:
            yield session

    def signed(payload, signature=None):
        raw = json.dumps(payload).encode()
        digest = signature or "sha256=" + hmac.new(b"webhook-test", raw, hashlib.sha256).hexdigest()
        return {"content": raw, "headers": {"X-Hub-Signature-256": digest, "X-GitHub-Event": "issues"}}

    opened = {"action": "opened", "repository": {"id": 41, "full_name": "Demo/App"},
              "issue": {"number": 42, "title": "Stock increased twice", "body": ISSUE}}
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        with TestClient(app) as api:
            assert api.post("/webhooks/github", **signed(opened, "sha256=" + "0" * 64)).status_code == 401
            wrong_repository = opened | {"repository": {"id": 99, "full_name": "Demo/App"}}
            assert api.post("/webhooks/github", **signed(wrong_repository)).json()["status"] == "ignored"
            assert api.post("/webhooks/github", **signed(opened)).json()["status"] == "queued"
            assert api.post("/webhooks/github", **signed(opened)).json()["status"] == "duplicate"
            other_issue = opened | {"issue": {"number": 43, "title": "Unmatched", "body": "Unclear symptoms"}}
            assert api.post("/webhooks/github", **signed(other_issue)).json()["status"] == "queued"
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_settings, None)

    def github_response(request):
        assert request.url.host == "api.github.com"
        path = request.url.path
        if path == "/user":
            return httpx.Response(200, json={"id": 99})
        if path == "/repos/demo/app":
            return httpx.Response(200, json={"id": 41, "full_name": "Demo/App"})
        if path == "/repos/demo/app/issues/comments/12/reactions":
            return httpx.Response(200, json=[{"content": "+1", "user": {"id": 7, "type": "User"}}])
        if path == "/repos/demo/app/issues/43/comments":
            assert request.method == "GET"
            return httpx.Response(200, json=[])
        assert path == "/repos/demo/app/issues/42/comments"
        if request.method == "POST":
            body = json.loads(request.content)["body"]
            assert "https://github.com/demo/app/issues/9" in body
            assert "issues/10" not in body and "issues/42" not in body
            posted.append({"id": 12, "user": {"id": 99}, "body": body})
            return httpx.Response(201, json=posted[-1])
        return httpx.Response(200, json=posted)

    with GitHubClient("test", httpx.MockTransport(github_response)) as github:
        assert deliver_one(sessions, settings, github, Model(), Embeddings(), Reranker()) == "posted"
        with sessions.begin() as session:
            job = session.scalar(select(GitHubAnalogyJob).where(GitHubAnalogyJob.issue_number == 42))
            # A retry after the provider accepted the comment must find the existing comment.
            job.status = "queued"
            job.comment_id = None
        assert deliver_one(sessions, settings, github, Model(), Embeddings(), Reranker()) == "posted"
        assert deliver_one(sessions, settings, github, Model(confidence=0.01), Embeddings(), Reranker()) == "no_match"
        assert deliver_one(sessions, settings, github, Model(), Embeddings(), Reranker()) is None
        assert len(posted) == 1
        assert sync_feedback(sessions, settings, github) == 1
        assert sync_feedback(sessions, settings, github) == 1

    with sessions.begin() as session:
        job = session.scalar(select(GitHubAnalogyJob).where(GitHubAnalogyJob.issue_number == 42))
        original = session.get(AnalogySuggestion, ("demo", job.suggestion_id))
        assert gate(session, "demo") == (0.74, True)
        for i in range(4):
            key = f"feedback-{i}"
            session.add(AnalogySuggestion(id=key, workspace_id="demo", node_id=original.node_id,
                                         score=0.9, result_json=original.result_json))
            vote(session, "demo", key, "workspace-ui", False)
        session.flush()
        threshold, calibrating = gate(session, "demo")
        assert threshold > 0.74 and not calibrating
        assert gate(session, "other") == (0.74, True)


def test_workspace_tokens_scope_search_and_feedback(sessions, monkeypatch):
    def db():
        with sessions() as session:
            yield session

    overrides = {get_db: db, ask_client: Model, ask_embedder: Embeddings, analogy_reranker: Reranker}
    app.dependency_overrides.update(overrides)
    monkeypatch.setattr(extraction, "get_settings", lambda: SimpleNamespace(echo_review_tokens={
        "demo": {"workspace_id": "demo"}, "other": {"workspace_id": "other"},
    }))
    try:
        with TestClient(app) as api:
            request = {"problem": ISSUE, "exclude_artifact_ids": ["same-thread"]}
            auth = {"Authorization": "Bearer demo"}
            assert api.post("/analogies/search", json=request).status_code == 401
            response = api.post("/analogies/search", json=request, headers=auth)
            assert response.status_code == 200, response.text
            suggestion = response.json()["suggestions"][0]
            path = f"/analogies/{suggestion['id']}/feedback"
            assert api.post(path, headers={"Authorization": "Bearer other"}, json={"helpful": True}).status_code == 404
            assert api.post(path, headers=auth, json={"helpful": True}).json()["saved"] is True
    finally:
        for key in overrides:
            app.dependency_overrides.pop(key, None)
