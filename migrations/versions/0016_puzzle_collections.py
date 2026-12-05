"""Add curated puzzle collections and account bookmarks."""
from alembic import op
import sqlalchemy as sa


revision = "0016_puzzle_collections"
down_revision = "0015_puzzle_revisions"
branch_labels = None
depends_on = None


def upgrade():
    if sa.inspect(op.get_bind()).has_table("puzzle_collections"):
        return
    op.create_table(
        "puzzle_collections",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("visibility", sa.String(16), nullable=False),
        sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("cover_image", sa.LargeBinary(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_puzzle_collections_created_by_id", "puzzle_collections", ["created_by_id"])
    op.create_index("ix_puzzle_collections_visibility", "puzzle_collections", ["visibility"])
    op.create_table(
        "puzzle_collection_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("collection_id", sa.String(26), sa.ForeignKey("puzzle_collections.id", ondelete="CASCADE"), nullable=False),
        sa.Column("puzzle_id", sa.String(26), sa.ForeignKey("puzzles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.UniqueConstraint("collection_id", "puzzle_id", name="uq_puzzle_collection_puzzle"),
    )
    for column in ("collection_id", "puzzle_id"):
        op.create_index(f"ix_puzzle_collection_entries_{column}", "puzzle_collection_entries", [column])
    for table, column, target in (
        ("collection_tag_links", "tag_id", "puzzle_tags.id"),
        ("collection_viewer_links", "user_id", "users.id"),
        ("collection_bookmarks", "user_id", "users.id"),
    ):
        op.create_table(
            table,
            sa.Column("collection_id", sa.String(26), sa.ForeignKey("puzzle_collections.id", ondelete="CASCADE"), primary_key=True),
            sa.Column(column, sa.Integer(), sa.ForeignKey(target, ondelete="CASCADE"), primary_key=True),
        )
        op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade():
    for table in ("collection_bookmarks", "collection_viewer_links", "collection_tag_links",
                  "puzzle_collection_entries", "puzzle_collections"):
        op.drop_table(table)
