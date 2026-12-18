import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.infrastructure.domain.enums import BackgroundTaskStatus
from app.modules.infrastructure.repositories.models import BackgroundTask, ModelCallLog, ModelConfig


class ModelConfigRepository:
    async def disable_deepseek(self, session: AsyncSession, now: datetime) -> None:
        await session.execute(
            update(ModelConfig)
            .where(
                (ModelConfig.provider == "deepseek") | ModelConfig.model_name.ilike("deepseek%"),
                ModelConfig.is_enabled.is_(True),
            )
            .values(is_enabled=False, is_default=False, updated_at=now)
        )

    async def add(self, session: AsyncSession, config: ModelConfig) -> ModelConfig:
        session.add(config)
        await session.flush()
        return config

    async def get(self, session: AsyncSession, config_id: uuid.UUID) -> ModelConfig | None:
        return await session.get(ModelConfig, config_id)

    async def list_all(self, session: AsyncSession) -> list[ModelConfig]:
        statement = select(ModelConfig).order_by(ModelConfig.config_key.asc(), ModelConfig.version.desc())
        return list((await session.execute(statement)).scalars().all())

    async def lock_latest(self, session: AsyncSession, config_key: str) -> ModelConfig | None:
        statement = (
            select(ModelConfig)
            .where(ModelConfig.config_key == config_key)
            .order_by(ModelConfig.version.desc())
            .limit(1)
            .with_for_update()
        )
        return (await session.execute(statement)).scalar_one_or_none()

    async def lock_version(self, session: AsyncSession, config_key: str, version: int) -> ModelConfig | None:
        statement = (
            select(ModelConfig)
            .where(ModelConfig.config_key == config_key, ModelConfig.version == version)
            .with_for_update()
        )
        return (await session.execute(statement)).scalar_one_or_none()

    async def get_default(self, session: AsyncSession, task_type: str) -> ModelConfig | None:
        statement = select(ModelConfig).where(
            ModelConfig.task_type == task_type,
            ModelConfig.is_enabled.is_(True),
            ModelConfig.is_default.is_(True),
        )
        return (await session.execute(statement)).scalar_one_or_none()

    async def lock_default(self, session: AsyncSession, task_type: str) -> ModelConfig | None:
        statement = (
            select(ModelConfig)
            .where(
                ModelConfig.task_type == task_type,
                ModelConfig.is_enabled.is_(True),
                ModelConfig.is_default.is_(True),
            )
            .with_for_update()
        )
        return (await session.execute(statement)).scalar_one_or_none()


class BackgroundTaskRepository:
    async def lock_expired_proactive(
        self, session: AsyncSession, cutoff: datetime, limit: int,
    ) -> list[BackgroundTask]:
        return list(await session.scalars(select(BackgroundTask).where(
            BackgroundTask.task_type == "proactive_check",
            BackgroundTask.status.in_(("queued", "running")), BackgroundTask.dispatched_at < cutoff,
            (BackgroundTask.locked_at.is_(None)) | (BackgroundTask.locked_at < cutoff),
        ).order_by(BackgroundTask.dispatched_at).limit(limit).with_for_update(skip_locked=True)))

    async def add(self, session: AsyncSession, task: BackgroundTask) -> BackgroundTask:
        session.add(task)
        await session.flush()
        return task

    async def get(self, session: AsyncSession, task_id: uuid.UUID) -> BackgroundTask | None:
        return await session.get(BackgroundTask, task_id)

    async def lock(self, session: AsyncSession, task_id: uuid.UUID) -> BackgroundTask | None:
        statement = select(BackgroundTask).where(BackgroundTask.id == task_id).with_for_update()
        return (await session.execute(statement)).scalar_one_or_none()

    async def lock_by_key(self, session: AsyncSession, task_key: str) -> BackgroundTask | None:
        statement = select(BackgroundTask).where(BackgroundTask.task_key == task_key).with_for_update()
        return (await session.execute(statement)).scalar_one_or_none()

    async def list_recent_by_companion(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        limit: int,
    ) -> list[BackgroundTask]:
        statement = (
            select(BackgroundTask)
            .where(BackgroundTask.companion_id == companion_id)
            .order_by(BackgroundTask.created_at.desc(), BackgroundTask.id.desc())
            .limit(limit)
        )
        return list((await session.execute(statement)).scalars().all())

    async def list_due_ids(self, session: AsyncSession, now: datetime, limit: int) -> list[uuid.UUID]:
        statement = (
            select(BackgroundTask.id)
            .where(
                BackgroundTask.status.in_(
                    (BackgroundTaskStatus.PENDING.value, BackgroundTaskStatus.RETRYING.value)
                ),
                BackgroundTask.dispatched_at.is_(None),
                BackgroundTask.scheduled_at <= now,
            )
            .order_by(BackgroundTask.scheduled_at.asc(), BackgroundTask.created_at.asc())
            .limit(limit)
        )
        return list((await session.execute(statement)).scalars().all())


class ModelCallLogRepository:
    async def add(self, session: AsyncSession, log: ModelCallLog) -> ModelCallLog:
        session.add(log)
        await session.flush()
        return log

    async def list_recent_by_companion(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        limit: int,
    ) -> list[ModelCallLog]:
        statement = (
            select(ModelCallLog)
            .where(ModelCallLog.companion_id == companion_id)
            .order_by(ModelCallLog.created_at.desc(), ModelCallLog.id.desc())
            .limit(limit)
        )
        return list((await session.execute(statement)).scalars().all())

    async def list_by_trace(self, session: AsyncSession, trace_id: uuid.UUID) -> list[ModelCallLog]:
        statement = (
            select(ModelCallLog)
            .where(ModelCallLog.trace_id == trace_id)
            .order_by(ModelCallLog.created_at.asc())
        )
        return list((await session.execute(statement)).scalars().all())

    async def get(self, session: AsyncSession, log_id: uuid.UUID) -> ModelCallLog | None:
        return await session.get(ModelCallLog, log_id)

    async def attach_decision(self, session: AsyncSession, trace_id: uuid.UUID, decision_id: uuid.UUID) -> None:
        await session.execute(
            update(ModelCallLog)
            .where(ModelCallLog.trace_id == trace_id, ModelCallLog.dialogue_decision_id.is_(None))
            .values(dialogue_decision_id=decision_id)
        )

    async def unlink_decisions(self, session: AsyncSession, decision_ids: list[uuid.UUID]) -> None:
        if not decision_ids:
            return
        await session.execute(
            update(ModelCallLog)
            .where(ModelCallLog.dialogue_decision_id.in_(decision_ids))
            .values(dialogue_decision_id=None)
        )

    async def expire_details(self, session: AsyncSession, now: datetime) -> None:
        await session.execute(
            update(ModelCallLog)
            .where(ModelCallLog.detail_retained_until.is_not(None), ModelCallLog.detail_retained_until < now)
            .values(
                prompt_snapshot=None,
                messages_snapshot=None,
                response_snapshot=None,
                detail_retained_until=None,
            )
        )
