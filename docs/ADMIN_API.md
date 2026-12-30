# LiteRev - Admin / Operations API

Operational reference for driving LiteRev directly (build corpora, run maintenance,
enrichment, scoring, digests). Frontend-only read endpoints are omitted: the API has
356 routes (one per method and path), in the modules of the `api` package
(docs/ARCHITECTURE.md, section 5), and the full list with their parameters is the OpenAPI
schema, `GET /openapi.json` with a key. Every route in the tables below exists, and its
**Auth** column matches the route's own dependency:
`tests/test_the_docs_count_what_the_code_holds.py` checks both, and the count.

## Base URL

- **On the server:** `http://localhost:8000`
- **Public:** behind nginx on `literev-app-01` (`62.238.39.50`) - use your API host.

Below, `$BASE` = the API base and `$KEY` = the admin key.

## Authentication

**Every route needs a key since 31 October 2026**, reads included: `/health` and the signed
unsubscribe link of the alert digests (`GET`/`POST /alerts/unsubscribe?token=`, whose token is
its credential) and an invitation to a review (`POST /invitations/preview`, `/invitations/accept`,
whose token is its credential too) alone answer without one. The key goes in the **`X-API-Key`** header and is one of two kinds:

- the **master key**, the running service's `WRITE_API_KEY` (compared in constant time): it
  sees and does everything, as before;
