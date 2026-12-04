from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notifications.models import Notification, NotificationPreference, UserDevice


async def register_device(
    session: AsyncSession, user_id: UUID, device_id: str, platform: str, metadata: dict[str, str | None],
) -> UserDevice | None:
    stmt = insert(UserDevice).values(
        user_id=user_id, device_id=device_id, platform=platform, last_active_at=func.now(), **metadata,
    )
    return await session.scalar(stmt.on_conflict_do_update(
        constraint="uq_user_device",
        set_={**metadata, "platform": platform, "revoked_at": None,
              "last_active_at": func.now(), "updated_at": func.now()},
        where=(UserDevice.platform == platform) | UserDevice.revoked_at.is_not(None),
    ).returning(UserDevice))


async def list_devices(session: AsyncSession, user_id: UUID) -> list[UserDevice]:
    rows = await session.scalars(
        select(UserDevice).where(UserDevice.user_id == user_id, UserDevice.revoked_at.is_(None))
        .order_by(UserDevice.last_active_at.desc().nulls_last(), UserDevice.id.desc()),
    )
    return list(rows)


async def lock_device(session: AsyncSession, user_id: UUID, device_id: str) -> UserDevice | None:
    return await session.scalar(select(UserDevice).where(
        UserDevice.user_id == user_id, UserDevice.device_id == device_id,
    ).with_for_update())


async def list_notifications(
    session: AsyncSession, user_id: UUID, limit: int, is_read: bool | None, before: tuple[datetime, UUID] | None,
) -> list[Notification]:
    query = select(Notification).where(Notification.user_id == user_id)
    if is_read is not None:
        query = query.where(Notification.is_read == is_read)
    if before is not None:
        query = query.where(tuple_(Notification.created_at, Notification.id) < before)
    rows = await session.scalars(query.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit))
    return list(rows)


async def unread_count(session: AsyncSession, user_id: UUID) -> int:
    return await session.scalar(
        select(func.count()).select_from(Notification).where(Notification.user_id == user_id, ~Notification.is_read),
    ) or 0


async def get_notification(
    session: AsyncSession, user_id: UUID, notification_id: UUID, *, lock: bool = False,
) -> Notification | None:
    query = select(Notification).where(Notification.user_id == user_id, Notification.id == notification_id)
    return await session.scalar(query.with_for_update() if lock else query)


async def mark_all_read(session: AsyncSession, user_id: UUID) -> int:
    result = await session.execute(
        update(Notification).where(Notification.user_id == user_id, ~Notification.is_read)
        .values(is_read=True, read_at=func.now()),
    )
    return result.rowcount


async def delete_notification(session: AsyncSession, user_id: UUID, notification_id: UUID) -> bool:
    removed = await session.scalar(
        delete(Notification).where(Notification.user_id == user_id, Notification.id == notification_id)
        .returning(Notification.id),
    )
    return removed is not None


async def get_preference(session: AsyncSession, user_id: UUID) -> NotificationPreference | None:
    return await session.scalar(select(NotificationPreference).where(NotificationPreference.user_id == user_id))


async def lock_preference(session: AsyncSession, user_id: UUID, timezone: str) -> NotificationPreference:
    await session.execute(insert(NotificationPreference).values(user_id=user_id, timezone=timezone)
                          .on_conflict_do_nothing(index_elements=[NotificationPreference.user_id]))
    return (await session.scalars(
        select(NotificationPreference).where(NotificationPreference.user_id == user_id).with_for_update(),
    )).one()
