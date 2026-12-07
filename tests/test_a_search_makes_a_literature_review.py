"""A search makes a literature review; a scenario becomes predictive when someone says so.

The owner's decision of 6 November 2026. Every search created a scenario that was predictive by
default (NULL in `user_scenarios.kind`), and its pipeline then paid, after the corpus, the two
steps that only serve a forecast: the variables and model spec, and the recommended actions.
Most questions end in a synthesis, so:

- a new search writes `kind = 'review'` on the scenario it creates (`NEW_SCENARIO_KIND`), and
  its pipeline makes neither paid call; a creation may still ask for a predictive scenario;
- the scenarios that exist keep their nature: NULL still reads predictive, and a search run
  again on an existing scenario does not change it;
- a read of a review's recommended actions starts nothing, and the completeness panel calls
  them not applicable, as it does the spec;
- a review switched to predictive starts both steps at once, and the answer says what became
  of each: never silently skipped. When the pipeline's own rule holds them (a threshold to
  choose first), the answer says that too.

And the key route the interface reads to show only what a key can do: `GET /access/me` names
its role among the three the gate knows (master, user, read-only).

Pinned on Postgres.
"""
from __future__ import annotations

import hashlib
import threading
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient

import main
from api import actions as A
from api import core as C
from api import pipeline as P
from api import scenarios as SC
from api import variables as V
from api.outputs import NOT_APPLICABLE, scenario_outputs
from api.scenario_store import KIND_PREDICTIVE, KIND_REVIEW, NEW_SCENARIO_KIND
from conftest import WRITE_HEADERS, patch_app

QUERY = "kind-test rsv AND wastewater surveillance"
STRATEGY = {"general": QUERY, "pubmed": QUERY}
DOC = 987301
PREFIX = "kind-test "


def _forget(cur) -> None:
    cur.execute("SELECT id FROM user_scenarios WHERE query LIKE %s", (PREFIX + "%",))
    for (sid,) in cur.fetchall():
        for table in ("article_scenarios", "scenario_settings"):
            cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        SC._user_scenario_pipeline_jobs.pop(sid, None)
        SC._user_scenario_populate_jobs.pop(sid, None)
        V._VARIABLES_GENERATION_JOBS.pop(sid, None)
        for lang in ("en", "fr"):
            A._ACTIONS_JOBS.pop(f"{sid}:{lang}", None)
    cur.execute("DELETE FROM document_chunk WHERE document_id = %s", (DOC,))
    cur.execute("DELETE FROM literature_document WHERE id = %s", (DOC,))


@pytest.fixture()
def clean(db_conn):
    main._ensure_user_scenarios_table()
    SC._ensure_pipeline_done_at()
    with db_conn.cursor() as cur:
        _forget(cur)
    yield db_conn
    with db_conn.cursor() as cur:
        _forget(cur)


def _create(client, **extra):
    """A search's scenario, as the search page creates it (the strategy given: no thread)."""
    body = {"name": "Kind test", "query": QUERY, "mode": "boolean", "filters": {}, "result_count": 0,
            "pinned": False, "search_strategy": STRATEGY, **extra}
    return client.post("/user-scenarios?lang=en", headers=dict(WRITE_HEADERS), json=body)


def _kind_in_db(conn, sid: str):
    with conn.cursor() as cur:
        cur.execute("SELECT kind FROM user_scenarios WHERE id = %s", (sid,))
        return cur.fetchone()[0]


def _with_a_corpus(conn, sid: str, chosen: bool = True) -> None:
    """One relevant article, the search done (the pipeline reuses the corpus), and a chosen
    threshold, so that the paid steps run rather than wait for one."""
    with conn.cursor() as cur:
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context) "
                    "VALUES (%s, 'RSV in wastewater', 'An abstract about RSV in sewage.', 'test', 'literev') "
                    "ON CONFLICT DO NOTHING", (DOC,))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES (%s, %s, 0.9) ON CONFLICT DO NOTHING", (sid, DOC))
        cur.execute("UPDATE user_scenarios SET populate_status = 'done' WHERE id = %s", (sid,))
        if chosen:
            cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, "
                        "similarity_threshold_set_at, updated_at) VALUES (%s, 0.45, NOW(), NOW()) "
                        "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45, "
                        "similarity_threshold_set_at = NOW()", (sid,))


