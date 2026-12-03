"""Store normalized chat images with the owning message lifecycle."""

import sqlalchemy as sa
from alembic import op

revision = "0027_chat_images"
down_revision = "0026_chatanywhere_decisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "message_images",
        sa.Column("message_id", sa.Uuid(), sa.ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("jpeg", sa.LargeBinary(), nullable=False),
        sa.Column("visual_summary", sa.Text(), nullable=True),
        sa.CheckConstraint("octet_length(jpeg) BETWEEN 1 AND 1048576", name="jpeg_size"),
    )


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM message_images) THEN
            RAISE EXCEPTION 'Cannot downgrade while chat images exist';
        END IF;
    END $$""")
    op.drop_table("message_images")
