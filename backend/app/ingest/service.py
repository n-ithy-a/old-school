import hashlib
import json
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.connectors.base import CanonicalArtifact, CanonicalSpan
from app.db.evidence import Artifact, Person, Source, Span
from app.db.models import Workspace
from app.ingest.embeddings import Embedder
from app.ingest.identity import identities
from app.ingest.provenance import plan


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

    def lock(self):
        workspace = self.session.scalar(select(Workspace).where(Workspace.id == self.workspace_id)
                                        .with_for_update(key_share=True))
        if workspace is None:
            raise ValueError("unknown workspace")

    def write(
        self,
        *,
        location: str,
        artifacts: list[CanonicalArtifact],
        embedder: Embedder | None,
        directory: list[dict],
        exclude: tuple[str, ...] = (),
        source_kind: str = "folder",
    ) -> ImportStats:
        self.lock()
        source_id = stable_id(self.workspace_id, source_kind, location)
        source = self.session.get(Source, (self.workspace_id, source_id))
        if source is None:
            if source_kind != "folder":
                raise ValueError("approve the source before importing")
            source = Source(workspace_id=self.workspace_id, id=source_id, kind=source_kind, location=location)
            self.session.add(source)
        if source_kind == "folder":
            source.config = {**source.config, "exclude": list(exclude)} if source.config else {"exclude": list(exclude)}
        self.session.flush()
        suppressed = set(source.config.get("suppressed", []))
        artifacts = [artifact for artifact in artifacts if self.artifact_id(source_id, artifact) not in suppressed]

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

    @staticmethod
    def artifact_id(source_id, artifact):
        return stable_id(source_id, artifact.source_system, artifact.manifest_id or artifact.native_id)

    def delete(self, artifact: Artifact, *, suppress=False):
        impact = plan(self.session, self.workspace_id, artifact.id)
        impact.invalidate(self.session, self.workspace_id)
        self.session.execute(delete(Span).where(Span.workspace_id == self.workspace_id, Span.artifact_id == artifact.id))
        source = self.session.get(Source, (self.workspace_id, artifact.source_id))
        if suppress:
            source.config = {**source.config, "suppressed": sorted(set(source.config.get("suppressed", [])) | {artifact.id})}
        self.session.delete(artifact)
        self.session.flush()
        return impact.counts()

    def write_one(self, artifact_id: str, source_id: str, artifact: CanonicalArtifact, embedder: Embedder | None,
                  stats: ImportStats, *, extra: dict | None = None) -> None:
        """Write one artifact under an explicit ID (e.g. a GitHub issue updating its folder-imported copy)."""
        self._write_artifact(source_id, artifact, embedder, stats, artifact_id=artifact_id, extra=extra)

    def _write_artifact(self, source_id: str, artifact: CanonicalArtifact, embedder: Embedder | None,
                        stats: ImportStats, *, artifact_id: str | None = None, extra: dict | None = None) -> None:
        artifact_id = artifact_id or self.artifact_id(source_id, artifact)
        text_hash = hashlib.sha256(artifact.model_dump_json().encode()).hexdigest()
        content = artifact.model_dump_json() + (json.dumps(extra, sort_keys=True) if extra else "")
        digest = hashlib.sha256(content.encode()).hexdigest()
        current = self.session.get(Artifact, (self.workspace_id, artifact_id))
        if extra is None and current is not None and (current.metadata_json or {}).get("github_edited"):
            # Edited on GitHub after the folder import: GitHub's text wins, so re-importing the folder keeps it.
            stats.artifacts += 1
            stats.unchanged += 1
            return
        existing = list(self.session.scalars(select(Span).where(
            Span.workspace_id == self.workspace_id, Span.artifact_id == artifact_id,
        ))) if current else []
        stats.artifacts += 1
        stats.spans += len(artifact.spans)
        if current and current.content_hash == digest and (embedder is None or all(s.embedding is not None for s in existing)):
            stats.unchanged += 1
            return
        previous = (current.metadata_json or {}) if current else {}
        # Metadata-only changes (labels, open/closed state) keep derived records; text changes invalidate them.
        text_changed = current is not None and current.content_hash != digest and (
            previous.get("text_hash") != text_hash if extra and previous.get("text_hash") else True)
        if text_changed:
            plan(self.session, self.workspace_id, artifact_id).invalidate(self.session, self.workspace_id)
        metadata = {**artifact.model_dump(mode="json", exclude={"spans"}), **(extra or {})}
        if extra:
            # Each text change is a new version of the artifact's spans; earlier versions are listed by hash.
            version = int(previous.get("version", 1)) + (1 if text_changed else 0)
            history = list(previous.get("versions", []))
            if text_changed and previous.get("text_hash"):
                history = (history + [previous["text_hash"]])[-20:]
            metadata.update(text_hash=text_hash, version=version, versions=history)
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
