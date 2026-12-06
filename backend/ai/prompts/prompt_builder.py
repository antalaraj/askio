from typing import Any

from ai.prompts.system_prompt import (
    SYSTEM_PROMPT,
    build_user_context_block,
    wrap_untrusted_document,
)

MAX_HISTORY_MESSAGES = 12
MAX_MESSAGE_LENGTH = 4000


def sanitize_and_truncate_messages(
    raw_messages: list[dict[str, Any]],
    client_info: dict[str, Any] | None = None,
    document_context: dict[str, Any] | None = None,
    max_history_messages: int = MAX_HISTORY_MESSAGES,
) -> list[dict[str, Any]]:
    """
    Validate, sanitize, and limit conversation history.
    NEVER trusts client-supplied 'system' role messages; always constructs the
    trusted system prompt exclusively on the backend.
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
        + wrap_untrusted_document(document_context)
    )

    final_messages: list[dict[str, Any]] = [{"role": "system", "content": dynamic_system_prompt}]
    final_messages.extend(cleaned_messages)
    return final_messages
