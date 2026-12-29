"""The screening keeps its journal, and the double blind stays blind (lots 2 and 6 of the
reviewer audit, 29 December 2026).

- A link held one decision, the last. Every decision, vote and move of the threshold is now an
  event, written by triggers, whoever writes: one record at a time or a thousand by a rule. A
  change of score is no event.
- The queue of one reviewer wrote over what another decided meanwhile; one person's decision
  went around two seated reviewers, or around a record already read in full.
- A lone vote taught the model that orders the other reviewer's queue. Two « maybe » closed a
  record nobody had decided. A vote corrected after the disagreement was known raised the
  kappa. The disagreements were shown to the reviewers. An agreed exclusion lost its reason.
- A reviewer who left kept their seat for good; an agreed full-text decision had no way back.
- The merge of duplicates mixed two records' votes, and lost their full-text votes.
"""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi import HTTPException
from sqlalchemy import text

from api import core as C
from api import decision_log as DL
from api import double_blind as DB
from api import fulltext_stage as FT
from api import members as M
from api import review as R
from api import screening_export as SE
from api import search as S
from conftest import app_client as _client  # noqa: F401 - the application, whole

SID = "usr-journal"
OWNER, ALICE, BOB, CAROL = "usk-j-owner", "usk-j-alice", "usk-j-bob", "usk-j-carol"
A, B, D, E = DOCS = (9_440_001, 9_440_002, 9_440_003, 9_440_004)
ABSTRACT = "An abstract long enough to be screened by both of the reviewers, twice over if needed."


def _as(user_id: str | None):
    caller = C.Caller(kind="user", user_id=user_id) if user_id else C.MASTER_CALLER
    return SimpleNamespace(state=SimpleNamespace(caller=caller))


@pytest.fixture()
def review(db_conn, monkeypatch):
    from conftest import patch_app
    patch_app(monkeypatch, "schedule_retrain", lambda sid: True)
    DB._ensure_reviewer_registry()
    DL._ensure_decision_log()

    def purge(cur):
        for table in ("scenario_reviewer", "fulltext_screening", "article_scenarios", "scenario_settings",
                      "screening_event", "evidence_brief_version", "scenario_members"):
            cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM api_users WHERE id = ANY(%s)", ([OWNER, ALICE, BOB, CAROL],))

    with db_conn.cursor() as cur:
        purge(cur)
        for u in (OWNER, ALICE, BOB, CAROL):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix) VALUES (%s, %s, %s, %s)", (u, u[6:], "h-" + u, "lrv"))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, owner_user_id)"
                    " VALUES (%s, 'Journal', 'q', 'boolean', '{}', %s)", (SID, OWNER))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45)", (SID,))
        for u in (ALICE, BOB, CAROL):
            cur.execute("INSERT INTO scenario_members (scenario_id, user_id, role) VALUES (%s, %s, 'reviewer')", (SID, u))
        for d in DOCS:
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context)"
                        " VALUES (%s, %s, %s, 'pubmed', 'literev')", (d, f"Paper {d}", ABSTRACT))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s, %s, 0.9)", (SID, d))
    C.forget_access_cache()
    yield db_conn
    with db_conn.cursor() as cur:
        purge(cur)
    C.forget_access_cache()


def _vote(doc, status, code, who, reason=None):
    return DB.submit_double_blind_decision(
        SID, DB.DoubleBlindDecisionIn(article_id=doc, status=status, reviewer_code=code, reason=reason), _as(who))


def _change(doc, status, code, who):
    return DB.change_user_scenario_double_blind_decision(
        SID, DB.DoubleBlindDecisionIn(article_id=doc, status=status, reviewer_code=code), _as(who))


def _ft(doc, status, code, who, reason=None):
    return FT.submit_fulltext_vote(SID, FT.FullTextVoteIn(article_id=doc, status=status, reviewer_code=code,
                                                          reason=reason), _as(who))


def _screen(doc, status, who=OWNER, **k):
    return R.screen_user_scenario_article(SID, doc, status, request=_as(who), **k)


def _read(who):
    """The decisions export, read to its end: it holds a snapshot until then."""
    import asyncio

    async def whole(answer):
        blob = b"".join([c if isinstance(c, bytes) else c.encode() async for c in answer.body_iterator])
        await answer.background()
        return blob
    return asyncio.run(whole(SE.screening_decisions_export(SID, "csv", "codes", _as(who))))


