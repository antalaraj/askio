import logging
import math
import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote_plus

import httpx

logger = logging.getLogger("Askio.location")

_SUBDISTRICT_DESC_RE = re.compile(
    r"\b(?:taluka|tehsil|tahsil|mandal|sub-?district|block|circle)\b",
    re.IGNORECASE,
)
_GENUINE_SETTLEMENT_DESC_RE = re.compile(
    r"\b(?:city|town|village|municipality|municipal corporation|metropolis|capital)\b",
    re.IGNORECASE,
)
_DISTRICT_SUFFIX_RE = re.compile(
    r"\s+(?:urban\s+|rural\s+|suburban\s+|metropolitan\s+)?district$",
    re.IGNORECASE,
)

MAX_RESPONSE_BYTES = 131_072
REVERSE_CACHE_TTL_S = 1800.0
IP_CACHE_TTL_S = 900.0
COORD_STALE_AGE_S = 1800.0
COARSE_GPS_ACCURACY_M = 2000.0

# Bounded caches with TTL expiration
_reverse_geocode_cache: dict[tuple[float, float], tuple[float, dict[str, Any]]] = {}
_ip_location_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_city_search_cache: dict[tuple[str, int], tuple[float, list[dict[str, Any]]]] = {}
_last_nominatim_call_monotonic: float = 0.0


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _strip_district_suffix(name: str | None) -> str:
    return _DISTRICT_SUFFIX_RE.sub("", (name or "").strip()).strip()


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
    # Reject (0.0, 0.0) uninitialized "null island" coordinates
    if abs(lat_f) < 1e-6 and abs(lon_f) < 1e-6:
        return False
    return True


def classify_gps_accuracy(accuracy_m: float | None) -> str:
    """
    Classify browser-reported GPS accuracy radius (application quality thresholds,
    never a guarantee of physical location).
    """
    if accuracy_m is None or not math.isfinite(accuracy_m) or accuracy_m < 0:
        return "unknown"
    if accuracy_m <= 25:
        return "excellent"
    if accuracy_m <= 100:
        return "good"
    if accuracy_m <= 500:
        return "moderate"
    if accuracy_m <= 2000:
        return "low"
    return "very_low"


def _parse_iso_age_seconds(timestamp: str | None) -> float | None:
    if not timestamp or not isinstance(timestamp, str):
        return None
    try:
        cleaned = timestamp.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0.0, (datetime.now(UTC) - dt).total_seconds())
    except ValueError:
        return None


def evaluate_location_quality(
    *,
    latitude: float | None,
    longitude: float | None,
    accuracy_m: float | None,
    source: str,
    geocoding_confidence: str = "medium",
    timestamp: str | None = None,
) -> dict[str, Any]:
    """
    Evaluate coordinate validity, freshness, GPS accuracy tier, and overall
    location confidence without conflating GPS precision with geocoder confidence.
    """
    coords_valid = _is_valid_coords(latitude, longitude)
    age_s = _parse_iso_age_seconds(timestamp)
    is_stale = age_s is not None and age_s > COORD_STALE_AGE_S

    if source == "manual":
        return {
            "coords_valid": coords_valid,
            "accuracy_quality": "user_selected",
            "geocoding_confidence": "high" if coords_valid else "low",
            "confidence": "medium" if coords_valid else "low",
            "is_stale": False,
        }

    if source == "ip":
        return {
            "coords_valid": coords_valid,
            "accuracy_quality": "approximate_ip",
            "geocoding_confidence": geocoding_confidence if coords_valid else "low",
            "confidence": "low",
            "is_stale": is_stale,
        }

    if source == "gps" and coords_valid:
        acc_quality = classify_gps_accuracy(accuracy_m)
        if is_stale or acc_quality in ("very_low", "low", "unknown") or geocoding_confidence == "low":
            overall = "low"
        elif acc_quality == "moderate" or geocoding_confidence == "medium":
            overall = "medium"
        else:
            overall = "high"
        return {
            "coords_valid": True,
            "accuracy_quality": acc_quality,
            "geocoding_confidence": geocoding_confidence,
            "confidence": overall,
            "is_stale": is_stale,
        }

    return {
        "coords_valid": False,
        "accuracy_quality": "unavailable",
        "geocoding_confidence": "low",
        "confidence": "low",
        "is_stale": False,
    }


