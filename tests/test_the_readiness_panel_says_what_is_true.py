"""What the readiness panel, the brief and the portrait count is what is there.

Findings of the 28 October audit pinned here (WP-13), beside the rows of
`tests/test_a_scenario_says_what_it_is_missing.py` and the order of
`tests/test_one_relevance_order.py`:

- A5-11: "we hold the text" was spelled three ways (the Unpaywall flag, one chunk type,
  two chunk types) across six modules. One predicate, `has_fulltext_chunk_sql`.
- A5-09: the study-design distribution given to the brief was raw free text, not the
  vocabulary the screen shows, and its cut was silent.
- A5-14 (with A3-03): the quality score graded any "systematic" review at the top of the
  pyramid, whatever it synthesised; the admin recompute could not page.
- A5-25: the cached portrait did not see PICO or full-text arrivals.
- A1-21: the PICO and metadata step percentages were computed over the whole corpus
  while the steps cover the enrichment gate.
- A3-19: the clustering rebuild, declared one call, could embed every article.

And the review of WP-13 (28 October):

- A3-18 for real: `touched` read only `corpus_moved_at`, but every arrival path still
  wrote it (the search compared the raw link set, the scoring dated every first score),
  so an off-gate arrival still staled every paid artefact. One rule now: the corpus is
  dated only when an article crosses the gate (`in_gate_sql`).
- The brief's "not stated" design bucket left out the articles with no design at all.
- The GESICA alias of the portrait dropped `refresh`, so "Recount" served the cache.
- The targeted quality recompute missed the designs that changed tier without reading
  as a synthesis ("systematic literature review").
- The library-wide enrichment status probed `document_chunk` twice per row.

And its second review:

- A move inside the gate (an inclusion of a paper already above the threshold, a score
  that moves without crossing it) dated nothing, but cleared nothing either: the
  similarity graph, a free cache of 30 days drawn in relevance order, was served without
  it. It is a REORDER now: the free caches go, nothing is dated.
- A date written after its move is a date a restart can lose: the search dated its move
  tens of seconds after the freeze, the scoring pass after its last batch. Each bulk
  write now dates its own move in its own transaction.

And its third review:

- The freeze dated moves it did not make: it compared the relevant subset with a digest
  the search took at its start, minutes earlier, so a hand inclusion dated during the
  federation was dated again at the freeze, and actions paid for in between read STALE.
  Each bulk write now reads the gate on the rows it writes (`gate_rows_written`, the
  dedup's own links), and the net dates only a date one of them could not write.
"""
from __future__ import annotations

import glob
import inspect
import os
import re

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ── A5-11: one predicate for "we hold the text" ──────────────────────────────

def test_the_text_held_is_one_predicate():
    sql = main.has_fulltext_chunk_sql("d")
    # A stored column the database keeps right (Cost PR C, B): true while a chunk of
    # FULLTEXT_CHUNK_TYPES is stored, read here, never the link flag `has_fulltext`.
    assert "d.has_fulltext_chunk" in sql and "document_chunk" not in sql
    assert not re.search(r"\bhas_fulltext\b", sql), "the flag says a link exists, not that a text is held"
    assert main.FULLTEXT_CHUNK_TYPES == ("fulltext_section", "full_text")
    for mod in ("digest", "outputs", "enrichment", "evidence", "extraction", "pipeline"):
        src = open(os.path.join(ROOT, "api", f"{mod}.py"), encoding="utf-8").read()
        assert "has_fulltext_chunk_sql(" in src, mod
        assert not re.search(r"chunk_type IN \('fulltext_section', 'full_text'\)\)", src), mod
        assert "d.has_fulltext IS TRUE" not in src and "ld.has_fulltext = true" not in src, mod


# ── A5-09: the brief's design distribution is the screen's vocabulary ────────

def test_the_prompt_says_how_many_designs_the_cut_left_out():
    d = {"n_articles": 900, "complete": True, "threshold": 0.5,
         "by_design": [{"value": "Cohorte", "n": 400}, {"value": "Transversale", "n": 300}],
         "by_design_total": 5}
    block = main.digest_to_prompt(d)
    assert "Cohorte (400), Transversale (300) (+3 more)" in block
    d["by_design_total"] = 2
    assert "(+" not in main.digest_to_prompt(d).split("Devis d'etude")[1].split("\n")[0]


SID = "usr-wp13-digest"
IDS = list(range(99701, 99708))


