"""记忆时间锚点与计划事件检索生命周期（与 valid_from/until 分离）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.modules.memory.domain.retrieval import retrieval_allowed, retrieval_context
from app.modules.temporal.domain.planned_event import PlannedEventLifecycle, lifecycle_at_read
from app.modules.temporal.domain.timezone_util import resolve_timezone
from app.modules.temporal.services.memory_anchors import (
    is_plannable_temporal_anchor,
    memory_temporal_anchors,
    planned_lifecycle_for_retrieval,
    structured_planned_fields,
)


def _aware(y: int, m: int, d: int, h: int, mi: int, *, tz: str = "Asia/Shanghai") -> datetime:
    from zoneinfo import ZoneInfo

    return datetime(y, m, d, h, mi, tzinfo=ZoneInfo(tz)).astimezone(UTC)


def test_narrative_past_gets_event_anchor_without_planned_flag() -> None:
    assert is_plannable_temporal_anchor("我昨天去过公园", "昨天") is False
    msg_time = _aware(2026, 3, 10, 12, 0)
    anchors = memory_temporal_anchors("我昨天去过公园", message_time=msg_time, user_timezone="Asia/Shanghai")
    assert anchors is not None
    assert anchors.is_planned_event is False
    assert anchors.reference_time == msg_time
    assert anchors.event_time is not None
    assert anchors.event_time < msg_time
    assert structured_planned_fields(anchors, now=msg_time) == {}


def test_last_night_skiing_pins_message_reference_time() -> None:
    msg_time = _aware(2026, 3, 10, 9, 0)
    anchors = memory_temporal_anchors("昨晚滑雪了", message_time=msg_time, user_timezone="Asia/Shanghai")
    assert anchors is not None
    assert anchors.is_planned_event is False
    assert anchors.reference_time == msg_time
    assert anchors.event_time is not None
    recall_at = _aware(2026, 3, 12, 15, 0)
    assert anchors.event_time < recall_at


def test_future_plan_produces_event_time_without_validity_window() -> None:
    msg_time = _aware(2026, 3, 10, 12, 0)
    anchors = memory_temporal_anchors(
        "我打算明天去开会",
        message_time=msg_time,
        user_timezone="Asia/Shanghai",
    )
    assert anchors is not None
    assert anchors.is_planned_event is True
    assert anchors.event_time is not None
    assert anchors.event_time > msg_time
    structured = structured_planned_fields(anchors, now=msg_time)
    assert structured.get("planned_event") is True
    assert "valid_from" not in structured
    assert "valid_until" not in structured


def test_planned_memory_retrievable_before_and_after_event_without_validity_fields() -> None:
    travel = "用户打算下周去旅行"
    query = "旅行打算"
    event_time = _aware(2026, 3, 15, 10, 0)
    event_end = event_time + timedelta(days=2)
    structured = {"planned_event": True, "event_time_end": event_end.isoformat()}
    base = dict(
        status="candidate",
        origin="user_explicit",
        is_inference=False,
        content=travel,
        valid_from=None,
        valid_until=None,
        has_message_evidence=True,
        query=query,
        subject=None,
        summary=None,
        category="plan",
        include_archived=False,
    )
    before = _aware(2026, 3, 10, 12, 0)
    assert retrieval_allowed(**base, now=before) is True
    after = _aware(2026, 3, 20, 12, 0)
    assert retrieval_allowed(**base, now=after) is True
    lifecycle_before = planned_lifecycle_for_retrieval(
        event_time=event_time,
        event_time_end=event_end,
        reference_time=before,
        structured_content=structured,
        now=before,
    )
    assert lifecycle_before == PlannedEventLifecycle.PLANNED.value
    lifecycle_after = planned_lifecycle_for_retrieval(
        event_time=event_time,
        event_time_end=event_end,
        reference_time=before,
        structured_content=structured,
        now=after,
    )
    assert lifecycle_after == PlannedEventLifecycle.AWAITING_CONFIRMATION.value


def test_explicit_memory_validity_still_blocks_planned_memory() -> None:
    travel = "用户打算下周去旅行"
    query = "旅行打算"
    now = _aware(2026, 3, 10, 12, 0)
    assert (
        retrieval_allowed(
            status="active",
            origin="user_explicit",
            is_inference=False,
            content=travel,
            valid_from=None,
            valid_until=datetime(2000, 1, 1, tzinfo=UTC),
            has_message_evidence=True,
            query=query,
            subject=None,
            summary=None,
            category="plan",
            now=now,
            include_archived=False,
        )
        is False
    )


def test_retrieval_context_includes_planned_lifecycle_at_read() -> None:
    now = _aware(2026, 3, 12, 12, 0)
    event_time = _aware(2026, 3, 15, 9, 0)
    structured = {"planned_event": True}
    payload = retrieval_context(
        memory_id=uuid.uuid4(),
        memory_type="semantic",
        memory_status="candidate",
        content="下周见面",
        confidence=Decimal("0.800"),
        is_inference=False,
        origin="user_explicit",
        source_count=1,
        valid_from=None,
        valid_until=None,
        event_time=event_time,
        reference_time=now,
        now=now,
        structured_content=structured,
    )
    assert payload.get("planned_lifecycle") == PlannedEventLifecycle.PLANNED.value


def test_lifecycle_at_read_differs_from_classify_for_past_unknown_outcome() -> None:
    event_time = _aware(2026, 3, 8, 10, 0)
    now = _aware(2026, 3, 10, 9, 0)
    assert (
        lifecycle_at_read(
            event_time=event_time,
            event_time_end=None,
            reference_time=None,
            now=now,
            outcome_known=False,
        )
        == PlannedEventLifecycle.AWAITING_CONFIRMATION.value
    )


def test_invalid_legacy_user_timezone_falls_back_to_utc() -> None:
    tz = resolve_timezone("Not/A_Real_Zone")
    assert str(tz) == "UTC"