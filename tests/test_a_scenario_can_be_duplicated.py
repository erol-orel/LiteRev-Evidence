"""A scenario can be renamed, and duplicated for a second reviewer, without paying anything again.

The ISS team asked (5 November 2026): how to rename a scenario, and how to give two researchers
with different needs the same scenario to work on independently (the articles one selects for
task T4.5 are not those another selects for T2.4).

What this file pins, on Postgres:

- a copy holds the same article set with its scores, settings, codebook and scoring state, so
  that it is usable at once, without a search, an embedding or a model call;
- the screening decisions, double-blind votes and extraction reviews stay the original
  reviewer's unless the copy asks for them; the original's derived outputs (brief,
  clustering) are absent from the copy; the original is left exactly as it was;
- the copy is the caller's; another user's scenario does not exist for it (404), and a
  read-only key copies nothing (403);
- a copy reads ready and is never relaunched at a restart, never purged as a repeated search,
  and never returned to a search run again;
- every table keyed by a scenario, and every column of the three tables copied column by
  column, carries a decision (SCENARIO_COPY_PLAN and its column plans);
- a rename refuses an empty name; `/access/me` says whether the key is read-only, so that the
  interface hides what it cannot do.
"""
from __future__ import annotations

import hashlib
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient

import main
from api import core as C
from api import scenario_store as SS
from api import scenarios as SC
from api import schema_boot as SB

MASTER = "test-write-key"
A_KEY, B_KEY, R_KEY = "lrk_" + "D" * 43, "lrk_" + "E" * 43, "lrk_" + "G" * 43
A, B, R = "usk-test-dup-a", "usk-test-dup-b", "usk-test-dup-r"
SRC, OTHER, RO_SRC = "usr-duptest-src", "usr-duptest-b", "usr-duptest-r"
DOCS = (99501, 99502, 99503, 99504)


def _rows(cur, sql: str, *args) -> list[tuple]:
    cur.execute(sql, args)
    return cur.fetchall()