@pytest.fixture()
def designs(db_conn):
    try:
        with main.engine.connect():
            pass
    except Exception:                                        # noqa: BLE001
        pytest.skip("main.engine cannot reach the database")
    from conftest import ensure_document_columns
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE"),
                         ("citation_count", "INTEGER"), ("journal", "TEXT")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        # The link columns the portrait's fingerprint reads (`evidence_brief_stamp`): a file
        # that ran before this one may have rebuilt the table without the reviewer columns.
        for col, typ in (("similarity_score", "DOUBLE PRECISION"), ("screening_status", "TEXT"),
                         ("screened_at", "TIMESTAMP"), ("reviewer_1_status", "VARCHAR(20)"),
                         ("reviewer_2_status", "VARCHAR(20)")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned)"
                    " VALUES (%s, 'Designs', 'q', 'boolean', '{}', TRUE)", (SID,))
        # The last two: a design stated in words no rule recognises, and none at all. The
        # screen puts both under "not stated"; so must the brief.
        raw = ["Retrospective cohort study", "cohort", "A prospective cohort of 200 workers",
               "cross-sectional survey", "systematic review of cohort studies",
               "mixed-methods evaluation", None]
        for doc, design in zip(IDS, raw):
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, is_duplicate,"
                        " project_context, study_design) VALUES (%s, 't',"
                        " 'An abstract long enough to pass the relevance gate, twice over.',"
                        " 'pubmed', FALSE, 'literev', %s)", (doc, design))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s, %s, 0.9)", (SID, doc))
    yield SID
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))
        if created:
            cur.execute("DROP TABLE document_chunk")


def test_the_digest_groups_free_text_designs_into_the_vocabulary(designs):
    d = main.corpus_digest(designs, threshold=0.5)
    by = {r["value"]: r["n"] for r in d["by_design"]}
    assert by.get("Cohorte") == 3, by
    assert by.get("Transversale") == 1 and by.get("Revue systématique / méta-analyse") == 1, by
    # The articles with no design count under "not stated" with the unrecognised ones, as
    # on the screen: the bucket said 1 (the unrecognised design alone) where the screen said 2.
    assert by.get(main.STUDY_TYPES["not_stated"]["fr"]) == 2, by
    assert d["by_design_total"] == 4
    assert sum(by.values()) == d["n_articles"], "every relevant article is in one bucket"


# ── A5-14: a synthesis is graded by what it synthesises ──────────────────────

def test_a_synthesis_takes_its_grade_levels_tier():
    t = main._design_tier_score
    assert t("systematic review of randomized controlled trials") == 1.00
    assert t("systematic review of cohort studies") == pytest.approx(t("cohort"))
    assert t("systematic review") == pytest.approx(t("cohort")), "it does not say what it reviews"
    assert t("meta-analysis") < t("randomized controlled trial")
    # Primary designs keep their tiers.
    assert t("randomized controlled trial") == 0.85 and t("case report") == 0.28
    q = main._compute_quality_score
    assert q(study_design="systematic review", year=2024) < q(study_design="randomized trial", year=2024)


def test_the_recompute_pages_and_can_target_the_syntheses():
    sig = inspect.signature(main.recompute_quality_scores)
    assert "after_id" in sig.parameters and "designs" in sig.parameters
    src = inspect.getsource(main.recompute_quality_scores)
    assert "next_after_id" in src and "id > :after" in src
    sql = main.synthesis_design_sql("x")
    assert "x LIKE '%systematic review%'" in sql and "x LIKE '%meta-analys%'" in sql


def test_the_recompute_refuses_an_unknown_design_filter():
    from fastapi.testclient import TestClient
    r = TestClient(main.app).post("/admin/recompute-quality-scores?designs=cohort",
                                  headers={"X-API-Key": "test-write-key"})
    assert r.status_code == 422


# ── A5-25: the portrait's fingerprint sees PICO and full-text arrivals ───────

def test_the_portrait_fingerprint_moves_when_a_pico_arrives(designs, db_conn):
    from api import evidence as E
    before = E.evidence_brief_stamp(designs)
    assert before
    with db_conn.cursor() as cur:
        cur.execute("UPDATE literature_document SET pico_json = '{\"P\": \"workers\"}' WHERE id = %s", (IDS[0],))
    after_pico = E.evidence_brief_stamp(designs)
    assert after_pico != before, "a PICO that arrived left the cached portrait in place"
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type)"
                    " VALUES (%s, 0, 'Methods. Results.', 'fulltext_section')", (IDS[1],))
    try:
        assert E.evidence_brief_stamp(designs) != after_pico, "nor did a full text"
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM document_chunk WHERE document_id = %s", (IDS[1],))


def test_the_tab_can_recount_the_portrait():
    api_ts = open(os.path.join(ROOT, "frontend", "src", "lib", "api.ts"), encoding="utf-8").read()
    assert "evidence-brief${opts.refresh ? \"?refresh=true\" : \"\"}" in api_ts
    page = open(os.path.join(ROOT, "frontend", "src", "components", "ScenarioDetailPage.tsx"),
                encoding="utf-8").read()
    assert "loadBrief(true)" in page and "scenarioDetail.evidences.recountPortrait" in page


