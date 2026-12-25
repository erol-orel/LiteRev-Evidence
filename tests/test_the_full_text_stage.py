"""The double blind has a full-text stage: who enters it, its votes, conflicts, kappa and PRISMA.

LiteRev had one human stage, the double-blind votes on titles and abstracts, and the PRISMA
payload wrote `eligibility.fulltext_excluded: 0`: an exclusion on reading the full text could
be neither recorded nor reported (api/fulltext_stage.py). Pinned here:

- the entry rule: a record retained at title and abstract (agreement, arbitration or inclusion
  by hand), never a duplicate, never a record excluded or undecided there; the queue item says
  how to read the full text (held by LiteRev, open access, DOI, PMID, PMCID) and never shows
  the other reviewer's vote;
- the votes: once per reviewer, an exclusion names its reason; two votes that agree decide
  (two exclusions keep the first reason of the hierarchy), two that differ are a conflict,
  arbitrated once; an exclusion becomes the review's decision on the link;
- the kappa of the stage, by the first stage's function;
- PRISMA: today's figures until the stage's first vote; then assessed, excluded with reasons,
  included, and the title-and-abstract figures unchanged by the full-text exclusions;
- the decisions export's `stage` column and full-text columns;
- the access rules: another user's key is refused, a call without a key too.
"""
from __future__ import annotations

import hashlib
import io

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient

import main
from api import core as C
from api import fulltext_stage as F

MASTER = "test-write-key"
A_KEY, B_KEY = "lrk_" + "G" * 43, "lrk_" + "H" * 43
A, B = "usk-test-ft-a", "usk-test-ft-b"
SID = "usr-fulltext-0001"
R1, R2 = "R-5101", "R-5102"
HA, HB, HM = {"X-API-Key": A_KEY}, {"X-API-Key": B_KEY}, {"X-API-Key": MASTER}
#: Retained at title and abstract: agreement, arbitration, by hand, agreement; then not retained:
#: excluded by both, one vote only, a duplicate included by hand.
T_AGREE, T_ARBITRATED, T_HAND, T_LATE, T_OUT, T_ONE_VOTE, T_DUP = range(9_510_001, 9_510_008)
DOCS = (T_AGREE, T_ARBITRATED, T_HAND, T_LATE, T_OUT, T_ONE_VOTE, T_DUP)
BASE = f"/user-scenarios/{SID}/double-blind"


def _purge(cur) -> None:
    for table, col in (("fulltext_screening", "scenario_id"), ("scenario_reviewer", "scenario_id"),
                       ("scenario_settings", "scenario_id"), ("article_scenarios", "scenario_id"),
                       ("user_scenarios", "id")):
        cur.execute(f"DELETE FROM {table} WHERE {col} = %s", (SID,))
    cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(DOCS),))
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
    cur.execute("DELETE FROM api_users WHERE id = ANY(%s)", ([A, B],))


