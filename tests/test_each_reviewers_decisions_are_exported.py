"""Each reviewer's screening decisions leave in one file, coded for a public deposit.

A registered protocol promises to deposit, on publication, "each reviewer's decisions at each
screening stage, with reasons for exclusion and the final decision (CSV and XLSX)". The corpus
exports carried the final decision only. `GET /user-scenarios/{id}/screening-decisions/export`
(api/screening_export.py) now writes, for every record that bears a decision: each double-blind
vote side by side, the stratum the queue served it under, the final decision and who wrote it,
and Cohen's kappa by the app's own functions.

Pinned here, on a scenario with two reviewers (an agreement, a conflict arbitrated, an audit
pair, a suggestion voted on once), an exclusion by hand outside the queue, a duplicate and a
record nobody decided:

- the XLSX's four sheets, their columns and their rows; the CSV's long format;
- `reviewers=codes` writes "Reviewer 1", "Reviewer 2" and nothing that names a reviewer (no
  name, email, reviewer code, user id or key); `reviewers=names` writes the display names,
  never the email;
- the Agreement sheet holds the kappa of the Double-blind panel, stratum by stratum;
- another user's key is refused, and so is a read-only key asking for names.
"""
from __future__ import annotations

import csv
import hashlib
import io
from datetime import datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient

import main
from api import core as C
from api import screening_export as X

MASTER = "test-write-key"
A_KEY, B_KEY = "lrk_" + "D" * 43, "lrk_" + "F" * 43
A, B = "usk-test-decx-a", "usk-test-decx-b"
A_NAME, A_EMAIL = "Alice Martin", "alice.martin@example.org"
SID = "usr-decx-0001"
R1, R2 = "R-4101", "R-4102"
HA, HB, HM = {"X-API-Key": A_KEY}, {"X-API-Key": B_KEY}, {"X-API-Key": MASTER}
#: Agreement, conflict, agreement, hand exclusion, duplicate, undecided, audit pair, suggestion.
AGREE, CONFLICT, BOTH_OUT, BY_HAND, DUP, UNDECIDED, AUDIT, SUGGESTED = range(9_410_001, 9_410_009)
DOCS = (AGREE, CONFLICT, BOTH_OUT, BY_HAND, DUP, UNDECIDED, AUDIT, SUGGESTED)


def _purge(cur) -> None:
    for table, col in (("scenario_reviewer", "scenario_id"), ("double_blind_audit", "scenario_id"),
                       ("double_blind_suggested", "scenario_id"), ("scenario_settings", "scenario_id"),
                       ("article_scenarios", "scenario_id"), ("user_scenarios", "id")):
        cur.execute(f"DELETE FROM {table} WHERE {col} = %s", (SID,))
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
    cur.execute("DELETE FROM api_users WHERE id = ANY(%s)", ([A, B],))


@pytest.fixture
def scenario(db_conn, monkeypatch):
    """Alice owns a scenario of eight records; Bob is another user; the gate is on."""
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
        for uid, name, email, key in ((A, A_NAME, A_EMAIL, A_KEY), (B, "Bob", None, B_KEY)):
            cur.execute("INSERT INTO api_users (id, name, email, key_hash, key_prefix) VALUES (%s, %s, %s, %s, %s)",
                        (uid, name, email, hashlib.sha256(key.encode()).hexdigest(), key[:10]))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, owner_user_id) "
                    "VALUES (%s, 'Decisions', 'avian influenza', 'boolean', '{}', %s)", (SID, A))
        for doc in DOCS:
            dup = doc == DUP
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context, doi, pmid,"
                        " year, is_duplicate, canonical_id) VALUES (%s, %s, 'Abstract text that must stay home.',"
                        " 'pubmed', 'literev', %s, %s, 2024, %s, %s)",
                        (doc, f"Paper {doc}", f"10.5555/decx.{doc}", str(doc), dup, AGREE if dup else None))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, 0.8)", (SID, doc))
        cur.execute("INSERT INTO double_blind_audit (scenario_id, document_id) VALUES (%s, %s)", (SID, AUDIT))
        cur.execute("INSERT INTO double_blind_suggested (scenario_id, document_id) VALUES (%s, %s)",
                    (SID, SUGGESTED))
    c = TestClient(main.app)

    def vote(doc, status, code, h, reason=None):
        r = c.post(f"/user-scenarios/{SID}/double-blind/decision", headers=h,
                   json={"article_id": doc, "status": status, "reviewer_code": code, "reason": reason})
        assert r.status_code == 200, r.text[:300]

    # Alice is R-4101 (registered first), the master key R-4102.
    vote(AGREE, "included", R1, HA)
    vote(AGREE, "included", R2, HM)
    vote(CONFLICT, "included", R1, HA)
    vote(CONFLICT, "excluded", R2, HM, "wrong outcome")
    r = c.post(f"/user-scenarios/{SID}/double-blind/resolve?article_id={CONFLICT}&final_status=included"
               "&arbitrator_notes=Reported%20the%20outcome%20in%20a%20table", headers=HA)
    assert r.status_code == 200, r.text[:300]
    vote(BOTH_OUT, "excluded", R1, HA, "wrong population")
    vote(BOTH_OUT, "excluded", R2, HM, "wrong population")
    vote(AUDIT, "excluded", R1, HA)
    vote(AUDIT, "included", R2, HM)
    vote(SUGGESTED, "pending", R1, HA)
    # Outside the queue: the master key excludes by hand, Alice excludes the duplicate.
    for doc, h, reason in ((BY_HAND, HM, "not a primary study"), (DUP, HA, "duplicate")):
        r = c.post(f"/user-scenarios/{SID}/articles/{doc}/screen", headers=h,
                   params={"status": "excluded", "reason": reason})
        assert r.status_code == 200, r.text[:300]
    yield c
    with db_conn.cursor() as cur:
        _purge(cur)
    C.forget_access_cache()


