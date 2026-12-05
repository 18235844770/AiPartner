"""Inspect a signed APK; publish only with explicit operator approval and fingerprint."""
import argparse
import asyncio
import hashlib
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from app.config.settings import get_settings
from app.modules.updates.models import AppRelease
from app.modules.updates.repository import latest_android
from app.modules.updates.publication import inspect_badging
from app.modules.updates.schemas import ReleaseMetadata
from app.shared.database.session import get_session_factory, dispose_engine


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--aapt", required=True)
    parser.add_argument("--apksigner", required=True)
    parser.add_argument("--certificate-sha256", required=True)
    parser.add_argument("--minimum-version-code", type=int, required=True)
    parser.add_argument("--notes", required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    code, name = inspect_badging(subprocess.check_output([args.aapt, "dump", "badging", str(args.apk)], text=True))
    signatures = subprocess.check_output([args.apksigner, "verify", "--print-certs", str(args.apk)], text=True)
    fingerprints = re.findall(r"Signer #\d+ certificate SHA-256 digest: ([a-fA-F0-9]{64})", signatures)
    if len(fingerprints) != 1 or fingerprints[0].lower() != args.certificate_sha256.lower():
        raise SystemExit("Signature does not match the approved certificate")
    with args.apk.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    metadata = ReleaseMetadata(version_code=code, version_name=name, minimum_version_code=args.minimum_version_code,
                               release_notes=args.notes, apk_size=args.apk.stat().st_size, sha256=digest,
                               published_at=datetime.now(UTC))
    print(metadata.model_dump_json())
    if not args.publish:
        return
    root = get_settings().apk_storage_dir
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"android-{code}.apk"
    # Exclusive creation prevents overwriting an existing release artifact.
    created = False
    try:
        async with get_session_factory()() as session, session.begin():
            latest = await latest_android(session)
            if latest is not None and code <= latest.version_code:
                raise SystemExit("Version code must exceed the current published version")
            with args.apk.open("rb") as source, target.open("xb") as destination:
                created = True
                shutil.copyfileobj(source, destination)
            with target.open("rb") as copied:
                if target.stat().st_size != metadata.apk_size or hashlib.file_digest(copied, "sha256").hexdigest() != metadata.sha256:
                    raise ValueError("APK changed during publication")
            session.add(AppRelease(platform="android", channel="stable", **metadata.model_dump()))
    except Exception:
        if created:
            target.unlink(missing_ok=True)
        raise
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
