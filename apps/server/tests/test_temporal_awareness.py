"""Temporal Awareness Engine — P0 回归测试（TDD RED 阶段）。

覆盖：时钟/昼夜、交流连续性、四类时间戳、相对时间解析、计划事件生命周期、
问候一致性、动态作息 EMA 与例外边界。实现位于 app.modules.temporal.*。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.modules.conversation.domain.enums import SenderType
from app.modules.temporal.domain.clock import (
    ContinuityState,
    DayPart,
    classify_continuity,
    daypart_at,
    elapsed_seconds,
)
from app.modules.temporal.domain.greeting import (
    GreetingKind,
    classify_greeting,
    greeting_allowed,
)
from app.modules.temporal.domain.planned_event import (
    PlannedEventLifecycle,
    classify_planned_event,
)
from app.modules.temporal.domain.resolver import (
    ResolvedTemporalExpression,
    TemporalPrecision,
    resolve_relative_expression,
)
from app.modules.temporal.domain.routine import (
    RoutineOverrideRequest,
    RoutineSegment,
    RoutineTendencies,
    apply_routine_override,
    blend_effective_tendency,
    initialize_baseline_profile,
    map_timezone_shift,
)
from app.modules.temporal.services.context_builder import build_temporal_context
from app.modules.temporal.services.timeline import (
    InteractionTimestamps,
    TimelineMessage,
    compute_interaction_timestamps,
)
from app.modules.temporal.services.duration import describe_gap_phrase
from app.modules.temporal.domain.consistency import temporal_expression_conflicts


def _aware(year: int, month: int, day: int, hour: int, minute: int = 0, *, tz: str = "UTC") -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(tz))


# --- Clock & daypart ---


@pytest.mark.parametrize(
    ("moment", "tz", "expected"),
    [
        (_aware(2026, 3, 10, 9, 0, tz="Asia/Shanghai"), "Asia/Shanghai", DayPart.MORNING),
        (_aware(2026, 3, 10, 22, 0, tz="Asia/Shanghai"), "Asia/Shanghai", DayPart.NIGHT),
        (_aware(2026, 3, 11, 1, 0, tz="Asia/Shanghai"), "Asia/Shanghai", DayPart.LATE_NIGHT),
        (_aware(2026, 3, 10, 6, 30, tz="Asia/Shanghai"), "Asia/Shanghai", DayPart.DAWN),
        (_aware(2026, 3, 10, 14, 0, tz="Asia/Shanghai"), "Asia/Shanghai", DayPart.AFTERNOON),
        (_aware(2026, 3, 10, 23, 30, tz="Asia/Shanghai"), "Asia/Shanghai", DayPart.NIGHT),
    ],
)
def test_daypart_uses_user_timezone_not_server(moment: datetime, tz: str, expected: DayPart) -> None:
    assert daypart_at(moment, ZoneInfo(tz)) == expected


def test_daypart_accepts_utc_instant_viewed_in_another_zone() -> None:
    utc_morning = datetime(2026, 3, 10, 1, 0, tzinfo=UTC)
    assert daypart_at(utc_morning, ZoneInfo("Asia/Shanghai")) == DayPart.MORNING
    assert daypart_at(utc_morning, ZoneInfo("America/New_York")) == DayPart.NIGHT


# --- Continuity ---


def test_continuity_active_short_long_and_new_day_can_combine() -> None:
    now = _aware(2026, 3, 11, 9, 0, tz="Asia/Shanghai")
    last = _aware(2026, 3, 10, 23, 0, tz="Asia/Shanghai")
    state = classify_continuity(now, last, timezone=ZoneInfo("Asia/Shanghai"))
    assert state.new_day is True
    assert state.long_gap is True
    assert state.short_gap is False
    assert state.active is False
    assert elapsed_seconds(now, last) == pytest.approx(10 * 3600, rel=0.01)


def test_continuity_active_within_fifteen_minutes() -> None:
    now = _aware(2026, 3, 10, 10, 0, tz="Asia/Shanghai")
    last = now - timedelta(minutes=10)
    state = classify_continuity(now, last, timezone=ZoneInfo("Asia/Shanghai"))
    assert state.active is True
    assert state.short_gap is False
    assert state.long_gap is False


def test_continuity_short_gap_between_fifteen_minutes_and_two_hours() -> None:
    now = _aware(2026, 3, 10, 12, 0, tz="Asia/Shanghai")
    last = now - timedelta(minutes=45)
    state = classify_continuity(now, last, timezone=ZoneInfo("Asia/Shanghai"))
    assert state.active is False
    assert state.short_gap is True


def test_continuity_long_gap_two_to_twelve_hours_without_midnight() -> None:
    now = _aware(2026, 3, 10, 20, 0, tz="Asia/Shanghai")
    last = now - timedelta(hours=5)
    state = classify_continuity(now, last, timezone=ZoneInfo("Asia/Shanghai"))
    assert state.long_gap is True
    assert state.new_day is False


def test_cross_midnight_conversation_marks_new_day_only_when_calendar_changes() -> None:
    tz = ZoneInfo("Asia/Shanghai")
    end = _aware(2026, 3, 10, 23, 50, tz="Asia/Shanghai")
    resume_same = end + timedelta(minutes=5)
    assert classify_continuity(resume_same, end, timezone=tz).new_day is False
    resume_crossed = end + timedelta(minutes=20)
    assert classify_continuity(resume_crossed, end, timezone=tz).new_day is True
    resume_next = _aware(2026, 3, 11, 8, 0, tz="Asia/Shanghai")
    assert classify_continuity(resume_next, end, timezone=tz).new_day is True


# --- Interaction timestamps (four clocks) ---


def _msg(
    sender: str,
    at: datetime,
    *,
    is_proactive: bool = False,
) -> TimelineMessage:
    return TimelineMessage(
        sender_type=sender,
        created_at=at,
        is_proactive=is_proactive,
    )


def test_timeline_distinguishes_four_last_event_clocks() -> None:
    t0 = _aware(2026, 3, 10, 8, 0, tz="Asia/Shanghai")
    messages = [
        _msg(SenderType.USER.value, t0),
        _msg(SenderType.COMPANION.value, t0 + timedelta(minutes=5)),
        _msg(SenderType.COMPANION.value, t0 + timedelta(hours=2), is_proactive=True),
        _msg(SenderType.COMPANION.value, t0 + timedelta(hours=3)),
    ]
    stamps = compute_interaction_timestamps(messages)
    assert stamps.last_user_message_at == t0
    assert stamps.last_assistant_message_at == t0 + timedelta(hours=3)
    assert stamps.last_proactive_message_at == t0 + timedelta(hours=2)
    assert stamps.last_interaction_at == t0 + timedelta(minutes=5)


def test_proactive_after_user_without_reply_does_not_advance_last_interaction() -> None:
    t0 = _aware(2026, 3, 10, 8, 0, tz="Asia/Shanghai")
    stamps = compute_interaction_timestamps(
        [
            _msg(SenderType.USER.value, t0),
            _msg(SenderType.COMPANION.value, t0 + timedelta(minutes=1), is_proactive=True),
        ]
    )
    assert stamps.last_interaction_at == t0


def test_unanswered_proactive_does_not_advance_last_interaction() -> None:
    t0 = _aware(2026, 3, 10, 8, 0, tz="Asia/Shanghai")
    messages = [
        _msg(SenderType.USER.value, t0),
        _msg(SenderType.COMPANION.value, t0 + timedelta(minutes=1)),
        _msg(SenderType.COMPANION.value, t0 + timedelta(hours=1), is_proactive=True),
    ]
    stamps = compute_interaction_timestamps(messages)
    assert stamps.last_interaction_at == t0 + timedelta(minutes=1)
    assert stamps.last_proactive_message_at == t0 + timedelta(hours=1)


def test_gap_phrase_never_uses_just_now_after_three_days() -> None:
    phrase = describe_gap_phrase(3 * 86400)
    assert phrase is not None
    for forbidden in ("刚刚", "刚才", "方才", "just now"):
        assert forbidden not in phrase.lower()


def test_gap_phrase_for_twenty_four_hours_is_not_vague_instant() -> None:
    phrase = describe_gap_phrase(24 * 3600)
    assert phrase is not None
    assert "刚刚" not in phrase


# --- Temporal resolver (reference_time bound) ---


def test_tomorrow_in_history_uses_reference_day_not_now() -> None:
    ref = _aware(2026, 3, 10, 15, 0, tz="Asia/Shanghai")
    resolved = resolve_relative_expression("明天见", reference_time=ref, timezone=ZoneInfo("Asia/Shanghai"))
    assert isinstance(resolved, ResolvedTemporalExpression)
    assert resolved.original_text == "明天见"
    assert resolved.reference_time == ref
    assert resolved.resolved_start.date() == datetime(2026, 3, 11, tzinfo=ZoneInfo("Asia/Shanghai")).date()
    assert resolved.timezone == "Asia/Shanghai"
    assert resolved.confidence >= Decimal("0.5")


def test_yesterday_evening_resolves_to_previous_calendar_evening_window() -> None:
    ref = _aware(2026, 3, 10, 9, 0, tz="Asia/Shanghai")
    resolved = resolve_relative_expression("昨天晚上", reference_time=ref, timezone=ZoneInfo("Asia/Shanghai"))
    assert resolved.resolved_start.date() == datetime(2026, 3, 9, tzinfo=ZoneInfo("Asia/Shanghai")).date()
    assert resolved.precision in {TemporalPrecision.DAY_PART, TemporalPrecision.DAY}


def test_vague_soon_keeps_fuzziness_without_inventing_exact_date() -> None:
    ref = _aware(2026, 3, 10, 12, 0, tz="Asia/Shanghai")
    resolved = resolve_relative_expression("过几天", reference_time=ref, timezone=ZoneInfo("Asia/Shanghai"))
    assert resolved.precision == TemporalPrecision.FUZZY
    assert resolved.resolved_start is None or resolved.resolved_end is None or resolved.resolved_start != resolved.resolved_end


# --- Planned event lifecycle ---


def test_past_planned_event_without_outcome_is_not_completed() -> None:
    event_time = _aware(2026, 3, 8, 10, 0, tz="Asia/Shanghai")
    now = _aware(2026, 3, 10, 9, 0, tz="Asia/Shanghai")
    status = classify_planned_event(event_time=event_time, now=now, outcome_known=False)
    assert status == PlannedEventLifecycle.EXPIRED
    assert status != PlannedEventLifecycle.COMPLETED


def test_future_planned_event_stays_planned() -> None:
    event_time = _aware(2026, 3, 15, 10, 0, tz="Asia/Shanghai")
    now = _aware(2026, 3, 10, 9, 0, tz="Asia/Shanghai")
    assert classify_planned_event(event_time=event_time, now=now, outcome_known=False) == PlannedEventLifecycle.PLANNED


# --- Greeting consistency (program rules) ---


@pytest.mark.parametrize(
    ("daypart", "text", "allowed"),
    [
        (DayPart.MORNING, "早安", True),
        (DayPart.MORNING, "晚安", False),
        (DayPart.EVENING, "晚安", True),
        (DayPart.EVENING, "早安", False),
        (DayPart.LATE_NIGHT, "夜深了", True),
        (DayPart.AFTERNOON, "中午好", True),
    ],
)
def test_greeting_allowed_matches_daypart(daypart: DayPart, text: str, allowed: bool) -> None:
    kind = classify_greeting(text)
    assert greeting_allowed(daypart, kind) is allowed


# --- Temporal context builder (integration of facts) ---


def test_build_temporal_context_supplies_unified_facts() -> None:
    tz = ZoneInfo("Asia/Shanghai")
    now = _aware(2026, 3, 11, 9, 0, tz="Asia/Shanghai")
    last_user = _aware(2026, 3, 10, 22, 0, tz="Asia/Shanghai")
    messages = [
        _msg(SenderType.USER.value, last_user),
        _msg(SenderType.COMPANION.value, last_user + timedelta(minutes=3)),
    ]
    stamps = compute_interaction_timestamps(messages)
    baseline = initialize_baseline_profile(mbti_type="INFP", routine_timezone="Asia/Shanghai")
    ctx = build_temporal_context(
        now=now,
        user_timezone=tz,
        routine_timezone=tz,
        interaction=stamps,
        routine_baseline=baseline,
        routine_adapted=None,
        routine_confidence=Decimal("0.0"),
    )
    assert ctx.now == now
    assert ctx.timezone == "Asia/Shanghai"
    assert ctx.daypart == DayPart.MORNING
    assert ctx.last_user_message_at == stamps.last_user_message_at
    assert ctx.last_interaction_at == stamps.last_interaction_at
    assert isinstance(ctx.continuity, ContinuityState)
    assert ctx.crossed_midnight is True
    assert ctx.current_routine_segment == RoutineSegment.MORNING
    assert 0.0 <= ctx.activity_tendency <= 1.0


def test_user_timezone_change_maps_routine_segments_without_resetting_baseline() -> None:
    baseline = initialize_baseline_profile(mbti_type="ENFP", routine_timezone="Asia/Shanghai")
    adapted = map_timezone_shift(baseline, from_tz="Asia/Shanghai", to_tz="America/Los_Angeles")
    assert adapted.timezone == "America/Los_Angeles"
    assert adapted.segments[RoutineSegment.MORNING].activity_tendency == pytest.approx(
        baseline.segments[RoutineSegment.MORNING].activity_tendency
    )


# --- Dynamic routine: EMA, override, boundaries ---


def test_new_companion_uses_persona_initial_routine_not_user_schedule() -> None:
    infp = initialize_baseline_profile(
        mbti_type="INFP",
        routine_timezone="Asia/Shanghai",
        core_traits={"summary": "夜猫子，深夜更想慢慢聊"},
    )
    enfp = initialize_baseline_profile(
        mbti_type="ENFP",
        routine_timezone="Asia/Shanghai",
        core_traits={"summary": "早起愿意分享，清晨更有精神"},
    )
    assert infp.segments != enfp.segments or any(
        infp.segments[s].activity_tendency != enfp.segments[s].activity_tendency for s in RoutineSegment
    )


def test_ema_blending_favors_baseline_when_sample_count_is_low() -> None:
    baseline = RoutineTendencies(activity_tendency=0.4, social_tendency=0.4)
    observed = RoutineTendencies(activity_tendency=0.9, social_tendency=0.9)
    effective = blend_effective_tendency(
        baseline=baseline,
        observed=observed,
        sample_count=2,
        confidence_k=10,
        alpha=Decimal("0.15"),
    )
    assert effective.activity_tendency < observed.activity_tendency
    assert effective.activity_tendency > baseline.activity_tendency


def test_routine_override_allowed_for_strong_expression_but_not_user_silence() -> None:
    request = RoutineOverrideRequest(
        segment=RoutineSegment.LATE_NIGHT,
        activity_tendency=0.2,
        override_strength=0.85,
        user_quiet_until=_aware(2026, 3, 11, 12, 0, tz="Asia/Shanghai"),
        proactive_allowed=True,
        now=_aware(2026, 3, 11, 1, 0, tz="Asia/Shanghai"),
    )
    assert apply_routine_override(request).allowed is False
    request_open = request.model_copy(update={"user_quiet_until": None})
    assert apply_routine_override(request_open).allowed is True


def test_unanswered_user_messages_do_not_imply_lower_proactive_willingness() -> None:
    """未回复不得单独作为降低交流意愿的信号（观察权重为 0）。"""
    from app.modules.temporal.domain.routine import observation_weight_for

    assert observation_weight_for(event_type="companion_unanswered", source="inference") == Decimal("0")


def test_one_week_without_interaction_does_not_zero_routine_confidence() -> None:
    from app.modules.temporal.domain.routine import decay_confidence_after_idle

    conf = decay_confidence_after_idle(current=Decimal("0.6"), idle_days=7)
    assert conf > Decimal("0")


def test_continuous_morning_interaction_raises_morning_tendency_gradually() -> None:
    from app.modules.temporal.domain.routine import adapt_segment_from_observations

    baseline = initialize_baseline_profile(mbti_type="INTJ", routine_timezone="Asia/Shanghai")
    morning_before = baseline.segments[RoutineSegment.MORNING].activity_tendency
    updated = adapt_segment_from_observations(
        profile=baseline,
        baseline=baseline,
        segment=RoutineSegment.MORNING,
        observed_value=0.85,
        sample_count=7,
        signal_weight=Decimal("0.3"),
        alpha=Decimal("0.15"),
        confidence_k=10,
    )
    assert (
        updated.segments[RoutineSegment.MORNING].activity_tendency
        > morning_before
    )


def test_sudden_user_night_activity_does_not_flip_primary_active_segment_immediately() -> None:
    from app.modules.temporal.domain.routine import adapt_segment_from_observations

    baseline = initialize_baseline_profile(mbti_type="INFJ", routine_timezone="Asia/Shanghai")
    primary_before = max(baseline.segments, key=lambda s: baseline.segments[s].activity_tendency)
    updated = adapt_segment_from_observations(
        profile=baseline,
        baseline=baseline,
        segment=RoutineSegment.LATE_NIGHT,
        observed_value=0.9,
        sample_count=2,
        signal_weight=Decimal("0.5"),
        alpha=Decimal("0.15"),
        confidence_k=10,
    )
    primary_after = max(updated.segments, key=lambda s: updated.segments[s].activity_tendency)
    assert primary_after == primary_before


def test_consistency_ignores_self_recent_and_historical_goodnight() -> None:
    ctx = build_temporal_context(
        now=_aware(2026, 3, 10, 10, 0, tz="Asia/Shanghai"),
        user_timezone=ZoneInfo("Asia/Shanghai"),
        routine_timezone=ZoneInfo("Asia/Shanghai"),
        interaction=InteractionTimestamps(
            last_interaction_at=_aware(2026, 3, 7, 10, 0, tz="Asia/Shanghai"),
        ),
        routine_baseline=initialize_baseline_profile(mbti_type="INFP", routine_timezone="Asia/Shanghai"),
        routine_adapted=None,
        routine_confidence=Decimal("0.2"),
    )
    assert temporal_expression_conflicts("我刚刚喝了水", ctx) == []
    assert temporal_expression_conflicts("你昨天说的晚安我还记得", ctx) == []
    assert classify_greeting("你昨天说的晚安我还记得") == GreetingKind.OTHER


def test_resolver_handles_week_and_mixed_phrase() -> None:
    ref = _aware(2026, 3, 10, 15, 0, tz="Asia/Shanghai")
    next_week = resolve_relative_expression("下周末去滑雪", reference_time=ref, timezone=ZoneInfo("Asia/Shanghai"))
    assert next_week.precision.name == "RANGE"
    assert next_week.resolved_start is not None
    last_week = resolve_relative_expression("上周末的事", reference_time=ref, timezone=ZoneInfo("Asia/Shanghai"))
    assert last_week.resolved_start is not None