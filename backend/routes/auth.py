from flask import Blueprint, current_app, g, jsonify, request

from core.errors import AskioError, AuthenticationRequiredError, RateLimitExceededError, ValidationError
from db.repositories import (
    create_user,
    create_user_session,
    get_user_by_email,
    revoke_session,
)
from db.session import session_scope
from routes.chat import get_client_ip
from security.auth import (
    SESSION_COOKIE_NAME,
    attach_session_cookie,
    clear_session_cookie,
    generate_session_secrets,
    hash_password,
    hash_session_token,
    require_csrf_if_authenticated,
    validate_email,
    validate_password,
    verify_password,
)

auth_bp = Blueprint("auth", __name__)


def _enforce_auth_rate_limit(client_ip: str) -> None:
    if current_app.testing and not current_app.config.get("ENFORCE_RATE_LIMIT_IN_TESTS", False):
        return
    limiter = current_app.extensions.get("auth_rate_limiter")
    if limiter and limiter.is_limited(client_ip):
        raise RateLimitExceededError("Too many authentication attempts. Please wait a minute and try again.")


def _serialize_user(user) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name or user.email.split("@")[0],
        "createdAt": user.created_at.isoformat(),
    }


@auth_bp.route("/api/auth/register", methods=["POST"])
def register():
    request_id = getattr(g, "request_id", None)
    try:
        _enforce_auth_rate_limit(get_client_ip())
        if not request.is_json:
            raise ValidationError("Request body must be valid JSON.")
        data = request.get_json(silent=True) or {}

        email = validate_email(data.get("email", ""))
        password = validate_password(data.get("password", ""))
        name = str(data.get("name") or "").strip()[:120]

        session_factory = current_app.extensions["db_session_factory"]
        raw_token, token_hash, csrf_token, expires_at = generate_session_secrets()

        with session_scope(session_factory) as db:
            if get_user_by_email(db, email):
                raise ValidationError("An account with this email already exists.")
            user = create_user(db, email=email, name=name, password_hash=hash_password(password))
            create_user_session(db, user.id, token_hash, csrf_token, expires_at)
            user_payload = _serialize_user(user)

        resp = jsonify({"authenticated": True, "user": user_payload, "csrf_token": csrf_token})
        attach_session_cookie(resp, raw_token)
        return resp, 201
    except ValueError as e:
        return jsonify(ValidationError(str(e)).to_dict(request_id=request_id)), 400
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code


@auth_bp.route("/api/auth/login", methods=["POST"])
def login():
    request_id = getattr(g, "request_id", None)
    try:
        _enforce_auth_rate_limit(get_client_ip())
        if not request.is_json:
            raise ValidationError("Request body must be valid JSON.")
        data = request.get_json(silent=True) or {}

        email = validate_email(data.get("email", ""))
        password = str(data.get("password") or "")
        if not password:
            raise ValidationError("Password is required.")

        session_factory = current_app.extensions["db_session_factory"]
        raw_token, token_hash, csrf_token, expires_at = generate_session_secrets()

        with session_scope(session_factory) as db:
            user = get_user_by_email(db, email)
            if not user or not verify_password(password, user.password_hash):
                raise AuthenticationRequiredError("Invalid email or password.")
            if not user.is_active:
                raise AuthenticationRequiredError("Account is inactive.")
            create_user_session(db, user.id, token_hash, csrf_token, expires_at)
            user_payload = _serialize_user(user)

        resp = jsonify({"authenticated": True, "user": user_payload, "csrf_token": csrf_token})
        attach_session_cookie(resp, raw_token)
        return resp, 200
    except ValueError as e:
        return jsonify(ValidationError(str(e)).to_dict(request_id=request_id)), 400
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code


@auth_bp.route("/api/auth/logout", methods=["POST"])
def logout():
    request_id = getattr(g, "request_id", None)
    try:
        require_csrf_if_authenticated()
        raw_token = request.cookies.get(SESSION_COOKIE_NAME)
        if raw_token:
            session_factory = current_app.extensions["db_session_factory"]
            with session_scope(session_factory) as db:
                revoke_session(db, hash_session_token(raw_token))

        resp = jsonify({"authenticated": False, "user": None})
        clear_session_cookie(resp)
        return resp, 200
    except AskioError as e:
        return jsonify(e.to_dict(request_id=request_id)), e.status_code


@auth_bp.route("/api/auth/me", methods=["GET"])
def me():
    user = getattr(g, "current_user", None)
    sess = getattr(g, "current_session", None)
    if not user or not sess:
        return jsonify({"authenticated": False, "user": None}), 200
    return jsonify(
        {
            "authenticated": True,
            "user": _serialize_user(user),
            "csrf_token": sess.csrf_token,
        }
    ), 200
