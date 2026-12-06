# Troubleshooting Guide

## 1. "Unable to connect" or CORS Blocked on Production Frontend
- **Cause:** `VITE_API_URL` was missing when Vite built the static site, or `FRONTEND_URL` on the backend does not include the exact frontend origin (without trailing slash).
- **Fix:** Verify `VITE_API_URL=https://askio-backend.onrender.com` in the frontend service, rebuild static assets (`Clear build cache & deploy`), and confirm `FRONTEND_URL` on the backend matches `https://askio-ai.onrender.com,https://askio-frontend.onrender.com`.

## 2. First Request Takes 30–60 Seconds on Render Free Tier
- **Cause:** Render Free Web Services spin down after 15 minutes of inactivity.
- **Fix:** Wait ~45 seconds for `/api/health` to wake up, then click **Retry**. For zero cold starts, run via `docker compose up` locally or on an always-on host.

## 3. `429` Quota Exhausted or Rate Limit Error
- **Cause:** Groq Free Tier RPM/TPM/TPD quota reached.
- **Fix:** Wait until the rate window/daily quota resets (`Askio` stops retries immediately on quota exhaustion per policy). Do not rotate multiple accounts to circumvent limits.

## 4. `403 Missing or invalid CSRF token`
- **Cause:** A cookie-authenticated browser tab sent a state-changing request (`POST`/`PATCH`/`DELETE`) without `X-CSRF-Token` (e.g., stale page or cross-domain cookie blocked).
- **Fix:** Refresh the page so `/api/auth/me` populates the in-memory CSRF token, and ensure `FLASK_ENV=production` is set over HTTPS so `SameSite=None; Secure` cookies are sent across `*.onrender.com`.

## 5. `alembic upgrade head` Fails Against PostgreSQL
- **Cause:** Missing `postgresql+psycopg://` driver prefix or unreachable database URL.
- **Fix:** Verify `DATABASE_URL` uses `postgresql://` or `postgresql+psycopg://` (`core/config.py` and `alembic/env.py` normalize `postgres://` automatically) and confirm the database is reachable.
