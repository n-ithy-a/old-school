import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import extraction
from app.connectors.base import Acl, CanonicalArtifact, CanonicalSpan
from app.db.graph import ExtractionRun, Node, NodeSource
from app.db.models import Base, Workspace
from app.db.session import get_db
from app.extract.extractor import run_workspace
from app.ingest.service import WorkspaceEvidence
from app.main import app


class StubModel:
    settings = SimpleNamespace(extraction_model="extract-model", judge_model="judge-model")

    def __init__(self, bad_quote=False):
        self.calls = []
        self.bad_quote = bad_quote

    def structured(self, *, task, prompt, workspace_id, **options):
        self.calls.append((workspace_id, task))
        payload = json.loads(prompt)
        if task == "link_records":
            return {"verdict": "updates", "candidate_id": payload["candidates"][0]["id"]}
        span = payload["spans"][0]
        quote = span["text"]
        citation = {"span_id": span["id"], "quote": "not on record" if self.bad_quote else quote}
        return {
            "decisions": [{"ref": "d", "title": "Renewal plan", "statement": quote, "citations": [citation]}],
            "assumptions": [] if "capacity" not in quote else [{
                "ref": "a", "title": "Adequate capacity", "statement": "The existing service can handle demand.",
                "type": "capacity", "stated_explicitly": False, "criticality": "load_bearing",
                "decision_refs": ["d"], "citations": [citation],
            }],
            "problems": [], "commitments": [], "conflicts": [], "events": [],
            "glossary": [{"term": "capacity", "normalized_concept": "available throughput",
                          "citations": [citation]}] if "capacity" in quote else [],
        }


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as session:
        session.add_all([Workspace(id="a", name="Company A"), Workspace(id="b", name="Company B")])
    yield factory
    engine.dispose()


def artifact(native_id, day, text, acl=None):
    return CanonicalArtifact(
        type="document", title=f"Notes {native_id}", native_id=native_id, source_system="folder",
        created_at=datetime(2026, 1, day, tzinfo=timezone.utc), acl=acl or Acl(visibility="internal"),
        native_location=[f"{native_id}.md"],
        spans=[CanonicalSpan(locator="paragraph:0", text=text, file=f"{native_id}.md")],
    )


def seed(factory, workspace_id, *artifacts):
    with factory.begin() as session:
        WorkspaceEvidence(session, workspace_id).write(location="/evidence", artifacts=list(artifacts),
                                                        embedder=None, directory=[])


def test_extract_review_and_scope_versions(sessions, monkeypatch):
    seed(sessions, "a",
         artifact("later", 3, "Renew for six months."),
         artifact("first", 1, "Renew for a year because existing capacity is adequate."),
         artifact("limited", 4, "Do not renew this contract.", Acl(visibility="restricted", groups=["finance"])))
    seed(sessions, "b", artifact("first", 2, "Cancel the subscription."))
    model = StubModel()
    assert run_workspace(sessions, "a", model, None) == {"extracted": 3, "unchanged": 0}
    calls = list(model.calls)
    assert calls == [("a", "extract"), ("a", "extract"), ("a", "link_records"), ("a", "extract")]
    assert run_workspace(sessions, "a", model, None) == {"extracted": 0, "unchanged": 3}
    assert model.calls == calls
    run_workspace(sessions, "b", model, None)

    def db():
        with sessions() as session:
            yield session

    monkeypatch.setattr(extraction, "get_settings", lambda: SimpleNamespace(echo_review_tokens={
        "review-a": {"workspace_id": "a", "groups": [], "admin": True},
        "finance-a": {"workspace_id": "a", "groups": ["finance"]},
        "review-b": {"workspace_id": "b"},
    }))
    app.dependency_overrides[get_db] = db
    try:
        with TestClient(app) as api:
            assert api.get("/extraction/records").status_code == 401
            assert api.get("/extraction/records", headers={"Authorization": "Bearer incorrect"}).status_code == 401
            a = {"Authorization": "Bearer review-a"}
            view = api.get("/extraction/records", headers=a).json()
            assert "Do not renew this contract." not in json.dumps(view)
            decisions = [entry for entry in view["records"] if entry["versions"][0]["kind"] == "decision"]
            assert len(decisions) == 1
            versions = decisions[0]["versions"]
            assert [version["version"] for version in versions] == [2, 1]
            assert [version["citations"][0]["file"] for version in versions] == ["later.md", "first.md"]
            assert view["edges"][0]["type"] == "justifies"
            finance = api.get("/extraction/records", headers={"Authorization": "Bearer finance-a"}).json()
            assert "Do not renew" in json.dumps(finance)
            other = api.get("/extraction/records", headers={"Authorization": "Bearer review-b"}).json()
            assert [entry["versions"][0]["body"]["statement"] for entry in other["records"]] == ["Cancel the subscription."]

            term = api.get("/extraction/glossary", headers=a).json()["entries"][0]
            edit = {"concept": "rated throughput", "approved": True}
            assert api.patch(f"/extraction/glossary/{term['id']}", json=edit,
                             headers={"Authorization": "Bearer finance-a"}).status_code == 403
            assert api.patch(f"/extraction/glossary/{term['id']}", json=edit, headers=a).json() == edit
    finally:
        app.dependency_overrides.clear()


