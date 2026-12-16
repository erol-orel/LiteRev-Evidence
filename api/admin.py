"""The owner's admin monitor: the OpenAI spend live, the processes running, and the limits.

Asked for on 29 October 2026: "a live monitor of how much is spent on OpenAI, live, only for
me", with "the different processes running live in the backend", then "change some limits
(daily limit, etc.) directly in the dashboard". Every route here takes the ADMIN key
(`require_admin_key`, header X-Admin-Key), never the write key, and answers 404 on a
deployment that has none.

GET /admin/monitor is polled every 5 seconds while the panel is open, so it is assembled at
most once every `MONITOR_CACHE_S` seconds: the spend is three indexed reads of `llm_usage`, the
processes are read from the in-memory registries of this process, and the waiting and
interrupted scenarios from `user_scenarios`.

GET, PUT and DELETE /admin/limits read and change the allowlist of `runtime_settings`.

POST, GET and DELETE /admin/memory/tracemalloc start Python's allocation tracing, list the
lines that hold the most memory and what grew since the start, and stop it (WP-19, audit
A0-16: the process grew from 0.8 to 2.4 GB resident, measured, not explained).

None of these routes is in the public schema (/openapi.json, /docs): `include_in_schema=False`,
so that a deployment without the key shows no trace of them, and a request without the key
learns nothing of their shape (the PUT reads its body only once the key has passed). For the
same reason their gate runs twice: in the middleware, before the router, on every method and
sub-path of /admin/monitor and /admin/limits (`core.ADMIN_PATH`), since the router answers a
wrong method (405, with the methods it takes) and a trailing slash (307) before any
dependency; then as each route's dependency.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import text

import llm_usage as _llm_usage
import runtime_settings as _runtime_settings

from .core import (
    JOB_RECORD_TTL_S,
    KNOWN_PREVIEWS,
    _openai_common_pause,
    _openai_pause_reason,
    _openai_role_pauses,
    _pause_after_llm_error,
    _process_stats,
    app,
    engine,
    lift_openai_pause,
    lift_provider_pauses,
    logger,
    note_ceiling_lifted,
    redact_keys,
    registered_job_registries,
    forget_access_cache,
    hash_user_key,
    new_user_key,
    require_admin_key,
    say,
)
from .scenario_store import PROFILE_GENERIC, PROFILES, normalise_profile
from .scheduled_jobs import overview as _scheduled_overview

#: Seconds the assembled monitor payload is served again before it is rebuilt.
MONITOR_CACHE_S = 3.0
#: Rows of today's cost by purpose the monitor lists, dearest first.
BY_PURPOSE_TOP = 12
#: Changes of the limits listed under them.
CHANGES_SHOWN = 20

_monitor_lock = threading.Lock()
_monitor_cache: dict[str, Any] = {"at": 0.0, "payload": None}


def bust_monitor_cache() -> None:
    """The next GET /admin/monitor is rebuilt: after every change of a limit, so the spend bar
    follows a new ceiling at once."""
    with _monitor_lock:
        _monitor_cache.update(at=0.0, payload=None)


def _as_iso(value: Any) -> str | None:
    """An epoch second or a datetime as ISO 8601 (UTC for an epoch), None for nothing."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
    return str(value)


# ── Spend ────────────────────────────────────────────────────────────────────
def budget_zone_in_use() -> str:
    """The zone the budget's day is counted in, as the server uses it: the zone database's
    name of `llm_usage.budget_timezone()`, not the raw LLM_BUDGET_TIMEZONE. A name the database
    lacks (Europe/Geneva) is counted in Europe/Zurich, and the panel named the one it does not
    know while the browser, unable to use it, wrote the times in its own zone."""
    try:
        return str(getattr(_llm_usage.budget_timezone(), "key", None) or "UTC")
    except Exception:                                        # noqa: BLE001 - a monitor never fails on a figure
        return "UTC"


def project_ceiling(spent: float, budget: float, rate_per_hour: float, now: datetime,
                    resets_at: datetime) -> datetime | None:
    """When the ceiling is reached if spending goes on at `rate_per_hour` dollars an hour, or
    None: no ceiling, nothing being spent, the ceiling already reached, or not before the reset
    (calls resume at the reset whatever the rate). Pure."""
    if budget <= 0 or rate_per_hour <= 0 or spent >= budget:
        return None
    at = now + timedelta(hours=(budget - spent) / rate_per_hour)
    return at if at < resets_at else None


#: The long-prompt flag every spend query groups by (`llm_usage.usage_sums_sql`), so that a sum
#: of calls is priced on the card each of them was billed on.
_LONG = f"(prompt_tokens > {int(_llm_usage.LONG_PROMPT_TOKENS)})"


