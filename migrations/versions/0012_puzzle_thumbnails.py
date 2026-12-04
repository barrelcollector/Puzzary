"""Store normalized library thumbnails separately from puzzle content."""
from alembic import op
import sqlalchemy as sa


revision = "0012_puzzle_thumbnails"
down_revision = "0011_admin_indexes"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("puzzle_thumbnails"):
        op.create_table(
            "puzzle_thumbnails",
            sa.Column("puzzle_id", sa.String(26), sa.ForeignKey("puzzles.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("image", sa.LargeBinary(), nullable=False),
        )


def downgrade():
    op.drop_table("puzzle_thumbnails")
