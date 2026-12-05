from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.modules.updates.schemas import ReleaseMetadata
from app.modules.updates.service import evaluate_update
from app.modules.updates.router import resolve_apk, router
from app.shared.database.session import get_session
from app.modules.updates.publication import inspect_badging


def release(minimum: int = 1) -> ReleaseMetadata:
    return ReleaseMetadata(version_code=2, version_name="0.2.0", minimum_version_code=minimum,
                           release_notes="更新", apk_size=123, sha256="a" * 64,
                           published_at=datetime.now(UTC))


@pytest.mark.parametrize("current,minimum,expected", [(1, 1, "optional"), (1, 2, "required"),
                                                    (2, 2, "none"), (3, 2, "none")])
def test_update_policy(current, minimum, expected):
    result = evaluate_update(current, release(minimum))
    assert result.status == expected
    assert result.latest.version_code == 2


def test_no_release():
    assert evaluate_update(1, None).status == "none"


@pytest.mark.parametrize("change", [{"minimum_version_code": 3}, {"sha256": "bad"}, {"apk_size": 0}, {"apk_size": 1073741825}])
def test_invalid_release(change):
    with pytest.raises(ValueError):
        ReleaseMetadata.model_validate({**release().model_dump(), **change})


def test_apk_file_is_bound_to_version_and_size(tmp_path):
    apk = tmp_path / "android-2.apk"
    apk.write_bytes(b"abc")
    assert resolve_apk(tmp_path, 2, 3) == apk
    with pytest.raises(FileNotFoundError):
        resolve_apk(tmp_path, 3, 3)
    with pytest.raises(FileNotFoundError):
        resolve_apk(tmp_path, 2, 4)


def test_publication_rejects_wrong_package():
    with pytest.raises(ValueError):
        inspect_badging("package: name='other.app' versionCode='2' versionName='0.2.0'")


def test_publication_reads_apk_identity():
    assert inspect_badging("package: name='com.ailove.companion' versionCode='2' versionName='0.2.0'") == (2, "0.2.0")


async def test_check_api_returns_contract():
    class Session:
        async def scalar(self, statement):
            return release(2)

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_session] = lambda: Session()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/updates/android/check?version_code=1")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["status"] == "required"
        assert response.json()["download_url"] == "/api/updates/android/2/apk"
        assert (await client.get("/api/updates/android/check?version_code=0")).status_code == 422
