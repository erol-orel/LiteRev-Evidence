"""Corpus statistics (the Stats tab's dashboard), full-text stats, maintenance.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Iterable

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text, bindparam

from .core import (_openai_pause_reason, _pause_after_llm_error, app, engine, logger, redact_keys,
                   require_api_key, visible_scenarios_sql, say)
from .documents import EmbeddingStopped, _embed_chunks_resilient
from .scenario_store import has_fulltext_chunk_sql, pending_embedding_sql
from .search import _DUP_ANY_IDS_SQL, _DUP_FLAG_UPDATE_SQL, _count_corpus_duplicates

# ─────────────────────────────────────────────────────────────────────────────
# Phase 2 Endpoints: Stats and Scenarios
# ─────────────────────────────────────────────────────────────────────────────

# Regroupement des sources en libellés canoniques pour les tableaux de bord. La
# colonne `source` accumule des variantes héritées (casse, anciens tags, valeurs
# vides) qui gonflaient le compteur « Sources » et fragmentaient les barres. On
# mappe les variantes connues vers les sources fédérées + « Préprints » ; toute
# autre source garde son nom réel (les valeurs vides → « Non précisé »).
def _canonical_source(s: str | None) -> str:
    t = (s or "").strip().lower()
    if not t:
        return "Non précisé"
    # Europe PMC en premier : la chaîne 'europepmc' contient 'pmc'.
    if "europepmc" in t or "europe_pmc" in t or "europe pmc" in t or t == "epmc":
        return "Europe PMC"
    if any(k in t for k in ("pubmed", "pmc", "medline", "ncbi", "entrez", "pmid")):
        return "PubMed"
    if "openalex" in t:
        return "OpenAlex"
    if "crossref" in t or "cross_ref" in t or "cross-ref" in t:
        return "Crossref"
    if any(k in t for k in ("medrxiv", "biorxiv", "arxiv", "preprint", "ssrn",
                            "chemrxiv", "research square", "researchsquare", "osf", "psyarxiv")):
        return "Préprints"
    if "semantic" in t or t == "s2":
        return "Semantic Scholar"
    # Source non fédérée : on garde le nom réel (nettoyé) plutôt que de tout
    # masquer derrière « Autre » - l'utilisateur veut voir TOUTES les sources.
    return (s or "").strip()


# ─────────────────────────────────────────────────────────────────────────────
# The years of the library, for the search page's year slider
# ─────────────────────────────────────────────────────────────────────────────
#: The plausible years of a document: earlier, or later than this year, is a parsing
#: accident, which the slider ignored anyway.
YEAR_BOUNDS_FLOOR = 1800
#: How long a read of the bounds is served from memory. A new oldest or newest year is a
#: rare event, and the slider only frames the search: ten minutes late is harmless.
YEAR_BOUNDS_TTL_S = 600.0
YEAR_BOUNDS_SQL = (
    "SELECT MIN(year) AS year_min, MAX(year) AS year_max FROM literature_document "
    f"WHERE year >= {YEAR_BOUNDS_FLOOR} AND year <= EXTRACT(YEAR FROM CURRENT_DATE)::int")
_YEAR_BOUNDS_CACHE: dict[str, Any] = {"at": None, "value": None}
_YEAR_BOUNDS_LOCK = threading.Lock()


@app.get("/corpus/year-bounds")
def get_corpus_year_bounds() -> dict[str, Any]:
    """The oldest and the newest year of the library: the two integers the search page's
    year slider needs, `{year_min, year_max}` (null on an empty library).

    They came from `/filters-options`, which every page opened: seven `SELECT DISTINCT`
    scans of the whole library for seven lists, six of which no screen read, 6 to 17 s
    and 141 KB per page open (audit A0-03, A4-12). Now ONE statement, which the index
    `ix_litdoc_year` answers from its two ends, and its answer is kept in memory for
    YEAR_BOUNDS_TTL_S."""
    now = time.monotonic()
    with _YEAR_BOUNDS_LOCK:
        at, value = _YEAR_BOUNDS_CACHE["at"], _YEAR_BOUNDS_CACHE["value"]
        if value is not None and at is not None and (now - at) < YEAR_BOUNDS_TTL_S:
            return dict(value)
    with engine.connect() as conn:
        row = conn.execute(text(YEAR_BOUNDS_SQL)).mappings().first()
    value = {"year_min": int(row["year_min"]) if row and row["year_min"] is not None else None,
             "year_max": int(row["year_max"]) if row and row["year_max"] is not None else None}
    with _YEAR_BOUNDS_LOCK:
        _YEAR_BOUNDS_CACHE.update(at=time.monotonic(), value=value)
    return dict(value)


# ─────────────────────────────────────────────────────────────────────────────
# The Stats tab: three library-wide payloads, kept in memory
# ─────────────────────────────────────────────────────────────────────────────
#: How long a dashboard payload is served from memory. Each of the three aggregates the
#: whole library: on production on 28 October, `/corpus/stats` took 4.3 s,
#: `/corpus/fulltext-stats` 44 s for 29 MB, `/corpus/stats/by-year/named` 40 s, and the
#: Stats tab asked all three again at each activation (audit A0-06, A4-14, A4-17, A7-22).
#: Figures that move by a few documents an hour: ten minutes late is harmless.
DASHBOARD_TTL_S = 600.0
#: How much longer an expired payload may still be served while ONE background read
#: replaces it, so that a visitor of a dashboard in use never waits for the scans. Older
#: than DASHBOARD_TTL_S + DASHBOARD_STALE_GRACE_S, it is never served: the next visitor
#: waits for a fresh one rather than reading figures of an hour ago.
DASHBOARD_STALE_GRACE_S = 600.0


class DashboardCache:
    """One payload per key, computed at most once at a time and kept DASHBOARD_TTL_S.

    - fresh: served from memory, no statement;
    - expired within the grace: served as it is while one background thread recomputes it;
    - absent or older: computed by the caller, under the key's lock, so that ten visitors
      opening the tab together cost one computation, not ten (the others wait and read it).

    `invalidate(keys)` drops payloads (all of them by default), for the writes that change
    the figures (corpus maintenance, a forced indexing): a computation of one of those keys
    already running when it is called does not store its answer, which may predate the
    write. A computation that fails stores nothing and raises to its caller (a background
    one is logged). The payloads are served as they are: read them, never change them."""

    def __init__(self, ttl_s: float = DASHBOARD_TTL_S, grace_s: float = DASHBOARD_STALE_GRACE_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_s, self.grace_s, self.clock = ttl_s, grace_s, clock
        self._guard = threading.Lock()
        self._entries: dict[str, tuple[float, Any]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._refreshing: set[str] = set()
        self._generations: dict[str, int] = {}

    def get(self, key: str, compute: Callable[[], Any]) -> Any:
        start_refresh = False
        with self._guard:
            entry = self._entries.get(key)
            age = None if entry is None else self.clock() - entry[0]
            if entry is not None and age < self.ttl_s:
                return entry[1]
            if entry is not None and age < self.ttl_s + self.grace_s:
                if key not in self._refreshing:
                    self._refreshing.add(key)
                    start_refresh = True
                stale = entry[1]
            else:
                stale = None
            lock = self._locks.setdefault(key, threading.Lock())
        if stale is not None:
            if start_refresh:
                try:
                    threading.Thread(target=self._refresh, args=(key, compute, lock),
                                     name=f"dashboard-{key}", daemon=True).start()
                except RuntimeError:          # no thread to be had: the next read retries
                    with self._guard:
                        self._refreshing.discard(key)
            return stale
        with lock:
            with self._guard:                 # computed by the caller this one waited for?
                entry = self._entries.get(key)
                if entry is not None and self.clock() - entry[0] < self.ttl_s:
                    return entry[1]
            return self._compute_and_store(key, compute)

    def invalidate(self, keys: Iterable[str] | None = None) -> None:
        with self._guard:
            # Every key ever asked has its lock, so a computation in flight is covered.
            for key in (set(self._locks) | set(self._entries)) if keys is None else set(keys):
                self._generations[key] = self._generations.get(key, 0) + 1
                self._entries.pop(key, None)

    def _compute_and_store(self, key: str, compute: Callable[[], Any]) -> Any:
        with self._guard:
            generation, started = self._generations.get(key, 0), self.clock()
        value = compute()
        with self._guard:
            if generation == self._generations.get(key, 0):
                self._entries[key] = (started, value)
        return value

    def _refresh(self, key: str, compute: Callable[[], Any], lock: threading.Lock) -> None:
        try:
            with lock:
                self._compute_and_store(key, compute)
        except Exception as e:                # noqa: BLE001 - the stale payload stays served
            logger.warning("dashboard %s: background refresh failed: %s", key, redact_keys(e)[:300])
        finally:
            with self._guard:
                self._refreshing.discard(key)


DASHBOARD_CACHE = DashboardCache()


def invalidate_dashboard(keys: Iterable[str] | None = None) -> None:
    """Drop the Stats tab's payloads (all three by default): the next read recomputes
    them. For the writes whose effect the tab must show at once: the maintenance panel and
    the indexing button refresh the tab when they finish."""
    DASHBOARD_CACHE.invalidate(keys)


def _computed_at() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


#: The three distributions of `/corpus/stats`, each of which its own index can answer
#: (`ix_litdoc_project_context`, `ix_litdoc_source`, `ix_litdoc_year`) without reading the
#: rows, which carry the abstracts and the extraction JSON: kept apart rather than folded
#: into one scan of those rows. The total is the sum of the first, so the separate count
#: of the whole library is gone.
CORPUS_STATS_SQL = {
    "by_project": "SELECT project_context AS k, COUNT(*) AS n FROM literature_document GROUP BY project_context",
    "by_source": "SELECT source AS k, COUNT(*) AS n FROM literature_document GROUP BY source",
    "by_year": ("SELECT year AS k, COUNT(*) AS n FROM literature_document "
                f"WHERE year >= {YEAR_BOUNDS_FLOOR} AND year <= EXTRACT(YEAR FROM CURRENT_DATE)::int "
                "GROUP BY year ORDER BY year DESC"),
}


def _compute_corpus_stats() -> dict[str, Any]:
    with engine.connect() as conn:
        rows = {name: conn.execute(text(sql)).mappings().all() for name, sql in CORPUS_STATS_SQL.items()}
        total_chunks = int(conn.execute(text("SELECT COUNT(*) FROM document_chunk")).scalar() or 0)
    by_project: dict[str, int] = {}
    for r in rows["by_project"]:
        key = r["k"] or "unassigned"
        by_project[key] = by_project.get(key, 0) + int(r["n"] or 0)
    # Par source CANONIQUE : les variantes héritées comptaient chacune comme une « source »
    # distincte, ce qui faussait le compteur et les barres.
    sources: dict[str, int] = {}
    for r in rows["by_source"]:
        key = _canonical_source(r["k"])
        sources[key] = sources.get(key, 0) + int(r["n"] or 0)
    return {
        "total_documents": sum(by_project.values()),
        "total_chunks": total_chunks,
        "by_project": by_project,
        "by_source": sources,
        "by_year": {int(r["k"]): int(r["n"] or 0) for r in rows["by_year"]},
        "computed_at": _computed_at(),
    }


@app.get("/corpus/stats")
def get_corpus_stats() -> dict[str, Any]:
    """Vue globale multi-projet du corpus : documents, morceaux, par projet, par source
    canonique, par année. Servie depuis la mémoire (DASHBOARD_TTL_S)."""
    return DASHBOARD_CACHE.get("stats", _compute_corpus_stats)


#: Per canonical source: the documents, and those whose full text we hold. One scan of the
#: library, the full text read on the stored flag `has_fulltext_chunk_sql` (kept by the
#: database's triggers on the chunks): the route joined every document to every one of its
#: chunks and counted DISTINCT ids over the product. The total of the library and of its
#: full texts are the sums of these rows, so they cost no statement of their own.
FULLTEXT_BY_SOURCE_SQL = f"""
    SELECT d.source, COUNT(*) AS total,
           COUNT(*) FILTER (WHERE {has_fulltext_chunk_sql('d')}) AS with_fulltext
    FROM literature_document d
    GROUP BY d.source
