"""用户时区解析：非法旧值确定性回退 UTC，不改写已持久化的作息时区。"""

from __future__ import annotations

from zoneinfo import ZoneInfo

_FALLBACK = ZoneInfo("UTC")


def resolve_timezone(name: str | None) -> ZoneInfo:
    cleaned = (name or "").strip() or "UTC"
    try:
        return ZoneInfo(cleaned)
    except Exception:
        return _FALLBACK