import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text

from app.modules.conversation.domain.enums import SenderType
from app.modules.dialogue.services.turn_service import DialogueTurnService
from app.modules.identity.repositories.models import User
from app.modules.persona.api.schemas import InitializePersonaRequest
from app.modules.persona.services.persona_service import PersonaService
from app.modules.temporal.repositories.models import PersonaRoutine, RoutineObservation
from app.modules.temporal.services.routine_service import TemporalRoutineService
from app.shared.database.session import dispose_engine, get_engine, get_session_factory

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def database_ready():
    await dispose_engine()
    try:
        async with get_engine().connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:
        await dispose_engine()
        pytest.skip(f"PostgreSQL 不可用，跳过集成测试: {exc}")
    try:
        yield
    finally:
        await dispose_engine()


async def _seed_user_companion(database_ready: None) -> tuple[uuid.UUID, uuid.UUID]:
    factory = get_session_factory()
    async with factory() as session, session.begin():
        user = User(display_name="时序集成", timezone="Asia/Shanghai")
        session.add(user)
        await session.flush()
        from app.modules.identity.repositories.models import Companion

        companion = Companion(owner_user_id=user.id, name="时序陪伴")
        session.add(companion)
        await session.flush()
        return user.id, companion.id


async def test_routine_observation_idempotent_on_retry(database_ready: None) -> None:
    user_id, companion_id = await _seed_user_companion(database_ready)
    factory = get_session_factory()
    async with factory() as session, session.begin():
        await PersonaService().initialize(session, user_id, companion_id, InitializePersonaRequest())
    service = TemporalRoutineService()
    decision_id = uuid.uuid4()
    observed = datetime.now(UTC)
    async with factory() as session, session.begin():
        first = await service.record_turn_observation(
            session,
            companion_id=companion_id,
            decision_id=decision_id,
            event_type="user_interaction",
            observed_at=observed,
        )
        second = await service.record_turn_observation(
            session,
            companion_id=companion_id,
            decision_id=decision_id,
            event_type="user_interaction",
            observed_at=observed,
        )
        assert first is True
        assert second is False
        observations = list(
            await session.scalars(select(RoutineObservation).where(RoutineObservation.companion_id == companion_id))
        )
        assert len(observations) == 1


async def test_invalid_legacy_user_timezone_falls_back_without_changing_routine(database_ready: None) -> None:
    user_id, companion_id = await _seed_user_companion(database_ready)
    factory = get_session_factory()
    async with factory() as session, session.begin():
        await PersonaService().initialize(session, user_id, companion_id, InitializePersonaRequest())
        routine = await session.scalar(select(PersonaRoutine).where(PersonaRoutine.companion_id == companion_id))
        assert routine is not None
        stored_tz = routine.timezone
        user = await session.get(User, user_id)
        assert user is not None
        user.timezone = "Legacy/Not_A_Zone"
    service = TemporalRoutineService()
    async with factory() as session, session.begin():
        ctx = await service.build_context_for_turn(
            session,
            user_id=user_id,
            companion_id=companion_id,
            messages=[],
            mbti_type="INFP",
        )
        routine = await session.scalar(select(PersonaRoutine).where(PersonaRoutine.companion_id == companion_id))
        assert routine is not None
        assert routine.timezone == stored_tz
        assert ctx.timezone == "UTC"
        assert ctx.routine_timezone == stored_tz
        assert ctx.daypart is not None


async def test_user_timezone_change_keeps_companion_routine_timezone(database_ready: None) -> None:
    user_id, companion_id = await _seed_user_companion(database_ready)
    factory = get_session_factory()
    async with factory() as session, session.begin():
        await PersonaService().initialize(session, user_id, companion_id, InitializePersonaRequest())
        routine = await session.scalar(select(PersonaRoutine).where(PersonaRoutine.companion_id == companion_id))
        assert routine is not None
        stored_tz = routine.timezone
        user = await session.get(User, user_id)
        assert user is not None
        user.timezone = "America/New_York"
    service = TemporalRoutineService()
    async with factory() as session, session.begin():
        ctx = await service.build_context_for_turn(
            session,
            user_id=user_id,
            companion_id=companion_id,
            messages=[],
            mbti_type="INFP",
        )
        routine = await session.scalar(select(PersonaRoutine).where(PersonaRoutine.companion_id == companion_id))
        assert routine is not None
        assert routine.timezone == stored_tz
        assert ctx.timezone == "America/New_York"
        assert ctx.routine_timezone == stored_tz


async def test_turn_context_includes_temporal_for_user_and_proactive(database_ready: None) -> None:
    user_id, companion_id = await _seed_user_companion(database_ready)
    factory = get_session_factory()
    async with factory() as session, session.begin():
        await PersonaService().initialize(session, user_id, companion_id, InitializePersonaRequest())
        from app.modules.conversation.api.schemas import CreateConversationRequest
        from app.modules.conversation.services.conversation_service import ConversationService

        thread = await ConversationService().create_conversation(
            session, user_id, companion_id, CreateConversationRequest(),
        )
        conversation_id = thread.conversation.id
    turns = DialogueTurnService(
        personas=PersonaService(),
        adapter=AsyncMock(),
    )
    async with factory() as session, session.begin():
        from app.modules.state.services.state_service import StateService

        await StateService().initialize(session, user_id, companion_id)
    async with factory() as session:
        user_ctx = await turns._context(
            session,
            user_id,
            companion_id,
            conversation_id,
            current_message="你好",
            turn_kind="user",
        )
        proactive_ctx = await turns._context(
            session,
            user_id,
            companion_id,
            conversation_id,
            turn_kind="proactive",
        )
    assert user_ctx.temporal is not None
    assert proactive_ctx.temporal is not None
    assert user_ctx.decision_input(False)[1].content.find("temporal_context") >= 0
    assert proactive_ctx.decision_input(False)[1].content.find("temporal_context") >= 0