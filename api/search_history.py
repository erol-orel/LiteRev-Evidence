"""What a review reports of its searches, as PRISMA-S asks for it: each search with its date,
who ran it, the text each database received and what it returned; the records removed as
duplicates, with the record kept; and the files a reviewer imported, with the search they come
from.

Before lot 10 the figures of each search were kept and not its text, a duplicate left without a
trace, and a RIS file exported from Embase was counted as "added by hand".

Three tables, all about one review:

- `search_run_log`: one row per search (`record_search`, called by the populate once its figures
  are stored). A source replayed from the answer cache keeps the date of its real answer.
- `scenario_dedup_log`: one row per link the de-duplication removed (`log_removed_duplicates`),
  which a reviewer can put back (`undo_removed_duplicate`): the pair is then "distinct" for good.
- `scenario_import`: one row per reference file uploaded. Declared (which database, when, with
  which strategy), its records count in the identification of the PRISMA diagram
  (`with_reported_sources`); undeclared, they stay "added by hand" as before.
"""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone
from typing import Any

from fastapi import Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text

from .core import actor_name_sql, actor_of, app, engine, logger, require_api_key, say
from .documents import doi_work_key, sanitize_db_text
from .scenario_store import CORPUS_KEPT, _get_user_scenario_or_404, corpus_change, in_gate_sql, mark_corpus_change

_DDL = (
    """CREATE TABLE IF NOT EXISTS search_run_log (
           id          TEXT        NOT NULL,
           scenario_id TEXT        NOT NULL,
           ran_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
           kind        VARCHAR(16) NOT NULL,
           launched_by TEXT,
           strategy    JSONB,
           filters     JSONB,
           sources     JSONB,
           figures     JSONB,
           PRIMARY KEY (scenario_id, id)
       )""",
    """CREATE TABLE IF NOT EXISTS scenario_dedup_log (
           scenario_id TEXT        NOT NULL,
           removed_id  BIGINT      NOT NULL,
           kept_id     BIGINT      NOT NULL,
           rule        VARCHAR(16) NOT NULL,
           removed_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
           undone_at   TIMESTAMPTZ,
           undone_by   TEXT,
           PRIMARY KEY (scenario_id, removed_id)
       )""",
    """CREATE TABLE IF NOT EXISTS scenario_import (
           id          TEXT        NOT NULL,
           scenario_id TEXT        NOT NULL,
           filename    TEXT,
           origin      VARCHAR(16),
           name        TEXT,
           platform    TEXT,
           searched_on DATE,
           strategy    TEXT,
           records     INTEGER     NOT NULL DEFAULT 0,
           added       INTEGER     NOT NULL DEFAULT 0,
           already     INTEGER     NOT NULL DEFAULT 0,
           failed      INTEGER     NOT NULL DEFAULT 0,
           imported_by TEXT,
           imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
           PRIMARY KEY (scenario_id, id)
       )""",
)


def _ensure_search_history() -> None:
    from .schema_boot import _exec_ddl_isolated
    _exec_ddl_isolated(list(_DDL), "_ensure_search_history")


try:
    _ensure_search_history()
except Exception as _e:  # pragma: no cover - a database that does not answer
    logger.warning(f"_ensure_search_history: {_e}")

#: Each database as a methods section names it: its name, and the interface it was searched
#: through (PRISMA-S items 1 and 2).
SOURCE_PLATFORMS: dict[str, tuple[str, str]] = {
    "pubmed": ("PubMed (MEDLINE)", "NCBI E-utilities"),
    "openalex": ("OpenAlex", "OpenAlex API"),
    "crossref": ("Crossref", "Crossref REST API"),
    "europepmc": ("Europe PMC", "Europe PMC REST API"),
    "preprints": ("Europe PMC, preprints", "Europe PMC REST API"),
    "semantic_scholar": ("Semantic Scholar", "Semantic Scholar Graph API"),
    "doaj": ("DOAJ", "DOAJ API"),
    "clinicaltrials": ("ClinicalTrials.gov", "ClinicalTrials.gov API"),
    "core": ("CORE", "CORE API"),
    "arxiv": ("arXiv", "arXiv API"),
    "openaire": ("OpenAIRE", "OpenAIRE Graph API"),
}


def _iso(v: Any) -> str | None:
    return v.isoformat() if isinstance(v, (date, datetime)) else (str(v) if v else None)


# ── The searches ─────────────────────────────────────────────────────────────

