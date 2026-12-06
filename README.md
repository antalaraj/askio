# Askio – Enterprise AI Chat Assistant

> **Your AI. Your Answers. Askio.**

**Askio** is a production-hardened, full-stack conversational AI platform built on a **Groq-only** inference architecture under a strict **₹0 infrastructure & tooling budget**. It pairs a React 18 + Vite + Tailwind CSS v4 frontend with a modular-monolith Python/Flask backend, real-time Server-Sent Events (SSE) token streaming, free local BM25 document RAG, SQLAlchemy + Alembic persistence, and HttpOnly cookie authentication.

**Live Demo:** [https://askio-ai.onrender.com/](https://askio-ai.onrender.com/) · **Source Code:** [https://github.com/antalaraj/askio](https://github.com/antalaraj/askio)

---

## Core Capabilities

- **Strictly Groq-Only AI Engine:** Uses the official `groq` Python SDK with a verified free-tier model registry (`qwen/qwen3.8-27b`, `openai/gpt-oss-120b`, `openai/gpt-oss-20b`), token-aware history truncation, bounded transient retries, and clean quota-exhaustion handling (zero external AI providers or paid fallbacks).
- **Real-Time SSE Streaming:** `POST /api/chat/stream` streams live tool status (`tool_start`, `tool_result`), source citations (`source`), and tokens (`token`), with `AbortController` cancellation and safeguards preventing incomplete answers from saving to the database.
- **Controlled Tool Execution:**
  - **Web Search:** Optional Tavily API or zero-cost DuckDuckGo (`ddgs`), Google News RSS, and Wikipedia API fallback with clickable citations.
  - **Live Weather & Geolocation:** Open-Meteo real-time forecasts using city parsing, browser geolocation, or client IP lookup.
  - **Safe AST Calculator:** Isolated AST math evaluator supporting percentages, trig, logs, and statistics.
  - **SSRF-Hardened URL Reader:** DNS + IP validation, IPv6-mapped IPv4 unwrapping, pinned socket IP requests, 3-hop redirect revalidation, and 2 MB streaming caps.
  - **Python Sandbox Policy:** Public execution is **disabled by default** (`ENABLE_PYTHON_EXECUTION=false`) on shared/free hosting because AST blocklists alone do not enforce container-level isolation.
- **Zero-Cost Local Document RAG:** Extracts PDF (max 50 pages), TXT, MD, CSV, and JSON after magic-byte/MIME validation, chunks pages (`800` chars / `150` overlap), deduplicates via SHA-256, retrieves top-5 relevant passages via local BM25 (`min_score = 0.15`), and attaches page-level citations.
- **Persistence & Safe LocalStorage Migration:** Works immediately for guests via `localStorage` and supports optional HttpOnly cookie accounts + CSRF protection with atomic, backup-first migration to PostgreSQL or SQLite (`POST /api/conversations/import`).

---

## Quick Start (Local Development — ₹0)

### 1. Backend
```bash
cd backend
python -m venv venv
# Windows: .\venv\Scripts\activate  |  Linux/macOS: source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # Add your GROQ_API_KEY
alembic upgrade head
python app.py
```

### 2. Frontend
```bash
cd frontend
npm ci
npm run dev
```

### 3. Self-Hosted Full Stack (Docker + Persistent PostgreSQL)
```bash
GROQ_API_KEY=gsk_your_key docker compose up --build
```
Frontend runs at `http://localhost:3000`, backend at `http://localhost:5000`, PostgreSQL 16 persists to volume `askio_pg_data`.

---

## Documentation Index

- [Architecture](docs/architecture.md)
- [System Design](docs/system-design.md)
- [API Reference](docs/api-reference.md)
- [Database Schema & Migration](docs/database-schema.md)
- [Groq Integration](docs/groq-integration.md)
- [Security Architecture](docs/security.md)
- [RAG Pipeline](docs/rag-pipeline.md)
- [Deployment Guide](docs/deployment.md)
- [Testing & QA](docs/testing.md)
- [Environment Variables](docs/environment-variables.md)
- [Troubleshooting](docs/troubleshooting.md)
