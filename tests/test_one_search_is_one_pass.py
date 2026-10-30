"""One search is one pass, not two or three (audit remediation, WP-08).

A search computed the clustering, its paid summaries and the knowledge graph in its own
background thread and then launched the full pipeline, which computed all three again
(A1-05). The threshold gate held back the PICO, the metadata and the full text but not
the concept annotation nor the three generators, which spent on a subset nobody had
chosen yet (A1-06), and the actions were regenerated at every run. A long cosine pass gave
no sign of life, read "stalled" after fifteen minutes, and the corpus page started a
second paid pass beside it (A3-05). The fallback paid for an embedding it threw away and
the worker paid again for the same text (A3-07); every full pass re-embedded the question,
and a slightly different vector marked every score "changed" (A3-11); the automatic pass
recomputed the cosine of every chunk to keep the missing ones (A3-10). Pinning a scenario
whose pipeline had just finished relaunched it (A4-22). Two briefs could be generated at
once after three minutes (A5-05), the epidemiological extraction ran inside the request
with no lock (A6-02), its cache was keyed by the scenario name (A6-10), and reusing an
unchanged spec demoted it, wiped its translations and recomputed its projection after
paying the full-text retrieval and the digest for nothing (A6-06, A6-09).
"""
import inspect
import json
import threading
import time
import types

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

import llm_usage  # noqa: E402
import main  # noqa: E402
from api import actions as A  # noqa: E402
from api import evidence as EV  # noqa: E402
from api import pipeline as P  # noqa: E402
from api import relevance as R  # noqa: E402
from api import scenarios as S  # noqa: E402
from api import schema_boot as SB  # noqa: E402
from api import variables as V  # noqa: E402
from conftest import ensure_document_columns, patch_app  # noqa: E402

SID = "usr-wp08-one-pass"
IDS = (9901, 9902, 9903)
QUERY = "rsv AND wastewater"
HDR = {"X-API-Key": "test-write-key"}
#: The deployment's dimension (schema.sql, `vector(1536)`): on a database with pgvector the
#: fallback writes these vectors back into a vector column, which takes no other length.
DIM = 1536


# ── Fakes for the embedding model ─────────────────────────────────────────────
def _vec(*head):
    v = [0.0] * DIM
    for i, x in enumerate(head):
        v[i] = x
    return v


class _D:
    def __init__(self, embedding, index):
        self.embedding, self.index = embedding, index


class _EmbeddingClient:
    """Records every call: ("query", text) for the question, ("docs", [texts]) for a batch."""

    def __init__(self, calls, qvec=None, dvec=None):
        self.calls, self.qvec, self.dvec = calls, qvec or _vec(1.0), dvec or _vec(0.6, 0.8)
        self.embeddings = types.SimpleNamespace(create=self._create)

    def _create(self, model=None, input=None, **kw):
        if isinstance(input, str):
            self.calls.append(("query", input))
            return types.SimpleNamespace(data=[_D(self.qvec, 0)])
        self.calls.append(("docs", list(input)))
        return types.SimpleNamespace(data=[_D(self.dvec, i) for i in range(len(input))])


class _ChatClient:
    """A chat model that answers one JSON object and counts its calls."""

    def __init__(self, answer: dict, calls: list):
        self.answer, self.calls = answer, calls
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        msg = types.SimpleNamespace(content=json.dumps(self.answer))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:
        return False


@pytest.fixture()
def seeded(db_conn, monkeypatch):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("SELECT to_regclass('scenario_settings') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_scenario_settings_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        main._ensure_scoring_tables()
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"), ("score_attempts", "INTEGER DEFAULT 0"),
                         ("score_last_error", "TEXT")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        # Without pgvector the chunk's vector is kept as text; a deployment's column is a
        # vector and the write-back casts to it (`_chunk_embedding_is_vector`). The other
        # columns the backfill writes, whatever fixture built the table before this one.
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding TEXT")
        for col, typ in (("created_at", "TIMESTAMP DEFAULT now()"), ("chunk_index", "INTEGER DEFAULT 0"),
                         ("content", "TEXT"), ("chunk_type", "TEXT")):
            cur.execute(f"ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("pipeline_done_at", "TIMESTAMP"), ("pipeline_done_sha", "VARCHAR(40)"),
                         ("pipeline_done_read_at", "TIMESTAMP")):
            cur.execute(f"ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE scenario_settings ADD COLUMN IF NOT EXISTS variables_confirmed_at TIMESTAMP")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_score_pass WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, kind) "
                    "VALUES (%s, 'Scenario 4 MPOX exposure', %s, 'boolean', '{}', TRUE, 'model')", (SID, QUERY))
        cur.executemany(
            "INSERT INTO literature_document (id, title, abstract, source, is_duplicate, project_context)"
            " VALUES (%s, %s, %s, 'pubmed', FALSE, 'literev')",
            [(9901, "Wastewater RSV one", "An abstract about RSV in wastewater, long enough to be scored."),
             (9902, "Wastewater RSV two", "Another abstract about RSV surveillance in sewage, long enough."),
             (9903, "Wastewater RSV three", "A third abstract about the same question, also long enough.")])
        cur.executemany("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s, %s, NULL)", [(SID, i) for i in IDS])
        # Two articles already carry their title_abstract chunk (not embedded), the third
        # gets it from the backfill every caller runs before a pass.
        cur.executemany(
            "INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type)"
            " VALUES (%s, 0, %s, 'title_abstract')",
            [(9901, "Wastewater RSV one\n\nAn abstract about RSV in wastewater, long enough to be scored."),
             (9902, "Wastewater RSV two\n\nAnother abstract about RSV surveillance in sewage, long enough.")])
    monkeypatch.setattr(R, "_schedule_autoscore", lambda sid, delay: None)
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_score_pass WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        if created:
            cur.execute("DROP TABLE document_chunk")


def _chunk_state(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute("SELECT document_id, embedding IS NOT NULL FROM document_chunk"
                    " WHERE document_id = ANY(%s) AND chunk_type = 'title_abstract'", (list(IDS),))
        return {r[0]: r[1] for r in cur.fetchall()}


def _scores(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute("SELECT document_id, similarity_score FROM article_scenarios WHERE scenario_id = %s", (SID,))
        return {r[0]: r[1] for r in cur.fetchall()}


# ── A3-07, A3-11: the fallback keeps what it paid for, and the question is embedded once ──
def test_a_fallback_pass_leaves_embedded_chunks_and_the_next_pass_embeds_nothing(seeded, monkeypatch):
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: _EmbeddingClient(calls))
    assert R._backfill_title_abstract_chunks(SID) == 1          # 9903 gets its chunk, as before any pass
    assert _chunk_state(seeded) == {9901: False, 9902: False, 9903: False}
    rep: dict = {}
    R._run_semantic_rerank_inline(SID, QUERY, report=rep)
    # Three articles scored through the fallback (no pgvector here), one query embedding.
    assert rep["fallback"] == 3 and rep["newly_scored"] == 3
    assert [c[0] for c in calls].count("query") == 1
    assert rep["query_vector_reused"] is False
    # Each paid vector went back to the article's title_abstract chunk.
    assert rep["embedded_back"] == 3
    assert _chunk_state(seeded) == {9901: True, 9902: True, 9903: True}
    scores_before = _scores(seeded)
    assert all(v == pytest.approx(0.6, abs=1e-6) for v in scores_before.values())

    # A second FULL pass on the unchanged question: nothing embedded, nothing rewritten.
    calls.clear()
    rep2: dict = {}
    R._run_semantic_rerank_inline(SID, QUERY, report=rep2)
    assert calls == [], "the question or an article was embedded again"
    assert rep2["query_vector_reused"] is True
    assert rep2["fallback"] == 0                       # every chunk carries its vector now
    assert _scores(seeded) == pytest.approx(scores_before, abs=1e-6)
    # The path this pass took, said rather than assumed. Without pgvector the fast path
    # cannot run: it recomputes nothing, so `changed == 0` would hold whatever the scoring
    # computes. The Done-when on `changed` is proven over pgvector, by the next test.
    if R._chunk_embedding_is_vector():
        assert rep2["fast"] == 3 and rep2["partial"] is False
    else:
        assert rep2["partial_reason"] == "fast_path" and rep2["fast"] == 0


def _moved_at(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT corpus_moved_at FROM scenario_settings WHERE scenario_id = %s", (SID,))
        row = cur.fetchone()
    return row[0] if row else None


def test_two_full_passes_on_an_unchanged_question_move_nothing_over_pgvector(seeded, monkeypatch):
    """The Done-when, where it can be proven: the second full pass recomputes in pgvector
    the three scores the first one wrote through the fallback (numpy, float64), none counts
    as `changed`, and the corpus does not move. Skipped where `document_chunk.embedding` is
    not a pgvector column, so a run that did not prove it says so."""
    if not R._chunk_embedding_is_vector():
        pytest.skip("no pgvector column here: the fast path cannot run, the Done-when on "
                    "`changed` is unproven on this database")
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: _EmbeddingClient(calls))
    R._backfill_title_abstract_chunks(SID)
    rep1: dict = {}
    R._run_semantic_rerank_inline(SID, QUERY, report=rep1)
    assert rep1["fallback"] == 3 and rep1["embedded_back"] == 3
    moved = _moved_at(seeded)

    calls.clear()
    rep2: dict = {}
    R._run_semantic_rerank_inline(SID, QUERY, report=rep2)
    assert calls == [], "the question or an article was embedded again"
    assert rep2["partial"] is False and rep2["fast"] == 3 and rep2["fallback"] == 0
    assert rep2["changed"] == 0 and rep2["newly_scored"] == 0 and rep2["crossed_threshold"] == 0
    assert _moved_at(seeded) == moved, "a pass that changed nothing moved the corpus"


def test_the_question_vector_is_kept_under_the_sha_of_what_was_embedded(seeded, monkeypatch):
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: _EmbeddingClient(calls))
    R._backfill_title_abstract_chunks(SID)
    R._run_semantic_rerank_inline(SID, QUERY)
    embedded_text = R.embedding_text_for_query(R.scoring_query_text(SID, QUERY))
    want = R.query_vector_sha(embedded_text, llm_usage.model_for("embedding"))
    with seeded.cursor() as cur:
        cur.execute("SELECT query_sha, query_vector FROM scenario_score_pass WHERE scenario_id = %s AND kind = %s",
                    (SID, R.QUERY_VECTOR_KIND))
        sha, raw = cur.fetchone()
    assert sha == want and json.loads(raw) == _vec(1.0)
    # The sha binds the model too: another model is another vector.
    assert R.query_vector_sha(embedded_text, "another-model") != want
    # A rescore asked for by hand ("Recalculer scores") forgets the passes, NOT the vector:
    # its sha already binds the text and the model, and a redrawn vector marked every score
    # "changed" and moved the corpus (A3-11).
    R.note_full_score_pass(SID, QUERY, "semantic")
    R.forget_score_passes(SID)
    assert R.needs_full_score_pass(SID, QUERY, "semantic") is True
    calls.clear()
    rep: dict = {}
    R._run_semantic_rerank_inline(SID, QUERY, report=rep)
    assert [c[0] for c in calls].count("query") == 0 and rep["query_vector_reused"] is True
    # Another question is another sha: embedded once.
    calls.clear()
    R._run_semantic_rerank_inline(SID, QUERY + " AND sewage", report={})
    assert [c[0] for c in calls].count("query") == 1