def record_search(scenario_id: str, *, kind: str, by: str | None, strategy: dict, filters: dict | None,
                  figures: dict, sent: dict[str, list], replayed_at: dict[str, float],
                  resumed: list[str], started_at: float) -> None:
    """One search in the history. Never raises: a search is not lost for its report."""
    from .search import source_record_keys
    try:
        counts = figures.get("records_by_source") or {}
        totals, reasons = figures.get("source_totals") or {}, figures.get("source_error_reasons") or {}
        sources = []
        for fetcher, outcome in sorted((figures.get("source_outcomes") or {}).items()):
            name = str(fetcher).replace("_fetch_", "", 1)
            at = replayed_at.get(name)
            total = totals.get(name)
            sources.append({
                "source": name, "outcome": str(outcome),
                "records": sum(int(counts.get(k) or 0) for k in {name, *source_record_keys(name)}),
                **({"total": int(total)} if isinstance(total, (int, float)) and not isinstance(total, bool) else {}),
                "sent": list(sent.get(name) or []),
                **({"answered_at": datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="seconds")} if at else {}),
                **({"resumed": True} if name in resumed else {}),
                **({"reason": str(reasons[name])[:200]} if reasons.get(name) else {}),
            })
        kept = {k: figures.get(k) for k in (
            "computed_at", "records_identified", "records_identified_library", "duplicates_removed",
            "removed_no_abstract", "removed_preprints", "removed_out_of_period", "removed_not_matching",
            "removed_other_reasons", "records_screened") if figures.get(k) is not None}
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO search_run_log (id, scenario_id, ran_at, kind, launched_by, strategy, filters,
                                            sources, figures)
                VALUES (:id, :s, :at, :kind, :by, CAST(:strategy AS jsonb), CAST(:filters AS jsonb),
                        CAST(:sources AS jsonb), CAST(:figures AS jsonb))
            """), {"id": uuid.uuid4().hex, "s": scenario_id, "kind": kind, "by": by,
                   "at": datetime.fromtimestamp(started_at, timezone.utc),
                   "strategy": sanitize_db_text(json.dumps(strategy, default=str)),
                   "filters": sanitize_db_text(json.dumps(filters or {}, default=str)),
                   "sources": sanitize_db_text(json.dumps(sources)), "figures": json.dumps(kept, default=str)})
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"record_search {scenario_id}: {e}")


def _searches(conn, scenario_id: str) -> list[dict[str, Any]]:
    """Every search of the review, the latest first. A search made before its text was kept is
    listed from the figures of its round, with `text_kept` false."""
    out = [{"id": r["id"], "ran_at": _iso(r["ran_at"]), "kind": r["kind"], "by": r["by"], "text_kept": True,
            "strategy": r["strategy"] or {}, "filters": r["filters"] or {}, "sources": r["sources"] or [],
            "figures": r["figures"] or {}}
           for r in conn.execute(text(f"""
               SELECT l.id, l.ran_at, l.kind, {actor_name_sql('l.launched_by')} AS by, l.strategy, l.filters,
                      l.sources, l.figures
               FROM search_run_log l WHERE l.scenario_id = :s ORDER BY l.ran_at DESC, l.id
           """), {"s": scenario_id}).mappings().all()]
    known = {str(r["figures"].get("computed_at")) for r in out}
    stored = conn.execute(text("SELECT prisma_identification FROM user_scenarios WHERE id = :s"),
                          {"s": scenario_id}).scalar()
    for r in reversed([r for r in ((stored or {}).get("rounds") or []) if isinstance(r, dict)]):
        if r.get("computed_at") and str(r["computed_at"]) not in known:
            replayed = set(r.get("replayed_sources") or [])
            out.append({"id": None, "ran_at": str(r["computed_at"]), "kind": "search", "by": None,
                        "text_kept": False, "strategy": {}, "filters": {},
                        "sources": [{"source": k, "records": int(v or 0), "sent": [],
                                     "outcome": "cached" if k in replayed else "ok"}
                                    for k, v in sorted((r.get("records_by_source") or {}).items()) if k != "db_cache"],
                        "figures": {k: r[k] for k in ("computed_at", "duplicates_removed",
                                                      "records_identified_library") if r.get(k) is not None}})
    return out


@app.get("/user-scenarios/{scenario_id}/search-history")
def get_search_history(scenario_id: str) -> dict[str, Any]:
    """The searches of the review (the latest first: date, who, strategy, filters, and for each
    database the text it received, the period, the records it returned), and the reference files
    a reviewer imported."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        return {"scenario_id": scenario_id, "searches": _searches(conn, scenario_id),
                "imports": _imports(conn, scenario_id), "duplicates": _dedup_counts(conn, scenario_id)}


# ── The records removed as duplicates ────────────────────────────────────────

