"""Recorded answers of the five sources the live panel and the populate share, and a wire
that serves them.

PubMed (esearch JSON, efetch XML), OpenAlex, Crossref, Europe PMC and its preprint facet
answer here with their real shapes, trimmed to a few records each, edge cases included: a
record without a title or an identifier, one too short to keep, a DOI written as a URL, an
abstract in JATS or HTML, a year read from a MedlineDate, an OpenAlex abstract given as an
inverted index with repeated words, a record that two passes return. The six other sources
of the federation answer nothing.

`RecordedSources` serves them to `requests.get` and `requests.post` and keeps every call,
paging as the APIs page: by cursor, offset or page, honouring the page size asked. Nothing
here reaches a network. `tests/test_fetchers_are_written_once.py` runs the populate and the
live panel against it, and `recorded_populate_golden.json` holds what the populate ingested
from it BEFORE its fetchers moved to `api/sources.py` (WP-32): the move must not change a
record, a field, an order or a request.
"""
from __future__ import annotations

import json
import pathlib

GOLDEN_PATH = pathlib.Path(__file__).resolve().parent / "recorded_populate_golden.json"

#: The strategy of the recorded scenario: short enough for every URL, so OpenAlex takes it
#: whole through its title-and-abstract filter and a total is announced by every source.
BOOLEAN = '("avian influenza" OR h5n1) AND ("poultry worker" OR farmer)'

#: The totals each API announces for the query. Different on purpose: a total read from the
#: wrong source or the wrong field cannot pass for the right one.
TOTALS = {"pubmed": 306, "openalex": 1234, "openalex_fulltext": 98765, "crossref": 5678,
          "europepmc": 321, "preprints": 45}


# ── PubMed ───────────────────────────────────────────────────────────────────
PUBMED_IDS = ["38000001", "38000002", "38000003", "38000004", "38000005"]

_PUBMED_ARTICLES = {
    "38000001": """
<PubmedArticle><MedlineCitation Status="MEDLINE" Owner="NLM"><PMID Version="1">38000001</PMID>
<Article PubModel="Print"><Journal><JournalIssue CitedMedium="Internet"><PubDate><Year>2022</Year><Month>Jan</Month></PubDate></JournalIssue>
<Title>Emerging infectious diseases</Title><ISOAbbreviation>Emerg Infect Dis</ISOAbbreviation></Journal>
<ArticleTitle>Avian influenza A(H5N1) in <i>poultry</i> workers, Egypt.</ArticleTitle>
<Abstract><AbstractText Label="BACKGROUND" NlmCategory="BACKGROUND">Poultry workers are exposed to <sup>infected</sup> birds.</AbstractText>
<AbstractText Label="RESULTS" NlmCategory="RESULTS">Seroprevalence was 2.1%.</AbstractText></Abstract>
<AuthorList CompleteYN="Y"><Author ValidYN="Y"><LastName>Kandeel</LastName><ForeName>Amr</ForeName><Initials>A</Initials></Author>
<Author ValidYN="Y"><LastName>Gomaa</LastName><ForeName>Mokhtar R</ForeName></Author>
<Author ValidYN="Y"><CollectiveName>Egyptian HPAI Study Group</CollectiveName></Author></AuthorList></Article></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="pubmed">38000001</ArticleId><ArticleId IdType="doi">10.3201/eid2801.210001</ArticleId></ArticleIdList></PubmedData></PubmedArticle>""",
    "38000002": """
<PubmedArticle><MedlineCitation Status="MEDLINE" Owner="NLM"><PMID Version="1">38000002</PMID>
<Article PubModel="Print"><Journal><JournalIssue CitedMedium="Print"><PubDate><MedlineDate>1998 Spring</MedlineDate></PubDate></JournalIssue>
<ISOAbbreviation>J Infect</ISOAbbreviation></Journal>
<ArticleTitle>Influenza surveillance among farm workers in the Netherlands.</ArticleTitle>
<AuthorList><Author><LastName>Koopmans</LastName><ForeName>Marion</ForeName></Author></AuthorList></Article></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="pubmed">38000002</ArticleId></ArticleIdList></PubmedData></PubmedArticle>""",
    "38000003": """
<PubmedArticle><MedlineCitation><PMID Version="1">38000003</PMID>
<Article><Journal><JournalIssue><PubDate><Year>2020</Year></PubDate></JournalIssue><Title>Vaccine</Title></Journal>
<ArticleTitle></ArticleTitle><Abstract><AbstractText>An untitled record.</AbstractText></Abstract></Article></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="pubmed">38000003</ArticleId></ArticleIdList></PubmedData></PubmedArticle>""",
    "38000004": """
<PubmedArticle><MedlineCitation><PMID Version="1">38000004</PMID>
<Article><Journal><JournalIssue><PubDate><Year>2019</Year></PubDate></JournalIssue><Title>Lancet</Title></Journal>
<ArticleTitle>H5N1.</ArticleTitle></Article></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="pubmed">38000004</ArticleId></ArticleIdList></PubmedData></PubmedArticle>""",
    "38000005": """
<PubmedArticle><MedlineCitation><PMID Version="1">38000005</PMID>
<Article><Journal><JournalIssue><PubDate><Season>Winter</Season></PubDate></JournalIssue><Title>Occupational medicine</Title></Journal>
<ArticleTitle>Occupational exposure to H5N1 on dairy farms: a case series.</ArticleTitle>
<Abstract><AbstractText>Three farmers developed conjunctivitis.</AbstractText></Abstract>
<ArticleDate DateType="Electronic"><Year>2024</Year><Month>05</Month></ArticleDate></Article></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="pii">S0000</ArticleId><ArticleId IdType="doi">10.1093/occmed/kqae001</ArticleId></ArticleIdList></PubmedData></PubmedArticle>""",
}


