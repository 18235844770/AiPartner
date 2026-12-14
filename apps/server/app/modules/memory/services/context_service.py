import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.conversation.services.conversation_service import ConversationService
from app.modules.dialogue.services.proactive_schedule import schedule_proactive_event
from app.modules.identity.services.identity_service import IdentityService
from app.modules.memory.api.context_schemas import (
    AttentionTopicResponse,
    CreateAttentionTopicRequest,
    OpenThreadInput,
    SaveWorkingMemoryRequest,
    WorkingMemoryResponse,
)
from app.modules.memory.domain.enums import AttentionStatus, OpenThreadStatus
from app.modules.memory.domain.topic_lifecycle import (
    classify_topic_command,
    named_topics,
    note_user_mention,
    same_topic,
    semantic_key,
    topic_expressed,
    topic_admission,
    transition_topics,
    apply_topic_command,
)
from app.modules.memory.domain.placement import next_topic_label, parse_topic_id
from app.modules.memory.repositories.context_repository import ContextRepository
from app.modules.memory.repositories.memory_repository import MemoryRepository
from app.modules.memory.repositories.models import AttentionTopic, AttentionTopicMemory, WorkingMemory
from app.shared.exceptions.errors import ConflictError, NotFoundError

logger = logging.getLogger(__name__)


