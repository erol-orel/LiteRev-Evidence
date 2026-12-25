"""The eligibility pre-screen (api/eligibility.py, api/bulk_screening.py, 10 December 2026).

The creation wizard asks a review's criteria: a period, languages, study designs. Each record
is checked against them with no model and no cost, over what every record already carries
(its year, its language, its design), and the pre-screen SUGGESTS. Pinned here:

- three checks, each "pass", "fail" or "unknown", written once in SQL, and one verdict over
  them: "fails" when one fails, "uncertain" when one cannot be read, else "meets"; a criterion
  the review left open is not checked, and a review without criteria has no verdict;
- an unknown is never a failure: a record whose year, language or design nobody stated stays
  for the reviewer;
- the corpus carries each record's verdict, and `eligibility=<check>` lists the records that
  fail that check, the very records its bulk exclusion counts and excludes;
- the pre-screen counts the records still to decide, all of them and those in the queue, by
  verdict and by check;
- the bulk exclusion of a criterion records it for PRISMA with its values, never touches a
  reviewer's decision, waits for the languages to be classified when it is the language, and
  is refused for a criterion the review did not set.
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("fastapi")

import main  # noqa: F401
from api import bulk_screening as B
from api import eligibility as E
from api import scenario_store as SS
from api.study_design import classify
from conftest import WRITE_HEADERS as KEY, app_client as _client, patch_app

SID = "usr-prescreen"
BARE = "usr-prescreen-bare"
CRITERIA = {"year_min": 2015, "year_max": 2024, "languages": ["en"], "study_designs": ["rct", "cohort"]}
ABS = ("We conducted a study of poultry workers between 2019 and 2021. Antibodies against H5 "
       "were measured in serum samples, and the association with exposure was assessed.")


# ── Pure ──────────────────────────────────────────────────────────────────────
def test_a_criterion_left_open_is_not_checked():
    assert E.eligibility_checks_sql(None) == ({}, {})
    assert E.eligibility_checks_sql({"year_min": None, "languages": [], "study_designs": []}) == ({}, {})
    checks, params = E.eligibility_checks_sql({"year_min": 2015})
    assert list(checks) == ["period"] and params == {"el_year_min": 2015}
    checks, params = E.eligibility_checks_sql(CRITERIA)
    assert list(checks) == ["period", "language", "design"]
    assert params["el_languages"] == ["en", "?"] and params["el_designs"] == ["rct", "cohort", "not_stated"]


def test_one_verdict_over_the_checks_and_an_unknown_is_never_a_failure():
    v = E.eligibility_verdict
    assert v({}) is None and v({"period": None}) is None
    assert v({"period": "pass", "language": "pass"}) == "meets"
    assert v({"period": "pass", "language": "unknown"}) == "uncertain"
    assert v({"period": "fail", "language": "unknown"}) == "fails"
    assert E.record_eligibility({"el_period": "pass"}, ()) is None, "no criteria, no verdict"
    assert E.record_eligibility({"el_period": "fail", "el_design": "unknown", "el_design_key": "not_stated"},
                                ("period", "design")) == {
        "verdict": "fails", "checks": {"period": "fail", "design": "unknown"}, "design": "not_stated"}


def test_prisma_records_the_criterion_with_its_values():
    assert E.eligibility_phrase(CRITERIA, "period") == "2015-2024"
    assert E.eligibility_phrase({"year_min": 2015}, "period") == "from 2015"
    assert E.eligibility_phrase({"year_max": 2024}, "period") == "until 2024"
    assert E.eligibility_phrase(CRITERIA, "language") == "en"
    assert E.eligibility_phrase(CRITERIA, "design") == "Randomized controlled trial, Cohort study"
    assert E.eligibility_phrase(CRITERIA, "journal") == "" and E.eligibility_phrase(None, "period") == ""
    assert B.bulk_criteria(None, None, None, None, "period") == ["eligibility_period"]
    assert B.bulk_reason(["eligibility_period"], None, "any", CRITERIA) == "Outside the review's period: 2015-2024"
    assert B.bulk_reason(["no_abstract", "eligibility_language"], None, "any", CRITERIA) == \
        "No abstract; Language not among the review's languages: en"
    # Beside a criterion of the review, a concept only narrows it.
    assert B.bulk_criteria(None, None, None, [("pathogen", "H5N1")], "design") == ["eligibility_design"]


# ── With a database ──────────────────────────────────────────────────────────
HIGH, LOW = 0.95, 0.05
#: id: (year, language_iso, design, similarity, status)
DOCS = {
    982001: (2020, "en", "Randomized controlled trial", HIGH, None),   # meets
    982002: (2010, "en", "Cohort study", HIGH, None),                  # fails: period
    982003: (2020, "fr", "Cohort study", HIGH, None),                  # fails: language
    982004: (2020, "en", "Case report", LOW, None),                    # fails: design
    982005: (None, "en", "Randomized controlled trial", HIGH, None),   # uncertain: period
    982006: (2020, None, None, LOW, None),                             # uncertain: language, design
    982007: (2008, "de", "Case report", HIGH, "included"),             # decided: kept
    982008: (2012, "en", "Cohort study", LOW, "excluded"),             # decided: kept
}


@pytest.fixture()
def seeded(db_conn, monkeypatch, engine):
    patch_app(monkeypatch, "_maybe_autorerank", lambda sid: False)
    patch_app(monkeypatch, "maybe_classify_languages", lambda sid: True)
    patch_app(monkeypatch, "schedule_retrain", lambda sid: True)
    with db_conn.cursor() as cur:
        _clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, eligibility)"
                    " VALUES (%s, 'Pre-screen', 'avian influenza', 'boolean', '{}', %s::jsonb),"
                    " (%s, 'No criteria', 'avian influenza', 'boolean', '{}', NULL)",
                    (SID, json.dumps(CRITERIA), BARE))
        for doc_id, (year, iso, design, sim, status) in DOCS.items():
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context,"
                        " year, language_iso, language_source, study_design)"
                        " VALUES (%s, %s, %s, 'pubmed', 'literev', %s, %s, %s, %s)",
                        (doc_id, f"Record {doc_id}", ABS, year, iso, "source" if iso else "none", design))
            for sid in (SID, BARE):
                cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score,"
                            " screening_status) VALUES (%s, %s, %s, %s)", (sid, doc_id, sim, status))
    yield db_conn
    with db_conn.cursor() as cur:
        _clean(cur)


def _clean(cur) -> None:
    for sid in (SID, BARE):
        for table in ("screening_bulk_prior", "screening_bulk_action", "article_scenarios",
                      "scenario_settings"):
            cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
    cur.execute("DELETE FROM literature_document WHERE id BETWEEN 982000 AND 982099")


def _status(conn, doc_id: int):
    with conn.cursor() as cur:
        cur.execute("SELECT screening_status, screening_reason FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = %s", (SID, doc_id))
        return cur.fetchone()


def test_the_seeded_designs_are_what_the_vocabulary_reads():
    assert {classify(d[2]) for d in DOCS.values()} == {"rct", "cohort", "case_report", "not_stated"}
    assert HIGH >= SS.DEFAULT_SIMILARITY_THRESHOLD > LOW


def test_each_record_carries_its_verdict(seeded):
    body = _client().get(f"/user-scenarios/{SID}/corpus?limit=50").json()
    got = {a["id"]: a["eligibility"] for a in body["articles"]}
    assert got[982001] == {"verdict": "meets", "design": "rct",
                           "checks": {"period": "pass", "language": "pass", "design": "pass"}}
    assert got[982002]["verdict"] == "fails" and got[982002]["checks"]["period"] == "fail"
    assert got[982003]["checks"]["language"] == "fail"
    assert got[982004]["checks"]["design"] == "fail" and got[982004]["design"] == "case_report"
    assert got[982005] == {"verdict": "uncertain", "design": "rct",
                           "checks": {"period": "unknown", "language": "pass", "design": "pass"}}
    assert got[982006]["verdict"] == "uncertain"
    assert got[982006]["checks"] == {"period": "pass", "language": "unknown", "design": "unknown"}
    # A review created without criteria: no verdict at all.
    bare = _client().get(f"/user-scenarios/{BARE}/corpus?limit=50").json()["articles"]
    assert {a["eligibility"] for a in bare} == {None}


def test_the_list_of_a_failed_check_is_what_its_exclusion_reaches(seeded):
    c = _client()

    def ids(check: str) -> set[int]:
        body = c.get(f"/user-scenarios/{SID}/corpus?eligibility={check}&limit=50").json()
        assert body["filtered_total"] == len(body["articles"])
        return {a["id"] for a in body["articles"]}

    assert ids("period") == {982002, 982007, 982008}
    assert ids("language") == {982003, 982007}
    assert ids("design") == {982004, 982007}
    assert c.get(f"/user-scenarios/{SID}/corpus?eligibility=journal").status_code == 422
    assert c.get(f"/user-scenarios/{BARE}/corpus?eligibility=period").status_code == 422
    preview = c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?eligibility=period").json()
    assert preview["matching"] == 3 and preview["excludable"] == 1
    assert (preview["kept_included"], preview["already_excluded"]) == (1, 1)
    assert preview["criteria"] == ["eligibility_period"] and preview["ready"] is True
    assert preview["reason"] == "Outside the review's period: 2015-2024"


def test_the_pre_screen_counts_what_is_left_to_decide(seeded):
    body = _client().get(f"/user-scenarios/{SID}/eligibility-prescreen").json()
    assert body["criteria"] == CRITERIA and body["checks"] == ["period", "language", "design"]
    u = body["undecided"]
    assert (u["total"], u["meets"], u["fails"], u["uncertain"]) == (6, 1, 3, 2)
    assert u["by_check"] == {"period": {"fail": 1, "unknown": 1}, "language": {"fail": 1, "unknown": 1},
                             "design": {"fail": 1, "unknown": 1}}
    # The queue: above the threshold and undecided.
    q = body["queue"]
    assert (q["total"], q["meets"], q["fails"], q["uncertain"]) == (4, 1, 2, 1)
    assert q["by_check"]["design"] == {"fail": 0, "unknown": 0}
    assert body["languages_pending"] == 0
    bare = _client().get(f"/user-scenarios/{BARE}/eligibility-prescreen").json()
    assert bare == {"scenario_id": BARE, "criteria": None, "checks": []}


def test_excluding_the_records_that_fail_a_criterion_keeps_every_decision(seeded):
    conn = seeded
    c = _client()
    r = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY,
               json={"eligibility": "language", "expected": 1})
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["excluded"] == 1 and done["criteria"] == ["eligibility_language"]
    assert _status(conn, 982003) == ("excluded", "Language not among the review's languages: en")
    assert _status(conn, 982007) == ("included", None), "a reviewer's decision is kept"
    assert _status(conn, 982006) == (None, None), "an unknown language is never a failure"
    # PRISMA: removed before screening, by an automation tool (the detected language).
    ta = c.get(f"/user-scenarios/{SID}/prisma").json()["title_abstract"]
    assert {"reason": "Language not among the review's languages: en", "articles": 1,
            "automation": True} in ta["removed_by_rule_reasons"]
    assert ta["removed_by_automation_rules"] == 1
    listed = c.get(f"/user-scenarios/{SID}/bulk-exclusions").json()["actions"]
    assert listed[0]["criteria"] == ["eligibility_language"]
    undo = c.post(f"/user-scenarios/{SID}/bulk-exclusions/{done['batch_id']}/undo", headers=KEY)
    assert undo.status_code == 200 and undo.json()["restored"] == 1
    assert _status(conn, 982003) == (None, None)


def test_a_criterion_the_review_did_not_set_is_refused(seeded):
    c = _client()
    r = c.post(f"/user-scenarios/{BARE}/bulk-exclusions", headers=KEY, json={"eligibility": "period"})
    assert r.status_code == 422
    assert c.get(f"/user-scenarios/{BARE}/bulk-exclusions/preview?eligibility=period").status_code == 422
    assert c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?eligibility=journal").status_code == 422


def test_the_language_criterion_waits_for_the_languages_to_be_known(seeded):
    conn = seeded
    with conn.cursor() as cur:
        cur.execute("UPDATE literature_document SET language_source = NULL WHERE id = 982006")
    c = _client()
    preview = c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?eligibility=language").json()
    assert preview["ready"] is False and preview["blocked"] == "languages_pending"
    r = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY, json={"eligibility": "language"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "bulk_languages_pending"
    # The period does not wait.
    assert c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?eligibility=period").json()["ready"] is True
    assert c.get(f"/user-scenarios/{SID}/eligibility-prescreen").json()["languages_pending"] == 1
