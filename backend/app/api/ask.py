from functools import lru_cache
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from httpx import TransportError
from pydantic import AwareDatetime
from sqlalchemy.orm import Session

from app.api.extraction import Viewer, viewer
from app.db.session import SessionLocal, get_db
from app.engines.answer import AskRequest, answer
from app.ingest.embeddings import FastEmbedder
from app.llm.client import LLMClient, LLMProviderError
from app.llm.groq import status_snapshot
from app.retrieval.hybrid import WorkspaceRetrieval
from app.engines.answer import excerpt

router = APIRouter(tags=["ask"])


@lru_cache
def ask_client() -> LLMClient:
    return LLMClient(SessionLocal)


@lru_cache
def ask_embedder() -> FastEmbedder:
    return FastEmbedder()


@router.post("/ask")
def ask(request: AskRequest, who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)],
        model: Annotated[LLMClient, Depends(ask_client)], embedder: Annotated[FastEmbedder, Depends(ask_embedder)],
        response: Response):
    response.headers["Cache-Control"] = "no-store"
    retrieval = WorkspaceRetrieval(session, who.workspace_id, who.groups, request.as_of)
    started = time.perf_counter()
    try:
        result = answer(request, retrieval, model, embedder)
    except LLMProviderError as error:
        from app.llm.groq import _set_status

        state = "invalid" if error.invalid_api_key else "limit" if error.daily else "throttled" if error.throttled else "offline"
        _set_status(state, detail="The GROQ_API_KEY was rejected" if error.invalid_api_key else error.detail)
        sources = retrieval.retrieve(request.question, embedder, max_spans=5)
        result = _search_only(request, sources, time.perf_counter() - started)
    except (RuntimeError, TransportError, ValueError):
        from app.llm.groq import _set_status

        _set_status("offline", detail="Groq is unavailable")
        sources = retrieval.retrieve(request.question, embedder, max_spans=5)
        result = _search_only(request, sources, time.perf_counter() - started)

    status = status_snapshot()
    result["llm_status"] = status["state"]
    if who.admin:
        if status["state"] == "limit":
            result["admin_notice"] = (
                "Groq daily limit reached. Update GROQ_API_KEY in .env and run: "
                "docker compose up -d --force-recreate backend"
            )
        elif status["state"] == "invalid":
            result["admin_notice"] = (
                "Groq API key is invalid. Update GROQ_API_KEY in .env and recreate the backend."
            )
        elif status["state"] == "offline" and result.get("search_only"):
            result["admin_notice"] = "Groq is offline or unavailable. Update GROQ_API_KEY or check connectivity."
    else:
        # Provider diagnostics are operator detail. Source-only fallback remains visible to all workspace members.
        for key in ("answered_by", "fallback_used", "answered_live", "provider", "elapsed_seconds", "tokens", "llm_status"):
            result.pop(key, None)
        result.pop("admin_notice", None)
    return result


def _search_only(request: AskRequest, sources: list, elapsed: float) -> dict:
    return {
        "claims": [], "abstained": True,
        "message": "AI answers paused: showing most relevant sources",
        "search_only": True,
        "sources": [item.citation(excerpt(item.text, request.question, 700)) for item in sources],
        "removed_claims": 0, "confidence": 0,
        "elapsed_seconds": round(elapsed, 2),
    }


@router.get("/evidence/spans/{span_id}")
def span_detail(span_id: str, who: Annotated[Viewer, Depends(viewer)],
                session: Annotated[Session, Depends(get_db)], response: Response,
                as_of: AwareDatetime | None = None):
    response.headers["Cache-Control"] = "no-store"
    span = WorkspaceRetrieval(session, who.workspace_id, who.groups, as_of).get({span_id}).get(span_id)
    if not span:
        raise HTTPException(404, "Source span not found")
    return {**span.citation(span.text), "text": span.text}
