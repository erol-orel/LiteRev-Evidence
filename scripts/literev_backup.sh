#!/bin/bash
# LiteRev nightly database backup (installed 3 November 2026; docs/ops-runbook.md, section 25).
# This file is the source of /usr/local/sbin/literev-backup.sh on the server.
# Everything except the rows of document_chunk (110 GB of full-text chunks and their
# embeddings, rebuilt from the sources): scenarios, screening decisions, extractions,
# codebooks, settings, users, articles and their metadata. The archive is then read back in
# full (pg_restore to /dev/null decompresses every block), and a status file says how it went.
#
# The dump is written as `.partial` and takes its `.dump` name only once it has read back, so
# every `.dump` in the folder is a verified archive; the rotation runs after that, on those
# alone. Any failure, at any step, writes {"ok": false} to the status file and removes the
# partial file: the status never keeps a previous night's "ok" over a night that failed.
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
OUT=""
STEP="start"
DONE=0
write_failure() {
  # The step is one of this script's own words: no secret, no quote to escape.
  printf '{"ok": false, "at": "%s", "error": "%s"}\n' "$(date -u +%FT%TZ)" "$1" > "$STATUS"
  echo "backup failed: $1" >&2
}
fail() { write_failure "$1"; DONE=1; exit 1; }
on_exit() {
  rc=$?
  if [ -n "$OUT" ]; then rm -f "$OUT.partial"; fi
  if [ "$DONE" != 1 ] && [ "$rc" != 0 ]; then write_failure "stopped at: $STEP (exit $rc)"; fi
}
trap on_exit EXIT
# The connection, read from the env file the way the API reads it (env_files._parse: KEY=value,
# an optional `export`, one matched pair of quotes): never sourced as shell, since the deploy
# writes the secrets in it raw and a `$`, a space or a `;` in one of them would break a shell.
STEP="read DB_URL"
pgvars=$(LITEREV_ENV_FILE="$ENV_FILE" "$PY" - <<'PY'
import os, shlex, sys
from urllib.parse import urlsplit, unquote
url = None
try:
    with open(os.environ['LITEREV_ENV_FILE'], encoding='utf-8', errors='replace') as fh:
        for line in fh.read().splitlines():
            line = line.strip()
            if line.startswith('export '):
                line = line[7:].lstrip()
            name, sep, value = line.partition('=')
            if sep and name.strip() == 'DB_URL':
                value = value.strip().rstrip('\r')
                if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
                    value = value[1:-1]
                url = value
except OSError:
    sys.exit(1)
if not url:
    sys.exit(1)
u = urlsplit(url.replace('postgresql+psycopg', 'postgresql'))
for k, v in (('PGHOST', u.hostname or ''), ('PGPORT', str(u.port or 5432)), ('PGUSER', unquote(u.username or '')),
             ('PGPASSWORD', unquote(u.password or '')), ('PGDATABASE', u.path.lstrip('/'))):
    print(f'export {k}={shlex.quote(v)}')
PY
) || fail "no DB_URL readable in the env file"
eval "$pgvars"
unset pgvars
# A partial file a night before this script left behind (it is one run at a time: oneshot).
find "$DIR" -maxdepth 1 -name 'literev-*.dump.partial' -delete
STEP="disk check"
free_gb=$(df --output=avail -BG "$DIR" | tail -1 | tr -dc '0-9')
[ "$free_gb" -ge "$MIN_FREE_GB" ] || fail "only ${free_gb} GB free"
OUT="$DIR/literev-$(date -u +%Y%m%dT%H%MZ).dump"
start=$(date +%s)
STEP="pg_dump"
pg_dump -Fc -Z 6 --no-owner --exclude-table-data=document_chunk -f "$OUT.partial" || fail "pg_dump"
STEP="read back"
pg_restore -f /dev/null "$OUT.partial" || fail "the archive does not read back"
pg_restore -l "$OUT.partial" > "$OUT.list" || { rm -f "$OUT.list"; fail "the archive does not read back (list)"; }
tables=$(grep -c ' TABLE DATA ' "$OUT.list" || true)  # grep -c exits 1 on a zero count
rm -f "$OUT.list"
mv "$OUT.partial" "$OUT"
# Rotation, once tonight's archive is verified: keep the newest KEEP (tonight's among them).
# find, not ls: ls exits 2 when no dump exists, and pipefail would end the script.
STEP="rotation"
find "$DIR" -maxdepth 1 -name 'literev-*.dump' -printf '%T@ %p\n' | sort -rn | tail -n +"$((KEEP + 1))" | cut -d' ' -f2- | xargs -r rm -f
size=$(stat -c %s "$OUT")
printf '{"ok": true, "at": "%s", "file": "%s", "bytes": %s, "seconds": %s, "tables_with_data": %s}\n' \
  "$(date -u +%FT%TZ)" "$(basename "$OUT")" "$size" "$(( $(date +%s) - start ))" "$tables" > "$STATUS"
DONE=1
cat "$STATUS"
