from datetime import datetime, time
from uuid import UUID

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text,
    Time, UniqueConstraint, Uuid, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.database.base import Base
from app.shared.database.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class UserDevice(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "user_devices"
    __table_args__ = (
        UniqueConstraint("user_id", "device_id", name="uq_user_device"),
        CheckConstraint("platform IN ('web', 'android', 'ios', 'electron')", name="platform"),
        CheckConstraint("notification_permission IN ('granted', 'denied', 'default')", name="permission"),
        CheckConstraint(
            "(push_provider IS NULL AND push_token IS NULL AND push_endpoint IS NULL "
            "AND push_p256dh IS NULL AND push_auth IS NULL) OR "
            "(push_provider IS NOT NULL AND ((push_provider = 'web_push' AND push_token IS NULL "
            "AND push_endpoint IS NOT NULL AND push_p256dh IS NOT NULL AND push_auth IS NOT NULL) OR "
            "(push_provider IN ('fcm', 'apns') AND push_token IS NOT NULL AND push_endpoint IS NULL "
            "AND push_p256dh IS NULL AND push_auth IS NULL)))",
            name="credential",
        ),
        CheckConstraint(
            "NOT push_enabled OR (revoked_at IS NULL AND push_provider IS NOT NULL "
            "AND notification_permission = 'granted')", name="push_enabled",
        ),
        Index("idx_user_devices_user", "user_id", postgresql_where=text("revoked_at IS NULL")),
        Index("idx_user_devices_push", "user_id", "push_enabled", postgresql_where=text("revoked_at IS NULL")),
        Index(
            "uq_user_devices_push_token", "push_provider", "push_token", unique=True,
            postgresql_where=text("push_token IS NOT NULL AND revoked_at IS NULL"),
        ),
        Index(
            "uq_user_devices_push_endpoint", "push_endpoint", unique=True,
            postgresql_where=text("push_endpoint IS NOT NULL AND revoked_at IS NULL"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"))
    device_id: Mapped[str] = mapped_column(String(128))
    platform: Mapped[str] = mapped_column(String(20))
    device_name: Mapped[str | None] = mapped_column(String(128))
    push_provider: Mapped[str | None] = mapped_column(String(20))
    push_token: Mapped[str | None] = mapped_column(Text)
    push_endpoint: Mapped[str | None] = mapped_column(Text)
    push_p256dh: Mapped[str | None] = mapped_column(Text)
    push_auth: Mapped[str | None] = mapped_column(Text)
    notification_permission: Mapped[str] = mapped_column(String(20), server_default="default")
    push_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    app_version: Mapped[str | None] = mapped_column(String(32))
    last_active_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Notification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "companion_id"], ["companions.owner_user_id", "companions.id"], ondelete="CASCADE",
        ),
        CheckConstraint(
            "notification_type IN ('companion_message', 'system', 'account', 'interaction')", name="type",
        ),
        CheckConstraint("status IN ('pending', 'sent', 'failed')", name="status"),
        CheckConstraint("is_read = (read_at IS NOT NULL)", name="read_state"),
        Index("idx_notifications_user_recent", "user_id", text("created_at DESC"), text("id DESC")),
        Index(
            "idx_notifications_user_unread", "user_id", text("created_at DESC"), text("id DESC"),
            postgresql_where=text("NOT is_read"),
        ),
        Index(
            "uq_notification_dedupe", "user_id", "dedupe_key", unique=True,
            postgresql_where=text("dedupe_key IS NOT NULL"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"))
    companion_id: Mapped[UUID | None]
    message_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("messages.id", ondelete="CASCADE"))
    notification_type: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    deep_link: Mapped[str | None] = mapped_column(Text)
    dedupe_key: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    is_read: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NotificationDelivery(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "notification_deliveries"
    __table_args__ = (
        UniqueConstraint("notification_id", "device_id", name="uq_notification_delivery_device"),
        CheckConstraint("provider IN ('web_push', 'fcm', 'apns')", name="provider"),
        CheckConstraint("status IN ('pending', 'processing', 'sent', 'failed')", name="status"),
        CheckConstraint("attempt_count >= 0", name="attempt_count"),
        Index("idx_notification_deliveries_device", "device_id"),
        Index(
            "idx_notification_deliveries_due", "next_retry_at", "created_at",
            postgresql_where=text("status = 'pending' OR (status = 'failed' AND next_retry_at IS NOT NULL)"),
        ),
    )

    notification_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("notifications.id", ondelete="CASCADE"))
    device_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("user_devices.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    provider_message_id: Mapped[str | None] = mapped_column(String(255))
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(Text)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NotificationPreference(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "notification_preferences"
    __table_args__ = (
        CheckConstraint(
            "NOT quiet_hours_enabled OR (quiet_start IS NOT NULL AND quiet_end IS NOT NULL "
            "AND quiet_start <> quiet_end)", name="quiet_hours",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    push_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    companion_message_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    system_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    quiet_hours_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    quiet_start: Mapped[time | None] = mapped_column(Time)
    quiet_end: Mapped[time | None] = mapped_column(Time)
    timezone: Mapped[str] = mapped_column(String(64))