@pytest.fixture
def screened(db_conn, monkeypatch):
    """Alice owns the scenario; she is R-5101 and the master key R-5102. The title-and-abstract
    stage is done: four records retained, three not."""
    from conftest import patch_app
    patch_app(monkeypatch, "schedule_retrain", lambda sid: True)
    main._ensure_user_scenarios_table()
    main._ensure_scenario_settings_table()
    main._ensure_reviewer_registry()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    C.forget_access_cache()
    C.user_key_failures.clear()
    with db_conn.cursor() as cur:
        _purge(cur)
        for uid, name, key in ((A, "Alice", A_KEY), (B, "Bob", B_KEY)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix) VALUES (%s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10]))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, owner_user_id) "
                    "VALUES (%s, 'Full text', 'avian influenza', 'boolean', '{}', %s)", (SID, A))
        for k, doc in enumerate(DOCS):
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context, doi,"
                        " pmid, external_id, oa_url, is_duplicate, canonical_id) VALUES (%s, %s,"
                        " 'An abstract long enough to be screened by two reviewers.', 'pubmed', 'literev',"
                        " %s, %s, %s, %s, %s, %s)",
                        (doc, f"Paper {doc}", f"10.5555/ft.{doc}", str(doc),
                         "PMC7654321" if doc == T_AGREE else None,
                         "https://oa.example/paper.pdf" if doc == T_AGREE else None,
                         doc == T_DUP, T_AGREE if doc == T_DUP else None))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, %s)", (SID, doc, 0.9 - k * 0.01))
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                    "VALUES (%s, 1, 'Methods. We enrolled poultry workers.', 'fulltext_section')", (T_AGREE,))
    c = TestClient(main.app)
    for doc, s1, s2 in ((T_AGREE, "included", "included"), (T_ARBITRATED, "included", "excluded"),
                        (T_LATE, "included", "included"), (T_OUT, "excluded", "excluded")):
        _ta_vote(c, doc, s1, R1, HA)
        _ta_vote(c, doc, s2, R2, HM)
    _ta_vote(c, T_ONE_VOTE, "included", R1, HA)
    r = c.post(f"{BASE}/resolve?article_id={T_ARBITRATED}&final_status=included", headers=HA)
    assert r.status_code == 200, r.text[:300]
    for doc in (T_HAND, T_DUP):
        r = c.post(f"/user-scenarios/{SID}/articles/{doc}/screen?status=included", headers=HM)
        assert r.status_code == 200, r.text[:300]
    yield c
    with db_conn.cursor() as cur:
        _purge(cur)
    C.forget_access_cache()


def _ta_vote(c, doc, status, code, h):
    r = c.post(f"{BASE}/decision", headers=h, json={"article_id": doc, "status": status, "reviewer_code": code})
    assert r.status_code == 200, r.text[:300]


def _ft_vote(c, doc, status, code, h, reason=None, reason_text=None, expect=200):
    r = c.post(f"{BASE}/fulltext/decision", headers=h, json={
        "article_id": doc, "status": status, "reviewer_code": code, "reason": reason, "reason_text": reason_text})
    assert r.status_code == expect, r.text[:300]
    return r.json()


def _queue(c, code, h=HA):
    r = c.get(f"{BASE}/fulltext/queue?reviewer_code={code}&limit=50", headers=h)
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _prisma(c):
    r = c.get(f"/user-scenarios/{SID}/prisma", headers=HA)
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _link(conn, doc):
    with conn.cursor() as cur:
        cur.execute("SELECT screening_status, screening_reason FROM article_scenarios "
                    "WHERE scenario_id = %s AND document_id = %s", (SID, doc))
        return cur.fetchone()


def _run_stage(c):
    """The full-text votes: two exclusions for different reasons, a conflict arbitrated as an
    exclusion, two inclusions, and one vote awaiting its pair."""
    _ft_vote(c, T_AGREE, "excluded", R1, HA, "wrong_design")
    _ft_vote(c, T_AGREE, "excluded", R2, HM, "wrong_population")
    _ft_vote(c, T_ARBITRATED, "included", R1, HA)
    _ft_vote(c, T_ARBITRATED, "excluded", R2, HM, "wrong_outcome")
    r = c.post(f"{BASE}/fulltext/resolve", headers=HA, params={
        "article_id": T_ARBITRATED, "final_status": "excluded", "reason": "other",
        "reason_text": "conference abstract only", "arbitrator_notes": "No full paper exists"})
    assert r.status_code == 200, r.text[:300]
    _ft_vote(c, T_HAND, "included", R1, HA)
    _ft_vote(c, T_HAND, "included", R2, HM)
    _ft_vote(c, T_LATE, "included", R1, HA)


# ── Who enters ───────────────────────────────────────────────────────────────

