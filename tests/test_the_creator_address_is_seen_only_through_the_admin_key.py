"""The address a scenario was created from is seen only through the admin key.

`user_scenarios.created_ip` is recorded at creation (`client_ip`, api/scenarios.py). Until 29
October 2026 it was served without any key, by the list of scenarios and by each scenario's
detail, and every scenario card printed it ("from 203.0.113.7"). The owner asked for it to be
seen only through the admin key. What these tests pin: no route a request without the admin key
can read carries the `created_ip` key or the stored address (the list, the detail, by-owner, the
creation's own answer, and every GET route under /user-scenarios that takes only a scenario id),
and the admin monitor carries it, read with the scenario's name, on the processes, the
pipelines waiting for the budget and the interrupted scenarios.
"""
from __future__ import annotations

import json
import re
import secrets
import time

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from api import admin as AD  # noqa: E402
from api import core as C  # noqa: E402
from api import scenarios as SC  # noqa: E402
from api import schema_boot as SB  # noqa: E402

KEY = secrets.token_hex(32)
SID = "usr-creator-address"
BARE = "usr-creator-unknown"
#: A recognisable address (TEST-NET-2), found in no answer by chance.
ADDRESS = "198.51.100.77"
OWNER = "creator-address@example.org"


def _ensure_tables(cur) -> bool:
    """The tables and columns the scenario routes read, whatever an earlier test left: a test
    that drops `literature_document`, `article_scenarios` and `document_chunk` and recreates
    the first two with a few columns left the list and the detail answering 500 in the full
    suite. Returns True when `document_chunk` had to be created (dropped at teardown)."""
    from conftest import ensure_document_columns
    cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
    cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
    created_chunk_table = ensure_document_columns(cur)
    for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
        cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
    cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS similarity_score DOUBLE PRECISION")
    main._ensure_learning_tables()
    return created_chunk_table


@pytest.fixture()
def scenario(db_conn, monkeypatch):
    """A scenario created from ADDRESS (owned, so by-owner lists it), one with no address, the
    admin key set on this process."""
    monkeypatch.setattr(C, "ADMIN_API_KEY", KEY)
    C.admin_failures.clear()
    AD.bust_monitor_cache()
    main._ensure_user_scenarios_table()
    SC._ensure_pipeline_done_at()
    with db_conn.cursor() as cur:
        created_chunk_table = _ensure_tables(cur)
        cur.execute("DELETE FROM user_scenarios WHERE id = ANY(%s)", ([SID, BARE],))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_lang, pinned, "
                    "owner_email, created_ip) VALUES (%s, 'Creator address', 'measles outbreak', 'boolean', "
                    "'{}', 'en', TRUE, %s, %s)", (SID, OWNER, ADDRESS))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_lang, created_ip) "
                    "VALUES (%s, 'No address', 'mumps outbreak', 'boolean', '{}', 'en', NULL)", (BARE,))
    yield SID
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = ANY(%s)", ([SID, BARE],))
        if created_chunk_table:
            cur.execute("DROP TABLE IF EXISTS document_chunk")
    C.admin_failures.clear()
    AD.bust_monitor_cache()


_SEQ = iter(range(1, 10**6))


def _headers(extra: dict | None = None) -> dict:
    """A distinct client address per request, so the per-address rate limit never turns a
    route into a 429 that would prove nothing."""
    n = next(_SEQ)
    return {"X-Forwarded-For": f"10.{(n >> 16) & 255}.{(n >> 8) & 255}.{n & 255}", **(extra or {})}


