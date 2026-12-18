import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.main import create_app
from app.modules.infrastructure.api.schemas import CreateBackgroundTaskRequest
from app.modules.infrastructure.domain.enums import BackgroundTaskType
from app.modules.infrastructure.services.background_task_service import BackgroundTaskService
from app.modules.infrastructure.services.task_executor import TaskExecutor
from app.modules.memory.domain.enums import MemoryType
from app.modules.memory.domain.extraction import ExtractionCategory, MemoryWriteAction
from app.modules.memory.domain.maintenance import (
    BatchAssessment,
    BatchExtractedMemory,
    MaintenanceOutput,
    MaintenanceTrigger,
)
from app.modules.memory.repositories.maintenance_repository import MemoryMaintenanceRepository
from app.modules.memory.services.maintenance import MemoryMaintenanceService
from app.modules.memory.services.maintenance_schedule import MemoryMaintenanceSchedule
from app.shared.database.session import dispose_engine, get_engine, get_session_factory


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


class _MaintenanceModel:
    def __init__(self, output: MaintenanceOutput) -> None:
        self.output = output
        self.calls = 0

    async def complete_structured(self, task: object, messages: list[object], result_type: object, scope: object) -> MaintenanceOutput:
        del task, messages, result_type, scope
        self.calls += 1
        return self.output


async def _seed_user_conversation() -> tuple[str, str, str, str]:
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        user = await client.post("/api/users", json={"display_name": "批量记忆用户"})
        user_id = user.json()["id"]
        companion = await client.post(f"/api/users/{user_id}/companions", json={"name": "批量陪伴"})
        companion_id = companion.json()["id"]
        conversation = await client.post(
            f"/api/users/{user_id}/companions/{companion_id}/conversations",
            json={"title": "批量记忆会话"},
        )
        conversation_id = conversation.json()["id"]
    return user_id, companion_id, conversation_id, str(uuid.uuid4())


@pytest.mark.asyncio
async def test_maintenance_merged_call_writes_memory_scores_and_summary(database_ready: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORY_MAINTENANCE_BATCH_ENABLED", "true")
    from app.config.settings import get_settings

    get_settings.cache_clear()
    user_id, companion_id, conversation_id, _ = await _seed_user_conversation()
    message_ids: list[str] = []
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for content in ["我喜欢喝冰美式", "周末想去书店", "记住我过敏花生"]:
            response = await client.post(
                f"/api/users/{user_id}/companions/{companion_id}/conversations/{conversation_id}/messages",
                json={"sender_type": "user", "content": content},
            )
            message_ids.append(response.json()["id"])
    batch_id = uuid.uuid4()
    async with get_session_factory()() as session:
        async with session.begin():
            for message_id in message_ids:
                await MemoryMaintenanceSchedule().mark_pending(
                    session,
                    user_id=uuid.UUID(user_id),
                    companion_id=uuid.UUID(companion_id),
                    conversation_id=uuid.UUID(conversation_id),
                    message_id=uuid.UUID(message_id),
                )
            progress = await MemoryMaintenanceRepository().get_for_conversation(session, uuid.UUID(conversation_id))
            assert progress is not None
            progress.active_batch_id = batch_id
            progress.active_batch_claimed_at = datetime.now(UTC)
            created = await BackgroundTaskService().create(
                session,
                CreateBackgroundTaskRequest(
                    user_id=uuid.UUID(user_id),
                    companion_id=uuid.UUID(companion_id),
                    task_type=BackgroundTaskType.MEMORY_MAINTENANCE,
                    task_key=f"memory-maintenance:{conversation_id}:{batch_id}",
                    queue_name="memory",
                    payload={
                        "user_id": user_id,
                        "conversation_id": conversation_id,
                        "batch_id": str(batch_id),
                        "trigger": MaintenanceTrigger.USER_THRESHOLD.value,
                        "user_from_sequence": 1,
                        "user_to_sequence": 3,
                        "visible_from_sequence": 1,
                        "visible_to_sequence": 3,
                        "user_message_ids": message_ids,
                    },
                    max_retries=2,
                    scheduled_at=datetime.now(UTC),
                ),
            )
    output = MaintenanceOutput(
        memories=[
            BatchExtractedMemory(
                action=MemoryWriteAction.CREATE,
                memory_type=MemoryType.SEMANTIC,
                category=ExtractionCategory.PREFERENCE,
                explicit=True,
                content="用户喜欢冰美式",
                summary="喜欢冰美式",
                source_message_ids=[uuid.UUID(message_ids[0])],
                assessment=BatchAssessment(
                    importance=Decimal("0.7"),
                    stability=Decimal("0.6"),
                    repetition=Decimal("0.3"),
                    relatedness=Decimal("0.5"),
                    freshness=Decimal("1.0"),
                    confidence=Decimal("0.9"),
                    relevance=Decimal("0.8"),
                    reason="明确偏好",
                ),
            )
        ],
        summary="聊饮品与周末安排",
        open_threads=[],
    )
    model = _MaintenanceModel(output)
    service = MemoryMaintenanceService(adapter=model)

    async def handler(session: object, task: object) -> dict[str, object]:
        payload = task.payload
        return await service.process(
            session,  # type: ignore[arg-type]
            user_id=uuid.UUID(str(payload["user_id"])),
            companion_id=task.companion_id,
            conversation_id=uuid.UUID(str(payload["conversation_id"])),
            batch_id=uuid.UUID(str(payload["batch_id"])),
            task_id=task.id,
        )

    result = await TaskExecutor().execute(created.task.id, "worker-test", {BackgroundTaskType.MEMORY_MAINTENANCE.value: handler})
    assert model.calls == 1
    assert result["created"] == 1
    assert result["evaluated"] == 1
    async with get_engine().connect() as connection:
        memories = await connection.scalar(text("SELECT count(*) FROM memories WHERE companion_id = :companion_id"), {"companion_id": companion_id})
        scores = await connection.scalar(text("SELECT count(*) FROM memories WHERE companion_id = :companion_id AND importance <> 50"), {"companion_id": companion_id})
        summary = await connection.scalar(
            text("SELECT summary FROM working_memories WHERE conversation_id = :conversation_id"),
            {"conversation_id": conversation_id},
        )
    assert int(memories or 0) >= 1
    assert int(scores or 0) >= 1
    assert summary == "聊饮品与周末安排"
    get_settings.cache_clear()