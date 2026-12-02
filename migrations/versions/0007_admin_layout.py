"""Persist each administrator's selected admin layout.

Revision ID: 0007_admin_layout
Revises: 0006_group_moderation
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0007_admin_layout"
down_revision = "0006_group_moderation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("users")}
    if "admin_layout" not in columns:
        op.add_column(
            "users",
            sa.Column("admin_layout", sa.String(length=12), nullable=False, server_default="new"),
        )


def downgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("users")}
    if "admin_layout" in columns:
        op.drop_column("users", "admin_layout")