class _Paid:
    """The two paid predictive generators, recorded instead of called."""

    def __init__(self, monkeypatch):
        self.calls: list[str] = []
        self.done = {"variables": threading.Event(), "actions": threading.Event()}

        def _variables(sid, lang=None, **_k):
            self.calls.append("variables")
            self.done["variables"].set()
            return {"predictor_variables": [], "_meta": {}}

        def _actions(sid, lang=None, **_k):
            self.calls.append("actions")
            self.done["actions"].set()
            return ["Act on the evidence"]
        patch_app(monkeypatch, "_generate_variables_from_pico", _variables)
        patch_app(monkeypatch, "_generate_recommended_actions", _actions)


def _quiet_pipeline(monkeypatch) -> None:
    """The steps after the corpus that are not under test, quiet (the same stubs as the
    ceiling's tests): no key, so the PICO, metadata and extraction skip on their own."""
    patch_app(monkeypatch, "_precompute_user_kg", lambda *a, **k: None)
    patch_app(monkeypatch, "_clustering_docs", lambda *a, **k: ([], 0))
    patch_app(monkeypatch, "_precompute_concept_graph", lambda *a, **k: {})
    patch_app(monkeypatch, "_build_evidence_brief", lambda *a, **k: {})
    patch_app(monkeypatch, "store_evidence_brief", lambda *a, **k: None)
    patch_app(monkeypatch, "_generate_evidence_brief_llm", lambda *a, **k: None)
    patch_app(monkeypatch, "_default_seir_projection", lambda *a, **k: None)


# ── A new search is a review ─────────────────────────────────────────────────

def test_the_nature_of_a_new_search_is_the_review():
    assert NEW_SCENARIO_KIND == KIND_REVIEW


def test_a_new_searchs_scenario_is_a_literature_review(clean):
    r = _create(TestClient(main.app))
    assert r.status_code == 201, r.text
    assert r.json()["kind"] == KIND_REVIEW
    assert _kind_in_db(clean, r.json()["id"]) == KIND_REVIEW, "written, not left NULL (which reads predictive)"


def test_a_creation_may_still_ask_for_a_predictive_scenario_and_no_unknown_nature(clean):
    client = TestClient(main.app)
    r = _create(client, kind="predictive", name="Kind test predictive")
    assert r.status_code == 201, r.text
    assert r.json()["kind"] == KIND_PREDICTIVE and _kind_in_db(clean, r.json()["id"]) == KIND_PREDICTIVE
    assert _create(client, kind="prediction").status_code == 422


def test_a_search_run_again_keeps_the_nature_of_the_scenario_it_finds(clean):
    """An existing scenario keeps its nature: NULL (every scenario made before) is predictive,
    and the same search run again returns it unchanged."""
    with clean.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                    "VALUES ('usr-kind-test-old', 'Old', %s, 'boolean', '{}', FALSE)", (QUERY,))
    r = _create(TestClient(main.app))
    assert r.status_code == 201, r.text
    assert r.json()["id"] == "usr-kind-test-old"
    assert r.json()["kind"] == KIND_PREDICTIVE
    assert _kind_in_db(clean, "usr-kind-test-old") is None


def test_a_reviews_pipeline_makes_no_paid_predictive_call(clean, monkeypatch):
    sid = _create(TestClient(main.app)).json()["id"]
    _with_a_corpus(clean, sid)
    paid = _Paid(monkeypatch)
    _quiet_pipeline(monkeypatch)
    P._run_user_scenario_full_pipeline(sid, QUERY, {}, lang="en")
    assert paid.calls == [], "a review paid for a forecast"
    steps = SC._user_scenario_pipeline_jobs[sid]["steps"]
    for step in ("variables", "actions"):
        assert steps[step]["status"] == "skipped", (step, steps[step])
        assert "Revue de littérature" in steps[step]["reason"], "the step says why"
    assert SC._user_scenario_pipeline_jobs[sid]["overall_status"] == "done"


def test_the_same_pipeline_on_a_predictive_scenario_pays_both(clean, monkeypatch):
    """The control of the test above: the stubs are reached when the nature asks for them."""
    sid = _create(TestClient(main.app), kind="predictive").json()["id"]
    _with_a_corpus(clean, sid)
    paid = _Paid(monkeypatch)
    _quiet_pipeline(monkeypatch)
    P._run_user_scenario_full_pipeline(sid, QUERY, {}, lang="en")
    assert paid.calls == ["variables", "actions"]


