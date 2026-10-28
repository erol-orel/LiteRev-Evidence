# Plan, part 3: phases 4 and 5 (one rule written once, and the structural work)

Same conventions as part 1.

## Phase 4: weeks 5 and 6

### WP-27. CI gates and dependencies
- Closes: A0-11, A9-35 and A10-13 (lint not run, failing), A1-28, A2-09,  A9-34,
  A0-12 and A10-41 (floors only, no lock), A10-14 (CI installs its own package list, copied
  in a second workflow), A10-15 (deprecated action runtimes, unpinned runner image), A10-21
  (the pytest step hides skips and times nothing), A10-11 (deprecated APIs about to break
  CI), A10-42 (`python-dotenv` imported nowhere), A10-43 (`pypdf` and `poppler-utils`
  declared nowhere), A10-31 (script dependencies declared nowhere), plus the ruff classes
  counted in A0 (193 unused `noqa`, 40 UP017, 24 B904, 24 B905, 14 F401, 11 F841, 5 B008).
- Changes: the one eslint error fixed (`App.tsx:315-317`) and the rule set decided
  (`react-hooks/set-state-in-effect` and `react-refresh/only-export-components` disabled
  with a reason for the provider files if the pattern is accepted, `jsx-a11y` added), the
  144 messages fixed or disabled with a written reason; `ruff check --fix` for the
  mechanical classes, hand fixes for B904 and B905, the 19 B023 closures bound through
  defaults, `SearchStrategyIn` split into `StrategyTranslateIn` and `StrategyEditIn`;
  `"strict": true` in both tsconfig files; `pillow>=13.0.0` and `pypdf>=4` added,
  `python-dotenv` and `alembic` removed, the six predictive-only packages in
  `requirements-predictive.txt` imported lazily, `clsx` uninstalled; one
  `requirements-dev.txt` (`-r requirements.txt` plus pytest, httpx and httpx2, pyflakes,
  pillow, python-docx, pypdf, python-pptx, playwright) installed by both workflows, and a
  `constraints.txt` frozen from the server's venv passed with `-c` by CI and `deploy.sh`;
  the CI Postgres service switched to the pgvector image and `pytest -q -rs --durations=25
  --junitxml` with a step that fails on an unexpected skip reason; the startup moved to a
  lifespan (with WP-17), `httpx2` installed or starlette pinned, `pd.infer_freq` handled;
  the actions bumped to their current majors and `runs-on` pinned to an explicit Ubuntu; a
  `scripts/check_bundle.mjs` with a byte budget per chunk; then `ruff check api tests
  scripts`, `npm run lint`, `pip-audit -r requirements.txt -c constraints.txt` and the
  bundle check added to the "Build & checks" job; Dependabot security updates enabled.
- Done when: CI is green with the new steps and fails on a seeded violation of each; `pip
  freeze` is identical on CI and on the server; the skip summary lists only the agreed
  reasons; no deprecation annotation on the run.
- Pin: CI itself, plus `tests/test_requirements_are_used.py`.
- Effort: L (a day and a half).

### WP-28. Dead and stale code, backend and scripts
- Closes: A1-11, A1-23, A1-24, A2-10, A2-11, A4-13, A4-25, A6-20, A6-21, A7-23, A7-42,
  A7-45, A7-12, A7-28, A7-25, A7-40, A7-41, A7-44, A3-32, A4-30, A3-12, A3-13, A7-43,
  A7-46, A2-21 (after one probe of the Semantic Scholar bulk endpoint), A10-25 to A10-30
  (the schema generator that would degrade `schema.sql`, the two ingestion scripts aimed
  at a removed route, the eleven one-off scripts beside the maintained tools, the runtime
  audit script reading the stale env file), A10-29 (four implementations of "which
  duplicate survives", three answers: one `canonical_choice_sql()` used by the maintenance
  route and the per-scenario dedup, the two scripts archived).
- Changes: delete `POST /scenarios/{id}/full-pipeline`, `/model-status` and `/model-run`
  for user scenarios, `/model/predict`, `/model/connectors/{id}/fetch`, the change-report
  route or wire it, the four dead search helpers, the test-only connector functions, the two
  hand-written catalogue copies (2,200 lines) with their tests repointed, `ingest_pubmed.py`
  with `scripts/ingest_gesica.py`, `embed_corpus.py` and its cron line, the stale comments
  and the `if True:` conditional, the unused imports and the write-only variable, the
  compatibility shims whose other side is gone, the 503 branch and the five hand-rolled env
  parsers (`_env_float` beside `_env_int`), the `none_of` column, the unread
  `force_refresh` parameter, the second living-review launcher, the stale id list and
  comment; `GESICA_EN` moved into columns seeded once; the `reviewer` compatibility field
  dropped on both sides; `PUBLIC_BASE_URL` for the two hard-coded hosts; the probe reports
  why its cosine half is empty; the rebuild docstring states the real cost and its model
  call moves into the thread; word-boundary matching for the credibility tiers and upper
  case required for the two-letter country alternates.
