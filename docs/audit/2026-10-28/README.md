# LiteRev-Evidence audit, 28 October 2026: overview

## What this folder is

The deepest review of the application made so far: backend (`api/`, root modules,
scripts), frontend, tests, CI and deploy workflows, documentation, and production itself
(https://literev-scenario.com) measured read-only on the morning of 28 October 2026, at
commit `5f5e032`.

Files, in reading order:

1. `README.md` (this file): figures, the picture in one page, how to read the rest,
   the decisions only Erol can take.
2. `01_plan_urgent.md`: phases 0 and 1 of the plan, the packages to do first.
3. `02_plan_speed_and_interface.md`: phases 2 and 3, the pages and the interface.
4. `03_plan_structure.md`: phases 4 and 5, one rule written once, dead code, CI, the
   large refactors.
5. `04_definition_of_done.md`: what every package must prove before it is merged, and the
   production figures to re-measure after each deploy.
6. `findings_index.md`: every finding by severity, with its id, class, effort and title.
7. The twelve appendices (one per review, with file and line, quoted evidence, fix and
   pinning test for every finding) are in the private copy.
8. `data/`: the production sweep (121 routes, 236 calls) and the browser walk, raw.

Finding ids read `A<review>-<number>`: `A4-18` is the eighteenth finding of appendix A4.

## What this copy is

The repository is public, so this copy leaves out the
appendices and the findings of the private track (the ones that describe something to
correct before it is described in public): 74 findings, three work packages. They
were delivered to the maintainer directly and will be committed here once phases 0 and 1
are merged. Everything else, the figures, the plan and the definition of done, is here in
full.

## Headline figures

| What | Figure |
|---|---|
| Reviews | 12: eleven reading reviews by scope, one measurement review (A0) |
| Findings | 403, each with file and line |
| Severity | 1 critical, 37 high, 148 medium, 217 low |
| Effort | 322 under an hour, 73 about half a day, 8 a day or more |
| Classes | 89 bugs, 73 performance, 45 stale, 43 security, 40 cost, 39 interface, 37 duplication, 24 dead code, 13 tests and process |
| Test suite | 180 files, 2,458 items, 404 s in CI; 24 ingestion tests have never run in CI; green in one file order only |
| Production sweep | 121 read routes, 236 calls on two scenarios (41k and 8k articles); 177 answered 200 |
| Calls over 3 s | 20; the slowest 65 s, 44 s, 40 s, 17 s, 13 s |
| Payloads over 1 MB | 12; the largest 109 MB and 29 MB |
| Page load, network idle | home 9 to 20 s, scenario page 13 to 16 s, each dominated by one call |
| Code | 57,171 lines of Python, 32,380 of TypeScript, 183 test files, 42,067 lines of tests |

## The picture in one page

**Availability.** During the sweep, a read of the corpus route of the 41k-article scenario
without a `limit` parameter produced a 109 MB answer, and the second such read (through the
GESICA twin of the route) pushed the process over the memory of the 3 GB machine. The API
restarted and answered 502 for the next sixteen requests. Nothing was running at the time,
so nothing was lost. The default page size of that route is the whole corpus, and the fix
is one line on two routes (A0-01). It is the first package.

**Authorisation consistency.** A handful of routes delegate to a protected handler without
carrying its dependency, and two reads have a side effect. One-line changes each, plus a
route-table test (private track, WP-02).

**Spending without a ceiling.** The paid routes are bounded per client only, the daily token
budget is off by default and does not see streamed answers (private track, WP-03); several
paid passes never give up on a deterministic failure (A5-01, A5-02) and several run twice
per search (A1-05, A3-05, A3-07).

**Keys and logs.** Redaction is applied after truncation in a few places and not on every
logger, and one operations workflow prints more than it should (private track, WP-04).

**Bugs a reviewer meets.** Every manual rescore ends with a red "error: disabled" today
(A3-01); an import of decisions reads "In press" as an inclusion (A4-31); an abstract
fetched for a title-only record never reaches its score (A4-32); a boot-time backfill
copies old global verdicts onto new scenarios at each restart (A4-02); a changed
double-blind vote leaves the pair unsettled (A3-21); the parameter extraction button wipes
manual edits of the model spec (A6-05); the surge template's training always fails at
persistence (A6-03); a failed settings read plus an enabled Apply can overwrite the saved
thresholds (A8-03); deleting a scenario is one click with no confirmation and leaves rows
in ten tables while its pipeline continues (A9-10, A4-19).

**Speed, for cheap reasons.** Every page waits 6 to 17 s on seven scans of the whole
library to obtain two integers, the year slider's bounds (A0-03). The scenario list takes
3.5 to 7 s and repeats each strategy text three times (A0-04). The embedding status card
takes 5 to 10 s (A0-05). Nothing is compressed, neither the JSON nor the 862 kB bundle
(A0-07), and that bundle ships the whole scenario page to a visitor who only searches
(A0-09). The corpus overview rescans the library on each call and one route returns 29 MB
that no screen renders (A4-14).

**One rule, several copies.** Four RAG pipelines, two of them unused (A7-02); the
per-source fetchers written twice and answering different questions (A2-12, A2-04); "has
an abstract", "needs a PICO", "not a duplicate", "embeddable chunk" each written three to
six times (A3-09, A1-08, A1-17, A4-15); the pipeline step list written four times (A1-16);
four polling loops beside the helper written to replace them (A9-26).

**The safety net has holes of its own.** Nineteen test files drop and recreate the corpus
tables, each with its own column set, so the suite is green in exactly one file order and
24 search and ingestion tests have never run in CI (the stand-in table has no id sequence)
(A10-01, A10-02, A10-03). CI installs a hand-written package list rather than
`requirements.txt`, which itself has floors only, so CI and production resolve different
versions (A10-14, A10-41). The deploy job deploys whatever `main` is at that minute, not
the commit CI tested, and a deploy that fails half-way restores the frontend but not the
backend (A10-16, A10-17). Four of the main documents describe a backend, a CI and a deploy
that no longer exist (A10-32 to A10-34).

**Most of it is small.** Four fixes in five take under an hour. The eleven packages of
phases 0 and 1 remove every known way for a request to exhaust the process, spend without
a key, expose a key, or lose a review's data.

## How the plan is organised

Forty work packages, each one pull request on `main`, grouped in six phases:

- Phase 0, this week, hours each: bounds, authorisation consistency, a spending ceiling,
  key handling, the rescore error, pipelines that end.
- Phase 1, weeks 1 and 2: paid passes that give up correctly and run once; the live panel;
  the populate's resume and full text; review correctness; the predictive half; the
  readiness panel.
- Phase 2, week 3: the hot routes behind every page, compression, indexes, dashboard
  routes, memory.
- Phase 3, week 4: the interface: feedback on every action, state bugs, polling,
  accessibility and phone width, theme and language leaks, rendering model.
- Phase 4, weeks 5 and 6: CI gates and dependencies, dead code, predicates written once,
  RAG and fetchers consolidated, living review and alerts, deploy and operations, the
  documentation, and one real schema for the test database.
- Phase 5, after that: the structural work: the page split and lazy routes, the pipeline
  as steps, per-reviewer keys, tests for the two screens everyone crosses.

Every package names the findings it closes, the change, what proves it on production, and
the test that pins it. The appendices hold the line-level evidence and the exact test to
write. `04_definition_of_done.md` is the gate every package passes.

## Decisions only Erol can take

1. Is the assistant a public feature? If not, the four `/ask*` and two `/rag` routes take the
   key dependency and the question of a global spending ceiling becomes secondary. If yes,
   the global bucket and the daily budget (WP-03) are the brakes until per-session tokens
   exist (WP-39).
2. The value of `LLM_DAILY_TOKEN_BUDGET` in the canonical env file (the name only is written
   here). A starting point is three times the current daily spend as `/llm-usage` reports it.
3. Should the operations workflows (`server-command.yml`, the server part of `deploy.yml`)
   move to a private repository, or should this repository become private? Either answers
   that item structurally; until then WP-04 removes the log-printing options.
4. Delete the logs of the four existing "Server command (manual)" runs in the Actions tab
   (a manual click per run).
5. The Terrain tab: hide it behind a flag until real feeds exist, or keep it with an
   unmistakable "illustrative data" banner (WP-25).
6. The demo scenario: keep the seed behind an environment flag, and accept that deleting it
   on production is final (WP-12).
7. Per-reviewer keys or session tokens instead of one shared write key (WP-39, a day or
   more); until then, the key prompt becomes a password field with a "remember" choice.
8. Which packages to run with the partners' deadlines in view: nothing merges during a
   presentation, and every merge restarts the API.

## What the audit could not see

- Query plans on production: no database access from the audit environment, only HTTP. The
  performance findings quote the SQL shape, the index list and the measured times; the
  first `EXPLAIN (ANALYZE, BUFFERS)` on the ten slowest routes is part of phase 2.
- The nginx site configuration and the uvicorn bind address: not in the repository. The
  per-IP limiter's correctness, the body size, the headers and the compression all depend
  on it. The private copy says how to confirm it on the server.
- The GitHub environment protection rules and the branch protection: the API refused them.
- The cause of the memory growth from 0.8 GB to 2.4 GB resident over the process lifetime
  (A0-16): measured, not explained.
- The real behaviour of three external services under the suggested changes (NCBI's rate
  limit body, Semantic Scholar's negation syntax, OpenAI's embedding determinism), each
  marked suspected in its finding.
- Nothing was rendered by the frontend reviews beyond the six screenshots of the walk; two
  layout findings are marked suspected for that reason.
