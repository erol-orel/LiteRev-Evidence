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
> - **Rerank** - a second, more precise model that re-orders an already-shortlisted
>   set of results (here: Cohere).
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
graph, and even derive candidate variables for a predictive model. GESICA (an
emergency-medical-services use case) rides on the exact same engine - its
`/gesica/*` endpoints just forward to the generic scenario code.

---

## 2. High-level architecture

Four layers: the **browser** (React SPA), **nginx** (TLS + reverse proxy that adds
the public `/api` prefix), the **FastAPI** backend (the `api` package behind `main.py`, on uvicorn),
and the **data + external services** it depends on.

```mermaid
graph TD
    U[Browser: React SPA] -->|HTTPS, calls /api/*| N[nginx: TLS + reverse proxy]
    N -->|strips /api, proxies to localhost:8000| A[FastAPI app - api package, main:app on uvicorn]
    A -->|SQL + vector search| DB[(PostgreSQL 15 + pgvector)]
    A -->|embeddings + chat| OAI[OpenAI API]
    A -->|rerank| CO[Cohere API]
    A -->|fetch papers| LIT[Literature sources: PubMed, OpenAlex, Crossref, EuropePMC, preprints]
    A -->|live context| TER[Terrain feeds: Open-Meteo, geo, epidemic, ...]
```

- **Browser** - a single-page React app (Vite build) served as static files. It
  talks only to `/api` (relative), so it works on any host/TLS setup.
- **nginx** - terminates HTTPS for `literev-scenario.com`, serves the static
  frontend, and reverse-proxies `/api/*` to the backend, removing the `/api`
  prefix. (So `localhost:8000` has **no** `/api` - that prefix is nginx-only.
  This matters when you `curl` the backend directly on the server.)
