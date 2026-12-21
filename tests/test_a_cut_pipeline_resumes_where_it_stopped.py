"""A pipeline a restart or the AI provider cut resumes by itself, where it stopped (2 December 2026).

On 1 December 2026 OpenAI's credit ran out at 21:23 UTC: two reviews created that evening ended
"done", 1,509 papers unread, and only a click on their card would have finished them, paying
again for every step they had done. Every merge restarts the API, and a pipeline it cut was left
"interrupted" unless its scenario was new: a deploy had to wait for an idle moment while ISS ran
pipelines all day.

What this file pins:
- each pass keeps its record in the base (`pipeline_pass`): its steps and what it read;
- the API's shutdown marks the pipelines it cuts (`pipeline_resume`, `why` = `restart`), and the
  next start resumes them a minute later from the first step their pass left unfinished,
  without counting them against the budget of relaunches, which is for a process that died;
- a pass the provider cut (its credit, quota or key, an outage) is not finished: it marks itself
  (`why` = `provider`, no `pipeline_done_at`, no fingerprint), the card says so, and the
  background worker resumes it from the cut step once a chat call is answered again, or after a
  wait that doubles at each resume the provider cut again at the same step;
- a resumed pass never pays again for what its pass did: the incremental steps find nothing left,
  and the others finished before the step it resumes from are taken over, unless the question,
  the threshold, the language or the nature changed since;
- the pipeline's extraction records its request, so it survives a restart on its own; a pass the
  ceiling holds that will not resume by itself drops it, as before.
"""
from __future__ import annotations

import inspect
import json
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

import llm_usage
from api import core as C
from api import extraction as EX
from api import pipeline as P
from api import scenarios as SC
from api import schema_boot as SB
from api.scenario_store import (RESUME_CARRIED_STEPS, STEP_ORDER, carried_steps, first_provider_cut,
                                provider_resume_mark, resume_point, step_cut_by_provider)
from conftest import patch_app

SID = "usr-resume-test"
QUERY = "resume-test rsv AND wastewater surveillance"
DOC = 987411
QUOTA = "calls refused by the provider (configuration): Error code: 429 insufficient_quota"
CEILING = "calls refused: " + llm_usage.COST_CEILING_MARKER


def _done(**extra):
    return {"status": "done", **extra}


def _all_done() -> dict:
    return {s: _done() for s in STEP_ORDER}


# ── The rules, pure ──────────────────────────────────────────────────────────

def test_a_pass_resumes_from_its_first_unfinished_step():
    steps = _all_done()
    steps["pico"] = {"status": "running", "done": 120, "total": 900}
    steps["metadata"] = {"status": "pending"}
    assert resume_point(steps) == "pico"
    assert resume_point(_all_done()) is None, "every step finished: cut while it wrote its end"


def test_a_step_the_provider_cut_comes_first_even_if_later_ones_ran():
    steps = _all_done()
    steps["pico"] = _done(paused="the quota circuit breaker is open")
    steps["clustering"] = {"status": "running"}
    assert resume_point(steps) == "pico"
    assert first_provider_cut(steps) == "pico"


def test_an_extraction_left_running_in_the_background_is_not_unfinished():
    steps = _all_done()
    steps["extraction"] = {"status": "running", "still_running": True}
    steps["evidence"] = {"status": "running"}
    assert resume_point(steps) == "evidence", "its request carries the extraction"


def test_a_pass_of_the_code_before_resumes_from_the_step_the_base_names():
    assert resume_point(None, "metadata") == "metadata"
    assert resume_point({}, "interrupted") == "ingest"
    assert resume_point(None, None) == STEP_ORDER[0]


