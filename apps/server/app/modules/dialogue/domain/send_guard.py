"""发送前复核。已经落库的气泡不撤回，未落库的气泡看最新边界。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from app.modules.dialogue.domain.outreach_hold import outreach_block
from app.modules.dialogue.domain.proactive import ProactiveMessage, frequency_block
from app.modules.state.domain.enums import InteractionEnergy
from app.modules.state.domain.snapshots import InteractionState


class SendSuppressed(Exception):
    """本条气泡不落库。调用方按是否已经发出过气泡决定抑制或收束。"""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def locked_proactive_quota(
    messages: list[ProactiveMessage],
    now: datetime,
    energy: InteractionEnergy | str | None,
    *,
    other_decision_count: int,
    daily_budget: int,
    budget_enabled: bool,
) -> str | None:
    """同一把状态锁里复查频控和当日预算。当前这条决策不计入预算。"""
    reason = frequency_block(messages, now, energy)
    if reason is not None:
        return reason
    if budget_enabled and other_decision_count >= daily_budget:
        return "daily_budget"
    return None


def unsent_bubble_block(
    interaction: InteractionState,
    *,
    proactive: bool,
    first_bubble: bool,
    other_proactive: bool,
    trigger_message_id: uuid.UUID | None,
    trigger_at: datetime | None,
    now: datetime,
) -> str | None:
    """主动发送复核联系限制。用户回合只被更新的本轮静默或收束拦住。"""
    reply_block = _newer_reply_block(
        interaction,
        trigger_message_id=trigger_message_id,
        trigger_at=trigger_at,
    )
    if not proactive:
        return reply_block
    held = outreach_block(interaction, now)
    if held is not None:
        return held
    if first_bubble and other_proactive:
        return "other_proactive_send"
    return reply_block


def _newer_reply_block(
    interaction: InteractionState,
    *,
    trigger_message_id: uuid.UUID | None,
    trigger_at: datetime | None,
) -> str | None:
    limit = interaction.boundary_reply_limit
    if limit == "this_turn_quiet" and interaction.boundary_message_id == trigger_message_id:
        return "turn_boundary"
    received = interaction.boundary_received_at
    if limit not in {"this_turn_quiet", "close"} or received is None or trigger_at is None:
        return None
    if interaction.boundary_message_id == trigger_message_id:
        return None
    if _aware(received) > _aware(trigger_at):
        return "newer_turn_boundary"
    return None


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value
