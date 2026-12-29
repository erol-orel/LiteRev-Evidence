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
import time

import pytest

pytest.importorskip("fastapi")

from sqlalchemy import text

import main
from api import pipeline as P
from api import schema_boot as SB
from api import search as S
from api import sources as SRC
from conftest import patch_app, app_client as _client, WRITE_HEADERS as HDR
from frontend_sources import scenario_page_source

SID = "usr-wp09-live-panel"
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
    slept: list = []
    monkeypatch.setattr(requests, "get", lambda url, params=None, timeout=None: calls.append(url) or _Resp(429))
    monkeypatch.setattr(requests, "post", lambda url, data=None, timeout=None: calls.append(url) or _Resp(429))
    monkeypatch.setattr(SRC, "_NCBI_MIN_INTERVAL", 0.0)
    monkeypatch.delenv("NCBI_API_KEY", raising=False)
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s))
    # A `requests` error carrying the refusal, never a RuntimeError: the populate's
    # `_with_retries` catches `requests.RequestException` only, and a RuntimeError cut its
    # outer retries (2 s, 4 s, Retry-After) off the PubMed esearch.
    with pytest.raises(requests.RequestException, match="429") as exc:
        SRC._ncbi_get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi", {"db": "pubmed", "term": "x"})
    assert isinstance(exc.value, requests.HTTPError) and exc.value.response.status_code == 429
    assert "eutils" not in str(exc.value), "the message never carries the URL, which carries the key"
    assert len(calls) == 3, "three attempts, then the refusal is said, not returned"
    assert slept == [0.6, 1.2], "no wait after the last attempt"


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
    # After an esearch that answered, a failing efetch (the populate's, which the panel now
    # shares, WP-32) is still the partial fetch it was.
    import requests
    monkeypatch.setattr(SRC, "_ncbi_get", lambda url, params, timeout=12, use_key=True: _Resp(
        200, {"esearchresult": {"count": "306", "idlist": ["1"]}}))
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp(500))
    monkeypatch.setattr(SRC, "_NCBI_MIN_INTERVAL", 0.0)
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
    # PubMed: the populate's term, exactly. A pasted strategy is its own PubMed variant,
    # sent as written: the reviewer's strategy is never OR-ed with its untagged copy, which
    # PubMed searches in all fields (`pubmed_source_query`).
    assert q["PubMed"]["query"] == f"(({BOOLEAN}) AND (2015:2020[dp])) NOT preprint[pt]"
    assert q["PubMed"]["query"] == S.pubmed_source_term(S.pubmed_source_query(BOOLEAN, BOOLEAN), 2015, 2020, True)
    assert q["OpenAlex"] == {"query": S._clean_boolean(portable), "how": "whole", "param": "title_and_abstract"}
    assert q["Crossref"]["query"] == S._plain_keywords(BOOLEAN) and q["Crossref"]["how"] == "keywords"
    from api.sources import epmc_query
    assert q["EuropePMC"]["query"] == (
        f"((TITLE_ABS:({epmc_query(BOOLEAN)})) NOT SRC:PPR) AND (PUB_YEAR:[2015 TO 2020])")
    assert q["Preprints"]["how"] == "skipped"
    # Without filters: no bounds, no exclusion, the preprint facet searched.
    q2 = S.live_source_queries(BOOLEAN, BOOLEAN, {})
    assert "[dp]" not in q2["PubMed"]["query"] and "preprint[pt]" not in q2["PubMed"]["query"]
    assert q2["Preprints"]["how"] == "whole" and "SRC:PPR" in q2["Preprints"]["query"]
    # A strategy with a PubMed variant: the union with the general boolean on titles
    # and abstracts, like the populate.
    q3 = S.live_source_queries(BOOLEAN, '"Influenza in Birds"[Majr]', {})
    assert q3["PubMed"]["query"] == f'("Influenza in Birds"[Majr]) OR ({S.pubmed_title_abstract(BOOLEAN)})'


def test_a_boolean_the_search_splits_is_previewed_reduced_under_its_operator_cap():
    long = "(" + " OR ".join(f'"exposure term {i}"' for i in range(60)) + ") AND (" + \
        " OR ".join(f'"virus term {i}"' for i in range(60)) + ")"
    q = S.live_source_queries(long, long, {})
    oa = S.openalex_source_query(long)
    # `how` is the search's: in parts. The preview runs one query, the reduced form under
    # the caps, through the parameter the parts travel by, and its note says so.
    assert oa["how"] == "parts" and q["OpenAlex"]["how"] == "parts"
    assert q["OpenAlex"]["param"] == "title_and_abstract"
    assert f"{len(oa['sent'])} parts" in q["OpenAlex"]["note"]
    assert S._count_operators(q["OpenAlex"]["query"]) <= S.OPENALEX_MAX_OPERATORS
    assert S._url_encoded_len(q["OpenAlex"]["query"]) <= S.URL_QUERY_MAX_ENCODED


