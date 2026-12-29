"""A double-blind seat belongs to the key that took it, and an arbitration settles once.

- The role came from a free-text reviewer code alone: any member who knew (or read) the other
  reviewer's code could read that reviewer's votes before voting, and change or clear them;
  one key could hold both seats and agree with itself. A seat is now bound to the user key
  that registers or first votes under it (`scenario_reviewer.registered_by`): another user
  key is refused (403) on its votes, changes and reads, and one user key holds one seat
  (409). The master key acts for anyone and binds no seat.
- The other reviewer's code is shown only to the review's owner (register, conflicts), and the
  queue never carries the other reviewer's vote.
- Two first registrations at once both aimed at seat 1, and the second fell on the unique
  index as a 500: the registry is read under a per-scenario lock.
- The conflicts list kept the pairs already arbitrated, its count never reached zero, and
  arbitrating one again wrote over the full-text decision: it lists only the pairs still to
  arbitrate, and the arbitration is refused (409) without a disagreement or once full-text
  votes exist.
- An extraction-review label belongs, in its scenario, to the key that first wrote under it.
"""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi import HTTPException
from sqlalchemy import text

from api import core as C
from api import double_blind as DB
from api import extraction_review as ER
from conftest import WRITE_HEADERS as KEY
from conftest import app_client as _client

SID = "usr-seat-bound"
ALICE, BOB, OWNER = "usk-seat-alice", "usk-seat-bob", "usk-seat-owner"
DOCS = (9_330_001, 9_330_002, 9_330_003)


def _as(user_id: str | None):
    """A request as the gate leaves it: the caller it resolved (the master for None)."""
    caller = C.Caller(kind="user", user_id=user_id) if user_id else C.MASTER_CALLER
    return SimpleNamespace(state=SimpleNamespace(caller=caller))


@pytest.fixture()
def seeded(db_conn, engine, monkeypatch):
    from conftest import patch_app
    patch_app(monkeypatch, "schedule_retrain", lambda sid: True)
    DB._ensure_reviewer_registry()

    def purge(cur):
        for table in ("scenario_reviewer", "fulltext_screening", "extraction_review", "article_scenarios",
                      "scenario_settings"):
            cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))

    with db_conn.cursor() as cur:
        purge(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, owner_user_id)"
                    " VALUES (%s, 'Seats', 'avian influenza', 'boolean', '{}', %s)", (SID, OWNER))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45)", (SID,))
        for d in DOCS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context,"
                        " extraction_json) VALUES (%s, %s, 'An abstract long enough to be screened by both reviewers.', 'pubmed', 'literev',"
                        " %s::jsonb)",
                        (d, f"Paper {d}", '{"observations": [{"group": "cullers", "n_cases": 3,'
                                          ' "quote": "three cullers"}]}'))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s, %s, 0.9)", (SID, d))
    C.forget_access_cache()
    yield db_conn
    with db_conn.cursor() as cur:
        purge(cur)
    C.forget_access_cache()


def _vote(doc: int, status: str, code: str, who: str | None):
    return DB.submit_double_blind_decision(
        SID, DB.DoubleBlindDecisionIn(article_id=doc, status=status, reviewer_code=code), _as(who))


def _refused(fn, *a, **k) -> int:
    with pytest.raises(HTTPException) as e:
        fn(*a, **k)
    return e.value.status_code


# ── The seat is the key's ────────────────────────────────────────────────────

def test_another_key_cannot_vote_change_or_read_under_a_seat(seeded):
    assert _vote(DOCS[0], "included", "R-1111", ALICE)["reviewer"] == 1
    assert _refused(_vote, DOCS[1], "excluded", "R-1111", BOB) == 403
    change = DB.DoubleBlindDecisionIn(article_id=DOCS[0], status="undecided", reviewer_code="R-1111")
    assert _refused(DB.change_user_scenario_double_blind_decision, SID, change, _as(BOB)) == 403
    assert _refused(DB.get_user_scenario_my_decisions, SID, "R-1111", request=_as(BOB)) == 403
    assert _refused(DB.get_user_scenario_double_blind_queue, SID, "R-1111", request=_as(BOB)) == 403
    # Alice herself, and the master key, still can.
    assert DB.get_user_scenario_my_decisions(SID, "R-1111", request=_as(ALICE))["total"] == 1
    assert DB.get_user_scenario_my_decisions(SID, "R-1111", request=_as(None))["total"] == 1
    with seeded.cursor() as cur:
        cur.execute("SELECT reviewer_1_status FROM article_scenarios WHERE scenario_id = %s"
                    " AND document_id = %s", (SID, DOCS[0]))
        assert cur.fetchone() == ("included",), "Bob's change went through"


