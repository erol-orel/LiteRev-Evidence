"""The nearest neighbours of each article of a scenario, and the four uses a reviewer has for
them.

The article similarity graph (api/knowledge_graph.py) draws 400 articles and links every pair
above a cosine of 0.35: on a corpus about one topic that is nearly every pair, one ball that
says "everything resembles everything" (audit of 5 November 2026, section 1). Pairwise
similarity is useful per article. So this module computes, for every article of a scenario
that has an embedding, its NEIGHBOURS_K nearest articles of the same scenario, EXACTLY
(pgvector's cosine distance to every other article: no index, no sampling), stores them
(`article_neighbours`) and reads them four ways:

1. near-duplicates and companion reports: the pairs above a high similarity (0.95), side by
   side, which a reviewer marks "same record", "companion report of the same study" or
   "distinct" (`duplicate_pair_decision`, exported as CSV). "Same record" uses what the
   corpus tab already has for a duplicate found at screening: the second record is excluded
   with the reason "duplicate", through the one writer of screening decisions
   (`_write_ars_screening`), and undoing the decision gives it back what it had;
2. possibly missed papers: the articles no reviewer has decided (pending, above or below the
   threshold), never an excluded one, ranked by their similarity to the nearest article the
   reviewer included, among the neighbours of either; when nothing is included yet the
   relevant subset stands in, and the payload says so;
3. outliers: the relevant articles least similar to their nearest RELEVANT neighbours (a
   second graph, over the relevant subset alone), candidates for exclusion;
4. the neighbours of one article, computed on the spot over every article of the scenario.

Freshness. A graph is a function of the set of articles it was computed on, and of nothing
else: not of the decisions, nor of the order. Its state keeps the fingerprint of that set
(each article and the passage whose vector stands for it); a read that finds another set, or
no graph, drops it and computes it again in the background, and answers
`{"status": "computing"}` meanwhile (the screen polls). It is free (SQL over the stored
embeddings), so drop and recompute is the rule, as for the caches of FREE_CACHE_RESET.
`corpus_moved_at` (scenario_store.mark_corpus_moved) is not the signal on its own: it moves on
a decision that changes no neighbour, and does not move when a search links articles below
the threshold, which do change them; the fingerprint follows both, and the relevant graph's
follows every move of the relevant subset.

Cost. Exact nearest neighbours cost n x n distances: 10,000 articles are 10^8, about a
minute and a half of one database core at the microsecond each measured on 1,536 dimensions.
The vectors are first copied into a temporary table stored inline and uncompressed (`STORAGE
PLAIN`), which makes a distance about four times cheaper than reading the TOASTed column, and
the neighbours are computed by batches of articles (`CROSS JOIN LATERAL (... ORDER BY
a.emb <=> b.emb LIMIT k)`), one statement each. A graph covers at most
NEIGHBOURS_MAX_ARTICLES articles (0: no cap), the first of the app's relevance order
(included by hand first); every payload says how many it holds, how many the cap left out and
how many articles have no embedding.
"""
from __future__ import annotations

import csv
import io
import math
import threading
import time
from typing import Any

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import text

from .core import (_env_int, actor_of, app, engine, logger, register_job_registry, require_api_key, say)
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404, decision_origin, not_duplicate_sql,
                             relevance_order_sql, relevant_gate_sql, scenario_deleted,
                             scenario_row_exists, screening_status_sql)
from .documents import title_key
from .double_blind import _write_ars_screening
from .exports import _formula_safe, _slug, article_ref
from .fulltext_stage import has_fulltext_votes

#: The neighbours kept per article, and shown for one article.
NEIGHBOURS_K = 12
#: Articles per graph, the first of the relevance order; 0 for no cap. See the module's
#: docstring for the cost (`.env.example`).
NEIGHBOURS_MAX_ARTICLES = _env_int("NEIGHBOURS_MAX_ARTICLES", 10000)
#: Articles whose neighbours one statement computes.
_BATCH = 200
#: A pair above this similarity is shown as a possible duplicate.
DUPLICATE_MIN_SIMILARITY = 0.95

SCOPE_CORPUS = "corpus"
SCOPE_RELEVANT = "relevant"
SCOPES = (SCOPE_CORPUS, SCOPE_RELEVANT)

#: What a reviewer can say of a pair; `undecided` takes the word back.
DUPLICATE_DECISIONS = ("same_record", "companion", "distinct")
UNDECIDED = "undecided"
#: The exclusion reason of a record found to be the same as another: the corpus tab's own.
DUPLICATE_REASON = "duplicate"
#: How long a failed computation is reported before a read tries it again (seconds).
_RETRY_AFTER_S = 60.0

#: The fingerprint of a set of articles: each id with the passage whose vector it uses.
_FINGERPRINT = "md5(COALESCE(string_agg(m.id::text || ':' || m.chunk_id::text, ',' ORDER BY m.id), ''))"


def _gate(scope: str) -> str:
    """The articles a graph of `scope` is over: the corpus (never a duplicate), or its relevant
    subset (`relevant_gate_sql`, at the threshold bound as `:thr`)."""
    return relevant_gate_sql("d", "ars", ":thr") if scope == SCOPE_RELEVANT else not_duplicate_sql("d")


def _members_sql(scope: str, *, capped: bool = True) -> str:
    """The articles of a graph, each with the passage whose vector stands for it: its title and
    abstract first, else its first other passage that has a vector (the choice of
    `knowledge_graph._kg_node_sql`). Capped: the first `:cap` of the relevance order (NULL:
    all). Binds :sid, :thr and :cap."""
    tail = f"ORDER BY {relevance_order_sql('d', 'ars')} LIMIT :cap" if capped else ""
    return f"""
        SELECT d.id, pick.chunk_id
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        CROSS JOIN LATERAL (
            SELECT c.id AS chunk_id
            FROM document_chunk c
            WHERE c.document_id = d.id AND c.embedding IS NOT NULL
            ORDER BY (c.chunk_type = 'title_abstract') DESC, c.id
            LIMIT 1
        ) pick
        WHERE ars.scenario_id = :sid AND {_gate(scope)}
        {tail}
    """


