from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.updates.models import AppRelease


async def latest_android(session: AsyncSession) -> AppRelease | None:
    return await session.scalar(select(AppRelease).where(
        AppRelease.platform == "android", AppRelease.channel == "stable",
        AppRelease.published_at.is_not(None),
    ).order_by(AppRelease.version_code.desc()).limit(1))


async def android_release(session: AsyncSession, version_code: int) -> AppRelease | None:
    return await session.scalar(select(AppRelease).where(
        AppRelease.platform == "android", AppRelease.channel == "stable",
        AppRelease.version_code == version_code, AppRelease.published_at.is_not(None),
    ))


async def android_history(session: AsyncSession) -> list[AppRelease]:
    rows = await session.scalars(select(AppRelease).where(
        AppRelease.platform == "android", AppRelease.channel == "stable",
        AppRelease.published_at.is_not(None),
    ).order_by(AppRelease.version_code.desc()).limit(100))
    return list(rows)