@pytest.fixture
def seeded(db_conn):
    """A scenario of user A with four links (scores, decisions, a clustering), its settings
    (a chosen threshold, a codebook, a brief), and a row in each child table a reviewer fills."""
    main._ensure_user_scenarios_table()
    with db_conn.cursor() as cur:
        for uid, name, key, ro in ((A, "Alice", A_KEY, False), (B, "Bob", B_KEY, False), (R, "Tour", R_KEY, True)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix, read_only) VALUES (%s, %s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10], ro))
        cur.execute("INSERT INTO user_scenario_folders (id, name, owner_user_id) VALUES ('fld-duptest-a', 'T2.4', %s)",
                    (A,))
        cur.execute(
            "INSERT INTO user_scenarios (id, name, query, mode, filters, kind, sub_queries, combinator, "
            "search_strategy, scoring_question, scoring_question_by, prisma_identification, result_count, "
            "article_count, pinned, folder_id, owner_user_id, owner_email, populate_status, pipeline_status, "
            "pipeline_done_at, pipeline_done_sha, pipeline_done_read_at, pipeline_lang, created_at) "
            "VALUES (%s, 'HPAI in poultry workers', 'avian influenza AND poultry', 'boolean', "
            "'{\"year_min\": 2000}', 'review', NULL, NULL, '{\"pubmed\": \"x\"}', 'Who catches HPAI?', "
            "'reviewer', '{\"pubmed\": 4}', 4, 4, TRUE, 'fld-duptest-a', %s, 'alice@example.org', 'done', "
            "'done', NOW() - interval '2 days', 'abc', NOW() - interval '2 days', 'en', "
            "NOW() - interval '3 days')", (SRC, A))
        for sid, owner in ((OTHER, B), (RO_SRC, R)):
            cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id) VALUES (%s, %s, 'measles', %s)",
                        (sid, f"scenario {sid}", owner))
        for d in DOCS:
            cur.execute("INSERT INTO literature_document (id, title, source, abstract, year, project_context, "
                        "pico_json) VALUES (%s, %s, 'pubmed', 'An abstract.', 2022, 'literev', '{\"p\": \"workers\"}')",
                        (d, f"Paper {d}"))
        cur.execute(
            "INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, rerank_score, cluster_id, "
            "cluster_label, screening_status, screening_reason, screened_by, reviewer_1_status, reviewer_1_by, "
            "kappa_final_status, learned_score, score_attempts) VALUES "
            "(%s, 99501, 0.81, 0.9, 1, 'Exposure', 'included', NULL, %s, 'included', %s, 'included', 0.95, 1),"
            "(%s, 99502, 0.72, 0.4, 1, 'Exposure', 'excluded', 'wrong population', %s, 'excluded', %s, NULL, 0.2, 1),"
            "(%s, 99503, 0.40, NULL, 2, 'Other', NULL, NULL, NULL, NULL, NULL, NULL, 0.5, 2),"
            "(%s, 99504, NULL, NULL, NULL, NULL, 'included', 'added by hand', %s, NULL, NULL, NULL, NULL, 0)",
            (SRC, A, A, SRC, A, A, SRC, SRC, A))
        cur.execute(
            "INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at, "
            "rerank_threshold, double_blind_below_sample, codebook_json, codebook_by, evidence_brief_json, "
            "evidence_brief_llm_json, clustering_json, recommended_actions_json, extraction_started_at, "
            "corpus_moved_at) VALUES (%s, 0.5, NOW() - interval '1 day', 0.3, 20, '{\"fields\": [\"R0\"]}', %s, "
            "'{\"b\": 1}', '{\"llm\": 1}', '{\"c\": 1}', '{\"a\": 1}', NOW() - interval '1 day', "
            "NOW() - interval '2 days')", (SRC, A))
        cur.execute("INSERT INTO scenario_score_pass (scenario_id, kind, query_sha, updated_at) "
                    "VALUES (%s, 'semantic', 'sha-q', NOW())", (SRC,))
        cur.execute("INSERT INTO scenario_additions (scenario_id, document_id, filename, added_at) "
                    "VALUES (%s, 99504, 'paper.pdf', NOW())", (SRC,))
        cur.execute("INSERT INTO scenario_reviewer (scenario_id, reviewer_code, reviewer_index, registered_at) "
                    "VALUES (%s, 'elena', 1, NOW())", (SRC,))
        cur.execute("INSERT INTO double_blind_audit (scenario_id, document_id, recorded_at) "
                    "VALUES (%s, 99503, NOW())", (SRC,))
        cur.execute("INSERT INTO extraction_review (scenario_id, document_id, obs_key, reviewer, status, updated_at) "
                    "VALUES (%s, 99501, 'r0', 'elena', 'accepted', NOW())", (SRC,))
        cur.execute("INSERT INTO scenario_learning (scenario_id, status, updated_at) VALUES (%s, '{\"n\": 2}', NOW())",
                    (SRC,))
        cur.execute("INSERT INTO scenario_decision_import (scenario_id, report, undo) VALUES (%s, '{}', '{}')",
                    (SRC,))
        cur.execute("INSERT INTO scenario_question (scenario_id, question, answer) VALUES (%s, 'Q?', 'A.')", (SRC,))
        cur.execute("INSERT INTO alert_subscriptions (email, scenario_id) VALUES ('alice@example.org', %s)", (SRC,))
    C.forget_access_cache()
    yield db_conn
    C.forget_access_cache()


@pytest.fixture
def gate(seeded, monkeypatch):
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    C.forget_access_cache()
    C.user_key_failures.clear()
    return TestClient(main.app)


