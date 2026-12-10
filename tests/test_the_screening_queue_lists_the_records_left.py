"""The screening queue (Lot C) reads the records left to screen one at a time: above the
threshold (a score at or over it, and an abstract) and decided by nobody in this review, in
the order of relevance. Their number is the one the next action says ("screen 48 records"):
`above_threshold` less those included or excluded among them.
"""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")


import main
from api.scenario_store import scenario_counts
from conftest import patch_app

SID = "usr-toscreen0001"
LONG = "Avian influenza A(H5N1) seroprevalence among backyard poultry keepers: a cross-sectional survey."

ROWS = [
    # (id, abstract, score, screening_status)
    (9840, LONG, 0.80, None),             # to screen, first
    (9841, LONG, 0.60, "pending"),        # to screen, second: "pending" is undecided
    (9842, LONG, 0.90, "included"),       # decided
    (9843, LONG, 0.70, "excluded"),       # decided
    (9844, None, 0.95, None),             # no abstract: judged on its title, not a candidate
    (9845, LONG, 0.30, None),             # below the threshold
    (9846, LONG, None, None),             # not scored yet
    (9847, LONG, 0.45, None),             # at the threshold: to screen, third
]


@pytest.fixture()
def corpus(db_conn, monkeypatch):
    patch_app(monkeypatch, "_maybe_autorerank", lambda *a, **k: False)
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9840 AND 9849")
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, article_count, created_at, updated_at) "
                    "VALUES (%s, 'To screen', 'h5n1', 'boolean', '{}', %s, NOW(), NOW())", (SID, len(ROWS)))
        for doc_id, abstract, score, status in ROWS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, project_context, "
                        "is_duplicate) VALUES (%s, %s, %s, 2024, 'pubmed', 'literev', false)",
                        (doc_id, f"H5N1 in backyard poultry keepers, record {doc_id}", abstract))
            cur.execute("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score, screening_status) "
                        "VALUES (%s, %s, %s, %s)", (doc_id, SID, score, status))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9840 AND 9849")
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


def _queue(**kw):
    return main.get_user_scenario_corpus(SID, limit=50, abstract_chars=None, to_screen=True, **kw)


def test_it_lists_the_undecided_records_above_the_threshold_in_the_order_of_relevance(corpus):
    got = _queue(threshold=0.45)
    assert [a["id"] for a in got["articles"]] == [9840, 9841, 9847]
    assert got["filtered_total"] == 3 and got["queue_only"] is True


def test_it_reads_no_count_of_the_whole_corpus(corpus, monkeypatch):
    """The queue shows how many records are left and nothing else: the counts of the whole
    corpus were 4.8 s of the 5.1 s of each batch on a review of 137,000 records."""
    def no_count(*a, **k):
        raise AssertionError("the queue read the counts of the whole corpus")
    patch_app(monkeypatch, "scenario_counts", no_count)
    patch_app(monkeypatch, "_corpus_distributions", no_count)
    got = _queue(threshold=0.45)
    assert got["filtered_total"] == 3 and len(got["articles"]) == 3
    assert "total" not in got and "year_distribution" not in got


def test_its_length_is_the_number_the_next_action_says(corpus):
    c = scenario_counts(SID, threshold=0.45)
    included_above = c["included"] - c["included_below"]
    assert c["above_threshold"] - c["above_excluded"] - included_above == _queue(threshold=0.45)["filtered_total"]


def test_it_follows_the_threshold_of_the_view_and_a_decision(corpus):
    assert [a["id"] for a in _queue(threshold=0.65)["articles"]] == [9840]
    with corpus.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded' "
                    "WHERE scenario_id = %s AND document_id = 9840", (SID,))
    assert [a["id"] for a in _queue(threshold=0.45)["articles"]] == [9841, 9847]


def test_without_the_flag_the_list_is_the_whole_corpus(corpus):
    got = main.get_user_scenario_corpus(SID, limit=50, abstract_chars=None, threshold=0.45)
    assert len(got["articles"]) == len(ROWS) and got.get("filtered_total") is None
