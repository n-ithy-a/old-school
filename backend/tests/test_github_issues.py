"""GitHub issues: seed script, connector sync, dedupe, versions, ACL and the signed webhook (no network)."""

import hashlib
import hmac
import importlib.util
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import github_issues as github_issues_api
from app.api import github_webhook
from app.api.extraction import Viewer, viewer
from app.config import Settings, get_settings
from app.connectors.base import Acl, CanonicalArtifact, CanonicalSpan
from app.connectors.github_issues import GitHubClient, GitHubError, GitHubEvidence, header, split_header, sync, to_artifact
from app.db.evidence import Artifact, Span
from app.db.graph import Node, NodeSource
from app.db.models import Base, Workspace
from app.db.session import get_db
from app.ingest.service import WorkspaceEvidence
from app.main import app

TOKEN = "ghp_test_token_that_must_never_leak_0123456789"
SECRET = "webhook-secret-for-tests"
REPO = "acme/northwind-issues"
ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("seed_github", ROOT / "infra" / "seed_github.py")
seed_github = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed_github)

BODY = "Recreating `shipment-events` with one partition per carrier.\r\n\r\nKeyed by `carrier_id` so ordering holds — ü ✓\n"
SEEDS = [
    {"number": 1, "key": "PLAT-101", "title": "Per-carrier partitions", "body": BODY, "user": {"login": "dano"},
     "labels": [{"name": "platform"}, {"name": "event-bus"}], "state": "closed",
     "created_at": "2025-10-14T15:05:00+00:00",
     "comments": [{"user": {"login": "priya.r"}, "body": "Fine by me.\n", "created_at": "2025-10-14T16:10:00+00:00"}]},
    {"number": 2, "key": "ETA-104", "title": "ETA drift", "body": "ETA drifts by 9 minutes.", "user": {"login": "mo"},
     "labels": [{"name": "eta"}], "state": "open", "created_at": "2025-11-02T09:00:00+00:00", "comments": []},
]


class FakeGitHub:
    """An in-memory GitHub REST API with pagination (page size 2), `since`, and an auth check."""

    def __init__(self, private=True, page_size=2):
        self.issues: dict[int, dict] = {}
        self.comments: dict[int, list[dict]] = {}
        self.labels: set[str] = set()
        self.private, self.page_size = private, page_size
        self.calls: list[tuple[str, str]] = []
        self.clock = 0

    def tick(self) -> str:
        self.clock += 1
        return f"2026-01-01T00:00:{self.clock:02d}Z"

    def add(self, number, title, body, state="open", comments=(), labels=()):
        stamp = self.tick()
        self.issues[number] = {"number": number, "title": title, "body": body, "state": state, "user": {"login": "bot"},
                               "labels": [{"name": n} for n in labels], "created_at": stamp, "updated_at": stamp,
                               "html_url": f"https://github.com/{REPO}/issues/{number}", "comments": len(comments)}
        self.comments[number] = [{"body": text, "user": {"login": "bot"}, "created_at": stamp} for text in comments]

    def edit(self, number, **changes):
        self.issues[number].update(changes, updated_at=self.tick())

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == f"Bearer {TOKEN}"
        self.calls.append((request.method, request.url.path))
        path, method = request.url.path, request.method
        query = parse_qs(urlparse(str(request.url)).query)
        base = f"/repos/{REPO}"
        if path == base:
            return httpx.Response(200, json={"full_name": REPO, "private": self.private,
                                             "html_url": f"https://github.com/{REPO}"})
        if path == f"{base}/labels":
            if method == "POST":
                self.labels.add(json.loads(request.content)["name"])
                return httpx.Response(201, json={})
            return httpx.Response(200, json=[{"name": n} for n in sorted(self.labels)])
        if path == f"{base}/issues" and method == "POST":
            data = json.loads(request.content)
            number = max(self.issues, default=0) + 1
            self.add(number, data["title"], data["body"], labels=data.get("labels", []))
            return httpx.Response(201, json=self.issues[number])
        if path == f"{base}/issues":
            since = query.get("since", [None])[0]
            rows = sorted((i for i in self.issues.values() if not since or i["updated_at"] >= since),
                          key=lambda i: i["updated_at"])
            page = int(query.get("page", ["1"])[0])
            chunk = rows[(page - 1) * self.page_size: page * self.page_size]
            headers = {}
            if page * self.page_size < len(rows):
                nxt = f"https://api.github.com{base}/issues?state=all&page={page + 1}" + (f"&since={since}" if since else "")
                headers["link"] = f'<{nxt}>; rel="next"'
            return httpx.Response(200, json=chunk, headers=headers)
        parts = path[len(base) + 1:].split("/")
        number = int(parts[1])
        if len(parts) == 2:
            if number not in self.issues:
                return httpx.Response(404, json={"message": "Not Found"})
            if method == "PATCH":
                self.edit(number, **json.loads(request.content))
            return httpx.Response(200, json=self.issues[number])
        if method == "POST":
            stamp = self.tick()
            self.comments[number].append({"body": json.loads(request.content)["body"], "user": {"login": "bot"},
                                          "created_at": stamp})
            self.issues[number].update(comments=len(self.comments[number]), updated_at=stamp)
            return httpx.Response(201, json={})
        return httpx.Response(200, json=self.comments[number])

    def client(self) -> GitHubClient:
        return GitHubClient(TOKEN, httpx.Client(base_url="https://api.github.com",
                                                transport=httpx.MockTransport(self.handler)))


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as session:
        session.add(Workspace(id="nw", name="Northwind"))
    return factory


