"""The full-text step remembers what it tried, says what failed, and the abstracts it
fetches reach the score (audit remediation, WP-10).

Every run of the full-text step or batch re-queried up to seven services for each article
without an open-access text, with no mark of the attempt and no time bound (A1-09); the
batch reported `errors: 0` whatever happened (A5-26); each embedded vector was its own
transaction (A1-15); `_ft_get` slept for whatever `Retry-After` said (A1-26); every
progress tick of the pipeline wrote the job row and logged at INFO (A1-22); each
boolean-native record opened a transaction under the corpus lock (A1-12);
`fetch_missing_abstracts` created a chunk where one was missing instead of rewriting the
chunk of the title, so a fetched abstract never reached the score (A4-32), and spent the
shared OpenAlex budget one article at a time with no bound (A4-37); a PDF without a
recognisable abstract got its first 1,500 characters as one (A4-36).
"""
import inspect
import time
import types

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

import main  # noqa: E402
from api import additions as A  # noqa: E402
from api import pipeline as P  # noqa: E402
from conftest import ensure_document_columns  # noqa: E402

SID = "usr-wp10-fulltext-memory"
IDS = (9861, 9862, 9863)
_LONG = ("Seroprevalence of H5N1 antibodies among exposed poultry workers was measured in a cohort "
         "followed for two seasons, long enough to be scored.")


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                        # noqa: BLE001
        return False


