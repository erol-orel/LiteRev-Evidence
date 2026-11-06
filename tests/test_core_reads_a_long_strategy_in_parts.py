"""CORE reads a long strategy in parts, without its exclusions.

Measured on 6 November 2026 on CORE's API (v3, /search/works) with the ISS strategies:

- a NOT block made CORE answer 0: the MPOX strategy (usr-be61e0ad490a) answered 0 whole and
  4,843 without its exclusions;
- an OR block of more than six word groups answered too few records, or none: the first
  block of usr-bcf0dc557dda (30 terms), with the other two blocks, answered 1 record sent
  whole, and 615, 1, 20, 5 and 1 in chunks of six;
- the length of the query is not the cause: a control padded with 300 single-word OR terms
  to 3,523 characters kept its 628 records.

So CORE receives the positive part of the strategy (LiteRev re-matches its records against
the whole strategy, exclusions included), and a long OR block of word groups in chunks, one
query per combination of chunks, whose union is the positive strategy. The search reads the
queries one after the other, counts a record returned by two of them once, and resumes at the
query and offset it had reached.
"""
import json
import time

import pytest

pytest.importorskip("fastapi")

import requests

from api import pipeline as P
from api import search as S

SID = "usr-core-parts"

_EXPOSURES = [f'"poultry worker exposure {i:02d}"' for i in range(30)]
LONG = "(" + " OR ".join(_EXPOSURES) + ') AND ("avian influenza" OR h5n1) NOT (mice OR "animal model")'


# ── What CORE is asked (pure) ────────────────────────────────────────────────

def test_core_is_sent_the_strategy_without_its_exclusions():
    q = '("risk perception" OR "perceived risk") AND (mpox OR "monkey pox") NOT "kitchen pots"'
    assert S.core_source_query(q) == "((risk AND perception) OR (perceived AND risk)) AND (mpox OR (monkey AND pox))"
    assert S.core_drops_exclusions(q)
    assert not S.core_drops_exclusions('(mpox OR "monkey pox") AND vaccine')
    assert S.core_drops_exclusions("mpox AND (vaccine NOT (mice OR rats))")
    assert S.core_source_query("bird flu in farm workers") == "" and S.core_source_parts("bird flu") == []


def test_a_long_block_of_word_groups_is_cut_in_chunks_of_six():
    parts = S.core_source_parts(LONG)
    assert len(parts) == 5
    for p in parts:
        assert "NOT" not in p and "mice" not in p and '"' not in p
        # Each part keeps the other block whole.
        assert p.endswith("AND (h5n1 OR (avian AND influenza))"), p
        assert p.count("(poultry AND worker AND exposure AND") == 6
    # The union of the parts is the block: every term once, none lost.
    for i in range(30):
        assert sum(f"(poultry AND worker AND exposure AND {i:02d})" in p for p in parts) == 1, i


def test_what_core_reads_whole_is_not_cut():
    # Six word groups: read whole.
    six = "(" + " OR ".join(_EXPOSURES[:6]) + ") AND h5n1"
    assert S.core_source_parts(six) == []
    # Many single words: read whole (300 of them kept their records on CORE).
    words = "(" + " OR ".join(f"word{i}" for i in range(80)) + ") AND h5n1"
    assert S.core_source_parts(words) == []
    assert S.core_source_parts('(mpox OR "monkey pox") AND vaccine') == []


def test_several_long_blocks_stay_under_the_cap_and_lose_no_term():
    a = [f'"exposure route {i}"' for i in range(30)]
    b = [f'"virus name {i}"' for i in range(40)]
    c = [f'"outcome measure {i}"' for i in range(20)]
    q = "(" + " OR ".join(a) + ") AND (" + " OR ".join(b) + ") AND (" + " OR ".join(c) + ")"
    parts = S.core_source_parts(q)
    assert 1 < len(parts) <= S.CORE_MAX_PARTS
    assert len(set(parts)) == len(parts)
    for i in range(30):
        assert any(f"(exposure AND route AND {i})" in p for p in parts), i
    for i in range(40):
        assert any(f"(virus AND name AND {i})" in p for p in parts), i
    for i in range(20):
        assert any(f"(outcome AND measure AND {i})" in p for p in parts), i


def test_the_plan_shows_the_parts_and_says_the_exclusions_are_applied_here():
    row = {r["source"]: r for r in S.source_query_plan(LONG)}["core"]
    assert row["how"] == "parts" and row["sent"] == S.core_source_parts(LONG) and row["parts"] == 5
    assert "exclusions" in row["note"]
    short = {r["source"]: r for r in S.source_query_plan('(mpox OR "monkey pox") AND vaccine')}["core"]
    assert short["how"] == "body" and short["sent"] == ["(mpox OR (monkey AND pox)) AND vaccine"]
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

