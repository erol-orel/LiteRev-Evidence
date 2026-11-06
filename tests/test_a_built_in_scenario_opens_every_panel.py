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
U_KEY, R_KEY = "lrk_" + "U" * 43, "lrk_" + "Q" * 43
U, R = "usk-test-bi-u", "usk-test-bi-r"
BUILT_IN, MINE = "bitest-preset", "usr-bitest-u"
DOCS = (9_420_001, 9_420_002, 9_420_003)
HM, HU, HR = {"X-API-Key": MASTER}, {"X-API-Key": U_KEY}, {"X-API-Key": R_KEY}


def _purge(cur) -> None:
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id IN (%s, %s)", (BUILT_IN, MINE))
    cur.execute("DELETE FROM user_scenarios WHERE id IN (%s, %s) OR owner_user_id LIKE 'usk-test-bi-%%'",
                (BUILT_IN, MINE))
    cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-test-bi-%'")
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))


@pytest.fixture
def keys(db_conn, monkeypatch):
    """A built-in scenario with three papers, a user key that owns one scenario, a read-only
    key, and the gate on."""
    main._ensure_user_scenarios_table()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    C.forget_access_cache()
    C.user_key_failures.clear()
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


def test_a_user_scenario_is_still_its_owners_alone(keys):
    c = keys
    r = c.patch(f"/user-scenarios/{MINE}", json={"name": "still mine"}, headers=HU)
    assert r.status_code == 200, r.text[:200]
    for h in (HR,):
        r = c.get(f"/user-scenarios/{MINE}/detail", headers=h)
        assert r.status_code == 404 and r.json()["detail"] == "Scenario not found"
    # A built-in handed to a user by the admin panel stays the master's to change.
    assert C.caller_owns(C.Caller("user", U, "Ursula"), BUILT_IN) is False
    assert C.caller_may_read(C.Caller("user", U, "Ursula"), BUILT_IN) is True
    assert C.caller_owns(C.MASTER_CALLER, BUILT_IN) is True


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
