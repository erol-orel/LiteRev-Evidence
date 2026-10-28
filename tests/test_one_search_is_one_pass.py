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
DIM = 8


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
        main._ensure_score_pass_table()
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
        for col, typ in (("pipeline_done_at", "TIMESTAMP"), ("pipeline_done_sha", "VARCHAR(40)")):
            cur.execute(f"ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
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

    # A second FULL pass on the unchanged question: nothing embedded, nothing changed.
    calls.clear()
    rep2: dict = {}
    R._run_semantic_rerank_inline(SID, QUERY, report=rep2)
    assert calls == [], "the question or an article was embedded again"
    assert rep2["query_vector_reused"] is True
    assert rep2["changed"] == 0 and rep2["fallback"] == 0
    assert _scores(seeded) == scores_before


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
    # A rescore asked for by hand forgets the passes, the vector with them: embedded once more.
    R.forget_score_passes(SID)
    calls.clear()
    R._run_semantic_rerank_inline(SID, QUERY, report={})
    assert [c[0] for c in calls].count("query") == 1


def test_the_score_pass_table_is_created_at_startup_with_the_same_ddl():
    """The startup list (api/schema_boot.py) creates the table; relevance keeps the same
    statements as a net for an older database. Both texts stay identical."""
    src = inspect.getsource(SB._ensure_scoring_tables)
    for stmt in R.SCORE_PASS_DDL:
        assert " ".join(stmt.split()) in " ".join(src.split()), stmt[:60]
    assert "query_vector" in src and "_ensure_scoring_tables()" in inspect.getsource(SB)


def test_the_populate_records_its_full_pass():
    src = inspect.getsource(P._run_user_scenario_populate)
    assert 'note_full_score_pass(scenario_id, query, "semantic")' in src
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

    P._post_search_background("usr-wp08-plan", "q", "en", follow_with_pipeline=True)
    assert counts == {"clustering": 0, "kg": 0, "pipeline": 1, "ce": 1}
    P._post_search_background("usr-wp08-plan", "q", "en", follow_with_pipeline=False)
    assert counts == {"clustering": 1, "kg": 1, "pipeline": 1, "ce": 2}
    assert P.post_search_plan(True) == {"cross_encoder": True, "clustering": False,
                                        "knowledge_graph": False, "pipeline": True}
    # The search thread calls the shared function, and nothing else computes the maps.
    src = inspect.getsource(P._run_user_scenario_populate)
    assert "_post_search_background" in src
    assert "_run_clustering_background(" not in src and "_precompute_user_kg(" not in src


# ── A1-06: the generators and the annotation wait for the threshold like the PICO ──
def test_the_generators_and_the_annotation_wait_for_the_threshold():
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert "_precompute_concept_graph(scenario_id, extract=not _enrich_waits)" in src
    for step in ("evidence", "variables", "actions"):
        assert f'update_step("{step}", "skipped", reason=_WAIT_REASON)' in src, step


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
              json.dumps({"applicable": True, "series": []})))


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
                    " seir_projection_json IS NOT NULL FROM scenario_settings WHERE scenario_id = %s", (SID,))
        validated, has_i18n, generated_at, has_projection = cur.fetchone()
    assert validated is True and has_i18n and has_projection, "reusing the spec demoted it or wiped its caches"
    assert generated_at.strftime("%Y-%m-%d") == "2026-10-01"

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
                    " pipeline_done_sha = %s WHERE id = %s", (sha, SID))
    S._user_scenario_pipeline_jobs.pop(SID, None)

    assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "up_to_date"
    time.sleep(0.05)
    assert launched == []
    # Another language of production, a moved corpus, or an explicit request: it runs.
    assert S._launch_full_pipeline(SID, lang="en", only_if_changed=True) == "started"
    S._user_scenario_pipeline_jobs.pop(SID, None)
    with seeded.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_done_at = NOW() - interval '1 hour' WHERE id = %s", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, corpus_moved_at, updated_at) VALUES (%s, NOW(), NOW())"
                    " ON CONFLICT (scenario_id) DO UPDATE SET corpus_moved_at = NOW()", (SID,))
    assert S._pipeline_is_current(SID, QUERY, "fr") is False
    assert S._launch_full_pipeline(SID, lang="fr", only_if_changed=True) == "started"
    S._user_scenario_pipeline_jobs.pop(SID, None)
    with seeded.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET corpus_moved_at = NULL WHERE scenario_id = %s", (SID,))
        cur.execute("UPDATE user_scenarios SET pipeline_done_at = NOW() WHERE id = %s", (SID,))
    assert S._launch_full_pipeline(SID, lang="fr") == "started"          # the explicit POST always runs
    S._user_scenario_pipeline_jobs.pop(SID, None)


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


def test_a_finished_pipeline_writes_what_it_read(seeded, monkeypatch):
    P._persist_pipeline_end(SID, "done", step="done", progress=100, article_count=3,
                            done_sha=S.pipeline_run_sha(SID, QUERY, "fr"))
    with seeded.cursor() as cur:
        cur.execute("SELECT pipeline_status, pipeline_done_sha, pipeline_done_at IS NOT NULL FROM user_scenarios WHERE id = %s",
                    (SID,))
        status, sha, dated = cur.fetchone()
    assert status == "done" and sha == S.pipeline_run_sha(SID, QUERY, "fr") and dated
    assert S._pipeline_is_current(SID, QUERY, "fr") is True
    assert 'done_sha=_done_sha' in inspect.getsource(P._run_user_scenario_full_pipeline)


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
