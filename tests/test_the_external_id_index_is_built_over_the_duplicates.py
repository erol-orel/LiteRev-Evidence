"""The unique index on (project, external id, source) is built over the duplicates it would refuse.

Production, 31 October 2026: `uq_litdoc_external_source`, (external_id, source) over the whole
table, had never existed. Every startup tried a plain `CREATE UNIQUE INDEX` and failed on 705
groups of rows sharing its key, 57 of them among rows not yet marked duplicates; the failure
was logged and nothing closed the race between parallel searches on the same notice.

Its successor, `uq_litdoc_ctx_external_source`, has the project first (the ingest's own rule)
and leaves the marked duplicates out (a marked notice keeps its identifier, as with the title
index). What this file pins, on a real Postgres:

- before the build, each group keeps its most complete notice (`_keep_order`, the order of the
  title merge), and the others are MARKED duplicates, never deleted; then the index builds, the
  old one is gone, and a second start changes nothing;
- every reference to a duplicate that the kept notice lacks moves onto it, and none is lost: a
  scenario link (or its decision, when the kept notice is already in the scenario), a hand
  addition, an audit sample, a suggestion, an extraction review, the full-text chunks, an older
  duplicate's `canonical_id`; a reference the kept notice already has stays where it was;
- the kept notice gets the fields it lacks (year, authors, PICO, extraction) and the DOI, moved
  since its index forbids a copy, unless another notice already holds it under the same title;
- the work runs in bounded batches, under a lock that a second run waits for by stopping;
- no statement reads `document_chunk` (110 GB in production) or the links without an index;
- a later ingest of the same key, by the search, by `POST /documents` or by a raw INSERT, goes
  to the kept notice.
"""
from __future__ import annotations

import json
import re
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

import main
from search_tables import ensure_search_tables

IDS = (9700, 9729)
KEPT_A, KEPT_B, KEPT_C = 9702, 9704, 9711


def _ids_sql(col: str = "id") -> str:
    return f"{col} BETWEEN {IDS[0]} AND {IDS[1]}"


