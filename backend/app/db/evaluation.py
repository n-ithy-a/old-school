from sqlalchemy import Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.evidence import WorkspaceRow
from app.db.models import Base


class EvalRun(WorkspaceRow, Base):
    __tablename__ = "eval_runs"
    __table_args__ = (Index("ix_eval_runs_workspace_split", "workspace_id", "split", "created_at"),)

    split: Mapped[str] = mapped_column(String(4))
    report: Mapped[dict] = mapped_column(JSON)
