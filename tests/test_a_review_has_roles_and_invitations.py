"""A review has an owner, reviewers and viewers, and people join by invitation.

Delivery 2 (13 November 2026), principle 6 of the redesign: "roles, not keys". A key used to
open its own scenarios and nothing else, so a second reviewer for the double blind needed the
owner's key, or the admin to hand the scenario over. Now (api/core.py, `scenario_role`;
api/members.py):

- the owner invites for a role; the link's token is shown once and kept as its hash;
- whoever opens the link accepts it with the key they have, or, without one, gives a name and
  receives a key of their own (`guest`), shown once; an invitation is used once, and one used,
  expired or withdrawn answers 410;
- a reviewer reads the review and does its work (screening, the double blind, the review of
  extracted data, the duplicates, the assistant), and nothing else: its search, settings,
  members and deletion stay the owner's (403 with a sentence that says so);
- a viewer reads, and the route sees a read-only caller (it spends nothing there);
- a key made by an invitation starts no review of its own;
- the owner changes a role or removes a member, a member leaves, and the change holds at the
  next request; anyone else still finds no review at all (404).
"""
from __future__ import annotations

import hashlib

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient
from starlette.requests import Request

import main
from api import core as C

MASTER = "test-write-key"
ADMIN = "r" * 48
O_KEY, X_KEY, V_KEY, RO_KEY = ("lrk_" + c * 43 for c in "OXVT")
O, X, V, RO = "usk-roles-owner", "usk-roles-other", "usk-roles-viewer", "usk-roles-tour"
SID = "usr-rolestest-1"


@pytest.fixture
def gate(db_conn, monkeypatch):
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    monkeypatch.setattr(C, "ADMIN_API_KEY", ADMIN)
    C.forget_access_cache()
    C.user_key_failures.clear()
    with db_conn.cursor() as cur:
        for uid, name, key, ro in ((O, "Olga", O_KEY, False), (X, "Xavier", X_KEY, False),
                                   (V, "Vera", V_KEY, False), (RO, "Tour", RO_KEY, True)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix, read_only) VALUES (%s, %s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10], ro))
        cur.execute("INSERT INTO user_scenario_folders (id, name, owner_user_id) VALUES ('fld-roles-1', 'Olga''s', %s)", (O,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id, folder_id) "
                    "VALUES (%s, 'Measles review', 'measles', %s, 'fld-roles-1')", (SID, O))
    yield TestClient(main.app)
    C.forget_access_cache()


def H(key):
    return {"X-API-Key": key}


def _invite(client, role, key=O_KEY, **extra):
    r = client.post(f"/user-scenarios/{SID}/invitations", json={"role": role, **extra}, headers=H(key))
    assert r.status_code == 201, r.text
    return r.json()


def _card(client, key):
    r = client.get("/user-scenarios", headers=H(key))
    assert r.status_code == 200, r.text
    return {c["id"]: c for c in r.json()}.get(SID)