@pytest.fixture
def corpus(db_conn):
    """Three groups of the same notice entered twice or more, their bystanders, and a reference
    to the duplicates in every table that holds one; both indexes dropped."""
    from api import schema_boot as SB
    from api import extraction_review as ER
    from api.additions import _ensure_additions_table
    from api.double_blind import _ensure_reviewer_registry
    created_chunk_table = ensure_search_tables(db_conn.cursor())
    SB._ensure_dedup_columns()
    _ensure_additions_table()
    _ensure_reviewer_registry()
    SB._exec_ddl_isolated(ER._REVIEW_DDL, "test")
    try:
        SB._ensure_document_search()
    except Exception:                                         # pragma: no cover - optional
        pass
    tag = str(int(time.time() * 1000))[-8:]
    s1, s2, s3 = (f"usr-xsd{i}{tag}" for i in (1, 2, 3))
    eid_a, eid_b, eid_c = f"pmid:A{tag}", f"pmid:B{tag}", f"pmid:C{tag}"
    doi_a, doi_c = f"10.5555/xsd.a.{tag}", f"10.5555/xsd.c.{tag}"
    with db_conn.cursor() as cur:
        # Plus the schema.sql columns `POST /documents` writes, which a suite-built table lacks.
        for col, typ in (("project_context", "TEXT"), ("source", "TEXT"), ("canonical_id", "BIGINT"),
                         ("disease_or_condition", "VARCHAR(128)"), ("scenario_type", "VARCHAR(128)"),
                         ("geographic_scope", "VARCHAR(128)"), ("evidence_category", "VARCHAR(64)")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS screening_status TEXT")
        cur.execute("ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS article_count INTEGER")
        assert SB._ensure_title_doi_unique_index() == "ok"
        cur.execute(f"DROP INDEX IF EXISTS {SB.EXTERNAL_SOURCE_INDEX}")
        cur.execute(f"DROP INDEX IF EXISTS {SB._OLD_EXTERNAL_SOURCE_INDEX}")
        _cleanup(cur, (s1, s2, s3))
        rows = (
            # id, external_id, source, project, abstract, doi, year, authors, title_norm, dup, canonical
            # group A: 9702 is the oldest WITH an abstract, so it is kept; 9703 gives the year
            # and the authors, 9701 (no abstract) the DOI, the PICO and the full text.
            (9701, eid_a, "pubmed", "literev", None, doi_a, None, None, None, False, None),
            (9702, eid_a, "pubmed", "literev", "Kept abstract.", None, None, None, None, False, None),
            (9703, eid_a, "pubmed", "literev", "Other abstract.", None, 2021, "Doe J", None, False, None),
            # group B: both with an abstract, the oldest is kept; 9708 was marked a duplicate
            # of 9705 before, and follows it onto 9704.
            (9704, eid_b, "pubmed", "literev", "x", None, 2020, None, None, False, None),
            (9705, eid_b, "pubmed", "literev", "x", None, 2020, None, None, False, None),
            (9708, eid_b, "pubmed", "literev", "x", None, 2020, None, None, True, 9705),
            # group C: the DOI of 9712 cannot move onto 9711, whose title 9713 holds with that DOI.
            (9711, eid_c, "pubmed", "literev", "x", None, None, None, "c" * 30 + tag, False, None),
            (9712, eid_c, "pubmed", "literev", None, doi_c, None, None, None, False, None),
            (9713, f"other:{tag}", "pubmed", "literev", "x", doi_c.upper(), None, None, "c" * 30 + tag, False, None),
            # bystanders: another source, another project, an empty identifier twice
            (9706, eid_a, "europepmc", "literev", "x", None, None, None, None, False, None),
            (9707, eid_a, "pubmed", "gesica", "x", None, None, None, None, False, None),
            (9709, "", "pubmed", "literev", "x", None, None, None, None, False, None),
            (9710, "", "pubmed", "literev", "x", None, None, None, None, False, None),
        )
        for r in rows:
            cur.execute("INSERT INTO literature_document (id, external_id, source, project_context, title, "
                        "abstract, doi, year, authors, title_norm, is_duplicate, canonical_id) "
                        "VALUES (%s, %s, %s, %s, 'A title', %s, %s, %s, %s, %s, %s, %s)",
                        (r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9], r[10]))
        cur.execute("UPDATE literature_document SET pico_json = %s, pico_extracted_at = now() WHERE id = 9701",
                    (json.dumps({"population": "adults"}),))
        cur.execute("UPDATE literature_document SET extraction_json = %s, extraction_at = now() WHERE id = 9703",
                    (json.dumps({"observations": []}),))
        for doc_id, kind, n in ((9701, "title_abstract", 1), (9701, "fulltext_section", 2), (9702, "title_abstract", 1)):
            for i in range(n):
                cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                            "VALUES (%s, %s, %s, %s)", (doc_id, i, f"{kind} {i} of {doc_id}", kind))
        for sid in (s1, s2, s3):
            cur.execute("INSERT INTO user_scenarios (id, name, query, article_count) VALUES (%s, 'x', 'x', 99)",
                        (sid,))
        links = (
            # s1 holds two duplicates of A but not the kept notice: the screened one moves
            (s1, 9701, "included", 0.4), (s1, 9703, None, 0.9),
            # s2 holds the kept notice unscreened and a screened duplicate: the decision is copied
            (s2, 9702, None, 0.5), (s2, 9703, "excluded", 0.6),
            (s2, 9704, None, 0.7), (s2, 9705, None, 0.7),
            # s3 holds only the duplicate of B
            (s3, 9705, "included", 0.8),
        )
        for sid, doc_id, status, score in links:
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, screening_status, similarity_score) "
                        "VALUES (%s, %s, %s, %s)", (sid, doc_id, status, score))
        for sid, doc_id, fn in ((s1, 9701, "refs.ris"), (s2, 9702, "a.ris"), (s2, 9703, "b.ris")):
            cur.execute("INSERT INTO scenario_additions (scenario_id, document_id, filename) VALUES (%s, %s, %s)",
                        (sid, doc_id, fn))
        cur.execute("INSERT INTO double_blind_audit (scenario_id, document_id) VALUES (%s, 9705)", (s3,))
        cur.execute("INSERT INTO double_blind_suggested (scenario_id, document_id) VALUES (%s, 9703)", (s1,))
        # In s2, which holds both: a decision belongs to the scenario it was made in.
        for doc_id, key, status in ((9703, f"k1{tag}", "accepted"), (9702, f"k2{tag}", "edited"),
                                    (9703, f"k2{tag}", "rejected")):
            cur.execute("INSERT INTO extraction_review (scenario_id, document_id, obs_key, reviewer, status) "
                        "VALUES (%s, %s, %s, 'R1', %s)", (s2, doc_id, key, status))
    yield {"s": (s1, s2, s3), "eid_a": eid_a, "doi_a": doi_a, "doi_c": doi_c, "tag": tag}
    with db_conn.cursor() as cur:
        _cleanup(cur, (s1, s2, s3))
        if created_chunk_table:
            cur.execute("DROP TABLE document_chunk")
    SB._ensure_external_source_unique_index()


