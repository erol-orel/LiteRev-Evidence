"""The jobs the API runs once a day by itself, each run locked and recorded (delivery 1).

Item 8: the living review ran from the server's root crontab, outside the repository, and
stopped silently once (the system `python3` had no `fastapi`) until November 2026; the alert
digests ran from /etc/cron.d at 07:10; `GET /living-review/status` existed and nothing in the
interface read it. The API's background worker now runs both, at an hour of Geneva, under a
lock of the day held in the database (`scheduled_job_run`), so that two API processes, a
restart or the old crontab never run the same day twice, and every run's start, end, new
papers and error are stored and shown.

Item 10: GET .../model/monitor scored the last rows of the uploaded file each time the page
opened, stored nothing and dated the answer at the moment of viewing. The monitor is now a
stored run (`model_monitor_runs`), computed once a day by the worker and on demand by POST
.../model/monitor/run, and served with the date it was computed and its history.

And what the review of the delivery found: a key in a search's error stored and served with a
run's detail; the deploy's first look running again the night the old crontab had reviewed;
a lock that could not be read marking the day done; a worker run judged alive by its pid
alone (the daily digest sent every other day is in tests/test_alerts.py).

HTTP is stubbed everywhere: nothing here leaves the machine.
"""
from __future__ import annotations

import inspect
import json
import sys
import threading
import types
from datetime import date, datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from sqlalchemy import text

import main
import living_review_scheduler as L
from api import model_training as MT
from api import scheduled_jobs as SJ
from api import schema_boot as SB
from conftest import WRITE_HEADERS as KEY
from conftest import app_client as _client
from conftest import patch_app

#: Two scenarios with an owner, both read by the watch ("al" sorts before "ow"), and one
#: without (the built-in presets this file used were removed on 7 November 2026).
SECOND = "usr-sj-also-owned"
OWNED = "usr-sj-owned"
UNOWNED = "usr-sj-unowned"
#: A process id no host gives out (above any pid_max): a run "of" it is a run whose process died.
DEAD_PID = 1_999_999_999


# ── fixtures ─────────────────────────────────────────────────────────────────

def _runs(job: str) -> list[dict]:
    with main.engine.connect() as c:
        rows = c.execute(text("SELECT * FROM scheduled_job_run WHERE job = :j ORDER BY id"),
                         {"j": job}).mappings().all()
    return [dict(r) for r in rows]


def _join_scheduled_thread() -> None:
    th = SJ._thread[0]
    if th is not None:
        th.join(timeout=30)
        assert not th.is_alive(), "the scheduled-jobs thread did not end"


def _review_result(sid: str, window) -> dict:
    return {"scenario_id": sid, "new_documents": 2, "linked_to_scenario": 2, "already_in_library": 1,
            "errors": 0, "window_days": window, "truncated": False, "new_titles": ["A", "B"],
            "searches": [{"source": "pubmed", "query": "q", "total": 3, "fetched": 3,
                          "truncated": False, "error": None}]}


@pytest.fixture
def watch(monkeypatch, tmp_path, engine):
    """Three user scenarios (two with an owner, one without), the schedule on,
    every search answered from memory: `watch.calls` lists the scenarios reviewed, with their
    window."""
    monkeypatch.setenv("SCHEDULED_JOBS_ENABLED", "1")
    monkeypatch.setenv("LIVING_REVIEW_REPORT_DIR", str(tmp_path))
    monkeypatch.setenv("LIVING_REVIEW_SCHEDULE_AT", "00:00")
    monkeypatch.setenv("ALERT_DIGESTS_SCHEDULE_AT", "off")
    monkeypatch.setenv("MODEL_MONITOR_SCHEDULE_AT", "off")
    monkeypatch.setenv("FORECASTS_SCHEDULE_AT", "off")
    monkeypatch.setenv("ARTICLE_NOTICES_SCHEDULE_AT", "off")
    monkeypatch.setattr(L, "time", types.SimpleNamespace(sleep=lambda s: None))
    monkeypatch.setattr(SJ, "_done", {})
    monkeypatch.setattr(SJ, "_look", {"at": 0.0})
    calls: list[tuple[str, int]] = []

    def fake_review(sid, **kw):
        calls.append((sid, kw.get("window")))
        return _review_result(sid, kw.get("window"))

    monkeypatch.setattr(L, "_review", fake_review)
    with engine.begin() as c:
        c.execute(text("INSERT INTO user_scenarios (id, name, query, owner_email) VALUES "
                       "(:s, 'Also owned', 'stroke', 'second@example.org'), "
                       "(:o, 'Owned', 'stroke triage', 'owner@example.org'), "
                       "(:u, 'Unowned', 'stroke triage', NULL)"), {"s": SECOND, "o": OWNED, "u": UNOWNED})
    ns = types.SimpleNamespace(calls=calls, report_dir=tmp_path, monkeypatch=monkeypatch)
    yield ns
    _join_scheduled_thread()


# ── The schedule, pure ───────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [("07:10", (7, 10)), ("6", (6, 0)), ("0:05", (0, 5)),
                                          ("off", None), ("OFF", None)])
def test_an_hour_is_read_as_geneva_hh_mm_or_off(raw, expected):
    assert SJ.parse_hhmm(raw) == expected


@pytest.mark.parametrize("raw", ["25:00", "7:60", "seven", "07h10"])
def test_a_wrong_hour_falls_back_to_the_default(raw, monkeypatch):
    with pytest.raises(ValueError):
        SJ.parse_hhmm(raw)
    monkeypatch.setenv("ALERT_DIGESTS_SCHEDULE_AT", raw)
    assert SJ.schedule_of(SJ.JOB_ALERT_DIGESTS) == (7, 10)


