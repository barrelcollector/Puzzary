"""Persist optional Group Solve teams."""
from alembic import op
import sqlalchemy as sa

revision = "0018_group_teams"
down_revision = "0017_completion_rewards"
branch_labels = None
depends_on = None


def upgrade():
    columns = sa.inspect(op.get_bind()).get_columns("group_solves")
    if not any(column["name"] == "teams" for column in columns):
        op.add_column("group_solves", sa.Column("teams", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    op.drop_column("group_solves", "teams")
