import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import lru_cache
from urllib.parse import urlsplit

import firebase_admin
import requests
from firebase_admin import credentials, exceptions as firebase_errors, messaging
from google.auth.exceptions import DefaultCredentialsError, TransportError
from pywebpush import WebPushException, webpush
from starlette.concurrency import run_in_threadpool

from app.config.settings import Settings, get_settings
from app.modules.notifications.models import Notification, UserDevice


logger = logging.getLogger(__name__)
PUSH_TTL = 300
TITLE = "遇见"
CHAT_BODY = "你有一条新的聊天消息。"
TEST_BODY = "这是一条测试通知。"


@dataclass(frozen=True)
class PushResult:
    accepted: bool
    code: str | None = None
    provider_message_id: str | None = None
    retry_after: int | None = None
    invalid_subscription: bool = False


def enabled_providers(settings: Settings) -> set[str]:
    providers = set()
    if settings.web_push_public_key and settings.web_push_private_key and settings.web_push_subject:
        providers.add("web_push")
    if settings.fcm_project_id:
        providers.add("fcm")
    return providers


def is_web_push_endpoint(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (
            parsed.scheme == "https" and parsed.port in (None, 443)
            and parsed.username is None and parsed.password is None
            and not parsed.fragment and bool(parsed.path.strip("/"))
            and (
                host in {"fcm.googleapis.com", "updates.push.services.mozilla.com"}
                or host.endswith((".push.apple.com", ".notify.windows.com"))
            )
        )
    except ValueError:
        return False


class PushSession(requests.Session):
    def request(self, method, url, **kwargs):
        kwargs["allow_redirects"] = False
        return super().request(method, url, **kwargs)


def retry_after(value: str | None) -> int:
    if value is None:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            return max(0, int((date - datetime.now(UTC)).total_seconds()))
        except (ValueError, TypeError, OverflowError):
            return 0


def send_web_push(settings: Settings, device: UserDevice, payload: dict[str, str]) -> PushResult:
    if not device.push_endpoint or not is_web_push_endpoint(device.push_endpoint):
        return PushResult(False, "invalid_endpoint", invalid_subscription=True)
    try:
        with PushSession() as http:
            response = webpush(
                subscription_info={
                    "endpoint": device.push_endpoint,
                    "keys": {"p256dh": device.push_p256dh, "auth": device.push_auth},
                },
                data=json.dumps(payload),
                vapid_private_key=settings.web_push_private_key.get_secret_value(),
                vapid_claims={"sub": settings.web_push_subject},
                timeout=8,
                ttl=PUSH_TTL,
                requests_session=http,
            )
            if not 200 <= response.status_code < 300:
                return PushResult(False, f"http_{response.status_code}")
            return PushResult(True)
    except WebPushException as exc:
        response = exc.response
        if response is None:
            return PushResult(False, "invalid_subscription")
        code = response.status_code
        return PushResult(
            False, f"http_{code}",
            retry_after=retry_after(response.headers.get("Retry-After")) if code == 429 or code >= 500 else None,
            invalid_subscription=code in (404, 410),
        )
    except requests.RequestException:
        return PushResult(False, "network_error", retry_after=0)
    except (TypeError, ValueError):
        return PushResult(False, "invalid_push_configuration")


@lru_cache(maxsize=1)
def initialize_firebase(project: str) -> firebase_admin.App:
    name = f"notifications-{project}"
    try:
        return firebase_admin.get_app(name)
    except ValueError:
        service_account = get_settings().fcm_service_account_json.get_secret_value()
        credential = credentials.Certificate(json.loads(service_account)) if service_account else None
        return firebase_admin.initialize_app(credential, {"projectId": project, "httpTimeout": 8}, name=name)


def send_fcm(settings: Settings, device: UserDevice, payload: dict[str, str]) -> PushResult:
    try:
        provider_id = messaging.send(messaging.Message(
            token=device.push_token,
            notification=messaging.Notification(title=TITLE, body=TEST_BODY if payload["kind"] == "test" else CHAT_BODY),
            data=payload,
            android=messaging.AndroidConfig(
                ttl=timedelta(seconds=PUSH_TTL),
                notification=messaging.AndroidNotification(tag=payload["notification_id"]),
            ),
        ), app=initialize_firebase(settings.fcm_project_id))
        return PushResult(True, provider_message_id=provider_id)
    except messaging.UnregisteredError:
        return PushResult(False, "unregistered", invalid_subscription=True)
    except (messaging.QuotaExceededError, firebase_errors.UnavailableError,
            firebase_errors.InternalError, firebase_errors.DeadlineExceededError) as exc:
        return PushResult(False, exc.code, retry_after=retry_after(
            exc.http_response.headers.get("Retry-After") if exc.http_response is not None else None,
        ))
    except firebase_errors.FirebaseError as exc:
        return PushResult(False, exc.code)
    except TransportError:
        return PushResult(False, "network_error", retry_after=0)
    except (DefaultCredentialsError, ValueError, OSError):
        return PushResult(False, "invalid_fcm_configuration")


async def send_push(device: UserDevice, notification: Notification) -> PushResult:
    payload = {
        "notification_id": str(notification.id),
        "kind": "test" if notification.payload.get("test") is True else notification.notification_type,
    }
    if notification.message_id:
        payload["message_id"] = str(notification.message_id)
    settings = get_settings()
    if device.push_provider == "web_push":
        return await run_in_threadpool(send_web_push, settings, device, payload)
    return await run_in_threadpool(send_fcm, settings, device, payload)