def _cleanup(cur, sids) -> None:
    """Our rows out of every table that may hold one (a table the merge creates may not exist
    yet on a new database)."""
    deletes = [(t, "scenario_id = ANY(%s)", (list(sids),)) for t in (
        "article_scenarios", "scenario_additions", "double_blind_audit", "double_blind_suggested",
        "document_merge_link_log")]
    deletes += [("user_scenarios", "id = ANY(%s)", (list(sids),)),
                ("extraction_review", _ids_sql("document_id"), ()),
                ("document_chunk", _ids_sql("document_id"), ()),
                ("document_search", _ids_sql("document_id"), ()),
                ("literature_document", _ids_sql(), ()),
                ("document_merge_log", _ids_sql("duplicate_id"), ()),
                ("document_merge_ref_log", _ids_sql("duplicate_id"), ())]
    for table, where, params in deletes:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL", (table,))
        if cur.fetchone()[0]:
            cur.execute(f"DELETE FROM {table} WHERE {where}", params)


def _q(db_conn, sql: str, params=()) -> list[tuple]:
    with db_conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _docs(db_conn) -> dict[int, tuple]:
    return {r[0]: (bool(r[1]), r[2]) for r in _q(
        db_conn, f"SELECT id, is_duplicate, canonical_id FROM literature_document WHERE {_ids_sql()} ORDER BY id")}


def _links(db_conn, sid: str) -> dict[int, str | None]:
    return dict(_q(db_conn, "SELECT document_id, screening_status FROM article_scenarios WHERE scenario_id = %s",
                   (sid,)))


def _snapshot(db_conn, sids) -> tuple:
    """Everything the merge may touch, for the "a second run changes nothing" check."""
    return (
        _q(db_conn, f"SELECT id, is_duplicate, canonical_id, doi, year, authors, pico_json::text, "
                    f"extraction_json::text, has_fulltext_chunk FROM literature_document WHERE {_ids_sql()} ORDER BY id"),
        _q(db_conn, "SELECT scenario_id, document_id, screening_status FROM article_scenarios "
                    "WHERE scenario_id = ANY(%s) ORDER BY 1, 2", (list(sids),)),
        _q(db_conn, f"SELECT id, document_id FROM document_chunk WHERE {_ids_sql('document_id')} ORDER BY id"),
        _q(db_conn, f"SELECT id, document_id FROM extraction_review WHERE {_ids_sql('document_id')} ORDER BY id"),
        _q(db_conn, "SELECT scenario_id, document_id FROM scenario_additions WHERE scenario_id = ANY(%s) ORDER BY 1, 2",
           (list(sids),)),
        _q(db_conn, "SELECT count(*) FROM document_merge_log"),
        _q(db_conn, "SELECT count(*) FROM document_merge_ref_log"),
    )


def test_the_index_is_built_and_a_second_start_changes_nothing(corpus, db_conn):
    from api import schema_boot as SB
    assert SB._ensure_external_source_unique_index() == "ok"
    assert _q(db_conn, "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)",
              (SB.EXTERNAL_SOURCE_INDEX,)) == [(True,)]
    assert _q(db_conn, "SELECT to_regclass(%s)", (SB._OLD_EXTERNAL_SOURCE_INDEX,)) == [(None,)]
    # One notice per key among the unmarked ones.
    assert _q(db_conn, f"""
        SELECT project_context, external_id, source, count(*) FROM literature_document
        WHERE {_ids_sql()} AND external_id <> '' AND is_duplicate IS NOT TRUE
        GROUP BY 1, 2, 3 HAVING count(*) > 1""") == []
    docs = _docs(db_conn)
    assert docs[9701] == (True, KEPT_A) and docs[9703] == (True, KEPT_A), "onto the oldest with an abstract"
    assert docs[9705] == (True, KEPT_B) and docs[9712] == (True, KEPT_C)
    for kept in (KEPT_A, KEPT_B, KEPT_C):
        assert docs[kept] == (False, None), kept
    for bystander in (9706, 9707, 9709, 9710, 9713):
        assert docs[bystander] == (False, None), bystander
    assert docs[9708] == (True, KEPT_B), "an older duplicate of a marked notice now names the kept one"
    assert set(docs) == {9701, 9702, 9703, 9704, 9705, 9706, 9707, 9708, 9709, 9710, 9711, 9712, 9713}, \
        "nothing is deleted"

    before = _snapshot(db_conn, corpus["s"])
    assert SB._ensure_external_source_unique_index() == "ok"
    assert SB.merge_external_source_duplicates()["found"] == 0
    assert _snapshot(db_conn, corpus["s"]) == before, "a valid index, or no group, means no change at all"


