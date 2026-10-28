# Plan, part 1: phases 0 and 1 (the packages to do first)

Conventions. One package is one pull request on `main`, merged only when production is
idle (no populate or pipeline running), and re-measured on production after the deploy as
`04_definition_of_done.md` describes. "Closes" lists finding ids; their evidence, exact fix
and pinning test are in the appendices. Effort: S under an hour, M about half a day, L a
day or more, summed per package.

## Phase 0: this week, hours each

### WP-01. Bound the page size of the corpus routes
- Closes: A0-01 (critical), A0-02, the page-size part of A4-20.
- Changes: `limit: int = Query(200, ge=1, le=1000)` on `GET /user-scenarios/{id}/corpus`
  (`api/scenarios.py`) and on its GESICA twin (`api/gesica.py`), answering 422 above the cap. The scenario page passes `abstractChars: 600` on its list
  call (the client already supports the parameter at `frontend/src/lib/api.ts:1439`); the
  detail drawer keeps reading full abstracts through `/documents/{id}`.
- Done when: `?limit=100000` answers 422 on both routes; the default call returns at most
  200 rows; `rss_mb` in `/api/health` does not move during the call; the scenario page's
  corpus call drops from about 650 KB to about 150 KB.
- Pin: a test in the style of `tests/test_scenario_list_payload.py` for both routes; a vitest
  on the list call's URL.
- Effort: S.

### WP-02. Authorisation consistency and read-only GETs
- Private track: eleven findings on routes whose key dependency or read-only contract
  must be made consistent. Specified in the private copy; merged before it is described
  here. Effort: M (a morning).

### WP-03. A ceiling on paid work
- Private track: a process-wide limit on the paid routes, the daily token budget set and
  made to see streamed answers, bounded request bodies and fixed error codes. Specified in
  the private copy. Effort: M.

### WP-04. Keys out of responses, tracebacks and logs
- Private track: redaction applied before truncation and on every logger, the
  operations workflows no longer printing journal lines, a smaller public `/health`, and
  two escaping fixes in the frontend exports. Specified in the private copy. Effort: M.

### WP-05. Rescoring ends cleanly when the cross-encoder is off
- Closes: A3-01, A3-02, A3-17, A3-04, A1-20.
- Changes: `trigger_rerank` and `rebuild_corpus` skip `_run_cross_encoder_rerank` when the
  switch is off, and `_rerank_final_entry` treats `skipped_disabled` like `skipped_no_key`;
  the `missing_only` branch runs `_run_semantic_rerank_inline(..., missing_only=True)`; the
  readiness row points at `?missing_only=true`; the two messages read `cross_encoder_enabled()`.
- Done when: "Recalculate scores" on a small production scenario ends `done` without an
  error banner; `?missing_only=true` fills missing cosine scores only.
- Pin: the final-entry assertion in `tests/test_the_cross_encoder_is_off_and_spends_nothing.py`
  and a patched `_run_semantic_rerank_inline` asserted called with `missing_only=True`.
- Effort: S.

### WP-06. Pipelines that end, restarts that do not relaunch the world
- Closes: A1-01, A1-03, A4-05, A4-21, A1-10, A1-18, A1-19, A5-27, A6-14.
- Changes: one helper persists the end state on every exit path of the full pipeline and
  from the populate's fatal handler; `pipeline_restarts INTEGER DEFAULT 0` incremented by the
  startup relaunch, `failed` after three; `started_at` and a `heartbeat` on the populate and
  pipeline job dicts, checked with `_job_is_active`; the pipeline's ingest stage claims the
  populate slot; `populate_status IN ('done', 'unranked') AND n > 0` counts as ready;
  `job.update(...)` instead of replacement and `overall_status = "done"` written last;
  `extraction_started_at` and `extraction_finished_at` in `scenario_settings`, and a
  `scenario_model_run` row at `running`, so the panels can say "interrupted by a restart".
- Done when: a scenario whose search found nothing reads `done` after one run and is absent
  from `/activity` after a restart; a row seeded with three restarts is marked `failed` at
  startup; a populate that raised reads `error`.
- Pin: the pure pipeline tests under A1-01 and A1-03, a startup test with the seeded counter.
- Effort: M to L (a day). Touches the relaunch loop that runs at every deploy: dry-run on a
  copy of `user_scenarios` first.

## Phase 1: weeks 1 and 2

### WP-07. Paid passes that give up when they should, and only then
- Closes: A5-01, A5-02 and A1-07, A5-04, A4-03, A5-06, A5-07, A5-08, A5-10 and A1-08,
  A1-14, A2-20, A6-22, A7-15, A5-28, A5-30, A5-24.
