"""The study card of every relevant article: where, when, and on how many units its data were
collected, whatever the review's question.

WHY. The One Health template (api/extraction.py) answers the questions of one group. Every
review, whatever it is about, wants the same few facts of each paper: its design (already in
its PICO), the countries and the region its data come from, the years they were collected,
and how many units it studied. A review that is not One Health (scenario_store, PROFILES)
extracts these, then its own grid (api/extraction_templates.py).

HOUSE RULE (CLAUDE.md): every extraction reads ALL the relevant articles, by map then reduce.

- MAP: the card is asked with the PICO of a new article (api/pico_map.py, `study_card` in
  `pico_json`), at the cost of a hundred more answer tokens. An article whose PICO was written
  before has none: this module reads it for its card alone, ONE short call per article, once,
  cached in `pico_json` (`study_card`, and `card_attempts` for an answer that could not be
  used). The articles are shared by the reviews: a card read for one review serves them all.
- REDUCE: api/digest.py counts the cards over the whole relevant subset in SQL
  (`study_card_digest` for the page, `corpus_digest` for the brief and the assistant).

The pass runs in the pipeline, after the PICO step, and on request
(`POST /user-scenarios/{id}/study-card/run`). A request someone made is kept on the scenario
(`scenario_settings.study_card_request`) and carried to its end by the background worker
after a restart, the daily ceiling or a provider outage (`resume_requested_card_passes`), as
the extraction and the concept annotation are. Nothing reads the cards of the whole library
in the background: the catch-up is paid for the reviews that ask for it.
"""
from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import Depends, HTTPException
from sqlalchemy import text

from .core import (_env_int, _openai_pause_reason, _pause_after_llm_error, app, engine, logger,
                   register_job_registry, require_api_key)
from .documents import refresh_reading_card_columns
from .pico_map import PicoUnreadable, extract_card, pico_fulltext_chunks
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404, has_fulltext_chunk_sql,
                             relevance_order_sql, relevant_gate_sql)
from llm_usage import ProviderWatch, is_transient_llm_error

#: No cap by default, as for every extraction. STUDY_CARD_MAX_ARTICLES > 0 sets one per pass
#: (an operational fallback for a day when the LLM budget must be held).
CARD_MAX_ARTICLES = _env_int("STUDY_CARD_MAX_ARTICLES", 0, 0)
_CARD_WORKERS = 4
#: Unusable answers (deterministic at temperature 0) after which an article is not asked
#: again. An outage of the API is charged to nobody.
CARD_MAX_ATTEMPTS = 3
#: How often the background worker looks for requests to resume (its cycle is 30 s).
CARD_RESUME_EVERY_S = 60

_card_lock = threading.Lock()
_card_jobs: dict[str, dict[str, Any]] = {}
register_job_registry("study_card", _card_jobs, lock=_card_lock)
_card_resume_last = [time.time()]

CARD_ATTEMPTS_SQL = ("CASE WHEN jsonb_typeof(d.pico_json->'card_attempts') = 'number' "
                     "THEN (d.pico_json->>'card_attempts')::int ELSE 0 END")
#: An article that carries its card.
HAS_CARD_SQL = "jsonb_typeof(d.pico_json->'study_card') = 'object'"
#: A PICO without its card: to read, until its attempts are spent. An article without a PICO
#: gets its card with its PICO (the PICO step, the background worker), not here.
LACKS_CARD_SQL = ("d.pico_json IS NOT NULL "
                  "AND jsonb_typeof(d.pico_json->'study_card') IS DISTINCT FROM 'object'")


def _card_rows(scenario_id: str) -> list[dict]:
    """The relevant articles whose PICO waits for its card, ALL of them (the gate of the whole
    application), in the corpus's order of relevance: an operational cap takes the closest to
    the question, not the smallest ids."""
    thr = _get_scenario_threshold(scenario_id)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(f"""
            SELECT d.id, d.title, d.abstract, {has_fulltext_chunk_sql('d')} AS has_chunk
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
              AND {LACKS_CARD_SQL} AND {CARD_ATTEMPTS_SQL} < :max_attempts
            ORDER BY {relevance_order_sql('d', 'ars', ':thr')}
        """), {"sid": scenario_id, "thr": thr, "max_attempts": CARD_MAX_ATTEMPTS}).mappings().all()]


