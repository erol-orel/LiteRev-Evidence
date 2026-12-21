"""A pipeline ends, in the database too, and a restart relaunches it with a budget.

Audit of 28 October 2026, work package 6 (A1-01, A1-03, A4-05, A4-21, A1-10, A1-18,
A1-19, A5-27, A6-14). Every deploy restarts the API, and the startup relaunches every
scenario whose `pipeline_status` or `populate_status` still reads running. Two exits never
wrote their end: a pipeline whose search found nothing returned with the in-memory job at
done and the row at running (relaunched at every deploy, listed by /activity for good),
and a search that raised wrote its error in memory only. The relaunch had no budget, the
"already running" guards had no heartbeat, the pipeline federated beside a search already
running, and a corpus built but unranked was federated again.
"""
import threading
import time

import pytest

pytest.importorskip("fastapi")

from api import pipeline as P
from api import scenarios as SC
from api import schema_boot as SB

SID = "usr-wp06-ends"


class _NoThread:
    """`threading.Thread` that never starts: the launchers are tested for their verdict."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self.target = target

    def start(self):
        pass


class _SyncThread(_NoThread):
    """`threading.Thread` that runs its target at start(): the job's thread, in the test."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        super().__init__(target)
        self.args, self.kwargs = args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


@pytest.fixture()
def scenario(db_conn):
    """A user scenario row with a query, the tables the pipeline reads, no corpus."""
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_status) "
                    "VALUES (%s, 'WP-06', 'nothing matches this', 'boolean', '{}', 'running')", (SID,))
    SC._user_scenario_pipeline_jobs.pop(SID, None)
    SC._user_scenario_populate_jobs.pop(SID, None)
    yield db_conn
    SC._user_scenario_pipeline_jobs.pop(SID, None)
    SC._user_scenario_populate_jobs.pop(SID, None)
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


def _row(conn, cols: str):
    with conn.cursor() as cur:
        cur.execute(f"SELECT {cols} FROM user_scenarios WHERE id = %s", (SID,))
        return cur.fetchone()


# ── A1-01: a pipeline that found nothing ends, in the database too ───────────

def test_a_pipeline_that_found_nothing_reads_done_in_the_database(scenario, monkeypatch):
    monkeypatch.setattr(P, "_run_user_scenario_populate", lambda *a, **k: 0)
    P._run_user_scenario_full_pipeline(SID, "nothing matches this", {})
    status, step, progress, restarts = _row(scenario, "pipeline_status, pipeline_step, pipeline_progress, pipeline_restarts")
    assert (status, step, progress, restarts) == ("done", "done", 100, 0), (status, step, progress, restarts)
    job = SC._user_scenario_pipeline_jobs[SID]
    assert job["overall_status"] == "done" and job["message"]
    # Absent from the activity indicator, which reads the database.
    assert all(i["scenario_id"] != SID for i in SC.get_activity()["running"])


def test_the_end_state_is_written_on_every_exit():
    """One helper, called where the pipeline leaves: the empty corpus, the normal end,
    the fatal handler. A fourth exit added later without it is what this pins against."""
    import inspect
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert src.count("_persist_pipeline_end(") >= 3, src.count("_persist_pipeline_end(")
    assert "_persist_pipeline_end(scenario_id, \"failed\"" in src or "_persist_pipeline_end(scenario_id, 'failed'" in src


# ── A1-03: a search that raised reads error, in the database too ─────────────

def test_a_populate_that_raised_reads_error_in_the_database(scenario, monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("the dedup exploded")
    # The sections before the final assembly each swallow their own errors with a warning;
    # the fatal handler covers the assembly, and the dedup is its first call.
    monkeypatch.setattr(P, "_dedup_scenario_links", _boom)
    # No source is reached: every one fails at once, as offline. The search went out to the
    # eleven live databases and waited for each to answer or time out, six minutes of a run
    # for a test about what happens after them.
    import requests

    def _offline(*a, **k):
        raise requests.ConnectionError("offline in the tests")
    monkeypatch.setattr(requests, "get", _offline)
    monkeypatch.setattr(requests, "post", _offline)
    monkeypatch.setattr(P, "_ncbi_get", _offline)
    monkeypatch.setattr(P, "FETCH_RETRY_BACKOFF_S", (0.0, 0.0, 0.0))
    # A search alone, as the launcher leaves it: the row says the search runs, no pipeline.
    with scenario.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'done', populate_status = 'running' "
                    "WHERE id = %s", (SID,))
    now = time.time()
    SC._user_scenario_populate_jobs[SID] = {"status": "running", "started_at": now, "heartbeat": now,
                                            "ingested": 0, "errors": 0, "total_found": 0, "sources": {}}
    assert P._run_user_scenario_populate(SID, "nothing matches this", {}, 10) == 0
    job = SC._user_scenario_populate_jobs[SID]
    assert job["status"] == "error" and "exploded" in job["error"]
    assert job["started_at"] == now, "the job is updated, not replaced"
    (populate_status,) = _row(scenario, "populate_status")
    assert populate_status == "error"
    assert all(i["scenario_id"] != SID for i in SC.get_activity()["running"])