def _cap() -> int | None:
    return NEIGHBOURS_MAX_ARTICLES or None


def _iso(value: Any) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else None


def _graph_status(conn, scenario_id: str, scope: str, thr: float) -> tuple[bool, dict[str, Any]]:
    """Whether the stored graph of `scope` was built on the articles the scenario holds now,
    and what the graph covers: the articles in it, those the cap left out, those without an
    embedding, out of how many."""
    params = {"sid": scenario_id, "thr": thr, "cap": _cap()}
    now = conn.execute(text(f"SELECT COUNT(*) AS n, {_FINGERPRINT} AS fp FROM ({_members_sql(scope)}) m"),
                       params).mappings().first()
    counts = conn.execute(text(f"""
        SELECT COUNT(*) AS n_total,
               COUNT(*) FILTER (WHERE NOT EXISTS (
                   SELECT 1 FROM document_chunk c
                   WHERE c.document_id = d.id AND c.embedding IS NOT NULL)) AS n_without_embedding
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND {_gate(scope)}
    """), params).mappings().first()
    state = conn.execute(text("""
        SELECT fingerprint, k, n_articles, n_degenerate, built_at, duration_ms
        FROM article_neighbours_state WHERE scenario_id = :sid AND scope = :scope
    """), {"sid": scenario_id, "scope": scope}).mappings().first()
    n_total = int(counts["n_total"] or 0)
    n_without = int(counts["n_without_embedding"] or 0)
    n_members = int(now["n"] or 0)
    info: dict[str, Any] = {
        "scope": scope, "k": NEIGHBOURS_K, "cap": NEIGHBOURS_MAX_ARTICLES,
        "n_total": n_total, "n_without_embedding": n_without, "n_articles": n_members,
        "n_beyond_cap": max(0, n_total - n_without - n_members),
    }
    fresh = bool(state) and state["fingerprint"] == now["fp"] and int(state["k"]) == NEIGHBOURS_K
    if fresh:
        info.update(n_degenerate=int(state["n_degenerate"] or 0), built_at=_iso(state["built_at"]),
                    duration_ms=state["duration_ms"])
    return fresh, info