def test_a_read_of_a_reviews_actions_starts_nothing_and_the_panel_says_not_applicable(clean, monkeypatch):
    sid = _create(TestClient(main.app)).json()["id"]
    _with_a_corpus(clean, sid)
    paid = _Paid(monkeypatch)
    out = A.get_recommended_actions(sid, lang="en")
    assert out["status"] == "not_applicable" and out["reason_code"] == "review_scenario"
    assert f"{sid}:en" not in A._ACTIONS_JOBS and paid.calls == []
    rows = {o["key"]: o for o in scenario_outputs(sid, lang="en")["outputs"]}
    assert rows["actions"]["state"] == NOT_APPLICABLE and rows["actions"]["rebuild"] is None


def test_actions_a_predictive_past_produced_are_still_served_on_a_review(clean):
    sid = _create(TestClient(main.app)).json()["id"]
    with clean.cursor() as cur:
        cur.execute("INSERT INTO scenario_settings (scenario_id, recommended_actions_json, updated_at) "
                    "VALUES (%s, '{\"en\": [\"Kept\"]}'::jsonb, NOW()) ON CONFLICT (scenario_id) "
                    "DO UPDATE SET recommended_actions_json = EXCLUDED.recommended_actions_json", (sid,))
    out = A.get_recommended_actions(sid, lang="en")
    assert out["status"] == "ready" and out["actions"] == ["Kept"]


# ── The switch to predictive starts what the review skipped ─────────────────

def _switch(client, sid: str, kind: str = "predictive"):
    return client.patch(f"/user-scenarios/{sid}?lang=en", headers=dict(WRITE_HEADERS), json={"kind": kind})


def test_switching_a_review_to_predictive_starts_the_predictive_steps(clean, monkeypatch):
    client = TestClient(main.app)
    sid = _create(client).json()["id"]
    _with_a_corpus(clean, sid)
    paid = _Paid(monkeypatch)
    r = _switch(client, sid)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == KIND_PREDICTIVE
    steps = body["predictive_steps"]
    assert steps["status"] == "started", steps
    assert (steps["variables"], steps["actions"]) == ("started", "started")
    for name in ("variables", "actions"):
        assert paid.done[name].wait(10), f"{name} was not started"
    assert sorted(paid.calls) == ["actions", "variables"]


def test_a_switch_keeps_what_a_predictive_past_produced(clean, monkeypatch):
    client = TestClient(main.app)
    sid = _create(client).json()["id"]
    _with_a_corpus(clean, sid)
    with clean.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET variables_json = '{\"model_spec\": {\"outcome\": \"kept\"}}'::jsonb, "
                    "recommended_actions_json = '{\"en\": [\"Kept\"]}'::jsonb WHERE scenario_id = %s", (sid,))
    paid = _Paid(monkeypatch)
    steps = _switch(client, sid).json()["predictive_steps"]
    assert steps == {"status": "present", "variables": "present", "actions": "present", "reason": None}
    assert paid.calls == []


def test_a_switch_the_threshold_holds_says_so_instead_of_skipping_in_silence(clean, monkeypatch):
    """The pipeline's rule for its paid steps: without a chosen threshold, they run on the
    default only up to PIPELINE_AUTO_ENRICH_MAX_ARTICLES relevant papers (0: never)."""
    monkeypatch.setenv("PIPELINE_AUTO_ENRICH_MAX_ARTICLES", "0")
    client = TestClient(main.app)
    sid = _create(client).json()["id"]
    _with_a_corpus(clean, sid, chosen=False)
    paid = _Paid(monkeypatch)
    steps = _switch(client, sid).json()["predictive_steps"]
    assert steps["status"] == "waiting" and steps["reason"], steps
    assert paid.calls == []


