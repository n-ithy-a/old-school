"""Add workspace-scoped evidence and assign existing usage to a legacy workspace."""
from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import TSVECTOR

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def workspace_columns():
    return [
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "workspaces",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("llm_usage", sa.Column("workspace_id", sa.String(36)))
    op.execute("""
        INSERT INTO workspaces (id, name, settings, created_at)
        SELECT '00000000-0000-0000-0000-000000000000', 'Legacy usage', '{}', CURRENT_TIMESTAMP
        WHERE EXISTS (SELECT 1 FROM llm_usage)
    """)
    op.execute("UPDATE llm_usage SET workspace_id = '00000000-0000-0000-0000-000000000000'")
    op.alter_column("llm_usage", "workspace_id", nullable=False)
    op.create_foreign_key("fk_llm_usage_workspace", "llm_usage", "workspaces", ["workspace_id"], ["id"])
    op.create_index("ix_llm_usage_workspace_id", "llm_usage", ["workspace_id"])
    op.create_table(
        "sources", *workspace_columns(),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("location", sa.Text(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.UniqueConstraint("workspace_id", "kind", "location"),
    )
    op.create_table(
        "artifacts", *workspace_columns(),
        sa.Column("source_id", sa.String(36), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id", "source_id"], ["sources.workspace_id", "sources.id"]),
    )
    op.create_index("ix_artifacts_source", "artifacts", ["workspace_id", "source_id"])
    op.create_table(
        "spans", *workspace_columns(),
        sa.Column("artifact_id", sa.String(36), nullable=False),
        sa.Column("locator", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("file", sa.Text(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True)),
        sa.Column("speaker", sa.Text()),
        sa.Column("embedding", Vector(384)),
        sa.Column("tsv", TSVECTOR(), sa.Computed("to_tsvector('simple', text)", persisted=True)),
        sa.ForeignKeyConstraint(["workspace_id", "artifact_id"], ["artifacts.workspace_id", "artifacts.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_spans_artifact", "spans", ["workspace_id", "artifact_id"])
    op.create_index("ix_spans_tsv", "spans", ["tsv"], postgresql_using="gin")
    op.create_index("ix_spans_embedding", "spans", ["embedding"], postgresql_using="hnsw",
                    postgresql_ops={"embedding": "vector_cosine_ops"})
    op.create_table(
        "people", *workspace_columns(),
        sa.Column("display_name", sa.Text()),
        sa.Column("emails", sa.JSON(), nullable=False),
        sa.Column("handles", sa.JSON(), nullable=False),
        sa.Column("aliases", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    for table in ("people", "spans", "artifacts", "sources"):
        op.drop_table(table)
    op.drop_index("ix_llm_usage_workspace_id", table_name="llm_usage")
    op.drop_constraint("fk_llm_usage_workspace", "llm_usage", type_="foreignkey")
    op.drop_column("llm_usage", "workspace_id")
    op.drop_table("workspaces")
