"""An article without a similarity score counts 0 at the gate: it stays out of the
relevant set until something scores it. The rule is fine; the scorer had holes.

- the OpenAI fallback stopped at 200 batches of 100, so past 20,000 not-yet-embedded
  articles the rest stayed unscored, with a log line as the only trace;
- the first failed batch broke the loop, so one transient error left the rest unscored;
- during the 300-second OpenAI cooldown the fallback did not run at all, silently;
- the automatic scoring ran once per process: after one "done", articles linked or
  embedded later stayed unscored until a pipeline run, a restart or a manual recompute.

Each is pinned here against a real database, with a fake embedding model. These
fixtures have no pgvector, so the fast path fails and is reported; the fallback, which
needs none, runs on its own, which is also what it now does in that case.
"""
import time

import pytest

pytest.importorskip("fastapi")

import main
from api import relevance as R

SID = "usr-noholes-0001"


class _D:
    def __init__(self, embedding, index):
        self.embedding, self.index = embedding, index


class _Resp:
    def __init__(self, data):
        self.data = data


def _fake_openai(calls, fail_on=(), always_fail=False, quota=False, error=None, query_error=None):
    """Query embedding = (1, 0); every article = (0.6, 0.8), so every score is 0.6.
    `fail_on`: the numbers (1-based) of the article batches that raise; `error`, what they
    raise; `query_error`, what the query embedding raises."""
    class _Embeddings:
        def create(self, model=None, input=None, **kw):
            if isinstance(input, str):
                if query_error is not None:
                    raise query_error
                return _Resp([_D([1.0, 0.0], 0)])
            calls.append(list(input))
            if always_fail or len(calls) in fail_on:
                if error is not None:
                    raise error
                raise RuntimeError("insufficient_quota" if quota else "upstream hiccup")
            return _Resp([_D([0.6, 0.8], i) for i in range(len(input))])

    class _Client:
        def __init__(self, *a, **k):
            self.embeddings = _Embeddings()
    return _Client


@pytest.fixture()
def corpus(db_conn, monkeypatch, engine):
    """`n` articles with an abstract, plus one without any usable text, all unscored."""
    scheduled: list = []
    monkeypatch.setattr(R, "_schedule_autoscore", lambda sid, delay: scheduled.append((sid, delay)))
    monkeypatch.setattr(R, "_AUTOSCORE", {})
    monkeypatch.setattr(R, "_RERANK_JOBS", {})
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")         # the fake model below answers
    # The cooldown is a one-element list shared by every module: saved and restored by
    # hand (monkeypatch.setitem only knows mappings).
    cooldown = main.core._OPENAI_QUOTA_COOLDOWN_UNTIL
    saved_cooldown = cooldown[0]
    cooldown[0] = 0.0

    def _make(n: int):
        with db_conn.cursor() as cur:
            # A corpus of its own each time: what an earlier call of the same test made goes.
            cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
            cur.execute("DELETE FROM literature_document WHERE id BETWEEN 1 AND 9999")
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
            cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
            # The question's vector is kept between passes (WP-08, `scenario_score_pass`): one
            # left by the previous test would spare the query embedding a test refuses.
            cur.execute("SELECT to_regclass('scenario_score_pass') IS NOT NULL")
            if cur.fetchone()[0]:
                cur.execute("DELETE FROM scenario_score_pass WHERE scenario_id = %s", (SID,))
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                        "VALUES (%s, 'No holes', 'avian influenza', 'boolean', '{}')", (SID,))
            cur.executemany("INSERT INTO literature_document (id, title, abstract, source, project_context)"
                            " VALUES (%s, %s, %s, 'pubmed', 'literev')",
                            [(i, f"Article {i}", "an abstract long enough to be scored") for i in range(1, n + 1)])
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context)"
                        " VALUES (9999, 'Tiny', NULL, 'pubmed', 'literev')")
            cur.executemany("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, %s)",
                            [(SID, i) for i in list(range(1, n + 1)) + [9999]])
        return db_conn

    yield _make, scheduled
    cooldown[0] = saved_cooldown
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))