def _spend() -> dict[str, Any]:
    """Today's spend against the ceiling, the last 15 minutes and the last hour, the rate, the
    projection, the calls of the last 5 minutes, today's cost by purpose, and by provider. Every
    figure is priced by llm_usage's price table (`cost_usd`), like the ceiling itself: one
    ceiling for the chat calls of both providers.

    The ceiling counts the chat models only (llm_usage, the owner's decision of 29 October
    2026): `cost_today_usd` and the bar's `share_used` are the chat spend, `hourly_rate_usd` the
    chat calls' last hour, and the projection follows that rate. `embedding_cost_today_usd` is
    the day's embeddings, shown beside it as not capped. The last 15 minutes, the last hour and
    the spend by provider are every call's, the embeddings included: what the accounts spend."""
    now = datetime.now(timezone.utc)
    budget = _llm_usage.daily_cost_budget_usd()
    resets = _llm_usage.budget_resets_at(now)
    day_start = _llm_usage.budget_day_start(now)
    out: dict[str, Any] = {
        "cost_today_usd": 0.0, "embedding_cost_today_usd": 0.0, "daily_cost_budget_usd": budget,
        "budget_source": _runtime_settings.source("LLM_DAILY_COST_BUDGET_USD"),
        "share_used": None, "budget_resets_at": resets.isoformat(),
        "budget_timezone": budget_zone_in_use(),
        "cost_last_15m_usd": 0.0, "cost_last_hour_usd": 0.0, "hourly_rate_usd": 0.0,
        "ceiling_reached_at": None, "calls_last_5m": 0, "by_purpose": [],
        "provider": _provider_in_force(),
        "by_provider": [{"provider": p, "cost_today_usd": 0.0, "calls": 0} for p in _llm_usage.PROVIDERS],
    }
    try:
        spent = float(_llm_usage.spend_today_usd(force=True))
    except Exception as e:                                   # noqa: BLE001 - a monitor never fails on a figure
        logger.debug(f"admin monitor spend: {e}")
        spent = 0.0
    try:
        out["embedding_cost_today_usd"] = round(float(_llm_usage.embedding_spend_today_usd()), 4)
    except Exception as e:                                   # noqa: BLE001 - a monitor never fails on a figure
        logger.debug(f"admin monitor embedding spend: {e}")
    out["cost_today_usd"] = round(spent, 4)
    out["share_used"] = round(spent / budget, 4) if budget > 0 else None

    def _in(window: str, column: str) -> str:
        return f"COALESCE(SUM({column}) FILTER (WHERE ts >= now() - make_interval(mins => {window})), 0)"

    sums = ("prompt_tokens", "completion_tokens", "total_tokens", "cache_read_tokens", "cache_write_tokens")
    try:
        with engine.connect() as c:
            recent = c.execute(text(f"""
                SELECT model, {_llm_usage.embedding_row_sql()} AS emb,
                       {", ".join(_in("15", s) for s in sums)},
                       {", ".join(f"COALESCE(SUM({s}), 0)" for s in sums)},
                       COUNT(*) FILTER (WHERE ts >= now() - make_interval(mins => 5)), {_LONG}
                FROM llm_usage
                WHERE ts >= now() - make_interval(mins => 60)
                GROUP BY 1, 2, {_LONG}
            """), dict(_llm_usage.EMBEDDING_ROW_PARAMS)).all()
            today = c.execute(text(f"""
                SELECT purpose, model, COUNT(*), {", ".join(f"COALESCE(SUM({s}), 0)" for s in sums)},
                       MAX(ts), {_LONG}
                FROM llm_usage WHERE ts >= :since
                GROUP BY purpose, model, {_LONG}
            """), {"since": day_start.astimezone(timezone.utc)}).all()
    except Exception as e:                                   # noqa: BLE001 - a monitor never fails on a figure
        out["error"] = redact_keys(f"{type(e).__name__}: {e}")[:200]
        return out

    def _cost(model: str, figures, long_prompt) -> float:
        p, cpl, tot, read, write = (int(x or 0) for x in figures)
        return _llm_usage.cost_usd(model, p, cpl, tot, read, write, bool(long_prompt))

    cost_15 = sum(_cost(r[0], r[2:7], r[13]) for r in recent)
    cost_60 = sum(_cost(r[0], r[7:12], r[13]) for r in recent)
    chat_60 = sum(_cost(r[0], r[7:12], r[13]) for r in recent if not r[1])
    out["cost_last_15m_usd"] = round(cost_15, 4)
    out["cost_last_hour_usd"] = round(cost_60, 4)
    # The rate is the last hour's spend of the CHAT calls, per hour, the one the ceiling counts:
    # a quarter of an hour alone swings with every burst of the assistant, and the embeddings
    # never bring the ceiling nearer.
    out["hourly_rate_usd"] = round(chat_60, 4)
    out["calls_last_5m"] = int(sum(int(r[12]) for r in recent))
    reached = project_ceiling(spent, budget, chat_60, now, resets)
    out["ceiling_reached_at"] = reached.isoformat() if reached else None
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for r in today:
        row = merged.setdefault((r[0], r[1]), {"purpose": r[0], "model": r[1],
                                               "provider": _llm_usage.provider_of(r[1]),
                                               "calls": 0, "estimated_usd": 0.0, "last": None})
        row["calls"] += int(r[2])
        row["estimated_usd"] += _cost(r[1], r[3:8], r[9])
        if r[8] is not None and (row["last"] is None or r[8] > row["last"]):
            row["last"] = r[8]
    providers = {p["provider"]: p for p in out["by_provider"]}
    for row in merged.values():
        mine = providers.setdefault(row["provider"], {"provider": row["provider"], "cost_today_usd": 0.0,
                                                      "calls": 0})
        mine["cost_today_usd"] += row["estimated_usd"]
        mine["calls"] += row["calls"]
    for p in providers.values():
        p["cost_today_usd"] = round(p["cost_today_usd"], 4)
    out["by_provider"] = list(providers.values())
    rows = [{"purpose": r["purpose"], "model": r["model"], "provider": r["provider"], "calls": r["calls"],
             "estimated_usd": round(r["estimated_usd"], 4), "last_call": _as_iso(r["last"])}
            for r in merged.values()]
    rows.sort(key=lambda x: (-x["estimated_usd"], -x["calls"], x["purpose"]))
    out["by_purpose"] = rows[:BY_PURPOSE_TOP]
    return out


def _provider_in_force() -> str:
    try:
        return str(_llm_usage.llm_provider())
    except Exception:                                        # noqa: BLE001 - a monitor never fails on a figure
        return "openai"


def ceiling_refusing() -> bool:
    """Whether the daily cost ceiling refuses chat calls now, whatever the brake says: today's
    chat spend at or above a ceiling that is set (it never refuses an embedding). Not read from
    `llm_usage._refusal()`, which answers the brake first and never reaches the ceiling while
    the brake is on: raising the ceiling then must still be told it lifts the ceiling's
    refusal."""
    try:
        budget = float(_llm_usage.daily_cost_budget_usd())
        return budget > 0 and float(_llm_usage.spend_today_usd()) >= budget
    except Exception as e:                                   # noqa: BLE001 - a monitor never fails on a figure
        logger.debug(f"admin monitor ceiling probe: {e}")
        return False


def _pauses() -> dict[str, Any]:
    """The OpenAI pauses in force (the application's, after a refusal): the common one, which
    every call reads, and each model role's own (a 403 or a 404 on one model pauses only its
    role; a daily ceiling's refusal pauses the chat roles, never the embedding), each with its
    deadline; then whether a chat call would be refused right now, and by what
    (`calls_allowed`, `refusal`), and whether an embedding would go through
    (`embeddings_allowed`). The daily ceilings never refuse one, but a pause holds it all the
    same: the common one (a quota exhausted, a refused key) and the embedding role's own (a 403
    or a 404 on EMBEDDING_MODEL). Read from the switch and the brake alone, the panel said "the
    embeddings go through" beside the pause that held every embedding writer."""
    common = _openai_common_pause()
    refusal = None
    embeddings_allowed = False
    try:
        refusal = _llm_usage._refusal()
        embeddings_allowed = (_llm_usage._refusal(embedding=True) is None
                              and _openai_pause_reason("embedding") is None)
    except Exception as e:                                   # noqa: BLE001
        logger.debug(f"admin monitor refusal probe: {e}")
    return {
        "openai_pause": ({"reason": redact_keys(common[1])[:300], "until": _as_iso(common[0])}
                         if common else None),
        "role_pauses": [{"role": role, "reason": redact_keys(why)[:300], "until": _as_iso(until)}
                        for role, (until, why) in sorted(_openai_role_pauses().items())],
        "ceiling_refusing": ceiling_refusing(),
        "brake_on": bool(_llm_usage.openai_paused()),
        "calls_allowed": refusal is None,
        "embeddings_allowed": embeddings_allowed,
        "refusal": redact_keys(refusal)[:300] if refusal else None,
    }


# ── Processes ────────────────────────────────────────────────────────────────
def _age_s(started: Any, now: float) -> int | None:
    if isinstance(started, (int, float)) and started > 0:
        return max(0, int(now - started))
    if isinstance(started, str):
        try:
            return max(0, int(now - datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp()))
        except ValueError:
            return None
    return None


def _item(kind: str, scenario_id: str | None, *, step: Any = None, done: Any = None, total: Any = None,
          started: Any = None, heartbeat: Any = None, paused: Any = None, detail: Any = None,
          now: float) -> dict[str, Any]:
    return {
        "kind": kind, "scenario_id": scenario_id, "scenario_name": None, "created_ip": None,
        "step": step, "progress": ({"done": int(done or 0), "total": int(total)}
                                   if isinstance(total, (int, float)) and total else None),
        "started_at": _as_iso(started), "age_s": _age_s(started, now), "heartbeat": _as_iso(heartbeat),
        "paused": redact_keys(paused)[:300] if paused else None, "detail": detail,
    }


