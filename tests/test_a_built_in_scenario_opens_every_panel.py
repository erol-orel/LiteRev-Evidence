"""A built-in scenario opens every panel, for every key, and only the master key changes it.

The built-in scenarios (the GESICA catalogue: rows of `user_scenarios` with `is_system`, in
the folder `fld-gesica-main`) were reached by the interface under `/gesica/scenarios/{id}/...`
(frontend `scenarioBase`), a family of about twenty forwarders, while it builds some seventy
paths for a scenario. Their extraction, codebook, geography, pooled estimates, variables
register, readiness strip, double-blind queue and registration, corpus facets and bulk
exclusions answered 404 (audit A7-10). Their detail carried no `capabilities`, so the page did
not filter its tabs. And a user key, or the read-only key of the demo tour, got 403 on every one
of them: only the master key opened a built-in.

Now:

- the interface sends every scenario to `/user-scenarios/{id}/...`, whose handlers resolve a
  built-in by id like any scenario: every path the client builds answers on a built-in;
- one access rule (api/core.py, `scenario_refusal`): a built-in is read by every valid key
  (the master, a user's, a read-only one) and changed by the master key only (403); a user's
  scenario stays its owner's (404 for anyone else);
- the built-in detail carries `kind` and `capabilities`, read as a user scenario's are, under
  both URLs;
- the old `/gesica/scenarios/{id}/...` URLs keep answering: the forwarders that existed, and
  every other path by a 307 to its `/user-scenarios` twin.

Pinned on Postgres with the gate on.
"""
from __future__ import annotations

import hashlib
import pathlib
import re
from urllib.parse import urljoin

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import main
from api import core as C
from api import gesica as G

ROOT = pathlib.Path(__file__).resolve().parent.parent
MASTER = "test-write-key"
ADMIN = "a" * 48
U_KEY, R_KEY = "lrk_" + "U" * 43, "lrk_" + "Q" * 43
U, R = "usk-test-bi-u", "usk-test-bi-r"
BUILT_IN, MINE, MINE_R = "bitest-preset", "usr-bitest-u", "usr-bitest-r"
SCENARIOS = (BUILT_IN, MINE, MINE_R)
DOCS = (9_420_001, 9_420_002, 9_420_003)
HM, HU, HR = {"X-API-Key": MASTER}, {"X-API-Key": U_KEY}, {"X-API-Key": R_KEY}


def _purge(cur) -> None:
    for table in ("article_scenarios", "scenario_reviewer", "scenario_settings", "double_blind_audit",
                  "double_blind_suggested"):
        cur.execute(f"DELETE FROM {table} WHERE scenario_id = ANY(%s)", (list(SCENARIOS),))
    cur.execute("DELETE FROM user_scenarios WHERE id = ANY(%s) OR owner_user_id LIKE 'usk-test-bi-%%'",
                (list(SCENARIOS),))
    cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-test-bi-%'")
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))


@pytest.fixture
def keys(db_conn, monkeypatch):
    """A built-in scenario with three papers, a user key that owns one scenario, a read-only
    key, and the gate on."""
    main._ensure_user_scenarios_table()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    monkeypatch.setattr(C, "ADMIN_API_KEY", ADMIN)
    C.forget_access_cache()
    C.user_key_failures.clear()
    C.admin_failures.clear()
    with db_conn.cursor() as cur:
        _purge(cur)
        for uid, name, key, ro in ((U, "Ursula", U_KEY, False), (R, "Tour", R_KEY, True)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix, read_only) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10], ro))
        cur.execute("INSERT INTO user_scenario_folders (id, name) VALUES (%s, 'GESICA') "
                    "ON CONFLICT (id) DO NOTHING", (G.GESICA_FOLDER_ID,))
        cur.execute("INSERT INTO user_scenarios (id, name, title, query, is_system, folder_id) "
                    "VALUES (%s, 'A preset', 'A preset', 'measles vaccination', TRUE, %s)",
                    (BUILT_IN, G.GESICA_FOLDER_ID))
        cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id) VALUES (%s, 'mine', "
                    "'measles', %s)", (MINE, U))
        for d in DOCS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, project_context) "
                        "VALUES (%s, %s, 'Measles vaccination coverage in a cohort.', 2021, 'pubmed', "
                        "'literev')", (d, f"Paper {d}"))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, %s)",
                        (BUILT_IN, d))
    yield TestClient(main.app)
    with db_conn.cursor() as cur:
        _purge(cur)
    C.forget_access_cache()


