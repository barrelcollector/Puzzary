"""Add local passkeys, authenticators, recovery codes, and expiring challenges."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0010_native_auth"
down_revision = "0009_password_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("native_auth_profiles"):
        op.create_table(
            "native_auth_profiles",
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("user_handle", sa.String(43), nullable=False, unique=True),
            sa.Column("reenroll_required", sa.Boolean(), nullable=False),
            sa.Column("preferred_method", sa.String(8), nullable=False),
        )
    if not inspector.has_table("native_authenticators"):
        op.create_table(
            "native_authenticators",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("rp_id", sa.String(253), nullable=True),
            sa.Column("credential_id", sa.String(1400), nullable=True, unique=True),
            sa.Column("public_key", sa.Text(), nullable=True),
            sa.Column("sign_count", sa.BigInteger(), nullable=False),
            sa.Column("totp_encrypted", sa.Text(), nullable=True),
            sa.Column("totp_step", sa.BigInteger(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_native_authenticators_user_id", "native_authenticators", ["user_id"])
    if not inspector.has_table("native_recovery_codes"):
        op.create_table(
            "native_recovery_codes",
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("code_hash", sa.String(64), primary_key=True),
        )
    if not inspector.has_table("native_auth_challenges"):
        op.create_table(
            "native_auth_challenges",
            sa.Column("id", sa.String(43), primary_key=True),
            sa.Column("purpose", sa.String(24), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_native_auth_challenges_expires_at", "native_auth_challenges", ["expires_at"])


def downgrade() -> None:
    for table in ("native_auth_challenges", "native_recovery_codes", "native_authenticators", "native_auth_profiles"):
        op.drop_table(table)