def test_a_failed_corpus_assembly_ends_the_search_in_error_not_done(scenario, monkeypatch):
    """The assembly (the local match, the corpus written) sat in a try of its own that only
    logged: a dropped connection there left the federation's links and the stale ones, and the
    search still ended "done" with PRISMA figures for a corpus never assembled."""
    import requests

    def _offline(*a, **k):
        raise requests.ConnectionError("offline in the tests")
    monkeypatch.setattr(requests, "get", _offline)
    monkeypatch.setattr(requests, "post", _offline)
    monkeypatch.setattr(P, "_ncbi_get", _offline)
    monkeypatch.setattr(P, "FETCH_RETRY_BACKOFF_S", (0.0, 0.0, 0.0))

    def _cut(*a, **k):
        raise RuntimeError("server closed the connection unexpectedly")
    monkeypatch.setattr(P, "_set_scenario_corpus", _cut)
    with scenario.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'done', populate_status = 'running' "
                    "WHERE id = %s", (SID,))
    now = time.time()
    SC._user_scenario_populate_jobs[SID] = {"status": "running", "started_at": now, "heartbeat": now,
                                            "ingested": 0, "errors": 0, "total_found": 0, "sources": {}}
    assert P._run_user_scenario_populate(SID, "nothing matches this", {}, 10) == 0
    job = SC._user_scenario_populate_jobs[SID]
    assert job["status"] == "error" and "corpus assembly failed" in job["error"]
    assert "closed the connection" in job["error"]
    assert _row(scenario, "populate_status") == ("error",)


# ── A4-05: the startup relaunch has a budget ─────────────────────────────────

def test_a_row_restarted_three_times_is_marked_failed_at_startup(scenario, monkeypatch):
    started: list = []
    monkeypatch.setattr(SB, "_start_pipeline_thread", lambda *a, **k: started.append(a[0]))
    monkeypatch.setattr(SB, "_start_populate_job", lambda *a, **k: started.append(a[0]))
    with scenario.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'running', pipeline_restarts = 3 WHERE id = %s", (SID,))
    SB._relaunch_orphans(only=SID)
    assert SID not in started
    status, restarts = _row(scenario, "pipeline_status, pipeline_restarts")
    assert status == "failed" and restarts == 3


def test_an_orphan_search_out_of_budget_reads_error(scenario, monkeypatch):
    started: list = []
    monkeypatch.setattr(SB, "_start_pipeline_thread", lambda *a, **k: started.append(a[0]))
    monkeypatch.setattr(SB, "_start_populate_job", lambda *a, **k: started.append(a[0]))
    monkeypatch.setenv("RESUME_ON_STARTUP", "1")
    with scenario.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = NULL, populate_status = 'running', "
                    "pipeline_restarts = 3 WHERE id = %s", (SID,))
    SB._relaunch_orphans(only=SID)
    assert SID not in started
    (populate_status,) = _row(scenario, "populate_status")
    assert populate_status == "error"


def test_a_first_restart_relaunches_and_counts(scenario, monkeypatch):
    started: list = []
    monkeypatch.setattr(SB, "_start_pipeline_thread", lambda *a, **k: started.append(a[0]))
    monkeypatch.setattr(SB, "_start_populate_job", lambda *a, **k: started.append(a[0]))
    with scenario.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'running', pipeline_restarts = 0 WHERE id = %s", (SID,))
    SB._relaunch_orphans(only=SID)
    assert SID in started
    status, restarts = _row(scenario, "pipeline_status, pipeline_restarts")
    assert status == "running" and restarts == 1
    assert SC._user_scenario_pipeline_jobs[SID]["auto_restarted"] is True