"""

#: The chunks, per type, in ONE scan (the route made four of the chunk table): how many,
#: how many carry their embedding, and how many the worker WILL embed. « En attente » is
#: exactly the worker's selector (`pending_embedding_sql`): a standard type, embeddable
#: content (> 20 characters), not yet quarantined (fewer than three failures). The « Autres »
#: types are never embedded, and the chunks the API refused for good are not waiting for
#: anything.
CHUNKS_BY_TYPE_SQL = f"""
    SELECT c.chunk_type, COUNT(*) AS n,
           COUNT(*) FILTER (WHERE c.embedding IS NOT NULL) AS embedded,
           COUNT(*) FILTER (WHERE {pending_embedding_sql('c')}) AS pending
    FROM document_chunk c
    GROUP BY c.chunk_type
"""


def _compute_fulltext_stats() -> dict[str, Any]:
    with engine.connect() as conn:
        by_source_rows = conn.execute(text(FULLTEXT_BY_SOURCE_SQL)).mappings().all()
        chunk_rows = conn.execute(text(CHUNKS_BY_TYPE_SQL)).mappings().all()
        # Doublons RÉELS calculés à la lecture (même clé d'identité que la dédup) : le badge
        # reflète la vérité même si aucun script n'a jamais posé is_duplicate. Tous projets
        # confondus, comme total_docs.
        duplicates = _count_corpus_duplicates(conn)

    # Couverture full-text agrégée par source CANONIQUE (mêmes regroupements que le tableau
    # de bord global, sinon variantes héritées dupliquées).
    _ft_by_source: dict[str, dict] = {}
    for r in by_source_rows:
        k = _canonical_source(r["source"])
        agg = _ft_by_source.setdefault(k, {"source": k, "total": 0, "with_fulltext": 0})
        agg["total"] += int(r["total"] or 0)
        agg["with_fulltext"] += int(r["with_fulltext"] or 0)
    ft_by_source = sorted(_ft_by_source.values(), key=lambda a: a["total"], reverse=True)
    for a in ft_by_source:
        a["abstract_only"] = a["total"] - a["with_fulltext"]
        a["fulltext_pct"] = round(a["with_fulltext"] / a["total"] * 100, 1) if a["total"] else 0
    total_docs = sum(a["total"] for a in ft_by_source)
    docs_with_fulltext = sum(a["with_fulltext"] for a in ft_by_source)

    # Répartition des chunks par type : 'fulltext_section' (texte intégral) vs
    # 'title_abstract' (résumé, ~1 par document) vs le reste.
    _ct = {r["chunk_type"]: int(r["n"] or 0) for r in chunk_rows}
    total_chunks = sum(_ct.values())
    chunks_with_embedding = sum(int(r["embedded"] or 0) for r in chunk_rows)
    chunks_pending = sum(int(r["pending"] or 0) for r in chunk_rows)
    fulltext_chunks = _ct.get("fulltext_section", 0)
    abstract_chunks = _ct.get("title_abstract", 0)
    other_chunks = max(0, total_chunks - fulltext_chunks - abstract_chunks)

    openai_key = os.getenv("OPENAI_API_KEY")
    hybrid_active = bool(openai_key) and chunks_with_embedding > 0
    return {
        "corpus": {
            "total_documents": total_docs,
            "docs_with_fulltext": docs_with_fulltext,
            "docs_abstract_only": total_docs - docs_with_fulltext,
            "fulltext_coverage_pct": round(docs_with_fulltext / total_docs * 100, 1) if total_docs else 0,
            "duplicates": duplicates,
            "unique_documents": max(0, total_docs - duplicates),
        },
        "chunks": {
            "total": total_chunks,
            "fulltext": fulltext_chunks,
            "abstract": abstract_chunks,
            "other": other_chunks,
        },
        "embeddings": {
            "total_chunks": total_chunks,
            "chunks_with_embedding": chunks_with_embedding,
            "chunks_pending": chunks_pending,
            "embedding_coverage_pct": round(chunks_with_embedding / total_chunks * 100, 1) if total_chunks else 0,
        },
        "hybrid_search": {
            "active": hybrid_active,
            "openai_key_present": bool(openai_key),
            "embeddings_available": chunks_with_embedding > 0,
            "mode": "hybrid" if hybrid_active else ("lexical_only" if not openai_key else "no_embeddings"),
            # `note` is written per reader (`get_fulltext_stats`): this payload is cached and
            # served to every language.
        },
        "by_source": ft_by_source,
        "computed_at": _computed_at(),
    }


@app.get("/corpus/fulltext-stats")
def get_fulltext_stats() -> dict[str, Any]:
    """Couverture textuelle de la bibliothèque : documents avec ou sans texte intégral, par
    source, les morceaux par type, l'indexation, le mode de recherche hybride.

    Une réponse de taille FIXE, quelle que soit la taille de la bibliothèque. Elle portait
    `sample_fulltext_docs`, jusqu'à 100 000 documents (titre, auteurs, DOI, URL) qu'aucun
    écran n'affichait : 29 Mo et 44 s à chaque ouverture de l'onglet Statistiques (audit
    A4-14, A0-06). La liste est retirée, les neuf lectures sont trois, et la réponse est
    servie depuis la mémoire (DASHBOARD_TTL_S). « Texte intégral » suit la règle commune
    (`has_fulltext_chunk_sql` : un morceau de texte intégral rangé, l'ancien type
    `full_text` compris), et non plus le seul type `fulltext_section`."""
    stats = DASHBOARD_CACHE.get("fulltext", _compute_fulltext_stats)
    hybrid = dict(stats.get("hybrid_search") or {})
    hybrid["note"] = (
        say("Hybrid mode on (pgvector cosine + BM25)",
            "Mode hybride actif (pgvector cosine + BM25)") if hybrid.get("active")
        else say("Lexical mode only: no OpenAI key, or no embeddings generated",
                 "Mode lexical uniquement : clé OpenAI absente ou embeddings non générés"))
    return {**stats, "hybrid_search": hybrid}


# ─── Les matrices du tableau de bord : par année, scénario x source, scénario x année ───
#: The year series of the library, with the duplicate filter of the two matrices (the
#: series counted duplicates while the matrices did not: audit A4-17).
LIBRARY_BY_YEAR_SQL = f"""
    SELECT year, COUNT(*) AS n
    FROM literature_document
    WHERE year >= {YEAR_BOUNDS_FLOOR} AND year <= EXTRACT(YEAR FROM CURRENT_DATE)::int
      AND is_duplicate IS NOT TRUE
    GROUP BY year ORDER BY year ASC