def card_counts(scenario_id: str) -> dict[str, int]:
    """Where the scenario's cards stand, counted on ALL its relevant articles, in one
    statement. Raises on a database error."""
    thr = _get_scenario_threshold(scenario_id)
    with engine.connect() as conn:
        row = dict(conn.execute(text(f"""
            SELECT COUNT(*) AS n_relevant,
                   COUNT(*) FILTER (WHERE d.pico_json IS NOT NULL) AS n_with_pico,
                   COUNT(*) FILTER (WHERE {HAS_CARD_SQL}) AS n_with_card,
                   COUNT(*) FILTER (WHERE {LACKS_CARD_SQL} AND {CARD_ATTEMPTS_SQL} < :max_attempts) AS n_pending,
                   COUNT(*) FILTER (WHERE {LACKS_CARD_SQL} AND {CARD_ATTEMPTS_SQL} >= :max_attempts) AS n_given_up
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
        """), {"sid": scenario_id, "thr": thr, "max_attempts": CARD_MAX_ATTEMPTS}).mappings().first() or {})
    out = {k: int(row.get(k) or 0) for k in ("n_relevant", "n_with_pico", "n_with_card", "n_pending", "n_given_up")}
    # Without a PICO, the card comes with it (the PICO step and the background worker).
    out["n_without_pico"] = out["n_relevant"] - out["n_with_pico"]
    return out


def _job_view(scenario_id: str) -> dict[str, Any]:
    with _card_lock:
        job = dict(_card_jobs.get(scenario_id) or {})
    return {"running": bool(job.get("running")),
            "job": ({k: job.get(k, 0) for k in ("total", "done", "failed", "transient", "skipped")}
                    | {"paused": job.get("paused")}) if job else None,
            "error": job.get("error")}


def _card_client():
    """The pass's LLM client, in one place the tests replace; metered under the pass's name."""
    from llm_usage import MeteredOpenAI as _OAI
    return _OAI(timeout=90.0, purpose="study_card", background=True)


def _count_card_attempt(article_id: int) -> None:
    try:
        with engine.begin() as conn:
            conn.execute(text(f"""
                UPDATE literature_document AS d
                SET pico_json = d.pico_json || jsonb_build_object('card_attempts', {CARD_ATTEMPTS_SQL} + 1)
                WHERE d.id = :id AND d.pico_json IS NOT NULL
            """), {"id": article_id})
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"study card attempts {article_id}: {e}")


def _fill_cards(scenario_id: str, max_articles: int = 0) -> dict[str, Any]:
    """The pass itself, the scenario already claimed (`_claim_card`)."""
    import json
    rows = _card_rows(scenario_id)
    cap = int(max_articles or CARD_MAX_ARTICLES or 0)
    if cap > 0:
        rows = rows[:cap]
    with _card_lock:
        _card_jobs[scenario_id].update({"total": len(rows), "done": 0, "failed": 0,
                                        "transient": 0, "skipped": 0, "paused": None})
    if not rows:
        return {"total": 0, "done": 0, "failed": 0, "paused": None}
    # The pass stops when the provider no longer answers (outage, quota, configuration),
    # instead of failing on every article left.
    watch = ProviderWatch(cooldown=_openai_pause_reason)
    if watch.preflight("study_card"):
        with _card_lock:
            _card_jobs[scenario_id]["paused"] = watch.reason
            _card_jobs[scenario_id]["skipped"] = len(rows)
        logger.warning(f"study card {scenario_id}: no call made, {watch.reason}")
        return {"total": len(rows), "done": 0, "failed": 0, "paused": watch.reason}
    client = _card_client()

    def _work(row: dict) -> str:
        aid = row["id"]
        if watch.stopped():
            return "skipped"
        try:
            chunks = None
            if row.get("has_chunk"):
                with engine.connect() as conn:
                    chunks = pico_fulltext_chunks(conn, aid)
            if len((row.get("abstract") or "").strip()) < 50 and not chunks:
                raise PicoUnreadable("neither an abstract nor a full text to read",
                                     "ni résumé ni texte intégral à lire")
            card, _source = extract_card(client, row.get("title"), row.get("abstract"), chunks,
                                         label=f"study card {aid}")
        except PicoUnreadable as e:
            watch.success()                                  # the provider answered
            logger.warning(f"study card article {aid}: {e}")
            _count_card_attempt(aid)
            return "failed"
        except Exception as e:                               # noqa: BLE001
            if is_transient_llm_error(e):
                watch.failure(e)
                _pause_after_llm_error(e)
                logger.warning(f"study card article {aid}: {e} (transient: no attempt charged)")
                return "transient"
            watch.success()
            logger.warning(f"study card article {aid}: {e}")
            _count_card_attempt(aid)
            return "failed"
        watch.success()
        try:
            with engine.begin() as conn:
                conn.execute(text("""
                    UPDATE literature_document
                    SET pico_json = pico_json || jsonb_build_object('study_card', CAST(:c AS jsonb))
                    WHERE id = :id AND pico_json IS NOT NULL
                """), {"id": aid, "c": json.dumps(card, ensure_ascii=False)})
                # Its size and its risk of bias feed the columns and the quality score, as
                # the PICO writer's card does (api/enrichment.pico_one).
                refresh_reading_card_columns(conn, [aid])
        except Exception as e:                               # noqa: BLE001
            logger.warning(f"study card article {aid}: {e}")
            return "failed"
        return "done"

    with ThreadPoolExecutor(max_workers=_CARD_WORKERS) as ex:
        for outcome in ex.map(_work, rows):
            with _card_lock:
                _card_jobs[scenario_id][outcome] += 1
    with _card_lock:
        if watch.reason:
            _card_jobs[scenario_id]["paused"] = watch.reason
            logger.warning(f"study card {scenario_id} paused, provider unavailable: {watch.reason}")
        job = _card_jobs[scenario_id]
        return {k: job[k] for k in ("total", "done", "failed")} | {"paused": job.get("paused")}


