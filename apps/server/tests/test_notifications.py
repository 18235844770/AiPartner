import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from app.modules.identity.api.account_router import ACCESS_COOKIE
from app.modules.identity.repositories.models import AuthSession, User
from app.modules.identity.services.auth_service import token_hash
from app.modules.notifications.models import Notification, NotificationDelivery, UserDevice
from app.shared.database.session import get_session_factory

from test_accounts import MUTATION_HEADERS, account_client  # noqa: F401


@pytest.mark.parametrize(("method", "path", "body"), [
    ("GET", "/devices", None),
    ("POST", "/devices/register", {"device_id": "install", "platform": "web"}),
    ("PATCH", "/devices/install", {"device_name": "Browser"}),
    ("DELETE", "/devices/install", None),
    ("PUT", "/devices/install/push-subscription", {
        "provider": "fcm", "permission": "granted", "token": "private-token",
    }),
    ("DELETE", "/devices/install/push-subscription", None),
    ("GET", "/notifications", None),
    ("GET", "/notifications/unread-count", None),
    ("GET", "/notifications/00000000-0000-0000-0000-000000000000", None),
    ("POST", "/notifications/00000000-0000-0000-0000-000000000000/read", None),
    ("POST", "/notifications/read-all", None),
    ("DELETE", "/notifications/00000000-0000-0000-0000-000000000000", None),
    ("GET", "/notification-preferences", None),
    ("PATCH", "/notification-preferences", {"push_enabled": False}),
])
async def test_notification_routes_require_account(
    account_client: AsyncClient, method: str, path: str, body: dict | None,
) -> None:
    response = await account_client.request(method, f"/api{path}", headers=MUTATION_HEADERS, json=body)
    assert response.status_code == 401

@pytest.fixture
async def notification_accounts(account_client: AsyncClient):
    now = datetime.now(UTC)
    users = [
        User(id=uuid4(), username=f"test_{uuid4().hex}", password_hash="test-only",
             display_name="Notification test", timezone="Asia/Shanghai")
        for _ in range(2)
    ]
    tokens = [uuid4().hex for _ in users]
    factory = get_session_factory()
    async with factory.begin() as session:
        session.add_all(users)
        await session.flush()
        session.add_all([
            AuthSession(
                user_id=user.id, access_token_hash=token_hash(token), refresh_token_hash=token_hash(uuid4().hex),
                access_expires_at=now + timedelta(hours=1), expires_at=now + timedelta(hours=1), created_at=now,
            )
            for user, token in zip(users, tokens, strict=True)
        ])
    account_client.cookies.set(ACCESS_COOKIE, tokens[0])
    try:
        async with AsyncClient(transport=account_client._transport, base_url="https://test",
                               cookies={ACCESS_COOKIE: tokens[1]}) as other:
            yield account_client, other, users[0].id, users[1].id
    finally:
        async with factory.begin() as session:
            await session.execute(delete(User).where(User.id.in_([user.id for user in users])))


@pytest.mark.skipif(not os.environ.get("ACCOUNT_INTEGRATION_TESTS"), reason="requires migrated PostgreSQL")
async def test_device_lifecycle_and_account_isolation(notification_accounts) -> None:
    client, other, _, _ = notification_accounts
    installation = uuid4().hex
    path = f"/api/devices/{installation}"
    registration = {"device_id": installation, "platform": "web", "device_name": "Browser"}
    assert (await client.post("/api/devices/register", json=registration)).status_code == 403
    responses = await asyncio.gather(*(
        client.post("/api/devices/register", json=registration, headers=MUTATION_HEADERS) for _ in range(2)
    ))
    assert [response.status_code for response in responses] == [200, 200]
    device_id = responses[0].json()["id"]
    assert responses[1].json()["id"] == device_id
    assert (await other.get("/api/devices")).json() == []
    assert (await other.patch(path, json={}, headers=MUTATION_HEADERS)).status_code == 404

    subscription = {
        "provider": "web_push", "permission": "granted",
        "subscription": {
            "endpoint": f"https://push.example.com/{uuid4().hex}",
            "keys": {"p256dh": "secret-key", "auth": "secret-auth"},
        },
    }
    put = await client.put(f"{path}/push-subscription", json=subscription, headers=MUTATION_HEADERS)
    assert put.status_code == 200
    assert put.json()["push_enabled"] is True
    for value in ("secret-key", "secret-auth", "push.example.com"):
        assert value not in put.text
        assert value not in (await client.get("/api/devices")).text

    assert (await other.post("/api/devices/register", json=registration, headers=MUTATION_HEADERS)).status_code == 200
    assert (await other.put(f"{path}/push-subscription", json=subscription, headers=MUTATION_HEADERS)).status_code == 409
    denied = await client.patch(path, json={"notification_permission": "denied"}, headers=MUTATION_HEADERS)
    assert denied.json()["push_enabled"] is False
    assert (await client.delete(path, headers=MUTATION_HEADERS)).status_code == 204
    assert (await client.delete(path, headers=MUTATION_HEADERS)).status_code == 204
    assert (await client.get("/api/devices")).json() == []
    assert (await client.put(f"{path}/push-subscription", json=subscription, headers=MUTATION_HEADERS)).status_code == 404
    assert (await other.put(f"{path}/push-subscription", json=subscription, headers=MUTATION_HEADERS)).status_code == 200
    assert (await other.delete(f"{path}/push-subscription", headers=MUTATION_HEADERS)).status_code == 204
    restored = await client.post("/api/devices/register", json=registration, headers=MUTATION_HEADERS)
    assert restored.json()["id"] == device_id
    assert restored.json()["push_provider"] is None
    assert restored.json()["push_enabled"] is False


