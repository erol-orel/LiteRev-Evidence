"""A restart resumes every pipeline it cut and relaunches the searches of NEW scenarios only, and a
pipeline the daily cost ceiling stopped resumes the next day, for a new scenario only.

The owner's decision of 29 October 2026: "do not relaunch existing scenario pipelines unless they
are new scenarios". Every merge deploys and restarts the API, and the startup relaunched every
pipeline and search still marked running, in full: on a day of deploys, paid passes over
scenarios nobody was looking at.

Since 2 December 2026 a pipeline a restart cut RESUMES, whatever its scenario's age, from the
first step its pass left unfinished, paying only what was left of the work someone asked for
(tests/test_a_cut_pipeline_resumes_where_it_stopped.py). The rule of the new scenario stays for
the searches and for the ceiling: a NEW scenario has never finished a full pipeline
(`pipeline_done_at` empty) and was created less than RELAUNCH_NEW_SCENARIO_HOURS (48) hours ago;
the age bound keeps a scenario stuck since September from counting as new forever. An existing
one's search alone is left interrupted: it leaves GET /activity, its card says so, and it is
relaunched from the scenario.
"""
import inspect
import threading
import time
from datetime import timedelta

import pytest

pytest.importorskip("fastapi")

import llm_usage
from api import core as C
from api import pipeline as P
from api import scenarios as SC
from api import schema_boot as SB

NEW, OLD = "usr-cost-new", "usr-cost-old"
BACKFILL = ("usr-cost-bf-done", "usr-cost-bf-art", "usr-cost-bf-none", "usr-cost-bf-failed",
            "usr-cost-bf-young", "usr-cost-bf-young-done", "usr-cost-bf-young-rerun")
ALL = (NEW, OLD) + BACKFILL


class _NoThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self.target = target

    def start(self):
        pass


def _ensure_tables(cur):
    SC._ensure_pipeline_done_at()


def _forget(cur):
    from api import extraction as EX
    for sid in ALL:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        SC._user_scenario_pipeline_jobs.pop(sid, None)
        SC._user_scenario_populate_jobs.pop(sid, None)
        with EX._jobs_lock:
            EX._jobs.pop(sid, None)


@pytest.fixture()
def scenarios(db_conn, monkeypatch):
    """NEW: created now, never finished a pipeline. OLD: created ten days ago, finished nine days
    ago. Both in English, so the messages can be read."""
    monkeypatch.delenv("RELAUNCH_NEW_SCENARIO_HOURS", raising=False)
    monkeypatch.setenv("RESUME_ON_STARTUP", "1")
    with db_conn.cursor() as cur:
        _ensure_tables(cur)
        _forget(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_lang) "
                    "VALUES (%s, 'new', 'avian influenza', 'boolean', '{}', 'en')", (NEW,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_lang, created_at, "
                    "pipeline_done_at) VALUES (%s, 'old', 'avian influenza', 'boolean', '{}', 'en', "
                    "NOW() - interval '10 days', NOW() - interval '9 days')", (OLD,))
    with llm_usage._cost_lock:
        llm_usage._ceiling_refusals.update(day=None)
    yield db_conn
    with db_conn.cursor() as cur:
        _forget(cur)
    with llm_usage._cost_lock:
        llm_usage._ceiling_refusals.update(day=None)


def _set(conn, sid, sql, *args):
    with conn.cursor() as cur:
        cur.execute(f"UPDATE user_scenarios SET {sql} WHERE id = %s", (*args, sid))


def _row(conn, sid, cols):
    with conn.cursor() as cur:
        cur.execute(f"SELECT {cols} FROM user_scenarios WHERE id = %s", (sid,))
        return cur.fetchone()


@pytest.fixture()
def launches(monkeypatch):
    started: list = []
    monkeypatch.setattr(SB, "_start_pipeline_thread", lambda *a, **k: started.append(("pipeline", a[0])))
    monkeypatch.setattr(SB, "_start_populate_job", lambda *a, **k: started.append(("search", a[0])))
    return started


def _listed(sid):
    return next(s for s in SC.list_user_scenarios() if s["id"] == sid)


# ── B: at startup, an existing scenario's pipeline resumes, its search alone does not ─

def test_an_existing_scenarios_cut_pipeline_resumes_from_its_step_and_says_so(scenarios, launches, caplog):
    _set(scenarios, OLD, "pipeline_status = 'running', pipeline_step = 'pico'")
    with caplog.at_level("WARNING"):
        SB._relaunch_orphans(only=OLD)
    assert launches == [("pipeline", OLD)]
    status, restarts = _row(scenarios, OLD, "pipeline_status, COALESCE(pipeline_restarts, 0)")
    assert (status, restarts) == ("running", 1), "no mark of the shutdown: counted as a process that died"
    assert any(i["scenario_id"] == OLD for i in SC.get_activity()["running"]), "it stays in /activity"
    job = SC.get_user_scenario_pipeline_status(OLD)
    assert job["overall_status"] == "starting" and not job.get("interrupted")
    assert job["resumed_from"] == "pico" and job["resume_why"] == "crash"
    assert _listed(OLD)["pipeline_interrupted"] is False
    assert any(OLD in r.getMessage() and "scénario existant" in r.getMessage() and "reprise" in r.getMessage()
               for r in caplog.records), "one log line per decision"


def test_an_existing_scenarios_search_cut_under_its_pipeline_is_run_again_by_it(scenarios, launches):
    """The pipeline was at its first step, the search: it resumes there and runs the search
    again (its first step reads the corpus as not built), so the search is not marked."""
    _set(scenarios, OLD, "pipeline_status = 'running', populate_status = 'running'")
    SB._relaunch_orphans(only=OLD)
    assert launches == [("pipeline", OLD)], "the pipeline, which runs the search again"
    assert _row(scenarios, OLD, "pipeline_status, populate_status, populate_interrupted_at") == (
        "running", "error", None)
    assert SC._user_scenario_pipeline_jobs[OLD]["resumed_from"] == "ingest"


