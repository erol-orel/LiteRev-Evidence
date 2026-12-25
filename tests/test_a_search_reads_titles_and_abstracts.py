"""A search stays on its question: Europe PMC and the copy added to the model's PubMed query read
titles and abstracts, and what a strategy brings is counted before it runs.

A reviewer reported a COVID-19 and postpartum review with far too many articles (25 December
2026). Measured that day on that question: Europe PMC announced 34,009 records without a field,
since it then reads the full texts, and 2,951 on titles and abstracts. Its records enter the
corpus without a local re-match, so all of them did.
"""
import pytest

pytest.importorskip("fastapi")

from conftest import patch_app

import main
from api import core as C
from api import eligibility as E
from api import pipeline as P
from api import scenario_store as ST
from api import search as S

GENERAL = '("COVID-19" OR covid OR "SARS-CoV-2") AND (postpartum OR "post-partum period" OR puerper*)'
MESH = '"COVID-19"[MeSH Terms] AND "Postpartum Period"[MeSH Terms]'


# ── Europe PMC ───────────────────────────────────────────────────────────────────────────

def test_europe_pmc_reads_titles_and_abstracts():
    q = S.europepmc_source_query(GENERAL)
    assert S.epmc_wrap(q) == f"TITLE_ABS:({q})"
    assert S.epmc_wrap(q, preprints=True) == f"(TITLE_ABS:({q})) AND (SRC:PPR)"
    assert S.epmc_wrap(q, no_preprints=True) == f"(TITLE_ABS:({q})) NOT SRC:PPR"
    assert S.epmc_wrap("") == "", "nothing to search is not a scope"


def test_the_full_text_is_the_reviewer_s_choice():
    q = S.europepmc_source_query(GENERAL)
    assert S.epmc_wrap(q, full_text=True) == q
    assert not S.searches_epmc_full_text({}) and not S.searches_epmc_full_text(None)
    assert S.searches_epmc_full_text({"europepmc_full_text": True})
    live = S.live_source_queries(GENERAL, GENERAL, {"europepmc_full_text": True})
    assert "TITLE_ABS" not in live["EuropePMC"]["query"] + live["Preprints"]["query"]


@pytest.mark.parametrize("full_text", [False, True])
def test_the_plan_shows_the_query_europe_pmc_receives(full_text):
    row = {r["source"]: r for r in S.source_query_plan(GENERAL, epmc_full_text=full_text)}["europepmc"]
    assert row["sent"] == [S.epmc_wrap(S.europepmc_source_query(GENERAL), full_text=full_text)]


def test_every_part_of_a_long_strategy_carries_the_scope():
    long = "(" + " OR ".join(f'"virus number {i}"' for i in range(120)) + ") AND (postpartum OR puerperium)"
    parts = S.europepmc_source_parts(long)
    assert len(parts) > 1
    row = {r["source"]: r for r in S.source_query_plan(long)}["europepmc"]
    assert row["sent"] == [f"TITLE_ABS:({p})" for p in parts]


# ── PubMed ───────────────────────────────────────────────────────────────────────────────

def test_the_copy_added_to_the_model_s_query_reads_titles_and_abstracts():
    sent = S.pubmed_source_query(GENERAL, MESH)
    head, tail = sent.split(") OR (", 1)
    assert head == f"({MESH}"
    assert '"post-partum period"[tiab]' in tail and "puerper*[tiab]" in tail
    # Every term of that half carries its field: none is left to PubMed's mapping.
    import re
    bare = re.sub(r'"[^"]*"\[tiab\]|[\w.*-]+\[tiab\]|\bAND\b|\bOR\b|[() ]', "", tail)
    assert bare == "", bare


def test_the_fallback_reads_titles_and_abstracts_too():
    """In all fields it found more than the model's variant nearly every time, and replaced it."""
    assert S.pubmed_fallback_query(GENERAL) == S.pubmed_title_abstract(GENERAL)
    assert "[tiab]" in S.pubmed_fallback_query(GENERAL)


def test_a_reviewer_s_strategy_still_goes_as_written():
    assert S.pubmed_source_query(GENERAL, GENERAL) == GENERAL


def test_an_exclusion_is_written_as_pubmed_reads_it():
    assert S.pubmed_title_abstract("(covid OR sars) AND postpartum NOT mice") == \
        "(covid[tiab] OR sars[tiab]) AND postpartum[tiab] NOT mice[tiab]"


def test_a_new_search_never_replays_an_answer_to_the_wider_query():
    import inspect
    assert '_p["sc"] = 1' in inspect.getsource(P._source_query_hash)


# ── The library ──────────────────────────────────────────────────────────────────────────

def test_the_library_joins_a_review_only_when_the_reviewer_asks():
    assert ST.databases_only({}, "review") is True
    assert ST.databases_only({"databases_only": False}, "review") is False


def test_only_the_options_of_a_search_are_recorded():
    with pytest.raises(ValueError):
        ST.set_scenario_search_option("usr-x", "threshold", True)


# ── What a strategy brings, before it runs ───────────────────────────────────────────────

H = {"X-API-Key": "test-write-key"}


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(C, "WRITE_API_KEY", "test-write-key")
    return TestClient(main.app)


class _Page:
    def __init__(self, total):
        self.total = total


