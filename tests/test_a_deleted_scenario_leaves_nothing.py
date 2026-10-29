"""A deleted scenario leaves nothing behind, and what runs for it stops.

Findings of the 28 October audit pinned here (WP-11):

- A4-19: the DELETE route cleaned four tables, the duplicate purge five, and ten others
  kept their rows for good (scoring passes, resume cursors, reviewers, the audit sample,
  decision imports, alert subscriptions...). The uploaded datasets and model artifacts
  stayed on disk. A pipeline running for the scenario kept writing links, settings and
  scores for a scenario that no longer existed. Both paths now read one list,
  `SCENARIO_CHILD_TABLES`, the files are unlinked, and the pipeline and the search stop at
  their next step and remove what they wrote meanwhile.
- A4-26: a field longer than its column, or an unknown folder, was a 500.
- A3-14: the status routes serialised the live job dict while the job's thread wrote it.
"""
from __future__ import annotations

import datetime
import glob
import os
import re
import threading
import time
import uuid

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import pipeline as P  # noqa: E402
from api import scenario_store as SS  # noqa: E402
from api import scenarios as SC  # noqa: E402

SID = "usr-wp11-deleted"
KEY = {"X-API-Key": "test-write-key"}
DOCS = (99101, 99102, 99103)
LATE_DOC = 99104
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ── The list is every table that keeps rows for one scenario ─────────────────

def _tables_with_a_scenario_column() -> set[str]:
    files = (glob.glob(os.path.join(ROOT, "api", "*.py")) + glob.glob(os.path.join(ROOT, "*.py"))
             + glob.glob(os.path.join(ROOT, "alembic", "versions", "*.py"))
             + [os.path.join(ROOT, "schema.sql")])
    pattern = re.compile(r"CREATE TABLE(?: IF NOT EXISTS)?\s+([a-z_][a-z0-9_]*)\s*\((.*?)\n\s*\)", re.S | re.I)
    found: set[str] = set()
    for path in files:
        try:
            src = open(path, encoding="utf-8").read()
        except OSError:
            continue
        for m in pattern.finditer(src):
            if re.search(r"\bscenario_id\b", m.group(2)):
                found.add(m.group(1).lower())
    return found


def test_every_table_with_a_scenario_id_is_in_the_list():
    created = _tables_with_a_scenario_column()
    listed = set(SS.SCENARIO_CHILD_TABLES)
    assert created - listed == set(), (
        f"tables that keep rows for a scenario and are not cleaned when it is deleted: "
        f"{sorted(created - listed)}. Add them to SCENARIO_CHILD_TABLES (api/scenario_store.py).")
    assert listed - created == set(), f"listed but never created: {sorted(listed - created)}"


def test_the_delete_route_and_the_purge_read_the_list():
    import inspect
    for fn in (SC.delete_user_scenario, SC._purge_duplicate_searches):
        src = inspect.getsource(fn)
        assert "delete_scenario_children(" in src, fn.__name__
        assert "DELETE FROM article_scenarios" not in src, fn.__name__


# ── Fixture: one scenario with a row in every child table this database has ──

def _filler(column: str, data_type: str):
    t = data_type.lower()
    if t in ("integer", "bigint", "smallint"):
        return 1
    if t in ("text", "character varying", "character"):
        return "x"
    if t in ("jsonb", "json"):
        return "{}"
    if t == "boolean":
        return False
    if t.startswith("timestamp") or t == "date":
        return datetime.datetime(2026, 10, 1)
    if t in ("double precision", "real", "numeric"):
        return 0
    raise LookupError(f"{column}: {data_type}")


