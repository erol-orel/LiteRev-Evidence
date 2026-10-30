""""We hold the full text" is a stored flag the database keeps right (Cost PR C, item B).

The question "has this article a stored full-text chunk?" was a correlated EXISTS on
`document_chunk` inside the worker's and the panels' predicates. Probed row by row, it killed
the parallel plans: measured on production, the PICO worker's query went from 2 s to 10 s and
the library status from 1.3 s to 5.2 s. The answer now lives on the article
(`literature_document.has_fulltext_chunk`), kept true or false by statement-level triggers on
`document_chunk` (insert, delete, update, truncate), and reconciled in batches at boot.

The rule does not change: a chunk of FULLTEXT_CHUNK_TYPES stored, never the `has_fulltext`
flag that a link found by Unpaywall long set with no text behind it.
"""
from __future__ import annotations

import threading
import time

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from conftest import ensure_document_columns  # noqa: E402

IDS = list(range(98101, 98109))
SID = "usr-ft-flag-test"


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                        # noqa: BLE001
        return False


@pytest.fixture()
def docs(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding TEXT")
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (IDS,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))
        for i in IDS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, project_context, source) "
                        "VALUES (%s, %s, 'an abstract', 'literev', 'pubmed')", (i, f"doc {i}"))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (IDS,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))
        if created:
            cur.execute("DROP TABLE document_chunk")


def _flags(conn) -> dict[int, bool]:
    with conn.cursor() as cur:
        cur.execute("SELECT id, has_fulltext_chunk FROM literature_document WHERE id = ANY(%s)", (IDS,))
        return {int(i): bool(f) for i, f in cur.fetchall()}


def _chunk(cur, doc, kind="fulltext_section", idx=0):
    cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                "VALUES (%s, %s, 'Methods. Results. Discussion.', %s) RETURNING id", (doc, idx, kind))
    return cur.fetchone()[0]


def test_the_flag_follows_every_write_on_the_chunks(docs):
    a, b, c, d, e, f, g, h = IDS
    with docs.cursor() as cur:
        _chunk(cur, a)                                       # a full text: on
        _chunk(cur, b, "title_abstract")                     # an abstract only: off
        c1, c2 = _chunk(cur, c), _chunk(cur, c, idx=1)
        dchunk = _chunk(cur, d, "full_text")                 # the legacy type counts too
        echunk = _chunk(cur, e)
    got = _flags(docs)
    assert got[a] and got[c] and got[d] and got[e] and not got[b] and not got[f]

    with docs.cursor() as cur:
        cur.execute("DELETE FROM document_chunk WHERE id = %s", (c1,))
    assert _flags(docs)[c], "one of two chunks deleted: the text is still held"
    with docs.cursor() as cur:
        cur.execute("DELETE FROM document_chunk WHERE id = %s", (c2,))
    assert not _flags(docs)[c], "the last chunk deleted: no text held"

    with docs.cursor() as cur:
        cur.execute("UPDATE document_chunk SET chunk_type = 'fulltext_refused' WHERE id = %s", (dchunk,))
    assert not _flags(docs)[d], "relabelled away from a full-text type"
    with docs.cursor() as cur:
        cur.execute("UPDATE document_chunk SET chunk_type = 'fulltext_section' WHERE id = %s", (dchunk,))
    assert _flags(docs)[d], "relabelled back"

    with docs.cursor() as cur:
        cur.execute("UPDATE document_chunk SET document_id = %s WHERE id = %s", (f, echunk))
    got = _flags(docs)
    assert not got[e] and got[f], "a chunk moved to another document moves the flag with it"

    # An embedding written: neither the type nor the document changed, no article is touched.
    with docs.cursor() as cur:
        cur.execute("SELECT xmin::text FROM literature_document WHERE id = %s", (f,))
        before = cur.fetchone()[0]
        cur.execute("UPDATE document_chunk SET embedding = '[0.1]' WHERE id = %s", (echunk,))
        cur.execute("SELECT xmin::text, has_fulltext_chunk FROM literature_document WHERE id = %s", (f,))
        after, flag = cur.fetchone()
    assert after == before and flag is True

    # A bulk insert of abstract chunks writes no flag at all: no article row version moves.
    with docs.cursor() as cur:
        cur.execute("SELECT id, xmin::text FROM literature_document WHERE id = ANY(%s) ORDER BY id", (IDS,))
        before_rows = cur.fetchall()
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                    "SELECT i, 5, 'Title. Abstract.', 'title_abstract' FROM unnest(%s::bigint[]) i", (IDS,))
        cur.execute("SELECT id, xmin::text FROM literature_document WHERE id = ANY(%s) ORDER BY id", (IDS,))
        assert cur.fetchall() == before_rows