- **FastAPI (`api/` package, `main.py` entry point)** - the entire backend: ~21k
  lines in 32 domain modules (§5), 157 routes, no ORM, no task queue. Runs under uvicorn as the `literev-api` systemd service on
  `localhost:8000`.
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
- **Cohere** - reranking (`rerank-v3.5`), optional (no-op without the key).
- **Literature sources** - public APIs queried live when building a corpus.
- **Terrain feeds** - live situational data (weather, geo, epidemic signals…)
  for the "Terrain" dashboard.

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
        text scenario_type "legacy single-scenario (Way A)"
        text screening_status "global; being moved per-scenario"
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
        bigint document_id PK
        text scenario_id PK "= user_scenarios.id (soft)"
        float similarity_score "cosine; NULL = unscored"
        float rerank_score
        text screening_status "per-scenario (new home)"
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
  tag stamped at ingestion (see §8). `screening_status` here is the *global*
  include/exclude decision, currently being migrated to per-scenario.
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
  register, the assistant, the corpus tab, PRISMA and GESICA included. A downloaded
  text that is not the paper (a landing page, a login wall, the abstract alone) is
  never stored (`api/fulltext_check.py`); one that reads as a paper (sections,
  references, a paper's length) is kept even when neither its title nor its abstract
  is in it (another language or version of the record), logged `unconfirmed`; one
  stored before is relabelled `fulltext_refused`, kept, read by nothing.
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
  `(document_id, scenario_id)`. It carries the *scored membership*
  (`similarity_score`, `rerank_score`), the **per-scenario screening decision**
  (`screening_status`/`reason`/`notes`/`screened_at`), and clustering
  (`cluster_id`, `cluster_label`). The link to `user_scenarios` is by convention
  (`scenario_id = user_scenarios.id`), not a hard DB foreign key.
- **`user_scenarios`** - one row per scenario: its `query`, search `mode`,
  `filters` (JSONB), and pipeline bookkeeping (`populate_status`,
  `pipeline_status`, `article_count`…). GESICA's built-in scenarios live here too
  (`is_system = TRUE`), which is why the GESICA and user paths can share one
  implementation.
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
  and the rebuild (`POST /pipeline`) to the launchers and down to every pipeline
  step: cluster summaries, evidence brief, variables and model specification,
  recommended actions (a pipeline step of its own) are all produced in that
  language, so no tab generates anything at its first opening. The clustering and
  knowledge-graph caches are rebuilt at each corpus build and otherwise kept for
  30 days (`VIZ_CACHE_TTL_S`), not 24 h: an expiry only re-ran a 40 s computation
  in front of the user the day after the build.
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
  and relaunches the searches and pipelines a restart
  interrupted, in the language they were started in (`pipeline_lang`,
  `RESUME_ON_STARTUP`), for NEW scenarios only: never through a full pipeline
  (`pipeline_done_at`) and created less than `RELAUNCH_NEW_SCENARIO_HOURS` (48) ago.
  Those of an existing scenario are marked interrupted, leave `/activity`, and are
  relaunched from the scenario's card.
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
  study. The observations join the quality-weighted pool (`seir_model.pool_weighted`),
  so the value served to the model is a mean of real studies, each one clickable. A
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
  The built-in (GESICA) catalogue is stored in French; `gesica_i18n.py` carries
  its English titles, descriptions and recommended actions, applied by the list
  and detail endpoints when `lang=en`. Status labels and messages that the
  interface shows raw (model monitor, generators, living review) follow `lang`
  too. PICO fields are extracted once per article in the article's language and
  are not translated per toggle.

> **Schema note (real, worth knowing):** the DDL is split across `schema.sql`
> (`literature_document`, `document_chunk`, `article_scenarios`, `llm_usage`,
> `document_search`, `alembic_version`), the startup DDL of `api/schema_boot.py`
> (`STARTUP_SCHEMA`, run when the module is imported: `article_scenarios` again for a
> database built without `schema.sql`, `scenario_settings`, the tables of the source
> cache, the resume cursor, the alerts, the questions, the NUTS regions, ReliefWeb and
> the predictive half, and the columns of the other modules), a few modules that still
> create their own tables at import (`user_scenarios` and its folders in `scenarios`,
> `learning`, `additions`, `review_import`, `extraction_review`, the double-blind
> registry), and Alembic. Every one of them runs before the first request: no route
> writes DDL (WP-17). `article_scenarios` was long created by no file of the repo (it was
> hand-applied on the production DB, see `archive/AUDIT_REPORT.md`): treat the *live*
> DB as the source of truth for the columns it carries.

---

## 4. Request / data flow

Three concrete journeys.

### 4a. A search (which really creates a scenario)

Counter-intuitively, the "Search" tab does **not** call a one-shot `/search`
endpoint. In the UI, running a search **creates a scenario and populates its
corpus** - so every search becomes a reusable, screenable corpus. (The raw
`POST /search` endpoint still exists - hybrid keyword+vector over the whole
corpus - and is used internally / by the deploy smoke test.)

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
`article_scenarios` (via `_write_ars_screening`) and, for now, also keeps the
global `literature_document.screening_status` in sync (a transitional dual-write,
see §8). PRISMA counts and the "relevant" subset then reflect that decision.

```mermaid
sequenceDiagram
    participant B as Browser
    participant API as FastAPI
    participant DB as Postgres

    B->>API: GET /user-scenarios/{id}/corpus
    API->>DB: JOIN article_scenarios, COALESCE(per-scenario, global) screening
    API-->>B: corpus with similarity_score + screening badges
    B->>API: POST /user-scenarios/{id}/articles/{aid}/screen (included/excluded)
    API->>DB: UPDATE article_scenarios (screening_status, reason, notes)
    API->>DB: UPDATE literature_document (global, transitional)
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
| `core` | env loading, `DB_URL`/`engine`, the FastAPI `app`, its middleware (gzip compression, rate limiting, CORS, the four security headers), `require_api_key`, OpenAI quota cooldown, `_msg`/`_norm_lang`, `_job_is_active`, the expiry of finished job records (`register_job_registry`, `prune_finished_jobs`), `log_rss` |
| `documents` | `DocumentIn`/`ChunkIn`, resilient embeddings, `sanitize_db_text`, quality score, document detail and evidence summary, quality recompute |
| `scenario_store` | `_get_user_scenario_or_404`, `_get_scenario_threshold` (the lookups every domain needs) |
| `schema_boot` | the startup DDL (`STARTUP_SCHEMA`, every table and column a request reads), the performance indexes, `startup_event` (run by the app's lifespan) and the background enrichment worker |
| `system` | `/health`, `/llm-usage` |
| `search` | Boolean parsing and SQL, lexical matching, multi-facet corpus membership, PRISMA identification figures, duplicate SQL, search strategy and facet preview |
| `sources` | live fetchers and parsers of the literature sources, federated search, `_ingest_doc_direct`, `/sources/health` |
| `corpus` | corpus and full-text statistics, the year bounds of the library (`/corpus/year-bounds`), maintenance, embed-pending, deduplication status |
| `enrichment` | batch PICO / metadata / full-text enrichment and its status |
| `gesica` | catalogue metadata, stats, listing, detail and corpus of built-in scenarios, `_get_scenario_name` |
| `terrain` | `/terrain/*` field data |
| `living_review` | living review status, run and trigger |
| `clustering` | clustering jobs, UMAP/HDBSCAN core (UMAP in a process of its own, `api/umap_projection.py`, outside `api.MODULES`), visualisation cache, per-language summaries, endpoints |
| `knowledge_graph` | the article similarity network, and the **concept map**: typed concepts per article (`concepts_json`, normalised once by the LLM in both languages), co-occurrence links, chains, evidence gaps, `/concept-graph` |
| `double_blind` | double-blind decisions, conflicts, Cohen's kappa; the queue follows `learned_score` once a model is trained |
| `learning` | the queue learns from the decisions: after them, a logistic regression on the scenario's decided articles (stored embeddings, read in binary, else TF-IDF) scores every article (`article_scenarios.learned_score`), `scenario_learning` keeps its state, `/learned-ranking` reports what it still expects and the below-threshold articles it would include. In the background a scenario retrains at most once per 30 s, not at all when nothing it reads changed, and its matrix is kept in memory between two retrainings |
| `review_import` | the decisions of a review screened elsewhere: a screening export read BY COLUMN NAME (a model is asked only which column is which, and its proposal is confirmed by a person before anything is applied), matched to the corpus by DOI, PMID then normalised title, applied with their reasons, never overwriting a decision made here unless asked, and undoable (`scenario_decision_import` keeps what each row was before) |
| `additions` | papers added by hand from uploaded files (PDF read with pdftotext and completed from Crossref; RIS, BibTeX, nbib, CSV, Excel parsed here): the same ingestion as a search result, a link to the scenario remembered in `scenario_additions` (a later search keeps it, `_set_scenario_corpus`; the PRISMA card counts it, `kept_added_links`), optional inclusion by hand, the cosine scoring started at once |
| `alerts` | alert subscriptions, digests, SMTP |
| `scenarios` | `user_scenarios` DDL, CRUD, folders, detail, corpus endpoint, populate/pipeline launchers and job dicts, counts, activity, embedding status, model status |
| `pipeline` | `_run_user_scenario_populate`, `_run_user_scenario_full_pipeline`, the full-pipeline endpoint |
| `relevance` | semantic scoring, Cohere cross-encoder rerank, `scenario_settings`, `_get_above_threshold_articles`, rerank and settings endpoints, corpus rebuild, chunk backfill |
| `exports` | the relevant articles of a scenario, or a subset, as a file: csv, xlsx, ris, bibtex, json, md (`/relevant/export` and the subset exports; pure generator formatters, rows streamed from one snapshot, the workbook written to a spooled file) |
| `variables` | variables and model spec from the evidence, per-language localisation, and the **targeted extraction of the epidemiological parameters** (`params_mentioned`, `_parameter_candidate_articles`, `extract_epidemic_observations`, `merge_epidemic_observations`, `/epidemic-parameters/{candidates,extract}`) |
| `review` | screening progress, PRISMA flow, PICO stats / bulk / per article, per-article screening |
| `evidence` | evidence brief (structured, LLM, PDF) |
| `assistant` | `/ask/stream/filtered` and the scenario RAG (`/user-scenarios/{id}/rag`), over one `retrieve` and one `prompt_blocks`; `/ask` and `/ask/stream` were deleted (WP-31) |
| `digest` | `corpus_digest`: the whole-corpus aggregation in SQL (no LLM, no sampling) that every generator writes over, plus `digest_to_prompt` and `digest_coverage_note` |
| `model_spec` | spec proposals, validation, outcome templates, edits |
| `actions` | recommended actions |
| `model_data` | dataset table, validation against the template, public data connectors, upload, auto-fetch, synthetic data |
| `seir` | SEIR projection, observed data, calibration |
| `situation_reports` | ReliefWeb tables, budget, ingestion and listing |
| `model_training` | training jobs, demo seed, training, comparison, run, prediction, export, monitoring |
| `gesica_routes` | the `/gesica/*` forwarders and the URL aliases |
| `admin` | the owner's monitor, limits and memory snapshot (`/admin/monitor`, `/admin/limits`, `/admin/memory/tracemalloc`), behind the admin key |

Two rules keep the package cycle-free: a module only imports **from the modules
before it** at module level, and a reference to a later module is a lazy
`from .later import name` at the top of the function that needs it (13 functions;
the comment says which). The startup DDL of each module runs when it is imported,
so the order of `api.MODULES` is also the DDL order, unchanged from the single
file. Tests patch a helper with `patch_app(monkeypatch, name, value)`
(tests/conftest.py), which sets it on every module that binds the name - patching
`main.X` alone no longer reaches the callers.

Think of the routes as functional modules:

```mermaid
graph LR
    subgraph Ingest_Search[Corpus and Search]
        S1[/search hybrid/]
        S2[/user-scenarios CRUD + folders/]
        S3[/populate + /pipeline live ingest & scoring/]
        S4[/corpus/stats, fulltext-stats, by-year/named/]
    end
    subgraph RAG[RAG assistant]
        R1[/ask/stream/filtered/]
        R2[/user-scenarios/id/rag + gesica forwarder/]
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
    GES[/gesica/* forwarders/] -.delegates to.-> S2 & R2 & V1 & A1
```

**Startup (`api.schema_boot.startup_event`, run by the app's `lifespan` in
`api/core.py`).** Runs `SELECT 1`, then in a background thread builds performance
indexes - including the pgvector **HNSW** approximate-nearest-neighbor index on
`document_chunk.embedding` (so semantic search stays fast), and the partial indexes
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
in `/health` `schema.ok`), then the few modules that still create their own tables at
import (e.g. `_ensure_user_scenarios_table`). No route creates a table or a column.

**The GESICA forwarders.** Every `/gesica/scenarios/{id}/*` endpoint is a thin
delegator: e.g. `POST /gesica/.../rag` is literally
`return user_scenario_rag_assistant(...)`, and `/gesica/.../prisma` →
`get_user_scenario_prisma(...)`. GESICA scenarios are just `user_scenarios` rows
with `is_system = TRUE`, so there is **one** pipeline behind both URL families.
(A few `/gesica/*` routes with genuinely GESICA-specific logic - dedup status,
dataset upload - are not forwarders.)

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
  instead of a plain column match. Used by `/search`.
- **`_get_above_threshold_articles(scenario_id, threshold)`** (`api.relevance`) - the
  canonical "relevant subset" query. Joins `article_scenarios`, drops excluded
  papers, and keeps rows that are `included` **or** whose
  `COALESCE(similarity_score, 0) >= threshold`. Feeds the briefs and the model.
- **`_llm_lang_directive(lang)`** (`api.documents`) - appends "respond entirely in
  FR/EN" to LLM prompts. **French is the default.**
- **Per-scenario screening via COALESCE** - reads everywhere use
  `COALESCE(ars.screening_status, d.screening_status)`: the per-scenario value
  wins, falling back to the global column when NULL. Writes go through
  `_write_ars_screening()` (dual-write to both, transitional). This is the read
  side of Migration 2 (§8).
- **`require_api_key`** (`api.core`) - the write-auth dependency. Reads the `X-API-Key`
  header, constant-time-compares it to `WRITE_API_KEY`, and is attached to every
  mutating endpoint via `Depends(...)`. Reads are open; writes require the key.

**Other cross-cutting facts:** in-memory **rate limiting** (600/min per IP in
general; 30/min per IP on the expensive paths in `EXPENSIVE_PATHS`: `/ask*`, the two
`/rag`, `/full-pipeline`, the SEIR projection, the strategy and scoring-question
translations, the recommended actions, the three article exports and the epidemiological
parameter candidates (cached per corpus fingerprint, a cold scan costs seconds); plus one ceiling
for the whole process on those same paths, `RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN`, 120/min
by default, which a request carrying the write key is not counted in. `/search` is
deliberately NOT one of them, since the search page fires several per keystroke);
Pydantic models are used sparingly (~10: `SearchIn`, `AskIn`, `DocumentIn`,
`UserScenarioIn`, …) since most endpoints take path/query params.

---

## 6. Frontend map

A lean React 19 + Vite + TypeScript + Tailwind SPA. Deliberately minimal: **no
router**, **no charting library** (charts are hand-built SVG/Tailwind), and a
**hand-rolled i18n** (no i18n dependency). Almost the entire UI lives in two large
files.

```mermaid
graph TD
    Main[main.tsx] --> LP[LanguageProvider]
    LP --> EB[ErrorBoundary]
    EB --> App[App.tsx - shell + tab state]
    App --> Search[Search view - inline]
    App --> Scenarios[ScenariosView - list + folders]
    App --> Terrain[TerrainView - 7 live feeds]
    App --> Stats[StatsView]
    Scenarios --> SDP[ScenarioDetailPage.tsx]
    SDP --> Rev[review: corpus / PRISMA / screening]
    SDP --> Evi[evidence: brief + PICO table]
    SDP --> Asst[assistant: RAG - streaming]
    SDP --> Viz[viz: clustering + knowledge graph]
    SDP --> Var[variables: data + predictive model]
    SDP --> Qry[queries / enrichment / alerts]
```

- **Shell (`App.tsx`).** Holds the four main views via a plain
  `activeTab` state (`"search" | "scenarios" | "stats" | "terrain"`) and a
  header tab bar - no URL routing. The **"Clé admin"** button in the header
  captures the write key with a `prompt()` and stores it in
  local/sessionStorage (never in the bundle); without it the UI is read-only.
- **`ScenarioDetailPage.tsx`.** The scenario workspace: eight sections
  (`review`, `evidence`, `assistant`, `viz`, `variables`, `queries`,
  `enrichment`, `alerts`) chosen by an `activeSection` state, each wrapped in its
  own `ErrorBoundary` so one crashing panel can't take down the page. Several
  sections have nested sub-tabs (e.g. review → corpus / PRISMA / screening;
  evidence → brief / PICO table; viz → clustering / knowledge graph).
- **API layer (`lib/api.ts`).** One typed module wrapping `fetch`. Base URL is
  `import.meta.env.VITE_API_BASE_URL ?? "/api"` - **relative `/api`** by default,
  so it just works behind nginx. A `safeFetch` wrapper retries transient errors
  (429/502/503/504). The write key is attached as the **`X-API-Key`** header via
  `authHeaders()`. A `scenarioBase(id)` helper routes to `/user-scenarios` for
  `usr-*` ids and `/gesica/scenarios` otherwise. Functions cover every area:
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
  back in the user's language. **Default language: French.**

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
- On every PR **and** push to `main`: a **CI** job (`Build & checks`) runs
  `python -m compileall` on the backend, verifies `requirements.txt` resolves to
  the versions frozen in `constraints.txt`, runs the tests in the environment of
  `requirements-dev.txt` at those same versions, and does a frontend
  `npm ci && npm run build`. `deploy.sh` installs with the same constraints.
- On push to `main` only: a **deploy** job SSHes to the server and runs
  `deploy.sh`, then a smoke test (`/health` returns `ok` and `/search` returns
  results).

```mermaid
graph LR
    PR[push to main] --> CI[CI: py compile + reqs + npm build]
    CI --> SSH[SSH to app-01]
    SSH --> D[deploy.sh]
    D --> D1[git pull + re-exec]
    D1 --> D2[compileall]
    D2 --> D3[pip install]
    D3 --> D4[alembic upgrade - non-blocking]
    D4 --> D5[npm ci + build]
    D5 --> D6[atomic nginx swap]
    D6 --> D7[systemctl restart + /health check]
    D7 --> SMOKE[smoke test: health + search]
```

`deploy.sh` (7 steps) is written to be safe: a failed frontend build **aborts**
the deploy (the live site stays intact), the frontend swap is **atomic** (the old
build is kept as `.prev` for rollback and moved into place in one `mv`), and a
failing `/health` after restart triggers an automatic frontend rollback and a
non-zero exit. Alembic is best-effort (the `_ensure_*()` boot DDL guarantees the
schema even if a migration is skipped). The build deliberately does **not** inject
any API key into the bundle.

**Infrastructure - two Hetzner hosts on a private network:**

| Host | Role |
|------|------|
| `literev-app-01` (62.238.39.50) | FastAPI (`literev-api` systemd on `:8000`) + nginx + static frontend (`/var/www/literev-frontend`) |
| `literev-db-01` (private `10.10.1.10`) | PostgreSQL 15 + pgvector |

The app reaches the DB over the **private** network (`10.10.1.10:5432`); the DB is
not on the public internet. Repo source lives at `/opt/literev-api`.

- **TLS / nginx** - nginx terminates HTTPS for `literev-scenario.com` (certbot
  auto-renew), serves the static frontend, and reverse-proxies `/api/*` to
  `localhost:8000` (stripping the prefix). The nginx site config lives on the
  server, not in the repo.
- **Env file `/etc/literev-api.env`** - holds `DB_URL`, `OPENAI_API_KEY`,
  `WRITE_API_KEY` (and optional `COHERE_API_KEY`, `CDS_API_KEY`). Loaded by the
  systemd unit; always `cp` a backup before editing, then
  `systemctl restart literev-api`.
- **Ops runbook** - server-side procedures (issue/renew TLS, rotate
  `WRITE_API_KEY` and the OpenAI key, cap the OpenAI budget, list empty scenarios,
  verify a deploy) live in **`docs/ops-runbook.md`**. Infra/CI details are in
  `INFRASTRUCTURE.md`.

---

## 8. Recent migrations & state

Two related migrations are moving membership and screening from *per-document* to
*per-(scenario, document)*. Read paths are done; the final column drops are
intentionally deferred until a soak period confirms nothing else reads the old
columns.

- **Migration 1 - `scenario_type` → `article_scenarios` membership.** Historically
  a document's scenario was a single value, `literature_document.scenario_type`
  ("Way A", ingestion membership). It's being replaced by the scored many-to-many
  `article_scenarios` ("Way B"), so a paper can belong to every scenario it's
  relevant to. A backfill (Alembic `a7c3e1b9d2f4`) inserted the missing
  `article_scenarios` rows from `scenario_type` (with `similarity_score = NULL`,
  which never counts as "relevant"), making Way B a strict superset - verified in
  production (0 emptied scenarios). All read paths and `/search`'s filter mapping
  now use `article_scenarios`. **Still pending:** document inserts still *write*
  `scenario_type` as provenance, and `DROP COLUMN scenario_type` awaits a soak.
  Details: `docs/scenario-type-migration.md`.

- **Migration 2 - per-scenario `screening_status`.** A screening decision used to
  be a single global value on `literature_document`, so excluding a paper in
  scenario A excluded it everywhere. New columns on `article_scenarios`
  (`screening_status`/`reason`/`notes`/`screened_at`, Alembic `c8d4e2f1a9b3`) hold
  the decision per scenario. Phases 1–4 shipped: writes **dual-write** (per-scenario
  + global) via `_write_ars_screening`, and reads use
  `COALESCE(ars.screening_status, d.screening_status)` (per-scenario wins, global
  fallback) across corpus, PRISMA, briefs, PICO-bulk, and the scenario RAG paths.
  **Still pending (Phase 5):** stop writing the global column and eventually
  `DROP COLUMN literature_document.screening_status`, after a soak. This migration
  was gated on Migration 1. Details:
  `docs/screening-status-per-scenario-migration.md`.

> **Net state:** the app already behaves per-scenario for both membership and
> screening; the two legacy columns are still written for safety and will be
> dropped in a later release once the soak confirms no reader depends on them.