def test_the_federation_hands_openalex_its_boolean_and_every_status_names_its_query(monkeypatch):
    seen: dict = {}

    def _oa(q, n, param=None):
        seen["openalex"] = (q, param)
        return []
    _quiet_sources(monkeypatch, _live_fetch_openalex=_oa)
    _, _, _, status = SRC._federated_live_search(BOOLEAN, 5, pubmed_query=BOOLEAN, general_query=BOOLEAN,
                                                 filters={"exclude_preprints": True})
    portable = " ".join(S._strip_field_tags(BOOLEAN).split())
    assert seen["openalex"] == (S._clean_boolean(portable), "title_and_abstract")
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
    SRC._live_fetch_openalex('"avian influenza" AND poultry', 5, param="title_and_abstract")
    assert seen["filter"] == 'title_and_abstract.search:"avian influenza" AND poultry' and "search" not in seen
    # The search's reduced form travels through `search`, as given, never as a keyword bag.
    seen.clear()
    SRC._live_fetch_openalex('("avian influenza" OR h5n1) AND poultry', 5, param="search")
    assert seen["search"] == '("avian influenza" OR h5n1) AND poultry' and "filter" not in seen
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
    # The populate reads the same function.
    src = inspect.getsource(P._run_user_scenario_populate)
    assert "openalex_source_query(_boolean, plain=_plain_q)" in src
    assert S.openalex_source_query(boolean)["sent"] == S._url_source_parts("openalex", portable)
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
    """Both halves of the check fold to lower case, as the panel compares them, and each
    reads its expression index: `ix_litdoc_external_id_lower` since WP-17, which is what let
    the external id be folded again without scanning the table (the index part of A2-06)."""
    sql = SRC.library_check_sql()
    assert "LOWER(external_id) = ANY(CAST(:eids AS text[]))" in sql
    assert "LOWER(doi) = ANY(CAST(:dois AS text[]))" in sql
    src = inspect.getsource(SRC._federated_live_search)
    assert "text(library_check_sql())" in src
    assert 'ext_ids.add(str(r["external_id"]).strip().lower())' in src
    assert "ix_litdoc_doi_lower ON literature_document (LOWER(doi))" in SB._DOI_LOWER_INDEX_SQL
    assert dict(SB.LIBRARY_INDEXES)["ix_litdoc_external_id_lower"].endswith(
        "ix_litdoc_external_id_lower ON literature_document (LOWER(external_id))")


def test_the_new_doi_index_is_built_without_blocking_writes():
    """The one index of the list that is NEW on the first restart, over the million rows
    of `literature_document`, while the searches relaunched at startup write to it. A
    plain CREATE INDEX inside a transaction holds a SHARE lock that suspends every insert
    and update for the whole build; CONCURRENTLY, on an AUTOCOMMIT connection, does not."""
    assert SB._DOI_LOWER_INDEX_SQL.startswith("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_litdoc_doi_lower ")
    perf = inspect.getsource(SB._ensure_performance_indexes)
    head = perf[:perf.index("for ddl in btree:")]
    assert "ix_litdoc_doi_lower" not in head.replace("`ix_litdoc_doi_lower` n'est PAS ici", ""), (
        "the DOI index is back in the transactional btree list")
    assert "_ensure_concurrent_index(DOI_LOWER_INDEX, _DOI_LOWER_INDEX_SQL)" in perf
    helper = inspect.getsource(SB._ensure_concurrent_index)
    assert 'isolation_level="AUTOCOMMIT"' in helper and "DROP INDEX CONCURRENTLY IF EXISTS" in helper


def test_an_invalid_leftover_index_is_rebuilt(db_conn, engine):
    """A build cut by a restart leaves an INVALID index that `IF NOT EXISTS` would take for
    present forever. Built on a scratch table, marked invalid, then ensured again."""
    table, name = "wp09_concurrent_index_probe", "ix_wp09_concurrent_index_probe"
    ddl = f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {table} (LOWER(doi)) WHERE doi IS NOT NULL"
    with db_conn.cursor() as cur:
        cur.execute(f"DROP TABLE IF EXISTS {table}")
        cur.execute(f"CREATE TABLE {table} (id BIGINT PRIMARY KEY, doi TEXT)")
        cur.execute(f"INSERT INTO {table} VALUES (1, '10.1/A'), (2, NULL)")
    try:
        assert SB._ensure_concurrent_index(name, ddl) == "ok"

        def valid():
            with db_conn.cursor() as cur:
                cur.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", (name,))
                row = cur.fetchone()
            return row[0] if row else None
        assert valid() is True
        try:
            with db_conn.cursor() as cur:
                cur.execute("UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(%s)", (name,))
        except Exception as e:                               # noqa: BLE001 - not a superuser
            pytest.skip(f"cannot mark an index invalid here ({e})")
        assert valid() is False
        assert SB._ensure_concurrent_index(name, ddl) == "ok"
        assert valid() is True, "the invalid leftover was kept"
    finally:
        with db_conn.cursor() as cur:
            cur.execute(f"DROP TABLE IF EXISTS {table}")


