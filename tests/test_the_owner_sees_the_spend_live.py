"""The owner sees the OpenAI spend and the backend processes live, behind a key of their own.

Asked for on 29 October 2026: "a live monitor of how much is spent on OpenAI, live, only for
me: a more superior admin key with which I see it directly in the app". What these tests pin:
the admin routes exist only where a long enough ADMIN_API_KEY is set (404 otherwise), refuse a
wrong key and the write key (401), limit refused keys per address (429), and never let the key
reach a log line; the monitor's shape and its arithmetic on known `llm_usage` rows; the running
pipelines, searches and extractions it lists; the background worker's state record; and the
deploy job writing the key like the other keys of the environment.
"""
from __future__ import annotations

import inspect
import json
import logging
import re
import secrets
import sys
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

import llm_usage  # noqa: E402
import main  # noqa: E402
from api import admin as AD  # noqa: E402
from api import core as C  # noqa: E402
from api import extraction as EX  # noqa: E402
from api import pipeline as P  # noqa: E402
from api import scenarios as SC  # noqa: E402
from api import schema_boot as SB  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
KEY = secrets.token_hex(32)
SID = "usr-admin-monitor"


@pytest.fixture()
def admin_key(monkeypatch):
    """A 64-character admin key on this process, the refused-attempt counter empty."""
    monkeypatch.setattr(C, "ADMIN_API_KEY", KEY)
    monkeypatch.setenv("ADMIN_API_KEY", KEY)
    C.admin_failures.clear()
    AD.bust_monitor_cache()
    yield KEY
    C.admin_failures.clear()
    AD.bust_monitor_cache()


def _client() -> TestClient:
    return TestClient(main.app)


# ── The key ──────────────────────────────────────────────────────────────────

def test_the_admin_routes_do_not_exist_without_a_long_enough_key(monkeypatch):
    client = _client()
    C.admin_failures.clear()
    for key, state in (("", "unset"), ("x" * 31, "too_short")):
        monkeypatch.setattr(C, "ADMIN_API_KEY", key)
        assert C.admin_key_state() == state
        for method, path in (("get", "/admin/monitor"), ("get", "/admin/limits"),
                             ("put", "/admin/limits"), ("delete", "/admin/limits/OPENAI_PAUSED")):
            kwargs = {"json": {"OPENAI_PAUSED": True}} if method == "put" else {}
            r = getattr(client, method)(path, headers={"X-Admin-Key": key or "anything"}, **kwargs)
            assert r.status_code == 404, (key, path, r.status_code)
    # A key equal to the write key would let the write key in: the feature is off instead.
    long_write = "w" * 40
    monkeypatch.setattr(C, "WRITE_API_KEY", long_write)
    monkeypatch.setattr(C, "ADMIN_API_KEY", long_write)
    assert C.admin_key_state() == "same_as_write_key"
    assert client.get("/admin/monitor", headers={"X-Admin-Key": long_write}).status_code == 404


#: Requests the router answered before any dependency ran: a wrong method (405, with the
#: methods the route takes in its Allow header) and a trailing slash (307 to the real path).
SHAPE_PROBES = (("POST", "/admin/monitor"), ("PUT", "/admin/monitor"), ("DELETE", "/admin/monitor"),
                ("HEAD", "/admin/monitor"), ("OPTIONS", "/admin/monitor"), ("POST", "/admin/limits"),
                ("PATCH", "/admin/limits"), ("GET", "/admin/limits/OPENAI_PAUSED"),
                ("PUT", "/admin/limits/OPENAI_PAUSED"), ("GET", "/admin/monitor/"), ("GET", "/admin/limits/"),
                ("PUT", "/admin/limits/"), ("DELETE", "/admin/limits/X/"), ("GET", "/admin/limits/a/b"))


def test_a_request_without_the_key_learns_nothing_of_the_routes_shape(monkeypatch):
    """The gate runs before the router: without the key, a wrong method or a trailing slash
    answers as a route that does not exist would (404) where the feature is off, and 401 where
    it is on, never 405 with an Allow header or 307 to the real path."""
    client = _client()
    C.admin_failures.clear()
    monkeypatch.setattr(C, "ADMIN_API_KEY", "")
    assert client.post("/admin/nothing").status_code == 404, "the baseline: a route that does not exist"
    for method, path in SHAPE_PROBES:
        r = client.request(method, path, follow_redirects=False)
        assert r.status_code == 404, (method, path, r.status_code, dict(r.headers))
        assert "allow" not in r.headers and "location" not in r.headers, (method, path)
    monkeypatch.setattr(C, "ADMIN_API_KEY", KEY)
    for method, path in SHAPE_PROBES:
        for headers in ({}, {"X-Admin-Key": "wrong"}, {"X-API-Key": C.WRITE_API_KEY}):
            r = client.request(method, path, headers=headers, follow_redirects=False)
            assert r.status_code == 401, (method, path, headers.keys(), r.status_code)
            assert "allow" not in r.headers and "location" not in r.headers, (method, path)
            C.admin_failures.clear()
    # And each one counts toward the limit of refused keys, like any refused key.
    for i in range(C.ADMIN_FAILURE_LIMIT):
        assert client.post("/admin/monitor", headers={"X-Admin-Key": f"g{i}"}).status_code == 401
    assert client.get("/admin/monitor/", headers={"X-Admin-Key": KEY}, follow_redirects=False).status_code == 429
    C.admin_failures.clear()
    # With the key, the router answers as before.
    r = client.post("/admin/monitor", headers={"X-Admin-Key": KEY})
    assert r.status_code == 405
    assert client.get("/admin/monitor/", headers={"X-Admin-Key": KEY}, follow_redirects=False).status_code == 307
    assert client.get("/admin/limits/a/b", headers={"X-Admin-Key": KEY}).status_code == 404
    # A path that only begins like them is not gated, and the older /admin/* routes neither.
    assert client.get("/admin/monitoring").status_code == 404
    # A CORS preflight is the CORS middleware's, which answers it alike for any path.
    pre = {"Origin": "http://localhost", "Access-Control-Request-Method": "GET"}
    assert client.options("/admin/monitor", headers=pre).status_code == \
        client.options("/admin/nothing", headers=pre).status_code
    C.admin_failures.clear()


