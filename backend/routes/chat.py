import logging

from flask import Blueprint, current_app, g, jsonify, request

from ai.groq.errors import MissingApiKeyError, normalize_groq_exception
from core.errors import AskioError, RateLimitExceededError, ValidationError
from services.groq_service import generate_chat_response

logger = logging.getLogger("Askio.chat")
chat_bp = Blueprint("chat", __name__)


def get_client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def enforce_rate_limit(client_ip: str) -> None:
    if current_app.testing and not current_app.config.get("ENFORCE_RATE_LIMIT_IN_TESTS", False):
        return
    limiter = current_app.extensions.get("rate_limiter")
    if limiter and limiter.is_limited(client_ip):
        raise RateLimitExceededError()


@chat_bp.route("/api/chat", methods=["POST"])
def chat():
    """Synchronous chat completion endpoint using Groq tool orchestration."""
    client_ip = get_client_ip()
    request_id = getattr(g, "request_id", None)

    try:
        enforce_rate_limit(client_ip)

        if not request.is_json:
            raise ValidationError("Request body must be valid JSON.")

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValidationError("Malformed request payload.")

        messages = data.get("messages")
        if not isinstance(messages, list) or len(messages) == 0:
            raise ValidationError("The 'messages' field is required and must be a non-empty array.")

        latest_msg = messages[-1]
        if not isinstance(latest_msg, dict) or not str(latest_msg.get("content", "")).strip():
            raise ValidationError("User message content cannot be empty.")

        client_info = data.get("client_info", {})
        if not isinstance(client_info, dict):
            client_info = {}
        client_info["client_ip"] = client_ip

        document_context = data.get("document_context")
        if document_context is not None and not isinstance(document_context, dict):
            document_context = None

        response_payload, status_code = generate_chat_response(messages, client_info, document_context)
        return jsonify(response_payload), status_code

    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code

    except ValueError as e:
        logger.warning("Validation error: %s", str(e))
        return jsonify(ValidationError(str(e)).to_dict(request_id=request_id)), 400

    except MissingApiKeyError as e:
        logger.error("Missing API Key: %s", str(e))
        err = normalize_groq_exception(e)
        return jsonify(err.to_dict(request_id=request_id)), err.status_code

    except Exception as e:
        err = normalize_groq_exception(e)
        if err.status_code >= 500:
            logger.exception("Chat route failure: %s", str(e))
        else:
            logger.warning("Provider/request error (%s): %s", err.code, str(e))
        return jsonify(err.to_dict(request_id=request_id)), err.status_code
