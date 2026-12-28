"""A review is created in three screens: the question, the criteria, the summary (lot B).

The walk-through of 9 December 2026 found a new user dropped on a search page that built a
review as a side effect of a search. A user key now lands on its reviews, and "New review"
opens a wizard: the question in one sentence and the strategy LiteRev proposes for it, the
criteria (period, languages, study designs), then a summary with the expected volume, the
duration and the cost, and "Launch". The server adds two things (api/eligibility.py):

- the criteria, stored on the review (`user_scenarios.eligibility`) as closed lists a
  record can be compared with (`normalise_eligibility`), the period bounding the search;
- the PubMed count of the strategy before the review exists (`POST /search/estimate`), the
  very term the search will send, years and preprints included.

Pinned here: the normaliser, the closed lists and their copy in the interface, the PubMed
term, the route (its count, the general strategy read when it finds more, PubMed silent),
who may call it, and the criteria travelling with a new review onto its card.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

import main
from api import core as C
from api import eligibility as E
from api.languages import DETECTED_LANGUAGES
from api.study_design import STUDY_TYPES

from conftest import patch_app

ROOT = Path(__file__).resolve().parents[1]
FRONT_LIST = ROOT / "frontend" / "src" / "lib" / "eligibility.ts"


# ── The criteria, as stored ──────────────────────────────────────────────────────────────

def test_the_criteria_keep_only_known_values_in_a_fixed_order():
    out = E.normalise_eligibility({
        "year_min": "2020", "year_max": 2010,
        "languages": ["FR", "en", "xx", "fr", None],
        "study_designs": ["cohort", "rct", "not_stated", "made_up"],
    })
    # Inverted bounds are put in order; the lists follow the server's order, once each.
    assert out == {"year_min": 2010, "year_max": 2020, "languages": ["en", "fr"],
                   "study_designs": ["rct", "cohort"]}


def test_a_review_without_criteria_stores_none():
    assert E.normalise_eligibility(None) is None
    assert E.normalise_eligibility({}) is None
    assert E.normalise_eligibility({"languages": ["xx"], "study_designs": [], "year_min": "abc"}) is None


def test_a_year_out_of_range_opens_that_side():
    out = E.normalise_eligibility({"year_min": 1200, "year_max": 3000, "languages": ["en"]})
    assert out["year_min"] is None and out["year_max"] is None and out["languages"] == ["en"]


def test_the_lists_are_the_detector_s_languages_and_the_design_vocabulary():
    assert E.ELIGIBILITY_LANGUAGES == tuple(DETECTED_LANGUAGES)
    assert E.ELIGIBILITY_DESIGNS == tuple(k for k in STUDY_TYPES if k != "not_stated")


def _ts_list(name: str) -> list[str]:
    src = FRONT_LIST.read_text(encoding="utf-8")
    m = re.search(rf"export const {name}\s*=\s*\[(.*?)\]", src, re.S)
    assert m, f"{name} not found in {FRONT_LIST}"
    return re.findall(r'"([a-z_]+)"', m.group(1))


def test_the_interface_offers_exactly_the_server_s_lists():
    assert tuple(_ts_list("ELIGIBILITY_LANGUAGES")) == E.ELIGIBILITY_LANGUAGES
    assert tuple(_ts_list("ELIGIBILITY_DESIGNS")) == E.ELIGIBILITY_DESIGNS


# ── The PubMed term of the estimate ──────────────────────────────────────────────────────

def test_a_typed_strategy_is_counted_as_typed_within_its_years():
    strategy = {"general": "measles AND vaccine", "pubmed": "measles AND vaccine", "input_kind": "boolean"}
    term, fallback = E.pubmed_estimate_terms(strategy, 2015, 2020, False)
    assert fallback is None
    assert "measles AND vaccine" in term and "2015:2020[dp]" in term and "preprint" not in term


def test_the_model_s_variant_is_counted_with_the_general_strategy_and_without_preprints():
    strategy = {"general": "measles AND vaccine", "input_kind": "natural",
                "pubmed": '"Measles"[Mesh] AND "Vaccines"[Mesh]'}
    term, fallback = E.pubmed_estimate_terms(strategy, None, 2020, True)
    # The search's own helpers: the variant united with the general strategy, years, preprints.
    from api.search import pubmed_source_query, pubmed_source_term
    base = pubmed_source_query(strategy["general"], strategy["pubmed"], widen=True)
    assert term == pubmed_source_term(base, None, 2020, True)
    assert "NOT preprint[pt]" in term
    assert fallback is None or "NOT preprint[pt]" in fallback


# ── The route ────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(C, "WRITE_API_KEY", "test-write-key")
    return TestClient(main.app)


H = {"X-API-Key": "test-write-key"}
BODY = {"general": "measles AND vaccine", "pubmed": "measles AND vaccine", "input_kind": "boolean",
        "year_min": 2015, "year_max": 2020}


def test_the_estimate_counts_the_term_in_pubmed(client, monkeypatch):
    seen: list[tuple[str, int]] = []

    def fake_esearch(term, retstart=0, retmax=20, **kw):
        seen.append((term, retmax))
        return {"count": "1234"}
    patch_app(monkeypatch, "pubmed_esearch", fake_esearch)
    r = client.post("/search/estimate", json=BODY, headers=H)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["pubmed"] == 1234 and out["pubmed_error"] is None
    assert out["per_source"] > 0 and out["budget_s"] > 0
    assert out["read_per_minute"] > 0 and out["auto_read_max"] >= 0
    assert out["relevant"] is None or out["relevant"]["low"] <= out["relevant"]["high"]
    # One count, never a page of identifiers.
    assert seen and all(retmax == 0 for _, retmax in seen)
    assert "2015:2020[dp]" in seen[0][0]


def test_the_general_strategy_is_read_when_it_finds_clearly_more(client, monkeypatch):
    body = {**BODY, "input_kind": "natural", "pubmed": '"Measles"[Mesh]'}
    term, fallback = E.pubmed_estimate_terms(body, 2015, 2020, False)
    if fallback is None:
        pytest.skip("this strategy has no general-strategy fallback to read")

    def fake_esearch(t, retstart=0, retmax=20, **kw):
        return {"count": 10 if t == term else 500}
    patch_app(monkeypatch, "pubmed_esearch", fake_esearch)
    assert client.post("/search/estimate", json=body, headers=H).json()["pubmed"] == 500


def _others(epmc, openalex):
    return [{"source": "EuropePMC", "count": epmc}, {"source": "OpenAlex", "count": openalex}]


def test_the_relevant_articles_are_a_range_over_the_three_databases():
    """The audit review of 26 December 2026: 797 records in PubMed, "at most 797 articles to
    read", and 1,260 were relevant."""
    r = E.expected_relevant(797, _others(770, 1708), 100_000, 2000)
    assert r == {"low": 420, "high": 2900, "complete": True}
    assert r["low"] <= 1260 <= r["high"]
    # The three other searches made since a search reads titles and abstracts (#568).
    for pubmed, epmc, openalex, relevant in ((13245, 15004, 2245, 11897), (162, 572, 136, 1141), (1095, 10354, 416, 2216)):
        got = E.expected_relevant(pubmed, _others(epmc, openalex), 100_000, 2000)
        assert got["low"] <= relevant <= got["high"], (pubmed, got)