def _unscored(conn) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = %s"
                    " AND similarity_score IS NULL AND document_id <> 9999", (SID,))
        return cur.fetchone()[0]


def test_the_fallback_has_no_ceiling_any_more(corpus, monkeypatch):
    """200 batches was the old ceiling. 203 batches of one article all get scored."""
    make, _ = corpus
    conn = make(203)
    calls: list = []
    import llm_usage
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _fake_openai(calls))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 1)
    rep: dict = {}
    n = R._run_semantic_rerank_inline(SID, "avian influenza", report=rep)
    assert len(calls) == 203 and n == 203 and _unscored(conn) == 0
    # The record with no text at all is no longer "waiting for a score": without an abstract
    # it enters only by a reviewer's hand, so it is not counted as unscored.
    assert rep["fallback"] == 203 and rep["unscored"] == 0
    assert rep["retryable"] == 0


def test_a_failed_batch_is_skipped_and_counted_not_fatal(corpus, monkeypatch):
    make, scheduled = corpus
    conn = make(25)
    calls: list = []
    import llm_usage
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _fake_openai(calls, fail_on=(2,)))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 10)
    rep: dict = {}
    R._run_semantic_rerank_inline(SID, "avian influenza", report=rep)
    assert len(calls) == 3, "the loop stopped at the first failed batch"
    assert rep["fallback"] == 15 and rep["fallback_failed"] == 10
    assert rep["fallback_batches_failed"] == 1 and _unscored(conn) == 10
    assert rep["retryable"] == 10


def test_three_failed_batches_in_a_row_stop_the_fallback_and_say_so(corpus, monkeypatch):
    make, scheduled = corpus
    conn = make(50)
    calls: list = []
    import llm_usage
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _fake_openai(calls, always_fail=True))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 5)
    rep: dict = {}
    R._run_semantic_rerank_inline(SID, "avian influenza", report=rep)
    assert len(calls) == R._FALLBACK_MAX_STALLED == 3
    assert rep["partial"] is True and rep["partial_reason"] == "failures"
    assert rep["unscored"] == 50 and rep["retryable"] == 50 and _unscored(conn) == 50
    # ... and the automatic scoring is re-armed rather than left for a restart.
    assert scheduled and scheduled[-1][0] == SID


def test_a_pass_whose_batches_all_timed_out_keeps_the_error_for_its_reason(corpus, monkeypatch):
    """A timeout on a fallback batch sets no pause (core._pause_after_llm_error leaves it to
    the ProviderWatch) and was only logged: the pass ended with no score, no error and no
    pause, and the unranked search said "a failure the server could not identify" while the
    log held the APITimeoutError. The report now keeps it (`last_error`, without its key),
    and the reason names it."""
    import llm_usage

    class APITimeoutError(Exception):
        """Named as the SDK names it: a transient failure (llm_usage._TRANSIENT_CLASSES)."""

    secret = "sk-live-timeout-0123456789"
    make, _ = corpus
    conn = make(30)
    calls: list = []
    err = APITimeoutError(f"Request timed out (https://api.openai.com/v1/embeddings?api_key={secret})")
    assert llm_usage.is_transient_llm_error(err)
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _fake_openai(calls, always_fail=True, error=err))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 5)
    monkeypatch.setitem(main.core._OPENAI_ROLE_PAUSE, "embedding", (0.0, None))
    rep: dict = {}
    assert R._run_semantic_rerank_inline(SID, "avian influenza", report=rep) == 0
    assert len(calls) == R._FALLBACK_MAX_STALLED and rep["partial_reason"] == "failures"
    assert main.core._openai_pause_reason("embedding") is None, "a timeout pauses nothing"
    assert rep["error"] is None, "the pass was not stopped outright"
    assert rep["last_error"].startswith("APITimeoutError: Request timed out")
    assert secret not in rep["last_error"]
    out = R.empty_scoring_reason(rep, 30, "en")
    assert out["reason_code"] == "no_scores" and out["detail"] == rep["last_error"]
    assert secret not in out["reason"]
    assert _unscored(conn) == 30


