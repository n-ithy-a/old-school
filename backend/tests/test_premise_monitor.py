import json
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import extraction
from app.connectors.base import Acl, CanonicalArtifact, CanonicalSpan
from app.db.evidence import Span
from app.db.graph import Edge, Node, NodeSource
from app.db.models import Base, Workspace
from app.db.monitor import MonitorAlert, PremiseCheck
from app.db.session import get_db
from app.engines.premise_monitor import monitor
from app.ingest.service import WorkspaceEvidence
from app.main import app

BASELINE = "Nimbus vendor price remains $0.05 per job."
BUDGET = "The Nimbus operating budget fits only while the Nimbus vendor price stays at $0.05 per job."
DECISION = "Avery approved the Nimbus rollout based on the Nimbus operating budget."
INCREASE = "Nimbus vendor price will increase to $0.08 per job."


def dated(day):
    return datetime(2026, 7, day, tzinfo=timezone.utc)


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as session:
        session.add_all([Workspace(id="a", name="A"), Workspace(id="b", name="B")])
    yield factory
    engine.dispose()


def artifact(key, content, day, *, kind="document", groups=()):
    acl = Acl(visibility="restricted", groups=list(groups)) if groups else Acl(visibility="internal")
    return CanonicalArtifact(type=kind, native_id=key, source_system="fixture", title=key, native_location=[key],
                             acl=acl, created_at=dated(day), spans=[
        CanonicalSpan(locator=f"paragraph:{i}", text=text, file=key) for i, text in enumerate(content)
    ])


def write(session, *artifacts, workspace="a"):
    WorkspaceEvidence(session, workspace).write(location="/fixtures", artifacts=list(artifacts),
                                                 embedder=None, directory=[])


def node(session, key, kind, quote, body, *, version=1, entity=None):
    span = session.scalar(select(Span).where(Span.workspace_id == "a", Span.text == quote))
    assert span is not None
    session.add(Node(id=key, workspace_id="a", entity_id=entity or key, version=version, kind=kind,
                     title=key, body=body, acl={"visibility": "internal", "groups": []}))
    session.flush()
    session.add(NodeSource(workspace_id="a", node_id=key, span_id=span.id, quote=quote, role="stated"))
    return span.id


class StubJudge:
    settings = SimpleNamespace(gemini_judge_model="fast-judge", gemini_extraction_model="second-judge")

    def __init__(self):
        self.calls = []

    def structured(self, *, prompt, task, model, workspace_id, **kwargs):
        assert workspace_id == "a"
        data = json.loads(prompt)
        self.calls.append((task, model, data["new_evidence"]))
        items = []
        evidence = data["new_evidence"]
        for record in data["records"]:
            key = record["id"]
            verdict, quote, confidence = "UNRELATED", None, 0.9
            if key == "Price" and evidence == INCREASE:
                verdict, quote = "CONTRADICTS", INCREASE
                confidence = 0.96 if task == "premise_second_opinion" else 0.72
            if key == "Other cost" and evidence == INCREASE:
                verdict, quote = "CONTRADICTS", "invented quote"
            if key == "revised" and "reopen" in evidence:
                verdict, quote = "RE_DEBATED", evidence
            if key == "Vendor report" and "completed" in evidence:
                verdict, quote = "FULFILLED", evidence
            items.append({"node_id": key, "verdict": verdict, "quote": quote, "confidence": confidence})
        return {"findings": items}


