"""Every table, column and index is created at startup, and a GET writes no DDL (WP-17).

Findings of the 28 October audit pinned here:

- A4-04: the background worker selects three batches every 30 s (the abstracts it asks
  Europe PMC for, the chunks it embeds, the relevant articles whose PICO it extracts), and
  none had an index in steady state. Each now reads a PARTIAL index whose predicate is the
  selection's own text; an index built from a rule carries the digest of the rule in its
  name, so a changed rule builds a new index instead of silently missing the old one.
- A7-29 and the index part of A2-06: the alert digests found a scenario's articles by the
  legacy `scenario_type` (a partial index; since A10-36 they read the links alone, and no
  request reads that index), and the live panel asks whether its results are already in the
  library by `LOWER(external_id)` (now an expression index).
- A4-06: `ix_article_scenarios_scenario` (the head of the primary key) and
  `ix_litdoc_is_duplicate` (a boolean false on nearly every row) are dropped; the boot-time
  `title_norm` UPDATE runs only when a row lacks its key.
- A7-47, A7-31, A7-32, A1-25, A6-29, A5-32, A3-08: the tables and columns of api/pipeline.py,
  alerts, questions, codebook, geography, situation_reports, extraction, the predictive
  modules and relevance are created by api/schema_boot.py at startup, one statement per
  transaction; the per-request and per-call ensures are gone.
- A4-08: the startup runs from a lifespan, not from the deprecated `on_event`.
- The free Europe PMC backfill no longer waits for an OpenAI key.

Elsewhere: tests/test_fresh_db_bootstrap.py (a fresh database has the moved tables and a
GET writes no DDL), tests/test_pure.py (the isolated failure path of the three column
blocks), tests/test_scoring_leaves_no_article_behind.py (the statements of a fallback batch).
"""
from __future__ import annotations

import ast
import inspect
import pathlib
import re
from contextlib import contextmanager

import pytest

pytest.importorskip("fastapi")

import main
from api import alerts as A
from api import enrichment as E
from api import schema_boot as SB
from api import sources as SRC
from conftest import ensure_document_columns

ROOT = pathlib.Path(__file__).resolve().parent.parent

#: The modules whose DDL moved into api/schema_boot.py.
MOVED = ("pipeline", "alerts", "questions", "codebook", "geography", "situation_reports",
         "extraction", "model_data", "model_training", "model_spec", "relevance")
_DDL = re.compile(r"CREATE\s+(UNIQUE\s+)?(TABLE|INDEX)|ALTER\s+TABLE|ADD\s+COLUMN|information_schema")


def _code_strings(module: str) -> list[str]:
    """The string literals of api/<module>.py that are not docstrings (comments are not
    in the tree at all): the SQL the module can run."""
    tree = ast.parse((ROOT / "api" / f"{module}.py").read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                docstrings.add(id(body[0].value))
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings]


def _calls(source: str) -> set[str]:
    """The names of the functions and methods a piece of code calls (docstrings and
    comments, which may well quote the old code, are not calls)."""
    import textwrap
    tree = ast.parse(textwrap.dedent(source))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            out.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
    return out


# ── The DDL lives in schema_boot, and nowhere a request goes ────────────────────

def test_the_moved_modules_write_no_ddl_and_probe_no_catalogue():
    for module in MOVED:
        hits = [s[:80] for s in _code_strings(module) if _DDL.search(s)]
        assert not hits, f"api/{module}.py still carries DDL or a catalogue probe: {hits}"
    for gone in ("_ensure_score_columns", "_ensure_score_pass_table", "SCORE_PASS_DDL",
                 "_ensure_question_table", "_GEO_DDL", "_ensure_decision_columns"):
        for module in MOVED + ("double_blind",):
            src = (ROOT / "api" / f"{module}.py").read_text(encoding="utf-8")
            assert not re.search(rf"\b{gone}\(|^{gone}\s*=", src, re.M), f"{gone} is back in api/{module}.py"
    # The double-blind decision stamps were probed in the catalogue on every vote.
    assert not [s for s in _code_strings("double_blind") if "information_schema" in s]
    # The alert subscription upserts a row; the table is no longer created on the way.
    assert "CREATE TABLE" not in inspect.getsource(A._ensure_alert_subscription)


