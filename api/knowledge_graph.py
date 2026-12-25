"""Semantic similarity knowledge graph of a scenario corpus.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any

from fastapi import Depends, Query
from sqlalchemy import text

from .core import (_openai_pause_reason, _pause_after_llm_error, app, engine, logger, require_api_key,
                   require_api_key_if_refresh, TwoLanguageError)
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404,
                             relevance_order_sql, relevant_gate_tail_sql, screening_status_sql)
from .clustering import _load_viz_cache, _save_viz_cache
from .pico_map import ARTICLES_ARE_DATA
from llm_usage import LLMTruncated, ProviderWatch, is_transient_llm_error
from llm_usage import json_content as _json_content
from llm_usage import model_for as _model

# ─── KNOWLEDGE GRAPH (réseau de similarité sémantique) ───────────────────────
#
# The articles of the relevant set as nodes, each linked to its k nearest neighbours by
# the cosine of their embeddings.
#
# A link used to join every pair of drawn articles at cosine >= 0.35. The drawn articles
# are the most relevant ones of a single topic, so nearly every pair passed: 400 nodes and
# about 80,000 links, one connected component, the same degree for every node, and "hub
# articles" that were the first five by relevance. A nearest-neighbour graph says
# something about each article whatever the corpus's overall cosine level: these are the
# k articles it is most like. The positions come from a force layout of those links,
# computed here once, seeded by the similarity itself, so the drawing is the same at every
# opening and two articles side by side are linked or share neighbours.

#: Plafond de nœuds du graphe. La similarité est calculée par une matrice n × n : 1 000
#: nœuds font un million de paires, ce qui tient ; 20 000 en font quatre cents millions,
#: ce qui ne tient pas. `max_nodes` était un paramètre de requête sans borne.
_KG_MAX_NODES = int(os.getenv("KG_MAX_NODES", "1000") or 1000)
#: Articles drawn by default: the route's default and the graph the cache holds.
KG_DEFAULT_NODES = 400
#: Links per article (the `k` of the k nearest neighbours): the default, and the bound of
#: the query parameter. The cache keeps every article's KG_MAX_K nearest neighbours, so
#: any k up to it is served from the cache without reading a vector again.
KG_DEFAULT_K = 5
KG_MAX_K = 15
#: The payload's version. A graph cached under another one (the all-pairs graph, without
#: positions) is computed again rather than served.
KG_VERSION = 2
#: Hub articles listed: the most connected by weighted degree.
KG_HUBS = 5


def _kg_neighbours(sim: Any, k_max: int) -> tuple[Any, Any]:
    """Each row's `k_max` nearest neighbours: (indices, cosines), both n × k, the nearest
    first, ties broken by the lower index so the answer does not depend on the sort. The
    diagonal (an article and itself) is never a neighbour. Fewer columns when n - 1 < k_max."""
    import numpy as np
    n = sim.shape[0]
    k = max(0, min(int(k_max), n - 1))
    if k == 0:
        return np.zeros((n, 0), dtype=np.int64), np.zeros((n, 0), dtype=np.float32)
    s = np.array(sim, dtype=np.float32, copy=True)
    np.fill_diagonal(s, -np.inf)
    if k < n - 1:
        cand = np.argpartition(-s, k - 1, axis=1)[:, :k]
    else:                                              # everyone else; the diagonal sorts last
        cand = np.argsort(-s, axis=1, kind="stable")[:, :k]
    cand = np.sort(cand, axis=1)                       # lower index first among equals
    w = np.take_along_axis(s, cand, axis=1)
    order = np.argsort(-w, axis=1, kind="stable")
    return np.take_along_axis(cand, order, axis=1), np.take_along_axis(w, order, axis=1)


def _kg_pairs(knn_idx: list[list[int]], knn_w: list[list[float]], k: int,
              floor: float = 0.0) -> list[tuple[int, int, float]]:
    """The links at `k`: i and j are linked when one is among the other's k nearest
    neighbours (and their cosine reaches `floor`), each pair once, as (i, j, cosine) with
    i < j, sorted. At most n × k links, whatever the corpus."""
    seen: dict[tuple[int, int], float] = {}
    for i, (row, ws) in enumerate(zip(knn_idx, knn_w, strict=True)):
        for j, w in zip(row[:k], ws[:k], strict=True):
            if w < floor or i == j:
                continue
            seen[(min(i, j), max(i, j))] = float(w)
    return [(i, j, w) for (i, j), w in sorted(seen.items())]


def _kg_layout_iterations(n: int) -> int:
    """A few hundred passes up to 400 nodes; fewer above, where each pass costs n²."""
    return int(max(100, min(300, 300 * 400 / max(n, 1))))


def _kg_layout(sim: Any, pairs: list[tuple[int, int, float]], iterations: int | None = None) -> Any:
    """Positions in the unit square, n × 2, by a force layout (Fruchterman-Reingold) of the
    links: linked articles pull together, every pair pushes apart, a weak pull to the centre
    keeps separate pieces in sight.

    DETERMINISTIC: no random start. The start is the classical multidimensional scaling of
    the cosine matrix (its two leading eigenvectors, signs fixed), so similar articles
    already start side by side and the same corpus always gives the same drawing."""
    import numpy as np
    n = sim.shape[0]
    if n == 0:
        return np.zeros((0, 2))
    if n == 1:
        return np.array([[0.5, 0.5]])
    g = np.asarray(sim, dtype=np.float64)
    g = g - g.mean(axis=0, keepdims=True) - g.mean(axis=1, keepdims=True) + g.mean()
    vals, vecs = np.linalg.eigh(g)
    pos = vecs[:, -2:][:, ::-1] * np.sqrt(np.clip(vals[-2:][::-1], 1e-12, None))
    for c in range(2):                                 # an eigenvector's sign is arbitrary
        if pos[int(np.argmax(np.abs(pos[:, c]))), c] < 0:
            pos[:, c] *= -1
    span = pos.max(axis=0) - pos.min(axis=0)
    span[span == 0] = 1.0
    pos = (pos - pos.min(axis=0)) / span
    # Identical vectors would start on one point and never part: a fixed tiny offset.
    pos = pos + (np.arange(n)[:, None] * np.array([0.6180339887, 0.7548776662]) % 1.0) * 1e-3
    pos = pos.astype(np.float32)

    if pairs:
        src = np.array([p[0] for p in pairs], dtype=np.int64)
        dst = np.array([p[1] for p in pairs], dtype=np.int64)
        wts = np.array([max(p[2], 0.05) for p in pairs], dtype=np.float32)[:, None]
    ideal = np.float32(1.0 / np.sqrt(n))               # the ideal link length in a unit square
    iters = _kg_layout_iterations(n) if iterations is None else max(1, int(iterations))
    temp = 0.1
    cool = temp / (iters + 1)
    ideal2 = ideal * ideal
    for _ in range(iters):
        # Repulsion k²/d along each pair, summed for each node without an n × n × 2 array:
        # sum_j (k²/d²)(x_i - x_j) = x_i · rowsum - (R @ x), d² by the expansion |x|² + |y|² - 2x·y.
        sq = (pos * pos).sum(axis=1)
        d2 = sq[:, None] + sq[None, :] - np.float32(2.0) * (pos @ pos.T)
        np.maximum(d2, np.float32(1e-6), out=d2)
        rep = ideal2 / d2
        np.fill_diagonal(rep, 0.0)
        disp = pos * rep.sum(axis=1)[:, None] - rep @ pos
        if pairs:                                                                 # attraction d²/k
            e = pos[src] - pos[dst]
            f = e * (np.sqrt((e * e).sum(axis=1)) / ideal)[:, None] * wts
            for c in range(2):
                disp[:, c] += np.bincount(dst, f[:, c], n) - np.bincount(src, f[:, c], n)
        disp -= (pos - np.float32(0.5)) * np.float32(2.0)                           # the centre
        length = np.sqrt((disp * disp).sum(axis=-1))[:, None]
        length[length == 0] = 1.0
        pos = pos + disp / length * np.minimum(length, np.float32(temp))
        temp -= cool
    span = pos.max(axis=0) - pos.min(axis=0)
    span[span == 0] = 1.0
    return (pos - pos.min(axis=0)) / span


def _kg_empty(scenario_id: str, min_similarity: float, n_total: int, k: int,
              counts: dict | None, max_nodes: int | None) -> dict[str, Any]:
    """The full payload's shape with nothing in it: the interface and the scripts read
    n_nodes/n_edges/n_clusters without a special case."""
    return _kg_select({"version": KG_VERSION, "scenario_id": scenario_id, "nodes": [],
                       "_knn": {"k_max": KG_MAX_K, "idx": [], "w": []},
                       **_kg_counts(n_total, 0, counts, max_nodes)}, k, min_similarity)


def _kg_counts(n_total: int, n_drawn: int, counts: dict | None, max_nodes: int | None) -> dict[str, Any]:
    """What the graph draws of what: `n_relevant` articles pass the gate, `n_total` of them
    can be drawn (an abstract and an embedding), `n_not_drawable` cannot (and
    `n_included_not_drawable` of those were included by hand), `n_capped` could be but the
    `max_nodes` cap left them out."""
    c = counts or {}
    relevant = int(c.get("relevant", n_total) or 0)
    return {"n_total": int(n_total), "n_relevant": relevant,
            "n_not_drawable": max(0, relevant - int(n_total)),
            "n_included_not_drawable": int(c.get("included_not_drawable", 0) or 0),
            "n_capped": max(0, int(n_total) - int(n_drawn)),
            "max_nodes": int(max_nodes) if max_nodes is not None else None}


def _build_knowledge_graph(
    scenario_id: str,
    rows: list,
    min_similarity: float,
    n_total: int,
    *,
    k: int = KG_DEFAULT_K,
    counts: dict | None = None,
    max_nodes: int | None = None,
) -> dict[str, Any]:
    """
    Construit le graphe de similarité à partir d'articles + embeddings.

    Nœuds = articles, posés par une disposition de forces (`_kg_layout`) ; arêtes = les k
    plus proches voisins de chaque article (cosinus), symétrisées et dédoublonnées ;
    `min_similarity` est un plancher optionnel sur ces liens (0 : aucun). Le résultat porte
    aussi les KG_MAX_K plus proches voisins de chaque article (`_knn`) : `_kg_select` en
    tire le graphe d'un autre k sans relire un seul vecteur. Les groupes (couleurs) ne sont
    PAS calculés ici : ils viennent de l'onglet Clusters, au moment de servir (`_kg_overlay`).
    `n_total` = articles dessinables (résumé + embedding) ; `counts` détaille le reste.
    """
    import numpy as np

    nodes_data = []
    vectors = []
    for r in rows:
        try:
            # Le littéral pgvector, « [0.1,0.2,...] », lu par numpy en float32 (comme le
            # clustering) : la liste de flottants Python construite par expression régulière
            # coûtait le tiers du calcul. Les mêmes float32 (tests/test_the_heavy_reads_read_once.py).
            emb = np.fromstring(str(r["emb_str"]).strip().strip("[]"), sep=",", dtype=np.float32)
        except Exception:
            continue
        if len(emb) == 0 or (vectors and len(emb) != len(vectors[0])):
            continue
        title = r["title"] or ""
        get = r.get
        nodes_data.append({
            "id": r["id"],
            "title": title[:80] + ("..." if len(title) > 80 else ""),
            "year": r["year"],
            "journal": r["journal"],
            "design": r["design"],
            "quality": float(r["quality_score"] or 0),
            "doi": get("doi") or None,
            "pmid": (str(get("pmid")).strip() or None) if get("pmid") is not None else None,
            "screening_status": get("screening_status") or None,
        })
        vectors.append(emb)

    if not nodes_data:
        return _kg_empty(scenario_id, min_similarity, n_total, k, counts, max_nodes)

    embeddings = np.array(vectors)
    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
    norms[norms == 0] = 1
    embeddings_norm = embeddings / norms
    sim = embeddings_norm @ embeddings_norm.T

    knn_idx, knn_w = _kg_neighbours(sim, KG_MAX_K)
    idx_rows = knn_idx.tolist()
    w_rows = [[round(float(w), 3) for w in row] for row in knn_w]
    # The positions are those of the default k, without a floor: the same drawing at every
    # slider position, so an article does not jump when the number of links changes.
    pos = _kg_layout(sim, _kg_pairs(idx_rows, w_rows, KG_DEFAULT_K))
    for nd, (x, y) in zip(nodes_data, pos.tolist(), strict=True):
        nd["x"] = round(float(x), 4)
        nd["y"] = round(float(y), 4)

    base = {"version": KG_VERSION, "scenario_id": scenario_id, "layout": "force",
            "nodes": nodes_data, "_knn": {"k_max": KG_MAX_K, "idx": idx_rows, "w": w_rows},
            **_kg_counts(n_total, len(nodes_data), counts, max_nodes)}
    return _kg_select(base, k, min_similarity)


def _kg_select(base: dict[str, Any], k: int = KG_DEFAULT_K, min_similarity: float = 0.0) -> dict[str, Any]:
    """The graph at `k` links per article (and a cosine floor), from a payload carrying its
    nearest neighbours (`_knn`): the links, each node's degree and weighted degree
    (`strength`, the sum of its links' cosines), the hub articles by weighted degree. A new
    dict; the nodes are copies, so the cached payload is never altered. No group yet: every
    node is in none (-1) until `_kg_overlay` reads the Clusters tab's."""
    knn = base.get("_knn") or {}
    k_max = int(knn.get("k_max") or KG_MAX_K)
    k = max(1, min(int(k), k_max))
    floor = max(0.0, min(float(min_similarity), 1.0))
    nodes = [{**nd, "cluster": -1, "degree": 0, "strength": 0.0} for nd in base.get("nodes") or []]
    pairs = _kg_pairs(knn.get("idx") or [], knn.get("w") or [], k, floor) if nodes else []
    strength = [0.0] * len(nodes)
    edges = []
    for i, j, w in pairs:
        nodes[i]["degree"] += 1
        nodes[j]["degree"] += 1
        strength[i] += w
        strength[j] += w
        edges.append({"source": nodes[i]["id"], "target": nodes[j]["id"], "weight": round(w, 3)})
    for nd, s in zip(nodes, strength, strict=True):
        nd["strength"] = round(s, 3)
    # Hub articles: the most connected by weighted degree; equal ones in relevance order.
    hubs = [nodes[i]["id"] for i in sorted(range(len(nodes)), key=lambda i: (-strength[i], i))
            if strength[i] > 0][:KG_HUBS]
    out = {key: v for key, v in base.items() if key not in ("nodes", "edges", "clusters")}
    out.update({"version": KG_VERSION, "k": k, "k_max": k_max, "min_similarity": floor,
                "n_nodes": len(nodes), "n_edges": len(edges), "n_clusters": 0, "n_ungrouped": len(nodes),
                "nodes": nodes, "edges": edges, "clusters": [], "hubs": hubs,
                "groups": {"source": None, "stale": False, "built_at": None}})
    return out


def _kg_apply_status(payload: dict[str, Any], status: dict[int, str | None]) -> None:
    """Each node's screening status in this review as it is NOW, not when the graph was
    cached: a decision taken from the graph's panel, or elsewhere, shows at the next read."""
    for nd in payload.get("nodes") or []:
        if nd["id"] in status:
            nd["screening_status"] = status[nd["id"]]


def _kg_apply_groups(payload: dict[str, Any], membership: list[dict], *,
                     built_at: str | None = None, stale: bool = False) -> None:
    """The colours of the graph are the groups of the Clusters tab, read from its cache.

    The groups used to be the connected components of the graph: one, on a topical corpus,
    labelled by the three most frequent title words. Now a node takes the cluster the
    Clusters tab put it in, under that tab's name and key words. A node the clustering left
    unclustered (its noise group), did not reach (its cap), or that has no clustering at
    all is in no group (-1); so is a node whose cluster has no other drawn member: a group
    of one is not a group. `membership` rows carry `id`, `cid`, `noise`, `name`, `words`."""
    from collections import Counter
    nodes = payload.get("nodes") or []
    drawn = {nd["id"] for nd in nodes}
    of: dict[int, int] = {}
    info: dict[int, dict] = {}
    for m in membership:
        if m.get("id") not in drawn or m.get("cid") is None or m.get("noise") or int(m["cid"]) < 0:
            continue
        cid = int(m["cid"])
        of[m["id"]] = cid
        info.setdefault(cid, {"name": m.get("name"), "words": list(m.get("words") or [])})
    size = Counter(of.values())
    members: dict[int, list[dict]] = {}
    for nd in nodes:
        cid = of.get(nd["id"], -1)
        nd["cluster"] = cid if size.get(cid, 0) >= 2 else -1
        if nd["cluster"] >= 0:
            members.setdefault(cid, []).append(nd)
    clusters = []
    for cid, ms in sorted(members.items(), key=lambda x: (-len(x[1]), x[0])):
        words = [str(w) for w in info[cid]["words"] if w][:3]
        clusters.append({
            "id": cid,
            "size": len(ms),
            "name": info[cid]["name"] or None,
            "label": ", ".join(words),
            "years": sorted({m["year"] for m in ms if m["year"]}),
            "designs": sorted({m["design"] for m in ms if m["design"] and m["design"] != "unknown"}),
            "top_articles": [m["title"] for m in sorted(ms, key=lambda x: -x["quality"])[:3]],
        })
    payload["clusters"] = clusters
    payload["n_clusters"] = len(clusters)
    payload["n_ungrouped"] = sum(1 for nd in nodes if nd["cluster"] < 0)
    payload["groups"] = {"source": "clustering" if membership else None,
                         "stale": bool(stale) if membership else False,
                         "built_at": built_at if membership else None}


def _kg_overlay(scenario_id: str, payload: dict[str, Any]) -> None:
    """What changes without the graph changing, read at every serving: the screening
    status of the drawn articles and their groups in the Clusters tab's cache (only the
    drawn ids are read out of it, not its megabytes of points). Never raises: without the
    database the graph is served as it was computed."""
    ids = [int(nd["id"]) for nd in payload.get("nodes") or []]
    if not ids:
        _kg_apply_groups(payload, [])
        return
    from .clustering import _VIZ_COLS, VIZ_CACHE_TTL_S
    from .scenario_store import is_stale
    _jc, _at = _VIZ_COLS["clustering"]
    try:
        with engine.connect() as conn:
            status = {int(r[0]): r[1] for r in conn.execute(text(f"""
                SELECT ars.document_id, {screening_status_sql('d', 'ars')}
                FROM article_scenarios ars
                WHERE ars.scenario_id = :sid AND ars.document_id = ANY(:ids)
            """), {"sid": scenario_id, "ids": ids}).all()}
            rows = conn.execute(text(f"""
                SELECT pid AS id, (c->>'cluster_id')::int AS cid,
                       COALESCE((c->>'is_noise')::boolean, FALSE) AS noise,
                       c->>'cluster_name' AS name, c->'top_words' AS words,
                       s.{_at} AS at, s.corpus_moved_at AS moved
                FROM scenario_settings s
                CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(s.{_jc}->'clusters') = 'array'
                                                             THEN s.{_jc}->'clusters' ELSE '[]'::jsonb END) c
                CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(c->'points') = 'array'
                                                             THEN c->'points' ELSE '[]'::jsonb END) p
                CROSS JOIN LATERAL (SELECT CASE WHEN (p->>'id') ~ '^[0-9]+$'
                                                THEN (p->>'id')::bigint END AS pid) q
                WHERE s.scenario_id = :sid AND q.pid = ANY(:ids)
            """), {"sid": scenario_id, "ids": ids}).mappings().all()
    except Exception as _e:                               # noqa: BLE001 - the graph is still served
        logger.warning(f"Graphe de similarité {scenario_id}: statut et groupes non lus: {_e}")
        _kg_apply_groups(payload, [])
        return
    _kg_apply_status(payload, status)
    at = rows[0]["at"] if rows else None
    if at is not None:
        from datetime import datetime as _dt, timezone as _tz
        _ts = at if at.tzinfo else at.replace(tzinfo=_tz.utc)
        if (_dt.now(_tz.utc) - _ts).total_seconds() >= VIZ_CACHE_TTL_S:
            rows = []                                     # the Clusters tab would not show it either
    membership = [{"id": int(r["id"]), "cid": r["cid"], "noise": bool(r["noise"]), "name": r["name"],
                   "words": r["words"] if isinstance(r["words"], list) else []} for r in rows]
    _kg_apply_groups(payload, membership,
                     built_at=at.isoformat() if (rows and at is not None) else None,
                     stale=bool(rows) and is_stale(at, rows[0]["moved"]))


# SQL partagé : un embedding par article, les plus PERTINENTS d'abord. Le tri se faisait
# sur quality_score : les 400 nœuds dessinés n'étaient donc pas les 400 que l'utilisateur
# obtient en triant son corpus par pertinence, alors que le sous-titre annonce « les N
# articles les plus pertinents ».
#
# L'ordre est celui de l'application, par la fonction partagée (`relevance_order_sql`).
# Il était `COALESCE(rerank, similarité, 0)`, qui compare deux échelles qui n'ont rien de
# commun : un article non reranké à 0.50 de cosinus passait devant un article reranké à
# 0.40, alors que l'onglet Corpus, l'export et les extractions classent le second avant.
# Les colonnes que l'ordre lit sont reprises sous leur nom, et l'ordre est appliqué à
# `sub` comme document ET comme lien.
#
# Construit À L'APPEL, et non une fois à l'import : l'ordre lit l'interrupteur du
# cross-encoder (`relevance_order_sql`), et une constante de module l'aurait figé à ce
# qu'il valait au démarrage. Le graphe aurait alors continué de classer sur un score
# éteint jusqu'au prochain redémarrage, et aucun test n'aurait pu l'éprouver dans les deux
# états. Le coût est une mise en forme de chaîne par appel, sur une requête qui lit
# ensuite des milliers d'embeddings.
def _kg_node_sql() -> str:
    # UN passage par article, choisi sur son id : le résumé (`title_abstract`) d'abord, le
    # premier autre passage porteur d'un vecteur à défaut, comme avant. Le vecteur n'est lu,
    # et converti en texte, que pour les `max_nodes` articles retenus : la requête joignait
    # CHAQUE passage de chaque article pertinent et convertissait chacun de leurs vecteurs
    # en texte avant le DISTINCT ON (audit A5-19), 0,62 s sur 12 000 passages en local.
    # The DOI and the PMID travel with the node: the panel links to the article.
    return f"""
    SELECT top.*, ch.embedding::text AS emb_str
    FROM (
        SELECT * FROM (
            SELECT d.id, d.title, d.year, d.journal, d.study_design, d.quality_score,
                   d.citation_count, d.doi, d.pmid::text AS pmid, pick.chunk_id,
                   {screening_status_sql('d', 'ars')} AS screening_status,
                   ars.rerank_score, ars.similarity_score,
                   COALESCE((d.pico_json->>'study_design'), d.study_design, 'unknown') AS design
            FROM literature_document d
            {{join}}
            CROSS JOIN LATERAL (
                SELECT c.id AS chunk_id
                FROM document_chunk c
                WHERE c.document_id = d.id AND c.embedding IS NOT NULL
                ORDER BY (c.chunk_type = 'title_abstract') DESC, c.id
                LIMIT 1
            ) pick
            WHERE {{where}}
              AND d.is_duplicate IS NOT TRUE
              AND d.abstract IS NOT NULL
        ) sub
        ORDER BY {relevance_order_sql('sub', 'sub')}
        LIMIT :max_nodes
    ) top
    JOIN document_chunk ch ON ch.id = top.chunk_id
    ORDER BY {relevance_order_sql('top', 'top')}
"""


def _compute_user_kg(scenario_id: str, max_nodes: int = KG_DEFAULT_NODES, min_similarity: float = 0.0,
                     k: int = KG_DEFAULT_K) -> dict[str, Any]:
    """Calcul du knowledge graph d'un scénario utilisateur (un seul endroit, réutilisé
    par l'endpoint ET le précalcul).

    Fonction INTERNE, comme son nom le dit. Le décorateur @app.get était posé ici, si
    bien que l'endpoint appelait le calcul et que `get_user_scenario_knowledge_graph`,
    qui porte le 404 et le cache, n'était jamais routé ni appelé : un identifiant de
    scénario inexistant recevait un graphe vide bien formé, que l'onglet affichait comme
    « ce corpus n'a pas de graphe », et CHAQUE affichage recalculait tout (5,2 s et
    3,9 Mo sur un scénario de 9 389 articles).

    Les bornes de `max_nodes`, `k` et `min_similarity` sont aussi appliquées ICI : la
    matrice est de taille n × n, et un appelant direct ne doit pas pouvoir la faire exploser.

    Two statements besides the threshold: the drawn articles, and one count of what the
    graph does not draw (relevant, drawable, included by hand but not drawable)."""
    max_nodes = max(10, min(int(max_nodes), _KG_MAX_NODES))
    min_similarity = max(0.0, min(float(min_similarity), 1.0))
    k = max(1, min(int(k), KG_MAX_K))
    # Le graphe porte sur le SOUS-ENSEMBLE PERTINENT (≥ seuil sémantique OU inclus
    # manuellement ; jamais les exclus), PAS sur tout le corpus - même définition que
    # corpus_above et l'Assistant RAG.
    _thr = _get_scenario_threshold(scenario_id)
    _gate = relevant_gate_tail_sql('d', 'ars', ':thr')
    sql = _kg_node_sql().format(
        join="JOIN article_scenarios ars ON ars.document_id = d.id",
        where="ars.scenario_id = :sid AND " + _gate,
    )
    with engine.connect() as conn:
        rows = conn.execute(text(sql), {"sid": scenario_id, "max_nodes": max_nodes, "thr": _thr}).mappings().all()
        c = conn.execute(text(f"""
            SELECT COUNT(*) AS relevant,
                   COUNT(*) FILTER (WHERE drawable) AS drawable,
                   COUNT(*) FILTER (WHERE included AND NOT drawable) AS included_not_drawable
            FROM (
                SELECT (d.abstract IS NOT NULL AND EXISTS (
                            SELECT 1 FROM document_chunk c
                            WHERE c.document_id = d.id AND c.embedding IS NOT NULL)) AS drawable,
                       COALESCE({screening_status_sql('d', 'ars')} = 'included', FALSE) AS included
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id
                WHERE ars.scenario_id = :sid
                  AND d.is_duplicate IS NOT TRUE
                  AND {_gate}
            ) x
        """), {"sid": scenario_id, "thr": _thr}).mappings().first() or {}
    counts = {"relevant": int(c.get("relevant") or 0),
              "included_not_drawable": int(c.get("included_not_drawable") or 0)}
    return _build_knowledge_graph(scenario_id, rows, min_similarity, int(c.get("drawable") or 0),
                                  k=k, counts=counts, max_nodes=max_nodes)


def _precompute_user_kg(scenario_id: str, concepts: bool = True) -> None:
    """Précalcule + met en cache (DB) le knowledge graph aux paramètres par défaut, et la
    carte des concepts à partir de ce qui est déjà en base (l'annotation LLM des articles
    sans concepts est faite par le pipeline complet, qui suit). `concepts=False`: the caller
    computes the concept map itself right after (the pipeline's step), which computed it
    twice."""
    try:
        _save_viz_cache(scenario_id, "kg", _compute_user_kg(scenario_id))
    except Exception as _e:
        logger.warning(f"Précalcul KG {scenario_id}: {_e}")
    if concepts:
        _precompute_concept_graph(scenario_id, extract=False)


def _kg_cache_usable(cached: dict | None) -> bool:
    """A cached graph serves every k when it is of this version, carries its neighbours,
    and describes the current corpus (a graph costs seconds to recompute, never a model)."""
    return (isinstance(cached, dict) and cached.get("version") == KG_VERSION
            and isinstance(cached.get("_knn"), dict) and not cached.get("stale"))


@app.get("/user-scenarios/{scenario_id}/knowledge-graph")
def get_user_scenario_knowledge_graph(
    scenario_id: str,
    # Bornés : `max_nodes` alimente une matrice n × n. Un GET avec max_nodes=20000
    # allouait des gigaoctets dans le processus de l'API, et comme la route n'était pas
    # celle qui cache, le travail était refait à chaque appel.
    max_nodes: int = Query(KG_DEFAULT_NODES, ge=10, le=_KG_MAX_NODES),
    # A floor on the links, kept for the callers that sent the old cut-off: a link is one of
    # an article's k nearest neighbours AND reaches this cosine. 0 by default: no floor.
    min_similarity: float = Query(0.0, ge=0.0, le=1.0),
    # Links per article: each article is linked to its k nearest neighbours.
    k: int = Query(KG_DEFAULT_K, ge=1, le=KG_MAX_K),
) -> dict[str, Any]:
    """Graphe de similarité d'un scénario utilisateur : chaque article relié à ses k plus
    proches voisins. Le cache (aux `max_nodes` par défaut) sert TOUS les k ; le statut de
    screening et les groupes de l'onglet Clusters sont relus à chaque appel."""
    _get_user_scenario_or_404(scenario_id)
    base = None
    if max_nodes == KG_DEFAULT_NODES:
        cached = _load_viz_cache(scenario_id, "kg")
        if _kg_cache_usable(cached):
            base = cached
    if base is None:
        base = _compute_user_kg(scenario_id, max_nodes)
        if max_nodes == KG_DEFAULT_NODES:
            _save_viz_cache(scenario_id, "kg", base)
    kg = _kg_select(base, k, min_similarity)
    kg.pop("_knn", None)                     # the neighbours behind every k stay in the cache
    _kg_overlay(scenario_id, kg)
    return kg


# ─── CONCEPT GRAPH (carte des concepts du corpus) ─────────────────────────────
#
# Le graphe de similarité ci-dessus relie des ARTICLES : il répète l'onglet clustering
# sous une forme moins lisible (une boule de nœuds). Le graphe de concepts relie ce dont
# les articles PARLENT : pathogènes, vecteurs, hôtes, populations, expositions,
# interventions, issues (extraits du PICO et normalisés par le LLM, une fois par article,
# dans les deux langues), lieux (pays ISO2), devis d'étude et cadres (métadonnées).
# Un nœud = un concept typé, sa taille = son nombre d'articles ; une arête = deux
# concepts de types différents cités par un même article, son poids = le nombre de ces
# articles. Chaque nœud et chaque arête renvoie à ses articles. Le graphe signale aussi
# les triplets les plus documentés (sujet, exposition/intervention, issue), les lacunes
# (paires attendues sans aucun article) et les concepts portés par les articles de la
# dernière année du corpus.

CONCEPT_TYPES = ("pathogen", "vector", "host", "population", "exposure", "intervention",
                 "outcome", "method", "place", "design", "setting", "topic")
# Types que le LLM attribue (les autres viennent des champs structurés).
_LLM_CONCEPT_TYPES = ("pathogen", "vector", "host", "population", "exposure", "intervention",
                      "outcome", "method", "place")
# 2 : fusion singulier/pluriel et « patients with X » dans _concept_key. Invalide les
# CARTES en cache (elles portent les nœuds fragmentés) ; les concepts par article
# (concepts_json) sont réutilisés tels quels, donc aucune ré-extraction LLM.
CONCEPTS_VERSION = 2
# Articles transportés par nœud et par arête. Ce n'est PAS un plafond d'extraction (le
# `count` d'un nœud porte sur tout le corpus) mais la taille de la charge utile envoyée au
# navigateur ; l'interface dit combien elle en liste sur combien.
ARTICLES_PER_NODE = 40
ARTICLES_PER_EDGE = 20
# Plafond d'articles normalisés par le LLM en une passe (8 par appel).
# Aucun plafond par défaut : les concepts sont normalisés pour TOUS les articles
# pertinents, une seule fois par article (cache `concepts_json`), donc le coût est ponctuel
# et incrémental. CONCEPT_MAX_ARTICLES > 0 en pose un pour une passe (secours budgétaire).
CONCEPT_MAX_ARTICLES = int(os.getenv("CONCEPT_MAX_ARTICLES", "0") or 0)
# 8 par appel : à 15, la réponse (huit concepts bilingues par article) frôlait son plafond
# de 4 000 jetons, et une réponse coupée faisait perdre le lot entier.
_CONCEPT_BATCH = 8
_CONCEPT_WORKERS = 6
# Le résumé est envoyé EN PLUS du PICO, et non plus seulement à défaut, coupé à 900 : une
# issue énoncée au-delà ne pouvait pas entrer dans l'index, qui sert aussi au filtrage.
_CONCEPT_ABSTRACT_CHARS = 3000

# Vocabulaire des devis d'étude (repli sans LLM et normalisation des champs libres).
# L'ordre compte : « systematic review » avant « review », « randomi » avant « cohort ».
_DESIGN_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("systematic_review", ("systematic review", "meta-analy", "meta analy", "revue systématique",
                           "méta-analyse", "scoping review", "umbrella review")),
    ("rct", ("randomi", "rct", "essai contrôlé", "controlled trial")),
    ("cohort", ("cohort", "cohorte", "longitudinal", "prospective", "retrospective")),
    ("case_control", ("case-control", "case control", "cas-témoin", "cas témoin")),
    ("cross_sectional", ("cross-sectional", "cross sectional", "transversal", "survey", "enquête",
                         "prevalence study", "seroprevalence", "séroprévalence")),
    ("case_report", ("case report", "case series", "cas clinique", "série de cas")),
    ("modelling", ("model", "modél", "simulation", "forecast", "prédiction", "prediction",
                   "machine learning", "deep learning")),
    ("surveillance", ("surveillance", "outbreak", "épidémie", "epidemiological report", "notification")),
    ("laboratory", ("in vitro", "laborator", "experimental", "genomic", "phylogen", "sequencing",
                    "entomolog", "vector competence")),
    ("qualitative", ("qualitative", "interview", "focus group")),
    ("review", ("review", "revue", "narrative", "overview", "editorial", "commentary", "guideline",
                "recommandation", "recommendation")),
)
_DESIGN_LABELS = {
    "systematic_review": {"en": "systematic review / meta-analysis", "fr": "revue systématique / méta-analyse"},
    "rct": {"en": "randomised trial", "fr": "essai randomisé"},
    "cohort": {"en": "cohort study", "fr": "étude de cohorte"},
    "case_control": {"en": "case-control study", "fr": "étude cas-témoins"},
    "cross_sectional": {"en": "cross-sectional study", "fr": "étude transversale"},
    "case_report": {"en": "case report / series", "fr": "cas clinique / série de cas"},
    "modelling": {"en": "modelling study", "fr": "étude de modélisation"},
    "surveillance": {"en": "surveillance / outbreak report", "fr": "surveillance / rapport d'épidémie"},
    "laboratory": {"en": "laboratory / experimental study", "fr": "étude de laboratoire / expérimentale"},
    "qualitative": {"en": "qualitative study", "fr": "étude qualitative"},
    "review": {"en": "review / guidance", "fr": "revue / recommandation"},
}
#: The settings an article can name: the metadata pass's words (`icu` among them, for an
#: article read before) and those of the reading card (api/pico_map.SETTINGS).
_SETTING_LABELS = {
    "hospital": {"en": "hospital", "fr": "hôpital"},
    "prehospital": {"en": "prehospital", "fr": "préhospitalier"},
    "community": {"en": "community", "fr": "communauté"},
    "primary_care": {"en": "primary care", "fr": "soins primaires"},
    "icu": {"en": "intensive care", "fr": "soins intensifs"},
    "laboratory": {"en": "laboratory", "fr": "laboratoire"},
    "household": {"en": "household", "fr": "foyer"},
    "school": {"en": "school", "fr": "école"},
    "workplace": {"en": "workplace", "fr": "lieu de travail"},
    "farm": {"en": "farm", "fr": "élevage"},
    "market": {"en": "market", "fr": "marché"},
    "wildlife": {"en": "wildlife", "fr": "faune sauvage"},
}
# Mots-clés MeSH « check tags » sans valeur pour une carte de concepts.
_TOPIC_STOP = {
    "humans", "human", "male", "female", "animals", "animal", "adult", "adults", "aged",
    "middle aged", "young adult", "aged, 80 and over", "child", "children", "child, preschool",
    "infant", "infant, newborn", "adolescent", "adolescents", "article", "review", "humain", "homme",
    "femme", "adulte", "enfant",
}


