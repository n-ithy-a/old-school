from datetime import datetime, timezone
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, FetchedValue, ForeignKey, ForeignKeyConstraint, Index, JSON, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base


class WorkspaceRow:
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Source(WorkspaceRow, Base):
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("workspace_id", "kind", "location"),)
    kind: Mapped[str] = mapped_column(String(20))
    location: Mapped[str] = mapped_column(Text)
    config: Mapped[dict] = mapped_column(JSON, default=dict)


class Artifact(WorkspaceRow, Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "source_id"], ["sources.workspace_id", "sources.id"]),
        Index("ix_artifacts_source", "workspace_id", "source_id"),
    )
    source_id: Mapped[str] = mapped_column(String(36))
    content_hash: Mapped[str] = mapped_column(String(64))
    metadata_json: Mapped[dict] = mapped_column(JSON)


class Span(WorkspaceRow, Base):
    __tablename__ = "spans"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "artifact_id"], ["artifacts.workspace_id", "artifacts.id"], ondelete="CASCADE"),
        Index("ix_spans_artifact", "workspace_id", "artifact_id"),
        Index("ix_spans_tsv", "tsv", postgresql_using="gin").ddl_if(dialect="postgresql"),
        Index("ix_spans_embedding", "embedding", postgresql_using="hnsw",
              postgresql_ops={"embedding": "vector_cosine_ops"}).ddl_if(dialect="postgresql"),
    )
    artifact_id: Mapped[str] = mapped_column(String(36))
    locator: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    file: Mapped[str] = mapped_column(Text)
    char_start: Mapped[int]
    char_end: Mapped[int]
    ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    speaker: Mapped[str | None] = mapped_column(Text)
    embedding: Mapped[list | None] = mapped_column(JSON().with_variant(Vector(384), "postgresql"))
    tsv: Mapped[str | None] = mapped_column(Text().with_variant(TSVECTOR(), "postgresql"), server_default=FetchedValue())


class Person(WorkspaceRow, Base):
    __tablename__ = "people"
    display_name: Mapped[str | None] = mapped_column(Text)
    emails: Mapped[list] = mapped_column(JSON, default=list)
    handles: Mapped[list] = mapped_column(JSON, default=list)
    aliases: Mapped[list] = mapped_column(JSON, default=list)
