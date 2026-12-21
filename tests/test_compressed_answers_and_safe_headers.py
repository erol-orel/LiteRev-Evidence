"""Compressed answers, four safe headers, a CORS list that names the real site (WP-15).

Production, 28 October 2026 (audit A0-07, A0-08, A4-10): nothing was compressed, neither
the JSON (311 KB for the scenario list on every page) nor the 862 KB bundle, because
nginx compressed its HTML only and the API not at all; no answer carried
Strict-Transport-Security, X-Content-Type-Options, X-Frame-Options or Referrer-Policy, and
nginx printed its version; the CORS list named `literev.im`, a domain that is not
production, opened eight local origins, and left the real site out.

What this file pins:

- the API compresses an answer of 1 KB or more for a client that accepts gzip, and leaves a
  smaller answer, or a client without gzip, alone; an event stream leaves event by event,
  whatever the Starlette version on the server (only 0.46 and later leave it alone by
  themselves, and the stand-in below behaves like the older ones);
- every answer carries the four headers once, a 404, a 401, a 429 of the limiter, a
  refused preflight and the 500 of an unhandled exception included (Starlette's
  ServerErrorMiddleware sits outside every user middleware: its own 500 had none);
- a preflight from the removed origins is refused, the site's own is allowed, and the local
  origins need the development flag;
- deploy.sh's nginx step: the same four headers as the API, written so the API's own copy is
  never doubled, the JavaScript, CSS, JSON and SVG types compressed, the version hidden, and
  the step run for real with a stand-in nginx: validated before any reload, the previous
  file put back on a refusal, nothing reloaded when nothing changed;
- the snippet put by the deploy itself in every block of the site that sets its own
  add_header (`/`, `/assets/`, the images): such a block inherits none from the http level,
  so the pages and the bundle left without the headers until someone edited the site by
  hand (WP-15 review). scripts/nginx_site_headers.py reads the file as nginx does, and the
  edit goes through the same validate-or-restore path as the snippets;
- the proxy the API trusts: every deploy reads nginx's X-Forwarded-For, uvicorn's bind
  address and its trust into its public log, and pins that trust to nginx with a drop-in of
  the unit (`FORWARDED_ALLOW_IPS=127.0.0.1`, what uvicorn reads without the flag the plan
  named), written only when it differs, reloaded before the restart, put back on a failure,
  without reading or printing the unit (WP-15 review);
- the home page's tree logo, drawn at 80 CSS pixels, is no longer a 192 KB 1600 px JPEG:
  38% of what the home page transferred (WP-15 review, the 400 KB walk).
"""
from __future__ import annotations

import asyncio
import gzip
from contextlib import contextmanager
import inspect
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient

import main
from api import core
from conftest import app_client as _client

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy.sh"
SITE_TOOL = ROOT / "scripts" / "nginx_site_headers.py"
#: A route of the real API that reads no database and answers about 4 KB of JSON.
BIG_ROUTE = "/study-design-vocabulary"


# ── compression ──────────────────────────────────────────────────────────────────────

