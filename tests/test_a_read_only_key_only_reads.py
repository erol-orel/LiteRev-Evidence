"""A read-only key opens and reads, and changes nothing: the public demo tour's key.

The tour of the live site ran without a key, so that it could only read; since every route
needs a key (PR #443) it met the access key screen, and a full user key would let anyone who
watched it write. A user key now carries a flag, `api_users.read_only`, set when the admin
panel issues it and shown in its list:

- every request but a GET (or HEAD) is refused 403 before the router, with a sentence that
  says why, whatever the route and whoever's scenario it names;
- a GET follows the ownership rules of every user key: its own scenarios and the shared
  library, another's scenario answers 404;
- a GET that asks a recomputation (`?refresh=true`, `?force_refresh=true`) writes and pays all
  the same: refused 403 too;
- a GET that records what it served (the double-blind queue) records nothing for it, even on
  its own scenario.

Pinned on Postgres with the gate on.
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
R_KEY, A_KEY = "lrk_" + "R" * 43, "lrk_" + "F" * 43
R, A = "usk-test-ro-r", "usk-test-ro-a"
SR, SA = "usr-rotest-r", "usr-rotest-a"
HR = {"X-API-Key": R_KEY}
HA, HM = {"X-API-Key": A_KEY}, {"X-API-Key": MASTER}
DOCS = (9_430_001, 9_430_002, 9_430_003)


@pytest.fixture
def keys(db_conn, monkeypatch):
    main._ensure_user_scenarios_table()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    monkeypatch.setattr(C, "ADMIN_API_KEY", ADMIN)
    C.forget_access_cache()
    C.user_key_failures.clear()
    C.admin_failures.clear()

    def purge(cur):
        for table in ("article_scenarios", "scenario_reviewer", "scenario_settings", "double_blind_audit",
                      "double_blind_suggested"):
            cur.execute(f"DELETE FROM {table} WHERE scenario_id LIKE 'usr-rotest-%'")
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM user_scenarios WHERE id LIKE 'usr-rotest-%' OR owner_user_id LIKE 'usk-test-ro-%'")
        cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-test-ro-%' OR name = 'Demo tour (test)'")
    with db_conn.cursor() as cur:
        purge(cur)
        for uid, name, key, ro in ((R, "Tour", R_KEY, True), (A, "Alice", A_KEY, False)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix, read_only) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10], ro))
        for sid, owner in ((SR, R), (SA, A)):
            cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id) "
                        "VALUES (%s, %s, 'measles', %s)", (sid, f"scenario {sid}", owner))
    yield TestClient(main.app)
    with db_conn.cursor() as cur:
        purge(cur)
    C.forget_access_cache()


def _refused_as_read_only(r) -> bool:
    return r.status_code == 403 and r.json().get("detail") == C.READ_ONLY_REFUSAL


def test_it_reads_its_own_and_the_library(keys):
    c = keys
    r = c.get("/user-scenarios", headers=HR)
    assert r.status_code == 200
    assert {s["id"] for s in r.json() if s["id"].startswith("usr-rotest-")} == {SR}
    r = c.get(f"/user-scenarios/{SR}/counts", headers=HR)
    assert r.status_code not in (401, 403, 404), r.text[:200]
    assert c.get("/corpus/stats", headers=HR).status_code not in (401, 403)
    # Another's scenario does not exist for it, as for any user key.
    r = c.get(f"/user-scenarios/{SA}/counts", headers=HR)
    assert r.status_code == 404 and r.json()["detail"] == "Scenario not found"


def test_every_other_method_is_refused_with_a_sentence(keys):
    c = keys
    for method, path, body in (
            ("POST", "/user-scenarios", {"name": "x", "query": "y", "search_strategy": {"q": "x"}}),
            ("PATCH", f"/user-scenarios/{SR}", {"name": "renamed"}),
            ("DELETE", f"/user-scenarios/{SR}", None),
            ("POST", f"/user-scenarios/{SR}/articles/1/screen?status=included", None),
            ("POST", "/user-scenario-folders", {"name": "mine"}),
            ("POST", "/ask", {"question": "what works?"}),
            ("POST", "/search-strategy", {"query": "measles"}),
            ("DELETE", f"/user-scenarios/{SA}", None)):
        r = c.request(method, path, json=body, headers=HR)
        assert _refused_as_read_only(r), (method, path, r.status_code, r.text[:200])
    with main.engine.connect() as conn:
        name = conn.execute(main.text("SELECT name FROM user_scenarios WHERE id = :i"), {"i": SR}).scalar()
    assert name == f"scenario {SR}", "nothing was written"
    # The same writes with a full user key are not refused by the gate.
    r = c.patch(f"/user-scenarios/{SA}", json={"name": "renamed"}, headers={"X-API-Key": A_KEY})
    assert r.status_code == 200, r.text[:200]


def test_a_read_that_recomputes_is_a_write(keys):
    c = keys
    r = c.get(f"/user-scenarios/{SR}/concept-graph?refresh=true", headers=HR)
    assert _refused_as_read_only(r), (r.status_code, r.text[:200])
    r = c.get(f"/user-scenarios/{SR}/clustering?force_refresh=true", headers=HR)
    assert _refused_as_read_only(r), (r.status_code, r.text[:200])


@pytest.mark.parametrize("value", ["true", "1", "t", "y", "T", "Y", "on"])
def test_every_recomputation_is_refused_however_it_is_spelt(keys, value):
    """The SEIR projection's `refresh` rewrote the default projection everyone is served, and
    the portrait's recount (`evidence-brief?refresh=`) the portrait, for the read-only key on
    its own scenario: only the key was asked. Each is refused it now, as the concept map and
    the clustering are, with every value pydantic reads as true."""
    c = keys
    for path in (f"/scenarios/{SR}/seir/projection?refresh={value}",
                 f"/user-scenarios/{SR}/evidence-brief?refresh={value}",
                 f"/user-scenarios/{SR}/concept-graph?refresh={value}",
                 f"/user-scenarios/{SR}/clustering?force_refresh={value}"):
        r = c.get(path, headers=HR)
        assert _refused_as_read_only(r), (path, r.status_code, r.text[:200])
    # The plain read stays a read.
    r = c.get(f"/user-scenarios/{SR}/evidence-brief?refresh=false", headers=HR)
    assert r.status_code == 200, r.text[:200]


def test_the_admin_panel_issues_and_lists_a_read_only_key(keys):
    c = keys
    adm = {"X-Admin-Key": ADMIN}
    r = c.post("/admin/users", json={"name": "Demo tour (test)", "read_only": True}, headers=adm)
    assert r.status_code == 201, r.text[:200]
    key, user = r.json()["key"], r.json()["user"]
    assert user["read_only"] is True
    listed = {u["id"]: u for u in c.get("/admin/users", headers=adm).json()["users"]}
    assert listed[user["id"]]["read_only"] is True and listed[A]["read_only"] is False
    assert c.get("/user-scenarios", headers={"X-API-Key": key}).status_code == 200
    assert _refused_as_read_only(c.post("/user-scenario-folders", json={"name": "x"},
                                        headers={"X-API-Key": key}))
    # Without the flag, a key is a full user key, as before.
    r = c.post("/admin/users", json={"name": "Demo tour (test)"}, headers=adm)
    assert r.json()["user"]["read_only"] is False


# ── A read that would record into a scenario: the double-blind queue ────────────────────

def _recorded(db_conn, sid: str) -> int:
    with db_conn.cursor() as cur:
        cur.execute("SELECT (SELECT count(*) FROM double_blind_audit WHERE scenario_id = %s)"
                    " + (SELECT count(*) FROM double_blind_suggested WHERE scenario_id = %s)", (sid, sid))
        return int(cur.fetchone()[0])


def _with_an_audit_sample(c, db_conn, sid: str) -> None:
    """Three papers linked to `sid`, an audit sample of three drawn below the threshold (they
    carry no score), and the code R1 registered: what the queue then serves as audit is what
    it records."""
    with db_conn.cursor() as cur:
        for d in DOCS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, project_context) "
                        "VALUES (%s, %s, 'Measles vaccination coverage in a cohort.', 2021, 'pubmed', "
                        "'literev') ON CONFLICT (id) DO NOTHING", (d, f"Paper {d}"))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, %s) "
                        "ON CONFLICT DO NOTHING", (sid, d))
    r = c.patch(f"/scenarios/{sid}/settings", json={"double_blind_below_sample": 3}, headers=HM)
    assert r.status_code == 200, r.text[:200]
    r = c.post(f"/user-scenarios/{sid}/double-blind/register?reviewer_code=R1", headers=HM)
    assert r.status_code == 200, r.text[:200]


def _queue(c, sid: str, headers) -> dict:
    r = c.get(f"/user-scenarios/{sid}/double-blind/queue?reviewer_code=R1&limit=25", headers=headers)
    assert r.status_code == 200, r.text[:200]
    return r.json()


def test_the_double_blind_queue_records_nothing_for_the_read_only_key(keys, db_conn):
    """The queue records the audit articles and the model's suggestions it serves, so that a
    vote is ranked under the stratum its reviewer saw. The read-only key cannot vote (its POSTs
    are refused), so it is served the same page and records nothing, even on its own scenario;
    a full user key on its own scenario records, as before. (Moved from the test of the
    built-in scenarios, deleted with them on 7 November 2026.)"""
    c = keys
    for sid in (SR, SA):
        _with_an_audit_sample(c, db_conn, sid)
    assert sum(a["audit_sample"] for a in _queue(c, SR, HR)["articles"]) == 3
    assert _recorded(db_conn, SR) == 0
    assert sum(a["audit_sample"] for a in _queue(c, SA, HA)["articles"]) == 3
    assert _recorded(db_conn, SA) == 3