# ── A1-21: the step percentages are over the gate the steps cover ────────────

def test_the_step_percentages_are_over_the_enrichment_gate():
    from api import pipeline as P
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert src.count("_enrich_coverage(") == 2
    assert "SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = :sid" not in src
    assert "WHERE {_enrich_gate()}" in inspect.getsource(P._enrich_coverage)


# ── A3-19: the clustering rebuild embeds nothing ─────────────────────────────

def test_the_clustering_rebuild_embeds_nothing_through_openai():
    from api import clustering as C
    src = inspect.getsource(C._run_clustering_background)
    assert "allow_openai_embeddings=False" in src and "allow_openai_embeddings=True" not in src
    for path in glob.glob(os.path.join(ROOT, "api", "*.py")):
        assert "allow_openai_embeddings=True" not in open(path, encoding="utf-8").read(), path


# ── A3-18, for real: the corpus is dated only when an article crosses the gate ─
# `touched` reads `corpus_moved_at` alone, so the rule is only as good as its writers.
# Every arrival path wrote it: the search compared the raw link set, the scoring dated
# every first score, the living review every cycle that brought a paper. These drive the
# path a live-search addition really takes (the link, then `score_new_links`).

ARR_SID = "usr-wp13-arrivals"
ARR_IDS = (99711, 99712, 99713)        # two relevant papers, and the one that arrives
NEW_ID = 99713
DIM = 8


def _vec(*head):
    v = [0.0] * DIM
    for i, x in enumerate(head):
        v[i] = x
    return v


class _Embeddings:
    """The embedding model: the question is `qvec`, every paper is `dvec`."""

    def __init__(self, qvec, dvec):
        import types
        self.qvec, self.dvec = qvec, dvec
        self.embeddings = types.SimpleNamespace(create=self._create)

    def _create(self, model=None, input=None, **kw):
        import types
        item = lambda v, i: types.SimpleNamespace(embedding=v, index=i)  # noqa: E731
        if isinstance(input, str):
            return types.SimpleNamespace(data=[item(self.qvec, 0)])
        return types.SimpleNamespace(data=[item(self.dvec, i) for i in range(len(input))])


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


def _by_key(out: dict) -> dict:
    return {o["key"]: o for o in out["outputs"]}