def test_the_startup_creates_each_table_before_the_columns_added_to_it():
    steps = [f.__name__ for f in SB.STARTUP_SCHEMA]
    assert steps.index("_ensure_article_scenarios_table") < min(
        steps.index(n) for n in ("_ensure_double_blind_columns", "_ensure_prior_screening_columns",
                                 "_ensure_scoring_tables"))
    assert steps.index("_ensure_scenario_settings_table") < min(
        steps.index(n) for n in ("_ensure_spec_proposal_columns", "_ensure_codebook_column"))
    for name in ("_ensure_extraction_columns", "_ensure_source_query_cache", "_ensure_source_fetch_cursor",
                 "_ensure_alert_subscriptions_table", "_ensure_question_table", "_ensure_geo_nuts",
                 "_ensure_reliefweb_tables", "_ensure_model_dataset_table", "_ensure_model_run_table"):
        assert name in steps, name
    # Played when the module is imported, before `main` has finished loading the app.
    src = inspect.getsource(SB).rstrip()
    assert src.endswith("ensure_startup_schema()")
    # The scenarios module no longer creates the link table after the blocks that alter it.
    assert "_ARTICLE_SCENARIOS_DDL" not in (ROOT / "api" / "scenarios.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS article_scenarios" in SB.ARTICLE_SCENARIOS_DDL


def test_every_moved_step_goes_through_the_isolated_helper():
    """One statement per transaction, a failure recorded in `schema.ok`: no step keeps its
    statements in one `engine.begin()`, where the first failure undid the others."""
    for step in SB.STARTUP_SCHEMA:
        calls = _calls(inspect.getsource(step))
        assert "_exec_ddl_isolated" in calls, step.__name__
        assert "begin" not in calls and "connect" not in calls, step.__name__


# ── The lifespan ─────────────────────────────────────────────────────────────

def test_the_startup_runs_from_the_lifespan_once(monkeypatch):
    from fastapi.testclient import TestClient
    calls = []
    monkeypatch.setattr(SB, "startup_event", lambda: calls.append("startup"))
    with TestClient(main.app):
        assert calls == ["startup"]
    assert calls == ["startup"]
    assert not getattr(main.app.router, "on_startup", [])
    for path in (ROOT / "api").glob("*.py"):
        assert "on_event" not in _calls(path.read_text(encoding="utf-8")), path.name


# ── The worker: the free backfill first, whatever the key ───────────────────

def test_the_abstract_backfill_runs_without_an_openai_key(monkeypatch):
    import llm_usage
    monkeypatch.setenv("OPENAI_API_KEY", "")
    ran = []
    monkeypatch.setattr(SB, "_backfill_abstracts_once", lambda limit=50, http_get=None: ran.append(limit) or {})

    class _NoClient:
        def __init__(self, *a, **k):
            raise AssertionError("an OpenAI client was built without a key")
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _NoClient)
    monkeypatch.setattr(SB, "relaunch_budget_paused_pipelines",
                        lambda *a, **k: pytest.fail("a paid step ran without a key"))
    monkeypatch.setattr(SB, "background_embedding_sql", lambda: pytest.fail("the embedding ran without a key"))
    SB._enrichment_cycle()
    assert ran == [SB._ABS_BATCH], "Europe PMC asks for no key: the backfill waited for OpenAI's"


def test_the_worker_can_be_left_off_where_the_backfill_would_run_behind_assertions():
    """The backfill needs no key now: the tests, the smoke test and the demo video, which
    run without one, would query Europe PMC and rewrite abstracts behind their assertions."""
    import os
    start = inspect.getsource(SB.startup_event)
    assert 'if _startup_flag("ENRICHMENT_WORKER_ON_STARTUP"):' in start
    assert start.index('_startup_flag("ENRICHMENT_WORKER_ON_STARTUP")') < start.index(
        "target=_background_enrichment_worker")
    assert os.environ.get("ENRICHMENT_WORKER_ON_STARTUP") == "0", "tests/conftest.py leaves it off"
    for script in ("smoke_e2e.py", "demo_video.py"):
        assert '"ENRICHMENT_WORKER_ON_STARTUP": "0"' in (ROOT / "scripts" / script).read_text(encoding="utf-8")
    assert "ENRICHMENT_WORKER_ON_STARTUP=1" in (ROOT / ".env.example").read_text(encoding="utf-8")


