"""One reviewer screens the full texts alone, and their decision counts.

The stage waited for a second vote: a review with one reviewer read "0 included" in PRISMA and
exported no study from its first full-text vote on, for good (a user key cannot hold the second
seat). Pinned here: while no second seat is registered a vote is the decision, needs no code, can
be corrected or withdrawn (the title-and-abstract decision comes back on the link) and is logged;
votes left waiting are settled; and with a second seat the double vote applies, the decisions
taken alone entering the second reviewer's queue to be confirmed or contested.
"""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from test_the_full_text_stage import (BASE, HA, HB, HM, R1, R2, SID, T_AGREE, T_ARBITRATED, T_HAND, T_LATE,
                                      T_OUT, _link, _prisma, screened)  # noqa: F401 - the fixture

from api import fulltext_stage as F

FT = f"{BASE}/fulltext"


@pytest.fixture
def alone(screened, db_conn):  # noqa: F811
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_reviewer WHERE scenario_id = %s", (SID,))
    return screened


def _say(c, doc, status, h=HA, expect=200, **more):
    r = c.post(f"{FT}/decision", headers=h, json={"article_id": doc, "status": status, **more})
    assert r.status_code == expect, r.text[:300]
    return r.json()


def _queue(c, h=HA, **params):
    r = c.get(f"{FT}/queue", headers=h, params=params)
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _included(c):
    r = c.get(f"/user-scenarios/{SID}/included/export", headers=HA, params={"format": "csv"})
    assert r.status_code == 200, r.text[:300]
    return {doc for doc in (T_AGREE, T_ARBITRATED, T_HAND, T_LATE) if f"Paper {doc}" in r.text}


def _left(c):
    return c.get(f"/user-scenarios/{SID}/counts", headers=HA).json()["fulltext_stage"]


def test_the_first_vote_decides_and_the_included_studies_follow(alone):
    assert _left(alone)["awaiting"] == 4 and _left(alone)["one_reviewer"] is True
    q = _queue(alone)
    assert q["one_reviewer"] is True and q["remaining"] == 4 and q["decided"] == []
    got = _say(alone, T_AGREE, "included", notes="Good cohort")
    assert got["final_status"] == "included" and got["agreement"] is None
    _say(alone, T_HAND, "excluded", reason="wrong_design")
    el = _prisma(alone)["eligibility"]
    assert (el["fulltext_included"], el["fulltext_excluded"], el["fulltext_awaiting"]) == (1, 1, 2)
    assert _included(alone) == {T_AGREE}
    assert _left(alone)["awaiting"] == 2
    q = _queue(alone)
    assert q["remaining"] == 2
    assert {d["id"]: (d["final_status"], d["final_notes"]) for d in q["decided"]} == {
        T_AGREE: ("included", "Good cohort"), T_HAND: ("excluded", None)}


def test_a_decision_is_corrected_withdrawn_and_logged(alone, db_conn):
    before = _link(db_conn, T_HAND)
    _say(alone, T_HAND, "excluded", reason="wrong_design")
    _say(alone, T_HAND, "excluded", reason="wrong_outcome")
    assert _link(db_conn, T_HAND) == ("excluded", "full text: wrong_outcome")
    _say(alone, T_HAND, "included")
    assert _link(db_conn, T_HAND) == before
    _say(alone, T_HAND, "excluded", reason="duplicate")
    _say(alone, T_HAND, "undecided")
    assert _link(db_conn, T_HAND) == before
    assert _queue(alone)["remaining"] == 4
    # No decision left: PRISMA is what it was before the stage.
    assert _prisma(alone)["eligibility"]["fulltext_stage"] is False
    with db_conn.cursor() as cur:
        cur.execute("SELECT history FROM fulltext_screening WHERE scenario_id = %s AND document_id = %s", (SID, T_HAND))
        log = cur.fetchone()[0]
    assert [h["status"] for h in log] == ["excluded", "excluded", "included", "excluded", "undecided"]
    assert log[0]["reason"] == "wrong_design" and log[0]["by"] and log[0]["at"]


