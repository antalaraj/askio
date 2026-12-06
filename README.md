# Askio

Askio is a full stack AI chat application for streaming conversations, answering questions with optional web and local document context, and saving chats to a user account. Its React client talks to a modular Flask API, which uses Groq for model inference and can persist authenticated users’ conversations and document data in SQLite or PostgreSQL.

**Live demo:** [askio-ai.onrender.com](https://askio-ai.onrender.com) · **Repository:** [antalaraj/askio](https://github.com/antalaraj/askio)

## Features

- Stream assistant responses over Server-Sent Events, with tool status and source citations.
- Use Groq models through a curated model registry; optionally configure Tavily search, with DuckDuckGo, Google News RSS, and Wikipedia search fallbacks.
- Ask for weather information, calculations, or web page content through chat tools.
- Upload PDF, TXT, Markdown, CSV, and JSON documents for local BM25 retrieval and cited answers. Uploads are limited to 5 MB and PDFs to 50 pages.
- Start chatting without an account; conversations are stored in browser local storage. Register or sign in to save conversations and uploaded documents to the database, with support for importing local conversations.
- Use a responsive chat interface with light and dark themes, conversation management, message editing and regeneration, and Markdown/math rendering.
- Keep Python code execution disabled by default. It is intended to be enabled only in an isolated sandbox.

## Architecture and data flow

The frontend sends JSON requests to the Flask API. For a streamed chat, Flask validates the request and authentication context, builds the prompt, retrieves authorized document passages when requested, and calls Groq. The response returns as SSE events. When the user is authenticated, completed conversations, messages, uploaded documents, and usage records are stored through SQLAlchemy.

```mermaid
flowchart LR
    Browser[React + Vite] -->|JSON, SSE, cookies| API[Flask API]
    API --> Routes[Auth · Chat · Conversations · Documents · Health]
    Routes --> Services[Chat · Tools · Document retrieval]
    Services --> Groq[Groq API]
    Services --> Search[Optional Tavily / public search sources]
    Routes --> Data[SQLAlchemy repositories]
    Data --> DB[(SQLite or PostgreSQL)]
    Browser --> Local[Browser local storage]
```

The backend is organized as a modular monolith: route blueprints handle HTTP concerns, services implement chat and retrieval behavior, the Groq integration manages model requests and tool orchestration, and SQLAlchemy repositories isolate persistence. Authentication uses HttpOnly cookies and CSRF checks for authenticated mutations.

## Technology

- **Frontend:** React 18, Vite, Tailwind CSS 4, JavaScript, Vitest, React Testing Library.
- **Backend:** Python 3.11, Flask, Flask-CORS, Groq SDK, SQLAlchemy 2, Alembic, Gunicorn.
- **Storage:** Browser local storage for guest chats; SQLite by default or PostgreSQL with Psycopg for database persistence.
- **Retrieval and tools:** Local BM25, pypdf, Beautiful Soup, DuckDuckGo search, Google News RSS, Wikipedia, and Open-Meteo.

## Requirements

- Python 3.11
- Node.js 20 and npm
- A Groq API key for AI responses
- Docker Compose for the containerized deployment option

## Run locally

### Backend

```bash
cd backend
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Create `.env` from `.env.example` and set `GROQ_API_KEY`. SQLite is the default and the application initializes its schema on startup. To run database migrations explicitly:

```bash
alembic upgrade head
python app.py
```

The API listens on port 5000 by default.

### Frontend

In a second terminal:

```bash
cd frontend
npm ci
npm run dev
```

Vite serves the app at [http://localhost:5173](http://localhost:5173). Set `VITE_API_URL` in the frontend environment when the API is not at the configured default.

## Environment configuration

Backend settings are loaded from `backend/.env`. Never commit real credentials.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `GROQ_API_KEY` | For AI responses | — | Server-side Groq credential. |
| `GROQ_MODEL` | No | `qwen/qwen3.8-27b` | Default model. |
| `GROQ_TIMEOUT_SECONDS` | No | `35` | Groq request timeout. |
| `DATABASE_URL` | No | `sqlite:///askio.db` | SQLAlchemy database connection. |
| `DATABASE_URL_UNPOOLED` | No | — | Optional direct PostgreSQL URL for migrations and backups. |
| `FRONTEND_URL` | No | Local development origins | Comma-separated CORS allowlist. Set deployed frontend origins in production. |
| `TAVILY_API_KEY` | No | — | Enables Tavily search; fallback search sources are available without it. |
| `ENABLE_PYTHON_EXECUTION` | No | `false` | Keep disabled unless the backend runs in an isolated execution sandbox. |
| `FLASK_ENV` | No | `development` | Set to `production` for production cookie behavior. |
| `FLASK_DEBUG` | No | `false` | Flask development debugging. |
| `RATE_LIMIT_WINDOW_S` | No | `60` | Rate-limit window. |
| `RATE_LIMIT_MAX_REQUESTS` | No | `35` | Requests allowed per IP per window. |
| `PORT` | No | `5000` | Backend listen port. |
| `VITE_API_URL` | For non-default API URL | `http://localhost:5000` | Frontend API base URL, set at build time. |

See [docs/environment-variables.md](docs/environment-variables.md) for the complete configuration reference.

## API overview

The API is served under `/api`. Authenticated write requests use CSRF protection.

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | Health status. |
| `GET /api/models` | Available configured Groq models. |
| `POST /api/chat` | Non-streaming chat response. |
| `POST /api/chat/stream` | Streaming chat response using SSE. |
| `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me` | Account and session operations. |
| `/api/conversations` | List, create, rename, delete, and import authenticated conversations. |
| `/api/upload`, `/api/documents` | Upload, list, and delete authenticated documents. |

See the [API reference](docs/api-reference.md) for request formats and response events.

## Project structure

```text
askio/
├── backend/
│   ├── ai/              # Prompts and Groq integration
│   ├── core/            # Configuration, errors, logging, rate limiting
│   ├── db/              # SQLAlchemy models, repositories, sessions
│   ├── routes/          # Flask API blueprints
│   ├── security/        # Authentication and CSRF controls
│   ├── services/        # Chat, retrieval, and tool services
│   └── tests/           # Backend tests
├── frontend/
│   └── src/
│       ├── components/  # Chat and account interface
│       ├── hooks/       # Chat, conversation, and theme state
│       ├── services/    # API and streaming clients
│       └── tests/       # Frontend tests
├── docs/                # Architecture, API, deployment, and security guides
├── docker-compose.yml
└── render.yaml
```

## Tests

Backend tests use mocked Groq calls and do not require consuming API quota:

```bash
cd backend
python -m pytest -v tests/
```

Frontend checks:

```bash
cd frontend
npm ci
npm run lint
npm test
npm run build
```

See [docs/testing.md](docs/testing.md) for additional verification and audit commands.

## Deployment

### Docker Compose

Set `GROQ_API_KEY` in the environment, then run from the repository root:

```bash
docker compose up --build
```

The frontend is served at port 3000, the API at port 5000, and PostgreSQL data is stored in the `askio_pg_data` volume. Set a strong `POSTGRES_PASSWORD` for deployments beyond local development.

### Render

The included `render.yaml` defines a static frontend and a Flask/Gunicorn backend. Configure `GROQ_API_KEY` and a persistent PostgreSQL `DATABASE_URL` in Render, and ensure `FRONTEND_URL` contains the deployed frontend origin. See [docs/deployment.md](docs/deployment.md) for platform details and limitations.

## Further documentation

- [System architecture](docs/architecture.md)
- [API reference](docs/api-reference.md)
- [Environment variables](docs/environment-variables.md)
- [Database schema and migrations](docs/database-schema.md)
- [Security](docs/security.md)
- [RAG pipeline](docs/rag-pipeline.md)
- [Testing](docs/testing.md)
- [Deployment](docs/deployment.md)
- [Troubleshooting](docs/troubleshooting.md)

## License

No license file was verified in the repository. Contact the repository owner for licensing and reuse terms.
