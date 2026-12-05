"""Allow hosts to control Group Solve spectator admission."""
from alembic import op
import sqlalchemy as sa


revision = "0013_group_spectators"
down_revision = "0012_puzzle_thumbnails"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("group_solves")}
    if "allow_spectators" not in columns:
        op.add_column("group_solves", sa.Column("allow_spectators", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade():
    op.drop_column("group_solves", "allow_spectators")
