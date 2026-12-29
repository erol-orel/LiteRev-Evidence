"""A retracted, questioned or corrected article is shown as such (api/notices.py).

- Crossref's list is copied and compared by DOI, whatever its case; PubMed's own mark counts for
  an article without a DOI.
- The most serious notice is the one shown, on the lists, the queues, the export, the pooled
  studies and the references.
- Nothing is excluded: the review lists what it keeps, and "retracted" is a reason to give.
- A copy cut short drops nothing; a whole one drops what Crossref no longer lists.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from api import core as C
from api import evidence as EV
from api import exports as EX
from api import fulltext_stage as F
from api import notices as N
from api import report as R
from api import scheduled_jobs as SJ
from conftest import app_client as _client

SID = "usr-notices"
RET, PUB, COR, OUT, NONE = DOCS = tuple(range(9_460_001, 9_460_006))
DOI = "10.99999/Notice.{}"


def _item(notice, doi, kind, day=(2021, 12, 15), source="publisher"):
    return {"DOI": notice, "update-to": [{"DOI": doi, "type": kind, "label": kind, "source": source,
                                          "updated": {"date-parts": [list(day)]}}]}


def _pages(*pages, total=None):
    """A Crossref that answers `pages` to each walk, one after the other."""
    asked = []

    def fetch(params):
        asked.append(params)
        serious = "update-type:retraction" in params["filter"]
        mine = [p for p in pages if (p and p[0]["update-to"][0]["type"] in ("retraction", "expression_of_concern")) == serious]
        at = 0 if params["cursor"] == "*" else int(params["cursor"])
        return {"items": mine[at] if at < len(mine) else [], "next-cursor": str(at + 1),
                "total-results": total if total is not None else sum(len(p) for p in mine)}
    fetch.asked = asked
    return fetch


SERIOUS = [_item("10.99999/ret", DOI.format(1).upper(), "retraction"),
           _item("10.99999/ret4", DOI.format(4), "retraction"),
           _item("10.99999/con", DOI.format(1), "expression_of_concern", (2020, 3, 1))]
LIGHT = [_item("10.99999/err", DOI.format(3), "erratum", (2019, 5))]


@pytest.fixture()
def review(db_conn, monkeypatch):
    monkeypatch.setenv("ACCESS_GATE", "0")
    monkeypatch.setattr(C, "WRITE_API_KEY", "test-write-key")
    N._ensure_article_notice()

    def purge(cur):
        for table in ("fulltext_screening", "article_scenarios", "scenario_settings"):
            cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM article_notice")
        cur.execute("DELETE FROM scheduled_job_run WHERE job = %s", (N.JOB,))

    with db_conn.cursor() as cur:
        purge(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) VALUES (%s, 'n', 'q', 'boolean', '{}')", (SID,))
        for i, doc in enumerate(DOCS, 1):
            cur.execute("""INSERT INTO literature_document (id, title, abstract, source, doi, publication_type)
                           VALUES (%s, %s, %s, 'pubmed', %s, %s)""",
                        (doc, f"Trial number {i}", "An abstract long enough to be read. " * 4,
                         None if doc == PUB else DOI.format(i),
                         "Journal Article; Retracted Publication" if doc == PUB else "Journal Article"))
            cur.execute("""INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status)
                           VALUES (%s, %s, 0.9, %s)""", (SID, doc, "excluded" if doc == OUT else "included"))
    db_conn.commit()
    yield db_conn
    db_conn.rollback()
    with db_conn.cursor() as cur:
        purge(cur)
    db_conn.commit()


def _get(client, path, **params):
    r = client.get(f"/user-scenarios/{SID}{path}", params=params, headers={"X-API-Key": "test-write-key"})
    assert r.status_code == 200, r.text
    return r


def _run(fetch, triggered_by="manual"):
    return SJ.run_recorded(N.JOB, SJ.SERVER_WIDE, lambda: N.refresh_notices(fetch), triggered_by=triggered_by,
                           outcome=N.notices_outcome)


def test_the_notices_of_a_page_are_read_as_crossref_writes_them():
    rows = N.parse_notices([
        *SERIOUS, *LIGHT,
        # Two sources of one retraction, a later one of the same kind, and what is not a notice.
        _item("https://doi.org/10.99999/ret-b", DOI.format(4), "Retraction", (2022, 1, 2), "retraction-watch"),
        _item("10.99999/v2", DOI.format(5), "new_version"),
        _item("10.99999/x", "not a doi", "retraction"),
        {"DOI": "10.99999/y"},
        {"DOI": "10.99999/z", "update-to": [{"DOI": DOI.format(9), "type": "withdrawal", "updated": {"date-parts": [[None]]}}]},
    ])
    by = {(r["doi"], r["kind"]): r for r in rows}
    d = DOI.lower()
    assert set(by) == {(d.format(1), "retracted"), (d.format(1), "concern"), (d.format(3), "corrected"),
                       (d.format(4), "retracted"), (d.format(9), "retracted")}
    assert by[(d.format(4), "retracted")] == {"doi": d.format(4), "kind": "retracted",
                                             "notice": "10.99999/ret-b", "on": date(2022, 1, 2)}
    assert by[(d.format(3), "corrected")]["on"] == date(2019, 5, 1)
    assert by[(d.format(9), "retracted")]["on"] is None


def test_the_review_lists_what_it_keeps_and_excludes_nothing(review):
    client = _client()
    before = _get(client, "/notices").json()
    assert before["checked_at"] is None and [a["id"] for a in before["articles"]] == [PUB]
    assert _run(_pages(SERIOUS, LIGHT))[0] == "ran"
    got = _get(client, "/notices").json()
    assert [(a["id"], a["notice"]["kind"]) for a in got["articles"]] == [
        (RET, "retracted"), (PUB, "retracted"), (COR, "corrected")], "the excluded one is not kept"
    assert got["articles"][0]["notice"] == {"kind": "retracted", "doi": "10.99999/ret", "date": "2021-12-15"}
    assert got["counts"] == {"retracted": 2, "concern": 0, "corrected": 1} and got["checked_at"]
    with review.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = %s AND screening_status = 'included'", (SID,))
        assert cur.fetchone()[0] == 4


def test_every_list_carries_the_mark(review):
    client = _client()
    _run(_pages(SERIOUS, LIGHT))
    corpus = {a["id"]: a["notice"] for a in _get(client, "/corpus").json()["articles"]}
    assert corpus[RET]["kind"] == corpus[OUT]["kind"] == "retracted" and corpus[NONE] is None
    queue = {a["id"]: a["notice"] for a in _get(client, "/double-blind/fulltext/queue").json()["articles"]}
    assert queue[RET]["kind"] == "retracted" and queue[NONE] is None
    sheet = _get(client, "/relevant/export", format="csv").text
    assert "retracted 2021-12-15" in sheet and "corrected 2019-05-01" in sheet
    assert "notice" in EX.EXPORT_COLUMNS
    cited = R._cited_articles(SID, [RET, NONE], 0.45)
    assert R.format_reference(1, cited[RET], "en").endswith("[RETRACTED ARTICLE]")
    assert R.format_reference(1, cited[RET], "fr").endswith("[ARTICLE RÉTRACTÉ]")
    assert R.format_reference(1, cited[NONE], "en").endswith("]") and "RETRACT" not in R.format_reference(1, cited[NONE], "en")
    brief = EV.with_resolved_references({"summary": f"x [{RET}]", "claims": [{"text": "x", "article_ids": [RET]}]}, SID)
    assert [r["notice"]["kind"] for r in brief["references"]] == ["retracted"]


def test_retracted_is_a_reason_of_the_full_text(review):
    client = _client()
    r = client.post(f"/user-scenarios/{SID}/double-blind/fulltext/decision", headers={"X-API-Key": "test-write-key"},
                    json={"article_id": RET, "status": "excluded", "reason": "retracted"})
    assert r.status_code == 200, r.text
    assert "retracted" in F.FULLTEXT_REASONS


def test_a_copy_reads_what_is_new_then_the_whole_list_once_a_month(review):
    first = _pages(SERIOUS, LIGHT)
    _, out = _run(first)
    assert out["whole"] and out["complete"] and out["held"] == 4
    assert not any("from-index-date" in p["filter"] for p in first.asked)
    second = _pages([_item("10.99999/late", DOI.format(5), "retraction")])
    _, out = _run(second)
    assert not out["whole"] and out["dropped"] == 0 and out["held"] == 5
    assert all("from-index-date:" in p["filter"] for p in second.asked)
    # An empty day is a day read.
    assert _run(_pages())[1]["complete"]
    with review.cursor() as cur:
        cur.execute("UPDATE scheduled_job_run SET started_at = started_at - INTERVAL '40 days' WHERE job = %s", (N.JOB,))
    review.commit()
    # The whole list again, cut short: nothing is dropped, and the next run reads it again.
    _, out = _run(_pages(SERIOUS[:1], total=100))
    assert out["whole"] and not out["complete"] and out["dropped"] == 0 and out["held"] == 5
    with review.cursor() as cur:
        cur.execute("SELECT state, error FROM scheduled_job_run WHERE job = %s ORDER BY id DESC LIMIT 1", (N.JOB,))
        state, error = cur.fetchone()
    review.commit()
    assert state == "partial" and "announced" in error
    _, out = _run(_pages(SERIOUS[:1], LIGHT))
    assert out["whole"] and out["complete"] and out["dropped"] == 3 and out["held"] == 2


def test_a_page_that_fails_is_asked_again(monkeypatch):
    import requests
    monkeypatch.setenv("CROSSREF_MAILTO", "")
    answers = [503, 429, 429, 200, 200]
    asked = []

    class Answer:
        def __init__(self, code):
            self.status_code = code
            # The second 429 says how long to wait.
            self.headers = {"retry-after": "120"} if len(answers) == 2 else {}

        def raise_for_status(self):
            assert self.status_code == 200

        def json(self):
            return json.loads('{"message": {"items": []}}')

    waits = []
    monkeypatch.setattr(requests, "get", lambda *a, **k: asked.append(k["params"]) or Answer(answers.pop(0)))
    monkeypatch.setattr(N.time, "sleep", waits.append)
    assert N._crossref_page({}) == {"items": []} and waits == [10, 20, 120, N.PAGE_PAUSE_S]
    # Set empty, no address is given; by default, the contact address of LiteRev.
    assert not any("mailto" in p for p in asked)
    monkeypatch.delenv("CROSSREF_MAILTO")
    N._crossref_page({})
    assert asked[-1] == {"mailto": "info@literev.com"}


def test_the_job_runs_at_its_first_look(review):
    # Its table is empty until it runs: it does not wait for the next night, as the others do.
    assert SJ.JOB_NOTICES == N.JOB and SJ.JOB_NOTICES in SJ.JOBS and SJ.schedule_of(SJ.JOB_NOTICES) == (4, 0)
    from datetime import datetime, timezone
    assert SJ.first_look(SJ.JOB_NOTICES, date(2026, 12, 30), datetime(2026, 12, 30, 20, 0, tzinfo=timezone.utc)) is None