def test_a_relaunched_pipeline_still_says_it_was_relaunched_once_it_runs(scenario, monkeypatch):
    """A1-16: the pipeline replaced the launcher's job dict whole at its first step, and the
    `auto_restarted` and `restarts` the startup wrote there were gone before anyone read them.
    The entry is now completed, never replaced: the run keeps them, and the launcher's start."""
    monkeypatch.setattr(P, "_run_user_scenario_populate", lambda *a, **k: 0)
    ran: list = []

    def _run_now(oid, query, filters, lang, resume=None, delay_s=0.0):
        ran.append(oid)
        P._run_user_scenario_full_pipeline(oid, query, filters, lang=lang, resume=resume)
    monkeypatch.setattr(SB, "_start_pipeline_thread", _run_now)
    monkeypatch.setattr(SB, "_start_populate_job", lambda *a, **k: None)
    with scenario.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'running', pipeline_restarts = 0 WHERE id = %s", (SID,))
    SB._relaunch_orphans(only=SID)
    assert ran == [SID]
    job = SC._user_scenario_pipeline_jobs[SID]
    assert job["overall_status"] == "done", job
    assert job["auto_restarted"] is True and job["restarts"] == 1
    assert job["started_at"] <= job["heartbeat"]


def test_a_finished_runs_entry_is_not_carried_into_the_next_run(scenario, monkeypatch):
    """Completed only when it is the launcher's entry of THIS run: a finished run's message,
    error or waiting marks are not carried into a run started without a launcher."""
    monkeypatch.setattr(P, "_run_user_scenario_populate", lambda *a, **k: 0)
    SC._user_scenario_pipeline_jobs[SID] = {"overall_status": "error", "error": "the run before",
                                            "waiting_threshold": True, "started_at": 1.0}
    P._run_user_scenario_full_pipeline(SID, "nothing matches this", {})
    job = SC._user_scenario_pipeline_jobs[SID]
    assert job["overall_status"] == "done"
    assert "error" not in job and "waiting_threshold" not in job and job["started_at"] > 1.0


def test_a_pipeline_that_ends_resets_the_budget(scenario, monkeypatch):
    with scenario.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_restarts = 2 WHERE id = %s", (SID,))
    monkeypatch.setattr(P, "_run_user_scenario_populate", lambda *a, **k: 0)
    P._run_user_scenario_full_pipeline(SID, "nothing matches this", {})
    (restarts,) = _row(scenario, "pipeline_restarts")
    assert restarts == 0


# ── A4-21 / A1-10: a guard with a heartbeat, and one search at a time ────────

def test_a_stale_search_job_does_not_block_a_new_one(scenario, monkeypatch):
    monkeypatch.setattr(threading, "Thread", _NoThread)
    old = time.time() - SC.POPULATE_STALE_S - 60
    SC._user_scenario_populate_jobs[SID] = {"status": "running", "started_at": old, "heartbeat": old}
    assert SC._launch_populate_job(SID, "q", {}, 10) == "started"
    job = SC._user_scenario_populate_jobs[SID]
    assert job["started_at"] > old and job["heartbeat"] > old
    assert SC._launch_populate_job(SID, "q", {}, 10) == "already_running"


def test_a_stale_pipeline_job_does_not_block_a_new_one(scenario, monkeypatch):
    monkeypatch.setattr(threading, "Thread", _NoThread)
    old = time.time() - SC.PIPELINE_STALE_S - 60
    SC._user_scenario_pipeline_jobs[SID] = {"overall_status": "running", "started_at": old, "heartbeat": old}
    assert SC._launch_full_pipeline(SID) == "started"
    assert SC._user_scenario_pipeline_jobs[SID]["heartbeat"] > old
    assert SC._launch_full_pipeline(SID) == "already_running"


def test_the_ingest_stage_waits_for_a_search_already_running(scenario, monkeypatch):
    """The pipeline federated beside a search of the same scenario; it now waits for it,
    then reads the corpus the search built instead of building a second one."""
    calls: list = []
    monkeypatch.setattr(P, "_run_user_scenario_populate", lambda *a, **k: calls.append("populate") or 0)
    monkeypatch.setattr(P, "_INGEST_WAIT_POLL_S", 0.01)
    now = time.time()
    SC._user_scenario_populate_jobs[SID] = {"status": "running", "started_at": now, "heartbeat": now}

    def _release():
        time.sleep(0.05)
        SC._user_scenario_populate_jobs[SID] = {"status": "done", "started_at": now, "heartbeat": time.time()}
    t = threading.Thread(target=_release)
    t.start()
    P._run_user_scenario_full_pipeline(SID, "nothing matches this", {})
    t.join()
    # The search ended with no corpus: the pipeline then builds it itself, once.
    assert calls == ["populate"]
    (status,) = _row(scenario, "pipeline_status")
    assert status == "done"


