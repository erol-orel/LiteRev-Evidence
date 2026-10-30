"""A read route only reads: it starts no work, registers nobody, and the key decides the rest.

Audit of 28 October 2026, work package 2 (authorisation consistency). Several GET routes
did more than read when called without a key, each for one of two reasons: a handler
declared with `Depends(require_api_key...)` was called as a plain function, so FastAPI
never evaluated its dependency; or a read did a write "for convenience".

- GET /scenarios/{id}/variables started the LLM generation (A6-01, A11-02).
- GET .../double-blind/queue and .../decisions registered the reviewer code they were
  given, so the first read with a mistyped code took the second reviewer's seat for good
  (A3-22, A11-04).
- The GESICA clustering alias lost the key check of a forced recompute (A7-08, A11-03),
  the knowledge-graph alias lost the cache and the bounds of its twin (A7-09, A11-09), and
  the root alias passed a `Query` object as `lang` (A7-11).
- GET .../search-strategy regenerated and stored the strategy on every read (A2-18, A8-09).
- GET .../concept-graph?refresh=true recomputed the map and overwrote the cache (A11-26).
- /model/run and /model/monitor served what is computed from the uploaded data without
  the key that /model/data asks (A6-12).
- The corpus page started a scoring pass beside a running populate (A3-06, A4-24).
- PATCH /scenarios/{id}/settings created a settings row for any id, and treated the
  dormant rerank threshold as a move of the corpus (A3-26).

The alias route table itself is pinned by test_an_alias_carries_the_guards_of_its_twin.py.
"""
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

import main  # noqa: E402
import api.relevance as R  # noqa: E402
import api.variables as V  # noqa: E402
from api.double_blind import _ensure_reviewer_registry  # noqa: E402
from conftest import patch_app  # noqa: E402

SID = "usr-read-only-test"
KEY = {"X-API-Key": "test-write-key"}
WRONG = {"X-API-Key": "not-the-key"}
BOOLEAN = '"avian influenza"[tiab] AND poultry[tiab]'
TABLES = (("scenario_reviewer", "scenario_id"), ("scenario_settings", "scenario_id"),
          ("user_scenarios", "id"))


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


