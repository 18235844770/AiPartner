from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notifications import repository
from app.modules.notifications.models import Notification, NotificationPreference, UserDevice
from app.modules.notifications.schemas import (
    DevicePatch, DeviceRegistration, PreferencePatch, PushSubscription, WebPush,
)
from app.shared.exceptions.errors import AppError, ConflictError, NotFoundError


class InvalidNotificationInput(AppError):
    code = "validation_error"
    status_code = 422


def encode_cursor(notification: Notification) -> str:
    key = f"{notification.created_at.isoformat()}|{notification.id}"
    return urlsafe_b64encode(key.encode("ascii")).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        timestamp, identifier = urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("ascii").split("|")
        created_at = datetime.fromisoformat(timestamp)
        if created_at.tzinfo is None:
            raise ValueError
        return created_at.astimezone(UTC), UUID(identifier)
    except (ValueError, OverflowError, Base64Error) as exc:
        raise InvalidNotificationInput("通知分页游标无效") from exc


def clear_subscription(device: UserDevice) -> None:
    device.push_provider = None
    device.push_token = None
    device.push_endpoint = None
    device.push_p256dh = None
    device.push_auth = None
    device.push_enabled = False


async def require_device(session: AsyncSession, user_id: UUID, device_id: str) -> UserDevice:
    device = await repository.lock_device(session, user_id, device_id)
    if device is None or device.revoked_at is not None:
        raise NotFoundError("设备不存在")
    return device


async def require_notification(
    session: AsyncSession, user_id: UUID, notification_id: UUID, *, lock: bool = False,
) -> Notification:
    notification = await repository.get_notification(session, user_id, notification_id, lock=lock)
    if notification is None:
        raise NotFoundError("通知不存在")
    return notification


class NotificationService:
    async def require_registered_device(self, session: AsyncSession, user_id: UUID, device_id: str) -> None:
        async with session.begin():
            await require_device(session, user_id, device_id)

    async def register_device(self, session: AsyncSession, user_id: UUID, body: DeviceRegistration) -> UserDevice:
        async with session.begin():
            device = await repository.register_device(
                session, user_id, body.device_id, body.platform,
                body.model_dump(exclude_unset=True, include={"device_name", "app_version"}),
            )
            if device is None:
                raise ConflictError("已注册设备的平台不匹配")
            return device

    async def list_devices(self, session: AsyncSession, user_id: UUID) -> list[UserDevice]:
        return await repository.list_devices(session, user_id)

    async def patch_device(
        self, session: AsyncSession, user_id: UUID, device_id: str, body: DevicePatch,
    ) -> UserDevice:
        async with session.begin():
            device = await require_device(session, user_id, device_id)
            for key, value in body.model_dump(exclude_unset=True).items():
                setattr(device, key, value)
            eligible = device.notification_permission == "granted" and device.push_provider is not None
            if body.push_enabled is True and not eligible:
                raise ConflictError("开启推送需要有效凭证和设备通知权限")
            if not eligible:
                device.push_enabled = False
            device.last_active_at = datetime.now(UTC)
            await session.flush()
            await session.refresh(device)
            return device

    async def revoke_device(self, session: AsyncSession, user_id: UUID, device_id: str) -> None:
        async with session.begin():
            device = await repository.lock_device(session, user_id, device_id)
            if device is None:
                raise NotFoundError("设备不存在")
            if device.revoked_at is None:
                clear_subscription(device)
                device.notification_permission = "default"
                device.revoked_at = datetime.now(UTC)

    async def set_subscription(
        self, session: AsyncSession, user_id: UUID, device_id: str, body: PushSubscription,
    ) -> UserDevice:
        async with session.begin():
            device = await require_device(session, user_id, device_id)
            providers = {"web": {"web_push"}, "electron": {"web_push"}, "android": {"fcm"}, "ios": {"apns", "fcm"}}
            if body.provider not in providers[device.platform]:
                raise InvalidNotificationInput("推送渠道与设备平台不匹配")
            clear_subscription(device)
            device.push_provider = body.provider
            if isinstance(body, WebPush):
                device.push_endpoint = str(body.subscription.endpoint)
                device.push_p256dh = body.subscription.keys.p256dh
                device.push_auth = body.subscription.keys.auth
            else:
                device.push_token = body.token
            device.notification_permission = body.permission
            device.push_enabled = body.permission == "granted"
            await session.flush()
            await session.refresh(device)
            return device

    async def delete_subscription(self, session: AsyncSession, user_id: UUID, device_id: str) -> None:
        async with session.begin():
            device = await require_device(session, user_id, device_id)
            clear_subscription(device)

    async def list_notifications(
        self, session: AsyncSession, user_id: UUID, limit: int, is_read: bool | None, cursor: str | None,
    ) -> tuple[list[Notification], str | None]:
        before = decode_cursor(cursor) if cursor is not None else None
        rows = await repository.list_notifications(session, user_id, limit + 1, is_read, before)
        return rows[:limit], encode_cursor(rows[limit - 1]) if len(rows) > limit else None

    async def unread_count(self, session: AsyncSession, user_id: UUID) -> int:
        return await repository.unread_count(session, user_id)

    async def get_notification(self, session: AsyncSession, user_id: UUID, notification_id: UUID) -> Notification:
        return await require_notification(session, user_id, notification_id)

    async def mark_notification_read(
        self, session: AsyncSession, user_id: UUID, notification_id: UUID,
    ) -> Notification:
        async with session.begin():
            notification = await require_notification(session, user_id, notification_id, lock=True)
            if not notification.is_read:
                notification.is_read = True
                notification.read_at = datetime.now(UTC)
                await session.flush()
                await session.refresh(notification)
            return notification

    async def mark_all_read(self, session: AsyncSession, user_id: UUID) -> int:
        async with session.begin():
            return await repository.mark_all_read(session, user_id)

    async def delete_notification(self, session: AsyncSession, user_id: UUID, notification_id: UUID) -> None:
        async with session.begin():
            if not await repository.delete_notification(session, user_id, notification_id):
                raise NotFoundError("通知不存在")

    async def get_preference(self, session: AsyncSession, user_id: UUID) -> NotificationPreference | None:
        return await repository.get_preference(session, user_id)

    async def patch_preference(
        self, session: AsyncSession, user_id: UUID, timezone: str, body: PreferencePatch,
    ) -> NotificationPreference:
        async with session.begin():
            preference = await repository.lock_preference(session, user_id, timezone)
            for key, value in body.model_dump(exclude_unset=True).items():
                setattr(preference, key, value)
            if preference.quiet_hours_enabled and (
                preference.quiet_start is None or preference.quiet_end is None
                or preference.quiet_start == preference.quiet_end
            ):
                raise InvalidNotificationInput("启用免打扰时需要提供不同的开始和结束时间")
            return preference
