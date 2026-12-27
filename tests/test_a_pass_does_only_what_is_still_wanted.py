"""What a long pipeline pass, or the background worker, does while the reviewer screens.

Found by following one review from the question to the brief (December 2026):
- the full-text step fetched the 1,257 texts of its first list, 850 of them after the reviewer
  had finished the screening with 15 studies: an article is now asked for only while in scope;
- a record given its abstract after the ranking lost its score and waited for a corpus page
  to be opened: the worker scores it;
- the evidence report was rewritten at the end of the pass over the same 15 studies, over the
  one the reviewer had just generated: it is kept, and says when it is out of date.
"""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

import main
from api import evidence as EV
from api import outputs as O
from api import pipeline as P
from api import relevance as RV

SID = "usr-still-wanted-01"
DOCS = tuple(range(9_520_001, 9_520_005))
ABSTRACT = "An abstract long enough to be scored and read by the reviewer of this scenario."


@pytest.fixture
def review(db_conn):
    main._ensure_user_scenarios_table()
    main._ensure_scenario_settings_table()

    def purge(cur):
        for table, col in (("scenario_settings", "scenario_id"), ("article_scenarios", "scenario_id"),
                           ("user_scenarios", "id")):
            cur.execute(f"DELETE FROM {table} WHERE {col} = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
    with db_conn.cursor() as cur:
        purge(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Still wanted', 'avian influenza', 'boolean', '{}')", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45)", (SID,))
        for doc in DOCS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context, is_duplicate)"
                        " VALUES (%s, %s, %s, 'pubmed', 'literev', FALSE)", (doc, f"Paper {doc}", ABSTRACT))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, 0.8)", (SID, doc))
    yield db_conn
    with db_conn.cursor() as cur:
        purge(cur)


def _exclude(conn, doc):
    with conn.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded' "
                    "WHERE scenario_id = %s AND document_id = %s", (SID, doc))


# ── The full texts ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("scope", ["relevant", "all"])
def test_an_article_excluded_during_the_step_is_not_fetched(review, monkeypatch, scope):
    asked, seen = [], []

    def fetch(row, client=None):
        asked.append(row["id"])
        if len(asked) == 1:                       # the reviewer excludes two while the first downloads
            _exclude(review, DOCS[2])
            _exclude(review, DOCS[3])
        return True, None
    monkeypatch.setattr(P, "_fetch_and_store_fulltext", fetch)
    rows = P.rows_without_fulltext(SID, scope)
    assert [r["id"] for r in rows] == list(DOCS)
    out = P.download_fulltext(rows, workers=1, still_wanted=P.still_in_scope(SID, scope),
                              progress=lambda d, t, f: seen.append((d, t, f)))
    assert asked == list(DOCS[:2])
    assert (out["total"], out["fetched"], out["failed"], out["errors"], out["no_longer_wanted"]) == (4, 2, 0, 0, 2)
    assert seen[-1] == (4, 4, 0)


def test_a_scope_that_cannot_be_read_loses_no_article(review, monkeypatch):
    wanted = P.still_in_scope(SID, "relevant")

    class _Down:
        def connect(self):
            raise RuntimeError("down")
    monkeypatch.setattr(P, "engine", _Down())
    assert wanted(DOCS[0]) is True


# ── The late records ─────────────────────────────────────────────────────────
def _late(conn, **row):
    with conn.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = NULL WHERE scenario_id = %s AND document_id = %s",
                    (SID, DOCS[0]))
        for k, v in row.items():
            cur.execute(f"UPDATE user_scenarios SET {k} = %s WHERE id = %s", (v, SID))


def test_a_record_that_lost_its_score_is_scored_by_the_worker(review, monkeypatch):
    started = []
    monkeypatch.setattr(RV, "_maybe_autorerank", lambda sid: started.append(sid) or True)
    assert SID not in RV.score_late_records(force=True)
    _late(review)
    assert SID in RV.score_late_records(force=True) and SID in started
    # Not twice in a row, unless forced.
    assert RV.score_late_records() == []


def test_a_running_pipeline_and_a_review_never_ranked_are_left_alone(review, monkeypatch):
    monkeypatch.setattr(RV, "_maybe_autorerank", lambda sid: True)
    monkeypatch.setattr(RV, "_LATE_SCORE_REVIEWS", 1000)
    _late(review, pipeline_status="running")
    assert SID not in RV.score_late_records(force=True)
    _late(review, pipeline_status="done")
    assert SID in RV.score_late_records(force=True)
    with review.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = NULL WHERE scenario_id = %s", (SID,))
    assert SID not in RV.score_late_records(force=True)


# ── The report ───────────────────────────────────────────────────────────────
def _write_report(conn, docs=DOCS, lang="en", **more):
    import json
    from api.digest import map_state
    brief = {"executive_summary": "What the reviewer read.", "key_findings": ["One"], "evidence_synthesis": "x",
             "lang": lang, "_threshold": 0.45, "_analysis_fingerprint": "", "_map_state": map_state(SID, 0.45),
             "_corpus_fingerprint": EV._evidence_fingerprint(list(docs), 0.45, lang, EV.BRIEF_CONTEXT_VERSION), **more}
    with conn.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET evidence_brief_llm_json = %s::jsonb, brief_generated_at = NOW() "
                    "WHERE scenario_id = %s", (json.dumps(brief), SID))


def _step(monkeypatch, lang="en"):
    written, steps = [], []
    monkeypatch.setattr(EV, "_build_evidence_brief", lambda sid: {})
    monkeypatch.setattr(EV, "store_evidence_brief", lambda sid, b: True)
    monkeypatch.setattr(EV, "_generate_evidence_brief_llm", lambda sid, lang=None, **k: written.append(lang) or {})
    P._evidence_step(SID, lang, False, "", lambda s, st, **k: steps.append((st, k)))
    return written, steps[-1]


def _report_state():
    return next(o for o in O.scenario_outputs(SID)["outputs"] if o["key"] == "brief_report")


def test_the_pass_keeps_the_report_of_the_same_studies(review, monkeypatch):
    _write_report(review)
    assert _step(monkeypatch) == ([], ("done", {"kept": True}))
    # Read further since: still the reviewer's to rewrite.
    _write_report(review, _map_state={"pico": 99})
    assert _step(monkeypatch)[0] == []
    assert (_report_state()["state"], _report_state()["why"]) == (O.STALE, O.WHY_MAP_MOVED)


def test_the_pass_writes_it_for_other_studies_another_language_or_none(review, monkeypatch):
    assert _step(monkeypatch)[0] == ["en"]
    _write_report(review)
    assert _step(monkeypatch, "fr")[0] == ["fr"]
    _exclude(review, DOCS[0])
    assert _step(monkeypatch)[0] == ["en"]


def test_a_changed_analysis_is_said_and_not_written_over(review, monkeypatch):
    _write_report(review, _analysis_fingerprint="an-older-analysis")
    assert _step(monkeypatch)[0] == []
    assert (_report_state()["state"], _report_state()["why"]) == (O.STALE, O.WHY_ANALYSIS_MOVED)
    assert EV.get_llm_evidence_brief(SID, lang="en")["stale"] is True


def test_a_corpus_date_alone_does_not_make_the_report_old(review):
    _write_report(review)
    with review.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET corpus_moved_at = NOW() + interval '1 hour', "
                    "similarity_threshold_set_at = NOW() + interval '1 hour' WHERE scenario_id = %s", (SID,))
    assert _report_state()["state"] == O.READY
    _exclude(review, DOCS[0])
    assert (_report_state()["state"], _report_state()["why"]) == (O.STALE, O.WHY_CORPUS_MOVED)
