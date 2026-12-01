"""主动决策锁：同一陪伴者同时只有一个任务能往下走，锁会过期并在结束后放开。"""

import uuid
from contextlib import asynccontextmanager

from app.modules.infrastructure.worker import check_proactive_task
from app.shared.redis.proactive_lock import PROACTIVE_LOCK_TTL_SECONDS, try_proactive_lock


class _Redis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expirations: dict[str, int] = {}
        self.closed = False

    async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool | None:
        if nx and key in self.values:
            return None
        self.values[key] = value
        if ex is not None:
            self.expirations[key] = ex
        return True

    async def eval(self, script: str, count: int, key: str, token: str) -> int:
        del script, count
        if self.values.get(key) == token:
            del self.values[key]
            return 1
        return 0

    async def aclose(self) -> None:
        self.closed = True


async def test_proactive_lock_is_exclusive_and_releases() -> None:
    redis = _Redis()
    companion_id = uuid.uuid4()
    async with try_proactive_lock(companion_id, client=redis) as first:  # type: ignore[arg-type]
        assert first is True
        assert redis.expirations[f"proactive-lock:{companion_id}"] == PROACTIVE_LOCK_TTL_SECONDS
        async with try_proactive_lock(companion_id, client=redis) as second:  # type: ignore[arg-type]
            assert second is False
        assert f"proactive-lock:{companion_id}" in redis.values
    assert f"proactive-lock:{companion_id}" not in redis.values
    async with try_proactive_lock(companion_id, client=redis) as third:  # type: ignore[arg-type]
        assert third is True


async def test_single_user_proactive_task_stops_when_the_lock_is_held(monkeypatch) -> None:
    companion_id = uuid.uuid4()

    @asynccontextmanager
    async def deny(target):
        assert target == companion_id
        yield False

    monkeypatch.setattr("app.modules.infrastructure.worker.try_proactive_lock", deny)
    task = type(
        "Task",
        (),
        {"companion_id": companion_id, "payload": {"user_id": str(uuid.uuid4())}, "id": uuid.uuid4()},
    )()
    result = await check_proactive_task(None, task)
    assert result == {"checked": False, "sent": False, "reason": "companion_busy"}
