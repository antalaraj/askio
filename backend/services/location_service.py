"""
Local MaxMind GeoLite2 City IP geolocation, trusted client IP extraction,
canonical location normalization, and privacy-conscious bounded caching.

Includes GeoLite2 data created by MaxMind, available from https://www.maxmind.com.
"""

import hashlib
import hmac
import ipaddress
import logging
import math
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import geoip2.database
import geoip2.errors
import httpx
import maxminddb
from flask import Request

from core.config import default_geolite2_db_path, load_settings

logger = logging.getLogger("Askio.location")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
_READER_MODE = geoip2.database.MODE_MEMORY if os.name == "nt" else geoip2.database.MODE_AUTO

MAX_IP_CACHE_ENTRIES = 1024
DEFAULT_CACHE_TTL_S = 900.0
DEFAULT_MAX_DB_AGE_DAYS = 45

_CGNAT_V4_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")
_TEST_NETS_V4 = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("192.0.0.0/24"),
    ipaddress.IPv4Network("192.0.2.0/24"),
    ipaddress.IPv4Network("198.18.0.0/15"),
    ipaddress.IPv4Network("198.51.100.0/24"),
    ipaddress.IPv4Network("203.0.113.0/24"),
    ipaddress.IPv4Network("240.0.0.0/4"),
)
_BENCHMARK_NET_V6 = ipaddress.IPv6Network("2001:db8::/32")

# Ephemeral per-process salt ensures cache keys are non-reversible HMAC digests (never raw IPs)
_CACHE_PROCESS_SALT = os.urandom(32)

VALID_SOURCES = frozenset({"ip_geolocation", "user_query", "unavailable"})


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _is_valid_coords(lat: Any, lon: Any) -> bool:
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
        return False
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
        return False
    if abs(lat_f) < 1e-6 and abs(lon_f) < 1e-6:
        return False
    return True


def classify_client_ip(raw_ip: str | None) -> tuple[str | None, str]:
    """
    Validate, normalize, and classify a candidate client IP strictly without logging raw values.
    Returns `(normalized_public_ip, classification)` where classification is one of:
    `public`, `private_or_reserved`, `invalid`, `missing`.
    """
    text = (raw_ip or "").strip()
    if not text:
        return None, "missing"
    if len(text) > 64 or "," in text or "%" in text:
        return None, "invalid"

    try:
        addr: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(text)
    except ValueError:
        return None, "invalid"

    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    ):
        return None, "private_or_reserved"

    if isinstance(addr, ipaddress.IPv4Address):
        if addr in _CGNAT_V4_NETWORK or any(addr in net for net in _TEST_NETS_V4):
            return None, "private_or_reserved"
    elif addr in _BENCHMARK_NET_V6:
        return None, "private_or_reserved"

    return addr.compressed, "public"


def normalize_public_ip(raw_ip: str | None) -> str | None:
    """
    Validate and normalize an IPv4 or IPv6 address for GeoLite2 lookup.
    Rejects malformed, loopback, private, CGNAT, link-local, multicast,
    documentation/test-net, reserved, and unspecified addresses.
    """
    normalized, _ = classify_client_ip(raw_ip)
    return normalized


def normalize_peer_ip(raw_ip: str | None) -> str | None:
    """Validate syntax of peer IP (used for rate-limit keys; may include localhost/private)."""
    text = (raw_ip or "").strip()
    if not text or len(text) > 64 or "," in text:
        return None
    try:
        addr = ipaddress.ip_address(text.split("%", 1)[0])
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return addr.compressed
    except ValueError:
        return None


