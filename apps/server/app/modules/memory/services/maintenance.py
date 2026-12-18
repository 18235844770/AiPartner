"""批量记忆维护：一次模型请求完成提取、评分与工作记忆摘要。"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.conversation.domain.enums import SenderType
from app.modules.conversation.domain.chat_image import IMAGE_ONLY_TEXT
from app.modules.conversation.repositories.models import Message
from app.modules.conversation.services.conversation_service import ConversationService
from app.modules.dialogue.services.proactive_schedule import schedule_proactive_event
from app.modules.infrastructure.api.schemas import CreateBackgroundTaskRequest
from app.modules.infrastructure.domain.enums import BackgroundTaskType, ModelConfigKey, ModelUsageTask
from app.modules.infrastructure.services.background_task_service import BackgroundTaskService
from app.modules.memory.api.context_schemas import OpenThreadInput
from app.modules.memory.api.schemas import CreateMemoryRequest, CreateMemoryVersionRequest, MemorySourceInput
from app.modules.memory.domain.enums import MemoryChangeType, MemorySourceRole, MemorySourceType, MemoryStatus
from app.modules.memory.domain.evaluation import importance_points
from app.modules.memory.domain.extraction import ExtractedMemory, MemoryWriteAction
from app.modules.memory.domain.maintenance import (
    BatchExtractedMemory,
    MaintenanceOutput,
    MaintenanceTrigger,
    maintenance_log_context,
    maintenance_messages,
    merge_assessment,
)
from app.modules.memory.domain.placement import formal_memory_type
from app.modules.memory.repositories.maintenance_repository import MemoryMaintenanceRepository
from app.modules.memory.services.context_service import MemoryContextService
from app.modules.memory.services.extraction import _candidate
from app.modules.memory.services.memory_service import MemoryService
from app.modules.model_adapter.domain.messages import ChatMessage
from app.modules.model_adapter.services.model_adapter import ModelCallScope
from app.modules.memory.services.summary import _thread_input
from app.modules.memory.repositories.models import MemoryMaintenanceProgress

logger = logging.getLogger(__name__)


class MaintenanceModel(Protocol):
    async def complete_structured(
        self,
        task: ModelConfigKey,
        messages: list[ChatMessage],
        result_type: type[MaintenanceOutput],
        scope: ModelCallScope,
    ) -> MaintenanceOutput: ...


class MemoryMaintenanceService:
    def __init__(
        self,
        memories: MemoryService | None = None,
        contexts: MemoryContextService | None = None,
        conversations: ConversationService | None = None,
        progress: MemoryMaintenanceRepository | None = None,
        adapter: MaintenanceModel | None = None,
        tasks: BackgroundTaskService | None = None,
    ) -> None:
        self._memories = memories or MemoryService()
        self._contexts = contexts or MemoryContextService()
        self._conversations = conversations or ConversationService()
        self._progress = progress or MemoryMaintenanceRepository()
        self._adapter = adapter if adapter is not None else _default_adapter()
        self._tasks = tasks or BackgroundTaskService()

    async def process(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        batch_id: uuid.UUID,
        task_id: uuid.UUID,
    ) -> dict[str, object]:
        if session.in_transaction():
            return await self._process(
                session,
                user_id=user_id,
                companion_id=companion_id,
                conversation_id=conversation_id,
                batch_id=batch_id,
                task_id=task_id,
            )
        async with session.begin():
            return await self._process(
                session,
                user_id=user_id,
                companion_id=companion_id,
                conversation_id=conversation_id,
                batch_id=batch_id,
                task_id=task_id,
            )

    async def _process(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        batch_id: uuid.UUID,
        task_id: uuid.UUID,
    ) -> dict[str, object]:
        row = await self._progress.get_for_conversation(session, conversation_id, for_update=True)
        if row is None or row.active_batch_id != batch_id:
            return {"skipped": True, "reason": "batch_not_active"}
        task = await self._tasks.get(session, task_id)
        payload = task.payload if isinstance(task.payload, dict) else {}
        trigger = MaintenanceTrigger(str(payload.get("trigger", MaintenanceTrigger.MANUAL.value)))
        visible_from = int(payload.get("visible_from_sequence", row.last_summarized_visible_sequence + 1))
        visible_to = int(payload.get("visible_to_sequence", visible_from))
        user_to = int(payload.get("user_to_sequence", row.last_processed_user_sequence))
        visible_messages = await self._progress.list_visible_messages_in_range(
            session,
            conversation_id,
            visible_from,
            visible_to,
        )
        if not visible_messages:
            await self._finish_batch(session, row, user_to, visible_to, written=False)
            return {"skipped": True, "reason": "empty_batch"}
        user_ids = {
            uuid.UUID(str(item))
            for item in payload.get("user_message_ids", [])
            if item
        }
        allowed_user_messages = {
            message.id: message
            for message in visible_messages
            if message.sender_type == SenderType.USER.value and (not user_ids or message.id in user_ids)
        }
        working = await self._contexts.get_working(session, user_id, companion_id, conversation_id)
        if working is not None and working.archived_at is not None:
            await self._release_batch(session, row)
            return {"skipped": True, "reason": "archived"}
        existing = await self._existing(session, user_id, companion_id)
        prompt_messages = maintenance_messages(
            messages=[_message_prompt(message) for message in visible_messages],
            existing_memories=existing,
            working=_working_prompt(working),
        )
        scope = ModelCallScope(
            trace_id=uuid.uuid4(),
            user_id=user_id,
            companion_id=companion_id,
            conversation_id=conversation_id,
            background_task_id=task_id,
            usage_task=ModelUsageTask.MEMORY_MAINTENANCE,
            context_versions={
                "batch_id": str(batch_id),
                "trigger": trigger.value,
                "message_count": str(len(visible_messages)),
            },
        )
        output = await self._adapter.complete_structured(
            ModelConfigKey.MEMORY,
            prompt_messages,
            MaintenanceOutput,
            scope,
        )
        counts = {"created": 0, "supplemented": 0, "corrected": 0, "ignored": 0, "working": 0, "evaluated": 0}
        known = {item["id"] for item in existing}
        changed_memory_ids: list[uuid.UUID] = []
        for item in output.memories:
            applied, memory_id = await self._apply_memory(
                session,
                user_id,
                companion_id,
                conversation_id,
                item,
                allowed_user_messages,
                known,
            )
            counts[applied] += 1
            if memory_id is not None:
                changed_memory_ids.append(memory_id)
                if item.assessment is not None and applied in {"created", "supplemented", "corrected"}:
                    score = merge_assessment(item.assessment, memory_id)
                    await self._memories.record_assessment(
                        session,
                        user_id,
                        companion_id,
                        memory_id,
                        importance=importance_points(score.importance),
                        confidence=score.confidence,
                        stability=score.stability,
                        relevance=score.relevance,
                    )
                    counts["evaluated"] += 1
        if output.summary:
            saved = await self._contexts.apply_summary(
                session,
                user_id,
                companion_id,
                conversation_id,
                output.summary,
                [_thread_input(item) for item in output.open_threads],
            )
            if saved is None:
                await self._release_batch(session, row)
                return {"skipped": True, "reason": "archived"}
        written = counts["created"] + counts["supplemented"] + counts["corrected"] > 0
        await self._finish_batch(session, row, user_to, visible_to, written=written or bool(output.summary))
        if changed_memory_ids:
            await self._schedule_relation(
                session,
                user_id,
                companion_id,
                conversation_id,
                batch_id,
                changed_memory_ids,
            )
            await schedule_proactive_event(
                session,
                user_id=user_id,
                companion_id=companion_id,
                event_key=f"maintenance:{batch_id}",
                tasks=self._tasks,
            )
        logger.info(
            "memory maintenance batch %s completed: %s",
            batch_id,
            maintenance_log_context(
                batch_id=batch_id,
                trigger=trigger,
                message_count=len(visible_messages),
                result_counts=counts,
            ),
        )
        return {
            "skipped": False,
            "batch_id": str(batch_id),
            "trigger": trigger.value,
            **counts,
        }

    async def _apply_memory(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        item: BatchExtractedMemory,
        allowed_user_messages: dict[uuid.UUID, Message],
        known: set[str],
    ) -> tuple[str, uuid.UUID | None]:
        sources = [allowed_user_messages[msg_id] for msg_id in item.source_message_ids if msg_id in allowed_user_messages]
        if not sources and item.action != MemoryWriteAction.IGNORE:
            return "ignored", None
        primary = sources[0] if sources else None
        if primary is not None and await self._memories.has_message_evidence(session, primary.id):
            if item.action == MemoryWriteAction.CREATE:
                return "ignored", None
        extracted = ExtractedMemory.model_validate(item.model_dump(exclude={"source_message_ids", "assessment"}))
        if formal_memory_type(item.memory_type, item.category) is None and item.action == MemoryWriteAction.CREATE:
            if primary is not None:
                await self._contexts.add_open_thread(
                    session,
                    user_id,
                    companion_id,
                    conversation_id,
                    item.content,
                    primary.id,
                )
            return "working", None
        target = str(item.target_memory_id) if item.target_memory_id is not None else None
        if item.action == MemoryWriteAction.IGNORE or (
            item.action in {MemoryWriteAction.SUPPLEMENT, MemoryWriteAction.CORRECT} and target not in known
        ):
            return "ignored", None
        if item.action == MemoryWriteAction.SUPPLEMENT:
            assert item.target_memory_id is not None and primary is not None
            memory_id = item.target_memory_id
            await self._memories.add_version(
                session,
                user_id,
                companion_id,
                memory_id,
                CreateMemoryVersionRequest(
                    change_type=MemoryChangeType.SUPPLEMENT,
                    change_reason=item.reason or "根据后续用户消息更新候选记忆",
                    content=item.content,
                    summary=item.summary,
                    structured_content={"category": item.category.value, "explicit": item.explicit, "action": item.action.value},
                ),
            )
            await self._attach_sources(session, user_id, companion_id, memory_id, sources, MemorySourceRole.EVIDENCE)
            return "supplemented", memory_id
        if item.action == MemoryWriteAction.CORRECT:
            assert item.target_memory_id is not None and primary is not None
            memory_id = item.target_memory_id
            await self._memories.add_version(
                session,
                user_id,
                companion_id,
                memory_id,
                CreateMemoryVersionRequest(
                    change_type=MemoryChangeType.CORRECT,
                    change_reason=item.reason or "根据后续用户消息更新候选记忆",
                    content=item.content,
                    summary=item.summary,
                    structured_content={"category": item.category.value, "explicit": item.explicit, "action": item.action.value},
                ),
            )
            await self._attach_sources(session, user_id, companion_id, memory_id, sources, MemorySourceRole.CORRECTION)
            return "corrected", memory_id
        if primary is None:
            return "ignored", None
        created = await self._memories.create_memory(
            session,
            user_id,
            companion_id,
            await _candidate_with_sources(session, user_id, primary, extracted, sources),
        )
        return "created", created[0].id

    async def _attach_sources(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        memory_id: uuid.UUID,
        sources: list[Message],
        role: MemorySourceRole,
    ) -> None:
        for message in sources:
            await self._memories.attach_message_source(session, user_id, companion_id, memory_id, message.id, role)

    async def _existing(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
    ) -> list[dict[str, object]]:
        rows = await self._memories.list_memories(session, user_id, companion_id)
        visible = [
            (memory, version)
            for memory, version, _sources in rows
            if memory.status not in {MemoryStatus.ARCHIVED.value, MemoryStatus.REJECTED.value}
        ]
        return [
            {
                "id": str(memory.id),
                "category": memory.memory_category,
                "content": version.content[:200],
                "summary": version.summary,
            }
            for memory, version in visible[:20]
        ]

    async def _finish_batch(
        self,
        session: AsyncSession,
        row: MemoryMaintenanceProgress,
        user_to_sequence: int,
        visible_to_sequence: int,
        *,
        written: bool,
    ) -> None:
        del written
        if user_to_sequence > row.last_processed_user_sequence:
            row.last_processed_user_sequence = user_to_sequence
        if visible_to_sequence > row.last_summarized_visible_sequence:
            row.last_summarized_visible_sequence = visible_to_sequence
        row.active_batch_id = None
        row.active_batch_claimed_at = None
        row.urgent = False
        row.pending_started_at = None
        row.next_run_at = datetime.now(UTC)
        row.version += 1
        row.updated_at = datetime.now(UTC)

    async def _release_batch(self, session: AsyncSession, row: MemoryMaintenanceProgress) -> None:
        row.active_batch_id = None
        row.active_batch_claimed_at = None
        row.next_run_at = datetime.now(UTC)

    async def _schedule_relation(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        batch_id: uuid.UUID,
        memory_ids: list[uuid.UUID],
    ) -> None:
        await self._tasks.create(
            session,
            CreateBackgroundTaskRequest(
                user_id=user_id,
                companion_id=companion_id,
                task_type=BackgroundTaskType.MEMORY_RELATION,
                task_key=f"memory-relation-batch:{batch_id}",
                queue_name="memory",
                payload={
                    "user_id": str(user_id),
                    "conversation_id": str(conversation_id),
                    "batch_id": str(batch_id),
                    "memory_ids": [str(item) for item in memory_ids],
                },
                max_retries=2,
                scheduled_at=datetime.now(UTC),
            ),
        )


async def _candidate_with_sources(
    session: AsyncSession,
    user_id: uuid.UUID,
    primary: Message,
    item: BatchExtractedMemory,
    sources: list[Message],
) -> CreateMemoryRequest:
    base = await _candidate(session, user_id, primary, item)
    source_inputs = [
        MemorySourceInput(
            source_type=MemorySourceType.MESSAGE,
            source_role=MemorySourceRole.EVIDENCE,
            message_id=message.id,
        )
        for message in sources
    ]
    return base.model_copy(update={"sources": source_inputs})


def _message_prompt(message: Message) -> dict[str, object]:
    metadata = message.metadata_ if isinstance(message.metadata_, dict) else {}
    has_image = bool(metadata.get("has_image"))
    content = message.content
    if has_image and content.strip() == IMAGE_ONLY_TEXT:
        content = IMAGE_ONLY_TEXT
    return {
        "id": str(message.id),
        "sequence_number": message.sequence_number,
        "role": "user" if message.sender_type == SenderType.USER.value else "companion",
        "content": content,
        "has_image": has_image,
        "created_at": message.created_at.isoformat() if message.created_at else None,
    }


def _working_prompt(working: object | None) -> dict[str, object]:
    if working is None:
        return {"summary": None, "current_topic": None, "open_threads": []}
    threads = list(getattr(working, "open_threads", []) or [])
    return {
        "summary": getattr(working, "summary", None),
        "current_topic": getattr(working, "current_topic", None),
        "open_threads": [
            {"title": item.get("title"), "status": item.get("status"), "semantic_key": item.get("semantic_key")}
            for item in threads
            if isinstance(item, dict) and isinstance(item.get("title"), str)
        ],
    }


def _default_adapter() -> MaintenanceModel:
    from app.modules.model_adapter.services.model_adapter import ModelAdapter

    return ModelAdapter()