import json
from datetime import datetime, timezone
from types import SimpleNamespace

import docx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import extraction
from app.api.ask import ask_client, ask_embedder
from app.connectors.base import Acl
from app.connectors.folder import FolderConnector
from app.db.evidence import Artifact, Person, Span
from app.db.models import Base, LLMUsage, Workspace
from app.db.session import get_db
from app.ingest.embeddings import FakeEmbedder
from app.ingest.parse import timestamp
from app.ingest.service import WorkspaceEvidence
from app.llm.client import LLMClient
from app.llm.fake import FakeLLMClient
from app.main import app

SECRET = "The expected answer is forty two."


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def minimal_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


@pytest.fixture
def dataset(tmp_path):
    root = tmp_path / "dataset"
    artifacts = root / "artifacts"
    slack = artifacts / "slack"
    write(slack / "users.json", json.dumps([{"id": "U1", "profile": {"real_name": "Ana Diaz"}},
                                            {"id": "U2", "name": "bo"}]))
    write(slack / "channels.json", json.dumps([{"id": "C1", "name": "platform"}]))
    write(slack / "groups.json", json.dumps([{"id": "G1", "name": "leadership"}]))
    write(slack / "platform" / "2026-01-05.json", json.dumps([
        {"ts": "1767600000.000100", "user": "U1", "text": "Should we move billing to the queue?"},
        {"ts": "1767600060.000200", "thread_ts": "1767600000.000100", "user": "U2", "text": "Yes, <@U1> agreed."},
        {"ts": "1767603600.000300", "user": "U2", "text": "Unrelated standup note."},
    ]))
    write(slack / "platform" / "2026-01-06.json", json.dumps([
        {"ts": "1767690000.000400", "thread_ts": "1767600000.000100", "user": "U1", "text": "Moved as decided."},
    ]))
    write(slack / "leadership" / "2026-01-07.json", json.dumps([
        {"ts": "1767780000.000500", "user": "U1", "text": "Private budget discussion."},
    ]))
    write(artifacts / "email" / "budget.eml", "From: Ana Diaz <ana@example.com>\nTo: Bo <bo@example.com>\n"
          "Subject: Budget freeze\nDate: Mon, 12 Jan 2026 10:00:00 +0000\nMessage-ID: <b1@example.com>\n\n"
          "We are freezing the vendor budget until March.\n")
    write(artifacts / "email" / "thread.mbox",
          "From ana@example.com Mon Jan 12 10:00:00 2026\nFrom: Ana <ana@example.com>\nSubject: Hiring\n"
          "Date: Mon, 12 Jan 2026 10:00:00 +0000\n\nWe pause hiring.\n\n"
          "From bo@example.com Tue Jan 13 10:00:00 2026\nFrom: Bo <bo@example.com>\nSubject: Re: Hiring\n"
          "Date: Tue, 13 Jan 2026 10:00:00 +0000\n\nUnderstood.\n")
    write(artifacts / "meetings" / "2026-01-20_planning.vtt",
          "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n<v Ana Diaz>We ship the queue Friday.</v>\n\n"
          "00:00:04.000 --> 00:00:06.000\n<v Bo>Agreed.</v>\n")
    write(artifacts / "meetings" / "2026-01-20_planning_notes.md",
          "---\ntitle: Planning sync\ndate: 2026-01-20T15:00:00Z\n---\n# Planning sync\n\nDecision: ship Friday.\n")
    write(artifacts / "meetings" / "2026-01-21_retro.txt", "Ana: The rollout went well.\nBo: Latency dropped.\n")
    write(artifacts / "docs" / "design.md", "# Queue design\n\nBilling events go through the queue.\n")
    document = docx.Document()
    document.add_heading("Vendor policy", 0)
    document.add_paragraph("Vendors are reviewed every quarter.")
    (artifacts / "docs").mkdir(parents=True, exist_ok=True)
    document.save(artifacts / "docs" / "policy.docx")
    (artifacts / "docs" / "report.pdf").write_bytes(minimal_pdf("Quarterly uptime was high."))
    write(artifacts / "github" / "github_issues.json", json.dumps([{
        "number": 7, "title": "Queue retries", "body": "Retries double charge.", "user": {"login": "bo"},
        "created_at": "2026-01-08T09:00:00Z",
        "comments": [{"user": {"login": "ana"}, "body": "Fixed with idempotency keys.",
                      "created_at": "2026-01-09T09:00:00Z"}],
    }]))
    write(artifacts / "jira" / "jira_export.csv",
          "Issue key,Summary,Status,Created,Reporter,Description,Comment,Comment\n"
          "OPS-1,Disk alert,Done,2026-01-10 08:00,Bo,Disk filled on db-1.,"
          "2026-01-10 09:00;Ana;Rotated logs.,2026-01-11 09:00;Bo;Confirmed.\n")
    write(artifacts / "hr" / "hr_export.csv", "employee_id,name,email,department,title,manager\n"
          "E1,Ana Diaz,ana@example.com,Platform,Staff Engineer,E9\n")
    write(artifacts / "answer_key" / "answers.md", SECRET)
    write(artifacts / "answer_key" / "nested" / "more.json", json.dumps([{"answer": SECRET}]))
    write(artifacts / "world" / "people.md", SECRET)
    write(artifacts / "_work" / "scratch.md", SECRET)
    write(artifacts / "private" / "skip.md", "Excluded by the user.")
    write(root / "answer_key" / "key.json", json.dumps({"answer": SECRET}))
    write(root / "seeds" / "mongo" / "incidents.json", json.dumps([
        {"_id": {"$oid": "65a"}, "title": "Cache outage", "created_at": {"$date": "2026-01-15T00:00:00Z"},
         "summary": "Cache nodes evicted hot keys.", "acl": {"visibility": "internal"}},
        {"_id": {"$oid": "65b"}, "title": "Secret incident", "summary": "No ACL so restricted."},
    ]))
    return root


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as session:
        session.add(Workspace(id="w", name="W"))
    yield factory
    engine.dispose()