def test_one_user_key_holds_one_seat_and_the_master_binds_none(seeded):
    assert DB.register_user_scenario_reviewer(SID, "R-1111", request=_as(ALICE))["reviewer"] == 1
    assert _refused(DB.register_user_scenario_reviewer, SID, "R-2222", request=_as(ALICE)) == 409
    # The master key may register and vote under both codes, and binds no seat: the first
    # user key that votes under a free seat takes it.
    assert DB.register_user_scenario_reviewer(SID, "R-2222", request=_as(None))["reviewer"] == 2
    assert _vote(DOCS[0], "excluded", "R-2222", None)["reviewer"] == 2
    assert _vote(DOCS[1], "excluded", "R-2222", BOB)["reviewer"] == 2
    assert _refused(_vote, DOCS[2], "excluded", "R-2222", ALICE) == 403
    with seeded.cursor() as cur:
        cur.execute("SELECT reviewer_code, registered_by FROM scenario_reviewer WHERE scenario_id = %s"
                    " ORDER BY reviewer_index", (SID,))
        assert cur.fetchall() == [("R-1111", ALICE), ("R-2222", BOB)]


def test_a_free_seat_is_not_taken_by_the_key_that_holds_the_other(seeded):
    with seeded.cursor() as cur:
        cur.execute("INSERT INTO scenario_reviewer (scenario_id, reviewer_code, reviewer_index, registered_by)"
                    " VALUES (%s, 'R-1111', 1, %s), (%s, 'R-2222', 2, NULL)", (SID, ALICE, SID))
    assert _refused(_vote, DOCS[0], "included", "R-2222", ALICE) == 409


def test_the_other_reviewers_code_is_shown_to_the_owner_only(seeded):
    _vote(DOCS[0], "included", "R-1111", ALICE)
    _vote(DOCS[0], "excluded", "R-2222", BOB)
    reg = DB.register_user_scenario_reviewer(SID, "R-1111", request=_as(ALICE))
    assert reg["registered"] == {1: "R-1111"}, "Bob's code was disclosed to Alice"
    # Since 29 December 2026 the disagreements are the owner's alone, who arbitrates them.
    assert pytest.raises(HTTPException, DB.get_user_scenario_conflicts, SID,
                         request=_as(ALICE)).value.status_code == 403
    rows = DB.get_user_scenario_conflicts(SID, request=_as(OWNER))
    assert [(r["reviewer_1_code"], r["reviewer_2_code"]) for r in rows] == [("R-1111", "R-2222")]
    # A third code is refused without naming the two seated ones to a member.
    detail = str(pytest.raises(HTTPException, DB.register_user_scenario_reviewer, SID, "R-3333",
                               request=_as("usk-seat-carol")).value.detail)
    assert "R-1111" not in detail and "R-2222" not in detail


def test_the_queue_does_not_carry_the_other_reviewers_vote(seeded):
    _vote(DOCS[0], "included", "R-1111", ALICE)
    DB.register_user_scenario_reviewer(SID, "R-2222", request=_as(BOB))
    q = DB.get_user_scenario_double_blind_queue(SID, "R-2222", request=_as(BOB))
    row = next(a for a in q["articles"] if a["id"] == DOCS[0])
    assert row["reviewer_1_status"] is None and row["reviewer_2_status"] is None


def test_a_seat_registered_before_the_binding_goes_to_the_one_key_that_voted_under_it(seeded):
    with seeded.cursor() as cur:
        cur.execute("INSERT INTO scenario_reviewer (scenario_id, reviewer_code, reviewer_index)"
                    " VALUES (%s, 'R-1111', 1), (%s, 'R-2222', 2)", (SID, SID))
        cur.execute("UPDATE article_scenarios SET reviewer_1_status = 'included', reviewer_1_by = %s,"
                    " reviewer_2_status = 'included', reviewer_2_by = 'master'"
                    " WHERE scenario_id = %s", (ALICE, SID))
    DB._bind_registered_seats()
    with seeded.cursor() as cur:
        cur.execute("SELECT reviewer_code, registered_by FROM scenario_reviewer WHERE scenario_id = %s"
                    " ORDER BY reviewer_index", (SID,))
        assert cur.fetchall() == [("R-1111", ALICE), ("R-2222", None)], \
            "a seat the master voted under stays free"


# ── Two first registrations at once ──────────────────────────────────────────

