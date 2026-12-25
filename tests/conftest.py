"""Shared pytest setup for the LiteRev backend tests.

`main.py` reads DB_URL and WRITE_API_KEY at import time (and raises if missing), and its
startup DDL runs at import against DB_URL. So the session's database is settled before any
test module is collected (`pytest_configure` below). When the server `DB_URL` names can be
reached, the session creates a throwaway database next to it (`<name>_t<hex>`), builds it with
the real schema (schema.sql, the startup DDL `import main` runs, the indexes the app's startup
builds: `tests/throwaway_db.py`) and points `DB_URL` at it, so that `main.engine` and every
connection a test opens reach that database and never the one `DB_URL` named. It is dropped at
the end of the session (`LITEREV_KEEP_TEST_DB=1` keeps it, to look at after a failure). After
each test the tables it wrote to are emptied, and a test that changed the schema fails.
Without a reachable server, or without the right to create a database there, `DB_URL` is
pointed at a server that does not answer (never left on the database it named, which `import
main` would migrate), the pure tests still run and the integration tests skip (`db_conn`,
`engine`), saying why the throwaway database could not be created.

`LITEREV_TEST_ORDER=reverse` runs the test files in reverse order (the tests of one file keep
theirs): the suite passes both ways, which is what says it does not depend on its order.
"""
import os

#: A database URL nothing answers: the session's DB_URL when no throwaway database exists.
UNREACHABLE_DB_URL = "postgresql+psycopg://u:p@127.0.0.1:1/nodb"

# Must be set BEFORE `import main` anywhere in the session.
os.environ.setdefault("WRITE_API_KEY", "test-write-key")
os.environ.setdefault("DB_URL", UNREACHABLE_DB_URL)
os.environ.setdefault("OPENAI_API_KEY", "")
# No background side effects in the tests: no UMAP warm-up at startup, no automatic
# full pipeline after a corpus build (the tests stub or drive the workers themselves).
os.environ.setdefault("WARM_ON_STARTUP", "0")
# Nor the background enrichment worker: its abstract backfill no longer waits for an OpenAI
# key (WP-17), so a test entering the app's lifespan would query Europe PMC behind its back.
os.environ.setdefault("ENRICHMENT_WORKER_ON_STARTUP", "0")
# Nor the jobs that worker runs once a day (api/scheduled_jobs.py): a test that calls a cycle
# itself, past midnight in Geneva, would start the living review against PubMed. The tests of
# the schedule turn it on (tests/test_scheduled_jobs.py).
os.environ.setdefault("SCHEDULED_JOBS_ENABLED", "0")
# Nor the living review's weekly full search (LIVING_REVIEW_FULL_SEARCH_DAY): a scheduled run of a
# never-searched scenario would federate every live source. The tests of the schedule exercise the
# PubMed pass; tests/test_the_living_review_searches_everything_weekly.py sets its own day.
os.environ.setdefault("LIVING_REVIEW_FULL_SEARCH_DAY", "off")
# Nor the document_search worker (lexical_search.worker_loop), which loops for the life of the
# process once a test has entered the lifespan: it backfilled under the lexical tests, which
# drive refresh_once themselves and count what each pass does.
os.environ.setdefault("LEXICAL_WORKER_ON_STARTUP", "0")
os.environ.setdefault("AUTO_PIPELINE_AFTER_SEARCH", "0")
# Nor the demo scenario a startup seeds in a thread (api/model_training.py), which trains a
# model first: with the tables emptied after each test, every test entering the app's lifespan
# would train it again behind its back. tests/test_the_predictive_half_holds_its_numbers.py
# turns it on where it tests it.
os.environ.setdefault("SEED_DEMO_SCENARIO", "0")
# The per-user key gate (api/core.py, `access_refusal`) is on in production; off here, so the
# suite's many key-less reads keep testing what they test. The access tests turn it on.
os.environ.setdefault("ACCESS_GATE", "0")
# No daily cost ceiling unless a test sets one: the fake answers of the tests are recorded in
# the test database, and a ceiling read from it would make a test depend on what earlier runs
# recorded today (tests/test_a_day_of_openai_costs_ten_dollars.py sets its own).
os.environ.setdefault("LLM_DAILY_COST_BUDGET_USD", "0")

