"""The jobs the API runs by itself once a day, at an hour of Geneva, each run locked and
recorded in the database.

The living review ran from the server's root crontab, outside the repository, and stopped
silently once: the system `python3` had no `fastapi`, every night ended on an import error in
a log nobody read, and nobody noticed until November 2026 (docs/ops-runbook.md, section 25).
The alert digests ran from /etc/cron.d at 07:10. Both are now run by the API's own background
worker (`run_due_jobs`, called by `schema_boot._enrichment_cycle` like
`resume_requested_extractions`), and so are the daily monitor of each trained model
(`model_monitor_runs`, api/model_training.py) and the day of each forecast (its feeds, its
run, its scores on past seasons once a week; api/forecasts.py).

Every run is a row of `scheduled_job_run`: its start and end, who ran it (`triggered_by`: the
worker, the crontab while it remains, or someone by hand), what it found and its error. A run
of the schedule is also the lock of its day: a unique partial index admits one such row per
(job, scenario, day in Geneva), so the first to insert it runs and any other (a second API
process, a restart, the old crontab) finds it and skips. A run whose process died is read
`interrupted` and taken again the same day, up to SCHEDULED_MAX_ATTEMPTS times.

The living review is PubMed alone every night, and once a week (LIVING_REVIEW_FULL_SEARCH_DAY,
Sunday by default, at its hour) each review's full federated search (`full_search_due`).

The retractions published against articles are copied from Crossref every night (api/notices.py).

The hours: LIVING_REVIEW_SCHEDULE_AT, ARTICLE_NOTICES_SCHEDULE_AT, FORECASTS_SCHEDULE_AT, ALERT_DIGESTS_SCHEDULE_AT and
MODEL_MONITOR_SCHEDULE_AT ("HH:MM" in Geneva, or "off"); SCHEDULED_JOBS_ENABLED=0 stops them
all (the tests do). A job
is due from its hour to the end of its day: an API that was down at that hour runs it at its
first look afterwards. Except on the first look ever at a job (no run of it recorded, the day
of the deploy that brings the schedule, `first_look`): the living review the old crontab ran
that night is recorded from its report instead of run again, and the other jobs, when their
hour passed more than FIRST_LOOK_GRACE_H hours before, wait for their next hour.

Every string of a run's record (its error, its detail) goes through `redact_keys`, on the way
in and on the way out: the error of a search names its URL, and NCBI's carries `api_key=`.
"""
from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from typing import Any, Callable

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text

from .core import _msg, app, engine, logger, redact_keys, redact_keys_in, require_api_key

JOB_LIVING_REVIEW = "living_review"
JOB_ALERT_DIGESTS = "alert_digests"
JOB_MODEL_MONITOR = "model_monitor"
#: The day of every active forecast (api/forecasts.py): its feeds, its run, and its scores on
#: past seasons when they are a week old.
JOB_FORECASTS = "forecasts"
#: The retractions and corrections published since the last look (api/notices.py).
JOB_NOTICES = "article_notices"
#: In the order a look runs them: the digests carry what the night's living review brought.
JOBS = (JOB_LIVING_REVIEW, JOB_NOTICES, JOB_FORECASTS, JOB_MODEL_MONITOR, JOB_ALERT_DIGESTS)
#: "HH:MM" in Geneva when each job runs, unless its variable says otherwise. Midnight is the
#: hour of the old crontab line, 07:10 that of /etc/cron.d/literev-alerts. The forecasts run
#: before the day's work starts, once the night's feeds are out.
SCHEDULE_DEFAULTS = {JOB_LIVING_REVIEW: "00:00", JOB_NOTICES: "04:00", JOB_FORECASTS: "05:40", JOB_MODEL_MONITOR: "06:00",
                     JOB_ALERT_DIGESTS: "07:10"}
SCHEDULE_TIMEZONE = "Europe/Zurich"
#: The `scenario_id` of a job of the whole server (the alert digests).
SERVER_WIDE = "*"
#: Who may start a run: the first two are the schedule's, and take the day's lock.
SCHEDULED_TRIGGERS = ("worker", "cron")
TRIGGERS = SCHEDULED_TRIGGERS + ("manual",)
#: How often the worker looks for a due job (its cycle is 30 s).
LOOK_EVERY_S = 60
#: Times a run of the day cut by its process's death is taken again the same day.
SCHEDULED_MAX_ATTEMPTS = 3
#: A run still `running` after this many hours, on another host, is read interrupted.
STALE_RUNNING_H = 12
#: Days of runs kept: the history of a scenario's watch over a year and more.
KEEP_DAYS = 400
#: The first look ever at a job with no run recorded here (the deploy that brings the
#: schedule, in the middle of a day): a job whose hour passed more than this many hours
#: before waits for its next hour instead of running at once. Later restarts, once a job has
#: runs, keep the catch-up: a job missed while the API was down runs at its first look.
FIRST_LOOK_GRACE_H = 1
ERROR_CHARS = 500
#: The length of a search's query kept in a run's detail: a whole PubMed strategy.
QUERY_CHARS = 4000
#: The days a scheduled living review reads back, as the crontab line did (`--days 7`): run
#: every day, a week of overlap absorbs a late indexing, and the ingest adds no duplicate.
DEFAULT_LIVING_REVIEW_DAYS = 7
#: The states a run can be in. `partial`: it ended, with some of its work failed (a search, an
#: email), said in `error`.
STATES = ("running", "done", "partial", "error", "interrupted")


# ── The schedule ──────────────────────────────────────────────────────────────

def scheduling_enabled() -> bool:
    """SCHEDULED_JOBS_ENABLED, on unless it says 0. Read at each look."""
    return (os.getenv("SCHEDULED_JOBS_ENABLED") or "1").strip().lower() not in ("0", "false", "no", "off")


def _worker_flag() -> bool:
    """The background worker runs in this deployment (ENRICHMENT_WORKER_ON_STARTUP): without
    it, nothing looks at the schedule."""
    return (os.getenv("ENRICHMENT_WORKER_ON_STARTUP") or "1").strip().lower() not in ("0", "false", "no", "off")


def schedule_runs_here() -> bool:
    """Whether this deployment runs the schedule at all: the worker is on, and the schedule too."""
    return scheduling_enabled() and _worker_flag()