def _snapshot(cur, sid: str) -> dict[str, list]:
    """Every row the scenario has, table by table: what must not move when it is copied."""
    out = {"user_scenarios": _rows(cur, "SELECT row_to_json(u)::text FROM user_scenarios u WHERE id = %s", sid)}
    for table in SS.SCENARIO_CHILD_TABLES:
        cur.execute("SELECT to_regclass(%s)", (table,))
        if cur.fetchone()[0] is not None:
            out[table] = sorted(_rows(cur, f"SELECT row_to_json(t)::text FROM {table} t WHERE scenario_id = %s", sid))
    return out


def _duplicate(client, sid: str, key: str = MASTER, body=None, lang: str = "en"):
    return client.post(f"/user-scenarios/{sid}/duplicate?lang={lang}", headers={"X-API-Key": key}, json=body)


def _count(cur, table: str, sid: str) -> int:
    return _rows(cur, f"SELECT COUNT(*) FROM {table} WHERE scenario_id = %s", sid)[0][0]


# ── Every table and every column carries a decision ──────────────────────────

def test_every_table_keyed_by_a_scenario_has_a_copy_rule():
    assert set(SS.SCENARIO_COPY_PLAN) == set(SS.SCENARIO_CHILD_TABLES), (
        "a table of SCENARIO_CHILD_TABLES has no rule in SCENARIO_COPY_PLAN (api/scenario_store.py): "
        "decide whether a copy takes its rows")
    assert set(SS.SCENARIO_COPY_PLAN.values()) <= {"links", "settings", "always", "decisions", "never"}


def test_every_column_of_the_copied_rows_has_a_rule(db_conn):
    main._ensure_user_scenarios_table()
    for table, plan in (("article_scenarios", SS.ARTICLE_LINK_COPY), ("scenario_settings", SS.SCENARIO_SETTINGS_COPY),
                        ("user_scenarios", SC.SCENARIO_ROW_COPY)):
        with db_conn.cursor() as cur:
            live = {r[0] for r in _rows(cur, "SELECT column_name FROM information_schema.columns "
                                             "WHERE table_schema = 'public' AND table_name = %s", table)}
        assert live - set(plan) == set(), f"{table}: columns no copy rule names: {sorted(live - set(plan))}"


#: The flags and title of the built-in catalogue, removed on 7 November 2026: no code creates
#: or reads them, but production still has the columns (no DROP).
LEGACY_COLUMNS = ("is_system", "hidden", "title")


def test_the_legacy_catalogue_columns_are_not_created_and_left_to_their_default():
    assert all(SC.SCENARIO_ROW_COPY[c] == "default" for c in LEGACY_COLUMNS)
    import inspect
    ddl = inspect.getsource(SC._ensure_user_scenarios_table)
    for c in LEGACY_COLUMNS:
        assert f"ADD COLUMN IF NOT EXISTS {c} " not in ddl, c


