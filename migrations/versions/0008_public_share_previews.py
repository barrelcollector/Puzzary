"""Store explicit public preview permissions separately from imported content."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0008_public_share_previews"
down_revision = "0007_admin_layout"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("puzzles", "puzzle_series"):
        columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}
        if "public_share_preview" not in columns:
            op.add_column(
                table,
                sa.Column("public_share_preview", sa.Boolean(), nullable=False, server_default=sa.false()),
            )


def downgrade() -> None:
    for table in ("puzzles", "puzzle_series"):
        op.drop_column(table, "public_share_preview")
