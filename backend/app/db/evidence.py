"""Workspace-scoped evidence: artifacts, their spans, and the people directory."""
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.db.models import Base, new_id, utcnow

EMBEDDING_DIMENSIONS = 384


class WorkspaceRow:
    """Composite (workspace_id, id) primary key. Foreign keys include workspace_id so rows cannot cross tenants."""

    @declared_attr
    def workspace_id(cls) -> Mapped[str]:
        return mapped_column(String(36), ForeignKey("workspaces.id"), primary_key=True)

    @declared_attr
    def id(cls) -> Mapped[str]:
        return mapped_column(String(36), primary_key=True, default=new_id)

    @declared_attr
    def created_at(cls) -> Mapped[datetime]:
        return mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Artifact(WorkspaceRow, Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("workspace_id", "source_system", "native_id"),
        Index("ix_artifacts_type", "workspace_id", "source_type"),
    )
    source_system: Mapped[str] = mapped_column(String(50))
    source_type: Mapped[str] = mapped_column(String(50))
    native_id: Mapped[str] = mapped_column(Text)
    # Relative file paths that make up the artifact.
    native_location: Mapped[list] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    # title, type, author, created_at (ISO string or null), acl ({"visibility", "groups"}), and source extras.
    metadata_json: Mapped[dict] = mapped_column(JSON)


class Span(WorkspaceRow, Base):
    __tablename__ = "spans"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "artifact_id"], ["artifacts.workspace_id", "artifacts.id"],
                             ondelete="CASCADE"),
        Index("ix_spans_artifact", "workspace_id", "artifact_id"),
        Index("ix_spans_tsv", "tsv", postgresql_using="gin").ddl_if(dialect="postgresql"),
        Index("ix_spans_embedding", "embedding", postgresql_using="hnsw",
              postgresql_ops={"embedding": "vector_cosine_ops"}).ddl_if(dialect="postgresql"),
    )
    artifact_id: Mapped[str] = mapped_column(String(36))
    file: Mapped[str] = mapped_column(Text)
    locator: Mapped[str] = mapped_column(Text)
    # Character offsets into the artifact's extracted text for `file`.
    start: Mapped[int] = mapped_column(Integer, default=0)
    end: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text)
    ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    speaker: Mapped[str | None] = mapped_column(Text)
    # PostgreSQL maintains this with a trigger (migration 0002); other dialects leave it empty.
    tsv: Mapped[str | None] = mapped_column(Text().with_variant(TSVECTOR(), "postgresql"))
    embedding: Mapped[list | None] = mapped_column(
        JSON().with_variant(Vector(EMBEDDING_DIMENSIONS), "postgresql"))


class Person(WorkspaceRow, Base):
    """Identity directory entries, such as rows from an HR export."""

    __tablename__ = "people"
    __table_args__ = (UniqueConstraint("workspace_id", "key"),)
    key: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    team: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    aliases: Mapped[list] = mapped_column(JSON, default=list)
