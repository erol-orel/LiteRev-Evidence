"""Every route needs a key, and a user's key sees only its own scenarios.

Until 31 October 2026 every GET answered without a key: the list of scenarios with their names
and queries, their counts, their full CSV exports and the brief PDF, to anyone. The owner asked
for a key on everything and one key per user, so that the users' scenarios are not shared, the
current key staying valid.

What this file pins, on a real Postgres with the gate on (api/core.py, `access_refusal`):

- without a key, or with a wrong or revoked one, every route answers 401; /health stays open;
- the master key (WRITE_API_KEY) sees everything, as before;
- a user key sees its own scenarios only: the list, /activity and the folders are filtered, and
  a scenario of another user, or one made before the keys (no owner), answers 404 on its
  routes, by path, by query string and by request body, as if it did not exist;
- a user key creates scenarios that are its own, and two users' identical searches stay two;
- a user key cannot call the routes that act on the whole server (403);
- the admin panel (X-Admin-Key) issues a key once, keeps only its hash, revokes it, and hands
  a scenario to a user;
- with the gate off (the rest of the suite), a user key opens nothing.
"""
from __future__ import annotations

import hashlib

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient

import main
from api import core as C

MASTER = "test-write-key"
ADMIN = "a" * 48
A_KEY, B_KEY = "lrk_" + "A" * 43, "lrk_" + "B" * 43
A, B = "usk-test-aaaa", "usk-test-bbbb"
SA, SB_, LEGACY = "usr-keytest-a", "usr-keytest-b", "usr-keytest-0"


@pytest.fixture
def gate(db_conn, monkeypatch):
    """Two users with a scenario each, a scenario from before the keys, the gate on."""
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    monkeypatch.setattr(C, "ADMIN_API_KEY", ADMIN)
    C.forget_access_cache()
    C.user_key_failures.clear()
    C.admin_failures.clear()
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id LIKE 'usr-keytest-%'")
        cur.execute("DELETE FROM user_scenario_folders WHERE id LIKE 'fld-keytest-%'")
        cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-test-%'")
        for uid, name, key in ((A, "Alice", A_KEY), (B, "Bob", B_KEY)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix) VALUES (%s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10]))
        for sid, owner in ((SA, A), (SB_, B), (LEGACY, None)):
            cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id, pipeline_status) "
                        "VALUES (%s, %s, 'measles', %s, 'running')", (sid, f"scenario {sid}", owner))
    client = TestClient(main.app)
    yield client
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id LIKE 'usr-keytest-%' OR owner_user_id LIKE 'usk-test-%'")
        cur.execute("DELETE FROM user_scenario_folders WHERE owner_user_id LIKE 'usk-test-%'")
        cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-test-%' OR name = 'Carol (test)'")
    C.forget_access_cache()


def _ids(resp) -> set[str]:
    assert resp.status_code == 200, (resp.status_code, resp.text[:300])
    return {s["id"] for s in resp.json() if str(s.get("id", "")).startswith("usr-keytest-")}


def _not_the_gate(resp) -> bool:
    """The route itself answered: neither the gate's 401, 403 nor its 404."""
    if resp.status_code in (401, 403):
        return False
    return not (resp.status_code == 404 and resp.json().get("detail") == "Scenario not found")


def test_without_a_key_nothing_but_health_answers(gate):
    assert gate.get("/user-scenarios").status_code == 401
    assert gate.get(f"/user-scenarios/{SA}/counts").status_code == 401
    assert gate.get("/corpus/stats").status_code == 401
    assert gate.post("/ask/stream/filtered", json={"question": "what works?"}).status_code == 401
    assert gate.get("/user-scenarios", headers={"X-API-Key": "lrk_" + "Z" * 43}).status_code == 401
    assert gate.get("/user-scenarios", headers={"X-API-Key": "wrong"}).status_code == 401
    assert gate.get("/health").status_code != 401


def test_the_master_key_sees_everything(gate):
    h = {"X-API-Key": MASTER}
    assert _ids(gate.get("/user-scenarios", headers=h)) == {SA, SB_, LEGACY}
    for sid in (SA, SB_, LEGACY):
        assert _not_the_gate(gate.get(f"/user-scenarios/{sid}/counts", headers=h)), sid
    running = {i["scenario_id"] for i in gate.get("/activity", headers=h).json()["running"]}
    assert {SA, SB_, LEGACY} <= running


