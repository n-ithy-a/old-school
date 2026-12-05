import hashlib
import json
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.connectors.base import CanonicalArtifact, CanonicalSpan
from app.db.analogy import AnalogyFeedback, AnalogySuggestion
from app.db.evidence import Artifact, Person, Source, Span
from app.db.graph import Edge, ExtractionRun, GlossaryEntry, Node, NodeSource
from app.db.models import Workspace
from app.db.monitor import MonitorAlert, PremiseCheck
from app.ingest.embeddings import Embedder
from app.ingest.identity import identities


def stable_id(*parts: str) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps(parts, ensure_ascii=False)))


@dataclass
class ImportStats:
    artifacts: int = 0
    spans: int = 0
    unchanged: int = 0


class WorkspaceEvidence:
    def __init__(self, session: Session, workspace_id: str):
        self.session = session
        self.workspace_id = workspace_id

    def list_artifacts(self) -> list[Artifact]:
        return list(self.session.scalars(select(Artifact).where(Artifact.workspace_id == self.workspace_id)))

    def write(
        self,
        *,
        location: str,
        artifacts: list[CanonicalArtifact],
        embedder: Embedder | None,
        directory: list[dict],
        exclude: tuple[str, ...] = (),
    ) -> ImportStats:
        # Lock this workspace so repeated or concurrent syncs cannot overwrite each other.
        workspace = self.session.scalar(
            select(Workspace).where(Workspace.id == self.workspace_id).with_for_update()
        )
        if workspace is None:
            raise ValueError("unknown workspace")
        source_id = stable_id(self.workspace_id, "folder", location)
        source = self.session.get(Source, (self.workspace_id, source_id))
        if source is None:
            source = Source(workspace_id=self.workspace_id, id=source_id, kind="folder", location=location)
            self.session.add(source)
        source.config = {"exclude": list(exclude)}
        self.session.flush()

        stats = ImportStats()
        for artifact in artifacts:
            self._write_artifact(source_id, artifact, embedder, stats)
        for address, values in identities(artifacts, directory).items():
            person_id = stable_id(self.workspace_id, "email", address)
            person = self.session.get(Person, (self.workspace_id, person_id))
            names = sorted(values["names"])
            handles = sorted(values["handles"])
            if person is None:
                self.session.add(Person(workspace_id=self.workspace_id, id=person_id, emails=[address],
                                        display_name=names[0] if names else None, aliases=names, handles=handles))
            else:
                person.display_name = person.display_name or (names[0] if names else None)
                person.aliases = sorted(set(person.aliases).union(names))
                person.handles = sorted(set(person.handles).union(handles))
        return stats

    def _write_artifact(self, source_id: str, artifact: CanonicalArtifact, embedder: Embedder | None,
                        stats: ImportStats) -> None:
        artifact_id = stable_id(source_id, artifact.source_system, artifact.manifest_id or artifact.native_id)
        digest = hashlib.sha256(artifact.model_dump_json().encode()).hexdigest()
        current = self.session.get(Artifact, (self.workspace_id, artifact_id))
        existing = list(self.session.scalars(select(Span).where(
            Span.workspace_id == self.workspace_id, Span.artifact_id == artifact_id,
        ))) if current else []
        stats.artifacts += 1
        stats.spans += len(artifact.spans)
        if current and current.content_hash == digest and (embedder is None or all(s.embedding is not None for s in existing)):
            stats.unchanged += 1
            return
        if current and current.content_hash != digest:
            self._invalidate_artifact(artifact_id, {span.id for span in existing})
        metadata = artifact.model_dump(mode="json", exclude={"spans"})
        if current is None:
            current = Artifact(workspace_id=self.workspace_id, id=artifact_id, source_id=source_id)
            self.session.add(current)
        current.metadata_json = metadata
        current.content_hash = digest
        self.session.flush()

        def span_id(span: CanonicalSpan) -> str:
            key = span.locator if artifact.type in {"email", "chat"} else f"{span.file}:{span.locator}"
            return stable_id(artifact_id, key)

        previous = {span.id: span for span in existing}
        incoming = {span_id(span): span for span in artifact.spans}
        changed = [key for key, span in incoming.items()
                   if key not in previous or previous[key].text != span.text or previous[key].embedding is None]
        vectors = dict(zip(changed, embedder.embed([incoming[key].text for key in changed]), strict=True)) if embedder and changed else {}
        for key, span in incoming.items():
            row = previous.get(key)
            if row is None:
                row = Span(workspace_id=self.workspace_id, id=key, artifact_id=artifact_id)
                self.session.add(row)
            row.locator, row.file, row.ts, row.speaker = span.locator, span.file, span.ts, span.speaker
            if key in changed:
                row.embedding = vectors.get(key)
            row.text = span.text
            row.char_start, row.char_end = 0, len(span.text)
        old_ids = previous.keys() - incoming.keys()
        if old_ids:
            self.session.execute(delete(Span).where(Span.workspace_id == self.workspace_id, Span.id.in_(old_ids)))

    def _invalidate_artifact(self, artifact_id: str, span_ids: set[str]) -> None:
        ws = self.workspace_id
        for model in (ExtractionRun, GlossaryEntry):
            self.session.execute(delete(model).where(model.workspace_id == ws, model.artifact_id == artifact_id))
        if not span_ids:
            return
        nodes = set(self.session.scalars(select(NodeSource.node_id).where(
            NodeSource.workspace_id == ws, NodeSource.span_id.in_(span_ids),
        )))
        suggestions = set(self.session.scalars(select(AnalogySuggestion.id).where(
            AnalogySuggestion.workspace_id == ws, AnalogySuggestion.node_id.in_(nodes),
        )))
        self.session.execute(delete(AnalogyFeedback).where(
            AnalogyFeedback.workspace_id == ws, AnalogyFeedback.suggestion_id.in_(suggestions),
        ))
        self.session.execute(delete(AnalogySuggestion).where(
            AnalogySuggestion.workspace_id == ws, AnalogySuggestion.id.in_(suggestions),
        ))
        check_scope = or_(PremiseCheck.span_id.in_(span_ids), PremiseCheck.node_id.in_(nodes))
        checks = set(self.session.scalars(select(PremiseCheck.id).where(
            PremiseCheck.workspace_id == ws, check_scope,
        )))
        invalid_alerts = [row.id for row in self.session.scalars(select(MonitorAlert).where(
            MonitorAlert.workspace_id == ws,
        )) if row.check_id in checks or nodes.intersection(row.node_ids) or span_ids.intersection(row.span_ids)]
        self.session.execute(delete(MonitorAlert).where(MonitorAlert.workspace_id == ws, MonitorAlert.id.in_(invalid_alerts)))
        self.session.execute(delete(PremiseCheck).where(PremiseCheck.workspace_id == ws, check_scope))
        edges = self.session.scalars(select(Edge).where(Edge.workspace_id == ws))
        edge_ids = [edge.id for edge in edges if span_ids.intersection(edge.evidence_span_ids)]
        self.session.execute(delete(Edge).where(
            Edge.workspace_id == ws,
            or_(Edge.id.in_(edge_ids), Edge.src_node_id.in_(nodes), Edge.dst_node_id.in_(nodes)),
        ))
        self.session.execute(delete(NodeSource).where(NodeSource.workspace_id == ws, NodeSource.node_id.in_(nodes)))
        self.session.execute(delete(Node).where(Node.workspace_id == ws, Node.id.in_(nodes)))
