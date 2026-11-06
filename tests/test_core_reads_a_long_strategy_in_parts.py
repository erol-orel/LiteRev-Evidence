"""CORE reads the strategy as flat groups, without its exclusions, in parts when it must.

Measured on 6 November 2026 on CORE's API (v3, /search/works, an Azure Search engine behind
it), with the ISS strategies it answered 0 or almost nothing:

- a group in parentheses that holds another group is read as its LAST element only:
  « (europe OR (western AND countries)) » answers 189,646, exactly « western AND countries »,
  and « ((mental AND health) OR zzqqxx) AND lockdown » answers 0. LiteRev wrote every phrase
  as a group of words joined by AND, so each block was read as its last phrase;
- a flat group, words and quoted phrases only, is read right: « (europe OR "western
  countries") AND covid » 28,181; quoted phrases alone are refused (HTTP 500) unless in
  parentheses;
- a NOT block made CORE answer 0 (usr-be61e0ad490a).

So CORE receives the positive strategy as AND-ed flat groups, phrases in quotes; a group
nested in a block becomes a query of its own (their union is the strategy), up to
CORE_MAX_PARTS queries, past which nested groups are widened to a superset that LiteRev's
re-match narrows again. The search reads the queries one after the other, counts a record
returned by two of them once, shares the per-source cap between them, and resumes at the
query and offset it had reached.
"""
import json
import re
import time

import pytest

pytest.importorskip("fastapi")

import requests

from api import pipeline as P
from api import search as S

SID = "usr-core-parts"


def _depth(q: str) -> int:
    d = deepest = 0
    for ch in re.sub(r'"[^"]*"', "", q):
        if ch == "(":
            d += 1
            deepest = max(deepest, d)
        elif ch == ")":
            d -= 1
    return deepest


# ── What CORE is asked (pure) ────────────────────────────────────────────────

def test_core_is_sent_flat_groups_with_phrases_in_quotes_and_no_exclusion():
    q = '("risk perception"[tiab] OR "perceived risk"[tiab]) AND (mpox OR "monkey pox") NOT "kitchen pots"'
    assert S.core_source_query(q) == '("risk perception" OR "perceived risk") AND (mpox OR "monkey pox")'
    assert S.core_source_parts(q) == []
    assert S.core_drops_exclusions(q)
    assert not S.core_drops_exclusions('(mpox OR "monkey pox") AND vaccine')
    assert S.core_drops_exclusions("mpox AND (vaccine NOT (mice OR rats))")
    assert S.core_source_query("bird flu in farm workers") == "" and S.core_source_parts("bird flu") == []


def test_a_group_nested_in_a_block_becomes_a_query_of_its_own():
    q = "(A OR B OR (C AND (D OR E))) AND (H OR I)"
    assert S.core_source_parts(q) == ["(a OR b) AND (h OR i)", "(c) AND (d OR e) AND (h OR i)"]
    assert all(_depth(p) == 1 for p in S.core_source_parts(q))


def test_a_heading_of_several_words_is_a_phrase_and_a_hyphen_is_quoted():
    # « Mental Disorders[Mesh] » is parsed as « mental AND disorders » nested in the block:
    # CORE gets the phrase, as PubMed reads a tagged heading, not a query of its own.
    q = "(Mental Disorders[Mesh] OR anxiety) AND (COVID-19 OR SARS-CoV-2[Mesh])"
    assert S.core_source_query(q) == '(anxiety OR "mental disorders") AND ("covid-19" OR "sars-cov-2")'
    assert S.core_source_parts(q) == []
    # A truncated word keeps its star, which CORE applies; a phrase never takes one.
    assert S.core_source_query('(vaccin* OR "health worker*") AND hospitali*') == \
        '(vaccin* OR "health worker") AND (hospitali*)'
    # Operator words inside a phrase stay inside its quotes.
    assert S.core_source_query('("fluids and secretions" OR child) AND x') == '(child OR "fluids and secretions") AND (x)'


def test_no_query_holds_a_group_inside_a_group_and_none_is_a_bare_phrase():
    for q in ['("a b" OR "c d")', '"bird flu"', '(x OR (y AND (z OR w))) AND ("p q" OR (r AND s AND (t OR u)))']:
        for sent in (S.core_source_parts(q) or [S.core_source_query(q)]):
            assert _depth(sent) == 1, sent
            assert sent.startswith("("), sent


def test_many_nested_groups_stay_under_the_cap_and_lose_no_block():
    blocks = [" OR ".join([f"w{b}x{i}" for i in range(4)]
                          + [f"(g{b}x{i} AND (h{b}x{i} OR k{b}x{i}))" for i in range(6)]) for b in range(3)]
    q = " AND ".join(f"({b})" for b in blocks)
    parts = S.core_source_parts(q)
    assert 1 < len(parts) <= S.CORE_MAX_PARTS and len(set(parts)) == len(parts)
    assert all(_depth(p) == 1 for p in parts)
    # Every plain word of every block still reaches CORE: the parts are a superset.
    for b in range(3):
        for i in range(4):
            assert any(f"w{b}x{i}" in p for p in parts), (b, i)


