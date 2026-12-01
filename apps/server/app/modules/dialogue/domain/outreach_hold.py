"""用户明确说出的主动联系意愿。普通离开和长时间不回复不进入这里。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.modules.state.domain.enums import OutreachHold
from app.modules.state.domain.snapshots import InteractionState

TEMPORARY_HOLD = timedelta(hours=3)
_LOCAL_DAY = ZoneInfo("Asia/Shanghai")

_STOP_CONTACT = (
    "先别理我",
    "别再理我",
    "不要再理我",
    "别再联系",
    "不要再联系",
    "别再找我",
    "不要再找我",
    "停止联系",
    "别联系我",
    "不要联系我",
)

_REST_OF_DAY = (
    "今天不想聊",
    "今天不想说话",
    "今天别聊",
    "今天别找我",
    "今天先别联系",
    "今天不想说话了",
)

_TEMPORARY = (
    "安静一会儿",
    "安静一下",
    "想安静",
    "让我安静",
    "自己安静",
    "先安静",
    "我想静静",
    "让我静静",
    "需要安静",
    "先别回",
    "别回了",
    "不用回",
    "不必回",
    "不用回复",
    "先别说话",
    "别说话",
    "稍后说",
    "一会儿再说",
)

_REASONS = {
    OutreachHold.TEMPORARY: "用户明确要求暂时安静，暂停主动联系",
    OutreachHold.REST_OF_DAY: "用户明确表示今天不想聊天，暂停当天主动联系",
    OutreachHold.STOP_CONTACT: "用户明确要求停止联系，在用户再次开口前暂停主动联系",
    OutreachHold.NONE: "用户再次开口，恢复主动联系",
}


@dataclass(frozen=True)
class OutreachDecision:
    kind: OutreachHold
    until: datetime | None
    reason: str


def classify_outreach_hold(text: str | None, now: datetime) -> OutreachDecision:
    """只认明确说法。去倒水、先这样、空消息都保持 none。"""
    lowered = (text or "").strip().lower()
    if not lowered:
        return OutreachDecision(OutreachHold.NONE, None, "")
    if any(phrase in lowered for phrase in _STOP_CONTACT):
        return _decision(OutreachHold.STOP_CONTACT, None)
    if any(phrase in lowered for phrase in _REST_OF_DAY):
        return _decision(OutreachHold.REST_OF_DAY, end_of_local_day(now))
    if any(phrase in lowered for phrase in _TEMPORARY):
        return _decision(OutreachHold.TEMPORARY, _aware(now) + TEMPORARY_HOLD)
    return OutreachDecision(OutreachHold.NONE, None, "")


def end_of_local_day(now: datetime) -> datetime:
    local = _aware(now).astimezone(_LOCAL_DAY)
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(UTC)


def outreach_block(interaction: InteractionState, now: datetime) -> str | None:
    """主动检查在频率门槛之前看这个意愿。到期的暂时安静和当天安静不再挡住。"""
    hold = interaction.outreach_hold
    if hold == OutreachHold.NONE:
        return None
    if hold == OutreachHold.STOP_CONTACT:
        return "outreach_hold_stop_contact"
    until = interaction.quiet_until
    if until is not None and _aware(until) > _aware(now):
        return f"outreach_hold_{hold.value}"
    return None


def hold_reason(kind: OutreachHold) -> str:
    return _REASONS[kind]


def _decision(kind: OutreachHold, until: datetime | None) -> OutreachDecision:
    return OutreachDecision(kind, until, _REASONS[kind])


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value
