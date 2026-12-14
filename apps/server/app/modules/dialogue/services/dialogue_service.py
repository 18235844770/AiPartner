import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import get_settings
from app.modules.audio.domain.expression import UtteranceTone
from app.modules.conversation.api.schemas import CreateMessageRequest, MessageMetadata
from app.modules.conversation.domain.enums import MessageStatus, SenderType
from app.modules.conversation.services.conversation_service import ConversationService
from app.modules.dialogue.api.schemas import DecisionResponse, RealizeDecisionRequest, RecordDecisionRequest
from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DecisionStatus, DialogueAction, TriggerType
from app.modules.dialogue.domain.proactive import ProactiveMessage
from app.modules.dialogue.domain.send_guard import SendSuppressed, locked_proactive_quota, unsent_bubble_block
from app.modules.memory.domain.topic_lifecycle import classify_topic_command, explicit_topic_block
from app.modules.dialogue.repositories.dialogue_repository import DialogueRepository
from app.modules.dialogue.repositories.models import DialogueDecision
from app.modules.identity.services.identity_service import IdentityService
from app.modules.notifications.delivery import queue_notification
from app.modules.state.domain.enums import InteractionMode
from app.modules.state.domain.snapshots import InteractionState
from app.modules.state.services.state_service import StateService
from app.shared.exceptions.errors import AppError, ConflictError, NotFoundError

logger = logging.getLogger(__name__)

_PROACTIVE_MODES = {InteractionMode.AVAILABLE, InteractionMode.WAITING}


