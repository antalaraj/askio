import os
import sys
from unittest.mock import MagicMock, patch

import httpx
import pytest
from groq import (
    APITimeoutError,
    AuthenticationError,
    InternalServerError,
    PermissionDeniedError,
    RateLimitError,
)

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from ai.groq.client import GroqCredentialManager, create_groq_client
from ai.groq.errors import AllGroqKeysExhaustedError, normalize_groq_exception
from ai.groq.model_capabilities import is_excluded_non_chat_model
from ai.groq.model_registry import resolve_groq_model
from ai.groq.retry_policy import call_with_bounded_retry, is_retryable_groq_error
from ai.prompts.prompt_builder import sanitize_and_truncate_messages
from services.chat_service import generate_chat_response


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


def _mock_completion(text: str):
    choice = MagicMock()
    choice.message.content = text
    choice.message.tool_calls = None
    comp = MagicMock()
    comp.choices = [choice]
    comp.usage.prompt_tokens = 12
    comp.usage.completion_tokens = 6
    comp.usage.total_tokens = 18
    return comp


def test_credential_manager_parses_two_additional_keys_in_order():
    mgr = GroqCredentialManager(
        primary_key="gsk_primary_1234567890",
        optional_keys_csv=" gsk_backup1_1234567890 , , gsk_primary_1234567890, gsk_backup2_1234567890 ",
    )
    assert mgr.ordered_keys() == [
        "gsk_primary_1234567890",
        "gsk_backup1_1234567890",
        "gsk_backup2_1234567890",
    ]
    assert "gsk_" not in mgr.key_label("gsk_backup1_1234567890")
    assert "gsk_" not in str(mgr.health_summary())


def test_multi_key_failover_on_429_and_5xx_preserves_context():
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    rate_err = RateLimitError("Rate limit exceeded", response=httpx.Response(429, request=req), body={})
    srv_err = InternalServerError("Service unavailable", response=httpx.Response(503, request=req), body={})

    c1, c2, c3 = MagicMock(), MagicMock(), MagicMock()
    c1.chat.completions.create.side_effect = rate_err
    c2.chat.completions.create.side_effect = srv_err
    c3.chat.completions.create.return_value = _mock_completion("Answered cleanly by third key.")
    client_cls = MagicMock(side_effect=[c1, c2, c3])

    msgs = [
        {"role": "user", "content": "Remember token BLUE-42"},
        {"role": "assistant", "content": "Noted BLUE-42."},
        {"role": "user", "content": "What was my token?"},
    ]

    with patch.dict(
        os.environ,
        {
            "GROQ_API_KEY": "gsk_primary_1234567890",
            "GROQ_API_KEYS": "gsk_backup1_1234567890,gsk_backup2_1234567890",
        },
    ):
        payload, status = generate_chat_response(msgs, groq_client_cls=client_cls)

    assert status == 200
    assert payload["content"] == "Answered cleanly by third key."
    assert [c.kwargs["api_key"] for c in client_cls.call_args_list] == [
        "gsk_primary_1234567890",
        "gsk_backup1_1234567890",
        "gsk_backup2_1234567890",
    ]
    # Exact conversation history preserved on failover attempt
    sent_msgs = c3.chat.completions.create.call_args.kwargs["messages"]
    assert any("Remember token BLUE-42" in m.get("content", "") for m in sent_msgs)
    assert any("What was my token?" in m.get("content", "") for m in sent_msgs)


def test_auth_errors_401_and_403_stop_immediately_without_key_rotation():
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    err_401 = AuthenticationError("Invalid API key", response=httpx.Response(401, request=req), body={})
    err_403 = PermissionDeniedError("Forbidden key", response=httpx.Response(403, request=req), body={})

    for auth_exc, expected_status in [(err_401, 401), (err_403, 403)]:
        c1 = MagicMock()
        c1.chat.completions.create.side_effect = auth_exc
        client_cls = MagicMock(return_value=c1)

        with patch.dict(
            os.environ,
            {
                "GROQ_API_KEY": "gsk_invalid_1234567890",
                "GROQ_API_KEYS": "gsk_backup1_1234567890,gsk_backup2_1234567890",
            },
        ):
            with pytest.raises(type(auth_exc)) as raised:
                generate_chat_response([{"role": "user", "content": "Hello"}], groq_client_cls=client_cls)

        assert client_cls.call_count == 1
        norm = normalize_groq_exception(raised.value)
        assert norm.status_code == expected_status
        assert norm.code == "groq_auth_failed"

    # Failover on 429 to key 2 which then hits 403 must halt at key 2 without trying key 3
    rate_err = RateLimitError("429", response=httpx.Response(429, request=req), body={})
    c_rate, c_forbidden, c_unused = MagicMock(), MagicMock(), MagicMock()
    c_rate.chat.completions.create.side_effect = rate_err
    c_forbidden.chat.completions.create.side_effect = err_403
    client_cls_mixed = MagicMock(side_effect=[c_rate, c_forbidden, c_unused])
    with patch.dict(
        os.environ,
        {
            "GROQ_API_KEY": "gsk_primary_1234567890",
            "GROQ_API_KEYS": "gsk_bad_second_1234567890,gsk_unused3_1234567890",
        },
    ):
        with pytest.raises(PermissionDeniedError):
            generate_chat_response([{"role": "user", "content": "Hello"}], groq_client_cls=client_cls_mixed)
    assert client_cls_mixed.call_count == 2
    c_unused.chat.completions.create.assert_not_called()


def test_all_keys_exhausted_returns_clear_retry_guidance():
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    quota_err = RateLimitError(
        "Rate limit reached: tokens per day (TPD) quota exceeded",
        response=httpx.Response(429, request=req),
        body={},
    )
    c1, c2, c3 = MagicMock(), MagicMock(), MagicMock()
    c1.chat.completions.create.side_effect = quota_err
    c2.chat.completions.create.side_effect = quota_err
    c3.chat.completions.create.side_effect = quota_err
    client_cls = MagicMock(side_effect=[c1, c2, c3])

    with patch.dict(
        os.environ,
        {
            "GROQ_API_KEY": "gsk_primary_1234567890",
            "GROQ_API_KEYS": "gsk_backup1_1234567890,gsk_backup2_1234567890",
        },
    ):
        with pytest.raises(AllGroqKeysExhaustedError) as raised:
            generate_chat_response([{"role": "user", "content": "Hello"}], groq_client_cls=client_cls)

    norm = normalize_groq_exception(raised.value)
    assert norm.status_code == 429
    assert norm.code == "groq_quota_exhausted"
    assert "All 3 configured Groq API keys" in norm.message
    assert "try again" in norm.message.lower()

    # 5xx exhaustion across all 3 keys without waiting on sleep
    srv_err = InternalServerError("Upstream 503", response=httpx.Response(503, request=req), body={})
    c4, c5, c6 = MagicMock(), MagicMock(), MagicMock()
    for c in (c4, c5, c6):
        c.chat.completions.create.side_effect = srv_err
    client_cls_5xx = MagicMock(side_effect=[c4, c5, c6])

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
        with pytest.raises(AllGroqKeysExhaustedError) as raised_5xx:
            generate_chat_response([{"role": "user", "content": "Hello"}], groq_client_cls=client_cls_5xx)

    norm_5xx = normalize_groq_exception(raised_5xx.value)
    assert norm_5xx.status_code == 503
    assert norm_5xx.code == "groq_service_unavailable"
    assert "all 3 configured credentials" in norm_5xx.message.lower()