def _claim_card(scenario_id: str) -> bool:
    """One pass at a time per scenario: two at once would pay twice for the same articles."""
    with _card_lock:
        if _card_jobs.get(scenario_id, {}).get("running"):
            return False
        _card_jobs[scenario_id] = {"running": True, "started_at": time.time(), "total": 0, "done": 0,
                                   "failed": 0, "transient": 0, "skipped": 0, "paused": None}
        return True


def _release_card(scenario_id: str, error: str | None = None) -> None:
    with _card_lock:
        job = _card_jobs.setdefault(scenario_id, {})
        job["running"] = False
        if error:
            job["error"] = error[:300]


def _pass(scenario_id: str, max_articles: int, persist: str | None) -> dict[str, Any]:
    """Run the pass on a claimed scenario, release it, and settle the request it ran for."""
    try:
        out = _fill_cards(scenario_id, max_articles)
    except Exception as e:
        _release_card(scenario_id, str(e))
        if persist:
            _settle_card_request(scenario_id, {"done": 0, "paused": None, "error": str(e)})
        raise
    _release_card(scenario_id)
    if persist:
        _settle_card_request(scenario_id, out)
    return out


def run_card_pass(scenario_id: str, max_articles: int = 0) -> dict[str, Any]:
    """The pass, SYNCHRONOUS: for the pipeline, which runs it after its PICO step. A pipeline
    cut by a restart resumes from its first unfinished step, this one included."""
    if not os.getenv("OPENAI_API_KEY"):
        return {"status": "no_llm"}
    if not _claim_card(scenario_id):
        return {"status": "running"}
    return {"status": "done", **_pass(scenario_id, max_articles, None)}


def start_card_pass(scenario_id: str, max_articles: int = 0, persist: str | None = None) -> dict[str, Any]:
    """The pass in the background, one at a time per scenario. `persist` (`new` from the
    button, `resume` from the background worker): the request is kept on the scenario and
    carried to its end (`resume_requested_card_passes`), even when no call can be made now.
    Not with a cap on the pass: resuming it would lift the cap pass after pass."""
    persist = persist if persist in ("new", "resume") and not (max_articles or CARD_MAX_ARTICLES) else None
    if not os.getenv("OPENAI_API_KEY"):
        return {"status": "no_llm"}
    if persist == "new":
        _record_card_request(scenario_id)
    if not _claim_card(scenario_id):
        return {"status": "running"}

    def _run():
        try:
            _pass(scenario_id, max_articles, persist)
        except Exception as e:                               # noqa: BLE001
            logger.warning(f"study card {scenario_id}: {e}")

    threading.Thread(target=_run, daemon=True, name=f"study-card-{scenario_id}").start()
    return {"status": "started"}