def _normalise_design(raw: str | None) -> str | None:
    """Ramène un devis en texte libre (PICO, métadonnées, colonne) à la petite liste ci-dessus."""
    s = (raw or "").strip().lower()
    if not s or s in ("unknown", "non précisé", "not specified", "n/a", "na", "none", "null", "other"):
        return None
    for key, needles in _DESIGN_RULES:
        if any(n in s for n in needles):
            return key
    return None


# Terminaisons qui ne sont PAS des marques de pluriel en anglais médical : les toucher
# casserait « analysis », « virus », « sepsis », « bias », « abscess »…
_NOT_PLURAL_ENDINGS = ("ss", "us", "is", "as", "os")


# Mots en -s / -es / -ies qui SONT déjà au singulier, ou invariables : latin et grec
# médicaux, et genres d'arthropodes. Sans cette liste, « case report / series » devenait
# « case report / sery » et le genre « Aedes » devenait « aede ». Aucune fusion fausse,
# mais des clés absurdes que le prochain lecteur prendrait pour un bug. À compléter quand
# une clé bizarre apparaît.
_INVARIANT_S_WORDS = frozenset({
    "series", "species", "facies", "caries", "scabies", "rabies", "ascites",
    "herpes", "diabetes", "measles", "mumps", "feces", "faeces", "adnexa",
    "aedes", "anopheles", "bacteroides", "salmonelles",
})


