"""批量记忆维护：触发规则、批次范围与合并模型结构化输出。"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.conversation.domain.chat_image import IMAGE_ONLY_TEXT
from app.modules.memory.domain.enums import MemoryType
from app.modules.memory.domain.evaluation import MemoryScore, _unit
from app.modules.memory.domain.extraction import (
    ExtractionCategory,
    ExtractedMemory,
    MemoryWriteAction,
)
from app.modules.memory.domain.summary import SummaryThread
from app.modules.model_adapter.domain.messages import ChatMessage

BATCH_USER_THRESHOLD = 3
BATCH_VISIBLE_THRESHOLD = 8
IDLE_SECONDS = 90
MAX_WAIT_SECONDS = 180
MAX_BATCH_USER_MESSAGES = 12
MAX_BATCH_VISIBLE_MESSAGES = 12
BATCH_LOCK_MINUTES = 30

_EXPLICIT_MARKERS = (
    "记住",
    "以后记得",
    "别忘了",
    "帮我记",
    "刚才说错了",
    "说错了",
    "改成",
    "更正",
    "其实是",
)

_GREETING_ONLY = re.compile(
    r"^[\s\u3000，,。.!！?？~～…·、：:；;\"'“”‘’（）()\[\]【】<>《》\u2600-\u27BF\uD83C-\uDBFF\uDC00-\uDFFF]+$",
)


class MaintenanceTrigger(StrEnum):
    USER_THRESHOLD = "user_threshold"
    VISIBLE_THRESHOLD = "visible_threshold"
    IDLE = "idle"
    MAX_WAIT = "max_wait"
    EXPLICIT = "explicit"
    MANUAL = "manual"


class MaintenanceProgressSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    last_processed_user_sequence: int = 0
    last_summarized_visible_sequence: int = 0
    pending_user_count: int = 0
    unsummarized_visible_count: int = 0
    pending_started_at: datetime | None = None
    pending_last_activity_at: datetime | None = None
    urgent: bool = False
    active_batch_id: uuid.UUID | None = None
    active_batch_claimed_at: datetime | None = None


class BatchAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    importance: Decimal = Field(ge=0, le=1)
    stability: Decimal = Field(ge=0, le=1)
    repetition: Decimal = Field(ge=0, le=1)
    relatedness: Decimal = Field(ge=0, le=1)
    freshness: Decimal = Field(ge=0, le=1)
    confidence: Decimal = Field(ge=0, le=1)
    relevance: Decimal = Field(ge=0, le=1)
    reason: str = Field(min_length=1, max_length=200)

    @field_validator(
        "importance",
        "stability",
        "repetition",
        "relatedness",
        "freshness",
        "confidence",
        "relevance",
    )
    @classmethod
    def quantize_unit(cls, value: Decimal) -> Decimal:
        return _unit(value)

    @field_validator("reason")
    @classmethod
    def strip_reason(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("不能为空")
        return stripped


class BatchExtractedMemory(ExtractedMemory):
    source_message_ids: list[uuid.UUID] = Field(min_length=1, max_length=8)
    assessment: BatchAssessment | None = None

    @field_validator("source_message_ids")
    @classmethod
    def unique_sources(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("来源消息不能重复")
        return value


class MaintenanceOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memories: list[BatchExtractedMemory] = Field(default_factory=list, max_length=16)
    summary: str | None = Field(default=None, max_length=500)
    open_threads: list[SummaryThread] = Field(default_factory=list, max_length=8)

    @field_validator("summary")
    @classmethod
    def strip_summary(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class MaintenanceBatchRange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    batch_id: uuid.UUID
    trigger: MaintenanceTrigger
    user_from_sequence: int
    user_to_sequence: int
    visible_from_sequence: int
    visible_to_sequence: int
    user_message_ids: tuple[uuid.UUID, ...]


def explicit_memory_request(content: str) -> bool:
    text = content.strip()
    if not text or text == IMAGE_ONLY_TEXT:
        return False
    return any(marker in text for marker in _EXPLICIT_MARKERS)


def is_trivial_user_message(content: str, *, has_image: bool) -> bool:
    text = content.strip()
    if has_image and (not text or text == IMAGE_ONLY_TEXT):
        return True
    if not text:
        return True
    if text == IMAGE_ONLY_TEXT:
        return True
    if len(text) <= 4 and _GREETING_ONLY.match(text):
        return True
    return False


def evaluate_batch_readiness(snapshot: MaintenanceProgressSnapshot, now: datetime) -> tuple[bool, MaintenanceTrigger | None]:
    if snapshot.pending_user_count <= 0 and snapshot.unsummarized_visible_count <= 0:
        return False, None
    if snapshot.active_batch_id is not None and snapshot.active_batch_claimed_at is not None:
        lock_until = snapshot.active_batch_claimed_at + timedelta(minutes=BATCH_LOCK_MINUTES)
        if now < lock_until:
            return False, None
    if snapshot.urgent and snapshot.pending_user_count > 0:
        return True, MaintenanceTrigger.EXPLICIT
    if snapshot.pending_user_count >= BATCH_USER_THRESHOLD:
        return True, MaintenanceTrigger.USER_THRESHOLD
    if snapshot.unsummarized_visible_count >= BATCH_VISIBLE_THRESHOLD:
        return True, MaintenanceTrigger.VISIBLE_THRESHOLD
    if snapshot.pending_started_at is not None:
        age = now - snapshot.pending_started_at
        if age >= timedelta(seconds=MAX_WAIT_SECONDS) and snapshot.pending_user_count > 0:
            return True, MaintenanceTrigger.MAX_WAIT
    if snapshot.pending_last_activity_at is not None:
        idle = now - snapshot.pending_last_activity_at
        if idle >= timedelta(seconds=IDLE_SECONDS):
            return True, MaintenanceTrigger.IDLE
    return False, None


_SYSTEM = (
    "你只输出一个 JSON 对象，包含 memories、summary、open_threads。"
    "memories 是对象数组，每项包含 action、target_memory_id、memory_type、category、subject、explicit、"
    "content、summary、reason、source_message_ids、assessment。"
    "memory_type 只能是 semantic 或 episodic。"
    "category 只能是 fact、preference、habit、plan、event、relationship、opinion、emotion、open_loop、theme。"
    "source_message_ids 只能使用输入 messages 里 role=user 的 id。"
    "assessment 包含 importance、stability、repetition、relatedness、freshness、confidence、relevance、reason。"
    "评分为 0 到 1 的数字，reason 为简短文字；没有适用评分时 assessment 可为 null。"
    "沿用提取规则：action 只能是 create、supplement、correct、ignore；explicit 仅用户直接说出的事实为 true。"
    "supplement 和 correct 必须指定 target_memory_id，且只能使用给出的已有记忆 id。"
    "不要把陪伴者发言或图片观察写成用户明示事实。图片消息若只有占位说明，没有用户文字事实时不要编造。"
    "summary 概括这段尚未结束的上下文，可为空字符串；open_threads 是对象数组，"
    "每项包含 title（事项名称）、status（open 或 closed）、semantic_key（可为 null）。"
    "同一事项复用已有 key，明确取消时用 closed；没有事项返回空数组。"
    "没有可保留记忆时 memories 为空。评分不能改变记忆状态，仅作后续判断依据。"
)


def maintenance_messages(
    *,
    messages: list[dict[str, object]],
    existing_memories: list[dict[str, object]],
    working: dict[str, object],
) -> list[ChatMessage]:
    body = {
        "messages": messages,
        "existing_memories": existing_memories,
        "working_memory": working,
    }
    return [
        ChatMessage(role="system", content=_SYSTEM),
        ChatMessage(role="user", content=json.dumps(body, ensure_ascii=False)),
    ]


def maintenance_log_context(
    *,
    batch_id: uuid.UUID,
    trigger: MaintenanceTrigger,
    message_count: int,
    result_counts: dict[str, int],
) -> dict[str, str]:
    return {
        "memory_maintenance_batch_id": str(batch_id),
        "memory_maintenance_trigger": trigger.value,
        "memory_maintenance_message_count": str(message_count),
        "memory_maintenance_created": str(result_counts.get("created", 0)),
        "memory_maintenance_supplemented": str(result_counts.get("supplemented", 0)),
        "memory_maintenance_corrected": str(result_counts.get("corrected", 0)),
    }


def merge_assessment(score: BatchAssessment, memory_id: uuid.UUID) -> MemoryScore:
    return MemoryScore(
        memory_id=memory_id,
        importance=score.importance,
        stability=score.stability,
        repetition=score.repetition,
        relatedness=score.relatedness,
        freshness=score.freshness,
        confidence=score.confidence,
        relevance=score.relevance,
        reason=score.reason,
    )
