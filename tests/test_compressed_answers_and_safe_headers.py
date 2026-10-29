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
- every answer carries the four headers once, a 404, a 401, a 429 of the limiter and a
  refused preflight included;
- a preflight from the removed origins is refused, the site's own is allowed, and the local
  origins need the development flag;
- deploy.sh's nginx step: the same four headers as the API, written so the API's own copy is
  never doubled, the JavaScript, CSS, JSON and SVG types compressed, the version hidden, and
  the step run for real with a stand-in nginx: validated before any reload, the previous
  file put back on a refusal, nothing reloaded when nothing changed.
"""
from __future__ import annotations

import asyncio
import gzip
import inspect
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import JSONResponse, StreamingResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from api import core  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy.sh"
#: A route of the real API that reads no database and answers about 4 KB of JSON.
BIG_ROUTE = "/study-design-vocabulary"


def _client() -> TestClient:
    return TestClient(main.app)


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
    (etc / "nginx.conf").write_text("http {\n\tgzip on;\n\t# gzip_vary on;\n"
                                    "\tinclude conf.d/*.conf;\n}\n", encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("nginx", _NGINX_STUB), ("systemctl", _SYSTEMCTL_STUB)):
        (bindir / name).write_text(body, encoding="utf-8")
        (bindir / name).chmod(0o755)
    script = tmp_path / "step7.sh"
    script.write_text("set -euo pipefail\n" + _step7().replace("/etc/nginx", str(etc)), encoding="utf-8")
    calls = tmp_path / "calls.log"

    def run(fail: bool = False) -> tuple[subprocess.CompletedProcess, list[str]]:
        calls.write_text("", encoding="utf-8")
        env = {"PATH": f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}", "CALLS": str(calls),
               "ETC": str(etc), "HOME": str(tmp_path)}
        if fail:
            env["NGINX_STUB_FAIL"] = "1"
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


def test_a_location_with_its_own_add_header_is_pointed_out(nginx_step):
    """nginx gives the http-level add_header only to a block that sets none of its own: the
    site's `/` and `/assets/` blocks do (Cache-Control), and need the snippet by hand."""
    run, files, etc = nginx_step
    site = etc / "sites-enabled" / "literev"
    site.write_text('server { location / { add_header Cache-Control "no-cache"; } }\n', encoding="utf-8")
    done, _ = run()
    assert "NOTE" in done.stdout and str(files["snippet"]) in done.stdout
    site.write_text('server { location / { add_header Cache-Control "no-cache";\n'
                    f'  include {files["snippet"]}; }} }}\n', encoding="utf-8")
    done, _ = run()
    assert "NOTE" not in done.stdout