def test_a_database_not_counted_is_said_and_nothing_found_is_no_range():
    full = E.expected_relevant(797, _others(770, 1708), 100_000, 2000)
    part = E.expected_relevant(797, _others(None, 1708), 100_000, 2000)
    assert part["complete"] is False and part["high"] < full["high"]
    assert E.expected_relevant(None, _others(770, 1708), 100_000, 2000)["complete"] is False
    assert E.expected_relevant(None, [], 100_000, 2000) is None
    assert E.expected_relevant(0, _others(0, 0), 100_000, 2000) is None
    # No source brings more than the search takes from it.
    assert E.expected_relevant(10**6, _others(0, None), 1000, 2000)["high"] == 550


def test_pubmed_silent_is_said_never_zero(client, monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("eutils down")
    patch_app(monkeypatch, "pubmed_esearch", broken)
    out = client.post("/search/estimate", json=BODY, headers=H).json()
    assert out["pubmed"] is None and out["pubmed_error"]


def test_a_user_key_may_estimate_and_a_guest_key_may_not():
    path = "/search/estimate"
    assert any(m == "POST" and rx.match(path) for m, rx in C._USER_ROUTES), \
        "a user key cannot call /search/estimate"
    # A key made by an invitation starts no review of its own, so it estimates none.
    assert any(m == "POST" and rx.match(path) for m, rx in C._GUEST_REFUSED), \
        "a guest key may call /search/estimate"


# ── The criteria travel with a new review ────────────────────────────────────────────────

MASTER = "test-write-key"
UK = "lrk_" + "W" * 43
UID = "usk-test-wizard"


@pytest.fixture
def user_client(db_conn, monkeypatch):
    from fastapi.testclient import TestClient
    main._ensure_user_scenarios_table()
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", MASTER)
    C.forget_access_cache()
    C.user_key_failures.clear()
    launched: list[str] = []
    patch_app(monkeypatch, "_launch_full_pipeline", lambda sid, *a, **kw: launched.append(sid) or "started")
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE owner_user_id = %s", (UID,))
        cur.execute("DELETE FROM api_users WHERE id = %s", (UID,))
        cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix) VALUES (%s, %s, %s, %s)",
                    (UID, "Wizard", hashlib.sha256(UK.encode()).hexdigest(), UK[:10]))
    yield TestClient(main.app), launched
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE owner_user_id = %s", (UID,))
        cur.execute("DELETE FROM api_users WHERE id = %s", (UID,))
    C.forget_access_cache()


