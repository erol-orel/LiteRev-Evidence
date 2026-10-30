"""One article, one call at a time; no call for an article that stopped needing it (Cost PR C,
items D and C).

A run took its list once and read it to the end. Two runs (two scenarios sharing an article,
a run and its relaunch) each paid for the shared articles, and a run started before a rescore
or a threshold move kept paying for articles the new subset had dropped: about 55 to 65% of
the 36 hours of calls of the 28 October bill went to articles no scenario counted as relevant
afterwards.

Right before each paid call, one statement claims the article only if no live run holds it,
it is still in the scenario's relevant subset at the threshold in force, and it still needs
the read; it returns the scenario's `corpus_moved_at` in the same round trip. A move of the
subset during a run (a rescore, a threshold, a screening exclusion) stops nothing: the claim
is the guard. When its list is read, the run lists the subset once more and reads, in a next
generation of the same job, what it had not seen; a start asked while it runs is queued on it.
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
    and the move is dated. The rest of the list is still read, the dropped one refused by its
    claim, uncharged; the next generation, in the same job (still `running`), reads the newly
    relevant article once."""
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


def test_moves_during_the_run_stop_nothing_and_the_whole_subset_is_read(seeded, monkeypatch):
    """Each call dates a move of the subset, and nothing enters it: every article is still read
    once, in one generation (review of Cost PR C: stopping on each move ended the job after
    _MAX_GENERATIONS moves with most of the subset unread, and saved nothing on the bill)."""
    from api.scenario_store import mark_corpus_moved
    calls: list = []

    def move(i):
        with main.engine.begin() as conn:
            mark_corpus_moved(conn, S1)
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, move))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    monkeypatch.setattr(X, "_MAX_GENERATIONS", 2)
    _run(S1)
    assert sorted(calls) == sorted(IDS), calls
    assert X._jobs[S1]["stopped"] is None and X._jobs[S1]["generation"] == 1
    assert X.extraction_status(S1)["n_pending"] == 0


def test_a_reviewer_screening_during_the_run_leaves_nothing_unread(seeded, monkeypatch):
    """A reviewer excludes relevant articles while the pipeline's extraction reads: each
    exclusion that crosses the gate dates a move (`double_blind._write_ars_screening`). The
    excluded are skipped by their claim, uncharged; everything else is read, and the job ends
    with nothing pending (with the old cap of moves, 2 of 4 were left unread)."""
    from api.double_blind import _write_ars_screening
    calls: list = []
    excluded: list = []

    def screen(i):
        rest = [d for d in IDS if d not in calls and d not in excluded]
        if rest:
            victim = rest[-1]
            excluded.append(victim)
            with main.engine.begin() as conn:
                _write_ars_screening(conn, S1, victim, "excluded", "off topic")
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, screen))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    monkeypatch.setattr(X, "_MAX_GENERATIONS", 2)
    _run(S1)
    st = X.extraction_status(S1)
    assert excluded and not set(calls) & set(excluded), (calls, excluded)
    assert sorted(calls + excluded) == sorted(IDS) and len(calls) == len(set(calls))
    assert X._jobs[S1]["stopped"] is None and X._jobs[S1]["stale"] == len(excluded)
    assert st["n_pending"] == 0 and st["n_relevant"] == len(IDS) - len(excluded)


def test_listings_that_claim_nothing_are_capped_and_never_spin(seeded, monkeypatch):
    """A row the listing gives and the claim refuses as stale is listed again only after the
    subset moved since; the listings that claim nothing count toward _MAX_GENERATIONS, the
    ones that read something never do."""
    from api.scenario_store import mark_corpus_moved
    calls: list = []
    refused = IDS[2]
    real_claim = X._claim_article
    keep_moving = [False]

    def claim(scenario_id, row, me, mode):
        if int(row["id"]) == refused:
            # The listing and the claim disagree on it (refused, the subset's mark read in the
            # same round trip); then, while the listing goes on, the subset moves.
            got = real_claim(scenario_id, {**row, "id": -1}, me, mode)
            if keep_moving[0]:
                with main.engine.begin() as conn:
                    mark_corpus_moved(conn, S1)
            return {**got, "claimed": False, "why": "stale"}
        return real_claim(scenario_id, row, me, mode)
    monkeypatch.setattr(X, "_claim_article", claim)
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    monkeypatch.setattr(X, "_MAX_GENERATIONS", 3)
    _run(S1)
    assert sorted(calls) == sorted(set(IDS) - {refused}) and X._jobs[S1]["generation"] == 1
    assert X._jobs[S1]["stopped"] is None, "not listed again while the subset has not moved"
    keep_moving[0] = True
    _run(S1)
    assert X._jobs[S1]["stopped"] == "corpus_kept_moving" and X._jobs[S1]["generation"] == 3
    assert sorted(calls) == sorted(set(IDS) - {refused}), "no call in the listings that claimed nothing"