# ── The live panel's pills: a source the filters leave out did not fail ──────
def test_a_skipped_source_is_shown_neutral_not_as_a_failure():
    page = scenario_page_source()
    pills = page[page.index("Object.entries(liveData.source_status).map"):]
    pills = pills[:pills.index("</span>")]
    neutral = next(line for line in pills.splitlines() if '"bg-white/5 text-forest-400"' in line)
    assert 'st.status === "skipped"' in neutral, "a skipped source falls through to the failure style"
    assert 'st.status === "empty"' in neutral


# ── A1-27: the PRISMA card says the cap is per query part ────────────────────
def test_the_prisma_card_says_a_split_source_is_capped_per_part():
    for loc in ("en", "fr"):
        text_ = (ROOT / "frontend" / "src" / "i18n" / "locales" / f"{loc}.ts").read_text(encoding="utf-8")
        assert "perSourceCapParts:" in text_ and "{sources}" in text_.split("perSourceCapParts:")[1].split("\n")[0]
    page = scenario_page_source()
    assert 'scenarioDetail.prisma.perSourceCapParts' in page


# ── A2-05, A8-06: the preview launches nothing; the ingestion is an action ───


#: The records the fixtures write, removed before and after.
_DOIS = "('10.1/wp09-new', '10.1/wp09-old', '10.32388/wp09pp')"
_EIDS = "('10.1/wp09-new', '10.1/wp09-old', 'pmid:990901', 'PPR990902')"


@pytest.fixture()
def scenario(db_conn, engine):
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_additions WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE doi IN " + _DOIS + " OR external_id IN " + _EIDS)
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
        cur.execute("DELETE FROM scenario_additions WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE doi IN " + _DOIS + " OR external_id IN " + _EIDS)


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
        cur.execute("SELECT source, authors FROM literature_document WHERE doi = '10.1/wp09-new'")
        # The authors stored as the search stores them (`stored_authors`, WP-32).
        assert cur.fetchone() == ("crossref", "Doe J; Roe R")
    # The same records again: already in the corpus, nothing scored.
    rep2 = _client().post(f"/user-scenarios/{scenario}/search/live/ingest", json={"records": records[:2]}, headers=HDR).json()
    assert (rep2["added"], rep2["already_in_corpus"]) == (0, 2) and rep2["scoring_started"] is False
    # Bad payloads are refused, and the route needs the key.
    assert _client().post(f"/user-scenarios/{scenario}/search/live/ingest", json={"records": []}, headers=HDR).status_code == 422
    assert _client().post(f"/user-scenarios/{scenario}/search/live/ingest",
                          json={"records": [{"title": "x"}] * (SRC.LIVE_INGEST_MAX_RECORDS + 1)},
                          headers=HDR).status_code == 422
    assert _client().post(f"/user-scenarios/{scenario}/search/live/ingest", json={"records": records[:1]}).status_code in (401, 403)


def test_a_record_added_from_the_panel_outlives_the_next_search(scenario, monkeypatch, db_conn):
    """The button promises "added to the corpus". The links it made were neither a
    reviewer's decision nor in `scenario_additions`, so the next search, or the populate
    relaunched at a restart, deleted every one its strategy did not match: a Crossref
    keyword hit, a record without an abstract. They are now additions by hand, kept by
    `_set_scenario_corpus` and counted on the PRISMA card's line."""
    import api.relevance as R
    monkeypatch.setattr(R, "score_new_links", lambda sid: True)
    rec = {"title": "A new paper", "doi": "10.1/wp09-new", "year": 2024, "source_name": "Crossref",
           "external_id": "10.1/wp09-new"}
    rep = _client().post(f"/user-scenarios/{scenario}/search/live/ingest", json={"records": [rec]},
                         headers=HDR).json()
    assert rep["added"] == 1
    doc_id = rep["records"][0]["id"]
    # A search whose strategy matches none of it: the link stays, as an addition by hand.
    S._set_scenario_corpus(scenario, [], allow_empty=True)
    with db_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = %s AND document_id = %s",
                    (scenario, doc_id))
        assert cur.fetchone()[0] == 1, "the next search deleted a record the reviewer added"
        cur.execute("SELECT filename FROM scenario_additions WHERE scenario_id = %s AND document_id = %s",
                    (scenario, doc_id))
        assert cur.fetchone() == (SRC.LIVE_PANEL_ADDITION,)
    assert S._kept_link_counts(scenario, [])["added"] >= 1


def test_the_prisma_line_of_added_records_names_both_ways_to_add_one():
    """A record added from the panel is counted on the PRISMA card's "added by hand" line
    (`kept_added_links`). The line named an uploaded file only: forty Crossref hits added
    with the button, and never a file, read "added by hand (uploaded file)", a provenance
    they never had."""
    names = {"en": ("uploaded file", "live search panel"),
             "fr": ("fichier déposé", "panneau de recherche en direct")}
    for loc, (upload, panel) in names.items():
        text_ = (ROOT / "frontend" / "src" / "i18n" / "locales" / f"{loc}.ts").read_text(encoding="utf-8")
        line = text_.split("keptAddedLinks:")[1].split("\n")[0]
        assert upload in line and panel in line, f"{loc}: {line}"
    # The same predicate counts both, so one line for both is the truth.
    assert "scenario_additions" in inspect.getsource(SRC.ingest_live_records)
    assert "kept_added_links=_kept.get(\"added\", 0)" in inspect.getsource(P)


