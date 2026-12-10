"""Store recoverable guest links and durable guest activity."""
from alembic import op
import sqlalchemy as sa

revision = "0019_guest_share_history"
down_revision = "0018_group_teams"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if "token_encrypted" not in {column["name"] for column in inspector.get_columns("puzzle_guest_links")}:
        op.add_column("puzzle_guest_links", sa.Column("token_encrypted", sa.Text()))
    if inspector.has_table("puzzle_guest_activity"):
        return
    op.create_table(
        "puzzle_guest_activity",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("session_id", sa.Integer(), sa.ForeignKey("puzzle_guest_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_number", sa.Integer()),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_puzzle_guest_activity_session_id", "puzzle_guest_activity", ["session_id"])


def downgrade():
    op.drop_table("puzzle_guest_activity")
    op.drop_column("puzzle_guest_links", "token_encrypted")