BAD_BODIES = (b"{not json", b"", b'{"OPENAI_PAUSED": tru', b"\xff\xfe", b"[" * 100_000)


def test_a_malformed_body_without_the_key_learns_nothing_of_the_route(monkeypatch):
    """The PUT reads its body only once the key has passed: a declared body was parsed before
    the dependencies, and a malformed one answered 422 "JSON decode error" without any key,
    where a route that does not exist answers 404."""
    client = _client()
    C.admin_failures.clear()
    monkeypatch.setattr(C, "ADMIN_API_KEY", "")
    for body in BAD_BODIES:
        r = client.put("/admin/limits", content=body, headers={"Content-Type": "application/json"})
        assert r.status_code == 404, (body, r.status_code, r.text)
    monkeypatch.setattr(C, "ADMIN_API_KEY", KEY)
    for body in BAD_BODIES:
        r = client.put("/admin/limits", content=body, headers={"Content-Type": "application/json"})
        assert r.status_code == 401, (body, r.status_code, r.text)
        r = client.put("/admin/limits", content=body,
                       headers={"Content-Type": "application/json", "X-Admin-Key": "wrong"})
        assert r.status_code == 401, (body, r.status_code, r.text)
        C.admin_failures.clear()
    # With the key, a malformed body (too deep included) is refused in the shape of every
    # refusal, before anything is written.
    for body in BAD_BODIES:
        r = client.put("/admin/limits", content=body,
                       headers={"Content-Type": "application/json", "X-Admin-Key": KEY})
        assert r.status_code == 422, (body[:20], r.status_code, r.text[:200])
        assert r.json()["detail"]["errors"] == {"*": "the body is not valid JSON"}
    C.admin_failures.clear()


ADMIN_PATHS = {"/admin/monitor", "/admin/limits", "/admin/limits/{name}"}


def test_the_admin_routes_are_not_in_the_public_schema(monkeypatch):
    """/openapi.json and /docs are public: they listed the three admin paths with their
    docstrings and the X-Admin-Key header, on a deployment without the key too. (The older
    /admin/* maintenance routes take the write key and stay documented.)"""
    for key in ("", KEY):
        monkeypatch.setattr(C, "ADMIN_API_KEY", key)
        main.app.openapi_schema = None                     # built again, as at a start
        r = _client().get("/openapi.json")
        assert r.status_code == 200
        assert not ADMIN_PATHS & set(r.json()["paths"]), sorted(ADMIN_PATHS & set(r.json()["paths"]))
        assert "x-admin-key" not in r.text.lower()
    routes = [rt for rt in main.app.routes if getattr(rt, "path", "") in ADMIN_PATHS]
    assert {rt.path for rt in routes} == ADMIN_PATHS and len(routes) == 4
    assert all(rt.include_in_schema is False for rt in routes)


def test_the_startup_warning_says_why_without_the_value(monkeypatch, caplog):
    short = "s3cr3t-but-too-short-0123456789"
    monkeypatch.setattr(C, "ADMIN_API_KEY", short)
    monkeypatch.setenv("ADMIN_API_KEY", short)
    with caplog.at_level(logging.WARNING, logger="literev-api"):
        assert C.warn_admin_key_state() == "too_short"
    assert "shorter than 32 characters" in caplog.text and "404" in caplog.text
    assert short not in caplog.text
    caplog.clear()
    monkeypatch.setattr(C, "ADMIN_API_KEY", KEY)
    with caplog.at_level(logging.WARNING, logger="literev-api"):
        assert C.warn_admin_key_state() == "configured"
    assert caplog.text == ""


def test_a_wrong_key_and_the_write_key_are_refused_and_the_admin_key_opens(admin_key):
    client = _client()
    assert client.get("/admin/monitor").status_code == 401
    assert client.get("/admin/monitor", headers={"X-Admin-Key": "nope"}).status_code == 401
    assert client.get("/admin/monitor", headers={"X-Admin-Key": KEY[:-1] + ("0" if KEY[-1] != "0" else "1")}).status_code == 401
    # The write key opens nothing here, in either header.
    assert client.get("/admin/monitor", headers={"X-Admin-Key": C.WRITE_API_KEY}).status_code == 401
    assert client.get("/admin/monitor", headers={"X-API-Key": C.WRITE_API_KEY}).status_code == 401
    assert client.get("/admin/limits", headers={"X-API-Key": C.WRITE_API_KEY}).status_code == 401
    # A non-ASCII header is a 401, not a 500 (compared in bytes).
    assert client.get("/admin/monitor", headers={"X-Admin-Key": "clé-étrange".encode("utf-8")}).status_code == 401
    C.admin_failures.clear()
    r = client.get("/admin/monitor", headers={"X-Admin-Key": KEY})
    assert r.status_code == 200, r.text
    # And the admin key does not open the write routes.
    assert C.key_is_valid(KEY) is False


def test_refused_keys_are_limited_per_address_then_429_even_for_the_right_key(admin_key):
    client = _client()
    attacker = {"X-Forwarded-For": "203.0.113.7"}
    for i in range(C.ADMIN_FAILURE_LIMIT):
        r = client.get("/admin/monitor", headers={**attacker, "X-Admin-Key": f"guess-{i}"})
        assert r.status_code == 401, i
    r = client.get("/admin/monitor", headers={**attacker, "X-Admin-Key": "guess-again"})
    assert r.status_code == 429 and r.headers.get("Retry-After") == str(C.ADMIN_FAILURE_WINDOW_S)
    # Blocked whatever it sends: the status must not tell a right guess.
    assert client.get("/admin/monitor", headers={**attacker, "X-Admin-Key": KEY}).status_code == 429
    # Another address is not held by it.
    assert client.get("/admin/monitor", headers={"X-Forwarded-For": "198.51.100.9", "X-Admin-Key": KEY}).status_code == 200
    # The window passes: the address is free again.
    with C.admin_failures._lock:
        C.admin_failures._seen["203.0.113.7"] = [t - C.ADMIN_FAILURE_WINDOW_S - 1
                                                   for t in C.admin_failures._seen["203.0.113.7"]]
    assert client.get("/admin/monitor", headers={**attacker, "X-Admin-Key": KEY}).status_code == 200