def pubmed_esearch(params: dict) -> dict:
    start = int(params.get("retstart") or 0)
    size = int(params.get("retmax") or 0)
    return {"header": {"type": "esearch", "version": "0.3"},
            "esearchresult": {"count": str(TOTALS["pubmed"]), "retmax": str(size), "retstart": str(start),
                              "idlist": PUBMED_IDS[start:start + size], "querytranslation": "recorded"}}


def pubmed_efetch_xml(ids: list[str]) -> str:
    body = "".join(_PUBMED_ARTICLES[i] for i in ids if i in _PUBMED_ARTICLES)
    return ('<?xml version="1.0" ?>\n<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2024//EN" '
            '"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_240101.dtd">\n'
            f"<PubmedArticleSet>{body}\n</PubmedArticleSet>")


# ── OpenAlex ─────────────────────────────────────────────────────────────────
def _work(wid, title, doi=None, year=None, inv=None, authors=(), journal=None):
    return {"id": f"https://openalex.org/{wid}" if wid else "", "doi": doi, "title": title,
            "display_name": title, "publication_year": year, "abstract_inverted_index": inv,
            "authorships": [{"author_position": "first", "author": {"id": f"https://openalex.org/A{i}",
                                                                    "display_name": a}}
                            for i, a in enumerate(authors)],
            "primary_location": {"is_oa": False, "source": ({"display_name": journal} if journal else None)},
            "open_access": {"is_oa": False}}


#: What the title-and-abstract filter returns, in order.
OPENALEX_SCOPED = [
    _work("W2741809807", "Avian influenza A(H5N1) infection among poultry workers in Egypt",
          doi="https://doi.org/10.1371/journal.pone.0012345", year=2017,
          inv={"Poultry": [0], "workers": [1], "face": [2], "an": [3], "occupational": [4], "risk": [5],
               "of": [6], "H5N1": [7], "infection.": [8]},
          authors=["Amr Kandeel", "Mokhtar Gomaa"], journal="PLoS ONE"),
    _work("W3001", "Seroprevalence of H5N1 antibodies in backyard farmers", year=2019),
    _work("W3002", None, doi="https://doi.org/10.1000/untitled", year=2018),
    _work("W3003", "Flu", year=2001),
    _work("W3004", "Occupational exposure to highly pathogenic avian influenza viruses: a cohort study",
          doi="https://doi.org/10.1016/J.IJID.2020.01.001", year=2020,
          inv={"The": [0], "cohort": [1, 5], "followed": [2], "workers;": [3], "the": [4], "was": [6],
               "large.": [7]},
          authors=["Ann Smith"], journal="International Journal of Infectious Diseases"),
    _work("", "A work without an identifier, about avian influenza", year=2015),
]
#: What the default search (title, abstract and full text) returns by relevance: one work
#: the filter already returned, one it did not, one with an empty inverted index.
OPENALEX_FULLTEXT = [
    OPENALEX_SCOPED[4],
    _work("W3005", "Full-text match: H5N1 surveillance in live bird markets", year=2021, inv={}),
    _work("W3006", "Live bird market closures and human H7N9 cases",
          doi="http://dx.doi.org/10.1038/nature13000.", year=2014,
          inv={"Closures": [0], "cut": [1], "cases.": [2]}),
]