def _why_same(a: dict, b: dict) -> str:
    """What makes two records one work, for the list: `doi`, `pmid`, `version` (a preprint or a
    deposit of the published article) or `title`. PURE."""
    da, db = doi_work_key(a.get("doi")), doi_work_key(b.get("doi"))
    if da and da == db:
        return "doi"
    if da and db:
        return "version"
    ea, eb = (str(x.get("external_id") or "").strip().lower().split(":")[-1] for x in (a, b))
    return "pmid" if ea and ea == eb else "title"


def distinct_pairs(conn, scenario_id: str) -> set[tuple[int, int]]:
    """The pairs a reviewer said are two articles: the de-duplication leaves them alone."""
    if not conn.execute(text("SELECT to_regclass('duplicate_pair_decision')")).scalar():
        return set()
    return {(int(a), int(b)) for a, b in conn.execute(text(
        "SELECT document_id, other_id FROM duplicate_pair_decision "
        "WHERE scenario_id = :s AND decision = 'distinct'"), {"s": scenario_id}).all()}


def log_removed_duplicates(conn, scenario_id: str, survivor: dict[int, int], records: dict[int, dict]) -> None:
    """Keep which record left for which, in the transaction that removes them."""
    if survivor:
        conn.execute(text("""
            INSERT INTO scenario_dedup_log (scenario_id, removed_id, kept_id, rule)
            VALUES (:s, :d, :k, :r)
            ON CONFLICT (scenario_id, removed_id) DO UPDATE
                SET kept_id = EXCLUDED.kept_id, rule = EXCLUDED.rule, removed_at = NOW(),
                    undone_at = NULL, undone_by = NULL
        """), [{"s": scenario_id, "d": d, "k": k, "r": _why_same(records[d], records[k])}
               for d, k in sorted(survivor.items())])


def _dedup_counts(conn, scenario_id: str) -> dict[str, int]:
    r = conn.execute(text("SELECT COUNT(*) FILTER (WHERE undone_at IS NULL) AS removed, COUNT(undone_at) AS undone "
                          "FROM scenario_dedup_log WHERE scenario_id = :s"), {"s": scenario_id}).mappings().first()
    return {"removed": int(r["removed"]), "undone": int(r["undone"])}


_DEDUP_COLUMNS = ("removed_id", "removed_title", "removed_year", "removed_doi", "removed_pmid", "removed_source",
                  "kept_id", "kept_title", "kept_year", "kept_doi", "kept_pmid", "kept_source",
                  "rule", "removed_at", "undone_at")


def _dedup_rows(conn, scenario_id: str, limit: int | None, offset: int) -> list[dict[str, Any]]:
    side = ", ".join(f"{t}.{c} AS {n}_{c}" for t, n in (("r", "removed"), ("k", "kept"))
                     for c in ("title", "year", "doi", "pmid", "source"))
    rows = conn.execute(text(f"""
        SELECT l.removed_id, l.kept_id, l.rule, l.removed_at, l.undone_at, {side}
        FROM scenario_dedup_log l
        LEFT JOIN literature_document r ON r.id = l.removed_id
        LEFT JOIN literature_document k ON k.id = l.kept_id
        WHERE l.scenario_id = :s ORDER BY l.kept_id, l.removed_id
        {"LIMIT :n OFFSET :o" if limit is not None else ""}
    """), {"s": scenario_id, **({"n": limit, "o": offset} if limit is not None else {})}).mappings().all()
    return [{**r, "removed_at": _iso(r["removed_at"]), "undone_at": _iso(r["undone_at"])} for r in rows]


