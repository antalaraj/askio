# Askio

Askio is a full-stack AI chat application with a React and Vite frontend and a modular Flask API. It streams answers from Groq, can use web and local document context, and supports guest chats as well as accounts with database-backed conversations.

**Live demo:** [askio-ai.onrender.com](https://askio-ai.onrender.com) · **Source:** [antalaraj/askio](https://github.com/antalaraj/askio)

## Features

- **Streaming chat:** Server-Sent Events (SSE) stream responses, tool activity, usage, and citations to the browser.
- **Groq models:** A curated catalog of supported chat and tool models, authorized-key failover for transient provider failures, and a verified Groq model fallback for malformed tool-call responses.
- **Chat tools:** Web search through optional Tavily with DuckDuckGo, Google News RSS, and Wikipedia fallbacks; weather, calculations, and guarded web-page retrieval.
- **Document Q&A:** Upload PDF, TXT, Markdown, CSV, and JSON files for local BM25 retrieval with page-aware citations. Uploads are limited to 5 MB and PDFs to 50 pages.
- **Guest and account storage:** Guests keep conversations in browser local storage. Signed-in users can save conversations and documents to SQLite or PostgreSQL; local conversations can be imported into an account.
- **Approximate location context:** Askio can derive coarse IP-based location context without asking for browser GPS permission. It uses a local GeoLite2 City database and free external lookup fallbacks when city-level data is unavailable.
- **Chat interface:** Responsive layout, light and dark themes, conversation management, message editing and regeneration, and Markdown and math rendering.

## Architecture

Askio is a modular monolith. Flask blueprints handle HTTP and security concerns; services coordinate chat, tools, location, and document retrieval; SQLAlchemy repositories manage persisted account data.

```mermaid
flowchart LR
    Browser["React + Vite"] -->|JSON, cookies, SSE| API["Flask API"]
    Browser --> Guest["Guest chats: browser local storage"]
    API --> Security["CORS, sessions, CSRF, rate limits"]
    API --> Routes["Auth, chat, conversations, documents, health"]
    Routes --> Chat["Chat and tool orchestration"]
    Chat --> Groq["Groq API"]
    Chat --> Tools["Search, weather, calculator, URL retrieval"]
    Routes --> RAG["Local BM25 document retrieval"]
    Routes --> Location["Approximate IP location"]
    Routes --> DBLayer["SQLAlchemy repositories"]
    DBLayer --> DB[("SQLite or PostgreSQL")]
    Location --> GeoLite["Local GeoLite2 City database"]
    Location -. "City fallback when needed" .-> GeoLookup["ipinfo.io, ipwho.is, ipapi.co"]
```

The API supports both JSON chat responses and SSE streaming. Authenticated mutations use cookie sessions and CSRF checks. Guest conversations remain in the browser; signed-in conversations, messages, documents, and usage records are stored in the configured database.

## Technology

| Area | Stack |
|---|---|
| Frontend | React 18, Vite, Tailwind CSS 4, JavaScript |
| Backend | Python 3.11, Flask, Groq SDK, SQLAlchemy 2, Alembic |
| Database | SQLite by default; PostgreSQL supported |
| Retrieval and tools | Local BM25, pypdf, Beautiful Soup, DuckDuckGo search, Google News RSS, Wikipedia, Open-Meteo |
| Tests | Pytest, Ruff, Mypy, Vitest, React Testing Library |

## Requirements

- Python 3.11
- Node.js 20 and npm
- A Groq API key for AI responses
- Docker Compose for the containerized deployment option

## Run locally

### Backend

From the repository root:

```bash
cd backend
python -m venv .venv
# PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -c requirements.lock -r requirements.txt
```

Copy `backend/.env.example` to `backend/.env` (PowerShell: `Copy-Item .env.example .env`; macOS/Linux: `cp .env.example .env`) and set `GROQ_API_KEY`. SQLite is the default database. From the `backend` directory, apply migrations and start the API:

```bash
alembic upgrade head
python app.py
```

The API listens on port `5000` by default.

### Frontend

In a second terminal, from the repository root:

```bash
cd frontend
npm ci
npm run dev
```

Vite serves the app at [http://localhost:5173](http://localhost:5173). The example frontend configuration points to the local API at `http://localhost:5000`; copy `frontend/.env.example` to `frontend/.env` if you need to set `VITE_API_URL`.

## Configuration

Backend settings are loaded from `backend/.env`. Keep credentials server-side and out of version control. These are the most commonly used settings; see the [environment variable reference](docs/environment-variables.md) for the full list.

| Variable | Default | Purpose |
|---|---|---|
| `GROQ_API_KEY` | — | Required for model responses. |
| `GROQ_MODEL` | `qwen/qwen3.8-27b` | Default verified Groq chat model. |
| `GROQ_API_KEYS` | Empty | Optional comma-separated, authorized backup Groq keys for ordered failure handling. Do not use key rotation to bypass provider limits. |
| `DATABASE_URL` | `sqlite:///askio.db` | SQLAlchemy database URL. Use PostgreSQL for a persistent production database. |
| `DATABASE_URL_UNPOOLED` | Empty | Optional direct PostgreSQL URL for migrations and database backups. |
| `FRONTEND_URL` | Local development origins | Comma-separated CORS allowlist; set the deployed frontend origin in production. |
| `TAVILY_API_KEY` | Empty | Optional Tavily search integration. |
| `MAXMIND_ACCOUNT_ID`, `MAXMIND_LICENSE_KEY` | Empty | Optional credentials for downloading or refreshing the GeoLite2 City database. |
| `GEOLITE2_DB_PATH` | System temporary directory | Optional path for the GeoLite2 `.mmdb` file, stored outside the repository. |
| `IPINFO_TOKEN` | Empty | Optional token for the ipinfo.io IP-location fallback. |
| `TRUSTED_PROXY_COUNT` | `0` locally; `1` on Render | Number of trusted reverse-proxy hops. Match this to the actual deployment path. |
| `ENABLE_PYTHON_EXECUTION` | `false` | Leave disabled unless the backend runs in an isolated OS/container sandbox. |
| `FLASK_ENV` | `development` | Use `production` for deployment. |
| `PORT` | `5000` | Backend listen port. |
| `VITE_API_URL` | `http://localhost:5000` | Frontend API base URL, read at build time. |

### Location data and privacy

Location is approximate and can be inaccurate for VPN, proxy, and mobile networks. Askio does not log, store, return, or send raw IP addresses to Groq. When the local GeoLite2 database cannot resolve city-level information, the configured fallback may send the public client IP to ipinfo.io, ipwho.is, or ipapi.co to obtain an approximate location. See the [location architecture](docs/location-intelligence.md) for details.

## API overview

The API is served under `/api`. Authenticated state-changing requests require the `X-CSRF-Token` header.

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | Liveness, provider/model status, active tools, and approximate location context. |
| `GET /api/models` | Curated available Groq chat models and capabilities. |
| `GET /api/location/current`, `GET /api/location/resolve` | Current server-resolved approximate location. |
| `POST /api/chat` | Non-streaming chat response. |
| `POST /api/chat/stream` | SSE chat response. |
| `/api/auth/*` | Register, log in or out, and inspect the current session. |
| `/api/conversations` | List, create, rename, delete, and import authenticated conversations. |
| `/api/upload`, `/api/documents` | Upload, list, and delete authenticated documents. |

See the [API reference](docs/api-reference.md) for request and response formats, including SSE events.

## Tests and CI

The GitHub Actions workflow runs backend linting and type checks, dependency audits, reversible SQLite migrations, the Pytest suite, PostgreSQL integration checks, Docker Compose and Playwright verification, plus frontend linting, tests, audit, and production build.

Backend test and quality commands (install the verification tools first if needed):

```bash
cd backend
python -m pip install pytest ruff mypy pip-audit
ruff check app.py core ai db security routes services tests/
mypy app.py core ai db security routes services
pip-audit -r requirements.lock
pytest -v tests/
```

Frontend checks:

```bash
cd frontend
npm ci
npm run lint
npm test
npm audit --audit-level=high
npm run build
```

See [docs/testing.md](docs/testing.md) and the [CI workflow](.github/workflows/ci.yml) for details. Backend tests mock Groq calls; they do not require live model requests.

## Deployment

### Docker Compose

From the repository root, set `GROQ_API_KEY` and start the stack:

```bash
docker compose up --build
```

Docker Compose runs PostgreSQL 16, the Flask/Gunicorn API, and the built frontend. The frontend is served on port `3000`, the API on port `5000`, and PostgreSQL data uses the `askio_pg_data` volume. Set a strong `POSTGRES_PASSWORD` outside local development.

### Render

The included `render.yaml` defines a static frontend and a Flask/Gunicorn backend. Configure `GROQ_API_KEY`, a suitable persistent PostgreSQL `DATABASE_URL`, and the deployed frontend origin in `FRONTEND_URL`. Review the [deployment guide](docs/deployment.md) for startup behavior, GeoLite2 setup, and free-tier storage and availability limitations.

## Security

- Production CORS uses an explicit origin allowlist. Account sessions use HttpOnly cookies, scrypt password hashes, and CSRF validation for authenticated mutations.
- URL retrieval validates destinations and redirects to reduce SSRF risk. Uploaded files are type-checked and bounded by size and PDF page limits.
- API credentials stay on the backend and are redacted from logs. Python execution is disabled by default and requires an isolated execution environment to enable safely.
- The in-memory rate limiter applies per backend worker; it is not shared across multiple workers or instances.

See the [security guide](docs/security.md) for implementation details.

## Further documentation

- [System architecture](docs/architecture.md)
- [Request lifecycle and system design](docs/system-design.md)
- [Groq integration and failover](docs/groq-integration.md)
- [Approximate location intelligence](docs/location-intelligence.md)
- [API reference](docs/api-reference.md)
- [Environment variables](docs/environment-variables.md)
- [Database schema and migrations](docs/database-schema.md)
- [Security](docs/security.md)
- [RAG pipeline](docs/rag-pipeline.md)
- [Testing](docs/testing.md)
- [Deployment](docs/deployment.md)
- [Troubleshooting](docs/troubleshooting.md)

## License

No license file is present in the repository. Contact the repository owner for licensing and reuse terms.
