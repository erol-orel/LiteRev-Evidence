# Plan, part 2: phases 2 and 3 (the pages and the interface)

Same conventions as part 1.

## Phase 2: week 3, the hot routes and the memory

### WP-14. The three calls behind every page open
- Closes: A0-03 and A4-12 (filters-options), A0-04 and A4-18 (the scenario list), the list's unneeded fields, A0-05 and A4-23 (embedding-status), the
  distributions part of A4-20, A3-25 (settings `SELECT *`), A3-27 (dormant formula twice).
- Changes: a `GET /corpus/year-bounds` route doing `SELECT MIN(year), MAX(year)` over the
  valid range, backed by `CREATE INDEX IF NOT EXISTS ix_litdoc_year ON literature_document
  (year)` in `_ensure_performance_indexes` and a ten-minute in-process cache;
  `getFilterOptions` becomes `getYearBounds`, the six unused fields leave the type and the
  mapper, and `/filters-options` is deleted (its one caller is `App.tsx:2279`); the list
  route uses the stored `article_count`, computes included and excluded from
  `article_scenarios` alone, fetches actions and model summaries in two set-based queries,
  runs under `engine.connect()`, and stops sending `description`, `combined_query`,
  `recommended_actions`, `living_evidence_note` and the fields the card does not show (the client composes the
  display text from `query`, `sub_queries` and `combinator`, which it already receives);
  the embedding status replaces its correlated `NOT EXISTS` by a join on the distinct
  full-text document ids, restricts the full-text subquery to the scenario, drops the
  exclusion that contradicts the worker, gets `CREATE INDEX IF NOT EXISTS ix_doc_chunk_doc_type
  ON document_chunk (document_id, chunk_type)`, is loaded only when its panel is visible
  and polled every 15 s while something is pending; the corpus route skips `scenario_counts`
  and the two distributions when `offset > 0` (or serves them from a one-minute cache);
  `GET /settings` selects the scalar columns and `jsonb_typeof(col) IS NOT NULL` flags;
  one `rerank_threshold_view` in `scenario_store` for both GET and PATCH.
- Done when: on production, `/corpus/year-bounds` answers under 100 ms, `/user-scenarios`
  under 500 ms and under 60 KB, `/embedding-status` under 1 s on the 8k scenario; the home
  page reaches network idle under 3 s and the scenario page under 5 s (walk script).
- Pin: an integration test on the bounds route (one query); the extended
  `tests/test_scenario_list_payload.py` with a per-row budget and "query text once per row";
  a statement-count test on the list (constant whatever the number of scenarios); a shape
  test on the embedding status SQL.
- Effort: L (a day and a half).

### WP-15. Compression, headers, proxy settings
- Closes: A0-07, A0-08, (confirm the proxy headers), A4-10 and (CORS list).
- Changes: `app.add_middleware(GZipMiddleware, minimum_size=1024)` in `api/core.py`; a
  second nginx snippet written by `deploy.sh` beside the existing upload-size one
  (`gzip on`, the JavaScript, CSS, JSON and SVG types, `gzip_vary on`, `server_tokens off`,
  `Strict-Transport-Security`, `X-Content-Type-Options`, `X-Frame-Options`,
  `Referrer-Policy`, and `frame-ancestors 'self'` once the inline scripts are listed), or
  pre-compressed assets from Vite with `gzip_static on`; a small API middleware adding the
  same four headers so they hold without nginx; on the server, confirm with
  `grep -r "X-Forwarded-For\|proxy_pass" /etc/nginx/sites-enabled/` and the bind address
  of uvicorn, record the directives in `docs/INFRASTRUCTURE.md`, and add
  `--forwarded-allow-ips 127.0.0.1` to the unit; the CORS list reduced to `FRONTEND_URL`
  with the local origins behind a development flag.
- Done when: `curl -sI -H 'Accept-Encoding: gzip'` on `/api/user-scenarios` and on the main
  asset shows `content-encoding: gzip`; `curl -sI /` shows the four headers and no server
  version; the walk reports home at or under 400 KB transferred.
- Pin: a TestClient test sending `Accept-Encoding: gzip` to a route whose body exceeds
  1 KB; a TestClient test on the four API headers; a CORS preflight test for the removed
  origin.
