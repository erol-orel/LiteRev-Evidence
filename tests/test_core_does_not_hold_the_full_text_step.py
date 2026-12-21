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


# ── While CORE is down, its silence does not hold a paper the others answered for ─

def _outcome(monkeypatch, row, reasons):
    """The outcome `_fetch_and_store_fulltext` writes when the services answer `reasons`."""
    seen: dict = {}
    patch_app(monkeypatch, "_fulltext_of", lambda r, accept=None: (None, None, list(reasons)))
    patch_app(monkeypatch, "_stamp_fulltext_check",
              lambda doc_id, error=False, outcome=None, refused_reason=None: seen.update(outcome=outcome, error=error))
    P._fetch_and_store_fulltext(row)
    return seen["outcome"]


def test_while_core_is_down_a_paper_with_a_doi_is_settled_without_it(monkeypatch):
    paper = {"id": 1, "doi": "10.1000/xyz", "external_id": "W123"}
    others = ["unpaywall:not_oa(is_oa=False)", "openalex:not_oa(is_oa=False)"]
    # CORE silent, its breaker still closed: the paper waits, as before.
    assert _outcome(monkeypatch, paper, others + ["core_api:http_500"]) == "error"
    # CORE held back for its budget reserve only (it answers): the paper waits for it.
    P._core_breaker.update(fails=0, paused_until=float("inf"))
    assert _outcome(monkeypatch, paper, others + ["core_api:paused"]) == "error"
    # CORE left out on its silences: the others answered, the paper has a DOI: settled, none found.
    P._core_breaker.update(fails=P.CORE_BREAKER_FAILS, paused_until=float("inf"))
    assert _outcome(monkeypatch, paper, others + ["core_api:paused"]) == "not_found"
    # A CORE record keeps waiting: only CORE holds its text.
    assert _outcome(monkeypatch, {"id": 2, "doi": "10.1000/abc", "external_id": "core:77"},
                    others + ["core_api:paused"]) == "error"
    # Without a DOI, too.
    assert _outcome(monkeypatch, {"id": 3, "doi": None, "external_id": "s2:abc"}, others + ["core_api:paused"]) == "error"
    # Another service silent as well: the paper waits for it.
    assert _outcome(monkeypatch, paper, ["unpaywall:no_answer", "core_api:paused"]) == "error"
    assert P.core_silence_ignored([], paper) is False


# ── The retry time a service names, in every form ─────────────────────────────

def test_the_retry_time_is_read_in_seconds_as_a_date_and_as_cores_instant():
    from datetime import datetime, timezone
    now = datetime(2026, 11, 30, 12, 49, 16, tzinfo=timezone.utc)
    assert P.retry_after_seconds({"Retry-After": "30"}, now) == 30.0
    assert P.retry_after_seconds({"Retry-After": "Mon, 30 Nov 2026 12:49:46 GMT"}, now) == 30.0
    assert P.retry_after_seconds({"X-RateLimit-Retry-After": "2026-11-30T12:49:42+0000"}, now) == 26.0
    assert P.retry_after_seconds({"x-ratelimit-retry-after": "2026-11-30T12:00:00+0000"}, now) == 0.0
    assert P.retry_after_seconds({"X-RateLimit-Retry-After": "soon"}, now) is None
    assert P.retry_after_seconds({}, now) is None and P.retry_after_seconds(None, now) is None


# ── What CORE says, and its budget ───────────────────────────────────────────

class _Said:
    def __init__(self, status, body=None, headers=None, text=""):
        self.status_code, self._body, self.headers, self.text = status, body, headers or {}, text

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


def test_cores_own_words_tell_its_outage_from_a_refused_query(monkeypatch):
    monkeypatch.setenv("CORE_API_KEY", "core-test-key-0123456789")
    down = _Said(500, {"message": "Azure search failed with status code: 503. Error context: Reduce the rate"})
    assert P.core_error_text(down).startswith("HTTP 500: Azure search failed with status code: 503")
    refused = _Said(500, {"message": "Azure search failed with status code: 400. bad query"})
    assert "status code: 400" in P.core_error_text(refused)
    assert P.core_error_text(_Said(502, None, text="<html>Bad gateway</html>")) == "HTTP 502: <html>Bad gateway</html>"
    leaky = _Said(429, {"message": "limit for core-test-key-0123456789"})
    assert "core-test-key-0123456789" not in P.core_error_text(leaky)
    assert len(P.core_error_text(_Said(500, {"message": "x" * 900}))) <= 200


