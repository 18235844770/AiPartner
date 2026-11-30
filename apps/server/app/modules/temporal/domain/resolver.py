"""相对自然语言时间解析（绑定 reference_time）。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from app.modules.temporal.domain.clock import to_local


class TemporalPrecision(str, Enum):
    INSTANT = "instant"
    DAY = "day"
    DAY_PART = "day_part"
    RANGE = "range"
    FUZZY = "fuzzy"


class ResolvedTemporalExpression(BaseModel):
    model_config = ConfigDict(frozen=True)

    original_text: str
    reference_time: datetime
    resolved_start: datetime | None
    resolved_end: datetime | None
    timezone: str
    precision: TemporalPrecision
    confidence: Decimal


_DAY_OFFSET = {
    "今天": 0,
    "昨晚": -1,
    "昨夜": -1,
    "昨天": -1,
    "前天": -2,
    "明天": 1,
    "后天": 2,
}

_WEEK_OFFSET = {
    "上周": -1,
    "这周": 0,
    "本周": 0,
    "下周": 1,
}

_MONTH_OFFSET = {
    "这个月": 0,
    "本月": 0,
    "下个月": 1,
    "明年": 12,
}

_RELATIVE_PATTERN = re.compile(
    r"(今天早上|今天上午|今天中午|今天下午|今天晚上|昨晚|昨夜|昨天晚上|下周末|上周末|周末|"
    r"今天|昨天|前天|明天|后天|上周|下周|这个月|下个月|明年|过几天|一会儿|刚刚)"
)


def extract_relative_phrase(text: str) -> str | None:
    match = _RELATIVE_PATTERN.search(text.strip())
    return match.group(1) if match else None


def _day_window(local_day: datetime, *, evening: bool = False) -> tuple[datetime, datetime]:
    start = local_day.replace(hour=0, minute=0, second=0, microsecond=0)
    if evening:
        start = start.replace(hour=17)
        end = start.replace(hour=23, minute=59, second=59, microsecond=0)
        return start, end
    end = start + timedelta(days=1)
    return start, end


def _weekend_window(anchor: datetime, *, next_week: bool = False) -> tuple[datetime, datetime]:
    weekday = anchor.weekday()
    days_to_saturday = (5 - weekday) % 7
    if next_week:
        days_to_saturday += 7
    start = (anchor + timedelta(days=days_to_saturday)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=2)
    return start, end


def resolve_relative_expression(
    text: str,
    *,
    reference_time: datetime,
    timezone: ZoneInfo,
) -> ResolvedTemporalExpression:
    cleaned = text.strip()
    phrase = extract_relative_phrase(cleaned) or cleaned
    ref_local = to_local(reference_time, timezone)
    tz_name = timezone.key

    if phrase in {"刚刚", "一会儿"} or "刚刚" in phrase:
        start = ref_local - timedelta(minutes=5)
        end = ref_local
        precision = TemporalPrecision.INSTANT if phrase == "刚刚" else TemporalPrecision.FUZZY
        return ResolvedTemporalExpression(
            original_text=cleaned,
            reference_time=reference_time,
            resolved_start=start,
            resolved_end=end,
            timezone=tz_name,
            precision=precision,
            confidence=Decimal("0.55"),
        )

    if "过几天" in phrase:
        return ResolvedTemporalExpression(
            original_text=cleaned,
            reference_time=reference_time,
            resolved_start=ref_local,
            resolved_end=ref_local + timedelta(days=7),
            timezone=tz_name,
            precision=TemporalPrecision.FUZZY,
            confidence=Decimal("0.35"),
        )

    for token, weeks in _WEEK_OFFSET.items():
        if token in phrase:
            start = ref_local + timedelta(weeks=weeks)
            start = start - timedelta(days=start.weekday())
            end = start + timedelta(days=7)
            return ResolvedTemporalExpression(
                original_text=cleaned,
                reference_time=reference_time,
                resolved_start=start.replace(hour=0, minute=0, second=0, microsecond=0),
                resolved_end=end,
                timezone=tz_name,
                precision=TemporalPrecision.RANGE,
                confidence=Decimal("0.65"),
            )

    if "下周末" in phrase:
        start, end = _weekend_window(ref_local, next_week=True)
        return ResolvedTemporalExpression(
            original_text=cleaned,
            reference_time=reference_time,
            resolved_start=start,
            resolved_end=end,
            timezone=tz_name,
            precision=TemporalPrecision.RANGE,
            confidence=Decimal("0.7"),
        )
    if "上周末" in phrase or ("周末" in phrase and "下" not in phrase):
        start, end = _weekend_window(ref_local - timedelta(days=7), next_week=False)
        return ResolvedTemporalExpression(
            original_text=cleaned,
            reference_time=reference_time,
            resolved_start=start,
            resolved_end=end,
            timezone=tz_name,
            precision=TemporalPrecision.RANGE,
            confidence=Decimal("0.65"),
        )

    for token, months in _MONTH_OFFSET.items():
        if token in phrase:
            month = ref_local.month + months
            year = ref_local.year
            while month > 12:
                month -= 12
                year += 1
            start = ref_local.replace(year=year, month=month, day=1, hour=0, minute=0, second=0, microsecond=0)
            if month == 12:
                end = start.replace(year=year + 1, month=1)
            else:
                end = start.replace(month=month + 1)
            return ResolvedTemporalExpression(
                original_text=cleaned,
                reference_time=reference_time,
                resolved_start=start,
                resolved_end=end,
                timezone=tz_name,
                precision=TemporalPrecision.RANGE,
                confidence=Decimal("0.6"),
            )

    daypart = False
    if any(token in phrase for token in ("晚上", "夜里", "昨晚", "昨夜", "早上", "上午", "中午", "下午")):
        daypart = True

    for token, offset in _DAY_OFFSET.items():
        if token in phrase:
            local_day = ref_local + timedelta(days=offset)
            evening = any(item in phrase for item in ("晚上", "夜里", "昨晚", "昨夜"))
            start, end = _day_window(local_day, evening=evening)
            precision = TemporalPrecision.DAY_PART if daypart else TemporalPrecision.DAY
            return ResolvedTemporalExpression(
                original_text=cleaned,
                reference_time=reference_time,
                resolved_start=start,
                resolved_end=end,
                timezone=tz_name,
                precision=precision,
                confidence=Decimal("0.75"),
            )

    return ResolvedTemporalExpression(
        original_text=cleaned,
        reference_time=reference_time,
        resolved_start=None,
        resolved_end=None,
        timezone=tz_name,
        precision=TemporalPrecision.FUZZY,
        confidence=Decimal("0.2"),
    )