def test_an_article_settled_after_the_last_listing_is_read_by_a_queued_pass(seeded, monkeypatch):
    """The relaunched pipeline settles a newcomer's full text and asks for an extraction while
    the run started earlier is ending (its last listing done): the start is queued on the
    running job, which reads it in the same job before it ends (`running` never drops), so the
    pipeline that waits for it sees nothing pending. It used to answer `running` and leave the
    article to nobody (second review of Cost PR C)."""
    import time
    newcomer = IDS[5]
    _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.2 WHERE scenario_id = %s AND document_id = %s",
         S1, newcomer)
    _sql(seeded, "UPDATE literature_document SET fulltext_outcome = NULL WHERE id = %s", newcomer)
    calls: list = []
    answers: list = []
    running_seen: list = []

    def rescore(i):
        if i == IDS[0]:
            from api.scenario_store import mark_corpus_moved
            # The threshold falls under the newcomer: it enters the subset, waiting for its
            # full text (never looked for), so no listing of this pass can read it.
            _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = %s "
                         "AND document_id = %s", S1, newcomer)
            with main.engine.begin() as conn:
                mark_corpus_moved(conn, S1)
    real = X._extract_scenario
    passes = [0]

    def extract_then_the_pipeline_arrives(*a, **kw):
        out = real(*a, **kw)
        passes[0] += 1
        if passes[0] == 1:
            # After the pass's last listing, before the job ends: the pipeline's full-text
            # step settles the newcomer, and its extraction step asks for a run.
            _sql(seeded, "UPDATE literature_document SET fulltext_outcome = 'not_found' WHERE id = %s", newcomer)
            answers.append(X.start_extraction(S1, "Avian influenza"))
        running_seen.append(X.extraction_status(S1)["running"])
        return out
    monkeypatch.setattr(X, "_extract_scenario", extract_then_the_pipeline_arrives)
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, rescore))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    assert X.start_extraction(S1, "Avian influenza")["status"] == "started"
    t0 = time.time()
    while X.extraction_status(S1)["running"] and time.time() - t0 < 20:
        time.sleep(0.05)
    assert answers and answers[0]["status"] == "running" and answers[0]["queued"] is True
    assert passes[0] == 2 and all(running_seen), "the queued pass ran in the same job"
    assert sorted(calls) == sorted(IDS) and calls[-1] == newcomer, calls
    st = X.extraction_status(S1)
    assert st["n_pending"] == 0 and st["n_waiting_fulltext"] == 0 and not st["running"]
    # A start asked while it runs is queued once, whatever the number of askers.
    X._jobs[S1] = {"running": True, "total": 0, "done": 0, "failed": 0}
    try:
        for _ in range(3):
            assert X.start_extraction(S1, "Avian influenza")["queued"] is True
        assert len(X._jobs[S1]["rerun"]) == 1
    finally:
        X._jobs[S1]["running"] = False


def test_an_article_settled_during_the_last_generation_is_read_by_the_next_listing(seeded, monkeypatch):
    """The same newcomer, its full text settled while the run still reads: the listing made
    when the list is read finds it, and the same pass reads it."""
    newcomer = IDS[5]
    _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.2 WHERE scenario_id = %s AND document_id = %s",
         S1, newcomer)
    _sql(seeded, "UPDATE literature_document SET fulltext_outcome = NULL WHERE id = %s", newcomer)
    calls: list = []

    def during(i):
        if i == IDS[0]:
            _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = %s "
                         "AND document_id = %s", S1, newcomer)
        if i == IDS[4]:
            _sql(seeded, "UPDATE literature_document SET fulltext_outcome = 'not_found' WHERE id = %s", newcomer)
    patch_app(monkeypatch, "_llm_client", lambda: _client(calls, during))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    _run(S1)
    assert sorted(calls) == sorted(IDS) and calls[-1] == newcomer and X._jobs[S1]["generation"] == 2
    assert X.extraction_status(S1)["n_pending"] == 0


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


