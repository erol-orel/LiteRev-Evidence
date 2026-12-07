"""A brand-new database must yield a WORKING app - not just a booting one.

This is the regression guard for a failure that reached production unnoticed: on a
genuinely fresh database, `_ensure_user_scenarios_table` ran every statement inside ONE
transaction, and its `ALTER TABLE article_scenarios ...` raised because NO file in the
repository ever created `article_scenarios` (not schema.sql, not the Alembic migrations -
which only ADD columns and skip themselves when the table is missing - and not the boot
DDL, which altered it directly). Postgres then aborted the whole transaction and rolled
back the `user_scenarios` tables created moments earlier in the same block.

The result was an app that answered `/health` with 200 while `/user-scenarios`, the list of
the built-in scenarios (since removed) and `/corpus/fulltext-stats` all returned 500 - and the last of those
is the endpoint the production deploy smoke-tests, so a deploy onto a fresh database would
have failed its own smoke test while `/health` looked fine.

The test builds a database the way a new deployment does (schema.sql, then the app's own
startup DDL) and asserts the endpoints actually answer. It skips cleanly when no Postgres
is reachable, so CI without a database service still passes the pure tests.
"""
import importlib.util
import os
import subprocess
import uuid

import pytest

pytest.importorskip("sqlalchemy")

# Endpoints a fresh deployment must serve. /corpus/fulltext-stats is in the production
# deploy smoke test (.github/workflows/deploy.yml), so it is the load-bearing one.
REQUIRED_OK = [
    "/health",
    "/user-scenarios",
    "/corpus/stats",
    "/corpus/fulltext-stats",
    # The Stats tab's year series and matrices: one pass over the links, the chunks and
    # the scenarios (it absorbed /corpus/stats/by-year, WP-16).
    "/corpus/stats/by-year/named",
    # The year slider's bounds, read on every page open (it replaced /filters-options).
    "/corpus/year-bounds",
]

# Tables the application genuinely requires. article_scenarios is the one that was missing.
REQUIRED_TABLES = {
    "literature_document", "document_chunk", "article_scenarios",
    "user_scenarios", "user_scenario_folders", "scenario_settings",
    # The ledger of the one-shot data migrations (api/schema_boot.py, run_once): without
    # it, a migration meant to run once per database ran at every boot (audit A4-02).
    "schema_migration",
    # The per-article "reports a parameter" flag (api/param_terms.py, WP-18): the threshold
    # curve and the parameter candidate scan join it.
    "document_param_terms",
}
# Its triggers on the documents table, which write the flag at ingest.
REQUIRED_DOCUMENT_TRIGGERS = {"trg_param_terms_doc_ins", "trg_param_terms_doc_upd", "trg_param_terms_doc_del"}

# The one-shot data migrations a first boot must record as done, so that the next boot
# skips them. `fulltext_chunk_flag_v1`: the first full agreement of `has_fulltext_chunk` with
# the stored chunks (api/schema_boot.py, Cost PR C).
REQUIRED_MIGRATIONS = {"ars_screening_from_document", "fulltext_chunk_flag_v1"}

# Tables the app serves fine WITHOUT, but whose absence costs something that is hard to
# notice. llm_usage is the token accounting: if its boot DDL silently fails, every OpenAI
# call still works and simply goes unrecorded - the app looks healthy while the one thing
# that can attribute a bill produces an empty table. document_search is the full-text
# table: without it every boolean search silently takes the LIKE path (minutes per
# query on the production corpus) and /health merely reports engine="like".
EXPECTED_TABLES = {"llm_usage", "document_search"}

# The admin panel's limits (runtime_settings.py), created once at startup by the app's own DDL
# (api/schema_boot.py `_ensure_runtime_setting_tables`). Without them every setting quietly
# reads its environment value, every PUT /admin/limits answers 503, and the emergency brake
# cannot be pulled. The limits tests create them themselves, so only this test proves the
# startup does.
RUNTIME_SETTING_TABLES = {"runtime_setting", "runtime_setting_change"}

# The per-article attempt counters of the paid passes, all created by the startup DDL
# (api/schema_boot.py), never by a worker thread.
REQUIRED_ATTEMPT_COLUMNS = {"pico_attempts", "metadata_attempts", "extraction_attempts",
                            "concepts_attempts"}

