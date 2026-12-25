"""A living review runs the review's own search, scores what it brings, says it in the
subscriber's language, and keeps its versions (audit reporting_living-4, -5, -6, -15 and
interface_journey-13).

- The nightly watch sent PubMed the raw `query`: a review written as a question, with an AND
  facet and years 2010 to 2023, was watched on its sentence alone, with no year bound. It
  now sends the review's PubMed strategy, its facets folded and its years
  (`living_pubmed_query`), PubMed alone, and the run records the query it sent.
- The links it made waited for a score until someone opened the corpus page, and the morning
  digest read "0 of 12 clear the relevance threshold". The watch scores them at once
  (`_score_links`), and the digest says apart those still unscored.
- The digest was English only: it is written in the subscriber's language, else the review's.
- A frozen version of the review keeps the PRISMA answer, the ids, the brief and the
  threshold, the owner's to freeze.
- The watch's refusal named a missing "owner" when the review lacks an e-mail address; since
  lot 8b it names the owner's switch and the address, the two ways in.
"""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

pytest.importorskip("pandas")   # main is import-only (env from conftest)

import main
import living_review_scheduler as L
from api import core, relevance, review_versions, scheduled_jobs

STRATEGY = {"general": "(stroke) AND (thrombolysis)", "pubmed": "stroke[tiab] AND thrombolysis[tiab]",
            "input_kind": "boolean"}
ROW = {"id": "usr-lrsearch00001", "name": "Watched", "query": "thrombolysis for stroke in adults",
       "filters": {"year_min": 2010, "year_max": 2023}, "search_strategy": STRATEGY,
       "sub_queries": [{"text": "thrombolysis for stroke in adults"}, {"text": "(adult OR adults)", "op": "and"}],
       "combinator": "union"}


# ── 1. the review's own PubMed strategy ──────────────────────────────────────

def test_the_watch_sends_the_strategy_its_facets_and_its_years():
    query, note = L.living_pubmed_query(ROW)
    assert "stroke[tiab] AND thrombolysis[tiab]" in query, "the review's PubMed variant"
    assert "(adult OR adults)" in query, "its AND facet"
    assert query.endswith("(2010:2023[dp])"), "its years"
    assert "thrombolysis for stroke in adults" not in query, "never the typed question"
    assert note == ""


def test_a_scenario_without_a_strategy_sends_its_query_within_its_years():
    query, _ = L.living_pubmed_query({"id": "usr-x", "query": "(stroke)", "filters": json.dumps({"year_min": 2015})})
    assert query == "((stroke)) AND (2015:3000[dp])"


def test_the_run_sends_it_records_it_and_says_pubmed_only(monkeypatch):
    sent = []
    monkeypatch.setattr(L, "_user_scenario_rows", lambda only=None: [dict(ROW)])
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(L, "_known_pmids", lambda ids: {})
    monkeypatch.setattr(L, "search_pubmed", lambda q, days, max_results=0: sent.append(q) or {
        "ids": [], "total": 0, "fetched": 0, "truncated": False, "error": None})
    [out] = L.run_user_scenarios(only=ROW["id"])
    assert sent == [L.living_pubmed_query(ROW)[0]]
    assert out["sources"] == ["pubmed"]
    rec = scheduled_jobs.review_outcome(out)
    assert rec["detail"]["searches"][0]["query"] == sent[0], "the run keeps the query it sent"


# ── 2. the links it makes are scored at once ─────────────────────────────────

def test_the_links_made_are_scored_and_the_unscored_counted(monkeypatch):
    scored = []
    monkeypatch.setattr(L, "_user_scenario_rows", lambda only=None: [dict(ROW)])
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(L, "search_pubmed", lambda q, days, max_results=0: {
        "ids": ["1"], "total": 1, "fetched": 1, "truncated": False, "error": None})
    monkeypatch.setattr(L, "_known_pmids", lambda ids: {"1": 77})
    monkeypatch.setattr(L, "_link_documents", lambda sid, ids: len(ids))
    monkeypatch.setattr(L, "_corpus_changed", lambda sid: None)
    monkeypatch.setattr(L, "_score_links", lambda sid, ids: scored.append((sid, sorted(ids)))
                        or {"started": True, "unscored": 1})
    [out] = L.run_user_scenarios(only=ROW["id"])
    assert scored == [(ROW["id"], [77])]
    assert out["scoring_started"] is True and out["unscored_links"] == 1
    assert scheduled_jobs.review_outcome(out)["detail"]["unscored_links"] == 1


