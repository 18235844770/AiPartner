"""从会话消息推导四类时间戳（时间升序扫描）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.modules.conversation.domain.enums import SenderType

PROACTIVE_METADATA_KEY = "is_proactive"


def message_is_proactive(metadata: dict[str, object] | None) -> bool:
    if not metadata:
        return False
    return bool(metadata.get(PROACTIVE_METADATA_KEY))


@dataclass(frozen=True)
class TimelineMessage:
    sender_type: str
    created_at: datetime
    is_proactive: bool = False


@dataclass(frozen=True)
class InteractionTimestamps:
    last_user_message_at: datetime | None = None
    last_assistant_message_at: datetime | None = None
    last_interaction_at: datetime | None = None
    last_proactive_message_at: datetime | None = None


def compute_interaction_timestamps(messages: list[TimelineMessage]) -> InteractionTimestamps:
    ordered = sorted(messages, key=lambda item: item.created_at)
    last_user: datetime | None = None
    last_assistant: datetime | None = None
    last_proactive: datetime | None = None
    last_interaction: datetime | None = None

    for item in ordered:
        if item.sender_type == SenderType.USER.value:
            last_user = item.created_at
            last_interaction = item.created_at
        elif item.sender_type == SenderType.COMPANION.value:
            last_assistant = item.created_at
            if item.is_proactive:
                last_proactive = item.created_at
                continue
            if last_user is not None and last_interaction == last_user:
                last_interaction = item.created_at

    return InteractionTimestamps(
        last_user_message_at=last_user,
        last_assistant_message_at=last_assistant,
        last_interaction_at=last_interaction,
        last_proactive_message_at=last_proactive,
    )