@pytest.mark.parametrize("step, record, cut", [
    ("pico", _done(paused="the quota circuit breaker is open"), True),
    ("metadata", _done(paused="4 failures in a row, the last: 503"), True),
    ("embed", _done(stopped="Claude credit exhausted: add credits"), True),
    ("evidence", {"status": "error", "error": QUOTA}, True),
    ("extraction", {"status": "skipped", "reason": "calls refused by the provider (configuration): 401"}, True),
    ("pico", _done(paused=CEILING), False),
    ("pico", _done(paused=llm_usage.ADMIN_PAUSE_MARKER), False),
    ("actions", {"status": "error", "error": "La génération n'a produit aucune action."}, False),
    ("variables", {"status": "skipped", "reason": "Revue de littérature : pas de variables prédictives"}, False),
    ("cross_encoder", _done(stopped="429 Too Many Requests"), False),
    ("ingest", {"status": "error", "error": "quota of the source"}, False),
    ("pico", _done(paused=None), False),
])
def test_what_counts_as_a_cut_by_the_provider(step, record, cut):
    assert bool(step_cut_by_provider(step, record)) is cut


def test_the_ceiling_and_the_brake_are_not_cuts_the_resume_takes():
    """They hold the pass on their own mark (`pipeline_budget_paused_at`), with their own rules."""
    assert llm_usage.is_hold_reason(CEILING)
    steps = _all_done()
    steps["pico"] = _done(paused=llm_usage.ADMIN_PAUSE_MARKER)
    assert first_provider_cut(steps) is None


def test_the_steps_taken_over_are_those_finished_before_the_resume_point():
    steps = _all_done()
    steps["clustering"] = {"status": "skipped", "reason": "Corpus insuffisant (3 articles)"}
    steps["evidence"] = {"status": "error", "error": "no relevant article"}
    steps["variables"] = {"status": "running"}
    carried = carried_steps(steps, "variables")
    assert set(carried) == {"extraction", "knowledge_graph", "evidence"}, "a skip is decided again"
    assert set(carried_steps(_all_done(), None)) == set(RESUME_CARRIED_STEPS), "finished: all of them"
    assert carried_steps(_all_done(), "pico") == {}, "the incremental steps run again, never taken over"


def test_a_resume_the_provider_cuts_again_at_the_same_step_counts_as_fruitless():
    first = provider_resume_mark("pico", None, "2026-12-02T10:00:00+00:00")
    assert first == {"from": "pico", "why": "provider", "at": "2026-12-02T10:00:00+00:00", "fruitless": 0}
    again = provider_resume_mark("pico", {**first, "why": "provider"}, "t")
    assert again["fruitless"] == 1
    assert provider_resume_mark("metadata", {**again, "why": "provider"}, "t")["fruitless"] == 0, "it got further"
    assert provider_resume_mark("pico", {"from": "pico", "why": "restart"}, "t")["fruitless"] == 0


def test_a_cut_pass_resumes_once_a_chat_call_is_answered_or_after_its_wait():
    at = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    mark = {"from": "pico", "why": "provider", "at": at.isoformat(), "fruitless": 0}
    assert not SB.provider_resume_due(mark, at + timedelta(minutes=5))
    assert SB.provider_resume_due(mark, at + timedelta(minutes=5), last_answered=at + timedelta(minutes=1))
    assert not SB.provider_resume_due(mark, at + timedelta(minutes=5), last_answered=at - timedelta(minutes=1))
    assert SB.provider_resume_due(mark, at + timedelta(seconds=SB.PIPELINE_RESUME_WAIT_S))
    twice = {**mark, "fruitless": 2}
    assert not SB.provider_resume_due(twice, at + timedelta(seconds=3 * SB.PIPELINE_RESUME_WAIT_S))
    assert SB.provider_resume_due(twice, at + timedelta(seconds=4 * SB.PIPELINE_RESUME_WAIT_S))
    many = {**mark, "fruitless": 40}
    assert SB.provider_resume_due(many, at + timedelta(seconds=SB.PIPELINE_RESUME_MAX_WAIT_S)), "a ceiling on the wait"