def _refused(fn, *a, **k) -> int:
    with pytest.raises(HTTPException) as e:
        fn(*a, **k)
    return e.value.status_code


def _log(doc=None, who=OWNER, **k):
    return DL.get_decision_log(SID, article_id=doc, request=_as(who), **k)["events"]


def _said(doc=None, who=OWNER):
    return [(e["stage"], e["from_status"], e["to_status"], e["via"], e["by_name"]) for e in _log(doc, who)][::-1]


def _link(conn, doc, *cols):
    with conn.cursor() as cur:
        cur.execute(f"SELECT {', '.join(cols)} FROM article_scenarios WHERE scenario_id = %s AND document_id = %s",
                    (SID, doc))
        return cur.fetchone()


def _two_seats():
    DB.register_user_scenario_reviewer(SID, "R-1111", request=_as(ALICE))
    DB.register_user_scenario_reviewer(SID, "R-2222", request=_as(BOB))


# ── The journal ──────────────────────────────────────────────────────────────

def test_every_decision_is_kept_and_a_score_is_none(review):
    _screen(A, "included")
    _screen(A, "excluded", reason="wrong-outcome", notes="no outcome of ours")
    with review.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET learned_score = 0.3, similarity_score = 0.8, cluster_id = 2"
                    " WHERE scenario_id = %s", (SID,))
    assert _said(A) == [("decision", None, "included", "single", "owner"),
                        ("decision", "included", "excluded", "single", "owner")]
    assert (_log(A)[0]["reason"], _log(A)[0]["notes"]) == ("wrong-outcome", "no outcome of ours")
    assert "actor" not in _log(A)[0], "the user's id is no answer of the journal"
    assert _log(B) == []


def test_a_rule_a_threshold_and_an_undo_are_kept_with_who_asked(review):
    from api import bulk_screening as BS
    with C.engine.begin() as conn:
        batch = conn.execute(text("INSERT INTO screening_bulk_action (scenario_id, criteria, reason, double_blind,"
                                  " created_by, excluded) VALUES (:s, '{}', 'a rule', FALSE, :b, 2) RETURNING id"),
                             {"s": SID, "b": OWNER}).scalar()
        assert BS.exclude_batch(conn, SID, batch, [A, B], "a rule", OWNER)[0] == 2
    BS.undo_bulk_exclusion(SID, batch, request=_as(None))
    assert _said(A) == [("decision", None, "excluded", "bulk", "owner"), ("decision", "excluded", None, "bulk_undo", "master")]
    with review.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET similarity_threshold = 0.6, similarity_threshold_set_at = NOW(),"
                    " similarity_threshold_set_by = %s WHERE scenario_id = %s", (OWNER, SID))
    assert _said()[-1] == ("threshold", "0.45", "0.6", None, "owner")


def test_the_pages_of_the_journal_follow_each_other(review):
    for status in ("included", "excluded", "included"):
        _screen(A, status)
    first = DL.get_decision_log(SID, limit=2, request=_as(OWNER))
    second = DL.get_decision_log(SID, limit=2, before=first["next_before"], request=_as(OWNER))
    assert [e["to_status"] for e in first["events"] + second["events"]] == ["included", "excluded", "included"]
    assert second["next_before"] is None


def test_a_vote_is_read_by_the_other_reviewer_once_settled(review):
    _two_seats()
    _vote(A, "included", "R-1111", ALICE)
    assert _said(A, ALICE) == [("reviewer_1", None, "included", "vote", "alice")]
    assert _said(A, BOB) == [], "Bob reads Alice's vote before voting"
    assert len(_said(A, OWNER)) == 1, "the owner without a seat arbitrates, and reads"
    _vote(A, "excluded", "R-2222", BOB, reason="wrong-outcome")
    assert [e[0] for e in _said(A, BOB)] == ["reviewer_2"], "an open disagreement shows neither the vote nor itself"
    DB.resolve_user_scenario_conflict(SID, A, "excluded", request=_as(OWNER))
    assert [e[0] for e in _said(A, BOB)][:2] == ["reviewer_1", "reviewer_2"]
    assert not [e for e in _log(who=BOB) if e["stage"] == "seat"], "a seat's code is the owner's to read"