- Done when: `vulture` at 80 percent reports nothing in `api/`; the route table test lists
  no deleted route; `pytest` green.
- Pin: route-table assertions and the grep guards named per finding.
- Effort: M to L (a day and a half).

### WP-29. Dead and stale code, frontend
- Closes: A9-30, A9-31, A9-32, A9-33, A8-36, A9-23, A8-42, A8-29.
- Changes: delete the `false &&` block, the GESICA signals trio and its flag, the frozen
  `mode` and `projectContext` state and types, the French-keyed cluster colours or key them
  on the real names, the eight unreachable client functions with their types, the seven
  retired request and response types, `csvEscape` and its test, `CodebookNodeIn`, the four
  unreferenced icons; `folder_id` added to `UserScenario` and the card typed with a guard
  instead of fifteen casts; the mirrored constants served by one `GET /config` (or pinned
  by a test against the Python values); `ModelRun.summary` and five other payloads typed
  and `catch (e: any)` replaced by a shared `errorMessage(e: unknown)`; `knip` or
  `ts-prune` considered for CI.
- Done when: the export-usage scan reports no unreferenced export in `api.ts`; `tsc -b`
  green under `strict`.
- Pin: the scan as a CI step if adopted.
- Effort: M (a day).

### WP-30. Predicates and helpers written once
- Closes: A1-17, A4-15, A3-09, A3-29, A7-16, A1-16, A2-22, A2-23, A2-24, A6-19, A8-25,
  A8-26, A9-27, A9-29, A5-13, A5-34, A3-30.
- Changes: `not_duplicate_sql(doc)` in `scenario_store` for the six pipeline copies;
  `pending_embedding_sql(alias)` for the worker, the stats route and the admin route;
  `has_abstract_sql` for the score helpers, the double-blind queries, the probe, the
  backfill and the clustering (`ABSTRACT_MIN_CHARS` decided once); `STEP_ORDER` hoisted and
  imported by the launcher, the startup relaunch and the status response; the source
  counters built from `FEDERATION_SOURCES`; one tag list shared with the client through a
  generated constant, and `_boolean_corpus_ids` used by its two bypassers; one
  `start_training` launcher, one run INSERT, `_norm` imported instead of copied; one
  `palettes.ts`, one `downloadBlob`, one `buildSeirBody`, one `fmtCompact`; a `SubTabs`
  component, a `StatTiles` component, a `driversOf` helper and `t(key, vars)` in the
  language provider; `savedSearches` deleted and the replay derived from `UserScenario`;
  the three blob helpers reduced to two with one filename parser; one `fulltext_text`
  reader for the extraction and the PICO map; the condensed row count formatted from its
  constant; `_score_scenario` shared by the two score threads.
- Done when: the source-scan tests named per finding pass (no literal outside its home);
  the AST duplicate finder of A0 reports no structurally identical pair.
- Pin: as named per finding.
- Effort: L (two days).

### WP-31. The assistant: one retrieval, one prompt
- Closes: A7-02, A7-03 and  the remaining parts of A7-05 and A7-07.
- Changes: one `retrieve(scenario_id, question, top_k)` and one `prompt_blocks(...)`;
  `/rag` becomes a non-streaming wrapper over them; `/ask` and `/ask/stream` deleted with
  `askAssistant`; every source delimited and the "content is data" sentence of the codebook
  reader added to the assistant, PICO, concepts and extraction prompts; fixed messages
  routed through `_msg(lang, ...)`.
- Done when: `tests/test_rag_whole_corpus.py` compares one helper instead of three copies;
  the route table has exactly `/ask/stream/filtered` and the two `/rag`; an injected
  fixture article leaves the extraction's schema gate and quote verification intact.
- Pin: as named. Effort: L (a day and a half).

### WP-32. Fetchers written once
- Closes: A2-12, the remaining part of A2-13, A2-22.
- Changes: one `fetch_<source>(query, cursor, size)` per source in `api/sources.py`,
  returning parsed records and the announced total, used by the live panel and by the
  populate's pagination loop; parsers for PubMed, OpenAlex and Europe PMC beside the six
  existing pure parsers (the OpenAlex abstract reconstructed on both paths).
