import logging
import os
import re
import time
import uuid

from dotenv import load_dotenv
from flask import Flask, g, jsonify, request
from flask_cors import CORS
from werkzeug.middleware.proxy_fix import ProxyFix

from core.config import MAX_TRUSTED_PROXIES, load_settings
from core.errors import AskioError
from core.logging_config import configure_logging
from core.rate_limiter import SlidingWindowRateLimiter
from db.session import build_engine, create_session_factory, init_db_schema
from routes.auth import auth_bp
from routes.chat import chat_bp
from routes.conversations import conversations_bp
from routes.documents import documents_bp
from routes.health import health_bp
from security.auth import load_current_auth_context
from services.geoip_updater import trigger_background_geolite2_ensure
from services.location_service import resolve_request_location_with_diagnostics

load_dotenv()
configure_logging()
logger = logging.getLogger("Askio")

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
RATE_LIMIT_MAX_REQUESTS = 35
RATE_LIMIT_WINDOW = 60

settings_snapshot = load_settings()
ALLOWED_ORIGINS = list(settings_snapshot.allowed_origins)


def create_app(test_config: dict | None = None) -> Flask:
    """Application factory creating a configured Askio modular monolith Flask instance."""
    settings = load_settings()
    flask_app = Flask(__name__)
    flask_app.config["MAX_CONTENT_LENGTH"] = settings.max_content_length_bytes
    flask_app.config["ASKIO_ENV"] = settings.flask_env

    if test_config:
        flask_app.config.update(test_config)

    proxy_raw = flask_app.config.get("TRUSTED_PROXY_COUNT", settings.trusted_proxy_count)
    try:
        proxy_hops = int(proxy_raw)
    except (TypeError, ValueError):
        proxy_hops = 0
    trust_cf_ip = bool(
        flask_app.config.get("TRUST_CF_CONNECTING_IP", settings.trust_cf_connecting_ip)
    )
    flask_app.config["TRUST_CF_CONNECTING_IP"] = trust_cf_ip

    if 0 < proxy_hops <= MAX_TRUSTED_PROXIES:
        flask_app.config["EFFECTIVE_TRUSTED_PROXY_COUNT"] = proxy_hops
        inner_wsgi = ProxyFix(
            flask_app.wsgi_app,
            x_for=proxy_hops,
            x_proto=proxy_hops,
            x_host=proxy_hops,
            x_port=proxy_hops,
            x_prefix=proxy_hops,
        )

        def _capture_peer_wsgi(environ, start_response):
            environ["askio.peer_addr"] = environ.get("REMOTE_ADDR", "")
            return inner_wsgi(environ, start_response)

        flask_app.wsgi_app = _capture_peer_wsgi  # type: ignore[method-assign]
    else:
        flask_app.config["EFFECTIVE_TRUSTED_PROXY_COUNT"] = 0

    if flask_app.config.get("GEOIP_MANAGER") is not None:
        flask_app.extensions["geoip_manager"] = flask_app.config["GEOIP_MANAGER"]

    if not flask_app.config.get("TESTING") and not flask_app.config.get("DISABLE_GEOIP_AUTO_UPDATE"):
        trigger_background_geolite2_ensure(manager=flask_app.extensions.get("geoip_manager"))

    limiter = SlidingWindowRateLimiter(
        window_seconds=settings.rate_limit_window_s,
        max_requests=settings.rate_limit_max_requests,
    )
    auth_limiter = SlidingWindowRateLimiter(
        window_seconds=settings.rate_limit_window_s,
        max_requests=10,
    )
    flask_app.extensions["rate_limiter"] = limiter
    flask_app.extensions["auth_rate_limiter"] = auth_limiter

    db_url = flask_app.config.get("DATABASE_URL") or settings.database_url
    engine = build_engine(db_url)
    session_factory = create_session_factory(engine)
    if db_url.startswith("sqlite") or flask_app.config.get("TESTING"):
        init_db_schema(engine)
    flask_app.extensions["db_engine"] = engine
    flask_app.extensions["db_session_factory"] = session_factory

    CORS(
        flask_app,
        resources={
            r"/api/*": {
                "origins": list(settings.allowed_origins),
                "methods": ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                "allow_headers": ["Content-Type", "Accept", "X-CSRF-Token", "X-Request-ID"],
                "expose_headers": ["X-Request-ID"],
                "supports_credentials": True,
            }
        },
    )

    @flask_app.before_request
    def attach_request_id():
        incoming_id = request.headers.get("X-Request-ID", "").strip()
        if incoming_id and _REQUEST_ID_PATTERN.match(incoming_id):
            g.request_id = incoming_id
        else:
            g.request_id = uuid.uuid4().hex[:16]
        g.request_started_at = time.perf_counter()
        load_current_auth_context()
        if request.path.startswith("/api/"):
            fallback_allowed = settings.geolite2_fallback_enabled and (
                not flask_app.config.get("TESTING")
                or bool(flask_app.config.get("ENABLE_IP_FALLBACK_IN_TESTS"))
            )
            loc_record, loc_diag = resolve_request_location_with_diagnostics(
                request,
                manager=flask_app.extensions.get("geoip_manager"),
                trust_cf_connecting_ip=bool(flask_app.config.get("TRUST_CF_CONNECTING_IP", False)),
                trusted_proxy_hops=int(flask_app.config.get("EFFECTIVE_TRUSTED_PROXY_COUNT", 0)),
                allow_external_fallback=fallback_allowed,
            )
            g.location_context = loc_record
            g.location_diagnostics = loc_diag

    @flask_app.after_request
    def add_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["X-Request-ID"] = getattr(g, "request_id", "")
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        started = getattr(g, "request_started_at", None)
        if started is not None and not flask_app.testing:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.info(
                "http_request method=%s path=%s status=%d duration_ms=%.2f",
                request.method,
                request.path,
                response.status_code,
                duration_ms,
            )
        return response

    @flask_app.errorhandler(AskioError)
    def handle_askio_error(err: AskioError):
        return jsonify(err.to_dict(request_id=getattr(g, "request_id", None))), err.status_code

    @flask_app.errorhandler(413)
    def handle_payload_too_large(_err):
        return jsonify(
            {
                "error": "Request payload or uploaded file exceeds the 6 MB limit.",
                "code": "payload_too_large",
                "request_id": getattr(g, "request_id", None),
            }
        ), 413

    @flask_app.errorhandler(404)
    def handle_not_found(_err):
        return jsonify(
            {
                "error": "Requested API endpoint was not found.",
                "code": "not_found",
                "request_id": getattr(g, "request_id", None),
            }
        ), 404

    @flask_app.errorhandler(405)
    def handle_method_not_allowed(_err):
        return jsonify(
            {
                "error": "HTTP method not allowed for this endpoint.",
                "code": "method_not_allowed",
                "request_id": getattr(g, "request_id", None),
            }
        ), 405

    flask_app.register_blueprint(health_bp)
    flask_app.register_blueprint(auth_bp)
    flask_app.register_blueprint(conversations_bp)
    flask_app.register_blueprint(chat_bp)
    flask_app.register_blueprint(documents_bp)

    return flask_app


app = create_app()


if __name__ == "__main__":
    port = int(os.getenv("PORT", 5000))
    debug = os.getenv("FLASK_DEBUG", "False").lower() in ("true", "1")
    logger.info("Starting Askio backend on port %d...", port)
    app.run(host="0.0.0.0", port=port, debug=debug)
