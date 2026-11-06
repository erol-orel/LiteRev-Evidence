"""A literature review keeps only what the databases returned for its search, and PubMed
receives a reviewer's strategy exactly as written.

Measured on 5 November 2026 on a systematic review's pasted PubMed strategy (Long COVID and
school participation, from 2015, without preprints):

- the review held about 150,000 records, 85,524 of them found in LiteRev's own library: the
  records every other search on the server had downloaded (the ISS reviews of COVID-19 in
  children, among others), matched by LiteRev's engine on title, abstract and full text
  with the field tags dropped. No database returned them for this search, so a systematic
  review could not report where they were identified, and its corpus changed with what
  other teams searched;
- PubMed received the strategy OR its untagged copy, which PubMed searches in all fields:
  55,492 records instead of the 14,296 the strategy finds as written.

Rules pinned here:
- `databases_only`: a literature review (`kind = review`), or any scenario whose filters
  say `databases_only`, keeps the records the databases returned, those the keyword sources
  sent being still filtered by the match (their ranking is loose), plus what PubMed and
  Europe PMC returned to the real boolean; never a record of the library that no database
  returned. Other scenarios keep the library's matches, as before.
- what the databases returned is kept round after round of the same query
  (`search_returned_docs`), so a search cut by its budget loses nothing it read; a search
  asked to read everything again starts over.
- when a source fails, a review keeps from before only what a database returned to the
  same query, never the library's matches an earlier version of the search had linked;
  a reviewer's decision stays whatever happens.
- `pubmed_source_query` widens only a PubMed variant the model wrote.
"""
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

import main
from api import pipeline as P
from api import search as S
from api.scenario_store import (KIND_PREDICTIVE, KIND_REVIEW, SCENARIO_CHILD_TABLES,
                                SCENARIO_COPY_PLAN, databases_only)

SID = "usr-dbonly-0001"
QUERY = '("wombat fever" OR wombatitis) AND (zookeeper OR "animal keeper")'
LONG = " A study long enough to be an abstract, about exposure, serology and follow-up in staff."

LIB_ONLY = 98931       # matches the search in the library; no database returns it
OA_MATCH = 98932       # OpenAlex returns it, and it matches
OA_LOOSE = 98933       # OpenAlex returns it to the boolean it received; the local match misses it
EPMC_NATIVE = 98934    # Europe PMC returns it to the real boolean; the local match misses it
EPMC_LATER = 98935     # Europe PMC returns it in a later round only
TITLES = {LIB_ONLY: "Wombat fever in zookeepers: a seroprevalence study",
          OA_MATCH: "Wombatitis outbreak among animal keeper staff",
          OA_LOOSE: "Kangaroo husbandry notes from a sanctuary",
          EPMC_NATIVE: "Marsupial zoonoses surveillance in sanctuaries",
          EPMC_LATER: "Serology of captive marsupial handlers"}


# ── the rules, pure ──────────────────────────────────────────────────────────

def test_a_literature_review_keeps_to_the_databases_and_the_filters_decide_for_any():
    assert databases_only({}, KIND_REVIEW) is True
    assert databases_only({}, KIND_PREDICTIVE) is False
    assert databases_only(None, None) is False, "an existing scenario keeps what it did"
    assert databases_only({"databases_only": True}, KIND_PREDICTIVE) is True
    assert databases_only({"databases_only": False}, KIND_REVIEW) is False
    assert databases_only({"databases_only": "true"}, None) is True
    # A search on the library alone has no database to keep to.
    assert databases_only({"databases_only": True}, KIND_REVIEW, include_live=False) is False


def test_the_returned_records_go_and_come_with_their_scenario():
    assert "search_returned_docs" in SCENARIO_CHILD_TABLES
    assert SCENARIO_COPY_PLAN.get("search_returned_docs") == "always"


@pytest.mark.parametrize("strategy", [
    '("avian influenza"[tiab] OR h5n1[tiab]) AND ("poultry worker*"[tiab] OR farmer*[tiab])',
    '("Child"[MeSH Terms] OR "child*"[Title/Abstract]) AND ("fatigue"[Title/Abstract])',
])
def test_pubmed_receives_a_reviewer_s_strategy_as_written(strategy):
    # Pasted: the strategy is its own PubMed variant, never OR-ed with its untagged copy.
    assert S.pubmed_source_query(strategy, strategy) == strategy
    assert S.pubmed_source_query(strategy, strategy, widen=False) == strategy
    # Without a PubMed variant of its own (the search page, before any scenario), the same.
    assert S.pubmed_source_query(strategy, None) == strategy


