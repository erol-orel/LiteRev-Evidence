"""The living review sends each watched review its full search once a week, and an owner can
watch a review without an e-mail address (lot 8b, the owner's decisions of December 2026).

- Every night the watch sends PubMed alone (lot 8). Once a week (LIVING_REVIEW_FULL_SEARCH_DAY,
  Sunday by default) a run of the schedule sends each review its FULL federated search instead,
  the job a relaunch of its search runs (`_launch_populate_job`, `watch=True`): all its sources,
  the library's dedupe, the links, their scores. Due when the weekly day has come since the
  review's last full search (a relaunch by hand counts), so a missed Sunday is caught up and a
  review searched by hand is not searched twice. Never during the nightly backup, never while a
  search or a pipeline of the review runs, never with the brake on: then the PubMed pass, and
  the full search the next night.
- Its PRISMA figures say they come from the watch and add no round to the review's sum.
- The owner's switch (`living_watch`, PUT /user-scenarios/{id}/living-watch) puts a review in
  the watch without an address; the scheduler reads `owner_email IS NOT NULL OR living_watch`.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text

pytest.importorskip("pandas")   # main is import-only (env from conftest)

import main
import living_review_scheduler as L
from api import core, scheduled_jobs as SJ
from api import scenarios as S
from api.search import _prisma_with_rounds

SUN = 6
WED = date(2026, 12, 23)            # a Wednesday; its last Sunday is the 20th


# ── 1. when the full search is due ───────────────────────────────────────────

def test_the_weekly_day_on_or_before_a_day():
    assert SJ.last_full_search_day(WED, SUN) == date(2026, 12, 20)
    assert SJ.last_full_search_day(date(2026, 12, 20), SUN) == date(2026, 12, 20), "the day itself"
    assert SJ.last_full_search_day(WED, None) is None


@pytest.mark.parametrize("last, day, due", [
    (None, WED, True),                                          # never searched
    ("2026-12-19T22:00:00+00:00", WED, True),                   # before Sunday: caught up
    ("2026-12-21T10:00:00+00:00", WED, False),                  # searched by hand on Monday
    ("2026-12-20T00:05:00+01:00", date(2026, 12, 20), False),   # Sunday's run is done
    ("2026-12-19T12:00:00+00:00", date(2026, 12, 20), True),    # Sunday, not yet
    ("not a date", WED, True),
    (datetime(2026, 12, 22, tzinfo=timezone.utc), WED, False),
])
def test_a_review_owes_its_full_search_once_the_weekly_day_has_come(last, day, due):
    assert SJ.full_search_due(last, day, SUN) is due


def test_the_first_weekly_search_waits_for_the_sunday_after_its_deploy():
    """The owner's choice: a review never searched, or last searched long before, does not run
    on the first night after the deploy but on the first Sunday of the weekly search."""
    first = SJ.FULL_SEARCH_FROM
    assert first.weekday() == SUN
    for last in (None, "2026-11-01T00:00:00+00:00"):
        assert SJ.full_search_due(last, first - timedelta(days=1), SUN, since=first) is False
        assert SJ.full_search_due(last, first, SUN, since=first) is True
        assert SJ.full_search_due(last, first + timedelta(days=2), SUN, since=first) is True


def test_the_weekly_search_off_is_never_due():
    assert SJ.full_search_due(None, WED, None) is False


@pytest.mark.parametrize("raw, day", [("", SUN), ("SUN", SUN), ("monday", 0), ("Wed", 2),
                                      ("off", None), ("nonsense", SUN)])
def test_the_weekly_day_setting(monkeypatch, raw, day):
    monkeypatch.setenv("LIVING_REVIEW_FULL_SEARCH_DAY", raw)
    assert SJ.full_search_weekday() == day


@pytest.mark.parametrize("hhmm, wait_s", [
    ((1, 44), 0), ((1, 45), 65 * 60), ((2, 0), 50 * 60), ((2, 49), 60), ((2, 50), 0), ((23, 0), 0)])
def test_no_full_search_starts_over_the_nightly_backup(hhmm, wait_s):
    now = datetime(2026, 12, 20, hhmm[0], hhmm[1], tzinfo=timezone.utc)
    assert SJ.backup_window_wait_s(now) == wait_s
    assert SJ.backup_window_wait_s(now.replace(tzinfo=None)) == wait_s, "naive is UTC"


def test_only_a_run_of_the_schedule_sends_the_full_search(monkeypatch):
    monkeypatch.setattr(SJ, "full_search_weekday", lambda: SUN)
    real = SJ.run_day
    monkeypatch.setattr(SJ, "run_day", lambda now=None: WED if now is None else real(now))
    monkeypatch.setattr(SJ, "FULL_SEARCH_FROM", date(2026, 12, 20))
    row = {"id": "usr-x", "last_search_at": "2026-12-01T00:00:00+00:00"}
    assert L.full_search_wanted(row, triggered_by="worker", dry_run=False)
    assert L.full_search_wanted(row, triggered_by="cron", dry_run=False)
    assert not L.full_search_wanted(row, triggered_by="manual", dry_run=False), "by hand: PubMed"
    assert not L.full_search_wanted(row, triggered_by=None, dry_run=False)
    assert not L.full_search_wanted(row, triggered_by="worker", dry_run=True)
    assert not L.full_search_wanted({**row, "last_search_at": "2026-12-21T00:00:00+00:00"},
                                    triggered_by="worker", dry_run=False)


# ── 2. the run: the full search, or the PubMed pass ──────────────────────────

ROW = {"id": "usr-lrweekly0001", "name": "Weekly", "query": "(stroke)", "filters": {}}


def _route(monkeypatch, *, wanted: bool, full: dict | None = None):
    calls = {"full": 0, "pubmed": 0}
    monkeypatch.setattr(L, "_user_scenario_rows", lambda only=None: [dict(ROW)])
    monkeypatch.setattr(L, "_recorded", lambda sid, run, triggered_by: run())
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(L, "full_search_wanted", lambda row, triggered_by, dry_run: wanted)

    def _full(row):
        calls["full"] += 1
        return dict(full or {})

    def _pubmed(sid, **kw):
        calls["pubmed"] += 1
        return {"scenario_id": sid, "mode": "pubmed", "new_documents": 0}
    monkeypatch.setattr(L, "_full_review", _full)
    monkeypatch.setattr(L, "_review", _pubmed)
    return calls


def test_a_due_review_gets_its_full_search_and_no_pubmed_pass(monkeypatch):
    calls = _route(monkeypatch, wanted=True, full={"scenario_id": ROW["id"], "mode": "full"})
    [out] = L.run_user_scenarios(triggered_by="worker")
    assert out["mode"] == "full" and calls == {"full": 1, "pubmed": 0}


def test_between_the_weekly_runs_the_pubmed_pass(monkeypatch):
    calls = _route(monkeypatch, wanted=False)
    [out] = L.run_user_scenarios(triggered_by="worker")
    assert out["mode"] == "pubmed" and calls == {"full": 0, "pubmed": 1}


def test_a_full_search_that_cannot_start_falls_back_to_pubmed_and_says_why(monkeypatch):
    calls = _route(monkeypatch, wanted=True, full={"deferred": "search_or_pipeline_running"})
    [out] = L.run_user_scenarios(triggered_by="worker")
    assert calls == {"full": 1, "pubmed": 1}
    assert out["full_search_deferred"] == "search_or_pipeline_running"
    rec = SJ.review_outcome(out)
    assert rec["detail"]["mode"] == "pubmed"
    assert rec["detail"]["full_search_deferred"] == "search_or_pipeline_running"


def test_the_full_search_waits_for_the_brake(monkeypatch):
    import llm_usage
    monkeypatch.setattr(llm_usage, "calls_allowed", lambda embedding=False: False)
    assert L.full_search_blocker("usr-whatever") == "llm_calls_paused"


def test_the_full_search_waits_for_a_search_running_in_this_process(monkeypatch):
    import llm_usage
    monkeypatch.setattr(llm_usage, "calls_allowed", lambda embedding=False: True)
    monkeypatch.setattr(S, "_scenario_job_active", lambda sid: True)
    assert L.full_search_blocker("usr-whatever") == "search_or_pipeline_running"


def test_a_run_still_searching_is_partial_not_failed():
    rec = SJ.review_outcome({"mode": "full", "still_running": True, "searches": []})
    assert rec["state"] == "partial" and rec["detail"]["still_running"] is True


def test_a_full_search_with_a_source_down_is_partial():
    figures = {"source_outcomes": {"pubmed": "ok", "core": "error", "openalex": "cut_by_budget",
                                   "arxiv": "skipped"},
               "records_by_source": {"pubmed": 40, "openalex": 12},
               "source_error_reasons": {"core": "HTTP 503"}}
    searches = L._searches_of(figures)
    by = {s["source"]: s for s in searches}
    assert by["core"]["error"] == "HTTP 503" and by["pubmed"]["error"] is None
    assert by["openalex"]["truncated"] and by["arxiv"]["error"] is None
    rec = SJ.review_outcome({"mode": "full", "searches": searches})
    assert rec["state"] == "partial" and rec["error"] == "HTTP 503"


# ── 3. the full search itself, on a database ─────────────────────────────────

def _seed(sid: str, *, email: str | None = None, watch: bool = False, query: str = "stroke") -> None:
    with main.engine.begin() as c:
        c.execute(text("INSERT INTO user_scenarios (id, name, query, owner_email, living_watch) "
                       "VALUES (:s, 'Weekly', :q, :e, :w)"), {"s": sid, "q": query, "e": email, "w": watch})


def _drop(*sids: str) -> None:
    with main.engine.begin() as c:
        for sid in sids:
            c.execute(text("DELETE FROM article_scenarios WHERE scenario_id = :s"), {"s": sid})
            c.execute(text("DELETE FROM scheduled_job_run WHERE scenario_id = :s"), {"s": sid})
            c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": sid})


def test_the_watch_reads_a_subscribed_address_or_the_owner_s_switch(engine):
    tag = uuid.uuid4().hex[:8]
    sids = {k: f"usr-wk{k}{tag}" for k in ("email", "switch", "none", "noq")}
    _seed(sids["email"], email="a@example.org")
    _seed(sids["switch"], watch=True)
    _seed(sids["none"])
    _seed(sids["noq"], watch=True, query="")
    try:
        read = {r["id"] for r in L._user_scenario_rows()} & set(sids.values())
        assert read == {sids["email"], sids["switch"]}
    finally:
        _drop(*sids.values())


def test_the_full_search_runs_the_relaunch_job_and_counts_what_it_linked(engine, monkeypatch):
    sid = f"usr-wkfull{uuid.uuid4().hex[:8]}"
    _seed(sid, watch=True)
    with main.engine.begin() as c:
        old = c.execute(text("INSERT INTO literature_document (source, title, abstract, project_context, created_at) "
                             "VALUES ('pubmed', :t, 'x', 'literev', NOW() - INTERVAL '30 days') RETURNING id"),
                        {"t": f"Old {sid}"}).scalar()
        c.execute(text("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score, assigned_at) "
                       "VALUES (:d, :s, 0.9, NOW() - INTERVAL '30 days')"), {"d": old, "s": sid})
    launched = []
    figures = {"method": "populate", "living_watch": True, "source_outcomes": {"pubmed": "ok", "core": "error"},
               "records_by_source": {"pubmed": 2}, "source_error_reasons": {"core": "HTTP 503"}}

    def _launch(scenario_id, query, filters, max_results, **kw):
        launched.append((scenario_id, kw))
        with main.engine.begin() as c:
            new = c.execute(text("INSERT INTO literature_document (source, title, abstract, project_context) "
                                 "VALUES ('openalex', :t, 'x', 'literev') RETURNING id"),
                            {"t": f"New {sid}"}).scalar()
            c.execute(text("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score) "
                           "VALUES (:d, :s, 0.8)"), {"d": new, "s": scenario_id})
        S._user_scenario_populate_jobs[scenario_id] = {"status": "done", "prisma_identification": figures}
        return "started"
    monkeypatch.setattr(S, "_launch_populate_job", _launch)
    monkeypatch.setattr(L, "full_search_blocker", lambda s: None)
    monkeypatch.setattr(SJ, "backup_window_wait_s", lambda now=None: 0.0)
    try:
        out = L._full_review({"id": sid, "name": "Weekly", "query": "stroke", "filters": "{}",
                              "pipeline_lang": "fr"})
        assert launched == [(sid, {"include_live": True, "lang": "fr", "force_live": False,
                                   "auto_pipeline": False, "watch": True})]
        assert out["mode"] == "full" and out["linked_to_scenario"] == 1 and out["new_documents"] == 1
        assert out["new_titles"] == [f"New {sid}"], "the old link is not new"
        assert out["unscored_links"] == 0
        rec = SJ.review_outcome(out)
        assert rec["state"] == "partial" and rec["detail"]["mode"] == "full"
        assert {s["source"] for s in rec["detail"]["searches"]} == {"pubmed", "core"}
    finally:
        S._user_scenario_populate_jobs.pop(sid, None)
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM article_scenarios WHERE scenario_id = :s"), {"s": sid})
            c.execute(text("DELETE FROM literature_document WHERE title IN (:a, :b)"),
                      {"a": f"Old {sid}", "b": f"New {sid}"})
        _drop(sid)


def test_a_review_whose_search_runs_is_not_searched_twice(engine, monkeypatch):
    import llm_usage
    sid = f"usr-wkbusy{uuid.uuid4().hex[:8]}"
    _seed(sid, watch=True)
    monkeypatch.setattr(llm_usage, "calls_allowed", lambda embedding=False: True)
    try:
        assert L.full_search_blocker(sid) is None
        with main.engine.begin() as c:
            c.execute(text("UPDATE user_scenarios SET populate_status = 'running' WHERE id = :s"), {"s": sid})
        assert L.full_search_blocker(sid) == "search_or_pipeline_running", "another process's search"
        with main.engine.begin() as c:
            c.execute(text("UPDATE user_scenarios SET populate_status = 'done', pipeline_status = 'running' "
                           "WHERE id = :s"), {"s": sid})
        assert L.full_search_blocker(sid) == "search_or_pipeline_running", "a pipeline"
    finally:
        _drop(sid)


def test_the_watch_s_search_adds_no_round_to_the_review_s_sum():
    prev = {"rounds": [{"records_by_source": {"pubmed": 100}, "source_query_hash": "h"}]}
    watch = _prisma_with_rounds(prev, {"method": "populate", "living_watch": True,
                                       "records_by_source": {"pubmed": 103}, "source_query_hash": "h"})
    assert watch["rounds_count"] == 1 and watch["records_identified_databases_all"] == 100
    assert watch["records_by_source"] == {"pubmed": 103}, "the card's current figures are the watch's"
    by_hand = _prisma_with_rounds(prev, {"method": "populate", "records_by_source": {"pubmed": 103},
                                         "source_query_hash": "h"})
    assert by_hand["rounds_count"] == 2


# ── 4. the owner's switch ─────────────────────────────────────────────────────

def test_the_tests_leave_the_weekly_search_off():
    import os
    assert os.environ.get("LIVING_REVIEW_FULL_SEARCH_DAY") == "off", "tests/conftest.py: no live federation"
    assert SJ.full_search_weekday() is None


def test_the_switch_puts_the_review_in_the_watch_and_takes_it_out(engine, monkeypatch):
    monkeypatch.setenv("LIVING_REVIEW_FULL_SEARCH_DAY", "sun")
    monkeypatch.setattr(SJ, "FULL_SEARCH_FROM", None)
    sid = f"usr-wksw{uuid.uuid4().hex[:8]}"
    _seed(sid)
    try:
        before = SJ.scenario_living_review_status(sid, lang="en")
        assert before["covered"] is False and before["reason"] == "no_owner" and before["living_watch"] is False
        on = SJ.set_living_watch(sid, SJ.LivingWatchIn(enabled=True), lang="en")
        assert on["covered"] is True and on["living_watch"] is True and on["email_subscribed"] is False
        assert on["full_search_due"] is True, "never searched: the next run is the full search"
        assert sid in {r["id"] for r in L._user_scenario_rows()}
        off = SJ.set_living_watch(sid, SJ.LivingWatchIn(enabled=False), lang="en")
        assert off["covered"] is False and off["living_watch"] is False
        # Off, an address subscribed keeps the review in the watch, and the status says it.
        with main.engine.begin() as c:
            c.execute(text("UPDATE user_scenarios SET owner_email = 'a@example.org' WHERE id = :s"), {"s": sid})
        kept = SJ.scenario_living_review_status(sid, lang="en")
        assert kept["covered"] is True and kept["email_subscribed"] is True and kept["living_watch"] is False
        assert "a@example.org" not in str(kept), "the address is never served"
    finally:
        _drop(sid)


def test_the_switch_of_an_unknown_review_is_404(engine):
    with pytest.raises(main.HTTPException) as e:
        SJ.set_living_watch("usr-nosuchreview", SJ.LivingWatchIn(enabled=True))
    assert e.value.status_code == 404


def test_the_switch_is_the_owner_s(monkeypatch):
    """Not in what a reviewer or a viewer may write: the gate refuses them, the owner passes."""
    assert not any(m == "PUT" and rx.match("/living-watch") for m, rx in core._REVIEWER_WRITES)
    assert not any(m == "PUT" and rx.match("/living-watch") for m, rx in core._VIEWER_WRITES)
    caller = core.Caller(kind="user", user_id="u1")
    for role, refused in ((core.SCENARIO_REVIEWER, 403), (core.SCENARIO_VIEWER, 403), (core.SCENARIO_OWNER, None)):
        monkeypatch.setattr(core, "scenario_role", lambda c, sid, role=role: role)
        got = core.scenario_refusal(caller, "usr-x", "PUT", "/living-watch")
        assert (got[0] if got else None) == refused, role
    monkeypatch.setattr(core, "scenario_role", lambda c, sid: None)
    assert core.scenario_refusal(caller, "usr-x", "PUT", "/living-watch")[0] == 404


def test_the_route_is_served():
    paths = {(m, r.path) for r in main.app.routes for m in getattr(r, "methods", ())}
    assert ("PUT", "/user-scenarios/{scenario_id}/living-watch") in paths