def test_every_source_type_produces_spans(dataset):
    loaded = FolderConnector(dataset / "artifacts", exclude=["private"]).load()
    assert loaded.warnings == []
    by_type = {}
    for artifact in loaded.artifacts:
        assert artifact.spans, artifact.native_id
        by_type.setdefault(artifact.type, []).append(artifact)
    assert {kind: len(items) for kind, items in by_type.items()} == {
        "chat": 3, "email": 2, "meeting": 2, "document": 3, "ticket": 2, "hr": 1,
    }
    thread = next(a for a in by_type["chat"] if a.extra["thread_ts"] == "1767600000.000100")
    assert [span.text for span in thread.spans] == [
        "Should we move billing to the queue?", "Yes, @Ana Diaz agreed.", "Moved as decided."]
    assert thread.native_location == ["slack/platform/2026-01-05.json", "slack/platform/2026-01-06.json"]
    assert thread.spans[0].speaker == "Ana Diaz" and thread.spans[0].ts == timestamp("1767600000.000100")
    private = next(a for a in by_type["chat"] if a.extra["channel"] == "leadership")
    assert private.acl == Acl(visibility="restricted", groups=["slack:leadership"])
    planning = next(a for a in by_type["meeting"] if "planning" in a.native_id)
    assert planning.title == "Planning sync"
    assert planning.native_location == ["meetings/2026-01-20_planning.vtt", "meetings/2026-01-20_planning_notes.md"]
    assert planning.spans[0].speaker == "Ana Diaz"
    assert planning.spans[0].ts == datetime(2026, 1, 20, 15, 0, 1, tzinfo=timezone.utc)
    texts = " ".join(span.text for artifact in loaded.artifacts for span in artifact.spans)
    for expected in ["Vendors are reviewed every quarter.", "Quarterly uptime was high.", "Rotated logs.",
                     "Fixed with idempotency keys.", "We pause hiring.", "Latency dropped."]:
        assert expected in texts
    assert by_type["hr"][0].acl.visibility == "restricted"
    assert [person.name for person in loaded.directory] == ["Ana Diaz"]


def test_default_excludes_never_read_evaluation_material(dataset, sessions):
    loaded = FolderConnector(dataset).load()
    for artifact in loaded.artifacts:
        assert not any(part in {"answer_key", "world", "_work"} for path in artifact.native_location
                       for part in path.split("/"))
        assert all(SECRET not in span.text for span in artifact.spans)
    assert {"artifacts/answer_key", "artifacts/world", "artifacts/_work", "answer_key"} <= set(loaded.skipped)
    with sessions.begin() as session:
        WorkspaceEvidence(session, "w").write(location=str(dataset), artifacts=loaded.artifacts, embedder=None,
                                              directory=loaded.directory)
    with sessions() as session:
        locations = [path for artifact in session.scalars(select(Artifact)) for path in artifact.native_location]
        assert locations and not any("answer_key" in path for path in locations)
        assert not session.scalar(select(func.count()).select_from(Span).where(Span.text.contains(SECRET)))


