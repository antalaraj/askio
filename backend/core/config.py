import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

MAX_TRUSTED_PROXIES = 5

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


def default_geolite2_db_path() -> str:
    """Return safe default path outside the Git repository for the GeoLite2-City database."""
    return str(Path(tempfile.gettempdir()) / "askio-geoip" / "GeoLite2-City.mmdb")


def parse_trusted_proxy_count(raw_value: str | None, *, default_count: int = 0) -> int:
    """Parse and safely bound TRUSTED_PROXY_COUNT to prevent X-Forwarded-For spoofing."""
    text = (raw_value or "").strip()
    if not text:
        return max(0, min(default_count, MAX_TRUSTED_PROXIES))
    try:
        parsed = int(text)
    except ValueError:
        return 0
    if parsed < 0 or parsed > MAX_TRUSTED_PROXIES:
        return 0
    return parsed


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
    trusted_proxy_count: int
    trust_cf_connecting_ip: bool
    geolite2_db_path: str
    geolite2_max_age_days: int
    geolite2_cache_ttl_s: int
    geolite2_reject_expired: bool
    geolite2_auto_update: bool
    geolite2_update_interval_days: int
    geolite2_failure_cooldown_s: int
    geolite2_fallback_enabled: bool
    ipinfo_token: str
    maxmind_account_id: str
    maxmind_license_key: str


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

    is_render = os.getenv("RENDER", "").strip().lower() == "true"
    trusted_proxy_count = parse_trusted_proxy_count(
        os.getenv("TRUSTED_PROXY_COUNT"),
        default_count=1 if is_render else 0,
    )
    geolite2_db_path = os.getenv("GEOLITE2_DB_PATH", "").strip() or default_geolite2_db_path()
    try:
        max_age_days = max(1, int(os.getenv("GEOLITE2_MAX_AGE_DAYS", "45")))
    except ValueError:
        max_age_days = 45
    try:
        cache_ttl_s = max(0, int(os.getenv("GEOLITE2_CACHE_TTL_S", "900")))
    except ValueError:
        cache_ttl_s = 900
    try:
        update_interval_days = max(1, int(os.getenv("GEOLITE2_UPDATE_INTERVAL_DAYS", "7")))
    except ValueError:
        update_interval_days = 7
    try:
        failure_cooldown_s = max(0, int(os.getenv("GEOLITE2_FAILURE_COOLDOWN_S", "3600")))
    except ValueError:
        failure_cooldown_s = 3600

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
        trusted_proxy_count=trusted_proxy_count,
        trust_cf_connecting_ip=os.getenv("TRUST_CF_CONNECTING_IP", "false").strip().lower()
        in ("true", "1", "yes"),
        geolite2_db_path=geolite2_db_path,
        geolite2_max_age_days=max_age_days,
        geolite2_cache_ttl_s=cache_ttl_s,
        geolite2_reject_expired=os.getenv("GEOLITE2_REJECT_EXPIRED", "false").strip().lower()
        in ("true", "1", "yes"),
        geolite2_auto_update=os.getenv("GEOLITE2_AUTO_UPDATE", "true").strip().lower()
        not in ("false", "0", "no"),
        geolite2_update_interval_days=update_interval_days,
        geolite2_failure_cooldown_s=failure_cooldown_s,
        geolite2_fallback_enabled=os.getenv("GEOLITE2_FALLBACK_ENABLED", "true").strip().lower()
        not in ("false", "0", "no"),
        ipinfo_token=os.getenv("IPINFO_TOKEN", "").strip(),
        maxmind_account_id=os.getenv("MAXMIND_ACCOUNT_ID", "").strip(),
        maxmind_license_key=os.getenv("MAXMIND_LICENSE_KEY", "").strip(),
    )