# ── Every path the client builds for a scenario answers on a built-in ─────────────────────

#: Each segment of a path: a literal one, or a `${...}` one (a path parameter). A `${q}` glued
#: to the last segment is a query string, and ends the path.
_SEGMENTS = r"((?:/[A-Za-z0-9_.\-]+|/\$\{[^}]*\})*)"
#: Where the client starts a scenario's URL, and the sub-path that start stands for:
#: `scenarioBase`, the `/user-scenarios` prefix written out, and its two helpers.
_STARTS = (
    (r"\$\{(?:scenarioBase\(scenarioId\)|base)\}/\$\{scenarioId\}", ""),
    (r"\$\{API_BASE_URL\}/user-scenarios/\$\{(?:encodeURIComponent\()?scenarioId\)?\}", ""),
    (r"\$\{neighboursBase\(scenarioId\)\}", "/neighbours"),
    (r"\$\{fullTextBase\(scenarioId\)\}", "/double-blind/fulltext"),
)


def _client_families() -> set[str]:
    """The paths the interface builds for a scenario, after `/{scenarioId}`, with every `${...}`
    folded to `{}` (frontend/src/lib/api.ts)."""
    src = (ROOT / "frontend" / "src" / "lib" / "api.ts").read_text(encoding="utf-8")
    out = set()
    for start, prefix in _STARTS:
        for m in re.finditer(start + _SEGMENTS, src):
            out.add(prefix + re.sub(r"\$\{[^}]*\}", "{}", m.group(1)))
    return out


def _user_scenario_gets() -> set[str]:
    """The GET routes under `/user-scenarios/{scenario_id}`, as sub-paths with every other
    parameter folded to `{}`."""
    return {re.sub(r"\{[^}]*\}", "{}", r.path[len("/user-scenarios/{scenario_id}"):])
            for r in main.app.routes
            if isinstance(r, APIRoute) and "GET" in r.methods
            and r.path.startswith("/user-scenarios/{scenario_id}/")}


#: The query parameters a route needs (what the client sends).
_PARAMS = {
    "/articles/export": f"ids={DOCS[0]},{DOCS[1]}&format=csv",
    "/concepts/export": "composed=true&min_count=1&format=csv",
    "/extraction/coverage/export": "item=all&which=both&format=csv",
    "/variables-of-interest/crosstab": "rows=design&cols=country&lang=en",
    "/variables-of-interest/crosstab/export": "rows=design&cols=country&lang=en",
    "/double-blind/queue": "reviewer_code=R1&limit=25",
    "/double-blind/fulltext/queue": "reviewer_code=R1&limit=25",
    "/concepts/cooccurring": "concept=topic:measles",
    "/gap-map/papers": "row=topic:measles&col=design:cohort",
    "/double-blind/decisions": "reviewer_code=R1&limit=200",
    "/extraction/export": "format=csv",
    "/extraction/report": "format=md&lang=en",
}
#: What a family answers on a scenario with nothing extracted, other than 200: its own answer,
#: never the 404 of a path that does not exist.
_OWN_ANSWER = {
    "/extraction/report": (409, "Nothing is extracted yet"),
}


def _families_read_on_a_built_in() -> list[str]:
    """Every GET family the client builds for a scenario, an article's own (`/articles/{}/...`,
    `/neighbours/article/{}`) named by one of the built-in's papers. A cluster's export needs a
    computed clustering, and a question's a question asked: they are left out."""
    families = _client_families() & _user_scenario_gets()
    return sorted(f for f in families
                  if "{}" not in f or f.startswith("/articles/{}/") or f == "/neighbours/article/{}")


def _read_every_family(c, headers) -> dict[str, tuple[int, str]]:
    seen = {}
    for sub in _families_read_on_a_built_in():
        q = _PARAMS.get(sub)
        path = sub.replace("{}", str(DOCS[0]))
        r = c.get(f"/user-scenarios/{BUILT_IN}{path}" + (f"?{q}" if q else ""), headers=headers)
        seen[sub] = (r.status_code, r.text[:200])
    return seen


