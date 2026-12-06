import io
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import create_app
from services.rag_service import chunk_pages, retrieve_relevant_chunks


@pytest.fixture()
def rag_app(tmp_path):
    db_file = tmp_path / "rag_test.db"
    return create_app({"TESTING": True, "DATABASE_URL": f"sqlite:///{db_file.as_posix()}"})


def test_chunking_preserves_page_and_offset_metadata():
    pages = [
        {"page_number": 1, "text": "Alpha " * 180},
        {"page_number": 2, "text": "Beta quantum telemetry " * 90},
    ]
    chunks = chunk_pages(pages, filename="manual.pdf", chunk_size=400, chunk_overlap=80)
    assert len(chunks) >= 4
    assert chunks[0].page_number == 1
    assert any(c.page_number == 2 for c in chunks)
    for idx, c in enumerate(chunks):
        assert c.chunk_index == idx
        assert c.char_end > c.char_start
        assert c.token_estimate >= 1


def test_retrieval_precision_and_irrelevant_query_threshold():
    pages = [
        {
            "page_number": 1,
            "text": "Company overview and mission statement for renewable solar grid deployments.",
        },
        {
            "page_number": 2,
            "text": "Employee onboarding checklist covering Slack channels, GitHub access, and badge pickup.",
        },
        {
            "page_number": 3,
            "text": "Q3 Financial Summary: Net revenue reached $48.2 million with 29% EBITDA margin and zero debt.",
        },
    ]
    chunks = chunk_pages(pages, filename="annual_report.pdf")

    hits = retrieve_relevant_chunks("What was Q3 net revenue and EBITDA margin?", chunks, top_k=3)
    assert len(hits) >= 1
    assert hits[0]["page_number"] == 3
    assert "48.2 million" in hits[0]["content"]
    assert hits[0]["score"] >= 0.15

    # Completely unrelated query must return empty results under relevance threshold
    no_hits = retrieve_relevant_chunks("banana strawberry milkshake recipe", chunks)
    assert no_hits == []


def test_document_deduplication_and_ownership_isolation(rag_app):
    alice = rag_app.test_client()
    bob = rag_app.test_client()

    alice_csrf = alice.post(
        "/api/auth/register", json={"email": "alice_rag@example.com", "password": "Password123!"}
    ).get_json()["csrf_token"]
    bob_csrf = bob.post(
        "/api/auth/register", json={"email": "bob_rag@example.com", "password": "Password123!"}
    ).get_json()["csrf_token"]

    content = b"Askio enterprise RAG test document describing PostgreSQL indexing and BM25 citations."
    first_up = alice.post(
        "/api/upload",
        data={"file": (io.BytesIO(content), "notes.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": alice_csrf},
    )
    assert first_up.status_code == 200
    d1 = first_up.get_json()
    assert d1["deduplicated"] is False
    assert d1["chunk_count"] >= 1
    doc_id = d1["document_id"]

    # Uploading identical content again deduplicates cleanly
    dup_up = alice.post(
        "/api/upload",
        data={"file": (io.BytesIO(content), "notes_copy.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": alice_csrf},
    )
    assert dup_up.status_code == 200
    assert dup_up.get_json()["deduplicated"] is True
    assert dup_up.get_json()["document_id"] == doc_id

    # Bob cannot list, query, or delete Alice's document
    assert len(bob.get("/api/documents").get_json()["documents"]) == 0
    assert (
        bob.delete(f"/api/documents/{doc_id}", headers={"X-CSRF-Token": bob_csrf}).status_code == 404
    )
    bob_chat = bob.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "Summarize"}], "document_id": doc_id},
        headers={"X-CSRF-Token": bob_csrf},
    )
    assert bob_chat.status_code == 404


@patch("services.groq_service.Groq")
def test_chat_returns_document_citations(mock_groq_cls, rag_app):
    client = rag_app.test_client()
    csrf = client.post(
        "/api/auth/register", json={"email": "rag_user@example.com", "password": "Password123!"}
    ).get_json()["csrf_token"]

    up = client.post(
        "/api/upload",
        data={
            "file": (
                io.BytesIO(b"Deployment uses gunicorn with 2 workers and SQLAlchemy migrations."),
                "deploy.md",
            )
        },
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )
    doc_id = up.get_json()["document_id"]

    mock_inst = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = "Based on deploy.md (Page 1), it uses Gunicorn."
    mock_choice.message.tool_calls = None
    mock_comp = MagicMock()
    mock_comp.choices = [mock_choice]
    mock_comp.usage.prompt_tokens = 25
    mock_comp.usage.completion_tokens = 12
    mock_comp.usage.total_tokens = 37
    mock_inst.chat.completions.create.return_value = mock_comp
    mock_groq_cls.return_value = mock_inst

    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test1234567890"}):
        chat_res = client.post(
            "/api/chat",
            json={
                "messages": [{"role": "user", "content": "How does deployment work with gunicorn?"}],
                "document_id": doc_id,
            },
            headers={"X-CSRF-Token": csrf},
        )
        assert chat_res.status_code == 200
        body = chat_res.get_json()
        assert len(body["document_citations"]) >= 1
        assert body["document_citations"][0]["filename"] == "deploy.md"
        assert body["document_citations"][0]["page_number"] == 1