def _keys(value) -> set[str]:
    """Every key of a JSON document, at any depth."""
    if isinstance(value, dict):
        return set(value) | set().union(*(_keys(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(_keys(v) for v in value)) if value else set()
    return set()


def _assert_clean(r, what: str) -> None:
    assert ADDRESS.encode() not in r.content, f"{what} carries the creator's address"
    assert b"created_ip" not in r.content, f"{what} carries a created_ip key"
    if "json" in (r.headers.get("content-type") or ""):
        try:
            body = r.json()
        except ValueError:                                   # an empty or broken body: the bytes above
            return
        assert "created_ip" not in _keys(body), f"{what} carries a created_ip key"


def test_the_list_and_the_detail_carry_no_address(scenario):
    client = TestClient(main.app)
    r = client.get("/user-scenarios", headers=_headers())
    assert r.status_code == 200 and any(s["id"] == SID for s in r.json())
    _assert_clean(r, "GET /user-scenarios")
    r = client.get(f"/user-scenarios/{SID}/detail", headers=_headers())
    assert r.status_code == 200 and r.json()["created_at"]
    _assert_clean(r, "GET /user-scenarios/{id}/detail")
    # The write key is not the admin key: the same answers with it.
    for path in ("/user-scenarios", f"/user-scenarios/{SID}/detail"):
        _assert_clean(client.get(path, headers=_headers({"X-API-Key": C.WRITE_API_KEY})), path)


def test_by_owner_and_the_creation_carry_no_address(scenario, db_conn):
    client = TestClient(main.app)
    r = client.get("/user-scenarios/by-owner", params={"email": OWNER},
                   headers=_headers({"X-API-Key": C.WRITE_API_KEY}))
    assert r.status_code == 200 and [s["id"] for s in r.json()] == [SID]
    _assert_clean(r, "GET /user-scenarios/by-owner")
    # A creation answers with the card, without the address it has just recorded.
    r = client.post("/user-scenarios", json={"name": "Created here", "query": "creator address probe",
                                             "mode": "boolean", "filters": {}, "result_count": 0,
                                             "pinned": False},
                    headers={"X-API-Key": C.WRITE_API_KEY, "X-Forwarded-For": ADDRESS})
    try:
        assert r.status_code == 201, r.text
        _assert_clean(r, "POST /user-scenarios")
        with db_conn.cursor() as cur:
            cur.execute("SELECT created_ip FROM user_scenarios WHERE id = %s", (r.json()["id"],))
            assert cur.fetchone()[0] == ADDRESS, "still recorded at creation"
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (r.json().get("id"),))


def _scenario_id_routes() -> list[str]:
    out = []
    for route in main.app.routes:
        path = getattr(route, "path", "")
        if "GET" in (getattr(route, "methods", None) or set()) and path.startswith("/user-scenarios/") \
                and re.findall(r"{(\w+)}", path) == ["scenario_id"]:
            out.append(path)
    return sorted(out)


def test_no_get_route_of_a_scenario_carries_the_address(scenario):
    """Every GET route under /user-scenarios that takes only a scenario id, read without the
    admin key: none carries the address or a `created_ip` key, under any name."""
    paths = _scenario_id_routes()
    assert len(paths) >= 40, paths                       # the scan is the whole family, not a sample
    client = TestClient(main.app, raise_server_exceptions=False)
    answered: dict[str, int] = {}
    for path in paths:
        url = path.replace("{scenario_id}", SID)
        r = client.get(url, headers=_headers())
        answered[path] = r.status_code
        _assert_clean(r, f"GET {path}")
    ok = [p for p, s in answered.items() if s == 200]
    # An empty scenario still answers most of them: the scan read real answers.
    assert len(ok) >= len(paths) // 2, answered
    assert "/user-scenarios/{scenario_id}/detail" in ok


def test_the_monitor_carries_the_address_with_the_key(scenario, db_conn, monkeypatch):
    now = time.time()
    for sid in (SID, BARE):
        monkeypatch.setitem(SC._user_scenario_pipeline_jobs, sid, {
            "overall_status": "running", "current_step": "pico", "started_at": now - 60, "heartbeat": now,
            "steps": {"pico": {"status": "running"}}})
    client = TestClient(main.app)
    # Without the admin key, nothing (the monitor's own gate).
    assert client.get("/admin/monitor", headers=_headers()).status_code == 401
    assert client.get("/admin/monitor", headers=_headers({"X-API-Key": C.WRITE_API_KEY})).status_code == 401
    C.admin_failures.clear()
    body = client.get("/admin/monitor", headers=_headers({"X-Admin-Key": KEY})).json()["processes"]
    mine = {p["scenario_id"]: p for p in body["items"] if p["kind"] == "pipeline"}
    assert mine[SID]["created_ip"] == ADDRESS and mine[SID]["scenario_name"] == "Creator address"
    assert mine[BARE]["created_ip"] is None, "absence is said, never invented"
    # The pipelines waiting for the budget, then the interrupted scenarios, carry it too.
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'done', pipeline_budget_paused_at = NOW() "
                    "WHERE id = %s", (SID,))
    AD.bust_monitor_cache()
    body = client.get("/admin/monitor", headers=_headers({"X-Admin-Key": KEY})).json()["processes"]
    assert [w["created_ip"] for w in body["budget_waiting"] if w["scenario_id"] == SID] == [ADDRESS]
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_budget_paused_at = NULL, pipeline_status = 'failed', "
                    "pipeline_step = %s WHERE id = %s", (SB.INTERRUPTED_STEP, SID))
    AD.bust_monitor_cache()
    body = client.get("/admin/monitor", headers=_headers({"X-Admin-Key": KEY})).json()["processes"]
    assert [w["created_ip"] for w in body["interrupted"] if w["scenario_id"] == SID] == [ADDRESS]
    assert ADDRESS in json.dumps(body)
