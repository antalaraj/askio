import hashlib
import os
from dataclasses import dataclass
from urllib.parse import urlparse

from groq import Groq

from ai.groq.errors import MissingApiKeyError
from core.config import DEFAULT_MODEL


@dataclass
class CredentialStatus:
    fingerprint: str
    healthy: bool = True
    auth_failed: bool = False
    unavailable_reason: str = ""


class GroqCredentialManager:
    """
    Manages primary GROQ_API_KEY and optional comma-separated authorized GROQ_API_KEYS.
    Preserves priority order (`GROQ_API_KEY` first) and supports bounded single-pass failover
    across authorized credentials on HTTP 429, exhausted quota, or transient 5xx responses.
    """

    def __init__(self, primary_key: str | None = None, optional_keys_csv: str | None = None) -> None:
        keys: list[str] = []
        p_key = (primary_key if primary_key is not None else os.getenv("GROQ_API_KEY", "")).strip()
        if p_key:
            keys.append(p_key)

        extra_csv = (
            optional_keys_csv if optional_keys_csv is not None else os.getenv("GROQ_API_KEYS", "")
        ).strip()
        if extra_csv:
            for k in extra_csv.split(","):
                cleaned = k.strip()
                if cleaned and cleaned not in keys:
                    keys.append(cleaned)

        self._keys = keys
        self._statuses = {
            k: CredentialStatus(fingerprint=hashlib.sha256(k.encode("utf-8")).hexdigest()[:8])
            for k in keys
        }

    def ordered_keys(self) -> list[str]:
        if not self._keys:
            raise MissingApiKeyError("GROQ_API_KEY environment variable is missing or empty.")
        return [key for key in self._keys if not self._statuses[key].auth_failed]

    def select_key(self) -> str:
        eligible = self.ordered_keys()
        if eligible:
            return eligible[0]
        return self._keys[0]

    def key_label(self, key: str) -> str:
        if key not in self._statuses:
            return "key#unknown"
        idx = self._keys.index(key) + 1
        return f"key#{idx} ({self._statuses[key].fingerprint})"

    def mark_auth_failure(self, key: str) -> None:
        if key in self._statuses:
            self._statuses[key].auth_failed = True
            self._statuses[key].healthy = False
            self._statuses[key].unavailable_reason = "auth_failed"

    def mark_unavailable(self, key: str, reason: str = "unavailable") -> None:
        if key in self._statuses:
            self._statuses[key].healthy = False
            self._statuses[key].unavailable_reason = reason

    def health_summary(self) -> list[dict[str, object]]:
        return [
            {
                "fingerprint": st.fingerprint,
                "healthy": st.healthy,
                "auth_failed": st.auth_failed,
                "unavailable_reason": st.unavailable_reason,
            }
            for st in self._statuses.values()
        ]


_CI_MOCK_HOSTS = frozenset({"localhost", "127.0.0.1", "host.docker.internal"})


def _resolve_safe_base_url(raw_base_url: str, resolved_key: str) -> str:
    """Restrict GROQ_BASE_URL to official Groq HTTPS or local/CI mock hosts."""
    base_url = raw_base_url.strip()
    if not base_url:
        return ""
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host == "api.groq.com":
        return base_url
    is_prod = os.getenv("FLASK_ENV", "development").strip().lower() == "production"
    is_ci_mock_key = resolved_key.startswith("gsk_ci_")
    if parsed.scheme in ("http", "https") and host in _CI_MOCK_HOSTS and (not is_prod or is_ci_mock_key):
        return base_url
    raise ValueError("GROQ_BASE_URL override is restricted to local development or CI mock keys.")


def create_groq_client(
    api_key: str | None = None,
    model_override: str | None = None,
    client_cls=Groq,
) -> tuple[Groq, str]:
    """
    Create Groq SDK client using primary single key (or explicit override) and resolve model ID.
    Groq is the sole supported AI inference provider.
    """
    if api_key is not None:
        resolved_key = api_key.strip()
        if not resolved_key:
            raise MissingApiKeyError("GROQ_API_KEY environment variable is missing or empty.")
    else:
        resolved_key = GroqCredentialManager().select_key()

    model = (model_override if model_override is not None else os.getenv("GROQ_MODEL", DEFAULT_MODEL)).strip()
    if not model:
        model = DEFAULT_MODEL

    timeout_s = float(os.getenv("GROQ_TIMEOUT_SECONDS", "35"))
    base_url = _resolve_safe_base_url(os.getenv("GROQ_BASE_URL", ""), resolved_key)
    if base_url:
        client = client_cls(api_key=resolved_key, timeout=timeout_s, base_url=base_url)
    else:
        client = client_cls(api_key=resolved_key, timeout=timeout_s)
    return client, model