def _seed_children(conn, sid: str) -> set[str]:
    """One row for `sid` in each child table that exists here, its NOT NULL columns filled
    by type. A table whose row cannot be written that way (a foreign key) is left out."""
    seeded: set[str] = set()
    with conn.cursor() as cur:
        for table in SS.SCENARIO_CHILD_TABLES:
            cur.execute("SELECT to_regclass(%s)", (table,))
            if cur.fetchone()[0] is None:
                continue
            cur.execute("SELECT column_name, data_type FROM information_schema.columns"
                        " WHERE table_schema = 'public' AND table_name = %s"
                        " AND is_nullable = 'NO' AND column_default IS NULL", (table,))
            try:
                cols = {name: (sid if name == "scenario_id" else _filler(name, typ))
                        for name, typ in cur.fetchall()}
            except LookupError:
                continue
            cols["scenario_id"] = sid
            try:
                with conn.transaction():
                    cur.execute(f"INSERT INTO {table} ({', '.join(cols)})"
                                f" VALUES ({', '.join(['%s'] * len(cols))})", list(cols.values()))
                seeded.add(table)
            except Exception:                                # noqa: BLE001 - a foreign key
                continue
    return seeded


def _leftovers(conn, sid: str) -> dict[str, int]:
    out: dict[str, int] = {}
    with conn.cursor() as cur:
        for table in SS.SCENARIO_CHILD_TABLES:
            cur.execute("SELECT to_regclass(%s)", (table,))
            if cur.fetchone()[0] is None:
                continue
            cur.execute(f"SELECT COUNT(*) FROM {table} WHERE scenario_id = %s", (sid,))
            n = cur.fetchone()[0]
            if n:
                out[table] = n
        cur.execute("SELECT COUNT(*) FROM user_scenarios WHERE id = %s", (sid,))
        if cur.fetchone()[0]:
            out["user_scenarios"] = 1
    return out


def _forget(sid: str) -> None:
    SS._DELETED_SCENARIOS.pop(sid, None)
    SC._user_scenario_pipeline_jobs.pop(sid, None)
    SC._user_scenario_populate_jobs.pop(sid, None)


def _purge_rows(conn, sid: str) -> None:
    with conn.cursor() as cur:
        for table in SS.SCENARIO_CHILD_TABLES:
            cur.execute("SELECT to_regclass(%s)", (table,))
            if cur.fetchone()[0] is not None:
                cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))


@pytest.fixture()
def scenario(db_conn):
    try:
        with main.engine.connect():
            pass
    except Exception:                                        # noqa: BLE001
        pytest.skip("main.engine cannot reach the database")
    from conftest import ensure_document_columns
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_restarts INTEGER DEFAULT 0")
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created_chunks = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("SELECT to_regclass('scenario_settings') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_scenario_settings_table()
        for col in ("extraction_started_at", "extraction_finished_at"):
            cur.execute(f"ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS {col} TIMESTAMP")
        for ensure in ("_ensure_reviewer_registry", "_ensure_learning_tables", "_ensure_model_dataset_table",
                       "_ensure_model_run_table", "_ensure_source_fetch_cursor", "_ensure_scoring_tables",
                       "_ensure_import_tables", "_ensure_additions_table"):
            fn = getattr(main, ensure, None)
            if fn:
                try:
                    fn()
                except Exception:                            # noqa: BLE001
                    pass
        _purge_rows(db_conn, SID)
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS) + [LATE_DOC],))
        for d in list(DOCS) + [LATE_DOC]:
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context)"
                        " VALUES (%s, %s, 'An abstract long enough to be read.', 'pubmed', 'literev')",
                        (d, f"Paper {d}"))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_status)"
                    " VALUES (%s, 'Deleted', 'nothing matches this', 'boolean', '{}', 'running')", (SID,))
    _forget(SID)
    yield db_conn
    _forget(SID)
    _purge_rows(db_conn, SID)
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS) + [LATE_DOC],))
        if created_chunks:
            cur.execute("DROP TABLE document_chunk")


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


# ── A4-19: the route removes every row and the files under the scenario ──────

