import uuid
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.conversation.domain.enums import MessageStatus, SenderType
from app.modules.conversation.repositories.models import Message
from app.modules.memory.repositories.models import MemoryMaintenanceProgress

_VISIBLE = {MessageStatus.RECORDED.value, MessageStatus.COMPLETED.value}
_SPEAKERS = {SenderType.USER.value, SenderType.COMPANION.value}


class MemoryMaintenanceRepository:
    async def get_for_conversation(
        self,
        session: AsyncSession,
        conversation_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> MemoryMaintenanceProgress | None:
        query = select(MemoryMaintenanceProgress).where(MemoryMaintenanceProgress.conversation_id == conversation_id)
        if for_update:
            query = query.with_for_update()
        return await session.scalar(query)

    async def add(self, session: AsyncSession, row: MemoryMaintenanceProgress) -> MemoryMaintenanceProgress:
        session.add(row)
        await session.flush()
        return row

    async def list_due(
        self,
        session: AsyncSession,
        *,
        now: datetime,
        limit: int,
    ) -> list[MemoryMaintenanceProgress]:
        query = (
            select(MemoryMaintenanceProgress)
            .where(
                (MemoryMaintenanceProgress.next_run_at.is_(None))
                | (MemoryMaintenanceProgress.next_run_at <= now),
            )
            .order_by(MemoryMaintenanceProgress.pending_last_activity_at.asc().nulls_last())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(await session.scalars(query))

    async def count_pending_user_messages(
        self,
        session: AsyncSession,
        conversation_id: uuid.UUID,
        after_sequence: int,
    ) -> int:
        count = await session.scalar(
            select(func.count())
            .select_from(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.sender_type == SenderType.USER.value,
                Message.status.in_(_VISIBLE),
                Message.sequence_number > after_sequence,
            ),
        )
        return int(count or 0)

    async def count_unsummarized_visible_messages(
        self,
        session: AsyncSession,
        conversation_id: uuid.UUID,
        after_sequence: int,
    ) -> int:
        count = await session.scalar(
            select(func.count())
            .select_from(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.sender_type.in_(_SPEAKERS),
                Message.status.in_(_VISIBLE),
                Message.sequence_number > after_sequence,
                func.length(func.trim(Message.content)) > 0,
            ),
        )
        return int(count or 0)

    async def list_pending_user_messages(
        self,
        session: AsyncSession,
        conversation_id: uuid.UUID,
        after_sequence: int,
        *,
        limit: int,
    ) -> list[Message]:
        rows = await session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.sender_type == SenderType.USER.value,
                Message.status.in_(_VISIBLE),
                Message.sequence_number > after_sequence,
            )
            .order_by(Message.sequence_number.asc())
            .limit(limit),
        )
        return list(rows)

    async def list_visible_messages_in_range(
        self,
        session: AsyncSession,
        conversation_id: uuid.UUID,
        from_sequence: int,
        to_sequence: int,
    ) -> list[Message]:
        rows = await session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.sender_type.in_(_SPEAKERS),
                Message.status.in_(_VISIBLE),
                Message.sequence_number >= from_sequence,
                Message.sequence_number <= to_sequence,
            )
            .order_by(Message.sequence_number.asc()),
        )
        return list(rows)

    async def clear_for_conversations(self, session: AsyncSession, conversation_ids: list[uuid.UUID]) -> None:
        if not conversation_ids:
            return
        await session.execute(
            update(MemoryMaintenanceProgress)
            .where(MemoryMaintenanceProgress.conversation_id.in_(conversation_ids))
            .values(
                active_batch_id=None,
                active_batch_claimed_at=None,
                urgent=False,
            ),
        )