#: OpenAlex serves at most this many works a page here, whatever `per-page` asks, so that
#: the cursor of the populate turns with a cap of five.
OPENALEX_PAGE_MAX = 3


def openalex_page(params: dict) -> dict:
    size = min(int(params.get("per-page") or 25), OPENALEX_PAGE_MAX)
    if "page" not in params:
        # Paged by cursor: the title-and-abstract filter, or the default search read whole.
        scoped = "filter" in params
        works = OPENALEX_SCOPED if scoped else OPENALEX_FULLTEXT
        count = TOTALS["openalex"] if scoped else TOTALS["openalex_fulltext"]
        cursor = str(params.get("cursor") or "*")
        start = 0 if cursor == "*" else int(cursor.lstrip("o"))
        page = works[start:start + size]
        nxt = f"o{start + size}" if start + size < len(works) else None
        return {"meta": {"count": count, "db_response_time_ms": 12, "page": None, "per_page": size,
                         "next_cursor": nxt, "groups_count": None},
                "results": page, "group_by": []}
    pg = int(params.get("page") or 1)
    start = (pg - 1) * size
    return {"meta": {"count": TOTALS["openalex_fulltext"], "db_response_time_ms": 30, "page": pg,
                     "per_page": size, "groups_count": None},
            "results": OPENALEX_FULLTEXT[start:start + size], "group_by": []}


# ── Crossref ─────────────────────────────────────────────────────────────────
CROSSREF_ITEMS = [
    {"DOI": "10.1093/CID/CIX123", "title": ["Risk factors for H5N1 among poultry handlers"],
     "abstract": "<jats:p>We studied <jats:italic>handlers</jats:italic> in 2015.</jats:p>",
     "issued": {"date-parts": [[2016, 3]]}, "created": {"date-parts": [[2016, 1, 4]]},
     "author": [{"given": "Li", "family": "Wang"}, {"given": "Bo", "family": "Chen"}],
     "container-title": ["Clinical Infectious Diseases"], "published": {"date-parts": [[2016, 3]]}},
    {"DOI": "10.1000/xyz", "title": [], "created": {"date-parts": [[2010]]}},
    {"title": ["A paper without a DOI about avian influenza in workers"], "created": {"date-parts": [[2011]]}},
    {"DOI": "10.2000/abc", "title": ["Live bird market workers and zoonotic influenza: a review"],
     "published-print": {"date-parts": [[2012]]}, "created": {"date-parts": [[2013, 2, 2]]},
     "container-title": []},
    {"DOI": "https://doi.org/10.3000/DEF", "title": ["Short"], "created": {"date-parts": [[2014]]}},
    {"DOI": "10.4000/ghi", "title": ["Personal protective equipment use among cullers during HPAI outbreaks"],
     "abstract": "<p>Culling teams <b>rarely</b> wore respirators.</p>",
     "published-online": {"date-parts": [[2018, 7, 1]]}, "created": {"date-parts": [[2018, 6, 1]]},
     "author": [{"family": "Okafor"}], "container-title": ["Occupational Health"]},
]


def crossref_page(params: dict) -> dict:
    rows = int(params.get("rows") or 20)
    offset = int(params.get("offset") or 0)
    return {"status": "ok", "message-type": "work-list", "message-version": "1.0.0",
            "message": {"facets": {}, "total-results": TOTALS["crossref"],
                        "items": CROSSREF_ITEMS[offset:offset + rows], "items-per-page": rows,
                        "query": {"start-index": offset, "search-terms": params.get("query")}}}