def test_an_interrupted_search_keeps_the_pipelines_step_and_its_mark_goes_with_the_next_search(
        scenarios, launches, monkeypatch):
    """The search alone was cut: the pipeline had finished. The mark of the search wrote
    `pipeline_step`, so the finished pipeline's step was lost, and once the search was run again
    and finished with no pipeline after it (AUTO_PIPELINE_AFTER_SEARCH=0, or a corpus that does
    not start one), nothing rewrote the step: the card still said "interrupted"."""
    _set(scenarios, OLD, "pipeline_status = 'done', pipeline_step = 'done', populate_status = 'running'")
    SB._relaunch_orphans(only=OLD)
    assert launches == []
    status, step, populate, mark = _row(scenarios, OLD, "pipeline_status, pipeline_step, populate_status, "
                                                         "populate_interrupted_at")
    assert (status, step, populate) == ("done", "done", "error"), "the pipeline's own state is kept"
    assert mark is not None
    assert _listed(OLD)["pipeline_interrupted"] is True, "the card says the search was cut"
    assert SC.get_user_scenario_populate_status(OLD)["interrupted"] is True
    # The search is run again from the search page, and finishes: no pipeline follows it.
    monkeypatch.setattr(threading, "Thread", _NoThread)
    assert SC._launch_populate_job(OLD, "avian influenza", {}, 10, lang="en") == "started"
    assert _row(scenarios, OLD, "populate_interrupted_at")[0] is None
    _set(scenarios, OLD, "populate_status = 'done'")
    assert _listed(OLD)["pipeline_interrupted"] is False
    assert _row(scenarios, OLD, "pipeline_step")[0] == "done"
    # "Rebuild everything" runs the search again too: it clears the mark as well.
    _set(scenarios, OLD, "populate_interrupted_at = NOW(), populate_status = 'error'")
    assert _listed(OLD)["pipeline_interrupted"] is True
    assert SC._launch_full_pipeline(OLD, lang="en") == "started"
    assert _row(scenarios, OLD, "populate_interrupted_at")[0] is None


def test_a_search_cut_while_its_pipeline_was_past_its_own_search_is_interrupted_alone(scenarios, launches):
    """A search run again from the search page while the pipeline was at its PICO: the pipeline
    resumes at its PICO, and the search alone is marked interrupted, as any search of an
    existing scenario."""
    _set(scenarios, OLD, "pipeline_status = 'running', pipeline_step = 'pico', populate_status = 'running'")
    SB._relaunch_orphans(only=OLD)
    assert launches == [("pipeline", OLD)]
    status, populate, mark = _row(scenarios, OLD, "pipeline_status, populate_status, populate_interrupted_at")
    assert (status, populate) == ("running", "error") and mark is not None
    assert SC.get_user_scenario_populate_status(OLD)["interrupted"] is True


def test_a_new_scenarios_interrupted_pipeline_and_search_are_relaunched(scenarios, launches, caplog):
    _set(scenarios, NEW, "pipeline_status = 'running'")
    with caplog.at_level("WARNING"):
        SB._relaunch_orphans(only=NEW)
    assert launches == [("pipeline", NEW)]
    assert _row(scenarios, NEW, "pipeline_status, pipeline_restarts") == ("running", 1)
    assert any(NEW in r.getMessage() and "scénario neuf" in r.getMessage() for r in caplog.records)
    launches.clear()
    _set(scenarios, NEW, "pipeline_status = 'done', populate_status = 'running'")
    SB._relaunch_orphans(only=NEW)
    assert launches == [("search", NEW)]


def test_a_new_scenarios_search_cut_under_its_pipeline_is_run_again_by_the_pipeline(scenarios, launches):
    """Both cut: the search was relaunched alone and the pipeline left `running`, counting on the
    search to chain one. A search that ended unranked or failed chained none, and the card read
    a pipeline running with no thread behind it until the next deploy. The pipeline resumes."""
    _set(scenarios, NEW, "pipeline_status = 'running', populate_status = 'running'")
    SB._relaunch_orphans(only=NEW)
    assert launches == [("pipeline", NEW)], "the pipeline, which runs the search again"
    assert _row(scenarios, NEW, "pipeline_status, populate_status") == ("running", "error")
    assert SC._user_scenario_pipeline_jobs[NEW]["resumed_from"] == "ingest"
    launches.clear()
    # Past its search: the pipeline resumes there, the search alone reads interrupted.
    SC._user_scenario_pipeline_jobs.pop(NEW, None)
    _set(scenarios, NEW, "pipeline_status = 'running', pipeline_step = 'pico', populate_status = 'running'")
    SB._relaunch_orphans(only=NEW)
    assert launches == [("pipeline", NEW)]
    assert _row(scenarios, NEW, "populate_status")[0] == "error"
    assert _row(scenarios, NEW, "populate_interrupted_at")[0] is not None


def test_a_new_scenario_is_young_and_has_never_finished_a_pipeline(scenarios, launches, monkeypatch):
    # A pipeline resumes whatever its scenario's age: three days old and never finished.
    _set(scenarios, NEW, "pipeline_status = 'running', created_at = NOW() - interval '3 days'")
    SB._relaunch_orphans(only=NEW)
    assert launches == [("pipeline", NEW)]
    # A search alone of that scenario is an existing one's: left interrupted.
    launches.clear()
    _set(scenarios, NEW, "pipeline_status = 'done', populate_status = 'running'")
    SB._relaunch_orphans(only=NEW)
    assert launches == [] and _row(scenarios, NEW, "populate_status")[0] == "error"
    # The bound is a setting.
    monkeypatch.setenv("RELAUNCH_NEW_SCENARIO_HOURS", "100")
    _set(scenarios, NEW, "populate_status = 'running'")
    SB._relaunch_orphans(only=NEW)
    assert launches == [("search", NEW)]
    # Created an hour ago but already through a full pipeline: existing.
    launches.clear()
    monkeypatch.delenv("RELAUNCH_NEW_SCENARIO_HOURS")
    _set(scenarios, NEW, "populate_status = 'running', created_at = NOW() - interval '1 hour', "
                         "pipeline_done_at = NOW()")
    SB._relaunch_orphans(only=NEW)
    assert launches == []
    assert SB.relaunch_new_scenario_hours() == 48
    monkeypatch.setenv("RELAUNCH_NEW_SCENARIO_HOURS", "forever")
    assert SB.relaunch_new_scenario_hours() == 48


# ── pipeline_done_at: written by a pipeline that finishes, backfilled once ───

