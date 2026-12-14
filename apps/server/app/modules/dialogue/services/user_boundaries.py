"""在接收事务里落用户消息对应的明确边界。托管回合只消费已经写好的结果。"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.conversation.repositories.models import Message
from app.modules.dialogue.domain.outreach_hold import hold_reason
from app.modules.dialogue.domain.quiet_policy import (
    ContactChange,
    ReplyLimit,
    UserBoundary,
    apply_contact_to_interaction,
)
from app.modules.state.api.schemas import ApplyStateChangeRequest
from app.modules.state.domain.enums import OutreachHold, StateSourceType
from app.modules.state.domain.snapshots import InteractionState
from app.modules.state.services.state_service import StateService
from app.shared.exceptions.errors import ConflictError, NotFoundError

logger = logging.getLogger(__name__)


async def apply_received_boundary(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    companion_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message: Message,
    boundary: UserBoundary,
    received_at: datetime,
    states: StateService | None = None,
) -> str:
    """调用方已处于事务中，并应先锁住陪伴者状态。返回 applied、duplicate、stale 或 unchanged。"""
    if not boundary.explicit:
        return "unchanged"
    message.metadata_ = {**message.metadata_, "user_boundary": boundary.public_dict()}
    service = states or StateService()
    for attempt in range(2):
        state = await service.lock_companion_state(session, user_id, companion_id)
        if state is None:
            raise NotFoundError("状态不存在")
        current = InteractionState.model_validate(state.interaction)
        if current.boundary_message_id == message.id:
            return "duplicate"
        if current.boundary_received_at is not None and _aware(received_at) < _aware(current.boundary_received_at):
            return "stale"
        projected = apply_contact_to_interaction(
            current,
            boundary,
            message_id=message.id,
            received_at=received_at,
        )
        if projected is None:
            return "unchanged"
        try:
            await service.apply_change(
                session,
                user_id,
                companion_id,
                ApplyStateChangeRequest(
                    expected_version=state.version,
                    source_type=StateSourceType.USER_MESSAGE,
                    reason=_state_reason(boundary),
                    conversation_id=conversation_id,
                    message_id=message.id,
                    interaction=projected,
                ),
            )
        except ConflictError:
            if attempt == 1:
                raise
            continue
        logger.info("applied user boundary %s for message %s", boundary.reason, message.id)
        return "applied"
    return "unchanged"


def _state_reason(boundary: UserBoundary) -> str:
    parts: list[str] = []
    if boundary.contact_change == ContactChange.RESUME:
        parts.append(hold_reason(OutreachHold.NONE))
    elif boundary.contact_change == ContactChange.STOP_CONTACT:
        parts.append(hold_reason(OutreachHold.STOP_CONTACT))
    elif boundary.contact_change == ContactChange.REST_OF_DAY:
        parts.append(hold_reason(OutreachHold.REST_OF_DAY))
    elif boundary.contact_change == ContactChange.TEMPORARY:
        parts.append(hold_reason(OutreachHold.TEMPORARY))
    if boundary.reply_limit == ReplyLimit.THIS_TURN_QUIET:
        parts.append("用户明确要求本轮不回复")
    elif boundary.reply_limit == ReplyLimit.CLOSE:
        parts.append("用户明确结束这一轮交流")
    if boundary.answer_without_asking:
        parts.append("用户明确要求直接回答、不要追问")
    return "。".join(parts) or "记录用户明确边界"


def _aware(value: datetime) -> datetime:
    from datetime import UTC

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value
