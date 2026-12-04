import os
from datetime import UTC, datetime, time
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.config.settings import get_settings
from app.modules.notifications import delivery
from app.modules.notifications.delivery import quiet_hours
from app.modules.notifications.models import Notification, NotificationDelivery, NotificationPreference, UserDevice
from app.modules.notifications.providers import PushResult, is_web_push_endpoint
from app.shared.database.session import get_session_factory
from test_accounts import account_client  # noqa: F401
from test_notifications import notification_accounts  # noqa: F401


@pytest.mark.parametrize(("url", "valid"), [
    ("https://fcm.googleapis.com/fcm/send/example", True),
    ("https://web.push.apple.com/Qexample", True),
    ("https://updates.push.services.mozilla.com/wpush/v2/example", True),
    ("https://fcm.googleapis.com.example.net/fcm/send/example", False),
    ("https://fcm.googleapis.com:8443/fcm/send/example", False),
    ("https://127.0.0.1/example", False),
    ("https://user@web.push.apple.com/example", False),
])
def test_web_push_endpoint_is_limited_to_supported_services(url: str, valid: bool) -> None:
    assert is_web_push_endpoint(url) is valid


def test_quiet_hours_cross_midnight_in_user_timezone() -> None:
    preference = NotificationPreference(
        timezone="Asia/Shanghai", quiet_hours_enabled=True, quiet_start=time(22), quiet_end=time(7),
    )
    assert quiet_hours(preference, datetime(2026, 12, 4, 14, tzinfo=UTC))
    assert quiet_hours(preference, datetime(2026, 12, 4, 22, tzinfo=UTC))
    assert not quiet_hours(preference, datetime(2026, 12, 4, 23, tzinfo=UTC))


@pytest.mark.skipif(not os.environ.get("ACCOUNT_INTEGRATION_TESTS"), reason="requires migrated PostgreSQL")
async def test_notification_queue_retries_then_disables_expired_subscription(
    notification_accounts, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, user_id, _ = notification_accounts
    monkeypatch.setenv("FCM_PROJECT_ID", "test-push")
    get_settings.cache_clear()
    factory = get_session_factory()
    async with factory.begin() as session:
        session.add(UserDevice(
            user_id=user_id, device_id="delivery-test", platform="android", push_provider="fcm",
            push_token=str(user_id), push_enabled=True, notification_permission="granted",
        ))
    send = AsyncMock(side_effect=[PushResult(False, "rate_limited", retry_after=90),
                                  PushResult(False, "unregistered", invalid_subscription=True)])
    monkeypatch.setattr(delivery, "send_push", send)
    async with factory() as session:
        notification_id = await delivery.queue_notification(session, user_id, test_device_id="delivery-test")
        assert notification_id is not None
        async with session.begin():
            assert await delivery.deliver_next(session, {"fcm"})
        async with session.begin():
            record = (await session.scalars(select(NotificationDelivery).where(
                NotificationDelivery.notification_id == notification_id,
            ))).one()
            assert record.attempt_count == 1 and record.next_retry_at is not None
            assert (record.next_retry_at - datetime.now(UTC)).total_seconds() >= 85
            record.next_retry_at = datetime.now(UTC)
        async with session.begin():
            assert await delivery.deliver_next(session, {"fcm"})
        async with session.begin():
            device = await session.get(UserDevice, record.device_id, populate_existing=True)
            notification = await session.get(Notification, notification_id, populate_existing=True)
            assert record.attempt_count == 2 and record.next_retry_at is None
            assert device is not None and not device.push_enabled and device.push_token is None
            assert notification is not None and notification.status == "failed"
            assert send.await_count == 2
