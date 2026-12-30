# Operations Runbook - LiteRev-Evidence

Steps that run on the **server** (`literev-app-01`) or in external **dashboards**,
which the agent can't execute remotely. Run as root/sudo on the server unless noted.

Conventions:
- App env file: `/etc/literev-api.env` (holds `DB_URL`, `OPENAI_API_KEY`, `WRITE_API_KEY`).
- App runs on `localhost:8000` (nginx adds the public `/api` prefix).
- Service: `systemctl restart literev-api`. Health: `curl -fsS http://localhost:8000/health`.
- **Always** back up the env file before editing: `sudo cp /etc/literev-api.env /etc/literev-api.env.bak`.

---

## 1. HTTPS for `literev-scenario.com`

**Prerequisites**
- DNS **A record**: `literev-scenario.com` → server's public IP. Verify before proceeding:
  ```bash
  dig +short literev-scenario.com        # must return the server IP
  ```
  (Let's Encrypt will NOT issue a cert for a bare IP - the domain must resolve first.)
- Ports **80 and 443** open in the firewall / cloud security group.
- nginx is the front proxy (it already terminates the public site and proxies `/api`).

**Issue + install the certificate (certbot auto-configures nginx)**
```bash
sudo apt-get update && sudo apt-get install -y certbot python3-certbot-nginx
sudo certbot --nginx -d literev-scenario.com          # add: -d www.literev-scenario.com  if you use www
#   prompts: email, agree to TOS, and choose "Redirect" (HTTP→HTTPS) when asked.
```
certbot edits the existing nginx server block to listen on 443 with the cert, adds the
80→443 redirect, and installs a renewal systemd timer.

**Verify + confirm auto-renewal**
```bash
curl -fsSI https://literev-scenario.com | head -1     # expect HTTP/2 200
sudo certbot renew --dry-run                           # must succeed
systemctl list-timers | grep certbot                  # renewal timer present
```

**Frontend check after switching to HTTPS**
- The frontend calls the API through nginx with relative paths, so it should "just work".
- If a build-time `VITE_API_BASE`/base URL is pinned to `http://<ip>` anywhere, change it to the
  HTTPS domain (or a relative path) and redeploy, otherwise the browser blocks mixed content.
- (If you want a hand-written nginx server block instead of the certbot plugin, paste your
  current nginx site config and I'll produce the exact 443 block.)

---

## 2. Rotate `WRITE_API_KEY`

A master key shorter than 32 characters is not refused: the API starts, and logs at each
start a line beginning `SECURITY: WRITE_API_KEY is shorter than 32 characters`
(`api/core.py`, `warn_write_key_length`; `journalctl -u literev-api | grep SECURITY`). Rotate
it then, as below.

```bash
sudo cp /etc/literev-api.env /etc/literev-api.env.bak
NEW=$(openssl rand -hex 32)
sudo sed -i "s|^WRITE_API_KEY=.*|WRITE_API_KEY=${NEW}|" /etc/literev-api.env
sudo systemctl restart literev-api
curl -fsS http://localhost:8000/health                 # expect {"status":"ok"}
printf 'NEW WRITE_API_KEY: %s\n' "$NEW"                # copy to your password manager, then clear scrollback
```
Then update the **only** client that holds it: in the web app, open the admin key control
(lock/key button in the header), clear the old key, paste the new one. (The frontend stopped
shipping a build-time key in #119, so nothing else needs changing.)

---

## 3. Rotate the OpenAI API key

1. In the OpenAI dashboard (platform.openai.com) → **API keys** → create a new secret key.
2. On the server:
   ```bash
   sudo cp /etc/literev-api.env /etc/literev-api.env.bak
   sudo sed -i "s|^OPENAI_API_KEY=.*|OPENAI_API_KEY=sk-...NEW...|" /etc/literev-api.env
   sudo systemctl restart literev-api
   curl -fsS http://localhost:8000/health
   ```
3. Back in the dashboard, **revoke the old key**.

Without SSH: put the new key in the GitHub environment **production** as the secret
`LITEREV_OPENAI_API_KEY` (a name of its own, so that a forgotten repository secret
`OPENAI_API_KEY` can never replace the key in service), then deploy. The deploy writes it
into `/etc/literev-api.env` and its log names the secret it read, never the value; with
the secret unset, the server's line is left as it is.

A key refused with `credit_balance_exhausted` after a top-up: the credit went to another
organization than the one that owns the key's project. Check the organization selector of
the dashboard, or create the key in the organization that holds the credit.

---

## 4. OpenAI budget cap (stop any future unbounded bleed)

In platform.openai.com:
- **Settings → Limits** (org and/or project): set a **hard monthly usage limit** and a lower
  **email alert threshold**. The hard limit makes the API start returning 429s instead of
  spending past the cap.
- Recommended: create a dedicated **Project** for LiteRev with its own key + budget, so a bug
  can never exceed that project's cap.
- In code, a **daily ceiling of 10 US dollars** on every OpenAI CHAT call (the models of the
  roles bulk, write and chat: PICO, concepts, extraction, briefs, streams, the assistant),
  decided by the owner on 29 October 2026 after a day that cost five times the weekly
  average. **The embeddings are never capped** (the owner's second decision of that day, "no
  limits/ceiling for the embeddings, only for the other usages of LLMs"): that morning the
  overnight extraction had spent the ten dollars, the ceiling refused every call from then on,
  embeddings included, and a new search could not be scored all day (the semantic score needs
  the vectors), for embeddings that cost about 1.50 dollars a day in all. An embedding call
  (the `embeddings` surface, whatever model) is never refused by the ceiling nor counted
  toward it; it is metered all the same, apart (`embedding_cost_today_usd`). The same rule
  holds for the token budget (`LLM_DAILY_TOKEN_BUDGET`). The emergency brake (`OPENAI_PAUSED`)
  is not a ceiling: it still stops every paid call, embeddings included, and so does
  `OPENAI_ENABLED=0`. The day is the Geneva day (midnight Europe/Zurich,
  `LLM_BUDGET_TIMEZONE`); the cost is the `llm_usage` rows of that day priced by model
  (`llm_usage.DEFAULT_PRICES_USD_PER_MTOK`, overridable with `LLM_PRICES_JSON`; an unpriced
  model is charged the dearest chat price, with one warning), a row of the chat surface
  (`purpose` ending in `:chat`) counting toward the ceiling, a row of the embeddings surface
  (`:embeddings`, or an embedding model) apart. A stream cut before its last
  chunk (a tab closed mid-answer) brings no usage: its row says what was seen, and the
  ceiling counts an estimate of it, in the API process (the request at the input price, the
  text seen at the output price, three characters a token). Once reached, every chat call is
  refused before it is sent with "daily OpenAI budget reached ($X.XX of $10.00 today); calls
  resume at midnight Geneva time", which the paused jobs report and the interface says in
  its language. The application then pauses its chat roles (bulk, write, chat) until the next
  midnight, never later, and leaves the embedding role free: the pipeline's embed step, the
  scoring pass, the background worker's embedding phase and the full-text embedding go on.
  The background worker's PICO resumes by itself at midnight. A pipeline whose OWN paid steps were refused (a refusal of another
  caller's call while it ran does not count) ends with `pipeline_budget_paused_at`: if the
  scenario was new at that refusal, it is relaunched once the next day by the background
  worker; otherwise its card says it waits for the budget and "Rebuild everything" resumes
  it. An extraction the pipeline left running in the background (past
  `PIPELINE_EXTRACTION_WAIT_S`) settles the run when it ends: stopped by the ceiling, the
  run waits for the budget by the same rule; otherwise the pipeline counts as finished
  (`pipeline_done_at`, with its fingerprint). What that end needs is kept in the pass record
  (`pipeline_pass.awaits_extraction`), so a restart in between does not lose it: the
  extraction resumes from its request and its end writes the pipeline's
  (`close_pipelines_after_their_extraction`, at each look of `resume_requested_extractions`). The ceiling no longer stops a scoring pass, which only embeds; a
  scoring pass refused for another reason every next batch would meet (the brake, a refused
  key, a quota) stops at the first refused batch, charges no attempt to any article, and
  re-arms after the pause. A pipeline whose chat steps the ceiling refused still waits for
  the budget exactly as before; its embed and scoring steps complete. A search whose
  scoring produced no score at all ends `unranked` and says why
  (`api/relevance.empty_scoring_reason`): `brake`, the emergency brake, until it is released;
  `openai_paused`, with the pause's kind (`pause_kind`: `quota`, `disabled`, `refused`,
  `other`) and its raw reason; `no_openai_key`; `nothing_to_embed` (no article has an
  abstract, never said of a pass that failed); or `no_scores`, with the pass's error, or the
  last error of its batches (`last_error`: a timeout or a 5xx sets no pause, and is still
  named). Never the daily ceiling, which does not count the embeddings. It used to say
  "OpenAI key unavailable?" whatever had happened. The search page says each kind of pause in
  its own language and keeps the raw English reason only as a technical detail, where it
  alone says which key, model or pause. A search whose corpus assembly failed (the local
  match or the corpus write cut by the database) ends `error`, with `corpus assembly failed`
  and the cause in its job, never `done`: it is relaunched from its card.
  `LLM_DAILY_COST_BUDGET_USD=0` removes the ceiling; a value that cannot be read keeps 10.
  Read the day so far, and when it resets, on `/llm-usage` (`cost_today_usd`, the chat spend
  the ceiling compares, also `chat_cost_today_usd`; `embedding_cost_today_usd`, never capped;
  `daily_cost_budget_usd`, `budget_resets_at`, and `estimated_usd` per row):

  ```bash
  curl -sS -H "x-api-key: $WRITE_API_KEY" 'localhost:8000/llm-usage?hours=24' \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["cost_today_usd"], d["embedding_cost_today_usd"], d["daily_cost_budget_usd"], d["budget_resets_at"])'
  ```
- **What the embeddings can cost, with no ceiling.** Nothing automatic stops them any more:
  only the brake (`OPENAI_PAUSED`, section 10a) or `OPENAI_ENABLED=0` does, and the day's
  figure is limited only by the throughput of the embedding writers (the pipeline, the scoring
  pass, the full-text download, the background worker). They embed what has no vector yet
  (`embedding IS NULL`), so the spend follows what is ingested and downloaded. The scoring
  pass embeds the title and abstract of EVERY article a search linked to the scenario (each
  one that is not a duplicate and has a text to score), not only the relevant ones, so the
  size of a search, not of its relevant subset, sets its cost. Production's figures, for
  `text-embedding-3-small` at 0.02 dollar per million tokens:
  - a day the ceiling did not hold back: 101.7 million tokens, about 2.03 dollars, over the
    24 hours to 06:40 UTC on 29 October 2026 (the scoring pass 38.3M, the full pipeline 36.1M,
    the full-text download 15.8M, the background worker 11.5M). A window that runs into hours
    the ceiling spent refusing embeddings understates it: the 24 hours to 16:33 UTC that day
    gave 74.4 million tokens, about 1.49 dollars, with no embedding after 09:15 UTC;
  - the worst day of the three weeks to 29 October: 287.8 million tokens, about 5.76 dollars,
    over the 24 hours to 06:39 UTC on 25 October, 254.2M of them from the full-text download;
  - a search the size of the largest scenario (about 450,750 linked articles on 29 October;
    six others were above 100,000): an abstract is about 234 to 273 tokens (the scoring pass
    averaged about 270 a text that week, 260.3M over 9,620 batches of up to 100), so one full
    scoring pass over its abstracts is about 105 to 123 million tokens, about 2.10 to 2.50
    dollars, and each new search of that size adds as much;
  - the full texts of its relevant subset: about 13,400 tokens a paper (the week's 277.3M over
    20,656 download calls, one a paper; a 4,000-character section is about 1,000 tokens), so
    its 3,078 relevant articles are at most about 41 million tokens, about 0.82 dollar.

  Watch `embedding_cost_today_usd` (on `/llm-usage`, and beside the bar in the monitor), and
  pull the brake if it runs away.
- Belt-and-suspenders already in code: turn `PICO_AUTOEXTRACT_ENABLED` off in the admin
  monitor's Limits section (section 10a, or `PUT /admin/limits`) to stop the background PICO
  worker, at once and without a restart. A value stored there wins over
  `/etc/literev-api.env`, so editing the file and restarting does nothing while an override
  is set (`GET /admin/limits` says `source`), and the restart cuts the searches and
  pipelines in flight. The file is for a server with no override.
- Faster, from the app: the owner's admin monitor (section 10a) shows the spend live and has
  an emergency brake (`OPENAI_PAUSED`) that refuses every paid OpenAI call at once, and lets
  the ceiling and a few other limits be changed without a restart.
- The background PICO worker only summarizes articles relevant to a scenario (above its
  threshold, or included by hand), not every article a search returned. Until someone
  chooses a scenario's threshold, the starting 0.45 applies: choose it early on a large
  corpus.

---

## 5. Fake / empty scenario records - list them (read-only) before any deletion

Deleting records is destructive, so first produce the list and review it together. This query
only SELECTs. It flags scenarios with **no** scored members AND **no** ingestion docs:

```bash
cd /opt/literev-api && set -a; . /etc/literev-api.env; set +a
.venv/bin/python3 - <<'PY'
import os
from sqlalchemy import create_engine, text
e = create_engine(os.environ["DB_URL"])
with e.connect() as c:
    rows = c.execute(text("""
        SELECT s.id,
               s.name AS label,
               (SELECT count(*) FROM article_scenarios ars WHERE ars.scenario_id = s.id) AS members,
               (SELECT count(*) FROM literature_document d
                  WHERE d.scenario_type = s.id AND d.project_context = 'literev') AS ingest_docs
        FROM user_scenarios s
        ORDER BY members ASC, ingest_docs ASC, s.id
    """)).mappings().all()
    print(f"{'id':28} members  ingest  label")
    for r in rows:
        flag = "  <== EMPTY" if (r['members'] == 0 and r['ingest_docs'] == 0) else ""
        print(f"{r['id']:28} {r['members']:8} {r['ingest_docs']:7}  {r['label']}{flag}")
PY
```
Paste the output here. I'll mark which `<== EMPTY` rows are safe to delete (a fake stub vs a
legitimately-new-but-unpopulated scenario), then hand you a guarded
`DELETE` wrapped in a transaction with a row-count assertion so it can't over-delete.

---

## 6. Verify a deploy from the server (optional)

```bash
curl -fsS http://localhost:8000/health
# What the deploy's smoke test reads: a route that queries the database, with the master
# key of the canonical file (never printed). POST /search, used here before, is retired.
KEY=$(sudo sed -n 's/^WRITE_API_KEY=//p' /etc/literev-api.env | tail -n 1 | tr -d "\"'")
curl -fsS -H "X-API-Key: $KEY" http://localhost:8000/corpus/fulltext-stats | head -c 200; echo
journalctl -u literev-api -n 50 --no-pager        # recent service logs
```

The journal is read HERE, over SSH. No GitHub workflow prints it: their logs are public
(the `logs` and `pipeline-status` options of the manual server command are gone, and its
`diagnose` runs in a public mode that prints states and counts). Every line the API
writes, tracebacks included, passes `redact_keys` first (section 10).

---

## 7. Monitoring & alerting

Motivation: a deploy failed **silently for hours** (the `deploy.sh` SIGPIPE bug)
before it was noticed. These catch that class of problem early. Nothing here is
required for the app to run - they're guardrails.

### 7a. Backend error visibility (in code, already shipped)
- An HTTP middleware logs every **unhandled** exception with `method path from IP`
  at `ERROR`, so real 500s are greppable:
  ```bash
  journalctl -u literev-api --since "-1h" | grep -iE "Unhandled error|Traceback"
  ```
- **Optional Sentry** (off by default). To get email/Slack alerts on backend
  exceptions, install the SDK and set the DSN, then restart:
  ```bash
  /opt/literev-api/.venv/bin/pip install sentry-sdk
  sudo sed -i '/^SENTRY_DSN=/d' /etc/literev-api.env
  echo 'SENTRY_DSN=https://<your-dsn>@sentry.io/<project>' | sudo tee -a /etc/literev-api.env
  sudo systemctl restart literev-api
  ```
  With no `SENTRY_DSN` (or no `sentry-sdk` installed) it's a no-op - errors still
  hit journalctl via the middleware above. Every event and transaction goes through
  `api/core.py` `_scrub_sentry_event` before it is sent: the `X-Admin-Key` and `X-API-Key`
  headers are masked and every text runs through `redact_keys`, since Sentry reads the
  request's headers itself and its own filter knows `X-Api-Key` but not `X-Admin-Key`.

### 7a′. Slow requests and process memory (in code, already shipped)
- Every request slower than `SLOW_REQUEST_MS` (default 2000) is logged at
  `WARNING` with its route, duration, status and size - the first thing to read
  when the interface shows "Failed to fetch" or a tab spins:
  ```bash
  journalctl -u literev-api --since "-1h" | grep "slow request"
  ```
- `/health`, asked with the write key (`-H "X-API-Key: $KEY"`; anonymously it serves the
  pulse only), carries a `process` block: `rss_mb`, `rss_peak_mb`, `threads`,
  `uptime_s` and the DB pool line. A short `uptime_s` right after a "Failed to
  fetch" means the API restarted (deploy or crash); a `rss_peak_mb` close to the
  machine's RAM means the process is being killed for memory.
- `scripts/bench_scenario.py` times every read endpoint of the scenario page for
  one scenario. On the server, read-only, against the running API:
  ```bash
  cd /opt/literev-api && LITEREV_API_KEY=$(sudo sed -n 's/^WRITE_API_KEY=//p' /etc/literev-api.env | tail -n 1 | tr -d "\"'") \
      .venv/bin/python3 scripts/bench_scenario.py \
      --base http://127.0.0.1:8000 --scenario usr-xxxxxxxxxxxx --read-only
  ```
  Every route needs a key (section 22): without `LITEREV_API_KEY` (or `WRITE_API_KEY`) every
  line reads 401.
  It prints one line per endpoint (ms, KB, status), sorted by time, and flags
  anything slower than 2 s or larger than 2 MB. Locally, `--seed 25000` builds a
  synthetic 25,000-article scenario first (that run found the 27 MB search-page
  corpus fetch, the 2.5 MB settings call and the 2.5 MB clustering payload fixed
  in September 2026). `--compute` (local only) also times the computations -
  scoring, cross-encoder, brief context, clustering, knowledge graph, PRISMA,
  counts, the LLM generators - with OpenAI and Cohere stubbed and random
  embeddings seeded; it is what showed clustering all 25,000 articles peaking at
  3 GB of RAM, hence `CLUSTER_MAX_DOCS`.
- The learned ranking (`api/learning.py`) keeps the embedding or TF-IDF matrix of each
  scenario being screened between two retrainings: 104 MB for 17,000 articles, at most
  256 MB in all (`MATRIX_CACHE_MAX_BYTES`), forgotten after 30 minutes without a
  retraining (`MATRIX_CACHE_IDLE_S`). A larger scenario (690 MB for 112,000 articles)
  is not kept and reads its vectors again at each retraining, which the background
  worker starts at most once every 30 s per scenario (`RETRAIN_MIN_INTERVAL_S`). Each
  retraining logs `learned ranking <scenario>: ... in N s`.
- **Where the memory goes (WP-19).** The end of every search and of every pipeline step
  that ends writes one line with the process's size:
  ```bash
  journalctl -u literev-api --since "-24h" | grep "rss_mb="
  # rss_mb=612.4 peak_mb=1210.9 after pipeline step clustering (done) (usr-...)
  ```
  A growth that stays after a step is dated and placed there. To name the lines that hold
  it, trace the allocations with the **admin** key (`ADMIN_API_KEY`, header
  `X-Admin-Key`, section 10a; the write key does not open it, and the route answers 404
  where no admin key is set):
  ```bash
  # start tracing (it costs memory and time on every allocation: stop it when done)
  curl -s -X POST -H "X-Admin-Key: $ADMIN_KEY" "http://127.0.0.1:8000/admin/memory/tracemalloc"
  # ... use the application for a while, then read what grew since the start
  curl -s -H "X-Admin-Key: $ADMIN_KEY" "http://127.0.0.1:8000/admin/memory/tracemalloc?limit=25" | python3 -m json.tool
  # (?group_by=traceback shows who called the line; ?group_by=filename sums per file)
  curl -s -X DELETE -H "X-Admin-Key: $ADMIN_KEY" "http://127.0.0.1:8000/admin/memory/tracemalloc"
  ```
  `growth` lists the lines whose live allocations grew most since the POST, `top` those
  holding the most now, `job_records` how many records each in-memory job registry
  holds. A finished job record is forgotten an hour after it ended (`JOB_RECORD_TTL_S`);
  a status route then answers `not_started`, as after a restart.
- **UMAP runs in a process of its own**, started for each clustering and killed at
  `UMAP_TIMEOUT_S` (60 s); above `UMAP_MAX_DOCS` (8,000) articles it is not started. The
  map is then a PCA projection with K-Means groups, and its title and caption say so.
  Measured on 4 cores and 1,536-dimension vectors: about 12 s to start (imports and
  numba's compilation, paid at each clustering since the API no longer keeps UMAP warm),
  then 5.5 s per thousand articles (30 s for `CLUSTER_MAX_DOCS`, 3,000), and up to
  450 MB at 3,000 articles in the child, given back when it ends. A slower server that
  times out at 3,000: raise `UMAP_TIMEOUT_S` in the canonical env file, or lower
  `CLUSTER_MAX_DOCS`.
- **Capped files say so.** The model's export carries at most 50,000 rows of its dataset
  (`rows_truncated`, `X-Dataset-Rows` and `X-Dataset-Rows-Total`, the workbook's
  "Dataset (first N rows)" sheet and Export notes; the dashboard says it after the
  download); the brief's PDF lists the 50 most relevant articles under the counts of the
  whole relevant subset, and says where the complete list is (the export of the relevant
  articles). The article exports have no cap: they stream, from one snapshot that the
  database ends after 10 minutes idle between two reads of its rows (a download nobody
  reads any more), so it never holds a lock that a deploy's schema change waits behind.
- `scripts/audit_scenario.py` cross-checks every number the interface shows for
  one scenario (card count, header total, PRISMA arithmetic and screened count,
  embedding status, clustering sizes and language, threshold, cached artefacts)
  and prints OK / WARN / FAIL per check. Read-only, GET endpoints only:
  ```bash
  cd /opt/literev-api && LITEREV_API_KEY=$(sudo sed -n 's/^WRITE_API_KEY=//p' /etc/literev-api.env | tail -n 1 | tr -d "\"'") \
      .venv/bin/python3 scripts/audit_scenario.py \
      --base http://127.0.0.1:8000 --scenario usr-xxxxxxxxxxxx --lang en
  ```
  Like the bench, it needs the key: without it every check meets a 401.
  While a search or pipeline is running for that scenario, disagreements are
  reported as WARN (expected) rather than FAIL; rerun when it ends.

### 7b. Uptime check on `/health` (external)
Point any uptime monitor (UptimeRobot, Better Stack, Hetzner, a cron+curl) at
**`https://literev-scenario.com/api/health`** (through nginx) - expect HTTP 200
with `schema.ok` true. Alert on non-200 **and on `"ok": false` inside `schema`**.

Alerting on `status` or `database` alone is not enough, and this is deliberate:
both stay `"ok"` on a degraded schema, so that the deploy carrying the fix can
still pass its own smoke test. The field that says "the database is complete" is
`schema.ok`, and it names the missing tables and the count of DDL statements
dropped at startup. A keyword monitor can watch for the string `"ok": false`, or
use a cron+curl:
```bash
curl -fsS https://literev-scenario.com/api/health \
  | python3 -c 'import json,sys; d=json.load(sys.stdin)["schema"]; sys.exit(0 if d["ok"] else 1)' \
  || echo "LiteRev: schema DEGRADED"
```
A 1-5 min interval is plenty. `/health` is exempt from rate limiting.

### 7c. Deploy-failure alert (GitHub Actions)
The "Deploy to production" job can fail without anyone noticing. Add a failure
notification to `.github/workflows/deploy.yml` (a final step with
`if: failure()`), e.g. a Slack/Discord webhook or an email action:
```yaml
      - name: Notify on failure
        if: failure()
        run: |
          curl -fsS -X POST "$DEPLOY_ALERT_WEBHOOK" \
            -H 'Content-Type: application/json' \
            -d "{\"text\":\"❌ LiteRev deploy failed on ${{ github.sha }} - ${{ github.event.head_commit.message }}\"}"
        env:
          DEPLOY_ALERT_WEBHOOK: ${{ secrets.DEPLOY_ALERT_WEBHOOK }}
```
(Add the `DEPLOY_ALERT_WEBHOOK` repo secret first. Tell me the channel and I'll
wire the exact step.)

### 7d. Email alerts to users: scheduled by the API (delivery 1)
`POST /alerts/subscribe` stores a subscription; it sends nothing. The master key subscribes any
address; a user key subscribes only the address recorded on it in `#admin` (`api_users.email`),
403 otherwise, and a key with none recorded is told to ask the owner for it
(`alert_address_refusal`, `api/alerts.py`). Only the review's owner stops a subscription with a
key (`DELETE /alerts/unsubscribe`); a reviewer or a viewer gets 403. The digests go out from
the API's own background worker, every day at `ALERT_DIGESTS_SCHEDULE_AT` (07:10 in Geneva by
default; section 30), which processes every subscription that is due by its frequency (daily /
weekly / immediate) and writes `last_notified_at` only for the ones it actually sent. Each run
is recorded in `scheduled_job_run` and shown in the owner's monitor (`#admin`, "Daily jobs").
One thing must be set up on the server, or a subscriber never receives an email:

1. **SMTP** in the API environment: `SMTP_HOST`, `SMTP_USER`, `SMTP_PASS`, and
   optionally `SMTP_PORT` (465 implicit TLS, 587 STARTTLS, 25 plain) and
   `SMTP_SECURITY` (`ssl` / `starttls` / `none`, otherwise inferred from the port).
   Without `SMTP_HOST` the digest run reports `smtp_not_configured` per subscriber,
   sends nothing, and its record says so (state `partial`).

The cron that called the digest runner before is no longer needed: remove it right after the
deploy, as section 30 says. Until then the digests still go once a day: `POST
/alerts/run-digests` takes the same lock of the day as the worker, so whichever comes first
sends them and the other answers `already_ran_today`. A daily subscription is due 20 hours
after its last email, a weekly one 6 days 20 hours after (`DIGEST_DUE_SLACK_HOURS`): a run at
the same hour every day finds it due every day (compared with a full day, the next run came a
few seconds short and the digest went every other day). How it was set up, for the record (do
NOT set it up again):

```bash
# /usr/local/bin/literev-alerts sourced /etc/literev-api.env and POSTed
#   http://127.0.0.1:8000/alerts/run-digests?dry_run=false with X-API-Key: $WRITE_API_KEY;
# /etc/cron.d/literev-alerts held one line:
10 7 * * * root /usr/local/bin/literev-alerts >> /var/log/literev-alerts.log 2>&1
```

To check what the next run would send, call `POST /alerts/run-digests?dry_run=true` with the
master key: the response lists every subscription, how many new articles it would carry, and
why any is skipped (`not_due`, `smtp_not_configured`). Nothing is sent, `last_notified_at` is
not touched and no lock is taken on a dry run. `POST /alerts/subscribe` returns a `delivery`
block saying whether SMTP is configured and when the API sends the digests (`schedule`).

**Leaving the alerts (WP-33, 4 November 2026).** Each digest ends with a link that
unsubscribes without a key, once `ALERT_UNSUBSCRIBE_SECRET` is set (section 10):
`https://literev-scenario.com/api/alerts/unsubscribe?token=<id>.<signature>`, an HMAC-SHA256
under that secret over the subscription's id and its address (the address itself is not in
the link). Opening it shows a page, in the subscriber's language (`?lang=`, else the
browser's), that asks; its button sends a POST to the same address, which unsubscribes. The
GET changes nothing on purpose: mail services open the links of an email to scan them, and a
GET that unsubscribed would drop subscribers who never clicked. The email also carries the
`List-Unsubscribe` and `List-Unsubscribe-Post` headers, so a mail client can offer its own
button (one POST). A token that does not verify answers 400, the same answer whatever part
is wrong; past 20 of them in 10 minutes from one address, 429 for 10 minutes; the route also
takes at most 30 requests a minute per address. Without the secret, the route answers 404
and the digest's last lines tell the subscriber to unsubscribe from the scenario's Alerts tab
(a button there, `DELETE /alerts/unsubscribe` with a key), or to ask whoever gave them
access. The dry run says which of the two the emails will carry (`unsubscribe_link`).
`GET /alerts/unsubscribe` and `POST /alerts/unsubscribe` are the only routes besides
`/health` that answer without a key (`OPEN_ROUTES`, `api/core.py`); the keyed `DELETE` and
the list stay behind the gate.

`GET /alerts/subscriptions?email=` needs a key of its own now (it had none and relied on the
gate), and lists only the subscriptions of the scenarios the key sees: everything for the
master key; a user key is refused it at the gate (403), and would see only its own scenarios.

## 8. Tests (backend, frontend, browser)

Three layers, all run by CI on every pull request (`.github/workflows/deploy.yml`,
job "Build & checks") before anything reaches production:

| Layer | Command | What it covers |
|---|---|---|
| Backend | `pytest -q` (repo root) | pure logic + integration tests on the Postgres server named by `DB_URL` (skipped without one). The session creates a throwaway database next to the one `DB_URL` names (`<name>_t<hex>`, so the role needs the right to create databases), builds it with the real schema and drops it at the end. **Still point `DB_URL` at a scratch server, never at production** |
| Frontend unit | `npm test` (in `frontend/`) | vitest + Testing Library: search-text helpers, API client (retries, URLs, admin key, error messages), locale files (same keys and placeholders in French and English), language provider, error boundary |
| Browser smoke | `python3 scripts/smoke_e2e.py` (repo root) | Playwright drives the **built** interface against a **real API on a throwaway database**: scenario list and language toggle, scenario page (header, corpus, PRISMA, clustering), a two-facet local search that creates a scenario named with its AND |

### The backend suite's database (`tests/conftest.py`, `tests/throwaway_db.py`)

Before collection, the session creates `<DB_URL's database>_t<hex>` on the same server, applies
`schema.sql`, runs the startup DDL (`import main`) and builds the indexes the app's startup
builds, then points `DB_URL` at it: every test runs on the schema production has, which
`tests/test_fresh_db_bootstrap.py` pins against a brand-new database. After each test, one
`TRUNCATE ... RESTART IDENTITY CASCADE` empties the tables it wrote to, and a test that changed
the schema (a table, column, index or trigger) fails at its teardown, naming what changed. A
test that needs another schema takes `scratch_schema` (copies of tables in a schema of its own)
or `scratch_database` (a database of its own, as a deploy finds it before its first start).
`LITEREV_KEEP_TEST_DB=1` keeps the database after the run, to look at a failure.

The suite does not depend on the order of its files: `LITEREV_TEST_ORDER=reverse pytest -q`
runs them in reverse order (the tests of each file in their own), and passes as the forward run
does. Run it after a change to a fixture or to what a test leaves behind.

### Running the browser smoke test locally
```bash
pip install uvicorn                                   # once, in the API virtualenv
cd frontend && npm ci && npx playwright install --with-deps chromium && cd ..
DB_URL=postgresql+psycopg://postgres:postgres@127.0.0.1:5432/postgres \
    python3 scripts/smoke_e2e.py                      # builds the frontend, ~2 min
python3 scripts/smoke_e2e.py --no-build -- --headed -g "two-facet"   # one test, visible browser
```
`DB_URL` can name any database of the server: the script creates
`literev_smoke_<random>` next to it, applies `schema.sql`, boots the API on port 8765
(its startup DDL completes the schema), seeds a 40-article scenario with the seeder
of `scripts/bench_scenario.py`, serves `frontend/dist` with `vite preview` (port 4173,
`/api` proxied to the API) and drops the database at the end (`--keep-db` keeps it).
No OpenAI or Cohere key is passed, so the run is deterministic and offline. On
failure the API log is in `frontend/e2e-api.log`, Playwright's trace and screenshot
in `frontend/test-results/` (CI uploads both as the `playwright-report` artifact).

**Never point it at production**: it creates and drops databases on the server it
is given.

## 9. Before a demo or a presentation

The day before, and again an hour before, run the preflight against production (from
the server, or from a laptop with `--base https://literev-scenario.com/api`) on the
scenarios you will show, in the language you will use:
```bash
WRITE_API_KEY=… python3 scripts/preflight_demo.py --scenario usr-aaa --scenario usr-bbb --lang en
```
One line per check, `OK` / `WARN` / `FAIL`, exit code 1 on a FAIL:
- health: database, schema, full-text engine, memory and uptime, rate limits;
- OpenAI: one cheap real call (a search-strategy translation) proves the key works and
  has quota - without it the briefs, variables and actions do not generate;
- per scenario: the header numbers agree (the audit script runs inside), and every
  artefact a tab shows - clustering, knowledge graph, evidence brief, LLM brief,
  variables, recommended actions, model spec - is cached in the requested language.
  With the write key the missing ones are generated now and awaited (`--wait`,
  default 300 s); without it they are reported so you can open the tab once. Every
  read endpoint is timed (above `--slow-ms`, default 2000, is a WARN).

Then:
- **deploy freeze**: every merge to `main` restarts the API and cuts any search or
  pipeline in flight, so nothing merges from the morning of the session until it ends;
- **the SEIR tab needs measured parameters**: by default it only projects when the corpus
  reports a transmission parameter (R₀ or β). Three gates close it: no parameter at all
  (`no_parameters`), a scenario the extraction marked non-transmissible
  (`not_transmissible`), and parameters extracted but none that drives the dynamics
  (`no_transmission_parameter`). **An explicit user override reopens gates 1 and 2**:
  `POST /scenarios/{id}/seir/projection` with `overrides` simulates anyway and marks the
  answer `forced: true`, with `r0_source: "user"`. That is a deliberate "what if", not a
  literature result, and it must not be presented as one. `GET
  /scenarios/{id}/epidemic-parameters/candidates` says what the corpus holds (no LLM,
  instant); `POST /scenarios/{id}/epidemic-parameters/extract` re-runs the extraction
  alone on a scenario whose spec predates it, as a background job (one per scenario; it
  answers `started`, `GET .../epidemic-parameters/extract/status` follows it and carries
  its `result`; `?wait=true` for a script). A scenario with no such article is not a
  bug, and the tab says so with the counts;
- **build in the language you will present in**: everything the search, the pin and
  the rebuild cache (cluster summaries, brief, variables and model, actions) is produced
  in the language of the toggle at that moment; a tab opened under the other toggle
  regenerates its text on the spot (LLM, 10-40 s). Switch the toggle first, then run the
  searches or the preflight with `--lang`;
- **after a restart** the API warms HDBSCAN by itself in the background
  (`WARM_ON_STARTUP=1`; UMAP runs in a process of its own and compiles there, about 12 s
  at each clustering, section 7a′) and resumes the pipelines the restart cut
  (`RESUME_ON_STARTUP=1`, section 33): a minute after the start, from the first step their
  pass left unfinished, whatever the scenario's age, its card saying so meanwhile. A
  search alone (no pipeline over it) is relaunched for NEW scenarios only:
  never through a full pipeline (`pipeline_done_at` empty) and created less than
  `RELAUNCH_NEW_SCENARIO_HOURS` (48) ago, within `PIPELINE_RESTART_BUDGET` (3)
  relaunches (section 27). An existing scenario's interrupted search is not relaunched:
  it is marked interrupted (`populate_status` error and `populate_interrupted_at`, cleared by
  the next search or pipeline), leaves `/activity`, its card says so, and "Rebuild
  everything" on the card runs it again; a search cut with its pipeline, a new scenario's as an
  existing one's, is run again by the pipeline's resume (marked interrupted alone when the
  pipeline was past its search), never relaunched apart from it. On the deploy that adds `pipeline_done_at`, a
  one-time backfill dates it for every scenario whose pipeline status is done or that holds
  an LLM brief, recommended actions or variables, and, for one older than 48 hours, a
  clustering or an evidence portrait (the search and the Evidence tab write those before
  any pipeline). The log has one `Startup:` line per decision
  ("scénario neuf ... relancé", "scénario existant ... non relancé", or "... reprise à
  l'étape X dans 60 s"). A scenario presented after a deploy that was mid-pipeline finishes
  on its own, from where it stopped; the preflight still warns when the API restarted
  recently. Every search runs the full pipeline once its
  corpus is scored (`AUTO_PIPELINE_AFTER_SEARCH=1`); set it to 0 for a day of many
  throw-away searches if the OpenAI bill matters more than ready tabs;
- **prefer pre-built scenarios** in the session; a live search can take up to the
  federation budget (the larger of `EXHAUSTIVE_FEDERATION_BUDGET`, 2,700 s, and
  `POPULATE_FEDERATION_BUDGET`, 600 s: every search is exhaustive) when a source is slow -
  keep a pre-built one as fallback;
  a search already run in the last 12 hours replays the sources' answers from the
  cache (`SOURCE_CACHE_TTL_S`) and finishes in seconds; `force_live=true` on
  `/populate` asks the sources again;
- **a room sharing one public IP** (audience on the venue Wi-Fi) hits the per-IP
  limits: raise `RATE_LIMIT_GENERAL_PER_MIN` (600) and `RATE_LIMIT_EXPENSIVE_PER_MIN`
  (30: `/ask*`, scenario RAG, full pipeline) in `/etc/literev-api.env` for the day and
  restart the service; `/health` shows the values in force;
- **the ceiling for the whole process on the expensive paths**
  (`RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN`, 120/min by default, not counted for a request
  carrying the write key) and the daily token budget (`LLM_DAILY_TOKEN_BUDGET`, 0 = none;
  the assistant's streamed answers now count in it, the embeddings do not) are the brakes on
  what a day of anonymous use can cost: raise the first for an event, and set the second from
  `/llm-usage?hours=24` (about three times a normal day is a starting point);
- **the daily cost ceiling** (`LLM_DAILY_COST_BUDGET_USD`, 10 dollars by default, see
  section 4) refuses every OpenAI chat call once the Geneva day's chat calls have cost that
  much, assistant included (searches are still scored: the embeddings are never capped): on
  the day of a presentation, read `cost_today_usd` on `/llm-usage` in the
  morning, and raise the ceiling in the admin monitor's Limits section (section 10a, or
  `PUT /admin/limits`) before the session rather than during it: it takes effect at once,
  with no restart. Not in `/etc/literev-api.env`: a ceiling set from the panel wins over the
  file until it is reset there, and the restart would cut the work in flight on the day of
  the presentation;
- hard-reload the browser once before presenting when a deploy happened since the
  last visit, and record a short screen capture of the flows as a network fallback.


---

## 10. Keys: where each one lives (names only, never a value)

The API reads `/etc/literev-api.env`, the canonical file the systemd unit passes it.
Every other file on the search path (`env_files.SEARCH_PATH`) is still read, after it,
for a variable the canonical file does not define. Checked on 12 October 2026 with the
env audit (names and fingerprints only):

| File | Defines |
|---|---|
| `/etc/literev-api.env` | `DB_URL`, `OPENAI_API_KEY`, `WRITE_API_KEY`, `CDS_API_KEY`, `COHERE_API_KEY`, `NCBI_API_KEY`, `RELIEFWEB_APPNAME`, `LIVE_MAX_PER_SOURCE` and `POPULATE_FEDERATION_BUDGET` (moved there by the deploy of #353), and `SEMANTIC_SCHOLAR_API_KEY` and `OPENALEX_API_KEY` once the deploy finds them |
| `/opt/literev-api/.env` | `OPEN_API_KEY` (an OpenAI key under a misspelt name, read by nothing) |
| `/opt/literev-api/secrets.env` | stale copies of `OPENAI_API_KEY`, `DB_URL`, `WRITE_API_KEY`, `CDS_API_KEY`, plus `CORE_API_KEY` (copied to the canonical file by the deploy since 30 November 2026) and the mail settings (copied there too since 2 December 2026; `SMTP_PASS` is now a secret of the GitHub environment "production", written by the deploy): kept as it is, nothing reads from it any more that the canonical file does not hold |

GitHub holds the keys that reach the server through a workflow:

- **environment "production"** (Settings > Secrets and variables > Actions > Environment
  secrets): the Semantic Scholar key, the Cohere key once a paid one exists, and the
  OpenAlex key (free, from openalex.org/settings/api).
  The deploy job (`deploy.yml`, step "Install the API keys kept in this environment")
  writes them into the canonical file on every deploy, before the restart, as
  `SEMANTIC_SCHOLAR_API_KEY`, `COHERE_API_KEY` and `OPENALEX_API_KEY`, reading the first
  of their usual names that is set, as a secret or a variable (`SEMANTIC_SCHOLAR_API_KEY`,
  `SEMANTIC_SCHOLAR_KEY`, `SEMANTICSCHOLAR_API_KEY`, `S2_API_KEY`, `S2_KEY`;
  `COHERE_API_KEY`, `COHERE_KEY`, `CO_API_KEY`; `OPENALEX_API_KEY`, `OPENALEX_KEY`).
  Without its key, OpenAlex draws on a small daily budget shared by the server's IP
  address: on 12 October 2026 it answered 429 "Insufficient budget" to every call after
  the day's searches, until midnight UTC. A key the environment does not hold
  leaves the server's line as it is. The step's log names the usual name that held each
  key, or says that none did, never a value: the deploy of #353 found no
  `SEMANTIC_SCHOLAR_API_KEY` there although the key had been saved in that environment.
  If none of the usual names holds it, save it again under `SEMANTIC_SCHOLAR_API_KEY`
  (a run that serialises the whole secrets context to list the names waits for a manual
  approval, so the step does not). Saved again, all three were found by the deploy of #359
  (13 October 2026), each under its canonical name, and written to the canonical file.
  The admin key (`ADMIN_API_KEY`, section 10a) and the Anthropic key (`ANTHROPIC_API_KEY`,
  section 10b) reach the server the same way, from **secrets only** (never a variable, which
  is readable in clear): `ADMIN_API_KEY` or `ADMIN_KEY`; `ANTHROPIC_API_KEY` or
  `CLAUDE_API_KEY`.
  The university's open-model server (section 10c) the same way: its key from the secret
  `LOCAL_LLM_API_KEY` only; its address and its model from `LOCAL_LLM_BASE_URL` and
  `LOCAL_LLM_MODEL`, secrets or variables.
- the manual **server command** (`server-command.yml`) runs in the environment
  "production-admin": it sees `NCBI_API_KEY` and the SSH deploy secrets, and NOT the
  production environment's secrets. Its `set-s2-key` option found the Semantic Scholar key
  empty for that reason, and is gone (31 October 2026); the deploy is the path that works.

Checking a key without seeing it: `GET /sources/health` (`config.*_api_key`: true or
false), or on the server `sudo python3 scripts/env_audit.py --live`. A workflow log shows
a secret it can read as `***`, and an empty one as blank.

**`ALERT_UNSUBSCRIBE_SECRET`** (WP-33) signs the unsubscribe link of the alert digests
(section 7d). It is not a GitHub secret and no workflow writes it: set it once, by hand, in
`/etc/literev-api.env` (a line the deploy leaves as it is), then restart the API:

```bash
# on the server, as root; prints nothing
grep -q '^ALERT_UNSUBSCRIBE_SECRET=' /etc/literev-api.env \
  || printf 'ALERT_UNSUBSCRIBE_SECRET=%s\n' "$(openssl rand -hex 32)" >> /etc/literev-api.env
systemctl restart literev-api
```

At least 32 characters; empty or shorter, the digests carry no link and the route answers
404. Check its presence without its value: a dry run of the digests answers
`"unsubscribe_link": true` once it is read (`POST /alerts/run-digests?dry_run=true` with the
master key). Changing it voids every link already sent (they answer 400, and the Alerts tab
remains); there is no reason to rotate it unless it leaked.

Every line the API logs, and every traceback, passes `redact_keys` before it is written
(`install_log_redaction` in `api/core.py`, on every handler, uvicorn's included): the
values of the four source keys, of the write key, of the admin key and of the OpenAI,
Anthropic and Cohere keys, any `api_key=` URL parameter, any `api-key` JSON field, any
`X-API-Key` or `X-Admin-Key` header, any `Bearer` credential (the Anthropic SDK sends its key
that way) and anything shaped like an Anthropic key (`sk-ant-...`) come out as `<redacted>`.
Sentry events go through the same scrub. Never set `ANTHROPIC_LOG` (the SDK's debug logging)
on the server. The live
panel and the PRISMA card store a source's failure reason after the same redaction, cut to
200 characters AFTER it, and `GET /sources/health` reports a provider's HTTP status, never
its body (NCBI repeats the key in the body of a 429).

### 10a. The admin key and the live monitor

`ADMIN_API_KEY` opens the owner's live monitor: today's OpenAI chat spend against the ceiling
(the bar), with the day's embeddings on a small line beside it, "not capped"; the last quarter
of an hour and hour (every call's, embeddings included), the chat rate and when it would reach
the ceiling, the cost by purpose, the OpenAI pauses in force (a ceiling's refusal shows as one
pause of the chat roles, the embedding role free), every process running in the API (pipelines, searches,
extractions, passes, the background worker), the pipelines waiting for the budget and the
scenarios a restart interrupted, and the process memory. It is a different key from
`WRITE_API_KEY`, which does not open it (and it must not equal it). Without it, or shorter
than 32 characters, `/admin/monitor` and `/admin/limits` answer 404 and the API logs one
startup line saying why, never the value. Ten refused keys from one address in ten minutes,
and that address gets 429 for the rest of the window.

1. Generate a key on your own machine (never on a shared screen):
   `python3 -c "import secrets; print(secrets.token_hex(32))"`
2. Add it as the secret `ADMIN_API_KEY` of the GitHub environment **production** (Settings >
   Environments > production > Environment secrets). A secret, not a variable: a variable is
   readable in clear.
3. Deploy (any merge to `main`): the step "Install the API keys kept in this environment"
   writes it into `/etc/literev-api.env` like the source keys, and its log says
   `ADMIN_API_KEY: read from ADMIN_API_KEY`, or that none of its names is set, never a value.
4. Open the app with `#admin` at the end of its address (`https://.../#admin`) and paste the
   key in the prompt, which calls it the **monitor key**: the header's "Admin key" is the write
   key, and pasting that one here is refused (and counted). It stays in that browser only
   (`localStorage`, its own entry, apart from the write key); "Forget the monitor key" in the
   panel removes it. Without a stored key nothing of the monitor renders, for anyone.

The same key opens `/admin/memory/tracemalloc`, the allocation tracing of section 7a′.

Every method and every sub-path of `/admin/monitor`, `/admin/limits` and `/admin/memory` meets the key's gate
before the router: without the key, a wrong method or a trailing slash answers 404 (no key on
the server) or 401, never 405 or a redirect that would show the routes exist.

A small rectangle then sits in the bottom-right corner (today's spend against the ceiling and
the processes running); a click opens the panel. It polls every 5 seconds while open, every 30
seconds while closed, and not at all while the tab is hidden.

**The creator's address.** `user_scenarios.created_ip`, the address a scenario was created from
(recorded at creation), is seen only here: on each process row of a scenario, and on the waiting
and interrupted lists, linked to its RIPE lookup. Until 29 October 2026 the list of scenarios,
each scenario's detail and every card served it without any key; no answer without the admin
key carries it now (`tests/test_the_creator_address_is_seen_only_through_the_admin_key.py`).

**Limits.** The panel's third section changes, at run time, a fixed list of settings and
nothing else: `LLM_DAILY_COST_BUDGET_USD` (0 to 500 dollars, immediate, on the chat models
only: its description and its confirmation say so, and the embeddings are never capped),
`OPENAI_PAUSED` (the emergency brake: every paid call refused until it is released, embeddings
included), `PICO_AUTOEXTRACT_ENABLED`
(next worker cycle), `PICO_FULLTEXT_REREADS_PER_HOUR` (0 to 3,000, next worker cycle), `AUTO_PIPELINE_AFTER_SEARCH` (next search), `EXTRACTION_WORKERS` (1 to
16, next extraction run), `EXTRACTION_MAX_CHARS` (4,000 to 1,000,000, next call),
`LLM_REASONING_EFFORT` (next call), `LLM_REASONING_EFFORT_WRITING` and
`LLM_REASONING_EFFORT_EXTRACTION` (next call), `LLM_FLEX_BACKGROUND` (next call, section 34) and `RELAUNCH_NEW_SCENARIO_HOURS` (0 to 720, next restart
and the next refusal by the ceiling or the brake: a pipeline already waiting keeps the decision
written at its refusal, `pipeline_budget_resumes_alone`, so a change relaunches nothing and takes
back nothing its card promised). The article caps are deliberately not there. Raising the ceiling above
today's spend while it refuses calls lifts the refusal at once and relaunches the pipelines it
stopped today, by the rule of the next day (scenarios new at the refusal only).
If the brake is on at that moment, it still holds every call: those pipelines are relaunched
when the brake is released. A pipeline the ceiling refused that was still running its free
steps at the raise ends ceiling-held a moment later: the background worker relaunches it at
its next cycle (the raise's instant is kept in memory; after a restart, it waits for midnight).
Its mark is dated by the refusal, not by its end: a refusal heard only by a step (the structured
extraction runs in its own thread) is dated when that extraction was stopped.
The release of the brake relaunches every waiting pipeline of a new scenario at once, each with
its paid steps: its confirmation says how many. Released while the ceiling is reached, it lets
the embeddings through and no chat call: the confirmation says the chat calls stay refused
until midnight or a raise.

A pipeline whose paid steps the brake refused does not end "done": it waits, like one the
ceiling stopped (`pipeline_budget_paused_at`, with `pipeline_budget_paused_by = 'brake'`). A
new scenario's is relaunched as soon as the brake is released (by the panel at once, or by
the background worker's next cycle), the same day; an older scenario's card says to relaunch
it once the brake is released. Raising `EXTRACTION_MAX_CHARS` makes the papers read from a text
cut at a smaller limit due again, and paid for, at the next extraction run of their scenario:
the confirmation says how many.

The brake and a ceiling changed here reach every process that meters its OpenAI calls, not
only the API: `llm_usage.configure(engine)` gives the overrides its engine. The brake stops
every paid call of those processes, the nightly `embed_corpus.py` included. A ceiling applies
only to their chat calls (a hand-run `scripts/extract_pico_batch.py` obeys it), never to
`embed_corpus.py`, which makes nothing but embeddings, never capped: lowering the ceiling does
not hold the nightly re-embed, only the brake or `OPENAI_ENABLED=0` does. A database that
cannot be read keeps the overrides last read (the file's values only in a process that never
read them), so a timed-out read does not release the brake.

**A dashboard override wins over `/etc/literev-api.env`** until it is reset in the panel
("back to server value"): editing the file and restarting does not change a setting that has
an override. The overrides live in the database (`runtime_setting`, every change logged in
`runtime_setting_change` with its old and new value, never a key or an address), so
`scripts/env_audit.py --live`, which reads files and the process environment, does not see
them: read them in the panel, or `GET /admin/limits` (`source`: override, env or default).

### 10b. Claude or OpenAI for the chat calls

The owner asked on 29 October 2026 to switch between Claude and OpenAI from the monitor.
`LLM_PROVIDER` (Limits section, `openai` by default) decides which provider answers the three
chat roles, from the next call, without a restart:

| Role | OpenAI (`LLM_MODEL_*`) | Claude (`LLM_CLAUDE_MODEL_*`) |
|---|---|---|
| bulk: PICO, metadata, extraction, concepts, parameters, clusters, translation | `gpt-5.6-luna` | `claude-haiku-5-5`, thinking off ($0.10 / $0.50 per million tokens, $0.50 / $2.50 above a 100K-token prompt) |
| write: the brief, the recommended actions, the variables and model spec | `gpt-5.6-luna` | `claude-opus-5-5`, effort medium ($4 / $20) |
| chat: the assistant | `gpt-5.6-luna` | `claude-sonnet-5-5`, effort low ($2 / $10) |
| embedding | `text-embedding-3-small` | stays on OpenAI |

Embeddings never switch: every vector in `document_chunk` was made by `text-embedding-3-small`
at 1536 dimensions, another model's vectors are not comparable, and Anthropic has no embedding
model. The panel shows this table under the switch.

1. Put the key in the GitHub environment **production** as the secret `ANTHROPIC_API_KEY` (or
   `CLAUDE_API_KEY`), never as a variable. The next deploy writes it into
   `/etc/literev-api.env`; its log says `ANTHROPIC_API_KEY: read from ...`, never the value.
   Rotating it is the same step with the new key, then a deploy.
2. The deploy installs the `anthropic` package (`requirements.txt`). The API boots without it,
   and every OpenAI path works without it.
3. Switch in the panel. Without the key, or without the package, the switch is refused in
   place (422) and nothing changes.
4. The switch relaunches the work that waits (the owner's wish of 30 October 2026), by the rule
   of a ceiling raise: the pipelines the ceiling or the brake stopped, of a scenario new at its
   refusal, once, each with its paid steps on the provider now in force; the confirmation says
   how many. Only when calls are allowed: under a ceiling still reached, or the brake, they go
   on as they would have (midnight, or the brake's release). An older scenario's interrupted
   pipeline stays interrupted, relaunched from its card.

Switch in the panel rather than in `/etc/literev-api.env`: the file is read at a restart only,
is not checked like the panel (with `LLM_PROVIDER=anthropic` there and no `ANTHROPIC_API_KEY`,
every chat call fails as a configuration refusal), and a restart relaunches nothing that waits.
The owner moved production's chat calls to Claude on 30 October 2026, the Anthropic account
holding the budget, from the panel once this change was deployed.

Before switching the bulk role over a large corpus, check the Anthropic organisation's rate
limits in the Console, and run one scenario (and `scripts/gold_standard.py`) on Claude: its
safety classifiers can decline dual-use virology. A declined answer raises a named error
("Claude (model) declined the request (refusal, category bio)"): the article is charged an
attempt, a job shows that reason, and the assistant says the question was declined instead of
keeping the partial answer. `LLM_CLAUDE_MODEL_BULK` set to an OpenAI model keeps bulk
on OpenAI while write and chat use Claude. Claude takes no temperature and no seed (API
version 2026-10-21 refuses them), so a repeated call is probable rather than identical: an
unusable scoring question from Claude is asked again at the next populate instead of being
remembered, and an untranslatable variables spec is remembered only after two unusable answers
in a row. The panel's `LLM_REASONING_EFFORT` drives Claude too since 30 October 2026 (the
owner's decision): from low to max it is each Claude role's effort, the bulk role held at high
so its thinking stays off; at none (or `default`) each role keeps its own (bulk medium with
thinking off, write medium, chat low). The panel shows what each Claude model is sent under it,
and `/health` reports it role by role (`llm_requests`). A higher effort makes Claude think
longer, and the thinking is billed as output. On OpenAI the same effort comes out of each call's answer
ceiling, so above none every call gets room to think on top of the ceiling its call site
wrote (`REASONING_HEADROOM_TOKENS` in `llm_usage.py`: 2,000 tokens at low to 64,000 at max;
a ceiling, not a spend). Without it, the effort high met OpenAI again on 13 November 2026
and spent the 300 tokens of an article's metadata thinking: 112 articles were given up in
four hours. The evidence
brief's provenance (`_meta`, and the report's methods) names the model that served it, read
off the answer: when Opus 5.5 declines and the server-side fallback writes the brief, that
model, with `fallback_from`, and the effort the request was sent at. `scripts/gold_standard.py`
records the provider, the effort and the thinking the bulk role is sent at under it.

One meter, one ceiling, one brake. Every Claude call is recorded in `llm_usage` (its model,
purpose and tokens, with the cache reads and writes in `cache_read_tokens` and
`cache_write_tokens`, parts of `prompt_tokens`), priced from `llm_usage.py`'s table
(`LLM_PRICES_JSON` still overrides; a Claude model the table does not carry, an
`LLM_CLAUDE_MODEL_*` naming another, is charged $10 / $50, the dearest Claude list price,
until `LLM_PRICES_JSON` names it), counted by `LLM_DAILY_COST_BUDGET_USD` and refused by the
brake and by `OPENAI_ENABLED=0`, before any request. A call that fails after Claude began to
answer (an overload inside a stream, a dropped connection, a refusal) is recorded too, at what
it had been billed. The monitor shows today's spend per provider under the spend bar, and the
switch's confirmation says what each role costs under each provider, Haiku 5.5's long-prompt
price included ($0.50 / $2.50 above 100K prompt tokens). An exhausted Anthropic credit (402
`billing_error`, or the 400 "credit balance is too low") takes the long pause with the reason
"Claude credit exhausted" on the roles Claude answers (bulk, write, chat), never on the
embeddings, which stay on OpenAI: top up the credit, or switch back to OpenAI, which lifts that
pause at once. A spend limit reached (the 400 "You have reached your specified API usage
limits", the Console's limit or the usage tier's) takes the same pause with the reason "Claude
spend limit reached" and the date access returns: raise the limit in the Console, or switch
back. Neither is charged to the articles. Nothing ever moves to the other provider by itself.

### 10c. An open model served at the university (Hactar), for the chat roles (16 December 2026)

The owner's decision of 16 December 2026: the passes over the articles should stop paying per
token, and real data from hospitals must one day be read without leaving the university. The
university's LLM node, Hactar (STIC R&D cell and the Pôle Innovation Numérique: two AMD Radeon
Pro W7900 of 48 GB, dedicated, no queue; https://www.unige.ch/stic/cellule-rd/hactar), can serve
an open model behind an OpenAI-compatible API. `local_provider.py` speaks to any such server
(vLLM, Ollama's `/v1`, llama.cpp's server, LiteLLM, Open WebUI's `/api`).

What the server needs, in `/etc/literev-api.env` (the deploy writes the first three from the
GitHub environment **production**; the rest are lines written by hand when needed):

| Setting | What it is |
|---|---|
| `LOCAL_LLM_BASE_URL` | The API root, up to `/v1` (`/api` for Open WebUI). Secret or variable. |
| `LOCAL_LLM_API_KEY` | Its key, when it asks for one. Secret only. Masked by `redact_keys`. |
| `LOCAL_LLM_MODEL` | The model it serves, as its `/models` lists it. Secret or variable. |
| `LOCAL_LLM_MODEL_BULK`, `_WRITE`, `_CHAT` | A model per role, when they differ. |
| `LOCAL_LLM_FALLBACK` | `on` (default): a call the node cannot answer goes to the role's own provider. `off`: it fails, and never leaves the university (real data), and so does a role handed to the node while its address or model is missing from the canonical file (`local/<unset>`, a configuration error). |
| `LOCAL_LLM_JSON` | `schema` (default: the JSON schema is sent as is), `object`, or `off`, for a server that refuses schemas. |
| `LOCAL_LLM_REASONING_EFFORT` | An effort the model reads (gpt-oss: low, medium, high); unset, none is sent. |
| `LOCAL_LLM_HEADROOM_TOKENS` | Tokens added to each answer's ceiling for the model's thinking (4000). |
| `LOCAL_LLM_TIMEOUT_S`, `LOCAL_LLM_COOLDOWN_S` | A call's timeout (900 s); how long calls go straight to the fallback after the node failed one (120 s). |

Then, in order:

1. `python3 scripts/local_llm_check.py --long 60` on the API server: the models listed, one JSON
   call, its speed, and whether a 60,000-token prompt fits. It prints counts and booleans only.
2. `python3 scripts/extraction_effort_ab.py --n 30 --effort local --baseline none`: 30 papers
   read again by the open model, compared field by field with what is stored, next to the
   noise floor of the current model read again. Free for the local arm.
3. In the panel (`#admin`, the limits), **Roles on the university server** (`LLM_LOCAL_ROLES`):
   `bulk` (the passes over the articles), then `bulk_chat`, then `all`. The panel refuses a
   value while the address or a model is missing, and its provider row shows the host, each
   role's model, the roles it answers and whether it just failed. Off gives every role back to
   the provider in force at the next call.

What it does: a role handed over names `local/<model>` (`llm_usage.model_for`); its calls pass
the brake and the ceiling like any other, then go to the node, shaped for an open server (no
Flex tier, no stored completions, `max_tokens` with the headroom), and are recorded at $0 under
that name. A call the node cannot answer (unreachable, timeout, 5xx, 429, its key or its model
refused, or a prompt too long for its window) goes to the role's own provider, and so do the
next ones for the cooldown: the role's own model there (the brief to the write model, the
assistant to the chat one), even when one `LOCAL_LLM_MODEL` serves every role, since the model
name carries the role it was resolved for (`llm_usage.LocalModel`); a request it refused as malformed is charged to its article like
any other. A refusal by the node never pauses OpenAI or Claude, and an OpenAI outage no longer
holds the roles the node answers.

The window matters: the structured extraction sends up to `EXTRACTION_MAX_CHARS` (300,000
characters, some 75,000 tokens). Ask for a context of 128K where the model allows it
(gpt-oss-120b does); a smaller one sends the long papers to the fallback.

## 11. The official NUTS list (regions of the whole of Europe)

Without it, the geography of a scenario names regions only in Germany (NUTS 1) and Italy
(NUTS 1 and 2), from the built-in table in `api/geography.py`. To resolve the rest of
Europe down to NUTS 3:

1. Download Eurostat's NUTS attribute table, the codes, levels and names without the map
   shapes: `NUTS_AT_2024.csv` from GISCO
   (`https://gisco-services.ec.europa.eu/distribution/v2/nuts/csv/NUTS_AT_2024.csv`). NUTS
   2024 is the version in force and the one Eurostat's regional tables use.
2. Load it: on a scenario, Extraction, Geography, "Load the Eurostat NUTS file (CSV)" (the
   browser needs the admin key), or `POST /geo/nuts/import` with the file as the body and
   the `X-API-Key` header. The answer gives the regions loaded per level and the countries.
   A new file replaces the one loaded before.
3. Check: `GET /geo/nuts/status` says `loaded`; `GET /geo/resolve?place=...` shows what a
   place resolves to.

The list is read at query time: a later change to the matching rules applies to it with
no second upload. The rules are in the docstring of `api/geography.py`: the official
names are read only inside the country the place or the article names, never when they
are only compass words, and the built-in English names (Bavaria, Lombardy) stay beside them.

Production: `NUTS_AT_2024.csv` loaded on 13 October 2026 (1,932 regions in 39 countries:
123 at NUTS 1, 326 at NUTS 2, 1,483 at NUTS 3). NUTS 2024 has no United Kingdom: its papers
keep their country.

## 12. One database interrogated again, and the key its answer is filed under

A search federates thirteen sources under a time budget of 2,700 seconds. Whatever answers
is kept in `source_query_cache` for `SOURCE_CACHE_TTL_S` and replayed from the database on
the next search with no network call, which is what makes a retry cheap:

- **the sources that failed**: `POST /user-scenarios/{id}/sources/retry-failed`. Only the
  ones whose outcome was `error` or `cut_by_budget` are queried; a failed source is never
  cached, so nothing has to be forgotten first. `GET .../sources/failed` says which they
  are, what will be replayed, and, for a source cut by the budget, how far it had read.
- **one named database, failed or not**: `POST .../sources/{source}/rerun`. It forgets that
  one source's cached answer and launches an ordinary search, so every other source is
  replayed. `resume=false` also forgets the position a cut source stopped at, which makes
  it reread from the beginning instead of continuing.

Both read the key the LAST SEARCH filed its answers under, which that search records in
`prisma_identification.source_query_hash`. The key covers the query, the filters, the
per-source cap, the mode and the BOOLEAN that was actually federated, and that last part
matters: a natural-language question is translated before it is sent, and an OR facet
widens the boolean, so two scenarios can carry the same question and federate different
queries. Three did on production. Deriving the key outside the search would mean
translating the question again, so the readers read the recorded one and fall back to
deriving it only for a scenario searched before the key was recorded (for a pasted boolean
strategy, which is every partner review, that derivation is the same key).

What to check when a retry seems to query more than it should: `GET .../sources/failed`.
An empty `replayed_from_cache` on a scenario that was searched means nothing is cached
under the key, so the next search is a full one. Either the answers expired, or the
strategy was edited (`PUT .../search-strategy` forgets them on purpose, since the corpus
must be rebuilt on the new boolean and the old answers belong to the old one).

---

## 13. Reading the completeness panel when the figure and the state disagree

**What only a person can do** (29 December 2026) comes beside it, under `human`: the double-blind
disagreements to settle, and the observations of the relevant papers a reviewer checked over all
of them. The review page reads it: the extraction step is done once every observation is checked,
the screening step once no full text waits, and the brief is proposed only once the records above
the threshold are screened. `human` is `null` when it could not be read.

`GET /user-scenarios/{id}/outputs` answers, line by line, what a finished scenario should
hold. Two kinds of line:

- an **artefact** is built once and stored, so it can be missing, or older than the corpus;
- a **coverage** is a fact cached on each article, so it is partial until every article
  carries it.

Two coverages are bounded by what the papers themselves can say, and those two show a
figure and a state that do not move together:

- **Epidemiological parameters**: "221 of 819" is the yield, the papers that report an R₀,
  an incubation period, a case fatality. The pass reads the title, the abstract and the
  full text of the whole relevant subset to find them, and dates every article it read
  (`epi_params_at`), the one that measures nothing included. So the state is `ready` at
  221 of 819: the 598 others were read and hold no measurement term, and no spending will
  put one there. `GET /scenarios/{id}/epidemic-parameters/candidates` counts the candidates
  with no model call, and that count is the one the pass works through.
- **Place of each study**: "630 of 819" is what the map places. The work behind it is the
  extraction, so the state follows the extraction: a study that was read and names no place
  is a fact about the paper, not a gap.
- **Cross-encoder scores**: a cross-encoder compares the question to a text, so a record
  with no abstract (or fewer than 30 characters of it) has nothing to give it and will
  never carry a score. The scan does not select it, `GET /scenarios/{id}/rerank/status`
  counts it as `unscorable`, and the panel now agrees: of the 9,772 scores reported
  missing across the four partner reviews, 471 can be posted and 9,301 cannot.

What this means in practice: the per-article price the panel announces counts the articles
the WORK has not reached, never the articles that carry no fact. Before this rule those
lines read "partial, one model call per article" for ever on all four partner reviews, and
pressing the button did nothing because every candidate was already extracted. If a line
looks stuck at partial, read the tooltip on its figure: it says how many papers were read.

The same panel can no longer lose a half it could measure: the two reads, the coverages
and the artefacts, each take their own connection. They shared one, so a single column the
panel reads and the database does not have left the transaction in error and turned every
line into "nobody knows", including those sitting there readable.

## 14. The question the two relevance scores judge on

Both relevance scores compare a record to one text: the cosine of an OpenAI embedding, and
Cohere's cross-encoder. That text used to be the scenario's query, so on a partner review a
Boolean strategy of 3,211 characters of MeSH terms, synonyms and parentheses once the field
tags are stripped. Neither model reads that as a question, and it shows: measured with
`POST /scenarios/{id}/relevance-probe` on the 1,467 records the ISS team decided (1,447 of
them carrying an abstract the cross-encoder can read), the cosine scored AUC 0.538 and Cohere
0.512, both at chance. The same question written as one sentence lifts both (+0.055 and
+0.072 paired record by record). Asking production for a question from that review's own
4,041 character strategy then measured better still, prompt v2 reaching AUC 0.637 and AP
0.085 where that strategy scores 0.490, a shade below chance: screening the top tenth of
the corpus finds 19 per cent of the papers the team kept, against 3 per cent on the
strategy. The same content written as a 1,263 character paragraph is the control that
matters: on the cosine it was worth no more than the strategy (0.537), and on Cohere it
stayed below the sentence (0.552). More text is not better, which is why the prompt asks
for 40 to 90 words and the stored question is bounded at 1,500 characters.

A scenario can therefore carry that sentence, in `user_scenarios.scoring_question`:

- `NULL` means nobody asked the question, and both scores read the query, exactly as before.
  This is the state of every scenario created before the change, the four partner reviews
  included, and nothing moves them out of it on its own.
- `''` means it was considered and there was nothing to add: the query is already a
  sentence, so the model is not asked again.
- a sentence is the text both scores receive.

Where each thing happens:

- the **search screen** proposes it while the strategy is still editable
  (`POST /scoring-question`, which writes nothing), shows it beside the Boolean, lets the
  user rewrite it or ask for another, and sends whatever is on screen with
  `POST /user-scenarios`. So what the scores will judge on is what was read before the
  search, and it is stored only on a scenario that is really new: an existing one returned
  by the create upsert keeps its own, which is what protects a review under way;
- a **new** scenario that arrives without one (the API, a script) gets one at its first
  populate, and only if it carries no score yet (`ensure_scoring_question`,
  `api/relevance.py`). A corpus that is already scored would otherwise hold scores
  answering one question and an order answering another, and reconciling them means
  rescoring everything, which Cohere bills;
- a **reviewer** writes, replaces or removes it from the Strategy tab,
  `PUT /user-scenarios/{id}/scoring-question`: a sentence saves it, `""` removes it, and a
  body with no `question` asks the model for one. `GET .../search-strategy` reads it back.
  On a scenario that already carries scores the first call is refused with 409 and the
  count of scores it would stale; `confirm: true` passes, and nothing is written or spent
  on the refusal;
- the two scoring functions resolve it at their own edge (`scoring_query_text`), so no
  scoring path can bypass it, and the fingerprint of the last full pass is taken on the
  same text: rewriting the question is what makes the next pass a full one.

Two traps worth knowing. The cache key carries the PROMPT VERSION
(`_SCORING_QUESTION_PROMPT_VERSION`, `api/search.py`): without it a sentence already
written for a strategy would be served for ever, and a better prompt would reach only
strategies nobody had searched yet, so bump that constant with any prompt change meant to
produce another sentence. And a threshold does not survive a change of question: another
text gives another scale of scores, so the threshold chosen against the previous
distribution no longer cuts the same subset, and has to be chosen again. On the ISS
decisions, at an unchanged 0.5755, the included papers that clear it went 11, then 50, then
34 across three texts that each ranked better than the last.

What it costs: writing the question is one `bulk` model call per distinct strategy, cached
in `search_strategy_cache` under a versioned `sq<n>:` key. Changing it on a review that already holds
scores costs a full rescore, Cohere included, and the tab says so before anything runs
(`scores_stale`). Saving by itself rescores nothing and moves no article.

## 15. The PRISMA identification counts every search, not the last one

PRISMA 2020 asks for the records identified per database over the whole review. A living
review is searched more than once, and each search used to overwrite the figures of the
one before: on the COVID exposure review the table read 104,580 identified from databases
and 49,039 "kept from earlier searches", so a methods section would have published 104,580
for a review whose databases supplied far more. The figures were not wrong, they did not
answer the question asked.

`user_scenarios.prisma_identification` now carries the searches themselves:

- `rounds` holds one entry per populate, oldest first, each with its date and what each
  database supplied, bounded at `PRISMA_MAX_ROUNDS` (20). A rebuild adds none: it queries
  nothing, it recounts.
- `records_by_source_all` and `records_identified_databases_all` are the exact sums over
  those searches, served only past one known search, since with a single one they would
  repeat the last-search figures and read as a total they are not.
- `records_identified_floor` is for a review searched before the searches were kept, whose
  history cannot be reconstructed. It adds this search to the records kept from the earlier
  ones, which is a LOWER bound, never a total: the duplicates of those searches are no
  longer counted. The panel says so in those words, and the next search replaces it with
  the exact sum.

What this means for the four partner reviews: their table keeps reporting the last search
plus the floor until one of them is searched again. Nothing can recover the detail of what
each database returned in their earlier rounds, because `source_fetch_cursor` keeps a row
only while a source is cut off mid-read, and `source_query_cache` is keyed by query, so a
second search on the same query overwrites the first.

## 16. The cross-encoder is off, and what that means

Cohere's cross-encoder no longer runs. The decision is a measurement, not a precaution:
on the 1,467 records the ISS team decided, with the SAME question given to both scores,

| ranking | AUC | top 5% | top 10% | top 20% |
|---|---|---|---|---|
| cosine of the embedding (free) | **0.644** | **10%** | **19%** | **38%** |
| Cohere cross-encoder (billed) | 0.585 | 6% | 11% | 18% |
| the two fused by rank | 0.622 | 8% | 12% | 33% |

and the same order holds on all three query forms tried (Boolean 0.538 against 0.512,
hand-written sentence 0.593 against 0.584). The free one wins, and the billed one had run
up 151 dollars across 960,321 scored documents.

`CROSS_ENCODER_ENABLED` (`COHERE_RERANK_ENABLED` in the environment) is off by default.
The refusal sits inside `_cohere_rerank`, the one place the money leaves from, so no
caller can spend whatever it does; the scan stops before even reading the corpus and says
`skipped_disabled`; the completeness panel stops asking for a pass that will not come; and
the button that launched a catch-up scan is gone from the threshold bar.

The interface says nothing of it while it is off (owner's request, 29 October 2026). The
pages read the switch from the payloads they already load, `cross_encoder_enabled` in a
scenario's detail and in `/search/limits` (`frontend/src/lib/crossEncoder.ts`), and then
show no rerank line, no "Cohere (rerank)" light, no rerank slider, coverage line or footer,
no rerank score on an article, no rerank curve, no cross-encoder row in the readiness
strip's detail, no "refining the ranking" step or notice on the search page, and no "off"
badge either. The texts that spoke of two scores (the scoring
question's hint, the rescore button's tooltip, the scoring progress and end messages) have
a variant that speaks of the semantic score alone. Switched back on, the interface is as it
was.

The 960,321 scores already stored stay, and nothing recomputes them. But nothing of them
DECIDES any more either, which was the first attempt's mistake: leaving the gate and the
order in place kept nothing, it only froze two decisions onto a signal that will never be
computed again.

- **The relevance gate.** `_get_scenario_rerank_threshold` and
  `scenario_rerank_threshold_sql` read 0 while the cross-encoder is off, whatever the row
  holds. A stored threshold cut the corpus by two rules: an article already scored below
  it stayed out for good, while an article that arrived afterwards, with no score, passed
  freely. Three reviews carried one, and it was doing most of the screening: HPAI
  exposure ISS B held 1,019 records above its cosine threshold and the rerank gate removed
  563 of them; COVID susceptibility held 1,013 and the gate removed 913, leaving a relevant
  subset of 100. Those subsets widen back on deploy, which only ADDS articles, and the
  background enrichment worker then extracts the PICO of the newcomers, 50 per 30-second
  cycle. The stored value is kept and still served as `rerank_threshold_stored`, with
  `rerank_threshold_dormant` saying it sleeps; the threshold bar shows neither a slider
  that cuts nothing nor the sleeping value, and a save no longer overwrites it.
  To restore one deliberately: `PATCH /scenarios/{id}/settings` with `rerank_threshold`,
  which takes effect only if the cross-encoder is switched on again.
- **The order.** `relevance_order_sql` drops the rerank clauses while it is off. This is
  coherence, not quality: `(rerank_score IS NOT NULL) DESC` put every scored article ahead
  of every unscored one, so on a review whose scan had stopped halfway the queue showed the
  old block first whatever the relevance. That order is not cosmetic, it decides the
  Corpus tab, the exports, which articles the enrichment reads first, which the brief
  quotes, and which the clustering and the graph project. On the ISS B stored scores both
  signals are near chance anyway (AUC 0.512 for the rerank, 0.538 for the cosine, both
  answering a 4,041-character Boolean string); what separates them is that the cosine can
  still be recomputed on a question and reach 0.637, and the rerank cannot.

Every one of those reads the switch AT READ TIME, so switching the cross-encoder back on
restores the previous meaning with no migration. Four SQL fragments that used to be module
constants (`digest._relevant`, `alerts._relevant_gate`, `exports._by_ids_sql`,
`knowledge_graph._kg_node_sql` and `_concept_rows_sql`) are built per call for that reason:
as constants they froze the gate and the order at import, and the similarity graph was
still ranking on the muted score.

To re-measure, set `COHERE_RERANK_ENABLED=1` on the server for the length of the
measurement and use `POST /scenarios/{id}/relevance-probe` with `cross_encoder: true`,
which writes nothing. That probe is how this was decided, and it is how it would be undone.

## 17. Choosing a similarity threshold, and what the threshold is for

**When the paid steps wait for it.** A pipeline's paid steps (full text, PICO, metadata,
extraction, concepts, brief, variables, actions) run on the relevant subset. Since
30 October 2026 (the owner's decision) they run on the default threshold, nobody having
chosen one, when it keeps at most `PIPELINE_AUTO_ENRICH_MAX_ARTICLES` articles (1,500); above
that they wait for a chosen threshold and the card says how many the default would keep.
Keeping the starting value ("Keep 0.45" in the next action, or applying the bar as it stands)
is a choice and not a move: no cached result is dropped nor called out of date, and a pipeline
is launched only if the reading waited for that choice or something else changed. A
scenario with not one score (the embeddings refused: OpenAI's credit spent) is "not ranked
yet": no threshold can help, the card says so, and the background worker relaunches a new
scenario's pipeline once the embeddings work again (`relaunch_unranked_pipelines`, the first
time after 30 minutes, then twice as long each time, up to six hours).

The threshold does **one** job: it decides membership of the relevant subset, the set that
every extraction, the brief, the PRISMA counts and the completeness panel read. It is not
what puts papers in front of a reviewer first. That is the ORDER
(`scenario_store.relevance_order_sql`), and above the order sits the classifier trained on
the reviewers' own decisions (`api/learning.py`), which needs three includes and three
excludes to start and then beats every cosine cut: on the ISS team's review the cosine
order needed 66% of the records screened to reach 90% of the 73 papers they included, and
the classifier 35%. Tightening the threshold does not seed that model faster, since the
first six decisions come off the top of the order either way; it only removes articles
from the subset everything downstream reads.

**No absolute cosine value is portable.** On HPAI exposure ISS B, scored on its question,
the start value of 0.45 keeps the top 46% of the corpus while 0.5755 keeps the top 9%. The
same number means something different on the next corpus, which is why a threshold nobody
has set is reported as "default, not chosen" (`threshold_chosen`) and why the curve exists.
Read a cut as a share of the corpus, never as a number with a meaning of its own.

**How to measure that share, and how not to.** The curve's `kept_scored` is counted in SQL
over every candidate, so it is exact: take the share from there. A share taken from a
sample of the corpus is easy to get wrong, and was wrong twice here. The corpus is served
in RELEVANCE order, so a sample of its first N ranks is the top of the corpus and not a
sample at all; and a sample spread evenly over the ranks has a resolution of one stride,
which is useless at the top, where every threshold lives: with a stride of 5,000 on this
corpus, every record above 0.5755 fell in the first block, so the share could only be read
as somewhere between 0.5% and 9.5%. What works is a weighted sample, dense at the top and
sparse below, each block carrying the span of ranks it stands for. That one lands within
8% of a count production can check (it estimates 1,100 records above 0.5755, against 1,019
counted).

**Read the cut against the decisions, not against the article count.** The threshold curve
(`GET /scenarios/{id}/threshold-curve`) now reports, per point, `found` of `found_of`: how
many of the articles the reviewers INCLUDED would clear that cut on score alone, plus
`found_rejected` on the ones they excluded, and `decided` carries the base rate. Those
articles pass the gate through their decision whatever the threshold, so this is not what
the cut removes; it is what the cut is worth. Measured on ISS B (1,467 decisions, 73
included, a base rate of 5.0%), with the scores recomputed on a scoring question:

| cut | share of the corpus | of the 73 included | share included above the cut |
|---|---|---|---|
| 0.437 | top 50% | 70 (96%) | 5.3% |
| 0.503 | top 30% | 63 (86%) | 6.1% |
| 0.537 | top 20% | 55 (75%) | 6.7% |
| 0.569 | top 10% | 43 (59%) | 7.0% |
| 0.596 | top 5% | 32 (44%) | 7.8% |
| 0.648 | top 1% | 11 (15%) | 10.3% |

So the honest answer to "which threshold gives the best chance that a paper above it is
relevant" is: the tightest one, and it is a bad trade. Tightening from the top half to the
top 1% multiplies the density by 1.9 and loses 59 of the 73 papers. A cosine cut cannot
separate this corpus, and no cut will: that is a property of the score, not of the number.

**What to do instead.** Keep the cut loose enough to hold the papers (the top half of the
corpus held 96% of the includes here, and the 0.45 start value 93%), give the review a
scoring question so the score answers the review rather than a Boolean string (section 14:
AUC 0.637 against 0.538), and let the classifier do the finding as the decisions arrive.
A tight threshold buys a smaller extraction bill, not a better review, and section 16 is
the cautionary tale: a second cut on a score of AUC 0.512 was holding 913 of 1,013 articles
out of one review's evidence.

## 18. An article with nothing to read is not an extraction gap

Three passes READ a paper and cost a model call per article: the PICO, the extraction and
the concepts. None of them takes every paper. Each needs enough text, and each gives up
after three attempts on a paper that keeps coming back unreadable. The completeness panel
counted every relevant paper without the artefact as a gap to fill, with a per-article cost
beside it, so it asked for ever:

- a PICO on a record of 40 characters of abstract, which is relevant from 30
  (`ABSTRACT_MIN_CHARS`) and extractable only above 50 (`PICO_MIN_ABSTRACT_CHARS`): the
  gap between the two literals was a permanent gap on screen;
- an extraction on a paper three attempts had already abandoned;
- concepts on a paper with no PICO and no abstract long enough to annotate.

The rule is not copied into the panel. Each pass writes it where its worker lives, as a
pure function, and the panel READS it:

| pass | the predicate | enough to read | attempts |
|---|---|---|---|
| PICO | `api/enrichment.pico_extractable_sql` | abstract > 50 | `PICO_MAX_ATTEMPTS` = 3 |
| extraction | `api/extraction.extraction_possible_sql` | abstract >= 80 or a stored full-text chunk | `_MAX_ATTEMPTS` = 3 |
| concepts | `api/knowledge_graph.concepts_annotatable_sql` | a PICO, or abstract > 80 | `CONCEPTS_MAX_ATTEMPTS` = 3 |

Each returns TRUE or FALSE and never NULL, because the panel reads it under a `NOT (...)`:
`jsonb_typeof(NULL)` is NULL, and a NULL there lost the article and made it a gap again,
which is exactly the bug in miniature. `n` still counts the FACT, so the figure on screen
is never rounded up; it is the STATE that stops being partial for ever.

One consequence, found by CI rather than by reading: `pico_attempts` (with
`pico_fulltext_attempted` and `abstract_backfill_attempted`) was created inside the
background enrichment worker's own thread, after the application had started serving. A
query that reads it raced that thread, and on a fresh database it lost: the panel's
aggregate is ONE statement, so a single missing column turned all seven coverage rows to
`unknown`. The three now live with the other columns a query reads
(`schema_boot._ensure_bibliographic_columns`, run at import). A column a request reads
belongs in the startup DDL, never in a worker.

`tests/test_nothing_to_read_is_not_a_gap.py` pins all of it: that the rule is one rule
(the panel's `done` contains each worker's own predicate, and no bare literal), that the
panel counts as done what no pass will produce, and that dropping those three columns
reproduces the `unknown` rows while the startup DDL brings them back.

## 19. What an extraction pays: once per paper

The OpenAI bill of 28 October 2026: the structured extraction made about 2.6 calls per relevant
article over 36 hours, 3.2 over a week. One run costs about one call per article; the rest came
from reading a paper from its abstract and again when its full text arrived, from runs reading
stale lists (two scenarios sharing an article, a run that kept its list across a rescore), from
the condensed retry of a cut answer, and from the SDK's own retries. The owner decided (29 October):
no confirmation gate before an extraction, each paper read once, after its full text, a ceiling of
10 dollars a day (section 4), and fewer calls per paper. What that means on the server:

**Read once.** A paper is extracted when the outcome of its full text is definitive
(`scenario_store.fulltext_settled_sql`): a full-text chunk is stored, or the full-text step tried
and settled that none will come. The outcome of each attempt is on the article:

| `fulltext_outcome` | meaning | settled |
|---|---|---|
| `stored` | a full text is stored (a download or a reviewer's upload) | yes |
| `not_found` | no readable open-access text | yes |
| `refused` | the text found was not the paper (`fulltext_refused_reason`, below) | yes |
| `error` | a service or the server failed (`fulltext_errors`, counted only `FULLTEXT_ERROR_RETRY_S` after the previous one) | after `FULLTEXT_SETTLE_ERRORS` (2) |
| none, `fulltext_checked_at` set | an attempt from before the outcome was recorded (classified once at boot, below) | yes |
| none, never tried | | no: the paper waits |

Until then the paper WAITS, and the extraction panel says how many ("waiting for their full
text"), and of them how many wait on a source that did not answer (`n_waiting_fulltext_error`,
"asked again by itself after 6 hours"). Every pass that fetches full texts ends by asking again
what it left in error (`pipeline.settle_waiting_fulltexts`, network only, error delay or not): a
paper never looked for gets its outcome, and a passing failure (a 503 of a moment) has its second
chance at once, for free. But an error repeated at once settles nothing: it is the same outage
(the OpenAlex budget spent until midnight UTC, a source's 429), and counting it settled the paper
in the same pipeline step, read it from its abstract, and left its text, found the next day, to a
priced re-read. An error counts toward `FULLTEXT_SETTLE_ERRORS` only `FULLTEXT_ERROR_RETRY_S`
(6 h) after the last error that counted (`_stamp_fulltext_check`); a retry in between that
errs again is neither counted nor dated, so the delay runs from the first error of the series. Nothing waits on nobody: the background
worker (`pipeline.follow_up_fulltext_errors`, every `FULLTEXT_FOLLOW_UP_EVERY_S`, 900 s) asks again
the relevant papers whose error delay has passed, in scenarios that have run an extraction (or
whose pipeline's extraction step found every paper waiting: it dates that pass), which
settles each (a text, none, a refused page, or a second spaced error), then starts the scenario's
extraction (or queues it on the one running) for the papers it settled ALONE (`only_ids`), which
reads them once: nobody clicked that run, so nothing else the scenario has pending (a version
move, a larger text limit) is paid by it. The panel's button fetches
exactly the papers it counts as waiting, then reads (phase `fulltext` in `job`); a scenario's
full-text batch (`POST /fulltext/fetch`, the readiness panel's action) asks its relevant errors
again too (`retried_errors`). The attempts WP-10 dated before the outcome was recorded get one
at the first boot (`fulltext_legacy_outcome_v1` in `schema_migration`,
`classify_legacy_fulltext_outcomes`): WP-10 backdated an error by 6 days 18 hours, so an attempt
dated more than half that before the boot is an `error` (waiting, one counted), the others
`not_found`; an error is never taken for `not_found`. A paper read once from a
definitive outcome is NOT read again by itself when a text appears later: that automatic re-read
was the largest second call. The panel offers it instead, with its price: `n_upgradable` papers
read from their abstract with a full text stored since, about `upgrade_estimate_usd` (the average
cost of a full-text-sized `extraction:chat` call of the bulk model in force metered over 30 days,
its cache reads at the cache rate; when fewer than 50 were, the measured call of 10k prompt and
3.1k output tokens at that model's price: $0.0057 on gpt-5.6-luna, about $0.0024 on Haiku 5.5). `POST /user-scenarios/{id}/extraction/run?reread_fulltext=true` reads exactly those; its
answer gives `n_reread` and `estimate_usd`. Only a stored text the extraction would READ is
offered: more than 500 characters in all its chunks (`FULLTEXT_READ_MIN_CHARS`, the rule of
`_article_text_info` and of `fulltext_readable_sql`); a shorter one (an old stored scrap, a short
upload) is read as the abstract, and offering it paid for the same abstract at every click. A newer
`EXTRACTION_VERSION` or a text cut under a smaller `EXTRACTION_MAX_CHARS` still re-reads, as
before: those are deliberate operator changes.

**A text supplied by a reviewer (29 December 2026).** In the full-text stage and on an open
record of the list, the owner or a reviewer attaches the PDF of an article or a link to it
(`api/fulltext_supply.py`). The text serves every review that holds the article, and the screen
says so before sending. A text already held is replaced only when asked, and never when another
review reads it: only the master key can then change it, in the database. The replaced chunks are
kept as `fulltext_refused`, with `refused_reason = 'replaced'` and their former type. No model is
called by the request; what had been extracted from the replaced text is read again at the next
extraction of the review. The journal of the review says who attached what (`stage = 'text'`).

**The full texts never looked for (30 November 2026).** The full-text step runs inside a full
pipeline, on the relevant subset of that moment: a paper that becomes relevant afterwards (a
threshold chosen later, scores recomputed, a search that links papers already in the database, an
inclusion by hand) was never looked for, and every extraction waited for it or read its abstract
only. On 30 November, 50,067 relevant papers of 35 reviews had never been looked for: 45,545 in 9
reviews whose pipeline waits for a chosen threshold (left to it), 4,482 in 26 reviews whose
pipeline runs, 4,459 of them already in the database when that pipeline last ran. The background
worker now looks for them (`pipeline.backfill_never_looked_fulltexts`): up to
`FULLTEXT_BACKFILL_PER_PASS` (500) papers per pass, shared among the reviews and downloaded
together, `FULLTEXT_BACKFILL_WORKERS` (10) at once, one pass every `FULLTEXT_BACKFILL_EVERY_S`
(900 s) or as soon as a longer one ends, in a thread of its own; only relevant papers with no
outcome and never dated (`fulltext_checked_at` empty), only in reviews whose pipeline's steps may
run (`pipeline_enrich_gate`) and whose pipeline is not running. No model call: a text found is
embedded, as every full text is (a few cents for the whole backfill), and it starts no
extraction. Its first two passes (100 papers each, 5 workers, before the CORE fix below) took
about an hour each and stored a text for 24 and 29 of them. A review that waits for its threshold joins once the threshold is chosen. Its log
line: `fulltext backfill: N papers of R reviews looked for, F texts stored; L left`.

**The re-reads keep their own pace (11 December 2026).** A text the backfill stores makes the
paper's reading card (its PICO, written from the abstract) due for one re-read from the full
text, and the background worker took fifty of them a cycle, at the pace the texts arrived: 2,545
re-reads in one day, about 15,000 background calls. The backfill keeps its pace; the re-reads take
theirs, `PICO_FULLTEXT_REREADS_PER_HOUR` (120 by default, 0 to 3,000 from the panel's limits, 0
holds them), spread evenly with at most a minute's worth at once (`schema_boot.pico_reread_room`).
Only those re-reads wait: a new card and a weak one are written at once, as before
(`background_pico_sql("cards")` first, then `background_pico_sql("rereads")` within the room).
The monitor's `last_cycle` says `pico_rereads` (taken this cycle) and `pico_rereads_room`, and
`pico: "held"` when nothing else is left and the re-reads wait their turn. A pipeline's own PICO
step and an explicit batch are not capped: someone is waiting for them.

**CORE does not hold the full-text step (30 November 2026).** With the search's key, CORE's API
answered HTTP 500 to every request (a DOI search, a work by its id) and 429 once its budget of 150
was spent; `_ft_get` waited out each 429 ten seconds at a time, three times per paper, behind a
30 s timeout, and the backfill above read about one paper a minute. CORE is now asked through
`_core_get`: a `CORE_FULLTEXT_TIMEOUT_S` (10 s) timeout, one retry, no wait on a 429, and a
breaker shared by the download's workers: `CORE_BREAKER_FAILS` (3) calls in a row without an
answer leave CORE out for `CORE_BREAKER_PAUSE_S` (900 s), then it is asked again once; an answer
closes it. Its log line: `CORE's API did not answer N calls in a row: the full-text step leaves
it out for 15 min`. A paper CORE could not be asked about keeps `core_api:paused` among its
reasons, an unanswered one: it waits and is asked again (two spaced errors settle it), never
read from its abstract on CORE's silence. To see what CORE answers: `GET /sources/health` (below).

**CORE, once and for all (30 November 2026).** CORE failed for months in ways nobody saw until a
search or a backfill came out thin. What was found, looking everywhere:

- *CORE's outage is CORE's.* From November its API answered HTTP 500 to every request, with our
  key or without, even the example of its own documentation; its body says why: `Azure search
  failed with status code: 503 ... Reduce the rate of requests, or adjust the number of
  replicas/partitions`, its search backend out of capacity. Nothing we send causes it and no code
  of ours makes CORE answer. A 500 can also be a query CORE's backend refused (`... status
  code: 400`): the source's error now carries CORE's own words (`core_error_text`), so the two read
  apart on the PRISMA card. Support: theteam@core.science; a lost key is restored from
  core.ac.uk/services/api.
- *CORE's retry time was never read.* It names an instant in `X-RateLimit-Retry-After`
  ("2026-11-30T12:49:42+0000"), not seconds in `Retry-After`: every refusal was waited out by a
  guess. `retry_after_seconds` reads all three forms, for every source.
- *A CORE 429 was taken for an anonymous one* (`wait_out_rate_limit` without `keyed`): it waited
  2, 4, 6 s and its message said "a key would raise it" although the call carried the key. Keyed
  now, waited as CORE says.
- *Paging past 10,000.* The per-source cap is 20,000 records; CORE pages by `offset` up to 10,000
  a query only, so a strategy with more hits ended the whole source in `error` after 10,000
  records read. Capped at `CORE_OFFSET_MAX`; the total CORE announced says what was left.
- *The budget.* A registered key has 1,000 tokens a day (5,000 for academic use), a search 3 to 5,
  a DOI lookup 1 or 2: a full-text backfill asking CORE for every paper would spend the
  searches' day. Below `CORE_FULLTEXT_RESERVE` (0.5) of CORE's window, the full-text step leaves
  CORE out until the instant CORE names (`_core_budget_note`).
- *While CORE is left out on its silences* (its breaker open, `core_down`), its silence no longer
  holds a paper with a DOI that every other service answered for (`core_silence_ignored`): it is
  settled, read from its full text found elsewhere or from its abstract, instead of waiting six
  hours and only in reviews that had run an extraction. A CORE record, or a paper without a DOI,
  still waits: only CORE holds its text. CORE held back for its budget reserve alone is not down:
  the paper stays `unanswered` and is asked again once the reserve lifts.
  A search tries CORE once while it is known down, instead of a minute of retries.
- *The key lived in the wrong file.* `CORE_API_KEY` was only in `/opt/literev-api/secrets.env`,
  read last and described above as stale copies: a cleanup would have switched CORE off without
  a word (the source `skipped: no_api_key`). The deploy job copies it once to the canonical file,
  and writes it from the GitHub environment "production" (secret `CORE_API_KEY` or `CORE_KEY`)
  when one is set there.
- *Nobody watched it.* `/sources/health` did not probe CORE. It now does, with CORE's own words,
  and the background worker checks CORE once an hour (`sources.watch_core`, one token): its
  state (`up`, `limited`, `down`, `no_key`) and since when in the table `source_health`, shown by
  `/sources/health` (`watched`) and the owner's monitor (`sources`). An outage that lasts
  `CORE_WATCH_ALERT_AFTER_H` (6) hours is emailed once to `SOURCES_WATCH_EMAIL` (a variable of the
  GitHub environment "production", written by the deploy; needs `SMTP_HOST`), and its end once.

**The AI providers' credit, watched (2 December 2026).** On 1 December at 22:23 the OpenAI credit
ran out ("You have no credits remaining"): embeddings, extraction, PICO and briefs were refused,
and the owner learned it the next day. A refusal for want of credit is now recorded per provider
(`core._PROVIDER_CREDIT_REFUSED_AT`, set where the pause is set), and the worker reads it once a
minute without calling anyone (`sources.watch_providers`): refused after its last answered call
(`llm_usage`) is `no_credit`, kept across a restart until a call is answered again. Its row in
`source_health` (`openai`, and `anthropic` when a chat role is on Claude) shows in `/sources/health`
and in the owner's monitor; `SOURCES_WATCH_EMAIL` is emailed once `PROVIDER_WATCH_ALERT_AFTER_MIN`
(10) minutes into the refusal, then once the provider answers again. Adding credit is enough: the
extraction requests and the background reading resume by themselves; a pipeline cut by the outage
ends with its paid steps undone and is relaunched from its card.

**One article, one call at a time.** Right before each paid call, one statement claims the
article (`extraction_claimed_at`, `extraction_claimed_by` = host:pid:run) only if no live run
holds it, it is STILL in the scenario's relevant subset at the threshold in force, it STILL
needs the read, and the scenario's scores answer its current scoring question (below); otherwise
no call and no charge, counted `stale` (left the subset, or written by another run) or `busy`
(another run holds it) in `job`. A job calls an article at most once, whatever came of the call:
a later generation never lists it again, nor one another run held. A claim older than
`EXTRACTION_CLAIM_STALE_S` (1,800 s: twice the 600 s timeout, plus margin) is taken over. At
startup the claims of an earlier process of this host are released (`release_claims_of_this_host`,
in the background): this assumes ONE uvicorn worker, as production runs; with several, only the
stale window frees them.

**A subset that moves during a run.** `corpus_moved_at` changes for a rescore crossing the gate
and a threshold change, but also for every screening decision that crosses the gate, a manual
addition, a living-review link: ordinary review work during a long run. A move stops nothing: the
claim already refuses, uncharged, an article that left the subset. When its list is read, the run
lists the subset once more and reads what it has not seen (an article that entered it, one whose
full text settled meanwhile) in a next generation of the same job: `running` never drops, so the
pipeline's wait and its end hooks see one run. A listing that claims nothing counts toward 20,
one that reads something never does; past 20, the job ends with `stopped = corpus_kept_moving`,
the panel says so, and the rest is left to the next run. Before, each move stopped the run and
waited for 20 s of quiet: 20 exclusions by a reviewer screening during a pipeline's extraction
ended the job with most of the scenario unread, and saved nothing on the bill. A start asked while
a run goes (the pipeline's extraction step after its full-text step settled a newcomer, a click)
is queued on it (`status = running`, `queued`) and run by the same job once the current pass ends:
the article that became readable after the last listing is not left to nobody.

**One click is carried to its end.** A job lives in memory and ends at the first thing that stops
it: the daily cost ceiling, a streak of `TRANSIENT_STREAK_LIMIT` (4) provider failures, an API
restart (every merge deploys), or its list read to the end with papers failed (a job calls a paper
once, above). What was left used to wait for a second click ("it leaves out some articles and only
retrieves them after I ask again", ISS, November 2026). A run started with the button
(`POST /user-scenarios/{id}/extraction/run`) is now written on the scenario
(`scenario_settings.extraction_request`: the request, `stop`, `reason`, `remaining`, `resume_at`,
`resumes`, `gave_up`), before the job starts, and also when no call can start now (`paused` or
`scores_stale`, the answer's `request` says when it starts). When the job ends, `_settle_request`
clears it if nothing is left for it (`n_pending`, or `n_upgradable` for a re-read), else records
why it stopped and when it resumes: the ceiling at the next midnight in Geneva
(`budget_resets_at`), the brake and a stale scoring question at every look (the start refuses them
for free), anything else (an outage, failed papers, an error, a subset that kept moving) after 5
minutes doubled per resume that extracted nothing (`EXTRACTION_RESUME_WAIT_S`, at most 6 h). The
background worker (`resume_requested_extractions`, every `EXTRACTION_RESUME_EVERY_S`, 60 s, the
first a minute after the start so the claims of a cut process are released first) starts the due
requests again, with `persist="resume"`; a request whose job a restart cut (no `stop`, no job in
memory) resumes at the first look. A resume pays only what is left, under the rules above: a paper
that keeps failing is tried once per job and three times in all, then given up, and the request
ends. After `EXTRACTION_MAX_RESUMES` (5) resumes in a row that extracted nothing the request stops
resuming (`gave_up`) until the next click; the ceiling, the brake and a stale question never count
toward that. `POST /user-scenarios/{id}/extraction/stop` ends it (a running job claims no further
paper, `job.stopped = cancelled`). Not carried: a run capped by `max_articles` or by a positive
`EXTRACTION_MAX_ARTICLES` (resuming it batch after batch would lift the operator's cap), the
background follow-up's `only_ids` runs, and the pipeline's extraction step, which keeps the
pipeline's own relaunch rules (section 4). The reason of each failed call is on the paper
(`literature_document.extraction_error`, `kind: words`, redacted, cleared by a success): the
status counts `n_failing` (failed, attempts left) and `failure_kinds` (failed and given up, by
kind: `timeout`, `cut_off`, `unavailable`, `declined`, `cut_twice`, `unreadable`, `error`), the
article list carries `error_kind` and `error`, and the panel says "X of Y relevant articles
extracted, Z queued, W failed" with the reasons, and what the request waits for.

**A concept annotation someone asked for is carried to its end the same way.** The map's paid
pass (`POST /user-scenarios/{id}/concept-graph/annotate`) writes `scenario_settings.concept_request`
(`stop`, `reason`, `remaining`, `resume_at`, `resumes`, `gave_up`) before it starts, and also when
no call can start now (the answer's `request` says when it resumes). At the end of the pass
`_settle_concept_request` clears it when nothing is left to annotate, else dates its resume with
the extraction's rules (`_stop_of`, `_resume_at`); the worker's `resume_requested_concept_passes`
(every 60 s) starts the due ones again. A paper is tried three times in all, then given up; five
resumes in a row that annotated nothing make the request give up until the next click. Not
carried under a positive `CONCEPT_MAX_ARTICLES`. The map page says when a request resumes.

**The concept table (`document_concepts`) is kept by the database and read again for free.**
Three triggers on `literature_document` keep one row per article in `document_concepts_state`:
stale at insert and whenever `concepts_json`, `pico_json`, `metadata_json`, `keywords`, `country`,
`study_design` or `is_duplicate` changes, whoever writes it; a delete takes its rows along. The
worker's phase `concept_index` (every cycle, no key needed, about 8 s at most) reads the stale
articles again, newest first. After a deploy that brings a new `CONCEPT_TABLE_VERSION`
(api/concept_table.py), the same phase first walks the library once (5,000 ids per batch) and
records `document_concepts_v<N>` in `schema_migration`; until then, every read for a scenario
(`GET /user-scenarios/{id}/concepts`, the corpus list with `concepts=`, the bulk exclusion with
concepts) indexes that scenario's relevant articles itself before it counts. To see where it
stands: `SELECT COUNT(*) FROM document_concepts_state WHERE stale`; nothing to do by hand.

**A review's synonyms, and what a gap is.** A reviewer merges concepts of one type for one
scenario (`POST /user-scenarios/{id}/concept-synonyms`, `{type, source, target}`, with a key;
undone by `DELETE .../concept-synonyms?type=&source=`). They live in
`scenario_concept_synonyms`, are read by every read of that scenario's concepts (the concept
list, the gap map, the Corpus tab's filter, the bulk exclusion, the concept map, its export and
its narrowing), go with the decisions when a scenario is duplicated, and leave with the scenario.
A merge drops the cached concept map, which the next read recounts for free. A gap is one rule
(`api/concept_gaps.py`, `is_gap`): two concepts of at least three relevant papers each
(`GAP_MIN_SUPPORT`), none carrying both, none naming both in its title or abstract. The alert
digest signals a gap only when a new relevant paper fills one (`gaps_filled`).

**A scoring question changed.** `PUT /user-scenarios/{id}/scoring-question` rescores nothing and
dates no move: until a full score pass answers the new question, the relevant subset is still the
old question's, and a run paid for all of it (the bill's articles that no scenario counted as
relevant afterwards came largely from such windows: the question was regenerated about 2 h before
each rescan burst). Saving a non-empty question on a scored corpus now records its fingerprint
(`scenario_settings.scores_question_sha`, `scores_stale_since`; `relevance.mark_scoring_question`,
the answer's `extraction_waits_for_rescore`). While no full pass of the semantic score (and of the
cross-encoder when it is on) is recorded for it in `scenario_score_pass`
(`scenario_store.scores_stale_sql`), the claim pays nothing: a run in flight stops after its calls
in flight (`stopped = scores_stale`), a new one is refused (`status = scores_stale`, `since`), the
pipeline's extraction step is skipped with that reason, and the panel says why. The pipeline's
own scoring step, or "Recompute scores", lifts it. A full pass records the fingerprint of the text
it actually compared, taken when it STARTS (`scored_query_sha` in its report,
`note_full_score_pass(..., scored_sha=)`): a question saved while a long pass runs stays to
rescore, and the extraction that follows pays nothing on the old question's subset (it used to
record the question in force when the pass ENDED, which lifted the mark).

**No hidden retries, on either provider.** The extraction client is built with `max_retries=0`
(the openai SDK's default is 2: with a 600 s timeout, one metered call could hide three billed
generations). A call routed to Claude goes through the same client: llm_usage passes the client's
`max_retries` to `claude_provider.create` (`_client_max_retries`), which builds the Anthropic
client with it (`with_options`), so the Anthropic SDK does not retry an extraction call either.
`claude_provider.MAX_RETRIES` (2) applies only to a caller that says nothing. On Claude, an answer
above 16,000 tokens (the extraction's 24,000, 36,000 with the tokenizer margin) is streamed, and
the SDK never retries a stream once it has opened; an unstreamed one (`EXTRACTION_MAX_TOKENS` at
10,666 or under) would otherwise be retried after a read timeout, its answer written and billed.
A timeout or a 5xx is counted once by the run's ProviderWatch, no attempt charged. A READ timeout
is billed all the same (the request was sent and the answer was being written: the SDK's
`APITimeoutError` caused by `httpx.ReadTimeout`, Claude's timeout caused by the same, or any
timeout after a call that ran 90% of its 600 s): it is counted on the article
(`extraction_timeouts`), and the second in a row spends its attempts at once, so it is never asked
again by itself (`n_given_up_timeout` on the panel, `?retry_given_up=true` gives it back). So is a
Claude call that failed after it was billed (`_billed_failure`: a stream cut by an overload or a
dropped connection carries the usage the API had counted, `usage` or `streamed_chars` on the
error); read as a plain outage, it was paid again at every run. A connect, pool
or write timeout (the SDK raises `APITimeoutError` for those too), a 408, or a gateway's 504 page
that says "timeout" reached no model: a plain transient failure, charged to nobody. A DNS or proxy
outage during two runs used to give up the head of the queue. A rate-limit 429 that is not a
quota is refused before any generation: it is asked again, at most twice, after its `Retry-After`
(at most 30 s). A quota 429 pauses the run. Before the condensed second call of a cut answer, the
run dates its claim on the article again (`_renew_claim`): two long calls outlived the claim's 30
minutes, and another run could take the article and pay for it too; a claim taken over by then
pays no second call (`busy`).

**A cut answer is one call.** An answer cut at the 24,000-token ceiling keeps its complete rows
(`salvaged`, `cut_answer` on the extraction, `n_salvaged` on the panel and in the workbook's REF
sheet). The condensed retry remains for an answer cut before its coverage, or looping (over 30% of
its rows repeated). `EXTRACTION_CONDENSED_FIRST_CHARS` (default 0, off) asks the condensed form at
once for a text at least that long: measured on production exports, the cut answers did not come
from the longest texts, and the rule would save 1 to 8 calls for 122 to 887 rows lost.

**One codebook block.** The system prompt carries the codebook once (`codebook.codebook_prompt`):
the vocabulary and the asked variables were two blocks naming the same groups (about 900
characters of the 6,067 of the one_health system prompt, on every call). Past its 3,500 characters
of full lines, a large custom codebook still names EVERY other group with up to eight value keys,
with no cap, as the vocabulary did: nothing either block said is lost.

**Reading calls per article after a deploy.** `job.calls` in
`GET /user-scenarios/{id}/extraction/status` counts the answers a run paid; divided by `job.done`
it is the calls per article (target 1.0 to 1.01). Over the whole server, hour by hour, with the
answers that reached their ceiling: 24,000 tokens on OpenAI, 36,000 on Claude (the extraction's
24,000 times the tokenizer margin, `claude_provider.TOKENIZER_MARGIN`; a Claude model that thinks
adds its thinking room, `THINKING_HEADROOM`, and Haiku's thinking is off):

```sql
SELECT date_trunc('hour', ts) AS h, model, COUNT(*) AS calls,
       COUNT(*) FILTER (WHERE completion_tokens >= CASE
           WHEN model LIKE 'claude%' OR model LIKE 'anthropic/%' THEN 35500 ELSE 23500 END) AS at_ceiling
FROM llm_usage WHERE purpose = 'extraction:chat' AND ts > now() - interval '2 days'
GROUP BY 1, 2 ORDER BY 1, 2;
-- beside the writes of the same hours:
SELECT date_trunc('hour', extraction_at) AS h, COUNT(*) FROM literature_document
WHERE extraction_at > now() - interval '2 days' GROUP BY 1 ORDER BY 1;
```

**Landing pages stored as full texts.** A downloaded text is checked before it is stored
(`api/fulltext_check.py`): too short, the abstract alone, a landing or login page, no article
sections in a short text, or another paper's text are refused. Each source's text is checked as it
comes, and a refused one sends the cascade on to the next source (`<source>:refused:<reason>`
among the reasons logged): a landing page from Unpaywall never costs the paper the copy Semantic
Scholar or CORE holds. A text that reads as a paper (its section headings, its references, at
least 12,000 characters) is never refused as another paper because neither its title nor its
abstract is in it: the open-access copy is often the same paper in another language than the
record (a Portuguese record and its English PDF, a PubMed record that carries the English
translation of a Spanish paper) or in another version (the preprint of a published record whose
title and abstract were revised), and a refusal is definitive. It is kept and logged
`unconfirmed`, and the cleanup's dry run counts those (`unconfirmed`, `unconfirmed_samples`) for a
reviewer to look at; it never relabels them. Only a text that does not read as a paper is refused
as `not_the_paper`. Only when no source gave an accepted text and one was refused is the
outcome `refused` (the first reason in `fulltext_refused_reason`), and the paper is read once from
its abstract; a source that did not answer makes it an error instead, asked again. The evidence
that the text IS the paper comes first: a bare "sign in" is clinical prose, not a login marker; the
headings of the corpus's languages count (Metodos, Resultados, Ergebnisse, Literatur...); a text
that holds the abstract and much more is never refused for its headings; and one with its abstract,
title, sections and references only for markers that are dense. A PMC or Europe PMC XML copy is
only refused as the abstract alone; a reviewer's upload never. The texts stored before this check
are flagged once, by hand, after reading the dry run:

```bash
cd /opt/literev-api && set -a; . /etc/literev-api.env; set +a
.venv/bin/python3 scripts/flag_landing_page_fulltexts.py           # dry run: counts by source and reason, samples
.venv/bin/python3 scripts/flag_landing_page_fulltexts.py --apply   # relabels the chunks, deletes nothing
```

The admin route `POST /admin/fulltext/flag-refused?dry_run=true` (write key) does one page per
call (`after_id`, `next_after_id`). Apply relabels the chunks `fulltext_refused` (their former type
and the reason in `metadata_json`, the embedding cleared since the assistant's retrieval does not
filter by type), records the outcome `refused`, and the trigger clears `has_fulltext_chunk`. To
restore one article: `UPDATE document_chunk SET chunk_type = metadata_json->>'chunk_type_before'
WHERE document_id = <id> AND chunk_type = 'fulltext_refused';` then Force index for its embeddings.

**"We hold the full text" is a stored flag.** `literature_document.has_fulltext_chunk` is kept
true or false by statement-level triggers on `document_chunk` (`trg_fulltext_flag_ins`, `_del`,
`_upd`, `_trunc`) and reconciled at startup in batches of 5,000 (the full pass the first time,
recorded as `fulltext_chunk_flag_v1` in `schema_migration`). Every predicate that asks "does this
article have a stored full text" reads it: a per-row EXISTS on `document_chunk` killed the parallel
plans (the PICO worker's query went from 2 s to 10 s, the library status from 1.3 s to 5.2 s). So
do the counters: the variable register's full-text coverage and modality (which read the
Unpaywall link flag `has_fulltext`), the assistant's "with full text", the corpus tab's filter and
column, the PRISMA card, the GESICA counters (since removed) and `/corpus/fulltext-stats`, which counted
`fulltext_section` chunks only and called an article holding legacy `full_text` chunks
abstract-only while the extraction read its text.
Check it if a count looks wrong:

```sql
SELECT COUNT(*) FILTER (WHERE d.has_fulltext_chunk) AS flagged,
       COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM document_chunk c WHERE c.document_id = d.id
                                      AND c.chunk_type IN ('fulltext_section', 'full_text'))) AS held
FROM literature_document d;
```

Not changed by this: the PICO pass keeps its own one-time full-text re-read (a separate, cheaper
pass); calls killed by a restart are billed and never metered; the survivor of a deduplication
may be read again when the extraction was on the other copy.

---

## 20. The tables, the columns and the indexes are created at startup (WP-17)

Every table and column a request reads is created when the API starts, before it serves:
`api/schema_boot.py` plays `STARTUP_SCHEMA` when `main` imports the `api` modules, one
statement per transaction, and a statement that fails is counted in `/health`
`schema.ok`, which the deploy reads. No route creates a table, an index or a column any
more: the question history used to run a `CREATE TABLE` and a `CREATE INDEX` on every
read, the scorer asked the catalogue for its columns twice per batch, and the alert
subscriptions existed only after the first subscription.

The indexes are built by the API itself, in its background thread
(`_ensure_performance_indexes`), `CONCURRENTLY IF NOT EXISTS`: the first start after the
deploy builds the new ones without blocking a write (a few minutes on the library), and
every later start finds them and does nothing. Nothing is done by hand. The new ones:

| Index | Serves |
|---|---|
| `ix_doc_chunk_unembedded` | the chunks the worker embeds every 30 s |
| `ix_litdoc_abstract_todo_<digest>` | the notices whose abstract the worker asks Europe PMC for |
| `ix_litdoc_pico_todo_<digest>` | the articles whose PICO the worker extracts |
| `ix_litdoc_external_id_lower` | the live panel's "already in the library" check |
| `ix_litdoc_title_norm_missing` | the boot check before the `title_norm` backfill |

The `<digest>` is the digest of the rule the index serves (`abstract_backfill_todo_sql`,
`enrichment.pico_todo_sql`): when the rule changes, the next start builds the new index
and drops the old one. `ix_article_scenarios_scenario` and `ix_litdoc_is_duplicate` are
dropped at startup (the first repeats the head of the primary key, the second indexed a
boolean false on nearly every row), and so is `ix_litdoc_scenario_type` since 16 December 2026
(the alert digests' legacy `scenario_type` branch, which read it, is gone). Since 20 December
2026 the archived duplicate of the HNSW index, `document_chunk_embedding_hnsw`, is dropped too,
once its startup twin is valid, and a startup statement waits at most 5 s for its table
(section 39).

To check, on the database (read-only):

```sql
-- every index valid, none left half-built by a restart
SELECT indexrelid::regclass, indisvalid FROM pg_index
 WHERE indexrelid::regclass::text ~ '^ix_(doc_chunk_unembedded|litdoc_(abstract_todo|pico_todo|scenario_type|external_id_lower|title_norm_missing))';
-- the worker's indexes are read: idx_scan grows every 30 s
SELECT indexrelname, idx_scan FROM pg_stat_user_indexes
 WHERE indexrelname ~ '^ix_(doc_chunk_unembedded|litdoc_(abstract_todo|pico_todo))';
```

And, to see that a GET writes no DDL: `ALTER SYSTEM SET log_statement = 'ddl'; SELECT
pg_reload_conf();` as a superuser, open a few scenario pages, read the PostgreSQL log, then
`ALTER SYSTEM RESET log_statement; SELECT pg_reload_conf();`. The only DDL lines are those
of a start of the API (each deploy), never one per request.

## 21. The unique index on (title, DOI), and the duplicates folded to build it

`uq_litdoc_title_norm_doi` closes the race between parallel searches on the ingest rule of
`_ingest_doc_direct`: two notices of the same project with the same normalized title (20
characters or more) and the same normalized DOI, a missing DOI counting as `''`, are one
work. Until 31 October 2026 it had never existed in production (nor the older
`uq_litdoc_title_norm`): every start tried to build it and failed on 1,263 groups of such
notices (2,542 rows), and duplicates kept coming in.

While the index is missing, each start (in the background index thread, after the API
serves) first runs `merge_title_doi_duplicates` (api/schema_boot.py), in one transaction:

- each group keeps its most complete notice (an abstract, then a full text, then the oldest);
  the others are marked `is_duplicate = TRUE`, `canonical_id = <kept id>`, never deleted, so
  every read that already skips duplicates skips them;
- a duplicate's link to a scenario the kept notice is not in moves onto the kept notice (the
  screened link first, then the best scored), and a duplicate's screening decision is copied
  onto the kept notice's link that had none: no scenario loses an article or a decision;
- the touched scenarios get their stored article count recounted and their corpus dated as
  moved (`mark_corpus_moved`), so their free caches are rebuilt.

Then the index is built CONCURRENTLY. A notice that arrives between the merge and the build
makes the build fail; a second merge and a second build follow at once. Once the index is
valid, a start reads the catalogue and does nothing else.

Every step is logged, enough to undo it in reverse order:

```sql
SELECT merged_at, count(*) FROM document_merge_log GROUP BY 1;            -- notices marked
SELECT action, count(*) FROM document_merge_link_log GROUP BY 1;         -- moved, decision_copied
```

To undo one run (`:at` = its `merged_at`), first `DROP INDEX uq_litdoc_title_norm_doi` (it
would refuse the unmarked notices; the next start merges them again unless the code
changes), then put the moved links back
(`UPDATE article_scenarios a SET document_id = l.duplicate_id FROM document_merge_link_log l
WHERE l.merged_at = :at AND l.action = 'moved' AND a.scenario_id = l.scenario_id AND
a.document_id = l.canonical_id`), clear the copied decisions on the kept links (their
screening columns were empty before), then unmark the notices
(`UPDATE literature_document d SET is_duplicate = FALSE, canonical_id = NULL FROM
document_merge_log l WHERE l.merged_at = :at AND d.id = l.duplicate_id`).

## 22. Every route needs a key, and each user has its own (31 October 2026)

Until 31 October 2026 every GET answered without a key: the list of scenarios with their names
and queries, their counts, their CSV exports and the brief PDF, to anyone who knew the address.
The owner asked for a key on everything and one key per user, the scenarios not shared.

**Who sees what.**

- The **master key** (`WRITE_API_KEY`) sees and does everything, as before.
- A **user key** (`lrk_...`) sees the shared library (the articles, the corpus statistics, the
  helpers of a new search, the assistant over the library) and the scenarios its user owns:
  those it creates, and those the owner hands it. A scenario of another user, or one made
  before the keys, answers 404 to it, as if it did not exist; a route that acts on the whole
  server answers 403 (the list is `_USER_ROUTES` in `api/core.py`: what is not there and is not
  a scenario's own route stays the master key's).
- Of a **library document**, a user key reads the record (title, abstract) of any paper, but its
  full text only when the paper is in a review it owns or was invited to; a record that entered
  through an upload, in none of its reviews, answers 404 (`document_reading_scope`,
  `api/documents.py`, for `GET /documents/{id}` and `GET /evidence-summary/{id}`). An uploaded
  PDF or manuscript is stored as chunks of the shared row, so this is what keeps it its review's.
- Every scenario is a user scenario. The **built-in scenarios** of the GESICA catalogue
  (`is_system`), shared showcases that every key read and only the master key changed, were
  removed from the code on 7 November 2026, with their `/gesica` routes, the 403 "Built-in
  scenarios are shared showcases" and the 409 of the admin panel's hand-over (production held
  none of them any more). The columns `is_system`, `hidden` and `title` stay on
  `user_scenarios` in production (no DROP), unread. The double-blind queue records what it
  served only for a key that may change the scenario: the read-only key never does.
- A **read-only** user key (the box "Read only" when issuing it, `api_users.read_only`) sees
  the same, and can only read: every request but a GET is refused 403 before the router, and so
  is a GET that asks a recomputation (`?refresh=true`, `?force_refresh=true`: the concept map,
  the clustering, the portrait's recount, the SEIR projection's default cache). A plain GET that
  would produce on a cache miss what it shows, and pay for it (the recommended actions, the
  variables or the cluster summaries in the other language, the clustering, a corpus page's
  scoring pass), serves it what is stored and starts nothing (`may_spend` in `api/core.py`,
  pinned by `tests/test_a_read_only_key_spends_nothing.py`). The key of the public demo tour.
- Every list or count over several scenarios (the list, the folders and their counts,
  `/activity`, the Stats tab's matrices) keeps a user key's own scenarios through one
  condition, `visible_scenarios_sql` (`api/core.py`).
- A decision on an extracted observation (`extraction_review`) belongs to the scenario it was
  made in, keyed (scenario, article, observation, reviewer) since 4 November 2026: an article
  in two users' scenarios shows each only its own decisions. The rows keyed per article before
  were moved at the first start to the user scenarios holding their article (4 rows, one owner
  each; `tests/test_a_review_decision_belongs_to_its_scenario.py`).
- Without a key, or with a wrong or revoked one, every route but `/health` and the signed
  unsubscribe link of the alert digests (`GET`/`POST /alerts/unsubscribe?token=`, section 7d)
  answers 401, and the interface shows its access key screen.

**Who decided.** Every write a reviewer makes records the key behind it (WP-39): the user's id,
or `master` (`api/core.py`, `actor_of`): `article_scenarios.screened_by`, `reviewer_1_by`,
`reviewer_2_by`; `scenario_decision_import.imported_by`, `undone_by`;
`extraction_review.written_by`; `scenario_settings.codebook_by`, `spec_decided_by` (with
`spec_decision`, `spec_decided_at`); the assistant's proposals carry `decided_by`. NULL is a
write from before. The conflicts panel and the extraction review show the name.

**A reviewer's seat is their key's** (20 December 2026). A double-blind seat (reviewer 1 or 2)
belongs to the user key that registers it or first votes under its code
(`scenario_reviewer.registered_by`): another user key is refused (403) on that code's votes,
changes, queue and history, and one user key holds one seat (409). The master key acts for
anyone and binds no seat; a seat it registered goes to the first user key that votes under it. At
startup a seat registered before this goes to the one user key that cast its votes, when one
did. The other reviewer's code is shown to the review's owner only, and the queue never carries
the other reviewer's vote. An extraction-review label belongs, in its scenario, to the user key
that first wrote under it (the master key's rows bind it to no one). A member refused on a seat
that should be theirs: the review's owner frees the seat in the double-blind panel ("Free this
seat"), and the right key registers its code. A seat is freed by itself when its member leaves the
review or is removed (29 December 2026): its row stays (`released_at`, code `free:1` or `free:2`),
so that the review keeps two seats and never falls back to one reviewer's decisions, and the votes
keep their author.

**The journal of the screening** (29 December 2026, `api/decision_log.py`). `screening_event` holds
every decision, vote, full-text decision and move of the threshold, with what it replaced, the
author and how it was made (`via`). Triggers write it, so a `UPDATE` by hand is journalled too, with
`via` empty; to say who and how, start the transaction with `SELECT set_config('literev.via',
'by hand', true), set_config('literev.actor', 'master', true)`. Nothing before 29 December 2026 is in it.
It goes with the scenario when that is deleted, and follows the record kept when duplicates are
merged. `evidence_brief_version` keeps each brief another one replaced.

**The double blind stays blind** (29 December 2026). The disagreements are the owner's to read and
arbitrate (403 for a reviewer); a vote teaches the learned ranking once its pair is settled; the
kappa reads the votes as first cast (`reviewer_N_first_status`), two categories, the pairs with a
maybe counted apart and arbitrated; with two seats, one person's decision is refused (409) on a
record waiting for a vote or an arbitration.

**Issuing a key.** Open the app with `#admin` (the admin key), section "Users and keys": a name
and an optional email, then "Issue a key". The key is shown **once**: copy it and send it to the
user. Only its SHA-256 and its first ten characters are kept (`api_users`). The user pastes it in
the access key screen, kept on their device if they tick the box.

**A key lost, or to send again.** A key cannot be shown again: only its fingerprint is kept.
Same section, "New key" on the user's line (`POST /admin/users/{id}/new-key`): a new key is
shown once, with its Copy button, and the old one stops working at once; the user keeps its id,
its scenarios, the reviews it was invited to and its previews. A revoked user gets none (409):
a revocation is not undone this way. The demo tour's read-only key is a user too: after a new
key for it, put the new one in the secret `DEMO_READ_ONLY_KEY`.

**Revoking a key.** Same section, "Revoke": the key stops working at once (the gate's 30-second
memory is cleared); the user's scenarios stay, and the master key still sees them.

**Trying a new part of the interface** (11 November 2026, delivery 2). A key can carry
**previews**: a part of the interface it sees before everyone, while every other key keeps the
interface as it is. The one there is: `review_steps`, the review page as the poster's seven
steps in a left rail (question and search, records, screening, extraction, synthesis,
parameters, living updates) with three tools at every step (ask the corpus, map the field,
situation reports), instead of its nine tabs. The **master key** sees every preview. For a user
key, tick "Seven-step review (preview)" on its line in "Users and keys"
(`PUT /admin/users/{id}/previews`, `api_users.previews`); the key sees it at its next request.
Whoever has it can go back to the tabs from the scenario's header ("Classic view"); the choice
is kept in that browser. A preview changes what the interface shows, never what the key may do
on the server: a read-only key with a preview is still refused every write
(`tests/test_a_preview_is_switched_on_per_key.py`).

**The threshold can be the screening** (10 December 2026). A review whose threshold a person
chose may declare that the threshold is its screening: step 3 offers it ("Le seuil fait le tri"),
`PATCH /scenarios/{id}/settings` with `screening_by_threshold: true` records it in
`scenario_settings.screening_by_threshold_at` (409 on a threshold nobody chose, the first date kept
when declared again, `false` withdraws it). Step 3 then reads done, the next action goes to the
reading, `/screening-progress` says `screening_complete`, and the PRISMA flow says the screening
was made by the relevance threshold. Nothing is rebuilt and no decision is written: the records
stay undecided, and a reviewer can still decide them one by one. A duplicate takes the declaration
only with the decisions (`copy_decisions`).

**An honest PRISMA flow** (25 December 2026, lot 1 of the reviewer-journey audit). One rule says
the title and abstract screening is complete, read by PRISMA, `/screening-progress` and step 3
alike (`api/review.py`, `screening_complete_rule`): records above the threshold exist and none is
left in the queue, or the threshold was declared the screening. Until then the records below the
threshold, and those without an abstract (no queue shows them), are "not yet screened"; once
complete, they are "excluded by an automation tool", the diagram naming the similarity threshold,
the embedding model in force (`EMBEDDING_MODEL`, read, never written) and who set the threshold
and when (`scenario_settings.similarity_threshold_set_by`, `screening_by_threshold_by`, recorded
from this release on; a threshold chosen before says only its date). The flow closes:
screened = retained + excluded + not yet screened (`title_abstract` of
`GET /user-scenarios/{id}/prisma`). A bulk
rule's exclusions are removed before screening, as automation tools when a machine decided
(language, design, concepts). Before any full-text decision there is no eligibility stage: the
diagram says "full-text eligibility not yet assessed", with no number, and ends on the records
retained at title and abstract; the card's last box is that same number
(`included.total_included`). Once the full-text stage has decisions, "full text not available" is
a report not retrieved, never an exclusion. ClinicalTrials.gov is counted under registers. The
evidence report's methods print the boolean the federation sends (`_federated_queries`), the
stored identification figures, and the diagram's own lines.

**A user key has one review process: the seven steps** (9 December 2026). A key that works in
the app (every writing user key, an invited one included) sees the review page as the seven
steps alone, with no "Classic view" and no switch in the admin panel: two ways of doing one
review was one too many. The master key keeps the preview and its way back to the tabs; the
read-only demo key keeps the tabs (its tour films them) unless "Seven-step review (preview)" is
ticked on its line, the only key that box is still offered for (`useReviewSteps`,
`frontend/src/lib/preview.ts`).

**Steps 4 to 6: the extraction, the analysis, the brief written last** (10 December 2026).
Step 4, Extraction, opens on the reading cards (one per relevant paper), then the codebook and
its observations (one value taken from a paper with its exact quote, for a reviewer to accept or
correct). Step 5, Analysis, holds what the studies say together: the pooled proportions and odds
ratios of a One Health review's observations, and the pooled epidemiological parameters of any
review. Step 6, the evidence brief, comes last and its prompt carries the analysis
(`analysis_prompt_block`, `api/pooling.py`), with the instruction to cite each pooled figure as it
is, with its interval, its number of studies and its heterogeneity. The brief keeps the
analysis's print beside the corpus's (`_analysis_fingerprint`): one written before the analysis,
or before it moved, is written again at the next generation that is not forced (a pipeline, a
rebuild); the page still judges it fresh on the corpus alone, so reading it never pays for the
pooling. It also keeps how far the map had read the relevant subset (`_map_state`: the articles
with their PICO, finding, concepts, study card and full text, `digest.map_state`, one SQL row),
and so does the model spec (`_meta.map_state`): a brief or a spec written while part of the
corpus was unread (a PICO step paused, the background worker still reading) is written again at
the next generation that is not forced once the map has moved, and the page reads the brief as
`stale` (`_map_moved`) until then. One written before this was kept is judged on the corpus
alone.

**How a review extracts: One Health or the study card** (9 December 2026). Each review has an
**extraction profile** (`user_scenarios.extraction_profile`):

- `one_health`: the T2.4 / T4.5 template (five covariate sheets, its codebook, the coverage
  cards, the place map, the extracted variables of the register), as before. Every review made
  before this date reads as `one_health` (the column is NULL there);
- `generic`: the common study card and the review's own grid (codebook). The One Health
  extraction is not offered: its button answers 409 with a sentence saying so, a pipeline skips
  the step with that reason, a stored request is dropped at the next resume, the brief and the
  assistant leave its digest out, the register lists no template variable, and the outputs say
  "not applicable" instead of "missing".

The profile is fixed at creation by the key that creates the review: the master key, or a key
with "One Health extraction" ticked on its line in "Users and keys" (the preview `one_health`,
`PUT /admin/users/{id}/previews`), creates `one_health` reviews; any other key, every new one by
default, creates `generic` ones. A duplicate takes the profile of whoever duplicates. A review's
profile is changed in "Hand a scenario over", the select beside its owner
(`PUT /admin/scenario-profiles/{id}`); switching to `generic` stops an extraction in flight and
deletes nothing, so switching back finds every reading where it was
(`tests/test_a_review_has_an_extraction_profile.py`).

**Roles in a review, and invitations** (13 November 2026, delivery 2). A review has an
**owner** (the key that made it; the master key acts as the owner of every review),
**reviewers** and **viewers** (`scenario_members`, `api/core.py` `scenario_role`):

- a **reviewer** opens the review and does its work: the screening decisions, the double
  blind's votes, the review of extracted data, the duplicates, the assistant, the exports.
  Everything else that changes the review (its search and reruns, settings, threshold,
  generations, codebook, bulk actions, members, deletion) stays the owner's: 403 with a
  sentence saying so (the list is `_REVIEWER_WRITES`);
- a **viewer** reads, exports, and spends nothing: the route sees a read-only caller, as for the
  demo key, on that review only;
- anyone else still finds no review (404).

The owner invites from the review's header ("Share"): a role, a note for whom, and a link valid
14 days, used once (`POST /user-scenarios/{id}/invitations`; the token is shown once and kept as
its SHA-256). Whoever opens the link sees the review, the role and who invited them. With the
key they already have, they accept and the review joins their list. Without one, they give
their name and receive a key of their own, shown once: a **key made by an invitation**
(`api_users.guest`) works inside the reviews it was invited to and starts none of its own (no
new search, folder or alert; `_GUEST_REFUSED`). "Users and keys" lists it with who invited it,
and revokes it like any key. The owner changes a role or removes a member from the same panel;
a member leaves it; each change holds at the next request. A used, expired or withdrawn link
answers 410; a wrong token counts against the address like a wrong key
(`tests/test_a_review_has_roles_and_invitations.py`).

**Handing a scenario over.** Same section, "Who sees each scenario": the scenarios created before
the keys are the master key's alone; choosing a user moves one to that user's list (and out of
nobody else's: the master key keeps seeing everything).

**Copying a scenario for another reviewer** (5 November 2026). "Duplicate" on a scenario's card or
page (`POST /user-scenarios/{id}/duplicate`) makes a copy owned by the key that asks: the same
question, strategy, filters, threshold and codebook, and the same articles with their scores, so
nothing is searched, embedded or paid again. The screening decisions, double-blind votes and
extraction reviews come only when "Copy the screening decisions" is ticked; the brief, the
clustering, the models and the assistant's answers are computed in the copy. A user key copies
only its own scenarios: to give a colleague a copy of someone else's, duplicate it with the master
key, then hand the copy over as above. Each table's rule is `SCENARIO_COPY_PLAN`
(`api/scenario_store.py`). A copy is marked (`user_scenarios.duplicated_from`) and, like any search
carrying a person's work (decisions, a chosen threshold, a written codebook...), is never purged
as a repeated search nor overwritten by the same search run again (`human_work_sql`).

**Scripts and tools.** Every call needs the key now: `scripts/preflight_demo.py` and
`scripts/demo_corpus.py` take `--api-key`; `scripts/audit_scenario.py` and
`scripts/bench_scenario.py` read `LITEREV_API_KEY` (or `WRITE_API_KEY`); the deploy's smoke test
reads the master key from `/etc/literev-api.env`, without printing it. The local demo tour puts
its key in the browser; the tour of the live site takes a read-only key only
(`DEMO_READ_ONLY_KEY`, a secret of the environment "production"), which `scripts/demo_video.py`
checks is one before filming (`tests/test_demo_video.py`). Issue it for the tour and hand it the
scenario it shows: the Demo video workflow films the site with it, when it is started by hand
(docs/demo-video.md).

**Known limits.**

- The library is shared: an article a user's search brings in is an article of the library, and
  another user's search can find it. A PDF added by hand to a scenario becomes such an article.
  An upload (or a record added from the live panel) never writes on a library record that another
  scenario links: that record keeps its abstract and full text, and the upload's report counts
  it (`shared_text_kept`). A paper the library does not hold enters under an upload id of its own
  (`external_id = upload:...`, `source = 'upload'`), never under the `pmid:` id of a PubMed record.
- A key made by an invitation (`guest`) asks the assistant only inside a review where it is a
  reviewer: `POST /ask/stream/filtered` without a `scenario_id` answers it 403.
- A request without a key is a 401 and is not counted among the refused keys (50 refused keys
  from one address in ten minutes give that address 429): a room of first visitors behind one
  address does not lock it out. A key lookup that fails on the database (not an older schema)
  refuses the key for that request and is not kept, rather than open it without its flags.
- `/corpus/fulltext-stats` (the library's full-text coverage, no scenario in it) stays the
  master key's; the Stats tab shows its other panels to a user key.
- `ACCESS_GATE=0` turns the gate off, for the test suite only (`tests/conftest.py`); a user key
  then opens nothing, since nothing would bound it. Unset, the gate is on, which production relies
  on (`tests/test_a_key_spends_and_reaches_only_where_it_may.py`).

## 23. The Python versions are frozen (WP-27, 31 October 2026)

**What.** `constraints.txt` pins every package of the server's venv to the version it runs,
frozen on 31 October 2026 (Python 3.10.12), plus the few test tools the server does not run.
`requirements.txt` keeps the floors; `requirements-dev.txt` is `-r requirements.txt` plus the
test tools. Every install reads the pins: `deploy.sh`, the CI dry run, the CI test environment
(the browser smoke test serves the API from it), and both installs of the demo workflow. So CI
tests the versions production runs, and the deploy moves a package only when its pin changes.
`tests/test_the_versions_are_those_production_runs.py` pins all of that.

**Moving a package.** Change its line in `constraints.txt` (and its floor in `requirements.txt`
when the code needs the new version), let CI run, merge: the deploy installs the new pin. A floor
raised past its pin fails the CI dry run until the pin moves with it.

**Adding a package.** Its floor in `requirements.txt` (or `requirements-dev.txt` for a test
tool), its pin in `constraints.txt`: `pip install --dry-run -r requirements-dev.txt -c
constraints.txt` on Python 3.10 says which versions its dependencies take, and each new one
needs its pin too, or it floats.

**Refreshing the whole file from the server.**

```bash
/opt/literev-api/.venv/bin/pip freeze --all | grep -v -E '^(pip|setuptools)=='
```

through the server command (`custom`); keep the header and the test tools section.
`scripts/_audit_runtime.sh` lists, under "PIP vs constraints.txt", every installed package whose
version is not its pin: empty means the server runs the lock.

**Known limits.** The lock also pins packages no requirements file declares (torch,
transformers, sentence-transformers, their CUDA libraries, psycopg2-binary, pgvector, pytest):
they are on the server, nothing installs them, and their removal is a decision of its own.

## 24. The deploy installs the tested commit, and falls back on the version before (WP-34)

**The tested commit.** The deploy job passes its run's commit (`github.sha`, the one CI
tested) to `deploy.sh` as `DEPLOY_SHA`; `deploy.sh` checks that commit out instead of pulling
the head of `main`, and refuses one that is not on `main`. A merge that lands during a deploy
is installed by its own run, after this one (the concurrency group). Its log says so when
`main` is already further. The manual `deploy` command passes nothing and installs the head of
`main`. Re-running an older deploy run from the Actions tab no longer installs that older
commit: `deploy.sh` refuses a `DEPLOY_SHA` that is an ancestor of the commit in service
(`ÉCHEC - ... est plus ancien que le commit en service`), and nothing is touched, since the
run would otherwise go green with production taken back past every merge since. Re-running a
run whose commit is the one in service, or a newer one, goes on as before. The way back is
`deploy.sh --rollback` (below); to install one older commit of `main` on purpose, on the
server: `cd /opt/literev-api && sudo DEPLOY_SHA=<full sha> DEPLOY_ALLOW_OLDER=1 bash deploy.sh`.

**The version before.** `deploy.sh` notes the commit it replaces in
`/opt/literev-api/.git/literev-deploy-prev`. It goes back to it, with that commit's
dependencies and, when the deploy had switched it, the frontend before
(`/var/www/literev-frontend.prev`; the failed one is kept as `.failed`), in three cases:

- a step fails before the restart (dependencies, build): the API was not restarted, so the
  files on disk go back to the code it runs, and the next restart cannot start an untried one;
- after the restart, the API falls (stopped, failed, or restarted by systemd) or stays silent
  for 10 minutes: the version before comes back and the API restarts on it. A process that
  runs without falling is a slow start, not a failure: it is waited for up to 10 minutes (the
  start of 28 October 2026 took five and a half, behind a lock);
- `deploy.sh` succeeded but the workflow's smoke test failed: the step "Roll back when the
  smoke test fails" runs `deploy.sh --rollback`.

The run stays red in all three, and its log names the version that answers. The schema is not
taken back: migrations and the startup DDL add, and the code before ignores what it does not
read. By hand, on the server: `cd /opt/literev-api && sudo bash deploy.sh --rollback`.

**Order of the steps.** Git, syntax (`compileall`, `api/` included), dependencies, frontend
build, then the Alembic migrations, so that a build that breaks leaves the database as the
running code knows it; then the frontend switch, nginx, and the restart.

**The server's host key.** Both workflows prepare SSH through `scripts/ssh_to_server.sh`.
With `DEPLOY_HOST_KEY` set (a secret or a variable of the environments "production" and
"production-admin"), a server answering with another key is refused. To set it, from a machine
you trust:

```bash
ssh-keyscan -t ed25519 SERVER_ADDRESS           # the server's public address
```

compare the fingerprint (`ssh-keygen -lf -` on that output) with the server's own,
`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`, and save the line as `DEPLOY_HOST_KEY`.
Unset, the first key met is accepted as before, and each run warns with the fingerprint it
saw, in its log and in its summary. That fallback checks nothing: a runner starts with no
`known_hosts`, and the deploy then sends the production keys (OpenAI, Claude, SMTP, admin,
CORE...) over that connection. Once `DEPLOY_HOST_KEY` is set, set the variable
`DEPLOY_REQUIRE_HOST_KEY=1` in the same environments: a run that finds no host key then
fails before it connects or sends anything, instead of warning. It is not on by default
because the repository cannot tell whether "production" holds `DEPLOY_HOST_KEY` today, and
a hard failure would stop every deploy. **Operator action**: check that `DEPLOY_HOST_KEY`
is set in "production" and "production-admin" (a run's log says `Host key pinned from
DEPLOY_HOST_KEY`, or warns), then set `DEPLOY_REQUIRE_HOST_KEY=1`. A rebuilt server has a
new key: update `DEPLOY_HOST_KEY` with it, or every deploy fails.

**The workflows.** `permissions: contents: read` on both (no write token reaches a step);
`timeout-minutes` 60 for CI, 45 for the deploy and the server command. The server command's
`migrate` runs Alembic with the API's venv; its `set-s2-key` option is gone.

**The frontend built by CI (WP-34).** The CI job keeps the `dist/` it built and tested on a
push to `main`, stamped with its commit (`dist/.literev-build-sha`, artifact `frontend-dist`,
kept 7 days); the deploy job copies it to `/opt/literev-frontend-ci` on the server and passes
`PREBUILT_FRONTEND=/opt/literev-frontend-ci` to `deploy.sh`. Step 4 takes it as it is, with no
`npm` on the server, when its stamp is the commit just checked out (log line `OK - le frontend
construit par CI pour <sha>`); otherwise, and always for the manual `deploy` command, it builds
on the server as before (`NOTE - pas de frontend construit par CI`). The stamp never reaches
nginx: step 6 copies `dist/*`, without hidden files. The `frontend_build` block is pinned by
`tests/test_the_deploy_installs_the_frontend_ci_built.py`.

**A fetch GitHub refuses is tried again.** On 4 November 2026 GitHub refused the server's
valid key now and then (`ssh -T git@github.com` denied, `git ls-remote` accepted a second
later), and two deploys stopped at step 1 with `Permission denied (publickey)`, before any
restart: the API kept running the version before, with the new files on disk. `fetch_main`
(`deploy.sh`, block `deploy_commit`) tries the fetch `DEPLOY_FETCH_TRIES` times (4), waiting
`DEPLOY_FETCH_WAIT` seconds (10) then twice as long each time, 70 s at most, and says so in the
log (`NOTE - git fetch refusé`). When every try fails, nothing is deployed: rerun the failed
deploy job later, from the run's page or with the API's `rerun_failed_jobs`.

**What stays.** The server command's free `custom` option, run by the repository owner only: a
private repository on the current GitHub plan offers no required reviewer on an environment.
Node stays installed on the server for the manual `deploy` command and a fallback build.

## 25. The server is closed to passwords, behind a firewall, and backed up every night (3 November 2026)

What was found on the app server (`literev-app-01`) that day, through the server command, and
what was changed. Every change was made with the API running and nothing in progress
(`/activity` count 0), and the site answered 200 after each one.

**SSH, keys only.** Password logins were still accepted: 169,426 failed password attempts in
the 14 days before, while every one of the 202 real logins used a key. The file
`/etc/ssh/sshd_config.d/10-literev-keys-only.conf` now sets `PasswordAuthentication no`,
`KbdInteractiveAuthentication no` and `PermitRootLogin prohibit-password`; `sshd -t` checked it
before `systemctl reload ssh`, and `sshd -T` reads `passwordauthentication no` since. The deploy
and the server command log in with a key, so nothing else changed. To undo: delete the file,
then `systemctl reload ssh`. A console session from the Hetzner panel still takes the root
password if ever needed.

**A firewall.** ufw was inactive and the `INPUT` policy `ACCEPT`. Only 22, 80 and 443 listened
on public addresses (the API listens on `127.0.0.1:8000` since #441), so nothing was open by
mistake, but nothing would have stopped the next service that binds `0.0.0.0`. ufw is now
active: incoming denied by default, 22, 80 and 443 allowed (IPv4 and IPv6), outgoing allowed.
The database is reached outward on the private network, which the outgoing rule covers. Read it
with `ufw status verbose`; to undo, `ufw disable`.

**The database server.** PostgreSQL 14 on `literev-db-01` listens on `0.0.0.0`, but its public
port does not answer, even from the app server: something in front of it filters (the Hetzner
firewall or the host's own). The application role is neither superuser nor allowed to create a
database, so it cannot read `pg_hba.conf` nor check more. The database holds 132 GB, of which
110 GB are `document_chunk` (full-text chunks and their embeddings).

**nginx.** The blocks `location = /health` and `location = /embed-info` of
`/etc/nginx/sites-enabled/literev-frontend` now set `X-Real-IP`, `X-Forwarded-For` and
`X-Forwarded-Proto` like the other blocks, so these two routes see the visitor's address and
each visitor has its own rate limit (the two `ATTENTION` lines of the proxy reading in
`docs/INFRASTRUCTURE.md`). `nginx -t` checked the file before each reload; the copies before
are in `/root/nginx-site-*.bak`.

**The machine-learning packages.** The venv held torch, its CUDA libraries, triton,
transformers and sentence-transformers (5 of its 6 GB), which no file of the code imports and
no requirements file asks for. They are uninstalled, with tokenizers, safetensors,
huggingface-hub, sympy, mpmath and networkx that only they used; `pip check` finds nothing
broken, every core and predictive package imports, and the venv is 1.2 GB. `nvidia-nccl-cu12`
stays: xgboost requires it. The list before is in
`/var/backups/literev/pip-freeze-before-ml-cleanup.txt`; to put one back,
`.venv/bin/pip install -c constraints.txt <name>==<version from that file>`.

**The nightly backup.** There was none. `scripts/literev_backup.sh` (installed as
`/usr/local/sbin/literev-backup.sh`) runs at 02:30 UTC from the systemd units
`scripts/systemd/literev-backup.{service,timer}` (in `/etc/systemd/system/`):

- what: `pg_dump -Fc -Z 6 --no-owner` of the whole database except the ROWS of
  `document_chunk` (its table, indexes and constraints are in the dump, empty). Everything people
  wrote is in it: scenarios and their settings, screening decisions, imports, extractions and
  their reviews, codebooks, users and keys (hashed), and the articles with their metadata;
- where: `/var/backups/literev/literev-<UTC stamp>.dump`, folder `700`, root only; the newest 7
  are kept, and a dump is refused when less than 40 GB would be left;
- checked: the archive is written as `.dump.partial`, read back in full (`pg_restore -f
  /dev/null` decompresses every block) and its table-data entries counted, and only then takes
  its `.dump` name; the rotation runs after that, so an archive that does not read back never
  pushes a good one out, and a failed night removes its partial file.
  `/var/backups/literev/last-status.json` says `ok`, the file, its size, the time it took and
  the count, or `"ok": false` with the step that failed, whatever stopped the script (a night
  that failed never leaves the previous night's `ok` in place);
- the connection: `DB_URL` is read from `/etc/literev-api.env` the way the API reads it
  (`KEY=value`, an optional `export`, one pair of quotes), never sourced as shell: the deploy
  writes the secrets in that file raw, and a `$`, a space or a `;` in one of them broke a
  sourced read;
- the first one, on 3 November 2026 at 22:44 UTC: 4.6 GB, 12 minutes, 40 tables with data,
  read back in full; seven nights take about 32 GB of the 120 GB free;
- read it: `cat /var/backups/literev/last-status.json`, `systemctl list-timers literev-backup.timer`,
  `journalctl -u literev-backup.service`; run one now: `systemctl start literev-backup.service`;
- the deploy does not install it: after a change to `scripts/literev_backup.sh`, copy it by
  hand, `sudo install -m 700 /opt/literev-api/scripts/literev_backup.sh /usr/local/sbin/literev-backup.sh`,
  then run one now and read the status.

To restore, into an EMPTY database (never over the live one): create it with the pgvector
extension, then `pg_restore --no-owner -d <that database> /var/backups/literev/<file>`, then
point a copy of the API at it. The chunks are not in the dump: the full-text step and the
embedding worker rebuild them from the sources, at the price of the embeddings. A full
restore drill needs a database the application role may create, which it cannot: do it on
the database server, or on a scratch PostgreSQL.

**The living review had stopped.** The root crontab ran it at midnight with the system
`python3`, which has none of the API's packages: since at least 1 November 2026 every night
ended on `No module named 'fastapi'` in `/var/log/literev-living-review.log`, and no daily
PubMed update ran. Both commands of that line (`living_review_scheduler.py` and
`embed_corpus.py`) now run with `/opt/literev-api/.venv/bin/python`; the crontab before is in
`/root/crontab-*.bak`, and `.venv/bin/python living_review_scheduler.py --list-scenarios`
(the scenarios the watch reads) starts with it. The line now also passes `--user-scenarios`:
`--all-scenarios` took only the preset scenarios, while the alert digests
(`/usr/local/bin/literev-alerts`, 07:10) are subscribed to user scenarios, so without it no
subscriber could ever receive a new article (their log read `no_new_articles` every day).
Since the presets were removed (below), `--all-scenarios` is an old name of
`--user-scenarios`, kept so that a crontab line written before still runs the watch. It searches PubMed for the user scenarios that
have an owner's address, links what is new to them with no score yet, and pays nothing itself:
the worker embeds the new chunks and the next scoring scores them (WP-33). Since delivery 1 the
API's own worker runs it every day and records each run, and that crontab line is to be
removed right after the deploy: section 30.

**The presets of the living review are gone** (7 November 2026). The scheduler carried ten
preset queries for the built-in scenarios of the GESICA catalogue, three of them renamed to the
catalogue's ids by WP-33 (audit A7-26), and searched the preprints (Europe PMC) for them alone.
The catalogue was removed from the code, its rows were already gone from production, and the
presets, their renames, their preprint search and the report's `presets_without_scenario`
went with it: the watch reads the scenarios that have a query and an owner's address
(`--user-scenarios`), or the one asked for (`--scenario <id>`). An alert subscription or a
link stored under an old preset key names no scenario now. To see whether any stored row
names one (read-only):

```sql
SELECT scenario_id, count(*) FROM alert_subscriptions
 WHERE scenario_id NOT IN (SELECT id FROM user_scenarios) GROUP BY 1;
```

**What this backup does not cover.** It lives on the app server: losing that machine loses the
dumps. And it leaves the 110 GB of chunks out. The Hetzner backup of `literev-db-01` (a daily
image of the whole server, kept 7 days, enabled in the Hetzner console) covers both, and a
copy of the nightly dump to another place (a Hetzner Storage Box, by `rsync` after the dump)
covers the app server.

## 26. The unique index on (project, external id, source), and the duplicates folded to build it

`uq_litdoc_ctx_external_source` closes the race between parallel searches on the same notice:
one row per project, external identifier and source, among the rows not marked duplicates.
Its predecessor, `uq_litdoc_external_source` on (external_id, source) over the whole table,
never existed in production: on 31 October 2026, 705 groups of rows shared its key (57 among
unmarked rows), and the plain `CREATE UNIQUE INDEX` of every start failed on them. The new
key differs on two points. The project comes first, as in the ingest (`_ingest_doc_direct`
looks a notice up by `project_context` and `external_id`) and in every deduplication rule: a
`literev` row and an `eva` row are two notices. The marked duplicates are left out, as in the
title index: a marked row keeps its identifier, so it shares the key of the row it joined.

While the index is missing, each start (in the background index thread, after the title
index) first runs `merge_external_source_duplicates` (api/schema_boot.py):

- one read of `literature_document` finds the groups; then, in batches of 100 groups, each in
  its own transaction (`lock_timeout` 5 s, `statement_timeout` 120 s, no new batch after
  600 s, one merge at a time under an advisory lock), each group keeps its most complete
  notice (an abstract, then a full text, then the oldest, the order of section 21) and the
  others are marked `is_duplicate = TRUE`, `canonical_id = <kept id>`, never deleted;
- whatever names a duplicate and the kept notice lacks moves onto it: a scenario link (the
  screened one first), a screening decision (onto the kept link that had none), a hand
  addition, an audit sample and a suggestion of the double-blind review, an extraction
  review (same observation, same reviewer: the kept one stays), the full-text chunks with
  their embeddings (only when the kept notice has none), the empty fields of the kept notice
  (year, authors, journal, PMID, URL, design, country, PICO, concepts, extraction, parameters),
  and the DOI, moved rather than copied since its own unique index forbids two holders (left
  in place when another notice holds it under the same title);
- the older duplicates that named a marked notice name the kept one; the touched scenarios
  are recounted and their corpus dated as moved.

Then the index is built CONCURRENTLY, and `uq_litdoc_external_source` dropped if a test or a
rebuilt database has it. A notice that arrives between the merge and the build makes the build
fail; a second merge and a second build follow at once. A batch that times out is rolled back
whole and the next start takes it up again (`deferred`). Once the index is valid, a start reads
the catalogue and does nothing else.

Every step is logged, with `rule = 'external_source'` (one `merged_at` per batch):

```sql
SELECT merged_at, count(*) FROM document_merge_log WHERE rule = 'external_source' GROUP BY 1;
SELECT action, count(*) FROM document_merge_link_log WHERE rule = 'external_source' GROUP BY 1;
SELECT ref, count(*) FROM document_merge_ref_log WHERE rule = 'external_source' GROUP BY 1;
```

`document_merge_link_log` holds the scenario rows (`moved`, `decision_copied`,
`addition_moved`, `audit_moved`, `suggested_moved`), `document_merge_ref_log` the rest:
`field` (`ref_id` = the column copied onto the kept notice, `doi` = moved), `document_chunk`,
`extraction_review` and `canonical_id` (`ref_id` = the id of the row moved). To undo the
batches of a run, in reverse order: `DROP INDEX uq_litdoc_ctx_external_source`; move each
logged chunk, review and `canonical_id` back onto `duplicate_id` (`UPDATE document_chunk c SET
document_id = l.duplicate_id FROM document_merge_ref_log l WHERE l.rule = 'external_source' AND
l.ref = 'document_chunk' AND c.id = l.ref_id::bigint`, the same for `extraction_review`, and
`canonical_id = l.duplicate_id` on `literature_document` for `ref = 'canonical_id'`); give each
moved DOI back (clear it on `canonical_id` first, then set it on `duplicate_id`: its unique
index allows one holder); set each other logged `field` back to NULL on `canonical_id` (it was
empty); move the scenario rows back and clear the copied decisions as in section 21; then
unmark the notices listed in `document_merge_log`.

## 27. Where things are written down, and the known issues (WP-35, 4 November 2026)

The 28 October audit found the reference documents describing a backend that had moved on
(A10-32 to A10-40). They were regenerated from the code, and
`tests/test_the_docs_count_what_the_code_holds.py` now fails when one of their figures drifts:
the routes and the modules (`docs/ARCHITECTURE.md`, `docs/ADMIN_API.md`), the tables, the line
counts, the authentication flag of every route of `docs/ADMIN_API.md`, every `METHOD /path` the
reference documents and this runbook name, the "Written once" helpers, and `.env.example`
against every environment variable the code reads. A red run there is a sentence to update, and
its message says which. The two finished migration plans are in `docs/archive/`, each with its
status at the top.

**The nginx snippets.** `deploy.sh` (step 7) writes three files and keeps them as they are
written: `/etc/nginx/conf.d/literev-uploads.conf` (`client_max_body_size 32m;`),
`/etc/nginx/conf.d/literev-headers.conf` (compression, `server_tokens off`, one `map` per
security header) and `/etc/nginx/snippets/literev-headers.conf` (the five `add_header ...
always;`), and includes the last in every block of the site that sets its own `add_header`. Their
content, and why each line is there: `docs/INFRASTRUCTURE.md`, "nginx, le proxy de l'API et les
en-têtes". The site file itself is not in the repository. A `location` that proxies to the API
must pass the visitor's address, or every visitor shares one rate limit; the two blocks that did
not were given these lines on 3 November 2026 (section 25), as the other blocks have them:

```nginx
location = /health {
    proxy_pass http://127.0.0.1:8000/health;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

Check a change with `sudo nginx -t` before `sudo systemctl reload nginx`, and read what every
block passes with
`/opt/literev-api/.venv/bin/python3 -I /opt/literev-api/scripts/nginx_site_headers.py proxy /etc/nginx/nginx.conf`
(an `ATTENTION` line names a block that does not).

**The budget names.** Six things are called a budget, and they are not the same thing:

| Name | Unit | What it bounds | Where |
|---|---|---|---|
| `EXHAUSTIVE_FEDERATION_BUDGET` / `POPULATE_FEDERATION_BUDGET` | seconds (2,700 / 600) | how long a search federates the sources: the larger of the two | `.env.example`, section 12 |
| `LLM_DAILY_COST_BUDGET_USD` | dollars a Geneva day (10) | the chat calls, never the embeddings | section 4, the admin panel |
| `LLM_DAILY_TOKEN_BUDGET` | tokens a day (0, none) | the chat calls | section 4 |
| `PIPELINE_RESTART_BUDGET` | relaunches (3) | what a start relaunches, below | `api/scenarios.py`, a constant |
| `pipeline_budget_paused_at` | a date | a pipeline whose paid steps the ceiling or the brake refused, waiting | section 4, section 10a |
| ReliefWeb's quota | calls a day (1,000) | the situation reports, counted in `reliefweb_quota` | `reliefweb_source.QUOTA_CALLS_PER_DAY` |

**The restart budget.** At startup the API resumes every pipeline a restart cut, and relaunches
the interrupted search of a NEW scenario only (sections 9 and 33). A pipeline the API's own
shutdown marked (`pipeline_resume`, `why` restart: a deploy, a `systemctl restart`) is not
counted: a stop the process saw coming is not a death. Any other relaunch (the process died:
an out-of-memory kill, a crash) adds one to `user_scenarios.pipeline_restarts`; at
`PIPELINE_RESTART_BUDGET` (3, a constant of `api/scenarios.py`, not a setting) the scenario is
marked failed instead, and the log says `déjà relancé N fois (budget 3)`: a pipeline that died
the same way at every deploy used to restart for ever (audit A4-05). A pipeline that ends `done`
puts the count back to zero, so a scenario gets its relaunches back once "Rebuild everything"
on its card has run to the end. To read the counts:
`SELECT id, pipeline_restarts FROM user_scenarios WHERE pipeline_restarts > 0;`.

**The exports stream.** An export of a scenario's articles is read from one database snapshot
over a server-side cursor and sent row by row (section 7a′): no cap, no file in memory, the count
in the `X-Article-Count` header. To check one from the server without keeping the file:

```bash
curl -sS -D - -o /dev/null -H "X-API-Key: $KEY" \
  "http://127.0.0.1:8000/user-scenarios/usr-xxxxxxxxxxxx/relevant/export?format=csv" | grep -i '^x-article-count'
```

A download nobody reads any more is ended by the database after 10 minutes idle
(`EXPORT_IDLE_IN_TRANSACTION_S` in `api/exports.py`), so it never holds a lock a deploy waits
behind.

Two sets, not one: `/relevant/export` is the evidence set the analyses read (above the threshold
or included by hand, screened or not), `/included/export` the studies included at the last
screening stage reached (full text once it has a vote, else title and abstract). A CSV starts
with its header and a RIS file holds references only; the provenance lines travel in the JSON,
XLSX (sheet Provenance), Markdown and BibTeX files. The PDFs (brief, extraction report, answers)
are written in DejaVu Sans, read from `/usr/share/fonts/truetype/dejavu` or from the copy
matplotlib ships; a log line `PDF: no DejaVu Sans found` means they fell back to Helvetica and
print Greek letters and signs such as "≥" wrong (`apt-get install fonts-dejavu-core` fixes it).

**The memory.** Every search and every pipeline step writes one `rss_mb=` line with the
process's size, and `/admin/memory/tracemalloc` names the lines that hold what grew: section 7a′
("Where the memory goes"). `/health` with the key carries `process.rss_mb` and
`process.rss_peak_mb`.

**Known issues.** The open items of `docs/test-checklist.md` (8 October 2026), checked against
the code on 4 November 2026, and the ones the audit left to other packages. Closed since the
checklist: the assistant's streams need a key (section 22); a paper stopped at the three-attempt
ceiling is read again by `POST .../extraction/run?retry_given_up=true`; the pooled panel says
when it lists only the first 120 groups (`groups_truncated`); the report says how many countries
its table leaves out; the report's limitations and the workbook count the papers read from a
text cut at the size limit, which is 300,000 characters now and a setting of the admin panel.
Closed on 16 December 2026:

- **The two PICO counts** keep their definitions (the brief counts every article with a PICO,
  the enrichment panel counts as done only a confident one), and the panel now says how many of
  its articles to process already have a card the brief counts as read (`pico.rewrite`).
- **The labelled dataset** says, while no row is accepted or corrected, that it would be empty,
  and offers the rows as extracted instead (`include_unreviewed=true`).
- **A study with no author** is named by the first four words of its title, in the pooled panel,
  the report and the workbook (`pooling.title_label`), and "?" only when it has neither.
- **`/ask` and `/ask/stream` without a scenario** no longer read the legacy global screening
  column: the shared library is nobody's review, so no decision applies there and every
  non-duplicate article is a candidate (`assistant._scope_sql`).
- **The nightly `embed_corpus.py`** is gone with the root crontab's line: on 16 December 2026 the
  server's crontab held no line of it nor of the living review, `/etc/cron.d/literev-alerts` was
  gone, and neither log had grown for 40 days (section 30).
- **`CLAUDE.md`** says the integration tests run on a throwaway database.

- **The legacy column `literature_document.screening_status` and the index
  `ix_litdoc_scenario_type`** are dropped by the API's start, on the owner's decision of
  16 December 2026. The column goes once per database, after the copy of the decisions it held
  (`LEGACY_SCREENING_DROP` in `schema_migration`), under a lock timeout of 5 s: a drop that
  could not take its lock is not recorded and runs at the next start. The day of the drop, 7
  rows held a decision, each already on the links of its article or on an article in no review;
  the index had not been scanned since 9 December. `literature_document.scenario_type` stays: a
  caller of `POST /documents` may still write it.

Nothing is left open from this list.

## 28. The Terrain tab: shown under its banner, or hidden (WP-25)

The Terrain tab ("Field Data") is a demonstration of what field sources could bring to a
scenario. It is connected to no operational feed: no emergency service, no health authority,
no alert network. Decision 5 of the audit of 28 October 2026 belongs to the owner, and both
answers are a setting, not a code change:

- `TERRAIN_TAB=banner` (the default, and what an unknown value means): the tab shows, and it
  opens on a banner, "Illustrative data, no live feed" / "Données illustratives, aucun flux
  en direct", before any figure;
- `TERRAIN_TAB=hidden`: the tab leaves the tab bar, and a link to `?tab=terrain` opens the
  search page. The routes `/terrain/*` still answer, for a script.

Set it in `/etc/literev-api.env` and restart the service. The screen reads it at load in
`GET /search/limits` (`terrain_tab`), which, like every route but `/health`, needs a key
(section 22):

```bash
KEY=$(sudo sed -n 's/^WRITE_API_KEY=//p' /etc/literev-api.env | tail -n 1 | tr -d "\"'")
curl -s -H "X-API-Key: $KEY" localhost:8000/search/limits | jq .terrain_tab
```

What the tab's API says (`api/terrain.py`), and what it no longer invents:

- weather (Open-Meteo), the route between two points (OSRM), the pharmacies within 2 km
  (OpenStreetMap Overpass) and the weekly incidence of influenza and acute diarrhoea in
  Auvergne-Rhône-Alpes (Réseau Sentinelles) are asked of those public services. One that does
  not answer gives empty fields and `data_status: "unavailable"`: the example values that used
  to stand in for it (28.5 °C and an alert, two pharmacies, an influenza incidence) are gone;
- the informal signals (ProMED-mail, GDELT) and the medication shortages (ANSM, Swissmedic)
  have no feed: their lists are empty and say `not_connected`. The two signals and the two
  shortage alerts it used to return were written by hand;
- the route is an estimate: the traffic factor and the customs delay are assumed constants
  (`assumed`), and nothing is sent to anyone (the sentence "notification sent to customs" is
  gone). The COVID-19 row, the Swiss incidences and the trends were invented and are gone; the
  trend is now computed from the last two weeks Sentinelles published. The thresholds, the risk
  multiplier, the demographics (2021 and 2022 censuses) and the climate card are reference or
  example values, and the screen labels them so;
- each call to a third-party service is kept ten minutes per point rounded to three decimals
  (about 110 m), a failure one minute: the tab used to call all five again at every opening and
  every "Refresh". The cache holds at most `TERRAIN_CACHE_MAX_ENTRIES` (512) points, the expired
  ones dropped first and then the oldest, and a latitude outside -90..90 or a longitude outside
  -180..180 is a 422 that calls no one;
- the climate card hands the Copernicus key (`CDS_API_KEY`) to the client as an argument: a GET
  used to write it to `~/.cdsapirc` of the service account and leave it there. After the deploy,
  delete that file if it exists, in the home of the account the service runs as
  (`systemctl show -p User literev-api`; an empty `User=` means root, so `/root/.cdsapirc`).

## 29. The database server's disk filled up (4 and 5 November 2026)

**What happened.** On 4 November at 14:55 UTC the disk of `literev-db-01` (CPX32, 160 GB) was
full: PostgreSQL could no longer write its temporary files (`could not write to file
"base/pgsql_tmp/...": No space left on device`, from the full-text search worker and the chunk
backfill), crashed into recovery, and then refused every connection until the disk grew. The
site answered 500 on every data route for about 18 hours. Nothing was lost: PostgreSQL recovered
by itself once it had room, and the nightly dump of 02:32 UTC was intact.

**What fixed it.** The owner rescaled `literev-db-01` in the Hetzner console (Power, Shut down;
Rescale with "CPU and RAM only" UNticked; Power on) to a dedicated type, CCX33 as advised
(8 dedicated vCPU, 32 GB RAM, 240 GB disk): check the type on the server's page. The bigger
shared types were refused: the account's limit of shared vCPUs was
reached (20 of 20), while 8 dedicated vCPUs were free (Hetzner console, Limits). The database
held 133 GB after the restart (111 GB of `document_chunk`, 11 GB of `literature_document`, 9 GB
of `document_search`).

**What was done on the app server.** While the database was down, `LEXICAL_WORKER_ON_STARTUP=0`
and `ENRICHMENT_WORKER_ON_STARTUP=0` in `/etc/literev-api.env` kept the two growing workers from
starting with the API; they were put back to 1 once the disk had room (copies of the file
before each change: `/root/literev-api.env.before-*`). Two searches were cut at their full-text step
by the outage; a restart marked such runs interrupted (or relaunched those of a scenario created
less than 48 hours ago): the others had to be relaunched from their card. Since 2 December 2026
a pipeline resumes on its own (section 33); a search alone of an existing scenario still does not.

**What to watch.** The app server cannot see the database server's disk. Read it in the Hetzner
console (the server's Graphs, Disk), or compare the database size with the disk:
`SELECT pg_size_pretty(pg_database_size(current_database()))` (with a 240 GB disk, keep 40 GB
free for WAL and temporary files). The full texts grow it most: plan the next step (a bigger
type after a limit increase, or a Hetzner volume for the data) before 200 GB. Hetzner's own
daily backup of `literev-db-01` is still to be enabled (the server's Backups tab).

## 30. The daily jobs run inside the API: remove the crontab lines right after the deploy (delivery 1)

**What changed.** The living review ran from the root crontab, outside the repository, and
stopped silently until November 2026 (section 25); the alert digests ran from
`/etc/cron.d/literev-alerts` at 07:10 (section 7d). Both now run inside the API, from its
background worker (`api/scheduled_jobs.py`, called by the worker's cycle every 30 s, at most one
look a minute), together with a third job, the stored monitor of every trained model:

| Job | Hour in Geneva (variable) | What it does |
|---|---|---|
| `living_review` | 00:00 (`LIVING_REVIEW_SCHEDULE_AT`) | every scenario with a query and either an e-mail address subscribed to its alerts (`owner_email`) or its owner's switch "Watch this review every day" (`living_watch`). Every night, over the last 7 days (`LIVING_REVIEW_SCHEDULE_DAYS`): PubMed only, with the scenario's PubMed strategy, its facets and its years (`living_pubmed_query`), then the cosine scoring of the links it made, waited for up to `LIVING_REVIEW_SCORE_WAIT_S` (900 s) so that the digest counts them. Once a week (`LIVING_REVIEW_FULL_SEARCH_DAY`, Sunday by default): the review's full search instead (below) |
| `model_monitor` | 06:00 (`MODEL_MONITOR_SCHEDULE_AT`) | the monitor of every scenario with an active trained model, stored in `model_monitor_runs` |
| `article_notices` | 04:00 (`ARTICLE_NOTICES_SCHEDULE_AT`) | the server: Crossref's retractions, concerns and corrections (section 40) |
| `alert_digests` | 07:10 (`ALERT_DIGESTS_SCHEDULE_AT`) | every subscription due by its frequency |

A job is due from its hour to the end of its day in Geneva: an API that was down at that hour
(a deploy) runs it at its first look afterwards, once the job has runs recorded (the day of the
deploy that brings the schedule is read otherwise, below). "off" stops one job, `SCHEDULED_JOBS_ENABLED=0`
all three, and nothing runs where the worker is off (`ENRICHMENT_WORKER_ON_STARTUP=0`).

**The lock of the day.** Every run is a row of `scheduled_job_run` (job, scenario or `*`, the day
in Geneva, who ran it: `worker`, `cron` or `manual`, start, end, new papers, links, error, state
`running` · `done` · `partial` · `error` · `interrupted`). A run of the schedule, the worker's
or the crontab's, first inserts its row under a unique partial index on (job, scenario, day):
the first to insert it runs, any other finds it and skips. So two API processes, a restart, or
the old crontab firing next to the worker never run the same scenario twice in a day. A run whose
process died (a restart in the middle of the night) is read `interrupted` and taken again the
same day, up to three times; a run that failed is not, and shows its error until the next day.
A run asked for by hand (`POST /living-review/run`, the CLI's `--scenario`, or
`/alerts/run-digests?force=true`) is recorded but takes no lock.

**Where to read it.** A scenario's Alerts tab shows its last run, the next, the new papers found
and any error (`GET /user-scenarios/{id}/living-review/status`). The owner's monitor (`#admin`,
"Daily jobs", `GET /admin/monitor`, `scheduled`) shows every job: today's runs by state, the new
papers, the last run, the next, and the failures of the last two days. In SQL (read-only):

```sql
SELECT job, scenario_id, triggered_by, state, started_at, finished_at, new_papers, error
  FROM scheduled_job_run WHERE run_day >= CURRENT_DATE - 1 ORDER BY started_at DESC;
```

**The day of the deploy.** The deploy restarts the API in the day, after the old crontab line
reviewed the night with the code before, which recorded nothing. On its first look ever at a
job (no row of it in `scheduled_job_run`), the worker does not run that day again: the living
review is recorded from the night's report (`living_review_last_run.json`, when it is dated
today in Geneva) as the crontab's run of each scenario it reviewed (`triggered_by = 'cron'`,
`detail.seeded_from`), and the model monitor and the alert digests, when their hour passed more
than an hour before (`FIRST_LOOK_GRACE_H`), wait for their next hour. A report of an earlier
day (the crontab failed that night) is not one: the worker reviews the day at once. Later
restarts keep the catch-up: a job missed while the API was down runs at its first look.

**Right after the deploy, the owner removes the two cron entries** (nothing in the repository
can). Do not leave them: until they are removed, the crontab and the worker can both start a
living review the same night. The day's locks keep any scenario from being reviewed twice,
but the two processes then search PubMed at the same time, each with its own spacing of the
requests (two NCBI throttles, so twice the rate the key allows, and 429 answers), and both
write the run's state and report. The digests' line is safer (one lock for the whole server,
so the digests go once), but it goes too. The worker takes over the same day (the table
above shows its runs with `triggered_by = 'worker'` from the next hour of each job), so
remove them at once:

1. **The living review line of root's crontab.** Show it: `sudo crontab -l | grep -n living_review_scheduler`.
   The line to remove is this one (as `docs/GESICA_User_Guide.md`, now kept as history, set it;
   the audit of 28 October found it there twice, so remove every line that runs
   `living_review_scheduler.py`; its `--all-scenarios` is the old name of `--user-scenarios`,
   still accepted):

   ```
   0 0 * * * cd /opt/literev-api && /opt/literev-api/.venv/bin/python living_review_scheduler.py --all-scenarios --user-scenarios --days 7 >> /var/log/literev-living-review.log 2>&1 && /opt/literev-api/.venv/bin/python embed_corpus.py --project gesica >> /var/log/literev-living-review.log 2>&1
   ```

   Keep a copy, then edit: `sudo crontab -l > /root/crontab-$(date +%F).bak && sudo crontab -e`.
   The `embed_corpus.py` half goes with it: the worker embeds every new chunk within 30 s
   (section 27).
2. **The alert digests.** The file holds one line:

   ```
   10 7 * * * root /usr/local/bin/literev-alerts >> /var/log/literev-alerts.log 2>&1
   ```

   Remove the file: `sudo rm /etc/cron.d/literev-alerts`. The wrapper
   `/usr/local/bin/literev-alerts` can stay for a run by hand (it now answers
   `already_ran_today` once the day's digests are sent).

Then `sudo crontab -l | grep -c literev` and `ls /etc/cron.d | grep literev` show nothing left
of the two. The logs `/var/log/literev-living-review.log` and `/var/log/literev-alerts.log` stop
growing; the runs are in `scheduled_job_run`, and the living review's last report is still
written where `/living-review/status` reads it.

**What a run sends, and what the digest says (lot 8, 25 December 2026).** The watch sent PubMed
the scenario's raw `query`, with no facet and no year bound; it now sends what the search sends
PubMed, and the run's `detail.searches[].query` keeps the string (4,000 characters). It still
queries PubMed alone: the other ten sources are refreshed by running the search again, and the
Alerts tab says so. The links it makes are scored at once when OpenAI is configured; those left
without a score (`detail.unscored_links`) are said apart in the digest ("3 are not scored yet"),
no longer counted under the threshold. The digest is written in the subscriber's language
(`alert_subscriptions.lang`, sent by the Alerts tab), else the review's (`pipeline_lang`), else
English. The owner can freeze a version of the review in the same tab (`review_version`:
the PRISMA answer, the included and relevant ids, the brief, the threshold).
"Show the update since this version" compares it with the review of now, as the PRISMA 2020
diagram of an update (`api/prisma_update.py`, lot 8c): new records are those the version did not
hold (`corpus_ids`; a version frozen before that column is compared by the date of the links), and
the total is the PRISMA card's. A version whose studies cannot be told answers 409: freeze a new one.

**The weekly full search (lot 8b, 25 December 2026).** Once a week the same run sends each watched
review its FULL federated search instead of the PubMed pass: the job a relaunch of that review's
search runs (`_launch_populate_job`, with `watch=True` and no pipeline after it), so every source of
its plan, the library's dedupe, the links, their cosine scores, then Cohere on the new links only.
`LIVING_REVIEW_FULL_SEARCH_DAY` (`mon` ... `sun`, default `sun`, `off` for the PubMed pass alone)
names the day; the hour is the watch's (`LIVING_REVIEW_SCHEDULE_AT`). A review is due once that
day has come since its last full search (the PRISMA card's `computed_at`), so a review relaunched by
hand during the week is not searched again, and a Sunday missed (API down) or deferred is caught up
the next night. Deferred, with the PubMed pass instead and `detail.full_search_deferred` saying why:
the admin brake on or OpenAI off (`llm_calls_paused`), a search or a pipeline of the review running
here or in another process (`search_or_pipeline_running`). No full search starts from 01:45 to
02:50 UTC (the backup, section 25): it waits. The watch waits up to
`LIVING_REVIEW_FULL_SEARCH_WAIT_S` (3 h) for each review's search; past it the search goes on by
itself and the run is `partial` (`detail.still_running`). A source down (CORE's breaker, OpenAlex's
quota) makes the run `partial` and names it; the search's own guards apply as on a relaunch. The
run's `detail.mode` is `full` or `pubmed`. The sources take a year bound, not a date: the search is
the review's, and the dedupe absorbs what the library holds. Its PRISMA figures carry
`living_watch: true` and add no round to the review's sum (a weekly re-identification would
inflate it and push the review's own searches out of the last 20 rounds). It does not precompute
the clustering or the graph (their summaries are model calls): they are computed when opened.
Cost per review and week: the embeddings of the new records only (a few cents for hundreds of
abstracts), Cohere on the new links only, and no model call unless the stored strategy is missing
or a natural-language facet has no cached translation (then one strategy call, as a relaunch).

**Running one by hand.** `POST /living-review/run?scenario_id=<id>` (detached), or on the server
`cd /opt/literev-api && .venv/bin/python living_review_scheduler.py --scenario <id>` (recorded as
`manual`). The CLI with `--user-scenarios` (or its old name `--all-scenarios`) and no
`--trigger` counts as the crontab's run and skips what the day has already done;
`--trigger manual` runs regardless.

## 31. The forecast workspace: feeds, a run a day, the scores on past seasons (forecast phase F1, 16 November 2026)

**What it is.** A forecast (`api/forecasts.py`, the arithmetic in `forecast_engine.py`) is a
place, the services it watches and its feeds. The template `geneva-respiratory` makes one for
Geneva's respiratory season:

| Feed | Connector | What it holds |
|---|---|---|
| `flu_cases` | `foph-influenza-cases` (canton GE) | lab-confirmed influenza cases per ISO week since 2013 (FOPH mandatory notifications) |
| `ili` | `foph-ili-consultations` (region_1) | consultations for influenza-like illness per 100,000 per week since 2013 (Sentinella region 1: GE, VD, NE, VS) |
| `wastewater` | `foph-respiratory-wastewater` (canton GE) | influenza A and B, RSV and SARS-CoV-2 in the Aïre plant's wastewater, daily since 2022 |
| `weather` | `open-meteo-weather` | mean temperature and humidity observed in Geneva, daily since 2013 |
| `weather_forecast` | `open-meteo-forecast` | the next 16 days, kept night after night; no model reads it yet |

The three FOPH feeds read the CSV exports of the FOPH's infectious-disease dashboard
(`https://www.idd.bag.admin.ch/api/v1/export/latest/<dataset>/csv`, the resources of
opendata.swiss `influenza1`; `FOPH_IDD_BASE_URL` moves them). Its services: the influenza
cases of the canton and the consultations of the region, two public series that stand in for
the demand, and three that wait for their data: calls to 144, the HUG's emergency visits and
beds occupied. Those counts are health-service data, even aggregated: they come in under the
data agreement with the services, as aggregated daily counts only, kept apart from the
library (forecast phase F4).

**What runs, and when.** Every forecast not archived has its day at 05:40 in Geneva
(`FORECASTS_SCHEDULE_AT`, job `forecasts` in `scheduled_job_run`, one row per forecast and day
under the day's lock):

1. its feeds are fetched, each at most once a day (`forecast_feed_fetches`): a content that
   changed is kept as a new version, compressed; the same content is a fetch that points to the
   version it repeats; a failure is a fetch of its own, with its message (no key in it);
2. its run of the day (`forecast_runs`, one per forecast and day): for each service with data,
   the quantiles (10, 25, 50, 75 and 90%) of the next periods up to the horizon (14 days after
   the day of the run, so four weeks ahead of a weekly series published eight days late), the
   seasonal baseline of the same periods, the levels now, expected (the median's worst) and at
   the high end (the 90th percentile's worst), the phase of the season (1 before, 2 rise,
   3 peak, 4 decline, 5 after), the model and how it was trained, and the version of every
   series it read. `changes` lists what moved since the run before: a feed with new data, a
   feed that failed, a feed late by more than a week on its usual delay, a level that changed.
   **A run is made once and never again**: a past forecast is read as it was made;
3. when its last scores are a week old, its scores on past seasons (`forecast_backtests`),
   made after every forecast's run of the day, as a record of their own
   (`scheduled_job_run.scenario_id` = `<id>:scores`), so no forecast's run waits behind
   another's scores: every candidate (boosted quantiles with and without the predictors,
   persistence, the ensemble of the boosted quantiles and the seasonal baseline averaged
   quantile by quantile, and the seasonal baseline: the same weeks of the last five seasons)
   replayed origin by origin over
   the last five complete seasons, each trained only on what was observed by its origin and
   each predictor read with its delay, the thresholds of a season taken from the five seasons
   before it. About a minute per service, on one thread.

**The model in service** is, by default (`model: auto`), the candidate with the lowest weighted
interval score in the last scores; before any scores, the boosted quantiles. The seasonal
baseline can win: then the forecast runs on it, and says so (`model.why`).

**The thresholds** of a service where "strained" and "critical" begin: those set by hand on
the service, else 85% and 95% of its capacity, else its history (the 75th and 90th percentiles
of its October-to-May values over the last five seasons).

**The two gates.** A forecast starts in `development`. `shadow` (it runs and is scored every
day, and no decision relies on it) needs the data agreement signed
(`PATCH /forecasts/{id}` with `data_agreement_signed: true`) and its last scores passed: over
at least three seasons, the model's weighted interval score is lower than the baseline's, its
high end covers at least as many of the strained weeks, and it warns of the season's onset at
least as early (a warning counts only when its high end crosses within one week of the true
onset, so a forecast that cries wolf gains nothing). `in_service` needs a shadow forecast and
`services_confirmed: true`. `archived` stops its runs.

Measured on the data of 16 November 2026 (the five seasons 2021-22 to 2025-26, forecasts four
weeks ahead of the last week published), before the first run on the server:

| Service | Best candidate | Interval score (model / baseline) | High end on strained weeks | Onset warned (days ahead) | Gate |
|---|---|---|---|---|---|
| Influenza cases, Geneva | boosted quantiles, without the predictors | 23.6 / 37.5 | 72% / 43% | 22 / 22 | passed |
| Influenza-like illness, region 1 | boosted quantiles | 22.1 / 28.8 | 75% / 74% | 14 / 24 | not passed (lead time) |

The forecast passes only when every service with data passes: the consultations, which the
seasonal baseline warns of earlier, hold it in development, as the data agreement does.

On 20 November 2026 (engine 2) the ensemble joined the candidates: on the consultations it has
the lowest interval score (21.1) and covers the strained weeks better with its high end (85%),
and it does not warn earlier (17 days). The model warns 14 days ahead in each of the five
seasons, where the baseline warns 14 to 28: three and four weeks out, the model's high end
crosses the strained level too early (the consultations sit just below it before the season),
which the rule counts as no warning. Nothing tried changed that (a heavier baseline at longer
horizons, the higher of the two high ends): the gate stays as it is, and the consultations wait.

**By hand** (master key, or the forecast owner's key; a user key sees only its own forecasts and
those shared with it):

```bash
curl -s -H "X-API-Key: $KEY" -X POST localhost:8000/forecasts -H 'Content-Type: application/json' -d '{"template":"geneva-respiratory"}'
```

```bash
curl -s -H "X-API-Key: $KEY" -X POST localhost:8000/forecasts/<id>/runs
```

```bash
curl -s -H "X-API-Key: $KEY" -X POST localhost:8000/forecasts/<id>/backtests
```

`GET /forecasts/{id}` shows the feeds at their last fetch, the services, the last run, the last
scores, the work in progress and the recent recorded work; `GET /forecasts/{id}/runs/{day}`
one run as it was made; `GET /forecasts/{id}/feeds` the freshness, gaps and versions of each
feed. In SQL (read-only):

```sql
SELECT run_day, state, level, jsonb_object_keys(services) FROM forecast_runs WHERE forecast_id = '<id>' ORDER BY run_day DESC LIMIT 10;
```

**The screens** (forecast phase F2), behind the preview `forecast`: the master key has it, and the
admin panel (`#admin`, the keys) gives it to a user key. The app gets a Forecast tab:

- **Today**: for each service, its level now and at the high end, the forecast against its
  thresholds and capacity, the phase, what moved since yesterday, and "Why this number?" (the
  feed versions, the model, where the thresholds come from); the services that await their data
  are shown as such;
- **Season**: the observed curve of the season, the same weeks of the season before, and every
  forecast made in it, with the error of each on the weeks observed since
  (`GET /forecasts/{id}/season?service=`);
- **Decisions**: the decision log (`GET` and `POST /forecasts/{id}/decisions`, table
  `forecast_decisions`): what was done about an alert (acknowledged, staff, beds, escalated,
  nothing, other with a note), by whom, tied to the run and the levels it answered; an entry is
  never changed, a correction is a new one;
- **Evidence L1 to L6**: each question of the poster (predictors, transmission, algorithm,
  outcome, alert thresholds, living update) tied to a review (`PUT /forecasts/{id}/questions/{q}`).
  Its answer is what the review holds for it, read from the database without a model: the
  features, the epidemic parameters, the algorithm, the outcome or the alert thresholds of its
  Variables & Model, the papers they cite, and the review's relevant papers. It is kept as a
  version (`forecast_question_versions`); the forecast uses the one in use, and every run records
  which (`inputs._questions`). Each morning, and on `POST /forecasts/{id}/questions/refresh`, a
  review whose answer changed gets a proposed version, which waits: accepted it becomes the one in
  use, rejected the one in use stays (`POST /forecasts/{id}/questions/{q}/proposal`);
- **Data**, **Model** and **Setup**: the feeds and their versions, the scores on past seasons and
  the gate, the status, the two gates and each service's capacity and thresholds.

**The services' own counts** (forecast phase F4). Calls to 144, the HUG's emergency visits and
beds occupied are health-service data, even aggregated. They come in only:

- once the data agreement is signed (`data_agreement_signed`, Setup); before, the upload answers
  409;
- as aggregated counts: a CSV of two columns, `date` (YYYY-MM-DD) and `value` (a count at least
  zero), one line per day or week; any other column (a name, an identifier) is refused, and so
  are a date twice, a negative count, more than 20,000 lines or 2 MB
  (`POST /forecasts/{id}/services/{key}/data`; the blank file is
  `GET /forecasts/{id}/services/{key}/template`);
- into a feed of their own (`service_<key>`, connector `service-upload`), kept as versions in
  `forecast_feed_fetches` like the public feeds, never in the shared library, and never fetched:
  a new file is a new version. The service's series becomes that feed.

From the first upload, **every access to the forecast is logged** (`forecast_data_access`,
`GET /forecasts/{id}/access-log`, the Data screen): each request with its key, route and address,
each upload, each run that reads the counts (by the schedule or by hand), each deletion. The
owner can delete a service's counts (`DELETE /forecasts/{id}/services/{key}/data`): every version
goes, the runs lose the observed values they had copied (`observed`, `last_observed`), and the
service waits for its data again; the deletion is logged too. Where the counts are hosted (this
server and its database) is for the agreement to accept.

The services' front door is the same app opened with `#ops` (or `#ops=<forecast id>`): Today,
Season, Decisions and Sharing, on one column for a phone, without the review workbench. It
opens for any key: the list holds the forecasts the key owns or was invited to.

**Sharing** (forecast phase F5, `api/forecast_sharing.py`). The owner of a forecast (the key that
made it, or the master key) invites people from its Sharing tab, as a review's owner does
(section 22), for one of two roles: a **viewer** reads everything the forecast shows; a
**decider** reads it and records the decisions taken on its levels. Everything else (runs and
scores by hand, services, feeds, evidence links, the services' counts, the access log, members,
invitations) stays the owner's; a member is refused it with a 403 that says so, and a key the
forecast is not shared with sees nothing (404). An invitation is a link `#invite=lrf_...`
(`forecast_invitations`, the token kept as its SHA-256 only, valid 14 days by default and used
once), answered by the reviews' two open routes; a person without a key gets one of their own
(a guest key: it starts nothing, the admin panel revokes it), and lands on `#ops=<id>`. A member
leaves from the same tab; the owner changes a role or removes a member (`forecast_members`).
Every access by a member to a forecast that holds the services' counts is logged as the owner's
are.

**The email of a level that changed.** Anyone who opens a forecast may add an address
(`POST /forecasts/{id}/subscriptions`, the Sharing tab, French or English). After each run that
changed a level, now or at the high end, one email per address names the services and their
levels (`normal`, `strained`, `critical`), never a count: the services' own counts may be under
the data agreement. It carries a link to `#ops=<id>`, a note when the forecast is not in service,
and a link that unsubscribes without a key, signed like a digest's (`ALERT_UNSUBSCRIBE_SECRET`,
section 10; without it, the email says to unsubscribe from the Sharing tab). Each email is kept
in `forecast_notifications`, once per run and address: `sent`, `failed` (with its error, no key
in it) or `not_sent` (no `SMTP_HOST`); `GET /forecasts/{id}/notifications` lists them for the
owner. A member removed, or whose key is revoked, receives nothing more.

**Storage.** The weekly feeds change once a week and keep one version a week; the weather
changes every day (about 40 KB compressed a day). A run is a few dozen kilobytes. Nothing of
it is pruned: the runs are the record of what was forecast.

## 32. A review's own Excel extraction template (25 November 2026)

**What it is.** The structured extraction (`api/extraction.py`) fills ONE template,
the T2.4 / T4.5 One Health workbook. A review of another question (mental health, risk
communication, health-care capacity, exposure and transmission...) has its own Excel extraction
template, one per search. Its owner uploads it in the Extraction step ("Upload extraction
template"), and LiteRev fills it (`api/extraction_templates.py`):

1. **Read without a model.** Every visible sheet that holds a table is a sheet to fill: its row of
   column names (under a title, if there is one), then for each column what the workbook already
   says of it: an instruction in the row under the names (when that row is followed by an empty
   one), in the name's comment, or in an instructions sheet (a column naming the variables, one
   explaining them); the values of its drop-down list (a list typed in the validation, or a range
   of another sheet, hidden or not, or a defined name); a number or date validation; "(Y/N)" in
   its name. Columns named ID, author, author and year, year, title, journal, DOI, PMID,
   reference or link are filled from the article's record, never by the model. A sheet named like
   an instructions sheet (instructions, readme, codebook, lists, dropdown...) is offered left out.
   A hidden sheet is never filled. At most 12 sheets, 80 columns a sheet, 200 columns filled by the
   model, 5 MB, 60 MB once unzipped. `.xls` and `.csv` are refused with a sentence: save as `.xlsx`.
   Every other reader of an uploaded `.xlsx` or `.docx` (articles, screening decisions, model
   dataset, codebook annex) goes through the same guard before it reads the file
   (`check_office_archive`, `api/additions.py`): 200 MB once unzipped by default, 60 MB for an
   annex, 2000 parts, no XML entity.
2. **Checked by the reviewer before anything is paid** (`PATCH`): a sheet left out or included,
   one row per paper or one row per finding (at most 15 per paper), and for each column what
   fills it (the paper, the record, nothing), the instruction the model gets and its allowed
   values (typed as `a | b | c`; values make the column a choice, none make it text again).
3. **Tried, then run.** "Try on 5 papers" reads the first five; "Fill from the N papers not read
   yet" reads every relevant paper (above the threshold, or included by hand, never the
   excluded), one call each (call kind `template_extraction`, priced before the click), from its
   full text when it has one, else its abstract, once its full-text outcome is settled (the read
   once rule). The run first looks for the full texts its papers wait for (network only, no
   model call; the panel shows "Fetching the full texts first"), by batches of 25 so that Stop
   is heard between two, then reads them in the same run; a trial looks only for as many as it
   needs, and a resume by the worker only for those whose last error is old enough to ask again. A paper whose answer cannot be read is charged
   one attempt, given up after three ("Try the given-up papers again"). A transient failure (the provider, the budget) costs no
   attempt: the run pauses, and the background worker starts a run someone asked for again by
   itself (`resume_requested_template_runs`, at most every `TEMPLATE_RESUME_EVERY_S`), until
   every paper is read, given up or has nothing to read; a trial never becomes a full run.
4. **Every value has its quote**, checked against the paper (`quote_found`), and whether it is
   one of the column's allowed values. Correcting an instruction makes the papers already read
   `stale`: they keep their rows, and are read again only on "Read again the N papers read with an
   earlier version" (priced).
5. **Downloaded** (`GET .../extraction-template/export`): the reviewers' OWN file (its formats,
   drop-downs and other sheets kept), the rows written under their names from the first empty
   row (an example row they left is never overwritten), plus two sheets: "LiteRev evidence"
   (each value with its quote, where in the paper, whether the quote was found and whether the
   value is an allowed one) and "LiteRev papers" (every relevant paper and what became of it, so
   the file says out of how many papers its rows are). A value read from a paper is always
   written as text, never as a formula.

One template per review. Uploading a new version of the file keeps what was paid for (30 November
2026; it deleted the papers read until then): the corrections made in LiteRev carry over where the
new file does not change them (`carry_corrections`: what the reviewer changed from the earlier
file's reading, sheets by name, columns by header), and every paper read keeps its values in the
sheets and columns the new file keeps, same sheet name, same header, wherever they moved
(`remap_readings`); a renamed or removed column's values are left out. Papers the new version asks
something else of are `stale`, read again only on request. A request to fill the template is
dropped: the reviewer checks the new reading before anything is paid. The panel asks before
replacing a template that has papers read, then says what was kept (`replaced` in the answer).
"Remove" still removes the template and its papers. The tables are `extraction_templates` (the file as uploaded, what was read of it, the run
asked for) and `template_extractions` (per paper: its rows, the version of the template it was
read with, its attempts and error). A copied review does not take the template.

The Analysis step shows what the grid says, column by column (`api/grid_summary.py`, `GET .../extraction-template/summary`
and `/summary/values`): each paper's answer with its quote, the values a column repeats, and a median with its range only
when at least three papers and half of those that fill the column give one number, in one unit. Nothing is pooled and no
model is called. The epidemiological parameters come below; a review outside One Health that has none is not asked for them.

**On the server** (read-only):

```sql
SELECT t.scenario_id, t.name, t.run_requested_at, count(e.*) FILTER (WHERE e.state = 'done') AS read,
       count(e.*) FILTER (WHERE e.state = 'failed') AS failed
  FROM extraction_templates t LEFT JOIN template_extractions e ON e.template_id = t.id
 GROUP BY t.id ORDER BY t.id;
```

## 33. A cut pipeline resumes by itself, where it stopped (2 December 2026)

On 1 December 2026 OpenAI's credit ran out at 21:23 UTC: two reviews created that evening ended
"done" with 1,509 papers unread, and only a click on their card would have finished them, paying
again for every step they had done. A deploy cut every pipeline in flight, and only a new
scenario's was relaunched: merges waited for an idle moment while ISS ran pipelines all day.

**What a pass keeps.** Each pass writes its record in `user_scenarios.pipeline_pass` at every
step: the state of each step, the fingerprint of what it read at its start (`sha_at_start`:
question, threshold, language, nature) and the date its incremental reads start from
(`read_from`). A new pass clears it; a resumed pass carries it on.

**Two cuts, one resume.** `user_scenarios.pipeline_resume` holds what a resume needs:
`{"from": step, "why": "restart" | "provider", "at": date, "fruitless": n}`.

- *A restart.* The API's shutdown (the lifespan's end, `mark_pipelines_cut_by_shutdown`) marks
  every running pipeline `why` restart. At the next start (`RESUME_ON_STARTUP=1`) each pipeline
  left running resumes 60 s later (`PIPELINE_RESUME_AFTER_RESTART_S`) from the first step its pass
  left unfinished, whatever the scenario's age. A marked one is not counted against
  `PIPELINE_RESTART_BUDGET`; one without the mark (the process died) is, as before (section 27).
  The card says the pipeline resumes by itself at step X in about a minute while it waits.
  With `RESUME_ON_STARTUP=0` (the tests, the smoke test, the demo video) nothing resumes:
  every cut pipeline is marked interrupted, to relaunch from its card.
- *The provider.* A pass whose paid step the provider refused (its credit, quota or key, an
  outage: a step `paused` or `stopped` by such a reason, or ending in error or skipped with
  it) is not finished: it ends with the mark `why` provider, no `pipeline_done_at` and no
  fingerprint, and its card says it stopped at step X and will resume on its own. The ceiling
  and the brake are not such cuts: they keep their own hold (`pipeline_budget_paused_at`,
  section 4). The background worker (`resume_cut_pipelines`, at most once a minute) resumes it
  from that step as soon as a chat call was answered after the cut (`llm_usage`, the embeddings
  left out), or else after 30 minutes (`PIPELINE_RESUME_WAIT_S`), doubled at each resume the
  provider cut again at the same step (`fruitless`), up to 6 hours. A pass cut again
  (`fruitless` 1 or more) waits that doubled wait whatever answers meanwhile: `llm_usage` mixes
  every provider, and an answer from OpenAI says nothing of the local server or of Claude when
  that is the one down, so such a pass no longer comes back every minute. Nothing while the
  provider's pause, the ceiling or the brake refuses calls. The mark is cleared before the
  launch, so a pass resumes once; a click on "Rebuild everything" clears it too.

**What a resumed pass pays.** The incremental steps (embeddings, scoring, full texts, PICO,
metadata) run again and find nothing left but what the cut left. The
others (extraction, clustering, knowledge graph, brief, variables, actions) that the pass
finished before the step it resumes from are taken over, marked `taken_over` in the steps,
never paid again: unless the fingerprint changed since the pass started (a new threshold, a
new question), and then every step runs. The pipeline's own extraction records its request
(`scenario_settings.extraction_request`, `"by": "pipeline"`), so it survives a restart on its
own like a reviewer's; a request someone made stands as asked, and a pass the ceiling holds
that will not resume by itself drops the pipeline's request, as before.

**Reading it on the server.**
`SELECT id, pipeline_status, pipeline_step, pipeline_resume FROM user_scenarios WHERE pipeline_resume IS NOT NULL;`
lists the pipelines waiting to resume; the log has one `Startup:` line per pipeline resumed
after a restart ("reprise à l'étape X dans 60 s") and a `cut by the provider at X, which
answers again` line per resume after an outage. `tests/test_a_cut_pipeline_resumes_where_it_stopped.py`
pins all of this.

## 34. What the LLM costs on the card, and the passes over the articles at half price (3 December 2026)

**The meter and the card.** OpenAI is paid by automatic top-ups of $10 of credit. Each one is
charged $10.81 (Swiss VAT, 8.1%) and the card adds its foreign-currency fee: on 2 December 2026
each top-up cost CHF 9.21 plus a fee of about CHF 0.79, so **CHF 10.00 per $10 of credit**.
`llm_usage` counts OpenAI's list price in dollars, before VAT and the card's fee, and counts it
right: the five whole gaps between that day's top-ups held $10.56, $9.73, $9.03, $9.83 and
$9.81 of metered calls ($48.96 for $50 of credit). Read the meter accordingly: **$1 metered is
about CHF 1 on the card**. A top-up pays for what was spent before it, so a day's charges do not
line up with that day's meter (the 01:25 top-up of 2 December paid for the night before, the
balance having gone negative). Two savings outside the code: a card without a foreign-currency
fee (or a USD account) removes some 8%, and a VAT number entered in OpenAI's billing settings
may remove the VAT line, if LiteRev is registered for VAT (ask the accountant first).

**Where the money went.** From 30 October to 3 December 2026 the panel's `LLM_REASONING_EFFORT`
was `high`, for every call: the structured extraction wrote some 7,000 output tokens per paper,
most of them reasoning nobody reads, and on 2 December about $32 of the $54 metered went to it.
On 3 December at 06:39 UTC the panel was set back to `none` (the design baseline, temperature 0
and seed 42) and the ceiling to $30.

**The writing and the extraction keep their own effort.** `LLM_REASONING_EFFORT_WRITING`
(panel, next call) is the effort of the three calls that write a scenario's syntheses: the
evidence brief, the recommended actions, the variables and model spec, a handful of calls per
scenario. `LLM_REASONING_EFFORT_EXTRACTION` is the effort of the structured extraction and of a
review's own template, for each paper. `same` (the default of both) follows
`LLM_REASONING_EFFORT`; any effort set there is sent to those calls alone. The brief's
`_meta.reasoning_effort` says the effort it was written at, and each extraction now records its
own (`extraction_json.reasoning_effort`).

**Flex for the passes over the articles.** `LLM_FLEX_BACKGROUND` (panel, on by default): the
clients built for the passes over a scenario's articles (`MeteredOpenAI(..., background=True)`:
structured extraction, templates, PICO in the worker and in the pipeline, metadata, concepts,
parameters, findings) send their OpenAI chat calls with `service_tier="flex"`. OpenAI's price
page lists Flex for gpt-5.6-luna at $0.10 / $0.60 per million tokens, half the standard
$0.20 / $1.20: the same model, the same answer, more slowly. Such a call waits up to 600 s
(`FLEX_MIN_TIMEOUT_S`), never the 90 s of a PICO call. OpenAI refuses it with a 429 when it lacks
the capacity (not billed): the same call goes at once at the standard tier, and the process
sends its calls at the standard tier for 5 minutes (`FLEX_COOLDOWN_S`). An exhausted quota is
not asked again. The writing, the assistant, the scoring and the translations never go at Flex.
A call served at Flex is recorded as `<model>@flex` and priced at half its model's card
(`price_detail_of`), so the ceiling, the admin monitor and every sum count what OpenAI bills;
`LLM_PRICES_JSON` may name `gpt-5.6-luna@flex` to set its price. OpenAI says it will not add
Flex to new models: a model that refuses the parameter loses it for the process
(`_create_with_repair`) and its calls are billed and recorded at the standard price. Claude has
no such tier.

**Measuring what a lower effort costs in quality.** The extraction's accuracy has never been
measured, at either effort (docs/handoff-extraction.md). `scripts/extraction_effort_ab.py`
measures the next best thing on the papers themselves: it draws articles extracted at `high`
(13 November to 3 December 2026), whose prompt and text are still those of today, reads each
again at the tested effort (`--effort`, default none) and at `high` again (the noise floor: two
runs at the same effort do not agree perfectly either), stores nothing, and prints the agreement
with the stored extraction: reference fields, coverage flags, the recall and precision of the
observation rows, the agreement of their values, and the share of quotes found in the text.
Counts and rates only (the logs of the server command are public). About $0.50 for 30 articles,
metered as `extraction_effort_ab`, stopped at `--budget-usd` (1.50).

The first measurement, on 3 December 2026 (30 papers, 19 read from their full text, the same
sample for every effort, at the standard tier):

| effort | rows | rows whose quote is in the text | numeric values | output tokens per paper | cost per paper |
|---|---|---|---|---|---|
| stored (high) | 380 | 335 (88%) | 239 | | |
| high again | 383 | 361 (94%) | 244 | 5,990 | $0.0085 |
| medium | 216 | 199 (92%) | 130 | 2,053 | $0.0037 |
| low | 172 | 164 (95%) | 106 | 1,247 | $0.0028 |
| none | 285 | 236 (83%) | 193 | 1,522 | $0.0031 |

The reference fields (article type, place, dates, population, model) and the coverage flags
agree with the stored extraction about as well at none as at high again (73% and 77% of the
reference fields, 95% and 96% of the flags). The table of observations does not: at none it
keeps two thirds of the rows whose quote is found in the text, and medium and low keep fewer
still. The settings applied on 3 December after it: the extraction at high on Flex (half of $0.0085, about what
none costs at the standard tier), every other pass at none on Flex, the writing at high.

`tests/test_the_passes_over_the_articles_pay_half.py` pins all of this.

## 35. Every review has a study card (9 December 2026)

**What it is.** The facts every review wants of a paper, whatever its question: where its data
were collected (the countries, as ISO codes, and the region it names), when (the years of data
collection, never the year of publication), and on how many units (the sample size and what it
counts: participants, patients, animals, samples, households, facilities, studies, other). Its
design and its main finding were already in its PICO. A review that is not One Health (section
22, "How a review extracts") extracts the card, then its own grid; a One Health review shows the
card above its template.

**How it is read (the house rule).** The map: the card is asked with the PICO of every new
article (`api/pico_map.py`, `study_card` in `pico_json`), for about a hundred more answer
tokens. An article whose PICO was written before has none, and is read for its card alone by a
short pass (`api/study_card.py`): the PICO's text (the abstract, and the methods and results of
the full text when there is one), one call per article on the bulk model at Flex, once, cached
in `pico_json` and shared by every review the article is in; three unusable answers give an
article up (`card_attempts`), an outage charges nothing. The reduce: `api/digest.py`
(`study_card_digest` for the page, `corpus_digest` for the brief and the assistant) counts the
cards over the whole relevant subset in SQL: countries, regions, years by decade, sizes per unit
(median and quartiles, never across units).

**When it runs.** In the pipeline, after the PICO step (its result in the step's
`cards_filled`), and on request: the button of the study card in the extraction step, priced
first ("Read the card of N papers", `POST /user-scenarios/{id}/study-card/run`). A request is
kept on the scenario (`scenario_settings.study_card_request`) and resumes by itself after a
restart, the daily ceiling or a provider outage, as the extraction does. Nothing reads the cards
of the whole library in the background: on 9 December 2026 the library held 81,108 relevant
articles with a PICO and no card, about $25 at Flex to read them all (about 2,600 tokens read
and 90 written per article, $0.0003), paid only for the reviews
that ask. `STUDY_CARD_MAX_ARTICLES` (0, no cap) is an operational fallback, as the other caps
are.

`tests/test_a_review_has_a_study_card.py` pins all of this.


## 36. The design an indexer curated comes first (9 December 2026)

**What changed.** PubMed gives every MEDLINE record its publication types, assigned by NLM's
indexers from the full text ("Randomized Controlled Trial", "Systematic Review", "Case Reports",
"Observational Study"...); Europe PMC repeats them for those records. No fetcher kept them, so the
design LiteRev charted and graded was a model's reading of the abstract (the PICO's, else the
metadata pass's). The search now stores them (`literature_document.publication_type`, written by
`_ingest_doc_direct`, a gap filled on a record found again), and `study_design.raw_design_sql`
reads them first: a curated type that names a design (`CURATED_DESIGNS`) wins, the PICO refines it
only within the same family (a systematic review "of cohort studies", a clinical trial the PICO
says is randomised, an observational study it says is a cohort), and where no curated type names
a design ("Journal Article", "Review", "Letter", which a research letter carries too) the PICO
decides as before.

**The records stored before.** The populate downloads only the PMIDs the library does not hold,
so these never get their types on their own. Once, when production is idle (free, no LLM: efetch,
200 PMIDs a call, spaced by the NCBI throttle):

```bash
.venv/bin/python3 scripts/backfill_publication_types.py                 # dry run: counts, the first page
.venv/bin/python3 scripts/backfill_publication_types.py --apply --all   # writes where the row has none
```

It writes a type only where the row has none and prints counts only. The quality score reads the
same expression since section 37.

`tests/test_a_curated_design_comes_first.py` pins all of this.


## 37. One reading of each article: the reading card (9 December 2026)

**What changed.** The metadata pass (`enrichment.metadata_one`, the pipeline's step "metadata")
asked the model, in a call of its own, what the PICO call already read: the design, the size, the
country, the setting, the funding and the risk of bias. Two readings of the same abstract could
disagree, and the second was paid for every article. The PICO answer, and its study card at
version 2 (`pico_map.CARD_VERSION`), now say them all, as closed words the digest counts in SQL:
`setting` (`SETTINGS`), `funding` (`FUNDING_SOURCES`), `bias_risk` (`BIAS_RISKS`), and the
`framing` of the question (`pico`, `peco` for an exposure, `spider` for a qualitative study; the
P/I/C/O keys stay the same, the framing says how to label them).

- **The quality score** is computed as soon as a reading card is written, in the same transaction
  (`documents.refresh_reading_card_columns`, called by the three PICO writers and the card's own
  pass), by `documents.reading_card_params`: the raw design of the whole application (the curated
  type of publication first, section 36), the card's size (unless it counts studies), the card's
  risk of bias, then what the metadata pass wrote for an article read before. The admin recompute
  (`POST /admin/recompute-quality-scores`) reads the same rule.
- **The metadata pass** no longer reads an article whose card carries the appraisal
  (`enrichment.card_appraisal_sql` in `metadata_todo_sql`): it only catches up the articles read
  before, and those whose PICO failed. The panel counts an article done by either
  (`metadata_done_sql`).
- **The digest** counts the setting, the funding and the risk of bias over every card that says
  them (`n_with_appraisal`, `by_setting`, `by_funding`, `by_bias_risk`), and the brief's prompt
  says on how many cards they stand.
- **The concepts** read the card's countries and setting (`knowledge_graph._article_concepts`).
  The articles that held a card before are marked stale ONCE at startup, behind it
  (`schema_migration`: `document_concepts_read_the_study_card`), not the whole library.

- **The interface** calls it a reading card ("Fiche de lecture") wherever a reviewer reads it. The
  article row (`ReadingCard.tsx`) labels the question in its framing (PECO says Exposure, SPIDER
  has no comparator), says where the design comes from (`design_source` of
  `GET /user-scenarios/{id}/articles/{article_id}/pico`: indexed by PubMed, refined on reading,
  or read by the AI), and shows the study countries apart from the record's country (the
  `country` column, often the authors' or the journal's). The study card panel draws the
  setting, the funding and the risk of bias, each from its own field.

**After the deploy, once, when idle** (free, no LLM): recompute the scores with the curated design
first, after the publication types are caught up (section 36), by pages of 5,000 with
`only_missing=false` and `after_id=next_after_id` until `scanned` is under `limit`.

`tests/test_the_reading_card_carries_the_appraisal.py` pins all of this.

## 38. The database server ran out of memory, and PostgreSQL stayed stopped (9 December 2026)

**What happened.** On 9 December at 16:04:14 UTC the kernel of `literev-db-01` (32 GB, no swap)
ran out of memory and killed a PostgreSQL backend of the API's pool (`journalctl -k -g killed`:
`anon-rss:6588596kB`, `shmem-rss:394376kB`). That backend was running nothing (the PostgreSQL
log says `Failed process was running:` followed by nothing): it was an idle connection holding
6.6 GB of private memory left by earlier requests, next to others of 3 to 7 GB. PostgreSQL still
ran on its packaged defaults (`shared_buffers` 128 MB, `work_mem` 4 MB, `jit` on). systemd's
default `OOMPolicy=stop` then stopped the whole `postgresql@14-main` unit cleanly, so the
backends saw `terminating connection due to administrator command` and nothing restarted it:
the site answered 500 on every data route for 3 h 10, until PostgreSQL was started by hand at
19:14. Nothing was lost (a clean stop), the machine itself never rebooted (`last -x`), and its
disk was at 79 % (169 of 225 GB).

**What was done on `literev-db-01`.**

- `systemctl restart postgresql` brought it back; the API reconnected by itself (`pool_pre_ping`).
- A drop-in, `/etc/systemd/system/postgresql@.service.d/oom.conf`, holds `[Service]`,
  `OOMPolicy=continue` and `Restart=on-failure`: a backend killed for memory now costs the
  crash recovery PostgreSQL does on its own (seconds), and a postmaster that dies is started
  again. Read it with `systemctl show postgresql@14-main -p OOMPolicy -p Restart`.

**What changed in the API.** Every connection opens with `-c jit=off` (`DB_SESSION_OPTIONS`,
`api/core.py`): LLVM's compilation is the one allocation of a backend `work_mem` does not bound,
and it already cost 5 to 6 s per page open where it was left on (section on the page-open counts,
5 November). A backend lives at most 10 minutes in the pool (`DB_POOL_RECYCLE_S`, 30 before), so
whatever a heavy request leaves in its memory goes back to the server at its next checkout.
`tests/test_the_api_connections_run_without_jit.py` pins both.

**Watch it.** On `literev-db-01`, `ps -C postgres -o pid,rss,etime,args` gives each backend's
memory in KB; the API's own connections come from the app server's private address. Right
after a start they weigh about 220 MB each. If they grow again into gigabytes with JIT off, the
next suspects are the queries that build one large value in memory (`jsonb_agg`, `array_agg`,
`string_agg` over a whole relevant subset), which `work_mem` does not bound either.

**The Hetzner console types like a US keyboard and drops Shift on symbols.** From a Swiss
keyboard, `@` arrives as `2`, `&` as `7`, `>` as `.`, `|` as `\` and `_` as `-`, and a long
pasted line is cut. Unshifted symbols arrive whole (`- = [ ] \ ; ' , . /` and the backquote),
so: one short command per line, `printf '\100'` between backquotes for an `@`, `cd` into a
folder rather than a long path, and `sed -n 's/<hostname>/<text>/w <file>' /etc/hostname` to
write a small file without `>`. An SSH session from a workstation has none of these limits.

**Still to do, at a quiet moment.**

- Size PostgreSQL for 32 GB (`shared_buffers`, `effective_cache_size`; a restart of about ten
  seconds) and add a swap file, so that a peak slows the server instead of killing a backend.
- SSH on `literev-db-01` no longer answers the whole Internet: the owner set a Hetzner cloud
  firewall on it (29 December 2026), which limits who may reach port 22 (section 41). Keys
  only on that server is still worth doing, and waits on the owner's key.
- `*** System restart required ***`: a kernel update waits for a reboot of `literev-db-01`.

## 39. Database upkeep: the duplicate HNSW index, the startup's locks, a manual VACUUM (20 December 2026)

**The duplicate HNSW index goes at startup.** `document_chunk` carried two identical HNSW
indexes on `embedding` (`vector_cosine_ops`): `ix_doc_chunk_embedding_hnsw`, which the startup
builds (`_ensure_performance_indexes`), and `document_chunk_embedding_hnsw`, built once by hand
with `scripts/archive/_build_hnsw.py`. 33 GB each, neither scanned since 9 December, and every
embedding written paid for both. The API's background thread now drops the archived one
(`DUPLICATE_INDEXES`, `api/schema_boot.py`) with `DROP INDEX CONCURRENTLY IF EXISTS`, which
blocks no read and no write, and only once `ix_doc_chunk_embedding_hnsw` exists and is valid;
otherwise it leaves both and logs `document_chunk_embedding_hnsw kept: its twin ... is missing or
invalid`. The drop waits for the transactions already open on `document_chunk`, then frees the
33 GB at once. To check, after the first start that carries it (read-only):

```sql
SELECT indexrelid::regclass, indisvalid, pg_size_pretty(pg_relation_size(indexrelid))
  FROM pg_index WHERE indrelid = 'document_chunk'::regclass;
```

`document_chunk_embedding_hnsw` is gone, `ix_doc_chunk_embedding_hnsw` is there and valid. A
restart during the drop can leave it invalid: the next start drops it again.

**The startup DDL waits 5 seconds for a table, never longer.** `ALTER TABLE ... ADD COLUMN IF
NOT EXISTS` takes the table to itself before it checks whether the column exists, so behind the
nightly `pg_dump` (02:30 UTC, about 12 minutes, a read lock on every table, section 25) a restart
used to hold `import main`, `/health` and the deploy until the dump ended. Now
`_exec_ddl_isolated` does not send a statement whose columns all exist (it reads
`information_schema`, which takes no lock), so a normal start takes no exclusive lock at all, and
runs every other statement under `SET LOCAL lock_timeout = '5s'` (`STARTUP_DDL_LOCK_TIMEOUT`).
When the timeout fires, the start goes on: the log says `verrou non obtenu en 5s ... réessayée au
prochain démarrage`, the statement is counted in `/health` `schema.ok` (so a deploy that brings a
new column during the dump rolls back instead of serving without it), and the next start runs it
again. If it happens, restart the API once the dump is over (`journalctl -u literev-backup.service`
says when it ended). The statements that `api/scenarios.py` sends in its own transaction (the
`user_scenarios` table) run under the same `lock_timeout`, and its `folder_id` column goes through
`_exec_ddl_isolated`. The Alembic step of `deploy.sh` waits at most `ALEMBIC_LOCK_TIMEOUT`
(`alembic/env.py`, 10 s by default) for a lock, then fails; the deploy logs it and goes on, and
the app applies its guarded DDL at boot. Still, avoid merging between 02:30 and 02:50 UTC.

**A manual `VACUUM (ANALYZE)` of the three busiest tables.** On 20 December production showed
that autovacuum had not run since 9 December on `document_search`, `article_scenarios` and
`search_returned_docs`: 79 000 dead rows in `document_search`, whose stale statistics counted 4 700
live rows when it holds about 2.6 million. Dead rows make
every scan read pages of nothing, and stale statistics make the planner guess. On
`literev-db-01`, as `postgres`, in `psql` on the database (each `VACUUM` runs on its own, outside
a transaction; it blocks no read and no write, but avoid 02:30 to 02:50 UTC, when the dump reads
the disk):

```sql
-- before: dead rows, and when each table was last vacuumed and analyzed
SELECT relname, n_live_tup, n_dead_tup, last_vacuum, last_autovacuum, last_analyze, last_autoanalyze
  FROM pg_stat_user_tables
 WHERE relname IN ('document_search', 'article_scenarios', 'search_returned_docs');

VACUUM (ANALYZE, VERBOSE) document_search;
VACUUM (ANALYZE, VERBOSE) article_scenarios;
VACUUM (ANALYZE, VERBOSE) search_returned_docs;
```

Then the same `SELECT`: `n_dead_tup` near zero, `last_vacuum` and `last_analyze` today. If
`VERBOSE` says `... are dead but not yet removable`, a transaction older than those rows holds
them: find it with
`SELECT pid, state, xact_start, backend_xmin, left(query, 80) FROM pg_stat_activity WHERE backend_xmin IS NOT NULL ORDER BY xact_start;`
(an `idle in transaction` session of a script, a forgotten `psql`), end it, and vacuum again.

**Why autovacuum did not run, and what to look for.** In the PostgreSQL log of `literev-db-01`
(`/var/log/postgresql/postgresql-14-main.log`):

- `canceling autovacuum task` followed by `automatic vacuum of table "...document_search"`: a
  statement that wanted a stronger lock (a DDL at a start, a `TRUNCATE`, a `CREATE INDEX`) made
  autovacuum give up. Once in a while is normal; on every attempt, the table is never cleaned.
- nothing at all about the tables: autovacuum logs its runs only with
  `log_autovacuum_min_duration` set. `ALTER SYSTEM SET log_autovacuum_min_duration = '10s';
  SELECT pg_reload_conf();` makes each run longer than 10 s write one line (no restart).
- `SHOW autovacuum;` and `SHOW track_counts;` both `on`; `SELECT relname, reloptions FROM pg_class
  WHERE relname IN (...)` shows no `autovacuum_enabled=false`.
- `SELECT pid, xact_start, query FROM pg_stat_activity WHERE backend_type = 'autovacuum worker';`
  lists the workers at work: a single worker stuck on `document_chunk` (110 GB) for hours leaves
  the others waiting while `autovacuum_max_workers` (3 by default) are busy.

Read the `SELECT` on `pg_stat_user_tables` again a week later. If the dead rows climb back with
no autovacuum, lower the threshold of these small, much rewritten tables, for example
`ALTER TABLE document_search SET (autovacuum_vacuum_scale_factor = 0.05);`, and write it down
here.

---

## 40. The retractions published against articles (29 December 2026)

`api/notices.py` keeps a copy of the notices Crossref holds (its members' and the Retraction Watch
database, free, no key) in `article_notice`: about 90,000 retractions and expressions of concern
and 350,000 corrections. Every article is compared with it by DOI when it is shown. The job
`article_notices` copies what Crossref indexed since the last copy every night, and the whole list
once every 30 days; its first run starts at the API's first look after the deploy. LiteRev never
excludes an article because of a notice.

Crossref takes one request at a time, one a second, and answers 429 beyond: the copy waits up to
five minutes between two tries. `CROSSREF_MAILTO` (`info@literev.com` by default) is the
contact address given to Crossref, for its faster pool; set empty, none is sent.

On the server, in `psql` on the database:

```sql
SELECT kind, COUNT(*), MAX(seen_at) FROM article_notice GROUP BY kind;
SELECT started_at, finished_at, state, error, detail FROM scheduled_job_run
 WHERE job = 'article_notices' ORDER BY id DESC LIMIT 5;
```

`partial` means that a list came back shorter than Crossref announced: nothing is dropped then, and
the next night reads it again. An article retracted by mistake in Crossref is corrected there, and
its mark goes at the next whole list.


## 41. Who may reach the servers: the cloud firewall over ufw (29 December 2026)

Two firewalls sit in front of these servers, and only one of them is readable from a session
on them.

**On the app server, `ufw`.** Active since 3 November 2026 (section 25): incoming denied by
default, 22, 80 and 443 allowed from anywhere, outgoing allowed. `ufw status verbose` reads it,
and the API itself listens on `127.0.0.1:8000`, so nothing but nginx reaches it. SSH there takes
keys only (`/etc/ssh/sshd_config.d/10-literev-keys-only.conf`).

**In front of both, the Hetzner cloud firewall.** The owner set rules in the Hetzner console on
29 December 2026, so that SSH on `literev-db-01` is no longer offered to the whole Internet;
before that, robots tried the `postgres` account several times a day. The rules live in the
console, on the server's Firewalls tab: **nothing on the servers can read them**, neither `ufw`,
which only sees its own, nor a port scan from the app server, which comes in on the private
network and is let through by design.

What a session can check, and what it means:

- From the app server, the database answers on its private address, port 5432 and port 22. This
  says the private network is open between the two, as the application needs; it says nothing
  about the public one.
- The public side is checked from outside, from a machine that is neither server:
  `nc -z -w5 <public address of literev-db-01> 22` must time out, and the same on the app
  server's address must answer, since the deploy logs in over SSH from GitHub Actions.
- A rule that would close port 22 on the APP server would break every deploy (step "Deploy via
  SSH" of `deploy.yml`) and the server command: leave it open there, and keep the protection on
  the keys (`DEPLOY_HOST_KEY`, section 24).

To undo, remove the firewall from the server in the console; the server's own `ufw` is unchanged
by any of this.
