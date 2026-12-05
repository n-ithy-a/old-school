"""Drain the local GitHub delivery queue. No outbound comments are sent by the webhook route."""
import argparse
from datetime import datetime, timedelta, timezone
import time

import httpx
from sqlalchemy import select

from app.config import Settings, get_settings
from app.connectors.github_analogy import GitHubClient, comment_text, policy_for
from app.db.analogy import AnalogySuggestion, GitHubAnalogyJob
from app.db.models import Workspace
from app.db.session import SessionLocal
from app.engines.analogy import AnalogyEngine, DeliveryPolicy, link_key, vote
from app.ingest.embeddings import FastEmbedder
from app.llm.client import LLMClient, LLMProviderError
from app.retrieval.rerank import FastReranker

MAX_ATTEMPTS = 5


def deliver_one(sessions, settings: Settings, github: GitHubClient, llm: LLMClient, embedder, reranker,
                *, now: datetime | None = None) -> str | None:
    timepoint = now or datetime.now(timezone.utc)
    with sessions.begin() as session:
        job = session.scalar(select(GitHubAnalogyJob).where(
            GitHubAnalogyJob.status == "queued", GitHubAnalogyJob.run_after <= timepoint,
        ).order_by(GitHubAnalogyJob.run_after, GitHubAnalogyJob.id).limit(1).with_for_update(skip_locked=True))
        if job is None:
            return None
        policy = policy_for(settings.github_analogy_repos, job.repository)
        if not policy or policy.workspace_id != job.workspace_id or str(policy.repository_id) != job.repository_id:
            job.status = "blocked"
            job.body = ""
            return job.status
        # Serialize delivery with evidence edits in this workspace. KEY SHARE usage inserts can still proceed.
        session.scalar(select(Workspace).where(Workspace.id == job.workspace_id).with_for_update(key_share=True))
        job.attempts += 1
        try:
            if not github.repository_matches(job.repository, job.repository_id):
                job.status = "blocked"
            elif existing := github.find_comment(job.repository, job.issue_number, job.id):
                job.comment_id = existing
                job.status = "posted"
            else:
                url = f"https://github.com/{job.repository}/issues/{job.issue_number}"
                destination = DeliveryPolicy(policy.source_links, link_key(url))
                result = AnalogyEngine(session, job.workspace_id, set(), llm, embedder, reranker, destination).search(
                    f"{job.title}\n\n{job.body}",
                    {url, f"{job.repository}#{job.issue_number}", f"{job.repository}/issues/{job.issue_number}"},
                )
                if result["suggestions"]:
                    suggestion = result["suggestions"][0]
                    job.suggestion_id = suggestion["id"]
                    job.comment_id = github.post_comment(job.repository, job.issue_number,
                                                         comment_text(job.id, suggestion))
                    job.status = "posted"
                else:
                    job.status = "no_match"
            job.last_error = None
        except (httpx.HTTPError, LLMProviderError, RuntimeError, ValueError, OSError) as error:
            # Never persist request headers, prompts, or provider response bodies.
            job.last_error = type(error).__name__
            if isinstance(error, LLMProviderError) and (error.daily or error.invalid_api_key):
                # Leave the queue item intact and try again after an operator can restore quota/key access.
                job.attempts = max(0, job.attempts - 1)
                job.run_after = timepoint + timedelta(minutes=15)
            elif job.attempts >= MAX_ATTEMPTS:
                job.status = "failed"
            else:
                job.run_after = timepoint + timedelta(seconds=min(15 * 2 ** (job.attempts - 1), 240))
        if job.status != "queued":
            job.body = ""
        return job.status


def sync_feedback(sessions, settings: Settings, github: GitHubClient) -> int:
    updated = 0
    with sessions.begin() as session:
        jobs = session.scalars(select(GitHubAnalogyJob).where(
            GitHubAnalogyJob.status == "posted", GitHubAnalogyJob.comment_id.is_not(None),
            GitHubAnalogyJob.suggestion_id.is_not(None),
        ).order_by(GitHubAnalogyJob.created_at.desc()).limit(100)).all()
        for job in jobs:
            policy = policy_for(settings.github_analogy_repos, job.repository)
            if not policy or policy.workspace_id != job.workspace_id or str(policy.repository_id) != job.repository_id:
                continue
            if not session.get(AnalogySuggestion, (job.workspace_id, job.suggestion_id)):
                continue
            if not github.repository_matches(job.repository, job.repository_id):
                continue
            for actor, helpful in github.reactions(job.repository, job.comment_id).items():
                vote(session, job.workspace_id, job.suggestion_id, f"github:{actor}", helpful)
                updated += 1
    return updated


def main():
    parser = argparse.ArgumentParser(description="Process queued GitHub issue analogies")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--feedback", action="store_true", help="Collect thumbs-up/down from posted comments")
    args = parser.parse_args()
    settings = get_settings()
    if not settings.github_token or not settings.github_analogy_repos:
        parser.error("GITHUB_TOKEN and GITHUB_ANALOGY_REPOS are required")
    if not args.feedback and not settings.llm_api_key:
        parser.error("An LLM API key (GEMINI_API_KEY or XAI_API_KEY) is required for the delivery worker")

    with GitHubClient(settings.github_token) as github:
        if args.feedback:
            print(f"Synced {sync_feedback(SessionLocal, settings, github)} reactions", flush=True)
            return
        llm, embedder, reranker = LLMClient(SessionLocal), FastEmbedder(), FastReranker()
        while True:
            state = deliver_one(SessionLocal, settings, github, llm, embedder, reranker)
            if state is not None or args.once:
                print(state or "queue empty", flush=True)
            if args.once:
                return
            if state is None:
                time.sleep(2)


if __name__ == "__main__":
    main()
