import json
import logging
from typing import Any

from groq import APIError, Groq

from ai.groq.client import create_groq_client
from ai.groq.request_builder import build_chat_completion_kwargs
from ai.groq.response_parser import deduplicate_sources, extract_message_text, extract_usage
from ai.groq.tool_orchestrator import (
    execute_tool_safely,
    get_active_tools_schema,
    infer_forced_tool_choice,
)
from ai.prompts.prompt_builder import sanitize_and_truncate_messages
from ai.prompts.system_prompt import wrap_untrusted_tool_output

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 5


def _find_verified_fallback_model(client: Groq, current_model: str) -> str:
    """Find an active chat/tool model on the user's Groq account without switching providers."""
    try:
        available = [m.id for m in client.models.list().data if getattr(m, "active", True)]
        preferred_order = ["qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"]
        for candidate in preferred_order:
            if candidate in available and candidate != current_model:
                return candidate
    except Exception as e:
        logger.warning("Could not query available models from Groq: %s", str(e))
    return current_model


def generate_chat_response(
    messages: list[dict[str, Any]],
    client_info: dict[str, Any] | None = None,
    document_context: dict[str, Any] | None = None,
    groq_client_cls=Groq,
) -> tuple[dict[str, Any], int]:
    """
    Generate an AI chat response via Groq API with controlled multi-step tool calling.
    Returns (response_payload_dict, http_status_code).
    """
    client, model = create_groq_client(client_cls=groq_client_cls)
    loop_messages = sanitize_and_truncate_messages(messages, client_info, document_context)
    last_user_text = next((m["content"] for m in reversed(loop_messages) if m.get("role") == "user"), "")
    initial_tool_choice = infer_forced_tool_choice(last_user_text)
    tools_used: list[str] = []
    collected_sources: list[dict[str, str]] = []
    active_tools = get_active_tools_schema()
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def _accumulate_usage(completion: Any) -> None:
        u = extract_usage(completion)
        for key in total_usage:
            total_usage[key] += u.get(key, 0)

    def _call_groq(msgs: list[dict[str, Any]], use_tools: bool = True, tool_choice_override: Any = "auto"):
        nonlocal model
        kwargs = build_chat_completion_kwargs(
            messages=msgs,
            model=model,
            tools=active_tools if use_tools else None,
            tool_choice=tool_choice_override,
            stream=False,
        )
        try:
            return client.chat.completions.create(**kwargs)
        except APIError as e:
            if "model_not_found" in str(e) or getattr(e, "status_code", None) == 404:
                fallback = _find_verified_fallback_model(client, model)
                if fallback and fallback != model:
                    logger.warning("Model '%s' not found; falling back to '%s'.", model, fallback)
                    model = fallback
                    kwargs["model"] = model
                    return client.chat.completions.create(**kwargs)
            raise

    reply_text = ""
    for iteration in range(MAX_TOOL_ITERATIONS):
        tc_mode = initial_tool_choice if iteration == 0 else "auto"
        completion = _call_groq(loop_messages, use_tools=True, tool_choice_override=tc_mode)
        _accumulate_usage(completion)

        if not completion.choices:
            raise RuntimeError("Received empty choices list from Groq API.")

        msg = completion.choices[0].message
        if msg.tool_calls:
            loop_messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            },
                        }
                        for tc in msg.tool_calls
                    ],
                }
            )

            for tc in msg.tool_calls:
                fn_name = tc.function.name
                try:
                    fn_args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    fn_args = {}

                logger.info("Executing tool '%s' (iteration %d)", fn_name, iteration + 1)
                if fn_name not in tools_used:
                    tools_used.append(fn_name)

                raw_output = execute_tool_safely(fn_name, fn_args, client_info, collected_sources)
                loop_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": wrap_untrusted_tool_output(raw_output),
                    }
                )
            continue

        reply_text = extract_message_text(msg)
        break
    else:
        final_completion = _call_groq(loop_messages, use_tools=False)
        _accumulate_usage(final_completion)
        reply_text = extract_message_text(final_completion.choices[0].message)

    return {
        "role": "assistant",
        "content": reply_text,
        "model": model,
        "tools_used": tools_used,
        "sources": deduplicate_sources(collected_sources),
        "usage": total_usage,
    }, 200