def test_a_pubmed_variant_the_model_wrote_is_still_widened():
    general = '("avian influenza" OR h5n1) AND (poultry worker* OR farmer*)'
    mesh = '"Influenza in Birds"[Majr] AND "Occupational Exposure"[Majr]'
    sent = S.pubmed_source_query(general, mesh)
    assert sent.startswith(f"({mesh}) OR (") and sent != mesh
    assert S.pubmed_source_query(general, mesh, widen=True) == sent
    assert S.pubmed_source_query(general, mesh, widen=False) == mesh


def test_the_cache_key_says_which_pubmed_query_was_sent():
    a = P._source_query_hash(QUERY, {}, 100, "exhaustive", boolean=QUERY)
    b = P._source_query_hash(QUERY, {}, 100, "exhaustive", boolean=QUERY, pubmed_as_written=True)
    assert a != b, "a new search must not replay PubMed's answer to the widened query"


def test_the_populate_widens_pubmed_only_for_the_model_s_variant():
    import inspect
    src = inspect.getsource(P._run_user_scenario_populate)
    assert "pubmed_source_query(_boolean, _pubmed_q, widen=_pubmed_by_model[0])" in src
    assert "pubmed_as_written=not _pubmed_by_model[0]" in src


# ── the search, end to end, against in-memory sources ───────────────────────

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


class _Sources:
    """OpenAlex and Europe PMC answer from memory; every other source finds nothing."""

    def __init__(self):
        self.oa_records = [OA_MATCH, OA_LOOSE]
        self.epmc_records = [EPMC_NATIVE]
        self.failing: set[str] = set()      # a source that answers 503, e.g. {"crossref"}

    def get(self, url, params=None, **kw):
        url, params = str(url), dict(params or {})
        if any(name in url for name in self.failing):
            return _Resp(503, {})
        if "europepmc" in url or "ebi.ac.uk" in url:
            res = [] if "SRC:PPR" in str(params.get("query", "")) else [
                {"pmcid": f"PMC{d}", "title": TITLES[d], "abstractText": TITLES[d] + LONG,
                 "pubYear": "2021"} for d in self.epmc_records]
            return _Resp(200, {"resultList": {"result": res}, "hitCount": len(res), "nextCursorMark": None})
        if "openalex" in url:
            res = [{"id": f"https://openalex.org/W{d}", "title": TITLES[d], "publication_year": 2021}
                   for d in self.oa_records]
            return _Resp(200, {"results": res, "meta": {"count": len(res), "next_cursor": None}})
        if "eutils" in url:
            return _Resp(200, {"esearchresult": {"count": "0", "idlist": []}})
        if "crossref" in url:
            return _Resp(200, {"message": {"items": [], "total-results": 0}})
        if "clinicaltrials" in url:
            return _Resp(200, {"studies": [], "totalCount": 0})
        if "arxiv" in url:
            return _Resp(200, body="<feed xmlns='http://www.w3.org/2005/Atom'></feed>")
        if "openaire" in url:
            return _Resp(200, {"results": [], "header": {}})
        if "semanticscholar" in url:
            return _Resp(200, {"data": [], "total": 0})
        if "doaj.org" in url:
            return _Resp(200, {"total": 0, "results": []})
        return _Resp(200, {})

    def post(self, url, data=None, json=None, **kw):              # noqa: A002 - the requests name
        return _Resp(200, {"results": [], "totalHits": 0})


def _ingest(**kw):
    """The sources' records are the seeded documents (`PMC<id>`, `W<id>`), already in the
    library: what a database returns that LiteRev holds already."""
    ext = str(kw.get("external_id") or "")
    for prefix in ("PMC", "W"):
        if ext.startswith(prefix) and ext[len(prefix):].isdigit() and int(ext[len(prefix):]) in TITLES:
            return int(ext[len(prefix):]), False
    return None, False