def test_a_preprint_added_from_the_panel_is_stored_as_the_search_stores_it(scenario, monkeypatch, db_conn):
    """The preprint facet is "Preprints" in the panel and `preprint` in the library: stored
    as `preprints` with the type `article`, a Qeios preprint read as a published paper to
    `preprint_sql`, and a scenario that excludes preprints kept it."""
    import api.relevance as R
    monkeypatch.setattr(R, "score_new_links", lambda sid: True)
    assert SRC._live_record_source("Preprints") == "preprint"
    # A short title: a suite-built `document_chunk` has no column for the chunk the
    # ingestion writes from thirty characters on.
    rec = {"title": "A Qeios preprint", "doi": "10.32388/wp09pp",
           "journal": "Preprint", "url": "https://europepmc.org/article/PPR/PPR990902",
           "external_id": "PPR990902", "source_name": "Preprints"}
    rep = _client().post(f"/user-scenarios/{scenario}/search/live/ingest", json={"records": [rec]},
                         headers=HDR).json()
    assert rep["added"] == 1, rep
    with db_conn.cursor() as cur:
        cur.execute(f"SELECT d.source, d.source_type, {S.preprint_sql('d')} FROM literature_document d "
                    "WHERE d.doi = '10.32388/wp09pp'")
        assert cur.fetchone() == ("preprint", "preprint", True)


def test_the_ingest_takes_everything_a_preview_can_show(scenario, monkeypatch):
    """Five sources of fifty: a preview can show 250 new records, and the button sends them
    all in one call. The route refused more than 200, so the button failed outright."""
    assert SRC.LIVE_INGEST_MAX_RECORDS >= SRC.LIVE_PREVIEW_MAX_PER_SOURCE * len(S.live_source_queries(BOOLEAN))
    for fn in (SRC._live_fetch_pubmed, SRC._live_fetch_openalex, SRC._live_fetch_crossref,
               SRC._live_fetch_europepmc, SRC._live_fetch_preprints):
        assert "min(max_results, LIVE_PREVIEW_MAX_PER_SOURCE)" in inspect.getsource(fn), fn.__name__
    seen: list = []
    monkeypatch.setattr(SRC, "ingest_live_records", lambda sid, recs, include=False, by=None: seen.append(len(recs)) or {})
    r = _client().post(f"/user-scenarios/{scenario}/search/live/ingest",
                       json={"records": [{"title": f"t{i}"} for i in range(SRC.LIVE_INGEST_MAX_RECORDS)]},
                       headers=HDR)
    assert r.status_code == 200 and seen == [SRC.LIVE_INGEST_MAX_RECORDS]


def test_an_inclusion_committed_before_a_failing_record_keeps_its_corpus_mark(scenario, monkeypatch):
    """Each record commits its own link and inclusion, and the batch's one corpus-moved
    mark comes after the loop. A record that raised after another had committed its
    inclusion left the maps built on the relevant subset unmarked (WP-11 review)."""
    import api.double_blind as DB
    moved: list = []
    patch_app(monkeypatch, "mark_corpus_moved", lambda conn, sid: moved.append(sid))
    monkeypatch.setattr(SRC, "_ingest_doc_direct", lambda **k: (990901, False))
    # The level of what the inclusion did (WP-13's `_write_ars_screening` returns it): it
    # moved the relevant subset.
    from api.scenario_store import CORPUS_MOVED
    monkeypatch.setattr(DB, "_write_ars_screening", lambda *a, **k: CORPUS_MOVED)
    records = [{"title": "An old paper already in the library", "doi": "10.1/wp09-old"},
               {"title": "A record whose DOI is not a string", "doi": 12345}]
    with pytest.raises(AttributeError):
        SRC.ingest_live_records(scenario, records, include=True)
    assert moved == [scenario], "the inclusion already committed lost its corpus-moved mark"


def test_the_live_panel_no_longer_names_a_populate():
    src = inspect.getsource(SRC.search_live)
    assert "_launch_populate_job" not in src
    assert '"ingesting_background": False' in src


# ── A2-04, A2-13: the plan and the panel show what the populate sends ───────────
#: Over OpenAlex's operator cap, within the URL, and unsplittable within its caps (64 parts
#: needed, 24 allowed): the search sends it WHOLE and halves it on a refusal.
SIX_BY_TWELVE = " AND ".join("(" + " OR ".join(f"{c}{i}" for i in range(12)) + ")" for c in "abcdef")
#: Over the URL limit and unsplittable: the search sends the reduced form under the URL
#: limit only, through `search`, and the PRISMA card names it.
THREE_BY_FORTY = " AND ".join("(" + " OR ".join(f'"{c} term {i}"' for i in range(40)) + ")"
                              for c in ("exposure", "virus", "worker"))
