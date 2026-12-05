"""GitHub issues source: connection status for the Sources page and an admin "Sync now"."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.extraction import Viewer, viewer
from app.config import Settings, get_settings
from app.api import github_webhook
from app.connectors.github_issues import GitHubError
from app.db.evidence import Source
from app.db.session import get_db

router = APIRouter(prefix="/github", tags=["github"])


def _source(session: Session, who: Viewer, repo: str) -> Source | None:
    return session.scalar(select(Source).where(Source.workspace_id == who.workspace_id, Source.kind == "github",
                                               Source.location == repo))


@router.get("/status")
def github_status(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)],
                  settings: Annotated[Settings, Depends(get_settings)], response: Response):
    response.headers["Cache-Control"] = "no-store"
    repo = settings.github_repo
    if not repo:
        return {"configured": False, "repo": None, "connection": "not configured"}
    connection, url, private = "unknown", f"https://github.com/{repo}", None
    if not settings.github_token:
        connection = "no token"
    else:
        try:
            info = github_webhook.github_client(settings).repo(repo)
            connection, url, private = "connected", info.get("html_url") or url, bool(info.get("private"))
        except GitHubError as error:
            connection = "token rejected" if error.status in {401, 403} else \
                "repository not found" if error.status == 404 else f"GitHub error {error.status}"
        except Exception:  # network failure: report it, never the token
            connection = "unreachable"
    config = (source.config or {}) if (source := _source(session, who, repo)) else {}
    return {"configured": True, "repo": repo, "url": url, "private": private, "connection": connection,
            "following": source is not None, "last_sync_at": config.get("last_sync_at"),
            "issues_imported": config.get("issues", 0), "pending": len(config.get("pending", [])),
            "can_sync": who.admin}


@router.post("/sync", status_code=202)
def github_sync_now(who: Annotated[Viewer, Depends(viewer)], settings: Annotated[Settings, Depends(get_settings)],
                    background: BackgroundTasks):
    if not who.admin:
        raise HTTPException(403, "Syncing GitHub requires an admin token")
    if not settings.github_repo or not settings.github_token:
        raise HTTPException(400, "Set GITHUB_REPO and GITHUB_TOKEN in .env to sync GitHub issues")
    from app.jobs.github_sync import sync_workspace

    def run():
        import logging

        try:
            logging.getLogger("echo.github").info("Sync now: %s", sync_workspace(who.workspace_id))
        except Exception as error:  # reported in logs; the status card shows the last successful sync
            logging.getLogger("echo.github").warning("Sync now failed: %s", type(error).__name__)

    background.add_task(run)
    return {"status": "started"}
