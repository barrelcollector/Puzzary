"""Record puzzle revisions and version play state."""

from alembic import op
import sqlalchemy as sa

revision = "0015_puzzle_revisions"
down_revision = "0014_group_action_history"
branch_labels = None
depends_on = None


def add_column(table, column):
    if column.name not in {item["name"] for item in sa.inspect(op.get_bind()).get_columns(table)}:
        op.add_column(table, column)


def upgrade():
    add_column("puzzles", sa.Column("revision_number", sa.Integer(), nullable=False, server_default="0"))
    add_column("puzzles", sa.Column("play_version", sa.Integer(), nullable=False, server_default="1"))
    for table in ("puzzle_attempts", "puzzle_progress", "puzzle_guest_sessions", "group_solves", "puzzle_activity_events"):
        add_column(table, sa.Column("revision_number", sa.Integer()))
    for table in ("puzzle_attempts", "puzzle_activity_events"):
        add_column(table, sa.Column("play_version", sa.Integer(), nullable=False, server_default="1"))
    add_column("group_solves", sa.Column("puzzle_state_revisions", sa.JSON(), nullable=False, server_default="{}"))
    if not sa.inspect(op.get_bind()).has_table("puzzle_revisions"):
        op.create_table(
            "puzzle_revisions",
            sa.Column("puzzle_id", sa.String(26), sa.ForeignKey("puzzles.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("number", sa.Integer(), primary_key=True),
            sa.Column("play_version", sa.Integer(), nullable=False),
            sa.Column("editor_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
            sa.Column("state", sa.String(16), nullable=False),
            sa.Column("note", sa.String(500), nullable=False),
            sa.Column("restored_from", sa.Integer()),
            sa.Column("snapshot", sa.LargeBinary(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    if not sa.inspect(op.get_bind()).has_table("puzzle_revision_progress"):
        op.create_table(
            "puzzle_revision_progress",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("puzzle_id", sa.String(26), sa.ForeignKey("puzzles.id", ondelete="CASCADE"), nullable=False),
            sa.Column("revision_number", sa.Integer()),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
            sa.Column("guest_session_id", sa.Integer()),
            sa.Column("progress_payload", sa.JSON(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_puzzle_revision_progress_puzzle_id", "puzzle_revision_progress", ["puzzle_id"])


def downgrade():
    op.drop_table("puzzle_revision_progress")
    op.drop_table("puzzle_revisions")
    op.drop_column("group_solves", "puzzle_state_revisions")
    for table in ("puzzle_attempts", "puzzle_activity_events"):
        op.drop_column(table, "play_version")
    for table in ("group_solves", "puzzle_guest_sessions", "puzzle_progress", "puzzle_attempts", "puzzle_activity_events"):
        op.drop_column(table, "revision_number")
    op.drop_column("puzzles", "play_version")
    op.drop_column("puzzles", "revision_number")
