"""One article, one call at a time; no call for an article that stopped needing it (Cost PR C,
items D and C).

A run took its list once and read it to the end. Two runs (two scenarios sharing an article,
a run and its relaunch) each paid for the shared articles, and a run started before a rescore
or a threshold move kept paying for articles the new subset had dropped: about 55 to 65% of
the 36 hours of calls of the 28 October bill went to articles no scenario counted as relevant
afterwards.

Right before each paid call, one statement claims the article only if no live run holds it,
it is still in the scenario's relevant subset at the threshold in force, and it still needs
the read; it returns the scenario's `corpus_moved_at` in the same round trip. A run whose
subset moves stops claiming, lets its calls in flight finish, and reads the new subset in a
next generation of the same job.
"""
from __future__ import annotations

import json
import socket
import os
import threading
import types

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import extraction as X  # noqa: E402
from conftest import ensure_document_columns, patch_app  # noqa: E402

S1, S2 = "usr-one-call-a", "usr-one-call-b"
IDS = list(range(9501, 9507))
ABSTRACT = ("Outbreak of avian influenza A(H5N1) in a poultry holding. Seventeen exposed persons were "
            "identified; none seroconverted. Among the staff, 7 of 7 were not vaccinated.")


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                        # noqa: BLE001
        return False


@pytest.fixture()
def seeded(db_conn, monkeypatch):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE"),
                         ("authors", "TEXT"), ("doi", "TEXT")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"), ("screening_reason", "TEXT"),
                         ("screening_notes", "TEXT"), ("screened_at", "TIMESTAMP")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding TEXT")
        main._ensure_extraction_columns()
        _clean(cur)
        for sid in (S1, S2):
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                        "VALUES (%s, 'Avian influenza', 'h5n1', 'boolean', '{}', TRUE)", (sid,))
            cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, "
                        "similarity_threshold_set_at) VALUES (%s, 0.5, now()) ON CONFLICT (scenario_id) "
                        "DO UPDATE SET similarity_threshold = 0.5, similarity_threshold_set_at = now(), "
                        "corpus_moved_at = NULL", (sid,))
        for i in IDS:
            # Settled: the full-text step found no open-access text, so each is read once,
            # from its abstract.
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, is_duplicate, "
                        "project_context, fulltext_outcome) VALUES (%s, %s, %s, 2026, 'pubmed', false, "
                        "'literev', 'not_found')", (i, f"Paper {i}", ABSTRACT))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, 0.9)", (S1, i))
        # The first article is in both scenarios.
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES (%s, %s, 0.9)", (S2, IDS[0]))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(X, "_CORPUS_SETTLE_S", 0.0)
    for sid in (S1, S2):
        X._jobs.pop(sid, None)
    yield db_conn
    for sid in (S1, S2):
        X._jobs.pop(sid, None)
    with db_conn.cursor() as cur:
        _clean(cur)
        if created:
            cur.execute("DROP TABLE document_chunk")


def _clean(cur):
    cur.execute("DELETE FROM scenario_score_pass WHERE scenario_id = ANY(%s)", ([S1, S2],))
    for sid in (S1, S2):
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
    cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (IDS,))
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))


def _paper(kw) -> int:
    return int(json.loads(kw["messages"][1]["content"])["text"].split()[1])


def _client(calls: list, on_call=None):
    def create(**kw):
        i = _paper(kw)
        calls.append(i)
        if on_call:
            on_call(i)
        raw = {"ref": {"description": "d"}, "coverage": {}, "observations": [
            {"sheet": "human_exp", "group": "occupation", "covariate": "staff", "value": 7,
             "quote": "7 of 7 were not vaccinated"}]}
        msg = types.SimpleNamespace(content=json.dumps(raw))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


def _run(sid, **kw):
    X._jobs[sid] = {"running": True, "total": 0, "done": 0, "failed": 0}
    try:
        return X._extract_scenario(sid, "Avian influenza", **kw)
    finally:
        X._jobs[sid]["running"] = False


