# Security Architecture & Controls

## Defense-in-Depth Summary

1. **Strict CORS Allowlist (`backend/app.py`, `core/config.py`):** Production never uses wildcard `*` or arbitrary `Origin` reflection. Only explicit `FRONTEND_URL` origins are permitted, supporting `HttpOnly` credentialed requests cleanly.
2. **Prompt-Injection Defenses (`ai/prompts/prompt_builder.py`):**
   - Client `"system"` role messages are strictly stripped (`allowed_roles = {"user", "assistant"}`).
   - Backend constructs trusted `SYSTEM_PROMPT` exclusively.
   - Tool results and uploaded document excerpts are wrapped inside `[EXTERNAL TOOL DATA]` and `[UNTRUSTED UPLOADED DOCUMENT EXCERPTS]` boundary blocks.
3. **Secret Governance:** `GROQ_API_KEY` and `TAVILY_API_KEY` live exclusively in backend environment variables. `core/logging_config.py` redacts `gsk_...`, `tvly-...`, and `Bearer ...` tokens from all logs.
4. **SSRF & DNS Rebinding Protection (`services/url_service.py`):**
   - Permits only `http`/`https` without embedded credentials (`user:pass@`) on standard ports `80`/`443`.
   - Blocks `localhost`, `.local`, `.internal`, cloud metadata (`169.254.169.254`), CGNAT (`100.64.0.0/10`), private/reserved ranges, and unwraps IPv6-mapped IPv4 (`::ffff:127.0.0.1`).
   - Connects directly to the validated pinned IP (`sni_hostname` + `Host` header), validates every relative/absolute redirect hop (max 3 hops), and aborts streaming beyond `2 MB`.
5. **File Upload Validation (`services/document_service.py`):** Sanitizes path traversal names, enforces magic-byte (`%PDF-`) and UTF-8/JSON integrity checks, rejects encrypted PDFs, caps PDFs at 50 pages / 8s parse time, and bounds size at 5 MB in memory.
6. **Authentication & CSRF (`security/auth.py`):** `scrypt` password hashes, SHA-256 hashed server-revokable session tokens in `HttpOnly` cookies (`SameSite=None; Secure` in production, `SameSite=Lax` locally), and constant-time `X-CSRF-Token` validation on state-changing routes.
7. **Python Execution Policy (`services/code_executor_service.py`):** **Disabled by default (`ENABLE_PYTHON_EXECUTION=false`).** AST filtering + host subprocesses can be bypassed via introspection without OS/container sandboxing (gVisor/Firecracker); public arbitrary execution remains off unless an admin deploys inside an isolated container.
