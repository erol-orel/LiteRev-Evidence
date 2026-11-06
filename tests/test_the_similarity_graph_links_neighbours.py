"""The article similarity graph links each article to its nearest neighbours.

Audit of 5 November 2026. A link joined every pair of drawn articles whose cosine reached
0.35. The drawn articles are the most relevant of one topic, so nearly every pair passed:
400 nodes and about 80,000 links, one "community" (the connected components), the same
degree for every node, "hub articles" that were the first five by relevance, and a
"force-directed layout" that was a spiral in array order. The slider refetched a cut-off
that only the default was cached for, and the counts said "Articles 400" without "of N".

Now:
- each article is linked to its k nearest neighbours (k from 1 to KG_MAX_K, 5 by default),
  symmetric and de-duplicated, weight = cosine: at most n x k links, whatever the corpus;
- the cache keeps every article's KG_MAX_K nearest neighbours, so any k is served from it;
- the hub articles are the most connected by weighted degree;
- the positions come from a deterministic force layout of the links;
- the groups are those of the Clusters tab, and a group of one is no group;
- the payload says how many articles it draws of how many relevant ones, and why the
  others are not drawn.
"""
from __future__ import annotations

import json

import numpy as np
import pytest

pytest.importorskip("fastapi")

import main
from api import knowledge_graph as KG
from conftest import WRITE_HEADERS as KEY, app_client, vector_literal


def _row(i: int, vec, **extra) -> dict:
    return {"id": i, "title": f"Article {i}", "year": 2020 + i % 5, "journal": "J", "design": "cohort",
            "quality_score": 0.5, "emb_str": "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]", **extra}


def _topics(n_per: int, n_topics: int = 2, dims: int = 32, seed: int = 0) -> tuple[list[dict], np.ndarray]:
    rng = np.random.RandomState(seed)
    centres = [rng.normal(size=dims) * 2 for _ in range(n_topics)]
    rows, labels = [], []
    for i in range(n_per * n_topics):
        t = i % n_topics
        rows.append(_row(100 + i, centres[t] + rng.normal(size=dims)))
        labels.append(t)
    return rows, np.array(labels)


def _cosines(rows: list[dict]) -> np.ndarray:
    x = np.array([[float(v) for v in r["emb_str"].strip("[]").split(",")] for r in rows])
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    return x @ x.T


def _pairs(kg: dict) -> set[tuple[int, int]]:
    return {(min(e["source"], e["target"]), max(e["source"], e["target"])) for e in kg["edges"]}


# ── Pure ─────────────────────────────────────────────────────────────────────
def test_each_article_is_linked_to_its_k_nearest_neighbours_and_nothing_else():
    rows, _ = _topics(20)
    kg = KG._build_knowledge_graph("usr-knn", rows, 0.0, len(rows), k=5)
    sim = _cosines(rows)
    np.fill_diagonal(sim, -np.inf)
    ids = [r["id"] for r in rows]
    nearest = {ids[i]: {ids[j] for j in np.argsort(-sim[i])[:5]} for i in range(len(ids))}
    want = {(min(a, b), max(a, b)) for a, ns in nearest.items() for b in ns}
    assert _pairs(kg) == want, "a link is one of the two articles' 5 nearest neighbours"
    assert len(kg["edges"]) == len(_pairs(kg)) == kg["n_edges"], "each pair once"
    assert all(e["source"] != e["target"] for e in kg["edges"])
    pos = {r: i for i, r in enumerate(ids)}
    for e in kg["edges"]:
        assert e["weight"] == pytest.approx(sim[pos[e["source"]], pos[e["target"]]], abs=1e-3)
    assert all(n["degree"] >= 5 for n in kg["nodes"])
    assert kg["k"] == 5 and kg["version"] == KG.KG_VERSION


def test_a_topical_corpus_no_longer_links_every_pair():
    """Four hundred near-identical vectors, the corpus of one topic: every pair was a link
    (79,800). Now at most 400 x k."""
    rng = np.random.RandomState(1)
    base = rng.normal(size=64)
    rows = [_row(1000 + i, 0.7 * base + 0.3 * rng.normal(size=64)) for i in range(400)]
    kg = KG._build_knowledge_graph("usr-dense", rows, 0.35, 400)
    assert 400 * 5 // 2 <= kg["n_edges"] <= 400 * 5
    assert kg["n_edges"] < 400 * 399 // 2 // 30
    assert min(n["degree"] for n in kg["nodes"]) >= 5