def test_the_full_text_step_leaves_half_of_cores_budget_to_the_searches(core):
    from datetime import datetime, timedelta, timezone
    at = (datetime.now(timezone.utc) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S+0000")
    plenty = _Said(200, {"results": []}, {"X-RateLimit-Limit": "150", "X-RateLimit-Remaining": "120"})
    P._core_budget_note(plenty)
    assert not P.core_paused()
    low = _Said(200, {"results": []}, {"X-RateLimit-Limit": "150", "X-RateLimit-Remaining": "60",
                                        "X-RateLimit-Retry-After": at})
    P._core_budget_note(low, now=0.0)
    assert 590 <= P._core_breaker["paused_until"] <= 610, "until the instant CORE names"
    assert P.core_paused(now=1.0) and not P.core_down(now=1.0), "held for its reserve, not down"
    P.core_breaker_reset()
    P._core_budget_note(_Said(200, {}, {"X-RateLimit-Limit": "x"}))
    assert not P.core_paused(), "headers it cannot read change nothing"


# ── The search's CORE source ─────────────────────────────────────────────────

@pytest.fixture
def core_search(monkeypatch):
    """CORE's search API: `state["hits"]` records for any query, or `state["status"]` with its
    body; every request recorded; no sleep."""
    import requests
    import time as _time
    state = {"hits": 0, "status": 200, "body": None, "headers": {}, "sent": [], "slept": []}

    def _post(url, json=None, **_kw):
        state["sent"].append(dict(json))
        if state["status"] != 200:
            return _Said(state["status"], state["body"], state["headers"])
        lo = json["offset"]
        ids = range(lo, min(lo + json["limit"], state["hits"]))
        return _Said(200, {"totalHits": state["hits"], "results": [
            {"id": i + 1, "title": f"Avian influenza among poultry workers, record {i + 1}",
             "abstract": "An abstract long enough to be kept by the search."} for i in ids]})

    monkeypatch.setattr(requests, "post", _post)
    monkeypatch.setenv("CORE_API_KEY", "core-test-key-0123456789")
    monkeypatch.setattr(P, "_ingest_doc_direct", lambda **kw: (int(kw["external_id"].split(":")[1]), True))
    monkeypatch.setattr(_time, "sleep", lambda s: state["slept"].append(s))
    return state


def _core_run(cap: int = 1000):
    import time as _time
    run = P.FederationRun("usr-core-once", max_results=cap, cap_strategy=cap, cap_ranked=cap,
                          pipeline_callback=lambda *_a: None, queries=P.SourceQueries(core_q="avian influenza", core_parts=[], core_native=False))
    run.deadline = _time.time() + 3600
    return run


def test_core_is_paged_to_ten_thousand_records_and_no_further(core_search):
    core_search["hits"] = 12_000
    run = _core_run(cap=20_000)
    assert run.run_fetcher(P._fetch_core) == ("core", 10_000)
    assert max(s["offset"] for s in core_search["sent"]) == 9_900
    assert not run.fetcher_errors, "the source read what CORE pages, it did not fail"


def test_a_failed_search_says_what_core_said(core_search):
    core_search.update(status=500, body={"message": "Azure search failed with status code: 503. Reduce the rate"})
    run = _core_run()
    run.run_fetcher(P._fetch_core)
    assert "Azure search failed with status code: 503" in run.fetcher_errors["_fetch_core"]
    assert len(core_search["sent"]) == P.FETCH_RETRY_ATTEMPTS, "a 500 is retried while CORE is not known down"
    # Known down: one try, no minute of retries.
    core_search["sent"].clear()
    P._core_breaker["paused_until"] = float("inf")
    run = _core_run()
    run.run_fetcher(P._fetch_core)
    assert len(core_search["sent"]) == 1 and "_fetch_core" in run.fetcher_errors


def test_a_429_on_the_servers_key_is_waited_out_as_core_says(core_search):
    from datetime import datetime, timedelta, timezone
    at = (datetime.now(timezone.utc) + timedelta(seconds=40)).strftime("%Y-%m-%dT%H:%M:%S+0000")
    core_search.update(status=429, body=None, headers={"X-RateLimit-Retry-After": at})
    run = _core_run()
    run.run_fetcher(P._fetch_core)
    reason = run.fetcher_errors["_fetch_core"]
    assert "malgré la clé" in reason and "une clé d'API la relèverait" not in reason, reason
    assert core_search["slept"] and core_search["slept"][0] >= 38, "CORE's instant, not a guess of two seconds"


# ── CORE, watched ────────────────────────────────────────────────────────────

def test_the_probe_names_cores_state_in_its_own_words(monkeypatch):
    import requests
    from api import sources as S
    monkeypatch.delenv("CORE_API_KEY", raising=False)
    assert S.probe_core()["state"] == "no_key"
    monkeypatch.setenv("CORE_API_KEY", "core-test-key-0123456789")
    answers = {"r": _Said(200, {"totalHits": 4242})}
    monkeypatch.setattr(requests, "get", lambda *a, **k: answers["r"])
    assert S.probe_core() == {"state": "up", "http": 200, "ms": S.probe_core()["ms"], "said": "4242 records for 'influenza'"}
    answers["r"] = _Said(500, {"message": "Azure search failed with status code: 503."})
    got = S.probe_core()
    assert got["state"] == "down" and got["said"] == "HTTP 500: Azure search failed with status code: 503."
    answers["r"] = _Said(429, {})
    assert S.probe_core()["state"] == "limited"


def test_the_health_report_probes_core_with_its_key_or_names_it_unprobed(monkeypatch):
    import requests
    from api import sources as S

    class _Ok:
        status_code, reason, headers = 200, "OK", {}

        @staticmethod
        def json():
            return {"totalHits": 7}
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Ok())
    monkeypatch.setattr(S, "_ncbi_get", lambda url, params, timeout=12, use_key=True: _Ok())
    monkeypatch.delenv("CORE_API_KEY", raising=False)
    out = S.sources_health("avian influenza", timeout=1)
    assert "CORE" in out["not_probed"] and "CORE" not in out["probed"]
    monkeypatch.setenv("CORE_API_KEY", "core-test-key-0123456789")
    out = S.sources_health("avian influenza", timeout=1)
    assert "CORE" in out["probed"] and "CORE" not in out["not_probed"]
    assert "watched" in out and out["core_left_out_of_full_texts"] is False