@app.get("/user-scenarios/{scenario_id}/duplicates-removed")
def list_removed_duplicates(scenario_id: str, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """The records the de-duplication removed from this review, each with the record kept and
    what makes them one work. The records absorbed when they entered the library (same DOI or
    title as one it held) never were two lines: they are counted, and are not in this list."""
    _get_user_scenario_or_404(scenario_id)
    limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
    with engine.connect() as conn:
        return {"scenario_id": scenario_id, **_dedup_counts(conn, scenario_id), "limit": limit, "offset": offset,
                "pairs": _dedup_rows(conn, scenario_id, limit, offset)}


@app.get("/user-scenarios/{scenario_id}/duplicates-removed/export")
def export_removed_duplicates(scenario_id: str) -> Response:
    """The same list whole, as CSV."""
    import csv
    import io

    from .exports import _formula_safe
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        rows = _dedup_rows(conn, scenario_id, None, 0)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(_DEDUP_COLUMNS)
    w.writerows([_formula_safe(r[c]) for c in _DEDUP_COLUMNS] for r in rows)
    return Response(content="\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="duplicates_{scenario_id}.csv"'})


@app.post("/user-scenarios/{scenario_id}/duplicates-removed/{document_id}/undo")
def undo_removed_duplicate(scenario_id: str, document_id: int, request: Request = None,
                           _: None = Depends(require_api_key)) -> dict[str, Any]:
    """This record is not a duplicate: back in the review, to screen, and the pair is recorded
    as two articles, so that no later search joins them again. The decision the record held when
    it left went to the record kept, and stays there."""
    _get_user_scenario_or_404(scenario_id)
    by = actor_of(request)
    with engine.begin() as conn:
        row = conn.execute(text("SELECT kept_id, undone_at FROM scenario_dedup_log "
                                "WHERE scenario_id = :s AND removed_id = :d FOR UPDATE"),
                           {"s": scenario_id, "d": document_id}).mappings().first()
        exists = row and conn.execute(text("SELECT 1 FROM literature_document WHERE id = :d"),
                                      {"d": document_id}).scalar()
        if not exists:
            raise HTTPException(status_code=404, detail=say("This record was not removed as a duplicate here.",
                                                            "Cet article n'a pas été retiré ici comme doublon."))
        if row["undone_at"] is None:
            a, b = sorted((int(document_id), int(row["kept_id"])))
            link = conn.execute(text(f"""
                INSERT INTO article_scenarios AS ars (document_id, scenario_id, similarity_score)
                VALUES (:d, :s, NULL) ON CONFLICT (document_id, scenario_id) DO NOTHING
                RETURNING ars.document_id, {in_gate_sql('ars')} AS inside
            """), {"d": document_id, "s": scenario_id}).first()
            conn.execute(text("""
                INSERT INTO duplicate_pair_decision (scenario_id, document_id, other_id, decision, decided_by, decided_at)
                VALUES (:s, :a, :b, 'distinct', :by, NOW())
                ON CONFLICT (scenario_id, document_id, other_id) DO UPDATE
                    SET decision = 'distinct', kept_id = NULL, decided_by = EXCLUDED.decided_by, decided_at = NOW()
            """), {"s": scenario_id, "a": a, "b": b, "by": by})
            conn.execute(text("UPDATE scenario_dedup_log SET undone_at = NOW(), undone_by = :by "
                              "WHERE scenario_id = :s AND removed_id = :d"),
                         {"s": scenario_id, "d": document_id, "by": by})
            change = corpus_change(link is not None and link[1])
            if change != CORPUS_KEPT:
                mark_corpus_change(conn, scenario_id, change)
    try:
        from .relevance import score_new_links              # lazy: a later module
        score_new_links(scenario_id)
    except Exception as e:                                   # noqa: BLE001 - scored at the next pass
        logger.warning(f"undo_removed_duplicate {scenario_id}: {e}")
    return {"scenario_id": scenario_id, "document_id": document_id, "undone": True}


# ── The imported files ───────────────────────────────────────────────────────
#: Where an imported file comes from, for the PRISMA diagram: a database searched elsewhere
#: (Embase, Scopus...), or another method (reference lists, experts, grey literature).
IMPORT_ORIGINS = ("database", "other")


class ImportSourceIn(BaseModel):
    """Where a file comes from. `origin` null takes the declaration back."""
    origin: str | None = None
    name: str | None = Field(default=None, max_length=200)
    platform: str | None = Field(default=None, max_length=200)
    searched_on: date | None = None
    strategy: str | None = Field(default=None, max_length=50_000)


def checked_import_source(src: ImportSourceIn) -> dict[str, Any]:
    """The declaration as it is stored, or 422: a database has a name, a search is not in the
    future."""
    clean = {k: (sanitize_db_text(v).strip() or None) if isinstance(v, str) else v for k, v in src.model_dump().items()}
    if clean["origin"] is None:
        return dict.fromkeys(clean)
    if clean["origin"] not in IMPORT_ORIGINS:
        raise HTTPException(status_code=422, detail=f"origin must be one of {', '.join(IMPORT_ORIGINS)}")
    if not clean["name"]:
        raise HTTPException(status_code=422, detail=say("Name the database or the source of the file.",
                                                        "Nommez la base ou la provenance du fichier."))
    if clean["searched_on"] and clean["searched_on"] > datetime.now(timezone.utc).date():
        raise HTTPException(status_code=422, detail=say("The date of the search is in the future.",
                                                        "La date de la recherche est dans le futur."))
    return clean


def record_import(scenario_id: str, filename: str, source: dict[str, Any] | None, done: list[dict],
                  by: str | None) -> str | None:
    """One imported file in the history, its new links tied to it. Never raises: the records
    are in. Returns its id."""
    new = [int(d["id"]) for d in done if d.get("status") == "added"]
    p = {"id": uuid.uuid4().hex, "s": scenario_id, "f": filename[:200], "n": len(done), "added": len(new),
         "already": sum(1 for d in done if d.get("status") == "already_in_corpus"),
         "failed": sum(1 for d in done if d.get("status") == "failed"), "by": by,
         **{k: (source or {}).get(k) for k in ("origin", "name", "platform", "searched_on", "strategy")}}
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO scenario_import (id, scenario_id, filename, origin, name, platform, searched_on, strategy,
                                             records, added, already, failed, imported_by)
                VALUES (:id, :s, :f, :origin, :name, :platform, :searched_on, :strategy, :n, :added, :already,
                        :failed, :by)
            """), p)
            conn.execute(text("UPDATE scenario_additions SET import_id = :id WHERE scenario_id = :s "
                              "AND document_id = ANY(CAST(:ids AS bigint[]))"), {"id": p["id"], "s": scenario_id, "ids": new})
        return p["id"]
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"record_import {scenario_id}: {e}")
        return None


def _imports(conn, scenario_id: str) -> list[dict[str, Any]]:
    return [{**r, "searched_on": _iso(r["searched_on"]), "imported_at": _iso(r["imported_at"])}
            for r in conn.execute(text(f"""
                SELECT i.id, i.filename, i.origin, i.name, i.platform, i.searched_on, i.strategy, i.records, i.added,
                       i.already, i.failed, i.imported_at, {actor_name_sql('i.imported_by')} AS by
                FROM scenario_import i WHERE i.scenario_id = :s ORDER BY i.imported_at DESC, i.id
            """), {"s": scenario_id}).mappings().all()]


@app.patch("/user-scenarios/{scenario_id}/imports/{import_id}")
def declare_import(scenario_id: str, import_id: str, payload: ImportSourceIn,
                   _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Say, or correct, where an imported file comes from."""
    _get_user_scenario_or_404(scenario_id)
    p = checked_import_source(payload)
    with engine.begin() as conn:
        n = conn.execute(text("""
            UPDATE scenario_import SET origin = :origin, name = :name, platform = :platform,
                   searched_on = :searched_on, strategy = :strategy WHERE scenario_id = :s AND id = :id
        """), {**p, "s": scenario_id, "id": import_id}).rowcount
        if not n:
            raise HTTPException(status_code=404, detail=say("Unknown import", "Import inconnu"))
        return {"scenario_id": scenario_id, "imports": _imports(conn, scenario_id)}


def with_reported_sources(scenario_id: str, ident: dict[str, Any], confirmed_duplicates: int) -> dict[str, Any]:
    """The identification of the PRISMA answer with what the search did not count:

    - the records of the declared imports: identified, the ones already in the review as
      duplicates, and the others no longer "added by hand";
    - the duplicates a reviewer confirmed (`confirmed_duplicates`), removed as duplicates and not
      excluded at screening;
    - the duplicates a reviewer put back since the search.

    identified - duplicates - removals + kept + added - removed after = screened holds after as
    before. An import made before the last search whose record that search also returned is a
    duplicate of it. On a failure, the answer as it was."""
    out = dict(ident)
    unique_before = int(out.get("total_records") or 0) - int(out.get("duplicates_removed") or 0)
    searched = out.get("figures_from") == "search_run"
    try:
        with engine.connect() as conn:
            since = "CAST(:at AS timestamptz)"
            p = {"s": scenario_id, "at": out.get("computed_at") if searched else None}
            rows = conn.execute(text(f"""
                SELECT i.origin, i.name, SUM(i.records - i.failed) AS records,
                       SUM(COALESCE(x.before, 0)) AS before, SUM(COALESCE(x.after, 0)) AS after
                FROM scenario_import i
                LEFT JOIN (SELECT sa.import_id,
                                  COUNT(*) FILTER (WHERE sa.added_at <= {since}) AS before,
                                  COUNT(*) FILTER (WHERE (sa.added_at <= {since}) IS NOT TRUE) AS after
                           FROM scenario_additions sa
                           JOIN article_scenarios ars ON ars.scenario_id = sa.scenario_id AND ars.document_id = sa.document_id
                           WHERE sa.scenario_id = :s AND sa.import_id IS NOT NULL GROUP BY 1) x ON x.import_id = i.id
                WHERE i.scenario_id = :s AND i.origin IS NOT NULL
                GROUP BY 1, 2 ORDER BY 1, 3 DESC, 2
            """), p).mappings().all()
            undone = int(conn.execute(text(
                f"SELECT COUNT(*) FROM scenario_dedup_log WHERE scenario_id = :s AND undone_at > {since}"
                f" AND removed_at <= {since}"), p).scalar() or 0) if searched else 0
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"with_reported_sources {scenario_id}: {e}")
        return out
    imported = sum(int(r["records"] or 0) for r in rows)
    kept = min(int(out.get("kept_added_links") or 0), sum(int(r["before"]) for r in rows))
    after = sum(int(r["after"]) for r in rows)
    if searched:
        if out.get("kept_added_links") is not None:
            out["kept_added_links"] = int(out["kept_added_links"]) - kept
        net = int(out.get("added_after_search") or 0) - int(out.get("removed_after_search") or 0) - after - undone
        out["added_after_search"], out["removed_after_search"] = max(0, net), max(0, -net)
    out["total_records"] = int(out.get("total_records") or 0) + (imported if searched else imported - after)
    out["duplicates_removed"] = (int(out.get("duplicates_removed") or 0) + imported - kept - after
                                 - undone + confirmed_duplicates)
    if out.get("unique_records") is not None:              # identified - duplicates, still
        out["unique_records"] = max(0, int(out["unique_records"]) + out["total_records"]
                                    - out["duplicates_removed"] - unique_before)
    if imported:
        out["imported_records"] = imported
        out["imported_by_source"] = [{"origin": r["origin"], "name": r["name"], "records": int(r["records"] or 0)}
                                     for r in rows]
    if confirmed_duplicates:
        out["duplicates_confirmed_by_reviewer"] = confirmed_duplicates
    return out


# ── The appendix ─────────────────────────────────────────────────────────────
_TEXT: dict[str, dict[str, Any]] = {
    "en": {
        "title": "Search report (PRISMA-S)", "generated": "Written on {date} UTC from the searches LiteRev recorded.",
        "sources": "Sources of information", "database": "Database", "platform": "Searched through",
        "last": "Last searched", "records": "Records", "found": "Found by the database",
        "strategies": "Full search strategies", "search_of": "Search of {date}", "weekly_of": "Weekly search of {date}",
        "library_of": "Search of the local library of {date}",
        "by": "Run by {name}.", "master": "the master key",
        "question": "Question: {q}", "general": "General strategy", "pubmed": "PubMed variant",
        "period": "Publication years: {p}.", "no_period": "No limit on the publication year.",
        "no_preprints": "Preprints excluded.", "languages": "Languages: {v}.",
        "pubmed_reviewer": "PubMed variant written by a reviewer.",
        "edited": "Strategy edited by a reviewer on {date}.",
        "sent": "Text received by {name}", "searched_in": "Searched in: {v}.", "limits": "Limits sent: {v}.",
        "part": "Query {i} of {n}", "resumed": "Continued from where the previous search had stopped.",
        "replayed": "Answer of {date}, used again.", "no_text": "The text sent was not kept.",
        "no_text_round": "This search was made before LiteRev kept the text sent to each database: only its figures are known.",
        "weekly": "Weekly searches of the living review", "weekly_t": "{n} weekly searches, from {a} to {b}, with the strategy of the last one below.",
        "imports": "Searches made outside LiteRev and other methods", "file": "File", "origin": "Kind",
        "o_database": "database", "o_other": "other method", "o_none": "not declared", "name": "Source",
        "date": "Date of the search", "added": "New in the review", "strategy_of": "Strategy of {name}",
        "dedup": "Management of records",
        "dedup_t": "Records from every source were de-duplicated by LiteRev on the DOI, the PubMed identifier and the "
                   "normalised title, a preprint joining its published version. Duplicates removed: {dup}. "
                   "Records removed line by line, each with the record kept, are listed in LiteRev: {n}. "
                   "Pairs a reviewer separated again: {u}.",
        "peer": "Peer review of the strategy",
        "peer_t": "LiteRev holds no record of a peer review of the strategy (PRESS): state it here if one was done.",
        "outcome": {"ok": "answered", "empty": "answered, no record", "cached": "answer used again",
                    "skipped": "not queried (no access key)", "error": "failed", "cut_by_budget": "stopped before the end"},
        "status": "Outcome", "none": "No search was recorded for this review.",
    },
    "fr": {
        "title": "Rapport de recherche (PRISMA-S)", "generated": "Écrit le {date} UTC d'après les recherches enregistrées par LiteRev.",
        "sources": "Sources d'information", "database": "Base", "platform": "Interrogée par",
        "last": "Dernière recherche", "records": "Enregistrements", "found": "Trouvés par la base",
        "strategies": "Stratégies de recherche complètes", "search_of": "Recherche du {date}",
        "weekly_of": "Recherche hebdomadaire du {date}", "library_of": "Recherche dans la bibliothèque locale du {date}",
        "by": "Lancée par {name}.", "master": "la clé maîtresse",
        "question": "Question : {q}", "general": "Stratégie générale", "pubmed": "Variante PubMed",
        "period": "Années de publication : {p}.", "no_period": "Aucune limite d'année de publication.",
        "no_preprints": "Préprints exclus.", "languages": "Langues : {v}.",
        "pubmed_reviewer": "Variante PubMed écrite par un relecteur.",
        "edited": "Stratégie modifiée par un relecteur le {date}.",
        "sent": "Texte reçu par {name}", "searched_in": "Cherché dans : {v}.", "limits": "Limites envoyées : {v}.",
        "part": "Requête {i} sur {n}", "resumed": "Reprise là où la recherche précédente s'était arrêtée.",
        "replayed": "Réponse du {date}, réutilisée.", "no_text": "Le texte envoyé n'a pas été gardé.",
        "no_text_round": "Cette recherche date d'avant que LiteRev garde le texte envoyé à chaque base : seuls ses chiffres sont connus.",
        "weekly": "Recherches hebdomadaires de la revue vivante", "weekly_t": "{n} recherches hebdomadaires, du {a} au {b}, avec la stratégie de la dernière ci-dessous.",
        "imports": "Recherches faites hors de LiteRev et autres méthodes", "file": "Fichier", "origin": "Nature",
        "o_database": "base", "o_other": "autre méthode", "o_none": "non déclarée", "name": "Source",
        "date": "Date de la recherche", "added": "Nouveaux dans la revue", "strategy_of": "Stratégie de {name}",
        "dedup": "Gestion des enregistrements",
        "dedup_t": "Les enregistrements de toutes les sources ont été dédoublonnés par LiteRev sur le DOI, l'identifiant "
                   "PubMed et le titre normalisé, un préprint rejoignant sa version publiée. Doublons retirés : {dup}. "
                   "Enregistrements retirés ligne par ligne, listés dans LiteRev avec celui qui a été gardé : {n}. "
                   "Paires séparées de nouveau par un relecteur : {u}.",
        "peer": "Relecture de la stratégie par un pair",
        "peer_t": "LiteRev n'a pas trace d'une relecture de la stratégie par un pair (PRESS) : indiquez-la ici si elle a eu lieu.",
        "outcome": {"ok": "a répondu", "empty": "a répondu, rien trouvé", "cached": "réponse réutilisée",
                    "skipped": "non interrogée (sans clé d'accès)", "error": "en échec", "cut_by_budget": "arrêtée avant la fin"},
        "status": "Issue", "none": "Aucune recherche enregistrée pour cette revue.",
    },
}


def search_report(scenario_id: str, lang: str) -> dict[str, Any]:
    """The appendix as the blocks `report_to_docx` and `report_to_markdown` write: the sources,
    each search with the text each database received, the imports, the de-duplication."""
    from .review import _period_text, get_user_scenario_prisma                      # lazy: later modules
    from .sources import pubmed_year_bounds
    T = _TEXT["fr" if lang == "fr" else "en"]
    sc = _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        searches, imports, dedup = _searches(conn, scenario_id), _imports(conn, scenario_id), _dedup_counts(conn, scenario_id)
    day = lambda v: str(v or "")[:10] or "-"
    name_of = lambda k: SOURCE_PLATFORMS.get(k, (k, "-"))[0]
    blocks: list[tuple] = []
    if not searches:
        blocks.append(("p", T["none"]))
    # One line per database: the last search that got its answer, whatever ran since.
    last: dict[str, tuple[dict, dict]] = {}
    for run in searches:
        for s in run["sources"]:
            if s["source"] not in last or (last[s["source"]][1]["outcome"] in ("error", "skipped")
                                           and s["outcome"] not in ("error", "skipped")):
                last[s["source"]] = (run, s)
    if last:
        blocks += [("h2", T["sources"]),
                   ("table", [T["database"], T["platform"], T["last"], T["found"], T["records"], T["status"]],
                    [[name_of(k), SOURCE_PLATFORMS.get(k, ("", "-"))[1], day(s.get("answered_at") or run["ran_at"]),
                      str(s.get("total", "-")), str(s["records"]), T["outcome"].get(s["outcome"], s["outcome"])]
                     for k, (run, s) in sorted(last.items(), key=lambda kv: name_of(kv[0]))])]
    weekly = [r for r in searches if r["kind"] == "weekly"]
    shown = [r for r in searches if r["kind"] != "weekly"] + weekly[:1]
    if weekly:
        blocks += [("h2", T["weekly"]), ("p", T["weekly_t"].format(n=len(weekly), a=day(weekly[-1]["ran_at"]),
                                                                    b=day(weekly[0]["ran_at"])))]
    if shown:
        blocks.append(("h2", T["strategies"]))
    for run in shown:
        blocks.append(("h2", T[{"weekly": "weekly_of", "library": "library_of"}.get(run["kind"], "search_of")]
                       .format(date=day(run["ran_at"]))))
        if not run["text_kept"]:
            blocks += [("p", T["no_text_round"]),
                       ("table", [T["database"], T["records"]], [[name_of(s["source"]), str(s["records"])] for s in run["sources"]])]
            continue
        st, (lo, hi) = run["strategy"], pubmed_year_bounds(run["filters"])
        period = {"year_min": lo, "year_max": hi} if lo or hi else None
        blocks.append(("p", " ".join(x for x in (
            T["by"].format(name=T["master"] if run["by"] == "master" else run["by"]) if run["by"] else "",
            T["period"].format(p=_period_text(period)) if period else T["no_period"],
            T["no_preprints"] if run["filters"].get("exclude_preprints") else "",
            T["edited"].format(date=day(st["edited_at"])) if st.get("edited_at") else "",
            T["pubmed_reviewer"] if st.get("pubmed_by") == "reviewer" else "") if x)))
        if st.get("question"):
            blocks.append(("p", T["question"].format(q=st["question"])))
        if st.get("general"):
            blocks.append(("p", f"{T['general']}: {st['general']}"))
        if st.get("pubmed") and st["pubmed"] != st.get("general"):
            blocks.append(("p", f"{T['pubmed']}: {st['pubmed']}"))
        for s in run["sources"]:
            if s["outcome"] == "skipped":
                continue
            notes = [T["outcome"].get(s["outcome"], s["outcome"]), f"{T['records'].lower()}: {s['records']}"]
            blocks.append(("p", f"{T['sent'].format(name=name_of(s['source']))} ({', '.join(notes)})."
                           + (" " + T["replayed"].format(date=day(s["answered_at"])) if s.get("answered_at") else "")
                           + (" " + T["resumed"] if s.get("resumed") else "")))
            sent = s.get("sent") or []
            blocks.append(("bullets", [
                (f"{T['part'].format(i=i, n=len(sent))}: " if len(sent) > 1 else "") + q["q"]
                + (f" [{T['searched_in'].format(v=q['in'])}]" if q.get("in") else "")
                + (f" [{T['limits'].format(v=q['limits'])}]" if q.get("limits") else "")
                for i, q in enumerate(sent, 1)] or [T["no_text"]]))
    if imports:
        blocks += [("h2", T["imports"]),
                   ("table", [T["name"], T["origin"], T["platform"], T["date"], T["file"], T["records"], T["added"]],
                    [[i["name"] or "-", T[f"o_{i['origin'] or 'none'}"], i["platform"] or "-", day(i["searched_on"]),
                      i["filename"] or "-", str(i["records"]), str(i["added"])] for i in imports])]
        blocks += [("p", f"{T['strategy_of'].format(name=i['name'])}: {i['strategy']}") for i in imports if i["strategy"]]
    dup = get_user_scenario_prisma(scenario_id, None)["identification"].get("duplicates_removed") or 0
    blocks += [("h2", T["dedup"]), ("p", T["dedup_t"].format(dup=dup, n=dedup["removed"], u=dedup["undone"])),
               ("h2", T["peer"]), ("p", T["peer_t"])]
    return {"title": T["title"], "subtitle": sc.get("name") or scenario_id,
            "meta": T["generated"].format(date=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")), "blocks": blocks}


@app.get("/user-scenarios/{scenario_id}/search-history/export")
def export_search_history(scenario_id: str, format: str = Query("docx"), lang: str = Query("en")) -> Response:
    """The search report as a PRISMA-S appendix: `docx` (Word) or `md`. `lang`: en or fr."""
    from .extraction_report import report_to_docx, report_to_markdown                # lazy: a later module
    fmt = (format or "docx").lower()
    if fmt not in ("docx", "md"):
        raise HTTPException(status_code=422, detail="format must be docx or md")
    doc = search_report(scenario_id, "fr" if str(lang or "").lower().startswith("fr") else "en")
    data = report_to_docx(doc) if fmt == "docx" else report_to_markdown(doc).encode("utf-8")
    media = ("application/vnd.openxmlformats-officedocument.wordprocessingml.document" if fmt == "docx"
             else "text/markdown; charset=utf-8")
    return Response(content=data, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="search_report_{scenario_id}.{fmt}"'})