# The columns a restart reads to tell a new scenario from an existing one (`pipeline_done_at`,
# created with its one-time backfill by api/scenarios.py `_ensure_pipeline_done_at`), the
# mark of a pipeline the daily cost ceiling or the admin brake stopped (`pipeline_budget_paused_at`,
# and which of the two, `pipeline_budget_paused_by`, and whether it resumes on its own, decided at
# that refusal, `pipeline_budget_resumes_alone`, created with its one-time backfill by
# `_ensure_budget_resumes_alone`) and that of a search a restart cut and did
# not relaunch (`populate_interrupted_at`); what the last finished pipeline read
# (`pipeline_done_sha`, written with `pipeline_done_at`) and when it began reading it
# (`pipeline_done_read_at`, written and cleared with the sha): the pin reads them to decide
# whether a run is needed at all.
REQUIRED_SCENARIO_COLUMNS = {"pipeline_done_at", "pipeline_budget_paused_at", "pipeline_budget_paused_by",
                             "pipeline_budget_resumes_alone", "pipeline_restarts", "created_at",
                             "populate_interrupted_at", "pipeline_done_sha", "pipeline_done_read_at"}

# The score-pass table, created at startup by api/schema_boot.py, and the column that keeps
# the question's vector between passes.
REQUIRED_SCORE_PASS_COLUMNS = {"scenario_id", "kind", "query_sha", "query_vector"}

# The date of the last full-text attempt, read by the full-text step to skip what it tried
# recently (api/pipeline.py); created by the startup DDL of api/schema_boot.py. And what Cost
# PR C reads in every predicate of the extraction, the PICO worker, the claims, both panels
# and the full-text batch: the stored "has a full-text chunk" flag, the outcome of the last
# attempt (its errors in a row, why a page was refused), the in-flight claim of an article
# and its timeouts. Without one of them, each of those queries fails in production; without
# the flag's triggers, it is never kept.
REQUIRED_FULLTEXT_COLUMNS = {"fulltext_checked_at", "has_fulltext_chunk", "fulltext_outcome",
                             "fulltext_errors", "fulltext_refused_reason", "extraction_claimed_at",
                             "extraction_claimed_by", "extraction_timeouts"}
REQUIRED_CHUNK_TRIGGERS = {"trg_fulltext_flag_ins", "trg_fulltext_flag_del", "trg_fulltext_flag_upd",
                           "trg_fulltext_flag_trunc"}
# What the extraction reads of a scenario's settings before each paid call: the dated move of
# its relevant subset and the mark of a scoring question its scores do not answer yet.
REQUIRED_SETTINGS_COLUMNS = {"corpus_moved_at", "scores_question_sha", "scores_stale_since"}

# The tables and columns WP-17 moved into the startup DDL of api/schema_boot.py. They were
# created by their own modules: at import, each in its own try (the source cache and the
# resume cursor of api/pipeline.py, the predictive tables, the ReliefWeb tables, the NUTS
# regions), at the first subscription only (alert_subscriptions: until then the list of
# subscriptions and the digests failed), or on EVERY request (scenario_question, a CREATE
# TABLE and a CREATE INDEX per read). Audit A7-47, A7-31, A7-32, A1-25, A6-29, A5-32.
MOVED_TABLES = {
    "source_query_cache", "source_fetch_cursor", "alert_subscriptions", "scenario_question",
    "geo_nuts", "situation_report", "situation_report_scenarios", "reliefweb_quota",
    "scenario_model_dataset", "scenario_model_run", "scenario_score_pass",
    # The runs of the daily schedule (the living review, the alert digests, the model monitor)
    # and the stored monitors of a model: the worker locks and records each day's run there
    # (api/scheduled_jobs.py), and the model tab reads its monitor there (delivery 1).
    "scheduled_job_run", "model_monitor_runs",
}
MOVED_DOC_COLUMNS = {"extraction_json", "epi_params_json", "oa_url", "concepts_attempts"}
MOVED_SETTINGS_COLUMNS = {"codebook_json", "evidence_brief_llm_json", "clustering_json",
                          "recommended_actions_json", "extraction_started_at", "corpus_moved_at"}