def _schedule_setting(job: str) -> str | None:
    """The job's variable, read by its literal name (the .env.example test reads the code)."""
    if job == JOB_LIVING_REVIEW:
        return os.getenv("LIVING_REVIEW_SCHEDULE_AT")
    if job == JOB_ALERT_DIGESTS:
        return os.getenv("ALERT_DIGESTS_SCHEDULE_AT")
    if job == JOB_MODEL_MONITOR:
        return os.getenv("MODEL_MONITOR_SCHEDULE_AT")
    if job == JOB_FORECASTS:
        return os.getenv("FORECASTS_SCHEDULE_AT")
    if job == JOB_NOTICES:
        return os.getenv("ARTICLE_NOTICES_SCHEDULE_AT")
    return None


_HHMM = re.compile(r"(\d{1,2})(?::(\d{2}))?")


def parse_hhmm(raw: str | None) -> tuple[int, int] | None:
    """"07:10" -> (7, 10), "6" -> (6, 0), "off" -> None; anything else raises ValueError. Pure."""
    value = (raw or "").strip().lower()
    if value in ("off", "none", "disabled", "never"):
        return None
    m = _HHMM.fullmatch(value)
    if not m:
        raise ValueError(f"not an hour: {raw!r}")
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError(f"not an hour: {raw!r}")
    return h, mi


def schedule_of(job: str) -> tuple[int, int] | None:
    """(hour, minute) in Geneva when `job` runs, or None when it is off. A value that is not an
    hour falls back to the default, with a warning."""
    raw = (_schedule_setting(job) or "").strip() or SCHEDULE_DEFAULTS[job]
    try:
        return parse_hhmm(raw)
    except ValueError:
        logger.warning(f"scheduled jobs: {job} hour {raw!r} is not HH:MM; using {SCHEDULE_DEFAULTS[job]}")
        return parse_hhmm(SCHEDULE_DEFAULTS[job])


def geneva():
    """The zone of the schedule: Geneva's (Europe/Zurich), or UTC on a host with no zone data."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(SCHEDULE_TIMEZONE)
    except Exception:                                        # noqa: BLE001 - no tz database
        return timezone.utc


def geneva_now(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(geneva())


def run_day(now: datetime | None = None) -> date:
    """The day a run belongs to: its date in Geneva."""
    return geneva_now(now).date()


def slot_at(job: str, day: date) -> datetime | None:
    """When `job` is due on `day`, aware, or None when it is off."""
    at = schedule_of(job)
    if at is None:
        return None
    return datetime.combine(day, dtime(at[0], at[1]), tzinfo=geneva())


def is_due(job: str, now: datetime | None = None) -> bool:
    """Has the job's hour come today in Geneva? It stays due until the day ends."""
    g = geneva_now(now)
    slot = slot_at(job, g.date())
    return slot is not None and g >= slot


def next_run_at(job: str, *, ran_today: bool, now: datetime | None = None) -> datetime | None:
    """When the schedule runs `job` next: today's hour while it has not come, or while today's
    run has not happened (then it is due now and the worker takes it at its next look);
    tomorrow's otherwise. None when the schedule does not run here or the job is off."""
    if not schedule_runs_here():
        return None
    g = geneva_now(now)
    today = slot_at(job, g.date())
    if today is None:
        return None
    if g < today or not ran_today:
        return today
    return slot_at(job, g.date() + timedelta(days=1))


def living_review_days() -> int:
    """LIVING_REVIEW_SCHEDULE_DAYS: the window, in days, of a scheduled living review."""
    try:
        return max(1, int(os.getenv("LIVING_REVIEW_SCHEDULE_DAYS") or DEFAULT_LIVING_REVIEW_DAYS))
    except (TypeError, ValueError):
        return DEFAULT_LIVING_REVIEW_DAYS


# ── The weekly full search of the living review ──────────────────────────────
# The nightly pass sends PubMed alone (living_review_scheduler.living_pubmed_query): cheap, no
# quota. Once a week the same run sends each watched review its FULL federated search instead,
# the job a "relaunch the search" of that review runs (`_launch_populate_job`): every source of
# its plan, the library's dedupe, the links, their scores (owner's decision, December 2026).

#: The weekday names LIVING_REVIEW_FULL_SEARCH_DAY reads, Monday first (datetime.weekday()).
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
#: The default day of the weekly full search: Sunday, the quietest night, at the watch's hour
#: (LIVING_REVIEW_SCHEDULE_AT), so that Monday's digests carry what it found.
DEFAULT_FULL_SEARCH_DAY = "sun"
#: The nightly backup (scripts/systemd/literev-backup.timer, 02:30 UTC, about twelve minutes
#: of pg_dump): no weekly search runs then. A search started less than BACKUP_LEAD_MIN minutes
#: before it would still be federating when it starts, so it waits for its end too.
BACKUP_WINDOW_UTC = ((2, 30), (2, 50))
BACKUP_LEAD_MIN = 45


#: The first Sunday the weekly search runs: the owner chose (25 December 2026) that it waits for
#: the Sunday after its deploy. Every watched review was "due" from a Sunday before the search
#: existed, and all of them would have run on the first night.
FULL_SEARCH_FROM = date(2026, 12, 27)


def full_search_weekday() -> int | None:
    """LIVING_REVIEW_FULL_SEARCH_DAY: the weekday (0 = Monday) of the weekly full search, or None
    when it says "off" (the nightly PubMed pass alone, as before). A value that is not a day
    falls back to the default, with a warning."""
    raw = (os.getenv("LIVING_REVIEW_FULL_SEARCH_DAY") or "").strip().lower() or DEFAULT_FULL_SEARCH_DAY
    if raw in ("off", "none", "never", "disabled", "0"):
        return None
    if raw[:3] in WEEKDAYS:
        return WEEKDAYS.index(raw[:3])
    logger.warning(f"scheduled jobs: LIVING_REVIEW_FULL_SEARCH_DAY {raw!r} is not a day; "
                   f"using {DEFAULT_FULL_SEARCH_DAY}")
    return WEEKDAYS.index(DEFAULT_FULL_SEARCH_DAY)


def last_full_search_day(day: date, weekday: int | None) -> date | None:
    """The latest day, on or before `day`, that is the weekly full search's: None when it is off.
    Pure."""
    if weekday is None:
        return None
    return day - timedelta(days=(day.weekday() - weekday) % 7)


