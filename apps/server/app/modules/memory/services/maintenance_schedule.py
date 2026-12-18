"""会话级记忆维护调度：登记待处理范围并创建去重后台任务。"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config.settings import get_settings
from app.modules.conversation.domain.enums import SenderType
from app.modules.conversation.repositories.models import Message
from app.modules.conversation.services.conversation_service import ConversationService
from app.modules.infrastructure.api.schemas import CreateBackgroundTaskRequest
from app.modules.infrastructure.domain.enums import BackgroundTaskType
from app.modules.infrastructure.services.background_task_service import BackgroundTaskService
from app.modules.memory.domain.maintenance import (
    MAX_BATCH_USER_MESSAGES,
    MAX_BATCH_VISIBLE_MESSAGES,
    MaintenanceBatchRange,
    MaintenanceProgressSnapshot,
    MaintenanceTrigger,
    evaluate_batch_readiness,
    explicit_memory_request,
)
from app.modules.memory.repositories.maintenance_repository import MemoryMaintenanceRepository
from app.modules.memory.repositories.models import MemoryMaintenanceProgress
from app.shared.database.session import get_session_factory

logger = logging.getLogger(__name__)

_SCHEDULE_LIMIT = 50


def memory_maintenance_batch_enabled() -> bool:
    return get_settings().memory_maintenance_batch_enabled


class MemoryMaintenanceSchedule:
    def __init__(
        self,
        repository: MemoryMaintenanceRepository | None = None,
        conversations: ConversationService | None = None,
        tasks: BackgroundTaskService | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self._repository = repository or MemoryMaintenanceRepository()
        self._conversations = conversations or ConversationService()
        self._tasks = tasks or BackgroundTaskService()
        self._session_factory = session_factory or get_session_factory()

    async def mark_pending(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message_id: uuid.UUID,
    ) -> None:
        if not memory_maintenance_batch_enabled():
            return
        message = await self._conversations.get_owned_message(session, user_id, companion_id, message_id)
        if message.conversation_id != conversation_id:
            raise ValueError("消息不属于该会话")
        row = await self._repository.get_for_conversation(session, conversation_id, for_update=True)
        if row is None:
            row = MemoryMaintenanceProgress(
                user_id=user_id,
                companion_id=companion_id,
                conversation_id=conversation_id,
            )
            await self._repository.add(session, row)
        if row.last_marked_message_id == message_id:
            return
        row.last_marked_message_id = message_id
        now = datetime.now(UTC)
        row.pending_last_activity_at = now
        row.next_run_at = now
        if message.sender_type == SenderType.USER.value:
            pending_user = await self._repository.count_pending_user_messages(
                session,
                conversation_id,
                row.last_processed_user_sequence,
            )
            if pending_user <= 1:
                row.pending_started_at = message.created_at or now
            elif row.pending_started_at is None:
                first_pending = await self._repository.list_pending_user_messages(
                    session,
                    conversation_id,
                    row.last_processed_user_sequence,
                    limit=1,
                )
                if first_pending:
                    row.pending_started_at = first_pending[0].created_at or now
            if explicit_memory_request(message.content):
                row.urgent = True
        row.version += 1
        row.updated_at = now

    async def schedule_due(self, *, now: datetime | None = None, limit: int = _SCHEDULE_LIMIT) -> int:
        if not memory_maintenance_batch_enabled():
            return 0
        moment = now or datetime.now(UTC)
        created = 0
        async with self._session_factory() as session:
            async with session.begin():
                rows = await self._repository.list_due(session, now=moment, limit=limit)
                for row in rows:
                    if await self._try_schedule_row(session, row, moment):
                        created += 1
        if created:
            logger.info("scheduled %s memory maintenance tasks", created)
        return created

    async def _try_schedule_row(
        self,
        session: AsyncSession,
        row: MemoryMaintenanceProgress,
        now: datetime,
    ) -> bool:
        snapshot = await self._snapshot(session, row)
        ready, trigger = evaluate_batch_readiness(snapshot, now)
        if not ready or trigger is None:
            return False
        batch_range = await self._build_batch_range(session, row, trigger, now)
        if batch_range is None:
            row.next_run_at = now
            return False
        batch_id = batch_range.batch_id
        row.active_batch_id = batch_id
        row.active_batch_claimed_at = now
        row.urgent = False
        row.next_run_at = None
        row.version += 1
        row.updated_at = now
        result = await self._tasks.create(
            session,
            CreateBackgroundTaskRequest(
                user_id=row.user_id,
                companion_id=row.companion_id,
                task_type=BackgroundTaskType.MEMORY_MAINTENANCE,
                task_key=f"memory-maintenance:{row.conversation_id}:{batch_id}",
                queue_name="memory",
                payload={
                    "user_id": str(row.user_id),
                    "conversation_id": str(row.conversation_id),
                    "batch_id": str(batch_id),
                    "trigger": batch_range.trigger.value,
                    "user_from_sequence": batch_range.user_from_sequence,
                    "user_to_sequence": batch_range.user_to_sequence,
                    "visible_from_sequence": batch_range.visible_from_sequence,
                    "visible_to_sequence": batch_range.visible_to_sequence,
                    "user_message_ids": [str(item) for item in batch_range.user_message_ids],
                },
                max_retries=2,
                scheduled_at=now,
            ),
        )
        return result.created

    async def _snapshot(self, session: AsyncSession, row: MemoryMaintenanceProgress) -> MaintenanceProgressSnapshot:
        pending_user = await self._repository.count_pending_user_messages(
            session,
            row.conversation_id,
            row.last_processed_user_sequence,
        )
        unsummarized = await self._repository.count_unsummarized_visible_messages(
            session,
            row.conversation_id,
            row.last_summarized_visible_sequence,
        )
        return MaintenanceProgressSnapshot(
            last_processed_user_sequence=row.last_processed_user_sequence,
            last_summarized_visible_sequence=row.last_summarized_visible_sequence,
            pending_user_count=pending_user,
            unsummarized_visible_count=unsummarized,
            pending_started_at=row.pending_started_at,
            pending_last_activity_at=row.pending_last_activity_at,
            urgent=row.urgent,
            active_batch_id=row.active_batch_id,
            active_batch_claimed_at=row.active_batch_claimed_at,
        )

    async def _build_batch_range(
        self,
        session: AsyncSession,
        row: MemoryMaintenanceProgress,
        trigger: MaintenanceTrigger,
        now: datetime,
    ) -> MaintenanceBatchRange | None:
        batch_id = uuid.uuid4()
        pending_users = await self._repository.list_pending_user_messages(
            session,
            row.conversation_id,
            row.last_processed_user_sequence,
            limit=MAX_BATCH_USER_MESSAGES,
        )
        if not pending_users:
            unsummarized = await self._repository.count_unsummarized_visible_messages(
                session,
                row.conversation_id,
                row.last_summarized_visible_sequence,
            )
            if unsummarized <= 0:
                return None
            visible_from = row.last_summarized_visible_sequence + 1
            candidates = await self._repository.list_visible_messages_in_range(
                session,
                row.conversation_id,
                visible_from,
                visible_from + MAX_BATCH_VISIBLE_MESSAGES + 32,
            )
            if not candidates:
                return None
            selected = candidates[:MAX_BATCH_VISIBLE_MESSAGES]
            visible_to = selected[-1].sequence_number
            return MaintenanceBatchRange(
                batch_id=batch_id,
                trigger=trigger,
                user_from_sequence=row.last_processed_user_sequence,
                user_to_sequence=row.last_processed_user_sequence,
                visible_from_sequence=visible_from,
                visible_to_sequence=visible_to,
                user_message_ids=(),
            )
        user_from = pending_users[0].sequence_number
        user_to = pending_users[-1].sequence_number
        visible_from = row.last_summarized_visible_sequence + 1
        visible_candidates = await self._repository.list_visible_messages_in_range(
            session,
            row.conversation_id,
            max(visible_from, 1),
            user_to,
        )
        if visible_candidates:
            visible_from = visible_candidates[0].sequence_number
            visible_to = visible_candidates[-1].sequence_number
        else:
            visible_to = user_to
        return MaintenanceBatchRange(
            batch_id=batch_id,
            trigger=trigger,
            user_from_sequence=user_from,
            user_to_sequence=user_to,
            visible_from_sequence=visible_from,
            visible_to_sequence=visible_to,
            user_message_ids=tuple(message.id for message in pending_users),
        )