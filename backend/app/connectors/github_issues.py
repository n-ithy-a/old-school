"""GitHub issues as evidence: REST client, issue → artifact mapping, incremental sync and webhook upserts.

Issues created by infra/seed_github.py start with a metadata header such as
`<!-- echo:key=PLAT-101 author=dano created=2025-10-14T15:05:00+00:00 -->`. The header is stripped from span text
(the remaining text is byte-identical to the original) and used for the original author and date, so as_of filters
and timelines use the original history rather than the seeding time.
"""

import hashlib
import json
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.connectors.base import Acl, CanonicalArtifact, CanonicalSpan
from app.db.evidence import Artifact, Source
from app.ingest.parse import timestamp
from app.ingest.service import ImportStats, WorkspaceEvidence, stable_id

API = "https://api.github.com"
HEADER = re.compile(r"\A<!-- echo:([^>]*?) -->\r?\n?")
MAX_DELIVERIES = 300
MAX_ACTIVITY = 30


def header(**fields: Any) -> str:
    """The metadata line placed above an original body; values must not contain spaces."""
    return "<!-- echo:" + " ".join(f"{key}={value}" for key, value in fields.items() if value not in (None, "")) + " -->\n"


def split_header(text: str | None) -> tuple[dict[str, str], str]:
    """(metadata, original text). Text without a header is returned unchanged."""
    text = text or ""
    match = HEADER.match(text)
    if not match:
        return {}, text
    fields = dict(part.split("=", 1) for part in match.group(1).split() if "=" in part)
    return fields, text[match.end():]


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(f"GitHub API returned HTTP {status}: {message[:200]}")


class GitHubClient:
    """Small authenticated GitHub REST client. The token is only ever sent in the Authorization header."""

    def __init__(self, token: str | None, http: httpx.Client | None = None, pause: float = 0.0,
                 max_wait: float = 120.0):
        self.http = http or httpx.Client(base_url=API, timeout=30)
        self.headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                        "User-Agent": "echo-org-memory"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self.pause, self.max_wait = pause, max_wait

    def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        for attempt in range(5):
            response = self.http.request(method, path, headers=self.headers, **kwargs)
            limited = response.status_code == 429 or (
                response.status_code == 403 and ("rate limit" in response.text.lower()
                                                 or response.headers.get("x-ratelimit-remaining") == "0"))
            if limited and attempt < 4:
                wait = response.headers.get("retry-after")
                reset = response.headers.get("x-ratelimit-reset")
                delay = float(wait) if wait else max(1.0, float(reset) - time.time()) if reset else 2.0 ** attempt
                if delay > self.max_wait:
                    return response  # too long to wait here: the caller reports the limit and retries later
                time.sleep(delay)
                continue
            if self.pause:
                time.sleep(self.pause)
            return response
        return response

    def json(self, path: str, **params) -> Any:
        response = self.request("GET", path, params=params or None)
        if not response.is_success:
            raise GitHubError(response.status_code, _message(response))
        return response.json()

    def pages(self, path: str, **params) -> Iterator[dict]:
        url: str | None = path
        query: dict | None = {"per_page": 100, **params}
        while url:
            response = self.request("GET", url, params=query)
            if not response.is_success:
                raise GitHubError(response.status_code, _message(response))
            yield from response.json()
            url = response.links.get("next", {}).get("url")
            query = None  # the next link already carries the query

    def repo(self, repo: str) -> dict:
        return self.json(f"/repos/{repo}")

    def issues(self, repo: str, since: str | None = None) -> Iterator[dict]:
        params = {"state": "all", "sort": "updated", "direction": "asc"}
        if since:
            params["since"] = since
        for issue in self.pages(f"/repos/{repo}/issues", **params):
            if "pull_request" not in issue:
                yield issue

    def issue(self, repo: str, number: int) -> dict | None:
        response = self.request("GET", f"/repos/{repo}/issues/{number}")
        if response.status_code in {404, 410}:
            return None
        if not response.is_success:
            raise GitHubError(response.status_code, _message(response))
        return response.json()

    def comments(self, repo: str, number: int) -> list[dict]:
        return list(self.pages(f"/repos/{repo}/issues/{number}/comments"))


def _message(response: httpx.Response) -> str:
    try:
        return str(response.json().get("message", ""))
    except ValueError:
        return response.text[:200]


def issue_key(repo: str, issue: dict) -> str:
    meta, _ = split_header(issue.get("body"))
    return meta.get("key") or f"{repo}#{issue['number']}"