- Changes: `is_transient_llm_error` classifies 401, 403, 404 and the three SDK classes as
  configuration failures, uncharged, and `ProviderWatch` stops on the first one;
  `ProviderWatch` around `extract_pico_batch`, `extract_metadata_batch` and
  `_fill_findings`; the cooldown read inside `_extract_pico_one`, and a short cooldown on
  any non-quota refusal; `metadata_attempts` in the startup DDL with
  `metadata_extractable_sql(doc)` read by both selections and `_scope_counts_sql`, and one
  `metadata_system_prompt` for the batch and the pipeline; a second `LLMTruncated` sets the
  attempts to the maximum; "given up" defined through `_would_need_extraction(row)` and
  split in the panel; `n_title_only` computed with `NOT extraction_possible_sql`; the
  pipeline's PICO step uses the worker's selector and writer and claims rows; the embed step
  reuses `_embed_chunks_resilient`; negative markers with the prompt version for the scoring
  question and the translation; a retry cap on the cluster relocalisation; `purpose=` on the
  two client helpers; the prompt hash taken before the condensed rule; the em-dash sentence
  added to the concept prompt.
- Done when: with a fake client raising 401, one extraction run charges no attempt and
  reports `paused`; the metadata step run twice over a row whose completion raises makes
  one call; the panel's "to do" equals what the batch takes.
- Pin: the tests named per finding in appendices A5 and A4. DDL goes through
  `_ensure_bibliographic_columns` (startup), pinned by `tests/test_fresh_db_bootstrap.py`.
- Effort: L (two days).

### WP-08. One pass per search, not two or three
- Closes: A1-05, A1-06, A3-05, A3-07, A3-11, A3-10, A4-22, A5-05, the heartbeat part of
  A6-01, A6-02, A6-09, A6-10, A6-06, A9-09.
- Changes: `_post_done_bg` skips clustering and the graph when the full pipeline follows;
  `_enrich_waits` applied to the concept annotation and the three generators (steps marked
  `skipped` with the waiting reason), and the actions and variables generators return the
  cached artefact on an unchanged fingerprint; a `progress` callback in
  `_run_semantic_rerank_inline` wired to the job heartbeat from its three callers; the
  fallback writes the embedding back to the chunk in the score's transaction, and populate
  records its pass; the query vector stored with its sha and reused; the `missing_only`
  filter pushed inside the grouped subquery; heartbeats in the brief, spec and variables
  jobs; the epidemiological extraction endpoint returns `started` with a status route; its
  per-article cache keyed by the disease key; a reused spec keeps its validation and
  translations; the actions regenerate only for the card in view.
- Done when: one search produces one clustering run and one summaries pass (log lines); a
  fallback pass with a fake client leaves embedded chunks and a second pass makes zero
  embedding calls; two full passes on an unchanged question report `changed = 0`.
- Pin: the invocation-counting pipeline test (pattern of `tests/test_pipeline_lang.py`),
  the fallback test (pattern of `tests/test_the_score_is_the_title_and_abstract.py`), a job
  test with `time` patched.
- Effort: L (two to three days).

### WP-09. The live panel says what it did and costs what it says
- Closes: A2-01, A2-03, A2-04, A2-05 and A8-06, A2-06, A2-13, A1-27, A2-16, A2-17.
- Changes: `_ncbi_get` raises after its loop and retries 5xx; the executor is managed by
  hand as the populate does; the live queries are built with the populate's helpers (clean
  boolean, year bounds, preprint exclusions, plain query for Crossref); ingestion becomes an
  explicit action on the previewed records only, never a populate; the library check uses
  indexed lookups on normalised DOIs and raw external ids; `_url_source_render` returns the
  operator cap and both the plan and the populate read it; `per_source_cap` worded per
  query part for split sources; `ESCAPE '\'` on the three LIKEs; a prompt version in the
  strategy cache key.
- Done when: a 429 from the PubMed spy makes `search_live` report `status: "error"`; a
  2 s fetcher under a 0.2 s cutoff returns promptly with `timeout`; `search_live` with new
  records does not launch a populate; the per-database query test passes for the live path
  and for the 41-to-60-operator OpenAlex case.
- Pin: the extended `tests/test_every_database_shows_its_own_query.py` and the per-finding
  tests. The panel's hint and button wording change in both locales.
- Effort: M to L (a day).

### WP-10. The populate's resume, cache and full text
- Closes: A1-02, A2-25 and A1-13, A2-26, A1-04, A1-26 and  A1-09, A1-12, A1-15,
  A5-26, A1-22, A4-32, A4-36, A4-37.
- Changes: a saved position whose pass or part is absent from the list resets to the start,
  in `_fetch_openalex` and the four `_part_resume` users; ClinicalTrials.gov uses
  `_part_resume` with the part's `q`; `_pp_fetched = _resume_fetched()`; non-PDF bodies
  accepted only as HTML or XML passing an article heuristic, `%PDF-` sniffed on octet
  streams, a 50 MB ceiling, `http(s)` only, `Retry-After` capped; `fulltext_checked_at`
  written on every attempt, used to skip recent failures and by the readiness row; links
  buffered under the lock and flushed in one statement; one transaction per embedding
  batch; `download_fulltext` returns real `errors`; the job row written on transitions or
  every 15 s; `fetch_missing_abstracts` calls `_refresh_title_abstract_chunks`, pages its
  work, stops on the first 429; the PDF abstract fallback dropped.
