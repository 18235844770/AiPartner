import logging
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config.settings import get_settings
from app.shared.exceptions.errors import UnavailableError

logger = logging.getLogger(__name__)


def connection() -> Redis:
    return Redis.from_url(get_settings().redis_url, socket_timeout=1, socket_connect_timeout=1)


def key(user_id: UUID, device_id: str) -> str:
    return f"companion:notification-presence:{user_id}:{device_id}"


async def update_presence(user_id: UUID, device_id: str, active: bool) -> None:
    try:
        async with connection() as redis:
            if active:
                await redis.set(key(user_id, device_id), "1", ex=45)
            else:
                await redis.delete(key(user_id, device_id))
    except RedisError as exc:
        raise UnavailableError("聊天活跃状态暂时无法同步") from exc


async def is_chat_active(user_id: UUID, device_id: str) -> bool:
    try:
        async with connection() as redis:
            return bool(await redis.exists(key(user_id, device_id)))
    except RedisError:
        logger.warning("notification presence temporarily unavailable")
        return False