def test_the_score_pass_table_is_created_at_startup_and_only_there():
    """The startup list (api/schema_boot.py) creates the table, its vector column and the
    score attempt columns of the link. Relevance re-ran the table's DDL on every read or
    write of a pass, and a catalogue query twice per fallback batch for the columns (audit
    A3-08, WP-17): it carries no DDL any more."""
    src = inspect.getsource(SB._ensure_scoring_tables)
    for needle in ("CREATE TABLE IF NOT EXISTS scenario_score_pass", "query_vector TEXT",
                   "score_attempts INTEGER DEFAULT 0", "score_failed_reason TEXT"):
        assert needle in src, needle
    assert SB._ensure_scoring_tables in SB.STARTUP_SCHEMA
    rel = inspect.getsource(R)
    for gone in ("SCORE_PASS_DDL", "_ensure_score_pass_table", "_ensure_score_columns",
                 "CREATE TABLE", "ADD COLUMN", "information_schema"):
        assert gone not in rel, gone


def test_the_populate_records_its_full_pass():
    src = inspect.getsource(P._run_user_scenario_populate)
    assert 'note_full_score_pass(scenario_id, query, "semantic", scored_sha=_cos_rep.get("scored_query_sha"))' in src
    assert "_populate_heartbeat(scenario_id, _pipeline_callback, p)" in src


# ── A3-10: the automatic pass filters inside the grouped subquery ─────────────
def test_the_missing_only_filter_is_inside_the_grouped_subquery():
    src = inspect.getsource(R._run_semantic_rerank_inline)
    assert '_only_missing = " AND a.similarity_score IS NULL" if missing_only else ""' in src
    # Applied to the join of the subquery (alias `a`), before the GROUP BY, and nowhere else.
    assert 'AND a.scenario_id = :sid""" + _only_missing + """' in src
    assert src.count("_only_missing") == 2


def test_the_automatic_pass_still_leaves_stored_scores_alone(seeded, monkeypatch):
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: _EmbeddingClient(calls))
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = 0.95 WHERE scenario_id = %s AND document_id = 9901",
                    (SID,))
    R._backfill_title_abstract_chunks(SID)
    rep: dict = {}
    R._run_semantic_rerank_inline(SID, QUERY, report=rep, missing_only=True)
    scores = _scores(seeded)
    assert scores[9901] == pytest.approx(0.95, abs=1e-6), "a stored score was rewritten"
    assert rep["newly_scored"] == 2 and rep["changed"] == 0
    assert all(len(c[1]) == 2 for c in calls if c[0] == "docs")      # only the two unscored


# ── A3-05: a long cosine pass gives a sign of life ────────────────────────────
def test_the_scoring_pass_reports_after_the_fast_path_and_after_every_fallback_batch(seeded, monkeypatch):
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", lambda *a, **k: _EmbeddingClient(calls))
    monkeypatch.setattr(R, "_FALLBACK_BATCH", 1)
    R._backfill_title_abstract_chunks(SID)
    seen: list = []
    R._run_semantic_rerank_inline(SID, QUERY, report={}, progress=seen.append)
    assert len(seen) == 4                                  # the fast path, then three batches of one
    assert [p["fallback_batches"] for p in seen] == [0, 1, 2, 3]
    assert [p["fallback"] for p in seen] == [0, 1, 2, 3]
    # A callback that raises never stops the pass.
    calls.clear()
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = NULL WHERE scenario_id = %s", (SID,))
        cur.execute("UPDATE document_chunk SET embedding = NULL WHERE document_id = ANY(%s)", (list(IDS),))

    def _boom(p):
        raise RuntimeError("the screen went away")
    rep: dict = {}
    R._run_semantic_rerank_inline(SID, QUERY, report=rep, progress=_boom)
    assert rep["fallback"] == 3


def test_the_three_callers_wire_the_sign_of_life_to_their_job():
    assert "progress=_beat" in inspect.getsource(R.trigger_rerank)
    assert "_rerank_job_update(scenario_id, job_id, phase=\"cosine\", **p)" in inspect.getsource(R.trigger_rerank)
    assert "progress=lambda p: _rerank_job_update(scenario_id, job_id, phase=\"cosine\", **p)" \
        in inspect.getsource(R._maybe_autorerank)
    assert 'progress=lambda p: update_step("semantic_scoring", "running", **p)' \
        in inspect.getsource(P._run_user_scenario_full_pipeline)


def test_a_sign_of_life_keeps_a_long_pass_from_reading_stalled():
    sid = "usr-wp08-heartbeat"
    R._RERANK_JOBS.pop(sid, None)
    job_id = R._claim_rerank_job(sid)
    assert job_id
    job = R._RERANK_JOBS[sid]
    job["started_at"] = job["heartbeat"] = time.time() - R._RERANK_STALE_S - 5
    assert R._rerank_job_active(sid) is False              # silent beyond the window: stalled
    R._rerank_job_update(sid, job_id, phase="cosine", fast=0, fallback=120, fallback_batches=2)
    assert R._rerank_job_active(sid) is True               # a batch just landed: alive
    assert R._RERANK_JOBS[sid]["fallback_batches"] == 2
    assert R._claim_rerank_job(sid) is None                # so no second pass starts beside it
    R._RERANK_JOBS.pop(sid, None)


# ── A1-05: a search leaves the clustering and the graph to the pipeline that follows ──
def test_a_search_leaves_clustering_and_the_graph_to_the_pipeline_that_follows(monkeypatch):
    counts = {"clustering": 0, "kg": 0, "pipeline": 0, "ce": 0}
    monkeypatch.setattr(R, "_run_cross_encoder_rerank",
                        lambda sid, q, only_missing=False, progress=None: counts.__setitem__("ce", counts["ce"] + 1)
                        or {"scored": 0, "candidates": 0, "batches_failed": 0})
    monkeypatch.setattr(R, "needs_full_score_pass", lambda sid, q, kind: False)
    monkeypatch.setattr(P, "_run_clustering_background",
                        lambda sid, force, lang: counts.__setitem__("clustering", counts["clustering"] + 1))
    monkeypatch.setattr(P, "_precompute_user_kg", lambda sid: counts.__setitem__("kg", counts["kg"] + 1))
    monkeypatch.setattr(S, "_launch_full_pipeline",
                        lambda sid, lang=None, **k: counts.__setitem__("pipeline", counts["pipeline"] + 1) or "started")
    P._user_scenario_populate_jobs.pop("usr-wp08-plan", None)
    P._user_scenario_pipeline_jobs.pop("usr-wp08-plan", None)

    P._post_search_background("usr-wp08-plan", "q", "en", follow_with_pipeline=True)
    assert counts == {"clustering": 0, "kg": 0, "pipeline": 1, "ce": 1}
    P._post_search_background("usr-wp08-plan", "q", "en", follow_with_pipeline=False)
    assert counts == {"clustering": 1, "kg": 1, "pipeline": 1, "ce": 2}
    assert P.post_search_plan(frozenset(P.POST_SEARCH_MAPS)) == {
        "cross_encoder": True, "clustering": False, "knowledge_graph": False}
    assert P.post_search_plan() == {"cross_encoder": True, "clustering": True, "knowledge_graph": True}
    # The search thread calls the shared function, and nothing else computes the maps.
    src = inspect.getsource(P._run_user_scenario_populate)
    assert "_post_search_background" in src
    assert "_run_clustering_background(" not in src and "_precompute_user_kg(" not in src