def to_artifact(repo: str, issue: dict, comments: list[dict], *, private: bool,
                file: str | None = None) -> CanonicalArtifact:
    """One issue → one artifact with spans at `title`, `body` and `comments[i]`, using the original metadata."""
    meta, body = split_header(issue.get("body"))
    key = meta.get("key") or f"{repo}#{issue['number']}"
    author = meta.get("author") or (issue.get("user") or {}).get("login")
    created = timestamp(meta.get("created") or issue.get("created_at"))
    file = file or f"github/{repo}/issues/{issue['number']}"
    spans = [CanonicalSpan(locator="title", text=issue.get("title") or "", ts=created, speaker=author, file=file)]
    if body.strip():
        spans.append(CanonicalSpan(locator="body", text=body, ts=created, speaker=author, file=file))
    participants = {author} if author else set()
    for index, comment in enumerate(comments):
        cmeta, text = split_header(comment.get("body"))
        who = cmeta.get("author") or (comment.get("user") or {}).get("login")
        if who:
            participants.add(who)
        if text.strip():
            spans.append(CanonicalSpan(locator=f"comments[{index}]", text=text, speaker=who, file=file,
                                       ts=timestamp(cmeta.get("created") or comment.get("created_at"))))
    acl = Acl(visibility="restricted", groups=[f"github:{repo}"]) if private else Acl(visibility="internal")
    artifact = CanonicalArtifact(
        type="ticket", title=f"{key}: {issue.get('title') or ''}", created_at=created, author=author,
        participants=sorted(participants), acl=acl, spans=spans, source_system="github", native_id=key,
        native_location=[file],
    )
    return artifact


def issue_extra(repo: str, issue: dict) -> dict:
    """Metadata stored next to the artifact: labels, state, link and issue number."""
    labels = [label.get("name") if isinstance(label, dict) else str(label) for label in issue.get("labels") or []]
    return {"labels": labels, "state": issue.get("state"), "url": issue.get("html_url"), "repo": repo,
            "number": issue.get("number")}


def github_hash(artifact: CanonicalArtifact) -> str:
    """Fingerprint of the text GitHub holds for an issue (title, body, comments), independent of ACL and file path."""
    parts = [artifact.title, *[(span.locator, span.speaker, span.text) for span in artifact.spans]]
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


@dataclass
class SyncResult:
    created: int = 0
    linked: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0
    changed: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"created": self.created, "linked": self.linked, "updated": self.updated, "unchanged": self.unchanged,
                "deleted": self.deleted, "changed_artifacts": len(self.changed)}


