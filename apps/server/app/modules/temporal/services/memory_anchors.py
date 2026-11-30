"""从用户消息内容推导记忆时间锚点（与记忆有效期分离）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from app.modules.temporal.domain.planned_event import lifecycle_at_read
from app.modules.temporal.domain.resolver import TemporalPrecision, extract_relative_phrase, resolve_relative_expression
from app.modules.temporal.domain.timezone_util import resolve_timezone

_PAST_PHRASE = frozenset({"昨天", "前天", "上周", "上周末", "昨晚", "昨夜", "昨天晚上", "上个月"})
_FUTURE_PHRASE = frozenset(
    {"明天", "后天", "下周", "下周末", "过几天", "下个月", "明年", "一会儿"},
)
_PLAN_INTENT = re.compile(r"(要去|打算|计划|准备|约好|期待|安排|赴约|开会|见面|去.+|旅行|出差)")


@dataclass(frozen=True)
class MemoryTemporalAnchors:
    reference_time: datetime
    event_time: datetime | None = None
    event_time_end: datetime | None = None
    is_planned_event: bool = False


def is_plannable_temporal_anchor(content: str, phrase: str) -> bool:
    """叙事性过去时间不作为计划锚点。"""
    if phrase in _PAST_PHRASE:
        return False
    if any(token in phrase for token in _FUTURE_PHRASE):
        return True
    if phrase in {"下周末", "周末", "这个月", "本月"} and _PLAN_INTENT.search(content):
        return True
    if _PLAN_INTENT.search(content) and not any(token in content for token in ("昨天", "前天", "上周", "已经去过")):
        return bool(any(token in content for token in _FUTURE_PHRASE) or "周末" in phrase)
    return False


def memory_temporal_anchors(
    content: str,
    *,
    message_time: datetime,
    user_timezone: str,
) -> MemoryTemporalAnchors | None:
    phrase = extract_relative_phrase(content)
    if phrase is None:
        return None
    tz = resolve_timezone(user_timezone)
    resolved = resolve_relative_expression(phrase, reference_time=message_time, timezone=tz)
    planned = is_plannable_temporal_anchor(content, phrase)
    if not planned:
        if resolved.resolved_start is None:
            return MemoryTemporalAnchors(reference_time=message_time, is_planned_event=False)
        return MemoryTemporalAnchors(
            reference_time=message_time,
            event_time=resolved.resolved_start,
            event_time_end=resolved.resolved_end,
            is_planned_event=False,
        )
    if resolved.resolved_start is None:
        return MemoryTemporalAnchors(reference_time=message_time, is_planned_event=True)
    is_plan = resolved.precision in {
        TemporalPrecision.DAY,
        TemporalPrecision.DAY_PART,
        TemporalPrecision.RANGE,
        TemporalPrecision.FUZZY,
    }
    return MemoryTemporalAnchors(
        reference_time=message_time,
        event_time=resolved.resolved_start,
        event_time_end=resolved.resolved_end,
        is_planned_event=is_plan,
    )


def structured_planned_fields(anchors: MemoryTemporalAnchors, *, now: datetime) -> dict[str, object]:
    fields: dict[str, object] = {}
    if not anchors.is_planned_event:
        return fields
    fields["planned_event"] = True
    if anchors.event_time_end is not None:
        fields["event_time_end"] = anchors.event_time_end.isoformat()
    if anchors.event_time is not None:
        fields["planned_status_at_write"] = lifecycle_at_read(
            event_time=anchors.event_time,
            event_time_end=anchors.event_time_end,
            reference_time=anchors.reference_time,
            now=now,
            outcome_known=False,
        )
    return fields


def planned_lifecycle_for_retrieval(
    *,
    event_time: datetime | None,
    event_time_end: datetime | None,
    reference_time: datetime | None,
    structured_content: dict[str, object] | None,
    now: datetime,
) -> str | None:
    if not isinstance(structured_content, dict) or not structured_content.get("planned_event"):
        return None
    if event_time is None:
        return None
    if event_time_end is None and isinstance(structured_content.get("event_time_end"), str):
        from datetime import datetime as dt

        try:
            event_time_end = dt.fromisoformat(str(structured_content["event_time_end"]))
        except ValueError:
            event_time_end = None
    outcome_known = bool(structured_content.get("outcome_known"))
    return lifecycle_at_read(
        event_time=event_time,
        event_time_end=event_time_end,
        reference_time=reference_time,
        now=now,
        outcome_known=outcome_known,
    )