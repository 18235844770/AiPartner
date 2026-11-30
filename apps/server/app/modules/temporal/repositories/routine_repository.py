import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.temporal.repositories.models import PersonaRoutine, RoutineAdaptation, RoutineObservation


class RoutineRepository:
    async def get_for_companion(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> PersonaRoutine | None:
        statement = select(PersonaRoutine).where(PersonaRoutine.companion_id == companion_id)
        if for_update:
            statement = statement.with_for_update()
        return await session.scalar(statement)

    async def add_routine(self, session: AsyncSession, routine: PersonaRoutine) -> PersonaRoutine:
        session.add(routine)
        await session.flush()
        return routine

    async def find_observation(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        idempotency_key: str,
    ) -> RoutineObservation | None:
        return await session.scalar(
            select(RoutineObservation).where(
                RoutineObservation.companion_id == companion_id,
                RoutineObservation.idempotency_key == idempotency_key,
            )
        )

    async def try_add_observation(
        self,
        session: AsyncSession,
        observation: RoutineObservation,
    ) -> bool:
        try:
            async with session.begin_nested():
                session.add(observation)
                await session.flush()
            return True
        except IntegrityError:
            return False

    async def add_adaptation(self, session: AsyncSession, adaptation: RoutineAdaptation) -> RoutineAdaptation:
        session.add(adaptation)
        await session.flush()
        return adaptation

    async def count_segment_observations(
        self,
        session: AsyncSession,
        companion_id: uuid.UUID,
        segment: str,
    ) -> int:
        from sqlalchemy import func as sqlfunc

        value = await session.scalar(
            select(sqlfunc.count())
            .select_from(RoutineObservation)
            .where(
                RoutineObservation.companion_id == companion_id,
                RoutineObservation.signal_weight > 0,
                RoutineObservation.time_segment == segment,
            )
        )
        return int(value or 0)