import os
from uuid import uuid4

from fastapi.testclient import TestClient
from pymongo import MongoClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.extraction import Viewer, viewer
from app.connectors.mongodb import Mapping, map_record, suggest
from app.db.analogy import AnalogyFeedback, AnalogySuggestion
from app.db.evidence import Artifact, Span
from app.db.graph import Edge, ExtractionRun, GlossaryEntry, Node, NodeSource
from app.db.models import Base, Workspace
from app.db.monitor import MonitorAlert, PremiseCheck
from app.db.session import get_db
from app.ingest.service import WorkspaceEvidence
from app.jobs.mongo_sync import approved_source, sync_once
from app.main import app


MAPPING = """stream: ops.incidents
title: header
created_at: event.when
author: {field: event.email, resolve: identity}
body_template: "{{header}} | {{event.notes}}"
acl: {visibility: internal}
"""


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as session:
        session.add_all([Workspace(id="a", name="A"), Workspace(id="b", name="B")])
    yield factory
    engine.dispose()


@pytest.fixture
def postgres_sessions():
    uri = os.environ.get("ECHO_TEST_POSTGRES_URL")
    if not uri:
        pytest.skip("local PostgreSQL with migrated Echo schema required")
    engine = create_engine(uri)
    with engine.connect() as connection, connection.begin() as transaction:
        factory = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        workspace = uuid4().hex
        with factory.begin() as session:
            session.add(Workspace(id=workspace, name="MongoDB stream rollback fixture"))
        factory.test_workspace = workspace
        try:
            yield factory
        finally:
            transaction.rollback()
    engine.dispose()


def test_sample_mapping_has_only_schema_and_acl_fails_closed():
    docs = [{"_id": 4, "summary": "Sensitive original title", "notes": "Secret original description",
             "permissions": {"visibility": "internal", "groups": ["ops"]}}]
    proposal = suggest("ops.incidents", docs)
    assert "Sensitive original" not in str(proposal)
    assert "Secret original" not in str(proposal)
    mapping = Mapping.from_yaml(proposal["yaml"])
    artifact = map_record(mapping, docs[0])
    assert artifact.acl.allows(groups={"ops"}, member=True)
    assert not artifact.acl.allows(groups={"sales"}, member=True)
    assert map_record(mapping, {"_id": 5, "summary": "Missing permissions"}).acl.visibility == "private"
    with pytest.raises(ValueError):
        Mapping.from_yaml("stream: admin.users\nbody_template: '{{_id}}'")


def seed_graph(session, target, survivor):
    ws = target.workspace_id
    span = session.scalar(select(Span).where(Span.workspace_id == ws, Span.artifact_id == target.id))
    retained = session.scalar(select(Span).where(Span.workspace_id == ws, Span.artifact_id == survivor.id))
    node = Node(workspace_id=ws, id="test-node", entity_id="test-entity", version=1, kind="problem",
                title=target.metadata_json["title"], body={}, acl={"visibility": "internal", "groups": []})
    session.add(node)
    session.flush()
    for item in (span, retained):
        session.add(NodeSource(workspace_id=ws, node_id=node.id, span_id=item.id, quote=item.text, role="stated"))
    for artifact in (target, survivor):
        session.add(ExtractionRun(workspace_id=ws, artifact_id=artifact.id, cache_key="fixture", output={}, applied=True))
    check = PremiseCheck(workspace_id=ws, id="test-check", node_id=node.id, span_id=span.id,
                         verdict="CONTRADICTS", confidence=.9, quote=span.text, model="fixture")
    suggestion = AnalogySuggestion(workspace_id=ws, id="test-suggestion", node_id=node.id, score=.9, result_json={})
    session.add_all([check, suggestion, Edge(workspace_id=ws, src_node_id=node.id, dst_node_id=node.id,
                    type="depends_on", evidence_span_ids=[retained.id])])
    session.flush()
    session.add(MonitorAlert(workspace_id=ws, target_node_id=node.id, check_id=check.id, kind="decision_at_risk",
                             node_ids=[node.id], span_ids=[span.id]))
    session.add(AnalogyFeedback(workspace_id=ws, suggestion_id=suggestion.id, helpful=True))
    session.add(GlossaryEntry(workspace_id=ws, artifact_id=target.id, key="fixture", term="ops",
                              normalized_concept="operations", examples=[]))