@pytest.fixture()
def arrivals(db_conn, monkeypatch):
    """Two relevant papers, a clustering built an hour ago, and a paper in the library
    that a reviewer is about to add from the live search."""
    try:
        with main.engine.connect():
            pass
    except Exception:                                        # noqa: BLE001
        pytest.skip("main.engine cannot reach the database")
    import threading

    from api import relevance as R
    from conftest import ensure_document_columns, patch_app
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
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("country", "TEXT"),
                         ("has_fulltext", "BOOLEAN"), ("pico_json", "JSONB"),
                         ("extraction_json", "JSONB"), ("concepts_json", "JSONB"),
                         ("epi_params_json", "JSONB"), ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"), ("rerank_score", "DOUBLE PRECISION"),
                         ("assigned_at", "TIMESTAMP DEFAULT now()"), ("screened_at", "TIMESTAMP"),
                         ("screening_status", "TEXT"), ("screening_reason", "TEXT"),
                         ("screening_notes", "TEXT"), ("reviewer_1_status", "VARCHAR(20)"),
                         ("reviewer_2_status", "VARCHAR(20)"), ("kappa_final_status", "VARCHAR(20)"),
                         ("score_attempts", "INTEGER DEFAULT 0"), ("score_failed_reason", "TEXT")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("embedding", "TEXT"), ("created_at", "TIMESTAMP DEFAULT now()"),
                         ("chunk_index", "INTEGER DEFAULT 0"), ("content", "TEXT"), ("chunk_type", "TEXT")):
            cur.execute(f"ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS {col} {typ}")
        for t, col in (("article_scenarios", "scenario_id"), ("scenario_settings", "scenario_id"),
                       ("scenario_score_pass", "scenario_id"), ("user_scenarios", "id")):
            cur.execute(f"DELETE FROM {t} WHERE {col} = %s", (ARR_SID,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(ARR_IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(ARR_IDS),))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, kind) "
                    "VALUES (%s, 'Arrivals', 'avian influenza', 'boolean', '{}', TRUE, 'review')",
                    (ARR_SID,))
        cur.executemany(
            "INSERT INTO literature_document (id, title, abstract, source, is_duplicate, project_context)"
            " VALUES (%s, %s, %s, 'pubmed', FALSE, 'literev')",
            [(99711, "Cullers one", "Exposure among poultry cullers, with seropositivity by task."),
             (99712, "Markets two", "A cohort at live bird markets, with seropositivity by stall."),
             (NEW_ID, "Arrival three", "A paper a reviewer adds from the live search panel today.")])
        cur.executemany("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s, %s, %s)", [(ARR_SID, 99711, 0.9), (ARR_SID, 99712, 0.8)])
        cur.execute("INSERT INTO scenario_settings (scenario_id, clustering_json, clustering_generated_at)"
                    " VALUES (%s, %s::jsonb, NOW() - INTERVAL '1 hour')", (ARR_SID, '{"clusters": [1]}'))
    monkeypatch.setattr(R, "_schedule_autoscore", lambda sid, delay: None)
    monkeypatch.setattr(threading, "Thread", _SyncThread)
    patch_app(monkeypatch, "_ingest_doc_direct", lambda **kw: (NEW_ID, False))
    R._RERANK_JOBS.pop(ARR_SID, None)
    R._AUTOSCORE.pop(ARR_SID, None)
    yield db_conn
    R._RERANK_JOBS.pop(ARR_SID, None)
    R._AUTOSCORE.pop(ARR_SID, None)
    with db_conn.cursor() as cur:
        for t, col in (("article_scenarios", "scenario_id"), ("scenario_settings", "scenario_id"),
                       ("scenario_score_pass", "scenario_id"), ("user_scenarios", "id")):
            cur.execute(f"DELETE FROM {t} WHERE {col} = %s", (ARR_SID,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(ARR_IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(ARR_IDS),))
        if created:
            cur.execute("DROP TABLE document_chunk")


def _moved_at(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT corpus_moved_at FROM scenario_settings WHERE scenario_id = %s", (ARR_SID,))
        row = cur.fetchone()
    return row[0] if row else None


@pytest.mark.parametrize("cosine, enters", [(0.10, False), (0.90, True)])
def test_an_arrival_dates_the_corpus_only_when_it_enters_the_relevant_subset(arrivals, monkeypatch,
                                                                            cosine, enters):
    """The Done-when of WP-13 through a real arrival path: a paper added from the live
    search is linked, then scored by `score_new_links`. Scored below the threshold, it
    leaves the clustering READY; scored above, it enters the relevant subset and the
    clustering reads STALE, with the reason."""
    import llm_usage

    from api.outputs import READY, STALE, WHY_CORPUS_MOVED, scenario_outputs
    other = (1.0 - cosine ** 2) ** 0.5
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: _Embeddings(_vec(1.0), _vec(cosine, other)))
    assert _by_key(scenario_outputs(ARR_SID, lang="en"))["clustering"]["state"] == READY

    out = main.ingest_live_records(ARR_SID, [{"title": "Arrival three",
                                              "abstract": "A paper a reviewer adds today."}])
    assert out["added"] == 1 and out["scoring_started"] is True, out
    with arrivals.cursor() as cur:
        cur.execute("SELECT similarity_score FROM article_scenarios WHERE scenario_id = %s"
                    " AND document_id = %s", (ARR_SID, NEW_ID))
        assert cur.fetchone()[0] == pytest.approx(cosine, abs=1e-6), "the arrival was not scored"
    row = _by_key(scenario_outputs(ARR_SID, lang="en"))["clustering"]
    if enters:
        assert row["state"] == STALE and row["why"] == WHY_CORPUS_MOVED, row
        assert _moved_at(arrivals) is not None
    else:
        assert row["state"] == READY, ("an off-gate arrival dated the paid clustering stale", row)
        assert _moved_at(arrivals) is None


def _set_threshold(conn, thr: float) -> None:
    with conn.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET similarity_threshold = %s,"
                    " similarity_threshold_set_at = NOW(), corpus_moved_at = NULL"
                    " WHERE scenario_id = %s", (thr, ARR_SID))


def test_the_freeze_dates_the_corpus_only_when_its_own_rows_cross_the_gate(arrivals):
    """The search's freeze (`_set_scenario_corpus`) reads the gate on the links it lays
    down and removes (`gate_rows_written`), not on the raw link set."""
    undated = [False]
    # The search matches the new paper too: its link arrives unscored, outside the gate.
    main._set_scenario_corpus(ARR_SID, [99711, 99712, NEW_ID], undated=undated)
    assert _moved_at(arrivals) is None, "a link outside the gate dated the corpus"
    # It no longer matches 99712, a relevant paper: its link leaves the gate.
    main._set_scenario_corpus(ARR_SID, [99711, NEW_ID], undated=undated)
    first = _moved_at(arrivals)
    assert first is not None
    # The same corpus again moves nothing, and dates nothing more.
    main._set_scenario_corpus(ARR_SID, [99711, NEW_ID], undated=undated)
    assert _moved_at(arrivals) == first and undated == [False]
    # Under a zero threshold an unscored link with an abstract is inside the gate: the
    # link the freeze lays down again enters it, and the freeze dates that.
    _set_threshold(arrivals, 0.0)
    main._set_scenario_corpus(ARR_SID, [99711, 99712, NEW_ID], undated=undated)
    assert _moved_at(arrivals) is not None, "a link laid inside the gate left the corpus undated"