def _export(c, fmt, reviewers="codes", h=HA):
    return c.get(f"/user-scenarios/{SID}/screening-decisions/export?format={fmt}&reviewers={reviewers}",
                 headers=h)


def _workbook(content: bytes):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(content))          # whole rows, trailing empty cells kept
    return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets}


def _table(rows):
    header, *body = rows
    return header, [dict(zip(header, r, strict=True)) for r in body]


def _all_text(sheets) -> str:
    return "\n".join(str(v) for rows in sheets.values() for r in rows for v in r if v is not None)


#: What would name a reviewer, and must never be in a coded file.
IDENTIFYING = (A_NAME, "Alice", "Martin", A_EMAIL, "example.org", R1, R2, A, B, "usk-", "lrk_",
               A_KEY[:10], "Master key", "master")


def test_the_workbook_puts_each_reviewer_side_by_side(scenario):
    r = _export(scenario, "xlsx")
    assert r.status_code == 200, r.text[:300]
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert r.headers["content-disposition"] == 'attachment; filename="decisions_screening-decisions_7.xlsx"'
    assert r.headers["x-article-count"] == "7"
    sheets = _workbook(r.content)
    assert list(sheets) == ["Decisions", "Votes", "Agreement", "History", "About"]

    header, rows = _table(sheets["Decisions"])
    voters = [f"Reviewer {i}: {stage} {c}" for stage in ("title_abstract", "full_text")
              for i in (1, 2) for c in ("decision", "reason", "date")]
    assert header == [*X.RECORD_COLUMNS, *voters, *X.FINAL_COLUMNS]
    assert header[0] == "ID"
    by_id = {int(row["ID"][2:]): row for row in rows}
    # Only the records that bear a decision, named LR and their number.
    assert sorted(by_id) == sorted(d for d in DOCS if d != UNDECIDED)
    assert by_id[AGREE]["ID"] == f"LR{AGREE}"
    agree = by_id[AGREE]
    assert (agree["doi"], agree["pmid"], agree["title"], agree["year"], agree["source"]) == \
        (f"10.5555/decx.{AGREE}", str(AGREE), f"Paper {AGREE}", 2024, "pubmed")
    TA1, TA2 = "Reviewer 1: title_abstract", "Reviewer 2: title_abstract"
    assert (agree["stratum"], agree[f"{TA1} decision"], agree[f"{TA2} decision"]) == \
        ("relevant", "included", "included")
    assert agree[f"{TA1} date"] and agree[f"{TA2} date"]
    # No full-text vote yet: the full-text columns are empty.
    assert agree["Reviewer 1: full_text decision"] is None and agree["full_text_decision"] is None
    # An agreement is decided by the vote that completed the pair.
    assert (agree["title_abstract_conflict"], agree["final_decision"], agree["decided_by"]) == \
        ("no", "included", "Reviewer 2")
    conflict = by_id[CONFLICT]
    assert (conflict[f"{TA2} decision"], conflict[f"{TA2} reason"]) == ("excluded", "wrong outcome")
    # The arbitration is Alice's, who is reviewer 1: the same code for her vote and her decision.
    assert (conflict["title_abstract_conflict"], conflict["final_decision"], conflict["decided_by"]) == \
        ("yes", "included", "Reviewer 1")
    assert conflict["final_notes"] == "Reported the outcome in a table"
    assert (by_id[BOTH_OUT][f"{TA1} reason"], by_id[BOTH_OUT]["final_decision"]) == ("wrong population", "excluded")
    assert by_id[AUDIT]["stratum"] == "audit" and by_id[AUDIT]["title_abstract_conflict"] == "yes"
    assert by_id[SUGGESTED]["stratum"] == "suggested" and by_id[SUGGESTED][f"{TA2} decision"] is None
    # Outside the queue: a decision by hand, its reason and its author, coded alike.
    hand = by_id[BY_HAND]
    assert (hand["stratum"], hand[f"{TA1} decision"], hand[f"{TA2} decision"]) == ("outside_queue", None, None)
    assert (hand["final_decision"], hand["final_reason"], hand["decided_by"]) == \
        ("excluded", "not a primary study", "Reviewer 2")
    assert hand["decided_on"]
    dup = by_id[DUP]
    assert (dup["duplicate_of"], dup["final_reason"], dup["decided_by"]) == (f"LR{AGREE}", "duplicate", "Reviewer 1")
    assert agree["duplicate_of"] is None

    vheader, votes = _table(sheets["Votes"])
    assert vheader == list(X.VOTES_SHEET_COLUMNS)
    assert len(votes) == 9                         # four pairs and one single vote
    assert [(v["stage"], v["reviewer"], v["decision"]) for v in votes if v["ID"] == f"LR{CONFLICT}"] == \
        [("title_abstract", "Reviewer 1", "included"), ("title_abstract", "Reviewer 2", "excluded")]
    assert {v["stratum"] for v in votes if v["ID"] == f"LR{AUDIT}"} == {"audit"}

    about = dict((row[0], row[1]) for row in sheets["About"][1:])
    assert about["Scenario"] == "Decisions" and about["Query"] == "avian influenza"
    assert about["Records"] == 7 and about["Title-and-abstract votes"] == 9
    assert about["Title-and-abstract conflicts (pairs whose votes differ)"] == 2
    assert about["Records decided outside the title-and-abstract queue"] == 2
    assert about["Full-text votes"] == 0 and "LR" in about["Record identifier"]
    assert "votes" in about["Reviewer 1"] and "votes" in about["Reviewer 2"]
    assert "Column: decided_by" in about and "Abstracts" in about
    # No abstract, and nothing that names a reviewer.
    text = _all_text(sheets)
    assert "Abstract text that must stay home" not in text
    for word in IDENTIFYING:
        assert word not in text, word