# ── The computation, in the background ───────────────────────────────────────────────
#: (scenario, scope) -> the job computing that graph: its state ("running", "done",
#: "error"), its progress (`done` of `total` articles), its error and when it ended
#: (`finished_at`). A finished record is forgotten after JOB_RECORD_TTL_S, like every job
#: registry of the API.
_JOBS: dict[tuple[str, str], dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
register_job_registry("neighbours", _JOBS, running=lambda job: job.get("state") == "running", lock=_JOBS_LOCK)
#: One computation at a time per scenario (its two graphs one after the other).
_SCENARIO_LOCKS: dict[str, threading.Lock] = {}

_KNN_SQL = """
    INSERT INTO _nb_found (document_id, neighbour_id, similarity, rank)
    SELECT a.id, nb.id, 1 - nb.dist,
           row_number() OVER (PARTITION BY a.id ORDER BY nb.dist, nb.id)
    FROM _nb_vectors a
    CROSS JOIN LATERAL (
        SELECT b.id, a.emb <=> b.emb AS dist
        FROM _nb_vectors b
        WHERE b.id <> a.id
        ORDER BY a.emb <=> b.emb, b.id
        LIMIT :k
    ) nb
    WHERE a.id = ANY(CAST(:ids AS bigint[]))
"""


def _temp_buffers_mb(n: int) -> int:
    """The local buffers that hold `n` vectors of 1,536 dimensions, one per 8 kB page, with a
    margin: the inner scan of every batch then reads memory, not the disk."""
    return max(8, min(1024, math.ceil(n * 8 * 1.1 / 1024) + 16))


def compute_neighbours(scenario_id: str, scope: str, progress: dict | None = None) -> dict | None:
    """Computes the graph of `scope` for the scenario, exactly, and replaces the stored one in
    one transaction (readers see the old graph or the new one, never half of one). Returns its
    state, or None when another process holds it, when it was already fresh, or when the
    scenario was deleted meanwhile.

    On one connection of its own, which leaves the pool at the end (`invalidate`): its
    temporary tables, the local buffers sized for them and the advisory lock that keeps a
    second API process off the same graph go with its session."""
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}")
    progress = progress if progress is not None else {}
    thr = _get_scenario_threshold(scenario_id)
    params = {"sid": scenario_id, "thr": thr, "cap": _cap()}
    started = time.monotonic()
    conn = engine.connect()
    try:
        locked = conn.execute(text("SELECT pg_try_advisory_lock(hashtext(:key))"),
                              {"key": f"neighbours:{scenario_id}:{scope}"}).scalar()
        conn.commit()
        if not locked:
            return None
        if _graph_status(conn, scenario_id, scope, thr)[0]:
            conn.commit()
            return None
        n = int(conn.execute(text(f"SELECT COUNT(*) FROM ({_members_sql(scope)}) m"), params).scalar() or 0)
        conn.commit()
        try:
            # Refused once this session has touched a temporary table: then the default.
            conn.execute(text(f"SET temp_buffers = '{_temp_buffers_mb(n)}MB'"))
            conn.commit()
        except Exception:                                    # noqa: BLE001 - only slower
            conn.rollback()
        conn.execute(text("DROP TABLE IF EXISTS pg_temp._nb_vectors"))
        conn.execute(text("DROP TABLE IF EXISTS pg_temp._nb_found"))
        conn.execute(text("CREATE TEMP TABLE _nb_vectors (id BIGINT PRIMARY KEY, chunk_id BIGINT NOT NULL, emb vector)"))
        conn.execute(text("ALTER TABLE _nb_vectors ALTER COLUMN emb SET STORAGE PLAIN"))
        conn.execute(text(f"""
            INSERT INTO _nb_vectors (id, chunk_id, emb)
            SELECT m.id, m.chunk_id, ch.embedding
            FROM ({_members_sql(scope)}) m
            JOIN document_chunk ch ON ch.id = m.chunk_id
        """), params)
        fingerprint = conn.execute(text(f"SELECT {_FINGERPRINT} FROM _nb_vectors m")).scalar()
        n_articles = int(conn.execute(text("SELECT COUNT(*) FROM _nb_vectors")).scalar() or 0)
        # A vector of zeros has no direction: its cosine is not a number.
        n_degenerate = int(conn.execute(text("DELETE FROM _nb_vectors WHERE NOT (vector_norm(emb) > 0)")).rowcount or 0)
        conn.execute(text("ANALYZE _nb_vectors"))
        ids = [int(r[0]) for r in conn.execute(text("SELECT id FROM _nb_vectors ORDER BY id"))]
        conn.execute(text("""
            CREATE TEMP TABLE _nb_found (document_id BIGINT NOT NULL, neighbour_id BIGINT NOT NULL,
                                         similarity DOUBLE PRECISION NOT NULL, rank SMALLINT NOT NULL)
        """))
        conn.commit()
        progress.update(total=len(ids), done=0)
        for i in range(0, len(ids), _BATCH):
            if scenario_deleted(scenario_id):
                return None
            conn.execute(text(_KNN_SQL), {"ids": ids[i:i + _BATCH], "k": NEIGHBOURS_K})
            conn.commit()
            progress["done"] = min(len(ids), i + _BATCH)
        if not scenario_row_exists(scenario_id, conn=conn):
            conn.rollback()
            return None
        state = {"fingerprint": fingerprint or "", "k": NEIGHBOURS_K, "n_articles": n_articles,
                 "n_degenerate": n_degenerate, "duration_ms": int((time.monotonic() - started) * 1000)}
        w = {"sid": scenario_id, "scope": scope}
        conn.execute(text("DELETE FROM article_neighbours WHERE scenario_id = :sid AND scope = :scope"), w)
        conn.execute(text("""
            INSERT INTO article_neighbours (scenario_id, scope, document_id, neighbour_id, similarity, rank)
            SELECT :sid, :scope, document_id, neighbour_id, similarity, rank FROM _nb_found
        """), w)
        conn.execute(text("""
            INSERT INTO article_neighbours_state
                (scenario_id, scope, fingerprint, k, n_articles, n_degenerate, built_at, duration_ms)
            VALUES (:sid, :scope, :fingerprint, :k, :n_articles, :n_degenerate, NOW(), :duration_ms)
            ON CONFLICT (scenario_id, scope) DO UPDATE SET
                fingerprint = EXCLUDED.fingerprint, k = EXCLUDED.k, n_articles = EXCLUDED.n_articles,
                n_degenerate = EXCLUDED.n_degenerate, built_at = EXCLUDED.built_at,
                duration_ms = EXCLUDED.duration_ms
        """), {**w, **state})
        conn.commit()
        logger.info(f"Neighbours {scenario_id} ({scope}): {n_articles} articles, "
                    f"{state['duration_ms']} ms")
        return state
    except BaseException:
        try:
            conn.rollback()
        except Exception:                                    # noqa: BLE001
            pass
        raise
    finally:
        try:
            conn.invalidate()
        except Exception:                                    # noqa: BLE001
            pass
        conn.close()


def _scenario_lock(scenario_id: str) -> threading.Lock:
    with _JOBS_LOCK:
        return _SCENARIO_LOCKS.setdefault(scenario_id, threading.Lock())


def _run_job(scenario_id: str, scope: str, job: dict) -> None:
    try:
        with _scenario_lock(scenario_id):
            compute_neighbours(scenario_id, scope, progress=job)
        job.update(state="done", finished_at=time.time())
    except Exception as e:                                   # noqa: BLE001 - said by the next read
        logger.warning(f"Neighbours {scenario_id} ({scope}): {e}")
        job.update(state="error", error=str(e).splitlines()[0][:300] if str(e) else type(e).__name__,
                   finished_at=time.time())


def _start_job(scenario_id: str, scope: str) -> dict:
    """The job of this graph: the one running, a failure younger than _RETRY_AFTER_S, or a new
    one started in a thread."""
    key = (scenario_id, scope)
    with _JOBS_LOCK:
        job = _JOBS.get(key)
        if job and job["state"] == "running":
            return job
        if job and job["state"] == "error" and time.time() - job.get("finished_at", 0) < _RETRY_AFTER_S:
            return job
        job = {"state": "running", "done": 0, "total": None, "started": time.time()}
        _JOBS[key] = job
        thread = threading.Thread(target=_run_job, args=(scenario_id, scope, job),
                                  name=f"neighbours-{scope}", daemon=True)
        job["thread"] = thread
    thread.start()
    return job


