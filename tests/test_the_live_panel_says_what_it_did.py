"""The live panel says what it did and costs what it says (audit remediation, WP-09).

A rate-limited or failing PubMed showed as "no results" in the live panel: `_ncbi_get`
returned its last 429 response and the reader took the empty id list for an answer
(A2-01). The federation waited for every source after its 30 s cutoff, then threw their
answers away (A2-03). The panel searched a different question than the search it
previews: eight keywords to OpenAlex where the search sends the clean boolean, no year
bounds nor preprint exclusion for PubMed, preprints searched although excluded (A2-04).
A preview button launched the whole exhaustive search and the paid pipeline as soon as
one record was new (A2-05, A8-06). The "already in the library" check scanned the whole
table (A2-06). The plan and the search disagreed on OpenAlex, and the test pinned the
wrong side (A2-13). A split source is capped per query part while the PRISMA card said
one cap per source (A1-27). The LIKE fallback did not escape the `_` wildcard (A2-16),
and the strategy cache had no prompt version (A2-17).
"""
import inspect
import json
import pathlib
import threading
import time
import types

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import pipeline as P  # noqa: E402
from api import schema_boot as SB  # noqa: E402
from api import search as S  # noqa: E402
from api import sources as SRC  # noqa: E402
from conftest import ensure_document_columns, patch_app  # noqa: E402

SID = "usr-wp09-live-panel"
HDR = {"X-API-Key": "test-write-key"}
BOOLEAN = ('("Occupational Exposure"[mh] OR "poultry worker*"[tiab]) '
           'AND ("Influenza in Birds"[mh] OR "avian influenza"[tiab] OR "H5N1"[tiab])')
ROOT = pathlib.Path(__file__).resolve().parent.parent


# ── A2-01: a refused PubMed is an error, never "no results" ──────────────────
class _Resp:
    def __init__(self, status: int, body: dict | None = None):
        self.status_code = status
        self._body = body or {}
        self.reason = ""

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_ncbi_get_raises_on_a_refusal_that_outlasts_its_retries(monkeypatch):
    import requests
    calls: list = []
    monkeypatch.setattr(requests, "get", lambda url, params=None, timeout=None: calls.append(url) or _Resp(429))
    monkeypatch.setattr(requests, "post", lambda url, data=None, timeout=None: calls.append(url) or _Resp(429))
    monkeypatch.setattr(SRC, "_NCBI_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(SRC._time if hasattr(SRC, "_time") else time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="429"):
        SRC._ncbi_get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi", {"db": "pubmed", "term": "x"})
    assert len(calls) == 3, "three attempts, then the refusal is said, not returned"


def test_ncbi_get_retries_a_server_error_and_returns_the_answer_that_follows(monkeypatch):
    import requests
    answers = [_Resp(503), _Resp(200, {"esearchresult": {"count": "2", "idlist": ["1", "2"]}})]
    monkeypatch.setattr(requests, "get", lambda url, params=None, timeout=None: answers.pop(0))
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(SRC, "_NCBI_MIN_INTERVAL", 0.0)
    r = SRC._ncbi_get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi", {"db": "pubmed", "term": "x"})
    assert r.status_code == 200 and r.json()["esearchresult"]["idlist"] == ["1", "2"]


def test_a_pubmed_refusal_before_any_answer_is_a_source_error(monkeypatch):
    monkeypatch.setattr(SRC, "_ncbi_get", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("NCBI HTTP 429 after 3 attempts")))
    with pytest.raises(SRC.SourceFetchError):
        SRC._live_fetch_pubmed("avian influenza", 5)
    # After an esearch that answered, a failing esummary is still the partial fetch it was.
    seq = [_Resp(200, {"esearchresult": {"count": "306", "idlist": ["1"]}})]

    def _ncbi(url, params, timeout=12, use_key=True):
        if seq:
            return seq.pop(0)
        raise RuntimeError("NCBI HTTP 500 after 3 attempts")
    monkeypatch.setattr(SRC, "_ncbi_get", _ncbi)
    with pytest.raises(SRC.PartialSourceFetch) as exc:
        SRC._live_fetch_pubmed("avian influenza", 5)
    assert exc.value.total == 306


