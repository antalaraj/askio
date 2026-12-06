import os
import sys
from unittest.mock import MagicMock, patch

import httpx
import pytest
from groq import APITimeoutError, AuthenticationError, RateLimitError

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from ai.groq.client import GroqCredentialManager, create_groq_client
from ai.groq.errors import normalize_groq_exception
from ai.groq.model_capabilities import is_excluded_non_chat_model
from ai.groq.model_registry import resolve_groq_model
from ai.groq.retry_policy import call_with_bounded_retry, is_retryable_groq_error
from ai.prompts.prompt_builder import sanitize_and_truncate_messages


def test_excluded_non_chat_models_rejected():
    assert is_excluded_non_chat_model("whisper-large-v3") is True
    assert is_excluded_non_chat_model("canopylabs/orpheus-v1-english") is True
    assert is_excluded_non_chat_model("openai/gpt-oss-safeguard-20b") is True
    assert is_excluded_non_chat_model("allam-2-7b") is True
    assert is_excluded_non_chat_model("qwen/qwen3.8-27b") is False

    with pytest.raises(ValueError):
        resolve_groq_model(MagicMock(), "whisper-large-v3")


def test_deprecated_model_resolves_only_within_verified_groq_catalog():
    fake_client = MagicMock()
    m1 = MagicMock(id="qwen/qwen3.8-27b", active=True)
    m2 = MagicMock(id="openai/gpt-oss-120b", active=True)
    fake_client.models.list.return_value = MagicMock(data=[m1, m2])

    resolved = resolve_groq_model(fake_client, "llama-3.3-70b-versatile")
    assert resolved.model_id == "qwen/qwen3.8-27b"
    assert resolved.context_window == 131072


def test_bounded_retry_and_quota_exhaustion_hard_stop():
    attempts = {"n": 0}

    def transient_then_ok():
        attempts["n"] += 1
        if attempts["n"] < 3:
            req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
            raise APITimeoutError(request=req)
        return "ok"

    assert call_with_bounded_retry(transient_then_ok, max_retries=2, sleep_fn=lambda _: None) == "ok"
    assert attempts["n"] == 3

    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp_429 = httpx.Response(429, request=req)
    quota_err = RateLimitError(
        "Rate limit reached: tokens per day (TPD) quota exceeded",
        response=resp_429,
        body={"error": {"message": "tokens per day quota exceeded"}},
    )
    assert is_retryable_groq_error(quota_err) is False
    norm = normalize_groq_exception(quota_err)
    assert norm.code == "groq_quota_exhausted"
    assert norm.status_code == 429

    resp_401 = httpx.Response(401, request=req)
    auth_err = AuthenticationError("bad key", response=resp_401, body={})
    assert is_retryable_groq_error(auth_err) is False


def test_token_aware_truncation_preserves_system_and_latest_user():
    long_msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": "word " * 300} for i in range(10)]
    long_msgs.append({"role": "user", "content": "Final question?"})

    trimmed = sanitize_and_truncate_messages(long_msgs, max_context_tokens=2000)
    assert trimmed[0]["role"] == "system"
    assert trimmed[-1] == {"role": "user", "content": "Final question?"}
    assert len(trimmed) < len(long_msgs) + 1


def test_credential_manager_single_key_primary():
    mgr = GroqCredentialManager(primary_key="gsk_primary_1234567890", optional_keys_csv="gsk_secondary_1234567890")
    assert mgr.select_key() == "gsk_primary_1234567890"
    summary = mgr.health_summary()
    assert len(summary) == 2
    assert "gsk_" not in str(summary)


def test_strict_groq_only_no_other_ai_provider_sdks():
    """Verify zero non-Groq AI inference SDKs exist in dependencies or imports."""
    backend_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    req_text = open(os.path.join(backend_root, "requirements.txt"), encoding="utf-8").read().lower()
    lock_text = open(os.path.join(backend_root, "requirements.lock"), encoding="utf-8").read().lower()
    forbidden = ("openai", "anthropic", "google-generativeai", "google-genai", "mistralai", "cohere", "xai-sdk")
    for pkg in forbidden:
        assert pkg not in req_text
        assert pkg not in lock_text


def test_groq_base_url_override_restricted_to_ci_or_dev():
    fake_cls = MagicMock()
    # Arbitrary external base URL blocked even outside production
    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_prod_key_1234567890", "GROQ_BASE_URL": "https://evil.example.com", "FLASK_ENV": "development"}):
        with pytest.raises(ValueError):
            create_groq_client(client_cls=fake_cls)

    # Localhost mock blocked in production when using a non-CI key
    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_prod_key_1234567890", "GROQ_BASE_URL": "http://127.0.0.1:18080", "FLASK_ENV": "production"}):
        with pytest.raises(ValueError):
            create_groq_client(client_cls=fake_cls)

    # CI mock key allowed in Docker CI with FLASK_ENV=production
    with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_ci_mock_test_key_1234567890", "GROQ_BASE_URL": "http://host.docker.internal:18080", "FLASK_ENV": "production"}):
        create_groq_client(client_cls=fake_cls)
        fake_cls.assert_called_with(api_key="gsk_ci_mock_test_key_1234567890", timeout=35.0, base_url="http://host.docker.internal:18080")