def test_a_copy_works_on_a_database_that_still_has_the_legacy_columns(seeded, scratch_schema):
    """Production keeps `is_system`, `hidden` and `title` on `user_scenarios` (no DROP): the
    copy leaves them to their default, says nothing about a column without a rule, and copies
    the rest as on a fresh database (the session's, which never had them)."""
    import logging

    with seeded.cursor() as cur:
        cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' "
                    "AND table_name = 'user_scenarios' AND column_name = ANY(%s)", (list(LEGACY_COLUMNS),))
        assert cur.fetchall() == [], "the fresh database has none of them"
        children = [t for t in SS.SCENARIO_CHILD_TABLES
                    if _rows(cur, "SELECT to_regclass(%s) IS NOT NULL", t)[0][0]]
    conn = scratch_schema("user_scenarios", *children)
    conn.execute("ALTER TABLE user_scenarios ADD COLUMN is_system BOOLEAN DEFAULT FALSE, "
                 "ADD COLUMN hidden BOOLEAN DEFAULT FALSE, ADD COLUMN title TEXT")
    conn.execute("UPDATE user_scenarios SET hidden = TRUE, title = 'An old title' WHERE id = %s", (SRC,))
    seen: list[str] = []

    class _Catch(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    handler = _Catch(level=logging.WARNING)
    SC.logger.addHandler(handler)
    try:
        card = SC.duplicate_user_scenario(SRC, None, request=None, lang="en")
    finally:
        SC.logger.removeHandler(handler)
    assert not [m for m in seen if "in no copy plan" in m], seen
    new = card["id"]
    assert card["article_count"] == 4 and card["duplicated_from"] == SRC
    row = conn.execute("SELECT is_system, hidden, title, name FROM user_scenarios WHERE id = %s", (new,)).fetchone()
    assert row == (False, False, None, "HPAI in poultry workers (copy)")
    assert conn.execute("SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = %s", (new,)).fetchone()[0] == 4


# ── The copy, without and with the decisions ─────────────────────────────────

def test_a_copy_has_the_articles_and_scores_but_not_the_decisions(seeded, client):
    with seeded.cursor() as cur:
        before = _snapshot(cur, SRC)
    r = _duplicate(client, SRC)
    assert r.status_code == 201, r.text
    card = r.json()
    new = card["id"]
    assert new.startswith("usr-") and new != SRC
    assert card["name"] == "HPAI in poultry workers (copy)"
    assert card["pinned"] is True and card["duplicated_from"] == SRC
    assert card["folder_id"] == "fld-duptest-a" and card["kind"] == "review"
    assert card["article_count"] == 4 and card["included_count"] == 0 and card["excluded_count"] == 0
    with seeded.cursor() as cur:
        links = _rows(cur, "SELECT document_id, similarity_score, rerank_score, screening_status, screening_reason, "
                           "screened_by, reviewer_1_status, kappa_final_status, learned_score, cluster_id, "
                           "score_attempts FROM article_scenarios WHERE scenario_id = %s ORDER BY document_id", new)
        assert [(d, s, rr, a) for d, s, rr, *_rest, a in links] == [
            (99501, 0.81, 0.9, 1), (99502, 0.72, 0.4, 1), (99503, 0.40, None, 2), (99504, None, None, 0)]
        assert all(row[3:10] == (None,) * 7 for row in links), "no decision, no learnt score, no cluster"
        row = _rows(cur, "SELECT query, mode, filters::text, search_strategy::text, scoring_question, "
                         "scoring_question_by, prisma_identification::text, owner_user_id, owner_email, "
                         "populate_status, pipeline_status, pipeline_done_at, pipeline_done_sha, pipeline_lang "
                         "FROM user_scenarios WHERE id = %s", new)[0]
        assert row[:7] == ("avian influenza AND poultry", "boolean", '{"year_min": 2000}', '{"pubmed": "x"}',
                           "Who catches HPAI?", "reviewer", '{"pubmed": 4}')
        assert row[7] is None, "the master key's own copy"
        assert row[8:] == (None, "done", "done", None, None, None)
        s = _rows(cur, "SELECT similarity_threshold, similarity_threshold_set_at IS NOT NULL, rerank_threshold, "
                       "double_blind_below_sample, codebook_json::text, codebook_by, evidence_brief_json, "
                       "evidence_brief_llm_json, clustering_json, recommended_actions_json, extraction_started_at, "
                       "corpus_moved_at > NOW() - interval '1 minute' FROM scenario_settings WHERE scenario_id = %s",
                  new)[0]
        assert s == (0.5, True, 0.3, 20, '{"fields": ["R0"]}', A, None, None, None, None, None, True)
        assert _rows(cur, "SELECT kind, query_sha FROM scenario_score_pass WHERE scenario_id = %s", new) == [
            ("semantic", "sha-q")]
        assert _rows(cur, "SELECT document_id, filename FROM scenario_additions WHERE scenario_id = %s", new) == [
            (99504, "paper.pdf")]
        for table in ("scenario_reviewer", "double_blind_audit", "extraction_review", "scenario_learning",
                      "scenario_decision_import", "scenario_question", "alert_subscriptions"):
            assert _count(cur, table, new) == 0, table
        # The facts cached on the article row are the library's: one row, shared.
        assert _rows(cur, "SELECT pico_json::text FROM literature_document WHERE id = 99501") == [('{"p": "workers"}',)]
        assert _snapshot(cur, SRC) == before, "the original is left exactly as it was"


def test_a_copy_can_take_the_decisions(seeded, client):
    r = _duplicate(client, SRC, body={"name": "  T4.5 Elena  ", "copy_decisions": True}, lang="fr")
    assert r.status_code == 201, r.text
    card = r.json()
    new = card["id"]
    assert card["name"] == "T4.5 Elena"
    assert card["included_count"] == 2 and card["excluded_count"] == 1
    with seeded.cursor() as cur:
        assert _rows(cur, "SELECT document_id, screening_status, screening_reason, screened_by, reviewer_1_status, "
                          "kappa_final_status, learned_score, cluster_id FROM article_scenarios "
                          "WHERE scenario_id = %s AND document_id IN (99501, 99502) ORDER BY document_id", new) == [
            (99501, "included", None, A, "included", "included", 0.95, None),
            (99502, "excluded", "wrong population", A, "excluded", None, 0.2, None)]
        for table in ("scenario_reviewer", "double_blind_audit", "extraction_review", "scenario_learning"):
            assert _count(cur, table, new) == 1, table
        for table in ("scenario_decision_import", "scenario_question", "alert_subscriptions"):
            assert _count(cur, table, new) == 0, table
        assert _count(cur, "extraction_review", SRC) == 1


def test_the_default_name_is_in_the_callers_language(seeded, client):
    assert _duplicate(client, SRC, lang="fr").json()["name"] == "HPAI in poultry workers (copie)"
    r = _duplicate(client, SRC, body={"name": "   "})
    assert r.status_code == 422, "an empty name is refused"


def test_a_scenario_whose_search_runs_is_not_copied(seeded, client, monkeypatch):
    monkeypatch.setitem(SC._user_scenario_populate_jobs, SRC, {"status": "running", "heartbeat": __import__("time").time()})
    r = _duplicate(client, SRC)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "scenario_busy"
    with seeded.cursor() as cur:
        assert _rows(cur, "SELECT COUNT(*) FROM user_scenarios WHERE duplicated_from = %s", SRC) == [(0,)]


def test_an_unknown_scenario_is_a_404(seeded, client):
    assert _duplicate(client, "usr-duptest-none").status_code == 404


# ── Whose copy, and who may make one ─────────────────────────────────────────

def test_the_copy_is_the_callers_and_others_are_refused(gate, seeded):
    r = _duplicate(gate, SRC, key=A_KEY)
    assert r.status_code == 201, r.text
    new = r.json()["id"]
    assert r.json()["folder_id"] == "fld-duptest-a", "its own folder"
    with seeded.cursor() as cur:
        assert _rows(cur, "SELECT owner_user_id FROM user_scenarios WHERE id = %s", new) == [(A,)]
    listed = {s["id"] for s in gate.get("/user-scenarios", headers={"X-API-Key": A_KEY}).json()}
    assert {SRC, new} <= listed
    # Bob cannot read Alice's scenario: it does not exist for him.
    r = _duplicate(gate, SRC, key=B_KEY)
    assert r.status_code == 404 and r.json()["detail"] == "Scenario not found"
    # The demo tour's key copies nothing, not even its own scenario.
    r = _duplicate(gate, RO_SRC, key=R_KEY)
    assert r.status_code == 403 and r.json()["detail"] == C.READ_ONLY_REFUSAL
    with seeded.cursor() as cur:
        assert _rows(cur, "SELECT COUNT(*) FROM user_scenarios WHERE duplicated_from IN (%s, %s)", SRC, RO_SRC) == [(1,)]


def test_a_user_copy_of_a_scenario_filed_in_anothers_folder_is_filed_nowhere(gate, seeded):
    with seeded.cursor() as cur:
        cur.execute("INSERT INTO user_scenario_folders (id, name) VALUES ('fld-duptest-master', 'Master')")
        cur.execute("UPDATE user_scenarios SET folder_id = 'fld-duptest-master' WHERE id = %s", (SRC,))
    r = _duplicate(gate, SRC, key=A_KEY)
    assert r.status_code == 201 and r.json()["folder_id"] is None


def test_access_me_says_whether_the_key_only_reads(gate):
    assert gate.get("/access/me", headers={"X-API-Key": R_KEY}).json() == {
        "role": "read_only", "kind": "user", "read_only": True, "name": "Tour", "previews": [], "guest": False}
    assert gate.get("/access/me", headers={"X-API-Key": A_KEY}).json()["read_only"] is False
    assert gate.get("/access/me", headers={"X-API-Key": MASTER}).json()["kind"] == "master"
    assert gate.get("/access/me").status_code == 401


# ── A copy is ready: never relaunched, purged or taken for the search run again ──

def test_a_copy_is_never_relaunched(seeded, client, monkeypatch):
    with seeded.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET populate_status = 'unranked', pipeline_status = 'running' WHERE id = %s",
                    (SRC,))
    new = _duplicate(client, SRC).json()["id"]
    with seeded.cursor() as cur:
        assert _rows(cur, "SELECT populate_status, pipeline_status, pipeline_done_at FROM user_scenarios "
                          "WHERE id = %s", new) == [("unranked", "done", None)]
    started: list = []
    monkeypatch.setenv("RESUME_ON_STARTUP", "1")
    monkeypatch.setattr(SB, "_start_pipeline_thread", lambda *a, **k: started.append(("pipeline", a[0])))
    monkeypatch.setattr(SB, "_start_populate_job", lambda *a, **k: started.append(("search", a[0])))
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda *a, **k: started.append(("budget", a[0])) or "started")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    SB._relaunch_orphans(only=new)
    assert SB.relaunch_budget_paused_pipelines(only=new) == []
    assert started == []
    # Not by chance: the copy is a new scenario, whose pipeline a restart would relaunch had
    # it been copied running.
    with seeded.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'running' WHERE id = %s", (new,))
    try:
        SB._relaunch_orphans(only=new)
        assert started == [("pipeline", new)]
    finally:
        SC._user_scenario_pipeline_jobs.pop(new, None)