def test_an_answer_over_one_kilobyte_leaves_compressed():
    r = _client().get(BIG_ROUTE, headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert len(r.content) > core.GZIP_MINIMUM_SIZE, "the route must answer more than 1 KB"
    assert r.headers.get("content-encoding") == "gzip"
    assert "accept-encoding" in r.headers.get("vary", "").lower(), "a cache must key on it"
    # The length on the wire is the compressed one, and it is still sent: the middleware
    # sits inside the limiter, so the answer is not relayed as a stream of unknown length.
    assert int(r.headers["content-length"]) < len(r.content)
    assert r.json()["levels"], "the body reads back whole"


def test_a_small_answer_or_a_client_without_gzip_gets_it_plain():
    small = _client().get("/no-such-route", headers={"Accept-Encoding": "gzip"})
    assert small.status_code == 404
    assert len(small.content) < core.GZIP_MINIMUM_SIZE
    assert "content-encoding" not in small.headers
    plain = _client().get(BIG_ROUTE, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
    assert int(plain.headers["content-length"]) == len(plain.content)


def test_the_compression_is_inside_the_limiter_and_the_headers_outside_everything():
    """Outside the limiter (a BaseHTTPMiddleware, which relays every answer as a stream),
    GZipMiddleware compressed a 22-byte 404 and dropped every Content-Length."""
    stack = [m.cls.__name__ for m in main.app.user_middleware]
    assert stack[0] == "SecurityHeadersMiddleware", stack
    assert stack[-1] == "CompressionMiddleware", stack


@pytest.mark.parametrize("ctype,never", [
    ("text/event-stream", True),
    ("text/event-stream; charset=utf-8", True),
    ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", True),
    ("image/png", True),
    ("video/mp4", True),
    ("application/json", False),
    ("text/csv; charset=utf-8", False),
    ("text/event-streamer", False),
    ("", False),
])
def test_what_is_never_compressed(ctype, never):
    assert core.is_never_compressed(ctype) is never


def _stream_app() -> FastAPI:
    a = FastAPI()

    @a.get("/events")
    def events():
        return StreamingResponse((f"event: token\ndata: {i}\n\n" for i in range(5)),
                                 media_type="text/event-stream")

    @a.get("/csv")
    def csv():
        return StreamingResponse((f"{i},{'z' * 60}\n" for i in range(200)), media_type="text/csv")

    @a.get("/big")
    def big():
        return JSONResponse({"x": "y" * 5000})

    return a


def _drive(app, path: str) -> tuple[dict, list[bytes]]:
    """Run one GET through an ASGI app, accepting gzip: the start headers and the body
    messages exactly as the app sent them (TestClient would join the chunks)."""
    messages: list[dict] = []
    asked: list[int] = []

    async def receive():
        if not asked:
            asked.append(1)
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()                           # never disconnects

    async def send(message):
        messages.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
             "http_version": "1.1", "method": "GET", "scheme": "http", "path": path,
             "raw_path": path.encode(), "query_string": b"", "root_path": "",
             "headers": [(b"accept-encoding", b"gzip")], "server": ("test", 80),
             "client": ("test", 1)}
    asyncio.run(app(scope, receive, send))
    start = next(m for m in messages if m["type"] == "http.response.start")
    headers = {bytes(k).decode().lower(): bytes(v).decode() for k, v in start["headers"]}
    bodies = [m.get("body", b"") for m in messages if m["type"] == "http.response.body"]
    return headers, bodies


@pytest.fixture()
def gzip_as_before_046(monkeypatch):
    """GZipMiddleware as Starlette behaved before 0.46: no content type left alone, so an
    event stream sits in the compressor. The server keeps whatever version pip installed
    first (fastapi>=0.100 allows starlette 0.27)."""
    from starlette.middleware import gzip as sgz

    if "exclude_content_types" in inspect.signature(sgz.GZipMiddleware.__init__).parameters:
        def factory(app, minimum_size=500, **kw):
            return sgz.GZipMiddleware(app, minimum_size=minimum_size, exclude_content_types=())
    else:
        monkeypatch.setattr(sgz, "DEFAULT_EXCLUDED_CONTENT_TYPES", (), raising=False)
        factory = sgz.GZipMiddleware
    monkeypatch.setattr(core, "GZipMiddleware", factory)
    return factory


def test_the_stand_in_really_compresses_an_event_stream(gzip_as_before_046):
    headers, _ = _drive(gzip_as_before_046(_stream_app(), minimum_size=1024), "/events")
    assert headers.get("content-encoding") == "gzip", "the stand-in would prove nothing"


@pytest.mark.parametrize("starlette", ["installed", "before 0.46"])
def test_an_event_stream_leaves_event_by_event(starlette, request):
    if starlette != "installed":
        request.getfixturevalue("gzip_as_before_046")
    headers, bodies = _drive(core.CompressionMiddleware(_stream_app()), "/events")
    assert "content-encoding" not in headers, "no compression, and the inner mark taken off"
    assert [b for b in bodies if b] == [f"event: token\ndata: {i}\n\n".encode() for i in range(5)]


@pytest.mark.parametrize("starlette", ["installed", "before 0.46"])
def test_an_export_stream_and_a_json_answer_are_still_compressed(starlette, request):
    if starlette != "installed":
        request.getfixturevalue("gzip_as_before_046")
    app = core.CompressionMiddleware(_stream_app())
    headers, bodies = _drive(app, "/csv")
    assert headers.get("content-encoding") == "gzip"
    assert gzip.decompress(b"".join(bodies)).decode().count("\n") == 200
    headers, bodies = _drive(app, "/big")
    assert headers.get("content-encoding") == "gzip"
    assert len(gzip.decompress(b"".join(bodies))) > 5000


def _gzip_xfl(app, path: str) -> int:
    """The XFL byte of the gzip header the app sends: 2 at level 9, 4 at level 1, 0 between
    (RFC 1952; zlib and Python's gzip module both write it so)."""
    headers, bodies = _drive(app, path)
    assert headers.get("content-encoding") == "gzip", headers
    stream = b"".join(bodies)
    assert stream[:2] == b"\x1f\x8b", "not a gzip stream"
    return stream[8]


def test_the_api_compresses_at_nginx_s_level_not_starlette_s_nine():
    """WP-15 review: Starlette up to 1.0 compresses on the API's only event loop. At its
    default level 9, a 26.8 MB answer held every other request 1.36 s; at 5, 0.64 s, for an
    output 1.4% larger. The level is nginx's own gzip_comp_level."""
    assert core.GZIP_COMPRESS_LEVEL == 5
    nginx = re.search(r"nginx_http_line gzip_comp_level (\d+)", _step7())
    assert nginx and int(nginx.group(1)) == core.GZIP_COMPRESS_LEVEL, "the API and nginx disagree"
    from starlette.middleware.gzip import GZipMiddleware

    # The probe tells the levels apart, so a level 9 would be caught.
    assert _gzip_xfl(GZipMiddleware(_stream_app(), minimum_size=1024, compresslevel=9), "/big") == 2
    assert _gzip_xfl(core.CompressionMiddleware(_stream_app()), "/big") == 0
    assert _gzip_xfl(core.CompressionMiddleware(_stream_app(), compresslevel=9), "/big") == 2, \
        "the level is passed on to GZipMiddleware"
    # The real app, its whole stack: the level reaches the answer.
    assert _gzip_xfl(main.app, BIG_ROUTE) == 0


# ── the four headers ─────────────────────────────────────────────────────────────────

def _assert_four_headers_once(r):
    for name, value in core.SECURITY_HEADERS:
        assert r.headers.get_list(name) == [value], (name, r.status_code, r.headers.get_list(name))


def test_the_four_headers_and_their_values():
    assert dict(core.SECURITY_HEADERS) == {
        "Strict-Transport-Security": "max-age=31536000",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "SAMEORIGIN",
        "Referrer-Policy": "strict-origin-when-cross-origin",
    }


def test_every_answer_carries_the_four_headers_once():
    c = _client()
    ok = c.get(BIG_ROUTE)
    assert ok.status_code == 200
    _assert_four_headers_once(ok)
    missing = c.get("/no-such-route")
    assert missing.status_code == 404
    _assert_four_headers_once(missing)
    refused = c.post("/admin/embed-pending")                  # no key
    assert refused.status_code == 401
    _assert_four_headers_once(refused)
    preflight = c.options(BIG_ROUTE, headers={"Origin": "https://literev.im",
                                              "Access-Control-Request-Method": "GET"})
    assert preflight.status_code == 400
    _assert_four_headers_once(preflight)
    with _a_route_that_raises() as path:
        crashed = TestClient(main.app, raise_server_exceptions=False).get(path)
    assert crashed.status_code == 500
    assert crashed.text == "Internal Server Error"
    _assert_four_headers_once(crashed)


@contextmanager
def _a_route_that_raises():
    """A route of the real app, with its whole middleware stack, that raises: removed after."""
    path = "/__wp15-a-route-that-raises"

    def boom():
        raise RuntimeError("an unhandled error")

    main.app.add_api_route(path, boom, methods=["GET"])
    added = main.app.router.routes[-1]
    try:
        yield path
    finally:
        main.app.router.routes.remove(added)


def test_the_500_still_reaches_the_server_s_log():
    """The headers layer sends the 500 and raises again: ServerErrorMiddleware passes the
    exception on to the server, which logs it (TestClient raises it by default)."""
    with _a_route_that_raises() as path:
        with pytest.raises(RuntimeError, match="an unhandled error"):
            TestClient(main.app).get(path)


def test_a_500_of_the_limiter_itself_carries_them_too(monkeypatch):
    def broken(ip):
        raise RuntimeError("the limiter broke")

    monkeypatch.setattr(core.general_limiter, "is_allowed", broken)
    r = TestClient(main.app, raise_server_exceptions=False).get(BIG_ROUTE)
    assert r.status_code == 500
    _assert_four_headers_once(r)


def test_a_stream_that_breaks_after_its_start_is_not_answered_twice():
    """The headers left with the first message: a failure in the middle of the body is the
    server's to log, and no second `http.response.start` is sent."""
    a = FastAPI()

    @a.get("/breaks")
    def breaks():
        def chunks():
            yield "first line\n"
            raise RuntimeError("broke in the middle")
        return StreamingResponse(chunks(), media_type="text/plain")

    messages: list[dict] = []

    async def receive():
        await asyncio.Event().wait()

    async def send(message):
        messages.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
             "scheme": "http", "path": "/breaks", "raw_path": b"/breaks", "query_string": b"",
             "root_path": "", "headers": [], "server": ("test", 80), "client": ("test", 1)}
    with pytest.raises(RuntimeError, match="broke in the middle"):
        asyncio.run(core.SecurityHeadersMiddleware(a)(scope, receive, send))
    starts = [m for m in messages if m["type"] == "http.response.start"]
    assert len(starts) == 1 and starts[0]["status"] == 200
    assert (b"x-content-type-options", b"nosniff") in [tuple(h) for h in starts[0]["headers"]]


def test_a_429_of_the_limiter_carries_them_too(monkeypatch):
    monkeypatch.setattr(core.general_limiter, "is_allowed", lambda ip: False)
    r = _client().get(BIG_ROUTE)
    assert r.status_code == 429
    _assert_four_headers_once(r)


def test_an_answer_that_sets_one_itself_keeps_its_own():
    a = FastAPI()

    @a.get("/framed")
    def framed():
        return JSONResponse({"ok": True}, headers={"X-Frame-Options": "DENY"})

    a.add_middleware(core.SecurityHeadersMiddleware)
    r = TestClient(a).get("/framed")
    assert r.headers.get_list("X-Frame-Options") == ["DENY"]
    assert r.headers.get_list("X-Content-Type-Options") == ["nosniff"]


# ── CORS ─────────────────────────────────────────────────────────────────────────────

def _preflight(client, origin: str):
    return client.options(BIG_ROUTE, headers={"Origin": origin, "Access-Control-Request-Method": "GET"})


