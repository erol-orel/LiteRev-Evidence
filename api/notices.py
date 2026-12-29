"""The notices published against an article after it: retracted, under an expression of concern,
corrected.

A retracted trial could be found, included and pooled without a word (audit fulltext_eligibility-8).
Crossref publishes, free of charge, every notice its members deposit and the whole Retraction Watch
database. Their list is copied into `article_notice` (a notice's kind, its DOI, its date, by the
DOI of the article it is about) and compared by DOI with every article, whenever it entered the
library: no request per article, no model.

The copy is a daily job (`refresh_notices`, run by api/scheduled_jobs.py): the notices Crossref
indexed since the last copy, and once a month the whole list again, after which a notice Crossref
no longer lists is dropped. PubMed's publication type "Retracted Publication", read when a record
came in, counts too: it says so for an article without a DOI.

A notice is shown and never decides: no article is excluded by it. "retracted" is a reason a
reviewer may give, at both stages, and the review lists the articles it keeps that have one.
"""
from __future__ import annotations

import os
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from sqlalchemy import text

from .core import CONTACT_EMAIL, app, engine, logger
from .documents import _normalize_doi, sanitize_db_text
from .scenario_store import _get_scenario_threshold, _get_user_scenario_or_404, relevant_gate_sql, screening_status_sql

RETRACTED, CONCERN, CORRECTED = "retracted", "concern", "corrected"
#: The most serious first: an article with several notices is shown with this one.
KINDS = (RETRACTED, CONCERN, CORRECTED)
#: Crossref's update types, as they are asked for and read. New editions, new versions, addenda
#: and clarifications say nothing against an article.
UPDATE_TYPES = {
    "retraction": RETRACTED, "removal": RETRACTED, "withdrawal": RETRACTED,
    "expression_of_concern": CONCERN, "partial_retraction": CONCERN,
    "correction": CORRECTED, "erratum": CORRECTED, "corrigendum": CORRECTED,
}
#: Two walks: the serious notices (about 92,000) are there before the corrections (350,000).
_WALKS = (tuple(k for k, v in UPDATE_TYPES.items() if v != CORRECTED),
          tuple(k for k, v in UPDATE_TYPES.items() if v == CORRECTED))
CROSSREF_WORKS = "https://api.crossref.org/works"
PAGE_ROWS = 1000
#: The whole list is read again this many days after the last time it was.
FULL_EVERY_DAYS = 30
#: Days read again before the last copy: Crossref indexes a deposit with some delay.
OVERLAP_DAYS = 3
#: A walk that brought less than this share of what Crossref announced is not the whole list.
WHOLE_SHARE = 0.95
PAGE_TRIES = 7
#: Crossref takes one request at a time and one a second from a caller that gives no
#: address, a little more from one that does (`CROSSREF_MAILTO`).
PAGE_PAUSE_S = 1.0
MAX_WAIT_S = 300

JOB = "article_notices"

_DDL = (
    """CREATE TABLE IF NOT EXISTS article_notice (
           doi        TEXT        NOT NULL,
           kind       VARCHAR(16) NOT NULL,
           notice_doi TEXT,
           noticed_on DATE,
           seen_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
           PRIMARY KEY (doi, kind)
       )""",
)


def _ensure_article_notice() -> None:
    from .schema_boot import _exec_ddl_isolated
    _exec_ddl_isolated(list(_DDL), "_ensure_article_notice")


try:
    _ensure_article_notice()
except Exception as _e:  # pragma: no cover - a database that does not answer
    logger.warning(f"_ensure_article_notice: {_e}")


# ── Reading a notice ─────────────────────────────────────────────────────────

def _rank_sql(col: str) -> str:
    return f"CASE {col} WHEN '{RETRACTED}' THEN 0 WHEN '{CONCERN}' THEN 1 ELSE 2 END"


def notice_sql(doc: str = "d") -> str:
    """The most serious notice of `{doc}` as JSON (`kind`, `doi` of the notice, `date`), or NULL."""
    return f"""(SELECT jsonb_build_object('kind', n.kind, 'doi', n.notice_doi, 'date', n.noticed_on)
        FROM (SELECT an.kind, an.notice_doi, an.noticed_on FROM article_notice an WHERE an.doi = lower({doc}.doi)
              UNION ALL
              SELECT '{RETRACTED}', NULL, NULL WHERE {doc}.publication_type ILIKE '%retracted publication%') n
        ORDER BY {_rank_sql('n.kind')}, n.noticed_on DESC NULLS LAST LIMIT 1)"""


