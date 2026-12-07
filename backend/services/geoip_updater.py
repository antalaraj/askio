"""
Zero-cost MaxMind GeoLite2-City atomic database downloader, startup initializer, and updater.

Features:
- Official MaxMind HTTPS Basic Auth download (`MAXMIND_ACCOUNT_ID`, `MAXMIND_LICENSE_KEY`)
- SHA-256 verification and GeoLite2-City `.mmdb` validation before atomic `os.replace`
- Freshness check (`GEOLITE2_UPDATE_INTERVAL_DAYS`) so ephemeral restarts do not redownload valid DBs
- Cross-process advisory lock + in-process thread lock preventing multi-worker races
- Failure cooldown stamp so failed credentials or MaxMind outages do not hammer retries or block boot
"""

import argparse
import hashlib
import json
import logging
import os
import sys
import tarfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import geoip2.database
import httpx

from core.config import load_settings
from services.location_service import GeoIPDatabaseManager, get_geoip_manager

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

logger = logging.getLogger("Askio.geoip_updater")

GEOLITE2_CITY_DOWNLOAD_URL = (
    "https://download.maxmind.com/geoip/databases/GeoLite2-City/download?suffix=tar.gz"
)
GEOLITE2_CITY_SHA256_URL = (
    "https://download.maxmind.com/geoip/databases/GeoLite2-City/download?suffix=tar.gz.sha256"
)
MAX_DOWNLOAD_BYTES = 160 * 1024 * 1024  # 160 MB safety cap

_PROCESS_UPDATE_LOCK = threading.Lock()
_READER_MODE = geoip2.database.MODE_MEMORY if os.name == "nt" else geoip2.database.MODE_AUTO


@dataclass(frozen=True)
class GeoIPUpdateResult:
    ok: bool
    message: str
    db_path: str
    preserved_existing: bool = False
    skipped: bool = False
    reason: str = ""


def _cleanup_temp_files(*paths: Path) -> None:
    for p in paths:
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass


def _cred_digest(account_id: str, license_key: str) -> str:
    return hashlib.sha256(f"{account_id}:{license_key}".encode()).hexdigest()[:16]


def _attempt_stamp_path(target_path: Path) -> Path:
    return target_path.with_name(f".{target_path.name}.attempt.json")


def _lock_file_path(target_path: Path) -> Path:
    return target_path.with_name(f".{target_path.name}.lock")


def is_valid_city_database(db_path: Path) -> tuple[bool, int | None]:
    """Validate readability and City database type, returning (valid, build_epoch)."""
    if not db_path.exists():
        return False, None
    try:
        with geoip2.database.Reader(str(db_path), mode=_READER_MODE) as reader:
            meta = reader.metadata()
            if "City" not in getattr(meta, "database_type", ""):
                return False, None
            build_epoch = getattr(meta, "build_epoch", None)
            return True, int(build_epoch) if build_epoch else None
    except Exception:
        return False, None


def is_database_fresh(db_path: Path, *, update_interval_days: int) -> tuple[bool, bool]:
    """
    Check whether `db_path` exists, is valid City MMDB, and is younger than `update_interval_days`.
    Returns `(is_fresh, is_valid_existing)`.
    """
    valid, build_epoch = is_valid_city_database(db_path)
    if not valid:
        return False, False
    ref_epoch = float(build_epoch) if build_epoch else db_path.stat().st_mtime
    age_s = max(0.0, time.time() - ref_epoch)
    return age_s < (max(1, update_interval_days) * 86400.0), True


def _is_in_failure_cooldown(
    target_path: Path,
    *,
    account_id: str,
    license_key: str,
    cooldown_s: int,
) -> bool:
    if cooldown_s <= 0:
        return False
    stamp_path = _attempt_stamp_path(target_path)
    if not stamp_path.exists():
        return False
    try:
        data = json.loads(stamp_path.read_text(encoding="utf-8"))
        failed_at = float(data.get("failed_at", 0.0))
        prev_digest = str(data.get("cred_digest", ""))
        if prev_digest != _cred_digest(account_id, license_key):
            return False
        return (time.time() - failed_at) < cooldown_s
    except Exception:
        return False


def _record_attempt_failure(target_path: Path, *, account_id: str, license_key: str) -> None:
    stamp_path = _attempt_stamp_path(target_path)
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "failed_at": time.time(),
                "cred_digest": _cred_digest(account_id, license_key),
            }
        )
        stamp_path.write_text(payload, encoding="utf-8")
    except OSError:
        pass