# ── Europe PMC and its preprint facet ────────────────────────────────────────
EPMC_RESULTS = [
    {"id": "34567890", "source": "MED", "pmid": "34567890", "pmcid": "PMC8123456",
     "doi": "10.1186/S12889-021-11111-1",
     "title": "Knowledge, attitudes and practices on avian influenza among poultry workers.",
     "authorString": "Rahman M, Islam A, Hossain K.", "journalTitle": "BMC Public Health",
     "abstractText": "<h4>Background</h4>Poultry workers are at risk.<h4>Methods</h4>A survey.",
     "pubYear": "2021"},
    {"id": "33333333", "source": "MED", "pmid": "33333333", "doi": None,
     "title": "H5N1 seropositivity in live bird market vendors.", "abstractText": "Vendors were tested.",
     "pubYear": "2020"},
    {"id": "AGR123", "source": "AGR", "doi": "https://doi.org/10.5555/agr.1",
     "title": "Biosecurity on smallholder farms and avian influenza", "pubYear": ""},
    {"id": "ETH0001", "source": "ETH", "title": "A thesis on influenza with no identifier", "pubYear": "2019"},
    {"id": "44444444", "source": "MED", "pmid": "44444444", "title": "", "pubYear": "2018"},
    {"id": "55555555", "source": "MED", "pmid": "55555555", "doi": "10.1016/j.vaccine.2017.01.001",
     "title": "Vaccination of poultry workers against seasonal influenza",
     "abstractText": "<p>Unclosed tag about H5N1 vaccination", "pubYear": 2017},
]
PREPRINT_RESULTS = [
    {"id": "PPR123456", "source": "PPR", "doi": "10.1101/2023.01.01.23284000",
     "title": "Asymptomatic H5N1 infection in dairy workers: a preprint",
     "abstractText": "We report <i>three</i> cases.", "pubYear": "2023", "authorString": "Doe J."},
    {"id": None, "source": "PPR", "doi": "10.21203/rs.3.rs-111/v1",
     "title": "Research Square preprint on HPAI exposure in cullers", "pubYear": "2022"},
    {"id": "PPR999", "source": "PPR", "title": "Tiny", "pubYear": "2024"},
]


def europepmc_page(params: dict) -> dict:
    query = str(params.get("query") or "")
    preprints = query.endswith("AND (SRC:PPR)")
    results = PREPRINT_RESULTS if preprints else EPMC_RESULTS
    size = int(params.get("pageSize") or 25)
    cursor = str(params.get("cursorMark") or "*")
    start = 0 if cursor == "*" else int(cursor.lstrip("m"))
    out = {"version": "6.9", "hitCount": TOTALS["preprints" if preprints else "europepmc"],
           "request": {"queryString": query, "resultType": params.get("resultType"), "cursorMark": cursor,
                       "pageSize": size},
           "resultList": {"result": results[start:start + size]}}
    if start + size < len(results):
        out["nextCursorMark"] = f"m{start + size}"
    return out


# ── The wire ─────────────────────────────────────────────────────────────────
class RecordedResponse:
    def __init__(self, payload=None, body: str = "", status: int = 200):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.text = body or (json.dumps(self._payload) if payload is not None else "")
        self.content = self.text.encode()
        self.headers: dict = {}
        self.reason = "OK" if status < 400 else "Error"

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code} Error", response=self)


#: The source each call is filed under, by its host.
HOSTS = (("eutils.ncbi", "pubmed"), ("openalex", "openalex"), ("crossref", "crossref"),
         ("ebi.ac.uk", "europepmc"), ("europepmc", "europepmc"), ("semanticscholar", "semantic_scholar"),
         ("doaj.org", "doaj"), ("clinicaltrials", "clinicaltrials"), ("core.ac.uk", "core"),
         ("arxiv", "arxiv"), ("openaire", "openaire"))


def source_of(url: str, params: dict) -> str:
    """The source a call was made to; Europe PMC's preprint facet is its own source."""
    name = next((n for needle, n in HOSTS if needle in url), url)
    if name == "europepmc" and str(params.get("query") or "").endswith("AND (SRC:PPR)"):
        return "preprints"
    return name