# ── A2-03: the cutoff is a cutoff ─────────────────────────────────────────────
def _quiet_sources(monkeypatch, **overrides):
    """Every live fetcher answers nothing, unless overridden."""
    for name in ("_live_fetch_pubmed", "_live_fetch_openalex", "_live_fetch_crossref",
                 "_live_fetch_europepmc", "_live_fetch_preprints"):
        monkeypatch.setattr(SRC, name, overrides.get(name, lambda q, n, **k: []))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def test_a_slow_source_does_not_hold_the_answer_past_the_cutoff(monkeypatch):
    def _slow(q, n, **k):
        time.sleep(2.0)
        return [{"title": "late", "source_name": "OpenAlex"}]
    _quiet_sources(monkeypatch, _live_fetch_openalex=_slow,
                   _live_fetch_pubmed=lambda q, n, **k: ([{"title": "fast", "doi": "10.1/fast", "source_name": "PubMed"}], 1))
    monkeypatch.setattr(SRC, "_ingest_doc_direct", lambda **k: (None, False))
    t0 = time.time()
    results, queried, raw, status = SRC._federated_live_search("avian influenza", 5, cutoff_s=0.2)
    assert time.time() - t0 < 1.5, "the federation waited for the slow source after its cutoff"
    assert status["OpenAlex"]["status"] == "timeout" and "OpenAlex" not in queried
    assert status["PubMed"]["status"] == "ok" and [r["title"] for r in results] == ["fast"]


def test_the_federation_manages_its_executor_by_hand():
    src = inspect.getsource(SRC._federated_live_search)
    assert "with concurrent.futures.ThreadPoolExecutor" not in src
    assert "executor.shutdown(wait=False, cancel_futures=True)" in src


# ── A2-04: the panel searches the question the search sends ──────────────────
def test_each_live_source_receives_the_query_the_search_builds():
    q = S.live_source_queries(BOOLEAN, BOOLEAN, {"year_min": 2015, "year_max": 2020, "exclude_preprints": True})
    portable = " ".join(S._strip_field_tags(BOOLEAN).split())
    assert "2015:2020[dp]" in q["PubMed"]["query"] and q["PubMed"]["query"].endswith("NOT preprint[pt]")
    assert q["OpenAlex"] == {"query": S._clean_boolean(portable), "how": "whole"}
    assert q["Crossref"]["query"] == S._plain_keywords(BOOLEAN) and q["Crossref"]["how"] == "keywords"
    from api.sources import epmc_query
    assert q["EuropePMC"]["query"] == f"({epmc_query(BOOLEAN)}) NOT SRC:PPR"
    assert q["Preprints"]["how"] == "skipped"
    # Without filters: no bounds, no exclusion, the preprint facet searched.
    q2 = S.live_source_queries(BOOLEAN, BOOLEAN, {})
    assert "[dp]" not in q2["PubMed"]["query"] and "preprint[pt]" not in q2["PubMed"]["query"]
    assert q2["Preprints"]["how"] == "whole" and "SRC:PPR" in q2["Preprints"]["query"]
    # A strategy with a PubMed variant: PubMed takes the union of the two, like the populate.
    q3 = S.live_source_queries(BOOLEAN, '"Influenza in Birds"[Majr]', {})
    assert q3["PubMed"]["query"].startswith('("Influenza in Birds"[Majr]) OR (')


def test_a_boolean_too_long_for_openalex_is_reduced_under_its_operator_cap():
    long = "(" + " OR ".join(f'"exposure term {i}"' for i in range(60)) + ") AND (" + \
        " OR ".join(f'"virus term {i}"' for i in range(60)) + ")"
    q = S.live_source_queries(long, long, {})
    assert q["OpenAlex"]["how"] == "reduced"
    assert S._count_operators(q["OpenAlex"]["query"]) <= S.OPENALEX_MAX_OPERATORS
    assert S._url_encoded_len(q["OpenAlex"]["query"]) <= S.URL_QUERY_MAX_ENCODED


def test_the_federation_hands_openalex_its_boolean_and_every_status_names_its_query(monkeypatch):
    seen: dict = {}

    def _oa(q, n, how="keywords"):
        seen["openalex"] = (q, how)
        return []
    _quiet_sources(monkeypatch, _live_fetch_openalex=_oa)
    _, _, _, status = SRC._federated_live_search(BOOLEAN, 5, pubmed_query=BOOLEAN, general_query=BOOLEAN,
                                                 filters={"exclude_preprints": True})
    portable = " ".join(S._strip_field_tags(BOOLEAN).split())
    assert seen["openalex"] == (S._clean_boolean(portable), "whole")
    assert status["OpenAlex"]["query_sent"] == S._clean_boolean(portable)
    assert status["PubMed"]["query_sent"].endswith("NOT preprint[pt]")
    assert status["Preprints"]["status"] == "skipped"
    assert all("query_sent" in st for st in status.values())


