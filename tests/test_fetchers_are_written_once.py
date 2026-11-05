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

from api import sources as SRC
from api.search import FEDERATION_SOURCES, LIVE_PANEL_SOURCES, live_source_queries
from recorded_source_answers import BOOLEAN, SHARED, RecordedSources, load_golden, run_recorded_populate

#: The fields the populate stores from a record, beside the source it names.
STORED = ("title", "abstract", "year", "url", "external_id", "doi", "source_type")


def _replayed(source: str, page_of, dedup: bool = False) -> list[dict]:
    """The records the populate's requests to `source` get back, read by the new parser
    (`page_of`, the answer → `SourcePage`), as the populate keeps them: once per
    identifier when it dedups that source (OpenAlex, whose two passes overlap), and only
    with 30 characters of title and abstract."""
    wire, seen, out = RecordedSources(), set(), []
    for _method, url, params in load_golden()["requests"][source]:
        for rec in page_of(wire.answer(url, params)).records:
            if dedup and rec["external_id"] in seen:
                continue
            seen.add(rec["external_id"])
            if len(f"{rec['title']}\n\n{rec['abstract'] or ''}".strip()) >= 30:
                out.append({k: rec[k] for k in STORED})
    return out


def _golden_stored(source: str) -> list[dict]:
    return [{k: r[k] for k in STORED} for r in load_golden()["ingested"][source]]


#: The name the live panel gives each shared source.
PANEL_NAMES = {source: name for name, source in LIVE_PANEL_SOURCES}


@pytest.fixture()
def recorded(db_conn, monkeypatch):
    return run_recorded_populate(monkeypatch)


