"""The startup DDL never waits long for a table, and the archived duplicate HNSW index goes.

- `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` takes the table to itself before it checks the
  column, so a restart during the nightly pg_dump (which reads every table for about twelve
  minutes) held `import main`, /health and the deploy. `_exec_ddl_isolated` now skips a
  statement whose columns all exist (a normal boot takes no ACCESS EXCLUSIVE lock), and runs
  the others under `SET LOCAL lock_timeout`: past it, the statement is logged and recorded,
  the startup goes on, and the next start runs it again.
- `document_chunk_embedding_hnsw` (built once by scripts/archive/_build_hnsw.py) repeated
  `ix_doc_chunk_embedding_hnsw` (built at startup): 33 GB each in production. The startup
  drops the archived one, CONCURRENTLY, and only once its twin exists and is valid.
"""
from __future__ import annotations

import inspect
import logging

import pytest

pytest.importorskip("fastapi")

import api.schema_boot as SB


# ── Pure: the parser of the statements that only add columns ─────────────────


def test_a_statement_that_only_adds_columns_is_read_with_its_columns():
    assert SB._added_columns(
        "ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS screening_batch_id BIGINT"
    ) == ("article_scenarios", ["screening_batch_id"])
    multi = """
        ALTER TABLE article_scenarios
        ADD COLUMN IF NOT EXISTS reviewer_1_status  VARCHAR(20),
        -- a comment, with a comma, and (parentheses)
        ADD COLUMN IF NOT EXISTS ratio NUMERIC(5,2) DEFAULT 0,
        ADD COLUMN IF NOT EXISTS Folder_Id VARCHAR(40) REFERENCES user_scenario_folders(id) ON DELETE SET NULL
    """
    assert SB._added_columns(multi) == ("article_scenarios", ["reviewer_1_status", "ratio", "folder_id"])


@pytest.mark.parametrize("sql", [
    "ALTER TABLE scenario_settings ALTER COLUMN similarity_threshold DROP DEFAULT",
    "ALTER TABLE t ADD COLUMN IF NOT EXISTS a INT, ALTER COLUMN a SET DEFAULT 0",
    "ALTER TABLE t ADD COLUMN a INT",
    "ALTER TABLE literature_document DROP COLUMN IF EXISTS screening_status",
    "CREATE TABLE IF NOT EXISTS t (a INT)",
    "UPDATE t SET a = 1",
])
def test_any_other_statement_is_always_sent(sql):
    assert SB._added_columns(sql) is None


def test_every_statement_runs_under_a_lock_timeout_after_the_column_check():
    src = inspect.getsource(SB._exec_ddl_isolated)
    assert SB.STARTUP_DDL_LOCK_TIMEOUT == "5s"
    check = src.index("_columns_already_there(_c, _sql)")
    timeout = src.index("SET LOCAL lock_timeout = '{STARTUP_DDL_LOCK_TIMEOUT}'")
    run = src.index("_c.execute(text(_sql))")
    assert check < timeout < run
    assert "_is_lock_timeout(_e)" in src


def test_the_archived_hnsw_duplicate_is_dropped_after_its_twin_is_checked():
    assert SB.DUPLICATE_INDEXES == (("document_chunk_embedding_hnsw", "ix_doc_chunk_embedding_hnsw"),)
    perf = inspect.getsource(SB._ensure_performance_indexes)
    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_doc_chunk_embedding_hnsw" in perf
    assert "document_chunk_embedding_hnsw ON" not in perf, "the startup never builds the duplicate"
    assert perf.index("ix_doc_chunk_embedding_hnsw ") < perf.index("_drop_duplicate_index(_dup, _keep)")
    drop = inspect.getsource(SB._drop_duplicate_index)
    assert "indisvalid" in drop and "_drop_index_concurrently(duplicate)" in drop
    assert "DROP INDEX CONCURRENTLY IF EXISTS" in inspect.getsource(SB._drop_index_concurrently)


# ── Against a database ───────────────────────────────────────────────────────


