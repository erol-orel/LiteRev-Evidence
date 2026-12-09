"""A review extracts either with the One Health template or with the common study card.

The structured extraction (api/extraction.py) was written for one group's reviews: the T2.4 /
T4.5 One Health template, five covariate sheets, its codebook and its coverage cards. On
9 December 2026 the owner asked that it stay theirs and that every new user's review extract
only what any review wants (its PICO, its study design, its main finding) and, for the rest,
its own grid. So a review carries a profile (api/scenario_store.py, PROFILES), fixed when it is
created, by the key that creates it:

- the master key (the group works with it), and a key the admin panel gives `one_health`,
  create One Health reviews; any other key creates generic ones;
- a review made before the profiles (NULL) is One Health: nothing it holds changes;
- a duplicate is a review its caller creates: the caller's profile, not the original's;
- a generic review never pays for the One Health extraction, whoever asks (the button, the
  pipeline, a resume), and its register, brief and assistant never read it;
- the admin panel switches a review either way, and deletes nothing.
"""
from __future__ import annotations

import hashlib
import inspect

import pytest

from api import scenario_store as SS
from api.core import Caller

MASTER_CALLER = Caller("master")


# ── Pure ─────────────────────────────────────────────────────────────────────

def test_a_review_made_before_the_profiles_is_one_health():
    assert SS.normalise_profile(None) == SS.PROFILE_ONE_HEALTH
    assert SS.normalise_profile("") == SS.PROFILE_ONE_HEALTH
    assert SS.normalise_profile("nonsense") == SS.PROFILE_ONE_HEALTH
    assert SS.normalise_profile("GENERIC") == SS.PROFILE_GENERIC


def test_the_key_that_creates_a_review_decides_its_profile():
    assert SS.new_scenario_profile(MASTER_CALLER) == SS.PROFILE_ONE_HEALTH
    assert SS.new_scenario_profile(Caller("user", "u1", "Ula")) == SS.PROFILE_GENERIC
    assert SS.new_scenario_profile(Caller("user", "u2", "Ivo", previews=("one_health",))) == SS.PROFILE_ONE_HEALTH
    # Another preview gives no One Health.
    assert SS.new_scenario_profile(Caller("user", "u3", "Eva", previews=("review_steps",))) == SS.PROFILE_GENERIC


def test_the_one_health_capability_follows_the_profile_not_the_kind():
    assert SS.CAP_ONE_HEALTH in SS.scenario_capabilities("review", None)
    assert SS.CAP_ONE_HEALTH in SS.scenario_capabilities("predictive", "one_health")
    assert SS.scenario_capabilities("review", "generic") == []
    assert SS.scenario_capabilities("predictive", "generic") == sorted(SS.capabilities_for("predictive"))


def test_a_generic_review_starts_no_one_health_extraction_and_records_nothing(monkeypatch):
    from api import extraction as X
    monkeypatch.setattr(X, "is_one_health", lambda sid, conn=None: False)

    def _never(*a, **k):
        raise AssertionError("a generic review recorded a One Health request")
    monkeypatch.setattr(X, "_record_request", _never)
    monkeypatch.setattr(X, "_store_request", _never)
    for persist in (None, "new", "pipeline", "resume"):
        out = X.start_extraction("usr-generic", "measles", 0, persist=persist)
        assert out["status"] == "not_in_profile"
        assert out["message"]


def test_the_pipeline_brief_and_assistant_ask_the_profile_first():
    from api import assistant, evidence, pipeline
    step = inspect.getsource(pipeline)
    i = step.index("_one_health = is_one_health(scenario_id)")
    assert i < step.index("_ex_out = start_extraction(scenario_id"), "the pipeline asks the profile before it starts"
    assert "if is_one_health(scenario_id) else \"\"" in inspect.getsource(evidence)
    assert ("if state_profile(scenario_id, state) == PROFILE_ONE_HEALTH else \"\""
            in inspect.getsource(assistant._scenario_digest_blocks))


# ── With a database ──────────────────────────────────────────────────────────

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient

import main
from api import core as C
from api import scenarios as SC

MASTER = "test-write-key"
ADMIN = "q" * 48
U_KEY, OH_KEY = "lrk_" + "G" * 43, "lrk_" + "H" * 43
U, OH = "usk-prof-generic", "usk-prof-onehealth"
QUERY = "profile-test hantavirus AND rodents"
DOC = 987411