@pytest.fixture()
def seeded(db_conn, monkeypatch):
    """Three papers linked to a scenario, none with a full-text chunk; two without an
    abstract but with a DOI, each carrying a title-only chunk and a score."""
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    from api import relevance as R
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("SELECT to_regclass('scenario_settings') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_scenario_settings_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("doi", "TEXT"), ("external_id", "TEXT"),
                         ("is_duplicate", "BOOLEAN DEFAULT FALSE"), ("fulltext_checked_at", "TIMESTAMP"),
                         ("has_fulltext", "BOOLEAN DEFAULT FALSE"), ("open_access", "BOOLEAN")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS similarity_score DOUBLE PRECISION")
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding TEXT")
        for col, typ in (("created_at", "TIMESTAMP DEFAULT now()"), ("chunk_index", "INTEGER DEFAULT 0"),
                         ("content", "TEXT"), ("chunk_type", "TEXT"), ("chunk_weight", "DOUBLE PRECISION"),
                         ("metadata_json", "JSONB")):
            cur.execute(f"ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, kind) "
                    "VALUES (%s, 'Full text memory', 'avian influenza', 'boolean', '{}', TRUE, 'review')", (SID,))
        cur.executemany(
            "INSERT INTO literature_document (id, title, abstract, doi, external_id, source, is_duplicate, project_context)"
            " VALUES (%s, %s, %s, %s, %s, 'crossref', FALSE, 'literev')",
            [(9861, "Avian influenza among poultry workers, one", None, "10.5555/wp10.one", "crossref:wp10-one"),
             (9862, "Avian influenza among poultry workers, two", None, "10.5555/wp10.two", "crossref:wp10-two"),
             (9863, "Avian influenza among poultry workers, three",
              "An abstract about exposed poultry workers, long enough to be scored and kept.",
              "10.5555/wp10.three", "crossref:wp10-three")])
        cur.executemany("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s, %s, %s)", [(SID, 9861, 0.41), (SID, 9862, 0.42), (SID, 9863, 0.9)])
        cur.executemany(
            "INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type)"
            " VALUES (%s, 0, %s, 'title_abstract')",
            [(9861, "Avian influenza among poultry workers, one"),
             (9862, "Avian influenza among poultry workers, two")])
    monkeypatch.setattr(R, "_schedule_autoscore", lambda sid, delay: None)
    monkeypatch.setattr(R, "_maybe_autorerank", lambda *a, **k: None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        if created:
            cur.execute("DROP TABLE document_chunk")


def _checked(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute("SELECT id, fulltext_checked_at IS NOT NULL FROM literature_document WHERE id = ANY(%s)",
                    (list(IDS),))
        return {r[0]: r[1] for r in cur.fetchall()}


# ── A1-09: every attempt is dated, and a recent one is not repeated ───────────────
def test_a_second_download_over_the_same_failing_rows_fetches_nothing(seeded, monkeypatch):
    asked: list = []

    def _nothing(row):
        asked.append(row["id"])
        return None, None, ["unpaywall:not_oa(is_oa=False)"]
    monkeypatch.setattr(P, "_fulltext_of", _nothing)
    rows = P.rows_without_fulltext(SID, "all")
    assert [r["id"] for r in rows] == list(IDS)
    first = P.download_fulltext(rows)
    assert (first["total"], first["fetched"], first["failed"], first["errors"],
            first["skipped_recent"]) == (3, 0, 3, 0, 0)
    assert sorted(asked) == list(IDS)
    assert _checked(seeded) == {i: True for i in IDS}, "every attempt is dated, success or not"
    # The same rows again: nothing is asked of any service.
    asked.clear()
    second = P.download_fulltext(rows)
    assert asked == [] and (second["skipped_recent"], second["failed"], second["total"]) == (3, 0, 3)
    # The selection itself leaves them out until the delay has passed, unless asked.
    assert P.rows_without_fulltext(SID, "all") == []
    assert [r["id"] for r in P.rows_without_fulltext(SID, "all", retry_recent=True)] == list(IDS)
    assert P.download_fulltext(rows, retry_recent=True)["failed"] == 3 and sorted(asked) == list(IDS)
    assert P.FULLTEXT_RECHECK_AFTER_S >= 24 * 3600


# ── A5-26: a service failure is an error, a missing open-access text is not ─────
def test_a_service_failure_is_an_error_and_a_missing_text_is_not(seeded, monkeypatch):
    def _fail(row):
        if row["id"] == 9861:
            raise RuntimeError("unpaywall: connection reset")
        return None, None, ["pmcid:not_resolved"]
    monkeypatch.setattr(P, "_fulltext_of", _fail)
    # The batch of the enrichment panel reports them instead of a constant zero.
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None)
    assert (rep["errors"], rep["not_available"], rep["fetched"], rep["total"]) == (1, 2, 0, 3)
    assert "1 en erreur" in rep["message"]
    assert _checked(seeded) == {i: True for i in IDS}, "an error is an attempt too"
    # Asked again within the delay: nothing fetched, and the report says so.
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None)
    assert (rep["total"], rep["errors"], rep["skipped_recent"]) == (0, 0, 0)
    out = P.download_fulltext([{"id": i} for i in IDS])
    assert (out["skipped_recent"], out["errors"], out["failed"]) == (3, 0, 0)


# ── A1-15: one transaction per batch of vectors ───────────────────────────────────
class _Emb:
    def __init__(self):
        self.embeddings = types.SimpleNamespace(create=self._create)
        self.calls = 0

    def _create(self, model=None, input=None, **kw):
        self.calls += 1
        return types.SimpleNamespace(data=[types.SimpleNamespace(embedding=[0.1, 0.2], index=i)
                                           for i in range(len(input))])


def test_the_vectors_of_a_text_are_written_in_one_transaction_per_batch(seeded, monkeypatch):
    begins: list = []
    real = P.engine

    class _Eng:
        def begin(self):
            begins.append("begin")
            return real.begin()

        def connect(self):
            return real.connect()
    monkeypatch.setattr(P, "engine", _Eng())
    emb = _Emb()
    chunks = [f"Section {i}. " + "Avian influenza persists in the environment. " * 12 for i in range(3)]
    assert P._insert_fulltext_chunks_ft(9863, chunks, "unpaywall", emb) == 3
    assert emb.calls == 1
    # One transaction for the chunks, one for the batch of three vectors: not one per vector.
    assert begins == ["begin", "begin"], begins
    src = inspect.getsource(P._insert_fulltext_chunks_ft)
    assert "), _rows)" in src and src.count("with engine.begin() as _c3:") == 1


# ── A1-22: the job row on transitions, or every fifteen seconds ──────────────────
def test_the_pipeline_row_is_written_on_transitions_and_every_fifteen_seconds():
    st: dict = {}
    assert P.step_write_due(st, "embed", "running", 100.0) is True        # first tick: a transition
    assert P.step_write_due(st, "embed", "running", 101.0) is False       # the same, one second later
    assert P.step_write_due(st, "embed", "running", 114.9) is False
    assert P.step_write_due(st, "embed", "running", 115.0) is True        # fifteen seconds: a heartbeat
    assert P.step_write_due(st, "embed", "done", 115.5) is True           # a status change: at once
    assert P.step_write_due(st, "semantic_scoring", "running", 115.6) is True   # a step change: at once
    assert P.PIPELINE_STEP_WRITE_EVERY_S == 15.0
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert "if not step_write_due(_step_write_state, step, status, _hb.time()):" in src
    # The in-memory job, which the interface reads, is updated before the gate.
    assert src.index('job["steps"][step] = {"status": status, **kwargs}') < src.index("step_write_due(")


# ── A1-26: Retry-After honoured up to the cap ─────────────────────────────────────
def test_a_retry_after_header_is_honoured_up_to_the_cap():
    assert P.retry_after_wait("5") == 5.0
    assert P.retry_after_wait("86400") == P.FETCH_RETRY_AFTER_CAP_S == 30.0
    assert P.retry_after_wait(None) == 10.0 and P.retry_after_wait("soon") == 10.0
    assert P.retry_after_wait("-3") == 0.0
    assert P.retry_after_wait("600", cap=5) == 5.0
    src = inspect.getsource(P._ft_get)
    assert "retry_after_wait(" in src and 'int(_r.headers.get("Retry-After", 10))' not in src


def test_a_rate_limited_full_text_call_sleeps_the_capped_time(monkeypatch):
    import requests
    slept: list = []

    class _R:
        status_code = 429
        headers = {"Retry-After": "3600"}
    monkeypatch.setattr(requests, "get", lambda *a, **k: _R())
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s))
    assert P._ft_get("https://api.example.org/x") is None           # three 429s: nothing answered
    assert slept == [30.0, 30.0, 30.0]


