import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.extraction import Viewer, viewer
from app.connectors.folder import FolderConnector
from app.db.models import Base, Workspace
from app.db.session import get_db
from app.engines.answer import AskRequest
from app.eval.dataset import Case, Dataset, Reveal, Target, matches
from app.eval.harness import run
from app.eval.scoring import Scores
from app.ingest.service import WorkspaceEvidence
from app.main import app


FIXTURE = Path(__file__).resolve().parents[2] / "demo" / "evaluation"


class FixtureEmbedder:
    def embed(self, texts):
        return [[1.0] + [0.0] * 383 for _ in texts]


class FixtureModel:
    settings = SimpleNamespace(gemini_extraction_model="fixture", gemini_judge_model="fixture",
                               gemini_analogy_model="fixture")

    def structured(self, *, task, prompt, **kwargs):
        data = json.loads(prompt)
        assert "expected" not in data
        if task == "expand_ask_search":
            return {"query": data["question"]}
        if task in {"verify_answer", "eval_faithfulness"}:
            return {"verdicts": [{"claim_id": claim["claim_id"], "supported": claim["claim"] in claim["quotes"]}
                                 for claim in data["claims"]]}
        if task == "eval_baseline" and data["task"] == "alert":
            return {"findings": []}
        question = data["question"]
        if "Moon" in question:
            return {"claims": []}
        term = "inventory digest" if "inventory digest" in question else "dispatcher records"
        selected = next(item for item in data["evidence"] if term in item["text"])
        quote = selected["text"]
        if task == "eval_baseline" and term == "dispatcher records":
            quote = "A fabricated quote."
        return {"claims": [{"text": selected["text"], "citations": [{"span_id": selected["span_id"], "quote": quote}]}]}


def test_paired_splits_and_workspace_scoreboard():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    dataset = Dataset(FIXTURE)
    connector = FolderConnector(FIXTURE / "artifacts")
    with pytest.raises(ValueError, match="select the artifacts directory"):
        FolderConnector(FIXTURE)
    embedder = FixtureEmbedder()
    with factory.begin() as session:
        session.add_all([Workspace(id=key, name=key) for key in ("benchmark", "other")])
        session.flush()
        WorkspaceEvidence(session, "benchmark").write(location=str(FIXTURE), artifacts=connector.read(),
                                                      embedder=embedder, directory=[])
        for split in ("dev", "test"):
            run(session, "benchmark", (), dataset, split, "Demo fixture", FIXTURE / "reviewed-questions.json",
                FixtureModel(), embedder, None, provider_label="Offline fixture")

    def db():
        with factory() as session:
            yield session

    previous = app.dependency_overrides.copy()
    app.dependency_overrides.update({get_db: db, viewer: lambda: Viewer(workspace_id="benchmark", admin=True)})
    try:
        with TestClient(app) as client:
            response = client.get("/eval/runs")
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == "no-store"
            test_run, = response.json()["runs"]
            assert test_run["split"] == "test"
            assert test_run["skipped_scenarios"] == 1
            assert test_run["scored"] == 3
            assert test_run["reviewed_questions"] == 2
            assert "A fabricated quote." not in response.text
            echo = {row["metric"]: row["percent"] for row in test_run["echo"]}
            baseline = {row["metric"]: row["percent"] for row in test_run["baseline"]}
            assert echo == {"False-alert rate": 0, "Abstention accuracy": 100, "Citation precision": 100,
                            "Cited answer rate": 100, "Faithfulness": 100}
            assert baseline == {**echo, "Citation precision": 0, "Cited answer rate": 0, "Faithfulness": 0}
            dev_run, = client.get("/eval/runs?split=dev").json()["runs"]
            assert dev_run["split"] == "dev" and dev_run["scored"] == 2
            app.dependency_overrides[viewer] = lambda: Viewer(workspace_id="other", admin=True)
            assert client.get("/eval/runs").json() == {"runs": []}
            app.dependency_overrides[viewer] = lambda: Viewer(workspace_id="benchmark")
            assert client.get("/eval/runs").status_code == 403
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
        engine.dispose()


def test_match_uses_path_and_normalized_overlap_or_structured_record_content():
    quote = "Supplier pricing exceeds the approved per-seat budget beginning in June."
    refs = (Reveal("broken", ("updates/supplier.txt",), quote),
            Reveal("staff", ("hr/employees.csv",), "", ("employee id 4", "department operations")))
    assert matches({"file": r"artifacts\updates\supplier.txt",
                    "quote": "PRICING EXCEEDS   the approved per-seat budget"}, refs)
    assert not matches({"file": "old/supplier.txt", "quote": quote}, refs)
    assert not matches({"file": "updates/supplier.txt", "quote": "pricing"}, refs)
    assert matches({"file": "hr/employees.csv", "quote": "employee id: 4; department: Operations"}, refs)
    assert not matches({"file": "hr/employees.csv", "quote": "employee id: 9; department: Operations"}, refs)


def test_risk_and_analogy_metrics_count_misses_and_false_positives():
    evidence = (Reveal("updated", ("changes.txt",), "The supplier increased rates by forty percent."),)
    new = {"file": "changes.txt", "quote": evidence[0].quote}
    old = Reveal("earlier", ("historic.txt",), "An atomic write prevented duplicate delivery.")
    request = AskRequest(question="Evaluate the new update")
    scores = Scores()
    scores.record(Case("risk", "cascading_assumption_break", request,
                       (Target("Migration", evidence), Target("Contract", evidence)), evidence), [
        {"title": "Migration", "kind": "decision_at_risk", "citations": [new]},
        {"title": "Unrelated", "kind": "decision_at_risk", "citations": [new]},
    ])
    scores.record(Case("analogy", "recurring_problem", request, (Target("", (old,)),), evidence), [
        {"kind": "analogy", "citations": [new]},
        {"kind": "analogy", "citations": [{"file": "historic.txt", "quote": old.quote}]},
    ])
    metrics = {row["metric"]: row for row in scores.report()}
    assert metrics["At-risk F1"]["numerator"] == 2
    assert metrics["At-risk F1"]["denominator"] == 4
    assert metrics["At-risk recall"]["percent"] == 50
    assert metrics["Recall@1"]["percent"] == 0
    assert metrics["Recall@3"]["percent"] == 100
    assert metrics["Mean reciprocal rank"]["percent"] == 50