@pytest.mark.skipif(not os.environ.get("ACCOUNT_INTEGRATION_TESTS"), reason="requires migrated PostgreSQL")
async def test_notification_pagination_read_state_and_preferences(notification_accounts) -> None:
    client, other, user_id, other_id = notification_accounts
    notification_ids = sorted(uuid4() for _ in range(3))
    other_notification = uuid4()
    async with get_session_factory().begin() as session:
        session.add_all([
            Notification(id=identifier, user_id=owner, notification_type="system", title="Test", body="Test body")
            for owner, identifier in [(user_id, key) for key in notification_ids] + [(other_id, other_notification)]
        ])

    page = (await client.get("/api/notifications", params={"limit": 2, "is_read": "false"})).json()
    assert [item["id"] for item in page["items"]] == [str(key) for key in reversed(notification_ids[1:])]
    next_page = (await client.get("/api/notifications", params={"cursor": page["next_cursor"]})).json()
    assert [item["id"] for item in next_page["items"]] == [str(notification_ids[0])]
    assert next_page["next_cursor"] is None
    assert (await client.get("/api/notifications", params={"cursor": "invalid"})).status_code == 422

    path = f"/api/notifications/{notification_ids[0]}"
    assert (await other.get(path)).status_code == 404
    assert (await other.post(f"{path}/read", headers=MUTATION_HEADERS)).status_code == 404
    assert (await other.delete(path, headers=MUTATION_HEADERS)).status_code == 404
    marked = (await client.post(f"{path}/read", headers=MUTATION_HEADERS)).json()
    assert marked["is_read"] and marked["read_at"]
    repeated = (await client.post(f"{path}/read", headers=MUTATION_HEADERS)).json()
    assert repeated["read_at"] == marked["read_at"]
    assert (await client.get("/api/notifications/unread-count")).json() == {"count": 2}
    assert (await client.post("/api/notifications/read-all", headers=MUTATION_HEADERS)).json() == {"updated": 2}
    assert (await client.get("/api/notifications/unread-count")).json() == {"count": 0}
    assert (await other.get("/api/notifications/unread-count")).json() == {"count": 1}
    assert (await client.delete(path, headers=MUTATION_HEADERS)).status_code == 204
    assert (await client.get(path)).status_code == 404

    preferences = "/api/notification-preferences"
    defaults = (await client.get(preferences)).json()
    assert defaults["timezone"] == "Asia/Shanghai" and defaults["push_enabled"] is False
    invalid = await client.patch(preferences, json={"quiet_hours_enabled": True}, headers=MUTATION_HEADERS)
    assert invalid.status_code == 422
    update = {"quiet_hours_enabled": True, "quiet_start": "22:00:00", "quiet_end": "07:00:00", "push_enabled": True}
    assert (await client.patch(preferences, json=update, headers=MUTATION_HEADERS)).status_code == 200
    assert (await client.get(preferences)).json() == {**defaults, **update}
    assert (await other.get(preferences)).json() == defaults


@pytest.mark.skipif(not os.environ.get("ACCOUNT_INTEGRATION_TESTS"), reason="requires migrated PostgreSQL")
async def test_notification_and_delivery_uniqueness(notification_accounts) -> None:
    _, _, user_id, other_id = notification_accounts
    notification_id, device_id = uuid4(), uuid4()
    factory = get_session_factory()
    async with factory.begin() as session:
        session.add_all([
            Notification(id=notification_id, user_id=user_id, notification_type="system",
                         title="Test", body="Test", dedupe_key="system:test"),
            Notification(user_id=other_id, notification_type="system",
                         title="Test", body="Test", dedupe_key="system:test"),
            UserDevice(id=device_id, user_id=user_id, device_id="install", platform="web"),
        ])
        await session.flush()
        session.add(NotificationDelivery(notification_id=notification_id, device_id=device_id, provider="web_push"))

    with pytest.raises(IntegrityError, match="uq_notification_dedupe"):
        async with factory.begin() as session:
            session.add(Notification(user_id=user_id, notification_type="system",
                                     title="Test", body="Test", dedupe_key="system:test"))
    with pytest.raises(IntegrityError, match="uq_notification_delivery_device"):
        async with factory.begin() as session:
            session.add(NotificationDelivery(notification_id=notification_id, device_id=device_id, provider="web_push"))