def _ready_or_start(scenario_id: str, scope: str, thr: float) -> tuple[bool, dict[str, Any]]:
    """(True, what the graph covers) when the stored graph is fresh; else (False, the payload
    to answer): `computing`, with the progress, while the job computes it, or `error`."""
    with engine.connect() as conn:
        fresh, info = _graph_status(conn, scenario_id, scope, thr)
    if fresh:
        return True, info
    job = _start_job(scenario_id, scope)
    out: dict[str, Any] = {"status": "error" if job["state"] == "error" else "computing",
                           "scenario_id": scenario_id, "graph": info,
                           "progress": {"done": int(job.get("done") or 0), "total": job.get("total")}}
    if job["state"] == "error":
        out["error"] = job.get("error")
    return False, out


# ── What the lists show of an article ────────────────────────────────────────────────
def _articles(conn, scenario_id: str, ids, thr: float) -> dict[int, dict[str, Any]]:
    """The articles `ids` of the scenario as the lists show them: title, year, journal, DOI,
    PMID, link, the review's decision and its reason, the score against the question and
    whether the article is in the relevant subset."""
    ids = sorted({int(i) for i in ids})
    if not ids:
        return {}
    rows = conn.execute(text(f"""
        SELECT d.id, d.title, d.year, d.journal, d.doi, d.pmid::text AS pmid, d.url,
               {screening_status_sql('d', 'ars')} AS status, ars.screening_reason AS reason,
               ars.similarity_score,
               COALESCE(({relevant_gate_sql('d', 'ars', ':thr')}), FALSE) AS relevant
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND d.id = ANY(CAST(:ids AS bigint[]))
    """), {"sid": scenario_id, "ids": ids, "thr": thr}).mappings().all()
    out = {}
    for r in rows:
        score = r["similarity_score"]
        out[int(r["id"])] = {
            "id": int(r["id"]), "title": r["title"] or "", "year": r["year"],
            "journal": (r["journal"] or "").strip() or None, "doi": (r["doi"] or "").strip() or None,
            "pmid": (r["pmid"] or "").strip() or None, "url": r["url"] or None,
            "status": r["status"] or "pending", "reason": r["reason"],
            "similarity_score": round(float(score), 4) if score is not None else None,
            "relevant": bool(r["relevant"]),
        }
    return out


def _round(x: Any) -> float | None:
    return round(float(x), 4) if x is not None else None


# ── 0. The same title, for the screening queue ───────────────────────────────────────
#: The records one answer lists; the count is of all of them.
SAME_TITLE_LIMIT = 5


