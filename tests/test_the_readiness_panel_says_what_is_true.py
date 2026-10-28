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
    assert "_ftc.document_id = d.id" in sql and "'fulltext_section'" in sql and "'full_text'" in sql
    assert "has_fulltext" not in sql, "the flag says a link exists, not that a text is held"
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
IDS = list(range(99701, 99706))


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
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS similarity_score DOUBLE PRECISION")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned)"
                    " VALUES (%s, 'Designs', 'q', 'boolean', '{}', TRUE)", (SID,))
        raw = ["Retrospective cohort study", "cohort", "A prospective cohort of 200 workers",
               "cross-sectional survey", "systematic review of cohort studies"]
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
    assert d["by_design_total"] == 3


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
