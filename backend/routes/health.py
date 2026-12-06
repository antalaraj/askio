from flask import Blueprint, current_app, jsonify

from ai.groq.model_registry import list_public_model_catalog
from ai.groq.usage_tracker import GLOBAL_USAGE_TRACKER
from core.config import load_settings
from services.code_executor_service import is_python_execution_enabled

health_bp = Blueprint("health", __name__)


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
            "groq_configured": bool(settings.groq_api_key),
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