def test_a_move_another_writer_dated_during_the_search_is_not_dated_again(arrivals):
    """The review's case. 09:55, a search starts. 10:00, a reviewer includes a paper below
    the threshold: it enters the relevant subset, and the corpus is dated 10:00. 10:05,
    the clustering is rebuilt and reads READY. 10:15, the search freezes: it brings one
    unscored link, outside the gate. The freeze compared the subset with a digest the
    search took at 09:55, saw the inclusion, and dated it again as its own, so the paid
    artefact rebuilt at 10:05 read STALE. Each write now reads its own rows."""
    from api import double_blind as DB
    from api.outputs import READY, scenario_outputs
    with arrivals.cursor() as cur:
        for col in ("doi", "title_norm", "external_id"):     # what the dedup reads
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} TEXT")
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                    " VALUES (%s, %s, 0.1)", (ARR_SID, NEW_ID))
        cur.execute("DELETE FROM literature_document WHERE id = 99714")
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, is_duplicate,"
                    " project_context) VALUES (99714, 'Late arrival', 'A paper the search brings"
                    " back at its freeze, never scored yet.', 'pubmed', FALSE, 'literev')")
    try:
        undated = [False]                                    # 09:55: the search starts
        with main.engine.begin() as c:                       # 10:00: a hand inclusion
            DB._write_ars_screening(c, ARR_SID, NEW_ID, "included", "on topic after all")
        dated_by_the_reviewer = _moved_at(arrivals)
        assert dated_by_the_reviewer is not None, "the inclusion crossed the gate"
        with arrivals.cursor() as cur:                       # 10:05: rebuilt, READY
            cur.execute("UPDATE scenario_settings SET clustering_generated_at = NOW()"
                        " WHERE scenario_id = %s", (ARR_SID,))
        assert _by_key(scenario_outputs(ARR_SID, lang="en"))["clustering"]["state"] == READY
        # 10:15: the freeze, the dedup and the net of the search.
        main._set_scenario_corpus(ARR_SID, [99711, 99712, NEW_ID, 99714], undated=undated)
        main._dedup_scenario_links(ARR_SID, undated=undated)
        assert main.date_left_undated(ARR_SID, undated) is False
        assert _moved_at(arrivals) == dated_by_the_reviewer, "the freeze dated a move it did not make"
        row = _by_key(scenario_outputs(ARR_SID, lang="en"))["clustering"]
        assert row["state"] == READY, row
    finally:
        with arrivals.cursor() as cur:
            cur.execute("DELETE FROM article_scenarios WHERE document_id = 99714")
            cur.execute("DELETE FROM literature_document WHERE id = 99714")


def test_a_date_the_freeze_could_not_write_is_written_by_the_net_and_only_it(arrivals, monkeypatch):
    """The freeze's date is written under a savepoint: when it fails, the freeze still
    commits and the search's witness says so, and the net writes that date, once."""
    from api import scenario_store as S
    real = S.mark_corpus_moved

    def _locked(conn, sid):
        raise RuntimeError("scenario_settings locked")
    monkeypatch.setattr(S, "mark_corpus_moved", _locked)
    undated = [False]
    main._set_scenario_corpus(ARR_SID, [99711], undated=undated)       # 99712, relevant, leaves
    assert undated == [True] and _moved_at(arrivals) is None
    with arrivals.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = %s", (ARR_SID,))
        assert cur.fetchone()[0] == 1, "a failed date undid the freeze"
    monkeypatch.setattr(S, "mark_corpus_moved", real)
    assert main.date_left_undated(ARR_SID, undated) is True
    assert _moved_at(arrivals) is not None and undated == [False]
    assert main.date_left_undated(ARR_SID, undated) is False, "the same move is dated once"


