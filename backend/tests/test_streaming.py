import json
import os
import sys
from unittest.mock import MagicMock, patch

import httpx
import pytest
from groq import APITimeoutError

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