def test_the_records_retained_at_title_and_abstract_enter_with_their_links(screened):
    q = _queue(screened, R1)
    assert [a["id"] for a in q["articles"]] == [T_AGREE, T_ARBITRATED, T_HAND, T_LATE]
    assert q["remaining"] == 4 and q["stage"] == "full_text" and q["reasons"] == list(F.FULLTEXT_REASONS)
    first = q["articles"][0]
    assert (first["fulltext_held"], first["oa_url"], first["pmcid"], first["doi"], first["pmid"]) == \
        (True, "https://oa.example/paper.pdf", "PMC7654321", f"10.5555/ft.{T_AGREE}", str(T_AGREE))
    assert q["articles"][2]["fulltext_held"] is False and q["articles"][2]["pmcid"] is None
    # Blind: nothing of the other reviewer's vote.
    assert not any("reviewer_" in key for a in q["articles"] for key in a)
    # Not retained there: excluded, one vote only, a duplicate. Voting on them is refused.
    for doc in (T_OUT, T_ONE_VOTE, T_DUP):
        _ft_vote(screened, doc, "included", R1, HA, expect=409)


def test_until_its_first_vote_prisma_keeps_its_figures(screened):
    p = _prisma(screened)
    # No full-text decision: no eligibility figure at all (the relevance gate used to be
    # reported as "reports assessed"), and the last box is the records retained at title and
    # abstract.
    assert p["eligibility"] == {"fulltext_stage": False, "eligibility_assessed": False}
    assert p["included"]["stage"] == "title_abstract"
    assert p["included"]["total_included"] == p["title_abstract"]["retained"]
    k = screened.get(f"{BASE}/fulltext/kappa", headers=HA).json()
    assert (k["started"], k["n_evaluated"], k["kappa"]) == (False, 0, None)


# ── Votes, conflicts, kappa ──────────────────────────────────────────────────

def test_votes_decide_conflicts_are_arbitrated_and_an_exclusion_is_the_reviews(screened, db_conn):
    c = screened
    # An exclusion names its reason; "other" needs its text.
    _ft_vote(c, T_AGREE, "excluded", R1, HA, expect=422)
    _ft_vote(c, T_AGREE, "excluded", R1, HA, "other", expect=422)
    _ft_vote(c, T_AGREE, "maybe", R1, HA, expect=422)
    first = _ft_vote(c, T_AGREE, "excluded", R1, HA, "wrong_design")
    assert (first["reviewer"], first["agreement"], first["final_status"]) == (1, None, None)
    _ft_vote(c, T_AGREE, "included", R1, HA, expect=409)            # a vote is cast once
    pair = _ft_vote(c, T_AGREE, "excluded", R2, HM, "wrong_population")
    # Two exclusions for different reasons: the first of the hierarchy, on the link too.
    assert (pair["agreement"], pair["final_status"]) == (True, "excluded")
    assert _link(db_conn, T_AGREE) == ("excluded", "full text: wrong_population")
    with db_conn.cursor() as cur:
        cur.execute("SELECT final_reason, final_by, ta_by FROM fulltext_screening "
                    "WHERE scenario_id = %s AND document_id = %s", (SID, T_AGREE))
        assert cur.fetchone() == ("wrong_population", "master", "master")

    _ft_vote(c, T_ARBITRATED, "included", R1, HA)
    assert _ft_vote(c, T_ARBITRATED, "excluded", R2, HM, "wrong_outcome")["final_status"] == "conflict"
    assert _link(db_conn, T_ARBITRATED)[0] == "included"            # until it is arbitrated
    conflicts = c.get(f"{BASE}/fulltext/conflicts", headers=HA).json()
    assert [(x["id"], x["reviewer_1_status"], x["reviewer_2_reason"], x["reviewer_1_code"], x["final_status"])
            for x in conflicts] == [(T_ARBITRATED, "included", "wrong_outcome", R1, None)]
    # Only a conflict is arbitrated, and once.
    r = c.post(f"{BASE}/fulltext/resolve", headers=HA, params={"article_id": T_AGREE, "final_status": "included"})
    assert r.status_code == 409
    r = c.post(f"{BASE}/fulltext/resolve", headers=HA, params={"article_id": T_ARBITRATED, "final_status": "excluded"})
    assert r.status_code == 422                                    # an exclusion names its reason
    r = c.post(f"{BASE}/fulltext/resolve", headers=HA, params={
        "article_id": T_ARBITRATED, "final_status": "excluded", "reason": "other",
        "reason_text": "conference abstract only", "arbitrator_notes": "No full paper exists"})
    assert r.status_code == 200, r.text[:300]
    assert r.json()["reason"] == "other: conference abstract only"
    assert _link(db_conn, T_ARBITRATED) == ("excluded", "full text: other: conference abstract only")
    r = c.post(f"{BASE}/fulltext/resolve", headers=HA, params={"article_id": T_ARBITRATED, "final_status": "included"})
    assert r.status_code == 409
    assert c.get(f"{BASE}/fulltext/conflicts", headers=HA).json()[0]["final_status"] == "excluded"

    _ft_vote(c, T_HAND, "included", R1, HA)
    assert _ft_vote(c, T_HAND, "included", R2, HM)["final_status"] == "included"
    assert _link(db_conn, T_HAND)[0] == "included"
    _ft_vote(c, T_LATE, "included", R1, HA)
    # Each reviewer's queue holds what they have not read yet.
    assert [a["id"] for a in _queue(c, R1)["articles"]] == []
    assert [a["id"] for a in _queue(c, R2, HM)["articles"]] == [T_LATE]

    k = c.get(f"{BASE}/fulltext/kappa", headers=HA).json()
    expected = main._kappa_stats([{"reviewer_1_status": a, "reviewer_2_status": b} for a, b in
                                  (("excluded", "excluded"), ("included", "excluded"), ("included", "included"))])
    assert (k["started"], k["n_evaluated"], k["kappa"], k["conflicts"]) == \
        (True, 3, expected["kappa"], expected["conflicts"])
    assert (k["counts"]["assessed"], k["counts"]["excluded"], k["counts"]["included"], k["counts"]["awaiting"]) == (4, 2, 1, 1)
    # The first stage's kappa is untouched by the second's votes.
    assert c.get(f"{BASE}/kappa", headers=HA).json()["n_evaluated"] == 4