def test_cascading_risk_exact_evidence_permissions_review_and_correction(sessions, monkeypatch):
    with sessions.begin() as session:
        write(session, artifact("plan.md", [BASELINE, BUDGET, DECISION], 1),
              artifact("increase.eml", [INCREASE], 3, kind="email", groups=["finance"]))
        write(session, artifact("different-vendor.md", ["Nimbus vendor price is $4."], 4), workspace="b")
        node(session, "Price", "assumption", BASELINE, {"statement": BASELINE, "criticality": "load_bearing"})
        node(session, "Other cost", "assumption", BUDGET, {"statement": BUDGET, "criticality": "minor"})
        budget_span = node(session, "Budget", "assumption", BUDGET, {"statement": BUDGET, "criticality": "load_bearing"})
        node(session, "Rollout", "decision", DECISION, {"statement": DECISION, "decided_by": ["Avery"]})
        for key, src, dst, kind in [
            ("dependency", "Budget", "Price", "depends_on"), ("reason", "Budget", "Rollout", "justifies"),
            ("cycle", "Price", "Budget", "depends_on"),
        ]:
            session.add(Edge(id=key, workspace_id="a", src_node_id=src, dst_node_id=dst, type=kind,
                             evidence_span_ids=[budget_span]))

    model = StubJudge()
    report = monitor(sessions, "a", model, artifact="increase.eml", now=dated(5))
    assert report == {"evidence_batches": 1, "checks_added": 2, "discarded_checks": 1, "active_alerts": 1}
    assert [call[1] for call in model.calls] == ["fast-judge", "second-judge"]
    with sessions() as session:
        saved = session.scalars(select(MonitorAlert)).one()
        assert saved.node_ids == ["Price", "Budget", "Rollout"]
        assert saved.workspace_id == "a"
        assert session.get(PremiseCheck, ("a", saved.check_id)).quote == INCREASE

    def db():
        with sessions() as session:
            yield session

    monkeypatch.setattr(extraction, "get_settings", lambda: SimpleNamespace(echo_review_tokens={
        "finance": {"workspace_id": "a", "groups": ["finance"], "admin": True},
        "reader": {"workspace_id": "a", "groups": ["finance"]},
        "hidden": {"workspace_id": "a", "admin": True},
        "other": {"workspace_id": "b", "admin": True},
    }))
    app.dependency_overrides[get_db] = db
    auth = lambda key: {"Authorization": f"Bearer {key}"}
    try:
        with TestClient(app) as api:
            assert api.get("/monitor").status_code == 401
            hidden = api.get("/monitor", headers=auth("hidden")).json()
            assert not hidden["decisions"][0]["at_risk"] and hidden["alerts"] == []
            assert api.get("/monitor", headers=auth("other")).json()["alerts"] == []
            board = api.get("/monitor", headers=auth("finance")).json()
            alert, = board["alerts"]
            assert board["decisions"][0]["at_risk"]
            assert alert["owners"] == ["Avery"]
            assert alert["citations"][0]["quote"] == INCREASE
            url = f"/monitor/alerts/{alert['id']}"
            assert api.patch(url, headers=auth("hidden"), json={"review": "dismissed"}).status_code == 404
            assert api.patch(url, headers=auth("reader"), json={"review": "dismissed"}).status_code == 403
            assert api.patch(url, headers=auth("finance"), json={"review": "dismissed"}).status_code == 200
            assert not api.get("/monitor", headers=auth("finance")).json()["decisions"][0]["at_risk"]
            assert monitor(sessions, "a", model, artifact="increase.eml", now=dated(5))["active_alerts"] == 0
            assert api.get("/monitor", headers=auth("finance")).json()["alerts"][0]["review"] == "dismissed"
            with sessions.begin() as session:
                write(session, artifact("increase.eml", ["Correction: the Nimbus vendor price is unchanged."], 3,
                                        kind="email", groups=["finance"]))
            assert api.get("/monitor", headers=auth("finance")).json()["alerts"] == []
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_reopened_decision_superseded_document_and_explicit_commitment(sessions):
    old = "The Nimbus rollout will start in September."
    new = "The Nimbus rollout will start in October."
    promised = "Avery will deliver the vendor report by 2026-07-02."
    debate = "We reopen the October Nimbus rollout timing decision for review."
    completion = "Avery completed the vendor report."
    with sessions.begin() as session:
        write(session, artifact("plan.md", [old, promised], 1), artifact("revision.md", [new], 2),
              artifact("meeting.txt", [debate], 4, kind="meeting"), artifact("delivery.md", [completion], 5))
        node(session, "original", "decision", old, {"statement": old}, entity="decision")
        node(session, "revised", "decision", new, {"statement": new}, version=2, entity="decision")
        node(session, "Vendor report", "commitment", promised,
             {"statement": promised, "promiser": "Avery", "due": "2026-07-02", "strength": "explicit"})
    model = StubJudge()
    report = monitor(sessions, "a", model, artifact="meeting.txt", now=dated(5))
    assert report["active_alerts"] == 3
    with sessions() as session:
        assert {notice.kind for notice in session.scalars(select(MonitorAlert).where(MonitorAlert.active))} == {
            "re_debate", "stale_document", "overdue_commitment",
        }
    assert monitor(sessions, "a", model, artifact="delivery.md", now=dated(6))["active_alerts"] == 2
    with sessions() as session:
        assert not session.scalar(select(MonitorAlert).where(MonitorAlert.kind == "overdue_commitment")).active
