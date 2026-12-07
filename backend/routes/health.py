from flask import Blueprint, current_app, g, jsonify, request

from ai.groq.model_registry import list_public_model_catalog
from ai.groq.usage_tracker import GLOBAL_USAGE_TRACKER
from core.config import load_settings
from core.errors import RateLimitExceededError
from services.code_executor_service import is_python_execution_enabled
from services.location_service import (
    extract_rate_limit_key,
    get_geoip_manager,
    resolve_request_location_with_diagnostics,
)

health_bp = Blueprint("health", __name__)


def _client_ip() -> str:
    return extract_rate_limit_key(request)


def _current_location_and_diag() -> tuple[dict, dict]:
    ctx = getattr(g, "location_context", None)
    diag = getattr(g, "location_diagnostics", None)
    if isinstance(ctx, dict) and isinstance(diag, dict):
        return ctx, diag
    return resolve_request_location_with_diagnostics(
        request,
        manager=current_app.extensions.get("geoip_manager"),
        trust_cf_connecting_ip=bool(current_app.config.get("TRUST_CF_CONNECTING_IP", False)),
        trusted_proxy_hops=int(current_app.config.get("EFFECTIVE_TRUSTED_PROXY_COUNT", 0)),
    )


def _current_location() -> dict:
    ctx, _ = _current_location_and_diag()
    return ctx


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

    location_ctx, location_diag = _current_location_and_diag()
    manager = current_app.extensions.get("geoip_manager") or get_geoip_manager()
    mgr_status = manager.status(initialize=False)
    trusted_proxy_hops = int(
        current_app.config.get("EFFECTIVE_TRUSTED_PROXY_COUNT", settings.trusted_proxy_count)
    )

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
            "location": location_ctx,
            "geoip": {
                "db_present": bool(mgr_status["db_present"]),
                "db_loaded": bool(mgr_status["db_loaded"]),
                "reader_initialized": bool(mgr_status["reader_initialized"]),
                "database_expired": bool(mgr_status["database_expired"]),
                "database_available": bool(mgr_status["database_available"]),
                "trusted_proxy_hops": trusted_proxy_hops,
                "trust_cf_connecting_ip": bool(current_app.config.get("TRUST_CF_CONNECTING_IP", False)),
                "ip_extraction_source": location_diag.get("ip_extraction_source", "proxy_fix"),
                "client_ip_class": location_diag["client_ip_class"],
                "lookup_outcome": location_diag["lookup_outcome"],
                "fallback_enabled": bool(settings.geolite2_fallback_enabled),
                "fallback_provider": location_diag.get("fallback_provider", "none"),
                "fallback_status": location_diag.get("fallback_status", "disabled"),
            },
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


@health_bp.route("/api/location/current", methods=["GET"])
@health_bp.route("/api/location/resolve", methods=["GET"])
def resolve_location():
    """
    Resolve automatic approximate location strictly from the trusted incoming request IP.
    Never honors user-supplied IP or arbitrary coordinate override parameters.
    """
    _apply_rate_limit()
    return jsonify(_current_location()), 200
