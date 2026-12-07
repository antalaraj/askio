import logging
import re
from typing import Any
from urllib.parse import quote_plus

import httpx

from services.location_service import _is_valid_coords

logger = logging.getLogger("Askio.weather")

COORDINATE_MAX_UNCERTAINTY_KM = 50.0

WMO_WEATHER_CODES = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Foggy",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Slight snow fall",
    73: "Moderate snow fall",
    75: "Heavy snow fall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}

WEATHER_KEYWORDS = re.compile(
    r"\b(weather|temperature|forecast|rain|raining|snow|snowing|sunny|cloudy|wind|windy|humidity|how cold|how hot|climate|temp|degrees)\b",
    re.IGNORECASE,
)


_GENERIC_QUERY_WORDS = frozenset(
    {
        "what", "is", "are", "the", "a", "an", "current", "weather", "temperature", "forecast",
        "climate", "today", "tomorrow", "now", "right", "like", "how", "hows", "in", "for",
        "at", "of", "tell", "me", "about", "please", "can", "you", "check", "show", "temp",
        "give", "area", "city", "location", "local", "live", "my", "here", "this", "our", "outside",
    }
)


def _strip_generic_city_words(raw_phrase: str) -> str | None:
    tokens = re.findall(r"[a-zA-Z]+", (raw_phrase or "").strip())
    meaningful = [tok for tok in tokens if tok.lower() not in _GENERIC_QUERY_WORDS]
    if 1 <= len(meaningful) <= 4:
        return " ".join(meaningful)
    return None


def extract_city_candidate(query: str) -> str | None:
    """Extract explicit city name from user weather queries (`user_query`)."""
    cleaned = query.strip().rstrip("?.,!")

    m = re.search(
        r"(?:weather|temperature|forecast|climate)\s+(?:in|for|at|of)\s+([a-zA-Z\s,]+?)(?:\s+(?:today|tomorrow|now|currently|\?|$)|$|\?|\.)",
        cleaned,
        re.IGNORECASE,
    )
    if m:
        stripped = _strip_generic_city_words(m.group(1))
        if stripped:
            return stripped

    m = re.search(r"^([a-zA-Z\s,]+?)\s+(?:weather|temperature|forecast|climate|temp)", cleaned, re.IGNORECASE)
    if m:
        stripped = _strip_generic_city_words(m.group(1))
        if stripped:
            return stripped

    return _strip_generic_city_words(cleaned)


def format_location_source_note(loc: dict[str, Any] | None) -> str:
    """Return an honest source precision descriptor (never claiming GPS/street accuracy for IP)."""
    if not isinstance(loc, dict):
        return ""
    src = loc.get("source")
    if src == "user_query":
        return "explicitly requested location (user_query)"
    if src == "ip_geolocation":
        city = str(loc.get("city") or "").strip()
        rad = loc.get("accuracy_radius_km")
        city_hint = f"detected city: {city}, " if city else ""
        if isinstance(rad, (int, float)):
            return (
                f"approximate IP geolocation ({city_hint}"
                f"estimated radius ~±{round(rad)} km — city-level estimate, not street-level accuracy)"
            )
        return f"approximate IP geolocation ({city_hint}city-level estimate, not street-level accuracy)"
    return ""


def get_weather_by_coords(
    lat: float,
    lon: float,
    location_label: str = "Approximate Location",
    source_note: str = "",
) -> str | None:
    """Fetch current real-time weather from Open-Meteo for given coordinates."""
    if not _is_valid_coords(lat, lon):
        return None
    label = (location_label or "").strip() or "Approximate Location"
    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        f"&current=temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m"
        f"&timezone=auto"
    )
    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(url)
            if resp.status_code != 200:
                logger.warning("Open-Meteo API returned status %d", resp.status_code)
                return None
            data = resp.json()
            current = data.get("current")
            if not current:
                return None

            temp_c = current.get("temperature_2m")
            temp_f = round(temp_c * 9 / 5 + 32, 1) if temp_c is not None else None
            apparent_c = current.get("apparent_temperature")
            apparent_f = round(apparent_c * 9 / 5 + 32, 1) if apparent_c is not None else None
            humidity = current.get("relative_humidity_2m")
            precip = current.get("precipitation", 0.0)
            wind_kmh = current.get("wind_speed_10m")
            code = current.get("weather_code", 0)
            condition = WMO_WEATHER_CODES.get(code, "Clear sky")

            note_line = f"- Precision / Source: {source_note}\n" if source_note else ""
            return (
                f"[LIVE REAL-TIME WEATHER DATA FOR {label.upper()}]\n"
                f"- Location: {label}\n"
                f"{note_line}"
                f"- Condition: {condition}\n"
                f"- Temperature: {temp_c}°C ({temp_f}°F)\n"
                f"- Feels Like: {apparent_c}°C ({apparent_f}°F)\n"
                f"- Relative Humidity: {humidity}%\n"
                f"- Wind Speed: {wind_kmh} km/h\n"
                f"- Precipitation: {precip} mm\n\n"
                f"CRITICAL INSTRUCTION FOR ASKIO: Present these live temperature and conditions accurately. "
                f"When the source is approximate IP geolocation, describe the location honestly as approximate "
                f"and never claim street-level, neighborhood, GPS, or 100% accuracy."
            )
    except Exception as e:
        logger.warning("Error fetching weather for '%s': %s", label, str(e))
        return None