def test_refused_keys_cost_the_same_whatever_the_number_of_addresses():
    """A flood of wrong keys, each from a new address (an IPv6 /64, a botnet), inside one
    window. Every refusal scanned every address under the lock once 10,000 were tracked, and a
    scan inside the window expired nothing: 16 ms a call at 40,000 addresses, the GIL busy for
    every user. Each call is O(1) now, and the table holds at most `max_tracked` addresses."""
    fa = C._FailedAttempts(C.ADMIN_FAILURE_LIMIT, C.ADMIN_FAILURE_WINDOW_S, max_tracked=10_000)

    def per_call(start: int, n: int) -> float:
        t0 = time.perf_counter()
        for i in range(start, start + n):
            fa.record(f"2001:db8::{i:x}")
        return (time.perf_counter() - t0) / n
    first = per_call(0, 5_000)
    per_call(5_000, 10_000)                                  # past the cap
    last = per_call(15_000, 5_000)
    assert fa.tracked() == 10_000, "bounded in memory"
    assert last < 0.0005 and last < first * 20 + 0.0001, (first, last)


def test_expired_addresses_are_swept_once_per_window_and_the_oldest_goes_first():
    fa = C._FailedAttempts(3, 600, max_tracked=100)
    now = time.time()
    with fa._lock:
        for i in range(50):
            fa._seen[f"198.51.100.{i}"] = [now - 700]       # refused long ago
    fa.record("203.0.113.1")
    assert fa.tracked() == 51, "no sweep at every refusal"
    fa._last_sweep = now - 601
    fa.record("203.0.113.2")
    assert set(fa._seen) == {"203.0.113.1", "203.0.113.2"}, "once the window has passed, one sweep"

    small = C._FailedAttempts(3, 600, max_tracked=3)
    for ip in ("a", "b", "c", "a", "d"):                     # `a` refused again: the most recent
        small.record(ip)
    assert list(small._seen) == ["c", "a", "d"], "past the cap, the address refused longest ago goes"
    for _ in range(5):
        small.record("d")
    assert len(small._seen["d"]) == 3 and small.blocked("d"), "a blocked address keeps its count"


def _sentry_event(wrong: str) -> dict:
    """A Starlette request event as sentry-sdk builds it for a 503 of PUT /admin/limits."""
    return {
        "level": "error",
        "request": {"url": "https://literev.example/api/admin/limits", "method": "PUT",
                    "headers": {"host": "literev.example", "x-admin-key": KEY, "X-Api-Key": C.WRITE_API_KEY,
                                "user-agent": "Mozilla/5.0"},
                    "query_string": f"api_key={KEY}", "data": {"note": f"pasted {KEY}"}},
        "exception": {"values": [{"type": "HTTPException", "value": f"503 for the key {KEY}",
                                  "stacktrace": {"frames": [{"function": "require_admin_key",
                                                             "vars": {"x_admin_key": f"'{wrong}'",
                                                                      "request": f"<Request {{'x-admin-key': '{KEY}'}}>"}}]}}]},
        "breadcrumbs": {"values": [{"category": "log", "message": f"X-Admin-Key: {wrong}"}]},
        "extra": {"asgi_headers": [["x-admin-key", wrong], ["accept", "*/*"]]},
    }


def test_a_sentry_event_leaves_without_the_admin_key(admin_key):
    """Sentry reads the request's headers itself, not a log line: its own filter masks
    Authorization, Cookie and X-Api-Key, never X-Admin-Key, and `_RedactKeysFilter` covers the
    log handlers only. The event is scrubbed before it is sent."""
    wrong = "0123456789abcdef0123456789abcdef-typo"
    out = C._scrub_sentry_event(_sentry_event(wrong), {})
    text = json.dumps(out)
    assert KEY not in text and wrong not in text and C.WRITE_API_KEY not in text
    headers = out["request"]["headers"]
    assert headers["x-admin-key"] == "[Filtered]" and headers["X-Api-Key"] == "[Filtered]"
    assert headers["user-agent"] == "Mozilla/5.0", "the rest of the request is kept"
    assert out["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"]["x_admin_key"] == "[Filtered]"
    assert out["extra"]["asgi_headers"][0] == ["x-admin-key", "[Filtered]"]
    assert out["extra"]["asgi_headers"][1] == ["accept", "*/*"]


def test_sentry_is_set_up_with_the_scrub_on_every_event(monkeypatch):
    seen: dict = {}
    sdk = types.ModuleType("sentry_sdk")
    sdk.init = lambda **kw: seen.update(kw)
    scrubber = types.ModuleType("sentry_sdk.scrubber")
    scrubber.DEFAULT_DENYLIST = ["password", "x_api_key"]

    class _EventScrubber:
        def __init__(self, denylist=None):
            self.denylist = denylist
    scrubber.EventScrubber = _EventScrubber
    monkeypatch.setitem(sys.modules, "sentry_sdk", sdk)
    monkeypatch.setitem(sys.modules, "sentry_sdk.scrubber", scrubber)
    assert C._init_sentry(None) is False and seen == {}, "no DSN, no Sentry"
    assert C._init_sentry("https://public@o0.ingest.sentry.io/0") is True
    assert seen["before_send"] is C._scrub_sentry_event
    assert seen["before_send_transaction"] is C._scrub_sentry_event, "a sampled poll too"
    assert seen["send_default_pii"] is False
    assert {"x-admin-key", "x_admin_key", "x_api_key"} <= set(seen["event_scrubber"].denylist)
    # An SDK without the scrubber module: the hooks alone.
    seen.clear()
    monkeypatch.delitem(sys.modules, "sentry_sdk.scrubber")
    assert C._init_sentry("https://public@o0.ingest.sentry.io/0") is True
    assert seen["before_send"] is C._scrub_sentry_event


