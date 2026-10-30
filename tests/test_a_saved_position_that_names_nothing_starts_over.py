"""A saved reading position that names nothing of this round starts the source over, and a
split ClinicalTrials.gov query resumes part by part (audit remediation, WP-10).

The position a cut source keeps names the pass or the query part it was reading. When the
next round builds a different list (the boolean was split differently, a refused part had
been bisected), the saved position matched nothing: OpenAlex skipped every pass as "already
read", returned nothing without an error, and that empty answer was cached for twelve hours
(A1-02). ClinicalTrials.gov kept one page token for the whole source and applied it to
every part of a split query (A2-25, A1-13), and the preprint facet's cap forgot what the
earlier rounds had fetched (A2-26). These tests drive the real federation against simulated
APIs, as `test_a_failed_page_is_retried.py` does.
"""
import ast
import collections
import inspect
import json
import textwrap
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from sqlalchemy import text  # noqa: E402

import main  # noqa: E402
from search_tables import ensure_search_tables  # noqa: E402

QUERY = ('("poultry worker" OR veterinarian OR "farm worker" OR "abattoir worker") '
         'AND ("avian influenza" OR h5n1 OR hpai OR "highly pathogenic")')
SID = "usr-resume-start-over-01"
_ABSTRACT = "Seroprevalence of H5N1 antibodies among exposed poultry workers, long enough to keep."
#: The two parts the populate makes of QUERY under a 150-byte URL limit (see the fixture).
PART_1 = '(veterinarian OR "poultry worker") AND (h5n1 OR hpai OR "avian influenza" OR "highly pathogenic")'
PART_2 = '("farm worker" OR "abattoir worker") AND (h5n1 OR hpai OR "avian influenza" OR "highly pathogenic")'


class _Resp:
    def __init__(self, status=200, payload=None, body="", headers=None):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.text = body
        self.content = body.encode()
        self.headers = headers or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _study(tag: str, n: int) -> dict:
    return {"protocolSection": {
        "identificationModule": {"nctId": f"NCT{tag}{n:02d}",
                                 "briefTitle": f"Avian influenza among poultry workers, resume-{tag} trial {n}"},
        "descriptionModule": {"briefSummary": _ABSTRACT},
        "statusModule": {"startDateStruct": {"date": "2021-03"}}}}


class _Sources:
    """Every source answers "nothing found", except OpenAlex (two works on any call) and
    ClinicalTrials.gov, whose pages a test lays out per query part."""

    def __init__(self, tag: str):
        self.tag = tag
        self.calls: collections.Counter = collections.Counter()
        self.ct_calls: list[tuple] = []
        #: {query part: [(studies, next token), ...]}; a token names the next page's index.
        self.ct_pages: dict[str, list] = {}

    def get(self, url, params=None, **kw):
        url, params = str(url), dict(params or {})
        if "openalex" in url:
            self.calls["openalex"] += 1
            works = [{"id": f"https://openalex.org/W{self.tag}{i}",
                      "title": f"Avian influenza among poultry workers, resume-{self.tag} openalex {i}",
                      "publication_year": 2021, "doi": None,
                      "abstract_inverted_index": {w: [k] for k, w in enumerate(_ABSTRACT.split())}}
                     for i in range(2)]
            return _Resp(200, {"meta": {"count": 2, "next_cursor": None}, "results": works})
        if "clinicaltrials" in url:
            q, tok = params.get("query.term"), params.get("pageToken")
            self.ct_calls.append((q, tok))
            self.calls["clinicaltrials"] += 1
            pages = self.ct_pages.get(q) or []
            idx = int(tok.split("-")[-1]) if tok else 0
            if idx < len(pages):
                studies, nxt = pages[idx]
                payload = {"studies": studies, "totalCount": sum(len(p[0]) for p in pages)}
                if nxt:
                    payload["nextPageToken"] = nxt
                return _Resp(200, payload)
            return _Resp(200, {"studies": [], "totalCount": 0})
        if "eutils" in url and "esearch" in url:
            return _Resp(200, {"esearchresult": {"count": "0", "idlist": []}})
        if "crossref" in url:
            return _Resp(200, {"message": {"items": [], "total-results": 0}})
        if "europepmc" in url or "ebi.ac.uk" in url:
            return _Resp(200, {"resultList": {"result": []}, "hitCount": 0})
        if "doaj.org" in url:
            return _Resp(200, {"total": 0, "results": []})
        if "arxiv" in url:
            return _Resp(200, body="<feed xmlns='http://www.w3.org/2005/Atom'></feed>")
        if "openaire" in url:
            return _Resp(200, {"results": [], "header": {}})
        if "semanticscholar" in url:
            return _Resp(200, {"data": [], "total": 0})
        return _Resp(200, {})

    def post(self, url, data=None, json=None, **kw):              # noqa: A002 - the name requests uses
        url = str(url)
        if "efetch" in url:
            return _Resp(200, body="<PubmedArticleSet></PubmedArticleSet>")
        if "europepmc" in url or "ebi.ac.uk" in url:
            return _Resp(200, {"resultList": {"result": []}, "hitCount": 0})
        return _Resp(200, {"results": [], "totalHits": 0})