@pytest.mark.parametrize("origin", ["https://literev.im", "http://literev.im",
                                    "http://localhost:3000", "http://127.0.0.1:8333",
                                    "http://localhost"])
def test_a_preflight_from_a_removed_origin_is_refused(origin):
    if core.CORS_DEV_ORIGINS and "literev.im" not in origin:
        pytest.skip("CORS_DEV_ORIGINS is set in this environment")
    r = _preflight(_client(), origin)
    assert r.status_code == 400
    assert "access-control-allow-origin" not in r.headers


def test_a_preflight_from_the_site_is_allowed():
    origin = core.ALLOWED_ORIGINS[0]
    r = _preflight(_client(), origin)
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == origin


def test_without_settings_the_list_is_the_production_site_alone():
    if os.getenv("FRONTEND_URL") or core.CORS_DEV_ORIGINS:
        pytest.skip("FRONTEND_URL or CORS_DEV_ORIGINS is set in this environment")
    assert core.ALLOWED_ORIGINS == ["https://literev-scenario.com"]
    assert core.ALLOWED_ORIGIN_REGEX is None


@pytest.mark.parametrize("frontend_url,expected", [
    (None, ["https://literev-scenario.com"]),
    ("", ["https://literev-scenario.com"]),
    (" , ", ["https://literev-scenario.com"]),
    ("https://literev-scenario.com/", ["https://literev-scenario.com"]),
    ("https://a.example, https://b.example/,https://a.example",
     ["https://a.example", "https://b.example"]),
])
def test_frontend_url_is_read_as_a_list_of_origins(frontend_url, expected):
    assert core.cors_origins(frontend_url, False) == (expected, None)


def test_the_local_origins_need_the_development_flag():
    origins, regex = core.cors_origins(None, True)
    assert regex is not None
    a = FastAPI()

    @a.get(BIG_ROUTE)
    def route():
        return {"ok": True}

    a.add_middleware(CORSMiddleware, allow_origins=origins, allow_origin_regex=regex,
                     allow_methods=["*"], allow_headers=["*"])
    c = TestClient(a)
    for allowed in ("http://localhost:5173", "http://127.0.0.1:4173", "http://localhost"):
        assert _preflight(c, allowed).status_code == 200, allowed
    for refused in ("http://localhost.evil.example", "https://localhost:5173",
                    "http://127.0.0.1.evil.example:80", "https://literev.im"):
        assert _preflight(c, refused).status_code == 400, refused
    assert core.cors_origins(None, False)[1] is None


# ── deploy.sh: the nginx step ────────────────────────────────────────────────────────

def _deploy_text() -> str:
    return DEPLOY.read_text(encoding="utf-8")


def _step7() -> str:
    text = _deploy_text()
    return text[text.index("# ── 7."):text.index("# ── 8.")]


def test_nginx_sends_the_api_s_four_headers_and_never_doubles_them():
    """Each header goes through a `map` on the API's own header: empty when the API set it,
    and an empty add_header is not sent. A literal value would send it twice on /api."""
    step = _step7()
    maps = {var: (upstream, value) for upstream, var, value in
            re.findall(r'map \$upstream_http_([a-z_]+) \$(literev_[a-z_]+) \{ "" "([^"]+)"; default ""; \}',
                       step)}
    adds = re.findall(r"add_header ([A-Za-z-]+) (\S+) always;", step)
    assert adds, "no add_header in the nginx step"
    sent = {}
    for name, value in adds:
        assert value.startswith("$literev_"), f"{name} is written as a literal: doubled on /api"
        upstream, mapped = maps[value[1:]]
        assert upstream == name.lower().replace("-", "_"), (name, upstream)
        sent[name] = mapped
    for name, value in core.SECURITY_HEADERS:
        assert sent.get(name) == value, (name, sent.get(name), value)
    assert sent.get("Content-Security-Policy") == "frame-ancestors 'self'"


def test_nginx_compresses_the_four_kinds_and_hides_its_version():
    step = _step7()
    types = re.search(r"nginx_http_line gzip_types (.+)", step).group(1).split()
    for t in ("application/javascript", "text/css", "application/json", "image/svg+xml"):
        assert t in types, t
    assert "text/event-stream" not in types, "the assistant's stream must not wait in nginx"
    for line in ("nginx_http_line server_tokens off", "nginx_http_line gzip on",
                 "nginx_http_line gzip_vary on"):
        assert line in step, line
    # The upload limit stays in the same step (tests/test_the_upload_limit_is_the_app_s.py).
    assert 'install_nginx_files "taille d\'un envoi' in step


_NGINX_STUB = """#!/bin/bash
echo "nginx $*" >> "$CALLS"
if [ "$1" = "-t" ] && [ -n "${NGINX_STUB_FAIL:-}" ]; then
  echo "nginx: [emerg] stand-in refusal in $ETC/conf.d/literev-headers.conf:1" >&2
  exit 1
fi
# Refuses a site that includes the snippet: the site edit alone is refused.
if [ "$1" = "-t" ] && [ -n "${NGINX_STUB_FAIL_SITE:-}" ] \\
    && grep -qs literev-headers.conf "$ETC"/sites-enabled/*; then
  echo "nginx: [emerg] stand-in refusal in $ETC/sites-enabled/literev:1" >&2
  exit 1
fi
exit 0
"""
_SYSTEMCTL_STUB = """#!/bin/bash
echo "systemctl $*" >> "$CALLS"
"""


@pytest.fixture()
def nginx_step(tmp_path):
    """deploy.sh's step 7, run by bash against a sandbox /etc/nginx and a stand-in nginx."""
    if not shutil.which("bash"):
        pytest.skip("bash is not available")
    etc = tmp_path / "etc" / "nginx"
    (etc / "conf.d").mkdir(parents=True)
    (etc / "snippets").mkdir()
    (etc / "sites-enabled").mkdir()
    (etc / "sites-available").mkdir()
    (etc / "nginx.conf").write_text("http {\n\tgzip on;\n\t# gzip_vary on;\n"
                                    "\tinclude conf.d/*.conf;\n}\n", encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("nginx", _NGINX_STUB), ("systemctl", _SYSTEMCTL_STUB)):
        (bindir / name).write_text(body, encoding="utf-8")
        (bindir / name).chmod(0o755)
    script = tmp_path / "step7.sh"
    # REPO_DIR and VENV_PY come from the top of deploy.sh: the step runs the site tool.
    script.write_text(f"set -euo pipefail\nREPO_DIR={ROOT}\nVENV_PY={sys.executable}\n"
                      "NGINX_ROOT=/var/www/literev-frontend\n"
                      + _step7().replace("/etc/nginx", str(etc)), encoding="utf-8")
    calls = tmp_path / "calls.log"

    def run(fail: bool = False, fail_site: bool = False) -> tuple[subprocess.CompletedProcess, list[str]]:
        calls.write_text("", encoding="utf-8")
        env = {"PATH": f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}", "CALLS": str(calls),
               "ETC": str(etc), "HOME": str(tmp_path)}
        if fail:
            env["NGINX_STUB_FAIL"] = "1"
        if fail_site:
            env["NGINX_STUB_FAIL_SITE"] = "1"
        done = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60)
        return done, calls.read_text(encoding="utf-8").splitlines()

    files = {"uploads": etc / "conf.d" / "literev-uploads.conf",
             "http": etc / "conf.d" / "literev-headers.conf",
             "snippet": etc / "snippets" / "literev-headers.conf"}
    return run, files, etc