def _answered(seen: dict[str, tuple[int, str]]) -> dict[str, tuple[int, str]]:
    """The families that did not answer as they should: 200, or their own answer."""
    wrong = {}
    for sub, (status, body) in seen.items():
        own = _OWN_ANSWER.get(sub)
        if status == 200 or (own and status == own[0] and own[1] in body):
            continue
        wrong[sub] = (status, body)
    return wrong


def test_the_client_reads_more_than_the_old_family_held():
    """The sweep below reads what the client builds: some seventy families, of which the old
    `/gesica` family held about twenty. Each family read here answered 404 on a built-in
    before, unless it was one of those."""
    families = _families_read_on_a_built_in()
    assert len(families) > 45, families
    old = {re.sub(r"\{[^}]*\}", "{}", r.path[len("/gesica/scenarios/{scenario_id}"):])
           for r in main.app.routes
           if isinstance(r, APIRoute) and r.path.startswith("/gesica/scenarios/{scenario_id}/")
           and "{rest:path}" not in r.path}
    newly_reached = [f for f in families if f not in old]
    for f in ("/extraction/status", "/codebook", "/extraction/geography", "/extraction/pooled",
              "/variables-of-interest", "/outputs", "/double-blind/queue", "/corpus/facets",
              "/bulk-exclusions/preview"):
        assert f in newly_reached, f


def test_every_client_family_answers_on_a_built_in_for_the_master_key(keys):
    c = keys
    r = c.post(f"/user-scenarios/{BUILT_IN}/double-blind/register?reviewer_code=R1", headers=HM)
    assert r.status_code == 200, r.text[:300]
    assert _answered(_read_every_family(c, HM)) == {}


@pytest.mark.parametrize("who", ["user", "read-only"])
def test_a_user_key_and_a_read_only_key_read_every_family_of_a_built_in(keys, who):
    c = keys
    c.post(f"/user-scenarios/{BUILT_IN}/double-blind/register?reviewer_code=R1", headers=HM)
    headers = HU if who == "user" else HR
    assert _answered(_read_every_family(c, headers)) == {}
    # A user's scenario keeps its owner's rule: the read-only key does not see Ursula's.
    assert c.get(f"/user-scenarios/{MINE}/counts", headers=HU).status_code == 200
    r = c.get(f"/user-scenarios/{MINE}/counts", headers=HR)
    assert r.status_code == 404 and r.json()["detail"] == "Scenario not found"


# ── The list, the detail and its capabilities ─────────────────────────────────────────────

def test_every_key_lists_the_built_ins(keys):
    c = keys
    for h in (HM, HU, HR):
        r = c.get("/gesica/scenarios", headers=h)
        assert r.status_code == 200 and BUILT_IN in {s["id"] for s in r.json()}, r.text[:200]
    # A user's own list stays its own: the built-ins are listed apart, above.
    for h in (HU, HR):
        assert BUILT_IN not in {s["id"] for s in c.get("/user-scenarios", headers=h).json()}


def test_the_detail_of_a_built_in_carries_its_capabilities_under_both_urls(keys, db_conn):
    c = keys
    for h in (HM, HU, HR):
        new = c.get(f"/user-scenarios/{BUILT_IN}/detail?lang=en", headers=h)
        old = c.get(f"/gesica/scenarios/{BUILT_IN}/detail?lang=en", headers=h)
        assert new.status_code == 200 and old.status_code == 200, (new.text[:200], old.text[:200])
        body = new.json()
        assert body == old.json(), "one detail for a built-in, whichever URL"
        assert body["title"] == "A preset" and body["is_user_scenario"] is False
        assert body["kind"] == "predictive" and body["capabilities"] == ["model_spec"]
        assert body["corpus_stats"]["total"] == len(DOCS)
    # The same logic as a user scenario's: a review keeps no model tab.
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET kind = 'review' WHERE id = %s", (BUILT_IN,))
    body = c.get(f"/user-scenarios/{BUILT_IN}/detail", headers=HU).json()
    assert body["kind"] == "review" and body["capabilities"] == []