def test_every_reference_moves_and_none_is_lost(corpus, db_conn):
    from api import schema_boot as SB
    s1, s2, s3 = corpus["s"]
    counts_before = {t: _q(db_conn, f"SELECT count(*) FROM {t} WHERE scenario_id = ANY(%s)", (list(corpus['s']),))[0][0]
                     for t in ("article_scenarios", "scenario_additions", "double_blind_audit", "double_blind_suggested")}
    reviews_before = _q(db_conn, f"SELECT count(*) FROM extraction_review WHERE {_ids_sql('document_id')}")[0][0]
    chunks_before = _q(db_conn, f"SELECT count(*) FROM document_chunk WHERE {_ids_sql('document_id')}")[0][0]

    out = SB.merge_external_source_duplicates()
    assert {k: out[k] for k in ("found", "groups", "marked", "links_moved", "decisions_copied", "rows_moved",
                                "dois_moved", "chunks_moved", "canonical_repointed", "scenarios", "left", "busy")} == {
        "found": 3, "groups": 3, "marked": 4, "links_moved": 2, "decisions_copied": 1,
        # an addition, an audit sample, a suggestion and an extraction review
        "rows_moved": 4, "dois_moved": 1, "chunks_moved": 2, "canonical_repointed": 1,
        "scenarios": 3, "left": 0, "busy": False}, out

    # Scenario links: s1's screened duplicate moved with its decision, the other stays hidden;
    # s2's kept notice took the duplicate's decision (the re-point conflict); s3's moved.
    assert _links(db_conn, s1) == {KEPT_A: "included", 9703: None}
    assert _links(db_conn, s2)[KEPT_A] == "excluded"
    assert _links(db_conn, s3) == {KEPT_B: "included"}
    assert dict(_q(db_conn, "SELECT document_id, filename FROM scenario_additions WHERE scenario_id = %s", (s1,))) \
        == {KEPT_A: "refs.ris"}
    assert dict(_q(db_conn, "SELECT document_id, filename FROM scenario_additions WHERE scenario_id = %s", (s2,))) \
        == {KEPT_A: "a.ris", 9703: "b.ris"}, "the kept notice's own addition stays, the duplicate's too"
    assert _q(db_conn, "SELECT document_id FROM double_blind_audit WHERE scenario_id = %s", (s3,)) == [(KEPT_B,)]
    assert _q(db_conn, "SELECT document_id FROM double_blind_suggested WHERE scenario_id = %s", (s1,)) == [(KEPT_A,)]
    reviews = {(r[0], r[1][:2]): r[2] for r in _q(
        db_conn, f"SELECT document_id, obs_key, status FROM extraction_review WHERE {_ids_sql('document_id')}")}
    assert reviews == {(KEPT_A, "k1"): "accepted", (KEPT_A, "k2"): "edited", (9703, "k2"): "rejected"}

    # The full text: 9701's two sections are the kept notice's now, its summary chunk stays.
    chunks = _q(db_conn, f"SELECT document_id, chunk_type, count(*) FROM document_chunk "
                         f"WHERE {_ids_sql('document_id')} GROUP BY 1, 2 ORDER BY 1, 2")
    assert chunks == [(9701, "title_abstract", 1), (KEPT_A, "fulltext_section", 2), (KEPT_A, "title_abstract", 1)]
    flags = dict(_q(db_conn, f"SELECT id, has_fulltext_chunk FROM literature_document WHERE id IN (9701, {KEPT_A})"))
    assert flags == {9701: False, KEPT_A: True}, "the flag's triggers recount both notices"
    if _q(db_conn, "SELECT to_regclass('document_search') IS NOT NULL")[0][0]:
        assert _q(db_conn, "SELECT stale FROM document_search WHERE document_id = %s", (KEPT_A,)) == [(True,)]

    # Nothing lost: every row is still there, on the kept notice or on its hidden duplicate.
    for t, n in counts_before.items():
        assert _q(db_conn, f"SELECT count(*) FROM {t} WHERE scenario_id = ANY(%s)", (list(corpus['s']),))[0][0] == n, t
    assert _q(db_conn, f"SELECT count(*) FROM extraction_review WHERE {_ids_sql('document_id')}")[0][0] == reviews_before
    assert _q(db_conn, f"SELECT count(*) FROM document_chunk WHERE {_ids_sql('document_id')}")[0][0] == chunks_before

    counts = dict(_q(db_conn, "SELECT id, article_count FROM user_scenarios WHERE id = ANY(%s)", (list(corpus['s']),)))
    assert counts == {s1: 1, s2: 2, s3: 1}, "recounted without the duplicates"