class GitHubEvidence:
    """Writes GitHub issues into one workspace, updating folder-imported copies of the same issue in place."""

    def __init__(self, session: Session, workspace_id: str, repo: str):
        self.session, self.workspace_id, self.repo = session, workspace_id, repo
        self.evidence = WorkspaceEvidence(session, workspace_id)

    def source(self) -> Source:
        source_id = stable_id(self.workspace_id, "github", self.repo)
        source = self.session.get(Source, (self.workspace_id, source_id))
        if source is None:
            source = Source(workspace_id=self.workspace_id, id=source_id, kind="github", location=self.repo,
                            config={})
            self.session.add(source)
            self.session.flush()
        return source

    def _existing(self, key: str, number: int | None) -> Artifact | None:
        for row in self.evidence.list_artifacts():
            meta = row.metadata_json or {}
            if meta.get("native_id") == key:
                return row
            if number is not None and meta.get("source_system") == "github" and meta.get("repo") == self.repo \
                    and meta.get("number") == number:
                return row  # the same issue, e.g. after its echo header was removed
        return None

    def upsert(self, issue: dict, comments: list[dict], *, private: bool, embedder=None) -> tuple[str, str]:
        """Returns (outcome, artifact_id) where outcome is created, linked, updated or unchanged."""
        key = issue_key(self.repo, issue)
        current = self._existing(key, issue.get("number"))
        source = self.source()
        if current is not None and current.source_id != source.id:
            # Folder-imported copy: keep its identity, file path and ACL so citations and the answer key still match.
            file = (current.metadata_json.get("native_location") or [None])[0]
            artifact = to_artifact(self.repo, issue, comments, private=private, file=file)
            artifact.acl = Acl.model_validate(current.metadata_json.get("acl") or {})
            artifact.manifest_id = current.metadata_json.get("manifest_id")
            artifact_id, source_id = current.id, current.source_id
            fingerprint = github_hash(artifact)
            previous = current.metadata_json or {}
            if previous.get("github_hash") in (None, fingerprint):
                # First sight of the issue (the seeded copy of this ticket) or no text change since: link it - URL,
                # labels and state - and keep the folder text, its spans and every record derived from them.
                linked = {**previous, **issue_extra(self.repo, issue), "github_hash": fingerprint}
                if linked == previous:
                    return "unchanged", artifact_id
                current.metadata_json = linked
                self.session.flush()
                return ("linked" if "github_hash" not in previous else "unchanged"), artifact_id
            # Edited on GitHub: GitHub now owns this ticket's text; a folder re-import no longer overwrites it.
            extra = {**issue_extra(self.repo, issue), "github_hash": fingerprint, "github_edited": True}
            stats = ImportStats()
            self.evidence.write_one(artifact_id, source_id, artifact, embedder, stats, extra=extra)
            return ("unchanged" if stats.unchanged else "updated"), artifact_id
        else:
            artifact = to_artifact(self.repo, issue, comments, private=private)
            source_id = source.id
            artifact_id = current.id if current is not None else self.evidence.artifact_id(source_id, artifact)
        stats = ImportStats()
        before = current.content_hash if current is not None else None
        self.evidence.write_one(artifact_id, source_id, artifact, embedder, stats,
                                extra=issue_extra(self.repo, issue))
        if stats.unchanged:
            return "unchanged", artifact_id
        return ("created" if before is None else "updated"), artifact_id

    def remove(self, issue: dict) -> bool:
        current = self._existing(issue_key(self.repo, issue), issue.get("number"))
        if current is None:
            return False
        self.evidence.delete(current)
        return True

    def queue(self, artifact_ids: list[str]) -> None:
        source = self.source()
        pending = list(dict.fromkeys([*(source.config or {}).get("pending", []), *artifact_ids]))
        source.config = {**(source.config or {}), "pending": pending}
        flag_modified(source, "config")

    def record(self, issue: dict, change: str, outcome: str, artifact_id: str | None, *, via: str) -> None:
        """Append one entry to the source's recent-activity feed (newest last, capped)."""
        source = self.source()
        status = "queued" if outcome in {"created", "updated"} else "removed" if outcome == "removed" else "stored"
        meta, _ = split_header(issue.get("body"))
        entry = {"at": datetime.now(timezone.utc).isoformat(), "number": issue.get("number"),
                 "key": meta.get("key") or f"#{issue.get('number')}", "title": (issue.get("title") or "")[:160],
                 "change": change, "outcome": outcome, "status": status, "via": via, "artifact_id": artifact_id}
        feed = list((source.config or {}).get("activity", []))
        source.config = {**(source.config or {}), "activity": (feed + [entry])[-MAX_ACTIVITY:]}
        flag_modified(source, "config")

    def seen_delivery(self, delivery: str) -> bool:
        """Record a webhook delivery ID; True when it was already processed."""
        source = self.source()
        seen = list((source.config or {}).get("deliveries", []))
        if delivery in seen:
            return True
        source.config = {**(source.config or {}), "deliveries": (seen + [delivery])[-MAX_DELIVERIES:]}
        flag_modified(source, "config")
        return False


def sync(session: Session, workspace_id: str, repo: str, client: GitHubClient, *, full: bool = False,
         embedder=None, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> dict:
    """Incremental sync with `since=cursor`. Changed artifacts are queued for extraction and the monitor."""
    started = now()
    info = client.repo(repo)
    github = GitHubEvidence(session, workspace_id, repo)
    source = github.source()
    cursor = None if full else (source.config or {}).get("cursor")
    result = SyncResult()
    latest = cursor
    for issue in client.issues(repo, since=cursor):
        comments = client.comments(repo, issue["number"]) if issue.get("comments") else []
        outcome, artifact_id = github.upsert(issue, comments, private=bool(info.get("private")), embedder=embedder)
        setattr(result, outcome, getattr(result, outcome) + 1)
        if outcome in {"created", "updated"}:
            result.changed.append(artifact_id)
            github.record(issue, "New issue" if outcome == "created" else "Changed on GitHub", outcome, artifact_id,
                          via="sync")
        latest = max(filter(None, [latest, issue.get("updated_at")]), default=latest)
    github.queue(result.changed)
    imported = sum(1 for row in github.evidence.list_artifacts()
                   if (row.metadata_json or {}).get("repo") == repo)
    source.config = {**(source.config or {}), "cursor": latest, "last_sync_at": started.isoformat(),
                     "issues": imported, "private": bool(info.get("private")), "html_url": info.get("html_url")}
    flag_modified(source, "config")
    session.flush()
    return {**result.as_dict(), "issues_imported": imported}