def full_search_due(last_search_at: Any, day: date, weekday: int | None,
                    since: date | None = None) -> bool:
    """Does a review whose last full search (a relaunch by hand or a weekly watch: the PRISMA
    card's `computed_at`) ran at `last_search_at` owe one on `day`? Yes when the weekly day has
    come, on or before `day`, since that search: so a Sunday the API was down, or one deferred
    (a pipeline running, the brake on), is caught up on the next night, and a review searched by
    hand since the last weekly day is not searched again. Never when the weekly search is off.
    A weekly day before `since` owes nothing (FULL_SEARCH_FROM). Pure: `last_search_at` is an
    ISO string, a datetime or None (never searched: due)."""
    slot = last_full_search_day(day, weekday)
    if slot is None or (since is not None and slot < since):
        return False
    if last_search_at in (None, ""):
        return True
    try:
        at = last_search_at if isinstance(last_search_at, datetime) else datetime.fromisoformat(str(last_search_at))
    except (TypeError, ValueError):
        return True
    return run_day(at) < slot


def backup_window_wait_s(now: datetime | None = None) -> float:
    """Seconds a weekly search must wait before it starts, so that it never federates during
    the nightly backup: from BACKUP_LEAD_MIN minutes before the window to its end, the time
    left to that end; 0 otherwise. Pure."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    (h0, m0), (h1, m1) = BACKUP_WINDOW_UTC
    for base in (now.date() - timedelta(days=1), now.date()):
        start = datetime.combine(base, dtime(h0, m0), tzinfo=timezone.utc)
        end = datetime.combine(base, dtime(h1, m1), tzinfo=timezone.utc)
        if start - timedelta(minutes=BACKUP_LEAD_MIN) <= now < end:
            return (end - now).total_seconds()
    return 0.0


def job_schedule(job: str) -> dict[str, Any]:
    """The schedule of a job as the screens show it."""
    at = schedule_of(job)
    return {"job": job, "at": f"{at[0]:02d}:{at[1]:02d}" if at else None,
            "timezone": SCHEDULE_TIMEZONE, "enabled": schedule_runs_here() and at is not None}


# ── The lock and the record ──────────────────────────────────────────────────

def _host() -> str:
    try:
        return socket.gethostname()[:120]
    except Exception:                                        # noqa: BLE001
        return "?"


def pid_alive(pid: Any) -> bool:
    """Does process `pid` exist on this host? Our own process does."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                                          # alive, another user's
    except OSError:
        return False
    return True


_CLAIM_SQL = """
    INSERT INTO scheduled_job_run (job, scenario_id, run_day, scheduled, triggered_by, state, host, pid)
    VALUES (:job, :sid, :day, TRUE, :by, 'running', :host, :pid)
    ON CONFLICT (job, scenario_id, run_day) WHERE scheduled DO NOTHING
    RETURNING id
"""
_RETAKE_SQL = """
    UPDATE scheduled_job_run
       SET state = 'running', triggered_by = :by, started_at = NOW(), finished_at = NULL,
           error = NULL, new_papers = NULL, linked = NULL, detail = NULL,
           host = :host, pid = :pid, attempts = attempts + 1
     WHERE job = :job AND scenario_id = :sid AND run_day = :day AND scheduled
       AND state = 'interrupted' AND attempts < :max
    RETURNING id
"""


def claim_day(job: str, scenario_id: str, *, triggered_by: str, day: date | None = None) -> int | None:
    """Take the day's lock of `job` for `scenario_id`: the id of the run row, written
    `running`, or None when the day already has its run (done, failed, running elsewhere). A
    run of the day cut by its process's death is taken again, up to SCHEDULED_MAX_ATTEMPTS.
    Raises on a database error."""
    params = {"job": job, "sid": scenario_id, "day": day or run_day(), "by": triggered_by,
              "host": _host(), "pid": os.getpid()}
    with engine.begin() as c:
        rid = c.execute(text(_CLAIM_SQL), params).scalar()
        if rid is None:
            rid = c.execute(text(_RETAKE_SQL), {**params, "max": SCHEDULED_MAX_ATTEMPTS}).scalar()
    return int(rid) if rid is not None else None


def open_run(job: str, scenario_id: str, *, triggered_by: str = "manual",
             day: date | None = None) -> int | None:
    """The row of a run outside the schedule (someone asked for it): recorded, never locked."""
    with engine.begin() as c:
        rid = c.execute(text("""
            INSERT INTO scheduled_job_run (job, scenario_id, run_day, scheduled, triggered_by, state, host, pid)
            VALUES (:job, :sid, :day, FALSE, :by, 'running', :host, :pid) RETURNING id
        """), {"job": job, "sid": scenario_id, "day": day or run_day(), "by": triggered_by,
               "host": _host(), "pid": os.getpid()}).scalar()
    return int(rid) if rid is not None else None


def _stored_detail(detail: Any) -> str | None:
    """The detail of a run as it is stored: JSON, with no key in any of its strings. It copies
    the error of each search, and the error of a request names its URL, with `api_key=` in
    it (NCBI, OpenAlex): `redact_keys` on every string, as on the `error` column."""
    if detail is None:
        return None
    return json.dumps(redact_keys_in(json.loads(json.dumps(detail, ensure_ascii=False, default=str))),
                      ensure_ascii=False)


def finish_run(run_id: int | None, *, state: str, new_papers: int | None = None,
               linked: int | None = None, error: str | None = None,
               detail: dict | None = None) -> None:
    """Write the end of a run. Never raises: the work is done, its record is best effort."""
    if run_id is None:
        return
    try:
        with engine.begin() as c:
            c.execute(text("""
                UPDATE scheduled_job_run
                   SET state = :state, finished_at = NOW(), new_papers = :new, linked = :linked,
                       error = :error, detail = CAST(:detail AS jsonb)
                 WHERE id = :id
            """), {"id": int(run_id), "state": state if state in STATES else "done",
                   "new": None if new_papers is None else int(new_papers),
                   "linked": None if linked is None else int(linked),
                   "error": redact_keys(error)[:ERROR_CHARS] if error else None,
                   "detail": _stored_detail(detail)})
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"scheduled run {run_id}: end not recorded ({e})")