def test_a_review_moves_within_its_own_scenario(corpus, db_conn):
    """A decision belongs to the scenario it was made in: the duplicate's decision made in s1
    moves to the kept notice even though R1 decided the same observation of the kept notice in
    s2; in s2, where the kept notice has it, the duplicate's stays where it is."""
    from api import schema_boot as SB
    s1, s2, _s3 = corpus["s"]
    key = f"k2{corpus['tag']}"
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO extraction_review (scenario_id, document_id, obs_key, reviewer, status) "
                    "VALUES (%s, 9703, %s, 'R1', 'accepted')", (s1, key))
    SB.merge_external_source_duplicates()
    rows = sorted(_q(db_conn, "SELECT scenario_id, document_id, status FROM extraction_review "
                              "WHERE obs_key = %s AND reviewer = 'R1'", (key,)))
    assert rows == sorted([(s1, KEPT_A, "accepted"), (s2, KEPT_A, "edited"), (s2, 9703, "rejected")]), rows


def test_the_kept_notice_gets_what_it_lacked(corpus, db_conn):
    from api import schema_boot as SB
    SB.merge_external_source_duplicates()
    kept = _q(db_conn, f"SELECT year, authors, doi, pico_json->>'population', extraction_json IS NOT NULL, abstract "
                       f"FROM literature_document WHERE id = {KEPT_A}")[0]
    assert kept == (2021, "Doe J", corpus["doi_a"], "adults", True, "Kept abstract."), kept
    assert _q(db_conn, "SELECT doi FROM literature_document WHERE id = 9701") == [(None,)], "the DOI moved"
    # Group C: another notice holds that DOI under the same title, so the title index refuses
    # it on the kept notice: it stays on the duplicate, and the merge goes on.
    assert _q(db_conn, f"SELECT id, doi FROM literature_document WHERE id IN ({KEPT_C}, 9712) ORDER BY id") == [
        (KEPT_C, None), (9712, corpus["doi_c"])]
    # Never a value replaced: B's kept notice had its year.
    assert _q(db_conn, f"SELECT year FROM literature_document WHERE id = {KEPT_B}") == [(2020,)]


def test_every_step_is_logged_to_be_undone(corpus, db_conn):
    from api import schema_boot as SB
    s1, s2, s3 = corpus["s"]
    SB.merge_external_source_duplicates()
    assert _q(db_conn, f"SELECT duplicate_id, canonical_id, rule FROM document_merge_log "
                       f"WHERE {_ids_sql('duplicate_id')} ORDER BY duplicate_id") == [
        (9701, KEPT_A, "external_source"), (9703, KEPT_A, "external_source"),
        (9705, KEPT_B, "external_source"), (9712, KEPT_C, "external_source")]
    assert sorted(_q(db_conn, "SELECT action, scenario_id, duplicate_id, canonical_id FROM document_merge_link_log "
                              "WHERE scenario_id = ANY(%s)", (list(corpus['s']),))) == sorted([
        ("moved", s1, 9701, KEPT_A), ("moved", s3, 9705, KEPT_B), ("decision_copied", s2, 9703, KEPT_A),
        ("addition_moved", s1, 9701, KEPT_A), ("audit_moved", s3, 9705, KEPT_B),
        ("suggested_moved", s1, 9703, KEPT_A)])
    refs = _q(db_conn, f"SELECT ref, ref_id, duplicate_id, canonical_id FROM document_merge_ref_log "
                       f"WHERE {_ids_sql('duplicate_id')}")
    by_ref: dict[str, list] = {}
    for ref, ref_id, dup, keep in refs:
        by_ref.setdefault(ref, []).append((ref_id, dup, keep))
    assert sorted(by_ref["field"]) == sorted([
        ("year", 9703, KEPT_A), ("authors", 9703, KEPT_A), ("extraction_json", 9703, KEPT_A),
        ("extraction_at", 9703, KEPT_A), ("pico_json", 9701, KEPT_A), ("pico_extracted_at", 9701, KEPT_A),
        ("doi", 9701, KEPT_A)])
    assert len(by_ref["document_chunk"]) == 2 and {(d, k) for _, d, k in by_ref["document_chunk"]} == {(9701, KEPT_A)}
    assert [(d, k) for _, d, k in by_ref["extraction_review"]] == [(9703, KEPT_A)]
    assert by_ref["canonical_id"] == [("9708", 9705, KEPT_B)]


