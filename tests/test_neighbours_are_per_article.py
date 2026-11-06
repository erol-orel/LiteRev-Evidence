"""Pairwise similarity is read per article, and computed exactly (api/neighbours.py).

The article similarity graph linked nearly every pair of the 400 articles it drew (audit of
5 November 2026, section 1). The Neighbours tool keeps, for each article of a scenario, its
NEIGHBOURS_K nearest articles of the same scenario, computed by pgvector's cosine distance to
every other article, and reads them four ways. Pinned here, on Postgres with pgvector and
vectors whose similarities are known:

- the stored neighbours are the exact top k of a brute-force computation, ids and
  similarities, across several batches; a cap keeps the first articles of the relevance
  order and says how many it left out; an article without an embedding is counted as left
  out, and a record already marked as a duplicate is never a member;
- near-duplicates: exactly the pairs above the threshold asked, each once; "same record"
  excludes the record not kept with the reason "duplicate", undoing it gives back the former
  decision, "companion" changes no decision, and the export lists the reviewers' word;
- possibly missed papers: never an excluded article, ranked by the similarity to the nearest
  included article; with nothing included, the relevant subset stands in, and the payload
  says why;
- outliers: the relevant articles by their mean similarity to their nearest relevant
  neighbours, lowest first;
- one article: its k nearest articles, exactly, and an article without an embedding says so;
- freshness: a read of a stale graph answers "computing" and computes it in the background;
  an article linked to the scenario makes the corpus graph stale, a decision does not (it
  changes no neighbour), while a decision that moves the relevant subset makes the relevant
  graph stale.
"""
from __future__ import annotations

import csv
import io
import random
import threading

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

import numpy as np

import main
from api import neighbours as N
from conftest import WRITE_HEADERS, app_client, has_pgvector, patch_app, vector_literal

SID = "usr-neighbours-test"
B = 9_470_000
D1, D2, D3, I1, C1, X1, C2, F1, E1, Z, R1 = (B + i for i in range(1, 12))
NEW, DUP = B + 12, B + 13

#: id -> (vector or None, screening status, similarity to the question). Threshold 0.45: the
#: relevant subset is D1, D2, I1, F1, E1 (no embedding) and R1; X1 is excluded.
CORPUS = {
    D1: ((1, 0, 0, 0), None, 0.80),
    D2: ((1, 0.02, 0, 0), "included", 0.80),
    D3: ((1, 0.4, 0, 0), None, 0.30),
    I1: ((0, 1, 0, 0), "included", 0.70),
    C1: ((0.05, 1, 0, 0), "pending", 0.20),
    X1: ((0, 1, 0.01, 0), "excluded", 0.60),
    C2: ((0, 1, 0.6, 0), None, 0.10),
    F1: ((0, 0, 0, 1), None, 0.90),
    E1: (None, None, 0.50),
    Z: ((0, 0, 1, 0), None, 0.05),
    R1: ((0.9, 0.1, 0, 0), None, 0.75),
}


def _wait() -> None:
    """Join the background computations the routes started."""
    for t in threading.enumerate():
        if t.name.startswith("neighbours-") and t is not threading.current_thread():
            t.join(120)


def _seed(cur, sid: str, corpus: dict) -> None:
    cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                "VALUES (%s, 'Neighbours', 'dengue', 'boolean', '{}')", (sid,))
    cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at) "
                "VALUES (%s, 0.45, NOW())", (sid,))
    for i, (vec, status, score) in corpus.items():
        _add(cur, sid, i, vec, status, score)


def _add(cur, sid: str, i: int, vec, status, score, duplicate: bool = False) -> None:
    cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context, doi, pmid, "
                "year, journal, is_duplicate) VALUES (%s, %s, %s, 'pubmed', 'literev', %s, %s, 2020, 'BMJ', %s) "
                "ON CONFLICT (id) DO NOTHING",
                (i, f"Article {i}", f"An abstract long enough to be scored, article {i}.", f"10.5555/nb.{i}",
                 str(i), duplicate))
    cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status, "
                "screening_reason) VALUES (%s, %s, %s, %s, %s)",
                (sid, i, score, status, "other" if status == "excluded" else None))
    if vec is not None:
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type, embedding) "
                    "VALUES (%s, 0, 'title and abstract', 'title_abstract', %s)", (i, vector_literal(*vec)))