from types import MappingProxyType

import pytest

import throwaway_db

#: The key the suite writes with, and the header that carries it to every write route
#: (read-only: a test that needs more headers writes `{**WRITE_HEADERS, ...}`).
WRITE_KEY = os.environ["WRITE_API_KEY"]
WRITE_HEADERS = MappingProxyType({"X-API-Key": WRITE_KEY})

#: The session's throwaway database: its SQLAlchemy URL (None when no server was reachable),
#: the URL `DB_URL` named before, whether pgvector is installed in it, why it could not be
#: created, and the reset's connection once the session fixture opened it.
_SESSION_DB: dict = {"url": None, "original": None, "has_vector": False, "error": None}


def pytest_configure(config):
    """Create the session's database before collection imports `main`, whose engine and
    startup DDL bind to `DB_URL` at import."""
    raw = os.environ["DB_URL"]
    try:
        url, has_vector = throwaway_db.create(raw)
    except Exception as e:                                    # no server, or no right to create
        _SESSION_DB["error"] = (str(e).splitlines() or [type(e).__name__])[0]
        # Never the database DB_URL named: `import main` would run its startup DDL and its
        # one-time migrations there (a role without CREATEDB reaches it and fails only the
        # CREATE). The session goes on against a server that does not answer.
        os.environ["DB_URL"] = UNREACHABLE_DB_URL
        return
    _SESSION_DB.update(url=url, original=raw, has_vector=has_vector)
    os.environ["DB_URL"] = url.render_as_string(hide_password=False)


def pytest_unconfigure(config):
    """Drop it however the session ended (the session fixture has dropped it when it ran)."""
    _drop_session_db()


def _drop_session_db() -> None:
    import sys

    template = _SESSION_DB.pop("template", None)
    if template is not None:
        try:
            throwaway_db.drop(template)
        except Exception:                                     # pragma: no cover - server gone
            pass
    url = _SESSION_DB["url"]
    if url is None or os.environ.get("LITEREV_KEEP_TEST_DB") == "1":
        return
    _SESSION_DB["url"] = None
    main = sys.modules.get("main")
    if main is not None:
        try:
            main.engine.dispose()
        except Exception:                                     # pragma: no cover
            pass
    try:
        throwaway_db.drop(url)
    except Exception as e:                                    # pragma: no cover - server gone
        import warnings
        warnings.warn(f"could not drop the test database {url.database}: {e}", RuntimeWarning,
                      stacklevel=2)


def pytest_collection_modifyitems(session, config, items):
    """`LITEREV_TEST_ORDER=reverse`: the files in reverse order, the tests of each in its own."""
    if os.environ.get("LITEREV_TEST_ORDER", "").lower() != "reverse":
        return
    files: dict = {}
    for item in items:
        files.setdefault(str(item.path), []).append(item)
    items[:] = [item for path in reversed(list(files)) for item in files[path]]


@pytest.fixture(scope="session", autouse=True)
def test_database():
    """The session's throwaway database (its SQLAlchemy URL), or None without a server.

    Before the first test: `import main`, which runs the startup DDL when no test module
    imported it at collection, then the indexes the app's startup builds in a thread
    (`_ensure_performance_indexes`), so that the database is the one a booted server has from
    the first test on, not from the first test that enters the app's lifespan. Then the
    reset's own connection, which records the schema every test must leave as it found it."""
    url = _SESSION_DB["url"]
    if url is None:
        yield None
        return
    try:
        import main
    except Exception:                                         # pragma: no cover - no fastapi
        main = None
    if main is not None:
        bound = main.engine.url.database
        assert bound == url.database, (
            f"main.engine is bound to {bound!r}, not to the session's database {url.database!r}: "
            "something imported main before conftest's pytest_configure")
        from api.schema_boot import _ensure_performance_indexes
        _ensure_performance_indexes()
    _SESSION_DB["resetter"] = throwaway_db.Resetter(url)
    try:
        yield url
    finally:
        _SESSION_DB.pop("resetter").close()
        _drop_session_db()