def test_the_cooldown_ends_the_pass_partial_and_rearms_after_it(corpus, monkeypatch):
    """It used to skip the fallback without a word, leaving those articles at 0."""
    make, scheduled = corpus
    conn = make(8)
    calls: list = []
    import llm_usage
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _fake_openai(calls))
    main.core._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = time.time() + 120     # restored by the fixture
    rep: dict = {}
    R._run_semantic_rerank_inline(SID, "avian influenza", report=rep)
    assert calls == [], "the fallback ran during the cooldown"
    assert rep["partial"] is True and rep["partial_reason"] == "cooldown"
    assert 100 <= rep["retry_after_s"] <= 121
    assert rep["unscored"] == 8 and _unscored(conn) == 8
    assert scheduled and scheduled[-1][1] >= rep["retry_after_s"], "the retry comes before the end of the pause"
    assert R._rerank_final_entry(0, {}, rep)["status"] == "partial"


def test_a_quota_error_trips_the_cooldown_and_the_rest_waits_for_it(corpus, monkeypatch):
    make, _ = corpus
    make(30)
    calls: list = []
    import llm_usage
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _fake_openai(calls, fail_on=(1,), quota=True))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 10)
    rep: dict = {}
    R._run_semantic_rerank_inline(SID, "avian influenza", report=rep)
    assert len(calls) == 1 and rep["partial_reason"] == "cooldown"


def _charged(conn) -> dict:
    """{document_id: score_attempts} of the articles charged an attempt."""
    with conn.cursor() as cur:
        cur.execute("SELECT document_id, score_attempts FROM article_scenarios WHERE scenario_id = %s"
                    " AND (COALESCE(score_attempts, 0) > 0 OR score_failed_reason IS NOT NULL)", (SID,))
        return dict(cur.fetchall())


def _brake_refusal():
    """The admin brake's refusal, which every next batch would meet. The daily ceiling's used to
    stand here: since 29 October 2026 it never refuses an embedding (see the test after next)."""
    import llm_usage
    return llm_usage.LLMAdminPaused(f"{llm_usage.ADMIN_PAUSE_MARKER} [semantic_scoring]; "
                                    "calls resume when the brake is released")


def test_a_refusal_every_next_batch_would_meet_charges_no_article_and_ends_the_pass(corpus, monkeypatch):
    """A refusal here that every next batch would meet (it was the ten-dollar ceiling's; it is
    now the admin brake's) says nothing about its articles, yet each of them was charged an
    attempt, and so was every next batch, refused the same way, up to _FALLBACK_MAX_STALLED:
    after SCORE_MAX_ATTEMPTS such evenings, three hundred articles a pass left the automatic
    selection with no score. The pass stops at the first refusal, partial, charges nobody, and
    re-arms at the end of the pause (the next midnight at most)."""
    import llm_usage
    make, scheduled = corpus
    conn = make(40)
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        _fake_openai(calls, fail_on=(2, 3, 4), error=_brake_refusal()))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 10)
    rep: dict = {}
    R._run_semantic_rerank_inline(SID, "avian influenza", report=rep)
    assert len(calls) == 2, "the next batches were asked, refused the same way"
    assert rep["fallback"] == 10 and rep["fallback_failed"] == 10
    assert rep["partial"] is True and rep["partial_reason"] == "cooldown"
    assert _charged(conn) == {}, "a refused call was charged to the articles"
    assert llm_usage.ADMIN_PAUSE_MARKER in (main.core._openai_pause_reason("embedding") or ""), "the pause says why"
    until_midnight = max(main.core.OPENAI_SHORT_COOLDOWN_S,
                         llm_usage.budget_resets_at().timestamp() - time.time())
    assert abs(rep["retry_after_s"] - until_midnight) <= 5, "the retry waits for the end of the pause"
    assert scheduled and scheduled[-1][1] >= rep["retry_after_s"]
    assert rep["unscored"] == 30 and rep["retryable"] == 30