def notices_for(ids: Iterable[Any]) -> dict[int, dict[str, Any]]:
    """{article id: its notice}, for those of `ids` that have one. Never raises: a list is shown
    without its marks rather than not at all."""
    wanted = [int(i) for i in ids if i is not None]
    if not wanted:
        return {}
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(f"""
                SELECT id, notice FROM (SELECT d.id, {notice_sql('d')} AS notice FROM literature_document d
                                        WHERE d.id = ANY(CAST(:ids AS bigint[]))) x
                WHERE notice IS NOT NULL
            """), {"ids": wanted}).all()
        return {int(r[0]): dict(r[1]) for r in rows}
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"notices_for: {e}")
        return {}


def with_notices(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """`rows` (each with an `id`), with the `notice` of each, None when it has none."""
    out = [dict(r) for r in rows]
    found = notices_for(r.get("id") for r in out)
    for r in out:
        r["notice"] = found.get(int(r["id"])) if r.get("id") is not None else None
    return out


def _last_copy(conn) -> datetime | None:
    return conn.execute(text("SELECT MAX(started_at) FROM scheduled_job_run WHERE job = :j AND state = 'done'"),
                        {"j": JOB}).scalar()


@app.get("/user-scenarios/{scenario_id}/notices")
def get_scenario_notices(scenario_id: str) -> dict[str, Any]:
    """Every article this review keeps (its relevant subset) that carries a notice, the most
    serious first: `retracted`, `concern`, `corrected`, with the DOI and the date of the notice
    and the review's decision. `checked_at`: when Crossref's list was last copied, null before
    the first copy."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT * FROM (
                SELECT d.id, d.title, d.year, d.doi, d.pmid, {screening_status_sql('d', 'ars')} AS screening_status,
                       {notice_sql('d')} AS notice
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
                WHERE {relevant_gate_sql('d', 'ars', ':thr')}) x
            WHERE notice IS NOT NULL
            ORDER BY {_rank_sql("notice->>'kind'")}, notice->>'date' DESC NULLS LAST, id
        """), {"sid": scenario_id, "thr": _get_scenario_threshold(scenario_id)}).mappings().all()
        checked = _last_copy(conn)
    articles = [dict(r) for r in rows]
    return {"scenario_id": scenario_id, "checked_at": checked, "articles": articles,
            "counts": {k: sum(1 for a in articles if a["notice"]["kind"] == k) for k in KINDS}}


# ── Copying Crossref's list ──────────────────────────────────────────────────

def _day(updated: Any) -> date | None:
    """The day of a Crossref date (`date-parts`: a year, a month and a day may be missing). PURE."""
    try:
        parts = [int(p) for p in (updated or {})["date-parts"][0] if p is not None]
        return date(parts[0], *(parts[1:3] + [1, 1])[:2]) if parts and 1800 <= parts[0] <= 2200 else None
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None


def parse_notices(items: Iterable[dict]) -> list[dict[str, Any]]:
    """The notices in Crossref's works (`DOI`, `update-to`): one per article and kind, the latest
    when there are several. PURE."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for item in items or ():
        notice = (_normalize_doi(sanitize_db_text(item.get("DOI"))) or "").lower() or None
        for u in item.get("update-to") or ():
            kind = UPDATE_TYPES.get(str(u.get("type") or "").strip().lower().replace("-", "_"))
            doi = (_normalize_doi(sanitize_db_text(u.get("DOI"))) or "").lower()
            if not kind or not doi.startswith("10.") or len(doi) > 500:
                continue
            on = _day(u.get("updated"))
            had = out.get((doi, kind))
            if had is None or (on or date.min) > (had["on"] or date.min):
                out[(doi, kind)] = {"doi": doi, "kind": kind, "notice": notice, "on": on}
    return list(out.values())


_UPSERT = """
    INSERT INTO article_notice AS a (doi, kind, notice_doi, noticed_on, seen_at)
    SELECT x.doi, x.kind, x.notice, x.on_day, NOW()
    FROM unnest(CAST(:dois AS text[]), CAST(:kinds AS text[]), CAST(:notices AS text[]), CAST(:days AS date[]))
         AS x(doi, kind, notice, on_day)
    ON CONFLICT (doi, kind) DO UPDATE SET
        seen_at = NOW(),
        notice_doi = CASE WHEN {newer} THEN EXCLUDED.notice_doi ELSE a.notice_doi END,
        noticed_on = CASE WHEN {newer} THEN EXCLUDED.noticed_on ELSE a.noticed_on END