def settle_dead_runs() -> int:
    """`running` rows whose process is gone become `interrupted`: those of this host whose
    process no longer exists, and any running for more than STALE_RUNNING_H hours. The next
    look of the same day takes them again. Returns how many. Never raises."""
    try:
        host = _host()
        with engine.connect() as c:
            rows = c.execute(text("SELECT id, host, pid FROM scheduled_job_run WHERE state = 'running'")).all()
        dead = [int(r[0]) for r in rows if r[1] == host and not pid_alive(r[2])]
        with engine.begin() as c:
            n = c.execute(text("""
                UPDATE scheduled_job_run
                   SET state = 'interrupted', finished_at = NOW(),
                       error = COALESCE(error, 'the process that ran it stopped before its end')
                 WHERE state = 'running'
                   AND (id = ANY(CAST(:dead AS bigint[]))
                        OR started_at < NOW() - make_interval(hours => :h))
            """), {"dead": dead, "h": STALE_RUNNING_H}).rowcount
        return int(n or 0)
    except Exception as e:                                   # noqa: BLE001 - the next look
        logger.warning(f"scheduled jobs: settling dead runs: {e}")
        return 0


def unclaimed_today(job: str, scenario_ids, day: date | None = None) -> list[str]:
    """Of `scenario_ids`, those whose run of the day the schedule has not taken yet (an
    interrupted one that may be taken again counts as not taken). Raises on a database error."""
    ids = [str(s) for s in scenario_ids if s]
    if not ids:
        return []
    with engine.connect() as c:
        taken = {str(r[0]) for r in c.execute(text("""
            SELECT scenario_id FROM scheduled_job_run
             WHERE job = :job AND run_day = :day AND scheduled AND scenario_id = ANY(:ids)
               AND (state <> 'interrupted' OR attempts >= :max)
        """), {"job": job, "day": day or run_day(), "ids": ids, "max": SCHEDULED_MAX_ATTEMPTS})}
    return [s for s in ids if s not in taken]


def prune_old_runs() -> None:
    """The runs older than KEEP_DAYS, and the stored monitors as old. Never raises."""
    try:
        with engine.begin() as c:
            c.execute(text("DELETE FROM scheduled_job_run WHERE run_day < CURRENT_DATE - :d"), {"d": KEEP_DAYS})
            c.execute(text("DELETE FROM model_monitor_runs WHERE computed_at < NOW() - make_interval(days => :d)"),
                      {"d": KEEP_DAYS})
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"scheduled jobs: pruning: {e}")


def run_recorded(job: str, scenario_id: str, fn: Callable[[], Any], *, triggered_by: str,
                 outcome: Callable[[Any], dict] | None = None,
                 day: date | None = None) -> tuple[str, Any]:
    """Run `fn()` as one run of `job` for `scenario_id`, recorded in `scheduled_job_run`. A
    run of the schedule (`triggered_by` worker or cron) first takes the day's lock.

    Returns (status, value): ("ran", what fn returned), ("skipped", None) when the day has its
    run already, ("failed", the exception) when fn raised (recorded as an error), and
    ("unlocked", None) when the lock could not be read (a database error: nothing ran, the
    caller decides). `outcome` turns fn's result into the record's fields (state, new_papers,
    linked, error, detail)."""
    scheduled = triggered_by in SCHEDULED_TRIGGERS
    try:
        run_id = (claim_day(job, scenario_id, triggered_by=triggered_by, day=day) if scheduled
                  else open_run(job, scenario_id, triggered_by=triggered_by, day=day))
    except Exception as e:                                   # noqa: BLE001 - said to the caller
        logger.warning(f"scheduled jobs: {job} {scenario_id}: no record ({e})")
        if scheduled:
            return "unlocked", None
        run_id = None
    if scheduled and run_id is None:
        logger.info(f"scheduled jobs: {job} {scenario_id}: already run today, skipped")
        return "skipped", None
    try:
        result = fn()
    except Exception as e:                                   # noqa: BLE001 - recorded, and the next target runs
        logger.error(f"scheduled jobs: {job} {scenario_id}: {e}", exc_info=True)
        finish_run(run_id, state="error", error=f"{type(e).__name__}: {e}")
        return "failed", e
    try:
        rec = outcome(result) if outcome else {"state": "done"}
    except Exception as e:                                   # noqa: BLE001 - an unreadable result is a done run
        logger.warning(f"scheduled jobs: {job} {scenario_id}: outcome unreadable ({e})")
        rec = {"state": "done"}
    finish_run(run_id, **rec)
    return "ran", result


# ── What each job's run stored ───────────────────────────────────────────────

def review_outcome(result: dict) -> dict:
    """The record of a living review of one scenario: the new papers and the links it made,
    and its error. `partial` when some searches failed or some records could not be ingested;
    `error` when the scenario is unknown or every search failed. Pure."""
    result = result if isinstance(result, dict) else {}
    searches = [s for s in (result.get("searches") or []) if isinstance(s, dict)]
    failed = [str(s.get("error")) for s in searches if s.get("error")]
    if result.get("link_error"):
        failed.append(f"link: {result['link_error']}")
    not_ingested = int(result.get("errors") or 0)
    if result.get("error"):
        state, error = "error", str(result["error"])
    elif searches and len([s for s in searches if s.get("error")]) == len(searches):
        state, error = "error", failed[0]
    elif failed or not_ingested:
        state = "partial"
        error = failed[0] if failed else f"{not_ingested} records could not be ingested"
    elif result.get("still_running"):
        state, error = "partial", "the full search had not ended when the watch stopped waiting for it"
    else:
        state, error = "done", None
    detail = {"window_days": result.get("window_days"),
              "already_in_library": result.get("already_in_library"),
              "not_ingested": not_ingested,
              "truncated": bool(result.get("truncated")),
              # The query each search sent, cut at QUERY_CHARS: an update reports the
              # strategy it re-ran, and the run is its record (audit reporting_living-6).
              "searches": [{**{k: s.get(k) for k in ("source", "total", "fetched", "truncated", "error")},
                            "query": str(s.get("query") or "")[:QUERY_CHARS] or None}
                           for s in searches],
              "query_note": result.get("query_note") or None,
              # The links of the run the watch's scoring pass left without a score.
              "unscored_links": int(result.get("unscored_links") or 0),
              "new_titles": list(result.get("new_titles") or [])[:5],
              # "pubmed" (the nightly pass) or "full" (the weekly full search), and why a full
              # search that was due could not start (it runs the next night).
              "mode": result.get("mode") or "pubmed",
              "full_search_deferred": result.get("full_search_deferred") or None,
              "still_running": bool(result.get("still_running"))}
    return {"state": state, "new_papers": int(result.get("new_documents") or 0),
            "linked": int(result.get("linked_to_scenario") or 0), "error": error, "detail": detail}