def test_the_freeze_dates_its_own_move_so_a_restart_cannot_lose_it(arrivals):
    """The search dated its move at the end of its assembly, after the dedup and the PRISMA
    figures, tens of seconds after the freeze on a large scenario. A deploy restarting the
    API in between kept the freeze and lost the date: the relaunched search reads its
    "before" on the corpus the first run froze, rebuilds the same one, and sees nothing
    move. The freeze now dates in its own transaction, so the two commit together."""
    undated = [False]
    # The search no longer matches 99712, a relevant paper: the freeze drops its link.
    main._set_scenario_corpus(ARR_SID, [99711], undated=undated)
    # The process dies here: no dedup, no PRISMA figures, no net, no scoring.
    assert _moved_at(arrivals) is not None, "the freeze committed without its date"
    assert undated == [False], "nothing is left for the net"
    # The relaunch freezes the same corpus: nothing more to date.
    with arrivals.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET corpus_moved_at = NULL WHERE scenario_id = %s",
                    (ARR_SID,))
    main._set_scenario_corpus(ARR_SID, [99711], undated=[False])
    assert _moved_at(arrivals) is None


def test_the_dedup_dates_the_relevant_link_it_merges_away(arrivals):
    """Two copies of one work, both relevant: the dedup keeps the smaller id and deletes
    the other link, so a relevant article left the subset. Dated in the dedup's own
    transaction, like the freeze. A copy merged away from outside the gate dates nothing."""
    with arrivals.cursor() as cur:
        for col in ("doi", "title_norm", "external_id"):     # what the dedup reads
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} TEXT")
        for col, typ in (("reviewer_1_reason", "TEXT"), ("reviewer_2_reason", "TEXT"),
                         ("cluster_id", "INTEGER"), ("cluster_label", "TEXT")):   # what it merges
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                    " VALUES (%s, %s, 0.1)", (ARR_SID, NEW_ID))
        cur.execute("UPDATE literature_document SET doi = '10.5555/wp13.same.work'"
                    " WHERE id IN (99712, %s)", (NEW_ID,))
    undated = [False]
    # 99712 (relevant) survives its copy 99713 (below the threshold): nothing crossed.
    assert main._dedup_scenario_links(ARR_SID, undated=undated) == 1
    assert _moved_at(arrivals) is None, "a copy merged away from outside the gate dated the corpus"
    with arrivals.cursor() as cur:
        cur.execute("UPDATE literature_document SET doi = '10.5555/wp13.same.work' WHERE id = 99711")
    # 99711 survives 99712, both relevant: one relevant article left the subset.
    assert main._dedup_scenario_links(ARR_SID, undated=undated) == 1
    assert _moved_at(arrivals) is not None and undated == [False]


def test_a_scoring_pass_cut_short_has_already_dated_what_crossed(arrivals, monkeypatch):
    """The pass dated the corpus once, at its end: a restart during the fallback batches
    (minutes of embedding calls after a search) kept the scores that had crossed the gate
    and lost the date, and the relaunched pass, finding the same scores, saw nothing
    cross. Each write of scores now marks its own move, in its transaction."""
    import llm_usage

    from api import relevance as R

    class _Restart(BaseException):
        """The process going away: no `except Exception` stops it."""

    def _restart(*a, **k):
        raise _Restart()

    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: _Embeddings(_vec(1.0), _vec(0.9, (1.0 - 0.81) ** 0.5)))
    monkeypatch.setattr(R, "_close_scoring_report", _restart)
    with arrivals.cursor() as cur:
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                    " VALUES (%s, %s, NULL)", (ARR_SID, NEW_ID))
    with pytest.raises(_Restart):
        R._run_semantic_rerank_inline(ARR_SID, "avian influenza", missing_only=True)
    with arrivals.cursor() as cur:
        cur.execute("SELECT similarity_score FROM article_scenarios WHERE scenario_id = %s"
                    " AND document_id = %s", (ARR_SID, NEW_ID))
        assert cur.fetchone()[0] == pytest.approx(0.9, abs=1e-6)
    assert _moved_at(arrivals) is not None, "the paper entered the gate and the date was lost"