def _clean(cur):
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM search_returned_docs WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
    cur.execute("DELETE FROM document_chunk WHERE document_id BETWEEN 98930 AND 98940")
    cur.execute("DELETE FROM article_scenarios WHERE document_id BETWEEN 98930 AND 98940")
    cur.execute("DELETE FROM literature_document WHERE id BETWEEN 98930 AND 98940")
    cur.execute("DELETE FROM source_query_cache")
    cur.execute("DELETE FROM source_fetch_cursor WHERE scenario_id = %s", (SID,))


@pytest.fixture
def scenario(db_conn, monkeypatch):
    import requests as _real_requests

    from api import relevance as R

    fake = _Sources()
    monkeypatch.setattr(_real_requests, "get", fake.get)
    monkeypatch.setattr(_real_requests, "post", fake.post)
    monkeypatch.setattr(P, "_ncbi_get", lambda url, params, timeout=30, use_key=True: fake.get(url, params))
    monkeypatch.setattr(P, "_ingest_doc_direct", _ingest)
    monkeypatch.setattr(P, "FETCH_RETRY_BACKOFF_S", (0.0, 0.0, 0.0))
    monkeypatch.setenv("CORE_API_KEY", "")
    monkeypatch.setenv("LEXICAL_SEARCH_ENGINE", "like")
    monkeypatch.setattr(R, "_run_semantic_rerank_inline", lambda *a, **k: 0)
    monkeypatch.setattr(R, "_run_cross_encoder_rerank", lambda *a, **k: {})
    monkeypatch.setattr(P, "_run_clustering_background", lambda *a, **k: None)
    monkeypatch.setattr(P, "_precompute_user_kg", lambda *a, **k: None)
    strategy = json.dumps({"general": QUERY, "pubmed": QUERY, "explanation": "", "synonyms": [],
                           "input_kind": "boolean"})

    def make(kind, filters=None):
        with db_conn.cursor() as cur:
            _clean(cur)
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, article_count, "
                        "search_strategy, kind) VALUES (%s, 'Databases only', %s, 'boolean', %s::jsonb, 0, "
                        "%s::jsonb, %s)", (SID, QUERY, json.dumps(filters or {}), strategy, kind))
            for doc_id, title in TITLES.items():
                cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, "
                            "project_context, is_duplicate) VALUES (%s, %s, %s, 2021, 'openalex', "
                            "'literev', false)", (doc_id, title, title + LONG))

    def run(force_live=True, filters=None):
        P._run_user_scenario_populate(SID, QUERY, filters or {}, include_live=True, auto_pipeline=False,
                                      force_live=force_live)
        return P._user_scenario_populate_jobs.get(SID) or {}

    yield make, run, fake, db_conn
    with db_conn.cursor() as cur:
        _clean(cur)
    main._RERANK_JOBS.pop(SID, None)


def _linked(conn) -> set[int]:
    with conn.cursor() as cur:
        cur.execute("SELECT document_id FROM article_scenarios WHERE scenario_id = %s", (SID,))
        return {r[0] for r in cur.fetchall()}


def test_a_literature_review_holds_what_the_databases_returned_and_nothing_else(scenario):
    make, run, _fake, conn = scenario
    make(KIND_REVIEW)
    job = run()
    # What OpenAlex and Europe PMC returned to the real boolean stays, the local match missing
    # it or not; the library's own match, which no database returned, is not added.
    assert _linked(conn) == {OA_MATCH, OA_LOOSE, EPMC_NATIVE}
    fig = job.get("prisma_identification") or {}
    assert not fig.get("records_identified_library"), fig


def test_any_other_scenario_keeps_the_library_s_matches_as_before(scenario):
    make, run, _fake, conn = scenario
    make(None)
    run()
    assert _linked(conn) == {LIB_ONLY, OA_MATCH, OA_LOOSE, EPMC_NATIVE}


def test_the_filters_put_any_scenario_on_the_databases_alone(scenario):
    make, run, _fake, conn = scenario
    make(None, {"databases_only": True})
    run(filters={"databases_only": True})
    assert _linked(conn) == {OA_MATCH, OA_LOOSE, EPMC_NATIVE}


