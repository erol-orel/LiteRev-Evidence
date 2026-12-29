"""A reviewer supplies the full text of a record: its PDF, or a link (api/fulltext_supply.py).

- The file goes to the record it was given for, also when another review holds the article and
  no text is held; it was dropped without a word.
- A text held is replaced only when asked, never when another review reads it; the replaced one
  is kept, read by nobody, and what was read from it is read again.
- A file that does not read as the paper waits for a confirmation; a scan is refused; a link is
  followed on public addresses only.
- The owner and the reviewers may, a viewer may not. The queue says why no text is held.
"""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from api import core as C
from api import decision_log as DL
from api import fulltext_supply as FS
from api.extraction import needs_extraction_sql
from conftest import app_client as _client
from conftest import patch_app

SID, OTHER = "usr-supply", "usr-supply-other"
OWNER, REV, VIEW = "usk-sup-owner", "usk-sup-rev", "usk-sup-view"
KEYS = {OWNER: "lrk_" + "S" * 43, REV: "lrk_" + "T" * 43, VIEW: "lrk_" + "U" * 43}
A, B, X = DOCS = (9_450_001, 9_450_002, 9_450_003)
TITLE = "Emicizumab exposure in children with haemophilia A"
ABSTRACT = ("We measured the plasma concentration of emicizumab in forty children with haemophilia A who received "
            "a weekly dose, and compared the bleeding rate before and after the first year of treatment in each. ") * 2
PAPER = (f"{TITLE}. {ABSTRACT} Introduction. Methods. Results. Discussion. "
         + "The concentration rose during the loading phase and stayed stable afterwards in every child we saw. " * 90
         + "References. 1. A study.")


@pytest.fixture()
def review(db_conn, monkeypatch):
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", "test-write-key")
    monkeypatch.setattr(FS, "pdf_text", lambda data: data.split(b"\n", 1)[1].decode())
    DL._ensure_decision_log()

    def purge(cur):
        for sid in (SID, OTHER):
            for table in ("article_scenarios", "scenario_settings", "screening_event", "scenario_members", "scenario_reviewer"):
                cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM api_users WHERE id = ANY(%s)", (list(KEYS),))

    import hashlib
    C.forget_access_cache()
    with db_conn.cursor() as cur:
        purge(cur)
        for uid, key in KEYS.items():
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix) VALUES (%s, %s, %s, %s)",
                        (uid, uid[8:], hashlib.sha256(key.encode()).hexdigest(), key[:8]))
        for sid in (SID, OTHER):
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, owner_user_id)"
                        " VALUES (%s, %s, 'q', 'boolean', '{}', %s)", (sid, sid, OWNER if sid == SID else None))
        for uid, role in ((REV, "reviewer"), (VIEW, "viewer")):
            cur.execute("INSERT INTO scenario_members (scenario_id, user_id, role) VALUES (%s, %s, %s)", (SID, uid, role))
        for d in DOCS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context, open_access,"
                        " fulltext_outcome, fulltext_refused_reason, fulltext_checked_at)"
                        " VALUES (%s, %s, %s, 'pubmed', 'literev', FALSE, 'refused', 'landing_page', NOW())",
                        (d, TITLE, ABSTRACT))
        for sid, d in ((SID, A), (SID, B), (OTHER, B), (OTHER, X)):
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status)"
                        " VALUES (%s, %s, 0.9, 'included')", (sid, d))
        yield cur
        purge(cur)
    C.forget_access_cache()


def _send(doc, who=REV, body=PAPER, sid=SID, name="paper.pdf", **form):
    files = {} if body is None else {"files": None, "file": (name, b"%PDF-1.4\n" + body.encode(), "application/pdf")}
    files.pop("files", None)
    return _client().post(f"/user-scenarios/{sid}/articles/{doc}/fulltext", headers={"X-API-Key": KEYS[who]},
                          files=files or None, data={k: str(v) for k, v in form.items()})


def _state(doc, who=REV):
    r = _client().get(f"/user-scenarios/{SID}/articles/{doc}/fulltext", headers={"X-API-Key": KEYS[who]})
    assert r.status_code == 200, r.text
    return r.json()


def _held(cur, doc, kind="fulltext_section"):
    cur.execute("SELECT string_agg(content, ' ' ORDER BY chunk_index) FROM document_chunk"
                " WHERE document_id = %s AND chunk_type = %s", (doc, kind))
    return cur.fetchone()[0]


def test_a_missing_text_is_supplied_by_a_reviewer(review):
    s = _state(A)
    assert (s["held"], s["outcome"], s["refused_reason"], s["shared"], s["can_supply"]) == (
        False, "refused", "landing_page", False, True)
    r = _send(A)
    assert r.status_code == 200 and r.json()["stored"] is True, r.text
    s = _state(A)
    assert (s["held"], s["source"], s["outcome"], s["can_replace"]) == (True, "upload", "stored", True)
    assert "loading phase" in _held(review, A)
    review.execute("SELECT open_access FROM literature_document WHERE id = %s", (A,))
    assert review.fetchone()[0] is False, "a PDF from a library is no open-access copy"
    log = _client().get(f"/user-scenarios/{SID}/decision-log?article_id={A}", headers={"X-API-Key": KEYS[VIEW]}).json()
    assert [(e["stage"], e["to_status"], e["notes"], e["via"], e["by_name"]) for e in log["events"]] == [
        ("text", "supplied", "paper.pdf", "file", "rev")]