#: Within the URL, over the operator cap, split in parts under it.
FIFTY_OR = "(" + " OR ".join(f'"term {i}"' for i in range(50)) + ")"
POP_SID = "usr-wp09-plan-is-populate"
#: A main boolean and an OR facet: the populate widens every source's query with the
#: facet, where the plan and the panel used to read the main boolean alone.
MAIN = '("avian influenza" OR h5n1) AND ("poultry worker" OR farmer)'
OR_FACET = '("bird flu" OR h5n6) AND veterinarian'
#: A natural-language OR facet, and the translation the strategy cache holds for it.
NATURAL_FACET = "bird flu among veterinarians wp09"
NATURAL_FACET_STRATEGY = {"general": '("bird flu" OR h5n6) AND (veterinarian OR "animal health worker")',
                          "pubmed": '"Influenza in Birds"[mh] AND veterinarian*[tiab]'}


class _WireResp:
    def __init__(self, payload=None, body=""):
        self.status_code = 200
        self._payload = payload if payload is not None else {}
        self.text = body
        self.content = body.encode()
        self.headers: dict = {}
        self.reason = ""

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class _Wire:
    """Every external API answers nothing; what each one is SENT is kept."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, params=None, **kw):
        url, params = str(url), dict(params or {})
        self.calls.append((url, params))
        if "openalex" in url:
            return _WireResp({"results": [], "meta": {"count": 0, "next_cursor": None}})
        if "europepmc" in url or "ebi.ac.uk" in url:
            return _WireResp({"resultList": {"result": []}, "hitCount": 0, "nextCursorMark": None})
        if "crossref" in url:
            return _WireResp({"message": {"items": [], "total-results": 0}})
        if "doaj.org" in url:
            return _WireResp({"results": [], "total": 0})
        if "clinicaltrials" in url:
            return _WireResp({"studies": [], "totalCount": 0})
        if "arxiv" in url:
            return _WireResp(body="<feed xmlns='http://www.w3.org/2005/Atom'></feed>")
        if "openaire" in url:
            return _WireResp({"results": [], "header": {}})
        if "semanticscholar" in url:
            return _WireResp({"data": [], "total": 0})
        if "eutils" in url:
            return _WireResp({"esearchresult": {"count": "0", "idlist": []}})
        return _WireResp({})

    def post(self, url, data=None, json=None, **kw):              # noqa: A002 - the name requests uses
        url = str(url)
        self.calls.append((url, dict(data or json or kw.get("params") or {})))
        if "europepmc" in url or "ebi.ac.uk" in url:
            return _WireResp({"resultList": {"result": []}, "hitCount": 0, "nextCursorMark": None})
        return _WireResp({"results": [], "totalHits": 0})

    def sent(self, needle: str, key: str) -> list[str]:
        return [str(p[key]) for u, p in self.calls if needle in u and key in p]


@pytest.fixture()
def populate(db_conn, monkeypatch, engine):
    import requests as _real_requests

    import api.relevance as R
    wire = _Wire()
    monkeypatch.setattr(_real_requests, "get", wire.get)
    monkeypatch.setattr(_real_requests, "post", wire.post)
    monkeypatch.setattr(P, "_ncbi_get", lambda url, params, timeout=30, use_key=True: wire.get(url, params))
    monkeypatch.setenv("CORE_API_KEY", "")
    monkeypatch.setattr(R, "_run_semantic_rerank_inline", lambda *a, **k: 0)
    monkeypatch.setattr(R, "_run_cross_encoder_rerank", lambda *a, **k: {})
    monkeypatch.setattr(P, "_run_clustering_background", lambda *a, **k: None)
    monkeypatch.setattr(P, "_precompute_user_kg", lambda *a, **k: None)

    def _clean():
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM article_scenarios WHERE scenario_id = :s"), {"s": POP_SID})
            c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": POP_SID})
            c.execute(text("DELETE FROM source_query_cache"))

    def run(boolean: str, filters: dict, sub_queries: list | None = None) -> dict:
        _clean()
        wire.calls.clear()
        with main.engine.begin() as c:
            c.execute(text("INSERT INTO user_scenarios (id, name, query, mode, filters, search_strategy, "
                           "sub_queries, combinator) VALUES (:s, 'plan is populate', :q, 'boolean', "
                           "CAST(:f AS jsonb), CAST(:st AS jsonb), CAST(:sq AS jsonb), :cb)"),
                      {"s": POP_SID, "q": boolean, "f": json.dumps(filters),
                       "st": json.dumps({"general": boolean, "pubmed": boolean}),
                       "sq": json.dumps(sub_queries) if sub_queries else None,
                       "cb": "union" if sub_queries else None})
        P._run_user_scenario_populate(POP_SID, boolean, filters, max_results=50, include_live=True,
                                      auto_pipeline=False, force_live=True)
        return P._user_scenario_populate_jobs.get(POP_SID) or {}

    def preview() -> tuple[dict, dict]:
        """The plan's route, and the queries the panel's route hands its five sources: what
        `search_live` gives the federation, rendered by `live_source_queries`."""
        seen: dict = {}

        def _federation(query, max_per_source=50, pubmed_query=None, general_query=None, filters=None, **_k):
            seen.update(general=general_query, pubmed=pubmed_query, filters=filters,
                        widen=_k.get("pubmed_widen"))
            return [], [], {}, {}
        monkeypatch.setattr(SRC, "_federated_live_search", _federation)
        client = _client()
        plan = client.get(f"/user-scenarios/{POP_SID}/source-query-plan")
        assert plan.status_code == 200, plan.text
        live = client.post(f"/user-scenarios/{POP_SID}/search/live?max_per_source=5", headers=HDR)
        assert live.status_code == 200, live.text
        return plan.json(), S.live_source_queries(seen["general"], seen["pubmed"], seen["filters"],
                                                  widen=seen["widen"])

    yield run, wire, preview
    _clean()
    P._user_scenario_populate_jobs.pop(POP_SID, None)


@pytest.mark.parametrize("boolean, filters, how, facet", [
    (BOOLEAN, {"year_min": 2015, "year_max": 2020, "exclude_preprints": True}, "whole", None),
    (SIX_BY_TWELVE, {}, "whole", None),
    (THREE_BY_FORTY, {}, "reduced", None),
    (FIFTY_OR, {}, "parts", None),
    (MAIN, {}, "whole", {"kind": "boolean", "text": OR_FACET, "op": "or"}),
    (MAIN, {"exclude_preprints": True}, "whole", {"kind": "natural", "text": NATURAL_FACET, "op": "or"}),
], ids=["pasted-tagged-strategy", "over-the-operator-cap-unsplittable", "over-the-url-unsplittable",
        "split-under-the-operator-cap", "a-boolean-or-facet", "a-natural-or-facet-the-cache-translates"])
def test_the_plan_and_the_panel_show_what_the_populate_sends(populate, monkeypatch, boolean, filters, how, facet):
    """The anti-drift pin, on the wire: the populate runs against APIs that answer nothing,
    and what it SENT PubMed, Europe PMC and OpenAlex is compared with the plan's route and
    the query the live panel's route hands each source. The plan used to show OpenAlex an
    operator-capped reduction the search never sends, the panel gave PubMed the tagged
    boolean alone where the search ORs it with the untagged one, and both read the main
    boolean alone where the search widens it with the scenario's OR facets."""
    run, wire, preview = populate
    if facet and facet["kind"] == "natural":
        # The translation the search reads first, and the only one a preview may read.
        key = S._strategy_cache_key(NATURAL_FACET, S._is_boolean_strategy(NATURAL_FACET))
        monkeypatch.setitem(S._STRATEGY_CACHE, key, dict(NATURAL_FACET_STRATEGY))
    job = run(boolean, filters, [{"kind": "boolean", "text": boolean}, facet] if facet else None)
    assert job.get("status") != "error", job
    body, live = preview()
    planned = body["query"]
    plan = {r["source"]: r for r in body["plan"]}
    lo, hi = SRC.pubmed_year_bounds(filters)
    no_pp = S.excludes_preprints(filters)
    if facet is None:
        assert planned == boolean and body["facets_federated"] == 0
    else:
        # The facet widens the boolean every source reads, as the populate widens it.
        fb = facet["text"] if facet["kind"] == "boolean" else NATURAL_FACET_STRATEGY["general"]
        assert planned == f"({boolean}) OR ({fb})"
        assert body["facets_federated"] == 1 and body["facets_not_shown"] == []
        assert all("OR facet" not in (r.get("note") or "") for r in body["plan"])
        assert any("h5n6" in t for t in wire.sent("esearch.fcgi", "term"))
        assert any("h5n6" in q for q in wire.sent("openalex", "filter"))

    # PubMed: the populate's first esearch is the plan's query within the years, and the panel's.
    terms = wire.sent("esearch.fcgi", "term")
    assert terms, wire.calls
    assert terms[0] == S.pubmed_source_term(plan["pubmed"]["sent"][0], None, None, no_pp) == live["PubMed"]["query"]
    if boolean == BOOLEAN:
        # A reviewer's strategy reaches PubMed as written, within the years of the review.
        assert plan["pubmed"]["sent"] == [SRC.pubmed_years_term(BOOLEAN, lo, hi)]

    # Europe PMC: the plan's queries (no filters there), the strategy whole or, too long for
    # its engine to finish, in parts (`europepmc_source_parts`); the panel's when it is one.
    epmc = {q for q in wire.sent("ebi.ac.uk", "query") + wire.sent("europepmc", "query")
            if not q.endswith("AND (SRC:PPR)")}
    epmc_queries = S.europepmc_source_parts(planned) or [S.europepmc_source_query(planned)]
    assert epmc == {SRC.period_query("europepmc", S.epmc_wrap(p, no_preprints=no_pp), lo, hi) for p in epmc_queries}, epmc
    if len(epmc_queries) == 1:
        assert epmc == {live["EuropePMC"]["query"]}
    else:
        assert live["EuropePMC"]["how"] == "parts" and "parts" in live["EuropePMC"]["note"]
        assert len(live["EuropePMC"]["query"]) <= S.EPMC_MAX_QUERY_CHARS + len("(TITLE_ABS:()) NOT SRC:PPR")
    if not no_pp:
        assert epmc == set(plan["europepmc"]["sent"])

    # OpenAlex: the strings the populate sent are the plan's, through the plan's parameter.
    row = plan["openalex"]
    assert row["how"] == how == live["OpenAlex"]["how"]
    # Every request carries the period of the review, when it has one.
    years = "".join(f",{v}" for v in SRC.period_params("openalex", lo, hi).values())
    asked = wire.sent("openalex", "filter")
    assert all(f",{q}".endswith(years) for q in asked), asked
    scoped = {q.removesuffix(years).split("title_and_abstract.search:", 1)[1] for q in asked if ".search:" in q}
    searched = set(wire.sent("openalex", "search"))
    # The boolean, whole, in parts or reduced, goes through the title-and-abstract filter;
    # the keywords through the default search.
    param = "title_and_abstract" if how in ("whole", "parts", "reduced") else "search"
    if param == "title_and_abstract":
        assert scoped == {q.replace(",", " ") for q in row["sent"]}, (scoped, row["sent"])
        assert searched <= set(row["sent"])
    else:
        assert not scoped and searched == set(row["sent"]), (searched, row["sent"])
    assert row.get("param") == param
    # The PRISMA card names the reduced form the plan shows, and nothing for a native source.
    fallback = ((job.get("prisma_identification") or {}).get("keyword_fallback_queries") or {}).get("openalex")
    assert fallback == (row["sent"][0] if how == "reduced" else None)
    # The panel sends the search's query when it is one OpenAlex accepts, and says so when not.
    if "note" not in live["OpenAlex"]:
        assert [live["OpenAlex"]["query"]] == row["sent"]
    else:
        assert S._count_operators(live["OpenAlex"]["query"]) <= S.OPENALEX_MAX_OPERATORS
        assert live["OpenAlex"]["param"] == param


