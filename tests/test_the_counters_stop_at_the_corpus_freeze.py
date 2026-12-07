"""Les compteurs servis s'arrêtent au gel du corpus, comme le corpus.

Confirmé par la relecture adversariale (deux lentilles, trois verdicts sur trois pour l'une),
et reproduit par elle sur la vraie fédération : une source coupée par le budget continue de
paginer en arrière-plan (`executor.shutdown(wait=False)`, voulu). Sa page tardive n'entre
plus dans le corpus ni dans les chiffres PRISMA (`_link_to_scenario` refuse après le gel),
mais `_inc` continuait d'écrire `ingested` et `sources` dans le job, et le statut final
publiait le dict vivant lui-même. Le statut servi après « done » affichait alors
« Sources interrogées : ... (crossref: 160) » au-dessus d'un `total_found` de 100, et
continuait de monter après la publication.

Ce test pilote la vraie fédération contre un `requests` simulé : Crossref sert une première
page pleine, puis sa seconde page n'est servie qu'APRÈS le gel du corpus ; le scoring attend
que cette page soit ingérée, pour que la publication finale vienne après elle. On lit le
statut publié, puis on le relit. L'ordre est tenu par des événements, non par l'horloge : le
test dormait deux secondes, et se sautait quand la machine servait la page avant le gel
(audit A10-10).
"""
from __future__ import annotations

import collections
import threading
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from sqlalchemy import text


BUDGET_S = 1.0
#: The longest any of the events below is waited for: a bound against a hang, never a pace.
WAIT_S = 30.0
P1_TITLED = 40
P2_ROWS = 25