def test_a_job_is_due_from_its_hour_in_geneva_to_the_end_of_its_day(monkeypatch):
    monkeypatch.setenv("ALERT_DIGESTS_SCHEDULE_AT", "07:10")
    monkeypatch.setenv("ENRICHMENT_WORKER_ON_STARTUP", "1")
    monkeypatch.setenv("SCHEDULED_JOBS_ENABLED", "1")
    # 6 November 2026: Geneva is UTC+1. 06:09 UTC is 07:09 there, 06:10 UTC is 07:10.
    before = datetime(2026, 11, 6, 6, 9, tzinfo=timezone.utc)
    at = datetime(2026, 11, 6, 6, 10, tzinfo=timezone.utc)
    late = datetime(2026, 11, 6, 22, 59, tzinfo=timezone.utc)
    assert not SJ.is_due(SJ.JOB_ALERT_DIGESTS, before)
    assert SJ.is_due(SJ.JOB_ALERT_DIGESTS, at) and SJ.is_due(SJ.JOB_ALERT_DIGESTS, late)
    # 23:30 UTC is already the 7th in Geneva, before its 07:10.
    assert SJ.run_day(datetime(2026, 11, 6, 23, 30, tzinfo=timezone.utc)) == date(2026, 11, 7)
    assert not SJ.is_due(SJ.JOB_ALERT_DIGESTS, datetime(2026, 11, 6, 23, 30, tzinfo=timezone.utc))
    nxt = SJ.next_run_at(SJ.JOB_ALERT_DIGESTS, ran_today=True, now=at)
    assert nxt.isoformat() == "2026-11-07T07:10:00+01:00"
    assert SJ.next_run_at(SJ.JOB_ALERT_DIGESTS, ran_today=False, now=late).isoformat() == "2026-11-06T07:10:00+01:00"
    assert SJ.next_run_at(SJ.JOB_ALERT_DIGESTS, ran_today=False, now=before).isoformat() == "2026-11-06T07:10:00+01:00"
    # Off here: the worker is off, or the schedule, or the job.
    monkeypatch.setenv("ENRICHMENT_WORKER_ON_STARTUP", "0")
    assert SJ.next_run_at(SJ.JOB_ALERT_DIGESTS, ran_today=False, now=before) is None
    monkeypatch.setenv("ENRICHMENT_WORKER_ON_STARTUP", "1")
    monkeypatch.setenv("ALERT_DIGESTS_SCHEDULE_AT", "off")
    assert not SJ.is_due(SJ.JOB_ALERT_DIGESTS, late)
    assert SJ.next_run_at(SJ.JOB_ALERT_DIGESTS, ran_today=False, now=before) is None


def test_the_worker_cycle_looks_at_the_schedule_with_or_without_a_key():
    """The living review, the digests and the monitor call no language model: the look comes
    before the cycle stops for want of an OpenAI key, and never raises out of it."""
    src = inspect.getsource(SB._enrichment_cycle)
    assert "run_due_jobs()" in src
    assert src.index("run_due_jobs()") < src.index('os.getenv("OPENAI_API_KEY")')


def test_the_tests_leave_the_schedule_off(monkeypatch):
    import os
    assert os.environ.get("SCHEDULED_JOBS_ENABLED") == "0", "tests/conftest.py leaves it off"
    monkeypatch.setattr(SJ, "_look", {"at": 0.0})
    assert SJ.run_due_jobs(force=True) == {"due": [], "started": False}


# ── Item 8: the living review, once a day, never twice ───────────────────────

def test_the_worker_runs_the_living_review_once_a_day_and_never_twice(watch, monkeypatch):
    day = SJ.run_day()
    assert SJ.living_review_day(day) is True
    # The two scenarios with an owner (not the one without), through the scheduled window: a
    # week, as the crontab line read it.
    assert sorted(watch.calls) == [(SECOND, 7), (OWNED, 7)]
    runs = _runs("living_review")
    assert sorted(r["scenario_id"] for r in runs) == [SECOND, OWNED]
    for r in runs:
        assert (r["triggered_by"], r["state"], r["scheduled"], r["run_day"]) == ("worker", "done", True, day)
        assert (r["new_papers"], r["linked"], r["error"]) == (2, 2, None)
        assert r["started_at"] and r["finished_at"] and r["finished_at"] >= r["started_at"]
        assert r["detail"]["new_titles"] == ["A", "B"]
    # The state and report the status route reads are written, as for a run by hand.
    state = L.read_run_state()
    assert state["state"] == "done" and state["triggered_by"] == "worker"
    report = json.loads((watch.report_dir / L.REPORT_FILE).read_text())
    assert report["total_new_documents"] == 4

    # Again the same day: every scenario is locked, nothing runs, nothing is written over.
    (watch.report_dir / L.REPORT_FILE).write_text(json.dumps({"total_new_documents": 4, "marker": 1}))
    assert SJ.living_review_day(day) is True
    assert len(watch.calls) == 2
    assert len(_runs("living_review")) == 2
    assert json.loads((watch.report_dir / L.REPORT_FILE).read_text())["marker"] == 1

    # The worker's own look: due since 00:00, run in its thread, which finds the day done.
    out = SJ.run_due_jobs(force=True)
    assert out["due"] == ["living_review"] and out["started"] is True
    _join_scheduled_thread()
    assert len(watch.calls) == 2 and len(_runs("living_review")) == 2
    # Carried to its end today: the next looks start nothing.
    assert SJ.run_due_jobs(force=True) == {"due": [], "started": False}

    # The next day, it runs again.
    tomorrow = day + timedelta(days=1)
    monkeypatch.setattr(SJ, "run_day", lambda now=None: tomorrow)
    assert SJ.living_review_day(tomorrow) is True
    assert len(watch.calls) == 4
    assert sorted(r["run_day"] for r in _runs("living_review")) == [day, day, tomorrow, tomorrow]