def test_a_question_saved_during_a_full_score_pass_is_still_to_rescore(seeded, monkeypatch):
    """A full pass embeds the question in force when it STARTS; a reviewer saves a new one
    while it runs. The pass used to record, when it ENDED, the sha of the question then in
    force: the stale mark fell, the extraction paid the old question's subset, and the
    scenario was never rescored on the new one (second review of Cost PR C). It records the
    sha of the text it compared (`scored_query_sha`, taken at its start)."""
    import re
    import pathlib
    import llm_usage
    from api import relevance as R
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", False)
    R.note_full_score_pass(S1, "h5n1", "semantic")          # scored on the query
    saved: list = []

    class _Client:
        def __init__(self, *a, **k):
            self.embeddings = types.SimpleNamespace(create=self._create)

        def _create(self, model, input):                     # noqa: A002 - the OpenAI API
            if not saved:
                # The question is embedded; the reviewer saves a new one while the pass runs.
                R.store_scoring_question(S1, QUESTION, by="reviewer")
                saved.append(R.mark_scoring_question(S1, "h5n1"))
            n = len(input) if isinstance(input, list) else 1
            return types.SimpleNamespace(data=[types.SimpleNamespace(embedding=[1.0] * 1536) for _ in range(n)])
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _Client)
    rep: dict = {}
    R._run_semantic_rerank_inline(S1, "h5n1", report=rep)
    assert saved == [True], "the save during the pass marked the scores stale"
    assert rep["scored_query_sha"] == R.score_query_sha("h5n1"), "the text the pass compared"
    R.note_full_score_pass(S1, "h5n1", "semantic", scored_sha=rep["scored_query_sha"])
    assert X.scores_stale_since(S1) is not None, "still to rescore on the new question"
    assert R.needs_full_score_pass(S1, "h5n1", "semantic") is True
    assert X.start_extraction(S1, "Avian influenza")["status"] == "scores_stale"
    # Resolved at the end, as before, the mark fell on a pass that never read the question.
    R.note_full_score_pass(S1, "h5n1", "semantic")
    assert X.scores_stale_since(S1) is None
    # Every caller that holds the pass's report records the text it compared.
    api = pathlib.Path(__file__).resolve().parent.parent / "api"
    for name in ("pipeline.py", "relevance.py"):
        src = (api / name).read_text(encoding="utf-8")
        calls = re.findall(r"(?<!def )note_full_score_pass\(scenario_id,[^)]*\)", src)
        assert calls, name
        assert all("scored_sha=" in c for c in calls), (name, calls)


class APITimeoutError(Exception):
    """Named like the SDK's: `is_transient_llm_error` matches classes by name."""


class ReadTimeout(Exception):
    """Named like httpx's: the SDK keeps it as the cause of its `APITimeoutError` when the
    request was sent and the answer did not come in time (billed)."""


class ConnectTimeout(Exception):
    """Named like httpx's: nothing was sent (never billed)."""


def _read_timeout() -> Exception:
    try:
        raise ReadTimeout("The read operation timed out")
    except ReadTimeout as cause:
        err = APITimeoutError("Request timed out.")
        err.__cause__ = cause
        return err