def digest_outcome(result: dict) -> dict:
    """The record of a run of the alert digests: the new articles the emails sent carried, how
    many went, and why any did not (an SMTP error, no SMTP at all). Pure."""
    result = result if isinstance(result, dict) else {}
    rows = [r for r in (result.get("results") or []) if isinstance(r, dict)]
    if result.get("status") == "error":
        return {"state": "error", "error": str(result.get("error") or "error"),
                "detail": {"status": "error"}}
    failed = [str(r["reason"]) for r in rows if str(r.get("reason") or "").startswith("error")]
    no_smtp = sum(1 for r in rows if r.get("reason") == "smtp_not_configured")
    error = failed[0] if failed else (f"SMTP is not configured: {no_smtp} digests could not be sent"
                                      if no_smtp else None)
    return {"state": "partial" if error else "done",
            "new_papers": sum(int(r.get("new") or 0) for r in rows if r.get("sent")),
            "error": error,
            "detail": {"status": result.get("status"), "subscriptions": result.get("subscriptions"),
                       "sent": result.get("sent"), "processed": result.get("processed"),
                       "smtp_configured": result.get("smtp_configured")}}


def monitor_outcome(row: dict | None) -> dict:
    """The record of a daily monitor of one scenario's model. Pure."""
    row = row if isinstance(row, dict) else {}
    status = row.get("status")
    return {"state": "error" if status == "error" else "done",
            "error": (row.get("metrics") or {}).get("error") if status == "error" else None,
            "detail": {"status": status, "status_color": row.get("status_color"),
                       "value": row.get("value"), "monitor_run_id": row.get("id"),
                       "model_run_id": row.get("model_run_id")}}


# ── The worker's look ────────────────────────────────────────────────────────

_look = {"at": 0.0}
_thread_lock = threading.Lock()
_thread: list[threading.Thread | None] = [None]
#: The day this process carried each job to its end: no look again until the next day.
_done: dict[str, date] = {}


def scheduled_thread_alive() -> bool:
    th = _thread[0]
    return th is not None and th.is_alive()


def run_due_jobs(force: bool = False, now: datetime | None = None) -> dict[str, Any]:
    """The background worker's step: start, in a thread of its own, the jobs whose hour has
    come today in Geneva and that this process has not carried to their end today. At most
    one look per LOOK_EVERY_S (`force`: the tests), and one such thread at a time: a living
    review takes minutes, and the cycle goes on embedding meanwhile. Never raises."""
    out: dict[str, Any] = {"due": [], "started": False}
    try:
        if not scheduling_enabled():
            return out
        if not force and time.time() - _look["at"] < LOOK_EVERY_S:
            return out
        _look["at"] = time.time()
        g = geneva_now(now)
        day = g.date()
        due = [j for j in JOBS if is_due(j, g) and _done.get(j) != day]
        out["due"] = due
        if not due:
            return out
        with _thread_lock:
            if scheduled_thread_alive():
                return out
            th = threading.Thread(target=run_jobs, args=(due, day, now), daemon=True, name="scheduled-jobs")
            _thread[0] = th
            th.start()
        out["started"] = True
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"scheduled jobs: {e}")
    return out


def run_jobs(jobs, day: date, now: datetime | None = None) -> dict[str, bool]:
    """Run `jobs` for `day`, one after the other, each target under its day's lock. A job
    carried to its end is not looked at again today by this process; one that could not start
    (a living review already running, launched by hand, a lock that could not be read) is, at
    the next look. A job the schedule has never run here is first read by `first_look`: the
    day it was deployed, it may have run already, or its hour be long past."""
    done: dict[str, bool] = {}
    settle_dead_runs()
    for job in jobs:
        try:
            left = first_look(job, day, now)
            if left:
                logger.info(f"scheduled jobs: {job}: first look, {left}: not run today")
                done[job] = True
            else:
                done[job] = bool(_RUNNERS[job](day))
        except Exception as e:                               # noqa: BLE001 - the next job runs
            logger.error(f"scheduled jobs: {job}: {e}", exc_info=True)
            done[job] = True
        if done[job]:
            _done[job] = day
    prune_old_runs()
    return done


def job_ever_recorded(job: str) -> bool:
    """Has `job` any run recorded here, by the schedule or by hand? Raises on a database error."""
    with engine.connect() as c:
        return c.execute(text("SELECT 1 FROM scheduled_job_run WHERE job = :job LIMIT 1"),
                         {"job": job}).first() is not None


def first_look(job: str, day: date, now: datetime | None = None) -> str | None:
    """Why the schedule leaves `job` alone today on its first look ever (no run of it recorded
    here), or None to run it.

    The deploy that brings the schedule restarts the API in the middle of a day. The old
    crontab line had reviewed the night at midnight with the code before, which recorded
    nothing: the worker, finding no lock, reviewed every scenario a second time. So the living
    review is recorded from that run's report when the report is of today (`seeded`), and
    not run. The model monitor and the alert digests wait for their next hour when theirs
    passed more than FIRST_LOOK_GRACE_H hours before (`late`). Once a job has runs, a later
    restart keeps the catch-up: a job missed while the API was down runs at its first look.
    A record that cannot be read leaves the job to run: its lock decides."""
    try:
        if job_ever_recorded(job):
            return None
    except Exception as e:                                   # noqa: BLE001 - the lock decides
        logger.warning(f"scheduled jobs: {job}: runs unreadable ({redact_keys(e)})")
        return None
    if job == JOB_LIVING_REVIEW:
        try:
            seeded = seed_living_review_from_report(day)
        except Exception as e:                               # noqa: BLE001 - the lock decides
            logger.warning(f"scheduled jobs: {job}: the night's report not recorded ({redact_keys(e)})")
            return None
        return f"seeded {seeded} runs from the crontab's report of today" if seeded is not None else None
    if job == JOB_NOTICES:
        return None                                          # its table is empty until it runs
    slot = slot_at(job, day)
    if slot is not None and geneva_now(now) - slot > timedelta(hours=FIRST_LOOK_GRACE_H):
        return f"late: its hour ({slot:%H:%M}) passed more than {FIRST_LOOK_GRACE_H} h ago"
    return None