- a **user key** (`lrk_...`), issued from the admin panel (`#admin`, "Users and keys") or by
  `POST /admin/users`: it sees the shared library and the scenarios its user owns, nothing
  else. A scenario of another user, or one created before the keys (no owner), answers 404
  to it, by path, by query string (`scenario_id=`) and by request body (`scenario_refusal`
  in `api/core.py`). (The built-in scenarios of the GESICA catalogue, which every key read and
  only the master key changed, were removed on 7 November 2026, with their `/gesica` routes.)
  A route that acts on the whole server (`/admin/*`, `/llm-usage`, `/living-review/trigger`,
  `/alerts/subscriptions`, ingest, living review) answers 403. The lists and counts over
  several scenarios (the home page, the Stats tab's matrices, the folders, `/activity`) keep
  its own. Since 13 November 2026 a review also has **members**, who join by invitation
  (`/user-scenarios/{id}/invitations`): a **reviewer** reads it and does its work (screening,
  the double blind, the review of extracted data, the duplicates, the assistant), a **viewer**
  reads it as a read-only key would; the rest stays the owner's, 403 (`scenario_role`,
  `scenario_refusal`). A key made by accepting an invitation without one (`guest`) starts no
  review of its own, and asks the assistant only inside a review where it is a reviewer
  (`/ask/stream/filtered` without `scenario_id`: 403). A request without a key is not counted
  among the refused keys that put an address on 429. A **read-only** user key
  (`read_only`, the public demo tour's) is refused 403 on every request but a GET, and on a GET
  that asks a recomputation. A plain GET that would produce on a cache miss what it shows
  (the recommended actions, the variables or the cluster summaries in the other language, the
  clustering, a corpus page's scoring pass) serves what is stored to it and starts nothing
  (`may_spend`, `api/core.py`). Only the key's SHA-256 is stored (`api_users`).

In the tables below, **open** therefore means *any valid key*, and **key** means *the master
key, or a user key on its own scenario*. Without a key, or with a wrong or revoked one: `401`.

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/admin/users` | admin | the users, their key's first characters, last use, revocation, scenarios owned, reviews joined (`member_of`), and for a key made by an invitation (`guest`) who invited it |
| POST | `/admin/users` | admin | `{name, email?, read_only?}`: issues a key, returned **once**; a read-only key is refused 403 on every request but a read |
| POST | `/admin/users/{id}/revoke` | admin | the key stops working at once; the scenarios stay |
| POST | `/admin/users/{user_id}/new-key` | admin | a new key for an existing user, returned **once**; the old key stops working at once; id, scenarios, invitations and previews stay; a revoked user answers 409, an unknown one 404 (a key is kept as its hash and cannot be shown again) |
| PUT | `/admin/users/{user_id}/previews` | admin | `{previews: [...]}`: the parts of the interface this key tries before everyone (`review_steps`: the review page as seven steps, for the read-only key, since a writing user key always has them; `forecast`: the forecast workspace; `one_health`: the reviews this key creates extract with the One Health template); `[]` switches them off; an unknown preview answers 422, an unknown user 404. The master key sees every preview; `GET /access/me` names a key's previews. Nothing the key may do on the server changes |
| GET | `/admin/scenario-owners` | admin | every user scenario, its owner (null: the master key's) and its `extraction_profile` |
| PUT | `/admin/scenario-profiles/{scenario_id}` | admin | `{profile: "one_health" \| "generic"}`: how a review extracts, the One Health template or the common study card and its own grid (runbook section 22); `generic` stops an extraction in flight and deletes nothing; an unknown profile answers 422, an unknown scenario 404 |
| PUT | `/admin/scenario-owners/{scenario_id}` | admin | `{user_id \| null}`: hands a scenario to a user, or back to the master key alone; an unknown scenario or user answers 404 or 422 |

*admin* = the `X-Admin-Key` header (`ADMIN_API_KEY`), as for `/admin/monitor`.

Read the key from the **running process** - this is authoritative. Where each key lives
(the canonical env file `/etc/literev-api.env`, the GitHub environments that write into it)
and how to check one without seeing it are in docs/ops-runbook.md, section 10 ("Keys: where
each one lives"); on the server, `sudo python3 scripts/env_audit.py --live` says which file
each setting comes from, by fingerprint only.

```bash
BASE=http://localhost:8000
PID=$(systemctl show -p MainPID --value literev-api)
KEY=$(tr '\0' '\n' < /proc/$PID/environ | sed -n 's/^WRITE_API_KEY=//p')   # as root
[ -n "$KEY" ] && echo "key loaded (${#KEY} chars)"   # never echo the value itself into logs
auth=(-H "X-API-Key: $KEY")                          # used by the examples below
```

- `401 An access key is required` - missing, wrong or revoked key, refused by the access gate before any
  route (`api/core.py`, `access_refusal`); with the gate off (`ACCESS_GATE=0`), a write route answers
  `401 Invalid API key`. `WRITE_API_KEY` unset: the API does not start at all (`RuntimeError` at import,
  in `journalctl -u literev-api`), systemd restarts it in a loop and nginx answers `502` to everything.

---

## Health & diagnostics

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/health` | open; detail with key | the pulse to anyone (one answer kept 2 s, so a burst costs one database round trip): `status`, `database`, `schema` (ok, missing tables, count of dropped DDL) and the boolean-search engine; with the key, also `process`, `rate_limit`, `models`, `llm_requests`, `config` and the text of the dropped DDL |
| GET | `/sources/health?query=cardiac%20arrest&timeout=12` | key | per-source live probe (status, latency, count; `timeout` 1 to 30 s) - diagnose slow/broken sources. Seven outbound requests per call, two under the server's keys, hence the key |
| GET | `/search/limits` | open | the per-source caps this server applies (standard, exhaustive, relevance-ranked passes), as the search screen states them |
| GET | `/corpus/stats` | open | global corpus counts |
| GET | `/corpus/fulltext-stats` | open | full-text vs abstract-only breakdown |
| GET | `/enrichment/status` | open | PICO / metadata / full-text backfill progress |
| GET | `/library/overview` | open | the master key's only (`access_refusal`, as the other library-wide reads): the owner's Library page: the relevant papers of every review, each counted once, with their reading cards (done, to do, unreadable) and full texts (held, none in open access, never looked for, to try again); each review where something waits, and whether its threshold was chosen; the library's records, those in no review, the links to a review that no longer exists, the chunks waiting for their embedding; the background full-text pass (its last pass since the start, its pace). Kept 10 minutes in memory |

```bash
curl -s "${auth[@]}" "$BASE/sources/health" | jq .
```

---

## Build a corpus

The corpus of a scenario = the boolean query over (local library ∪ live sources). Every search
is exhaustive: each database returns every record it matches, up to the larger of
`EXHAUSTIVE_MAX_PER_SOURCE` (20000) and `LIVE_MAX_PER_SOURCE` per database (Crossref, which only
ranks keywords, keeps its `RANKED_PASS_MAX` most relevant), within the larger of
`EXHAUSTIVE_FEDERATION_BUDGET` (2700 s) and `POPULATE_FEDERATION_BUDGET`. `GET /search/limits`
returns these caps and the budget. This is the full federation: every database of
`api.search.FEDERATION_SOURCES` (their limits: docs/SOURCE_LIMITS.md).

| Method | Path | Auth | Key params |
|--------|------|------|-----------|
| POST | `/user-scenarios/{id}/populate` | ✅ | `max_results` (default `LIVE_MAX_PER_SOURCE`), `include_live` (default true), `exclude_preprints`, `include_library` (the matching articles LiteRev already holds join a review too; off by default), `europepmc_full_text` (Europe PMC reads the full texts, not titles and abstracts alone; off by default). The search is always exhaustive; an `exhaustive` parameter from an older caller is ignored |
| GET | `/user-scenarios/{id}/populate/status` | open | `{status, phase, ingested, sources, rerank_status}` - poll until `status=done` |
| POST | `/user-scenarios/{id}/articles/upload` | ✅ | multipart `files` (up to 50, 30 MB each): PDFs (text read with pdftotext, title/abstract/DOI guessed from the first pages and completed from Crossref when a DOI is found, full text kept), or reference files (RIS, BibTeX, PubMed nbib, CSV/TSV, Excel .xlsx with title, abstract, DOI, PMID, year columns; an .xlsx larger than 200 MB once unzipped, or one declaring an XML entity, is refused before it is read, `check_office_archive`). Each record joins the library (one row per work), the corpus, and `scenario_additions`, so a later search keeps it; `?include=true` marks it as included by hand. A record that matches a library row another scenario links writes nothing on it (no abstract, no full text; `shared_text_kept` in the report), and a new row takes an `upload:` id, never a `pmid:` one. The cosine scoring of the new links starts at once. Returns a per-file and per-article report (`api/additions.py`) |
| GET | `/user-scenarios/{id}/search-history` | open | every search of the review, newest first: date, who, kind (`search`, `weekly`, `library`), and for each database its outcome, its records and the exact texts it received (`text_kept` false: a search made before they were kept); the files imported with their declared source; how many duplicates were removed and put back |
| GET | `/user-scenarios/{id}/search-history/export?format=docx\|md&lang=en\|fr` | open | the search report of a methods section, in the order of PRISMA-S |
| GET | `/user-scenarios/{id}/duplicates-removed` | open | `limit`, `offset`: each record removed as a duplicate, the one kept and the rule (`doi`, `pmid`, `version`, `title`). A record joined at ingestion to one the library held is not listed |
| GET | `/user-scenarios/{id}/duplicates-removed/export` | open | the whole list as CSV |
| POST | `/user-scenarios/{id}/duplicates-removed/{document_id}/undo` | ✅ | not a duplicate: the record comes back, and no later search joins the pair again |
| PATCH | `/user-scenarios/{id}/imports/{import_id}` | ✅ | JSON `{origin, name, platform, searched_on, strategy}`: where an imported file comes from (`origin`: `database`, `other`, or null to take the declaration back). A declared import counts in the PRISMA identification |
| GET | `/user-scenarios/{id}/notices` | open | every article the review keeps that was retracted (`retracted`), is under an expression of concern (`concern`) or was corrected (`corrected`), the most serious first, with the DOI and the date of the notice; `checked_at`, the last copy of Crossref's list (`api/notices.py`). The corpus, the queues, the brief's references and the pooled studies carry the same `notice` |
| GET | `/user-scenarios/{id}/articles/{article_id}/fulltext` | open | what is held of a record's full text and its source, or why none is (`outcome`, `refused_reason`, `checked_at`); `shared` when another review holds the article; `can_supply`, `can_replace` (`api/fulltext_supply.py`) |
| POST | `/user-scenarios/{id}/articles/{article_id}/fulltext` | ✅ | multipart, `file` (a PDF, 30 MB) or `url` (public addresses only), one of the two; `replace` and `confirmed` (default false). The owner and the reviewers. Answers `stored`, or `to_confirm` with nothing stored when the text does not read as this article. 409 when a text is held and `replace` is not asked, or when another review reads the text held; 422 when no text can be read (a scan, a page behind a sign-in) |
| GET | `/user-scenarios/{id}/articles/added` | open | the papers added by hand to this scenario, with the file each came from (`live search panel` for a record added from the live search) and its screening status |
| POST | `/user-scenarios/{id}/decisions/preview` | ✅ | multipart `file` (a screening export: CSV, Excel, or a reference file), optional `mapping` form field `{field: column}`: what importing its decisions WOULD do, record by record. Writes nothing. An unrecognised header comes back with `unreadable`, the column names, and a `suggested_mapping` a model proposed from the header (it maps columns, it never decides) |
| POST | `/user-scenarios/{id}/decisions/import` | ✅ | applies them: each matched article gets the file's decision and reason, matched by DOI, then PMID, then normalised title. `?overwrite=true` lets the file win over a decision made here (otherwise a difference is reported as a conflict and left alone); `?add_missing=false` stops adding the inclusions this corpus does not hold. Records the import and schedules the learned ranking (`api/review_import.py`) |
| GET | `/user-scenarios/{id}/decisions/imports` | open | the imports this scenario has had, newest first, each with its report and whether it was undone |
| POST | `/user-scenarios/{id}/decisions/undo` | ✅ | puts back what the last import changed (or `?import_id=`): every article still carrying what the import wrote returns to the status, reason and notes it carried before; one decided again since keeps that decision (`kept`); 409 while a later import still stands |
| POST | `/scenarios/{id}/rebuild-corpus` | ✅ | re-run boolean membership on the existing library (no live fetch) |
| POST | `/user-scenarios/{id}/pipeline` | ✅ | `max_results` (default `LIVE_MAX_PER_SOURCE`) - full pipeline (populate → embed → scores → full text → PICO → metadata → views). Full text, PICO and metadata cover the relevant articles (`PIPELINE_ENRICH_SCOPE`, default `relevant`; `all` for the whole scenario) and wait until a person has chosen the threshold: the status then carries `waiting_threshold: true` |
| GET | `/user-scenarios/{id}/pipeline/status` | open | pipeline phase/progress |

```bash
# Build the full corpus, then watch it fill live:
curl -s "${auth[@]}" -X POST "$BASE/user-scenarios/usr-XXXX/populate?max_results=2000&include_live=true"
watch -n3 "curl -s -H 'X-API-Key: $KEY' $BASE/user-scenarios/usr-XXXX/populate/status | jq '{status,phase,ingested,sources}'"
```

---

## Corpus maintenance

| Method | Path | Auth | Key params |
|--------|------|------|-----------|
| POST | `/admin/corpus-maintenance` | ✅ | optional JSON body; idempotent + reversible: purge duplicates, normalize legacy chunks |
| POST | `/admin/embed-pending?limit=200` | ✅ | embed chunks still missing vectors (`limit` per call) |
| POST | `/admin/recompute-quality-scores?limit=5000&only_missing=true` | ✅ | recompute per-doc quality scores; `&scenario_id=<id>` holds it to one scenario's articles |

```bash
curl -s "${auth[@]}" -X POST "$BASE/admin/corpus-maintenance"
curl -s "${auth[@]}" -X POST "$BASE/admin/embed-pending?limit=500"
```

---

## Enrichment (batch)

Each accepts `?scenario_id=<id>` (omit = whole library) and `?limit=<n>`.

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| POST | `/fulltext/fetch?scenario_id=…&scope=…&limit=…&retry_recent=…` (scope `relevant` or `all`) | ✅ | download the open-access full text (PMC, Europe PMC, Unpaywall, bioRxiv/medRxiv, Semantic Scholar, OpenAlex, CORE) of the articles that have none, with the pipeline's own code; an article that gains a text is read again by the next extraction. Every attempt is dated (`fulltext_checked_at`), text found or not, errors included, and an article checked within `FULLTEXT_RECHECK_AFTER_S` (7 days) is left out of the batch's selection, before its limit, and out of the panel's `todo` (`retry_recent=true` asks it again); `errors` counts the downloads a service, or the host of a known open-access copy, did not answer (no answer, 429, 5xx) or the server failed, as opposed to `not_available`, and an error comes back sooner, after `FULLTEXT_ERROR_RETRY_S` (6 hours) |
| POST | `/pico/extract?scenario_id=…&limit=…` | ✅ | LLM PICO extraction; a new PICO carries its study card |
| GET | `/user-scenarios/{id}/study-card` | open | the review's study card (countries, regions, years of data collection, sample sizes per unit) counted over ALL its relevant articles, how many carry theirs, and the request it keeps; never starts the pass (runbook section 35) |
| POST | `/user-scenarios/{id}/study-card/run?max_articles=…` | ✅ owner | reads, in the background, the card of every relevant article whose PICO came before the card (one call each, at Flex); without a cap the request is kept and resumes by itself after a restart, the ceiling or an outage |
| POST | `/metadata/extract?scenario_id=…&limit=…` | ✅ | LLM metadata extraction; fills the design, sample size and quality score columns, as the pipeline step does |

```bash
curl -s "${auth[@]}" -X POST "$BASE/fulltext/fetch?scenario_id=usr-XXXX&limit=1000"
```

---

## Scoring

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| POST | `/scenarios/{id}/rerank` | ✅ | the Cohere cross-encoder rerank of the relevant subset, **off by default**: with `COHERE_RERANK_ENABLED` unset it spends nothing and says `skipped_disabled` (docs/ops-runbook.md, section 16) |
| GET | `/scenarios/{id}/rerank/status` | open | the rerank job, the coverage counted in the database (`scorable`, `missing`, `disabled`, `unscorable`) and the articles still waiting for a similarity score |
| GET | `/user-scenarios/{id}/learned-ranking` | open | the model trained on this scenario's own screening decisions (`api/learning.py`): decisions counted, representation, cross-validated AUC, an estimate of how many relevant articles are left among the undecided (`expected_relevant_left`: the scores, fitted with balanced class weights, corrected back to the decisions' rate of inclusion and summed), and the below-threshold articles it would include |
| POST | `/user-scenarios/{id}/learned-ranking/retrain` | ✅ | train now and score every article (`learned_score`); every decision endpoint already does it in the background, this is for decisions made before the feature existed or imported |

---

## Living review & alerts

| Method | Path | Auth | Key params |
|--------|------|------|-----------|
| GET | `/living-review/status` | open | last report, and `run`: running · done · error · interrupted; `schedule`: the hour the API's worker runs it every day |
| GET | `/user-scenarios/{id}/living-review/status?lang=` | open | one scenario's daily watch, as its Alerts tab shows it: `covered` (or `reason`: `no_owner`, `no_query`), the schedule (hour in Geneva, window in days, `full_search_day` of the weekly full search), `living_watch` (the owner's switch), `email_subscribed` (an address keeps it in, never served), `last_full_search_at`, `full_search_due`, `last_run` (start, end, `new_papers`, `linked`, `error`, `triggered_by`), `next_run_at`, the runs before, and the alert digests' last run |
| POST | `/living-review/run?scenario_id=all&dry_run=false` | ✅ | run living review by hand (detached; `all`, the default: every scenario the watch reads, a query and an address subscribed or the owner's switch; `days` optional, otherwise the watch's 30 days); recorded in `scheduled_job_run`, never locked |
| POST | `/living-review/trigger?scenario_id=&dry_run=true` | ✅ | the scenario page's living review (its Alerts tab): lists what a run would fetch (`dry_run=true`) or launches it, for one scenario or, without `scenario_id`, for every scenario the watch reads |
| PUT | `/user-scenarios/{id}/living-watch?lang=` | ✅ | the owner's switch "Watch this review every day": body `{enabled}`, puts the review in the living review without an e-mail address (`user_scenarios.living_watch`); the owner's only, 403 for a reviewer or a viewer; answers the watch's status |
| POST | `/alerts/run-digests?dry_run=false` | ✅ | send all due email digests, once a day: a call that is not a dry run takes the day's lock that the API's worker also takes (07:10 in Geneva), and answers `already_ran_today` after it; `force=true` sends the due ones again |
| POST | `/alerts/send-digest` | ✅ | send one subscription's digest |
| POST | `/user-scenarios/{id}/versions` | ✅ | the owner freezes the review as it is now: date, who, the PRISMA card's answer, the included and relevant ids, the written brief, the threshold; body `{label?}`; never rewritten (`api/review_versions.py`) |
| GET | `/user-scenarios/{id}/versions` | ✅ | the frozen versions, newest first: date, who, label, threshold, how many included and relevant, whether a brief was kept |
| GET | `/user-scenarios/{id}/versions/{version_id}` | ✅ | one frozen version whole: `prisma`, `included_ids`, `relevant_ids`, `brief` |
| GET | `/user-scenarios/{id}/versions/{version_id}/prisma-update` | ✅ | the PRISMA 2020 flow of the update since that version: `previous`, `new_records`, `included`, and the diagram's boxes (`flow`, in `lang`). 409 for a version frozen before its studies were kept, when they cannot be told |
| GET | `/user-scenarios/{id}/versions/{version_id}/prisma-update/export` | open | the same diagram as a file: `format` `svg`, `png` or `docx`, `lang` |
| GET | `/alerts/subscriptions?email=` | ✅ | an address's active subscriptions, on the scenarios the key sees (the master key: all; a user key is refused it, 403) |
| DELETE | `/alerts/unsubscribe?email=&scenario_id=` | ✅ | stop one address's alerts on one scenario (the scenario's Alerts tab); the review's owner only, 403 for a reviewer or a viewer |
| GET | `/alerts/unsubscribe?token=` | open (signed token) | the digest's unsubscribe link: a page (or JSON) that asks; 400 for a token that does not verify, 404 without `ALERT_UNSUBSCRIBE_SECRET` |
| POST | `/alerts/unsubscribe?token=` | open (signed token) | the unsubscription itself: the page's button, or a mail client's one-click POST (WP-33) |

