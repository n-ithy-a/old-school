import json
import mailbox
from email.message import EmailMessage
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.connectors.folder import FolderConnector
from app.db.evidence import Person, Span
from app.db.models import Base, Workspace
from app.ingest.service import WorkspaceEvidence
from app.ingest.parse import parse_file


def write(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8")


def test_manifest_isolates_shared_threads_and_never_reads_evaluation_data(tmp_path, monkeypatch):
    root = tmp_path / "artifacts"
    day1 = "chat/slack_export/team/2026-01-01.json"
    day2 = "chat/slack_export/team/2026-01-02.json"
    write(root / day1, json.dumps([
        {"ts": "1767225600.001", "text": "Thread A"},
        {"ts": "1767225600.002", "text": "Thread B"},
    ]))
    write(root / day2, json.dumps([
        {"ts": "1767312000.001", "thread_ts": "1767225600.001", "text": "Reply to A"},
    ]))
    for folder in ("world", "answer_key", "_work"):
        write(tmp_path / folder / "secret.txt", "evaluation-only")
    write(root / "_manifest.jsonl", "\n".join(json.dumps(row) for row in [
        {"artifact_id": "a", "type": "chat_thread", "native_id": "1767225600.001",
         "files": [day1, day2, "../answer_key/secret.txt", "../world/secret.txt", "../_work/secret.txt"],
         "acl": {"visibility": "internal"}},
        {"artifact_id": "b", "type": "chat_thread", "native_id": "1767225600.002",
         "files": [day1], "acl": {"visibility": "restricted", "groups": ["finance"]}},
    ]))
    original_open = Path.open

    def guard(path, *args, **kwargs):
        assert not {"answer_key", "world", "_work"}.intersection(path.resolve().parts)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    connector = FolderConnector(root)
    a, b = connector.read()
    assert [span.text for span in a.spans] == ["Thread A", "Reply to A"]
    assert [span.text for span in b.spans] == ["Thread B"]
    assert len(connector.warnings) == 3
    assert not b.acl.allows(groups={"engineering"}, member=True)
    assert b.acl.allows(groups={"finance"}, member=True)


def test_two_workspaces_can_import_same_path_without_sharing_rows(tmp_path):
    path = tmp_path / "decision.md"
    write(path, "The first decision.\n\nThe second paragraph.")
    connector = FolderConnector(tmp_path)
    artifacts = connector.read()
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    class TrackingEmbedder:
        def __init__(self):
            self.inputs = []

        def embed(self, texts):
            self.inputs.extend(texts)
            return [[0.25] * 384 for _ in texts]

    embedder = TrackingEmbedder()
    with Session(engine) as session:
        session.add_all([Workspace(id="a", name="A"), Workspace(id="b", name="B")])
        session.commit()
        a, b = (WorkspaceEvidence(session, id_) for id_ in ("a", "b"))
        args = dict(location=str(tmp_path), artifacts=artifacts, embedder=embedder,
                    directory=[{"email": "ops@example.test", "name": "Ops"}])
        assert a.write(**args).spans == 2
        assert a.write(**args).unchanged == 1
        assert len(embedder.inputs) == 2
        assert b.list_artifacts() == []
        write(path, "A different workspace's evidence.\n\nIts second paragraph.")
        b.write(**(args | {"artifacts": connector.read()}))
        session.commit()
        assert len(embedder.inputs) == 4
        assert a.list_artifacts()[0].id != b.list_artifacts()[0].id
        assert {row.workspace_id for row in session.scalars(select(Span))} == {"a", "b"}
        assert set(session.scalars(select(Span.text).where(Span.workspace_id == "a"))) == {
            "The first decision.", "The second paragraph.",
        }
        assert set(session.scalars(select(Span.text).where(Span.workspace_id == "b"))) == {
            "A different workspace's evidence.", "Its second paragraph.",
        }
        assert {row.workspace_id for row in session.scalars(select(Person))} == {"a", "b"}


def test_partial_source_formats_and_mail_quote_removal(tmp_path):
    write(tmp_path / "notes.txt", "[00:00:00] A: Keep the plan.\n[00:00:10] B: Agreed.")
    write(tmp_path / "meeting.vtt", "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n<v A>Keep the plan.</v>")
    write(tmp_path / "reply.eml", "From: A <a@example.test>\nMessage-ID: <today>\n\nNew message.\n> Old message.")
    write(tmp_path / "rows.json", '{"lastSeen": {"$date": "2026-01-01T00:00:00Z"}, "custom": "value"}')
    write(tmp_path / "other", "Some readable evidence.")
    write(tmp_path / "_manifest.jsonl", "\n".join(json.dumps({"artifact_id": file, "files": [file], "type": kind})
                                                   for file, kind in [
        ("notes.txt", "meeting"), ("meeting.vtt", "meeting"), ("reply.eml", "email_thread"),
        ("rows.json", "db_record"), ("other", "other"),
    ]))
    artifacts = {a.native_id: a for a in FolderConnector(tmp_path).read()}
    assert [span.speaker for span in artifacts["notes.txt"].spans] == ["A", "B"]
    assert artifacts["meeting.vtt"].spans[0].text == "Keep the plan."
    assert artifacts["reply.eml"].spans[0].text == "New message."
    assert "custom: value" in artifacts["rows.json"].spans[0].text
    assert artifacts["other"].spans[0].text == "Some readable evidence."


def test_mailbox_ticket_exports_and_mongo_seeds(tmp_path):
    box_file = tmp_path / "archive.mbox"
    box = mailbox.mbox(box_file)
    message = EmailMessage()
    message["Message-ID"] = "<first@example.test>"
    message.set_content("Current message.\n> Quoted message.")
    box.add(message)
    box.close()
    assert parse_file(box_file, box_file.name, "email")[0].text == "Current message."

    ticket = tmp_path / "issues.json"
    write(ticket, '{"issues": [{"number": 42, "body": "Incident", "comments": [{"body": "Fixed it"}]}]}')
    assert parse_file(ticket, ticket.name, "ticket")[1].text == "Fixed it"
    jira = tmp_path / "jira.csv"
    write(jira, "key,summary\nOPS-1,An incident\n")
    assert "summary: An incident" in parse_file(jira, jira.name, "ticket")[0].text

    seeds = tmp_path / "seeds"
    write(seeds / "incidents.json", '[{"_id":"a","someDate":{"$date":"2026-01-01"}},{"_id":"b","counter":1}]')
    a, b = FolderConnector(seeds, mongo_seeds=True).read()
    assert a.type == b.type == "db_record"
    assert a.native_id != b.native_id
    assert '"$date": "2026-01-01"' in a.spans[0].text