def test_a_document_deleted_with_its_chunks_raises_nothing(docs):
    """The cascade of a document delete runs the delete trigger on rows whose parent is gone."""
    g, h = IDS[6], IDS[7]
    with docs.cursor() as cur:
        cur.execute("ALTER TABLE document_chunk DROP CONSTRAINT IF EXISTS ftflag_test_fk")
        cur.execute("ALTER TABLE document_chunk ADD CONSTRAINT ftflag_test_fk FOREIGN KEY (document_id) "
                    "REFERENCES literature_document (id) ON DELETE CASCADE NOT VALID")
        try:
            _chunk(cur, g)
            _chunk(cur, h)
            cur.execute("DELETE FROM literature_document WHERE id = %s", (g,))
            cur.execute("SELECT COUNT(*) FROM document_chunk WHERE document_id = %s", (g,))
            assert cur.fetchone()[0] == 0
            assert _flags(docs)[h] is True
        finally:
            cur.execute("ALTER TABLE document_chunk DROP CONSTRAINT IF EXISTS ftflag_test_fk")


def test_a_concurrent_insert_is_never_lost_behind_a_delete(docs):
    """T1 inserts a second chunk on an article whose flag is already on, and holds its
    transaction; T2 deletes the first chunk. T2's recount must wait for T1 and see its chunk:
    an insert that only switched the flag on when it was off, and took no lock, let T2 count
    without it and leave the flag off behind a stored text."""
    import psycopg

    a = IDS[0]
    with docs.cursor() as cur:
        first = _chunk(cur, a)
    assert _flags(docs)[a]
    info = docs.info
    t1 = psycopg.connect(host=info.host, port=info.port, dbname=info.dbname, user=info.user,
                         password=info.password)
    t2 = psycopg.connect(host=info.host, port=info.port, dbname=info.dbname, user=info.user,
                         password=info.password, autocommit=True)
    try:
        with t1.cursor() as cur:
            _chunk(cur, a, idx=1)                            # T1 holds its insert, uncommitted
        done = threading.Event()

        def delete_first():
            with t2.cursor() as cur:
                cur.execute("DELETE FROM document_chunk WHERE id = %s", (first,))
            done.set()
        th = threading.Thread(target=delete_first)
        th.start()
        time.sleep(0.5)
        assert not done.is_set(), "the recount must wait for the insert's lock"
        t1.commit()
        th.join(10)
        assert done.is_set()
        assert _flags(docs)[a] is True, "the text T1 stored is held"
    finally:
        t1.close()
        t2.close()


def test_a_reconcile_never_unsets_the_flag_behind_a_concurrent_insert(docs):
    """The reconcile's unset pass was one `UPDATE ... WHERE flag AND NOT EXISTS (chunk)`.
    Waiting for the lock a concurrent insert holds on the article, it rechecked the row but not
    its subquery, which kept the statement's older snapshot: it set the flag FALSE behind the
    chunk the insert had just committed (third review of Cost PR C). It locks first, in id
    order, then counts in a new statement, as the trigger's recount does."""
    import psycopg

    a = IDS[0]
    with docs.cursor() as cur:
        cur.execute("UPDATE literature_document SET has_fulltext_chunk = TRUE WHERE id = %s", (a,))
    info = docs.info
    t1 = psycopg.connect(host=info.host, port=info.port, dbname=info.dbname, user=info.user,
                         password=info.password)
    try:
        with t1.cursor() as cur:
            _chunk(cur, a)                                   # T1 holds its insert, uncommitted
        got: dict = {}
        th = threading.Thread(target=lambda: got.update(main.reconcile_fulltext_chunk_flag(full=True)))
        th.start()
        time.sleep(0.5)
        assert th.is_alive(), "the unset pass waits for the insert's lock"
        t1.commit()
        th.join(15)
        assert not th.is_alive() and "set_false" in got
        assert _flags(docs)[a] is True, "the text T1 stored is held"
    finally:
        t1.close()


def test_a_reconcile_fixes_what_was_written_without_triggers_then_changes_nothing(docs):
    a, b = IDS[0], IDS[1]
    with docs.cursor() as cur:
        cur.execute("ALTER TABLE document_chunk DISABLE TRIGGER trg_fulltext_flag_ins")
        try:
            _chunk(cur, a)
        finally:
            cur.execute("ALTER TABLE document_chunk ENABLE TRIGGER trg_fulltext_flag_ins")
        cur.execute("UPDATE literature_document SET has_fulltext_chunk = TRUE WHERE id = %s", (b,))
    got = _flags(docs)
    assert got[a] is False and got[b] is True, "the drift the reconcile is for"
    first = main.reconcile_fulltext_chunk_flag(full=True, batch=2)
    assert first["set_true"] >= 1 and first["set_false"] >= 1
    got = _flags(docs)
    assert got[a] is True and got[b] is False
    again = main.reconcile_fulltext_chunk_flag(full=True)
    assert again["set_true"] == 0 and again["set_false"] == 0


