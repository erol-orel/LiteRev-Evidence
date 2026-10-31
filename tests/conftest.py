"""Shared pytest setup for the LiteRev backend tests.

`main.py` reads DB_URL and WRITE_API_KEY at import time (and raises if missing),
but `create_engine(DB_URL)` is lazy - so importing `main` needs the env vars set
but NOT a reachable database (its startup DDL is wrapped in try/except). Pure
tests therefore run with a dummy DB_URL; integration tests use the `db_conn`
fixture (a raw psycopg connection), which skips cleanly when no Postgres is
reachable, so CI without a DB service still passes on the pure-logic tests.
"""
import os

# Must be set BEFORE `import main` anywhere in the session.
os.environ.setdefault("WRITE_API_KEY", "test-write-key")
os.environ.setdefault("DB_URL", "postgresql+psycopg://u:p@127.0.0.1:1/nodb")  # unreachable dummy
os.environ.setdefault("OPENAI_API_KEY", "")
# No background side effects in the tests: no UMAP warm-up at startup, no automatic
# full pipeline after a corpus build (the tests stub or drive the workers themselves).
os.environ.setdefault("WARM_ON_STARTUP", "0")
# Nor the background enrichment worker: its abstract backfill no longer waits for an OpenAI
# key (WP-17), so a test entering the app's lifespan would query Europe PMC behind its back.
os.environ.setdefault("ENRICHMENT_WORKER_ON_STARTUP", "0")
os.environ.setdefault("AUTO_PIPELINE_AFTER_SEARCH", "0")
# The per-user key gate (api/core.py, `access_refusal`) is on in production; off here, so the
# suite's many key-less reads keep testing what they test. The access tests turn it on.
os.environ.setdefault("ACCESS_GATE", "0")
# No daily cost ceiling unless a test sets one: the fake answers of the tests are recorded in
# the test database, and a ceiling read from it would make a test depend on what earlier runs
# recorded today (tests/test_a_day_of_openai_costs_ten_dollars.py sets its own).
os.environ.setdefault("LLM_DAILY_COST_BUDGET_USD", "0")

import pytest


@pytest.fixture()
def db_conn():
    """Raw psycopg connection to DB_URL, or skip the integration tests.

    Uses psycopg directly (not SQLAlchemy) so the test DB layer is independent
    of driver/ORM version quirks; `main`'s own SQL under test is still exercised
    via the functions being tested.
    """
    import psycopg
    from sqlalchemy.engine import make_url  # pure URL parse, no connection

    url = make_url(os.environ["DB_URL"])
    kwargs = {
        "host": url.host or "localhost",
        "port": url.port or 5432,
        "dbname": url.database,
        "user": url.username,
        "password": url.password,
        "connect_timeout": 5,
    }
    kwargs = {k: v for k, v in kwargs.items() if v is not None}
    try:
        conn = psycopg.connect(**kwargs)
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f"No reachable Postgres at DB_URL ({e}); skipping integration tests.")
    conn.autocommit = True
    yield conn
    conn.close()


@pytest.fixture(autouse=True)
def _no_openai_pause_carried_over():
    """Each test starts with no OpenAI pause, and leaves none behind.

    The pause is process-wide (`api.core`): a refused key or a blocked call met by one test
    paused every paid pass of the tests after it for a minute, which production must do and a
    test must not inherit. So does the pause of one model role (`_OPENAI_ROLE_PAUSE`), and the
    instant the admin panel last lifted the daily ceiling's refusal (`_CEILING_LIFTED_AT`),
    which lets the worker relaunch what the ceiling refused before it. Cleared in place: other
    modules hold the same one-element list."""
    try:
        from api import core
    except Exception:                                         # pragma: no cover - no fastapi
        yield
        return

    def _clear():
        core._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
        core._OPENAI_COOLDOWN_REASON[0] = (0.0, None)
        core._OPENAI_ROLE_PAUSE.clear()
        core._CEILING_LIFTED_AT[0] = 0.0
    _clear()
    yield
    _clear()


#: The daemon threads the app's startup (`api/schema_boot.startup_event`) starts that write
#: DDL. `ensure-perf-indexes` builds indexes (several CONCURRENTLY, which wait for every
#: older transaction) and returns nothing; the others write no DDL: `document-search` and
#: `bg-enrichment` loop for the life of the process on DML (the latter does nothing without
#: an OpenAI key), `seed-demo` inserts rows once, and `warm-umap` is off (WARM_ON_STARTUP=0).
_STARTUP_DDL_THREADS = ("ensure-perf-indexes",
                        # The parameter flag's backfill (api/param_terms.py, WP-18): DML only,
                        # but its batches read the documents table a fixture may be dropping.
                        "param-terms-backfill")
#: Seconds to wait for them, all together, before warning and moving on. Generous: the test
#: database's tables are small, and the threads end in a second or two.
_STARTUP_DDL_JOIN_SECONDS = 120.0


def _join_startup_ddl_threads() -> None:
    import threading
    import time
    import warnings

    deadline = time.monotonic() + _STARTUP_DDL_JOIN_SECONDS
    for t in threading.enumerate():
        if t.name in _STARTUP_DDL_THREADS and t is not threading.current_thread():
            t.join(max(0.0, deadline - time.monotonic()))
            if t.is_alive():
                warnings.warn(f"startup thread {t.name!r} still running after "
                              f"{_STARTUP_DDL_JOIN_SECONDS:.0f} s; the next test may race it",
                              RuntimeWarning, stacklevel=2)


