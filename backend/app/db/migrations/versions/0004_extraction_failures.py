"""Log records dropped during extraction.

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "extraction_failures",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("artifact_id", sa.String(36), nullable=False),
        sa.Column("cache_key", sa.String(64), nullable=False),
        sa.Column("record_kind", sa.String(20)),
        sa.Column("record_title", sa.Text()),
        sa.Column("span_id", sa.String(36)),
        sa.Column("quote", sa.Text()),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id", "artifact_id"], ["artifacts.workspace_id", "artifacts.id"],
                                ondelete="CASCADE"),
    )
    op.create_index("ix_extraction_failures_artifact", "extraction_failures", ["workspace_id", "artifact_id"])


def downgrade():
    op.drop_table("extraction_failures")
