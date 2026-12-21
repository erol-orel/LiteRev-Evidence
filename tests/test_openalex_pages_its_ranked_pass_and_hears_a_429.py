"""OpenAlex: a 429 is a rate limit, not a refused filter, and the ranked pass reads every rank
up to its cap.

- A 429 on the first page of the title-and-abstract pass (the per-second limit, or
  "Insufficient budget" without a key) went through the branch meant for a refused filter: the
  boolean was then sent to the default search (title, abstract AND full text) up to the
  strategy's cap, its records counted as native matches, and the card stopped saying "title and
  abstract". The source now fails on the 429 and resumes from its position.
- The ranked full-text pass pages by NUMBER, and OpenAlex reads the offset (page - 1) x per-page.
  Its last page asked for fewer records (`per-page` = what was left), so its offset pointed back
  into ranks already read, and the tail of the cap was never fetched (a part's cap of 500 read
  ranks 0-399, then 200-299 again). It keeps 200 per page and cuts the last page itself.
"""
import time

import pytest

pytest.importorskip("fastapi")

import requests

from api import pipeline as P

SID = "usr-oa429paging01"
BOOLEAN = '("avian influenza" OR h5n1) AND (poultry OR workers)'


class _Answer:
    def __init__(self, payload, status=200):
        self._payload, self.status_code, self.headers = payload, status, {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error", response=self)


def _work(i: int) -> dict:
    words = "An abstract long enough to be kept by the search about avian influenza".split()
    return {"id": f"https://openalex.org/W{i}", "title": f"Avian influenza in poultry workers {i}",
            "abstract_inverted_index": {w: [k] for k, w in enumerate(words)},
            "publication_year": 2024, "doi": None}


def _run(cap_strategy: int, cap_ranked: int) -> P.FederationRun:
    plan = {"sent": [BOOLEAN], "native": True, "param": "title_and_abstract", "how": "whole"}
    run = P.FederationRun(SID, max_results=cap_strategy, cap_strategy=cap_strategy, cap_ranked=cap_ranked,
                          pipeline_callback=lambda *_a: None,
                          queries=P.SourceQueries(oa_plan=plan, openalex_parts=[]))
    run.title_abstract_sources.add("openalex")
    run.deadline = time.time() + 60
    return run


@pytest.fixture()
def quiet(monkeypatch):
    ingested: list[str] = []

    def _ingest(**kw):
        ingested.append(kw["external_id"])
        return abs(hash(kw["external_id"])) % 10**9, True
    monkeypatch.setattr(P, "_ingest_doc_direct", _ingest)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    monkeypatch.setattr(P, "FETCH_RETRY_BACKOFF_S", (0.0, 0.0, 0.0))
    return ingested


def test_a_429_on_the_first_title_and_abstract_page_is_not_a_refused_filter(monkeypatch, quiet):
    sent: list[dict] = []

    def _get(url, params=None, **_kw):
        sent.append(dict(params or {}))
        return _Answer({"error": "Insufficient budget"}, status=429)
    monkeypatch.setattr(requests, "get", _get)
    run = _run(cap_strategy=500, cap_ranked=50)

    run.run_fetcher(P._fetch_openalex)

    assert "openalex" in run.title_abstract_sources, "the card keeps saying title and abstract"
    assert all("filter" in p for p in sent), "never sent to the full-text default search"
    assert "_fetch_openalex" in run.fetcher_errors and "429" in run.fetcher_errors["_fetch_openalex"]
    assert not quiet


def test_the_ranked_pass_reads_every_rank_up_to_its_cap(monkeypatch, quiet):
    ranked: list[dict] = []

    def _get(url, params=None, **_kw):
        params = dict(params or {})
        if params.get("sort"):                       # the ranked full-text pass
            ranked.append(params)
            size, page = int(params["per-page"]), int(params["page"])
            start = (page - 1) * size                # OpenAlex's offset
            return _Answer({"results": [_work(10_000 + r) for r in range(start, start + size)],
                            "meta": {"count": 5_000}})
        return _Answer({"results": [], "meta": {"count": 0, "next_cursor": None}})
    monkeypatch.setattr(requests, "get", _get)
    run = _run(cap_strategy=1_000, cap_ranked=500)

    run.run_fetcher(P._fetch_openalex)

    assert [int(p["per-page"]) for p in ranked] == [200, 200, 200]
    assert [int(p["page"]) for p in ranked] == [1, 2, 3]
    read = [x.rsplit("W", 1)[-1] for x in quiet]
    assert len(read) == 500 and set(read) == {str(10_000 + r) for r in range(500)}, \
        "ranks 0 to 499, each once: the tail is read, nothing past the cap"
