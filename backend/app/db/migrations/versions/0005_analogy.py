"""Add suggestions, feedback, and a durable GitHub issue queue."""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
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
        "analogy_suggestions", *tenant_columns(),
        sa.Column("node_id", sa.String(36), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=False),
        scoped_fk("node_id", "nodes"),
    )
    op.create_index("ix_analogy_suggestions_node", "analogy_suggestions", ["workspace_id", "node_id"])
    op.create_table(
        "analogy_feedback", *tenant_columns(),
        sa.Column("suggestion_id", sa.String(36), nullable=False),
        sa.Column("helpful", sa.Boolean(), nullable=False),
        scoped_fk("suggestion_id", "analogy_suggestions"),
    )
    op.create_table(
        "github_analogy_jobs", *tenant_columns(),
        sa.Column("repository", sa.String(201), nullable=False),
        sa.Column("repository_id", sa.String(32), nullable=False),
        sa.Column("issue_number", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("run_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("suggestion_id", sa.String(36)),
        sa.Column("comment_id", sa.String(32)),
        sa.Column("last_error", sa.Text()),
        sa.UniqueConstraint("repository_id", "issue_number"),
    )
    op.create_index("ix_github_analogy_pending", "github_analogy_jobs", ["status", "run_after"])


def downgrade():
    for table in ("github_analogy_jobs", "analogy_feedback", "analogy_suggestions"):
        op.drop_table(table)