def _run_panel(monkeypatch) -> dict:
    """The live panel's federation, against the same recorded answers as the populate."""
    import requests
    wire = RecordedSources()
    monkeypatch.setattr(requests, "get", wire.get)
    monkeypatch.setattr(requests, "post", wire.post)
    for key in ("NCBI_API_KEY", "OPENALEX_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(SRC, "_NCBI_MIN_INTERVAL", 0.0)
    results, _queried, raw, status = SRC._federated_live_search(
        BOOLEAN, 50, pubmed_query=BOOLEAN, general_query=BOOLEAN, filters={})
    return {"results": results, "raw": raw, "status": status, "wire": wire}


@pytest.fixture()
def panel(db_conn, monkeypatch):
    return _run_panel(monkeypatch)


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


# ── OpenAlex ─────────────────────────────────────────────────────────────────
def test_the_openalex_parser_gives_what_the_populate_ingested():
    """The new parser, on the answers to the populate's own requests, gives the records the
    populate ingested before the move, abstract rebuilt from the inverted index."""
    assert _replayed("openalex", lambda r: SRC.openalex_page(r.json()), dedup=True) == _golden_stored("openalex")


def test_the_openalex_abstract_is_rebuilt_word_by_word():
    inv = {"The": [0], "cohort": [1, 5], "followed": [2], "workers;": [3], "the": [4], "was": [6], "large.": [7]}
    assert SRC.openalex_abstract(inv) == "The cohort followed workers; the cohort was large."
    assert SRC.openalex_abstract({}) is None and SRC.openalex_abstract(None) is None
    assert SRC.openalex_abstract({"word": None}) is None, "an index that does not read is no abstract"


def test_a_refused_first_page_is_handed_back_before_it_is_read(monkeypatch):
    """The populate's `send` takes a refused first page back (`RefusedPage`), to cut the
    query in two; without it, the fetcher raises for the status, never reads a refusal as
    "no results"."""
    import requests
    from recorded_source_answers import RecordedResponse
    monkeypatch.setattr(requests, "get", lambda url, params=None, **k: RecordedResponse({"error": "x"}, status=400))

    def _send(request, label):
        resp = request()
        if resp.status_code >= 400:
            raise SRC.RefusedPage(resp)
        return resp
    with pytest.raises(SRC.RefusedPage) as refused:
        SRC.fetch_openalex("a AND b", "*", 5, send=_send)
    assert refused.value.response.status_code == 400
    with pytest.raises(requests.HTTPError):
        SRC.fetch_openalex("a AND b", "*", 5)


# ── Europe PMC and its preprint facet ────────────────────────────────────────
@pytest.mark.parametrize("source", ["europepmc", "preprints"])
def test_the_europepmc_parser_gives_what_the_populate_ingested(source):
    """On the answers to the populate's own requests: the PMC identifier, else the PMID,
    else the DOI (the facet: Europe PMC's own identifier, else the DOI), the abstract
    without its HTML, the year whether a string or a number."""
    pp = source == "preprints"
    assert _replayed(source, lambda r: SRC.europepmc_page(r.json(), pp)) == _golden_stored(source)


def test_the_europepmc_cursor_turns_until_it_stops_moving(monkeypatch):
    """The cursor the populate follows is the one Europe PMC gives (`nextCursorMark`); the
    last page gives none."""
    import requests
    wire = RecordedSources()
    monkeypatch.setattr(requests, "get", wire.get)
    first = SRC.fetch_europepmc('"avian influenza" AND workers', "*", 4)
    assert first.raw_count == 4 and first.next_cursor == "m4" and first.total == 321
    last = SRC.fetch_europepmc('"avian influenza" AND workers', first.next_cursor, 4)
    assert last.raw_count == 2 and last.next_cursor is None
    assert [c[2]["cursorMark"] for c in wire.calls] == ["*", "m4"]
    assert all(c[2]["resultType"] == "core" and "sort" not in c[2] for c in wire.calls), (
        "core carries the abstract; Europe PMC ranks by relevance without a sort")


# ── Crossref ─────────────────────────────────────────────────────────────────
def test_the_crossref_parser_gives_what_the_populate_ingested():
    """On the answers to the populate's own requests: only works with a DOI and a title,
    the DOI normalised, the publication's year, an HTML abstract read as text, a JATS one
    (its prefix undeclared) kept as given."""
    def _page(resp):
        return SRC.crossref_page(resp.json())
    assert _replayed("crossref", _page) == _golden_stored("crossref")


def test_the_crossref_offset_moves_while_pages_come_back_full(monkeypatch):
    import requests
    wire = RecordedSources()
    monkeypatch.setattr(requests, "get", wire.get)
    first = SRC.fetch_crossref("avian influenza workers", 0, 4)
    assert first.raw_count == 4 and first.next_cursor == 4 and first.total == 5678
    last = SRC.fetch_crossref("avian influenza workers", first.next_cursor, 4)
    assert last.raw_count == 2 and last.next_cursor is None
    assert [(c[2]["offset"], c[2]["rows"]) for c in wire.calls] == [(0, 4), (4, 4)]
    assert all("sort" not in c[2] for c in wire.calls), "Crossref's dates are not to be sorted on"


# ── PubMed ───────────────────────────────────────────────────────────────────
def test_the_pubmed_parser_gives_what_the_populate_ingested():
    """On the efetch answer to the populate's own request: `pmid:` identifiers, the title
    and the structured abstract read whole, the year of a MedlineDate or an ArticleDate,
    every author, the journal's title else its abbreviation; untitled records left out."""
    efetch = [c for c in load_golden()["requests"]["pubmed"] if "efetch" in c[1]]
    assert len(efetch) == 1
    page = SRC.pubmed_page(RecordedSources().answer(efetch[0][1], efetch[0][2]).content)
    kept = [r for r in page.records if len(f"{r['title']}\n\n{r['abstract'] or ''}".strip()) >= 30]
    assert [{k: r[k] for k in STORED} for r in kept] == _golden_stored("pubmed")
    golden = load_golden()["ingested"]["pubmed"]
    assert [SRC.stored_authors(r["authors"]) for r in kept] == [g["authors"] for g in golden]
    assert [r["journal"] for r in kept] == [g["journal"] for g in golden]
    assert page.raw_count == 5, "every article the answer held, kept or not"


def test_a_pubmed_page_is_its_esearch_then_its_efetch(monkeypatch):
    """The panel's page: the esearch by relevance from the cursor, the efetch of its PMIDs
    in a POST body, and the total of the esearch."""
    import requests
    wire = RecordedSources()
    monkeypatch.setattr(requests, "get", wire.get)
    monkeypatch.setattr(requests, "post", wire.post)
    monkeypatch.setattr(SRC, "_NCBI_MIN_INTERVAL", 0.0)
    monkeypatch.delenv("NCBI_API_KEY", raising=False)
    page = SRC.fetch_pubmed("avian influenza AND workers", 0, 2)
    assert page.total == 306 and page.raw_count == 2 and page.next_cursor == 2
    assert [r["external_id"] for r in page.records] == ["pmid:38000001", "pmid:38000002"]
    (m1, u1, p1), (m2, u2, p2) = wire.calls
    assert u1.endswith("/esearch.fcgi") and p1["sort"] == "relevance" and (p1["retstart"], p1["retmax"]) == (0, 2)
    assert m2 == "POST" and u2.endswith("/efetch.fcgi") and p2["id"] == "38000001,38000002"


def test_an_efetch_that_fails_after_the_esearch_is_partial_with_the_total(monkeypatch):
    import requests
    wire = RecordedSources()
    monkeypatch.setattr(requests, "get", wire.get)
    monkeypatch.setattr(requests, "post", lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError("down")))
    monkeypatch.setattr(SRC, "_NCBI_MIN_INTERVAL", 0.0)
    with pytest.raises(SRC.PartialSourceFetch) as partial:
        SRC._live_fetch_pubmed("avian influenza", 5)
    assert partial.value.total == 306 and partial.value.items == []