def _no_database_skip():
    pytest.skip(f"No throwaway database could be created next to DB_URL ({_SESSION_DB['error']}); "
                "skipping integration tests.")


@pytest.fixture()
def day_started_two_hours_ago(monkeypatch):
    """The budget day (Geneva time) started two hours ago, whatever the clock says, for a test
    that writes spend a few minutes back and reads it as today's. Without it such rows belong to
    yesterday just after midnight in Geneva, and the test fails: seen on 3 November 2026 at
    23:17 UTC (rows 30 minutes back) and on 2 December 2026 at 23:02 UTC (rows 3 minutes back).
    `llm_usage.budget_day_start` is what every count of today's spend starts from, the ceiling's,
    the monitor's and the relaunch's; the reset follows a day later."""
    from datetime import datetime, timedelta, timezone

    import llm_usage
    start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=2)
    monkeypatch.setattr(llm_usage, "budget_day_start", lambda now=None: start)
    monkeypatch.setattr(llm_usage, "budget_resets_at", lambda now=None: start + timedelta(days=1))
    return start


@pytest.fixture()
def db_conn(test_database):
    """Raw psycopg connection to the session's database, or skip the integration tests.

    Uses psycopg directly (not SQLAlchemy) so the test DB layer is independent
    of driver/ORM version quirks; `main`'s own SQL under test is still exercised
    via the functions being tested. Autocommit: what a test seeds through it is visible to
    `main.engine` at once.
    """
    if test_database is None:
        _no_database_skip()
    conn = throwaway_db._connect(test_database)
    yield conn
    conn.close()


@pytest.fixture()
def engine(test_database):
    """`main.engine`, bound to the session's database, or skip the test without a server."""
    if test_database is None:
        _no_database_skip()
    import main
    return main.engine


def app_client():
    """A TestClient of the app, without its lifespan (no startup thread is started). The
    test files import it (`from conftest import app_client as _client`) instead of each
    carrying its own copy."""
    from fastapi.testclient import TestClient

    import main
    return TestClient(main.app)


def populate_source() -> str:
    """The source the pins on the search read: `_run_user_scenario_populate`, then the
    federation it runs, which left it for the module in WP-38 (`FederationRun`, and the
    fetchers in the order the search launches them, and the reader Europe PMC and its
    preprint facet share). The test files import it (`from conftest import populate_source`)
    where they read the populate's own source."""
    import inspect

    from api import pipeline as P
    return "\n\n".join(inspect.getsource(part) for part in
                       (P._run_user_scenario_populate, P.FederationRun, *P.FETCHERS, P._read_europepmc))


@pytest.fixture()
def client():
    """`app_client()`, as a fixture."""
    return app_client()


@pytest.fixture()
def write_headers():
    """The headers of a write: the suite's X-API-Key."""
    return dict(WRITE_HEADERS)


@pytest.fixture()
def as_a_script():
    """The test calls a function as a script calls the API: a request that names no language,
    so its messages come in English (api/messages.py). Outside any request, as a background
    job, they come in French."""
    from api.messages import answering

    with answering():
        yield


