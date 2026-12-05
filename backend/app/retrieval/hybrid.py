"""Permission-aware evidence retrieval. Graph records select evidence; they are never evidence themselves."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from math import log, sqrt
import re

from pgvector.sqlalchemy import Vector
from sqlalchemy import and_, cast, func, literal, literal_column, or_, select, type_coerce
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session
from sqlalchemy.types import DateTime, Text

from app.connectors.base import Acl
from app.db.evidence import Artifact, Span
from app.db.graph import Edge, GlossaryEntry, Node, NodeSource
from app.ingest.embeddings import Embedder
from app.ingest.parse import timestamp

TOKEN = re.compile(r"[^\W_]+")
CANDIDATE_LIMIT = 40
MAX_SPANS = 12


@dataclass(frozen=True)
class Evidence:
    id: str
    artifact_id: str
    title: str
    file: str
    locator: str
    text: str
    date: datetime | None
    speaker: str | None
    url: str | None = None  # a link to the original, e.g. the GitHub issue

    def citation(self, quote: str) -> dict:
        cite = {"span_id": self.id, "artifact_id": self.artifact_id, "title": self.title, "file": self.file,
                "locator": self.locator, "quote": quote, "date": self.date, "speaker": self.speaker}
        if self.url:
            cite["url"] = self.url
        return cite


def words(text: str) -> list[str]:
    return TOKEN.findall(text.casefold())


def bm25(query: list[str], texts: dict[str, str]) -> list[str]:
    if not query or not texts:
        return []
    counts = {key: Counter(words(text)) for key, text in texts.items()}
    avg = sum(sum(count.values()) for count in counts.values()) / len(counts) or 1
    weights = {}
    for term in set(query):
        df = sum(term in count for count in counts.values())
        if df:
            weights[term] = log(1 + (len(counts) - df + 0.5) / (df + 0.5))
    scores = {}
    for key, count in counts.items():
        norm = 1.2 * (0.25 + 0.75 * sum(count.values()) / avg)
        score = sum(weight * (freq * 2.2 / (freq + norm)) for term, weight in weights.items()
                    if (freq := count[term]))
        if score:
            scores[key] = score
    return sorted(scores, key=lambda key: (-scores[key], key))


def fuse(*rankings: list[str]) -> list[str]:
    scores: dict[str, float] = defaultdict(float)
    for ranking in rankings:
        for i, key in enumerate(dict.fromkeys(ranking), 1):
            scores[key] += 1 / (60 + i)
    return sorted(scores, key=lambda key: (-scores[key], key))


def cosine(left, right) -> float:
    denom = sqrt(sum(float(value) ** 2 for value in left) * sum(float(value) ** 2 for value in right))
    return sum(float(a) * float(b) for a, b in zip(left, right, strict=True)) / denom if denom else 0


class WorkspaceRetrieval:
    def __init__(self, session: Session, workspace_id: str, groups: set[str], as_of: datetime | None = None):
        self.session, self.workspace_id, self.groups, self.as_of = session, workspace_id, groups, as_of
        self.postgres = session.get_bind().dialect.name == "postgresql"

    def _statement(self):
        return select(Span, Artifact).join(Artifact, and_(
            Artifact.workspace_id == Span.workspace_id, Artifact.id == Span.artifact_id,
        )).where(Span.workspace_id == self.workspace_id, *self._sql_filters())

    def _sql_filters(self):
        if not self.postgres:
            return []
        acl = cast(Artifact.metadata_json["acl"], JSONB)
        groups = acl["groups"]
        visibility = acl["visibility"].astext
        conditions = [or_(
            and_(visibility.in_(("public", "internal")),
                 or_(groups.is_(None), groups == cast(literal("[]"), JSONB))),
            and_(visibility.in_(("public", "internal", "restricted")),
                 groups.bool_op("?|")(cast(sorted(self.groups), ARRAY(Text)))),
        )]
        if self.as_of is not None:
            artifact_at = cast(Artifact.metadata_json["created_at"].as_string(), DateTime(timezone=True))
            available_at = func.greatest(Span.ts, artifact_at)
            conditions.append(available_at <= self.as_of)
        return conditions

    def _evidence(self, span: Span, artifact: Artifact) -> Evidence | None:
        metadata = artifact.metadata_json
        if not Acl.model_validate(metadata["acl"]).allows(groups=self.groups, member=True):
            return None
        dates = [date for date in (timestamp(metadata.get("created_at")), timestamp(span.ts.isoformat()) if span.ts else None)
                 if date is not None]
        available = max(dates, default=None)
        if self.as_of is not None and (available is None or available > self.as_of):
            return None
        return Evidence(span.id, artifact.id, metadata["title"], span.file, span.locator, span.text,
                        available, span.speaker or metadata.get("author"), metadata.get("url"))

    def get(self, span_ids: set[str]) -> dict[str, Evidence]:
        if not span_ids:
            return {}
        return {span.id: evidence for span, artifact in self.session.execute(self._statement().where(Span.id.in_(span_ids)))
                if (evidence := self._evidence(span, artifact)) is not None}

    def has_evidence(self) -> bool:
        statement = self._statement()
        if self.postgres:
            return bool(self.session.scalar(select(statement.exists())))
        return any(self._evidence(span, artifact) is not None
                   for span, artifact in self.session.execute(statement))

    def _glossary_query(self, query: str) -> str:
        # Historical questions avoid glossary labels approved after the evidence date.
        if self.as_of is not None:
            return query
        terms = list(self.session.scalars(select(GlossaryEntry).where(
            GlossaryEntry.workspace_id == self.workspace_id, GlossaryEntry.approved.is_(True),
        ).order_by(GlossaryEntry.id)))
        query_tokens = " " + " ".join(words(query)) + " "
        matches = [term for term in terms if any(
            tokens and " " + " ".join(tokens) + " " in query_tokens
            for tokens in (words(term.term), words(term.normalized_concept))
        )]
        spans = self.get({example["span_id"] for term in matches for example in term.examples})
        expansion = []
        for term in matches:
            if term.examples and all(
                (span := spans.get(example["span_id"])) is not None and span.artifact_id == term.artifact_id
                and example["quote"] in span.text for example in term.examples
            ):
                expansion.extend((term.term, term.normalized_concept))
        return " ".join([query, *dict.fromkeys(expansion[:12])])

    def retrieve(self, query: str, embedder: Embedder | None, *, max_spans: int = MAX_SPANS) -> list[Evidence]:
        query = self._glossary_query(query)
        tokens = list(dict.fromkeys(words(query)))[:32]
        if not tokens:
            return []
        statement = self._statement()
        vector = None
        semantic = []
        if self.postgres:
            ts_query = func.to_tsquery(literal_column("'simple'"), " | ".join(tokens))
            lexical_rows = self.session.execute(statement.where(Span.tsv.bool_op("@@")(ts_query)).order_by(
                func.ts_rank_cd(Span.tsv, ts_query).desc(), Span.id,
            ).limit(CANDIDATE_LIMIT)).all()
            if embedder is not None and self.session.scalar(select(
                statement.where(Span.embedding.is_not(None)).exists()
            )):
                vector, = embedder.embed([query])
                distance = type_coerce(Span.embedding, Vector(384)).cosine_distance(vector)
                semantic = [span.id for span, artifact in self.session.execute(
                    statement.where(Span.embedding.is_not(None), distance < 0.68)
                    .order_by(distance, Span.id).limit(CANDIDATE_LIMIT)
                ) if self._evidence(span, artifact) is not None]
        else:
            visible = [(span, artifact) for span, artifact in self.session.execute(statement)
                       if self._evidence(span, artifact) is not None]
            lexical_rows = visible
            if embedder is not None and any(span.embedding is not None for span, _ in visible):
                vector, = embedder.embed([query])
                scored = [(cosine(span.embedding, vector), span.id)
                          for span, _ in visible if span.embedding is not None]
                semantic = [key for score, key in sorted(scored, key=lambda item: (-item[0], item[1]))
                            if score > 0.32][:CANDIDATE_LIMIT]
        lexical = bm25(tokens, {span.id: span.text for span, artifact in lexical_rows
                                if self._evidence(span, artifact) is not None})[:CANDIDATE_LIMIT]
        direct = fuse(lexical, semantic)
        graph = self._graph(tokens, direct[:10], vector)
        ranked = fuse(lexical, semantic, graph)[:max(1, min(max_spans, MAX_SPANS))]
        evidence = self.get(set(ranked))
        return [evidence[key] for key in ranked if key in evidence]

    def _graph(self, tokens: list[str], direct: list[str], vector) -> list[str]:
        nodes = list(self.session.scalars(select(Node).where(Node.workspace_id == self.workspace_id)
                                         .order_by(Node.version.desc(), Node.id)))
        sources: dict[str, list[NodeSource]] = defaultdict(list)
        for row in self.session.scalars(select(NodeSource).where(NodeSource.workspace_id == self.workspace_id)
                                        .order_by(NodeSource.span_id, NodeSource.id)):
            sources[row.node_id].append(row)
        spans = self.get({source.span_id for rows in sources.values() for source in rows})
        current = {}
        for node in nodes:
            refs = sources[node.id]
            if refs and Acl.model_validate(node.acl).allows(groups=self.groups, member=True) and all(
                source.span_id in spans and source.quote in spans[source.span_id].text for source in refs
            ):
                current.setdefault(node.entity_id, node)
        visible = {node.id: node for node in current.values()}
        lexical = bm25(tokens, {node.id: node.title for node in visible.values()})
        semantic = []
        if vector is not None:
            scores = [(cosine(node.embedding, vector), node.id) for node in visible.values() if node.embedding is not None]
            semantic = [key for score, key in sorted(scores, key=lambda item: (-item[0], item[1])) if score > 0.32]
        cited = [node_id for node_id in visible if any(source.span_id in direct for source in sources[node_id])]
        seeds = fuse(lexical, semantic, cited)[:5]
        if not seeds:
            return []
        edges = self.session.scalars(select(Edge).where(
            Edge.workspace_id == self.workspace_id,
            or_(Edge.src_node_id.in_(seeds), Edge.dst_node_id.in_(seeds)),
        ).order_by(Edge.id)).all()
        edge_evidence = self.get({key for edge in edges for key in edge.evidence_span_ids})
        adjacent = []
        edge_spans = []
        for edge in edges:
            if edge.src_node_id not in visible or edge.dst_node_id not in visible:
                continue
            if not edge.evidence_span_ids or not set(edge.evidence_span_ids) <= edge_evidence.keys():
                continue
            adjacent.append(edge.dst_node_id if edge.src_node_id in seeds else edge.src_node_id)
            edge_spans.extend(edge.evidence_span_ids)
        return list(dict.fromkeys([
            *(source.span_id for node_id in seeds + adjacent for source in sources[node_id]),
            *edge_spans,
        ]))[:20]
