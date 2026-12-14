"""按周期评估要不要主动联系。检查本身不绕过交流决策。"""

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config.settings import get_settings
from app.modules.conversation.services.conversation_service import ConversationService
from app.modules.dialogue.api.stream_schemas import MessageCompleted, TurnCompleted, TurnFailed
from app.modules.dialogue.domain.proactive import schedule_bucket
from app.modules.dialogue.services.proactive_eligibility import evaluate_proactive_eligibility
from app.modules.dialogue.services.turn_service import DialogueTurnService
from app.modules.identity.services.identity_service import IdentityService
from app.modules.identity.services.companion_setup import CompanionSetupService
from app.modules.infrastructure.api.schemas import CreateBackgroundTaskRequest
from app.modules.infrastructure.domain.enums import BackgroundTaskType
from app.modules.infrastructure.services.background_task_service import BackgroundTaskService
from app.modules.state.services.state_service import StateService
from app.shared.database.session import get_session_factory

logger = logging.getLogger(__name__)

_SCHEDULE_LIMIT = 50


class ProactiveCheckService:
    def __init__(
        self,
        turns: DialogueTurnService | None = None,
        states: StateService | None = None,
        conversations: ConversationService | None = None,
        identity: IdentityService | None = None,
        tasks: BackgroundTaskService | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self._turns = turns or DialogueTurnService()
        self._states = states or StateService()
        self._conversations = conversations or ConversationService()
        self._identity = identity or IdentityService()
        self._tasks = tasks or BackgroundTaskService()
        self._session_factory = session_factory or get_session_factory()

    async def check(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        now: datetime | None = None,
        task_id: uuid.UUID | None = None,
    ) -> dict[str, object]:
        if session.in_transaction():
            result = await self._check(session, user_id=user_id, companion_id=companion_id, now=now or datetime.now(UTC))
        else:
            async with session.begin():
                result = await self._check(session, user_id=user_id, companion_id=companion_id, now=now or datetime.now(UTC))
        if isinstance(result, uuid.UUID):
            return await self._run_proactive_turn(user_id, companion_id, result, task_id=task_id, now=now)
        return result

    async def schedule_due(self, *, now: datetime | None = None, limit: int = _SCHEDULE_LIMIT) -> int:
        moment = now or datetime.now(UTC)
        bucket = schedule_bucket(moment)
        async with self._session_factory() as session:
            async with session.begin():
                if get_settings().multi_user_enabled:
                    targets = await CompanionSetupService().claim_reviews(session, moment, limit)
                else:
                    targets = await self._states.list_active_owners(session, limit)
                created = 0
                for companion_id, user_id in targets:
                    result = await self._tasks.create(
                        session,
                        CreateBackgroundTaskRequest(
                            user_id=user_id,
                            companion_id=companion_id,
                            task_type=BackgroundTaskType.PROACTIVE_CHECK,
                            task_key=f"proactive-check:{companion_id}:{bucket}",
                            queue_name="dialogue",
                            payload={"user_id": str(user_id)},
                            max_retries=2,
                            scheduled_at=moment,
                        ),
                    )
                    if result.created:
                        created += 1
        if created:
            logger.info("scheduled %s proactive checks", created)
        return created

    async def _check(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        now: datetime,
    ) -> dict[str, object] | uuid.UUID:
        eligibility = await evaluate_proactive_eligibility(
            session,
            user_id=user_id,
            companion_id=companion_id,
            conversation_id=None,
            now=now,
            identity=self._identity,
            states=self._states,
            conversations=self._conversations,
        )
        if not eligibility.allowed or eligibility.conversation_id is None:
            checked = eligibility.checked
            return {"checked": checked, "sent": False, "reason": eligibility.reason or "missing_conversation"}
        return eligibility.conversation_id

    async def _run_proactive_turn(
        self,
        user_id: uuid.UUID,
        companion_id: uuid.UUID,
        conversation_id: uuid.UUID,
        *,
        task_id: uuid.UUID | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        outcome = "quiet"
        sent = False
        async with self._session_factory() as turn_session:
            async for event in self._turns.iter_proactive_turn(
                turn_session,
                user_id,
                companion_id,
                conversation_id,
                managed_decision_id=task_id,
                now=now,
            ):
                if isinstance(event, MessageCompleted):
                    sent = True
                elif isinstance(event, TurnCompleted):
                    outcome = event.outcome
                    sent = sent or event.outcome == "replied"
                elif isinstance(event, TurnFailed):
                    outcome = "failed"
        logger.info("proactive check for companion %s outcome %s", companion_id, outcome)
        return {"checked": True, "sent": sent, "outcome": outcome}
