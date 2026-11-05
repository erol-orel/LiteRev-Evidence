# Handoff: structured extraction (GEOAI4EI use case)

State of production on 2026-10-12, after the full run on HPAI_last (`usr-b1e16a5d9c38`), the
scenario the Italian partner team now works from. Everything below is merged to `main` and
deployed to https://literev-scenario.com. The first version of this note described the earlier
scenario `usr-4757684f5462` (640 articles, threshold 0.30, 601 extracted on 2026-10-08); its
figures are kept below only where they still say something.

A partner-facing write-up of the same material, with the field-by-field comparison against a human
reading of one paper, is in `docs/hpai-report-italian-team.md`. Test steps are in
`docs/test-checklist.md`.

> **Checked against the code on 4 November 2026.** The figures of the run are those of 12 October
> and stay as they were. What changed since: every route needs a key, reads included
> (docs/ops-runbook.md, section 22); a paper is read up to `EXTRACTION_MAX_CHARS` characters,
> 300 000 by default and a setting of the admin panel, no longer 150 000; the report says how many
> papers were read from a cut text and how many countries its table leaves out. The defects below
> say which are fixed. The open ones are also in docs/ops-runbook.md, section 27 ("Known issues").

## Goal

Fill the partner team's Excel extraction template (`DATA_Extraction_Template_scenario_xxxx.xlsx`) from
the literature: exposure and transmission, KAP, sex and gender (T2.4), One Health hazard, host and
environment (T4.5, T4.6), health-system capacity indicators.

The template file is **not in the repository**, and there is no spreadsheet of any kind tracked here.
The column titles in `api/extraction.py` were transcribed by hand from the partner file, so the export
cannot be diffed against the real template from this checkout. Getting the file is a prerequisite for
that check.

## The run, as it stands

Scenario `usr-b1e16a5d9c38` (HPAI_last), exhaustive search of 2026-10-12, threshold 0.5201 on the
similarity of the title and abstract, extraction version 1. Papers were read up to
150 000 characters, the limit of the day (300 000 by default since, `EXTRACTION_MAX_CHARS`).

| | |
|---|---|
| Corpus | 17 510 articles (1 820 without an abstract) |
| Relevant | 1 075 |
| Extracted | 1 072 (426 from full text, 646 from abstract) |
| Observations | 14 908 |
| Quote located in the source | 13 848 (92.9%) |
| Given up after 3 attempts | 0 |
| Read through the condensed retry | 3 |
| Extracted but zero observations | 55 |
| Text cut at the 150 000 character limit | 14 |
| Reviewed by a human | 0 |
| Rows carrying a codebook label | 36% |
| Stamped with model and prompt | 1 040; 32 come from the 2026-10-08 run, inherited through the shared article rows |

Yield is a median of 22 rows per full-text paper (max 120) against
6 per abstract-only paper. Rows by sheet: human_exp 5 690 (772 papers), animal 5 080 (673 papers), human_susc 2 162 (481 papers), env 1 955 (501 papers), vector 21 (17 papers).

**The corpus is on target.** 89.5% of the rows carry an avian influenza label (H5N1 above
all), 5.9% another influenza, 0.2% COVID-19, against about 39% avian and 19%
COVID-19 on the earlier scenario. The `disease` field is free text with 567 distinct
spellings; pooling reads it through `api/diseases.py` (one key per disease, A(H5N1) however it is
spelt), and the CSV and the dataset carry that `disease_key` on each row. Nothing has been human-reviewed: every figure is the model's
unchecked reading.

## What exists