def test_the_admin_key_never_reaches_a_log_line(admin_key, caplog):
    wrong = "0123456789abcdef0123456789abcdef-almost"
    with caplog.at_level(logging.INFO):
        C.logger.warning(f"request headers {{'x-admin-key': '{KEY}', 'host': 'x'}}")
        C.logger.warning(f"X-Admin-Key: {wrong}")
        C.logger.warning(f"[(b'x-admin-key', b'{wrong}'), (b'accept', b'*/*')]")
        C.logger.warning(f"url ?x-admin-key={wrong}&y=1 and the bare value {KEY}")
        _client().get("/admin/monitor", headers={"X-Admin-Key": wrong})
    assert KEY not in caplog.text and wrong not in caplog.text
    assert "x-admin-key': '<redacted>'" in caplog.text or "<ADMIN_API_KEY>" in caplog.text
    assert "X-Admin-Key: <redacted>" in caplog.text
    # The key is masked wherever a text carries it, raw or URL-encoded.
    for text in (KEY, f"key={KEY}", f'{{"x-admin-key": "{KEY}"}}'):
        assert KEY not in C.redact_keys(text)
    assert "ADMIN_API_KEY" in C._OTHER_KEY_SETTINGS
    # The write key's header, too.
    assert "test-value-of-a-key" not in C.redact_keys("X-API-Key: test-value-of-a-key")


# ── The monitor ──────────────────────────────────────────────────────────────

def test_the_monitor_payload_has_its_four_parts(admin_key):
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()
    assert set(body) >= {"generated_at", "spend", "pauses", "processes", "system"}
    assert set(body["spend"]) >= {
        "cost_today_usd", "embedding_cost_today_usd", "daily_cost_budget_usd", "share_used",
        "budget_resets_at", "budget_timezone",
        "cost_last_15m_usd", "cost_last_hour_usd", "hourly_rate_usd", "ceiling_reached_at",
        "calls_last_5m", "by_purpose", "budget_source"}
    assert set(body["pauses"]) >= {"openai_pause", "role_pauses", "ceiling_refusing", "brake_on",
                                   "calls_allowed", "embeddings_allowed", "refusal"}
    assert set(body["processes"]) >= {"count", "items", "worker", "budget_waiting", "relaunchable", "interrupted"}
    assert set(body["system"]) >= {"rss_mb", "uptime_s", "threads", "db_pool", "commit"}
    assert body["spend"]["budget_timezone"] == llm_usage.budget_timezone().key
    assert set(body["processes"]["worker"]) >= {"phase", "cycle_started_at", "last_cycle_started_at",
                                                 "last_cycle_ended_at", "last_cycle", "pause", "pico_enabled"}


def test_the_budget_zone_named_is_the_one_the_server_counts_in(admin_key, monkeypatch):
    """A name the zone database lacks is counted in Europe/Zurich: the panel names that zone,
    and the browser can write the times in it."""
    monkeypatch.setenv("LLM_BUDGET_TIMEZONE", "Europe/Geneva")
    AD.bust_monitor_cache()
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()
    assert body["spend"]["budget_timezone"] == "Europe/Zurich"
    monkeypatch.setenv("LLM_BUDGET_TIMEZONE", "America/New_York")
    assert AD.budget_zone_in_use() == "America/New_York"


def test_a_pause_of_one_model_role_is_shown_with_its_deadline(admin_key):
    """A 403 or a 404 on one model pauses only its role (WP-08): the panel said "no pause" and
    "calls allowed" while every embedding step was held."""
    before = time.time()
    C._pause_openai_role("embedding", 60, "calls refused by the provider (configuration): 404 model")
    AD.bust_monitor_cache()
    pauses = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["pauses"]
    assert pauses["openai_pause"] is None, "no common pause"
    [held] = pauses["role_pauses"]
    assert held["role"] == "embedding" and "404 model" in held["reason"]
    until = datetime.fromisoformat(held["until"]).timestamp()
    assert before + 55 <= until <= time.time() + 65
    # The common pause, read apart, with its own deadline; the role's stays listed.
    C._trip_openai_cooldown(120, "calls refused by the provider (key): 401")
    AD.bust_monitor_cache()
    pauses = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["pauses"]
    assert "401" in pauses["openai_pause"]["reason"] and pauses["openai_pause"]["until"]
    assert [p["role"] for p in pauses["role_pauses"]] == ["embedding"]
    # The worker's record names a pause of either role it calls, the common one first.
    assert "401" in C.openai_pause_summary(SB._WORKER_ROLES)
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    assert C.openai_pause_summary(SB._WORKER_ROLES) == "embedding: calls refused by the provider (configuration): 404 model"
    assert C.openai_pause_summary(("bulk",)) is None
    assert C._openai_pause_reason("bulk") is None, "the bulk role is not held by the embedding's pause"


def test_the_ceiling_projection_is_null_unless_reached_before_the_reset():
    now = datetime(2026, 10, 29, 10, 0, tzinfo=timezone.utc)
    reset = datetime(2026, 10, 29, 23, 0, tzinfo=timezone.utc)
    assert AD.project_ceiling(4.0, 10.0, 2.0, now, reset) == now + timedelta(hours=3)
    assert AD.project_ceiling(4.0, 10.0, 0.1, now, reset) is None, "60 hours away: after the reset"
    assert AD.project_ceiling(4.0, 0.0, 2.0, now, reset) is None, "no ceiling"
    assert AD.project_ceiling(4.0, 10.0, 0.0, now, reset) is None, "nothing spent this hour"
    assert AD.project_ceiling(12.0, 10.0, 2.0, now, reset) is None, "already reached"


@pytest.fixture()
def usage_rows(db_conn, monkeypatch):
    """`llm_usage` emptied, the cost caches forgotten, a ceiling of five dollars."""
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "5")
    monkeypatch.delenv("OPENAI_PAUSED", raising=False)
    llm_usage.configure(main.engine)
    with db_conn.cursor() as cur:
        for sql in llm_usage.DDL:
            cur.execute(sql)
        cur.execute("DELETE FROM llm_usage")

    def _reset():
        with llm_usage._cost_lock:
            llm_usage._cost_cache.update(day=None, usd=0.0, checked_at=0.0, unrecorded=0.0,
                                         emb_usd=0.0, emb_unrecorded=0.0)
    _reset()
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM llm_usage")
    _reset()


