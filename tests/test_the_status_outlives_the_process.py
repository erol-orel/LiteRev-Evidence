"""The status of a search and of a pipeline outlives the process that ran them (WP-38, A1-18).

The two status routes served the job the process held in memory, and `not_started` without
one: after a restart (every merge to main restarts the API), and once `prune_finished_jobs`
forgot a finished record, a scenario whose pipeline had finished read as never run, and its
search as never launched. Every run writes its state on the scenario's row as it goes, so
without a job the routes now answer from those columns, and say so (`from_database`).

Each test clears the in-memory registries, as a restart does, and reads the status.
"""
import pytest

pytest.importorskip("fastapi")

from api import scenarios as SC
from api import schema_boot as SB

SID = "usr-wp38-status"


def _forget_jobs():
    with SC._pipeline_jobs_lock:
        SC._user_scenario_pipeline_jobs.pop(SID, None)
    with SC._populate_jobs_lock:
        SC._user_scenario_populate_jobs.pop(SID, None)


@pytest.fixture()
def scenario(db_conn, monkeypatch):
    monkeypatch.delenv("RELAUNCH_NEW_SCENARIO_HOURS", raising=False)
    SC._ensure_pipeline_done_at()
    SC._ensure_budget_resumes_alone()
    _forget_jobs()
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_lang, article_count) "
                    "VALUES (%s, 'status', 'avian influenza', 'boolean', '{}', 'en', 42)", (SID,))
    yield db_conn
    _forget_jobs()


def _set(conn, sql, *args):
    with conn.cursor() as cur:
        cur.execute(f"UPDATE user_scenarios SET {sql} WHERE id = %s", (*args, SID))


def test_a_finished_pipeline_reads_done_once_its_job_is_gone(scenario, client):
    _set(scenario, "pipeline_status = 'done', pipeline_step = 'done', pipeline_progress = 100, "
                   "pipeline_done_at = NOW(), pipeline_started_at = NOW() - interval '1 hour'")
    _forget_jobs()
    body = client.get(f"/user-scenarios/{SID}/pipeline/status").json()
    assert body["overall_status"] == "done", body
    assert body["current_step"] == "done" and body["progress"] == 100
    assert body["from_database"] is True and body["steps"] == {}
    assert body["pipeline_done_at"] and body["pipeline_started_at"]
    assert "interrupted" not in body and "waiting_budget" not in body


def test_a_finished_search_reads_done_with_its_figures(scenario, client):
    _set(scenario, "populate_status = 'done', "
                   "prisma_identification = CAST('{\"records_identified\": 7, \"search_mode\": \"exhaustive\"}' AS jsonb)")
    _forget_jobs()
    body = client.get(f"/user-scenarios/{SID}/populate/status").json()
    assert body["status"] == "done" and body["phase"] == "done", body
    assert body["corpus_total"] == 42
    assert body["prisma_identification"]["records_identified"] == 7
    assert body["search_mode"] == "exhaustive" and body["exclude_preprints"] is False
    assert body["from_database"] is True
    # Nothing the row cannot tell: no cross-encoder status, no per-source counters.
    assert "rerank_status" not in body and "sources" not in body


def test_an_unranked_search_stays_unranked(scenario):
    _set(scenario, "populate_status = 'unranked'")
    _forget_jobs()
    assert SC.get_user_scenario_populate_status(SID)["status"] == "unranked"


def test_a_search_cut_by_a_restart_says_so_after_its_job_is_forgotten(scenario, monkeypatch):
    """The startup marks an existing scenario's search alone interrupted and leaves a job saying
    so; once that job is forgotten (`prune_finished_jobs`), the row still says it."""
    monkeypatch.setattr(SB, "_start_pipeline_thread", lambda *a, **k: pytest.fail("no pipeline was cut"))
    monkeypatch.setattr(SB, "_start_populate_job", lambda *a, **k: pytest.fail("not a new scenario"))
    monkeypatch.setenv("RESUME_ON_STARTUP", "1")
    _set(scenario, "created_at = NOW() - interval '10 days', pipeline_done_at = NOW() - interval '9 days', "
                   "pipeline_status = 'done', pipeline_step = 'done', populate_status = 'running'")
    SB._relaunch_orphans(only=SID)
    in_memory = SC.get_user_scenario_populate_status(SID)
    _forget_jobs()
    search = SC.get_user_scenario_populate_status(SID)
    assert search["status"] == "error" and search["interrupted"] is True
    assert search["error"] == in_memory["error"] == SB.interrupted_message("en")
    assert SC.get_user_scenario_pipeline_status(SID)["overall_status"] == "done", "its pipeline untouched"


