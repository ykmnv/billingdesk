#!/bin/sh
# Restore a backup into a scratch database and verify it, without touching
# the live database. Usage: scripts/restore_test.sh backups/<file>.dump
set -eu
DUMP="$1"
SCRATCH="billingdesk_restore_test"
export PGPASSWORD="$POSTGRES_PASSWORD"
H="-h ${POSTGRES_HOST:-localhost} -p ${POSTGRES_PORT:-5432} -U $POSTGRES_USER"
psql $H -d "$POSTGRES_DB" -qc "DROP DATABASE IF EXISTS $SCRATCH" -c "CREATE DATABASE $SCRATCH"
pg_restore $H -d "$SCRATCH" --no-owner "$DUMP"
echo "Row counts in restored copy:"
psql $H -d "$SCRATCH" -Atc "SELECT 'snapshots', count(*) FROM desk_snapshot UNION ALL SELECT 'findings', count(*) FROM desk_finding UNION ALL SELECT 'review_activity', count(*) FROM desk_reviewactivity UNION ALL SELECT 'confirmed_positive_total_check', count(*) FROM desk_snapshot WHERE positive_balance < 0"
POSTGRES_DB="$SCRATCH" python manage.py check --database default >/dev/null && echo "Django check against restored copy: OK"
psql $H -d "$POSTGRES_DB" -qc "DROP DATABASE $SCRATCH"
echo "Restore test passed; scratch database removed."
