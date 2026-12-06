from dataclasses import dataclass


@dataclass(frozen=True)
class ModelCapability:
    model_id: str
    display_name: str
    context_window: int
    max_output_tokens: int
    supports_tools: bool
    supports_streaming: bool
    supports_reasoning: bool
    free_tier_verified: bool
    recommended_for_chat: bool = True


# Verified against live Groq /openai/v1/models on the zero-cost account (2026-12-06).
# Audio (whisper/orpheus), safety classifiers (prompt-guard/safeguard), and low-context
# non-tool models (allam-2-7b) are intentionally excluded from chat model selection.
VERIFIED_CHAT_MODELS: dict[str, ModelCapability] = {
    "qwen/qwen3.8-27b": ModelCapability(
        model_id="qwen/qwen3.8-27b",
        display_name="Qwen 3.8 27B (Groq)",
        context_window=131072,
        max_output_tokens=4096,
        supports_tools=True,
        supports_streaming=True,
        supports_reasoning=True,
        free_tier_verified=True,
    ),
    "openai/gpt-oss-120b": ModelCapability(
        model_id="openai/gpt-oss-120b",
        display_name="GPT-OSS 120B (Groq)",
        context_window=131072,
        max_output_tokens=4096,
        supports_tools=True,
        supports_streaming=True,
        supports_reasoning=True,
        free_tier_verified=True,
    ),
    "openai/gpt-oss-20b": ModelCapability(
        model_id="openai/gpt-oss-20b",
        display_name="GPT-OSS 20B Fast (Groq)",
        context_window=131072,
        max_output_tokens=4096,
        supports_tools=True,
        supports_streaming=True,
        supports_reasoning=True,
        free_tier_verified=True,
    ),
}

EXCLUDED_MODEL_PREFIXES = (
    "whisper",
    "canopylabs/orpheus",
    "meta-llama/llama-prompt-guard",
    "openai/gpt-oss-safeguard",
    "allam-",
)


def is_excluded_non_chat_model(model_id: str) -> bool:
    lower = (model_id or "").strip().lower()
    return any(lower.startswith(prefix) or "guard" in lower or "whisper" in lower for prefix in EXCLUDED_MODEL_PREFIXES)


def get_model_capability(model_id: str) -> ModelCapability:
    """Return known capability metadata or safe conservative defaults for verified custom IDs."""
    cleaned = (model_id or "").strip()
    if cleaned in VERIFIED_CHAT_MODELS:
        return VERIFIED_CHAT_MODELS[cleaned]
    return ModelCapability(
        model_id=cleaned or "qwen/qwen3.8-27b",
        display_name=cleaned or "Groq Model",
        context_window=8192,
        max_output_tokens=2048,
        supports_tools=not is_excluded_non_chat_model(cleaned),
        supports_streaming=True,
        supports_reasoning=False,
        free_tier_verified=False,
    )