def test_a_pipeline_the_start_does_not_resume_says_so_after_its_job_is_forgotten(scenario, monkeypatch):
    """With RESUME_ON_STARTUP=0 (the tests, the smoke test, the demo video) a cut pipeline is
    not resumed (tests/test_a_cut_pipeline_resumes_where_it_stopped.py): it is marked
    interrupted, and the row says so once the job is forgotten."""
    monkeypatch.setattr(SB, "_start_pipeline_thread", lambda *a, **k: pytest.fail("resumed with the flag off"))
    monkeypatch.setenv("RESUME_ON_STARTUP", "0")
    _set(scenario, "created_at = NOW() - interval '10 days', pipeline_done_at = NOW() - interval '9 days', "
                   "pipeline_status = 'running', pipeline_step = 'pico'")
    SB._relaunch_orphans(only=SID)
    in_memory = SC.get_user_scenario_pipeline_status(SID)
    _forget_jobs()
    pipeline = SC.get_user_scenario_pipeline_status(SID)
    assert pipeline["overall_status"] == "error" and pipeline["interrupted"] is True
    assert pipeline["current_step"] == SB.INTERRUPTED_STEP
    assert pipeline["message"] == in_memory["message"] == SB.interrupted_message("en")


def test_a_pipeline_that_waits_for_the_budget_says_what_it_waits_for(scenario):
    _set(scenario, "pipeline_status = 'done', pipeline_step = 'done', pipeline_budget_paused_at = NOW(), "
                   "pipeline_budget_paused_by = 'brake', pipeline_budget_resumes_alone = TRUE")
    _forget_jobs()
    body = SC.get_user_scenario_pipeline_status(SID)
    assert body["overall_status"] == "done"
    assert (body["waiting_budget"], body["waiting_for"]) == ("auto", "brake")
    _set(scenario, "pipeline_budget_paused_by = NULL, pipeline_budget_resumes_alone = FALSE")
    body = SC.get_user_scenario_pipeline_status(SID)
    assert (body["waiting_budget"], body["waiting_for"]) == ("manual", "ceiling")


def test_a_failed_pipeline_reads_error(scenario):
    _set(scenario, "pipeline_status = 'failed', pipeline_step = 'metadata'")
    _forget_jobs()
    body = SC.get_user_scenario_pipeline_status(SID)
    assert body["overall_status"] == "error" and body["current_step"] == "metadata"
    assert "interrupted" not in body


def test_a_scenario_that_never_ran_still_reads_not_started(scenario):
    _forget_jobs()
    assert SC.get_user_scenario_pipeline_status(SID)["overall_status"] == "not_started"
    assert SC.get_user_scenario_populate_status(SID)["status"] == "not_started"


def test_a_job_in_memory_is_served_as_it_is(scenario):
    """The row only stands in for a job that is gone: a live job keeps its detail."""
    _set(scenario, "pipeline_status = 'done', populate_status = 'done'")
    with SC._pipeline_jobs_lock:
        SC._user_scenario_pipeline_jobs[SID] = {"overall_status": "running", "current_step": "pico",
                                                "steps": {"pico": {"status": "running"}}}
    with SC._populate_jobs_lock:
        SC._user_scenario_populate_jobs[SID] = {"status": "running", "phase": "federation"}
    pipeline = SC.get_user_scenario_pipeline_status(SID)
    assert pipeline["overall_status"] == "running" and "from_database" not in pipeline
    assert pipeline["steps"] == {"pico": {"status": "running"}}
    search = SC.get_user_scenario_populate_status(SID)
    assert search["status"] == "running" and search["phase"] == "federation"
    assert "from_database" not in search


def test_the_row_is_read_only_without_a_job(scenario, monkeypatch):
    """The fallback costs nothing while a job is held: the row is not read."""
    read = []
    real = SC._stored_run_state
    monkeypatch.setattr(SC, "_stored_run_state", lambda sid: read.append(sid) or real(sid))
    with SC._pipeline_jobs_lock:
        SC._user_scenario_pipeline_jobs[SID] = {"overall_status": "done", "steps": {}}
    SC.get_user_scenario_pipeline_status(SID)
    assert read == []
    _forget_jobs()
    SC.get_user_scenario_pipeline_status(SID)
    assert read == [SID]
