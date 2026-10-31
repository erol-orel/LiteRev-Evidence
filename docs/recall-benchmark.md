# The search recall benchmark

How many of the studies a systematic review kept does LiteRev find, from the review's
question? A figure that answers it needs a list of studies chosen by someone else than the
tool being measured, and a method that says where each missed study was lost.

## The reference sets

`benchmarks/recall/` holds eight Cochrane reviews from the CLEF eHealth Technology Assisted
Review collection (2019, Task 2; MIT licence, `benchmarks/recall/LICENSE-CLEF-TAR`). For each
review, the collection publishes the review's own Boolean search, the PMIDs it returned, the
studies kept at title and abstract screening, and those kept in the final review. The eight
are the collection's reviews on infections, vaccination and diagnosis in endemic settings, the
closest to what LiteRev is used for, across three designs:

| Review | Design | Included | Screened in | Question |
|---|---|---:|---:|---|
| CD001261 | Intervention | 22 | 72 | Vaccines for preventing typhoid fever |
| CD009069 | Intervention | 5 | 78 | Prophylactic vaccination against human papillomaviruses |
| CD010038 | Intervention | 9 | 23 | Face-to-face interventions for parents about early childhood vaccination |
| CD011787 | Qualitative | 28 | 111 | Parents' views of communication about routine childhood vaccination |
| CD008122 | Diagnostic accuracy | 57 | 272 | Rapid diagnostic tests for uncomplicated P. falciparum malaria |
| CD009593 | Diagnostic accuracy | 20 | 63 | Xpert MTB/RIF for pulmonary tuberculosis and rifampicin resistance |
| CD011420 | Diagnostic accuracy | 5 | 42 | Urine LAM for active tuberculosis in HIV-positive adults |
| CD011926 | Diagnostic accuracy | 29 | 40 | Molecular assays for neonatal sepsis |

175 included studies in all, 701 kept at screening. Each file carries its studies' PMID, and
the DOI, title and year PubMed gives for it (NCBI E-utilities, 31 October 2026), so that a
study is found whichever source brought it in. `scripts/build_recall_references.py` rebuilds
them from a clone of the collection; nothing in them is typed by hand.

## Running it

1. **Build a scenario per review**, the way the interface builds one: the strategy from the
   question, the scenario (pinned), the full pipeline. Each costs one full pipeline of LLM
   budget, so the command sends nothing without `--go`:

   ```bash
   python3 scripts/recall_benchmark.py question CD011420
   ```

   ```bash
   LITEREV_API_KEY=<a key> python3 scripts/recall_benchmark.py create CD011420 --base https://literev-scenario.com/api --go
   ```

   Or type the question that `question` prints into the search page and save the scenario by
   hand: the benchmark then measures exactly what a user gets. The question is the review's
   title, plus its primary objectives when the collection gives them (the diagnostic
   accuracy reviews).

2. **Score them once their pipelines are done**, on the server (read-only, it needs `DB_URL`):

   ```bash
   cd /opt/literev-api && set -a && . /etc/literev-api.env && set +a && .venv/bin/python scripts/recall_benchmark.py score --pair CD011420=usr-xxxx --pair CD001261=usr-yyyy --out benchmarks/results
   ```

   `--level screened_in` measures against the studies kept at screening instead of those in
   the final review.

## Reading it

Each study is followed to the furthest stage it reached:

- **library**: a record of it is in the library, by PMID, DOI or normalised title (a
  duplicate record brings the record that was kept);
- **scenario**: the scenario's search brought it in;
- **relevant**: it passes the relevance gate every extraction reads (`relevant_gate_sql`:
  the similarity threshold, the rerank threshold, an abstract, not excluded);
- **included**: a reviewer or the AI screening included it.

The recall at a stage is the share of the review's studies that reached it. The `scenario`
figure measures the search; `relevant` measures the search and the ranking together, and is
the one that bounds every extraction. A study that stopped early is listed with the stage
and the reason: not in the library (no source returned it), in the library but not in this
scenario, similarity under the threshold, no abstract, excluded. Pooled figures are given both
ways: micro (all studies together, weighted by the large reviews) and macro (the mean of the
reviews).

Every figure goes with the corpus size and the relevant subset's size: a recall of 0.95 over
40,000 records and over 400 are not the same result. The JSON report keeps what produced it:
the scenario's query, strategy and pipeline dates, the sources' counts and caps (the PRISMA
identification), the threshold in force, the commit, and the reference file's SHA-256.

## What it does not measure

- **The date window.** The reviews searched up to their own date; LiteRev searches without a
  date limit. The reference studies all lie inside the review's window, so the recall is well
  defined, but the corpus is larger than the review's and the relevant subset with it.
- **The sources.** The reviews searched MEDLINE (and other databases the collection does not
  list); LiteRev searches its own federation. A study missing from every source LiteRev
  queries is a miss of the federation, not of the ranking: the `library` stage tells them apart.
- **Precision.** The collection lists the studies a review kept, not every relevant study in
  the literature: a record the relevant subset holds that the review did not keep is not
  necessarily a false positive. The size of the relevant subset is reported for that reason,
  not a precision figure.
- **The extraction and the synthesis.** `scripts/gold_standard.py` builds the blind annotation
  set of the epidemiological parameter extraction (a stratified sample, one workbook per
  annotator, and the score); PICO extraction and the brief's claims are the next sets on the
  same pattern.

## Tests

`tests/test_the_search_recall_benchmark.py` pins the reference files (provenance, licence,
every study resolved, the included within the screened in), the parsers of the collection, the
matching by PMID, DOI and title, the stages and their reasons, the pooled figures, and the whole
read against the real schema, through the relevance gate.