- Effort: S to M.
- As done: the setting the unit's flag carries is pinned by `deploy.sh` itself, as the drop-in
  `literev-api.service.d/zz-literev-forwarded.conf` (`Environment=FORWARDED_ALLOW_IPS=127.0.0.1`,
  the variable uvicorn reads when the flag is absent), written only when it differs and followed by
  `systemctl daemon-reload` before the restart; every deploy then reads the nginx proxy
  directives, the bind address and that value into its log. One server action is left after
  the merge: copy those lines from the first deploy's log into `docs/INFRASTRUCTURE.md`,
  "Relevé", since the directives can only be read on the server.

### WP-16. The dashboard and the library-wide routes
- Closes: A0-06, A4-14, A4-17, A7-22, A7-21, A4-16, A7-24, A0-13, the Stats part of A9-25.
- Changes: `sample_fulltext` reduced to 20 rows or removed (no screen reads it); the
  correlated `EXISTS` of the named heatmap replaced by a join on the pre-aggregated
  full-text ids; `/corpus/stats/by-year` folded into `/named` (one caller each, both in
  `App.tsx`); the same duplicate filter on the year series as on the matrices; the four
  dashboard payloads cached in process for ten minutes (or written to a small table by the
  background worker after each populate); `/gesica/stats`, `/geoai4ei/stats`,
  `/documents/{id}/scenarios`, the root GESICA alias and `/gesica/deduplication/status`
  deleted with their client functions (no caller in the repository; keep the dedup status
  only if its column is created at startup); the `pico` versus `pico-bulk` and `clustering`
  versus `clustering/status` aliases reduced to one route each after a 307 release; the
  Stats tab keeps its payloads in state for a minute between activations.
- Done when: on production `/corpus/fulltext-stats` under 1 MB and under 2 s,
  `/corpus/stats/by-year/named` under 2 s on a warm cache, `/corpus/stats` under 1 s; the
  deleted routes answer 404 and `main.app.routes` no longer lists them.
- Pin: a response-size test on `fulltext-stats`; the heatmap builder tested once; a
  route-table test for the deletions.
- As done: the three payloads are kept in memory ten minutes (`DashboardCache`,
  `api/corpus.py`); an expired one is served ten minutes more while one background read
  replaces it, and the corpus maintenance and the forced indexing drop them. The heatmap and
  the scenario-by-year matrix are read in one pass, the full text held read on the stored
  flag of each article (`has_fulltext_chunk_sql`, the column Cost PR C keeps by triggers,
  the legacy `full_text` chunks included), with no join to the chunks. The status
  route became `GET .../clustering?poll=true`, a read that never starts a computation, and
  `/pico`, `/screening` (the same bytes as `/screening-progress`, under the same A0-13) and
  `/clustering/status` answer 307 with a relative `Location` for this release. The release
  after deletes them: `REDIRECTED_ALIASES` in `api/gesica_routes.py`.
- Effort: M (a day).

### WP-17. Indexes, and every table and column created at startup
- Closes: A4-04, A4-06, A7-29, A4-01, A7-47, A7-31, A7-32, A1-25, A6-29, A5-32, A3-08,
  A4-08, A4-07, the index part of A2-06.
- Changes: in `_ensure_performance_indexes`, the three partial indexes the workers need
  (`document_chunk (chunk_type, id) WHERE embedding IS NULL`, the abstract-backfill and the
  PICO-pending predicates), `literature_document (scenario_type) WHERE scenario_type IS NOT
  NULL` (or the legacy branch of the alerts union dropped), an expression index on
  `lower(external_id)`; drop `ix_article_scenarios_scenario` and `ix_litdoc_is_duplicate`;
  guard the boot-time `title_norm` UPDATE with an existence check; the three column blocks
  routed through `_exec_ddl_isolated`; the tables and columns created by `pipeline.py`,
  `alerts.py`, `questions.py`, `codebook.py`, `geography.py`, `situation_reports.py`,
  `extraction.py`, the predictive modules and `relevance.py` (`scenario_score_pass`, the
  score columns) moved into `schema_boot`'s startup DDL, with the per-request and per-call
  ensures deleted; the startup moved from `on_event` to a lifespan; the free Europe PMC
  backfill no longer gated on the OpenAI key.
