# Definition of done, and the figures to re-measure

Every work package passes this gate before it merges, and every merge is followed by the
production check. The point is that each change is proven to improve something and to keep
working, not merely to land.

## Before the pull request opens

1. Each finding closed by the package has its pinning test, named in the appendix, in the
   PR. A finding without a test stays open.
2. The full suite runs green locally against the CI-faithful environment (one pytest process
   at a time on the shared test database; the integration tests truncate its tables).
3. `tests/test_no_em_dashes.py` passes; the locale parity test passes for any string change.
4. For a performance package, the PR body carries the before and after figures: the route
   times from the sweep script, the `EXPLAIN (ANALYZE, BUFFERS)` of any query touched, the
   payload sizes, and for frontend work the network-idle time and transferred bytes from
   the walk script.
5. For a package that adds a column or a table, the DDL lives in `api/schema_boot.py`'s
   startup list (never in a worker thread) and `tests/test_fresh_db_bootstrap.py` is
   extended.
6. For a package that changes a paid path, the PR body states the model calls per
   article or per run before and after, and the test asserts the count with a fake client.

## Merge discipline

- Merge only when production is idle: `GET /api/activity` reports `count: 0`, and no
  partner session is scheduled. Every merge restarts the API.
- One package per pull request; no drive-by fixes from another package, so a rollback is
  one revert.
- The branch is restarted from `main` after each merge.

## After the deploy: the production check

Run within thirty minutes of the deploy, from the audit tools kept in `data/` and the
scratchpad scripts (`sweep.py`, `walk.mjs`), both read-only:

1. `/api/health`: `status: ok`, `schema.ok: true`, `uptime_s` consistent with the deploy,
   `rss_mb` noted (baseline on the morning of the audit: 793 MB two minutes after a
   restart, 2,360 MB after days of use).
2. The sweep over the 121 read routes on the two reference scenarios: no 5xx, no call over
   3 s outside the agreed list below, no default call over 1 MB.
3. The walk: home and scenario page, both themes and phone width: network idle under the
   targets below, 0 console errors, 0 failed requests.
4. The package's own acceptance test from its "Done when" line, executed by hand on
   production (for example `?limit=100000` answering 422 after WP-01).
5. If anything regressed: revert the merge the same hour, then fix forward.

## Targets per route, measured on 28 October and expected after the named package

| Route (COVID 41k unless stated) | 28 October | Target | Package |
|---|---|---|---|
| `GET .../corpus` default | 109 MB, 17 s | at most 200 rows, under 1 s | WP-01 |
| `GET /filters-options` | 141 KB, 6 to 17 s | replaced by `year-bounds`, under 100 ms | WP-14 |
| `GET /user-scenarios` | 264 KB, 3.5 to 7 s | under 60 KB, under 500 ms | WP-14 |
| `GET .../embedding-status` | 5 to 10 s | under 1 s | WP-14 |
| `GET /corpus/fulltext-stats` | 29 MB, 44 s | under 1 MB, under 2 s | WP-16 |
| `GET /corpus/stats/by-year/named` | 40 s | under 2 s warm | WP-16 |
| `GET /corpus/stats` | 4.3 s | under 1 s warm | WP-16 |
| `GET .../variables-of-interest` | 7.7 s | under 2 s | WP-18 |
| `GET .../epidemic-parameters/candidates` | 5 s | under 1 s warm | WP-18 |
| `GET .../threshold-curve` | 3.5 s | under 1 s | WP-18 |
| `GET .../extraction/report` (HPAI) | 4.9 s | under 2 s | WP-18 |
| `GET .../knowledge-graph` | 4 MB, 3.2 s | under 1 MB compressed, under 2 s | WP-15, WP-19 |
| `GET .../seir/projection` | 4.3 s | under 1 s cached | WP-12 |
| Home page, network idle | 9 to 20 s, 1.5 MB | under 3 s, under 400 KB | WP-14, WP-15, WP-37 |
| Scenario page, network idle | 13 to 16 s, 2.4 MB | under 5 s, under 800 KB | WP-14, WP-15, WP-26 |
| Unnamed buttons on the scenario page | 200 | 0 | WP-24 |
| Horizontal overflow at 390 px | yes, both pages | no | WP-24 |
| `rss_mb` after a week | 2,360 MB | within 300 MB of the post-restart value | WP-19 |

Agreed list of calls that may legitimately exceed 3 s after the plan: none on a default
call. A forced recompute (clustering, knowledge graph, brief) runs in the background and
answers `started`.

## Counts to re-run at the end (WP-40)

| Measure | 28 October | Target |
|---|---|---|
| ruff findings | 432 | 0 with the configured rule set |
| eslint errors | 144 | 0 |
| vulture at 80 percent | 7 | 0 |
| functions with cyclomatic complexity 33 or more | 30 | under 10 |
| functions over 150 lines | 33 | under 10, none over 500 |
| structurally identical function pairs | 3 | 0 |
| module-level SQL f-strings reading runtime state | 1 | 0 |
| in-memory job dictionaries without expiry | 7 | 0 |
| polling loops outside `pollJob` | 7 | 0 |
| unreferenced exports in `api.ts` | 88 | 0 |
| entry chunk, raw | 862 kB | under 300 kB |
| test files rendering `App` or the search form | 0 | at least 4 |
