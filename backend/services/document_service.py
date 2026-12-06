import io
import json
import logging
import re
import time
from typing import Any

from pypdf import PdfReader

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 5 * 1024 * 1024  # 5MB
MAX_EXTRACTED_CHARS = 15000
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

    # Plain-text formats (.txt, .md, .csv, .json): forbid null bytes and invalid UTF-8 binary blobs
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

def extract_document_text(filename: str, file_bytes: bytes) -> dict[str, Any]:
    """
    Extract readable text from uploaded PDF or plain-text documents after
    filename sanitization, magic-byte validation, and resource bounds.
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

    started = time.monotonic()
    try:
        if ext == ".pdf":
            reader = PdfReader(io.BytesIO(file_bytes))
            if getattr(reader, "is_encrypted", False):
                return {"error": "Encrypted/password-protected PDFs are not supported."}

            page_count = len(reader.pages)
            if page_count > MAX_PDF_PAGES:
                return {
                    "error": f"PDF has {page_count} pages, exceeding the maximum allowed limit of {MAX_PDF_PAGES} pages."
                }

            pages_text = []
            for idx, page in enumerate(reader.pages):
                if time.monotonic() - started > MAX_PARSE_SECONDS:
                    return {"error": "PDF parsing exceeded the processing time limit."}
                txt = page.extract_text() or ""
                if txt.strip():
                    pages_text.append(f"[Page {idx + 1}]\n{txt.strip()}")
            full_text = "\n\n".join(pages_text)
        else:
            page_count = 1
            full_text = file_bytes.decode("utf-8-sig").strip()

        if not full_text:
            return {"error": "No readable text could be extracted from this document."}

        truncated = len(full_text) > MAX_EXTRACTED_CHARS
        extracted = full_text[:MAX_EXTRACTED_CHARS]

        return {
            "filename": safe_name,
            "text": extracted,
            "char_count": len(extracted),
            "page_count": page_count,
            "truncated": truncated,
        }
    except Exception as e:
        logger.error("Document extraction error for '%s': %s", safe_name, str(e))
        return {"error": f"Failed to parse document: {str(e)}"}