- Done when: the populate test with a foreign saved position queries the source and caches
  nothing empty; a two-part ClinicalTrials.gov query cut after part one reads part two on
  resume; the oversize-body test leaves no temp file; a second `download_fulltext` over the
  same failing rows fetches nothing; a filled abstract rebuilds its chunk and nulls its score.
- Pin: extensions of `tests/test_a_cut_source_resumes_where_it_stopped.py` and the unit
  tests named per finding.
- Effort: L (two days). Keep every populate test green at each step.

### WP-11. Review correctness, backend
- Closes: A4-31, A4-02, A3-21, A3-24, A4-28, A4-27, A4-29, A4-33, A4-34, A4-19, A4-26, A3-14.
- Changes: the first-word rule restricted to full decision words; the boot-time backfill
  made a one-shot migration behind a marker; `_settle_pair` factored from the decision
  endpoint and called by the change endpoint, which also retrains; audit membership recorded
  when the queue serves the article; per-round replayed sources excluded from the PRISMA
  sums; `ars.reviewer_1_status` alone; `weak_pico_sql(doc)` with a type guard; a scrubber
  on the mapping sample rows; `mark_moved=False` inside the import loops and one call
  after; `SCENARIO_CHILD_TABLES` in `scenario_store` read by the DELETE and the purge, the
  job marked cancelled and `update_step` stopping when the row is gone, dataset and
  artifact files unlinked; field lengths and the folder check; a lock-held snapshot of the
  job dict.
- Done when: the six strings of A4-31 classify as the module's contract says;
  include-include then one change gives `pending` and one conflict row; a vote on a
  suggested article leaves the audit table unchanged; a scenario deleted during its pipeline
  stops within one step and leaves no row in any child table.
- Pin: the pure and integration tests named per finding.
- Effort: L (two days).

### WP-12. The predictive half: correctness
- Closes: A6-03, A6-04, A6-05, A6-16, A6-11, A6-13, A6-17, A6-18, A6-07, A6-25, A6-26,
  A6-30, A7-33, A8-20, A8-33.
- Changes: the scorer label instead of the object in the result; `resolve_columns` before
  monitoring; the epidemic block recomputed alone on re-extraction; CFR values in (1, 100]
  read as percentages and larger ones dropped, recorded in `_meta`; the leaderboard ranked
  on the cross-validation score; the demo seed behind a flag with a tombstone, and `is_demo`
  propagated to the SEIR payload (decision 6); `jsonb_array_length` for "has a value"; the
  capability check, `name_en` and `pinball` for the templates; finiteness validation and a
  422 on the ensemble error, the key for non-default projections; `frequency` validated;
  `_alert_labels(lang)` and `_msg` on the listed details; the shadowed helper renamed;
  `jsonb_set` or `FOR UPDATE` on acceptance; one status table in the frontend; the spec
  editor keyed on the spec version.
- Done when: `json.dumps` of an extremal result succeeds; a monitor on accented headers
  returns bands; an edit then an extraction keeps features, family and version; a 2.5 CFR
  pools to 0.025; `?population=nan` answers 422; the demo payload says `is_demo`.
- Pin: the tests named per finding in appendix A6.
- Effort: L (a day and a half).

### WP-13. The readiness panel says what is true
- Closes: A3-15, A3-16, A3-18, A3-19, A5-11, A5-25, A1-21, A5-09, A5-15 and A3-03, A5-14.
- Changes: `done` expressions on the scores and fulltext rows (the latter on WP-10's stamp);
  `touched` reduced to `corpus_moved_at` and `similarity_threshold_set_at`; no OpenAI
  embeddings on the clustering rebuild path, or the row declared `ONE_PASS`; one
  `has_fulltext_chunk_sql(doc)` in `scenario_store` used by digest, outputs, enrichment,
  counts, portrait and extraction; the portrait stamp extended to PICO and chunk arrivals,
  with a refresh in the tab; the step percentages computed over the enrichment gate;
  `by_design` grouped through `design_case` with a "+N more" marker; `relevance_order_sql`
  in the queue window, the digest order, the PDF and the concept rows; the quality tier
  derived from `grade_level`, then the admin recompute run once.
- Done when: a corpus with one 10-character record and every other record scored reads
  READY; an off-gate arrival after the clustering date leaves the row READY; the brief, the
  PDF and a concept node list the same first ten articles.
- Pin: `tests/test_a_scenario_says_what_it_is_missing.py`, `tests/test_one_relevance_order.py`
  (a source scan for `ORDER BY` outside `scenario_store` mentioning `rerank_score`),
  `tests/test_full_corpus_digest.py`, `tests/test_study_design.py`.
- Effort: M (a day).
