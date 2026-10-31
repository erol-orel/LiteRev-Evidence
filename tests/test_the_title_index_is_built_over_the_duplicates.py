"""The unique index on (title, DOI) is built over the duplicates it would refuse.

Production, 31 October 2026: neither `uq_litdoc_title_norm` nor `uq_litdoc_title_norm_doi`
existed. Every startup tried to build the second and failed on 1,263 groups of notices (2,542
rows) that share a normalized title and a normalized DOI (a missing DOI counting as ''), the
rule `_ingest_doc_direct` already applies: the second arrival would have been folded onto the
first. Nothing closed the race between parallel searches, and duplicates kept coming in.

What this file pins, on a real Postgres:

- before the build, each group keeps its most complete notice (an abstract first, then the
  oldest), and the others are MARKED duplicates of it (`is_duplicate`, `canonical_id`),
  never deleted; then the index builds, and a second start changes nothing;
- no scenario loses an article: a duplicate's link to a scenario the kept notice is not in
  moves onto the kept notice (the screened link first), a duplicate's screening decision is
  copied onto the kept notice's link that had none, the stored article count is recounted;
- a notice with another DOI, without a project, or with a short title is left alone;
- every mark, move and copy is written to `document_merge_log` and `document_merge_link_log`.
"""
from __future__ import annotations

import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

import main  # noqa: E402
from search_tables import ensure_search_tables  # noqa: E402

LONG = "Rapid assessment of hospital surge capacity during an outbreak"
OTHER = "Wastewater surveillance of respiratory viruses in a large city"


@pytest.fixture
def corpus(db_conn):
    """Two groups of duplicates and their bystanders, linked to two scenarios, with the
    index dropped so the next start has to build it."""
    from api import schema_boot as SB
    created_chunk_table = ensure_search_tables(db_conn.cursor())
    SB._ensure_dedup_columns()
    tag = str(int(time.time() * 1000))[-8:]
    s1, s2 = f"usr-tdc1{tag}", f"usr-tdc2{tag}"
    a, b = f"{LONG} {tag}", f"{OTHER} {tag}"
    with db_conn.cursor() as cur:
        for col, typ in (("project_context", "TEXT"), ("source", "TEXT"), ("canonical_id", "BIGINT")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS screening_status TEXT")
        cur.execute("ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS article_count INTEGER")
        cur.execute(f"DROP INDEX IF EXISTS {SB.TITLE_DOI_INDEX}")
        cur.execute("DELETE FROM article_scenarios WHERE document_id BETWEEN 9890 AND 9899")
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9890 AND 9899")
        rows = (
            # group A, no DOI: 9891 is the oldest WITH an abstract, so it is kept
            (9890, a, None, None, "literev"),
            (9891, a, "An abstract.", None, "literev"),
            (9892, a, "Another abstract.", "", "literev"),
            # group B, the same DOI written twice: the oldest is kept
            (9893, b, "x", f"10.5555/TDC.{tag}", "literev"),
            (9894, b, "x", f" 10.5555/tdc.{tag} ", "literev"),
            # bystanders: another DOI, no project, a short title
            (9895, a, "x", f"10.5555/other.{tag}", "literev"),
            (9896, a, "x", None, None),
            (9897, f"Short {tag}", "x", None, "literev"),
            (9898, f"Short {tag}", "x", None, "literev"),
        )
        for doc_id, title, abstract, doi, ctx in rows:
            cur.execute("INSERT INTO literature_document (id, title, abstract, doi, project_context, source, "
                        "title_norm, is_duplicate) VALUES (%s, %s, %s, %s, %s, 'test', %s, FALSE)",
                        (doc_id, title, abstract, doi, ctx, main._normalize_title(title) if "Short" not in title
                         else "short"))
        cur.execute("DELETE FROM user_scenarios WHERE id = ANY(%s)", ([s1, s2],))
        for sid in (s1, s2):
            cur.execute("INSERT INTO user_scenarios (id, name, query, article_count) VALUES (%s, 'x', 'x', 99)",
                        (sid,))
        links = (
            # s1 holds two duplicates of A but not the kept notice: the screened one moves
            (s1, 9890, "included", 0.4), (s1, 9892, None, 0.9),
            # s2 holds the kept notice unscreened and a screened duplicate: the decision is copied
            (s2, 9891, None, 0.5), (s2, 9892, "excluded", 0.6),
            # s2 holds both notices of B: nothing to move, nothing to copy
            (s2, 9893, None, 0.7), (s2, 9894, None, 0.7),
        )
        for sid, doc_id, status, score in links:
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, screening_status, similarity_score) "
                        "VALUES (%s, %s, %s, %s)", (sid, doc_id, status, score))
    yield {"s1": s1, "s2": s2, "tag": tag}
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = ANY(%s)", ([s1, s2],))
        cur.execute("DELETE FROM user_scenarios WHERE id = ANY(%s)", ([s1, s2],))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9890 AND 9899")
        cur.execute("DELETE FROM document_merge_log WHERE duplicate_id BETWEEN 9890 AND 9899")
        cur.execute("DELETE FROM document_merge_link_log WHERE scenario_id = ANY(%s)", ([s1, s2],))
        if created_chunk_table:
            cur.execute("DROP TABLE document_chunk")
    SB._ensure_title_doi_unique_index()