def test_a_user_sees_its_own_scenarios_only(gate):
    h = {"X-API-Key": A_KEY}
    assert _ids(gate.get("/user-scenarios", headers=h)) == {SA}
    assert _not_the_gate(gate.get(f"/user-scenarios/{SA}/counts", headers=h))
    for other in (SB_, LEGACY, "usr-does-not-exist"):
        for path in (f"/user-scenarios/{other}/counts", f"/user-scenarios/{other}/corpus/export",
                     f"/scenarios/{other}/rerank/status", f"/user-scenarios/{other}"):
            r = gate.get(path, headers=h)
            assert r.status_code == 404 and r.json()["detail"] == "Scenario not found", (path, r.status_code)
        r = gate.delete(f"/user-scenarios/{other}", headers=h)
        assert r.status_code == 404, "a write on another's scenario is refused the same way"
    running = {i["scenario_id"] for i in gate.get("/activity", headers=h).json()["running"]}
    assert SA in running and not running & {SB_, LEGACY}


def test_a_scenario_in_a_query_string_or_a_body_is_checked_too(gate):
    h = {"X-API-Key": A_KEY}
    r = gate.get(f"/corpus/stats?scenario_id={SB_}", headers=h)
    assert r.status_code == 404 and r.json()["detail"] == "Scenario not found"
    r = gate.delete(f"/alerts/unsubscribe?email=a@example.org&scenario_id={SB_}", headers=h)
    assert r.status_code == 404
    r = gate.post("/ask/stream/filtered", json={"question": "what works?", "scenario_id": SB_}, headers=h)
    assert r.status_code == 404, "refused before any model call"
    r = gate.post("/alerts/subscribe", json={"email": "a@example.org", "scenario_id": SB_}, headers=h)
    assert r.status_code == 404


def test_a_user_cannot_act_on_the_whole_server(gate):
    h = {"X-API-Key": A_KEY}
    # A scenario that does not exist answers the gate's 404. The old prefix of the built-in
    # scenarios, removed on 7 November 2026, is a scenario's route no more: like any path that
    # is not one, it stays the master key's (for which it is a 404).
    r = gate.get("/user-scenarios/x/detail", headers=h)
    assert r.status_code == 404 and r.json()["detail"] == "Scenario not found"
    assert gate.get("/gesica/scenarios/x/detail", headers=h).status_code == 403
    assert gate.get("/gesica/scenarios", headers=h).status_code == 403
    for method, path in (("GET", "/llm-usage"), ("GET", "/enrichment/jobs"),
                         ("GET", "/alerts/subscriptions"), ("GET", "/corpus/fulltext-stats"),
                         ("POST", "/admin/corpus-maintenance"), ("POST", "/living-review/run"),
                         ("POST", "/living-review/trigger"), ("GET", "/openapi.json"),
                         ("GET", "/library/overview")):
        r = gate.request(method, path, headers=h)
        assert r.status_code == 403, (method, path, r.status_code)
    assert gate.get("/corpus/stats", headers=h).status_code not in (401, 403), "the shared library is read"
    assert gate.get("/enrichment/status", headers=h).status_code not in (401, 403)
    # The background batches: for one of its scenarios only, never the whole server's.
    assert gate.get("/enrichment/jobs", headers=h).status_code == 403
    assert gate.get(f"/enrichment/jobs?scenario_id={SB_}", headers=h).status_code == 404
    assert gate.get(f"/enrichment/jobs?scenario_id={SA}", headers=h).status_code not in (401, 403, 404)


def test_a_user_creates_its_own_scenarios_and_two_users_keep_two(gate, db_conn):
    # With its strategy given and unpinned, a creation starts no background work.
    body ={"name": "keytest same search", "query": "keytest same query", "search_strategy": {"q": "x"}}
    ra = gate.post("/user-scenarios", json=body, headers={"X-API-Key": A_KEY})
    rb = gate.post("/user-scenarios", json=body, headers={"X-API-Key": B_KEY})
    assert ra.status_code == 201 and rb.status_code == 201, (ra.text[:200], rb.text[:200])
    ida, idb = ra.json()["id"], rb.json()["id"]
    assert ida != idb, "the same search by two users is two scenarios"
    with db_conn.cursor() as cur:
        cur.execute("SELECT id, owner_user_id FROM user_scenarios WHERE id = ANY(%s)", ([ida, idb],))
        assert dict(cur.fetchall()) == {ida: A, idb: B}
    assert ida in {s["id"] for s in gate.get("/user-scenarios", headers={"X-API-Key": A_KEY}).json()}
    assert idb not in {s["id"] for s in gate.get("/user-scenarios", headers={"X-API-Key": A_KEY}).json()}


