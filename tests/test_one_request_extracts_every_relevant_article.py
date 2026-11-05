"""One request extracts every relevant article (ISS, November 2026).

"Why do I often have to ask LiteRev multiple times to extract data from the articles? It
seems to leave out some articles in the initial extraction and only retrieve them after I
ask again." A run lived in memory and ended for good at the first thing that stopped it: the
daily cost ceiling, a streak of provider failures, an API restart (every merge deploys), or
its list read to the end with papers failed (each is called once per job, the cost rule).
What was left waited for a second click, and the panel said "start it again".

A request made with the button is now written on the scenario and carried to its end: when a
job ends with articles left, the record says why and when it resumes, and the background
worker starts it again then. These tests hold:

- a run the ceiling stops keeps its request, due at the next midnight in Geneva, and the
  resume reads the rest, then clears it;
- a paper that keeps failing is tried once per job, three times in all, then given up with
  its reason, and the request ends; a paper the provider never answers costs no attempt and
  makes the request give up after EXTRACTION_MAX_RESUMES resumes that extract nothing;
- a request a restart cut resumes at the worker's next look; a stop ends it;
- the panel counts the failed papers by reason, and the corpus counts give the terms from
  "above the threshold" to "feed the analyses".
"""
from __future__ import annotations

import json
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")

from sqlalchemy import text

import llm_usage
import main
from api import core as C
from api import extraction as X
from conftest import WRITE_HEADERS, app_client, patch_app

SID = "usr-one-request"
IDS = list(range(9601, 9609))
ABSTRACT = ("Outbreak of avian influenza A(H5N1) in a poultry holding. Seventeen exposed persons were "
            "identified; none seroconverted. Among the staff, 7 of 7 were not vaccinated.")
CEILING = "daily LLM cost budget reached ($20.04 of $20.00 today); calls resume at midnight Geneva time"


@pytest.fixture()
def seeded(db_conn, monkeypatch):
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                    "VALUES (%s, 'Avian influenza', 'h5n1', 'boolean', '{}', TRUE)", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at) "
                    "VALUES (%s, 0.5, now())", (SID,))
        for i in IDS:
            # Settled: no open-access text, so each is read once, from its abstract.
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, is_duplicate, "
                        "project_context, fulltext_outcome) VALUES (%s, %s, %s, 2026, 'pubmed', false, "
                        "'literev', 'not_found')", (i, f"Paper {i}", ABSTRACT))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, 0.9)", (SID, i))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    X._jobs.pop(SID, None)
    yield db_conn
    X._jobs.pop(SID, None)


def _paper(kw) -> int:
    return int(json.loads(kw["messages"][1]["content"])["text"].split()[1])


def _answer():
    raw = {"ref": {"description": "d"}, "coverage": {}, "observations": [
        {"sheet": "human_exp", "group": "occupation", "covariate": "staff", "value": 7,
         "quote": "7 of 7 were not vaccinated"}]}
    msg = types.SimpleNamespace(content=json.dumps(raw))
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])


def _client(calls: list, fail=None):
    """A client that records each paper it is asked, and raises `fail(paper)` when it returns one."""
    def create(**kw):
        i = _paper(kw)
        calls.append(i)
        err = fail(i) if fail else None
        if err is not None:
            raise err
        return _answer()
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


def _wait(timeout: float = 20.0) -> None:
    t0 = time.time()
    while (X._jobs.get(SID) or {}).get("running") and time.time() - t0 < timeout:
        time.sleep(0.02)
    assert not (X._jobs.get(SID) or {}).get("running"), "the job did not end"


def _request() -> dict | None:
    return X._load_request(SID)