# ── Both callers, the same answers ───────────────────────────────────────────
def test_the_panel_and_the_populate_report_the_same_total_per_source(recorded, monkeypatch):
    """The anti-drift pin of WP-32: for the same answers, the live panel's count per source
    is the total the populate notes for the PRISMA card. The panel counted the records it
    had fetched (3 for OpenAlex here, 6 for Crossref) where the populate read the total each
    API announces (1 234, 5 678)."""
    live = _run_panel(monkeypatch)
    for source in SHARED:
        name = PANEL_NAMES[source]
        assert live["status"][name]["status"] == "ok", live["status"][name]
        assert live["raw"][name] == live["status"][name]["count"] == recorded["totals"][source], source


@pytest.mark.parametrize("source", SHARED)
def test_the_panel_shows_each_record_as_the_populate_stores_it(panel, source):
    """The panel's records are the parser's, field for field, under the identifier the
    library stores: the panel checks "already in the library" on it, and its "add" button
    ingests it. Every record the populate stored from that page is in the panel unchanged."""
    name = PANEL_NAMES[source]
    shown = {r["external_id"]: r for r in panel["results"] if r["source_name"] == name}
    assert shown and all(eid for eid in shown), shown
    common = [rec for rec in _golden_stored(source) if rec["external_id"] in shown]
    assert common, "the panel's page shares no record with the populate's"
    for rec in common:
        assert {k: shown[rec["external_id"]].get(k) for k in STORED if k != "source_type"} == {
            k: rec[k] for k in STORED if k != "source_type"}, rec["external_id"]


def test_the_panel_names_its_sources_once():
    """The panel's list of sources is `LIVE_PANEL_SOURCES` (audit A2-22): its queries, its
    fetchers, its count and the library source a record added from it is stored under are
    all read off it. The table it replaced is kept here, so that a change to one shows."""
    assert [name for name, _s in LIVE_PANEL_SOURCES] == list(live_source_queries(BOOLEAN))
    assert {s for _n, s in LIVE_PANEL_SOURCES} == set(SHARED) <= set(FEDERATION_SOURCES)
    assert all(callable(getattr(SRC, f"_live_fetch_{s}")) for _n, s in LIVE_PANEL_SOURCES)
    assert SRC.LIVE_PREVIEW_SOURCES == 5 and SRC.LIVE_INGEST_MAX_RECORDS == 250
    assert SRC._LIVE_RECORD_SOURCES == {"pubmed": "pubmed", "openalex": "openalex", "crossref": "crossref",
                                        "europepmc": "europepmc", "preprints": "preprint"}
    import inspect
    federation = inspect.getsource(SRC._federated_live_search)
    assert "LIVE_PANEL_SOURCES" in federation and '"PubMed":' not in federation