def extract_client_ip_with_source(
    flask_request: Request,
    *,
    trust_cf_connecting_ip: bool = False,
    trusted_proxy_hops: int = 0,
) -> tuple[str | None, str, str]:
    """
    Extract client IP safely with proxy-chain verification.
    Returns `(normalized_public_ip, ip_class, ip_source)` where `ip_source` is
    `"cf_connecting_ip"`, `"proxy_fix"`, or `"direct"`.

    `CF-Connecting-IP` is ONLY accepted when:
    1. `trust_cf_connecting_ip` is explicitly enabled (`TRUST_CF_CONNECTING_IP=true`),
    2. `trusted_proxy_hops > 0` (`TRUSTED_PROXY_COUNT > 0`), and
    3. The immediate TCP socket peer (`askio.peer_addr`) is a private/internal proxy IP
       (preventing direct external callers from spoofing `CF-Connecting-IP`).
    """
    peer_raw = flask_request.environ.get("askio.peer_addr")
    if peer_raw is None:
        peer_raw = flask_request.remote_addr
    _, peer_class = classify_client_ip(peer_raw)
    trusted_internal_peer = trusted_proxy_hops > 0 and peer_class == "private_or_reserved"

    if trust_cf_connecting_ip and trusted_internal_peer:
        cf_header = flask_request.headers.get("CF-Connecting-IP")
        cf_ray = (flask_request.headers.get("CF-Ray") or "").strip()
        xff_raw = (flask_request.headers.get("X-Forwarded-For") or "").strip()
        has_public_xff = any(
            classify_client_ip(part)[1] == "public" for part in xff_raw.split(",") if part.strip()
        )
        if cf_header is not None and cf_header.strip() and cf_ray and has_public_xff:
            cf_norm, cf_class = classify_client_ip(cf_header)
            return cf_norm, cf_class, "cf_connecting_ip"

    source = "proxy_fix" if trusted_proxy_hops > 0 else "direct"
    norm_ip, ip_class = classify_client_ip(flask_request.remote_addr)
    return norm_ip, ip_class, source


def extract_trusted_client_ip_with_class(flask_request: Request) -> tuple[str | None, str]:
    """
    Extract normalized public client IP strictly from Flask `request.remote_addr`
    and return `(normalized_ip, classification)`.
    Proxy headers are honored ONLY via Werkzeug ProxyFix when TRUSTED_PROXY_COUNT > 0.
    Never reads raw X-Forwarded-For or user-supplied IP parameters.
    """
    return classify_client_ip(flask_request.remote_addr)


def extract_trusted_client_ip(flask_request: Request) -> str | None:
    """
    Extract normalized public client IP strictly from Flask `request.remote_addr`.
    Proxy headers are honored ONLY via Werkzeug ProxyFix when TRUSTED_PROXY_COUNT > 0.
    Never reads raw X-Forwarded-For or user-supplied IP parameters.
    """
    normalized, _ = extract_trusted_client_ip_with_class(flask_request)
    return normalized


def extract_rate_limit_key(flask_request: Request) -> str:
    """Return normalized peer IP digest/string for rate limiting without logging raw IPs."""
    peer = normalize_peer_ip(flask_request.remote_addr)
    return peer or "unknown"


def hash_ip_cache_key(normalized_ip: str) -> str:
    """Compute a non-reversible keyed HMAC-SHA256 digest for IP cache entries."""
    return hmac.new(_CACHE_PROCESS_SALT, normalized_ip.encode("utf-8"), hashlib.sha256).hexdigest()


def evaluate_ip_confidence(
    *,
    city: str | None,
    state_or_region: str | None,
    country: str | None,
    coords_valid: bool,
    accuracy_radius_km: float | None,
    source: str,
    is_database_expired: bool = False,
) -> str:
    """
    Compute honest confidence tier for location estimates without overclaiming GPS precision.
    """
    if source == "user_query":
        return "user_specified" if city else "unavailable"
    if source != "ip_geolocation":
        return "unavailable"
    if not any((city, state_or_region, country)) and not coords_valid:
        return "unavailable"
    if is_database_expired or not city or not coords_valid or accuracy_radius_km is None:
        return "low"
    if accuracy_radius_km <= 50.0:
        return "medium"
    if accuracy_radius_km <= 200.0:
        return "low"
    return "very_low"


