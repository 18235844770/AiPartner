from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import get_settings
from app.modules.dialogue.domain.outreach_hold import outreach_block
from app.modules.notifications import repository
from app.modules.state.domain.snapshots import InteractionState
from app.modules.state.services.state_service import StateService
from app.modules.notifications.models import Notification, NotificationDelivery, NotificationPreference, UserDevice
from app.modules.notifications.presence import is_chat_active
from app.modules.notifications.providers import CHAT_BODY, TEST_BODY, TITLE, enabled_providers, send_push
from app.modules.notifications.service import clear_subscription
from app.shared.database.session import get_session_factory
from app.shared.exceptions.errors import ConflictError

MAX_ATTEMPTS = 4


def quiet_hours(preference: NotificationPreference, now: datetime) -> bool:
    start, end = preference.quiet_start, preference.quiet_end
    if not preference.quiet_hours_enabled or start is None or end is None:
        return False
    try:
        local = now.astimezone(ZoneInfo(preference.timezone)).time()
    except ZoneInfoNotFoundError:
        return True
    if start < end:
        return start <= local < end
    return local >= start or local < end


async def _outreach_blocks_companion_push(session: AsyncSession, notification: Notification, now: datetime) -> bool:
    if notification.payload.get("test") is True or notification.notification_type != "companion_message":
        return False
    if notification.companion_id is None:
        return False
    state = await StateService().find_companion_state(session, notification.companion_id)
    if state is None:
        return False
    try:
        interaction = InteractionState.model_validate(state.interaction)
    except ValidationError:
        return False
    return outreach_block(interaction, now) is not None


def can_push(notification: Notification, preference: NotificationPreference | None, now: datetime) -> bool:
    if notification.payload.get("test") is True:
        return True
    if preference is None or not preference.push_enabled or quiet_hours(preference, now):
        return False
    if notification.notification_type == "companion_message":
        return preference.companion_message_enabled
    return preference.system_enabled


async def queue_notification(
    session: AsyncSession, user_id: UUID, *,
    companion_id: UUID | None = None, message_id: UUID | None = None, test_device_id: str | None = None,
) -> UUID | None:
    providers = enabled_providers(get_settings())
    transaction = session.begin_nested() if session.in_transaction() else session.begin()
    async with transaction:
        is_test = test_device_id is not None
        device_filter = (
            UserDevice.user_id == user_id, UserDevice.revoked_at.is_(None),
            UserDevice.push_enabled, UserDevice.notification_permission == "granted",
            UserDevice.push_provider.in_(providers),
        )
        query = select(UserDevice).where(*device_filter)
        if is_test:
            query = query.where(UserDevice.device_id == test_device_id)
        devices = list(await session.scalars(query))
        if is_test and not devices:
            raise ConflictError("当前设备尚未启用可用的通知渠道")
        stmt = insert(Notification).values(
            user_id=user_id, companion_id=companion_id, message_id=message_id,
            notification_type="system" if is_test else "companion_message",
            title=TITLE, body=TEST_BODY if is_test else CHAT_BODY, payload={"test": True} if is_test else {},
            deep_link="/chat", dedupe_key=None if is_test else f"companion_message:{message_id}",
        ).on_conflict_do_nothing(
            index_elements=[Notification.user_id, Notification.dedupe_key],
            index_where=Notification.dedupe_key.is_not(None),
        ).returning(Notification)
        notification = await session.scalar(stmt)
        if notification is None:
            return None
        preference = None if is_test else await repository.get_preference(session, user_id)
        if can_push(notification, preference, datetime.now(UTC)):
            session.add_all([
                NotificationDelivery(notification_id=notification.id, device_id=device.id, provider=device.push_provider)
                for device in devices
            ])
        return notification.id


async def deliver_waiting(limit: int = 20) -> None:
    providers = enabled_providers(get_settings())
    if not providers:
        return
    async with get_session_factory()() as session:
        for _ in range(limit):
            async with session.begin():
                if not await deliver_next(session, providers):
                    return


async def deliver_next(session: AsyncSession, providers: set[str]) -> bool:
    now = datetime.now(UTC)
    delivery = await session.scalar(
        select(NotificationDelivery)
        .where(or_(NotificationDelivery.status == "pending", and_(
            NotificationDelivery.status == "failed", NotificationDelivery.next_retry_at <= now,
        )))
        .order_by(NotificationDelivery.created_at, NotificationDelivery.id)
        .with_for_update(skip_locked=True).limit(1),
    )
    if delivery is None:
        return False
    notification = await session.get(Notification, delivery.notification_id)
    device = await session.get(UserDevice, delivery.device_id, with_for_update=True)
    if notification is None or device is None:
        return True
    preference = await repository.get_preference(session, notification.user_id)
    delivery.next_retry_at = None
    if (
        device.user_id != notification.user_id or device.revoked_at is not None or not device.push_enabled
        or device.notification_permission != "granted" or device.push_provider != delivery.provider
        or delivery.provider not in providers or notification.is_read
        or not can_push(notification, preference, now)
        or notification.created_at < now - timedelta(minutes=30)
    ):
        delivery.status = "failed"
        delivery.error_code = "no_longer_eligible"
    elif notification.payload.get("test") is not True and await is_chat_active(device.user_id, device.device_id):
        delivery.status = "failed"
        delivery.error_code = "active_chat"
    elif await _outreach_blocks_companion_push(session, notification, now):
        delivery.status = "failed"
        delivery.error_code = "outreach_hold"
    else:
        result = await send_push(device, notification)
        delivery.attempt_count += 1
        delivery.error_code = result.code
        if result.accepted:
            delivery.status = "sent"
            delivery.provider_message_id = result.provider_message_id
            delivery.sent_at = datetime.now(UTC)
        else:
            delivery.status = "failed"
            if result.invalid_subscription:
                clear_subscription(device)
            elif result.retry_after is not None and delivery.attempt_count < MAX_ATTEMPTS:
                delay = max(result.retry_after, 30 * 2 ** (delivery.attempt_count - 1))
                delivery.next_retry_at = datetime.now(UTC) + timedelta(seconds=min(delay, 86_400))

    await session.flush()
    # Serialize aggregate status updates across deliveries for the same notification.
    await session.refresh(notification, with_for_update=True)
    states = (
        await session.execute(select(
            func.count().filter(NotificationDelivery.status == "sent"),
            func.count().filter(or_(
                NotificationDelivery.status == "pending", NotificationDelivery.next_retry_at.is_not(None),
            )),
        ).where(NotificationDelivery.notification_id == notification.id))
    ).one()
    sent, pending = states
    notification.status = "sent" if sent else "pending" if pending else "failed"
    return True