def _due_now() -> None:
    """Move the record's resume to the past: the clock reached it."""
    rec = _request()
    rec["resume_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    X._store_request(SID, rec)


def _clear_pauses() -> None:
    """Midnight in Geneva: the ceiling's pause of the chat roles is over."""
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    C._OPENAI_COOLDOWN_REASON[0] = (0.0, None)
    C._OPENAI_ROLE_PAUSE.clear()


def _extracted() -> set[int]:
    with main.engine.connect() as conn:
        return {int(i) for i in conn.execute(text(
            "SELECT id FROM literature_document WHERE id = ANY(:ids) AND extraction_json IS NOT NULL"),
            {"ids": IDS}).scalars()}


def test_a_run_the_daily_ceiling_stops_resumes_by_itself_after_midnight_and_reads_the_rest(seeded, monkeypatch):
    calls: list = []
    refuse_from = IDS[3]

    def ceiling(i):
        if i >= refuse_from:
            return llm_usage.LLMCostCeilingReached(CEILING, resumes_at=time.time() + 3600, spent=20.04, ceiling=20.0)
        return None
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, ceiling))
    r = app_client().post(f"/user-scenarios/{SID}/extraction/run", headers=WRITE_HEADERS)
    assert r.status_code == 200 and r.json()["status"] == "started"
    _wait()
    assert _extracted() == set(IDS[:3])
    rec = _request()
    assert rec["stop"] == "ceiling" and rec["remaining"] == 5 and not rec["gave_up"]
    assert X._request_when(rec["resume_at"]) == llm_usage.budget_resets_at(), "the next midnight in Geneva"
    st = X.extraction_status(SID)
    assert st["request"]["stop"] == "ceiling" and st["n_pending"] == 5
    assert st["n_failing"] == 0 and st["failure_kinds"] == {}, "a refusal by the ceiling is not the papers' failure"
    # Before midnight: nothing is started, nothing is paid.
    n = len(calls)
    assert X.resume_requested_extractions(force=True)["waiting"] == 1
    assert len(calls) == n and not (X._jobs.get(SID) or {}).get("running")
    # After midnight: the worker resumes it, the rest is read, and the request is done.
    _clear_pauses()
    _due_now()
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls))
    assert X.resume_requested_extractions(force=True)["started"] == 1
    _wait()
    assert _extracted() == set(IDS)
    assert _request() is None and X.extraction_status(SID)["request"] is None


def test_a_paper_that_keeps_failing_is_retried_three_times_in_all_then_listed_with_its_reason(seeded, monkeypatch):
    calls: list = []
    bad = IDS[2]

    def unreadable(i):
        return ValueError("Expecting value: line 1 column 1 (char 0)") if i == bad else None
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, unreadable))
    assert X.start_extraction(SID, "Avian influenza", persist="new")["status"] == "started"
    _wait()
    assert calls.count(bad) == 1, "once per job, the cost rule"
    rec = _request()
    assert rec["stop"] == "failures" and rec["remaining"] == 1
    st = X.extraction_status(SID)
    assert st["n_failing"] == 1 and st["failure_kinds"] == {"unreadable": 1}
    for expected_calls in (2, 3):
        _due_now()
        assert X.resume_requested_extractions(force=True)["started"] == 1
        _wait()
        assert calls.count(bad) == expected_calls
    # Three attempts spent: given up, so nothing is left for the request, which ends.
    assert _request() is None
    st = X.extraction_status(SID)
    assert st["n_given_up"] == 1 and st["n_failing"] == 0 and st["failure_kinds"] == {"unreadable": 1}
    assert st["n_extracted"] == len(IDS) - 1
    rows = main.list_scenario_extraction_articles(SID)["articles"]
    failed = [a for a in rows if a["id"] == bad][0]
    assert failed["error_kind"] == "unreadable" and "Expecting value" in failed["error"]
    assert all(a["error_kind"] is None for a in rows if a["id"] != bad)
    # Nothing more is paid by itself.
    assert X.resume_requested_extractions(force=True)["started"] == 0 and calls.count(bad) == 3