def test_a_timing_out_article_is_called_once_per_job_and_at_most_twice_in_all(seeded, monkeypatch):
    """A timeout costs no attempt, so each generation of one job listed it again and paid it
    again, and every later run once more (review of Cost PR C)."""
    from api.scenario_store import mark_corpus_moved
    slow, newcomer = IDS[1], IDS[5]
    _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.2 WHERE scenario_id = %s AND document_id = %s",
         S1, newcomer)
    calls: list = []

    def create(**kw):
        i = _paper(kw)
        calls.append(i)
        if i == slow:
            # The subset moves during its call, a newcomer entering: a next generation.
            _sql(seeded, "UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = %s "
                         "AND document_id = %s", S1, newcomer)
            with main.engine.begin() as conn:
                mark_corpus_moved(conn, S1)
            raise _read_timeout()
        return _client([]).chat.completions.create(**kw)
    patch_app(monkeypatch, "_llm_client", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    _run(S1)
    assert calls.count(slow) == 1 and X._jobs[S1]["generation"] == 2, "a next generation, without it"
    assert sorted(set(calls)) == sorted(IDS) and calls[-1] == newcomer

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


class _GatewayTimeout(Exception):
    """Like openai.InternalServerError for a gateway's 504 page: nothing was generated."""
    status_code = 504


def test_only_a_read_timeout_is_charged_to_the_article(seeded, monkeypatch):
    """A connect timeout (the SDK raises `APITimeoutError` for it too), a gateway's 504 page
    that says "Gateway Timeout", a 408: nothing reached the model, nothing was billed. Two
    such failures gave the article up and the panel said a timed-out answer is paid (second
    review of Cost PR C). They are plain transient failures now, counted by the run's
    ProviderWatch; only a read timeout, or a call that ran close to its time limit, counts."""
    def connect_timeout() -> Exception:
        try:
            raise ConnectTimeout("connection timed out")
        except ConnectTimeout as cause:
            err = APITimeoutError("Request timed out.")
            err.__cause__ = cause
            return err
    gateway = _GatewayTimeout("Error code: 504 - <html><title>504 Gateway Timeout</title></html>")
    proxy = RuntimeError("proxy connection timeout")
    request_timeout = type("APIStatusError", (Exception,), {"status_code": 408})("Request Timeout")
    for exc in (connect_timeout(), gateway, proxy, request_timeout):
        assert X._is_timeout(exc) is False, exc
        assert X._is_timeout(exc, elapsed_s=1.0) is False, exc
    assert X._is_timeout(_read_timeout()) is True
    assert X._is_timeout(ReadTimeout("read")) is True
    # A timeout whose cause was lost, after a call that ran to its limit: billed.
    assert X._is_timeout(APITimeoutError("Request timed out.")) is False
    assert X._is_timeout(APITimeoutError("Request timed out."), elapsed_s=X._LLM_TIMEOUT_S) is True
    assert X._is_timeout(connect_timeout(), elapsed_s=X._LLM_TIMEOUT_S) is False, "never sent"

    # Two runs during a gateway outage: the head of the queue is not given up.
    victim = IDS[0]
    calls: list = []

    def create(**kw):
        i = _paper(kw)
        calls.append(i)
        if i == victim:
            raise _GatewayTimeout("Error code: 504 - <html><title>504 Gateway Timeout</title></html>")
        return _client([]).chat.completions.create(**kw)
    patch_app(monkeypatch, "_llm_client", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    monkeypatch.setattr(X, "_pause_after_llm_error", lambda *a, **k: None)
    _run(S1)
    _run(S1)
    with seeded.cursor() as cur:
        cur.execute("SELECT extraction_attempts, extraction_timeouts FROM literature_document WHERE id = %s",
                    (victim,))
        assert cur.fetchone() == (0, 0), "no attempt, no timeout charged"
    st = X.extraction_status(S1)
    assert calls.count(victim) == 2 and st["n_pending"] == 1 and st["n_given_up"] == 0


def test_a_claude_call_cut_after_it_was_billed_is_counted_like_a_billed_timeout(seeded, monkeypatch):
    """A Claude stream cut by an overload or a dropped connection is transient, so it costs no
    attempt, but it was billed: claude_provider raises it with what the API had counted (`usage`,
    `streamed_chars`). Only a read timeout was counted, so the same article was paid at every
    run, without bound (third review of Cost PR C). The same failure refused at the door, with
    nothing billed, stays a plain outage charged to nobody."""
    from llm_usage import LLMProviderError
    billed, free = IDS[0], IDS[1]
    calls: list = []

    def create(**kw):
        i = _paper(kw)
        calls.append(i)
        if i == billed:
            raise LLMProviderError("Claude (claude-haiku-5-5): server: overloaded_error: Overloaded",
                                   category="server", streamed_chars=5000, usage=types.SimpleNamespace(
                                       prompt_tokens=10000, completion_tokens=0, total_tokens=10000))
        if i == free:
            raise LLMProviderError("Claude (claude-haiku-5-5): server: overloaded_error: Overloaded",
                                   category="server", status_code=529)
        return _client([]).chat.completions.create(**kw)
    patch_app(monkeypatch, "_llm_client", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))))
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
    monkeypatch.setattr(X, "_pause_after_llm_error", lambda *a, **k: None)

    def state(doc):
        with seeded.cursor() as cur:
            cur.execute("SELECT extraction_attempts, extraction_timeouts FROM literature_document WHERE id = %s",
                        (doc,))
            return cur.fetchone()
    _run(S1)
    assert state(billed) == (0, 1) and state(free) == (0, 0)
    _run(S1)
    _run(S1)
    assert calls.count(billed) == 2 and state(billed) == (X._MAX_ATTEMPTS, 2), "paid twice, never a third time"
    assert calls.count(free) == 3 and state(free) == (0, 0), "nothing billed: asked again, charged to nobody"
    assert X._billed_failure(LLMProviderError("x", category="connection", streamed_chars=1))
    assert not X._billed_failure(LLMProviderError("x", category="timeout"))
    assert not X._billed_failure(type("E", (Exception,), {"usage": object(), "streamed_chars": 9})("openai"))
    assert set(_claims(seeded).values()) == {None}


