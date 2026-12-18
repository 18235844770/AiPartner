import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from anyio import CancelScope
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import get_settings
from app.modules.conversation.domain.chat_image import IMAGE_ONLY_TEXT
from app.modules.conversation.api.schemas import CreateMessageRequest
from app.modules.conversation.domain.enums import MessageStatus, SenderType
from app.modules.conversation.repositories.models import Message
from app.modules.conversation.services.conversation_service import ConversationService
from app.modules.dialogue.api.stream_schemas import (
    MessageCompleted,
    MessageDelta,
    MessageStarted,
    TurnCompleted,
    TurnErrorBody,
    TurnFailed,
    TurnStarted,
    TurnStreamEvent,
    failure_for,
)
from app.modules.dialogue.domain.context import decision_messages, final_send, realization_messages
from app.modules.dialogue.domain.context_builder import direct_dialogue_messages, natural_realization_messages
from app.modules.dialogue.domain.direct_turn import (
    local_quiet_suggestion,
    resolve_user_turn_mode,
    synthesize_direct_suggestion,
)
from app.modules.dialogue.domain.quiet_policy import requires_response, user_requests_silence
from app.modules.dialogue.domain.turn_routing import TurnProcessingMode
from app.modules.dialogue.domain.memory_evidence import (
    bind_memory_references,
    build_memory_evidence,
    clear_unfounded_conflict,
    consistency_issues,
    fact_was_spoken,
)
from app.modules.dialogue.domain.expression_decoration import decorate_reply
from app.modules.dialogue.domain.message_burst import (
    MAX_MESSAGES,
    present_companion_message,
    split_companion_messages,
    take_completed_sentence,
)
from app.modules.dialogue.domain.speech_turn import (
    align_opening,
    intent_issues,
    rejects_current_topic,
    build_turn_shape,
    current_user_text,
    is_user_closing,
    proactive_question_count,
    natural_speech_issues,
    speech_repair_message,
)
from app.modules.dialogue.domain.enums import DecisionStatus, DialogueAction, TopicTransition, TriggerType
from app.modules.audio.domain.expression import UtteranceTone
from app.modules.dialogue.domain.outreach_hold import outreach_block
from app.modules.dialogue.domain.proactive import (
    ProactiveMessage, UnansweredOutreachState, proactive_time_block,
    speak_when_user_is_absent, unanswered_outreach_state,
)
from app.modules.dialogue.domain.proactive_topics import (
    ProactiveTopicCandidate,
    ProactiveTopicSelectionInput,
    ProactiveTopicSelectionResult,
)
from app.modules.dialogue.services.proactive_topic_reconcile import (
    build_proactive_topic_audit,
    candidates_for_prompt,
    outreach_logs_from_decisions,
    proactive_topic_transition_should_persist,
    reconcile_proactive_decision,
    resolved_selection_payload,
    working_memory_for_decision,
    working_memory_for_expression,
)
from app.modules.dialogue.services.proactive_topic_selection import (
    build_proactive_context_mode,
    mentions_rejected_topic,
    rejected_topic_labels,
    stored_rejections,
    shortlist_candidates,
    select_proactive_topic,
)
from app.modules.dialogue.domain.quiet_policy import align_user_closing, apply_quiet_gate
from app.modules.dialogue.domain.turn_state import plan_turn_state
from app.modules.dialogue.domain.suggestion import (
    FALLBACK_USER_TEXT,
    ModelDecisionSuggestion,
    ResolvedIntent,
    blocked_proactive,
    proactive_fallback,
    user_fallback,
)
from app.modules.dialogue.domain.visual import (
    TimelineEntry,
    VisualMessage,
    append_visual_messages,
    candidate_image_ids,
    plan_visual_context,
    present_recent_messages,
)
from app.modules.dialogue.repositories.models import DialogueDecision
from app.modules.dialogue.services.dialogue_service import DialogueService
from app.modules.identity.services.identity_service import IdentityService
from app.modules.infrastructure.api.schemas import CreateBackgroundTaskRequest
from app.modules.infrastructure.domain.enums import BackgroundTaskType, ModelConfigKey, ModelUsageTask
from app.modules.infrastructure.services.background_task_service import BackgroundTaskService
from app.modules.infrastructure.services.model_call_log_service import ModelCallLogService
from app.modules.model_adapter.domain.errors import ModelAdapterError, ModelOutputError
from app.modules.memory.services.context_service import MemoryContextService
from app.modules.memory.services.maintenance_schedule import MemoryMaintenanceSchedule, memory_maintenance_batch_enabled
from app.modules.memory.services.retrieval import MemoryRetrievalService
from app.modules.model_adapter.domain.messages import ChatMessage, TextCompletion
from app.modules.model_adapter.services.model_adapter import ModelCallScope
from app.modules.persona.domain.archive import AttachmentDisposition, PersonaArchive, RelationshipSelfAssertion
from app.modules.persona.services.persona_service import PersonaService
from app.modules.state.api.schemas import ApplyStateChangeRequest
from app.modules.state.domain.emotion import levels_summary
from app.modules.state.domain.enums import InteractionEnergy, InteractionMode, StateSourceType
from app.modules.state.domain.snapshots import EmotionState, InteractionState, MotivationState, RelationshipState
from app.modules.state.services.state_service import StateService
from app.modules.temporal.domain.consistency import temporal_expression_conflicts
from app.modules.temporal.services.context_builder import TemporalContext, temporal_context_payload
from app.modules.temporal.services.routine_service import TemporalRoutineService
from app.shared.exceptions.errors import AppError
from app.shared.speech_marks import strip_non_speech_marks

logger = logging.getLogger(__name__)


def _timeline_entry(message: Message) -> TimelineEntry:
    meta = message.metadata_ or {}
    has_image = meta.get("has_image") is True
    image_only = meta.get("image_only") is True or message.content == IMAGE_ONLY_TEXT
    return TimelineEntry(
        message_id=message.id,
        sequence_number=int(message.sequence_number),
        sender_type=message.sender_type,
        content=message.content,
        has_image=has_image,
        image_only=image_only and has_image,
    )


class DecisionModel(Protocol):
    async def complete_structured(
        self,
        task: ModelConfigKey,
        messages: list[ChatMessage],
        result_type: type[ModelDecisionSuggestion],
        scope: ModelCallScope,
    ) -> ModelDecisionSuggestion: ...

    async def complete_text(
        self,
        task: ModelConfigKey,
        messages: list[ChatMessage],
        scope: ModelCallScope,
        *,
        json_object: bool = False,
    ) -> TextCompletion: ...