# ── A1-12: source-union links written in batches, under the lock ─────────────────
def test_source_union_links_are_written_in_batches_under_the_lock():
    src = inspect.getsource(P._run_user_scenario_populate)
    unlocked = src[src.index("def _link_to_scenario_unlocked("):src.index("def _inc(")]
    assert "engine.begin(" not in unlocked, "one transaction per record under the corpus lock"
    assert "_pending_links.append(int(doc_id))" in unlocked and "_flush_links_unlocked()" in unlocked
    flush = src[src.index("def _flush_links_unlocked("):src.index("def _flush_links(")]
    assert "ANY(CAST(:ids AS bigint[]))" in flush and "ON CONFLICT (document_id, scenario_id) DO NOTHING" in flush
    # Flushed at the end of each source, after the cache replay, and before the freeze.
    run_fetcher = src[src.index("def _run_fetcher("):src.index("_pending_links: list[int] = []")]
    assert "_flush_links()" in run_fetcher
    # The assembly's freeze, the last one: the stop of a deleted scenario freezes too, and
    # drops what waits instead of flushing it (WP-11, A4-19).
    freeze_at = src.rindex("_corpus_frozen[0] = True")
    assert "_flush_links_unlocked()" in src[freeze_at - 300:freeze_at]
    stop = src[src.index("def _stop_for_deleted_scenario("):src.index("def _link_to_scenario_unlocked(")]
    assert "_pending_links.clear()" in stop and "_flush_links" not in stop
    replay = src[src.index("for _fname, _entry in _cached.items():"):src.index("_to_run = [fn for fn in source_funcs")]
    assert "_flush_links()" in replay
    assert P.LINK_FLUSH_EVERY >= 50 and 0 < P.LINK_FLUSH_INTERVAL_S <= 5


# ── A4-32, A4-37: a fetched abstract reaches the score; the fetch pages and stops ─
def test_a_filled_abstract_rebuilds_its_chunk_and_nulls_its_score(seeded, monkeypatch):
    monkeypatch.setattr(A, "crossref_by_doi", lambda doi, strict_429=False: None)
    asked: list = []

    def _openalex(dois):
        asked.append(sorted(dois))
        return {"10.5555/wp10.one": _LONG}
    monkeypatch.setattr(A, "_openalex_abstracts_by_dois", _openalex)
    monkeypatch.setattr(A, "ABSTRACT_FETCH_PAUSE_S", 0.0)
    out = A.fetch_missing_abstracts(SID)
    assert (out["candidates"], out["filled"], out["stopped"]) == (2, 1, None)
    assert asked == [["10.5555/wp10.one", "10.5555/wp10.two"]], "one OpenAlex call for the page, not one per record"
    with seeded.cursor() as cur:
        cur.execute("SELECT id, abstract FROM literature_document WHERE id IN (9861, 9862) ORDER BY id")
        abstracts = dict(cur.fetchall())
        cur.execute("SELECT document_id, content, embedding IS NULL FROM document_chunk"
                    " WHERE document_id IN (9861, 9862) AND chunk_type = 'title_abstract' ORDER BY document_id")
        chunks = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
        cur.execute("SELECT document_id, similarity_score FROM article_scenarios WHERE scenario_id = %s"
                    " AND document_id IN (9861, 9862) ORDER BY document_id", (SID,))
        scores = dict(cur.fetchall())
    assert abstracts[9861] == _LONG and abstracts[9862] is None
    assert _LONG[:60] in chunks[9861][0] and chunks[9861][1] is True, "the chunk is rewritten, its vector dropped"
    assert scores[9861] is None, "the title score is dropped: the article waits for a score on its abstract"
    assert chunks[9862] == ("Avian influenza among poultry workers, two", True) and scores[9862] == 0.42
    job = A._abstract_jobs[SID]
    assert job["running"] is False and job["filled"] == 1 and job["done"] == 2


