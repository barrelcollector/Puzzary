"""Persist reversible Group Solve actions and session undo policy."""

from alembic import op
import sqlalchemy as sa

revision = "0014_group_action_history"
down_revision = "0013_group_spectators"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    for table, column in (
        ("group_solves", sa.Column("moderator_undo", sa.Boolean(), nullable=False, server_default=sa.false())),
        ("group_actions", sa.Column("undo_data", sa.JSON())),
        ("group_actions", sa.Column("reverts_revision", sa.Integer())),
        ("group_actions", sa.Column("completion_change", sa.String(12))),
    ):
        if column.name not in {item["name"] for item in sa.inspect(connection).get_columns(table)}:
            op.add_column(table, column)
    if "ix_group_actions_group_revision" not in {item["name"] for item in sa.inspect(connection).get_indexes("group_actions")}:
        op.create_index("ix_group_actions_group_revision", "group_actions", ["group_id", "revision"])


def downgrade():
    op.drop_index("ix_group_actions_group_revision", table_name="group_actions")
    op.drop_column("group_actions", "completion_change")
    op.drop_column("group_actions", "reverts_revision")
    op.drop_column("group_actions", "undo_data")
    op.drop_column("group_solves", "moderator_undo")
