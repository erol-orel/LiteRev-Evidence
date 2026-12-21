"""The suite runs on a database of its own, with the real schema, and every test leaves it as
it found it (audit A10-01, A10-03).

The machinery is in tests/conftest.py and tests/throwaway_db.py: the session creates a
throwaway database next to the one `DB_URL` names, builds it with the real schema, empties after
each test the tables the test wrote to, and fails a test that changed the schema. These tests
pin that machinery on a database of their own (`scratch_database`), so that a reset that stopped
emptying a table, or stopped seeing a dropped column, fails here rather than letting the suite
drift back to depending on its order. tests/test_fresh_db_bootstrap.py pins that the session's
schema is the one a brand-new database gets.
"""
from __future__ import annotations

import os
import pathlib
import re

import pytest

import throwaway_db

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_no_test_reloads_a_module():
    """`importlib.reload` re-executes a module in the middle of the session: its routes were
    registered on the app a second time (FastAPI warned of the duplicate operation ids), and
    every module that had imported a name from it kept the old object. A setting read from the
    environment has a function that reads it at call time instead
    (`api.search.ranked_pass_max_from_env`, `living_review_scheduler.max_results_from_env`)."""
    offenders = []
    for path in sorted((ROOT / "tests").glob("*.py")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if re.search(r"\bimportlib\.reload\(|\breload\(", code) and "`" not in code:
                offenders.append(f"{path.name}:{n}")
    assert not offenders, f"a test reloads a module: {offenders}"


def test_the_session_runs_on_a_database_of_its_own(test_database):
    if test_database is None:
        pytest.skip("No reachable Postgres at DB_URL; skipping integration tests.")
    import main
    from conftest import _SESSION_DB
    from sqlalchemy.engine import make_url

    original = make_url(_SESSION_DB["original"]).database
    assert main.engine.url.database == test_database.database
    assert make_url(os.environ["DB_URL"]).database == test_database.database
    assert re.fullmatch(re.escape(original[:50]) + r".*_t[0-9a-f]{8}", test_database.database), (
        test_database.database, original)


def test_a_database_that_cannot_be_created_never_leaves_db_url_on_the_one_named(monkeypatch):
    """A role without CREATEDB reaches the server and fails only the CREATE: the session must
    not go on with DB_URL on that database, where `import main` runs its startup DDL."""
    import conftest

    def refused(raw):
        raise RuntimeError("permission denied to create database\nDETAIL: more")

    named = "postgresql+psycopg://app:pw@127.0.0.1:5432/production_like"
    monkeypatch.setenv("DB_URL", named)
    monkeypatch.setattr(conftest.throwaway_db, "create", refused)
    for key, value in list(conftest._SESSION_DB.items()):
        monkeypatch.setitem(conftest._SESSION_DB, key, value)
    conftest.pytest_configure(None)
    assert os.environ["DB_URL"] == conftest.UNREACHABLE_DB_URL
    assert conftest._SESSION_DB["error"] == "permission denied to create database"
    with pytest.raises(pytest.skip.Exception, match="No throwaway database could be created"):
        conftest._no_database_skip()


def _rows(conn, sql, *args):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def test_the_reset_empties_what_a_test_wrote_and_restarts_its_ids(scratch_database):
    url = throwaway_db.make_url_of(scratch_database)
    resetter = throwaway_db.Resetter(url)
    try:
        with scratch_database.cursor() as cur:
            cur.execute("INSERT INTO literature_document (title, source) VALUES ('A', 'pubmed') RETURNING id")
            assert cur.fetchone() == (1,)
            cur.execute("INSERT INTO user_scenarios (id, name, query) VALUES ('usr-reset', 'r', 'q')")
            cur.execute("INSERT INTO schema_migration (name, detail) VALUES ('written-by-a-test', 'x')")
        before = resetter.fingerprint
        assert resetter.reset() == before, "rows are not a change of schema"
        assert _rows(scratch_database, "SELECT COUNT(*) FROM literature_document") == [(0,)]
        assert _rows(scratch_database, "SELECT COUNT(*) FROM user_scenarios") == [(0,)]
        assert _rows(scratch_database, "SELECT name FROM schema_migration WHERE name = 'written-by-a-test'") == []
        # The boot's own ledger rows are kept: a migration recorded at boot stays recorded.
        assert _rows(scratch_database, "SELECT COUNT(*) FROM schema_migration")[0][0] >= 1
        with scratch_database.cursor() as cur:
            cur.execute("INSERT INTO literature_document (title, source) VALUES ('B', 'pubmed') RETURNING id")
            assert cur.fetchone() == (1,), "the ids start over"
    finally:
        resetter.close()


def test_the_reset_sees_a_changed_schema(scratch_database):
    url = throwaway_db.make_url_of(scratch_database)
    resetter = throwaway_db.Resetter(url)
    try:
        before = resetter.fingerprint
        with scratch_database.cursor() as cur:
            cur.execute("ALTER TABLE literature_document DROP COLUMN pico_attempts")
        assert resetter.reset() != before, "a dropped column went unseen"
        with scratch_database.cursor() as cur:
            cur.execute("ALTER TABLE literature_document ADD COLUMN pico_attempts INTEGER DEFAULT 0")
            cur.execute("CREATE INDEX ix_a_test_left_behind ON user_scenarios (name)")
        assert resetter.reset() != before, "an index left behind went unseen"
        with scratch_database.cursor() as cur:
            cur.execute("DROP INDEX ix_a_test_left_behind")
        assert resetter.reset() == before
    finally:
        resetter.close()