def test_the_openalex_fetcher_sends_a_boolean_as_the_search_does(monkeypatch):
    import requests
    seen: dict = {}

    def _get(url, params=None, headers=None, timeout=None):
        seen.update(params or {})
        return _Resp(200, {"results": []})
    monkeypatch.setattr(requests, "get", _get)
    SRC._live_fetch_openalex('"avian influenza" AND poultry', 5, how="whole")
    assert seen["filter"] == 'title_and_abstract.search:"avian influenza" AND poultry' and "search" not in seen
    SRC._live_fetch_openalex("avian influenza in poultry workers", 5)
    assert "search" in seen


# ── A2-13: the plan and the search agree on OpenAlex ─────────────────────────
def test_openalex_between_41_and_60_operators_is_split_by_the_plan_as_by_the_search():
    # 50 OR terms: 49 operators, well under the URL limit, over OpenAlex's operator cap.
    boolean = "(" + " OR ".join(f'"term {i}"' for i in range(50)) + ")"
    portable = " ".join(S._strip_field_tags(boolean).split())
    clean = S._clean_boolean(portable)
    assert S._url_encoded_len(clean) <= S.URL_QUERY_MAX_ENCODED
    assert S.OPENALEX_MAX_OPERATORS < S._count_operators(clean) <= 60
    assert S._url_source_fits_whole("openalex", clean) is False
    assert S._url_source_fits_whole("clinicaltrials", clean) is True
    plan = {r["source"]: r for r in S.source_query_plan(boolean)}
    assert plan["openalex"]["how"] == "parts" and plan["clinicaltrials"]["how"] == "whole"
    assert plan["openalex"]["sent"] == S._url_source_parts("openalex", portable)
    assert all(S._count_operators(p) <= S.OPENALEX_MAX_OPERATORS for p in plan["openalex"]["sent"])
    # The populate reads the same table.
    src = inspect.getsource(P._run_user_scenario_populate)
    assert '_url_source_fits_whole("openalex", _clean_bool)' in src
    assert '_url_source_parts("openalex", _portable_bool)' in src
    limits = S._url_source_limits("openalex")
    assert (limits["max_operators"], limits["max_parts"]) == (S.OPENALEX_MAX_OPERATORS, S.OPENALEX_SPLIT_MAX_PARTS)
    assert S._url_source_limits("doaj")["max_operators"] is None


# ── A2-16, A2-17: the LIKE terms and the strategy cache key ──────────────────
def test_the_like_terms_escape_their_wildcards_and_say_their_escape():
    assert S._like_escape("sars_cov%") == "sars\\_cov\\%"
    assert S._like_escape("a\\b") == "a\\\\b"
    params: dict = {}
    sql = S._boolean_ast_to_sql(("term", "sars_cov"), params, [0])
    assert params["bq_0"] == "%sars\\_cov%"
    assert sql.count("ESCAPE '\\'") == 3
    params = {}
    sql = S._boolean_ast_to_sql(("term", "h5n1 poultry_farm"), params, [0])
    assert params["bq_0"] == "%h5n1 poultry\\_farm%" and params["bq_0_w"] == "%h5n1%poultry\\_farm%"
    assert "ESCAPE '\\'" in sql
    # The natural-language fallback escapes its terms the same way.
    src = (ROOT / "api" / "search.py").read_text(encoding="utf-8")
    assert 'params[key] = f"%{_like_escape(term)}%"' in src
    assert src.count("{LIKE_ESCAPE_SQL}") >= 8


def test_the_strategy_cache_key_carries_the_prompt_version():
    v = S._STRATEGY_PROMPT_VERSION
    assert S._strategy_cache_key("avian influenza in poultry workers", False).startswith(f"n{v}:")
    assert S._strategy_cache_key('"avian influenza" AND poultry', True).startswith(f"b{v}:")
    long = '"avian influenza" AND (' + " OR ".join(f'"term {i}"' for i in range(400)) + ")"
    key = S._strategy_cache_key(long, True)
    assert key.startswith(f"b{v}:sha256:") and len(key) < 100
    # The version is read like the scoring question's, in the same table.
    assert S._scoring_question_cache_key("x").startswith(f"sq{S._SCORING_QUESTION_PROMPT_VERSION}:")