# ── Only the master key changes a built-in ───────────────────────────────────────────────

def _refused_as_built_in(r) -> bool:
    return r.status_code == 403 and r.json().get("detail") == C.BUILT_IN_REFUSAL


def _name(db_conn) -> str:
    with db_conn.cursor() as cur:
        cur.execute("SELECT name FROM user_scenarios WHERE id = %s", (BUILT_IN,))
        return cur.fetchone()[0]


def test_a_user_key_cannot_change_a_built_in(keys, db_conn):
    c = keys
    for method, path, body in (
            ("PATCH", f"/user-scenarios/{BUILT_IN}", {"name": "taken"}),
            ("DELETE", f"/user-scenarios/{BUILT_IN}", None),
            ("POST", f"/user-scenarios/{BUILT_IN}/extraction/run", None),
            ("PUT", f"/user-scenarios/{BUILT_IN}/codebook", {"variables": []}),
            ("POST", f"/user-scenarios/{BUILT_IN}/double-blind/register?reviewer_code=R2", None),
            ("POST", f"/user-scenarios/{BUILT_IN}/bulk-exclusions", {"reason": "x"}),
            ("POST", f"/user-scenarios/{BUILT_IN}/articles/{DOCS[0]}/screen?status=excluded", None),
            ("PATCH", f"/scenarios/{BUILT_IN}/settings", {"similarity_threshold": 0.9}),
            # The old family is the same scenario, under the same rule.
            ("POST", f"/gesica/scenarios/{BUILT_IN}/articles/{DOCS[0]}/screen?status=excluded", None),
            # A read that recomputes and rewrites what everyone is served is a write.
            ("GET", f"/user-scenarios/{BUILT_IN}/concept-graph?refresh=true", None),
            ("GET", f"/user-scenarios/{BUILT_IN}/clustering?force_refresh=true", None),
            ("GET", f"/gesica/scenarios/{BUILT_IN}/evidence-brief?refresh=1", None),
            # Its alert subscribers are a list the showcase shares: named in the query string
            # or in the body, by a request that writes, a built-in is the master key's too.
            ("DELETE", f"/alerts/unsubscribe?email=a@example.org&scenario_id={BUILT_IN}", None),
            ("POST", "/alerts/subscribe", {"email": "a@example.org", "scenario_id": BUILT_IN})):
        r = c.request(method, path, json=body, headers=HU)
        assert _refused_as_built_in(r), (method, path, r.status_code, r.text[:200])
        # The read-only key is refused the same, by its own rule first for a method that writes.
        r = c.request(method, path, json=body, headers=HR)
        assert r.status_code == 403, (method, path, r.status_code, r.text[:200])
    assert _name(db_conn) == "A preset", "nothing was written"
    # The master key changes it.
    r = c.patch(f"/user-scenarios/{BUILT_IN}", json={"name": "Renamed preset"}, headers=HM)
    assert r.status_code == 200, r.text[:200]
    assert _name(db_conn) == "Renamed preset"


def test_a_user_key_reads_a_built_in_through_a_post_that_writes_nothing(keys):
    c = keys
    r = c.post(f"/user-scenarios/{BUILT_IN}/articles/export",
               json={"ids": [DOCS[0], DOCS[1]], "format": "csv"}, headers=HU)
    assert r.status_code == 200, r.text[:200]
    r = c.post(f"/user-scenarios/{BUILT_IN}/subset/preview", json={"designs": ["cohort"]}, headers=HU)
    assert not _refused_as_built_in(r) and r.status_code < 500, (r.status_code, r.text[:200])
    # The read-only key sends no POST at all, a read included: its own rule.
    r = c.post(f"/user-scenarios/{BUILT_IN}/subset/preview", json={"designs": ["cohort"]}, headers=HR)
    assert r.status_code == 403 and r.json()["detail"] == C.READ_ONLY_REFUSAL
    # A built-in named in the query string or the body of a read passes the gate too.
    for h in (HU, HR):
        r = c.get(f"/corpus/stats?scenario_id={BUILT_IN}", headers=h)
        assert r.status_code == 200, r.text[:200]
    r = c.post("/search-facets", json={"filters": {"scenario_type": BUILT_IN}}, headers=HU)
    assert r.status_code not in (403, 404) and r.status_code < 500, (r.status_code, r.text[:200])