def test_a_provider_that_never_answers_costs_no_attempt_and_the_request_gives_up(seeded, monkeypatch):
    calls: list = []

    class InternalServerError(Exception):
        status_code = 500
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, lambda i: InternalServerError("Error code: 500")))
    assert X.start_extraction(SID, "Avian influenza", persist="new")["status"] == "started"
    _wait()
    rec = _request()
    assert rec["stop"] == "provider" and rec["remaining"] == len(IDS)
    assert X.extraction_status(SID)["failure_kinds"] == {"unavailable": llm_usage.TRANSIENT_STREAK_LIMIT}
    waits = [X._request_when(rec["resume_at"])]
    for k in range(X.EXTRACTION_MAX_RESUMES):
        _clear_pauses()
        _due_now()
        assert X.resume_requested_extractions(force=True)["started"] == 1, k
        _wait()
        rec = _request()
        if k < X.EXTRACTION_MAX_RESUMES - 1:
            waits.append(X._request_when(rec["resume_at"]))
    assert rec["gave_up"] and rec["resume_at"] is None and rec["resumes"] == X.EXTRACTION_MAX_RESUMES
    n = len(calls)
    assert X.resume_requested_extractions(force=True)["started"] == 0 and len(calls) == n
    # Each wait doubles: 5, 10, 20, 40 minutes after the stop.
    gaps = [(w - datetime.now(timezone.utc)).total_seconds() for w in waits]
    assert all(b > a for a, b in zip(gaps, gaps[1:], strict=False)), gaps
    with main.engine.connect() as conn:
        assert conn.execute(text("SELECT MAX(COALESCE(extraction_attempts, 0)) FROM literature_document "
                                      "WHERE id = ANY(:ids)"), {"ids": IDS}).scalar() == 0, "no attempt charged"
    # A click starts it over.
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls))
    assert X.start_extraction(SID, "Avian influenza", persist="new")["status"] == "started"
    _wait()
    assert _extracted() == set(IDS) and _request() is None


def test_a_request_a_restart_cut_resumes_at_the_next_look_and_a_stop_ends_it(seeded, monkeypatch):
    calls: list = []
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls))
    # The record a run in flight leaves when the process dies: no stop, no date, no job.
    X._record_request(SID, {"disease_hint": "Avian influenza", "fetch_first": True}, "new")
    X._mark_extraction(SID, "start")
    st = X.extraction_status(SID)
    assert st["interrupted"] and st["request"]["stop"] is None
    assert X.resume_requested_extractions(force=True)["started"] == 1
    _wait()
    assert _extracted() == set(IDS) and _request() is None

    # A stop clears the request: nothing resumes it.
    with main.engine.begin() as conn:
        conn.execute(text("UPDATE literature_document SET extraction_json = NULL WHERE id = ANY(:ids)"),
                     {"ids": IDS})
    X._record_request(SID, {"disease_hint": "Avian influenza"}, "new", "failures")
    client = app_client()
    r = client.post(f"/user-scenarios/{SID}/extraction/stop", headers=WRITE_HEADERS)
    assert r.status_code == 200 and r.json()["status"] == "stopped"
    assert client.post(f"/user-scenarios/{SID}/extraction/stop").status_code in (401, 403)
    assert _request() is None
    n = len(calls)
    assert X.resume_requested_extractions(force=True)["requests"] == 0 and len(calls) == n


def test_a_stopped_job_claims_no_further_article(seeded, monkeypatch):
    calls: list = []

    def stop_after_the_first(i):
        if len(calls) == 1:
            X.stop_extraction(SID)
        return None
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, stop_after_the_first))
    assert X.start_extraction(SID, "Avian influenza", persist="new")["status"] == "started"
    _wait()
    assert calls == [IDS[0]] and _extracted() == {IDS[0]}
    assert X._jobs[SID]["stopped"] == "cancelled" and _request() is None


def test_a_paused_start_keeps_the_request_and_says_when_it_starts(seeded, monkeypatch):
    C._pause_openai_roles(llm_usage.CHAT_ROLES, 3600, f"calls refused: {CEILING}")
    r = app_client().post(f"/user-scenarios/{SID}/extraction/run", headers=WRITE_HEADERS).json()
    assert r["status"] == "paused" and r["request"]["stop"] == "ceiling"
    assert X._request_when(r["request"]["resume_at"]) == llm_usage.budget_resets_at()
    # A capped run is not carried: resuming it batch after batch would lift the cap.
    _clear_pauses()
    X._store_request(SID, None)
    calls: list = []
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls))
    assert X.start_extraction(SID, "Avian influenza", max_articles=2, persist="new")["status"] == "started"
    _wait()
    assert len(calls) == 2 and _request() is None
    monkeypatch.setattr(X, "EXTRACTION_MAX_ARTICLES", 3)
    assert not X._persistable({"max_articles": 0, "only_ids": None})


