"""Store one-time self-service recovery tokens separately from setup invitations."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0009_password_recovery"
down_revision = "0008_public_share_previews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("password_recovery_tokens"):
        op.create_table(
            "password_recovery_tokens",
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("account_binding", sa.String(64), nullable=False),
            sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("password_recovery_tokens")