def _singularise(word: str) -> str:
    """Singulier approximatif d'un mot anglais, pour la CLÉ de fusion uniquement.

    Volontairement grossier et conservateur : il vaut mieux rater une fusion que d'en
    inventer une. Un mot trop court ou terminé par une des formes ci-dessus est laissé
    tel quel. Le résultat n'est jamais affiché, seulement comparé, donc « diabetes » qui
    devient « diabete » ne gêne personne tant que la transformation est la MÊME partout."""
    if len(word) < 4 or word in _INVARIANT_S_WORDS:
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith(_NOT_PLURAL_ENDINGS):
        return word
    return word[:-1] if word.endswith("s") else word


# Tournures de cohorte : « patients with X » et « X » désignent la même population.
_COHORT_PREFIXES = (
    "patients with ", "patient with ", "adults with ", "adult with ",
    "children with ", "child with ", "subjects with ", "subject with ",
    "individuals with ", "individual with ", "people with ", "person with ",
    "cases of ", "case of ",
)


def _concept_key(label: str) -> str:
    """Clé de fusion d'un libellé : minuscules, espaces normalisés, ponctuation finale ôtée,
    tournure de cohorte retirée, puis chaque mot mis au singulier.

    Sans le singulier, « arterial calcification » et « arterial calcifications » vivaient
    en deux nœuds : le graphe était fragmenté et CHAQUE compte sous-estimé, ce qui est
    pire qu'un graphe pauvre parce que les chiffres avaient l'air justes.

    Ce que cette fonction ne fait PAS, délibérément : rapprocher des SYNONYMES.
    « arterial calcification » et « vascular calcification » restent deux concepts. Les
    fusionner demanderait un dictionnaire de synonymes, c'est-à-dire une affirmation
    sémantique sur le domaine, pas une normalisation de surface ; et une fusion fausse
    est invisible une fois faite."""
    s = re.sub(r"\s+", " ", (label or "").strip().strip(".;,:")).lower()
    for pref in _COHORT_PREFIXES:
        if s.startswith(pref) and len(s) > len(pref) + 2:
            s = s[len(pref):]
            break
    return " ".join(_singularise(w) for w in s.split(" ") if w)