def _ingestion_works() -> bool:
    from api.sources import _ingest_doc_direct
    probe = "crossref:probe-resume-0001"
    try:
        did, _new = _ingest_doc_direct(
            source="crossref", title="Ingestion probe for the resume test, long enough",
            abstract="A probe document, inserted then deleted by the test.", year=2021,
            url=None, external_id=probe, doi=None)
    except Exception:                                    # noqa: BLE001
        return False
    try:
        with main.engine.begin() as c:
            if did is not None:
                c.execute(text("DELETE FROM document_chunk WHERE document_id = :d"), {"d": did})
            c.execute(text("DELETE FROM literature_document WHERE external_id = :e"), {"e": probe})
    except Exception:                                    # noqa: BLE001
        pass
    return did is not None


@pytest.fixture
def federation(db_conn, monkeypatch):
    import requests as _real_requests

    from api import pipeline as P
    from api import relevance as R

    created_chunk_table = ensure_search_tables(db_conn.cursor())
    with db_conn.cursor() as cur:
        # A suite-built table may have no sequence on `id`; the ingestion lets the base
        # number the new row (the same completion as tests/test_one_work_counts_once.py).
        cur.execute("SELECT column_default FROM information_schema.columns "
                    "WHERE table_name = 'literature_document' AND column_name = 'id'")
        row = cur.fetchone()
        if row is not None and row[0] is None:
            cur.execute("CREATE SEQUENCE IF NOT EXISTS literature_document_onework_seq START 900000000")
            cur.execute("ALTER TABLE literature_document ALTER COLUMN id "
                        "SET DEFAULT nextval('literature_document_onework_seq')")
        # The columns the ingestion writes on the title_abstract chunk, which a minimal
        # suite-built `document_chunk` lacks (then every record failed to ingest and the
        # federation could not be measured on a fresh database).
        for col, typ in (("token_count", "INTEGER"), ("chunk_weight", "DOUBLE PRECISION"),
                         ("metadata_json", "JSONB")):
            cur.execute(f"ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS {col} {typ}")
    tag = str(int(time.time() * 1000))[-7:]
    fake = _Sources(tag)
    monkeypatch.setattr(_real_requests, "get", fake.get)
    monkeypatch.setattr(_real_requests, "post", fake.post)
    monkeypatch.setattr(P, "_ncbi_get", lambda url, params, timeout=30, use_key=True: fake.get(url, params))
    monkeypatch.setenv("CORE_API_KEY", "")
    monkeypatch.setattr(P, "FETCH_RETRY_BACKOFF_S", (0.0, 0.0, 0.0))
    # A 150-byte URL limit: QUERY no longer fits whole, and the populate splits it in two
    # parts for ClinicalTrials.gov (PART_1, PART_2), as a long strategy is in production.
    monkeypatch.setattr(P, "URL_QUERY_MAX_ENCODED", 150)
    monkeypatch.setattr(R, "_run_semantic_rerank_inline", lambda *a, **k: 0)
    monkeypatch.setattr(R, "_run_cross_encoder_rerank", lambda *a, **k: {})
    monkeypatch.setattr(P, "_run_clustering_background", lambda *a, **k: None)
    monkeypatch.setattr(P, "_precompute_user_kg", lambda *a, **k: None)

    def _clean():
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM article_scenarios WHERE scenario_id = :s"), {"s": SID})
            c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": SID})
            c.execute(text("DELETE FROM source_query_cache"))
            c.execute(text("DELETE FROM source_fetch_cursor WHERE scenario_id = :s"), {"s": SID})
        try:
            with main.engine.begin() as c:
                c.execute(text("DELETE FROM document_chunk WHERE document_id IN (SELECT id FROM "
                               "literature_document WHERE title LIKE :t)"), {"t": f"%resume-{tag}%"})
                c.execute(text("DELETE FROM literature_document WHERE title LIKE :t"), {"t": f"%resume-{tag}%"})
        except Exception:                                # noqa: BLE001 - a schema without document_chunk
            pass

    main._ensure_source_fetch_cursor()      # created at startup (api/schema_boot.py)
    _clean()
    with main.engine.begin() as c:
        c.execute(text("INSERT INTO user_scenarios (id, name, query, article_count) "
                       "VALUES (:s, 'resume', :q, 0)"), {"s": SID, "q": QUERY})

    def run(force_live: bool = True, budget: float = 20.0):
        monkeypatch.setattr(P, "POPULATE_FEDERATION_BUDGET", budget)
        monkeypatch.setattr(P, "EXHAUSTIVE_FEDERATION_BUDGET", budget)
        P._run_user_scenario_populate(SID, QUERY, {}, max_results=300, include_live=True,
                                      auto_pipeline=False, force_live=force_live)
        return P._user_scenario_populate_jobs.get(SID) or {}

    yield run, fake, tag
    _clean()
    if created_chunk_table:
        with db_conn.cursor() as cur:
            cur.execute("DROP TABLE document_chunk")


