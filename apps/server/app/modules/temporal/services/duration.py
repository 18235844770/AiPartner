"""间隔的自然语言描述（禁止 LLM 推算）。"""

from __future__ import annotations


def describe_gap_phrase_from_seconds(total_seconds: float) -> str | None:
    seconds = int(max(0, total_seconds))
    if seconds < 15 * 60:
        return "不久前"
    if seconds < 2 * 3600:
        minutes = max(1, seconds // 60)
        return f"大约 {minutes} 分钟前"
    if seconds < 24 * 3600:
        hours = max(1, seconds // 3600)
        return f"大约 {hours} 小时前"
    days = max(1, seconds // 86400)
    return f"大约 {days} 天前"


def describe_gap_phrase(gap_seconds: float) -> str | None:
    return describe_gap_phrase_from_seconds(gap_seconds)