def _best_label(key, votes: dict, fallback: dict, merged_votes: dict | None = None) -> dict:
    """La graphie la PLUS EMPLOYÉE pour ce concept, à égalité la plus courte.

    Départage déterministe (fréquence, longueur, ordre alphabétique) : deux calculs du
    même corpus doivent donner exactement le même graphe, sinon les copies d'écran d'une
    présentation ne correspondent plus à ce qui s'affiche.

    `merged_votes`: the spellings of the keys a reviewer merged into this concept
    (`apply_synonyms`), read only when no article names the concept itself, as the concept
    table's reads do (`concept_table.BEST_LABEL_SQL`)."""
    c = votes.get(key) or (merged_votes or {}).get(key)
    if not c:
        return fallback.get(key, {"en": key[1], "fr": key[1]})
    en, fr = sorted(c.items(), key=lambda kv: (-kv[1], len(kv[0][0]), kv[0][0]))[0][0]
    return {"en": en, "fr": fr or en}


def _iso2(code: Any) -> str | None:
    s = str(code or "").strip().upper()
    return s if re.fullmatch(r"[A-Z]{2}", s) and s not in ("NA", "XX", "ZZ") else None


#: Where a concept of an article comes from: the AI annotation (`concepts_json`), the
#: structured fields (country, study design, setting), or the author keywords. Stored with
#: each row of the concept table (api/concept_table.py).
CONCEPT_SOURCES = ("annotation", "fields", "keywords")


def _article_concepts(row: dict) -> list[tuple[str, str, dict]]:
    """Concepts typés d'un article : (type, clé, libellés {en, fr}). Combine les concepts
    normalisés par le LLM (`concepts_json`), les champs structurés (pays, devis, cadre) et
    les mots-clés. Pur."""
    return [(t, k, lab) for t, k, lab, _src in _article_concepts_sourced(row)]


def _article_concepts_sourced(row: dict) -> list[tuple[str, str, dict, str]]:
    """`_article_concepts` with the source of each concept (CONCEPT_SOURCES): the one
    reading of an article's concepts, for the map and for the concept table. The first
    source to name a concept keeps it, the annotation first. Pure."""
    out: dict[tuple[str, str], tuple[dict, str]] = {}

    def add(t: str, en: str | None, fr: str | None = None, source: str = "annotation"):
        if t not in CONCEPT_TYPES:
            return
        key = (en or "").strip() if t == "place" else _concept_key(en or "")   # a place IS its ISO2 code
        if not key or len(key) < 2 or len(key) > 60:
            return
        out.setdefault((t, key), ({"en": (en or "").strip(), "fr": (fr or en or "").strip()}, source))

    cj = row.get("concepts_json")
    if isinstance(cj, str):
        try:
            cj = json.loads(cj)
        except Exception:
            cj = None
    if isinstance(cj, dict):
        for c in cj.get("concepts") or []:
            if not isinstance(c, dict):
                continue
            t = str(c.get("t") or "").strip().lower()
            if t == "place":
                code = _iso2(c.get("en"))
                if code:
                    add("place", code, code)
                continue
            add(t, c.get("en"), c.get("fr"))

    # Champs structurés : lieu (ISO2), devis, cadre - indépendants du LLM.
    mj = row.get("metadata_json")
    if isinstance(mj, str):
        try:
            mj = json.loads(mj)
        except Exception:
            mj = None
    mj = mj if isinstance(mj, dict) else {}
    pj = row.get("pico_json")
    if isinstance(pj, str):
        try:
            pj = json.loads(pj)
        except Exception:
            pj = None
    pj = pj if isinstance(pj, dict) else {}

    # The reading card (pico_json.study_card) says where the data were collected and in what
    # setting; the metadata pass said it of an article read before.
    card = pj.get("study_card") if isinstance(pj.get("study_card"), dict) else {}
    card_countries = card.get("countries") if isinstance(card.get("countries"), list) else []
    for code in (row.get("country"), mj.get("country"), *card_countries):
        c2 = _iso2(code)
        if c2:
            add("place", c2, c2, "fields")
    design = (_normalise_design(pj.get("study_design")) or _normalise_design(mj.get("study_type"))
              or _normalise_design(row.get("study_design")))
    if design:
        add("design", _DESIGN_LABELS[design]["en"], _DESIGN_LABELS[design]["fr"], "fields")
    setting = str(card.get("setting") or mj.get("setting") or "").strip().lower().replace(" ", "_")
    if setting in _SETTING_LABELS:
        add("setting", _SETTING_LABELS[setting]["en"], _SETTING_LABELS[setting]["fr"], "fields")

    kw = row.get("keywords")
    if isinstance(kw, list):
        parts = [str(k) for k in kw]
    else:
        parts = re.split(r"[;,|]", str(kw or ""))
    n_topics = 0
    for p in parts:
        term = re.sub(r"\s+", " ", p.strip().strip("*").lower())
        if not term or term in _TOPIC_STOP or len(term) < 3 or len(term.split()) > 4:
            continue
        add("topic", term, term, "keywords")
        n_topics += 1
        if n_topics >= 8:
            break
    return [(t, k, lab, src) for (t, k), (lab, src) in out.items()]


def apply_synonyms(concepts: list[tuple[str, str, dict]],
                   synonyms: dict[tuple[str, str], str] | None) -> list[tuple[str, str, dict, bool]]:
    """An article's concepts (`_article_concepts`) as a scenario reads them: each key a
    reviewer merged is read as its target (api/concept_table.py, `scenario_synonyms`).
    (type, key, labels, own): `own` is false for a merged key, whose spelling names the
    target only when nothing else does. Pure."""
    syn = synonyms or {}
    return [(t, syn.get((t, k), k), lab, (t, k) not in syn) for t, k, lab in concepts]


