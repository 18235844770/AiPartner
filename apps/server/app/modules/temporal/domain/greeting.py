"""问候语与昼夜阶段的程序侧校验。"""

from __future__ import annotations

import re
from enum import Enum

from app.modules.temporal.domain.clock import DayPart

_LEADING = r"^[\s，,。！？!?\u201c\u201d\"'「」【】]*"
_HISTORICAL_GREETING = re.compile(r"(昨天|前天|上次|那晚|那会儿).{0,16}(晚安|早安|早上好|上午好)")


class GreetingKind(str, Enum):
    MORNING = "morning"
    NOON = "noon"
    EVENING = "evening"
    NIGHT = "night"
    OTHER = "other"


def classify_greeting(text: str) -> GreetingKind:
    opening = text.strip()[:64]
    if _HISTORICAL_GREETING.search(opening):
        return GreetingKind.OTHER
    if re.match(rf"{_LEADING}(早安|早上好|上午好)", opening):
        return GreetingKind.MORNING
    if re.match(rf"{_LEADING}(中午好|午安)", opening):
        return GreetingKind.NOON
    if re.match(rf"{_LEADING}(晚安|好梦)", opening):
        return GreetingKind.EVENING
    if re.match(rf"{_LEADING}(夜深了|夜深|深夜)", opening):
        return GreetingKind.NIGHT
    return GreetingKind.OTHER


def greeting_allowed(daypart: DayPart, kind: GreetingKind) -> bool:
    if kind == GreetingKind.OTHER:
        return True
    if kind == GreetingKind.MORNING:
        return daypart in {DayPart.DAWN, DayPart.MORNING}
    if kind == GreetingKind.NOON:
        return daypart in {DayPart.MORNING, DayPart.AFTERNOON}
    if kind == GreetingKind.EVENING:
        return daypart in {DayPart.EVENING, DayPart.NIGHT}
    if kind == GreetingKind.NIGHT:
        return daypart in {DayPart.NIGHT, DayPart.LATE_NIGHT}
    return True