def test_each_replaced_brief_is_kept(review):
    with review.cursor() as cur:
        for k in (1, 2):
            cur.execute("UPDATE scenario_settings SET evidence_brief_llm_json = %s::jsonb,"
                        " brief_generated_at = NOW() + make_interval(secs => %s) WHERE scenario_id = %s",
                        ('{"executive_summary": "v%d [%d]", "_corpus_n": %d}' % (k, A, k), k, SID))
        # A mark on the brief in place is no new version.
        cur.execute("UPDATE scenario_settings SET evidence_brief_llm_json = jsonb_set(evidence_brief_llm_json,"
                    " '{_analysis_moved}', 'true') WHERE scenario_id = %s", (SID,))
    versions = DL.list_brief_versions(SID)["versions"]
    assert [v["corpus_n"] for v in versions] == [1]
    # A paper it cited and that was excluded since is still in its reference list.
    _screen(A, "excluded")
    old = DL.get_brief_version(SID, versions[0]["id"])["brief"]
    assert old["executive_summary"] == "v1 [1]" and [r["id"] for r in old["references"]] == [A]
    assert _refused(DL.get_brief_version, SID, 0) == 404


# ── One person's decision ────────────────────────────────────────────────────

def test_a_decision_written_meanwhile_is_not_written_over(review):
    _screen(A, "included", who=ALICE)
    assert _refused(_screen, A, "excluded", who=BOB, expected="pending") == 409
    assert _link(review, A, "screening_status") == ("included",)
    _screen(A, "pending", who=ALICE, expected="included")
    _screen(A, "excluded", who=BOB, expected="pending")


def test_two_seated_reviewers_vote_and_one_person_does_not_decide(review):
    _two_seats()
    assert _refused(_screen, A, "included", who=ALICE) == 409
    _vote(A, "included", "R-1111", ALICE)
    assert _refused(_screen, A, "excluded") == 409, "the owner decided a record waiting for its second vote"
    _screen(B, "included")
    _vote(A, "included", "R-2222", BOB)
    _screen(A, "excluded", reason="other")
    assert _link(review, A, "screening_status") == ("excluded",), "the owner may correct a settled pair"


def test_a_record_read_in_full_is_corrected_there(review):
    _screen(A, "included")
    _ft(A, "excluded", None, OWNER, "wrong_outcome")
    assert _refused(_screen, A, "included") == 409
    _ft(A, "undecided", None, OWNER)
    _screen(A, "excluded")


# ── The double blind ─────────────────────────────────────────────────────────

def test_two_maybes_and_a_maybe_are_to_arbitrate(review):
    _two_seats()
    _vote(A, "pending", "R-1111", ALICE)
    assert _vote(A, "pending", "R-2222", BOB)["final_status"] == "conflict"
    _vote(B, "included", "R-1111", ALICE)
    _vote(B, "pending", "R-2222", BOB)
    # As two maybes were settled before.
    with review.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET reviewer_1_status = 'pending', reviewer_2_status = 'pending',"
                    " kappa_resolved = TRUE, kappa_final_status = 'pending' WHERE scenario_id = %s AND document_id = %s",
                    (SID, D))
    assert [c["id"] for c in DB.get_user_scenario_conflicts(SID, request=_as(OWNER))] == [A, B, D]
    k = DB.get_user_scenario_kappa(SID, request=_as(OWNER))
    assert (k["n_evaluated"], k["maybes"], k["open_conflicts"]) == (0, 3, 3)
    for d in (A, B, D):
        DB.resolve_user_scenario_conflict(SID, d, "included", request=_as(OWNER))
    k = DB.get_user_scenario_kappa(SID, request=_as(OWNER))
    assert (k["open_conflicts"], k["arbitrated"], k["arbitrated_by_a_voter"]) == (0, 3, 0)


def test_the_kappa_reads_the_first_votes(review):
    _two_seats()
    for d, one, two in ((A, "included", "excluded"), (B, "included", "included"), (D, "excluded", "excluded")):
        _vote(d, one, "R-1111", ALICE)
        _vote(d, two, "R-2222", BOB)
    before = DB.get_user_scenario_kappa(SID)
    assert _change(A, "included", "R-2222", BOB)["screening_status"] == "included"
    after = DB.get_user_scenario_kappa(SID)
    assert after["kappa"] == before["kappa"] < 1 and after["conflicts"] == 1
    assert after["open_conflicts"] == 0
    # A vote corrected before the other one came is still independent.
    _vote(E, "included", "R-1111", ALICE)
    _change(E, "excluded", "R-1111", ALICE)
    _vote(E, "excluded", "R-2222", BOB)
    assert DB.get_user_scenario_kappa(SID)["agreements"]["excluded"] == 2


