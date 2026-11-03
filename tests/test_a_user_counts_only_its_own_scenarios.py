"""No figure of another user's scenario reaches a user.

PR #443 gave each user its own key and filtered the list of scenarios, /activity and the
folders. The other routes a user key may call that count or list over SEVERAL scenarios at
once still read every scenario of the server, or answered 403 to a page every user opens:

- the home page reads `/gesica/scenarios` with the user's list, in one `Promise.all`: refused,
  the whole list of scenarios failed for every user key;
- the Stats tab's matrices (`/corpus/stats/by-year/named`) name every scenario of the server
  with its counts per source and per year;
- a folder of a user counted every scenario filed in it, the master key's included;
- the assistant (`/ask`) and the facet preview (`/search-facets`) take a scenario in their
  filters (`scenario_type`), which no one checked;
- a user could file its scenario in another user's folder.

Each now keeps, for a user key, that user's own scenarios plus the shared library (the
documents), through ONE helper (`api/core.py`, `visible_scenarios_sql`); the master key
keeps seeing everything. Pinned here on a real Postgres with the gate on, two users and the
master key.
"""
from __future__ import annotations

import hashlib
import inspect

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from api import core as C  # noqa: E402
from api import corpus as CO  # noqa: E402
from api import gesica as G  # noqa: E402
from api import scenarios as SC  # noqa: E402
from search_tables import ensure_search_tables  # noqa: E402

MASTER = "test-write-key"
A_KEY, B_KEY = "lrk_" + "C" * 43, "lrk_" + "D" * 43
A, B = "usk-test-own-a", "usk-test-own-b"
SA, SB_, SM = "usr-owntest-a", "usr-owntest-b", "usr-owntest-m"
PRESET = "owntest-preset"
FA, FB = "fld-owntest-a", "fld-owntest-b"
DOCS = {SA: (9_310_001, 9_310_002), SB_: (9_310_003,), SM: (9_310_004,)}
HA, HB, HM = {"X-API-Key": A_KEY}, {"X-API-Key": B_KEY}, {"X-API-Key": MASTER}


def _purge(cur) -> None:
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id LIKE 'usr-owntest-%%'")
    cur.execute("DELETE FROM user_scenarios WHERE id LIKE 'usr-owntest-%%' OR id = %s "
                "OR owner_user_id LIKE 'usk-test-own-%%'", (PRESET,))
    cur.execute("DELETE FROM user_scenario_folders WHERE id LIKE 'fld-owntest-%' "
                "OR owner_user_id LIKE 'usk-test-own-%'")
    cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-test-own-%'")
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)",
                ([d for ds in DOCS.values() for d in ds],))


@pytest.fixture
def two_users(db_conn, monkeypatch):
    """Alice owns SA and folder FA, Bob owns SB and folder FB, the master key owns SM and a
    preset scenario; every scenario is running and has articles."""
    with db_conn.cursor() as cur:
        created_chunk_table = ensure_search_tables(cur)
    main._ensure_user_scenarios_table()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    C.forget_access_cache()
    C.user_key_failures.clear()
    CO.invalidate_dashboard()
    with db_conn.cursor() as cur:
        _purge(cur)
        for uid, name, key in ((A, "Alice", A_KEY), (B, "Bob", B_KEY)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix) VALUES (%s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10]))
        cur.execute("INSERT INTO user_scenario_folders (id, name) VALUES (%s, 'GESICA') "
                    "ON CONFLICT (id) DO NOTHING", (G.GESICA_FOLDER_ID,))
        for fid, owner in ((FA, A), (FB, B)):
            cur.execute("INSERT INTO user_scenario_folders (id, name, owner_user_id) VALUES (%s, %s, %s)",
                        (fid, f"folder {fid}", owner))
        # SA and the master's SM are both filed in Alice's folder: she must count one.
        for sid, owner, folder in ((SA, A, FA), (SB_, B, None), (SM, None, FA)):
            cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id, folder_id, "
                        "pipeline_status) VALUES (%s, %s, 'measles', %s, %s, 'running')",
                        (sid, f"name of {sid}", owner, folder))
        cur.execute("INSERT INTO user_scenarios (id, name, query, is_system, folder_id) "
                    "VALUES (%s, 'A preset', 'preset', TRUE, %s)", (PRESET, G.GESICA_FOLDER_ID))
        for sid, docs in DOCS.items():
            for d in docs:
                cur.execute("INSERT INTO literature_document (id, title, year, source, project_context) "
                            "VALUES (%s, %s, 2021, 'pubmed', 'literev')", (d, f"Paper {d}"))
                cur.execute("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, %s)",
                            (sid, d))
    yield TestClient(main.app)
    with db_conn.cursor() as cur:
        _purge(cur)
        if created_chunk_table:
            cur.execute("DROP TABLE IF EXISTS document_chunk")
    C.forget_access_cache()
    CO.invalidate_dashboard()


def _ours(ids) -> set[str]:
    return {i for i in ids if str(i).startswith("usr-owntest-")}


