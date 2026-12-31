"""Add isolated, expiring demo sessions and start quotas."""
from alembic import op
import sqlalchemy as sa

revision = "0021_demo_mode"
down_revision = "0020_offline_download_rules"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("demo_sessions"):
        op.create_table(
            "demo_sessions",
            sa.Column("key", sa.String(64), primary_key=True),
            sa.Column("run", sa.String(32), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("actions", sa.Integer(), nullable=False),
            sa.Column("burst_window", sa.Integer(), nullable=False),
            sa.Column("burst_actions", sa.Integer(), nullable=False),
            sa.Column("progress", sa.JSON(), nullable=False),
        )
        op.create_index("ix_demo_sessions_expires_at", "demo_sessions", ["expires_at"])
    if not inspector.has_table("demo_start_windows"):
        op.create_table(
            "demo_start_windows",
            sa.Column("key", sa.String(64), primary_key=True),
            sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("starts", sa.Integer(), nullable=False),
        )
        op.create_index("ix_demo_start_windows_ends_at", "demo_start_windows", ["ends_at"])


def downgrade():
    op.drop_table("demo_start_windows")
    op.drop_table("demo_sessions")
