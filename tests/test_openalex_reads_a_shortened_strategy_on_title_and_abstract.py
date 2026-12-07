"""OpenAlex reads a shortened strategy on title and abstract, like the strategy it stands for.

A strategy over OpenAlex's URL limit that cannot be split within its caps is sent in a
shortened ("reduced") form, wider than the strategy, whose records LiteRev checks again
against the whole strategy before it links them. The shortened form went to OpenAlex's
default search, which reads full texts too, and the search read every match: ISS bcf0
(HPAI, susceptibility and outcome by sex) gave 62,627 OpenAlex records on 7 November 2026,
where PubMed finds 2,026 for the same strategy on title and abstract, because "men",
"women", "mortality" and "influenza A virus" are in nearly every full text. Its corpus
was right (the re-check kept 6,020 articles across all databases), but the PRISMA line
was not, and OpenAlex's daily allowance was spent before the other searches could run.

The shortened form now goes through the title-and-abstract filter, as the whole strategy
or its parts do, and its records are still checked again (not native). A query with no
boolean at all (the keyword bag of a plain question) keeps the default search.
"""
import time

import pytest

pytest.importorskip("fastapi")

import requests

from api import pipeline as P
from api import search as S

SID = "usr-oareduced01"


def _block(tag: str, n: int, nested: int) -> str:
    terms = [f'"{tag} term{i:02d} phrase"' for i in range(n)]
    terms += [f"({tag}x{j} AND ({tag}y{j} OR {tag}z{j}))" for j in range(nested)]
    return "(" + " OR ".join(terms) + ")"


#: Two long blocks with nested groups (too many parts to split) and a short disease anchor.
LONG = " AND ".join([_block("aa", 60, 10), _block("bb", 60, 10), '(hpai OR h5n1 OR "bird flu")'])


def test_the_shortened_form_goes_through_the_title_and_abstract_filter():
    plan = S.openalex_source_query(LONG)
    assert plan["how"] == "reduced" and plan["param"] == "title_and_abstract"
    assert plan["native"] is False                    # its records are checked again
    assert "hpai" in plan["sent"][0]                  # the anchor survives the shortening
    # A plain question has no boolean: its keyword bag keeps the default search.
    kw = S.openalex_source_query("bird flu in farm workers")
    assert kw["how"] == "keywords" and kw["param"] == "search"


class _Answer:
    def __init__(self, payload):
        self._payload, self.status_code, self.headers = payload, 200, {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


def _work(i: int) -> dict:
    words = "An abstract long enough to be kept by the search about avian influenza".split()
    return {"id": f"https://openalex.org/W{i}", "title": f"Avian influenza in poultry workers {i}",
            "abstract_inverted_index": {w: [k] for k, w in enumerate(words)},
            "publication_year": 2024, "doi": None}


@pytest.fixture()
def openalex(monkeypatch):
    sent: list[dict] = []

    def _get(url, params=None, **_kw):
        assert "openalex" in str(url), url
        params = dict(params or {})
        sent.append(params)
        if params.get("sort"):                        # the ranked full-text pass
            page = int(params.get("page") or 1)
            return _Answer({"results": [_work(1000 + i) for i in range(3)] if page == 1 else [],
                            "meta": {"count": 3}})
        return _Answer({"results": [_work(i) for i in range(5)],
                        "meta": {"count": 5, "next_cursor": None}})

    monkeypatch.setattr(requests, "get", _get)
    monkeypatch.setattr(P, "_ingest_doc_direct", lambda **kw: (abs(hash(kw["external_id"])) % 10**9, True))
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    return sent


def test_the_search_reads_the_shortened_form_on_title_and_abstract_and_checks_it_again(openalex):
    plan = S.openalex_source_query(LONG)
    run = P.FederationRun(SID, max_results=50, cap_strategy=50, cap_ranked=10,
                          pipeline_callback=lambda *_a: None,
                          queries=P.SourceQueries(oa_plan=plan, openalex_parts=[]))
    run.title_abstract_sources.add("openalex")
    run.deadline = time.time() + 60

    source, _count = run.run_fetcher(P._fetch_openalex)

    assert source == "openalex"
    scoped = [p for p in openalex if "filter" in p]
    assert scoped and all(p["filter"] == "title_and_abstract.search:" + plan["sent"][0].replace(",", " ")
                          for p in scoped)
    # Nothing reads every full-text match: the only default search is the ranked pass, kept
    # to its cap.
    assert all(p.get("sort") for p in openalex if "search" in p)
    # Wider than the strategy, its records are not native: none is linked before the re-check.
    links = run.run_links.get("_fetch_openalex") or []
    assert links and not any(native for _doc, _src, native in links)
    assert not run.bool_native_ids