def test_any_k_is_read_from_the_cached_neighbours_and_nothing_moves():
    rows, _ = _topics(15, n_topics=3)
    base = KG._build_knowledge_graph("usr-k", rows, 0.0, len(rows))
    cached = json.loads(json.dumps(base))           # what the cache gives back
    for k in (1, 2, 8, KG.KG_MAX_K):
        direct = KG._build_knowledge_graph("usr-k", rows, 0.0, len(rows), k=k)
        served = KG._kg_select(cached, k)
        assert served["k"] == k and served["edges"] == direct["edges"]
        assert [(n["x"], n["y"]) for n in served["nodes"]] == [(n["x"], n["y"]) for n in base["nodes"]], (
            "the drawing stays put when the number of links changes")
    assert KG._kg_select(cached, 99)["k"] == KG.KG_MAX_K
    assert KG._kg_select(cached, 0)["k"] == 1
    assert cached["nodes"][0]["degree"] == base["nodes"][0]["degree"], "the cached payload is not altered"


def test_a_floor_only_takes_links_away():
    rows, _ = _topics(15)
    kg = KG._build_knowledge_graph("usr-floor", rows, 0.0, len(rows))
    floored = KG._kg_select(kg, 5, 0.6)
    assert _pairs(floored) <= _pairs(kg)
    assert all(e["weight"] >= 0.6 for e in floored["edges"]) and floored["min_similarity"] == 0.6


def test_the_hubs_are_the_most_connected_by_weighted_degree_not_the_most_relevant():
    """A hub every other article is nearest to, put LAST in relevance order."""
    rng = np.random.RandomState(2)
    dims = 64
    hub = np.zeros(dims)
    hub[0] = 1.0
    rows = []
    for i in range(30):
        v = hub.copy()
        v[i + 1] = 0.8
        rows.append(_row(500 + i, v + 0.02 * rng.normal(size=dims)))
    rows.append(_row(999, hub))
    kg = KG._build_knowledge_graph("usr-hub", rows, 0.0, len(rows))
    by_id = {n["id"]: n for n in kg["nodes"]}
    assert kg["hubs"][0] == 999
    assert kg["hubs"] != [r["id"] for r in rows[:5]], "not the first five by relevance"
    strengths = [by_id[i]["strength"] for i in kg["hubs"]]
    assert strengths == sorted(strengths, reverse=True)
    assert by_id[999]["strength"] == max(n["strength"] for n in kg["nodes"])
    assert by_id[999]["strength"] == pytest.approx(
        sum(e["weight"] for e in kg["edges"] if 999 in (e["source"], e["target"])), abs=1e-3)


def test_the_layout_is_deterministic_and_puts_similar_articles_together():
    rows, labels = _topics(30)
    a = KG._build_knowledge_graph("usr-layout", rows, 0.0, len(rows))
    b = KG._build_knowledge_graph("usr-layout", rows, 0.0, len(rows))
    pos = np.array([[n["x"], n["y"]] for n in a["nodes"]])
    assert pos.tolist() == [[n["x"], n["y"]] for n in b["nodes"]], "the same corpus, the same drawing"
    assert pos.min() >= 0.0 and pos.max() <= 1.0
    centres = np.array([pos[labels == t].mean(axis=0) for t in (0, 1)])
    nearer = np.argmin(((pos[:, None] - centres[None]) ** 2).sum(-1), axis=1)
    assert (nearer == labels).all(), "two topics are drawn apart: proximity follows similarity"
    d = np.sqrt(((pos[:, None] - pos[None]) ** 2).sum(-1))
    same = labels[:, None] == labels[None]
    np.fill_diagonal(same, False)
    assert d[same].mean() < d[labels[:, None] != labels[None]].mean()
    assert a["layout"] == "force"


