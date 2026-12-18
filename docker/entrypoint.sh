#!/bin/sh
set -e
# Wait for PostgreSQL, apply migrations and create the shared cache table.
python - <<'PY'
import os, time, psycopg
for i in range(60):
    try:
        psycopg.connect(host=os.environ.get("POSTGRES_HOST", "db"), port=os.environ.get("POSTGRES_PORT", "5432"),
                        user=os.environ.get("POSTGRES_USER"), password=os.environ.get("POSTGRES_PASSWORD"),
                        dbname=os.environ.get("POSTGRES_DB"), connect_timeout=2).close()
        break
    except Exception:
        time.sleep(1)
else:
    raise SystemExit("PostgreSQL did not become ready")
PY
if [ "${SKIP_MIGRATE:-0}" != "1" ]; then
  python manage.py migrate --noinput
  python manage.py createcachetable
fi
# Optional first-run owner invitation for hosts without a shell (e.g. Render free).
# Runs only while the firm does not exist yet; the link is printed to the service log.
if [ -n "${BOOTSTRAP_FIRM:-}" ] && [ -n "${BOOTSTRAP_OWNER_EMAIL:-}" ]; then
  python manage.py bootstrap_firm --firm "$BOOTSTRAP_FIRM" --email "$BOOTSTRAP_OWNER_EMAIL" \
    --base-url "${RENDER_EXTERNAL_URL:-http://localhost:8000}" --skip-if-exists
fi
if [ "${DJANGO_DEBUG:-0}" != "1" ] && [ "${DJANGO_DEBUG:-0}" != "true" ]; then
  python manage.py collectstatic --noinput >/dev/null
fi
exec "$@"
