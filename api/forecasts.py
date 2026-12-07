"""The forecast workspace, its backend (forecast phase F1, 16 November 2026).

A forecast is a place, the services it watches and a season (docs/ops-runbook.md, section
31). Each service follows one series (its target) with others as predictors, every series
read from a feed. Where the services' own counts (calls to 144, emergency visits, beds
occupied) await their data agreement, a service waits for its data, and the public series
of the same place stand in for them: the lab-confirmed influenza cases of the canton and the
consultations for influenza-like illness of its Sentinella region (FOPH), with the
respiratory viruses in its wastewater and its weather as predictors.

- **Feeds, kept as versions.** Each feed is fetched at most once a day
  (`fc_refresh_feed`), and a fetch that brings new content is kept as a version, compressed
  (`forecast_feed_fetches.body`); a fetch that brings the same content refers to the version
  it repeats. A forecast reads a version, never a live answer, so every number says which
  data it came from.
- **A daily run, kept forever** (`forecast_runs`, one per forecast and day): for each
  service, the last value observed, the quantiles of the periods ahead, the seasonal baseline
  of the same periods, the alert levels (now, expected, at the high end), the phase of the
  season, the model and how it was trained, and the version of every series it read. A run is
  never made again: a past forecast is read as it was made. `changes` says what moved since
  the run before: new data, a feed missing or late, a level that changed.
- **Scores on past seasons** (`forecast_backtests`): every candidate model replayed origin
  by origin on the last five complete seasons, against the seasonal baseline
  (forecast_engine.py, `backtest`), and the verdict of the gate the shadow season waits for.
- **The schedule**: the worker runs every active forecast once a day at FORECASTS_SCHEDULE_AT
  (api/scheduled_jobs.py, job `forecasts`): its feeds, its run, and the scores again when they
  are a week old.

A forecast is its owner's (the key that made it) and the master key's, and is shared by
invitation (api/forecast_sharing.py) with viewers, who read it, and deciders, who also log
the decisions taken on its levels; any other key does not see it (404). Its status says how far it may be relied on: `development` (it
runs and is scored), `shadow` (the data agreement is signed and its model beat the seasonal
baseline on past seasons; it runs and is scored every day, and no decision relies on it),
`in_service` (the services confirmed its lead time and its high end), `archived` (it stops).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import text

import data_connectors
import forecast_engine as FE

from .core import (actor_name_sql, actor_of, app, caller_may_open, caller_of, engine, logger, redact_keys,
                   say)
from .scheduled_jobs import run_day, run_recorded

FORECAST_ID_PREFIX = "fc-"
FORECAST_STATUSES = ("development", "shadow", "in_service", "archived")
#: The statuses whose forecast the schedule runs every day.
FORECAST_RUNNING_STATUSES = ("development", "shadow", "in_service")
FORECAST_HORIZON_DAYS = (7, 28)
#: Forecasts one user key may hold (the master key has no limit): each costs a run a day and
#: a minute of scores a week.
FORECASTS_PER_USER_MAX = 5
FORECAST_SERVICES_MAX = 12
FORECAST_FEED_ERROR_CHARS = 500
#: A feed later than its usual delay by this many days is "late" in a run's changes.
FORECAST_FEED_LATE_DAYS = 7
#: Scores older than this many days are made again by the schedule.
FORECAST_BACKTEST_EVERY_DAYS = 7
FORECAST_MODELS = ("auto",) + FE.CANDIDATES
#: The candidates the scores on past seasons replay (all of them; the tests keep the quick ones).
FORECAST_BACKTEST_CANDIDATES: tuple[str, ...] = FE.CANDIDATES
#: The scheduled job's name in `scheduled_job_run` (api/scheduled_jobs.py, JOB_FORECASTS).
FORECAST_JOB = "forecasts"
#: The services' own counts (calls, visits, beds): uploaded as aggregated daily or weekly counts,
#: under the data agreement only, kept as versions of a feed of their own, every access logged.
SERVICE_UPLOAD_CONNECTOR = "service-upload"
FORECAST_UPLOAD_MAX_BYTES = 2_000_000
FORECAST_UPLOAD_MAX_ROWS = 20_000
#: The two columns an upload holds, and nothing else: a date and a count.
FORECAST_UPLOAD_COLUMNS = ("date", "value")
#: What a decision about an alert can record: seen, staff added, beds opened, raised to the
#: next level of command, nothing done, or something else said in its note.
FORECAST_DECISION_ACTIONS = ("acknowledged", "staff", "beds", "escalated", "no_action", "other")
FORECAST_DECISION_NOTE_CHARS = 2000
#: Who may do what with a forecast (forecast phase F5): its owner (the key that made it, and
#: the master key) everything; a decider reads it and logs decisions; a viewer reads it.
FORECAST_OWNER, FORECAST_DECIDER, FORECAST_VIEWER = "owner", "decider", "viewer"
#: The roles an invitation can give (`forecast_members.role`); the owner is never a row there.
FORECAST_MEMBER_ROLES: tuple[str, ...] = (FORECAST_DECIDER, FORECAST_VIEWER)
#: What each kind of request needs: to read, to log a decision, to change the forecast.
FORECAST_NEEDS: dict[str, tuple[str, ...]] = {
    "read": (FORECAST_OWNER, FORECAST_DECIDER, FORECAST_VIEWER),
    "decide": (FORECAST_OWNER, FORECAST_DECIDER),
    "own": (FORECAST_OWNER,),
}

# ── The template: Geneva, respiratory season ─────────────────────────────────

FORECAST_TEMPLATES: dict[str, dict[str, Any]] = {
    "geneva-respiratory": {
        "name": "Geneva respiratory season",
        "place": "Geneva",
        "horizon_days": 14,
        "feeds": [
            {"key": "flu_cases", "connector": "foph-influenza-cases", "params": {"canton": "GE"},
             "label": "Lab-confirmed influenza cases, canton of Geneva (FOPH, weekly)", "lag_days": 10},
            {"key": "ili", "connector": "foph-ili-consultations", "params": {"region": "region_1"},
             "label": "Consultations for influenza-like illness, Sentinella region 1 (FOPH, weekly)",
             "lag_days": 10},
            {"key": "wastewater", "connector": "foph-respiratory-wastewater", "params": {"canton": "GE"},
             "label": "Respiratory viruses in Geneva's wastewater, Aïre plant (FOPH/EAWAG, daily)",
             "lag_days": 14},
            {"key": "weather", "connector": "open-meteo-weather",
             "params": {"region": "geneva", "start_date": "2013-01-01", "end_date": "{today}"},
             "columns": ["temp_mean", "relative_humidity_mean"],
             "label": "Weather observed in Geneva (Open-Meteo, daily)", "lag_days": 6},
            {"key": "weather_forecast", "connector": "open-meteo-forecast", "params": {"region": "geneva"},
             "columns": ["temp_mean", "relative_humidity_mean"],
             "label": "Weather forecast for Geneva, next 16 days (Open-Meteo); kept, not read by the model yet",
             "lag_days": 0},
        ],
        "services": [
            {"key": "flu_cases", "label": "Lab-confirmed influenza cases, canton of Geneva",
             "unit": "cases per week",
             "target": {"feed": "flu_cases", "column": "flu_cases"},
             "predictors": [{"feed": "ili", "column": "ili_incidence"},
                            {"feed": "wastewater", "column": "flu_a_load"},
                            {"feed": "weather", "column": "temp_mean"},
                            {"feed": "weather", "column": "relative_humidity_mean"}],
             "note": "A public series that stands in for the demand on the services until their own counts arrive."},
            {"key": "ili", "label": "Consultations for influenza-like illness, western Switzerland",
             "unit": "per 100,000 per week",
             "target": {"feed": "ili", "column": "ili_incidence"},
             "predictors": [{"feed": "flu_cases", "column": "flu_incidence"},
                            {"feed": "wastewater", "column": "flu_a_load"},
                            {"feed": "wastewater", "column": "rsv_load"},
                            {"feed": "weather", "column": "temp_mean"}],
             "note": "Sentinella region 1: Geneva, Vaud, Neuchâtel and Valais."},
            {"key": "calls_144", "label": "Calls to 144", "unit": "calls per day", "target": None,
             "note": "Awaits the data agreement with the services: aggregated daily counts only."},
            {"key": "ed_visits", "label": "Emergency department visits, HUG", "unit": "visits per day",
             "target": None, "note": "Awaits the data agreement with the services: aggregated daily counts only."},
            {"key": "beds", "label": "Beds occupied, HUG", "unit": "beds", "target": None,
             "note": "Awaits the data agreement with the services: aggregated daily counts only."},
        ],
    },
}


class ForecastIn(BaseModel):
    template: str | None = "geneva-respiratory"
    name: str | None = None
    place: str | None = None
    horizon_days: int | None = None


class ForecastPatchIn(BaseModel):
    name: str | None = None
    place: str | None = None
    horizon_days: int | None = None
    status: str | None = None
    model: str | None = None
    data_agreement_signed: bool | None = None
    services_confirmed: bool | None = None


class ForecastDecisionIn(BaseModel):
    service: str
    action: str
    note: str | None = None
    run_day: str | None = None


class ForecastQuestionIn(BaseModel):
    scenario_id: str | None = None


class ForecastProposalIn(BaseModel):
    accept: bool


class ForecastServiceIn(BaseModel):
    label: str
    unit: str | None = None
    target: dict | None = None
    predictors: list[dict] | None = None
    capacity: float | None = None
    strained: float | None = None
    critical: float | None = None
    note: str | None = None
    position: int | None = None


# ── Small helpers ────────────────────────────────────────────────────────────

def fc_iso(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def fc_json(v: Any) -> Any:
    if v is None or isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return None


def fc_dumps(v: Any) -> str:
    """JSON for a JSONB column: a number that is not finite (a NaN from a series with a hole)
    becomes null, which Postgres accepts and NaN it does not."""
    import math

    def clean(x):
        if isinstance(x, float) and not math.isfinite(x):
            return None
        if isinstance(x, dict):
            return {str(k): clean(val) for k, val in x.items()}
        if isinstance(x, (list, tuple)):
            return [clean(val) for val in x]
        return x
    return json.dumps(clean(v), default=str)


def fc_feed_key(spec: dict) -> str:
    """A feed's identity: its connector, its parameters as written (before `{today}` is
    resolved) and the columns it keeps. Two forecasts reading the same feed share its
    versions."""
    ident = {"connector": spec.get("connector"), "params": spec.get("params") or {},
             "columns": sorted(spec.get("columns") or [])}
    return hashlib.sha256(json.dumps(ident, sort_keys=True).encode("utf-8")).hexdigest()


def fc_resolve_params(params: dict, day: date) -> dict:
    return {k: (day.isoformat() if v == "{today}" else v) for k, v in (params or {}).items()}


def fc_keep_columns(rows: list[dict], columns: list[str] | None) -> list[dict]:
    if not columns:
        return rows
    keep = set(columns)
    out = []
    for r in rows:
        row = {"date": r.get("date"), **{k: v for k, v in r.items() if k in keep and v is not None}}
        if len(row) > 1:
            out.append(row)
    return out


def fc_check_spec(spec: dict) -> None:
    if spec.get("connector") not in data_connectors.CONNECTORS:
        raise HTTPException(status_code=422, detail=say(
            f"unknown connector: {spec.get('connector')}", f"connecteur inconnu : {spec.get('connector')}"))


# ── Access ───────────────────────────────────────────────────────────────────

def fc_member_role(forecast_id: str, user_id: str | None) -> str | None:
    """The role an invitation gave this user in this forecast, or None."""
    if not user_id:
        return None
    with engine.connect() as c:
        role = c.execute(text("SELECT role FROM forecast_members WHERE forecast_id = :f AND user_id = :u"),
                         {"f": forecast_id, "u": user_id}).scalar()
    return role if role in FORECAST_MEMBER_ROLES else None


def fc_role(caller, row: dict | None) -> str | None:
    """This caller's role in this forecast: `owner` for the master key and the key that made
    it, the role an invitation gave, or None (the forecast does not exist for this key)."""
    if row is None:
        return None
    if caller.kind == "master":
        return FORECAST_OWNER
    if caller.user_id and row.get("owner_user_id") == caller.user_id:
        return FORECAST_OWNER
    return fc_member_role(row["id"], caller.user_id)


def fc_role_refusal(role: str, need: str) -> str:
    if need == "decide":
        return say("A viewer reads this forecast: logging a decision is for its deciders and its owner.",
                   "Un lecteur lit cette prévision : noter une décision revient à ses décideurs et à son "
                   "propriétaire.")
    if role == FORECAST_DECIDER:
        return say("Only the owner of this forecast can do this (you are one of its deciders).",
                   "Seul le propriétaire de cette prévision peut le faire (vous en êtes décideur).")
    return say("Only the owner of this forecast can do this (you are one of its viewers).",
               "Seul le propriétaire de cette prévision peut le faire (vous en êtes lecteur).")


def fc_load(forecast_id: str, request: Request | None, *, write: bool = False,
            need: str | None = None) -> dict[str, Any]:
    """The forecast, for a key that may do what `need` asks (`read`, `decide` or `own`; `own`
    when `write`): 404 for a key it is not shared with, as if it did not exist, 403 for a
    member whose role does not allow it. The row carries the caller's role (`_role`)."""
    need = need or ("own" if write else "read")
    with engine.connect() as c:
        row = c.execute(text("SELECT * FROM forecasts WHERE id = :id"), {"id": forecast_id}).mappings().first()
    row = dict(row) if row is not None else None
    role = fc_role(caller_of(request), row)
    if row is None or role is None:
        raise HTTPException(status_code=404, detail=say("Forecast not found", "Prévision introuvable"))
    if role not in FORECAST_NEEDS[need]:
        raise HTTPException(status_code=403, detail=fc_role_refusal(role, need))
    if request is not None and fc_holds_service_data(row):
        fc_log_access(forecast_id, request, "read" if need == "read" else "write")
    row["_role"] = role
    return row