@dataclass(frozen=True)
class TurnContext:
    mbti_type: str
    core_traits: dict[str, object]
    communication_preferences: dict[str, object]
    emotion_primary: str
    emotion_cause: str
    relationship_summary: str
    interaction_mode: str
    proactive_allowed: bool
    recent_messages: list[dict[str, str]]
    memories: list[dict[str, object]]
    immediate_facts: list[dict[str, str]]
    working_memory: dict[str, object] | None = None
    attention_topics: list[dict[str, object]] | None = None
    archive: dict[str, object] | None = None
    versions: dict[str, str] | None = None
    interaction_energy: str = "normal"
    current_local_time: str | None = None
    emotion_detail: dict[str, object] | None = None
    relationship_detail: dict[str, object] | None = None
    consecutive_quiet_turns: int = 0
    turn_kind: str = "user"
    memory_evidence: list[dict[str, object]] = field(default_factory=list)
    adopted_evidence: list[dict[str, object]] = field(default_factory=list)
    temporal: TemporalContext | None = None
    proactive_context_mode: str | None = None
    proactive_topic_candidates: list[dict[str, object]] | None = None
    proactive_topic_selection: dict[str, object] | None = None
    decision_working_memory: dict[str, object] | None = None
    proactive_topic_previous_rejected: bool = False
    proactive_topic_resolved: dict[str, object] | None = None
    expression_working_memory: dict[str, object] | None = None
    visual_messages: tuple[VisualMessage, ...] = ()
    visual_drop_count: int = 0
    recent_persona_expressions: list[str] = field(default_factory=list)

    def _presented_recent(self) -> list[dict[str, str]]:
        return present_recent_messages(self.recent_messages, self.visual_drop_count)

    def _presented_facts(self) -> list[dict[str, str]]:
        return [item for item in self.immediate_facts if item.get("content") != IMAGE_ONLY_TEXT]

    def decision_input(self, repair: bool) -> list[ChatMessage]:
        working = self.decision_working_memory if self.turn_kind == "proactive" else self.working_memory
        messages = decision_messages(
            mbti_type=self.mbti_type,
            core_traits=self.core_traits,
            communication_preferences=self.communication_preferences,
            emotion_primary=self.emotion_primary,
            emotion_cause=self.emotion_cause,
            relationship_summary=self.relationship_summary,
            interaction_mode=self.interaction_mode,
            proactive_allowed=self.proactive_allowed,
            recent_messages=self._presented_recent(),
            repair=repair,
            memories=self.memories,
            immediate_facts=self._presented_facts(),
            working_memory=working,
            attention_topics=self.attention_topics,
            archive=self.archive,
            versions=self.versions,
            interaction_energy=self.interaction_energy,
            current_local_time=self.current_local_time,
            temporal_context=temporal_context_payload(self.temporal) if self.temporal is not None else None,
            emotion_detail=self.emotion_detail,
            relationship_detail=self.relationship_detail,
            turn_kind=self.turn_kind,
            memory_evidence=self.memory_evidence,
            adopted_evidence=self.adopted_evidence,
            proactive_context_mode=self.proactive_context_mode,
            proactive_topic_candidates=self.proactive_topic_candidates,
            proactive_topic_selection=self.proactive_topic_selection,
            proactive_topic_previous_rejected=self.proactive_topic_previous_rejected,
            recent_persona_expressions=self.recent_persona_expressions,
        )
        return append_visual_messages(messages, self.visual_messages, repair=repair)

    def realization_input(self, suggestion: ModelDecisionSuggestion) -> list[ChatMessage]:
        working = self.expression_working_memory if self.turn_kind == "proactive" else self.working_memory
        messages = realization_messages(
            suggestion,
            self._presented_recent(),
            self.memories,
            self._presented_facts(),
            mbti_type=self.mbti_type,
            core_traits=self.core_traits,
            communication_preferences=self.communication_preferences,
            emotion_primary=self.emotion_primary,
            emotion_cause=self.emotion_cause,
            relationship_summary=self.relationship_summary,
            interaction_mode=self.interaction_mode,
            proactive_allowed=self.proactive_allowed,
            working_memory=working,
            archive=self.archive,
            versions=self.versions,
            interaction_energy=self.interaction_energy,
            current_local_time=self.current_local_time,
            temporal_context=temporal_context_payload(self.temporal) if self.temporal is not None else None,
            emotion_detail=self.emotion_detail,
            relationship_detail=self.relationship_detail,
            turn_kind=self.turn_kind,
            memory_evidence=self.memory_evidence,
            adopted_evidence=self.adopted_evidence,
            proactive_topic_resolved=self.proactive_topic_resolved,
            proactive_context_mode=self.proactive_context_mode,
        )
        messages = natural_realization_messages(messages, has_visual=bool(self.visual_messages))
        return append_visual_messages(messages, self.visual_messages, repair=False)

    def direct_input(self) -> list[ChatMessage]:
        messages = direct_dialogue_messages(
            mbti_type=self.mbti_type,
            core_traits=self.core_traits,
            communication_preferences=self.communication_preferences,
            emotion_primary=self.emotion_primary,
            emotion_cause=self.emotion_cause,
            relationship_summary=self.relationship_summary,
            interaction_mode=self.interaction_mode,
            proactive_allowed=self.proactive_allowed,
            recent_messages=self._presented_recent(),
            memories=self.memories,
            immediate_facts=self._presented_facts(),
            working_memory=self.working_memory,
            archive=self.archive,
            versions=self.versions,
            interaction_energy=self.interaction_energy,
            current_local_time=self.current_local_time,
            temporal_context=temporal_context_payload(self.temporal) if self.temporal is not None else None,
            emotion_detail=self.emotion_detail,
            relationship_detail=self.relationship_detail,
            memory_evidence=self.memory_evidence,
            adopted_evidence=self.adopted_evidence,
            has_visual=bool(self.visual_messages),
        )
        return append_visual_messages(messages, self.visual_messages, repair=False)


@dataclass(frozen=True)
class _ProactiveTopicBundle:
    context: TurnContext
    selection_input: ProactiveTopicSelectionInput
    candidates: list[ProactiveTopicCandidate]
    selection: ProactiveTopicSelectionResult
    outreach_state: UnansweredOutreachState


