# Testing & Quality Assurance

All automated tests mock Groq API calls (`unittest.mock.patch`) so CI and local runs consume **zero Groq quota** and require **₹0**.

## Running Backend Verification

```bash
cd backend
# Lint (Ruff)
.\venv\Scripts\python.exe -m ruff check app.py core ai db security routes services tests/

# Static Type Checking (Mypy)
.\venv\Scripts\python.exe -m mypy app.py core ai db security routes services

# Dependency Vulnerability Audit
.\venv\Scripts\python.exe -m pip_audit -r requirements.txt

# Reversible Alembic Migration Round-Trip
DATABASE_URL=sqlite:///test_mig.db alembic upgrade head
DATABASE_URL=sqlite:///test_mig.db alembic downgrade base
DATABASE_URL=sqlite:///test_mig.db alembic upgrade head

# Full Pytest Suite (API, Security, Auth/DB, Groq Reliability, RAG, SSE Streaming)
.\venv\Scripts\python.exe -m pytest -v tests/
```

## Running Frontend Verification

```bash
cd frontend
npm ci
npm run lint
npm test          # Vitest + React Testing Library
npm audit --audit-level=high
npm run build     # Vite production bundle & chunk check
```

## Test Coverage Areas

- **Security (`tests/test_security.py`):** System prompt stripping, strict CORS allowlist validation, SSRF IPv4/IPv6/metadata/redirect blocking, magic-byte upload checks, PDF page caps, default-disabled Python execution, rate limiting.
- **DB & Auth (`tests/test_db_and_auth.py`):** Registration, login, HttpOnly cookies, CSRF rejection (`403`), cross-user isolation (`404`), idempotent `localStorage` import, usage tracking.
- **Groq Reliability (`tests/test_groq_reliability.py`):** Active catalog resolution, non-chat exclusion, multi-key failover (`429`, `5xx`, quota exhaustion), `401`/`403` auth isolation without key rotation, all-keys-exhausted retry guidance, token-aware truncation.
- **IP Geolocation, Proxy Security & Reliability (`tests/test_location.py`):** Synthetic GeoLite2 MMDB binary fixtures (IPv4, IPv6, Ahmedabad, Mumbai, Delhi, missing city/coords), private/reserved IP rejection, `ProxyFix` spoofed `X-Forwarded-For` / trusted chain / direct / misconfigured proxy handling, zero raw-IP logging & HMAC cache privacy, atomic GeoLite2 updater & hot-reload under concurrent requests, expired DB behavior, automatic unauthenticated chat/weather context & `user_query` overrides.
- **RAG (`tests/test_rag.py`):** Chunk overlap/page metadata, BM25 relevance ranking, irrelevant-query threshold rejection, SHA-256 deduplication, document ownership isolation.
- **Streaming (`tests/test_streaming.py`):** SSE event flow (`message_start` -> `token` -> `usage` -> `message_complete`), multi-key streaming failover preserving conversation/tool context, and incomplete-stream discard protection.
- **Frontend (`src/tests/*.test.*`):** SSE parser, abort/error partial guards, `localStorage` backup & recovery, automatic IP location state initialization without browser GPS permissions, React UI component rendering & unobtrusive approximate location badge.