def test_a_rescore_inside_the_gate_refreshes_the_graph_and_dates_nothing(arrivals, monkeypatch):
    """Both relevant papers are re-scored to 0.85: they stay in, so nothing paid is dated
    (A3-18), but their place in the relevance order moved, and the similarity graph draws
    its nodes in that order. Its cache, free and 30 days long, is dropped."""
    import llm_usage

    from api import relevance as R
    from api.outputs import READY, scenario_outputs
    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, **k: _Embeddings(_vec(1.0), _vec(0.85, (1.0 - 0.85 ** 2) ** 0.5)))
    with arrivals.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET knowledge_graph_json = '{\"nodes\": []}'::jsonb,"
                    " kg_generated_at = NOW() WHERE scenario_id = %s", (ARR_SID,))
    rep: dict = {}
    R._run_semantic_rerank_inline(ARR_SID, "avian influenza", report=rep)
    assert rep["crossed_gate"] == 0 and rep["reordered"] == 2, rep
    assert _moved_at(arrivals) is None, "a reorder dated the paid artefacts"
    with arrivals.cursor() as cur:
        cur.execute("SELECT knowledge_graph_json FROM scenario_settings WHERE scenario_id = %s",
                    (ARR_SID,))
        assert cur.fetchone()[0] is None, "the graph kept the order of before"
    assert _by_key(scenario_outputs(ARR_SID, lang="en"))["clustering"]["state"] == READY
    # The same scores again move nothing, and clear nothing.
    with arrivals.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET knowledge_graph_json = '{\"nodes\": []}'::jsonb,"
                    " kg_generated_at = NOW() WHERE scenario_id = %s", (ARR_SID,))
    R._run_semantic_rerank_inline(ARR_SID, "avian influenza", report=rep)
    assert rep["reordered"] == 0, rep
    with arrivals.cursor() as cur:
        cur.execute("SELECT knowledge_graph_json FROM scenario_settings WHERE scenario_id = %s",
                    (ARR_SID,))
        assert cur.fetchone()[0] is not None


def test_every_writer_of_the_move_date_applies_the_one_rule():
    """No path dates the corpus on its own idea of "something changed": each one asks the
    gate on the rows it writes (`in_gate_sql`, `relevant_ids_among`, `gate_rows_written`),
    the threshold setting aside, which dates itself. None compares the whole subset with a
    digest taken before it: that dated what other writers moved in between."""
    import living_review_scheduler as L

    from api import additions, double_blind, pipeline as P, relevance as R, search, sources, subsets
    close = inspect.getsource(R._close_scoring_report)
    assert "mark_corpus" not in close and "_mark_scored(" not in close, (
        "the pass is marked by each of its writes, in their transaction, not at its end")
    assert "newly_scored\") or" not in close, "a first score below the threshold dates nothing"
    assert '.get("crossed_gate")' in inspect.getsource(R._maps_follow_rerank)
    assert "relevant_ids_among" in inspect.getsource(R._run_cross_encoder_rerank)
    scoring = inspect.getsource(R._run_semantic_rerank_inline)
    assert scoring.count('rep["crossed_gate"] +=') == 3      # fast path, cleared, fallback
    assert scoring.count("_mark_scored(_c, scenario_id,") == 3, "each write marks in its transaction"
    rebuild = inspect.getsource(R.rebuild_corpus)
    assert rebuild.count("undated=_undated") == 2 and "date_left_undated(scenario_id, _undated)" in rebuild
    freeze = inspect.getsource(search._set_scenario_corpus)
    assert freeze.count("gate_rows_written(") == 2, "the freeze reads the gate on its DELETE and its INSERT"
    assert "date_own_move(_c, scenario_id," in freeze
    dedup = inspect.getsource(search._dedup_scenario_links)
    assert dedup.count("relevant_ids_among(") == 2 and "FOR UPDATE" in dedup
    assert "date_own_move(_c, scenario_id," in dedup
    populate = inspect.getsource(P._run_user_scenario_populate)
    assert populate.count("date_left_undated(scenario_id, _move_undated)") == 2   # the net, the fatal path
    assert populate.count("undated=_move_undated") == 2                           # the freeze, the dedup
    # The links laid down during the federation (the local match, the native sources).
    assert populate.count("gate_rows_written(") == 2
    assert populate.count("date_own_move(") == 2
    assert "!= set(_previous_links)" not in populate, "the raw link set is not the relevant subset"
    for src in (populate, rebuild):
        assert "relevant_subset_digest" not in src and "date_if_moved" not in src, (
            "a digest taken before the write dates what other writers moved in between")
    assert "in_gate_sql" in inspect.getsource(double_blind._write_ars_screening)
    assert "in_gate_sql" in inspect.getsource(sources.ingest_live_records)
    assert "in_gate_sql" in inspect.getsource(additions._add_one_record)
    assert "in_gate_sql" in inspect.getsource(L._link_documents)
    assert "relevant_ids_among" in inspect.getsource(subsets.apply_scenario_subset)
    assert "in_gate_sql" in inspect.getsource(subsets.undo_scenario_subset)


# ── The GESICA alias of the portrait passes `refresh` through ───────────────

