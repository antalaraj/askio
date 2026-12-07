import json
import logging
import os
import time
from collections.abc import Iterator
from typing import Any

from groq import APIError, Groq, RateLimitError

from ai.groq.client import GroqCredentialManager, create_groq_client
from ai.groq.errors import (
    AllGroqKeysExhaustedError,
    is_auth_error,
    is_quota_exhausted_message,
    normalize_groq_exception,
)
from ai.groq.model_capabilities import VERIFIED_CHAT_MODELS
from ai.groq.model_registry import resolve_groq_model
from ai.groq.request_builder import build_chat_completion_kwargs
from ai.groq.response_parser import deduplicate_sources, extract_message_text, extract_usage
from ai.groq.retry_policy import call_with_bounded_retry, is_failover_eligible_error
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


def _is_tool_use_failed(exc: Exception) -> bool:
    """Detect Groq server-side `tool_use_failed` malformed function-call generation (HTTP 400)."""
    if not isinstance(exc, APIError):
        return False
    body = getattr(exc, "body", None)
    if isinstance(body, dict) and body.get("code") == "tool_use_failed":
        return True
    return "tool_use_failed" in str(exc)


class _GroqFailoverSession:
    """Manages ordered Groq credential failover across authorized keys for one chat turn."""

    def __init__(self, requested_model: str, groq_client_cls=Groq) -> None:
        self.manager = GroqCredentialManager()
        self.keys = self.manager.ordered_keys()
        if not self.keys:
            self.keys = [self.manager.select_key()]
        self.requested_model = requested_model
        self.groq_client_cls = groq_client_cls
        self.active_index = 0
        self.had_rate_limit = False
        self.had_quota_exhausted = False
        self.client, _ = create_groq_client(
            api_key=self.keys[0],
            model_override=requested_model,
            client_cls=groq_client_cls,
        )
        self.capability = resolve_groq_model(self.client, requested_model)
        self.model = self.capability.model_id
        self.tried_models: set[str] = {self.model}

    def switch_to_fallback_tool_model(self) -> bool:
        """Switch to another verified Groq free-tier tool model after repeated `tool_use_failed` errors."""
        for candidate, cap in VERIFIED_CHAT_MODELS.items():
            if candidate in self.tried_models or not cap.supports_tools:
                continue
            self.tried_models.add(candidate)
            resolved = resolve_groq_model(self.client, candidate)
            if resolved.model_id != self.model and resolved.supports_tools:
                logger.warning(
                    "Groq tool_use_failed persisted on '%s'; failing over to verified Groq model '%s'.",
                    self.model,
                    resolved.model_id,
                )
                self.capability = resolved
                self.model = resolved.model_id
                return True
        return False

    def handle_failure(self, exc: Exception) -> bool:
        """Advance to the next authorized key on 429/quota/5xx; return False to re-raise immediately."""
        current_key = self.keys[self.active_index]
        if is_auth_error(exc):
            self.manager.mark_auth_failure(current_key)
            logger.error(
                "Groq authentication/authorization failed on %s; halting without rotating credentials.",
                self.manager.key_label(current_key),
            )
            return False

        if not is_failover_eligible_error(exc):
            return False

        is_rate_limit = isinstance(exc, RateLimitError) or (
            isinstance(exc, APIError) and getattr(exc, "status_code", None) == 429
        )
        if is_rate_limit:
            self.had_rate_limit = True
            if is_quota_exhausted_message(str(exc)):
                self.had_quota_exhausted = True

        self.manager.mark_unavailable(current_key, reason=type(exc).__name__)
        next_index = self.active_index + 1
        if next_index < len(self.keys):
            next_key = self.keys[next_index]
            logger.warning(
                "Groq request failed (%s) on %s; failing over to %s.",
                type(exc).__name__,
                self.manager.key_label(current_key),
                self.manager.key_label(next_key),
            )
            self.active_index = next_index
            self.client, _ = create_groq_client(
                api_key=next_key,
                model_override=self.requested_model,
                client_cls=self.groq_client_cls,
            )
            return True

        if len(self.keys) > 1:
            raise AllGroqKeysExhaustedError(
                last_error=exc,
                attempted_count=len(self.keys),
                had_rate_limit=self.had_rate_limit,
                had_quota_exhausted=self.had_quota_exhausted,
            ) from exc
        return False

    def execute_completion(
        self,
        messages: list[dict[str, Any]],
        active_tools: list[dict[str, Any]],
        use_tools: bool = True,
        tool_choice_override: Any = "auto",
        stream: bool = False,
    ) -> Any:
        while True:
            has_backup = (self.active_index + 1) < len(self.keys)
            kwargs = build_chat_completion_kwargs(
                messages=messages,
                model=self.model,
                tools=active_tools if (use_tools and active_tools) else None,
                tool_choice=tool_choice_override,
                stream=stream,
                max_tokens=min(2048, self.capability.max_output_tokens),
            )

            def _invoke(request_kwargs: dict[str, Any] = kwargs):
                try:
                    return self.client.chat.completions.create(**request_kwargs)
                except APIError as e:
                    if "model_not_found" in str(e) or getattr(e, "status_code", None) == 404:
                        resolved = resolve_groq_model(self.client, None)
                        if resolved.model_id != self.model:
                            logger.warning(
                                "Model '%s' not found; using verified Groq model '%s'.",
                                self.model,
                                resolved.model_id,
                            )
                            self.capability = resolved
                            self.model = resolved.model_id
                            request_kwargs["model"] = self.model
                            return self.client.chat.completions.create(**request_kwargs)
                    raise

            try:
                retries = 0 if has_backup else 2
                return call_with_bounded_retry(_invoke, max_retries=retries, base_delay_s=0.4)
            except Exception as exc:
                if not self.handle_failure(exc):
                    raise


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
    RAG retrieval citations, multi-key failover, bounded retries, and tool calling.
    """
    raw_requested = model_override if model_override is not None else (os.getenv("GROQ_MODEL") or DEFAULT_MODEL)
    requested = raw_requested.strip() or DEFAULT_MODEL
    failover = _GroqFailoverSession(requested, groq_client_cls=groq_client_cls)
    capability = failover.capability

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
        try:
            return failover.execute_completion(
                messages=msgs,
                active_tools=active_tools,
                use_tools=use_tools,
                tool_choice_override=tool_choice_override,
                stream=False,
            )
        except Exception as exc:
            if use_tools and _is_tool_use_failed(exc):
                if tool_choice_override != "auto":
                    logger.warning("Groq tool_use_failed on '%s'; retrying sync call with tool_choice=auto.", failover.model)
                    try:
                        return failover.execute_completion(
                            messages=msgs,
                            active_tools=active_tools,
                            use_tools=use_tools,
                            tool_choice_override="auto",
                            stream=False,
                        )
                    except Exception as retry_exc:
                        if not _is_tool_use_failed(retry_exc):
                            raise
                        exc = retry_exc
                if failover.switch_to_fallback_tool_model():
                    return failover.execute_completion(
                        messages=msgs,
                        active_tools=active_tools,
                        use_tools=use_tools,
                        tool_choice_override="auto",
                        stream=False,
                    )
            raise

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
            "model": failover.model,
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
        failover = _GroqFailoverSession(requested, groq_client_cls=groq_client_cls)
        capability = failover.capability
        model = failover.model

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

    def _call_groq_stream_or_sync(
        msgs: list[dict[str, Any]],
        use_tools: bool = True,
        tool_choice_override: Any = "auto",
        force_sync: bool = False,
    ):
        use_stream = False if force_sync else failover.capability.supports_streaming
        return failover.execute_completion(
            messages=msgs,
            active_tools=active_tools,
            use_tools=use_tools,
            tool_choice_override=tool_choice_override,
            stream=use_stream,
        )

    try:
        # Phase 1: True Groq streaming loop supporting both live token streaming and tool-call assembly
        full_text = ""
        sources_emitted = False

        for iteration in range(MAX_TOOL_ITERATIONS):
            if time.monotonic() - started_at > stream_deadline_s:
                raise TimeoutError("Stream deadline exceeded during tool orchestration.")

            tc_mode = initial_tool_choice if iteration == 0 else "auto"
            force_sync_step = False
            tool_retry_budget = 2

            def _recover_tool_use_failed(exc: Exception) -> bool:
                nonlocal force_sync_step, tc_mode, tool_retry_budget
                if not _is_tool_use_failed(exc) or tool_retry_budget <= 0:
                    return False
                tool_retry_budget -= 1
                if not force_sync_step or tc_mode != "auto":
                    logger.warning(
                        "Groq streaming tool_use_failed on '%s'; retrying tool step non-streaming with tool_choice=auto.",
                        failover.model,
                    )
                    force_sync_step = True
                    tc_mode = "auto"
                    return True
                if failover.switch_to_fallback_tool_model():
                    force_sync_step = False
                    return True
                return False

            while True:
                try:
                    raw_resp = _call_groq_stream_or_sync(
                        loop_messages,
                        use_tools=capability.supports_tools,
                        tool_choice_override=tc_mode,
                        force_sync=force_sync_step,
                    )
                except Exception as call_exc:
                    if _recover_tool_use_failed(call_exc):
                        continue
                    raise

                assembled_text_parts: list[str] = []
                tool_call_accum: dict[int, dict[str, str]] = {}

                # Compatibility path for synchronous completion objects (e.g. non-stream models or unit test mocks)
                choices_attr = getattr(raw_resp, "choices", None)
                if isinstance(choices_attr, list):
                    u = extract_usage(raw_resp)
                    for key in total_usage:
                        total_usage[key] += u.get(key, 0)
                    if not choices_attr:
                        raise RuntimeError("Received empty choices list from Groq API.")
                    msg = choices_attr[0].message
                    if getattr(msg, "tool_calls", None) and capability.supports_tools:
                        for idx, tc in enumerate(msg.tool_calls):
                            tool_call_accum[idx] = {
                                "id": tc.id,
                                "name": tc.function.name,
                                "arguments": tc.function.arguments or "{}",
                            }
                    else:
                        msg_text = extract_message_text(msg)
                        words = msg_text.split(" ")
                        step = 4
                        for i in range(0, len(words), step):
                            piece = " ".join(words[i : i + step])
                            if i + step < len(words):
                                piece += " "
                            if piece:
                                assembled_text_parts.append(piece)
                                yield ("token", {"delta": piece})
                    break

                # Real Groq token & tool-call delta stream (with pre-token failover support)
                retry_with_next_key = False
                try:
                    for chunk in raw_resp:
                        if time.monotonic() - started_at > stream_deadline_s:
                            raise TimeoutError("Stream deadline exceeded.")
                        if getattr(chunk, "usage", None):
                            u = extract_usage(chunk)
                            for key in total_usage:
                                total_usage[key] += u.get(key, 0)
                        c_list = getattr(chunk, "choices", None) or []
                        if not c_list:
                            continue
                        delta_obj = getattr(c_list[0], "delta", None)
                        if not delta_obj:
                            continue

                        delta_tool_calls = getattr(delta_obj, "tool_calls", None)
                        if delta_tool_calls and capability.supports_tools:
                            for dtc in delta_tool_calls:
                                tc_idx = int(getattr(dtc, "index", 0) or 0)
                                entry = tool_call_accum.setdefault(
                                    tc_idx, {"id": f"call_{iteration}_{tc_idx}", "name": "", "arguments": ""}
                                )
                                if getattr(dtc, "id", None):
                                    entry["id"] = dtc.id
                                fn_obj = getattr(dtc, "function", None)
                                if fn_obj:
                                    if getattr(fn_obj, "name", None):
                                        entry["name"] += fn_obj.name
                                    if getattr(fn_obj, "arguments", None):
                                        entry["arguments"] += fn_obj.arguments

                        delta_text = getattr(delta_obj, "content", None) or ""
                        if delta_text and not tool_call_accum:
                            assembled_text_parts.append(delta_text)
                            yield ("token", {"delta": delta_text})
                except Exception as stream_exc:
                    if not assembled_text_parts and not tool_call_accum and (
                        failover.handle_failure(stream_exc) or _recover_tool_use_failed(stream_exc)
                    ):
                        retry_with_next_key = True
                    else:
                        raise
                finally:
                    close_fn = getattr(raw_resp, "close", None)
                    if callable(close_fn):
                        close_fn()

                if not retry_with_next_key:
                    break

            if tool_call_accum and capability.supports_tools:
                ordered_calls = [tool_call_accum[k] for k in sorted(tool_call_accum)]
                loop_messages.append(
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": tc["id"],
                                "type": "function",
                                "function": {"name": tc["name"], "arguments": tc["arguments"]},
                            }
                            for tc in ordered_calls
                        ],
                    }
                )

                for tc in ordered_calls:
                    fn_name = tc["name"]
                    try:
                        fn_args = json.loads(tc["arguments"] or "{}")
                    except json.JSONDecodeError:
                        fn_args = {}

                    yield ("tool_start", {"tool": fn_name, "iteration": iteration + 1})
                    if fn_name not in tools_used:
                        tools_used.append(fn_name)

                    raw_output = execute_tool_safely(fn_name, fn_args, client_info, collected_sources)
                    loop_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": wrap_untrusted_tool_output(raw_output),
                        }
                    )
                    yield ("tool_result", {"tool": fn_name, "status": "ok"})
                continue

            full_text = "".join(assembled_text_parts).strip()
            break
        else:
            # Max iterations reached: stream final response without tools
            final_resp = _call_groq_stream_or_sync(loop_messages, use_tools=False)
            final_parts: list[str] = []
            choices_attr = getattr(final_resp, "choices", None)
            if isinstance(choices_attr, list):
                u = extract_usage(final_resp)
                for key in total_usage:
                    total_usage[key] += u.get(key, 0)
                if choices_attr:
                    txt = extract_message_text(choices_attr[0].message)
                    if txt:
                        final_parts.append(txt)
                        yield ("token", {"delta": txt})
            else:
                try:
                    for chunk in final_resp:
                        if time.monotonic() - started_at > stream_deadline_s:
                            raise TimeoutError("Stream deadline exceeded.")
                        if getattr(chunk, "usage", None):
                            u = extract_usage(chunk)
                            for key in total_usage:
                                total_usage[key] += u.get(key, 0)
                        c_list = getattr(chunk, "choices", None) or []
                        if not c_list:
                            continue
                        delta_obj = getattr(c_list[0], "delta", None)
                        delta_text = getattr(delta_obj, "content", None) or ""
                        if delta_text:
                            final_parts.append(delta_text)
                            yield ("token", {"delta": delta_text})
                finally:
                    close_fn = getattr(final_resp, "close", None)
                    if callable(close_fn):
                        close_fn()
            full_text = "".join(final_parts).strip()

        deduped_sources = deduplicate_sources(collected_sources)
        if deduped_sources and not sources_emitted:
            yield ("source", {"sources": deduped_sources, "document_citations": doc_citations})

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
                "model": failover.model,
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
        logger.warning("Chat stream failed (%s): code=%s", type(exc).__name__, err.code)
        GLOBAL_USAGE_TRACKER.record_failure(err.code)
        yield ("error", {"error": err.message, "code": err.code, "partial_discarded": True})
