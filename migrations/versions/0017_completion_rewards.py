"""Add optional completion rewards and personal earned receipts."""
from alembic import op
import sqlalchemy as sa

revision = "0017_completion_rewards"
down_revision = "0016_puzzle_collections"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("completion_rewards"):
        op.create_table(
            "completion_rewards",
            sa.Column("scope", sa.String(16), primary_key=True),
            sa.Column("scope_id", sa.String(26), primary_key=True),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("image", sa.LargeBinary()),
            sa.Column("alt_text", sa.String(250), nullable=False),
        )
    if not inspector.has_table("earned_rewards"):
        op.create_table(
            "earned_rewards",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("scope", sa.String(16), nullable=False),
            sa.Column("scope_id", sa.String(26), nullable=False),
            sa.Column("earned_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("revealed_at", sa.DateTime(timezone=True)),
            sa.UniqueConstraint("user_id", "scope", "scope_id", name="uq_earned_reward_user_scope"),
        )
        op.create_index("ix_earned_rewards_user_revealed", "earned_rewards", ["user_id", "revealed_at"])


def downgrade():
    op.drop_table("earned_rewards")
    op.drop_table("completion_rewards")
