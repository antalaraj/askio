import os
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

_SECRET_PATTERN = re.compile(r"(gsk_[A-Za-z0-9]{10,}|tvly-[A-Za-z0-9_-]{10,}|Bearer\s+[A-Za-z0-9._-]+)")

DEFAULT_MODEL = "qwen/qwen3.8-27b"
DEFAULT_PRODUCTION_ORIGINS = (
    "https://askio-ai.onrender.com",
    "https://askio-frontend.onrender.com",
)
DEFAULT_DEV_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)


def redact_secrets(text: str) -> str:
    """Mask known API key and bearer token patterns before logging."""
    if not text:
        return ""
    return _SECRET_PATTERN.sub("[REDACTED]", text)


def normalize_database_url(raw_url: str | None) -> str:
    """
    Normalize SQLAlchemy database URIs for SQLite or PostgreSQL (psycopg v3).
    Enforces sslmode=require for Neon hosts and preserves SQLite as local default.
    """
    url = (raw_url or "").strip()
    if not url:
        return "sqlite:///askio.db"
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)

    if url.startswith("postgresql"):
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if host.endswith(".neon.tech"):
            qs = parse_qs(parsed.query, keep_blank_values=True)
            if "sslmode" not in qs:
                qs["sslmode"] = ["require"]
                new_query = urlencode([(k, v) for k, vals in qs.items() for v in vals])
                url = urlunparse(parsed._replace(query=new_query))
    return url


@dataclass(frozen=True)
class AppSettings:
    flask_env: str
    is_production: bool
    groq_api_key: str
    groq_api_keys: tuple[str, ...]
    groq_model: str
    groq_request_timeout_s: float
    tavily_api_key: str
    enable_python_execution: bool
    database_url: str
    database_url_unpooled: str
    secret_key: str
    allowed_origins: tuple[str, ...]
    rate_limit_window_s: int
    rate_limit_max_requests: int
    max_content_length_bytes: int


def load_settings() -> AppSettings:
    """Load and normalize application configuration from environment variables."""
    flask_env = os.getenv("FLASK_ENV", "development").strip().lower() or "development"
    is_prod = flask_env == "production" or os.getenv("RENDER", "").strip().lower() == "true"

    frontend_env = os.getenv("FRONTEND_URL", "").strip()
    parsed_origins: list[str] = []
    if frontend_env and frontend_env != "*":
        parsed_origins = [
            origin.strip().rstrip("/")
            for origin in frontend_env.split(",")
            if origin.strip() and origin.strip() != "*"
        ]

    if parsed_origins:
        allowed_origins = tuple(parsed_origins)
    elif is_prod:
        allowed_origins = DEFAULT_PRODUCTION_ORIGINS
    else:
        allowed_origins = DEFAULT_DEV_ORIGINS

    database_url = normalize_database_url(os.getenv("DATABASE_URL", ""))
    raw_unpooled = os.getenv("DATABASE_URL_UNPOOLED", "").strip()
    database_url_unpooled = normalize_database_url(raw_unpooled) if raw_unpooled else ""

    primary_groq_key = os.getenv("GROQ_API_KEY", "").strip()
    extra_groq_keys = tuple(
        k.strip()
        for k in os.getenv("GROQ_API_KEYS", "").split(",")
        if k.strip() and k.strip() != primary_groq_key
    )

    return AppSettings(
        flask_env=flask_env,
        is_production=is_prod,
        groq_api_key=primary_groq_key,
        groq_api_keys=extra_groq_keys,
        groq_model=os.getenv("GROQ_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL,
        groq_request_timeout_s=float(os.getenv("GROQ_TIMEOUT_SECONDS", "35")),
        tavily_api_key=os.getenv("TAVILY_API_KEY", "").strip(),
        enable_python_execution=os.getenv("ENABLE_PYTHON_EXECUTION", "false").strip().lower()
        in ("true", "1", "yes"),
        database_url=database_url,
        database_url_unpooled=database_url_unpooled,
        secret_key=os.getenv("SECRET_KEY", "").strip(),
        allowed_origins=allowed_origins,
        rate_limit_window_s=int(os.getenv("RATE_LIMIT_WINDOW_S", "60")),
        rate_limit_max_requests=int(os.getenv("RATE_LIMIT_MAX_REQUESTS", "35")),
        max_content_length_bytes=6 * 1024 * 1024,
    )
