from datetime import datetime, time
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_validator

Platform = Literal["web", "android", "ios", "electron"]
Provider = Literal["web_push", "fcm", "apns"]
Permission = Literal["granted", "denied", "default"]
DeviceId = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._~-]+$")]
DeviceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[^\x00]+$")]
AppVersion = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32, pattern=r"^[^\x00]+$")]
Credential = Annotated[str, StringConstraints(min_length=1, max_length=2048, pattern=r"^[!-~]+$")]


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DeviceRegistration(RequestBody):
    device_id: DeviceId
    platform: Platform
    device_name: DeviceName | None = None
    app_version: AppVersion | None = None


class DevicePatch(RequestBody):
    device_name: DeviceName | None = None
    app_version: AppVersion | None = None
    notification_permission: Permission | None = None
    push_enabled: bool | None = None

    @field_validator("notification_permission", "push_enabled")
    @classmethod
    def require_value(cls, value: str | bool | None) -> str | bool:
        if value is None:
            raise ValueError("字段不能为 null")
        return value


class PushKeys(RequestBody):
    p256dh: Credential
    auth: Credential


class WebSubscription(RequestBody):
    endpoint: HttpUrl
    keys: PushKeys

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, url: HttpUrl) -> HttpUrl:
        if url.scheme != "https" or url.username or url.password or url.fragment:
            raise ValueError("推送地址必须是无登录信息和片段的 HTTPS URL")
        return url


class WebPush(RequestBody):
    provider: Literal["web_push"]
    subscription: WebSubscription
    permission: Permission


class NativePush(RequestBody):
    provider: Literal["fcm", "apns"]
    token: Credential
    permission: Permission


PushSubscription = Annotated[WebPush | NativePush, Field(discriminator="provider")]


class DeviceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    device_id: str
    platform: Platform
    device_name: str | None
    push_provider: Provider | None
    notification_permission: Permission
    push_enabled: bool
    app_version: str | None
    last_active_at: datetime | None
    created_at: datetime
    updated_at: datetime


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    companion_id: UUID | None
    message_id: UUID | None
    notification_type: Literal["companion_message", "system", "account", "interaction"]
    title: str
    body: str
    payload: dict[str, object]
    deep_link: str | None
    status: Literal["pending", "sent", "failed"]
    is_read: bool
    read_at: datetime | None
    created_at: datetime
    updated_at: datetime


class NotificationPage(BaseModel):
    items: list[NotificationResponse]
    next_cursor: str | None


class UnreadCount(BaseModel):
    count: int


class ReadAllResult(BaseModel):
    updated: int


class PreferencePatch(RequestBody):
    push_enabled: bool | None = None
    companion_message_enabled: bool | None = None
    system_enabled: bool | None = None
    quiet_hours_enabled: bool | None = None
    quiet_start: time | None = None
    quiet_end: time | None = None
    timezone: Annotated[str, StringConstraints(max_length=64)] | None = None

    @field_validator("push_enabled", "companion_message_enabled", "system_enabled", "quiet_hours_enabled")
    @classmethod
    def require_boolean(cls, value: bool | None) -> bool:
        if value is None:
            raise ValueError("字段不能为 null")
        return value

    @field_validator("quiet_start", "quiet_end")
    @classmethod
    def require_local_time(cls, value: time | None) -> time | None:
        if value is not None and value.tzinfo is not None:
            raise ValueError("免打扰时间应使用设置时区内的本地时间")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("时区不能为空")
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("时区无效") from exc
        return value


class PreferenceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    push_enabled: bool = False
    companion_message_enabled: bool = True
    system_enabled: bool = True
    quiet_hours_enabled: bool = False
    quiet_start: time | None = None
    quiet_end: time | None = None
    timezone: str