def _docs(db_conn) -> dict[int, tuple]:
    with db_conn.cursor() as cur:
        cur.execute("SELECT id, is_duplicate, canonical_id FROM literature_document "
                    "WHERE id BETWEEN 9890 AND 9899 ORDER BY id")
        return {r[0]: (bool(r[1]), r[2]) for r in cur.fetchall()}


def _links(db_conn, sid: str) -> dict[int, str | None]:
    with db_conn.cursor() as cur:
        cur.execute("SELECT document_id, screening_status FROM article_scenarios WHERE scenario_id = %s", (sid,))
        return dict(cur.fetchall())


def test_the_index_is_built_over_the_duplicates_and_a_second_start_changes_nothing(corpus, db_conn):
    from api import schema_boot as SB
    assert SB._ensure_title_doi_unique_index() == "ok"
    with db_conn.cursor() as cur:
        cur.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", (SB.TITLE_DOI_INDEX,))
        assert cur.fetchone() == (True,)
    docs = _docs(db_conn)
    assert docs[9890] == (True, 9891) and docs[9892] == (True, 9891), "marked, onto the notice with an abstract"
    assert docs[9891] == (False, None)
    assert docs[9894] == (True, 9893) and docs[9893] == (False, None), "the same DOI, written twice"
    for bystander in (9895, 9896, 9897, 9898):
        assert docs[bystander] == (False, None), bystander
    assert set(docs) == set(range(9890, 9899)), "nothing is deleted"

    before = _docs(db_conn), _links(db_conn, corpus["s1"]), _links(db_conn, corpus["s2"])
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM document_merge_log")
        logged = cur.fetchone()[0]
    assert SB._ensure_title_doi_unique_index() == "ok"
    assert (_docs(db_conn), _links(db_conn, corpus["s1"]), _links(db_conn, corpus["s2"])) == before
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM document_merge_log")
        assert cur.fetchone()[0] == logged, "a valid index means no merge at all"


def test_no_scenario_loses_an_article_or_a_decision(corpus, db_conn):
    from api import schema_boot as SB
    out = SB.merge_title_doi_duplicates()
    assert out == {"marked": 3, "kept": 2, "links_moved": 1, "decisions_copied": 1, "scenarios": 2}, out
    s1, s2 = _links(db_conn, corpus["s1"]), _links(db_conn, corpus["s2"])
    # s1: the screened duplicate's link moved onto the kept notice, its decision with it;
    # the other duplicate's link stays where it was, hidden with its notice.
    assert s1 == {9891: "included", 9892: None}, s1
    # s2: the kept notice's link took the duplicate's decision.
    assert s2[9891] == "excluded", s2
    with db_conn.cursor() as cur:
        cur.execute("SELECT id, article_count FROM user_scenarios WHERE id = ANY(%s)", ([corpus["s1"], corpus["s2"]],))
        counts = dict(cur.fetchall())
    assert counts == {corpus["s1"]: 1, corpus["s2"]: 2}, "recounted without the duplicates"


def test_every_step_is_logged_to_be_undone(corpus, db_conn):
    from api import schema_boot as SB
    SB.merge_title_doi_duplicates()
    with db_conn.cursor() as cur:
        cur.execute("SELECT duplicate_id, canonical_id, rule FROM document_merge_log "
                    "WHERE duplicate_id BETWEEN 9890 AND 9899 ORDER BY duplicate_id")
        assert cur.fetchall() == [(9890, 9891, "title_doi"), (9892, 9891, "title_doi"), (9894, 9893, "title_doi")]
        cur.execute("SELECT action, scenario_id, duplicate_id, canonical_id FROM document_merge_link_log "
                    "WHERE scenario_id = ANY(%s) ORDER BY action", ([corpus["s1"], corpus["s2"]],))
        assert cur.fetchall() == [("decision_copied", corpus["s2"], 9892, 9891),
                                  ("moved", corpus["s1"], 9890, 9891)]


def test_the_ingest_rule_and_the_merge_key_are_the_index_s():
    """The merge groups exactly what the index refuses: the same partition, the same
    predicate, a missing project left alone as the index leaves it (NULLs are distinct)."""
    import inspect
    from api import schema_boot as SB
    src = inspect.getsource(SB.merge_title_doi_duplicates)
    assert "lower(btrim(COALESCE(doi, '')))" in SB._TITLE_DOI_INDEX_SQL
    assert "PARTITION BY project_context, title_norm,\n" in src and "lower(btrim(COALESCE(doi, '')))" in src
    for clause in ("title_norm IS NOT NULL", "length(title_norm) >= 20",
                   "(is_duplicate IS NULL OR is_duplicate = FALSE)"):
        assert clause in SB._TITLE_DOI_INDEX_SQL and clause in src, clause
    assert "project_context IS NOT NULL" in src
