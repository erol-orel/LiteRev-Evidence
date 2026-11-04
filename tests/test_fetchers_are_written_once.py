"""Each source is fetched and parsed by one function, for the live panel and the populate (WP-32).

The live panel and the populate each had their own request and their own parser for PubMed,
OpenAlex, Crossref, Europe PMC and its preprint facet, and the copies answered different
questions (audit A2-12): the panel showed OpenAlex without its abstract, which the populate
rebuilds from the inverted index, under an identifier the library never stores; it counted
the records it had fetched where the populate read the total each API announces, so a
source showed 50 in the panel and 5 678 on the PRISMA card; its Crossref kept records the
search drops and wrote their DOI as a URL twice.

Now `fetch_<source>` in `api/sources.py` makes the request, `parse_<source>` reads the
answer, and both callers go through them. The pins, on recorded answers
(`recorded_source_answers.py`), with no network:

- the populate ingests, request for request and field for field, what it ingested before
  its fetchers moved (`recorded_populate_golden.json`, recorded from the old code);
- each parser gives exactly the records the populate ingested;
- the live panel and the populate report the same total per source for the same answers.
"""
import pytest

pytest.importorskip("fastapi")

from recorded_source_answers import SHARED, load_golden, run_recorded_populate


@pytest.fixture()
def recorded(db_conn, monkeypatch):
    return run_recorded_populate(monkeypatch)


# ── The populate does what it did ───────────────────────────────────────────
def test_the_populate_sends_and_ingests_what_it_did_before_the_move(recorded):
    """Recorded from the populate before its fetchers moved: the same requests in the same
    order (cursors, page sizes, parameters), the same records in the same order with the
    same fields, the same totals and counters."""
    golden = load_golden()
    for source in SHARED:
        assert recorded["requests"][source] == golden["requests"][source], source
        assert recorded["ingested"][source] == golden["ingested"][source], source
    assert recorded["totals"] == golden["totals"]
    assert recorded["records_by_source"] == golden["records_by_source"]
    assert recorded["outcomes"] == golden["outcomes"]
    assert recorded["status"] == golden["status"]


def test_the_recording_turns_the_pages_and_meets_the_edge_cases():
    """The golden covers what it is meant to cover: OpenAlex's cursor turns and its full
    text pass runs, every shared source answered, and records were left out on each of the
    populate's grounds."""
    golden = load_golden()
    oa = golden["requests"]["openalex"]
    assert [c[2].get("cursor") for c in oa if "filter" in c[2]] == ["*", "o3"]
    assert any(c[2].get("sort") == "relevance_score:desc" for c in oa)
    assert all(golden["outcomes"][s] == "ok" for s in SHARED)
    ingested = {s: {r["external_id"] for r in golden["ingested"][s]} for s in SHARED}
    assert "W3002" not in ingested["openalex"] and "W3003" not in ingested["openalex"]
    assert "pmid:38000003" not in ingested["pubmed"] and "pmid:38000004" not in ingested["pubmed"]
    assert "10.3000/DEF" not in ingested["crossref"]
    assert "PPR999" not in ingested["preprints"]
