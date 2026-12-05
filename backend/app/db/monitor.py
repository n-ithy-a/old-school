from sqlalchemy import Boolean, Float, Index, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.evidence import WorkspaceRow
from app.db.graph import scoped_fk
from app.db.models import Base


class PremiseCheck(WorkspaceRow, Base):
    __tablename__ = "premise_checks"
    __table_args__ = (
        scoped_fk("node_id", "nodes"), scoped_fk("span_id", "spans"),
        UniqueConstraint("workspace_id", "node_id", "span_id"),
        Index("ix_premise_checks_span", "workspace_id", "span_id"),
    )

    node_id: Mapped[str] = mapped_column(String(36))
    span_id: Mapped[str] = mapped_column(String(36))
    verdict: Mapped[str] = mapped_column(String(24))
    confidence: Mapped[float] = mapped_column(Float)
    quote: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)


class MonitorAlert(WorkspaceRow, Base):
    __tablename__ = "monitor_alerts"
    __table_args__ = (
        scoped_fk("target_node_id", "nodes"), scoped_fk("check_id", "premise_checks"),
        Index("ix_monitor_alerts_active", "workspace_id", "active"),
    )

    target_node_id: Mapped[str] = mapped_column(String(36))
    check_id: Mapped[str | None] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(24))
    node_ids: Mapped[list[str]] = mapped_column(JSON)
    span_ids: Mapped[list[str]] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    review: Mapped[str] = mapped_column(String(16), default="open")
