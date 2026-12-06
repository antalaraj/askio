# Zero-Budget Deployment Guide

## Option A: Self-Hosted Local / VPS Deployment (Recommended for Full Persistence, ₹0)

Render's free tier has important operational limits (documented below). For permanent PostgreSQL storage with zero cold starts, run Askio via Docker Compose:

```bash
export GROQ_API_KEY="gsk_your_key"
docker compose up --build -d
```

- **Frontend:** `http://localhost:3000` (Nginx serving minified Vite assets)
- **Backend:** `http://localhost:5000` (runs `alembic upgrade head` automatically, then Gunicorn)
- **Database:** `postgres:16-alpine` persisting to named Docker volume `askio_pg_data`

### Backup Procedure (`scripts/backup_db.sh`)
```bash
./scripts/backup_db.sh ./backups
# Restoring:
gunzip -c ./backups/askio_pg_YYYYMMDD_HHMMSS.sql.gz | docker compose exec -T postgres psql -U askio -d askio
```

---

## Option B: Render Free-Tier Blueprint Deployment (`render.yaml`, ₹0)

### Verified Free-Tier Platform Limitations
1. **Render Static Site (`askio-frontend`):** Free forever, CDN-backed, **no spin-down**, custom domains + TLS included.
2. **Render Free Web Service (`askio-backend`):** `512 MB` RAM, `0.1 CPU`, sleeps after **15 minutes** of inactivity (**~30–60s cold start**), **ephemeral local disk** (any local SQLite file resets on deploy or spin-down).
3. **Render Free PostgreSQL:** **Expires 30 days after creation** (14-day grace period, permanently deleted on day 44, 1 GB cap, zero automated backups).

### Mitigations
- Configure `DATABASE_URL` (pooled, least-privilege application role with `?sslmode=require`) and `DATABASE_URL_UNPOOLED` (direct owner URL for `alembic upgrade head` and `pg_dump` backups) pointing to an external free-tier PostgreSQL provider (such as Neon Free tier: `1 GB`/project, `100` CU-hours/month, 5-min scale-to-zero, zero 30-day expiration) if cloud persistence is needed beyond Render's 30-day Postgres expiration.
- Keep `sqlite:///askio.db` as the fallback when `DATABASE_URL` is unset for local zero-config runs.
- Keep `ENABLE_PYTHON_EXECUTION=false` in `render.yaml` (`512 MB` shared containers lack OS sandbox isolation).