---

## Scenario management

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/user-scenarios` | open | list |
| GET | `/costs/per-call` | open | the price of one call of each paid action on the models in force (`extraction`, `brief`, `cluster_summary`...): `usd`, `basis` (`measured`, the average over 30 days of at least 20 calls on that model, or `typical`), `calls_measured`, `model`, `flex` (a pass over the articles sent at OpenAI's Flex tier: its `<model>@flex` calls are counted, and it is priced at the Flex rate); no model call, kept 10 minutes. The interface shows calls times this beside each paid button |
| GET | `/access/me` | open | what the key in hand may do: `role` (`master`, `user` or `read_only`), the same as `kind` (master or user) with `read_only`, the user's name; read once at start-up (`frontend/src/lib/access.ts`), the interface shows the master's actions on the whole server to the master key only and no write to a read-only key |
| GET | `/user-scenarios/by-owner?owner=<email>` | ✅ | the scenarios of one owner's address |
| POST | `/user-scenarios` | ✅ | create (body: `{name, query, mode, filters, search_strategy, sub_queries, combinator}`) |
| PATCH | `/user-scenarios/{id}` | ✅ | rename / pin / move folder (an empty name is refused 422); `eligibility`: the review's criteria (period, languages, study designs), corrected or removed with `null`, dated in the journal; the period also bounds the next search |
| POST | `/user-scenarios/{id}/duplicate?lang=` | ✅ | a copy of the scenario, the caller's own, with the same article set, scores, settings and codebook, nothing searched or paid again (body, optional: `{name, copy_decisions}`; the screening decisions, double-blind votes and extraction reviews only with `copy_decisions`; 409 while its search or pipeline runs) |
| GET | `/user-scenarios/{id}/decision-log?article_id=&limit=&before=` | open | the journal of the screening, newest first: each decision, vote, move of the threshold and seat, what it replaced, who, when, how; one record's history with `article_id`; `before` takes the `next_before` of the page before |
| GET | `/user-scenarios/{id}/evidence-brief/versions` | open | the briefs written for the review and replaced since, without their text; `/versions/{version_id}` reads one |
| POST | `/user-scenarios/{id}/double-blind/seats/{reviewer}/release` | ✅ | the owner frees the seat of a reviewer who left: the votes stay, the next code registered takes the seat. Done by itself when a member leaves or is removed |
| DELETE | `/user-scenarios/{id}` | ✅ | delete |
| GET | `/user-scenarios/{id}/members` | open | who works on the review: its owner, its members and their role (`reviewer`, `viewer`), `my_role`, and for the owner the invitations still waiting (never their token); any member reads it |
| PUT | `/user-scenarios/{id}/members/{user_id}` | ✅ | `{role}`: the owner gives a member another role (422 for a role not `reviewer` or `viewer`, 404 for someone who is not a member) |
| DELETE | `/user-scenarios/{id}/members/{user_id}` | ✅ | the owner removes a member: the review no longer exists for that key (404) |
| DELETE | `/user-scenarios/{id}/members/me` | ✅ | a member leaves the review (409 for its owner) |
| POST | `/user-scenarios/{id}/invitations` | ✅ | `{role, label?, days?}`: the owner invites for a role; the answer carries the token **once** (`lri_...`, kept as its SHA-256), valid `days` (14 by default, 60 at most), used once; 409 past 50 waiting |
| DELETE | `/user-scenarios/{id}/invitations/{invitation_id}` | ✅ | the owner withdraws an invitation not yet used |
| POST | `/invitations/preview` | open (invitation token) | `{token}`: the review's name, the role and who invited, before accepting; a used, expired or withdrawn one says only that; a wrong token is a 404 counted against the address like a wrong key |
| POST | `/invitations/accept` | open (invitation token) | `{token, name?}`: with a user key in `X-API-Key`, the review joins that key's list; without one, `name` is required and the answer carries a new key, **once**, that works only in the reviews it is invited to (`guest`); 409 for the master key and the review's owner, 410 for an invitation used, expired or withdrawn |
| POST | `/scenarios/{id}/model/monitor/run?lang=` | ✅ | compute the monitor of the scenario's active model now and store it (`model_monitor_runs`; the worker does it once a day at `MODEL_MONITOR_SCHEDULE_AT`); the model tab's read serves the latest stored one with its `computed_at` and the last 30 as `history` |
| GET | `/user-scenarios/{id}/detail` · `/user-scenarios/{id}/corpus?limit=…&offset=…` | open | detail / paginated corpus; each record carries its `eligibility` against the review's criteria, and `eligibility=period\|language\|design` lists those that fail it |
| GET | `/user-scenarios/{id}/eligibility-prescreen` | open | the eligibility pre-screen: the review's criteria, and its records still to decide (all of them, and those in the queue) counted by verdict (meets, fails, uncertain) and by check, with no model; `criteria: null` for a review created without |
| GET | `/user-scenarios/{id}/prisma/export?format=svg\|png\|docx&lang=en\|fr` | open | the PRISMA 2020 flow diagram as a file, drawn from this scenario's `/prisma` answer at the same `threshold`: SVG (each number names its field, `data-field`), PNG (matplotlib; 501 `png_unavailable` without it), Word (the picture and the table of its figures) |
| GET | `/scenarios/{id}/model/data/template?format=csv\|xlsx&lang=en\|fr` | key | the blank data template: the exact headers of the spec's `data_template`, and each column's role, type, unit and meaning (a block of `#` lines above the CSV header, which the upload reads past; a second Excel sheet) |