def test_the_groups_are_the_clusters_tabs_and_a_group_of_one_is_none():
    rows = [_row(i, np.eye(12)[i]) for i in range(1, 11)]
    kg = KG._build_knowledge_graph("usr-groups", rows, 0.0, len(rows))
    assert kg["n_clusters"] == 0 and kg["clusters"] == [] and kg["groups"]["source"] is None
    membership = (
        [{"id": i, "cid": 0, "noise": False, "name": "Cluster 1", "words": ["dengue", "aedes", "vector", "x"]}
         for i in (1, 2, 3, 4)]
        + [{"id": 5, "cid": 1, "noise": False, "name": "Cluster 2", "words": ["alone"]}]
        + [{"id": i, "cid": -1, "noise": True, "name": "Unclassified", "words": []} for i in (6, 7)]
        + [{"id": i, "cid": 2, "noise": False, "name": "Cluster 3", "words": ["serology"]} for i in (9, 10)]
        + [{"id": 4242, "cid": 2, "noise": False, "name": "Cluster 3", "words": ["serology"]}])  # not drawn
    KG._kg_apply_groups(kg, membership, built_at="2026-11-06T08:00:00", stale=False)
    of = {n["id"]: n["cluster"] for n in kg["nodes"]}
    assert of == {1: 0, 2: 0, 3: 0, 4: 0, 5: -1, 6: -1, 7: -1, 8: -1, 9: 2, 10: 2}
    assert [(c["id"], c["size"], c["name"], c["label"]) for c in kg["clusters"]] == [
        (0, 4, "Cluster 1", "dengue, aedes, vector"), (2, 2, "Cluster 3", "serology")]
    assert kg["n_clusters"] == 2 and kg["n_ungrouped"] == 4
    assert kg["groups"] == {"source": "clustering", "stale": False, "built_at": "2026-11-06T08:00:00"}


def test_an_empty_graph_has_the_full_shape():
    kg = KG._build_knowledge_graph("usr-empty", [], 0.0, 0, counts={"relevant": 3})
    assert kg["n_nodes"] == kg["n_edges"] == kg["n_clusters"] == 0
    assert kg["nodes"] == kg["edges"] == kg["clusters"] == kg["hubs"] == []
    assert kg["n_relevant"] == 3 and kg["n_not_drawable"] == 3


# ── Against a real database ──────────────────────────────────────────────────
SID = "usr-simgraph-0001"
DOCS = range(9710, 9730)


@pytest.fixture()
def corpus(db_conn, engine):
    """Twelve drawable relevant articles in two topics (9710-9721); one with an abstract
    but no embedding (9723), one included by hand without either (9724), one included by
    hand below the threshold and drawable (9725); then what the gate keeps out: no abstract
    and no hand inclusion (9722, never retained on a score), excluded (9726), duplicate
    (9727), below the threshold (9728)."""
    def clean(cur):
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))

    abstract = "an abstract long enough to stand for the article in the graph"
    rows = [(i, abstract, 0.9, None, False, True) for i in range(9710, 9722)] + [
        (9722, None, 0.9, None, False, True),
        (9723, abstract, 0.9, None, False, False),
        (9724, None, 0.05, "included", False, False),
        (9725, abstract, 0.05, "included", False, True),
        (9726, abstract, 0.99, "excluded", False, True),
        (9727, abstract, 0.99, None, True, True),
        (9728, abstract, 0.10, None, False, True),
    ]
    with db_conn.cursor() as cur:
        clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Similarity graph', 'dengue', 'boolean', '{}')", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at)"
                    " VALUES (%s, 0.45, NOW())", (SID,))
        for (i, abst, sim, status, dup, embedded) in rows:
            cur.execute("INSERT INTO literature_document (id, title, abstract, is_duplicate, project_context, source,"
                        " doi, pmid) VALUES (%s, %s, %s, %s, 'literev', 'pubmed', %s, %s)",
                        (i, f"Article {i}", abst, dup, "10.1000/x.9710" if i == 9710 else None,
                         "31234567" if i == 9711 else None))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score,"
                        " screening_status) VALUES (%s, %s, %s, %s)", (SID, i, sim, status))
            if embedded:
                topic = i % 2
                cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type, embedding)"
                            " VALUES (%s, 0, %s, 'title_abstract', %s)",
                            (i, f"Article {i}", vector_literal(1.0 if topic else 0.1, 0.1 if topic else 1.0,
                                                               (i % 7) / 10)))
    yield db_conn
    with db_conn.cursor() as cur:
        clean(cur)