def test_an_exclusion_still_names_its_reason_and_the_stage_its_records(alone):
    _say(alone, T_AGREE, "excluded", expect=422)
    _say(alone, T_OUT, "included", expect=409)


def test_the_votes_left_waiting_are_settled(alone, db_conn):
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO scenario_reviewer (scenario_id, reviewer_code, reviewer_index) VALUES (%s, %s, 1)",
                    (SID, R1))
        for doc, status, reason in ((T_AGREE, "included", None), (T_HAND, "excluded", "wrong_design")):
            cur.execute("INSERT INTO fulltext_screening (scenario_id, document_id, reviewer_1_status,"
                        " reviewer_1_reason, reviewer_1_by) VALUES (%s, %s, %s, %s, 'master')",
                        (SID, doc, status, reason))
    assert _included(alone) == set()
    assert F.settle_lone_votes() >= 2
    assert _included(alone) == {T_AGREE}
    assert _link(db_conn, T_HAND) == ("excluded", "full text: wrong_design")
    with db_conn.cursor() as cur:
        cur.execute("SELECT final_status FROM fulltext_screening WHERE scenario_id = %s ORDER BY document_id", (SID,))
        assert [r[0] for r in cur.fetchall()] == ["included", "excluded"]


def test_a_second_seat_brings_the_double_vote_back(alone, db_conn):
    before = _link(db_conn, T_HAND)
    _say(alone, T_AGREE, "included", reviewer_code=R1)
    _say(alone, T_HAND, "excluded", reason="wrong_design", reviewer_code=R1)
    _say(alone, T_LATE, "excluded", reason="wrong_outcome", reviewer_code=R1)
    r = alone.post(f"{BASE}/register", headers=HM, params={"reviewer_code": R2})
    assert r.status_code == 200, r.text[:300]
    # What was decided stands until the second reviewer has read it.
    assert _included(alone) == {T_AGREE}
    left = _left(alone)
    assert left["one_reviewer"] is False and left["awaiting"] == 4      # one unread, three to confirm
    q = _queue(alone, HM, reviewer_code=R2)
    assert q["remaining"] == 4 and q["decided"] == []
    # Without a code, or to withdraw a vote: refused, as with two reviewers.
    _say(alone, T_ARBITRATED, "included", expect=422)
    _say(alone, T_AGREE, "undecided", reviewer_code=R1, expect=409)
    # Confirmed, confirmed as an exclusion, contested.
    assert _say(alone, T_AGREE, "included", HM, reviewer_code=R2)["agreement"] is True
    assert _say(alone, T_LATE, "excluded", HM, reason="wrong_population", reviewer_code=R2)["final_status"] == "excluded"
    assert _link(db_conn, T_LATE) == ("excluded", "full text: wrong_population")
    assert _say(alone, T_HAND, "included", HM, reviewer_code=R2)["final_status"] == "conflict"
    assert _link(db_conn, T_HAND) == before
    # A new record takes its two votes.
    assert _say(alone, T_ARBITRATED, "included", reviewer_code=R1)["final_status"] is None
    assert _included(alone) == {T_AGREE}


def test_a_second_person_does_not_write_over_the_lone_reviewer(alone, db_conn):
    r = alone.post(f"{BASE}/register", headers=HA, params={"reviewer_code": R1})
    assert r.status_code == 200, r.text[:300]
    with db_conn.cursor() as cur:
        cur.execute("UPDATE scenario_reviewer SET registered_by = 'usk-someone-else' WHERE scenario_id = %s", (SID,))
    assert "reviewer" in str(_say(alone, T_AGREE, "included", expect=409))
    # The master key acts for whom it wants; another user's key is refused the review itself.
    _say(alone, T_AGREE, "included", HM)
    assert alone.post(f"{FT}/decision", headers=HB, json={"article_id": T_AGREE, "status": "included"}).status_code in (403, 404)