def test_the_agreement_sheet_is_the_panels_kappa(scenario):
    panel = scenario.get(f"/user-scenarios/{SID}/double-blind/kappa", headers=HA).json()
    _, rows = _table(_workbook(_export(scenario, "xlsx").content)["Agreement"])
    assert [(row["stage"], row["stratum"]) for row in rows] == [
        ("title_abstract", "relevant"), ("title_abstract", "suggested"), ("title_abstract", "audit"),
        ("title_abstract", "overall"), ("full_text", "overall")]
    by_stratum = {row["stratum"]: row for row in rows if row["stage"] == "title_abstract"}
    for name, mine in (("relevant", "relevant"), ("suggested", "suggested"), ("audit_sample", "audit")):
        s = panel["strata"][name]
        row = by_stratum[mine]
        assert (row["n_pairs"], row["kappa"], row["conflicts"]) == (s["n_evaluated"], s["kappa"], s["conflicts"])
        assert row["observed_agreement"] == s.get("po_observed")
    assert (by_stratum["relevant"]["n_pairs"], by_stratum["audit"]["n_pairs"], by_stratum["suggested"]["n_pairs"]) == (3, 1, 0)
    # Over every pair: the panel's function on all four pairs.
    overall = main._kappa_stats([
        {"reviewer_1_status": a, "reviewer_2_status": b} for a, b in
        (("included", "included"), ("included", "excluded"), ("excluded", "excluded"), ("excluded", "included"))])
    assert (by_stratum["overall"]["n_pairs"], by_stratum["overall"]["kappa"]) == (4, overall["kappa"])


