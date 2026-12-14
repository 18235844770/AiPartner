"""用户明确说出的主动联系意愿。普通离开和长时间不回复不进入这里。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.modules.state.domain.enums import InteractionMode, OutreachHold
from app.modules.state.domain.snapshots import InteractionState
from app.modules.temporal.domain.timezone_util import resolve_timezone

TEMPORARY_HOLD = timedelta(hours=3)
_LOCAL_DAY = ZoneInfo("Asia/Shanghai")

_REASONS = {
    OutreachHold.TEMPORARY: "用户明确要求暂时安静，暂停主动联系",
    OutreachHold.REST_OF_DAY: "用户明确表示今天不想聊天，暂停当天主动联系",
    OutreachHold.STOP_CONTACT: "用户明确要求停止主动联系，仅由明确恢复命令解除",
    OutreachHold.NONE: "用户明确恢复主动联系",
}


@dataclass(frozen=True)
class OutreachDecision:
    kind: OutreachHold
    until: datetime | None
    reason: str


def classify_outreach_hold(text: str | None, now: datetime, timezone: str | None = None) -> OutreachDecision:
    """只认明确的联系限制。本轮不回复和普通开口都不在这里解除或设置限制。"""
    from app.modules.dialogue.domain.quiet_policy import ContactChange, classify_user_boundary

    boundary = classify_user_boundary(text, now=now, timezone=timezone or "Asia/Shanghai")
    if boundary.contact_change == ContactChange.STOP_CONTACT:
        return _decision(OutreachHold.STOP_CONTACT, None)
    if boundary.contact_change == ContactChange.REST_OF_DAY:
        return _decision(OutreachHold.REST_OF_DAY, boundary.until)
    if boundary.contact_change == ContactChange.TEMPORARY:
        return _decision(OutreachHold.TEMPORARY, boundary.until)
    if boundary.contact_change == ContactChange.RESUME:
        return OutreachDecision(OutreachHold.NONE, None, _REASONS[OutreachHold.NONE])
    return OutreachDecision(OutreachHold.NONE, None, "")


def end_of_local_day(now: datetime, timezone: str | None = None) -> datetime:
    zone = _LOCAL_DAY if not timezone else resolve_timezone(timezone)
    local = _aware(now).astimezone(zone)
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(UTC)


_PROACTIVE_MODES = {InteractionMode.AVAILABLE, InteractionMode.WAITING}


def project_expired_outreach(interaction: InteractionState, now: datetime) -> InteractionState:
    """到期的短时或当天限制不再占用 Quiet。没有这种限制时，原有 Quiet 保持不动。"""
    hold = interaction.outreach_hold
    if hold not in {OutreachHold.TEMPORARY, OutreachHold.REST_OF_DAY}:
        return interaction
    until = interaction.quiet_until
    if until is not None and _aware(until) > _aware(now):
        return interaction
    mode = InteractionMode.AVAILABLE if interaction.mode == InteractionMode.QUIET else interaction.mode
    return interaction.model_copy(update={
        "mode": mode,
        "quiet_until": None,
        "outreach_hold": OutreachHold.NONE,
    })


def proactive_status_block(interaction: InteractionState, now: datetime) -> str | None:
    """主动资格先看到期后的联系限制。其他原因留下的 Quiet 仍然不允许主动开口。"""
    current = project_expired_outreach(interaction, now)
    held = outreach_block(current, now)
    if held is not None:
        return held
    if not current.proactive_allowed or current.mode not in _PROACTIVE_MODES:
        return "proactive_not_allowed"
    until = current.quiet_until
    if until is not None and _aware(until) > _aware(now):
        return "quiet_until"
    return None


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