def test_the_backfill_runs_once_from_the_status_or_an_artefact(scenarios, launches, scratch_schema):
    done, art, none, failed, young, young_done, young_rerun = BACKFILL
    # The scenarios as they were before the column: copies, in a schema of the test's own.
    scenarios = scratch_schema("user_scenarios", "scenario_settings")
    with scenarios.cursor() as cur:
        cur.execute("ALTER TABLE user_scenarios DROP COLUMN pipeline_done_at")
        for sid, status in ((done, "done"), (art, None), (none, None), (failed, "failed")):
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_status, updated_at, "
                        "created_at) VALUES (%s, 'bf', 'q', 'boolean', '{}', %s, TIMESTAMP '2026-09-01 10:00', "
                        "TIMESTAMP '2026-08-01 10:00')", (sid, status))
        # Created an hour ago: its search wrote the clustering, its pipeline runs. Not proof of a
        # finished pipeline: it stays new, and the restart of this very deploy relaunches it.
        # Its 'done' twin did finish one.
        for sid, status in ((young, "running"), (young_done, "done")):
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_status, created_at) "
                        "VALUES (%s, 'bf', 'q', 'boolean', '{}', %s, LOCALTIMESTAMP - interval '1 hour')",
                        (sid, status))
            cur.execute("INSERT INTO scenario_settings (scenario_id, clustering_json) VALUES (%s, '{}'::jsonb)",
                        (sid,))
        # Created 20 hours ago; its first pipeline finished and wrote the LLM brief, and
        # "Rebuild everything" runs again at the deploy. Only a paid run writes that brief: it
        # finished a full pipeline, whatever its age, and is not relaunched as new.
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_status, created_at) "
                    "VALUES (%s, 'bf', 'q', 'boolean', '{}', 'running', LOCALTIMESTAMP - interval '20 hours')",
                    (young_rerun,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, clustering_json, evidence_brief_llm_json) "
                    "VALUES (%s, '{}'::jsonb, '{}'::jsonb)", (young_rerun,))
        cur.execute("UPDATE user_scenarios SET updated_at = NULL WHERE id = %s", (art,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, clustering_json) VALUES (%s, '{}'::jsonb)", (art,))
        cur.execute("INSERT INTO scenario_settings (scenario_id) VALUES (%s)", (none,))
    assert SC._ensure_pipeline_done_at() == "backfilled"
    with scenarios.cursor() as cur:
        cur.execute("SELECT id, pipeline_done_at FROM user_scenarios WHERE id = ANY(%s)", (list(BACKFILL),))
        got = dict(cur.fetchall())
    assert str(got[done]) == "2026-09-01 10:00:00", "its updated_at"
    assert got[art] is not None, "an artefact without updated_at: now"
    assert got[none] is None and got[failed] is None
    assert got[young] is None, "a young scenario's artefact is the search's, not a finished pipeline"
    assert got[young_done] is not None, "a young scenario's 'done' status is"
    assert got[young_rerun] is not None, "an artefact only a paid run writes is, at any age"
    assert SB.scenario_is_new(young) is True
    assert SB.scenario_is_new(young_rerun) is False
    # Its cut pipeline resumes all the same: since 2 December 2026 a pipeline resumes whatever
    # its scenario's age, paying only what was left (the age still decides a search, the ceiling).
    SB._relaunch_orphans(only=young_rerun)
    assert launches == [("pipeline", young_rerun)]
    # Once: a later 'done' (a budget-paused pipeline, say) is not taken for a finished one.
    _set(scenarios, none, "pipeline_status = 'done'")
    assert SC._ensure_pipeline_done_at() == "present"
    assert _row(scenarios, none, "pipeline_done_at")[0] is None


def test_a_pipeline_that_finishes_is_done_and_one_refused_by_the_ceiling_is_not(scenarios):
    P._persist_pipeline_end(NEW, "done", step="done", progress=100)
    done_at, paused_at = _row(scenarios, NEW, "pipeline_done_at, pipeline_budget_paused_at")
    assert done_at is not None and paused_at is None
    assert SB.scenario_is_new(NEW) is False
    _set(scenarios, NEW, "pipeline_done_at = NULL")
    P._persist_pipeline_end(NEW, "done", step="done", progress=100, budget_paused_at=time.time())
    done_at, paused_at = _row(scenarios, NEW, "pipeline_done_at, pipeline_budget_paused_at")
    assert done_at is None and paused_at is not None
    assert SB.scenario_is_new(NEW) is True
    assert _listed(NEW)["pipeline_budget_resume"] == "auto"


# ── A: a pipeline whose paid steps the ceiling refused waits for the budget ──

def _stub_the_pipeline(monkeypatch, refuse: bool):
    """The steps after the corpus, quiet: no key, so the paid steps skip; the knowledge-graph
    step stands for any paid step, and is refused by the ceiling when `refuse`."""
    from api import actions, evidence, knowledge_graph, seir, variables

    def _kg(sid, **_k):
        if refuse:
            llm_usage.check_allowed("concepts")
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "10")
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.5 if refuse else 0.0)
    monkeypatch.setattr(P, "_precompute_user_kg", _kg)
    monkeypatch.setattr(P, "_clustering_docs", lambda *a, **k: ([], 0))
    monkeypatch.setattr(knowledge_graph, "_precompute_concept_graph", lambda *a, **k: {})
    monkeypatch.setattr(evidence, "_build_evidence_brief", lambda *a, **k: {})
    monkeypatch.setattr(evidence, "store_evidence_brief", lambda *a, **k: None)
    monkeypatch.setattr(evidence, "_generate_evidence_brief_llm", lambda *a, **k: None)
    monkeypatch.setattr(variables, "_generate_variables_from_pico", lambda *a, **k: None)
    monkeypatch.setattr(seir, "_precompute_seir_projection", lambda *a, **k: None)
    monkeypatch.setattr(actions, "_generate_recommended_actions", lambda *a, **k: None)


def _a_corpus(conn, sid):
    with conn.cursor() as cur:
        # Every column the real schema holds NOT NULL (title, source): on a database that
        # applied schema.sql, an insert of the id alone failed before the test began.
        cur.execute("INSERT INTO literature_document (id, title, source, project_context) "
                    "VALUES (987001, 'ceiling test', 'test', 'literev') ON CONFLICT DO NOTHING")
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, 987001) "
                    "ON CONFLICT DO NOTHING", (sid,))
    _set(conn, sid, "populate_status = 'done'")


def test_a_pipeline_refused_by_the_ceiling_waits_for_the_budget(scenarios, monkeypatch):
    _a_corpus(scenarios, NEW)
    _stub_the_pipeline(monkeypatch, refuse=True)
    P._run_user_scenario_full_pipeline(NEW, "avian influenza", {}, lang="en")
    status, done_at, paused_at = _row(scenarios, NEW, "pipeline_status, pipeline_done_at, pipeline_budget_paused_at")
    assert status == "done" and done_at is None and paused_at is not None
    job = SC._user_scenario_pipeline_jobs[NEW]
    assert job["overall_status"] == "done" and job["waiting_budget"] == "auto"
    assert "plafond quotidien" in job["message"]
    assert job["steps"]["knowledge_graph"]["status"] == "error"
    assert llm_usage.COST_CEILING_MARKER in job["steps"]["knowledge_graph"]["error"], "the step says why"
    assert all(i["scenario_id"] != NEW for i in SC.get_activity()["running"])
    assert _listed(NEW)["pipeline_budget_resume"] == "auto"


def test_a_pipeline_the_ceiling_did_not_touch_has_finished(scenarios, monkeypatch):
    _a_corpus(scenarios, NEW)
    _stub_the_pipeline(monkeypatch, refuse=False)
    P._run_user_scenario_full_pipeline(NEW, "avian influenza", {}, lang="en")
    done_at, paused_at = _row(scenarios, NEW, "pipeline_done_at, pipeline_budget_paused_at")
    assert done_at is not None and paused_at is None
    assert "waiting_budget" not in SC._user_scenario_pipeline_jobs[NEW]


