"""Index reverse tag lookups and chronological puzzle pagination."""
from alembic import op
from sqlalchemy import inspect


revision = "0011_admin_indexes"
down_revision = "0010_native_auth"
branch_labels = None
depends_on = None

INDEXES = {
    "puzzle_tag_links": ("ix_puzzle_tag_links_tag_id", ["tag_id"]),
    "word_bank_tag_links": ("ix_word_bank_tag_links_tag_id", ["tag_id"]),
    "dictionary_word_tag_links": ("ix_dictionary_word_tag_links_tag_id", ["tag_id"]),
    "dictionary_definition_tag_links": ("ix_dictionary_definition_tag_links_tag_id", ["tag_id"]),
    "puzzles": ("ix_puzzles_created_at_id", ["created_at", "id"]),
}


def upgrade():
    inspector = inspect(op.get_bind())
    for table, (name, columns) in INDEXES.items():
        if name not in {index["name"] for index in inspector.get_indexes(table)}:
            op.create_index(name, table, columns)


def downgrade():
    for table, (name, _) in INDEXES.items():
        op.drop_index(name, table_name=table)