def test_the_graph_says_how_many_it_draws_of_how_many(corpus):
    kg = main._compute_user_kg(SID, max_nodes=10)
    assert kg["n_nodes"] == 10 and kg["max_nodes"] == 10
    assert kg["n_relevant"] == 15, "13 drawable, plus no embedding, plus the hand inclusion without either"
    assert kg["n_total"] == 13, "with an abstract and an embedding"
    assert kg["n_not_drawable"] == 2 and kg["n_included_not_drawable"] == 1
    assert kg["n_capped"] == 3, "drawable, left out by the cap of 10"
    ids = [n["id"] for n in kg["nodes"]]
    assert ids[0] == 9725, "the hand inclusion opens the relevance order"
    by_id = {n["id"]: n for n in kg["nodes"]}
    assert by_id[9710]["doi"] == "10.1000/x.9710" and by_id[9711]["pmid"] == "31234567"
    assert by_id[9725]["screening_status"] == "included"


def test_the_route_serves_every_k_from_one_cache_with_the_status_and_groups_of_now(corpus):
    client = app_client()
    first = client.get(f"/user-scenarios/{SID}/knowledge-graph?k=3", headers=KEY)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["k"] == 3 and "_knn" not in body and body["n_nodes"] == 13
    assert body["n_relevant"] == 15 and body["n_not_drawable"] == 2 and body["n_capped"] == 0
    assert all(0.0 <= n["x"] <= 1.0 and 0.0 <= n["y"] <= 1.0 for n in body["nodes"])
    assert body["groups"]["source"] is None and body["n_clusters"] == 0
    # A decision taken since, and the Clusters tab computed since: the cached graph
    # serves another k, and shows both.
    with corpus.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET screening_status = 'included' "
                    "WHERE scenario_id = %s AND document_id = 9712", (SID,))
    main._save_viz_cache(SID, "clustering", {"n_docs": 6, "clusters": [
        {"cluster_id": 0, "cluster_name": "Cluster 1", "is_noise": False, "top_words": ["aedes", "larvae"],
         "points": [{"id": i, "x": 0.0, "y": 0.0} for i in (9710, 9712, 9714)]},
        {"cluster_id": 1, "cluster_name": "Cluster 2", "is_noise": False, "top_words": ["alone"],
         "points": [{"id": 9711, "x": 0.0, "y": 0.0}]},
        {"cluster_id": -1, "cluster_name": "Unclassified", "is_noise": True, "top_words": [],
         "points": [{"id": 9713, "x": 0.0, "y": 0.0}]}]})
    again = client.get(f"/user-scenarios/{SID}/knowledge-graph?k=7", headers=KEY).json()
    assert again["k"] == 7 and again.get("from_cache") is True
    assert [(n["x"], n["y"]) for n in again["nodes"]] == [(n["x"], n["y"]) for n in body["nodes"]]
    by_id = {n["id"]: n for n in again["nodes"]}
    assert by_id[9712]["screening_status"] == "included"
    assert {i for i, n in by_id.items() if n["cluster"] == 0} == {9710, 9712, 9714}
    assert by_id[9711]["cluster"] == -1 and by_id[9713]["cluster"] == -1
    assert again["n_clusters"] == 1 and again["clusters"][0]["label"] == "aedes, larvae"
    assert again["groups"]["source"] == "clustering"
    assert again["hubs"] and len(again["hubs"]) <= KG.KG_HUBS


def test_a_graph_cached_before_the_neighbours_is_computed_again(corpus):
    """The all-pairs graph of before, cached without a version, is not served."""
    main._save_viz_cache(SID, "kg", {"scenario_id": SID, "n_nodes": 0, "n_edges": 0, "n_clusters": 0,
                                     "min_similarity": 0.35, "nodes": [], "edges": [], "clusters": []})
    body = app_client().get(f"/user-scenarios/{SID}/knowledge-graph", headers=KEY).json()
    assert body["version"] == KG.KG_VERSION and body["n_nodes"] == 13 and body["k"] == KG.KG_DEFAULT_K
    assert KG._kg_cache_usable(main._load_viz_cache(SID, "kg"))


def test_the_alias_passes_k():
    from fastapi.routing import APIRoute
    route = next(r for r in main.app.routes if isinstance(r, APIRoute)
                 and r.path == "/gesica/scenarios/{scenario_id}/knowledge-graph")
    assert "k" in {p.name for p in route.dependant.query_params}
