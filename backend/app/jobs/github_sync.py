"""Sync GitHub issues into Echo, then extract and monitor only what changed.

    python -m app.jobs.github_sync            # loop: every GITHUB_SYNC_MINUTES for each workspace following GITHUB_REPO
    python -m app.ingest github --workspace <id> [--full]   # one sync (see app/ingest/__main__.py)

Extraction and the premise monitor run for changed artifacts only (plus artifacts whose records were invalidated by
the change). When the model's daily limit is reached the work stays queued and the next run resumes it.
"""

import logging
import time

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from app.config import get_settings
from app.connectors.github_issues import GitHubClient, GitHubError, sync
from app.db.evidence import Artifact, Source
from app.db.graph import ExtractionRun
from app.db.session import SessionLocal

log = logging.getLogger("echo.github")


def workspaces_for(session, repo: str) -> list[str]:
    return list(session.scalars(select(Source.workspace_id).where(Source.kind == "github", Source.location == repo)))


def _source(session, workspace_id: str, repo: str) -> Source | None:
    return session.scalar(select(Source).where(Source.workspace_id == workspace_id, Source.kind == "github",
                                               Source.location == repo))


def process_pending(session_factory, workspace_id: str, repo: str, client, embedder=None) -> dict:
    """Extract and monitor queued artifacts. Stops cleanly on a daily limit or invalid key; the rest stays queued."""
    from app.engines.premise_monitor import monitor
    from app.extract.extractor import run_workspace
    from app.llm.client import LLMProviderError

    with session_factory() as session:
        source = _source(session, workspace_id, repo)
        pending = list((source.config or {}).get("pending", [])) if source else []
        existing = {row for row in session.scalars(select(Artifact.id).where(Artifact.workspace_id == workspace_id))}
        runs = list(session.execute(select(ExtractionRun.artifact_id, ExtractionRun.applied).where(
            ExtractionRun.workspace_id == workspace_id)))
        applied = {artifact_id for artifact_id, done in runs if done}
        # Invalidation marks the runs of other artifacts that shared a changed record as not applied: re-extract those
        # (repairs). Artifacts that were never extracted have no run at all and are left to the full extraction job.
        repairs = sorted({artifact_id for artifact_id, _ in runs} - applied)
    pending = [key for key in pending if key in existing]
    targets = list(dict.fromkeys(pending + repairs))
    result = {"queued": len(targets), "extraction": None, "monitored": 0, "paused": None}
    if not targets:
        _store_pending(session_factory, workspace_id, repo, [])
        return result
    done: dict[str, dict] = {}
    try:
        result["extraction"] = run_workspace(session_factory, workspace_id, client, embedder, selectors=targets)
        for artifact_id in pending:
            done[artifact_id] = monitor(session_factory, workspace_id, client, artifact=artifact_id, max_calls=10) or {}
            result["monitored"] += 1
    except LLMProviderError as error:
        result["paused"] = "daily model limit reached" if getattr(error, "daily", False) else \
            "model key rejected" if error.invalid_api_key else \
            "model rate limit, retrying shortly" if error.status_code == 429 else f"model error {error.status_code}"
        log.warning("GitHub follow-up paused: %s", result["paused"])
    _store_pending(session_factory, workspace_id, repo, [key for key in pending if key not in done],
                   checked=done, paused=result["paused"])
    return result


def _store_pending(session_factory, workspace_id: str, repo: str, pending: list[str], *,
                   checked: dict[str, dict] | None = None, paused: str | None = None) -> None:
    with session_factory() as session, session.begin():
        source = _source(session, workspace_id, repo)
        if source is not None:
            config = {**(source.config or {}), "pending": pending}
            config["activity"] = [_settle(entry, checked or {}, set(pending), paused)
                                  for entry in config.get("activity", [])]
            source.config = config
            flag_modified(source, "config")


def _settle(entry: dict, checked: dict[str, dict], waiting: set[str], paused: str | None) -> dict:
    """Move a feed entry from queued/paused to checked once its artifact was extracted and monitored."""
    if entry.get("status") not in {"queued", "paused"}:
        return entry
    artifact_id = entry.get("artifact_id")
    if artifact_id in checked:
        stats = checked[artifact_id]
        return {**entry, "status": "checked", "checks_added": int(stats.get("checks_added", 0)),
                "active_alerts": int(stats.get("active_alerts", 0)), "paused_reason": None}
    if paused and artifact_id in waiting:
        return {**entry, "status": "paused", "paused_reason": paused}
    return entry


def sync_workspace(workspace_id: str, *, full: bool = False, follow_up: bool = True, session_factory=SessionLocal,
                   github: GitHubClient | None = None, llm=None, embedder=None) -> dict:
    settings = get_settings()
    if not settings.github_repo:
        raise ValueError("Set GITHUB_REPO (owner/name) to sync GitHub issues")
    github = github or GitHubClient(settings.github_token)
    with session_factory() as session, session.begin():
        result = sync(session, workspace_id, settings.github_repo, github, full=full, embedder=embedder)
    if follow_up:
        if llm is None:
            from app.llm.client import LLMClient

            llm = LLMClient(SessionLocal)
        result["follow_up"] = process_pending(session_factory, workspace_id, settings.github_repo, llm, embedder)
    return result


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    if not settings.github_repo or not settings.github_token:
        log.info("GitHub sync idle: set GITHUB_REPO and GITHUB_TOKEN in .env")
        while True:
            time.sleep(3600)
    from app.ingest.embeddings import FastEmbedder

    embedder = FastEmbedder()
    while True:
        with SessionLocal() as session:
            targets = workspaces_for(session, settings.github_repo)
        for workspace_id in targets:
            try:
                log.info("GitHub sync %s: %s", workspace_id, sync_workspace(workspace_id, embedder=embedder))
            except (GitHubError, ValueError) as error:
                log.warning("GitHub sync failed for %s: %s", workspace_id, error)
        time.sleep(max(1, settings.github_sync_minutes) * 60)


if __name__ == "__main__":
    main()
