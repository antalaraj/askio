import logging
import time
from typing import Any

from groq import Groq

from ai.groq.model_capabilities import (
    VERIFIED_CHAT_MODELS,
    ModelCapability,
    get_model_capability,
    is_excluded_non_chat_model,
)
from core.config import DEFAULT_MODEL

logger = logging.getLogger(__name__)

_MODEL_CATALOG_CACHE: dict[str, Any] = {"fetched_at": 0.0, "ids": []}
_CACHE_TTL_SECONDS = 300.0


def fetch_account_active_models(client: Groq, force_refresh: bool = False) -> list[str]:
    """Query Groq /openai/v1/models with a short TTL cache to validate active account access."""
    now = time.monotonic()
    if (
        not force_refresh
        and _MODEL_CATALOG_CACHE["ids"]
        and now - _MODEL_CATALOG_CACHE["fetched_at"] < _CACHE_TTL_SECONDS
    ):
        return list(_MODEL_CATALOG_CACHE["ids"])

    try:
        data = client.models.list().data
        active_ids = [
            m.id
            for m in data
            if getattr(m, "active", True) and not is_excluded_non_chat_model(m.id)
        ]
        if active_ids:
            _MODEL_CATALOG_CACHE["ids"] = active_ids
            _MODEL_CATALOG_CACHE["fetched_at"] = now
        return active_ids
    except Exception as e:
        logger.warning("Unable to query Groq active model catalog: %s", str(e))
        return []


def resolve_groq_model(
    client: Groq,
    requested_model: str | None = None,
) -> ModelCapability:
    """
    Validate requested model against curated Groq-only registry and active account models.
    Never switches to paid tiers or external providers.
    """
    target = (requested_model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    if is_excluded_non_chat_model(target):
        raise ValueError(f"Model '{target}' is not a supported chat/tool model.")

    if target in VERIFIED_CHAT_MODELS:
        return VERIFIED_CHAT_MODELS[target]

    active_ids = fetch_account_active_models(client)
    if target in active_ids:
        return get_model_capability(target)

    # If configured env model is missing/deprecated on account, select verified active free chat model
    if active_ids:
        for preferred in VERIFIED_CHAT_MODELS:
            if preferred in active_ids:
                logger.warning(
                    "Requested model '%s' is unavailable on this Groq account; using verified Groq model '%s'.",
                    target,
                    preferred,
                )
                return VERIFIED_CHAT_MODELS[preferred]
        return get_model_capability(active_ids[0])

    # Offline/mocked unit test fallback when /models is unmocked
    return get_model_capability(target)


def list_public_model_catalog() -> list[dict[str, Any]]:
    """Return Groq-only curated free-tier chat models for UI model selector & health."""
    return [
        {
            "id": cap.model_id,
            "name": cap.display_name,
            "context_window": cap.context_window,
            "max_output_tokens": cap.max_output_tokens,
            "supports_tools": cap.supports_tools,
            "supports_streaming": cap.supports_streaming,
            "free_tier_verified": cap.free_tier_verified,
        }
        for cap in VERIFIED_CHAT_MODELS.values()
    ]