""".format(newer="COALESCE(EXCLUDED.noticed_on, '0001-01-01') >= COALESCE(a.noticed_on, '0001-01-01')")


def _store_notices(rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    with engine.begin() as conn:
        conn.execute(text(_UPSERT), {"dois": [r["doi"] for r in rows], "kinds": [r["kind"] for r in rows],
                                     "notices": [r["notice"] for r in rows], "days": [r["on"] for r in rows]})


def _crossref_page(params: dict[str, Any]) -> dict[str, Any]:
    """One page of Crossref, asked again after a wait when it fails or says to slow down."""
    import requests
    contact = os.getenv("CROSSREF_MAILTO", CONTACT_EMAIL).strip()
    if contact:
        params = {**params, "mailto": contact}
    for attempt in range(PAGE_TRIES):
        wait = 10 * 2 ** attempt
        try:
            r = requests.get(CROSSREF_WORKS, params=params, timeout=90)
            if r.status_code != 429 and r.status_code < 500:
                r.raise_for_status()
                message = r.json()["message"]
                time.sleep(PAGE_PAUSE_S)
                return message
            error: Exception = RuntimeError(f"Crossref answered {r.status_code}")
            asked = str(r.headers.get("retry-after") or "")
            wait = max(wait, int(asked)) if asked.isdigit() else wait
        except (requests.ConnectionError, requests.Timeout, ValueError, KeyError) as e:
            error = e
        if attempt + 1 < PAGE_TRIES:
            time.sleep(min(wait, MAX_WAIT_S))
    raise error


def _walk(types: tuple[str, ...], since: date | None, fetch: Callable[[dict], dict]) -> tuple[int, int]:
    """Copy every notice of `types` (indexed since `since`): (works read, works announced)."""
    filters = [f"update-type:{t}" for t in types]
    if since:
        filters.append(f"from-index-date:{since.isoformat()}")
    cursor, seen, total = "*", 0, 0
    while cursor:
        page = fetch({"filter": ",".join(filters), "select": "DOI,update-to", "rows": PAGE_ROWS, "cursor": cursor})
        items = page.get("items") or []
        total = max(total, int(page.get("total-results") or 0))
        if not items:
            break
        _store_notices(parse_notices(items))
        seen += len(items)
        cursor = page.get("next-cursor")
    return seen, total


def _copy_since(now: datetime) -> date | None:
    """The day the next copy reads from; None when the whole list is due."""
    with engine.connect() as conn:
        whole = conn.execute(text("""
            SELECT MAX(started_at) FROM scheduled_job_run
            WHERE job = :j AND state = 'done' AND detail->>'whole' = 'true'"""), {"j": JOB}).scalar()
        last = _last_copy(conn)
    if whole is None or now - whole >= timedelta(days=FULL_EVERY_DAYS):
        return None
    return (last - timedelta(days=OVERLAP_DAYS)).date()


def refresh_notices(fetch: Callable[[dict], dict] | None = None) -> dict[str, Any]:
    """Copy the notices Crossref indexed since the last copy, or the whole list when it is due.
    After a whole list, the notices it no longer has are dropped, never after one cut short."""
    since = _copy_since(datetime.now(timezone.utc))
    with engine.connect() as conn:
        started = conn.execute(text("SELECT clock_timestamp()")).scalar()
    read = announced = 0
    for types in _WALKS:
        seen, total = _walk(types, since, fetch or _crossref_page)
        read, announced = read + seen, announced + total
    complete = read >= WHOLE_SHARE * announced and (since is not None or read > 0)
    dropped = 0
    with engine.begin() as conn:
        if since is None and complete:
            dropped = conn.execute(text("DELETE FROM article_notice WHERE seen_at < :at"), {"at": started}).rowcount
        held = conn.execute(text("SELECT COUNT(*) FROM article_notice")).scalar()
    return {"whole": since is None, "since": since, "read": read, "announced": announced,
            "complete": complete, "dropped": int(dropped or 0), "held": int(held or 0)}


def notices_outcome(result: dict) -> dict:
    """The record of a run. Pure."""
    ok = bool(result.get("complete"))
    return {"state": "done" if ok else "partial", "detail": result,
            "error": None if ok else f"{result.get('read')} notices read of {result.get('announced')} announced"}