def test_the_csv_is_the_votes_with_the_final_decision_on_each_row(scenario):
    r = _export(scenario, "csv")
    assert r.status_code == 200, r.text[:300]
    assert r.headers["content-type"].startswith("text/csv")
    body = r.content.decode("utf-8")
    assert body.startswith("﻿ID,")              # no comment line before the header
    header, *rows = list(csv.reader(io.StringIO(body.lstrip("﻿"))))
    assert tuple(header) == X.CSV_COLUMNS
    rows = [dict(zip(header, row, strict=True)) for row in rows]
    assert len(rows) == 9 + 2                          # nine votes, two records without one
    conflict = [row for row in rows if row["ID"] == f"LR{CONFLICT}"]
    assert [(row["stage"], row["reviewer"], row["decision"], row["reason"]) for row in conflict] == \
        [("title_abstract", "Reviewer 1", "included", ""), ("title_abstract", "Reviewer 2", "excluded", "wrong outcome")]
    assert {(row["title_abstract_conflict"], row["final_decision"], row["decided_by"]) for row in conflict} == \
        {("yes", "included", "Reviewer 1")}
    (hand,) = [row for row in rows if row["ID"] == f"LR{BY_HAND}"]
    assert (hand["stage"], hand["reviewer"], hand["decision"], hand["stratum"]) == ("", "", "", "outside_queue")
    assert (hand["final_decision"], hand["final_reason"], hand["decided_by"]) == \
        ("excluded", "not a primary study", "Reviewer 2")
    for word in IDENTIFYING + ("Abstract text",):
        assert word not in body, word


def test_names_are_the_display_names_never_the_email(scenario):
    for fmt in ("xlsx", "csv"):
        for h in (HA, HM):                           # the owner, the master key
            r = _export(scenario, fmt, "names", h)
            assert r.status_code == 200, r.text[:300]
            text = _all_text(_workbook(r.content)) if fmt == "xlsx" else r.content.decode("utf-8")
            assert f"{A_NAME} ({R1})" in text and f"Master key ({R2})" in text
            assert A_EMAIL not in text and "example.org" not in text
            assert A not in text and "lrk_" not in text and "Reviewer 1" not in text
    r = _export(scenario, "xlsx", "names")
    assert "named" in r.headers["content-disposition"]


def test_another_user_and_a_key_less_call_are_refused(scenario):
    for reviewers in ("codes", "names"):
        assert _export(scenario, "xlsx", reviewers, HB).status_code == 404
        assert _export(scenario, "csv", reviewers, {}).status_code == 401
    assert _export(scenario, "docx").status_code == 400
    assert _export(scenario, "csv", "emails").status_code == 400


# ── Pure: who is a reviewer, and how each one is named ───────────────────────

def test_a_read_only_key_cannot_ask_for_names():
    request = SimpleNamespace(state=SimpleNamespace(caller=C.Caller("user", "usk-demo", "Demo", True)))
    assert X._may_name_reviewers(request, SID) is False
    assert X._may_name_reviewers(None, SID) is True        # the gate off: the master key


def test_reviewers_are_numbered_by_their_first_decision():
    t = [datetime(2026, 11, d) for d in range(1, 8)]
    votes = [{"slot": 1, "by": "usk-b", "first_at": t[3]}, {"slot": 2, "by": "master", "first_at": t[2]},
             {"slot": 2, "by": None, "first_at": t[1]}]
    finals = [{"by": "usk-b", "first_at": t[4]},            # voted in slot 1 only: reviewer of slot 1
              {"by": "master", "first_at": t[5]},          # slot 2's
              {"by": "usk-c", "first_at": t[0]}]           # never voted: a reviewer of its own
    order, final_of = X.code_reviewers(votes, finals, registered={1: t[2], 2: t[6]})
    assert order == ["key:usk-c", "slot:2", "slot:1"]
    assert final_of == {"usk-b": "slot:1", "master": "slot:2", "usk-c": "key:usk-c"}
    # A changed vote moves a slot's first vote, not its registration.
    order2, _ = X.code_reviewers([{**votes[0], "first_at": t[6]}, *votes[1:]], finals, registered={1: t[2], 2: t[6]})
    assert order2 == order
    # One key in both slots cannot tell which of the two decided.
    _, final_of = X.code_reviewers([{"slot": 1, "by": "master", "first_at": t[0]},
                                    {"slot": 2, "by": "master", "first_at": t[1]}],
                                   [{"by": "master", "first_at": t[2]}])
    assert final_of == {"master": "key:master"}


def test_labels_code_every_reviewer_or_name_it_without_its_email():
    order = ["slot:1", "slot:2", "key:usk-c"]
    assert X.reviewer_labels(order, "codes", codes={1: R1}, names={"usk-c": "Carol"}) == \
        {"slot:1": "Reviewer 1", "slot:2": "Reviewer 2", "key:usk-c": "Reviewer 3"}
    named = X.reviewer_labels(order, "names", slot_keys={1: ["usk-a"], 2: ["master"]}, codes={1: R1},
                              names={"usk-a": "ann@lab.org", "usk-c": "Carol"})
    assert named == {"slot:1": f"ann ({R1})", "slot:2": "Master key", "key:usk-c": "Carol"}
    assert X.display_name("usk-gone", {}) == "Unknown user"