class MemoryContextService:
    def __init__(
        self,
        contexts: ContextRepository | None = None,
        memories: MemoryRepository | None = None,
        identity: IdentityService | None = None,
        conversations: ConversationService | None = None,
    ) -> None:
        self._contexts = contexts or ContextRepository()
        self._memories = memories or MemoryRepository()
        self._identity = identity or IdentityService()
        self._conversations = conversations or ConversationService()

    async def get_working(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> WorkingMemory | None:
        if session.in_transaction():
            return await self._get_working(session, user_id, companion_id, conversation_id)
        async with session.begin():
            return await self._get_working(session, user_id, companion_id, conversation_id)

    async def working_for_turn(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> dict[str, object] | None:
        row = await self.get_working(session, user_id, companion_id, conversation_id)
        if row is None or not _usable(row, datetime.now(UTC)):
            return None
        return _working_context(row)

    async def session_topics(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> tuple[list[dict[str, object]], str | None]:
        """同一会话的话题限制。工作摘要过期或归档后仍然可读，清空聊天才会一起清掉。"""
        row = await self.get_working(session, user_id, companion_id, conversation_id)
        if row is None or row.companion_id != companion_id:
            return [], None
        return list(row.topic_states or []), row.current_topic

    async def apply_received_topic(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message: object,
        text: str,
    ) -> None:
        """接收事务内记录明确拒绝、恢复和用户点名。调用方需已处于事务中。"""
        metadata = getattr(message, "metadata_", None) or {}
        if isinstance(metadata, dict) and "topic_boundary" in metadata:
            return
        await self._conversations.get_owned_conversation(session, user_id, companion_id, conversation_id)
        row = await self._contexts.lock_working(session, conversation_id)
        now = datetime.now(UTC)
        original: list[dict[str, object]] = [] if row is None else [dict(item) for item in row.topic_states or []]
        current = None if row is None else row.current_topic
        command = classify_topic_command(text, current_topic=current if isinstance(current, str) else None)
        states = apply_topic_command(original, command, now)
        skip = semantic_key(command.target) if command.explicit and command.target else None
        for label in named_topics(text, states, skip_key=skip):
            states = note_user_mention(states, label, now, locked_key=skip)
        if states == original:
            _mark_topic_boundary(message, command)
            return
        if row is None:
            await self._contexts.add_working(
                session,
                WorkingMemory(
                    companion_id=companion_id,
                    conversation_id=conversation_id,
                    current_topic=current,
                    topic_states=states,
                    open_threads=[],
                    version=1,
                ),
            )
        elif row.companion_id == companion_id:
            row.topic_states = states
            if (
                isinstance(current, str)
                and command.kind in {"user_only", "close_topic", "reject", "answer_once", "shelve"}
                and semantic_key(current) == semantic_key(command.target or "")
            ):
                row.current_topic = None
            row.version += 1
            row.updated_at = now
            await session.flush()
        _mark_topic_boundary(message, command)

    async def save_working(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        data: SaveWorkingMemoryRequest,
    ) -> WorkingMemory:
        if session.in_transaction():
            saved = await self._save_working(session, user_id, companion_id, conversation_id, data)
        else:
            async with session.begin():
                saved = await self._save_working(session, user_id, companion_id, conversation_id, data)
        logger.info("saved working memory %s for conversation %s", saved.id, conversation_id)
        return saved

    async def detach_chat_log(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message_ids: list[uuid.UUID],
    ) -> None:
        """去掉聊天记录上的来源引用，并清空这份会话的工作记忆。长期记忆正文留下。"""
        await self._memories.delete_sources_for_messages(session, message_ids)
        row = await self._contexts.lock_working(session, conversation_id)
        if row is None or row.companion_id != companion_id:
            return
        row.summary = None
        row.current_topic = None
        row.attention_topic_id = None
        row.open_threads = []
        row.topic_states = []
        row.archived_at = None
        row.version += 1
        row.updated_at = datetime.now(UTC)
        await session.flush()

    async def record_topic_transition(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        transition: str | None,
        topic_id: str | None,
        *,
        user_spoke: bool = False,
        rejected: bool = False,
        authorization: str = "none",
        source_decision_id: str | None = None,
    ) -> WorkingMemory:
        if session.in_transaction():
            return await self._record_topic(
                session, user_id, companion_id, conversation_id, transition, topic_id,
                user_spoke=user_spoke, rejected=rejected, authorization=authorization,
                source_decision_id=source_decision_id,
            )
        async with session.begin():
            return await self._record_topic(
                session, user_id, companion_id, conversation_id, transition, topic_id,
                user_spoke=user_spoke, rejected=rejected, authorization=authorization,
                source_decision_id=source_decision_id,
            )

    async def commit_delivered_topic(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        *,
        decision_id: uuid.UUID,
        transition: str | None,
        topic_id: str | None,
        content: str,
        trigger_text: str | None,
    ) -> None:
        """首个已落库气泡才迁移陪伴者新题。同一决策只写一次，空标签不改旧话题。"""
        if session.in_transaction():
            await self._commit_delivered_topic(
                session, user_id, companion_id, conversation_id, decision_id=decision_id,
                transition=transition, topic_id=topic_id, content=content, trigger_text=trigger_text,
            )
            return
        async with session.begin():
            await self._commit_delivered_topic(
                session, user_id, companion_id, conversation_id, decision_id=decision_id,
                transition=transition, topic_id=topic_id, content=content, trigger_text=trigger_text,
            )

    async def add_open_thread(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        title: str,
        message_id: uuid.UUID | None,
    ) -> WorkingMemory:
        thread = OpenThreadInput(title=title.strip()[:128], message_id=message_id)
        if session.in_transaction():
            return await self._add_open_thread(session, user_id, companion_id, conversation_id, thread)
        async with session.begin():
            return await self._add_open_thread(session, user_id, companion_id, conversation_id, thread)

    async def apply_summary(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        summary: str,
        threads: list[OpenThreadInput],
    ) -> WorkingMemory | None:
        if session.in_transaction():
            return await self._apply_summary(session, user_id, companion_id, conversation_id, summary, threads)
        async with session.begin():
            return await self._apply_summary(session, user_id, companion_id, conversation_id, summary, threads)

    async def list_attention_topics(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
    ) -> list[AttentionTopicResponse]:
        if session.in_transaction():
            return await self._list_topics(session, user_id, companion_id)
        async with session.begin():
            return await self._list_topics(session, user_id, companion_id)

    async def active_attention_context(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
    ) -> list[dict[str, object]]:
        topics = await self.list_attention_topics(session, user_id, companion_id)
        now = datetime.now(UTC)
        visible = [topic for topic in topics if topic.status == AttentionStatus.ACTIVE.value]
        return [_attention_context(topic, now) for topic in visible]

    async def create_attention_topic(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        data: CreateAttentionTopicRequest,
    ) -> AttentionTopicResponse:
        if session.in_transaction():
            created = await self._create_topic(session, user_id, companion_id, data)
        else:
            async with session.begin():
                created = await self._create_topic(session, user_id, companion_id, data)
        logger.info("created attention topic %s for companion %s", created.id, companion_id)
        return created

    async def set_attention_status(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        topic_id: uuid.UUID,
        status: AttentionStatus,
    ) -> AttentionTopicResponse:
        if session.in_transaction():
            return await self._set_status(session, user_id, companion_id, topic_id, status)
        async with session.begin():
            return await self._set_status(session, user_id, companion_id, topic_id, status)

    async def link_memory(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        topic_id: uuid.UUID,
        memory_id: uuid.UUID,
    ) -> AttentionTopicResponse:
        if session.in_transaction():
            return await self._link_memory(session, user_id, companion_id, topic_id, memory_id)
        async with session.begin():
            return await self._link_memory(session, user_id, companion_id, topic_id, memory_id)

    async def _get_working(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> WorkingMemory | None:
        await self._conversations.get_owned_conversation(session, user_id, companion_id, conversation_id)
        row = await self._contexts.get_working(session, conversation_id)
        if row is None or row.companion_id != companion_id:
            return None
        return row

    async def _save_working(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        data: SaveWorkingMemoryRequest,
    ) -> WorkingMemory:
        await self._conversations.get_owned_conversation(session, user_id, companion_id, conversation_id)
        await self._require_topic(session, companion_id, data.attention_topic_id)
        row = await self._contexts.lock_working(session, conversation_id)
        now = datetime.now(UTC)
        threads = [item.model_dump(mode="json") for item in data.open_threads]
        archived_at = now if data.archived else None
        if row is None:
            if data.version not in {None, 1}:
                raise ConflictError("工作记忆版本不一致")
            return await self._contexts.add_working(
                session,
                WorkingMemory(
                    companion_id=companion_id,
                    conversation_id=conversation_id,
                    summary=data.summary,
                    current_topic=data.current_topic,
                    attention_topic_id=data.attention_topic_id,
                    open_threads=threads,
                    expires_at=data.expires_at,
                    archived_at=archived_at,
                    version=1,
                ),
            )
        if row.companion_id != companion_id:
            raise NotFoundError("工作记忆不存在")
        if data.version != row.version:
            raise ConflictError("工作记忆版本不一致")
        row.summary = data.summary
        row.current_topic = data.current_topic
        row.attention_topic_id = data.attention_topic_id
        row.open_threads = threads
        row.expires_at = data.expires_at
        row.archived_at = archived_at
        row.version += 1
        row.updated_at = now
        await session.flush()
        return row

    async def _commit_delivered_topic(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        *,
        decision_id: uuid.UUID,
        transition: str | None,
        topic_id: str | None,
        content: str,
        trigger_text: str | None,
    ) -> None:
        if transition not in {"new_topic", "close"}:
            return
        label = (topic_id or "").strip()
        if transition == "new_topic" and (not label or not topic_expressed(label, content)):
            return
        states, current = await self.session_topics(session, user_id, companion_id, conversation_id)
        if any(isinstance(row, dict) and row.get("source_decision_id") == str(decision_id) for row in states):
            return
        command = classify_topic_command(trigger_text or "", current_topic=current)
        if transition == "new_topic":
            admission = topic_admission(
                states, label, authorization=command.authorization, topic_id=label,
            )
            if not admission.allowed or admission.reason == "answer_once":
                return
        await self._record_topic(
            session, user_id, companion_id, conversation_id, transition, label or None,
            user_spoke=False, rejected=False, authorization=command.authorization.value,
            source_decision_id=str(decision_id),
        )

    async def _record_topic(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        transition: str | None,
        topic_id: str | None,
        *,
        user_spoke: bool,
        rejected: bool,
        authorization: str = "none",
        source_decision_id: str | None = None,
    ) -> WorkingMemory:
        await self._conversations.get_owned_conversation(session, user_id, companion_id, conversation_id)
        row = await self._contexts.lock_working(session, conversation_id)
        now = datetime.now(UTC)
        current = None if row is None else row.current_topic
        if transition == "new_topic" and not (topic_id or "").strip():
            if row is not None:
                return row
            return await self._contexts.add_working(
                session,
                WorkingMemory(
                    companion_id=companion_id,
                    conversation_id=conversation_id,
                    current_topic=current,
                    topic_states=[],
                    open_threads=[],
                    version=1,
                ),
            )
        closing = transition == "close"
        if rejected and transition not in {"new_topic", "close"}:
            transition = "close"
            closing = True
        label = next_topic_label(current, transition, topic_id)
        states = transition_topics(
            [] if row is None else row.topic_states or [], current, label, transition, now,
            user_spoke=user_spoke, rejected=rejected, authorization=authorization,
        )
        if source_decision_id:
            stamp = semantic_key(label or "") or semantic_key(current or "")
            if stamp:
                states = [
                    {**item, "source_decision_id": source_decision_id, "source": item.get("source") or "companion_delivery"}
                    if item.get("semantic_key") == stamp else item
                    for item in states
                ]
        linked = None if closing else await self._matching_topic(session, companion_id, topic_id)
        if row is None:
            row = await self._contexts.add_working(
                session,
                WorkingMemory(
                    companion_id=companion_id,
                    conversation_id=conversation_id,
                    current_topic=label,
                    topic_states=states,
                    attention_topic_id=linked.id if linked is not None else None,
                    open_threads=[],
                    version=1,
                ),
            )
        else:
            row.current_topic = label
            row.topic_states = states
            row.archived_at = None
            if closing or (label != current and linked is None):
                row.attention_topic_id = None
            elif linked is not None:
                row.attention_topic_id = linked.id
            row.version += 1
            row.updated_at = now
            await session.flush()
        discussed_id = None if closing else row.attention_topic_id
        discussed = linked if linked is not None else await self._topic_or_none(session, discussed_id)
        if discussed is not None and discussed.companion_id == companion_id:
            discussed.last_discussed_at = now
            discussed.updated_at = now
            await session.flush()
        return row

    async def _add_open_thread(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        thread: OpenThreadInput,
    ) -> WorkingMemory:
        await self._conversations.get_owned_conversation(session, user_id, companion_id, conversation_id)
        row = await self._contexts.lock_working(session, conversation_id)
        payload = thread.model_dump(mode="json")
        now = datetime.now(UTC)
        if row is None:
            return await self._contexts.add_working(
                session,
                WorkingMemory(
                    companion_id=companion_id,
                    conversation_id=conversation_id,
                    open_threads=[payload],
                    version=1,
                ),
            )
        if row.companion_id != companion_id:
            raise NotFoundError("工作记忆不存在")
        existing = list(row.open_threads)
        row.open_threads = _merge_threads(existing, [thread], list(row.topic_states or []))
        row.archived_at = None
        row.version += 1
        row.updated_at = now
        await session.flush()
        return row

    async def _apply_summary(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        summary: str,
        threads: list[OpenThreadInput],
    ) -> WorkingMemory | None:
        await self._conversations.get_owned_conversation(session, user_id, companion_id, conversation_id)
        row = await self._contexts.lock_working(session, conversation_id)
        now = datetime.now(UTC)
        # 摘要只改正文和开放线索，不覆盖 topic_states 里的拒绝。
        if row is not None and row.archived_at is not None:
            return None
        states = [] if row is None else list(row.topic_states or [])
        merged = _merge_threads([] if row is None else list(row.open_threads), threads, states)
        if row is None:
            return await self._contexts.add_working(
                session,
                WorkingMemory(
                    companion_id=companion_id,
                    conversation_id=conversation_id,
                    summary=summary,
                    open_threads=merged,
                    version=1,
                ),
            )
        if row.companion_id != companion_id:
            raise NotFoundError("工作记忆不存在")
        row.summary = summary
        row.open_threads = merged
        row.version += 1
        row.updated_at = now
        await session.flush()
        return row

    async def _list_topics(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
    ) -> list[AttentionTopicResponse]:
        await self._identity.get_owned_companion(session, user_id, companion_id)
        topics = await self._contexts.list_topics(session, companion_id)
        responses: list[AttentionTopicResponse] = []
        for topic in topics:
            memory_ids = await self._contexts.list_memory_ids(session, topic.id)
            responses.append(_topic_response(topic, memory_ids))
        return responses

    async def _create_topic(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        data: CreateAttentionTopicRequest,
    ) -> AttentionTopicResponse:
        await self._identity.get_owned_companion(session, user_id, companion_id)
        topic = await self._contexts.add_topic(
            session,
            AttentionTopic(
                companion_id=companion_id,
                title=data.title,
                description=data.description,
                origin_type=data.origin_type.value,
                status=AttentionStatus.ACTIVE.value,
                interest_score=data.interest_score,
                next_review_at=data.next_review_at,
            ),
        )
        await schedule_proactive_event(
            session,
            user_id=user_id,
            companion_id=companion_id,
            event_key=f"topic:{topic.id}:created",
        )
        return _topic_response(topic, [])

    async def _set_status(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        topic_id: uuid.UUID,
        status: AttentionStatus,
    ) -> AttentionTopicResponse:
        await self._identity.get_owned_companion(session, user_id, companion_id)
        topic = await self._require_owned_topic(session, companion_id, topic_id)
        previous = topic.status
        topic.status = status.value
        topic.updated_at = datetime.now(UTC)
        await session.flush()
        if status == AttentionStatus.ACTIVE and previous != AttentionStatus.ACTIVE.value:
            await schedule_proactive_event(
                session,
                user_id=user_id,
                companion_id=companion_id,
                event_key=f"topic:{topic.id}:resume:{previous}",
            )
        memory_ids = await self._contexts.list_memory_ids(session, topic.id)
        return _topic_response(topic, memory_ids)

    async def _link_memory(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        topic_id: uuid.UUID,
        memory_id: uuid.UUID,
    ) -> AttentionTopicResponse:
        await self._identity.get_owned_companion(session, user_id, companion_id)
        topic = await self._require_owned_topic(session, companion_id, topic_id)
        memory = await self._memories.get(session, memory_id)
        if memory is None or memory.companion_id != companion_id:
            raise NotFoundError("记忆不存在")
        existing = await self._contexts.find_link(session, topic_id, memory_id)
        if existing is None:
            await self._contexts.add_link(
                session,
                AttentionTopicMemory(companion_id=companion_id, topic_id=topic_id, memory_id=memory_id),
            )
        memory_ids = await self._contexts.list_memory_ids(session, topic.id)
        return _topic_response(topic, memory_ids)

    async def _require_topic(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        topic_id: uuid.UUID | None,
    ) -> None:
        if topic_id is None:
            return
        await self._require_owned_topic(session, companion_id, topic_id)

    async def _require_owned_topic(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        topic_id: uuid.UUID,
    ) -> AttentionTopic:
        topic = await self._contexts.get_topic(session, topic_id)
        if topic is None or topic.companion_id != companion_id:
            raise NotFoundError("关注主题不存在")
        return topic

    async def _matching_topic(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        topic_id: str | None,
    ) -> AttentionTopic | None:
        parsed = parse_topic_id(topic_id)
        if parsed is None:
            return None
        topic = await self._contexts.get_topic(session, parsed)
        if topic is None or topic.companion_id != companion_id:
            return None
        return topic

    async def _topic_or_none(self, session: AsyncSession, topic_id: uuid.UUID | None) -> AttentionTopic | None:
        if topic_id is None:
            return None
        return await self._contexts.get_topic(session, topic_id)


def _mark_topic_boundary(message: object, command: object) -> None:
    metadata = getattr(message, "metadata_", None)
    if not isinstance(metadata, dict):
        return
    target = getattr(command, "target", None)
    message.metadata_ = {
        **metadata,
        "topic_boundary": {
            "kind": getattr(command, "kind", "none"),
            "key": semantic_key(target) if isinstance(target, str) else None,
            "reason": getattr(command, "reason", "none"),
        },
    }


def to_working_response(row: WorkingMemory) -> WorkingMemoryResponse:
    return WorkingMemoryResponse(
        id=row.id,
        companion_id=row.companion_id,
        conversation_id=row.conversation_id,
        summary=row.summary,
        current_topic=row.current_topic,
        attention_topic_id=row.attention_topic_id,
        open_threads=list(row.open_threads),
        expires_at=row.expires_at,
        archived_at=row.archived_at,
        version=row.version,
    )


def _merge_threads(
    existing: list[object],
    updates: list[OpenThreadInput],
    states: list[dict[str, object]] | None = None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for item in existing:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            continue
        match = next((row for row in rows if _same_thread(row, item)), None)
        if match is None:
            rows.append(dict(item))
        elif item.get("status") == OpenThreadStatus.CLOSED.value:
            match["status"] = OpenThreadStatus.CLOSED.value
    for update in updates:
        payload = update.model_dump(mode="json", exclude={"semantic_key"} if not update.semantic_key else None)
        if update.status == OpenThreadStatus.OPEN and not topic_admission(states or [], update.title).allowed:
            continue
        match = next((row for row in rows if _same_thread(row, payload)), None)
        if match is not None:
            if update.status == OpenThreadStatus.OPEN and match.get("status") == OpenThreadStatus.CLOSED.value:
                continue
            match["status"] = update.status.value
            if update.semantic_key and not match.get("semantic_key"):
                match["semantic_key"] = update.semantic_key
        elif update.status == OpenThreadStatus.OPEN:
            rows.append(payload)
    return rows


def _same_thread(left: dict[str, object], right: dict[str, object]) -> bool:
    first = semantic_key(str(left.get("semantic_key") or ""))
    second = semantic_key(str(right.get("semantic_key") or ""))
    return bool(first and first == second) or same_topic(str(left["title"]), str(right["title"]))


def _usable(row: WorkingMemory, now: datetime) -> bool:
    if row.archived_at is not None:
        return False
    return row.expires_at is None or row.expires_at >= now


def _working_context(row: WorkingMemory) -> dict[str, object]:
    return {
        "summary": row.summary,
        "current_topic": row.current_topic,
        "version": row.version,
        "open_threads": list(row.open_threads),
        "topic_states": list(row.topic_states or []),
        "attention_topic_id": str(row.attention_topic_id) if row.attention_topic_id is not None else None,
    }


def _attention_context(topic: AttentionTopicResponse, now: datetime) -> dict[str, object]:
    due = topic.next_review_at is None or topic.next_review_at <= now
    return {
        "id": str(topic.id),
        "title": topic.title,
        "description": topic.description,
        "origin_type": topic.origin_type,
        "interest_score": f"{topic.interest_score.quantize(Decimal('0.001'))}",
        "review_due": due,
    }


def _topic_response(topic: AttentionTopic, memory_ids: list[uuid.UUID]) -> AttentionTopicResponse:
    return AttentionTopicResponse(
        id=topic.id,
        companion_id=topic.companion_id,
        title=topic.title,
        description=topic.description,
        origin_type=topic.origin_type,
        status=topic.status,
        interest_score=topic.interest_score,
        last_discussed_at=topic.last_discussed_at,
        next_review_at=topic.next_review_at,
        memory_ids=memory_ids,
        created_at=topic.created_at,
        updated_at=topic.updated_at,
    )
