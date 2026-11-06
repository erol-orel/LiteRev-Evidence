"""The concepts of every article as a table: one row per (article, concept).

The concept map counted the concepts of a scenario in Python, reading every relevant row,
its PICO and its metadata, at each computation (api/knowledge_graph.py). A filter of the
Corpus tab by concept, its counts, and the gap map to come, need the same answer in SQL,
over every relevant paper, always fresh: `document_concepts` holds, for each article, the
concepts `knowledge_graph._article_concepts` reads in it (the AI annotation `concepts_json`,
the structured fields, the author keywords), with the key the map, the export and the
narrowing by concepts use (`concept_index_key`). Concepts are per ARTICLE, not per scenario:
an annotation is reused by every scenario that holds the article, and so is its row here.

What keeps the table right, whoever writes an article
-------------------------------------------------------
The writers of the columns the reading reads are many (the concept annotation, the PICO and
metadata extraction, the ingestion, the merges, scripts). None of them calls this module.
The database marks the article instead: three triggers on `literature_document`
(`schema_boot.document_concepts_ddl`) keep one row per article in `document_concepts_state`:
inserted stale with the article, marked stale by an update that changes one of
`CONCEPT_SOURCE_COLUMNS`, removed (with the article's concepts) by its delete. Reading an
article again is then the only job of this module, `index_concepts`, in batches:

- it claims stale state rows `FOR UPDATE SKIP LOCKED`, so two passes never index the same
  article and a pass never waits for a writer; a writer that changes the article meanwhile
  waits for the claim in its trigger, then marks the article stale again after the pass has
  written: nothing it wrote is lost;
- it reads the articles, replaces their rows, and marks them indexed by
  CONCEPT_TABLE_VERSION, in the same transaction.

Three callers:

- the background worker (`concept_index_step`, every 30 s cycle, free: no model), which
  reads the stale articles, newest first;
- once per version of the reading, the walk of the library (`walk_library`), which gives the
  articles stored before the table their state row, and marks stale those read by an older
  version: the one-time backfill, done in batches by the worker, never at startup;
- every read of the table for a scenario (`ensure_scenario_concepts`): before it counts or
  filters, the scenario's relevant articles still stale are indexed there and then, all of
  them, and its other articles up to READ_OTHERS_MAX; the answer says how many of its other
  articles wait for the worker (`pending`). No relevant article is therefore ever missing
  from what a read counts, even before the worker has reached it.

A read that brings this index up to date writes, as the concept map's read writes its cache:
it changes nothing a person decided and spends nothing.
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import HTTPException, Query
from sqlalchemy import text

from .core import app, engine, logger
from .knowledge_graph import CONCEPT_TYPES, _article_concepts_sourced, concept_index_key, parse_concept_refs
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404, not_duplicate_sql,
                             relevant_gate_sql)

#: The version of the reading the rows were made with. Raise it when `_article_concepts` or
#: `_concept_key` changes what they return: the walk then marks every article stale once,
#: and the worker reads them all again.
CONCEPT_TABLE_VERSION = 1
#: The name the walk of this version is recorded under, in `schema_migration`.
CONCEPT_TABLE_MIGRATION = f"document_concepts_v{CONCEPT_TABLE_VERSION}"
#: Articles per indexing transaction, and ids per transaction of the walk.
INDEX_BATCH = 500
WALK_BATCH = 5000
#: Seconds of each worker cycle the table may take (half of them at most for the walk).
WORKER_BUDGET_S = 8.0
#: Beyond the relevant ones (all of them, always), the stale articles of a scenario a read
#: indexes itself; the rest is the worker's, and the read says how many wait.
READ_OUTSIDE_RELEVANT_MAX = 5000
#: How long a statement of this module waits for a lock before it gives up and lets the
#: writer pass: the next cycle or read takes the batch again.
LOCK_TIMEOUT = "200ms"
#: The concepts a list answers at most, and the concepts a filter takes at most.
CONCEPTS_LIST_MAX = 500
CONCEPT_FILTER_MAX = 20
CONCEPT_MODES = ("any", "all")
#: The three triggers that keep `document_concepts_state` (schema_boot.document_concepts_ddl).
STATE_TRIGGERS = ("trg_concepts_doc_ins", "trg_concepts_doc_upd", "trg_concepts_doc_del")

_DOC_COLUMNS = "id, is_duplicate, concepts_json, pico_json, metadata_json, keywords, country, study_design"


# ── Pure ─────────────────────────────────────────────────────────────────────
def concept_rows_of(row: dict) -> list[tuple[str, str, str, str, str]]:
    """The rows of one article: (type, key, label_en, label_fr, source), exactly the
    concepts `_article_concepts` reads in it, and none for a duplicate (no reading of the
    application counts one). Pure."""
    if row.get("is_duplicate") is True:
        return []
    return [(t, k, str(lab.get("en") or ""), str(lab.get("fr") or ""), src)
            for t, k, lab, src in _article_concepts_sourced(row)]


def parse_concept_param(value: str | list[str] | None) -> list[tuple[str, str]]:
    """`type:label` items, separated by `|` in a query string or given as a list, as
    (type, label): 400 for an item that is not `type:label`, 422 for an unknown type or more
    than CONCEPT_FILTER_MAX concepts. The label is the map's canonical English label or any
    spelling that reduces to its key; a place is its ISO2 code."""
    parts = value.split("|") if isinstance(value, str) else list(value or [])
    try:
        refs = parse_concept_refs([str(p) for p in parts])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    unknown = sorted({t for t, _lab in refs if t not in CONCEPT_TYPES})
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown concept type(s): {', '.join(unknown)}; "
                                                    f"one of {', '.join(CONCEPT_TYPES)}.")
    if len(refs) > CONCEPT_FILTER_MAX:
        raise HTTPException(status_code=422, detail=f"At most {CONCEPT_FILTER_MAX} concepts in one filter.")
    return refs


def check_concept_mode(mode: str | None) -> str:
    """`any` (the papers carrying at least one of the concepts) or `all` (every one); 422
    otherwise."""
    mode = mode if isinstance(mode, str) and mode else "any"
    if mode not in CONCEPT_MODES:
        raise HTTPException(status_code=422, detail="concept_mode must be 'any' or 'all'.")
    return mode


def concept_filter_sql(refs: list[tuple[str, str]], mode: str = "any", doc: str = "d",
                       prefix: str = "cf") -> tuple[str, dict[str, Any]]:
    """(condition on `doc`.id, its bound parameters): the articles carrying at least one of
    the concepts (`any`) or every one of them (`all`), read in `document_concepts` with the
    key of `concept_index_key`. ("", {}) without a concept. Pure.

    The ids are found through the (type, concept_key) index, then joined: a few thousand
    probes, never one per row of the corpus."""
    keys = sorted({concept_index_key(t, lab) for t, lab in refs})
    if not keys:
        return "", {}
    params: dict[str, Any] = {}
    pairs = []
    for i, (t, k) in enumerate(keys):
        params[f"{prefix}_t{i}"], params[f"{prefix}_k{i}"] = t, k
        pairs.append(f"(:{prefix}_t{i}, :{prefix}_k{i})")
    inner = (f"SELECT {prefix}_dc.document_id FROM document_concepts {prefix}_dc"
             f" WHERE ({prefix}_dc.type, {prefix}_dc.concept_key) IN ({', '.join(pairs)})")
    if mode == "all" and len(keys) > 1:
        inner += f" GROUP BY {prefix}_dc.document_id HAVING COUNT(*) = {len(keys)}"
    return f"{doc}.id IN ({inner})", params


def concepts_phrase(refs: list[tuple[str, str]], mode: str = "any") -> str:
    """The concepts of a filter in a sentence, as PRISMA records a reason: `malaria
    (pathogen) or Aedes aegypti (vector)`. Pure."""
    joined = (" and " if mode == "all" else " or ").join(f"{lab} ({t})" for t, lab in refs)
    return joined


# ── Indexing ─────────────────────────────────────────────────────────────────
def _index_claimed(conn, ids: list[int]) -> dict[str, int]:
    """Read the claimed articles and replace their rows, in the caller's transaction: their
    concepts written, their state marked indexed by this version; the state of an article
    that no longer exists is removed."""
    rows = conn.execute(text(f"SELECT {_DOC_COLUMNS} FROM literature_document"
                             f" WHERE id = ANY(CAST(:ids AS bigint[]))"), {"ids": ids}).mappings().all()
    found = [int(r["id"]) for r in rows]
    gone = sorted(set(ids) - set(found))
    cols: tuple[list, ...] = ([], [], [], [], [], [])
    for r in rows:
        for values in concept_rows_of(dict(r)):
            for col, v in zip(cols, (int(r["id"]), *values), strict=True):
                col.append(v)
    conn.execute(text("DELETE FROM document_concepts WHERE document_id = ANY(CAST(:ids AS bigint[]))"),
                 {"ids": ids})
    if cols[0]:
        conn.execute(text("""
            INSERT INTO document_concepts (document_id, type, concept_key, label_en, label_fr, source)
            SELECT * FROM unnest(CAST(:d AS bigint[]), CAST(:t AS text[]), CAST(:k AS text[]),
                                 CAST(:en AS text[]), CAST(:fr AS text[]), CAST(:src AS text[]))
        """), dict(zip(("d", "t", "k", "en", "fr", "src"), cols, strict=True)))
    if found:
        conn.execute(text("UPDATE document_concepts_state SET stale = FALSE, version = :v, indexed_at = now()"
                          " WHERE document_id = ANY(CAST(:ids AS bigint[]))"),
                     {"ids": found, "v": CONCEPT_TABLE_VERSION})
    if gone:
        conn.execute(text("DELETE FROM document_concepts_state WHERE document_id = ANY(CAST(:ids AS bigint[]))"),
                     {"ids": gone})
    return {"indexed": len(found), "rows": len(cols[0]), "gone": len(gone)}


def index_concepts(ids: list[int] | None = None, limit: int = INDEX_BATCH) -> dict[str, int]:
    """One batch in one transaction: claim up to `limit` articles to read again, newest
    first (or those of `ids` that need it: stale, or read by an older version), skipping
    those another pass or a writer holds, and index them (`_index_claimed`). Returns
    {"claimed", "indexed", "rows", "gone"}."""
    out = {"claimed": 0, "indexed": 0, "rows": 0, "gone": 0}
    with engine.begin() as conn:
        conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        if ids is None:
            claimed = conn.execute(text(
                "SELECT document_id FROM document_concepts_state WHERE stale"
                " ORDER BY document_id DESC LIMIT :n FOR UPDATE SKIP LOCKED"), {"n": int(limit)}).scalars().all()
        else:
            claimed = conn.execute(text(
                "SELECT document_id FROM document_concepts_state"
                " WHERE document_id = ANY(CAST(:ids AS bigint[]))"
                " AND (stale OR version IS DISTINCT FROM :v)"
                " ORDER BY document_id LIMIT :n FOR UPDATE SKIP LOCKED"),
                {"ids": [int(i) for i in ids], "v": CONCEPT_TABLE_VERSION, "n": int(limit)}).scalars().all()
        claimed = [int(i) for i in claimed]
        if claimed:
            out.update(_index_claimed(conn, claimed))
    out["claimed"] = len(claimed)
    return out


def mark_stale(ids: list[int]) -> int:
    """Give these articles a state row when they have none, and mark stale those read by
    an older version of the reading. Never waits more than LOCK_TIMEOUT (it raises then,
    and nothing is written). Returns the rows inserted or marked."""
    if not ids:
        return 0
    with engine.begin() as conn:
        conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        return int(conn.execute(text("""
            INSERT INTO document_concepts_state (document_id)
            SELECT x FROM unnest(CAST(:ids AS bigint[])) AS x ORDER BY x
            ON CONFLICT (document_id) DO UPDATE SET stale = TRUE
                WHERE document_concepts_state.version IS DISTINCT FROM :v
                  AND NOT document_concepts_state.stale
        """), {"ids": sorted({int(i) for i in ids}), "v": CONCEPT_TABLE_VERSION}).rowcount or 0)


# ── The walk of the library, once per version ───────────────────────────────
#: Where this process's walk stands, and whether this version's walk is recorded as done.
_WALK: dict[str, Any] = {"done": False, "after": 0}


def _triggers_present(conn) -> bool:
    return int(conn.execute(text(
        "SELECT COUNT(*) FROM pg_trigger WHERE tgrelid = to_regclass('literature_document')"
        " AND tgname = ANY(CAST(:names AS text[]))"), {"names": list(STATE_TRIGGERS)}).scalar() or 0) \
        == len(STATE_TRIGGERS)


def walk_done() -> bool:
    """Has every article of the library had its state row, read by this version? True once
    the walk is recorded (`schema_migration`), kept in memory from then on."""
    if _WALK["done"]:
        return True
    try:
        with engine.connect() as conn:
            if conn.execute(text("SELECT to_regclass('public.schema_migration')")).scalar() and conn.execute(
                    text("SELECT 1 FROM schema_migration WHERE name = :n"), {"n": CONCEPT_TABLE_MIGRATION}).first():
                _WALK["done"] = True
    except Exception as e:                                   # noqa: BLE001 - read as not done
        logger.warning(f"concept table: walk state unreadable ({e})")
    return _WALK["done"]


def walk_library(budget_s: float, batch: int = WALK_BATCH) -> dict[str, Any]:
    """The one-time backfill: walk `literature_document` by id, `batch` ids per
    transaction, for at most `budget_s` seconds, giving each article its state row (stale)
    and marking stale those read by an older version (`mark_stale`). The worker indexes them
    afterwards. At the end of the library the walk is recorded, but only where the triggers
    exist: without them, a new article would get no state row, and the reads would rely on a
    walk that no longer covers it. A batch that meets a lock is taken again next time."""
    out: dict[str, Any] = {"walked": 0, "marked": 0, "done": walk_done()}
    if out["done"]:
        return out
    t0 = time.monotonic()
    while time.monotonic() - t0 < budget_s:
        with engine.connect() as conn:
            ids = [int(r[0]) for r in conn.execute(text(
                "SELECT id FROM literature_document WHERE id > :after ORDER BY id LIMIT :n"),
                {"after": int(_WALK["after"]), "n": max(1, int(batch))})]
            ready = _triggers_present(conn) if not ids else False
        if not ids:
            if ready:
                from .schema_boot import _ensure_migration_ledger  # lazy, as the worker reads it
                _ensure_migration_ledger()
                with engine.begin() as conn:
                    conn.execute(text("INSERT INTO schema_migration (name, detail) VALUES (:n, :d)"
                                      " ON CONFLICT (name) DO NOTHING"),
                                 {"n": CONCEPT_TABLE_MIGRATION, "d": f"walked up to id {_WALK['after']}"})
                _WALK["done"] = out["done"] = True
                logger.info(f"concept table: the library is walked (version {CONCEPT_TABLE_VERSION}).")
            break
        try:
            out["marked"] += mark_stale(ids)
        except Exception as e:                               # noqa: BLE001 - a lock: next cycle
            logger.info(f"concept table: walk paused at id {_WALK['after']} ({e.__class__.__name__})")
            break
        _WALK["after"] = ids[-1]
        out["walked"] += len(ids)
    return out


def _tables_ready() -> bool:
    with engine.connect() as conn:
        return bool(conn.execute(text(
            "SELECT to_regclass('document_concepts_state') IS NOT NULL"
            " AND to_regclass('literature_document') IS NOT NULL")).scalar())


def concept_index_step(budget_s: float = WORKER_BUDGET_S) -> dict[str, int]:
    """One step of the background worker: the walk (at most half the budget), then the
    stale articles, newest first, batch after batch until none is left or the budget is
    spent. Returns {"indexed", "rows", "walked"}."""
    out = {"indexed": 0, "rows": 0, "walked": 0}
    if not _tables_ready():
        return out
    t0 = time.monotonic()
    out["walked"] = int(walk_library(budget_s / 2).get("walked") or 0)
    while time.monotonic() - t0 < budget_s:
        got = index_concepts(limit=INDEX_BATCH)
        out["indexed"] += got["indexed"]
        out["rows"] += got["rows"]
        if got["claimed"] < INDEX_BATCH:
            break
    if out["indexed"]:
        logger.info(f"concept table: {out['indexed']} articles read again ({out['rows']} concepts).")
    return out


# ── The reads of a scenario ──────────────────────────────────────────────────
def _scenario_todo_sql(walked: bool) -> str:
    """The scenario's articles whose concepts must be read again, the relevant ones first:
    stale; and, until the walk of this version is done, those without a state row or read
    by an older version. Never a duplicate (no list shows one)."""
    if walked:
        join = "JOIN document_concepts_state s ON s.document_id = ars.document_id AND s.stale"
        pred = ""
    else:
        join = "LEFT JOIN document_concepts_state s ON s.document_id = ars.document_id"
        pred = "AND (s.document_id IS NULL OR s.stale OR s.version IS DISTINCT FROM :v)"
    return f"""
        SELECT ars.document_id, ({relevant_gate_sql('d', 'ars', ':thr')}) IS TRUE AS relevant
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        {join}
        WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')} {pred}
        ORDER BY relevant DESC, ars.document_id
    """


def _scenario_todo(scenario_id: str, thr: float) -> list[tuple[int, bool]]:
    with engine.connect() as conn:
        return [(int(r[0]), bool(r[1])) for r in conn.execute(text(_scenario_todo_sql(walk_done())), {
            "sid": scenario_id, "thr": thr, "v": CONCEPT_TABLE_VERSION})]


def ensure_scenario_concepts(scenario_id: str, threshold: float | None = None) -> dict[str, int]:
    """Bring the table up to date for this scenario before a read counts or filters in it:
    every relevant article at `threshold` (the scenario's own by default) whose concepts
    must be read again is indexed now, then its other articles up to
    READ_OUTSIDE_RELEVANT_MAX. Returns {"indexed", "pending", "pending_relevant"}: what is
    left for the worker (an article a writer holds at this instant included). Never raises:
    a read without the update still answers, and says what is pending."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    out = {"indexed": 0, "pending": 0, "pending_relevant": 0}
    try:
        todo = _scenario_todo(scenario_id, thr)
        if not todo:
            return out
        if not walk_done():
            try:
                mark_stale([i for i, _rel in todo])
            except Exception as e:                           # noqa: BLE001 - a lock: indexed later
                logger.info(f"concept table {scenario_id}: state rows not written now ({e.__class__.__name__})")
        relevant = [i for i, rel in todo if rel]
        others = [i for i, rel in todo if not rel][:READ_OUTSIDE_RELEVANT_MAX]
        wanted = relevant + others
        for start in range(0, len(wanted), INDEX_BATCH):
            out["indexed"] += index_concepts(ids=wanted[start:start + INDEX_BATCH])["indexed"]
        if out["indexed"] < len(todo):
            left = _scenario_todo(scenario_id, thr)
            out["pending"] = len(left)
            out["pending_relevant"] = sum(1 for _i, rel in left if rel)
    except Exception as e:                                   # noqa: BLE001 - the read still answers
        logger.warning(f"concept table {scenario_id}: not brought up to date ({e})")
    return out


def _escape_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _place_codes(q: str) -> list[str]:
    """The ISO2 codes whose English country name contains `q`: a place is stored as its code,
    and a reviewer types "Italy"."""
    from .geography import COUNTRY_NAME  # lazy: geography is loaded after this module
    q = q.strip().lower()
    return sorted(code for code, name in COUNTRY_NAME.items() if q and q in str(name).lower())


def scenario_concepts(scenario_id: str, concept_type: str | None = None, q: str | None = None,
                      limit: int = 50, threshold: float | None = None) -> dict[str, Any]:
    """The concepts of the scenario's relevant articles, each with the number of relevant
    articles carrying it, most frequent first, read from the table in SQL over EVERY
    relevant article (above the threshold or included by hand, never an excluded one): the
    `n` of a concept is the count the concept map gives its node. The label is the spelling
    most used, at equal use the shortest, as on the map (`knowledge_graph._best_label`).
    `q` searches the labels, the key, and for a place its country's English name."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    state = ensure_scenario_concepts(scenario_id, thr)
    params: dict[str, Any] = {"sid": scenario_id, "thr": thr, "limit": int(limit)}
    type_sql = ""
    if concept_type:
        type_sql = "AND dc.type = :ctype"
        params["ctype"] = concept_type
    q_sql = ""
    if q and q.strip():
        params["q"] = f"%{_escape_like(q.strip().lower())}%"
        like = "LIKE :q ESCAPE '\\'"
        q_sql = (f"WHERE (lower(b.label_en) {like} OR lower(b.label_fr) {like}"
                 f" OR lower(p.concept_key) {like}")
        codes = _place_codes(q)
        if codes:
            params["codes"] = codes
            q_sql += " OR (p.type = 'place' AND p.concept_key = ANY(CAST(:codes AS text[])))"
        q_sql += ")"
    gate = relevant_gate_sql("d", "ars", ":thr")
    with engine.connect() as conn:
        n_relevant = int(conn.execute(text(f"""
            SELECT COUNT(*) FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {gate}
        """), {"sid": scenario_id, "thr": thr}).scalar() or 0)
        rows = conn.execute(text(f"""
            WITH rel AS (
                SELECT ars.document_id FROM article_scenarios ars
                JOIN literature_document d ON d.id = ars.document_id
                WHERE ars.scenario_id = :sid AND {gate}
            ), votes AS (
                SELECT dc.type, dc.concept_key, dc.label_en, dc.label_fr, COUNT(*) AS n
                FROM document_concepts dc JOIN rel ON rel.document_id = dc.document_id
                WHERE TRUE {type_sql}
                GROUP BY dc.type, dc.concept_key, dc.label_en, dc.label_fr
            ), per AS (
                SELECT type, concept_key, SUM(n) AS n FROM votes GROUP BY type, concept_key
            ), best AS (
                SELECT DISTINCT ON (type, concept_key) type, concept_key, label_en, label_fr
                FROM votes
                ORDER BY type, concept_key, n DESC, length(label_en), label_en COLLATE "C"
            )
            SELECT p.type, p.concept_key, b.label_en, b.label_fr, CAST(p.n AS INTEGER) AS n,
                   COUNT(*) OVER () AS total
            FROM per p JOIN best b ON b.type = p.type AND b.concept_key = p.concept_key
            {q_sql}
            ORDER BY p.n DESC, p.type, p.concept_key
            LIMIT :limit
        """), params).mappings().all()
    return {
        "scenario_id": scenario_id,
        "threshold": thr,
        "n_relevant": n_relevant,
        "total": int(rows[0]["total"]) if rows else 0,
        "concepts": [{"type": r["type"], "key": r["concept_key"],
                      "label": {"en": r["label_en"] or "", "fr": r["label_fr"] or r["label_en"] or ""},
                      "n": int(r["n"])} for r in rows],
        "pending": state["pending"],
        "pending_relevant": state["pending_relevant"],
    }


@app.get("/user-scenarios/{scenario_id}/concepts")
def list_scenario_concepts(
    scenario_id: str,
    concept_type: str | None = Query(None, alias="type", description="One concept type, e.g. pathogen."),
    q: str | None = Query(None, max_length=120, description="Searched in the labels, the key, a country's name."),
    limit: int = Query(50, ge=1, le=CONCEPTS_LIST_MAX),
    threshold: float | None = Query(None, description="The threshold being tried; the scenario's own by default."),
) -> dict[str, Any]:
    """The concepts of the scenario's relevant articles with, for each, the number of
    relevant articles that carry it (`scenario_concepts`): what the Corpus tab's concept
    filter offers. `pending` says how many of the scenario's other articles the background
    worker has still to index; `pending_relevant` is 0 unless a writer held one of them."""
    _get_user_scenario_or_404(scenario_id)
    if concept_type is not None and concept_type not in CONCEPT_TYPES:
        raise HTTPException(status_code=422, detail=f"type must be one of {', '.join(CONCEPT_TYPES)}")
    return scenario_concepts(scenario_id, concept_type, q, limit, threshold)
