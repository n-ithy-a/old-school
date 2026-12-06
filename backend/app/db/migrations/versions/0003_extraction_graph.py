"""Store extracted nodes, sources, versions, and glossary proposals."""
from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def tenant_columns():
    return [
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    ]


def scoped_fk(column, table):
    return sa.ForeignKeyConstraint(["workspace_id", column], [f"{table}.workspace_id", f"{table}.id"], ondelete="CASCADE")


def upgrade():
    op.create_table(
        "nodes", *tenant_columns(),
        sa.Column("entity_id", sa.String(36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body", sa.JSON(), nullable=False),
        sa.Column("acl", sa.JSON(), nullable=False),
        sa.Column("embedding", Vector(384)),
        sa.UniqueConstraint("workspace_id", "entity_id", "version"),
    )
    op.create_index("ix_nodes_kind", "nodes", ["workspace_id", "kind"])
    op.create_index("ix_nodes_embedding", "nodes", ["embedding"], postgresql_using="hnsw",
                    postgresql_ops={"embedding": "vector_cosine_ops"})
    op.create_table(
        "node_sources", *tenant_columns(),
        sa.Column("node_id", sa.String(36), nullable=False),
        sa.Column("span_id", sa.String(36), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        scoped_fk("node_id", "nodes"), scoped_fk("span_id", "spans"),
    )
    op.create_index("ix_node_sources_node", "node_sources", ["workspace_id", "node_id"])
    op.create_index("ix_node_sources_span", "node_sources", ["workspace_id", "span_id"])
    op.create_table(
        "edges", *tenant_columns(),
        sa.Column("src_node_id", sa.String(36), nullable=False),
        sa.Column("dst_node_id", sa.String(36), nullable=False),
        sa.Column("type", sa.String(20), nullable=False),
        sa.Column("evidence_span_ids", sa.JSON(), nullable=False),
        scoped_fk("src_node_id", "nodes"), scoped_fk("dst_node_id", "nodes"),
        sa.UniqueConstraint("workspace_id", "src_node_id", "dst_node_id", "type"),
    )
    op.create_index("ix_edges_dst", "edges", ["workspace_id", "dst_node_id"])
    op.create_table(
        "extraction_runs", *tenant_columns(),
        sa.Column("artifact_id", sa.String(36), nullable=False),
        sa.Column("cache_key", sa.String(64), nullable=False),
        sa.Column("output", sa.JSON(), nullable=False),
        sa.Column("applied", sa.Boolean(), nullable=False),
        scoped_fk("artifact_id", "artifacts"),
        sa.UniqueConstraint("workspace_id", "artifact_id", "cache_key"),
    )
    op.create_table(
        "glossary", *tenant_columns(),
        sa.Column("artifact_id", sa.String(36), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("term", sa.Text(), nullable=False),
        sa.Column("normalized_concept", sa.Text(), nullable=False),
        sa.Column("team", sa.Text()),
        sa.Column("examples", sa.JSON(), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False),
        scoped_fk("artifact_id", "artifacts"),
        sa.UniqueConstraint("workspace_id", "artifact_id", "key"),
    )
    op.create_index("ix_glossary_approved", "glossary", ["workspace_id", "approved"])


def downgrade():
    for table in ("glossary", "extraction_runs", "edges", "node_sources", "nodes"):
        op.drop_table(table)