def _insert(conn, purpose, model, prompt, completion, ts_sql, *params):
    with conn.cursor() as cur:
        cur.execute(f"INSERT INTO llm_usage (ts, purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                    f"VALUES ({ts_sql}, %s, %s, %s, %s, %s)", (*params, purpose, model, prompt, completion,
                                                               prompt + completion))


@pytest.fixture()
def day_started_two_hours_ago(monkeypatch):
    """The budget day (Geneva time) started two hours ago, whatever the clock says. Without it,
    rows written 30 minutes ago belonged to yesterday between midnight and 00:30 in Geneva, and
    both tests below failed every night between 23:00 and 23:30 UTC (22:00 in summer): seen on
    3 November 2026 at 23:17 UTC."""
    start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=2)
    monkeypatch.setattr(llm_usage, "budget_day_start", lambda now=None: start)
    monkeypatch.setattr(llm_usage, "budget_resets_at", lambda now=None: start + timedelta(days=1))
    return start


def test_the_spend_arithmetic_on_known_rows(admin_key, usage_rows, day_started_two_hours_ago):
    conn = usage_rows
    day_start = llm_usage.budget_day_start()
    # A: three minutes ago, a million input tokens of gpt-5.6-luna: $0.20 (last 5, 15, 60 min).
    _insert(conn, "brief:chat", "gpt-5.6-luna", 1_000_000, 0, "now() - interval '3 minutes'")
    # B: half an hour ago, a million output tokens: $1.20 (last hour, not the last 15 minutes).
    _insert(conn, "pico:chat", "gpt-5.6-luna", 0, 1_000_000, "now() - interval '30 minutes'")
    # D: before today's Geneva midnight: neither today nor the last hour.
    _insert(conn, "old:chat", "gpt-4.1", 1_000_000, 1_000_000, "%s", day_start - timedelta(hours=1))
    # C: earlier today, more than an hour ago, when the day is old enough to have one.
    older_today = (datetime.now(timezone.utc) - day_start.astimezone(timezone.utc)) > timedelta(minutes=70)
    if older_today:
        _insert(conn, "embed:embeddings", "text-embedding-3-small", 10_000_000, 0, "%s",
                day_start + timedelta(minutes=1))                    # $0.20
    # The ceiling counts the chat models only (29 October 2026): C is today's, beside it.
    today = 0.20 + 1.20
    embeddings_today = 0.20 if older_today else 0.0

    before = time.time()
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["spend"]
    assert body["cost_last_15m_usd"] == pytest.approx(0.20)
    assert body["cost_last_hour_usd"] == pytest.approx(1.40)
    assert body["hourly_rate_usd"] == pytest.approx(1.40)
    assert body["calls_last_5m"] == 1
    assert body["cost_today_usd"] == pytest.approx(today)
    assert body["embedding_cost_today_usd"] == pytest.approx(embeddings_today)
    assert body["daily_cost_budget_usd"] == 5.0
    assert body["share_used"] == pytest.approx(today / 5.0, abs=1e-3)
    # At $1.40 an hour, the ceiling of $5 is reached (5 - today) / 1.40 hours from now, if that
    # comes before the reset.
    expected = datetime.fromtimestamp(before, tz=timezone.utc) + timedelta(hours=(5.0 - today) / 1.40)
    if expected < llm_usage.budget_resets_at():
        got = datetime.fromisoformat(body["ceiling_reached_at"])
        assert abs((got - expected).total_seconds()) < 30
    else:
        assert body["ceiling_reached_at"] is None
    purposes = [r["purpose"] for r in body["by_purpose"]]
    assert purposes[0] == "pico:chat", "dearest first"
    assert "old:chat" not in purposes, "yesterday is not today"
    row = next(r for r in body["by_purpose"] if r["purpose"] == "brief:chat")
    assert row == {"purpose": "brief:chat", "model": "gpt-5.6-luna", "provider": "openai", "calls": 1,
                   "estimated_usd": pytest.approx(0.20), "last_call": row["last_call"]}
    assert row["last_call"]


def test_the_bar_and_the_projection_read_the_chat_spend_and_the_embeddings_are_shown_apart(
        admin_key, usage_rows, monkeypatch, day_started_two_hours_ago):
    """The owner's decision of 29 October 2026: the ceiling counts the chat models only. The bar
    compares the chat spend with the ceiling, the projection follows the chat rate, and the
    day's embeddings are reported beside it, never capped; the last quarter of an hour and the
    last hour still say every call."""
    conn = usage_rows
    _insert(conn, "brief:chat", "gpt-5.6-luna", 1_000_000, 0, "now() - interval '3 minutes'")            # $0.20
    _insert(conn, "pipeline_embed:embeddings", "text-embedding-3-small", 50_000_000, 0,
            "now() - interval '10 minutes'")                                                            # $1.00
    _insert(conn, "pico:chat", "gpt-5.6-luna", 0, 1_000_000, "now() - interval '30 minutes'")            # $1.20
    before = time.time()
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()
    spend = body["spend"]
    assert spend["cost_today_usd"] == pytest.approx(1.40), "the chat spend, the bar's"
    assert spend["embedding_cost_today_usd"] == pytest.approx(1.00)
    assert spend["share_used"] == pytest.approx(1.40 / 5.0, abs=1e-3)
    assert spend["cost_last_15m_usd"] == pytest.approx(1.20), "every call's"
    assert spend["cost_last_hour_usd"] == pytest.approx(2.40)
    assert spend["hourly_rate_usd"] == pytest.approx(1.40), "the chat rate: the embeddings never bring the ceiling nearer"
    expected = datetime.fromtimestamp(before, tz=timezone.utc) + timedelta(hours=(5.0 - 1.40) / 1.40)
    if expected < llm_usage.budget_resets_at():
        got = datetime.fromisoformat(spend["ceiling_reached_at"])
        assert abs((got - expected).total_seconds()) < 30
    else:
        assert spend["ceiling_reached_at"] is None
    assert body["pauses"]["calls_allowed"] is True and body["pauses"]["embeddings_allowed"] is True
    # The ceiling under the chat spend: chat calls refused, the embeddings go through.
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "1")
    AD.bust_monitor_cache()
    pauses = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["pauses"]
    assert pauses["ceiling_refusing"] is True and pauses["calls_allowed"] is False
    assert pauses["embeddings_allowed"] is True and llm_usage.COST_CEILING_MARKER in pauses["refusal"]
    # Fifty dollars of embeddings alone: the ceiling refuses nothing.
    with conn.cursor() as cur:
        cur.execute("DELETE FROM llm_usage")
    for _ in range(5):                                           # $10 a row: the column is an INTEGER
        _insert(conn, "pipeline_embed:embeddings", "text-embedding-3-small", 500_000_000, 0,
                "now() - interval '2 minutes'")
    AD.bust_monitor_cache()
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()
    assert body["spend"]["cost_today_usd"] == 0.0 and body["spend"]["embedding_cost_today_usd"] == pytest.approx(50.0)
    assert body["spend"]["hourly_rate_usd"] == 0.0 and body["spend"]["ceiling_reached_at"] is None
    assert body["pauses"]["ceiling_refusing"] is False and body["pauses"]["calls_allowed"] is True


