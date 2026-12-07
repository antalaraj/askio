"""
Zero-cost MaxMind GeoLite2-City atomic database downloader and updater.

Uses official MaxMind HTTPS endpoints with Basic Auth (`MAXMIND_ACCOUNT_ID` and
`MAXMIND_LICENSE_KEY`), verifies SHA-256 checksums, validates `.mmdb` readability
before replacing the live file, and atomically swaps + reloads the reader so active
requests are never interrupted and failed updates preserve the previous database.
"""

import hashlib
import logging
import os
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path

import geoip2.database
import httpx

from core.config import load_settings
from services.location_service import GeoIPDatabaseManager, get_geoip_manager

logger = logging.getLogger("Askio.geoip_updater")

GEOLITE2_CITY_DOWNLOAD_URL = (
    "https://download.maxmind.com/app/geoip_download?edition_id=GeoLite2-City&suffix=tar.gz"
)
GEOLITE2_CITY_SHA256_URL = (
    "https://download.maxmind.com/app/geoip_download?edition_id=GeoLite2-City&suffix=tar.gz.sha256"
)
MAX_DOWNLOAD_BYTES = 160 * 1024 * 1024  # 160 MB safety cap


@dataclass(frozen=True)
class GeoIPUpdateResult:
    ok: bool
    message: str
    db_path: str
    preserved_existing: bool = False


def _cleanup_temp_files(*paths: Path) -> None:
    for p in paths:
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass


def update_geolite2_database(
    *,
    target_path: str | Path | None = None,
    account_id: str | None = None,
    license_key: str | None = None,
    manager: GeoIPDatabaseManager | None = None,
    timeout_s: float = 60.0,
) -> GeoIPUpdateResult:
    """
    Download, verify, validate, and atomically install the latest free GeoLite2-City.mmdb.
    Preserves any existing database untouched if any step fails.
    """
    settings = load_settings()
    resolved_target = Path(target_path or settings.geolite2_db_path)
    resolved_account = (account_id if account_id is not None else settings.maxmind_account_id).strip()
    resolved_key = (license_key if license_key is not None else settings.maxmind_license_key).strip()
    had_existing = resolved_target.exists()

    if not resolved_account or not resolved_key:
        return GeoIPUpdateResult(
            ok=False,
            message="MaxMind MAXMIND_ACCOUNT_ID and MAXMIND_LICENSE_KEY are required for free GeoLite2 downloads.",
            db_path=str(resolved_target),
            preserved_existing=had_existing,
        )

    resolved_target.parent.mkdir(parents=True, exist_ok=True)
    tmp_archive = resolved_target.with_name(f".{resolved_target.name}.{os.getpid()}.tar.gz.tmp")
    tmp_mmdb = resolved_target.with_name(f".{resolved_target.name}.{os.getpid()}.mmdb.tmp")

    try:
        with httpx.Client(auth=(resolved_account, resolved_key), follow_redirects=True, timeout=timeout_s) as client:
            sha_resp = client.get(GEOLITE2_CITY_SHA256_URL)
            if sha_resp.status_code != 200:
                return GeoIPUpdateResult(
                    ok=False,
                    message=f"MaxMind checksum download failed (HTTP {sha_resp.status_code}).",
                    db_path=str(resolved_target),
                    preserved_existing=had_existing,
                )
            sha_tokens = sha_resp.text.strip().split()
            if not sha_tokens or len(sha_tokens[0]) != 64:
                return GeoIPUpdateResult(
                    ok=False,
                    message="MaxMind checksum response was malformed.",
                    db_path=str(resolved_target),
                    preserved_existing=had_existing,
                )
            expected_sha256 = sha_tokens[0].lower()

            hasher = hashlib.sha256()
            total_bytes = 0
            with client.stream("GET", GEOLITE2_CITY_DOWNLOAD_URL) as resp:
                if resp.status_code != 200:
                    return GeoIPUpdateResult(
                        ok=False,
                        message=f"MaxMind archive download failed (HTTP {resp.status_code}).",
                        db_path=str(resolved_target),
                        preserved_existing=had_existing,
                    )
                with tmp_archive.open("wb") as out_f:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        total_bytes += len(chunk)
                        if total_bytes > MAX_DOWNLOAD_BYTES:
                            return GeoIPUpdateResult(
                                ok=False,
                                message="Downloaded GeoLite2 archive exceeded size limit.",
                                db_path=str(resolved_target),
                                preserved_existing=had_existing,
                            )
                        hasher.update(chunk)
                        out_f.write(chunk)

        if hasher.hexdigest().lower() != expected_sha256:
            return GeoIPUpdateResult(
                ok=False,
                message="GeoLite2 archive SHA-256 checksum verification failed.",
                db_path=str(resolved_target),
                preserved_existing=had_existing,
            )

        extracted = False
        with tarfile.open(tmp_archive, "r:gz") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                if Path(member.name).name == "GeoLite2-City.mmdb":
                    file_obj = tar.extractfile(member)
                    if file_obj is None:
                        continue
                    with file_obj, tmp_mmdb.open("wb") as dst:
                        while True:
                            buf = file_obj.read(65536)
                            if not buf:
                                break
                            dst.write(buf)
                    extracted = True
                    break

        if not extracted or not tmp_mmdb.exists() or tmp_mmdb.stat().st_size == 0:
            return GeoIPUpdateResult(
                ok=False,
                message="Archive did not contain a valid GeoLite2-City.mmdb file.",
                db_path=str(resolved_target),
                preserved_existing=had_existing,
            )

        # Validate the candidate database before replacing the active file
        try:
            reader_mode = geoip2.database.MODE_MEMORY if os.name == "nt" else geoip2.database.MODE_AUTO
            with geoip2.database.Reader(str(tmp_mmdb), mode=reader_mode) as test_reader:
                meta = test_reader.metadata()
                if "City" not in getattr(meta, "database_type", ""):
                    return GeoIPUpdateResult(
                        ok=False,
                        message="Downloaded MMDB is not a GeoLite2-City database.",
                        db_path=str(resolved_target),
                        preserved_existing=had_existing,
                    )
        except Exception as exc:
            return GeoIPUpdateResult(
                ok=False,
                message=f"Downloaded GeoLite2 database failed integrity validation ({type(exc).__name__}).",
                db_path=str(resolved_target),
                preserved_existing=had_existing,
            )

        os.replace(tmp_mmdb, resolved_target)
        active_mgr = manager or get_geoip_manager()
        active_mgr.reload()

        logger.info("GeoLite2-City database updated successfully at '%s'.", resolved_target.name)
        return GeoIPUpdateResult(
            ok=True,
            message="GeoLite2-City database updated cleanly.",
            db_path=str(resolved_target),
            preserved_existing=False,
        )
    except Exception as exc:
        logger.warning("GeoLite2 database update failed (%s); retaining existing database.", type(exc).__name__)
        return GeoIPUpdateResult(
            ok=False,
            message=f"GeoLite2 update error: {type(exc).__name__}",
            db_path=str(resolved_target),
            preserved_existing=had_existing,
        )
    finally:
        _cleanup_temp_files(tmp_archive, tmp_mmdb)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    result = update_geolite2_database()
    print(result.message)
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
