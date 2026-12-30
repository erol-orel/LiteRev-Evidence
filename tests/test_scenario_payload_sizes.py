"""Payload-size regressions found by scripts/bench_scenario.py on a 25,000-article
scenario:

- GET /scenarios/{id}/settings returned `SELECT *` of scenario_settings, i.e. the
  whole clustering / knowledge-graph / brief caches (2.5 MB) to read one threshold;
- GET /user-scenarios/{id}/corpus?limit=10000 (search results page) shipped 10,000
  full abstracts (27 MB) for a 600-character excerpt.
"""
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import main

SID = "usr-payload-size-test"


@pytest.fixture()
def seeded(db_conn, engine):
    with db_conn.cursor() as cur:
        for tbl, ensure in (("user_scenarios", main._ensure_user_scenarios_table),
                            ("scenario_settings", getattr(main, "_ensure_scenario_settings_table", None))):
            cur.execute("SELECT to_regclass(%s) IS NULL", (tbl,))
            if cur.fetchone()[0] and ensure:
                ensure()
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id IN (9101, 9102)")
        cur.execute(
            "INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, article_count, populate_status, pipeline_status) "
            "VALUES (%s, 'Payload size', 'influenza', 'boolean', '{}', TRUE, 2, 'done', 'done')", (SID,))
        long_abstract = "word " * 400                       # 2,000 characters
        cur.execute("INSERT INTO literature_document (id, title, source, abstract, is_duplicate, project_context) VALUES "
                    "(9101, 'A', 'pubmed', %s, false, 'literev'), (9102, 'B', 'pubmed', %s, false, 'literev')", (long_abstract, long_abstract))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) VALUES "
                    "(%s, 9101, 0.9), (%s, 9102, 0.8)", (SID, SID))
        big_blob = json.dumps({"clusters": [{"points": [{"x": i, "y": i} for i in range(20000)]}]})
        cur.execute(
            "INSERT INTO scenario_settings (scenario_id, similarity_threshold, clustering_json, updated_at) "
            "VALUES (%s, 0.6, %s::jsonb, NOW())", (SID, big_blob))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id IN (9101, 9102)")


def test_settings_do_not_ship_the_cached_artifacts(seeded):
    from fastapi.testclient import TestClient
    r = TestClient(main.app).get(f"/scenarios/{SID}/settings")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["similarity_threshold"] == 0.6
    assert "clustering_json" not in body and "knowledge_graph_json" not in body
    assert body["cached"]["clustering"] is True and body["cached"]["evidence_brief"] is False
    assert len(r.content) < 2_000, len(r.content)            # was ~2.5 MB with the blob


def test_settings_default_when_no_row(engine):
    from fastapi.testclient import TestClient
    body = TestClient(main.app).get("/scenarios/usr-does-not-exist/settings").json()
    assert body["similarity_threshold"] == main.DEFAULT_SIMILARITY_THRESHOLD
    # TOUTE colonne JSON de scenario_settings est annoncée par sa présence, jamais
    # servie : la liste en oubliait cinq, dont les trois plus grosses, si bien qu'une
    # lecture de deux flottants rapatriait 208 ko sur le scénario HPAI (122 ko de
    # projection SEIR, 63 ko de carte des concepts, 38 ko de traductions).
    assert body["cached"] == {
        # `evidence_brief_llm` est le RAPPORT narratif, séparé du portrait depuis qu'on a
        # vu que les deux se détruisaient dans une seule colonne. Il est annoncé comme les
        # autres : quelques milliers de mots ne voyagent pas à chaque ouverture de page.
        "evidence_brief": False, "evidence_brief_llm": False,
        "variables": False, "variables_proposal": False,
        "variables_i18n": False, "clustering": False, "knowledge_graph": False,
        "concept_graph": False, "seir_projection": False, "seir_observed": False,
        "codebook": False, "recommended_actions": False,
        # The extraction someone asked for and that is not finished: read by the extraction
        # status, never served here.
        "extraction_request": False,
        # Likewise for a concept annotation someone asked for.
        "concept_request": False,
        # Likewise for a study card pass someone asked for.
        "study_card_request": False,
        # The settings of the pooled estimates, read by the Analysis panel when it opens.
        "analysis": False,
        # Likewise for a risk-of-bias pass someone asked for.
        "rob_request": False}


def test_every_json_column_of_the_settings_table_is_declared_a_blob(engine):
    """Une colonne JSON ajoutée sans être listée repart dans chaque ouverture de page."""
    from sqlalchemy import text
    with main.engine.connect() as conn:
        cols = {r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'scenario_settings' AND data_type IN ('json', 'jsonb')"))}
    missing = cols - set(main._SETTINGS_BLOB_COLUMNS)
    assert not missing, (
        "ces colonnes JSON sont servies à chaque lecture des paramètres ; ajoutez-les à "
        f"_SETTINGS_BLOB_COLUMNS : {sorted(missing)}")


def test_corpus_abstracts_can_be_truncated_for_excerpt_views(seeded):
    from fastapi.testclient import TestClient
    client = TestClient(main.app)
    full = client.get(f"/user-scenarios/{SID}/corpus?limit=10").json()
    assert full["abstract_truncated"] is False
    assert all(len(a["abstract"]) == 2000 for a in full["articles"])
    short = client.get(f"/user-scenarios/{SID}/corpus?limit=10&abstract_chars=600").json()
    assert short["abstract_truncated"] is True
    assert all(len(a["abstract"]) == 600 for a in short["articles"])
    assert short["total"] == full["total"] == 2                # counts unaffected
    assert client.get(f"/user-scenarios/{SID}/corpus?abstract_chars=-1").status_code == 422