@pytest.fixture()
def own_table(scratch_schema):
    """A table `probe (id int, here int)` in a schema of the test's own (nothing else on the
    search path), and a psycopg connection to it."""
    conn = scratch_schema(public=False)
    conn.execute("CREATE TABLE probe (id int, here int)")
    return conn


def _hold_a_read(conn):
    """What pg_dump holds on every table: ACCESS SHARE, in an open transaction."""
    conn.autocommit = False
    conn.execute("LOCK TABLE probe IN ACCESS SHARE MODE")


def test_a_boot_behind_a_long_read_skips_what_exists_and_gives_up_on_the_rest(
        own_table, test_database, monkeypatch, caplog):
    import throwaway_db

    monkeypatch.setattr(SB, "STARTUP_DDL_LOCK_TIMEOUT", "300ms")
    reader = throwaway_db._connect(test_database)
    reader.execute(f"SET search_path = {own_table.execute('SHOW search_path').fetchone()[0]}")
    _hold_a_read(reader)
    try:
        # The column exists: nothing is sent, so nothing waits.
        assert SB._exec_ddl_isolated(["ALTER TABLE probe ADD COLUMN IF NOT EXISTS here int"],
                                     "probe", record=False) == []
        # It does not: the statement gives up at the timeout, is logged, and the boot goes on.
        with caplog.at_level(logging.WARNING):
            failed = SB._exec_ddl_isolated(["ALTER TABLE probe ADD COLUMN IF NOT EXISTS missing int"],
                                           "probe", record=False)
        assert failed == ["ALTER TABLE probe ADD COLUMN IF NOT EXISTS missing int"]
        assert "réessayée au prochain démarrage" in caplog.text
    finally:
        reader.rollback()
        reader.close()
    # The next start, with the table free, adds it.
    assert SB._exec_ddl_isolated(["ALTER TABLE probe ADD COLUMN IF NOT EXISTS missing int"],
                                 "probe", record=False) == []
    cols = {r[0] for r in own_table.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'probe'")}
    assert cols == {"id", "here", "missing"}


def test_a_duplicate_index_goes_only_when_its_twin_is_valid(own_table):
    def present(name):
        return own_table.execute("SELECT to_regclass(%s) IS NOT NULL", (name,)).fetchone()[0]

    own_table.execute("CREATE INDEX probe_dup ON probe (id)")
    assert SB._drop_duplicate_index("probe_dup", "probe_keep") is False, "no twin: kept"
    assert present("probe_dup")
    own_table.execute("CREATE INDEX probe_keep ON probe (id)")
    assert SB._drop_duplicate_index("probe_dup", "probe_keep") is True
    assert not present("probe_dup") and present("probe_keep")
    assert SB._drop_duplicate_index("probe_dup", "probe_keep") is False, "already gone"


def test_a_default_or_a_not_null_already_so_asks_for_no_lock(own_table):
    """The deploy of 27 December 2026 was rolled back over a DROP DEFAULT with nothing to drop."""
    class _Conn:                                   # the check reads through `text()`
        def execute(self, stmt, params=None):
            sql = str(stmt)
            for k in (params or {}):
                sql = sql.replace(f":{k}", f"%({k})s")
            return _Row(own_table.execute(sql, params))

    class _Row:
        def __init__(self, cur):
            self.cur = cur

        def first(self):
            return self.cur.fetchone()

    def so(sql):
        return SB._column_already_so(_Conn(), sql)

    assert so("ALTER TABLE probe ALTER COLUMN here DROP DEFAULT") is True
    assert so("ALTER TABLE probe ALTER COLUMN here SET DEFAULT 3") is False
    assert so("ALTER TABLE probe ALTER COLUMN here SET NOT NULL") is False
    own_table.execute("ALTER TABLE probe ALTER COLUMN here SET DEFAULT 3, ALTER COLUMN here SET NOT NULL")
    assert so("ALTER TABLE probe ALTER COLUMN here DROP DEFAULT") is False
    assert so("ALTER TABLE probe ALTER COLUMN here SET DEFAULT 3") is True
    assert so("ALTER TABLE probe ALTER COLUMN here SET NOT NULL") is True
    assert so("ALTER TABLE probe ALTER COLUMN gone DROP DEFAULT") is False