def test_a_pass_cut_again_waits_its_doubled_wait_whatever_answers_meanwhile():
    """llm_usage mixes every provider's answers: once a resume was cut again at the same step, an
    answer from another provider (OpenAI answering while the local server that holds the bulk
    role is down) must not bring the pass back every minute."""
    at = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    again = {"from": "pico", "why": "provider", "at": at.isoformat(), "fruitless": 1}
    answered = at + timedelta(seconds=30)
    assert not SB.provider_resume_due(again, at + timedelta(minutes=1), last_answered=answered)
    assert not SB.provider_resume_due(again, at + timedelta(seconds=2 * SB.PIPELINE_RESUME_WAIT_S - 1),
                                      last_answered=answered)
    assert SB.provider_resume_due(again, at + timedelta(seconds=2 * SB.PIPELINE_RESUME_WAIT_S),
                                  last_answered=answered)


# ── The base: a pass, its record, its cut, its resume ────────────────────────

def _forget(cur) -> None:
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
    cur.execute("DELETE FROM document_chunk WHERE document_id = %s", (DOC,))
    cur.execute("DELETE FROM literature_document WHERE id = %s", (DOC,))
    cur.execute("DELETE FROM llm_usage WHERE purpose LIKE 'resume-test%%'")
    SC._user_scenario_pipeline_jobs.pop(SID, None)
    SC._user_scenario_populate_jobs.pop(SID, None)
    SC._pipelines_awaiting_extraction.pop(SID, None)
    with EX._jobs_lock:
        EX._jobs.pop(SID, None)


@pytest.fixture()
def scenario(db_conn, monkeypatch):
    """A predictive scenario with one relevant article, its search done and its threshold
    chosen, so that every step runs; no OpenAI key, so the PICO, the metadata and the extraction
    skip on their own. The steps not under test are quiet, and the two paid generators record
    their calls."""
    import main
    main._ensure_user_scenarios_table()
    SC._ensure_pipeline_done_at()
    with db_conn.cursor() as cur:
        for sql in llm_usage.DDL:
            cur.execute(sql)
        _forget(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, kind, pipeline_lang, populate_status) "
                    "VALUES (%s, 'Resume test', %s, 'boolean', '{}', 'predictive', 'en', 'done')", (SID, QUERY))
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context) "
                    "VALUES (%s, 'RSV in wastewater', 'An abstract about RSV in sewage.', 'test', 'literev') "
                    "ON CONFLICT DO NOTHING", (DOC,))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES (%s, %s, 0.9) ON CONFLICT DO NOTHING", (SID, DOC))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at, "
                    "updated_at) VALUES (%s, 0.45, NOW(), NOW())", (SID,))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in ("_precompute_user_kg", "_build_evidence_brief", "store_evidence_brief",
                 "_generate_evidence_brief_llm", "_default_seir_projection"):
        patch_app(monkeypatch, name, lambda *a, **k: None)
    patch_app(monkeypatch, "_clustering_docs", lambda *a, **k: ([], 0))
    patch_app(monkeypatch, "_precompute_concept_graph", lambda *a, **k: {})
    paid: dict = {"calls": [], "variables": {"predictor_variables": [], "_meta": {}}}

    def _variables(sid, lang=None, **_k):
        paid["calls"].append("variables")
        return paid["variables"]

    def _actions(sid, lang=None, **_k):
        paid["calls"].append("actions")
        return ["Act on the evidence"]
    patch_app(monkeypatch, "_generate_variables_from_pico", _variables)
    patch_app(monkeypatch, "_generate_recommended_actions", _actions)
    yield db_conn, paid
    with db_conn.cursor() as cur:
        _forget(cur)


def _row(conn, cols):
    with conn.cursor() as cur:
        cur.execute(f"SELECT {cols} FROM user_scenarios WHERE id = %s", (SID,))
        return cur.fetchone()


def _set(conn, sql, *args):
    with conn.cursor() as cur:
        cur.execute(f"UPDATE user_scenarios SET {sql} WHERE id = %s", (*args, SID))