def _claims(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute("SELECT id, extraction_claimed_by FROM literature_document WHERE id = ANY(%s)", (IDS,))
        return dict(cur.fetchall())


def _sql(conn, sql, *args):
    with conn.cursor() as cur:
        cur.execute(sql, args)


# ── D. One article, one call at a time ───────────────────────────────────────

def test_two_runs_sharing_an_article_pay_for_it_once(seeded, monkeypatch):
    """S1 holds the shared article in flight; S2 reaches it meanwhile: busy, no call. The
    blocked call only returns once S2 has finished its own run."""
    shared = IDS[0]
    calls: list = []
    in_flight, s2_done = threading.Event(), threading.Event()

    def hold(i):
        if i == shared and not in_flight.is_set():
            in_flight.set()
            assert s2_done.wait(15), "S2 never finished"
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, hold))
    t1 = threading.Thread(target=_run, args=(S1,), name="s1-run")
    t1.start()
    assert in_flight.wait(15)
    try:
        out2 = _run(S2)
    finally:
        s2_done.set()
    t1.join(15)
    assert calls.count(shared) == 1, calls
    assert out2 == {"total": 1, "done": 0, "failed": 0} and X._jobs[S2]["busy"] == 1
    assert X._jobs[S2]["calls"] == 0
    assert sorted(calls) == sorted(IDS), "S1 read each of its articles once"
    assert set(_claims(seeded).values()) == {None}, "every claim given back"


def test_a_stale_claim_is_taken_and_a_live_one_is_left(seeded, monkeypatch):
    calls: list = []
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls))
    _sql(seeded, "UPDATE literature_document SET extraction_claimed_at = LOCALTIMESTAMP - interval '2 hours', "
                 "extraction_claimed_by = 'elsewhere:1:dead' WHERE id = %s", IDS[0])
    _sql(seeded, "UPDATE literature_document SET extraction_claimed_at = LOCALTIMESTAMP, "
                 "extraction_claimed_by = 'elsewhere:2:alive' WHERE id = %s", IDS[1])
    _run(S1)
    assert IDS[0] in calls and IDS[1] not in calls
    assert X._jobs[S1]["busy"] == 1 and X._jobs[S1]["done"] == len(IDS) - 1
    assert _claims(seeded)[IDS[1]] == "elsewhere:2:alive", "a live claim of another run is never touched"


def test_the_claim_is_given_back_after_a_failure_of_every_kind(seeded, monkeypatch):
    class APITimeoutError(Exception):
        pass

    def boom(**kw):
        i = _paper(kw)
        if i == IDS[0]:
            raise APITimeoutError("Request timed out.")         # transient: no attempt charged
        raise RuntimeError("an unreadable answer")               # deterministic: charged
    patch_app(monkeypatch, "_llm_client", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=boom))))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    _run(S1)
    assert set(_claims(seeded).values()) == {None}
    with seeded.cursor() as cur:
        cur.execute("SELECT id, extraction_attempts FROM literature_document WHERE id = ANY(%s)", (IDS,))
        attempts = dict(cur.fetchall())
    assert attempts[IDS[0]] == 0 and all(attempts[i] == 1 for i in IDS[1:])

    # Even a failure on our side, after the claim (the text could not be read), gives it back.
    def no_text(conn, row):
        raise OSError("disk")
    monkeypatch.setattr(X, "_article_text_info", no_text)
    _run(S1)
    assert set(_claims(seeded).values()) == {None}


def test_the_boot_gives_back_the_claims_of_an_earlier_process_of_this_host(seeded):
    host = socket.gethostname()
    _sql(seeded, "UPDATE literature_document SET extraction_claimed_at = LOCALTIMESTAMP, "
                 "extraction_claimed_by = %s WHERE id = %s", f"{host}:999999:dead", IDS[0])
    _sql(seeded, "UPDATE literature_document SET extraction_claimed_at = LOCALTIMESTAMP, "
                 "extraction_claimed_by = %s WHERE id = %s", f"{host}:{os.getpid()}:mine", IDS[1])
    _sql(seeded, "UPDATE literature_document SET extraction_claimed_at = LOCALTIMESTAMP, "
                 "extraction_claimed_by = 'elsewhere:1:x' WHERE id = %s", IDS[2])
    assert X.release_claims_of_this_host() >= 1
    claims = _claims(seeded)
    assert claims[IDS[0]] is None and claims[IDS[1]] == f"{host}:{os.getpid()}:mine"
    assert claims[IDS[2]] == "elsewhere:1:x"
    import inspect
    assert "release_claims_of_this_host" in inspect.getsource(main.startup_event)


# ── C. No call for an article that stopped being relevant or needing it ──────

def test_an_article_dropped_below_the_threshold_after_listing_gets_no_call(seeded, monkeypatch):
    calls: list = []
    dropped = IDS[3]

    def rescore(i):
        if i == IDS[0]:
            _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.1 WHERE scenario_id = %s "
                         "AND document_id = %s", S1, dropped)
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, rescore))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    out = _run(S1)
    assert dropped not in calls and X._jobs[S1]["stale"] == 1
    assert out["done"] == len(IDS) - 1
    with seeded.cursor() as cur:
        cur.execute("SELECT extraction_attempts, extraction_json FROM literature_document WHERE id = %s", (dropped,))
        assert cur.fetchone() == (0, None), "not charged, not read"


