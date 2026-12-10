"""The relevant papers whose full text no step has looked for (api/pipeline.py, 30 November 2026).

The full-text step runs inside a full pipeline, on the relevant subset of that moment. A paper
that became relevant afterwards (a threshold chosen later, scores recomputed, a search that links
papers already in the database, an inclusion by hand) was never looked for: on production, 4,482
relevant papers of 26 reviews whose pipeline runs. Every extraction waited for them, or read them
from their abstract only.

What this file pins: the background worker looks for them, network only, a few at a time, shared
among the reviews; only the relevant ones (above the threshold or included by hand, never the
excluded nor those under it), only those never looked for (a text stored, none found or an error
are another rule's); never in a review whose pipeline is running (its own step looks for them);
at most once per pause, in a thread of its own; and the worker's cycle calls it.

Since 10 December 2026 a review that waits for its threshold is looked for too, on the relevant
set of the default threshold, after the reviews whose steps run (32,040 relevant papers of the
eight largest reviews of production were never looked for); and a paper for which no open-access
text was found is looked for again after FULLTEXT_RECHECK_NOT_FOUND_DAYS, with what a pass leaves.
"""
from __future__ import annotations

import inspect
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from api import pipeline as P
from api import schema_boot as SB

RUNS, WAITS, BUSY = "usr-ftb-runs", "usr-ftb-waits", "usr-ftb-busy"
ABSTRACT = "Outbreak of avian influenza A(H5N1) in a poultry holding. Seventeen exposed persons were followed."
# id: (review, similarity, screening status, already looked for)
PAPERS = {
    9701: (RUNS, 0.9, None, False),         # relevant, never looked for: looked for
    9702: (RUNS, 0.9, None, True),          # looked for already (none found)
    9703: (RUNS, 0.1, None, False),         # under the threshold
    9704: (RUNS, 0.95, "excluded", False),  # excluded by a reviewer
    9705: (RUNS, 0.1, "included", False),   # included by hand: looked for
    9711: (WAITS, 0.9, None, False),        # the review waits for its threshold
    9712: (WAITS, 0.9, None, False),
    9721: (BUSY, 0.9, None, False),         # its pipeline is running
}


def _clean(cur):
    for sid in (RUNS, WAITS, BUSY):
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(PAPERS),))


@pytest.fixture()
def seeded(db_conn, monkeypatch):
    # The default threshold keeps both papers of WAITS, more than the automatic limit.
    monkeypatch.setenv("PIPELINE_AUTO_ENRICH_MAX_ARTICLES", "1")
    with db_conn.cursor() as cur:
        _clean(cur)
        for sid in (RUNS, WAITS, BUSY):
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                        "VALUES (%s, 'Avian influenza', 'h5n1', 'boolean', '{}')", (sid,))
        for sid in (RUNS, BUSY):
            cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at) "
                        "VALUES (%s, 0.45, NOW())", (sid,))
        for i, (sid, score, status, looked) in PAPERS.items():
            cur.execute("INSERT INTO literature_document (id, title, abstract, authors, doi, year, source, is_duplicate, "
                        "project_context, fulltext_outcome, fulltext_checked_at) VALUES (%s, %s, %s, 'Dressler A', %s, "
                        "2026, 'pubmed', false, 'literev', %s, %s)",
                        (i, f"Paper {i}", ABSTRACT, f"10.1/{i}", "not_found" if looked else None,
                         time.strftime("%Y-%m-%d %H:%M:%S") if looked else None))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status) "
                        "VALUES (%s, %s, %s, %s)", (sid, i, score, status))
    P._user_scenario_pipeline_jobs[BUSY] = {"overall_status": "running", "heartbeat": time.time()}
    yield db_conn
    P._user_scenario_pipeline_jobs.pop(BUSY, None)
    with db_conn.cursor() as cur:
        _clean(cur)


class _Asked(list):
    """The papers a pass asked for, in order, and the workers of each download."""
    workers: list


@pytest.fixture()
def network(monkeypatch):
    """The download stubbed: the papers asked are recorded, and ours get their outcome (none found)."""
    asked = _Asked()
    asked.workers = []

    def fake(rows, progress=None, retry_recent=False, workers=None):
        asked.workers.append(workers)
        ids = [int(r["id"]) for r in rows]
        asked.extend(ids)
        mine = [i for i in ids if i in PAPERS]
        from sqlalchemy import text
        with P.engine.begin() as c:
            c.execute(text("UPDATE literature_document SET fulltext_outcome = 'not_found', fulltext_checked_at = NOW() "
                           "WHERE id = ANY(CAST(:ids AS bigint[]))"), {"ids": mine})
        return {"total": len(ids), "fetched": 0, "failed": len(ids), "errors": 0}

    monkeypatch.setattr(P, "download_fulltext", fake)
    return asked