def _forget(cur) -> None:
    cur.execute("SELECT id FROM user_scenarios WHERE query LIKE 'profile-test %' OR id LIKE 'usr-proftest-%'")
    for (sid,) in cur.fetchall():
        for table in ("article_scenarios", "scenario_settings"):
            cur.execute(f"DELETE FROM {table} WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        SC._user_scenario_pipeline_jobs.pop(sid, None)
        SC._user_scenario_populate_jobs.pop(sid, None)
    cur.execute("DELETE FROM api_users WHERE id LIKE 'usk-prof-%'")
    cur.execute("DELETE FROM literature_document WHERE id = %s", (DOC,))


@pytest.fixture
def gate(db_conn, monkeypatch):
    main._ensure_user_scenarios_table()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    monkeypatch.setattr(C, "ADMIN_API_KEY", ADMIN)
    C.forget_access_cache()
    C.user_key_failures.clear()
    C.admin_failures.clear()
    with db_conn.cursor() as cur:
        _forget(cur)
        for uid, name, key, previews in ((U, "Gil", U_KEY, []), (OH, "Ines", OH_KEY, ["one_health"])):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix, previews) VALUES (%s, %s, %s, %s, %s)",
                        (uid, name, hashlib.sha256(key.encode()).hexdigest(), key[:10], previews))
    yield TestClient(main.app)
    with db_conn.cursor() as cur:
        _forget(cur)
    C.forget_access_cache()


def _create(client, key: str, name: str) -> str:
    body = {"name": name, "query": QUERY, "mode": "boolean", "filters": {}, "result_count": 0,
            "pinned": False, "search_strategy": {"general": QUERY, "pubmed": QUERY}}
    r = client.post("/user-scenarios?lang=en", headers={"X-API-Key": key}, json=body)
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def _profile_in_db(conn, sid: str):
    with conn.cursor() as cur:
        cur.execute("SELECT extraction_profile FROM user_scenarios WHERE id = %s", (sid,))
        return cur.fetchone()[0]


def _detail(client, key: str, sid: str) -> dict:
    r = client.get(f"/user-scenarios/{sid}/detail?lang=en", headers={"X-API-Key": key})
    assert r.status_code == 200, r.text
    return r.json()


def test_each_key_creates_its_own_profile_and_the_detail_says_it(gate, db_conn):
    by_master = _create(gate, MASTER, "Master's")
    by_user = _create(gate, U_KEY, "Gil's")
    by_kept = _create(gate, OH_KEY, "Ines's")
    assert _profile_in_db(db_conn, by_master) == "one_health"
    assert _profile_in_db(db_conn, by_user) == "generic"
    assert _profile_in_db(db_conn, by_kept) == "one_health"
    d = _detail(gate, U_KEY, by_user)
    assert d["extraction_profile"] == "generic" and "one_health" not in d["capabilities"]
    d = _detail(gate, MASTER, by_master)
    assert d["extraction_profile"] == "one_health" and "one_health" in d["capabilities"]


def test_a_review_made_before_the_profiles_keeps_the_template(gate, db_conn):
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query, owner_user_id) VALUES "
                    "('usr-proftest-old', 'old', 'profile-test old', %s)", (U,))
    assert _profile_in_db(db_conn, "usr-proftest-old") is None
    assert SS.scenario_profile("usr-proftest-old") == "one_health"
    assert _detail(gate, U_KEY, "usr-proftest-old")["extraction_profile"] == "one_health"


def test_a_duplicate_takes_the_profile_of_the_key_that_makes_it(gate, db_conn):
    src = _create(gate, U_KEY, "Gil's original")
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET extraction_profile = 'one_health', populate_status = 'done' "
                    "WHERE id = %s", (src,))
    r = gate.post(f"/user-scenarios/{src}/duplicate?lang=en", headers={"X-API-Key": U_KEY}, json={})
    assert r.status_code == 201, r.text
    assert _profile_in_db(db_conn, r.json()["id"]) == "generic"


def test_the_button_of_a_generic_review_is_refused_before_anything_is_written(gate, db_conn, monkeypatch):
    from api import extraction as X
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")

    def _never(*a, **k):
        raise AssertionError("a generic review's articles were touched")
    monkeypatch.setattr(X, "reset_given_up", _never)
    sid = _create(gate, U_KEY, "Gil's review")
    r = gate.post(f"/user-scenarios/{sid}/extraction/run?retry_given_up=true", headers={"X-API-Key": U_KEY})
    assert r.status_code == 409, r.text
    assert "One Health" in r.text


def test_a_request_left_on_a_review_switched_to_generic_is_dropped(gate, db_conn, monkeypatch):
    from api import extraction as X
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    sid = _create(gate, MASTER, "Switched")
    with db_conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET extraction_profile = 'generic' WHERE id = %s", (sid,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, extraction_request) VALUES "
                    "(%s, '{\"req\": {}, \"mode\": \"pipeline\"}'::jsonb) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET extraction_request = EXCLUDED.extraction_request",
                    (sid,))
    out = X.resume_requested_extractions(force=True)
    assert out["cleared"] >= 1 and out["started"] == 0
    with db_conn.cursor() as cur:
        cur.execute("SELECT extraction_request FROM scenario_settings WHERE scenario_id = %s", (sid,))
        assert cur.fetchone()[0] is None