def fc_holds_service_data(row: dict) -> bool:
    return any(s.get("connector") == SERVICE_UPLOAD_CONNECTOR for s in fc_json(row.get("feeds")) or [])


def fc_log_access(forecast_id: str, request: Request | None, action: str, *, service: str | None = None,
                  detail: dict | None = None) -> None:
    """One line of the access log of a forecast that holds the services' own counts: who, what,
    when, from where. Every request on such a forecast is one, and so is each run that reads
    them. Never raises: the request it records is not refused for its log."""
    try:
        from .core import client_ip
        path = getattr(getattr(request, "url", None), "path", None) if request is not None else None
        method = getattr(request, "method", None) if request is not None else None
        with engine.begin() as c:
            c.execute(text("""
                INSERT INTO forecast_data_access (forecast_id, actor, action, service_key, route, ip, detail)
                VALUES (:id, :actor, :action, :svc, :route, :ip, CAST(:detail AS jsonb))
            """), {"id": forecast_id, "actor": actor_of(request) if request is not None else "schedule",
                   "action": action, "svc": service,
                   "route": f"{method} {path}" if path else None,
                   "ip": client_ip(request) if request is not None else None,
                   "detail": fc_dumps(detail or {})})
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"forecast {forecast_id}: access not logged ({redact_keys(e)})")