class DialogueTurnService:
    def __init__(
        self,
        dialogue: DialogueService | None = None,
        conversations: ConversationService | None = None,
        personas: PersonaService | None = None,
        states: StateService | None = None,
        adapter: DecisionModel | None = None,
        tasks: BackgroundTaskService | None = None,
        retrieval: MemoryRetrievalService | None = None,
        contexts: MemoryContextService | None = None,
        logs: ModelCallLogService | None = None,
        temporal: TemporalRoutineService | None = None,
    ) -> None:
        self._dialogue = dialogue or DialogueService()
        self._conversations = conversations or ConversationService()
        self._personas = personas or PersonaService()
        self._states = states or StateService()
        self._adapter = adapter if adapter is not None else _default_adapter()
        self._tasks = tasks or BackgroundTaskService()
        self._retrieval = retrieval or MemoryRetrievalService()
        self._contexts = contexts or MemoryContextService()
        self._logs = logs or ModelCallLogService()
        self._temporal = temporal or TemporalRoutineService()

    async def iter_user_turn(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        content: str,
        client_message_id: uuid.UUID | None = None,
        *,
        managed_decision_id: uuid.UUID | None = None,
        public_turn_id: uuid.UUID | None = None,
    ) -> AsyncGenerator[TurnStreamEvent, None]:
        turn_id = managed_decision_id or uuid.uuid4()
        trace_id = uuid.uuid4()
        sequence = _Sequence()
        delivery = _ReplyDelivery(first_message_id=uuid.uuid4())
        partial: _PartialRealization | None = None
        decision_id: uuid.UUID | None = None
        settled = False

        async def abandon(status: DecisionStatus) -> None:
            nonlocal settled
            if settled or decision_id is None:
                return
            await self._dialogue.close_unfinished(
                session,
                user_id,
                companion_id,
                decision_id,
                final_status=status,
                message_id=delivery.first_message_id if partial else None,
                content=partial.text if partial else None,
            )
            settled = True

        try:
            async with session.begin():
                appended = await self._conversations.append_message(
                    session,
                    user_id,
                    companion_id,
                    conversation_id,
                    CreateMessageRequest(
                        sender_type=SenderType.USER,
                        content=content,
                        client_message_id=client_message_id,
                    ),
                )
                await self._schedule_user_memory_processing(
                    session,
                    user_id,
                    companion_id,
                    conversation_id,
                    appended.message.id,
                )
            if not appended.created:
                if managed_decision_id is None:
                    existing = await self._dialogue.find_by_trigger_message(
                        session, user_id, companion_id, appended.message.id,
                    )
                else:
                    existing = await self._dialogue.find_owned_decision(
                        session, user_id, companion_id, managed_decision_id,
                    )
                if existing is not None:
                    settled = True
                    async for event in self._replay_turn(session, user_id, companion_id, conversation_id, existing):
                        yield event
                    return
            yield TurnStarted(turn_id=turn_id, conversation_id=conversation_id, sequence=sequence.next())
            if managed_decision_id and not rejects_current_topic(content):
                thread = await self._conversations.get_owned_conversation(
                    session, user_id, companion_id, conversation_id,
                )
                # The newest turn sees the preceding user messages in its timeline.
                if thread.next_sequence_number > appended.message.sequence_number + 1:
                    yield TurnCompleted(turn_id=turn_id, outcome="quiet", sequence=sequence.next())
                    return
            context_options = {"through_user_sequence": appended.message.sequence_number} if managed_decision_id else {}
            context = await self._context(session, user_id, companion_id, conversation_id, content, **context_options)
            scope = ModelCallScope(
                trace_id=trace_id,
                user_id=user_id,
                companion_id=companion_id,
                conversation_id=conversation_id,
                context_versions=context.versions or {},
            )
            turn_mode = resolve_user_turn_mode(
                content,
                memory_evidence=context.memory_evidence,
                interaction_mode=context.interaction_mode,
                relationship_detail=context.relationship_detail,
                emotion_detail=context.emotion_detail,
            )
            use_direct = turn_mode == TurnProcessingMode.DIRECT
            direct_messages: list[ChatMessage] | None = None
            if use_direct and user_requests_silence(content) and not requires_response(content):
                suggestion = local_quiet_suggestion(content)
                validation = {
                    "accepted": True,
                    "fallback": False,
                    "source": "direct_local",
                    "dialogue_mode": "direct",
                }
            elif use_direct:
                suggestion = synthesize_direct_suggestion(content)
                validation = {
                    "accepted": True,
                    "fallback": False,
                    "source": "direct",
                    "dialogue_mode": "direct",
                }
                direct_messages = context.direct_input()
            else:
                suggestion, validation = await self._choose(
                    context,
                    scope.model_copy(update={"usage_task": ModelUsageTask.CONVERSATION_DECISION}),
                    user_fallback,
                )
            if managed_decision_id is not None and validation.get("fallback"):
                yield TurnFailed(
                    turn_id=turn_id, sequence=sequence.next(),
                    error=TurnErrorBody(code="MODEL_REQUEST_FAILED", message="模型服务暂时不可用", retryable=True),
                )
                return
            planned = suggestion
            suggestion, gate = apply_quiet_gate(
                suggestion,
                user_message=content,
                consecutive_quiet=context.consecutive_quiet_turns,
                user_triggered=True,
            )
            suggestion, aligned = align_user_closing(suggestion, content)
            suggestion, intent_audit = _align_resolved_intent(planned, suggestion)
            validation = {**validation, **gate, **aligned, **intent_audit}
            action, should_send = final_send(suggestion)
            decision = await self._save(
                session,
                user_id,
                companion_id,
                TriggerType.USER_MESSAGE,
                conversation_id,
                appended.message.id,
                suggestion,
                action,
                should_send,
                validation,
                decision_id=turn_id,
            )
            if decision.id != turn_id:
                # Another stream owns delivery. Never finalize or re-send its bubbles.
                yield TurnCompleted(turn_id=turn_id, outcome="quiet", sequence=sequence.next())
                return
            decision_id = decision.id
            await self._link_calls(trace_id, decision.id)
            await self._contexts.record_topic_transition(
                session,
                user_id,
                companion_id,
                conversation_id,
                suggestion.topic.transition.value if suggestion.topic.transition is not None else None,
                suggestion.topic.topic_id,
                user_spoke=True,
                rejected=bool(suggestion.topic.rejected),
                permanent=bool(suggestion.topic.rejected) and any(
                    mark in content for mark in ("以后", "永远", "再也", "别再提", "不要再提", "不要在提")
                ),
            )
            if not should_send:
                await self._schedule_turn_memory_summary(
                    session,
                    user_id,
                    companion_id,
                    conversation_id,
                    appended.message.id,
                )
                await self._schedule_state_maintenance(
                    session,
                    user_id,
                    companion_id,
                    conversation_id,
                    appended.message.id,
                )
                await self._record_executed_state(
                    session,
                    user_id,
                    companion_id,
                    conversation_id,
                    decision.id,
                    appended.message.id,
                    suggestion,
                    action,
                    should_send,
                    validation,
                    user_spoke=True,
                    user_message=content,
                )
                settled = True
                yield TurnCompleted(turn_id=turn_id, outcome="quiet", sequence=sequence.next())
                return
            delivery.expected_sequence = appended.message.sequence_number + 1
            response_scope = _scope_for(
                scope.model_copy(
                    update={
                        "usage_task": ModelUsageTask.CONVERSATION_RESPONSE,
                        "context_versions": {
                            **(scope.context_versions or {}),
                            "dialogue_mode": "direct" if use_direct else "deep",
                        },
                    },
                ),
                decision.id,
            )
            if use_direct and direct_messages is not None:
                bubbles = self._direct_realize_bubbles(direct_messages, context, content, response_scope)
            else:
                bubbles = self._realize_bubbles(
                    suggestion,
                    context,
                    response_scope,
                    user_triggered=True,
                    decision_fallback=bool(validation.get("fallback")),
                    strict_model=managed_decision_id is not None,
                )
            delivery_options = {"public_turn_id": public_turn_id} if public_turn_id is not None else {}
            async with aclosing(self._deliver_reply(
                session, user_id, companion_id, turn_id, sequence, delivery, bubbles,
                suggestion=suggestion, **delivery_options,
                rejected_topics=tuple(
                    label for label in stored_rejections(context.working_memory or {})
                    if not mentions_rejected_topic(content, (label,))
                ),
            )) as events:
                async for event in events:
                    yield event
            if delivery.last_sent_at is None:
                if delivery.blocked_reason:
                    await self._dialogue.suppress_unsent(
                        session, user_id, companion_id, decision.id, delivery.blocked_reason,
                    )
                    settled = True
                    yield TurnCompleted(turn_id=turn_id, outcome="quiet", sequence=sequence.next())
                    return
                raise ModelOutputError("empty realization")
            await self._dialogue.finish_sent_turn(session, user_id, companion_id, decision.id)
            settled = True
            await self._schedule_turn_memory_summary(
                session,
                user_id,
                companion_id,
                conversation_id,
                appended.message.id,
            )
            await self._schedule_state_maintenance(
                session,
                user_id,
                companion_id,
                conversation_id,
                appended.message.id,
            )
            await self._record_executed_state(
                session,
                user_id,
                companion_id,
                conversation_id,
                decision.id,
                appended.message.id,
                suggestion,
                action,
                should_send,
                validation,
                user_spoke=True,
                user_message=content,
            )
            yield TurnCompleted(turn_id=turn_id, outcome="replied", sequence=sequence.next())
        except _PartialRealization as exc:
            partial = exc
            await abandon(DecisionStatus.FAILED)
            for event in sequence.message_events(turn_id, delivery.first_message_id, exc.text, completed=False):
                yield event
            logger.info("realization failed for decision %s trace_id=%s", decision_id, trace_id)
            yield TurnFailed(turn_id=turn_id, error=failure_for(exc.cause), sequence=sequence.next())
        except (asyncio.CancelledError, GeneratorExit):
            with CancelScope(shield=True):
                await abandon(DecisionStatus.CANCELLED)
            raise
        except Exception as exc:
            if managed_decision_id is None:
                logger.exception("user turn failed trace_id=%s", trace_id)
            else:
                logger.warning("account turn failed trace_id=%s (%s)", trace_id, type(exc).__name__)
            await abandon(DecisionStatus.FAILED)
            if delivery.last_sent_at is not None:
                yield TurnCompleted(turn_id=turn_id, outcome="replied", sequence=sequence.next())
                return
            if sequence.value == 0:
                raise
            yield TurnFailed(turn_id=turn_id, error=failure_for(exc), sequence=sequence.next())

    async def _replay_turn(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        decision: DialogueDecision,
    ) -> AsyncIterator[TurnStreamEvent]:
        sequence = _Sequence()
        yield TurnStarted(turn_id=decision.id, conversation_id=conversation_id, sequence=sequence.next())
        if decision.status != DecisionStatus.COMPLETED.value:
            yield TurnFailed(
                turn_id=decision.id,
                error=TurnErrorBody(code="DECISION_FAILED", message="这次交流没有完成", retryable=False),
                sequence=sequence.next(),
            )
            return
        if decision.primary_action == DialogueAction.QUIET.value or decision.result_message_id is None:
            yield TurnCompleted(turn_id=decision.id, outcome="quiet", sequence=sequence.next())
            return
        messages = await self._sent_burst(
            session,
            user_id,
            companion_id,
            conversation_id,
            decision,
        )
        for message in messages:
            for event in sequence.message_events(decision.id, message.id, message.content):
                yield event
        yield TurnCompleted(turn_id=decision.id, outcome="replied", sequence=sequence.next())

    async def _sent_burst(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        decision: DialogueDecision,
    ) -> list[Message]:
        if decision.result_message_id is None:
            return []
        anchor = await self._conversations.get_owned_message(
            session,
            user_id,
            companion_id,
            decision.result_message_id,
        )
        listed = await self._conversations.list_messages(session, user_id, companion_id, conversation_id)
        group = str(decision.id)
        grouped = [
            item
            for item in listed
            if str((item.metadata_ or {}).get("delivery_group") or "") == group
        ]
        return grouped or [anchor]

    async def _deliver_reply(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        turn_id: uuid.UUID,
        sequence: "_Sequence",
        delivery: "_ReplyDelivery",
        bubbles: AsyncGenerator[str, None],
        *,
        suggestion: ModelDecisionSuggestion | None = None,
        public_turn_id: uuid.UUID | None = None,
        rejected_topics: tuple[str, ...] = (),
    ) -> AsyncGenerator[TurnStreamEvent, None]:
        loop = asyncio.get_running_loop()
        async with aclosing(bubbles):
            async for bubble in bubbles:
                if rejected_topics and mentions_rejected_topic(bubble, rejected_topics):
                    delivery.blocked_reason = "rejected_topic"
                    break
                if delivery.last_sent_at is None:
                    message_id = delivery.first_message_id
                else:
                    remaining = _MIN_MESSAGE_GAP_SECONDS - (loop.time() - delivery.last_sent_at)
                    if remaining > 0:
                        await asyncio.sleep(remaining)
                    message_id = uuid.uuid4()
                options = {"public_turn_id": public_turn_id} if public_turn_id is not None else {}
                if delivery.expected_sequence is not None:
                    options["expected_sequence"] = delivery.expected_sequence
                if suggestion is not None and suggestion.resolved_intent is not None:
                    tone = suggestion.resolved_intent.utterance_tone
                    if tone == UtteranceTone.NEUTRAL and proactive_question_count(bubble):
                        tone = UtteranceTone.CURIOUS
                    options["utterance_tone"] = tone
                sent = await self._dialogue.record_sent_message(
                    session, user_id, companion_id, turn_id, message_id=message_id, content=bubble, **options,
                )
                if not sent:
                    delivery.blocked_reason = "conversation_advanced"
                    break
                if delivery.expected_sequence is not None:
                    delivery.expected_sequence += 1
                delivery.last_sent_at = loop.time()
                for event in sequence.message_events(turn_id, message_id, bubble):
                    yield event

    async def _direct_realize_bubbles(
        self,
        messages: list[ChatMessage],
        context: TurnContext,
        user_text: str,
        scope: ModelCallScope,
    ) -> AsyncGenerator[str, None]:
        del user_text
        user_line = current_user_text(context.immediate_facts, context.recent_messages)

        def decorate(text: str) -> str:
            return decorate_reply(
                text,
                mbti_type=context.mbti_type,
                emotion=context.emotion_primary,
                action=DialogueAction.RESPOND.value,
                user_text=user_line,
                recent_messages=context.recent_messages,
                fact_correct=False,
                strong=False,
            )

        pending = ""
        sent: list[str] = []
        can_split = getattr(self._adapter, "stream_text", None) is not None and not is_user_closing(user_line)
        try:
            async with aclosing(self._stream_realization(messages, scope)) as stream:
                async for piece in stream:
                    pending += piece
                    while can_split and len(sent) < MAX_MESSAGES - 1:
                        segment = take_completed_sentence(pending)
                        if segment is None:
                            break
                        sentence, rest = segment
                        spoken = decorate(sentence) if not sent else strip_non_speech_marks(sentence)
                        bubble = present_companion_message(spoken)
                        if not bubble:
                            break
                        sent.append(sentence)
                        pending = rest
                        yield bubble
        except ModelAdapterError as exc:
            if pending.strip() and not sent:
                raise _PartialRealization(pending.strip(), exc) from exc
            yield present_companion_message(FALLBACK_USER_TEXT)
            return
        if not pending.strip():
            if sent:
                self._log_memory_consistency("".join(sent), context)
            return
        text = pending.strip()
        self._log_memory_consistency("".join(sent) + text, context)
        if sent:
            remainder = decorate(text)
            if remainder:
                yield present_companion_message(remainder)
            return
        for bubble in split_companion_messages(decorate(text)):
            yield bubble

    async def _realize_bubbles(
        self,
        suggestion: ModelDecisionSuggestion,
        context: TurnContext,
        scope: ModelCallScope,
        *,
        user_triggered: bool = False,
        decision_fallback: bool = False,
        strict_model: bool = False,
    ) -> AsyncGenerator[str, None]:
        if decision_fallback:
            yield present_companion_message(FALLBACK_USER_TEXT)
            return
        messages = context.realization_input(suggestion)
        proactive = context.turn_kind == "proactive"
        user_text = "" if proactive else current_user_text(context.immediate_facts, context.recent_messages)
        action = suggestion.primary_action.value
        shape = build_turn_shape(action, user_text)
        ownership = (
            suggestion.emotional_motivation.ownership.value if suggestion.emotional_motivation is not None else None
        )

        intent = suggestion.resolved_intent
        goal = f"{intent.communicative_goal} {intent.content_focus}" if intent else ""

        def check(text: str) -> list[str]:
            issues = natural_speech_issues(text, user_text, emotion_ownership=ownership)
            if not proactive and intent:
                issues.extend(intent_issues(
                    text, goal, require_question=action == DialogueAction.ASK.value and shape.max_questions > 0,
                ))
            if proactive and proactive_question_count(text) > shape.max_questions:
                issues.append("遵守主动消息的问句上限，省略问号的问句也计入")
            if context.temporal is not None:
                issues.extend(temporal_expression_conflicts(text, context.temporal))
            return issues

        def decorate(text: str) -> str:
            return decorate_reply(
                text,
                mbti_type=context.mbti_type,
                emotion=context.emotion_primary,
                action=action,
                user_text=user_text,
                recent_messages=context.recent_messages,
                fact_correct=suggestion.fact_check.should_correct,
                strong=_emotion_is_strong(context.emotion_detail, context.emotion_primary, suggestion),
            )

        sent: list[str] = []
        pending = ""
        early_message_limit = MAX_MESSAGES - 1
        can_split = (
            getattr(self._adapter, "stream_text", None) is not None
            and not proactive
            and not is_user_closing(user_text)
        )
        try:
            async with aclosing(self._stream_realization(messages, scope)) as stream:
                async for piece in stream:
                    pending += piece
                    while can_split and len(sent) < early_message_limit:
                        segment = take_completed_sentence(pending)
                        if segment is None:
                            break
                        sentence, rest = segment
                        if check("".join(sent) + sentence) or (
                            not sent and align_opening(sentence, user_text, goal) != sentence
                        ):
                            can_split = False
                            break
                        spoken = decorate(sentence) if not sent else strip_non_speech_marks(sentence)
                        bubble = present_companion_message(spoken)
                        if not bubble:
                            break
                        sent.append(sentence)
                        pending = rest
                        yield bubble
        except ModelAdapterError as exc:
            if pending.strip() and not sent:
                raise _PartialRealization(pending.strip(), exc) from exc
            if sent or not user_triggered or strict_model:
                raise
            yield present_companion_message(FALLBACK_USER_TEXT)
            return

        if not pending.strip():
            if sent:
                self._log_memory_consistency("".join(sent), context)
            return
        prefix = "".join(sent)
        text = pending.strip()
        if not proactive and not sent:
            text = align_opening(text, user_text, goal) or text
        issues = check(prefix + text)
        if issues:
            logger.info("speech rewrite issues=%s", issues)
            repair = speech_repair_message(issues, sent_prefix=prefix)
            repaired = [
                *messages,
                ChatMessage(role="assistant", content=prefix + pending),
                ChatMessage(role="user", content=repair),
            ]
            try:
                async with aclosing(self._stream_realization(repaired, scope)) as stream:
                    second = "".join([piece async for piece in stream]).strip()
            except ModelAdapterError:
                logger.info("speech rewrite failed")
                second = ""
            if sent and (not second or check(prefix + second)):
                raise ModelOutputError("reply continuation did not pass speech checks")
            if second:
                text = second if proactive or sent else (align_opening(second, user_text, goal) or second)
                again = check(prefix + text)
                if again:
                    logger.info("speech turn kept after rewrite issues=%s", again)
        if proactive and proactive_question_count(text) > shape.max_questions:
            return
        self._log_memory_consistency(prefix + text, context)
        if suggestion.resolved_intent is not None and action == DialogueAction.ASK.value:
            if not proactive_question_count(prefix + text):
                logger.info("expression_alignment issue=missing_question decision_id=%s", scope.decision_id)

        if sent:
            remaining = present_companion_message(strip_non_speech_marks(text))
            if remaining:
                yield remaining
        else:
            for bubble in split_companion_messages(decorate(text)):
                yield bubble

    def _log_memory_consistency(self, reply: str, context: TurnContext) -> None:
        notes = consistency_issues(reply, [*context.memory_evidence, *context.adopted_evidence])
        if notes:
            logger.info("memory consistency issues=%s", notes)

    async def _stream_realization(
        self, messages: list[ChatMessage], scope: ModelCallScope,
    ) -> AsyncGenerator[str, None]:
        stream_text = getattr(self._adapter, "stream_text", None)
        if stream_text is not None:
            async with aclosing(stream_text(ModelConfigKey.CONVERSATION, messages, scope)) as stream:
                async for piece in stream:
                    if piece:
                        yield piece
        else:
            completion = await self._adapter.complete_text(ModelConfigKey.CONVERSATION, messages, scope)
            yield completion.content

    async def _schedule_user_memory_processing(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message_id: uuid.UUID,
    ) -> None:
        if memory_maintenance_batch_enabled():
            await MemoryMaintenanceSchedule().mark_pending(
                session,
                user_id=user_id,
                companion_id=companion_id,
                conversation_id=conversation_id,
                message_id=message_id,
            )
            return
        await self._schedule_memory_extract(session, user_id, companion_id, conversation_id, message_id)

    async def _schedule_turn_memory_summary(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message_id: uuid.UUID,
    ) -> None:
        if memory_maintenance_batch_enabled():
            await MemoryMaintenanceSchedule().mark_pending(
                session,
                user_id=user_id,
                companion_id=companion_id,
                conversation_id=conversation_id,
                message_id=message_id,
            )
            return
        await self._schedule_memory_summary(session, user_id, companion_id, conversation_id, message_id)

    async def _schedule_memory_extract(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message_id: uuid.UUID,
    ) -> None:
        await self._tasks.create(
            session,
            CreateBackgroundTaskRequest(
                user_id=user_id,
                companion_id=companion_id,
                task_type=BackgroundTaskType.MEMORY_EXTRACT,
                task_key=f"memory-extract:{message_id}",
                queue_name="memory",
                payload={
                    "user_id": str(user_id),
                    "message_id": str(message_id),
                    "conversation_id": str(conversation_id),
                },
                max_retries=2,
                scheduled_at=datetime.now(UTC),
            ),
        )

    async def _schedule_memory_summary(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message_id: uuid.UUID,
    ) -> None:
        await self._tasks.create(
            session,
            CreateBackgroundTaskRequest(
                user_id=user_id,
                companion_id=companion_id,
                task_type=BackgroundTaskType.MEMORY_SUMMARIZE,
                task_key=f"memory-summarize:{message_id}",
                queue_name="memory",
                payload={
                    "user_id": str(user_id),
                    "message_id": str(message_id),
                    "conversation_id": str(conversation_id),
                },
                max_retries=2,
                scheduled_at=datetime.now(UTC),
            ),
        )

    async def _schedule_state_maintenance(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message_id: uuid.UUID,
    ) -> None:
        await self._tasks.create(
            session,
            CreateBackgroundTaskRequest(
                user_id=user_id,
                companion_id=companion_id,
                task_type=BackgroundTaskType.STATE_MAINTENANCE,
                task_key=f"state-maintenance:{message_id}",
                queue_name="state",
                payload={
                    "user_id": str(user_id),
                    "message_id": str(message_id),
                    "conversation_id": str(conversation_id),
                },
                max_retries=2,
                scheduled_at=datetime.now(UTC),
            ),
        )

    async def iter_proactive_turn(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        *,
        managed_decision_id: uuid.UUID | None = None,
        now: datetime | None = None,
    ) -> AsyncGenerator[TurnStreamEvent, None]:
        turn_id = managed_decision_id or uuid.uuid4()
        trace_id = uuid.uuid4()
        sequence = _Sequence()
        delivery = _ReplyDelivery(first_message_id=uuid.uuid4())
        partial: _PartialRealization | None = None
        decision_id: uuid.UUID | None = None
        settled = False

        async def abandon(status: DecisionStatus) -> None:
            nonlocal settled
            if settled or decision_id is None:
                return
            await self._dialogue.close_unfinished(
                session,
                user_id,
                companion_id,
                decision_id,
                final_status=status,
                message_id=delivery.first_message_id if partial else None,
                content=partial.text if partial else None,
            )
            settled = True

        try:
            if managed_decision_id is not None and conversation_id is not None:
                existing = await self._dialogue.find_owned_decision(
                    session, user_id, companion_id, managed_decision_id,
                )
                if existing is not None:
                    async for event in self._replay_turn(session, user_id, companion_id, conversation_id, existing):
                        yield event
                    return
            state = await self._states.get_current(session, user_id, companion_id)
            interaction = InteractionState.model_validate(state.interaction)
            yield TurnStarted(turn_id=turn_id, conversation_id=conversation_id, sequence=sequence.next())
            blocked = outreach_block(interaction, now or datetime.now(UTC))
            if blocked is None and (
                not interaction.proactive_allowed
                or interaction.mode not in _PROACTIVE_MODES
                or interaction.energy == InteractionEnergy.QUIET
            ):
                blocked = "proactive_not_allowed"
            if blocked is None:
                user = await IdentityService().get_user(session, user_id)
                emotion = EmotionState.model_validate(state.emotion)
                blocked = proactive_time_block(now or datetime.now(UTC), user.timezone, emotion.primary)
            if blocked is not None:
                suggestion = blocked_proactive()
                decision = await self._save(
                    session,
                    user_id,
                    companion_id,
                    TriggerType.PROACTIVE,
                    conversation_id,
                    None,
                    suggestion,
                    DialogueAction.QUIET,
                    False,
                    {"accepted": True, "blocked": blocked},
                    proposal={},
                    decision_id=turn_id,
                )
                decision_id = decision.id
                settled = True
                yield TurnCompleted(turn_id=turn_id, outcome="quiet", sequence=sequence.next())
                return
            context_options = {"through_user_sequence": 2**63 - 1} if managed_decision_id is not None else {}
            context, timeline_messages = await self._context(
                session,
                user_id,
                companion_id,
                conversation_id,
                turn_kind="proactive",
                with_timeline=True,
                now=now,
                **context_options,
            )
            delivery.expected_sequence = timeline_messages[-1].sequence_number + 1 if timeline_messages else 1
            proactive_bundle = await self._prepare_proactive_topics(
                session,
                user_id,
                companion_id,
                conversation_id,
                context,
                timeline_messages,
            )
            context = proactive_bundle.context
            outreach_state = proactive_bundle.outreach_state
            if outreach_state == UnansweredOutreachState.AWAITING_REPLY:
                decision = await self._save(
                    session, user_id, companion_id, TriggerType.PROACTIVE, conversation_id, None,
                    blocked_proactive(), DialogueAction.QUIET, False,
                    {"accepted": True, "blocked": "unanswered_outreach", "outreach_state": outreach_state.value},
                    proposal={}, decision_id=turn_id,
                )
                decision_id = decision.id
                settled = True
                yield TurnCompleted(turn_id=turn_id, outcome="quiet", sequence=sequence.next())
                return
            scope = ModelCallScope(
                trace_id=trace_id,
                user_id=user_id,
                companion_id=companion_id,
                conversation_id=conversation_id,
                context_versions=context.versions or {},
            )
            suggestion, validation = await self._choose(
                context,
                scope.model_copy(update={"usage_task": ModelUsageTask.PROACTIVE_DECISION}),
                proactive_fallback,
            )
            planned = suggestion
            resolved_selection = proactive_bundle.selection
            reconcile_patches: dict[str, object] = {}
            if validation.get("accepted") and not validation.get("fallback"):
                suggestion, resolved_selection, reconcile_patches = reconcile_proactive_decision(
                    suggestion,
                    proactive_bundle.selection,
                    proactive_bundle.candidates,
                    proactive_bundle.selection_input,
                )
            validation = {
                **validation,
                "outreach_state": outreach_state.value,
                "proactive_topic_audit": build_proactive_topic_audit(
                    resolved=resolved_selection,
                    candidates=proactive_bundle.candidates,
                    reconcile_patches=reconcile_patches,
                ),
            }
            if validation.get("accepted") and not validation.get("fallback"):
                suggestion, gate = speak_when_user_is_absent(suggestion)
                validation = {**validation, **gate}
            suggestion, intent_audit = _align_resolved_intent(
                planned, suggestion,
                accepted_candidate=bool(reconcile_patches.get("model_candidate_accepted")),
                resolved_topic_label=resolved_selection.topic,
            )
            validation.update(intent_audit)
            context = replace(
                context,
                proactive_topic_resolved=resolved_selection_payload(resolved_selection),
            )
            action, should_send = final_send(suggestion)
            if should_send and conversation_id is None:
                action = DialogueAction.QUIET
                should_send = False
                validation = {**validation, "should_send": False, "blocked": "missing_conversation"}
            decision = await self._save(
                session,
                user_id,
                companion_id,
                TriggerType.PROACTIVE,
                conversation_id,
                None,
                suggestion,
                action,
                should_send,
                validation,
                decision_id=turn_id,
            )
            decision_id = decision.id
            await self._link_calls(trace_id, decision.id)
            if not should_send:
                await self._record_executed_state(
                    session,
                    user_id,
                    companion_id,
                    conversation_id,
                    decision.id,
                    None,
                    suggestion,
                    action,
                    should_send,
                    validation,
                    user_spoke=False,
                )
                settled = True
                yield TurnCompleted(turn_id=turn_id, outcome="quiet", sequence=sequence.next())
                return
            bubbles = self._realize_bubbles(
                suggestion,
                context,
                _scope_for(
                    scope.model_copy(update={"usage_task": ModelUsageTask.PROACTIVE_RESPONSE}),
                    decision.id,
                ),
            )
            unsent_reason = "empty_realization"
            try:
                async with aclosing(self._deliver_reply(
                    session, user_id, companion_id, turn_id, sequence, delivery, bubbles,
                    suggestion=suggestion,
                    rejected_topics=rejected_topic_labels(proactive_bundle.selection_input),
                )) as events:
                    async for event in events:
                        yield event
            except ModelAdapterError:
                if delivery.last_sent_at is not None:
                    raise
                unsent_reason = "realization_failed"
            if delivery.last_sent_at is None:
                await self._dialogue.suppress_unsent(
                    session, user_id, companion_id, decision.id, delivery.blocked_reason or unsent_reason,
                )
                settled = True
                yield TurnCompleted(turn_id=turn_id, outcome="quiet", sequence=sequence.next())
                return
            await self._dialogue.finish_sent_turn(session, user_id, companion_id, decision.id)
            settled = True
            message_id = delivery.first_message_id
            if (
                conversation_id is not None
                and proactive_topic_transition_should_persist(suggestion, resolved_selection)
            ):
                transition = resolved_selection.topic_transition or suggestion.topic.transition
                topic_id = resolved_selection.selected_topic_id or suggestion.topic.topic_id
                if (
                    topic_id is None
                    and resolved_selection.topic
                    and resolved_selection.previous_topic_rejected
                    and transition == TopicTransition.NEW_TOPIC
                ):
                    topic_id = resolved_selection.topic[:64]
                await self._contexts.record_topic_transition(
                    session,
                    user_id,
                    companion_id,
                    conversation_id,
                    transition.value if transition is not None else None,
                    topic_id,
                    topic_title=resolved_selection.topic,
                )
            if conversation_id is not None:
                await self._schedule_turn_memory_summary(
                    session,
                    user_id,
                    companion_id,
                    conversation_id,
                    message_id,
                )
                await self._schedule_state_maintenance(
                    session,
                    user_id,
                    companion_id,
                    conversation_id,
                    message_id,
                )
            await self._record_executed_state(
                session,
                user_id,
                companion_id,
                conversation_id,
                decision.id,
                message_id,
                suggestion,
                action,
                should_send,
                validation,
                user_spoke=False,
            )
            yield TurnCompleted(turn_id=turn_id, outcome="replied", sequence=sequence.next())
        except _PartialRealization as exc:
            partial = exc
            await abandon(DecisionStatus.FAILED)
            for event in sequence.message_events(turn_id, delivery.first_message_id, exc.text, completed=False):
                yield event
            logger.info("realization failed for decision %s trace_id=%s", decision_id, trace_id)
            yield TurnFailed(turn_id=turn_id, error=failure_for(exc.cause), sequence=sequence.next())
        except (asyncio.CancelledError, GeneratorExit):
            with CancelScope(shield=True):
                await abandon(DecisionStatus.CANCELLED)
            raise
        except Exception as exc:
            logger.exception("proactive turn failed trace_id=%s", trace_id)
            await abandon(DecisionStatus.FAILED)
            if sequence.value == 0:
                raise
            yield TurnFailed(turn_id=turn_id, error=failure_for(exc), sequence=sequence.next())

    async def _context(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        current_message: str | None = None,
        turn_kind: str = "user",
        through_user_sequence: int | None = None,
        *,
        with_timeline: bool = False,
        now: datetime | None = None,
    ) -> TurnContext | tuple[TurnContext, list[Message]]:
        _profile, version = await self._personas.get_current(session, user_id, companion_id)
        core_traits = dict(version.core_traits)
        if through_user_sequence is not None:
            companion = await IdentityService().get_owned_companion(session, user_id, companion_id)
            core_traits["companion_name"] = companion.name
        state = await self._states.get_current(session, user_id, companion_id)
        emotion = EmotionState.model_validate(state.emotion)
        relationship = RelationshipState.model_validate(state.relationship)
        interaction = InteractionState.model_validate(state.interaction)
        recent: list[dict[str, str]] = []
        timeline_messages: list[Message] = []
        if conversation_id is not None:
            if through_user_sequence is None:
                timeline_messages = await self._conversations.list_messages(session, user_id, companion_id, conversation_id)
            else:
                timeline_messages = await self._conversations.list_turn_context(
                    session, user_id, companion_id, conversation_id, through_user_sequence,
                )
            recent = [
                {
                    "sender_type": item.sender_type,
                    "content": item.content,
                    "created_at": item.created_at.isoformat(),
                }
                for item in timeline_messages
                if turn_kind != "proactive"
                or item.status in {MessageStatus.RECORDED.value, MessageStatus.COMPLETED.value}
            ]
        current = (current_message or "").strip()
        spoken_current = "" if current == IMAGE_ONLY_TEXT else current
        immediate = [{"content": spoken_current, "source": "current_message"}] if spoken_current else []
        memories = await self._retrieval.retrieve(
            session,
            user_id,
            companion_id,
            spoken_current,
            context_texts=[item["content"] for item in recent[-6:] if item["content"] != IMAGE_ONLY_TEXT],
        )
        spoken = "\n".join(item["content"] for item in recent if item["sender_type"] == "companion")
        pool = await self._retrieval.recallable_contexts(session, user_id, companion_id)
        spoken_rows = [item for item in pool if fact_was_spoken(str(item["content"]), spoken)]
        combined = build_memory_evidence([*memories, *spoken_rows])
        current_ids = {str(item.get("memory_id") or "") for item in memories}
        evidence = [item for item in combined if str(item["memory_id"]) in current_ids]
        adopted = [item for item in combined if fact_was_spoken(str(item["fact"]), spoken)]
        working = None
        if conversation_id is not None:
            working = await self._contexts.working_for_turn(session, user_id, companion_id, conversation_id)
        recent_persona_expressions = await self._dialogue.recent_persona_expressions(
            session, companion_id,
            [item.id for item in timeline_messages[-18:] if item.sender_type == SenderType.COMPANION.value],
        )
        topics = await self._contexts.active_attention_context(session, user_id, companion_id)
        blocked = stored_rejections(working or {})
        if blocked:
            # User-initiated discussion does not grant future proactive permission.
            if turn_kind != "proactive":
                blocked = tuple(label for label in blocked if not mentions_rejected_topic(spoken_current, (label,)))

            def allowed(item: object) -> bool:
                return not mentions_rejected_topic(str(item or ""), blocked)

            memories = [row for row in memories if allowed(row.get("content"))]
            evidence = [row for row in evidence if allowed(row.get("fact"))]
            adopted = [row for row in adopted if allowed(row.get("fact"))]
            topics = [row for row in topics if allowed(row)]
            if working:
                working = dict(working)
                for key in ("summary", "current_topic"):
                    if not allowed(working.get(key)):
                        working[key] = None
                working["open_threads"] = [row for row in working.get("open_threads") or [] if allowed(row)]
            if turn_kind == "proactive":
                recent = [row for row in recent if allowed(row["content"])]
        working_version = None if working is None else working.get("version")
        temporal = await self._temporal.build_context_for_turn(
            session,
            user_id=user_id,
            companion_id=companion_id,
            messages=timeline_messages,
            mbti_type=version.mbti_type,
            core_traits=core_traits,
            communication_preferences=dict(version.communication_preferences),
            behavior_traits=dict(version.behavior_traits),
            now=now,
        )
        local_time = temporal.now.astimezone(ZoneInfo(temporal.timezone)).isoformat(timespec="minutes")
        visual_messages: tuple[VisualMessage, ...] = ()
        visual_drop_count = 0
        if turn_kind == "user" and conversation_id is not None and timeline_messages:
            settings = get_settings()
            entries = [_timeline_entry(item) for item in timeline_messages]
            image_ids = candidate_image_ids(entries, settings.image_context_turns)
            if image_ids:
                loaded = await self._conversations.load_message_images(
                    session, user_id, companion_id, conversation_id, image_ids,
                )
                plan = plan_visual_context(
                    entries,
                    loaded,
                    context_turns=settings.image_context_turns,
                    history_limit=settings.image_history_limit,
                    max_bytes=settings.image_context_max_bytes,
                )
                visual_messages = plan.messages
                if len(recent) == len(timeline_messages):
                    visual_drop_count = plan.drop_count
                image_count = sum(len(item.images) for item in plan.messages)
                image_bytes = sum(len(blob) for item in plan.messages for blob in item.images)
                if image_count:
                    logger.info("companion visual context images=%s bytes=%s", image_count, image_bytes)
        built = TurnContext(
            mbti_type=version.mbti_type,
            core_traits=core_traits,
            communication_preferences=dict(version.communication_preferences),
            emotion_primary=emotion.primary,
            emotion_cause=emotion.cause_summary,
            relationship_summary=relationship.summary,
            interaction_mode=interaction.mode.value,
            proactive_allowed=interaction.proactive_allowed,
            recent_messages=recent,
            memories=memories,
            immediate_facts=immediate,
            working_memory=working,
            attention_topics=topics,
            archive=dict(version.archive) if isinstance(version.archive, dict) else None,
            versions={
                "persona_version_id": str(version.id),
                "persona_version": str(version.version_number),
                "state_version": str(state.version),
                **({} if working_version is None else {"working_memory_version": str(working_version)}),
            },
            interaction_energy=interaction.energy.value,
            current_local_time=local_time,
            temporal=temporal,
            emotion_detail={
                "jealousy": emotion.jealousy,
                "possessiveness": emotion.possessiveness,
                "emotional_tension": emotion.emotional_tension,
                "triggers": list(emotion.triggers),
                "levels": dict(emotion.levels),
                "summary": levels_summary(emotion.levels),
            },
            relationship_detail={
                "attachment_strength": relationship.attachment_strength,
                "emotional_reliance": relationship.emotional_reliance,
                "relationship_security": relationship.relationship_security,
                "perceived_specialness": relationship.perceived_specialness,
                "separation_sensitivity": relationship.separation_sensitivity,
                "reassurance_satisfaction": relationship.reassurance_satisfaction,
                "closeness_desire": relationship.closeness_desire,
                "exclusivity_need": relationship.exclusivity_need,
            },
            consecutive_quiet_turns=interaction.consecutive_quiet_turns,
            turn_kind=turn_kind,
            memory_evidence=evidence,
            adopted_evidence=adopted,
            recent_persona_expressions=recent_persona_expressions,
            visual_messages=visual_messages,
            visual_drop_count=visual_drop_count,
        )
        if with_timeline:
            return built, timeline_messages
        return built

    async def _prepare_proactive_topics(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        context: TurnContext,
        timeline_messages: list[Message],
    ) -> _ProactiveTopicBundle:
        now = datetime.now(UTC)
        if context.temporal is not None:
            now = context.temporal.now.astimezone(ZoneInfo(context.temporal.timezone))
        rows: list[DialogueDecision] = []
        recent_proactive = []
        if conversation_id is not None:
            rows = await self._dialogue.list_recent_proactive_for_turn(
                session,
                user_id,
                companion_id,
                conversation_id=conversation_id,
            )
            recent_proactive = outreach_logs_from_decisions(rows)
        proactive_history = [
            ProactiveMessage(sender_type=item.sender_type, created_at=item.created_at)
            for item in timeline_messages
            if item.sender_type in {SenderType.USER.value, SenderType.COMPANION.value}
            and item.status in {MessageStatus.RECORDED.value, MessageStatus.COMPLETED.value}
        ]
        closeness = 0.0
        if context.relationship_detail:
            value = context.relationship_detail.get("closeness_desire")
            if isinstance(value, (int, float)):
                closeness = float(value)
        spontaneous_boost = 0.0
        if context.interaction_energy == InteractionEnergy.LOW.value and context.temporal is not None:
            payload = temporal_context_payload(context.temporal)
            tendency = payload.get("activity_tendency")
            if isinstance(tendency, dict):
                marker = tendency.get("spontaneous_expression")
                if marker in {True, "high", "elevated", "strong"}:
                    spontaneous_boost = 0.12
        selection_input = ProactiveTopicSelectionInput.from_dialogue_fields(
            now=now,
            mbti_type=context.mbti_type,
            emotion_primary=context.emotion_primary,
            relationship_closeness_desire=closeness,
            recent_messages=list(context.recent_messages),
            working_memory=context.working_memory,
            attention_topics=list(context.attention_topics or []),
            memories=list(context.memories),
            core_traits=dict(context.core_traits),
            archive=dict(context.archive) if isinstance(context.archive, dict) else None,
            communication_preferences=dict(context.communication_preferences),
            recent_proactive_outreach=recent_proactive,
            proactive_message_history=proactive_history,
            interaction_energy=context.interaction_energy,
            temporal_spontaneous_boost=spontaneous_boost,
        )
        message_times = {item.id: item.created_at for item in timeline_messages}
        delivery_times = [message_times.get(row.result_message_id, row.created_at) for row in rows]
        delivery_times.extend(
            item.created_at for item in timeline_messages
            if item.sender_type == SenderType.COMPANION.value and item.status == MessageStatus.COMPLETED.value
            and (item.metadata_ or {}).get("is_proactive") is True
        )
        outreach_state = unanswered_outreach_state(proactive_history, delivery_times)
        candidates = shortlist_candidates(selection_input)
        selection: ProactiveTopicSelectionResult = select_proactive_topic(selection_input, candidates)
        mode = build_proactive_context_mode(selection_input)
        decision_working = working_memory_for_decision(
            context.working_memory,
            mode_value=mode.value,
            previous_topic_rejected=selection.previous_topic_rejected,
        )
        expression_working = working_memory_for_expression(
            context.working_memory,
            mode_value=mode.value,
            previous_topic_rejected=selection.previous_topic_rejected,
        )
        recommended_id = _recommended_candidate_id(candidates, selection)
        selection_payload = {
            "recommended_candidate_id": recommended_id,
            "selected_source": selection.selected_source.value,
            "expression_intent": selection.expression_intent.value,
            "topic_transition": selection.topic_transition.value if selection.topic_transition else None,
            "selection_reason": selection.selection_reason,
            "previous_topic_rejected": selection.previous_topic_rejected,
            "topic": selection.topic,
            "recommended_primary_action": (
                selection.recommended_primary_action.value if selection.recommended_primary_action else None
            ),
        }
        enriched = replace(
            context,
            proactive_context_mode=mode.value,
            proactive_topic_candidates=candidates_for_prompt(candidates),
            proactive_topic_selection=selection_payload,
            decision_working_memory=decision_working,
            expression_working_memory=expression_working,
            proactive_topic_previous_rejected=selection.previous_topic_rejected,
        )
        return _ProactiveTopicBundle(
            context=enriched,
            selection_input=selection_input,
            candidates=candidates,
            selection=selection,
            outreach_state=outreach_state,
        )

    async def _choose(
        self,
        context: TurnContext,
        scope: ModelCallScope,
        fallback: Callable[[], ModelDecisionSuggestion],
    ) -> tuple[ModelDecisionSuggestion, dict[str, object]]:
        try:
            suggestion = await self._ask(context.decision_input(False), scope)
        except ModelOutputError:
            try:
                suggestion = await self._ask(context.decision_input(True), scope)
            except ModelAdapterError as exc:
                return fallback(), {"accepted": False, "fallback": True, "error": exc.code}
        except ModelAdapterError as exc:
            return fallback(), {"accepted": False, "fallback": True, "error": exc.code}
        suggestion = bind_memory_references(suggestion, context.memory_evidence)
        suggestion = clear_unfounded_conflict(suggestion, context.memory_evidence, context.adopted_evidence)
        validation: dict[str, object] = {"accepted": True, "fallback": False, "source": "model"}
        if suggestion.should_send and suggestion.primary_action != DialogueAction.QUIET and suggestion.resolved_intent is None:
            suggestion = suggestion.model_copy(update={"resolved_intent": ResolvedIntent(
                communicative_goal=suggestion.primary_action.value,
                selected_motivation=suggestion.motivation.primary,
                content_focus=suggestion.topic.topic_id or "本轮交流内容",
            )})
            validation["intent_inferred_from_legacy"] = True
        return suggestion, validation

    async def _ask(self, messages: list[ChatMessage], scope: ModelCallScope) -> ModelDecisionSuggestion:
        return await self._adapter.complete_structured(
            ModelConfigKey.DECISION,
            messages,
            ModelDecisionSuggestion,
            scope,
        )

    async def _save(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        trigger_type: TriggerType,
        conversation_id: uuid.UUID | None,
        trigger_message_id: uuid.UUID | None,
        suggestion: ModelDecisionSuggestion,
        action: DialogueAction,
        should_send: bool,
        validation: dict[str, object],
        proposal: dict[str, object] | None = None,
        decision_id: uuid.UUID | None = None,
    ) -> DialogueDecision:
        return await self._dialogue.save_validated_decision(
            session,
            user_id,
            companion_id,
            trigger_type=trigger_type,
            conversation_id=conversation_id,
            trigger_message_id=trigger_message_id,
            primary_action=action,
            secondary_actions=suggestion.secondary_actions,
            motivation=suggestion.motivation,
            topic=suggestion.topic,
            confidence=suggestion.confidence,
            reasoning_summary=suggestion.reasoning_summary,
            model_proposal=suggestion.model_dump(mode="json") if proposal is None else proposal,
            validation_result=validation,
            should_send=should_send,
            decision_id=decision_id,
        )

    async def _record_executed_state(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        decision_id: uuid.UUID,
        message_id: uuid.UUID | None,
        suggestion: ModelDecisionSuggestion,
        action: DialogueAction,
        should_send: bool,
        validation: dict[str, object],
        *,
        user_spoke: bool,
        user_message: str | None = None,
    ) -> None:
        if validation.get("blocked"):
            return
        try:
            current = await self._states.get_current(session, user_id, companion_id)
            disposition, self_assertion = await self._relationship_tendencies(session, user_id, companion_id)
            relationship_kind = None
            if suggestion.relationship_motivation is not None:
                relationship_kind = suggestion.relationship_motivation.kind
            plan = plan_turn_state(
                action=action,
                secondary_actions=list(suggestion.secondary_actions),
                should_send=should_send,
                fallback=bool(validation.get("fallback")),
                blocked=False,
                confidence=float(suggestion.confidence),
                emotion=EmotionState.model_validate(current.emotion),
                relationship=RelationshipState.model_validate(current.relationship),
                interaction=InteractionState.model_validate(current.interaction),
                motivation=MotivationState.model_validate(current.motivation),
                user_spoke=user_spoke,
                now=datetime.now(UTC),
                disposition=disposition,
                self_assertion=self_assertion,
                self_motivation_kind=suggestion.self_motivation.kind,
                relationship_motivation_kind=relationship_kind,
                user_message=user_message,
                emotion_ownership=(
                    suggestion.emotional_motivation.ownership.value
                    if suggestion.emotional_motivation is not None
                    else None
                ),
            )
            if plan is None:
                return
            await self._states.apply_change(
                session,
                user_id,
                companion_id,
                ApplyStateChangeRequest(
                    expected_version=current.version,
                    source_type=StateSourceType.DIALOGUE_DECISION,
                    reason=plan.reason,
                    conversation_id=conversation_id,
                    message_id=message_id,
                    dialogue_decision_id=decision_id,
                    emotion=plan.emotion,
                    relationship=plan.relationship,
                    interaction=plan.interaction,
                    motivation=plan.motivation,
                ),
            )
        except AppError as exc:
            logger.info("turn state was not written for decision %s: %s", decision_id, exc.message)
        except Exception:
            logger.exception("turn state update failed for decision %s", decision_id)
        try:
            event_type = "user_interaction" if user_spoke else "companion_expression"
            observed_at = datetime.now(UTC)
            await self._temporal.record_turn_observation(
                session,
                companion_id=companion_id,
                decision_id=decision_id,
                event_type=event_type,
                observed_at=observed_at,
            )
        except Exception:
            logger.exception("routine observation failed for decision %s", decision_id)

    async def _relationship_tendencies(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
    ) -> tuple[AttachmentDisposition | None, RelationshipSelfAssertion | None]:
        try:
            _profile, version = await self._personas.get_current(session, user_id, companion_id)
        except AppError:
            return None, None
        archive = version.archive if isinstance(version.archive, dict) else None
        if not archive:
            return None, None
        try:
            relationship = PersonaArchive.model_validate(archive).relationship
            return relationship.attachment_disposition, relationship.self_assertion
        except ValidationError:
            raw = archive.get("relationship")
            if not isinstance(raw, dict):
                return None, None
            disposition = None
            assertion = None
            raw_disposition = raw.get("attachment_disposition")
            if isinstance(raw_disposition, dict):
                try:
                    disposition = AttachmentDisposition.model_validate(raw_disposition)
                except ValidationError:
                    disposition = None
            raw_assertion = raw.get("self_assertion")
            if isinstance(raw_assertion, dict):
                try:
                    assertion = RelationshipSelfAssertion.model_validate(raw_assertion)
                except ValidationError:
                    assertion = None
            return disposition, assertion

    async def _link_calls(self, trace_id: uuid.UUID, decision_id: uuid.UUID) -> None:
        try:
            await self._logs.attach_decision(trace_id, decision_id)
        except Exception:
            logger.exception("failed to link model calls trace_id=%s decision_id=%s", trace_id, decision_id)