def test_nothing_linked_nothing_scored(monkeypatch):
    monkeypatch.setattr(L, "_user_scenario_rows", lambda only=None: [dict(ROW)])
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(L, "search_pubmed", lambda q, days, max_results=0: {
        "ids": ["1"], "total": 1, "fetched": 1, "truncated": False, "error": None})
    monkeypatch.setattr(L, "_known_pmids", lambda ids: {"1": 77})
    monkeypatch.setattr(L, "_link_documents", lambda sid, ids: 0)       # already linked
    monkeypatch.setattr(L, "_score_links", lambda sid, ids: pytest.fail("nothing new to score"))
    [out] = L.run_user_scenarios(only=ROW["id"])
    assert out["scoring_started"] is False and out["unscored_links"] == 0


def test_the_scoring_starts_and_is_waited_for(monkeypatch):
    calls, polls = [], iter([True, True, False])
    monkeypatch.setattr(relevance, "_openai_configured", lambda: True)
    monkeypatch.setattr(relevance, "score_new_links", lambda sid: calls.append(sid) or True)
    monkeypatch.setattr(relevance, "_rerank_job_active", lambda sid: next(polls))
    monkeypatch.setattr(L.time, "sleep", lambda s: None)

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *_a, **_k):
            return type("R", (), {"scalar": lambda self: 0})()

    monkeypatch.setattr(main.engine, "connect", lambda: _Conn())
    out = L._score_links("usr-x", {5, 6})
    assert calls == ["usr-x"] and out == {"started": True, "unscored": 0}
    with pytest.raises(StopIteration):
        next(polls)


