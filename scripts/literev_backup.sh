#!/bin/bash
# LiteRev nightly database backup (installed 3 November 2026; docs/ops-runbook.md, section 25).
# This file is the source of /usr/local/sbin/literev-backup.sh on the server.
# Everything except the rows of document_chunk (110 GB of full-text chunks and their
# embeddings, rebuilt from the sources): scenarios, screening decisions, extractions,
# codebooks, settings, users, articles and their metadata. The archive is then read back in
# full (pg_restore to /dev/null decompresses every block), and a status file says how it went.
set -euo pipefail
umask 077
# The paths can be changed for a test run; the server uses these defaults.
DIR=${LITEREV_BACKUP_DIR:-/var/backups/literev}
KEEP=${LITEREV_BACKUP_KEEP:-7}
MIN_FREE_GB=${LITEREV_BACKUP_MIN_FREE_GB:-40}
ENV_FILE=${LITEREV_ENV_FILE:-/etc/literev-api.env}
PY=${LITEREV_PYTHON:-/opt/literev-api/.venv/bin/python}
mkdir -p "$DIR"; chmod 700 "$DIR"
STATUS="$DIR/last-status.json"
fail() { printf '{"ok": false, "at": "%s", "error": "%s"}\n' "$(date -u +%FT%TZ)" "$1" > "$STATUS"; echo "backup failed: $1" >&2; exit 1; }
set -a; . "$ENV_FILE"; set +a
eval "$("$PY" - <<'PY'
import os, shlex
from urllib.parse import urlsplit, unquote
u = urlsplit(os.environ['DB_URL'].replace('postgresql+psycopg', 'postgresql'))
for k, v in (('PGHOST', u.hostname or ''), ('PGPORT', str(u.port or 5432)), ('PGUSER', unquote(u.username or '')),
             ('PGPASSWORD', unquote(u.password or '')), ('PGDATABASE', u.path.lstrip('/'))):
    print(f'export {k}={shlex.quote(v)}')
PY
)"
# room for tonight: keep the newest KEEP-1, then check the space left
# (find, not ls: ls exits 2 when no dump exists yet, and pipefail would end the script)
find "$DIR" -maxdepth 1 -name 'literev-*.dump' -printf '%T@ %p\n' | sort -rn | tail -n +"$KEEP" | cut -d' ' -f2- | xargs -r rm -f
free_gb=$(df --output=avail -BG "$DIR" | tail -1 | tr -dc '0-9')
[ "$free_gb" -ge "$MIN_FREE_GB" ] || fail "only ${free_gb} GB free"
OUT="$DIR/literev-$(date -u +%Y%m%dT%H%MZ).dump"
start=$(date +%s)
pg_dump -Fc -Z 6 --no-owner --exclude-table-data=document_chunk -f "$OUT.partial" || fail "pg_dump"
mv "$OUT.partial" "$OUT"
pg_restore -f /dev/null "$OUT" || fail "the archive does not read back"
tables=$(pg_restore -l "$OUT" | grep -c ' TABLE DATA ' || true)  # grep -c exits 1 on a zero count
size=$(stat -c %s "$OUT")
printf '{"ok": true, "at": "%s", "file": "%s", "bytes": %s, "seconds": %s, "tables_with_data": %s}\n' \
  "$(date -u +%FT%TZ)" "$(basename "$OUT")" "$size" "$(( $(date +%s) - start ))" "$tables" > "$STATUS"
cat "$STATUS"