#: The file the old crontab's run is recorded from (`living_review_scheduler.REPORT_FILE`).
SEEDED_FROM = "living_review_last_run.json"
_SEED_SQL = """
    INSERT INTO scheduled_job_run (job, scenario_id, run_day, scheduled, triggered_by, state,
                                   started_at, finished_at, new_papers, linked, error, detail, host, pid)
    VALUES (:job, :sid, :day, TRUE, 'cron', :state, COALESCE(CAST(:at AS timestamptz), NOW()),
            COALESCE(CAST(:at AS timestamptz), NOW()), :new, :linked, :error, CAST(:detail AS jsonb), :host, NULL)
    ON CONFLICT (job, scenario_id, run_day) WHERE scheduled DO NOTHING
"""


def _iso_or_none(value: Any) -> str | None:
    """An ISO timestamp the database can read, or None."""
    try:
        return datetime.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError):
        return None


def _report_day(report: dict) -> date | None:
    """The day in Geneva of a living review's report (`generated_at`), or None."""
    try:
        return run_day(datetime.fromisoformat(str(report.get("generated_at"))))
    except (TypeError, ValueError):
        return None


def seed_living_review_from_report(day: date) -> int | None:
    """Record the day's living review from the last report, as `/living-review/status` reads it
    (`api/living_review._read_report`), when that report is of `day` in Geneva: one run of the
    crontab per scenario it reviewed (`triggered_by` cron, its state, new papers, links and
    error read as a run's, its detail naming the report). Returns how many, or None when there
    is no report of `day` with a scenario reviewed (a dry run is not one): then nothing ran
    today, and the worker runs it. Raises on a database error."""
    from .living_review import _read_report
    report = _read_report()
    if not isinstance(report, dict) or _report_day(report) != day:
        return None
    reviewed = [r for r in (report.get("scenarios") or [])
                if isinstance(r, dict) and r.get("scenario_id") and not r.get("dry_run") and not r.get("skipped")]
    if not reviewed:
        return None
    at = report.get("generated_at")
    host = _host()
    with engine.begin() as c:
        for r in reviewed:
            rec = review_outcome(r)
            detail = {**rec["detail"], "seeded_from": SEEDED_FROM, "report_generated_at": at,
                      "note": "recorded from the report of the crontab's run, which recorded nothing"}
            c.execute(text(_SEED_SQL), {
                "job": JOB_LIVING_REVIEW, "sid": str(r["scenario_id"])[:80], "day": day,
                "state": rec["state"], "at": _iso_or_none(r.get("run_at") or at), "new": rec["new_papers"],
                "linked": rec["linked"], "error": redact_keys(rec["error"])[:ERROR_CHARS] if rec["error"] else None,
                "detail": _stored_detail(detail), "host": host})
    return len(reviewed)


def living_review_day(day: date) -> bool:
    """The day's living review: every scenario the scheduler reads (a query, and an address
    subscribed or its owner's switch), each under its own lock: the PubMed pass, or once a week
    the review's full search (`full_search_due`), through the scheduler's `run_once` (its state and report are
    written as for a run launched by hand). False when a run launched by hand, or by the
    crontab, is in progress, or when the run could not start (the database did not answer):
    the next look tries again, and takes only the scenarios the day has not done.

    It runs in this process, in the thread of the schedule: each scenario's searches and
    ingest are those of a run by hand, bounded by LIVING_REVIEW_MAX_RESULTS per query."""
    from .living_review import _current_run, _scheduler
    current = _current_run()
    if current and current.get("state") in ("starting", "running"):
        logger.info("scheduled jobs: a living review is running; the day's waits for its end")
        return False
    # Not 0 when the run failed, or when the lock of a scenario could not be read (RC_RETRY):
    # that scenario was not reviewed, and the next look takes it.
    rc = _scheduler().run_once(user_scenarios=True, days=living_review_days(), triggered_by="worker")
    return rc == 0


def alert_digests_day(day: date) -> bool:
    """The day's alert digests, under the server's lock: each subscription that is due. False
    when the lock could not be read (the database did not answer): nothing was sent, and the
    next look tries again. Marking the day done then would have skipped a day of digests."""
    from .alerts import _process_alert_digests
    status, _ = run_recorded(JOB_ALERT_DIGESTS, SERVER_WIDE,
                             lambda: _process_alert_digests(None, dry_run=False, respect_frequency=True),
                             triggered_by="worker", outcome=digest_outcome, day=day)
    return status != "unlocked"


def model_monitor_day(day: date) -> bool:
    """The day's monitor of every scenario with an active trained model, each under its lock.
    False when the list of models, or the lock of any scenario, could not be read: the next
    look tries again, and takes only the scenarios the day has not done."""
    from .model_training import compute_and_store_monitor, scenarios_with_an_active_model
    try:
        scenarios = scenarios_with_an_active_model()
    except Exception as e:                                   # noqa: BLE001 - the next look
        logger.warning(f"scheduled jobs: model_monitor: the models cannot be listed ({redact_keys(e)})")
        return False
    complete = True
    for sid in scenarios:
        status, _ = run_recorded(JOB_MODEL_MONITOR, sid,
                                 lambda sid=sid: compute_and_store_monitor(sid, triggered_by="worker"),
                                 triggered_by="worker", outcome=monitor_outcome, day=day)
        if status == "unlocked":
            complete = False
    return complete