"""

#: Both matrices in ONE pass over the links of the existing scenarios: per (scenario,
#: source) the articles and those whose full text we hold (`per_source` = 1), per
#: (scenario, year) the articles (`per_source` = 0). The route made two joins of the whole
#: link table, one of them probing the chunks with a correlated EXISTS for every link
#: (40 s on production, audit A7-22); the full text is now the stored flag of the article
#: (`has_fulltext_chunk_sql`), read on the row the join already holds. The links of a
#: deleted scenario are left out here, the heatmap never showed them.
SCENARIO_MATRICES_SQL = f"""
    SELECT ars.scenario_id, d.source, d.year, GROUPING(d.year) AS per_source,
           COUNT(*) AS n, COUNT(*) FILTER (WHERE {has_fulltext_chunk_sql('d')}) AS n_fulltext,
           EXTRACT(YEAR FROM CURRENT_DATE)::int AS this_year
    FROM article_scenarios ars
    JOIN literature_document d ON d.id = ars.document_id
    WHERE d.is_duplicate IS NOT TRUE
      AND ars.scenario_id IN (SELECT id FROM user_scenarios)
    GROUP BY GROUPING SETS ((ars.scenario_id, d.source), (ars.scenario_id, d.year))
"""


def build_scenario_matrices(rows: Iterable[Any], names: dict[str, str]
                            ) -> tuple[dict[str, dict], dict[str, dict[str, int]]]:
    """The heatmap and the scenario x year matrix, from the rows of SCENARIO_MATRICES_SQL.

    - heatmap: `{scenario_id: {name, sources: {canonical source: {total, fulltext}}}}`,
      keyed by id, so that two scenarios of the same name stay two rows;
    - scenario x year: `{name: {year: count}}`, the years from 1800 to this year.

    A scenario without a name in `names` (deleted, or nameless) is left out of both. Pure."""
    heatmap: dict[str, dict] = {}
    scenario_year: dict[str, dict[str, int]] = {}
    for r in rows:
        sid = str(r["scenario_id"])
        name = names.get(sid)
        if not name:
            continue
        n = int(r["n"] or 0)
        if r["per_source"]:
            entry = heatmap.setdefault(sid, {"name": name, "sources": {}})
            cell = entry["sources"].setdefault(_canonical_source(r["source"]), {"total": 0, "fulltext": 0})
            cell["total"] += n
            cell["fulltext"] += int(r["n_fulltext"] or 0)
        elif r["year"] is not None and YEAR_BOUNDS_FLOOR <= int(r["year"]) <= int(r["this_year"]):
            yr = str(int(r["year"]))
            per_year = scenario_year.setdefault(name, {})
            per_year[yr] = per_year.get(yr, 0) + n
    return heatmap, scenario_year


def _compute_stats_by_year_named() -> dict[str, Any]:
    """The master key's payload, and the rows it was built from (`rows`, per scenario),
    from which a user key's own is built (`get_corpus_stats_by_year_named`)."""
    with engine.connect() as conn:
        rows_year = conn.execute(text(LIBRARY_BY_YEAR_SQL)).mappings().all()
        rows = [dict(r) for r in conn.execute(text(SCENARIO_MATRICES_SQL)).mappings().all()]
        names = {str(r["id"]): r["name"] for r in conn.execute(
            text("SELECT id, name FROM user_scenarios")).mappings().all()}
    heatmap, scenario_year = build_scenario_matrices(rows, names)
    return {
        "payload": {
            "by_year": {str(r["year"]): int(r["n"] or 0) for r in rows_year},
            "scenario_by_year": scenario_year,
            "heatmap_scenario_source": heatmap,
            "computed_at": _computed_at(),
        },
        "rows": rows,
    }


