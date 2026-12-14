"""用户时区解析：非法旧值确定性回退 UTC，不改写已持久化的作息时区。"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

_FALLBACK = ZoneInfo("UTC")


def resolve_timezone(name: str | None) -> ZoneInfo:
    cleaned = (name or "").strip() or "UTC"
    try:
        return ZoneInfo(cleaned)
    except Exception:
        return _FALLBACK


def earlier_local_day(earlier: datetime, later: datetime) -> bool:
    """later 所在时区的日历日更晚。午夜前后不满 24 小时也算隔日。"""
    end = later if later.tzinfo is not None else later.replace(tzinfo=UTC)
    start = earlier if earlier.tzinfo is not None else earlier.replace(tzinfo=UTC)
    return start.astimezone(end.tzinfo).date() < end.date()