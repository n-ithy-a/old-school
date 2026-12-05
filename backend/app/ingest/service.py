"""Store canonical artifacts in a workspace, replacing changed ones and invalidating derived graph records."""
import hashlib
import json
from dataclasses import dataclass, field

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.connectors.base import CanonicalArtifact, CanonicalPerson, iso
from app.db.evidence import Artifact, Person, Span
from app.db.graph import Edge, ExtractionFailure, ExtractionRun, GlossaryEntry, Node, NodeSource
from app.db.models import LLMUsage, Workspace
from app.ingest.embeddings import Embedder

EMBED_BATCH = 64


@dataclass
class WriteResult:
    artifacts: int = 0
    replaced: int = 0
    unchanged: int = 0
    spans: int = 0
    embedded: int = 0
    people: int = 0
    by_type: dict[str, int] = field(default_factory=dict)
    spans_by_type: dict[str, int] = field(default_factory=dict)


def content_hash(artifact: CanonicalArtifact) -> str:
    payload = artifact.model_dump(mode="json", exclude={"native_id", "source_system"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class WorkspaceEvidence:
    def __init__(self, session: Session, workspace_id: str) -> None:
        self.session = session
        self.workspace_id = workspace_id

    def write(self, *, location: str, artifacts: list[CanonicalArtifact], embedder: Embedder | None,
              directory: list[CanonicalPerson]) -> WriteResult:
        if self.session.get(Workspace, self.workspace_id) is None:
            raise ValueError("Unknown workspace")
        result = WriteResult()
        pending: list[Span] = []
        for item in artifacts:
            digest = content_hash(item)
            row = self.session.scalar(select(Artifact).where(
                Artifact.workspace_id == self.workspace_id, Artifact.source_system == item.source_system,
                Artifact.native_id == item.native_id,
            ))
            if row is not None and row.content_hash == digest:
                result.unchanged += 1
                continue
            if row is None:
                row = Artifact(workspace_id=self.workspace_id, source_system=item.source_system,
                               native_id=item.native_id)
                self.session.add(row)
                result.artifacts += 1
            else:
                self._invalidate(row)
                result.replaced += 1
            row.source_type = item.type
            row.native_location = list(item.native_location)
            row.content_hash = digest
            row.metadata_json = {
                "title": item.title, "type": item.type, "author": item.author, "created_at": iso(item.created_at),
                "acl": item.acl.model_dump(mode="json"), "source_system": item.source_system,
                "import_location": location, **({"extra": item.extra} if item.extra else {}),
            }
            self.session.flush()
            result.by_type[item.type] = result.by_type.get(item.type, 0) + 1
            for span in item.spans:
                if not span.text.strip():
                    continue
                stored = Span(workspace_id=self.workspace_id, artifact_id=row.id, file=span.file,
                              locator=span.locator, start=span.start,
                              end=span.end if span.end is not None else span.start + len(span.text),
                              text=span.text, ts=span.ts, speaker=span.speaker)
                self.session.add(stored)
                pending.append(stored)
                result.spans += 1
                result.spans_by_type[item.type] = result.spans_by_type.get(item.type, 0) + 1
        if embedder is not None:
            for offset in range(0, len(pending), EMBED_BATCH):
                batch = pending[offset:offset + EMBED_BATCH]
                for span, vector in zip(batch, embedder.embed([span.text for span in batch]), strict=True):
                    span.embedding = vector
                result.embedded += len(batch)
        for person in directory:
            result.people += self._person(person)
        self.session.flush()
        return result

    def _person(self, person: CanonicalPerson) -> int:
        row = self.session.scalar(select(Person).where(Person.workspace_id == self.workspace_id,
                                                       Person.key == person.key))
        if row is None:
            row = Person(workspace_id=self.workspace_id, key=person.key)
            self.session.add(row)
        row.name, row.email, row.team, row.title = person.name, person.email, person.team, person.title
        row.aliases = list(person.aliases)
        return 1

    def _invalidate(self, artifact: Artifact) -> None:
        """Remove spans of a replaced artifact and every graph record or glossary entry derived from them."""
        remove_derived(self.session, self.workspace_id, artifact.id)
        self.session.execute(delete(Span).where(Span.workspace_id == self.workspace_id,
                                                Span.artifact_id == artifact.id))
        self.session.flush()


def remove_derived(session: Session, workspace_id: str, artifact_id: str) -> None:
    """Delete records, edges, glossary entries, runs and failures derived from one artifact. Evidence stays."""
    ws = workspace_id
    span_ids = set(session.scalars(select(Span.id).where(Span.workspace_id == ws, Span.artifact_id == artifact_id)))
    node_ids = set(session.scalars(select(NodeSource.node_id).where(
        NodeSource.workspace_id == ws, NodeSource.span_id.in_(span_ids))))
    edges = [edge.id for edge in session.scalars(select(Edge).where(Edge.workspace_id == ws))
             if edge.src_node_id in node_ids or edge.dst_node_id in node_ids
             or span_ids & set(edge.evidence_span_ids)]
    glossary = [entry.id for entry in session.scalars(select(GlossaryEntry).where(GlossaryEntry.workspace_id == ws))
                if entry.artifact_id == artifact_id
                or span_ids & {example.get("span_id") for example in entry.examples}]
    for statement in [
        delete(Edge).where(Edge.workspace_id == ws, Edge.id.in_(edges)),
        delete(NodeSource).where(NodeSource.workspace_id == ws, or_(
            NodeSource.node_id.in_(node_ids), NodeSource.span_id.in_(span_ids))),
        delete(Node).where(Node.workspace_id == ws, Node.id.in_(node_ids)),
        delete(GlossaryEntry).where(GlossaryEntry.workspace_id == ws, GlossaryEntry.id.in_(glossary)),
        delete(ExtractionFailure).where(ExtractionFailure.workspace_id == ws, ExtractionFailure.artifact_id == artifact_id),
        delete(ExtractionRun).where(ExtractionRun.workspace_id == ws, ExtractionRun.artifact_id == artifact_id),
    ]:
        session.execute(statement)
    session.flush()


def reset_workspace(session: Session, workspace_id: str) -> dict[str, int]:
    """Delete everything extraction derived for a workspace, keeping its evidence, people and usage ledger."""
    counts = {}
    for model in (Edge, NodeSource, Node, GlossaryEntry, ExtractionFailure, ExtractionRun):
        counts[model.__tablename__] = session.execute(delete(model).where(model.workspace_id == workspace_id)).rowcount
    session.flush()
    return counts


def delete_workspace(session: Session, workspace_id: str) -> dict[str, int]:
    """Delete a workspace and every row it owns, including evidence and its LLM usage ledger."""
    counts = reset_workspace(session, workspace_id)
    for model in (Span, Artifact, Person, LLMUsage):
        counts[model.__tablename__] = session.execute(delete(model).where(model.workspace_id == workspace_id)).rowcount
    counts["workspaces"] = session.execute(delete(Workspace).where(Workspace.id == workspace_id)).rowcount
    session.flush()
    return counts