def test_delete_removes_every_child_row_and_the_scenario_files(scenario, tmp_path, monkeypatch):
    import api.model_data as MD
    monkeypatch.setattr(MD, "MODEL_DATA_DIR", tmp_path / "model_data")
    model_dir = tmp_path / "model_data" / SID / "model"
    model_dir.mkdir(parents=True)
    dataset, artifact = model_dir / "1_data.csv", model_dir / "artifact_1.joblib"
    dataset.write_text("a,b\n1,2\n")
    artifact.write_bytes(b"model")
    outside = tmp_path / "a_demo_dataset.csv"
    outside.write_text("never touched")

    seeded = _seed_children(scenario, SID)
    assert {"article_scenarios", "scenario_settings", "scenario_reviewer", "double_blind_audit",
            "source_fetch_cursor", "scenario_score_pass", "scenario_model_dataset",
            "scenario_model_run"} <= seeded, seeded
    with scenario.cursor() as cur:
        cur.execute("UPDATE scenario_model_dataset SET stored_path = %s WHERE scenario_id = %s",
                    (str(dataset), SID))
        cur.execute("INSERT INTO scenario_model_dataset (scenario_id, stored_path) VALUES (%s, %s)",
                    (SID, str(outside)))
        cur.execute("UPDATE scenario_model_run SET artifact_path = %s WHERE scenario_id = %s",
                    (str(artifact), SID))

    r = _client().delete(f"/user-scenarios/{SID}", headers=KEY)
    assert r.status_code == 200, r.text
    body = r.json()
    assert _leftovers(scenario, SID) == {}, "rows survived the deletion of their scenario"
    assert set(body["rows_removed"]) == seeded
    assert body["files_removed"] == 2
    assert not (tmp_path / "model_data" / SID).exists()
    assert outside.read_text() == "never touched", "a file outside the scenario's folder was removed"


def test_delete_needs_the_key_and_a_scenario(scenario):
    c = _client()
    assert c.delete(f"/user-scenarios/{SID}").status_code == 401
    assert c.delete("/user-scenarios/usr-wp11-nothing-here", headers=KEY).status_code == 404
    assert _leftovers(scenario, SID) == {"user_scenarios": 1}


def test_files_are_only_removed_under_the_model_folder(tmp_path, monkeypatch):
    import api.model_data as MD
    monkeypatch.setattr(MD, "MODEL_DATA_DIR", tmp_path / "md")
    (tmp_path / "md").mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("x")
    for bad in ("..", "../md", "a/b", "", ".hidden"):
        assert SC._remove_scenario_files(bad, [str(victim)]) == 0, bad
    assert SC._remove_scenario_files("usr-ok", [str(victim)]) == 0
    assert victim.exists()


# ── A4-19: the duplicate purge cleans the same tables, and spares a running job ──

def test_the_purge_removes_children_and_spares_a_running_search(scenario, monkeypatch):
    query = f"wp11 purge probe {uuid.uuid4().hex[:8]}"
    old, busy, new = "usr-wp11-purge-old", "usr-wp11-purge-busy", "usr-wp11-purge-new"
    try:
        with scenario.cursor() as cur:
            for i, sid in enumerate((old, busy, new)):
                _purge_rows(scenario, sid)
                cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, created_at)"
                            " VALUES (%s, 'dup', %s, 'boolean', '{}', FALSE, NOW() - %s * INTERVAL '1 hour')",
                            (sid, query, 3 - i))
        _seed_children(scenario, old)
        _seed_children(scenario, busy)
        SC._user_scenario_pipeline_jobs[busy] = {"overall_status": "running", "heartbeat": time.time(),
                                                 "started_at": time.time()}
        with main.engine.begin() as conn:
            purged = SC._purge_duplicate_searches(conn)
        assert old in [p[0] for p in purged] and busy not in [p[0] for p in purged]
        assert _leftovers(scenario, old) == {}
        assert "user_scenarios" in _leftovers(scenario, busy), "a search still running was purged"
    finally:
        for sid in (old, busy, new):
            _forget(sid)
            _purge_rows(scenario, sid)


