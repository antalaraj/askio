from flask import Blueprint, current_app, g, jsonify, request

from core.errors import AskioError, NotFoundError, ValidationError
from db.repositories import (
    create_conversation,
    delete_conversation_for_user,
    import_conversations_idempotent,
    list_conversations_for_user,
    rename_conversation_for_user,
    serialize_conversation,
)
from db.session import session_scope
from security.auth import login_required

conversations_bp = Blueprint("conversations", __name__)


@conversations_bp.route("/api/conversations", methods=["GET"])
@login_required
def list_conversations():
    request_id = getattr(g, "request_id", None)
    try:
        session_factory = current_app.extensions["db_session_factory"]
        with session_scope(session_factory) as db:
            convs = list_conversations_for_user(db, g.current_user.id)
            return jsonify({"conversations": [serialize_conversation(c) for c in convs]}), 200
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code


@conversations_bp.route("/api/conversations", methods=["POST"])
@login_required
def create_conv():
    request_id = getattr(g, "request_id", None)
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            raise ValidationError("Request body must be valid JSON.")
        title = str(data.get("title") or "New Conversation").strip()[:200]
        session_factory = current_app.extensions["db_session_factory"]
        with session_scope(session_factory) as db:
            conv = create_conversation(db, g.current_user.id, title=title)
            return jsonify({"conversation": serialize_conversation(conv)}), 201
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code


@conversations_bp.route("/api/conversations/<conv_id>", methods=["PATCH"])
@login_required
def rename_conv(conv_id: str):
    request_id = getattr(g, "request_id", None)
    try:
        data = request.get_json(silent=True) or {}
        title = str(data.get("title") or "").strip()
        if not title:
            raise ValidationError("Title cannot be empty.")

        session_factory = current_app.extensions["db_session_factory"]
        with session_scope(session_factory) as db:
            conv = rename_conversation_for_user(db, g.current_user.id, conv_id, title)
            if not conv:
                raise NotFoundError("Conversation not found.")
            return jsonify({"conversation": serialize_conversation(conv)}), 200
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code


@conversations_bp.route("/api/conversations/<conv_id>", methods=["DELETE"])
@login_required
def delete_conv(conv_id: str):
    request_id = getattr(g, "request_id", None)
    try:
        session_factory = current_app.extensions["db_session_factory"]
        with session_scope(session_factory) as db:
            deleted = delete_conversation_for_user(db, g.current_user.id, conv_id)
            if not deleted:
                raise NotFoundError("Conversation not found.")
            return jsonify({"deleted": True, "id": conv_id}), 200
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code


@conversations_bp.route("/api/conversations/import", methods=["POST"])
@login_required
def import_local_conversations():
    """
    Atomically migrate validated client LocalStorage conversations to PostgreSQL/SQLite.
    Deduplicates via client_migration_id so retries never duplicate history.
    """
    request_id = getattr(g, "request_id", None)
    try:
        if not request.is_json:
            raise ValidationError("Request body must be valid JSON.")
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("conversations"), list):
            raise ValidationError("'conversations' must be an array.")

        if len(data["conversations"]) > 200:
            raise ValidationError("Import batch exceeds the maximum of 200 conversations per request.")

        session_factory = current_app.extensions["db_session_factory"]
        with session_scope(session_factory) as db:
            result = import_conversations_idempotent(db, g.current_user.id, data["conversations"])
            return jsonify(result), 200
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code