def _build_concept_graph(rows: list[dict], *, max_nodes: int = 60, min_edge: int | None = None,
                         n_total: int | None = None,
                         full_articles: bool = False,
                         synonyms: dict[tuple[str, str], str] | None = None) -> dict[str, Any]:
    """Construit la carte des concepts à partir des lignes d'articles (pur, testé hors base).

    `rows` : dicts {id, title, year, quality, doi, pmid, country, study_design, pico_json,
    metadata_json, keywords, concepts_json, similarity}, déjà limités au sous-ensemble
    pertinent du scénario, triés par pertinence décroissante.

    `full_articles=True` : les noeuds portent TOUS leurs articles, sans le plafond
    d'affichage. Réservé à l'EXPORT : la charge utile servie à l'interface reste plafonnée
    (elle ne sert qu'à peupler un panneau), mais un fichier exporté qui s'arrêterait à 40
    articles sur un concept qui en compte 1 200 serait un échantillon silencieux, ce que ce
    projet n'autorise nulle part.

    `synonyms`: the scenario's merges ({(type, from_key): to_key}, `apply_synonyms`): a
    merged key is counted as its target, as in every read of the concept table.

    The gaps are those of the one rule of the application (`concept_gaps.is_gap`), among
    the subjects, exposures and interventions drawn against the outcomes drawn, checked
    against the titles and abstracts read here."""
    from collections import Counter, defaultdict

    from .concept_gaps import is_gap  # lazy: concept_gaps is loaded after this module

    n_articles = len(rows)
    n_total = n_articles if n_total is None else int(n_total)
    small = n_articles < 30
    if min_edge is None:
        min_edge = 1 if small else 2
    min_count = 1 if small else 2

    per_article: dict[int, set[tuple[str, str]]] = {}
    # Plusieurs graphies tombent maintenant sur la même clé (singulier/pluriel, « patients
    # with X »). Le libellé AFFICHÉ est celui que le plus d'articles emploient, et non
    # celui du premier article rencontré : un nœud « arterial calcification » qui
    # s'afficherait « arterial calcifications » aurait l'air d'un bug.
    label_votes: dict[tuple[str, str], Counter] = {}
    merged_votes: dict[tuple[str, str], Counter] = {}
    labels: dict[tuple[str, str], dict] = {}
    count: Counter = Counter()
    n_with_concepts = 0
    years = [int(r["year"]) for r in rows if r.get("year")]
    latest_year = max(years) if years else None
    for r in rows:
        cs = _article_concepts(r)
        if any(t in _LLM_CONCEPT_TYPES and t != "place" for t, _, _ in cs):
            n_with_concepts += 1
        keys = set()
        for t, k, lab, own in apply_synonyms(cs, synonyms):
            keys.add((t, k))
            labels.setdefault((t, k), lab)
            (label_votes if own else merged_votes).setdefault((t, k), Counter())[
                (str(lab.get("en") or ""), str(lab.get("fr") or ""))] += 1
        per_article[int(r["id"])] = keys
        count.update(keys)

    # Sélection des nœuds : chaque type présent garde ses 3 meilleurs, le reste au rang global.
    ranked = [k for k, c in count.most_common() if c >= min_count]
    chosen: list[tuple[str, str]] = []
    per_type_taken: Counter = Counter()
    for k in ranked:
        if per_type_taken[k[0]] < 3:
            chosen.append(k)
            per_type_taken[k[0]] += 1
    for k in ranked:
        if len(chosen) >= max_nodes:
            break
        if k not in chosen:
            chosen.append(k)
    chosen = chosen[:max(max_nodes, len([k for k in chosen if per_type_taken[k[0]]]))]
    chosen_set = set(chosen)
    node_id = {k: i for i, k in enumerate(chosen)}

    # Articles par nœud (ordre de pertinence = ordre des lignes) et arêtes inter-types.
    node_articles: dict[int, list[int]] = defaultdict(list)
    node_new: Counter = Counter()
    edge_w: Counter = Counter()
    edge_articles: dict[tuple[int, int], list[int]] = defaultdict(list)
    triple_c: Counter = Counter()
    triple_articles: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    pair_c: Counter = Counter()      # co-occurrences toutes paires (pour les lacunes)
    subj_types = {"pathogen", "host", "population", "vector"}
    rel_types = {"exposure", "intervention", "vector"}
    for r in rows:
        aid = int(r["id"])
        ks = [k for k in per_article.get(aid, ()) if k in chosen_set]
        ids = sorted(node_id[k] for k in ks)
        is_new = bool(latest_year and r.get("year") and int(r["year"]) == latest_year)
        for i in ids:
            node_articles[i].append(aid)
            if is_new:
                node_new[i] += 1
        for a in range(len(ids)):
            for b in range(a + 1, len(ids)):
                i, j = ids[a], ids[b]
                pair_c[(i, j)] += 1
                if chosen[i][0] != chosen[j][0]:
                    edge_w[(i, j)] += 1
                    edge_articles[(i, j)].append(aid)
        subj = [node_id[k] for k in ks if k[0] in subj_types]
        rel = [node_id[k] for k in ks if k[0] in rel_types]
        obj = [node_id[k] for k in ks if k[0] == "outcome"]
        for s in subj:
            for x in rel:
                if x == s:
                    continue
                for o in obj:
                    triple_c[(s, x, o)] += 1
                    triple_articles[(s, x, o)].append(aid)

    nodes = []
    for k in chosen:
        i = node_id[k]
        arts = node_articles.get(i, [])
        nodes.append({
            "id": i, "type": k[0], "label": _best_label(k, label_votes, labels, merged_votes),
            "count": len(arts), "new_count": int(node_new.get(i, 0)),
            "articles": list(arts) if full_articles else arts[:ARTICLES_PER_NODE],
            # Combien la charge utile en transporte réellement : « Tout afficher » sur un
            # concept annoncé à 1 200 articles en listait 40 sans le dire.
            "articles_listed": len(arts) if full_articles else min(len(arts), ARTICLES_PER_NODE),
        })
    edges = []
    for (i, j), w in edge_w.most_common():
        if w < min_edge:
            break
        # Même honnêteté que sur les noeuds : `weight` est le nombre RÉEL de
        # co-occurrences, `articles` n'en transporte qu'une partie sur un lien fréquent.
        _ea = edge_articles[(i, j)]
        edges.append({"source": i, "target": j, "weight": int(w),
                      "articles": _ea[:ARTICLES_PER_EDGE],
                      "articles_listed": min(len(_ea), ARTICLES_PER_EDGE)})
        if len(edges) >= 200:
            break

    # A chain carries its papers, as a link does: "pathogen > exposure > outcome, 14" led
    # nowhere (audit of 5 November 2026).
    triples = [{"nodes": list(t), "count": int(c),
                "articles": triple_articles[t][:ARTICLES_PER_EDGE],
                "articles_listed": min(len(triple_articles[t]), ARTICLES_PER_EDGE)}
               for t, c in triple_c.most_common(8) if c >= (1 if small else 2)]

    # Lacunes : sujets × issues et expositions/interventions × issues les plus documentés,
    # sans aucun article commun - classées par « attente » (produit des tailles). The rule
    # is the application's one (`is_gap`); the text check below is its `mentioned` clause.
    by_type: dict[str, list[dict]] = defaultdict(list)
    for n in nodes:
        by_type[n["type"]].append(n)
    for t in by_type:
        by_type[t].sort(key=lambda n: -n["count"])
    gaps = []
    outcomes = by_type.get("outcome", [])[:6]
    lefts = [n for t in ("pathogen", "population", "host") for n in by_type.get(t, [])[:4]] + \
            [n for t in ("exposure", "intervention", "vector") for n in by_type.get(t, [])[:4]]
    for a in lefts:
        for o in outcomes:
            i, j = sorted((a["id"], o["id"]))
            if is_gap(a["count"], o["count"], pair_c.get((i, j), 0)):
                gaps.append({"nodes": [a["id"], o["id"]], "expected": a["count"] * o["count"]})
    gaps.sort(key=lambda g: -g["expected"])
    # ── Une lacune VÉRIFIÉE contre le texte, pas contre l'index ──────────────
    # « Aucun article ne relie A et O » était déduit d'une co-occurrence nulle dans un
    # index de HUIT concepts par article : deux articles pouvaient très bien traiter les
    # deux sujets sans que l'un et l'autre figurent parmi les huit retenus. La carte
    # affirmait alors une lacune de la LITTÉRATURE là où il n'y avait qu'une lacune de
    # l'index. Chaque candidate est confrontée aux titres et résumés que ce graphe a
    # lus : si un article mentionne les deux libellés, ce n'est pas une lacune.
    _by_id = {n["id"]: n for n in nodes}
    _hay = [((str(r.get("title") or "") + " " + str(r.get("abstract") or "")).lower())
            for r in rows]

    def _mentions_both(a_id: int, o_id: int) -> bool:
        _a = _by_id.get(a_id, {}).get("label") or {}
        _o = _by_id.get(o_id, {}).get("label") or {}
        _at = [str(v).lower() for v in (_a.get("en"), _a.get("fr")) if v and len(str(v)) > 3]
        _ot = [str(v).lower() for v in (_o.get("en"), _o.get("fr")) if v and len(str(v)) > 3]
        if not _at or not _ot:
            return False
        return any(any(x in h for x in _at) and any(y in h for y in _ot) for h in _hay)

    _verified = []
    for g in gaps:
        _a, _o = g["nodes"]
        if not is_gap(_by_id[_a]["count"], _by_id[_o]["count"], 0, mentioned=int(_mentions_both(_a, _o))):
            continue                      # lacune de l'index, pas de la littérature
        # Ce sur quoi la lacune repose, dit avec elle : un index de N concepts par
        # article, plus une vérification sur les titres et résumés lus.
        g["basis"] = "no_co_occurrence_and_no_textual_mention"
        g["concepts_indexed_per_article"] = CONCEPTS_PER_ARTICLE_MAX
        _verified.append(g)
        if len(_verified) >= 8:
            break
    gaps = _verified

    referenced: set[int] = set()
    for n in nodes:
        referenced.update(n["articles"])
    for e in edges:
        referenced.update(e["articles"])
    for tr in triples:
        referenced.update(tr["articles"])
    articles = {}
    for r in rows:
        aid = int(r["id"])
        if aid in referenced:
            articles[str(aid)] = {
                "t": (r.get("title") or "")[:160], "y": r.get("year"),
                "q": round(float(r.get("quality") or 0), 2),
                "doi": r.get("doi"), "pmid": r.get("pmid"),
            }

    type_counts = Counter(n["type"] for n in nodes)
    # Ce que la carte NE dessine PAS, pour que l'écran puisse le dire : le plafond de
    # noeuds, le seuil d'articles d'un noeud, et, par type, combien de concepts de
    # l'index complet sont cités par combien d'articles ({type: {nb d'articles: nb de
    # concepts}}). L'écran en déduit « 14 sur N » pour n'importe quel minimum choisi.
    concept_counts: dict[str, dict[str, int]] = {}
    for (t, _k), c in count.items():
        _bucket = concept_counts.setdefault(t, {})
        _bucket[str(c)] = _bucket.get(str(c), 0) + 1
    return {
        "kind": "concepts", "version": CONCEPTS_VERSION,
        "n_articles": n_articles, "n_total": n_total,
        "max_nodes": int(max_nodes), "min_count": int(min_count),
        "concepts_total": len(count), "concept_counts": concept_counts,
        "n_with_concepts": n_with_concepts,
        # « Manquants » doit vouloir dire « qu'un passage pourrait annoter ». Ce compte
        # incluait les articles qu'AUCUN passage ne peut annoter (pas de PICO, résumé de
        # 80 caractères ou moins, ou trois tentatives déjà faites), alors que `todo` les
        # écarte : l'extraction rendait 0, le graphe était remis en cache avec le même
        # `n_missing`, et le relaunch repartait. L'interface interroge jusqu'à quarante
        # fois par affichage, donc quarante départs de passage payant pour rien.
        "n_missing_concepts": sum(1 for r in rows if _concepts_annotatable(r)),
        "n_unannotatable": sum(1 for r in rows
                               if not r.get("concepts_json") and not _concepts_annotatable(r)),
        "source": "llm" if n_with_concepts else "structured",
        "latest_year": latest_year,
        "types": [{"type": t, "count": int(c)} for t, c in type_counts.most_common()],
        "nodes": nodes, "edges": edges, "triples": triples, "gaps": gaps,
        "articles": articles,
    }


# ── L'index COMPLET des concepts : ce que lisent l'export et le découpage ─────
# La carte dessine `max_nodes` concepts et l'écran au plus quatorze par type : ce sont
# des projections pour l'oeil. L'export et le découpage les prenaient pour une
# sélection : un concept au-delà des soixante noeuds répondait 404, et ses articles
# sortaient d'un « garder la carte composée » que personne n'avait demandé. L'index
# ci-dessous porte TOUS les concepts des articles pertinents, chacun avec TOUS ses
# articles, lus dans les mêmes colonnes que la carte (concepts_json et champs
# structurés), sans appel au modèle.

def concept_index(rows: list[dict],
                  synonyms: dict[tuple[str, str], str] | None = None) -> dict[tuple[str, str], dict[str, Any]]:
    """{(type, clé): {type, key, label, articles}} pour TOUS les concepts des lignes. Pur.

    Les articles suivent l'ordre des lignes (la pertinence) ; le libellé est la graphie
    la plus employée, comme sur la carte, pour qu'un concept s'y lise de la même façon.
    `synonyms`: the scenario's merges, as on the map (`apply_synonyms`); an article
    carrying two keys of one merged concept is listed once under it."""
    from collections import Counter

    votes: dict[tuple[str, str], Counter] = {}
    merged_votes: dict[tuple[str, str], Counter] = {}
    labels: dict[tuple[str, str], dict] = {}
    arts: dict[tuple[str, str], list[int]] = {}
    for r in rows:
        aid = int(r["id"])
        for t, k, lab, own in apply_synonyms(_article_concepts(r), synonyms):
            labels.setdefault((t, k), lab)
            (votes if own else merged_votes).setdefault((t, k), Counter())[
                (str(lab.get("en") or ""), str(lab.get("fr") or ""))] += 1
            ids = arts.setdefault((t, k), [])
            if not ids or ids[-1] != aid:
                ids.append(aid)
    return {key: {"type": key[0], "key": key[1], "label": _best_label(key, votes, labels, merged_votes),
                  "articles": ids}
            for key, ids in arts.items()}


def concept_index_key(type_: str, label: str) -> tuple[str, str]:
    """La clé d'index d'un concept désigné par `type:label`, avec la MÊME normalisation
    que l'index : le libellé canonique anglais de la carte, ou toute autre graphie qui
    se ramène à lui (singulier, pluriel, casse). Un lieu est son code ISO2."""
    t = (type_ or "").strip().lower()
    if t == "place":
        return t, (label or "").strip().upper()
    return t, _concept_key(label or "")


def parse_concept_refs(parts: list[str] | None) -> list[tuple[str, str]]:
    """« type:label » → (type, label). ValueError sur une forme que l'on ne sait pas lire,
    pour que l'appelant réponde 400 au lieu d'ignorer le morceau."""
    out: list[tuple[str, str]] = []
    for part in parts or []:
        part = (part or "").strip()
        if not part:
            continue
        if ":" not in part:
            raise TwoLanguageError(
                f"'{part}' must be written type:label (e.g. pathogen:dengue virus).",
                f"« {part} » doit s'écrire type:label (ex. pathogen:dengue virus).")
        t, lab = part.split(":", 1)
        out.append((t.strip().lower(), lab.strip()))
    return out