| Piece | Backend | Frontend |
|---|---|---|
| Per-article extraction (map), cached in `literature_document.extraction_json` | `api/extraction.py` | `ExtractionSection.tsx` (Evidence tab, Extraction sub-tab) |
| Codebook (label normalisation at read time, never rewrites stored labels), four starter vocabularies, `mode: add` to fold one codebook into another | `api/codebook.py` | `CodebookPanel.tsx` |
| Reading a partner's codebook document (docx, xlsx, pdf, csv) into the strict table: one model call per upload, stores nothing, the reviewer approves | `api/codebook_reader.py` | `CodebookPanel.tsx` |
| Register of variables of interest: one list of what the review asks of every paper, with its denominators, a selection on any variable, a crosstab of any two, and the bill of a variable added after the reading | `api/variables_of_interest.py` | `VariablesOfInterestPanel.tsx`, `SelectionBar.tsx`, `CrosstabPanel.tsx` |
| What a scenario should hold and whether it does: one declaration of every output, read over SQL (no model call, nothing written), each one ready, partial, stale, missing, without object, outside this scenario's nature or unmeasured, with what it costs to rebuild. A reading that fails loses its own rows, not the panel. The same list rebuilds what is missing without searching, spending only what the pressed button authorises | `api/outputs.py` | `ReadinessStrip.tsx` (above the tabs) |
| Exports of what the register shows: its map, the crossed grid as the matrix with its axis totals, and the papers a selection keeps (six formats, no key, writes nothing) | `api/variables_of_interest.py`, `api/subsets.py` | `ExportButton.tsx` |
| Disease names (one key per disease at read time: A(H5N1) for HPAI H5N1, influenza A(H5N1), H5N1...; other diseases as written) | `api/diseases.py` | `PooledPanel.tsx` (Disease column, with the spellings each pool merged) |
| Reviewer decisions (accept, edit, reject, clear; Cohen's kappa) in table `extraction_review` | `api/extraction_review.py` | `ObservationPanel.tsx`, `ReviewSummaryCard.tsx` |
| Pooled estimates (logit, DerSimonian-Laird, Hartung-Knapp CI, prediction interval, min 3 studies; rows that split one sample, 142 men and 81 women among 225 of one disease, are marked in the proportions and left out of the odds ratios) | `api/pooling.py` | `PooledPanel.tsx` (forest plots) |
| Report as Markdown, Word, PDF | `api/extraction_report.py` | download buttons |
| Country and NUTS region of each study (`geo_nuts` table, Eurostat CSV import) | `api/geography.py` | `GeographyPanel.tsx` |
| Source text drawer ("View in the paper") | `/user-scenarios/{sid}/articles/{aid}/text` | `SourceTextDrawer.tsx` |
| Assistant gets the structured block | `api/assistant.py` | n/a |

### What one call returns

Three blocks, and nothing else: a study-level `ref` record of 11 fields (description, article_type,
study_start, study_end, location, notes_geo, risk_pop, positive, percent_positive, math_model,
model_type), 10 strict boolean `coverage` flags (sex_gender, age, occupation, kap_risk_perception, ppe,
vaccination, human_testing, animal_host, environment, vector), and a list of observations.

A stored observation has 15 keys: sheet, transmission_mode, disease, group, covariate, value, descr,
notes, n_cases, pop_risk, original_name, page_section, source_kind, quote, quote_verified. The model
supplies 14; `quote_verified` is computed by the code.

`sheet` is enforced to one of human_susc, human_exp, env, animal, vector, and a row with any other
sheet or with an empty covariate is dropped. `source_kind` is enforced to table, figure or text.
`article_type` is constrained by the prompt but not enforced by the parser. There is no confidence
field anywhere in the stack; provenance is per observation (quote, page or section, source kind,
original label, quote-found flag) and per article (version, source, truncated, n_chars, extracted_at).

### Endpoints

Reads, any valid key (the master key, or a user key on its own scenario):

    GET  /user-scenarios/{sid}/extraction/status
    GET  /user-scenarios/{sid}/extraction/coverage
    GET  /user-scenarios/{sid}/extraction/coverage/export
    GET  /user-scenarios/{sid}/extraction/articles
    GET  /user-scenarios/{sid}/extraction/pooled
    GET  /user-scenarios/{sid}/extraction/geography
    GET  /user-scenarios/{sid}/extraction/report
    GET  /user-scenarios/{sid}/extraction/export
    GET  /user-scenarios/{sid}/extraction/dataset
    GET  /user-scenarios/{sid}/extraction/review/summary
    GET  /user-scenarios/{sid}/articles/{aid}/extraction
    GET  /user-scenarios/{sid}/articles/{aid}/text
    GET  /user-scenarios/{sid}/codebook
    GET  /user-scenarios/{sid}/codebook/export
    GET  /user-scenarios/{sid}/codebook/unmapped
    GET  /codebook/templates
    GET  /user-scenarios/{sid}/variables-of-interest
    GET  /user-scenarios/{sid}/variables-of-interest/crosstab
    GET  /user-scenarios/{sid}/variables-of-interest/export
    GET  /user-scenarios/{sid}/variables-of-interest/crosstab/export
    GET  /user-scenarios/{sid}/variables-of-interest/model-evidence
    GET  /user-scenarios/{sid}/outputs                    (what it should hold, and what it holds)
    GET  /user-scenarios/{sid}/outputs/rebuild/status
    GET  /user-scenarios/{sid}/extraction/variable-gap
    GET  /geo/nuts/status
    GET  /geo/resolve

Writes, the master key or the owner's user key (`require_api_key`):

    POST   /user-scenarios/{sid}/extraction/run
    POST   /user-scenarios/{sid}/outputs/rebuild     (?spend=free|one_call|one_pass, never searches)
    POST   /user-scenarios/{sid}/articles/{aid}/extraction/review
    POST   /user-scenarios/{sid}/articles/{aid}/extraction/review/bulk
    PUT    /user-scenarios/{sid}/codebook            ("mode": "add" folds into what is there)
    POST   /user-scenarios/{sid}/codebook/import
    POST   /user-scenarios/{sid}/codebook/read       (proposes from a document, stores nothing)
    POST   /user-scenarios/{sid}/codebook/template/{key}
    POST   /user-scenarios/{sid}/codebook/synonym
    DELETE /user-scenarios/{sid}/codebook
    POST   /user-scenarios/{sid}/extraction/run?new_variables=true
    POST   /geo/nuts/import

## Rules to keep (also in CLAUDE.md)

- No em dash (U+2014) anywhere; `tests/test_no_em_dashes.py` fails CI on the first one.
- Every extraction reads ALL relevant papers (map once, cache on the row; reduce in SQL). Caps default
  to 0. `EXTRACTION_MAX_ARTICLES == 0` is pinned in `tests/test_full_corpus_digest.py`.
- `main.py` re-exports every module of `api/` into one namespace: a later module overrides a
  same-named top-level name there. Keep names unique. `tests/test_namespace.py` guards it (a
  `to_markdown` clash already broke CI once).
- CI runs Python 3.10: no backslash and no same-quote reuse inside an f-string field.
- i18n: `frontend/src/i18n/locales/{fr,en}.ts` need identical keys and identical `{placeholders}`.
- Tailwind opacity classes like `/3` and `/8` are invalid.
- Every merge to `main` deploys and restarts the API, cutting searches, pipelines and extraction runs
  in flight. Never merge during a presentation or a run.
- Integration tests run on a throwaway database the session creates next to the one `DB_URL`
  names, and drop it at the end (WP-36): still never point `DB_URL` at a server whose data
  matters.

## Running it

Server (root@literev-app-01), API on localhost:8000, key in `/etc/literev-api.env` (`WRITE_API_KEY`):

    curl -X POST "http://localhost:8000/user-scenarios/usr-b1e16a5d9c38/extraction/run" -H "X-API-Key: <key>"
    curl -H "X-API-Key: <key>" http://localhost:8000/user-scenarios/usr-b1e16a5d9c38/extraction/status

Add `?max_articles=5` for a trial. A full run costs model credits. In the browser, the access key
screen asks for a key before anything shows; a user key acts on its own scenarios only.

Note: a paper is read ONCE (docs/ops-runbook.md, section 19). It is extracted when the outcome of its
full text is definitive (a text stored, or the full-text step settled that none will come); until then
it waits, and the run started by the button first fetches the texts it waits for. A source that did not
answer settles nothing until it fails again six hours later (the same outage, asked again at once, is
not counted): the background worker asks it again then, and reads it. A re-run skips any
row already extracted at the current version, unless its text was cut under a smaller limit; a paper
read from its abstract is NOT read again by itself when its full text arrives later: that re-read is
`?reread_fulltext=true`, priced beforehand (`n_upgradable`, `upgrade_estimate_usd` in the status).
`?retry_given_up=true` gives back their attempts to the relevant articles given up after three
failures, once their cause is fixed. An answer cut at the 24 000-token ceiling keeps its complete rows
(`salvaged`); only one cut before its coverage, or looping, is asked once more for a condensed answer
(at most 50 rows, marked `condensed`). Each paid call first claims the article and checks it is still
relevant and still needed, so two runs never pay for the same paper and a rescore during a run never
pays for an article it dropped. A scoring question saved on a scored corpus rescores nothing: until a
full score pass answers it, the subset is the old question's, so no call is paid (a run in flight
stops, `stopped: scores_stale`; a new one answers `status: scores_stale`). A screening decision or a
threshold change during a run stops nothing: the run lists the subset once more when its list is read,
and a start asked while it runs is queued on it. A job calls an article at most once, and two read
timeouts in a row (a billed answer that did not come in time) give it up (`n_given_up_timeout`); a
connect timeout or a gateway's 504 costs the article nothing.

