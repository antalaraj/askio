import json
import os
import sys
from unittest.mock import MagicMock, patch

import httpx
import pytest
from groq import APIError, APITimeoutError, InternalServerError, RateLimitError

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import create_app


@pytest.fixture()
def stream_app(tmp_path):
    db_file = tmp_path / "stream_test.db"
    return create_app({"TESTING": True, "DATABASE_URL": f"sqlite:///{db_file.as_posix()}"})


def _parse_sse(raw_bytes: bytes) -> list[tuple[str, dict]]:
    text = raw_bytes.decode("utf-8")
    events: list[tuple[str, dict]] = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        ev_name = "message"
        data_json = "{}"
        for line in block.splitlines():
            if line.startswith("event: "):
                ev_name = line[7:].strip()
            elif line.startswith("data: "):
                data_json = line[6:].strip()
        events.append((ev_name, json.loads(data_json)))
    return events


@patch("services.groq_service.Groq")
def test_sse_stream_success_and_persists_only_on_complete(mock_groq_cls, stream_app):
    client = stream_app.test_client()
    csrf = client.post(
        "/api/auth/register", json={"email": "sse_ok@example.com", "password": "Password123!"}
    ).get_json()["csrf_token"]

    mock_inst = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = "Streaming works smoothly across chunks."
    mock_choice.message.tool_calls = None
    mock_comp = MagicMock()
    mock_comp.choices = [mock_choice]
    mock_comp.usage.prompt_tokens = 14
    mock_comp.usage.completion_tokens = 6
    mock_comp.usage.total_tokens = 20
    mock_inst.chat.completions.create.return_value = mock_comp
    mock_groq_cls.return_value = mock_inst

    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test1234567890"}):
        resp = client.post(
            "/api/chat/stream",
            json={"messages": [{"role": "user", "content": "Hi stream"}]},
            headers={"X-CSRF-Token": csrf},
        )
        assert resp.status_code == 200
        assert "text/event-stream" in resp.content_type
        events = _parse_sse(resp.data)

    names = [e[0] for e in events]
    assert names[0] == "message_start"
    assert "token" in names
    assert "usage" in names
    assert names[-1] == "message_complete"
    complete_payload = events[-1][1]
    assert complete_payload["content"] == "Streaming works smoothly across chunks."
    assert complete_payload["conversation_id"]

    # Verified persisted in DB after clean completion
    convs = client.get("/api/conversations").get_json()["conversations"]
    assert len(convs) == 1
    assert len(convs[0]["messages"]) == 2


@patch("services.groq_service.Groq")
def test_sse_stream_error_discards_incomplete_answer(mock_groq_cls, stream_app):
    client = stream_app.test_client()
    csrf = client.post(
        "/api/auth/register", json={"email": "sse_err@example.com", "password": "Password123!"}
    ).get_json()["csrf_token"]

    conv_id = client.post(
        "/api/conversations", json={"title": "Err Test"}, headers={"X-CSRF-Token": csrf}
    ).get_json()["conversation"]["id"]

    mock_inst = MagicMock()
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    mock_inst.chat.completions.create.side_effect = APITimeoutError(request=req)
    mock_groq_cls.return_value = mock_inst

    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test1234567890"}):
        resp = client.post(
            "/api/chat/stream",
            json={"messages": [{"role": "user", "content": "Will timeout"}], "conversation_id": conv_id},
            headers={"X-CSRF-Token": csrf},
        )
        assert resp.status_code == 200
        events = _parse_sse(resp.data)

    assert events[-1][0] == "error"
    assert events[-1][1]["partial_discarded"] is True

    # Incomplete turn must NOT be persisted in DB!
    convs = client.get("/api/conversations").get_json()["conversations"]
    assert len(convs[0]["messages"]) == 0


def _make_delta_chunk(content=None, tool_calls=None, usage=None):
    chunk = MagicMock()
    chunk.usage = usage
    delta = MagicMock()
    delta.content = content
    delta.tool_calls = tool_calls
    choice = MagicMock()
    choice.delta = delta
    chunk.choices = [choice]
    return chunk


