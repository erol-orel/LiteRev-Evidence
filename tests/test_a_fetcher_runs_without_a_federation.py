"""A fetcher of the federation runs, resume branch included, without a whole search (WP-38, A1-29).

The eleven fetchers were closures of `_run_user_scenario_populate`, over some sixty mutable
cells: none could be read or tested without launching a search, its strategy, its local match,
its federation and its assembly. Their shared state is now a `FederationRun` (the budget and
its deadline, the counters and outcomes per source, the reading positions and where each source
resumes, the links and their freeze), and each fetcher a function of the module that takes it.

These tests build a run by hand, give it a saved position, and run one fetcher against fake
answers: no database, no network, no other source.
"""
import json
import time

import pytest

pytest.importorskip("fastapi")

import requests

from api import pipeline as P

SID = "usr-wp38-unit"


class _Answer:
    def __init__(self, payload, status=200):
        self._payload, self.status_code, self.headers = payload, status, {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


def _doaj_page(query: str, page: int, n: int) -> dict:
    return {"total": 999, "results": [
        {"id": f"{query}-{page}-{i}",
         "bibjson": {"title": f"Avian influenza among poultry workers, study {query}-{page}-{i}",
                     "abstract": "An abstract long enough to be kept by the populate.", "year": "2021"}}
        for i in range(n)]}


@pytest.fixture()
def wire(monkeypatch):
    """Fake DOAJ and Crossref: record each request; DOAJ gives `pages[(query, page)]` records."""
    sent: list[tuple[str, dict]] = []
    pages: dict[tuple[str, int], int] = {}

    def _get(url, params=None, **_kw):
        params = dict(params or {})
        sent.append((url, params))
        if "doaj.org" in url:
            query = requests.utils.unquote(url.rsplit("/", 1)[1])
            return _Answer(_doaj_page(query, int(params["page"]), pages.get((query, int(params["page"])), 0)))
        if "crossref.org" in url:
            return _Answer({"message": {"total-results": 0, "items": []}})
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr(requests, "get", _get)
    ids = iter(range(1, 10_000))
    monkeypatch.setattr(P, "_ingest_doc_direct", lambda **_kw: (next(ids), True))
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    return sent, pages


def _run(**queries) -> P.FederationRun:
    """A run of its own: no job (a pipeline callback stands in for it), no database."""
    run = P.FederationRun(SID, max_results=1000, cap_strategy=1000, cap_ranked=1000,
                          pipeline_callback=lambda *_a: None, queries=P.SourceQueries(**queries))
    run.deadline = time.time() + 60
    return run


def _doaj_requests(sent):
    return [(requests.utils.unquote(u.rsplit("/", 1)[1]), p["page"]) for u, p in sent if "doaj.org" in u]


def test_doaj_resumes_at_the_part_and_page_it_had_reached(wire):
    sent, pages = wire
    pages.update({("b", 3): 100, ("b", 4): 30})
    run = _run(doaj_parts=["a", "b"], doaj_q="a OR b", doaj_native=False)
    run.resume_state["_fetch_doaj"] = {
        "position": json.dumps({"q": "b", "pos": 3, "fetched_part": 200}), "fetched": 400, "rounds": 1}

    assert run.run_fetcher(P._fetch_doaj) == ("doaj", 130)

    # Part "a" was read in an earlier round: skipped. Part "b" resumes at its page 3.
    assert _doaj_requests(sent) == [("b", 3), ("b", 4)]
    # The position counts the earlier rounds: 400 before, 100 on page 3.
    position, fetched = run.fetch_pos["_fetch_doaj"]
    assert json.loads(position) == {"q": "b", "pos": 4, "fetched_part": 300}
    assert fetched == 500
    assert run.ident_records == {"doaj": 130} and len(run.run_links["_fetch_doaj"]) == 130
    assert not run.fetcher_errors and not run.fetcher_cut and not run.incomplete


def test_a_position_that_names_no_part_of_this_round_starts_over(wire):
    """Audit A1-02: an orphan position skipped every part, and the source ended empty."""
    sent, pages = wire
    pages.update({("a", 1): 10, ("b", 1): 5})
    run = _run(doaj_parts=["a", "b"], doaj_q="a OR b", doaj_native=False)
    run.resume_state["_fetch_doaj"] = {
        "position": json.dumps({"q": "a part of another round", "pos": 7, "fetched_part": 600}),
        "fetched": 600, "rounds": 2}

    assert run.run_fetcher(P._fetch_doaj) == ("doaj", 15)
    assert _doaj_requests(sent) == [("a", 1), ("b", 1)]


def test_crossref_resumes_at_its_offset_and_counts_the_earlier_rounds(wire):
    sent, _pages = wire
    run = _run(plain_q="avian influenza poultry workers")
    run.cap_ranked = 3000
    run.resume_state["_fetch_crossref"] = {"position": "2000", "fetched": 2000, "rounds": 1}

    assert run.run_fetcher(P._fetch_crossref) == ("crossref", 0)
    [(url, params)] = sent
    assert "crossref.org" in url and int(params["offset"]) == 2000 and int(params["rows"]) == 1000
    # Read to its cap: the 2 000 of the earlier rounds count, and nothing is left to ask.
    sent.clear()
    run.resume_state["_fetch_crossref"] = {"position": "3000", "fetched": 3000, "rounds": 2}
    assert run.run_fetcher(P._fetch_crossref) == ("crossref", 0)
    assert sent == []


def test_a_spent_budget_cuts_the_source_before_it_asks_anything(wire):
    sent, _pages = wire
    run = _run(doaj_parts=[], doaj_q="avian influenza", doaj_native=True)
    run.deadline = time.time() - 1
    assert run.run_fetcher(P._fetch_doaj) == ("doaj", 0)
    assert sent == []
    assert run.fetcher_cut == {"_fetch_doaj"} and run.incomplete is True


def test_a_query_the_preparation_never_reached_is_an_error_of_that_source(wire):
    """`SourceQueries` leaves out what the preparation did not assign: the fetcher that reads
    it fails as an error of its own source, with its reason, as a name left unbound did."""
    sent, _pages = wire
    run = _run(doaj_parts=[], doaj_q=P.UNPLANNED, doaj_native=P.UNPLANNED)
    assert run.run_fetcher(P._fetch_doaj) == ("doaj", 0)
    assert sent == []
    assert run.source_errors == 1 and "doaj_q" in run.fetcher_errors["_fetch_doaj"]


def test_a_frozen_corpus_takes_no_late_record(wire):
    """After the freeze, a late page is ingested in the library but neither counted nor linked
    to this search."""
    _sent, pages = wire
    pages.update({("avian influenza", 1): 20})
    run = _run(doaj_parts=[], doaj_q="avian influenza", doaj_native=False)
    run.frozen = True
    run.run_fetcher(P._fetch_doaj)
    assert run.ident_records == {} and run.run_links == {}


def test_every_fetcher_takes_the_run_and_none_is_left_in_the_search():
    import inspect

    assert [f.__name__ for f in P.FETCHERS] == [
        "_fetch_pubmed", "_fetch_openalex", "_fetch_crossref", "_fetch_europepmc", "_fetch_preprints",
        "_fetch_semantic_scholar", "_fetch_doaj", "_fetch_clinicaltrials", "_fetch_core",
        "_fetch_arxiv", "_fetch_openaire"]
    for fn in P.FETCHERS:
        assert list(inspect.signature(fn).parameters) == ["run"], fn.__name__
    assert "def _fetch_" not in inspect.getsource(P._run_user_scenario_populate)
