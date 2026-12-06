import json
import logging
import os
import time
from collections.abc import Iterator
from typing import Any

from groq import APIError, Groq

from ai.groq.client import create_groq_client
from ai.groq.errors import normalize_groq_exception
from ai.groq.model_registry import resolve_groq_model
from ai.groq.request_builder import build_chat_completion_kwargs
from ai.groq.response_parser import deduplicate_sources, extract_message_text, extract_usage
from ai.groq.retry_policy import call_with_bounded_retry
from ai.groq.tool_orchestrator import (
    execute_tool_safely,
    get_active_tools_schema,
    infer_forced_tool_choice,
)
from ai.groq.usage_tracker import GLOBAL_USAGE_TRACKER
from ai.prompts.prompt_builder import sanitize_and_truncate_messages
from ai.prompts.system_prompt import wrap_untrusted_tool_output
from core.config import DEFAULT_MODEL
from services.rag_service import ChunkRecord, chunk_pages, retrieve_relevant_chunks

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 5


def generate_chat_response(
    messages: list[dict[str, Any]],
    client_info: dict[str, Any] | None = None,
    document_context: dict[str, Any] | None = None,
    groq_client_cls=Groq,
    model_override: str | None = None,
    rag_chunks: list[ChunkRecord] | None = None,
) -> tuple[dict[str, Any], int]:
    """
    Generate an AI chat response via Groq API with capability checks, token budgeting,
    RAG retrieval citations, bounded retries on transient errors, and tool calling.
    """
    raw_requested = model_override if model_override is not None else (os.getenv("GROQ_MODEL") or DEFAULT_MODEL)
    requested = raw_requested.strip() or DEFAULT_MODEL
    client, _ = create_groq_client(model_override=requested, client_cls=groq_client_cls)
    capability = resolve_groq_model(client, requested)
    model = capability.model_id

    latest_raw_user = next(
        (str(m.get("content", "")).strip() for m in reversed(messages) if isinstance(m, dict) and str(m.get("role", "")).lower() == "user"),
        "",
    )

    retrieved_excerpts: list[dict[str, Any]] | None = None
    if rag_chunks is not None:
        retrieved_excerpts = retrieve_relevant_chunks(latest_raw_user, rag_chunks)
    elif document_context and isinstance(document_context, dict) and document_context.get("text"):
        doc_name = str(document_context.get("filename", "uploaded_document"))[:180]
        inline_chunks = chunk_pages([{"page_number": 1, "text": str(document_context["text"])}], filename=doc_name)
        retrieved_excerpts = retrieve_relevant_chunks(latest_raw_user, inline_chunks)

    # Reserve output/tool buffer out of model context window
    input_budget = max(4096, capability.context_window - capability.max_output_tokens - 2000)
    loop_messages = sanitize_and_truncate_messages(
        messages,
        client_info,
        document_context,
        max_context_tokens=input_budget,
        retrieved_excerpts=retrieved_excerpts,
    )
    last_user_text = next((m["content"] for m in reversed(loop_messages) if m.get("role") == "user"), "")
    initial_tool_choice = infer_forced_tool_choice(last_user_text) if capability.supports_tools else "auto"
    tools_used: list[str] = []
    collected_sources: list[dict[str, str]] = []
    active_tools = get_active_tools_schema() if capability.supports_tools else []
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def _accumulate_usage(completion: Any) -> None:
        u = extract_usage(completion)
        for key in total_usage:
            total_usage[key] += u.get(key, 0)

    def _call_groq(msgs: list[dict[str, Any]], use_tools: bool = True, tool_choice_override: Any = "auto"):
        nonlocal model, capability
        kwargs = build_chat_completion_kwargs(
            messages=msgs,
            model=model,
            tools=active_tools if (use_tools and active_tools) else None,
            tool_choice=tool_choice_override,
            stream=False,
            max_tokens=min(2048, capability.max_output_tokens),
        )

        def _invoke():
            nonlocal model, capability
            try:
                return client.chat.completions.create(**kwargs)
            except APIError as e:
                if "model_not_found" in str(e) or getattr(e, "status_code", None) == 404:
                    resolved = resolve_groq_model(client, None)
                    if resolved.model_id != model:
                        logger.warning("Model '%s' not found; using verified Groq model '%s'.", model, resolved.model_id)
                        capability = resolved
                        model = resolved.model_id
                        kwargs["model"] = model
                        return client.chat.completions.create(**kwargs)
                raise

        return call_with_bounded_retry(_invoke, max_retries=2, base_delay_s=0.4)

    try:
        reply_text = ""
        for iteration in range(MAX_TOOL_ITERATIONS):
            tc_mode = initial_tool_choice if iteration == 0 else "auto"
            completion = _call_groq(
                loop_messages,
                use_tools=capability.supports_tools,
                tool_choice_override=tc_mode,
            )
            _accumulate_usage(completion)

            if not completion.choices:
                raise RuntimeError("Received empty choices list from Groq API.")

            msg = completion.choices[0].message
            if msg.tool_calls and capability.supports_tools:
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

        GLOBAL_USAGE_TRACKER.record_success(
            prompt_tokens=total_usage["prompt_tokens"],
            completion_tokens=total_usage["completion_tokens"],
        )

        doc_citations = [
            {
                "document_id": ex.get("document_id"),
                "filename": ex.get("filename"),
                "page_number": ex.get("page_number"),
                "chunk_index": ex.get("chunk_index"),
                "score": ex.get("score"),
                "excerpt": ex.get("excerpt"),
            }
            for ex in (retrieved_excerpts or [])
        ]

        return {
            "role": "assistant",
            "content": reply_text,
            "model": model,
            "tools_used": tools_used,
            "sources": deduplicate_sources(collected_sources),
            "document_citations": doc_citations,
            "usage": total_usage,
        }, 200
    except Exception as exc:
        err = normalize_groq_exception(exc)
        GLOBAL_USAGE_TRACKER.record_failure(err.code)
        raise


