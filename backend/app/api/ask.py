from functools import lru_cache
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
from app.retrieval.hybrid import WorkspaceRetrieval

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
    try:
        result = answer(request, retrieval, model, embedder)
        if not who.admin:  # which model answered is operator detail, shown to admins only
            result.pop("answered_by", None)
            result.pop("fallback_used", None)
        return result
    except RuntimeError as error:
        if not model.settings.llm_api_key:
            raise HTTPException(503, "Configure GEMINI_API_KEY (or XAI_API_KEY) to ask questions about evidence") from error
        raise
    except LLMProviderError as error:
        if error.status_code == 429:
            raise HTTPException(429, "Model request quota is exhausted. Try again after it resets or use a key with available quota") from error
        if error.status_code in {401, 403} or error.invalid_api_key:
            raise HTTPException(503, "The model provider rejected the API key. Check the key and its access") from error
        raise HTTPException(502, "Echo could not generate and verify an answer") from error
    except (TransportError, ValueError) as error:
        raise HTTPException(502, "Echo could not generate and verify an answer") from error


@router.get("/evidence/spans/{span_id}")
def span_detail(span_id: str, who: Annotated[Viewer, Depends(viewer)],
                session: Annotated[Session, Depends(get_db)], response: Response,
                as_of: AwareDatetime | None = None):
    response.headers["Cache-Control"] = "no-store"
    span = WorkspaceRetrieval(session, who.workspace_id, who.groups, as_of).get({span_id}).get(span_id)
    if not span:
        raise HTTPException(404, "Source span not found")
    return {**span.citation(span.text), "text": span.text}