def seeded() -> FakeGitHub:
    github = FakeGitHub()
    seed_github.seed(github.client(), REPO, SEEDS, log=lambda *_: None)
    return github


def test_header_round_trip_keeps_original_text_byte_identical():
    text = header(key="PLAT-101", author="dano", created="2025-10-14T15:05:00+00:00") + BODY
    meta, original = split_header(text)
    assert original == BODY and original.encode() == BODY.encode()
    assert meta == {"key": "PLAT-101", "author": "dano", "created": "2025-10-14T15:05:00+00:00"}
    assert split_header("no header\n") == ({}, "no header\n")
    artifact = to_artifact(REPO, {"number": 1, "title": "T", "body": text}, [], private=False)
    assert artifact.spans[1].text == BODY and artifact.spans[1].speaker == "dano"
    assert artifact.created_at == datetime(2025, 10, 14, 15, 5, tzinfo=timezone.utc)


def test_seed_dry_run_makes_no_calls(tmp_path, capsys, monkeypatch):
    seeds = tmp_path / "issues.json"
    seeds.write_text(json.dumps(SEEDS), encoding="utf-8")
    monkeypatch.setattr(seed_github, "GitHubClient", lambda *a, **k: pytest.fail("dry run must not call GitHub"))
    assert seed_github.main(["--repo", REPO, "--dry-run", "--seeds", str(seeds)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"repo": REPO, "dry_run": True, "issues": 2, "comments": 1, "closed": 1,
                   "labels": ["eta", "event-bus", "platform"]}


def test_seed_is_idempotent_and_preserves_bodies():
    github = FakeGitHub()
    first = seed_github.seed(github.client(), REPO, SEEDS, log=lambda *_: None)
    assert first == {"issues_created": 2, "issues_existing": 0, "comments_created": 1, "comments_existing": 0,
                     "labels_created": 3, "closed": 1}
    again = seed_github.seed(github.client(), REPO, SEEDS, log=lambda *_: None)
    assert again == {"issues_created": 0, "issues_existing": 2, "comments_created": 0, "comments_existing": 1,
                     "labels_created": 0, "closed": 0}
    assert split_header(github.issues[1]["body"])[1] == BODY
    assert split_header(github.comments[1][0]["body"]) == (
        {"key": "PLAT-101:c0", "author": "priya.r", "created": "2025-10-14T16:10:00+00:00"}, "Fine by me.\n")
    assert github.issues[1]["state"] == "closed" and github.issues[2]["state"] == "open"


def test_rate_limit_waits_for_retry_after(monkeypatch):
    waits, responses = [], [httpx.Response(429, headers={"retry-after": "3"}), httpx.Response(200, json={"ok": 1})]
    monkeypatch.setattr("app.connectors.github_issues.time.sleep", waits.append)
    client = GitHubClient(TOKEN, httpx.Client(base_url="https://api.github.com",
                                              transport=httpx.MockTransport(lambda request: responses.pop(0))))
    assert client.json("/repos/x/y") == {"ok": 1} and waits == [3.0]


def test_incremental_sync_uses_since_and_follows_pages(sessions):
    github = seeded()
    github.add(3, "Third", "Plain issue without a header.")
    github.calls.clear()
    with sessions.begin() as session:
        result = sync(session, "nw", REPO, github.client())
    assert (result["created"], result["updated"], result["issues_imported"]) == (3, 0, 3)
    assert github.calls.count(("GET", f"/repos/{REPO}/issues")) == 2  # 3 issues, page size 2: Link next followed
    with sessions.begin() as session:
        assert sync(session, "nw", REPO, github.client())["unchanged"] <= 1  # `since` is inclusive of the cursor
    github.edit(2, title="ETA drift (confirmed)")
    github.calls.clear()
    with sessions.begin() as session:
        result = sync(session, "nw", REPO, github.client())
    assert result["updated"] == 1 and result["created"] == 0
    assert ("GET", f"/repos/{REPO}/issues/1/comments") not in github.calls  # issue 1 not refetched
    with sessions() as session:
        keys = {row.metadata_json["native_id"] for row in session.scalars(select(Artifact))}
        source = GitHubEvidence(session, "nw", REPO).source()
        assert keys == {"PLAT-101", "ETA-104", f"{REPO}#3"}
        assert source.config["cursor"] == github.issues[2]["updated_at"] and source.config["last_sync_at"]
        assert set(source.config["pending"]) >= {row.id for row in session.scalars(select(Artifact))}


def folder_ticket(session):
    """The PLAT-101 ticket as the folder import stores it (tickets/github_issues.json)."""
    file = "tickets/github_issues.json"
    artifact = CanonicalArtifact(
        type="ticket", title="PLAT-101: Per-carrier partitions", created_at=datetime(2025, 10, 14, tzinfo=timezone.utc),
        author="dano", acl=Acl(visibility="internal"), source_system="tickets", native_id="PLAT-101",
        native_location=[file], spans=[CanonicalSpan(locator="record:PLAT-101", text=BODY, file=file)])
    WorkspaceEvidence(session, "nw").write(location="dataset/tickets", artifacts=[artifact], embedder=None, directory=[])
    return session.scalar(select(Artifact)).id


def test_dedupes_folder_import_in_place_keeping_path_and_acl(sessions):
    with sessions.begin() as session:
        original = folder_ticket(session)
    github = seeded()
    with sessions.begin() as session:
        result = sync(session, "nw", REPO, github.client())
    # ETA-104 is new; PLAT-101 is the seeded copy of the folder ticket: linked, not re-spanned or re-extracted.
    assert (result["created"], result["linked"], result["updated"]) == (1, 1, 0)
    assert result["changed_artifacts"] == 1
    with sessions() as session:
        rows = list(session.scalars(select(Artifact)))
        assert len(rows) == 2 and original in {row.id for row in rows}
        plat = session.get(Artifact, ("nw", original))
        assert plat.metadata_json["native_location"] == ["tickets/github_issues.json"]
        assert plat.metadata_json["acl"]["visibility"] == "internal"
        assert plat.metadata_json["labels"] == ["platform", "event-bus"]
        assert plat.metadata_json["url"] == f"https://github.com/{REPO}/issues/1"
        assert not plat.metadata_json.get("github_edited")
        spans = {row.locator: row for row in session.scalars(select(Span).where(Span.artifact_id == original))}
        assert set(spans) == {"record:PLAT-101"}  # folder text and span IDs kept, so derived records stay valid

    with sessions.begin() as session:  # a second sync with no GitHub change does nothing
        again = sync(session, "nw", REPO, github.client(), full=True)
    assert (again["linked"], again["updated"], again["changed_artifacts"]) == (0, 0, 0)

    github.edit(1, body=github.issues[1]["body"] + " Update: partitions now keyed by region too.")
    with sessions.begin() as session:
        edited = sync(session, "nw", REPO, github.client())
    assert (edited["updated"], edited["changed_artifacts"]) == (1, 1)
    with sessions() as session:
        plat = session.get(Artifact, ("nw", original))
        assert plat.metadata_json["github_edited"] and plat.metadata_json["acl"]["visibility"] == "internal"
        spans = {row.locator: row for row in session.scalars(select(Span).where(Span.artifact_id == original))}
        assert set(spans) == {"title", "body", "comments[0]"}
        assert spans["body"].text.endswith("keyed by region too.") and spans["body"].file == "tickets/github_issues.json"
        assert spans["body"].speaker == "dano" and spans["body"].ts.year == 2025

    with sessions.begin() as session:  # re-importing the folder keeps GitHub's edited text (no ping-pong)
        folder_ticket(session)
    with sessions() as session:
        body = session.scalar(select(Span).where(Span.artifact_id == original, Span.locator == "body"))
        assert body is not None and body.text.endswith("keyed by region too.")


def test_acl_follows_repository_visibility(sessions):
    for private, expected in ((True, {"visibility": "restricted", "groups": [f"github:{REPO}"]}),
                              (False, {"visibility": "internal", "groups": []})):
        github = seeded()
        github.private = private
        with sessions.begin() as session:
            sync(session, "nw", REPO, github.client(), full=True)
            acl = session.scalars(select(Artifact)).first().metadata_json["acl"]
            assert {key: acl.get(key) for key in expected} == expected
            for row in session.scalars(select(Artifact)):
                WorkspaceEvidence(session, "nw").delete(row)


def decision_citing(session, artifact_id) -> str:
    span = session.scalar(select(Span).where(Span.artifact_id == artifact_id, Span.locator == "body"))
    session.add(Node(workspace_id="nw", id="n1", entity_id="e1", version=1, kind="decision", title="Partition per carrier",
                     body={}, acl={"visibility": "internal"}))
    session.add(NodeSource(workspace_id="nw", id="ns1", node_id="n1", span_id=span.id, quote=span.text[:40], role="evidence"))
    return span.id


def test_edit_creates_new_version_and_invalidates_derived_records(sessions):
    github = seeded()
    with sessions.begin() as session:
        sync(session, "nw", REPO, github.client())
        artifact = session.scalar(select(Artifact).where(Artifact.metadata_json["native_id"].as_string() == "PLAT-101"))
        artifact_id, version = artifact.id, artifact.metadata_json["version"]
        decision_citing(session, artifact_id)
    github.edit(1, labels=[{"name": "platform"}])  # metadata only: records survive
    with sessions.begin() as session:
        assert sync(session, "nw", REPO, github.client())["updated"] == 1
        assert session.get(Node, ("nw", "n1")) is not None
        assert session.get(Artifact, ("nw", artifact_id)).metadata_json["version"] == version
    github.edit(1, body=github.issues[1]["body"] + "\nUpdate: 12 carriers now.")
    with sessions.begin() as session:
        assert sync(session, "nw", REPO, github.client())["updated"] == 1
        row = session.get(Artifact, ("nw", artifact_id))
        assert row.metadata_json["version"] == version + 1 and len(row.metadata_json["versions"]) == 1
        assert session.get(Node, ("nw", "n1")) is None  # derived from the old text: invalidated
        body = session.scalar(select(Span).where(Span.artifact_id == artifact_id, Span.locator == "body"))
        assert body.text.endswith("12 carriers now.")


def signed(payload: dict, event="issues", delivery="d-1", secret=SECRET, signature=None):
    raw = json.dumps(payload).encode()
    digest = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery, "Content-Type": "application/json"}
    if signature != "missing":
        headers["X-Hub-Signature-256"] = signature or digest
    return {"content": raw, "headers": headers}


