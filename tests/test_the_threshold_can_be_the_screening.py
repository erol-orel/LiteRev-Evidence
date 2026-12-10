"""The relevance threshold can be the title and abstract screening.

A reviewer who does not screen the records by hand used to see step 3 as never done, and the
next action kept asking to screen hundreds of records before the reading. The review now takes
a declaration instead (`PATCH /scenarios/{id}/settings`, `screening_by_threshold`): the records
above the threshold go on as they are, the screening is complete, and PRISMA says it was made by
the threshold. It moves nothing, so it launches nothing; and it is refused on a threshold
nobody chose, which would let a starting value decide the review.
"""
import pytest

pytest.importorskip("fastapi")

import main
from conftest import WRITE_HEADERS as KEY

SID = "usr-threshold-screening"
IDS = list(range(9460, 9466))           # six records, a range no other test seeds


@pytest.fixture()
def seeded(db_conn, engine):
    def clean(cur):
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))

    with db_conn.cursor() as cur:
        clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                    "VALUES (%s, 'By threshold', 'q', 'boolean', '{}', TRUE)", (SID,))
        for i in IDS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, is_duplicate, "
                        "project_context) VALUES (%s, %s, %s, 'pubmed', false, 'literev')",
                        (i, f"Record {i}", "An abstract long enough to count as one, about a record."))
        # Four above the threshold, two below; one above is excluded by hand.
        for i, score in zip(IDS, (0.9, 0.8, 0.7, 0.6, 0.2, 0.1), strict=True):
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, %s)", (SID, i, score))
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded', screening_reason = 'off topic' "
                    "WHERE scenario_id = %s AND document_id = %s", (SID, IDS[0]))
    yield db_conn
    with db_conn.cursor() as cur:
        clean(cur)


def _choose_threshold(conn, value=0.5):
    """The threshold chosen by a person, written as the PATCH writes it, without its rebuild."""
    with conn.cursor() as cur:
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at) "
                    "VALUES (%s, %s, NOW()) ON CONFLICT (scenario_id) DO UPDATE "
                    "SET similarity_threshold = EXCLUDED.similarity_threshold, similarity_threshold_set_at = NOW()",
                    (SID, value))


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app, headers=dict(KEY))


def test_it_is_refused_on_a_threshold_nobody_chose(seeded):
    r = _client().patch(f"/scenarios/{SID}/settings", json={"screening_by_threshold": True})
    assert r.status_code == 409, r.text
    assert _client().get(f"/scenarios/{SID}/settings").json()["screening_by_threshold"] is False


def test_it_takes_a_boolean_only(seeded):
    _choose_threshold(seeded)
    r = _client().patch(f"/scenarios/{SID}/settings", json={"screening_by_threshold": "yes"})
    assert r.status_code == 422, r.text


def test_declared_it_is_dated_kept_and_taken_back_without_a_rebuild(seeded):
    _choose_threshold(seeded)
    c = _client()
    r = c.patch(f"/scenarios/{SID}/settings", json={"screening_by_threshold": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["updated"] == ["screening_by_threshold"]
    # It moves nothing: no cache forgotten, no pipeline launched.
    assert body["rebuild"] is None
    assert body["screening_by_threshold"] is True and body["screening_by_threshold_at"]
    first = body["screening_by_threshold_at"]
    got = c.get(f"/scenarios/{SID}/settings").json()
    assert got["screening_by_threshold"] is True
    # Declared again, it keeps its first date.
    again = c.patch(f"/scenarios/{SID}/settings", json={"screening_by_threshold": True}).json()
    assert again["screening_by_threshold_at"] == first
    off = c.patch(f"/scenarios/{SID}/settings", json={"screening_by_threshold": False}).json()
    assert off["screening_by_threshold"] is False and off["screening_by_threshold_at"] is None
    assert c.get(f"/scenarios/{SID}/settings").json()["screening_by_threshold"] is False


def test_prisma_reports_a_screening_by_the_threshold(seeded):
    _choose_threshold(seeded)
    c = _client()
    before = c.get(f"/user-scenarios/{SID}/prisma").json()
    assert before["manual_curation"]["screening_complete"] is False
    assert before["manual_curation"]["screening_by_threshold"] is False
    c.patch(f"/scenarios/{SID}/settings", json={"screening_by_threshold": True})
    after = c.get(f"/user-scenarios/{SID}/prisma").json()
    mc = after["manual_curation"]
    assert mc["screening_complete"] is True and mc["screening_by_threshold"] is True
    assert mc["screening_by_threshold_at"]
    # The same evidence set: the declaration says what was done, it changes no record.
    assert after["evidence"]["total"] == before["evidence"]["total"] == 3
    assert after["evidence"]["screening_complete"] is True
    assert "threshold" in after["included"]["note"] or "seuil" in after["included"]["note"]
    progress = c.get(f"/user-scenarios/{SID}/screening-progress").json()
    assert progress["screening_complete"] is True and progress["screening_by_threshold"] is True
    # The diagram's note says it, in each language, instead of a screening under way.
    from api.review import prisma_flow
    en = prisma_flow(after, "en")["notes"]
    fr = prisma_flow(after, "fr")["notes"]
    assert len(en) == 1 and "relevance threshold" in en[0] and "1 judged by hand" in en[0]
    assert len(fr) == 1 and "seuil de pertinence" in fr[0]
    assert all("progress" not in n for n in en)
