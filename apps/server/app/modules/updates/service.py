from app.modules.updates.schemas import ReleaseMetadata, UpdateCheckResponse


def evaluate_update(current_version_code: int, release: ReleaseMetadata | None) -> UpdateCheckResponse:
    if release is None or current_version_code >= release.version_code:
        return UpdateCheckResponse(status="none", latest=release)
    return UpdateCheckResponse(
        status="required" if current_version_code < release.minimum_version_code else "optional",
        latest=release,
        download_url=release.download_url,
    )