@pytest.fixture
def webhook(sessions, monkeypatch):
    github = seeded()
    settings = Settings(github_webhook_secret=SECRET, github_token=TOKEN, github_repo=REPO)
    followed = []

    def db():
        with sessions() as session:
            yield session

    github_issues_api._REPO_CHECK.clear()
    monkeypatch.setattr(github_webhook, "github_client", lambda _: github.client())
    monkeypatch.setattr(github_webhook, "_follow_up", lambda ws, repo: followed.append(ws))
    monkeypatch.setattr("app.jobs.github_sync.sync_workspace", lambda ws, **_: followed.append(f"sync:{ws}"))
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[viewer] = lambda: Viewer(workspace_id="nw", admin=True)
    with sessions.begin() as session:
        sync(session, "nw", REPO, github.client())
    try:
        with TestClient(app) as api:
            yield api, github, followed
    finally:
        for dependency in (get_db, get_settings, viewer):
            app.dependency_overrides.pop(dependency, None)


def event(github, number, action="edited"):
    return {"action": action, "repository": {"id": 1, "full_name": REPO}, "issue": github.issues.get(number) or
            {"number": number, "body": None}}


def test_webhook_rejects_invalid_and_missing_signatures(webhook):
    api, github, _ = webhook
    payload = event(github, 1)
    assert api.post("/webhooks/github", **signed(payload, signature="missing")).status_code == 401
    assert api.post("/webhooks/github", **signed(payload, signature="sha256=" + "0" * 64)).status_code == 401
    assert api.post("/webhooks/github", **signed(payload, secret="wrong")).status_code == 401
    assert api.post("/webhooks/github", **signed({"zen": "hi"}, event="ping")).json() == {"status": "ignored"}


