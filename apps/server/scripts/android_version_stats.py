"""Operator-only aggregate of registered Android device versions."""
import asyncio
import json

from sqlalchemy import func, select

from app.modules.notifications.models import UserDevice
from app.shared.database.session import dispose_engine, get_session_factory


async def main() -> None:
    try:
        async with get_session_factory()() as session:
            rows = await session.execute(select(UserDevice.app_version, func.count()).where(
                UserDevice.platform == "android", UserDevice.revoked_at.is_(None),
            ).group_by(UserDevice.app_version))
            print(json.dumps([{"app_version": version, "devices": count} for version, count in rows], ensure_ascii=False))
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
