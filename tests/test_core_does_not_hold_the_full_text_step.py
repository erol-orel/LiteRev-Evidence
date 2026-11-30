"""CORE's API does not hold the full-text step (api/pipeline.py, 30 November 2026).

With the search's key, CORE's API answered HTTP 500 to every request, and 429 once its budget
was spent; the full-text step waited out each 429 ten seconds at a time, three times per paper,
behind a 30 s timeout, and the background backfill of the full texts never looked for read about
one paper a minute.

What this file pins: CORE is asked with a short timeout, one retry and no wait on a 429; after
CORE_BREAKER_FAILS calls in a row without an answer it is left out for CORE_BREAKER_PAUSE_S, for
every worker, then asked again once; an answer closes the breaker; and a paper CORE could not be
asked about stays `unanswered` (it waits and is asked again, never read from its abstract on
CORE's silence). The other services keep their three tries and their wait on a 429.
"""
from __future__ import annotations

import types

import pytest

pytest.importorskip("fastapi")

from api import pipeline as P
from conftest import patch_app

DOI = "10.1000/xyz"


class _Answer:
    def __init__(self, status: int, body=None):
        self.status_code, self._body, self.headers = status, body or {}, {}

    def json(self):
        return self._body


@pytest.fixture
def core(monkeypatch):
    """CORE's API answering `state["status"]`; every call recorded with its keywords."""
    monkeypatch.setenv("CORE_API_KEY", "core-test-key-0123456789")
    state = {"status": 500, "calls": []}

    def fake_get(url, params=None, timeout=20, headers=None, **kw):
        state["calls"].append({"url": str(url), "timeout": timeout, **kw})
        return None if state["status"] is None else _Answer(state["status"], {"results": []})
    patch_app(monkeypatch, "_ft_get", fake_get)
    return state


def test_core_is_asked_briefly_once_retried_and_never_waited_out(core):
    assert P._core_fulltext("x:1", DOI) == (None, "core_api:http_500")
    call = core["calls"][0]
    assert call["timeout"] == P.CORE_FULLTEXT_TIMEOUT_S == 10.0
    assert call["attempts"] == 2 and call["wait_on_429"] is False


def test_after_three_silences_core_is_left_out_for_every_worker_then_asked_once(core):
    for _ in range(P.CORE_BREAKER_FAILS):
        assert P._core_fulltext("x:1", DOI)[1] == "core_api:http_500"
    assert P.core_paused()
    asked = len(core["calls"])
    assert P._core_fulltext("core:12345", None) == (None, "core_api:paused")
    assert len(core["calls"]) == asked, "left out: not asked"
    assert P.fulltext_unanswered(["core_api:paused"]) == ["core_api:paused"], "the paper waits, as for a silence"
    # The pause over, CORE is asked once; a new silence leaves it out again at once.
    P._core_breaker["paused_until"] = 0.0
    core["status"] = None
    assert P._core_fulltext("x:1", DOI) == (None, "core_api:no_answer")
    assert len(core["calls"]) == asked + 1 and P.core_paused()
    # An answer, even "not known here", closes it.
    P._core_breaker["paused_until"] = 0.0
    core["status"] = 404
    assert P._core_fulltext("x:1", DOI) == (None, "core_api:http_404")
    assert not P.core_paused() and P._core_breaker["fails"] == 0


def test_a_429_counts_as_a_silence(core):
    core["status"] = 429
    for _ in range(P.CORE_BREAKER_FAILS):
        P._core_fulltext("x:1", DOI)
    assert P.core_paused()


def test_a_paper_without_an_identifier_does_not_touch_the_breaker(core):
    assert P._core_fulltext("x:1", "") == (None, "core_api:no_identifier")
    assert core["calls"] == [] and P._core_breaker["fails"] == 0


def test_the_http_helper_returns_a_429_at_once_when_told(monkeypatch):
    import requests
    slept: list = []
    gets: list = []
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))

    def fake(url, params=None, timeout=None, headers=None):
        gets.append(url)
        return types.SimpleNamespace(status_code=429, headers={"Retry-After": "10"})
    monkeypatch.setattr(requests, "get", fake)
    r = P._ft_get("https://api.core.ac.uk/v3/works/1", attempts=2, wait_on_429=False)
    assert r.status_code == 429 and gets == ["https://api.core.ac.uk/v3/works/1"] and slept == []
    # The other services keep their three tries, each 429 waited out.
    gets.clear()
    assert P._ft_get("https://api.unpaywall.org/v2/x") is None
    assert len(gets) == 3 and slept == [10.0, 10.0, 10.0]


def test_a_timeout_is_tried_twice_then_none(monkeypatch):
    import requests
    gets: list = []
    monkeypatch.setattr("time.sleep", lambda s: None)

    def fake(url, params=None, timeout=None, headers=None):
        gets.append(timeout)
        raise requests.Timeout("slow")
    monkeypatch.setattr(requests, "get", fake)
    assert P._ft_get("https://api.core.ac.uk/v3/works/1", timeout=10.0, attempts=2, wait_on_429=False) is None
    assert gets == [10.0, 10.0]
