import hashlib
import json
from collections import Counter
from collections.abc import Callable
from difflib import SequenceMatcher
from math import sqrt
from uuid import uuid4

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.db.evidence import Artifact, Span
from app.db.graph import Edge, ExtractionRun, GlossaryEntry, Node, NodeSource
from app.db.models import Workspace
from app.extract.schemas import Assumption, Extraction, LinkDecision, Problem, Record
from app.ingest.embeddings import Embedder
from app.ingest.parse import timestamp
from app.llm.client import LLMClient
from app.llm.prompts import EXTRACT, LINK

EXTRACT_SCHEMA = Extraction.model_json_schema()
LINK_SCHEMA = LinkDecision.model_json_schema()
RECORD_TYPES = {
    "decisions": "decision", "assumptions": "assumption", "problems": "problem",
    "commitments": "commitment", "conflicts": "conflict", "events": "event",
}
BATCH_CHARACTERS = 45_000


def _digest(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def _batches(rows: list[Span]):
    pending = []
    size = 0
    for span in rows:
        for offset in range(0, len(span.text), BATCH_CHARACTERS):
            fragment = span.text[offset:offset + BATCH_CHARACTERS]
            if pending and size + len(fragment) > BATCH_CHARACTERS:
                yield pending
                pending, size = [], 0
            pending.append({"id": span.id, "text": fragment, "speaker": span.speaker,
                            "date": span.ts.isoformat() if span.ts else None})
            size += len(fragment)
    if pending:
        yield pending


def _similarity(left, right) -> float:
    if left is None or right is None:
        return 0.0
    norm = sqrt(sum(float(x) ** 2 for x in left) * sum(float(x) ** 2 for x in right))
    return sum(float(x) * float(y) for x, y in zip(left, right, strict=True)) / norm if norm else 0.0


class Extractor:
    def __init__(self, session: Session, workspace_id: str, client: LLMClient, embedder: Embedder | None):
        self.session = session
        self.workspace_id = workspace_id
        self.client = client
        self.embedder = embedder

    def extract(self, artifact_id: str, *, force: bool = False) -> str:
        workspace = self.session.scalar(
            select(Workspace).where(Workspace.id == self.workspace_id).with_for_update(key_share=True)
        )
        if workspace is None:
            raise ValueError("Unknown workspace")
        artifact = self.session.get(Artifact, (self.workspace_id, artifact_id))
        if artifact is None:
            raise ValueError("Artifact belongs to another workspace or does not exist")
        model = self.client.settings.extraction_model
        key = _digest(artifact.content_hash, model, EXTRACT, json.dumps(EXTRACT_SCHEMA, sort_keys=True))
        existing = self.session.scalar(select(ExtractionRun).where(
            ExtractionRun.workspace_id == self.workspace_id, ExtractionRun.artifact_id == artifact_id,
            ExtractionRun.cache_key == key,
        ))
        if existing and existing.applied and not force:
            return "unchanged"
        if not force:
            # Extraction caches are model-specific, but changing the configured live model should
            # not silently re-run the entire historical corpus. An explicit repair can refresh it.
            already_applied = self.session.scalar(select(ExtractionRun.id).where(
                ExtractionRun.workspace_id == self.workspace_id, ExtractionRun.artifact_id == artifact_id,
                ExtractionRun.applied.is_(True),
            ).limit(1))
            if already_applied:
                return "unchanged"

        rows = list(self.session.scalars(select(Span).where(
            Span.workspace_id == self.workspace_id, Span.artifact_id == artifact_id,
        ).order_by(Span.ts.asc().nulls_last(), Span.file, Span.locator)))
        acl = artifact.metadata_json["acl"]
        glossary = self._glossary(acl)
        batches = []
        discarded_items = 0
        for spans in _batches(rows):
            payload = {"title": artifact.metadata_json["title"], "type": artifact.metadata_json["type"],
                       "approved_glossary": glossary, "spans": spans}
            output = self.client.structured(workspace_id=self.workspace_id, task="extract", system=EXTRACT,
                                            prompt=json.dumps(payload, ensure_ascii=False), schema=EXTRACT_SCHEMA,
                                            max_tokens=8192)
            batch = Extraction.model_validate(output)
            discarded_items += self._keep_sourced(batch, {span["id"]: span["text"] for span in spans})
            batches.append(batch)
        for batch in batches:
            self._apply(artifact, batch, acl)
        if existing is None:
            existing = ExtractionRun(workspace_id=self.workspace_id, artifact_id=artifact_id, cache_key=key)
            self.session.add(existing)
        existing.output = {"batches": [batch.model_dump(mode="json") for batch in batches],
                           "discarded_items": discarded_items}
        existing.applied = True
        self.session.flush()
        return "extracted"

    def _glossary(self, acl: dict) -> list[dict]:
        statement = select(GlossaryEntry, Artifact).join(Artifact, and_(
            Artifact.workspace_id == GlossaryEntry.workspace_id, Artifact.id == GlossaryEntry.artifact_id,
        )).where(GlossaryEntry.workspace_id == self.workspace_id, GlossaryEntry.approved.is_(True))
        return [{"term": entry.term, "concept": entry.normalized_concept}
                for entry, artifact in self.session.execute(statement) if artifact.metadata_json["acl"] == acl][:100]

    @staticmethod
    def _keep_sourced(batch: Extraction, spans: dict[str, str]) -> int:
        refs = Counter(record.ref for group in RECORD_TYPES for record in getattr(batch, group))

        def exact(record):
            return all(citation.span_id in spans and citation.quote in spans[citation.span_id]
                       for citation in record.citations)

        discarded = 0
        for group in RECORD_TYPES:
            original = getattr(batch, group)
            valid = [record for record in original if refs[record.ref] == 1 and exact(record)]
            setattr(batch, group, valid)
            discarded += len(original) - len(valid)
        decision_refs = {record.ref for record in batch.decisions}
        assumption_refs = {record.ref for record in batch.assumptions}
        for assumption in batch.assumptions:
            assumption.decision_refs = [ref for ref in assumption.decision_refs if ref in decision_refs]
            assumption.depends_on_refs = [
                ref for ref in assumption.depends_on_refs if ref in assumption_refs and ref != assumption.ref
            ]
        terms = [term for term in batch.glossary if exact(term) and any(
            term.term.casefold() in citation.quote.casefold() for citation in term.citations
        )]
        discarded += len(batch.glossary) - len(terms)
        batch.glossary = terms
        return discarded

    def _apply(self, artifact: Artifact, batch: Extraction, acl: dict) -> None:
        records = [(kind, record) for group, kind in RECORD_TYPES.items() for record in getattr(batch, group)]
        texts = [self._embedding_text(record) for _, record in records]
        vectors = self.embedder.embed(texts) if self.embedder and texts else [None] * len(records)
        by_ref = {}
        for (kind, record), embedding in zip(records, vectors, strict=True):
            by_ref[record.ref] = self._upsert(kind, record, acl, embedding)

        for assumption in batch.assumptions:
            node = by_ref[assumption.ref]
            for refs, kind in ((assumption.decision_refs, "justifies"), (assumption.depends_on_refs, "depends_on")):
                for ref in set(refs):
                    self._edge(node, by_ref[ref], kind, sorted({citation.span_id for citation in assumption.citations}))
        for term in batch.glossary:
            key = _digest(term.term.casefold(), (term.team or "").casefold())
            entry = self.session.scalar(select(GlossaryEntry).where(
                GlossaryEntry.workspace_id == self.workspace_id, GlossaryEntry.artifact_id == artifact.id,
                GlossaryEntry.key == key,
            ))
            if entry is None:
                entry = GlossaryEntry(workspace_id=self.workspace_id, artifact_id=artifact.id, key=key, term=term.term,
                                      normalized_concept=term.normalized_concept, team=term.team)
                self.session.add(entry)
            entry.examples = [citation.model_dump(mode="json") for citation in term.citations]

    @staticmethod
    def _embedding_text(record: Record) -> str:
        if isinstance(record, Problem):
            signature = [value for value in record.signature.model_dump().values() if value]
            if signature:
                return " | ".join(signature)
        return record.title

    def _upsert(self, kind: str, record: Record, acl: dict, embedding) -> Node:
        body = record.model_dump(mode="json", exclude={"ref", "title", "citations", "decision_refs", "depends_on_refs"})
        rows = list(self.session.scalars(select(Node).where(
            Node.workspace_id == self.workspace_id, Node.kind == kind,
        ).order_by(Node.entity_id, Node.version.desc())))
        latest = {}
        for node in rows:
            latest.setdefault(node.entity_id, node)
        candidates = []
        for node in latest.values():
            if node.acl != acl:
                continue
            title_score = SequenceMatcher(None, node.title.casefold(), record.title.casefold()).ratio()
            vector_score = _similarity(node.embedding, embedding)
            if title_score >= 0.65 or vector_score >= 0.72:
                candidates.append((max(title_score, vector_score), node))
        candidates.sort(key=lambda item: (-item[0], item[1].id))
        closest = {node.id: node for _, node in candidates[:5]}

        linked = None
        verdict = "different"
        if closest:
            judged = LinkDecision.model_validate(self.client.structured(
                workspace_id=self.workspace_id, task="link_records", system=LINK, schema=LINK_SCHEMA,
                model=self.client.settings.judge_model,
                prompt=json.dumps({"kind": kind, "new": {"title": record.title, "body": body},
                                   "candidates": [{"id": row.id, "title": row.title, "body": row.body}
                                                  for row in closest.values()]}, ensure_ascii=False),
            ))
            verdict = judged.verdict
            if verdict != "different":
                linked = closest.get(judged.candidate_id)
                if linked is None:
                    raise ValueError("Link judge selected a record outside its candidate set")
        if linked is not None and verdict == "same":
            node = linked
            cited = set(self.session.execute(select(NodeSource.span_id, NodeSource.quote).where(
                NodeSource.workspace_id == self.workspace_id, NodeSource.node_id == node.id,
            )).all())
        else:
            node = Node(workspace_id=self.workspace_id, id=str(uuid4()),
                        entity_id=linked.entity_id if linked else str(uuid4()),
                        version=linked.version + 1 if linked else 1, kind=kind, title=record.title,
                        body=body, acl=acl, embedding=embedding)
            self.session.add(node)
            self.session.flush()
            cited = set()
        role = "implied" if isinstance(record, Assumption) and not record.stated_explicitly else "stated"
        for span_id, quote in dict.fromkeys((item.span_id, item.quote) for item in record.citations):
            if (span_id, quote) not in cited:
                self.session.add(NodeSource(workspace_id=self.workspace_id, node_id=node.id, span_id=span_id,
                                            quote=quote, role=role))
        self.session.flush()
        return node

    def _edge(self, src: Node, dst: Node, kind: str, span_ids: list[str]) -> None:
        if src.entity_id == dst.entity_id:
            return
        row = self.session.scalar(select(Edge).where(
            Edge.workspace_id == self.workspace_id, Edge.src_node_id == src.id,
            Edge.dst_node_id == dst.id, Edge.type == kind,
        ))
        if row is None:
            self.session.add(Edge(workspace_id=self.workspace_id, src_node_id=src.id, dst_node_id=dst.id,
                                  type=kind, evidence_span_ids=span_ids))
        else:
            row.evidence_span_ids = sorted(set(row.evidence_span_ids).union(span_ids))


def run_workspace(session_factory: Callable[[], Session], workspace_id: str, client: LLMClient,
                  embedder: Embedder | None, selectors: list[str] | None = None,
                  force: bool = False) -> dict[str, int]:
    from datetime import datetime, timezone

    with session_factory() as session:
        if session.get(Workspace, workspace_id) is None:
            raise ValueError("Unknown workspace")
        rows = list(session.scalars(select(Artifact).where(Artifact.workspace_id == workspace_id)))
        artifact_ids = [artifact.id for artifact in sorted(
            rows, key=lambda artifact: (
                timestamp(artifact.metadata_json.get("created_at")) or datetime.max.replace(tzinfo=timezone.utc),
                artifact.id,
            ),
        )]
        if selectors:
            requested = set(selectors)
            selected = [artifact for artifact in rows if artifact.id in requested
                        or artifact.metadata_json.get("native_id") in requested
                        or artifact.metadata_json.get("manifest_id") in requested]
            matched = {item.id for item in selected}
            missing = requested - matched
            if missing:
                raise ValueError(f"Artifact selector did not match this workspace: {', '.join(sorted(missing))}")
            artifact_ids = [key for key in artifact_ids if key in matched]
    import logging

    from app.llm.client import LLMProviderError

    result = {"extracted": 0, "unchanged": 0}
    throttled = 0
    for artifact_id in artifact_ids:
        try:
            with session_factory() as session, session.begin():
                outcome = Extractor(session, workspace_id, client, embedder).extract(artifact_id, force=force)
        except LLMProviderError as error:
            if error.status_code in {401, 403} or error.invalid_api_key or error.daily:
                raise
            if error.status_code == 429:
                throttled += 1
                logging.getLogger(__name__).warning("Throttled on %s: %s", artifact_id, error.detail)
                if throttled >= 3:
                    raise  # quota exhausted: stop now; a re-run resumes where this one ended
            outcome = "failed"
        except Exception as error:  # one bad record (e.g. an unverifiable quote) never aborts the run
            logging.getLogger(__name__).warning("Skipped artifact %s: %s", artifact_id, type(error).__name__)
            outcome = "failed"
        else:
            throttled = 0
        result[outcome] = result.get(outcome, 0) + 1
    return result