## Not done yet

**Blocked on a file from the partner team.** Each unblocks code that is already shipped.

- **The Annex 2 label hierarchy.** The highest-value item. 8 997 of 10 893 rows carry a label the
  default codebook cannot map, which is why only 17.4% are normalised and why most rows pool only with
  an identical spelling. Loading it relabels every stored row retroactively with **no new model call**,
  because normalisation happens at read time. Destination: `POST /user-scenarios/{sid}/codebook/import`.
  Seven of the 19 default groups (pregnancy, ethnicity, socioeconomic, climate, persistence, vector
  species, vector density) have no level-2 node at all, and a match requires one, so rows in those
  groups can never map until the hierarchy fills them.
- **The Eurostat GISCO NUTS file.** `POST /geo/nuts/import`. Never called in production:
  `/geo/nuts/status` reports source `builtin`, 42 regions. Those 42 are Germany's sixteen Länder at
  NUTS 1 and Italy's five macro-areas at NUTS 1 plus twenty-one regions at NUTS 2. No NUTS 3, no city,
  no other country. Of 601 extracted papers, 270 resolve to a country across 36 countries and exactly
  **2 carry any NUTS region**.
- **The extraction template itself**, as above.

**Needs development.**

- **Typed transmission relations for T4.6.** Transmission is an unnormalised free-text column, and the
  concept graph holds untyped co-occurrence triples with weights, not asserted predicates. On the
  comparison paper this is the one slot where LiteRev holds every fact but cannot state the chain.