def _join_without_a_key(client, role="reviewer", name="Rita"):
    token = _invite(client, role)["token"]
    r = client.post("/invitations/accept", json={"token": token, "name": name})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_person_without_a_key_joins_as_a_reviewer_and_does_the_review_s_work(gate, db_conn):
    made = _invite(gate, "reviewer", label="Rita, second reviewer", days=7)
    token = made["token"]
    assert token.startswith("lri_") and made["invitation"]["state"] == "open"
    # The token is never kept, only its hash.
    with db_conn.cursor() as cur:
        cur.execute("SELECT token_hash, label, role FROM scenario_invitations WHERE scenario_id = %s", (SID,))
        (h, label, role), = cur.fetchall()
    assert h == hashlib.sha256(token.encode()).hexdigest() and h != token
    assert (label, role) == ("Rita, second reviewer", "reviewer")

    # Seen before it is accepted, without a key.
    p = gate.post("/invitations/preview", json={"token": token})
    assert p.status_code == 200, p.text
    assert p.json() == {"state": "open", "kind": "review", "scenario_name": "Measles review", "role": "reviewer",
                        "invited_by": "Olga", "expires_at": p.json()["expires_at"]}

    # Without a key, a name is required; with it, a key of one's own, shown once.
    assert gate.post("/invitations/accept", json={"token": token}).status_code == 422
    r = gate.post("/invitations/accept", json={"token": token, "name": "  Rita   Rossi "})
    assert r.status_code == 200, r.text
    body = r.json()
    key = body["key"]
    assert key.startswith("lrk_") and body["role"] == "reviewer" and body["user"]["name"] == "Rita Rossi"
    me = gate.get("/access/me", headers=H(key)).json()
    assert me["role"] == "user" and me["guest"] is True and me["name"] == "Rita Rossi"

    # Used once.
    again = gate.post("/invitations/accept", json={"token": token, "name": "Eve"})
    assert again.status_code == 410 and "already used" in again.json()["detail"]
    assert gate.post("/invitations/preview", json={"token": token}).json()["state"] == "accepted"

    # The review is in the reviewer's list, with its role and owner, out of the owner's folder.
    card = _card(gate, key)
    assert card["my_role"] == "reviewer" and card["owner_name"] == "Olga" and card["folder_id"] is None
    own = _card(gate, O_KEY)
    assert own["my_role"] == "owner" and own["members"] == 1 and own["folder_id"] == "fld-roles-1"

    # The review's work: the double blind takes the reviewer.
    r = gate.post(f"/user-scenarios/{SID}/double-blind/register?reviewer_code=rita", headers=H(key))
    assert r.status_code == 200, r.text
    # The owner's actions: refused, with a sentence that says whose they are.
    for method, path, payload in (("PATCH", f"/user-scenarios/{SID}", {"name": "mine now"}),
                                  ("DELETE", f"/user-scenarios/{SID}", None),
                                  ("POST", f"/user-scenarios/{SID}/invitations", {"role": "viewer"}),
                                  ("POST", f"/user-scenarios/{SID}/pipeline", None),
                                  ("POST", f"/scenarios/{SID}/rerank", None)):
        r = gate.request(method, path, json=payload, headers=H(key))
        assert r.status_code == 403, (method, path, r.status_code, r.text)
        assert "owner" in r.json()["detail"]
    # A read that recomputes, and pays, is a generation: the owner's.
    r = gate.get(f"/user-scenarios/{SID}/clustering?force_refresh=true", headers=H(key))
    assert r.status_code == 403 and "owner" in r.json()["detail"]
    # The page knows the role.
    assert gate.get(f"/user-scenarios/{SID}/detail", headers=H(key)).json()["my_role"] == "reviewer"
    assert gate.get(f"/user-scenarios/{SID}/detail", headers=H(O_KEY)).json()["my_role"] == "owner"
    # The members, with no invitation shown to a reviewer.
    m = gate.get(f"/user-scenarios/{SID}/members", headers=H(key)).json()
    assert m["my_role"] == "reviewer" and m["owner"]["name"] == "Olga" and m["invitations"] == []
    assert [(x["name"], x["role"], x["guest"], x["added_by_name"]) for x in m["members"]] == [
        ("Rita Rossi", "reviewer", True, "Olga")]

    # A key made by an invitation starts no review of its own.
    for method, path, payload in (("POST", "/user-scenarios", {"name": "x", "query": "x"}),
                                  ("POST", "/user-scenario-folders", {"name": "x"}),
                                  ("POST", "/search-strategy", {"query": "x"})):
        r = gate.request(method, path, json=payload, headers=H(key))
        assert r.status_code == 403 and "invitation" in r.json()["detail"], (path, r.text)

    # The admin panel lists the key with who invited it.
    users = {u["id"]: u for u in gate.get("/admin/users", headers={"X-Admin-Key": ADMIN}).json()["users"]}
    rita = users[body["user"]["id"]]
    assert rita["guest"] is True and rita["invited_by_name"] == "Olga" and rita["member_of"] == 1
    assert users[O]["guest"] is False and users[O]["scenarios"] == 1