def _running_processes(now: float) -> list[dict[str, Any]]:
    """Everything this process is running, read from the in-memory registries of each module.
    Imported here: they are loaded after this one in the composition order, or not at all."""
    from . import (actions, additions, clustering, enrichment, evidence, extraction, knowledge_graph,
                   learning, living_review, model_spec, model_training, outputs, pipeline, relevance,
                   scenarios, variables)
    from .core import _job_is_active
    items: list[dict[str, Any]] = []

    for sid, job in list(scenarios._user_scenario_pipeline_jobs.items()):
        if not scenarios._pipeline_job_active(job):
            continue
        job = dict(job)
        steps = job.get("steps") if isinstance(job.get("steps"), dict) else {}
        finished = sum(1 for st in steps.values()
                       if isinstance(st, dict) and st.get("status") not in (None, "pending", "running"))
        items.append(_item("pipeline", sid, step=job.get("current_step"), done=finished, total=len(steps),
                           started=job.get("started_at"), heartbeat=job.get("heartbeat"), now=now))

    for sid, job in list(scenarios._user_scenario_populate_jobs.items()):
        if not _job_is_active(job, stale_after=scenarios.POPULATE_STALE_S):
            continue
        job = dict(job)
        items.append(_item("search", sid, step=job.get("phase"), started=job.get("started_at"),
                           heartbeat=job.get("heartbeat"),
                           detail={"ingested": job.get("ingested"), "found": job.get("total_found")},
                           now=now))

    for sid, job in list(extraction._jobs.items()):
        if not job.get("running"):
            continue
        job = dict(job)
        items.append(_item("extraction", sid, done=job.get("done"), total=job.get("total"),
                           started=job.get("started_at"), paused=job.get("paused"),
                           detail={"failed": job.get("failed", 0), "transient": job.get("transient", 0),
                                   "skipped": job.get("skipped", 0)}, now=now))

    for sid in list(knowledge_graph._concept_jobs_running):
        items.append(_item("concepts", sid, now=now))

    for sid in list(learning._running):
        items.append(_item("learning", sid, now=now))

    for sid, job in list(enrichment._findings_jobs.items()):
        if not job.get("running"):
            continue
        job = dict(job)
        items.append(_item("findings", sid, done=job.get("done"), total=job.get("total"),
                           started=job.get("started_at"), paused=job.get("paused"),
                           detail={"failed": job.get("failed", 0)}, now=now))

    for sid, job in list(relevance._RERANK_JOBS.items()):
        if not _job_is_active(job, stale_after=relevance._RERANK_STALE_S):
            continue
        job = dict(job)
        # A refused Cohere batch is the LAST ERROR of a sweep that goes on with the next batch
        # (`_run_cross_encoder_rerank`), never cleared: shown as such, not as a pause. A sweep
        # that stops on it ends at once, and leaves this list.
        last_error = job.get("rerank_last_error")
        items.append(_item("scoring", sid, step=job.get("phase"), done=job.get("reranked"),
                           total=job.get("rerank_candidates"), started=job.get("started_at"),
                           heartbeat=job.get("heartbeat"),
                           detail={"scored": job.get("updated"),
                                   "batches_failed": job.get("rerank_batches_failed"),
                                   "last_error": redact_keys(last_error)[:300] if last_error else None},
                           now=now))

    # The targeted extraction of the epidemiological parameters (WP-08: a background thread
    # with its own registry), tens of paid batches.
    for sid, job in list(variables._EPI_EXTRACT_JOBS.items()):
        if not _job_is_active(job, stale_after=variables.EPI_EXTRACT_STALE_S):
            continue
        job = dict(job)
        items.append(_item("epi_parameters", sid, done=job.get("batches_done"), total=job.get("batches"),
                           started=job.get("started_at"), heartbeat=job.get("heartbeat"), now=now))

    for sid, job in list(clustering._clustering_jobs.items()):
        if job.get("status") == "running":
            items.append(_item("clustering", sid, now=now))

    # What a finished search runs in the background before the full pipeline: the rerank, the
    # clustering with its paid summaries, the knowledge graph (`pipeline._post_search_background`). Its
    # search already reads `done` and no other registry holds it.
    for sid, job in list(pipeline._POST_SEARCH_JOBS.items()):
        job = dict(job)
        items.append(_item("post_search", sid, step=job.get("phase"), started=job.get("started_at"), now=now))

    for (kind, sid), job in list(enrichment._enrich_jobs.items()):
        if job.get("status") != "running":
            continue
        job = dict(job)
        items.append(_item("enrichment", None if sid == "*" else sid, step=kind, done=job.get("processed"),
                           total=job.get("total"), started=job.get("started_ts"), now=now))

    for sid, job in list(outputs._REBUILD_JOBS.items()):
        if job.get("status") != "running":
            continue
        job = dict(job)
        steps = job.get("steps") if isinstance(job.get("steps"), dict) else {}
        # `started_at` is a monotonic reading there: brought back to the wall clock.
        mono = job.get("started_at")
        started = (time.time() - (time.monotonic() - float(mono))) if isinstance(mono, (int, float)) else None
        items.append(_item("outputs", sid, step=job.get("current"),
                           done=sum(1 for st in steps.values() if isinstance(st, dict)
                                    and st.get("status") in ("done", "error")),
                           total=len(steps), started=started, now=now))

    for kind, registry in (("brief", evidence._BRIEF_GENERATION_JOBS),
                           ("variables", variables._VARIABLES_GENERATION_JOBS),
                           ("model_spec", model_spec._SPEC_PROPOSAL_JOBS),
                           ("model_training", model_training._MODEL_TRAIN_JOBS)):
        for sid, job in list(registry.items()):
            if job.get("status") == "running":
                items.append(_item(kind, sid, started=job.get("started_at"), now=now))

    for key, job in list(actions._ACTIONS_JOBS.items()):
        if job.get("status") == "running":
            sid, _, lang = str(key).partition(":")
            items.append(_item("actions", sid, step=lang or None, now=now))

    for sid, job in list(additions._abstract_jobs.items()):
        if job.get("running"):
            items.append(_item("abstracts", sid, done=job.get("done"), total=job.get("candidates"),
                               started=job.get("started_at"), now=now))

    proc = living_review._LAUNCHED.get("proc")
    try:
        alive = proc is not None and proc.poll() is None
    except Exception:                                        # noqa: BLE001
        alive = False
    if alive:
        items.append(_item("living_review", None, started=living_review._LAUNCHED.get("started_at"), now=now))
    return items


def _relaunchable_sql() -> str:
    """The waiting pipelines a relaunch by the panel takes at once, when calls are allowed
    (`relaunch_budget_paused_pipelines(same_day=True)`, after the brake is released or the
    ceiling raised): a scenario new at the refusal (`budget_resume_sql`), whose pipeline and
    search are not running. Parameter `:new_hours`."""
    from .schema_boot import budget_resume_sql
    return (f"({budget_resume_sql()} AND COALESCE(pipeline_status, '') NOT IN ('running', 'starting') "
            f"AND COALESCE(populate_status, '') <> 'running')")


def relaunchable_count() -> int | None:
    """How many waiting pipelines the panel's relaunch would start now (`_relaunchable_sql`),
    or None when it cannot be read. For the confirmation of a release of the brake: every one
    of them runs its paid steps."""
    from .schema_boot import relaunch_new_scenario_hours
    try:
        with engine.connect() as c:
            return int(c.execute(text(f"""
                SELECT COUNT(*) FROM user_scenarios
                WHERE pipeline_budget_paused_at IS NOT NULL
                  AND {_relaunchable_sql()}
            """), {"new_hours": relaunch_new_scenario_hours()}).scalar() or 0)
    except Exception as e:                                   # noqa: BLE001 - the confirmation says less
        logger.debug(f"admin: waiting pipelines unreadable: {type(e).__name__}")
        return None