def _decided(cur, sid: str) -> list[tuple]:
    return _rows(cur, "SELECT document_id, screening_status FROM article_scenarios "
                      "WHERE scenario_id = %s AND screening_status IS NOT NULL ORDER BY document_id", sid)


def test_an_identical_search_after_a_copy_leaves_both_intact_with_their_decisions(seeded, client):
    # The master key's search, unpinned and in no folder, and its copy unpinned too: the same
    # owner, query and mode, all the purge and the upsert look at, and the copy's decisions.
    with seeded.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pinned = FALSE, folder_id = NULL, owner_user_id = NULL "
                    "WHERE id = %s", (SRC,))
        before = _decided(cur, SRC)
    new = _duplicate(client, SRC, body={"copy_decisions": True}).json()["id"]
    with seeded.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pinned = FALSE, folder_id = NULL WHERE id = %s", (new,))
    with main.engine.begin() as conn:
        assert SC._purge_duplicate_searches(conn) == [], "two unpinned twins, each with its reviewer's work"
    # The same search run again, twice (each creation purges first), then copied again.
    body = {"name": "again", "query": "avian influenza AND poultry", "mode": "boolean", "search_strategy": {"q": "x"}}
    first = client.post("/user-scenarios", headers={"X-API-Key": MASTER}, json=body)
    assert first.status_code == 201 and first.json()["id"] not in (SRC, new), "neither is overwritten"
    second = client.post("/user-scenarios", headers={"X-API-Key": MASTER}, json=body)
    assert second.json()["id"] == first.json()["id"], "a plain search is still reused"
    assert _duplicate(client, SRC).status_code == 201
    with seeded.cursor() as cur:
        assert _rows(cur, "SELECT id, name FROM user_scenarios WHERE id IN (%s, %s) ORDER BY id = %s", SRC, new, new) == [
            (SRC, "HPAI in poultry workers"), (new, "HPAI in poultry workers (copy)")]
        assert _decided(cur, SRC) == before == _decided(cur, new) and len(before) == 3