# ── A4-19: a pipeline whose scenario is deleted stops within one step ────────

def _populate_that_sees_its_scenario_deleted(how: str):
    from sqlalchemy import text

    def _fake(*a, **k):
        with main.engine.begin() as c:
            for d in DOCS:
                c.execute(text("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (:s, :d)"
                               " ON CONFLICT DO NOTHING"), {"s": SID, "d": d})
        if how == "route":
            r = _client().delete(f"/user-scenarios/{SID}", headers=KEY)
            assert r.status_code == 200, r.text
        else:                     # another API process: the row is gone, no flag here
            with main.engine.begin() as c:
                SS.delete_scenario_children(c, [SID])
                c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": SID})
        # A late write of the step that was running when the scenario was deleted.
        with main.engine.begin() as c:
            c.execute(text("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (:s, :d)"
                           " ON CONFLICT DO NOTHING"), {"s": SID, "d": LATE_DOC})
            c.execute(text("INSERT INTO scenario_settings (scenario_id) VALUES (:s) ON CONFLICT DO NOTHING"),
                      {"s": SID})
        return len(DOCS) + 1
    return _fake


@pytest.mark.parametrize("how", ["route", "another_process"])
def test_a_pipeline_deleted_during_a_step_stops_and_leaves_no_row(scenario, monkeypatch, how):
    monkeypatch.setattr(P, "_run_user_scenario_populate", _populate_that_sees_its_scenario_deleted(how))
    P._run_user_scenario_full_pipeline(SID, "nothing matches this", {})
    job = SC._user_scenario_pipeline_jobs[SID]
    assert job["overall_status"] == "cancelled" and job.get("cancelled") is True, job
    assert "supprimé" in (job.get("message") or ""), job.get("message")
    assert job["steps"]["embed"]["status"] == "pending", "the next step started for a deleted scenario"
    assert _leftovers(scenario, SID) == {}, "the late write of the running step survived"
    assert SS.scenario_deleted(SID) is (how == "route")


def test_a_cancelled_pipeline_is_not_listed_as_running(scenario, monkeypatch):
    monkeypatch.setattr(P, "_run_user_scenario_populate", _populate_that_sees_its_scenario_deleted("route"))
    P._run_user_scenario_full_pipeline(SID, "nothing matches this", {})
    assert all(i["scenario_id"] != SID for i in SC.get_activity()["running"])
    assert SC._scenario_job_active(SID) is False


def test_the_delete_route_marks_the_running_jobs_cancelled(scenario):
    now = time.time()
    SC._user_scenario_pipeline_jobs[SID] = {"overall_status": "running", "heartbeat": now, "started_at": now}
    SC._user_scenario_populate_jobs[SID] = {"status": "running", "heartbeat": now, "started_at": now}
    body = _client().delete(f"/user-scenarios/{SID}", headers=KEY).json()
    assert sorted(body["jobs_cancelled"]) == ["pipeline", "search"]
    assert SC._user_scenario_pipeline_jobs[SID]["overall_status"] == "cancelled"
    assert SC._user_scenario_populate_jobs[SID]["status"] == "cancelled"
    assert SS.scenario_deleted(SID)