def test_the_ensure_is_idempotent_and_creates_every_trigger(docs):
    main._ensure_fulltext_chunk_flag(full=True)
    main._ensure_fulltext_chunk_flag(full=True)
    with docs.cursor() as cur:
        cur.execute("SELECT tgname FROM pg_trigger WHERE tgrelid = to_regclass('document_chunk') "
                    "AND NOT tgisinternal")
        names = {r[0] for r in cur.fetchall()}
    assert set(main.FULLTEXT_FLAG_TRIGGERS) <= names
    # Each trigger exists once, at statement level, whatever the number of boots.
    with docs.cursor() as cur:
        cur.execute("SELECT tgname, COUNT(*) FROM pg_trigger WHERE tgrelid = to_regclass('document_chunk') "
                    "AND tgname LIKE 'trg_fulltext_flag%%' GROUP BY 1")
        assert all(n == 1 for _name, n in cur.fetchall())


# ── Every reader asks the column, none probes the chunks ─────────────────────

def test_no_reader_of_the_text_held_probes_the_chunks():
    from api import enrichment as E
    from api import extraction as X
    from api import pipeline as P
    from api import schema_boot as SB
    from api import scenario_store as S
    readers = {
        "has_fulltext_chunk_sql": S.has_fulltext_chunk_sql("d"),
        "NO_FULLTEXT_CHUNK_SQL": P.NO_FULLTEXT_CHUNK_SQL,
        "fulltext_todo_sql": P.fulltext_todo_sql(),
        "pico_todo_sql": E.pico_todo_sql("ld"),
        "extraction_text_sql": X.extraction_text_sql("d"),
        "extraction_possible_sql": X.extraction_possible_sql("d"),
        "library_fulltext_held_sql": E.library_fulltext_held_sql(),
        "library_fulltext_todo_sql": E.library_fulltext_todo_sql(),
        "_scope_counts_sql": E._scope_counts_sql(),
        "background_pico_sql": SB.background_pico_sql(),
        "_ARTICLE_ROWS_SQL": X._ARTICLE_ROWS_SQL,
    }
    for name, sql in readers.items():
        assert "document_chunk" not in sql, name
    # The corpus counter keeps its "no chunk at all" line (title_abstract included), which
    # is not the full-text question; its full-text column reads the flag.
    counts = S.scenario_counts_sql()
    assert "'fulltext_section'" not in counts and "d.has_fulltext_chunk" in counts
    assert not hasattr(S, "held_fulltext_ids_sql"), "the semi-join is gone with the probes"
    # The counters and filters the sweep had missed (second review of Cost PR C): the
    # variable register's full-text coverage and modality read the Unpaywall LINK flag, and
    # the assistant's counter, the corpus tab's filter and column, the PRISMA card, the GESICA
    # counters and the library's coverage probed the chunks, `fulltext_section` only, so an
    # article holding legacy `full_text` chunks was abstract-only there and a full text for
    # the extraction. Each now reads the flag.
    import inspect
    from api import assistant, corpus, gesica, review, scenarios, variables_of_interest as V
    for fn in (assistant.ask_stream_filtered, scenarios.get_user_scenario_corpus, review.get_user_scenario_prisma,
               gesica.get_scenario_detail, V._head_counts):
        src = inspect.getsource(fn)
        assert "chunk_type = 'fulltext_section'" not in src, fn.__name__
        assert "has_fulltext_chunk_sql(" in src, fn.__name__
        assert "d.has_fulltext IS TRUE" not in src, fn.__name__
    # The Stats tab's full-text figures (WP-16 moved the heatmap to api/corpus.py and wrote
    # both readers as SQL constants): the flag, never the chunks.
    for name in ("FULLTEXT_BY_SOURCE_SQL", "SCENARIO_MATRICES_SQL"):
        sql = getattr(corpus, name)
        assert S.has_fulltext_chunk_sql("d") in sql and "document_chunk" not in sql, name
        assert "d.has_fulltext IS TRUE" not in sql, name
    modality = dict(V._VALUE_SOURCES)["has_fulltext"]
    assert "has_fulltext_chunk" in modality and "d.has_fulltext IS" not in modality


def test_the_plans_of_the_worker_the_rows_and_the_panel_have_no_subplan_on_the_chunks(docs):
    from api import enrichment as E
    from api import extraction as X
    from api import schema_boot as SB
    from api.scenario_store import relevant_gate_sql
    sqls = {
        "background_pico_sql": (SB.background_pico_sql(), {"lim": 50}),
        "_ARTICLE_ROWS_SQL": (X._ARTICLE_ROWS_SQL.format(gate=relevant_gate_sql("d", "ars", ":thr")),
                              {"sid": SID, "thr": 0.5}),
        "_scope_counts_sql": (E._scope_counts_sql(), {"sid": SID}),
    }
    from sqlalchemy import text
    with main.engine.connect() as conn:
        for name, (sql, params) in sqls.items():
            plan = "\n".join(r[0] for r in conn.execute(text("EXPLAIN " + sql), params))
            assert "document_chunk" not in plan, f"{name}:\n{plan}"