def test_a_refusal_of_someone_elses_call_after_the_last_paid_step_does_not_pause_the_run(scenarios, monkeypatch):
    """The run's last paid call takes the day over ten dollars and goes through; a second
    later the background worker is refused, and the application pauses. That run has finished:
    the ceiling refused nothing of its own."""
    from api import actions
    _a_corpus(scenarios, NEW)
    # The actions are the run's last paid step only once the relevance threshold is chosen:
    # while it is not, the pipeline leaves the three generators waiting (WP-08), and this
    # step would never be reached.
    with scenarios.cursor() as cur:
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at,"
                    " updated_at) VALUES (%s, 0.45, NOW(), NOW()) ON CONFLICT (scenario_id) DO UPDATE"
                    " SET similarity_threshold = 0.45, similarity_threshold_set_at = NOW()", (NEW,))
    _stub_the_pipeline(monkeypatch, refuse=False)
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.5)
    reached: list = []

    def _background_refused():
        try:
            llm_usage.check_allowed("bg_pico")
        except llm_usage.LLMCallBlocked as exc:
            C._pause_after_llm_error(exc)

    def _last_paid_step(*a, **k):
        reached.append(True)
        t = threading.Thread(target=_background_refused)
        t.start()
        t.join()
    monkeypatch.setattr(actions, "_generate_recommended_actions", _last_paid_step)
    try:
        P._run_user_scenario_full_pipeline(NEW, "avian influenza", {}, lang="en")
        assert reached, "the actions step was not reached"
        assert llm_usage.COST_CEILING_MARKER in (C._openai_pause_reason() or ""), "the background was refused"
    finally:
        C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    done_at, paused_at = _row(scenarios, NEW, "pipeline_done_at, pipeline_budget_paused_at")
    assert done_at is not None and paused_at is None
    assert "waiting_budget" not in SC._user_scenario_pipeline_jobs[NEW]
    assert llm_usage.current_ceiling_scope() is None, "the run's scope closes with it"


def test_a_refusal_in_a_worker_of_this_run_pauses_it(scenarios, monkeypatch):
    """A pass creates its client in the run's thread, then hands it to a pool of workers, and
    swallows what they are refused: the run still hears the ceiling."""
    from concurrent.futures import ThreadPoolExecutor
    import types
    _a_corpus(scenarios, NEW)
    _stub_the_pipeline(monkeypatch, refuse=False)
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.5)
    sent = []

    def _concept_pass(sid, **_k):
        create = lambda **kw: sent.append(kw)
        client = llm_usage.instrument(types.SimpleNamespace(
            chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)),
            embeddings=types.SimpleNamespace(create=create)), "concepts")

        def _work(_):
            try:
                client.chat.completions.create(model="gpt-5.6-luna", messages=[])
            except llm_usage.LLMCallBlocked:
                return "transient"
        with ThreadPoolExecutor(max_workers=2) as ex:
            list(ex.map(_work, range(2)))
    monkeypatch.setattr(P, "_precompute_user_kg", _concept_pass)
    P._run_user_scenario_full_pipeline(NEW, "avian influenza", {}, lang="en")
    assert sent == []
    done_at, paused_at = _row(scenarios, NEW, "pipeline_done_at, pipeline_budget_paused_at")
    assert done_at is None and paused_at is not None
    assert SC._user_scenario_pipeline_jobs[NEW]["waiting_budget"] == "auto"


def test_a_step_that_reports_the_ceiling_is_this_runs_refusal():
    """The structured extraction runs in its own thread, with its own client: its step carries
    the reason its job stopped on."""
    reason = "calls refused: daily OpenAI budget reached ($10.10 of $10.00 today); calls resume at midnight"
    assert P._budget_refusal_of_this_run(None, {"steps": {"extraction": {"status": "done", "paused": reason}}})
    assert P._budget_refusal_of_this_run(None, {"steps": {"pico": {"status": "done", "paused": "4 failures in a row"},
                                                          "embed": {"status": "done", "stopped": None}}}) is None
    assert P._budget_refusal_of_this_run(None, None) is None
    with llm_usage.ceiling_scope() as scope:
        scope.note(reason)
    assert P._budget_refusal_of_this_run(scope, {}) == scope.refused_at


# ── The admin brake leaves a pipeline waiting, like the ceiling ─────────────
# The brake (OPENAI_PAUSED, from the admin panel) refused a running pipeline's paid steps and
# the pipeline went to its end: `pipeline_done_at` was written, the scenario stopped counting as
# new, and nothing relaunched it, neither the release of the brake nor a restart. Its scope now
# hears the brake as it hears the ceiling, and it waits for the brake to be released.

BRAKE_REASON = ("calls refused: OpenAI calls paused from the admin panel [extraction]; "
                "calls resume when the brake is released")


def _pull_the_brake(monkeypatch):
    """The brake on, as the server's file would set it (the panel's override is read through the
    same layer, `runtime_settings.value`); no override can hide it in this process."""
    import runtime_settings as RS
    monkeypatch.setattr(RS, "overrides", lambda: {})
    monkeypatch.setenv("OPENAI_PAUSED", "1")
    assert llm_usage.openai_paused() is True


def _release_the_brake(monkeypatch):
    """What the panel does on release: the brake off, and the pause it put on lifted."""
    monkeypatch.delenv("OPENAI_PAUSED")
    C.lift_openai_pause(llm_usage.is_admin_pause_reason)
    assert llm_usage.calls_allowed() is True


def test_the_brake_is_heard_by_the_scope_of_the_work_it_refused(monkeypatch):
    """A preflight, a check in the run's thread, and a client the run created and handed to a
    worker thread: each tells the run that the brake refused it, which said nothing before."""
    import types
    _pull_the_brake(monkeypatch)
    with llm_usage.ceiling_scope() as scope:
        watch = llm_usage.ProviderWatch()
        assert watch.preflight("extraction") and llm_usage.ADMIN_PAUSE_MARKER in watch.reason
    assert scope.refused_at is not None and llm_usage.hold_kind(scope.reason) == "brake"

    with llm_usage.ceiling_scope() as scope:
        with pytest.raises(llm_usage.LLMAdminPaused):
            llm_usage.check_allowed("brief")
    assert llm_usage.hold_kind(scope.reason) == "brake"

    sent: list = []
    with llm_usage.ceiling_scope() as scope:
        client = llm_usage.instrument(types.SimpleNamespace(
            chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=lambda **kw: sent.append(kw))),
            embeddings=types.SimpleNamespace(create=lambda **kw: sent.append(kw))), "concepts")

    def _worker():
        try:
            client.embeddings.create(model="text-embedding-3-small", input="x")
        except llm_usage.LLMCallBlocked:
            pass
    t = threading.Thread(target=_worker)
    t.start()
    t.join()
    assert sent == [] and llm_usage.hold_kind(scope.reason) == "brake"
    # A step that reports the brake, for work in another thread with its own client.
    held = P._hold_of_this_run(None, {"steps": {"extraction": {"status": "done", "paused": BRAKE_REASON}}})
    assert held is not None and held[1] == "brake"
    assert P._budget_refusal_of_this_run(None, {"steps": {"extraction": {"paused": BRAKE_REASON}}})
    assert llm_usage.is_hold_reason(BRAKE_REASON) and not llm_usage.is_cost_ceiling_reason(BRAKE_REASON)