def fc_services(forecast_id: str) -> list[dict[str, Any]]:
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT key, label, unit, position, target, predictors, capacity, strained, critical, note, updated_at
              FROM forecast_services WHERE forecast_id = :id ORDER BY position, key
        """), {"id": forecast_id}).mappings().all()
    return [{**dict(r), "target": fc_json(r["target"]), "predictors": fc_json(r["predictors"]) or [],
             "updated_at": fc_iso(r["updated_at"])} for r in rows]


# ── Feeds and their versions ─────────────────────────────────────────────────

_fc_rows_cache: dict[int, list[dict]] = {}
_fc_rows_lock = threading.Lock()


def fc_version_rows(version_id: int | None) -> list[dict]:
    """The rows of one version of a feed (kept in memory: a run reads each several times)."""
    if version_id is None:
        return []
    with _fc_rows_lock:
        hit = _fc_rows_cache.get(int(version_id))
    if hit is not None:
        return hit
    with engine.connect() as c:
        body = c.execute(text("SELECT body FROM forecast_feed_fetches WHERE id = :id"),
                         {"id": int(version_id)}).scalar()
    rows = json.loads(gzip.decompress(bytes(body)).decode("utf-8")) if body else []
    with _fc_rows_lock:
        if len(_fc_rows_cache) > 32:
            _fc_rows_cache.clear()
        _fc_rows_cache[int(version_id)] = rows
    return rows


_FC_FETCH_COLUMNS = ("id, feed_key, connector, params, fetched_at, fetch_day, state, content_sha256, "
                     "COALESCE(version_id, CASE WHEN state = 'new' THEN id END) AS version_id, "
                     "rows_count, first_date, last_date, columns, error")


def fc_fetch_view(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    m = dict(row._mapping if hasattr(row, "_mapping") else row)
    return {"fetch_id": int(m["id"]), "state": m["state"], "fetched_at": fc_iso(m["fetched_at"]),
            "fetch_day": fc_iso(m["fetch_day"]),
            "version_id": int(m["version_id"]) if m.get("version_id") is not None else None,
            "rows": m.get("rows_count"), "first_date": fc_iso(m.get("first_date")),
            "last_date": fc_iso(m.get("last_date")), "columns": fc_json(m.get("columns")),
            "error": m.get("error")}


def fc_latest_fetch(feed_key: str, *, usable: bool = False) -> dict[str, Any] | None:
    """The last fetch of a feed; with `usable`, the last that holds or repeats a version."""
    cond = "AND state IN ('new', 'unchanged')" if usable else ""
    with engine.connect() as c:
        row = c.execute(text(f"""
            SELECT {_FC_FETCH_COLUMNS} FROM forecast_feed_fetches
             WHERE feed_key = :k {cond} ORDER BY fetched_at DESC, id DESC LIMIT 1
        """), {"k": feed_key}).first()
    return fc_fetch_view(row)


def fc_refresh_feed(spec: dict, day: date, *, force: bool = False) -> dict[str, Any]:
    """Fetch a feed once for `day` (a usable fetch of the day is reused unless `force`), keep
    its content as a new version when it changed, and say what happened. Never raises: an
    error is a fetch of its own, with its message."""
    key = fc_feed_key(spec)
    if spec.get("connector") == SERVICE_UPLOAD_CONNECTOR:
        # The services' own counts are uploaded, never fetched: their last version is theirs.
        return fc_latest_fetch(key, usable=True) or {"state": "empty", "version_id": None, "fetch_id": None,
                                                      "rows": 0, "last_date": None, "error": None}
    if not force:
        with engine.connect() as c:
            row = c.execute(text(f"""
                SELECT {_FC_FETCH_COLUMNS} FROM forecast_feed_fetches
                 WHERE feed_key = :k AND fetch_day = :d AND state IN ('new', 'unchanged')
                 ORDER BY id DESC LIMIT 1
            """), {"k": key, "d": day}).first()
        if row is not None:
            return fc_fetch_view(row)
    params = fc_resolve_params(spec.get("params") or {}, day)
    base = {"k": key, "conn": spec["connector"], "params": json.dumps(params), "d": day}
    try:
        rows = fc_keep_columns(data_connectors.fetch_series(spec["connector"], params), spec.get("columns"))
    except Exception as e:                                   # noqa: BLE001 - kept as a failed fetch
        with engine.begin() as c:
            rid = c.execute(text("""
                INSERT INTO forecast_feed_fetches (feed_key, connector, params, fetch_day, state, error)
                VALUES (:k, :conn, CAST(:params AS jsonb), :d, 'error', :err) RETURNING id
            """), {**base, "err": redact_keys(f"{type(e).__name__}: {e}")[:FORECAST_FEED_ERROR_CHARS]}).scalar()
        logger.warning(f"forecast feed {spec.get('key')}: {redact_keys(e)}")
        return fc_fetch_view_by_id(rid)
    return fc_keep_version(spec, rows, day, params)


def fc_keep_version(spec: dict, rows: list[dict], day: date, params: dict) -> dict[str, Any]:
    """Keep what a feed holds on `day`: a new version when its content changed, a fetch that
    points to the version it repeats otherwise, an empty fetch when it holds nothing."""
    key = fc_feed_key(spec)
    base = {"k": key, "conn": spec["connector"], "params": json.dumps(params), "d": day}
    rows = sorted((r for r in rows if r.get("date")), key=lambda r: str(r["date"]))
    if not rows:
        with engine.begin() as c:
            rid = c.execute(text("""
                INSERT INTO forecast_feed_fetches (feed_key, connector, params, fetch_day, state, rows_count)
                VALUES (:k, :conn, CAST(:params AS jsonb), :d, 'empty', 0) RETURNING id
            """), base).scalar()
        return fc_fetch_view_by_id(rid)
    content = json.dumps(rows, sort_keys=True, separators=(",", ":"), default=str)
    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    columns = sorted({k for r in rows for k in r if k != "date"})
    meta = {**base, "sha": sha, "n": len(rows), "first": str(rows[0]["date"])[:10],
            "last": str(rows[-1]["date"])[:10], "cols": json.dumps(columns)}
    with engine.begin() as c:
        prev = c.execute(text("""
            SELECT id, content_sha256 FROM forecast_feed_fetches
             WHERE feed_key = :k AND state = 'new' ORDER BY id DESC LIMIT 1
        """), {"k": key}).first()
        if prev is not None and prev[1] == sha:
            rid = c.execute(text("""
                INSERT INTO forecast_feed_fetches (feed_key, connector, params, fetch_day, state,
                    content_sha256, version_id, rows_count, first_date, last_date, columns)
                VALUES (:k, :conn, CAST(:params AS jsonb), :d, 'unchanged', :sha, :v, :n,
                        CAST(:first AS date), CAST(:last AS date), CAST(:cols AS jsonb)) RETURNING id
            """), {**meta, "v": int(prev[0])}).scalar()
        else:
            rid = c.execute(text("""
                INSERT INTO forecast_feed_fetches (feed_key, connector, params, fetch_day, state,
                    content_sha256, rows_count, first_date, last_date, columns, body)
                VALUES (:k, :conn, CAST(:params AS jsonb), :d, 'new', :sha, :n,
                        CAST(:first AS date), CAST(:last AS date), CAST(:cols AS jsonb), :body) RETURNING id
            """), {**meta, "body": gzip.compress(content.encode("utf-8"))}).scalar()
    return fc_fetch_view_by_id(rid)


def fc_fetch_view_by_id(fetch_id: int) -> dict[str, Any] | None:
    with engine.connect() as c:
        row = c.execute(text(f"SELECT {_FC_FETCH_COLUMNS} FROM forecast_feed_fetches WHERE id = :id"),
                        {"id": int(fetch_id)}).first()
    return fc_fetch_view(row)


def fc_refresh_feeds(forecast: dict, day: date, *, force: bool = False) -> dict[str, dict]:
    """Every feed of a forecast, fetched for `day`: {feed key: its fetch}."""
    out = {}
    for spec in fc_json(forecast.get("feeds")) or []:
        out[spec["key"]] = fc_refresh_feed(spec, day, force=force)
    return out


def fc_current_feeds(forecast: dict) -> dict[str, dict]:
    """Every feed of a forecast at its last usable fetch, without fetching: {feed key: fetch}."""
    out = {}
    for spec in fc_json(forecast.get("feeds")) or []:
        out[spec["key"]] = fc_latest_fetch(fc_feed_key(spec), usable=True)
    return out


# ── A service's setup, from the versions of its feeds ────────────────────────

def fc_series(fetch: dict | None, column: str, *, complete_only: bool = False) -> FE.Series:
    rows = fc_version_rows((fetch or {}).get("version_id"))
    if complete_only:
        rows = [r for r in rows if r.get("complete", 1) not in (0, 0.0)]
    return FE.series_from_rows(rows, column, name=column)


def fc_lag_days(series: FE.Series, day: date) -> int | None:
    last = series.last_observed()
    if last is None:
        return None
    return max(0, (day - series.period_end(last)).days)


def fc_setup(forecast: dict, service: dict, fetches: dict[str, dict], day: date
             ) -> tuple[FE.Setup | None, dict[str, Any]]:
    """The engine's setup of one service on `day`, and its lineage: which version of which
    feed each series came from, and how late each was."""
    target = service.get("target") or {}
    lineage: dict[str, Any] = {"target": None, "predictors": []}
    tf = fetches.get(target.get("feed"))
    if not target or tf is None or tf.get("version_id") is None:
        return None, lineage
    t = fc_series(tf, target["column"], complete_only=True)
    lineage["target"] = {"feed": target["feed"], "column": target["column"], "fetch_id": tf["fetch_id"],
                         "version_id": tf["version_id"], "last_date": fc_iso(t.dates[t.last_observed()])
                         if t.last_observed() is not None else None, "lag_days": fc_lag_days(t, day)}
    if t.last_observed() is None:
        return None, lineage
    exo, lags = {}, {}
    for p in service.get("predictors") or []:
        pf = fetches.get(p.get("feed"))
        if pf is None or pf.get("version_id") is None:
            lineage["predictors"].append({**p, "missing": True})
            continue
        s = fc_series(pf, p["column"])
        if s.last_observed() is None:
            lineage["predictors"].append({**p, "missing": True})
            continue
        name = f"{p['feed']}.{p['column']}"
        exo[name], lags[name] = s, fc_lag_days(s, day) or 0
        lineage["predictors"].append({**p, "fetch_id": pf["fetch_id"], "version_id": pf["version_id"],
                                      "last_date": fc_iso(s.dates[s.last_observed()]), "lag_days": lags[name]})
    setup = FE.Setup(target=t, exogenous=exo, target_lag_days=fc_lag_days(t, day) or 0, exo_lags=lags,
                     horizon_days=int(forecast.get("horizon_days") or 14))
    return setup, lineage


def fc_thresholds(service: dict, setup: FE.Setup, day: date) -> dict | None:
    return FE.service_thresholds(setup.target, day, strained=service.get("strained"),
                                 critical=service.get("critical"), capacity=service.get("capacity"),
                                 window=setup.window)


def fc_latest_backtest(forecast_id: str) -> dict[str, Any] | None:
    with engine.connect() as c:
        row = c.execute(text("""
            SELECT id, made_at, triggered_by, state, passed, services FROM forecast_backtests
             WHERE forecast_id = :id AND state IN ('done', 'partial') ORDER BY made_at DESC, id DESC LIMIT 1
        """), {"id": forecast_id}).mappings().first()
    if row is None:
        return None
    return {**dict(row), "services": fc_json(row["services"]) or {}, "made_at": fc_iso(row["made_at"])}


def fc_model_of(forecast: dict, service_key: str, backtest: dict | None) -> tuple[str, str]:
    """The candidate a service runs on, and why: the one set on the forecast, or (`auto`) the
    best of the last scores on past seasons, the boosted quantiles before any score."""
    asked = (fc_json(forecast.get("settings")) or {}).get("model") or "auto"
    if asked != "auto" and asked in FE.CANDIDATES:
        return asked, "set"
    scores = ((backtest or {}).get("services") or {}).get(service_key) or {}
    if scores.get("best") in FE.CANDIDATES:
        return scores["best"], f"best on past seasons (scores {backtest['id']})"
    return FE.CANDIDATE_BOOSTED, "default: no scores on past seasons yet"


def fc_compute(forecast: dict, fetches: dict[str, dict], day: date) -> dict[str, Any]:
    """The forecast of every service on `day` from the given feed versions: what a run stores,
    and what a preview shows."""
    from threadpoolctl import threadpool_limits
    backtest = fc_latest_backtest(forecast["id"])
    services: dict[str, Any] = {}
    with threadpool_limits(1):
        for s in fc_services(forecast["id"]):
            base = {"label": s["label"], "unit": s.get("unit"), "note": s.get("note"),
                    "capacity": s.get("capacity")}
            if not s.get("target"):
                services[s["key"]] = {**base, "state": "awaiting_data"}
                continue
            setup, lineage = fc_setup(forecast, s, fetches, day)
            if setup is None:
                services[s["key"]] = {**base, "state": "no_data", "lineage": lineage}
                continue
            candidate, why = fc_model_of(forecast, s["key"], backtest)
            try:
                out = FE.forecast_service(setup, candidate, thresholds=fc_thresholds(s, setup, day))
            except Exception as e:                           # noqa: BLE001 - said in the run
                logger.warning(f"forecast {forecast['id']} {s['key']}: {e}", exc_info=True)
                out = {"state": "error", "error": f"{type(e).__name__}: {e}"[:300]}
            if out.get("model"):
                out["model"]["why"] = why
                out["model"]["backtest_id"] = (backtest or {}).get("id")
            services[s["key"]] = {**base, **out, "lineage": lineage}
    return services


def fc_level(services: dict[str, Any], field: str = "level_now") -> str | None:
    return FE.worst_level(s.get(field) for s in services.values())


def fc_changes(forecast: dict, fetches: dict[str, dict], services: dict[str, Any],
               previous: dict | None, day: date) -> list[dict[str, Any]]:
    """What moved since the run before: a feed with new data, a feed that failed or is late,
    a level that changed."""
    out: list[dict[str, Any]] = []
    prev_inputs = (previous or {}).get("inputs") or {}
    prev_services = (previous or {}).get("services") or {}
    for spec in fc_json(forecast.get("feeds")) or []:
        k, f = spec["key"], fetches.get(spec["key"]) or {}
        if f.get("state") in ("error", "empty"):
            out.append({"kind": "feed_failed", "feed": k, "detail": f.get("error") or f.get("state")})
        before = (prev_inputs.get(k) or {}).get("version_id")
        if previous is not None and f.get("version_id") and f.get("version_id") != before:
            out.append({"kind": "new_data", "feed": k, "last_date": f.get("last_date"),
                        "before": (prev_inputs.get(k) or {}).get("last_date")})
        last = f.get("last_date")
        if last and spec.get("lag_days") is not None:
            late = (day - date.fromisoformat(last)).days - int(spec["lag_days"])
            if late > FORECAST_FEED_LATE_DAYS:
                out.append({"kind": "feed_late", "feed": k, "last_date": last, "days_late": late})
    for key, s in services.items():
        p = prev_services.get(key) or {}
        for field in ("level_now", "level_high_end"):
            if previous is not None and s.get(field) != p.get(field) and (s.get(field) or p.get(field)):
                out.append({"kind": "level_changed", "service": key, "level": field,
                            "from": p.get(field), "to": s.get(field)})
    return out


def fc_previous_run(forecast_id: str, day: date) -> dict | None:
    with engine.connect() as c:
        row = c.execute(text("""
            SELECT id, run_day, inputs, services FROM forecast_runs
             WHERE forecast_id = :id AND run_day < :d ORDER BY run_day DESC LIMIT 1
        """), {"id": forecast_id, "d": day}).mappings().first()
    if row is None:
        return None
    return {"id": row["id"], "run_day": row["run_day"], "inputs": fc_json(row["inputs"]) or {},
            "services": fc_json(row["services"]) or {}}


def fc_make_run(forecast_id: str, day: date, triggered_by: str, *, fetch: bool = True) -> dict[str, Any]:
    """Make the run of `day`, once: refresh the feeds, forecast every service, keep it. A day
    that has its run already keeps it (`existing`): a past forecast is never made again."""
    with engine.connect() as c:
        forecast = c.execute(text("SELECT * FROM forecasts WHERE id = :id"), {"id": forecast_id}).mappings().first()
        made = c.execute(text("SELECT id FROM forecast_runs WHERE forecast_id = :id AND run_day = :d"),
                         {"id": forecast_id, "d": day}).scalar()
    if forecast is None:
        raise ValueError(f"no forecast {forecast_id}")
    if made is not None:
        return {"state": "existing", "run_id": int(made), "run_day": day.isoformat()}
    forecast = dict(forecast)
    fetches = fc_refresh_feeds(forecast, day) if fetch else fc_current_feeds(forecast)
    services = fc_compute(forecast, fetches, day)
    previous = fc_previous_run(forecast_id, day)
    inputs = {spec["key"]: {**(fetches.get(spec["key"]) or {}), "feed_key": fc_feed_key(spec)}
              for spec in fc_json(forecast["feeds"]) or []}
    # The answers of the evidence the forecast stood on that day, each by its version.
    inputs["_questions"] = fc_questions_in_use(forecast_id)
    changes = fc_changes(forecast, fetches, services, previous, day)
    with_data = [s for s in services.values() if s.get("state") not in ("awaiting_data",)]
    state = "done" if with_data and all(s.get("state") == "done" for s in with_data) else "partial"
    with engine.begin() as c:
        rid = c.execute(text("""
            INSERT INTO forecast_runs (forecast_id, run_day, triggered_by, state, level, inputs, services, changes)
            VALUES (:id, :d, :by, :state, :level, CAST(:inputs AS jsonb), CAST(:services AS jsonb),
                    CAST(:changes AS jsonb))
            ON CONFLICT (forecast_id, run_day) DO NOTHING RETURNING id
        """), {"id": forecast_id, "d": day, "by": triggered_by, "state": state, "level": fc_level(services),
               "inputs": fc_dumps(inputs), "services": fc_dumps(services),
               "changes": fc_dumps(changes)}).scalar()
    if rid is None:
        return {"state": "existing", "run_day": day.isoformat()}
    if any(ch.get("kind") == "level_changed" for ch in changes):
        # Whoever asked for it hears of a level that changed (api/forecast_sharing.py); never raises.
        from .forecast_sharing import fc_notify_levels
        fc_notify_levels(forecast_id, int(rid))
    if fc_holds_service_data(forecast):
        fc_log_access(forecast_id, None, "run", detail={"run_id": int(rid), "run_day": day.isoformat(),
                                                         "by": triggered_by})
    return {"state": state, "run_id": int(rid), "run_day": day.isoformat(), "level": fc_level(services),
            "changes": len(changes)}


def fc_make_backtest(forecast_id: str, triggered_by: str, *, seasons: int = 5,
                     day: date | None = None) -> dict[str, Any]:
    """Score every service with data on its past seasons, from the current versions of its
    feeds (each predictor as late as it is on `day`), and keep the scores."""
    from threadpoolctl import threadpool_limits
    with engine.connect() as c:
        forecast = c.execute(text("SELECT * FROM forecasts WHERE id = :id"), {"id": forecast_id}).mappings().first()
    if forecast is None:
        raise ValueError(f"no forecast {forecast_id}")
    forecast = dict(forecast)
    day = day or run_day()
    fetches = fc_current_feeds(forecast)
    if not any(f and f.get("version_id") for f in fetches.values()):
        fetches = fc_refresh_feeds(forecast, day)
    services: dict[str, Any] = {}
    with threadpool_limits(1):
        for s in fc_services(forecast_id):
            if not s.get("target"):
                continue
            setup, lineage = fc_setup(forecast, s, fetches, day)
            if setup is None:
                services[s["key"]] = {"state": "no_data", "lineage": lineage}
                continue
            fixed = None
            if s.get("strained") is not None and s.get("critical") is not None:
                fixed = {"strained": s["strained"], "critical": s["critical"], "source": "manual"}
            elif s.get("capacity"):
                fixed = FE.service_thresholds(setup.target, day, capacity=s["capacity"])
            try:
                # A daily series trains on every third day as an origin: three years of days
                # times the steps ahead would otherwise make each fit seven times a weekly one's.
                res = FE.backtest(setup, seasons=seasons, fixed_thresholds=fixed,
                                  candidates=FORECAST_BACKTEST_CANDIDATES,
                                  stride=3 if setup.step == 1 else 1)
            except Exception as e:                           # noqa: BLE001 - said in the scores
                logger.warning(f"forecast {forecast_id} backtest {s['key']}: {e}", exc_info=True)
                res = {"state": "error", "error": f"{type(e).__name__}: {e}"[:300]}
            services[s["key"]] = {**res, "label": s["label"], "lineage": lineage}
    scored = [v for v in services.values() if v.get("state") == "done"]
    state = "done" if scored and len(scored) == len(services) else ("partial" if scored else "error")
    passed = bool(scored) and all((v.get("gate") or {}).get("passed") for v in scored)
    inputs = {k: f for k, f in fetches.items()}
    with engine.begin() as c:
        bid = c.execute(text("""
            INSERT INTO forecast_backtests (forecast_id, triggered_by, state, inputs, services, passed)
            VALUES (:id, :by, :state, CAST(:inputs AS jsonb), CAST(:services AS jsonb), :passed) RETURNING id
        """), {"id": forecast_id, "by": triggered_by, "state": state, "passed": passed,
               "inputs": fc_dumps(inputs), "services": fc_dumps(services)}).scalar()
    return {"state": state, "backtest_id": int(bid), "passed": passed}


def fc_backtest_due(forecast_id: str) -> bool:
    with engine.connect() as c:
        last = c.execute(text("""
            SELECT MAX(made_at) FROM forecast_backtests WHERE forecast_id = :id AND state IN ('done', 'partial')
        """), {"id": forecast_id}).scalar()
    if last is None:
        return True
    last = last if last.tzinfo else last.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - last >= timedelta(days=FORECAST_BACKTEST_EVERY_DAYS)


def fc_daily(forecast_id: str, day: date, triggered_by: str, *, backtest: bool = True) -> dict[str, Any]:
    """The schedule's day of one forecast: what changed in its evidence, its run, then (unless
    `backtest` is False, the schedule making them after every forecast's run) its scores when
    they are a week old."""
    try:
        proposed = fc_propose_changes(forecast_id)
    except Exception as e:                                   # noqa: BLE001 - the run goes on
        logger.warning(f"forecast {forecast_id}: questions not read again ({redact_keys(e)})")
        proposed = {}
    out = {"run": fc_make_run(forecast_id, day, triggered_by),
           "proposed": {q: v for q, v in proposed.items() if v is not None}}
    if backtest and fc_backtest_due(forecast_id):
        out["backtest"] = fc_make_backtest(forecast_id, triggered_by, day=day)
    return out


def fc_scores_key(forecast_id: str) -> str:
    """The key of a forecast's scores in `scheduled_job_run`: a record of their own, beside
    the day's run, so the scores of one forecast never hold back another's run."""
    return f"{forecast_id}:scores"


def fc_daily_scores(forecast_id: str, day: date, triggered_by: str) -> dict[str, Any]:
    """The scores of one forecast, made by the schedule after every forecast's run of the day."""
    return {"backtest": fc_make_backtest(forecast_id, triggered_by, day=day)}