def test_a_delete_that_fails_leaves_the_scenario_alive_and_runnable(scenario, monkeypatch):
    """The flag went up before the transaction and stayed up when it failed (a deadlock, a
    dropped connection): the scenario was still there, and every pipeline and search run
    for it stopped at once, until the API restarted. The jobs were marked cancelled too,
    so a second search could start beside the one still running."""
    from fastapi.testclient import TestClient

    from conftest import patch_app
    now = time.time()
    SC._user_scenario_pipeline_jobs[SID] = {"overall_status": "running", "heartbeat": now, "started_at": now}
    SC._user_scenario_populate_jobs[SID] = {"status": "running", "heartbeat": now, "started_at": now}

    def _deadlock(conn, ids):
        raise RuntimeError("deadlock detected")

    patch_app(monkeypatch, "delete_scenario_children", _deadlock)
    r = TestClient(main.app, raise_server_exceptions=False).delete(f"/user-scenarios/{SID}", headers=KEY)
    assert r.status_code == 500
    assert "user_scenarios" in _leftovers(scenario, SID)
    assert SS.scenario_deleted(SID) is False, "the flag of a deletion that did not happen stayed up"
    assert SC._user_scenario_pipeline_jobs[SID]["overall_status"] == "running"
    assert SC._user_scenario_populate_jobs[SID]["status"] == "running"
    assert SC._scenario_job_active(SID) is True


def test_update_step_stops_on_the_flag_before_writing_anything(scenario, monkeypatch):
    """The step ticks read the flag first: nothing more is written for the scenario."""
    SS.mark_scenario_deleted(SID)
    monkeypatch.setattr(P, "_run_user_scenario_populate",
                        lambda *a, **k: pytest.fail("the search ran for a deleted scenario"))
    P._run_user_scenario_full_pipeline(SID, "nothing matches this", {})
    job = SC._user_scenario_pipeline_jobs[SID]
    assert job["overall_status"] == "cancelled"
    with scenario.cursor() as cur:
        cur.execute("SELECT pipeline_step FROM user_scenarios WHERE id = %s", (SID,))
        assert cur.fetchone()[0] in (None, ""), "the step was written for a deleted scenario"


def test_cleaning_after_a_deletion_never_touches_a_living_scenario(scenario):
    _seed_children(scenario, SID)
    assert SS.clean_after_deleted_scenario(SID) == {}
    assert "article_scenarios" in _leftovers(scenario, SID)


# ── A4-26: a refused field is a 422 that names it, not a 500 ────────────────

@pytest.mark.parametrize("payload", [
    {"mode": "m" * 21},
    {"folder_id": "f" * 41},
    {"result_count": 2_147_483_648},
    {"combinator": "c" * 21},
])
def test_a_new_scenario_with_an_oversized_field_is_refused(scenario, payload):
    r = _client().post("/user-scenarios", headers=KEY,
                       json={"name": "Too long", "query": "avian influenza", **payload})
    assert r.status_code == 422, r.text[:300]


def test_an_unknown_folder_is_a_422_that_names_it(scenario):
    c = _client()
    r = c.post("/user-scenarios", headers=KEY,
               json={"name": "Foldered", "query": "avian influenza wp11", "pinned": True,
                     "folder_id": "fld-does-not-exist"})
    assert r.status_code == 422 and "fld-does-not-exist" in r.json()["detail"], r.text[:300]
    r = c.patch(f"/user-scenarios/{SID}", headers=KEY, json={"folder_id": "fld-does-not-exist"})
    assert r.status_code == 422 and "fld-does-not-exist" in r.json()["detail"], r.text[:300]
    r = c.patch(f"/user-scenarios/{SID}", headers=KEY, json={"kind": "k" * 21})
    assert r.status_code == 422


@pytest.mark.parametrize("payload", [{"color": "#" + "a" * 20}, {"sort_order": 2_000_000},
                                     {"sort_order": -2_000_000}])
def test_a_folder_with_an_out_of_range_field_is_refused(scenario, payload):
    r = _client().post("/user-scenario-folders", headers=KEY, json={"name": "F", **payload})
    assert r.status_code == 422, r.text[:300]


# ── A3-14: the status route serialises a copy, never the live dict ───────────