def test_a_paper_of_two_reviews_takes_the_text_for_both_and_keeps_it(review):
    assert _state(B)["shared"] is True
    assert _send(B).json()["stored"] is True
    kept = _held(review, B)
    s = _state(B)
    assert (s["can_supply"], s["can_replace"]) == (False, False)
    assert _send(B, body=PAPER + " Another text.", replace=True, confirmed=True).status_code == 409
    assert _held(review, B) == kept


def test_a_wrong_text_is_replaced_when_asked_and_what_was_read_from_it_is_read_again(review):
    assert _send(A).json()["stored"] is True
    review.execute("UPDATE literature_document SET extraction_json = '{\"v\": 99, \"source\": \"fulltext\", \"rows\": []}',"
                   " pico_json = '{\"pico_source\": \"fulltext\"}', pico_fulltext_attempted = TRUE WHERE id = %s", (A,))
    needs = f"SELECT {needs_extraction_sql('d')} FROM literature_document d WHERE id = {A}"
    review.execute(needs)
    assert review.fetchone()[0] is False
    new = PAPER.replace("loading phase", "second week")
    assert _send(A, body=new).status_code == 409, "never replaced without a word"
    assert _send(A, body=new, replace=True).json()["replaced"] is True
    assert "second week" in _held(review, A) and "loading phase" not in _held(review, A)
    assert "loading phase" in _held(review, A, "fulltext_refused"), "the replaced text is kept"
    review.execute(needs)
    assert review.fetchone()[0] is True
    review.execute("SELECT pico_json->>'pico_source', pico_fulltext_attempted FROM literature_document WHERE id = %s", (A,))
    assert review.fetchone() == ("replaced", False)


def test_a_file_that_is_not_the_paper_waits_for_a_confirmation(review):
    other = "The price of wheat in the ports of the northern sea followed the winter storms. " * 60
    r = _send(A, body=other)
    assert r.status_code == 200 and r.json()["stored"] is False and r.json()["to_confirm"], r.text
    assert _held(review, A) is None
    assert _send(A, body=other, confirmed=True).json()["stored"] is True


def test_a_scan_another_format_and_an_empty_request_are_refused(review):
    assert _send(A, body="  ").status_code == 422
    r = _client().post(f"/user-scenarios/{SID}/articles/{A}/fulltext", headers={"X-API-Key": KEYS[REV]},
                       files={"file": ("refs.ris", b"TY  - JOUR\nTI  - x\nER  - \n", "text/plain")})
    assert r.status_code == 422
    assert _send(A, body=None, replace=False).status_code == 422
    assert _send(A, url="https://example.org/a.pdf").status_code == 422, "a file or a link, not both"
    assert _held(review, A) is None


def test_a_link_is_followed_on_public_addresses_only(review, monkeypatch):
    asked = []
    patch_app(monkeypatch, "_extract_pdf_text_ft", lambda u, **k: asked.append(u) or PAPER)
    for bad in ("http://127.0.0.1:8000/x.pdf", "http://169.254.169.254/latest", "file:///etc/passwd"):
        assert _send(A, body=None, url=bad).status_code == 422
    assert not asked
    link = "https://93.184.216.34/paper.pdf?session=secret"
    assert _send(A, body=None, url=link).json()["stored"] is True
    assert asked == [link]
    review.execute("SELECT notes, via FROM screening_event WHERE scenario_id = %s AND stage = 'text'", (SID,))
    assert review.fetchone() == ("https://93.184.216.34/paper.pdf", "link")
    patch_app(monkeypatch, "_extract_pdf_text_ft", lambda u, **k: None)
    assert _send(A, body=None, url=link, replace=True).status_code == 422
    assert "loading phase" in _held(review, A), "a link that gives nothing erases nothing"


def test_who_may_and_on_which_record(review):
    assert _send(A, who=VIEW).status_code == 403
    assert _send(X).status_code == 404, "a record of another review"
    assert _send(X, sid=OTHER).status_code == 404, "another user's review"
    assert _send(A, who=OWNER).json()["stored"] is True


def test_the_queue_says_why_no_text_is_held(review):
    q = _client().get(f"/user-scenarios/{SID}/double-blind/fulltext/queue", headers={"X-API-Key": KEYS[OWNER]}).json()
    a = next(r for r in q["articles"] if r["id"] == A)
    assert (a["fulltext_held"], a["fulltext_outcome"], a["fulltext_refused_reason"]) == (False, "refused", "landing_page")


def test_the_public_deposit_does_not_name_the_file(review):
    from api import screening_export as SE
    assert _send(A).json()["stored"] is True
    with C.engine.connect() as conn:
        assert not [e for e in SE._journal(conn, SID) if e["stage"] == DL.TEXT_SUPPLIED]
