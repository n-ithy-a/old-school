"""A second company's dataset (tests/fixtures/lumen_dataset) imports with no code changes."""
import json
import shutil
from pathlib import Path

import pytest
from bson import json_util
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.connectors.base import Acl
from app.connectors.folder import FolderConnector, find_manifest
from app.connectors.mongo import MongoConnector, load_seed_files
from app.db import session as db_session
from app.db.evidence import Artifact, Person, Span
from app.db.graph import ExtractionRun, Node, NodeSource
from app.db.models import Base, LLMUsage, Workspace
from app.ingest.__main__ import main
from app.ingest.service import content_hash
from app.ingest.validate import validate_dataset

FIXTURE = Path(__file__).parent / "fixtures" / "lumen_dataset"
SECRET = "LUMEN-ANSWER-KEY"


@pytest.fixture
def sessions(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as session:
        session.add(Workspace(id="lumen", name="Lumen Grid"))
    monkeypatch.setattr(db_session, "SessionLocal", factory)
    yield factory
    engine.dispose()


@pytest.fixture
def copy(tmp_path):
    target = tmp_path / "dataset"
    shutil.copytree(FIXTURE, target)
    return target


def count(session, model, **filters):
    statement = select(func.count()).select_from(model)
    for name, value in filters.items():
        statement = statement.where(getattr(model, name) == value)
    return session.scalar(statement)


class FakeMongo:
    """The pymongo calls MongoConnector makes, over the fixture's seed files parsed as real BSON values."""

    def __init__(self, seeds: Path):
        self.data = {}
        for name in json.loads((seeds / "README.json").read_text(encoding="utf-8"))["collections"]:
            database, collection = name.split(".", 1)
            documents = json_util.loads((seeds / f"{name}.json").read_text(encoding="utf-8"))
            self.data.setdefault(database, {})[collection] = documents

    def list_database_names(self):
        return ["admin", "local", *self.data]

    def __getitem__(self, database):
        data = self.data[database]
        return type("Db", (), {
            "list_collection_names": lambda _self: list(data),
            "__getitem__": lambda _self, name: type("Collection", (), {
                "find": lambda _self: type("Cursor", (), {
                    "sort": lambda _self, key, direction: sorted(data[name], key=lambda doc: doc[key]),
                })(),
            })(),
        })()


def test_fixture_dataset_validates(copy):
    report = validate_dataset(copy)
    assert report.ok, report.render()
    assert "ACL groups: billing-squad, field-ops, finance" in report.info
    assert any("all_mail.mbox" in warning for warning in report.warnings)


def test_validation_reports_manifest_and_layout_errors(copy):
    manifest = copy / "artifacts" / "_manifest.jsonl"
    rows = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    rows[0]["files"] = ["artifacts/docs/missing.md"]
    rows[1]["type"] = "podcast"
    rows[2]["acl"] = {"visibility": "secret", "groups": []}
    rows[3]["native_id"] = "GRID-999"
    rows[4]["artifact_id"] = rows[5]["artifact_id"]
    del rows[6]["author"]
    rows[7]["files"] = ["answer_key/answers.json"]
    manifest.write_text("".join(json.dumps(row) + "\n" for row in rows) + "not json\n", encoding="utf-8")
    (copy / "seeds" / "mongo" / "grid.substations.json").unlink()
    errors = "\n".join(validate_dataset(copy).errors)
    for expected in ["file artifacts/docs/missing.md does not exist", "unknown type 'podcast'",
                     "acl needs visibility", "native_id GRID-999 not found", "appears 2 times", "missing author",
                     "answer_key/answers.json is outside", "not JSON", "grid.substations.json listed in README.json"]:
        assert expected in errors
    assert SECRET not in errors
    assert not validate_dataset(copy / "artifacts").ok  # Not a dataset root.


def test_import_uses_only_the_manifest_for_identity_and_access(sessions, capsys):
    assert main(["import", str(FIXTURE), "--workspace", "lumen", "--mongo-files", "--no-embeddings"]) == 0
    out = capsys.readouterr().out
    assert "Result: OK" in out and "not in manifest, imported as restricted: email/all_mail.mbox" in out
    with sessions() as session:
        artifacts = {artifact.native_id: artifact for artifact in session.scalars(select(Artifact))}
        manifest_ids = {json.loads(line)["artifact_id"] for line in
                        (FIXTURE / "artifacts" / "_manifest.jsonl").read_text(encoding="utf-8").splitlines()}
        assert manifest_ids <= set(artifacts)
        acl = {key: Acl.model_validate(artifact.metadata_json["acl"]) for key, artifact in artifacts.items()}
        assert acl["LG-CHAT-1"] == Acl(visibility="internal", groups=["field-ops"])
        assert acl["LG-CHAT-2"] == Acl(visibility="internal", groups=["billing-squad"])
        assert acl["LG-TKT-3"] == Acl(visibility="restricted", groups=["finance"])
        assert acl["LG-DB-1"] == Acl(visibility="internal")
        unlisted = {key for key in artifacts if not key.startswith("LG-")}
        assert unlisted == {"email/all_mail.mbox", "grid.substations#SUB-9"}
        assert all(acl[key] == Acl() for key in unlisted)
        assert artifacts["LG-MAIL-1"].metadata_json["type"] == "email"
        assert artifacts["LG-MAIL-1"].native_location == [
            "email/2026-03-04_smart-meter-vendor_001/01.eml", "email/2026-03-04_smart-meter-vendor_001/02.eml"]
        assert artifacts["LG-MEET-2"].metadata_json["title"] == "Tariff review"
        assert count(session, Person, workspace_id="lumen") == 3
        texts = [span.text for span in session.scalars(select(Span))]
        assert any("Decision: replace the breaker on Thursday." in text for text in texts)
        assert any("North-7 breaker swap: Thursday." in text for text in texts)
        assert not any(SECRET in text for text in texts)

    assert main(["import", str(FIXTURE), "--workspace", "lumen", "--mongo-files", "--no-embeddings"]) == 0
    out = capsys.readouterr().out
    assert "artifacts: 0 new, 0 changed, 11 unchanged" in out and "artifacts: 0 new, 0 changed, 2 unchanged" in out
    assert "imported as restricted: grid.substations#SUB-9" in out


def test_dry_run_reports_changes_without_writing(sessions, capsys):
    assert main(["import", str(FIXTURE), "--workspace", "lumen", "--no-mongo", "--dry-run"]) == 0
    assert "dry run: nothing written" in capsys.readouterr().out
    with sessions() as session:
        assert count(session, Artifact) == 0


def test_mongodb_and_seed_files_produce_identical_artifacts():
    manifest = find_manifest(FIXTURE / "artifacts")
    from_files = load_seed_files(FIXTURE / "seeds" / "mongo", manifest).artifacts
    from_mongo = MongoConnector(FakeMongo(FIXTURE / "seeds" / "mongo"), manifest).load().artifacts
    assert [content_hash(artifact) for artifact in from_files] == [content_hash(artifact) for artifact in from_mongo]
    listed = next(artifact for artifact in from_mongo if artifact.native_id == "LG-DB-1")
    assert listed.source_system == "mongodb:grid.substations" and listed.acl == Acl(visibility="internal")
    assert "lastInspection: 2026-02-20T00:00:00+00:00" in listed.spans[0].text


def test_import_reads_only_the_collections_the_dataset_declares(sessions, capsys, monkeypatch):
    server = FakeMongo(FIXTURE / "seeds" / "mongo")
    server.data["other"] = {"customers": [{"_id": "X-1", "name": "Another company's record"}]}
    monkeypatch.setattr("pymongo.MongoClient", lambda *args, **kwargs: server)
    assert main(["import", str(FIXTURE), "--workspace", "lumen", "--no-embeddings", "--mongo-uri", "mongodb://x"]) == 0
    with sessions() as session:
        systems = set(session.scalars(select(Artifact.source_system).where(Artifact.source_type == "db_record")))
    assert systems == {"mongodb:grid.substations"}


def test_artifacts_folder_alone_imports_without_the_dataset_root(tmp_path):
    loaded = FolderConnector(FIXTURE / "artifacts").load()
    assert loaded.warnings == []
    assert {artifact.native_id for artifact in loaded.artifacts if artifact.native_id.startswith("LG-")} == {
        f"LG-{kind}" for kind in ["DOC-1", "CHAT-1", "CHAT-2", "TKT-1", "TKT-2", "TKT-3", "MAIL-1", "MEET-1",
                                  "MEET-2", "HR-1"]}


def test_workspace_list_reset_and_delete(sessions, capsys, monkeypatch):
    main(["import", str(FIXTURE), "--workspace", "lumen", "--mongo-files", "--no-embeddings"])
    with sessions.begin() as session:
        span = session.scalars(select(Span)).first()
        node = Node(workspace_id="lumen", entity_id="e", version=1, kind="decision", title="t", body={},
                    acl={"visibility": "internal", "groups": []})
        session.add(node)
        session.flush()
        session.add(NodeSource(workspace_id="lumen", node_id=node.id, span_id=span.id, quote=span.text[:5],
                               role="stated"))
        session.add(ExtractionRun(workspace_id="lumen", artifact_id=span.artifact_id, cache_key="k", output={},
                                  applied=True))
        session.add(LLMUsage(workspace_id="lumen", task="extract", model="m"))
    capsys.readouterr()
    assert main(["list-workspaces"]) == 0
    out = capsys.readouterr().out
    assert "Lumen Grid" in out and "artifacts 13" in out and "records 1" in out

    assert main(["reset-workspace", "--workspace", "lumen", "--yes"]) == 0
    with sessions() as session:
        assert (count(session, Node), count(session, NodeSource), count(session, ExtractionRun)) == (0, 0, 0)
        assert count(session, Artifact) == 13 and count(session, LLMUsage) == 1

    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main(["delete-workspace", "--workspace", "lumen"]) == 1
    assert "Pass --yes" in capsys.readouterr().err
    with sessions() as session:
        assert count(session, Workspace) == 1
    assert main(["delete-workspace", "--workspace", "lumen", "--yes"]) == 0
    with sessions() as session:
        assert [count(session, model) for model in (Workspace, Artifact, Span, Person, LLMUsage)] == [0, 0, 0, 0, 0]
    with pytest.raises(SystemExit):
        main(["reset-workspace", "--workspace", "lumen", "--yes"])


def test_no_dataset_specific_names_in_application_code():
    app = Path(__file__).parents[1] / "app"
    source = "\n".join(path.read_text(encoding="utf-8").casefold() for path in app.rglob("*.py"))
    for name in ["northwind", "lumen", "kestrel", "platform-eng", "cs-team", "proj-"]:
        assert name not in source