def test_a_title_and_abstract_vote_no_longer_changes_once_read_in_full(screened):
    _run_stage(screened)
    r = screened.post(f"{BASE}/decision/change", headers=HA,
                      json={"article_id": T_AGREE, "status": "excluded", "reviewer_code": R1})
    assert r.status_code == 409, r.text[:300]


# ── PRISMA ───────────────────────────────────────────────────────────────────

def test_prisma_reports_the_stage_once_it_has_votes(screened):
    before = _prisma(screened)
    _run_stage(screened)
    p = _prisma(screened)
    e = p["eligibility"]
    assert e["fulltext_stage"] is True
    # Four records in the stage, all sought; three decided (assessed), one awaiting.
    assert (e["fulltext_in_stage"], e["reports_sought"], e["reports_not_retrieved"]) == (4, 4, 0)
    assert (e["fulltext_assessed"], e["fulltext_excluded"], e["fulltext_included"], e["fulltext_awaiting"]) == (3, 2, 1, 1)
    assert e["fulltext_excluded_by_reason"] == [{"reason": "wrong_population", "articles": 1},
                                                {"reason": "other", "articles": 1}]
    assert p["included"]["total_included"] == 1 and p["included"]["fulltext_awaiting"] == 1
    # The title-and-abstract figures do not move: a full-text exclusion was an inclusion there.
    for key in ("included", "excluded", "pending", "manually_rescued", "manually_vetoed"):
        assert p["manual_curation"][key] == before["manual_curation"][key], key
    reasons = [r["reason"] for r in p["manual_curation"].get("excluded_by_reason") or []]
    assert not any(str(r).startswith("full text:") for r in reasons)


# ── The decisions export ─────────────────────────────────────────────────────

