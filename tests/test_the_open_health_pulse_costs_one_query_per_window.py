"""The keyless /health pulse costs one database round trip per window, whatever the traffic.

/health is open and outside the rate limiter (a monitor and the deploy's smoke test read it),
and each request opened a database connection: a burst of keyless requests was a burst of
connections. Every keyless request within `HEALTH_PULSE_TTL_S` of the last one is now served
the same answer; with the key, the full table is always read afresh, and an answer that failed
is never kept.
"""
import pytest

pytest.importorskip("fastapi")

from api import system


@pytest.fixture
def counted(monkeypatch):
    calls = {"pulse": 0, "full": 0}

    def fake(full):
        calls["full" if full else "pulse"] += 1
        return {"status": "ok", "database": "ok", "schema": {"ok": True}, "n": calls["pulse"]}

    monkeypatch.setattr(system, "_health_body", fake)
    monkeypatch.setattr(system, "key_is_valid", lambda k: k == "the-key")
    return calls


def test_a_burst_of_keyless_requests_reads_the_database_once(counted):
    bodies = [system.health(x_api_key=None) for _ in range(50)]
    assert counted["pulse"] == 1
    assert all(b == bodies[0] for b in bodies)


def test_a_served_copy_cannot_change_the_kept_answer(counted):
    first = system.health(x_api_key=None)
    first["schema"]["ok"] = False
    assert system.health(x_api_key=None)["schema"]["ok"] is True


def test_the_window_ends(counted, monkeypatch):
    system.health(x_api_key=None)
    monkeypatch.setattr(system, "HEALTH_PULSE_TTL_S", 0.0)
    system.health(x_api_key=None)
    assert counted["pulse"] == 2


def test_the_key_always_reads_afresh(counted):
    for _ in range(3):
        system.health(x_api_key="the-key")
    assert counted["full"] == 3 and counted["pulse"] == 0


def test_a_failed_answer_is_not_kept(monkeypatch):
    monkeypatch.setattr(system, "key_is_valid", lambda k: False)

    def down(full):
        raise RuntimeError("database down")

    monkeypatch.setattr(system, "_health_body", down)
    with pytest.raises(RuntimeError):
        system.health(x_api_key=None)
    assert system._PULSE_CACHE["value"] is None