def test_the_plan_shows_the_parts_and_says_the_exclusions_are_applied_here():
    q = "(A OR B OR (C AND (D OR E))) AND (H OR I) NOT mice"
    row = {r["source"]: r for r in S.source_query_plan(q)}["core"]
    assert row["how"] == "parts" and row["sent"] == S.core_source_parts(q) and row["parts"] == 2
    assert "exclusions" in row["note"]
    short = {r["source"]: r for r in S.source_query_plan('(mpox OR "monkey pox") AND vaccine')}["core"]
    assert short["how"] == "body" and short["sent"] == ['(mpox OR "monkey pox") AND (vaccine)']
    assert "note" not in short


# ── What the search does with them (a run by hand, fake CORE) ───────────────

class _Answer:
    def __init__(self, payload, status=200):
        self._payload, self.status_code, self.headers = payload, status, {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


@pytest.fixture()
def core(monkeypatch):
    """A fake CORE: `hits[q]` is the list of record ids query q returns, read by offset."""
    sent: list[dict] = []
    hits: dict[str, list[int]] = {}

    def _post(url, json=None, **_kw):
        assert "core.ac.uk" in url, url
        sent.append(dict(json))
        ids = hits.get(json["q"], [])
        page = ids[json["offset"]:json["offset"] + json["limit"]]
        return _Answer({"totalHits": len(ids), "results": [
            {"id": i, "title": f"Avian influenza among poultry workers, record {i}",
             "abstract": "An abstract long enough to be kept by the search."} for i in page]})

    monkeypatch.setattr(requests, "post", _post)
    monkeypatch.setenv("CORE_API_KEY", "test-core-key")
    monkeypatch.setattr(P, "_ingest_doc_direct", lambda **kw: (int(kw["external_id"].split(":")[1]), True))
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    return sent, hits


def _run(**queries) -> P.FederationRun:
    run = P.FederationRun(SID, max_results=1000, cap_strategy=1000, cap_ranked=1000,
                          pipeline_callback=lambda *_a: None, queries=P.SourceQueries(**queries))
    run.deadline = time.time() + 60
    return run


def test_the_search_reads_every_part_and_counts_a_record_once(core):
    sent, hits = core
    hits.update({"a": list(range(1, 151)), "b": list(range(100, 131))})
    run = _run(core_q="whole", core_native=False, core_parts=["a", "b"])

    assert run.run_fetcher(P._fetch_core) == ("core", 150)

    assert [(s["q"], s["offset"]) for s in sent] == [("a", 0), ("a", 100), ("b", 0)]
    assert run.ident_records == {"core": 150}
    # Parts overlap: no total is announced for the source (their sum would count twice).
    assert "core" not in run.source_totals
    position, fetched = run.fetch_pos["_fetch_core"]
    assert json.loads(position) == {"q": "b", "pos": 100} and fetched == 181
    assert not run.fetcher_errors


def test_the_search_resumes_at_the_part_and_offset_it_had_reached(core):
    sent, hits = core
    hits.update({"a": list(range(1, 51)), "b": list(range(100, 350))})
    run = _run(core_q="whole", core_native=False, core_parts=["a", "b"])
    run.resume_state["_fetch_core"] = {"position": json.dumps({"q": "b", "pos": 200}),
                                       "fetched": 250, "rounds": 1}

    assert run.run_fetcher(P._fetch_core) == ("core", 50)
    assert [(s["q"], s["offset"]) for s in sent] == [("b", 200)]


def test_an_offset_saved_for_the_query_before_starts_over(core):
    """A position saved before this change is an offset into the query of before (exclusions
    sent, whole blocks): it names no query of this round, so CORE is read from the start."""
    sent, hits = core
    hits.update({"whole": list(range(1, 251))})
    run = _run(core_q="whole", core_native=False, core_parts=[])
    run.resume_state["_fetch_core"] = {"position": "200", "fetched": 200, "rounds": 1}

    assert run.run_fetcher(P._fetch_core) == ("core", 250)
    assert [(s["q"], s["offset"]) for s in sent] == [("whole", 0), ("whole", 100), ("whole", 200)]
    assert run.source_totals["core"] == 250


def test_the_per_source_cap_holds_for_all_the_parts_together(core):
    """CORE searches full text too: one part announced 478,986 records. The cap of the source
    is shared between the parts, and what a small part does not take goes to the next ones."""
    sent, hits = core
    hits.update({"small": list(range(1, 11)), "big1": list(range(1000, 9000)),
                 "big2": list(range(10000, 19000))})
    run = _run(core_q="whole", core_native=False, core_parts=["small", "big1", "big2"])
    run.cap_strategy = 610

    assert run.run_fetcher(P._fetch_core) == ("core", 610)
    # small: its share is 204, it has 10; big1: ceil(600 / 2) = 300; big2: the 300 left.
    per_part = {}
    for s in sent:
        per_part[s["q"]] = per_part.get(s["q"], 0) + s["limit"]
    assert per_part == {"small": 100, "big1": 300, "big2": 300}, per_part
    assert run.fetch_pos["_fetch_core"][1] == 610

