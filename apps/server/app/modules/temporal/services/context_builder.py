"""统一时间上下文构造。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from app.modules.temporal.domain.clock import ContinuityState, DayPart, classify_continuity, daypart_at, elapsed_seconds
from app.modules.temporal.domain.timezone_util import resolve_timezone
from app.modules.temporal.domain.routine import RoutineProfile, RoutineSegment, segment_for_daypart
from app.modules.temporal.services.duration import describe_gap_phrase
from app.modules.temporal.services.timeline import InteractionTimestamps


class TemporalContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    now: datetime
    timezone: str
    routine_timezone: str
    weekday: int
    daypart: DayPart
    last_user_message_at: datetime | None
    last_assistant_message_at: datetime | None
    last_interaction_at: datetime | None
    last_proactive_message_at: datetime | None
    elapsed_since_last_interaction: float | None
    gap_phrase: str | None
    continuity: ContinuityState
    crossed_midnight: bool
    current_routine_segment: RoutineSegment
    activity_tendency: float
    routine_confidence: Decimal


def build_temporal_context(
    *,
    now: datetime,
    user_timezone: ZoneInfo,
    routine_timezone: ZoneInfo,
    interaction: InteractionTimestamps,
    routine_baseline: RoutineProfile,
    routine_adapted: RoutineProfile | None,
    routine_confidence: Decimal,
) -> TemporalContext:
    from app.modules.temporal.domain.clock import ensure_utc

    now = ensure_utc(now)
    user_local = now.astimezone(user_timezone)
    daypart = daypart_at(now, user_timezone)
    routine_daypart = daypart_at(now, routine_timezone)
    segment = segment_for_daypart(routine_daypart)
    continuity = classify_continuity(now, interaction.last_interaction_at, timezone=user_timezone)
    elapsed: float | None = None
    gap_phrase: str | None = None
    if interaction.last_interaction_at is not None:
        elapsed = elapsed_seconds(now, interaction.last_interaction_at)
        gap_phrase = describe_gap_phrase(elapsed)

    profile = routine_adapted or routine_baseline
    tendency = profile.segments[segment].activity_tendency
    if routine_adapted is not None:
        weight = float(routine_confidence)
        baseline_value = routine_baseline.segments[segment].activity_tendency
        tendency = weight * tendency + (1 - weight) * baseline_value

    return TemporalContext(
        now=now,
        timezone=user_timezone.key,
        routine_timezone=routine_timezone.key,
        weekday=user_local.weekday(),
        daypart=daypart,
        last_user_message_at=interaction.last_user_message_at,
        last_assistant_message_at=interaction.last_assistant_message_at,
        last_interaction_at=interaction.last_interaction_at,
        last_proactive_message_at=interaction.last_proactive_message_at,
        elapsed_since_last_interaction=elapsed,
        gap_phrase=gap_phrase,
        continuity=continuity,
        crossed_midnight=continuity.new_day,
        current_routine_segment=segment,
        activity_tendency=tendency,
        routine_confidence=routine_confidence,
    )


def temporal_context_payload(ctx: TemporalContext) -> dict[str, object]:
    return {
        "now": ctx.now.isoformat(),
        "timezone": ctx.timezone,
        "routine_timezone": ctx.routine_timezone,
        "weekday": ctx.weekday,
        "daypart": ctx.daypart.value,
        "current_local_time": ctx.now.astimezone(resolve_timezone(ctx.timezone)).isoformat(timespec="minutes"),
        "last_user_message_at": ctx.last_user_message_at.isoformat() if ctx.last_user_message_at else None,
        "last_assistant_message_at": ctx.last_assistant_message_at.isoformat() if ctx.last_assistant_message_at else None,
        "last_interaction_at": ctx.last_interaction_at.isoformat() if ctx.last_interaction_at else None,
        "last_proactive_message_at": ctx.last_proactive_message_at.isoformat() if ctx.last_proactive_message_at else None,
        "elapsed_since_last_interaction_seconds": ctx.elapsed_since_last_interaction,
        "gap_phrase": ctx.gap_phrase,
        "continuity": {
            "active": ctx.continuity.active,
            "short_gap": ctx.continuity.short_gap,
            "long_gap": ctx.continuity.long_gap,
            "new_day": ctx.continuity.new_day,
        },
        "crossed_midnight": ctx.crossed_midnight,
        "current_routine_segment": ctx.current_routine_segment.value,
        "activity_tendency": ctx.activity_tendency,
        "routine_confidence": str(ctx.routine_confidence),
    }