def test_the_admin_panel_switches_a_review_and_lists_its_profile(gate, db_conn):
    sid = _create(gate, U_KEY, "Gil's to switch")
    admin = {"X-Admin-Key": ADMIN}
    listed = {s["id"]: s for s in gate.get("/admin/scenario-owners", headers=admin).json()["scenarios"]}
    assert listed[sid]["extraction_profile"] == "generic"
    r = gate.put(f"/admin/scenario-profiles/{sid}", headers=admin, json={"profile": "one_health"})
    assert r.status_code == 200, r.text
    assert _profile_in_db(db_conn, sid) == "one_health"
    assert _detail(gate, U_KEY, sid)["extraction_profile"] == "one_health"
    assert gate.put(f"/admin/scenario-profiles/{sid}", headers=admin, json={"profile": "other"}).status_code == 422
    assert gate.put("/admin/scenario-profiles/usr-proftest-none", headers=admin,
                    json={"profile": "generic"}).status_code == 404
    # The master key is not the admin key: the switch is the admin panel's.
    assert gate.put(f"/admin/scenario-profiles/{sid}", headers={"X-API-Key": MASTER},
                    json={"profile": "generic"}).status_code in (401, 403, 404)


def _with_a_paper_read_by_another_review(conn, sid: str) -> None:
    """One relevant article that carries a One Health extraction made for another review: the
    articles are shared, and a generic review must not report that reading as its own."""
    with conn.cursor() as cur:
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, project_context, extraction_json) "
                    "VALUES (%s, 'Hantavirus in rodents', 'Seroprevalence of hantavirus antibodies in wild rodents trapped across Lombardy.', 'test', 'literev', "
                    "'{\"source\": \"abstract\", \"ref\": {\"location\": \"Lombardy, Italy\", \"study_start\": \"2020\"}, "
                    "\"coverage\": {\"animal_host\": true}, \"observations\": []}'::jsonb) ON CONFLICT DO NOTHING", (DOC,))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES (%s, %s, 0.95) ON CONFLICT DO NOTHING", (sid, DOC))


def test_a_generic_register_leaves_the_template_out(gate, db_conn):
    from api.variables_of_interest import OF_EXTRACTED, STANDARD, variables_of_interest
    generic = _create(gate, U_KEY, "Gil's register")
    kept = _create(gate, MASTER, "Master's register")
    for sid in (generic, kept):
        _with_a_paper_read_by_another_review(db_conn, sid)
    g = variables_of_interest(generic)
    assert g["extraction_profile"] == "generic"
    assert g["n_extracted"] == 0 and g["coverage_keys"] == []
    template_keys = {v["key"] for v in STANDARD if v["denominator_of"] == OF_EXTRACTED}
    assert template_keys and not template_keys & {v["key"] for v in g["variables"]}
    k = variables_of_interest(kept)
    assert k["extraction_profile"] == "one_health" and k["n_extracted"] == 1
    assert template_keys <= {v["key"] for v in k["variables"]}


def test_the_assistant_of_a_generic_review_reads_no_one_health_digest(gate, db_conn, monkeypatch):
    """The profile comes with the state of the corpus, in the same statement: no extra read,
    and switching it is another key of the digest cache."""
    from api import assistant, extraction
    from api.digest import _DIGEST_CACHE, corpus_state
    generic = _create(gate, U_KEY, "Gil's questions")
    kept = _create(gate, MASTER, "Master's questions")
    for sid in (generic, kept):
        _with_a_paper_read_by_another_review(db_conn, sid)
    assert corpus_state(generic)[-1] == "generic" and corpus_state(kept)[-1] == "one_health"
    _DIGEST_CACHE.clear()
    read: list[str] = []
    real = extraction.extraction_digest

    def _spy(sid, *a, **k):
        read.append(sid)
        return real(sid, *a, **k)
    monkeypatch.setattr(extraction, "extraction_digest", _spy)
    assistant._scenario_digest_blocks(generic, 0.45)
    assistant._scenario_digest_blocks(kept, 0.45)
    assert read == [kept]


def test_a_generic_review_is_never_told_its_template_extraction_is_missing(gate, db_conn):
    from api.outputs import NOT_APPLICABLE, scenario_outputs
    generic = _create(gate, U_KEY, "Gil's outputs")
    kept = _create(gate, MASTER, "Master's outputs")
    for sid in (generic, kept):
        _with_a_paper_read_by_another_review(db_conn, sid)
    states = {o["key"]: o["state"] for o in scenario_outputs(generic)["outputs"]}
    assert states["extraction"] == NOT_APPLICABLE and states["place"] == NOT_APPLICABLE
    assert states["pico"] != NOT_APPLICABLE
    states = {o["key"]: o["state"] for o in scenario_outputs(kept)["outputs"]}
    assert states["extraction"] != NOT_APPLICABLE and states["place"] != NOT_APPLICABLE