# ── The request, carried to its end ────────────────────────────────────────────
def _load_card_request(scenario_id: str) -> dict | None:
    """The scenario's unfinished request, or None. Never raises."""
    try:
        with engine.connect() as conn:
            rec = conn.execute(text("SELECT study_card_request FROM scenario_settings WHERE scenario_id = :sid"),
                               {"sid": scenario_id}).scalar()
        return rec if isinstance(rec, dict) else None
    except Exception as e:                                   # noqa: BLE001 - read as none
        logger.warning(f"study card request {scenario_id}: unreadable ({e})")
        return None


def _store_card_request(scenario_id: str, rec: dict | None) -> None:
    """Write the record, or clear it (None). Never raises."""
    import json
    try:
        with engine.begin() as conn:
            if rec is None:
                conn.execute(text("UPDATE scenario_settings SET study_card_request = NULL WHERE scenario_id = :sid"),
                             {"sid": scenario_id})
            else:
                conn.execute(text(
                    "INSERT INTO scenario_settings (scenario_id, study_card_request) VALUES (:sid, CAST(:j AS jsonb)) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET study_card_request = EXCLUDED.study_card_request"),
                    {"sid": scenario_id, "j": json.dumps(rec, ensure_ascii=False, default=str)})
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"study card request {scenario_id}: not written ({e})")


def _record_card_request(scenario_id: str) -> None:
    """Someone asked: a fresh record (a request that had given up starts over)."""
    from .extraction import _now_utc                         # lazy: extraction is loaded after this module
    _store_card_request(scenario_id, {"requested_at": _now_utc().isoformat(), "resumes": 0, "stop": None,
                                 "reason": None, "gave_up": False, "resume_at": None})


def _settle_card_request(scenario_id: str, out: dict[str, Any]) -> None:
    """At the end of a pass run for the request: cleared when nothing is left to read;
    otherwise kept, with why the pass stopped, what is left and when it resumes. A pass that
    read nothing, EXTRACTION_MAX_RESUMES times in a row, for a cause of its own (not the
    ceiling or the brake, which lift by themselves), gives up until the next click. Never
    raises."""
    try:
        rec = _load_card_request(scenario_id)
        if rec is None:
            return
        remaining = card_counts(scenario_id)["n_pending"]
        if remaining <= 0:
            _store_card_request(scenario_id, None)
            logger.info(f"study card {scenario_id}: request complete, nothing left to read")
            return
        from .extraction import _STOPS_THAT_LIFT, EXTRACTION_MAX_RESUMES, _now_utc, _resume_at, _stop_of
        done = int(out.get("done") or 0)
        stop = _stop_of(out.get("paused"), None, out.get("error"))
        resumes = 0 if done > 0 else int(rec.get("resumes") or 0)
        gave_up = done <= 0 and resumes >= EXTRACTION_MAX_RESUMES and stop not in _STOPS_THAT_LIFT
        rec.update({"stop": stop, "reason": str(out.get("paused") or out.get("error") or "")[:300] or None,
                    "remaining": remaining, "resumes": resumes, "gave_up": gave_up,
                    "resume_at": None if gave_up else _resume_at(stop, resumes),
                    "stopped_at": _now_utc().isoformat()})
        _store_card_request(scenario_id, rec)
        logger.info(f"study card {scenario_id}: {remaining} articles left ({stop}); "
                    + ("gave up resuming by itself" if gave_up else f"resumes at {rec['resume_at'] or 'the next look'}"))
    except Exception as e:                                   # noqa: BLE001 - the pass is over
        logger.warning(f"study card {scenario_id}: request not settled ({e})")


def card_request_view(rec: dict | None) -> dict | None:
    """What the page reads of a request: None when there is none. Pure."""
    if not isinstance(rec, dict):
        return None
    return {"requested_at": rec.get("requested_at"), "stop": rec.get("stop"), "reason": rec.get("reason"),
            "resume_at": rec.get("resume_at"), "remaining": rec.get("remaining"),
            "resumes": int(rec.get("resumes") or 0), "gave_up": bool(rec.get("gave_up"))}