#: Three facets joined by AND, the shape of the ISS MPOX review (risk perception, then
#: transmission, then MPOX). The databases used to receive the first facet alone, each one
#: cut at its cap (184,790 records fetched, 566 kept), and the AND was applied locally to
#: whatever came back. The last facet carries Embase's single-quoted phrases.
AND_FACETS = [
    {"kind": "boolean", "text": '("risk perception"[tiab] OR "sexual behavior"[tiab])'},
    {"kind": "boolean", "text": '("disease transmission"[mh] OR superspreading[tiab])', "op": "and"},
    {"kind": "boolean", "text": "('Monkey Pox*'[tiab] OR Mpox[tiab] OR 'Monkeypox virus'[mh])", "op": "and"},
]
#: A term of each facet, as any form of the query writes it (whole, split, reduced, keywords).
AND_MARKERS = (("risk", "sexual"), ("transmission", "superspreading"), ("mpox", "monkey pox", "monkeypox"))


def _has_every_facet(sent: str) -> bool:
    low = sent.lower()
    return all(any(m in low for m in markers) for markers in AND_MARKERS)


def test_the_databases_receive_every_facet_joined_by_and(populate, monkeypatch):
    """On the wire: PubMed and OpenAlex (a URL-limited source) receive the whole search, all
    three facets joined by AND, and so does every row of the plan. The scoring question is
    asked of the whole expression, not of the first facet."""
    import api.relevance as R
    asked: list[str] = []
    monkeypatch.setattr(R, "ensure_scoring_question", lambda sid, q: asked.append(q))
    run, wire, preview = populate
    job = run(AND_FACETS[0]["text"], {}, AND_FACETS)
    assert job.get("status") != "error", job

    terms = wire.sent("esearch.fcgi", "term")
    assert terms and _has_every_facet(terms[0]), terms
    assert " AND (" in terms[0] and '"Monkey Pox*"[tiab]' in terms[0], "a single-quoted phrase is sent as a phrase"
    openalex = wire.sent("openalex", "filter") + wire.sent("openalex", "search")
    assert openalex and all(_has_every_facet(q) for q in openalex), openalex
    epmc = wire.sent("ebi.ac.uk", "query") + wire.sent("europepmc", "query")
    assert epmc and all(_has_every_facet(q) for q in epmc), epmc

    body, live = preview()
    assert body["facets_federated"] == 2 and body["facets_and_federated"] == 2
    assert body["query"] == S._fold_facets_for_federation(AND_FACETS[0]["text"], AND_FACETS[0]["text"],
                                                          AND_FACETS, "union")[0]
    for row in body["plan"]:
        assert row["sent"] and all(_has_every_facet(x) for x in row["sent"]), (row["source"], row["sent"])
    assert _has_every_facet(live["PubMed"]["query"]) and _has_every_facet(live["OpenAlex"]["query"])

    assert asked == [S._combined_query_text(AND_FACETS[0]["text"], AND_FACETS, "union")]
    assert "Mpox" in asked[0] and "transmission" in asked[0]


