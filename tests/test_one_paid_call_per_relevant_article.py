"""One paid call per relevant article, over a small simulated scenario (Cost PR C).

The bill of 28 October: the extraction made about 2.6 calls per relevant article over 36 hours.
This runs the extraction worker through every road that used to cost a second call, with a fake
client that counts the calls per article, and asserts exactly one paid call per article relevant
at the end, none for the one the rescore dropped:

- A: its full text is stored; its call rescores the scenario (E drops below the threshold, F
  crosses into it, the move is dated) and C's text arrives meanwhile;
- B: the full-text step found none: read once, from its abstract;
- C: never looked for: waits, its text arrives during the run, read once, from the text;
- D: read from its abstract, its text arrives after the run: no automatic second read;
- E: relevant when the run listed it, dropped by the rescore: never called;
- F: crosses into the subset by the rescore: read once, in the next generation (the run
  lists the subset once more when its list is read, and reads what it had not seen);
- X: shared by two scenarios whose runs go at the same time: called once;
- H: a 400,000-character text whose answer is cut at the ceiling: one call, salvaged.

Measured against the base 6b9e180 with the same harness (a scratch script, numbers in the PR
description): A 1, B 1, C 1, D 2, E 1, F 1, X 2, H 2, so 11 calls for the 7 articles relevant at
the end (1.57 per article, and H's two calls kept no row); here 7 (1.0).
"""
from __future__ import annotations

import json
import threading
import time
import types
from collections import Counter

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import extraction as X  # noqa: E402
from conftest import ensure_document_columns, patch_app  # noqa: E402

S1, S2 = "usr-sim-one-call-a", "usr-sim-one-call-b"
A, B, C, D, E, F, XS, H = range(9401, 9409)
IDS = [A, B, C, D, E, F, XS, H]
ABSTRACT = ("Outbreak of avian influenza A(H5N1) in a poultry holding. Seventeen exposed persons were "
            "identified; none seroconverted. Among the staff, 7 of 7 were not vaccinated.")
TEXT = " Methods. We followed 17 exposed persons. Results. 7 of 7 were not vaccinated. " + "z" * 900


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                        # noqa: BLE001
        return False


def _sql(sql, *args):
    from sqlalchemy import text
    with main.engine.begin() as conn:
        conn.execute(text(sql), {f"p{k}": v for k, v in enumerate(args)})


def _store_text(doc, body=None):
    _sql("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
         "VALUES (:p0, 0, :p1, 'fulltext_section')", doc, body or f"Paper {doc}." + TEXT)
    _sql("UPDATE literature_document SET fulltext_outcome = 'stored' WHERE id = :p0", doc)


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
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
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
        outcome = {A: "stored", B: "not_found", C: None, D: "not_found", E: "not_found", F: "not_found",
                   XS: "not_found", H: "stored"}
        for i in IDS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, is_duplicate, "
                        "project_context, fulltext_outcome) VALUES (%s, %s, %s, 2026, 'pubmed', false, "
                        "'literev', %s)", (i, f"Paper {i}", ABSTRACT, outcome[i]))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, %s)", (S1, i, 0.2 if i == F else 0.9))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES (%s, %s, 0.9)", (S2, XS))
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                    "VALUES (%s, 0, %s, 'fulltext_section')", (A, f"Paper {A}." + TEXT))
        # H: a 400,000-character paper, cut at the 300,000 the extraction reads.
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                    "VALUES (%s, 0, %s, 'fulltext_section')",
                    (H, f"Paper {H}." + TEXT + " Table 4. veterinary staff 7 of 7." * 11000))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(X, "_EXTRACTION_WORKERS", 1)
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
    for sid in (S1, S2):
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
    cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (IDS,))
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))


def _rows(n):
    return [{"sheet": "human_exp", "group": "occupation", "covariate": f"staff {k}", "value": k,
             "quote": "7 of 7"} for k in range(n)]


def test_every_relevant_article_costs_exactly_one_paid_call(seeded, monkeypatch):
    from api.scenario_store import mark_corpus_moved
    calls: Counter = Counter()
    sources: dict = {}
    lock = threading.Lock()
    tried_x: set = set()
    real_claim = X._claim_article

    def claim(scenario_id, row, me, mode):
        got = real_claim(scenario_id, row, me, mode)
        if int(row["id"]) == XS:
            with lock:
                tried_x.add(scenario_id)
        return got
    monkeypatch.setattr(X, "_claim_article", claim)

    def create(**kw):
        body = json.loads(kw["messages"][1]["content"])
        i = int(body["text"].split()[1].rstrip("."))
        with lock:
            calls[i] += 1
            sources.setdefault(i, []).append(body["text_is"])
        if i == A:
            # A rescore during the run: E drops below the threshold, F crosses into it, and the
            # move is dated as the scoring dates it. C's full text arrives meanwhile.
            _sql("UPDATE article_scenarios SET similarity_score = 0.1 WHERE scenario_id = :p0 AND document_id = :p1",
                 S1, E)
            _sql("UPDATE article_scenarios SET similarity_score = 0.9 WHERE scenario_id = :p0 AND document_id = :p1",
                 S1, F)
            with main.engine.begin() as conn:
                mark_corpus_moved(conn, S1)
            _store_text(C)
        if i == XS:
            # Held in flight until the other scenario's run has reached the shared article.
            t0 = time.time()
            while len(tried_x) < 2 and time.time() - t0 < 15:
                time.sleep(0.02)
        if i == H:
            full = json.dumps({"ref": {"description": "d"}, "coverage": {"occupation": True},
                               "observations": _rows(21)})
            msg = types.SimpleNamespace(content=full[:full.rindex('{"sheet"') + 20])
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="length")])
        raw = {"ref": {"description": "d"}, "coverage": {}, "observations": _rows(1)}
        msg = types.SimpleNamespace(content=json.dumps(raw))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])
    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
    patch_app(monkeypatch, "_llm_client", lambda: client)

    def run(sid):
        X._jobs[sid] = {"running": True, "total": 0, "done": 0, "failed": 0}
        try:
            X._extract_scenario(sid, "Avian influenza")
        finally:
            X._jobs[sid]["running"] = False

    # Two runs at once, sharing X.
    threads = [threading.Thread(target=run, args=(sid,)) for sid in (S1, S2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert tried_x == {S1, S2}, "both runs reached the shared article"
    # D's full text arrives after the run; the next run reads nothing again.
    _store_text(D)
    run(S1)
    run(S2)

    relevant = {r["id"] for sid in (S1, S2) for r in X._relevant_rows(sid)}
    assert relevant == {A, B, C, D, F, XS, H}
    assert {i: calls[i] for i in relevant} == {i: 1 for i in relevant}, dict(calls)
    assert calls[E] == 0, "dropped by the rescore before its turn: never paid for"
    assert sum(calls.values()) == len(relevant)
    assert sources[C] == ["fulltext"] and sources[D] == ["abstract"] and sources[B] == ["abstract"]
    with main.engine.connect() as conn:
        from sqlalchemy import text
        h = conn.execute(text("SELECT extraction_json FROM literature_document WHERE id = :i"), {"i": H}).scalar()
    assert h["salvaged"] is True and h["truncated"] is True and len(h["observations"]) == 20
    st = X.extraction_status(S1)
    assert st["n_upgradable"] == 1, "D can be read again from its text, on demand, at a stated price"
    assert X._jobs[S1]["calls"] == 0, "the last run paid nothing"