# The score attempts of a link (audit A3-08: relevance added them after a catalogue query on
# every call) and the double-blind decision stamps (double_blind did the same per vote).
MOVED_LINK_COLUMNS = {"score_attempts", "score_failed_reason", "reviewer_1_decided_at",
                      "reviewer_2_changes", "prior_screening_status"}

# Reads of one scenario that touch the moved tables and columns. On a fresh database each
# answers 200 and, like every GET below, writes no DDL: `log_statement = ddl` on production
# shows nothing on a GET (WP-17, the Done-when).
SCENARIO = "usr-freshboot-0001"
SCENARIO_OK = [
    f"/user-scenarios/{SCENARIO}/questions",
    f"/scenarios/{SCENARIO}/rerank/status",
    "/alerts/subscriptions?email=reader@example.org",
    f"/user-scenarios/{SCENARIO}/codebook",
    f"/user-scenarios/{SCENARIO}/extraction/status",
    f"/user-scenarios/{SCENARIO}/extraction/coverage",
    f"/scenarios/{SCENARIO}/model/spec",
    f"/scenarios/{SCENARIO}/model/spec/proposal",
    f"/scenarios/{SCENARIO}/model/train/status",
    # The stored monitor (no model here: nothing computed, nothing stored) and the daily
    # living review's status, which read the tables of the schedule.
    f"/scenarios/{SCENARIO}/model/monitor",
    f"/user-scenarios/{SCENARIO}/living-review/status",
    f"/user-scenarios/{SCENARIO}/double-blind/kappa",
    "/reliefweb/status",
    "/geo/nuts/status",
]


def _admin_url():
    """A libpq URL for creating/dropping throwaway databases, or None to skip."""
    raw = os.getenv("DB_URL") or ""
    if not raw:
        return None
    from sqlalchemy.engine import make_url
    try:
        u = make_url(raw)
    except Exception:
        return None
    return u


@pytest.fixture()
def fresh_db():
    """Create a throwaway database, yield its SQLAlchemy URL, drop it afterwards."""
    import sqlalchemy as sa

    u = _admin_url()
    if u is None:
        pytest.skip("DB_URL not set - fresh-database bootstrap test needs Postgres")
    name = f"freshboot_{uuid.uuid4().hex[:10]}"
    admin = u.set(database="postgres")
    try:
        eng = sa.create_engine(admin, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
        with eng.connect() as c:
            c.execute(sa.text(f'CREATE DATABASE "{name}"'))
    except Exception as e:                                    # unreachable / no rights
        pytest.skip(f"cannot create a throwaway database: {e}")
    try:
        yield u.set(database=name)
    finally:
        try:
            with eng.connect() as c:
                c.execute(sa.text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :n AND pid <> pg_backend_pid()"), {"n": name})
                c.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}"'))
        except Exception:
            pass


# The bootstrap helpers are shared with the browser smoke test runner
# (scripts/smoke_e2e.py builds its throwaway database the same way), so they live in
# scripts/db_bootstrap.py; scripts/ is not a package, hence the explicit load.
_BOOTSTRAP_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "scripts", "db_bootstrap.py")
_spec = importlib.util.spec_from_file_location("db_bootstrap", _BOOTSTRAP_PATH)
_db_bootstrap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_db_bootstrap)
_apply_schema = _db_bootstrap.apply_schema
_split_statements = _db_bootstrap.split_statements


def test_every_schema_statement_starts_with_sql():
    """A semicolon inside a `--` comment splits the statement that follows it: the
    fragment begins with the tail of the comment, fails to parse, and `_apply_schema`
    swallows the error - so schema.sql silently stops creating that object and only
    the app's boot DDL papers over it. That is exactly what happened to `llm_usage`
    (comment "migration a7c2e9b5d413 ; cf. llm_usage.py") and would have happened to
    `document_search`. Pure: no database needed."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sql = open(os.path.join(root, "schema.sql"), encoding="utf-8").read()
    keywords = {"CREATE", "ALTER", "DO", "DROP", "INSERT", "UPDATE", "DELETE",
                "COMMENT", "SET", "SELECT", "GRANT", "BEGIN", "END"}
    odd = []
    for stmt in _split_statements(sql):
        body = "\n".join(l for l in stmt.splitlines() if not l.strip().startswith("--")).strip()
        if body and body.split()[0].upper() not in keywords:
            odd.append(body[:80].replace("\n", " "))
    assert not odd, f"statements that do not start with SQL (a ';' inside a comment?): {odd}"


def test_fresh_database_serves_every_required_endpoint(fresh_db):
    """The whole point: build from scratch, boot the real app, hit the real routes."""

    _apply_schema(fresh_db)

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # main.py runs its startup DDL at IMPORT time, so it must be imported in a
    # subprocess bound to the fresh database - importing it here would bind to the
    # session's own DB_URL and prove nothing.
    script = r"""