- Done when: `EXPLAIN (ANALYZE, BUFFERS)` on the three worker selectors and on the live
  library check uses the new indexes; `log_statement=ddl` shows no DDL on a GET; a fresh
  database boots with every table the requests read.
- Pin: `tests/test_fresh_db_bootstrap.py` extended to the moved tables; `tests/test_pure.py`
  for the isolated DDL failure path; a statement-count test on a fallback batch.
- Effort: M to L (a day).

### WP-18. The heavy per-scenario reads
- Closes: A7-36, A7-05, A3-28, A6-08, A6-23, A6-24, A5-18, A5-22, A5-17, A5-19, A5-20,
  A5-21, A3-23, A7-35, A2-14, A2-15, A7-17.
- Changes: the report reads `cached_evidence_brief` first and the concept matrix once; the
  assistant caches `corpus_digest` and `extraction_digest` per `(scenario_id, threshold,
  corpus_moved_at)`, prefilters the vector scan with `max_dist` or retrieves by the index
  first and dedupes per document, and reads only names and summaries from the clustering
  blob; the threshold curve computed from one query returning `(score, has_param, status)`;
  the parameter candidate scan turned into a per-article flag written at ingest (or cached
  per corpus fingerprint, and the route listed as expensive); the register's thirteen
  gated scans collapsed into one CTE; an `EXISTS` helper and a `limit` argument on
  `_get_above_threshold_articles`; the brief loader passed into `with_resolved_references`;
  `available_types` split from the pair query; the concept to-do selected with
  `concepts_annotatable_sql` and the reset done as one UPDATE; the knowledge graph joins
  `title_abstract` chunks only and reads vectors through the adapter; review overlays
  indexed by document; quality recompute in one transaction with `executemany`; the queue
  counts taken from the rows query; `build_groups` called once; `is_ready` trusts the
  worker's flag; the stop-word query memoised; stale clustering labelled in the prompt and
  the export coverage.
- Done when: on the COVID scenario `/threshold-curve` under 1 s, `/variables-of-interest`
  under 2 s, `/epidemic-parameters/candidates` under 1 s on a warm cache, the report GET
  under 2 s with a cached portrait, and a first assistant token under 3 s (slow-request log).
- Pin: the query-count tests named per finding (fake engine pattern of
  `tests/test_full_corpus_digest.py`), plus `EXPLAIN` figures recorded in the PR.
- Effort: L (two days).

### WP-19. Memory: nothing whole in RAM
- Closes: A7-18, A5-03 with A5-23 and the server side of A9-21, A4-35, A6-15, A5-16, A0-14,
  A7-13, A7-14, A0-16, A6-28.
- Changes: the five text export formats streamed row by row over a server-side cursor and
  the workbook written in write-only mode to a spooled file, `X-Article-Count` counted
  first; `extraction_status` computed in SQL (the digest's head query plus `n_pending` and
  `n_given_up` ported from `_needs_extraction`), `_relevant_rows` kept for the job and the
  exports only, the report's unused status call removed, the panel reloading the article
  list only when the done count changed; uploads processed one file at a time with one
  `pdftotext` pass; the model export capped at 50,000 rows with a flag; the brief PDF
  capped at 50 articles with a note, in the interface language, in UTC; the knowledge
  graph and PICO payloads re-measured after compression and reformatted if still above
  1 MB; UMAP run in a subprocess that can be terminated at the timeout, or skipped above a
  measured size; documents without a vector left out of the projection and counted; the
  quantile forest's prediction vectorised with a row ceiling; `rss_mb` logged at the end of
  each populate and pipeline step, finished job records pruned after an hour, and a
  key-protected `tracemalloc` snapshot route to name the holder of the growth.
- Done when: a whole-corpus XLSX of the largest scenario leaves `rss_mb` within 200 MB of
  its starting value; `extraction_status` on a 1,000-article extraction runs under 300 ms;
  `rss_mb` stays flat over a week of normal use.
- Pin: the generator-based export tests in `tests/test_exports.py`; the SQL-versus-Python
  agreement matrix for `_needs_extraction`; a unit test that a finished job record expires.
