import logging
import re
from typing import Any
from urllib.parse import quote_plus

import httpx

from services.location_service import (
    _is_valid_coords,
    get_ip_fallback_location,
    resolve_location_from_providers,
    reverse_geocode_coords,
    search_city_locations,
)

logger = logging.getLogger("Askio.weather")

# WMO Weather interpretation codes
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


def extract_city_candidate(query: str) -> str | None:
    """Extracts explicit city candidate from user weather queries."""
    cleaned = query.strip().rstrip("?.,!")

    m = re.search(
        r"(?:weather|temperature|forecast|climate)\s+(?:in|for|at|of)\s+([a-zA-Z\s,]+?)(?:\s+(?:today|tomorrow|now|currently|\?|$)|$|\?|\.)",
        cleaned,
        re.IGNORECASE,
    )
    if m:
        return m.group(1).strip()

    m = re.search(r"^([a-zA-Z\s,]+?)\s+(?:weather|temperature|forecast|climate|temp)", cleaned, re.IGNORECASE)
    if m:
        candidate = m.group(1).strip()
        if candidate.lower() not in {"current", "today", "live", "local", "my", "the", "what is", "how is"}:
            return candidate

    stop_words = {
        "what", "is", "the", "current", "weather", "temperature", "forecast", "climate", "today",
        "now", "right", "like", "how", "hows", "in", "for", "at", "of", "tell", "me", "about",
        "please", "can", "you", "check", "show", "temp", "give",
    }
    words = re.findall(r"[a-zA-Z]+", cleaned.lower())
    filtered = [w for w in words if w not in stop_words]
    if 1 <= len(filtered) <= 3:
        return " ".join(filtered)

    return None


def format_location_source_note(loc: dict[str, Any] | None) -> str:
    """Return an honest source precision descriptor for weather responses."""
    if not isinstance(loc, dict):
        return ""
    src = loc.get("source")
    if src == "ip":
        return "IP-based estimate (approximate location)"
    if src == "manual":
        return "user-selected city coordinates"
    if src == "gps":
        acc = loc.get("accuracy_m", loc.get("accuracy"))
        if isinstance(acc, (int, float)):
            if acc > 2000:
                return f"approximate browser geolocation (~{round(acc / 1000, 1)} km uncertainty radius)"
            if acc > 500:
                return f"approximate browser geolocation (~{round(acc)} m uncertainty radius)"
            return f"device/browser geolocation (~{round(acc)} m estimated uncertainty radius)"
        return "device/browser geolocation coordinates"
    return ""


def get_weather_by_coords(
    lat: float,
    lon: float,
    location_label: str = "Current Location",
    source_note: str = "",
) -> str | None:
    """Fetch current real-time weather from Open-Meteo for actual latitude/longitude coordinates."""
    if not _is_valid_coords(lat, lon):
        return None
    label = (location_label or "").strip() or "Current Location"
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
                f"CRITICAL INSTRUCTION FOR ASKIO: You HAVE real-time data for this location right now. "
                f"Directly present this live temperature, condition, humidity, and details accurately. "
                f"If Precision/Source says IP-based estimate or approximate, state that clearly and never claim 100% accuracy."
            )
    except Exception as e:
        logger.warning("Error fetching weather for '%s': %s", label, str(e))
        return None


def get_weather_by_city(city_name: str) -> str | None:
    """Geocode an explicitly requested city and fetch its current weather from Open-Meteo."""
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
            location_label = f"{name}, {country}" if country else str(name or cleaned)

            if _is_valid_coords(lat, lon):
                return get_weather_by_coords(
                    float(lat),
                    float(lon),
                    location_label,
                    source_note="geocoded city coordinates",
                )
    except Exception as e:
        logger.warning("Error geocoding city '%s': %s", city_name[:40], str(e))
        return None

    return None


def detect_and_get_weather_context(user_text: str, client_info: dict[str, Any] | None = None) -> str | None:
    """
    Detect weather queries and fetch live weather prioritizing:
    1. Actual client coordinates when querying user's local weather or matching their resolved city
    2. Explicit external city requested in query
    3. HTTPS IP fallback (only when client coords unavailable)
    """
    if not user_text or not WEATHER_KEYWORDS.search(user_text):
        return None

    client_info = client_info or {}
    location = client_info.get("location") or {}
    lat = location.get("latitude")
    lon = location.get("longitude")
    has_coords = _is_valid_coords(lat, lon)
    city_label = str(location.get("city") or "").strip()
    known_local = {
        str(location.get(k) or "").strip().lower()
        for k in ("city", "locality", "subdistrict", "district")
        if location.get(k)
    }

    city_candidate = extract_city_candidate(user_text)
    if city_candidate and (not has_coords or city_candidate.lower() not in known_local):
        logger.info("Detected external city candidate in weather query: '%s'", city_candidate[:40])
        weather = get_weather_by_city(city_candidate)
        if weather:
            return weather

    if has_coords and lat is not None and lon is not None:
        display = ", ".join(p for p in (city_label or str(location.get("locality") or "").strip(), str(location.get("state") or "").strip()) if p)
        return get_weather_by_coords(
            float(lat),
            float(lon),
            display or "Current Location",
            source_note=format_location_source_note(location),
        )

    ip_loc = get_ip_fallback_location(client_info.get("client_ip"))
    if ip_loc and _is_valid_coords(ip_loc.get("latitude"), ip_loc.get("longitude")):
        display = ", ".join(
            p for p in (str(ip_loc.get("city") or "").strip(), str(ip_loc.get("country") or "").strip()) if p
        )
        return get_weather_by_coords(
            float(ip_loc["latitude"]),
            float(ip_loc["longitude"]),
            display or "Local Area",
            source_note=format_location_source_note(ip_loc),
        )

    return None


__all__ = [
    "WEATHER_KEYWORDS",
    "WMO_WEATHER_CODES",
    "detect_and_get_weather_context",
    "extract_city_candidate",
    "format_location_source_note",
    "get_ip_fallback_location",
    "get_weather_by_city",
    "get_weather_by_coords",
    "resolve_location_from_providers",
    "reverse_geocode_coords",
    "search_city_locations",
]