def test_a_pipeline_the_brake_refused_waits_for_its_release_not_for_midnight(scenarios, relaunched, monkeypatch):
    """The owner pulls the brake for two minutes while a new scenario's pipeline runs: its paid
    steps are refused, it ends waiting (not done), its card says the brake, and it is relaunched
    as soon as the brake is released, the same day, once."""
    _a_corpus(scenarios, NEW)
    _stub_the_pipeline(monkeypatch, refuse=False)
    monkeypatch.setattr(P, "_precompute_user_kg", lambda sid, **_k: llm_usage.check_allowed("concepts"))
    _pull_the_brake(monkeypatch)
    P._run_user_scenario_full_pipeline(NEW, "avian influenza", {}, lang="en")
    status, done_at, paused_at, by = _row(
        scenarios, NEW, "pipeline_status, pipeline_done_at, pipeline_budget_paused_at, pipeline_budget_paused_by")
    assert status == "done" and done_at is None and paused_at is not None and by == "brake"
    assert SB.scenario_is_new(NEW) is True, "still new: a restart or the release relaunches it"
    job = SC._user_scenario_pipeline_jobs[NEW]
    assert job["waiting_budget"] == "auto" and job["waiting_for"] == "brake"
    assert "panneau d'administration" in job["message"] and "minuit" not in job["message"]
    assert llm_usage.ADMIN_PAUSE_MARKER in job["steps"]["knowledge_graph"]["error"]
    listed = _listed(NEW)
    assert listed["pipeline_budget_resume"] == "auto" and listed["pipeline_budget_paused_by"] == "brake"

    assert SB.relaunch_budget_paused_pipelines() == [] and relaunched == [], "not while the brake holds"
    _release_the_brake(monkeypatch)
    # The background worker's next cycle: the same day, no midnight needed.
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [NEW]
    assert relaunched == [(NEW, "en")]
    assert _row(scenarios, NEW, "pipeline_budget_paused_at, pipeline_budget_paused_by") == (None, None)
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [], "once"


def test_an_existing_scenario_the_brake_stopped_waits_for_the_user(scenarios, relaunched, monkeypatch):
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 0.0)
    _set(scenarios, OLD, "pipeline_status = 'done', pipeline_budget_paused_at = NOW(), "
                         "pipeline_budget_paused_by = 'brake'")
    assert SB.relaunch_budget_paused_pipelines(only=OLD) == [] and relaunched == []
    listed = _listed(OLD)
    assert listed["pipeline_budget_resume"] == "manual" and listed["pipeline_budget_paused_by"] == "brake"
    # The ceiling's mark keeps its own rule: today's pause waits for midnight.
    _set(scenarios, NEW, "pipeline_status = 'done', pipeline_budget_paused_at = NOW()")
    assert _listed(NEW)["pipeline_budget_paused_by"] == "ceiling"
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == []


# ── A: an extraction the pipeline left running settles the run when it ends ──

CEILING_REASON = ("calls refused: daily OpenAI budget reached ($10.04 of $10.00 today); "
                  "calls resume at midnight Geneva time")


@pytest.fixture()
def extraction_job(monkeypatch):
    """A real extraction job, started through `start_extraction`, whose work waits for the test
    to let it end, with the reason it stopped on (None: it went to the end)."""
    from api import extraction as EX
    gate, outcome = threading.Event(), {"paused": None}

    def _work(sid, *a, **k):
        assert gate.wait(10), "the test never let the extraction end"
        with EX._jobs_lock:
            EX._jobs[sid]["paused"] = outcome["paused"]
        return {"total": 0, "done": 0, "failed": 0}
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")                     # read, never used
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "10")
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 0.0)
    monkeypatch.setattr(EX, "_extract_scenario", _work)
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0                             # no pause left by another test

    def _end(sid, paused):
        outcome["paused"] = paused
        thread = next(t for t in threading.enumerate() if t.name == f"extraction-{sid}")
        gate.set()
        thread.join(10)
        assert not thread.is_alive()
    yield EX, _end
    gate.set()


def _the_pipeline_ends_with_its_extraction_running(conn, EX, sid):
    """What the end of `_run_user_scenario_full_pipeline` does when its extraction step is
    still running: the state "done", in the database and in memory, then the hand-over."""
    done_before = _row(conn, sid, "pipeline_done_at")[0]
    assert EX.start_extraction(sid)["status"] == "started"
    P._persist_pipeline_end(sid, "done", step="done", progress=100, extraction_left_running=True)
    SC._user_scenario_pipeline_jobs[sid] = {"overall_status": "done", "steps": {}}
    assert _row(conn, sid, "pipeline_status, pipeline_done_at, pipeline_budget_paused_at") \
        == ("done", done_before, None), "neither finished nor waiting yet: the extraction's end will say"
    return EX.when_extraction_ends(sid, lambda paused: P._close_pipeline_after_extraction(sid, paused))


def test_an_extraction_stopped_by_the_ceiling_after_the_pipeline_ended_waits_for_the_budget(
        scenarios, extraction_job, relaunched, monkeypatch):
    """The pipeline waits an hour for the extraction, then ends while it runs on. It wrote
    `pipeline_done_at` then: the ceiling stopped the extraction at 17:00, nothing marked the run,
    and the new scenario's extraction stayed partial until someone clicked it again."""
    EX, end = extraction_job
    assert _the_pipeline_ends_with_its_extraction_running(scenarios, EX, NEW) is True
    end(NEW, CEILING_REASON)
    done_at, paused_at = _row(scenarios, NEW, "pipeline_done_at, pipeline_budget_paused_at")
    assert done_at is None and paused_at is not None
    assert SB.scenario_is_new(NEW) is True
    assert _listed(NEW)["pipeline_budget_resume"] == "auto"
    assert SC._user_scenario_pipeline_jobs[NEW]["waiting_budget"] == "auto"
    # Relaunched once the Geneva day has turned, not before.
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == []
    _set(scenarios, NEW, "pipeline_budget_paused_at = %s", llm_usage.budget_day_start() - timedelta(hours=1))
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [NEW]
    assert relaunched == [(NEW, "en")]


