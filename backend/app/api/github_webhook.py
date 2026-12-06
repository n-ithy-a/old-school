import hashlib
import hmac
import json
import re
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.connectors.github_analogy import policy_for
from app.db.analogy import GitHubAnalogyJob
from app.db.models import Workspace
from app.db.session import get_db
from app.ingest.service import stable_id

router = APIRouter(tags=["github"])
MAX_BODY = 256 * 1024


@router.post("/webhooks/github", status_code=202)
async def github_webhook(request: Request, session: Annotated[Session, Depends(get_db)],
                         settings: Annotated[Settings, Depends(get_settings)], background: BackgroundTasks):
    if not settings.github_webhook_secret:
        raise HTTPException(503, "GitHub webhook delivery is not configured")
    signature = request.headers.get("X-Hub-Signature-256", "")
    if not re.fullmatch(r"sha256=[0-9a-f]{64}", signature):
        raise HTTPException(401, "Invalid GitHub signature")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "GitHub payload is too large")
        raw.extend(chunk)
    expected = "sha256=" + hmac.new(settings.github_webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(401, "Invalid GitHub signature")
    event = request.headers.get("X-GitHub-Event")
    if event not in {"issues", "issue_comment"}:
        return {"status": "ignored"}
    try:
        body = json.loads(raw)
    except ValueError as error:
        raise HTTPException(422, "Invalid issue event") from error
    # GitHub reads and database writes are blocking: run them in a worker thread so the event loop keeps serving.
    return await run_in_threadpool(_handle, session, settings, event, body,
                                   request.headers.get("X-GitHub-Delivery", ""), background)


def _handle(session: Session, settings: Settings, event: str, body: dict, delivery: str,
            background: BackgroundTasks) -> dict:
    evidence = _ingest(session, settings, event, body, delivery, background)
    if event != "issues" or body.get("action") != "opened":
        return {"status": evidence or "ignored"}
    analogy = _queue_analogy(session, settings, body)
    return {"status": analogy if analogy != "ignored" or not evidence else evidence,
            **({"evidence": evidence} if evidence else {})}


ISSUE_ACTIONS = {"opened", "edited", "closed", "reopened", "deleted", "transferred", "labeled", "unlabeled"}
COMMENT_ACTIONS = {"created", "edited", "deleted"}
CHANGES = {
    ("issues", "opened"): "Issue opened", ("issues", "edited"): "Issue edited", ("issues", "closed"): "Issue closed",
    ("issues", "reopened"): "Issue reopened", ("issues", "deleted"): "Issue deleted",
    ("issues", "transferred"): "Issue transferred", ("issues", "labeled"): "Label added",
    ("issues", "unlabeled"): "Label removed", ("issue_comment", "created"): "Comment added",
    ("issue_comment", "edited"): "Comment edited", ("issue_comment", "deleted"): "Comment deleted",
}


def _ingest(session: Session, settings: Settings, event: str, body: dict, delivery: str,
            background: BackgroundTasks) -> str | None:
    """Upsert the issue as evidence in every workspace following this repo, then queue extraction and the monitor."""
    from app.connectors.github_issues import GitHubError, GitHubEvidence
    from app.jobs.github_sync import workspaces_for

    try:
        repo = body["repository"]["full_name"]
        issue = body["issue"]
        action = body["action"]
        number = issue["number"]
    except (KeyError, TypeError) as error:
        raise HTTPException(422, "Invalid issue event") from error
    if not settings.github_repo or repo.casefold() != settings.github_repo.casefold():
        return None
    if (event == "issues" and action not in ISSUE_ACTIONS) or (event == "issue_comment" and action not in COMMENT_ACTIONS):
        return None
    if "pull_request" in issue:
        return None
    followers = [GitHubEvidence(session, workspace_id, settings.github_repo)
                 for workspace_id in workspaces_for(session, settings.github_repo)]
    if not followers:
        return None
    # Delivery idempotency first: a redelivered event does no GitHub calls and no writes.
    followers = [github for github in followers if not (delivery and github.seen_delivery(delivery))]
    if not followers:
        session.commit()
        return "duplicate"
    removed = event == "issues" and action in {"deleted", "transferred"}
    fresh = comments = None
    if not removed:
        client = github_client(settings)
        try:
            fresh = client.issue(settings.github_repo, number)
            comments = client.comments(settings.github_repo, number) if fresh else []
        except GitHubError as error:
            session.rollback()  # leave the delivery unrecorded so GitHub's retry is processed
            raise HTTPException(502, "Could not read the issue from GitHub") from error
        removed = fresh is None
    outcome = "ignored"
    for github in followers:
        change = CHANGES.get((event, action), action)
        if removed:
            outcome = "removed" if github.remove(issue) else "ignored"
            if outcome == "removed":  # invalidated records elsewhere are re-extracted as repairs
                github.record(issue, change, outcome, None, via="webhook")
                background.add_task(_follow_up, github.workspace_id, settings.github_repo)
            continue
        repo_private = (body.get("repository") or {}).get("private")  # issues have no private flag of their own
        private = bool(repo_private if repo_private is not None else (github.source().config or {}).get("private", False))
        outcome, artifact_id = github.upsert(fresh, comments, private=private)
        github.record(fresh, change, outcome, artifact_id, via="webhook")
        if outcome in {"created", "updated"}:
            github.queue([artifact_id])
            background.add_task(_follow_up, github.workspace_id, settings.github_repo)
    session.commit()
    return outcome


def github_client(settings: Settings):
    from app.connectors.github_issues import GitHubClient

    # A webhook must answer GitHub within ~10 s: never wait out a rate limit here; the periodic sync catches up.
    return GitHubClient(settings.github_token, max_wait=5)


def _follow_up(workspace_id: str, repo: str) -> None:
    from app.db.session import SessionLocal
    from app.jobs.github_sync import process_pending
    from app.llm.client import LLMClient

    process_pending(SessionLocal, workspace_id, repo, LLMClient(SessionLocal))


def _queue_analogy(session: Session, settings: Settings, body: dict) -> str:
    try:
        repository, issue = body["repository"], body["issue"]
        repo = repository["full_name"].casefold()
        repo_id, number = repository["id"], issue["number"]
        title, description = issue["title"], issue.get("body") or ""
        if type(repo_id) is not int or type(number) is not int or not 0 < number <= 2**31 - 1:
            raise ValueError("Invalid ID")
        if not isinstance(title, str) or not isinstance(description, str) or not title.strip():
            raise ValueError("Invalid issue text")
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise HTTPException(422, "Invalid issue event") from error
    policy = policy_for(settings.github_analogy_repos, repo)
    if not policy or policy.repository_id != repo_id or not session.get(Workspace, policy.workspace_id):
        return "ignored"
    job_id = stable_id("github-issue", str(repo_id), str(number))
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    statement = insert(GitHubAnalogyJob).values(
        id=job_id, workspace_id=policy.workspace_id, repository=repo, repository_id=str(repo_id),
        issue_number=number, title=title[:300], body=description[:8500],
    ).on_conflict_do_nothing(index_elements=["repository_id", "issue_number"]).returning(GitHubAnalogyJob.id)
    created = session.scalar(statement)
    session.commit()
    return "queued" if created else "duplicate"