#: A person's work, one kind per case: each is enough to keep a search out of the purge and
#: out of the upsert's overwrite.
WORK = {
    "decision": "UPDATE article_scenarios SET screening_status = 'excluded' WHERE scenario_id = %(s)s",
    "double-blind vote": "UPDATE article_scenarios SET reviewer_2_status = 'included' WHERE scenario_id = %(s)s",
    "threshold": "INSERT INTO scenario_settings (scenario_id, similarity_threshold, similarity_threshold_set_at) "
                 "VALUES (%(s)s, 0.6, NOW())",
    "codebook": "INSERT INTO scenario_settings (scenario_id, codebook_json, codebook_by) VALUES (%(s)s, '{}', 'master')",
    "scoring question": "UPDATE user_scenarios SET scoring_question = 'q', scoring_question_by = 'reviewer' "
                        "WHERE id = %(s)s",
    "addition": "INSERT INTO scenario_additions (scenario_id, document_id) VALUES (%(s)s, 99501)",
    "extraction review": "INSERT INTO extraction_review (scenario_id, document_id, obs_key, reviewer, status) "
                         "VALUES (%(s)s, 99501, 'k', 'r', 'accepted')",
    "double-blind reviewer": "INSERT INTO scenario_reviewer (scenario_id, reviewer_code, reviewer_index, "
                             "registered_at) VALUES (%(s)s, 'r', 1, NOW())",
}