def test_the_search_computes_the_maps_a_pipeline_will_not(monkeypatch):
    """The plan is decided AFTER the launch, from what it did. It was decided before: a
    search during a pipeline already past its clustering got `already_running`, and the
    themes stayed those of the previous corpus (review of WP-08)."""
    sid = "usr-wp08-plan-late"
    counts = {"clustering": 0, "kg": 0, "pipeline": 0}
    answer = {"launch": "already_running"}

    def _launch(s, lang=None, **k):
        counts["pipeline"] += 1
        if answer["launch"] == "raise":
            raise RuntimeError("the database went away")
        return answer["launch"]
    monkeypatch.setattr(R, "_run_cross_encoder_rerank",
                        lambda s, q, only_missing=False, progress=None: {"scored": 0, "candidates": 0,
                                                                          "batches_failed": 0})
    monkeypatch.setattr(R, "needs_full_score_pass", lambda s, q, kind: False)
    monkeypatch.setattr(P, "_run_clustering_background",
                        lambda s, force, lang: counts.__setitem__("clustering", counts["clustering"] + 1))
    monkeypatch.setattr(P, "_precompute_user_kg", lambda s: counts.__setitem__("kg", counts["kg"] + 1))
    monkeypatch.setattr(S, "_launch_full_pipeline", _launch)

    def _running(**steps):
        P._user_scenario_pipeline_jobs[sid] = {
            "overall_status": "running", "started_at": time.time(), "heartbeat": time.time(),
            "steps": {k: {"status": v} for k, v in steps.items()}}
    try:
        # A pipeline already past its maps: it will not compute them again, the search does.
        _running(clustering="done", knowledge_graph="done", evidence="running")
        P._post_search_background(sid, "q", "en", follow_with_pipeline=True)
        assert counts == {"clustering": 1, "kg": 1, "pipeline": 1}
        # Past its clustering only: the graph is still to come there, the clustering is not.
        _running(clustering="done", knowledge_graph="pending")
        P._post_search_background(sid, "q", "en", follow_with_pipeline=True)
        assert counts == {"clustering": 2, "kg": 1, "pipeline": 2}
        # A pipeline that has not reached them (the one hosting the search, one just started
        # by a pin): they are left to it, launch or no launch.
        _running(ingest="running", clustering="pending", knowledge_graph="pending")
        P._post_search_background(sid, "q", "en", follow_with_pipeline=True)
        P._post_search_background(sid, "q", "en", follow_with_pipeline=False)
        assert counts == {"clustering": 2, "kg": 1, "pipeline": 3}
        # An entry without a sign of life for the stale window is no pipeline at all.
        P._user_scenario_pipeline_jobs[sid]["heartbeat"] = time.time() - S.PIPELINE_STALE_S - 5
        P._user_scenario_pipeline_jobs[sid]["started_at"] = time.time() - S.PIPELINE_STALE_S - 5
        P._post_search_background(sid, "q", "en", follow_with_pipeline=False)
        assert counts == {"clustering": 3, "kg": 2, "pipeline": 3}
        # A launch that raises leaves nothing behind it: the search computes them.
        P._user_scenario_pipeline_jobs.pop(sid, None)
        answer["launch"] = "raise"
        P._post_search_background(sid, "q", "en", follow_with_pipeline=True)
        assert counts == {"clustering": 4, "kg": 3, "pipeline": 4}
    finally:
        P._user_scenario_pipeline_jobs.pop(sid, None)
        P._user_scenario_populate_jobs.pop(sid, None)


def test_a_map_the_host_reaches_during_the_search_cross_encoder_stays_with_the_host(monkeypatch):
    """The plan read the live pipeline's steps AFTER the search's cross-encoder. The host,
    whose full text, PICO and metadata are skipped while the threshold is unchosen, could
    finish its own cross-encoder first and enter its clustering: the search read it
    "running", not "pending", and paid the clustering, its summaries and the graph a
    second time beside it (review of WP-08, A1-05). What was pending when the search had
    written its corpus is noted before the cross-encoder; a step reached since read that
    corpus and stays with the pipeline."""
    sid = "usr-wp08-plan-race"
    counts = {"clustering": 0, "kg": 0}
    during_ce = {"do": None}

    def _ce(s, q, only_missing=False, progress=None):
        if during_ce["do"]:
            during_ce["do"]()
        return {"scored": 0, "candidates": 0, "batches_failed": 0}
    monkeypatch.setattr(R, "_run_cross_encoder_rerank", _ce)
    monkeypatch.setattr(R, "needs_full_score_pass", lambda s, q, kind: False)
    monkeypatch.setattr(P, "_run_clustering_background",
                        lambda s, force, lang: counts.__setitem__("clustering", counts["clustering"] + 1))
    monkeypatch.setattr(P, "_precompute_user_kg", lambda s: counts.__setitem__("kg", counts["kg"] + 1))
    monkeypatch.setattr(S, "_launch_full_pipeline", lambda s, lang=None, **k: "already_running")

    def _host(**steps):
        P._user_scenario_pipeline_jobs[sid] = {
            "overall_status": "running", "started_at": time.time(), "heartbeat": time.time(),
            "steps": {k: {"status": v} for k, v in steps.items()}}

    def _host_moves(**steps):
        def _go():
            job = P._user_scenario_pipeline_jobs[sid]
            for k, v in steps.items():
                job["steps"][k] = {"status": v}
            job["heartbeat"] = time.time()
        return _go
    try:
        # The host enters its clustering, then finishes it and starts the graph, while the
        # search's cross-encoder runs: both maps stay with the host.
        _host(cross_encoder="running", clustering="pending", knowledge_graph="pending")
        during_ce["do"] = _host_moves(cross_encoder="done", clustering="running")
        P._post_search_background(sid, "q", "en", follow_with_pipeline=True)
        assert counts == {"clustering": 0, "kg": 0}, "the search computed a map beside the host"
        _host(cross_encoder="running", clustering="pending", knowledge_graph="pending")
        during_ce["do"] = _host_moves(cross_encoder="done", clustering="done", knowledge_graph="running")
        P._post_search_background(sid, "q", "en", follow_with_pipeline=True)
        assert counts == {"clustering": 0, "kg": 0}

        # The host dies before reaching them: nothing read the corpus, the search computes both.
        _host(cross_encoder="running", clustering="pending", knowledge_graph="pending")

        def _dies():
            P._user_scenario_pipeline_jobs[sid]["overall_status"] = "error"
        during_ce["do"] = _dies
        P._post_search_background(sid, "q", "en", follow_with_pipeline=True)
        assert counts == {"clustering": 1, "kg": 1}

        # No pipeline when the corpus was written, one started by a pin during the
        # cross-encoder: its maps are still to come, they stay with it.
        P._user_scenario_pipeline_jobs.pop(sid, None)
        during_ce["do"] = lambda: _host(ingest="running", clustering="pending", knowledge_graph="pending")
        P._post_search_background(sid, "q", "en", follow_with_pipeline=True)
        assert counts == {"clustering": 1, "kg": 1}
        # The clustering already done when the corpus was written read the previous one.
        _host(clustering="done", knowledge_graph="pending")
        during_ce["do"] = _host_moves(knowledge_graph="running")
        P._post_search_background(sid, "q", "en", follow_with_pipeline=True)
        assert counts == {"clustering": 2, "kg": 1}
    finally:
        P._user_scenario_pipeline_jobs.pop(sid, None)
        P._user_scenario_populate_jobs.pop(sid, None)


# ── A1-06: the generators and the annotation wait for the threshold like the PICO ──
def test_the_generators_and_the_annotation_wait_for_the_threshold():
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert "_precompute_concept_graph(scenario_id, extract=not _enrich_waits)" in src
    for step in ("variables", "actions"):
        assert f'update_step("{step}", "skipped", reason=_WAIT_REASON)' in src, step
    # The report waits inside its step, the corpus portrait beside it does not (next test).
    assert '_evidence_step(scenario_id, lang or "fr", _enrich_waits, _WAIT_REASON, update_step)' in src
    assert 'update_step("evidence", "skipped", reason=wait_reason, portrait=_portrait)' \
        in inspect.getsource(P._evidence_step)


def test_the_corpus_portrait_is_built_while_the_report_waits_for_the_threshold(monkeypatch):
    """The portrait is SQL: it costs nothing, and it is what the Evidence tab waits ten to
    fourteen seconds for. The wait skipped the whole step, portrait included; only the
    report, a model call on the relevant subset, waits for the threshold (review of WP-08)."""
    stored, asked, steps = [], [], []
    monkeypatch.setattr(EV, "_build_evidence_brief", lambda sid: {"n_articles": 3})
    monkeypatch.setattr(EV, "store_evidence_brief", lambda sid, brief: stored.append(brief) or True)
    monkeypatch.setattr(EV, "_generate_evidence_brief_llm",
                        lambda sid, lang=None, **k: asked.append(lang) or {"_meta": {}})

    def _update(step, status, **kw):
        steps.append((step, status, kw))

    P._evidence_step("usr-wp08-portrait", "en", True, "waiting", _update)
    assert stored == [{"n_articles": 3}], "the free portrait waited with the paid report"
    assert asked == [], "the report was paid on a subset nobody chose"
    assert steps[-1] == ("evidence", "skipped", {"reason": "waiting", "portrait": True})

    # The threshold chosen: both, the step done.
    stored.clear()
    P._evidence_step("usr-wp08-portrait", "en", False, "waiting", _update)
    assert stored == [{"n_articles": 3}] and asked == ["en"]
    assert steps[-1][:2] == ("evidence", "done")
    # A report that comes back in error is a step in error: it read "done".
    monkeypatch.setattr(EV, "_generate_evidence_brief_llm", lambda sid, lang=None, **k: {"error": "quota"})
    P._evidence_step("usr-wp08-portrait", "en", False, "waiting", _update)
    assert steps[-1] == ("evidence", "error", {"error": "quota"})
    # A portrait that fails costs neither the step nor the report.
    monkeypatch.setattr(EV, "_build_evidence_brief", lambda sid: (_ for _ in ()).throw(RuntimeError("slow")))
    P._evidence_step("usr-wp08-portrait", "en", True, "waiting", _update)
    assert steps[-1] == ("evidence", "skipped", {"reason": "waiting", "portrait": False})


def test_the_actions_are_served_from_cache_while_their_context_is_unchanged(seeded, monkeypatch):
    import api.digest as DG
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = %s", (SID,))
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: _ChatClient({"recommended_actions": ["Test wastewater weekly", "Report RSV peaks",
                                                                             "Share the data", "Review the thresholds"]},
                                                    calls))
    monkeypatch.setattr(DG, "corpus_digest", lambda sid, thr=None: {"n_articles": 3})
    monkeypatch.setattr(DG, "digest_to_prompt", lambda d: "")
    monkeypatch.setattr(DG, "digest_coverage_note", lambda d, n: "")

    first = A._generate_recommended_actions(SID, lang="en")
    assert len(first) == 4 and len(calls) == 1
    second = A._generate_recommended_actions(SID, lang="en")
    assert second == first and len(calls) == 1, "an unchanged context was sent to the model again"
    # The stored actions carry the fingerprint of their context, per language.
    with seeded.cursor() as cur:
        cur.execute("SELECT recommended_actions_json FROM scenario_settings WHERE scenario_id = %s", (SID,))
        stored = cur.fetchone()[0]
    assert set(stored["_fingerprints"]) == {"en"} and stored["en"] == first
    assert A._actions_by_lang(stored, None) == {"en": first}       # the readers ignore the fingerprints
    # Another language is another context; a changed corpus too; `force` always regenerates.
    A._generate_recommended_actions(SID, lang="fr")
    assert len(calls) == 2
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = 0.1 WHERE scenario_id = %s AND document_id = 9903",
                    (SID,))
    A._generate_recommended_actions(SID, lang="en")
    assert len(calls) == 3
    A._generate_recommended_actions(SID, lang="en", force=True)
    assert len(calls) == 4
    # And the route serves them without a job.
    from fastapi.testclient import TestClient
    body = TestClient(main.app).get(f"/scenarios/{SID}/recommended-actions?lang=en").json()
    assert body["status"] == "ready" and len(body["actions"]) == 4


