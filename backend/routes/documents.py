from flask import Blueprint, current_app, g, jsonify, request

from core.errors import AskioError, NotFoundError, ValidationError
from db.repositories import (
    create_document_with_chunks,
    delete_document_for_user,
    get_user_document_by_hash,
    list_documents_for_user,
    serialize_document,
)
from db.session import session_scope
from routes.chat import enforce_rate_limit, get_client_ip
from security.auth import login_required, require_csrf_if_authenticated
from services.document_service import extract_document_text
from services.rag_service import chunk_pages

documents_bp = Blueprint("documents", __name__)


@documents_bp.route("/api/upload", methods=["POST"])
def upload_document():
    """
    Document upload endpoint: validates signature/size/pages, extracts text, chunks for RAG,
    and persists deduplicated documents when authenticated.
    """
    request_id = getattr(g, "request_id", None)
    current_user = getattr(g, "current_user", None)

    try:
        enforce_rate_limit(get_client_ip())
        require_csrf_if_authenticated()

        if "file" not in request.files:
            raise ValidationError("No file part in the request.")

        file = request.files["file"]
        if not file or not file.filename:
            raise ValidationError("No file selected.")

        file_bytes = file.read()
        result = extract_document_text(file.filename, file_bytes)
        if result.get("error"):
            raise ValidationError(result["error"])

        chunks = chunk_pages(result.get("pages", []), filename=result["filename"])
        result["chunk_count"] = len(chunks)

        session_factory = current_app.extensions.get("db_session_factory")
        if current_user and session_factory:
            with session_scope(session_factory) as db:
                existing = get_user_document_by_hash(db, current_user.id, result["sha256_hash"])
                if existing:
                    result["document_id"] = existing.id
                    result["deduplicated"] = True
                else:
                    doc = create_document_with_chunks(
                        db,
                        user_id=current_user.id,
                        filename=result["filename"],
                        sha256_hash=result["sha256_hash"],
                        char_count=result["char_count"],
                        page_count=result["page_count"],
                        chunks=chunks,
                    )
                    result["document_id"] = doc.id
                    result["deduplicated"] = False
        else:
            # Guest mode: omit raw page array from payload, keep preview + chunks for stateless RAG
            result["deduplicated"] = False

        result.pop("pages", None)
        result.pop("full_text", None)
        return jsonify(result), 200
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code


@documents_bp.route("/api/documents", methods=["GET"])
@login_required
def list_user_documents():
    request_id = getattr(g, "request_id", None)
    try:
        session_factory = current_app.extensions["db_session_factory"]
        with session_scope(session_factory) as db:
            docs = list_documents_for_user(db, g.current_user.id)
            return jsonify({"documents": [serialize_document(d) for d in docs]}), 200
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code


@documents_bp.route("/api/documents/<doc_id>", methods=["DELETE"])
@login_required
def delete_user_document(doc_id: str):
    request_id = getattr(g, "request_id", None)
    try:
        session_factory = current_app.extensions["db_session_factory"]
        with session_scope(session_factory) as db:
            if not delete_document_for_user(db, g.current_user.id, doc_id):
                raise NotFoundError("Document not found.")
            return jsonify({"deleted": True, "id": doc_id}), 200
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code