def _scenario_lists(ids: set[str]) -> tuple[dict[str, tuple[str, str | None]], list[dict], list[dict],
                                             int | None]:
    """The names of the scenarios in `ids`, each with the address its creator wrote from, the
    pipelines waiting for the budget, how many of those a relaunch by the panel would start
    now, and the scenarios a restart interrupted, from user_scenarios (three reads of a small
    table).

    `created_ip`, the creator's address (recorded at creation, `client_ip`), is read here and
    nowhere a request without the admin key can reach: it was on every scenario card, served
    to anyone. Read with the name, in the same query."""
    from .schema_boot import INTERRUPTED_STEP, budget_resume_sql, relaunch_new_scenario_hours
    names: dict[str, tuple[str, str | None]] = {}
    waiting: list[dict] = []
    interrupted: list[dict] = []
    relaunchable: int | None = None
    try:
        with engine.connect() as c:
            if ids:
                names = {str(r[0]): (r[1], r[2]) for r in c.execute(text(
                    "SELECT id, name, created_ip FROM user_scenarios WHERE id = ANY(:ids)"),
                    {"ids": sorted(ids)}).all()}
            # `by`: the ceiling (resumes after midnight) or the admin brake (resumes when it is
            # released): a pipeline the brake stopped waits too, it has not finished. The count
            # over every waiting row (the window, before the LIMIT) is what a release of the
            # brake relaunches at once.
            rows = c.execute(text(f"""
                SELECT id, name, pipeline_budget_paused_at, {budget_resume_sql()},
                       COALESCE(pipeline_budget_paused_by, 'ceiling'),
                       COUNT(*) FILTER (WHERE {_relaunchable_sql()}) OVER (), created_ip
                FROM user_scenarios
                WHERE pipeline_budget_paused_at IS NOT NULL
                ORDER BY pipeline_budget_paused_at DESC LIMIT 30
            """), {"new_hours": relaunch_new_scenario_hours()}).all()
            waiting = [{"scenario_id": r[0], "scenario_name": r[1], "created_ip": r[6],
                        "paused_at": _as_iso(r[2]), "resumes_alone": bool(r[3]), "by": r[4]} for r in rows]
            relaunchable = int(rows[0][5]) if rows else 0
            interrupted = [{"scenario_id": r[0], "scenario_name": r[1], "created_ip": r[5],
                            "what": "pipeline" if r[2] == INTERRUPTED_STEP else "search",
                            "at": _as_iso(r[3] or r[4])} for r in c.execute(text("""
                SELECT id, name, pipeline_step, populate_interrupted_at, updated_at, created_ip
                FROM user_scenarios
                WHERE (pipeline_step = :step OR populate_interrupted_at IS NOT NULL)
                  AND COALESCE(pipeline_status, '') NOT IN ('running', 'starting')
                  AND COALESCE(populate_status, '') <> 'running'
                ORDER BY COALESCE(populate_interrupted_at, updated_at) DESC NULLS LAST LIMIT 30
            """), {"step": INTERRUPTED_STEP}).all()]
    except Exception as e:                                   # noqa: BLE001 - a monitor never fails on a list
        logger.debug(f"admin monitor scenarios: {e}")
    return names, waiting, interrupted, relaunchable


def _processes() -> dict[str, Any]:
    from .schema_boot import background_worker_state
    now = time.time()
    items = _running_processes(now)
    names, waiting, interrupted, relaunchable = _scenario_lists(
        {i["scenario_id"] for i in items if i["scenario_id"]})
    for i in items:
        i["scenario_name"], i["created_ip"] = names.get(i["scenario_id"] or "", (None, None))
    items.sort(key=lambda i: (-(i["age_s"] or 0), i["kind"]))
    worker = background_worker_state()
    for k in ("cycle_started_at", "last_cycle_started_at", "last_cycle_ended_at"):
        worker[k] = _as_iso(worker.get(k))
    worker["pico_enabled"] = bool(_runtime_settings.value("PICO_AUTOEXTRACT_ENABLED"))
    try:
        from .enrichment import _pico_in_flight
        worker["pico_in_flight"] = len(_pico_in_flight)        # articles claimed by a PICO writer now
    except Exception:                                        # noqa: BLE001
        worker["pico_in_flight"] = None
    if worker.get("pause"):
        worker["pause"] = redact_keys(worker["pause"])[:300]
    return {"count": len(items), "items": items, "worker": worker,
            "budget_waiting": waiting, "relaunchable": relaunchable, "interrupted": interrupted}


# ── System ───────────────────────────────────────────────────────────────────
_COMMIT: dict[str, Any] = {"read": False, "value": None}


def deployed_commit() -> str | None:
    """The commit this checkout is at, read once from .git (the deploy resets the server's
    checkout, then restarts this process), or None where there is no checkout."""
    if _COMMIT["read"]:
        return _COMMIT["value"]
    value = None
    try:
        git = Path(__file__).resolve().parent.parent / ".git"
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref: "):
            ref = head[5:].strip()
            loose = git / ref
            if loose.exists():
                value = loose.read_text(encoding="utf-8").strip()
            elif (git / "packed-refs").exists():
                for line in (git / "packed-refs").read_text(encoding="utf-8").splitlines():
                    if line.endswith(" " + ref):
                        value = line.split(" ", 1)[0]
                        break
        else:
            value = head
    except Exception:                                        # noqa: BLE001 - a worktree, no checkout
        value = None
    _COMMIT.update(read=True, value=(value[:12] if value else None))
    return _COMMIT["value"]


def _system() -> dict[str, Any]:
    stats = _process_stats()
    return {"rss_mb": stats.get("rss_mb"), "rss_peak_mb": stats.get("rss_peak_mb"),
            "uptime_s": stats.get("uptime_s"), "threads": stats.get("threads"),
            "db_pool": stats.get("db_pool"), "commit": deployed_commit(), "pid": os.getpid()}


def _watched_sources() -> list[dict[str, Any]]:
    from .sources import source_health_rows  # lazy: sources is loaded after this module
    return source_health_rows()


def monitor_payload() -> dict[str, Any]:
    """The whole monitor, served from the cache for `MONITOR_CACHE_S` seconds."""
    with _monitor_lock:
        cached = _monitor_cache["payload"]
        if cached is not None and time.monotonic() - _monitor_cache["at"] < MONITOR_CACHE_S:
            return cached
    payload = {"generated_at": datetime.now(timezone.utc).isoformat(),
               "spend": _spend(), "pauses": _pauses(), "processes": _processes(), "system": _system(),
               # The jobs the API runs once a day (living review, digests, model monitor): the
               # last run of each, the next, today's by state, and the recent failures.
               "scheduled": _scheduled_overview(),
               # The external sources the worker watches (CORE): state, since when, its own words.
               "sources": _watched_sources()}
    with _monitor_lock:
        _monitor_cache.update(at=time.monotonic(), payload=payload)
    return payload


@app.get("/admin/monitor", dependencies=[Depends(require_admin_key)], include_in_schema=False)
def get_admin_monitor() -> dict[str, Any]:
    """The owner's live monitor: today's OpenAI chat spend against the ceiling, with the day's
    embeddings beside it (never capped), the last quarter of an hour and the last hour, the
    chat rate and when it reaches the ceiling, today's cost by purpose; the OpenAI pauses in
    force; everything running in this process; the process itself; the daily jobs of the
    schedule (`scheduled`, api/scheduled_jobs.py). Admin key only (X-Admin-Key); 404 where
    the deployment has none."""
    return monitor_payload()


