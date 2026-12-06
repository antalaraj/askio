from flask import Blueprint, g, jsonify, request

from core.errors import AskioError, ValidationError
from routes.chat import enforce_rate_limit, get_client_ip
from services.document_service import extract_document_text

documents_bp = Blueprint("documents", __name__)


@documents_bp.route("/api/upload", methods=["POST"])
def upload_document():
    """Document upload endpoint for extracting text from PDF, TXT, MD, CSV, and JSON files."""
    request_id = getattr(g, "request_id", None)
    try:
        enforce_rate_limit(get_client_ip())

        if "file" not in request.files:
            raise ValidationError("No file part in the request.")

        file = request.files["file"]
        if not file or not file.filename:
            raise ValidationError("No file selected.")

        file_bytes = file.read()
        result = extract_document_text(file.filename, file_bytes)
        if result.get("error"):
            raise ValidationError(result["error"])

        return jsonify(result), 200
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code