def forecasts_day(day: date) -> bool:
    """The day of every active forecast, each under its lock: first every forecast's feeds and
    run, then the scores of those whose scores are a week old (api/forecasts.py, `fc_daily`,
    `fc_daily_scores`): scores take minutes, and no forecast's run of the day waits behind
    another's. False when the list of forecasts, or the lock of any, could not be read: the
    next look takes what the day has not done."""
    from .forecasts import (fc_active_forecasts, fc_backtest_due, fc_daily, fc_daily_scores, fc_job_outcome,
                            fc_scores_key, fc_scores_outcome)
    try:
        forecasts = fc_active_forecasts()
    except Exception as e:                                   # noqa: BLE001 - the next look
        logger.warning(f"scheduled jobs: forecasts: the forecasts cannot be listed ({redact_keys(e)})")
        return False
    complete = True
    for fid in forecasts:
        status, _ = run_recorded(JOB_FORECASTS, fid, lambda fid=fid: fc_daily(fid, day, "worker", backtest=False),
                                 triggered_by="worker", outcome=fc_job_outcome, day=day)
        if status == "unlocked":
            complete = False
    for fid in forecasts:
        try:
            due = fc_backtest_due(fid)
        except Exception as e:                               # noqa: BLE001 - the next look
            logger.warning(f"scheduled jobs: forecasts: {fid}: the age of its scores cannot be read ({redact_keys(e)})")
            complete = False
            continue
        if not due:
            continue
        status, _ = run_recorded(JOB_FORECASTS, fc_scores_key(fid),
                                 lambda fid=fid: fc_daily_scores(fid, day, "worker"),
                                 triggered_by="worker", outcome=fc_scores_outcome, day=day)
        if status == "unlocked":
            complete = False
    return complete


def notices_day(day: date) -> bool:
    """The day's copy of Crossref's notices, under the server's lock. False when the lock could
    not be read: the next look tries again."""
    from .notices import notices_outcome, refresh_notices
    status, _ = run_recorded(JOB_NOTICES, SERVER_WIDE, refresh_notices, triggered_by="worker",
                             outcome=notices_outcome, day=day)
    return status != "unlocked"


_RUNNERS: dict[str, Callable[[date], bool]] = {
    JOB_NOTICES: notices_day,
    JOB_LIVING_REVIEW: living_review_day,
    JOB_FORECASTS: forecasts_day,
    JOB_ALERT_DIGESTS: alert_digests_day,
    JOB_MODEL_MONITOR: model_monitor_day,
}


# ── What the screens read ────────────────────────────────────────────────────

_RUN_COLUMNS = ("id, job, scenario_id, run_day, scheduled, triggered_by, state, started_at, "
                "finished_at, new_papers, linked, error, detail, attempts")


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def run_view(row: Any) -> dict[str, Any]:
    """A run as the screens read it. Its error and detail are redacted again on the way out:
    a row stored before the detail was redacted on the way in still carries its keys."""
    r = dict(row._mapping if hasattr(row, "_mapping") else row)
    detail = r.get("detail")
    return {"id": r.get("id"), "job": r.get("job"), "scenario_id": r.get("scenario_id"),
            "run_day": _iso(r.get("run_day")), "scheduled": bool(r.get("scheduled")),
            "triggered_by": r.get("triggered_by"), "state": r.get("state"),
            "started_at": _iso(r.get("started_at")), "finished_at": _iso(r.get("finished_at")),
            "new_papers": r.get("new_papers"), "linked": r.get("linked"),
            "error": redact_keys(r["error"]) if r.get("error") else None,
            "detail": redact_keys_in(detail) if isinstance(detail, dict) else None,
            "attempts": r.get("attempts")}


def scenario_runs(job: str, scenario_id: str, limit: int = 10) -> list[dict[str, Any]]:
    """The last runs of `job` for one scenario (or SERVER_WIDE), newest first."""
    with engine.connect() as c:
        rows = c.execute(text(f"SELECT {_RUN_COLUMNS} FROM scheduled_job_run "
                              "WHERE job = :job AND scenario_id = :sid "
                              "ORDER BY started_at DESC, id DESC LIMIT :n"),
                         {"job": job, "sid": scenario_id, "n": int(limit)}).all()
    return [run_view(r) for r in rows]


def _ran_today(runs: list[dict[str, Any]], day: date) -> bool:
    """Has the schedule taken today's run (one that is not to be taken again)?"""
    return any(r["scheduled"] and r["run_day"] == day.isoformat()
               and (r["state"] != "interrupted" or int(r.get("attempts") or 0) >= SCHEDULED_MAX_ATTEMPTS)
               for r in runs)


def _coverage_row(scenario_id: str) -> dict[str, Any] | None:
    """What the coverage of a scenario reads: its query, whether an address is subscribed
    (`owner_email`, never the address itself), the owner's switch (`living_watch`) and when its
    last full search ran (`last_search_at`). None when the scenario does not exist."""
    with engine.connect() as c:
        row = c.execute(text(f"""
            SELECT query, owner_email IS NOT NULL AS has_email, COALESCE(living_watch, FALSE) AS living_watch,
                   {LAST_SEARCH_AT_SQL} AS last_search_at
              FROM user_scenarios WHERE id = :id
        """), {"id": scenario_id}).mappings().first()
    return dict(row) if row else None


#: When a review's last full search ran: the PRISMA card's `computed_at` when its last writer
#: was a search (a relaunch by hand or the weekly watch), else the search a rebuild kept
#: (`last_search`). NULL for a review never searched. Read by the scheduler and the status.
LAST_SEARCH_AT_SQL = ("COALESCE(CASE WHEN prisma_identification->>'method' = 'populate' "
                      "THEN prisma_identification->>'computed_at' END, "
                      "prisma_identification->'last_search'->>'computed_at')")


def living_review_coverage(scenario_id: str, row: dict[str, Any] | None = None) -> tuple[bool, str | None]:
    """Does the living review cover this scenario, and if not, why: `not_found`, `no_query`,
    or `no_owner` (the scheduler reads the scenarios with an address subscribed to their alerts,
    `owner_email`, or that their owner put in the watch with its switch, `living_watch`)."""
    row = row if row is not None else _coverage_row(scenario_id)
    if row is None:
        return False, "not_found"
    if not (row.get("query") or "").strip():
        return False, "no_query"
    if not row.get("has_email") and not row.get("living_watch"):
        return False, "no_owner"
    return True, None