# ── Memory ───────────────────────────────────────────────────────────────────
# What holds the memory of the process, named by line. Tracing costs memory and time on every
# allocation, so it is off until the owner starts it, and stopped by the owner (or a restart).
# The usual reading: start it after a restart, use the application for a while, then read
# `growth`, the lines whose allocations still held grew most since the start. Every
# search and pipeline step also writes `rss_mb=` in the log (`core.log_rss`), to date it.

#: Frames kept per allocation while tracing: enough to see who called the library that
#: allocated.
TRACEMALLOC_FRAMES = 10
TRACEMALLOC_GROUPS = ("lineno", "filename", "traceback")
_trace_lock = threading.Lock()
_trace: dict[str, Any] = {"baseline": None, "started_at": None}
_ROOT = str(Path(__file__).resolve().parent.parent) + os.sep


def _where(frames) -> str:
    """A traceback as `file:line` lines, the repository's own paths relative, a library's from
    its package."""
    out = []
    for f in frames:
        name = f.filename
        if name.startswith(_ROOT):
            name = name[len(_ROOT):]
        elif "site-packages" + os.sep in name:
            name = name.split("site-packages" + os.sep, 1)[1]
        out.append(f"{name}:{f.lineno}")
    return " <- ".join(out)


def _memory_state() -> dict[str, Any]:
    import tracemalloc
    stats = _process_stats()
    out: dict[str, Any] = {"rss_mb": stats.get("rss_mb"), "rss_peak_mb": stats.get("rss_peak_mb"),
                           "tracing": tracemalloc.is_tracing(), "started_at": _trace["started_at"],
                           "job_records": registered_job_registries(),
                           "job_record_ttl_s": JOB_RECORD_TTL_S}
    if tracemalloc.is_tracing():
        current, peak = tracemalloc.get_traced_memory()
        out.update(traced_mb=round(current / 1048576, 1), traced_peak_mb=round(peak / 1048576, 1),
                   frames=tracemalloc.get_traceback_limit())
    return out


@app.post("/admin/memory/tracemalloc", dependencies=[Depends(require_admin_key)], include_in_schema=False)
def start_memory_trace(frames: int = TRACEMALLOC_FRAMES) -> dict[str, Any]:
    """Start tracing the allocations (`frames` per allocation, 1 to 25) and take the baseline
    the growth is read against. Already tracing: a new baseline. Admin key only."""
    import tracemalloc
    with _trace_lock:
        if not tracemalloc.is_tracing():
            tracemalloc.start(max(1, min(int(frames), 25)))
        _trace["baseline"] = tracemalloc.take_snapshot()
        _trace["started_at"] = datetime.now(timezone.utc).isoformat()
    logger.info("admin: tracemalloc started")
    return _memory_state()


@app.get("/admin/memory/tracemalloc", dependencies=[Depends(require_admin_key)], include_in_schema=False)
def get_memory_snapshot(limit: int = 25, group_by: str = "lineno") -> dict[str, Any]:
    """The process's memory: its resident size, the records held by each job registry, and,
    while tracing, the `limit` lines holding the most (`top`) and those that grew most since
    the baseline (`growth`), grouped by `lineno`, `filename` or `traceback`. Admin key only."""
    import tracemalloc
    if group_by not in TRACEMALLOC_GROUPS:
        raise HTTPException(status_code=422, detail=f"group_by must be one of {', '.join(TRACEMALLOC_GROUPS)}")
    limit = max(1, min(int(limit), 200))
    with _trace_lock:
        out = _memory_state()
        if not tracemalloc.is_tracing():
            out["hint"] = "POST /admin/memory/tracemalloc starts the tracing; DELETE stops it."
            return out
        ignore = (tracemalloc.Filter(False, tracemalloc.__file__),
                  tracemalloc.Filter(False, "<frozen importlib._bootstrap>"),
                  tracemalloc.Filter(False, "<frozen importlib._bootstrap_external>"),
                  tracemalloc.Filter(False, "<unknown>"))
        snap = tracemalloc.take_snapshot().filter_traces(ignore)
        out["top"] = [{"where": _where(st.traceback), "size_kb": round(st.size / 1024, 1), "count": st.count}
                      for st in snap.statistics(group_by)[:limit]]
        base = _trace["baseline"]
        if base is not None:
            diff = [d for d in snap.compare_to(base.filter_traces(ignore), group_by) if d.size_diff > 0]
            diff.sort(key=lambda d: d.size_diff, reverse=True)
            out["growth"] = [{"where": _where(d.traceback), "size_kb": round(d.size / 1024, 1),
                              "size_diff_kb": round(d.size_diff / 1024, 1), "count_diff": d.count_diff}
                             for d in diff[:limit]]
        del snap
    return out


@app.delete("/admin/memory/tracemalloc", dependencies=[Depends(require_admin_key)], include_in_schema=False)
def stop_memory_trace() -> dict[str, Any]:
    """Stop tracing and forget the baseline: the memory tracing holds is given back. Admin
    key only."""
    import tracemalloc
    with _trace_lock:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
        _trace.update(baseline=None, started_at=None)
    logger.info("admin: tracemalloc stopped")
    return _memory_state()


# ── Limits ───────────────────────────────────────────────────────────────────
def _extraction_cut() -> list[dict[str, int]] | None:
    """The papers whose structured extraction read a text cut at the size limit, grouped by the
    limit they were cut at (`max_chars`, 60,000 for an extraction made before it was recorded,
    as `extraction._cut_under_smaller_limit` reads it). Raising EXTRACTION_MAX_CHARS above that
    limit makes each of them due again (`_needs_extraction`), and paid for, at the next
    extraction run of its scenario: the confirmation of the change says how many. Admin only,
    read when the panel opens and after a change, never polled; bounded to two seconds. None
    when it cannot be read."""
    from .extraction import _LEGACY_MAX_CHARS
    try:
        with engine.begin() as c:
            c.execute(text("SET LOCAL statement_timeout = 2000"))
            rows = c.execute(text("""
                SELECT CASE WHEN (extraction_json->>'max_chars') ~ '^[1-9][0-9]{0,8}$'
                            THEN CAST(extraction_json->>'max_chars' AS INTEGER) ELSE :legacy END AS cut_at,
                       COUNT(*)
                FROM literature_document
                WHERE extraction_json IS NOT NULL AND extraction_json->>'truncated' = 'true'
                GROUP BY 1 ORDER BY 1
            """), {"legacy": _LEGACY_MAX_CHARS}).all()
    except Exception as e:                                   # noqa: BLE001 - the confirmation says less
        logger.debug(f"admin limits: papers cut at the size limit unreadable: {type(e).__name__}")
        return None
    return [{"max_chars": int(r[0]), "papers": int(r[1])} for r in rows]


def _limits_context() -> dict[str, Any]:
    """What the confirmation of a change needs to say what it will do."""
    try:
        spent = round(float(_llm_usage.spend_today_usd()), 4)
    except Exception:                                        # noqa: BLE001
        spent = None
    # The ceiling's refusal and the brake apart: with the brake on, raising the ceiling still
    # lifts the ceiling's refusal, and the confirmation says that the brake holds the calls.
    return {"cost_today_usd": spent, "daily_cost_budget_usd": _llm_usage.daily_cost_budget_usd(),
            "budget_resets_at": _llm_usage.budget_resets_at().isoformat(),
            "ceiling_refusing": ceiling_refusing(),
            "brake_on": bool(_llm_usage.openai_paused()),
            "relaunchable": relaunchable_count(),
            "extraction_cut": _extraction_cut(),
            "provider": _provider_context()}


