"""The living review: every record of its window, through the library's own ingest, linked
to the scenario it reviews, and run detached with a status anyone can read.

What it did before (audit items 67, 68, 86 to 90 and 96):
  - each query kept the 200 newest records of its window, with no paging and no total;
  - titles and abstracts stopped at their first inline tag (`findtext`, `.text`), and the
    year came from PubDate/Year alone;
  - rows were written as 'gesica' or 'user' and linked to no scenario, so enrichment and
    extraction skipped them, and a later search ingested the same paper a second time;
  - `?days=` was overridden by each preset's own window, and the API killed a run after
    600 seconds without a report.

The ten presets of the built-in catalogue, and the preprint search only they used, were removed
on 7 November 2026: the watch reads the scenarios that have a query and an owner's address, or
the one scenario asked for. `--all-scenarios` stays accepted as the old name of
`--user-scenarios`.

HTTP is stubbed everywhere: nothing here leaves the machine.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from sqlalchemy import text

import main
import living_review_scheduler as L
from api import living_review as LR
from api import sources as S


# ── fakes ────────────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, payload=None, content: bytes = b"", status: int = 200):
        self._payload, self.content, self.status_code = payload, content, status
        self.text = content.decode("utf-8") if content else ""

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _article_xml(pmid: str, *, year_xml: str = "<Year>2026</Year>", doi: str | None = None) -> str:
    doi_xml = f'<ArticleId IdType="doi">{doi}</ArticleId>' if doi else ""
    return f"""<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article>
      <Journal><JournalIssue><PubDate>{year_xml}</PubDate></JournalIssue>
        <Title>Prehospital Emergency Care</Title></Journal>
      <ArticleTitle>Effect of <i>H5N1</i> on CO<sub>2</sub> in record {pmid}</ArticleTitle>
      <Abstract><AbstractText Label="BACKGROUND">Ambulance <b>calls</b> rose by 12<sup>%</sup>.</AbstractText>
        <AbstractText>A second <i>part</i>.</AbstractText></Abstract>
      <AuthorList><Author><LastName>Doe</LastName><ForeName>Jane</ForeName></Author>
        <Author><CollectiveName>The <i>EMS</i> Group</CollectiveName></Author></AuthorList>
    </Article></MedlineCitation>
    <PubmedData><ArticleIdList><ArticleId IdType="pubmed">{pmid}</ArticleId>{doi_xml}</ArticleIdList>
      <ReferenceList><Reference><ArticleIdList><ArticleId IdType="doi">10.9999/a-reference</ArticleId>
      </ArticleIdList></Reference></ReferenceList></PubmedData></PubmedArticle>"""


class _FakePubMed:
    """eutils answered from memory: esearch pages through `pmids`, efetch returns XML."""

    def __init__(self, pmids):
        self.pmids = list(pmids)
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, endpoint, params, timeout=30):
        self.calls.append((endpoint, dict(params)))
        if endpoint == "esearch.fcgi":
            s, n = int(params["retstart"]), int(params["retmax"])
            return _Resp({"esearchresult": {"count": str(len(self.pmids)),
                                            "idlist": self.pmids[s:s + n]}})
        ids = str(params["id"]).split(",")
        body = "<PubmedArticleSet>" + "".join(_article_xml(i) for i in ids) + "</PubmedArticleSet>"
        return _Resp(content=body.encode("utf-8"))

    def retstarts(self):
        return [int(p["retstart"]) for e, p in self.calls if e == "esearch.fcgi"]


def _empty_search(*_a, **_k):
    return {"query": "q", "ids": [], "records": [], "total": 0, "fetched": 0,
            "truncated": False, "error": None}


# ── 1. every record of the window, and the total ─────────────────────────────

def test_pubmed_pages_through_every_hit_of_the_window(monkeypatch):
    fake = _FakePubMed([str(30_000_000 + i) for i in range(1234)])
    monkeypatch.setattr(L, "_eutils", fake)
    s = L.search_pubmed("(stroke) AND (2020:3000[dp])", days=30, max_results=5000)
    assert s["total"] == 1234 and s["fetched"] == 1234 and len(set(s["ids"])) == 1234
    assert s["truncated"] is False and s["error"] is None
    assert fake.retstarts() == [0, 500, 1000]
    assert all("[EDAT]" in p["term"] for e, p in fake.calls)


def test_the_guard_stops_the_paging_and_says_so(monkeypatch):
    fake = _FakePubMed([str(31_000_000 + i) for i in range(1234)])
    monkeypatch.setattr(L, "_eutils", fake)
    s = L.search_pubmed("stroke", days=30, max_results=1000)
    assert s["fetched"] == 1000 and s["total"] == 1234 and s["truncated"] is True
    assert fake.retstarts() == [0, 500]


def test_the_guard_is_generous_and_still_configurable(monkeypatch):
    # The constant is the reader's value at import (no LIVING_REVIEW_MAX_RESULTS in the tests).
    monkeypatch.delenv("LIVING_REVIEW_MAX_RESULTS", raising=False)
    assert L.MAX_RESULTS_PER_QUERY == L.max_results_from_env() == 5000
    monkeypatch.setenv("LIVING_REVIEW_MAX_RESULTS", "750")
    assert L.max_results_from_env() == 750
    monkeypatch.setenv("LIVING_REVIEW_MAX_RESULTS", "not a number")
    assert L.max_results_from_env() == 5000


def test_a_failed_page_is_reported_not_swallowed(monkeypatch):
    def boom(endpoint, params, timeout=30):
        raise RuntimeError("HTTP 500")
    monkeypatch.setattr(L, "_eutils", boom)
    s = L.search_pubmed("stroke", days=30)
    assert s["ids"] == [] and s["truncated"] is True and "500" in s["error"]


# ── 2. the whole title and abstract, and the year of a MedlineDate ───────────

def test_titles_and_abstracts_are_read_whole():
    xml = "<PubmedArticleSet>" + _article_xml("123", doi="10.1/abc") + "</PubmedArticleSet>"
    [rec] = L.parse_pubmed_articles(xml.encode("utf-8"))
    assert rec["title"] == "Effect of H5N1 on CO2 in record 123"
    assert rec["abstract"] == "Ambulance calls rose by 12%. A second part."
    assert rec["external_id"] == "pmid:123" and rec["year"] == 2026
    # The article's DOI, not the DOI of one of its references.
    assert rec["doi"] == "10.1/abc"
    assert rec["authors"] == "Doe Jane; The EMS Group"
    [no_doi] = L.parse_pubmed_articles(
        ("<PubmedArticleSet>" + _article_xml("124") + "</PubmedArticleSet>").encode("utf-8"))
    assert no_doi["doi"] is None


@pytest.mark.parametrize("year_xml,expected", [
    ("<MedlineDate>1998 Dec-1999 Jan</MedlineDate>", 1998),
    ("<MedlineDate>2026 Spring</MedlineDate>", 2026),
    ("<Year>2025</Year><Month>Oct</Month>", 2025),
    ("<Season>Spring</Season>", None),
])
def test_the_year_comes_from_medline_dates_too(year_xml, expected):
    xml = "<PubmedArticleSet>" + _article_xml("9", year_xml=year_xml) + "</PubmedArticleSet>"
    [rec] = L.parse_pubmed_articles(xml)
    assert rec["year"] == expected


# ── 3. the library's own ingest, and a link to the scenario ──────────────────

SID = "usr-lrtest000001"
ROW = {"id": SID, "name": "Living review test", "query": '("stroke") AND (2020:3000[dp])', "filters": {}}


def _review(monkeypatch, row=None, **kw) -> dict:
    """The living review of one scenario, its row given (no database), as `--scenario` runs it."""
    row = dict(row or ROW)
    monkeypatch.setattr(L, "_user_scenario_rows", lambda only=None: [row] if only in (None, row["id"]) else [])
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    [out] = L.run_user_scenarios(only=row["id"], **kw)
    return out


def _pubmed_record(pmid: str) -> dict:
    return {"pmid": pmid, "external_id": f"pmid:{pmid}", "title": f"Stroke triage record {pmid}",
            "abstract": "An abstract long enough to be kept by the ingest.", "year": 2026,
            "doi": f"10.5555/lr.{pmid}", "authors": "Doe Jane", "journal": "J",
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"}


def test_records_go_through_the_library_ingest_and_are_linked(monkeypatch):
    ingested, links, changed = [], [], []

    def fake_ingest(**kw):
        ingested.append(kw)
        return (900 + len(ingested), True)

    monkeypatch.setattr(S, "_ingest_doc_direct", fake_ingest)
    monkeypatch.setattr(L, "search_pubmed", lambda q, days, max_results=0: {
        "ids": ["1", "2"], "total": 2, "fetched": 2, "truncated": False, "error": None})
    monkeypatch.setattr(L, "_known_pmids", lambda ids: {"2": 77})       # already held
    monkeypatch.setattr(L, "fetch_pubmed_records", lambda ids: ([_pubmed_record(i) for i in ids], None))
    monkeypatch.setattr(L, "_link_documents", lambda sid, ids: links.append((sid, sorted(ids))) or len(ids))
    monkeypatch.setattr(L, "_corpus_changed", lambda sid: changed.append(sid))

    out = _review(monkeypatch)

    [pm] = ingested
    assert pm["project_context"] == "literev"
    assert (pm["source"], pm["source_type"], pm["external_id"]) == ("pubmed", "article", "pmid:1")
    # The held record is linked without being downloaded again.
    assert links == [(SID, [77, 901])]
    assert changed == [SID]
    assert out["new_documents"] == 1 and out["already_in_library"] == 1
    assert out["linked_to_scenario"] == 2 and out["linked_scenario_id"] == SID
    assert [s["source"] for s in out["searches"]] == ["pubmed"], "no preprint search: it was the presets'"
    assert "scenario_missing" not in out


def test_a_record_two_queries_return_is_handled_once(monkeypatch):
    """Downloaded once, counted once: the second query would have found it "already in
    the library", since the first had just put it there."""
    hits = {"(stroke)": ["1", "2"], "(thrombolysis)": ["2", "3"]}
    fetched, ingested = [], []
    monkeypatch.setattr(L, "search_pubmed", lambda q, days, max_results=0: {
        "ids": hits[q], "total": 2, "fetched": 2, "truncated": False, "error": None})
    monkeypatch.setattr(L, "_known_pmids", lambda ids: {})
    monkeypatch.setattr(L, "fetch_pubmed_records",
                        lambda ids: fetched.extend(ids) or ([_pubmed_record(i) for i in ids], None))
    monkeypatch.setattr(S, "_ingest_doc_direct",
                        lambda **kw: ingested.append(kw["external_id"]) or (len(ingested), True))
    monkeypatch.setattr(L, "_link_documents", lambda sid, ids: len(ids))
    monkeypatch.setattr(L, "_corpus_changed", lambda sid: None)
    out = L._review(SID, label="Two queries", queries=["(stroke)", "(thrombolysis)"], window=30,
                    target={"id": SID, "filters": {}}, dry_run=False)
    assert fetched == ["1", "2", "3"]
    assert ingested == ["pmid:1", "pmid:2", "pmid:3"]
    assert out["new_documents"] == 3 and out["already_in_library"] == 0