import json, os, sys
sys.path.insert(0, os.environ["REPO_ROOT"])
import main
from fastapi.testclient import TestClient
# raise_server_exceptions=False so a 500 is RECORDED rather than re-raised: the point of
# this test is to report WHICH endpoints a fresh database cannot serve, not to die on the
# first one and hide the rest behind a traceback.
cl = TestClient(main.app, raise_server_exceptions=False)
from sqlalchemy import event, text
with main.engine.begin() as c:
    c.execute(text("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                   "VALUES (:s, 'Fresh', 'avian influenza', 'boolean', '{}')"), {"s": os.environ["SCENARIO"]})
# Every statement the GETs below execute: none may be DDL, nor a catalogue probe.
seen = []
@event.listens_for(main.engine, "before_cursor_execute")
def _record(conn, cursor, statement, parameters, context, executemany):
    seen.append(statement)
out = {}
# With the master key, as production reads them (every route needs a key since 31 October
# 2026, and the subscription list takes one of its own: WP-33).
master = {"X-API-Key": os.environ["WRITE_API_KEY"]}
for p in json.loads(os.environ["PATHS"]):
    try:
        out[p] = cl.get(p, headers=master).status_code
    except Exception as e:
        out[p] = f"raised {type(e).__name__}"
event.remove(main.engine, "before_cursor_execute", _record)
import re
out["_ddl_on_get"] = [s.strip()[:120] for s in seen
                      if re.match(r"\s*(CREATE|ALTER|DROP)\b", s, re.I) or "information_schema" in s]
with main.engine.begin() as c:
    out["_tables"] = sorted(r[0] for r in c.execute(text(
        "SELECT tablename FROM pg_tables WHERE schemaname='public'")))
    out["_doc_columns"] = sorted(r[0] for r in c.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name='literature_document'")))
    out["_scenario_columns"] = sorted(r[0] for r in c.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name='user_scenarios'")))
    out["_score_pass_columns"] = sorted(r[0] for r in c.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name='scenario_score_pass'")))
    out["_settings_columns"] = sorted(r[0] for r in c.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name='scenario_settings'")))
    out["_chunk_triggers"] = sorted(r[0] for r in c.execute(text(
        "SELECT tgname FROM pg_trigger WHERE tgrelid = to_regclass('document_chunk') "
        "AND NOT tgisinternal")))
    out["_document_triggers"] = sorted(r[0] for r in c.execute(text(
        "SELECT tgname FROM pg_trigger WHERE tgrelid = to_regclass('literature_document') "
        "AND NOT tgisinternal")))
    out["_link_columns"] = sorted(r[0] for r in c.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name='article_scenarios'")))
    out["_migrations"] = {r[0]: r[1] for r in c.execute(text(
        "SELECT name, detail FROM schema_migration"))}
print("RESULT " + json.dumps(out))
"""
    env = {**os.environ,
           "REPO_ROOT": root,
           "PATHS": __import__("json").dumps(REQUIRED_OK + SCENARIO_OK),
           "SCENARIO": SCENARIO,
           # render_as_string(hide_password=False): str(URL) masks the password as
           # "***", so the subprocess would authenticate with a literal "***". Invisible
           # on a trust-auth local cluster, fatal on CI's password-authenticated one.
           "DB_URL": fresh_db.render_as_string(hide_password=False),
           "WRITE_API_KEY": "test-write-key",
           "ADMIN_API_KEY": "test-admin-key",
           "OPENAI_API_KEY": ""}
    proc = subprocess.run([os.sys.executable, "-c", script], env=env,
                          capture_output=True, text=True, timeout=300)
    line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT ")), None)
    assert line, f"app failed to boot on a fresh database:\nSTDOUT{proc.stdout[-2000:]}\nSTDERR{proc.stderr[-3000:]}"
    got = __import__("json").loads(line[len("RESULT "):])

    tables = set(got.pop("_tables"))
    missing = REQUIRED_TABLES - tables
    assert not missing, f"a fresh database is missing required tables: {sorted(missing)}"
    missing = RUNTIME_SETTING_TABLES - tables
    assert not missing, (f"a fresh database is missing the admin panel's limits tables {sorted(missing)}: "
                         "the emergency brake could not be pulled")

    # The attempt counters every paid pass reads from its selection: a missing one makes
    # the whole selection fail, and the panel with it (a worker thread used to create
    # them after the app had started serving).
    columns = set(got.pop("_doc_columns"))
    lacking = REQUIRED_ATTEMPT_COLUMNS - columns
    assert not lacking, f"a fresh database is missing attempt counters: {sorted(lacking)}"
    lacking = REQUIRED_FULLTEXT_COLUMNS - columns
    assert not lacking, f"a fresh database is missing full-text or claim columns: {sorted(lacking)}"
    lacking = REQUIRED_CHUNK_TRIGGERS - set(got.pop("_chunk_triggers"))
    assert not lacking, f"a fresh database does not keep has_fulltext_chunk, triggers missing: {sorted(lacking)}"
    lacking = REQUIRED_DOCUMENT_TRIGGERS - set(got.pop("_document_triggers"))
    assert not lacking, f"a fresh database does not write the parameter flag at ingest: {sorted(lacking)}"
    settings_columns = set(got.pop("_settings_columns"))
    lacking = REQUIRED_SETTINGS_COLUMNS - settings_columns
    assert not lacking, f"a fresh database is missing scenario settings columns: {sorted(lacking)}"

    # What a restart, the daily cost ceiling and the pin read: the list of scenarios selects
    # them, so a missing one would fail the whole list.
    lacking = REQUIRED_SCENARIO_COLUMNS - set(got.pop("_scenario_columns"))
    assert not lacking, f"a fresh database is missing scenario columns: {sorted(lacking)}"
    migrations = got.pop("_migrations")
    lacking = REQUIRED_MIGRATIONS - set(migrations)
    assert not lacking, f"a first boot did not record these one-shot migrations: {sorted(lacking)}"
    # A database born without links RUNS the copy (it finds nothing): only a database that
    # already had links when the ledger was born records it without running it.
    assert migrations["ars_screening_from_document"] == "0", migrations
    # A scoring pass keeps the question's vector in the score-pass table, from the startup DDL.
    score_pass_columns = set(got.pop("_score_pass_columns"))
    lacking = REQUIRED_SCORE_PASS_COLUMNS - score_pass_columns
    assert not lacking, f"a fresh database is missing the score-pass table or its vector column: {sorted(lacking)}"

    # WP-17: what the requests read is created at startup, before the first request.
    missing = MOVED_TABLES - tables
    assert not missing, f"a fresh database is missing tables the startup DDL creates: {sorted(missing)}"
    lacking = MOVED_DOC_COLUMNS - columns
    assert not lacking, f"a fresh database is missing extraction columns: {sorted(lacking)}"
    lacking = MOVED_SETTINGS_COLUMNS - settings_columns
    assert not lacking, f"a fresh database is missing scenario_settings columns: {sorted(lacking)}"
    lacking = MOVED_LINK_COLUMNS - set(got.pop("_link_columns"))
    assert not lacking, f"a fresh database is missing article_scenarios columns: {sorted(lacking)}"
    ddl = got.pop("_ddl_on_get")
    assert not ddl, f"a GET wrote DDL or probed the catalogue: {ddl}"

    unrecorded = EXPECTED_TABLES - tables
    assert not unrecorded, (
        f"a fresh database is missing {sorted(unrecorded)}. The app will run and spend "
        "against the OpenAI API exactly as before, recording nothing - which is the state "
        "this table was added to end.")

    bad = {p: c for p, c in got.items() if c != 200}
    assert not bad, (
        f"a fresh database does not serve these endpoints: {bad}. "
        "This is the failure mode where /health returns 200 while the app is unusable - "
        "and /corpus/fulltext-stats is what the production deploy smoke-tests.")


def test_ddl_helper_isolates_failures(fresh_db):
    """One failing statement must not roll back the ones that succeeded before it."""

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = r"""
import os, sys, json
sys.path.insert(0, os.environ["REPO_ROOT"])
import main
from sqlalchemy import text
failed = main._exec_ddl_isolated([
    "CREATE TABLE ddl_probe_a (id int)",
    "ALTER TABLE table_that_does_not_exist ADD COLUMN x int",   # must not undo the CREATE
    "CREATE TABLE ddl_probe_b (id int)",
], "probe")
with main.engine.begin() as c:
    tables = sorted(r[0] for r in c.execute(text(
        "SELECT tablename FROM pg_tables WHERE schemaname='public' "
        "AND tablename LIKE 'ddl_probe%'")))
print("RESULT " + json.dumps({"failed": len(failed), "tables": tables}))
"""
    env = {**os.environ, "REPO_ROOT": root,
           "DB_URL": fresh_db.render_as_string(hide_password=False),
           "WRITE_API_KEY": "k", "ADMIN_API_KEY": "k", "OPENAI_API_KEY": ""}
    proc = subprocess.run([os.sys.executable, "-c", script], env=env,
                          capture_output=True, text=True, timeout=300)
    line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT ")), None)
    assert line, f"probe failed:\n{proc.stdout[-1500:]}\n{proc.stderr[-2000:]}"
    got = __import__("json").loads(line[len("RESULT "):])
    assert got["failed"] == 1                       # exactly the bad statement
    assert got["tables"] == ["ddl_probe_a", "ddl_probe_b"]   # both survived


#: The tables and columns of `public`, with type and NOT NULL: what the tests run on.
_COLUMNS_SQL = """
    SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull
    FROM pg_attribute a
    JOIN pg_class c ON c.oid = a.attrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped
"""


def test_the_tests_run_on_the_schema_a_fresh_database_gets(fresh_db, db_conn):
    """The session's database (tests/conftest.py) has the tables and columns that schema.sql
    and the startup DDL (`schema_boot`, run by `import main`) give a brand-new database: the
    same tables, the same columns, of the same types. The tests used to build the corpus
    tables themselves, nineteen files each with its own column set, and passed on a schema
    production never had (audit A10-01). A test that changes the shared schema fails at its
    teardown (conftest); this says the session started from the right one."""
    _apply_schema(fresh_db)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = r"""
import json, os, sys
sys.path.insert(0, os.environ["REPO_ROOT"])
import main
from sqlalchemy import text
with main.engine.connect() as c:
    rows = [list(r) for r in c.execute(text(os.environ["COLUMNS_SQL"]))]
print("RESULT " + json.dumps(rows))
"""
    env = {**os.environ, "REPO_ROOT": root, "COLUMNS_SQL": _COLUMNS_SQL,
           "DB_URL": fresh_db.render_as_string(hide_password=False),
           "WRITE_API_KEY": "k", "ADMIN_API_KEY": "", "OPENAI_API_KEY": ""}
    proc = subprocess.run([os.sys.executable, "-c", script], env=env,
                          capture_output=True, text=True, timeout=300)
    line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT ")), None)
    assert line, f"app failed to boot on a fresh database:\n{proc.stdout[-1500:]}\n{proc.stderr[-2000:]}"
    fresh = {tuple(r) for r in __import__("json").loads(line[len("RESULT "):])}
    with db_conn.cursor() as cur:
        cur.execute(_COLUMNS_SQL)
        session = {tuple(r) for r in cur.fetchall()}
    session_tables, fresh_tables = {r[0] for r in session}, {r[0] for r in fresh}
    assert session_tables == fresh_tables, (
        f"the tables differ: only in the tests' database {sorted(session_tables - fresh_tables)}, "
        f"only in a fresh one {sorted(fresh_tables - session_tables)}")
    assert session == fresh, (f"the columns differ: only in the tests' database {sorted(session - fresh)}, "
                              f"only in a fresh one {sorted(fresh - session)}")