def test_webhook_edit_comment_delete_and_delivery_idempotency(webhook, sessions):
    api, github, followed = webhook
    github.issues[2]["body"] += "\nCarrier partitions are capped at 12."
    response = api.post("/webhooks/github", **signed(event(github, 2), delivery="d-edit"))
    assert response.status_code == 202 and response.json()["status"] == "updated" and followed == ["nw"]
    calls = len(github.calls)
    assert api.post("/webhooks/github", **signed(event(github, 2), delivery="d-edit")).json()["status"] == "duplicate"
    assert len(github.calls) == calls  # a redelivery does no GitHub calls

    github.comments[2].append({"body": "Confirmed in prod.", "user": {"login": "lee"}, "created_at": github.tick()})
    comment = {**event(github, 2, "created"), "comment": github.comments[2][-1]}
    assert api.post("/webhooks/github", **signed(comment, "issue_comment", "d-c")).json()["status"] == "updated"

    github.add(9, "Ripplestream pricing doubled", "Ripplestream now charges per partition.")
    assert api.post("/webhooks/github", **signed(event(github, 9, "opened"), delivery="d-new")).json()["status"] == "created"

    with sessions() as session:
        plat = session.scalar(select(Artifact).where(Artifact.metadata_json["native_id"].as_string() == "PLAT-101"))
        plat_id = plat.id
    with sessions.begin() as session:
        decision_citing(session, plat_id)
    deleted = event(github, 1, "deleted")
    del github.issues[1]
    assert api.post("/webhooks/github", **signed(deleted, delivery="d-del")).json()["status"] == "removed"
    with sessions() as session:
        assert session.get(Artifact, ("nw", plat_id)) is None
        assert session.get(Node, ("nw", "n1")) is None
        assert not list(session.scalars(select(Span).where(Span.artifact_id == plat_id)))
        locators = {row.locator for row in session.scalars(select(Span).where(Span.text == "Confirmed in prod."))}
        assert locators == {"comments[0]"}


