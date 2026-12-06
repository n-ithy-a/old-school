import secrets
from collections import defaultdict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.connectors.base import Acl
from app.db.evidence import Artifact, Span
from app.db.graph import Edge, GlossaryEntry, Node, NodeSource
from app.db.session import get_db

router = APIRouter(prefix="/extraction", tags=["extraction"])
bearer = HTTPBearer(auto_error=False)


class Viewer(BaseModel):
    workspace_id: str
    groups: set[str] = Field(default_factory=set)
    admin: bool = False

    def permits(self, acl: dict) -> bool:
        return Acl.model_validate(acl).allows(groups=self.groups, member=True)


def viewer(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Viewer:
    if credentials is not None:
        supplied = credentials.credentials.encode()
        for token, persona in get_settings().echo_review_tokens.items():
            if secrets.compare_digest(token.encode(), supplied):
                return Viewer.model_validate(persona)
    raise HTTPException(401, "A workspace review token is required", headers={"WWW-Authenticate": "Bearer"})


@router.get("/records")
def records(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)]):
    ws = who.workspace_id
    citations = defaultdict(list)
    blocked_nodes = set()
    sources = select(NodeSource, Span, Artifact).join(Span, and_(
        Span.workspace_id == NodeSource.workspace_id, Span.id == NodeSource.span_id,
    )).join(Artifact, and_(Artifact.workspace_id == Span.workspace_id, Artifact.id == Span.artifact_id)).where(
        NodeSource.workspace_id == ws,
    ).order_by(Span.file, Span.locator, NodeSource.quote)
    for source, span, artifact in session.execute(sources):
        if not who.permits(artifact.metadata_json["acl"]) or source.quote not in span.text:
            blocked_nodes.add(source.node_id)
            continue
        citations[source.node_id].append({
            "span_id": span.id, "file": span.file, "locator": span.locator, "quote": source.quote,
            "role": source.role, "date": span.ts or artifact.metadata_json.get("created_at"), "speaker": span.speaker,
        })
    entries = defaultdict(list)
    visible = {}
    nodes = session.scalars(select(Node).where(Node.workspace_id == ws).order_by(Node.entity_id, Node.version.desc()))
    for node in nodes:
        if node.id not in blocked_nodes and citations[node.id] and who.permits(node.acl):
            visible[node.id] = node
            entries[node.entity_id].append({
                "id": node.id, "version": node.version, "kind": node.kind, "title": node.title,
                "recorded_at": node.created_at, "body": node.body, "citations": citations[node.id],
            })
    spans = {citation["span_id"] for node_id in visible for citation in citations[node_id]}
    edges = session.scalars(select(Edge).where(Edge.workspace_id == ws))
    return {
        "records": sorted(
            ({"entity_id": entity, "versions": versions} for entity, versions in entries.items()),
            key=lambda item: (item["versions"][0]["kind"], item["versions"][0]["title"].casefold()),
        ),
        "edges": [
            {"source": edge.src_node_id, "target": edge.dst_node_id, "type": edge.type,
             "span_ids": edge.evidence_span_ids}
            for edge in edges if edge.src_node_id in visible and edge.dst_node_id in visible
            and edge.evidence_span_ids and set(edge.evidence_span_ids) <= spans
        ],
    }


def _glossary_rows(who: Viewer, session: Session):
    statement = select(GlossaryEntry, Artifact).join(Artifact, and_(
        Artifact.workspace_id == GlossaryEntry.workspace_id, Artifact.id == GlossaryEntry.artifact_id,
    )).where(GlossaryEntry.workspace_id == who.workspace_id).order_by(GlossaryEntry.term, GlossaryEntry.id)
    entries = [(entry, artifact) for entry, artifact in session.execute(statement)
               if who.permits(artifact.metadata_json["acl"])]
    span_ids = {example["span_id"] for entry, _ in entries for example in entry.examples}
    spans = {span.id: span for span in session.scalars(select(Span).where(
        Span.workspace_id == who.workspace_id, Span.id.in_(span_ids),
    ))}
    rows = []
    for entry, artifact in entries:
        sources = []
        for example in entry.examples:
            span = spans.get(example["span_id"])
            if span is not None and span.artifact_id == artifact.id and example["quote"] in span.text:
                sources.append({**example, "file": span.file, "locator": span.locator, "role": "stated"})
        if sources and len(sources) == len(entry.examples):
            rows.append((entry, sources))
    return rows


@router.get("/glossary")
def glossary(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)]):
    return {"can_review": who.admin, "entries": [
        {"id": row.id, "term": row.term, "concept": row.normalized_concept, "team": row.team,
         "approved": row.approved, "examples": sources}
        for row, sources in _glossary_rows(who, session)
    ]}


class GlossaryReview(BaseModel):
    concept: str = Field(min_length=1, max_length=300)
    approved: bool


@router.patch("/glossary/{entry_id}")
def review(entry_id: str, change: GlossaryReview, who: Annotated[Viewer, Depends(viewer)],
           session: Annotated[Session, Depends(get_db)]):
    if not who.admin:
        raise HTTPException(403, "Workspace glossary review requires an admin token")
    for row, _ in _glossary_rows(who, session):
        if row.id == entry_id:
            concept = change.concept.strip()
            if not concept:
                raise HTTPException(422, "Enter a concept")
            row.normalized_concept = concept
            row.approved = change.approved
            session.commit()
            return {"approved": row.approved, "concept": row.normalized_concept}
    raise HTTPException(404, "Glossary entry not found")