def test_what_a_database_returned_stays_from_one_round_to_the_next(scenario):
    make, run, fake, conn = scenario
    make(KIND_REVIEW)
    run()
    assert _linked(conn) == {OA_MATCH, OA_LOOSE, EPMC_NATIVE}
    # The next round of the same query (a search cut by its budget, resumed): Europe PMC now
    # returns another record. What the first round read is still the review's.
    # (A resumed source reads on from its cursor, not from the 12-hour cache of complete
    # answers, which would replay the first round: the cache is emptied to be that case.)
    fake.epmc_records = [EPMC_LATER]
    with conn.cursor() as cur:
        cur.execute("DELETE FROM source_query_cache")
    run(force_live=False)
    assert _linked(conn) == {OA_MATCH, OA_LOOSE, EPMC_NATIVE, EPMC_LATER}
    # Asked to read everything again, the search starts over: only what it returns now.
    fake.epmc_records = [EPMC_LATER]
    fake.oa_records = []
    run(force_live=True)
    assert _linked(conn) == {EPMC_LATER}


def _link_as_before(conn, *doc_ids, status=None):
    """The review as an earlier version of the search left it: library matches linked."""
    with conn.cursor() as cur:
        for d in doc_ids:
            cur.execute("INSERT INTO article_scenarios (document_id, scenario_id, screening_status) "
                        "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (d, SID, status))


def test_a_failed_source_does_not_bring_back_the_library_s_matches(scenario):
    # The rerun of 5 November 2026: a review whose earlier search had linked the library's
    # matches is searched again, and one source fails (CORE answered 500 or 429 on six of
    # them). A failed source used to keep everything the review held before the search, so
    # the library's matches would have stayed. Now only what a database returned stays.
    make, run, fake, conn = scenario
    make(KIND_REVIEW)
    _link_as_before(conn, LIB_ONLY, OA_MATCH)
    fake.failing = {"crossref"}
    job = run(force_live=True)
    assert (job.get("prisma_identification") or {}).get("source_outcomes", {}).get("crossref") == "error"
    assert _linked(conn) == {OA_MATCH, OA_LOOSE, EPMC_NATIVE}


def test_a_failed_source_keeps_what_a_database_returned_before(scenario):
    make, run, fake, conn = scenario
    make(KIND_REVIEW)
    run(force_live=True)
    assert _linked(conn) == {OA_MATCH, OA_LOOSE, EPMC_NATIVE}
    # Read again from the start, and OpenAlex fails this time: what it returned to the same
    # query before stays, until a later round reads it again.
    fake.failing = {"openalex"}
    run(force_live=True)
    assert _linked(conn) == {OA_MATCH, OA_LOOSE, EPMC_NATIVE}


def test_a_reviewer_s_decision_on_a_library_record_stays(scenario):
    make, run, fake, conn = scenario
    make(KIND_REVIEW)
    _link_as_before(conn, LIB_ONLY, status="included")
    fake.failing = {"crossref"}
    run(force_live=True)
    assert LIB_ONLY in _linked(conn), "a decision is a person's work: no search deletes it"
    fake.failing = set()
    run(force_live=True)
    assert LIB_ONLY in _linked(conn)


# ── CORE: a group of phrases alone made it answer 0 ──────────────────────────

def test_core_receives_each_phrase_as_its_words():
    q = '("risk perception"[tiab] OR "perceived risk"[tiab]) AND (mpox OR "monkey pox") NOT "kitchen pots"'
    # Flat groups, phrases in quotes (CORE reads a group nested in another as its last
    # element only), and no exclusion (a NOT block made it answer 0): LiteRev applies them.
    assert S.core_source_query(q) == '("risk perception" OR "perceived risk") AND (mpox OR "monkey pox")'
    # Operators spelled inside a phrase, hyphens and slashes stay inside quotes.
    sent = S.core_source_query('("fluids and secretions" OR "SARS-CoV-2" OR "ME/CFS") AND child*')
    assert '"fluids and secretions"' in sent and '"sars-cov-2"' in sent
    assert all(("-" not in w and "/" not in w) for w in sent.split('"')[::2]), sent
    assert S.core_source_query("bird flu in farm workers") == ""


def test_the_search_re_matches_what_core_returns():
    import inspect
    src = inspect.getsource(P._run_user_scenario_populate)
    assert "_core_q, _core_native = (_core_bool, False) if _core_bool else (_bool_query, False)" in src