def test_an_or_facet_only_the_model_could_translate_is_named_never_guessed(scenario, monkeypatch, db_conn):
    """The plan and the panel cost nothing: a natural-language OR facet whose translation the
    strategy cache does not hold yet is left out of their query and named in every source's
    note, never sent as typed (the search will send the model's translation), and nothing
    asks the model. A boolean facet of the same scenario still widens the query."""
    facet = "wp09 avian flu in backyard flocks, never translated"
    key = S._strategy_cache_key(facet, S._is_boolean_strategy(facet))
    monkeypatch.delitem(S._STRATEGY_CACHE, key, raising=False)
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('search_strategy_cache') IS NOT NULL")
        if cur.fetchone()[0]:
            cur.execute("DELETE FROM search_strategy_cache WHERE query_key = %s", (key,))
        cur.execute("UPDATE user_scenarios SET sub_queries = %s::jsonb, combinator = 'union' WHERE id = %s",
                    (json.dumps([{"kind": "boolean", "text": BOOLEAN},
                                 {"kind": "natural", "text": facet, "op": "or"},
                                 {"kind": "boolean", "text": OR_FACET, "op": "or"}]), scenario))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-never-called")

    def _never(query):
        raise AssertionError("a plan or a preview asked the model")
    patch_app(monkeypatch, "_generate_search_strategy", _never)
    seen: dict = {}

    def _federation(query, max_per_source=50, pubmed_query=None, general_query=None, filters=None, **_k):
        seen.update(general=general_query, pubmed=pubmed_query)
        specs = S.live_source_queries(general_query, pubmed_query, filters)
        return [], [], {}, {name: {"status": "skipped" if s["how"] == "skipped" else "ok",
                                   **({"query_note": s["note"]} if s.get("note") else {})}
                            for name, s in specs.items()}
    monkeypatch.setattr(SRC, "_federated_live_search", _federation)
    c = _client()

    plan = c.get(f"/user-scenarios/{scenario}/source-query-plan").json()
    assert plan["query"] == f"({BOOLEAN}) OR ({OR_FACET})"
    assert plan["facets_federated"] == 1 and plan["facets_not_shown"] == [facet]
    assert plan["pubmed_query"] == BOOLEAN, "the strategy's own variant, as stored"
    for row in plan["plan"]:
        assert facet in row["note"] and not any(facet in s for s in row["sent"]), row["source"]

    body = c.post(f"/user-scenarios/{scenario}/search/live?max_per_source=5", headers=HDR).json()
    assert seen["general"] == plan["query"] and facet not in seen["pubmed"]
    assert body["facets_federated"] == 1 and body["facets_not_shown"] == [facet]
    for name, st in body["source_status"].items():
        assert (facet in (st.get("query_note") or "")) == (st["status"] != "skipped"), name

    # A saved strategy answers with the plan the next search follows, facets included.
    saved = c.put(f"/user-scenarios/{scenario}/search-strategy", json={"general": BOOLEAN}, headers=HDR).json()
    assert saved["query"] == plan["query"] and saved["facets_not_shown"] == [facet]
    assert saved["pubmed_query"] == BOOLEAN