def test_a_user_scenario_is_still_its_owners_alone(keys, db_conn):
    c = keys
    r = c.patch(f"/user-scenarios/{MINE}", json={"name": "still mine"}, headers=HU)
    assert r.status_code == 200, r.text[:200]
    for h in (HR,):
        r = c.get(f"/user-scenarios/{MINE}/detail", headers=h)
        assert r.status_code == 404 and r.json()["detail"] == "Scenario not found"
    # A built-in handed to a user by the admin panel, before it refused them, keeps that owner
    # on its row: it stays the master's to change all the same. The gate's 30-second memory
    # is cleared, so that the row is read as it now stands.
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET owner_user_id = %s WHERE id = %s", (U, BUILT_IN))
    C.forget_access_cache()
    assert C.scenario_record(BUILT_IN) == (True, U, True)
    assert C.caller_owns(C.Caller("user", U, "Ursula"), BUILT_IN) is False
    assert C.caller_may_read(C.Caller("user", U, "Ursula"), BUILT_IN) is True
    assert C.caller_owns(C.MASTER_CALLER, BUILT_IN) is True
    r = c.patch(f"/user-scenarios/{BUILT_IN}", json={"name": "taken"}, headers=HU)
    assert _refused_as_built_in(r), (r.status_code, r.text[:200])
    r = c.post(f"/user-scenarios/{BUILT_IN}/articles/{DOCS[0]}/screen?status=excluded", headers=HU)
    assert _refused_as_built_in(r), (r.status_code, r.text[:200])
    assert _name(db_conn) == "A preset", "nothing was written"
    # Its owner reads it as every key does.
    assert c.get(f"/user-scenarios/{BUILT_IN}/detail", headers=HU).status_code == 200


# ── A recomputation, however it is spelt ─────────────────────────────────────────────────

#: The recomputations a GET can ask of a scenario, under both families, `{v}` the flag's value.
_RECOMPUTES = (
    f"/user-scenarios/{BUILT_IN}/clustering?force_refresh={{v}}",
    f"/gesica/scenarios/{BUILT_IN}/clustering?force_refresh={{v}}",
    f"/user-scenarios/{BUILT_IN}/concept-graph?refresh={{v}}",
    f"/gesica/scenarios/{BUILT_IN}/concept-graph?refresh={{v}}",
    f"/scenarios/{BUILT_IN}/seir/projection?refresh={{v}}",
    f"/user-scenarios/{BUILT_IN}/evidence-brief?refresh={{v}}",
    f"/gesica/scenarios/{BUILT_IN}/evidence-brief?refresh={{v}}",
    # Repeated: whichever of its values the handler reads, one asks a recomputation.
    f"/user-scenarios/{BUILT_IN}/evidence-brief?refresh=0&refresh={{v}}",
    f"/user-scenarios/{BUILT_IN}/evidence-brief?refresh={{v}}&refresh=0",
)


@pytest.mark.parametrize("value", ["t", "y", "T", "Y", "on", "true", "1"])
def test_every_spelling_of_a_recomputation_is_a_write_on_a_built_in(keys, value):
    """The handlers parse the flag with pydantic, which reads "t", "y", "on" and any case of
    them as true: the gate listed "1", "true", "yes" and "on", so `?force_refresh=y` passed it
    and the handler recomputed and rewrote what everyone is served."""
    c = keys
    for path in _RECOMPUTES:
        for h in (HU, HR):
            r = c.get(path.format(v=value), headers=h)
            assert _refused_as_built_in(r), (path, value, h is HR, r.status_code, r.text[:200])


@pytest.mark.parametrize("value", ["0", "false", "f", "n", "no", "off", "F", "OFF"])
def test_a_false_flag_is_a_plain_read_of_a_built_in(keys, value):
    c = keys
    for h in (HU, HR):
        r = c.get(f"/user-scenarios/{BUILT_IN}/evidence-brief?refresh={value}", headers=h)
        assert r.status_code == 200, (value, r.status_code, r.text[:200])