def test_a_user_with_a_key_joins_as_a_viewer_and_only_reads(gate):
    token = _invite(gate, "viewer")["token"]
    r = gate.post("/invitations/accept", json={"token": token}, headers=H(V_KEY))
    assert r.status_code == 200, r.text
    assert r.json()["key"] is None and r.json()["user"] == {"id": V, "name": "Vera"}
    assert gate.get("/access/me", headers=H(V_KEY)).json()["guest"] is False
    assert _card(gate, V_KEY)["my_role"] == "viewer"
    assert gate.get(f"/user-scenarios/{SID}/members", headers=H(V_KEY)).status_code == 200
    r = gate.post(f"/user-scenarios/{SID}/double-blind/register?reviewer_code=vera", headers=H(V_KEY))
    assert r.status_code == 403 and "viewer" in r.json()["detail"]
    for path in (f"/user-scenarios/{SID}/concept-graph?refresh=true", f"/scenarios/{SID}/clustering?force_refresh=1",
                 f"/enrichment/jobs?scenario_id={SID}&force_refresh=true"):
        r = gate.get(path, headers=H(V_KEY))
        assert r.status_code == 403 and "viewer" in r.json()["detail"], path
    # A viewer reaches the route as a read-only caller: it spends nothing there (`may_spend`).
    req = Request({"type": "http", "method": "GET", "path": f"/user-scenarios/{SID}/outputs",
                   "headers": [(b"x-api-key", V_KEY.encode())], "query_string": b"",
                   "client": ("10.0.0.1", 1), "root_path": ""})
    assert C.access_refusal(req) is None and req.state.caller.read_only is True
    # The owner, on the same route, is not.
    req = Request({"type": "http", "method": "GET", "path": f"/user-scenarios/{SID}/outputs",
                   "headers": [(b"x-api-key", O_KEY.encode())], "query_string": b"",
                   "client": ("10.0.0.1", 1), "root_path": ""})
    assert C.access_refusal(req) is None and req.state.caller.read_only is False
    # A viewer keeps a user key's own routes: it may still start a review of its own.
    assert gate.post("/user-scenario-folders", json={"name": "Vera's"}, headers=H(V_KEY)).status_code in (200, 201)


def test_the_owner_changes_a_role_removes_a_member_and_a_member_leaves(gate):
    rita = _join_without_a_key(gate)
    key, uid = rita["key"], rita["user"]["id"]
    assert gate.post(f"/user-scenarios/{SID}/double-blind/register?reviewer_code=r1", headers=H(key)).status_code == 200
    # Reviewer to viewer: at the next request.
    r = gate.put(f"/user-scenarios/{SID}/members/{uid}", json={"role": "viewer"}, headers=H(O_KEY))
    assert r.status_code == 200 and r.json()["members"][0]["role"] == "viewer"
    assert gate.post(f"/user-scenarios/{SID}/double-blind/register?reviewer_code=r1", headers=H(key)).status_code == 403
    assert gate.put(f"/user-scenarios/{SID}/members/{uid}", json={"role": "owner"}, headers=H(O_KEY)).status_code == 422
    assert gate.put(f"/user-scenarios/{SID}/members/{X}", json={"role": "viewer"}, headers=H(O_KEY)).status_code == 404
    # A member cannot change the members.
    assert gate.delete(f"/user-scenarios/{SID}/members/{uid}", headers=H(key)).status_code == 403
    # Removed: the review no longer exists for that key.
    assert gate.delete(f"/user-scenarios/{SID}/members/{uid}", headers=H(O_KEY)).status_code == 200
    assert gate.get(f"/user-scenarios/{SID}/members", headers=H(key)).status_code == 404
    assert _card(gate, key) is None
    # A member leaves; the owner cannot.
    token = _invite(gate, "reviewer")["token"]
    assert gate.post("/invitations/accept", json={"token": token}, headers=H(V_KEY)).status_code == 200
    assert gate.delete(f"/user-scenarios/{SID}/members/me", headers=H(V_KEY)).status_code == 200
    assert gate.get(f"/user-scenarios/{SID}/members", headers=H(V_KEY)).status_code == 404
    assert gate.delete(f"/user-scenarios/{SID}/members/me", headers=H(O_KEY)).status_code == 409


