"""生成文本中的时间表达一致性校验。"""

from __future__ import annotations

import re

from app.modules.temporal.domain.clock import DayPart
from app.modules.temporal.domain.greeting import classify_greeting, greeting_allowed
from app.modules.temporal.services.context_builder import TemporalContext

_GREETING_SCOPE = re.compile(r"^[\s，,。！？!?\u201c\u201d\"'「」【】]*")
_INTERACTION_GAP_JUST = re.compile(r"(我们|你|我)?(刚刚|刚才)(还|就)?(聊过|说过|联系|见面|发信息|对过话)")
_SELF_RECENT = re.compile(r"我(刚刚|刚才)")
_HISTORICAL_QUOTE = re.compile(r"(昨天|前天|上次|那晚|那会儿).{0,10}(晚安|早安|早上好)")


def _greeting_opening(text: str) -> str:
    stripped = text.strip()
    chunk = re.split(r"[。！？\n]", stripped, maxsplit=1)[0]
    chunk = _GREETING_SCOPE.sub("", chunk)
    return chunk[:48]


def temporal_expression_conflicts(text: str, ctx: TemporalContext) -> list[str]:
    issues: list[str] = []
    opening = _greeting_opening(text)
    kind = classify_greeting(opening)
    if kind.value != "other" and not greeting_allowed(ctx.daypart, kind):
        issues.append(f"greeting_mismatch:{kind.value}:{ctx.daypart.value}")
    if _HISTORICAL_QUOTE.search(text):
        return issues
    if ctx.continuity.long_gap and _INTERACTION_GAP_JUST.search(text):
        issues.append("gap_mismatch:long_gap_as_just_now")
    if ctx.continuity.long_gap and not _SELF_RECENT.search(text):
        if re.search(r"(?<![你我他她它们])刚刚(还|就)", text):
            issues.append("gap_mismatch:long_gap_as_just_now")
    return issues