def test_the_embeddings_are_not_said_to_go_through_while_a_pause_holds_them(admin_key, usage_rows, monkeypatch):
    """The ceiling refusing chat ($10.50 of $10) beside a pause that holds the embedding writers:
    the panel said "the embeddings go through" because `embeddings_allowed` read the switch and
    the brake alone. A pause of the embedding role (a 404 on EMBEDDING_MODEL) or the common one
    (a quota exhausted) holds them, so `embeddings_allowed` is false and the plain words show."""
    _insert(usage_rows, "pico:chat", "gpt-5.6-luna", 0, 8_750_000, "now() - interval '3 minutes'")       # $10.50
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "10")

    def pauses() -> dict:
        AD.bust_monitor_cache()
        return _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["pauses"]

    p = pauses()
    assert p["ceiling_refusing"] is True and p["calls_allowed"] is False
    assert p["embeddings_allowed"] is True, "the ceiling alone: the embeddings go through"
    # Case 1: a 404 pause on the embedding role.
    C._pause_openai_role("embedding", 60, "calls refused by the provider (configuration): 404 model")
    assert C._openai_pause_reason("embedding") is not None
    p = pauses()
    assert p["ceiling_refusing"] is True and [r["role"] for r in p["role_pauses"]] == ["embedding"]
    assert p["embeddings_allowed"] is False, "the embedding role's pause holds them"
    C._OPENAI_ROLE_PAUSE.clear()
    assert pauses()["embeddings_allowed"] is True
    # Case 2: the quota cooldown, the common pause every role reads.
    C._trip_openai_cooldown(120, "calls refused by the provider (quota): 429 insufficient_quota")
    p = pauses()
    assert p["openai_pause"] is not None and p["ceiling_refusing"] is True
    assert p["embeddings_allowed"] is False, "the common pause holds them"
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    assert pauses()["embeddings_allowed"] is True


def test_the_ceilings_pause_shows_as_the_chat_roles_and_the_panel_lifts_it(admin_key):
    """The pause after a refusal by the ceiling is no longer the common one: the panel lists it
    on the three chat roles, with no common pause, and no pause of the embedding."""
    refusal = llm_usage.LLMCostCeilingReached(llm_usage.cost_ceiling_message(10.02, 10.0),
                                              resumes_at=llm_usage.budget_resets_at().timestamp())
    C._pause_after_llm_error(refusal)
    pauses = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["pauses"]
    assert pauses["openai_pause"] is None
    assert [p["role"] for p in pauses["role_pauses"]] == ["bulk", "chat", "write"]
    assert all(llm_usage.COST_CEILING_MARKER in p["reason"] for p in pauses["role_pauses"])
    assert len({p["until"] for p in pauses["role_pauses"]}) == 1, "one deadline: the panel shows one line"
    assert C.lift_openai_pause(llm_usage.is_cost_ceiling_reason) is True
    assert C._openai_role_pauses() == {}


def test_the_by_purpose_list_keeps_the_dozen_dearest(admin_key, usage_rows):
    for i in range(15):
        _insert(usage_rows, f"p{i:02d}:chat", "gpt-5.6-luna", 0, (i + 1) * 10_000, "now() - interval '1 minute'")
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["spend"]
    assert len(body["by_purpose"]) == AD.BY_PURPOSE_TOP == 12
    assert body["by_purpose"][0]["purpose"] == "p14:chat"
    assert body["calls_last_5m"] == 15


def test_the_payload_is_cached_a_few_seconds(admin_key, monkeypatch):
    built = []
    monkeypatch.setattr(AD, "_spend", lambda: built.append(1) or {"cost_today_usd": 0})
    AD.bust_monitor_cache()
    client = _client()
    for _ in range(3):
        assert client.get("/admin/monitor", headers={"X-Admin-Key": KEY}).status_code == 200
    assert len(built) == 1, "polled every 5 s by the panel: one build per few seconds"
    AD.bust_monitor_cache()
    client.get("/admin/monitor", headers={"X-Admin-Key": KEY})
    assert len(built) == 2


# ── The processes ────────────────────────────────────────────────────────────

@pytest.fixture()
def a_scenario(db_conn):
    main._ensure_user_scenarios_table()                     # idempotent: the columns read below too
    SC._ensure_pipeline_done_at()
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_lang) "
                    "VALUES (%s, 'Avian flu, monitored', 'avian influenza', 'boolean', '{}', 'en')", (SID,))
    yield SID
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