def test_the_scoring_pass_completes_while_the_ceiling_refuses_the_chat_calls(corpus, monkeypatch):
    """The owner's decision of 29 October 2026: no ceiling for the embeddings. Reached in the
    morning by the overnight extraction, the ceiling refused the scoring's embeddings all day,
    and its pause, common to every role, stopped the pass at its first batch: a new search was
    not scored until midnight. The pass now goes through the real metered layer to its end,
    while the chat calls stay refused."""
    import llm_usage
    make, scheduled = corpus
    conn = make(40)
    calls: list = []
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "10")
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.5)
    with pytest.raises(llm_usage.LLMCostCeilingReached) as refused:
        llm_usage.check_allowed("pico")
    main.core._pause_after_llm_error(refused.value)          # as a chat pass does after it
    fake = _fake_openai(calls)
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, purpose=None, **k: llm_usage.instrument(fake(), purpose or "semantic_scoring"))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 10)
    rep: dict = {}
    n = R._run_semantic_rerank_inline(SID, "avian influenza", report=rep)
    assert len(calls) == 4 and n == 40 and rep["fallback"] == 40
    assert rep["partial_reason"] != "cooldown" and rep["retry_after_s"] is None
    assert _unscored(conn) == 0 and _charged(conn) == {}
    assert rep["unscored"] == 0
    # The chat roles are still held, until midnight.
    assert llm_usage.COST_CEILING_MARKER in (main.core._openai_pause_reason("bulk") or "")
    assert main.core._openai_pause_reason("embedding") is None


def test_a_refused_embedding_model_pauses_the_scoring_and_not_the_chat_passes(corpus, monkeypatch):
    """A 403 or a 404 often concerns one model only (a mistyped EMBEDDING_MODEL): the scoring
    pass, an embedding writer, pauses the embedding role and stops there, partial, charging
    nobody; the chat passes (PICO, metadata, extraction), whose model answers, go on."""
    make, scheduled = corpus
    conn = make(40)
    calls: list = []

    class _ModelNotFound(Exception):
        status_code = 404
    import llm_usage
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        _fake_openai(calls, always_fail=True, error=_ModelNotFound("model not found")))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 10)
    rep: dict = {}
    R._run_semantic_rerank_inline(SID, "avian influenza", report=rep)
    assert len(calls) == 1, "the next batches were asked while the embedding model was refused"
    assert rep["partial"] is True and rep["partial_reason"] == "cooldown"
    assert rep["retry_after_s"] >= 1
    assert "configuration" in (main.core._openai_pause_reason("embedding") or "")
    assert main.core._openai_pause_reason("bulk") is None, "a refused embedding model paused the chat passes"
    assert _charged(conn) == {}


def test_a_refused_query_embedding_waits_for_the_end_of_the_pause_too(corpus, monkeypatch):
    """Refused at the query, the pass scored nothing and said so; it was re-armed after its
    usual interval, refused again each time, and stopped re-arming before the end of the pause.
    (The daily ceiling refused the query this way until 29 October 2026; the brake still does.)"""
    import llm_usage
    make, scheduled = corpus
    conn = make(5)
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _fake_openai(calls, query_error=_brake_refusal()))
    rep: dict = {}
    assert R._run_semantic_rerank_inline(SID, "avian influenza", report=rep) == 0
    assert calls == [] and rep["partial_reason"] == "query_embedding"
    assert rep["retry_after_s"] >= main.core.OPENAI_SHORT_COOLDOWN_S
    assert scheduled and scheduled[-1][1] >= rep["retry_after_s"]
    assert _charged(conn) == {}


def test_a_batch_that_fails_for_its_own_reason_is_still_charged(corpus, monkeypatch):
    """What is not an outage (here, an error the provider gave about the batch) still costs
    each article of the batch an attempt: one article whose text cannot be embedded must not
    keep its batch failing for ever."""
    import llm_usage
    make, _ = corpus
    conn = make(25)
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _fake_openai(calls, fail_on=(2,)))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 10)
    R._run_semantic_rerank_inline(SID, "avian influenza", report={})
    assert _charged(conn) == {i: 1 for i in range(11, 21)}
    assert main.core._openai_pause_reason() is None, "and it pauses nothing"