def fc_scores_outcome(result: dict) -> dict:
    """The record of one forecast's scores made by the schedule. Pure."""
    bt = (result if isinstance(result, dict) else {}).get("backtest") or {}
    state = "done" if bt.get("state") == "done" else "partial"
    return {"state": state, "error": None if state == "done" else f"scores {bt.get('state')}",
            "detail": {"kind": "scores", "backtest": bt or None}}


def fc_job_outcome(result: dict) -> dict:
    """The record of one forecast's scheduled day (`scheduled_job_run`). Pure."""
    result = result if isinstance(result, dict) else {}
    run = result.get("run") or {}
    bt = result.get("backtest") or {}
    state = "done" if run.get("state") in ("done", "existing") and bt.get("state", "done") == "done" else "partial"
    error = None
    if state == "partial":
        error = (f"run {run.get('state')}" + (f", scores {bt.get('state')}" if bt else ""))
    return {"state": state, "error": error,
            "detail": {"kind": "daily", "run": run, "backtest": bt or None}}


def fc_active_forecasts() -> list[str]:
    """The forecasts the schedule runs. Raises on a database error."""
    with engine.connect() as c:
        return [str(r[0]) for r in c.execute(text(
            "SELECT id FROM forecasts WHERE status = ANY(:s) ORDER BY created_at"),
            {"s": list(FORECAST_RUNNING_STATUSES)})]


# ── Work in the background ───────────────────────────────────────────────────

_fc_busy: dict[str, dict[str, Any]] = {}
_fc_busy_lock = threading.Lock()


def fc_start(forecast_id: str, kind: str, fn) -> dict[str, Any]:
    """Run `fn` in a thread of its own, recorded as a run of the forecasts job by hand; one
    piece of work per forecast at a time (409 otherwise)."""
    with _fc_busy_lock:
        busy = _fc_busy.get(forecast_id)
        if busy is not None:
            raise HTTPException(status_code=409, detail=say(
                f"This forecast is already busy: {busy['kind']}", f"Cette prévision travaille déjà : {busy['kind']}"))
        started = {"kind": kind, "started_at": datetime.now(timezone.utc).isoformat()}
        _fc_busy[forecast_id] = started

    def work():
        try:
            run_recorded(FORECAST_JOB, forecast_id, fn, triggered_by="manual",
                         outcome=lambda r: {"state": "done" if (r or {}).get("state") in ("done", "existing")
                                            else "partial", "detail": {"kind": kind, **(r or {})}})
        finally:
            with _fc_busy_lock:
                _fc_busy.pop(forecast_id, None)

    threading.Thread(target=work, daemon=True, name=f"forecast-{kind}").start()
    return started


def fc_busy(forecast_id: str) -> dict[str, Any] | None:
    with _fc_busy_lock:
        return dict(_fc_busy[forecast_id]) if forecast_id in _fc_busy else None


# ── Views ────────────────────────────────────────────────────────────────────

def fc_run_summary(row: Any) -> dict[str, Any]:
    m = dict(row)
    services = fc_json(m.get("services")) or {}
    return {"run_id": int(m["id"]), "run_day": fc_iso(m["run_day"]), "made_at": fc_iso(m["made_at"]),
            "triggered_by": m["triggered_by"], "state": m["state"], "level": m.get("level"),
            "services": {k: {f: v.get(f) for f in ("state", "level_now", "level_expected", "level_high_end",
                                                   "strained_from", "phase", "last_observed")}
                         for k, v in services.items()},
            "changes": fc_json(m.get("changes")) or []}


def fc_backtest_summary(row: dict | None) -> dict[str, Any] | None:
    if row is None:
        return None
    services = row.get("services") or {}
    return {"backtest_id": int(row["id"]), "made_at": fc_iso(row["made_at"]),
            "triggered_by": row.get("triggered_by"), "state": row.get("state"), "passed": row.get("passed"),
            "services": {k: {"best": v.get("best"), "gate": v.get("gate"), "summary": v.get("summary"),
                             "state": v.get("state")} for k, v in services.items()}}


def fc_view(row: dict, *, full: bool = False) -> dict[str, Any]:
    settings = fc_json(row.get("settings")) or {}
    out = {"id": row["id"], "name": row["name"], "place": row["place"], "status": row["status"],
           "horizon_days": row["horizon_days"], "template": row.get("template"),
           "model": settings.get("model") or "auto",
           "data_agreement_signed": bool(settings.get("data_agreement_signed")),
           "services_confirmed": bool(settings.get("services_confirmed")),
           "created_at": fc_iso(row.get("created_at")), "updated_at": fc_iso(row.get("updated_at"))}
    if row.get("_role"):
        out["my_role"] = row["_role"]
    if full:
        out["feeds"] = [{k: spec.get(k) for k in ("key", "connector", "params", "columns", "label", "lag_days")}
                        for spec in fc_json(row.get("feeds")) or []]
    return out


# ── Routes ───────────────────────────────────────────────────────────────────

@app.get("/forecast-templates")
def list_forecast_templates() -> dict[str, Any]:
    """The templates a new forecast starts from: its feeds and its services."""
    return {"templates": [{"id": k, "name": t["name"], "place": t["place"], "horizon_days": t["horizon_days"],
                           "feeds": t["feeds"], "services": t["services"]} for k, t in FORECAST_TEMPLATES.items()]}


@app.get("/forecasts")
def list_forecasts(request: Request = None, include_archived: bool = False) -> dict[str, Any]:
    """The forecasts of this key (every one for the master key): those it made and those shared
    with it, each with its last run and the key's role in it."""
    caller = caller_of(request)
    master = caller.kind == "master"
    params = {"uid": caller.user_id or ""}
    cond = "TRUE" if master else "(f.owner_user_id = :uid OR m.role IS NOT NULL)"
    if not include_archived:
        cond += " AND f.status <> 'archived'"
    with engine.connect() as c:
        rows = c.execute(text(f"""
            SELECT f.*, m.role AS member_role, r.id AS run_id, r.run_day, r.made_at, r.triggered_by,
                   r.state AS run_state, r.level, r.services AS run_services, r.changes
              FROM forecasts f
              LEFT JOIN forecast_members m ON m.forecast_id = f.id AND m.user_id = :uid
              LEFT JOIN LATERAL (SELECT * FROM forecast_runs x WHERE x.forecast_id = f.id
                                  ORDER BY x.run_day DESC LIMIT 1) r ON TRUE
             WHERE {cond} ORDER BY f.created_at
        """), params).mappings().all()
    out = []
    for r in rows:
        own = master or (caller.user_id and r["owner_user_id"] == caller.user_id)
        item = fc_view({**dict(r), "_role": FORECAST_OWNER if own else r["member_role"]})
        item["last_run"] = (fc_run_summary({"id": r["run_id"], "run_day": r["run_day"], "made_at": r["made_at"],
                                            "triggered_by": r["triggered_by"], "state": r["run_state"],
                                            "level": r["level"], "services": r["run_services"],
                                            "changes": r["changes"]}) if r["run_id"] is not None else None)
        out.append(item)
    return {"forecasts": out}


@app.post("/forecasts")
def create_forecast(body: ForecastIn, request: Request = None) -> dict[str, Any]:
    """A new forecast from a template, with its feeds and its services, in development. Its
    first run and its first scores are made by the next look of the schedule, or at once by
    `POST /forecasts/{id}/runs` and `POST /forecasts/{id}/backtests`."""
    tpl = FORECAST_TEMPLATES.get(body.template or "geneva-respiratory")
    if tpl is None:
        raise HTTPException(status_code=422, detail=say(
            f"unknown template; known: {', '.join(FORECAST_TEMPLATES)}",
            f"modèle inconnu ; connus : {', '.join(FORECAST_TEMPLATES)}"))
    caller = caller_of(request)
    horizon = int(body.horizon_days or tpl["horizon_days"])
    if not FORECAST_HORIZON_DAYS[0] <= horizon <= FORECAST_HORIZON_DAYS[1]:
        raise HTTPException(status_code=422, detail=say("horizon_days must be between 7 and 28",
                                                        "horizon_days doit être entre 7 et 28"))
    fid = FORECAST_ID_PREFIX + uuid.uuid4().hex[:12]
    with engine.begin() as c:
        if caller.kind != "master":
            n = c.execute(text("SELECT COUNT(*) FROM forecasts WHERE owner_user_id = :u AND status <> 'archived'"),
                          {"u": caller.user_id}).scalar()
            if int(n or 0) >= FORECASTS_PER_USER_MAX:
                raise HTTPException(status_code=409, detail=say(
                    f"A key holds at most {FORECASTS_PER_USER_MAX} forecasts; archive one first.",
                    f"Une clé tient au plus {FORECASTS_PER_USER_MAX} prévisions ; archivez-en une d'abord."))
        c.execute(text("""
            INSERT INTO forecasts (id, owner_user_id, name, place, horizon_days, status, template, feeds,
                                   settings, created_by)
            VALUES (:id, :owner, :name, :place, :h, 'development', :tpl, CAST(:feeds AS jsonb),
                    CAST(:settings AS jsonb), :by)
        """), {"id": fid, "owner": caller.user_id if caller.kind != "master" else None,
               "name": (body.name or tpl["name"]).strip()[:200], "place": (body.place or tpl["place"]).strip()[:120],
               "h": horizon, "tpl": body.template or "geneva-respiratory", "feeds": json.dumps(tpl["feeds"]),
               "settings": json.dumps({"model": "auto"}), "by": actor_of(request)})
        for pos, s in enumerate(tpl["services"]):
            c.execute(text("""
                INSERT INTO forecast_services (forecast_id, key, label, unit, position, target, predictors, note)
                VALUES (:id, :key, :label, :unit, :pos, CAST(:target AS jsonb), CAST(:pred AS jsonb), :note)
            """), {"id": fid, "key": s["key"], "label": s["label"], "unit": s.get("unit"), "pos": pos,
                   "target": json.dumps(s.get("target")), "pred": json.dumps(s.get("predictors") or []),
                   "note": s.get("note")})
    return get_forecast(fid, request)


