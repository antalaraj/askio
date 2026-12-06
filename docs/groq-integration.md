# Groq-Only Integration Architecture

## Strict Provider Policy
Askio exclusively uses the **Groq Cloud API** (`groq` Python SDK). There are **no** OpenAI, Anthropic, Gemini, xAI Grok, DeepSeek, or Mistral clients, and **no** paid model switching or cross-provider fallbacks.

## Verified Production Chat Models (`2026-12-06`)

Validated directly via `GET /openai/v1/models` on the zero-cost developer account:

| Model ID | Context Window | Max Output Budget | Tool Calling | Streaming | Status |
|---|---|---|---|---|---|
| `qwen/qwen3.8-27b` | 131,072 | 4,096 | Yes | Yes | **Default** |
| `openai/gpt-oss-120b` | 131,072 | 4,096 | Yes | Yes | Active |
| `openai/gpt-oss-20b` | 131,072 | 4,096 | Yes | Yes | Active |

**Excluded Models:** Audio models (`whisper-*`, `canopylabs/orpheus-*`), safety classifiers (`llama-prompt-guard-*`, `openai/gpt-oss-safeguard-20b`), and low-context `allam-2-7b` (`4,096` ctx) are blocked from chat orchestration in `ai/groq/model_capabilities.py`. Previously referenced models unavailable on the account (`/models`) are not hardcoded as fallbacks.

## Credential, Quota & Retry Governance

- **Single-Key Primary:** `GROQ_API_KEY` is used by default (`GroqCredentialManager`).
- **Optional Multi-Credential Support:** `GROQ_API_KEYS` is optional for separate user/project credentials and **never** rotates keys on `429` quota exhaustion to bypass Groq rate limits.
- **Retries & Hard Stop:** `ai/groq/retry_policy.py` retries transient `APIConnectionError`, `APITimeoutError`, and `5xx` responses up to 2 times with exponential backoff (`0.4s`, `0.8s`). Quota exhaustion (`429` TPD/RPD/quota messages) and `401` auth failures **stop immediately** with normalized user errors (`groq_quota_exhausted`, `groq_auth_failed`).
- **Token-Aware Truncation:** `ai/prompts/prompt_builder.py` guarantees the backend system prompt, untrusted document excerpts, and latest user message always fit inside `model.context_window - model.max_output_tokens - 2000`.