def test_an_extraction_that_goes_to_the_end_finishes_the_pipeline(scenarios, extraction_job):
    EX, end = extraction_job
    _the_pipeline_ends_with_its_extraction_running(scenarios, EX, NEW)
    end(NEW, None)
    done_at, paused_at = _row(scenarios, NEW, "pipeline_done_at, pipeline_budget_paused_at")
    assert done_at is not None and paused_at is None
    assert SB.scenario_is_new(NEW) is False
    assert "waiting_budget" not in SC._user_scenario_pipeline_jobs[NEW]


def test_an_existing_scenarios_extraction_stopped_by_the_ceiling_waits_for_the_user(scenarios, extraction_job,
                                                                                   relaunched):
    EX, end = extraction_job
    _the_pipeline_ends_with_its_extraction_running(scenarios, EX, OLD)
    end(OLD, CEILING_REASON)
    assert _row(scenarios, OLD, "pipeline_budget_paused_at")[0] is not None
    assert _listed(OLD)["pipeline_budget_resume"] == "manual"
    _set(scenarios, OLD, "pipeline_budget_paused_at = %s", llm_usage.budget_day_start() - timedelta(hours=1))
    assert SB.relaunch_budget_paused_pipelines(only=OLD) == [] and relaunched == []


def test_an_extraction_stopped_by_the_brake_after_the_pipeline_ended_waits_for_its_release(
        scenarios, extraction_job, relaunched, monkeypatch):
    EX, end = extraction_job
    assert _the_pipeline_ends_with_its_extraction_running(scenarios, EX, NEW) is True
    end(NEW, BRAKE_REASON)
    done_at, paused_at, by = _row(scenarios, NEW, "pipeline_done_at, pipeline_budget_paused_at, "
                                                  "pipeline_budget_paused_by")
    assert done_at is None and paused_at is not None and by == "brake"
    job = SC._user_scenario_pipeline_jobs[NEW]
    assert job["waiting_budget"] == "auto" and job["waiting_for"] == "brake"
    # Released (calls allowed): relaunched the same day.
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [NEW] and relaunched == [(NEW, "en")]


def test_a_newer_pipeline_reads_the_extraction_itself(scenarios, extraction_job):
    """Relaunched while the extraction runs, the next pipeline waits for that same job and reads
    its end: the first one's hand-over writes nothing."""
    EX, end = extraction_job
    _the_pipeline_ends_with_its_extraction_running(scenarios, EX, NEW)
    _set(scenarios, NEW, "pipeline_status = 'running'")
    end(NEW, CEILING_REASON)
    assert _row(scenarios, NEW, "pipeline_done_at, pipeline_budget_paused_at") == (None, None)


def test_an_extraction_already_over_settles_the_run_at_once(scenarios, extraction_job):
    EX, end = extraction_job
    assert EX.start_extraction(NEW)["status"] == "started"
    end(NEW, CEILING_REASON)
    P._persist_pipeline_end(NEW, "done", step="done", progress=100, extraction_left_running=True)
    assert EX.when_extraction_ends(NEW, lambda paused: P._close_pipeline_after_extraction(NEW, paused)) is False
    assert _row(scenarios, NEW, "pipeline_budget_paused_at")[0] is not None


def test_a_restart_while_the_extraction_runs_does_not_lose_the_pipelines_end(scenarios, extraction_job):
    """The pass ends with its extraction running, then a deploy restarts the API: the hook in memory
    is gone, the extraction resumes from its request. Its end used to write nothing, so the
    scenario never got `pipeline_done_at` nor its fingerprint and every pin relaunched a full paid
    pass. The pass record keeps what that end needs, and the resume loop hooks it again."""
    from datetime import datetime, timezone
    EX, end = extraction_job
    read_from = datetime.now(timezone.utc) - timedelta(minutes=5)
    assert EX.start_extraction(NEW)["status"] == "started"
    P._persist_pipeline_end(NEW, "done", step="done", progress=100, extraction_left_running=True,
                            done_sha="sha-of-the-pass", read_from=read_from)
    awaits = _row(scenarios, NEW, "pipeline_pass->'awaits_extraction'")[0]
    assert awaits["sha"] == "sha-of-the-pass" and awaits["read_from"] == read_from.isoformat()
    # The restart: no hook of the pass in this process; the resumed job is the one running.
    assert P.close_pipelines_after_their_extraction({NEW}) == 1
    assert P.close_pipelines_after_their_extraction({NEW}) == 0, "one hook for one end"
    assert _row(scenarios, NEW, "pipeline_done_at")[0] is None
    end(NEW, None)
    done_at, sha, awaits = _row(scenarios, NEW, "pipeline_done_at, pipeline_done_sha, "
                                                "pipeline_pass->'awaits_extraction'")
    assert done_at is not None and sha == "sha-of-the-pass" and awaits is None
    assert NEW not in P._pipeline_end_hooked


def test_a_pass_end_left_unwritten_with_no_extraction_left_to_resume_is_written_at_once(scenarios):
    P._persist_pipeline_end(NEW, "done", step="done", progress=100, extraction_left_running=True)
    assert _row(scenarios, NEW, "pipeline_pass->'awaits_extraction'")[0] is not None
    assert P.close_pipelines_after_their_extraction({NEW}) == 0, "its request resumes first"
    assert _row(scenarios, NEW, "pipeline_done_at")[0] is None
    assert P.close_pipelines_after_their_extraction(set()) == 1
    assert _row(scenarios, NEW, "pipeline_done_at, pipeline_pass->'awaits_extraction'")[0] is not None
    assert _row(scenarios, NEW, "pipeline_pass->'awaits_extraction'")[0] is None


def test_the_pipeline_hands_its_end_to_an_extraction_it_left_running():
    """The run's end, in order: the extraction step still running is read, `pipeline_done_at`
    is left to the extraction, and the hand-over comes after the state "done"."""
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert '.get("still_running")' in src
    assert "extraction_left_running=_extraction_left_running" in src
    assert src.index("_end_pipeline_job(_user_scenario_pipeline_jobs[scenario_id], \"done\"") \
        < src.index("when_extraction_ends(scenario_id")


# ── A: resumed the next day, once, for a new scenario only ───────────────────

@pytest.fixture()
def relaunched(monkeypatch):
    started: list = []
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda sid, lang: started.append((sid, lang)) or "started")
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "10")
    return started


