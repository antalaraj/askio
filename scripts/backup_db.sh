#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="${1:-./backups}"
mkdir -p "$BACKUP_DIR"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
OUT_FILE="${BACKUP_DIR}/askio_pg_${TIMESTAMP}.sql.gz"

echo "Backing up Askio PostgreSQL database to ${OUT_FILE}..."
docker compose exec -T postgres pg_dump -U askio -d askio | gzip > "$OUT_FILE"
echo "Backup complete: ${OUT_FILE}"