def test_manifest_defines_artifacts_and_cannot_reach_evaluation_folders(dataset):
    write(dataset / "artifacts" / "email" / "budget" / "02.eml",
          "From: Bo <bo@example.com>\nSubject: Re: Budget freeze\nDate: Tue, 13 Jan 2026 10:00:00 +0000\n"
          "Message-ID: <b2@example.com>\n\nAcknowledged.\n")
    (dataset / "artifacts" / "email" / "budget.eml").replace(dataset / "artifacts" / "email" / "budget" / "01.eml")
    rows = [
        {"artifact_id": "ART-1", "type": "email_thread", "source_system": "email", "native_id": "",
         "files": ["artifacts/email/budget/01.eml", "artifacts/email/budget/02.eml"], "created_at": "2026-01-12",
         "author": "ana@example.com", "acl": {"visibility": "internal", "groups": []}},
        {"artifact_id": "ART-2", "type": "ticket", "source_system": "tickets", "native_id": "OPS-1",
         "files": ["artifacts/jira/jira_export.csv"], "created_at": "2026-01-10",
         "acl": {"visibility": "restricted", "groups": []}},
        {"artifact_id": "ART-3", "type": "hr_export", "source_system": "hris", "native_id": "",
         "files": ["artifacts/hr/hr_export.csv"], "created_at": "2026-01-31",
         "acl": {"visibility": "restricted", "groups": ["hr"]}},
        {"artifact_id": "ART-4", "type": "chat_thread", "source_system": "slack", "native_id": "",
         "files": ["artifacts/slack/platform/2026-01-05.json"], "created_at": "2026-01-05",
         "acl": {"visibility": "internal", "groups": ["platform"]}},
        {"artifact_id": "ART-5", "type": "db_record", "source_system": "mongodb:incidents", "native_id": "65b",
         "files": ["seeds/mongo/incidents.json"], "created_at": "2026-01-16",
         "acl": {"visibility": "internal", "groups": []}},
        {"artifact_id": "LEAK", "type": "document", "files": ["artifacts/answer_key/answers.md"]},
        {"artifact_id": "ESCAPE", "type": "document", "files": ["../answer_key/key.json"]},
    ]
    write(dataset / "artifacts" / "_manifest.jsonl", "\n".join(json.dumps(row) for row in rows))
    loaded = FolderConnector(dataset / "artifacts").load()
    by_id = {artifact.native_id: artifact for artifact in loaded.artifacts}
    thread = by_id["ART-1"]
    assert (thread.type, thread.title, thread.author) == ("email", "Budget freeze", "ana@example.com")
    assert [span.text for span in thread.spans] == ["We are freezing the vendor budget until March.", "Acknowledged."]
    assert thread.created_at == datetime(2026, 1, 12, 10, tzinfo=timezone.utc)
    assert by_id["ART-2"].acl == Acl() and by_id["ART-2"].title.startswith("OPS-1")
    assert by_id["ART-3"].acl == Acl(visibility="restricted", groups=["hr"])
    # Both platform threads on the listed day file belong to the entry.
    assert len(by_id["ART-4"].spans) == 4 and by_id["ART-4"].acl.groups == ["platform"]
    # Unlisted evidence stays importable but restricted.
    unlisted = [artifact for artifact in loaded.artifacts if not artifact.native_id.startswith("ART-")]
    assert unlisted and all(artifact.acl == Acl() for artifact in unlisted)
    assert "LEAK" not in by_id and "ESCAPE" not in by_id
    assert sum("Manifest path rejected" in warning for warning in loaded.warnings) == 2
    assert all(SECRET not in span.text for artifact in loaded.artifacts for span in artifact.spans)

    seeds = FolderConnector(dataset / "seeds" / "mongo", manifest=dataset / "artifacts" / "_manifest.jsonl")
    records = {artifact.native_id: artifact for artifact in seeds.load_mongo_seeds().artifacts}
    assert records["ART-5"].acl.visibility == "internal" and records["incidents.json#65a"].acl == Acl()


def test_mongo_seeds_convert_extended_json_and_default_to_restricted(dataset):
    loaded = FolderConnector(dataset / "seeds" / "mongo").load_mongo_seeds()
    outage, secret = loaded.artifacts
    assert (outage.source_system, outage.type, outage.native_id) == ("mongodb:incidents", "db_record",
                                                                      "incidents.json#65a")
    assert outage.created_at == datetime(2026, 1, 15, tzinfo=timezone.utc)
    assert outage.acl.visibility == "internal" and secret.acl == Acl()
    assert "Cache nodes evicted hot keys." in outage.spans[0].text