def test_the_disagreements_and_both_votes_are_the_owners(review):
    _two_seats()
    _vote(A, "included", "R-1111", ALICE)
    _vote(A, "excluded", "R-2222", BOB)
    for read in (DB.get_user_scenario_conflicts, FT.get_fulltext_conflicts):
        assert _refused(read, SID, request=_as(ALICE)) == 403
        read(SID, request=_as(OWNER))
    assert _refused(SE.screening_decisions_export, SID, "csv", "codes", _as(ALICE)) == 403
    _read(OWNER)
    DB.resolve_user_scenario_conflict(SID, A, "included", request=_as(OWNER))
    _read(ALICE)


def test_the_corpus_list_carries_no_vote(review):
    """It gave reviewer 1's vote to every member, on a route no screen read it from."""
    from conftest import app_client
    _two_seats()
    _vote(A, "included", "R-1111", ALICE)
    rows = app_client().get(f"/user-scenarios/{SID}/corpus?limit=10", headers={"X-API-Key": "test-write-key"}).json()["articles"]
    assert len(rows) == 4 and not [k for r in rows for k in r if k.startswith("reviewer_")]


def test_an_exclusion_keeps_the_reviewers_reason(review):
    _two_seats()
    _vote(A, "excluded", "R-1111", ALICE)
    _vote(A, "excluded", "R-2222", BOB, reason="wrong-outcome")
    assert _link(review, A, "screening_reason") == ("wrong-outcome",)
    for d in (B, D):
        _vote(d, "included", "R-1111", ALICE, reason="not a reason to exclude")
        _vote(d, "excluded", "R-2222", BOB, reason="wrong-population")
    DB.resolve_user_scenario_conflict(SID, B, "excluded", "seen twice", request=_as(OWNER))
    DB.resolve_user_scenario_conflict(SID, D, "excluded", reason="other: retracted", request=_as(OWNER))
    assert _link(review, B, "screening_reason", "screening_notes") == ("wrong-population", "seen twice")
    assert _link(review, D, "screening_reason") == ("other: retracted",)


def test_a_reviewer_who_leaves_frees_the_seat_and_keeps_their_votes(review):
    _two_seats()
    _vote(A, "included", "R-2222", BOB)
    M.remove_scenario_member(SID, BOB, _as(OWNER))
    seats = DB.get_user_scenario_kappa(SID, request=_as(OWNER))["seats"]
    assert [(s["reviewer"], s["reviewer_code"], s["released"]) for s in seats] == [(1, "R-1111", False), (2, None, True)]
    assert DB.get_user_scenario_kappa(SID, request=_as(ALICE))["seats"] == []
    DB._bind_registered_seats()
    with C.engine.connect() as conn:
        assert not FT.one_reviewer(conn, SID), "the review fell back to one reviewer by itself"
        assert conn.execute(text("SELECT registered_by FROM scenario_reviewer WHERE scenario_id = :s"
                                 " AND reviewer_index = 2"), {"s": SID}).scalar() is None
    assert _refused(DB.register_user_scenario_reviewer, SID, "R-9999", request=_as(ALICE)) == 409
    assert DB.register_user_scenario_reviewer(SID, "R-3333", request=_as(CAROL))["reviewer"] == 2
    assert DB.get_user_scenario_my_decisions(SID, "R-3333", request=_as(CAROL))["total"] == 0
    assert _refused(_change, A, "excluded", "R-3333", CAROL) == 409
    left = DB.get_user_scenario_double_blind_queue(SID, "R-3333", request=_as(CAROL))
    assert A not in [a["id"] for a in left["articles"]]
    assert _link(review, A, "reviewer_2_status", "reviewer_2_by") == ("included", BOB)
    assert [e["to_status"] for e in _log() if e["stage"] == "seat"] == ["R-3333", None, "R-2222", "R-1111"]
    assert DB.release_user_scenario_seat(SID, 1, _as(OWNER))["released"]
    assert _refused(DB.release_user_scenario_seat, SID, 1, _as(OWNER)) == 404