def test_the_job_status_reports_unscored_and_failures():
    entry = R._rerank_final_entry(15, {"scored": 0, "candidates": 0},
                                  {"partial": True, "partial_reason": "cooldown", "unscored": 7,
                                   "retryable": 6, "fallback_failed": 3, "changed": 2})
    assert entry["status"] == "partial"
    assert entry["unscored"] == 7 and entry["unscored_retryable"] == 6
    assert entry["cosine_failed"] == 3 and entry["cosine_changed"] == 2
    assert "7" in entry["message"]
    assert R._rerank_final_entry(15, {}, {"partial": False, "unscored": 0})["status"] == "done"
    # A refusal of the cross-encoder still reads as an error, whatever the cosine did.
    assert R._rerank_final_entry(15, {"stopped": "Cohere 401"}, {"partial": True})["status"] == "error"


def test_the_backoff_doubles_while_nothing_progresses_and_stops_rearming(monkeypatch):
    monkeypatch.setattr(R, "_AUTOSCORE", {})
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    scheduled: list = []
    monkeypatch.setattr(R, "_schedule_autoscore", lambda sid, delay: scheduled.append(delay))
    stuck = {"partial": True, "retryable": 5, "newly_scored": 0}
    for _ in range(R._AUTOSCORE_MAX_STALLS + 3):
        R._autoscore_note("x", stuck)
    base = R.AUTOSCORE_RETRY_S
    assert scheduled[:3] == [base + 1.0, 2 * base + 1.0, 4 * base + 1.0]
    assert len(scheduled) == R._AUTOSCORE_MAX_STALLS, "it went on re-arming itself for ever"
    assert max(scheduled) <= R._AUTOSCORE_MAX_RETRY_S + 1.0
    # Progress resets the interval to the minimum.
    R._autoscore_note("x", {"partial": True, "retryable": 5, "newly_scored": 4})
    assert R._AUTOSCORE["x"]["interval"] == R.AUTOSCORE_RETRY_S and R._AUTOSCORE["x"]["stalls"] == 0


def test_no_retry_is_armed_when_openai_cannot_be_called(monkeypatch):
    """Without a key (or with OPENAI_ENABLED=0) a retry cannot succeed before a restart,
    which relaunches the scoring anyway: nothing is armed, the interval still applies."""
    monkeypatch.setattr(R, "_AUTOSCORE", {})
    monkeypatch.setenv("OPENAI_API_KEY", "")
    scheduled: list = []
    monkeypatch.setattr(R, "_schedule_autoscore", lambda sid, delay: scheduled.append(delay))
    R._autoscore_note("x", {"partial": True, "retryable": 5, "newly_scored": 0})
    assert scheduled == [] and R._AUTOSCORE["x"]["not_before"] > time.time()


def test_a_pass_that_skipped_batches_is_partial_even_when_it_went_to_the_end(monkeypatch):
    monkeypatch.setattr(R, "scenario_unscored_count", lambda sid: 10)
    monkeypatch.setattr(R, "_retryable_unscored", lambda sid: 10)
    monkeypatch.setattr(R, "_autoscore_note", lambda sid, rep: None)
    rep = {"fallback_failed": 10, "partial": False, "partial_reason": None}
    R._close_scoring_report("x", rep)
    assert rep["partial"] is True and rep["partial_reason"] == "failures"
    assert R._rerank_final_entry(0, {}, rep)["status"] == "partial"


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


def test_the_automatic_scoring_rearms_while_articles_stay_unscored(corpus, monkeypatch):
    """It ran once per process: after one "done", nothing scored the articles linked
    later until a restart."""
    import threading

    import llm_usage
    make, _ = corpus
    conn = make(6)
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _fake_openai([]))
    monkeypatch.setattr(threading, "Thread", _SyncThread)
    assert R._maybe_autorerank(SID) is True
    assert R._RERANK_JOBS[SID]["status"] in ("done", "partial") and _unscored(conn) == 0
    # A new article is linked after that run (living review, a worker, a rebuild).
    with conn.cursor() as cur:
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context) VALUES (7, 'Late', "
                    "'an abstract that arrived after the first run', 'pubmed', 'literev')")
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, 7)", (SID,))
    # Not in a tight loop: the next pass waits for its interval...
    assert R._maybe_autorerank(SID) is False
    # ... and once it has elapsed, the scoring passes again instead of staying "done".
    R._AUTOSCORE[SID]["not_before"] = 0.0
    assert R._maybe_autorerank(SID) is True
    assert _unscored(conn) == 0