def test_token_never_appears_in_responses_or_logs(webhook, caplog):
    api, github, followed = webhook
    caplog.set_level(logging.DEBUG)
    responses = [api.get("/github/status"), api.post("/github/sync"),
                 api.post("/webhooks/github", **signed(event(github, 2), delivery="d-t"))]
    status = responses[0].json()
    assert status["connection"] == "connected" and status["issues_imported"] == 2 and status["can_sync"]
    for response in responses:
        assert TOKEN not in response.text
    assert TOKEN not in caplog.text and "sync:nw" in followed
    github.handler = lambda request: httpx.Response(401, json={"message": "Bad credentials"})
    github_issues_api._REPO_CHECK.clear()  # the card's repository check is cached for a minute
    assert api.get("/github/status").json()["connection"] == "token rejected"
    assert TOKEN not in caplog.text


def test_sync_now_requires_admin(webhook):
    api, _, _ = webhook
    app.dependency_overrides[viewer] = lambda: Viewer(workspace_id="nw", admin=False)
    assert api.post("/github/sync").status_code == 403
    assert api.get("/github/status").json()["can_sync"] is False


def test_rate_limit_longer_than_max_wait_is_not_waited_out(monkeypatch):
    waits = []
    monkeypatch.setattr("app.connectors.github_issues.time.sleep", waits.append)
    client = GitHubClient(TOKEN, httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(
        lambda request: httpx.Response(429, headers={"retry-after": "60"}, json={"message": "rate limited"}))),
        max_wait=5)
    with pytest.raises(GitHubError):
        client.json("/repos/x/y")
    assert waits == []  # a webhook answers at once instead of blocking for a minute


