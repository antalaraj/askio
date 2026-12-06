import hashlib
import os
from dataclasses import dataclass

from groq import Groq

from ai.groq.errors import MissingApiKeyError
from core.config import DEFAULT_MODEL


@dataclass
class CredentialStatus:
    fingerprint: str
    healthy: bool = True
    auth_failed: bool = False


class GroqCredentialManager:
    """
    Manages primary single GROQ_API_KEY and optional separate user-configured credentials.
    STRICT POLICY: Never rotates keys on 429 rate-limit/quota exhaustion to bypass Groq quotas.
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

    def select_key(self) -> str:
        if not self._keys:
            raise MissingApiKeyError("GROQ_API_KEY environment variable is missing or empty.")
        # Single-key primary selection; only skip if a key explicitly failed 401 auth
        for key in self._keys:
            if not self._statuses[key].auth_failed:
                return key
        return self._keys[0]

    def mark_auth_failure(self, key: str) -> None:
        if key in self._statuses:
            self._statuses[key].auth_failed = True
            self._statuses[key].healthy = False

    def health_summary(self) -> list[dict[str, object]]:
        return [
            {
                "fingerprint": st.fingerprint,
                "healthy": st.healthy,
                "auth_failed": st.auth_failed,
            }
            for st in self._statuses.values()
        ]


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
    base_url = os.getenv("GROQ_BASE_URL", "").strip()
    if base_url:
        client = client_cls(api_key=resolved_key, timeout=timeout_s, base_url=base_url)
    else:
        client = client_cls(api_key=resolved_key, timeout=timeout_s)
    return client, model
