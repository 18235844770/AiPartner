"""定时主动和直接主动共用的资格检查。模型等待不在这道检查的锁里。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import get_settings
from app.modules.conversation.domain.enums import ConversationStatus, MessageStatus, SenderType
from app.modules.conversation.services.conversation_service import ConversationService
from app.modules.dialogue.domain.outreach_hold import proactive_status_block
from app.modules.dialogue.domain.proactive import (
    ProactiveAttachmentCue,
    ProactiveMessage,
    attachment_silence_block,
    frequency_block,
    proactive_time_block,
)
from app.modules.dialogue.services.dialogue_service import DialogueService
from app.modules.identity.services.identity_service import IdentityService
from app.modules.state.domain.snapshots import InteractionState, RelationshipState
from app.modules.state.services.state_service import StateService
from app.shared.exceptions.errors import NotFoundError

_VISIBLE = {MessageStatus.RECORDED.value, MessageStatus.COMPLETED.value}
_SPEAKERS = {SenderType.USER.value, SenderType.COMPANION.value}


@dataclass(frozen=True)
class ProactiveEligibility:
    allowed: bool
    reason: str | None
    conversation_id: uuid.UUID | None
    checked: bool = True


async def evaluate_proactive_eligibility(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    companion_id: uuid.UUID,
    conversation_id: uuid.UUID | None,
    now: datetime | None = None,
    identity: IdentityService | None = None,
    states: StateService | None = None,
    conversations: ConversationService | None = None,
    dialogue: DialogueService | None = None,
) -> ProactiveEligibility:
    moment = now or datetime.now(UTC)
    if session.in_transaction():
        return await _evaluate(
            session,
            user_id=user_id,
            companion_id=companion_id,
            conversation_id=conversation_id,
            now=moment,
            identity=identity or IdentityService(),
            states=states or StateService(),
            conversations=conversations or ConversationService(),
            dialogue=dialogue or DialogueService(),
        )
    async with session.begin():
        return await _evaluate(
            session,
            user_id=user_id,
            companion_id=companion_id,
            conversation_id=conversation_id,
            now=moment,
            identity=identity or IdentityService(),
            states=states or StateService(),
            conversations=conversations or ConversationService(),
            dialogue=dialogue or DialogueService(),
        )


async def _evaluate(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    companion_id: uuid.UUID,
    conversation_id: uuid.UUID | None,
    now: datetime,
    identity: IdentityService,
    states: StateService,
    conversations: ConversationService,
    dialogue: DialogueService,
) -> ProactiveEligibility:
    await identity.get_owned_companion(session, user_id, companion_id)
    current = await states.find_companion_state(session, companion_id)
    if current is None:
        return ProactiveEligibility(False, "missing", None, checked=False)
    interaction = InteractionState.model_validate(current.interaction)
    relationship = RelationshipState.model_validate(current.relationship)
    held = proactive_status_block(interaction, now)
    if held is not None:
        return ProactiveEligibility(False, held, None)
    user = await identity.get_user(session, user_id)
    emotion_primary = ""
    raw_emotion = current.emotion.get("primary") if isinstance(current.emotion, dict) else None
    if isinstance(raw_emotion, str):
        emotion_primary = raw_emotion
    blocked = proactive_time_block(now, user.timezone, emotion_primary)
    if blocked is not None:
        return ProactiveEligibility(False, blocked, None)
    resolved = await _resolve_conversation(
        session,
        user_id=user_id,
        companion_id=companion_id,
        conversation_id=conversation_id,
        conversations=conversations,
    )
    if resolved is None:
        return ProactiveEligibility(False, "missing_conversation", None)
    messages = await conversations.list_messages(session, user_id, companion_id, resolved)
    visible = [
        ProactiveMessage(sender_type=item.sender_type, created_at=item.created_at)
        for item in messages
        if item.status in _VISIBLE and item.sender_type in _SPEAKERS
    ]
    frequency = frequency_block(visible, now, interaction.energy)
    if frequency is not None:
        return ProactiveEligibility(False, frequency, resolved)
    attachment = attachment_silence_block(
        visible,
        now,
        ProactiveAttachmentCue(
            closeness_desire=relationship.closeness_desire,
            attachment_strength=relationship.attachment_strength,
            separation_sensitivity=relationship.separation_sensitivity,
        ),
    )
    if attachment is not None:
        return ProactiveEligibility(False, attachment, resolved)
    settings = get_settings()
    if settings.multi_user_enabled and await dialogue.proactive_count(
        session, user_id, companion_id, now - timedelta(days=1),
    ) >= settings.proactive_daily_budget:
        return ProactiveEligibility(False, "daily_budget", resolved)
    return ProactiveEligibility(True, None, resolved)


async def _resolve_conversation(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    companion_id: uuid.UUID,
    conversation_id: uuid.UUID | None,
    conversations: ConversationService,
) -> uuid.UUID | None:
    if conversation_id is not None:
        try:
            owned = await conversations.get_owned_conversation(session, user_id, companion_id, conversation_id)
        except NotFoundError:
            return None
        if owned.status != ConversationStatus.ACTIVE.value:
            return None
        return owned.id
    listed = await conversations.list_conversations(session, user_id, companion_id)
    active = [item for item in listed if item.status == ConversationStatus.ACTIVE.value]
    if not active:
        return None
    chosen = max(active, key=lambda item: item.last_message_at or item.created_at)
    return chosen.id
