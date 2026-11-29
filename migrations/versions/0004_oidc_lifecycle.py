"""Add OIDC identity lifecycle revocation state.

Revision ID: 0004_oidc_lifecycle
Revises: 0003_public_registration
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0004_oidc_lifecycle"
down_revision = "0003_public_registration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    provider_columns = {column["name"] for column in inspector.get_columns("oidc_providers")}
    identity_columns = {column["name"] for column in inspector.get_columns("oidc_identities")}

    def add_provider(column: sa.Column) -> None:
        if column.name not in provider_columns:
            op.add_column("oidc_providers", column)
            provider_columns.add(column.name)

    def add_identity(column: sa.Column) -> None:
        if column.name not in identity_columns:
            op.add_column("oidc_identities", column)
            identity_columns.add(column.name)

    add_provider(sa.Column("lifecycle_sync_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    add_provider(sa.Column("lifecycle_webhook_secret_encrypted", sa.Text(), nullable=False, server_default=""))
    add_provider(sa.Column("lifecycle_disable_local_access", sa.Boolean(), nullable=False, server_default=sa.true()))
    add_provider(sa.Column("last_lifecycle_event_at", sa.DateTime(timezone=True), nullable=True))
    add_provider(sa.Column("last_lifecycle_status", sa.String(length=24), nullable=False, server_default=""))
    add_provider(sa.Column("last_lifecycle_message", sa.String(length=300), nullable=False, server_default=""))

    add_identity(sa.Column("lifecycle_active", sa.Boolean(), nullable=False, server_default=sa.true()))
    add_identity(sa.Column("user_disabled_by_lifecycle", sa.Boolean(), nullable=False, server_default=sa.false()))
    add_identity(sa.Column("last_lifecycle_event_at", sa.DateTime(timezone=True), nullable=True))
    add_identity(sa.Column("last_lifecycle_event_hash", sa.String(length=64), nullable=False, server_default=""))

    if "oidc_lifecycle_events" in inspector.get_table_names():
        return
    op.create_table(
        "oidc_lifecycle_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider_id", sa.Integer(), nullable=False),
        sa.Column("identity_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("event_hash", sa.String(length=64), nullable=False),
        sa.Column("subject_hash", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("message", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["provider_id"], ["oidc_providers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["identity_id"], ["oidc_identities.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_oidc_lifecycle_events_provider_id", "oidc_lifecycle_events", ["provider_id"])
    op.create_index("ix_oidc_lifecycle_events_identity_id", "oidc_lifecycle_events", ["identity_id"])
    op.create_index("ix_oidc_lifecycle_events_user_id", "oidc_lifecycle_events", ["user_id"])
    op.create_index("ix_oidc_lifecycle_events_event_hash", "oidc_lifecycle_events", ["event_hash"], unique=True)
    op.create_index("ix_oidc_lifecycle_events_subject_hash", "oidc_lifecycle_events", ["subject_hash"])
    op.create_index("ix_oidc_lifecycle_events_occurred_at", "oidc_lifecycle_events", ["occurred_at"])


def downgrade() -> None:
    raise RuntimeError(
        "OIDC lifecycle revocation state is not downgraded in place. "
        "Restore the matching pre-upgrade database backup."
    )