def _cursor_rows() -> dict:
    with main.engine.connect() as c:
        return {r["fetcher"]: r["position"] for r in c.execute(text(
            "SELECT fetcher, position FROM source_fetch_cursor WHERE scenario_id = :s"),
            {"s": SID}).mappings().all()}


def _cache_records(fetcher: str) -> list:
    with main.engine.connect() as c:
        return c.execute(text("SELECT n_records FROM source_query_cache WHERE fetcher = :f"),
                         {"f": fetcher}).scalars().all()


def test_a_saved_openalex_position_that_names_no_pass_reads_from_the_start(federation, monkeypatch):
    """The position named a pass of another round. Before: every pass skipped as already
    read, OpenAlex `empty` without an error, and that nothing cached for twelve hours."""
    from api import pipeline as P
    if not _ingestion_works():
        pytest.skip("ingestion does not work on this schema: the records cannot be measured here")
    run, fake, _tag = federation
    foreign = {"kind": "scoped", "q": '("another question") AND (h5n1)', "cursor": "AoJ4", "page": 1,
               "fetched_pass": 400}
    monkeypatch.setattr(P, "_load_fetch_cursors", lambda sid, qhash: {
        "_fetch_openalex": {"position": json.dumps(foreign), "fetched": 400, "rounds": 1}})
    job = run(force_live=False)
    assert fake.calls["openalex"] >= 1, "OpenAlex must be queried, not skipped as already read"
    assert (job.get("source_outcomes") or {}).get("openalex") == "ok", job.get("source_outcomes")
    assert _cache_records("_fetch_openalex") == [2], "what is cached is the real answer, never an empty one"


def test_a_two_part_clinicaltrials_query_cut_after_part_one_reads_part_two_on_resume(federation):
    """Round one is cut by the budget while reading the first part (its page 1 answered, its
    page 2 never asked); the position kept names that part and its token. Round two resumes
    the first part from the token and then reads the second part, which the single token of
    before used to corrupt."""
    if not _ingestion_works():
        pytest.skip("ingestion does not work on this schema: the records cannot be measured here")
    run, fake, tag = federation
    fake.ct_pages = {PART_1: [([_study(tag, 1)], "page-1"), ([_study(tag, 2)], None)],
                     PART_2: [([_study(tag, 3)], None)]}
    # Round one under a 0.25 s budget: ClinicalTrials.gov answers page 1 of PART_1 at once,
    # notes its position, sleeps its 0.3 s between pages and finds the budget spent.
    job = run(force_live=True, budget=0.25)
    assert (job.get("source_outcomes") or {}).get("clinicaltrials") == "cut_by_budget", job.get("source_outcomes")
    pos = json.loads(_cursor_rows().get("_fetch_clinicaltrials") or "{}")
    assert (pos.get("q"), pos.get("pos"), pos.get("fetched_part")) == (PART_1, "page-1", 1), pos
    assert fake.ct_calls == [(PART_1, None)], fake.ct_calls
    # Round two, resumed: PART_1 from its token, then PART_2 from its start, to the end.
    fake.ct_calls.clear()
    job = run(force_live=False, budget=20.0)
    assert fake.ct_calls == [(PART_1, "page-1"), (PART_2, None)], fake.ct_calls
    assert (job.get("source_outcomes") or {}).get("clinicaltrials") == "ok", job.get("source_outcomes")
    assert "_fetch_clinicaltrials" not in _cursor_rows(), "a source read to the end forgets its position"


def test_every_part_reading_source_checks_its_position_against_this_rounds_parts():
    """Counted on the tree: the five sources that read a split boolean part by part go
    through `resume_within`, OpenAlex through `openalex_resume_within`, ClinicalTrials.gov
    notes a position per part named by its query, and the preprint facet's cap counts the
    earlier rounds (A2-26)."""
    from api import pipeline as P
    tree = ast.parse(textwrap.dedent(inspect.getsource(P._run_user_scenario_populate)))
    fetchers = {n.name: n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name.startswith("_fetch_")}
    for name in ("_fetch_semantic_scholar", "_fetch_doaj", "_fetch_clinicaltrials", "_fetch_arxiv",
                 "_fetch_openaire"):
        calls = {ast.unparse(c.func) for c in ast.walk(fetchers[name]) if isinstance(c, ast.Call)}
        assert "resume_within" in calls, f"{name} resumes from a position it does not check"
    oa_calls = {ast.unparse(c.func) for c in ast.walk(fetchers["_fetch_openalex"]) if isinstance(c, ast.Call)}
    assert "openalex_resume_within" in oa_calls
    assert "_oa_total = [_resume_fetched() if _oa_skip else 0]" in ast.unparse(fetchers["_fetch_openalex"])
    assert "_pp_fetched = _resume_fetched()" in ast.unparse(fetchers["_fetch_preprints"])
    ct_src = ast.unparse(fetchers["_fetch_clinicaltrials"])
    assert "'q': _ctq" in ct_src and "'fetched_part': _ct_fetched" in ct_src
    assert "_resume(None)" not in ct_src, "one token for every part"