def test_the_other_databases_are_counted_with_the_query_they_receive(client, monkeypatch):
    seen = {}
    patch_app(monkeypatch, "pubmed_esearch", lambda *a, **k: {"count": "2348"})
    patch_app(monkeypatch, "fetch_europepmc", lambda q, *a, **k: seen.setdefault(q, _Page(len(seen) + 10)))

    def openalex(q, *a, **k):
        seen["openalex"] = (q, k)
        return _Page(500)
    patch_app(monkeypatch, "fetch_openalex", openalex)
    out = client.post("/search/estimate", headers=H, json={"general": GENERAL, "year_min": 2020}).json()
    assert [o["source"] for o in out["others"]] == ["EuropePMC", "Preprints", "OpenAlex"]
    assert all(o["count"] for o in out["others"]) and out["pubmed"] == 2348
    epmc = [q for q in seen if q != "openalex"]
    assert all("TITLE_ABS:(" in q and "PUB_YEAR:[2020 TO " in q for q in epmc)
    assert sum("SRC:PPR" in q for q in epmc) == 1
    assert seen["openalex"][1]["filters"] == ["from_publication_date:2020-01-01"]


def test_a_database_that_does_not_answer_is_said_never_zero(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("503")
    patch_app(monkeypatch, "fetch_europepmc", broken)
    patch_app(monkeypatch, "fetch_openalex", lambda *a, **k: _Page(7))
    got = {o["source"]: o for o in E.other_source_counts({"general": GENERAL}, None, None, True, False)}
    assert "Preprints" not in got, "not searched without preprints"
    assert got["EuropePMC"] == {"source": "EuropePMC", "count": None, "reason": "failed"}
    assert got["OpenAlex"]["count"] == 7


def test_a_strategy_sent_in_parts_is_not_counted_on_one_of_them(monkeypatch):
    patch_app(monkeypatch, "fetch_europepmc", lambda *a, **k: _Page(1))
    patch_app(monkeypatch, "fetch_openalex", lambda *a, **k: _Page(1))
    long = "(" + " OR ".join(f'"virus number {i}"' for i in range(120)) + ") AND (postpartum OR puerperium)"
    got = E.other_source_counts({"general": long}, None, None, False, False)
    assert {(o["count"], o["reason"]) for o in got} == {(None, "parts")}


def test_each_term_of_a_group_is_taken_out_in_turn():
    whole, without = E.strategies_without_each_term("(covid OR sars) AND (postpartum OR mothers) AND europe")
    assert whole == "(covid[tiab] OR sars[tiab]) AND (postpartum[tiab] OR mothers[tiab]) AND europe[tiab]"
    assert [t for t, _ in without] == ["sars", "mothers"], "neither a condition nor a concept itself"
    assert dict(without)["mothers"] == "(covid[tiab] OR sars[tiab]) AND postpartum[tiab] AND europe[tiab]"
    # The first as WRITTEN, whatever the order of the tree (words before phrases).
    _w, phrase_first = E.strategies_without_each_term('covid AND ("postpartum period" OR mothers)')
    assert [t for t, _ in phrase_first] == ["mothers"]
    assert E.strategies_without_each_term("covid in postpartum women") == ("", [])


def test_the_terms_that_widen_the_strategy_are_named(client, monkeypatch):
    patch_app(monkeypatch, "pubmed_esearch",
              lambda term, *a, **k: {"count": "9000" if "mothers" in term and "postpartum" in term
                                     else "2000" if "postpartum" in term else "8500"})
    out = client.post("/search/widest-terms", headers=H,
                      json={"general": "covid AND (postpartum OR mothers)"}).json()
    assert out == {"total": 9000, "skipped": False, "failed": False,
                   "terms": [{"term": "mothers", "only": 7000}]}


def test_a_long_strategy_is_not_asked_term_by_term(client, monkeypatch):
    def never(*a, **k):
        raise AssertionError("PubMed was asked")
    patch_app(monkeypatch, "pubmed_esearch", never)
    general = "covid AND (" + " OR ".join(f"term{i}" for i in range(E.WIDEST_MAX_TERMS + 2)) + ")"
    out = client.post("/search/widest-terms", headers=H, json={"general": general}).json()
    assert out["skipped"] is True and out["terms"] == []


# ── The strategy writer ──────────────────────────────────────────────────────────────────

def test_the_model_is_told_to_stay_on_the_question():
    p = S._STRATEGY_SYSTEM_PROMPT
    assert "Never widen a group" in p and "true synonyms" in p
    assert S._STRATEGY_PROMPT_VERSION >= 2, "a strategy written by the old prompt is not served again"


def test_the_model_never_requires_an_outcome_or_a_design():
    p = S._STRATEGY_SYSTEM_PROMPT
    assert "NEVER require a group for an outcome" in p and "a study design" in p
    assert "EVERY term of several words between double quotes" in p


# ── What Europe PMC and the others misread (25 December 2026) ────────────────────────────

def test_a_term_left_without_quotes_is_written_as_every_database_reads_it():
    q = S.europepmc_source_query('("Wilson disease" OR hepatolenticular degeneration) AND zinc')
    assert q == '("wilson disease" OR (hepatolenticular AND degeneration)) AND zinc'
    assert S.europepmc_source_query("efficacy OR adverse effects") == "efficacy OR (adverse AND effects)"


@pytest.mark.parametrize("q", ['("a b" OR c) AND d*', '("a b") NOT c', "AUTH:smith AND x y", "x"])
def test_a_strategy_it_reads_well_is_sent_as_written(q):
    assert S.europepmc_source_query(q) == q


@pytest.mark.parametrize("mark", ["'", "\u2019"])
def test_an_apostrophe_inside_a_word_is_kept_for_every_database(mark):
    q = f'("Parkinson{mark}s disease" OR PD) AND ataxia'
    kept = "\"parkinson's disease\""
    ast = S._parse_boolean_ast(S._tokenize_boolean(q))
    assert kept in S._boolean_to_epmc(ast) and kept in S._boolean_to_generic(ast)
    assert kept in S._boolean_to_s2(ast) and kept in S._boolean_to_arxiv(ast)
    assert kept + "[tiab]" in S.pubmed_title_abstract(q)
