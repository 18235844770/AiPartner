import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.conversation.domain.enums import MessageStatus, SenderType
from app.modules.conversation.repositories.models import Message
from app.modules.dialogue.domain.enums import DecisionStatus, DialogueAction
from app.modules.dialogue.repositories.models import DialogueDecision


class DialogueRepository:
    async def proactive_count(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        since: datetime,
        *,
        exclude_id: uuid.UUID | None = None,
    ) -> int:
        conditions = [
            DialogueDecision.companion_id == companion_id,
            DialogueDecision.trigger_type == "proactive",
            DialogueDecision.created_at >= since,
        ]
        if exclude_id is not None:
            conditions.append(DialogueDecision.id != exclude_id)
        count = await session.scalar(
            select(func.count()).select_from(DialogueDecision).where(*conditions)
        )
        return count or 0

    async def list_recent_proactive(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        *,
        conversation_id: uuid.UUID | None = None,
        limit: int = 12,
    ) -> list[DialogueDecision]:
        conditions = [
            DialogueDecision.companion_id == companion_id,
            DialogueDecision.trigger_type == "proactive",
        ]
        if conversation_id is not None:
            conditions.append(DialogueDecision.conversation_id == conversation_id)
        statement = (
            select(DialogueDecision)
            .where(*conditions)
            .order_by(DialogueDecision.created_at.desc())
            .limit(limit)
        )
        return list((await session.execute(statement)).scalars().all())

    async def list_recent_delivered_proactive(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        *,
        conversation_id: uuid.UUID | None = None,
        limit: int = 12,
    ) -> list[DialogueDecision]:
        """已完成且关联消息已 completed 的主动 outreach，供去重/追问判断。"""
        conditions = [
            DialogueDecision.companion_id == companion_id,
            DialogueDecision.trigger_type == "proactive",
            DialogueDecision.status == DecisionStatus.COMPLETED.value,
            DialogueDecision.primary_action != DialogueAction.QUIET.value,
            DialogueDecision.result_message_id.isnot(None),
            Message.id == DialogueDecision.result_message_id,
            Message.status == MessageStatus.COMPLETED.value,
            Message.sender_type == SenderType.COMPANION.value,
        ]
        if conversation_id is not None:
            conditions.append(DialogueDecision.conversation_id == conversation_id)
        statement = (
            select(DialogueDecision)
            .join(Message, Message.id == DialogueDecision.result_message_id)
            .where(*conditions)
            .order_by(DialogueDecision.created_at.desc())
            .limit(limit)
        )
        return list((await session.execute(statement)).scalars().all())

    async def add(self, session: AsyncSession, decision: DialogueDecision) -> DialogueDecision:
        session.add(decision)
        await session.flush()
        return decision

    async def get_for_companion(
        self,
        session: AsyncSession,
        decision_id: uuid.UUID,
        companion_id: uuid.UUID,
    ) -> DialogueDecision | None:
        statement = select(DialogueDecision).where(
            DialogueDecision.id == decision_id,
            DialogueDecision.companion_id == companion_id,
        )
        return (await session.execute(statement)).scalar_one_or_none()

    async def find_by_trigger_message(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        message_id: uuid.UUID,
    ) -> DialogueDecision | None:
        statement = (
            select(DialogueDecision)
            .where(
                DialogueDecision.companion_id == companion_id,
                DialogueDecision.trigger_message_id == message_id,
            )
            .order_by(DialogueDecision.created_at.asc())
            .limit(1)
        )
        return (await session.execute(statement)).scalar_one_or_none()

    async def has_other_inflight_proactive(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        exclude_decision_id: uuid.UUID,
        *,
        now: datetime,
    ) -> bool:
        """别的主动回合已经写出气泡、还没收束。不算当前这条待发送决策。"""
        statement = (
            select(DialogueDecision.id)
            .where(
                DialogueDecision.companion_id == companion_id,
                DialogueDecision.trigger_type == "proactive",
                DialogueDecision.status == DecisionStatus.APPROVED.value,
                DialogueDecision.id != exclude_decision_id,
                DialogueDecision.result_message_id.is_not(None),
                DialogueDecision.created_at >= now - timedelta(minutes=10),
            )
            .limit(1)
        )
        return (await session.execute(statement)).scalar_one_or_none() is not None

    async def get_for_update(
        self,
        session: AsyncSession,
        decision_id: uuid.UUID,
        companion_id: uuid.UUID,
    ) -> DialogueDecision | None:
        statement = (
            select(DialogueDecision)
            .where(
                DialogueDecision.id == decision_id,
                DialogueDecision.companion_id == companion_id,
            )
            .with_for_update()
        )
        return (await session.execute(statement)).scalar_one_or_none()

    async def list_for_companion(self, session: AsyncSession, companion_id: uuid.UUID) -> list[DialogueDecision]:
        statement = (
            select(DialogueDecision)
            .where(DialogueDecision.companion_id == companion_id)
            .order_by(DialogueDecision.created_at.desc())
        )
        return list((await session.execute(statement)).scalars().all())

    async def ids_for_conversation(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> list[uuid.UUID]:
        statement = select(DialogueDecision.id).where(
            DialogueDecision.companion_id == companion_id,
            DialogueDecision.conversation_id == conversation_id,
        )
        return list((await session.execute(statement)).scalars().all())

    async def delete_for_conversation(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> None:
        await session.execute(
            delete(DialogueDecision).where(
                DialogueDecision.companion_id == companion_id,
                DialogueDecision.conversation_id == conversation_id,
            )
        )