def build_location_record(
    *,
    latitude: float | None = None,
    longitude: float | None = None,
    accuracy_m: float | None = None,
    locality: str | None = None,
    neighbourhood: str | None = None,
    subdistrict: str | None = None,
    city: str = "",
    district: str | None = None,
    state: str | None = None,
    country: str | None = None,
    country_code: str | None = None,
    postal_code: str | None = None,
    timezone_name: str | None = None,
    source: str = "gps",
    geocoding_confidence: str = "medium",
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Create a canonical normalized Askio location record."""
    clean_source = source if source in ("gps", "ip", "manual") else "unavailable"
    ts = timestamp or _utc_now_iso()
    quality = evaluate_location_quality(
        latitude=latitude,
        longitude=longitude,
        accuracy_m=accuracy_m,
        source=clean_source,
        geocoding_confidence=geocoding_confidence,
        timestamp=ts,
    )

    if clean_source == "manual":
        status = "MANUALLY_SELECTED" if quality["coords_valid"] else "LOCATION_UNAVAILABLE"
    elif clean_source == "ip":
        status = "IP_ESTIMATED" if quality["coords_valid"] else "LOCATION_UNAVAILABLE"
    elif clean_source == "gps" and quality["coords_valid"]:
        status = "AUTO_DETECTED"
    else:
        status = "LOCATION_UNAVAILABLE"

    coords_valid = bool(quality["coords_valid"])
    return {
        "latitude": round(float(latitude), 6) if (coords_valid and latitude is not None) else None,
        "longitude": round(float(longitude), 6) if (coords_valid and longitude is not None) else None,
        "accuracy_m": round(float(accuracy_m), 1)
        if accuracy_m is not None and math.isfinite(accuracy_m) and accuracy_m >= 0
        else None,
        "locality": (locality or "").strip()[:120] or None,
        "neighbourhood": (neighbourhood or "").strip()[:120] or None,
        "subdistrict": (subdistrict or "").strip()[:120] or None,
        "city": (city or "").strip()[:120],
        "district": _strip_district_suffix(district)[:120] or None,
        "state": (state or "").strip()[:100] or None,
        "country": (country or "").strip()[:100] or None,
        "country_code": (country_code or "").strip().upper()[:8] or None,
        "postal_code": (postal_code or "").strip()[:24] or None,
        "timezone": (timezone_name or "").strip()[:80] or None,
        "source": clean_source if status != "LOCATION_UNAVAILABLE" else "unavailable",
        "status": status,
        "accuracy_quality": quality["accuracy_quality"],
        "geocoding_confidence": quality["geocoding_confidence"],
        "confidence": quality["confidence"],
        "timestamp": ts,
    }


def _safe_get_json(url: str, headers: dict[str, str] | None = None, timeout: float = 4.0) -> dict[str, Any] | None:
    """Perform bounded HTTPS-only JSON fetch with size cap and timeout."""
    if not url.startswith("https://"):
        raise ValueError("Only HTTPS location provider URLs are permitted.")
    with httpx.Client(timeout=timeout) as client:
        with client.stream("GET", url, headers=headers or {}) as resp:
            if resp.status_code != 200:
                return None
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_bytes():
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    logger.warning("Location provider payload exceeded %d bytes; truncating/aborting.", MAX_RESPONSE_BYTES)
                    return None
                chunks.append(chunk)
            import json
            return json.loads(b"".join(chunks).decode("utf-8"))


def resolve_location_from_providers(
    bdc_data: dict[str, Any] | None,
    nominatim_data: dict[str, Any] | None,
    lat: float,
    lon: float,
    accuracy_m: float | None = None,
    source: str = "gps",
) -> dict[str, Any]:
    """
    Reconcile BigDataCloud and optional Nominatim administrative hierarchies into
    accurate, separate geographic fields without blindly overwriting subdistricts.
    """
    bdc = bdc_data if isinstance(bdc_data, dict) else {}
    nom_addr = (nominatim_data or {}).get("address") if isinstance(nominatim_data, dict) else {}
    if not isinstance(nom_addr, dict):
        nom_addr = {}

    admin_items = [
        item
        for item in ((bdc.get("localityInfo") or {}).get("administrative") or [])
        if isinstance(item, dict)
    ]

    district_raw = ""
    for item in admin_items:
        if item.get("adminLevel") == 5 or "district" in str(item.get("description", "")).lower():
            district_raw = str(item.get("name") or "").strip()
            if district_raw:
                break
    nom_district = str(nom_addr.get("state_district") or nom_addr.get("district") or "").strip()
    district = _strip_district_suffix(district_raw or nom_district) or None

    raw_bdc_city = str(bdc.get("city") or "").strip()
    raw_bdc_locality = str(bdc.get("locality") or "").strip()

    nom_city = str(nom_addr.get("city") or "").strip()
    nom_town = str(nom_addr.get("town") or "").strip()
    nom_village = str(nom_addr.get("village") or "").strip()
    nom_suburb = str(nom_addr.get("suburb") or nom_addr.get("city_district") or "").strip()
    nom_neighbourhood = str(nom_addr.get("neighbourhood") or nom_addr.get("quarter") or "").strip()
    nom_county = str(nom_addr.get("county") or "").strip()

    city_admins = [
        item for item in admin_items if str(item.get("name") or "").strip().lower() == raw_bdc_city.lower()
    ]
    is_bdc_genuine_settlement = bool(raw_bdc_city) and any(
        _GENUINE_SETTLEMENT_DESC_RE.search(str(item.get("description") or ""))
        and not _SUBDISTRICT_DESC_RE.search(str(item.get("description") or ""))
        for item in city_admins
    )
    is_bdc_subdistrict = bool(raw_bdc_city) and not is_bdc_genuine_settlement and (
        bool(_SUBDISTRICT_DESC_RE.search(raw_bdc_city))
        or any(_SUBDISTRICT_DESC_RE.search(str(item.get("description") or "")) for item in city_admins)
    )

    subdistrict = (
        nom_county
        or (raw_bdc_city if is_bdc_subdistrict else "")
        or next(
            (
                str(item.get("name") or "").strip()
                for item in admin_items
                if item.get("adminLevel") == 6 and _SUBDISTRICT_DESC_RE.search(str(item.get("description") or ""))
            ),
            "",
        )
        or None
    )
    neighbourhood = nom_neighbourhood or nom_suburb or None
    locality = nom_village or nom_suburb or raw_bdc_locality or (raw_bdc_city if is_bdc_subdistrict else None) or None

    is_coarse_gps = accuracy_m is None or (
        math.isfinite(accuracy_m) and accuracy_m > COARSE_GPS_ACCURACY_M
    )

    resolved_city = ""
    geocoding_confidence = "medium"

    if nom_city or nom_town:
        resolved_city = nom_city or nom_town
        geocoding_confidence = "high"
    elif raw_bdc_city and not is_bdc_subdistrict:
        # Handle metro border wards where BDC sets city to adjacent taluka seat
        # while locality itself explicitly identifies the metro city/district.
        has_level6_subdistrict = any(
            item.get("adminLevel") == 6 and _SUBDISTRICT_DESC_RE.search(str(item.get("description") or ""))
            for item in admin_items
        )
        if (
            district
            and raw_bdc_locality
            and raw_bdc_locality.lower() == district.lower()
            and raw_bdc_city.lower() != district.lower()
            and has_level6_subdistrict
        ):
            resolved_city = district
            geocoding_confidence = "medium"
        else:
            resolved_city = _strip_district_suffix(raw_bdc_city) or raw_bdc_city
            if nom_city and nom_city.lower() != resolved_city.lower():
                geocoding_confidence = "medium"
            else:
                geocoding_confidence = "high" if is_bdc_genuine_settlement or bool(raw_bdc_city) else "medium"
    elif district and raw_bdc_locality and raw_bdc_locality.lower() == district.lower():
        resolved_city = district
        geocoding_confidence = "medium"
    elif is_bdc_subdistrict and district and is_coarse_gps:
        # Coarse/low-accuracy GPS landing inside a subdistrict without independent town status:
        # resolve metro district context as display city while preserving `locality` and `subdistrict`.
        resolved_city = district
        geocoding_confidence = "low"
    else:
        # Accurate GPS inside a village/taluka outside city boundaries: preserve actual place name.
        resolved_city = (
            nom_village
            or _strip_district_suffix(raw_bdc_city)
            or raw_bdc_locality
            or district
            or str(bdc.get("principalSubdivision") or nom_addr.get("state") or "").strip()
        )
        geocoding_confidence = "medium" if resolved_city else "low"

    return build_location_record(
        latitude=lat,
        longitude=lon,
        accuracy_m=accuracy_m,
        locality=locality,
        neighbourhood=neighbourhood,
        subdistrict=subdistrict,
        city=resolved_city,
        district=district,
        state=str(bdc.get("principalSubdivision") or nom_addr.get("state") or "").strip() or None,
        country=str(bdc.get("countryName") or nom_addr.get("country") or "").strip() or None,
        country_code=str(bdc.get("countryCode") or nom_addr.get("country_code") or "").strip() or None,
        postal_code=str(bdc.get("postcode") or nom_addr.get("postcode") or "").strip() or None,
        source=source,
        geocoding_confidence=geocoding_confidence,
    )


def reverse_geocode_coords(
    lat: float,
    lon: float,
    accuracy_m: float | None = None,
    use_nominatim_tiebreaker: bool = True,
) -> dict[str, Any] | None:
    """
    Resolve coordinates to structured geographic fields via HTTPS-only providers
    with rounded-coordinate TTL caching and Nominatim rate compliance.
    """
    global _last_nominatim_call_monotonic
    if lat is None or lon is None or not _is_valid_coords(lat, lon):
        return None

    cache_key = (round(float(lat), 3), round(float(lon), 3))
    now_mono = time.monotonic()
    cached = _reverse_geocode_cache.get(cache_key)
    if cached and (now_mono - cached[0]) < REVERSE_CACHE_TTL_S:
        # Recompute accuracy quality & timestamp for the caller's exact GPS accuracy
        rec = dict(cached[1])
        return build_location_record(
            latitude=float(lat),
            longitude=float(lon),
            accuracy_m=accuracy_m,
            locality=rec.get("locality"),
            neighbourhood=rec.get("neighbourhood"),
            subdistrict=rec.get("subdistrict"),
            city=rec.get("city", ""),
            district=rec.get("district"),
            state=rec.get("state"),
            country=rec.get("country"),
            country_code=rec.get("country_code"),
            postal_code=rec.get("postal_code"),
            source="gps",
            geocoding_confidence=rec.get("geocoding_confidence", "medium"),
        )

    bdc_data: dict[str, Any] | None = None
    try:
        bdc_url = (
            f"https://api.bigdatacloud.net/data/reverse-geocode-client"
            f"?latitude={lat}&longitude={lon}&localityLanguage=en"
        )
        bdc_data = _safe_get_json(bdc_url, timeout=4.0)
    except Exception as e:
        logger.warning("BigDataCloud reverse geocoding failed: %s", str(e))

    nom_data: dict[str, Any] | None = None
    prelim = resolve_location_from_providers(bdc_data, None, float(lat), float(lon), accuracy_m, "gps")
    needs_tiebreaker = (
        use_nominatim_tiebreaker
        and (not bdc_data or not prelim["city"] or prelim["geocoding_confidence"] == "low")
        and (now_mono - _last_nominatim_call_monotonic) >= 1.05
    )
    if needs_tiebreaker:
        try:
            _last_nominatim_call_monotonic = now_mono
            nom_url = (
                f"https://nominatim.openstreetmap.org/reverse"
                f"?format=jsonv2&lat={lat}&lon={lon}&zoom=14&accept-language=en"
            )
            nom_data = _safe_get_json(
                nom_url,
                headers={"User-Agent": "Askio/2.0 (https://github.com/antalaraj/askio)"},
                timeout=4.0,
            )
        except Exception as e:
            logger.debug("Nominatim tiebreaker skipped due to error: %s", str(e))

    if not bdc_data and not nom_data:
        return None

    record = resolve_location_from_providers(bdc_data, nom_data, float(lat), float(lon), accuracy_m, "gps")
    if len(_reverse_geocode_cache) >= 256:
        _reverse_geocode_cache.clear()
    _reverse_geocode_cache[cache_key] = (now_mono, record)
    return record


def get_ip_fallback_location(client_ip: str | None = None) -> dict[str, Any] | None:
    """
    HTTPS-only IP geolocation estimate, strictly labeled IP_ESTIMATED and low confidence.
    Never called or represented as equivalent to GPS.
    """
    ip_key = (client_ip or "").strip()
    is_local = (
        not ip_key
        or ip_key in ("127.0.0.1", "::1", "localhost", "unknown")
        or ip_key.startswith(("10.", "192.168.", "172."))
    )
    lookup_key = "local" if is_local else ip_key

    now_mono = time.monotonic()
    cached = _ip_location_cache.get(lookup_key)
    if cached and (now_mono - cached[0]) < IP_CACHE_TTL_S:
        return dict(cached[1])

    def _cache_ip(rec: dict[str, Any]) -> dict[str, Any]:
        if len(_ip_location_cache) >= 256:
            _ip_location_cache.clear()
        _ip_location_cache[lookup_key] = (now_mono, rec)
        return rec

    try:
        ipwho_url = "https://ipwho.is/" if is_local else f"https://ipwho.is/{quote_plus(ip_key)}"
        data = _safe_get_json(ipwho_url, timeout=3.0)
        if data and data.get("success") is True and _is_valid_coords(data.get("latitude"), data.get("longitude")):
            city = str(data.get("city") or "").strip()
            region = str(data.get("region") or "").strip() or None
            rec = build_location_record(
                latitude=float(data["latitude"]),
                longitude=float(data["longitude"]),
                locality=city or None,
                city=city or (region or "") or str(data.get("country") or ""),
                state=region,
                country=str(data.get("country") or "").strip() or None,
                country_code=str(data.get("country_code") or "").strip() or None,
                postal_code=str(data.get("postal") or "").strip() or None,
                timezone_name=str((data.get("timezone") or {}).get("id") or "").strip() or None,
                source="ip",
                geocoding_confidence="low",
            )
            logger.info("IP-based location estimate resolved via ipwho.is (%s)", rec["city"] or "unknown")
            return _cache_ip(rec)
    except Exception as e:
        logger.debug("ipwho.is lookup failed: %s", str(e))

    try:
        ipapi_url = "https://ipapi.co/json/" if is_local else f"https://ipapi.co/{quote_plus(ip_key)}/json/"
        data = _safe_get_json(
            ipapi_url,
            headers={"User-Agent": "Askio/2.0 (https://github.com/antalaraj/askio)"},
            timeout=3.0,
        )
        if data and not data.get("error") and _is_valid_coords(data.get("latitude"), data.get("longitude")):
            city = str(data.get("city") or "").strip()
            region = str(data.get("region") or "").strip() or None
            rec = build_location_record(
                latitude=float(data["latitude"]),
                longitude=float(data["longitude"]),
                locality=city or None,
                city=city or (region or "") or str(data.get("country_name") or ""),
                state=region,
                country=str(data.get("country_name") or "").strip() or None,
                country_code=str(data.get("country_code") or "").strip() or None,
                postal_code=str(data.get("postal") or "").strip() or None,
                timezone_name=str(data.get("timezone") or "").strip() or None,
                source="ip",
                geocoding_confidence="low",
            )
            logger.info("IP-based location estimate resolved via ipapi.co (%s)", rec["city"] or "unknown")
            return _cache_ip(rec)
    except Exception as e:
        logger.warning("HTTPS IP geolocation fallback unavailable: %s", str(e))

    return None


def search_city_locations(query: str, count: int = 5) -> list[dict[str, Any]]:
    """Search cities via Open-Meteo Geocoding API (HTTPS, zero-cost, TTL cached)."""
    cleaned = (query or "").strip()
    if len(cleaned) < 2:
        return []
    safe_count = max(1, min(count, 8))
    cache_key = (cleaned.lower(), safe_count)
    now_mono = time.monotonic()
    cached = _city_search_cache.get(cache_key)
    if cached and (now_mono - cached[0]) < REVERSE_CACHE_TTL_S:
        return [dict(item) for item in cached[1]]

    geo_url = (
        f"https://geocoding-api.open-meteo.com/v1/search"
        f"?name={quote_plus(cleaned)}&count={safe_count}&language=en"
    )
    try:
        data = _safe_get_json(geo_url, timeout=4.0)
        results = (data or {}).get("results") or []
        formatted: list[dict[str, Any]] = []
        for item in results:
            name = str(item.get("name") or "").strip()
            admin1 = str(item.get("admin1") or "").strip()
            admin2 = _strip_district_suffix(str(item.get("admin2") or "").strip())
            country = str(item.get("country") or "").strip()
            if not name or not _is_valid_coords(item.get("latitude"), item.get("longitude")):
                continue
            parts = [p for p in (name, admin1, country) if p]
            formatted.append(
                {
                    "name": name,
                    "city": name,
                    "district": admin2 or None,
                    "state": admin1 or None,
                    "admin1": admin1,
                    "country": country or None,
                    "country_code": str(item.get("country_code") or "").strip().upper() or None,
                    "timezone": str(item.get("timezone") or "").strip() or None,
                    "label": ", ".join(parts),
                    "latitude": round(float(item["latitude"]), 6),
                    "longitude": round(float(item["longitude"]), 6),
                }
            )
        if len(_city_search_cache) >= 256:
            _city_search_cache.clear()
        _city_search_cache[cache_key] = (now_mono, formatted)
        return formatted
    except Exception as e:
        logger.warning("City search failed for query '%s': %s", cleaned[:40], str(e))
        return []


def sanitize_client_location(raw_location: Any) -> dict[str, Any] | None:
    """
    Validate and normalize client-supplied location metadata so invalid or
    unverified payloads are never trusted blindly.
    """
    if not isinstance(raw_location, dict):
        return None
    lat = raw_location.get("latitude")
    lon = raw_location.get("longitude")
    if lat is None or lon is None or not _is_valid_coords(lat, lon):
        return None

    raw_acc = raw_location.get("accuracy_m", raw_location.get("accuracy"))
    accuracy_m: float | None = None
    if raw_acc is not None:
        try:
            acc_val = float(raw_acc)
            if math.isfinite(acc_val) and acc_val >= 0:
                accuracy_m = acc_val
        except (TypeError, ValueError):
            accuracy_m = None

    raw_source = str(raw_location.get("source") or "gps").strip().lower()
    if raw_source not in ("gps", "ip", "manual"):
        raw_source = "gps"

    raw_geo_conf = str(raw_location.get("geocoding_confidence") or "medium").strip().lower()
    if raw_geo_conf not in ("high", "medium", "low"):
        raw_geo_conf = "medium"

    return build_location_record(
        latitude=float(lat),
        longitude=float(lon),
        accuracy_m=accuracy_m,
        locality=str(raw_location.get("locality") or "").strip() or None,
        neighbourhood=str(raw_location.get("neighbourhood") or "").strip() or None,
        subdistrict=str(raw_location.get("subdistrict") or "").strip() or None,
        city=str(raw_location.get("city") or "").strip(),
        district=str(raw_location.get("district") or "").strip() or None,
        state=str(raw_location.get("state") or "").strip() or None,
        country=str(raw_location.get("country") or "").strip() or None,
        country_code=str(raw_location.get("country_code") or "").strip() or None,
        postal_code=str(raw_location.get("postal_code") or "").strip() or None,
        timezone_name=str(raw_location.get("timezone") or "").strip() or None,
        source=raw_source,
        geocoding_confidence=raw_geo_conf,
        timestamp=str(raw_location.get("timestamp") or "").strip() or None,
    )
