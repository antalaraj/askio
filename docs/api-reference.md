# Askio API Reference

All `/api/*` responses include `X-Request-ID` and `Cache-Control: no-store`. Cookie-authenticated mutating requests (`POST`, `PATCH`, `DELETE`) require header `X-CSRF-Token`.

## Health & Models

### `GET /api/health`
Returns liveness, provider status (`"groq"`), configured model, active tools, and the automatic IP-derived canonical `location` payload (`ip_geolocation` or `unavailable`, without exposing raw IP addresses).

### `GET /api/location/current` & `GET /api/location/resolve`
Returns the server-resolved canonical approximate location from the trusted incoming request IP (`country`, `country_code`, `state_or_region`, `district`, `city`, `latitude`, `longitude`, `timezone`, `accuracy_radius_km`, `source`, `confidence`, `detected_at`). User-supplied `?ip=` or coordinate override query parameters are ignored.

### `GET /api/models`
Returns curated free-tier Groq chat models (`qwen/qwen3.8-27b`, `openai/gpt-oss-120b`, `openai/gpt-oss-20b`) with context window and capability flags.

---

## Authentication

| Endpoint | Method | Auth | Request Body | Response |
|---|---|---|---|---|
| `/api/auth/register` | `POST` | Public | `{ "email", "password", "name?" }` | `201` `{ authenticated, user, csrf_token }` + `HttpOnly` cookie |
| `/api/auth/login` | `POST` | Public | `{ "email", "password" }` | `200` `{ authenticated, user, csrf_token }` + `HttpOnly` cookie |
| `/api/auth/logout` | `POST` | CSRF if authed | `{}` | `200` `{ authenticated: false, user: null }` |
| `/api/auth/me` | `GET` | Optional | — | `200` `{ authenticated, user, csrf_token? }` |

---

## Conversations & LocalStorage Migration

| Endpoint | Method | Auth | Description |
|---|---|---|---|
| `/api/conversations` | `GET` | Required | Lists owned conversations with completed messages |
| `/api/conversations` | `POST` | Required + CSRF | Creates `{ "title" }` (`201`) |
| `/api/conversations/<id>` | `PATCH` | Required + CSRF | Renames owned conversation (`404` if unowned) |
| `/api/conversations/<id>` | `DELETE` | Required + CSRF | Deletes owned conversation (`404` if unowned) |
| `/api/conversations/import` | `POST` | Required + CSRF | Atomic idempotent import `{ "conversations": [...] }` (`<= 200` batch) |

---

## Documents (RAG)

- `POST /api/upload`: `multipart/form-data` with `file` (`.pdf`, `.txt`, `.md`, `.csv`, `.json`, max 5 MB, max 50 PDF pages). Persists deduplicated SHA-256 chunks when authenticated.
- `GET /api/documents`: Lists authenticated user's uploaded documents.
- `DELETE /api/documents/<doc_id>`: Deletes owned document and cascaded chunks.

---

## Chat & SSE Streaming

### `POST /api/chat`
Synchronous JSON chat endpoint accepting `{ messages, client_info?, document_context?, document_id?, conversation_id? }`. Server-resolved GeoLite2 IP location context is attached automatically on every request (client IP/location overrides are ignored).

### `POST /api/chat/stream`
Server-Sent Events (`text/event-stream`) streaming typed events:
- `message_start`: `{ request_id, model, conversation_id }`
- `tool_start`: `{ tool, iteration }`
- `tool_result`: `{ tool, status }`
- `source`: `{ sources, document_citations }`
- `token`: `{ delta }`
- `usage`: `{ prompt_tokens, completion_tokens, total_tokens }`
- `message_complete`: Full finalized turn `{ role, content, model, tools_used, sources, document_citations, usage, conversation_id }`
- `error`: `{ error, code, partial_discarded: true }`

## Error Envelope
Errors return JSON: `{ "error": "<message>", "code": "<machine_code>", "request_id": "<id>" }`.