def test_the_budget_of_a_pass_is_shared_among_the_reviews():
    assert P.fulltext_backfill_shares({"a": 5, "b": 400, "c": 0}, 100) == {"a": 5, "b": 95}
    got = P.fulltext_backfill_shares({"a": 50, "b": 50, "c": 50}, 100)
    assert sum(got.values()) == 100 and all(0 < n <= 50 for n in got.values()) and len(got) == 3
    assert P.fulltext_backfill_shares({"a": 3}, 100) == {"a": 3}
    assert P.fulltext_backfill_shares({"a": 3}, 0) == {}


def test_the_relevant_papers_never_looked_for_are_looked_for(seeded, network):
    got = P.backfill_never_looked_fulltexts(force=True, wait=True)
    mine = sorted(i for i in network if i in PAPERS)
    assert mine == [9701, 9705, 9711, 9712], \
        "relevant and never looked for, in a review whose pipeline is idle, its threshold chosen or not"
    assert got["asked"] >= 4 and got["started"] == 0 and got["rechecked"] == 0
    assert network.workers == [P.FULLTEXT_BACKFILL_WORKERS] == [10], "one download for every review, ten at once"
    assert P.FULLTEXT_BACKFILL_PER_PASS == 500
    # Looked for once: the next pass has nothing of ours left.
    network.clear()
    P.backfill_never_looked_fulltexts(force=True, wait=True)
    assert [i for i in network if i in PAPERS] == []
    # Within its pause, the worker's call does nothing.
    assert P.backfill_never_looked_fulltexts() == {"reviews": 0, "asked": 0, "fetched": 0, "rechecked": 0,
                                                   "started": 0}


def test_a_review_that_waits_for_its_threshold_comes_after_the_others(seeded, network, monkeypatch):
    monkeypatch.setattr(P, "FULLTEXT_BACKFILL_PER_PASS", 2)
    P.backfill_never_looked_fulltexts(force=True, wait=True)
    assert sorted(i for i in network if i in PAPERS) == [9701, 9705], "the review whose steps run first"
    network.clear()
    P.backfill_never_looked_fulltexts(force=True, wait=True)
    assert sorted(i for i in network if i in PAPERS) == [9711, 9712], "then the one that waits, on the default threshold"


def test_a_review_joins_once_its_pipeline_ends(seeded, network):
    P._user_scenario_pipeline_jobs.pop(BUSY, None)
    P.backfill_never_looked_fulltexts(force=True, wait=True)
    assert sorted(i for i in network if i in PAPERS) == [9701, 9705, 9711, 9712, 9721]


def test_a_paper_with_no_text_found_is_looked_for_again_after_its_pause(seeded, network):
    P.backfill_never_looked_fulltexts(force=True, wait=True)
    assert 9702 not in network, "looked for today: not again"
    network.clear()
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_checked_at = NOW() - make_interval(days => %s) "
                    "WHERE id IN (9702, 9703)", (P.FULLTEXT_RECHECK_NOT_FOUND_DAYS + 1,))
        cur.execute("UPDATE literature_document SET fulltext_outcome = 'not_found' WHERE id = 9703")
    got = P.backfill_never_looked_fulltexts(force=True, wait=True)
    assert [i for i in network if i in PAPERS] == [9702], "relevant, none found long ago; 9703 is under the threshold"
    assert got["rechecked"] >= 1
    assert P.FULLTEXT_RECHECK_NOT_FOUND_DAYS == 60


def test_the_pass_runs_in_a_thread_of_its_own(seeded, network):
    assert P.backfill_never_looked_fulltexts(force=True)["started"] == 1
    end = time.monotonic() + 30
    while P._backfill_state["running"] and time.monotonic() < end:
        time.sleep(0.05)
    assert not P._backfill_state["running"]
    assert sorted(i for i in network if i in PAPERS) == [9701, 9705, 9711, 9712]


def test_the_worker_calls_it():
    assert "backfill_never_looked_fulltexts()" in inspect.getsource(SB._enrichment_cycle)