@app.get("/corpus/stats/by-year/named")
def get_corpus_stats_by_year_named(request: Request = None) -> dict[str, Any]:
    """La bibliothèque par année, et deux matrices : scénario x source (avec le texte
    intégral) et scénario x année, sous les noms des scénarios. Les trois comptent sans les
    doublons. Elle a absorbé `/corpus/stats/by-year`, que l'interface n'appelait qu'en
    repli de celle-ci. Servie depuis la mémoire (DASHBOARD_TTL_S).

    The library series is the shared library, the same for every key. The two matrices are
    per scenario: a user key receives its own scenarios' rows only, under their names read
    now (`visible_scenarios_sql`), rebuilt from the cached rows; the scenarios of the other
    users, and those of the master key, are not in its answer at all."""
    cached = DASHBOARD_CACHE.get("by_year_named", _compute_stats_by_year_named)
    visible, vparams = visible_scenarios_sql(request, owner="owner_user_id", id_column="id")
    if visible == "TRUE":
        return cached["payload"]
    with engine.connect() as conn:
        names = {str(r["id"]): r["name"] for r in conn.execute(
            text(f"SELECT id, name FROM user_scenarios WHERE {visible}"), vparams).mappings().all()}
    heatmap, scenario_year = build_scenario_matrices(
        (r for r in cached["rows"] if str(r["scenario_id"]) in names), names)
    return {**cached["payload"], "scenario_by_year": scenario_year,
            "heatmap_scenario_source": heatmap}


