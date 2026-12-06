from typing import Any

from ai.prompts.system_prompt import (
    SYSTEM_PROMPT,
    build_user_context_block,
    wrap_untrusted_document,
)

MAX_HISTORY_MESSAGES = 12
MAX_MESSAGE_LENGTH = 4000


def estimate_tokens(text: str) -> int:
    """Fast heuristic token estimator (~4 chars/token) safe for zero-cost pre-flight budgeting."""
    if not text:
        return 0
    return max(1, len(text) // 4 + 4)


def sanitize_and_truncate_messages(
    raw_messages: list[dict[str, Any]],
    client_info: dict[str, Any] | None = None,
    document_context: dict[str, Any] | None = None,
    max_history_messages: int = MAX_HISTORY_MESSAGES,
    max_context_tokens: int = 12000,
    retrieved_excerpts: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """
    Validate, sanitize, and truncate conversation history by message count AND token budget.
    NEVER trusts client-supplied 'system' role messages; constructs system prompt on backend.
    """
    allowed_roles = {"user", "assistant"}
    cleaned_messages: list[dict[str, str]] = []

    selected_raw = (
        raw_messages[-max_history_messages:]
        if len(raw_messages) > max_history_messages
        else raw_messages
    )

    for msg in selected_raw:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role", "")).strip().lower()
        content = msg.get("content", "")

        if role not in allowed_roles:
            continue
        if not isinstance(content, str) or not content.strip():
            continue

        content_clean = content.strip()[:MAX_MESSAGE_LENGTH]
        cleaned_messages.append({"role": role, "content": content_clean})

    if not cleaned_messages or cleaned_messages[-1]["role"] != "user":
        raise ValueError("The conversation must contain at least one valid user message at the end.")

    dynamic_system_prompt = (
        SYSTEM_PROMPT
        + build_user_context_block(client_info)
        + wrap_untrusted_document(document_context, retrieved_excerpts=retrieved_excerpts)
    )

    system_tokens = estimate_tokens(dynamic_system_prompt)
    # Reserve budget for system prompt and tool schemas (~1200 tokens overhead)
    remaining_budget = max(512, max_context_tokens - system_tokens - 1200)

    # Always preserve the latest user message, then walk backwards fitting older turns
    latest_user = cleaned_messages[-1]
    remaining_budget -= estimate_tokens(latest_user["content"])
    kept_reversed: list[dict[str, str]] = [latest_user]

    for prior_msg in reversed(cleaned_messages[:-1]):
        cost = estimate_tokens(prior_msg["content"])
        if remaining_budget - cost < 0:
            break
        remaining_budget -= cost
        kept_reversed.append(prior_msg)

    kept_reversed.reverse()

    final_messages: list[dict[str, Any]] = [{"role": "system", "content": dynamic_system_prompt}]
    final_messages.extend(kept_reversed)
    return final_messages