- **Health system capacity is not covered at all.** No sheet, no codebook node, no `ref` column. The
  vaccination and human_testing flags mark that a paper touches the subject without carrying a value.
  Of the six template areas this is the only one genuinely absent rather than partial.
- **Accuracy has never been measured for this extraction.** `scripts/gold_standard.py` is a real
  harness (stratified sample including screen-rejected articles, blind annotation workbooks,
  inter-annotator kappa, per-field precision, recall and F1 at a 10% value tolerance, and it refuses to
  score if the screen regex changed since sampling), but it predates this work and targets the
  epidemiological parameter extraction in `api/variables.py`. Nothing in `api/` computes precision or
  recall for the structured extraction.
- **Rayyan import, LLM screening suggestion from eligibility criteria, multi-host SEIR:** genuinely
  absent in code.
- **A PubMed POST path for long queries:** absent in a narrow sense, every eutils call is a GET.

**Defects.**

- **No model identifier and no prompt fingerprint on the 32 extractions of the first run** (601 on the earlier scenario, of which these are inherited). The code stamps
  both, but the run finished about twenty-five minutes before the commit that writes them, so
  `coverage.by_model` still counts these 32 under `unknown` (it read 601 on the earlier
  scenario), and the report's method line says so. Because the extraction version did not change
  and the run endpoint has no force flag, this cannot be backfilled without a code change and a paid
  re-run.
- **14 papers had their text cut**, at 150 000 characters (192 at 60 000 on the earlier scenario).
  Fixed since: the report's limitations count the papers read from a cut text, the workbook's REF
  sheet says it per paper (`Text cut at the size limit (Y/N)`), and a paper cut under a smaller limit
  than the one in force is read again at the next run.
- **The labelled dataset download returns 0 bytes** because nothing is reviewed and the interface does
  not pass the flag for unreviewed rows.
- **`ref.first_author` was filled on 115 of 601 rows (19.1%)**, so some report citations read "? 2013".
  The first author now comes from the library's author field (`extraction._first_author`); a record
  that carries none still reads "?".
- **The pooled panel lists at most 120 groups** (`api/pooling.py`), now flagged as capped in the
  payload. On HPAI_last 2 580 labels exist and 45 reach the minimum of three studies.
- **The report's country table stops at 25** of the 41 countries. Fixed in part: the report now says
  how many countries are left out and that the Excel export lists them all.
- **The Excel export is not byte-reproducible.** Successive downloads differ by a byte or two and have
  different checksums, since openpyxl writes a zip with varying metadata. Never quote an exact size;
  say about 1.6 MB. The CSV is byte-stable.
- **Two resolver behaviours in geography.** The longest region *name* wins rather than the deepest
  level, so "Umbria, Central Italy" resolves to NUTS 1 while "Umbria" alone resolves to NUTS 2. And a
  paper naming several regions silently keeps one.

## The second scenario

`usr-54fc5e52fea5` (9 389 articles, 6 523 relevant) is the HPAI pathogen clause on its own, without
the exposure, transmission and KAP facet: its query appears verbatim inside the HPAI query. Because
`extraction_json` is cached on the shared `literature_document` row, it **already inherits 312
extracted papers and 5 900 observations at no extra cost**, and its extraction, coverage, pooled and
geography panels are already populated. Its weakness is full text: 16.8% against 95.3% for HPAI, so a
full run there would read four papers in five from abstracts alone.

`usr-5ee70446a248` (21 804 articles) is not demonstrable: a threshold of 0.60 keeps 32 papers, its
brief grades the evidence highly on those 32 with zero resolved references, and lowering the threshold
to get a credible corpus (0.50 keeps 1 002) would put PICO, metadata, full text and extraction back in
the queue and invalidate the brief.
