from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, ForeignKeyConstraint, Index, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.evidence import WorkspaceRow
from app.db.models import Base


def scoped_fk(column: str, table: str):
    return ForeignKeyConstraint(["workspace_id", column], [f"{table}.workspace_id", f"{table}.id"], ondelete="CASCADE")


class Node(WorkspaceRow, Base):
    __tablename__ = "nodes"
    __table_args__ = (
        UniqueConstraint("workspace_id", "entity_id", "version"),
        Index("ix_nodes_kind", "workspace_id", "kind"),
        Index("ix_nodes_embedding", "embedding", postgresql_using="hnsw",
              postgresql_ops={"embedding": "vector_cosine_ops"}).ddl_if(dialect="postgresql"),
    )
    entity_id: Mapped[str] = mapped_column(String(36))
    version: Mapped[int]
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[dict] = mapped_column(JSON)
    acl: Mapped[dict] = mapped_column(JSON)
    embedding: Mapped[list | None] = mapped_column(JSON().with_variant(Vector(384), "postgresql"))


class NodeSource(WorkspaceRow, Base):
    __tablename__ = "node_sources"
    __table_args__ = (
        scoped_fk("node_id", "nodes"), scoped_fk("span_id", "spans"),
        Index("ix_node_sources_node", "workspace_id", "node_id"),
        Index("ix_node_sources_span", "workspace_id", "span_id"),
    )
    node_id: Mapped[str] = mapped_column(String(36))
    span_id: Mapped[str] = mapped_column(String(36))
    quote: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(20))


class Edge(WorkspaceRow, Base):
    __tablename__ = "edges"
    __table_args__ = (
        scoped_fk("src_node_id", "nodes"), scoped_fk("dst_node_id", "nodes"),
        UniqueConstraint("workspace_id", "src_node_id", "dst_node_id", "type"),
        Index("ix_edges_dst", "workspace_id", "dst_node_id"),
    )
    src_node_id: Mapped[str] = mapped_column(String(36))
    dst_node_id: Mapped[str] = mapped_column(String(36))
    type: Mapped[str] = mapped_column(String(20))
    evidence_span_ids: Mapped[list] = mapped_column(JSON)


class ExtractionRun(WorkspaceRow, Base):
    __tablename__ = "extraction_runs"
    __table_args__ = (scoped_fk("artifact_id", "artifacts"), UniqueConstraint("workspace_id", "artifact_id", "cache_key"))
    artifact_id: Mapped[str] = mapped_column(String(36))
    cache_key: Mapped[str] = mapped_column(String(64))
    output: Mapped[dict] = mapped_column(JSON)
    applied: Mapped[bool] = mapped_column(Boolean, default=False)


class GlossaryEntry(WorkspaceRow, Base):
    __tablename__ = "glossary"
    __table_args__ = (
        scoped_fk("artifact_id", "artifacts"),
        UniqueConstraint("workspace_id", "artifact_id", "key"),
        Index("ix_glossary_approved", "workspace_id", "approved"),
    )
    artifact_id: Mapped[str] = mapped_column(String(36))
    key: Mapped[str] = mapped_column(String(64))
    term: Mapped[str] = mapped_column(Text)
    normalized_concept: Mapped[str] = mapped_column(Text)
    team: Mapped[str | None] = mapped_column(Text)
    examples: Mapped[list] = mapped_column(JSON)
    approved: Mapped[bool] = mapped_column(Boolean, default=False)


class ExtractionFailure(WorkspaceRow, Base):
    """A record dropped during extraction, kept for review: which artifact, which quote, and why."""

    __tablename__ = "extraction_failures"
    __table_args__ = (
        scoped_fk("artifact_id", "artifacts"),
        Index("ix_extraction_failures_artifact", "workspace_id", "artifact_id"),
    )
    artifact_id: Mapped[str] = mapped_column(String(36))
    cache_key: Mapped[str] = mapped_column(String(64))
    record_kind: Mapped[str | None] = mapped_column(String(20))
    record_title: Mapped[str | None] = mapped_column(Text)
    span_id: Mapped[str | None] = mapped_column(String(36))
    quote: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
