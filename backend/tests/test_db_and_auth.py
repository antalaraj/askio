import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from datetime import UTC

from app import create_app


@pytest.fixture()
def isolated_app(tmp_path):
    db_file = tmp_path / "test_askio.db"
    flask_app = create_app(
        {
            "TESTING": True,
            "DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
        }
    )
    return flask_app


def _register_and_login(client, email: str, password: str = "StrongPass123!"):
    res = client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "name": email.split("@")[0]},
    )
    assert res.status_code == 201
    data = res.get_json()
    return data["user"], data["csrf_token"]


def test_auth_lifecycle_and_csrf_protection(isolated_app):
    client = isolated_app.test_client()

    # Unauthenticated /api/auth/me returns false cleanly
    me_res = client.get("/api/auth/me")
    assert me_res.status_code == 200
    assert me_res.get_json()["authenticated"] is False

    # Protected route rejects unauthenticated access
    unauth_conv = client.get("/api/conversations")
    assert unauth_conv.status_code == 401

    # Register user and verify HttpOnly cookie set
    reg_res = client.post(
        "/api/auth/register",
        json={"email": "alice@example.com", "password": "StrongPass123!", "name": "alice"},
    )
    assert reg_res.status_code == 201
    reg_data = reg_res.get_json()
    user, csrf = reg_data["user"], reg_data["csrf_token"]
    assert user["email"] == "alice@example.com"
    cookie_header = " ".join(reg_res.headers.getlist("Set-Cookie"))
    assert "HttpOnly" in cookie_header
    assert client.get("/api/auth/me").get_json()["authenticated"] is True

    # Missing CSRF token on state-changing call returns 403
    no_csrf = client.post("/api/conversations", json={"title": "Test"})
    assert no_csrf.status_code == 403

    # Valid CSRF token succeeds
    created = client.post(
        "/api/conversations",
        json={"title": "Alice Chat"},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 201
    assert created.get_json()["conversation"]["title"] == "Alice Chat"

    # Logout revokes session
    out = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert out.status_code == 200
    assert client.get("/api/auth/me").get_json()["authenticated"] is False

    # Wrong password rejected
    bad_login = client.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong"})
    assert bad_login.status_code == 401


def test_conversation_ownership_isolation(isolated_app):
    alice_client = isolated_app.test_client()
    bob_client = isolated_app.test_client()

    _, alice_csrf = _register_and_login(alice_client, "alice2@example.com")
    _, bob_csrf = _register_and_login(bob_client, "bob@example.com")

    c_res = alice_client.post(
        "/api/conversations",
        json={"title": "Private Notes"},
        headers={"X-CSRF-Token": alice_csrf},
    )
    conv_id = c_res.get_json()["conversation"]["id"]

    # Bob cannot see, rename, or delete Alice's conversation
    assert len(bob_client.get("/api/conversations").get_json()["conversations"]) == 0
    assert (
        bob_client.patch(
            f"/api/conversations/{conv_id}",
            json={"title": "Hacked"},
            headers={"X-CSRF-Token": bob_csrf},
        ).status_code
        == 404
    )
    assert (
        bob_client.delete(
            f"/api/conversations/{conv_id}",
            headers={"X-CSRF-Token": bob_csrf},
        ).status_code
        == 404
    )


def test_idempotent_localstorage_import(isolated_app):
    client = isolated_app.test_client()
    _, csrf = _register_and_login(client, "migrator@example.com")

    payload = {
        "conversations": [
            {
                "id": "conv-local-1",
                "title": "Ahmedabad Weather Chat",
                "createdAt": "2026-11-25T10:00:00Z",
                "updatedAt": "2026-11-25T10:05:00Z",
                "messages": [
                    {"role": "user", "content": "Weather?", "timestamp": "2026-11-25T10:00:00Z"},
                    {"role": "assistant", "content": "31C Sunny", "timestamp": "2026-11-25T10:01:00Z"},
                ],
            },
            {
                "id": "conv-local-empty",
                "title": "New Conversation",
                "messages": [],
            },
        ]
    }

    first = client.post(
        "/api/conversations/import",
        json=payload,
        headers={"X-CSRF-Token": csrf},
    )
    assert first.status_code == 200
    first_data = first.get_json()
    assert first_data["imported_count"] == 1
    assert first_data["skipped_count"] == 1
    assert len(first_data["conversations"]) == 1
    assert len(first_data["conversations"][0]["messages"]) == 2

    # Second import of same payload must skip duplicate cleanly
    second = client.post(
        "/api/conversations/import",
        json=payload,
        headers={"X-CSRF-Token": csrf},
    )
    assert second.status_code == 200
    assert second.get_json()["imported_count"] == 0
    assert second.get_json()["skipped_count"] == 2
    assert len(second.get_json()["conversations"]) == 1


@patch("services.groq_service.Groq")
def test_authenticated_chat_persists_turns_and_usage(mock_groq_cls, isolated_app):
    client = isolated_app.test_client()
    _, csrf = _register_and_login(client, "chatter@example.com")

    mock_inst = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = "Stored safely."
    mock_choice.message.tool_calls = None
    mock_comp = MagicMock()
    mock_comp.choices = [mock_choice]
    mock_comp.usage.prompt_tokens = 12
    mock_comp.usage.completion_tokens = 4
    mock_comp.usage.total_tokens = 16
    mock_inst.chat.completions.create.return_value = mock_comp
    mock_groq_cls.return_value = mock_inst

    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test1234567890"}):
        res = client.post(
            "/api/chat",
            json={"messages": [{"role": "user", "content": "Hello DB"}]},
            headers={"X-CSRF-Token": csrf},
        )
        assert res.status_code == 200
        body = res.get_json()
        assert body["conversation_id"]
        assert body["usage"]["total_tokens"] == 16

    convs = client.get("/api/conversations").get_json()["conversations"]
    assert len(convs) == 1
    assert len(convs[0]["messages"]) == 2
    assert convs[0]["messages"][1]["content"] == "Stored safely."


def test_session_expiry_and_login_rate_limiting(isolated_app):
    from datetime import datetime, timedelta

    from sqlalchemy import select

    from db.models import UserSession
    from db.session import session_scope

    client = isolated_app.test_client()
    _, _ = _register_and_login(client, "expiry@example.com")

    # Expire session directly in DB
    with session_scope(isolated_app.extensions["db_session_factory"]) as db:
        sess = db.scalar(select(UserSession))
        assert sess is not None
        sess.expires_at = datetime.now(UTC) - timedelta(minutes=5)

    assert client.get("/api/auth/me").get_json()["authenticated"] is False
    assert client.get("/api/conversations").status_code == 401

    # Verify strict brute-force rate limit on /api/auth/login
    auth_limiter = isolated_app.extensions["auth_rate_limiter"]
    auth_limiter.clear()
    prev_max = auth_limiter.max_requests
    isolated_app.config["ENFORCE_RATE_LIMIT_IN_TESTS"] = True
    try:
        auth_limiter.max_requests = 3
        for _ in range(3):
            r = client.post("/api/auth/login", json={"email": "expiry@example.com", "password": "wrong"})
            assert r.status_code == 401
        blocked = client.post("/api/auth/login", json={"email": "expiry@example.com", "password": "wrong"})
        assert blocked.status_code == 429
    finally:
        auth_limiter.max_requests = prev_max
        auth_limiter.clear()
        isolated_app.config["ENFORCE_RATE_LIMIT_IN_TESTS"] = False


def test_neon_url_normalization_and_pooling_policy():
    from core.config import normalize_database_url
    from db.session import build_engine

    # SQLite default remains intact
    assert normalize_database_url("") == "sqlite:///askio.db"
    assert normalize_database_url("sqlite:///custom.db") == "sqlite:///custom.db"

    # Both postgres:// and postgresql:// normalize to psycopg3 + sslmode=require for Neon
    pooled = normalize_database_url("postgresql://user:pass@ep-demo-pooler.ap-southeast-1.aws.neon.tech/askio_dev")
    assert pooled.startswith("postgresql+psycopg://")
    assert "sslmode=require" in pooled

    legacy = normalize_database_url("postgres://user:pass@ep-demo.ap-southeast-1.aws.neon.tech/askio_dev?sslmode=require")
    assert legacy.startswith("postgresql+psycopg://")
    assert legacy.count("sslmode=require") == 1

    # Inspect build_engine options for Neon pooled URL without opening a live socket
    with patch("db.session.create_engine") as mock_create_engine:
        build_engine("postgresql://u:p@ep-demo-pooler.ap-southeast-1.aws.neon.tech/askio_dev")
        _, kwargs = mock_create_engine.call_args
        assert kwargs["pool_pre_ping"] is True
        assert kwargs["pool_recycle"] == 240
        assert kwargs["connect_args"]["connect_timeout"] == 15
        assert kwargs["connect_args"]["prepare_threshold"] is None