def test_a_failed_backfill_does_not_stop_the_cycle(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")

    def _down(*a, **k):
        raise RuntimeError("Europe PMC is down")
    monkeypatch.setattr(SB, "_backfill_abstracts_once", _down)
    SB._enrichment_cycle()                                   # logged, not raised


# ── The worker's selections and their partial indexes share one text ─────────

def test_each_worker_selection_is_the_predicate_of_its_index():
    indexes = {name: (ddl, prefix) for name, ddl, prefix in SB.worker_indexes()}
    for name, (ddl, _prefix) in indexes.items():
        assert ddl.startswith(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} "), name
    # The embedding batch: the pipeline's pending rule, in the key's order.
    from api.pipeline import _EMB_TODO_SQL
    emb_ddl, emb_prefix = indexes["ix_doc_chunk_unembedded"]
    assert emb_prefix is None and emb_ddl.endswith("ON document_chunk (chunk_type DESC, id) WHERE embedding IS NULL")
    emb = SB.background_embedding_sql()
    assert _EMB_TODO_SQL in emb and "c.embedding IS NULL" in _EMB_TODO_SQL
    assert "ORDER BY c.chunk_type DESC, c.id" in emb and "LIMIT :lim" in emb
    assert "background_embedding_sql()" in inspect.getsource(SB._enrichment_cycle)
    # The abstract backfill.
    (abs_name, (abs_ddl, abs_prefix)), = [(n, v) for n, v in indexes.items() if n.startswith(SB.ABSTRACT_TODO_INDEX_PREFIX)]
    assert abs_ddl.endswith(f"ON literature_document (id) WHERE {SB.abstract_backfill_todo_sql()}")
    assert f"WHERE {SB.abstract_backfill_todo_sql()}" in SB.abstract_backfill_sql()
    assert "ORDER BY id LIMIT :lim" in SB.abstract_backfill_sql()
    assert "text(abstract_backfill_sql())" in inspect.getsource(SB._backfill_abstracts_once)
    # The PICO batch: the rule of `enrichment.pico_todo_sql`, keyed by the batch's order.
    (pico_name, (pico_ddl, pico_prefix)), = [(n, v) for n, v in indexes.items() if n.startswith(SB.PICO_TODO_INDEX_PREFIX)]
    pico_where = f"project_context = 'literev' AND {E.pico_todo_sql('literature_document')}"
    assert pico_ddl.endswith(f"ON literature_document ((pico_json IS NULL) DESC, id) WHERE {pico_where}")
    sel = SB.background_pico_sql()
    assert "WHERE project_context = 'literev'" in sel and E.pico_todo_sql("literature_document") in sel
    assert "ORDER BY (pico_json IS NULL) DESC, id" in sel
    assert abs_prefix == SB.ABSTRACT_TODO_INDEX_PREFIX and pico_prefix == SB.PICO_TODO_INDEX_PREFIX


def test_a_rule_that_changes_gets_a_new_index_name():
    """`IF NOT EXISTS` would keep an index whose predicate the new query no longer implies,
    and the scan would come back unannounced. The name carries the rule's digest."""
    a = SB._predicate_index("ix_x", "t", "id", "a < 3")
    assert a[0] == SB._predicate_index("ix_x", "t", "id", "a  <\n 3")[0], "whitespace is not a new rule"
    b = SB._predicate_index("ix_x", "t", "id", "a < 4")
    assert a[0] != b[0] and a[0].startswith("ix_x_") and len(a[0]) <= 63
    perf = inspect.getsource(SB._ensure_performance_indexes)
    assert "_drop_superseded_indexes(_prefix, _name)" in perf
    assert "starts_with(indexname, :p) AND indexname <> :keep" in inspect.getsource(SB._drop_superseded_indexes)


def test_the_two_reads_have_their_indexes_and_the_stale_ones_go():
    lib = dict(SB.LIBRARY_INDEXES)
    assert lib["ix_litdoc_scenario_type"].endswith(
        "ON literature_document (scenario_type) WHERE scenario_type IS NOT NULL")
    # The digests read the links alone (audit A10-36): the legacy column is read by no request.
    assert "scenario_type" not in A._ARRIVALS_CTE
    assert "LOWER(external_id) = ANY(CAST(:eids AS text[]))" in SRC.library_check_sql()
    for ddl in lib.values():
        assert ddl.startswith("CREATE INDEX CONCURRENTLY IF NOT EXISTS ")
    assert set(SB.STALE_INDEXES) == {"ix_article_scenarios_scenario", "ix_litdoc_is_duplicate"}
    perf = inspect.getsource(SB._ensure_performance_indexes)
    for name in SB.STALE_INDEXES:
        assert f"{name} ON" not in perf, f"{name} is still created"
    assert "for _name in STALE_INDEXES:" in perf and "_drop_index_concurrently(_name)" in perf
    assert "DROP INDEX CONCURRENTLY IF EXISTS" in inspect.getsource(SB._drop_index_concurrently)
    # The title backfill: guarded, after its own partial index, out of the btree list.
    assert "UPDATE literature_document SET title_norm" not in perf
    assert perf.index("_ensure_concurrent_index(*TITLE_NORM_MISSING_INDEX)") < perf.index("_backfill_title_norm()")
    guard = inspect.getsource(SB._backfill_title_norm)
    assert guard.index("SELECT EXISTS") < guard.index("UPDATE literature_document")
    assert SB.TITLE_NORM_MISSING_INDEX[1].endswith(f"WHERE {SB.TITLE_NORM_MISSING_SQL}")


# ── Against a database: the planner reads the new indexes ────────────────────

def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                        # noqa: BLE001
        return False


@contextmanager
def _statements():
    """Every SQL statement `main.engine` sends while the block runs."""
    from sqlalchemy import event
    seen: list[str] = []

    def _on(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)
    event.listen(main.engine, "before_cursor_execute", _on)
    try:
        yield seen
    finally:
        event.remove(main.engine, "before_cursor_execute", _on)


@pytest.fixture()
def indexed(db_conn):
    """The worker's and the two reads' indexes, built on the suite's tables, dropped after."""
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created_chunks = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("doi", "TEXT"), ("external_id", "TEXT"),
                         ("scenario_type", "VARCHAR(128)"), ("is_duplicate", "BOOLEAN DEFAULT FALSE"),
                         ("abstract_backfill_attempted", "BOOLEAN DEFAULT FALSE"),
                         ("pico_fulltext_attempted", "BOOLEAN DEFAULT FALSE"),
                         ("pico_attempts", "INTEGER DEFAULT 0"), ("title_norm", "TEXT")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"), ("assigned_at", "TIMESTAMP")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("embedding", "TEXT"), ("embedding_attempts", "INTEGER DEFAULT 0"),
                         ("content", "TEXT"), ("chunk_type", "TEXT")):
            cur.execute(f"ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("SELECT to_regclass('scenario_settings') IS NULL")
        if cur.fetchone()[0]:
            SB._ensure_scenario_settings_table()
    built = [(n, d) for n, d, _p in SB.worker_indexes()] + list(SB.LIBRARY_INDEXES)
    built.append((SB.DOI_LOWER_INDEX, SB._DOI_LOWER_INDEX_SQL))
    for name, ddl in built:
        assert SB._ensure_concurrent_index(name, ddl) == "ok", name
    with db_conn.cursor() as cur:
        cur.execute("ANALYZE literature_document")
        cur.execute("ANALYZE document_chunk")
    yield db_conn
    with db_conn.cursor() as cur:
        for name, _ddl in built:
            if name != SB.DOI_LOWER_INDEX:
                cur.execute(f"DROP INDEX IF EXISTS {name}")
        if created_chunks:
            cur.execute("DROP TABLE document_chunk")


def _plan(sql: str, params: dict) -> str:
    """The plan, sequential scans disabled: an index the predicate does not imply cannot
    be chosen at any price, so its name in the plan proves the implication."""
    from sqlalchemy import text
    with main.engine.begin() as c:
        c.execute(text("SET LOCAL enable_seqscan = off"))
        return "\n".join(r[0] for r in c.execute(text("EXPLAIN " + sql), params))


def test_the_worker_selections_and_the_library_check_read_the_new_indexes(indexed):
    by_prefix = {prefix: name for name, _ddl, prefix in SB.worker_indexes() if prefix}
    plan = _plan(SB.background_embedding_sql(), {"lim": 500})
    assert "ix_doc_chunk_unembedded" in plan, plan
    plan = _plan(SB.abstract_backfill_sql(), {"lim": 50})
    assert by_prefix[SB.ABSTRACT_TODO_INDEX_PREFIX] in plan, plan
    plan = _plan(SB.background_pico_sql(), {"lim": 50})
    assert by_prefix[SB.PICO_TODO_INDEX_PREFIX] in plan, plan
    plan = _plan(SRC.library_check_sql(), {"eids": ["pmid:1", "https://openalex.org/w1"], "dois": ["10.1/a"]})
    assert "ix_litdoc_external_id_lower" in plan and "ix_litdoc_doi_lower" in plan, plan
    # The digests' arrivals read the links by their scenario, never the library by its legacy
    # column (audit A10-36).
    plan = _plan(f"{A._ARRIVALS_CTE} SELECT COUNT(*) FROM first_arrival f WHERE {A._IS_NEW}",
                 {"sid": "usr-wp17-alerts", "since": None})
    assert "scenario_type" not in plan, plan


def test_the_title_backfill_reads_one_index_when_there_is_nothing_to_fill(indexed):
    from sqlalchemy import text
    assert SB._ensure_concurrent_index(*SB.TITLE_NORM_MISSING_INDEX) == "ok"
    doc = 99171
    try:
        SB._backfill_title_norm()                            # whatever the suite left
        with _statements() as seen:
            assert SB._backfill_title_norm() == 0
        assert len(seen) == 1 and "SELECT EXISTS" in seen[0], seen
        assert "ix_litdoc_title_norm_missing" in _plan(
            f"SELECT EXISTS (SELECT 1 FROM literature_document WHERE {SB.TITLE_NORM_MISSING_SQL})", {})
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM literature_document WHERE id = :d"), {"d": doc})
            c.execute(text("INSERT INTO literature_document (id, title, source, project_context) "
                           "VALUES (:d, 'A Title, With Punctuation!', 'pubmed', 'literev')"), {"d": doc})
            c.execute(text("UPDATE literature_document SET title_norm = NULL WHERE id = :d"), {"d": doc})
        assert SB._backfill_title_norm() >= 1
        with main.engine.connect() as c:
            assert c.execute(text("SELECT title_norm FROM literature_document WHERE id = :d"),
                             {"d": doc}).scalar() == "a title with punctuation"
    finally:
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM literature_document WHERE id = :d"), {"d": doc})
        with indexed.cursor() as cur:
            cur.execute("DROP INDEX IF EXISTS ix_litdoc_title_norm_missing")


def test_a_stale_index_is_dropped_and_a_superseded_rule_index_too(indexed):
    with indexed.cursor() as cur:
        cur.execute("CREATE INDEX IF NOT EXISTS ix_litdoc_is_duplicate ON literature_document (is_duplicate)")
        cur.execute("CREATE INDEX IF NOT EXISTS ix_litdoc_wp17probe_0000aaaa ON literature_document (id)")
        cur.execute("CREATE INDEX IF NOT EXISTS ix_litdoc_wp17probe_0000bbbb ON literature_document (id)")
    assert SB._drop_index_concurrently("ix_litdoc_is_duplicate") is True
    assert SB._drop_superseded_indexes("ix_litdoc_wp17probe", "ix_litdoc_wp17probe_0000bbbb") == [
        "ix_litdoc_wp17probe_0000aaaa"]
    with indexed.cursor() as cur:
        cur.execute("SELECT indexname FROM pg_indexes WHERE indexname IN "
                    "('ix_litdoc_is_duplicate', 'ix_litdoc_wp17probe_0000aaaa', 'ix_litdoc_wp17probe_0000bbbb')")
        left = {r[0] for r in cur.fetchall()}
        cur.execute("DROP INDEX IF EXISTS ix_litdoc_wp17probe_0000bbbb")
    assert left == {"ix_litdoc_wp17probe_0000bbbb"}