---

## Environment knobs (`/etc/literev-api.env`, then `systemctl restart literev-api`)

The canonical file, and where each key comes from: docs/ops-runbook.md, section 10. Every
name the code reads, with its default, is in `.env.example`.

| Var | Default | Effect |
|-----|---------|--------|
| `WRITE_API_KEY` | - | the master key (required) |
| `ADMIN_API_KEY` | - | the owner's monitor and `/admin/*` (`X-Admin-Key`), at least 32 characters |
| `LIVE_MAX_PER_SOURCE` | 2000 | floor of the per-source cap of a search (the larger of it and `EXHAUSTIVE_MAX_PER_SOURCE`), and ceiling of the ranked passes |
| `EXHAUSTIVE_MAX_PER_SOURCE` | 20000 | the per-source guard rail of a search |
| `POPULATE_FEDERATION_BUDGET` / `EXHAUSTIVE_FEDERATION_BUDGET` | 600 / 2700 | seconds the live federation runs (the larger of the two) before slow sources are cut off |
| `NCBI_API_KEY` / `SEMANTIC_SCHOLAR_API_KEY` / `CORE_API_KEY` | - | raise per-source rate limits / enable CORE |
| `OPENAI_API_KEY` | - | embeddings + LLM extraction |
| `COHERE_RERANK_ENABLED` / `COHERE_API_KEY` | off / - | the cross-encoder rerank: both are needed for it to spend anything |
| `RAG_MIN_SIMILARITY` | 0.18 | RAG passage-match floor |
| `LIVING_REVIEW_SCHEDULE_AT` / `MODEL_MONITOR_SCHEDULE_AT` / `ALERT_DIGESTS_SCHEDULE_AT` | 00:00 / 06:00 / 07:10 | the hour, in Geneva, at which the API's worker runs each daily job ("off" stops one); `SCHEDULED_JOBS_ENABLED=0` stops all three |
| `LIVING_REVIEW_SCHEDULE_DAYS` | 7 | the window, in days, of the scheduled living review |
| `LIVING_REVIEW_FULL_SEARCH_DAY` / `LIVING_REVIEW_FULL_SEARCH_WAIT_S` | sun / 10800 | the day the scheduled living review sends each review its full search instead of PubMed alone ("off": never), and how long it waits for each (ops-runbook, section 30) |

> The **Server command (manual)** GitHub Action (`Actions → Server command`) runs `diagnose`
> (in its public mode: states and counts, no journal), `migrate`, `restart`, `deploy`, or a
> custom command over SSH without shell access. Its log is public: no option prints the
> service journal; read it on the server (`docs/ops-runbook.md`, section 6).