@app.get("/forecasts/{forecast_id}")
def get_forecast(forecast_id: str, request: Request = None) -> dict[str, Any]:
    """A forecast: its feeds at their last fetch, its services, its last run, its last scores
    on past seasons, what it is doing now and its recent recorded work."""
    from .scheduled_jobs import JOB_FORECASTS, job_schedule
    row = fc_load(forecast_id, request)
    out = fc_view(row, full=True)
    for f in out["feeds"]:
        spec = next(s for s in fc_json(row["feeds"]) if s["key"] == f["key"])
        f["last_fetch"] = fc_latest_fetch(fc_feed_key(spec))
        f["version"] = fc_latest_fetch(fc_feed_key(spec), usable=True)
    out["services"] = fc_services(forecast_id)
    with engine.connect() as c:
        last = c.execute(text("""
            SELECT id, run_day, made_at, triggered_by, state, level, services, changes FROM forecast_runs
             WHERE forecast_id = :id ORDER BY run_day DESC LIMIT 1
        """), {"id": forecast_id}).mappings().first()
        work = c.execute(text("""
            SELECT id, run_day, triggered_by, state, started_at, finished_at, error, detail
              FROM scheduled_job_run WHERE job = :job AND scenario_id IN (:id, :scores)
             ORDER BY started_at DESC, id DESC LIMIT 5
        """), {"job": FORECAST_JOB, "id": forecast_id, "scores": fc_scores_key(forecast_id)}).mappings().all()
    out["last_run"] = fc_run_summary(last) if last is not None else None
    out["last_backtest"] = fc_backtest_summary(fc_latest_backtest(forecast_id))
    out["busy"] = fc_busy(forecast_id)
    out["schedule"] = job_schedule(JOB_FORECASTS)
    out["recent_work"] = [{"id": int(w["id"]), "run_day": fc_iso(w["run_day"]), "triggered_by": w["triggered_by"],
                           "state": w["state"], "started_at": fc_iso(w["started_at"]),
                           "finished_at": fc_iso(w["finished_at"]), "error": w["error"],
                           "kind": (fc_json(w["detail"]) or {}).get("kind")} for w in work]
    return out


@app.patch("/forecasts/{forecast_id}")
def update_forecast(forecast_id: str, body: ForecastPatchIn, request: Request = None) -> dict[str, Any]:
    """Its name, place, horizon, model and status. `shadow` asks for the data agreement signed
    and the last scores on past seasons passed; `in_service` asks for a shadow forecast whose
    lead time and high end the services confirmed."""
    row = fc_load(forecast_id, request, write=True)
    settings = fc_json(row.get("settings")) or {}
    sets, params = [], {"id": forecast_id}
    if body.name is not None:
        if not body.name.strip():
            raise HTTPException(status_code=422, detail=say("name is empty", "le nom est vide"))
        sets.append("name = :name")
        params["name"] = body.name.strip()[:200]
    if body.place is not None:
        sets.append("place = :place")
        params["place"] = body.place.strip()[:120]
    if body.horizon_days is not None:
        if not FORECAST_HORIZON_DAYS[0] <= body.horizon_days <= FORECAST_HORIZON_DAYS[1]:
            raise HTTPException(status_code=422, detail=say("horizon_days must be between 7 and 28",
                                                            "horizon_days doit être entre 7 et 28"))
        sets.append("horizon_days = :h")
        params["h"] = int(body.horizon_days)
    if body.model is not None:
        if body.model not in FORECAST_MODELS:
            raise HTTPException(status_code=422, detail=say(
                f"model must be one of {', '.join(FORECAST_MODELS)}",
                f"le modèle doit être l'un de {', '.join(FORECAST_MODELS)}"))
        settings["model"] = body.model
    for flag in ("data_agreement_signed", "services_confirmed"):
        value = getattr(body, flag)
        if value is not None:
            settings[flag] = bool(value)
            settings[f"{flag}_by"] = actor_of(request)
            settings[f"{flag}_at"] = datetime.now(timezone.utc).isoformat()
    if body.status is not None:
        status = body.status.strip().lower()
        if status not in FORECAST_STATUSES:
            raise HTTPException(status_code=422, detail=say(
                f"status must be one of {', '.join(FORECAST_STATUSES)}",
                f"le statut doit être l'un de {', '.join(FORECAST_STATUSES)}"))
        refused = fc_status_refusal(forecast_id, row["status"], status, settings)
        if refused:
            raise HTTPException(status_code=409, detail=refused)
        sets.append("status = :status")
        params["status"] = status
    sets.append("settings = CAST(:settings AS jsonb)")
    params["settings"] = json.dumps(settings)
    with engine.begin() as c:
        c.execute(text(f"UPDATE forecasts SET {', '.join(sets)}, updated_at = NOW() WHERE id = :id"), params)
    return get_forecast(forecast_id, request)


def fc_status_refusal(forecast_id: str, current: str, status: str, settings: dict) -> str | None:
    """Why a forecast may not take `status` now (the two gates of the roadmap), or None."""
    if status == "shadow" and current != "shadow":
        if not settings.get("data_agreement_signed"):
            return say("The shadow season waits for the data agreement with the services.",
                       "La saison à blanc attend l'accord sur les données avec les services.")
        bt = fc_latest_backtest(forecast_id)
        if not bt or not bt.get("passed"):
            return say("The shadow season waits for scores that beat the seasonal baseline on past seasons.",
                       "La saison à blanc attend des scores qui battent la référence saisonnière sur les saisons passées.")
    if status == "in_service" and current != "in_service":
        if current != "shadow":
            return say("A forecast goes into service after its shadow season.",
                       "Une prévision entre en service après sa saison à blanc.")
        if not settings.get("services_confirmed"):
            return say("Service waits for the services to confirm its lead time and its high end.",
                       "La mise en service attend que les services confirment son avance et sa borne haute.")
    return None


@app.put("/forecasts/{forecast_id}/services/{key}")
def put_forecast_service(forecast_id: str, key: str, body: ForecastServiceIn, request: Request = None) -> dict[str, Any]:
    """Add or change a service: its series (a feed and a column of the forecast, or none while
    it waits for its data), its predictors, its capacity and its thresholds."""
    row = fc_load(forecast_id, request, write=True)
    key = key.strip().lower()
    if not key or len(key) > 60 or not all(ch.isalnum() or ch in "_-" for ch in key):
        raise HTTPException(status_code=422, detail=say("a service key is letters, digits, _ and -",
                                                        "une clé de service est faite de lettres, chiffres, _ et -"))
    feeds = {s["key"]: s for s in fc_json(row["feeds"]) or []}
    for ref in ([body.target] if body.target else []) + list(body.predictors or []):
        if ref.get("feed") not in feeds or not ref.get("column"):
            raise HTTPException(status_code=422, detail=say(
                f"a series names a feed of this forecast and a column: {ref}",
                f"une série nomme un flux de cette prévision et une colonne : {ref}"))
    if (body.strained is None) != (body.critical is None):
        raise HTTPException(status_code=422, detail=say("give both thresholds, or neither",
                                                        "donnez les deux seuils, ou aucun"))
    if body.strained is not None and body.critical is not None and body.critical <= body.strained:
        raise HTTPException(status_code=422, detail=say("the critical threshold is above the strained one",
                                                        "le seuil critique est au-dessus du seuil de tension"))
    with engine.begin() as c:
        n = c.execute(text("SELECT COUNT(*) FROM forecast_services WHERE forecast_id = :id AND key <> :k"),
                      {"id": forecast_id, "k": key}).scalar()
        if int(n or 0) >= FORECAST_SERVICES_MAX:
            raise HTTPException(status_code=409, detail=say(
                f"A forecast follows at most {FORECAST_SERVICES_MAX} services.",
                f"Une prévision suit au plus {FORECAST_SERVICES_MAX} services."))
        c.execute(text("""
            INSERT INTO forecast_services (forecast_id, key, label, unit, position, target, predictors,
                                           capacity, strained, critical, note)
            VALUES (:id, :k, :label, :unit, COALESCE(:pos, :n), CAST(:target AS jsonb), CAST(:pred AS jsonb),
                    :cap, :st, :cr, :note)
            ON CONFLICT (forecast_id, key) DO UPDATE SET
                label = EXCLUDED.label, unit = EXCLUDED.unit,
                position = COALESCE(:pos, forecast_services.position),
                target = EXCLUDED.target, predictors = EXCLUDED.predictors, capacity = EXCLUDED.capacity,
                strained = EXCLUDED.strained, critical = EXCLUDED.critical, note = EXCLUDED.note,
                updated_at = NOW()
        """), {"id": forecast_id, "k": key, "label": body.label.strip()[:200], "unit": (body.unit or None),
               "pos": body.position, "n": int(n or 0), "target": json.dumps(body.target),
               "pred": json.dumps(body.predictors or []), "cap": body.capacity, "st": body.strained,
               "cr": body.critical, "note": body.note})
        c.execute(text("UPDATE forecasts SET updated_at = NOW() WHERE id = :id"), {"id": forecast_id})
    return {"forecast_id": forecast_id, "services": fc_services(forecast_id)}


@app.delete("/forecasts/{forecast_id}/services/{key}")
def delete_forecast_service(forecast_id: str, key: str, request: Request = None) -> dict[str, Any]:
    """Stop following a service. Its past runs keep it, as they were made."""
    fc_load(forecast_id, request, write=True)
    with engine.begin() as c:
        n = c.execute(text("DELETE FROM forecast_services WHERE forecast_id = :id AND key = :k"),
                      {"id": forecast_id, "k": key}).rowcount
    if not n:
        raise HTTPException(status_code=404, detail=say("Service not found", "Service introuvable"))
    return {"forecast_id": forecast_id, "services": fc_services(forecast_id)}


@app.get("/forecasts/{forecast_id}/feeds")
def get_forecast_feeds(forecast_id: str, request: Request = None, limit: int = 30) -> dict[str, Any]:
    """Every feed with its freshness (how late its last value is, against its usual delay), its
    gaps over the last year, and its fetches, each with the version it holds or repeats."""
    row = fc_load(forecast_id, request)
    day = run_day()
    out = []
    for spec in fc_json(row["feeds"]) or []:
        key = fc_feed_key(spec)
        with engine.connect() as c:
            fetches = c.execute(text(f"""
                SELECT {_FC_FETCH_COLUMNS} FROM forecast_feed_fetches WHERE feed_key = :k
                 ORDER BY fetched_at DESC, id DESC LIMIT :n
            """), {"k": key, "n": max(1, min(int(limit), 200))}).all()
            versions = c.execute(text("SELECT COUNT(*) FROM forecast_feed_fetches WHERE feed_key = :k AND state = 'new'"),
                                 {"k": key}).scalar()
        views = [fc_fetch_view(f) for f in fetches]
        usable = next((v for v in views if v["state"] in ("new", "unchanged")), None)
        item = {k: spec.get(k) for k in ("key", "connector", "params", "columns", "label", "lag_days")}
        item.update({"versions": int(versions or 0), "fetches": views, "current": usable})
        if usable and usable.get("last_date"):
            delay = (day - date.fromisoformat(usable["last_date"])).days
            item["delay_days"] = delay
            item["late"] = spec.get("lag_days") is not None and delay - int(spec["lag_days"]) > FORECAST_FEED_LATE_DAYS
            item["gaps_last_year"] = fc_gaps(fc_version_rows(usable["version_id"]), day)
        out.append(item)
    return {"forecast_id": forecast_id, "day": day.isoformat(), "feeds": out}


def fc_gaps(rows: list[dict], day: date) -> dict[str, Any]:
    """The periods of the last year with no row, for a series of weekly or daily rows."""
    days = sorted({date.fromisoformat(str(r["date"])[:10]) for r in rows if r.get("date")})
    if len(days) < 2:
        return {"missing": None, "step_days": None}
    gaps = [(b - a).days for a, b in zip(days, days[1:], strict=False)]
    step = 7 if all(g % 7 == 0 for g in gaps) else 1
    since = day - timedelta(days=365)
    recent = [d for d in days if d >= since]
    if not recent:
        return {"missing": None, "step_days": step}
    expected = (recent[-1] - max(since, days[0])).days // step + 1
    return {"missing": max(0, expected - len(recent)), "step_days": step}