# ── A2-06: the library check is indexed ──────────────────────────────────────
def test_the_library_check_uses_indexed_lookups():
    src = inspect.getsource(SRC._federated_live_search)
    assert "external_id = ANY(CAST(:eids AS text[]))" in src
    assert "LOWER(doi) = ANY(CAST(:dois AS text[]))" in src
    assert "LOWER(external_id) = ANY" not in src
    ddl = inspect.getsource(SB._ensure_performance_indexes)
    assert "ix_litdoc_doi_lower ON literature_document (LOWER(doi))" in ddl


# ── A1-27: the PRISMA card says the cap is per query part ────────────────────
def test_the_prisma_card_says_a_split_source_is_capped_per_part():
    for loc in ("en", "fr"):
        text_ = (ROOT / "frontend" / "src" / "i18n" / "locales" / f"{loc}.ts").read_text(encoding="utf-8")
        assert "perSourceCapParts:" in text_ and "{sources}" in text_.split("perSourceCapParts:")[1].split("\n")[0]
    page = (ROOT / "frontend" / "src" / "components" / "ScenarioDetailPage.tsx").read_text(encoding="utf-8")
    assert 'scenarioDetail.prisma.perSourceCapParts' in page


# ── A2-05, A8-06: the preview launches nothing; the ingestion is an action ───
def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:
        return False


@pytest.fixture()
def scenario(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE"),
                         ("external_id", "TEXT"), ("title_norm", "TEXT"), ("source_type", "TEXT")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS similarity_score DOUBLE PRECISION")
        # A suite-built table may have no sequence on `id`; the ingestion lets the base
        # number the new row (the same completion tests/test_one_work_counts_once.py makes).
        cur.execute("SELECT column_default FROM information_schema.columns "
                    "WHERE table_name = 'literature_document' AND column_name = 'id'")
        row = cur.fetchone()
        if row is not None and row[0] is None:
            cur.execute("CREATE SEQUENCE IF NOT EXISTS literature_document_onework_seq START 900000000")
            cur.execute("ALTER TABLE literature_document ALTER COLUMN id "
                        "SET DEFAULT nextval('literature_document_onework_seq')")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE doi IN ('10.1/wp09-new', '10.1/wp09-old')"
                    " OR external_id IN ('10.1/wp09-new', '10.1/wp09-old', 'pmid:990901')")
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, search_strategy) "
                    "VALUES (%s, 'live panel', %s, 'boolean', %s::jsonb, %s::jsonb)",
                    (SID, BOOLEAN, json.dumps({"exclude_preprints": True}),
                     json.dumps({"general": BOOLEAN, "pubmed": BOOLEAN})))
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, doi, external_id, project_context)"
                    " VALUES (990901, 'An old paper already in the library', 'abstract', 'crossref',"
                    " '10.1/wp09-old', '10.1/wp09-old', 'literev')")
    main._user_scenario_populate_jobs.pop(SID, None)
    yield SID
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE doi IN ('10.1/wp09-new', '10.1/wp09-old')"
                    " OR external_id IN ('10.1/wp09-new', '10.1/wp09-old', 'pmid:990901')")
        if created:
            cur.execute("DROP TABLE document_chunk")


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


def test_a_preview_with_new_records_launches_no_search(scenario, monkeypatch):
    import api.scenarios as SC
    launched: list = []
    monkeypatch.setattr(SC, "_launch_populate_job", lambda *a, **k: launched.append(a) or "started")
    new = [{"title": "A new paper", "doi": "10.1/wp09-new", "year": 2024, "source_name": "Crossref",
            "external_id": "10.1/wp09-new"}]
    old = [{"title": "An old paper already in the library", "doi": "10.1/wp09-old", "year": 2020,
            "source_name": "Crossref", "external_id": "10.1/wp09-old"}]
    _quiet_sources(monkeypatch, _live_fetch_crossref=lambda q, n, **k: new + old,
                   _live_fetch_pubmed=lambda q, n, **k: (_ for _ in ()).throw(SRC.SourceFetchError("NCBI HTTP 429")))
    body = _client().post(f"/user-scenarios/{scenario}/search/live?max_per_source=5", headers=HDR).json()
    assert body["new_count"] == 1 and body["ingesting_background"] is False
    assert body["ingest"] == {"route": f"/user-scenarios/{scenario}/search/live/ingest", "new_count": 1}
    assert launched == [], "the preview started the exhaustive search"
    # The 429 of the PubMed spy: an error, and PubMed is not among the sources searched.
    assert body["source_status"]["PubMed"]["status"] == "error"
    assert "PubMed" not in body["sources_queried"]
    # The library check recognised the old paper by its DOI.
    by_title = {r["title"]: r for r in body["results"]}
    assert by_title["An old paper already in the library"]["in_local_db"] is True
    assert by_title["A new paper"]["in_local_db"] is False
    # The preprint facet was not searched: the scenario excludes preprints.
    assert body["source_status"]["Preprints"]["status"] == "skipped"