@app.get("/user-scenarios/{scenario_id}/living-review/status")
def scenario_living_review_status(scenario_id: str, lang: str | None = Query(None)) -> dict[str, Any]:
    """The daily living review of one scenario, as its Alerts tab shows it: whether the
    schedule covers it, its hour, its last run (start, end, new papers, links, error), the
    next one and the runs before; and the last run of the alert digests, which carry what it
    found to the subscribers."""
    sid = scenario_id
    row = _coverage_row(sid)
    covered, why = living_review_coverage(sid, row or None)
    if why == "not_found":
        raise HTTPException(status_code=404, detail="Scenario not found")
    day = run_day()
    runs = scenario_runs(JOB_LIVING_REVIEW, sid, limit=10)
    digests = scenario_runs(JOB_ALERT_DIGESTS, SERVER_WIDE, limit=1)
    nxt = next_run_at(JOB_LIVING_REVIEW, ran_today=_ran_today(runs, day)) if covered else None
    reasons = {
        # The review has an owner (its key): what it lacks is an e-mail address subscribed to
        # its alerts, the `owner_email` the watch reads. "Has no owner" sent the owner looking
        # for an ownership they already had (audit interface_journey-13).
        # Since the owner's switch (`living_watch`), an address is one of two ways in, and
        # the switch, which needs none, is the one the sentence names first.
        "no_owner": _msg(lang, "Cette revue n'est pas surveillée : son propriétaire peut activer « Surveiller "
                               "cette revue chaque jour » dans ce panneau, ou abonner une adresse e-mail à "
                               "ses alertes.",
                         "This review is not watched: its owner can turn on \"Watch this review every "
                         "day\" in this panel, or subscribe an e-mail address to its alerts."),
        "no_query": _msg(lang, "Ce scénario n'a pas de requête : la veille n'a rien à chercher.",
                         "This scenario has no query: the watch has nothing to search for."),
    }
    return {
        "scenario_id": sid,
        "covered": covered,
        "reason": why,
        "reason_text": reasons.get(why or ""),
        "schedule": {**job_schedule(JOB_LIVING_REVIEW), "days": living_review_days(),
                     # The weekly full search: its day ("sun"), or None when it is off.
                     "full_search_day": WEEKDAYS[wd] if (wd := full_search_weekday()) is not None else None},
        # The owner's switch, and whether an address subscribed to the alerts brings the review
        # in by itself (the address is not served: a member reads this status too).
        "living_watch": bool((row or {}).get("living_watch")),
        "email_subscribed": bool((row or {}).get("has_email")),
        # The last full search of the review, and whether tonight's run sends the full search
        # (else the PubMed pass).
        "last_full_search_at": _iso((row or {}).get("last_search_at")),
        "full_search_due": bool(covered and full_search_due((row or {}).get("last_search_at"), day,
                                                            full_search_weekday(), since=FULL_SEARCH_FROM)),
        "next_run_at": _iso(nxt),
        "last_run": runs[0] if runs else None,
        "runs": runs,
        "alerts": {"schedule": job_schedule(JOB_ALERT_DIGESTS),
                   "last_run": digests[0] if digests else None,
                   "next_run_at": _iso(next_run_at(JOB_ALERT_DIGESTS, ran_today=_ran_today(digests, day)))},
    }


class LivingWatchIn(BaseModel):
    enabled: bool


@app.put("/user-scenarios/{scenario_id}/living-watch")
def set_living_watch(scenario_id: str, payload: LivingWatchIn, lang: str | None = Query(None),
                     _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The owner's switch "Watch this review every day": it puts the review in the living review
    (`living_watch`) without an e-mail address, which was the only way in, so a review whose
    owner wanted no e-mail was never watched (audit interface_journey-13). The owner's alone:
    the access gate lets a reviewer or a viewer write only what `_REVIEWER_WRITES` names, and
    this is not there. Turned off, a review stays watched while an address is subscribed to its
    alerts (`email_subscribed`), which the answer says. Answers the review's watch status."""
    with engine.begin() as c:
        n = c.execute(text("UPDATE user_scenarios SET living_watch = :on, updated_at = NOW() WHERE id = :id"),
                      {"on": bool(payload.enabled), "id": scenario_id}).rowcount
    if not n:
        raise HTTPException(status_code=404, detail="Scenario not found")
    return scenario_living_review_status(scenario_id, lang)


def overview(now: datetime | None = None) -> dict[str, Any]:
    """The schedule of the whole server, for the owner's monitor (GET /admin/monitor): per job
    its hour, today's runs by state and the new papers they found, its last run, its next, and
    the recent failures. Never raises: a failure is said in `error`."""
    day = run_day(now)
    out: dict[str, Any] = {"enabled": schedule_runs_here(), "timezone": SCHEDULE_TIMEZONE,
                           "day": day.isoformat(), "jobs": [], "failures": []}
    try:
        with engine.connect() as c:
            counts = c.execute(text("""
                SELECT job, state, COUNT(*), COALESCE(SUM(new_papers), 0), BOOL_OR(scheduled)
                  FROM scheduled_job_run WHERE run_day = :day GROUP BY job, state
            """), {"day": day}).all()
            last_rows = c.execute(text(f"""
                SELECT DISTINCT ON (job) {_RUN_COLUMNS} FROM scheduled_job_run
                 ORDER BY job, started_at DESC, id DESC
            """)).all()
            last = {r._mapping["job"]: run_view(r) for r in last_rows}
            failures = c.execute(text(f"""
                SELECT {_RUN_COLUMNS} FROM scheduled_job_run
                 WHERE state IN ('error', 'partial', 'interrupted')
                   AND started_at > NOW() - INTERVAL '2 days'
                 ORDER BY started_at DESC, id DESC LIMIT 10
            """)).all()
    except Exception as e:                                   # noqa: BLE001 - a monitor never fails on a list
        out["error"] = redact_keys(e)[:300]
        return out
    for job in JOBS:
        by_state = {str(r[1]): int(r[2]) for r in counts if r[0] == job}
        new_today = sum(int(r[3]) for r in counts if r[0] == job)
        ran_today = any(r[0] == job and r[4] and r[1] != "interrupted" for r in counts)
        nxt = next_run_at(job, ran_today=ran_today, now=now)
        out["jobs"].append({**job_schedule(job), "today": by_state, "new_papers_today": new_today,
                            "last_run": last.get(job), "next_run_at": _iso(nxt)})
    out["failures"] = [run_view(r) for r in failures]
    return out
