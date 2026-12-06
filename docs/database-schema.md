# Database Schema & Migration Guide

Askio uses **SQLAlchemy 2.x** and **Alembic** (`backend/alembic/versions/0001_initial_schema.py`), supporting **PostgreSQL** in production/Docker and **SQLite** for zero-config local dev/CI.

## Entity-Relationship Diagram

```mermaid
erDiagram
    users ||--o{ user_sessions : has
    users ||--o| user_settings : configures
    users ||--o{ conversations : owns
    users ||--o{ documents : uploads
    users ||--o{ provider_usage : records
    conversations ||--o{ messages : contains
    documents ||--o{ document_chunks : splits_into
    conversations ||--o{ documents : associates
```

## Tables & Ownership Rules

- `users`: `id`, `email` (unique indexed), `name`, `password_hash` (`scrypt`), `is_active`, timestamps.
- `user_sessions`: `token_hash` (SHA-256 unique), `csrf_token`, `expires_at`, `revoked_at`.
- `user_settings`: `user_id` (unique FK), `preferred_model`, `theme`.
- `conversations`: `user_id` FK (`CASCADE`), unique constraint `(user_id, client_migration_id)` for idempotent imports, indexed `(user_id, updated_at)`.
- `messages`: `conversation_id` FK (`CASCADE`), `role`, `content`, JSON metadata columns (`tools_used_json`, `sources_json`, `document_citations_json`), `status` (`complete`).
- `documents` & `document_chunks`: `user_id` FK, `sha256_hash`, chunk offsets/page metadata.
- `provider_usage`: Token counts, model ID, status, and normalized error codes.

## LocalStorage-to-Database Migration Protocol

1. Frontend creates an immutable backup snapshot (`askanything_conversations_backup_v1`) in browser `localStorage` **before** contacting the server.
2. Frontend posts local threads to `POST /api/conversations/import`.
3. Backend runs inside a single atomic transaction, checking `(user_id, client_migration_id)` so retries skip existing imports and blank placeholder chats without creating duplicates.
4. Frontend marks `askanything_migration_status_v1` **only** after HTTP `200 OK`, preserving local backup for rollback recovery (`restoreFromLocalBackup()`).
