from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.evidence import WorkspaceRow
from app.db.graph import scoped_fk
from app.db.models import Base


class AnalogySuggestion(WorkspaceRow, Base):
    __tablename__ = "analogy_suggestions"
    __table_args__ = (scoped_fk("node_id", "nodes"), Index("ix_analogy_suggestions_node", "workspace_id", "node_id"))

    node_id: Mapped[str] = mapped_column(String(36))
    score: Mapped[float] = mapped_column(Float)
    result_json: Mapped[dict] = mapped_column(JSON)


class AnalogyFeedback(WorkspaceRow, Base):
    __tablename__ = "analogy_feedback"
    __table_args__ = (scoped_fk("suggestion_id", "analogy_suggestions"),)

    suggestion_id: Mapped[str] = mapped_column(String(36))
    helpful: Mapped[bool] = mapped_column(Boolean)


class GitHubAnalogyJob(WorkspaceRow, Base):
    __tablename__ = "github_analogy_jobs"
    __table_args__ = (
        UniqueConstraint("repository_id", "issue_number"),
        Index("ix_github_analogy_pending", "status", "run_after"),
    )

    repository: Mapped[str] = mapped_column(String(201))
    repository_id: Mapped[str] = mapped_column(String(32))
    issue_number: Mapped[int]
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    suggestion_id: Mapped[str | None] = mapped_column(String(36))
    comment_id: Mapped[str | None] = mapped_column(String(32))
    last_error: Mapped[str | None] = mapped_column(Text)