@app.post("/forecasts/{forecast_id}/feeds/refresh")
def refresh_forecast_feeds(forecast_id: str, request: Request = None) -> dict[str, Any]:
    """Fetch every feed again now, in the background; a new content becomes a new version."""
    row = fc_load(forecast_id, request, write=True)
    day = run_day()

    def work():
        fetched = fc_refresh_feeds(row, day, force=True)
        return {"state": "done" if all(f and f["state"] in ("new", "unchanged") for f in fetched.values())
                else "partial", "feeds": {k: (f or {}).get("state") for k, f in fetched.items()}}

    return {"forecast_id": forecast_id, "started": fc_start(forecast_id, "feeds", work)}


@app.get("/forecasts/{forecast_id}/runs")
def list_forecast_runs(forecast_id: str, request: Request = None, limit: int = 60) -> dict[str, Any]:
    """The runs of a forecast, newest first: their day, levels and what moved."""
    fc_load(forecast_id, request)
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT id, run_day, made_at, triggered_by, state, level, services, changes FROM forecast_runs
             WHERE forecast_id = :id ORDER BY run_day DESC LIMIT :n
        """), {"id": forecast_id, "n": max(1, min(int(limit), 400))}).mappings().all()
    return {"forecast_id": forecast_id, "runs": [fc_run_summary(r) for r in rows]}


@app.get("/forecasts/{forecast_id}/runs/{day}")
def get_forecast_run(forecast_id: str, day: str, request: Request = None) -> dict[str, Any]:
    """One run as it was made: every service's forecast, its baseline, its levels, its model,
    and the versions of the series it read."""
    fc_load(forecast_id, request)
    try:
        d = date.fromisoformat(day)
    except ValueError:
        raise HTTPException(status_code=422, detail=say("day is YYYY-MM-DD", "le jour s'écrit AAAA-MM-JJ")) from None
    with engine.connect() as c:
        r = c.execute(text("SELECT * FROM forecast_runs WHERE forecast_id = :id AND run_day = :d"),
                      {"id": forecast_id, "d": d}).mappings().first()
    if r is None:
        raise HTTPException(status_code=404, detail=say("No run that day", "Pas de passage ce jour-là"))
    return {**fc_run_summary(r), "forecast_id": forecast_id, "inputs": fc_json(r["inputs"]) or {},
            "services": fc_json(r["services"]) or {}}


@app.post("/forecasts/{forecast_id}/runs")
def start_forecast_run(forecast_id: str, request: Request = None) -> dict[str, Any]:
    """Make today's run now, in the background, when the day has none yet (409 otherwise: a
    run is made once, and read as it was made)."""
    fc_load(forecast_id, request, write=True)
    day = run_day()
    with engine.connect() as c:
        made = c.execute(text("SELECT id FROM forecast_runs WHERE forecast_id = :id AND run_day = :d"),
                         {"id": forecast_id, "d": day}).scalar()
    if made is not None:
        raise HTTPException(status_code=409, detail=say(
            "Today's run is made already; it is kept as it was made.",
            "Le passage du jour est déjà fait ; il est gardé tel qu'il a été fait."))
    started = fc_start(forecast_id, "run", lambda: fc_make_run(forecast_id, day, "manual"))
    return {"forecast_id": forecast_id, "run_day": day.isoformat(), "started": started}


@app.post("/forecasts/{forecast_id}/preview")
def preview_forecast(forecast_id: str, request: Request = None) -> dict[str, Any]:
    """The forecast every service would get now from the current versions of its feeds,
    without keeping it: what the setup shows while it is being changed."""
    row = fc_load(forecast_id, request, write=True)
    fetches = fc_current_feeds(row)
    if not any(f and f.get("version_id") for f in fetches.values()):
        raise HTTPException(status_code=409, detail=say(
            "No feed has been fetched yet: refresh the feeds first.",
            "Aucun flux n'a encore été lu : actualisez d'abord les flux."))
    day = run_day()
    return {"forecast_id": forecast_id, "day": day.isoformat(), "kept": False,
            "services": fc_compute(row, fetches, day)}


@app.get("/forecasts/{forecast_id}/backtests")
def list_forecast_backtests(forecast_id: str, request: Request = None, limit: int = 20) -> dict[str, Any]:
    """The scores on past seasons, newest first, with each service's verdict."""
    fc_load(forecast_id, request)
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT id, made_at, triggered_by, state, passed, services FROM forecast_backtests
             WHERE forecast_id = :id ORDER BY made_at DESC, id DESC LIMIT :n
        """), {"id": forecast_id, "n": max(1, min(int(limit), 100))}).mappings().all()
    return {"forecast_id": forecast_id,
            "backtests": [fc_backtest_summary({**dict(r), "services": fc_json(r["services"]) or {}}) for r in rows]}


@app.get("/forecasts/{forecast_id}/backtests/{backtest_id}")
def get_forecast_backtest(forecast_id: str, backtest_id: int, request: Request = None) -> dict[str, Any]:
    """One set of scores in full: per service, per season and per candidate."""
    fc_load(forecast_id, request)
    with engine.connect() as c:
        r = c.execute(text("SELECT * FROM forecast_backtests WHERE forecast_id = :id AND id = :b"),
                      {"id": forecast_id, "b": int(backtest_id)}).mappings().first()
    if r is None:
        raise HTTPException(status_code=404, detail=say("Scores not found", "Scores introuvables"))
    return {"backtest_id": int(r["id"]), "forecast_id": forecast_id, "made_at": fc_iso(r["made_at"]),
            "triggered_by": r["triggered_by"], "state": r["state"], "passed": r["passed"],
            "inputs": fc_json(r["inputs"]) or {}, "services": fc_json(r["services"]) or {}}


@app.post("/forecasts/{forecast_id}/backtests")
def start_forecast_backtest(forecast_id: str, request: Request = None) -> dict[str, Any]:
    """Score every candidate on past seasons again now, in the background (about a minute per
    service)."""
    fc_load(forecast_id, request, write=True)
    started = fc_start(forecast_id, "backtest", lambda: fc_make_backtest(forecast_id, "manual"))
    return {"forecast_id": forecast_id, "started": started}


# ── The season and the decisions (forecast phase F2) ─────────────────────────

@app.get("/forecasts/{forecast_id}/season")
def get_forecast_season(forecast_id: str, service: str, request: Request = None,
                        season: int | None = None) -> dict[str, Any]:
    """One service over a season: its observed values (from the version the season's last run
    read), the same weeks of the season before, the thresholds and phase of each run, and every
    forecast made during the season as it was made, so its accuracy shows."""
    fc_load(forecast_id, request)
    with engine.connect() as c:
        last = c.execute(text("""
            SELECT run_day, services -> :svc AS svc FROM forecast_runs
             WHERE forecast_id = :id AND services ? :svc
               AND (CAST(:season AS integer) IS NULL OR run_day <= make_date(CAST(:season AS integer) + 1, 6, 30))
             ORDER BY run_day DESC LIMIT 1
        """), {"id": forecast_id, "svc": service, "season": season}).mappings().first()
    if last is None:
        raise HTTPException(status_code=404, detail=say("No run of this service yet", "Pas encore de passage pour ce service"))
    svc = fc_json(last["svc"]) or {}
    s = season if season is not None else FE.season_of(last["run_day"])
    start, end = FE.season_bounds(s)
    target = ((svc.get("lineage") or {}).get("target") or {})
    observed, previous = [], []
    if target.get("version_id") and target.get("column"):
        series = FE.series_from_rows(fc_version_rows(target["version_id"]), target["column"])
        for d, v in zip(series.dates, series.values, strict=False):
            if start <= d <= end:
                observed.append({"date": d.isoformat(), "value": v})
            elif start - timedelta(days=364) <= d <= end - timedelta(days=364):
                previous.append({"date": (d + timedelta(days=364)).isoformat(), "value": v})
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT run_day, services -> :svc AS svc FROM forecast_runs
             WHERE forecast_id = :id AND run_day BETWEEN :a AND :b AND services ? :svc
             ORDER BY run_day
        """), {"id": forecast_id, "svc": service, "a": start, "b": end}).mappings().all()
    runs = []
    for r in rows:
        v = fc_json(r["svc"]) or {}
        q = v.get("quantiles") or {}
        if v.get("state") != "done" or not q:
            continue
        runs.append({"run_day": fc_iso(r["run_day"]), "dates": v.get("dates") or [],
                     "q10": q.get("0.1"), "q50": q.get("0.5"), "q90": q.get("0.9"),
                     "level_now": v.get("level_now"), "level_high_end": v.get("level_high_end"),
                     "phase": v.get("phase"), "model": (v.get("model") or {}).get("candidate")})
    return {"forecast_id": forecast_id, "service": service, "label": svc.get("label"), "unit": svc.get("unit"),
            "season": f"{s}-{(s + 1) % 100:02d}", "start": start.isoformat(), "end": end.isoformat(),
            "step_days": svc.get("step_days"), "thresholds": svc.get("thresholds"),
            "observed": observed, "previous_season": previous, "runs": runs}


@app.get("/forecasts/{forecast_id}/decisions")
def list_forecast_decisions(forecast_id: str, request: Request = None, limit: int = 100) -> dict[str, Any]:
    """The decision log, newest first: what was done about each alert, by whom, and the run
    and levels it answered."""
    fc_load(forecast_id, request)
    with engine.connect() as c:
        rows = c.execute(text(f"""
            SELECT id, run_id, run_day, service_key, level_now, level_high_end, action, note,
                   {actor_name_sql('actor')} AS actor_name, created_at
              FROM forecast_decisions WHERE forecast_id = :id
             ORDER BY created_at DESC, id DESC LIMIT :n
        """), {"id": forecast_id, "n": max(1, min(int(limit), 500))}).mappings().all()
    return {"forecast_id": forecast_id, "actions": list(FORECAST_DECISION_ACTIONS),
            "decisions": [{"id": int(r["id"]), "run_id": int(r["run_id"]), "run_day": fc_iso(r["run_day"]),
                           "service": r["service_key"], "level_now": r["level_now"],
                           "level_high_end": r["level_high_end"], "action": r["action"], "note": r["note"],
                           "by": r["actor_name"], "created_at": fc_iso(r["created_at"])} for r in rows]}


@app.post("/forecasts/{forecast_id}/decisions")
def add_forecast_decision(forecast_id: str, body: ForecastDecisionIn, request: Request = None) -> dict[str, Any]:
    """Record what was done about a service's alert, tied to a run (the last one by default)
    and to the levels that run gave. An entry is never changed: a correction is a new entry."""
    fc_load(forecast_id, request, need="decide")
    action = (body.action or "").strip().lower()
    if action not in FORECAST_DECISION_ACTIONS:
        raise HTTPException(status_code=422, detail=say(
            f"action must be one of {', '.join(FORECAST_DECISION_ACTIONS)}",
            f"l'action doit être l'une de {', '.join(FORECAST_DECISION_ACTIONS)}"))
    note = (body.note or "").strip()[:FORECAST_DECISION_NOTE_CHARS] or None
    if action == "other" and not note:
        raise HTTPException(status_code=422, detail=say("say in the note what was done",
                                                        "dites dans la note ce qui a été fait"))
    day = None
    if body.run_day:
        try:
            day = date.fromisoformat(body.run_day)
        except ValueError:
            raise HTTPException(status_code=422, detail=say("run_day is YYYY-MM-DD",
                                                            "run_day s'écrit AAAA-MM-JJ")) from None
    with engine.connect() as c:
        run = c.execute(text("""
            SELECT id, run_day, services -> :svc AS svc FROM forecast_runs
             WHERE forecast_id = :id AND (CAST(:d AS date) IS NULL OR run_day = CAST(:d AS date))
             ORDER BY run_day DESC LIMIT 1
        """), {"id": forecast_id, "svc": body.service, "d": day}).mappings().first()
    if run is None or run["svc"] is None:
        raise HTTPException(status_code=404, detail=say("No run of this service that day",
                                                        "Pas de passage de ce service ce jour-là"))
    svc = fc_json(run["svc"]) or {}
    with engine.begin() as c:
        did = c.execute(text("""
            INSERT INTO forecast_decisions (forecast_id, run_id, run_day, service_key, level_now, level_high_end,
                                            action, note, actor)
            VALUES (:id, :run, :d, :svc, :now, :high, :action, :note, :actor) RETURNING id
        """), {"id": forecast_id, "run": int(run["id"]), "d": run["run_day"], "svc": body.service,
               "now": svc.get("level_now"), "high": svc.get("level_high_end"), "action": action,
               "note": note, "actor": actor_of(request)}).scalar()
    return {"forecast_id": forecast_id, "decision_id": int(did), "run_day": fc_iso(run["run_day"])}