def test_the_gesica_alias_of_the_portrait_recounts_when_asked(monkeypatch):
    from fastapi.testclient import TestClient

    from conftest import patch_app
    seen: list = []
    patch_app(monkeypatch, "get_user_scenario_evidence_brief",
              lambda sid, refresh=False: seen.append((sid, refresh)) or {"scenario_id": sid})
    r = TestClient(main.app).get("/gesica/scenarios/gesica-wp13/evidence-brief?refresh=true")
    assert r.status_code == 200, r.text
    assert seen == [("gesica-wp13", True)], "the Recount button served the cached portrait"
    TestClient(main.app).get("/gesica/scenarios/gesica-wp13/evidence-brief")
    assert seen[-1] == ("gesica-wp13", False)


# ── The targeted recompute reaches every design whose tier changed ──────────

Q_SID = "usr-wp13-quality"
Q_IDS = (99721, 99722, 99723)


def test_the_targeted_recompute_reaches_a_design_that_left_the_old_tier(designs, db_conn):
    """"Systematic literature review" scored 0.92 on the bare word "systematic"; it is
    no synthesis for `classify`, so it has no tier now. `designs=synthesis` skipped it,
    and it kept its old score, and its pooling weight, beside the same design scored anew."""
    from fastapi.testclient import TestClient
    with db_conn.cursor() as cur:
        cur.execute("ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS citation_count INTEGER")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (Q_SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(Q_IDS),))
        cur.executemany(
            "INSERT INTO literature_document (id, title, abstract, source, is_duplicate, project_context,"
            " study_design, year, quality_score) VALUES (%s, 't', 'a', 'pubmed', FALSE, 'literev', %s, 2020, %s)",
            [(99721, "Systematic literature review", 0.9),
             (99722, "systematic review of randomized controlled trials", 0.5),
             (99723, "cohort", 0.123)])
        cur.executemany("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, %s)",
                        [(Q_SID, i) for i in Q_IDS])
    try:
        r = TestClient(main.app).post(
            "/admin/recompute-quality-scores",
            params={"only_missing": "false", "designs": "synthesis", "scenario_id": Q_SID},
            headers={"X-API-Key": "test-write-key"})
        assert r.status_code == 200, r.text
        assert r.json()["scanned"] == 2, r.json()
        with db_conn.cursor() as cur:
            cur.execute("SELECT id, quality_score FROM literature_document WHERE id = ANY(%s)", (list(Q_IDS),))
            got = dict(cur.fetchall())
        assert got[99721] == pytest.approx(main._compute_quality_score(
            study_design="Systematic literature review", year=2020)), got
        assert got[99721] <= 0.55, "it kept the 0.92 of the bare word 'systematic'"
        assert got[99723] == pytest.approx(0.123), "a design whose tier did not change was rewritten"
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (Q_SID,))
            cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(Q_IDS),))


# ── The library-wide status counts the text held once ───────────────────────

def test_the_library_status_counts_the_text_held_with_one_semi_join(designs, db_conn):
    """Two correlated probes of `document_chunk` per row of a million-row library, on every
    opening of the Corpus panel: the count reads the stored flag now (Cost PR C), and says
    the same. The
    `todo` is what the library's batch takes (WP-10's review, `fulltext_todo_sql`): an
    article whose text was looked for this week is left out, so `todo` is not the total
    minus the text held; it is counted in the WHERE, as an anti-join, not per row."""
    from fastapi.testclient import TestClient
    from api.pipeline import fulltext_todo_sql
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type)"
                    " VALUES (%s, 0, 'Methods. Results.', 'fulltext_section')", (IDS[0],))
        cur.execute("UPDATE literature_document SET fulltext_checked_at = NOW() WHERE id = %s", (IDS[1],))
    try:
        with db_conn.cursor() as cur:
            plans = []
            for sql in (main.library_fulltext_held_sql(), main.library_fulltext_todo_sql()):
                cur.execute("EXPLAIN " + sql)
                plans.append("\n".join(r[0] for r in cur.fetchall()))
            cur.execute(f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {main.has_fulltext_chunk_sql('ld')}),"
                        f" COUNT(*) FILTER (WHERE {fulltext_todo_sql()})"
                        " FROM literature_document ld WHERE ld.project_context = 'literev'")
            total, held, todo = cur.fetchone()
        for plan in plans:
            assert "SubPlan" not in plan, plan
        assert held >= 1 and todo < total - held, "the article looked for this week is not to do"
        body = TestClient(main.app).get("/enrichment/status").json()
        assert body["total"] == total
        assert body["fulltext"]["count"] == held and body["fulltext"]["todo"] == todo, body
        assert "has_fulltext_chunk_sql" not in inspect.getsource(main.get_enrichment_status).split(
            "else:")[1], "the library-wide branch probes the chunks per row again"
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM document_chunk WHERE document_id = %s AND chunk_type = 'fulltext_section'",
                        (IDS[0],))
            cur.execute("UPDATE literature_document SET fulltext_checked_at = NULL WHERE id = %s", (IDS[1],))