def build_location_record(
    *,
    country: str | None = None,
    country_code: str | None = None,
    state_or_region: str | None = None,
    district: str | None = None,
    city: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    timezone: str | None = None,
    accuracy_radius_km: float | None = None,
    source: str = "unavailable",
    confidence: str | None = None,
    detected_at: str | None = None,
    is_database_expired: bool = False,
) -> dict[str, Any]:
    """Build canonical Askio location context matching strict schema and source labels."""
    clean_source = source if source in VALID_SOURCES else "unavailable"
    clean_country = (country or "").strip()[:100] or None
    clean_cc = (country_code or "").strip().upper()[:8] or None
    clean_region = (state_or_region or "").strip()[:100] or None
    clean_district = (district or "").strip()[:100] or None
    clean_city = (city or "").strip()[:120] or None
    clean_tz = (timezone or "").strip()[:80] or None
    coords_valid = _is_valid_coords(latitude, longitude)

    clean_radius: float | None = None
    if accuracy_radius_km is not None:
        try:
            rad_f = float(accuracy_radius_km)
            if math.isfinite(rad_f) and rad_f >= 0:
                clean_radius = round(rad_f, 1)
        except (TypeError, ValueError):
            clean_radius = None

    has_any_geo = bool(clean_city or clean_region or clean_country or coords_valid)
    effective_source = clean_source if has_any_geo or clean_source == "user_query" else "unavailable"

    resolved_confidence = confidence or evaluate_ip_confidence(
        city=clean_city,
        state_or_region=clean_region,
        country=clean_country,
        coords_valid=coords_valid,
        accuracy_radius_km=clean_radius,
        source=effective_source,
        is_database_expired=is_database_expired,
    )

    return {
        "country": clean_country,
        "country_code": clean_cc,
        "state_or_region": clean_region,
        "district": clean_district,
        "city": clean_city,
        "latitude": round(float(latitude), 6) if (coords_valid and latitude is not None) else None,
        "longitude": round(float(longitude), 6) if (coords_valid and longitude is not None) else None,
        "timezone": clean_tz,
        "accuracy_radius_km": clean_radius,
        "source": effective_source,
        "confidence": resolved_confidence,
        "detected_at": detected_at or _utc_now_iso(),
    }


def _extract_geolite2_fields(record: Any, *, is_expired: bool) -> dict[str, Any]:
    """Map typed geoip2 City record to canonical fields without inventing missing data."""
    country_name = str(record.country.name or "").strip() or None
    country_code = str(record.country.iso_code or "").strip() or None
    city_name = str(record.city.name or "").strip() or None

    subdivs = list(record.subdivisions or [])
    state_or_region = str(subdivs[0].name or "").strip() or None if len(subdivs) >= 1 else None
    district: str | None = None
    if len(subdivs) >= 2:
        cand = str(subdivs[-1].name or "").strip()
        if cand and cand.lower() not in {
            (state_or_region or "").lower(),
            (city_name or "").lower(),
        }:
            district = cand

    loc = record.location
    lat = loc.latitude if loc is not None else None
    lon = loc.longitude if loc is not None else None
    tz = str(loc.time_zone or "").strip() or None if loc is not None else None
    rad = loc.accuracy_radius if loc is not None else None

    return build_location_record(
        country=country_name,
        country_code=country_code,
        state_or_region=state_or_region,
        district=district,
        city=city_name,
        latitude=lat,
        longitude=lon,
        timezone=tz,
        accuracy_radius_km=rad,
        source="ip_geolocation",
        is_database_expired=is_expired,
    )


