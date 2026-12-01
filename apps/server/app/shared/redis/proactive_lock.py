"""同一陪伴者的主动决策互斥。锁有过期时间，进程异常退出后可自行恢复。"""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from redis.asyncio import Redis

from app.config.settings import get_settings

logger = logging.getLogger(__name__)

# 与 worker job_timeout 一致。任务被杀掉后，锁最迟在这一时限后放开。
PROACTIVE_LOCK_TTL_SECONDS = 300

_RELEASE = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
end
return 0
"""


def _client() -> Redis:
    return Redis.from_url(get_settings().redis_url, socket_connect_timeout=1, socket_timeout=1)


@asynccontextmanager
async def try_proactive_lock(
    companion_id: uuid.UUID,
    *,
    client: Redis | None = None,
) -> AsyncIterator[bool]:
    """拿到锁才执行主动决策。拿不到或 Redis 不可用时不执行，避免打出两条主动消息。"""
    owns_client = client is None
    redis = client or _client()
    token = uuid.uuid4().hex
    key = f"proactive-lock:{companion_id}"
    acquired = False
    try:
        try:
            acquired = bool(await redis.set(key, token, nx=True, ex=PROACTIVE_LOCK_TTL_SECONDS))
        except Exception:
            logger.exception("proactive lock unavailable for %s", companion_id)
            acquired = False
        yield acquired
    finally:
        if acquired:
            try:
                await redis.eval(_RELEASE, 1, key, token)
            except Exception:
                logger.exception("proactive lock release failed for %s", companion_id)
        if owns_client:
            await redis.aclose()