_PROACTIVE_MODES = {InteractionMode.AVAILABLE, InteractionMode.WAITING}
_MIN_MESSAGE_GAP_SECONDS = 0.65


@dataclass
class _ReplyDelivery:
    first_message_id: uuid.UUID
    last_sent_at: float | None = None
    blocked_reason: str | None = None
    expected_sequence: int | None = None


class _PartialRealization(Exception):
    """流式生成中途失败。已收到的文字还没通过口语检查，不能当成完成。"""

    def __init__(self, text: str, cause: ModelAdapterError) -> None:
        self.text = text
        self.cause = cause


def _align_resolved_intent(
    planned: ModelDecisionSuggestion,
    executed: ModelDecisionSuggestion,
    *,
    accepted_candidate: bool = False,
    resolved_topic_label: str | None = None,
) -> tuple[ModelDecisionSuggestion, dict[str, object]]:
    intent = planned.resolved_intent
    if executed.topic.rejected and executed.topic.transition == TopicTransition.CLOSE and executed.should_send:
        resolved = ResolvedIntent(
            communicative_goal="简短回应用户结束当前话题的请求",
            selected_motivation="尊重用户停止当前话题的要求",
            content_focus="到此为止，不复述旧话题，不追问",
        )
        return executed.model_copy(update={
            "resolved_intent": resolved,
            "memory_references": [],
            "emotional_motivation": None,
            "relationship_motivation": None,
        }), {"intent_consistency": "reconciled_topic_rejection"}
    if intent is None:
        return executed, {"intent_consistency": "legacy"}
    if not executed.should_send or executed.primary_action == DialogueAction.QUIET:
        return executed.model_copy(update={"resolved_intent": None}), {"intent_consistency": "suppressed"}
    topic_conflicts = planned.topic != executed.topic
    if accepted_candidate and planned.topic.topic_id in {None, executed.topic.topic_id, resolved_topic_label}:
        topic_conflicts = False
    if (
        planned.primary_action != executed.primary_action
        or planned.secondary_actions != executed.secondary_actions
        or topic_conflicts
    ):
        # The business gate chose a different action/topic. Do not carry competing motives into it.
        resolved = intent.model_copy(update={
            "communicative_goal": executed.primary_action.value,
            "content_focus": (resolved_topic_label or executed.topic.topic_id or "当前交流内容")[:240],
            "selected_motivation": "遵循本轮交流状态",
            "supporting_motivations": [],
            "deferred_motivations": [],
            "discarded_motivations": [],
            "expression_tendency": "",
            "utterance_tone": UtteranceTone.NEUTRAL,
            "explicit_persona_expression": None,
        })
        return executed.model_copy(update={"resolved_intent": resolved}), {
            "intent_consistency": "reconciled",
            "proposed_intent": intent.model_dump(mode="json"),
        }
    return executed, {"intent_consistency": "validated"}