def test_webhook_acl_follows_the_repository_private_flag(webhook, sessions):
    api, github, _ = webhook  # the fixture repo synced as private
    github.edit(2, body=github.issues[2]["body"] + " Made public.")
    payload = {**event(github, 2), "repository": {"id": 1, "full_name": REPO, "private": False}}
    assert api.post("/webhooks/github", **signed(payload, delivery="d-public")).json()["status"] == "updated"
    with sessions() as session:
        row = next(row for row in session.scalars(select(Artifact)) if row.metadata_json.get("number") == 2)
        assert row.metadata_json["acl"]["visibility"] == "internal"


def test_follow_up_repairs_only_invalidated_artifacts(sessions, monkeypatch):
    from app.db.graph import ExtractionRun
    from app.jobs.github_sync import process_pending

    github = seeded()
    with sessions.begin() as session:
        sync(session, "nw", REPO, github.client())
        ids = sorted(session.scalars(select(Artifact.id)))
        done, invalidated = ids[0], ids[1]  # every other artifact was never extracted
        for index, (artifact_id, applied) in enumerate(((done, True), (invalidated, False))):
            session.add(ExtractionRun(workspace_id="nw", id=f"run-{index}", artifact_id=artifact_id,
                                      cache_key=f"k{index}", output={}, applied=applied))
        source = GitHubEvidence(session, "nw", REPO).source()
        source.config = {**source.config, "pending": []}  # the synced issues were already followed up
    calls = []
    monkeypatch.setattr("app.extract.extractor.run_workspace",
                        lambda factory, ws, client, embedder, selectors: calls.append(selectors) or {})
    monkeypatch.setattr("app.engines.premise_monitor.monitor", lambda *args, **kwargs: None)
    result = process_pending(sessions, "nw", REPO, client=None)
    assert calls == [[invalidated]] and result["queued"] == 1


def test_activity_feed_shows_webhook_changes_and_their_follow_up(webhook, sessions, monkeypatch):
    from app.jobs.github_sync import process_pending
    from app.llm.client import LLMProviderError

    api, github, _ = webhook
    app.dependency_overrides[viewer] = lambda: Viewer(workspace_id="nw", admin=True, groups={f"github:{REPO}"})
    github.comments[2].append({"body": "Confirmed in prod.", "user": {"login": "lee"}, "created_at": github.tick()})
    comment = {**event(github, 2, "created"), "comment": github.comments[2][-1]}
    assert api.post("/webhooks/github", **signed(comment, "issue_comment", "d-feed")).json()["status"] == "updated"
    feed = api.get("/github/status").json()["activity"]
    assert feed[0]["change"] == "Comment added" and feed[0]["status"] == "queued" and feed[0]["via"] == "webhook"
    assert feed[0]["key"] == "ETA-104" and "artifact_id" not in feed[0]

    def throttled(*args, **kwargs):
        raise LLMProviderError(429, throttled=True)

    monkeypatch.setattr("app.extract.extractor.run_workspace", throttled)
    assert process_pending(sessions, "nw", REPO, client=None)["paused"] == "model rate limit, retrying shortly"
    feed = api.get("/github/status").json()["activity"]
    assert feed[0]["status"] == "paused" and "rate limit" in feed[0]["paused_reason"]

    monkeypatch.setattr("app.extract.extractor.run_workspace", lambda *args, **kwargs: {})
    monkeypatch.setattr("app.engines.premise_monitor.monitor",
                        lambda *args, **kwargs: {"checks_added": 2, "active_alerts": 1})
    process_pending(sessions, "nw", REPO, client=None)
    feed = api.get("/github/status").json()["activity"]
    assert feed[0]["status"] == "checked" and feed[0]["checks_added"] == 2 and feed[0]["paused_reason"] is None


def test_activity_feed_respects_issue_permissions(webhook):
    api, github, _ = webhook  # the fixture repo is private: its issues need the github:<repo> group
    github.issues[2]["body"] += " Edited."
    assert api.post("/webhooks/github", **signed(event(github, 2), delivery="d-acl")).json()["status"] == "updated"
    app.dependency_overrides[viewer] = lambda: Viewer(workspace_id="nw", groups=set())
    assert api.get("/github/status").json()["activity"] == []
    app.dependency_overrides[viewer] = lambda: Viewer(workspace_id="nw", groups={f"github:{REPO}"})
    assert api.get("/github/status").json()["activity"][0]["change"] == "Issue edited"