# ─── Endpoint : maintenance du corpus (purge doublons + normalisation chunks) ─
#: Les chunks « Autres » que la maintenance supprime ou reclasse : ni un résumé, ni un
#: texte intégral, ni un texte refusé. `fulltext_refused` n'en est pas : un « texte intégral »
#: qui n'était pas l'article, relabellisé par api/fulltext_check.py et gardé pour être
#: restauré. Compté parmi les « Autres », il serait reclassé en `fulltext_section` (et relu
#: à prix plein) ou supprimé.
NONSTD_CHUNKS_SQL = ("(chunk_type IS NULL OR chunk_type NOT IN ('title_abstract','fulltext_section',"
                     "'fulltext_refused'))")


class CorpusMaintenanceIn(BaseModel):
    dry_run: bool = True


@app.post("/admin/corpus-maintenance")
def corpus_maintenance(
    payload: CorpusMaintenanceIn | None = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Maintenance idempotente et RÉVERSIBLE du corpus (protégée par WRITE_API_KEY).

    Deux opérations, appliquées uniquement si dry_run=False :

      1. Doublons : l'ensemble traité est l'UNION des documents déjà marqués
         `is_duplicate = TRUE` et de ceux que la clé de contenu (DOI › external_id
         normalisé › titre long) désigne comme doublons. Les seconds ne sont PAS
         encore marqués, donc ils comptent aujourd'hui dans les statistiques et les
         listes : les marquer puis les supprimer FERA BAISSER les compteurs affichés
         (c'est le but ; le dry_run donne le nombre exact avant d'agir). Les lignes
         `article_scenarios` correspondantes sont supprimées explicitement (cette
         table n'a pas de FK, sinon orphelins) ; les chunks partent en CASCADE
         (document_chunk.document_id ON DELETE CASCADE).

      2. Chunks « Autres » (type non standard, types hérités ou NULL, jamais embeddés
         par le worker). Ils sont partitionnés en trois ensembles disjoints et les
         TROIS sont traités, aucun n'est laissé tel quel :
           - junk (< 20 car., jamais embeddable) → SUPPRIMÉ ;
           - redundant (≥ 20 car. mais texte déjà contenu dans le chunk
             `title_abstract` du même document) → SUPPRIMÉ, sans perte : le texte
             reste indexé via `title_abstract` ;
           - unique (≥ 20 car., contenu réellement supplémentaire) → RECLASSÉ en
             `'fulltext_section'` pour que le worker l'indexe.
         Après application il ne reste donc plus aucun chunk « Autres ». Le dry_run
         donne les trois compteurs séparément (`junk_to_delete`,
         `redundant_to_delete`, `unique_to_reclassify`) avant toute écriture.

    Sécurité : tout tourne dans UNE transaction (atomique) ; avant chaque
    suppression, les lignes concernées sont copiées dans des tables `_maint_bak_*`
    (restaurables). dry_run=True (défaut) ne fait que COMPTER - aucune écriture.
    """
    dry_run = True if payload is None else bool(payload.dry_run)
    from datetime import datetime, timezone
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    # Prédicat SQL des chunks « non standard » (NULL inclus : `NOT IN` seul rate NULL).
    # Ces chunks « Autres » (types hérités : 'full_text', 'title', 'abstract_section'…,
    # ou NULL) ne sont JAMAIS embeddés par le worker (qui ne traite que les deux types
    # standard) → ils restent « en attente » indéfiniment. On les partitionne en trois
    # ensembles DISJOINTS, tous sûrs (aucune perte de contenu, sauvegardés avant action) :
    NONSTD = NONSTD_CHUNKS_SQL
    # 1) junk : vide / inexploitable (< 20 car., jamais embeddable) → suppression.
    JUNK = f"{NONSTD} AND (content IS NULL OR length(btrim(content)) < 20)"
    # 2) redundant : fragment substantiel dont le TEXTE est déjà contenu dans le chunk
    #    title_abstract du même document (donc déjà indexé et cherchable) → suppression
    #    SÛRE (le contenu reste dans title_abstract, rien ne quitte l'index).
    _IN_TA = ("EXISTS (SELECT 1 FROM document_chunk ta "
              "WHERE ta.document_id = document_chunk.document_id "
              "AND ta.chunk_type = 'title_abstract' "
              "AND position(btrim(document_chunk.content) IN ta.content) > 0)")
    REDUNDANT = f"{NONSTD} AND content IS NOT NULL AND length(btrim(content)) >= 20 AND {_IN_TA}"
    # 3) unique : fragment substantiel dont le texte n'est PAS dans title_abstract (vrai
    #    contenu supplémentaire) → reclassé en 'fulltext_section' pour que le worker
    #    l'indexe (aucune perte). Après application : plus aucun chunk « Autres ».
    UNIQUE = f"{NONSTD} AND content IS NOT NULL AND length(btrim(content)) >= 20 AND NOT {_IN_TA}"

    report: dict[str, Any] = {
        "dry_run": dry_run,
        "duplicates": {},
        "legacy_chunks": {},
        "backups": [],
    }

    with engine.begin() as conn:
        has_ars = bool(conn.execute(
            text("SELECT to_regclass('public.article_scenarios')")
        ).scalar())

        # ── 1. DOUBLONS ────────────────────────────────────────────────────
        # Doublons = détectés à la lecture par la clé de contenu (DOI › external_id
        # normalisé › titre long) UNION ceux DÉJÀ marqués is_duplicate (script manuel /
        # historique) - on élargit le contrat existant, sans le remplacer. L'aperçu
        # (dry_run) COMPTE sans rien écrire ; à l'application on POSE d'abord is_duplicate
        # sur les doublons de contenu (idempotent), puis la sauvegarde + purge existantes
        # (WHERE is_duplicate IS TRUE) opèrent - le tout dans la même transaction atomique.
        dup_docs = conn.execute(text(
            f"SELECT COUNT(*) FROM ({_DUP_ANY_IDS_SQL}) x"
        )).scalar() or 0
        dup_chunks = conn.execute(text(
            f"SELECT COUNT(*) FROM document_chunk "
            f"WHERE document_id IN (SELECT id FROM ({_DUP_ANY_IDS_SQL}) x)"
        )).scalar() or 0
        dup_ars = 0
        if has_ars:
            dup_ars = conn.execute(text(
                f"SELECT COUNT(*) FROM article_scenarios "
                f"WHERE document_id IN (SELECT id FROM ({_DUP_ANY_IDS_SQL}) x)"
            )).scalar() or 0
        report["duplicates"] = {
            "documents": int(dup_docs),
            "chunks_cascade": int(dup_chunks),
            "article_scenarios": int(dup_ars),
        }
        if not dry_run and dup_docs:
            # Pose is_duplicate/canonical_id sur les doublons réels (idempotent) AVANT
            # la sauvegarde/purge, qui restent pilotées par is_duplicate IS TRUE.
            conn.execute(text(_DUP_FLAG_UPDATE_SQL))
            bak_docs, bak_chunks = f"_maint_bak_docs_{ts}", f"_maint_bak_chunks_{ts}"
            conn.execute(text(
                f'CREATE TABLE "{bak_docs}" AS '
                "SELECT * FROM literature_document WHERE is_duplicate IS TRUE"
            ))
            conn.execute(text(
                f'CREATE TABLE "{bak_chunks}" AS SELECT c.* FROM document_chunk c '
                "JOIN literature_document d ON d.id = c.document_id WHERE d.is_duplicate IS TRUE"
            ))
            report["backups"] += [bak_docs, bak_chunks]
            if has_ars:
                bak_ars = f"_maint_bak_ars_{ts}"
                conn.execute(text(
                    f'CREATE TABLE "{bak_ars}" AS SELECT a.* FROM article_scenarios a '
                    "JOIN literature_document d ON d.id = a.document_id WHERE d.is_duplicate IS TRUE"
                ))
                conn.execute(text(
                    "DELETE FROM article_scenarios WHERE document_id IN "
                    "(SELECT id FROM literature_document WHERE is_duplicate IS TRUE)"
                ))
                report["backups"].append(bak_ars)
            deleted = conn.execute(text(
                "DELETE FROM literature_document WHERE is_duplicate IS TRUE"
            )).rowcount  # chunks removed via ON DELETE CASCADE
            report["duplicates"]["deleted_documents"] = int(deleted)

        # ── 2. CHUNKS « AUTRES » (type non standard) ───────────────────────
        breakdown_rows = conn.execute(text(
            "SELECT COALESCE(chunk_type,'(null)') AS t, COUNT(*) AS n, "
            "COUNT(*) FILTER (WHERE embedding IS NOT NULL) AS embedded "
            f"FROM document_chunk WHERE {NONSTD} GROUP BY chunk_type ORDER BY n DESC"
        )).mappings().all()
        junk = conn.execute(text(f"SELECT COUNT(*) FROM document_chunk WHERE {JUNK}")).scalar() or 0
        redundant = conn.execute(text(f"SELECT COUNT(*) FROM document_chunk WHERE {REDUNDANT}")).scalar() or 0
        uniq = conn.execute(text(f"SELECT COUNT(*) FROM document_chunk WHERE {UNIQUE}")).scalar() or 0
        report["legacy_chunks"] = {
            "breakdown": [
                {"chunk_type": r["t"], "count": int(r["n"]), "embedded": int(r["embedded"])}
                for r in breakdown_rows
            ],
            "junk_to_delete": int(junk),
            "redundant_to_delete": int(redundant),      # already covered by title_abstract
            "unique_to_reclassify": int(uniq),          # real content → fulltext_section (indexed)
        }
        if not dry_run:
            # Delete junk + redundant (each backed up first); order is irrelevant - the
            # three sets are disjoint and none touches title_abstract chunks.
            for label, pred in (("junkchunks", JUNK), ("redundantchunks", REDUNDANT)):
                n = conn.execute(text(f"SELECT COUNT(*) FROM document_chunk WHERE {pred}")).scalar() or 0
                if n:
                    bak = f"_maint_bak_{label}_{ts}"
                    conn.execute(text(f'CREATE TABLE "{bak}" AS SELECT * FROM document_chunk WHERE {pred}'))
                    conn.execute(text(f"DELETE FROM document_chunk WHERE {pred}"))
                    report["backups"].append(bak)
            report["legacy_chunks"]["deleted_junk"] = int(junk)
            report["legacy_chunks"]["deleted_redundant"] = int(redundant)
            reclassified = conn.execute(text(
                f"UPDATE document_chunk SET chunk_type='fulltext_section' WHERE {UNIQUE}"
            )).rowcount
            report["legacy_chunks"]["reclassified"] = int(reclassified)

    if not dry_run:
        # Committed: documents and chunks left the library, the panel refreshes the tab.
        invalidate_dashboard()
    return report


@app.post("/admin/embed-pending")
def embed_pending_chunks(limit: int = 200, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Force l'indexation (embedding) des chunks « en attente » - à la demande, avec
    EXACTEMENT le sélecteur du worker d'arrière-plan. Vide immédiatement le petit
    reliquat sans attendre le cycle de 30 s. Traite au plus `limit` chunks (synchrone) ;
    renvoie le nombre embeddé et le reliquat restant.

    En pause, la réponse dit LAQUELLE (`reason`) : le panneau annonçait « quota OpenAI »
    pour toute pause, y compris celle d'un EMBEDDING_MODEL que le fournisseur refuse (404),
    et l'opérateur attendait un quota qui n'était pas en cause. Un arrêt en cours de route
    garde sa cause dans `error`."""
    openai_key = os.getenv("OPENAI_API_KEY")
    if not openai_key:
        raise HTTPException(status_code=503, detail=say("No OpenAI key is configured on this server",
                                                        "Clé OpenAI non configurée"))
    reason = _openai_pause_reason("embedding")
    if reason:
        return {"embedded": 0, "remaining": None, "cooldown": True, "reason": redact_keys(reason)}

    # Sélecteur IDENTIQUE au worker (schema_boot) et au compteur « en attente » :
    # `pending_embedding_sql`, écrit une fois. Le title_abstract est embeddé pour TOUS les
    # documents, texte intégral compris (l'ancienne exception « couvert par ses sections »
    # a été retirée).
    ELIGIBLE = pending_embedding_sql("c")

    from llm_usage import MeteredOpenAI as _OAI
    client = _OAI(api_key=openai_key, timeout=90.0)

    with engine.connect() as conn:
        rows = conn.execute(text(
            f"SELECT c.id, c.content FROM document_chunk c WHERE {ELIGIBLE} "
            "ORDER BY c.chunk_type DESC, c.id LIMIT :lim"
        ), {"lim": max(1, min(int(limit), 2000))}).mappings().fetchall()

    # Chemin résilient IDENTIQUE au worker : troncature par tokens + repli chunk par
    # chunk sur un lot empoisonné (ne se bloque plus sur un contenu que l'API refuse).
    embedded, failed, error = 0, [], None
    try:
        embedded, failed = _embed_chunks_resilient(client, list(rows))
    except EmbeddingStopped as stop:              # quota, panne, configuration : rien n'est compté
        _pause_after_llm_error(stop.cause, role="embedding")
        embedded, failed, error = stop.embedded, stop.failed, redact_keys(stop.cause)
    if failed:
        with engine.begin() as cu:
            cu.execute(
                text("UPDATE document_chunk SET embedding_attempts = "
                     "COALESCE(embedding_attempts,0)+1 WHERE id IN :ids")
                .bindparams(bindparam("ids", expanding=True)),
                {"ids": failed},
            )

    with engine.connect() as conn:
        remaining = conn.execute(text(
            f"SELECT COUNT(*) FROM document_chunk c WHERE {ELIGIBLE}"
        )).scalar() or 0
    # The indexing figures moved, and the button refreshes the tab when it is done.
    invalidate_dashboard(["fulltext"])

    out: dict[str, Any] = {"embedded": int(embedded), "remaining": int(remaining)}
    if failed:
        out["quarantined"] = len(failed)
    if error:
        out["error"] = error
    return out


# ── The owner's overview of the library (10 December 2026) ───────────────────
# The Library page counted the whole library, 2.58 million records of which a quarter belong to an
# existing review, and its coverage bars said "14 %" of reading cards when every relevant paper of
# every review had its card. What the owner needs is what the reviews read: their relevant papers
# (above each review's threshold or kept by hand, never excluded nor a duplicate), counted once
# however many reviews share them, and where each stands, the reading card, the full text, and
# for each review what still waits and why; then the library itself, and the automatic work.

def library_overview_sql() -> str:
    """One statement: the relevant papers of every existing review, their flags read ONCE a paper
    (`docs`), then counted over all the reviews together (`scenario_id` NULL, each paper once) and
    per review. The reading card is done (`pico_done_sql` and nothing to redo), to do
    (`pico_todo_sql`), or neither (no abstract to read); the full text is held, settled with none
    (`fulltext_settled_sql`), never looked for, or waiting for another attempt. PURE."""
    from .enrichment import pico_done_sql, pico_todo_sql
    from .scenario_store import fulltext_settled_sql, scenario_scope_sql, scenario_threshold_chosen_sql
    gate = scenario_scope_sql("relevant", doc="ld", link="asn", sid="asn.scenario_id")
    settled = fulltext_settled_sql("ld")
    held = has_fulltext_chunk_sql("ld")
    flags = ", ".join([
        f"({pico_done_sql('ld')} AND NOT {pico_todo_sql('ld')}) AS card_done",
        f"({pico_todo_sql('ld')}) AS card_todo",
        f"({held}) AS ft_held",
        f"(NOT {held} AND {settled}) AS ft_none",
        f"(NOT {settled} AND ld.fulltext_checked_at IS NULL) AS ft_never",
        f"(NOT {settled} AND ld.fulltext_checked_at IS NOT NULL) AS ft_retry",
    ])
    sums = """COUNT(*) AS relevant,
               COUNT(*) FILTER (WHERE x.card_done) AS card_done,
               COUNT(*) FILTER (WHERE x.card_todo) AS card_todo,
               COUNT(*) FILTER (WHERE x.ft_held) AS ft_held,
               COUNT(*) FILTER (WHERE x.ft_none) AS ft_none,
               COUNT(*) FILTER (WHERE x.ft_never) AS ft_never,
               COUNT(*) FILTER (WHERE x.ft_retry) AS ft_retry"""
    return f"""
        WITH rel AS MATERIALIZED (
            SELECT asn.scenario_id, asn.document_id
            FROM article_scenarios asn
            JOIN literature_document ld ON ld.id = asn.document_id
            WHERE asn.scenario_id IN (SELECT id FROM user_scenarios)
              AND ({gate})
        ), docs AS MATERIALIZED (
            SELECT ld.id, {flags}
            FROM (SELECT DISTINCT document_id FROM rel) r
            JOIN literature_document ld ON ld.id = r.document_id
        )
        SELECT NULL::text AS scenario_id, NULL::boolean AS chosen, {sums}
        FROM docs x
        UNION ALL
        SELECT rel.scenario_id, {scenario_threshold_chosen_sql('rel.scenario_id')} AS chosen, {sums}
        FROM rel JOIN docs x ON x.id = rel.document_id
        GROUP BY rel.scenario_id
    """


#: The library itself: its records, those an existing review holds, and the links that name a
#: review that no longer exists.
LIBRARY_SHAPE_SQL = """
    SELECT (SELECT COUNT(*) FROM literature_document) AS documents,
           (SELECT COUNT(DISTINCT document_id) FROM article_scenarios
             WHERE scenario_id IN (SELECT id FROM user_scenarios)) AS in_a_review,
           (SELECT COUNT(*) FROM article_scenarios
             WHERE scenario_id NOT IN (SELECT id FROM user_scenarios)) AS links_to_no_review,
           (SELECT COUNT(*) FROM user_scenarios) AS reviews
"""

_COUNTS = ("relevant", "card_done", "card_todo", "ft_held", "ft_none", "ft_never", "ft_retry")


def shape_overview(rows: Iterable[Any], names: dict[str, str]) -> dict[str, Any]:
    """The payload's `relevant` (all the reviews together, each paper once) and `reviews` (each
    review with a paper still waiting: a reading card to write, a full text never looked for or
    to try again), from the rows of `library_overview_sql`. A review is said to wait for its
    threshold when none was chosen. PURE."""
    def counts(r: Any) -> dict[str, int]:
        return {k: int(r[k] or 0) for k in _COUNTS}
    total = {k: 0 for k in _COUNTS}
    reviews = []
    for r in rows:
        if r["scenario_id"] is None:
            total = counts(r)
            continue
        c = counts(r)
        if c["card_todo"] or c["ft_never"] or c["ft_retry"]:
            sid = str(r["scenario_id"])
            reviews.append({"scenario_id": sid, "name": names.get(sid) or sid,
                            "threshold_chosen": bool(r["chosen"]), **c})
    reviews.sort(key=lambda x: (-x["ft_never"], -x["card_todo"], -x["ft_retry"], x["name"]))
    total["card_unreadable"] = max(0, total["relevant"] - total["card_done"] - total["card_todo"])
    return {"relevant": total, "reviews": reviews}


def _compute_library_overview() -> dict[str, Any]:
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL jit = off"))
        rows = [dict(r) for r in conn.execute(text(library_overview_sql())).mappings().all()]
        shape = dict(conn.execute(text(LIBRARY_SHAPE_SQL)).mappings().first() or {})
        pending = int(conn.execute(text(
            f"SELECT COUNT(*) FROM document_chunk c WHERE {pending_embedding_sql('c')}")).scalar() or 0)
        names = {str(r["id"]): r["name"] for r in conn.execute(
            text("SELECT id, name FROM user_scenarios")).mappings().all()}
    documents, in_a_review = int(shape.get("documents") or 0), int(shape.get("in_a_review") or 0)
    return {
        **shape_overview(rows, names),
        "library": {"documents": documents, "in_a_review": in_a_review,
                    "in_no_review": max(0, documents - in_a_review),
                    "links_to_no_review": int(shape.get("links_to_no_review") or 0),
                    "reviews": int(shape.get("reviews") or 0),
                    "chunks_pending_embedding": pending},
        "computed_at": _computed_at(),
    }


@app.get("/library/overview")
def get_library_overview() -> dict[str, Any]:
    """The owner's overview of the library (the master key's only, like the maintenance): the
    relevant papers of every review, each counted once, with their reading cards and full texts,
    the reviews where something still waits and why, the library's records and the links that
    name no review, and the automatic work on the full texts (its last pass since the start, its
    pace). Served from memory (DASHBOARD_TTL_S): about 15 s to compute on production."""
    from .pipeline import (FULLTEXT_BACKFILL_EVERY_S, FULLTEXT_BACKFILL_PER_PASS,
                           FULLTEXT_RECHECK_NOT_FOUND_DAYS, fulltext_backfill_last_pass)
    stats = DASHBOARD_CACHE.get("overview", _compute_library_overview)
    return {**stats, "fulltext_worker": {"last_pass": fulltext_backfill_last_pass(),
                                         "every_s": FULLTEXT_BACKFILL_EVERY_S,
                                         "per_pass": FULLTEXT_BACKFILL_PER_PASS,
                                         "recheck_after_days": FULLTEXT_RECHECK_NOT_FOUND_DAYS}}
