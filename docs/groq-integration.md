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

## Credential, Quota & Failover Governance

- **Primary & Authorized Backup Keys:** `GROQ_API_KEY` is always tried first, followed in order by optional comma-separated authorized credentials in `GROQ_API_KEYS` (e.g., two additional keys) via `GroqCredentialManager`. Raw keys are never logged or exposed (only 8-char SHA-256 fingerprints appear in logs).
- **Ordered Failover:** When a credential encounters an HTTP `429` rate limit, exhausted quota, or temporary `5xx`/connection failure, `services/chat_service.py` fails over cleanly to the next configured key (at most once per key per turn), preserving conversation history, tool outputs, and SSE streaming (when no output tokens have been emitted yet).
- **Auth Separation & Hard Stop:** `401`/`403` authentication/authorization failures are handled separately — `mark_auth_failure()` flags the credential and halts immediately (`groq_auth_failed`) without rotating invalid credentials.
- **Usage Integrity:** Keys must belong to legitimately authorized credentials within their individual permitted usage — never configure extra keys to circumvent provider rate limits or account restrictions.
- **Retries & All-Keys-Exhausted Guidance:** When no backup key remains, `ai/groq/retry_policy.py` retries transient connection/timeout/`5xx` errors up to 2 times (`0.4s`, `0.8s`), while exhausted keys return a clear `429` or `503` error with retry guidance.
- **Token-Aware Truncation:** `ai/prompts/prompt_builder.py` guarantees the backend system prompt, untrusted document excerpts, and latest user message always fit inside `model.context_window - model.max_output_tokens - 2000`.
