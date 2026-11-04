# Archive

Dated audits and plans, kept for their history. Each one describes the code as it stood on
its date: many of its findings have since been fixed, and its line numbers no longer match.
For the current state read `docs/ARCHITECTURE.md`, `docs/SOURCE_LIMITS.md` and
`docs/ops-runbook.md`.

| File | Date | What it is |
|---|---|---|
| `AUDIT_REPORT.md` | 2026-06-16 | Production audit: repository, live server and database |
| `PIPELINE_AUDIT.md` | 2026-06-17 | The path of an article from search to evidence and model |
| `PAGE_AUDIT.md` | 2026-06-22 | Page-by-page runtime errors (PR #88) |
| `RETRIEVAL_AND_RAG_AUDIT.md` | 2026-06-22 | Live source retrieval and the answer pipeline |
| `SEARCH_PIPELINE_FIXES.md` | 2026-06-24 | Search page and pipeline after the OpenAI quota outage |
| `ROADMAP.md` | 2026-05-29 | Strategic and technical roadmap, version 4.0.0 (in French) |
| `scenario-type-migration.md` | 2026-06-30 | Migration 1: a scenario's membership moved from `scenario_type` to `article_scenarios`; finished, last reader gone on 2026-11-04 |
| `screening-status-per-scenario-migration.md` | 2026-06-30 | Migration 2: a screening decision moved onto the scenario's link; finished but for the column drop |