def _emotion_is_strong(
    emotion_detail: dict[str, object] | None,
    emotion_primary: str,
    suggestion: ModelDecisionSuggestion,
) -> bool:
    motive = suggestion.emotional_motivation
    if motive is not None and motive.intensity >= 0.7:
        return True
    detail = emotion_detail or {}
    levels = detail.get("levels")
    if not isinstance(levels, dict):
        return False
    level = levels.get(emotion_primary, 0)
    return isinstance(level, (int, float)) and not isinstance(level, bool) and float(level) >= 70


def _recommended_candidate_id(
    candidates: list[ProactiveTopicCandidate],
    selection: ProactiveTopicSelectionResult,
) -> str | None:
    for item in candidates:
        if item.source == selection.selected_source and (item.topic or "") == (selection.topic or ""):
            return item.candidate_id
    for item in candidates:
        if item.source == selection.selected_source:
            return item.candidate_id
    return candidates[0].candidate_id if candidates else None


def _scope_for(scope: ModelCallScope, decision_id: uuid.UUID) -> ModelCallScope:
    return scope.model_copy(update={"dialogue_decision_id": decision_id})


class _Sequence:
    def __init__(self) -> None:
        self.value = 0

    def next(self) -> int:
        current = self.value
        self.value += 1
        return current

    def message_events(
        self, turn_id: uuid.UUID, message_id: uuid.UUID, text: str, *, completed: bool = True,
    ) -> Iterator[TurnStreamEvent]:
        yield MessageStarted(turn_id=turn_id, message_id=message_id, role="companion", sequence=self.next())
        yield MessageDelta(turn_id=turn_id, message_id=message_id, delta=text, index=0, sequence=self.next())
        if completed:
            yield MessageCompleted(turn_id=turn_id, message_id=message_id, finish_reason="stop", sequence=self.next())


def _default_adapter() -> DecisionModel:
    from app.modules.model_adapter.services.model_adapter import ModelAdapter

    return ModelAdapter()