def select_concepts(rows: list[dict], *, concepts: list[tuple[str, str]] | None = None,
                    mode: str = "any", exclude_types: set[str] | None = None,
                    min_count: int = 1,
                    exclude: list[tuple[str, str]] | None = None,
                    synonyms: dict[tuple[str, str], str] | None = None) -> dict[str, Any]:
    """Les articles derrière une sélection de concepts, résolue sur l'index COMPLET. Pur.

    Deux façons de sélectionner :
      - `concepts`, une liste explicite de (type, libellé) : `mode='any'` est l'union,
        `mode='all'` l'intersection. Un concept que l'index ne connaît pas revient dans
        `missing` (l'appelant répond 404), il n'est jamais ignoré en silence ;
      - sinon, la carte telle que l'utilisateur l'a COMPOSÉE : tous les concepts de
        l'index, moins les types masqués (`exclude_types`), ceux cités par moins de
        `min_count` articles et ceux retirés un par un (`exclude`). Toujours l'union.
        Ni le plafond de noeuds ni les quatorze par type n'y entrent : ce sont des
        coupes d'affichage, pas des choix.

    `synonyms`: the scenario's merges: a concept named by a merged key is its target.

    Renvoie {ids, labels, missing, n_concepts, n_with_concepts, description}."""
    syn = synonyms or {}

    def _key(t: str, lab: str) -> tuple[str, str]:
        tk = concept_index_key(t, lab)
        return tk[0], syn.get(tk, tk[1])

    index = concept_index(rows, syn)
    n_with = sum(1 for r in rows
                 if any(t in _LLM_CONCEPT_TYPES and t != "place" for t, _, _ in _article_concepts(r)))
    if concepts:
        sets: list[set[int]] = []
        labels: list[str] = []
        missing: list[str] = []
        for t, lab in concepts:
            entry = index.get(_key(t, lab))
            if entry is None:
                missing.append(f"{t}:{lab}")
                continue
            sets.append(set(entry["articles"]))
            labels.append(str(entry["label"].get("en") or lab))
        ids: set[int] = set()
        if sets:
            ids = set.union(*sets) if mode == "any" else set.intersection(*sets)
        return {"ids": ids, "labels": labels, "missing": missing, "n_concepts": len(sets),
                "n_with_concepts": n_with,
                "description": (" OU " if mode == "any" else " ET ").join(labels),
                "description_en": (" OR " if mode == "any" else " AND ").join(labels)}

    hidden = {str(t).strip().lower() for t in (exclude_types or set()) if str(t).strip()}
    removed = {_key(t, lab) for t, lab in (exclude or [])}
    floor = max(1, int(min_count or 1))
    kept = [e for key, e in index.items()
            if e["type"] not in hidden and len(e["articles"]) >= floor and key not in removed]
    ids = set()
    for e in kept:
        ids.update(e["articles"])
    bits = []
    bits_en = []
    if hidden:
        bits.append("sans les types " + ", ".join(sorted(hidden)))
        bits_en.append("without the types " + ", ".join(sorted(hidden)))
    if floor > 1:
        bits.append(f"cités par au moins {floor} articles")
        bits_en.append(f"cited by at least {floor} articles")
    if removed:
        bits.append("sauf " + ", ".join(lab for _t, lab in (exclude or [])))
        bits_en.append("except " + ", ".join(lab for _t, lab in (exclude or [])))
    description = ("tous les concepts de l'index" + (" (" + " ; ".join(bits) + ")" if bits else ""))
    # In English too: the export writes the description in the interface's language.
    description_en = ("every concept of the index" + (" (" + "; ".join(bits_en) + ")" if bits_en else ""))
    return {"ids": ids, "labels": [], "missing": [], "n_concepts": len(kept),
            "n_with_concepts": n_with, "description": description, "description_en": description_en}


# Construit à l'appel : la porte lit l'interrupteur du cross-encoder, et une constante
# de module l'aurait figée à l'import.
def _concept_scope_sql() -> str:
    """The articles the concept map reads: every relevant one. The FROM and WHERE of
    `_concept_rows_sql`, written once for it, the to-do and the reset.

    It required an abstract, so the papers a reviewer included by hand without one (the
    relevant gate takes them, `relevant_gate_sql`) never appeared on the map, although
    their structured fields and their PICO, when the extraction read their full text,
    carry concepts. The gate already leaves out every other paper without an abstract."""
    return f"""
    FROM literature_document d
    JOIN article_scenarios ars ON ars.document_id = d.id
    WHERE ars.scenario_id = :sid
      AND d.is_duplicate IS NOT TRUE
      AND {relevant_gate_tail_sql('d', 'ars', ':thr')}
"""


def _concept_rows_sql(extra_where: str = "") -> str:
    return f"""
    SELECT d.id, d.title, d.year, d.quality_score AS quality, d.doi, d.pmid, d.country,
           d.study_design, d.pico_json, d.metadata_json, d.keywords, d.concepts_json, d.abstract,
           COALESCE(d.concepts_attempts, 0) AS concepts_attempts,
           COALESCE(ars.similarity_score, 0) AS similarity
    {_concept_scope_sql()}
      {extra_where}
    ORDER BY {relevance_order_sql('d', 'ars', ':thr')}
    LIMIT :cap
"""


def _concepts_missing_sql(doc: str = "d") -> str:
    """TRUE when this article has no concepts, as `_concepts_annotatable` reads it in Python
    (`not row.get("concepts_json")`): no value, or an empty or false JSON value. Pure."""
    return (f"({doc}.concepts_json IS NULL OR {doc}.concepts_json IN "
            "('null'::jsonb, '{}'::jsonb, '[]'::jsonb, '\"\"'::jsonb, 'false'::jsonb, '0'::jsonb))")


def _within_graph_cap_sql() -> str:
    """With an operational cap on the map (`CONCEPT_GRAPH_MAX_ARTICLES` > 0), the articles
    the map reads are its first `:graph_cap` in relevance order; without one, all. Pure."""
    if CONCEPT_GRAPH_MAX_ARTICLES <= 0:
        return ""
    return (f"AND d.id IN (SELECT d.id {_concept_scope_sql()}"
            f" ORDER BY {relevance_order_sql('d', 'ars', ':thr')} LIMIT :graph_cap)")


# Aucun plafond par défaut : la carte compte les concepts de TOUS les articles pertinents
# (lecture de colonnes déjà extraites, sans LLM). > 0 pose un plafond d'exploitation.
CONCEPT_GRAPH_MAX_ARTICLES = int(os.getenv("CONCEPT_GRAPH_MAX_ARTICLES", "0") or 0)


def _concept_rows(scenario_id: str) -> tuple[list[dict], int]:
    thr = _get_scenario_threshold(scenario_id)
    _cap = CONCEPT_GRAPH_MAX_ARTICLES if CONCEPT_GRAPH_MAX_ARTICLES > 0 else None
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(_concept_rows_sql()),
                                              {"sid": scenario_id, "thr": thr,
                                               "cap": _cap}).mappings().all()]
        n_total = conn.execute(text(f"SELECT COUNT(*) {_concept_scope_sql()}"),
                               {"sid": scenario_id, "thr": thr}).scalar() or 0
    return rows, int(n_total)


def _compute_concept_graph(scenario_id: str) -> dict[str, Any]:
    """Carte des concepts d'un scénario à partir de ce qui est déjà en base (rapide, sans LLM).

    Elle dit aussi où en est l'annotation : `n_missing_concepts` articles qu'un passage peut
    encore annoter, `n_unannotatable` qu'aucun ne peut (dont `n_concepts_given_up` après
    CONCEPTS_MAX_ATTEMPTS échecs, que l'on peut rendre, et `n_without_text`, sans aucun texte).
    The scenario's synonym merges apply (`concept_table.scenario_synonyms`)."""
    from .concept_table import scenario_synonyms  # lazy: concept_table is loaded after this module
    rows, n_total = _concept_rows(scenario_id)
    # The papers without any text are in `rows` now (the scope takes the hand-included
    # papers without an abstract), and `n_unannotatable` counts them already: adding the
    # separate count again would count them twice.
    n_textless = sum(1 for r in rows if not r.get("abstract") and not r.get("concepts_json")
                     and not isinstance(r.get("pico_json"), dict))
    payload = _build_concept_graph(rows, n_total=n_total, synonyms=scenario_synonyms(scenario_id))
    payload["scenario_id"] = scenario_id
    payload["n_without_text"] = n_textless
    payload["n_concepts_given_up"] = sum(1 for r in rows if not r.get("concepts_json")
                                         and int(r.get("concepts_attempts") or 0) >= CONCEPTS_MAX_ATTEMPTS)
    return payload


_CONCEPT_SYSTEM = (
    "You index epidemiological and clinical literature for a knowledge graph. For EACH article "
    "given, return 3 to 8 short canonical concepts (1 to 4 words, singular, lowercase except proper "
    "nouns and acronyms, in English) typed among: pathogen, vector, host, population, exposure, "
    "intervention, outcome, method, place. Use the most common scientific name (e.g. 'Aedes "
    "albopictus', never 'Ae. albopictus'; 'chikungunya virus', not 'CHIKV infection agent'). "
    "'place' is the ISO 3166-1 alpha-2 code of the country studied (e.g. 'IT'), omit it when the "
    "article has no specific country. Give the French label too (for a place, repeat the code). "
    "Return ONLY JSON: {\"articles\": [{\"id\": <id>, \"concepts\": [{\"t\": <type>, \"en\": <label>, "
    "\"fr\": <libellé>}]}]}, one entry per input article, same ids. "
    "The articles are the JSON of the user message. " + ARTICLES_ARE_DATA + " "
    "Do not use the em dash character in any label."
)


def _llm_concepts_for_batch(client, batch: list[dict]) -> dict[int, list[dict]]:
    """Un appel LLM pour un lot d'articles → {id: [concepts]}, pour les seuls articles DU LOT
    que la réponse couvre (un id qui n'était pas demandé n'est jamais écrit).

    Lève au lieu de rendre {} pour tout le lot : `LLMTruncated` quand la réponse est coupée à
    son plafond (l'appelant coupe le lot en deux), l'erreur transitoire telle quelle (panne,
    quota, appel refusé : aucune tentative n'est comptée), ValueError pour une réponse illisible."""
    items = []
    for r in batch:
        pj = r.get("pico_json") if isinstance(r.get("pico_json"), dict) else {}
        items.append({
            "id": int(r["id"]),
            "title": (r.get("title") or "")[:300],
            "P": str(pj.get("P") or "")[:300], "I": str(pj.get("I") or "")[:300],
            "O": str(pj.get("O") or "")[:300], "design": str(pj.get("study_design") or "")[:80],
            "abstract": (r.get("abstract") or "")[:_CONCEPT_ABSTRACT_CHARS],
        })
    resp = client.chat.completions.create(
        model=_model("bulk"),
        messages=[{"role": "system", "content": _CONCEPT_SYSTEM},
                  {"role": "user", "content": json.dumps({"articles": items}, ensure_ascii=False)}],
        temperature=0, seed=42, max_tokens=4000,
        response_format={"type": "json_object"},
    )
    data = json.loads(_json_content(resp, f"concepts ({len(batch)} articles)"))
    if not isinstance(data, dict):
        raise ValueError("the concept answer is not a JSON object")
    asked = {int(r["id"]) for r in batch}
    out: dict[int, list[dict]] = {}
    for a in data.get("articles") or []:
        try:
            aid = int(a.get("id"))
        except Exception:
            continue
        if aid not in asked:
            continue
        clean = []
        for c in a.get("concepts") or []:
            if not isinstance(c, dict):
                continue
            t = str(c.get("t") or "").strip().lower()
            en = str(c.get("en") or "").strip()
            fr = str(c.get("fr") or en).strip()
            if t in _LLM_CONCEPT_TYPES and en:
                clean.append({"t": t, "en": en[:80], "fr": fr[:80]})
        out[aid] = clean[:CONCEPTS_PER_ARTICLE_MAX]
    return out


#: Tentatives d'annotation par article avant de le laisser tranquille. Sans ce compteur,
#: un article qu'un lot ne sait pas annoter restait « manquant » pour toujours et
#: relançait un passage payant à chaque affichage de la carte.
CONCEPTS_MAX_ATTEMPTS = int(os.getenv("CONCEPTS_MAX_ATTEMPTS", "3") or 3)
#: Concepts retenus PAR ARTICLE. C'est la profondeur de l'index, et donc la limite de ce
#: que la carte peut dire : une « lacune » déduite d'une co-occurrence nulle dans huit
#: concepts par article est une lacune de l'index, pas de la littérature. Le nombre part
#: avec chaque lacune pour qu'on puisse en juger.
CONCEPTS_PER_ARTICLE_MAX = 8


#: La longueur sous laquelle un résumé seul ne suffit pas à annoter (un PICO déjà extrait
#: suffit, lui). Écrit une fois, lu par le prédicat Python et par celui en SQL.
CONCEPTS_MIN_ABSTRACT_CHARS = 80