# ── The six questions of the evidence, L1 to L6 (forecast phase F3) ──────────
# Each question of the poster is answered by a review: its answer is a snapshot of what the
# review holds for it (its model design, its parameters, its thresholds, its papers), kept as
# a version. The forecast uses one version of each answer, and records it in every run; when
# the review changes (a new paper, a design generated again), the changed answer becomes a
# proposed version, which someone accepts or rejects: it never replaces the one in use alone.
# A forecast reads the versioned answers only, never a review's screens, so a review can keep
# moving without changing a forecast already made.

FORECAST_QUESTIONS: dict[str, dict[str, str]] = {
    "L1": {"title": "Predictors: which data predict demand, and where to get them", "part": "predictors"},
    "L2": {"title": "Transmission: R0, incubation, infectious period", "part": "parameters"},
    "L3": {"title": "Algorithm: which method worked best in published studies", "part": "algorithm"},
    "L4": {"title": "Outcome: calls, overload or beds", "part": "outcome"},
    "L5": {"title": "Alert thresholds: where normal, strained and critical begin", "part": "alert_thresholds"},
    "L6": {"title": "Living update: what was published since", "part": "papers"},
}
FORECAST_VERSION_STATES = ("in_use", "proposed", "superseded", "rejected")


def fc_provenance_ids(obj: Any) -> list[int]:
    """Every article id a part of a model design cites (its `provenance` lists), once. Pure."""
    found: set[int] = set()

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "provenance" and isinstance(v, list):
                    found.update(int(i) for i in v if isinstance(i, (int, float)))
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(obj)
    return sorted(found)


def fc_question_answer(question: str, scenario_id: str) -> dict[str, Any]:
    """What a review holds today for one question: the part of its model design the question
    reads, the papers that part cites, and the review's relevant papers (how many, the latest).
    Reads the database only: no model is called."""
    from .scenario_store import _get_scenario_threshold, relevant_gate_sql
    with engine.connect() as c:
        sc = c.execute(text("SELECT id, name FROM user_scenarios WHERE id = :s"), {"s": scenario_id}).mappings().first()
        st = c.execute(text("""
            SELECT variables_json, variables_generated_at, variables_validated FROM scenario_settings
             WHERE scenario_id = :s
        """), {"s": scenario_id}).mappings().first()
        papers = c.execute(text(f"""
            SELECT COUNT(*) AS n, MAX(ars.assigned_at) AS last
              FROM literature_document d JOIN article_scenarios ars ON ars.document_id = d.id
             WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
        """), {"sid": scenario_id, "thr": _get_scenario_threshold(scenario_id)}).mappings().first()
    vj = fc_json((st or {}).get("variables_json")) or {}
    spec = vj.get("model_spec") or {}
    part = FORECAST_QUESTIONS[question]["part"]
    if part == "predictors":
        body = [{k: f.get(k) for k in ("machine_name", "name", "label", "dtype", "source", "provenance")}
                for f in (spec.get("features") or []) if isinstance(f, dict)]
    elif part == "parameters":
        epi = spec.get("epidemic_parameters") or {}
        body = {"applicable": epi.get("applicable"), "params": epi.get("params") or {}}
    elif part == "algorithm":
        body = spec.get("algorithm") or {}
    elif part == "outcome":
        body = spec.get("outcome") or {}
    elif part == "alert_thresholds":
        body = vj.get("alert_thresholds") or {}
    else:
        body = {}
    return {
        "question": question, "scenario_id": scenario_id, "scenario_name": (sc or {}).get("name"),
        "part": part, "body": body, "cited_papers": fc_provenance_ids(body),
        "relevant_papers": int((papers or {}).get("n") or 0),
        "last_paper_at": fc_iso((papers or {}).get("last")),
        "design_generated_at": fc_iso((st or {}).get("variables_generated_at")),
        "design_validated": bool((st or {}).get("variables_validated")),
        "empty": not body and part != "papers",
    }


def fc_answer_sha(answer: dict) -> str:
    """What makes two answers the same: the part they read and, for the living update, the
    papers; not the moment they were read."""
    keep = {k: answer.get(k) for k in ("scenario_id", "part", "body")}
    if answer.get("part") == "papers":
        keep["papers"] = [answer.get("relevant_papers"), answer.get("last_paper_at")]
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def fc_version_view(r: Any) -> dict[str, Any] | None:
    if r is None:
        return None
    m = dict(r)
    return {"version": int(m["version"]), "state": m["state"], "scenario_id": m["scenario_id"],
            "answer": fc_json(m["answer"]) or {}, "made_at": fc_iso(m["made_at"]), "made_by": m.get("made_by_name"),
            "decided_at": fc_iso(m.get("decided_at")), "decided_by": m.get("decided_by_name")}


_FC_VERSION_COLUMNS = (f"version, state, scenario_id, answer, made_at, decided_at, "
                       f"{actor_name_sql('made_by')} AS made_by_name, {actor_name_sql('decided_by')} AS decided_by_name")


def fc_questions(forecast_id: str) -> list[dict[str, Any]]:
    """L1 to L6: the review each is tied to, the version of its answer in use, a proposed one
    waiting for a decision, and how many versions it has had."""
    with engine.connect() as c:
        links = {r["question"]: dict(r) for r in c.execute(text("""
            SELECT q.question, q.scenario_id, s.name AS scenario_name FROM forecast_questions q
              LEFT JOIN user_scenarios s ON s.id = q.scenario_id WHERE q.forecast_id = :id
        """), {"id": forecast_id}).mappings()}
        rows = c.execute(text(f"""
            SELECT question, {_FC_VERSION_COLUMNS} FROM forecast_question_versions
             WHERE forecast_id = :id AND state IN ('in_use', 'proposed') ORDER BY version
        """), {"id": forecast_id}).mappings().all()
        counts = dict(c.execute(text("""
            SELECT question, COUNT(*) FROM forecast_question_versions WHERE forecast_id = :id GROUP BY question
        """), {"id": forecast_id}).all())
    out = []
    for q, meta in FORECAST_QUESTIONS.items():
        link = links.get(q)
        mine = [r for r in rows if r["question"] == q]
        out.append({"question": q, "title": meta["title"], "part": meta["part"],
                    "scenario": ({"id": link["scenario_id"], "name": link["scenario_name"]}
                                 if link and link.get("scenario_id") else None),
                    "in_use": fc_version_view(next((r for r in mine if r["state"] == "in_use"), None)),
                    "proposal": fc_version_view(next((r for r in mine if r["state"] == "proposed"), None)),
                    "versions": int(counts.get(q) or 0)})
    return out


def fc_add_version(c, forecast_id: str, question: str, answer: dict, state: str, actor: str | None) -> int:
    nxt = c.execute(text("""
        SELECT COALESCE(MAX(version), 0) + 1 FROM forecast_question_versions WHERE forecast_id = :id AND question = :q
    """), {"id": forecast_id, "q": question}).scalar()
    c.execute(text("""
        INSERT INTO forecast_question_versions (forecast_id, question, version, state, scenario_id, answer,
                                                answer_sha, made_by)
        VALUES (:id, :q, :v, :state, :sid, CAST(:answer AS jsonb), :sha, :by)
    """), {"id": forecast_id, "q": question, "v": int(nxt), "state": state, "sid": answer.get("scenario_id"),
           "answer": fc_dumps(answer), "sha": fc_answer_sha(answer), "by": actor})
    return int(nxt)


def fc_propose_changes(forecast_id: str) -> dict[str, int | None]:
    """For every question tied to a review, read its answer again and propose it when it
    differs from the one in use (one proposal at a time: a newer one replaces it). Returns
    the version proposed per question, None where nothing changed."""
    out: dict[str, int | None] = {}
    with engine.connect() as c:
        links = c.execute(text("""
            SELECT q.question, q.scenario_id, v.answer_sha AS in_use_sha, p.answer_sha AS proposed_sha
              FROM forecast_questions q
              LEFT JOIN forecast_question_versions v
                ON v.forecast_id = q.forecast_id AND v.question = q.question AND v.state = 'in_use'
              LEFT JOIN forecast_question_versions p
                ON p.forecast_id = q.forecast_id AND p.question = q.question AND p.state = 'proposed'
             WHERE q.forecast_id = :id AND q.scenario_id IS NOT NULL
        """), {"id": forecast_id}).mappings().all()
    for link in links:
        answer = fc_question_answer(link["question"], link["scenario_id"])
        sha = fc_answer_sha(answer)
        if sha in (link["in_use_sha"], link["proposed_sha"]):
            out[link["question"]] = None
            continue
        with engine.begin() as c:
            c.execute(text("""
                UPDATE forecast_question_versions SET state = 'superseded', decided_at = NOW()
                 WHERE forecast_id = :id AND question = :q AND state = 'proposed'
            """), {"id": forecast_id, "q": link["question"]})
            out[link["question"]] = fc_add_version(c, forecast_id, link["question"], answer, "proposed", None)
    return out


def fc_questions_in_use(forecast_id: str) -> dict[str, Any]:
    """The version of each answer a run used, for its lineage."""
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT question, version, scenario_id FROM forecast_question_versions
             WHERE forecast_id = :id AND state = 'in_use'
        """), {"id": forecast_id}).mappings().all()
    return {r["question"]: {"version": int(r["version"]), "scenario_id": r["scenario_id"]} for r in rows}


@app.get("/forecasts/{forecast_id}/questions")
def list_forecast_questions(forecast_id: str, request: Request = None) -> dict[str, Any]:
    """The six questions of the evidence: the review behind each, the answer in use and its
    version, and a changed answer waiting for a decision."""
    fc_load(forecast_id, request)
    return {"forecast_id": forecast_id, "questions": fc_questions(forecast_id)}


@app.get("/forecasts/{forecast_id}/questions/{question}/versions")
def list_forecast_question_versions(forecast_id: str, question: str, request: Request = None) -> dict[str, Any]:
    """Every version of one question's answer, newest first, each with its state."""
    fc_load(forecast_id, request)
    q = fc_question_or_422(question)
    with engine.connect() as c:
        rows = c.execute(text(f"""
            SELECT {_FC_VERSION_COLUMNS} FROM forecast_question_versions
             WHERE forecast_id = :id AND question = :q ORDER BY version DESC
        """), {"id": forecast_id, "q": q}).mappings().all()
    return {"forecast_id": forecast_id, "question": q, "versions": [fc_version_view(r) for r in rows]}


def fc_question_or_422(question: str) -> str:
    q = (question or "").strip().upper()
    if q not in FORECAST_QUESTIONS:
        raise HTTPException(status_code=422, detail=say("the question is one of L1 to L6",
                                                        "la question est l'une de L1 à L6"))
    return q