def test_the_gate_never_lets_through_a_flag_the_handler_reads_as_true():
    """Every value pydantic reads as true is a recomputation to the gate; every value it reads
    as false is not. A value it refuses (422) never reaches the handler: either is safe."""
    from pydantic import TypeAdapter
    from starlette.datastructures import QueryParams

    parse = TypeAdapter(bool).validate_python
    for v in ("1", "0", "t", "f", "y", "n", "T", "F", "Y", "N", "on", "off", "On", "OFF", "yes",
              "no", "true", "false", "TRUE", "False", "", " 1", "1 ", " 0", "2", "maybe"):
        try:
            handler = parse(v)
        except Exception:                                    # noqa: BLE001 - a 422
            handler = None
        for flag in ("refresh", "force_refresh"):
            gate = C._asks_a_recomputation(QueryParams([(flag, v)]))
            if handler is True:
                assert gate, (flag, v)
            elif handler is False:
                assert not gate, (flag, v)
    assert not C._asks_a_recomputation(QueryParams("lang=en"))
    assert C._asks_a_recomputation({"refresh": "Y"}) and not C._asks_a_recomputation({"refresh": "n"})


# ── A read that would record into a scenario it may not change ───────────────────────────

def _recorded(db_conn, sid: str) -> int:
    with db_conn.cursor() as cur:
        cur.execute("SELECT (SELECT count(*) FROM double_blind_audit WHERE scenario_id = %s)"
                    " + (SELECT count(*) FROM double_blind_suggested WHERE scenario_id = %s)", (sid, sid))
        return int(cur.fetchone()[0])


def _with_an_audit_sample(c, db_conn, sid: str) -> None:
    """The papers linked to `sid`, an audit sample of three drawn below the threshold (they
    carry no score), and the code R1 registered: what the queue then serves as audit is what
    it records."""
    with db_conn.cursor() as cur:
        for d in DOCS:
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


def test_the_double_blind_queue_of_a_built_in_records_nothing_for_a_key_that_may_not_change_it(
        keys, db_conn):
    """The queue records the audit articles and the model's suggestions it serves, so that a
    vote is ranked under the stratum its reviewer saw. That was a write into a built-in by any
    key: now only a key that may change the scenario records; the others read the same page."""
    c = keys
    _with_an_audit_sample(c, db_conn, BUILT_IN)
    pages = []
    for h in (HU, HR):
        q = _queue(c, BUILT_IN, h)
        assert sum(a["audit_sample"] for a in q["articles"]) == 3, "the sample is served"
        pages.append([a["id"] for a in q["articles"]])
        assert _recorded(db_conn, BUILT_IN) == 0, "a read of a key that may not change it wrote"
    q = _queue(c, BUILT_IN, HM)
    assert [a["id"] for a in q["articles"]] == pages[0] == pages[1], "one page, whoever reads it"
    assert _recorded(db_conn, BUILT_IN) == 3, "the master key records what it served, as before"


def test_the_read_only_key_records_nothing_even_on_its_own_scenario(keys, db_conn):
    c = keys
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id) "
                    "VALUES (%s, 'the tour''s', 'measles', %s)", (MINE_R, R))
    C.forget_access_cache()
    for sid in (MINE_R, MINE):
        _with_an_audit_sample(c, db_conn, sid)
    assert sum(a["audit_sample"] for a in _queue(c, MINE_R, HR)["articles"]) == 3
    assert _recorded(db_conn, MINE_R) == 0
    # A full user key on its own scenario records, as before.
    assert sum(a["audit_sample"] for a in _queue(c, MINE, HU)["articles"]) == 3
    assert _recorded(db_conn, MINE) == 3


# ── The admin panel never hands a built-in to a user, and clears an old hand-over ────────

def _owner(db_conn, sid: str) -> str | None:
    with db_conn.cursor() as cur:
        cur.execute("SELECT owner_user_id FROM user_scenarios WHERE id = %s", (sid,))
        return cur.fetchone()[0]