def test_a_new_scenario_paused_by_the_ceiling_is_relaunched_once_after_the_day_turns(scenarios, relaunched, monkeypatch):
    _set(scenarios, NEW, "pipeline_status = 'done', pipeline_budget_paused_at = NOW()")
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 0.0)
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [], "today's pause waits for midnight"
    yesterday = llm_usage.budget_day_start() - timedelta(hours=1)
    _set(scenarios, NEW, "pipeline_budget_paused_at = %s", yesterday)
    # The day has turned, but calls are still refused: the ceiling (raised by hand, say)...
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.5)
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == []
    # ... or a pause of the application.
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 0.0)
    C._trip_openai_cooldown(60, reason="calls refused: a refused key")
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == []
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    assert _row(scenarios, NEW, "pipeline_budget_paused_at")[0] is not None, "still waiting"
    # Calls allowed again: relaunched, through the application's launcher, in its language.
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [NEW]
    assert relaunched == [(NEW, "en")]
    assert _row(scenarios, NEW, "pipeline_budget_paused_at")[0] is None
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [], "once"
    assert relaunched == [(NEW, "en")]


def test_an_existing_scenario_paused_by_the_ceiling_is_never_relaunched(scenarios, relaunched, monkeypatch):
    yesterday = llm_usage.budget_day_start() - timedelta(hours=1)
    _set(scenarios, OLD, "pipeline_status = 'done', pipeline_budget_paused_at = %s", yesterday)
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 0.0)
    assert SB.relaunch_budget_paused_pipelines(only=OLD) == []
    assert relaunched == []
    assert _row(scenarios, OLD, "pipeline_budget_paused_at")[0] is not None, "it waits for the user"
    assert _listed(OLD)["pipeline_budget_resume"] == "manual"


def test_new_is_decided_once_at_the_refusal_and_the_card_says_what_the_relaunch_does(scenarios, relaunched,
                                                                                    monkeypatch):
    """A scenario 45 hours old when the ceiling refused its steps was told "resumes on its own";
    at midnight it is 49 hours old. The relaunch read the age again then, and skipped it for
    good. The rule is read at the refusal, by the pipeline's end, the list and the relaunch."""
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 0.0)
    paused = llm_usage.budget_day_start() - timedelta(hours=1)          # yesterday, Geneva time
    _set(scenarios, NEW, "pipeline_status = 'done', pipeline_budget_paused_at = %s, "
                         "created_at = CAST(CAST(%s AS TIMESTAMPTZ) - interval '45 hours' AS TIMESTAMP)",
         paused, paused)
    _set(scenarios, OLD, "pipeline_status = 'done', pipeline_done_at = NULL, pipeline_budget_paused_at = %s, "
                         "created_at = CAST(CAST(%s AS TIMESTAMPTZ) - interval '50 hours' AS TIMESTAMP)",
         paused, paused)
    # Both are older than 48 hours by now, or will be: the age at the refusal decides.
    assert SB.budget_pause_resumes_alone(NEW) is True
    assert SB.budget_pause_resumes_alone(OLD) is False
    assert _listed(NEW)["pipeline_budget_resume"] == "auto"
    assert _listed(OLD)["pipeline_budget_resume"] == "manual"
    monkeypatch.setenv("RELAUNCH_NEW_SCENARIO_HOURS", "46")
    assert SB.budget_pause_resumes_alone(NEW) is True
    monkeypatch.setenv("RELAUNCH_NEW_SCENARIO_HOURS", "44")
    assert SB.budget_pause_resumes_alone(NEW) is False, "the bound is the same setting"
    monkeypatch.delenv("RELAUNCH_NEW_SCENARIO_HOURS")
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [NEW], "what the card promised"
    assert SB.relaunch_budget_paused_pipelines(only=OLD) == []
    assert relaunched == [(NEW, "en")]


def test_the_decision_is_written_at_the_refusal_and_a_change_of_the_age_moves_nothing(scenarios, relaunched,
                                                                                     monkeypatch):
    """The age bound changed later (from the admin panel, through the same reader as the env)
    was read again at every relaunch: raised to 720 hours, the worker's next cycle relaunched a
    pipeline its card said to relaunch by hand, with its paid steps; lowered, it dropped one
    whose card promised it resumes on its own. The pipeline's end writes the decision with the
    mark, and every reader keeps it."""
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 0.0)
    # OLD: created 100 hours ago and never through a full pipeline; stopped 30 hours ago, it
    # was 70 hours old: existing at the refusal. NEW: created after it, new.
    _set(scenarios, OLD, "pipeline_done_at = NULL, created_at = LOCALTIMESTAMP - interval '100 hours'")
    paused = time.time() - 30 * 3600
    for sid in (NEW, OLD):
        P._persist_pipeline_end(sid, "done", step="done", progress=100, budget_paused_at=paused)
    assert _row(scenarios, NEW, "pipeline_budget_resumes_alone")[0] is True
    assert _row(scenarios, OLD, "pipeline_budget_resumes_alone")[0] is False
    assert _listed(OLD)["pipeline_budget_resume"] == "manual" and _listed(NEW)["pipeline_budget_resume"] == "auto"

    monkeypatch.setenv("RELAUNCH_NEW_SCENARIO_HOURS", "720")
    assert SB.budget_pause_resumes_alone(OLD) is False
    assert _listed(OLD)["pipeline_budget_resume"] == "manual", "the card still says what it said"
    assert SB.relaunch_budget_paused_pipelines(only=OLD) == [] and relaunched == [], "nothing relaunched"

    monkeypatch.setenv("RELAUNCH_NEW_SCENARIO_HOURS", "0")
    assert SB.budget_pause_resumes_alone(NEW) is True
    assert _listed(NEW)["pipeline_budget_resume"] == "auto"
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [NEW], "what its card promised"
    assert _row(scenarios, NEW, "pipeline_budget_paused_at, pipeline_budget_resumes_alone") == (None, None)
    # The age in force at a refusal is the one written: two hours old under a bound of one hour,
    # existing at that refusal, and still so once the bound is back to 48.
    monkeypatch.setenv("RELAUNCH_NEW_SCENARIO_HOURS", "1")
    _set(scenarios, NEW, "created_at = LOCALTIMESTAMP - interval '2 hours'")
    P._persist_pipeline_end(NEW, "done", step="done", progress=100, budget_paused_at=time.time())
    assert _row(scenarios, NEW, "pipeline_budget_resumes_alone")[0] is False
    monkeypatch.delenv("RELAUNCH_NEW_SCENARIO_HOURS")
    assert SB.budget_pause_resumes_alone(NEW) is False
    assert _listed(NEW)["pipeline_budget_resume"] == "manual"