@app.get("/user-scenarios/{scenario_id}/articles/{article_id}/same-title")
def get_same_title(scenario_id: str, article_id: int) -> dict[str, Any]:
    """The other records of the review that carry this one's title, for whoever screens it.

    One work with one DOI, a preprint, a deposited copy are joined by the search
    (`documents.same_work_survivors`). What is left is a judgement: a congress abstract and the
    article that followed, two versions of a Cochrane review, or two texts called "Hemophilia".
    So nothing is merged here: the reviewer sees them, with their decisions."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        me = conn.execute(text("""
            SELECT d.title, d.title_norm FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND d.id = :id
        """), {"sid": scenario_id, "id": article_id}).mappings().first()
        if me is None:
            raise HTTPException(status_code=404, detail=say("This article is not in this scenario",
                                                            "Cet article n'est pas dans ce scénario"))
        key = title_key(me["title"], me["title_norm"])
        ids: list[int] = []
        if key:
            # The stored form or the title itself in SQL, then the key: a title in another script
            # has an empty or a one-letter `title_norm`, which many share.
            rows = conn.execute(text(f"""
                SELECT d.id, d.title, d.title_norm FROM article_scenarios ars
                JOIN literature_document d ON d.id = ars.document_id
                WHERE ars.scenario_id = :sid AND d.id <> :id AND {not_duplicate_sql('d')}
                  AND (d.title_norm = :tn OR lower(btrim(d.title)) = lower(btrim(:title)))
                ORDER BY d.id
            """), {"sid": scenario_id, "id": article_id, "tn": me["title_norm"], "title": me["title"]}).mappings().all()
            ids = [int(r["id"]) for r in rows if title_key(r["title"], r["title_norm"]) == key]
        found = _articles(conn, scenario_id, ids[:SAME_TITLE_LIMIT], _get_scenario_threshold(scenario_id))
    return {"scenario_id": scenario_id, "article_id": article_id, "total": len(ids),
            "records": [{**found[i], "ref": article_ref(i)} for i in ids[:SAME_TITLE_LIMIT] if i in found]}


# ── 1. Near-duplicates and companion reports ─────────────────────────────────────────
@app.get("/user-scenarios/{scenario_id}/neighbours/duplicates")
def get_neighbour_duplicates(
    scenario_id: str,
    min_similarity: float = Query(DUPLICATE_MIN_SIMILARITY, ge=0.8, le=1.0),
    limit: int = Query(500, ge=1, le=2000),
) -> dict[str, Any]:
    """The pairs of articles of the scenario above `min_similarity`, each pair once, those no
    reviewer has judged first, then by similarity; with the reviewer's word on each pair and
    the two records side by side. A pair is found among the NEIGHBOURS_K nearest neighbours
    of either article."""
    _get_user_scenario_or_404(scenario_id)
    thr = _get_scenario_threshold(scenario_id)
    ready, info = _ready_or_start(scenario_id, SCOPE_CORPUS, thr)
    if not ready:
        return info
    p = {"sid": scenario_id, "min": float(min_similarity), "limit": int(limit)}
    with engine.connect() as conn:
        rows = conn.execute(text("""
            WITH e AS (
                SELECT LEAST(document_id, neighbour_id) AS a, GREATEST(document_id, neighbour_id) AS b,
                       MAX(similarity) AS similarity
                FROM article_neighbours
                WHERE scenario_id = :sid AND scope = 'corpus' AND similarity >= :min
                GROUP BY 1, 2
            )
            SELECT e.a, e.b, e.similarity, p.decision, p.kept_id, p.decided_at,
                   COUNT(*) OVER () AS n_pairs,
                   COUNT(*) FILTER (WHERE p.decision IS NULL) OVER () AS n_undecided
            FROM e
            LEFT JOIN duplicate_pair_decision p
              ON p.scenario_id = :sid AND p.document_id = e.a AND p.other_id = e.b
            ORDER BY (p.decision IS NULL) DESC, e.similarity DESC, e.a, e.b
            LIMIT :limit
        """), p).mappings().all()
        n_decisions = int(conn.execute(text(
            "SELECT COUNT(*) FROM duplicate_pair_decision WHERE scenario_id = :sid"), p).scalar() or 0)
        arts = _articles(conn, scenario_id, [r["a"] for r in rows] + [r["b"] for r in rows], thr)
    pairs = [{
        "a": arts[int(r["a"])], "b": arts[int(r["b"])], "similarity": _round(r["similarity"]),
        "decision": r["decision"], "kept_id": r["kept_id"], "decided_at": _iso(r["decided_at"]),
    } for r in rows if int(r["a"]) in arts and int(r["b"]) in arts]
    return {
        "status": "ready", "scenario_id": scenario_id, "graph": info,
        "min_similarity": float(min_similarity),
        "n_pairs": int(rows[0]["n_pairs"]) if rows else 0,
        "n_undecided": int(rows[0]["n_undecided"]) if rows else 0,
        "n_decisions": n_decisions, "limit": int(limit), "pairs": pairs,
    }


class DuplicateDecisionIn(BaseModel):
    """A reviewer's word on a pair: `same_record`, `companion` (a companion report of the
    same study), `distinct`, or `undecided` to take it back. `keep_id`: for a same record,
    the one to keep (by default the one included when only one is, else the older record)."""
    document_id: int
    other_id: int
    decision: str
    keep_id: int | None = None


def _links(conn, scenario_id: str, ids: tuple[int, int]) -> dict[int, Any]:
    return {int(r["document_id"]): r for r in conn.execute(text("""
        SELECT document_id, screening_status, screening_reason FROM article_scenarios
        WHERE scenario_id = :sid AND document_id = ANY(CAST(:ids AS bigint[]))
        ORDER BY document_id FOR UPDATE
    """), {"sid": scenario_id, "ids": list(ids)}).mappings().all()}


def _undo_same_record(conn, scenario_id: str, prior: Any, by: str) -> bool:
    """Gives back what a "same record" changed, where nobody changed it since: the record it
    excluded as a duplicate gets its former decision, and the record it included in its
    place, if it did, goes back to pending. Returns whether a decision was written."""
    keep = int(prior["kept_id"])
    drop = int(prior["other_id"]) if keep == int(prior["document_id"]) else int(prior["document_id"])
    links = _links(conn, scenario_id, (keep, drop))
    written = False
    d = links.get(drop)
    if (d is not None and d["screening_status"] == "excluded" and d["screening_reason"] == DUPLICATE_REASON
            and prior["prior_status"] != "excluded"):
        _write_ars_screening(conn, scenario_id, drop, prior["prior_status"], prior["prior_reason"], None, by=by)
        written = True
    k = links.get(keep)
    if prior["kept_prior_status"] and k is not None and k["screening_status"] == "included":
        _write_ars_screening(conn, scenario_id, keep, prior["kept_prior_status"], None, None, by=by)
        written = True
    return written


@app.post("/user-scenarios/{scenario_id}/neighbours/duplicates/decision")
def decide_duplicate_pair(scenario_id: str, payload: DuplicateDecisionIn, request: Request = None,
                          _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Records a reviewer's word on a pair of near-duplicates, with the key that said it.

    "Same record" also excludes the record not kept, with the reason "duplicate" and a note
    naming the record kept (a record it found already excluded stays as it was); when that
    record was included and the one kept was not decided, the inclusion moves to the one
    kept. "Companion report of the same study" and "distinct" change no decision: both
    records stay. Any new word on a pair first undoes what a former "same record" changed,
    where nobody changed it since; `undecided` does only that, and forgets the pair."""
    _get_user_scenario_or_404(scenario_id)
    decision = (payload.decision or "").strip()
    if decision not in DUPLICATE_DECISIONS + (UNDECIDED,):
        raise HTTPException(status_code=422, detail=f"decision must be one of "
                                                    f"{', '.join(DUPLICATE_DECISIONS + (UNDECIDED,))}")
    a, b = sorted((int(payload.document_id), int(payload.other_id)))
    if a == b:
        raise HTTPException(status_code=422, detail=say("a pair needs two different articles",
                                                        "une paire demande deux articles différents"))
    keep = payload.keep_id
    if keep is not None and int(keep) not in (a, b):
        raise HTTPException(status_code=422, detail="keep_id must be one of the two articles")
    by = actor_of(request)
    key = {"sid": scenario_id, "a": a, "b": b}
    written = False
    with engine.begin() as conn:
        if len(_links(conn, scenario_id, (a, b))) < 2:
            raise HTTPException(status_code=404, detail=say("Both articles must be in this scenario",
                                                            "Les deux articles doivent être dans ce scénario"))
        prior = conn.execute(text("""
            SELECT * FROM duplicate_pair_decision
            WHERE scenario_id = :sid AND document_id = :a AND other_id = :b FOR UPDATE
        """), key).mappings().first()
        decision_origin(conn, "duplicate")
        if prior and prior["decision"] == "same_record" and prior["kept_id"] is not None:
            written = _undo_same_record(conn, scenario_id, prior, by)
        if decision == UNDECIDED:
            conn.execute(text("DELETE FROM duplicate_pair_decision "
                              "WHERE scenario_id = :sid AND document_id = :a AND other_id = :b"), key)
        else:
            row: dict[str, Any] = {"kept_id": None, "prior_status": None, "prior_reason": None,
                                   "kept_prior_status": None}
            if decision == "same_record":
                links = _links(conn, scenario_id, (a, b))
                status = {i: links[i]["screening_status"] for i in (a, b)}
                if keep is None:
                    included = [i for i in (a, b) if status[i] == "included"]
                    keep = included[0] if len(included) == 1 else a
                keep = int(keep)
                drop = b if keep == a else a
                row.update(kept_id=keep, prior_status=status[drop], prior_reason=links[drop]["screening_reason"])
                if status[drop] != "excluded" and has_fulltext_votes(conn, scenario_id, drop):
                    raise HTTPException(status_code=409, detail=say(
                        "This record has been read in full: exclude it there, with the reason \"duplicate\".",
                        "Cet article a été lu en texte intégral : excluez-le à cette étape, avec le motif "
                        "« doublon »."))
                if status[drop] != "excluded":
                    _write_ars_screening(conn, scenario_id, drop, "excluded", DUPLICATE_REASON,
                                         f"Same record as {article_ref(keep)}", by=by)
                    written = True
                if status[drop] == "included" and status[keep] not in ("included", "excluded"):
                    row["kept_prior_status"] = status[keep] or "pending"
                    _write_ars_screening(conn, scenario_id, keep, "included", None,
                                         f"Kept as the record of {article_ref(drop)}", by=by)
                    written = True
            similarity = conn.execute(text("""
                SELECT MAX(similarity) FROM article_neighbours
                WHERE scenario_id = :sid AND scope = 'corpus'
                  AND ((document_id = :a AND neighbour_id = :b) OR (document_id = :b AND neighbour_id = :a))
            """), key).scalar()
            conn.execute(text("""
                INSERT INTO duplicate_pair_decision
                    (scenario_id, document_id, other_id, decision, similarity, kept_id, prior_status,
                     prior_reason, kept_prior_status, decided_by, decided_at)
                VALUES (:sid, :a, :b, :decision, :similarity, :kept_id, :prior_status, :prior_reason,
                        :kept_prior_status, :by, NOW())
                ON CONFLICT (scenario_id, document_id, other_id) DO UPDATE SET
                    decision = EXCLUDED.decision, similarity = COALESCE(EXCLUDED.similarity,
                    duplicate_pair_decision.similarity), kept_id = EXCLUDED.kept_id,
                    prior_status = EXCLUDED.prior_status, prior_reason = EXCLUDED.prior_reason,
                    kept_prior_status = EXCLUDED.kept_prior_status, decided_by = EXCLUDED.decided_by,
                    decided_at = EXCLUDED.decided_at
            """), {**key, **row, "decision": decision, "similarity": similarity, "by": by})
        statuses = {i: (r["screening_status"] or "pending") for i, r in _links(conn, scenario_id, (a, b)).items()}
    if written:
        # Every decision teaches the double-blind queue, as the screening route does.
        from . import learning
        learning.schedule_retrain(scenario_id)
    return {"scenario_id": scenario_id, "document_id": a, "other_id": b,
            "decision": None if decision == UNDECIDED else decision,
            "kept_id": keep if decision == "same_record" else None,
            "statuses": {str(i): s for i, s in statuses.items()}, "screening_written": written}