def test_an_invitation_used_expired_or_withdrawn_opens_nothing(gate, db_conn):
    inv = _invite(gate, "viewer")
    # Withdrawn by the owner.
    r = gate.delete(f"/user-scenarios/{SID}/invitations/{inv['invitation']['id']}", headers=H(O_KEY))
    assert r.status_code == 200 and r.json()["invitation"]["state"] == "revoked"
    assert gate.post("/invitations/preview", json={"token": inv["token"]}).json()["state"] == "revoked"
    r = gate.post("/invitations/accept", json={"token": inv["token"], "name": "Eve"})
    assert r.status_code == 410 and "withdrawn" in r.json()["detail"]
    # Expired.
    inv = _invite(gate, "viewer")
    with db_conn.cursor() as cur:
        cur.execute("UPDATE scenario_invitations SET expires_at = NOW() - INTERVAL '1 minute' WHERE id = %s",
                    (inv["invitation"]["id"],))
    r = gate.post("/invitations/accept", json={"token": inv["token"], "name": "Eve"})
    assert r.status_code == 410 and "expired" in r.json()["detail"]
    # A review deleted since.
    inv = _invite(gate, "viewer")
    assert gate.delete(f"/user-scenarios/{SID}", headers=H(O_KEY)).status_code == 200
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM scenario_invitations WHERE scenario_id = %s", (SID,))
        assert cur.fetchone()[0] == 0
    assert gate.post("/invitations/accept", json={"token": inv["token"], "name": "Eve"}).status_code == 404


def test_who_cannot_accept_and_what_a_wrong_token_costs(gate):
    token = _invite(gate, "reviewer")["token"]
    assert gate.post("/invitations/accept", json={"token": token}, headers=H(MASTER)).status_code == 409
    assert gate.post("/invitations/accept", json={"token": token}, headers=H(O_KEY)).status_code == 409
    assert gate.post("/invitations/accept", json={"token": token}, headers=H(RO_KEY)).status_code == 403
    assert gate.post("/invitations/accept", json={"token": token}, headers=H("lrk_" + "z" * 43)).status_code == 401
    # Still open after all that.
    assert gate.post("/invitations/preview", json={"token": token}).json()["state"] == "open"
    # A wrong token is a 404, counted against the address like a wrong key.
    C.user_key_failures.clear()
    for _ in range(3):
        assert gate.post("/invitations/preview", json={"token": "lri_nope"}).status_code == 404
    assert gate.post("/invitations/accept", json={"token": "not-a-token", "name": "Eve"}).status_code == 404
    assert C.user_key_failures.blocked("testclient") is False
    # Only the owner invites; a bad role or length is refused.
    assert gate.post(f"/user-scenarios/{SID}/invitations", json={"role": "viewer"}, headers=H(X_KEY)).status_code == 404
    assert gate.post(f"/user-scenarios/{SID}/invitations", json={"role": "owner"}, headers=H(O_KEY)).status_code == 422
    assert gate.post(f"/user-scenarios/{SID}/invitations", json={"role": "viewer", "days": 0},
                     headers=H(O_KEY)).status_code == 422
    # The master key acts as the owner of every review.
    assert gate.post(f"/user-scenarios/{SID}/invitations", json={"role": "viewer"}, headers=H(MASTER)).status_code == 201


def test_anyone_else_still_finds_no_review(gate):
    _join_without_a_key(gate)
    for method, path in (("GET", f"/user-scenarios/{SID}/members"), ("GET", f"/user-scenarios/{SID}/outputs"),
                         ("POST", f"/user-scenarios/{SID}/double-blind/register?reviewer_code=x"),
                         ("DELETE", f"/user-scenarios/{SID}/members/me")):
        assert gate.request(method, path, headers=H(X_KEY)).status_code == 404, path
    assert _card(gate, X_KEY) is None
    # The owner sees the invitations still waiting, never their token.
    _invite(gate, "viewer", label="for Paolo")
    m = gate.get(f"/user-scenarios/{SID}/members", headers=H(O_KEY)).json()
    assert [(i["role"], i["label"], i["state"]) for i in m["invitations"]] == [("viewer", "for Paolo", "open")]
    assert all("token" not in i for i in m["invitations"])


def test_the_reviewer_s_allowlist_is_the_review_s_work():
    """The paths a reviewer may change, read once: nothing that runs the search, generates,
    changes the settings or the members."""
    allowed = [p.pattern for m, p in C._REVIEWER_WRITES]
    for path in ("/articles/7/screen", "/articles/7/extraction/review", "/double-blind/decision",
                 "/double-blind/fulltext/decision", "/neighbours/duplicates/decision", "/rag", "/members/me"):
        assert any(__import__("re").match(p, path) for p in allowed), path
    for path in ("", "/pipeline", "/populate", "/search/live", "/settings", "/members/usk-1",
                 "/invitations", "/codebook", "/bulk-exclusions", "/decisions/import", "/duplicate",
                 "/double-blind/resolve", "/outputs/rebuild", "/extraction/run"):
        assert not any(__import__("re").match(p, path) for p in allowed), path