@pytest.fixture()
def scenario(db_conn):
    try:
        with main.engine.connect():
            pass
    except Exception:                                        # noqa: BLE001
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("SELECT to_regclass('scenario_settings') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_scenario_settings_table()
        _ensure_reviewer_registry()
        for t, col in TABLES:
            cur.execute(f"DELETE FROM {t} WHERE {col} = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Read only', 'avian influenza', 'boolean', '{}')", (SID,))
        db_conn.commit()
    yield db_conn
    with db_conn.cursor() as cur:
        for t, col in TABLES:
            cur.execute(f"DELETE FROM {t} WHERE {col} = %s", (SID,))
        db_conn.commit()


# ── Variables: a GET says where the generation stands, it never starts it ─────

def test_reading_the_variables_starts_no_generation(scenario, monkeypatch):
    patch_app(monkeypatch, "_get_above_threshold_articles", lambda sid, thr, full_rows=0, **k: [{"id": 1}])
    # The route asks "is there one?" with its own EXISTS now (WP-18, A6-24).
    patch_app(monkeypatch, "_has_above_threshold_articles", lambda sid, thr=None: True)
    patch_app(monkeypatch, "scenario_can", lambda sid, cap, conn=None: True)

    def _never(*a, **k):
        raise AssertionError("a GET started the variables generation")
    patch_app(monkeypatch, "generate_scenario_variables", _never)
    monkeypatch.delitem(V._VARIABLES_GENERATION_JOBS, SID, raising=False)
    c = _client()
    r = c.get(f"/scenarios/{SID}/variables?lang=en")
    assert r.status_code == 200, r.text[:200]
    assert r.json()["status"] == "not_generated"
    assert "button" in r.json()["message"]
    # A running job reads as generating, a failed one as its error: no relaunch either way.
    monkeypatch.setitem(V._VARIABLES_GENERATION_JOBS, SID, {"status": "running", "started_at": time.time()})
    assert c.get(f"/scenarios/{SID}/variables?lang=en").json()["status"] == "generating"
    monkeypatch.setitem(V._VARIABLES_GENERATION_JOBS, SID, {"status": "error", "error": "boom"})
    body = c.get(f"/scenarios/{SID}/variables").json()
    assert body["status"] == "error" and body["message"] == "boom"
    # The POST is the way, and it carries the key.
    assert c.post(f"/scenarios/{SID}/variables/generate").status_code == 401


# ── Double blind: the reads know a code, the POST registers it ───────────────

def test_the_queue_and_the_history_register_nobody(scenario):
    c = _client()
    for path in ("queue", "decisions"):
        r = c.get(f"/user-scenarios/{SID}/double-blind/{path}", params={"reviewer_code": "R-9001"})
        assert r.status_code == 404, (path, r.status_code, r.text[:200])
        assert "register" in r.json()["detail"]
    with scenario.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM scenario_reviewer WHERE scenario_id = %s", (SID,))
        assert cur.fetchone()[0] == 0, "a read registered the code"
    # Registration is the POST, with the key; the reads then know the code.
    assert c.post(f"/user-scenarios/{SID}/double-blind/register?reviewer_code=R-9001").status_code == 401
    r = c.post(f"/user-scenarios/{SID}/double-blind/register?reviewer_code=R-9001", headers=KEY)
    assert r.status_code == 200 and r.json()["reviewer"] == 1
    with main.engine.connect() as conn:
        assert main._reviewer_index_lookup(conn, SID, "R-9001") == 1


# ── GESICA aliases: the guards and the bounds of the twin ────────────────────

def test_a_forced_recompute_through_the_clustering_alias_needs_the_key(scenario, monkeypatch):
    patch_app(monkeypatch, "get_user_scenario_clustering",
              lambda sid, force_refresh=False, lang=None: {"status": "cache", "forced": force_refresh})
    c = _client()
    assert c.get(f"/gesica/scenarios/{SID}/clustering?force_refresh=true").status_code == 401
    assert c.get(f"/gesica/scenarios/{SID}/clustering?force_refresh=true", headers=WRONG).status_code == 401
    # The plain read is not what the key guards, and the key opens the recompute.
    assert c.get(f"/gesica/scenarios/{SID}/clustering").json()["forced"] is False
    assert c.get(f"/gesica/scenarios/{SID}/clustering?force_refresh=true", headers=KEY).json()["forced"] is True


def test_the_knowledge_graph_alias_is_bounded_and_served_from_the_cache(scenario, monkeypatch):
    c = _client()
    for bad in ("max_nodes=20000", "max_nodes=5", "min_similarity=2"):
        assert c.get(f"/gesica/scenarios/{SID}/knowledge-graph?{bad}").status_code == 422, bad
    patch_app(monkeypatch, "_load_viz_cache",
              lambda sid, col, ttl=None: {"nodes": [], "edges": [], "served": "cache"} if col == "kg" else None)

    def _never(*a, **k):
        raise AssertionError("the alias recomputed a cached graph")
    patch_app(monkeypatch, "_compute_user_kg", _never)
    r = c.get(f"/gesica/scenarios/{SID}/knowledge-graph")
    assert r.status_code == 200, r.text[:200]
    assert r.json()["served"] == "cache"


def test_the_root_alias_passes_the_language_it_was_given(monkeypatch):
    patch_app(monkeypatch, "get_scenario_detail", lambda sid, lang=None: {"id": sid, "lang": lang})
    c = _client()
    assert c.get(f"/gesica/scenarios/{SID}?lang=en").json()["lang"] == "en"
    assert c.get(f"/gesica/scenarios/{SID}").json()["lang"] is None   # None, not a Query object


# ── Model: the three routes that read the uploaded data ask the same key ─────

def test_the_model_routes_ask_the_key_that_model_data_asks(scenario):
    c = _client()
    for path in ("model/run", "model/monitor", "model/data"):
        assert c.get(f"/scenarios/{SID}/{path}").status_code == 401, path
        assert c.get(f"/scenarios/{SID}/{path}", headers=WRONG).status_code == 401, path
    for path in ("model/run", "model/monitor"):
        assert c.get(f"/scenarios/{SID}/{path}", headers=KEY).status_code in (200, 404), path


# ── Search strategy: a visitor's read is a read ──────────────────────────────

def test_a_visitor_reading_the_strategy_does_not_regenerate_it(scenario, monkeypatch):
    def _never(query):
        raise AssertionError("the strategy was regenerated without the key")
    patch_app(monkeypatch, "_generate_search_strategy", _never)
    c = _client()
    for headers in ({}, WRONG):
        r = c.get(f"/user-scenarios/{SID}/search-strategy", headers=headers)
        assert r.status_code == 200, r.text[:200]
        assert r.json()["degraded"] is True and r.json()["general"] == "avian influenza"
    with scenario.cursor() as cur:
        cur.execute("SELECT search_strategy FROM user_scenarios WHERE id = %s", (SID,))
        assert cur.fetchone()[0] is None, "a visitor's read wrote the scenario"
    # With the key (the scenario page sends it), the degraded strategy is regenerated and stored.
    patch_app(monkeypatch, "_generate_search_strategy",
              lambda query: {"general": BOOLEAN, "pubmed": BOOLEAN, "explanation": "", "synonyms": []})
    body = c.get(f"/user-scenarios/{SID}/search-strategy", headers=KEY).json()
    assert body["general"] == BOOLEAN and not body.get("degraded")
    with scenario.cursor() as cur:
        cur.execute("SELECT search_strategy->>'general' FROM user_scenarios WHERE id = %s", (SID,))
        assert cur.fetchone()[0] == BOOLEAN


# ── Concept map: a refresh overwrites the cache, so it asks the key ──────────

def test_refreshing_the_concept_map_needs_the_key_on_both_routes(monkeypatch):
    patch_app(monkeypatch, "get_user_scenario_concept_graph_payload",
              lambda sid, refresh=False: {"kind": "concepts", "refresh": refresh})
    # The concept-graph path sits on the 30-per-minute "expensive" limit, shared by every
    # test of the run (one client address): these eight calls must not spend the budget
    # of the next file, nor inherit an exhausted one.
    main.expensive_limiter.history.clear()
    try:
        c = _client()
        for path in (f"/user-scenarios/{SID}/concept-graph", f"/gesica/scenarios/{SID}/concept-graph"):
            assert c.get(f"{path}?refresh=true").status_code == 401, path
            assert c.get(f"{path}?refresh=true", headers=WRONG).status_code == 401, path
            assert c.get(path).json()["refresh"] is False
            assert c.get(f"{path}?refresh=true", headers=KEY).json()["refresh"] is True
    finally:
        main.expensive_limiter.history.clear()


# ── Scoring: no pass is started beside a running populate or pipeline ────────

def test_a_read_does_not_start_a_scoring_pass_beside_a_running_populate(monkeypatch):
    import threading
    monkeypatch.setattr(R, "_AUTOSCORE", {})
    monkeypatch.setattr(R, "_rerank_job_active", lambda sid: False)
    monkeypatch.setattr(R, "_claim_rerank_job", lambda sid: "job-1")
    monkeypatch.setattr(R, "_retryable_unscored", lambda sid: 5)
    started: list = []

    class _Thread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            started.append(1)
    monkeypatch.setattr(threading, "Thread", _Thread)
    state = {"populate_status": "running", "pipeline_status": None}
    patch_app(monkeypatch, "_get_user_scenario_or_404", lambda sid: {"id": sid, "query": "q", **state})
    assert R._maybe_autorerank("usr-busy") is False and started == []
    state.update(populate_status="done", pipeline_status="starting")
    assert R._maybe_autorerank("usr-busy") is False and started == []
    state.update(pipeline_status="running")
    assert R._maybe_autorerank("usr-busy") is False and started == []
    # Once both have ended, the same read launches the pass it used to launch.
    state.update(pipeline_status="done")
    assert R._maybe_autorerank("usr-busy") is True and started == [1]


# ── Settings: a real scenario, and a dormant field is not a move ─────────────

def test_settings_for_an_unknown_scenario_are_a_404_not_a_row(scenario):
    r = _client().patch("/scenarios/usr-nobody-here/settings", json={"similarity_threshold": 0.5}, headers=KEY)
    assert r.status_code == 404, r.text[:200]
    with scenario.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM scenario_settings WHERE scenario_id = 'usr-nobody-here'")
        assert cur.fetchone()[0] == 0


def test_a_dormant_rerank_threshold_moves_nothing(scenario, monkeypatch):
    moved: list = []
    patch_app(monkeypatch, "mark_corpus_moved", lambda conn, sid: moved.append(sid))
    considered: list = []
    monkeypatch.setattr(R, "_corpus_already_ingested", lambda sid: considered.append(sid) or False)
    c = _client()
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", False)
    body = c.patch(f"/scenarios/{SID}/settings", json={"rerank_threshold": 0.3}, headers=KEY).json()
    assert body["status"] == "updated" and body["rerank_threshold_dormant"] is True
    assert body["rebuild"] is None and moved == [] and considered == []
    # Switched on, the same field cuts the corpus, so it moves it.
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    body = c.patch(f"/scenarios/{SID}/settings", json={"rerank_threshold": 0.3}, headers=KEY).json()
    assert body["rebuild"] == "no_corpus" and moved == [SID] and considered == [SID]
    # The similarity threshold always does.
    c.patch(f"/scenarios/{SID}/settings", json={"similarity_threshold": 0.5}, headers=KEY)
    assert moved == [SID, SID]