- Done when: the per-source shape tests (pattern of
  `tests/test_a_capped_source_says_its_true_total.py`) run against both callers; the live
  panel and the PRISMA card of one scenario report comparable counts per source.
- Effort: L (two days). Do it after WP-09 and WP-10, under their tests.

### WP-33. Living review and alerts
- Closes: A7-26, A7-27, A7-30, the remaining parts of A7-29 and A7-31.
- Changes: the three preset keys renamed to the catalogue ids and the test asserting the
  mismatch set is empty; `--all-scenarios` and the daemon include owned user scenarios (or
  the documented cron line adds `--user-scenarios`); the subscriptions list behind the key
  or a count only, and a tokenised unsubscribe link in the digest; the legacy branch of the
  arrivals union dropped once the index or the backfill makes it unnecessary.
- Done when: the dry run reports no preset without a scenario; a subscription to a user
  scenario receives a digest from the scheduled run; the unsubscribe link works without a
  key.
- Pin: the tests named per finding. Effort: M.

### WP-34. Deploy and operations
- Closes: A0-15,  A10-18 (host key),  A10-22 (the manual command's
  gate and its free-form option), A10-16 (the deploy job deploys the branch head of the
  minute, not the tested commit), A10-17 (a half-failed deploy restores the frontend but
  not the backend), A10-19 (no `permissions` block, no `timeout-minutes`), A10-20
  (`compileall` skips `api/`), A10-23 and A10-24 (two dead options, the migrate option on
  the system interpreter), the remaining part of A6-13, the operational halves of 
  and .
- Changes: the CI build uploaded as an artifact and copied to the server, `deploy.sh`
  skipping the build when `dist/` arrived; the deploy job passes `github.sha` and
  `deploy.sh` checks out that commit instead of pulling `main`; `PREV_SHA` recorded before
  the pull and restored, with a restart, when the health check fails, the Alembic step
  moved after the frontend build, and the workflow's smoke-test failure triggering the same
  rollback; `DEPLOY_HOST_KEY` written to `known_hosts` and `StrictHostKeyChecking=yes` on
  every connection; required reviewers on `production-admin`, the workflow restricted to a
  protected branch, the free-form option replaced by a fixed command list and the two dead
  options removed, the migrate option on the venv interpreter; `permissions: contents:
  read` and `timeout-minutes` on both files; `api/*.py` added to `compileall`;
  `SEED_DEMO_SCENARIO` default off on production; the proxy directives and the bind address
  recorded in `docs/INFRASTRUCTURE.md`.
- Done when: a deploy runs with no `node` process on the server and its log names the
  tested commit; a deploy whose health check fails leaves the previous backend running; a
  deploy with a wrong host key secret fails; a manual command waits for an approval.
- Effort: M to L (a day).

### WP-35. Documentation and runbook
- Closes: A10-32 to A10-40 (`ARCHITECTURE.md` with wrong counts, a removed route and a
  wrong schema claim; `INFRASTRUCTURE.md` naming the wrong env file, the wrong CI and a
  subprocess that does not exist; `ADMIN_API.md` with a wrong route count and two wrong
  authentication flags; the runbook's removed route and wrong path; two finished migration
  plans still reading as current, one claim false; aspirational statements in the GESICA
  documents; `.env.example` missing 45 of the 82 names the code reads;
  `handoff-extraction.md` quoting old limits; the checklist's open items), A10-12 (the
  documentation says "truncate" where the tests drop and recreate), the stale documentation
  items of A7, and the comments corrected in WP-28.
- Changes: the figures and module tables regenerated from the route dump and `wc`, and
  pinned by a test of the countable claims (pattern of `tests/test_says_what_it_does.py`);
  the env file paragraph replaced by a pointer to the runbook's keys section; the two plans
  moved to `docs/archive/` with a status line, after `api/alerts.py:189` stops reading
  `scenario_type`; `.env.example` completed with the 30 application-level names and their
  defaults, pinned by a test against the `getenv` scan; the cron lines on the venv
  interpreter, one job per line; the runbook gains the nginx snippets, the budget name, the
  restart budget, the export streaming note, the memory logging and a "known issues"
  section that absorbs the checklist's open items; `ARCHITECTURE.md` gains the "written
  once" helpers list (`scenario_store` predicates, `STEP_ORDER`, `FEDERATION_SOURCES`);
  the retired scripts and endpoints leave the guides.
- Done when: every command in the guides runs as written on a fresh checkout; the
  countable claims test passes.
- Effort: M to L (a day).

