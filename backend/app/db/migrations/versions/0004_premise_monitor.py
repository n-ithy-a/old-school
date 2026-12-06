"""Store cited premise checks and alerts."""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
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
        "premise_checks", *tenant_columns(),
        sa.Column("node_id", sa.String(36), nullable=False),
        sa.Column("span_id", sa.String(36), nullable=False),
        sa.Column("verdict", sa.String(24), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("quote", sa.Text()),
        sa.Column("model", sa.Text(), nullable=False),
        scoped_fk("node_id", "nodes"), scoped_fk("span_id", "spans"),
        sa.UniqueConstraint("workspace_id", "node_id", "span_id"),
    )
    op.create_index("ix_premise_checks_span", "premise_checks", ["workspace_id", "span_id"])
    op.create_table(
        "monitor_alerts", *tenant_columns(),
        sa.Column("target_node_id", sa.String(36), nullable=False),
        sa.Column("check_id", sa.String(36)),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("node_ids", sa.JSON(), nullable=False),
        sa.Column("span_ids", sa.JSON(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("review", sa.String(16), nullable=False),
        scoped_fk("target_node_id", "nodes"), scoped_fk("check_id", "premise_checks"),
    )
    op.create_index("ix_monitor_alerts_active", "monitor_alerts", ["workspace_id", "active"])


def downgrade():
    op.drop_table("monitor_alerts")
    op.drop_table("premise_checks")