def _provider_context() -> dict[str, Any]:
    """What the provider row of the panel shows: the provider in force, whether the server could
    switch to Claude (its key, by presence only, never read; its SDK), and each role's model
    under each provider (embeddings: OpenAI's only), with its price per million tokens, so the
    confirmation of a switch says what it costs."""
    import importlib.util
    try:
        sdk = importlib.util.find_spec("anthropic") is not None
    except Exception:                                        # noqa: BLE001
        sdk = False
    try:
        prices = _llm_usage.prices_by_provider()
    except Exception as e:                                   # noqa: BLE001 - a panel never fails on a figure
        logger.debug(f"admin provider prices: {e}")
        prices = None
    models = _llm_usage.models_by_provider()
    return {"current": _provider_in_force(),
            "anthropic_key": bool((os.getenv("ANTHROPIC_API_KEY") or "").strip()),
            "anthropic_sdk": sdk,
            "models": models,
            "prices": prices,
            "claude_settings": _claude_settings(models),
            "local": _local_context()}


def _local_context() -> dict[str, Any] | None:
    """The local server's row (`local_provider.status`): its host only, never its address's path
    nor its key, which is told by presence; each chat role's local model; the roles it answers
    now. Reads nothing over the network."""
    try:
        import local_provider
        out = local_provider.status()
        out["roles"] = list(_llm_usage.local_roles())
        out["role_models"] = _llm_usage.local_models()
        return out
    except Exception as e:                                   # noqa: BLE001 - a panel never fails on a figure
        logger.debug(f"admin local provider: {e}")
        return None