- As built: the count and the rows of an export are read in one REPEATABLE READ snapshot
  (`exports.SnapshotRows`), so the header, the JSON `meta` and the Markdown heading
  cannot disagree with the rows, and every subset export (cluster, concepts, selection,
  subset) streams too, its bibliographic fields in the same statement. The old workbook
  writer was quadratic as well as whole (`ws[ws.max_row]` after each row: 35 s for 8,000
  rows). `extraction_status` does not reuse the digest's head query: it reports more
  (waiting for a full text, the re-reads on offer, the given up split three ways, the
  observations and dropped rows) and the digest counts some of them by other rules (its
  given up are the unread only, its `truncated` matches the string "true"), so it has its
  own statement over SQL twins of `_needs_extraction`, `_waiting_for_fulltext`, `_given_up`
  and `_upgradable`, held to the Python by an agreement matrix of 1,980 row states under
  three text limits (`tests/test_extraction_status_is_counted_in_sql.py`), the extraction
  detoasted once per row. `_relevant_rows` also stays for the variable gap and the quote
  check, which read the extractions themselves. The panel refetches its list only when the
  run's progress moved, still at most every third tick; its port to `pollJob` is WP-23's.
  An upload checks every size first, so a file over the limit still answers 413 before
  anything is added; its synchronous worst case is unchanged (no time budget across
  files). No screen links the server's brief PDF (the interface builds its own in the
  browser): the URL helper passes the language, and the PDF says its cap itself, in a note
  and in X-Brief-Articles headers. The model export's cap is said in the JSON, the headers,
  the workbook and the dashboard, and the file is read once. The knowledge graph and the
  PICO list stayed in their format: rebuilt at production's size, 4.14 MB and 1.23 MB raw
  travel as 0.37 MB and about 0.38 MB gzip (`tests/test_the_large_payloads_travel_under_a_megabyte.py`).
  UMAP got both remedies: a process of its own killed at `UMAP_TIMEOUT_S`, and not started
  above `UMAP_MAX_DOCS` (8,000), measured locally at 12 s plus 5.5 s per thousand articles;
  the API no longer warms UMAP, which held 220 MB from startup (445 MB resident after the
  warm-up, 224 MB without). Articles without a vector are left out and counted when most
  articles have one; when fewer than half do, the map is drawn from TF-IDF for all, rather
  than from a minority. The quantile forest's ceiling is twofold: chunks of at most 500,000
  weights inside `predict`, and 10,000 rows per prediction request. Sixteen job registries
  expire their finished records (`core.register_job_registry`), swept from the request path;
  the tracemalloc route is `/admin/memory/tracemalloc`, behind the admin key. Measured
  locally: a whole-corpus XLSX of 41,000 synthetic articles left the process 27 MB above
  its start (33 MB peak; the CSV +7 MB, the JSON +6 MB, against +518 and +500 MB peak
  before); `extraction_status` on 1,000 extracted articles of 16 KB, 29 ms median (153 ms
  before). The week-long `rss_mb` reading needs production.
- Effort: L (two to three days).

### WP-20. The learned ranking retrain
- Closes: A3-20, A3-23 (with WP-18).
- Changes: embeddings read as `real[]` (or parsed with `np.fromstring` into float32), the
  matrix built directly, abstracts loaded only on the TF-IDF branch, embeddings read only
  after the representation is chosen, `schedule_retrain` debounced to once per 30 s per
  scenario and skipped when the labelled count is unchanged, the matrix cached per scenario
  and invalidated by `corpus_moved_at`.
- Done when: a retrain on a 17k-article scenario completes in under 3 s and moves under
  50 MB over the connection; the synchronous retrain endpoint answers within the proxy
  timeout on the largest review.
- Pin: a recording connection asserting no embedding query when TF-IDF is chosen; a parser
  equality test against `parse_vector` within 1e-6; a debounce test.
- As built: the vectors are read in binary on the driver's cursor (four bytes a value; a
  text column, as in CI, hands its literal to `np.fromstring`), and the matrix is kept by
  the (document, chunk, `xmin`) of its rows rather than by `corpus_moved_at`, which since
  WP-13 moves when an article crosses the gate (most exclusions) and not when one arrives
  below it or a vector is rewritten in place; a changed row is read alone. The TF-IDF
  matrix is kept the same way, by its texts. The skip compares everything the model reads
  and the scores in place, not only the labelled count. Pins in
  `tests/test_the_learned_ranking_retrains_fast.py`.