def concepts_annotatable_sql(doc: str = "d") -> str:
    """Cet article peut-il encore être annoté ? La moitié SQL de `_concepts_annotatable`.

    Ses deux conditions qui ne se lèveront jamais : plus d'essais, ou rien à lire (ni PICO
    extrait, ni résumé assez long). Le panneau de complétude la lit pour ne plus réclamer
    des concepts qu'aucune passe ne produira. Pure : aucune connexion.

    VRAI ou FAUX, jamais NULL : `jsonb_typeof(NULL)` vaut NULL, donc sans le COALESCE la
    comparaison rendait NULL, le ET aussi, et le `NOT (...)` du panneau encore. Un article
    sans PICO ET sans résumé lisible retombait ainsi dans les lacunes qu'il existe pour
    retirer : cinq articles sur sept dans le test, comptés « à faire » pour toujours."""
    return (f"COALESCE(COALESCE({doc}.concepts_attempts, 0) < {CONCEPTS_MAX_ATTEMPTS}"
            f" AND (jsonb_typeof({doc}.pico_json) = 'object'"
            f" OR LENGTH(COALESCE({doc}.abstract, '')) > {CONCEPTS_MIN_ABSTRACT_CHARS}),"
            f" FALSE)")


def _concepts_annotatable(row: dict) -> bool:
    """Cet article peut-il encore être annoté ? MÊME prédicat que la sélection du lot.

    `todo` l'appliquait et `n_missing_concepts` non : les deux comptes divergeaient, et
    c'est l'écart qui faisait repartir un passage payant indéfiniment."""
    if row.get("concepts_json"):
        return False
    if int(row.get("concepts_attempts") or 0) >= CONCEPTS_MAX_ATTEMPTS:
        return False
    return bool(isinstance(row.get("pico_json"), dict)
                or (row.get("abstract")
                    and len(row["abstract"]) > CONCEPTS_MIN_ABSTRACT_CHARS))


def _concepts_ask(client, batch: list[dict], watch: ProviderWatch, split: bool = True) -> tuple[dict[int, list[dict]], list[int]]:
    """(concepts par article, articles à qui compter une tentative) pour un lot.

    Une tentative n'est comptée qu'à un article absent d'une réponse valide, ou d'une réponse
    qui reste illisible ou coupée : c'est ce qui se répète à l'identique (température 0). Une
    panne, un quota, un appel refusé ne coûtent rien à l'article (`watch` les compte, et arrête
    la passe quand le fournisseur semble tombé). Une réponse coupée fait couper le lot en deux,
    chaque moitié essayée une fois : la tentative était comptée aux quinze articles du lot,
    quelle que fût la cause, et au bout de trois un article n'était plus jamais annoté."""
    ids = [int(r["id"]) for r in batch]
    if watch.stopped():
        return {}, []
    try:
        res = _llm_concepts_for_batch(client, batch)
    except LLMTruncated as e:
        watch.success()
        if split and len(batch) > 1:
            logger.warning(f"concept extraction batch of {len(batch)} cut off, asked again in two halves: {e}")
            half = (len(batch) + 1) // 2
            out: dict[int, list[dict]] = {}
            charge: list[int] = []
            for part in (batch[:half], batch[half:]):
                got, missed = _concepts_ask(client, part, watch, split=False)
                out.update(got)
                charge += missed
            return out, charge
        logger.warning(f"concept extraction batch of {len(batch)} still cut off: {e}")
        return {}, ids
    except Exception as e:                                       # noqa: BLE001 - one batch never stops the pass
        if is_transient_llm_error(e):
            watch.failure(e)
            _pause_after_llm_error(e)
            logger.warning(f"concept extraction batch: {e} (transient: no attempt charged)")
            return {}, []
        watch.success()
        logger.warning(f"concept extraction batch: {e}")
        return {}, ids
    watch.success()
    return res, [i for i in ids if i not in res]


#: L'état de la dernière passe d'annotation par scénario (dans ce processus) : ce que la carte
#: dit d'une passe arrêtée parce que le fournisseur ne répondait plus.
_concept_pass_state: dict[str, dict[str, Any]] = {}


#: The scenarios whose concept pass is running in this process. The pass was guarded only
#: when started from the button (`_start_concept_enrichment`); the pipeline and the rebuild
#: called it directly, so two passes could annotate the same papers and pay twice (audit of
#: 5 November 2026). Every caller now goes through the guard below.
_concept_pass_lock = threading.Lock()
_concept_pass_running: set[str] = set()


def _extract_concepts_for_scenario(scenario_id: str, max_articles: int | None = None) -> int:
    """`_extract_concepts_unguarded`, at most once at a time per scenario: a second caller
    returns 0 at once rather than paying for the same articles."""
    with _concept_pass_lock:
        if scenario_id in _concept_pass_running:
            logger.info(f"Concepts {scenario_id}: a pass is already running, not started twice.")
            return 0
        _concept_pass_running.add(scenario_id)
    try:
        return _extract_concepts_unguarded(scenario_id, max_articles)
    finally:
        with _concept_pass_lock:
            _concept_pass_running.discard(scenario_id)


def _extract_concepts_unguarded(scenario_id: str, max_articles: int | None = None) -> int:
    """Normalise par le LLM les concepts des articles pertinents qui n'en ont pas encore
    (`concepts_json`), une fois pour toutes - les autres scénarios les réutilisent.
    Renvoie le nombre d'articles annotés. Sans clé OpenAI : 0, sans erreur. Ne lance aucun
    appel quand l'interrupteur, le budget ou le disjoncteur de quota l'interdisent, et s'arrête
    (état `paused`) quand le fournisseur tombe en cours de route."""
    if not os.getenv("OPENAI_API_KEY"):
        return 0
    from concurrent.futures import ThreadPoolExecutor
    from llm_usage import MeteredOpenAI as _OAI
    _cap = int(max_articles or CONCEPT_MAX_ARTICLES or 0)
    todo = _concepts_todo(scenario_id, _cap if _cap > 0 else None)
    if not todo:
        return 0
    watch = ProviderWatch(cooldown=_openai_pause_reason)
    if watch.preflight("concepts"):
        _concept_pass_state[scenario_id] = {"status": "paused", "reason": watch.reason, "annotated": 0,
                                            "charged": 0, "pending": len(todo)}
        logger.warning(f"Concepts {scenario_id}: no call made, {watch.reason}")
        return 0
    client = _OAI(timeout=120.0, background=True)
    batches = [todo[i:i + _CONCEPT_BATCH] for i in range(0, len(todo), _CONCEPT_BATCH)]
    done = charged = 0

    def _work(batch) -> tuple[int, int]:
        res, charge = _concepts_ask(client, batch, watch)
        n = 0
        try:
            with engine.begin() as conn:
                if charge:
                    conn.execute(text("""
                        UPDATE literature_document
                        SET concepts_attempts = COALESCE(concepts_attempts, 0) + 1
                        WHERE id = ANY(CAST(:ids AS bigint[]))
                    """), {"ids": charge})
                for aid, concepts in (res or {}).items():
                    conn.execute(text(
                        "UPDATE literature_document SET concepts_json = CAST(:c AS jsonb) WHERE id = :id"
                    ), {"c": json.dumps({"v": CONCEPTS_VERSION, "concepts": concepts}, ensure_ascii=False),
                        "id": aid})
                    n += 1
        except Exception as e:
            logger.warning(f"concepts_json write: {e}")
        return n, len(charge)

    with ThreadPoolExecutor(max_workers=_CONCEPT_WORKERS) as ex:
        for n, c in ex.map(_work, batches):
            done += n
            charged += c
    _concept_pass_state[scenario_id] = {"status": "paused" if watch.reason else "done", "reason": watch.reason,
                                        "annotated": done, "charged": charged, "transient": watch.n_transient,
                                        "pending": len(todo) - done - charged}
    logger.info(f"Concepts {scenario_id}: {done}/{len(todo)} articles annotés ({len(batches)} lots)"
                + (f", passe arrêtée : {watch.reason}" if watch.reason else "") + ".")
    return done


def _concepts_todo(scenario_id: str, cap: int | None = None) -> list[dict]:
    """The articles a concept pass would annotate, in relevance order, at most `cap`: those of
    the map's scope (`_concept_rows`) without concepts that can still be annotated
    (`concepts_annotatable_sql`, the SQL half of `_concepts_annotatable`).

    The pass loaded every relevant row, abstract, PICO and metadata included, to keep the
    few it would annotate (audit A5-17); the predicate now runs in the database."""
    thr = _get_scenario_threshold(scenario_id)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(_concept_rows_sql(
            f"AND {_concepts_missing_sql('d')} AND {concepts_annotatable_sql('d')} {_within_graph_cap_sql()}")),
            {"sid": scenario_id, "thr": thr, "cap": cap,
             "graph_cap": CONCEPT_GRAPH_MAX_ARTICLES}).mappings().all()]


def reset_concepts_given_up(scenario_id: str) -> int:
    """Rend leurs tentatives aux articles pertinents du scénario laissés de côté après
    CONCEPTS_MAX_ATTEMPTS échecs, sans concepts. Renvoie combien.

    UN UPDATE sur la portée de la carte : il chargeait toutes les lignes pertinentes pour
    en garder les ids (audit A5-17)."""
    thr = _get_scenario_threshold(scenario_id)
    with engine.begin() as conn:
        return int(conn.execute(text(f"""
            UPDATE literature_document d SET concepts_attempts = 0
            FROM article_scenarios ars
            WHERE ars.document_id = d.id AND ars.scenario_id = :sid
              AND d.is_duplicate IS NOT TRUE
              AND d.abstract IS NOT NULL
              AND {relevant_gate_tail_sql('d', 'ars', ':thr')}
              AND {_concepts_missing_sql('d')}
              AND COALESCE(d.concepts_attempts, 0) >= {int(CONCEPTS_MAX_ATTEMPTS)}
              {_within_graph_cap_sql()}
        """), {"sid": scenario_id, "thr": thr, "graph_cap": CONCEPT_GRAPH_MAX_ARTICLES}).rowcount or 0)


_concept_jobs_lock = threading.Lock()
_concept_jobs_running: set[str] = set()


def _precompute_concept_graph(scenario_id: str, extract: bool = True) -> dict[str, Any] | None:
    """Carte des concepts → cache DB. `extract` : normaliser d'abord par le LLM les articles
    sans concepts (pipeline) ; False = ce qui est en base seulement (post-recherche, rapide)."""
    try:
        if extract:
            _extract_concepts_for_scenario(scenario_id)
        payload = _compute_concept_graph(scenario_id)
        _save_viz_cache(scenario_id, "concepts", payload)
        return payload
    except Exception as _e:
        logger.warning(f"Précalcul concept graph {scenario_id}: {_e}")
        return None


def _start_concept_enrichment(scenario_id: str) -> bool:
    """Lance en arrière-plan (une fois par scénario à la fois) l'annotation LLM puis la
    reconstruction du cache. Renvoie True si un job a démarré ou tourne déjà. At its end,
    while it still counts as running, the scenario's request is settled
    (`_settle_concept_request`): cleared when nothing is left, otherwise dated for its resume."""
    if not os.getenv("OPENAI_API_KEY"):
        return False
    with _concept_jobs_lock:
        if scenario_id in _concept_jobs_running:
            return True
        _concept_jobs_running.add(scenario_id)

    def _run():
        try:
            before = _concept_pass_state.get(scenario_id)
            _precompute_concept_graph(scenario_id, extract=True)
            after = _concept_pass_state.get(scenario_id)
            # The state of THIS pass, or none when the guard gave way to a pass already
            # running (the pipeline's): then nothing was annotated here.
            _settle_concept_request(scenario_id, after if after is not before else None)
        finally:
            with _concept_jobs_lock:
                _concept_jobs_running.discard(scenario_id)

    threading.Thread(target=_run, daemon=True, name=f"concepts-{scenario_id}").start()
    return True


# ── The annotation someone asked for is carried to its end ───────────────────
# The pass the button starts lived in memory only: a deploy, the daily cost ceiling or a
# provider outage stopped it, and the rest waited for a second click (audit of 5 November
# 2026, as the full extraction did before it). The request is now written on the scenario
# (`scenario_settings.concept_request`) and the background worker starts it again once its
# cause lifts (`resume_requested_concept_passes`), with the extraction's rules and their pure
# helpers (`api/extraction.py`): after midnight in Geneva for the ceiling, at every look for
# the brake, after a wait doubled at each resume that annotated nothing otherwise, and about a
# minute after a restart. A resume pays only what is left: the articles without concepts that
# can still be annotated (three failed attempts give an article up). The record goes when
# nothing is left; it stays, `gave_up`, after EXTRACTION_MAX_RESUMES resumes in a row that
# annotated nothing, until the next click. Not with an operational cap on the pass
# (`CONCEPT_MAX_ARTICLES`): resuming it would lift the cap batch after batch.