def test_ingesting_the_preview_adds_those_records_only(scenario, monkeypatch, db_conn):
    import api.relevance as R
    import api.scenarios as SC
    launched: list = []
    scored: list = []
    monkeypatch.setattr(SC, "_launch_populate_job", lambda *a, **k: launched.append(a) or "started")
    monkeypatch.setattr(R, "score_new_links", lambda sid: scored.append(sid) or True)
    records = [{"title": "A new paper", "abstract": "Its abstract.", "doi": "10.1/wp09-new", "year": 2024,
                "authors": ["Doe J", "Roe R"], "journal": "J", "url": "https://doi.org/10.1/wp09-new",
                "external_id": "10.1/wp09-new", "source_name": "Crossref", "in_local_db": False},
               {"title": "An old paper already in the library", "doi": "10.1/wp09-old", "year": 2020,
                "source_name": "Crossref", "external_id": "10.1/wp09-old"},
               {"title": "", "doi": None}]
    r = _client().post(f"/user-scenarios/{scenario}/search/live/ingest", json={"records": records}, headers=HDR)
    assert r.status_code == 200, r.text
    rep = r.json()
    assert (rep["added"], rep["already_in_corpus"], rep["failed"]) == (2, 0, 1)
    assert rep["scoring_started"] is True and scored == [scenario]
    assert launched == []
    with db_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = %s", (scenario,))
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT source FROM literature_document WHERE doi = '10.1/wp09-new'")
        assert cur.fetchone()[0] == "crossref"
    # The same records again: already in the corpus, nothing scored.
    rep2 = _client().post(f"/user-scenarios/{scenario}/search/live/ingest", json={"records": records[:2]}, headers=HDR).json()
    assert (rep2["added"], rep2["already_in_corpus"]) == (0, 2) and rep2["scoring_started"] is False
    # Bad payloads are refused, and the route needs the key.
    assert _client().post(f"/user-scenarios/{scenario}/search/live/ingest", json={"records": []}, headers=HDR).status_code == 422
    assert _client().post(f"/user-scenarios/{scenario}/search/live/ingest",
                          json={"records": [{"title": "x"}] * 201}, headers=HDR).status_code == 422
    assert _client().post(f"/user-scenarios/{scenario}/search/live/ingest", json={"records": records[:1]}).status_code in (401, 403)


def test_an_inclusion_committed_before_a_failing_record_keeps_its_corpus_mark(scenario, monkeypatch):
    """Each record commits its own link and inclusion, and the batch's one corpus-moved
    mark comes after the loop. A record that raised after another had committed its
    inclusion left the maps built on the relevant subset unmarked (WP-11 review)."""
    import api.double_blind as DB
    moved: list = []
    patch_app(monkeypatch, "mark_corpus_moved", lambda conn, sid: moved.append(sid))
    monkeypatch.setattr(SRC, "_ingest_doc_direct", lambda **k: (990901, False))
    monkeypatch.setattr(DB, "_write_ars_screening", lambda *a, **k: True)
    records = [{"title": "An old paper already in the library", "doi": "10.1/wp09-old"},
               {"title": "A record whose DOI is not a string", "doi": 12345}]
    with pytest.raises(AttributeError):
        SRC.ingest_live_records(scenario, records, include=True)
    assert moved == [scenario], "the inclusion already committed lost its corpus-moved mark"


def test_the_live_panel_no_longer_names_a_populate():
    src = inspect.getsource(SRC.search_live)
    assert "_launch_populate_job" not in src
    assert '"ingesting_background": False' in src
