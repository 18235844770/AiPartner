"""把已保存的图片绑定到原来的用户消息上，供决策和表达直接查看。"""

import re
import uuid
from dataclasses import dataclass

from app.modules.conversation.domain.chat_image import IMAGE_ONLY_TEXT, stored_jpeg_usable
from app.modules.dialogue.domain.speech_turn import rejects_current_topic
from app.modules.model_adapter.domain.messages import (
    ChatMessage,
    ImageContentPart,
    TextContentPart,
    image_content_part,
)
from app.shared.exceptions.errors import AppError

_VISUAL_TOPIC_SWITCH = (
    "换个话题",
    "聊点别的",
    "说点别的",
    "我们聊别的",
    "另外聊",
    "不看这张",
    "别看图",
)


class VisualInputError(AppError):
    code = "image_unavailable"


@dataclass(frozen=True)
class TimelineEntry:
    message_id: uuid.UUID
    sequence_number: int
    sender_type: str
    content: str
    has_image: bool
    image_only: bool


@dataclass(frozen=True)
class VisualMessage:
    sender_type: str
    text: str | None
    images: tuple[bytes, ...] = ()


@dataclass(frozen=True)
class VisualPlan:
    messages: tuple[VisualMessage, ...] = ()
    drop_count: int = 0


@dataclass(frozen=True)
class _History:
    images: tuple[tuple[TimelineEntry, bytes], ...] = ()
    blocked: bool = False


def leaves_visual_topic(text: str) -> bool:
    spoken = text.strip()
    if not spoken or spoken == IMAGE_ONLY_TEXT:
        return False
    return rejects_current_topic(spoken) or any(mark in spoken for mark in _VISUAL_TOPIC_SWITCH)


def _visual_window(timeline: list[TimelineEntry], context_turns: int) -> list[TimelineEntry]:
    users = [item for item in timeline if item.sender_type == "user"][-context_turns:]
    for index in range(len(users) - 1, -1, -1):
        if not leaves_visual_topic(users[index].content):
            continue
        # 换话题时随附的新图属于新话题。只有本轮明确要求重看时才取回上一张。
        active = users[index:]
        text = users[-1].content
        if (
            index < len(users) - 1
            and not any(item.has_image for item in active)
            and not any(word in text for word in ("不", "别", "禁止", "无需"))
            and re.search(r"(?:刚才|刚刚|之前|前面|上面|上一)的?(?:那|这|一)?张?(?:照片|图片|图|截图)", text)
            and re.search(r"再看|重看|回看|看看|看一下|回到", text)
        ):
            previous = next((item for item in reversed(users[:index]) if item.has_image), None)
            if previous is not None:
                return [previous, *active]
        return active
    return users


def candidate_image_ids(timeline: list[TimelineEntry], context_turns: int) -> list[uuid.UUID]:
    return [item.message_id for item in _visual_window(timeline, context_turns) if item.has_image]


def plan_visual_context(
    timeline: list[TimelineEntry],
    images: dict[uuid.UUID, bytes],
    *,
    context_turns: int,
    history_limit: int,
    max_bytes: int,
) -> VisualPlan:
    window = _visual_window(timeline, context_turns)
    if not window:
        return VisualPlan()
    current = window[-1]
    current_blob = _required_current_image(current, images)
    history = _history_images(window, current, images, history_limit)
    if history.blocked and current_blob is None:
        raise VisualInputError("之前的图片现在无法查看")
    if current_blob is None and not history.images:
        return VisualPlan()
    selected = _fit_budget(current_blob, list(history.images), max_bytes)
    if current_blob is None and not selected:
        raise VisualInputError("之前的图片现在无法查看")
    chosen: dict[uuid.UUID, bytes] = {item.message_id: blob for item, blob in selected}
    if current_blob is not None:
        chosen[current.message_id] = current_blob
    earliest = min(item.sequence_number for item in timeline if item.message_id in chosen)
    transcript: list[VisualMessage] = []
    for item in timeline:
        if item.sequence_number < earliest:
            continue
        rendered = _transcript_message(item, chosen)
        if rendered is not None:
            transcript.append(rendered)
    drop_count = sum(1 for item in timeline if item.sequence_number >= earliest)
    return VisualPlan(tuple(transcript), drop_count)