def _clear_attempt_failure(target_path: Path) -> None:
    _cleanup_temp_files(_attempt_stamp_path(target_path))


@contextmanager
def _try_acquire_update_lock(target_path: Path):
    """Non-blocking thread + cross-process advisory file lock preventing duplicate downloads."""
    if not _PROCESS_UPDATE_LOCK.acquire(blocking=False):
        yield False
        return

    lock_fd = None
    locked_os = False
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = _lock_file_path(target_path)
        raw_fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR)
        lock_fd = os.fdopen(raw_fd, "r+b")
        if lock_file.stat().st_size == 0:
            lock_fd.write(b"0")
            lock_fd.flush()
        lock_fd.seek(0)

        try:
            if sys.platform == "win32":
                msvcrt.locking(lock_fd.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked_os = True
        except OSError:
            locked_os = False

        yield locked_os
    finally:
        if lock_fd is not None:
            if locked_os:
                try:
                    lock_fd.seek(0)
                    if sys.platform == "win32":
                        msvcrt.locking(lock_fd.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                lock_fd.close()
            except OSError:
                pass
        _PROCESS_UPDATE_LOCK.release()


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
    had_existing, _ = is_valid_city_database(resolved_target)

    if not resolved_account or not resolved_key:
        return GeoIPUpdateResult(
            ok=False,
            message="MaxMind MAXMIND_ACCOUNT_ID and MAXMIND_LICENSE_KEY are required for free GeoLite2 downloads.",
            db_path=str(resolved_target),
            preserved_existing=had_existing,
            skipped=True,
            reason="missing_credentials",
        )

    resolved_target.parent.mkdir(parents=True, exist_ok=True)
    tmp_archive = resolved_target.with_name(f".{resolved_target.name}.{os.getpid()}.tar.gz.tmp")
    tmp_mmdb = resolved_target.with_name(f".{resolved_target.name}.{os.getpid()}.mmdb.tmp")

    def _fail(msg: str, reason: str = "download_failed") -> GeoIPUpdateResult:
        _record_attempt_failure(resolved_target, account_id=resolved_account, license_key=resolved_key)
        return GeoIPUpdateResult(
            ok=False,
            message=msg,
            db_path=str(resolved_target),
            preserved_existing=had_existing,
            reason=reason,
        )

    try:
        with httpx.Client(auth=(resolved_account, resolved_key), follow_redirects=True, timeout=timeout_s) as client:
            sha_resp = client.get(GEOLITE2_CITY_SHA256_URL)
            if sha_resp.status_code in (401, 403):
                logger.warning("GeoLite2 download failed: HTTP authentication failure (%d).", sha_resp.status_code)
                return _fail(
                    f"MaxMind authentication failed (HTTP {sha_resp.status_code}).",
                    reason=f"http_{sha_resp.status_code}",
                )
            if sha_resp.status_code != 200:
                logger.warning("GeoLite2 checksum download failed (HTTP %d).", sha_resp.status_code)
                return _fail(
                    f"MaxMind checksum download failed (HTTP {sha_resp.status_code}).",
                    reason=f"http_{sha_resp.status_code}",
                )
            sha_tokens = sha_resp.text.strip().split()
            if not sha_tokens or len(sha_tokens[0]) != 64:
                logger.warning("GeoLite2 SHA-256 checksum response was malformed.")
                return _fail("MaxMind checksum response was malformed.", reason="bad_checksum_response")
            expected_sha256 = sha_tokens[0].lower()

            hasher = hashlib.sha256()
            total_bytes = 0
            with client.stream("GET", GEOLITE2_CITY_DOWNLOAD_URL) as resp:
                if resp.status_code in (401, 403):
                    logger.warning("GeoLite2 archive download failed: HTTP authentication failure (%d).", resp.status_code)
                    return _fail(
                        f"MaxMind authentication failed (HTTP {resp.status_code}).",
                        reason=f"http_{resp.status_code}",
                    )
                if resp.status_code != 200:
                    logger.warning("GeoLite2 archive download failed (HTTP %d).", resp.status_code)
                    return _fail(
                        f"MaxMind archive download failed (HTTP {resp.status_code}).",
                        reason=f"http_{resp.status_code}",
                    )
                with tmp_archive.open("wb") as out_f:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        total_bytes += len(chunk)
                        if total_bytes > MAX_DOWNLOAD_BYTES:
                            logger.warning("GeoLite2 download failed: archive exceeded max size.")
                            return _fail("Downloaded GeoLite2 archive exceeded size limit.", reason="oversized")
                        hasher.update(chunk)
                        out_f.write(chunk)

        logger.info("GeoLite2-City archive download completed (%d bytes).", total_bytes)
        if hasher.hexdigest().lower() != expected_sha256:
            logger.warning("GeoLite2 SHA-256 verification failed.")
            return _fail("GeoLite2 archive SHA-256 checksum verification failed.", reason="checksum_mismatch")

        extracted = False
        try:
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
        except (tarfile.TarError, OSError) as exc:
            logger.warning("GeoLite2 archive extraction failed (%s).", type(exc).__name__)
            return _fail(f"GeoLite2 extraction failed: {type(exc).__name__}", reason="extraction_error")

        if not extracted or not tmp_mmdb.exists() or tmp_mmdb.stat().st_size == 0:
            logger.warning("GeoLite2 archive extraction failed: GeoLite2-City.mmdb missing.")
            return _fail("Archive did not contain a valid GeoLite2-City.mmdb file.", reason="missing_mmdb")

        valid_tmp, _ = is_valid_city_database(tmp_mmdb)
        if not valid_tmp:
            logger.warning("GeoLite2 reader validation failed on downloaded database.")
            return _fail("Downloaded GeoLite2 database failed integrity validation.", reason="invalid_mmdb")

        os.replace(tmp_mmdb, resolved_target)
        _clear_attempt_failure(resolved_target)
        active_mgr = manager or get_geoip_manager()
        reloaded = active_mgr.reload()

        logger.info("GeoLite2-City database initialized and ready (reader_loaded=%s).", reloaded)
        return GeoIPUpdateResult(
            ok=True,
            message="GeoLite2-City database updated cleanly.",
            db_path=str(resolved_target),
            preserved_existing=False,
            reason="updated",
        )
    except httpx.TimeoutException:
        logger.warning("GeoLite2 download failed: HTTP request timeout; retaining existing database.")
        return _fail("GeoLite2 download timed out.", reason="timeout")
    except Exception as exc:
        logger.warning("GeoLite2 database update failed (%s); retaining existing database.", type(exc).__name__)
        return _fail(f"GeoLite2 update error: {type(exc).__name__}", reason=type(exc).__name__)
    finally:
        _cleanup_temp_files(tmp_archive, tmp_mmdb)


def ensure_geolite2_database(
    *,
    target_path: str | Path | None = None,
    account_id: str | None = None,
    license_key: str | None = None,
    manager: GeoIPDatabaseManager | None = None,
    timeout_s: float = 15.0,
    force: bool = False,
    update_interval_days: int | None = None,
    failure_cooldown_s: int | None = None,
) -> GeoIPUpdateResult:
    """
    Safe startup/background initializer for Render ephemeral filesystems and multi-worker boots:
    - Skips download if existing `.mmdb` is valid and within `update_interval_days` (unless `force=True`)
    - Degrades gracefully without error when MaxMind credentials are absent
    - Uses thread + file lock so concurrent Gunicorn workers never race or double-download
    - Respects failure cooldown so transient outages/invalid keys never trigger retry storms
    """
    settings = load_settings()
    resolved_target = Path(target_path or settings.geolite2_db_path)
    resolved_account = (account_id if account_id is not None else settings.maxmind_account_id).strip()
    resolved_key = (license_key if license_key is not None else settings.maxmind_license_key).strip()
    interval_days = update_interval_days if update_interval_days is not None else settings.geolite2_update_interval_days
    cooldown_s = failure_cooldown_s if failure_cooldown_s is not None else settings.geolite2_failure_cooldown_s

    is_fresh, has_valid_existing = is_database_fresh(resolved_target, update_interval_days=interval_days)
    if not force and is_fresh:
        logger.info("GeoLite2-City database already present and fresh; skipping download.")
        return GeoIPUpdateResult(
            ok=True,
            message="GeoLite2-City database already present and fresh; skipping download.",
            db_path=str(resolved_target),
            preserved_existing=True,
            skipped=True,
            reason="fresh",
        )

    if not resolved_account or not resolved_key:
        msg = (
            "MaxMind credentials not configured; keeping existing GeoLite2 database."
            if has_valid_existing
            else "MaxMind credentials not configured; continuing cleanly with IP location unavailable."
        )
        logger.info(msg)
        return GeoIPUpdateResult(
            ok=has_valid_existing,
            message=msg,
            db_path=str(resolved_target),
            preserved_existing=has_valid_existing,
            skipped=True,
            reason="missing_credentials",
        )

    if not force and _is_in_failure_cooldown(
        resolved_target,
        account_id=resolved_account,
        license_key=resolved_key,
        cooldown_s=cooldown_s,
    ):
        logger.info("Skipping GeoLite2 download during failure cooldown window.")
        return GeoIPUpdateResult(
            ok=has_valid_existing,
            message="GeoLite2 update skipped due to recent failure cooldown.",
            db_path=str(resolved_target),
            preserved_existing=has_valid_existing,
            skipped=True,
            reason="cooldown",
        )

    with _try_acquire_update_lock(resolved_target) as acquired:
        if not acquired:
            return GeoIPUpdateResult(
                ok=True,
                message="Another worker is already updating GeoLite2-City; skipping duplicate download.",
                db_path=str(resolved_target),
                preserved_existing=has_valid_existing,
                skipped=True,
                reason="in_progress",
            )

        # Double-check inside lock so queued callers see newly written DB or cooldown stamp
        is_fresh_locked, valid_locked = is_database_fresh(resolved_target, update_interval_days=interval_days)
        if not force and is_fresh_locked:
            return GeoIPUpdateResult(
                ok=True,
                message="GeoLite2-City database updated by another worker; skipping download.",
                db_path=str(resolved_target),
                preserved_existing=True,
                skipped=True,
                reason="fresh",
            )
        if not force and _is_in_failure_cooldown(
            resolved_target,
            account_id=resolved_account,
            license_key=resolved_key,
            cooldown_s=cooldown_s,
        ):
            return GeoIPUpdateResult(
                ok=valid_locked,
                message="GeoLite2 update skipped due to recent failure cooldown.",
                db_path=str(resolved_target),
                preserved_existing=valid_locked,
                skipped=True,
                reason="cooldown",
            )

        return update_geolite2_database(
            target_path=resolved_target,
            account_id=resolved_account,
            license_key=resolved_key,
            manager=manager,
            timeout_s=timeout_s,
        )


def trigger_background_geolite2_ensure(manager: GeoIPDatabaseManager | None = None) -> bool:
    """
    Spawn a non-blocking daemon thread to ensure GeoLite2-City is initialized when needed.
    Returns True if a background task was started, False if skipped synchronously.
    """
    settings = load_settings()
    if not settings.geolite2_auto_update:
        return False
    if not settings.maxmind_account_id or not settings.maxmind_license_key:
        return False

    target = Path(settings.geolite2_db_path)
    is_fresh, _ = is_database_fresh(target, update_interval_days=settings.geolite2_update_interval_days)
    if is_fresh:
        return False
    if _is_in_failure_cooldown(
        target,
        account_id=settings.maxmind_account_id,
        license_key=settings.maxmind_license_key,
        cooldown_s=settings.geolite2_failure_cooldown_s,
    ):
        return False

    def _run():
        try:
            ensure_geolite2_database(manager=manager, timeout_s=25.0)
        except Exception as exc:  # pragma: no cover - defensive guard for daemon thread
            logger.warning("Background GeoLite2 initialization failed: %s", type(exc).__name__)

    t = threading.Thread(target=_run, name="askio-geoip-init", daemon=True)
    t.start()
    return True


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    load_dotenv()
    parser = argparse.ArgumentParser(description="Askio GeoLite2-City free database updater")
    parser.add_argument(
        "--ensure",
        action="store_true",
        help="Best-effort startup mode: download only if missing/stale and always exit 0 cleanly.",
    )
    parser.add_argument("--force", action="store_true", help="Force download ignoring freshness/cooldown.")
    parser.add_argument("--timeout", type=float, default=None, help="HTTP timeout in seconds.")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    if args.ensure:
        res = ensure_geolite2_database(timeout_s=args.timeout or 15.0, force=args.force)
        print(res.message)
        return 0

    res = ensure_geolite2_database(timeout_s=args.timeout or 60.0, force=args.force)
    print(res.message)
    return 0 if res.ok else 1


if __name__ == "__main__":
    sys.exit(main())
