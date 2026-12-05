from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from httpx import TransportError
from pydantic import Field
from sqlalchemy.orm import Session

from app.api.ask import ask_client, ask_embedder
from app.api.extraction import Viewer, viewer
from app.connectors.base import Acl
from app.db.analogy import AnalogySuggestion
from app.db.graph import Node
from app.db.session import get_db
from app.engines.analogy import AnalogyEngine, gate, vote
from app.extract.schemas import StrictModel
from app.ingest.embeddings import FastEmbedder
from app.llm.client import LLMClient, LLMProviderError
from app.retrieval.hybrid import WorkspaceRetrieval
from app.retrieval.rerank import FastReranker

router = APIRouter(prefix="/analogies", tags=["analogies"])


@lru_cache
def analogy_reranker() -> FastReranker:
    return FastReranker()


class AnalogyRequest(StrictModel):
    problem: str = Field(min_length=2, max_length=4000)
    exclude_artifact_ids: list[str] = Field(default_factory=list, max_length=10)


@router.post("/search")
def find_analogies(request: AnalogyRequest, who: Annotated[Viewer, Depends(viewer)],
                   session: Annotated[Session, Depends(get_db)], client: Annotated[LLMClient, Depends(ask_client)],
                   embedder: Annotated[FastEmbedder, Depends(ask_embedder)],
                   reranker: Annotated[FastReranker, Depends(analogy_reranker)], response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not (client.settings.gemini_api_key or client.settings.gemini_api_key_fallback):
        raise HTTPException(503, "Configure GEMINI_API_KEY to match past fixes")
    try:
        result = AnalogyEngine(session, who.workspace_id, who.groups, client, embedder, reranker).search(
            request.problem, set(request.exclude_artifact_ids),
        )
        session.commit()
        return result
    except LLMProviderError as error:
        if error.status_code in {402, 429}:
            raise HTTPException(429, "Gemini quota or billing is exhausted for the configured keys") from error
        if error.status_code in {400, 401, 403}:
            raise HTTPException(503, "Gemini rejected the configured keys. Check their access") from error
        raise HTTPException(502, "Echo could not verify historical matches") from error
    except (TransportError, RuntimeError, ValueError, OSError) as error:
        raise HTTPException(502, "Echo could not verify historical matches") from error


class FeedbackRequest(StrictModel):
    helpful: bool


@router.post("/{suggestion_id}/feedback")
def feedback(suggestion_id: str, request: FeedbackRequest, who: Annotated[Viewer, Depends(viewer)],
             session: Annotated[Session, Depends(get_db)], response: Response):
    response.headers["Cache-Control"] = "no-store"
    suggestion = session.get(AnalogySuggestion, (who.workspace_id, suggestion_id))
    node = session.get(Node, (who.workspace_id, suggestion.node_id)) if suggestion else None
    if not suggestion or not node or not Acl.model_validate(node.acl).allows(groups=who.groups, member=True):
        raise HTTPException(404, "Suggestion not found")
    citations = suggestion.result_json.get("citations", [])
    saved_spans = WorkspaceRetrieval(session, who.workspace_id, who.groups).get({item["span_id"] for item in citations})
    if not citations or any(item["span_id"] not in saved_spans or item["quote"] not in saved_spans[item["span_id"]].text
                            for item in citations):
        raise HTTPException(404, "Suggestion not found")
    # The demo has workspace/persona tokens rather than individual authenticated user identities.
    vote(session, who.workspace_id, suggestion.id, "workspace-ui", request.helpful)
    session.flush()
    threshold, calibrating = gate(session, who.workspace_id)
    session.commit()
    return {"saved": True, "threshold": threshold, "calibrating": calibrating}