class GeoIPDatabaseManager:
    """
    Thread-safe local MaxMind GeoLite2-City database reader with:
    - Automatic file-change detection & zero-downtime hot reload
    - Expiration monitoring against build_epoch
    - Ephemeral HMAC-SHA256 privacy-preserving bounded TTL caching
    """

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        max_age_days: int | None = None,
        cache_ttl_s: float | None = None,
        reject_expired: bool | None = None,
    ) -> None:
        self._explicit_db_path = Path(db_path) if db_path is not None else None
        self._max_age_days = max_age_days
        self._cache_ttl_s = cache_ttl_s
        self._reject_expired = reject_expired
        self._fallback_cooldown_until = 0.0
        self._nominatim_next_allowed_at = 0.0

        self._lock = threading.RLock()
        self._reader: geoip2.database.Reader | None = None
        self._opened_path: Path | None = None
        self._file_sig: tuple[int, int] | None = None
        self._generation = 0
        self._last_warned_missing_path: str | None = None
        self._last_warned_expired_gen = -1
        self._last_client_ip_class: str | None = None
        self._last_lookup_outcome: str | None = None
        # Cache keyed by (generation, hmac_digest) -> (monotonic_ts, canonical_record)
        self._cache: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}

    def _resolve_config(self) -> tuple[Path, int, float, bool]:
        if self._explicit_db_path is not None:
            path = self._explicit_db_path
        else:
            env_path = os.getenv("GEOLITE2_DB_PATH", "").strip()
            path = Path(env_path or default_geolite2_db_path())

        if self._max_age_days is not None:
            max_age = self._max_age_days
        else:
            try:
                max_age = max(1, int(os.getenv("GEOLITE2_MAX_AGE_DAYS", str(DEFAULT_MAX_DB_AGE_DAYS))))
            except ValueError:
                max_age = DEFAULT_MAX_DB_AGE_DAYS

        if self._cache_ttl_s is not None:
            ttl_s = self._cache_ttl_s
        else:
            try:
                ttl_s = max(0.0, float(os.getenv("GEOLITE2_CACHE_TTL_S", str(int(DEFAULT_CACHE_TTL_S)))))
            except ValueError:
                ttl_s = DEFAULT_CACHE_TTL_S

        if self._reject_expired is not None:
            reject_exp = self._reject_expired
        else:
            reject_exp = os.getenv("GEOLITE2_REJECT_EXPIRED", "false").strip().lower() in (
                "true",
                "1",
                "yes",
            )
        return path, max_age, ttl_s, reject_exp

    def invalidate_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def close(self) -> None:
        with self._lock:
            if self._reader is not None:
                try:
                    self._reader.close()
                except Exception:
                    pass
                self._reader = None
            self._opened_path = None
            self._file_sig = None
            self._cache.clear()

    def _swap_reader_locked(self, path: Path, sig: tuple[int, int]) -> bool:
        try:
            new_reader = geoip2.database.Reader(str(path), mode=_READER_MODE)
            _ = new_reader.metadata()
        except Exception as exc:
            logger.warning("Failed to load GeoLite2-City database: %s", type(exc).__name__)
            return False

        old_reader = self._reader
        self._reader = new_reader
        self._opened_path = path
        self._file_sig = sig
        self._generation += 1
        self._cache.clear()
        self._last_warned_missing_path = None
        logger.info("GeoLite2-City reader initialized (generation=%d).", self._generation)
        if old_reader is not None:
            try:
                old_reader.close()
            except Exception:
                pass
        return True

    def reload(self) -> bool:
        """Open fresh reader for updated database file and swap atomically without dropping requests."""
        with self._lock:
            path, _, _, _ = self._resolve_config()
            try:
                st = path.stat()
            except OSError:
                return False
            return self._swap_reader_locked(path, (st.st_mtime_ns, st.st_size))

    def _ensure_reader(self) -> tuple[geoip2.database.Reader | None, bool, int, float, bool]:
        path, max_age_days, ttl_s, reject_expired = self._resolve_config()
        try:
            st = path.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            if self._last_warned_missing_path != str(path):
                logger.info("GeoLite2-City database not found; IP geolocation will report unavailable.")
                self._last_warned_missing_path = str(path)
            if self._reader is not None:
                try:
                    self._reader.close()
                except Exception:
                    pass
                self._reader = None
                self._opened_path = None
                self._file_sig = None
                self._generation += 1
                self._cache.clear()
            return None, False, self._generation, ttl_s, reject_expired

        if self._reader is None or self._opened_path != path or self._file_sig != sig:
            if not self._swap_reader_locked(path, sig):
                return self._reader, False, self._generation, ttl_s, reject_expired

        is_expired = False
        if self._reader is not None:
            meta = self._reader.metadata()
            build_epoch = getattr(meta, "build_epoch", 0) or 0
            if build_epoch > 0:
                age_s = max(0.0, time.time() - float(build_epoch))
                if age_s > (max_age_days * 86400.0):
                    is_expired = True
                    if self._last_warned_expired_gen != self._generation:
                        logger.warning(
                            "GeoLite2-City database is %d days old (threshold %d days).",
                            int(age_s // 86400),
                            max_age_days,
                        )
                        self._last_warned_expired_gen = self._generation

        return self._reader, is_expired, self._generation, ttl_s, reject_expired

    def status(self, *, initialize: bool = True) -> dict[str, Any]:
        """Return safe GeoLite2 readiness booleans and counts without paths, IPs, or secrets."""
        with self._lock:
            path, max_age_days, _, reject_expired = self._resolve_config()
            db_present = path.is_file()
            if initialize:
                reader, is_expired, gen, _, _ = self._ensure_reader()
            else:
                reader = self._reader
                gen = self._generation
                is_expired = False
                if reader is not None:
                    meta = reader.metadata()
                    build_epoch_val = getattr(meta, "build_epoch", 0) or 0
                    if build_epoch_val > 0:
                        is_expired = max(0.0, time.time() - float(build_epoch_val)) > (max_age_days * 86400.0)
            build_epoch = getattr(reader.metadata(), "build_epoch", None) if reader is not None else None
            db_loaded = reader is not None
            reader_initialized = reader is not None
            database_available = db_loaded and not (is_expired and reject_expired)
            return {
                "db_present": db_present,
                "db_loaded": db_loaded,
                "reader_initialized": reader_initialized,
                "database_expired": is_expired,
                "database_available": database_available,
                "available": database_available,
                "generation": gen,
                "build_epoch": build_epoch,
                "is_expired": is_expired,
                "cache_entries": len(self._cache),
                "last_client_ip_class": self._last_client_ip_class,
                "last_lookup_outcome": self._last_lookup_outcome,
            }

    def _reverse_geocode_area(self, lat: float, lon: float) -> dict[str, str | None] | None:
        """
        Free OpenStreetMap Nominatim reverse-geocode fallback strictly for valid non-centroid
        coordinates when city is missing. Enforces >=1.1s spacing per OSMF 1 req/sec policy
        and never logs coordinates.
        """
        now_mono = time.monotonic()
        if now_mono < self._nominatim_next_allowed_at:
            return None
        self._nominatim_next_allowed_at = now_mono + 1.1
        try:
            resp = httpx.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={"format": "jsonv2", "lat": f"{lat:.4f}", "lon": f"{lon:.4f}", "zoom": "10"},
                headers={"User-Agent": "Askio-AI-Assistant/1.0 (https://askio-ai.onrender.com)"},
                timeout=2.5,
            )
            if resp.status_code != 200:
                return None
            addr = resp.json().get("address") or {}
            city = addr.get("city") or addr.get("town") or addr.get("municipality") or addr.get("county")
            state = addr.get("state")
            country = addr.get("country")
            cc = addr.get("country_code")
            if not any((city, state, country)):
                return None
            return {
                "city": str(city).strip() if city else None,
                "state_or_region": str(state).strip() if state else None,
                "country": str(country).strip() if country else None,
                "country_code": str(cc).strip().upper() if cc else None,
            }
        except Exception:
            return None

    def _fetch_free_ip_fallback(self, normalized_ip: str) -> tuple[dict[str, Any] | None, str, str]:
        """
        Zero-cost HTTPS fallback (ipinfo.io -> ipwho.is -> ipapi.co) used ONLY when
        GeoLite2-City lacks city-level resolution. Returns `(record, provider, status)`.
        Never logs raw IPs.
        """
        now_mono = time.monotonic()
        if now_mono < self._fallback_cooldown_until:
            return None, "none", "cooldown"

        providers = (
            ("ipinfo.io", f"https://ipinfo.io/{normalized_ip}/json"),
            ("ipwho.is", f"https://ipwho.is/{normalized_ip}"),
            ("ipapi.co", f"https://ipapi.co/{normalized_ip}/json/"),
        )
        ipinfo_token = os.getenv("IPINFO_TOKEN", "").strip()
        for name, url in providers:
            try:
                req_headers = {"User-Agent": "Askio/1.0"}
                if name == "ipinfo.io" and ipinfo_token:
                    req_headers["Authorization"] = f"Bearer {ipinfo_token}"
                resp = httpx.get(url, headers=req_headers, timeout=3.0)
                if resp.status_code != 200:
                    logger.info("GeoIP fallback HTTP %d: provider=%s", resp.status_code, name)
                    continue
                data = resp.json()
                if name == "ipwho.is" and not data.get("success", False):
                    continue
                city = (data.get("city") or "").strip() or None
                region = (data.get("region") or "").strip() or None
                if name == "ipinfo.io":
                    cc = (data.get("country") or "").strip().upper() or None
                    country = None
                    loc_raw = (data.get("loc") or "").strip()
                    lat_val = None
                    lon_val = None
                    if "," in loc_raw:
                        parts = loc_raw.split(",", 1)
                        try:
                            lat_f, lon_f = float(parts[0]), float(parts[1])
                            if -90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0:
                                lat_val, lon_val = lat_f, lon_f
                        except ValueError:
                            pass
                else:
                    country = (
                        (data.get("country") if name == "ipwho.is" else data.get("country_name")) or ""
                    ).strip() or None
                    cc = (data.get("country_code") or "").strip().upper() or None
                    lat = data.get("latitude")
                    lon = data.get("longitude")
                    lat_val = float(lat) if isinstance(lat, int | float) and -90.0 <= float(lat) <= 90.0 else None
                    lon_val = float(lon) if isinstance(lon, int | float) and -180.0 <= float(lon) <= 180.0 else None
                tz_raw = data.get("timezone")
                tz_val = (
                    (tz_raw.get("id") if isinstance(tz_raw, dict) else tz_raw) or ""
                ).strip() or None

                if not city and lat_val is not None and lon_val is not None and region:
                    rev = self._reverse_geocode_area(lat_val, lon_val)
                    if rev:
                        city = city or rev["city"]
                        region = region or rev["state_or_region"]
                        country = country or rev["country"]
                        cc = cc or rev["country_code"]

                if any((city, region)):
                    radius_km = 50.0 if (city and lat_val is not None and lon_val is not None) else 250.0
                    logger.info("GeoIP fallback completed: provider=%s has_city=%s", name, bool(city))
                    return (
                        build_location_record(
                            country=country,
                            country_code=cc,
                            state_or_region=region,
                            district=None,
                            city=city,
                            latitude=lat_val,
                            longitude=lon_val,
                            timezone=tz_val,
                            accuracy_radius_km=radius_km if (lat_val is not None and lon_val is not None) else None,
                            source="ip_geolocation",
                        ),
                        name,
                        "succeeded",
                    )
            except Exception as exc:
                logger.info("GeoIP fallback error: provider=%s type=%s", name, type(exc).__name__)
                continue

        self._fallback_cooldown_until = time.monotonic() + 60.0
        return None, "none", "no_city_or_error"

    def lookup_ip_with_diagnostics(
        self,
        raw_ip: str | None,
        *,
        allow_external_fallback: bool = False,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """
        Resolve a validated public IPv4/IPv6 address and return `(record, safe_diagnostics)`.
        Never logs raw IP addresses or forwarded headers.
        """
        normalized_ip, ip_class = classify_client_ip(raw_ip)
        if not normalized_ip:
            with self._lock:
                prev_pair = (self._last_client_ip_class, self._last_lookup_outcome)
                self._last_client_ip_class = ip_class
                self._last_lookup_outcome = "invalid_client_ip"
                if prev_pair != (ip_class, "invalid_client_ip"):
                    logger.info("GeoIP lookup skipped: client_ip_class=%s outcome=invalid_client_ip", ip_class)
            return (
                build_location_record(source="unavailable"),
                {"client_ip_class": ip_class, "lookup_outcome": "invalid_client_ip"},
            )

        with self._lock:
            reader, is_expired, gen, ttl_s, reject_expired = self._ensure_reader()
            digest = hash_ip_cache_key(normalized_ip)
            cache_key = (gen, digest)
            now_mono = time.monotonic()

            if ttl_s > 0:
                cached = self._cache.get(cache_key)
                if cached and (now_mono - cached[0]) < ttl_s:
                    outcome = "found" if cached[1].get("source") == "ip_geolocation" else "not_found"
                    self._last_client_ip_class = ip_class
                    self._last_lookup_outcome = outcome
                    return dict(cached[1]), {
                        "client_ip_class": ip_class,
                        "lookup_outcome": outcome,
                        "fallback_provider": "cache",
                        "fallback_status": "cached",
                    }

            result: dict[str, Any]
            fb_provider = "none"
            fb_status = "disabled" if not allow_external_fallback else "not_needed"
            fallback_transient_failure = False
            if reader is None or (is_expired and reject_expired):
                if allow_external_fallback:
                    fb, fb_provider, fb_status = self._fetch_free_ip_fallback(normalized_ip)
                    if fb is not None:
                        result = fb
                        outcome = "found"
                    else:
                        result = build_location_record(source="unavailable")
                        outcome = "skipped_no_reader"
                        fallback_transient_failure = True
                else:
                    prev_pair = (self._last_client_ip_class, self._last_lookup_outcome)
                    self._last_client_ip_class = ip_class
                    self._last_lookup_outcome = "skipped_no_reader"
                    if prev_pair != (ip_class, "skipped_no_reader"):
                        logger.info("GeoIP lookup skipped: client_ip_class=%s outcome=skipped_no_reader", ip_class)
                    return (
                        build_location_record(source="unavailable"),
                        {
                            "client_ip_class": ip_class,
                            "lookup_outcome": "skipped_no_reader",
                            "fallback_provider": "none",
                            "fallback_status": "disabled",
                        },
                    )
            else:
                try:
                    city_record = reader.city(normalized_ip)
                    result = _extract_geolite2_fields(city_record, is_expired=is_expired)
                    outcome = "found" if result.get("source") == "ip_geolocation" else "not_found"
                except geoip2.errors.AddressNotFoundError:
                    result = build_location_record(source="unavailable")
                    outcome = "not_found"
                except (ValueError, OSError, maxminddb.InvalidDatabaseError) as exc:
                    logger.warning("GeoLite2 lookup error: %s", type(exc).__name__)
                    result = build_location_record(source="unavailable")
                    outcome = "lookup_error"

                # Trigger free HTTPS fallback only when primary GeoLite2 lacks city-level data
                needs_fallback = (
                    allow_external_fallback
                    and outcome in ("found", "not_found")
                    and not result.get("city")
                    and (
                        not result.get("state_or_region")
                        or (result.get("accuracy_radius_km") or 9999.0) >= 200.0
                    )
                )
                if needs_fallback:
                    fb, fb_provider, fb_status = self._fetch_free_ip_fallback(normalized_ip)
                    if fb is not None and (fb.get("city") or fb.get("state_or_region")):
                        result = {
                            **result,
                            **{k: v for k, v in fb.items() if v is not None},
                            "source": "ip_geolocation",
                        }
                        outcome = "found"
                    else:
                        fallback_transient_failure = True

            prev_pair = (self._last_client_ip_class, self._last_lookup_outcome)
            self._last_client_ip_class = ip_class
            self._last_lookup_outcome = outcome
            if prev_pair != (ip_class, outcome):
                logger.info("GeoIP lookup completed: client_ip_class=%s outcome=%s", ip_class, outcome)

            if ttl_s > 0 and outcome != "lookup_error" and not fallback_transient_failure:
                if len(self._cache) >= MAX_IP_CACHE_ENTRIES:
                    expired_keys = [
                        k for k, (ts, _) in self._cache.items() if (now_mono - ts) >= ttl_s or k[0] != gen
                    ]
                    for k in expired_keys:
                        self._cache.pop(k, None)
                    if len(self._cache) >= MAX_IP_CACHE_ENTRIES:
                        self._cache.clear()
                self._cache[cache_key] = (now_mono, result)

            return dict(result), {
                "client_ip_class": ip_class,
                "lookup_outcome": outcome,
                "fallback_provider": fb_provider,
                "fallback_status": fb_status,
            }

    def lookup_ip(self, raw_ip: str | None) -> dict[str, Any]:
        """Resolve a validated public IPv4/IPv6 address using the local GeoLite2-City database."""
        result, _ = self.lookup_ip_with_diagnostics(raw_ip)
        return result


_DEFAULT_MANAGER_LOCK = threading.Lock()
_DEFAULT_MANAGER: GeoIPDatabaseManager | None = None


def get_geoip_manager() -> GeoIPDatabaseManager:
    global _DEFAULT_MANAGER
    with _DEFAULT_MANAGER_LOCK:
        if _DEFAULT_MANAGER is None:
            settings = load_settings()
            _DEFAULT_MANAGER = GeoIPDatabaseManager(
                max_age_days=settings.geolite2_max_age_days,
                cache_ttl_s=float(settings.geolite2_cache_ttl_s),
                reject_expired=settings.geolite2_reject_expired,
            )
        return _DEFAULT_MANAGER


def reset_geoip_manager_for_tests() -> None:
    global _DEFAULT_MANAGER
    with _DEFAULT_MANAGER_LOCK:
        if _DEFAULT_MANAGER is not None:
            _DEFAULT_MANAGER.close()
            _DEFAULT_MANAGER = None


def lookup_ip_location(
    client_ip: str | None = None,
    *,
    manager: GeoIPDatabaseManager | None = None,
) -> dict[str, Any]:
    """Perform privacy-safe local GeoLite2 lookup for an IPv4 or IPv6 address."""
    mgr = manager or get_geoip_manager()
    return mgr.lookup_ip(client_ip)


def resolve_request_location_with_diagnostics(
    flask_request: Request,
    *,
    manager: GeoIPDatabaseManager | None = None,
    trust_cf_connecting_ip: bool = False,
    trusted_proxy_hops: int = 0,
    allow_external_fallback: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Extract trusted client IP from request and return `(location_record, safe_diagnostics)`."""
    mgr = manager or get_geoip_manager()
    norm_ip, ip_class, ip_source = extract_client_ip_with_source(
        flask_request,
        trust_cf_connecting_ip=trust_cf_connecting_ip,
        trusted_proxy_hops=trusted_proxy_hops,
    )
    if not norm_ip:
        record, diag = mgr.lookup_ip_with_diagnostics(None)
        diag["client_ip_class"] = ip_class
        diag["ip_extraction_source"] = ip_source
        return record, diag
    record, diag = mgr.lookup_ip_with_diagnostics(
        norm_ip,
        allow_external_fallback=allow_external_fallback,
    )
    diag["ip_extraction_source"] = ip_source
    return record, diag


def resolve_request_location(
    flask_request: Request,
    *,
    manager: GeoIPDatabaseManager | None = None,
    trust_cf_connecting_ip: bool = False,
    trusted_proxy_hops: int = 0,
) -> dict[str, Any]:
    """Extract trusted client IP from request and resolve canonical approximate location."""
    record, _ = resolve_request_location_with_diagnostics(
        flask_request,
        manager=manager,
        trust_cf_connecting_ip=trust_cf_connecting_ip,
        trusted_proxy_hops=trusted_proxy_hops,
    )
    return record