def test_the_ingest_stage_claims_the_search_slot(scenario, monkeypatch):
    seen: list = []

    def _populate(*a, **k):
        seen.append(dict(SC._user_scenario_populate_jobs.get(SID) or {}))
        return 0
    monkeypatch.setattr(P, "_run_user_scenario_populate", _populate)
    P._run_user_scenario_full_pipeline(SID, "nothing matches this", {})
    assert seen and seen[0].get("status") == "running" and seen[0].get("by") == "pipeline"
    assert SC._user_scenario_populate_jobs[SID]["status"] != "running"


# ── A1-18: a corpus built but unranked is built ──────────────────────────────

def test_a_built_but_unranked_corpus_is_not_federated_again():
    assert P._corpus_already_built({"populate_status": "unranked", "n": 5}) is True
    assert P._corpus_already_built({"populate_status": "done", "n": 5}) is True
    assert P._corpus_already_built({"populate_status": "done", "n": 0}) is False
    assert P._corpus_already_built({"populate_status": "error", "n": 5}) is False
    assert P._corpus_already_built(None) is False


# ── A1-19: the job is updated, and done is written last ──────────────────────

def test_the_final_state_keeps_what_the_job_knew_and_writes_done_last():
    order: list = []

    class _Job(dict):
        def __setitem__(self, k, v):
            order.append(k)
            super().__setitem__(k, v)
    job = _Job(overall_status="running", started_at=1.0, steps={})
    P._end_pipeline_job(job, "done", message="Pipeline terminé.", counts={"consistent": True})
    assert job["started_at"] == 1.0 and job["message"] == "Pipeline terminé."
    assert order[-1] == "overall_status" and job["overall_status"] == "done"


# ── A5-27 / A6-14: an interruption leaves a mark the panels can read ─────────

def test_the_extraction_marks_its_start_and_its_end(scenario, monkeypatch):
    from api import extraction as E

    class _Probe:
        def __init__(self, *a, **k):
            self.reason = None

        def preflight(self, *_a, **_k):
            return False
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(E, "ProviderWatch", _Probe)
    monkeypatch.setattr(E, "_extract_scenario", lambda *a, **k: {"total": 0, "done": 0, "failed": 0})
    monkeypatch.setattr(threading, "Thread", _SyncThread)
    E._jobs.pop(SID, None)
    assert E.start_extraction(SID)["status"] == "started"
    with scenario.cursor() as cur:
        cur.execute("SELECT extraction_started_at, extraction_finished_at FROM scenario_settings WHERE scenario_id = %s", (SID,))
        started, finished = cur.fetchone()
    assert started is not None and finished is not None and finished >= started
    monkeypatch.setattr(E, "_relevant_rows", lambda sid: [])
    assert E.extraction_status(SID)["interrupted"] is False
    # A restart: the thread is gone with its job, the end was never written.
    with scenario.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET extraction_finished_at = NULL WHERE scenario_id = %s", (SID,))
    E._jobs.pop(SID, None)
    assert E.extraction_status(SID)["interrupted"] is True


def test_a_training_opens_its_run_at_running_and_a_restart_marks_it_interrupted(scenario):
    from api import model_training as MT
    run_id = MT._open_model_run(SID, None)
    with scenario.cursor() as cur:
        cur.execute("SELECT status, is_active FROM scenario_model_run WHERE id = %s", (run_id,))
        assert cur.fetchone() == ("running", False)
    try:
        assert SB._mark_interrupted_runs() >= 1
        with scenario.cursor() as cur:
            cur.execute("SELECT status FROM scenario_model_run WHERE id = %s", (run_id,))
            assert cur.fetchone()[0] == "interrupted"
        MT._MODEL_TRAIN_JOBS.pop(SID, None)
        assert MT.get_model_train_status(SID)["status"] == "interrupted"
    finally:
        with scenario.cursor() as cur:
            cur.execute("DELETE FROM scenario_model_run WHERE scenario_id = %s", (SID,))