def test_the_step_validates_before_it_reloads(nginx_step):
    run, files, _ = nginx_step
    done, calls = run()
    assert done.returncode == 0, done.stderr
    assert all(f.exists() for f in files.values())
    assert files["uploads"].read_text(encoding="utf-8") == "client_max_body_size 32m;\n"
    assert calls.count("systemctl reload nginx") == 2, calls
    for i, call in enumerate(calls):
        if call == "systemctl reload nginx":
            assert calls[i - 1] == "nginx -t", calls
    assert "restart" not in " ".join(calls), "nginx is never restarted"


def test_a_directive_nginx_conf_already_sets_is_not_written_twice(nginx_step):
    """Ubuntu's nginx.conf says `gzip on;`: written again at the same level, nginx -t
    refuses the whole file. A commented line does not count."""
    run, files, _ = nginx_step
    run()
    http = files["http"].read_text(encoding="utf-8")
    assert not re.search(r"^gzip on;", http, flags=re.M)
    assert re.search(r"^# gzip : déjà posé par .*nginx\.conf", http, flags=re.M)
    assert re.search(r"^gzip_vary on;", http, flags=re.M), "commented in nginx.conf: ours applies"
    assert re.search(r"^server_tokens off;", http, flags=re.M)
    assert "include " + str(files["snippet"]) + ";" in http


def test_nothing_changed_means_nothing_reloaded(nginx_step):
    """Every deploy runs the step: the second run finds its files in place, reads its own
    conf.d file as its own (not as nginx.conf setting the directives), and reloads nothing."""
    run, files, _ = nginx_step
    run()
    before = {k: f.read_text(encoding="utf-8") for k, f in files.items()}
    done, calls = run()
    assert done.returncode == 0, done.stderr
    assert calls == [], calls
    assert done.stdout.count("déjà en place") == 2, done.stdout
    assert {k: f.read_text(encoding="utf-8") for k, f in files.items()} == before


def test_a_refused_file_is_put_back_and_nothing_is_reloaded(nginx_step):
    run, files, _ = nginx_step
    for f in files.values():
        f.write_text("# the version before\n", encoding="utf-8")
    done, calls = run(fail=True)
    assert done.returncode == 0, "the step never fails the deploy"
    assert "systemctl reload nginx" not in calls, calls
    for f in files.values():
        assert f.read_text(encoding="utf-8") == "# the version before\n", f
    assert "version précédente remise" in done.stdout
    assert "[emerg] stand-in refusal" in done.stdout, "the reason is said"


def test_a_refused_first_install_leaves_no_file(nginx_step):
    run, files, _ = nginx_step
    done, calls = run(fail=True)
    assert done.returncode == 0
    assert not any(f.exists() for f in files.values()), [f for f in files.values() if f.exists()]
    assert "systemctl reload nginx" not in calls


#: The production site's shape (docs/INFRASTRUCTURE.md): `/`, `/assets/` and the images set
#: their own Cache-Control, /api/ is proxied without one, and certbot's port-80 block.
_SITE = """server {
    server_name literev-scenario.com;
    root /var/www/literev-frontend;

    location /api/ {
        proxy_pass http://127.0.0.1:8000/;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }

    location /assets/ {
        expires 1y;
        add_header Cache-Control "public, max-age=31536000, immutable";
    }

    location ~* \\.(png|jpg|svg)$ {
        add_header Cache-Control "public"; # images
    }

    location / {
        try_files $uri $uri/ /index.html;
        add_header Cache-Control "no-cache, no-store, must-revalidate";
        add_header Pragma "no-cache";
        add_header Expires 0;
    }

    listen 443 ssl; # managed by Certbot
}
server {
    if ($host = literev-scenario.com) {
        return 301 https://$host$request_uri;
    } # managed by Certbot
    listen 80;
    return 404; # managed by Certbot
}
"""


def _install_site(etc: Path, text: str = _SITE) -> Path:
    """The site file in sites-available, linked from sites-enabled, as Ubuntu lays it out."""
    target = etc / "sites-available" / "literev"
    target.write_text(text, encoding="utf-8")
    (etc / "sites-enabled" / "literev").symlink_to("../sites-available/literev")
    return target


def _blocks_with_snippet(text: str, snippet: Path) -> list[str]:
    """The header of each block whose next line, or first directive, includes the snippet."""
    found = []
    for m in re.finditer(r"^ *((?:location|server)[^{\n]*)\{\n((?:(?! *(?:location|server)\b).*\n)*?) *\}",
                         text, flags=re.M):
        if f"include {snippet};" in m.group(2):
            found.append(m.group(1).strip())
    return found


def test_the_site_s_own_add_header_blocks_get_the_snippet(nginx_step):
    """WP-15 review: on production, `/` and the bundle left without the four headers, because
    their location blocks set Cache-Control and so inherit no add_header from http level.
    The deploy now includes the snippet in each of them, and in nothing else."""
    run, files, etc = nginx_step
    site = _install_site(etc)
    done, calls = run()
    assert done.returncode == 0, done.stderr
    text = site.read_text(encoding="utf-8")
    snippet = files["snippet"]
    assert _blocks_with_snippet(text, snippet) == [
        "location /assets/", "location ~* \\.(png|jpg|svg)$", "location /"], text
    assert text.count(f"include {snippet};") == 3, "not in /api/, not in the port-80 block"
    # Before the block's first add_header, at its indentation; nothing else moved.
    assert f"        include {snippet};\n        add_header Cache-Control \"no-cache" in text
    # Step d) adds the demo video's location to the server block that serves the site, once.
    demo = etc / "snippets" / "literev-demo.conf"
    assert text.count(f"    include {demo};\n    location /api/ {{") == 1
    assert "location ^~ /demo/ {" in demo.read_text(encoding="utf-8")
    assert text.replace(f"        include {snippet};\n", "").replace(f"    include {demo};\n", "") == _SITE
    assert (etc / "sites-enabled" / "literev").is_symlink(), "written through the link"
    assert "bloc sans les en-têtes" in done.stdout and "location /assets/" in done.stdout
    assert "OK - en-têtes dans les blocs du site" in done.stdout
    assert "NOTE" not in done.stdout
    # Validated before every reload, nginx never restarted.
    assert calls.count("systemctl reload nginx") == 4, calls
    for i, call in enumerate(calls):
        if call == "systemctl reload nginx":
            assert calls[i - 1] == "nginx -t", calls
    assert "restart" not in " ".join(calls)


def test_the_site_edit_is_made_once(nginx_step):
    run, files, etc = nginx_step
    site = _install_site(etc)
    run()
    after_first = site.read_text(encoding="utf-8")
    done, calls = run()
    assert done.returncode == 0, done.stderr
    assert calls == [], calls
    assert done.stdout.count("déjà en place") == 4, done.stdout
    assert "bloc sans les en-têtes" not in done.stdout
    assert site.read_text(encoding="utf-8") == after_first


def test_a_half_done_site_gets_the_missing_block_only(nginx_step):
    """The reviewer's case: the snippet included by hand in `/` but not in `/assets/`. The old
    check fell silent as soon as one block had it; each block is now counted."""
    run, files, etc = nginx_step
    snippet = files["snippet"]
    half = _SITE.replace('        try_files $uri $uri/ /index.html;\n',
                         f'        try_files $uri $uri/ /index.html;\n        include {snippet};\n')
    site = _install_site(etc, half)
    done, _ = run()
    assert done.returncode == 0, done.stderr
    pending = [line for line in done.stdout.splitlines() if "bloc sans les en-têtes" in line]
    assert len(pending) == 2 and not any(line.endswith(" location /") for line in pending), pending
    text = site.read_text(encoding="utf-8")
    assert text.count(f"include {snippet};") == 3
    assert _blocks_with_snippet(text, snippet) == [
        "location /assets/", "location ~* \\.(png|jpg|svg)$", "location /"]


