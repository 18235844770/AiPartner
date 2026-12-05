from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query, Response
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import get_settings
from app.modules.updates import repository
from app.modules.updates.schemas import ReleaseMetadata, UpdateCheckResponse
from app.modules.updates.service import evaluate_update
from app.shared.database.session import get_session

router = APIRouter(prefix="/updates/android", tags=["updates"])
Session = Annotated[AsyncSession, Depends(get_session)]


def resolve_apk(storage: Path, version_code: int, size: int) -> Path:
    root = storage.resolve()
    path = root / f"android-{version_code}.apk"
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        raise FileNotFoundError(path)
    return path


@router.get("/check")
async def check_update(version_code: Annotated[int, Query(gt=0, le=2100000000)],
                       session: Session, response: Response) -> UpdateCheckResponse:
    response.headers["Cache-Control"] = "no-store"
    release = await repository.latest_android(session)
    return evaluate_update(version_code, ReleaseMetadata.model_validate(release) if release else None)


@router.get("/{version_code}/apk")
async def download_apk(version_code: Annotated[int, PathParam(gt=0, le=2100000000)], session: Session) -> FileResponse:
    release = await repository.android_release(session, version_code)
    if release is None:
        raise HTTPException(404, "版本未发布")
    try:
        path = resolve_apk(get_settings().apk_storage_dir, version_code, release.apk_size)
    except FileNotFoundError as exc:
        raise HTTPException(503, "安装包暂不可用") from exc
    return FileResponse(path, media_type="application/vnd.android.package-archive",
                        filename=path.name, headers={"Cache-Control": "no-store"})


@router.get("/history")
async def release_history(session: Session, response: Response) -> list[ReleaseMetadata]:
    response.headers["Cache-Control"] = "no-store"
    return [ReleaseMetadata.model_validate(item) for item in await repository.android_history(session)]
