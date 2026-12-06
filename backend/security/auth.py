import hashlib
import hmac
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import Any

from flask import Response, current_app, g, request
from werkzeug.security import check_password_hash, generate_password_hash

from core.errors import AuthenticationRequiredError, ForbiddenError
from db.repositories import get_active_session
from db.session import session_scope

SESSION_COOKIE_NAME = "askio_session"
SESSION_TTL_DAYS = 14
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_email(email: str) -> str:
    cleaned = (email or "").strip().lower()
    if not cleaned or len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        raise ValueError("Please enter a valid email address.")
    return cleaned


def validate_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < 8 or len(password) > 128:
        raise ValueError("Password must be between 8 and 128 characters.")
    return password


def hash_password(password: str) -> str:
    return generate_password_hash(password, method="scrypt")


def verify_password(password: str, password_hash: str) -> bool:
    return check_password_hash(password_hash, password)


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_session_secrets() -> tuple[str, str, str, datetime]:
    """Return (raw_session_token, token_hash, csrf_token, expires_at)."""
    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_session_token(raw_token)
    csrf_token = secrets.token_urlsafe(24)
    expires_at = datetime.now(UTC) + timedelta(days=SESSION_TTL_DAYS)
    return raw_token, token_hash, csrf_token, expires_at


def _is_https_request() -> bool:
    proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
    return request.is_secure or proto == "https"


def attach_session_cookie(response: Response, raw_token: str) -> None:
    is_https = _is_https_request()
    samesite = "None" if is_https else "Lax"
    response.set_cookie(
        SESSION_COOKIE_NAME,
        raw_token,
        max_age=SESSION_TTL_DAYS * 86400,
        httponly=True,
        secure=is_https,
        samesite=samesite,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    is_https = _is_https_request()
    samesite = "None" if is_https else "Lax"
    response.delete_cookie(
        SESSION_COOKIE_NAME,
        path="/",
        secure=is_https,
        samesite=samesite,
    )


def load_current_auth_context() -> None:
    """Populate g.current_user and g.current_session if valid HttpOnly session cookie is present."""
    g.current_user = None
    g.current_session = None

    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token:
        return

    session_factory = current_app.extensions.get("db_session_factory")
    if not session_factory:
        return

    token_hash = hash_session_token(raw_token)
    with session_scope(session_factory) as db:
        sess = get_active_session(db, token_hash)
        if sess and sess.user and sess.user.is_active:
            g.current_user = sess.user
            g.current_session = sess


def require_csrf_if_authenticated() -> None:
    """Enforce CSRF token verification on state-changing requests authenticated via cookies."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if not getattr(g, "current_session", None):
        return

    header_token = request.headers.get("X-CSRF-Token", "").strip()
    expected = g.current_session.csrf_token
    if not header_token or not hmac.compare_digest(header_token, expected):
        raise ForbiddenError("Missing or invalid CSRF token.")


def login_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Decorator enforcing authenticated user + CSRF validation on protected routes."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        if not getattr(g, "current_user", None):
            raise AuthenticationRequiredError("Please sign in to access your saved workspace.")
        require_csrf_if_authenticated()
        return fn(*args, **kwargs)

    return wrapper