def present_recent_messages(recent: list[dict[str, str]], drop_count: int) -> list[dict[str, str]]:
    kept = recent[:-drop_count] if drop_count else list(recent)
    return [item for item in kept if item.get("content") != IMAGE_ONLY_TEXT]


def append_visual_messages(
    messages: list[ChatMessage],
    visual: tuple[VisualMessage, ...],
    *,
    repair: bool,
) -> list[ChatMessage]:
    extra = visual_chat_messages(visual)
    if not extra:
        return messages
    if repair:
        return [*messages[:-1], *extra, messages[-1]]
    return [*messages, *extra]


def visual_chat_messages(visual: tuple[VisualMessage, ...]) -> list[ChatMessage]:
    result: list[ChatMessage] = []
    for item in visual:
        if item.sender_type == "assistant":
            if item.text:
                result.append(ChatMessage(role="assistant", content=item.text))
            continue
        parts: list[TextContentPart | ImageContentPart] = []
        if item.text:
            parts.append(TextContentPart(text=item.text))
        for blob in item.images:
            parts.append(image_content_part(blob))
        if not parts:
            continue
        if len(parts) == 1 and isinstance(parts[0], TextContentPart):
            result.append(ChatMessage(role="user", content=parts[0].text))
        else:
            result.append(ChatMessage(role="user", content=parts))
    return result


def _required_current_image(current: TimelineEntry, images: dict[uuid.UUID, bytes]) -> bytes | None:
    if not current.has_image:
        return None
    blob = _usable_image(current, images)
    if blob is None:
        raise VisualInputError("这张图片现在无法查看")
    return blob


def _history_images(
    window: list[TimelineEntry],
    current: TimelineEntry,
    images: dict[uuid.UUID, bytes],
    history_limit: int,
) -> _History:
    if leaves_visual_topic(current.content) or history_limit <= 0:
        return _History()
    older = [item for item in window if item.message_id != current.message_id and item.has_image]
    chosen: list[tuple[TimelineEntry, bytes]] = []
    for item in reversed(older):
        blob = _usable_image(item, images)
        if blob is None:
            if not chosen:
                return _History(blocked=True)
            break
        chosen.append((item, blob))
        if len(chosen) >= history_limit:
            break
    chosen.reverse()
    return _History(tuple(chosen))


def _usable_image(entry: TimelineEntry, images: dict[uuid.UUID, bytes]) -> bytes | None:
    blob = images.get(entry.message_id)
    if blob is None or not stored_jpeg_usable(blob):
        return None
    return blob


def _fit_budget(
    current: bytes | None,
    history: list[tuple[TimelineEntry, bytes]],
    max_bytes: int,
) -> list[tuple[TimelineEntry, bytes]]:
    if current is not None and len(current) > max_bytes:
        raise VisualInputError("这张图片超出了可以发送的大小")
    selected = list(history)
    current_len = len(current) if current is not None else 0
    while selected and current_len + sum(len(blob) for _, blob in selected) > max_bytes:
        selected.pop(0)
    return selected


def _transcript_message(
    entry: TimelineEntry,
    chosen: dict[uuid.UUID, bytes],
) -> VisualMessage | None:
    blob = chosen.get(entry.message_id)
    images = () if blob is None else (blob,)
    if entry.sender_type == "companion":
        text = entry.content.strip() or None
        if text is None:
            return None
        return VisualMessage(sender_type="assistant", text=text)
    text = _user_speech(entry)
    if text is None and not images:
        return None
    return VisualMessage(sender_type="user", text=text, images=images)


def _user_speech(entry: TimelineEntry) -> str | None:
    if entry.image_only:
        return None
    spoken = entry.content.strip()
    if not spoken or spoken == IMAGE_ONLY_TEXT:
        return None
    return spoken
