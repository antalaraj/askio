import hashlib
import io
import json
import logging
import re
import time
from typing import Any

from pypdf import PdfReader

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 5 * 1024 * 1024  # 5MB
MAX_EXTRACTED_CHARS = 60000
MAX_PREVIEW_CHARS = 15000
MAX_PDF_PAGES = 50
MAX_PARSE_SECONDS = 8.0
ALLOWED_EXTENSIONS = {".pdf", ".txt", ".md", ".csv", ".json"}
_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._ -]+")


def sanitize_filename(raw_name: str) -> str:
    """Strip path traversal components and unsafe characters from uploaded filenames."""
    cleaned = (raw_name or "").replace("\\", "/").split("/")[-1].replace("\x00", "").strip()
    cleaned = _FILENAME_SAFE_RE.sub("_", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return "uploaded_document"
    return cleaned[:180]


def _validate_file_signature(ext: str, file_bytes: bytes) -> str | None:
    """Validate magic bytes / text signature independent of filename extension."""
    if not file_bytes:
        return "Uploaded file is empty."

    if ext == ".pdf":
        header = file_bytes[:1024].lstrip()
        if not header.startswith(b"%PDF-"):
            return "Invalid PDF file signature: file content does not match PDF format."
        return None

    if b"\x00" in file_bytes[:8192]:
        return f"Invalid {ext} file: binary content detected."

    try:
        decoded = file_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return f"Invalid {ext} file: must be valid UTF-8 text."

    if ext == ".json":
        try:
            json.loads(decoded)
        except json.JSONDecodeError as e:
            return f"Invalid JSON file: {e.msg}"

    return None


def _clean_text(text: str) -> str:
    """Normalize excessive blank lines/whitespace while keeping paragraph breaks."""
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    normalized = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", normalized).strip()


def extract_document_text(filename: str, file_bytes: bytes) -> dict[str, Any]:
    """
    Extract readable, page-attributed text from uploaded PDF or plain-text documents
    after filename sanitization, magic-byte validation, SHA-256 hashing, and resource bounds.
    """
    if not filename or not isinstance(filename, str):
        return {"error": "Filename is missing."}

    safe_name = sanitize_filename(filename)

    if len(file_bytes) > MAX_FILE_BYTES:
        return {"error": "File exceeds the maximum allowed size of 5 MB."}

    lower_name = safe_name.lower()
    ext = "." + lower_name.rsplit(".", 1)[-1] if "." in lower_name else ""
    if ext not in ALLOWED_EXTENSIONS:
        return {
            "error": f"Unsupported file type '{ext}'. Allowed formats: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        }

    sig_error = _validate_file_signature(ext, file_bytes)
    if sig_error:
        return {"error": sig_error}

    sha256_hash = hashlib.sha256(file_bytes).hexdigest()
    started = time.monotonic()

    try:
        pages: list[dict[str, Any]] = []
        if ext == ".pdf":
            reader = PdfReader(io.BytesIO(file_bytes))
            if getattr(reader, "is_encrypted", False):
                return {"error": "Encrypted/password-protected PDFs are not supported."}

            page_count = len(reader.pages)
            if page_count > MAX_PDF_PAGES:
                return {
                    "error": f"PDF has {page_count} pages, exceeding the maximum allowed limit of {MAX_PDF_PAGES} pages."
                }

            for idx, page in enumerate(reader.pages):
                if time.monotonic() - started > MAX_PARSE_SECONDS:
                    return {"error": "PDF parsing exceeded the processing time limit."}
                txt = _clean_text(page.extract_text() or "")
                if txt:
                    pages.append({"page_number": idx + 1, "text": txt})

            full_text = "\n\n".join(f"[Page {p['page_number']}]\n{p['text']}" for p in pages)
        else:
            page_count = 1
            cleaned = _clean_text(file_bytes.decode("utf-8-sig"))
            if cleaned:
                pages.append({"page_number": 1, "text": cleaned})
            full_text = cleaned

        if not full_text:
            return {"error": "No readable text could be extracted from this document."}

        truncated = len(full_text) > MAX_EXTRACTED_CHARS
        bounded_full = full_text[:MAX_EXTRACTED_CHARS]

        return {
            "filename": safe_name,
            "sha256_hash": sha256_hash,
            "text": bounded_full[:MAX_PREVIEW_CHARS],
            "full_text": bounded_full,
            "pages": pages,
            "char_count": len(bounded_full),
            "page_count": page_count,
            "truncated": truncated,
        }
    except Exception as e:
        logger.error("Document extraction error for '%s': %s", safe_name, str(e))
        return {"error": f"Failed to parse document: {e!s}"}