def test_folders_are_per_user(gate):
    ha, hb = {"X-API-Key": A_KEY}, {"X-API-Key": B_KEY}
    r = gate.post("/user-scenario-folders", json={"name": "Alice's"}, headers=ha)
    assert r.status_code == 201, r.text[:200]
    fid = r.json()["id"]
    assert fid in {f["id"] for f in gate.get("/user-scenario-folders", headers=ha).json()}
    assert fid not in {f["id"] for f in gate.get("/user-scenario-folders", headers=hb).json()}
    assert gate.patch(f"/user-scenario-folders/{fid}", json={"name": "taken"}, headers=hb).status_code == 404
    assert gate.delete(f"/user-scenario-folders/{fid}", headers=hb).status_code == 404
    assert gate.delete(f"/user-scenario-folders/{fid}", headers=ha).status_code == 200


def test_the_admin_panel_issues_revokes_and_hands_over(gate, db_conn):
    adm = {"X-Admin-Key": ADMIN}
    r = gate.post("/admin/users", json={"name": "Carol (test)", "email": "Carol@Example.org"}, headers=adm)
    assert r.status_code == 201, r.text[:200]
    key, user = r.json()["key"], r.json()["user"]
    assert key.startswith("lrk_") and user["key_prefix"] == key[:10] and user["email"] == "carol@example.org"
    with db_conn.cursor() as cur:
        cur.execute("SELECT key_hash FROM api_users WHERE id = %s", (user["id"],))
        (stored,) = cur.fetchone()
    assert stored == hashlib.sha256(key.encode()).hexdigest() and key not in stored, "only the hash is kept"
    listed = gate.get("/admin/users", headers=adm).json()["users"]
    assert all("key" not in u and "key_hash" not in u for u in listed)
    h = {"X-API-Key": key}
    assert _ids(gate.get("/user-scenarios", headers=h)) == set(), "a new user starts with nothing"
    r = gate.put(f"/admin/scenario-owners/{LEGACY}", json={"user_id": user["id"]}, headers=adm)
    assert r.status_code == 200, r.text[:200]
    assert _ids(gate.get("/user-scenarios", headers=h)) == {LEGACY}, "the old scenario was handed over"
    assert gate.put(f"/admin/scenario-owners/{LEGACY}", json={"user_id": "usk-nobody"},
                    headers=adm).status_code == 422
    # A lost key cannot be shown again (only its hash is kept): a new one is issued instead,
    # the old one stops at once, and the user keeps its id and its scenarios.
    r = gate.post(f"/admin/users/{user['id']}/new-key", headers=adm)
    assert r.status_code == 200, r.text[:200]
    new = r.json()["key"]
    assert new != key and new.startswith("lrk_") and r.json()["user"]["key_prefix"] == new[:10]
    assert r.json()["user"]["id"] == user["id"]
    assert gate.get("/user-scenarios", headers=h).status_code == 401, "the old key stops at once"
    h = {"X-API-Key": new}
    assert _ids(gate.get("/user-scenarios", headers=h)) == {LEGACY}, "the scenarios stay with the user"
    with db_conn.cursor() as cur:
        cur.execute("SELECT key_hash FROM api_users WHERE id = %s", (user["id"],))
        (stored,) = cur.fetchone()
    assert stored == hashlib.sha256(new.encode()).hexdigest(), "still the hash only"
    assert gate.post("/admin/users/usk-nobody/new-key", headers=adm).status_code == 404
    assert gate.post(f"/admin/users/{user['id']}/new-key", headers={"X-API-Key": MASTER}).status_code == 401
    assert gate.post(f"/admin/users/{user['id']}/revoke", headers=adm).status_code == 200
    assert gate.get("/user-scenarios", headers=h).status_code == 401, "revoked at once"
    assert gate.post(f"/admin/users/{user['id']}/new-key", headers=adm).status_code == 409, \
        "a new key does not undo a revocation"
    assert gate.get("/admin/users", headers={"X-API-Key": MASTER}).status_code == 401, \
        "the admin routes keep their own key"


def test_with_the_gate_off_a_user_key_opens_nothing(gate, monkeypatch):
    monkeypatch.setenv("ACCESS_GATE", "0")
    r = gate.delete(f"/user-scenarios/{SA}", headers={"X-API-Key": A_KEY})
    assert r.status_code == 401
    assert gate.get("/user-scenarios").status_code == 200, "the suite's key-less reads"


def test_every_listed_user_route_exists():
    """No stale entry in the allowlist: each pattern names a route of the API."""
    routes = {(m, r.path) for r in main.app.routes for m in getattr(r, "methods", set()) or set()}
    for method, rx in C._USER_ROUTES:
        assert any(m == method and rx.match(p.replace("{", "x").replace("}", "x")) for m, p in routes), \
            (method, rx.pattern)