def get_weather_by_city(
    city_name: str,
    source_note: str = "explicitly requested location (user_query)",
    display_label_override: str | None = None,
) -> str | None:
    """Geocode a city via free Open-Meteo Geocoding API and fetch current weather."""
    cleaned = (city_name or "").strip()
    if not cleaned or len(cleaned) < 2:
        return None

    geo_url = f"https://geocoding-api.open-meteo.com/v1/search?name={quote_plus(cleaned)}&count=1&language=en"
    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(geo_url)
            if resp.status_code != 200:
                return None
            data = resp.json()
            results = data.get("results")
            if not results:
                return None

            top = results[0]
            lat = top.get("latitude")
            lon = top.get("longitude")
            name = top.get("name")
            country = top.get("country", "")
            location_label = display_label_override or (f"{name}, {country}" if country else str(name or cleaned))

            if _is_valid_coords(lat, lon):
                return get_weather_by_coords(
                    float(lat),
                    float(lon),
                    location_label,
                    source_note=source_note,
                )
    except Exception as e:
        logger.warning("Error geocoding city '%s': %s", city_name[:40], str(e))
        return None

    return None


def resolve_local_weather_for_location(location: dict[str, Any] | None) -> str | None:
    """
    Fetch weather for IP-derived location context:
    - Prefers city-based lookup when IP coordinates are missing or too uncertain (> 50 km radius).
    - Uses approximate IP coordinates when city-level radius is reasonable (<= 50 km), always carrying
      an honest approximate source note.
    """
    if not isinstance(location, dict) or location.get("source") != "ip_geolocation":
        return None

    city = str(location.get("city") or "").strip()
    region = str(location.get("state_or_region") or "").strip()
    country = str(location.get("country") or "").strip()
    display = ", ".join(p for p in (city, region, country) if p) or "Approximate Area"
    source_note = format_location_source_note(location)

    lat = location.get("latitude")
    lon = location.get("longitude")
    has_coords = _is_valid_coords(lat, lon)
    rad = location.get("accuracy_radius_km")
    coords_uncertain = (not has_coords) or rad is None or float(rad) > COORDINATE_MAX_UNCERTAINTY_KM

    if city and coords_uncertain:
        weather = get_weather_by_city(
            city,
            source_note=source_note,
            display_label_override=display,
        )
        if weather:
            return weather

    if has_coords and lat is not None and lon is not None:
        if rad is None or float(rad) <= 200.0:
            weather = get_weather_by_coords(
                float(lat),
                float(lon),
                display,
                source_note=source_note,
            )
            if weather:
                return weather

    if city:
        return get_weather_by_city(
            city,
            source_note=source_note,
            display_label_override=display,
        )

    return None


def detect_and_get_weather_context(user_text: str, client_info: dict[str, Any] | None = None) -> str | None:
    """
    Detect weather queries and resolve live weather:
    1. Explicit external city requested in user prompt (`user_query`) always wins.
    2. Otherwise automatically uses GeoLite2 IP-derived location context.
    """
    if not user_text or not WEATHER_KEYWORDS.search(user_text):
        return None

    client_info = client_info or {}
    location = client_info.get("location") or {}
    known_local = {
        str(location.get(k) or "").strip().lower()
        for k in ("city", "district", "state_or_region")
        if location.get(k)
    }

    city_candidate = extract_city_candidate(user_text)
    if city_candidate and city_candidate.lower() not in known_local:
        logger.info("Detected explicit city candidate in weather query: '%s'", city_candidate[:40])
        weather = get_weather_by_city(city_candidate, source_note="explicitly requested location (user_query)")
        if weather:
            return weather

    return resolve_local_weather_for_location(location)
