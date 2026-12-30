# LiteRev-Evidence - Architecture

A step-by-step, plain-language tour of the whole system: what it does, how the
pieces fit together, how data flows, and how it ships. Written for the project
owner. Diagrams are [Mermaid](https://mermaid.js.org/) - GitHub and most editors
render them inline.

> **Jargon, up front (each is re-explained in context):**
> - **Embedding** - a list of 1536 numbers that captures the *meaning* of a piece
>   of text, so two texts about the same thing land near each other.
> - **Chunk** - a document split into searchable pieces (here: its
>   title+abstract, plus each full-text section).
> - **pgvector** - a Postgres extension that stores embeddings and finds the
>   nearest ones fast.
> - **RAG** (Retrieval-Augmented Generation) - answer a question by first
>   *retrieving* the most relevant chunks, then asking an LLM to answer *using
>   only those chunks*.
> - **Rerank** - a second model that re-orders an already-shortlisted set of results
>   (here: Cohere's cross-encoder, off by default, see §2).
> - **PRISMA** - the standard reporting flow for a systematic literature review
>   (how many papers were found → screened → included).
> - **PICO** - a way to summarize a clinical study: Population, Intervention,
>   Comparison, Outcome.

---

## 1. What the app does

LiteRev-Evidence turns a research question into a living, evidence-backed
**scenario**. You describe a scenario (a query + filters); the system pulls
matching papers from the live literature (PubMed, OpenAlex, Crossref, EuropePMC,
preprints) plus its own database, scores each paper for relevance, and lets you
run a full systematic-review workflow on top of that corpus: screen papers in/out
(PRISMA), extract PICO summaries, ask an AI assistant grounded in the corpus
(RAG), generate an evidence brief, cluster the literature, build a knowledge
graph, and even derive candidate variables for a predictive model. Every scenario
is a user scenario: the built-in scenarios of the GESICA catalogue (an
emergency-medical-services use case), their `/gesica/*` routes and the living
review's presets were removed from the code on 7 November 2026 (production held
none of them any more).

---

## 2. High-level architecture

Four layers: the **browser** (React SPA), **nginx** (TLS + reverse proxy that adds
the public `/api` prefix), the **FastAPI** backend (the `api` package behind `main.py`, on uvicorn),
and the **data + external services** it depends on.

```mermaid
graph TD
    U[Browser: React SPA] -->|HTTPS, calls /api/*| N[nginx: TLS + reverse proxy]
    N -->|strips /api, proxies to localhost:8000| A[FastAPI app - api package, main:app on uvicorn]
    A -->|SQL + vector search| DB[(PostgreSQL 14 + pgvector)]
    A -->|embeddings + chat| OAI[OpenAI API]
    A -->|chat, when the admin panel chooses it| ANT[Anthropic API]
    A -.->|rerank, off by default| CO[Cohere API]
    A -->|fetch papers| LIT[Literature sources: PubMed, OpenAlex, Crossref, EuropePMC, preprints]
    A -->|live context| TER[Terrain feeds: Open-Meteo, geo, epidemic, ...]
```

- **Browser** - a single-page React app (Vite build) served as static files. It
  talks only to `/api` (relative), so it works on any host/TLS setup.
- **nginx** - terminates HTTPS for `literev-scenario.com`, serves the static
  frontend, and reverse-proxies `/api/*` to the backend, removing the `/api`
  prefix. (So `localhost:8000` has **no** `/api` - that prefix is nginx-only.
  This matters when you `curl` the backend directly on the server.)
- **FastAPI (`api/` package, `main.py` entry point)** - the entire backend: about
  81,000 lines of Python in the `api` package, 78 modules (`api.MODULES`, §5) plus
  `api/umap_projection.py`, 356 routes (one per method and path of `main.app.routes`),
  no ORM, no task queue. Runs under uvicorn as the `literev-api` systemd service on
  `127.0.0.1:8000`. These figures are counted from the code by
  `tests/test_the_docs_count_what_the_code_holds.py`, which fails when one drifts.
- **PostgreSQL + pgvector** - the single source of truth (papers, chunks,
  embeddings, scenarios, screening, settings). Lives on a *separate* host.
  Lexical corpus membership (which papers a boolean query matches) runs on
  PostgreSQL full-text search: one tsvector per document in `document_search`,
  kept current by triggers and a background worker (`lexical_search.py`);
  `/health → lexical_search` says which engine a search uses right now.
- **OpenAI** - embeddings and chat. The names are not written here because they are
  not written in the code either: `llm_usage._MODEL_ROLES` maps four JOBS (`bulk`,
  `write`, `chat`, `embedding`) to models, overridable per job by environment
  variable, and `/health → models` (asked with the write key) says what a deployment
  resolves them to. The same
  module translates each request into the shape the named model accepts, since the
  gpt-5 generation refuses the `max_tokens` and the free `temperature` that the gpt-4
  generation required; `POST /llm-selftest` (write key) proves the resolved models
  answer.
- **Anthropic** - the chat roles (bulk, write, chat) when the admin panel switches
  `LLM_PROVIDER` to it; the embeddings always stay on OpenAI (docs/ops-runbook.md,
  section 10b).
- **Cohere** - the cross-encoder rerank (`rerank-v3.5`), **off by default**
  (`COHERE_RERANK_ENABLED`): measured on a partner's screening decisions it ranked worse
  than the free cosine, so it spends nothing while off, key or no key
  (docs/ops-runbook.md, section 16).
- **Literature sources** - public APIs queried live when building a corpus.
- **Terrain feeds** - public services asked for the "Terrain" tab, a demonstration under an
  "illustrative data, no live feed" banner (or hidden: `TERRAIN_TAB`, docs/ops-runbook.md,
  section 28): Open-Meteo, OSRM, Overpass and the Sentinelles network, each answer kept ten
  minutes per rounded point.

---

## 3. The data model

Everything lives in Postgres. The five tables that matter:

```mermaid
erDiagram
    literature_document ||--o{ document_chunk : "has chunks"
    literature_document ||--o{ article_scenarios : "scored into"
    user_scenarios ||--o{ article_scenarios : "contains (soft link)"
    user_scenario_folders ||--o{ user_scenarios : "groups"
    user_scenarios ||--|| scenario_settings : "config (soft link)"
    literature_document ||--o| literature_document : "canonical_id (dedup)"

    literature_document {
        bigint id PK
        text title
        text abstract
        int year
        text source
        text scenario_type "legacy (Way A), read by no request"
        bool is_duplicate
        bigint canonical_id FK
    }
    document_chunk {
        bigint id PK
        bigint document_id FK
        text chunk_type "title_abstract | fulltext_section | fulltext_refused"
        text content
        vector embedding "1536-dim (pgvector)"
        tsvector search_vector "full-text index"
    }
    article_scenarios {
        text scenario_id PK "= user_scenarios.id (soft)"
        bigint document_id PK
        float similarity_score "cosine; NULL = unscored"
        float rerank_score
        text screening_status "the review's decision, the only one read"
        int cluster_id
    }
    user_scenarios {
        varchar id PK
        text query
        varchar mode "hybrid"
        jsonb filters
        varchar pipeline_status
        varchar folder_id FK
    }
    scenario_settings {
        varchar scenario_id PK
        float similarity_threshold "default 0.45"
        jsonb evidence_brief_json
        jsonb variables_json
    }
```

- **`literature_document`** - one row per paper (title, abstract, year, source,
  DOI, quality score, dedup fields). `scenario_type` is a *legacy* single-scenario
  tag, written only when a caller of `POST /documents` passes it and read by no request
  since 4 November 2026 (§8). It carries no screening decision: the legacy global
  `screening_status` was dropped on 16 December 2026, and a decision lives on the link only
  (`article_scenarios`). `/ask` without a scenario applies no reviewer's decision: the shared
  library is nobody's review.
- **`document_chunk`** - the searchable pieces of each paper. **Chunk model:**
  exactly **one `title_abstract` chunk per document** (chunk_index 0, inserted
  idempotently) plus **N `fulltext_section` chunks** (one per section, re-created
  on each full-text fetch). Each chunk carries an `embedding` (`vector(1536)`, the
  pgvector column - 1536 is the dimension of OpenAI's `text-embedding-3-small`)
  and a `search_vector` (Postgres full-text index, auto-maintained by a trigger).
  This dual storage is what powers **hybrid search** (keyword + semantic).
  **"We hold the full text"** is one question with one answer: a stored chunk of
  type `fulltext_section` or `full_text` (`scenario_store.FULLTEXT_CHUNK_TYPES`),
  never the `has_fulltext` flag a found link sets. The answer is stored on the
  article (`literature_document.has_fulltext_chunk`), kept true or false by
  statement-level triggers on `document_chunk` (insert, delete, update, truncate;
  `schema_boot._ensure_fulltext_chunk_flag`) and reconciled in batches at startup;
  every predicate and counter reads it through `has_fulltext_chunk_sql` (a per-row
  EXISTS killed the parallel plans of the worker and the panels), the variable
  register, the assistant, the corpus tab and PRISMA included. A downloaded
  text that is not the paper (a landing page, a login wall, the abstract alone) is
  never stored (`api/fulltext_check.py`); one that reads as a paper (sections,
  references, a paper's length) is kept even when neither its title nor its abstract
  is in it (another language or version of the record), logged `unconfirmed`; one
  stored before is relabelled `fulltext_refused`, kept, read by nothing.
  A full-text link is followed only to public addresses: every redirect is followed
  by hand (at most `FULLTEXT_MAX_REDIRECTS`), and a hop to a private, loopback,
  link-local or metadata address is not requested (`pipeline.fulltext_url_refused`).
- **Read once, one call at a time.** Each full-text attempt writes its outcome
  (`fulltext_outcome`: stored, not_found, error, refused); the extraction reads a
  paper once that outcome is definitive (`fulltext_settled_sql`), never from its
  abstract and again when its text arrives. `extraction.needs_extraction_sql` is the
  SQL twin of `_needs_extraction`: right before each paid call, one statement claims
  the article (`extraction_claimed_at`, `extraction_claimed_by`) only if no live run
  holds it, it is still relevant at the threshold in force, still needs the read, and
  the scenario's scores answer its current scoring question (`scores_stale_sql`, lifted
  only by a full score pass of the text it compared, `scored_query_sha`). A move of the
  subset stops nothing (the claim is the guard): when its list is read, the run lists
  the subset once more and reads what it had not seen in a next generation of the same
  job, and a start asked meanwhile is queued on it (docs/ops-runbook.md, section 19).
  An error of the full-text step counts only spaced from the previous one
  (`FULLTEXT_ERROR_RETRY_S`): the same outage asked again at once settles nothing, and
  the background worker asks it again past its delay, then reads it, and only what it
  settled (`pipeline.follow_up_fulltext_errors`, `only_ids`), so no relevant paper waits
  on nobody and nothing nobody asked for is paid.
- **`article_scenarios`** - the heart of the model: the **many-to-many** join that
  says "this document belongs to this scenario, with this relevance score." One
  document can be scored into many scenarios. Composite primary key
  `(scenario_id, document_id)`. It carries the *scored membership*
  (`similarity_score`, `rerank_score`), the **screening decision of that review**, the
  only one any screen reads (`screening_status`/`reason`/`notes`/`screened_at`), and clustering
  (`cluster_id`, `cluster_label`). The link to `user_scenarios` is by convention
  (`scenario_id = user_scenarios.id`), not a hard DB foreign key.
- **`user_scenarios`** - one row per scenario: its `query`, search `mode`,
  `filters` (JSONB), and pipeline bookkeeping (`populate_status`,
  `pipeline_status`, `article_count`…). Every scenario is a row here. The built-in
  scenarios of the GESICA catalogue lived here too, marked `is_system`, with `hidden`
  and `title`: removed on 7 November 2026, those three columns are no longer created
  nor read, and a database made before keeps them, unused (a copy leaves them to
  their default, `SCENARIO_ROW_COPY`).
- **`user_scenario_folders`** - optional folders to group scenarios (1:N).
- **`scenario_settings`** - per-scenario config and cached artifacts: the
  `similarity_threshold` (default **0.45**) and cached JSON for the evidence
  brief, variables, clustering, knowledge graph, and recommended actions.
  LLM text is cached **per language**: the evidence brief and variables key
  their cache on the requested `lang`, and the clustering payload stores each
  cluster's summary under `clusters[].summaries[lang]` - a request in the other
  language keeps the UMAP/HDBSCAN structure and regenerates only the summaries.
  The **language of the interface that starts the work is forwarded** (`?lang=`)
  by the search (`/populate`), the pin (`PATCH pinned`, `POST /user-scenarios`)
  and the rebuild (`POST /user-scenarios/{id}/pipeline`) to the launchers and down to every pipeline
  step: cluster summaries, evidence brief, variables and model specification,
  recommended actions (a pipeline step of its own) are all produced in that
  language, so no tab generates anything at its first opening. The clustering and
  knowledge-graph caches are rebuilt at each corpus build and otherwise kept for
  30 days (`VIZ_CACHE_TTL_S`), not 24 h: an expiry only re-ran a 40 s computation
  in front of the user the day after the build.
- **A search makes a literature review (6 November 2026).** `POST /user-scenarios` writes
  `kind = 'review'` on the scenario it creates (`scenario_store.NEW_SCENARIO_KIND`); NULL, the
  nature of every scenario made before, still reads predictive, and a search run again keeps
  the nature of the scenario it finds. A review's pipeline skips the two steps that only serve
  a forecast, the variables and model specification and the recommended actions. `PATCH
  /user-scenarios/{id}` with `kind: predictive` on a review starts both
  (`scenarios.start_predictive_steps`) and says under `predictive_steps` what became of each.
- **A re-run does not ask the sources again.** Each fetcher's answer to a query
  (the documents it linked, with their source and Boolean-native flag) is kept in
  `source_query_cache` when its paging went to the end without error, keyed by
  query, filters and cap, for `SOURCE_CACHE_TTL_S` (12 h by default). A re-run
  within that time replays the links with the same PRISMA counters and no network
  call; `force_live=true` on `/populate` bypasses it. PubMed also asks for the
  identifier list first and downloads only the records not yet in the database.
- **Nothing waits for a click.** A search whose corpus is built and scored
  launches the full pipeline by itself (`AUTO_PIPELINE_AFTER_SEARCH`, on by
  default), so an unpinned scenario is enriched like a pinned one. The pipeline
  also caches the default SEIR projection (`seir_projection_json`, stale as soon
  as the variables are regenerated) and the concept map (`concept_graph_json`).
  At startup the API warms HDBSCAN in the background (`WARM_ON_STARTUP`; UMAP is not
  warmed there any more: it runs in a process of its own, see the memory bullet below),
  and resumes the pipelines a restart cut, a minute later, in the language they were
  started in (`pipeline_lang`, `RESUME_ON_STARTUP`), from the first step their pass
  left unfinished (`pipeline_pass`), taking over what that pass finished; a pipeline
  the AI provider cut resumes the same way once it answers again (`pipeline_resume`,
  the background worker). A search alone is relaunched for NEW scenarios only: never
  through a full pipeline (`pipeline_done_at`) and created less than
  `RELAUNCH_NEW_SCENARIO_HOURS` (48) ago. An existing scenario's is marked interrupted,
  leaves `/activity`, and is relaunched from the scenario's card. A search cut with its
  pipeline, whatever the scenario's age, is run again by the pipeline's resume. With
  `RESUME_ON_STARTUP=0` nothing resumes: the cut pipelines are marked interrupted too.
- **A day of OpenAI chat calls costs ten dollars at most; the embeddings are never
  capped.** Every metered call asks `llm_usage.check_allowed` first; once the chat calls
  (the roles bulk, write and chat, `llm_usage.CHAT_ROLES`) recorded since midnight in Geneva
  cost `LLM_DAILY_COST_BUDGET_USD` (10) at the prices of `llm_usage.prices()`, every chat
  call is refused until the next midnight there. An embedding call is never refused by the
  ceiling (nor by the token budget) and never counts toward it; it is metered apart
  (`llm_usage.embedding_spend_today_usd`). The pause the refusal sets holds the chat roles
  only (`core._pause_after_llm_error`), so the embed step, the scoring, the worker's
  embedding phase and the full-text embedding go on; the emergency brake (`OPENAI_PAUSED`)
  still stops every call. The background worker's PICO pauses until
  then and resumes by itself; a pipeline whose own paid steps were refused (its
  `llm_usage.CeilingScope`, or a step that reports the ceiling, or the extraction it
  left running, when it ends: `extraction.when_extraction_ends`) is marked
  `pipeline_budget_paused_at`, and relaunched once the next day if the scenario was new
  at that refusal (`schema_boot.budget_resume_sql`).
- **Nothing whole in memory (WP-19).** The exports read their rows over a server-side
  cursor, counted first in the same REPEATABLE READ snapshot (`exports.SnapshotRows`: the
  count goes in `X-Article-Count`, the JSON `meta`, the Markdown heading and the file
  name; the server ends a snapshot left idle in its transaction for 10 minutes,
  `EXPORT_IDLE_IN_TRANSACTION_S`), and the five text formats leave row by row; the workbook is written in openpyxl's
  write-only mode to a spooled file (memory up to 8 MB, then disk), then sent with its
  length. `extraction_status` is counted in SQL (`extraction.extraction_counts`, SQL
  twins of `_needs_extraction`, `_waiting_for_fulltext`, `_given_up`, `_upgradable`, held
  to the Python by an agreement matrix), the extraction JSON detoasted once per row; the
  Python predicates and `_relevant_rows` stay with the job. An upload reads and processes
  one file at a time, a PDF with one pdftotext pass. The model's export carries at most
  `MODEL_EXPORT_MAX_ROWS` (50,000) rows of its dataset and says so (`rows_truncated`,
  `X-Dataset-Rows`, the workbook's sheet name, the dashboard); the brief's PDF lists the
  `BRIEF_PDF_MAX_ARTICLES` (50) most relevant articles under the counts of the whole
  subset, says where the complete list is, in the language asked, dated in UTC. These
  caps bound a file, never an extraction. UMAP runs in a process of its own
  (`api/umap_projection.py`), terminated at `UMAP_TIMEOUT_S` (60) and not started above
  `UMAP_MAX_DOCS` (8,000): the map then is a PCA projection with K-Means groups, and the
  payload (`projection`) and the interface say so; an article without a stored vector is
  left out of a map drawn from the vectors and counted (`n_docs_no_vector`), never placed
  at the centroid. The quantile forest predicts with a sparse product in bounded chunks;
  a prediction request takes at most 10,000 rows. Every in-memory registry of background
  jobs forgets its finished records after `JOB_RECORD_TTL_S` (an hour,
  `core.register_job_registry`), each search and pipeline step logs `rss_mb=`
  (`core.log_rss`), and `/admin/memory/tracemalloc` (admin key) names the lines that hold
  what grew.
- **Every extraction reads all the relevant articles.** Above the threshold or included
  by a reviewer, never the excluded, never a sample. Since a corpus of thousands of
  abstracts does not fit in one prompt, the rule is kept by map then reduce: the
  per-article facts are extracted once and cached on the row (`pico_json`,
  `concepts_json`), and `digest.py` aggregates them over the ENTIRE relevant subset in
  SQL, with no LLM. Each generator writes over that digest (volumetry, coverage, years,
  designs, countries, journals, typed concepts) and reproduces only its best few articles,
  for quotation, under an explicit instruction that its conclusions must hold for the
  whole corpus. Before this, the brief spoke for 30 articles out of 2,732 while announcing
  the full count. The article caps now default to zero, meaning no limit; a positive
  `EPI_PARAM_MAX_ARTICLES`, `CONCEPT_MAX_ARTICLES` or `CONCEPT_GRAPH_MAX_ARTICLES` is a
  budget fallback. Clustering and the similarity graph keep their caps: they are
  projections bounded by memory, not extractions, and the interface says so.
- **Epidemiological parameters are searched for, not hoped for.** The model spec is
  built from the 25 most relevant articles, which on a corpus of thousands almost
  never report an R0 or an incubation period: the SEIR tab announced "no parameter
  extracted from the literature" for a chikungunya corpus of 2,732 articles. The
  corpus is now scanned for the articles that **measure** a parameter (measurement
  terms in the title or abstract, English and French, word-bounded so `Macro0` is not
  an R0), best evidence first, and only those go to the LLM, one observation per
  study, with what it says of its uncertainty (the kind of its bounds, their level, a
  standard deviation, the sample size). When at least three studies carry one, the
  parameter is a random-effects meta-analysis (`seir_model.random_effects_pool`, the
  statistics of `meta_analysis.py`, shared with `api/pooling.py`): DerSimonian-Laird tau2,
  Hartung-Knapp-Sidik-Jonkman interval, prediction interval, I2, on the log scale for R0
  and the durations and the logit scale for the case fatality; each study's standard error
  from its interval or a stated SE, then, for a duration measured on individual cases
  only, its SD and n or its IQR or range and n (Wan et al. 2014), for a proportion its n
  (binomial), and nothing more for R0, whose SD or range is a spread of estimates; quality
  is a sensitivity analysis beside it (an unscored study takes the median score). Under
  three, the quality-weighted mean (`seir_model.pool_weighted`) stays, an unscored study
  weighted at the median score of the scored ones (`pooling.quality.n_unscored` says how
  many), and the parameter says which method it used (`method`, `pooling`). Its interval
  is the spread of the studies (mean +/- 1.96 SD, `pooling.interval: study_spread`), not a
  95% CI of the mean, and the panel, the SEIR tab and the brief's prompt
  (`api/pooling.epi_params_to_prompt`) name it so; only a random-effects pool's is an IC95. The value served to the model comes
  from real studies, each one clickable. The SEIR ensemble draws each pooled parameter,
  on its own scale, from mu +/- 1.96 sqrt(tau2 + se^2), never narrower than its interval
  (`draw_low`, `draw_high`, which the SEIR tab shows), and its interval when it has none;
  the prediction interval on t with k-2 degrees of freedom is reported, not drawn from,
  as it is unusable at small k. A
  measured transmission parameter also settles `applicable`, whatever the first pass
  answered. `/scenarios/{id}/epidemic-parameters/candidates` lists what the corpus
  holds without calling any LLM; `POST …/extract` re-runs the extraction alone and
  merges it into the stored spec. When nothing is found, the SEIR answer says how many
  articles mention a parameter and how many gave a value, instead of looking broken.
- **Concept map** (`knowledge_graph.py`): each relevant article gets typed
  concepts - pathogen, vector, host, population, exposure, intervention, outcome,
  method, place - normalised once by the LLM from its PICO (English and French
  labels, `literature_document.concepts_json`), plus the structured fields
  (country ISO2, study design, setting, keywords). Nodes are concepts sized by
  article count, links are co-occurrences in the same article; the payload also
  carries the most documented chains (subject › exposure › outcome), the evidence
  gaps (frequent pairs never studied together) and the concepts of the corpus's
  latest year. Served from cache; when articles still lack concepts the endpoint
  answers at once from the structured fields and normalises the rest in the
  background (`enriching`), the interface re-reading until it is done.
  The same concepts are also a table (`concept_table.py`, `document_concepts`): one
  row per (article, concept), per article and not per scenario, with the key of the
  map and its export. Triggers on `literature_document` mark an article stale
  whoever writes the columns its concepts are read from; the background worker reads
  the stale articles again (and walks the library once per version of the reading,
  the one-time backfill), and every read for a scenario first indexes its relevant
  articles still stale, so none is ever missing. The Corpus tab's concept filter,
  its counts (`GET /user-scenarios/{id}/concepts`) and the bulk exclusion on the
  filtered set are computed from it in SQL, over every relevant paper.
  The concept section opens on the **evidence gap map** (`concept_gaps.py`,
  `GET /user-scenarios/{id}/gap-map`): two concept types as axes (intervention x outcome
  by default, else exposure x outcome), each cell the relevant papers carrying both
  concepts with their mix of study designs, its papers listed by
  `GET /user-scenarios/{id}/gap-map/papers`. A gap is ONE rule (`concept_gaps.is_gap`),
  read by the gap map, the Evidence tab's matrix (`digest.concept_matrix`), the concept
  map's gap list and the living-review alert (`gaps_filled`): both concepts carried by at
  least three relevant papers, none carrying both, and no relevant title or abstract
  naming both. The concept browser lists every concept with its count and its papers per
  year (the same route, `years=true`, by pages), and around one concept the concepts that
  keep company with it by lift, with a minimum support
  (`GET /user-scenarios/{id}/concepts/cooccurring`). A reviewer can merge synonyms of one
  type for one scenario (`scenario_concept_synonyms`, `.../concept-synonyms`, undoable);
  every read of that scenario's concepts applies them, the concept map included.
  Status labels
  and messages that the interface shows raw (model monitor, generators, living
  review) follow `lang` too, and every refusal follows the `X-LiteRev-Lang` header
  (`say(en, fr)`, `api/messages.py`; tests/test_messages_come_in_the_interface_language.py
  fails on a refusal, a validator's message or a returned status message written in
  French alone). A request that names no language (a script, curl) gets English; a
  background job's thread, outside any request, gets French, as `_msg` and the
  interface do, and an error it stores for a later request keeps both texts
  (`both(e)`) and is served in the reader's language (`pick`): the training status,
  the comparison's failed families, the rebuild's steps. PICO fields are extracted once
  per article in the article's language and are not translated per toggle.
- **Neighbours** (`neighbours.py`): pairwise similarity read per article, not drawn
  as one ball. For each article of a scenario, its 12 nearest articles of the same
  scenario by cosine of their embeddings, computed exactly (every other article, no
  index, no sampling) and stored; recomputed in the background when the set of
  articles the graph was built on changes (its fingerprint, not `corpus_moved_at`,
  which a decision moves without changing a neighbour). The Visualisation tab reads
  it as near-duplicates and companion reports, possibly missed papers (undecided
  articles near the included ones, never an excluded one), outliers (relevant
  articles far from the other relevant ones), and the corpus rows open the
  neighbours of one article. A graph covers at most `NEIGHBOURS_MAX_ARTICLES`
  articles (10,000: n x n distances), and says how many it left out.

> **Schema note (real, worth knowing):** the code creates 74 tables, and no single file
> holds them all. A fresh database gets 43 of them from `schema.sql` plus the startup DDL;
> the three merge journals are created by the first duplicate merge (docs/ops-runbook.md,
> sections 21 and 26). Every one of these runs before the first request: no
> route writes DDL (WP-17). `article_scenarios` was long created by no file of the repo
> (it was hand-applied on the production DB, see `archive/AUDIT_REPORT.md`); `schema.sql`
> and `api/schema_boot.py` both create it now, and the startup DDL adds to each table the
> columns the other modules read. Alembic (`alembic/versions/`) still carries the historical
> migrations; the startup DDL is what guarantees the schema.
>
> | Table | Created by |
> |---|---|
> | `alembic_version` | `schema.sql` |
> | `alert_subscriptions` | `api/schema_boot.py` |
> | `api_users` | `api/scenarios.py` |
> | `article_neighbours` | `api/schema_boot.py` |
> | `article_neighbours_state` | `api/schema_boot.py` |
> | `article_scenarios` | `schema.sql`, `api/schema_boot.py` |
> | `document_chunk` | `schema.sql` |
> | `document_concepts` | `api/schema_boot.py` |
> | `document_concepts_state` | `api/schema_boot.py` |
> | `document_merge_link_log` | `api/schema_boot.py`, at the first merge |
> | `document_merge_log` | `api/schema_boot.py`, at the first merge |
> | `document_merge_ref_log` | `api/schema_boot.py`, at the first merge |
> | `document_param_terms` | `api/param_terms.py` |
> | `document_search` | `schema.sql`, `lexical_search.py` |
> | `double_blind_audit` | `api/double_blind.py` |
> | `double_blind_suggested` | `api/double_blind.py` |
> | `duplicate_pair_decision` | `api/schema_boot.py` |
> | `evidence_brief_version` | `api/decision_log.py` |
> | `extraction_review` | `api/extraction_review.py` |
> | `extraction_templates` | `api/schema_boot.py` |
> | `forecast_backtests` | `api/schema_boot.py` |
> | `forecast_data_access` | `api/schema_boot.py` |
> | `forecast_decisions` | `api/schema_boot.py` |
> | `forecast_feed_fetches` | `api/schema_boot.py` |
> | `forecast_invitations` | `api/schema_boot.py` |
> | `forecast_members` | `api/schema_boot.py` |
> | `forecast_notifications` | `api/schema_boot.py` |
> | `forecast_question_versions` | `api/schema_boot.py` |
> | `forecast_questions` | `api/schema_boot.py` |
> | `forecast_runs` | `api/schema_boot.py` |
> | `forecast_services` | `api/schema_boot.py` |
> | `forecast_subscriptions` | `api/schema_boot.py` |
> | `forecasts` | `api/schema_boot.py` |
> | `fulltext_screening` | `api/fulltext_stage.py` |
> | `geo_nuts` | `api/schema_boot.py` |
> | `literature_document` | `schema.sql` |
> | `llm_usage` | `schema.sql`, `llm_usage.py` |
> | `model_monitor_runs` | `api/schema_boot.py` |
> | `reliefweb_quota` | `api/schema_boot.py` |
> | `review_version` | `api/review_versions.py` |
> | `risk_of_bias` | `api/schema_boot.py` |
> | `runtime_setting` | `runtime_settings.py` |
> | `runtime_setting_change` | `runtime_settings.py` |
> | `scenario_additions` | `api/additions.py` |
> | `scenario_concept_synonyms` | `api/schema_boot.py` |
> | `scenario_decision_import` | `api/review_import.py` |
> | `scenario_invitations` | `api/scenarios.py` |
> | `scenario_learning` | `api/learning.py` |
> | `scenario_members` | `api/scenarios.py` |
> | `scenario_dedup_log` | `api/search_history.py` |
> | `scenario_import` | `api/search_history.py` |
> | `scenario_model_dataset` | `api/schema_boot.py` |
> | `scenario_model_run` | `api/schema_boot.py` |
> | `scenario_question` | `api/schema_boot.py` |
> | `scenario_reviewer` | `api/double_blind.py` |
> | `scenario_score_pass` | `api/schema_boot.py` |
> | `scenario_settings` | `api/schema_boot.py` |
> | `article_notice` | `api/notices.py` |
> | `scheduled_job_run` | `api/schema_boot.py` |
> | `schema_migration` | `api/schema_boot.py` |
> | `screening_bulk_action` | `api/bulk_screening.py` |
> | `screening_bulk_prior` | `api/bulk_screening.py` |
> | `screening_event` | `api/decision_log.py` |
> | `search_run_log` | `api/search_history.py` |
> | `search_returned_docs` | `api/schema_boot.py` |
> | `search_strategy_cache` | `api/scenarios.py` |
> | `situation_report` | `api/schema_boot.py` |
> | `situation_report_scenarios` | `api/schema_boot.py` |
> | `source_fetch_cursor` | `api/schema_boot.py` |
> | `source_health` | `api/schema_boot.py` |
> | `source_query_cache` | `api/schema_boot.py` |
> | `template_extractions` | `api/schema_boot.py` |
> | `user_scenario_folders` | `api/scenarios.py` |
> | `user_scenarios` | `api/scenarios.py` |

---

## 4. Request / data flow

Three concrete journeys.

### 4a. A search (which really creates a scenario)

Counter-intuitively, the "Search" tab does **not** call a one-shot search
endpoint. In the UI, running a search **creates a scenario and populates its
corpus** - so every search becomes a reusable, screenable corpus. (There is no
one-shot route any more: the raw `POST /search` was retired, and the deploy's smoke
test reads `/corpus/fulltext-stats` instead.)

```mermaid
sequenceDiagram
    participant B as Browser
    participant API as FastAPI
    participant DB as Postgres
    participant OAI as OpenAI
    participant LIT as Literature APIs

    B->>API: POST /user-scenarios (query, filters)
    API->>DB: INSERT user_scenarios row
    API-->>B: scenario_id (usr-...)
    B->>API: POST /user-scenarios/{id}/populate
    API-->>B: {status: started}  (background job)
    API->>LIT: boolean query -> PubMed, OpenAlex, Crossref, EuropePMC, preprints
    API->>DB: upsert literature_document + link in article_scenarios
    loop poll
        B->>API: GET /user-scenarios/{id}/populate/status
        API-->>B: {ingested: N, status: running|done}
    end
    B->>API: POST /user-scenarios/{id}/pipeline (embed + score)
    API->>OAI: embed query + missing chunks
    API->>DB: write embeddings, set article_scenarios.similarity_score
    B->>API: GET /user-scenarios/{id}/corpus
    API-->>B: ranked corpus (above-threshold first)
```

The scenario page's live panel is a **preview**, never a populate (WP-09, audit A2-05 and
A8-06). `POST /user-scenarios/{id}/search/live` (write key) sends each source the query the
search would send it (`live_source_queries`: PubMed with the year bounds and the preprint
exclusion, OpenAlex within its URL and operator caps, Crossref, Europe PMC), returns per
source the query sent (`query_sent`, `query_how`), what came back and an error for a refusal
(a 429 or a 5xx is never "no results"), stops waiting at `LIVE_FEDERATION_CUTOFF_S`, and
marks the records the library does not hold. It launches nothing and adds nothing. The new
records enter the corpus only by the panel's explicit action, `POST
/user-scenarios/{id}/search/live/ingest`, which adds the previewed records it is given, and
those only (`ingest_live_records`), then starts the scoring of the new links.

### 4b. Building a scenario corpus + screening

Once a corpus exists, you screen papers in/out. The write is **per-scenario**:
it records the decision on the `(scenario_id, document_id)` row in
`article_scenarios` (via `_write_ars_screening`), and nowhere else: the global
`literature_document.screening_status` is gone (§8). PRISMA counts and
the "relevant" subset then reflect that decision, in that review only.

```mermaid
sequenceDiagram
    participant B as Browser
    participant API as FastAPI
    participant DB as Postgres

    B->>API: GET /user-scenarios/{id}/corpus
    API->>DB: JOIN article_scenarios, the link's screening_status
    API-->>B: corpus with similarity_score + screening badges
    B->>API: POST /user-scenarios/{id}/articles/{aid}/screen (included/excluded)
    API->>DB: UPDATE article_scenarios (screening_status, reason, notes)
    API-->>B: ok
    B->>API: GET /user-scenarios/{id}/prisma
    API->>DB: count identification / above-threshold / included / excluded
    API-->>B: 4-stage PRISMA funnel (split at threshold 0.45)
```

### 4c. Generating an evidence brief (async job + poll)

Expensive LLM work never blocks the request. A `POST` starts a background thread
and returns immediately; the UI polls a `status` endpoint until `done`, then
fetches the cached result. This is the standard pattern for briefs, variables,
model training, clustering, recommended actions, and reranking.

```mermaid
sequenceDiagram
    participant B as Browser
    participant API as FastAPI
    participant T as Worker thread
    participant DB as Postgres
    participant OAI as OpenAI

    B->>API: POST /scenarios/{id}/evidence-brief/generate  (X-API-Key)
    API->>API: _BRIEF_GENERATION_JOBS[id] = {status: running}
    API->>T: spawn daemon thread
    API-->>B: {status: started}
    T->>DB: _get_above_threshold_articles(id)  (relevant subset)
    T->>OAI: the `write` model -> structured evidence brief
    T->>DB: cache brief in scenario_settings.evidence_brief_json
    T->>API: _BRIEF_GENERATION_JOBS[id] = {status: done}
    loop poll
        B->>API: GET /scenarios/{id}/evidence-brief/generate/status
        API-->>B: {status: running|done|error}
    end
    B->>API: GET /scenarios/{id}/evidence-brief/llm
    API-->>B: cached brief JSON
```

---

## 5. Backend map (the `api` package)

No ORM (SQLAlchemy Core with `text()` and `with engine.connect()` inline), no
Celery. The engine is a pooled `create_engine(DB_URL, pool_size=10,
max_overflow=20, pool_pre_ping=True, ...)`. The code lives in the `api` package,
one module per domain; `main.py` at the root is only the entry point
(`uvicorn main:app`) and composition root: it imports the modules in the order
`api.MODULES` lists them and re-exports every name, so `import main` keeps working
for the scripts, tools and tests.

| Module | What it holds |
|---|---|
| `core` | env loading, `DB_URL`/`engine`, the FastAPI `app`, its middleware (gzip compression, rate limiting, CORS, the four security headers), the key gate of every route (`access_refusal`: the master key, a user key on its own scenarios), `require_api_key`, `require_admin_key`, `redact_keys`, OpenAI quota cooldown, `_msg`/`_norm_lang`, the request's language (`say`, from `api/messages.py`), `_job_is_active`, the expiry of finished job records (`register_job_registry`, `prune_finished_jobs`), `log_rss` |
| `pdf_fonts` | the Unicode font of every PDF (DejaVu Sans, from the system fonts or the copy matplotlib ships), registered once for reportlab; Helvetica, Latin-1 only, when neither is found |
| `languages` | a record's language as ISO 639-1: the source's own word (`eng`, `fr`, `English`) normalised, else a deterministic stop-word detector on its title and abstract (seven languages, no model, no dependency), else unknown; pure, read by the ingestion and the corpus filters |
| `study_design` | one controlled vocabulary of study designs and one GRADE scale for the whole app, the legacy free text still parsed |
| `eligibility` | a review's eligibility criteria from the creation wizard (period, languages, study designs, closed lists of `languages` and `study_design`), normalised for storage on the scenario, and `POST /search/estimate`: what PubMed, Europe PMC, its preprints and OpenAlex announce for a strategy not yet run, the search budget and the measured reading pace; `POST /search/widest-terms`: the terms that bring the most PubMed records on their own |
| `pico_map` | the per-article map of the house rule: what each article is asked for its PICO, main finding and study card, what is kept, which text the model reads |
| `param_terms` | the terms that measure an epidemiological parameter, and the per-article flag (`document_param_terms`) the threshold curve and the candidate scan join |
| `documents` | `DocumentIn`/`ChunkIn`, resilient embeddings, `sanitize_db_text`, quality score, document detail and evidence summary, quality recompute |
| `scenario_store` | `_get_user_scenario_or_404`, `_get_scenario_name`, `_get_scenario_threshold`, and the predicates written once that every domain reads (below, "Written once") |
| `schema_boot` | the startup DDL (`STARTUP_SCHEMA`, every table and column a request reads), the performance indexes, `startup_event` (run by the app's lifespan) and the background enrichment worker |
| `system` | `/health`, `/llm-usage`, `/llm-selftest` |
| `search` | Boolean parsing and SQL, lexical matching, multi-facet corpus membership, PRISMA identification figures, duplicate SQL, search strategy, scoring question and facet preview, `FEDERATION_SOURCES` |
| `sources` | live fetchers and parsers of the literature sources, federated search, the live panel, `_ingest_doc_direct`, `/sources/health`, `/search/limits`, `openalex_params`, CORE watched by the worker (`watch_core`, table `source_health`, an email when it is down for hours) |
| `corpus` | corpus and full-text statistics, the year bounds of the library (`/corpus/year-bounds`), maintenance, embed-pending, deduplication status |
| `fulltext_check` | is a downloaded text the paper: the checks run before any text is stored, and the relabelling of the landing pages stored before (`/admin/fulltext/flag-refused`) |
| `enrichment` | batch PICO / metadata / full-text enrichment, the main-finding pass, and their status |
| `study_card` | the study card of every relevant article (countries, region, years of data collection, sample size and what it counts): the catch-up pass for a PICO written before the card, its request carried to its end (`scenario_settings.study_card_request`), `/user-scenarios/{id}/study-card`; the card itself is asked with the PICO (`pico_map`) and counted by `digest` |
| `terrain` | `/terrain/*` field data |
| `living_review` | living review status, run and trigger (`POST /living-review/trigger`), over the scenarios the watch reads |
| `clustering` | clustering jobs, UMAP/HDBSCAN core (UMAP in a process of its own, `api/umap_projection.py`, outside `api.MODULES`), visualisation cache, per-language summaries, endpoints |
| `knowledge_graph` | the article similarity network, and the **concept map**: typed concepts per article (`concepts_json`, normalised once by the LLM in both languages), co-occurrence links, chains, evidence gaps, `/concept-graph` |
| `concept_table` | the concepts of every article as a table, one row per (article, concept) (`document_concepts`), with the key of the map and its export; kept by triggers on `literature_document` that mark an article stale whoever writes it (`document_concepts_state`), read again by the background worker and, for a scenario's relevant articles, by every read before it counts; the one-time walk of the library per version of the reading; `GET /user-scenarios/{id}/concepts` (the concepts of the relevant papers with their counts) and the concept filter of the corpus list and of the bulk exclusion |
| `concept_gaps` | the evidence gap map (`/gap-map`, two concept types as axes, each cell its relevant papers and their study designs, `/gap-map/papers`), THE gap rule (`is_gap`: two concepts of at least three relevant papers each, none carrying both, none naming both in its title or abstract) that the Evidence tab, the concept map and the living-review alert (`gaps_filled`) read, and the concepts around one concept by lift with a minimum support (`/concepts/cooccurring`) |
| `notices` | the retractions, expressions of concern and corrections published against an article: Crossref's list (Retraction Watch included) copied every night into `article_notice`, compared by DOI, and PubMed's own mark; shown on the lists, the queues, the exports, the pooled studies and the references, and never an exclusion |
| `search_history` | what a methods section reports of the search (PRISMA-S): every search kept with its date, its author and the text each database received (`search_run_log`), the duplicates removed with the record kept and the rule, which a reviewer can put back for good (`scenario_dedup_log`), the files imported and the database or method they come from (`scenario_import`), the figures they add to the PRISMA identification, and the search report as Word or Markdown |
| `double_blind` | double-blind decisions, conflicts, Cohen's kappa, `_write_ars_screening` (every screening decision goes through it); the queue follows `learned_score` once a model is trained |
| `fulltext_stage` | the full-text stage of the double blind: the records retained at title and abstract read in full by the same two reviewers, their votes with a reason from a closed list (`fulltext_screening`), conflicts and arbitration, or, while no second seat is registered, by one reviewer whose vote is the decision (correctable, withdrawable, logged in `history`), the kappa, and the full-text figures of PRISMA once the stage has a vote; an exclusion becomes the review's decision |
| `decision_log` | the journal of the screening (`screening_event`): every decision, vote, full-text decision and move of the threshold, what it replaced, who, when and how, written by triggers on `article_scenarios`, `fulltext_screening` and `scenario_settings`, so that no writer can forget it; the writer says how it came (`scenario_store.decision_origin`); a vote is shown to the other reviewer once the pair is settled; and the briefs replaced since (`evidence_brief_version`) |
| `alerts` | alert subscriptions, digests (the articles a scenario's links gained since the last one), SMTP |
| `scenarios` | `user_scenarios` DDL, CRUD, folders, owners and user keys, detail, corpus endpoint, populate/pipeline launchers and job dicts (their status routes answer from the scenario's row when no job is in memory, after a restart), counts, activity, embedding status, model status, the failed sources and their reruns |
| `members` | a review's members and its invitations: the owner invites for a role (reviewer, viewer) by a link whose token is shown once and kept as its hash, the person accepts it with their key or, without one, receives a key of their own that works only in the reviews it was invited to (`api_users.guest`); the owner changes a role or removes a member, a member leaves (`/user-scenarios/{id}/members`, `/user-scenarios/{id}/invitations`, the open `/invitations/preview` and `/invitations/accept`); what each role may do is `scenario_role` and `scenario_refusal` in `core` |
| `pipeline` | `_run_user_scenario_populate` and its federation (`FederationRun`, the state the fetchers share, and one module-level fetcher per source, `FETCHERS`, each runnable alone with a run built by hand), `_run_user_scenario_full_pipeline` (launched by `POST /user-scenarios/{id}/pipeline`), the full-text download |
| `relevance` | semantic scoring, the Cohere cross-encoder rerank (off by default), `scenario_settings`, `_get_above_threshold_articles`, the threshold curve, rerank and settings endpoints, corpus rebuild, chunk backfill |
| `digest` | `corpus_digest`: the whole-corpus aggregation in SQL (no LLM, no sampling) that every generator writes over, plus `digest_to_prompt` and `digest_coverage_note`; `study_card_digest`, the study cards counted the same way |
| `exports` | the relevant articles of a scenario, or a subset, as a file: csv, xlsx, ris, bibtex, json, md (`/relevant/export`, the evidence set; `/included/export`, the studies included at the last screening stage reached; and the subset exports; pure generator formatters, rows streamed from one snapshot, the workbook written to a spooled file; RIS and BibTeX authors as "Family, Given"; the provenance in the JSON `meta`, a BibTeX comment, a Markdown quote and the workbook's Provenance sheet, never before a CSV header or as a RIS record) |
| `screening_export` | each reviewer's screening decisions for one scenario, side by side, for a public deposit (`/screening-decisions/export`, csv or xlsx: every double-blind vote, the final decision and who made it, the kappa of `double_blind`), reviewers coded `Reviewer 1, 2...` unless the owner asks for names, never an abstract |
| `review` | screening progress, PRISMA flow (one rule for "screening complete", `screening_complete_rule`; the title and abstract stage that closes, `title_abstract`; no eligibility figure before a full-text decision), PICO stats / bulk / per article, per-article screening |
| `neighbours` | the nearest neighbours of each article of a scenario, computed exactly in SQL (pgvector, by batches, no index, no sampling) and stored per scenario (`article_neighbours`, one graph over the corpus and one over the relevant subset), recomputed in the background when the article set they were built on changes; read four ways (`/neighbours/duplicates`, `/neighbours/missed`, `/neighbours/outliers`, `/neighbours/article/{id}`), and a reviewer's word on a pair of near-duplicates (`duplicate_pair_decision`: same record, which excludes the other as a duplicate, companion report, distinct; exported as CSV) |
| `learning` | the queue learns from the decisions: after them, a logistic regression on the scenario's decided articles (stored embeddings, read in binary, else TF-IDF) scores every article (`article_scenarios.learned_score`), `scenario_learning` keeps its state, `/learned-ranking` reports what it still expects and the below-threshold articles it would include. In the background a scenario retrains at most once per 30 s, not at all when nothing it reads changed, and its matrix is kept in memory between two retrainings |
| `additions` | papers added by hand from uploaded files (PDF read with pdftotext and completed from Crossref; RIS, BibTeX, nbib, CSV, Excel parsed here): the same ingestion as a search result, a link to the scenario remembered in `scenario_additions` (a later search keeps it, `_set_scenario_corpus`; the PRISMA card counts it, `kept_added_links`), optional inclusion by hand, the cosine scoring started at once; the abstracts a title-only record lacks |
| `fulltext_supply` | the full text a reviewer supplies for one record, a PDF or a link: stored for every review that holds the article when none is held, a held text replaced only when asked and never when another review reads it (the replaced one kept under the refused type), a file that does not read as the paper kept only once confirmed; logged in the journal, no model called |
| `review_import` | the decisions of a review screened elsewhere: a screening export read BY COLUMN NAME (a model is asked only which column is which, and its proposal is confirmed by a person before anything is applied), matched to the corpus by DOI, PMID then normalised title, applied with their reasons, never overwriting a decision made here unless asked, and undoable (`scenario_decision_import` keeps what each row was before) |
| `review_versions` | the frozen versions of a living review: the owner freezes the review as it is (date, who, the PRISMA card's answer, the included and the relevant ids, the written brief, the threshold), once and never rewritten (`review_version`); listed and read by any member. It keeps the ids of every record it held and of its studies, for `prisma_update` |
| `prisma_update` | the PRISMA 2020 diagram of an updated review: a frozen version against the review of now. The studies of the version and those no longer included with why, the flow of the records it did not hold, the studies included since among those it held, the total, which is the PRISMA card's; each record counted once by the card's rules, record by record. Drawn by `review`'s layout as SVG, PNG and Word |
| `bulk_screening` | the corpus filters on a record's own properties (abstract, language, full text), counted in one statement, and the bulk exclusion by a rule: set-based, one transaction, the PRISMA reason and the author recorded, never over a reviewer's decision or a double-blind vote (a pre-screening step in double-blind), refused when the count confirmed has changed, and undoable batch by batch (`screening_bulk_action`, `screening_bulk_prior`) |
| `screening_stop` | when a reviewer screening alone can stop: the order of the queue (`learned_score` first), 200 exclusions in a row or the hypergeometric recall test of Callaghan and Müller-Hansen (95% of the queue's studies, 95% confidence), and the stop itself, one undoable batch of `bulk_screening` that PRISMA reports as excluded by an automation tool |
| `subsets` | narrowing a corpus by cluster or by concept, written as exclusions on the scenario's own links (so PRISMA and every extraction see it), previewed, exported and undoable |
| `evidence` | evidence brief (structured, LLM, PDF), evidence gaps |
| `report` | the evidence brief as a citable document: inline citations, numbered references, figures, no LLM call of its own |
| `assistant` | `/ask/stream/filtered` and the scenario RAG (`/user-scenarios/{id}/rag`), over one `retrieve` and one `prompt_blocks`; `/ask` and `/ask/stream` were deleted (WP-31) |
| `questions` | the questions asked of a scenario, kept with their scope, date and sources, exportable, and able to propose a change to the scenario |
| `variables` | variables and model spec from the evidence, per-language localisation, and the **targeted extraction of the epidemiological parameters** (`params_mentioned`, `_parameter_candidate_articles`, `extract_epidemic_observations`, `merge_epidemic_observations`, `/epidemic-parameters/{candidates,extract}`) |
| `model_spec` | spec proposals, validation, outcome templates, edits, the change report |
| `actions` | recommended actions |
| `model_data` | dataset table, validation against the template, public data connectors, upload, auto-fetch, synthetic data |
| `seir` | SEIR projection, observed data, calibration |
| `situation_reports` | ReliefWeb tables, budget, ingestion and listing |
| `model_training` | training jobs, demo seed, training, comparison, run, prediction, export, monitoring (the stored monitor of a model, `model_monitor_runs`: computed once a day by the worker and by `POST /scenarios/{id}/model/monitor/run`, served with its date and its history) |
| `scheduled_jobs` | the jobs the API runs once a day by itself, at an hour of Geneva (`*_SCHEDULE_AT`): the living review, the day of each forecast, the model monitor, the alert digests. The background worker looks every minute (`run_due_jobs`, from `_enrichment_cycle`) and runs what is due in a thread of its own; each run is a row of `scheduled_job_run` (start, end, new papers, links, error, who ran it), and a run of the schedule takes the day's lock, one row per (job, scenario, day) under a unique partial index, so that two processes, a restart or the old crontab never run a day twice; the status of one scenario's watch (`/user-scenarios/{id}/living-review/status`), its owner's switch (`PUT /user-scenarios/{id}/living-watch`, `living_watch`), and the server's (`/admin/monitor`, `scheduled`). The living review is PubMed alone every night and the review's full search once a week (`full_search_due`, `LIVING_REVIEW_FULL_SEARCH_DAY`), never over the nightly backup (`backup_window_wait_s`) |
| `forecasts` | the forecast workspace (runbook section 31): a forecast is a place, its feeds and the services it watches (`forecasts`, `forecast_services`), made from a template (Geneva's respiratory season: the FOPH's lab-confirmed influenza cases of the canton and Sentinella consultations as public stand-ins for the services' counts, which await their data agreement; wastewater and weather as predictors); each feed fetched at most once a day and kept as versions (`forecast_feed_fetches`); a run a day per forecast, kept as it was made (`forecast_runs`: quantiles, seasonal baseline, alert levels, phase, model, the version of every series read, what moved since the day before); the scores of every candidate on past seasons and the gate against the seasonal baseline (`forecast_backtests`); the arithmetic is `forecast_engine.py`, pure; the season of a service with every forecast made in it as it was made (`/forecasts/{id}/season`) and the decision log, each entry tied to the run and levels it answered (`forecast_decisions`); the six questions of the evidence, L1 to L6, each tied to a review whose answer (its model design, parameters, thresholds, papers) is kept as versions, one in use and recorded in every run, a changed one proposed and never applied alone (`forecast_questions`, `forecast_question_versions`). the services' own counts, uploaded under the data agreement only as aggregated counts (a date and a value), kept as versions of a feed of their own, deletable by their owner, every access to a forecast that holds them logged (`forecast_data_access`). `/forecasts`, `/forecast-templates`; a user key sees its own forecasts and those shared with it. The screens (Today, Season, Decisions, Evidence, Data, Model, Setup, Sharing, and the services' entry `#ops`) are `frontend/src/components/forecast/`, behind the preview `forecast` (`#ops` opens for any key a forecast is shared with) |
| `forecast_sharing` | who shares a forecast and who hears of its levels (runbook section 31): viewers read it, deciders also log decisions, everything else stays its owner's (`forecast_members`); invitations as links `#invite=lrf_...`, their token kept as its SHA-256 only, answered by the reviews' two open invitation routes (`forecast_invitations`); an email to each address that asked (`forecast_subscriptions`) after a run whose levels changed, levels only, with a link to `#ops` and a signed link that unsubscribes without a key, each one kept sent, failed or not sent (`forecast_notifications`) |
| `diseases` | one key per disease, decided when the extraction is read, so one infection worded six ways pools once |
| `codebook` | the label codebook of the extraction (up to three levels per sheet), applied at read time, never rewritten into the stored extraction |
| `extraction_review` | accept, edit or reject each extracted observation, per reviewer, stored apart from the extraction |
| `geography` | a study's place resolved to a country and a NUTS region; the Eurostat NUTS list (`/geo/nuts/*`) |
| `extraction` | the structured extraction in the shape of the partners' data extraction template: one row per observation, each with its quote, read once per paper |
| `pooling` | pooled estimates across the relevant corpus: random-effects proportions per codebook label, odds ratios, heterogeneity. One estimate combines ONE outcome (what the rows count, read against the review's outcome vocabulary), one kind of row (a rate, or the make-up of the samples) and one disease, and counts a study once (the reports a reviewer called companions are folded into one). The settings (which rows, which diseases, the minimum number of studies) are stored on the scenario and read by the panel, the evidence brief, the extraction report and the exports alike |
| `extraction_report` | the report of the structured extraction, as Markdown, Word or PDF, from one document model |
| `rob_tools` | the risk-of-bias tools: RoB 2 (randomised trials), ROBINS-I (a non-randomised study of an intervention), ROBINS-E (an observational study of an exposure), Newcastle-Ottawa (secondary, its stars never an overall judgement) and the JBI prevalence checklist, with their domains, their signalling questions and their own algorithms. Pure: no call, no database |
| `risk_of_bias` | the appraisal of every included study with ONE of those tools, chosen from the design of the study and what the review asks: the model answers each question with a justification and a quote checked against the text, a reviewer validates or changes it, the overall judgement is computed by the tool's algorithm and a human override is kept with its reason. A pass never rewrites what a person judged |
| `extraction_items` | what the papers report, item by item, as files: the papers that report an item of the extraction view's cards, or not, with their values (`/extraction/coverage/export`) |
| `extraction_templates` | a review's own Excel extraction template (runbook section 32): the workbook uploaded (`extraction_templates`), read without a model (the header row, an instruction under it or in its comment or an instructions sheet, the drop-down lists, the record columns filled from the article), corrected by the reviewer before anything is paid; one call per relevant paper, every value with its quote checked against the paper, cached per template and paper (`template_extractions`), a run carried to its end by the background worker; the reviewers' own file given back filled, with LiteRev's evidence and papers sheets |
| `grid_summary` | what a review's own grid says, column by column, over every relevant paper read with it, for the analysis step: the values side by side with their quotes, a median and a range only when a column reads as one number per paper in one unit, the repeated values counted; descriptive, nothing pooled, no model |
| `variables_of_interest` | the register of variables of interest: one list of what a review asks of every paper, with its coverage, crosstabs and exports |
| `codebook_reader` | reading a partner's codebook annex as they wrote it (Word, PDF, spreadsheet), and showing what was understood before anything is applied |
| `outputs` | the completeness contract: what a finished scenario should hold, and whether it does (`/outputs`) |
| `costs` | what one call of each paid action costs before it is made (`GET /costs/per-call`): the average prompt and answer of that kind's calls over 30 days in `llm_usage` on the model its role answers with now, priced from the ceiling's table, or a typical call when fewer than 20 were metered; the interface prices the review's paid outputs once, under its next action (`lib/reviewCost.ts`), multiplies it by the calls a button makes to show the estimate beside it in the expert mode (`CostHint`), and asks before an action only from 1 $ up (`lib/spendConfirm.ts`) |
| `admin` | the owner's monitor, limits and memory snapshot (`/admin/monitor`, `/admin/limits`, `/admin/memory/tracemalloc`), the users and their keys, the owners of the scenarios, behind the admin key |

Two rules keep the package cycle-free: a module only imports **from the modules
before it** at module level, and a reference to a later module is a lazy
`from .later import name` inside the function that needs it. The startup DDL of each
module runs when it is imported,
so the order of `api.MODULES` is also the DDL order, unchanged from the single
file. Tests patch a helper with `patch_app(monkeypatch, name, value)`
(tests/conftest.py), which sets it on every module that binds the name - patching
`main.X` alone no longer reaches the callers.

Think of the routes as functional modules:

```mermaid
graph LR
    subgraph Ingest_Search[Corpus and Search]
        S1[/search-strategy, scoring question, facet preview/]
        S2[/user-scenarios CRUD + folders/]
        S3[/populate + /pipeline live ingest & scoring/]
        S4[/corpus/stats, fulltext-stats, by-year/named/]
    end
    subgraph RAG[RAG assistant]
        R1[/ask/stream/filtered/]
        R2[/user-scenarios/id/rag/]
    end
    subgraph Review[Systematic review]
        V1[/prisma 4-stage funnel/]
        V2[/articles/aid/screen + double-blind, kappa/]
        V3[/pico/extract, pico-bulk/]
        V4[/evidence-brief generate/status/llm/pdf/]
    end
    subgraph Analyze[Analysis & modeling]
        A1[/clustering, poll=true while it runs/]
        A2[/knowledge-graph/]
        A3[/variables generate/validate/]
        A4[/model spec/data/train/run/predict/monitor/]
        A5[/recommended-actions/]
    end
    subgraph Live[Situational data]
        T1[/terrain/meteo, geo, epidemic, demographics, .../]
    end
```

**Startup (`api.schema_boot.startup_event`, run by the app's `lifespan` in
`api/core.py`).** Runs `SELECT 1`, then in a background thread builds performance
indexes - including the pgvector **HNSW** approximate-nearest-neighbor index on
`document_chunk.embedding` (so semantic search stays fast; the hand-built duplicate
`document_chunk_embedding_hnsw` is dropped once this one is valid, `DUPLICATE_INDEXES`), and the partial indexes
whose predicates are the background worker's own selections (`worker_indexes`), all
`CONCURRENTLY IF NOT EXISTS`, so no write waits for a build. It also **recovers orphaned
jobs**: any scenario left `running`/`starting` from a previous process (threads die on
restart) is reset or auto-relaunched, and a permanent enrichment worker runs one
`_enrichment_cycle` every 30 s: the Europe PMC abstract backfill (free, with or without an
OpenAI key), then, with the key, the embedding of pending chunks and the PICO batch. Its
PICO batch (`background_pico_sql`) takes only the articles relevant to at least one
scenario (the shared gate, with each scenario's own threshold): a whole corpus is
summarized only by an explicit `POST /pico/extract` with `scope=all`. The schema is
created and extended by idempotent DDL run at import time, before the server serves:
`schema_boot.ensure_startup_schema()` (one statement per transaction, a failure recorded
in `/health` `schema.ok`; an `ADD COLUMN IF NOT EXISTS` whose columns all exist is not sent,
and the others wait at most 5 s for their table, `STARTUP_DDL_LOCK_TIMEOUT`, so a start
during the nightly `pg_dump` is not held), then the few modules that still create their own tables at
import (e.g. `_ensure_user_scenarios_table`). No route creates a table or a column.

**One family of routes.** Every scenario's routes live under `/user-scenarios/{id}/*`
(and `/scenarios/{id}/*` for the older settings, model and SEIR routes). The built-in
scenarios of the GESICA catalogue had a second family, `/gesica/...`: thin forwarders to
the same handlers, the catalogue's list, detail and corpus (`api/gesica.py`), their
English rendering (`gesica_i18n.py`), and a 307 from any other old path
(`api/gesica_routes.py`). All of it was removed on 7 November 2026, with the access rule
that let every key read a built-in and only the master key change it: a scenario is its
owner's, and a user key reaches no other (`api/core.py`, `scenario_refusal`). The living
review's trigger kept its role under a name of its own, `POST /living-review/trigger`.
The three aliases of WP-16 that remain (`/pico`, `/screening`, `/clustering/status`,
each a 307 to the route that remains, relative for nginx's `/api/` prefix) live in
`api/scenarios.py` (`REDIRECTED_ALIASES`).

**The background-job pattern.** Expensive work runs in daemon threads tracked by
in-memory dicts keyed by `scenario_id`: `_RERANK_JOBS`, `_BRIEF_GENERATION_JOBS`,
`_VARIABLES_GENERATION_JOBS`, `_SPEC_PROPOSAL_JOBS`, `_ACTIONS_JOBS`,
`_MODEL_TRAIN_JOBS` (plus a locked `_user_scenario_pipeline_jobs`). A `POST`
checks for an active job (returns `already_running` if so), sets
`JOBS[id] = {status: "running"}`, spawns `threading.Thread(target=_run,
daemon=True)`, and returns `{status: "started"}`. `_run` overwrites the entry with
`{status: "done"}` or `{status: "error"}` (the `try/except` is essential - a
crashed thread must not leave a job stuck at `running` forever). A matching
`GET .../status` just returns the dict. Because state is in memory, jobs are lost
on restart - which is exactly why startup re-launches orphans.

**Key cross-cutting helpers:**
- **`_build_where(filters)`** (`api.search`) - turns a filters dict into a parameterized
  SQL `WHERE` fragment for `literature_document`. Normalizes legacy
  `project_context` values to `literev`, and (post-migration) rewrites a
  `scenario_type` filter into an `EXISTS (… article_scenarios …)` membership check
  instead of a plain column match. Used by the local half of a scenario's
  search (`_search_local_doc_ids`).
- **`_get_above_threshold_articles(scenario_id, threshold)`** (`api.relevance`) - the
  canonical "relevant subset" query. Joins `article_scenarios`, drops excluded
  papers, and keeps rows that are `included` **or** whose
  `COALESCE(similarity_score, 0) >= threshold`. Feeds the briefs and the model.
- **`_llm_lang_directive(lang)`** (`api.documents`) - appends "respond entirely in
  FR/EN" to LLM prompts. **French is the default.**
- **The screening status of a review** - every read goes through
  `scenario_store.screening_status_sql`, which reads the link
  (`article_scenarios.screening_status`) and nothing else: the `COALESCE` with the global
  column let a decision taken in one review move the corpus of every other. Every write
  goes through `_write_ars_screening()`, on the link only (Migration 2, §8).
- **The key gate** (`api.core.access_refusal`, before the router) - since 31 October 2026
  every route but `/health` needs a key in the `X-API-Key` header: the master key
  (`WRITE_API_KEY`) sees everything, a user key (`lrk_...`, issued from `#admin`) sees the
  shared library and its own scenarios (docs/ops-runbook.md, section 22).
  `require_api_key`, attached to the mutating endpoints via `Depends(...)`, then asks for
  a valid key again; `require_admin_key` guards `/admin/*` with `X-Admin-Key`.

**Other cross-cutting facts:** in-memory **rate limiting** (600/min per IP in
general; 30/min per IP on the expensive paths in `EXPENSIVE_PATHS`: `/ask*`, the two
`/rag`, the SEIR projection, the strategy and scoring-question
translations, the recommended actions, the three article exports and the epidemiological
parameter candidates (cached per corpus fingerprint, a cold scan costs seconds); plus one ceiling
for the whole process on those same paths, `RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN`, 120/min
by default, which a request carrying the write key is not counted in. `/search` is
deliberately NOT one of them, since the search page fires several per keystroke);
Pydantic models are used for the request bodies only (`AskIn`, `DocumentIn`,
`UserScenarioIn`, …), since most endpoints take path/query params.

**Written once.** A rule that several modules need lives in one place, and the others
import it rather than copy it (a copy is how two counters come to disagree). The shared
helpers that exist today:

- `api.scenario_store`: the relevance gate (`relevant_gate_sql`, `relevant_gate_tail_sql`,
  `in_gate_sql`), the relevance order (`relevance_order_sql`), the review's screening
  status (`screening_status_sql`, `reviewer_decision_sql`), the text held
  (`has_abstract_sql`, `has_fulltext_chunk_sql`, `FULLTEXT_CHUNK_TYPES`,
  `fulltext_settled_sql`), the threshold (`_get_scenario_threshold`,
  `threshold_chosen_sql`), the stale scores (`scores_stale_sql`), the card counts
  (`scenario_counts_sql`), the corpus that moved (`mark_corpus_moved`,
  `FREE_CACHE_RESET`) and what a deleted scenario leaves behind
  (`SCENARIO_CHILD_TABLES`, `delete_scenario_children`);
- `api.concept_gaps`: what a gap between two concepts is (`is_gap`), read by the gap map,
  the Evidence tab's matrix, the concept map and the living-review alert, and the counts
  they read it on (`axis_supports`, `pair_counts`, `mentioned_together`);
- `api.concept_table`: a scenario's concepts as it reads them, its synonyms applied
  (`concept_frame_sql`, `concept_filter_sql`, `scenario_synonyms`);
- `api.search.FEDERATION_SOURCES`: the databases a search federates, in one tuple;
- `api.search.LIVE_PANEL_SOURCES`: the live panel's sources and the federation source each
  previews, in one tuple;
- `api.sources`: the request and the reading of each source the live panel shares with the
  populate, one page at a time, its retries passed in by the populate (`fetch_pubmed`,
  `fetch_openalex`, `fetch_crossref`, `fetch_europepmc`, `parse_pubmed`, `parse_openalex`,
  `parse_crossref`, `parse_europepmc`, `openalex_abstract`), PubMed's two halves that the
  populate calls apart to fetch only what the library lacks (`pubmed_esearch`,
  `pubmed_efetch`), and how authors are stored (`stored_authors`);
- `api.core`: `EXPENSIVE_PATHS` (the paths of the expensive rate limit), `redact_keys`
  (every logged or stored error text), `register_job_registry` (the expiry of job
  records), `access_refusal` (the key gate);
- `api.sources.openalex_params`: every OpenAlex call's parameters, the key included;
- `api.extraction.needs_extraction_sql`: the SQL twin of `_needs_extraction`;
- `api.digest.corpus_digest`: the whole relevant subset, aggregated for every generator;
- `llm_usage.model_for`: which model does which job;
- `env_files.load_env`: the one loader of the env files.

`tests/test_the_docs_count_what_the_code_holds.py` checks that each name above exists.

---

## 6. Frontend map

A lean React 19 + Vite + TypeScript + Tailwind SPA. Deliberately minimal: **no
router**, **no charting library** (charts are hand-built SVG/Tailwind), and a
**hand-rolled i18n** (no i18n dependency). The shell, its header and the search page are
`frontend/src/App.tsx` (about 2,000 lines), with the search page's results, progress and
sub-queries in `frontend/src/components/search/`; the Scenarios and Library pages have a module
each (the Library, `?tab=stats`, was called Corpus until 6 November 2026).
The scenario page is a shell, `frontend/src/components/ScenarioDetailPage.tsx` (about 560
lines), over one module per tab and section under `frontend/src/components/scenario/`, the
largest `frontend/src/components/scenario/review/CorpusSection.tsx` (about 1,200 lines), with
what the tabs share in `scenario/shared.tsx`, `scenario/palettes.ts` and
`scenario/sharedValues.ts` (WP-37). The API client `frontend/src/lib/api.ts` (about 7,700
lines) and the panels of `frontend/src/components/` hold the rest.

```mermaid
graph TD
    Main[main.tsx] --> LP[LanguageProvider]
    LP --> EB[ErrorBoundary]
    EB --> App[App.tsx - shell + tab state]
    App --> Search[Search view - inline]
    App --> Scenarios[ScenariosView.tsx - list + folders]
    App -.->|lazy| Terrain[TerrainView.tsx - banner + 7 feeds]
    App -.->|lazy| Stats[StatsView.tsx - corpus]
    Scenarios -.->|lazy| SDP[ScenarioDetailPage.tsx]
    SDP --> Rev[scenario/review: corpus / PRISMA / screening]
    SDP --> Evi[scenario/evidence: brief + PICO table + extraction]
    SDP --> Rep[scenario/SituationReportsSection]
    SDP --> Asst[scenario/RagSection: RAG - streaming]
    SDP --> Viz[scenario/viz: clustering + knowledge graph]
    SDP -.->|lazy| Var[scenario/model: data + SEIR + predictive model]
    SDP --> Qry[scenario: queries / enrichment / alerts]
```

- **Shell (`App.tsx`).** Holds the four main views via a plain
  `activeTab` state (`"search" | "scenarios" | "stats" | "terrain"`) and a
  header tab bar - no URL routing. Without a stored key, or with a refused one, it
  shows only the **access key screen** (`AccessKeyScreen.tsx`): every route needs a key
  since 31 October 2026. The key, the master key or a user key, is kept in
  local/sessionStorage (never in the bundle). The owner's monitor opens with `#admin`
  and its own key.
- **`ScenarioDetailPage.tsx`.** The scenario workspace: nine sections
  (`review`, `evidence`, `reports`, `assistant`, `viz`, `variables`, `queries`,
  `enrichment`, `alerts`; `variables` only for a predictive scenario) chosen by an
  `activeSection` state, each wrapped in its
  own `ErrorBoundary` so one crashing panel can't take down the page. Several
  sections have nested sub-tabs (e.g. review → corpus / PRISMA / screening;
  evidence → brief / PICO table; viz → clustering / knowledge graph). Each tab is a
  module under `components/scenario/` (`review/`, `evidence/`, `viz/`, `model/`, and one
  file for each tab of one section).
- **Code splitting (WP-37, audit A0-09, A9-22).** The entry chunk holds the shell, the
  search page and the scenario list, about 190 kB where it was 996 kB. The Library page, the
  field data, the scenario page and its predictive tab are `React.lazy` chunks, fetched when
  first opened behind a `Suspense` that shows the page's own loading state; a review scenario
  never fetches the predictive tab. The two locale dictionaries are a chunk of their own,
  still read at start (`vite.config.ts`). A tab left open across a deploy asks for chunks the
  deploy removed: it reloads once (`lib/staleChunk.ts`).
- **API layer (`lib/api.ts`).** One typed module wrapping `fetch`. Base URL is
  `import.meta.env.VITE_API_BASE_URL ?? "/api"` - **relative `/api`** by default,
  so it just works behind nginx. A `safeFetch` wrapper retries transient errors
  (429/502/503/504). The write key is attached as the **`X-API-Key`** header via
  `authHeaders()`. A `scenarioBase(id)` helper gives every scenario the
  `/user-scenarios` prefix. Functions cover every area:
  `createUserScenario`, `populateUserScenario`, `fetchScenarioCorpus`,
  `screenArticle`, `fetchScenarioPrisma`, `extractPicoBatch`,
  `generateEvidenceBrief`, `askScenarioRagStreamFiltered` (SSE),
  `fetchScenarioClustering`, `trainModel`, the seven `fetchTerrain*` feeds, etc.
- **i18n (`i18n/`).** `LanguageProvider.tsx` + `locales/fr.ts` + `locales/en.ts`.
  FR/EN are nested dictionary objects; `t("nav.search")` does a dotted-path lookup
  and falls back to French. A standalone **`currentLang()`** (reads
  `localStorage["literev-lang"]`, then browser language, then `fr`) is importable
  outside React - `lib/api.ts` uses it to thread the language into every call
  (`?lang=` on GETs, `lang:` in POST bodies), so the backend's LLM answers come
  back in the user's language, and `safeFetch` sends it as the `X-LiteRev-Lang`
  header on every call to the API, so its refusals and status messages do too. **Default language: French.**

---

### 6a. Frontend tests
- **Unit (vitest + Testing Library, jsdom)** - `npm test` in `frontend/`; files sit
  next to the code (`src/**/*.test.ts(x)`, setup in `src/test/setup.ts`). They cover
  the pure search helpers (`src/lib/searchText.ts`: combined query text, facet kind
  detection, display names), the API client (`safeFetch` retries, URL building, admin
  key header, status → message), the locale files (identical keys and `{placeholders}`
  in French and English), the language provider and the error boundary.
- **Browser smoke (Playwright)** - `frontend/e2e/smoke.spec.ts`, configuration in
  `frontend/playwright.config.ts` (serves `dist/` with `vite preview`, `/api` proxied
  to the API). It is run by `scripts/smoke_e2e.py`, which boots the real API on a
  throwaway database with one seeded scenario: scenario list + language toggle,
  scenario page (header, corpus, PRISMA, clustering), and a two-facet search on the
  local corpus whose saved scenario carries the AND. CI runs both on every pull
  request; see `docs/ops-runbook.md` §8.
- **Demo video (Playwright)** - `frontend/demo/tour.spec.ts`, configuration in
  `frontend/playwright.demo.config.ts`: not a test but a recording. `scripts/demo_video.py`
  films the live site read-only (`--base-url`, `--scenario`; a guard in the browser aborts
  every request that is not a read), or boots the API on a throwaway database with a
  synthetic corpus; the tour walks the whole pipeline and `scripts/demo_render.py` turns
  the screenshots into the narrated video in `docs/demo/`, which the Demo video workflow
  can commit; see `docs/demo-video.md`.

## 7. Deploy & ops

**Pipeline (GitHub Actions → SSH → `deploy.sh`).** `.github/workflows/deploy.yml`:
- On every PR **and** push to `main`: a **CI** job (`Build & checks`, Ubuntu 24.04, a
  PostgreSQL 14 service with pgvector, the version production runs) compiles the backend,
  scripts and tools (`python -m compileall`), lints them (`ruff check api tests scripts`),
  checks that `requirements.txt` resolves to the versions frozen in `constraints.txt`,
  runs the whole `pytest` suite in the environment of `requirements-dev.txt` at those
  versions, fails on a skip whose reason `tests/skip_reasons.txt` does not hold
  (`scripts/check_skips.py`), prints a `pip-audit` report (report only), then builds the
  frontend (`npm ci`, `npm run build`), lints it (`npm run lint`), runs its unit tests
  (`npm test`) and the browser smoke test (`scripts/smoke_e2e.py`, Playwright, on a
  throwaway database). On a push to `main` it keeps the `dist/` it built and tested,
  stamped with its commit.
- On push to `main` only: a **deploy** job writes the keys kept in the GitHub environment
  "production" into the server's env file, copies the frontend CI built to the server,
  SSHes to it and runs `deploy.sh` on the commit CI tested (`DEPLOY_SHA`), then a smoke
  test: `/health` read by
  `scripts/check_health.py` (status, database and `schema.ok`), and
  `/corpus/fulltext-stats` with the master key. When that smoke test fails, the job runs
  `deploy.sh --rollback`.
- Two other workflows: `server-command.yml` (manual: a logged one-off command on the
  server, in the environment "production-admin") and `demo-video.yml` (the demo video,
  docs/demo-video.md).

```mermaid
graph LR
    PR[push to main] --> CI[CI: compile, lint, tests, frontend, browser smoke]
    CI --> SSH[SSH to app-01]
    SSH --> D[deploy.sh DEPLOY_SHA]
    D --> D1[git: the tested commit]
    D1 --> D2[compileall]
    D2 --> D3[pip install -c constraints.txt]
    D3 --> D4[frontend: CI's build, else built here]
    D4 --> D5[alembic upgrade - non-blocking]
    D5 --> D6[atomic frontend switch]
    D6 --> D7[nginx snippets]
    D7 --> D8[systemctl restart + /health wait]
    D8 --> SMOKE[smoke test: health + corpus stats]
    SMOKE -->|fails| RB[deploy.sh --rollback]
```

`deploy.sh` is written to be safe: a step that fails before the restart puts back the code
and dependencies the running API was started on; the frontend switch is **atomic** (the
old build is kept as `.prev` for rollback and moved into place in one `mv`); an API that
falls, or stays silent for 10 minutes after the restart, brings the version before back.
Alembic is best-effort (the boot DDL guarantees the schema even if a migration is
skipped). The build deliberately does **not** inject any API key into the bundle. The
details, and the steps in order, are in the header of `deploy.sh` and in
docs/ops-runbook.md, section 24.

**Infrastructure - two Hetzner hosts on a private network:**

| Host | Role |
|------|------|
| `literev-app-01` (62.238.39.50) | FastAPI (`literev-api` systemd on `:8000`) + nginx + static frontend (`/var/www/literev-frontend`) |
| `literev-db-01` (private `10.10.1.10`) | PostgreSQL 14 + pgvector |

The app reaches the DB over the **private** network (`10.10.1.10:5432`); the DB is
not on the public internet. Repo source lives at `/opt/literev-api`.

- **TLS / nginx** - nginx terminates HTTPS for `literev-scenario.com` (certbot
  auto-renew), serves the static frontend, and reverse-proxies `/api/*` to
  `127.0.0.1:8000` (stripping the prefix). The nginx site config lives on the
  server, not in the repo; `deploy.sh` writes the upload limit, the compression and the
  security-header snippets beside it (docs/INFRASTRUCTURE.md).
- **Configuration and keys** - which file the service reads, which key lives where
  (the server's env file, the GitHub environments) and how to check one without seeing
  it: docs/ops-runbook.md, section 10 ("Keys: where each one lives"). Every name the
  code reads is in `.env.example`.
- **Ops runbook** - server-side procedures (issue/renew TLS, rotate
  `WRITE_API_KEY` and the OpenAI key, cap the OpenAI budget, list empty scenarios,
  verify a deploy) live in **`docs/ops-runbook.md`**. Infra/CI details are in
  `INFRASTRUCTURE.md`.

---

## 8. Two finished migrations

Membership and screening moved from *per-document* to *per-(scenario, document)*. Both
plans are finished and archived; only the two legacy columns remain in the schema.

- **Migration 1 - `scenario_type` → `article_scenarios` membership.** A document's
  scenario used to be a single value, `literature_document.scenario_type` ("Way A",
  ingestion membership). The scored many-to-many `article_scenarios` ("Way B") replaced
  it, so a paper belongs to every scenario it is relevant to. A backfill (Alembic
  `a7c3e1b9d2f4`) inserted the missing `article_scenarios` rows from `scenario_type`
  (with `similarity_score = NULL`, which never counts as "relevant"), making Way B a
  strict superset, verified in production (0 emptied scenarios). Every read path uses
  `article_scenarios`; the last reader of `scenario_type`, the alert digests, stopped
  reading it on 4 November 2026. The column is written only when a caller of
  `POST /documents` passes it. Details: `docs/archive/scenario-type-migration.md`.

- **Migration 2 - per-scenario `screening_status`.** A screening decision used to be a
  single global value on `literature_document`, so excluding a paper in scenario A
  excluded it everywhere. Columns on `article_scenarios`
  (`screening_status`/`reason`/`notes`/`screened_at`, Alembic `c8d4e2f1a9b3`) hold the
  decision per scenario. Every write goes to the link only (`_write_ars_screening`),
  every read reads the link only (`screening_status_sql`), and the decisions that lived
  only on the global column were copied onto the links once per database
  (`schema_boot._backfill_ars_screening_from_document`). The global column, written and read
  by nothing after that, was dropped at startup on 16 December 2026, once per database and
  after the copy (`schema_boot._drop_legacy_screening_status`), with the index
  `ix_litdoc_scenario_type`. Details: `docs/archive/screening-status-per-scenario-migration.md`.

> **Net state:** the app behaves per-scenario for both membership and screening.
> `literature_document.screening_status` and the index on `scenario_type` were dropped on
> 16 December 2026. `literature_document.scenario_type` stays, read by no request, since a
> caller of `POST /documents` may still write it.