def test_the_abstract_fetch_pages_its_work_and_stops_at_the_first_429(seeded, monkeypatch):
    monkeypatch.setattr(A, "crossref_by_doi", lambda doi, strict_429=False: None)
    monkeypatch.setattr(A, "ABSTRACT_FETCH_PAUSE_S", 0.0)
    monkeypatch.setattr(A, "ABSTRACT_FETCH_PAGE", 1)
    pages: list = []

    def _openalex(dois):
        pages.append(list(dois))
        if len(pages) == 2:
            raise A.SourceRateLimited("OpenAlex: 429")
        return {}
    monkeypatch.setattr(A, "_openalex_abstracts_by_dois", _openalex)
    out = A.fetch_missing_abstracts(SID)
    assert len(pages) == 2 and out["stopped"] == "OpenAlex: 429" and out["filled"] == 0
    job = A._abstract_jobs[SID]
    assert job["running"] is False and job["stopped"] == "OpenAlex: 429" and job["done"] == 1
    # A Crossref 429 stops it the same way, before any OpenAlex call.
    pages.clear()

    def _cr(doi, strict_429=False):
        raise A.SourceRateLimited("Crossref: 429")
    monkeypatch.setattr(A, "crossref_by_doi", _cr)
    out = A.fetch_missing_abstracts(SID)
    assert out["stopped"] == "Crossref: 429" and pages == []


def test_an_inverted_index_is_read_back_in_order():
    inv = {"workers": [2], "Poultry": [0], "exposed": [1], "seroconverted": [3]}
    assert A.abstract_from_inverted_index(inv) == "Poultry exposed workers seroconverted"
    assert A.abstract_from_inverted_index({}) is None and A.abstract_from_inverted_index(None) is None


def test_openalex_is_asked_for_a_page_of_dois_in_one_call(monkeypatch):
    import requests
    seen: list = []

    class _R:
        status_code = 200

        def json(self):
            return {"results": [{"doi": "https://doi.org/10.5555/A.1",
                                 "abstract_inverted_index": {"Poultry": [0], "workers": [1]}}]}

    def _get(url, params=None, **kw):
        seen.append((url, dict(params or {})))
        return _R()
    monkeypatch.setattr(requests, "get", _get)
    got = A._openalex_abstracts_by_dois(["10.5555/A.1", "10.5555/a.2", "10.1/with,comma"])
    assert got == {"10.5555/a.1": "Poultry workers"}
    assert len(seen) == 1 and seen[0][1]["filter"] == "doi:10.5555/a.1|10.5555/a.2"
    assert "abstract_inverted_index" in seen[0][1]["select"]

    class _429:
        status_code = 429

        def json(self):
            return {}
    monkeypatch.setattr(requests, "get", lambda *a, **k: _429())
    with pytest.raises(A.SourceRateLimited):
        A._openalex_abstracts_by_dois(["10.5555/a.1"])
    # Crossref answers the same way to a batch, and keeps its old contract elsewhere.
    monkeypatch.setattr(requests, "get", lambda *a, **k: _429())
    assert A.crossref_by_doi("10.5555/a.1") is None
    with pytest.raises(A.SourceRateLimited):
        A.crossref_by_doi("10.5555/a.1", strict_429=True)


# ── A4-36: no abstract invented from the first 1,500 characters of a PDF ─────────
def test_a_pdf_without_a_recognisable_abstract_gets_none(monkeypatch):
    body = "Avian influenza among poultry workers\n\n" + "Exposure was measured. " * 60
    monkeypatch.setattr(A, "pdf_text", lambda data, first_pages=None: body)
    monkeypatch.setattr(A, "guess_pdf_metadata", lambda text_: {
        "title": "Avian influenza among poultry workers", "abstract": None, "doi": None, "pmid": None,
        "year": 2021, "authors": None, "journal": None})
    recs = A.records_from_pdf(b"%PDF-1.4 fake")
    assert len(recs) == 1 and recs[0]["abstract"] is None and recs[0]["fulltext"]
    assert recs[0]["metadata_from"] == "text"
    assert "[:1500]" not in inspect.getsource(A.records_from_pdf)