def test_each_pass_keeps_its_record_in_the_base(scenario):
    conn, paid = scenario
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en")
    assert paid["calls"] == ["variables", "actions"]
    record, mark, done_at = _row(conn, "pipeline_pass, pipeline_resume, pipeline_done_at")
    assert set(record["steps"]) == set(STEP_ORDER)
    assert record["steps"]["variables"]["status"] == "done" and record["steps"]["actions"]["status"] == "done"
    assert record["sha_at_start"] and record["read_from"], "what it read, for a resume to take it over"
    assert mark is None and done_at is not None


def test_a_resumed_pass_takes_over_what_its_pass_finished_and_pays_only_the_rest(scenario):
    conn, paid = scenario
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en")
    record = _row(conn, "pipeline_pass")[0]
    record["steps"]["actions"] = {"status": "running"}           # the restart cut it there
    paid["calls"].clear()
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en",
                                       resume={"from": resume_point(record["steps"]), "why": "restart",
                                               "pass": record, "fruitless": 0})
    assert paid["calls"] == ["actions"], "the spec its pass wrote is not paid again"
    job = SC._user_scenario_pipeline_jobs[SID]
    assert job["overall_status"] == "done" and job["resumed_from"] == "actions"
    assert job["steps"]["variables"].get("taken_over") is True
    assert job["steps"]["evidence"].get("taken_over") is True
    assert "taken_over" not in job["steps"]["actions"]
    done_at, mark = _row(conn, "pipeline_done_at, pipeline_resume")
    assert done_at is not None and mark is None


def test_nothing_is_taken_over_once_the_question_or_the_threshold_changed(scenario):
    conn, paid = scenario
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en")
    record = _row(conn, "pipeline_pass")[0]
    record["steps"]["actions"] = {"status": "running"}
    record["sha_at_start"] = "a pass that read another threshold"
    paid["calls"].clear()
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en",
                                       resume={"from": "actions", "why": "restart", "pass": record})
    assert paid["calls"] == ["variables", "actions"]
    assert not SC._user_scenario_pipeline_jobs[SID]["steps"]["variables"].get("taken_over")


def test_a_pass_the_provider_cut_is_not_finished_and_says_so(scenario):
    conn, paid = scenario
    paid["variables"] = {"error": QUOTA}
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en")
    mark, done_at, sha = _row(conn, "pipeline_resume, pipeline_done_at, pipeline_done_sha")
    assert mark["from"] == "variables" and mark["why"] == "provider" and mark["fruitless"] == 0
    assert done_at is None and sha is None, "not finished: no end, no fingerprint"
    job = SC._user_scenario_pipeline_jobs[SID]
    assert job["overall_status"] == "done" and job["waiting_provider"] is True and job["resume_from"] == "variables"
    assert "reprendra de lui-même" in job["message"]
    # Without the job in memory (a restart), the status and the card read it from the row.
    SC._user_scenario_pipeline_jobs.pop(SID, None)
    status = SC.get_user_scenario_pipeline_status(SID)
    assert status["waiting_provider"] is True and status["resume_from"] == "variables"
    card = next(s for s in SC.list_user_scenarios() if s["id"] == SID)
    assert card["pipeline_waiting_provider"] is True and card["pipeline_resume_from"] == "variables"


