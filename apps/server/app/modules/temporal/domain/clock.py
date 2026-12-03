"""客观时钟、昼夜阶段与交流连续性。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from zoneinfo import ZoneInfo

_ACTIVE_MAX = timedelta(minutes=15)
_SHORT_GAP_MAX = timedelta(hours=2)
_LONG_GAP_MAX = timedelta(hours=12)


class DayPart(str, Enum):
    DAWN = "dawn"
    MORNING = "morning"
    AFTERNOON = "afternoon"
    EVENING = "evening"
    NIGHT = "night"
    LATE_NIGHT = "late_night"


@dataclass(frozen=True)
class ContinuityState:
    active: bool
    short_gap: bool
    long_gap: bool
    new_day: bool


def ensure_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def to_local(moment: datetime, timezone: ZoneInfo) -> datetime:
    return ensure_utc(moment).astimezone(timezone)


def daypart_at(moment: datetime, timezone: ZoneInfo) -> DayPart:
    local = to_local(moment, timezone)
    minute = local.hour * 60 + local.minute
    if 0 <= minute < 5 * 60:
        return DayPart.LATE_NIGHT
    if 5 * 60 <= minute < 8 * 60:
        return DayPart.DAWN
    if 8 * 60 <= minute < 12 * 60:
        return DayPart.MORNING
    if 12 * 60 <= minute < 17 * 60:
        return DayPart.AFTERNOON
    if 17 * 60 <= minute < 21 * 60:
        return DayPart.EVENING
    return DayPart.NIGHT


def local_calendar_date(moment: datetime, timezone: ZoneInfo):
    return to_local(moment, timezone).date()


def elapsed_seconds(a: datetime, b: datetime) -> float:
    return (ensure_utc(a) - ensure_utc(b)).total_seconds()


def classify_continuity(
    now: datetime,
    last_interaction_at: datetime | None,
    *,
    timezone: ZoneInfo,
) -> ContinuityState:
    if last_interaction_at is None:
        return ContinuityState(active=False, short_gap=False, long_gap=False, new_day=False)
    gap_seconds = max(0.0, elapsed_seconds(now, last_interaction_at))
    gap = timedelta(seconds=gap_seconds)
    new_day = local_calendar_date(now, timezone) != local_calendar_date(last_interaction_at, timezone)
    return ContinuityState(
        active=gap <= _ACTIVE_MAX,
        short_gap=_ACTIVE_MAX < gap <= _SHORT_GAP_MAX,
        long_gap=gap > _SHORT_GAP_MAX,
        new_day=new_day,
    )