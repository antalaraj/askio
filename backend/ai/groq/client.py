import os

from groq import Groq

from ai.groq.errors import MissingApiKeyError
from core.config import DEFAULT_MODEL


def create_groq_client(
    api_key: str | None = None,
    model_override: str | None = None,
    client_cls=Groq,
) -> tuple[Groq, str]:
    """
    Create single-key Groq SDK client and resolve configured model identifier.
    Groq is the sole supported AI inference provider.
    """
    resolved_key = (api_key if api_key is not None else os.getenv("GROQ_API_KEY", "")).strip()
    if not resolved_key:
        raise MissingApiKeyError("GROQ_API_KEY environment variable is missing or empty.")

    model = (model_override if model_override is not None else os.getenv("GROQ_MODEL", DEFAULT_MODEL)).strip()
    if not model:
        model = DEFAULT_MODEL

    timeout_s = float(os.getenv("GROQ_TIMEOUT_SECONDS", "35"))
    client = client_cls(api_key=resolved_key, timeout=timeout_s)
    return client, model
