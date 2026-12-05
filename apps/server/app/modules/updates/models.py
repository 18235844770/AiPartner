from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.database.base import Base


class AppRelease(Base):
    __tablename__ = "app_releases"
    __table_args__ = (
        CheckConstraint("version_code > 0 AND version_code <= 2100000000", name="version_code"),
        CheckConstraint("minimum_version_code > 0 AND minimum_version_code <= version_code", name="minimum_version"),
        CheckConstraint("apk_size > 0 AND apk_size <= 1073741824", name="apk_size"),
        CheckConstraint("sha256 ~ '^[a-f0-9]{64}$'", name="sha256"),
    )

    platform: Mapped[str] = mapped_column(String(16), primary_key=True)
    channel: Mapped[str] = mapped_column(String(32), primary_key=True)
    version_code: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_name: Mapped[str] = mapped_column(String(32))
    minimum_version_code: Mapped[int] = mapped_column(Integer)
    release_notes: Mapped[str] = mapped_column(Text)
    apk_size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
