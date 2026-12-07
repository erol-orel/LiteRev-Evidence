set +e
# NOTE: never `systemctl cat` this unit - its drop-in override.conf stores secrets in
# Environment=. Use `systemctl show` and select only non-secret properties, and redact
# any Environment= values defensively.
echo "== UNIT STATE (no secrets) =="
systemctl show literev-api -p ExecStart -p Restart -p RestartSec -p User \
    -p EnvironmentFiles -p ActiveState -p NRestarts -p FragmentPath -p DropInPaths 2>&1 \
    | grep -ivE 'OPENAI|API_KEY|PASS|SECRET|TOKEN|DB_URL'
echo "== UVICORN WORKERS (cmdline) =="
ps -eo pid,cmd | grep -E 'uvicorn|gunicorn' | grep -v grep
# The canonical file is /etc/literev-api.env, the one the unit passes to the service
# (docs/ops-runbook.md, "Keys"). This section listed /opt/literev-api/secrets.env, a file
# the service never reads (audit A10-30). Names only, never a value.
echo "== /etc/literev-api.env KEYS (names only) =="
if [ -f /etc/literev-api.env ]; then awk -F= '/^[A-Za-z]/{print "  "$1}' /etc/literev-api.env; ls -l /etc/literev-api.env; else echo "  (missing)"; fi
echo "  other files the loader reads after it (scripts/env_audit.py --live says which setting comes from which):"
for f in /opt/literev-api/.env /etc/literev/env /etc/literev/secrets /opt/literev-api/secrets.env; do
  if [ -f "$f" ]; then echo "  present: $f"; fi
done
echo "== TIMERS / CRON =="
systemctl list-timers --all --no-pager 2>&1 | grep -iE 'literev|review|ingest|embed' || echo "  no matching systemd timers"
echo "  --- /etc/cron* ---"
grep -rIl . /etc/cron.d /etc/crontab /var/spool/cron 2>/dev/null | xargs -r grep -iE 'literev|review|ingest|embed|python' 2>/dev/null || echo "  no matching cron entries"
echo "== NGINX SITES =="
ls -l /etc/nginx/sites-enabled/ 2>&1
for f in /etc/nginx/sites-enabled/*; do echo "--- $f ---"; sed -n '1,120p' "$f"; done 2>&1
echo "== NGINX -t =="
nginx -t 2>&1
echo "== HEALTH ENDPOINT =="
curl -s -m 8 -o /dev/null -w "  /health -> %{http_code}\n" http://localhost:8000/health
curl -s -m 8 http://localhost:8000/health | head -c 300; echo
echo "== GIT STATE =="
cd /opt/literev-api && git rev-parse HEAD && git status --porcelain=v1 -b | head -20 && echo "  behind/ahead:" && git rev-list --left-right --count origin/main...HEAD 2>/dev/null
echo "== PIP vs requirements (mismatches only) =="
cd /opt/literev-api && .venv/bin/pip freeze 2>/dev/null > /tmp/_frozen.txt
while IFS= read -r line; do
  case "$line" in ''|\#*) continue;; esac
  pkg=$(echo "$line" | sed -E 's/[><=!~ ].*//' | tr 'A-Z' 'a-z')
  grep -iq "^${pkg}==" /tmp/_frozen.txt || echo "  MISSING/!=req: $line"
done < requirements.txt
echo "== PIP vs constraints.txt (installed at another version than its pin, or not pinned) =="
cd /opt/literev-api && .venv/bin/pip freeze --all 2>/dev/null | grep -v -E '^(pip|setuptools)==' | tr 'A-Z' 'a-z' | sort > /tmp/_frozen_all.txt
grep -E '^[A-Za-z0-9]' constraints.txt | tr 'A-Z' 'a-z' | sort > /tmp/_pinned.txt
comm -23 /tmp/_frozen_all.txt /tmp/_pinned.txt | sed 's/^/  DRIFT: /' | head -40
echo "== DISK / MEM =="
df -h / /opt 2>/dev/null | sed -n '1,6p'; free -m | sed -n '1,3p'
echo "== RECENT ERRORS in journal (last 1500 lines, filtered) =="
journalctl -u literev-api --no-pager -n 1500 2>&1 | grep -iE 'error|traceback|exception|critical|failed|500 |502 |rollback|deadlock|timeout' | tail -40 || echo "  (none)"
echo "== DONE =="
