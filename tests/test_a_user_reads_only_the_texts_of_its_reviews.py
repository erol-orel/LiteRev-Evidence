"""A user key reads the full text of a library document only through a review it may see.

The library is shared: one row per paper, whatever review brought it in. Its title and
abstract are public bibliographic data and every key may read them. Its full text is stored as
chunks of the same row, and part of it is not public: a reviewer can upload a PDF or a
manuscript into their own review. `GET /documents/{id}` and `GET /evidence-summary/{id}`
returned every chunk of any document to any key, and the ids follow each other.

Now (`api/documents.py`, `document_reading_scope`): the master key reads everything; a user key
reads everything of a document linked to a review it owns or was invited to, the title and
abstract only of any other document, and nothing of a record that entered through an upload
and is linked to none of its reviews. Pinned on a real Postgres with the gate on.
"""
from __future__ import annotations

import hashlib

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient

import main
from api import core as C

MASTER = "test-write-key"
A_KEY, B_KEY = "lrk_" + "E" * 43, "lrk_" + "F" * 43
A, B = "usk-test-read-a", "usk-test-read-b"
SA, SB = "usr-readtest-a", "usr-readtest-b"
#: Bob's paper from a public source, with a full text Bob's review fetched or uploaded.
PUBLIC_IN_B = 9_320_001
#: A record Bob uploaded (his own manuscript), linked to his review only.
UPLOAD_IN_B = 9_320_002
#: A paper both reviews hold.
SHARED = 9_320_003
DOCS = (PUBLIC_IN_B, UPLOAD_IN_B, SHARED)
HA, HB, HM = {"X-API-Key": A_KEY}, {"X-API-Key": B_KEY}, {"X-API-Key": MASTER}


def _purge(cur) -> None:
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id LIKE 'usr-readtest-%%'")
    cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(DOCS),))
    cur.execute("DELETE FROM user_scenarios WHERE id LIKE 'usr-readtest-%'")
    cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-test-read-%'")
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))


@pytest.fixture
def library(db_conn, monkeypatch):
    main._ensure_user_scenarios_table()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    C.forget_access_cache()
    C.user_key_failures.clear()
    with db_conn.cursor() as cur:
        _purge(cur)
        for uid, name, key in ((A, "Alice", A_KEY), (B, "Bob", B_KEY)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix) VALUES (%s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10]))
        for sid, owner in ((SA, A), (SB, B)):
            cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id) "
                        "VALUES (%s, %s, 'measles', %s)", (sid, f"name of {sid}", owner))
        for d, source in ((PUBLIC_IN_B, "pubmed"), (UPLOAD_IN_B, "upload"), (SHARED, "pubmed")):
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, project_context) "
                        "VALUES (%s, %s, 'An abstract.', 2021, %s, 'literev')", (d, f"Paper {d}", source))
            cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                        "VALUES (%s, 0, 'Paper and its abstract.', 'title_abstract')", (d,))
            cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                        "VALUES (%s, 1, 'PRIVATE methods and results.', 'fulltext_section')", (d,))
        for sid, d in ((SB, PUBLIC_IN_B), (SB, UPLOAD_IN_B), (SB, SHARED), (SA, SHARED)):
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, %s)", (sid, d))
    yield TestClient(main.app)
    with db_conn.cursor() as cur:
        _purge(cur)
    C.forget_access_cache()


def _texts(r) -> list[str]:
    return [c["content"] for c in r.json()["chunks"]]


@pytest.mark.parametrize("route", ["/documents/{}", "/evidence-summary/{}"])
def test_a_user_reads_only_the_record_of_a_paper_outside_its_reviews(library, route):
    c = library
    r = c.get(route.format(PUBLIC_IN_B), headers=HA)
    assert r.status_code == 200, r.text[:200]
    assert r.json()["document"]["title"] == f"Paper {PUBLIC_IN_B}"
    if route.startswith("/documents"):
        assert _texts(r) == ["Paper and its abstract."], "the full text of another review's paper leaked"
    else:
        assert r.json()["chunk_count"] == 1


@pytest.mark.parametrize("route", ["/documents/{}", "/evidence-summary/{}"])
def test_an_upload_of_another_review_is_not_found(library, route):
    assert library.get(route.format(UPLOAD_IN_B), headers=HA).status_code == 404


def test_the_owner_and_the_master_key_read_the_whole_text(library):
    c = library
    for h in (HB, HM):
        for d in DOCS:
            r = c.get(f"/documents/{d}", headers=h)
            assert r.status_code == 200 and len(_texts(r)) == 2, (h, d)


def test_a_paper_in_both_reviews_is_read_whole_by_each(library):
    c = library
    for h in (HA, HB):
        assert len(_texts(c.get(f"/documents/{SHARED}", headers=h))) == 2


def test_an_invited_member_reads_the_reviews_texts(library, db_conn):
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO scenario_members (scenario_id, user_id, role) VALUES (%s, %s, 'viewer')",
                    (SB, A))
    C.forget_access_cache()
    try:
        assert len(_texts(library.get(f"/documents/{UPLOAD_IN_B}", headers=HA))) == 2
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM scenario_members WHERE scenario_id = %s", (SB,))