def test_bounded_batches_reach_the_same_result(corpus, db_conn, monkeypatch):
    from api import schema_boot as SB
    monkeypatch.setattr(SB, "EXTERNAL_SOURCE_MERGE_BATCH", 1)
    out = SB.merge_external_source_duplicates()
    assert out["batches"] == 3 and out["marked"] == 4 and out["left"] == 0, out
    assert _docs(db_conn)[9703] == (True, KEPT_A)


def test_a_spent_budget_leaves_the_rest_to_the_next_start(corpus, db_conn, monkeypatch):
    from api import schema_boot as SB
    monkeypatch.setattr(SB, "EXTERNAL_SOURCE_MERGE_BUDGET_S", -1.0)
    before = _snapshot(db_conn, corpus["s"])
    out = SB.merge_external_source_duplicates()
    assert out["left"] == 3 and out["marked"] == 0 and out["batches"] == 0, out
    assert _snapshot(db_conn, corpus["s"])[:5] == before[:5]
    assert SB._ensure_external_source_unique_index() == "deferred"
    assert _q(db_conn, "SELECT to_regclass(%s)", (SB.EXTERNAL_SOURCE_INDEX,)) == [(None,)]


def test_two_merges_never_run_together(corpus, db_conn):
    """A merge that finds another one holding the lock stops at once and writes nothing; so does
    an index build that finds another process building."""
    from api import schema_boot as SB
    before = _snapshot(db_conn, corpus["s"])
    merge_key, index_key = SB._lock_key("merge:external_source"), SB._lock_key(f"index:{SB.EXTERNAL_SOURCE_INDEX}")
    with db_conn.cursor() as cur:
        with db_conn.transaction():
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (merge_key,))
            out = SB.merge_external_source_duplicates()
        assert out["busy"] is True and out["marked"] == 0 and out["left"] == 3, out
        assert _snapshot(db_conn, corpus["s"])[:5] == before[:5]
        cur.execute("SELECT pg_advisory_lock(%s)", (index_key,))
        try:
            assert SB._ensure_external_source_unique_index() == "busy"
        finally:
            cur.execute("SELECT pg_advisory_unlock(%s)", (index_key,))
        assert _snapshot(db_conn, corpus["s"])[:5] == before[:5]


def _scan_nodes(node):
    yield node
    for child in node.get("Plans", ()):
        yield from _scan_nodes(child)


FILLER_DOCS = (96_000_001, 96_003_000)
#: The indexes production has on the columns the merge reads by (schema_boot creates them at
#: startup), created here when the test database lacks them, and dropped again afterwards.
_PROD_INDEXES = (
    ("ix_litdoc_external_id",
     "CREATE INDEX ix_litdoc_external_id ON literature_document (external_id) WHERE external_id IS NOT NULL"),
    ("ix_article_scenarios_document", "CREATE INDEX ix_article_scenarios_document ON article_scenarios (document_id)"),
    ("ix_doc_chunk_doc_type", "CREATE INDEX ix_doc_chunk_doc_type ON document_chunk (document_id, chunk_type)"),
)