- Effort: M (half a day to a day).

## Phase 3: week 4, the interface

### WP-21. Every action answers, destructive ones ask first
- Closes: A9-10, A8-14, A8-30, A8-32, A8-39, A8-41, A9-03, A9-04, A9-19, A8-37, A9-11,
  A9-02, A9-12, A9-28.
- Changes: one `fail(r)` helper in `api.ts` so every call surfaces the API's own reason or
  `httpMessage(status)`, never a raw body; a `useAction` hook keeping `{busy, error}` for
  every write, with the error rendered next to the button; confirmation with the scenario
  name and article count before a delete of a scenario or a folder; `alert()` replaced by
  inline notices; the clipboard button shows "Copied"; separate error states for the rerun
  note and the SEIR export; the pipeline button awaits its promise; the replay runs through
  state instead of a DOM click; the list error names the failed call; the paid buttons
  hidden or disabled without the key and the full rescoring asks once more; the search page
  tells a key-less visitor up front and disables the Search button; `handleSearch` guarded
  against re-entry on Enter; the decorative relevance tags on the search page removed or
  wired to `screenArticle`.
- Done when: a mocked 401 on `screenArticle` renders an error in the row; clicking the
  delete glyph with `confirm` mocked false calls nothing; two Enters within a pending
  `createUserScenario` produce one call; a proxy HTML error body never reaches the screen.
- Pin: the render tests named per finding; `api.test.ts` extended to the upload calls with
  an HTML body.
- Effort: M to L (a day).

### WP-22. State that follows the data
- Closes: A9-01, A8-01, A8-02, A8-03, A8-04, A8-17, A8-18, A8-21, A8-24, A8-05, A9-06,
  A9-07, A8-38.
- Changes: the detail page clears `?scenario=` when it unmounts (or `App` owns both URL
  parameters); the article row derives its badge from the prop; the "none validated"
  subtitle reads the counts; the threshold panel keeps Apply disabled until the settings
  are loaded and shows a failed read; the live threshold reset on sub-tab change and the
  first corpus read honouring the prop; errors reset at the start of each loader in the
  similarity graph and the evidences section; the legend refetched on language change; the
  screening callback wired to the counts refresh; "Recompute" passes `force_refresh=true`
  with the key and is gated on it; `document.documentElement.lang` set on mount; a default
  30 s `AbortSignal.timeout` in `safeFetch` (streaming passes its own); the `alive` guard on
  the six loaders that lack it.
- Done when: open a scenario, click the Search tab, reload: the Search tab shows; render a
  row as pending then as included: the badge changes; mock a rejected settings read: Apply
  is disabled and an error shows; reject once then resolve the graph fetch: the SVG renders.
- Pin: the component tests named per finding (vitest plus testing-library), one Playwright
  step for the URL round trip.
- Effort: M (a day).

### WP-23. Polling discipline
- Closes: A9-26, A8-10, A8-23, A8-40, A9-24, the activity part of A9-25, the client side of
  A9-21, A8-22, A9-08, the label part of A8-09, A8-43.
- Changes: the pipeline poller, the rerank wait, the readiness rebuild loop and the
  extraction loop ported to `pollJob`; the corpus refresh during a rerank replaced by a
  light status poll that re-reads the list only when the reranked count changed; the
  assistant's embedding poll through `pollJob` with its slow-down and a "still building"
  note on `lost`; the page-level counts poll capped; the corpus re-read during a build
  conditioned on `ingested` changing; the activity loop paused while the tab is hidden; the
  threshold curve loaded once per toggle; the scoring question asked on blur or at launch,
  with the previous request aborted and no call without the key; the Strategy button
  labelled "Reload"; the PICO list filtered and sorted under `useMemo`, with server-side
  search and sort for the whole-corpus scope.
- Done when: during a scoring run, the network tab shows one status request per 3 s and no
  repeated corpus downloads; a hidden tab issues no `/activity` request; typing a
  300-character strategy produces one scoring-question request.
- Pin: `poll.ts` callers asserted to use `pollJob` (mock it); fake-timer tests on the
  debounce and the visibility pause.
- Effort: M (a day).