class _Resp:
    def __init__(self, status=200, payload=None, body=""):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.text = body
        self.content = body.encode()
        self.headers = {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _empty_for(url: str) -> _Resp:
    if "openalex" in url:
        return _Resp(200, {"results": [], "meta": {"count": 0}})
    if "europepmc" in url:
        return _Resp(200, {"resultList": {"result": []}, "hitCount": 0})
    if "doaj.org" in url:
        return _Resp(200, {"results": []})
    if "clinicaltrials" in url:
        return _Resp(200, {"studies": []})
    if "arxiv" in url:
        return _Resp(200, body="<feed xmlns='http://www.w3.org/2005/Atom'></feed>")
    if "openaire" in url:
        return _Resp(200, {"results": [], "header": {}})
    if "biorxiv" in url:
        return _Resp(200, {"collection": [], "messages": [{"total": 0}]})
    if "semanticscholar" in url:
        return _Resp(200, {"data": [], "total": 0})
    if "core.ac.uk" in url:
        return _Resp(200, {"results": [], "totalHits": 0})
    if "eutils" in url:
        return _Resp(200, {"esearchresult": {"count": "0", "idlist": []}})
    return _Resp(200, {})


def _crossref_page(tag: str, page: int, size: int, titled: int) -> _Resp:
    items = [{
        "DOI": f"10.5555/freeze.{tag}.p{page}.{i}",
        "title": ([f"Avian influenza exposure among poultry workers, record {tag} {page}.{i}"]
                  if i < titled else []),
        "abstract": "An abstract long enough to pass the thirty character rule, twice over. " * 2,
        "created": {"date-parts": [[2023]]},
    } for i in range(size)]
    return _Resp(200, {"message": {"items": items, "total-results": 1_000_000}})


@pytest.fixture
def late_crossref(monkeypatch, engine):
    import requests as _real_requests

    from api import pipeline as P
    from api import relevance as R
    from api import sources as S

    tag = str(int(time.time() * 1000))[-8:]
    calls: collections.Counter = collections.Counter()
    frozen = threading.Event()             # the corpus is frozen
    page2_served = threading.Event()       # the late page has left the source
    page2_ingested = threading.Event()     # and its records are in the library
    late = [0]

    def _fake_get(url, **kw):
        key = str(url).split("?")[0]
        calls[key] += 1
        if "crossref" in str(url):
            if calls[key] == 1:
                return _crossref_page(tag, 1, 1000, P1_TITLED)
            # The second page waits for the freeze: it arrives after it, on any machine.
            assert frozen.wait(WAIT_S), "the corpus never froze"
            page2_served.set()
            return _crossref_page(tag, 2, P2_ROWS, P2_ROWS)
        return _empty_for(str(url))

    real_ingest = P._ingest_doc_direct

    def _ingest_counted(*a, **k):
        out = real_ingest(*a, **k)
        if f".{tag}.p2." in str(k.get("doi") or ""):
            late[0] += 1
            if late[0] == P2_ROWS:
                page2_ingested.set()
        return out

    monkeypatch.setattr(P, "_ingest_doc_direct", _ingest_counted)

    def _fake_post(url, **kw):
        calls[str(url).split("?")[0]] += 1
        return _empty_for(str(url))

    monkeypatch.setattr(_real_requests, "get", _fake_get)
    monkeypatch.setattr(_real_requests, "post", _fake_post)
    monkeypatch.setattr(S, "_ncbi_get", lambda url, params, timeout=30: _fake_get(url))
    monkeypatch.setattr(P, "_ncbi_get", lambda url, params, timeout=30: _fake_get(url))
    # The federation's budget is the larger of the two (an exhaustive search's is 45 min).
    monkeypatch.setattr(P, "POPULATE_FEDERATION_BUDGET", BUDGET_S)
    monkeypatch.setattr(P, "EXHAUSTIVE_FEDERATION_BUDGET", BUDGET_S)

    real_corpus_ids = P._boolean_corpus_ids
    corpus_reads = [0]

    def _corpus_ids_frozen(*a, **k):
        # The first read is the local library's, at the start; the second is the assembly,
        # and the freeze comes just before it.
        corpus_reads[0] += 1
        if corpus_reads[0] >= 2:
            frozen.set()
        return real_corpus_ids(*a, **k)

    monkeypatch.setattr(P, "_boolean_corpus_ids", _corpus_ids_frozen)

    def _slow_scoring(*a, **k):
        # The final publication comes after the late page's records are in the library.
        assert page2_ingested.wait(WAIT_S), "the late page was never ingested"
        return 0

    monkeypatch.setattr(R, "_run_semantic_rerank_inline", _slow_scoring)

    sid = "usr-freezecount01"
    with engine.begin() as c:
        c.execute(text("DELETE FROM article_scenarios WHERE scenario_id = :s"), {"s": sid})
        c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": sid})
        c.execute(text("DELETE FROM source_query_cache"))
        c.execute(text("INSERT INTO user_scenarios (id, name, query, article_count) "
                       "VALUES (:s, :n, :q, 0)"), {"s": sid, "n": "freeze counters", "q": "hpai"})

    def _run():
        P._run_user_scenario_populate(sid, '"avian influenza" AND "poultry workers"', {},
                                      max_results=2000, include_live=True, force_live=True)
        return P._user_scenario_populate_jobs.get(sid) or {}

    yield _run, sid, page2_served, page2_ingested
    with engine.begin() as c:
        c.execute(text("DELETE FROM article_scenarios WHERE scenario_id = :s"), {"s": sid})
        c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": sid})
        c.execute(text("DELETE FROM document_chunk WHERE document_id IN (SELECT id FROM literature_document "
                       "WHERE doi LIKE '10.5555/freeze.%')"))
        c.execute(text("DELETE FROM literature_document WHERE doi LIKE '10.5555/freeze.%'"))


def test_the_published_counters_do_not_move_after_the_freeze(late_crossref):
    import copy
    run, sid, page2_served, page2_ingested = late_crossref
    job = run()
    published = copy.deepcopy(job)
    from api import pipeline as P
    later = P._user_scenario_populate_jobs.get(sid) or {}

    assert page2_served.is_set(), "la seconde page n'a jamais été servie : le scénario n'est pas joué"
    assert page2_ingested.is_set(), "la page tardive n'a pas été ingérée avant la publication"

    figures = published.get("prisma_identification") or {}
    frozen_crossref = int((figures.get("records_by_source") or {}).get("crossref") or 0)
    assert frozen_crossref == P1_TITLED, figures.get("records_by_source")

    shown = int((published.get("sources") or {}).get("crossref") or 0)
    assert shown <= frozen_crossref, (
        f"le statut publié détaille crossref: {shown} au-dessus d'un total gelé de {frozen_crossref}")
    assert f"crossref: {shown}" in (published.get("message") or ""), published.get("message")

    for key in ("ingested", "errors", "sources", "total_found", "message"):
        assert later.get(key) == published.get(key), (
            f"`{key}` a encore bougé après la publication : {published.get(key)!r} -> {later.get(key)!r}")
