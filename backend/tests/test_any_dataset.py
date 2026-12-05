"""Any dataset in the documented format imports, extracts and answers with no code changes, and stays isolated.

Uses the Brightwater Clinics fixture (demo/second-company) next to a second company's workspace.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.connectors.folder import FolderConnector
from app.db.evidence import Span
from app.db.graph import Node
from app.db.models import Base, Workspace
from app.engines.answer import AskRequest, answer
from app.extract.extractor import run_workspace
from app.ingest.service import WorkspaceEvidence
from app.retrieval.hybrid import WorkspaceRetrieval

FIXTURE = Path(__file__).resolve().parents[2] / "demo" / "second-company" / "artifacts"
OTHER = "Northwind moved the shipment event bus to Ripplestream because it was the cheapest managed option."


class StubModel:
    """Extracts one decision per batch and answers by quoting the first retrieved span verbatim."""

    settings = SimpleNamespace(extraction_model="stub", judge_model="stub", llm_api_key="stub")

    def __init__(self):
        self.workspaces = set()

    def structured(self, *, task, prompt, workspace_id, **options):
        self.workspaces.add(workspace_id)
        payload = json.loads(prompt)
        if task == "extract":
            span = payload["spans"][0]
            citation = {"span_id": span["id"], "quote": span["text"]}
            return {"decisions": [{"ref": "d", "title": payload["title"][:80], "statement": span["text"],
                                   "citations": [citation]}],
                    "assumptions": [], "problems": [], "commitments": [], "conflicts": [], "events": [],
                    "glossary": []}
        if task == "link_records":
            return {"verdict": "different", "candidate_id": None}
        if task in {"rewrite_ask", "expand_ask_search"}:
            return {"query": payload.get("question", "") or "autoclave"}
        if task == "draft_answer":
            evidence = payload["evidence"]
            return {"claims": [{"text": item["text"], "citations": [{"span_id": item["span_id"], "quote": item["text"]}]}
                               for item in evidence[:2]]}
        if task == "verify_answer":
            return {"verdicts": [{"claim_id": row["claim_id"], "supported": True} for row in payload["claims"]]}
        raise AssertionError(f"unexpected task {task}")


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as session:
        session.add_all([Workspace(id="northwind", name="Northwind"), Workspace(id="brightwater", name="Brightwater")])
    yield factory
    engine.dispose()


def test_second_company_imports_extracts_and_answers_in_isolation(sessions, tmp_path):
    # Workspace 1: another company's evidence, in the same format.
    other = tmp_path / "artifacts"
    (other / "docs").mkdir(parents=True)
    (other / "docs" / "adr.md").write_text(f"# ADR\n\n{OTHER}\n", encoding="utf-8")
    (other / "_manifest.jsonl").write_text(json.dumps({
        "artifact_id": "NW-1", "type": "document", "source_system": "docs", "native_id": "",
        "files": ["artifacts/docs/adr.md"], "created_at": "2026-02-10", "author": "a@northwind.example",
        "participants": [], "acl": {"visibility": "internal", "groups": []}}) + "\n", encoding="utf-8")

    for workspace, root in (("northwind", other), ("brightwater", FIXTURE)):
        connector = FolderConnector(root)
        artifacts = connector.read()
        assert not connector.warnings, connector.warnings
        with sessions.begin() as session:
            WorkspaceEvidence(session, workspace).write(location=str(connector.root), artifacts=artifacts,
                                                        embedder=None, directory=connector.directory(artifacts))

    with sessions() as session:
        spans = session.scalars(select(Span).where(Span.workspace_id == "brightwater")).all()
        assert len({span.artifact_id for span in spans}) == 9  # every fixture artifact, all formats
        assert not any("Ripplestream" in span.text for span in spans)

    model = StubModel()
    assert run_workspace(sessions, "brightwater", model, None)["extracted"] == 9
    assert model.workspaces == {"brightwater"}
    with sessions() as session:
        nodes = session.scalars(select(Node).where(Node.workspace_id == "brightwater")).all()
        assert nodes and all(node.workspace_id == "brightwater" for node in nodes)

        result = answer(AskRequest(question="Which autoclave vendor did we choose, and why Steamline?"),
                        WorkspaceRetrieval(session, "brightwater", {"clinic-ops", "front-desk"}), model, None)
        assert result["claims"], result
        cited = {cite["span_id"] for claim in result["claims"] for cite in claim["citations"]}
        owned = {span.id for span in session.scalars(select(Span).where(Span.workspace_id == "brightwater"))}
        assert cited <= owned
        assert not any("Ripplestream" in claim["text"] for claim in result["claims"])

        # And the reverse: Northwind never sees Brightwater evidence.
        leak = answer(AskRequest(question="Steamline autoclave repair guarantee"),
                      WorkspaceRetrieval(session, "northwind", set()), model, None)
        assert not any("Steamline" in claim["text"] for claim in leak["claims"])
