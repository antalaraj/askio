"""
Backward-compatible facade preserving imports from services.groq_service.
Delegates orchestration to services.chat_service and ai.groq.* modules.
"""

from typing import Any

from groq import Groq

from ai.groq.errors import MissingApiKeyError
from ai.groq.tool_orchestrator import TOOLS_SCHEMA, get_active_tools_schema
from ai.prompts.prompt_builder import MAX_HISTORY_MESSAGES, MAX_MESSAGE_LENGTH, sanitize_and_truncate_messages
from ai.prompts.system_prompt import SYSTEM_PROMPT
from core.config import DEFAULT_MODEL
from services.chat_service import generate_chat_response as _generate_chat_response
from services.chat_service import stream_chat_events as _stream_chat_events


def generate_chat_response(
    messages: list[dict[str, Any]],
    client_info: dict[str, Any] | None = None,
    document_context: dict[str, Any] | None = None,
    rag_chunks: Any = None,
) -> tuple[dict[str, Any], int]:
    return _generate_chat_response(
        messages=messages,
        client_info=client_info,
        document_context=document_context,
        groq_client_cls=Groq,
        rag_chunks=rag_chunks,
    )


def stream_chat_events(
    messages: list[dict[str, Any]],
    client_info: dict[str, Any] | None = None,
    document_context: dict[str, Any] | None = None,
    rag_chunks: Any = None,
):
    return _stream_chat_events(
        messages=messages,
        client_info=client_info,
        document_context=document_context,
        groq_client_cls=Groq,
        rag_chunks=rag_chunks,
    )


__all__ = [
    "DEFAULT_MODEL",
    "Groq",
    "MAX_HISTORY_MESSAGES",
    "MAX_MESSAGE_LENGTH",
    "MissingApiKeyError",
    "SYSTEM_PROMPT",
    "TOOLS_SCHEMA",
    "generate_chat_response",
    "get_active_tools_schema",
    "sanitize_and_truncate_messages",
]