def test_a_crontab_run_of_the_day_leaves_the_worker_nothing(watch, monkeypatch):
    """The old crontab line, as it stands on the server until the owner removes it: its
    `--all-scenarios`, the old name of `--user-scenarios`, runs the same watch."""
    monkeypatch.setattr(sys, "argv", ["living_review_scheduler.py", "--all-scenarios",
                                      "--user-scenarios", "--days", "7"])
    assert L.main() == 0
    assert sorted(c[0] for c in watch.calls) == [SECOND, OWNED]
    assert {c[1] for c in watch.calls} == {7}
    assert {r["triggered_by"] for r in _runs("living_review")} == {"cron"}
    assert L.read_run_state()["triggered_by"] == "cron"

    assert SJ.living_review_day(SJ.run_day()) is True
    assert len(watch.calls) == 2, "the worker ran a scenario the crontab had already reviewed today"
    assert len(_runs("living_review")) == 2
    assert L.read_run_state()["triggered_by"] == "cron", "the worker wrote over the crontab's report"

    # And the crontab after the worker, the other way round: a second crontab run finds the locks.
    assert L.main() == 0
    assert len(watch.calls) == 2


def test_a_run_by_hand_is_recorded_and_takes_no_lock(watch):
    assert L.run_once(scenario=OWNED, triggered_by="manual") == 0
    assert L.run_once(scenario=OWNED, triggered_by="manual") == 0
    assert [c[0] for c in watch.calls] == [OWNED, OWNED]
    runs = _runs("living_review")
    assert [(r["triggered_by"], r["scheduled"], r["state"]) for r in runs] == [("manual", False, "done")] * 2
    # The schedule still runs the day's review: a run by hand is not the day's.
    SJ.living_review_day(SJ.run_day())
    assert sorted(c[0] for c in watch.calls) == [SECOND, OWNED, OWNED, OWNED]
    # A dry run is never recorded.
    assert L.run_once(scenario=OWNED, triggered_by="manual", dry_run=True) == 0
    assert len(_runs("living_review")) == 4