def test_the_worker_checks_core(monkeypatch):
    import inspect
    from api import schema_boot as SB
    assert "watch_core()" in inspect.getsource(SB._enrichment_cycle)
    assert SB._ensure_source_health_table in SB.STARTUP_SCHEMA


def test_an_outage_that_lasts_is_emailed_once_and_so_is_its_end(db_conn, monkeypatch):
    from api import alerts as A
    from api import sources as S
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM source_health WHERE source = 'core'")
    sent: list = []
    monkeypatch.setenv("SOURCES_WATCH_EMAIL", "owner@example.org")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.org")
    monkeypatch.setattr(A, "_send_email_smtp", lambda host, user, pw, to, subject, html, body, **kw:
                        sent.append((to, subject, body)))

    def down():
        return {"state": "down", "http": 500, "ms": 600, "said": "HTTP 500: Azure search failed with status code: 503."}

    def up():
        return {"state": "up", "http": 200, "ms": 300, "said": "4242 records for 'influenza'"}
    try:
        assert S.watch_core(force=True, probe=down)["state"] == "down"
        assert sent == [], "an outage of a moment is not emailed"
        with db_conn.cursor() as cur:
            cur.execute("UPDATE source_health SET since = NOW() - interval '7 hours' WHERE source = 'core'")
        S.watch_core(force=True, probe=down)
        assert len(sent) == 1 and sent[0][0] == "owner@example.org"
        assert "CORE has not answered" in sent[0][1] and "Azure search failed" in sent[0][2]
        S.watch_core(force=True, probe=down)
        assert len(sent) == 1, "once per outage"
        row = S.source_health_rows()[0]
        assert row["state"] == "down" and row["alerted_at"] and row["last_http"] == 500
        S.watch_core(force=True, probe=up)
        assert len(sent) == 2 and "CORE answers again" in sent[1][1]
        row = S.source_health_rows()[0]
        assert row["state"] == "up" and row["alerted_at"] is None and row["last_ok_at"]
        assert S.watch_core(probe=down) == {}, "one check an hour"
        # Without an address, nothing is sent and the state is still kept.
        monkeypatch.delenv("SOURCES_WATCH_EMAIL")
        with db_conn.cursor() as cur:
            cur.execute("UPDATE source_health SET state = 'down', since = NOW() - interval '7 hours' WHERE source = 'core'")
        S.watch_core(force=True, probe=down)
        assert len(sent) == 2 and S.source_health_rows()[0]["alerted_at"] is None
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM source_health WHERE source = 'core'")


def test_the_deploy_installs_cores_key_and_moves_it_out_of_the_stale_file():
    import pathlib
    import re
    text = (pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    step = text[text.index("- name: Install the API keys kept in this environment"):text.index("- name: Deploy via SSH")]
    assert "R1_CORE_API_KEY: ${{ secrets.CORE_API_KEY }}" in step
    assert re.search(r"^\s*pick CORE_API_KEY R1_CORE_API_KEY R2_CORE_KEY R3_CORE_API_KEY_VAR\s*$", step, re.M)
    assert 'grep -m1 "^CORE_API_KEY=" /opt/literev-api/secrets.env >> "$f"' in step
    assert "W1_SOURCES_WATCH_EMAIL_VAR: ${{ vars.SOURCES_WATCH_EMAIL }}" in step


def test_the_deploy_installs_the_mail_password_from_a_secret_and_moves_the_mail_settings():
    import pathlib
    import re
    text = (pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    step = text[text.index("- name: Install the API keys kept in this environment"):text.index("- name: Deploy via SSH")]
    assert "M1_SMTP_PASS: ${{ secrets.SMTP_PASS }}" in step and "vars.SMTP_PASS" not in step
    assert re.search(r"^\s*pick SMTP_PASS M1_SMTP_PASS M2_SMTP_PASSWORD\s*$", step, re.M)
    assert "for name in SMTP_HOST SMTP_USER SMTP_PASS SMTP_PORT SMTP_SECURITY; do" in step
    # Written before the settings are copied: a password from the environment wins.
    assert step.index('echo "$name: written to $f"') < step.index("for name in SMTP_HOST SMTP_USER")