def _output_states(lang: str = "en") -> dict:
    from api.outputs import scenario_outputs
    return {r["key"]: r["state"] for r in scenario_outputs(SID, lang=lang)["outputs"]}


def test_actions_served_from_cache_are_dated_and_the_rebuild_clears_their_staleness(seeded, monkeypatch):
    """A scoring pass that notes papers below the threshold dates the corpus without
    changing the actions' context. Served from the cache without a date, the actions read
    "older than the corpus" for good, on the card and in the readiness panel, and the
    panel's rebuild, served by the same cache, changed nothing (review of WP-08). The hit
    now dates them, as the report's does."""
    import api.digest as DG
    from fastapi.testclient import TestClient
    from api.outputs import _rebuild_steps
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = %s", (SID,))
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: _ChatClient({"recommended_actions": ["Test wastewater weekly",
                                                                             "Report RSV peaks"]}, calls))
    monkeypatch.setattr(DG, "corpus_digest", lambda sid, thr=None: {"n_articles": 3})
    monkeypatch.setattr(DG, "digest_to_prompt", lambda d: "")
    monkeypatch.setattr(DG, "digest_coverage_note", lambda d, n: "")
    A._generate_recommended_actions(SID, lang="en")
    assert len(calls) == 1

    # The corpus moved an hour ago, the actions were written yesterday: stale, everywhere.
    with seeded.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET actions_generated_at = NOW() - interval '1 day',"
                    " corpus_moved_at = NOW() - interval '1 hour' WHERE scenario_id = %s", (SID,))
    client = TestClient(main.app)
    assert client.get(f"/scenarios/{SID}/recommended-actions?lang=en").json()["stale"] is True
    assert _output_states()["actions"] == "stale"

    # The panel's rebuild runs the same generator: the cache answers, and dates them.
    _rebuild_steps(SID, "en")["actions"]()
    assert len(calls) == 1, "an unchanged context was sent to the model again"
    assert client.get(f"/scenarios/{SID}/recommended-actions?lang=en").json()["stale"] is False
    assert _output_states()["actions"] == "ready"


def test_a_relevant_paper_without_a_pico_is_part_of_the_actions_context(seeded, monkeypatch):
    """The actions' fingerprint covered only the relevant papers WITH a PICO, while their
    prompt is written over the digest of every relevant paper. A paper without a PICO
    entering the relevant subset (included by hand, linked while its PICO was still
    queued) left it unchanged, and since a hit dates the actions, the card and the panel
    called current actions that had never read it (review of WP-08). The fingerprint now
    covers every relevant paper, and which of them carry a PICO."""
    import api.digest as DG
    from api.outputs import _rebuild_steps
    from api.scenario_store import mark_corpus_moved
    pico = json.dumps({"O": "RSV detection", "key_finding": "RSV is found in sewage."})
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = CASE WHEN document_id = 9903"
                    " THEN 0.1 ELSE 0.9 END WHERE scenario_id = %s", (SID,))
        cur.execute("UPDATE literature_document SET pico_json = %s WHERE id IN (9901, 9902)", (pico,))
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: _ChatClient({"recommended_actions": ["Test wastewater weekly",
                                                                             "Report RSV peaks"]}, calls))
    monkeypatch.setattr(DG, "corpus_digest", lambda sid, thr=None: {"n_articles": 3})
    monkeypatch.setattr(DG, "digest_to_prompt", lambda d: "")
    monkeypatch.setattr(DG, "digest_coverage_note", lambda d, n: "")
    A._generate_recommended_actions(SID, lang="en")
    assert len(calls) == 1

    # A paper without a PICO enters the relevant subset, the corpus moves, the panel rebuilds.
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = %s"
                    " AND document_id = 9903", (SID,))
    with main.engine.begin() as c:
        mark_corpus_moved(c, SID)
    _rebuild_steps(SID, "en")["actions"]()
    assert len(calls) == 2, "actions that never read the new paper were dated as current"
    # Its PICO arrives, the subset unchanged: the reproduced lines and the digest change too.
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET pico_json = %s WHERE id = 9903", (pico,))
    A._generate_recommended_actions(SID, lang="en")
    assert len(calls) == 3
    # Nothing moves: the cache answers.
    A._generate_recommended_actions(SID, lang="en")
    assert len(calls) == 3
    assert _output_states()["actions"] == "ready"