def test_a_refused_site_edit_is_put_back_and_named(nginx_step):
    run, files, etc = nginx_step
    site = _install_site(etc)
    done, calls = run(fail_site=True)
    assert done.returncode == 0, "the step never fails the deploy"
    demo = f"    include {etc / 'snippets' / 'literev-demo.conf'};\n"
    # The headers' edit is put back byte for byte; the demo video's location (step d), which
    # the stand-in accepts, is the only line added.
    assert site.read_text(encoding="utf-8").replace(demo, "") == _SITE, "the site file is put back"
    assert (etc / "sites-enabled" / "literev").is_symlink()
    assert "en-têtes dans les blocs du site non écrit, ou refusé par nginx -t" in done.stdout
    assert "[emerg] stand-in refusal" in done.stdout
    # The snippets were validated and loaded, then the demo location; the headers' site edit
    # was not, and nothing reloaded it.
    assert calls.count("systemctl reload nginx") == 3, calls
    note = done.stdout[done.stdout.index("NOTE"):]
    for block in ("location /assets/", "location ~* \\.(png|jpg|svg)$", "location /"):
        assert block in note, (block, note)


def test_a_block_that_sends_one_of_the_headers_itself_is_left_alone(nginx_step):
    """The snippet would send that header twice: the block is named, for a person to settle."""
    run, files, etc = nginx_step
    own = _SITE.replace('add_header Cache-Control "public"; # images',
                        'add_header Cache-Control "public"; # images\n'
                        '        add_header X-Frame-Options DENY;')
    site = _install_site(etc, own)
    done, _ = run()
    text = site.read_text(encoding="utf-8")
    assert _blocks_with_snippet(text, files["snippet"]) == ["location /assets/", "location /"]
    note = done.stdout[done.stdout.index("NOTE"):]
    assert "location ~* \\.(png|jpg|svg)$ : envoie déjà x-frame-options lui-même" in note, note


def test_without_the_snippet_the_site_is_not_touched(nginx_step):
    """A refused first install leaves no snippet: an include of it would break nginx -t."""
    run, files, etc = nginx_step
    site = _install_site(etc)
    done, calls = run(fail=True)
    assert done.returncode == 0
    assert site.read_text(encoding="utf-8") == _SITE
    assert "absent : les blocs du site" in done.stdout
    assert "systemctl reload nginx" not in calls


# ── scripts/nginx_site_headers.py ────────────────────────────────────────────────────

