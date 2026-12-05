"""Create workspaces, artifacts, spans and the people directory; scope LLM usage to workspaces.

Revision ID: 0002
Revises: 0001
"""
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import TSVECTOR
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def tenant_columns():
    return [
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "workspaces",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("llm_usage", sa.Column("workspace_id", sa.String(36),
                                         sa.ForeignKey("workspaces.id", ondelete="CASCADE")))
    op.create_index("ix_llm_usage_workspace_id", "llm_usage", ["workspace_id"])

    op.create_table(
        "artifacts", *tenant_columns(),
        sa.Column("source_system", sa.String(50), nullable=False),
        sa.Column("source_type", sa.String(50), nullable=False),
        sa.Column("native_id", sa.Text(), nullable=False),
        sa.Column("native_location", sa.JSON(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.UniqueConstraint("workspace_id", "source_system", "native_id"),
    )
    op.create_index("ix_artifacts_type", "artifacts", ["workspace_id", "source_type"])

    op.create_table(
        "spans", *tenant_columns(),
        sa.Column("artifact_id", sa.String(36), nullable=False),
        sa.Column("file", sa.Text(), nullable=False),
        sa.Column("locator", sa.Text(), nullable=False),
        sa.Column("start", sa.Integer(), nullable=False),
        sa.Column("end", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True)),
        sa.Column("speaker", sa.Text()),
        sa.Column("tsv", TSVECTOR()),
        sa.Column("embedding", Vector(384)),
        sa.ForeignKeyConstraint(["workspace_id", "artifact_id"], ["artifacts.workspace_id", "artifacts.id"],
                                ondelete="CASCADE"),
    )
    op.create_index("ix_spans_artifact", "spans", ["workspace_id", "artifact_id"])
    op.create_index("ix_spans_tsv", "spans", ["tsv"], postgresql_using="gin")
    op.create_index("ix_spans_embedding", "spans", ["embedding"], postgresql_using="hnsw",
                    postgresql_ops={"embedding": "vector_cosine_ops"})
    # The ORM writes NULL to tsv; this trigger always derives it from the span text.
    op.execute("""
        CREATE FUNCTION spans_tsv_refresh() RETURNS trigger AS $$
        BEGIN
            NEW.tsv := to_tsvector('simple', coalesce(NEW.text, ''));
            RETURN NEW;
        END
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER spans_tsv_refresh BEFORE INSERT OR UPDATE ON spans
        FOR EACH ROW EXECUTE FUNCTION spans_tsv_refresh()
    """)

    op.create_table(
        "people", *tenant_columns(),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text()),
        sa.Column("team", sa.Text()),
        sa.Column("title", sa.Text()),
        sa.Column("aliases", sa.JSON(), nullable=False),
        sa.UniqueConstraint("workspace_id", "key"),
    )


def downgrade():
    op.drop_table("people")
    op.execute("DROP TRIGGER IF EXISTS spans_tsv_refresh ON spans")
    op.execute("DROP FUNCTION IF EXISTS spans_tsv_refresh()")
    op.drop_table("spans")
    op.drop_table("artifacts")
    op.drop_index("ix_llm_usage_workspace_id", table_name="llm_usage")
    op.drop_column("llm_usage", "workspace_id")
    op.drop_table("workspaces")
