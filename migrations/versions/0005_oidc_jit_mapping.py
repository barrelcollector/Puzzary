"""Add OIDC JIT admission, claim mapping, and managed access grants.

Revision ID: 0005_oidc_jit_mapping
Revises: 0004_oidc_lifecycle
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0005_oidc_jit_mapping"
down_revision = "0004_oidc_lifecycle"
branch_labels = None
depends_on = None


def _table_names() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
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

    add_provider(sa.Column("default_role_id", sa.Integer(), nullable=True))
    add_provider(sa.Column("admission_claim", sa.String(length=120), nullable=False, server_default=""))
    add_provider(sa.Column("admission_values", sa.JSON(), nullable=False, server_default="[]"))
    add_provider(sa.Column("sync_display_name_on_login", sa.Boolean(), nullable=False, server_default=sa.false()))
    add_provider(sa.Column("sync_email_on_login", sa.Boolean(), nullable=False, server_default=sa.false()))
    add_provider(sa.Column("sync_mappings_on_login", sa.Boolean(), nullable=False, server_default=sa.true()))
    add_identity(sa.Column("last_mapping_sync_at", sa.DateTime(timezone=True), nullable=True))
    add_identity(sa.Column("last_mapping_status", sa.String(length=24), nullable=False, server_default=""))
    add_identity(sa.Column("last_mapping_message", sa.String(length=300), nullable=False, server_default=""))

    foreign_keys = {fk.get("name") for fk in inspector.get_foreign_keys("oidc_providers")}
    if "fk_oidc_providers_default_role_id" not in foreign_keys:
        with op.batch_alter_table("oidc_providers") as batch:
            batch.create_foreign_key(
                "fk_oidc_providers_default_role_id", "permission_roles", ["default_role_id"], ["id"],
                ondelete="SET NULL",
            )

    tables = _table_names()
    if "account_groups" not in tables:
        op.create_table(
            "account_groups",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(length=80), nullable=False, unique=True),
            sa.Column("description", sa.String(length=255), nullable=False, server_default=""),
        )
    tables = _table_names()
    if "account_group_user_links" not in tables:
        op.create_table(
            "account_group_user_links",
            sa.Column("group_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(["group_id"], ["account_groups.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("group_id", "user_id"),
        )
    if "account_group_role_links" not in tables:
        op.create_table(
            "account_group_role_links",
            sa.Column("group_id", sa.Integer(), nullable=False),
            sa.Column("role_id", sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(["group_id"], ["account_groups.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["role_id"], ["permission_roles.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("group_id", "role_id"),
        )
    if "oidc_claim_mappings" not in tables:
        op.create_table(
            "oidc_claim_mappings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("provider_id", sa.Integer(), nullable=False),
            sa.Column("source_claim", sa.String(length=120), nullable=False),
            sa.Column("external_value", sa.String(length=200), nullable=False),
            sa.Column("target_role_id", sa.Integer(), nullable=True),
            sa.Column("target_group_id", sa.Integer(), nullable=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("privileged_approved", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_by_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["provider_id"], ["oidc_providers.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["target_role_id"], ["permission_roles.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["target_group_id"], ["account_groups.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="SET NULL"),
            sa.UniqueConstraint(
                "provider_id", "source_claim", "external_value", "target_role_id", "target_group_id",
                name="uq_oidc_claim_mapping_target",
            ),
            sa.CheckConstraint(
                "(target_role_id IS NOT NULL AND target_group_id IS NULL) OR "
                "(target_role_id IS NULL AND target_group_id IS NOT NULL)",
                name="ck_oidc_claim_mapping_one_target",
            ),
        )
        op.create_index("ix_oidc_claim_mappings_provider_id", "oidc_claim_mappings", ["provider_id"])
    tables = _table_names()
    if "oidc_managed_role_grants" not in tables:
        op.create_table(
            "oidc_managed_role_grants",
            sa.Column("identity_id", sa.Integer(), nullable=False),
            sa.Column("mapping_id", sa.Integer(), nullable=False),
            sa.Column("role_id", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["identity_id"], ["oidc_identities.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["mapping_id"], ["oidc_claim_mappings.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["role_id"], ["permission_roles.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("identity_id", "mapping_id"),
        )
        op.create_index("ix_oidc_managed_role_grants_role_id", "oidc_managed_role_grants", ["role_id"])
    if "oidc_managed_group_grants" not in tables:
        op.create_table(
            "oidc_managed_group_grants",
            sa.Column("identity_id", sa.Integer(), nullable=False),
            sa.Column("mapping_id", sa.Integer(), nullable=False),
            sa.Column("group_id", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["identity_id"], ["oidc_identities.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["mapping_id"], ["oidc_claim_mappings.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["group_id"], ["account_groups.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("identity_id", "mapping_id"),
        )
        op.create_index("ix_oidc_managed_group_grants_group_id", "oidc_managed_group_grants", ["group_id"])
    if "oidc_access_decisions" not in tables:
        op.create_table(
            "oidc_access_decisions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("provider_id", sa.Integer(), nullable=False),
            sa.Column("identity_id", sa.Integer(), nullable=True),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("subject_hash", sa.String(length=64), nullable=False),
            sa.Column("decision", sa.String(length=24), nullable=False),
            sa.Column("reason", sa.String(length=300), nullable=False, server_default=""),
            sa.Column("details", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["provider_id"], ["oidc_providers.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["identity_id"], ["oidc_identities.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        )
        op.create_index("ix_oidc_access_decisions_provider_id", "oidc_access_decisions", ["provider_id"])
        op.create_index("ix_oidc_access_decisions_identity_id", "oidc_access_decisions", ["identity_id"])
        op.create_index("ix_oidc_access_decisions_user_id", "oidc_access_decisions", ["user_id"])
        op.create_index("ix_oidc_access_decisions_subject_hash", "oidc_access_decisions", ["subject_hash"])
        op.create_index("ix_oidc_access_decisions_decision", "oidc_access_decisions", ["decision"])
        op.create_index("ix_oidc_access_decisions_created_at", "oidc_access_decisions", ["created_at"])


def downgrade() -> None:
    raise RuntimeError(
        "OIDC managed access state is not downgraded in place. Restore the matching pre-upgrade backup."
    )