def test_an_article_another_run_wrote_meanwhile_gets_no_call(seeded, monkeypatch):
    calls: list = []
    written = IDS[2]

    def other_run_writes(i):
        if i == IDS[0]:
            _sql(seeded, "UPDATE literature_document SET extraction_json = %s::jsonb WHERE id = %s",
                 json.dumps({"v": X.EXTRACTION_VERSION, "source": "abstract", "observations": []}), written)
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, other_run_writes))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    _run(S1)
    assert written not in calls and X._jobs[S1]["stale"] == 1


def test_a_corpus_move_during_the_run_reads_the_new_subset_in_a_next_generation(seeded, monkeypatch):
    """The first call rescores: one article drops below the threshold, one crosses into it,
    and the move is dated. No call after the move in that generation; the next generation,
    in the same job (still `running`), reads the newly relevant article once."""
    from sqlalchemy import text
    from api.scenario_store import mark_corpus_moved
    calls: list = []
    dropped, newcomer = IDS[4], IDS[5]
    _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.2 WHERE scenario_id = %s AND document_id = %s",
         S1, newcomer)
    running_seen: list = []

    def rescore(i):
        running_seen.append(X.extraction_status(S1)["running"])
        if i == IDS[0]:
            _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.1 WHERE scenario_id = %s "
                         "AND document_id = %s", S1, dropped)
            _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = %s "
                         "AND document_id = %s", S1, newcomer)
            with main.engine.begin() as conn:
                mark_corpus_moved(conn, S1)
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, rescore))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    out = X.start_extraction(S1, "Avian influenza")
    assert out["status"] == "started"
    import time
    t0 = time.time()
    while X.extraction_status(S1)["running"] and time.time() - t0 < 20:
        time.sleep(0.05)
    assert sorted(calls) == sorted(set(IDS) - {dropped}), calls
    assert calls[0] == IDS[0] and calls[-1] == newcomer, "the newcomer is read in the next generation"
    assert all(running_seen), "the job never stopped running across the switch"
    job = X.extraction_status(S1)["job"]
    assert job["generation"] == 2 and job["stopped"] is None and job["calls"] == len(IDS) - 1
    with main.engine.connect() as conn:
        ex = conn.execute(text("SELECT extraction_json FROM literature_document WHERE id = :i"), {"i": dropped}).scalar()
    assert ex is None


def test_a_subset_that_keeps_moving_stops_the_run_and_says_so(seeded, monkeypatch):
    from api.scenario_store import mark_corpus_moved
    calls: list = []

    def move(i):
        with main.engine.begin() as conn:
            mark_corpus_moved(conn, S1)
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, move))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    monkeypatch.setattr(X, "_MAX_GENERATIONS", 2)
    _run(S1)
    assert X._jobs[S1]["stopped"] == "corpus_kept_moving" and X._jobs[S1]["generation"] == 2
    assert len(calls) == len(set(calls)) == 2, "one call per generation, each article once"
    assert X.extraction_status(S1)["n_pending"] == len(IDS) - 2, "the rest is left for the next run, not dropped"


QUESTION = "Which poultry workers seroconverted after exposure to avian influenza A(H5N1)?"


def test_a_scoring_question_saved_mid_run_stops_the_paid_calls_until_the_rescan(seeded, monkeypatch):
    """Saving a new scoring question rescores nothing and dates no move: the claim's gate
    passed every article relevant under the OLD question, and the job paid its whole list
    (review of Cost PR C). Now no call is paid after the save until a full score pass answers
    the new question; then one call per article of the new subset."""
    from fastapi.testclient import TestClient
    from api import relevance as R
    from api.scenario_store import mark_corpus_moved
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", False)
    R.note_full_score_pass(S1, "h5n1", "semantic")          # the corpus was scored on the query
    calls: list = []
    saved: list = []

    def save_question(i):
        if not saved:
            r = TestClient(main.app).put(f"/user-scenarios/{S1}/scoring-question",
                                         json={"question": QUESTION, "confirm": True},
                                         headers={"X-API-Key": "test-write-key"})
            saved.append(r.json())
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, save_question))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    _run(S1)
    assert saved[0]["extraction_waits_for_rescore"] is True and saved[0]["scores_stale"] is True
    assert calls == [IDS[0]], "no call after the question was saved"
    assert X._jobs[S1]["stopped"] == "scores_stale"
    st = X.extraction_status(S1)
    assert st["scores_stale_since"] and st["n_pending"] == len(IDS) - 1, "the rest is left, not dropped"
    assert X.start_extraction(S1, "Avian influenza")["status"] == "scores_stale", "no run on the old subset"
    assert _claims(seeded) == {i: None for i in IDS}
    # The rescan on the new question: one article falls out, and the full pass is recorded.
    _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.1 WHERE scenario_id = %s AND document_id = %s",
         S1, IDS[4])
    with main.engine.begin() as conn:
        mark_corpus_moved(conn, S1)
    R.note_full_score_pass(S1, "h5n1", "semantic")
    assert X.extraction_status(S1)["scores_stale_since"] is None
    _run(S1)
    assert sorted(calls) == sorted(set(IDS) - {IDS[4]}) and len(calls) == len(set(calls)), calls
    # A question saved on a corpus with no score yet, or an empty one (the strategy is read
    # again), asks nothing of the extraction: no mark a score pass could not lift.
    R.store_scoring_question(S2, QUESTION, by="reviewer")
    assert R.mark_scoring_question(S2, "h5n1") is True and X.scores_stale_since(S2) is not None
    R.store_scoring_question(S2, "", by="query")
    assert R.mark_scoring_question(S2, "h5n1") is False and X.scores_stale_since(S2) is None
    R.store_scoring_question(S2, QUESTION, by="reviewer")
    _sql(seeded, "UPDATE article_scenarios SET similarity_score = NULL WHERE scenario_id = %s", S2)
    assert R.mark_scoring_question(S2, "h5n1") is False and X.scores_stale_since(S2) is None