def test_a_new_review_carries_its_criteria_and_starts_its_pipeline(user_client):
    client, launched = user_client
    payload = {
        "name": "Does measles vaccination reduce hospital admissions in children?",
        "query": "Does measles vaccination reduce hospital admissions in children?",
        "mode": "boolean", "pinned": True, "kind": "review",
        "filters": {"projectContext": "literev", "year_min": 2015},
        "search_strategy": {"general": "measles AND vaccin*", "pubmed": "measles AND vaccin*",
                            "explanation": "", "synonyms": [], "input_kind": "natural"},
        "eligibility": {"year_min": 2015, "languages": ["fr", "en", "zz"],
                        "study_designs": ["cohort", "rct", "nope"]},
    }
    r = client.post("/user-scenarios", json=payload, headers={"X-API-Key": UK})
    assert r.status_code in (200, 201), r.text
    card = r.json()
    assert card["eligibility"] == {"year_min": 2015, "year_max": None, "languages": ["en", "fr"],
                                   "study_designs": ["rct", "cohort"]}
    # The review is the user's, and its whole pipeline starts on the server.
    assert launched == [card["id"]]
    listed = client.get("/user-scenarios", headers={"X-API-Key": UK}).json()
    rows = listed if isinstance(listed, list) else listed.get("scenarios", listed.get("items", []))
    mine = [s for s in rows if s.get("id") == card["id"]]
    assert mine and mine[0]["eligibility"]["study_designs"] == ["rct", "cohort"]


def test_a_review_created_without_criteria_has_none(user_client):
    client, _ = user_client
    r = client.post("/user-scenarios", headers={"X-API-Key": UK}, json={
        "name": "influenza in poultry workers", "query": "influenza AND poultry", "mode": "boolean",
        "pinned": True, "search_strategy": {"general": "influenza AND poultry", "pubmed": "influenza AND poultry",
                                            "explanation": "", "synonyms": [], "input_kind": "boolean"}})
    assert r.status_code in (200, 201), r.text
    assert r.json()["eligibility"] is None