def test_the_status_route_survives_a_job_written_while_it_reads(scenario):
    now = time.time()
    SC._user_scenario_pipeline_jobs[SID] = {"overall_status": "running", "heartbeat": now,
                                            "started_at": now, "steps": {"ingest": {"status": "running"}}}
    stop = threading.Event()

    def _writer():
        i = 0
        while not stop.is_set():
            steps = SC._user_scenario_pipeline_jobs[SID]["steps"]
            steps[f"s{i % 64}"] = {"status": "running", "n": i}
            steps.pop(f"s{(i + 32) % 64}", None)
            i += 1

    t = threading.Thread(target=_writer, daemon=True)
    t.start()
    try:
        c = _client()
        codes = [c.get(f"/user-scenarios/{SID}/pipeline/status").status_code for _ in range(150)]
    finally:
        stop.set()
        t.join(timeout=5)
    assert set(codes) == {200}, codes


def test_a_snapshot_is_a_copy():
    jobs = {"x": {"overall_status": "running", "steps": {"ingest": {"status": "running"}}}}
    snap = SC._job_snapshot(jobs, threading.Lock(), "x")
    snap["steps"]["ingest"]["status"] = "changed"
    assert jobs["x"]["steps"]["ingest"]["status"] == "running"
    assert SC._job_snapshot(jobs, threading.Lock(), "missing") is None


# ── A4-19: a search whose scenario is deleted stops paging and links nothing ──

def test_a_search_whose_scenario_is_deleted_stops_and_links_nothing(scenario, monkeypatch):
    import collections

    import requests as _real_requests
    from sqlalchemy import text

    from api import relevance as R
    from test_the_counters_stop_at_the_corpus_freeze import _empty_for, _Resp

    calls: collections.Counter = collections.Counter()

    def _crossref_page(page: int) -> _Resp:
        items = [{"DOI": f"10.5555/wp11del.p{page}.{i}",
                  "title": [f"Avian influenza among poultry workers, record {page}.{i}"] if i < 5 else [],
                  "abstract": "An abstract long enough to pass the thirty character rule. " * 2,
                  "created": {"date-parts": [[2023]]}} for i in range(1000)]
        return _Resp(200, {"message": {"items": items, "total-results": 1_000_000}})

    def _fake_get(url, **kw):
        if "crossref" in str(url):
            calls["crossref"] += 1
            if calls["crossref"] == 1:
                SC.delete_user_scenario(SID)          # deleted while its search runs
            return _crossref_page(calls["crossref"])
        return _empty_for(str(url))

    def _fake_post(url, **kw):
        return _empty_for(str(url))

    monkeypatch.setattr(_real_requests, "get", _fake_get)
    monkeypatch.setattr(_real_requests, "post", _fake_post)
    from conftest import patch_app
    patch_app(monkeypatch, "_ncbi_get", lambda url, params=None, timeout=30, use_key=True: _fake_get(url))
    monkeypatch.setattr(P, "POPULATE_FEDERATION_BUDGET", 60.0)
    monkeypatch.setattr(R, "_run_semantic_rerank_inline", lambda *a, **k: 0)
    with main.engine.begin() as c:
        c.execute(text("DELETE FROM source_query_cache"))
    try:
        n = P._run_user_scenario_populate(SID, '"avian influenza" AND "poultry workers"', {},
                                          max_results=2000, include_live=True, force_live=True)
        job = SC._user_scenario_populate_jobs.get(SID) or {}
        assert n == 0
        assert job.get("status") == "cancelled" and job.get("cancelled") is True, job.get("status")
        assert calls["crossref"] == 1, "the search kept paging for a deleted scenario"
        assert _leftovers(scenario, SID) == {}
    finally:
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM document_chunk WHERE document_id IN (SELECT id FROM literature_document"
                           " WHERE doi LIKE '10.5555/wp11del.%')"))
            c.execute(text("DELETE FROM article_scenarios WHERE document_id IN (SELECT id FROM literature_document"
                           " WHERE doi LIKE '10.5555/wp11del.%')"))
            c.execute(text("DELETE FROM literature_document WHERE doi LIKE '10.5555/wp11del.%'"))