def test_delete_preview_cascade_permissions_and_resync(sessions):
    mapping = Mapping.from_yaml(MAPPING)
    removed, kept = [map_record(mapping, {"_id": n, "header": name, "event": {"notes": "evidence"}})
                     for n, name in enumerate(("First report", "Other report"))]
    scope = {}
    for workspace in ("a", "b"):
        with sessions.begin() as session:
            source = approved_source(session, workspace, mapping)
            evidence = WorkspaceEvidence(session, workspace)
            evidence.write(location=mapping.stream, artifacts=[removed, kept], embedder=None,
                           directory=[], source_kind="mongodb")
            scope[workspace] = evidence.artifact_id(source.id, removed), evidence.artifact_id(source.id, kept)
            session.flush()
            seed_graph(session, *(session.get(Artifact, (workspace, key)) for key in scope[workspace]))

    def database():
        with sessions() as session:
            yield session

    saved = app.dependency_overrides.copy()
    app.dependency_overrides.update({get_db: database, viewer: lambda: Viewer(workspace_id="a")})
    deleted, retained = scope["a"]
    try:
        with TestClient(app) as client:
            assert client.delete(f"/artifacts/{deleted}").status_code == 403
            app.dependency_overrides[viewer] = lambda: Viewer(workspace_id="a", admin=True)
            assert client.get(f"/artifacts/{scope['b'][0]}/cascade").status_code == 404
            preview = client.get(f"/artifacts/{deleted}/cascade").json()["removed"]
            assert preview == {"spans": 1, "nodes": 1, "node_sources": 2, "edges": 1, "monitor_alerts": 1,
                               "premise_checks": 1, "glossary": 1, "extraction_runs": 1, "analogy_suggestions": 1,
                               "analogy_feedback": 1, "artifacts_to_reextract": 1}
            assert client.delete(f"/artifacts/{deleted}").json()["removed"] == preview
            assert client.get(f"/artifacts/{deleted}/cascade").status_code == 404
            assert [row["id"] for row in client.get("/sources").json()["artifacts"]] == [retained]
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)
    with sessions.begin() as session:
        stats = WorkspaceEvidence(session, "a").write(location=mapping.stream, artifacts=[removed], embedder=None,
                                                       directory=[], source_kind="mongodb")
        assert stats.artifacts == 0 and session.get(Artifact, ("a", deleted)) is None
        assert session.get(Node, ("a", "test-node")) is None
        assert session.get(Node, ("b", "test-node")) is not None
        pending, = list(session.scalars(select(ExtractionRun).where(ExtractionRun.workspace_id == "a")))
        assert pending.artifact_id == retained and not pending.applied


@pytest.mark.skipif(not os.getenv("ECHO_TEST_MONGO_URI"), reason="local MongoDB replica set required")
@pytest.mark.parametrize('database', ['sessions', 'postgres_sessions'])
def test_real_change_stream(request, database):
    sessions = request.getfixturevalue(database)
    workspace = getattr(sessions, "test_workspace", "a")
    name = "fixture_" + uuid4().hex
    mapping = Mapping.from_yaml(MAPPING.replace("ops.incidents", f"echo_test.{name}"))
    with MongoClient(os.environ["ECHO_TEST_MONGO_URI"], timeoutMS=8000) as client:
        records = client.echo_test[name]
        try:
            records.insert_one({"_id": "first", "header": "Existing record", "event": {"notes": "Existing evidence"}})
            with sessions.begin() as session:
                source_id = approved_source(session, workspace, mapping).id
            assert sync_once(sessions, client, workspace, source_id, None)["upserts"] == 1
            assert sync_once(sessions, client, workspace, source_id, None)["upserts"] == 0
            records.insert_one({"_id": "later", "header": "New record", "event": {"notes": "New evidence"}})
            assert sync_once(sessions, client, workspace, source_id, None)["upserts"] == 1
            records.update_one({"_id": "later"}, {"$set": {"event.notes": "Corrected evidence"}})
            assert sync_once(sessions, client, workspace, source_id, None)["upserts"] == 1
            with sessions.begin() as session:
                artifacts = {row.metadata_json["title"]: row for row in session.scalars(select(Artifact).where(Artifact.workspace_id == workspace))}
                corrected_span = session.scalar(select(Span).where(
                    Span.workspace_id == workspace, Span.artifact_id == artifacts["New record"].id,
                ))
                assert "Corrected evidence" in corrected_span.text
                seed_graph(session, artifacts["New record"], artifacts["Existing record"])
            records.delete_one({"_id": "later"})
            impact = sync_once(sessions, client, workspace, source_id, None)["removed"]
            assert impact["artifacts"] == impact["nodes"] == impact["spans"] == 1
            assert sync_once(sessions, client, workspace, source_id, None)["removed"] == {}
            records.delete_one({"_id": "first"})
            assert sync_once(sessions, client, workspace, source_id, None, reconcile=True)["removed"]["artifacts"] == 1
        finally:
            records.drop()