def test_a_guest_key_asks_the_assistant_only_inside_a_review_where_it_reviews(gate):
    """A key made by an invitation spends on the assistant only inside a review where it is
    a reviewer: without a scenario it is refused before any model call, and so is a viewer."""
    rita = _join_without_a_key(gate)
    r = gate.post("/ask/stream/filtered", json={"question": "what works?"}, headers=H(rita["key"]))
    assert r.status_code == 403 and "invitation" in r.json()["detail"], r.text
    paolo = _join_without_a_key(gate, role="viewer", name="Paolo")
    r = gate.post("/ask/stream/filtered", json={"question": "what works?", "scenario_id": SID},
                  headers=H(paolo["key"]))
    assert r.status_code == 403 and "viewer" in r.json()["detail"], r.text


def test_only_the_owner_changes_the_review_s_alert_subscriptions(gate, db_conn):
    """A reviewer (with a key of its own, not a guest) cannot stop the owner's digests; the
    owner can stop them."""
    token = _invite(gate, "reviewer")["token"]
    assert gate.post("/invitations/accept", json={"token": token}, headers=H(X_KEY)).status_code == 200
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO alert_subscriptions (email, scenario_id, frequency) VALUES "
                    "('olga@example.org', %s, 'weekly') ON CONFLICT DO NOTHING", (SID,))
    path = f"/alerts/unsubscribe?email=olga@example.org&scenario_id={SID}"
    r = gate.delete(path, headers=H(X_KEY))
    assert r.status_code == 403, r.text
    with db_conn.cursor() as cur:
        cur.execute("SELECT is_active FROM alert_subscriptions WHERE scenario_id = %s", (SID,))
        assert cur.fetchone()[0] is True
    assert gate.delete(path, headers=H(O_KEY)).status_code == 200


def test_a_user_key_subscribes_only_the_address_recorded_on_it(gate, db_conn):
    """The digests go out from the project's mailbox: a user key subscribes the address the
    owner recorded on it, never another; the master key subscribes any."""
    body = {"email": "someone@example.org", "scenario_id": SID, "frequency": "daily"}
    r = gate.post("/alerts/subscribe", json=body, headers=H(O_KEY))
    assert r.status_code == 403 and "address" in r.json()["detail"], r.text
    with db_conn.cursor() as cur:
        cur.execute("UPDATE api_users SET email = 'Olga@Example.org' WHERE id = %s", (O,))
    assert gate.post("/alerts/subscribe", json=body, headers=H(O_KEY)).status_code == 403
    r = gate.post("/alerts/subscribe", json={**body, "email": "olga@example.org"}, headers=H(O_KEY))
    assert r.status_code == 200, r.text
    assert gate.post(f"/user-scenarios/{SID}/owner", json={"email": "someone@example.org"},
                     headers=H(O_KEY)).status_code == 403
    assert gate.post("/alerts/subscribe", json=body, headers=H(MASTER)).status_code == 200
    with db_conn.cursor() as cur:
        cur.execute("SELECT email FROM alert_subscriptions WHERE scenario_id = %s ORDER BY email", (SID,))
        assert [e for (e,) in cur.fetchall()] == ["olga@example.org", "someone@example.org"]


def test_a_request_without_a_key_is_not_counted_as_a_refused_key(gate):
    """A first visit sends calls before a key is typed: a 401 each, never a refused key, so a
    room of first visitors behind one address does not lock it out. A wrong key still counts."""
    C.user_key_failures.clear()
    for _ in range(60):
        assert gate.get("/user-scenarios").status_code == 401
    assert C.user_key_failures.blocked("testclient") is False
    assert gate.get("/user-scenarios", headers=H(O_KEY)).status_code == 200
    for _ in range(50):
        assert gate.get("/user-scenarios", headers=H("lrk_" + "w" * 43)).status_code == 401
    assert C.user_key_failures.blocked("testclient") is True
    C.user_key_failures.clear()
