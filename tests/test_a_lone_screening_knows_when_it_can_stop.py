"""The queue of a reviewer screening alone (27 December 2026): it follows what the decisions
taught, says when reading on has stopped paying, and lists the records without an abstract,
which were in no queue while PRISMA counted them as left out.

The audit of a review of 1,258 candidates for 15 studies read them all, in the order of
similarity, although a model trained on the same decisions ranked them far better."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sklearn")

from fastapi import HTTPException

import main
from api import bulk_screening, learning, screening_stop as S
from conftest import patch_app

SID = "usr-lonestop0001"
LONG = "Emicizumab pharmacokinetics in people with haemophilia A: a population model of trough levels."
FIRST = 9_610_000
DECIDED = 240


# ── Pure ─────────────────────────────────────────────────────────────────────
def test_the_run_is_counted_from_the_last_inclusion():
    assert S.since_last_inclusion([0, 1, 0, 0, 0]) == 3
    assert S.since_last_inclusion([0, 0]) == 2 and S.since_last_inclusion([1]) == 0


def test_the_test_needs_inclusions_and_falls_as_the_exclusions_add_up():
    assert S.recall_p_value([], 100) == 1.0 and S.recall_p_value([0] * 50, 100) == 1.0
    early = [1] * 20 + [0] * 50
    late = [1] * 20 + [0] * 700
    assert S.recall_p_value(early, 1000) > 0.5
    assert S.recall_p_value(late, 1000) < S.recall_p_value(early, 1000)
    assert S.recall_p_value([1] * 20 + [0] * 950, 1000) < 0.05
    assert S.recall_p_value([1, 0], 2) == 0.0, "everything was read"


def test_an_inclusion_late_in_the_queue_puts_the_cue_back():
    calm = [1] * 20 + [0] * 900
    assert S.recall_p_value([*calm, 1, 0], 1000) > S.recall_p_value(calm, 1000)


def test_no_cue_before_the_model_learned_or_without_an_inclusion():
    kw = {"left": 10, "included": 5, "run": 900, "p_value": 0.0}
    assert S.stop_level(trained=True, **kw) == "statistical"
    assert S.stop_level(trained=False, **kw) is None
    assert S.stop_level(trained=True, **{**kw, "included": 0}) is None
    assert S.stop_level(trained=True, **{**kw, "left": 0}) is None
    assert S.stop_level(trained=True, **{**kw, "p_value": 0.4}) == "run"
    assert S.stop_level(trained=True, **{**kw, "p_value": 0.4, "run": S.RUN_CUE - 1}) is None


def test_a_stop_is_never_offered_on_a_short_run():
    """50 exclusions in a row stopped a simulated screening at 4 % of the studies."""
    assert S.RUN_CUE >= 200


# ── On a review ──────────────────────────────────────────────────────────────
def _wipe(cur):
    for t in ("scenario_reviewer", "scenario_learning", "screening_bulk_prior", "screening_bulk_action",
              "article_scenarios", "scenario_settings"):
        cur.execute(f"DELETE FROM {t} WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM literature_document WHERE id BETWEEN %s AND %s", (FIRST, FIRST + 999))
    cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


@pytest.fixture()
def queue(db_conn, monkeypatch):
    """12 studies included first, then 228 exclusions; 20 records left above the threshold, the
    least similar the likeliest; 3 without an abstract; 2 below the threshold."""
    patch_app(monkeypatch, "_maybe_autorerank", lambda *a, **k: False)
    monkeypatch.setattr(learning, "schedule_retrain", lambda *a, **k: False)   # no thread outlives a test
    with db_conn.cursor() as cur:
        _wipe(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, created_at, updated_at) "
                    "VALUES (%s, 'Lone', 'emicizumab', 'boolean', '{}', NOW(), NOW())", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at) "
                    "VALUES (%s, 0.45, NOW())", (SID,))
        cur.execute("""INSERT INTO literature_document (id, title, abstract, year, source, project_context, is_duplicate)
                       SELECT %s + g, 'Record ' || g, CASE WHEN g BETWEEN 260 AND 262 THEN NULL ELSE %s END,
                              2020, 'pubmed', 'literev', FALSE FROM generate_series(0, 264) g""", (FIRST, LONG))
        cur.execute("""INSERT INTO article_scenarios (document_id, scenario_id, similarity_score, learned_score,
                                                      screening_status, screened_at)
                       SELECT %s + g, %s, CASE WHEN g >= 263 THEN 0.2 ELSE 0.9 - g * 0.001 END,
                              CASE WHEN g < 240 THEN 0.5 ELSE 0.001 * g END,
                              CASE WHEN g < 12 THEN 'included' WHEN g < 240 THEN 'excluded' END,
                              CASE WHEN g < 240 THEN TIMESTAMP '2026-12-01' + g * INTERVAL '1 minute' END
                       FROM generate_series(0, 264) g""", (FIRST, SID))
        cur.execute("""INSERT INTO scenario_learning (scenario_id, status) VALUES (%s,
                       '{"trained": true, "n_included": 12, "n_excluded": 228}')""", (SID,))
    yield db_conn
    with db_conn.cursor() as cur:
        _wipe(cur)


def _list(**kw):
    return main.get_user_scenario_corpus(SID, limit=50, abstract_chars=None, to_screen=True, **kw)


def test_the_queue_serves_the_likeliest_first_then_the_unscored(queue):
    ids = [a["id"] - FIRST for a in _list()["articles"]]
    assert ids == list(range(259, 239, -1)), "the model's order, the reverse of the similarity here"
    with queue.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET learned_score = NULL WHERE scenario_id = %s "
                    "AND document_id = %s", (SID, FIRST + 259))
    assert _list()["articles"][-1]["id"] == FIRST + 259
    with queue.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET learned_score = NULL WHERE scenario_id = %s", (SID,))
    assert [a["id"] - FIRST for a in _list()["articles"]] == list(range(240, 260)), "the relevance before it learns"


def test_the_records_without_an_abstract_have_their_own_queue(queue):
    got = _list(no_abstract=True)
    assert sorted(a["id"] - FIRST for a in got["articles"]) == [260, 261, 262] and got["filtered_total"] == 3
    assert main.get_screening_stop(SID)["titles_left"] == 3
    main.screen_user_scenario_article(SID, FIRST + 260, "excluded")
    assert _list(no_abstract=True)["filtered_total"] == 2


def test_the_cue_counts_the_queue_and_its_decisions(queue):
    c = main.get_screening_stop(SID)
    assert (c["ordering"], c["decided"], c["included"], c["left"]) == ("learned", DECIDED, 12, 20)
    assert c["since_last_inclusion"] == 228 and c["one_reviewer"] is True
    assert c["level"] in ("run", "statistical")
    assert c["expected_left"] is not None and 0 < c["expected_left"] < 20


def test_decisions_written_together_never_make_a_run(queue):
    """An import dates everything alike: the order of its decisions is not known."""
    with queue.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET screened_at = '2026-12-01' "
                    "WHERE scenario_id = %s AND screened_at IS NOT NULL", (SID,))
    assert main.get_screening_stop(SID)["since_last_inclusion"] == 0


def test_stopping_leaves_the_rest_out_as_a_tool_and_can_be_undone(queue):
    before = main.get_user_scenario_prisma(SID, threshold=None)["title_abstract"]
    out = S.stop_screening(SID, S.ScreeningStopIn(expected=20))
    assert out["excluded"] == 20 and _list()["filtered_total"] == 0
    ta = main.get_user_scenario_prisma(SID, threshold=None)["title_abstract"]
    assert ta["excluded_by_learned_ranking"] == 20 and ta["excluded_by_reviewer"] == 228
    assert ta["removed_by_rule"] == 0 and ta["records_screened"] == before["records_screened"], (
        "screened and left out by a tool, not removed before screening")
    assert ta["complete"] is True
    assert ta["records_screened"] == ta["retained"] + ta["excluded"] + ta["not_yet_screened"]
    # No decision of the reviewer: the model learns nothing from them.
    with S.engine.connect() as conn:
        assert sum(1 for c in learning._candidates(conn, SID) if c["screening_status"] == "excluded") == 228
    back = bulk_screening.undo_bulk_exclusion(SID, out["batch_id"])
    assert back["restored"] == 20 and _list()["filtered_total"] == 20


def test_a_stop_is_refused_without_a_cue_on_another_count_or_with_two_reviewers(queue):
    with pytest.raises(HTTPException) as e:
        S.stop_screening(SID, S.ScreeningStopIn(expected=19))
    assert e.value.status_code == 409 and _list()["filtered_total"] == 20
    with queue.cursor() as cur:
        for i in (1, 2):
            cur.execute("INSERT INTO scenario_reviewer (scenario_id, reviewer_code, reviewer_index) "
                        "VALUES (%s, %s, %s)", (SID, f"R-100{i}", i))
    c = main.get_screening_stop(SID)
    assert c["one_reviewer"] is False and c["level"] is None
    with pytest.raises(HTTPException) as e:
        S.stop_screening(SID, S.ScreeningStopIn(expected=20))
    assert e.value.status_code == 409 and _list()["filtered_total"] == 20
