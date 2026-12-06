from flask import Blueprint, current_app, jsonify, request

from ai.groq.model_registry import list_public_model_catalog
from ai.groq.usage_tracker import GLOBAL_USAGE_TRACKER
from core.config import load_settings
from core.errors import RateLimitExceededError, ValidationError
from services.code_executor_service import is_python_execution_enabled
from services.location_service import (
    build_location_record,
    get_ip_fallback_location,
    reverse_geocode_coords,
    search_city_locations,
)

health_bp = Blueprint("health", __name__)


def _client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def _apply_rate_limit() -> None:
    if current_app.testing and not current_app.config.get("ENFORCE_RATE_LIMIT_IN_TESTS", False):
        return
    limiter = current_app.extensions.get("rate_limiter")
    if limiter and limiter.is_limited(_client_ip()):
        raise RateLimitExceededError()


@health_bp.route("/api/health", methods=["GET"])
def health_check():
    """Return application liveness, Groq configuration flag (no secrets), and active tools."""
    settings = load_settings()
    python_enabled = is_python_execution_enabled()
    tools_enabled = [
        "web_search",
        "calculate",
        "fetch_webpage",
        "get_weather",
        "get_current_datetime",
        "document_upload",
    ]
    if python_enabled:
        tools_enabled.insert(2, "execute_python")

    return jsonify(
        {
            "status": "healthy",
            "service": "Askio – AI Chat Assistant API",
            "provider": "groq",
            "groq_configured": bool(settings.groq_api_key or settings.groq_api_keys),
            "model": settings.groq_model,
            "python_execution_enabled": python_enabled,
            "tools_enabled": tools_enabled,
            "env": current_app.config.get("ASKIO_ENV", settings.flask_env),
            "metrics": GLOBAL_USAGE_TRACKER.snapshot(),
        }
    ), 200


@health_bp.route("/api/models", methods=["GET"])
def list_models():
    """Return verified free-tier Groq chat models supported by Askio."""
    settings = load_settings()
    return jsonify(
        {
            "provider": "groq",
            "default_model": settings.groq_model,
            "models": list_public_model_catalog(),
        }
    ), 200


@health_bp.route("/api/location/search", methods=["GET"])
def search_locations():
    """Search matching cities for accurate manual location selection."""
    _apply_rate_limit()
    query = (request.args.get("q") or "").strip()[:100]
    if len(query) < 2:
        raise ValidationError("Query parameter 'q' must be at least 2 characters.")
    results = search_city_locations(query, count=5)
    return jsonify({"results": results}), 200


@health_bp.route("/api/location/resolve", methods=["GET"])
def resolve_location():
    """Resolve coordinates (if provided) or HTTPS client IP to structured location metadata."""
    _apply_rate_limit()
    raw_lat = request.args.get("lat")
    raw_lon = request.args.get("lon")
    raw_acc = request.args.get("accuracy_m", request.args.get("accuracy"))
    if raw_lat is not None and raw_lon is not None:
        try:
            lat = float(raw_lat)
            lon = float(raw_lon)
            acc = float(raw_acc) if raw_acc is not None else None
        except ValueError as exc:
            raise ValidationError("Invalid 'lat', 'lon', or 'accuracy' query parameters.") from exc
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValidationError("Latitude/longitude values are out of range.")
        resolved = reverse_geocode_coords(lat, lon, accuracy_m=acc)
        if resolved and resolved.get("city"):
            return jsonify(resolved), 200
        if resolved is None:
            # Coordinates failed reverse geocoding; fall back only if not valid coords
            pass

    ip_loc = get_ip_fallback_location(_client_ip())
    if ip_loc:
        return jsonify(ip_loc), 200
    return jsonify(build_location_record(source="unavailable")), 200