def resume_requested_card_passes(force: bool = False) -> dict[str, int]:
    """Start again the requests a pass left unfinished, once they are due (`resume_at`, None
    being "now"): the background worker calls it every cycle, and it looks at most once per
    CARD_RESUME_EVERY_S (`force`: the tests). A request whose scenario is gone is cleared; one
    that gave up waits for a click; one whose scenario runs a pass waits for its end. A start
    that cannot call (the ceiling, the brake, an outage) writes when to look again, and counts
    no resume. Never raises; returns the counts."""
    out = {"requests": 0, "started": 0, "waiting": 0, "cleared": 0}
    if not force and time.time() - _card_resume_last[0] < CARD_RESUME_EVERY_S:
        return out
    _card_resume_last[0] = time.time()
    if not os.getenv("OPENAI_API_KEY"):
        return out
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT scenario_id, study_card_request FROM scenario_settings "
                                     "WHERE study_card_request IS NOT NULL")).all()
    except Exception as e:                                   # noqa: BLE001 - the next look
        logger.warning(f"resume_requested_card_passes: {e}")
        return out
    from .extraction import _now_utc, _request_when, _resume_at, _stop_of   # lazy, see above
    now = _now_utc()
    for sid, rec in rows:
        sid = str(sid)
        if not isinstance(rec, dict) or rec.get("gave_up"):
            continue
        out["requests"] += 1
        if _job_view(sid)["running"]:
            continue
        due = _request_when(rec.get("resume_at"))
        if due is not None and due > now:
            out["waiting"] += 1
            continue
        try:
            _get_user_scenario_or_404(sid)
        except HTTPException:
            _store_card_request(sid, None)
            out["cleared"] += 1
            continue
        except Exception as e:                               # noqa: BLE001 - the next look
            logger.warning(f"resume_requested_card_passes {sid}: {e}")
            continue
        try:
            probe = ProviderWatch(cooldown=_openai_pause_reason)
            if probe.preflight("study_card"):
                rec.update({"stop": _stop_of(probe.reason), "reason": str(probe.reason)[:300]})
                rec["resume_at"] = _resume_at(rec["stop"], int(rec.get("resumes") or 0))
                _store_card_request(sid, rec)
                out["waiting"] += 1
                continue
            rec["resumes"] = int(rec.get("resumes") or 0) + 1
            _store_card_request(sid, rec)
            if start_card_pass(sid, persist="resume").get("status") == "started":
                out["started"] += 1
                logger.info(f"study card {sid}: request resumed (last stop: {rec.get('stop') or 'cut by a restart'}, "
                            f"{rec.get('remaining')} left)")
            else:
                out["waiting"] += 1
        except Exception as e:                               # noqa: BLE001 - one scenario never stops the others
            logger.warning(f"resume_requested_card_passes {sid}: {e}")
    return out


# ── Routes ─────────────────────────────────────────────────────────────────────
def study_card_view(scenario_id: str) -> dict[str, Any]:
    """What the page shows: the cards counted over the whole relevant subset, where the pass
    stands, and the request it carries."""
    from .digest import study_card_digest                    # lazy: digest is loaded after this module
    out = study_card_digest(scenario_id)
    try:
        out.update(card_counts(scenario_id))
    except Exception as e:                                   # noqa: BLE001 - the digest says it
        logger.warning(f"study card counts {scenario_id}: {e}")
        out["complete"] = False
    out.update(_job_view(scenario_id))
    out["request"] = card_request_view(_load_card_request(scenario_id))
    out["max_articles"] = CARD_MAX_ARTICLES
    return out


@app.get("/user-scenarios/{scenario_id}/study-card")
def get_scenario_study_card(scenario_id: str) -> dict[str, Any]:
    """The study card of the review (countries, regions, years of data collection, sample
    sizes by unit), counted in SQL over ALL its relevant articles, and how many carry theirs.
    A read never starts the paid pass."""
    _get_user_scenario_or_404(scenario_id)
    return study_card_view(scenario_id)


@app.post("/user-scenarios/{scenario_id}/study-card/run")
def run_scenario_study_card(scenario_id: str, max_articles: int = 0,
                            _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Read, in the background, the card of EVERY relevant article whose PICO has none. No cap
    but `max_articles` or STUDY_CARD_MAX_ARTICLES; without one, the request is kept and carried
    to its end. Follow it with GET /user-scenarios/{id}/study-card."""
    _get_user_scenario_or_404(scenario_id)
    out = start_card_pass(scenario_id, max(0, int(max_articles or 0)), persist="new")
    counts = card_counts(scenario_id)
    return {**out, "n_relevant": counts["n_relevant"], "n_pending": counts["n_pending"]}