@pytest.fixture()
def scratch_schema(test_database, monkeypatch):
    """Copies of shared tables in a schema of the test's own, for a test that must change a
    table's schema: drop the column a startup migration adds, or the ledger it writes.

    `scratch_schema("user_scenarios", ...)` creates the copies (`LIKE ... INCLUDING ALL`, with
    the rows the test has seeded so far),
    points `main.engine` (and every module's binding, `patch_app`) at an engine whose search
    path reads the scratch schema first, and returns a psycopg connection with the same path.
    The test's DDL then lands on the copies, and the shared tables keep the schema the session
    built. `public=False` leaves the shared tables out of the path altogether, for a test of a
    database where a table does not exist yet (the ledger before its birth). The schema and
    the engine go with the test."""
    if test_database is None:
        _no_database_skip()
    import uuid

    import sqlalchemy as sa

    name = f"scratch_{uuid.uuid4().hex[:10]}"
    admin = throwaway_db._connect(test_database)
    admin.execute(f"CREATE SCHEMA {name}")
    opened: list = []
    engines: list = []

    def make(*tables: str, public: bool = True):
        for t in tables:
            admin.execute(f"CREATE TABLE {name}.{t} (LIKE public.{t} INCLUDING ALL)")
            admin.execute(f"INSERT INTO {name}.{t} SELECT * FROM public.{t}")
        path = f"{name}, public" if public else name
        eng = sa.create_engine(test_database.render_as_string(hide_password=False), pool_pre_ping=True,
                               connect_args={"options": f"-c search_path={path.replace(' ', '')}"})
        engines.append(eng)
        patch_app(monkeypatch, "engine", eng)
        conn = throwaway_db._connect(test_database)
        conn.execute(f"SET search_path = {path}")
        opened.append(conn)
        return conn

    yield make
    for conn in opened:
        conn.close()
    for eng in engines:
        eng.dispose()
    admin.execute(f"DROP SCHEMA {name} CASCADE")
    admin.close()


@pytest.fixture()
def scratch_database(test_database, monkeypatch):
    """A database of the test's own, as a new deployment's is before its first start
    (schema.sql, then the startup DDL of `import main`; none of the indexes the start builds),
    with `main.engine` and every module's binding pointed at it for the test. Returns a
    psycopg connection to it; dropped with the test. For a test that must take a database
    back to before a startup step (no migration ledger, no title index over duplicates), where
    `scratch_schema` cannot hide a table the code names with its schema
    (`public.schema_migration`): what it changes there, the shared database never sees.

    Copied from a template built once per session (CREATE DATABASE ... TEMPLATE)."""
    if test_database is None:
        _no_database_skip()
    import sqlalchemy as sa

    if _SESSION_DB.get("template") is None:
        _SESSION_DB["template"] = throwaway_db.create_template(
            test_database.render_as_string(hide_password=False))
    url = throwaway_db.copy_of(_SESSION_DB["template"])
    eng = sa.create_engine(url.render_as_string(hide_password=False), pool_pre_ping=True)
    patch_app(monkeypatch, "engine", eng)
    conn = throwaway_db._connect(url)
    yield conn
    conn.close()
    eng.dispose()
    throwaway_db.drop(url)


#: The dimensions of `document_chunk.embedding` (`vector(1536)` in schema.sql).
EMBEDDING_DIMS = 1536


def vector_literal(*values: float, dims: int = EMBEDDING_DIMS) -> str:
    """An embedding as the column takes it, `[v1,v2,...]` padded with zeros to its dimensions:
    a vector where pgvector is installed, the same text where it is not."""
    vals = list(values) + [0.0] * (dims - len(values))
    return "[" + ",".join(repr(float(v)) for v in vals[:dims]) + "]"


def has_pgvector() -> bool:
    """Whether pgvector is installed in the session's database (`document_chunk.embedding` is a
    vector there; text where the server has no pgvector)."""
    return bool(_SESSION_DB["has_vector"])


@pytest.fixture(autouse=True)
def _rate_limits_start_empty():
    """Each test starts with empty rate-limit windows and no refused-key count.

    The limiters are process-wide (`api.core`) and every TestClient request comes from the same
    address, "testclient": a suite that runs faster puts more of them in one 60 s window, and a
    test that made three requests met the 429 earned by the tests before it."""
    try:
        from api import core
    except Exception:                                        # pragma: no cover - no fastapi
        yield
        return
    for limiter in (core.general_limiter, core.expensive_limiter, core.global_expensive_limiter):
        limiter.history.clear()
    core.user_key_failures.clear()
    yield