def test_a_running_pipeline_search_and_extraction_appear_in_processes(admin_key, a_scenario, monkeypatch):
    now = time.time()
    monkeypatch.setitem(SC._user_scenario_pipeline_jobs, SID, {
        "overall_status": "running", "current_step": "pico", "started_at": now - 600, "heartbeat": now - 5,
        "steps": {"ingest": {"status": "done"}, "embed": {"status": "done"}, "pico": {"status": "running"},
                  "metadata": {"status": "pending"}}})
    monkeypatch.setitem(SC._user_scenario_populate_jobs, SID, {
        "status": "running", "phase": "federation", "started_at": now - 120, "heartbeat": now - 2,
        "ingested": 42, "total_found": 300})
    with EX._jobs_lock:
        EX._jobs[SID] = {"running": True, "started_at": now - 60, "total": 10, "done": 3, "failed": 1,
                         "paused": None}
    # The targeted extraction of the epidemiological parameters (WP-08's background job), its
    # progress written by `_job_beat`.
    from api import relevance as R
    from api import variables as V
    monkeypatch.setitem(V._EPI_EXTRACT_JOBS, SID, {
        "status": "running", "started_at": now - 90, "heartbeat": now - 3,
        "phase": "epidemic_parameters", "batches_done": 4, "batches": 12})
    monkeypatch.setitem(V._EPI_EXTRACT_JOBS, "usr-admin-epi-dead", {
        "status": "running", "started_at": now - 86400, "heartbeat": now - V.EPI_EXTRACT_STALE_S - 5})
    # A scoring sweep that met one refused Cohere batch goes on with the next: running, not paused.
    monkeypatch.setitem(R._RERANK_JOBS, SID, {
        "status": "running", "phase": "rerank", "started_at": now - 30, "heartbeat": now - 1,
        "reranked": 200, "rerank_candidates": 900, "rerank_batches_failed": 1, "updated": 900,
        "rerank_last_error": "Cohere: 429 Too Many Requests"})
    # A dead entry (no sign of life for hours) is not a running process.
    monkeypatch.setitem(SC._user_scenario_pipeline_jobs, "usr-admin-dead", {
        "overall_status": "running", "current_step": "pico", "started_at": now - 86400, "heartbeat": now - 86400})
    try:
        AD.bust_monitor_cache()
        body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["processes"]
    finally:
        with EX._jobs_lock:
            EX._jobs.pop(SID, None)
    mine = {p["kind"]: p for p in body["items"] if p["scenario_id"] == SID}
    assert set(mine) >= {"pipeline", "search", "extraction", "epi_parameters", "scoring"}
    assert not any(p["scenario_id"] in ("usr-admin-dead", "usr-admin-epi-dead") for p in body["items"])
    pipe = mine["pipeline"]
    assert pipe["scenario_name"] == "Avian flu, monitored"
    assert pipe["step"] == "pico" and pipe["progress"] == {"done": 2, "total": 4}
    assert 590 <= pipe["age_s"] <= 700 and pipe["started_at"] and pipe["heartbeat"]
    assert mine["search"]["step"] == "federation" and mine["search"]["detail"]["ingested"] == 42
    ext = mine["extraction"]
    assert ext["progress"] == {"done": 3, "total": 10} and ext["detail"]["failed"] == 1
    epi = mine["epi_parameters"]
    assert epi["progress"] == {"done": 4, "total": 12} and epi["heartbeat"] and 85 <= epi["age_s"] <= 200
    assert epi["scenario_name"] == "Avian flu, monitored"
    scoring = mine["scoring"]
    assert scoring["paused"] is None, "one refused batch is not a pause"
    assert scoring["detail"]["last_error"] == "Cohere: 429 Too Many Requests"
    assert scoring["progress"] == {"done": 200, "total": 900}
    assert body["count"] >= 5


def test_the_paid_work_after_a_search_appears_in_processes(admin_key, a_scenario, monkeypatch):
    """A finished search runs the rerank, the clustering with its paid summaries and the
    knowledge graph in the background before the full pipeline: its search reads `done`, and
    the panel said that nothing ran while cluster summaries were being paid for."""
    monkeypatch.setitem(P._POST_SEARCH_JOBS, SID, {"started_at": time.time() - 40, "phase": "clustering"})
    AD.bust_monitor_cache()
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["processes"]
    mine = [p for p in body["items"] if p["scenario_id"] == SID and p["kind"] == "post_search"]
    assert len(mine) == 1 and mine[0]["step"] == "clustering" and 35 <= mine[0]["age_s"] <= 100
    assert mine[0]["scenario_name"] == "Avian flu, monitored" and body["count"] >= 1
    # The background work registers itself for its whole span, each step named, and leaves.
    from api import relevance as R
    from api import scenarios as S
    seen = []

    def _phase():
        seen.append((P._POST_SEARCH_JOBS.get("usr-admin-post-search") or {}).get("phase"))
    monkeypatch.setattr(P, "_maps_pending_in_pipeline", lambda s: frozenset())
    monkeypatch.setattr(P, "_maps_left_to_pipeline", lambda s, st, pending: frozenset())
    monkeypatch.setattr(R, "needs_full_score_pass", lambda s, q, kind: False)
    monkeypatch.setattr(R, "_run_cross_encoder_rerank",
                        lambda s, q, only_missing=False, progress=None: _phase() or {"scored": 0})
    monkeypatch.setattr(S, "_launch_full_pipeline", lambda s, lang=None: _phase() or "started")
    monkeypatch.setattr(P, "_run_clustering_background", lambda s, force, lang: _phase())
    monkeypatch.setattr(P, "_precompute_user_kg", lambda s: _phase())
    P._post_search_background("usr-admin-post-search", "q", "en", follow_with_pipeline=True)
    assert seen == ["rerank", "auto_pipeline", "clustering", "knowledge_graph"]
    assert "usr-admin-post-search" not in P._POST_SEARCH_JOBS
    # A step that raises out of the work still leaves the registry.
    monkeypatch.setattr(P, "_maps_pending_in_pipeline", lambda s: (_ for _ in ()).throw(RuntimeError("x")))
    with pytest.raises(RuntimeError):
        P._post_search_background("usr-admin-post-search", "q", "en", follow_with_pipeline=False)
    assert "usr-admin-post-search" not in P._POST_SEARCH_JOBS