def test_the_api_passes_the_trigger_of_a_run_by_hand(monkeypatch, tmp_path):
    import subprocess

    from api import living_review as LR
    launched = []

    class _Proc:
        pid = 4_242_424

        def __init__(self, cmd, **kw):
            launched.append(cmd)

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setenv("LIVING_REVIEW_REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(LR, "_LAUNCHED", {})
    monkeypatch.setattr(subprocess, "Popen", _Proc)
    LR.living_review_run(scenario_id="all", days=None, dry_run=False, lang="en", _=None)
    assert launched[-1][launched[-1].index("--trigger") + 1] == "manual"
    for t in threading.enumerate():
        if t.name == "living-review-watch":
            t.join(timeout=10)
    LR._LAUNCHED.clear()
    LR.living_review_run(scenario_id="all", days=None, dry_run=True, lang="en", _=None)
    assert "--trigger" not in launched[-1]
    for t in threading.enumerate():
        if t.name == "living-review-watch":
            t.join(timeout=10)


def test_a_failure_is_recorded_and_the_next_scenario_runs(watch, monkeypatch):
    def review(sid, **kw):
        watch.calls.append((sid, kw.get("window")))
        if sid == SECOND:
            raise RuntimeError("PubMed answered 500")
        out = _review_result(sid, kw.get("window"))
        out["searches"].append({"source": "pubmed", "total": None, "fetched": 0, "truncated": True,
                                "error": "esearch: HTTPError: 429"})
        return out

    monkeypatch.setattr(L, "_review", review)
    assert SJ.living_review_day(SJ.run_day()) is True
    runs = {r["scenario_id"]: r for r in _runs("living_review")}
    assert runs[SECOND]["state"] == "error" and "PubMed answered 500" in runs[SECOND]["error"]
    assert runs[SECOND]["finished_at"] is not None
    # One of its two searches failed: the run ended, with its error said.
    assert runs[OWNED]["state"] == "partial" and runs[OWNED]["error"] == "esearch: HTTPError: 429"
    assert runs[OWNED]["new_papers"] == 2
    # A failed day is not run again the same day; it shows, and tomorrow runs.
    assert SJ.living_review_day(SJ.run_day()) is True
    assert len(watch.calls) == 2


def test_every_search_failed_is_an_error():
    out = SJ.review_outcome({"new_documents": 0, "searches": [
        {"source": "pubmed", "error": "esearch: timeout"}, {"source": "preprints", "error": "europepmc: 503"}]})
    assert out["state"] == "error" and out["error"] == "esearch: timeout"
    assert SJ.review_outcome({"error": "Scénario 'x' inconnu"})["state"] == "error"
    assert SJ.review_outcome({"errors": 3, "searches": []}) ["state"] == "partial"


def test_a_run_cut_by_a_restart_is_taken_again_the_same_day(watch, engine):
    day = SJ.run_day()
    with engine.begin() as c:
        c.execute(text("INSERT INTO scheduled_job_run (job, scenario_id, run_day, scheduled, triggered_by, "
                       "state, host, pid) VALUES ('living_review', :s, :d, TRUE, 'worker', 'running', :h, :p)"),
                  {"s": SECOND, "d": day, "h": SJ._host(), "p": DEAD_PID})
    assert SJ.living_review_day(day) is True
    assert sorted(c[0] for c in watch.calls) == [SECOND, OWNED]
    runs = {r["scenario_id"]: r for r in _runs("living_review")}
    assert runs[SECOND]["state"] == "done" and runs[SECOND]["attempts"] == 2
    # Taken again up to SCHEDULED_MAX_ATTEMPTS times, then the day is left as it is.
    with engine.begin() as c:
        c.execute(text("UPDATE scheduled_job_run SET state = 'interrupted', attempts = :m WHERE scenario_id = :s"),
                  {"s": SECOND, "m": SJ.SCHEDULED_MAX_ATTEMPTS})
    assert SJ.living_review_day(day) is True
    assert len(watch.calls) == 2


@pytest.fixture
def other_process():
    """Another live process of this host (not this one, which `pid_alive` knows without
    asking the system): a child that sleeps until the test ends."""
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        yield child
    finally:
        child.kill()
        child.wait(10)


def test_a_running_run_of_another_live_process_is_left_alone(engine, other_process):
    import os
    assert other_process.pid != os.getpid()
    day = SJ.run_day()
    with engine.begin() as c:
        c.execute(text("INSERT INTO scheduled_job_run (job, scenario_id, run_day, scheduled, triggered_by, "
                       "state, host, pid) VALUES ('living_review', 'a', :d, TRUE, 'cron', 'running', :h, :p), "
                       "('living_review', 'b', :d, TRUE, 'cron', 'running', :h, :dead), "
                       "('living_review', 'c', :d, TRUE, 'cron', 'running', 'another-host', :dead)"),
                  {"d": day, "h": SJ._host(), "p": other_process.pid, "dead": DEAD_PID})
    assert SJ.settle_dead_runs() == 1
    states = {r["scenario_id"]: r["state"] for r in _runs("living_review")}
    assert states == {"a": "running", "b": "interrupted", "c": "running"}
    # Another host's run is read interrupted once it has run longer than any run does.
    with engine.begin() as c:
        c.execute(text("UPDATE scheduled_job_run SET started_at = NOW() - INTERVAL '13 hours' WHERE scenario_id = 'c'"))
    assert SJ.settle_dead_runs() == 1
    assert {r["scenario_id"]: r["state"] for r in _runs("living_review")}["c"] == "interrupted"


def test_the_day_s_lock_admits_one_run_whoever_races_for_it(engine):
    """Two API processes, the crontab and the worker: the unique index decides."""
    day = SJ.run_day()
    got: list = []
    barrier = threading.Barrier(8)

    def claim(i):
        barrier.wait()
        got.append(SJ.claim_day("living_review", SECOND, triggered_by="worker" if i % 2 else "cron", day=day))

    threads = [threading.Thread(target=claim, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len([g for g in got if g is not None]) == 1
    assert len(_runs("living_review")) == 1


def test_a_living_review_already_running_makes_the_worker_wait(watch, monkeypatch):
    from api import living_review as LR
    monkeypatch.setattr(LR, "_current_run", lambda: {"state": "running", "pid": 123})
    assert SJ.living_review_day(SJ.run_day()) is False
    assert watch.calls == [] and _runs("living_review") == []


def test_a_worker_run_in_this_process_reads_running_not_interrupted(watch, monkeypatch):
    """The status route found no scheduler command line for a run inside the API, and read
    every worker run "interrupted" while it ran."""
    from api import living_review as LR
    monkeypatch.setattr(LR, "_LAUNCHED", {})
    inside, release = threading.Event(), threading.Event()

    def slow_review(sid, **kw):
        inside.set()
        release.wait(10)
        return _review_result(sid, kw.get("window"))

    monkeypatch.setattr(L, "_review", slow_review)
    rc: list = []
    th = threading.Thread(target=lambda: rc.append(L.run_once(scenario=OWNED, triggered_by="worker")),
                          name="scheduled-jobs")
    monkeypatch.setattr(SJ, "_thread", [th])
    th.start()
    try:
        assert inside.wait(10)
        state = L.read_run_state()
        assert state["run_token"] and state["process_start"] is not None
        assert LR._current_run()["state"] == "running"
    finally:
        release.set()
        th.join(10)
    assert rc == [0] and LR._current_run()["state"] == "done"


def test_a_state_of_this_process_left_by_a_run_that_ended_is_not_waited_for(watch, monkeypatch):
    """A run of the worker whose last write failed left "running" under this process's pid.
    Read by the pid and the scheduled thread, that state was alive whenever the scheduled
    thread ran: its next living review, asked from that very thread, waited for itself."""
    import os

    from api import living_review as LR
    monkeypatch.setattr(LR, "_LAUNCHED", {})
    L.write_run_state({"state": "running", "pid": os.getpid(), "triggered_by": "worker",
                       "process_start": L.process_start(os.getpid()), "run_token": "a-run-that-ended"})
    out: list = []

    def scheduled_thread():
        out.append(LR._current_run()["state"])
        out.append(SJ.living_review_day(SJ.run_day()))

    th = threading.Thread(target=scheduled_thread, name="scheduled-jobs")
    monkeypatch.setattr(SJ, "_thread", [th])
    th.start()
    th.join(30)
    assert out == ["interrupted", True], "the scheduled thread waited for a run of its own that had ended"
    assert sorted(c[0] for c in watch.calls) == [SECOND, OWNED]


def test_a_pid_given_again_to_another_process_is_not_the_run(watch, monkeypatch, other_process):
    """A run of the worker in another API process is alive while a process with its pid AND
    its start time exists: its pid alone, once given again, kept a dead run alive for good."""
    from api import living_review as LR
    monkeypatch.setattr(LR, "_LAUNCHED", {})
    started = L.process_start(other_process.pid)
    if started is None:
        pytest.skip("no /proc on this host: the pid alone is all there is")
    base = {"state": "running", "pid": other_process.pid, "triggered_by": "worker", "run_token": "theirs"}
    # Its pid, but another process: the run's process started at another moment.
    L.write_run_state({**base, "process_start": started + "0"})
    assert LR._current_run()["state"] == "interrupted"
    assert SJ.living_review_day(SJ.run_day()) is True and len(watch.calls) == 2
    # Its pid and its start: the run is under way there, and the worker waits for it.
    L.write_run_state({**base, "process_start": started})
    assert LR._current_run()["state"] == "running"
    other_process.kill()
    other_process.wait(10)
    assert LR._current_run()["state"] == "interrupted"


# ── No key in a run's record ─────────────────────────────────────────────────

SECRET = "SECRETVALUE0123456789"
#: The error of a request, as requests words it: the URL it called, NCBI's key in it.
KEYED_ERROR = ("esearch: HTTPError: 429 Client Error: Too Many Requests for url: https://eutils.ncbi.nlm.nih.gov"
               f"/entrez/eutils/esearch.fcgi?db=pubmed&term=stroke&api_key={SECRET}&retmax=200")


def test_a_key_in_a_search_error_is_neither_stored_nor_served(watch, monkeypatch, engine):
    """The record copied each search's raw error into its detail, and the status route and the
    owner's monitor served it: the error of a request names its URL, `api_key=` with it."""
    def review(sid, **kw):
        watch.calls.append((sid, kw.get("window")))
        out = _review_result(sid, kw.get("window"))
        out["searches"].append({"source": "pubmed", "total": None, "fetched": 0, "truncated": True,
                                "error": KEYED_ERROR})
        return out

    monkeypatch.setattr(L, "_review", review)
    assert SJ.living_review_day(SJ.run_day()) is True
    with engine.connect() as c:
        stored = c.execute(text("SELECT COALESCE(error, '') || detail::text FROM scheduled_job_run")).scalars().all()
    assert len(stored) == 2 and "api_key=<redacted>" in stored[0]
    assert not [x for x in stored if SECRET in x], "a key was stored in scheduled_job_run"
    # Nor in the state and the report /living-review/status serves.
    for name in (L.RUN_STATE_FILE, L.REPORT_FILE):
        assert SECRET not in (watch.report_dir / name).read_text(), name

    # A row stored before the detail was redacted on the way in: served without its key.
    with engine.begin() as c:
        c.execute(text("INSERT INTO scheduled_job_run (job, scenario_id, run_day, scheduled, triggered_by, state, "
                       "error, detail) VALUES ('living_review', :s, :d, FALSE, 'manual', 'partial', :e, "
                       "CAST(:detail AS jsonb))"),
                  {"s": OWNED, "d": SJ.run_day(), "e": KEYED_ERROR,
                   "detail": json.dumps({"searches": [{"source": "pubmed", "error": KEYED_ERROR}]})})
    c = _client()
    body = c.get(f"/user-scenarios/{OWNED}/living-review/status?lang=en")
    assert body.status_code == 200 and len(body.json()["runs"]) == 2
    assert SECRET not in body.text and "api_key=<redacted>" in body.text
    from api import admin
    monkeypatch.setattr(admin, "_monitor_cache", {"at": 0.0, "payload": None})
    assert SECRET not in json.dumps(admin.monitor_payload()["scheduled"], default=str)


# ── The first look ever at a job, the day of the deploy ──────────────────────

def _crontab_report(report_dir, generated_at: datetime, *scenarios: str) -> None:
    """The report the old crontab line wrote at night, with the code that recorded nothing."""
    results = [{**_review_result(sid, 7), "run_at": generated_at.isoformat()} for sid in scenarios]
    results[-1]["searches"].append({"source": "pubmed", "error": KEYED_ERROR, "truncated": True})
    (report_dir / L.REPORT_FILE).write_text(json.dumps({
        "generated_at": generated_at.isoformat(), "total_new_documents": 2 * len(results),
        "scenarios": results}))


def test_the_first_look_records_the_crontab_s_night_instead_of_running_it_again(watch):
    """The deploy restarts the API in the day; the old crontab reviewed the night at midnight
    and recorded nothing. Finding no lock, the worker reviewed every scenario again."""
    day = SJ.run_day()
    _crontab_report(watch.report_dir, datetime.now(timezone.utc), SECOND, OWNED)
    assert SJ.run_jobs([SJ.JOB_LIVING_REVIEW], day) == {SJ.JOB_LIVING_REVIEW: True}
    assert watch.calls == [], "the worker reviewed again a night the crontab had reviewed"
    assert SJ._done[SJ.JOB_LIVING_REVIEW] == day
    runs = {r["scenario_id"]: r for r in _runs("living_review")}
    assert set(runs) == {SECOND, OWNED}
    for r in runs.values():
        assert (r["triggered_by"], r["scheduled"], r["run_day"], r["new_papers"]) == ("cron", True, day, 2)
        assert r["detail"]["seeded_from"] == "living_review_last_run.json"
    assert runs[SECOND]["state"] == "done" and runs[OWNED]["state"] == "partial"
    assert SECRET not in json.dumps(runs[OWNED], default=str)
    # A restart later the same day: the day has its runs, nothing runs again.
    SJ._done.clear()
    assert SJ.run_jobs([SJ.JOB_LIVING_REVIEW], day) == {SJ.JOB_LIVING_REVIEW: True}
    assert watch.calls == []


def test_the_first_look_runs_a_night_the_crontab_did_not_review(watch):
    """The report is of yesterday (the crontab failed, as it did for days): the day is run."""
    _crontab_report(watch.report_dir, datetime.now(timezone.utc) - timedelta(days=1, minutes=5), SECOND, OWNED)
    assert SJ.run_jobs([SJ.JOB_LIVING_REVIEW], SJ.run_day()) == {SJ.JOB_LIVING_REVIEW: True}
    assert sorted(c[0] for c in watch.calls) == [SECOND, OWNED]
    assert {r["triggered_by"] for r in _runs("living_review")} == {"worker"}


def test_a_later_restart_keeps_the_catch_up(watch, engine):
    """Once the schedule has runs, a report of today is not read: a review missed while the
    API was down runs at its first look, under the day's locks."""
    day = SJ.run_day()
    with engine.begin() as c:
        c.execute(text("INSERT INTO scheduled_job_run (job, scenario_id, run_day, scheduled, triggered_by, state) "
                       "VALUES ('living_review', :s, :d, TRUE, 'worker', 'done')"),
                  {"s": SECOND, "d": day - timedelta(days=1)})
    _crontab_report(watch.report_dir, datetime.now(timezone.utc), SECOND, OWNED)
    assert SJ.run_jobs([SJ.JOB_LIVING_REVIEW], day) == {SJ.JOB_LIVING_REVIEW: True}
    assert sorted(c[0] for c in watch.calls) == [SECOND, OWNED]


def test_the_first_look_at_the_monitor_and_the_digests_waits_for_their_next_hour(engine, monkeypatch):
    monkeypatch.setenv("MODEL_MONITOR_SCHEDULE_AT", "06:00")
    monkeypatch.setenv("ALERT_DIGESTS_SCHEDULE_AT", "07:10")
    monkeypatch.setattr(SJ, "_done", {})
    ran: list[str] = []
    monkeypatch.setattr(SJ, "_RUNNERS", {job: (lambda d, job=job: ran.append(job) or True)
                                         for job in (SJ.JOB_MODEL_MONITOR, SJ.JOB_ALERT_DIGESTS)})
    day = date(2026, 11, 6)

    def at(h: int, m: int) -> datetime:
        return datetime(2026, 11, 6, h, m, tzinfo=SJ.geneva())

    jobs = [SJ.JOB_MODEL_MONITOR, SJ.JOB_ALERT_DIGESTS]
    # Deployed at 10:00: both hours passed hours ago, and nothing of them was ever recorded.
    assert SJ.run_jobs(jobs, day, now=at(10, 0)) == {j: True for j in jobs}
    assert ran == [] and SJ._done == {j: day for j in jobs}
    # Deployed at 07:30: the digests' hour is 20 minutes old, the monitor's an hour and a half.
    SJ._done.clear()
    SJ.run_jobs(jobs, day, now=at(7, 30))
    assert ran == [SJ.JOB_ALERT_DIGESTS]
    # Once a job has a run, a restart at 10:00 catches up the day it missed.
    with engine.begin() as c:
        c.execute(text("INSERT INTO scheduled_job_run (job, scenario_id, run_day, scheduled, triggered_by, state) "
                       "VALUES ('model_monitor', 'x', :d, TRUE, 'worker', 'done')"), {"d": day - timedelta(days=1)})
    SJ._done.clear()
    ran.clear()
    SJ.run_jobs(jobs, day, now=at(10, 0))
    assert ran == [SJ.JOB_MODEL_MONITOR]


# ── A lock that cannot be read ───────────────────────────────────────────────

def test_a_lock_that_cannot_be_read_leaves_the_day_to_the_next_look(watch, monkeypatch):
    """The claim of a lock failed (the database did not answer): nothing ran, and the day was
    marked done all the same, so the digests, the monitor or a scenario's review skipped it."""
    real_claim = SJ.claim_day

    def no_lock(*a, **k):
        raise RuntimeError("database gone")

    monkeypatch.setattr(SJ, "claim_day", no_lock)
    sent: list = []
    patch_app(monkeypatch, "_process_alert_digests", lambda *a, **k: sent.append(1) or {"status": "sent"})
    monitored: list = []
    monkeypatch.setattr(MT, "scenarios_with_an_active_model", lambda: [MON])
    monkeypatch.setattr(MT, "compute_and_store_monitor", lambda sid, **k: monitored.append(sid) or {})
    day = SJ.run_day()
    assert SJ.living_review_day(day) is False
    assert SJ.alert_digests_day(day) is False
    assert SJ.model_monitor_day(day) is False
    assert (watch.calls, sent, monitored) == ([], [], [])
    # The crontab's run says so by its exit code; the worker's look leaves the three to the next.
    assert L.run_once(user_scenarios=True, triggered_by="cron") == L.RC_RETRY
    jobs = [SJ.JOB_LIVING_REVIEW, SJ.JOB_MODEL_MONITOR, SJ.JOB_ALERT_DIGESTS]
    assert SJ.run_jobs(jobs, day) == {j: False for j in jobs}
    assert SJ._done == {}
    # The list of models unreadable is the same: the next look.
    def no_models():
        raise RuntimeError("database gone")
    monkeypatch.setattr(MT, "scenarios_with_an_active_model", no_models)
    assert SJ.model_monitor_day(day) is False
    # The database back, the next look does the day.
    monkeypatch.setattr(SJ, "claim_day", real_claim)
    assert SJ.living_review_day(day) is True
    assert sorted(c[0] for c in watch.calls) == [SECOND, OWNED]


# ── The status the Alerts tab reads ──────────────────────────────────────────

def test_the_status_route_says_the_last_run_the_next_and_why_not(watch, monkeypatch):
    c = _client()
    before = c.get(f"/user-scenarios/{OWNED}/living-review/status?lang=en")
    assert before.status_code == 200, before.text
    assert before.json()["covered"] is True and before.json()["last_run"] is None
    assert before.json()["next_run_at"] is None, "the worker is off in the tests: no next run to promise"

    monkeypatch.setenv("ENRICHMENT_WORKER_ON_STARTUP", "1")
    SJ.living_review_day(SJ.run_day())
    body = c.get(f"/user-scenarios/{OWNED}/living-review/status?lang=en").json()
    last = body["last_run"]
    assert (last["state"], last["triggered_by"], last["new_papers"], last["linked"]) == ("done", "worker", 2, 2)
    assert last["started_at"] and last["finished_at"] and last["error"] is None
    assert body["schedule"]["at"] == "00:00" and body["schedule"]["timezone"] == "Europe/Zurich"
    assert body["schedule"]["days"] == 7 and body["schedule"]["enabled"] is True
    # Today's is done: the next is tomorrow at midnight in Geneva.
    nxt = datetime.fromisoformat(body["next_run_at"]).astimezone(SJ.geneva())
    assert nxt.date() == SJ.run_day() + timedelta(days=1) and (nxt.hour, nxt.minute) == (0, 0)
    assert [r["id"] for r in body["runs"]] == [last["id"]]
    assert "alerts" in body and body["alerts"]["schedule"]["job"] == "alert_digests"

    second = c.get(f"/user-scenarios/{SECOND}/living-review/status").json()
    assert second["covered"] is True and second["last_run"]["scenario_id"] == SECOND

    unowned = c.get(f"/user-scenarios/{UNOWNED}/living-review/status?lang=en").json()
    assert unowned["covered"] is False and unowned["reason"] == "no_owner"
    assert "subscribe" in unowned["reason_text"] and unowned["next_run_at"] is None
    assert c.get("/user-scenarios/usr-sj-nobody/living-review/status").status_code == 404


# ── The alert digests ────────────────────────────────────────────────────────

def test_the_digests_go_once_a_day_whoever_asks_first(engine, monkeypatch):
    calls: list = []

    def digests(sid, dry_run, respect_frequency):
        calls.append(dry_run)
        return {"status": "sent", "subscriptions": 2, "processed": 2, "sent": 1, "dry_run": dry_run,
                "smtp_configured": True,
                "results": [{"email": "a@example.org", "scenario_id": OWNED, "new": 4, "sent": True},
                            {"email": "b@example.org", "scenario_id": OWNED, "skipped": "not_due"}]}

    patch_app(monkeypatch, "_process_alert_digests", digests)
    c = _client()
    # The old cron's call (the runbook's wrapper): the day's lock, then the digests.
    first = c.post("/alerts/run-digests?dry_run=false", headers=KEY)
    assert first.status_code == 200 and first.json()["status"] == "sent"
    assert c.post("/alerts/run-digests?dry_run=false", headers=KEY).json()["status"] == "already_ran_today"
    # The worker after it finds the day done.
    SJ.alert_digests_day(SJ.run_day())
    assert calls == [False]
    (run,) = _runs("alert_digests")
    assert (run["scenario_id"], run["triggered_by"], run["state"], run["new_papers"]) == ("*", "cron", "done", 4)
    assert run["detail"]["sent"] == 1
    # A dry run takes no lock and writes nothing; force=true sends the due ones again, by hand.
    assert c.post("/alerts/run-digests?dry_run=true", headers=KEY).json()["status"] == "sent"
    assert c.post("/alerts/run-digests?force=true", headers=KEY).json()["status"] == "sent"
    assert calls == [False, True, False]
    assert [(r["triggered_by"], r["scheduled"]) for r in _runs("alert_digests")] == [("cron", True), ("manual", False)]


def test_the_worker_sends_the_digests_when_no_cron_did(engine, monkeypatch):
    patch_app(monkeypatch, "_process_alert_digests", lambda sid, dry_run, respect_frequency: {
        "status": "not_configured", "subscriptions": 1, "processed": 1, "sent": 0, "smtp_configured": False,
        "results": [{"email": "a@example.org", "scenario_id": OWNED, "new": 3, "sent": False,
                     "reason": "smtp_not_configured"}]})
    SJ.alert_digests_day(SJ.run_day())
    (run,) = _runs("alert_digests")
    # Nothing went out, and the record says why instead of a silent "done".
    assert run["triggered_by"] == "worker" and run["state"] == "partial" and run["new_papers"] == 0
    assert "SMTP is not configured" in run["error"]


def test_a_failed_digest_run_is_recorded(engine, monkeypatch):
    def down(*a, **k):
        raise RuntimeError("database gone")
    patch_app(monkeypatch, "_process_alert_digests", down)
    SJ.alert_digests_day(SJ.run_day())
    (run,) = _runs("alert_digests")
    assert run["state"] == "error" and "database gone" in run["error"] and run["finished_at"]


# ── The owner's monitor ──────────────────────────────────────────────────────

def test_the_admin_monitor_shows_the_schedule_of_the_whole_server(watch, monkeypatch):
    from api import admin
    monkeypatch.setattr(admin, "_monitor_cache", {"at": 0.0, "payload": None})
    SJ.living_review_day(SJ.run_day())
    patch_app(monkeypatch, "_process_alert_digests", lambda *a, **k: {"status": "error", "error": "smtp down"})
    SJ.alert_digests_day(SJ.run_day())
    sched = admin.monitor_payload()["scheduled"]
    jobs = {j["job"]: j for j in sched["jobs"]}
    assert set(jobs) == {"living_review", "article_notices", "forecasts", "alert_digests", "model_monitor"}
    assert jobs["living_review"]["today"] == {"done": 2} and jobs["living_review"]["new_papers_today"] == 4
    assert jobs["living_review"]["last_run"]["state"] == "done"
    assert jobs["alert_digests"]["today"] == {"error": 1}
    assert [f["job"] for f in sched["failures"]] == ["alert_digests"]
    assert sched["failures"][0]["error"] == "smtp down"


# ── Item 10: the monitor of a model, stored once a day ───────────────────────

MON = "usr-sj-monitor"


@pytest.fixture
def model(db_conn, tmp_path, engine):
    import joblib
    import numpy as np
    import pandas as pd

    import model_trainer as mt
    rng = np.random.RandomState(1)
    n = 120
    df = pd.DataFrame({"temp": rng.normal(20, 5, n), "rain": rng.gamma(2, 2, n)})
    df["calls"] = 100 + 3 * df["temp"] + rng.normal(0, 4, n)
    spec = {"outcome": {"task_type": "regression", "machine_name": "calls", "name": "Calls"},
            "features": [{"machine_name": "temp", "dtype": "float"}, {"machine_name": "rain", "dtype": "float"}],
            "algorithm": {"family": "linear_regression", "metric": "rmse", "cv": {"strategy": "kfold", "folds": 3}}}
    res = mt.train_model(df, spec, n_trials=2)
    artifact = tmp_path / "artifact.joblib"
    joblib.dump(res.pop("pipeline"), artifact)
    csv = tmp_path / "data.csv"
    df.to_csv(csv, index=False)
    summary = {"features_used": res["features_used"], "target": res["target"], "classes": None}
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query) VALUES (%s, 'Monitor', 'calls')", (MON,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, variables_json) VALUES (%s, %s)",
                    (MON, json.dumps({"model_spec": spec})))
        cur.execute("INSERT INTO scenario_model_dataset (scenario_id, filename, stored_path, is_active)"
                    " VALUES (%s, 'data.csv', %s, TRUE)", (MON, str(csv)))
        cur.execute("INSERT INTO scenario_model_run (scenario_id, status, family, task_type, metric,"
                    " metrics_json, summary_json, artifact_path, is_active)"
                    " VALUES (%s, 'done', 'linear_regression', 'regression', 'rmse', '{\"rmse\": 4.1}', %s, %s, TRUE)"
                    " RETURNING id", (MON, json.dumps(summary), str(artifact)))
        run_id = cur.fetchone()[0]
    return types.SimpleNamespace(sid=MON, run_id=run_id)


def _monitor_rows() -> list[dict]:
    with main.engine.connect() as c:
        return [dict(r) for r in c.execute(text(
            "SELECT * FROM model_monitor_runs WHERE scenario_id = :s ORDER BY id"), {"s": MON}).mappings().all()]


def test_the_monitor_is_stored_served_with_its_date_and_computed_only_by_the_worker_or_the_post(model, monkeypatch):
    c = _client()
    first = c.get(f"/scenarios/{MON}/model/monitor?lang=en", headers=KEY)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["status"] == "ready" and isinstance(body["value"], float)
    assert body["stored"] is True and body["triggered_by"] == "first_read"
    (row,) = _monitor_rows()
    assert row["model_run_id"] == model.run_id and row["status"] == "ready"
    assert datetime.fromisoformat(body["computed_at"]) == row["computed_at"]
    assert body["generated_at"] == body["computed_at"], "the date of the computation, not of the viewing"
    assert body["model"]["run_id"] == model.run_id and row["metrics_json"]["value"] == body["value"]
    assert [h["id"] for h in body["history"]] == [row["id"]]

    # Opening the page again serves the stored run: no computation, the same date.
    real = MT._monitor_compute

    def _never(*a, **k):
        raise AssertionError("a read computed the monitor again")

    monkeypatch.setattr(MT, "_monitor_compute", _never)
    again = c.get(f"/scenarios/{MON}/model/monitor?lang=en", headers=KEY).json()
    assert again["computed_at"] == body["computed_at"] and again["monitor_run_id"] == body["monitor_run_id"]
    assert len(_monitor_rows()) == 1
    monkeypatch.setattr(MT, "_monitor_compute", real)

    # "Run now": a new stored run, by hand. Without the key, refused.
    assert c.post(f"/scenarios/{MON}/model/monitor/run").status_code == 401
    now = c.post(f"/scenarios/{MON}/model/monitor/run?lang=en", headers=KEY)
    assert now.status_code == 200, now.text
    assert now.json()["triggered_by"] == "manual" and now.json()["stored"] is True
    assert now.json()["computed_at"] > body["computed_at"]
    assert len(now.json()["history"]) == 2

    # The worker: once a day, under the day's lock.
    monkeypatch.setenv("SCHEDULED_JOBS_ENABLED", "1")
    assert SJ.model_monitor_day(SJ.run_day()) is True
    assert SJ.model_monitor_day(SJ.run_day()) is True
    rows = _monitor_rows()
    assert [r["triggered_by"] for r in rows] == ["first_read", "manual", "worker"]
    (sched,) = _runs("model_monitor")
    assert (sched["scenario_id"], sched["state"], sched["triggered_by"]) == (MON, "done", "worker")
    assert sched["detail"]["monitor_run_id"] == rows[-1]["id"]
    served = c.get(f"/scenarios/{MON}/model/monitor?lang=en", headers=KEY).json()
    assert served["triggered_by"] == "worker" and served["monitor_run_id"] == rows[-1]["id"]
    assert [h["triggered_by"] for h in served["history"]] == ["first_read", "manual", "worker"]


def test_a_retrained_model_gets_its_own_first_monitor(model, engine):
    c = _client()
    c.get(f"/scenarios/{MON}/model/monitor", headers=KEY)
    with engine.begin() as conn:
        conn.execute(text("UPDATE scenario_model_run SET is_active = FALSE WHERE scenario_id = :s"), {"s": MON})
        new_id = conn.execute(text(
            "INSERT INTO scenario_model_run (scenario_id, status, family, task_type, metric, metrics_json,"
            " summary_json, artifact_path, is_active) SELECT scenario_id, status, family, task_type, metric,"
            " metrics_json, summary_json, artifact_path, TRUE FROM scenario_model_run WHERE id = :r RETURNING id"),
            {"r": model.run_id}).scalar()
    body = c.get(f"/scenarios/{MON}/model/monitor", headers=KEY).json()
    assert body["model"]["run_id"] == new_id and body["triggered_by"] == "first_read"
    assert [r["model_run_id"] for r in _monitor_rows()] == [model.run_id, new_id]
    assert len(body["history"]) == 2, "the history keeps the runs of the model before"


def test_a_stored_monitor_is_served_in_the_reader_s_language(model, engine):
    c = _client()
    with engine.begin() as conn:
        conn.execute(text("UPDATE scenario_model_dataset SET is_active = FALSE WHERE scenario_id = :s"), {"s": MON})
    en = c.get(f"/scenarios/{MON}/model/monitor?lang=en", headers=KEY).json()
    fr = c.get(f"/scenarios/{MON}/model/monitor?lang=fr", headers=KEY).json()
    assert en["status"] == fr["status"] == "unavailable" and en["monitor_run_id"] == fr["monitor_run_id"]
    assert (en["status_label"], en["message"]) == ("No data", "No dataset connected.")
    assert (fr["status_label"], fr["message"]) == ("Aucune donnée", "Aucun dataset branché.")
    assert len(_monitor_rows()) == 1


def test_a_scenario_without_a_model_stores_nothing(engine):
    c = _client()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO user_scenarios (id, name, query) VALUES (:s, 'No model', 'x')"), {"s": MON})
    body = c.get(f"/scenarios/{MON}/model/monitor?lang=en", headers=KEY).json()
    assert body["status"] == "unavailable" and body["status_label"] == "Model not trained"
    assert body["stored"] is False and body["computed_at"] is None and body["history"] == []
    assert c.post(f"/scenarios/{MON}/model/monitor/run", headers=KEY).json()["stored"] is False
    assert _monitor_rows() == []
    assert MT.scenarios_with_an_active_model() == []


def test_a_monitor_payload_with_nan_is_stored():
    clean = MT._clean_for_json({"value": float("nan"), "bands": {"orange": float("inf"), "red": 2.0},
                                "x": [1, float("-inf")]})
    assert clean == {"value": None, "bands": {"orange": None, "red": 2.0}, "x": [1, None]}
    json.dumps(clean, allow_nan=False)
