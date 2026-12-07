# Askio System Architecture

Askio uses a **Modular Monolith** architecture to preserve deployment simplicity under a ₹0 budget while enforcing strict separation between HTTP routing, security boundaries, Groq AI orchestration, local RAG retrieval, and database persistence.

## High-Level Component Diagram

```mermaid
flowchart LR
    U["Browser Client (React 18 + Vite)"] -->|HTTPS JSON / SSE / Cookies| API["Flask App Factory (backend/app.py)"]
    API --> SEC["Security Layer (CORS, Rate Limiter, CSRF, Auth)"]
    API --> RT["Route Blueprints (auth, chat, conversations, documents, health)"]
    RT --> CS["Chat & Stream Service (services/chat_service.py)"]
    CS --> PB["Prompt Builder & Untrusted Boundaries (ai/prompts/*)"]
    CS --> GROQ["Groq-Only Client, Registry & Retries (ai/groq/*)"]
    CS --> TOOLS["Tool Orchestrator (Search, Weather, Calc, URL)"]
    RT --> DOC["Document & BM25 RAG Services (services/rag_service.py)"]
    RT --> REPO["Repositories (db/repositories.py)"]
    REPO --> DB[("PostgreSQL (Prod/Docker) or SQLite (Dev/CI)")]
    GROQ --> GROQAPI["Groq Cloud API (/openai/v1)"]
```

## Directory Structure

- `backend/core/`: Centralized `AppSettings`, normalized `AskioError` hierarchy, secret-redacting structured JSON logger, and bounded sliding-window rate limiter.
- `backend/security/`: HttpOnly cookie session loader, `scrypt` password hashing, and CSRF validation.
- `backend/db/`: SQLAlchemy 2.0 ORM models, engine/session factory, repository functions, and Alembic migrations (`backend/alembic/`).
- `backend/ai/prompts/`: Trusted backend-only `SYSTEM_PROMPT`, untrusted document/tool data wrappers, and token-aware conversation truncation.
- `backend/ai/groq/`: Groq credential manager, live model capability registry, request builder, response parser, retry policy, usage tracker, and tool orchestrator.
- `backend/services/`: Application services (`chat_service.py`, `location_service.py`, `geoip_updater.py`, `rag_service.py`, `document_service.py`, `search_service.py`, `url_service.py`, `weather_service.py`, `calculator_service.py`, `code_executor_service.py`). See [location-intelligence.md](location-intelligence.md) for IP geolocation & proxy design.
- `backend/routes/`: Thin Flask blueprints (`health_bp`, `auth_bp`, `conversations_bp`, `chat_bp`, `documents_bp`).
- `frontend/src/`: React components, `useChat`/`useConversations`/`useTheme` hooks, `authService.js`/`chatService.js` SSE + CSRF clients, `storage.js` backup helpers, and Vitest specs.
