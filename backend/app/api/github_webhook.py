import hashlib
import hmac
import json
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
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
                         settings: Annotated[Settings, Depends(get_settings)]):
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
    if request.headers.get("X-GitHub-Event") != "issues":
        return {"status": "ignored"}
    try:
        body = json.loads(raw)
        if body["action"] != "opened":
            return {"status": "ignored"}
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
        return {"status": "ignored"}
    job_id = stable_id("github-issue", str(repo_id), str(number))
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    statement = insert(GitHubAnalogyJob).values(
        id=job_id, workspace_id=policy.workspace_id, repository=repo, repository_id=str(repo_id),
        issue_number=number, title=title[:300], body=description[:8500],
    ).on_conflict_do_nothing(index_elements=["repository_id", "issue_number"]).returning(GitHubAnalogyJob.id)
    created = session.scalar(statement)
    session.commit()
    return {"status": "queued" if created else "duplicate"}
