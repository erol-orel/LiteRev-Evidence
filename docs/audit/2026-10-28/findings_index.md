# Findings index (repository copy)

Every finding of the audit by severity, except the ones of the private track, which are
summarised as a count until they are merged: 74 findings held back. The full index
and the twelve appendices with the line-level evidence were delivered to the maintainer
directly.

| Id | Severity | Class | Effort | Finding | Review |
|---|---|---|---|---|---|
| A0-03 | high | performance, dead-code | S | Every page waits 6 to 17 s on seven scans of the library to learn two integers | A0_measurements.md |
| A0-04 | high | performance | M | The scenario list costs 3.5 to 7 s and 264 KB on every scenario page, mostly repeats | A0_measurements.md |
| A0-05 | high | performance | M | embedding-status takes 5 to 10 s and is loaded on every scenario page | A0_measurements.md |
| A1-01 | high | bug | S | Empty-corpus pipeline never writes its final status: relaunched at every restart, shown as running forever | A1_pipeline.md |
| A1-02 | high | bug | M | A saved OpenAlex resume position that matches no pass makes OpenAlex skip every pass and cache an EMPTY answer for 12 h | A1_pipeline.md |
| A2-01 | high | bug | S | A rate-limited or failing PubMed shows as "no results" in the live panel | A2_search_sources.md |
| A3-01 | high | bug | S | Every manual rescore now ends in status "error", reason "disabled" | A3_relevance_gates.md |
| A3-05 | high | bug | M | A long cosine pass has no heartbeat: after 15 minutes it reads "stalled" and the corpus page starts a second, concurrent, paid pass | A3_relevance_gates.md |
| A3-20 | high | performance | M | Retraining after every decision loads every embedding of the scenario as text and parses it in Python: about 0.5 GB and 11 s per retrain on 17k articles, 3.6 GB and over a minute on 112k | A3_relevance_gates.md |
| A4-14 | high | performance | S | `/corpus/fulltext-stats` returns up to 100,000 document rows that no screen displays, on every dashboard load | A4_scenarios_review_boot.md |
| A4-18 | high | performance | M | `GET /user-scenarios` aggregates every link of every scenario on each load, then runs two more queries per scenario, and ignores the stored count it selects | A4_scenarios_review_boot.md |
| A5-02 | high | cost | M | The metadata pass has no attempt counter: a deterministic failure is paid again at every run, forever | A5_extraction_evidence.md |
| A5-03 | high | performance | M | `extraction_status` ships every article's full extraction JSON to count it, and two pollers call it every 3 to 4 seconds for the whole run | A5_extraction_evidence.md |
| A6-02 | high | performance | M | POST /epidemic-parameters/extract runs the whole LLM extraction synchronously inside the request, with no lock | A6_predictive.md |
| A6-03 | high | bug | S | extremal_rf training always fails at persistence: a scorer object is put in the result and `json.dumps` chokes on it | A6_predictive.md |
| A6-04 | high | bug | S | Monitoring scores the raw CSV without the column resolution that training applied | A6_predictive.md |
| A6-05 | high | bug | M | Re-running the epidemiological extraction rebuilds the whole model_spec and wipes manual edits and outcome templates | A6_predictive.md |
| A7-02 | high | duplication | L | Four copies of the RAG pipeline, two of them dead, already drifted | A7_other_backend.md |
| A7-10 | high | bug | M | Extraction, codebook, geography, pooling and register routes have no GESICA prefix, so the Preuves tab 404s on every built-in scenario | A7_other_backend.md |
| A7-18 | high | performance | M | Exports build the whole file in memory with no streaming and no cap | A7_other_backend.md |
| A7-36 | high | performance | S | The evidence report recomputes the uncached corpus portrait and the concept matrix twice | A7_other_backend.md |
| A9-10 | high | ux | S | Deleting a scenario or a folder is one click, no confirmation, no undo, and every write action fails silently | A9_frontend_rest.md |
| A10-01 | high | test | L | T1. Nineteen files DROP and recreate the three corpus tables, each with its own column set | A10_tests_ci_docs.md |
| A10-02 | high | test | M | T2. Twenty-four search and ingestion tests never run: the stand-in `literature_document` has no sequence on `id` | A10_tests_ci_docs.md |
| A10-03 | high | test | L | T3. Order dependence measured: forward versus reverse file order | A10_tests_ci_docs.md |
| A0-02 | medium | performance | S | The scenario page downloads 200 full abstracts it does not show | A0_measurements.md |
| A0-06 | medium | performance, duplication | M | The corpus overview routes rescan the library on every call, one of them 29 MB | A0_measurements.md |
| A0-07 | medium | performance | S | Nothing is compressed: API JSON nor the 862 kB bundle | A0_measurements.md |
| A0-09 | medium | performance | M | No route-level code splitting: one 862 kB chunk for every visitor | A0_measurements.md |
| A0-10 | medium | ux | M | Accessibility and phone width: 200 unnamed buttons, unlabeled inputs, horizontal scroll | A0_measurements.md |
| A0-11 | medium | test (process) | M | CI never runs ruff or eslint, and eslint currently fails | A0_measurements.md |
| A0-12 | medium | stale | S | Dependencies: lower bounds only, one unused, six single-use heavyweights | A0_measurements.md |
| A0-15 | medium | stale (ops) | M | The deploy builds the frontend on the 3 GB production machine beside a 2.4 GB API | A0_measurements.md |
| A0-16 | medium | performance | M | The process grows from 0.8 GB to 2.4 GB resident over its lifetime | A0_measurements.md |
| A1-03 | medium | bug | S | Populate's fatal handler never persists `populate_status`: a failed search stays "running" in the DB and is relaunched at every restart | A1_pipeline.md |
| A1-04 | medium | bug | S | A non-PDF response (HTML landing page, or a PDF served without a PDF content type) is stored as the article's full text | A1_pipeline.md |
| A1-05 | medium | cost | M | Every search computes the clustering, its paid summaries and the knowledge graph twice (post-populate thread, then the auto pipeline), with two different parameterizations | A1_pipeline.md |
| A1-06 | medium | cost | S | `waiting_threshold` holds back PICO, metadata, full text and extraction, but the concept annotation, cluster summaries, brief, variables and actions still spend on the not-yet-chosen subset; actions and variables regenerate on every run | A1_pipeline.md |
| A1-07 | medium | cost | M | Metadata step retries deterministic failures forever and duplicates the batch's prompt and selector (already drifted) | A1_pipeline.md |
| A1-08 | medium | duplication | M | Three different rules for "this article needs a PICO", no claim between the pipeline step and the background worker, and a serial loop where the worker is parallel | A1_pipeline.md |
| A1-09 | medium | performance | M | The full-text step has no "attempted" marker and no time bound: every run re-queries up to seven services per article without OA text | A1_pipeline.md |
| A1-10 | medium | cost | S | An `unranked` corpus is re-federated at every pipeline launch | A1_pipeline.md |
| A1-11 | medium | dead-code | S | `POST /scenarios/{scenario_id}/full-pipeline` has no caller, forces a paid brief regeneration on every call, has no job guard and no error handling | A1_pipeline.md |
| A1-12 | medium | performance | M | `_link_to_scenario` opens one transaction per ingested record under a process-wide lock | A1_pipeline.md |
| A2-03 | medium | bug | S | The live federation waits for every source after its 30 s cutoff, then throws their answers away | A2_search_sources.md |
| A2-04 | medium | bug | M | The live panel searches a different question than the search it previews | A2_search_sources.md |
| A2-05 | medium | cost | S | A preview button launches the full exhaustive search and the paid pipeline | A2_search_sources.md |
| A2-06 | medium | performance | S | The live panel's "already in the library" check scans the whole table | A2_search_sources.md |
| A2-12 | medium | duplication | L | Per-source query building and parsing are written twice (live panel versus populate) | A2_search_sources.md |
| A2-13 | medium | duplication | S | The source plan and the search disagree on OpenAlex, and the test pins the wrong side | A2_search_sources.md |
| A2-25 | medium | bug | S | (cross-scope, `api/pipeline.py`) ClinicalTrials.gov resumes every part of a split query from the same token | A2_search_sources.md |
| A3-02 | medium | bug | S | `POST /rerank?missing_only=true` never fills a missing cosine score | A3_relevance_gates.md |
| A3-06 | medium | cost | S | The pipeline's scoring passes never claim the job, so an autoscore pass can run beside populate's own pass | A3_relevance_gates.md |
| A3-07 | medium | cost | M | The fallback pays for an embedding it throws away, and the worker pays again for the same text | A3_relevance_gates.md |
| A3-15 | medium | bug | S | The `scores` row can never reach "ready" on a real corpus: it ignores what the scoring worker can score | A3_relevance_gates.md |
| A3-16 | medium | bug | S | The `fulltext` row measures the Unpaywall flag, not the stored text, and has no "tried" marker | A3_relevance_gates.md |
| A3-17 | medium | cost | S | The `scores` row's rebuild is a full rescore declared FREE | A3_relevance_gates.md |
| A3-21 | medium | bug | S | A changed vote neither recomputes the agreement nor resets the review's status, nor retrains | A3_relevance_gates.md |
| A3-24 | medium | bug | S | The audit stratum is not the random sample it claims: any first vote below the gate, including on a model suggestion, joins it | A3_relevance_gates.md |
| A4-02 | medium | bug | S | `_backfill_ars_screening_from_document` runs at every boot and copies global verdicts onto links it never saw before | A4_scenarios_review_boot.md |
| A4-03 | medium | cost | S | Enrichment worker: 50 PICO calls are submitted before the cooldown is consulted, and a non-quota API refusal is retried forever every 30 s | A4_scenarios_review_boot.md |
| A4-04 | medium | performance | S | The three worker scans every 30 s have no supporting index in steady state | A4_scenarios_review_boot.md |
| A4-05 | medium | cost | M | Orphan pipelines are relaunched on every deploy with no restart budget, and the `auto_restarted` marker is dead | A4_scenarios_review_boot.md |
| A4-12 | medium | performance | S | `/filters-options` runs seven `SELECT DISTINCT` table scans per call and mangles country labels | A4_scenarios_review_boot.md |
| A4-19 | medium | bug | M | Deleting a scenario leaves rows in ten tables and files on disk, and does not stop a pipeline that keeps writing for it | A4_scenarios_review_boot.md |
| A4-20 | medium | performance | M | `GET /user-scenarios/{id}/corpus`: default page is the whole corpus, and four whole-scenario scans run for every page | A4_scenarios_review_boot.md |
| A4-21 | medium | bug | S | The populate and pipeline "already running" guards ignore `_job_is_active`, and the pipeline's own ingest bypasses the populate lock | A4_scenarios_review_boot.md |
| A4-23 | medium | performance | S | `/embedding-status` is polled every 4 s, aggregates every full-text chunk of the library per call, and its pending rule contradicts the worker | A4_scenarios_review_boot.md |
| A4-28 | medium | bug | S | Over-all-rounds PRISMA sums double count every source replayed from the cache | A4_scenarios_review_boot.md |
| A4-31 | medium | bug | S | `decision_of` turns the first word of a free-text cell into a verdict ("In vitro study" is included) | A4_scenarios_review_boot.md |
| A4-32 | medium | bug | S | `fetch_missing_abstracts` calls the chunk creator instead of the chunk refresher, so a fetched abstract never reaches the score | A4_scenarios_review_boot.md |
| A5-04 | medium | cost | S | Three enrichment loops keep calling the provider through an outage or an exhausted quota | A5_extraction_evidence.md |
| A5-05 | medium | cost | S | Two evidence briefs can be generated at once after three minutes | A5_extraction_evidence.md |
| A5-06 | medium | cost | S | A paper cut twice is re-asked identically on each of the next two runs | A5_extraction_evidence.md |
| A5-07 | medium | bug | S | A paper re-read from its full text that fails three times vanishes from every counter | A5_extraction_evidence.md |
| A5-08 | medium | bug | S | The digest's "nothing to read" rule disagrees with `extraction_possible_sql` | A5_extraction_evidence.md |
| A5-09 | medium | bug | S | The study-design distribution given to the brief is raw free text, not the vocabulary the screen shows | A5_extraction_evidence.md |
| A5-10 | medium | duplication | S | The PICO "to do" counters and the pipeline step still carry their own literals | A5_extraction_evidence.md |
| A5-11 | medium | duplication | M | `has_fulltext` is still read as "we hold the text" in four places, and "we hold the text" is spelled three ways | A5_extraction_evidence.md |
| A5-12 | medium | duplication | S | Two metadata prompts for one column, and they already differ | A5_extraction_evidence.md |
| A5-13 | medium | duplication | M | Two readers of the same full text: two overlap joins, two reference detectors, two chunk-type rules | A5_extraction_evidence.md |
| A5-14 | medium | stale | S | The quality score still grades any "systematic" review at the top of the pyramid | A5_extraction_evidence.md |
| A5-15 | medium | stale | S | "Most relevant articles" is three different orders, two of them hand-written | A5_extraction_evidence.md |
| A5-16 | medium | performance | S | The evidence-brief PDF prints every relevant article, synchronously, in French only | A5_extraction_evidence.md |
| A6-06 | medium | bug | S | Reusing an unchanged spec still demotes it to "not validated", wipes the translation cache and forces a SEIR recompute | A6_predictive.md |
| A6-08 | medium | performance | M | The epidemiological-parameter candidate scan is a full-corpus regex over title, abstract and every full-text chunk, executed on every panel open and every projection cache miss | A6_predictive.md |
| A6-10 | medium | cost | S | The per-article epidemiological cache is keyed by the scenario name, so a rename or a sibling scenario re-pays the whole extraction | A6_predictive.md |
| A6-11 | medium | bug | M | compare_models picks the winner on the holdout it then reports, the very bias the SARIMAX path documents and avoids | A6_predictive.md |
| A6-13 | medium | bug | S | The demo scenario is re-created at every boot after deletion, has no switch, and its hand-written SEIR parameters are served as "literature" | A6_predictive.md |
| A6-14 | medium | bug | M | Training runs inside the API process with no persisted "running" state; a deploy kills it silently and no row says so | A6_predictive.md |
| A6-15 | medium | performance | S | /model/export and /model/export.xlsx return the entire dataset in one synchronous GET and re-read model and CSV three times | A6_predictive.md |
| A6-16 | medium | bug | S | CFR values above 1 are clamped to 1.0 (certain death) instead of being read as percentages or rejected | A6_predictive.md |
| A7-01 | medium | cost | S | `/ask/stream` and `/ask/stream/filtered` accept an unbounded question in the prompt | A7_other_backend.md |
| A7-05 | medium | performance | M | Every assistant question recomputes the whole corpus digest and brute-forces the vector scan | A7_other_backend.md |
| A7-13 | medium | performance | M | UMAP keeps running after its 60 s timeout while the fallback also runs | A7_other_backend.md |
| A7-22 | medium | performance | M | `/corpus/stats/by-year/named` runs three full joins per Stats-tab open | A7_other_backend.md |
| A7-23 | medium | dead-code | S | Two hand-written catalogue copies (2,200 lines) kept for tests only | A7_other_backend.md |
| A7-26 | medium | cost | S | Three scheduler presets ingest orphan articles every run, whose chunks are then embedded | A7_other_backend.md |
| A7-27 | medium | bug | S | Subscribing promises a living review of user scenarios that no documented schedule runs | A7_other_backend.md |
| A7-29 | medium | performance | S | Alert digests scan `literature_document.scenario_type` four times per subscription with no index | A7_other_backend.md |
| A7-40 | medium | stale | S | `ingest_pubmed.py` is stale and creates duplicates; the infrastructure doc misdescribes it | A7_other_backend.md |
| A7-41 | medium | cost | S | `embed_corpus.py` duplicates the API worker, writes zero vectors, and ignores its own flag | A7_other_backend.md |
| A8-01 | medium | bug | S | `ArticleRow` keeps a private copy of the screening status that never follows the prop | A8_scenario_detail_page.md |
| A8-03 | medium | bug | S | A failed settings read leaves the threshold panel on the defaults, and "Apply" can write them over the saved thresholds | A8_scenario_detail_page.md |
| A8-05 | medium | ux | S | The clustering "Recompute" button only re-reads the cache | A8_scenario_detail_page.md |
| A8-06 | medium | cost | S | The "Live search" panel says "a preview" but its POST launches a corpus build | A8_scenario_detail_page.md |
| A8-07 | medium | bug | S | Light theme: white literals in SVG text and edges on a white chart surface | A8_scenario_detail_page.md |
| A8-09 | medium | cost | S | The Strategy tab fires a GET that can generate (LLM) on every mount, and the button says "Generate" | A8_scenario_detail_page.md |
| A8-10 | medium | performance | M | The corpus refresh during a rerank re-downloads the whole displayed list every 4 s and dies on the first error | A8_scenario_detail_page.md |
| A8-11 | medium | performance | S | Switching the interface language unmounts the whole page and refetches everything | A8_scenario_detail_page.md |
| A8-12 | medium | performance | M | Nothing is memoized: the counts poll and every search keystroke re-render the entire article list | A8_scenario_detail_page.md |
| A8-13 | medium | performance | L | Every tab visit refetches everything; sibling sub-tabs fetch the same resources independently | A8_scenario_detail_page.md |
| A8-14 | medium | ux | M | Silent failures: actions that give no feedback when the server refuses | A8_scenario_detail_page.md |
| A8-15 | medium | ux | S | The double-blind panel replaces itself by a spinner after every vote | A8_scenario_detail_page.md |
| A8-16 | medium | ux | M | Accessibility: icon-only buttons without names, clickable divs and rows, unlabeled sliders, colour-only selection | A8_scenario_detail_page.md |
| A9-01 | medium | bug | S | Leaving a scenario page through the tab bar leaves `?scenario=` in the URL, so a refresh (or the next click on the Scenarios tab) reopens the scenario instead of the list | A9_frontend_rest.md |
| A9-02 | medium | bug | S | Enter launches a second search while one is running: a second scenario and a second federated build | A9_frontend_rest.md |
| A9-12 | medium | ux | S | The relevance tags on search results do nothing: local state, never sent, never persisted | A9_frontend_rest.md |
| A9-13 | medium | ux | S | Hard-coded colours in the Stats heatmap break the light theme and escape the theme test | A9_frontend_rest.md |
| A9-14 | medium | ux | M | Low-alpha ink text is below WCAG contrast in both themes, 198 occurrences in scope | A9_frontend_rest.md |
| A9-15 | medium | ux | M | Accessibility basics missing on the search page and the scenario list | A9_frontend_rest.md |
| A9-16 | medium | ux | S | The Terrain tab presents illustrative and simulated data as live signals | A9_frontend_rest.md |
| A9-17 | medium | ux | S | A single root `ErrorBoundary` in scope: a render error anywhere blanks the whole application | A9_frontend_rest.md |
| A9-21 | medium | performance | S | The Extraction tab re-downloads every extraction article (pages of 5,000) every 12 s while a run is going | A9_frontend_rest.md |
| A9-22 | medium | performance | M | One 862 KB application chunk (212 KB gzip): no route-level code splitting, the scenario page ships with the search page | A9_frontend_rest.md |
| A9-26 | medium | duplication | M | Four hand-written polling loops next to `pollJob`, each with its own stop rule | A9_frontend_rest.md |
| A9-27 | medium | duplication | M | `savedSearches` is a second copy of `userScenarios`, synchronised by hand in four places, and the two mapping copies have drifted | A9_frontend_rest.md |
| A9-28 | medium | duplication | M | Three error-handling patterns in `api.ts`; six calls throw the raw response body, which for a proxy error is an HTML page shown to the user | A9_frontend_rest.md |
| A9-35 | medium | test | S | `npm run lint` is not run by CI and currently fails with 144 errors | A9_frontend_rest.md |
| A9-36 | medium | test | L | Test coverage: `App.tsx` (4,270 lines) and 12 of the 17 in-scope components have no unit test | A9_frontend_rest.md |
| A10-04 | medium | test | S | T4. Eleven tests never run in CI for want of a package or an extension, and the gap is silent | A10_tests_ci_docs.md |
| A10-05 | medium | performance | S | T5. A quarter of the suite is six tests sleeping for real | A10_tests_ci_docs.md |
| A10-06 | medium | test | M | T6. Ninety-six assertions pin the TEXT of the source rather than its behaviour | A10_tests_ci_docs.md |
| A10-07 | medium | duplication | M | T7. The same helpers are copied in dozens of files instead of living in `conftest.py` | A10_tests_ci_docs.md |
| A10-08 | medium | test | M | T8. Twenty-eight routes, all of `terrain.py` included, have no test naming their handler or their path | A10_tests_ci_docs.md |
| A10-11 | medium | stale | S | T11. Deprecated APIs the suite already warns about, each a future CI break | A10_tests_ci_docs.md |
| A10-12 | medium | stale | S | T12. The documentation says the integration tests "truncate" the tables; they drop them, schema included | A10_tests_ci_docs.md |
| A10-13 | medium | test | M | C1. CI never runs the frontend lint, and the lint fails today | A10_tests_ci_docs.md |
| A10-14 | medium | duplication | S | C2. CI installs its own package list, not `requirements.txt`, and the list is copied in a second workflow | A10_tests_ci_docs.md |
| A10-16 | medium | bug | S | C4. The deploy job deploys whatever `main` is at that minute, not the commit CI tested | A10_tests_ci_docs.md |
| A10-25 | medium | stale | S | P1. `scripts/generate_schema.py` would overwrite the hand-maintained `schema.sql` with a file the tests reject | A10_tests_ci_docs.md |
| A10-29 | medium | duplication | M | P5. Four implementations of "which duplicate survives", with three different answers | A10_tests_ci_docs.md |
| A10-32 | medium | stale | M | D1. `docs/ARCHITECTURE.md` describes a backend, a CI and a deploy that no longer exist | A10_tests_ci_docs.md |
| A10-33 | medium | stale | S | D2. `docs/INFRASTRUCTURE.md` names the wrong env file, the wrong CI and a subprocess that does not exist | A10_tests_ci_docs.md |
| A10-34 | medium | stale | S | D3. `docs/ADMIN_API.md`: wrong route count, wrong env file, two wrong authentication flags, a rerank presented as active | A10_tests_ci_docs.md |
| A10-41 | medium | stale | S | R1. Floors only, no lock, and production upgrades itself on every deploy | A10_tests_ci_docs.md |
| A0-13 | low | duplication | S | Alias routes serve byte-identical payloads | A0_measurements.md |
| A0-14 | low | performance | M | Large payloads on tab open | A0_measurements.md |
| A1-13 | low | bug | S | ClinicalTrials.gov resume applies one saved page token to every split part; preprints resume ignores what was already read | A1_pipeline.md |
| A1-14 | low | cost | S | The embed step has no attempts guard, loses a whole batch on one bad chunk and retries it every run; it also loads every pending chunk body into memory | A1_pipeline.md |
| A1-15 | low | performance | S | `_insert_fulltext_chunks_ft` commits one transaction per vector | A1_pipeline.md |
| A1-16 | low | duplication | S | The pipeline step list is written four times, two copies are stale, and the pipeline overwrites the launcher's job dict wholesale | A1_pipeline.md |
| A1-17 | low | duplication | S | The "not a duplicate" predicate is written six times in the old form instead of once in `scenario_store` | A1_pipeline.md |
| A1-18 | low | bug | M | In-memory job state: status endpoints answer `not_started` after a restart, the dicts are mutated without their locks, and a finishing run can write into the next run's dict | A1_pipeline.md |
| A1-19 | low | bug | S | The final `message` is overwritten, so the "waiting for the threshold" text is never served | A1_pipeline.md |
| A1-20 | low | ux | S | `rerank_status` says `running` then `done` when the cross-encoder is switched off | A1_pipeline.md |
| A1-21 | low | ux | S | PICO and metadata percentages are computed over the whole corpus while the steps cover the relevant subset | A1_pipeline.md |
| A1-22 | low | performance | S | `update_step` writes the DB and logs INFO on every progress tick | A1_pipeline.md |
| A1-23 | low | stale | S | Stale comments and a dead conditional describing behaviour that changed | A1_pipeline.md |
| A1-24 | low | dead-code | S | Dead code: unused imports, a write-only variable, a never-reset column, and compatibility shims whose other side is gone | A1_pipeline.md |
| A1-25 | low | stale | S | Two tables are created by import-time DDL in `pipeline.py`, outside the startup DDL, each wrapped twice | A1_pipeline.md |
| A1-26 | low | bug | S | `_ft_get` sleeps for whatever `Retry-After` says, uncapped | A1_pipeline.md |
| A1-27 | low | ux | S | A split source is capped per PART while the PRISMA card reports one cap per SOURCE | A1_pipeline.md |
| A1-28 | low | test | S | Ruff B023 (closure binds a loop variable): 19 sites in the fetch loops, all verified harmless | A1_pipeline.md |
| A1-29 | low | stale | L | Two functions of 2,450 and 780 lines hold the whole federation and the whole pipeline as closures over ~60 mutable cells | A1_pipeline.md |
| A2-09 | low | bug (latent) | S | `SearchStrategyIn` is two different models under one name (ruff F811) | A2_search_sources.md |
| A2-10 | low | dead-code | S | Dead code in the search modules, one latent corpus explosion inside | A2_search_sources.md |
| A2-11 | low | stale | S | Remnants of the retired standard mode and other stale text | A2_search_sources.md |
| A2-14 | low | performance | S | `lexical_search.is_ready` re-measures on the request path four minutes out of five | A2_search_sources.md |
| A2-15 | low | performance | S | One extra database round trip per full-text search, for a log line | A2_search_sources.md |
| A2-16 | low | bug | S | The LIKE fallback does not escape the `_` wildcard | A2_search_sources.md |
| A2-17 | low | stale | S | The strategy cache has no prompt version, unlike the scoring-question cache in the same table | A2_search_sources.md |
| A2-19 | low | ux | S | `max_per_source` of the live panel is unbounded and only PubMed honours it | A2_search_sources.md |
| A2-20 | low | cost | S | A refused scoring question is retried at every populate | A2_search_sources.md |
| A2-21 | low | stale | M | Semantic Scholar gets eight keywords as soon as the strategy has a NOT | A2_search_sources.md |
| A2-22 | low | duplication | S | The federation's source list is written five times | A2_search_sources.md |
| A2-23 | low | duplication | S | The boolean detector is duplicated in the client, with three tag vocabularies on the server | A2_search_sources.md |
| A2-24 | low | duplication | S | `_boolean_corpus_ids` is declared the single source of truth and bypassed twice | A2_search_sources.md |
| A2-26 | low | bug | S | (cross-scope, `api/pipeline.py`) The preprint facet's cap forgets what earlier rounds fetched | A2_search_sources.md |
| A3-04 | low | stale | S | The scoring-question endpoint still threatens a paid cross-encoder rescore | A3_relevance_gates.md |
| A3-08 | low | performance | S | `_ensure_score_columns()` and `_ensure_score_pass_table()` run a catalog query or a DDL on every call, including twice per fallback batch and inside a request handler | A3_relevance_gates.md |
| A3-09 | low | duplication | S | Three definitions of "waiting for a score" disagree, and the status endpoint clamps the difference | A3_relevance_gates.md |
| A3-10 | low | performance | S | The fast path recomputes the cosine of every chunk of the scenario even when only missing scores are wanted | A3_relevance_gates.md |
| A3-11 | low | cost | S | Every full pass re-embeds the query; a slightly different vector marks every score "changed" and moves the corpus | A3_relevance_gates.md |
| A3-12 | low | cost | S | `rebuild-corpus` makes a model call in the request handler and its docstring understates the spend | A3_relevance_gates.md |
| A3-13 | low | ux | S | The probe is silent when its cosine half fails before SQL, and counts a Cohere call it never made | A3_relevance_gates.md |
| A3-14 | low | bug | S | Two handlers iterate the live job dict outside the lock | A3_relevance_gates.md |
| A3-18 | low | ux | S | Any new link, even an irrelevant one, and any re-saved decision date every paid artefact "stale" | A3_relevance_gates.md |
| A3-19 | low | cost | S | `clustering` is declared ONE_CALL but can embed every article through OpenAI, and makes one call per cluster | A3_relevance_gates.md |
| A3-23 | low | performance | S | The queue computes its CTE twice and the learning summary on top: about seven scans per fetch | A3_relevance_gates.md |
| A3-25 | low | performance | S | `GET /settings` still runs `SELECT *` and drags the JSON blobs out of the database on every page open | A3_relevance_gates.md |
| A3-26 | low | cost | S | A PATCH of the dormant `rerank_threshold` still erases caches and launches the full pipeline, and the PATCH accepts any scenario id | A3_relevance_gates.md |
| A3-27 | low | duplication | S | `rerank_threshold_dormant` is computed by two different formulas | A3_relevance_gates.md |
| A3-28 | low | performance | S | Three full scans and a regex over every abstract per fetch, on a hand-copied candidate gate | A3_relevance_gates.md |
| A3-29 | low | duplication | S | `_scorable_text_sql` is written inline again in the backfill, behind a `project_context` filter the gate no longer has | A3_relevance_gates.md |
| A3-30 | low | duplication | M | Very long functions, and two near-identical thread bodies | A3_relevance_gates.md |
| A3-31 | low | ux | S | French-only strings returned by the API for the interface | A3_relevance_gates.md |
| A3-32 | low | dead-code | S | Dead compatibility field still sent by the frontend | A3_relevance_gates.md |
| A3-33 | low | ux | S | The learned-ranking export hardcodes the production host | A3_relevance_gates.md |
| A4-06 | low | stale | S | Stale, redundant and near-useless performance indexes; a title_norm UPDATE scan on every boot | A4_scenarios_review_boot.md |
| A4-08 | low | stale | S | `@app.on_event("startup")` is the deprecated hook | A4_scenarios_review_boot.md |
| A4-10 | low | stale | S | CORS allow-list names a domain that is not production and omits the real one | A4_scenarios_review_boot.md |
| A4-13 | low | dead-code | S | Dead 503 branch in `require_api_key` and five hand-rolled env parsers next to `_env_int` | A4_scenarios_review_boot.md |
| A4-15 | low | duplication | S | The "embeddable chunk" predicate is written three times | A4_scenarios_review_boot.md |
| A4-16 | low | bug | S | `/gesica/deduplication/status` reads a column no startup DDL creates, and nothing calls it | A4_scenarios_review_boot.md |
| A4-17 | low | performance | S | `/corpus/stats` and `/corpus/stats/by-year`: uncached library-wide aggregates, and the year series counts duplicates while the two other matrices do not | A4_scenarios_review_boot.md |
| A4-22 | low | cost | S | PATCH `pinned: true` and the pin-promotion path launch a full pipeline even when nothing changed | A4_scenarios_review_boot.md |
| A4-25 | low | dead-code | S | Dead and stale surfaces: `/model-status`, `/model-run`, `databases: ["PubMed"]`, hard-coded source lists | A4_scenarios_review_boot.md |
| A4-26 | low | bug | S | Validation gaps that surface as 500 or as a wrong status code | A4_scenarios_review_boot.md |
| A4-27 | low | bug | S | The corpus listing still falls back to the global reviewer column | A4_scenarios_review_boot.md |
| A4-29 | low | duplication | S | `pico_confidence` predicate: three-valued logic drops rows from both counts, a non-numeric value is a 500, and the 0.5 constant is copied six times | A4_scenarios_review_boot.md |
| A4-30 | low | duplication | S | `/screening-progress` re-counts what `scenario_counts` already counts, with a dead column; PRISMA keeps a hand-written source list and a hard-coded model name; an unused import | A4_scenarios_review_boot.md |
| A4-34 | low | performance | S | An import of N decisions runs N `mark_corpus_moved` upserts in one transaction; undo stamps `screened_at` on a NULL restore | A4_scenarios_review_boot.md |
| A4-35 | low | performance | S | Upload handling: 1.5 GB of request body held in memory, pdftotext run twice per large PDF, 75 minutes of synchronous worst case | A4_scenarios_review_boot.md |
| A4-36 | low | bug | S | A PDF without a recognisable abstract gets its first 1,500 characters of text as "abstract" | A4_scenarios_review_boot.md |
| A4-37 | low | cost | S | `fetch_missing_abstracts` is unbounded and spends the shared OpenAlex daily budget one article at a time | A4_scenarios_review_boot.md |
| A5-17 | low | performance | S | Concept annotation loads every relevant row to find the few to annotate, although the SQL predicate exists | A5_extraction_evidence.md |
| A5-18 | low | performance | S | `GET /scenarios/{id}/evidence-brief/llm` loads the relevant set twice per poll | A5_extraction_evidence.md |
| A5-19 | low | performance | S | The knowledge graph joins every chunk and casts every embedding to text before `DISTINCT ON` | A5_extraction_evidence.md |
| A5-20 | low | performance | S | Review overlays are O(documents x reviews) | A5_extraction_evidence.md |
| A5-21 | low | performance | S | `recompute_quality_scores` opens one transaction per row, up to 50,000 | A5_extraction_evidence.md |
| A5-22 | low | performance | S | The evidence-gaps default view runs the pair query twice, once for nothing | A5_extraction_evidence.md |
| A5-23 | low | dead-code | S | `build_extraction_report` loads every extraction to compute a value it never reads | A5_extraction_evidence.md |
| A5-24 | low | bug | S | The concept prompt does not ask the model to avoid the em dash | A5_extraction_evidence.md |
| A5-25 | low | ux | S | The cached corpus portrait does not see PICO, full-text or extraction arrivals, and the tab cannot refresh it | A5_extraction_evidence.md |
| A5-26 | low | ux | S | The full-text batch reports `errors: 0` whatever happened | A5_extraction_evidence.md |
| A5-27 | low | ux | S | A deploy cuts a running extraction and nothing says so | A5_extraction_evidence.md |
| A5-28 | low | cost | S | Clients built through a helper are metered under the helper's name | A5_extraction_evidence.md |
| A5-29 | low | cost | M | Streamed assistant answers are invisible to the daily budget and the summary | A5_extraction_evidence.md |
| A5-30 | low | bug | S | Condensed papers carry a different `prompt_sha`, so one register shows two prompts | A5_extraction_evidence.md |
| A5-31 | low | stale | S | An operational cap on the extraction takes the smallest ids, not the most relevant | A5_extraction_evidence.md |
| A5-32 | low | stale | S | Columns used by three other modules are created by `extraction.py` at import | A5_extraction_evidence.md |
| A5-33 | low | stale | S | The concept-graph GET is still rate-limited as a paid endpoint, with a comment that is no longer true | A5_extraction_evidence.md |
| A5-34 | low | duplication | S | The report hard-codes "50 rows" instead of the constant it describes | A5_extraction_evidence.md |
| A6-09 | low | cost | S | The reuse path pays an embedding call, the full-text retrieval and the corpus digest before it checks the fingerprint | A6_predictive.md |
| A6-17 | low | bug | S | The register and the outputs contract count an empty cached extraction as "an article with an epidemiological value" | A6_predictive.md |
| A6-19 | low | duplication | S | Three copies of the retrain launcher, two of the dataset precheck, two of the run INSERT, and `_norm` duplicated as `_norm_col` | A6_predictive.md |
| A6-21 | low | dead-code | S | /model/predict and /model/connectors/{id}/fetch have no caller and no test | A6_predictive.md |
| A6-23 | low | performance | S | `_value_counts` scans the relevant subset thirteen times | A6_predictive.md |
| A6-24 | low | performance | S | Two callers fetch every relevant row to use 25 or to test existence | A6_predictive.md |
| A6-25 | low | ux | S | Auto-fetch swallows an invalid `frequency` and reports an empty `fetch_errors`; the outcome-preserving merge is skipped when the template has no datetime column | A6_predictive.md |
| A6-26 | low | ux | S | Forecast monitor ignores `lang` for the unavailable label; several predictive endpoints answer French `detail` strings to the English UI | A6_predictive.md |
| A6-28 | low | performance | M | `QuantileRandomForestRegressor.predict` is cubic in pure Python and nothing caps the rows it is asked to score | A6_predictive.md |
| A6-29 | low | stale | M | Predictive DDL lives in module-level try blocks instead of `api/schema_boot.py` | A6_predictive.md |
| A6-30 | low | stale | S | `extract_scenario_epidemic_parameters` shadows the imported `_msg` helper | A6_predictive.md |
| A7-07 | low | ux | S | User-facing assistant messages ignore `lang` | A7_other_backend.md |
| A7-11 | low | bug | S | Root alias `/gesica/scenarios/{id}` leaks a `Query` object into `lang` and is unused | A7_other_backend.md |
| A7-12 | low | dead-code | S | `_run_clustering_background` takes a `force_refresh` it never reads | A7_other_backend.md |
| A7-14 | low | bug | S | Articles without a stored embedding are plotted at the corpus centroid | A7_other_backend.md |
| A7-15 | low | cost | S | Relocalisation of cluster summaries starts outside the lock and has no retry cap | A7_other_backend.md |
| A7-16 | low | duplication | S | Two "has abstract" predicates with different thresholds | A7_other_backend.md |
| A7-17 | low | bug | S | Stale clustering is refused for narrowing but served to the assistant and exported | A7_other_backend.md |
| A7-19 | low | bug | S | Tabular exports drop the `language` column the other formats carry | A7_other_backend.md |
| A7-20 | low | dead-code | S | BOM written then stripped and rewritten | A7_other_backend.md |
| A7-24 | low | dead-code | S | Dead endpoints: `/geoai4ei/stats`, `/documents/{id}/scenarios`, root alias | A7_other_backend.md |
| A7-25 | low | stale | S | `SCENARIO_LIVING_REVIEW_IDS` and the "6 presets" comment are stale | A7_other_backend.md |
| A7-28 | low | duplication | S | Two endpoints launch the same living-review process | A7_other_backend.md |
| A7-31 | low | bug | S | `alert_subscriptions` is created only by the subscribe route | A7_other_backend.md |
| A7-32 | low | performance | S | `scenario_question` DDL runs on every request | A7_other_backend.md |
| A7-35 | low | performance | S | `pooled_estimates` groups the rows three times | A7_other_backend.md |
| A7-37 | low | bug | S | Recommended actions: no 404 and an unbounded in-memory job table keyed by raw ids | A7_other_backend.md |
| A7-39 | low | performance | S | Every terrain GET makes live third-party calls with no cache | A7_other_backend.md |
| A7-42 | low | dead-code | S | Test-only functions in the connectors | A7_other_backend.md |
| A7-43 | low | bug | S | ReliefWeb credibility tiers match by substring | A7_other_backend.md |
| A7-44 | low | stale | M | `GESICA_EN` is a second hand-kept copy of a catalogue the database now owns | A7_other_backend.md |
| A7-45 | low | dead-code | S | `_RULES.none_of` is always empty | A7_other_backend.md |
| A7-46 | low | bug | S | `"us"` is a country name in the geography lexicon | A7_other_backend.md |
| A7-47 | low | duplication | M | Five tables and columns created outside `api/schema_boot.py` | A7_other_backend.md |
| A8-02 | low | bug | S | The "none validated" subtitle is computed on the 200 loaded rows, not on the counts | A8_scenario_detail_page.md |
| A8-04 | low | bug | S | `liveThreshold` in `ReviewTab` survives a sub-tab round trip while `SeuilSection` resets, so the export uses a stale unsaved threshold | A8_scenario_detail_page.md |
| A8-17 | low | bug | S | `ArticleSimilarityGraph` never clears its error, so one failed slider step leaves a permanent error box | A8_scenario_detail_page.md |
| A8-18 | low | bug | S | `EvidencesSection` keeps stale errors after a successful reload or regeneration | A8_scenario_detail_page.md |
| A8-19 | low | bug | S | Similarity graph: 10 node colours but 9 halo colours | A8_scenario_detail_page.md |
| A8-20 | low | bug | S | Unknown model status falls back to green in one card and to "unavailable" in the other | A8_scenario_detail_page.md |
| A8-21 | low | bug | S | `StudyDesignLegend` does not refetch after a language change | A8_scenario_detail_page.md |
| A8-22 | low | performance | S | `ThresholdCurvePanel` fetches twice on every score toggle | A8_scenario_detail_page.md |
| A8-23 | low | performance | S | The Assistant's embedding status is polled every 4 s with a raw `setInterval`, no error cap, no backoff | A8_scenario_detail_page.md |
| A8-24 | low | dead-code | S | The corpus "no-op" screening callback: counts never refresh after a decision | A8_scenario_detail_page.md |
| A8-25 | low | duplication | M | Four palettes, four download helpers, two status tables, three override builders, two compact formatters | A8_scenario_detail_page.md |
| A8-26 | low | duplication | M | The same tab bar, stat tiles and interpolation code are copied many times | A8_scenario_detail_page.md |
| A8-28 | low | ux | S | Theme rule: literal colours in inline styles, `bg-black`, and `text-white` on solid buttons | A8_scenario_detail_page.md |
| A8-29 | low | stale | M | `any` hides the shape of `ModelRun.summary` and five other API payloads | A8_scenario_detail_page.md |
| A8-30 | low | ux | S | Native `alert()` dialogs for errors and confirmations | A8_scenario_detail_page.md |
| A8-31 | low | ux | S | Dates: eight copies of the locale switch, four locale-less calls, two raw ISO slices | A8_scenario_detail_page.md |
| A8-32 | low | ux | S | Clipboard "Copy" and the rerun note: feedback that is missing or styled as success | A8_scenario_detail_page.md |
| A8-33 | low | bug | S | `SpecEditor` seeds its selects from the spec once and never follows a new spec | A8_scenario_detail_page.md |
| A8-35 | low | ux | S | Sub-tab bars do not wrap or scroll at phone width | A8_scenario_detail_page.md |
| A8-36 | low | dead-code | S | `CorpusSection` declares a `detail` prop it never reads, and `Badge` is a component created on every render | A8_scenario_detail_page.md |
| A8-38 | low | performance | S | The corpus search refetch and other reads cancel nothing on unmount | A8_scenario_detail_page.md |
| A8-39 | low | ux | S | `MoreList`, `SubsetNarrowPanel` and `QuestionHistory` swallow errors into "nothing happened" | A8_scenario_detail_page.md |
| A8-40 | low | performance | S | Page-level counts poll retries forever at 15 s on error, with no end | A8_scenario_detail_page.md |
| A8-41 | low | ux | S | The SEIR export error lands in the wrong box | A8_scenario_detail_page.md |
| A8-42 | low | duplication | S | Mirrored constants with no test tying them to the API | A8_scenario_detail_page.md |
| A8-43 | low | performance | M | `fetchAllScenarioPico` pulls 5,000-row pages into memory, with an in-component sort and filter over all of them | A8_scenario_detail_page.md |
| A9-03 | low | bug | S | `handlePopulateUserScenario` resets its spinner synchronously, so the button never shows it is working | A9_frontend_rest.md |
| A9-04 | low | bug | S | Replaying a saved search clicks a DOM button after 100 ms; a disabled button swallows the click silently | A9_frontend_rest.md |
| A9-05 | low | bug | S | `accent-[rgb(var(--brand-500))]` names a CSS variable that does not exist | A9_frontend_rest.md |
| A9-06 | low | bug | S | `<html lang="fr">` stays French for a browser the app detects as English until the user clicks the language switch | A9_frontend_rest.md |
| A9-07 | low | bug | S | `safeFetch` has no timeout, so one stalled request freezes a polling loop forever | A9_frontend_rest.md |
| A9-09 | low | cost | S | Switching the interface language regenerates the recommended actions of every expanded card | A9_frontend_rest.md |
| A9-18 | low | ux | M | Hard-coded interface strings outside the locale files | A9_frontend_rest.md |
| A9-19 | low | ux | S | The scenario list's load error names one endpoint although three calls can fail | A9_frontend_rest.md |
| A9-20 | low | ux | S | The scenario list is replaced by a full spinner on every activation of the tab, even with data already loaded | A9_frontend_rest.md |
| A9-23 | low | performance | S | `fetchEvidenceSummary` runs on every result click although its only consumer is disabled | A9_frontend_rest.md |
| A9-24 | low | performance | S | During a build the search page re-reads the top-200 corpus page every 8 s whether or not anything was ingested | A9_frontend_rest.md |
| A9-25 | low | performance | S | Polling chatter: `/activity` every 30 s per open tab forever, and the Stats tab refires five requests on each activation | A9_frontend_rest.md |
| A9-29 | low | duplication | S | Three "save a blob" helpers; two revoke the object URL synchronously and the filename regexes differ | A9_frontend_rest.md |
| A9-30 | low | dead-code | S | Dead UI, dead flags and a search mode that can no longer change | A9_frontend_rest.md |
| A9-31 | low | dead-code | M | Exports nobody imports: 88 names in `api.ts`, the pre-removal `/search` types, and a CSV helper that is wrong and test-only | A9_frontend_rest.md |
| A9-32 | low | stale | S | Fifteen `(scenario as any)` casts for fields the types already declare, and one they should | A9_frontend_rest.md |
| A9-34 | low | stale | S | `strict` is not set in `tsconfig.app.json`, although the code passes a strict check today | A9_frontend_rest.md |
| A10-09 | low | dead-code | S | T9. Two skip markers that can never act | A10_tests_ci_docs.md |
| A10-10 | low | test | S | T10. A wall-clock test that sleeps two seconds and then may skip itself | A10_tests_ci_docs.md |
| A10-15 | low | stale | S | C3. Every action in the workflows runs on the deprecated Node 20 runtime; the runner image is about to change | A10_tests_ci_docs.md |
| A10-20 | low | bug | S | C8. `deploy.sh` compiles everything except the package that is the application | A10_tests_ci_docs.md |
| A10-21 | low | test | S | C9. The pytest step hides what it skips and times nothing | A10_tests_ci_docs.md |
| A10-24 | low | bug | S | S3. `migrate` runs Alembic with the system interpreter while the deploy uses the venv | A10_tests_ci_docs.md |
| A10-26 | low | stale | S | P2. `scripts/ingest_pipeline.py` checks for duplicates through a route that no longer exists | A10_tests_ci_docs.md |
| A10-27 | low | dead-code | S | P3. `scripts/ingest_gesica.py` sets a variable nobody reads and drives a root-level script by relative path | A10_tests_ci_docs.md |
| A10-28 | low | dead-code | S | P4. Eleven one-off scripts sit beside the maintained tools | A10_tests_ci_docs.md |
| A10-30 | low | stale | S | P6. `scripts/_audit_runtime.sh` audits the wrong env file | A10_tests_ci_docs.md |
| A10-31 | low | stale | S | P7. Scripts whose dependencies are declared nowhere | A10_tests_ci_docs.md |
| A10-35 | low | stale | S | D4. `docs/ops-runbook.md`: a removed route in section 6, a wrong path in section 9 | A10_tests_ci_docs.md |
| A10-36 | low | stale | S | D5. Two migration plans are finished but still read as current, with line numbers of a file that no longer exists, and one of their claims is false | A10_tests_ci_docs.md |
| A10-37 | low | stale | S | D6. Aspirational or wrong technical statements presented as facts in the GESICA documents | A10_tests_ci_docs.md |
| A10-39 | low | stale | S | D8. `docs/handoff-extraction.md` quotes limits the code no longer has | A10_tests_ci_docs.md |
| A10-40 | low | stale | S | D9. `README.md`, `CLAUDE.md`, `docs/test-checklist.md` | A10_tests_ci_docs.md |
| A10-42 | low | dead-code | S | R2. `python-dotenv` is a dependency nothing imports | A10_tests_ci_docs.md |
| A10-43 | low | bug | S | R3. Dependencies the code falls back on that no file declares | A10_tests_ci_docs.md |