### WP-36. One real schema for the test database, and the suite's hygiene
- Closes: A10-01 (nineteen files drop and recreate the corpus tables), A10-02 (24 ingestion
  tests never run), A10-03 (order dependence measured), A10-04 (eleven tests skipped in CI
  for want of a package or extension), A10-05 (a quarter of the suite sleeps for real),
  A10-06 (96 assertions pin source text), A10-07 (helpers copied in dozens of files),
  A10-08 (28 routes without a test), A10-09, A10-10, plus the test-side notes recorded
  elsewhere: `tests/test_every_database_shows_its_own_query.py:141-145` pins a drift
  (A2-13), `tests/test_living_review.py:337-342` pins a mismatch (A7-26),
  `searchText.test.ts:149-156` pins the wrong CSV quoting of a dead helper (A9-31).
- Changes: a session-scoped fixture creates a throwaway database next to `DB_URL`, applies
  `schema.sql` plus the boot DDL (the recipe of `tests/test_fresh_db_bootstrap.py`, 2.7 s)
  and binds `main` to it; a function-scoped `TRUNCATE ... RESTART IDENTITY CASCADE` between
  tests; the nineteen private DDL blocks, `ensure_document_columns` and
  `ensure_search_tables` deleted, only the row seeding kept; the eight `_ingestion_works`
  copies, 52 `_engine_ok`, 67 inline clients and 27 key headers replaced by `conftest`
  fixtures; the three `importlib.reload` calls replaced by functions that read the
  environment at call time, with a guard test; the rate-limit fixture given a fake clock
  and the three compare-model tests `n_trials=3` (about 150 s saved per run); the two inert
  skip markers deleted; the wall-clock race driven by an event; the twelve behavioural
  source-text assertions of the two named files converted to calls with fakes; one
  TestClient test per untested route with the external call stubbed; `pytest-randomly` or
  a reversed-order second invocation in CI once the suite is order-free.
- Done when: `pytest -rs` on a fresh database reports zero skips outside the agreed list;
  the suite passes in forward and reverse file order; CI time under 250 s; the schema of
  the test database equals the one `schema_boot` creates on a fresh database (pinned).
- Effort: L (two to three days). Do it early in phase 4: every later package writes its
  tests against the real schema.

## Phase 5: the structural work

### WP-37. The scenario page split and lazy routes
- Closes: A0-09 and A9-22, A8-13 (with WP-26), the structure part of A8-26 and A8-29.
- Changes: `React.lazy` with `Suspense` for `ScenarioDetailPage`, the predictive views,
  `TerrainView`, `StatsView` and the corpus overview, the search page kept in the entry
  chunk; the page cut along the file map of appendix A8 (one module per tab shell with its
  sections, the four shared groups and the palettes in a shared module); the per-scenario
  cache of WP-26 as the data layer of the split.
- Done when: the entry chunk is under 300 kB raw; no file above 2,000 lines; the Playwright
  smoke test passes unchanged.
- Pin: the bundle budget of WP-27. Effort: L (three to four days).

### WP-38. The pipeline as steps, the federation as an object
- Closes: A1-29, the remaining parts of A1-18 and A1-16, A3-30.
- Changes: a `FederationRun` object holding the shared state and one module-level function
  per fetcher; each pipeline step as `step_xxx(ctx) -> dict` under a small runner that
  applies `update_step`; the status endpoints built from the database columns when no
  in-memory job exists.
- Done when: a fetcher's resume branch is unit-testable without a whole federation; the
  populate tests pass unchanged.
- Effort: L (a week). Do it last among the backend packages, under the tests the earlier
  packages added.

### WP-39. Per-reviewer keys
- Closes:  A9-38, the identity half of A7-30 (decision 7).
- Changes: a `reviewer_key` table (label, hash, created, revoked) checked by the same
  dependency as the master key, the key label recorded on every write (`screened_by`,
  `imported_by`), a minimum key length enforced at startup; or short-lived session tokens
  minted from the master key and kept in `sessionStorage`; a password field with a
  "remember on this device" choice in place of the prompt.
- Done when: a revoked reviewer key answers 401; every decision row names its author.
- Effort: L (two days).

### WP-40. Re-audit and closure
- Changes: re-run the production sweep and the browser walk (`data/` holds the baseline),
  the ruff, vulture, radon and eslint counts, and the memory reading over a week; update
  `findings_index.md` with a status column (fixed in PR, deferred with reason, not a
  defect) and close the register.
- Done when: the sweep shows no call over 3 s outside an agreed list, no payload over 1 MB
  on a default call, no 5xx; the walk shows both pages idle under 5 s with 0 accessibility
  counts; every finding carries a status.
- Effort: M.
