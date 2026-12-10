"""The owner's overview of the library (api/corpus.py, `GET /library/overview`, 10 December 2026).

The Library page counted the whole library, 2.58 million records of which a quarter belong to an
existing review: its bars said 14 % of reading cards when every relevant paper of every review had
its card, and 4.7 % of full texts when the papers never looked for were all in eight reviews that
waited for their threshold. What this file pins: the overview counts the RELEVANT papers of the
existing reviews (above each review's threshold or kept by hand, never excluded, never a duplicate),
each paper once however many reviews share it; the reading card done, to do, or unreadable; the
full text held, with none to be had, never looked for, or to try again; each review with something
still waiting, and whether its threshold was chosen; the library's records, those in no review and
the links to a review that no longer exists. The route is the master key's alone
(tests/test_every_read_needs_a_key_and_a_user_sees_its_own.py).
"""
from __future__ import annotations

import json
import time

import pytest

pytest.importorskip("fastapi")

from api import corpus as C

A, B, GONE = "usr-lov-a", "usr-lov-b", "usr-lov-gone"
ABSTRACT = "Seventeen exposed persons were followed after an outbreak of avian influenza in a poultry holding. " * 2
CARD = json.dumps({"population": "poultry workers", "pico_source": "abstract"})
# A card read from the full text: one read from the abstract of a paper whose text is held since is
# to do again, once (`pico_todo_sql`).
CARD_FT = json.dumps({"population": "poultry workers", "pico_source": "fulltext"})
# id: (links [(review, similarity, status)], card, full-text outcome, a full-text chunk)
PAPERS = {
    9801: ([(A, 0.9, None), (B, 0.9, None)], CARD_FT, None, True),  # shared: counted once, text held
    9802: ([(A, 0.9, None)], CARD, "not_found", False),             # no open-access text
    9803: ([(A, 0.9, None)], None, None, False),                    # card to do, never looked for
    9804: ([(A, 0.9, None)], CARD, "error", False),                 # to try again
    9805: ([(A, 0.1, None)], None, None, False),                    # under the threshold
    9806: ([(A, 0.9, "excluded")], None, None, False),              # excluded by a reviewer
    9807: ([(B, 0.9, None)], CARD, None, False),                    # B waits for its threshold
    9808: ([(GONE, 0.9, None)], None, None, False),                 # a link to no review
}


def test_the_payload_is_shaped_from_the_rows():
    row = {k: 0 for k in C._COUNTS}
    rows = [{**row, "scenario_id": None, "chosen": None, "relevant": 10, "card_done": 7, "card_todo": 2},
            {**row, "scenario_id": "s1", "chosen": True, "relevant": 4},
            {**row, "scenario_id": "s2", "chosen": False, "relevant": 6, "ft_never": 3},
            {**row, "scenario_id": "s3", "chosen": True, "relevant": 5, "card_todo": 2}]
    got = C.shape_overview(rows, {"s2": "Second", "s3": "Third"})
    assert got["relevant"]["relevant"] == 10 and got["relevant"]["card_unreadable"] == 1
    assert [(r["name"], r["threshold_chosen"]) for r in got["reviews"]] == [("Second", False), ("Third", True)], \
        "only the reviews where something waits, the most never looked for first"


def test_one_statement_reads_each_paper_once():
    sql = C.library_overview_sql()
    assert sql.count("WITH rel AS MATERIALIZED") == 1 and "docs AS MATERIALIZED" in sql
    assert "SELECT DISTINCT document_id FROM rel" in sql
    assert ";" not in sql


@pytest.fixture()
def seeded(db_conn):
    def clean(cur):
        for sid in (A, B, GONE):
            cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(PAPERS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(PAPERS),))
    with db_conn.cursor() as cur:
        clean(cur)
        for sid, name in ((A, "Avian influenza"), (B, "Waiting review")):
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) VALUES (%s, %s, 'h5n1', 'boolean', '{}')",
                        (sid, name))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at) "
                    "VALUES (%s, 0.45, NOW())", (A,))
        for i, (links, card, outcome, chunk) in PAPERS.items():
            cur.execute("INSERT INTO literature_document (id, title, abstract, authors, doi, year, source, is_duplicate, "
                        "project_context, pico_json, fulltext_outcome, fulltext_checked_at) VALUES (%s, %s, %s, 'Dressler A', "
                        "%s, 2026, 'pubmed', false, 'literev', %s, %s, %s)",
                        (i, f"Paper {i}", ABSTRACT, f"10.1/{i}", card, outcome,
                         time.strftime("%Y-%m-%d %H:%M:%S") if outcome else None))
            if chunk:
                cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                            "VALUES (%s, 0, %s, 'fulltext_section')", (i, ABSTRACT * 3))
            for sid, score, status in links:
                cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status) "
                            "VALUES (%s, %s, %s, %s)", (sid, i, score, status))
    C.DASHBOARD_CACHE.invalidate(["overview"])
    yield db_conn
    C.DASHBOARD_CACHE.invalidate(["overview"])
    with db_conn.cursor() as cur:
        clean(cur)


def test_the_relevant_papers_of_the_reviews_are_counted_once(seeded):
    got = C._compute_library_overview()
    mine = [r for r in got["reviews"] if r["scenario_id"] in (A, B)]
    a = next(r for r in mine if r["scenario_id"] == A)
    assert (a["relevant"], a["card_done"], a["card_todo"]) == (4, 3, 1)
    assert (a["ft_held"], a["ft_none"], a["ft_never"], a["ft_retry"]) == (1, 1, 1, 1)
    assert a["threshold_chosen"] is True and a["name"] == "Avian influenza"
    b = next(r for r in mine if r["scenario_id"] == B)
    assert (b["relevant"], b["ft_held"], b["ft_never"], b["threshold_chosen"]) == (2, 1, 1, False)
    # All the reviews together: 9801 once, though both reviews hold it.
    assert got["relevant"]["relevant"] >= 5
    assert got["library"]["links_to_no_review"] >= 1
    assert got["library"]["in_no_review"] == got["library"]["documents"] - got["library"]["in_a_review"]