class RecordedSources:
    """`requests.get` and `requests.post`, answered from the recordings above. Every call is
    kept as (method, url, params): the query string of a GET, the form or JSON body of a
    POST."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []

    def answer(self, url: str, params: dict) -> RecordedResponse:
        if "esearch.fcgi" in url:
            return RecordedResponse(pubmed_esearch(params))
        if "efetch.fcgi" in url:
            ids = [i for i in str(params.get("id") or "").split(",") if i]
            return RecordedResponse(body=pubmed_efetch_xml(ids))
        if "openalex" in url:
            return RecordedResponse(openalex_page(params))
        if "crossref" in url:
            return RecordedResponse(crossref_page(params))
        if "ebi.ac.uk" in url or "europepmc" in url:
            return RecordedResponse(europepmc_page(params))
        if "doaj.org" in url:
            return RecordedResponse({"results": [], "total": 0})
        if "clinicaltrials" in url:
            return RecordedResponse({"studies": [], "totalCount": 0})
        if "arxiv" in url:
            return RecordedResponse(body="<feed xmlns='http://www.w3.org/2005/Atom'></feed>")
        if "openaire" in url:
            return RecordedResponse({"results": [], "header": {}})
        if "semanticscholar" in url:
            return RecordedResponse({"data": [], "total": 0})
        if "core.ac.uk" in url:
            return RecordedResponse({"results": [], "totalHits": 0})
        return RecordedResponse({})

    def get(self, url, params=None, **kw):
        url, params = str(url), dict(params or {})
        self.calls.append(("GET", url, params))
        return self.answer(url, params)

    def post(self, url, data=None, json=None, **kw):              # noqa: A002 - the name requests uses
        url, params = str(url), dict(data or json or {})
        self.calls.append(("POST", url, params))
        return self.answer(url, params)

    def sent_to(self, source: str) -> list[list]:
        """The calls made to one source, in order, as JSON-ready lists."""
        return [[m, u, {k: v for k, v in sorted(p.items())}] for m, u, p in self.calls
                if source_of(u, p) == source]


def load_golden() -> dict:
    return json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))


# ── The populate, run against the recordings ─────────────────────────────────
#: The scenario the recorded populate runs on.
SID = "usr-wp32-recorded"
#: The five sources the live panel and the populate share, by the name the populate counts.
SHARED = ("pubmed", "openalex", "crossref", "europepmc", "preprints")


def run_recorded_populate(monkeypatch) -> dict:
    """Run the populate against `RecordedSources`, every cap at 5 (OpenAlex's cursor turns),
    and return what it did: the calls made to each shared source, the
    records it ingested from each (the arguments `_ingest_doc_direct` received, defaults
    applied, in order), the totals it noted, and its counters. Needs the test database."""
    import inspect
    import threading

    import requests
    from sqlalchemy import text

    import main
    from api import pipeline as P
    from api import relevance as R

    wire = RecordedSources()
    monkeypatch.setattr(requests, "get", wire.get)
    monkeypatch.setattr(requests, "post", wire.post)
    for key in ("NCBI_API_KEY", "OPENALEX_API_KEY", "CORE_API_KEY", "SEMANTIC_SCHOLAR_API_KEY",
                "PUBMED_EMAIL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(R, "_run_semantic_rerank_inline", lambda *a, **k: 0)
    monkeypatch.setattr(R, "_run_cross_encoder_rerank", lambda *a, **k: {})
    monkeypatch.setattr(P, "_run_clustering_background", lambda *a, **k: None)
    monkeypatch.setattr(P, "_precompute_user_kg", lambda *a, **k: None)
    # The work that follows a search (cross-encoder, maps) is not the search's fetching.
    monkeypatch.setattr(P, "_post_search_background", lambda *a, **k: None)
    monkeypatch.setattr(P, "EXHAUSTIVE_MAX_PER_SOURCE", 5)

    real_ingest = P._ingest_doc_direct
    sig = inspect.signature(real_ingest)
    ingested: dict[str, list] = {}
    lock = threading.Lock()

    def _recording_ingest(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        with lock:
            # Les options de l'envoi à la main (`insert_external_id`, `shared_text_of`) ne
            # concernent pas la recherche : laissées à None, elles ne font pas partie de
            # l'enregistrement d'avant leur ajout.
            row = {k: v for k, v in bound.arguments.items()
                   if not (k in ("insert_external_id", "shared_text_of") and v is None)}
            ingested.setdefault(bound.arguments["source"], []).append(row)
        return real_ingest(*args, **kwargs)
    monkeypatch.setattr(P, "_ingest_doc_direct", _recording_ingest)

    with main.engine.begin() as c:
        c.execute(text("DELETE FROM source_query_cache"))
        c.execute(text("INSERT INTO user_scenarios (id, name, query, mode, filters, search_strategy) "
                       "VALUES (:s, 'recorded answers', :q, 'boolean', CAST('{}' AS jsonb), CAST(:st AS jsonb))"),
                  {"s": SID, "q": BOOLEAN, "st": json.dumps({"general": BOOLEAN, "pubmed": BOOLEAN})})
    P._run_user_scenario_populate(SID, BOOLEAN, {}, max_results=5, include_live=True,
                                  auto_pipeline=False, force_live=True)
    job = P._user_scenario_populate_jobs.pop(SID, None) or {}
    figures = job.get("prisma_identification") or {}
    return {
        "requests": {s: wire.sent_to(s) for s in SHARED},
        "ingested": {s: ingested.get("preprint" if s == "preprints" else s, []) for s in SHARED},
        "totals": {k: v for k, v in sorted((figures.get("source_totals") or {}).items())},
        "records_by_source": {k: v for k, v in sorted((figures.get("records_by_source") or {}).items())},
        "outcomes": {k: v for k, v in sorted((figures.get("source_outcomes") or {}).items())},
        "status": job.get("status"),
    }