def test_two_first_registrations_at_once_get_a_seat_each_not_a_500(seeded, engine):
    """The first registration holds its transaction open; the second waits on the lock and
    then reads the registry the first wrote, instead of aiming at seat 1 too."""
    out: dict[str, object] = {}
    first = engine.connect()
    tx = first.begin()
    try:
        assert DB._reviewer_index_for_code(first, SID, "R-1111", ALICE) == 1

        def second():
            try:
                out["bob"] = DB.register_user_scenario_reviewer(SID, "R-2222", request=_as(BOB))["reviewer"]
            except Exception as e:                           # noqa: BLE001 - the answer is the test
                out["bob"] = e

        t = threading.Thread(target=second)
        t.start()
        t.join(1.0)
        assert t.is_alive(), "the second registration did not wait for the first"
        tx.commit()
        t.join(10)
    finally:
        first.close()
    assert out["bob"] == 2, out["bob"]


# ── The arbitration ──────────────────────────────────────────────────────────

def test_an_arbitrated_conflict_leaves_the_list(seeded):
    c = _client()
    _vote(DOCS[0], "included", "R-1111", None)
    _vote(DOCS[0], "excluded", "R-2222", None)
    assert [r["id"] for r in c.get(f"/user-scenarios/{SID}/double-blind/conflicts").json()] == [DOCS[0]]
    r = c.post(f"/user-scenarios/{SID}/double-blind/resolve?article_id={DOCS[0]}&final_status=included",
               headers=KEY)
    assert r.status_code == 200, r.text
    assert c.get(f"/user-scenarios/{SID}/double-blind/conflicts").json() == []


def test_the_arbitration_needs_a_disagreement(seeded):
    c = _client()
    _vote(DOCS[1], "included", "R-1111", None)
    r = c.post(f"/user-scenarios/{SID}/double-blind/resolve?article_id={DOCS[1]}&final_status=excluded",
               headers=KEY)
    assert r.status_code == 409, r.text
    _vote(DOCS[1], "included", "R-2222", None)
    r = c.post(f"/user-scenarios/{SID}/double-blind/resolve?article_id={DOCS[1]}&final_status=excluded",
               headers=KEY)
    assert r.status_code == 409, "an agreement was overruled by an arbitration"


def test_no_arbitration_once_the_record_has_full_text_votes(seeded, engine):
    c = _client()
    _vote(DOCS[0], "included", "R-1111", None)
    _vote(DOCS[0], "excluded", "R-2222", None)
    c.post(f"/user-scenarios/{SID}/double-blind/resolve?article_id={DOCS[0]}&final_status=included",
           headers=KEY)
    with engine.begin() as conn:
        conn.execute(text("UPDATE article_scenarios SET screening_status = 'excluded',"
                          " screening_reason = 'full text: wrong outcome'"
                          " WHERE scenario_id = :sid AND document_id = :d"), {"sid": SID, "d": DOCS[0]})
        conn.execute(text("INSERT INTO fulltext_screening (scenario_id, document_id, reviewer_1_status,"
                          " reviewer_2_status) VALUES (:sid, :d, 'excluded', 'excluded')"),
                     {"sid": SID, "d": DOCS[0]})
    r = c.post(f"/user-scenarios/{SID}/double-blind/resolve?article_id={DOCS[0]}&final_status=included",
               headers=KEY)
    assert r.status_code == 409, r.text
    with seeded.cursor() as cur:
        cur.execute("SELECT screening_status, screening_reason FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = %s", (SID, DOCS[0]))
        assert cur.fetchone() == ("excluded", "full text: wrong outcome")


# ── An extraction-review label is its key's ──────────────────────────────────

def _review(doc: int, reviewer: str, status: str, who: str | None):
    from api.extraction_review import observation_keys
    with ER.engine.connect() as conn:
        key = observation_keys(ER._observations_of(conn, SID, doc))[0]
    return ER.review_observation(SID, doc, {"obs_key": key, "reviewer": reviewer, "status": status},
                                 _as(who))


def test_another_key_cannot_decide_or_clear_under_a_reviewers_label(seeded):
    assert _review(DOCS[0], "Alice", "accepted", ALICE)["observation"]["review_status"] == "accepted"
    assert _refused(_review, DOCS[0], "Alice", "rejected", BOB) == 403
    assert _refused(_review, DOCS[0], "Alice", "clear", BOB) == 403
    assert _refused(ER.review_bulk, SID, DOCS[1], {"reviewer": "Alice", "status": "rejected",
                                                    "verified_only": False, "obs_keys": []}, _as(BOB)) == 403
    # Her own label, and the master key, still write.
    assert _review(DOCS[0], "Alice", "rejected", ALICE)["observation"]["review_status"] == "rejected"
    assert _review(DOCS[0], "Alice", "accepted", None)["observation"]["review_status"] == "accepted"
    assert _review(DOCS[0], "Bob", "accepted", BOB)["observation"]["review_status"] == "accepted"