# ── A6-06, A6-09: a reused spec costs nothing and keeps what it had ──────────
def _store_spec(conn, fingerprint: str) -> None:
    spec = {"primary_outcome": {"name": "RSV detection"}, "predictor_variables": [],
            "model_spec": {"outcome": {"machine_name": "rsv_detected"}},
            "_meta": {"evidence_fingerprint": fingerprint, "generated_at": "2026-10-01T00:00:00+00:00",
                      "validation_status": "validated"}}
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO scenario_settings (scenario_id, variables_json, variables_validated, variables_generated_at,
                                           variables_lang, variables_i18n, seir_projection_json, updated_at)
            VALUES (%s, %s, TRUE, '2026-10-01 00:00:00', 'fr', %s, %s, NOW())
            ON CONFLICT (scenario_id) DO UPDATE
            SET variables_json = EXCLUDED.variables_json, variables_validated = TRUE,
                variables_generated_at = '2026-10-01 00:00:00', variables_lang = 'fr',
                variables_i18n = EXCLUDED.variables_i18n, seir_projection_json = EXCLUDED.seir_projection_json
        """, (SID, json.dumps(spec), json.dumps({"en": {"primary_outcome": {"name": "RSV detection"}}}),
              # A projection as the app now caches it: with `is_demo`, which every payload
              # carries since WP-12 (one without it was written before and reads stale).
              json.dumps({"applicable": True, "is_demo": False, "series": []})))


def test_a_reused_spec_is_recognised_before_any_paid_fetch_and_keeps_its_validation(seeded, monkeypatch):
    import api.digest as DG
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = %s", (SID,))
    thr = V._get_scenario_threshold(SID)
    ids = [a["id"] for a in V._get_above_threshold_articles(SID, thr, full_rows=0)]
    assert sorted(ids) == sorted(IDS)
    fingerprint = R._evidence_fingerprint(ids, thr, "fr", V.VARIABLES_CONTEXT_VERSION)[:16]
    _store_spec(seeded, fingerprint)

    heavy: list = []
    real = V._get_above_threshold_articles

    def _counting(scenario_id, threshold=None, **kw):
        if kw.get("include_fulltext"):
            heavy.append(kw)
        return real(scenario_id, threshold, **kw)
    monkeypatch.setattr(V, "_get_above_threshold_articles", _counting)
    monkeypatch.setattr(DG, "corpus_digest", lambda *a, **k: (_ for _ in ()).throw(AssertionError("the digest was paid")))
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("the model was called")))
    phases: list = []
    out = V._generate_variables_from_pico(SID, lang="fr", progress=phases.append)
    assert out["_meta"]["reused"] is True and out["model_spec"]["outcome"]["machine_name"] == "rsv_detected"
    assert heavy == [], "the full-text retrieval (an embedding call) was paid before the fingerprint was read"
    assert phases == ["context", "done"]
    with seeded.cursor() as cur:
        cur.execute("SELECT variables_validated, variables_i18n IS NOT NULL, variables_generated_at,"
                    " seir_projection_json IS NOT NULL,"
                    " variables_confirmed_at >= LOCALTIMESTAMP - interval '5 minutes'"
                    " FROM scenario_settings WHERE scenario_id = %s", (SID,))
        validated, has_i18n, generated_at, has_projection, confirmed_now = cur.fetchone()
    assert validated is True and has_i18n and has_projection, "reusing the spec demoted it or wiped its caches"
    # The reuse is RECORDED (the panel reads it), in its own column: the spec's writing date,
    # which the Variables tab prints as the date of the human validation, does not move.
    assert generated_at.strftime("%Y-%m-%d") == "2026-10-01", "the reuse rewrote the date of the validation"
    assert confirmed_now is True, "the reuse was not recorded"
    with seeded.cursor() as cur:
        cur.execute("SELECT variables_json FROM scenario_settings WHERE scenario_id = %s", (SID,))
        assert cur.fetchone()[0]["_meta"]["generated_at"] == "2026-10-01T00:00:00+00:00"

    # A changed evidence (one article left the relevant subset) regenerates: the fetch is paid.
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = 0.1 WHERE scenario_id = %s AND document_id = 9903",
                    (SID,))
    monkeypatch.setattr(DG, "corpus_digest", lambda *a, **k: {"n_articles": 2})
    monkeypatch.setattr(DG, "digest_to_prompt", lambda d: "")
    monkeypatch.setattr(DG, "digest_coverage_note", lambda d, n: "")
    calls: list = []
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: _ChatClient({"primary_outcome": {"name": "x", "machine_name": "x",
                                                                         "task_type": "classification"},
                                                     "predictor_variables": []}, calls))
    out2 = V._generate_variables_from_pico(SID, lang="fr")
    assert "error" not in out2 and len(heavy) == 1 and len(calls) == 1


def test_the_pipeline_keeps_the_projection_of_a_reused_spec():
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert "_default_seir_projection(scenario_id, refresh=not _spec_reused)" in src


def test_a_reused_spec_is_dated_so_the_panel_and_its_rebuild_converge(seeded, monkeypatch):
    """Reused without a date, the active spec read "older than the corpus" after any pass
    that dated the corpus without changing the relevant subset, and the panel's rebuild,
    which falls back on the same reuse, left it so (review of WP-08). The reuse records
    that the spec is still current, and the projection that was current for it is current
    with it: recomputing it would give the same curves."""
    import api.digest as DG
    from api.outputs import _rebuild_steps
    from api.seir import _seir_cache_read
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = %s", (SID,))
    thr = V._get_scenario_threshold(SID)
    ids = [a["id"] for a in V._get_above_threshold_articles(SID, thr, full_rows=0)]
    _store_spec(seeded, R._evidence_fingerprint(ids, thr, "fr", V.VARIABLES_CONTEXT_VERSION)[:16])
    with seeded.cursor() as cur:
        # The projection was computed after the spec; the corpus moved since, both read stale.
        cur.execute("UPDATE scenario_settings SET seir_projection_generated_at = '2026-10-02 00:00:00',"
                    " corpus_moved_at = '2026-10-15 00:00:00' WHERE scenario_id = %s", (SID,))
    states = _output_states("fr")
    assert states["variables"] == "stale" and states["seir"] == "stale"
    monkeypatch.setattr(DG, "corpus_digest", lambda *a, **k: (_ for _ in ()).throw(AssertionError("the digest was paid")))
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("the model was called")))

    _rebuild_steps(SID, "fr")["variables"]()
    states = _output_states("fr")
    assert states["variables"] == "ready", "the rebuild left the reused spec stale"
    assert states["seir"] == "ready"
    assert _seir_cache_read(SID) is not None, "the projection of the reused spec reads stale"
    with seeded.cursor() as cur:
        cur.execute("SELECT variables_validated, variables_i18n IS NOT NULL, variables_generated_at,"
                    " seir_projection_generated_at FROM scenario_settings WHERE scenario_id = %s", (SID,))
        validated, has_i18n, spec_at, seir_at = cur.fetchone()
    assert (validated, has_i18n) == (True, True)
    # Neither writing date moved: the confirmation is read beside them, never written in them.
    assert spec_at.strftime("%Y-%m-%d") == "2026-10-01" and seir_at.strftime("%Y-%m-%d") == "2026-10-02"

    # A projection already older than its spec stays older: it is not revived.
    with seeded.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET seir_projection_generated_at = '2026-09-30 00:00:00'"
                    " WHERE scenario_id = %s", (SID,))
    assert V._confirm_spec_is_current(SID) is True
    with seeded.cursor() as cur:
        cur.execute("SELECT seir_projection_generated_at, variables_generated_at FROM scenario_settings"
                    " WHERE scenario_id = %s", (SID,))
        seir_at, spec_at = cur.fetchone()
    assert seir_at.strftime("%Y-%m-%d") == "2026-09-30" and spec_at > seir_at
    assert _seir_cache_read(SID) is None
    states = _output_states("fr")
    assert states["variables"] == "ready" and states["seir"] == "stale"


def test_the_reuse_never_redates_the_human_validation(seeded, monkeypatch):
    """`variables_generated_at` is not only a freshness date: the Variables tab prints it in
    "Variables & Model validated by a human reviewer on <date>", and the model spec and the
    proposal report serve it as the spec's date. Restamped by every reuse, a spec validated
    on 1 October read "validated on" the day of the last pipeline run, a validation nobody
    made (review of WP-08). The reuse is recorded in `variables_confirmed_at`."""
    from fastapi.testclient import TestClient
    import api.digest as DG
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = %s", (SID,))
    thr = V._get_scenario_threshold(SID)
    ids = [a["id"] for a in V._get_above_threshold_articles(SID, thr, full_rows=0)]
    _store_spec(seeded, R._evidence_fingerprint(ids, thr, "fr", V.VARIABLES_CONTEXT_VERSION)[:16])
    monkeypatch.setattr(DG, "corpus_digest", lambda *a, **k: (_ for _ in ()).throw(AssertionError("the digest was paid")))
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("the model was called")))
    client = TestClient(main.app)
    for _ in range(2):                                   # the pipeline, then a panel rebuild
        assert V._generate_variables_from_pico(SID, lang="fr")["_meta"]["reused"] is True
        body = client.get(f"/scenarios/{SID}/variables?lang=fr").json()
        assert body["_validated"] is True
        assert body["_generated_at"].startswith("2026-10-01"), "the banner dates a validation nobody made"
    # The panel reads the confirmation; nothing else does.
    body_src = inspect.getsource(V._confirm_spec_is_current).split('"""', 2)[2]   # past the docstring
    assert "variables_confirmed_at = NOW()" in body_src and "variables_generated_at" not in body_src
    from api import outputs as O
    stamps = {o["key"]: o["stamp"] for o in O.OUTPUTS if o["shape"] == O.ARTEFACT}
    assert stamps["variables"] == O.SPEC_CURRENT_AT and "variables_confirmed_at" in O.SPEC_CURRENT_AT
    assert stamps["seir"] == O.SEIR_CURRENT_AT


# ── A6-10: the per-article cache is keyed by the disease ──────────────────────
def test_the_epidemic_cache_is_keyed_by_the_disease_not_the_scenario_name():
    row = {"id": 1, "epi_params_json": {"v": V.EPI_PARAM_VERSION, "hint": "Scenario 4_MPOX, Susceptibility/Exposure",
                                        "src": "abstract", "disease": "mpox", "parameters": []}}
    # The same scenario renamed, or a sibling: punctuation, case and spacing differ, the disease does not.
    assert V._epi_cache_hit(row, "scenario 4 mpox susceptibility exposure") is not None
    assert V._epi_cache_hit(row, "Scenario 4_MPOX, Susceptibility/Exposure") is not None
    assert V._epi_cache_hit(row, "Avian influenza H5N1 in poultry workers") is None
    assert V._epi_hint_key(None) is None and V._epi_hint_key("  ") is None
    assert V._epi_hint_key("Grippe aviaire H5N1") == V._epi_hint_key("grippe aviaire h5n1")


# ── A6-02: the extraction endpoint answers `started`, one pass at a time ──────
def test_the_extraction_endpoint_answers_started_and_runs_one_pass_at_a_time(seeded, monkeypatch):
    from fastapi.testclient import TestClient
    gate = threading.Event()
    runs: list = []

    def _slow(scenario_id, max_articles=0, progress=None):
        runs.append(scenario_id)
        progress({"phase": "epidemic_parameters", "batches_done": 1, "batches": 2})
        gate.wait(10)
        return {"status": "ok", "parameters": {"r0": {"value": 1.2}}}
    monkeypatch.setattr(V, "_run_epidemic_parameter_extraction", _slow)
    V._EPI_EXTRACT_JOBS.pop(SID, None)
    client = TestClient(main.app)
    try:
        body = client.post(f"/scenarios/{SID}/epidemic-parameters/extract", headers=HDR).json()
        assert body["status"] == "started"
        deadline = time.time() + 5
        while time.time() < deadline and not runs:
            time.sleep(0.02)
        again = client.post(f"/scenarios/{SID}/epidemic-parameters/extract", headers=HDR).json()
        assert again["status"] == "already_running" and len(runs) == 1
        status = client.get(f"/scenarios/{SID}/epidemic-parameters/extract/status").json()
        assert status["status"] == "running" and status["batches_done"] == 1
    finally:
        gate.set()
    deadline = time.time() + 5
    while time.time() < deadline and V._EPI_EXTRACT_JOBS[SID]["status"] == "running":
        time.sleep(0.02)
    status = client.get(f"/scenarios/{SID}/epidemic-parameters/extract/status").json()
    assert status["status"] == "done" and status["result"]["parameters"]["r0"]["value"] == 1.2
    # `wait=true` keeps a synchronous answer for the scripts.
    body = client.post(f"/scenarios/{SID}/epidemic-parameters/extract?wait=true", headers=HDR).json()
    assert body["status"] == "done" and body["result"]["status"] == "ok" and len(runs) == 2
    # A pass that lost its process reads `stalled`, not `running` forever.
    V._EPI_EXTRACT_JOBS[SID] = {"status": "running", "started_at": time.time() - V.EPI_EXTRACT_STALE_S - 1,
                                "heartbeat": time.time() - V.EPI_EXTRACT_STALE_S - 1}
    assert client.get(f"/scenarios/{SID}/epidemic-parameters/extract/status").json()["status"] == "stalled"
    V._EPI_EXTRACT_JOBS.pop(SID, None)


# ── A4-22: a pin does not relaunch a finished pipeline that read the same thing ──
def test_the_pin_does_not_relaunch_a_finished_pipeline_that_read_the_same_question(seeded, monkeypatch):
    launched: list = []
    patch_app(monkeypatch, "_run_user_scenario_full_pipeline", lambda *a, **k: launched.append(a))
    sha = S.pipeline_run_sha(SID, QUERY, "fr")
    with seeded.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'done', pipeline_done_at = NOW(),"
                    " pipeline_done_read_at = NOW(), pipeline_done_sha = %s WHERE id = %s", (sha, SID))
    S._user_scenario_pipeline_jobs.pop(SID, None)

    assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "up_to_date"
    time.sleep(0.05)
    assert launched == []
    # Another language of production, a moved corpus, or an explicit request: it runs.
    assert S._launch_full_pipeline(SID, lang="en", only_if_changed=True) == "started"
    S._user_scenario_pipeline_jobs.pop(SID, None)
    with seeded.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_done_read_at = NOW() - interval '1 hour' WHERE id = %s",
                    (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, corpus_moved_at, updated_at) VALUES (%s, NOW(), NOW())"
                    " ON CONFLICT (scenario_id) DO UPDATE SET corpus_moved_at = NOW()", (SID,))
    assert S._pipeline_is_current(SID, QUERY, "fr") is False
    assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "started"
    S._user_scenario_pipeline_jobs.pop(SID, None)
    with seeded.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET corpus_moved_at = NULL WHERE scenario_id = %s", (SID,))
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'done', pipeline_done_read_at = NOW()"
                    " WHERE id = %s", (SID,))
    assert S._pipeline_is_current(SID, QUERY, "fr") is True
    assert S._launch_full_pipeline(SID, lang="fr") == "started"          # the explicit POST always runs
    S._user_scenario_pipeline_jobs.pop(SID, None)
    # A sha with no read mark does not say since when the run read: it is not current.
    with seeded.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'done', pipeline_done_read_at = NULL WHERE id = %s",
                    (SID,))
    assert S._pipeline_is_current(SID, QUERY, "fr") is False