def test_the_reason_of_a_failure_is_its_kind_and_redacted_words():
    class APITimeoutError(Exception):
        pass

    class ReadTimeout(Exception):
        pass
    try:
        raise ReadTimeout("read")
    except ReadTimeout as cause:
        timed_out = APITimeoutError("Request timed out.")
        timed_out.__cause__ = cause
    assert X.failure_kind(timed_out) == "timeout"
    assert X.failure_kind(X.ExtractionCutTwice("cut")) == "cut_twice"
    assert X.failure_kind(llm_usage.LLMProviderDeclined("Claude declined the request")) == "declined"
    assert X.failure_kind(ValueError("not json")) == "unreadable"
    assert X.failure_kind(RuntimeError("boom")) == "error"
    words = X.failure_text(RuntimeError("GET https://api.openalex.org/works?api_key=sk-abcdefghijklmnopqrstuvwxyz0123456789"))
    assert words.startswith("error: ") and "sk-abcdefghijklmnopqrstuvwxyz0123456789" not in words


def test_the_ceilings_words_name_the_llm_budget_and_old_ones_still_read_as_it():
    said = llm_usage.cost_ceiling_message(20.04, 20.0)
    assert "OpenAI" not in said and said.startswith(llm_usage.COST_CEILING_MARKER)
    assert llm_usage.is_cost_ceiling_reason(f"calls refused: {said}")
    assert llm_usage.is_cost_ceiling_reason("calls refused: daily OpenAI budget reached ($10.10 of $10.00 today)")
    # The token budget's refusal is not the ceiling's.
    assert not llm_usage.is_cost_ceiling_reason("calls refused: daily LLM budget reached (9/9 tokens today)")
    assert X._stop_of(f"calls refused: {said}") == "ceiling"


@pytest.mark.parametrize("cross_encoder", [False, True])
def test_the_corpus_counts_say_how_above_the_threshold_becomes_what_feeds_the_analyses(seeded, monkeypatch,
                                                                                         cross_encoder):
    """relevant = above_threshold - above_excluded - above_rerank_cut + included_below."""
    patch_app(monkeypatch, "cross_encoder_enabled", lambda: cross_encoder)
    with seeded.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET rerank_threshold = 0.4 WHERE scenario_id = %s", (SID,))
        # Two excluded above the threshold, one included below it, one included above it, one
        # under the cross-encoder's cut, one excluded below it (in no term), one duplicate.
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded' WHERE scenario_id = %s "
                    "AND document_id = ANY(%s)", (SID, IDS[:2]))
        cur.execute("UPDATE article_scenarios SET screening_status = 'included', similarity_score = 0.2 "
                    "WHERE scenario_id = %s AND document_id = %s", (SID, IDS[2]))
        cur.execute("UPDATE article_scenarios SET screening_status = 'included' WHERE scenario_id = %s "
                    "AND document_id = %s", (SID, IDS[3]))
        cur.execute("UPDATE article_scenarios SET rerank_score = 0.1 WHERE scenario_id = %s AND document_id = %s",
                    (SID, IDS[4]))
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded', similarity_score = 0.1 "
                    "WHERE scenario_id = %s AND document_id = %s", (SID, IDS[5]))
        cur.execute("UPDATE literature_document SET is_duplicate = TRUE WHERE id = %s", (IDS[6],))
    c = main.scenario_counts(SID)
    assert c["above_threshold"] == 5 and c["above_excluded"] == 2 and c["included_below"] == 1
    assert c["above_rerank_cut"] == (1 if cross_encoder else 0)
    assert c["relevant"] == c["above_threshold"] - c["above_excluded"] - c["above_rerank_cut"] + c["included_below"]
    assert c["relevant"] == X.extraction_status(SID)["n_relevant"], "the panel's relevant is the corpus's"