class APITimeoutError(Exception):
    """Named like the SDK's: `is_transient_llm_error` matches classes by name."""


def test_a_timing_out_article_is_called_once_per_job_and_at_most_twice_in_all(seeded, monkeypatch):
    """A timeout costs no attempt, so each generation of one job listed it again and paid it
    again, and every later run once more (review of Cost PR C)."""
    from api.scenario_store import mark_corpus_moved
    slow = IDS[1]
    calls: list = []

    def create(**kw):
        i = _paper(kw)
        calls.append(i)
        if i == slow:
            with main.engine.begin() as conn:                  # the subset moves during its call
                mark_corpus_moved(conn, S1)
            raise APITimeoutError("Request timed out.")
        return _client([]).chat.completions.create(**kw)
    patch_app(monkeypatch, "_llm_client", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    _run(S1)
    assert calls.count(slow) == 1 and X._jobs[S1]["generation"] >= 2, "a next generation, without it"
    assert sorted(set(calls)) == sorted(IDS)

    def state():
        with seeded.cursor() as cur:
            cur.execute("SELECT extraction_attempts, extraction_timeouts FROM literature_document WHERE id = %s",
                        (slow,))
            return cur.fetchone()
    assert state() == (0, 1), "a timeout charges no attempt, it is counted"
    _run(S1)
    assert calls.count(slow) == 2 and state() == (X._MAX_ATTEMPTS, 2), "the second in a row spends the attempts"
    _run(S1)
    assert calls.count(slow) == 2, "never a third time by itself"
    st = X.extraction_status(S1)
    assert st["n_given_up"] == 1 and st["n_given_up_timeout"] == 1
    assert X.reset_given_up(S1) == 1 and state() == (0, 0), "retry_given_up gives it back"
    assert set(_claims(seeded).values()) == {None}


def test_an_unreadable_answer_is_paid_once_per_job(seeded, monkeypatch):
    from api.scenario_store import mark_corpus_moved
    bad = IDS[2]
    calls: list = []

    def create(**kw):
        i = _paper(kw)
        calls.append(i)
        if i == bad:
            with main.engine.begin() as conn:
                mark_corpus_moved(conn, S1)
            msg = types.SimpleNamespace(content="not json at all")
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])
        return _client([]).chat.completions.create(**kw)
    patch_app(monkeypatch, "_llm_client", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    _run(S1)
    assert calls.count(bad) == 1 and X._jobs[S1]["failed"] == 1


def test_the_panel_says_what_was_not_paid_for_and_why():
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parent.parent / "frontend" / "src"
    keys = {"corpusKeptMoving": set(), "staleOrBusy": {"{stale}", "{busy}"}, "salvagedCount": {"{n}"},
            "scoresStale": {"{date}"}, "givenUpTimeout": {"{n}"}}
    for lang in ("en", "fr"):
        lines = (root / "i18n" / "locales" / f"{lang}.ts").read_text(encoding="utf-8").splitlines()
        for key, holders in keys.items():
            line = next(ln for ln in lines if ln.strip().startswith(f"{key}:"))
            assert set(re.findall(r"\{\w+\}", line)) == holders, (lang, key)
    panel = (root / "components" / "ExtractionSection.tsx").read_text(encoding="utf-8")
    assert 'status.job?.stopped === "corpus_kept_moving"' in panel
    assert "status.scores_stale_since" in panel
    for key in keys:
        assert f'T("{key}")' in panel, key