def _tool():
    import importlib.util

    spec = importlib.util.spec_from_file_location("nginx_site_headers", SITE_TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def site_tool(tmp_path):
    """The tool, a snippet like deploy.sh's, and an `add` that runs it as deploy.sh does."""
    conf = tmp_path / "nginx"
    (conf / "snippets").mkdir(parents=True)
    snippet = conf / "snippets" / "literev-headers.conf"
    snippet.write_text("".join(f"add_header {name} $v always;\n" for name, _ in core.SECURITY_HEADERS)
                       + "add_header Content-Security-Policy $csp always;\n", encoding="utf-8")
    mod = _tool()
    site = mod.Site(str(snippet), str(conf))
    return mod, site, conf, snippet


def test_the_tool_reads_the_file_as_nginx_does(site_tool):
    """Braces and semicolons inside quotes, `${var}` and comments are not structure."""
    mod, site, _, snippet = site_tool
    text = ("server {\n"
            "    # a comment with { braces } and ; semicolons\n"
            "    location = /x { add_header X-Note \"a;b{c}\"; return 200 '}'; }\n"
            "    location /y {\n"
            "        set $v \"${host}x\";\n"
            "        set $w ${host}y;\n"
            "        add_header Cache-Control no-cache;\n"
            "    }\n"
            "    location /z { return 204; }\n"
            "}\n")
    out = mod.add_snippet(text, site)
    assert out == text.replace("{ add_header X-Note", f"{{ include {snippet}; add_header X-Note").replace(
        "        add_header Cache-Control", f"        include {snippet};\n        add_header Cache-Control")
    assert mod.add_snippet(out, site) == out, "a second pass adds nothing"
    assert mod.blocks_without_snippet(out, site) == []


def test_the_tool_keeps_crlf_and_follows_server_nested_and_included_blocks(site_tool):
    mod, site, conf, snippet = site_tool
    (conf / "snippets" / "cache.conf").write_text('add_header Cache-Control "public";\n', encoding="utf-8")
    text = ("server {\r\n"
            "    add_header X-Served-By literev;\r\n"
            "    location /a {\r\n"
            "        include snippets/cache.conf;\r\n"
            "        location /a/b { add_header Pragma no-cache; }\r\n"
            "        location /a/c { return 204; }\r\n"
            "        if ($arg_x) { add_header X-Arg yes; }\r\n"
            "    }\r\n"
            "}\r\n")
    labels = [b.label for b in mod.blocks_without_snippet(text, site)]
    assert labels == ["server", "location /a", "location /a/b", "if ($arg_x)"], labels
    out = mod.add_snippet(text, site)
    assert f"    include {snippet};\r\n    add_header X-Served-By" in out
    assert f"        include {snippet};\r\n        include snippets/cache.conf;" in out
    assert "location /a/c { return 204; }" in out
    assert "\n" not in out.replace("\r\n", ""), "every line still ends with CRLF"
    assert mod.blocks_without_snippet(out, site) == []


def test_a_relative_or_globbed_include_of_the_snippet_counts(site_tool):
    mod, site, _, _ = site_tool
    for arg in ("snippets/literev-headers.conf", "snippets/*.conf"):
        text = f"server {{ location / {{ include {arg}; add_header Pragma no-cache; }} }}\n"
        assert mod.blocks_without_snippet(text, site) == [], arg


def test_an_unreadable_file_is_left_alone(site_tool, tmp_path):
    _, _, conf, snippet = site_tool
    broken = tmp_path / "broken"
    broken.write_text('server { location / { add_header Pragma "no-cache; }\n', encoding="utf-8")
    base = [sys.executable, "-I", str(SITE_TOOL)]
    opts = ["--conf-dir", str(conf), "--snippet", str(snippet)]
    added = subprocess.run(base + ["add"] + opts + [str(broken)], capture_output=True, timeout=60)
    assert added.returncode == 1 and added.stdout == b"", added
    missing = subprocess.run(base + ["missing"] + opts + [str(broken)], capture_output=True, timeout=60)
    assert missing.returncode == 0
    assert "illisible" in missing.stdout.decode("utf-8")
    for unbalanced in ("server { location / { }\n", "server { } }\n", "add_header X y\n"):
        broken.write_text(unbalanced, encoding="utf-8")
        added = subprocess.run(base + ["add"] + opts + [str(broken)], capture_output=True, timeout=60)
        assert added.returncode == 1 and added.stdout == b"", unbalanced


def test_the_tool_uses_the_standard_library_only():
    """It runs on the server before the API's dependencies matter, possibly on the system
    Python: nothing outside the standard library."""
    imported = set(re.findall(r"^(?:from|import) (\w+)", SITE_TOOL.read_text(encoding="utf-8"), flags=re.M))
    assert imported <= {"__future__", "argparse", "fnmatch", "glob", "os", "sys", "typing"}, imported


# ── the proxy the API trusts: read on every deploy (WP-15 review) ────────────────────
# client_ip reads the visitor's address in the last place of X-Forwarded-For. The plan
# asked to confirm on the server that nginx puts it there and that uvicorn listens on the
# loopback only; the change described them without reading them. The deploy now reads both,
# and uvicorn's options, on every deploy, and writes what it saw in its (public) log.

_NGINX_CONF = """user www-data;
events { worker_connections 768; }
http {
    include mime.types;
    gzip on;
    include conf.d/*.conf;
    include sites-enabled/*;
}
"""


def _nginx_tree(tmp_path: Path, site: str, extra: dict | None = None) -> Path:
    """An /etc/nginx laid out as Ubuntu's: nginx.conf, mime.types, the site linked."""
    etc = tmp_path / "etc" / "nginx"
    for d in ("conf.d", "sites-available", "sites-enabled"):
        (etc / d).mkdir(parents=True, exist_ok=True)
    (etc / "nginx.conf").write_text(_NGINX_CONF, encoding="utf-8")
    (etc / "mime.types").write_text("types { text/html html; application/json json; }\n", encoding="utf-8")
    for name, text in (extra or {}).items():
        (etc / name).write_text(text, encoding="utf-8")
    _install_site(etc, site)
    return etc


def _proxy_lines(etc: Path, port: int = 8000) -> list[str]:
    done = subprocess.run([sys.executable, "-I", str(SITE_TOOL), "proxy", "--conf-dir", str(etc),
                           "--port", str(port), str(etc / "nginx.conf")],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def test_the_tool_reads_the_production_site_s_proxy(tmp_path):
    etc = _nginx_tree(tmp_path, _SITE)
    site = etc / "sites-enabled" / "literev"
    assert _proxy_lines(etc) == [
        f"OK - {site}:6 location /api/ : proxy_pass http://127.0.0.1:8000/ ; "
        f"X-Forwarded-For $proxy_add_x_forwarded_for ({site}:7) ; X-Forwarded-Proto non posé"]


_PROXY_PARAMS = ("proxy_set_header Host $http_host;\n"
                 "proxy_set_header X-Real-IP $remote_addr;\n"
                 "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
                 "proxy_set_header X-Forwarded-Proto $scheme;\n")


def test_the_tool_follows_ubuntu_s_proxy_params_and_an_upstream(tmp_path):
    """`include proxy_params;` is how Ubuntu's sites usually set the header: a grep on
    sites-enabled would not see it."""
    site_text = ("upstream literev_api { server 127.0.0.1:8000 max_fails=3; }\n"
                 "server {\n    location /api/ {\n        include proxy_params;\n"
                 "        proxy_pass http://literev_api/;\n    }\n"
                 "    location /other/ { proxy_pass http://127.0.0.1:9000/; }\n}\n")
    etc = _nginx_tree(tmp_path, site_text, {"proxy_params": _PROXY_PARAMS})
    lines = _proxy_lines(etc)
    params = etc / "proxy_params"
    assert lines == [
        f"OK - {etc / 'sites-enabled' / 'literev'}:5 location /api/ : proxy_pass http://literev_api/ ; "
        f"X-Forwarded-For $proxy_add_x_forwarded_for ({params}:3) ; "
        f"X-Forwarded-Proto $scheme ({params}:4)"], lines


def test_a_location_that_sets_one_proxy_header_inherits_none(tmp_path):
    """nginx's rule, the same as add_header's: the server's X-Forwarded-For does not reach a
    location that sets a proxy_set_header of its own. Without it, nginx relays the client's
    own X-Forwarded-For untouched."""
    site_text = ("server {\n    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
                 "    location /api/ {\n        proxy_set_header Host $host;\n"
                 "        proxy_pass http://127.0.0.1:8000/;\n    }\n"
                 "    location /api2/ {\n        proxy_pass http://localhost:8000/;\n    }\n}\n")
    etc = _nginx_tree(tmp_path, site_text)
    lines = _proxy_lines(etc)
    assert len(lines) == 2, lines
    assert lines[0].startswith("ATTENTION - ") and "location /api/ " in lines[0], lines
    assert "X-Forwarded-For non posé : nginx relaie celui du client tel quel" in lines[0]
    assert lines[1].startswith("OK - ") and "location /api2/ " in lines[1], lines
    assert f"({etc / 'sites-enabled' / 'literev'}:2)" in lines[1], "inherited from the server"


@pytest.mark.parametrize("directive,verdict", [
    ("proxy_set_header X-Forwarded-For $remote_addr;", "OK - "),
    ("proxy_set_header X-Forwarded-For $http_x_forwarded_for;", "ATTENTION - "),
    ("proxy_set_header x-forwarded-for $proxy_add_x_forwarded_for;\n"
     "        proxy_set_header X-Forwarded-For $remote_addr;", "ATTENTION - "),
    ("", "ATTENTION - "),
])
def test_what_x_forwarded_for_must_say(tmp_path, directive, verdict):
    site_text = f"server {{\n    location /api/ {{\n        {directive}\n        proxy_pass http://127.0.0.1:8000;\n    }}\n}}\n"
    etc = _nginx_tree(tmp_path, site_text)
    lines = _proxy_lines(etc)
    assert len(lines) == 1 and lines[0].startswith(verdict), lines


def test_nothing_found_or_unreadable_is_said_and_no_user_part_is_printed(tmp_path):
    site_text = ("server {\n    location / { include missing.conf; include loop.conf; }\n"
                 "    location /api/ { proxy_pass http://u:hunter2@127.0.0.1:8000/;"
                 " proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for; }\n}\n")
    etc = _nginx_tree(tmp_path, site_text, {"loop.conf": "include loop.conf;\n"})
    lines = _proxy_lines(etc)
    assert "hunter2" not in "\n".join(lines)
    assert lines[0].startswith("OK - ") and "proxy_pass http://127.0.0.1:8000/ ;" in lines[0], lines
    assert f"NOTE - {etc / 'missing.conf'} : fichier inclus illisible, non lu" in lines
    assert any("inclusions au-delà de 5 niveaux, non suivies" in line for line in lines), "a loop ends"
    assert _proxy_lines(etc, port=8001) == [
        "NOTE - aucun proxy_pass vers le port 8001 : X-Forwarded-For non vérifié"] + lines[1:]
    broken = subprocess.run([sys.executable, "-I", str(SITE_TOOL), "proxy", str(tmp_path / "none.conf")],
                            capture_output=True, text=True, timeout=60)
    assert broken.returncode == 1 and broken.stdout.startswith("NOTE - "), broken


def _proxy_report_text() -> str:
    text = _deploy_text()
    start, end = text.index("# >>> proxy_report"), text.index("# <<< proxy_report")
    return text[start:end]


def test_the_deploy_reads_the_proxy_after_the_health_check():
    text = _deploy_text()
    call = text.index("\nproxy_report || true\n")
    assert text.index('echo "  Health  : $HEALTH"') < call < text.index("DEPLOY OK"), \
        "read once the API answers, and never able to fail the deploy"
    report = _proxy_report_text()
    for forbidden in ("systemctl restart", "systemctl reload", "daemon-reload", "sed -i", " > /etc",
                      "-p Environment", "EnvironmentFile"):
        assert forbidden not in report, forbidden


_PROXY_SYSTEMCTL_STUB = """#!/bin/bash
case "$*" in
  *"-p ExecStart"*) echo "$STUB_EXECSTART" ;;
  *"-p MainPID"*) echo "$STUB_MAINPID" ;;
  *) echo "systemctl $*" >> "$CALLS" ;;
esac
"""
_SS_STUB = """#!/bin/bash
echo "ss $*" >> "$CALLS"
[ -n "${STUB_SS:-}" ] || exit 1
printf '%s\\n' "$STUB_SS"
"""
_EXECSTART = ("{ path=/opt/literev-api/.venv/bin/uvicorn ; argv[]=/opt/literev-api/.venv/bin/uvicorn "
              "main:app --host 127.0.0.1 --port 8000 --ssl-keyfile-password hunter2 ; "
              "ignore_errors=no ; start_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }")


@pytest.fixture()
def proxy_report(tmp_path):
    """deploy.sh's proxy_report, run by bash against a sandbox /etc/nginx, stand-in systemctl
    and ss, and a real process whose environment plays the API's."""
    if not shutil.which("bash") or not Path("/proc/self/environ").exists():
        pytest.skip("bash and /proc are needed")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("systemctl", _PROXY_SYSTEMCTL_STUB), ("ss", _SS_STUB)):
        (bindir / name).write_text(body, encoding="utf-8")
        (bindir / name).chmod(0o755)
    calls = tmp_path / "calls.log"
    procs: list[subprocess.Popen] = []

    def run(site: str = _SITE, ss: str = "LISTEN 0 2048 127.0.0.1:8000 0.0.0.0:*",
            execstart: str = _EXECSTART, api_env: dict | None = None) -> str:
        etc = _nginx_tree(tmp_path / f"t{len(procs)}", site)
        api = subprocess.Popen([shutil.which("sleep") or "sleep", "60"], env={"OPENAI_API_KEY": "sk-hunter2", **(api_env or {})})
        procs.append(api)
        script = tmp_path / "proxy.sh"
        script.write_text(f"set -euo pipefail\nVENV_PY={sys.executable}\nNGINX_SITE_TOOL={SITE_TOOL}\n"
                          + _proxy_report_text().replace("/etc/nginx", str(etc))
                          + "proxy_report || true\necho END\n", encoding="utf-8")
        calls.write_text("", encoding="utf-8")
        env = {"PATH": f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}", "CALLS": str(calls),
               "HOME": str(tmp_path), "STUB_SS": ss, "STUB_EXECSTART": execstart,
               "STUB_MAINPID": str(api.pid)}
        done = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0 and done.stdout.endswith("END\n"), (done.stdout, done.stderr)
        assert "hunter2" not in done.stdout + done.stderr, "a value of the unit or its environment"
        assert "systemctl" not in calls.read_text(encoding="utf-8"), "nothing but `systemctl show`"
        return done.stdout

    yield run
    for p in procs:
        p.kill()
        p.wait()