@pytest.fixture()
def corpus(db_conn, monkeypatch):
    if not has_pgvector():
        pytest.skip("pgvector is not installed in the test database")
    patch_app(monkeypatch, "schedule_retrain", lambda sid: True)
    N._JOBS.clear()
    with db_conn.cursor() as cur:
        _seed(cur, SID, CORPUS)
    yield db_conn
    _wait()
    N._JOBS.clear()


def _cos(u, v) -> float:
    u, v = np.asarray(u, dtype=np.float32).astype(float), np.asarray(v, dtype=np.float32).astype(float)
    return float(u @ v / (np.linalg.norm(u) * np.linalg.norm(v)))


def _brute_top(vectors: dict, k: int) -> dict[int, list[tuple[int, float]]]:
    out = {}
    for a, va in vectors.items():
        sims = sorted(((b, _cos(va, vb)) for b, vb in vectors.items() if b != a), key=lambda x: (-x[1], x[0]))
        out[a] = sims[:k]
    return out


def _stored(conn, sid: str, scope: str) -> dict[int, list[tuple[int, float]]]:
    out: dict[int, list] = {}
    with conn.cursor() as cur:
        cur.execute("SELECT document_id, neighbour_id, similarity, rank FROM article_neighbours "
                    "WHERE scenario_id = %s AND scope = %s ORDER BY document_id, rank", (sid, scope))
        for doc, nb, sim, rank in cur.fetchall():
            assert rank == len(out.setdefault(doc, [])) + 1
            out[doc].append((nb, sim))
    return out


def _embedded(corpus: dict) -> dict:
    return {i: v for i, (v, _s, _x) in corpus.items() if v is not None}


def _ready(client, path: str) -> dict:
    """The route's payload once its graph is computed: the first read of a stale graph says
    "computing" and starts it."""
    first = client.get(path)
    assert first.status_code == 200, first.text
    if first.json()["status"] == "ready":
        return first.json()
    assert first.json()["status"] == "computing", first.json()
    _wait()
    again = client.get(path)
    assert again.status_code == 200 and again.json()["status"] == "ready", again.json()
    return again.json()


# ── Exact ────────────────────────────────────────────────────────────────────────────

def test_the_stored_neighbours_are_the_exact_top_k(db_conn, monkeypatch):
    if not has_pgvector():
        pytest.skip("pgvector is not installed in the test database")
    rng = random.Random(47)
    sid = "usr-neighbours-exact"
    corpus = {B + 100 + i: (tuple(rng.uniform(-1, 1) for _ in range(8)), None, 0.5) for i in range(30)}
    with db_conn.cursor() as cur:
        _seed(cur, sid, corpus)
    monkeypatch.setattr(N, "_BATCH", 7)                       # five batches, the last one short
    state = N.compute_neighbours(sid, N.SCOPE_CORPUS)
    assert state and state["n_articles"] == 30 and state["k"] == N.NEIGHBOURS_K
    got = _stored(db_conn, sid, N.SCOPE_CORPUS)
    want = _brute_top(_embedded(corpus), N.NEIGHBOURS_K)
    assert set(got) == set(want)
    for doc, row in want.items():
        assert [nb for nb, _ in got[doc]] == [nb for nb, _ in row], doc
        assert np.allclose([s for _, s in got[doc]], [s for _, s in row], atol=1e-5), doc
    # Fresh now: a second computation finds nothing to do.
    assert N.compute_neighbours(sid, N.SCOPE_CORPUS) is None


def test_the_graph_says_what_it_left_out(corpus, monkeypatch):
    with corpus.cursor() as cur:
        _add(cur, SID, DUP, (1, 0, 0, 0), None, 0.99, duplicate=True)
    N.compute_neighbours(SID, N.SCOPE_CORPUS)
    with main.engine.connect() as conn:
        fresh, info = N._graph_status(conn, SID, N.SCOPE_CORPUS, 0.45)
    assert fresh
    # Eleven records that are not duplicates, one without an embedding: ten in the graph.
    assert info["n_total"] == 11 and info["n_without_embedding"] == 1 and info["n_articles"] == 10
    stored = _stored(corpus, SID, N.SCOPE_CORPUS)
    assert E1 not in stored and DUP not in stored
    assert all(nb not in (E1, DUP) for row in stored.values() for nb, _ in row)
    # A cap keeps the first of the relevance order: the included ones, then by score.
    monkeypatch.setattr(N, "NEIGHBOURS_MAX_ARTICLES", 5)
    with main.engine.connect() as conn:
        fresh, info = N._graph_status(conn, SID, N.SCOPE_CORPUS, 0.45)
    assert not fresh and info["n_articles"] == 5 and info["n_beyond_cap"] == 5
    N.compute_neighbours(SID, N.SCOPE_CORPUS)
    assert set(_stored(corpus, SID, N.SCOPE_CORPUS)) == {D2, I1, F1, D1, R1}


# ── 1. Near-duplicates ───────────────────────────────────────────────────────────────

def _pairs_above(corpus: dict, threshold: float) -> set[tuple[int, int]]:
    vecs = _embedded(corpus)
    ids = sorted(vecs)
    return {(a, b) for i, a in enumerate(ids) for b in ids[i + 1:] if _cos(vecs[a], vecs[b]) >= threshold}


def test_the_duplicates_are_the_pairs_above_the_threshold(corpus):
    client = app_client()
    data = _ready(client, f"/user-scenarios/{SID}/neighbours/duplicates")
    got = {(p["a"]["id"], p["b"]["id"]) for p in data["pairs"]}
    assert got == _pairs_above(CORPUS, 0.95) and (D1, D2) in got and (D1, D3) not in got
    assert data["n_pairs"] == len(got) == data["n_undecided"]
    pair = next(p for p in data["pairs"] if (p["a"]["id"], p["b"]["id"]) == (D1, D2))
    assert pair["similarity"] == pytest.approx(_cos(CORPUS[D1][0], CORPUS[D2][0]), abs=1e-4)
    assert pair["a"]["doi"] == f"10.5555/nb.{D1}" and pair["a"]["pmid"] == str(D1)
    assert pair["b"]["status"] == "included" and pair["a"]["status"] == "pending"
    wider = client.get(f"/user-scenarios/{SID}/neighbours/duplicates?min_similarity=0.9").json()
    assert {(p["a"]["id"], p["b"]["id"]) for p in wider["pairs"]} == _pairs_above(CORPUS, 0.9)
    assert (D1, D3) in {(p["a"]["id"], p["b"]["id"]) for p in wider["pairs"]}
    assert client.get(f"/user-scenarios/{SID}/neighbours/duplicates?min_similarity=0.5").status_code == 422


def _status(conn, doc: int) -> tuple:
    with conn.cursor() as cur:
        cur.execute("SELECT screening_status, screening_reason, screening_notes, screened_by "
                    "FROM article_scenarios WHERE scenario_id = %s AND document_id = %s", (SID, doc))
        return cur.fetchone()


def test_same_record_excludes_the_other_as_a_duplicate_and_is_undone(corpus):
    client = app_client()
    _ready(client, f"/user-scenarios/{SID}/neighbours/duplicates")
    url = f"/user-scenarios/{SID}/neighbours/duplicates/decision"
    assert client.post(url, json={"document_id": D1, "other_id": D2, "decision": "same_record"}).status_code == 401
    r = client.post(url, headers=WRITE_HEADERS, json={"document_id": D2, "other_id": D1, "decision": "same_record"})
    assert r.status_code == 200, r.text
    # The included one is kept, the other is excluded as its duplicate, by the key that said so.
    assert r.json()["kept_id"] == D2 and r.json()["statuses"] == {str(D1): "excluded", str(D2): "included"}
    status, reason, notes, by = _status(corpus, D1)
    assert (status, reason, by) == ("excluded", "duplicate", "master") and f"LR{D2}" in notes
    listed = client.get(f"/user-scenarios/{SID}/neighbours/duplicates").json()
    pair = next(p for p in listed["pairs"] if (p["a"]["id"], p["b"]["id"]) == (D1, D2))
    assert pair["decision"] == "same_record" and pair["kept_id"] == D2
    # The pairs nobody judged come first.
    assert listed["n_undecided"] == listed["n_pairs"] - 1 and listed["pairs"][-1]["decision"] == "same_record"
    # Exported, with the record kept and no reviewer's name.
    export = client.get(f"/user-scenarios/{SID}/neighbours/duplicates/export")
    assert export.status_code == 200 and "attachment" in export.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(export.text.lstrip("﻿"))))
    assert [(x["ID"], x["other_ID"], x["decision"], x["kept_ID"]) for x in rows] == [
        (f"LR{D1}", f"LR{D2}", "same_record", f"LR{D2}")]
    assert tuple(rows[0]) == N.DUPLICATE_EXPORT_COLUMNS and float(rows[0]["similarity"]) > 0.99
    # A companion report of the same study: the exclusion is given back, both records stay.
    r = client.post(url, headers=WRITE_HEADERS, json={"document_id": D1, "other_id": D2, "decision": "companion"})
    assert r.status_code == 200 and r.json()["statuses"] == {str(D1): "pending", str(D2): "included"}
    assert _status(corpus, D1)[0] is None
    # Undecided forgets the pair.
    r = client.post(url, headers=WRITE_HEADERS, json={"document_id": D1, "other_id": D2, "decision": "undecided"})
    assert r.status_code == 200 and r.json()["decision"] is None
    assert client.get(f"/user-scenarios/{SID}/neighbours/duplicates/export").text.count("\n") == 1
    bad = client.post(url, headers=WRITE_HEADERS, json={"document_id": D1, "other_id": D1, "decision": "distinct"})
    assert bad.status_code == 422
    bad = client.post(url, headers=WRITE_HEADERS, json={"document_id": D1, "other_id": D2, "decision": "merge"})
    assert bad.status_code == 422


def test_same_record_moves_the_inclusion_to_the_record_kept(corpus):
    client = app_client()
    url = f"/user-scenarios/{SID}/neighbours/duplicates/decision"
    r = client.post(url, headers=WRITE_HEADERS,
                    json={"document_id": D1, "other_id": D2, "decision": "same_record", "keep_id": D1})
    assert r.status_code == 200 and r.json()["statuses"] == {str(D1): "included", str(D2): "excluded"}
    r = client.post(url, headers=WRITE_HEADERS, json={"document_id": D1, "other_id": D2, "decision": "distinct"})
    assert r.json()["statuses"] == {str(D1): "pending", str(D2): "included"}


# ── 2. Possibly missed papers ────────────────────────────────────────────────────────

def test_missed_papers_never_list_an_excluded_one_and_follow_the_included(corpus):
    client = app_client()
    data = _ready(client, f"/user-scenarios/{SID}/neighbours/missed")
    assert data["targets"] == {"mode": "included", "n": 2, "n_included": 2, "reason": None}
    ids = [c["id"] for c in data["candidates"]]
    # X1 is the nearest of all to I1, and a reviewer excluded it: never listed.
    assert X1 not in ids and D2 not in ids and I1 not in ids and E1 not in ids
    included = [CORPUS[D2][0], CORPUS[I1][0]]
    want = sorted(((c, max(_cos(CORPUS[c][0], t) for t in included)) for c in (D1, D3, C1, C2, F1, Z, R1)),
                  key=lambda x: (-x[1], x[0]))
    assert ids == [c for c, _ in want]
    assert [c["similarity"] for c in data["candidates"]] == pytest.approx([s for _, s in want], abs=1e-4)
    first = data["candidates"][0]
    assert first["id"] == D1 and first["nearest"]["id"] == D2 and first["relevant"] is True
    assert next(c for c in data["candidates"] if c["id"] == C1)["nearest"]["id"] == I1
    assert data["n_candidates"] == 7 and data["n_linked"] == 7
    assert client.get(f"/user-scenarios/{SID}/neighbours/missed?limit=2").json()["candidates"][1]["id"] == C1


def test_with_nothing_included_the_relevant_subset_stands_in(corpus):
    with corpus.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET screening_status = NULL WHERE scenario_id = %s "
                    "AND screening_status = 'included'", (SID,))
    data = _ready(app_client(), f"/user-scenarios/{SID}/neighbours/missed")
    assert data["targets"]["mode"] == "relevant" and data["targets"]["reason"] == "none_included"
    assert {c["id"] for c in data["candidates"]} == {D3, C1, C2, Z}
    assert all(not c["relevant"] for c in data["candidates"])


# ── 3. Outliers ──────────────────────────────────────────────────────────────────────

def test_outliers_are_the_least_similar_to_their_relevant_neighbours(corpus):
    data = _ready(app_client(), f"/user-scenarios/{SID}/neighbours/outliers")
    relevant = {i: CORPUS[i][0] for i in (D1, D2, I1, F1, R1)}
    mean = {a: float(np.mean([s for _, s in row])) for a, row in _brute_top(relevant, N.NEIGHBOURS_K).items()}
    want = sorted(mean, key=lambda a: (mean[a], a))
    assert [o["id"] for o in data["outliers"]] == want and want[0] == F1
    assert [o["mean_similarity"] for o in data["outliers"]] == pytest.approx([mean[a] for a in want], abs=1e-4)
    assert data["n_scored"] == 5 and data["graph"]["n_without_embedding"] == 1      # E1
    assert data["median_mean_similarity"] == pytest.approx(float(np.median(list(mean.values()))), abs=1e-4)


# ── 4. One article ───────────────────────────────────────────────────────────────────

def test_the_neighbours_of_one_article_are_exact(corpus):
    client = app_client()
    data = client.get(f"/user-scenarios/{SID}/neighbours/article/{D1}").json()
    assert data["status"] == "ready" and data["article"]["id"] == D1 and not data["no_embedding"]
    want = _brute_top(_embedded(CORPUS), N.NEIGHBOURS_K)[D1]
    assert [n["id"] for n in data["neighbours"]] == [b for b, _ in want]
    assert [n["similarity"] for n in data["neighbours"]] == pytest.approx([s for _, s in want], abs=1e-4)
    assert data["neighbours"][0]["id"] == D2 and data["n_compared"] == 9 and data["n_without_embedding"] == 1
    # The excluded neighbour is shown, with its status: the reviewer sees it.
    assert next(n for n in data["neighbours"] if n["id"] == X1)["status"] == "excluded"
    none = client.get(f"/user-scenarios/{SID}/neighbours/article/{E1}").json()
    assert none["no_embedding"] is True and none["neighbours"] == []
    assert client.get(f"/user-scenarios/{SID}/neighbours/article/{B + 999}").status_code == 404


# ── Freshness ────────────────────────────────────────────────────────────────────────

def test_a_corpus_move_recomputes_and_a_decision_does_not(corpus):
    client = app_client()
    _ready(client, f"/user-scenarios/{SID}/neighbours/duplicates")
    _ready(client, f"/user-scenarios/{SID}/neighbours/outliers")
    # A decision that moves the relevant subset (R1 leaves it): the outliers are computed
    # again, the corpus graph is still the right one.
    r = client.post(f"/user-scenarios/{SID}/articles/{R1}/screen?status=excluded&reason=other",
                    headers=WRITE_HEADERS)
    assert r.status_code == 200
    with main.engine.connect() as conn:
        assert N._graph_status(conn, SID, N.SCOPE_CORPUS, 0.45)[0] is True
        assert N._graph_status(conn, SID, N.SCOPE_RELEVANT, 0.45)[0] is False
    outliers = _ready(client, f"/user-scenarios/{SID}/neighbours/outliers")
    assert R1 not in {o["id"] for o in outliers["outliers"]}
    # An article linked to the scenario, below the threshold: the corpus graph is stale, the
    # read says so and computes it again; the new article is the near-duplicate of D1.
    with corpus.cursor() as cur:
        _add(cur, SID, NEW, (1, 0.001, 0, 0), None, 0.1)
    first = client.get(f"/user-scenarios/{SID}/neighbours/duplicates").json()
    assert first["status"] == "computing" and first["graph"]["n_articles"] == 11
    _wait()
    data = client.get(f"/user-scenarios/{SID}/neighbours/duplicates").json()
    assert data["status"] == "ready" and data["graph"]["n_articles"] == 11
    assert (D1, NEW) in {(p["a"]["id"], p["b"]["id"]) for p in data["pairs"]}


def test_a_failed_computation_is_said_and_not_retried_at_once(corpus, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no vector type here")
    monkeypatch.setattr(N, "compute_neighbours", boom)
    client = app_client()
    # The thread may fail before the first answer is written: "computing" or already "error".
    assert client.get(f"/user-scenarios/{SID}/neighbours/missed").json()["status"] in ("computing", "error")
    _wait()
    data = client.get(f"/user-scenarios/{SID}/neighbours/missed").json()
    assert data["status"] == "error" and "no vector type" in data["error"]
    assert client.get("/user-scenarios/usr-does-not-exist/neighbours/missed").status_code == 404
