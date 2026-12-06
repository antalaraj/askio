import logging

from flask import Blueprint, current_app, g, jsonify, request

from ai.groq.errors import MissingApiKeyError, normalize_groq_exception
from core.errors import AskioError, NotFoundError, RateLimitExceededError, ValidationError
from db.repositories import (
    add_message_to_conversation,
    create_conversation,
    get_conversation_for_user,
    get_document_chunks_for_user,
    record_provider_usage,
)
from db.session import session_scope
from security.auth import require_csrf_if_authenticated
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
    current_user = getattr(g, "current_user", None)

    try:
        enforce_rate_limit(client_ip)
        require_csrf_if_authenticated()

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

        conv_id = data.get("conversation_id")
        session_factory = current_app.extensions.get("db_session_factory")
        if current_user and conv_id and session_factory:
            with session_scope(session_factory) as db:
                if not get_conversation_for_user(db, current_user.id, str(conv_id)):
                    raise NotFoundError("Conversation not found.")

        client_info = data.get("client_info", {})
        if not isinstance(client_info, dict):
            client_info = {}
        client_info["client_ip"] = client_ip

        document_context = data.get("document_context")
        if document_context is not None and not isinstance(document_context, dict):
            document_context = None

        rag_chunks = None
        document_id = data.get("document_id") or (
            document_context.get("document_id") if isinstance(document_context, dict) else None
        )
        if document_id and session_factory:
            if not current_user:
                raise NotFoundError("Document not found.")
            with session_scope(session_factory) as db:
                doc_obj, rag_chunks = get_document_chunks_for_user(db, current_user.id, str(document_id))
                if not doc_obj:
                    raise NotFoundError("Document not found.")
                if not document_context:
                    document_context = {"filename": doc_obj.filename, "document_id": doc_obj.id}

        response_payload, status_code = generate_chat_response(
            messages, client_info, document_context, rag_chunks=rag_chunks
        )

        if session_factory:
            usage = response_payload.get("usage") or {}
            with session_scope(session_factory) as db:
                if current_user:
                    conv = (
                        get_conversation_for_user(db, current_user.id, str(conv_id))
                        if conv_id
                        else create_conversation(
                            db,
                            current_user.id,
                            title=str(latest_msg.get("content", ""))[:60],
                        )
                    )
                    if conv:
                        add_message_to_conversation(
                            db, conv, "user", str(latest_msg.get("content", "")).strip()
                        )
                        add_message_to_conversation(
                            db,
                            conv,
                            "assistant",
                            response_payload.get("content", ""),
                            tools_used=response_payload.get("tools_used"),
                            sources=response_payload.get("sources"),
                            document_citations=response_payload.get("document_citations"),
                            model_used=response_payload.get("model"),
                            status="complete",
                        )
                        response_payload["conversation_id"] = conv.id

                record_provider_usage(
                    db,
                    user_id=current_user.id if current_user else None,
                    model=str(response_payload.get("model", "unknown")),
                    prompt_tokens=int(usage.get("prompt_tokens", 0)),
                    completion_tokens=int(usage.get("completion_tokens", 0)),
                    total_tokens=int(usage.get("total_tokens", 0)),
                    status="success",
                )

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