def test_the_preview_translates_an_or_facet_from_the_cache_alone(monkeypatch):
    sub = [{"text": "A AND B"}, {"kind": "natural", "text": "c d", "op": "or"}]
    # The populate: a facet the translation does not give is sent as typed, as before.
    assert S._fold_facets_for_federation("A AND B", "A AND B", sub, "union",
                                          translate=lambda q: None)[0] == "(A AND B) OR (c d)"
    # The plan and the panel: left out and named.
    missing: list = []
    assert S._fold_facets_for_federation("A AND B", "A AND B", sub, "union", translate=lambda q: None,
                                          untranslated=missing) == ("A AND B", "A AND B", 0)
    assert missing == ["c d"]
    # The reader without the model answers from the cache the generator reads first...
    text_ = "wp09 a phrase the cache holds"
    key = S._strategy_cache_key(text_, S._is_boolean_strategy(text_))
    monkeypatch.setitem(S._STRATEGY_CACHE, key, {"general": "(a OR b) AND c", "pubmed": "a[mh] AND c"})
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-never-called")
    assert S._strategy_without_model(text_)["general"] == "(a OR b) AND c"
    assert S._generate_search_strategy(text_) == S._strategy_without_model(text_)
    # ...and, with a key and nothing cached, says it does not know rather than guessing.
    monkeypatch.setattr(S, "engine", None)              # no cache in base either: the read fails
    assert S._strategy_without_model("wp09 a phrase nobody translated") is None
    # Without a key, it answers what the generator answers: the text, degraded.
    monkeypatch.setenv("OPENAI_API_KEY", "")
    got = S._strategy_without_model("wp09 a phrase nobody translated")
    assert got["degraded"] is True and got["general"] == "wp09 a phrase nobody translated"
