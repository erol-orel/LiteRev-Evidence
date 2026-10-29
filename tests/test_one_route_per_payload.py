"""One route per payload (WP-16, audit A0-13, A7-24).

The sweep of 28 October found routes that served another route's answer byte for byte:
`/pico` and `/pico-bulk` (1,028,961 bytes each on the 8k scenario), `/screening` and
`/screening-progress`, and `/clustering/status`, which repeated the whole result of
`/clustering` once a computation was done (200,242 bytes against 200,226). Each pair is now
one route: the second answers 307 to the first for one release, with a RELATIVE `Location`
(nginx serves the API under `/api/`, which uvicorn never sees), and the release after
deletes it. The status of a clustering computation is `GET /clustering?poll=true`, a read
that never starts or restarts a computation.

And the root GESICA alias, `GET /gesica/scenarios/{id}`, the detail under a second name
that no screen called, is gone.
"""
import time
from urllib.parse import urljoin

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import main  # noqa: E402
from api import gesica_routes as GR  # noqa: E402
from conftest import patch_app  # noqa: E402


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


def test_the_root_alias_is_gone():
    paths = {getattr(r, "path", None) for r in main.app.routes}
    assert "/gesica/scenarios/{scenario_id}" not in paths
    assert "/gesica/scenarios/{scenario_id}/detail" in paths
    assert not hasattr(main, "get_gesica_scenario_root_alias")
    assert _client().get("/gesica/scenarios/cardiac-arrest-prediction").status_code == 404


def test_no_client_function_calls_an_alias():
    """The screen and the scripts call the routes that remain: the 307 is for a tab still
    open on the previous interface, not a path anyone keeps using."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    front = "\n".join(p.read_text(encoding="utf-8") for p in (root / "frontend" / "src").rglob("*.ts*")
                      if ".test." not in p.name)
    scripts = "\n".join(p.read_text(encoding="utf-8") for p in (root / "scripts").glob("*.py"))
    assert "/clustering/status" not in front + scripts
    assert not re.search(r"\$\{scenarioId\}/(pico|screening)[`?]", front)
    assert not re.search(r"\{sid\}/(pico|screening)[\"?]", scripts)
    assert "clustering?poll=true" in front and "clustering?poll=true" in scripts


def test_each_alias_is_a_307_to_the_route_that_remains():
    routes = {(r.path, m): r for r in main.app.routes if hasattr(r, "methods") for m in r.methods}
    assert set(GR.REDIRECTED_ALIASES) == {
        "/gesica/scenarios/{scenario_id}/pico", "/user-scenarios/{scenario_id}/pico",
        "/gesica/scenarios/{scenario_id}/screening", "/user-scenarios/{scenario_id}/screening",
        "/gesica/scenarios/{scenario_id}/clustering/status",
        "/user-scenarios/{scenario_id}/clustering/status",
    }
    c = _client()
    for path, (target, extra) in GR.REDIRECTED_ALIASES.items():
        from fastapi.responses import RedirectResponse
        assert routes[(path, "GET")].response_class is RedirectResponse, path
        url = path.replace("{scenario_id}", "usr-x") + "?limit=5&lang=en"
        r = c.get(url, follow_redirects=False)
        assert r.status_code == 307, (path, r.status_code)
        location = r.headers["location"]
        # RELATIVE: nginx serves the API under /api/, which uvicorn never sees.
        assert not location.startswith(("/", "http")), location
        resolved = urljoin("https://literev-scenario.com/api" + url, location)
        remaining = urljoin("https://literev-scenario.com/api" + path.replace("{scenario_id}", "usr-x"), target)
        assert resolved.split("?")[0] == remaining, (resolved, remaining)
        query = resolved.split("?", 1)[1]
        assert "limit=5" in query and "lang=en" in query, query
        for k, v in extra.items():
            assert f"{k}={v}" in query, query
        assert (resolved.split("?")[0].replace("https://literev-scenario.com/api", ""), "GET") in {
            (p.replace("{scenario_id}", "usr-x"), m) for p, m in routes}, resolved


def test_a_followed_alias_lands_on_the_route_that_remains():
    from fastapi.testclient import TestClient
    c = TestClient(main.app, raise_server_exceptions=False)
    for url, landed in (("/user-scenarios/usr-x/pico?limit=7", "/user-scenarios/usr-x/pico-bulk"),
                        ("/gesica/scenarios/g-x/pico?limit=7", "/gesica/scenarios/g-x/pico-bulk"),
                        ("/user-scenarios/usr-x/screening", "/user-scenarios/usr-x/screening-progress"),
                        ("/user-scenarios/usr-x/clustering/status?lang=en", "/user-scenarios/usr-x/clustering")):
        r = c.get(url)
        assert [h.status_code for h in r.history] == [307], url
        assert r.url.path == landed, (url, str(r.url))
        if "limit=7" in url:
            assert r.url.params["limit"] == "7"
        if "status" in url:
            assert r.url.params["poll"] == "true" and r.url.params["lang"] == "en"


def test_the_clustering_poll_only_reads(monkeypatch):
    """`?poll=true` (where `/clustering/status` now leads) says where a computation stands
    and never starts one: a computation in error stays in error, none is started for a
    scenario without one. The plain GET still starts it, as before."""
    from api import clustering as CL
    patch_app(monkeypatch, "_get_user_scenario_or_404", lambda sid: {"id": sid})
    patch_app(monkeypatch, "_load_viz_cache", lambda sid, col, ttl=None: None)
    started: list[str] = []
    patch_app(monkeypatch, "_run_clustering_background",
              lambda sid, force, lang: started.append(sid))
    sid = "usr-poll-test"
    c = _client()
    monkeypatch.setitem(CL._clustering_jobs, sid, {"status": "error", "error": "boom"})
    for url in (f"/user-scenarios/{sid}/clustering?poll=true&lang=en",
                f"/user-scenarios/{sid}/clustering/status?lang=en",
                f"/gesica/scenarios/{sid}/clustering?poll=true",
                f"/gesica/scenarios/{sid}/clustering/status"):
        body = c.get(url).json()
        assert body["status"] == "error" and body["error"] == "boom", (url, body)
    assert CL._clustering_jobs[sid] == {"status": "error", "error": "boom"}
    monkeypatch.delitem(CL._clustering_jobs, sid)
    assert c.get(f"/user-scenarios/{sid}/clustering?poll=true").json()["status"] == "not_started"
    assert sid not in CL._clustering_jobs and started == []
    # The plain GET is the one that starts it.
    assert c.get(f"/user-scenarios/{sid}/clustering").json()["status"] == "running"
    for _ in range(50):
        if started:
            break
        time.sleep(0.02)
    assert started == [sid]
    monkeypatch.delitem(CL._clustering_jobs, sid, raising=False)