class DialogueService:
    def __init__(
        self,
        decisions: DialogueRepository | None = None,
        identity: IdentityService | None = None,
        conversations: ConversationService | None = None,
        states: StateService | None = None,
    ) -> None:
        self._decisions = decisions or DialogueRepository()
        self._identity = identity or IdentityService()
        self._conversations = conversations or ConversationService()
        self._states = states or StateService()

    async def record(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        data: RecordDecisionRequest,
    ) -> DialogueDecision:
        async with session.begin():
            await self._identity.get_owned_companion(session, user_id, companion_id)
            state = await self._states.get_current(session, user_id, companion_id)
            conversation_id = await self._resolve_conversation(session, user_id, companion_id, data)
            self._require_send_target(data, conversation_id)
            self._require_proactive_permission(data, state.interaction)
            now = datetime.now(UTC)
            quiet = data.primary_action == DialogueAction.QUIET
            decision = DialogueDecision(
                companion_id=companion_id,
                conversation_id=conversation_id,
                trigger_message_id=data.trigger_message_id,
                result_message_id=None,
                trigger_type=data.trigger_type.value,
                primary_action=data.primary_action.value,
                secondary_actions=[item.value for item in data.secondary_actions],
                motivation=data.motivation.model_dump(mode="json"),
                topic=data.topic.model_dump(mode="json"),
                model_proposal=data.model_dump(mode="json"),
                validation_result={"accepted": True, "should_send": not quiet},
                confidence=data.confidence,
                reasoning_summary=data.reasoning_summary,
                status=DecisionStatus.COMPLETED.value if quiet else DecisionStatus.APPROVED.value,
                created_at=now,
                completed_at=now if quiet else None,
            )
            await self._decisions.add(session, decision)
        logger.info("recorded decision %s action %s", decision.id, decision.primary_action)
        return decision

    async def get_decision(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
    ) -> DialogueDecision:
        if session.in_transaction():
            await self._identity.get_owned_companion(session, user_id, companion_id)
            return await self._require(session, decision_id, companion_id)
        async with session.begin():
            await self._identity.get_owned_companion(session, user_id, companion_id)
            return await self._require(session, decision_id, companion_id)

    async def proactive_count(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        since: datetime,
        *,
        exclude_id: uuid.UUID | None = None,
    ) -> int:
        await self._identity.get_owned_companion(session, user_id, companion_id)
        return await self._decisions.proactive_count(session, companion_id, since, exclude_id=exclude_id)

    async def list_recent_proactive_decisions(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        *,
        conversation_id: uuid.UUID | None = None,
        limit: int = 12,
    ) -> list[DialogueDecision]:
        async def _read() -> list[DialogueDecision]:
            await self._identity.get_owned_companion(session, user_id, companion_id)
            return await self._decisions.list_recent_proactive(
                session,
                companion_id,
                conversation_id=conversation_id,
                limit=limit,
            )

        if session.in_transaction():
            return await _read()
        async with session.begin():
            return await _read()

    async def list_recent_proactive_for_turn(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        *,
        conversation_id: uuid.UUID | None = None,
        limit: int = 12,
    ) -> list[DialogueDecision]:
        """去重/追问用的 outreach：仅含已送达的主动消息；决策全量审计见 list_recent_proactive_decisions。"""
        async def _read() -> list[DialogueDecision]:
            await self._identity.get_owned_companion(session, user_id, companion_id)
            return await self._decisions.list_recent_delivered_proactive(
                session,
                companion_id,
                conversation_id=conversation_id,
                limit=limit,
            )

        if session.in_transaction():
            return await self._decisions.list_recent_delivered_proactive(
                session,
                companion_id,
                conversation_id=conversation_id,
                limit=limit,
            )
        async with session.begin():
            return await _read()

    async def recent_persona_expressions(
        self, session: AsyncSession, companion_id: uuid.UUID, message_ids: list[uuid.UUID],
    ) -> list[str]:
        if not message_ids:
            return []
        intent = DialogueDecision.model_proposal["resolved_intent"]
        label = intent["explicit_persona_expression"].astext
        statement = (
            select(label).where(
                DialogueDecision.companion_id == companion_id,
                DialogueDecision.result_message_id.in_(message_ids),
                DialogueDecision.status == DecisionStatus.COMPLETED.value,
                label.is_not(None),
            ).order_by(DialogueDecision.created_at.desc()).limit(6)
        )
        if session.in_transaction():
            return list((await session.scalars(statement)).all())
        async with session.begin():
            return list((await session.scalars(statement)).all())

    async def find_owned_decision(
        self, session: AsyncSession, user_id: uuid.UUID, companion_id: uuid.UUID, decision_id: uuid.UUID,
    ) -> DialogueDecision | None:
        async with session.begin():
            await self._identity.get_owned_companion(session, user_id, companion_id)
            return await self._decisions.get_for_companion(session, decision_id, companion_id)

    async def list_decisions(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
    ) -> list[DialogueDecision]:
        async with session.begin():
            await self._identity.get_owned_companion(session, user_id, companion_id)
            return await self._decisions.list_for_companion(session, companion_id)

    async def realize(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
        data: RealizeDecisionRequest,
    ) -> DialogueDecision:
        async with session.begin():
            await self._identity.get_owned_companion(session, user_id, companion_id)
            state = await self._states.lock_companion_state(session, user_id, companion_id)
            decision = await self._decisions.get_for_update(session, decision_id, companion_id)
            if decision is None:
                raise NotFoundError("决策不存在")
            if decision.primary_action == DialogueAction.QUIET.value:
                raise AppError("Quiet 不生成消息")
            if decision.status == DecisionStatus.COMPLETED.value:
                raise ConflictError("决策已经完成")
            if decision.status != DecisionStatus.APPROVED.value:
                raise AppError("决策当前不能生成消息")
            if decision.result_message_id is not None:
                raise ConflictError("决策已经发送消息")
            if decision.conversation_id is None:
                raise AppError("发送决策必须关联会话")
            blocked = await self._send_block(
                session, user_id, companion_id, decision, state, data.content,
            )
            if blocked is not None:
                raise AppError("当前不能发送这条消息")
            result = await self._conversations.append_message(
                session,
                user_id,
                companion_id,
                decision.conversation_id,
                CreateMessageRequest(sender_type=SenderType.COMPANION, content=data.content),
            )
            decision.result_message_id = result.message.id
            decision.status = DecisionStatus.COMPLETED.value
            decision.completed_at = datetime.now(UTC)
        logger.info("realized decision %s as message %s", decision.id, decision.result_message_id)
        return decision

    async def _locked_first_bubble_quota(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision: DialogueDecision,
        interaction: InteractionState,
    ) -> str | None:
        """调用方已经锁住陪伴者状态。这里只读同一事务里已经提交的消息和决策。"""
        assert decision.conversation_id is not None
        rows = await self._conversations.list_messages(
            session, user_id, companion_id, decision.conversation_id,
        )
        visible = [
            ProactiveMessage(sender_type=item.sender_type, created_at=item.created_at)
            for item in rows
            if item.status in {MessageStatus.RECORDED.value, MessageStatus.COMPLETED.value}
            and item.sender_type in {SenderType.USER.value, SenderType.COMPANION.value}
        ]
        settings = get_settings()
        others = 0
        if settings.multi_user_enabled:
            others = await self.proactive_count(
                session,
                user_id,
                companion_id,
                datetime.now(UTC) - timedelta(days=1),
                exclude_id=decision.id,
            )
        return locked_proactive_quota(
            visible,
            datetime.now(UTC),
            interaction.energy,
            other_decision_count=others,
            daily_budget=settings.proactive_daily_budget,
            budget_enabled=settings.multi_user_enabled,
        )

    async def _load_trigger(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision: DialogueDecision,
    ) -> tuple[datetime | None, str]:
        if decision.trigger_message_id is None:
            return None, ""
        trigger = await self._conversations.get_owned_message(
            session, user_id, companion_id, decision.trigger_message_id,
        )
        return trigger.created_at, trigger.content

    async def _send_block(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision: DialogueDecision,
        state: object,
        content: str,
    ) -> str | None:
        """状态行已经锁住。主动首泡在这把锁里复查频控和预算，后续气泡只看联系边界。"""
        proactive = decision.trigger_type == TriggerType.PROACTIVE.value
        first_bubble = decision.result_message_id is None
        trigger_at, trigger_text = await self._load_trigger(session, user_id, companion_id, decision)
        if state is not None:
            interaction = InteractionState.model_validate(getattr(state, "interaction"))
            other_proactive = False
            if proactive and first_bubble:
                other_proactive = await self._decisions.has_other_inflight_proactive(
                    session, companion_id, decision.id, now=datetime.now(UTC),
                )
            blocked = unsent_bubble_block(
                interaction,
                proactive=proactive,
                first_bubble=first_bubble,
                other_proactive=other_proactive,
                trigger_message_id=decision.trigger_message_id,
                trigger_at=trigger_at,
                now=datetime.now(UTC),
            )
            if blocked is not None:
                return blocked
            if proactive and first_bubble and decision.conversation_id is not None:
                quota = await self._locked_first_bubble_quota(
                    session, user_id, companion_id, decision, interaction,
                )
                if quota is not None:
                    return quota
        elif proactive:
            return "missing_state"
        if decision.conversation_id is None:
            return None
        from app.modules.memory.services.context_service import MemoryContextService

        topics, current_topic = await MemoryContextService().session_topics(
            session, user_id, companion_id, decision.conversation_id,
        )
        command = classify_topic_command(trigger_text, current_topic=current_topic)
        topic_label = decision.topic.get("topic_id") if isinstance(decision.topic, dict) else None
        return explicit_topic_block(
            topics,
            topic_label if isinstance(topic_label, str) else None,
            content,
            authorization=command.authorization,
            authorized_target=command.target,
        )

    async def record_sent_message(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
        *,
        message_id: uuid.UUID,
        content: str,
        public_turn_id: uuid.UUID | None = None,
        utterance_tone: UtteranceTone | None = None,
    ) -> None:
        async with session.begin():
            await self._identity.get_owned_companion(session, user_id, companion_id)
            state = await self._states.lock_companion_state(session, user_id, companion_id)
            decision = await self._decisions.get_for_update(session, decision_id, companion_id)
            if decision is None:
                raise NotFoundError("决策不存在")
            if decision.status != DecisionStatus.APPROVED.value or decision.conversation_id is None:
                raise ConflictError("决策当前不能生成消息")
            blocked = await self._send_block(
                session, user_id, companion_id, decision, state, content,
            )
            if blocked is not None:
                raise SendSuppressed(blocked)
            from app.modules.memory.services.context_service import MemoryContextService

            contexts = MemoryContextService()
            _trigger_at, trigger_text = await self._load_trigger(session, user_id, companion_id, decision)
            message = await self._conversations.record_turn_message(
                session,
                user_id,
                companion_id,
                decision.conversation_id,
                message_id=message_id,
                content=content,
                status=MessageStatus.COMPLETED,
                metadata=MessageMetadata(
                    delivery_group=decision_id, turn_id=public_turn_id or decision_id,
                    is_proactive=decision.trigger_type == TriggerType.PROACTIVE.value,
                    utterance_tone=utterance_tone,
                ),
            )
            if decision.result_message_id is None:
                decision.result_message_id = message.id
                topic = decision.topic if isinstance(decision.topic, dict) else {}
                await contexts.commit_delivered_topic(
                    session,
                    user_id,
                    companion_id,
                    decision.conversation_id,
                    decision_id=decision.id,
                    transition=topic.get("transition") if isinstance(topic.get("transition"), str) else None,
                    topic_id=topic.get("topic_id") if isinstance(topic.get("topic_id"), str) else None,
                    content=content,
                    trigger_text=trigger_text,
                )
                if decision.trigger_type == TriggerType.PROACTIVE.value and get_settings().multi_user_enabled:
                    await session.flush()
                    try:
                        await queue_notification(session, user_id, companion_id=companion_id, message_id=message.id)
                    except Exception:
                        logger.exception("proactive notification enqueue failed for message %s", message.id)

    async def finish_sent_turn(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
    ) -> None:
        async with session.begin():
            decision = await self._approved_send_decision(session, user_id, companion_id, decision_id)
            if decision.result_message_id is None:
                raise ConflictError("决策还没有发送消息")
            decision.status = DecisionStatus.COMPLETED.value
            decision.completed_at = datetime.now(UTC)
        logger.info("completed decision %s as message %s", decision.id, decision.result_message_id)

    async def _approved_send_decision(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
    ) -> DialogueDecision:
        await self._identity.get_owned_companion(session, user_id, companion_id)
        decision = await self._decisions.get_for_update(session, decision_id, companion_id)
        if decision is None:
            raise NotFoundError("决策不存在")
        if decision.status != DecisionStatus.APPROVED.value or decision.conversation_id is None:
            raise ConflictError("决策当前不能生成消息")
        return decision

    async def close_unfinished(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
        *,
        final_status: DecisionStatus,
        message_id: uuid.UUID | None = None,
        content: str | None = None,
    ) -> None:
        if final_status not in {DecisionStatus.FAILED, DecisionStatus.CANCELLED}:
            raise AppError("未完成的决策只能失败或取消")
        if session.in_transaction():
            await self._close_unfinished(
                session,
                user_id,
                companion_id,
                decision_id,
                final_status=final_status,
                message_id=message_id,
                content=content,
            )
        else:
            async with session.begin():
                await self._close_unfinished(
                    session,
                    user_id,
                    companion_id,
                    decision_id,
                    final_status=final_status,
                    message_id=message_id,
                    content=content,
                )
        logger.info("closed unfinished decision %s as %s", decision_id, final_status.value)

    async def _close_unfinished(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
        *,
        final_status: DecisionStatus,
        message_id: uuid.UUID | None = None,
        content: str | None = None,
    ) -> None:
        await self._identity.get_owned_companion(session, user_id, companion_id)
        decision = await self._decisions.get_for_update(session, decision_id, companion_id)
        if decision is None or decision.status != DecisionStatus.APPROVED.value:
            return
        text = content.strip() if content else ""
        if text and message_id is not None and decision.conversation_id is not None:
            message_status = (
                MessageStatus.INTERRUPTED if final_status == DecisionStatus.CANCELLED else MessageStatus.FAILED
            )
            message = await self._conversations.record_turn_message(
                session,
                user_id,
                companion_id,
                decision.conversation_id,
                message_id=message_id,
                content=text,
                status=message_status,
            )
            if decision.result_message_id is None:
                decision.result_message_id = message.id
        decision.status = final_status.value
        decision.completed_at = None

    async def find_by_trigger_message(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        message_id: uuid.UUID,
    ) -> DialogueDecision | None:
        async with session.begin():
            await self._identity.get_owned_companion(session, user_id, companion_id)
            return await self._decisions.find_by_trigger_message(session, companion_id, message_id)

    async def suppress_unsent(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
        reason: str,
    ) -> DialogueDecision:
        if session.in_transaction():
            decision = await self._suppress_unsent(session, user_id, companion_id, decision_id, reason)
        else:
            async with session.begin():
                decision = await self._suppress_unsent(session, user_id, companion_id, decision_id, reason)
        logger.info("suppressed unsent decision %s", decision.id)
        return decision

    async def _suppress_unsent(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
        reason: str,
    ) -> DialogueDecision:
        await self._identity.get_owned_companion(session, user_id, companion_id)
        decision = await self._decisions.get_for_update(session, decision_id, companion_id)
        if decision is None:
            raise NotFoundError("决策不存在")
        if decision.status != DecisionStatus.APPROVED.value or decision.result_message_id is not None:
            raise ConflictError("决策已经完成")
        now = datetime.now(UTC)
        decision.primary_action = DialogueAction.QUIET.value
        decision.secondary_actions = []
        decision.status = DecisionStatus.COMPLETED.value
        decision.completed_at = now
        decision.validation_result = {
            **decision.validation_result,
            "should_send": False,
            "suppressed": reason,
        }
        return decision

    async def save_validated_decision(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        *,
        trigger_type: TriggerType,
        conversation_id: uuid.UUID | None,
        trigger_message_id: uuid.UUID | None,
        primary_action: DialogueAction,
        secondary_actions: list[DialogueAction],
        motivation: DecisionMotivation,
        topic: DecisionTopic,
        confidence: Decimal,
        reasoning_summary: str,
        model_proposal: dict[str, object],
        validation_result: dict[str, object],
        should_send: bool,
        decision_id: uuid.UUID | None = None,
    ) -> DialogueDecision:
        if session.in_transaction():
            decision = await self._save_validated_decision(
                session,
                user_id,
                companion_id,
                trigger_type=trigger_type,
                conversation_id=conversation_id,
                trigger_message_id=trigger_message_id,
                primary_action=primary_action,
                secondary_actions=secondary_actions,
                motivation=motivation,
                topic=topic,
                confidence=confidence,
                reasoning_summary=reasoning_summary,
                model_proposal=model_proposal,
                validation_result=validation_result,
                should_send=should_send,
                decision_id=decision_id,
            )
        else:
            async with session.begin():
                decision = await self._save_validated_decision(
                    session,
                    user_id,
                    companion_id,
                    trigger_type=trigger_type,
                    conversation_id=conversation_id,
                    trigger_message_id=trigger_message_id,
                    primary_action=primary_action,
                    secondary_actions=secondary_actions,
                    motivation=motivation,
                    topic=topic,
                    confidence=confidence,
                    reasoning_summary=reasoning_summary,
                    model_proposal=model_proposal,
                    validation_result=validation_result,
                    should_send=should_send,
                    decision_id=decision_id,
                )
        logger.info("saved validated decision %s action %s", decision.id, decision.primary_action)
        return decision

    async def _save_validated_decision(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        *,
        trigger_type: TriggerType,
        conversation_id: uuid.UUID | None,
        trigger_message_id: uuid.UUID | None,
        primary_action: DialogueAction,
        secondary_actions: list[DialogueAction],
        motivation: DecisionMotivation,
        topic: DecisionTopic,
        confidence: Decimal,
        reasoning_summary: str,
        model_proposal: dict[str, object],
        validation_result: dict[str, object],
        should_send: bool,
        decision_id: uuid.UUID | None = None,
    ) -> DialogueDecision:
        await self._identity.get_owned_companion(session, user_id, companion_id)
        state = await self._states.get_current(session, user_id, companion_id)
        if trigger_type == TriggerType.PROACTIVE and should_send:
            self._require_proactive_permission(
                RecordDecisionRequest(
                    trigger_type=trigger_type,
                    conversation_id=conversation_id,
                    primary_action=primary_action,
                    secondary_actions=secondary_actions,
                    motivation=motivation,
                    topic=topic,
                    confidence=confidence,
                    reasoning_summary=reasoning_summary,
                ),
                state.interaction,
            )
        if should_send and conversation_id is None:
            raise AppError("发送决策必须关联会话")
        if trigger_message_id is not None:
            message = await self._conversations.get_owned_message(
                session,
                user_id,
                companion_id,
                trigger_message_id,
            )
            if conversation_id is not None and message.conversation_id != conversation_id:
                raise AppError("消息不属于该会话")
        now = datetime.now(UTC)
        quiet = primary_action == DialogueAction.QUIET or not should_send
        decision = DialogueDecision(
            id=decision_id if decision_id is not None else uuid.uuid4(),
            companion_id=companion_id,
            conversation_id=conversation_id,
            trigger_message_id=trigger_message_id,
            result_message_id=None,
            trigger_type=trigger_type.value,
            primary_action=DialogueAction.QUIET.value if quiet else primary_action.value,
            secondary_actions=[] if quiet else [item.value for item in secondary_actions],
            motivation=motivation.model_dump(mode="json"),
            topic=topic.model_dump(mode="json"),
            model_proposal=model_proposal,
            validation_result={**validation_result, "should_send": not quiet},
            confidence=confidence,
            reasoning_summary=reasoning_summary,
            status=DecisionStatus.COMPLETED.value if quiet else DecisionStatus.APPROVED.value,
            created_at=now,
            completed_at=now if quiet else None,
        )
        await self._decisions.add(session, decision)
        return decision

    async def _require(
        self,
        session: AsyncSession,
        decision_id: uuid.UUID,
        companion_id: uuid.UUID,
    ) -> DialogueDecision:
        decision = await self._decisions.get_for_companion(session, decision_id, companion_id)
        if decision is None:
            raise NotFoundError("决策不存在")
        return decision

    async def _resolve_conversation(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        data: RecordDecisionRequest,
    ) -> uuid.UUID | None:
        message = None
        if data.trigger_message_id is not None:
            message = await self._conversations.get_owned_message(
                session,
                user_id,
                companion_id,
                data.trigger_message_id,
            )
        if data.conversation_id is not None:
            conversation = await self._conversations.get_owned_conversation(
                session,
                user_id,
                companion_id,
                data.conversation_id,
            )
            if message is not None and message.conversation_id != conversation.id:
                raise AppError("消息不属于该会话")
            return conversation.id
        if message is not None:
            return message.conversation_id
        return None

    def _require_send_target(self, data: RecordDecisionRequest, conversation_id: uuid.UUID | None) -> None:
        if data.primary_action != DialogueAction.QUIET and conversation_id is None:
            raise AppError("发送决策必须关联会话")

    def _require_proactive_permission(self, data: RecordDecisionRequest, interaction: dict[str, object]) -> None:
        if data.trigger_type != TriggerType.PROACTIVE:
            return
        current = InteractionState.model_validate(interaction)
        if not current.proactive_allowed or current.mode not in _PROACTIVE_MODES:
            raise AppError("当前不允许主动交流")

    async def decision_ids_for_conversation(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> list[uuid.UUID]:
        return await self._decisions.ids_for_conversation(session, companion_id, conversation_id)

    async def discard_conversation_decisions(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> None:
        await self._decisions.delete_for_conversation(session, companion_id, conversation_id)


def to_decision_response(decision: DialogueDecision) -> DecisionResponse:
    return DecisionResponse(
        id=decision.id,
        companion_id=decision.companion_id,
        conversation_id=decision.conversation_id,
        trigger_message_id=decision.trigger_message_id,
        result_message_id=decision.result_message_id,
        trigger_type=TriggerType(decision.trigger_type),
        primary_action=DialogueAction(decision.primary_action),
        secondary_actions=[DialogueAction(item) for item in decision.secondary_actions],
        motivation=decision.motivation,
        topic=decision.topic,
        confidence=decision.confidence,
        reasoning_summary=decision.reasoning_summary,
        status=DecisionStatus(decision.status),
        created_at=decision.created_at,
        completed_at=decision.completed_at,
    )