#: The words a reviewer says of a pair that mean "one study, two records": a companion
#: report (a preprint and its article, a baseline paper and its follow-up) and a same
#: record. Both are read by the analysis, which counts a study ONCE (`pooling.build_groups`).
ONE_STUDY_DECISIONS = ("same_record", "companion")


def study_ids(scenario_id: str, article_ids: list[int]) -> dict[int, int]:
    """{article: the study it reports}, for the articles given.

    A reviewer marking a pair "companion report of the same study" or "same record" says the
    two records are one study. Those pairs are transitive (three reports of one cohort), so
    they are joined, and the study is named by the smallest article id of its group. Only
    articles whose pair was decided appear: the caller reads an article not named here as a
    study of its own. Never raises: an unreadable table leaves every article its own study,
    which is what the analysis did before."""
    out: dict[int, int] = {}
    if not article_ids:
        return out
    try:
        with engine.connect() as conn:
            pairs = conn.execute(text("""
                SELECT document_id, other_id FROM duplicate_pair_decision
                WHERE scenario_id = :sid AND decision = ANY(:kinds)
                  AND document_id = ANY(CAST(:ids AS bigint[]))
                  AND other_id = ANY(CAST(:ids AS bigint[]))
            """), {"sid": scenario_id, "kinds": list(ONE_STUDY_DECISIONS),
                   "ids": [int(i) for i in article_ids]}).all()
    except Exception as e:                                   # noqa: BLE001 - never blocks an analysis
        logger.warning(f"study_ids {scenario_id}: {e}")
        return out
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        ra, rb = find(int(a)), find(int(b))
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    for x in list(parent):
        out[x] = find(x)
    return out


#: The columns of the export of the reviewers' word on pairs, in a stable order.
DUPLICATE_EXPORT_COLUMNS = ("ID", "doi", "pmid", "title", "year", "other_ID", "other_doi", "other_pmid",
                            "other_title", "other_year", "similarity", "decision", "kept_ID", "decided_on")


