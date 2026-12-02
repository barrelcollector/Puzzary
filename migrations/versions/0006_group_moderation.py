"""Add Group Solve moderation and spectator state.

Revision ID: 0006_group_moderation
Revises: 0005_oidc_jit_mapping
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0006_group_moderation"
down_revision = "0005_oidc_jit_mapping"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    group_columns = {column["name"] for column in inspector.get_columns("group_solves")}
    member_columns = {column["name"] for column in inspector.get_columns("group_members")}
    if "join_locked" not in group_columns:
        op.add_column("group_solves", sa.Column("join_locked", sa.Boolean(), nullable=False, server_default=sa.false()))
    if "edits_paused" not in group_columns:
        op.add_column("group_solves", sa.Column("edits_paused", sa.Boolean(), nullable=False, server_default=sa.false()))
    if "role" not in member_columns:
        op.add_column("group_members", sa.Column("role", sa.String(length=16), nullable=False, server_default="player"))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    member_columns = {column["name"] for column in inspector.get_columns("group_members")}
    group_columns = {column["name"] for column in inspector.get_columns("group_solves")}
    if "role" in member_columns:
        op.drop_column("group_members", "role")
    if "edits_paused" in group_columns:
        op.drop_column("group_solves", "edits_paused")
    if "join_locked" in group_columns:
        op.drop_column("group_solves", "join_locked")