@pytest.fixture(autouse=True)
def _health_pulse_starts_empty():
    """Each test reads a /health pulse of its own: the keyless body is kept for two seconds
    (`api.system._PULSE_CACHE`), and a test that changes the schema state then asks /health
    would otherwise read the answer a test before it was served."""
    try:
        from api import system
    except Exception:                                        # pragma: no cover - no fastapi
        yield
        return
    system._PULSE_CACHE["value"] = None
    yield
    system._PULSE_CACHE["value"] = None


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


#: The daemon threads the app's startup (`api/schema_boot.startup_event`) starts that end on
#: their own. `ensure-perf-indexes` checks the indexes (several CONCURRENTLY, which wait for
#: every older transaction; the session built them all before the first test, so it finds
#: them); `param-terms-backfill` (api/param_terms.py, WP-18) and `release-extraction-claims`
#: write rows in batches. The others are off: `document-search` and `bg-enrichment` loop for
#: the life of the process (LEXICAL_WORKER_ON_STARTUP=0, ENRICHMENT_WORKER_ON_STARTUP=0),
#: `seed-demo` and `warm-umap` run once (SEED_DEMO_SCENARIO=0, WARM_ON_STARTUP=0).
_STARTUP_THREADS = ("ensure-perf-indexes", "param-terms-backfill", "release-extraction-claims")
#: Seconds to wait for them, all together, before warning and moving on. Generous: the test
#: database's tables are small, and the threads end in a second or two.
_STARTUP_JOIN_SECONDS = 120.0


def _join_startup_threads() -> None:
    import threading
    import time
    import warnings

    deadline = time.monotonic() + _STARTUP_JOIN_SECONDS
    for t in threading.enumerate():
        if t.name in _STARTUP_THREADS and t is not threading.current_thread():
            t.join(max(0.0, deadline - time.monotonic()))
            if t.is_alive():
                warnings.warn(f"startup thread {t.name!r} still running after "
                              f"{_STARTUP_JOIN_SECONDS:.0f} s; the next test may race it",
                              RuntimeWarning, stacklevel=2)


def _reset_tables(when: str) -> None:
    """Empty the tables the last test wrote to, and fail when it changed the schema."""
    resetter = _SESSION_DB.get("resetter")
    if resetter is None:
        return
    import psycopg

    try:
        fingerprint = resetter.reset()
    except psycopg.errors.LockNotAvailable as e:
        pytest.fail(f"the tables could not be emptied {when}: a session holds a lock on them "
                    f"({e}); {resetter.blockers()}", pytrace=False)
    if fingerprint != resetter.fingerprint:
        now = resetter.rows()
        gone = sorted(resetter.schema_rows - now)
        new = sorted(now - resetter.schema_rows)
        # Recorded as it is now, so that the tests after this one are judged on their own.
        resetter.schema_rows, resetter.fingerprint = now, fingerprint
        pytest.fail(f"the schema of the test database changed {when}; a test creates the "
                    f"tables it needs as temporary tables, it never drops or alters a shared "
                    f"one. Gone: {gone[:20]}; new: {new[:20]}", pytrace=False)


@pytest.fixture(autouse=True)
def _each_test_leaves_the_tables_empty(test_database):
    """Every test starts on empty tables, with the schema the session built.

    After the test, the startup threads it started are joined (`with TestClient(main.app)`
    runs the startup event, which starts them and returns), then the tables it wrote to are
    emptied by one TRUNCATE, their sequences restarted. Before the test too, for the rows a
    thread of an earlier test wrote after its end (a test that leaves none costs one query).
    A test that changed the schema (a dropped, created or altered table, index or trigger)
    fails at its teardown, naming what changed."""
    _join_startup_threads()
    _reset_tables("before this test (by a thread of an earlier one?)")
    yield
    _join_startup_threads()
    _reset_tables("during this test")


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
def _core_breaker_starts_closed():
    """Each test starts with CORE's breaker closed (`api.pipeline._core_breaker`): it is
    process-wide, and the silences a test's stubs give CORE would leave it out of the tests after."""
    try:
        from api import pipeline
    except Exception:                                        # pragma: no cover - no fastapi
        yield
        return
    pipeline.core_breaker_reset()
    yield
    pipeline.core_breaker_reset()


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