def test_model_change_does_not_reextract_applied_artifacts_unless_forced(sessions):
    seed(sessions, "a", artifact("first", 1, "Renew for a year."))
    original = StubModel()
    assert run_workspace(sessions, "a", original, None) == {"extracted": 1, "unchanged": 0}

    replacement = StubModel()
    replacement.settings = SimpleNamespace(extraction_model="new-model", judge_model="new-judge")
    assert run_workspace(sessions, "a", replacement, None) == {"extracted": 0, "unchanged": 1}
    assert replacement.calls == []

    assert run_workspace(sessions, "a", replacement, None, force=True) == {"extracted": 1, "unchanged": 0}
    assert replacement.calls


def test_uncited_output_is_filtered_and_corrections_remove_stale_nodes(sessions):
    seed(sessions, "a", artifact("first", 1, "Renew for a year."))

    class MixedCitationModel(StubModel):
        def structured(self, *, task, prompt, workspace_id, **options):
            result = super().structured(task=task, prompt=prompt, workspace_id=workspace_id, **options)
            span = json.loads(prompt)["spans"][0]
            result["events"] = [{"ref": "renewal", "title": "Renewal discussed", "type": "renewal",
                                 "description": "Renew for a year.",
                                 "citations": [{"span_id": span["id"], "quote": span["text"]}]}]
            return result

    run_workspace(sessions, "a", MixedCitationModel(bad_quote=True), None)
    with sessions() as session:
        run = session.scalars(select(ExtractionRun)).one()
        assert run.output["discarded_items"] == 1
        assert session.scalars(select(Node.kind)).all() == ["event"]
        assert session.scalars(select(NodeSource.quote)).all() == ["Renew for a year."]
    seed(sessions, "a", artifact("first", 1, "Correction: renew for a month."))
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Node)) == 0
        assert session.scalar(select(func.count()).select_from(NodeSource)) == 0
    assert run_workspace(sessions, "a", StubModel(), None)["extracted"] == 1


def test_remaining_record_types_keep_provenance_and_problem_uses_signature(sessions):
    quote = "A queue backed up. Rae committed to raising its limit; Kai objected. Processing resumed at noon."
    seed(sessions, "a", artifact("incident", 1, quote))

    class IncidentModel(StubModel):
        def structured(self, *, prompt, **options):
            span = json.loads(prompt)["spans"][0]
            source = {"citations": [{"span_id": span["id"], "quote": quote}]}
            return {
                "decisions": [], "assumptions": [], "glossary": [],
                "problems": [{"ref": "p", "title": "Queue backlog", "fix_status": "proposed",
                              "signature": {"component_class": "work queue", "failure_mode": "backpressure"}, **source}],
                "commitments": [{"ref": "c", "title": "Raise the limit", "promiser": "Rae",
                                 "statement": "Raise the queue limit", "strength": "explicit", **source}],
                "conflicts": [{"ref": "f", "title": "Queue limit disagreement", "topic": "Queue limit",
                               "positions": [{"person": "Kai", "position": "Objected to raising the limit"}], **source}],
                "events": [{"ref": "e", "title": "Processing resumed", "type": "recovery",
                            "description": "Processing resumed at noon", **source}],
            }

    class Embedder:
        def embed(self, texts):
            assert texts == ["work queue | backpressure", "Raise the limit",
                             "Queue limit disagreement", "Processing resumed"]
            return [[0.1] * 384 for _ in texts]

    run_workspace(sessions, "a", IncidentModel(), Embedder())
    with sessions() as session:
        nodes = session.scalars(select(Node)).all()
        sources = session.scalars(select(NodeSource)).all()
        assert {node.kind for node in nodes} == {"problem", "commitment", "conflict", "event"}
        assert {node.id for node in nodes} == {source.node_id for source in sources}
        assert {source.quote for source in sources} == {quote}
