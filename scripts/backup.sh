#!/bin/sh
# Logical backup of the BillingDesk database (custom format, compressed).
# Usage: scripts/backup.sh [output-file]
# Requires pg_dump and the POSTGRES_* variables (see .env.example).
set -eu
OUT="${1:-backups/billingdesk-$(date -u +%Y%m%dT%H%M%SZ).dump}"
mkdir -p "$(dirname "$OUT")"
umask 077
PGPASSWORD="$POSTGRES_PASSWORD" pg_dump -h "${POSTGRES_HOST:-localhost}" -p "${POSTGRES_PORT:-5432}" \
  -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner --file "$OUT"
echo "Backup written to $OUT"
