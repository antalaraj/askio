from typing import Any


def extract_usage(completion: Any) -> dict[str, int]:
    """Extract normalized token usage counters from a Groq response object if present."""
    usage = getattr(completion, "usage", None)
    if not usage:
        return {}
    return {
        "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
        "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
    }


def extract_message_text(message: Any) -> str:
    """Extract text content or reasoning fallback safely from a Groq choice message."""
    return (getattr(message, "content", None) or getattr(message, "reasoning", None) or "").strip()


def deduplicate_sources(sources: list[dict[str, str]]) -> list[dict[str, str]]:
    """Preserve order while deduplicating source links by URL."""
    seen: set[str] = set()
    unique: list[dict[str, str]] = []
    for src in sources:
        url = src.get("url")
        if url and url not in seen:
            seen.add(url)
            unique.append(src)
    return unique
