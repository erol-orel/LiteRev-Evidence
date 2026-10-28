"""One process-wide ceiling on the expensive routes, whatever the client address.

The 30-per-minute limit on `EXPENSIVE_PATHS` counts per client address, in process memory.
It bounds one room; across addresses it bounds nothing, so the routes that pay a model
call (the assistant, the strategy translation) or hold the CPU for seconds had no ceiling
on what a day could cost (audit, A11-01). A second counter now sits beside it, keyed on
nothing: past `RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN` calls in a minute, an expensive route
answers 429 to every request without the write key. A request that carries the key is the
operator's own work (a pipeline, a diagnostic) and is not held by the global counter; the
per-address limit still applies to it.
"""
import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import core  # noqa: E402

KEY = {"X-API-Key": "test-write-key"}


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


@pytest.fixture()
def small_global_ceiling(monkeypatch):
    """Five expensive calls a minute for the whole process; the per-address limit out of
    the way, so that what trips is the global counter and nothing else."""
    core.expensive_limiter.history.clear()
    core.global_expensive_limiter.history.clear()
    monkeypatch.setattr(core.global_expensive_limiter, "requests_limit", 5)
    monkeypatch.setattr(core.expensive_limiter, "requests_limit", 10_000)
    yield
    core.expensive_limiter.history.clear()
    core.global_expensive_limiter.history.clear()


def _ask(c, ip: str, headers: dict | None = None):
    """An expensive route, refused by validation (422) before any work: cheap to count."""
    return c.post("/ask", json={}, headers={"X-Forwarded-For": ip, **(headers or {})})


def test_the_global_ceiling_holds_across_client_addresses(small_global_ceiling):
    c = _client()
    codes = [_ask(c, f"10.0.0.{i}").status_code for i in range(1, 8)]
    assert codes[:5] == [422] * 5, codes        # five addresses, each well under its own limit
    assert codes[5:] == [429] * 2, codes        # the sixth and seventh are held by the ceiling
    r = _ask(c, "10.0.0.200")
    assert r.status_code == 429 and r.headers.get("Retry-After") == "60"
    assert "ceiling" in r.json()["detail"].lower() or "requests" in r.json()["detail"].lower()


def test_a_request_with_the_write_key_is_not_held_by_the_global_counter(small_global_ceiling):
    c = _client()
    for i in range(5):
        assert _ask(c, f"10.0.1.{i}").status_code == 422
    assert _ask(c, "10.0.1.99").status_code == 429
    assert _ask(c, "10.0.1.99", KEY).status_code == 422, "the operator's own work was held"
    assert _ask(c, "10.0.1.99", {"X-API-Key": "not-the-key"}).status_code == 429


def test_the_general_routes_are_not_counted_in_the_global_ceiling(small_global_ceiling):
    c = _client()
    for i in range(5):
        _ask(c, f"10.0.2.{i}")
    # The ceiling is spent, and a plain read is still a plain read.
    r = c.get("/user-scenarios/usr-nobody-here/prisma", headers={"X-Forwarded-For": "10.0.2.50"})
    assert r.status_code != 429


def test_the_ceiling_is_a_setting_with_a_default_above_the_per_address_limit():
    assert core.RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN == 120
    assert core.global_expensive_limiter.requests_limit == core.RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN
    assert core.global_expensive_limiter.window_seconds == 60
    assert core.RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN > core.RATE_LIMIT_EXPENSIVE_PER_MIN