def test_the_decision_of_the_pipelines_waiting_already_is_backfilled_once(scenarios, monkeypatch, scratch_schema):
    """At the deploy that adds the column, the waiting pipelines' decision is written with the age
    in force then: what their cards said. Once: a later run of the backfill would move it."""
    _set(scenarios, OLD, "pipeline_done_at = NULL, created_at = LOCALTIMESTAMP - interval '100 hours', "
                         "pipeline_budget_paused_at = NOW() - interval '30 hours'")
    _set(scenarios, NEW, "pipeline_budget_paused_at = NOW() - interval '30 hours'")
    # The scenarios as they were before the column: copies, in a schema of the test's own.
    scenarios = scratch_schema("user_scenarios", "scenario_settings")
    with scenarios.cursor() as cur:
        cur.execute("ALTER TABLE user_scenarios DROP COLUMN pipeline_budget_resumes_alone")
    assert SC._ensure_budget_resumes_alone() == "backfilled"
    assert _row(scenarios, OLD, "pipeline_budget_resumes_alone")[0] is False
    assert _row(scenarios, NEW, "pipeline_budget_resumes_alone")[0] is True
    monkeypatch.setenv("RELAUNCH_NEW_SCENARIO_HOURS", "720")
    assert SC._ensure_budget_resumes_alone() == "present"
    assert SB.budget_pause_resumes_alone(OLD) is False, "decided, not read again"
    # A mark without a decision (written by hand, say) reads the rule with the age of the moment.
    _set(scenarios, OLD, "pipeline_budget_resumes_alone = NULL")
    assert SB.budget_pause_resumes_alone(OLD) is True


def test_a_refusal_heard_only_by_a_step_is_dated_by_the_step_not_by_the_runs_end():
    """The structured extraction runs in its own thread with its own client: the run's scope does
    not hear its refusal, its step does. Dated by the run's end, a run refused before the panel
    raised the ceiling and ended after it waited for midnight with calls allowed."""
    reason = CEILING_REASON
    # update_step writes the instant the extraction was stopped (its job's `paused_at`)...
    step = P._step_record(None, "done", {"paused": reason, "held_at": 1000.0}, now=5000.0)
    assert step == {"status": "done", "paused": reason, "held_at": 1000.0}
    # ... or, without one, the instant it first heard the hold, kept when written again.
    first = P._step_record(None, "done", {"paused": reason}, now=2000.0)
    assert first["held_at"] == 2000.0
    assert P._step_record(first, "done", {"paused": reason}, now=3000.0)["held_at"] == 2000.0
    # No hold: no instant, and a `held_at` given for nothing is not kept.
    assert P._step_record(None, "running", {"done": 3, "held_at": None}, now=1.0) == {"status": "running", "done": 3}
    assert "held_at" not in P._step_record(None, "done", {"paused": "4 failures in a row", "held_at": 9.0}, now=1.0)

    job = {"started_at": 500.0, "steps": {"pico": {"status": "done"}, "extraction": step}}
    assert P._hold_of_this_run(llm_usage.CeilingScope(), job) == (1000.0, "ceiling")
    # The earliest of the steps that report a hold.
    job["steps"]["knowledge_graph"] = P._step_record(None, "error", {"error": BRAKE_REASON}, now=800.0)
    assert P._hold_of_this_run(None, job) == (800.0, "brake")
    # A step written without an instant: the run's start, never its end.
    assert P._hold_of_this_run(None, {"started_at": 500.0, "steps": {"extraction": {"paused": reason}}}) \
        == (500.0, "ceiling")
    # The scope, when it heard one, still decides.
    with llm_usage.ceiling_scope() as scope:
        scope.note(reason)
    assert P._hold_of_this_run(scope, job) == (scope.refused_at, "ceiling")
    # The run's update_step writes the step through it, with the extraction's own instant.
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert "_step_record(job[\"steps\"].get(step), status, kwargs" in src
    assert "held_at=(_ex.get(\"job\") or {}).get(\"paused_at\")" in src


def test_a_watch_keeps_the_instant_it_was_stopped_and_the_extraction_hands_it_on():
    watch = llm_usage.ProviderWatch(limit=2)
    assert watch.reason is None and watch.reason_at is None
    watch.failure(llm_usage.LLMCostCeilingReached(CEILING_REASON))
    first = watch.reason_at
    assert watch.reason and first is not None and abs(first - time.time()) < 5
    watch.failure(RuntimeError("timeout"))
    assert watch.reason_at == first, "the first stop, not the drain of the calls in flight"
    from api import extraction as EX
    src = inspect.getsource(EX._extract_scenario)
    assert '["paused_at"] = watch.reason_at' in src and '"paused_at": None' in src


def test_an_extraction_the_ceiling_stopped_marks_the_run_from_its_stop_not_its_end(scenarios, extraction_job):
    """Its calls in flight drain before it ends: a ceiling raised in between left the mark after
    the raise, and the run waited for midnight. The mark is the instant the extraction stopped."""
    EX, end = extraction_job
    assert EX.start_extraction(NEW)["status"] == "started"
    P._persist_pipeline_end(NEW, "done", step="done", progress=100, extraction_left_running=True)
    stopped = time.time() - 120
    with EX._jobs_lock:
        EX._jobs[NEW]["paused_at"] = stopped
    assert EX.when_extraction_ends(NEW, lambda paused: P._close_pipeline_after_extraction(NEW, paused)) is True
    end(NEW, CEILING_REASON)
    with scenarios.cursor() as cur:
        cur.execute("SELECT EXTRACT(EPOCH FROM pipeline_budget_paused_at) FROM user_scenarios WHERE id = %s", (NEW,))
        marked = float(cur.fetchone()[0])
    assert abs(marked - stopped) < 1
    assert EX.extraction_paused_at(NEW) == stopped


def test_the_relaunch_respects_a_running_job_and_the_launcher_clears_the_mark(scenarios, relaunched, monkeypatch):
    yesterday = llm_usage.budget_day_start() - timedelta(hours=1)
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 0.0)
    _set(scenarios, NEW, "pipeline_status = 'running', pipeline_budget_paused_at = %s", yesterday)
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [], "a pipeline already runs"
    _set(scenarios, NEW, "pipeline_status = 'done', populate_status = 'running'")
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [], "a search runs, and chains its own"
    # The user relaunching it by hand is the relaunch it waited for.
    monkeypatch.setattr(threading, "Thread", _NoThread)
    _set(scenarios, NEW, "populate_status = 'done'")
    assert SC._launch_full_pipeline(NEW, lang="en") == "started"
    assert _row(scenarios, NEW, "pipeline_budget_paused_at")[0] is None


def test_the_background_worker_runs_the_relaunch_every_cycle():
    # The cycle of the worker (WP-17): the free abstract backfill first, whatever the key;
    # the relaunch of the budget-paused pipelines once the key is there, before any paid step.
    worker = inspect.getsource(SB._enrichment_cycle)
    assert "relaunch_budget_paused_pipelines()" in worker
    assert worker.index("_backfill_abstracts_once(") < worker.index("if not openai_key:")
    assert (worker.index("if not openai_key:") < worker.index("relaunch_budget_paused_pipelines()")
            < worker.index("background_embedding_sql()") < worker.index('background_pico_sql("cards")'))
    # The loop hands each cycle the record the admin monitor reads (`_new_cycle_record`).
    assert "_enrichment_cycle(_did)" in inspect.getsource(SB._background_enrichment_worker)