@pytest.mark.parametrize("work", sorted(WORK))
def test_a_search_with_a_persons_work_is_neither_purged_nor_overwritten(seeded, client, work):
    worked, plain, saved = "usr-duptest-worked", "usr-duptest-plain", "usr-duptest-saved"
    query = "rabies AND dogs"
    with seeded.cursor() as cur:
        for sid, pinned, age in ((worked, False, 3), (plain, False, 2), (saved, True, 1)):
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, pinned, created_at) "
                        "VALUES (%s, %s, %s, 'boolean', %s, NOW() - %s * interval '1 hour')",
                        (sid, sid, query, pinned, age))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, 99501, 0.7)", (sid,))
        cur.execute(WORK[work], {"s": worked})
    with main.engine.begin() as conn:
        purged = [p[0] for p in SC._purge_duplicate_searches(conn)]
    assert purged == [plain], "the plain repeat goes, the worked one stays"
    with seeded.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (saved,))
    r = client.post("/user-scenarios", headers={"X-API-Key": MASTER},
                    json={"name": "overwritten?", "query": query, "mode": "boolean", "search_strategy": {"q": "x"}})
    assert r.status_code == 201 and r.json()["id"] != worked
    with seeded.cursor() as cur:
        assert _rows(cur, "SELECT name FROM user_scenarios WHERE id = %s", worked) == [(worked,)]
        assert _count(cur, "article_scenarios", worked) == 1


# ── Rename ───────────────────────────────────────────────────────────────────

def test_a_rename_refuses_an_empty_name(seeded, client):
    h = {"X-API-Key": MASTER}
    for blank in ("", "   "):
        assert client.patch(f"/user-scenarios/{SRC}", headers=h, json={"name": blank}).status_code == 422
    r = client.patch(f"/user-scenarios/{SRC}", headers=h, json={"name": "  T2.4 Marco "})
    assert r.status_code == 200 and r.json()["name"] == "T2.4 Marco"
    assert json.loads(json.dumps(r.json()))["pinned"] is True, "a rename changes nothing else"