def test_the_admin_panel_clears_the_owner_of_a_built_in_but_never_sets_one(keys, db_conn):
    c = keys
    adm = {"X-Admin-Key": ADMIN}
    # Handed over before the panel refused it: the row carries an owner, which clears.
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET owner_user_id = %s WHERE id = %s", (U, BUILT_IN))
    r = c.put(f"/admin/scenario-owners/{BUILT_IN}", json={"user_id": None}, headers=adm)
    assert r.status_code == 200 and r.json()["owner_user_id"] is None, r.text[:200]
    assert _owner(db_conn, BUILT_IN) is None
    # Handing it to a user is refused, and writes nothing.
    r = c.put(f"/admin/scenario-owners/{BUILT_IN}", json={"user_id": U}, headers=adm)
    assert r.status_code == 409 and "built-in" in r.json()["detail"], r.text[:200]
    assert _owner(db_conn, BUILT_IN) is None
    # A user scenario still goes to a user and back; an unknown one is still unknown.
    r = c.put(f"/admin/scenario-owners/{MINE}", json={"user_id": R}, headers=adm)
    assert r.status_code == 200 and _owner(db_conn, MINE) == R, r.text[:200]
    r = c.put(f"/admin/scenario-owners/{MINE}", json={"user_id": None}, headers=adm)
    assert r.status_code == 200 and _owner(db_conn, MINE) is None, r.text[:200]
    r = c.put("/admin/scenario-owners/usr-bitest-nowhere", json={"user_id": U}, headers=adm)
    assert r.status_code == 404, r.text[:200]
    # The panel's list still leaves the built-ins out.
    listed = {s["id"] for s in c.get("/admin/scenario-owners", headers=adm).json()["scenarios"]}
    assert MINE in listed and BUILT_IN not in listed


# ── The old URLs keep answering ──────────────────────────────────────────────────────────

def test_the_old_gesica_urls_still_answer(keys):
    c = keys
    for h in (HM, HU, HR):
        # A forwarder that existed, and paths that never did, now a 307 to their twin.
        for path in (f"/gesica/scenarios/{BUILT_IN}/prisma", f"/gesica/scenarios/{BUILT_IN}/detail",
                     f"/gesica/scenarios/{BUILT_IN}/extraction/status", f"/gesica/scenarios/{BUILT_IN}/codebook",
                     f"/gesica/scenarios/{BUILT_IN}/outputs?lang=fr"):
            r = c.get(path, headers=h)
            assert r.status_code == 200, (path, r.status_code, r.text[:200])
    r = c.get(f"/gesica/scenarios/{BUILT_IN}/outputs?lang=fr", headers=HU, follow_redirects=False)
    assert r.status_code == 307
    location = r.headers["location"]
    assert not location.startswith("/"), "relative: nginx serves the API under /api/"
    assert urljoin(f"https://host/api/gesica/scenarios/{BUILT_IN}/outputs", location) == \
        f"https://host/api/user-scenarios/{BUILT_IN}/outputs?lang=fr"
    r = c.get(f"/gesica/scenarios/{BUILT_IN}/articles/{DOCS[0]}/text", headers=HM, follow_redirects=False)
    assert urljoin(f"https://host/api/gesica/scenarios/{BUILT_IN}/articles/{DOCS[0]}/text",
                   r.headers["location"]) == f"https://host/api/user-scenarios/{BUILT_IN}/articles/{DOCS[0]}/text"
    # Another user's scenario under the old prefix is refused as under the new one.
    r = c.get(f"/gesica/scenarios/{MINE}/extraction/status", headers=HR)
    assert r.status_code == 404 and r.json()["detail"] == "Scenario not found"


def test_the_redirect_never_shadows_a_route_of_the_old_family():
    """Registered after every other `/gesica/scenarios/...` route, so each one keeps serving
    its own path (api/__init__.py imports the modules that declare them first)."""
    paths = [getattr(r, "path", "") for r in main.app.routes]
    catch_all = paths.index("/gesica/scenarios/{scenario_id}/{rest:path}")
    assert all(i < catch_all for i, p in enumerate(paths)
               if p.startswith("/gesica/scenarios/") and i != catch_all)
    # The root alias stays gone (tests/test_one_route_per_payload.py).
    assert "/gesica/scenarios/{scenario_id}" not in paths