def _claude_settings(models: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Each Claude model's effort and thinking, role by role (`claude_provider.request_settings`):
    the panel's reasoning effort is OpenAI's setting, and a Claude role thinks at its own."""
    try:
        import claude_provider                               # never imports the SDK
        return {role: claude_provider.request_settings(m["anthropic"])
                for role, m in models.items() if _llm_usage.is_claude_model(m.get("anthropic"))}
    except Exception as e:                                   # noqa: BLE001 - a panel never fails on a figure
        logger.debug(f"admin claude settings: {e}")
        return None


def _limits_payload() -> dict[str, Any]:
    return {"settings": _runtime_settings.describe(),
            "changes": _runtime_settings.recent_changes(CHANGES_SHOWN),
            "context": _limits_context()}


@app.get("/admin/limits", dependencies=[Depends(require_admin_key)], include_in_schema=False)
def get_admin_limits() -> dict[str, Any]:
    """Every limit the admin panel can change: the value in force and its source (override,
    env, default), the value it falls back to, its bounds or choices, its effect; then the last
    changes, and what a change of the ceiling or the brake would do now."""
    return _limits_payload()


def _relaunch_today(why: str) -> list[str]:
    """The pipelines the ceiling stopped TODAY, relaunched now by the rule of the next day
    (`relaunch_budget_paused_pipelines(same_day=True)`: a scenario new at the refusal, once),
    when calls are allowed again. Never raises: the change of the limit stands."""
    from .schema_boot import relaunch_budget_paused_pipelines
    try:
        return relaunch_budget_paused_pipelines(same_day=True)
    except Exception as e:                                   # noqa: BLE001 - the change stands
        logger.warning(f"admin: relaunch of the pipelines the ceiling stopped ({why}) failed: "
                       f"{redact_keys(e)[:200]}")
        return []


def _put_the_brake_pause_on() -> None:
    """The application's pause after a refusal by the brake: every pass stops before its next
    call and the background worker skips its paid steps."""
    _pause_after_llm_error(_llm_usage.LLMAdminPaused(
        f"{_llm_usage.ADMIN_PAUSE_MARKER}; calls resume when the brake is released"))


def _after_brake_change() -> dict[str, Any]:
    """The brake was set or released. Set: the application's pause is put on now. Released:
    that pause is lifted at once, and when calls are allowed now, the pipelines waiting are
    relaunched by the rule of the next day (a scenario new at the refusal, once): those the
    brake itself stopped (`pipeline_budget_paused_by = 'brake'`, their paid steps refused while
    it was on), and those the ceiling stopped today. The latter with calls allowed means the
    ceiling was raised while the brake held them (`_after_budget_change` could not relaunch
    them then), and the panel sends one setting per request, so the release is the moment they
    can go on."""
    if _llm_usage.openai_paused():
        _put_the_brake_pause_on()
        return {"on": True}
    lifted = lift_openai_pause(_llm_usage.is_admin_pause_reason)
    if _calls_allowed_now():
        # What the ceiling refused before now, a pipeline still running included, may go on.
        note_ceiling_lifted()
    return {"on": False, "pause_lifted": lifted, "relaunched": _relaunch_today("brake released")}


def _calls_allowed_now() -> bool:
    try:
        return bool(_llm_usage.calls_allowed())
    except Exception:                                        # noqa: BLE001 - then nothing is noted
        return False


def _after_budget_change() -> dict[str, Any]:
    """The ceiling changed. Above today's spend (or 0, no ceiling): the refusal is lifted now,
    the pause it set until midnight with it, and the pipelines it stopped today are relaunched
    by the rule of the next day (`_relaunch_today`), unless the brake still holds every call:
    they are then relaunched when it is released (`_after_brake_change`), and its pause goes
    back on in place of the ceiling's. At or below today's spend: the next call is refused, as
    the ceiling does."""
    budget = _llm_usage.daily_cost_budget_usd()
    try:
        spent = float(_llm_usage.spend_today_usd(force=True))
    except Exception:                                        # noqa: BLE001
        spent = 0.0
    figures = {"cost_today_usd": round(spent, 4), "daily_cost_budget_usd": budget}
    if budget > 0 and spent >= budget:
        return {"calls_resume": False, **figures}
    lifted = lift_openai_pause(_llm_usage.is_cost_ceiling_reason)
    _llm_usage.forget_ceiling_refusal()
    # The ceiling refuses nothing from now on: a pipeline it refused before, still running its
    # free steps and so left out of the relaunch below, is relaunched by the worker once it
    # ends (`relaunch_budget_paused_pipelines`), instead of at midnight.
    note_ceiling_lifted()
    if _llm_usage.openai_paused():
        _put_the_brake_pause_on()
        return {"calls_resume": False, "brake_holds": True, "pause_lifted": lifted, "relaunched": [], **figures}
    return {"calls_resume": True, "brake_holds": False, "pause_lifted": lifted,
            "relaunched": _relaunch_today("ceiling raised"), **figures}


def _after(changes: list[dict[str, Any]]) -> dict[str, Any]:
    """Log each change, then do what it implies now. The brake before the ceiling: a release
    of both lifts the brake's pause, then the relaunch sees calls allowed."""
    for ch in changes:
        logger.warning(f"admin: {ch['name']} {'reset to the server value' if ch['action'] == 'reset' else 'set'}"
                       f" from the admin panel: {ch['old']!r} -> {ch['new']!r}")
    names = {ch["name"] for ch in changes}
    effects: dict[str, Any] = {}
    if "OPENAI_PAUSED" in names:
        effects["brake"] = _after_brake_change()
    if "LLM_DAILY_COST_BUDGET_USD" in names:
        effects["budget"] = _after_budget_change()
    if "LLM_PROVIDER" in names:
        # The next chat call names the new provider's model (`llm_usage.model_for`). A pause a
        # refusal of the other provider set (a credit spent, a key refused) no longer holds it;
        # the ceiling's and the brake's still do.
        now_in_force = _provider_in_force()
        effects["provider"] = {"provider": now_in_force, "pause_lifted": lift_provider_pauses(now_in_force),
                               "relaunched": []}
        # The owner's wish of 30 October 2026: the work that waits starts again once the chat
        # calls are switched, by the rule of a ceiling raise (`_relaunch_today`: a scenario new
        # at its refusal, once, its paid steps on the provider now in force). Only when calls
        # are allowed now: under a ceiling still reached, or the brake, a relaunch would be
        # refused at its first paid step, and they go on as they would have (midnight, or the
        # brake's release). A change that leaves the provider as it was relaunches nothing.
        if any(ch["name"] == "LLM_PROVIDER" and ch["old"] != ch["new"] for ch in changes) \
                and _calls_allowed_now():
            effects["provider"]["relaunched"] = _relaunch_today("provider switched")
    bust_monitor_cache()
    return effects


def _put_limits(changes: Any) -> dict[str, Any]:
    try:
        done = _runtime_settings.apply(changes)
    except _runtime_settings.SettingsRejected as e:
        raise HTTPException(status_code=422, detail={"errors": e.errors}) from None
    except _runtime_settings.SettingsUnavailable as e:
        raise HTTPException(status_code=503, detail=say(f"the settings table cannot be written ({e})",
                                                        f"la table des réglages ne peut pas être écrite ({e})")) from None
    effects = _after(done)
    return {"changed": done, "effects": effects, **_limits_payload()}


@app.put("/admin/limits", dependencies=[Depends(require_admin_key)], include_in_schema=False)
async def put_admin_limits(request: Request) -> dict[str, Any]:
    """Set one or more limits: {name: value}, names from the allowlist only. Each value is
    checked strictly (type, bounds, a finite number, a boolean is not a number); one bad name or
    value refuses the whole request (422, `detail.errors` per name) and nothing is written.
    Applied at once, logged (one line and one row per change), and the monitor follows.

    The body is read here, AFTER the key has passed (`require_admin_key`): a declared body is
    parsed before the dependencies run, and a malformed one answered 422 without the key, where
    a route that does not exist answers 404. The work runs in the thread pool, off the loop."""
    try:
        changes = json.loads(await request.body())
    except (ValueError, RecursionError):                     # not JSON, not UTF-8, too deep
        raise HTTPException(status_code=422, detail={"errors": {"*": "the body is not valid JSON"}}) from None
    return await run_in_threadpool(_put_limits, changes)


@app.delete("/admin/limits/{name}", dependencies=[Depends(require_admin_key)], include_in_schema=False)
def delete_admin_limit(name: str) -> dict[str, Any]:
    """Remove the override of `name`: back to the server's value (its file, else the code
    default). 422 for a name outside the allowlist."""
    try:
        done = _runtime_settings.reset(name)
    except _runtime_settings.SettingsRejected as e:
        raise HTTPException(status_code=422, detail={"errors": e.errors}) from None
    except _runtime_settings.SettingsUnavailable as e:
        raise HTTPException(status_code=503, detail=say(f"the settings table cannot be written ({e})",
                                                        f"la table des réglages ne peut pas être écrite ({e})")) from None
    effects = _after([done]) if done else {}
    return {"changed": [done] if done else [], "effects": effects, **_limits_payload()}



# ─── Users and their keys (per-user keys, api/core.py `access_refusal`) ───────────────────
# The owner issues a key per user from the admin panel: the key is shown ONCE, in the answer
# to its creation, and only its SHA-256 and its first characters are kept. A user key sees the
# shared library and the scenarios it owns; the scenarios made before the keys belong to no
# one (the master key alone sees them) until they are handed to a user here.

def _user_row(r) -> dict[str, Any]:
    def _iso(v):
        return v.isoformat() if v else None
    return {"id": r["id"], "name": r["name"], "email": r["email"], "key_prefix": r["key_prefix"],
            "read_only": bool(r.get("read_only")),
            "previews": [p for p in (r.get("previews") or ()) if p in KNOWN_PREVIEWS],
            "guest": bool(r.get("guest")), "invited_by_name": r.get("invited_by_name"),
            "member_of": int(r.get("member_of") or 0),
            "created_at": _iso(r["created_at"]), "last_used_at": _iso(r["last_used_at"]),
            "revoked_at": _iso(r["revoked_at"]), "scenarios": int(r.get("scenarios") or 0)}


@app.get("/admin/users", dependencies=[Depends(require_admin_key)], include_in_schema=False)
def list_api_users() -> dict[str, Any]:
    """Every user, its key's first characters (never the key, never its hash), when it was
    last used, whether it is revoked, how many scenarios it owns and how many it was invited
    to, and, for a key made by an invitation (`guest`), who invited it."""
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT u.id, u.name, u.email, u.key_prefix, u.read_only, u.previews, u.created_at,
                   u.last_used_at, u.revoked_at, u.guest,
                   (SELECT i.name FROM api_users i WHERE i.id = u.invited_by) AS invited_by_name,
                   (SELECT count(*) FROM user_scenarios s WHERE s.owner_user_id = u.id) AS scenarios,
                   (SELECT count(*) FROM scenario_members m WHERE m.user_id = u.id) AS member_of
            FROM api_users u ORDER BY u.created_at DESC
        """)).mappings().all()
    return {"users": [_user_row(r) for r in rows], "known_previews": list(KNOWN_PREVIEWS)}


@app.post("/admin/users", status_code=201, dependencies=[Depends(require_admin_key)],
          include_in_schema=False)
async def create_api_user(request: Request) -> dict[str, Any]:
    """{name, email?, read_only?} -> the user and its key, shown this once. A read-only key
    opens and reads its scenarios and the shared library, and every other request it sends is
    refused 403 (api/core.py): the key of the public demo tour."""
    try:
        body = await request.json()
    except Exception:                                        # noqa: BLE001
        body = None
    name = " ".join(str((body or {}).get("name") or "").split())[:255]
    email = (str((body or {}).get("email") or "").strip().lower() or None)
    read_only = (body or {}).get("read_only") is True
    if not name:
        raise HTTPException(status_code=422, detail=say("A name is required", "Un nom est requis"))
    if email and ("@" not in email or len(email) > 255):
        raise HTTPException(status_code=422, detail=say("Not an email address", "Ce n'est pas une adresse email"))
    import uuid
    key = new_user_key()
    user_id = "usk-" + uuid.uuid4().hex[:12]

    def _insert():
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO api_users (id, name, email, key_hash, key_prefix, read_only) "
                "VALUES (:id, :name, :email, :h, :p, :ro)"),
                {"id": user_id, "name": name, "email": email, "h": hash_user_key(key), "p": key[:10],
                 "ro": read_only})
            return conn.execute(text("SELECT *, 0 AS scenarios FROM api_users WHERE id = :id"),
                                {"id": user_id}).mappings().first()
    row = await run_in_threadpool(_insert)
    forget_access_cache()
    logger.info(f"admin: {'read-only ' if read_only else ''}user key issued for {user_id}")
    return {"user": _user_row(row), "key": key}


@app.post("/admin/users/{user_id}/revoke", dependencies=[Depends(require_admin_key)],
          include_in_schema=False)
def revoke_api_user(user_id: str) -> dict[str, Any]:
    """The key stops working at once (the gate's 30-second memory is cleared); the user's
    scenarios stay, and the master key still sees them."""
    with engine.begin() as conn:
        row = conn.execute(text(
            "UPDATE api_users SET revoked_at = COALESCE(revoked_at, NOW()) WHERE id = :id "
            "RETURNING *, (SELECT count(*) FROM user_scenarios s WHERE s.owner_user_id = :id) AS scenarios"),
            {"id": user_id}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail=say("Unknown user", "Utilisateur inconnu"))
    forget_access_cache()
    logger.info(f"admin: user key revoked for {user_id}")
    return {"user": _user_row(row)}


@app.post("/admin/users/{user_id}/new-key", dependencies=[Depends(require_admin_key)],
          include_in_schema=False)
def renew_api_user_key(user_id: str) -> dict[str, Any]:
    """A new key for a user whose key is lost, or must be sent again: the server keeps the hash
    of every key and never the key, so an existing one cannot be shown again. The new key comes
    back in this answer only, as at the user's creation; the old one stops working at once (the
    gate's 30-second memory is cleared). Everything else stays: the user's id, its scenarios,
    the reviews it was invited to, its previews. A revoked user answers 409 (revoking was a
    decision, which a new key would undo), an unknown one 404."""
    key = new_user_key()
    with engine.begin() as conn:
        row = conn.execute(text(
            "UPDATE api_users SET key_hash = :h, key_prefix = :p, last_used_at = NULL "
            "WHERE id = :id AND revoked_at IS NULL "
            "RETURNING *, (SELECT count(*) FROM user_scenarios s WHERE s.owner_user_id = :id) AS scenarios"),
            {"h": hash_user_key(key), "p": key[:10], "id": user_id}).mappings().first()
        if row is None:
            known = conn.execute(text("SELECT 1 FROM api_users WHERE id = :id"), {"id": user_id}).first()
    if row is None:
        if known:
            raise HTTPException(status_code=409, detail=say("This key is revoked", "Cette clé est révoquée"))
        raise HTTPException(status_code=404, detail=say("Unknown user", "Utilisateur inconnu"))
    forget_access_cache()
    logger.info(f"admin: new key issued for {user_id}, the old one no longer works")
    return {"user": _user_row(row), "key": key}


@app.put("/admin/users/{user_id}/previews", dependencies=[Depends(require_admin_key)],
         include_in_schema=False)
async def set_api_user_previews(user_id: str, request: Request) -> dict[str, Any]:
    """{previews: ["review_steps", ...]}: the parts of the interface this user's key tries
    before everyone (api/core.py, `KNOWN_PREVIEWS`), every other key keeping the interface as
    it is. An empty list switches them off. A preview the server does not know answers 422; an
    unknown user 404. The key sees the change within its next request (the gate's 30-second
    memory is cleared). What the key may do on the server does not change."""
    try:
        body = await request.json()
    except Exception:                                        # noqa: BLE001
        body = None
    asked = (body or {}).get("previews") if isinstance(body, dict) else None
    if not isinstance(asked, list) or not all(isinstance(p, str) for p in asked):
        raise HTTPException(status_code=422, detail=say("previews must be a list of names",
                                                        "previews doit être une liste de noms"))
    unknown = sorted({p for p in asked if p not in KNOWN_PREVIEWS})
    if unknown:
        raise HTTPException(status_code=422, detail=say(f"Unknown preview: {', '.join(unknown)}",
                                                        f"Aperçu inconnu : {', '.join(unknown)}"))
    previews = [p for p in KNOWN_PREVIEWS if p in asked]

    def _set():
        with engine.begin() as conn:
            return conn.execute(text(
                "UPDATE api_users SET previews = :p WHERE id = :id "
                "RETURNING *, (SELECT count(*) FROM user_scenarios s WHERE s.owner_user_id = :id) AS scenarios"),
                {"p": previews, "id": user_id}).mappings().first()
    row = await run_in_threadpool(_set)
    if row is None:
        raise HTTPException(status_code=404, detail=say("Unknown user", "Utilisateur inconnu"))
    forget_access_cache()
    logger.info(f"admin: previews of {user_id} set to {previews or 'none'}")
    return {"user": _user_row(row)}


@app.get("/admin/scenario-owners", dependencies=[Depends(require_admin_key)], include_in_schema=False)
def list_scenario_owners() -> dict[str, Any]:
    """Every scenario with its owner (None: the master key's alone), for the panel's hand-over
    list."""
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT id, name, owner_user_id, created_at, extraction_profile FROM user_scenarios
            ORDER BY created_at DESC
        """)).mappings().all()
    return {"scenarios": [{"id": r["id"], "name": r["name"], "owner_user_id": r["owner_user_id"],
                           "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                           "extraction_profile": normalise_profile(r["extraction_profile"])}
                          for r in rows],
            "profiles": list(PROFILES)}


@app.put("/admin/scenario-profiles/{scenario_id}", dependencies=[Depends(require_admin_key)],
         include_in_schema=False)
async def set_scenario_profile(scenario_id: str, request: Request) -> dict[str, Any]:
    """{profile: "one_health" | "generic"}: switch how a review extracts (scenario_store,
    PROFILES). Nothing stored is deleted: its One Health extractions stay on its articles and
    show again if it is switched back. Switched to generic, a One Health extraction running for
    it stops, and its request is dropped, so nothing more is paid for the template."""
    try:
        body = await request.json()
    except Exception:                                        # noqa: BLE001
        body = None
    profile = (body or {}).get("profile") if isinstance(body, dict) else None
    if profile not in PROFILES:
        raise HTTPException(status_code=422, detail=say(
            f"profile must be one of: {', '.join(PROFILES)}",
            f"profile doit valoir : {', '.join(PROFILES)}"))

    def _set():
        with engine.begin() as conn:
            return conn.execute(text("UPDATE user_scenarios SET extraction_profile = :p WHERE id = :id"),
                                {"p": profile, "id": scenario_id}).rowcount
    if not await run_in_threadpool(_set):
        raise HTTPException(status_code=404, detail=say("Unknown scenario", "Scénario inconnu"))
    if profile == PROFILE_GENERIC:
        from .extraction import stop_extraction          # lazy: extraction loads after this module
        try:
            await run_in_threadpool(stop_extraction, scenario_id)
        except Exception as e:                           # noqa: BLE001 - the switch is made
            logger.warning(f"admin: profile of {scenario_id}: stopping its extraction: {e}")
    logger.info(f"admin: scenario {scenario_id} extracts as {profile}")
    return {"scenario_id": scenario_id, "extraction_profile": profile}


@app.put("/admin/scenario-owners/{scenario_id}", dependencies=[Depends(require_admin_key)],
         include_in_schema=False)
async def set_scenario_owner(scenario_id: str, request: Request) -> dict[str, Any]:
    """{user_id: "usk-..." | null}: hand a scenario to a user, or back to the master key alone."""
    try:
        body = await request.json()
    except Exception:                                        # noqa: BLE001
        body = None
    user_id = (body or {}).get("user_id") if isinstance(body, dict) else None
    user_id = str(user_id) if user_id else None

    def _set():
        with engine.begin() as conn:
            if user_id and not conn.execute(text("SELECT 1 FROM api_users WHERE id = :id"),
                                            {"id": user_id}).first():
                return "no_user"
            n = conn.execute(text("UPDATE user_scenarios SET owner_user_id = :u WHERE id = :id"),
                             {"u": user_id, "id": scenario_id}).rowcount
            return "ok" if n else "no_scenario"
    outcome = await run_in_threadpool(_set)
    if outcome == "no_user":
        raise HTTPException(status_code=422, detail=say("Unknown user", "Utilisateur inconnu"))
    if outcome == "no_scenario":
        raise HTTPException(status_code=404, detail=say("Unknown scenario", "Scénario inconnu"))
    forget_access_cache()
    logger.info(f"admin: scenario {scenario_id} handed to {user_id or 'the master key'}")
    return {"scenario_id": scenario_id, "owner_user_id": user_id}