@patch("services.groq_service.Groq")
def test_sse_real_chunk_iterator_tool_assembly_and_disconnect_guard(mock_groq_cls, stream_app):
    client = stream_app.test_client()
    csrf = client.post(
        "/api/auth/register", json={"email": "sse_chunks@example.com", "password": "Password123!"}
    ).get_json()["csrf_token"]

    conv_id = client.post(
        "/api/conversations", json={"title": "Live Chunks"}, headers={"X-CSRF-Token": csrf}
    ).get_json()["conversation"]["id"]

    # Iteration 0 yields delta tool_call chunks; iteration 1 yields live token deltas
    tc_delta_1 = MagicMock()
    tc_delta_1.index = 0
    tc_delta_1.id = "call_calc_1"
    tc_delta_1.function = MagicMock(name="calculate", arguments='{"expression": ')
    tc_delta_1.function.name = "calculate"

    tc_delta_2 = MagicMock()
    tc_delta_2.index = 0
    tc_delta_2.id = None
    tc_delta_2.function = MagicMock()
    tc_delta_2.function.name = None
    tc_delta_2.function.arguments = '"25% of 80,000"}'

    usage_obj = MagicMock(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    mock_inst = MagicMock()
    mock_inst.chat.completions.create.side_effect = [
        iter([_make_delta_chunk(tool_calls=[tc_delta_1]), _make_delta_chunk(tool_calls=[tc_delta_2])]),
        iter([_make_delta_chunk(content="25% is "), _make_delta_chunk(content="20,000.", usage=usage_obj)]),
    ]
    mock_groq_cls.return_value = mock_inst

    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test1234567890"}):
        resp = client.post(
            "/api/chat/stream",
            json={"messages": [{"role": "user", "content": "What is 25% of 80,000?"}], "conversation_id": conv_id},
            headers={"X-CSRF-Token": csrf},
        )
        assert resp.status_code == 200
        events = _parse_sse(resp.data)

    names = [e[0] for e in events]
    assert "tool_start" in names
    assert "tool_result" in names
    assert events[-1][0] == "message_complete"
    assert events[-1][1]["content"] == "25% is 20,000."
    assert events[-1][1]["tools_used"] == ["calculate"]

    # Now test early client GeneratorExit disconnect directly on stream_chat_events
    from services.chat_service import stream_chat_events

    mock_inst.chat.completions.create.side_effect = [
        iter([_make_delta_chunk(content="Hello "), _make_delta_chunk(content="world!")])
    ]
    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test1234567890"}):
        gen = stream_chat_events([{"role": "user", "content": "Disconnect test"}], groq_client_cls=mock_groq_cls)
        ev1 = next(gen)
        assert ev1[0] == "message_start"
        ev2 = next(gen)
        assert ev2[0] == "token"
        gen.close()  # Simulate browser socket disconnect mid-stream (raises GeneratorExit)

    # Disconnected stream never adds extra messages beyond the earlier completed turn (2 messages total)
    convs = client.get("/api/conversations").get_json()["conversations"]
    assert len(convs[0]["messages"]) == 2


@patch("services.groq_service.Groq")
def test_sse_stream_failover_preserves_tools_context_and_iterator_retry(mock_groq_cls, stream_app):
    client = stream_app.test_client()
    csrf = client.post(
        "/api/auth/register", json={"email": "sse_failover@example.com", "password": "Password123!"}
    ).get_json()["csrf_token"]

    conv_id = client.post(
        "/api/conversations", json={"title": "Failover Stream"}, headers={"X-CSRF-Token": csrf}
    ).get_json()["conversation"]["id"]

    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    rate_err = RateLimitError("Rate limit exceeded", response=httpx.Response(429, request=req), body={})
    srv_err = InternalServerError("Upstream busy", response=httpx.Response(503, request=req), body={})

    tc_delta = MagicMock()
    tc_delta.index = 0
    tc_delta.id = "call_calc_failover"
    tc_delta.function = MagicMock()
    tc_delta.function.name = "calculate"
    tc_delta.function.arguments = '{"expression": "10 + 15"}'

    def _failing_before_token_iter():
        raise rate_err
        yield  # pragma: no cover

    usage_obj = MagicMock(prompt_tokens=20, completion_tokens=8, total_tokens=28)
    c1, c2, c3 = MagicMock(), MagicMock(), MagicMock()
    # Key 1 fails immediately on initial create(); Key 2 executes tool call then fails pre-token on iteration 1;
    # Key 3 receives full tool context and streams the final answer.
    c1.chat.completions.create.side_effect = rate_err
    c2.chat.completions.create.side_effect = [
        iter([_make_delta_chunk(tool_calls=[tc_delta])]),
        _failing_before_token_iter(),
    ]
    c3.chat.completions.create.return_value = iter(
        [_make_delta_chunk(content="Result is "), _make_delta_chunk(content="25.", usage=usage_obj)]
    )
    mock_groq_cls.side_effect = [c1, c2, c3]

    with patch.dict(
        os.environ,
        {
            "GROQ_API_KEY": "gsk_primary_1234567890",
            "GROQ_API_KEYS": "gsk_backup1_1234567890,gsk_backup2_1234567890",
        },
    ):
        resp = client.post(
            "/api/chat/stream",
            json={"messages": [{"role": "user", "content": "Compute 10 + 15"}], "conversation_id": conv_id},
            headers={"X-CSRF-Token": csrf},
        )
        assert resp.status_code == 200
        events = _parse_sse(resp.data)

    names = [e[0] for e in events]
    assert "tool_start" in names
    assert "tool_result" in names
    assert events[-1][0] == "message_complete"
    assert events[-1][1]["content"] == "Result is 25."
    assert events[-1][1]["tools_used"] == ["calculate"]
    # Key 3 received the tool output in messages
    c3_msgs = c3.chat.completions.create.call_args.kwargs["messages"]
    assert any(m.get("role") == "tool" and "25" in str(m.get("content", "")) for m in c3_msgs)

    # All keys exhausted emits structured SSE error without saving incomplete turn
    for inst in (c1, c2, c3):
        inst.chat.completions.create.side_effect = srv_err
    mock_groq_cls.side_effect = [c1, c2, c3]
    with (
        patch("time.sleep", return_value=None),
        patch.dict(
            os.environ,
            {
                "GROQ_API_KEY": "gsk_primary_1234567890",
                "GROQ_API_KEYS": "gsk_backup1_1234567890,gsk_backup2_1234567890",
            },
        ),
    ):
        err_resp = client.post(
            "/api/chat/stream",
            json={"messages": [{"role": "user", "content": "Will fail all"}], "conversation_id": conv_id},
            headers={"X-CSRF-Token": csrf},
        )
        err_events = _parse_sse(err_resp.data)

    assert err_events[-1][0] == "error"
    assert err_events[-1][1]["code"] == "groq_service_unavailable"
    assert err_events[-1][1]["partial_discarded"] is True

    convs = client.get("/api/conversations").get_json()["conversations"]
    assert len(convs[0]["messages"]) == 2


@patch("services.groq_service.Groq")
def test_sse_stream_recovers_from_tool_use_failed_via_sync_and_fallback_model(mock_groq_cls, stream_app):
    """
    When a model (e.g. Qwen) raises `tool_use_failed` mid-stream before yielding tokens,
    Askio recovers cleanly by retrying non-streaming/auto and failing over to a verified
    Groq tool model without duplicating tokens or returning groq_api_error.
    """
    client = stream_app.test_client()
    groq_client = MagicMock()
    mock_groq_cls.return_value = groq_client

    tool_err = APIError(
        "Failed to call a function.",
        request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"),
        body={"code": "tool_use_failed", "status_code": 400},
    )

    def _bad_stream():
        raise tool_err
        yield  # pragma: no cover

    tool_call_obj = MagicMock()
    tool_call_obj.id = "call_calc_1"
    tool_call_obj.function.name = "calculate"
    tool_call_obj.function.arguments = '{"expression": "6 * 7"}'
    sync_tool_msg = MagicMock(content="", tool_calls=[tool_call_obj])
    sync_tool_resp = MagicMock(
        choices=[MagicMock(message=sync_tool_msg)],
        usage=MagicMock(prompt_tokens=15, completion_tokens=5, total_tokens=20),
    )
    usage_obj = MagicMock(prompt_tokens=20, completion_tokens=5, total_tokens=25)

    groq_client.chat.completions.create.side_effect = [
        _bad_stream(),  # 1. initial stream=True hits tool_use_failed
        tool_err,  # 2. sync retry on same model hits tool_use_failed -> triggers model fallback
        sync_tool_resp,  # 3. fallback model (openai/gpt-oss-120b) returns clean tool call
        iter([_make_delta_chunk(content="42.", usage=usage_obj)]),  # 4. final streamed synthesis
    ]

    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_primary_1234567890"}):
        resp = client.post(
            "/api/chat/stream",
            json={"messages": [{"role": "user", "content": "What is the weather or calculate 6 * 7?"}]},
        )
        assert resp.status_code == 200
        events = _parse_sse(resp.data)

    names = [e[0] for e in events]
    assert "error" not in names
    assert "tool_start" in names
    assert events[-1][0] == "message_complete"
    assert events[-1][1]["content"] == "42."
    assert events[-1][1]["tools_used"] == ["calculate"]
    assert events[-1][1]["model"] == "openai/gpt-oss-120b"

