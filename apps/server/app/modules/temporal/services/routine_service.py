"""作息持久化、观察和与回合同事务的适应。"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.conversation.domain.enums import MessageStatus, SenderType
from app.modules.conversation.repositories.models import Message
from app.modules.identity.repositories.user_repository import UserRepository
from app.modules.temporal.domain.clock import daypart_at
from app.modules.temporal.domain.routine import (
    RoutineSegment,
    adapt_segment_from_observations,
    initialize_baseline_profile,
    observation_weight_for,
    profile_from_json,
    profile_to_json,
    segment_for_daypart,
)
from app.modules.temporal.domain.timezone_util import resolve_timezone
from app.modules.temporal.repositories.models import PersonaRoutine, RoutineAdaptation, RoutineObservation
from app.modules.temporal.repositories.routine_repository import RoutineRepository
from app.modules.temporal.services.context_builder import TemporalContext, build_temporal_context
from app.modules.temporal.services.timeline import (
    TimelineMessage,
    compute_interaction_timestamps,
    message_is_proactive,
)

logger = logging.getLogger(__name__)

_VISIBLE = {MessageStatus.RECORDED.value, MessageStatus.COMPLETED.value}
_SPEAKERS = {SenderType.USER.value, SenderType.COMPANION.value}

_OBSERVATION_SIGNAL = {
    "user_interaction": 0.85,
    "companion_expression": 0.72,
}


class TemporalRoutineService:
    def __init__(
        self,
        routines: RoutineRepository | None = None,
        users: UserRepository | None = None,
    ) -> None:
        self._routines = routines or RoutineRepository()
        self._users = users or UserRepository()

    async def ensure_initialized(
        self,
        session: AsyncSession,
        *,
        companion_id: uuid.UUID,
        owner_user_id: uuid.UUID,
        mbti_type: str,
        core_traits: dict[str, object] | None = None,
        communication_preferences: dict[str, object] | None = None,
        behavior_traits: dict[str, object] | None = None,
        initial_routine_timezone: str | None = None,
    ) -> PersonaRoutine:
        if session.in_transaction():
            return await self._ensure_initialized(
                session,
                companion_id=companion_id,
                owner_user_id=owner_user_id,
                mbti_type=mbti_type,
                core_traits=core_traits,
                communication_preferences=communication_preferences,
                behavior_traits=behavior_traits,
                initial_routine_timezone=initial_routine_timezone,
            )
        async with session.begin():
            return await self._ensure_initialized(
                session,
                companion_id=companion_id,
                owner_user_id=owner_user_id,
                mbti_type=mbti_type,
                core_traits=core_traits,
                communication_preferences=communication_preferences,
                behavior_traits=behavior_traits,
                initial_routine_timezone=initial_routine_timezone,
            )

    async def _ensure_initialized(
        self,
        session: AsyncSession,
        *,
        companion_id: uuid.UUID,
        owner_user_id: uuid.UUID,
        mbti_type: str,
        core_traits: dict[str, object] | None = None,
        communication_preferences: dict[str, object] | None = None,
        behavior_traits: dict[str, object] | None = None,
        initial_routine_timezone: str | None = None,
    ) -> PersonaRoutine:
        existing = await self._routines.get_for_companion(session, companion_id, for_update=False)
        if existing is not None:
            return existing
        locked = await self._routines.get_for_companion(session, companion_id, for_update=True)
        if locked is not None:
            return locked
        user = await self._users.get(session, owner_user_id)
        routine_timezone = initial_routine_timezone or (user.timezone if user is not None else "UTC")
        profile = initialize_baseline_profile(
            mbti_type=mbti_type,
            routine_timezone=routine_timezone,
            core_traits=core_traits,
            communication_preferences=communication_preferences,
            behavior_traits=behavior_traits,
        )
        routine = PersonaRoutine(
            companion_id=companion_id,
            timezone=routine_timezone,
            baseline_profile=profile_to_json(profile),
            adapted_profile=None,
            confidence=Decimal("0.000"),
            version=1,
        )
        try:
            async with session.begin_nested():
                return await self._routines.add_routine(session, routine)
        except IntegrityError:
            existing = await self._routines.get_for_companion(session, companion_id)
            if existing is None:
                raise
            return existing

    async def build_context_for_turn(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        messages: list[Message],
        mbti_type: str,
        core_traits: dict[str, object] | None = None,
        communication_preferences: dict[str, object] | None = None,
        behavior_traits: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> TemporalContext:
        if session.in_transaction():
            return await self._build_context_for_turn(
                session,
                user_id=user_id,
                companion_id=companion_id,
                messages=messages,
                mbti_type=mbti_type,
                core_traits=core_traits,
                communication_preferences=communication_preferences,
                behavior_traits=behavior_traits,
                now=now,
            )
        async with session.begin():
            return await self._build_context_for_turn(
                session,
                user_id=user_id,
                companion_id=companion_id,
                messages=messages,
                mbti_type=mbti_type,
                core_traits=core_traits,
                communication_preferences=communication_preferences,
                behavior_traits=behavior_traits,
                now=now,
            )

    async def _build_context_for_turn(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        messages: list[Message],
        mbti_type: str,
        core_traits: dict[str, object] | None = None,
        communication_preferences: dict[str, object] | None = None,
        behavior_traits: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> TemporalContext:
        moment = now or datetime.now(UTC)
        routine_row = await self._routines.get_for_companion(session, companion_id, for_update=False)
        if routine_row is None:
            routine_row = await self._ensure_initialized(
                session,
                companion_id=companion_id,
                owner_user_id=user_id,
                mbti_type=mbti_type,
                core_traits=core_traits,
                communication_preferences=communication_preferences,
                behavior_traits=behavior_traits,
            )
        user = await self._users.get(session, user_id)
        user_timezone = resolve_timezone(user.timezone if user is not None else None)
        routine_timezone = resolve_timezone(routine_row.timezone)
        timeline = [
            TimelineMessage(
                sender_type=item.sender_type,
                created_at=item.created_at,
                is_proactive=message_is_proactive(item.metadata_),
            )
            for item in messages
            if item.status in _VISIBLE and item.sender_type in _SPEAKERS
        ]
        stamps = compute_interaction_timestamps(timeline)
        baseline = profile_from_json(routine_row.baseline_profile)
        adapted = profile_from_json(routine_row.adapted_profile) if routine_row.adapted_profile else None
        return build_temporal_context(
            now=moment,
            user_timezone=user_timezone,
            routine_timezone=routine_timezone,
            interaction=stamps,
            routine_baseline=baseline,
            routine_adapted=adapted,
            routine_confidence=routine_row.confidence,
        )

    async def record_turn_observation(
        self,
        session: AsyncSession,
        *,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
        event_type: str,
        observed_at: datetime,
        source: str = "dialogue",
    ) -> bool:
        if session.in_transaction():
            return await self._record_turn_observation(
                session,
                companion_id=companion_id,
                decision_id=decision_id,
                event_type=event_type,
                observed_at=observed_at,
                source=source,
            )
        async with session.begin():
            return await self._record_turn_observation(
                session,
                companion_id=companion_id,
                decision_id=decision_id,
                event_type=event_type,
                observed_at=observed_at,
                source=source,
            )

    async def _record_turn_observation(
        self,
        session: AsyncSession,
        *,
        companion_id: uuid.UUID,
        decision_id: uuid.UUID,
        event_type: str,
        observed_at: datetime,
        source: str = "dialogue",
    ) -> bool:
        weight = observation_weight_for(event_type=event_type, source=source)
        if weight == 0:
            return False
        routine = await self._routines.get_for_companion(session, companion_id, for_update=True)
        if routine is None:
            return False
        time_segment = self.segment_at(observed_at, routine.timezone)
        idempotency_key = f"routine-obs:{decision_id}:{event_type}"
        if await self._routines.find_observation(session, companion_id, idempotency_key) is not None:
            return False
        inserted = await self._routines.try_add_observation(
            session,
            RoutineObservation(
                companion_id=companion_id,
                observed_at=observed_at,
                time_segment=time_segment.value,
                event_type=event_type,
                signal_weight=weight,
                source=source,
                confidence=Decimal("0.700"),
                idempotency_key=idempotency_key,
            ),
        )
        if not inserted:
            return False
        baseline = profile_from_json(routine.baseline_profile)
        adapted = profile_from_json(routine.adapted_profile) if routine.adapted_profile else baseline
        sample_count = await self._routines.count_segment_observations(session, companion_id, time_segment.value)
        observed_value = _OBSERVATION_SIGNAL.get(event_type, 0.65)
        previous = adapted.segments[time_segment].activity_tendency
        updated = adapt_segment_from_observations(
            profile=adapted,
            baseline=baseline,
            segment=time_segment,
            observed_value=observed_value,
            sample_count=sample_count,
            signal_weight=weight,
            alpha=Decimal("0.15"),
            confidence_k=10,
        )
        new_value = updated.segments[time_segment].activity_tendency
        if abs(new_value - previous) < 0.0005:
            return True
        routine.adapted_profile = profile_to_json(updated)
        routine.confidence = min(Decimal("1.000"), routine.confidence + Decimal("0.05"))
        routine.version += 1
        await self._routines.add_adaptation(
            session,
            RoutineAdaptation(
                companion_id=companion_id,
                segment=time_segment.value,
                previous_value=Decimal(str(round(previous, 3))),
                new_value=Decimal(str(round(new_value, 3))),
                adaptation_reason=f"{event_type} observation",
                sample_count=sample_count,
                created_at=datetime.now(UTC),
            ),
        )
        logger.info("routine adapted companion=%s segment=%s", companion_id, time_segment.value)
        return True

    def segment_at(self, moment: datetime, timezone: str) -> RoutineSegment:
        return segment_for_daypart(daypart_at(moment, resolve_timezone(timezone)))