def test_the_worker_resumes_it_once_the_provider_answers_again(scenario, monkeypatch):
    conn, paid = scenario
    paid["variables"] = {"error": QUOTA}
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en")
    started: list = []
    monkeypatch.setattr(SB, "_start_resumed_pipeline", lambda sid, lang, resume: started.append((sid, resume)) or "started")
    monkeypatch.setattr(SB, "_openai_pause_reason", lambda role="bulk": None)
    monkeypatch.setattr(llm_usage, "calls_allowed", lambda **k: True)
    assert SB.resume_cut_pipelines(only=SID, force=True) == [], "nothing shows it answers, and the wait runs"
    with conn.cursor() as cur:
        cur.execute("INSERT INTO llm_usage (purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                    "VALUES ('resume-test:embeddings', 'text-embedding-3-small', 10, 0, 10)")
    assert SB.resume_cut_pipelines(only=SID, force=True) == [], "an embedding answered says nothing of the chat"
    # The pause is on: nothing is read.
    monkeypatch.setattr(SB, "_openai_pause_reason", lambda role="bulk": "the quota circuit breaker is open")
    with conn.cursor() as cur:
        cur.execute("INSERT INTO llm_usage (purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                    "VALUES ('resume-test:chat', 'gpt-5.6-luna', 10, 5, 15)")
    assert SB.resume_cut_pipelines(only=SID, force=True) == []
    monkeypatch.setattr(SB, "_openai_pause_reason", lambda role="bulk": None)
    assert SB.resume_cut_pipelines(only=SID, force=True) == [SID]
    (sid, resume), = started
    assert resume["from"] == "variables" and resume["why"] == "provider" and resume["pass"]["steps"]
    assert _row(conn, "pipeline_resume")[0] is None, "claimed before the launch: resumed once"
    assert SB.resume_cut_pipelines(only=SID, force=True) == []


def test_the_launcher_resumes_from_the_cut_step_and_pays_only_what_was_left(scenario, monkeypatch):
    conn, paid = scenario
    paid["variables"] = {"error": QUOTA}
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en")
    mark, record = _row(conn, "pipeline_resume, pipeline_pass")
    paid["calls"].clear()
    paid["variables"] = {"predictor_variables": [], "_meta": {}}
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en",
                                       resume={**mark, "pass": record})
    assert paid["calls"] == ["variables", "actions"], "from the cut step on"
    assert SC._user_scenario_pipeline_jobs[SID]["steps"]["evidence"].get("taken_over") is True
    done_at, now_mark = _row(conn, "pipeline_done_at, pipeline_resume")
    assert done_at is not None and now_mark is None


def test_a_resume_the_provider_cuts_again_waits_longer(scenario):
    conn, paid = scenario
    paid["variables"] = {"error": QUOTA}
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en")
    mark, record = _row(conn, "pipeline_resume, pipeline_pass")
    P._run_user_scenario_full_pipeline(SID, QUERY, {}, lang="en", resume={**mark, "pass": record})
    assert _row(conn, "pipeline_resume")[0]["fruitless"] == 1


def test_every_launch_clears_the_resume_owed_and_the_record_of_the_pass_before(scenario, monkeypatch):
    conn, _ = scenario
    import threading

    class _NoThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            pass
    monkeypatch.setattr(threading, "Thread", _NoThread)
    _set(conn, "pipeline_resume = %s::jsonb, pipeline_pass = %s::jsonb",
         json.dumps({"from": "pico", "why": "provider", "at": "2026-12-02T10:00:00+00:00"}),
         json.dumps({"steps": _all_done()}))
    assert SC._launch_full_pipeline(SID, lang="en") == "started"
    assert _row(conn, "pipeline_resume, pipeline_pass") == (None, None)


# ── A restart: marked at the shutdown, resumed a minute after the start ──────

@pytest.fixture()
def launches(monkeypatch):
    monkeypatch.setenv("RESUME_ON_STARTUP", "1")
    started: list = []
    monkeypatch.setattr(SB, "_start_pipeline_thread", lambda *a, **k: started.append((a[0], k)))
    monkeypatch.setattr(SB, "_start_populate_job", lambda *a, **k: started.append((a[0], "search")))
    return started


def test_the_shutdown_marks_the_pipelines_it_cuts_and_the_start_resumes_them_without_counting(scenario, launches):
    conn, _ = scenario
    steps = _all_done()
    steps["metadata"] = {"status": "running", "done": 40, "total": 300}
    for s in STEP_ORDER[STEP_ORDER.index("extraction"):]:
        steps[s] = {"status": "pending"}
    _set(conn, "pipeline_status = 'running', pipeline_step = 'metadata', pipeline_restarts = 3, "
               "pipeline_pass = %s::jsonb", json.dumps({"steps": steps, "sha_at_start": "x"}))
    assert SB.mark_pipelines_cut_by_shutdown() >= 1
    assert _row(conn, "pipeline_resume")[0]["why"] == "restart"
    SB._relaunch_orphans(only=SID)
    (sid, kw), = launches
    assert sid == SID and kw["delay_s"] == SB.PIPELINE_RESUME_AFTER_RESTART_S == 60
    assert kw["resume"]["from"] == "metadata" and kw["resume"]["why"] == "restart"
    assert kw["resume"]["pass"]["steps"]["metadata"]["done"] == 40
    restarts, mark, status = _row(conn, "pipeline_restarts, pipeline_resume, pipeline_status")
    assert restarts == 3, "a stop the process saw coming is not a death: not counted, even at the budget"
    assert mark is None and status == "running"
    job = SC.get_user_scenario_pipeline_status(SID)
    assert job["overall_status"] == "starting" and job["resume_why"] == "restart"


def test_a_process_that_died_counts_and_its_budget_still_holds(scenario, launches):
    conn, _ = scenario
    _set(conn, "pipeline_status = 'running', pipeline_step = 'pico', pipeline_restarts = 3")
    SB._relaunch_orphans(only=SID)
    assert launches == []
    assert _row(conn, "pipeline_status")[0] == "failed"


def test_an_end_after_the_shutdowns_mark_writes_its_own(scenario):
    """The threads of the passes may end in the seconds the shutdown leaves: their end replaces
    the mark, and the start does not resume a pass that finished."""
    conn, _ = scenario
    _set(conn, "pipeline_status = 'running'")
    SB.mark_pipelines_cut_by_shutdown()
    P._persist_pipeline_end(SID, "done", step="done", progress=100)
    assert _row(conn, "pipeline_resume, pipeline_status") == (None, "done")


def test_the_shutdown_and_the_worker_are_wired():
    assert "mark_pipelines_cut_by_shutdown()" in inspect.getsource(C.lifespan).split("yield", 1)[1]
    assert "resume_cut_pipelines()" in inspect.getsource(SB._enrichment_cycle)


# ── The pipeline's extraction survives a restart on its own ──────────────────

def test_the_pipelines_extraction_records_its_request(scenario, monkeypatch):
    conn, _ = scenario
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-key-0123456789")
    patch_app(monkeypatch, "_openai_pause_reason", lambda role="bulk": "the quota circuit breaker is open")
    out = EX.start_extraction(SID, "RSV", 0, persist="pipeline")
    assert out["status"] == "paused"
    rec = EX._load_request(SID)
    assert rec["by"] == "pipeline" and rec["stop"] == "provider", "it resumes once the provider answers"
    assert "start_extraction(scenario_id, _ex_hint, 0, persist=\"pipeline\")" in inspect.getsource(
        P._run_user_scenario_full_pipeline)


def test_a_request_someone_made_stands_and_only_the_pipelines_is_dropped(scenario, monkeypatch):
    conn, _ = scenario
    EX._record_request(SID, {"disease_hint": "RSV", "reread_fulltext": True}, "new")
    EX._record_request(SID, {"disease_hint": "RSV"}, "pipeline")
    rec = EX._load_request(SID)
    assert "by" not in rec and rec["req"]["reread_fulltext"] is True, "the click's request, as asked"
    assert EX.drop_pipeline_request(SID) is False and EX._load_request(SID) is not None
    EX._store_request(SID, None)
    EX._record_request(SID, {"disease_hint": "RSV"}, "pipeline")
    assert EX.drop_pipeline_request(SID) is True and EX._load_request(SID) is None