def test_the_lists_of_the_home_page(two_users):
    c = two_users
    for h, mine in ((HA, {SA}), (HB, {SB_}), (HM, {SA, SB_, SM})):
        r = c.get("/user-scenarios", headers=h)
        assert r.status_code == 200 and _ours(s["id"] for s in r.json()) == mine
        running = {i["scenario_id"] for i in c.get("/activity", headers=h).json()["running"]}
        assert _ours(running) == mine
    # The presets are the master key's: a user key reads an empty list, not a 403 that failed
    # the home page's whole list.
    r = c.get("/gesica/scenarios", headers=HA)
    assert r.status_code == 200 and PRESET not in {s["id"] for s in r.json()}
    assert PRESET in {s["id"] for s in c.get("/gesica/scenarios", headers=HM).json()}


def test_a_folder_counts_only_what_its_owner_sees(two_users):
    c = two_users
    mine = {f["id"]: f["scenario_count"] for f in c.get("/user-scenario-folders", headers=HA).json()}
    assert mine == {FA: 1}, "Alice's folder holds the master's scenario too, which she does not see"
    every = {f["id"]: f["scenario_count"] for f in c.get("/user-scenario-folders", headers=HM).json()}
    assert every[FA] == 2 and every[FB] == 0
    r = c.patch(f"/user-scenario-folders/{FA}", json={"name": "renamed"}, headers=HA)
    assert r.status_code == 200 and r.json()["scenario_count"] == 1


def test_the_stats_matrices_name_only_the_callers_scenarios(two_users):
    c = two_users
    names = {SA: f"name of {SA}", SB_: f"name of {SB_}", SM: f"name of {SM}"}
    for h, mine in ((HA, {SA}), (HB, {SB_}), (HM, {SA, SB_, SM})):
        r = c.get("/corpus/stats/by-year/named", headers=h)
        assert r.status_code == 200, r.text[:200]
        body = r.json()
        assert _ours(body["heatmap_scenario_source"]) == mine
        ours_by_name = {n for n in body["scenario_by_year"] if n.startswith("name of usr-owntest-")}
        assert ours_by_name == {names[s] for s in mine}
        assert "rows" not in body and "payload" not in body, "the cache's own shape stays inside"
    alice = c.get("/corpus/stats/by-year/named", headers=HA).json()
    assert alice["heatmap_scenario_source"][SA]["sources"]["PubMed"]["total"] == 2
    # The library series is the shared library: the same for everyone.
    assert alice["by_year"] == c.get("/corpus/stats/by-year/named", headers=HM).json()["by_year"]


def test_a_scenario_in_the_filters_is_checked(two_users):
    c = two_users
    r = c.post("/ask", json={"question": "what works?", "filters": {"scenario_type": SB_}}, headers=HA)
    assert r.status_code == 404 and r.json()["detail"] == "Scenario not found"
    r = c.post("/search-facets", json={"filters": {"scenario_type": SB_}}, headers=HA)
    assert r.status_code == 404 and r.json()["detail"] == "Scenario not found"


def test_a_user_files_its_scenario_in_its_own_folders_only(two_users):
    c = two_users
    assert c.patch(f"/user-scenarios/{SA}", json={"folder_id": FB}, headers=HA).status_code == 404
    assert c.patch(f"/user-scenarios/{SA}", json={"folder_id": FA}, headers=HA).status_code == 200
    body = {"name": "owntest new", "query": "owntest new query", "search_strategy": {"q": "x"},
            "folder_id": FB}
    assert c.post("/user-scenarios", json=body, headers=HA).status_code == 404


def test_by_owner_lists_the_callers_own(two_users, db_conn):
    c = two_users
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET owner_email = 'same@example.org' WHERE id LIKE 'usr-owntest-%'")
    got = {s["id"] for s in c.get("/user-scenarios/by-owner?email=same@example.org", headers=HA).json()}
    assert got == {SA}
    got = {s["id"] for s in c.get("/user-scenarios/by-owner?email=same@example.org", headers=HM).json()}
    assert got == {SA, SB_, SM}


# ── The rule is written once ──────────────────────────────────────────────────

def test_the_condition_for_each_caller():
    master, alice = C.MASTER_CALLER, C.Caller("user", A, "Alice")
    assert C.visible_scenarios_sql(master, owner="us.owner_user_id") == ("TRUE", {})
    assert C.visible_scenarios_sql(None, scenario_id="ars.scenario_id") == ("TRUE", {})
    assert C.visible_scenarios_sql(alice, owner="us.owner_user_id") == (
        "us.owner_user_id = :visible_uid", {"visible_uid": A})
    sql, params = C.visible_scenarios_sql(alice, scenario_id="ars.scenario_id", param="p")
    assert sql == "ars.scenario_id IN (SELECT id FROM user_scenarios WHERE owner_user_id = :p)"
    assert params == {"p": A}
    for bad in ({}, {"owner": "a", "scenario_id": "b"}):
        with pytest.raises(ValueError):
            C.visible_scenarios_sql(alice, **bad)


def test_every_list_over_several_scenarios_goes_through_the_helper():
    for fn in (SC.list_user_scenarios, SC.list_user_scenarios_by_owner, SC.list_folders,
               SC.patch_folder, SC.get_activity, G._list_db_gesica_scenarios,
               CO.get_corpus_stats_by_year_named):
        src = inspect.getsource(fn)
        assert "visible_scenarios_sql(" in src, fn.__name__
        assert "caller.kind == 'user'" not in src and 'caller.kind == "user"' not in src, fn.__name__
