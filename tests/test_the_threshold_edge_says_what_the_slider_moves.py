"""The step "Records" sets the threshold, and the slider says what it moves (Lot C): the
records left to screen at the threshold tried and at the saved one, how many the move adds or
takes out, and the records on each side of the edge, nearest first. A record counts as the
screening queue counts it: not a duplicate, with an abstract, decided by nobody yet. A
decision holds whatever the threshold.
"""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")


import main
from conftest import patch_app

SID = "usr-thredge0001"
LONG = "Avian influenza A(H5N1) seroprevalence among backyard poultry keepers: a cross-sectional survey."

ROWS = [
    # (id, abstract, score, screening_status)
    (9850, LONG, 0.80, None),
    (9851, LONG, 0.62, "pending"),       # undecided
    (9852, LONG, 0.58, None),
    (9853, LONG, 0.55, "included"),      # decided: stays whatever the threshold
    (9854, LONG, 0.52, None),
    (9855, None, 0.56, None),            # no abstract: never above the threshold
    (9856, LONG, 0.48, None),
    (9857, LONG, 0.40, None),
    (9858, LONG, None, None),            # not scored: counts 0, never an example
]


@pytest.fixture()
def corpus(db_conn, monkeypatch):
    patch_app(monkeypatch, "_maybe_autorerank", lambda *a, **k: False)

    def clean(cur):
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9850 AND 9859")
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))

    with db_conn.cursor() as cur:
        clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, article_count, created_at, updated_at) "
                    "VALUES (%s, 'Edge', 'h5n1', 'boolean', '{}', %s, NOW(), NOW())", (SID, len(ROWS)))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at, "
                    "updated_at) VALUES (%s, 0.60, NOW(), NOW())", (SID,))
        for doc_id, abstract, score, status in ROWS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, project_context, "
                        "is_duplicate) VALUES (%s, %s, %s, 2024, 'pubmed', 'literev', false)",
                        (doc_id, f"H5N1 in backyard poultry keepers, record {doc_id}", abstract))
            cur.execute("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score, screening_status) "
                        "VALUES (%s, %s, %s, %s)", (doc_id, SID, score, status))
    yield db_conn
    with db_conn.cursor() as cur:
        clean(cur)


def _edge(at, n=3):
    return main.get_threshold_edge(SID, at=at, n=n)


def test_at_the_saved_threshold_nothing_moves(corpus):
    got = _edge(0.60)
    assert got["saved"] == pytest.approx(0.60) and got["saved_chosen"] is True
    assert got["to_screen"] == got["to_screen_saved"] == 2            # 9850, 9851
    assert got["entering"] == got["leaving"] == 0 and got["decided_in_band"] == 0
    assert [a["id"] for a in got["just_above"]] == [9851, 9850]       # nearest first
    assert [a["id"] for a in got["just_below"]] == [9852, 9854, 9856]
    assert not any(a["moves"] for a in got["just_above"] + got["just_below"])


def test_lowering_it_says_what_enters_and_which_decisions_hold(corpus):
    got = _edge(0.50)
    # 9852 and 9854 enter; 9853 was included by hand, 9855 has no abstract.
    assert got["entering"] == 2 and got["leaving"] == 0
    assert got["to_screen"] == got["to_screen_saved"] + 2 == 4
    assert got["decided_in_band"] == 1
    assert [(a["id"], a["moves"]) for a in got["just_above"]] == [(9854, True), (9852, True), (9851, False)]
    assert [a["id"] for a in got["just_below"]] == [9856, 9857]


def test_raising_it_says_what_leaves(corpus):
    got = _edge(0.70)
    assert got["leaving"] == 1 and got["entering"] == 0 and got["to_screen"] == 1
    assert [(a["id"], a["moves"]) for a in got["just_below"]] == [(9851, True), (9852, False), (9854, False)]
    assert [a["id"] for a in got["just_above"]] == [9850]


def test_a_record_not_scored_is_never_an_example(corpus):
    got = _edge(0.0, n=10)
    assert 9858 not in [a["id"] for a in got["just_above"] + got["just_below"]]
    assert got["just_below"] == []


def test_a_threshold_never_chosen_is_said_so(corpus):
    with corpus.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
    got = _edge(0.50)
    assert got["saved_chosen"] is False and got["saved"] == pytest.approx(0.45)
    assert got["leaving"] == 1                                         # 9856 at 0.48