def stream_chat_events(
    messages: list[dict[str, Any]],
    client_info: dict[str, Any] | None = None,
    document_context: dict[str, Any] | None = None,
    groq_client_cls=Groq,
    model_override: str | None = None,
    rag_chunks: list[ChunkRecord] | None = None,
    stream_deadline_s: float = 75.0,
) -> Iterator[tuple[str, dict[str, Any]]]:
    """
    Generator yielding typed SSE events:
      message_start, tool_start, tool_result, source, token, usage, message_complete, error
    Never swallows exceptions silently and lets callers commit DB turns ONLY on message_complete.
    """
    started_at = time.monotonic()
    raw_requested = model_override if model_override is not None else (os.getenv("GROQ_MODEL") or DEFAULT_MODEL)
    requested = raw_requested.strip() or DEFAULT_MODEL

    try:
        client, _ = create_groq_client(model_override=requested, client_cls=groq_client_cls)
        capability = resolve_groq_model(client, requested)
        model = capability.model_id

        latest_raw_user = next(
            (
                str(m.get("content", "")).strip()
                for m in reversed(messages)
                if isinstance(m, dict) and str(m.get("role", "")).lower() == "user"
            ),
            "",
        )

        retrieved_excerpts: list[dict[str, Any]] | None = None
        if rag_chunks is not None:
            retrieved_excerpts = retrieve_relevant_chunks(latest_raw_user, rag_chunks)
        elif document_context and isinstance(document_context, dict) and document_context.get("text"):
            doc_name = str(document_context.get("filename", "uploaded_document"))[:180]
            inline_chunks = chunk_pages([{"page_number": 1, "text": str(document_context["text"])}], filename=doc_name)
            retrieved_excerpts = retrieve_relevant_chunks(latest_raw_user, inline_chunks)

        input_budget = max(4096, capability.context_window - capability.max_output_tokens - 2000)
        loop_messages = sanitize_and_truncate_messages(
            messages,
            client_info,
            document_context,
            max_context_tokens=input_budget,
            retrieved_excerpts=retrieved_excerpts,
        )
    except Exception as exc:
        err = normalize_groq_exception(exc) if not isinstance(exc, ValueError) else None
        msg = str(exc) if isinstance(exc, ValueError) else err.message  # type: ignore[union-attr]
        code = "validation_error" if isinstance(exc, ValueError) else err.code  # type: ignore[union-attr]
        GLOBAL_USAGE_TRACKER.record_failure(code)
        yield ("error", {"error": msg, "code": code, "partial_discarded": True})
        return

    yield ("message_start", {"model": model})

    last_user_text = next((m["content"] for m in reversed(loop_messages) if m.get("role") == "user"), "")
    initial_tool_choice = infer_forced_tool_choice(last_user_text) if capability.supports_tools else "auto"
    tools_used: list[str] = []
    collected_sources: list[dict[str, str]] = []
    active_tools = get_active_tools_schema() if capability.supports_tools else []
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    doc_citations = [
        {
            "document_id": ex.get("document_id"),
            "filename": ex.get("filename"),
            "page_number": ex.get("page_number"),
            "chunk_index": ex.get("chunk_index"),
            "score": ex.get("score"),
            "excerpt": ex.get("excerpt"),
        }
        for ex in (retrieved_excerpts or [])
    ]

    if doc_citations:
        yield ("source", {"sources": [], "document_citations": doc_citations})

    def _call_groq_sync(msgs: list[dict[str, Any]], use_tools: bool = True, tool_choice_override: Any = "auto"):
        nonlocal model, capability
        kwargs = build_chat_completion_kwargs(
            messages=msgs,
            model=model,
            tools=active_tools if (use_tools and active_tools) else None,
            tool_choice=tool_choice_override,
            stream=False,
            max_tokens=min(2048, capability.max_output_tokens),
        )
        return call_with_bounded_retry(lambda: client.chat.completions.create(**kwargs), max_retries=2, base_delay_s=0.4)

    try:
        # Phase 1: Controlled tool-execution loop (synchronously resolved before streaming text)
        precomputed_reply: str | None = None
        for iteration in range(MAX_TOOL_ITERATIONS):
            if time.monotonic() - started_at > stream_deadline_s:
                raise TimeoutError("Stream deadline exceeded during tool orchestration.")

            tc_mode = initial_tool_choice if iteration == 0 else "auto"
            # If tools aren't forced on iteration 0 and model supports streaming, stream directly
            should_stream_now = (
                capability.supports_streaming
                and (iteration > 0 or tc_mode == "auto")
                and not capability.supports_tools
            )
            if should_stream_now:
                break

            completion = _call_groq_sync(
                loop_messages,
                use_tools=capability.supports_tools,
                tool_choice_override=tc_mode,
            )
            u = extract_usage(completion)
            for key in total_usage:
                total_usage[key] += u.get(key, 0)

            if not completion.choices:
                raise RuntimeError("Received empty choices list from Groq API.")

            msg = completion.choices[0].message
            if msg.tool_calls and capability.supports_tools:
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

                    yield ("tool_start", {"tool": fn_name, "iteration": iteration + 1})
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
                    yield ("tool_result", {"tool": fn_name, "status": "ok"})
                continue

            # Model answered without further tool calls
            precomputed_reply = extract_message_text(msg)
            break

        deduped_sources = deduplicate_sources(collected_sources)
        if deduped_sources:
            yield ("source", {"sources": deduped_sources, "document_citations": doc_citations})

        full_text = ""
        if precomputed_reply is not None:
            # Emit chunked tokens smoothly when tool loop produced the completed text, OR stream final turn if needed
            full_text = precomputed_reply
            words = full_text.split(" ")
            step = 4
            for i in range(0, len(words), step):
                if time.monotonic() - started_at > stream_deadline_s:
                    raise TimeoutError("Stream deadline exceeded.")
                piece = " ".join(words[i : i + step])
                if i + step < len(words):
                    piece += " "
                if piece:
                    yield ("token", {"delta": piece})
        else:
            # Real token streaming from Groq API
            stream_kwargs = build_chat_completion_kwargs(
                messages=loop_messages,
                model=model,
                tools=None,
                stream=True,
                max_tokens=min(2048, capability.max_output_tokens),
            )
            stream_iter = call_with_bounded_retry(
                lambda: client.chat.completions.create(**stream_kwargs),
                max_retries=2,
                base_delay_s=0.4,
            )
            parts: list[str] = []
            try:
                for chunk in stream_iter:
                    if time.monotonic() - started_at > stream_deadline_s:
                        raise TimeoutError("Stream deadline exceeded.")
                    if getattr(chunk, "usage", None):
                        u = extract_usage(chunk)
                        for key in total_usage:
                            total_usage[key] += u.get(key, 0)
                    choices = getattr(chunk, "choices", None) or []
                    if not choices:
                        continue
                    delta_obj = getattr(choices[0], "delta", None)
                    delta_text = getattr(delta_obj, "content", None) or ""
                    if delta_text:
                        parts.append(delta_text)
                        yield ("token", {"delta": delta_text})
            finally:
                close_fn = getattr(stream_iter, "close", None)
                if callable(close_fn):
                    close_fn()

            full_text = "".join(parts).strip()

        GLOBAL_USAGE_TRACKER.record_success(
            prompt_tokens=total_usage["prompt_tokens"],
            completion_tokens=total_usage["completion_tokens"],
        )
        yield ("usage", total_usage)
        yield (
            "message_complete",
            {
                "role": "assistant",
                "content": full_text,
                "model": model,
                "tools_used": tools_used,
                "sources": deduped_sources,
                "document_citations": doc_citations,
                "usage": total_usage,
            },
        )
    except GeneratorExit:
        GLOBAL_USAGE_TRACKER.record_failure("stream_client_disconnected")
        return
    except TimeoutError as exc:
        GLOBAL_USAGE_TRACKER.record_failure("stream_timeout")
        yield ("error", {"error": str(exc), "code": "stream_timeout", "partial_discarded": True})
    except Exception as exc:
        err = normalize_groq_exception(exc)
        GLOBAL_USAGE_TRACKER.record_failure(err.code)
        yield ("error", {"error": err.message, "code": err.code, "partial_discarded": True})
