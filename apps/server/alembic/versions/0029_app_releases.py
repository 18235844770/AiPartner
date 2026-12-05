"""Add immutable version release metadata."""
import sqlalchemy as sa
from alembic import op

revision = "0029_app_releases"
down_revision = "0028_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "app_releases",
        sa.Column("platform", sa.String(16), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("version_code", sa.Integer(), nullable=False),
        sa.Column("version_name", sa.String(32), nullable=False),
        sa.Column("minimum_version_code", sa.Integer(), nullable=False),
        sa.Column("release_notes", sa.Text(), nullable=False),
        sa.Column("apk_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("platform", "channel", "version_code"),
        sa.CheckConstraint("version_code > 0 AND version_code <= 2100000000", name=op.f("ck_app_releases_version_code")),
        sa.CheckConstraint("minimum_version_code > 0 AND minimum_version_code <= version_code", name=op.f("ck_app_releases_minimum_version")),
        sa.CheckConstraint("apk_size > 0 AND apk_size <= 1073741824", name=op.f("ck_app_releases_apk_size")),
        sa.CheckConstraint("sha256 ~ '^[a-f0-9]{64}$'", name=op.f("ck_app_releases_sha256")),
    )


def downgrade() -> None:
    op.drop_table("app_releases")