def test_a_switch_during_a_pipeline_that_has_not_reached_them_leaves_them_to_it(clean, monkeypatch):
    client = TestClient(main.app)
    sid = _create(client).json()["id"]
    _with_a_corpus(clean, sid)
    paid = _Paid(monkeypatch)
    SC._user_scenario_pipeline_jobs[sid] = {
        "overall_status": "running", "started_at": time.time(), "heartbeat": time.time(),
        "steps": {"pico": {"status": "running"}, "variables": {"status": "pending"},
                  "actions": {"status": "pending"}}}
    steps = _switch(client, sid).json()["predictive_steps"]
    assert steps["status"] == "in_pipeline"
    assert paid.calls == []


def test_a_switch_during_a_search_leaves_them_to_the_pipeline_that_follows(clean, monkeypatch):
    """A search that runs chains its pipeline, which reads the nature at its variables step:
    starting the paid steps at the switch too would pay twice, on the corpus of before."""
    client = TestClient(main.app)
    sid = _create(client).json()["id"]
    _with_a_corpus(clean, sid)
    paid = _Paid(monkeypatch)
    SC._user_scenario_populate_jobs[sid] = {"status": "running", "started_at": time.time(),
                                            "heartbeat": time.time()}
    steps = _switch(client, sid).json()["predictive_steps"]
    assert steps["status"] == "in_pipeline", steps
    assert paid.calls == []


def test_a_pipeline_that_will_wait_for_a_threshold_is_not_promised(clean, monkeypatch):
    """Without a chosen threshold, the running pipeline skips the paid steps: the answer says
    `waiting`, not that the pipeline makes them."""
    monkeypatch.setenv("PIPELINE_AUTO_ENRICH_MAX_ARTICLES", "0")
    client = TestClient(main.app)
    sid = _create(client).json()["id"]
    _with_a_corpus(clean, sid, chosen=False)
    paid = _Paid(monkeypatch)
    SC._user_scenario_pipeline_jobs[sid] = {
        "overall_status": "running", "started_at": time.time(), "heartbeat": time.time(),
        "steps": {"pico": {"status": "running"}, "variables": {"status": "pending"},
                  "actions": {"status": "pending"}}}
    steps = _switch(client, sid).json()["predictive_steps"]
    assert steps["status"] == "waiting" and steps["reason"], steps
    assert paid.calls == []


def test_only_a_switch_from_review_starts_anything(clean, monkeypatch):
    client = TestClient(main.app)
    sid = _create(client, kind="predictive").json()["id"]
    _with_a_corpus(clean, sid)
    paid = _Paid(monkeypatch)
    assert "predictive_steps" not in _switch(client, sid).json(), "already predictive: nothing to start"
    assert "predictive_steps" not in _switch(client, sid, "review").json()
    assert paid.calls == []


# ── The route that names a key's role ────────────────────────────────────────

MASTER = "test-write-key"
U_KEY, R_KEY = "lrk_" + "K" * 43, "lrk_" + "L" * 43
U, R = "usk-test-role-u", "usk-test-role-r"


@pytest.fixture()
def gate(db_conn, monkeypatch):
    main._ensure_user_scenarios_table()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    C.forget_access_cache()
    C.user_key_failures.clear()
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-test-role-%'")
        for uid, name, key, ro in ((U, "Ula", U_KEY, False), (R, "Tour", R_KEY, True)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix, read_only) VALUES (%s, %s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10], ro))
    yield TestClient(main.app)
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-test-role-%'")
    C.forget_access_cache()


def test_the_role_of_a_key_is_one_of_three():
    assert C.caller_role(C.MASTER_CALLER) == "master"
    assert C.caller_role(C.Caller("user", "u1", "Ula")) == "user"
    assert C.caller_role(C.Caller("user", "u2", "Tour", read_only=True)) == "read_only"


def test_access_me_names_the_role_of_every_valid_key(gate):
    def me(key: str):
        return gate.get("/access/me", headers={"X-API-Key": key})
    assert me(MASTER).json() == {"role": "master", "kind": "master", "read_only": False, "name": None,
                               "previews": list(C.KNOWN_PREVIEWS), "guest": False}
    assert me(U_KEY).json() == {"role": "user", "kind": "user", "read_only": False, "name": "Ula", "previews": [], "guest": False}
    assert me(R_KEY).json() == {"role": "read_only", "kind": "user", "read_only": True, "name": "Tour", "previews": [], "guest": False}
    assert gate.get("/access/me").status_code == 401
    assert me("lrk_" + "Z" * 43).status_code == 401, "an unknown key has no role"
