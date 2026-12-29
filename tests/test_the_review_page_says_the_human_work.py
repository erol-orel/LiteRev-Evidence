"""The review page says what only a person can do (lot 9 of the reviewer audit, December 2026).

The steps said "Done" as soon as the machine had produced their outputs: the disagreements of
the double blind and the extracted values nobody had checked were said nowhere. `GET .../outputs`
now carries them under `human`. The eligibility criteria the creation wizard asked could never be
read or corrected again: the review's page shows them and `PATCH /user-scenarios/{id}` takes them,
dated in the review's journal. And the pipeline's steps have a name in both languages.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

import main
from api import outputs as O
from api.eligibility import eligibility_text
from api.extraction_review import observation_keys
from api.scenario_store import STEP_ORDER

ROOT = Path(__file__).resolve().parents[1]
SID = "usr-lot9-human"
DOCS = (99610001, 99610002, 99610003)
OBS = [{"sheet": "s1", "covariate": f"c{i}", "quote": f"quote {i}"} for i in range(3)]
KEY = {"X-API-Key": "test-write-key"}


@pytest.fixture
def review(db_conn, engine, monkeypatch):
    monkeypatch.setattr("api.core.WRITE_API_KEY", KEY["X-API-Key"])

    def wipe(cur):
        for table in ("extraction_review", "screening_event", "article_scenarios", "scenario_settings"):
            cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))

    with db_conn.cursor() as cur:
        wipe(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, kind, extraction_profile) "
                    "VALUES (%s, 'Human', 'avian influenza', 'boolean', %s, FALSE, 'review', 'one_health')",
                    (SID, json.dumps({"projectContext": "literev", "year_min": 2000})))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45)", (SID,))
        for doc, score in zip(DOCS, (0.9, 0.8, 0.1), strict=True):
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, is_duplicate, project_context, "
                        "extraction_json) VALUES (%s, 'T', %s, 'pubmed', FALSE, 'literev', %s)",
                        (doc, "A cohort study of exposure at live bird markets, by stall and by month. " * 2,
                         json.dumps({"observations": OBS})))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) VALUES (%s, %s, %s)",
                        (SID, doc, score))
    yield db_conn
    with db_conn.cursor() as cur:
        wipe(cur)


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


def test_the_outputs_say_what_is_left_to_a_person(review):
    # Two relevant articles of three observations; the third is below the threshold.
    assert O.scenario_outputs(SID)["human"] == {"open_conflicts": 0, "observations": 6, "checked": 0}
    keys = observation_keys(OBS)
    with review.cursor() as cur:
        # Two reviewers on one observation make one; a decision on an observation that a new
        # extraction no longer holds, and one below the threshold, make none.
        for doc, key, who in ((DOCS[0], keys[0], "R-1"), (DOCS[0], keys[0], "R-2"), (DOCS[1], keys[2], "R-1"),
                              (DOCS[1], "gone", "R-1"), (DOCS[2], keys[0], "R-1")):
            cur.execute("INSERT INTO extraction_review (scenario_id, document_id, obs_key, reviewer, status) "
                        "VALUES (%s, %s, %s, %s, 'accepted')", (SID, doc, key, who))
        cur.execute("UPDATE article_scenarios SET reviewer_1_status = 'included', reviewer_2_status = 'excluded' "
                    "WHERE scenario_id = %s AND document_id = %s", (SID, DOCS[0]))
    assert O.scenario_outputs(SID)["human"] == {"open_conflicts": 1, "observations": 6, "checked": 2}
    # The common extraction has no observation to check.
    with review.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET extraction_profile = 'generic' WHERE id = %s", (SID,))
    assert O.scenario_outputs(SID)["human"] == {"open_conflicts": 1, "observations": 0, "checked": 0}


def test_the_human_tasks_that_cannot_be_read_cost_the_outputs_nothing(review, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no")
    monkeypatch.setattr(O, "human_work", boom)
    out = O.scenario_outputs(SID)
    assert out["human"] is None and out["outputs"] and not out["errors"]


def test_the_criteria_are_shown_corrected_and_dated(review):
    client = _client()
    url = f"/user-scenarios/{SID}"
    assert client.get(f"{url}/detail", headers=KEY).json()["eligibility"] is None
    asked = {"year_min": 2010, "year_max": 2020, "languages": ["fr", "en", "zz"], "study_designs": ["cohort"]}
    kept = {"year_min": 2010, "year_max": 2020, "languages": ["en", "fr"], "study_designs": ["cohort"]}
    r = client.patch(url, json={"eligibility": asked}, headers=KEY)
    assert r.status_code == 200, r.text
    detail = client.get(f"{url}/detail", headers=KEY).json()
    assert detail["eligibility"] == kept
    # The period bounds the next search; the other filters are left as they were.
    assert detail["filters"] == {"projectContext": "literev", "year_min": 2010, "year_max": 2020}
    # Saved again as they are, or another field patched: nothing is dated.
    client.patch(url, json={"eligibility": asked}, headers=KEY)
    client.patch(url, json={"name": "Renamed"}, headers=KEY)
    assert client.get(f"{url}/detail", headers=KEY).json()["eligibility"] == kept
    client.patch(url, json={"eligibility": None}, headers=KEY)
    detail = client.get(f"{url}/detail", headers=KEY).json()
    assert detail["eligibility"] is None and detail["filters"] == {"projectContext": "literev"}
    said = "2010 to 2020 · en, fr · cohort"
    events = client.get(f"{url}/decision-log", headers=KEY).json()["events"]
    assert [(e["stage"], e["from_status"], e["to_status"]) for e in events] == [
        ("criteria", said, None), ("criteria", None, said)]


def test_the_criteria_on_one_line():
    assert eligibility_text(None) is None
    assert eligibility_text({"year_min": None, "year_max": 2020, "languages": [], "study_designs": []}) == "... to 2020"


def test_every_step_of_the_pipeline_has_a_name_in_both_languages():
    front = ROOT / "frontend" / "src"
    listed = re.search(r"PIPELINE_STEPS = \[(.*?)\]", (front / "lib" / "pipelineStep.ts").read_text(encoding="utf-8"), re.S)
    assert tuple(re.findall(r'"(\w+)"', listed.group(1))) == STEP_ORDER
    for lang in ("fr", "en"):
        src = (front / "i18n" / "locales" / f"{lang}.ts").read_text(encoding="utf-8")
        names = re.search(r"  pipelineStep: \{.*?names: \{(.*?)\n    \}", src, re.S).group(1)
        missing = {*STEP_ORDER, "local", "federation", "scoring"} - set(re.findall(r"(\w+): \"", names))
        assert not missing, f"{lang}: {missing}"
