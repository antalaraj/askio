# Environment Variables Reference

Never commit `.env` files containing real credentials to version control.

## Backend (`backend/.env`)

| Variable | Required | Default | Description |
|---|---|---|---|
| `GROQ_API_KEY` | **Yes** | — | Primary Groq API key (`gsk_...`). Stored strictly server-side. |
| `GROQ_MODEL` | No | `qwen/qwen3.8-27b` | Default verified Groq chat/tool model ID. |
| `GROQ_TIMEOUT_SECONDS` | No | `35` | Request timeout for Groq API calls in seconds. |
| `GROQ_API_KEYS` | No | `""` | Optional comma-separated authorized backup Groq keys (e.g., two additional keys) parsed by `GroqCredentialManager`. Fails over in order on HTTP `429`, exhausted quota, or transient `5xx`/`connection` errors; halts on `401`/`403` auth errors (leave empty for single-key operation). |
| `DATABASE_URL` | No | `sqlite:///askio.db` | Pooled SQLAlchemy URI (`postgresql+psycopg://...?sslmode=require` with least-privilege app role for Neon/Postgres). |
| `DATABASE_URL_UNPOOLED` | No | `""` | Direct/unpooled PostgreSQL URI for Alembic migrations and `pg_dump` backups (falls back to `DATABASE_URL` if unset). |
| `FRONTEND_URL` | Prod: **Yes** | Dev: `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated strict CORS allowlist (no wildcard `*` in production). |
| `FLASK_ENV` | No | `development` | Set to `production` in cloud/Docker deployments (enables `Secure; SameSite=None` cookies). |
| `FLASK_DEBUG` | No | `false` | Enables Flask Werkzeug debug mode when `true`; keep `false` outside local debugging. |
| `ENABLE_PYTHON_EXECUTION` | No | `false` | Must remain `false` unless running in a container/gVisor sandbox. |
| `TAVILY_API_KEY` | No | `""` | Optional Tavily Search key (zero-cost DuckDuckGo/RSS/Wikipedia work without it). |
| `RATE_LIMIT_WINDOW_S` | No | `60` | Per-worker sliding-window duration in seconds. |
| `RATE_LIMIT_MAX_REQUESTS` | No | `35` | Max requests per IP per window per worker. |
| `PORT` | No | `5000` | HTTP server port. |
| `WEB_CONCURRENCY` | No | `2` | Gunicorn worker process count (used by `gunicorn.conf.py`). |
| `GUNICORN_THREADS` | No | `4` | Gunicorn threads per gthread worker (used by `gunicorn.conf.py`). |

## Internal, Platform & Test-Only Variables

| Variable | Scope | Default | Notes |
|---|---|---|---|
| `GROQ_BASE_URL` | CI / Local Test Only | `""` | Overrides Groq endpoint for CI mock servers (`host.docker.internal`, `localhost`, `127.0.0.1`). Blocked in production unless using a `gsk_ci_` mock test key. |
| `RENDER` | Platform-Injected | `""` | Set to `true` automatically by Render; treated identically to `FLASK_ENV=production`. |
| `SECRET_KEY` | Reserved Config | `""` | Loaded into `AppSettings.secret_key`; runtime session auth uses DB-stored SHA-256 random tokens instead. |
| `TEST_DATABASE_URL` | Pytest Only | `""` | PostgreSQL URI used solely by `tests/test_postgres_integration.py`. |

## Frontend (`frontend/.env`)

| Variable | Required | Default | Description |
|---|---|---|---|
| `VITE_API_URL` | Prod: **Yes** | `http://localhost:5000` | Backend base URL baked at Vite build time (`https://askio-backend.onrender.com`). |