def test_the_pin_routes_ask_for_a_launch_only_if_something_changed(seeded, monkeypatch):
    from fastapi.testclient import TestClient
    seen: list = []
    patch_app(monkeypatch, "_launch_full_pipeline",
              lambda sid, max_results=0, lang=None, only_if_changed=False: seen.append((sid, only_if_changed)) or "up_to_date")
    r = TestClient(main.app).patch(f"/user-scenarios/{SID}", json={"pinned": True}, headers=HDR)
    assert r.status_code == 200, r.text
    assert seen == [(SID, True)]
    src = inspect.getsource(S.create_user_scenario) if hasattr(S, "create_user_scenario") else inspect.getsource(S)
    assert "_launch_full_pipeline(existing, lang=lang, only_if_changed=True)" in src


def test_one_column_dates_the_last_run_that_completed_and_the_sha_goes_with_it(seeded, monkeypatch):
    """`pipeline_done_at` has one meaning for the pin (WP-08) and for the restart (#419): the
    end of the last run that completed. The sha is written with it, and only with it: a run
    stopped by the daily ceiling, or whose extraction still runs, has not completed, so it
    writes no date and clears the sha of the run before, whose outputs it rewrote; the end of
    the extraction writes both; a move of the corpus after the run began reading withholds
    the sha, as at the end of the run."""
    from api.scenario_store import mark_corpus_moved
    with seeded.cursor() as cur:
        cur.execute("ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_budget_paused_at TIMESTAMPTZ")
    sha = S.pipeline_run_sha(SID, QUERY, "fr")

    def _state():
        with seeded.cursor() as cur:
            cur.execute("SELECT pipeline_done_at > NOW() - interval '1 hour', pipeline_done_sha,"
                        " pipeline_budget_paused_at IS NOT NULL, pipeline_done_read_at > NOW() - interval '1 hour'"
                        " FROM user_scenarios WHERE id = %s", (SID,))
            return cur.fetchone()

    def _a_previous_run():
        with seeded.cursor() as cur:
            cur.execute("UPDATE user_scenarios SET pipeline_status = 'done', pipeline_budget_paused_at = NULL,"
                        " pipeline_done_at = NOW() - interval '1 day', pipeline_done_sha = %s,"
                        " pipeline_done_read_at = NOW() - interval '1 day' WHERE id = %s", (sha, SID))

    _a_previous_run()
    P._persist_pipeline_end(SID, "done", step="done", progress=100, budget_paused_at=time.time(), done_sha=sha,
                            read_from=P._pipeline_read_mark(SID))
    assert _state() == (False, None, True, None), "a run stopped by the ceiling is not a completed run"

    _a_previous_run()
    P._persist_pipeline_end(SID, "done", step="done", progress=100, extraction_left_running=True, done_sha=sha,
                            read_from=P._pipeline_read_mark(SID))
    assert _state() == (False, None, False, None), "the end of the extraction says whether the run completed"
    P._close_pipeline_after_extraction(SID, None, done_sha=sha, read_from=P._pipeline_read_mark(SID))
    assert _state() == (True, sha, False, True), "the sha goes with the moment the run began reading"
    assert S._pipeline_is_current(SID, QUERY, "fr") is True

    _a_previous_run()
    read_from = P._pipeline_read_mark(SID)
    with main.engine.begin() as c:
        mark_corpus_moved(c, SID)
    P._persist_pipeline_end(SID, "done", step="done", progress=100, done_sha=sha, read_from=read_from)
    assert _state() == (True, None, False, None), "a move the run never read was recorded as read"
    assert S._pipeline_is_current(SID, QUERY, "fr") is False

    # A run whose read mark could not be taken writes no sha: it cannot say since when it read.
    P._persist_pipeline_end(SID, "done", step="done", progress=100, done_sha=sha, read_from=None)
    assert _state() == (True, None, False, None)


def test_the_pin_compares_the_corpus_with_the_read_mark_not_the_end_of_the_run(seeded, monkeypatch):
    """`corpus_moved_at` is NOW() of the mover's transaction: a search relaunched while the
    run wrote its generators starts its link transaction after the run's read mark R, before
    the end-of-run transaction T0, and commits after T0 has read `corpus_moved_at`. The sha is
    written, and the move is dated Tm with R < Tm < T0. Compared with `pipeline_done_at` (T0),
    the move read as older than the run and the pin answered `up_to_date` on a brief that never
    read it; compared with the read mark kept beside the sha, the pin relaunches (review of the
    WP-08 integration)."""
    sha = S.pipeline_run_sha(SID, QUERY, "fr")
    read_from = P._pipeline_read_mark(SID)
    time.sleep(0.02)
    P._persist_pipeline_end(SID, "done", step="done", progress=100, done_sha=sha, read_from=read_from)
    assert S._pipeline_is_current(SID, QUERY, "fr") is True
    # The mover commits now, dated between the read mark and the end of the run.
    with seeded.cursor() as cur:
        cur.execute("SELECT pipeline_done_read_at < pipeline_done_at FROM user_scenarios WHERE id = %s", (SID,))
        assert cur.fetchone()[0], "the end of the run comes after its read mark"
        cur.execute("INSERT INTO scenario_settings (scenario_id, corpus_moved_at, updated_at)"
                    " SELECT id, pipeline_done_read_at + (pipeline_done_at - pipeline_done_read_at) / 2, NOW()"
                    " FROM user_scenarios WHERE id = %s ON CONFLICT (scenario_id)"
                    " DO UPDATE SET corpus_moved_at = EXCLUDED.corpus_moved_at", (SID,))
        cur.execute("SELECT us.pipeline_done_sha IS NOT NULL, ss.corpus_moved_at < us.pipeline_done_at"
                    " FROM user_scenarios us JOIN scenario_settings ss ON ss.scenario_id = us.id WHERE us.id = %s",
                    (SID,))
        assert cur.fetchone() == (True, True), "the late move is dated before the end of the run"
    assert S._pipeline_is_current(SID, QUERY, "fr") is False, "a move the run never read was taken as read"
    launched: list = []
    patch_app(monkeypatch, "_run_user_scenario_full_pipeline", lambda *a, **k: launched.append(a))
    S._user_scenario_pipeline_jobs.pop(SID, None)
    try:
        assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "started"
    finally:
        S._user_scenario_pipeline_jobs.pop(SID, None)


def test_a_pin_while_the_runs_extraction_still_runs_does_not_relaunch_it(seeded, monkeypatch):
    """A run that waited EXTRACTION_WAIT_S and ended with its extraction still running writes no
    date and no sha until the extraction ends (#419), which can take hours on a large corpus.
    A pin that changed nothing then found no sha and relaunched a full pipeline next to the
    running extraction: the search again, the PICO and metadata of new links, the clustering and
    the generators, to meet the same partial extraction (A4-22). The pin now reads what the run
    read while the extraction runs; a changed language, a corpus moved since the run began
    reading, or an extraction stopped by the ceiling still relaunch."""
    import api.extraction as EX
    from api.scenario_store import mark_corpus_moved
    with seeded.cursor() as cur:
        cur.execute("ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_budget_paused_at TIMESTAMPTZ")
    _choose_threshold(seeded)

    def _the_extraction_is_still_running():
        # What the extraction step leaves when its wait is over and the job runs on.
        P._user_scenario_pipeline_jobs[SID]["steps"]["extraction"] = {"status": "running", "still_running": True}
    run = _light_pipeline(monkeypatch, during_evidence=_the_extraction_is_still_running)
    hooks: list = []
    monkeypatch.setattr(EX, "when_extraction_ends", lambda sid, cb: hooks.append(cb) or True)
    launched: list = []
    patch_app(monkeypatch, "_run_user_scenario_full_pipeline", lambda *a, **k: launched.append(a))
    from fastapi.testclient import TestClient
    client = TestClient(main.app)
    sha = S.pipeline_run_sha(SID, QUERY, "fr")

    def _db():
        with seeded.cursor() as cur:
            cur.execute("SELECT pipeline_status, pipeline_done_at IS NOT NULL, pipeline_done_sha"
                        " FROM user_scenarios WHERE id = %s", (SID,))
            return cur.fetchone()
    S._user_scenario_pipeline_jobs.pop(SID, None)
    try:
        run(SID, QUERY, {}, lang="fr")
        assert P._user_scenario_pipeline_jobs[SID]["overall_status"] == "done" and len(hooks) == 1
        assert _db() == ("done", False, None), "no date and no sha before the extraction ends (#419)"
        assert S._pipeline_is_current(SID, QUERY, "fr") is False

        # Pinned while the extraction runs, with nothing changed: no launch, by either route.
        assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "up_to_date"
        r = client.patch(f"/user-scenarios/{SID}?lang=fr", json={"pinned": True}, headers=HDR)
        assert r.status_code == 200, r.text
        time.sleep(0.05)
        assert launched == [], "a pin relaunched a full pipeline next to the running extraction"
        # Another language, or a move of the corpus since the run began reading: it would run.
        assert S._pipeline_awaits_its_extraction(SID, QUERY, "en") is False
        with main.engine.begin() as c:
            mark_corpus_moved(c, SID)
        assert S._pipeline_awaits_its_extraction(SID, QUERY, "fr") is False
        with seeded.cursor() as cur:
            cur.execute("UPDATE scenario_settings SET corpus_moved_at = NULL WHERE scenario_id = %s", (SID,))
        assert S._pipeline_awaits_its_extraction(SID, QUERY, "fr") is True

        # The extraction goes to the end: the date and the sha are in the database, the entry goes.
        hooks.pop()(None)
        assert _db() == ("done", True, sha)
        assert SID not in S._pipelines_awaiting_extraction
        assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "up_to_date"

        # Another run whose extraction the ceiling stops: nothing written, the pin relaunches.
        S._user_scenario_pipeline_jobs.pop(SID, None)
        run(SID, QUERY, {}, lang="fr")
        assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "up_to_date"
        monkeypatch.setattr(SB, "budget_pause_resumes_alone", lambda sid: False)
        hooks.pop()(f"calls refused: {llm_usage.COST_CEILING_MARKER} ($10.04 of $10.00 today)")
        assert SID not in S._pipelines_awaiting_extraction
        assert _db()[2] is None
        assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "started"
        _wait_for(launched, 1)
        assert len(launched) == 1
    finally:
        S._user_scenario_pipeline_jobs.pop(SID, None)
        S._user_scenario_populate_jobs.pop(SID, None)
        S._pipelines_awaiting_extraction.pop(SID, None)