@app.put("/forecasts/{forecast_id}/questions/{question}")
def link_forecast_question(forecast_id: str, question: str, body: ForecastQuestionIn,
                           request: Request = None) -> dict[str, Any]:
    """Tie a question to a review (one this key may open), and take the review's answer today
    as the version in use; without a review, untie it (its versions are kept)."""
    fc_load(forecast_id, request, write=True)
    q = fc_question_or_422(question)
    actor = actor_of(request)
    sid = (body.scenario_id or "").strip() or None
    if sid is not None:
        with engine.connect() as c:
            exists = c.execute(text("SELECT 1 FROM user_scenarios WHERE id = :s"), {"s": sid}).first()
        if exists is None or not caller_may_open(caller_of(request), sid):
            raise HTTPException(status_code=404, detail=say("Scenario not found", "Scénario introuvable"))
    with engine.begin() as c:
        c.execute(text("""
            INSERT INTO forecast_questions (forecast_id, question, scenario_id, linked_by)
            VALUES (:id, :q, :sid, :by)
            ON CONFLICT (forecast_id, question) DO UPDATE SET scenario_id = EXCLUDED.scenario_id,
                linked_by = EXCLUDED.linked_by, linked_at = NOW()
        """), {"id": forecast_id, "q": q, "sid": sid, "by": actor})
        c.execute(text("""
            UPDATE forecast_question_versions SET state = 'superseded', decided_at = NOW(), decided_by = :by
             WHERE forecast_id = :id AND question = :q AND state IN ('in_use', 'proposed')
        """), {"id": forecast_id, "q": q, "by": actor})
        if sid is not None:
            fc_add_version(c, forecast_id, q, fc_question_answer(q, sid), "in_use", actor)
    return {"forecast_id": forecast_id, "questions": fc_questions(forecast_id)}


@app.post("/forecasts/{forecast_id}/questions/{question}/proposal")
def decide_forecast_proposal(forecast_id: str, question: str, body: ForecastProposalIn,
                             request: Request = None) -> dict[str, Any]:
    """Accept the proposed answer (it becomes the one in use, the one before is kept as
    superseded) or reject it (the one in use stays)."""
    fc_load(forecast_id, request, write=True)
    q = fc_question_or_422(question)
    actor = actor_of(request)
    with engine.begin() as c:
        pid = c.execute(text("""
            SELECT id FROM forecast_question_versions
             WHERE forecast_id = :id AND question = :q AND state = 'proposed' FOR UPDATE
        """), {"id": forecast_id, "q": q}).scalar()
        if pid is None:
            raise HTTPException(status_code=404, detail=say("No proposal for this question",
                                                            "Pas de proposition pour cette question"))
        if body.accept:
            c.execute(text("""
                UPDATE forecast_question_versions SET state = 'superseded', decided_at = NOW(), decided_by = :by
                 WHERE forecast_id = :id AND question = :q AND state = 'in_use'
            """), {"id": forecast_id, "q": q, "by": actor})
        c.execute(text("""
            UPDATE forecast_question_versions SET state = :state, decided_at = NOW(), decided_by = :by WHERE id = :p
        """), {"p": int(pid), "state": "in_use" if body.accept else "rejected", "by": actor})
    return {"forecast_id": forecast_id, "questions": fc_questions(forecast_id)}


@app.post("/forecasts/{forecast_id}/questions/refresh")
def refresh_forecast_questions(forecast_id: str, request: Request = None) -> dict[str, Any]:
    """Read every tied review again now (the schedule does it each morning) and propose the
    answers that changed. No model is called."""
    fc_load(forecast_id, request, write=True)
    proposed = fc_propose_changes(forecast_id)
    return {"forecast_id": forecast_id, "proposed": proposed, "questions": fc_questions(forecast_id)}


# ── The services' own counts (forecast phase F4) ─────────────────────────────
# Calls to 144, emergency visits, beds occupied: health-service data, even aggregated. They
# come in only once the data agreement is signed (`data_agreement_signed`), as aggregated
# counts only (two columns: a date and a number, nothing that could name a person), into a
# feed of their own kept apart from the shared library, and every access to a forecast that
# holds them is logged (`forecast_data_access`): each request, each upload, each run that
# reads them, each deletion. Their owner can delete them; the runs that read them then lose
# the observed values they had copied.

def fc_parse_counts(raw: bytes) -> list[dict]:
    """An upload of aggregated counts → rows {date, value}, or a 422 that says what is wrong:
    any column but `date` and `value`, a date that is not YYYY-MM-DD, a date twice, a value
    that is not a number at least zero. Pure."""
    import csv as _csv
    import io as _io
    if len(raw) > FORECAST_UPLOAD_MAX_BYTES:
        raise HTTPException(status_code=413, detail=say("The file is larger than 2 MB: aggregated counts are smaller.",
                                                        "Le fichier dépasse 2 Mo : des comptes agrégés sont plus petits."))
    try:
        text_ = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=422, detail=say("The file is not UTF-8 text.",
                                                        "Le fichier n'est pas du texte UTF-8.")) from None
    sample = text_[:2048]
    delim = ";" if sample.count(";") > sample.count(",") else ","
    reader = _csv.DictReader(_io.StringIO(text_), delimiter=delim)
    cols = [(c or "").strip().lower() for c in (reader.fieldnames or [])]
    if sorted(cols) != sorted(FORECAST_UPLOAD_COLUMNS):
        raise HTTPException(status_code=422, detail=say(
            f"Aggregated counts only: two columns, date and value (found: {', '.join(cols) or 'none'}).",
            f"Des comptes agrégés seulement : deux colonnes, date et value (trouvé : {', '.join(cols) or 'aucune'})."))
    rows, seen = [], set()
    for n, r in enumerate(reader, start=2):
        norm = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        if not norm.get("date") and not norm.get("value"):
            continue
        try:
            d = date.fromisoformat(norm["date"][:10]).isoformat()
        except ValueError:
            raise HTTPException(status_code=422, detail=say(f"Line {n}: the date is not YYYY-MM-DD.",
                                                            f"Ligne {n} : la date n'est pas AAAA-MM-JJ.")) from None
        try:
            v = float(norm["value"].replace(",", "."))
        except ValueError:
            raise HTTPException(status_code=422, detail=say(f"Line {n}: the value is not a number.",
                                                            f"Ligne {n} : la valeur n'est pas un nombre.")) from None
        if v < 0 or v != v:
            raise HTTPException(status_code=422, detail=say(f"Line {n}: a count is at least zero.",
                                                            f"Ligne {n} : un compte vaut au moins zéro."))
        if d in seen:
            raise HTTPException(status_code=422, detail=say(f"Line {n}: the date {d} comes twice.",
                                                            f"Ligne {n} : la date {d} revient deux fois."))
        seen.add(d)
        rows.append({"date": d, "value": v})
        if len(rows) > FORECAST_UPLOAD_MAX_ROWS:
            raise HTTPException(status_code=413, detail=say("More than 20,000 rows.", "Plus de 20 000 lignes."))
    if not rows:
        raise HTTPException(status_code=422, detail=say("The file holds no row.", "Le fichier ne contient aucune ligne."))
    return rows


def fc_service_spec(forecast_id: str, service: dict) -> dict:
    return {"key": f"service_{service['key']}", "connector": SERVICE_UPLOAD_CONNECTOR,
            "params": {"forecast": forecast_id, "service": service["key"]}, "columns": ["value"],
            "label": f"{service['label']} (uploaded, aggregated counts)", "lag_days": 2}


def fc_service_or_404(forecast_id: str, key: str) -> dict:
    s = next((x for x in fc_services(forecast_id) if x["key"] == key), None)
    if s is None:
        raise HTTPException(status_code=404, detail=say("Service not found", "Service introuvable"))
    return s


@app.get("/forecasts/{forecast_id}/services/{key}/template")
def get_forecast_service_template(forecast_id: str, key: str, request: Request = None) -> Response:
    """The blank file a service fills: a date and a count per line, nothing else."""
    fc_load(forecast_id, request)
    s = fc_service_or_404(forecast_id, key)
    body = "date,value\n2026-11-01,\n2026-11-02,\n"
    return Response(content=body, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{s["key"]}_counts.csv"'})


@app.post("/forecasts/{forecast_id}/services/{key}/data")
async def upload_forecast_service_data(forecast_id: str, key: str, request: Request = None,
                                       file: UploadFile = File(...)) -> dict[str, Any]:
    """Upload a service's aggregated counts (date, value), once the data agreement is signed.
    The file is kept as a version of the service's own feed, which becomes its series; the
    upload is logged."""
    row = fc_load(forecast_id, request, write=True)
    settings = fc_json(row.get("settings")) or {}
    if not settings.get("data_agreement_signed"):
        raise HTTPException(status_code=409, detail=say(
            "The services' counts come in once the data agreement is signed.",
            "Les chiffres des services entrent une fois l'accord sur les données signé."))
    s = fc_service_or_404(forecast_id, key)
    rows = fc_parse_counts(await file.read())
    spec = fc_service_spec(forecast_id, s)
    feeds = [f for f in fc_json(row["feeds"]) or [] if f.get("key") != spec["key"]] + [spec]
    kept = fc_keep_version(spec, rows, run_day(), spec["params"])
    with engine.begin() as c:
        c.execute(text("UPDATE forecasts SET feeds = CAST(:f AS jsonb), updated_at = NOW() WHERE id = :id"),
                  {"id": forecast_id, "f": json.dumps(feeds)})
        if not s.get("target"):
            c.execute(text("""
                UPDATE forecast_services SET target = CAST(:t AS jsonb), updated_at = NOW()
                 WHERE forecast_id = :id AND key = :k
            """), {"id": forecast_id, "k": key, "t": json.dumps({"feed": spec["key"], "column": "value"})})
    fc_log_access(forecast_id, request, "upload", service=key,
                  detail={"rows": len(rows), "first": rows[0]["date"], "last": rows[-1]["date"],
                          "version_id": (kept or {}).get("version_id"), "state": (kept or {}).get("state")})
    return {"forecast_id": forecast_id, "service": key, "rows": len(rows), "first_date": rows[0]["date"],
            "last_date": rows[-1]["date"], "fetch": kept}


@app.delete("/forecasts/{forecast_id}/services/{key}/data")
def delete_forecast_service_data(forecast_id: str, key: str, request: Request = None) -> dict[str, Any]:
    """Delete every version of a service's uploaded counts, and the observed values the runs
    copied from them; the service waits for its data again. Logged."""
    row = fc_load(forecast_id, request, write=True)
    s = fc_service_or_404(forecast_id, key)
    spec = fc_service_spec(forecast_id, s)
    feeds = [f for f in fc_json(row["feeds"]) or [] if f.get("key") != spec["key"]]
    with engine.begin() as c:
        n = c.execute(text("DELETE FROM forecast_feed_fetches WHERE feed_key = :k"), {"k": fc_feed_key(spec)}).rowcount
        scrubbed = c.execute(text("""
            UPDATE forecast_runs
               SET services = jsonb_set(jsonb_set(services, ARRAY[:k, 'observed'], '[]'::jsonb),
                                        ARRAY[:k, 'last_observed'], 'null'::jsonb)
             WHERE forecast_id = :id AND services ? :k
        """), {"id": forecast_id, "k": key}).rowcount
        c.execute(text("UPDATE forecasts SET feeds = CAST(:f AS jsonb), updated_at = NOW() WHERE id = :id"),
                  {"id": forecast_id, "f": json.dumps(feeds)})
        c.execute(text("""
            UPDATE forecast_services SET target = NULL, updated_at = NOW()
             WHERE forecast_id = :id AND key = :k AND target ->> 'feed' = :feed
        """), {"id": forecast_id, "k": key, "feed": spec["key"]})
    fc_log_access(forecast_id, request, "delete", service=key, detail={"versions": int(n or 0),
                                                                       "runs_scrubbed": int(scrubbed or 0)})
    return {"forecast_id": forecast_id, "service": key, "versions_deleted": int(n or 0),
            "runs_scrubbed": int(scrubbed or 0)}


@app.get("/forecasts/{forecast_id}/access-log")
def get_forecast_access_log(forecast_id: str, request: Request = None, limit: int = 200) -> dict[str, Any]:
    """Every access to a forecast that holds the services' counts, newest first: who, what,
    when, from where."""
    fc_load(forecast_id, request)
    with engine.connect() as c:
        rows = c.execute(text(f"""
            SELECT id, {actor_name_sql('actor')} AS who, actor, action, service_key, route, at, detail
              FROM forecast_data_access WHERE forecast_id = :id ORDER BY at DESC, id DESC LIMIT :n
        """), {"id": forecast_id, "n": max(1, min(int(limit), 1000))}).mappings().all()
    return {"forecast_id": forecast_id,
            "entries": [{"id": int(r["id"]), "by": r["who"] or r["actor"], "action": r["action"],
                         "service": r["service_key"], "route": r["route"], "at": fc_iso(r["at"]),
                         "detail": fc_json(r["detail"]) or {}} for r in rows]}