@app.get("/user-scenarios/{scenario_id}/neighbours/duplicates/export")
def export_duplicate_decisions(scenario_id: str) -> Response:
    """Every pair a reviewer judged, as CSV: the two records (ID, DOI, PMID, title, year),
    their similarity when judged, the word (`same_record`, `companion`, `distinct`), the
    record kept for a same record, and the date. No reviewer's name: a file to deposit."""
    sc = _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT p.document_id, p.other_id, p.decision, p.similarity, p.kept_id, p.decided_at,
                   a.doi AS a_doi, a.pmid::text AS a_pmid, a.title AS a_title, a.year AS a_year,
                   b.doi AS b_doi, b.pmid::text AS b_pmid, b.title AS b_title, b.year AS b_year
            FROM duplicate_pair_decision p
            JOIN literature_document a ON a.id = p.document_id
            JOIN literature_document b ON b.id = p.other_id
            WHERE p.scenario_id = :sid
            ORDER BY p.document_id, p.other_id
        """), {"sid": scenario_id}).mappings().all()
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(DUPLICATE_EXPORT_COLUMNS), lineterminator="\r\n")
    w.writeheader()
    for r in rows:
        line = {
            "ID": article_ref(r["document_id"]), "doi": r["a_doi"], "pmid": r["a_pmid"],
            "title": r["a_title"], "year": r["a_year"],
            "other_ID": article_ref(r["other_id"]), "other_doi": r["b_doi"], "other_pmid": r["b_pmid"],
            "other_title": r["b_title"], "other_year": r["b_year"],
            "similarity": f"{float(r['similarity']):.4f}" if r["similarity"] is not None else "",
            "decision": r["decision"], "kept_ID": article_ref(r["kept_id"]),
            "decided_on": r["decided_at"].date().isoformat() if r["decided_at"] else "",
        }
        w.writerow({k: ("" if v is None else _formula_safe(v)) for k, v in line.items()})
    filename = f"{_slug(sc.get('name') or scenario_id)}-duplicate-pairs.csv"
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ── 2. Possibly missed papers ────────────────────────────────────────────────────────
@app.get("/user-scenarios/{scenario_id}/neighbours/missed")
def get_neighbour_missed(scenario_id: str, limit: int = Query(100, ge=1, le=1000)) -> dict[str, Any]:
    """The articles no reviewer has decided (pending, above or below the threshold; never an
    excluded one), ranked by their similarity to the nearest article the reviewer included,
    among the NEIGHBOURS_K nearest neighbours of either, each with that article.

    When no included article is in the graph (nothing included yet, or no included article
    has an embedding), the relevant subset stands in for the included set, the candidates are
    then the articles outside it, and `targets` says so (`relevant`, with the reason)."""
    _get_user_scenario_or_404(scenario_id)
    thr = _get_scenario_threshold(scenario_id)
    ready, info = _ready_or_start(scenario_id, SCOPE_CORPUS, thr)
    if not ready:
        return info
    # Two linear reads, the scenario's links and its graph (by its key prefix), joined here:
    # the same answer as a join in SQL, with no plan to go quadratic on the statistics of a
    # graph written a second ago (a nested loop over 3,000 articles took 18 s, measured).
    p = {"sid": scenario_id, "thr": thr}
    with engine.connect() as conn:
        links = conn.execute(text(f"""
            SELECT ars.document_id AS id, {screening_status_sql('d', 'ars')} AS status,
                   COALESCE(({relevant_gate_sql('d', 'ars', ':thr')}), FALSE) AS relevant
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
        """), p).all()
        edges = conn.execute(text("""
            SELECT document_id, neighbour_id, similarity FROM article_neighbours
            WHERE scenario_id = :sid AND scope = 'corpus'
        """), p).all()
        in_graph = {int(e[0]) for e in edges}
        status = {int(r[0]): (r[1], bool(r[2])) for r in links if int(r[0]) in in_graph}
        n_included = sum(1 for r in links if r[1] == "included")
        mode = "included" if any(s == "included" for s, _ in status.values()) else "relevant"
        if mode == "included":
            targets = {i for i, (s, _) in status.items() if s == "included"}
            cands = {i for i, (s, _) in status.items() if s not in ("included", "excluded")}
        else:
            targets = {i for i, (_, rel) in status.items() if rel}
            cands = {i for i, (s, rel) in status.items() if not rel and s not in ("included", "excluded")}
        # Each candidate's most similar target, among the neighbours of either; ties to the
        # smaller id, so the answer does not depend on the order the rows came in.
        best: dict[int, tuple[float, int]] = {}
        for doc, nb, sim in edges:
            doc, nb, sim = int(doc), int(nb), float(sim)
            if doc in cands and nb in targets:
                c, t = doc, nb
            elif doc in targets and nb in cands:
                c, t = nb, doc
            else:
                continue
            if c not in best or (sim, -t) > (best[c][0], -best[c][1]):
                best[c] = (sim, t)
        ranked = sorted(best.items(), key=lambda kv: (-kv[1][0], kv[0]))[:int(limit)]
        arts = _articles(conn, scenario_id, [c for c, _ in ranked] + [t for _, (_, t) in ranked], thr)
    candidates = []
    for c, (sim, t) in ranked:
        art, near = arts.get(c), arts.get(t)
        if art is None or near is None:
            continue
        candidates.append({**art, "similarity": _round(sim),
                           "nearest": {"id": near["id"], "title": near["title"], "status": near["status"]}})
    return {
        "status": "ready", "scenario_id": scenario_id, "graph": info, "limit": int(limit),
        "targets": {"mode": mode, "n": len(targets), "n_included": n_included,
                    "reason": None if mode == "included" else
                    ("none_included" if n_included == 0 else "included_without_embedding")},
        "n_candidates": len(cands), "n_linked": len(best), "candidates": candidates,
    }


# ── 3. Outliers ──────────────────────────────────────────────────────────────────────
@app.get("/user-scenarios/{scenario_id}/neighbours/outliers")
def get_neighbour_outliers(scenario_id: str, limit: int = Query(100, ge=1, le=1000)) -> dict[str, Any]:
    """The relevant articles least similar to their nearest RELEVANT neighbours: the mean
    similarity to their NEIGHBOURS_K nearest articles of the relevant subset, lowest first,
    with the nearest one; and the median of that mean over the relevant subset, to read it
    against."""
    _get_user_scenario_or_404(scenario_id)
    thr = _get_scenario_threshold(scenario_id)
    ready, info = _ready_or_start(scenario_id, SCOPE_RELEVANT, thr)
    if not ready:
        return info
    head = """
        WITH m AS (
            SELECT document_id AS id, AVG(similarity) AS mean_similarity, COUNT(*) AS k_used,
                   MAX(neighbour_id) FILTER (WHERE rank = 1) AS nearest_id,
                   MAX(similarity) FILTER (WHERE rank = 1) AS nearest_similarity
            FROM article_neighbours
            WHERE scenario_id = :sid AND scope = 'relevant'
            GROUP BY document_id
        )
    """
    p = {"sid": scenario_id, "limit": int(limit)}
    with engine.connect() as conn:
        summary = conn.execute(text(f"""{head}
            SELECT COUNT(*) AS n_scored,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY mean_similarity) AS median
            FROM m
        """), p).mappings().first()
        rows = conn.execute(text(f"""{head}
            SELECT * FROM m ORDER BY mean_similarity ASC, id LIMIT :limit
        """), p).mappings().all()
        arts = _articles(conn, scenario_id, [r["id"] for r in rows] + [r["nearest_id"] for r in rows
                                                                       if r["nearest_id"] is not None], thr)
    outliers = []
    for r in rows:
        art = arts.get(int(r["id"]))
        if art is None:
            continue
        near = arts.get(int(r["nearest_id"])) if r["nearest_id"] is not None else None
        outliers.append({**art, "mean_similarity": _round(r["mean_similarity"]), "k_used": int(r["k_used"]),
                         "nearest": ({"id": near["id"], "title": near["title"], "status": near["status"],
                                      "similarity": _round(r["nearest_similarity"])} if near else None)})
    return {
        "status": "ready", "scenario_id": scenario_id, "graph": info, "limit": int(limit),
        "n_scored": int(summary["n_scored"] or 0), "median_mean_similarity": _round(summary["median"]),
        "outliers": outliers,
    }


# ── 4. The neighbours of one article ─────────────────────────────────────────────────
@app.get("/user-scenarios/{scenario_id}/neighbours/article/{document_id}")
def get_article_neighbours(scenario_id: str, document_id: int) -> dict[str, Any]:
    """The article and its NEIGHBOURS_K nearest articles of the scenario, computed now and
    exactly, over every article of the scenario that has an embedding (no cap: one article
    against n is n distances): each with its similarity, decision, DOI and PMID."""
    _get_user_scenario_or_404(scenario_id)
    thr = _get_scenario_threshold(scenario_id)
    p = {"sid": scenario_id, "thr": thr, "cap": None, "doc": int(document_id), "k": NEIGHBOURS_K}
    with engine.connect() as conn:
        me = _articles(conn, scenario_id, [document_id], thr).get(int(document_id))
        if me is None:
            raise HTTPException(status_code=404, detail=say("Article not found in this scenario",
                                                            "Article non trouvé dans ce scénario"))
        n_without = int(conn.execute(text(f"""
            SELECT COUNT(*) FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
              AND NOT EXISTS (SELECT 1 FROM document_chunk c
                              WHERE c.document_id = d.id AND c.embedding IS NOT NULL)
        """), p).scalar() or 0)
        chunk = conn.execute(text("""
            SELECT c.id FROM document_chunk c
            WHERE c.document_id = :doc AND c.embedding IS NOT NULL
            ORDER BY (c.chunk_type = 'title_abstract') DESC, c.id
            LIMIT 1
        """), p).scalar()
        rows, n_compared = [], 0
        if chunk is not None:
            # The distances in a materialised CTE, sorted after: the ORDER BY can then never
            # be served by the approximate index on document_chunk.embedding.
            found = conn.execute(text(f"""
                WITH me AS (SELECT embedding AS emb FROM document_chunk WHERE id = :chunk),
                dist AS MATERIALIZED (
                    SELECT mm.id, ch.embedding <=> me.emb AS distance
                    FROM ({_members_sql(SCOPE_CORPUS, capped=False)}) mm
                    JOIN document_chunk ch ON ch.id = mm.chunk_id
                    CROSS JOIN me
                    WHERE mm.id <> :doc
                )
                SELECT id, 1 - distance AS similarity,
                       (SELECT COUNT(*) FROM dist WHERE distance <> 'NaN') AS n_compared
                FROM dist WHERE distance <> 'NaN'
                ORDER BY distance, id
                LIMIT :k
            """), {**p, "chunk": int(chunk)}).mappings().all()
            rows = list(found)
            n_compared = int(rows[0]["n_compared"]) if rows else 0
        arts = _articles(conn, scenario_id, [r["id"] for r in rows], thr)
    neighbours = [{**arts[int(r["id"])], "similarity": _round(r["similarity"]), "rank": i + 1}
                  for i, r in enumerate(rows) if int(r["id"]) in arts]
    return {"status": "ready", "scenario_id": scenario_id, "k": NEIGHBOURS_K, "article": me,
            "no_embedding": chunk is None, "n_compared": n_compared,
            "n_without_embedding": n_without, "neighbours": neighbours}
