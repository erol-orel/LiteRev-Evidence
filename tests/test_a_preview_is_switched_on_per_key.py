"""A new part of the interface is tried by the keys that have it, and nobody else sees it.

Delivery 2 rebuilds the review page around the poster's seven steps. The owner wanted some
people to try it before it replaces the tabs, while everyone else keeps working as today
(11 November 2026). So a key carries the previews it sees (`api_users.previews`):

- the master key sees every preview (the owner tries them first);
- a user key sees none until the admin panel switches one on for it
  (`PUT /admin/users/{id}/previews`), and sees it at its next request;
- a preview the server does not know is refused 422, an unknown user 404;
- `GET /access/me` names them, `GET /admin/users` lists them with the ones the server knows;
- a preview changes what the interface shows, never what the key may do: a read-only key
  with a preview is still refused every write.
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
ADMIN = "p" * 48
U_KEY, RO_KEY = "lrk_" + "P" * 43, "lrk_" + "R" * 43
U, RO = "usk-prev-user", "usk-prev-read"
SID = "usr-prevtest-1"


@pytest.fixture
def gate(db_conn, monkeypatch):
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    monkeypatch.setattr(C, "ADMIN_API_KEY", ADMIN)
    C.forget_access_cache()
    C.user_key_failures.clear()
    C.admin_failures.clear()
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id LIKE 'usr-prevtest-%'")
        cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-prev-%'")
        for uid, name, key, ro in ((U, "Uma", U_KEY, False), (RO, "Tour", RO_KEY, True)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix, read_only) VALUES (%s, %s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10], ro))
        cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id) VALUES (%s, 'mine', 'measles', %s)",
                    (SID, RO))
    yield TestClient(main.app)
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id LIKE 'usr-prevtest-%'")
        cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-prev-%'")
    C.forget_access_cache()


def _me(client, key):
    r = client.get("/access/me", headers={"X-API-Key": key})
    assert r.status_code == 200, r.text
    return r.json()


def _set(client, uid, previews):
    return client.put(f"/admin/users/{uid}/previews", json={"previews": previews},
                      headers={"X-Admin-Key": ADMIN})


def test_the_master_key_sees_every_preview(gate):
    assert _me(gate, MASTER)["previews"] == list(C.KNOWN_PREVIEWS)
    assert C.PREVIEW_REVIEW_STEPS in C.KNOWN_PREVIEWS


def test_a_user_key_sees_a_preview_once_the_admin_panel_switches_it_on(gate):
    assert _me(gate, U_KEY)["previews"] == []
    r = _set(gate, U, [C.PREVIEW_REVIEW_STEPS])
    assert r.status_code == 200, r.text
    assert r.json()["user"]["previews"] == [C.PREVIEW_REVIEW_STEPS]
    # At its next request, not after the gate's 30-second memory.
    assert _me(gate, U_KEY)["previews"] == [C.PREVIEW_REVIEW_STEPS]
    listed = gate.get("/admin/users", headers={"X-Admin-Key": ADMIN}).json()
    assert listed["known_previews"] == list(C.KNOWN_PREVIEWS)
    assert {u["id"]: u["previews"] for u in listed["users"] if u["id"].startswith("usk-prev-")} == {
        U: [C.PREVIEW_REVIEW_STEPS], RO: []}
    # An empty list switches it off.
    assert _set(gate, U, []).status_code == 200
    assert _me(gate, U_KEY)["previews"] == []


def test_an_unknown_preview_or_user_is_refused(gate):
    assert _set(gate, U, ["review_steps", "time_travel"]).status_code == 422
    assert _set(gate, U, "review_steps").status_code == 422
    assert _set(gate, "usk-prev-nobody", ["review_steps"]).status_code == 404
    assert _me(gate, U_KEY)["previews"] == []
    # The admin key only: the master key does not open the admin routes.
    r = gate.put(f"/admin/users/{U}/previews", json={"previews": []}, headers={"X-API-Key": MASTER})
    assert r.status_code in (401, 403, 404)


def test_a_preview_changes_what_is_shown_never_what_the_key_may_do(gate):
    assert _set(gate, RO, [C.PREVIEW_REVIEW_STEPS]).status_code == 200
    me = _me(gate, RO_KEY)
    assert me["previews"] == [C.PREVIEW_REVIEW_STEPS] and me["role"] == "read_only"
    r = gate.patch(f"/user-scenarios/{SID}", json={"name": "renamed"}, headers={"X-API-Key": RO_KEY})
    assert r.status_code == 403, r.text


def test_a_caller_previews_leaves_out_a_retired_one():
    caller = C.Caller("user", "usk-x", "X", previews=("review_steps", "retired_thing"))
    assert C.caller_previews(caller) == ("review_steps",)
    assert C.caller_previews(C.Caller("user", "usk-y", "Y")) == ()
    assert C.caller_previews(C.MASTER_CALLER) == C.KNOWN_PREVIEWS