@pytest.fixture
def big_tables(db_conn):
    """Enough unrelated rows in the tables that the planner faces the trade-off of production:
    on ten rows, walking a whole index costs nothing and it does so. Everything is taken back
    afterwards, the dead rows and the statistics too: later tests check plans of their own."""
    lo, hi = FILLER_DOCS
    created = []
    with db_conn.cursor() as cur:
        for name, ddl in _PROD_INDEXES:
            cur.execute("SELECT to_regclass(%s) IS NULL", (name,))
            if cur.fetchone()[0]:
                cur.execute(ddl)
                created.append(name)
        cur.execute(f"""INSERT INTO literature_document (id, title, source, project_context)
                        SELECT g, 'filler', 'filler', 'filler-xsd' FROM generate_series({lo}, {hi}) g""")
        # Half of them full text, as in production: reading by chunk type is no shortcut.
        cur.execute(f"""INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type)
                        SELECT {lo} + (g % {hi - lo + 1}), g, 'filler',
                               CASE WHEN g % 2 = 0 THEN 'title_abstract' ELSE 'fulltext_section' END
                        FROM generate_series(1, 15000) g""")
        cur.execute(f"""INSERT INTO article_scenarios (scenario_id, document_id)
                        SELECT 'xsd-filler-' || (g / 100), {lo} + (g % {hi - lo + 1})
                        FROM generate_series(1, 30000) g ON CONFLICT DO NOTHING""")
        cur.execute(f"""INSERT INTO extraction_review (scenario_id, document_id, obs_key, reviewer, status)
                        SELECT 'xsd-filler-0', {lo} + (g % {hi - lo + 1}), 'k' || g, 'R', 'accepted'
                        FROM generate_series(1, 10000) g""")
        for t in ("literature_document", "document_chunk", "article_scenarios", "extraction_review"):
            cur.execute(f"ANALYZE {t}")
    yield
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id LIKE 'xsd-filler-%'")
        for t in ("extraction_review", "document_chunk"):
            cur.execute(f"DELETE FROM {t} WHERE document_id BETWEEN {lo} AND {hi}")
        cur.execute(f"DELETE FROM literature_document WHERE id BETWEEN {lo} AND {hi}")
        cur.execute("SELECT to_regclass('document_search') IS NOT NULL")
        if cur.fetchone()[0]:
            cur.execute(f"DELETE FROM document_search WHERE document_id BETWEEN {lo} AND {hi}")
        for name in created:
            cur.execute(f"DROP INDEX IF EXISTS {name}")
        for t in ("literature_document", "document_chunk", "article_scenarios", "extraction_review"):
            cur.execute(f"VACUUM ANALYZE {t}")


#: What each big table may be read by, in a merge batch: the ids of the notices, a row's own
#: key, the external identifier of the batch's groups. Never a chunk type (it has an index too,
#: and would read every full-text chunk of the library) nor a scenario alone.
_READ_BY = {"document_chunk": r"\bdocument_id\b",
            "article_scenarios": r"\bdocument_id\b",
            "extraction_review": r"\bdocument_id\b|\bid\b",
            "literature_document": r"\bid\b|\bexternal_id\b"}
#: The two statements that read the whole library on purpose, once per merge and not per batch:
#: the search for the groups, and the older duplicates of a marked notice (no index on
#: `canonical_id`). And the recount of a touched scenario, which reads that scenario's links.
_WHOLE_READS = ("GROUP BY project_context, external_id, source", "WHERE d.canonical_id = u.d",
                "UPDATE user_scenarios SET article_count")


def test_no_statement_scans_the_chunks_or_the_links(corpus, big_tables, db_conn):
    """Every statement of a merge batch reads `document_chunk` (110 GB in production), the
    links, the extraction reviews and the notices through an index CONDITION on the ids: with
    sequential scans priced out, every scan of those tables is an index scan whose `Index Cond`
    (or a bitmap scan whose `Recheck Cond`) names a document id, a row's key or the external
    identifier. A full index scan, which the planner picks when a sequential scan is priced out
    and nothing narrows the read, fails too, and so does a read by chunk type. Explained
    afterwards with the same parameters (the first row of a statement sent for many rows),
    never executed twice."""
    from sqlalchemy import event
    from api import schema_boot as SB
    seen: list[tuple[str, object]] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        seen.append((statement, parameters[0] if executemany else parameters))
    event.listen(main.engine, "before_cursor_execute", _record)
    try:
        assert SB.merge_external_source_duplicates()["marked"] == 4
    finally:
        event.remove(main.engine, "before_cursor_execute", _record)
    checked = {t: 0 for t in _READ_BY}
    raw = main.engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("SET LOCAL enable_seqscan = off")      # LOCAL: the pooled session keeps nothing
        for statement, parameters in seen:
            if not any(t in statement for t in _READ_BY) or "to_regclass" in statement \
                    or any(w in statement for w in _WHOLE_READS):
                continue
            cur.execute("EXPLAIN (FORMAT JSON) " + statement, parameters)
            plan = cur.fetchone()[0]
            plan = json.loads(plan) if isinstance(plan, str) else plan
            for n in _scan_nodes(plan[0]["Plan"]):
                table = n.get("Relation Name")
                if table not in _READ_BY or n["Node Type"] == "ModifyTable":
                    continue
                assert n["Node Type"] in ("Index Scan", "Index Only Scan", "Bitmap Heap Scan"), (statement, n)
                cond = n.get("Index Cond") or n.get("Recheck Cond") or ""
                assert re.search(_READ_BY[table], cond), (statement, n)
                checked[table] += 1
    finally:
        raw.rollback()
        raw.close()
    # Each table was read at least once: the chunks moved, the links, the reviews and the
    # notices looked up.
    assert all(checked.values()), checked


