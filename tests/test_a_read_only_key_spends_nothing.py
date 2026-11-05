"""A read-only key starts no paid work, even on a read.

The read-only key (the public demo tour's, PR #452) is refused every request but a read, and
the reads that ask for a recomputation. A few plain reads still produced on a cache miss what
they show, and paid for it: the recommended actions, the variables in the other language,
the cluster summaries (and the whole clustering when none is stored), the automatic scoring
of a corpus page. Each now asks `may_spend()`, which the access gate sets for the request it
lets through: a read-only key gets what is stored, as when the model is unavailable, and a
user key or the master key behaves as before.

Pinned on Postgres with the gate on, end to end through the middleware (the route runs in the
thread pool, so the flag must reach it there), and per trigger with the flag set by hand.
"""
from __future__ import annotations

import hashlib

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient

import main
from api import actions as ACT
from api import clustering as CL
from api import core as C
from api import relevance as REL
from api import variables as V

MASTER = "test-write-key"
R_KEY, A_KEY = "lrk_" + "S" * 43, "lrk_" + "T" * 43
R, A = "usk-test-spend-r", "usk-test-spend-a"
SR, SA = "usr-spendtest-r", "usr-spendtest-a"


@pytest.fixture
def client(db_conn, monkeypatch):
    main._ensure_user_scenarios_table()
    main._ensure_scenario_settings_table()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    C.forget_access_cache()
    C.user_key_failures.clear()
    # The rate limiters are the process's, shared with every test before this one: run in
    # file order, the suite had spent the test client's budget on the expensive paths
    # (`/recommended-actions` is one) by the time it came here, and the read answered 429.
    monkeypatch.setattr(C.expensive_limiter, "is_allowed", lambda ip: True)
    monkeypatch.setattr(C.global_expensive_limiter, "is_allowed", lambda ip: True)

    def purge(cur):
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id LIKE 'usr-spendtest-%'")
        cur.execute("DELETE FROM user_scenarios WHERE id LIKE 'usr-spendtest-%'")
        cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-test-spend-%'")
    with db_conn.cursor() as cur:
        purge(cur)
        for uid, name, key, ro in ((R, "Tour", R_KEY, True), (A, "Alice", A_KEY, False)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix, read_only) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10], ro))
        for sid, owner in ((SR, R), (SA, A)):
            cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id) "
                        "VALUES (%s, %s, 'measles', %s)", (sid, f"scenario {sid}", owner))
    for sid in (SR, SA):
        for lang in ("fr", "en"):
            ACT._ACTIONS_JOBS.pop(f"{sid}:{lang}", None)
        CL._clustering_jobs.pop(sid, None)
    yield TestClient(main.app)
    for sid in (SR, SA):
        for lang in ("fr", "en"):
            ACT._ACTIONS_JOBS.pop(f"{sid}:{lang}", None)
        CL._clustering_jobs.pop(sid, None)
    with db_conn.cursor() as cur:
        purge(cur)
    C.forget_access_cache()


@pytest.fixture
def read_only_flag():
    """The flag the gate sets, set by hand for a direct call."""
    token = C._read_only_request.set(True)
    yield
    C._read_only_request.reset(token)


def test_a_request_without_the_gate_may_spend():
    assert C.may_spend() is True


def test_the_recommended_actions_are_not_generated_for_a_read_only_key(client, monkeypatch):
    started = []
    monkeypatch.setattr(ACT, "_generate_recommended_actions",
                        lambda sid, lang=None: started.append(sid) or [])
    r = client.get(f"/scenarios/{SR}/recommended-actions?lang=en", headers={"X-API-Key": R_KEY})
    assert r.status_code == 200, r.text[:200]
    assert r.json()["status"] == "empty"
    assert f"{SR}:en" not in ACT._ACTIONS_JOBS, "no job was started"
    assert started == []
    # The same read with a user key that may write starts the generation, as before: the
    # flag does not carry over from one request to the next.
    r = client.get(f"/scenarios/{SA}/recommended-actions?lang=en", headers={"X-API-Key": A_KEY})
    assert r.status_code == 200
    assert r.json()["status"] in ("generating", "error"), r.json()
    assert f"{SA}:en" in ACT._ACTIONS_JOBS


def test_no_clustering_is_computed_for_a_read_only_key(client, monkeypatch):
    ran = []
    monkeypatch.setattr(CL, "_run_clustering_background", lambda *a, **k: ran.append(a))
    r = client.get(f"/user-scenarios/{SR}/clustering?lang=en", headers={"X-API-Key": R_KEY})
    assert r.status_code == 200, r.text[:200]
    assert r.json()["status"] == "not_started"
    assert SR not in CL._clustering_jobs and ran == []
    r = client.get(f"/user-scenarios/{SA}/clustering?lang=en", headers={"X-API-Key": A_KEY})
    assert r.status_code == 200
    assert CL._clustering_jobs.get(SA, {}).get("status") == "running"


def test_stored_clusters_are_served_untranslated_to_a_read_only_key(read_only_flag, monkeypatch):
    stored = {"clusters": [{"id": 0, "label": "Vaccination", "summary": "Couverture vaccinale"}],
              "lang": "fr"}
    monkeypatch.setattr(CL, "_get_user_scenario_or_404", lambda sid: {"id": sid})
    monkeypatch.setattr(CL, "_load_viz_cache", lambda sid, kind: stored)
    monkeypatch.setattr(CL, "_clusters_have_lang", lambda payload, want: False)
    monkeypatch.setattr(CL, "_summaries_given_up", lambda payload, want: False)
    monkeypatch.setenv("OPENAI_API_KEY", "present")
    relocalised = []
    monkeypatch.setattr(CL, "_relocalize_clustering_background", lambda *a: relocalised.append(a))
    out = CL.get_user_scenario_clustering(SR, force_refresh=False, lang="en", poll=False)
    assert relocalised == [] and SR not in CL._clustering_jobs
    assert out.get("status") != "running"


def test_the_variables_are_served_in_their_stored_language_to_a_read_only_key(read_only_flag,
                                                                               monkeypatch):
    def no_call(*a, **k):
        raise AssertionError("a read-only key paid a translation")
    monkeypatch.setattr(V, "_translate_variables", no_call)
    base = {"variables": [{"name": "taux de vaccination"}]}
    out = V._get_localized_variables(SR, "en", base_variables=base, variables_lang="fr",
                                     variables_i18n={})
    assert out is base


def test_a_corpus_page_starts_no_scoring_for_a_read_only_key(read_only_flag, monkeypatch):
    def no_read(*a, **k):
        raise AssertionError("the scoring pass was considered")
    monkeypatch.setattr(REL, "_rerank_job_active", no_read)
    assert REL._maybe_autorerank(SR) is False