def _cut_unsalvageable():
    """An answer cut before its coverage: its rows cannot be kept, so it is asked condensed."""
    msg = types.SimpleNamespace(content='{"ref": {"description": "d"')
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="length")])


def _age_claim(conn, doc):
    """The first answer took long: the claim is older than EXTRACTION_CLAIM_STALE_S now."""
    _sql(conn, "UPDATE literature_document SET extraction_claimed_at = LOCALTIMESTAMP - make_interval(secs => %s) "
               "WHERE id = %s", X.EXTRACTION_CLAIM_STALE_S + 60, doc)


def test_the_claim_is_renewed_before_the_condensed_call(seeded, monkeypatch):
    """A cut answer whose rows cannot be kept is asked again condensed: a second call as long as
    the first. The claim was dated once, before the first, and two long calls outlived
    EXTRACTION_CLAIM_STALE_S: another run could take the article and pay for it too (third
    review of Cost PR C). It is renewed right before the second call."""
    target = IDS[1]
    at_second: list = []

    def create(**kw):
        i = _paper(kw)
        if i == target:
            if X._CONDENSED_RULE not in kw["messages"][0]["content"]:
                _age_claim(seeded, target)
                return _cut_unsalvageable()
            with seeded.cursor() as cur:
                cur.execute("SELECT extraction_claimed_by, extraction_claimed_at > LOCALTIMESTAMP - make_interval("
                            "secs => %s) FROM literature_document WHERE id = %s", (X.EXTRACTION_CLAIM_STALE_S, target))
                at_second.append(cur.fetchone())
        return _client([]).chat.completions.create(**kw)
    patch_app(monkeypatch, "_llm_client", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))))
    _run(S1)
    assert len(at_second) == 1 and at_second[0][0] is not None, "still ours at the second call"
    assert at_second[0][1] is True, "dated again right before the second call, not left stale"
    assert X._jobs[S1]["done"] == len(IDS) and set(_claims(seeded).values()) == {None}


def test_a_claim_taken_over_during_the_first_call_pays_no_second_call(seeded, monkeypatch):
    target = IDS[1]
    calls: list = []

    def create(**kw):
        i = _paper(kw)
        calls.append(i)
        if i == target:
            # Taken over by another run while the first answer was written.
            _sql(seeded, "UPDATE literature_document SET extraction_claimed_by = 'elsewhere:3:alive', "
                         "extraction_claimed_at = LOCALTIMESTAMP WHERE id = %s", target)
            return _cut_unsalvageable()
        return _client([]).chat.completions.create(**kw)
    patch_app(monkeypatch, "_llm_client", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))))
    _run(S1)
    assert calls.count(target) == 1, "no condensed call: the run that holds it reads it"
    assert X._jobs[S1]["busy"] == 1 and X._jobs[S1]["done"] == len(IDS) - 1
    with seeded.cursor() as cur:
        cur.execute("SELECT extraction_attempts, extraction_timeouts, extraction_claimed_by FROM literature_document "
                    "WHERE id = %s", (target,))
        assert cur.fetchone() == (0, 0, "elsewhere:3:alive"), "nothing charged, the claim not ours to give back"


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