def test_a_later_ingest_of_the_same_key_goes_to_the_kept_notice(corpus, db_conn):
    from api import schema_boot as SB
    from api.documents import DocumentIn, create_document
    from api.sources import _ingest_doc_direct
    assert SB._ensure_external_source_unique_index() == "ok"
    doc_id, is_new = _ingest_doc_direct(source="pubmed", title="A title", abstract=None, year=None, url=None,
                                        external_id=corpus["eid_a"], doi=None, project_context="literev")
    assert (doc_id, is_new) == (KEPT_A, False), "never the marked duplicate that keeps the identifier"
    # POST /documents inserts without an id: a table built by the suite has no sequence behind
    # it, so it gets one for the call (in our id range), and loses it after.
    no_default = _q(db_conn, "SELECT column_default IS NULL FROM information_schema.columns "
                             "WHERE table_schema = current_schema() AND table_name = 'literature_document' "
                             "AND column_name = 'id'") == [(True,)]
    with db_conn.cursor() as cur:
        if no_default:
            cur.execute(f"CREATE SEQUENCE IF NOT EXISTS xsd_test_seq START {IDS[1] - 4}")
            cur.execute("ALTER TABLE literature_document ALTER COLUMN id SET DEFAULT nextval('xsd_test_seq')")
        try:
            out = create_document(DocumentIn(source="pubmed", title="A title", external_id=corpus["eid_a"],
                                             project_context="literev"), None)
        finally:
            if no_default:
                cur.execute("ALTER TABLE literature_document ALTER COLUMN id DROP DEFAULT")
                cur.execute("DROP SEQUENCE IF EXISTS xsd_test_seq")
    assert out == {"id": KEPT_A, "deduplicated": True}, out
    # The PubMed lookups that link a PMID already held without ingesting it (the living review
    # here; the populate reads the same way): the kept notice, not the first row met.
    import living_review_scheduler as L
    pmid = corpus["eid_a"][len("pmid:"):]
    assert L._known_pmids([pmid]) == {pmid: KEPT_A}
    # The race the index closes: an insert that passed every check is refused.
    assert _q(db_conn, "INSERT INTO literature_document (id, title, source, external_id, project_context) "
                       "VALUES (9729, 'A title', 'pubmed', %s, 'literev') ON CONFLICT DO NOTHING RETURNING id",
              (corpus["eid_a"],)) == []
    # Another project or another source is another notice.
    assert _q(db_conn, "INSERT INTO literature_document (id, title, source, external_id, project_context) "
                       "VALUES (9729, 'A title', 'pubmed', %s, 'eva') ON CONFLICT DO NOTHING RETURNING id",
              (corpus["eid_a"],)) == [(9729,)]


def test_the_merge_key_is_the_index_s():
    """The merge groups exactly what the index refuses: the same columns, the same predicate,
    a missing project or source left alone as the index leaves it (NULLs are distinct)."""
    import inspect
    from api import schema_boot as SB
    groups = inspect.getsource(SB._external_source_groups)
    batch = inspect.getsource(SB._merge_external_source_batch)
    assert "(project_context, external_id, source)" in SB._EXTERNAL_SOURCE_INDEX_SQL
    assert "GROUP BY project_context, external_id, source" in groups
    assert "PARTITION BY d.project_context, d.external_id, d.source" in batch
    for clause in ("external_id IS NOT NULL", "external_id <> ''", "(is_duplicate IS NULL OR is_duplicate = FALSE)"):
        assert clause in SB._EXTERNAL_SOURCE_INDEX_SQL and clause in groups, clause
    assert "project_context IS NOT NULL" in groups and "source IS NOT NULL" in groups
    assert "CONCURRENTLY" in SB._EXTERNAL_SOURCE_INDEX_SQL
    assert "uq_litdoc_external_source " not in inspect.getsource(SB._ensure_performance_indexes)