def test_reimport_is_idempotent_and_stores_embeddings_and_people(dataset, sessions):
    loaded = FolderConnector(dataset / "artifacts").load()
    embedder = FakeEmbedder()
    with sessions.begin() as session:
        first = WorkspaceEvidence(session, "w").write(location="x", artifacts=loaded.artifacts, embedder=embedder,
                                                      directory=loaded.directory)
    with sessions.begin() as session:
        again = WorkspaceEvidence(session, "w").write(location="x", artifacts=loaded.artifacts, embedder=embedder,
                                                      directory=loaded.directory)
    assert first.artifacts == len(loaded.artifacts) and first.embedded == first.spans
    assert (again.artifacts, again.replaced, again.unchanged, again.spans) == (0, 0, len(loaded.artifacts), 0)
    with sessions() as session:
        assert all(len(span.embedding) == 384 for span in session.scalars(select(Span)))
        assert session.scalar(select(Person.name)) == "Ana Diaz"


def test_cli_imports_folder_and_seeds_together(dataset, sessions, monkeypatch, capsys):
    from app.db import session as db_session
    from app.ingest.__main__ import main

    monkeypatch.setattr(db_session, "SessionLocal", sessions)
    assert main(["folder", str(dataset / "artifacts"), "--workspace", "w", "--mongo-seeds",
                 str(dataset / "seeds" / "mongo"), "--exclude", "private", "--no-embeddings"]) == 0
    out = capsys.readouterr().out
    assert "chat: 3 artifacts" in out and "db_record: 2 artifacts" in out and "excluded: answer_key" in out
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Artifact).where(Artifact.source_system.startswith("mongodb:"))) == 2
        assert not session.scalar(select(func.count()).select_from(Span).where(Span.text.contains("Excluded by")))


def test_gemini_client_logs_usage_per_workspace(sessions):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text=json.dumps({"ok": True}), usage_metadata=SimpleNamespace(
            prompt_token_count=30, candidates_token_count=4, thoughts_token_count=6, cached_content_token_count=10))

    sdk = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    client = LLMClient(sessions, settings=SimpleNamespace(gemini_extraction_model="extract-model"), sdk=sdk)
    assert client.structured(workspace_id="w", task="t", system="s", prompt="p", schema={"type": "object"}) == {"ok": True}
    assert calls[0]["model"] == "extract-model"
    assert calls[0]["config"].response_json_schema == {"type": "object"}
    with sessions() as session:
        usage = session.scalars(select(LLMUsage)).one()
        assert (usage.workspace_id, usage.input_tokens, usage.output_tokens, usage.cache_read) == ("w", 30, 10, 10)


def test_unconfigured_client_reports_missing_key_through_ask(dataset, sessions, monkeypatch):
    client = LLMClient(sessions, settings=SimpleNamespace(gemini_api_key=None))
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        client.structured(task="t", system="s", prompt="{}", schema={})


def test_imported_folder_answers_with_resolvable_citations(dataset, sessions, monkeypatch):
    loaded = FolderConnector(dataset / "artifacts").load()
    with sessions.begin() as session:
        WorkspaceEvidence(session, "w").write(location="x", artifacts=loaded.artifacts, embedder=None, directory=[])

    def handler(task, payload):
        if task == "draft_answer":
            span = next(item for item in payload["evidence"] if "freezing" in item["text"])
            quote = "freezing the vendor budget until March"
            return {"claims": [{"text": "The vendor budget is frozen until March.",
                                "citations": [{"span_id": span["span_id"], "quote": quote}]}]}
        return {"verdicts": [{"claim_id": 0, "supported": True}]}

    def db():
        with sessions() as session:
            yield session

    model = FakeLLMClient(handler)
    monkeypatch.setattr(extraction, "get_settings", lambda: SimpleNamespace(
        echo_review_tokens={"t": {"workspace_id": "w"}}))
    app.dependency_overrides.update({get_db: db, ask_client: lambda: model, ask_embedder: lambda: None})
    try:
        with TestClient(app) as api:
            headers = {"Authorization": "Bearer t"}
            body = api.post("/ask", json={"question": "What happened to the vendor budget?"}, headers=headers).json()
            citation, = body["claims"][0]["citations"]
            span = api.get(f"/evidence/spans/{citation['span_id']}", headers=headers).json()
            assert citation["quote"] in span["text"] and span["file"] == "email/budget.eml"
            assert [task for _, task, _ in model.calls] == ["draft_answer", "verify_answer"]
            assert {workspace for workspace, _, _ in model.calls} == {"w"}
    finally:
        app.dependency_overrides.clear()


def test_markdown_spans_drop_emphasis_markers_so_quotes_match(tmp_path):
    from app.ingest.parse import parse_markdown

    path = tmp_path / "notes.md"
    path.write_text("---\ntitle: Steering\n---\n## Steering\n- **Replica: approved.** Launch `mid-August`.\n",
                    encoding="utf-8")
    parsed = parse_markdown(path, "notes.md")
    assert parsed.title == "Steering"
    assert parsed.spans[-1].text == "## Steering\n- Replica: approved. Launch mid-August."