@pytest.fixture(autouse=True)
def _startup_ddl_ends_with_its_test():
    """No test starts while a startup's DDL thread is still running.

    `with TestClient(main.app)` runs the startup event, which starts `ensure-perf-indexes`
    and returns: the thread kept building indexes after the test, and the next test's
    fixture that drops and recreates the tables met it, by a deadlock or "tuple concurrently
    updated" on its DROP TABLE, about one run in three. Joined before the test (an app
    started by a wider-scoped fixture) and after it (by the test itself), with a bounded
    wait and a warning, never a hang."""
    _join_startup_ddl_threads()
    yield
    _join_startup_ddl_threads()


def ensure_document_columns(cur) -> bool:
    """Give a suite-bootstrapped database the document/link columns production has.

    On CI pgvector is unavailable, so schema.sql is not applied and the documents
    table only carries the base columns; the boot DDL that adds the bibliographic,
    screening and dedup columns ran before the table existed. Endpoints that read
    those columns (corpus, relevant articles…) need them. Returns True when a minimal
    `document_chunk` table had to be created (the caller drops it at teardown)."""
    import main

    cur.execute("SELECT to_regclass('document_chunk') IS NULL")
    created_chunk_table = bool(cur.fetchone()[0])
    if created_chunk_table:
        cur.execute("""
            CREATE TABLE document_chunk (
                id BIGSERIAL PRIMARY KEY, document_id BIGINT NOT NULL,
                chunk_index INTEGER NOT NULL DEFAULT 0, content TEXT NOT NULL DEFAULT '',
                chunk_type TEXT, created_at TIMESTAMP DEFAULT now())""")
    for ensure_name in ("_ensure_bibliographic_columns", "_ensure_double_blind_columns", "_ensure_dedup_columns",
                        "_ensure_extraction_columns"):
        ensure = getattr(main, ensure_name, None)
        if ensure:
            ensure()
    for col, typ in (("created_at", "TIMESTAMP DEFAULT now()"), ("url", "TEXT"), ("pmid", "TEXT"),
                     ("year", "INTEGER"), ("source", "TEXT"), ("keywords", "TEXT"), ("language", "TEXT"),
                     ("open_access", "BOOLEAN"), ("sample_size", "INTEGER"), ("pico_json", "JSONB"),
                     ("metadata_json", "JSONB"), ("concepts_json", "JSONB"), ("country", "TEXT"),
                     ("study_design", "TEXT"), ("quality_score", "FLOAT"),
                     ("epi_params_json", "JSONB"), ("epi_params_at", "TIMESTAMP"),
                     ("oa_url", "TEXT"), ("oa_url_found_at", "TIMESTAMP"),
                     # The date of the last full-text attempt (WP-10), read by the full-text
                     # batch's selection, by the enrichment panel's `todo` and by the
                     # readiness panel's full-text row (WP-13).
                     ("fulltext_checked_at", "TIMESTAMP"),
                     # Its outcome, and whether it is definitive (Cost PR C: read once).
                     ("fulltext_outcome", "TEXT"), ("fulltext_errors", "INTEGER DEFAULT 0"),
                     ("fulltext_refused_reason", "TEXT"),
                     ("concepts_attempts", "INTEGER DEFAULT 0"),
                     ("has_fulltext", "BOOLEAN"),
                     ("project_context", "VARCHAR(32) DEFAULT 'literev'")):
        cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
    for col, typ in (("rerank_score", "FLOAT"), ("screening_status", "TEXT"),
                     ("reviewer_1_status", "VARCHAR(20)"),
                     # L'état d'avant un découpage : `undo` écrivait littéralement
                     # 'pending', ce qui détruisait les inclusions manuelles qu'une
                     # restriction de portée avait recouvertes.
                     ("prior_screening_status", "VARCHAR(20)"),
                     ("prior_screening_reason", "TEXT"),
                     # The score attempts of a link, created at startup only
                     # (schema_boot._ensure_scoring_tables): relevance no longer adds them
                     # on the fly when a test rebuilt the table without them (WP-17).
                     ("score_attempts", "INTEGER DEFAULT 0"),
                     ("score_failed_reason", "TEXT")):
        cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
    # "We hold the full text" is a stored column the database keeps right through triggers on
    # `document_chunk` (`has_fulltext_chunk`): a table created here, or by an earlier test,
    # gets them now, and the reconcile marks what a fixture stored before they existed.
    ensure_flag = getattr(main, "_ensure_fulltext_chunk_flag", None)
    if ensure_flag:
        ensure_flag(full=True)
    return created_chunk_table


def patch_app(monkeypatch, name: str, value) -> None:
    """Patch `name` on `main` and on every module of the `api` package that carries it.

    The API used to be one module, where patching `main.X` reached every caller. The
    domain modules each bind the names they import (`from .search import X`), so a
    test has to patch the binding the code under test actually reads; patching every
    module that has the name restores the old single-namespace behaviour (the lazy
    imports inside functions read the defining module at call time, so they follow)."""
    import importlib

    import api
    import main

    targets = [main] + [importlib.import_module(f"api.{m}") for m in api.MODULES]
    found = False
    for mod in targets:
        if hasattr(mod, name):
            monkeypatch.setattr(mod, name, value)
            found = True
    if not found:
        raise AttributeError(f"{name} is not defined in the API")


@pytest.fixture(autouse=True)
def _no_read_cache_carried_over():
    """Each test starts with the per-scenario read caches of WP-18 empty: the assistant's
    digests (`api.digest`) and the parameter candidates (`api.variables`). Keyed on the state
    of a corpus, they are right in production, where a scenario's rows do not vanish and come
    back with other contents under the same dates, as they do between two tests."""
    def _clear():
        try:
            from api import digest, variables
        except Exception:                                     # pragma: no cover - no fastapi
            return
        digest._DIGEST_CACHE.clear()
        variables._PARAM_CANDIDATES_CACHE.clear()
    _clear()
    yield
    _clear()