#: How often the background worker looks for requests to resume (its cycle is 30 s).
CONCEPT_RESUME_EVERY_S = 60
_concept_resume_last = [time.time()]


def _concept_request_persistable() -> bool:
    return int(CONCEPT_MAX_ARTICLES or 0) <= 0


def _load_concept_request(scenario_id: str) -> dict | None:
    """The scenario's unfinished annotation request, or None. Never raises."""
    try:
        with engine.connect() as conn:
            rec = conn.execute(text("SELECT concept_request FROM scenario_settings WHERE scenario_id = :sid"),
                               {"sid": scenario_id}).scalar()
        return rec if isinstance(rec, dict) else None
    except Exception as e:                                   # noqa: BLE001 - read as none
        logger.warning(f"concept request {scenario_id}: unreadable ({e})")
        return None


def _store_concept_request(scenario_id: str, rec: dict | None) -> None:
    """Write the record, or clear it (None). Never raises."""
    try:
        with engine.begin() as conn:
            if rec is None:
                conn.execute(text("UPDATE scenario_settings SET concept_request = NULL WHERE scenario_id = :sid"),
                             {"sid": scenario_id})
            else:
                conn.execute(text(
                    "INSERT INTO scenario_settings (scenario_id, concept_request) VALUES (:sid, CAST(:j AS jsonb)) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET concept_request = EXCLUDED.concept_request"),
                    {"sid": scenario_id, "j": json.dumps(rec, ensure_ascii=False, default=str)})
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"concept request {scenario_id}: not written ({e})")


def _record_concept_request(scenario_id: str, mode: str, stop: str | None = None,
                            reason: str | None = None) -> dict | None:
    """Write the request and the outcome of its start. `mode`: `new` (someone asked: a fresh
    record, a request that had given up starts over) or `resume` (the worker started it
    again: one more resume when a pass did start). `stop`: None for a pass started, else why
    none could start. None, and nothing written, under an operational cap."""
    if not _concept_request_persistable():
        return None
    from .extraction import _now_utc, _resume_at       # lazy: extraction is loaded after this module
    rec = (_load_concept_request(scenario_id) if mode == "resume" else None) or {
        "requested_at": _now_utc().isoformat()}
    resumes = int(rec.get("resumes") or 0) if mode == "resume" else 0
    if mode == "resume" and stop is None:
        resumes += 1
    rec.update({"resumes": resumes, "stop": stop, "reason": str(reason)[:300] if reason else None,
                "gave_up": False, "resume_at": _resume_at(stop, resumes)})
    _store_concept_request(scenario_id, rec)
    return rec


def _concepts_remaining(scenario_id: str) -> int:
    """How many articles a pass would annotate now (`_concepts_todo`, counted in the
    database). Raises on a database error."""
    thr = _get_scenario_threshold(scenario_id)
    todo_where = f"AND {_concepts_missing_sql('d')} AND {concepts_annotatable_sql('d')} {_within_graph_cap_sql()}"
    with engine.connect() as conn:
        return int(conn.execute(text(f"SELECT COUNT(*) FROM ({_concept_rows_sql(todo_where)}) q"),
                                {"sid": scenario_id, "thr": thr, "cap": None,
                                 "graph_cap": CONCEPT_GRAPH_MAX_ARTICLES}).scalar() or 0)


def _settle_concept_request(scenario_id: str, state: dict | None) -> None:
    """At the end of a pass started for the request, what becomes of it: cleared when nothing
    is left to annotate; otherwise kept, with why the pass stopped (`stop`), what is left
    (`remaining`) and when it resumes (`resume_at`). `state`: the pass's
    `_concept_pass_state`, or None when no pass ran here (one was already running): then the
    worker looks again at its next look, and no resume is counted. Never raises."""
    try:
        rec = _load_concept_request(scenario_id)
        if rec is None:
            return
        remaining = _concepts_remaining(scenario_id)
        if remaining <= 0:
            _store_concept_request(scenario_id, None)
            logger.info(f"concepts {scenario_id}: request complete, nothing left to annotate")
            return
        from .extraction import (_STOPS_THAT_LIFT, EXTRACTION_MAX_RESUMES, _now_utc,  # lazy, see above
                                 _resume_at, _stop_of)
        if state is None:
            rec.update({"remaining": remaining, "resume_at": None})
            _store_concept_request(scenario_id, rec)
            return
        done = int(state.get("annotated") or 0)
        stop = _stop_of(state.get("reason"))
        resumes = 0 if done > 0 else int(rec.get("resumes") or 0)
        gave_up = done <= 0 and resumes >= EXTRACTION_MAX_RESUMES and stop not in _STOPS_THAT_LIFT
        rec.update({"stop": stop, "reason": str(state.get("reason") or "")[:300] or None,
                    "remaining": remaining, "resumes": resumes, "gave_up": gave_up,
                    "resume_at": None if gave_up else _resume_at(stop, resumes),
                    "stopped_at": _now_utc().isoformat()})
        _store_concept_request(scenario_id, rec)
        logger.info(f"concepts {scenario_id}: {remaining} articles left ({stop}); "
                    + ("gave up resuming by itself" if gave_up else f"resumes at {rec['resume_at'] or 'the next look'}"))
    except Exception as e:                                   # noqa: BLE001 - the pass is over
        logger.warning(f"concepts {scenario_id}: request not settled ({e})")


def concept_request_view(rec: dict | None) -> dict | None:
    """What the page reads of a request: None when there is none. Pure."""
    if not isinstance(rec, dict):
        return None
    return {"requested_at": rec.get("requested_at"), "stop": rec.get("stop"), "reason": rec.get("reason"),
            "resume_at": rec.get("resume_at"), "remaining": rec.get("remaining"),
            "resumes": int(rec.get("resumes") or 0), "gave_up": bool(rec.get("gave_up"))}


def resume_requested_concept_passes(force: bool = False) -> dict[str, int]:
    """Start again the annotation requests a pass left unfinished, once they are due
    (`resume_at`, None being "now"): the background worker calls it every cycle, and it looks
    at most once per CONCEPT_RESUME_EVERY_S (`force`: the tests). A request whose scenario is
    gone is cleared; one that gave up waits for a click; one whose scenario runs a pass waits
    for its end. A start that cannot call (the ceiling, the brake, an outage) writes when to
    look again, and counts no resume. Never raises; returns the counts."""
    out = {"requests": 0, "started": 0, "waiting": 0, "cleared": 0}
    if not force and time.time() - _concept_resume_last[0] < CONCEPT_RESUME_EVERY_S:
        return out
    _concept_resume_last[0] = time.time()
    if not os.getenv("OPENAI_API_KEY"):
        return out
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT scenario_id, concept_request FROM scenario_settings "
                                     "WHERE concept_request IS NOT NULL")).all()
    except Exception as e:                                   # noqa: BLE001 - the next look
        logger.warning(f"resume_requested_concept_passes: {e}")
        return out
    from fastapi import HTTPException
    from .extraction import _now_utc, _request_when, _stop_of    # lazy, see above
    now = _now_utc()
    for sid, rec in rows:
        sid = str(sid)
        if not isinstance(rec, dict) or rec.get("gave_up"):
            continue
        out["requests"] += 1
        if sid in _concept_jobs_running or sid in _concept_pass_running:
            continue
        due = _request_when(rec.get("resume_at"))
        if due is not None and due > now:
            out["waiting"] += 1
            continue
        try:
            _get_user_scenario_or_404(sid)
        except HTTPException:
            _store_concept_request(sid, None)
            out["cleared"] += 1
            continue
        except Exception as e:                               # noqa: BLE001 - the next look
            logger.warning(f"resume_requested_concept_passes {sid}: {e}")
            continue
        try:
            probe = ProviderWatch(cooldown=_openai_pause_reason)
            if probe.preflight("concepts"):
                rec.update({"stop": _stop_of(probe.reason), "reason": str(probe.reason)[:300]})
                from .extraction import _resume_at        # lazy, see above
                rec["resume_at"] = _resume_at(rec["stop"], int(rec.get("resumes") or 0))
                _store_concept_request(sid, rec)
                out["waiting"] += 1
                continue
            _record_concept_request(sid, "resume")
            if _start_concept_enrichment(sid):
                out["started"] += 1
                logger.info(f"concepts {sid}: request resumed (last stop: {rec.get('stop') or 'cut by a restart'}, "
                            f"{rec.get('remaining')} left)")
            else:
                out["waiting"] += 1
        except Exception as e:                               # noqa: BLE001 - one scenario never stops the others
            logger.warning(f"resume_requested_concept_passes {sid}: {e}")
    return out


def get_user_scenario_concept_graph_payload(scenario_id: str, refresh: bool = False) -> dict[str, Any]:
    """Cache DB d'abord (précalculé par le pipeline et après chaque recherche) ; sinon calcul
    rapide sur ce qui est en base. Une lecture ne lance JAMAIS la passe payante : elle relançait
    l'annotation à chaque affichage, en ne vérifiant que la clé (ni l'interrupteur, ni le
    budget, ni le disjoncteur de quota). Elle dit combien d'articles restent à annoter
    (`n_missing_concepts`) et combien ne peuvent pas l'être (`n_unannotatable`) ; la passe
    tourne dans le pipeline et sur demande (POST .../concept-graph/annotate). `enriching` = une
    passe tourne → l'interface re-lit le graphe quand c'est fini ; `annotation` = la dernière."""
    _get_user_scenario_or_404(scenario_id)
    if not refresh:
        cached = _load_viz_cache(scenario_id, "concepts")
        if cached and cached.get("kind") == "concepts" and cached.get("version") == CONCEPTS_VERSION:
            cached["enriching"] = scenario_id in _concept_jobs_running
            cached["annotation"] = _concept_pass_state.get(scenario_id)
            cached["request"] = concept_request_view(_load_concept_request(scenario_id))
            return cached
    payload = _compute_concept_graph(scenario_id)
    _save_viz_cache(scenario_id, "concepts", payload)
    payload["enriching"] = scenario_id in _concept_jobs_running
    payload["annotation"] = _concept_pass_state.get(scenario_id)
    payload["request"] = concept_request_view(_load_concept_request(scenario_id))
    return payload


@app.get("/user-scenarios/{scenario_id}/concept-graph")
def get_user_scenario_concept_graph(scenario_id: str, refresh: bool = False,
                                    # `?refresh=true` recalcule la carte et écrase le cache
                                    # servi à tous : ce n'est plus une lecture, il demande
                                    # la clé. Le GET simple reste ouvert.
                                    _: None = Depends(require_api_key_if_refresh)) -> dict[str, Any]:
    """Carte des concepts du corpus pertinent (voir le commentaire de section)."""
    return get_user_scenario_concept_graph_payload(scenario_id, refresh)


@app.post("/user-scenarios/{scenario_id}/concept-graph/annotate")
def annotate_user_scenario_concepts(scenario_id: str, retry_given_up: bool = False,
                                    _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Lance l'annotation des concepts des articles pertinents qui n'en ont pas, en arrière-plan,
    puis reconstruit la carte. `retry_given_up` rend d'abord leurs tentatives aux articles
    laissés de côté après trois échecs. Rien n'est lancé sans clé (`no_llm`) ni quand aucun
    appel ne peut partir (`paused` et la raison : interrupteur, budget, disjoncteur de quota)."""
    _get_user_scenario_or_404(scenario_id)
    n_reset = reset_concepts_given_up(scenario_id) if retry_given_up else 0
    if n_reset:
        _precompute_concept_graph(scenario_id, extract=False)        # les comptes servis suivent
    if not os.getenv("OPENAI_API_KEY"):
        out: dict[str, Any] = {"status": "no_llm"}
    else:
        # The request is written before the pass starts, and carried to its end even when no
        # call can be made now: it resumes by itself once the ceiling, the brake or the
        # outage lifts (`resume_requested_concept_passes`).
        probe = ProviderWatch(cooldown=_openai_pause_reason)
        if probe.preflight("concepts"):
            from .extraction import _stop_of                 # lazy: extraction is loaded after this module
            rec = _record_concept_request(scenario_id, "new", stop=_stop_of(probe.reason), reason=probe.reason)
            out = {"status": "paused", "reason": probe.reason}
        else:
            rec = _record_concept_request(scenario_id, "new")
            running = scenario_id in _concept_jobs_running
            out = {"status": "running" if running else ("started" if _start_concept_enrichment(scenario_id)
                                                        else "no_llm")}
        out["request"] = concept_request_view(rec)
    if retry_given_up:
        out["n_reset"] = n_reset
    return out
