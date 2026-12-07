import json
import logging
from datetime import UTC, datetime

from flask import g, has_request_context

from core.config import redact_secrets


class RedactingStructuredFormatter(logging.Formatter):
    """Formats logs cleanly with request_id and secret redaction."""

    def format(self, record: logging.LogRecord) -> str:
        req_id = getattr(g, "request_id", None) if has_request_context() else None
        payload = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_secrets(record.getMessage()),
        }
        if req_id:
            payload["request_id"] = req_id
        if record.exc_info:
            payload["exception"] = redact_secrets(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: int = logging.INFO) -> None:
    """Configure root logger once with secret-redacting formatter."""
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        stream_handler: logging.Handler = logging.StreamHandler()
        stream_handler.setFormatter(RedactingStructuredFormatter())
        root.addHandler(stream_handler)
    else:
        for existing_handler in root.handlers:
            existing_handler.setFormatter(RedactingStructuredFormatter())
    # Prevent httpx/httpcore from logging full fallback URLs containing visitor IPs
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
