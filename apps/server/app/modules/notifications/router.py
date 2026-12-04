from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from app.config.settings import get_settings
from app.modules.identity.api.account_router import Account, DatabaseSession, Mutation, auth, limit_authentication
from app.modules.notifications.delivery import queue_notification
from app.modules.notifications.presence import update_presence
from app.modules.notifications.providers import enabled_providers
from app.modules.notifications.schemas import (
    DeviceId, DevicePatch, DeviceRegistration, DeviceResponse, NotificationPage, NotificationResponse,
    PreferencePatch, PreferenceResponse, PushSubscription, ReadAllResult, UnreadCount,
)
from app.modules.notifications.service import NotificationService


def private_response(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(tags=["notifications"], dependencies=[Depends(private_response)])
service = NotificationService()

class PushConfiguration(BaseModel):
    web_push_public_key: str | None
    fcm_enabled: bool


class TestNotificationRequest(BaseModel):
    device_id: DeviceId


class ChatPresence(BaseModel):
    active: bool


@router.put("/devices/{device_id}/chat-presence", status_code=204, dependencies=Mutation)
async def chat_presence(
    device_id: DeviceId, body: ChatPresence, account: Account, session: DatabaseSession,
) -> None:
    await service.require_registered_device(session, account.user_id, device_id)
    await update_presence(account.user_id, device_id, body.active)


@router.get("/notifications/push-config")
async def push_config(account: Account) -> PushConfiguration:
    settings = get_settings()
    providers = enabled_providers(settings)
    return PushConfiguration(
        web_push_public_key=settings.web_push_public_key if "web_push" in providers else None,
        fcm_enabled="fcm" in providers,
    )


@router.post("/notifications/test", status_code=202, dependencies=Mutation)
async def test_notification(
    body: TestNotificationRequest, request: Request, account: Account, session: DatabaseSession,
) -> None:
    await limit_authentication(request, f"push-test:{account.user_id}", 3)
    await queue_notification(session, account.user_id, test_device_id=body.device_id)


@router.post("/devices/register", dependencies=Mutation)
async def register_device(body: DeviceRegistration, account: Account, session: DatabaseSession) -> DeviceResponse:
    return DeviceResponse.model_validate(await service.register_device(session, account.user_id, body))


@router.get("/devices")
async def list_devices(account: Account, session: DatabaseSession) -> list[DeviceResponse]:
    devices = await service.list_devices(session, account.user_id)
    return [DeviceResponse.model_validate(device) for device in devices]


@router.patch("/devices/{device_id}", dependencies=Mutation)
async def patch_device(
    device_id: DeviceId, body: DevicePatch, account: Account, session: DatabaseSession,
) -> DeviceResponse:
    return DeviceResponse.model_validate(await service.patch_device(session, account.user_id, device_id, body))


@router.delete("/devices/{device_id}", status_code=204, dependencies=Mutation)
async def revoke_device(device_id: DeviceId, account: Account, session: DatabaseSession) -> None:
    await service.revoke_device(session, account.user_id, device_id)


@router.put("/devices/{device_id}/push-subscription", dependencies=Mutation)
async def set_subscription(
    device_id: DeviceId, body: PushSubscription, account: Account, session: DatabaseSession,
) -> DeviceResponse:
    return DeviceResponse.model_validate(await service.set_subscription(session, account.user_id, device_id, body))


@router.delete("/devices/{device_id}/push-subscription", status_code=204, dependencies=Mutation)
async def delete_subscription(device_id: DeviceId, account: Account, session: DatabaseSession) -> None:
    await service.delete_subscription(session, account.user_id, device_id)


@router.get("/notifications")
async def list_notifications(
    account: Account, session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    is_read: bool | None = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9_-]+$")] = None,
) -> NotificationPage:
    items, next_cursor = await service.list_notifications(session, account.user_id, limit, is_read, cursor)
    return NotificationPage(items=[NotificationResponse.model_validate(item) for item in items], next_cursor=next_cursor)


@router.get("/notifications/unread-count")
async def unread_count(account: Account, session: DatabaseSession) -> UnreadCount:
    return UnreadCount(count=await service.unread_count(session, account.user_id))


@router.post("/notifications/read-all", dependencies=Mutation)
async def mark_all_read(account: Account, session: DatabaseSession) -> ReadAllResult:
    return ReadAllResult(updated=await service.mark_all_read(session, account.user_id))


@router.get("/notifications/{id}")
async def get_notification(id: UUID, account: Account, session: DatabaseSession) -> NotificationResponse:
    return NotificationResponse.model_validate(await service.get_notification(session, account.user_id, id))


@router.post("/notifications/{id}/read", dependencies=Mutation)
async def mark_notification_read(id: UUID, account: Account, session: DatabaseSession) -> NotificationResponse:
    return NotificationResponse.model_validate(await service.mark_notification_read(session, account.user_id, id))


@router.delete("/notifications/{id}", status_code=204, dependencies=Mutation)
async def delete_notification(id: UUID, account: Account, session: DatabaseSession) -> None:
    await service.delete_notification(session, account.user_id, id)


@router.get("/notification-preferences")
async def get_preference(account: Account, session: DatabaseSession) -> PreferenceResponse:
    user = await auth.get_user(session, account)
    preference = await service.get_preference(session, account.user_id)
    if preference is None:
        return PreferenceResponse(timezone=user.timezone)
    return PreferenceResponse.model_validate(preference)


@router.patch("/notification-preferences", dependencies=Mutation)
async def patch_preference(body: PreferencePatch, account: Account, session: DatabaseSession) -> PreferenceResponse:
    user = await auth.get_user(session, account)
    preference = await service.patch_preference(session, account.user_id, user.timezone, body)
    return PreferenceResponse.model_validate(preference)