def test_a_dry_run_of_the_watch_reads_every_watched_scenario(monkeypatch, tmp_path):
    """`run_once(user_scenarios=True)` reads each scenario the watch covers, and the report
    no longer carries the presets' `presets_without_scenario`."""
    rows = [dict(ROW), {**ROW, "id": "usr-lrtest000002", "name": "Second"}]
    monkeypatch.setenv("LIVING_REVIEW_REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(L, "_db_ready", lambda: None)
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(L, "_user_scenario_rows",
                        lambda only=None: [r for r in rows if only in (None, r["id"])])
    monkeypatch.setattr(L, "search_pubmed", lambda q, days, max_results=0: _empty_search())
    monkeypatch.setattr(L, "_known_pmids", lambda ids: {})
    assert L.run_once(user_scenarios=True, dry_run=True) == 0
    report = json.loads((tmp_path / L.REPORT_FILE).read_text())
    assert [r["scenario_id"] for r in report["scenarios"]] == [r["id"] for r in rows]
    assert "presets_without_scenario" not in report
    assert "presets_without_scenario" not in L.read_run_state()


def test_the_presets_are_gone():
    for name in ("SCENARIO_QUERIES", "PRESET_RENAMES", "canonical_preset_id", "run_all_scenarios",
                 "run_living_review_for_scenario", "search_preprints", "_existing_scenario"):
        assert not hasattr(L, name), name


def test_a_scenario_that_leaves_preprints_out_gets_none(monkeypatch):
    seen = []
    monkeypatch.setattr(L, "search_pubmed", lambda q, days, max_results=0: seen.append(q) or _empty_search())
    monkeypatch.setattr(L, "_known_pmids", lambda ids: {})
    out = _review(monkeypatch, {**ROW, "filters": json.dumps({"exclude_preprints": True})})
    assert seen and all(q.endswith("NOT preprint[pt]") for q in seen)
    assert out["preprints_excluded"] is True


def test_a_dry_run_writes_nothing(monkeypatch):
    def no_write(**kw):
        raise AssertionError("a dry run must not ingest")

    monkeypatch.setattr(S, "_ingest_doc_direct", no_write)
    monkeypatch.setattr(L, "search_pubmed", lambda q, days, max_results=0: {
        "ids": ["1", "2"], "total": 2, "fetched": 2, "truncated": False, "error": None})
    monkeypatch.setattr(L, "_known_pmids", lambda ids: {})
    monkeypatch.setattr(L, "fetch_pubmed_records", lambda ids: ([_pubmed_record(i) for i in ids], None))
    monkeypatch.setattr(L, "_in_library", lambda rec: rec["external_id"] == "pmid:2")
    monkeypatch.setattr(L, "_link_documents", no_write)
    out = _review(monkeypatch, dry_run=True)
    assert out["new_documents"] == 1 and out["already_in_library"] == 1
    assert out["linked_to_scenario"] == 0 and out["dry_run"] is True


# ── 4. the caller's window is the one used ───────────────────────────────────

def test_the_callers_window_is_the_one_used(monkeypatch):
    seen = []
    monkeypatch.setattr(L, "_known_pmids", lambda ids: {})
    monkeypatch.setattr(L, "search_pubmed", lambda q, days, max_results=0: seen.append(days) or _empty_search())
    assert _review(monkeypatch)["window_days"] == L.DEFAULT_LOOKBACK_DAYS == 30
    assert set(seen) == {30}
    seen.clear()
    assert _review(monkeypatch, days=120)["window_days"] == 120
    assert set(seen) == {120}
    assert L._window_days(None) == 30
    assert L._window_days(0) == 1


@pytest.mark.parametrize("argv,days", [(["--user-scenarios"], None),
                                       (["--user-scenarios", "--days", "90"], 90),
                                       # The old name of the crontab's line, kept as an alias.
                                       (["--all-scenarios"], None),
                                       (["--all-scenarios", "--days", "90"], 90)])
def test_the_command_line_passes_days_only_when_given(monkeypatch, argv, days):
    got = {}
    monkeypatch.setattr(sys, "argv", ["living_review_scheduler.py", *argv])
    monkeypatch.setattr(L, "run_once", lambda **kw: got.update(kw) or 0)
    assert L.main() == 0
    assert got["days"] == days and got["user_scenarios"] is True
    assert "all_scenarios" not in got and got["triggered_by"] == "cron"


def test_a_user_scenario_runs_alone_through_scenario(monkeypatch, tmp_path):
    monkeypatch.setenv("LIVING_REVIEW_REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(L, "_db_ready", lambda: None)
    got = {}
    monkeypatch.setattr(L, "run_user_scenarios",
                        lambda **kw: got.update(kw) or [{"scenario_id": kw["only"], "new_documents": 0}])
    assert L.run_once(scenario="usr-0123456789ab") == 0
    assert got["only"] == "usr-0123456789ab"


def test_an_unknown_scenario_is_an_error_in_the_report(monkeypatch, tmp_path):
    monkeypatch.setenv("LIVING_REVIEW_REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(L, "_db_ready", lambda: None)
    monkeypatch.setattr(L, "_user_scenario_rows", lambda only=None: [])
    assert L.run_once(scenario="usr-nowhere00000") == 0
    [r] = json.loads((tmp_path / L.REPORT_FILE).read_text())["scenarios"]
    assert r["scenario_id"] == "usr-nowhere00000" and "usr-nowhere00000" in r["error"]


# ── 5. the run's state, written by the run ───────────────────────────────────

def test_a_database_that_does_not_answer_is_an_error_not_a_silent_success(monkeypatch, tmp_path):
    monkeypatch.setenv("LIVING_REVIEW_REPORT_DIR", str(tmp_path))

    def down():
        raise RuntimeError("connection refused")

    monkeypatch.setattr(L, "_db_ready", down)
    assert L.run_once(user_scenarios=True) == 1
    state = L.read_run_state()
    assert state["state"] == "error" and "connection refused" in state["error"]
    assert state["pid"] == os.getpid() and state["finished_at"]


def test_a_run_writes_running_then_done(monkeypatch, tmp_path):
    monkeypatch.setenv("LIVING_REVIEW_REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(L, "_db_ready", lambda: None)
    during = {}

    def fake_all(**kw):
        during.update(L.read_run_state())
        return [{"scenario_id": SID, "new_documents": 3, "linked_to_scenario": 3, "truncated": True}]

    monkeypatch.setattr(L, "run_user_scenarios", fake_all)
    assert L.run_once(user_scenarios=True, days=14) == 0
    assert during["state"] == "running" and during["days"] == 14 and during["scenario"] == "all"
    state = L.read_run_state()
    assert state["state"] == "done" and state["total_new_documents"] == 3
    assert state["total_linked_to_scenarios"] == 3 and state["truncated_scenarios"] == [SID]
    assert "presets_without_scenario" not in state
    assert json.loads((tmp_path / L.REPORT_FILE).read_text())["total_new_documents"] == 3


# ── 6. the API: detached, honoured `days`, one run at a time, a status ───────

class _FakeProc:
    """A scheduler process that runs until released."""
    launched: list = []

    def __init__(self, cmd, **kw):
        self.cmd, self.kw, self.pid = cmd, kw, 4_000_000 + len(_FakeProc.launched)
        self.returncode = None
        self._done = threading.Event()
        _FakeProc.launched.append(self)

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self._done.wait(10)
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def finish(self, rc=0):
        self.returncode = rc
        self._done.set()


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("LIVING_REVIEW_REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(LR, "_LAUNCHED", {})
    _FakeProc.launched = []
    monkeypatch.setattr(subprocess, "Popen", _FakeProc)

    def no_run(*a, **k):
        raise AssertionError("the run is detached, never waited for with a timeout")

    monkeypatch.setattr(subprocess, "run", no_run)
    yield tmp_path
    for p in _FakeProc.launched:
        p.finish()
    # The watchers write the run's end: let them do it while LIVING_REVIEW_REPORT_DIR
    # still points here, and not into the repository once the test has restored it.
    for t in threading.enumerate():
        if t.name == "living-review-watch":
            t.join(timeout=10)


def test_days_reaches_the_scheduler_only_when_given(api):
    out = LR.living_review_run(scenario_id="all", days=None, dry_run=True, lang="en", _=None)
    assert out["status"] == "started"
    cmd = _FakeProc.launched[-1].cmd
    assert "--days" not in cmd and "--user-scenarios" in cmd and "--dry-run" in cmd
    assert "--all-scenarios" not in cmd
    assert _FakeProc.launched[-1].kw.get("start_new_session") is True
    _FakeProc.launched[-1].finish()
    LR._LAUNCHED.clear()
    LR.living_review_run(scenario_id=SID, days=90, dry_run=False, lang="en", _=None)
    cmd = _FakeProc.launched[-1].cmd
    assert cmd[cmd.index("--days") + 1] == "90"
    assert cmd[cmd.index("--scenario") + 1] == SID


def test_a_second_run_waits_for_the_first(api):
    first = LR.living_review_run(scenario_id="all", days=None, dry_run=False, lang="en", _=None)
    second = LR.living_review_run(scenario_id="all", days=None, dry_run=False, lang="en", _=None)
    assert first["status"] == "started" and second["status"] == "already_running"
    assert len(_FakeProc.launched) == 1
    assert second["run"]["state"] == "starting" and second["run"]["pid"] == first["pid"]


def test_the_status_reports_the_run_in_progress_and_its_end(api):
    out = LR.living_review_run(scenario_id="all", days=None, dry_run=False, lang="en", _=None)
    proc = _FakeProc.launched[-1]
    status = LR.living_review_status(lang="en")
    assert status["run"]["state"] == "starting" and status["status"] == "running"
    # The scheduler writes its own state, then its report and its end.
    L.write_run_state({"state": "running", "pid": proc.pid, "scenario": "all"})
    assert LR.living_review_status(lang="en")["run"]["state"] == "running"
    (api / L.REPORT_FILE).write_text(json.dumps({"total_new_documents": 4, "scenarios": []}))
    L.write_run_state({"state": "done", "pid": proc.pid, "scenario": "all"})
    proc.finish(0)
    status = LR.living_review_status(lang="en")
    assert status["total_new_documents"] == 4 and status["run"]["state"] == "done"
    assert out["pid"] == proc.pid


def test_a_run_whose_process_vanished_reads_interrupted(api):
    """Killed by a restart, the scheduler cannot write its end: "running" would be false."""
    if not hasattr(os, "fork"):
        pytest.skip("no fork on this platform")
    dead = os.fork()
    if dead == 0:                                        # the child: gone at once
        os._exit(0)
    os.waitpid(dead, 0)
    L.write_run_state({"state": "running", "pid": dead, "scenario": "all"})
    assert LR.living_review_status(lang="en")["run"]["state"] == "interrupted"
    # Our own pid is alive, but it is not a scheduler: still interrupted.
    L.write_run_state({"state": "running", "pid": os.getpid(), "scenario": "all"})
    assert LR.living_review_status(lang="en")["run"]["state"] == "interrupted"


def test_the_watcher_records_a_scheduler_that_died_without_a_word(api):
    proc = _FakeProc(["python", "living_review_scheduler.py"])
    proc.finish(3)
    LR._watch_run(proc, {"scenario": "all", "days": None, "dry_run": False, "log": "x.log"})
    state = L.read_run_state()
    assert state["state"] == "error" and state["returncode"] == 3 and state["pid"] == proc.pid
    # A scheduler that wrote its own end keeps it.
    proc2 = _FakeProc(["python", "living_review_scheduler.py"])
    L.write_run_state({"state": "done", "pid": proc2.pid, "total_new_documents": 2})
    proc2.finish(0)
    LR._watch_run(proc2, {"scenario": "all"})
    assert L.read_run_state()["total_new_documents"] == 2


def test_the_trigger_runs_the_user_scenario_it_was_asked_for(api, monkeypatch):
    monkeypatch.setattr(LR, "_get_user_scenario_or_404",
                        lambda sid: {"id": sid, "name": "Mine", "query": "stroke"})
    out = LR.trigger_living_review(scenario_id="usr-0123456789ab", dry_run=False, days=None,
                                   lang="en", _=None)
    assert out["status"] == "triggered" and out["run"]["pid"]
    assert out["scenarios"] == [{"scenario_id": "usr-0123456789ab", "title": "Mine", "query": "stroke",
                                 "action": "fetching"}]
    cmd = _FakeProc.launched[-1].cmd
    assert cmd[cmd.index("--scenario") + 1] == "usr-0123456789ab"
    assert "--user-scenarios" not in cmd


def test_the_trigger_without_a_scenario_runs_the_watch(api, monkeypatch):
    """Without a scenario, the trigger lists (dry run) and runs the scenarios the watch reads:
    it listed the built-in catalogue, removed on 7 November 2026, under the old name of the
    route (`/gesica/living-review/trigger`)."""
    rows = [dict(ROW), {**ROW, "id": "usr-lrtest000002", "name": "Second", "query": "measles"}]
    monkeypatch.setattr(L, "_user_scenario_rows", lambda only=None: rows)
    dry = LR.trigger_living_review(scenario_id=None, dry_run=True, days=None, lang="en", _=None)
    assert dry["status"] == "dry_run" and _FakeProc.launched == []
    assert [(r["scenario_id"], r["title"], r["action"]) for r in dry["scenarios"]] == [
        (SID, "Living review test", "would_fetch"), ("usr-lrtest000002", "Second", "would_fetch")]
    out = LR.trigger_living_review(scenario_id=None, dry_run=False, days=None, lang="en", _=None)
    assert out["status"] == "triggered"
    cmd = _FakeProc.launched[-1].cmd
    assert "--user-scenarios" in cmd and "--scenario" not in cmd and "--all-scenarios" not in cmd
    paths = {(m, r.path) for r in main.app.routes for m in getattr(r, "methods", ())}
    assert ("POST", "/living-review/trigger") in paths
    assert ("POST", "/gesica/living-review/trigger") not in paths


def test_the_status_lists_the_scenarios_the_watch_reads(api, monkeypatch):
    monkeypatch.setattr(L, "_user_scenario_rows", lambda only=None: [{"id": "usr-b"}, {"id": "usr-a"}])
    status = LR.living_review_status(lang="en")
    assert status["status"] == "no_run_yet"
    assert status["scenarios_available"] == ["usr-a", "usr-b"]
    assert status["command"].endswith("--user-scenarios")

    def down(only=None):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(L, "_user_scenario_rows", down)
    assert LR.living_review_status(lang="en")["scenarios_available"] == []


# ── 7. against the database: the link and its date ───────────────────────────

def _db_or_skip():
    try:
        with main.engine.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as e:                               # noqa: BLE001
        pytest.skip(f"no reachable Postgres ({type(e).__name__})")


@pytest.fixture
def scenario_row(monkeypatch):
    _db_or_skip()
    monkeypatch.setattr(L.time, "sleep", lambda s: None)

    def _clean():
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM article_scenarios WHERE scenario_id = :s"), {"s": SID})
            c.execute(text("DELETE FROM scenario_settings WHERE scenario_id = :s"), {"s": SID})
            c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": SID})

    _clean()
    with main.engine.begin() as c:
        c.execute(text("INSERT INTO user_scenarios (id, name, query) VALUES (:s, 'LR test', 'stroke')"),
                  {"s": SID})
        c.execute(text("INSERT INTO scenario_settings (scenario_id, clustering_json) "
                       "VALUES (:s, CAST('{}' AS jsonb))"), {"s": SID})
    yield SID
    _clean()


def _run(sid: str) -> dict:
    """`--scenario <sid>`: the scenario's row read from the database."""
    [out] = L.run_user_scenarios(only=sid)
    return out


def test_the_links_are_written_with_their_date_and_only_once(monkeypatch, scenario_row):
    ids = iter(range(990_001, 990_100))
    monkeypatch.setattr(S, "_ingest_doc_direct", lambda **kw: (next(ids), True))
    monkeypatch.setattr(L, "search_pubmed", lambda q, days, max_results=0: {
        "ids": ["1"], "total": 1, "fetched": 1, "truncated": False, "error": None})
    monkeypatch.setattr(L, "_known_pmids", lambda ids_: {})
    monkeypatch.setattr(L, "fetch_pubmed_records", lambda p: ([_pubmed_record(i) for i in p], None))

    out = _run(scenario_row)
    assert out["linked_to_scenario"] == 1
    with main.engine.connect() as c:
        rows = c.execute(text("SELECT document_id, similarity_score, assigned_at FROM article_scenarios "
                              "WHERE scenario_id = :s"), {"s": scenario_row}).all()
        cache, moved = c.execute(text("SELECT clustering_json, corpus_moved_at FROM "
                                      "scenario_settings WHERE scenario_id = :s"),
                                 {"s": scenario_row}).first()
    assert [(r[0], r[1]) for r in rows] == [(990_001, None)]
    assert rows[0][2] is not None, "the link carries the date it was made"
    # The watch brought in a paper, linked without a score: it is outside the relevant
    # subset, so nothing computed on that subset is any older for it. The clustering is
    # not destroyed (its summaries cost a model call each) and the corpus is not dated:
    # every cycle that brought a paper read every paid view "stale" (audit A3-18). The
    # scoring that follows dates the corpus if the paper enters (`_mark_scored`).
    assert cache is not None, "a paid view was destroyed by a watch run"
    assert moved is None, "an arrival outside the gate dated the views computed on the subset"

    # The same paper again: the ingest finds it, the link exists, nothing changes.
    monkeypatch.setattr(S, "_ingest_doc_direct", lambda **kw: (990_001, False))
    again = _run(scenario_row)
    assert again["linked_to_scenario"] == 0 and again["already_in_library"] == 1


def test_a_real_run_writes_one_literev_row_and_links_it(monkeypatch, scenario_row, engine):
    pmid = str(int(time.time() * 1000))[-9:]
    monkeypatch.setattr(L, "_eutils", _FakePubMed([pmid]))
    try:
        first = _run(scenario_row)
        second = _run(scenario_row)
        with main.engine.connect() as c:
            rows = c.execute(text("SELECT id, project_context, title FROM literature_document "
                                  "WHERE external_id = :e"), {"e": f"pmid:{pmid}"}).all()
            linked = c.execute(text("SELECT COUNT(*) FROM article_scenarios a JOIN literature_document d "
                                    "ON d.id = a.document_id WHERE a.scenario_id = :s AND d.external_id = :e"),
                               {"s": scenario_row, "e": f"pmid:{pmid}"}).scalar()
        assert len(rows) == 1 and rows[0][1] == "literev"
        assert rows[0][2] == f"Effect of H5N1 on CO2 in record {pmid}"
        assert first["new_documents"] == 1 and first["linked_to_scenario"] == 1
        # Known by its PMID: linked already, not downloaded again, not a second row.
        assert second["new_documents"] == 0 and second["already_in_library"] == 1
        assert second["linked_to_scenario"] == 0 and linked == 1
    finally:
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM document_chunk WHERE document_id IN (SELECT id FROM "
                           "literature_document WHERE external_id = :e)"), {"e": f"pmid:{pmid}"})
            c.execute(text("DELETE FROM literature_document WHERE external_id = :e"), {"e": f"pmid:{pmid}"})
