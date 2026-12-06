"""
Real PostgreSQL integration tests (executed in CI or Docker with TEST_DATABASE_URL set).
Tests migrations, registration, login, CSRF, conversation persistence, document RAG,
user isolation, and SSE persistence directly against PostgreSQL 16.
"""

import io
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from alembic.config import Config

from alembic import command
from app import create_app

TEST_PG_URL = os.getenv("TEST_DATABASE_URL", "").strip()
TEST_PG_UNPOOLED_URL = os.getenv("TEST_DATABASE_URL_UNPOOLED", "").strip() or TEST_PG_URL

pytestmark = pytest.mark.skipif(
    not TEST_PG_URL or not TEST_PG_URL.startswith("postgresql"),
    reason="TEST_DATABASE_URL (PostgreSQL) not configured in this host environment.",
)


@pytest.fixture(scope="module")
def pg_app():
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    cfg = Config(os.path.join(backend_dir, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(backend_dir, "alembic"))
    old_db_env = os.environ.get("DATABASE_URL")
    old_unpooled_env = os.environ.get("DATABASE_URL_UNPOOLED")
    os.environ["DATABASE_URL"] = TEST_PG_URL
    os.environ["DATABASE_URL_UNPOOLED"] = TEST_PG_UNPOOLED_URL
    try:
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")
    finally:
        if old_db_env is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_db_env
        if old_unpooled_env is None:
            os.environ.pop("DATABASE_URL_UNPOOLED", None)
        else:
            os.environ["DATABASE_URL_UNPOOLED"] = old_unpooled_env

    app_instance = create_app({"TESTING": True, "DATABASE_URL": TEST_PG_URL})
    yield app_instance

    # Clean synthetic integration test users when executed against persistent dev DB
    from sqlalchemy import text

    from db.session import session_scope

    with session_scope(app_instance.extensions["db_session_factory"]) as db:
        db.execute(text("DELETE FROM documents WHERE user_id IN (SELECT id FROM users WHERE email IN ('pg_alice@example.com', 'pg_bob@example.com'))"))
        db.execute(text("DELETE FROM provider_usage WHERE user_id IN (SELECT id FROM users WHERE email IN ('pg_alice@example.com', 'pg_bob@example.com'))"))
        db.execute(text("DELETE FROM users WHERE email IN ('pg_alice@example.com', 'pg_bob@example.com')"))


@patch("services.groq_service.Groq")
def test_postgres_end_to_end_persistence_and_isolation(mock_groq_cls, pg_app):
    alice = pg_app.test_client()
    bob = pg_app.test_client()

    reg_a = alice.post(
        "/api/auth/register",
        json={"email": "pg_alice@example.com", "password": "StrongPassword1!", "name": "PG Alice"},
    )
    assert reg_a.status_code == 201
    csrf_a = reg_a.get_json()["csrf_token"]

    reg_b = bob.post(
        "/api/auth/register",
        json={"email": "pg_bob@example.com", "password": "StrongPassword1!", "name": "PG Bob"},
    )
    assert reg_b.status_code == 201
    csrf_b = reg_b.get_json()["csrf_token"]

    # Document upload + chunk creation in PostgreSQL
    up = alice.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"PostgreSQL 16 stores Askio RAG chunks reliably."), "pg_doc.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_a},
    )
    assert up.status_code == 200
    doc_id = up.get_json()["document_id"]

    # Mock Groq response for SSE stream persistence in PostgreSQL
    mock_inst = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = "PostgreSQL 16 stores your Askio RAG chunks."
    mock_choice.message.tool_calls = None
    mock_comp = MagicMock()
    mock_comp.choices = [mock_choice]
    mock_comp.usage.prompt_tokens = 20
    mock_comp.usage.completion_tokens = 8
    mock_comp.usage.total_tokens = 28
    mock_inst.chat.completions.create.return_value = mock_comp
    mock_groq_cls.return_value = mock_inst

    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test1234567890"}):
        sse_res = alice.post(
            "/api/chat/stream",
            json={"messages": [{"role": "user", "content": "What does PostgreSQL store?"}], "document_id": doc_id},
            headers={"X-CSRF-Token": csrf_a},
        )
        assert sse_res.status_code == 200
        assert b"event: message_complete" in sse_res.data

    convs_a = alice.get("/api/conversations").get_json()["conversations"]
    assert len(convs_a) == 1
    assert len(convs_a[0]["messages"]) == 2
    conv_id = convs_a[0]["id"]

    # Bob isolation on PostgreSQL
    assert bob.get("/api/conversations").get_json()["conversations"] == []
    assert bob.delete(f"/api/conversations/{conv_id}", headers={"X-CSRF-Token": csrf_b}).status_code == 404
    assert bob.delete(f"/api/documents/{doc_id}", headers={"X-CSRF-Token": csrf_b}).status_code == 404