def test_the_proxy_report_on_a_server_as_it_should_be(proxy_report):
    out = proxy_report()
    assert "    nginx : OK - " in out and "X-Forwarded-For $proxy_add_x_forwarded_for" in out, out
    assert "    uvicorn : OK - écoute sur 127.0.0.1:8000 seulement : nginx seul l'atteint" in out, out
    assert "    uvicorn : options de l'unité : --host 127.0.0.1" in out, out
    assert "FORWARDED_ALLOW_IPS absent : il ne croit X-Forwarded-* que de la boucle locale" in out, out
    assert "ATTENTION" not in out and "NOTE" not in out, out


def test_the_proxy_report_names_each_fault(proxy_report):
    no_xff = _SITE.replace("        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n", "")
    out = proxy_report(site=no_xff, ss="LISTEN 0 2048 0.0.0.0:8000 0.0.0.0:*\nLISTEN 0 2048 [::1]:8000 [::]:*",
                       api_env={"FORWARDED_ALLOW_IPS": "*"})
    assert "    nginx : ATTENTION - " in out and "X-Forwarded-For non posé" in out, out
    assert "    uvicorn : ATTENTION - écoute sur 0.0.0.0:8000 : joignable sans nginx" in out, out
    assert "    uvicorn : NOTE - FORWARDED_ALLOW_IPS de l'environnement du service ne vaut pas 127.0.0.1" in out, out
    assert "/etc/literev-api.env" in out, "it names the file that most likely overrides the drop-in"
    assert "*" not in out.split("ne vaut pas 127.0.0.1")[1], "its value is never printed"


def test_the_proxy_report_says_what_it_could_not_read(proxy_report):
    out = proxy_report(ss="", execstart="")
    assert "uvicorn : NOTE - rien en écoute sur le port 8000 d'après ss : adresse d'écoute non lue" in out
    assert "options de l'unité : ni --host ni --forwarded-allow-ips" in out, out
    out = proxy_report(execstart=_EXECSTART.replace("--port 8000", "--port 8000 --forwarded-allow-ips=127.0.0.1"),
                       api_env={"FORWARDED_ALLOW_IPS": "*"})
    assert "options de l'unité : --host 127.0.0.1 --forwarded-allow-ips=127.0.0.1" in out, out
    assert "FORWARDED_ALLOW_IPS" not in out, "the flag bounds it: nothing more to say"


@pytest.mark.parametrize("value,verdict", [
    ("127.0.0.1", "    uvicorn : OK - FORWARDED_ALLOW_IPS=127.0.0.1 : il ne croit X-Forwarded-* que de nginx"),
    ("127.0.0.10", "    uvicorn : NOTE - FORWARDED_ALLOW_IPS de l'environnement du service ne vaut pas 127.0.0.1"),
    ("127.0.0.1,10.9.8.7", "    uvicorn : NOTE - FORWARDED_ALLOW_IPS de l'environnement du service ne vaut pas 127.0.0.1"),
])
def test_the_proxy_report_reads_the_drop_in_s_value_without_printing_it(proxy_report, value, verdict):
    """Once the deploy's drop-in is in force the variable is present: the report says OK when
    it is exactly 127.0.0.1, and a NOTE otherwise (the environment file overrides a drop-in's
    Environment=), never the value it found."""
    out = proxy_report(api_env={"FORWARDED_ALLOW_IPS": value})
    assert verdict in out, out
    if verdict.startswith("    uvicorn : OK"):
        assert "ATTENTION" not in out and "NOTE" not in out, out
    else:
        assert "10.9.8.7" not in out and "127.0.0.10" not in out, "its value is never printed"


# ── the proxy the API trusts: set on every deploy (WP-15 review) ─────────────────────
# The plan asked for `--forwarded-allow-ips 127.0.0.1` in the unit; the change left it to a
# manual edit. uvicorn reads the same setting from FORWARDED_ALLOW_IPS when the flag is
# absent, so the deploy writes a drop-in that sets it, without reading or printing the unit.

def _unit_step_text() -> str:
    text = _deploy_text()
    start, end = text.index("# >>> api_unit_forwarded"), text.index("# <<< api_unit_forwarded")
    return text[start:end]


def _dropin_text() -> str:
    m = re.search(r"API_UNIT_DROPIN_TEXT=\$\(cat <<'UNIT'\n(.*?)\nUNIT\n\)", _unit_step_text(), flags=re.S)
    assert m, "the drop-in's text is a quoted heredoc"
    return m.group(1)