def test_a_finished_pipeline_writes_what_it_read(seeded, monkeypatch):
    P._persist_pipeline_end(SID, "done", step="done", progress=100, article_count=3,
                            done_sha=S.pipeline_run_sha(SID, QUERY, "fr"), read_from=P._pipeline_read_mark(SID))
    with seeded.cursor() as cur:
        cur.execute("SELECT pipeline_status, pipeline_done_sha, pipeline_done_at IS NOT NULL FROM user_scenarios WHERE id = %s",
                    (SID,))
        status, sha, dated = cur.fetchone()
    assert status == "done" and sha == S.pipeline_run_sha(SID, QUERY, "fr") and dated
    assert S._pipeline_is_current(SID, QUERY, "fr") is True
    assert 'done_sha=_done_sha' in inspect.getsource(P._run_user_scenario_full_pipeline)


def test_only_a_run_that_produced_its_outputs_tells_the_pin_it_is_current(seeded, monkeypatch):
    """The sha was written for every run that ended `done`: a pin then answered
    `up_to_date` for a run whose brief, variables and actions had failed during a quota
    pause, for one that waited for a threshold applied while it ran, and for a review
    turned into a model whose variables were never generated (review of WP-08)."""
    src = inspect.getsource(P._run_user_scenario_full_pipeline)       # read before it is patched
    ok = {"ingest": {"status": "done"}, "evidence": {"status": "done"},
          "actions": {"status": "skipped", "reason": "no key"}}
    assert P.pipeline_produced_its_outputs(ok, False, False) is True
    assert P.pipeline_produced_its_outputs({**ok, "variables": {"status": "error"}}, False, True) is False
    # Waited for a threshold that is chosen now: the generators never ran on it.
    assert P.pipeline_produced_its_outputs(ok, True, True) is False
    # Waited, and nobody has chosen since: the same run again would skip the same steps.
    assert P.pipeline_produced_its_outputs(ok, True, False) is True
    assert P.pipeline_produced_its_outputs(None, False, False) is True

    launched: list = []
    patch_app(monkeypatch, "_run_user_scenario_full_pipeline", lambda *a, **k: launched.append(a))
    S._user_scenario_pipeline_jobs.pop(SID, None)
    sha = S.pipeline_run_sha(SID, QUERY, "fr")
    P._persist_pipeline_end(SID, "done", step="done", progress=100, article_count=3, done_sha=sha,
                            read_from=P._pipeline_read_mark(SID))
    assert S._pipeline_is_current(SID, QUERY, "fr") is True
    # A run that ends without its outputs clears the sha of the run before it: the pin relaunches.
    P._persist_pipeline_end(SID, "done", step="done", progress=100, article_count=3, done_sha=None,
                            read_from=P._pipeline_read_mark(SID))
    assert S._pipeline_is_current(SID, QUERY, "fr") is False
    assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "started"
    S._user_scenario_pipeline_jobs.pop(SID, None)

    # The kind decides the steps (a review skips the variables): it is in the sha.
    P._persist_pipeline_end(SID, "done", step="done", progress=100, article_count=3, done_sha=sha,
                            read_from=P._pipeline_read_mark(SID))
    with seeded.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET kind = 'review' WHERE id = %s", (SID,))
    assert S.pipeline_run_sha(SID, QUERY, "fr") != sha
    assert S._pipeline_is_current(SID, QUERY, "fr") is False

    # The end of the run asks before writing, and a generator that comes back empty or in
    # error is a step in error, not "done".
    assert 'pipeline_produced_its_outputs(_user_scenario_pipeline_jobs[scenario_id].get("steps"),' in src
    assert 'scenario_threshold_info(scenario_id)["chosen"]' in src
    assert 'update_step("variables", "error", error=str(_vars["error"])[:500])' in src
    assert 'update_step("actions", "error",' in src


def _light_pipeline(monkeypatch, *, during_evidence=None):
    """The REAL full pipeline on the seeded scenario, every paid or heavy step faked: the
    hosted search moves the corpus as a search does, the generators answer at once, and
    `during_evidence` runs while the generators read the relevant subset. Returns the run
    function, captured before any patch of its name."""
    import api.extraction as EX
    import api.knowledge_graph as KG
    import api.seir as SEIR
    from sqlalchemy import text
    from api.scenario_store import mark_corpus_moved
    run = P._run_user_scenario_full_pipeline
    monkeypatch.delenv("COHERE_API_KEY", raising=False)
    monkeypatch.delenv("PIPELINE_ENRICH_SCOPE", raising=False)
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", False)

    def _hosted_search(sid, query, filters, max_results, callback):
        # The run's OWN move of the corpus, before it reads anything.
        with main.engine.begin() as c:
            mark_corpus_moved(c, sid)
            c.execute(text("UPDATE user_scenarios SET populate_status = 'done' WHERE id = :sid"), {"sid": sid})
        return len(IDS)
    monkeypatch.setattr(P, "_ingest_under_the_search_slot", _hosted_search)
    monkeypatch.setattr(P, "rows_without_fulltext", lambda sid, scope: [])
    monkeypatch.setattr(P, "download_fulltext", lambda rows, progress=None, retry_recent=False:
                        {"fetched": 0, "total": 0, "failed": 0})
    monkeypatch.setattr(P, "settle_waiting_fulltexts", lambda sid, ids=None, errors_only=False, progress=None:
                        {"total": 0, "fetched": 0, "failed": 0, "errors": 0, "passes": 0})
    monkeypatch.setattr(EX, "extraction_status", lambda sid: {})
    monkeypatch.setattr(P, "_clustering_docs", lambda sid, thr: ([], 0))
    monkeypatch.setattr(P, "_precompute_user_kg", lambda sid: None)
    monkeypatch.setattr(KG, "_precompute_concept_graph", lambda sid, extract=True: {})

    def _evidence(sid, lang, waits, reason, update_step):
        if during_evidence:
            during_evidence()
        update_step("evidence", "skipped", reason=reason) if waits else update_step("evidence", "done")
    monkeypatch.setattr(P, "_evidence_step", _evidence)
    monkeypatch.setattr(V, "_generate_variables_from_pico", lambda sid, lang=None, **k: {"_meta": {}})
    monkeypatch.setattr(SEIR, "_default_seir_projection", lambda sid, refresh=False: {})
    monkeypatch.setattr(A, "_generate_recommended_actions", lambda sid, lang=None, **k: ["Test weekly"])
    monkeypatch.setattr(P, "_scenario_counts", lambda sid: {"consistent": True, "corpus_links": len(IDS)})
    return run


def _wait_for(seen: list, n: int) -> None:
    deadline = time.time() + 5
    while time.time() < deadline and len(seen) < n:
        time.sleep(0.02)


def _choose_threshold(conn, value: float = 0.45) -> None:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at,"
                    " updated_at) VALUES (%s, %s, NOW(), NOW()) ON CONFLICT (scenario_id) DO UPDATE"
                    " SET similarity_threshold = EXCLUDED.similarity_threshold, similarity_threshold_set_at = NOW()",
                    (SID, value))


def test_a_pass_is_dated_from_what_it_read_not_from_when_it_ended(seeded, monkeypatch):
    """The sha was dated with the END of the run, so a move another actor made while it
    ran, after the generators had read the relevant subset (a search run again, a
    reviewer's decision), was dated before it, and the pin answered `up_to_date` on a
    brief written before that move (review of WP-08). The run takes the moment it starts
    reading, its own moves of the corpus behind it, and a move after that moment withholds
    its sha. `pipeline_done_at` stays the END of the last run that completed: one column,
    one meaning, which a restart also reads to tell a new scenario from an existing one
    (#419, `schema_boot.new_scenario_sql`)."""
    from api.scenario_store import mark_corpus_moved
    _choose_threshold(seeded)
    other_actor = {"move": False}

    def _while_the_generators_read():
        if other_actor["move"]:
            with main.engine.begin() as c:
                mark_corpus_moved(c, SID)
    run = _light_pipeline(monkeypatch, during_evidence=_while_the_generators_read)
    launched: list = []
    patch_app(monkeypatch, "_run_user_scenario_full_pipeline", lambda *a, **k: launched.append(a))
    S._user_scenario_pipeline_jobs.pop(SID, None)
    try:
        # The run's own move (its hosted search) is behind what it read: a pin skips it.
        run(SID, QUERY, {}, lang="fr")
        assert P._user_scenario_pipeline_jobs[SID]["overall_status"] == "done"
        assert S._pipeline_is_current(SID, QUERY, "fr") is True
        assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "up_to_date"

        # Another actor moves the corpus while the generators read: the pin relaunches.
        other_actor["move"] = True
        run(SID, QUERY, {}, lang="fr")
        with seeded.cursor() as cur:
            cur.execute("SELECT pipeline_done_sha IS NOT NULL, pipeline_done_at < (SELECT corpus_moved_at"
                        " FROM scenario_settings WHERE scenario_id = %s) FROM user_scenarios WHERE id = %s",
                        (SID, SID))
            has_sha, dated_before_the_move = cur.fetchone()
        assert not has_sha, "a move the run never read was recorded as read"
        assert not dated_before_the_move, "`pipeline_done_at` is the end of the run, after the move"
        assert S._pipeline_is_current(SID, QUERY, "fr") is False
        assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "started"
        _wait_for(launched, 1)
        assert len(launched) == 1
    finally:
        S._user_scenario_pipeline_jobs.pop(SID, None)
        S._user_scenario_populate_jobs.pop(SID, None)


