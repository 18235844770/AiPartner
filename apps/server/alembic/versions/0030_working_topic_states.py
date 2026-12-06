"""Add conversation topic lifecycle state."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0030_working_topic_states"
down_revision = "0029_app_releases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "working_memories",
        sa.Column("topic_states", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("working_memories", "topic_states")