def test_the_waiting_and_interrupted_scenarios_are_listed(admin_key, a_scenario, db_conn):
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'done', pipeline_budget_paused_at = NOW() "
                    "WHERE id = %s", (SID,))
    AD.bust_monitor_cache()
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["processes"]
    waiting = [w for w in body["budget_waiting"] if w["scenario_id"] == SID]
    assert waiting and waiting[0]["resumes_alone"] is True, "a new scenario at the refusal resumes alone"
    assert waiting[0]["by"] == "ceiling"
    # What a release of the brake (or a raise of the ceiling) relaunches at once: it, unless
    # its pipeline is running.
    counted = body["relaunchable"]
    assert counted >= 1 and AD.relaunchable_count() == counted
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'running' WHERE id = %s", (SID,))
    AD.bust_monitor_cache()
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["processes"]
    assert body["relaunchable"] == counted - 1 and AD.relaunchable_count() == counted - 1
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'done' WHERE id = %s", (SID,))
    # A pipeline the admin brake stopped waits too, and says by what.
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_budget_paused_by = 'brake' WHERE id = %s", (SID,))
    AD.bust_monitor_cache()
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["processes"]
    assert [w["by"] for w in body["budget_waiting"] if w["scenario_id"] == SID] == ["brake"]
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_budget_paused_at = NULL, pipeline_status = 'failed', "
                    "pipeline_step = %s WHERE id = %s", (SB.INTERRUPTED_STEP, SID))
    AD.bust_monitor_cache()
    body = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["processes"]
    assert [w["what"] for w in body["interrupted"] if w["scenario_id"] == SID] == ["pipeline"]
    assert not any(w["scenario_id"] == SID for w in body["budget_waiting"])


# ── The background worker's state record ─────────────────────────────────────

def test_the_background_worker_keeps_a_state_record_the_monitor_reads(admin_key, monkeypatch):
    saved = SB.background_worker_state()
    try:
        first_start = time.time() - 300
        SB._worker_note(running=True, phase="embedding", cycle_started_at=first_start)
        first_end = first_start + 60
        SB._worker_note(phase="sleeping", cycle_ended_at=first_end, pause=None,
                        last_cycle={"relaunched": 0, "abstracts_filled": 2, "embedded": 100, "embed_failed": 0,
                                    "pico_done": 7, "pico": "ran", "error": None})
        state = SB.background_worker_state()
        assert state["phase"] == "sleeping" and state["last_cycle"]["pico_done"] == 7
        assert state["cycles"] == int(saved.get("cycles") or 0) + 1, "an ended cycle counts one"
        assert (state["last_cycle_started_at"], state["last_cycle_ended_at"]) == (first_start, first_end)
        assert state["cycle_started_at"] is None, "no cycle runs between two cycles"
        # A new cycle starts: the last FINISHED cycle stays whole, never its end beside the new start.
        second_start = first_end + 30
        SB._worker_note(phase="pico", cycle_started_at=second_start)
        state = SB.background_worker_state()
        assert state["cycle_started_at"] == second_start
        assert (state["last_cycle_started_at"], state["last_cycle_ended_at"]) == (first_start, first_end)
        assert state["last_cycle_started_at"] <= state["last_cycle_ended_at"]
        AD.bust_monitor_cache()
        worker = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["processes"]["worker"]
        assert worker["phase"] == "pico" and worker["last_cycle"]["embedded"] == 100
        assert worker["cycle_started_at"] == datetime.fromtimestamp(second_start, tz=timezone.utc).isoformat()
        assert worker["last_cycle_started_at"] == datetime.fromtimestamp(first_start, tz=timezone.utc).isoformat()
        assert worker["last_cycle_ended_at"] == datetime.fromtimestamp(first_end, tz=timezone.utc).isoformat()
        assert "cycle_ended_at" not in worker
        assert worker["pico_enabled"] is True
    finally:
        with SB._WORKER_STATE_LOCK:
            SB._WORKER_STATE.clear()
            SB._WORKER_STATE.update(saved)
    # The worker itself writes it: each phase, then the cycle's summary and its pause. Its
    # cycle and its loop live beside the startup since WP-17 (`_enrichment_cycle`).
    src = inspect.getsource(SB._enrichment_cycle) + inspect.getsource(SB._background_enrichment_worker)
    for phase in ("relaunch", "abstract_backfill", "embedding", "pico", "sleeping", "no_openai_key"):
        assert f'phase="{phase}"' in src, phase
    # Its pause: the common one, else either role it calls (embeddings, the PICO's "bulk").
    assert "last_cycle=_did" in src and "pause=openai_pause_summary(_WORKER_ROLES)" in src
    assert "pause=_openai_pause_reason()" not in src
    assert set(SB._WORKER_ROLES) == {"embedding", "bulk"}
    assert '_runtime_settings.value("PICO_AUTOEXTRACT_ENABLED")' in src, "the switch is read at each cycle"
    assert 'os.getenv("PICO_AUTOEXTRACT_ENABLED"' not in src


# ── The deploy ───────────────────────────────────────────────────────────────

def test_the_deploy_writes_the_admin_key_like_the_other_keys_of_the_environment():
    text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    step = text[text.index("- name: Install the API keys kept in this environment"):
                text.index("- name: Deploy via SSH")]
    # Read from the environment's secrets, never from a variable (readable in clear).
    assert re.search(r"A1_ADMIN_API_KEY: \$\{\{ secrets\.ADMIN_API_KEY \}\}", step)
    assert "vars.ADMIN_API_KEY" not in step and "vars.ADMIN_KEY" not in step
    # The same `pick`, which prints the NAME that held it, never a value.
    assert re.search(r"^\s*pick ADMIN_API_KEY A1_ADMIN_API_KEY A2_ADMIN_KEY\s*$", step, re.M)
    pick = step[step.index("pick() {"):step.index("pick SEMANTIC_SCHOLAR_API_KEY")]
    assert 'echo "$target: read from ${n#*_}"' in pick
    # Sent and written by the same two loops as the source keys.
    loops = re.findall(r"for name in ([A-Z_ ]+); do", step)
    assert loops[:2] == ["SEMANTIC_SCHOLAR_API_KEY COHERE_API_KEY OPENALEX_API_KEY ADMIN_API_KEY ANTHROPIC_API_KEY OPENAI_API_KEY"] * 2, loops
    # What the step echoes names keys, never their values.
    for said in re.findall(r'echo "([^"]*)"', step):
        assert "${!" not in said and "$ADMIN_API_KEY" not in said and "A1_ADMIN" not in said, said