def test_the_owner_corrects_what_two_full_text_votes_decided(review):
    _two_seats()
    for code, who in (("R-1111", ALICE), ("R-2222", BOB)):
        _vote(A, "included", code, who, reason="kept for its outcome")
    for code, who in (("R-1111", ALICE), ("R-2222", BOB)):
        _ft(A, "excluded", code, who, "wrong_outcome")
    assert FT.get_fulltext_conflicts(SID, request=_as(OWNER)) == []
    assert [r["id"] for r in FT.get_fulltext_conflicts(SID, agreed=True, request=_as(OWNER))] == [A]
    kappa = FT.get_fulltext_kappa(SID)["agreements"]
    FT.resolve_fulltext_conflict(SID, A, "included", arbitrator_notes="the outcome is in the appendix", request=_as(OWNER))
    assert _link(review, A, "screening_status") == ("included",)
    FT.resolve_fulltext_conflict(SID, A, "excluded", reason="wrong_design", request=_as(OWNER))
    FT.resolve_fulltext_conflict(SID, A, "included", request=_as(OWNER))
    assert _link(review, A, "screening_status", "screened_by") == ("included", BOB), "the first stage's decision comes back"
    assert FT.get_fulltext_kappa(SID)["agreements"] == kappa
    told = [(e[1], e[2], e[3]) for e in _said(A) if e[0] == "full_text"]
    assert told == [(None, "excluded", "full_text"), ("excluded", "included", "correction"),
                    ("included", "excluded", "correction"), ("excluded", "included", "correction")]


# ── The export and the merge of duplicates ───────────────────────────────────

def test_the_workbook_carries_the_journal_with_coded_reviewers(review):
    import openpyxl
    _two_seats()
    _vote(A, "included", "R-1111", ALICE)
    _vote(A, "excluded", "R-2222", BOB)
    DB.resolve_user_scenario_conflict(SID, A, "included", request=_as(OWNER))
    from conftest import app_client
    blob = app_client().get(f"/user-scenarios/{SID}/screening-decisions/export?format=xlsx",
                            headers={"X-API-Key": "test-write-key"}).content
    rows = list(openpyxl.load_workbook(io.BytesIO(blob))["History"].values)
    assert rows[0] == SE.HISTORY_COLUMNS
    assert [(r[2], r[4], r[8]) for r in rows[-3:]] == [
        ("title and abstract vote", "included", "double blind"),
        ("title and abstract vote", "excluded", "double blind"),
        ("title and abstract decision", "included", "arbitration")]
    everything = " ".join(str(c) for r in rows for c in r)
    assert not [w for w in ("alice", "bob", "R-1111", "R-2222", ALICE) if w in everything]


def _same_work(conn, one, other):
    with conn.cursor() as cur:
        cur.execute("UPDATE literature_document SET title = 'One and the same long title of a paper', doi = NULL"
                    " WHERE id = ANY(%s)", ([one, other],))


def test_a_merge_carries_the_whole_decision_and_its_full_text_votes(review):
    _two_seats()
    for code, who in (("R-1111", ALICE), ("R-2222", BOB)):
        _vote(B, "included", code, who)
    _ft(B, "included", "R-1111", ALICE)
    _same_work(review, A, B)
    assert S._dedup_scenario_links(SID) == 1
    assert _link(review, A, "screening_status", "reviewer_1_by", "reviewer_2_by", "reviewer_1_first_status") == \
        ("included", ALICE, BOB, "included")
    with C.engine.connect() as conn:
        assert FT.has_fulltext_votes(conn, SID, A)
    assert [e[0] for e in _said(A)][:3] == ["reviewer_1", "reviewer_2", "decision"], "its history did not follow"


def test_two_records_judged_differently_stay_two(review):
    _screen(A, "included")
    _screen(B, "excluded", reason="wrong-outcome")
    _same_work(review, A, B)
    assert S._dedup_scenario_links(SID) == 0
    assert (_link(review, A, "screening_status"), _link(review, B, "screening_status")) == (("included",), ("excluded",))


def test_a_rule_about_one_record_says_nothing_of_the_other(review):
    from api import bulk_screening as BS
    with C.engine.begin() as conn:
        BS.exclude_batch(conn, SID, 77, [B], "no abstract", OWNER)
    _screen(A, "included")
    _same_work(review, A, B)
    assert S._dedup_scenario_links(SID) == 1
    assert _link(review, A, "screening_status") == ("included",)


def test_an_import_does_not_write_over_a_full_text_decision(review):
    from api import review_import as RI
    _screen(A, "included")
    _ft(A, "included", None, OWNER)
    rec = {"title": f"Paper {A}", "decision": "excluded", "id": None}
    from conftest import patch_app  # noqa: F401
    plan = [r for r in RI.plan_import(SID, [rec], True, False) if r["id"] == A]
    assert not plan or plan[0]["action"] == "conflict"
