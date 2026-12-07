import json
import logging
from typing import Any

from flask import Blueprint, Response, current_app, g, jsonify, request, stream_with_context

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
from services.groq_service import generate_chat_response, stream_chat_events
from services.location_service import extract_rate_limit_key, resolve_request_location

logger = logging.getLogger("Askio.chat")
chat_bp = Blueprint("chat", __name__)


def get_client_ip() -> str:
    """Return normalized peer IP for rate-limiting cleanly via ProxyFix/remote_addr."""
    return extract_rate_limit_key(request)


def _build_trusted_client_info(raw_client_info: Any) -> dict[str, Any]:
    """Build sanitized client context using strictly server-derived IP location."""
    info = dict(raw_client_info) if isinstance(raw_client_info, dict) else {}
    info.pop("ip", None)
    info.pop("client_ip", None)
    info.pop("location", None)

    location = getattr(g, "location_context", None)
    if not isinstance(location, dict):
        location = resolve_request_location(request, manager=current_app.extensions.get("geoip_manager"))

    tz = location.get("timezone") or (str(info.get("timezone") or "").strip()[:80] or None)
    result: dict[str, Any] = {
        "location": location,
    }
    if info.get("local_time"):
        result["local_time"] = str(info["local_time"])[:100]
    if tz:
        result["timezone"] = tz
    if info.get("language"):
        result["language"] = str(info["language"])[:32]
    return result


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

        client_info = _build_trusted_client_info(data.get("client_info"))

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
        logger.exception("Unexpected server error: %s", str(e))
        err = normalize_groq_exception(e)
        return jsonify(err.to_dict(request_id=request_id)), err.status_code


@chat_bp.route("/api/chat/stream", methods=["POST"])
def chat_stream():
    """
    Server-Sent Events (SSE) chat endpoint.
    Enforces rate limit, CSRF, input validation, and ownership BEFORE streaming,
    and commits user+assistant turns ONLY on clean 'message_complete'.
    """
    client_ip = get_client_ip()
    request_id = getattr(g, "request_id", None)
    current_user = getattr(g, "current_user", None)
    current_user_id = current_user.id if current_user else None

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
    if current_user_id and conv_id and session_factory:
        with session_scope(session_factory) as db:
            if not get_conversation_for_user(db, current_user_id, str(conv_id)):
                raise NotFoundError("Conversation not found.")

    client_info = _build_trusted_client_info(data.get("client_info"))

    document_context = data.get("document_context")
    if document_context is not None and not isinstance(document_context, dict):
        document_context = None

    rag_chunks = None
    document_id = data.get("document_id") or (
        document_context.get("document_id") if isinstance(document_context, dict) else None
    )
    if document_id and session_factory:
        if not current_user_id:
            raise NotFoundError("Document not found.")
        with session_scope(session_factory) as db:
            doc_obj, rag_chunks = get_document_chunks_for_user(db, current_user_id, str(document_id))
            if not doc_obj:
                raise NotFoundError("Document not found.")
            if not document_context:
                document_context = {"filename": doc_obj.filename, "document_id": doc_obj.id}

    def _format_sse(event_name: str, payload: dict) -> str:
        return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    def generate_sse():
        for event_name, payload in stream_chat_events(
            messages=messages,
            client_info=client_info,
            document_context=document_context,
            rag_chunks=rag_chunks,
        ):
            if event_name == "message_start":
                payload = {**payload, "request_id": request_id, "conversation_id": conv_id}
                yield _format_sse(event_name, payload)
                continue

            if event_name == "message_complete":
                # Persist DB turn ONLY when stream completed cleanly (never persist incomplete answers)
                persisted_conv_id = conv_id
                if session_factory:
                    usage = payload.get("usage") or {}
                    with session_scope(session_factory) as db:
                        if current_user_id:
                            conv = (
                                get_conversation_for_user(db, current_user_id, str(conv_id))
                                if conv_id
                                else create_conversation(
                                    db,
                                    current_user_id,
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
                                    payload.get("content", ""),
                                    tools_used=payload.get("tools_used"),
                                    sources=payload.get("sources"),
                                    document_citations=payload.get("document_citations"),
                                    model_used=payload.get("model"),
                                    status="complete",
                                )
                                persisted_conv_id = conv.id

                        record_provider_usage(
                            db,
                            user_id=current_user_id,
                            model=str(payload.get("model", "unknown")),
                            prompt_tokens=int(usage.get("prompt_tokens", 0)),
                            completion_tokens=int(usage.get("completion_tokens", 0)),
                            total_tokens=int(usage.get("total_tokens", 0)),
                            status="success",
                        )

                payload = {**payload, "conversation_id": persisted_conv_id}
                yield _format_sse(event_name, payload)
                continue

            if event_name == "error":
                if session_factory:
                    with session_scope(session_factory) as db:
                        record_provider_usage(
                            db,
                            user_id=current_user_id,
                            model="unknown",
                            prompt_tokens=0,
                            completion_tokens=0,
                            total_tokens=0,
                            status="error",
                            error_code=str(payload.get("code", "stream_error")),
                        )
                yield _format_sse(event_name, payload)
                continue

            yield _format_sse(event_name, payload)

    resp = Response(stream_with_context(generate_sse()), mimetype="text/event-stream")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp
