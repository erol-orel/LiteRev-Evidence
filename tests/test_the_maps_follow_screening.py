"""The maps are computed on the relevant set, so none may outlive it unmarked.

The visualisation cache (themes, similarity graph, concept map) lives 30 days. It was
reset when the threshold moved, on a narrowing and on a living review, but not when a
reviewer included or excluded an article, nor when the corpus was rebuilt: a hand
inclusion stayed missing from the three maps for up to a month, with nothing to flag it.
And the last clustering was also kept in memory by the process, which served it again
as soon as the database copy had been cleared, until the next restart.
"""
import json

import pytest

pytest.importorskip("fastapi")

import main
from conftest import patch_app, app_client as _client, WRITE_HEADERS as KEY

SID = "usr-mapsfollow-0001"
R1, R2 = "R-5101", "R-5102"
_PAYLOAD = {"n_docs": 3, "n_docs_total": 3, "lang": "fr", "method": "test",
            "clusters": [{"cluster_id": 0, "cluster_name": "A", "is_noise": False, "n_docs": 3,
                          "top_words": [], "summary": "", "summaries": {"fr": "x"},
                          "points": [{"id": 1, "x": 0.0, "y": 0.0}]}]}


@pytest.fixture()
def corpus(db_conn, monkeypatch, engine):
    monkeypatch.setitem(main._clustering_jobs, SID, {"status": "done", "result": _PAYLOAD,
                                                     "persisted": True})
    with db_conn.cursor() as cur:
        for t, col in (("user_scenarios", "id"), ("scenario_settings", "scenario_id"),
                       ("scenario_reviewer", "scenario_id"), ("double_blind_audit", "scenario_id")):
            cur.execute(f"DELETE FROM {t} WHERE {col} = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Maps follow', 'dengue', 'boolean', '{}')", (SID,))
        cur.executemany("INSERT INTO literature_document (id, title, abstract, source, project_context)"
                        " VALUES (%s, %s, %s, 'pubmed', 'literev')",
                        [(i, f"Paper {i}", "an abstract long enough to be screened") for i in (1, 2, 3, 4)])
        cur.executemany("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s, %s, %s)", [(SID, 1, 0.9), (SID, 2, 0.8), (SID, 3, 0.2), (SID, 4, 0.1)])
    _fill_caches()
    yield db_conn
    with db_conn.cursor() as cur:
        for t, col in (("user_scenarios", "id"), ("scenario_settings", "scenario_id"),
                       ("scenario_reviewer", "scenario_id"), ("double_blind_audit", "scenario_id")):
            cur.execute(f"DELETE FROM {t} WHERE {col} = %s", (SID,))


def _fill_caches() -> None:
    for col in ("clustering", "kg", "concepts"):
        main._save_viz_cache(SID, col, _PAYLOAD)
    main._clustering_jobs[SID] = {"status": "done", "result": _PAYLOAD, "persisted": True}


def _caches(conn) -> tuple:
    """CE QUE CHAQUE CARTE DIT D'ELLE-MÊME après l'événement, dans l'ordre : thèmes,
    graphe de similarité, carte des concepts.

      - "fresh" : construite après le dernier mouvement du corpus ;
      - "stale" : gardée, mais plus vieille que lui, et servie comme telle (les deux
        dates partent avec le payload, cf. `_load_viz_cache`) ;
      - "gone"  : effacée, parce qu'elle ne coûte rien à refaire.

    Suivre le corpus ne veut plus dire disparaître pour ce qui a été payé : le clustering
    porte un résumé écrit par groupe, et un seul article changeant de côté le détruisait.
    La carte des concepts, elle, n'est qu'un comptage des annotations rangées sur chaque
    article (le payé, jamais effacé) : elle est effacée et recomptée à la lecture, sans
    appel au modèle (6 novembre 2026). Ce qui compte, et que ce fichier vérifie, est
    qu'AUCUNE ne continue de passer pour celle du corpus actuel."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT clustering_json, clustering_generated_at,
                   knowledge_graph_json, kg_generated_at,
                   concept_graph_json, concept_graph_generated_at, corpus_moved_at
            FROM scenario_settings WHERE scenario_id = %s
        """, (SID,))
        row = cur.fetchone()
    if not row:
        return ("gone", "gone", "gone")
    moved = row[6]

    def _state(payload, built):
        if payload is None:
            return "gone"
        if moved and built and built < moved:
            return "stale"
        return "fresh"

    return (_state(row[0], row[1]), _state(row[2], row[3]), _state(row[4], row[5]))


def test_a_hand_inclusion_moves_the_three_maps(corpus):
    assert _caches(corpus) == ("fresh", "fresh", "fresh")
    r = _client().post(f"/user-scenarios/{SID}/articles/3/screen?status=included", headers=KEY)
    assert r.status_code == 200, r.text
    assert _caches(corpus) == ("stale", "gone", "gone"), "a map still passes for the current corpus"
    assert SID not in main._clustering_jobs, "the clustering held in memory would be served again"


def test_a_decision_that_moves_no_article_keeps_them(corpus):
    """`pending` on an article never judged changes no side of the gate."""
    _client().post(f"/user-scenarios/{SID}/articles/4/screen?status=pending", headers=KEY)
    assert _caches(corpus) == ("fresh", "fresh", "fresh")


def test_a_decision_is_a_move_only_when_it_crosses_the_gate(corpus):
    """The side is the gate's, not the status's (audit A3-18): excluding a paper below the
    threshold leaves the relevant subset, and its order, as they were, and dated every
    paid map stale all the same."""
    c = _client()
    assert c.post(f"/user-scenarios/{SID}/articles/4/screen?status=excluded", headers=KEY).status_code == 200
    assert _caches(corpus) == ("fresh", "fresh", "fresh"), "a decision that moved no article dated the maps"
    # Excluding a paper that was IN (above the threshold) moves it out.
    assert c.post(f"/user-scenarios/{SID}/articles/1/screen?status=excluded", headers=KEY).status_code == 200
    assert _caches(corpus) == ("stale", "gone", "gone")


def _moved_at(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT corpus_moved_at FROM scenario_settings WHERE scenario_id = %s", (SID,))
        row = cur.fetchone()
    return row[0] if row else None


def test_an_inclusion_inside_the_gate_reorders_and_the_graph_follows(corpus):
    """Paper 1 is above the threshold: including it moves no article in or out, so nothing
    paid is dated (A3-18). But it now leads the relevance order (`relevance_order_sql`),
    and the similarity graph draws its 400 nodes in that order: its cache, free and 30 days
    long, was served without the inclusion and read current (review of WP-13). It goes;
    the paid maps, and the clustering held in memory, stay. Back to pending, it reorders
    again."""
    c = _client()
    assert c.post(f"/user-scenarios/{SID}/articles/1/screen?status=included", headers=KEY).status_code == 200
    assert _caches(corpus) == ("fresh", "gone", "gone"), "the graph kept the order of before"
    assert _moved_at(corpus) is None, "a reorder dated the paid maps"
    assert SID in main._clustering_jobs, "a paid clustering was dropped for a reorder"
    _fill_caches()
    assert c.post(f"/user-scenarios/{SID}/articles/1/screen?status=pending", headers=KEY).status_code == 200
    assert _caches(corpus) == ("fresh", "gone", "gone")
    assert _moved_at(corpus) is None


def test_a_double_blind_agreement_and_an_arbitration_move_them_too(corpus):
    c = _client()
    vote = lambda doc, status, code: c.post(
        f"/user-scenarios/{SID}/double-blind/decision", headers=KEY,
        json={"article_id": doc, "status": status, "reviewer_code": code})
    assert vote(1, "excluded", R1).status_code == 200
    assert _caches(corpus) == ("fresh", "fresh", "fresh")          # one vote decides nothing
    vote(1, "excluded", R2)
    assert _caches(corpus) == ("stale", "gone", "gone")
    _fill_caches()
    vote(2, "included", R1)
    vote(2, "excluded", R2)                               # a conflict: still pending
    assert _caches(corpus) == ("fresh", "fresh", "fresh")
    r = c.post(f"/user-scenarios/{SID}/double-blind/resolve?article_id=2&final_status=excluded",
               headers=KEY)
    assert r.status_code == 200, r.text
    assert _caches(corpus) == ("stale", "gone", "gone")


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


def _rebuild_dropping(corpus, monkeypatch, dropped: list[int]):
    """A rebuild whose boolean match leaves `dropped` out of the corpus: the real freeze
    (`_set_scenario_corpus`) deletes their links and dates what that does to the relevant
    subset, the scoring that follows changing nothing."""
    import threading
    monkeypatch.setattr(threading, "Thread", _SyncThread)
    patch_app(monkeypatch, "_generate_search_strategy", lambda q: {"general": "dengue"})
    patch_app(monkeypatch, "_boolean_corpus_ids",
              lambda boolean, filters: [i for i in (1, 2, 3, 4) if i not in dropped])
    patch_app(monkeypatch, "_dedup_scenario_links", lambda sid, **kw: 0)
    patch_app(monkeypatch, "_load_prisma_identification", lambda sid: None)
    patch_app(monkeypatch, "_store_prisma_identification", lambda sid, figs: None)
    patch_app(monkeypatch, "_run_semantic_rerank_inline", lambda sid, q, report=None, **k: 0)
    patch_app(monkeypatch, "_run_cross_encoder_rerank", lambda *a, **k: {"scored": 0})
    out = main.rebuild_corpus(SID)
    assert out["status"] == "started"
    assert main._RERANK_JOBS[SID]["status"] == "done"


def test_a_corpus_rebuild_moves_them(corpus, monkeypatch):
    """Even when the scoring that follows changes nothing: a relevant paper left the
    corpus with its link (paper 2, above the threshold)."""
    _rebuild_dropping(corpus, monkeypatch, [2])
    assert _caches(corpus) == ("stale", "gone", "gone")


def test_a_rebuild_that_moves_only_links_outside_the_gate_keeps_them(corpus, monkeypatch):
    """Paper 4 is below the threshold: its link leaving changes no relevant article, and
    a rebuild compared the raw link set, so it dated every paid map (audit A3-18)."""
    _rebuild_dropping(corpus, monkeypatch, [4])
    assert _caches(corpus) == ("fresh", "fresh", "fresh")


def test_moving_the_threshold_also_forgets_the_clustering_held_in_memory(corpus):
    r = _client().patch(f"/scenarios/{SID}/settings", json={"similarity_threshold": 0.5}, headers=KEY)
    assert r.status_code == 200, r.text
    assert _caches(corpus) == ("stale", "gone", "gone") and SID not in main._clustering_jobs


def test_a_cleared_cache_is_not_resurrected_from_memory(corpus, monkeypatch):
    """Every invalidation (threshold, narrowing, living review, screening) clears the
    database copy; a result the job had written there is then stale, not a fallback."""
    import threading
    started: list = []
    monkeypatch.setattr(threading, "Thread", lambda target=None, args=(), daemon=None: started.append(target)
                        or _SyncThread(target=lambda *a: None))
    with corpus.cursor() as cur:            # what subsets and the living review do: SQL only
        cur.execute("UPDATE scenario_settings SET clustering_json = NULL, clustering_generated_at = NULL"
                    " WHERE scenario_id = %s", (SID,))
    main._clustering_jobs[SID] = {"status": "done", "result": _PAYLOAD, "persisted": True}
    status = main.get_user_scenario_clustering_status(SID, "fr")
    assert status["status"] == "not_started"
    res = main.get_user_scenario_clustering(SID, False, "fr")
    assert res["status"] == "running" and started, "the stale clustering was served from memory"
    # A result the database never received (a corpus too small, a failed write) is still
    # served from memory, as before.
    small = {"scenario_id": SID, "n_docs": 2, "clusters": [], "message_code": "insufficient_corpus"}
    main._clustering_jobs[SID] = {"status": "done", "result": small}
    assert main.get_user_scenario_clustering(SID, False, "fr")["n_docs"] == 2
    assert json.dumps(main.get_user_scenario_clustering_status(SID, "fr"))