def test_without_openai_no_scoring_is_started(monkeypatch):
    monkeypatch.setattr(relevance, "_openai_configured", lambda: False)
    monkeypatch.setattr(relevance, "score_new_links", lambda sid: pytest.fail("no key, no pass"))
    monkeypatch.setattr(main.engine, "connect", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    assert L._score_links("usr-x", {5}) == {"started": False, "unscored": 0}


# ── 3. the digest: the unscored apart, in the subscriber's language ─────────

def _articles(n):
    return [{"id": i, "title": f"Article {i}", "year": 2025, "doi": None, "url": None} for i in range(n)]


def test_the_unscored_are_said_apart_not_below_the_threshold():
    _s, _h, body = main._render_alert_digest("s1", _articles(12), 12, n_relevant=2, n_linked=12,
                                             n_unscored=10)
    assert "2 of 2 clear" not in body and "All 2 clear the relevance threshold." in body
    assert "10 are not scored yet" in body
    assert "of 12 clear" not in body


def test_the_digest_is_written_in_french_for_a_french_subscriber():
    subj, html, body = main._render_alert_digest("s1", _articles(3), 3, n_relevant=1, n_linked=3,
                                                 scenario_name="Grippe", lang="fr")
    assert subj == "[LiteRev] 3 nouveaux articles - Grippe"
    assert "1 sur 3 passent le seuil de pertinence." in body
    assert "Ouvrir ce scénario dans LiteRev" in html and 'lang="fr"' in html
    assert "Open this scenario" not in html and "You are receiving" not in body
    # English remains the default.
    subj_en, _h, _b = main._render_alert_digest("s1", _articles(3), 3, scenario_name="Grippe")
    assert subj_en == "[LiteRev] 3 new articles - Grippe"
    assert main.digest_lang("FR-ch") == "fr" and main.digest_lang("de") == "en"


def _seed_scenario(sid: str, lang: str | None = None) -> None:
    with main.engine.begin() as c:
        c.execute(text("INSERT INTO user_scenarios (id, name, query, pipeline_lang) "
                       "VALUES (:s, 'Versions', 'stroke', :l)"), {"s": sid, "l": lang})


def _drop_scenario(sid: str) -> None:
    with main.engine.begin() as c:
        for sql in ("DELETE FROM review_version WHERE scenario_id = :s",
                    "DELETE FROM alert_subscriptions WHERE scenario_id = :s",
                    "DELETE FROM article_scenarios WHERE scenario_id = :s",
                    "DELETE FROM scenario_settings WHERE scenario_id = :s",
                    "DELETE FROM user_scenarios WHERE id = :s"):
            c.execute(text(sql), {"s": sid})


def test_the_digest_reads_the_subscriber_s_language_else_the_review_s(engine, monkeypatch):
    sid = f"usr-lr{uuid.uuid4().hex[:10]}"
    _seed_scenario(sid, "fr")
    try:
        with main.engine.begin() as c:
            main._ensure_alert_subscription(c, "a@example.org", sid, "daily", "en")
            main._ensure_alert_subscription(c, "b@example.org", sid, "daily")
            # A new arrival, linked after the subscriptions, unscored.
            doc = c.execute(text("INSERT INTO literature_document (source, title, abstract, project_context) "
                                 "VALUES ('pubmed', 'A watched paper', :ab, 'literev') "
                                 "RETURNING id"), {"ab": "An abstract long enough to be scored. " * 4}).scalar()
            c.execute(text("UPDATE alert_subscriptions SET last_notified_at = NOW() - INTERVAL '1 hour' "
                           "WHERE scenario_id = :s"), {"s": sid})
            c.execute(text("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score) "
                           "VALUES (:d, :s, NULL)"), {"d": doc, "s": sid})
        out = main._process_alert_digests(sid, dry_run=True, respect_frequency=False)
        by = {r["email"]: r for r in out["results"]}
        assert by["a@example.org"]["lang"] == "en", "the subscriber's language"
        assert by["b@example.org"]["lang"] == "fr", "else the review's"
        assert by["a@example.org"]["new_unscored"] == 1
    finally:
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM article_scenarios WHERE scenario_id = :s"), {"s": sid})
            c.execute(text("DELETE FROM literature_document WHERE title = 'A watched paper'"))
        _drop_scenario(sid)


# ── 4. the versions ──────────────────────────────────────────────────────────

def test_a_version_is_frozen_listed_and_read(engine, monkeypatch):
    sid = f"usr-lr{uuid.uuid4().hex[:10]}"
    _seed_scenario(sid)
    prisma = {"identification": {"total": 3}}
    import api.review as R
    monkeypatch.setattr(R, "get_user_scenario_prisma", lambda scenario_id, threshold=None: prisma)
    try:
        with main.engine.begin() as c:
            docs = [c.execute(text("INSERT INTO literature_document (source, title, abstract, project_context) "
                                   "VALUES ('pubmed', :t, :ab, 'literev') RETURNING id"),
                              {"t": f"Version paper {i} {sid}", "ab": "An abstract long enough to count. " * 4}).scalar() for i in range(3)]
            c.execute(text("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score, "
                           "screening_status) VALUES (:a, :s, 0.99, 'included'), (:b, :s, 0.99, NULL), "
                           "(:c, :s, 0.99, 'excluded')"), {"a": docs[0], "b": docs[1], "c": docs[2], "s": sid})
        v = review_versions.freeze_review_version(sid, review_versions.FreezeIn(label=" v1 "), None)
        assert v["label"] == "v1" and v["created_by"] == core.MASTER_ACTOR
        assert v["n_included"] == 1 and v["n_relevant"] == 2, "the excluded is never relevant"
        listed = review_versions.list_review_versions(sid)["versions"]
        assert [x["id"] for x in listed] == [v["id"]]
        full = review_versions.read_review_version(sid, v["id"])
        assert full["prisma"] == prisma
        assert full["included_ids"] == [docs[0]] and full["relevant_ids"] == sorted(docs[:2])
        assert full["threshold"] is not None
        with pytest.raises(main.HTTPException) as e:
            review_versions.read_review_version(sid, v["id"] + 10_000)
        assert e.value.status_code == 404
    finally:
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM article_scenarios WHERE scenario_id = :s"), {"s": sid})
            c.execute(text("DELETE FROM literature_document WHERE title LIKE :t"), {"t": f"Version paper % {sid}"})
        _drop_scenario(sid)


def test_freezing_is_the_owner_s():
    """Every write of a review that is not in the reviewer's list is the owner's."""
    assert not any(m == "POST" and rx.match("/versions") for m, rx in core._REVIEWER_WRITES)
    assert not any(m == "POST" and rx.match("/versions") for m, rx in core._VIEWER_WRITES)


# ── 5. the watch names what is missing ───────────────────────────────────────

def test_a_review_out_of_the_watch_is_told_how_to_enter_it(monkeypatch):
    """Not "has no owner": the owner's switch, or an e-mail address (lot 8b)."""
    monkeypatch.setattr(scheduled_jobs, "_coverage_row", lambda sid: {
        "query": "q", "has_email": False, "living_watch": False, "last_search_at": None})
    monkeypatch.setattr(scheduled_jobs, "scenario_runs", lambda *a, **k: [])
    out = scheduled_jobs.scenario_living_review_status("usr-x", lang="en")
    assert out["reason"] == "no_owner"
    assert '"Watch this review every day"' in out["reason_text"] and "e-mail address" in out["reason_text"]
    assert "has no owner" not in out["reason_text"]
    fr = scheduled_jobs.scenario_living_review_status("usr-x", lang="fr")["reason_text"]
    assert "« Surveiller cette revue chaque jour »" in fr and "adresse e-mail" in fr