### WP-24. Accessibility and phone width
- Closes: A0-10, A8-16, A9-15, A8-35, A9-14.
- Changes: `aria-label` from the locale files on every icon-only button; `<label>` or
  `aria-label` on the search inputs and the four range sliders; the clickable article
  header, drop zone and PICO rows turned into buttons or given role, tabindex and key
  handlers; `aria-pressed` on filter chips and `role="tablist"`, `role="tab"`,
  `aria-selected` on both tab bars; a shared `useEscape` hook and `role="dialog"` for the
  two dialogs; `flex-wrap` or horizontal scroll on the four sub-tab bars, `min-w-0` and
  `overflow-x-auto` on the tables and the header toolbar, `tabular-nums` on the source
  counts; two semantic ink tokens (`--ink-muted`, `--ink-faint`) generated by
  `gen-theme.mjs`, mapped to `text-muted` and `text-faint`, replacing `text-white/20` to
  `/45` across the components (529 occurrences, a mechanical pass then an eye pass on the
  9 px cases); `eslint-plugin-jsx-a11y` recommended rules added.
- Done when: the walk script reports 0 unnamed buttons, 0 unlabeled inputs and no
  horizontal overflow at 390 px on both pages; an axe run in the Playwright smoke test
  reports no serious violation; the contrast of every secondary label passes 4.5:1 in both
  themes.
- Pin: the vitest on the article row's accessible names; the axe step; a Python test
  forbidding `text-white/(1|2|3)\d` outside an allow-list.
- Effort: L (a day and a half).

### WP-25. Theme, language, and the Terrain tab
- Closes: A8-07, A9-13, A8-28, A9-05, A8-27, A9-18, A3-31, A7-07, A6-26, A8-31, A9-16,
  A7-38, A7-39, .
- Changes: `chartColors(useResolvedTheme())` for every white literal in the SVG charts and
  the forecast line; CSS variables for the Stats heatmap cells, the gap heat and the concept
  badges; `text-onsolid` on the ten solid buttons, `bg-white/10` instead of `bg-black/20`;
  `accent-brand-500`; every inline `lang === "fr" ?` and English-only label moved to the
  locale files (SEIR parameter table, units, pooled intervals, tooltips, the two aria
  labels); the API returning codes instead of French sentences for the kappa bands, the
  strata, the disabled message and the predictive details, translated in the locales; one
  `formatDate(iso, lang, opts)` for the fourteen date sites; the Terrain tab either behind
  a flag or with an unmistakable "illustrative data, no live feed" banner in both languages
  (decision 5), the fabricated "notification sent" sentence and the invented signals
  removed server-side, the key file no longer written by a GET, and a ten-minute cache per
  rounded coordinate on the five third-party calls.
- Done when: the light-theme screenshots of the concept map, the similarity graph, the
  forecast and the heatmap are legible; the French interface shows no English row labels
  in the SEIR table; the theme test and the locale parity test extended as described pass.
- Pin: `tests/test_the_interface_has_two_themes.py` extended to inline styles, `bg-black`
  and `rgba(255,255,255`; a grep test for `lang === "fr" ?` in the components; a render
  test for the Terrain banner.
- Effort: M to L (a day).

### WP-26. The page's rendering model
- Closes: A8-11, A8-12, A8-13, A8-15, A9-20, A9-17.
- Changes: a language change refetches without unmounting (a `refreshing` flag, no
  spinner, no scroll reset); `React.memo` on the article row with a stable `onToggle`, the
  counts poll moved into a hook consumed by the header and the review tab only; a
  per-scenario request cache with stale-while-revalidate (a small `useScenarioResource`
  or TanStack Query) and kept-alive heavy tabs; the double-blind panel keeps its queue
  mounted after a vote (optimistic removal, kappa in the background); the scenario list
  keeps its data on screen while refreshing; an `ErrorBoundary` around each tab body and
  the results list.
- Done when: in the React profiler a keystroke in the corpus search re-renders the search
  bar only; a tab round trip issues no repeated request for the spec, the connectors or the
  corpus page; a throwing Stats view leaves the tab bar visible.
- Pin: the component tests named per finding; a request-count assertion in the Playwright
  smoke test over a tab round trip.
- Effort: L (two days). This package decides the shape of the file split (WP-37).
