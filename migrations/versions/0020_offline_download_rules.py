"""Store account-wide offline download rules and individual requests."""
from alembic import op
import sqlalchemy as sa

revision = "0020_offline_download_rules"
down_revision = "0019_guest_share_history"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if "offline_auto_download" not in {column["name"] for column in inspector.get_columns("users")}:
        op.add_column("users", sa.Column("offline_auto_download", sa.Boolean(), nullable=False, server_default=sa.false()))
    if not inspector.has_table("offline_download_rules"):
        op.create_table(
            "offline_download_rules",
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("settings", sa.JSON(), nullable=False),
        )
    if not inspector.has_table("offline_download_pins"):
        op.create_table(
            "offline_download_pins",
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("puzzle_id", sa.String(26), sa.ForeignKey("puzzles.id", ondelete="CASCADE"), primary_key=True),
        )


def downgrade():
    op.drop_table("offline_download_pins")
    op.drop_table("offline_download_rules")
    op.drop_column("users", "offline_auto_download")