def test_a_question_or_a_kind_changed_during_the_run_is_not_recorded_as_read(seeded, monkeypatch):
    """The run's sha was computed at its END, with the question and the kind as they were
    then. Neither launches anything when it changes: a question saved after the scores, or
    a review turned into a model after the variables step, was recorded as read, and the
    pin answered `up_to_date` on scores that answer the old question and on a run that
    never generated the variables (review of WP-08). The sha is taken before the scores
    and again at the end, and written only when both agree."""
    with seeded.cursor() as cur:
        cur.execute("ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS scoring_question TEXT")
        cur.execute("ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS scoring_question_by VARCHAR(16)")
    _choose_threshold(seeded)
    change = {"during_evidence": None, "during_actions": None}

    def _during_evidence():
        if change["during_evidence"]:
            change["during_evidence"]()
    run = _light_pipeline(monkeypatch, during_evidence=_during_evidence)

    def _actions(sid, lang=None, **k):
        if change["during_actions"]:
            change["during_actions"]()
        return ["Test weekly"]
    monkeypatch.setattr(A, "_generate_recommended_actions", _actions)
    patch_app(monkeypatch, "_run_user_scenario_full_pipeline", lambda *a, **k: None)

    def _sha_written() -> bool:
        with seeded.cursor() as cur:
            cur.execute("SELECT pipeline_done_sha IS NOT NULL FROM user_scenarios WHERE id = %s", (SID,))
            return cur.fetchone()[0]
    S._user_scenario_pipeline_jobs.pop(SID, None)
    try:
        # Nothing changes during the run: its sha is written, and the pin skips it.
        run(SID, QUERY, {}, lang="fr")
        assert _sha_written() and S._pipeline_is_current(SID, QUERY, "fr") is True

        # A reviewer saves a new question after the scores: not what the run read.
        change["during_evidence"] = lambda: R.store_scoring_question(
            SID, "Does wastewater surveillance detect RSV?", by="reviewer")
        run(SID, QUERY, {}, lang="fr")
        assert not _sha_written(), "a question saved during the run was recorded as read"
        assert S._pipeline_is_current(SID, QUERY, "fr") is False
        assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "started"
        S._user_scenario_pipeline_jobs.pop(SID, None)

        # The next run reads that question from its start: current again.
        change["during_evidence"] = None
        run(SID, QUERY, {}, lang="fr")
        assert _sha_written() and S._pipeline_is_current(SID, QUERY, "fr") is True

        # A review turned into a model after the variables step skipped them.
        with seeded.cursor() as cur:
            cur.execute("UPDATE user_scenarios SET kind = 'review' WHERE id = %s", (SID,))

        def _to_model():
            with seeded.cursor() as cur:
                cur.execute("UPDATE user_scenarios SET kind = 'model' WHERE id = %s", (SID,))
        change["during_actions"] = _to_model
        run(SID, QUERY, {}, lang="fr")
        job = P._user_scenario_pipeline_jobs[SID]
        assert job["steps"]["variables"]["status"] == "skipped"
        assert not _sha_written(), "a kind changed during the run was recorded as read"
        assert S._pipeline_is_current(SID, QUERY, "fr") is False
    finally:
        S._user_scenario_pipeline_jobs.pop(SID, None)
        S._user_scenario_populate_jobs.pop(SID, None)


def test_a_threshold_applied_during_the_wait_rebuilds_the_scenario_once(seeded, monkeypatch):
    """A run that waited for the threshold, which the user then applied at its suggested
    value (0.45 to 0.45): the PATCH found the run in progress (`already_running`), the
    end-of-run relaunch only reacted to a changed VALUE, and the scenario stayed without
    its full text, PICO, brief, spec and actions until a pin (review of WP-08). The end
    of the run now starts one more pass, which reads the threshold as chosen."""
    from fastapi.testclient import TestClient
    client = TestClient(main.app)
    patch_answers: list = []
    apply = {"now": False}

    def _the_user_applies_the_suggested_threshold():
        if apply["now"]:
            r = client.patch(f"/scenarios/{SID}/settings", json={"similarity_threshold": 0.45}, headers=HDR)
            assert r.status_code == 200, r.text
            patch_answers.append(r.json()["rebuild"])
    run = _light_pipeline(monkeypatch, during_evidence=_the_user_applies_the_suggested_threshold)
    relaunched: list = []
    patch_app(monkeypatch, "_run_user_scenario_full_pipeline", lambda *a, **k: relaunched.append(a))
    S._user_scenario_pipeline_jobs.pop(SID, None)
    try:
        # Nobody chooses while it waits: nothing to rebuild, and the pin may skip it.
        run(SID, QUERY, {}, lang="fr")
        job = P._user_scenario_pipeline_jobs[SID]
        assert job.get("waiting_threshold") is True and job["steps"]["actions"]["status"] == "skipped"
        time.sleep(0.1)
        assert relaunched == []
        assert S._pipeline_is_current(SID, QUERY, "fr") is True

        # The user applies the suggested value while it waits: one more pass, once.
        apply["now"] = True
        run(SID, QUERY, {}, lang="fr")
        assert patch_answers == ["already_running"]
        _wait_for(relaunched, 1)
        time.sleep(0.1)
        assert len(relaunched) == 1, "the threshold applied during the wait rebuilt nothing"
        with seeded.cursor() as cur:
            cur.execute("SELECT pipeline_done_sha FROM user_scenarios WHERE id = %s", (SID,))
            assert cur.fetchone()[0] is None
    finally:
        S._user_scenario_pipeline_jobs.pop(SID, None)
        S._user_scenario_populate_jobs.pop(SID, None)

    # The relaunch reads the threshold as chosen and does not wait: no further relaunch.
    apply["now"] = False
    relaunched.clear()
    try:
        run(SID, QUERY, {}, lang="fr")
        job = P._user_scenario_pipeline_jobs[SID]
        assert not job.get("waiting_threshold") and job["steps"]["actions"]["status"] == "done"
        time.sleep(0.1)
        assert relaunched == []
    finally:
        S._user_scenario_pipeline_jobs.pop(SID, None)
        S._user_scenario_populate_jobs.pop(SID, None)


# ── A5-05, A6-01: the generation jobs beat, and are not started twice ─────────
def test_a_long_brief_generation_is_not_started_twice(monkeypatch):
    from fastapi.testclient import TestClient
    gate = threading.Event()
    started: list = []

    def _slow(scenario_id, force=False, lang=None, progress=None):
        started.append(scenario_id)
        progress("llm")
        gate.wait(10)
        return {"_meta": {"generated_at": "2026-10-28T00:00:00+00:00"}}
    monkeypatch.setattr(EV, "_generate_evidence_brief_llm", _slow)
    sid = "usr-wp08-brief"
    EV._BRIEF_GENERATION_JOBS.pop(sid, None)
    client = TestClient(main.app)
    try:
        assert client.post(f"/scenarios/{sid}/evidence-brief/generate", headers=HDR).json()["status"] == "started"
        deadline = time.time() + 5
        while time.time() < deadline and not started:
            time.sleep(0.02)
        # Four minutes later, the model still writing: with the common 180 s window this
        # entry read as stale and a second generation started beside the first.
        job = EV._BRIEF_GENERATION_JOBS[sid]
        job["started_at"] -= 240
        job["heartbeat"] -= 240
        assert job["phase"] == "llm"
        assert client.post(f"/scenarios/{sid}/evidence-brief/generate", headers=HDR).json()["status"] == "already_running"
        assert len(started) == 1
    finally:
        gate.set()
    deadline = time.time() + 5
    while time.time() < deadline and EV._BRIEF_GENERATION_JOBS[sid]["status"] == "running":
        time.sleep(0.02)
    assert EV._BRIEF_GENERATION_JOBS[sid]["status"] == "done"
    EV._BRIEF_GENERATION_JOBS.pop(sid, None)


def test_a_job_beat_only_touches_a_running_entry():
    from api.core import _job_beat, _job_is_active
    jobs = {"a": {"status": "running", "started_at": time.time() - 500},
            "b": {"status": "done"}}
    assert _job_is_active(jobs["a"]) is False                       # the common window: 180 s
    _job_beat(jobs, "a", phase="llm")
    assert _job_is_active(jobs["a"]) is True and jobs["a"]["phase"] == "llm"
    _job_beat(jobs, "b", phase="llm")
    assert jobs["b"] == {"status": "done"}
    _job_beat(jobs, "missing", phase="llm")
    assert "missing" not in jobs


def test_the_spec_and_variables_jobs_beat_between_phases():
    import api.model_spec as M
    assert "stale_after=GENERATION_JOB_STALE_S" in inspect.getsource(V.generate_scenario_variables)
    assert "_job_beat(_VARIABLES_GENERATION_JOBS, scenario_id, phase=phase)" in inspect.getsource(V.generate_scenario_variables)
    assert "stale_after=GENERATION_JOB_STALE_S" in inspect.getsource(M.propose_scenario_spec)
    assert "_job_beat(_SPEC_PROPOSAL_JOBS, scenario_id, phase=phase)" in inspect.getsource(M.propose_scenario_spec)
    assert "stale_after=GENERATION_JOB_STALE_S" in inspect.getsource(EV.generate_evidence_brief)
    # The generators beat at their phases: context, llm, epidemic_parameters, write.
    vsrc = inspect.getsource(V._generate_variables_from_pico)
    for phase in ("context", "llm", "epidemic_parameters", "write"):
        assert f'_beat("{phase}")' in vsrc, phase
    bsrc = inspect.getsource(EV._generate_evidence_brief_llm)
    assert '_beat("context")' in bsrc and '_beat("llm")' in bsrc
