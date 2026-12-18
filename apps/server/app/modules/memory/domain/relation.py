"""在已有记忆之间建立关联。模型只建议关系，不新增事实。"""

import json
import uuid
from decimal import Decimal, ROUND_HALF_UP

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.memory.domain.enums import MemoryRelationType
from app.modules.model_adapter.domain.messages import ChatMessage

_THOUSANDTH = Decimal("0.001")


def _unit(value: Decimal) -> Decimal:
    quantized = value.quantize(_THOUSANDTH, rounding=ROUND_HALF_UP)
    if quantized < 0 or quantized > 1:
        raise ValueError("关联强度必须在 0 到 1 之间")
    return quantized


class RelationProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_memory_id: uuid.UUID
    target_memory_id: uuid.UUID
    relation_type: MemoryRelationType
    strength: Decimal = Field(ge=0, le=1)
    description: str | None = Field(default=None, max_length=200)

    @field_validator("strength")
    @classmethod
    def quantize_strength(cls, value: Decimal) -> Decimal:
        return _unit(value)

    @field_validator("description")
    @classmethod
    def strip_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class RelationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relations: list[RelationProposal] = Field(default_factory=list, max_length=8)


class RelationItemDraft(BaseModel):
    """模型常漏写 UUID。先收下别名和短编号，再在已知记忆里映射。"""

    model_config = ConfigDict(extra="ignore")

    source_ref: str | None = None
    target_ref: str | None = None
    source_memory_id: str | None = None
    target_memory_id: str | None = None
    source: str | None = None
    target: str | None = None
    relation_type: str | None = None
    strength: object = None
    description: str | None = None


class RelationDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    relations: list[RelationItemDraft] = Field(default_factory=list, max_length=8)


_SYSTEM = (
    "你只输出一个 JSON 对象，包含 relations 数组。"
    "只连接给出的记忆，不要编造新记忆，也不要把推断写成用户明确说过的话。"
    "关系只表示人物、事件或目标之间已经能从这些记忆里看出的联系。"
    "至少一端必须是 from_message 为 true 的记忆。无法确定时返回空数组。"
    "relations 最多包含 8 条关系，优先保留证据最明确、最有意义的关系。"
    "每条关系使用 source_ref 和 target_ref，值必须是记忆上的 ref，例如 m1。"
    "不要用记忆正文代替 ref。如果抄的是 id，放到 source_memory_id 和 target_memory_id。"
    "relation_type 只能是 related_to、supports、contradicts、supersedes、caused_by、part_of。"
    "strength 是 0 到 1 的关联强度。description 只解释这条联系，不能补充新的用户事实。"
    "不要把一条记忆连到它自己。"
)


def resolve_relation_draft(
    draft: RelationDraft,
    memories: list[dict[str, object]],
) -> list[RelationProposal]:
    """把 ref 或 id 映射成已知记忆。对不上的条目丢掉，不让整批输出失败。"""
    by_ref: dict[str, uuid.UUID] = {}
    by_id: dict[str, uuid.UUID] = {}
    for item in memories:
        memory_id = _as_uuid(item.get("id"))
        if memory_id is None:
            continue
        by_id[str(memory_id)] = memory_id
        ref = item.get("ref")
        if isinstance(ref, str) and ref.strip():
            by_ref[ref.strip().lower()] = memory_id
    resolved: list[RelationProposal] = []
    for item in draft.relations:
        source = _endpoint(item.source_ref or item.source or item.source_memory_id, by_ref, by_id)
        target = _endpoint(item.target_ref or item.target or item.target_memory_id, by_ref, by_id)
        if source is None or target is None or source == target:
            continue
        try:
            relation_type = MemoryRelationType(str(item.relation_type))
            strength = _strength(item.strength)
            description = item.description.strip() if isinstance(item.description, str) else None
            resolved.append(
                RelationProposal(
                    source_memory_id=source,
                    target_memory_id=target,
                    relation_type=relation_type,
                    strength=strength,
                    description=description or None,
                )
            )
        except (ValueError, TypeError):
            continue
    return resolved


def relations_from_model_output(
    output: RelationOutput | RelationDraft,
    memories: list[dict[str, object]],
) -> list[RelationProposal]:
    if isinstance(output, RelationOutput):
        return list(output.relations)
    return resolve_relation_draft(output, memories)


def relation_is_acceptable(
    source_memory_id: uuid.UUID,
    target_memory_id: uuid.UUID,
    known: set[uuid.UUID],
    current_ids: set[uuid.UUID],
) -> bool:
    if source_memory_id == target_memory_id:
        return False
    if source_memory_id not in known or target_memory_id not in known:
        return False
    return source_memory_id in current_ids or target_memory_id in current_ids


def _endpoint(value: str | None, by_ref: dict[str, uuid.UUID], by_id: dict[str, uuid.UUID]) -> uuid.UUID | None:
    if value is None:
        return None
    token = value.strip()
    if not token:
        return None
    if token.lower() in by_ref:
        return by_ref[token.lower()]
    parsed = _as_uuid(token)
    if parsed is None:
        return None
    return by_id.get(str(parsed))


def _as_uuid(value: object) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value.strip())
    except ValueError:
        return None


def _strength(value: object) -> Decimal:
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int | float) and not isinstance(value, bool):
        number = Decimal(str(value))
    elif isinstance(value, str) and value.strip():
        number = Decimal(value.strip())
    else:
        number = Decimal("0.500")
    return _unit(number)


def relation_messages(content: str, memories: list[dict[str, object]]) -> list[ChatMessage]:
    body = {"message": content, "memories": memories[:20]}
    return [
        ChatMessage(role="system", content=_SYSTEM),
        ChatMessage(role="user", content=json.dumps(body, ensure_ascii=False)),
    ]