def test_nothing_is_launched_for_articles_no_pass_can_score(corpus, monkeypatch):
    """The article without any text stays unscored for ever: relaunching for it would be
    a job per page view."""
    import threading
    make, _ = corpus
    conn = make(0)
    launched: list = []
    monkeypatch.setattr(threading, "Thread", lambda *a, **k: launched.append(k) or _SyncThread())
    assert R._maybe_autorerank(SID) is False and launched == []
    assert R._AUTOSCORE[SID]["not_before"] > time.time()
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = %s", (SID,))
        assert cur.fetchone()[0] == 1


def test_the_unscored_count_is_the_articles_waiting_to_enter(corpus):
    """Not the duplicates, not what a reviewer already decided: only the articles a score
    would let in."""
    make, _ = corpus
    conn = make(4)
    with conn.cursor() as cur:
        cur.execute("UPDATE literature_document SET is_duplicate = TRUE WHERE id = 1")
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded' WHERE document_id = 2")
        cur.execute("UPDATE article_scenarios SET screening_status = 'included' WHERE document_id = 3")
    from api.scenario_store import scenario_unscored_count
    # Article 4 only: the record without text waits for a reviewer, not for a score.
    assert scenario_unscored_count(SID) == 1
    assert main.threshold_provenance(SID) == {"threshold_chosen": False, "unscored": 1}


# ── WP-17 (audit A3-08): a fallback batch runs its own statements, and no DDL ──
def _statements_of_a_pass(make, monkeypatch, n: int) -> list[str]:
    """Every statement `main.engine` sends during one pass over `n` articles, five per batch.
    The panel's settings are left out: they are read again whenever their cache
    (`runtime_settings.CACHE_TTL_S`) expires, in whichever pass that falls."""
    from sqlalchemy import event
    import llm_usage
    import runtime_settings
    make(n)
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _fake_openai([]))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 5)
    seen: list[str] = []

    def _on(conn, cursor, statement, parameters, context, executemany):
        if "FROM runtime_setting" not in statement:
            seen.append(statement)
    runtime_settings.reset_cache()                           # every pass reads them: the worst case
    event.listen(main.engine, "before_cursor_execute", _on)
    try:
        R._run_semantic_rerank_inline(SID, "avian influenza", report={})
    finally:
        event.remove(main.engine, "before_cursor_execute", _on)
    return seen


#: The statements of ONE fallback batch: the batch's read, the gate read before and after
#: the scores (`relevant_ids_among`), the scores (one executemany), the corpus mark
#: (`_mark_scored`: a savepoint, its upsert, its release) and the attempts cleared. Ten
#: before WP-17: `_ensure_score_columns` asked the catalogue for the attempt columns twice
#: per batch, once for the attempts noted and once for the attempts cleared (and ran an
#: ALTER on a table rebuilt without them). The columns are created at startup.
FALLBACK_BATCH_STATEMENTS = 8


def test_a_fallback_batch_runs_a_fixed_number_of_statements_and_no_ddl(corpus, monkeypatch):
    make, _ = corpus
    one, two, three = (_statements_of_a_pass(make, monkeypatch, n) for n in (5, 10, 15))
    for seen in (one, two, three):
        probes = [s[:80] for s in seen if "information_schema" in s
                  or s.lstrip().upper().startswith(("CREATE", "ALTER", "DROP"))]
        assert not probes, f"the scoring pass probed the catalogue or wrote DDL: {probes}"
    per_batch = len(two) - len(one)
    assert len(three) - len(two) == per_batch, "a batch costs the same statements as the one before"
    assert per_batch == FALLBACK_BATCH_STATEMENTS, [" ".join(s.split())[:90] for s in two]