def test_the_drop_in_pins_uvicorn_s_trust_to_nginx():
    lines = [line for line in _dropin_text().splitlines() if line and not line.startswith("#")]
    assert lines == ["[Service]", "Environment=FORWARDED_ALLOW_IPS=127.0.0.1"], lines
    assert re.search(r'^API_UNIT_DROPIN="/etc/systemd/system/literev-api\.service\.d/zz-[a-z-]+\.conf"$',
                     _unit_step_text(), flags=re.M), "a drop-in of the API's unit, read after the others"


def test_uvicorn_reads_the_variable_when_the_flag_is_absent(monkeypatch):
    uvicorn = pytest.importorskip("uvicorn")
    from uvicorn.main import main as uvicorn_cli
    option = next(p for p in uvicorn_cli.params if p.name == "forwarded_allow_ips")
    assert option.default is None, "without the flag, uvicorn falls back on the variable"
    # log_config=None: the server's logging (and api/core.py's redaction on its handlers) is
    # left as the other tests set it.
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "10.9.8.7")
    assert uvicorn.Config(app="main:app", log_config=None).forwarded_allow_ips == "10.9.8.7"
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "127.0.0.1")
    assert uvicorn.Config(app="main:app", log_config=None).forwarded_allow_ips == "127.0.0.1"


def test_the_drop_in_is_set_before_the_restart_and_never_prints_the_unit():
    text = _deploy_text()
    step8 = text[text.index('echo "[8/8]'):]
    call = '\ninstall_api_unit_dropin "$API_UNIT_DROPIN" "$API_UNIT_DROPIN_TEXT" || true\n'
    assert call in step8, "called once, and never able to fail the deploy"
    assert step8.index("# >>> api_unit_forwarded") < step8.index(call) \
        < step8.index("\nsystemctl restart literev-api\n"), "the restart applies it"
    code = "\n".join(line for line in _unit_step_text().splitlines() if not line.lstrip().startswith("#"))
    for forbidden in ("systemctl show", "systemctl restart", "systemctl stop", "systemctl cat",
                      "/proc/", "EnvironmentFile", "sed -i", 'echo "$content', "echo \"$2"):
        assert forbidden not in code, forbidden


_UNIT_SYSTEMCTL_STUB = """#!/bin/bash
echo "systemctl $*" >> "$CALLS"
if [ "$1" = "daemon-reload" ] && [ -n "${RELOAD_FAILS:-}" ]; then exit 1; fi
exit 0
"""


@pytest.fixture()
def unit_step(tmp_path):
    """deploy.sh's drop-in step, run by bash against a sandbox /etc/systemd/system and a
    stand-in systemctl that logs its calls (and can refuse daemon-reload)."""
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash is not available")
    etc = tmp_path / "etc" / "systemd" / "system"
    etc.mkdir(parents=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "systemctl").write_text(_UNIT_SYSTEMCTL_STUB, encoding="utf-8")
    (bindir / "systemctl").chmod(0o755)
    # A PATH with the tools the step uses and no systemctl at all.
    bare = tmp_path / "bare"
    bare.mkdir()
    for tool in ("cat", "cp", "dirname", "mkdir", "mktemp", "mv", "rm"):
        found = shutil.which(tool)
        if not found:
            pytest.skip(f"{tool} is not available")
        (bare / tool).symlink_to(found)
    script = tmp_path / "unit.sh"
    script.write_text("set -euo pipefail\n" + _unit_step_text().replace("/etc/systemd/system", str(etc))
                      + "echo END\n", encoding="utf-8")
    calls = tmp_path / "calls.log"
    dropin = etc / "literev-api.service.d" / "zz-literev-forwarded.conf"

    def run(reload_fails: bool = False, no_systemctl: bool = False) -> tuple[str, list[str]]:
        calls.write_text("", encoding="utf-8")
        path = str(bare) if no_systemctl else f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}"
        env = {"PATH": path, "CALLS": str(calls), "HOME": str(tmp_path), "TMPDIR": str(tmp_path)}
        if reload_fails:
            env["RELOAD_FAILS"] = "1"
        done = subprocess.run([bash, str(script)], env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0 and done.stdout.endswith("END\n"), (done.stdout, done.stderr)
        assert not list(etc.rglob("*.new")), "no half-written file is left"
        assert not list(tmp_path.glob("tmp.*")), "the backup copy is removed"
        return done.stdout, calls.read_text(encoding="utf-8").splitlines()

    return run, dropin


def test_the_drop_in_is_written_once_and_reloaded_once(unit_step):
    run, dropin = unit_step
    out, calls = run()
    assert dropin.read_text(encoding="utf-8") == _dropin_text() + "\n"
    assert calls == ["systemctl daemon-reload"], calls
    assert "OK - unité : FORWARDED_ALLOW_IPS=127.0.0.1 posé" in out, out
    # Every deploy runs the step: the second finds it in place and reloads nothing.
    out, calls = run()
    assert calls == [], calls
    assert "OK - unité : FORWARDED_ALLOW_IPS=127.0.0.1 déjà en place" in out, out


def test_a_hand_edited_drop_in_is_put_back(unit_step):
    run, dropin = unit_step
    dropin.parent.mkdir(parents=True)
    dropin.write_text("[Service]\nEnvironment=FORWARDED_ALLOW_IPS=*\n", encoding="utf-8")
    out, calls = run()
    assert dropin.read_text(encoding="utf-8") == _dropin_text() + "\n"
    assert calls == ["systemctl daemon-reload"], calls


def test_a_refused_daemon_reload_puts_the_previous_drop_in_back(unit_step):
    run, dropin = unit_step
    dropin.parent.mkdir(parents=True)
    dropin.write_text("# the version before\n", encoding="utf-8")
    out, calls = run(reload_fails=True)
    assert dropin.read_text(encoding="utf-8") == "# the version before\n"
    assert calls == ["systemctl daemon-reload", "systemctl daemon-reload"], "reloaded on the file put back"
    assert "AVERTISSEMENT : unité : FORWARDED_ALLOW_IPS non posé" in out, out
    assert "extrait d'avant remis" in out, out


def test_a_refused_first_install_leaves_no_drop_in(unit_step):
    run, dropin = unit_step
    out, calls = run(reload_fails=True)
    assert not dropin.exists()
    assert "AVERTISSEMENT : unité : FORWARDED_ALLOW_IPS non posé" in out, out


def test_without_systemctl_nothing_is_written(unit_step):
    run, dropin = unit_step
    out, calls = run(no_systemctl=True)
    assert not dropin.exists() and calls == []
    assert "AVERTISSEMENT : unité : systemctl introuvable" in out, out


# ── the home page's weight ───────────────────────────────────────────────────────────

def _jpeg_size(data: bytes) -> tuple[int, int]:
    """Width and height from a JPEG's frame header, without an imaging library."""
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        (length,) = struct.unpack(">H", data[i + 2:i + 4])
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        i += 2 + length
    raise AssertionError("no frame header")


def test_the_home_page_logo_is_drawn_at_its_size():
    """The tree logo is shown at 80 CSS pixels (h-20 w-20 in App.tsx). It was a 1600 px
    JPEG of 192 KB, 38% of the home page's transfer once the bundle was compressed, and
    the 400 KB walk could not be met with it. 240 px covers a screen of density 3."""
    logo = ROOT / "frontend" / "public" / "logo.jpg"
    data = logo.read_bytes()
    assert len(data) <= 32 * 1024, len(data)
    width, height = _jpeg_size(data)
    assert width == height and 160 <= width <= 320, (width, height)
    app = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert re.search(r'src="/logo\.jpg"[^>]*\bh-20 w-20\b', app), "the logo's drawn size changed"