def test_the_export_says_the_stage_of_each_vote(screened):
    from openpyxl import load_workbook
    _run_stage(screened)
    r = screened.get(f"/user-scenarios/{SID}/screening-decisions/export?format=xlsx", headers=HA)
    assert r.status_code == 200, r.text[:300]
    wb = load_workbook(io.BytesIO(r.content))
    sheets = {ws.title: [list(row) for row in ws.iter_rows(values_only=True)] for ws in wb.worksheets}

    def table(name):
        header, *body = sheets[name]
        return [dict(zip(header, row, strict=True)) for row in body]

    votes = [v for v in table("Votes") if v["ID"] == f"LR{T_AGREE}"]
    assert [(v["stage"], v["reviewer"], v["decision"], v["reason"]) for v in votes] == [
        ("title_abstract", "Reviewer 1", "included", None), ("title_abstract", "Reviewer 2", "included", None),
        ("full_text", "Reviewer 1", "excluded", "wrong_design"),
        ("full_text", "Reviewer 2", "excluded", "wrong_population")]
    rows = {row["ID"]: row for row in table("Decisions")}
    agree = rows[f"LR{T_AGREE}"]
    assert (agree["Reviewer 1: full_text decision"], agree["Reviewer 1: full_text reason"]) == ("excluded", "wrong_design")
    assert (agree["full_text_decision"], agree["full_text_reason"], agree["full_text_decided_by"]) == \
        ("excluded", "wrong_population", "Reviewer 2")
    assert (agree["final_decision"], agree["final_reason"]) == ("excluded", "full text: wrong_population")
    arb = rows[f"LR{T_ARBITRATED}"]
    assert (arb["full_text_conflict"], arb["full_text_notes"], arb["full_text_decided_by"]) == \
        ("yes", "No full paper exists", "Reviewer 1")
    assert rows[f"LR{T_HAND}"]["stratum"] == "outside_queue"
    assert rows[f"LR{T_HAND}"]["full_text_decision"] == "included"
    k = screened.get(f"{BASE}/fulltext/kappa", headers=HA).json()
    (ft_row,) = [a for a in table("Agreement") if a["stage"] == "full_text"]
    assert (ft_row["n_pairs"], ft_row["kappa"]) == (k["n_evaluated"], k["kappa"])
    about = dict((row[0], row[1]) for row in sheets["About"][1:])
    assert about["Full-text votes"] == 7 and about["Full-text decisions: excluded"] == 2
    assert "Column: stage" in about


# ── Access ───────────────────────────────────────────────────────────────────

def test_another_users_key_and_no_key_are_refused(screened):
    c = screened
    calls = (("get", f"{BASE}/fulltext/queue?reviewer_code={R1}", None),
             ("get", f"{BASE}/fulltext/kappa", None),
             ("get", f"{BASE}/fulltext/conflicts", None),
             ("post", f"{BASE}/fulltext/decision",
              {"article_id": T_AGREE, "status": "included", "reviewer_code": R1}),
             ("post", f"{BASE}/fulltext/resolve?article_id={T_AGREE}&final_status=included", None))
    for method, url, body in calls:
        for h, status in ((HB, 404), ({}, 401)):
            r = getattr(c, method)(url, headers=h, **({"json": body} if body else {}))
            assert r.status_code == status, (url, r.status_code)


# ── Pure ─────────────────────────────────────────────────────────────────────

def test_the_reasons_are_a_closed_list_in_the_order_of_the_hierarchy():
    assert F.fulltext_reason("wrong_outcome") == "wrong_outcome"
    assert F.fulltext_reason("other", "  a  letter ") == "other: a letter"
    for bad in (None, "", "irrelevant"):
        with pytest.raises(main.HTTPException):
            F.fulltext_reason(bad)
    assert F.first_reason("wrong_design", "wrong_population") == "wrong_population"
    assert F.first_reason("other: x", "duplicate") == "duplicate"
    assert F.first_reason(None, "no_full_text") == "no_full_text"
    assert F.reason_code("other: a letter") == "other"
