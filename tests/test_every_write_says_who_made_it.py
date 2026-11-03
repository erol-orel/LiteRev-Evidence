"""Every write a reviewer makes says which key made it (WP-39, the identity half).

Until now a decision named a reviewer code or a typed label at best, and nothing said which
key was behind it: with one key per user (PR #443), "who decided" has a true answer. Each
reviewer's write now records it, as `core.actor_of` says it: the id of the user key
(`api_users.id`), or "master" for the master key.

- `article_scenarios.screened_by`: one decision, an import, an inclusion by hand, the
  agreement of two reviewers, an arbitration, a narrowing (subset) and its undo; the undo of
  an import puts the former back;
- `article_scenarios.reviewer_1_by`, `reviewer_2_by`: each double-blind vote, and its change;
- `scenario_decision_import.imported_by`, `undone_by`;
- `scenario_settings.codebook_by`, `spec_decided_by` (with `spec_decision`, `spec_decided_at`);
- `extraction_review.written_by` and the assistant's proposals (`decided_by`): pinned in
  tests/test_extraction_review.py and tests/test_question_history.py.

The conflicts panel shows the name behind each vote. And a master key shorter than 32
characters is said loudly at startup, without refusing to start.
"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import logging

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from api import core as C  # noqa: E402

MASTER = "test-write-key"
A_KEY = "lrk_" + "E" * 43
A = "usk-test-who-a"
SID = "usr-whotest-a"
DOCS = {9_320_001: "10.5555/who.1", 9_320_002: "10.5555/who.2", 9_320_003: "10.5555/who.3",
        9_320_004: "10.5555/who.4"}
HA, HM = {"X-API-Key": A_KEY}, {"X-API-Key": MASTER}


def _purge(cur) -> None:
    cur.execute("DELETE FROM scenario_decision_import WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM scenario_additions WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM scenario_reviewer WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
    cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
    cur.execute("DELETE FROM api_users WHERE id = %s", (A,))


@pytest.fixture
def scenario(db_conn, monkeypatch):
    """Alice owns a scenario of four papers; the gate is on; no background work."""
    from conftest import patch_app
    from search_tables import ensure_search_tables
    patch_app(monkeypatch, "schedule_retrain", lambda sid: True)
    patch_app(monkeypatch, "score_new_links", lambda sid: True)
    patch_app(monkeypatch, "suggest_mapping", lambda header, rows, lang=None: {})
    with db_conn.cursor() as cur:
        created_chunk_table = ensure_search_tables(cur)
    main._ensure_user_scenarios_table()
    main._ensure_scenario_settings_table()
    main._ensure_spec_proposal_columns()
    main._ensure_codebook_column()
    main._ensure_import_tables()
    main._ensure_additions_table()
    main._ensure_reviewer_registry()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    C.forget_access_cache()
    C.user_key_failures.clear()
    with db_conn.cursor() as cur:
        _purge(cur)
        cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix) VALUES (%s, 'Alice', %s, %s)",
                    (A, hashlib.sha256(A_KEY.encode()).hexdigest(), A_KEY[:10]))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, owner_user_id) "
                    "VALUES (%s, 'Who', 'avian influenza', 'boolean', '{}', %s)", (SID, A))
        for doc_id, doi in DOCS.items():
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context, doi, "
                        "title_norm) VALUES (%s, %s, 'An abstract long enough to be read.', 'pubmed', "
                        "'literev', %s, %s)", (doc_id, f"Paper {doi}", doi, f"paper {doi}"))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, 0.8)", (SID, doc_id))
    yield TestClient(main.app), db_conn
    with db_conn.cursor() as cur:
        _purge(cur)
        if created_chunk_table:
            cur.execute("DROP TABLE IF EXISTS document_chunk")
    C.forget_access_cache()


def _link(conn, doc_id: int, *cols: str):
    with conn.cursor() as cur:
        cur.execute(f"SELECT {', '.join(cols)} FROM article_scenarios WHERE scenario_id = %s "
                    "AND document_id = %s", (SID, doc_id))
        return cur.fetchone()


def _settings(conn, *cols: str):
    with conn.cursor() as cur:
        cur.execute(f"SELECT {', '.join(cols)} FROM scenario_settings WHERE scenario_id = %s", (SID,))
        return cur.fetchone()


D1, D2, D3, D4 = list(DOCS)


def test_one_decision_names_its_key(scenario):
    c, conn = scenario
    assert c.post(f"/user-scenarios/{SID}/articles/{D1}/screen?status=included", headers=HA).status_code == 200
    assert c.post(f"/user-scenarios/{SID}/articles/{D2}/screen?status=excluded", headers=HM).status_code == 200
    assert _link(conn, D1, "screening_status", "screened_by") == ("included", A)
    assert _link(conn, D2, "screening_status", "screened_by") == ("excluded", "master")


def test_each_double_blind_vote_names_its_key_and_the_panel_shows_it(scenario):
    c, conn = scenario

    def vote(doc, status, code, h):
        r = c.post(f"/user-scenarios/{SID}/double-blind/decision", headers=h,
                   json={"article_id": doc, "status": status, "reviewer_code": code})
        assert r.status_code == 200, r.text[:300]
        return r.json()

    # A disagreement: Alice as R-1, the master key as R-2.
    vote(D1, "included", "R-1", HA)
    vote(D1, "excluded", "R-2", HM)
    assert _link(conn, D1, "reviewer_1_by", "reviewer_2_by") == (A, "master")
    rows = {r["id"]: r for r in c.get(f"/user-scenarios/{SID}/double-blind/conflicts", headers=HA).json()}
    assert (rows[D1]["reviewer_1_by_name"], rows[D1]["reviewer_2_by_name"]) == ("Alice", "master")
    # The arbitration is the arbitrator's.
    r = c.post(f"/user-scenarios/{SID}/double-blind/resolve?article_id={D1}&final_status=included", headers=HA)
    assert r.status_code == 200, r.text[:300]
    assert _link(conn, D1, "screening_status", "screened_by") == ("included", A)
    # An agreement is the decision of the vote that completed the pair.
    vote(D2, "excluded", "R-1", HA)
    vote(D2, "excluded", "R-2", HM)
    assert _link(conn, D2, "screening_status", "screened_by") == ("excluded", "master")
    # A changed vote names its key, and so does the status it unsettles.
    r = c.post(f"/user-scenarios/{SID}/double-blind/decision/change", headers=HA,
               json={"article_id": D2, "status": "included", "reviewer_code": "R-1"})
    assert r.status_code == 200, r.text[:300]
    assert _link(conn, D2, "reviewer_1_by", "screening_status", "screened_by") == (A, "pending", A)


def test_an_import_names_who_imported_and_who_undid(scenario, db_conn):
    c, conn = scenario
    with conn.cursor() as cur:                     # the master key had decided D2 before
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded', screened_by = 'master' "
                    "WHERE scenario_id = %s AND document_id = %s", (SID, D2))
    csv = ("Title,DOI,Decision\n"
           f"Paper {DOCS[D1]},{DOCS[D1]},Included\n"
           f"Paper {DOCS[D2]},{DOCS[D2]},Included\n")
    r = c.post(f"/user-scenarios/{SID}/decisions/import?overwrite=true", headers=HA,
               files={"file": ("rayyan.csv", io.BytesIO(csv.encode()), "text/csv")})
    assert r.status_code == 200, r.text[:300]
    assert r.json()["applied"] == 2
    assert _link(conn, D1, "screening_status", "screened_by") == ("included", A)
    assert _link(conn, D2, "screening_status", "screened_by") == ("included", A)
    listed = c.get(f"/user-scenarios/{SID}/decisions/imports", headers=HA).json()["imports"][0]
    assert (listed["imported_by"], listed["imported_by_name"]) == (A, "Alice")
    assert c.post(f"/user-scenarios/{SID}/decisions/undo", headers=HM).status_code == 200
    listed = c.get(f"/user-scenarios/{SID}/decisions/imports", headers=HA).json()["imports"][0]
    assert (listed["undone_by"], listed["undone_by_name"]) == ("master", "master")
    # Each article is back as it was, its author with it.
    assert _link(conn, D1, "screening_status", "screened_by") == (None, None)
    assert _link(conn, D2, "screening_status", "screened_by") == ("excluded", "master")


def test_an_inclusion_by_hand_names_its_key(scenario, monkeypatch):
    from conftest import patch_app
    c, conn = scenario
    # A record of the live panel, included by hand: the paper is D3, its link new.
    with conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s AND document_id = %s", (SID, D3))
    patch_app(monkeypatch, "_ingest_doc_direct", lambda **kw: (D3, False))
    out = main.ingest_live_records(SID, [{"title": f"Paper {DOCS[D3]}", "doi": DOCS[D3]}], include=True, by=A)
    assert out["added"] == 1, out
    assert _link(conn, D3, "screening_status", "screened_by") == ("included", A)
    # The routes hand their caller down; the upload's records go through the same writer.
    assert "by=actor_of(request)" in inspect.getsource(main.ingest_live_search_records)
    assert "actor_of(request)" in inspect.getsource(main.upload_scenario_articles)
    assert "by=by" in inspect.getsource(main._add_one_record)


def test_the_codebook_and_the_spec_name_who_decided(scenario):
    c, conn = scenario
    nodes = [{"sheet": "human_susc", "l1": "sex", "label_en": "Sex"}]
    r = c.put(f"/user-scenarios/{SID}/codebook", json={"nodes": nodes}, headers=HA)
    assert r.status_code == 200, r.text[:300]
    assert _settings(conn, "codebook_by") == (A,)
    assert c.delete(f"/user-scenarios/{SID}/codebook", headers=HM).status_code == 200
    assert _settings(conn, "codebook_by") == ("master",)

    def propose():
        with conn.cursor() as cur:
            cur.execute("UPDATE scenario_settings SET variables_proposal_json = %s WHERE scenario_id = %s",
                        (json.dumps({"model_spec": {"version": 1, "features": []}}), SID))
    propose()
    r = c.post(f"/scenarios/{SID}/model/spec/proposal/validate", json={"action": "reject"}, headers=HA)
    assert r.status_code == 200, r.text[:300]
    by, decision, at = _settings(conn, "spec_decided_by", "spec_decision", "spec_decided_at")
    assert (by, decision) == (A, "rejected") and at is not None
    propose()
    r = c.post(f"/scenarios/{SID}/model/spec/proposal/validate", json={"action": "accept", "retrain": False},
               headers=HM)
    assert r.status_code == 200, r.text[:300]
    assert _settings(conn, "spec_decided_by", "spec_decision") == ("master", "accepted")
    r = c.post(f"/scenarios/{SID}/variables/validate", json={}, headers=HA)
    assert r.status_code == 200, r.text[:300]
    assert _settings(conn, "spec_decided_by", "spec_decision") == (A, "validated")


# ── The accessor, and every reviewer's write route through it ──────────────────

def test_the_author_of_a_write():
    class _Req:
        class state:                                    # noqa: N801 - a request's namespace
            caller = C.Caller("user", A, "Alice")
    assert C.actor_of(_Req()) == A
    assert C.actor_of(None) == "master", "no gate: only the master key writes"
    _Req.state.caller = C.MASTER_CALLER
    assert C.actor_of(_Req()) == "master"


def test_every_reviewer_write_records_its_author():
    for fn in (main.screen_user_scenario_article, main.submit_double_blind_decision, main.resolve_conflict,
               main.change_user_scenario_double_blind_decision, main.import_decisions,
               main.undo_decision_import, main.upload_scenario_articles, main.ingest_live_search_records,
               main.review_observation, main.review_bulk, main.write_codebook, main.import_codebook,
               main.reset_codebook, main.load_codebook_template, main.add_synonym,
               main.validate_scenario_spec_proposal, main.validate_scenario_variables,
               main.edit_scenario_model_spec, main.decide_proposal, main.apply_scenario_subset,
               main.undo_scenario_subset):
        assert "actor_of(request)" in inspect.getsource(fn), fn.__name__
    for fn in (main.submit_user_scenario_double_blind_decision, main.resolve_user_scenario_conflict,
               main.screen_scenario_article):
        assert "request)" in inspect.getsource(fn), f"{fn.__name__} passes the request on"
    assert "screened_by" in inspect.getsource(main._write_ars_screening)


def test_a_short_master_key_is_said_loudly_and_the_api_still_starts(monkeypatch, caplog):
    monkeypatch.setattr(C, "WRITE_API_KEY", "short-key")
    with caplog.at_level(logging.ERROR):
        assert C.warn_write_key_length() is True
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "SECURITY" in said and "shorter than 32" in said and "short-key" not in said
    monkeypatch.setattr(C, "WRITE_API_KEY", "k" * 64)
    assert C.warn_write_key_length() is False
