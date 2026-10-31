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
                         ("has_fulltext", "BOOLEAN DEFAULT FALSE"), ("open_access", "BOOLEAN"),
                         # What the enrichment panel's counts read beside the full text.
                         ("pico_attempts", "INTEGER DEFAULT 0"), ("pico_fulltext_attempted", "BOOLEAN DEFAULT FALSE"),
                         ("metadata_attempts", "INTEGER DEFAULT 0")):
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


def _later(conn, secs: int) -> None:
    """The clock moved on by `secs`: every attempt of the three papers is that much older."""
    with conn.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_checked_at = fulltext_checked_at"
                    " - make_interval(secs => %s) WHERE id = ANY(%s) AND fulltext_checked_at IS NOT NULL",
                    (int(secs), list(IDS)))


# ── A1-09: every attempt is dated, and a recent one is not repeated ───────────────
def test_a_second_download_over_the_same_failing_rows_fetches_nothing(seeded, monkeypatch):
    asked: list = []

    def _nothing(row, accept=None):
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
    def _fail(row, accept=None):
        if row["id"] == 9861:
            raise RuntimeError("unpaywall: connection reset")
        return None, None, ["pmcid:not_resolved"]
    monkeypatch.setattr(P, "_fulltext_of", _fail)
    # The batch of the enrichment panel reports them instead of a constant zero.
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None)
    assert (rep["errors"], rep["not_available"], rep["fetched"], rep["total"]) == (1, 2, 0, 3)
    assert "1 en erreur" in rep["message"]
    # Every attempt is dated, errors included: an undated error was asked again at every
    # pass, forever (A1-09).
    assert _checked(seeded) == {i: True for i in IDS}, "an error is an attempt too"
    # Asked again within the delay: nothing fetched, and the report says so.
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None)
    assert (rep["total"], rep["errors"], rep["skipped_recent"]) == (0, 0, 0)
    out = P.download_fulltext([{"id": i} for i in IDS])
    assert (out["skipped_recent"], out["errors"], out["failed"]) == (3, 0, 0)
    # An error comes back after a few hours, not a week; a missing text does not (A5-26).
    assert 3600 <= P.FULLTEXT_ERROR_RETRY_S < P.FULLTEXT_RECHECK_AFTER_S
    _later(seeded, P.FULLTEXT_ERROR_RETRY_S - 600)
    assert P.rows_without_fulltext(SID, "all") == []
    _later(seeded, 1200)
    assert [r["id"] for r in P.rows_without_fulltext(SID, "all")] == [9861]
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None)
    assert (rep["total"], rep["errors"], rep["not_available"]) == (1, 1, 0)


def test_an_error_backdate_never_goes_past_the_recheck_delay(monkeypatch):
    monkeypatch.setattr(P, "FULLTEXT_RECHECK_AFTER_S", 7 * 24 * 3600)
    monkeypatch.setattr(P, "FULLTEXT_ERROR_RETRY_S", 6 * 3600)
    assert P.fulltext_error_backdate_s() == 7 * 24 * 3600 - 6 * 3600
    # A recheck delay shorter than the error's: the error waits the recheck delay, no more.
    monkeypatch.setattr(P, "FULLTEXT_RECHECK_AFTER_S", 3600)
    assert P.fulltext_error_backdate_s() == 0


class _Answer:
    """A service's answer. Like `requests.Response`, it reads false from 400 up."""

    def __init__(self, status, body=None):
        self.status_code, self._body, self.text = status, body or {}, ""

    def json(self):
        return self._body

    def __bool__(self):
        return self.status_code < 400


def _services(monkeypatch, answer) -> list:
    """Every service of the full-text step stubbed: `answer(url)` is its response, None when
    nothing answered (a timeout, a reset, three 429s). Returns the URLs asked."""
    asked: list = []

    def _get(url, params=None, timeout=20, headers=None):
        asked.append(str(url))
        return answer(str(url))

    def _ncbi(url, params, timeout=20, use_key=True):
        asked.append(str(url))
        return answer(str(url))
    monkeypatch.setattr(P, "_ft_get", _get)
    monkeypatch.setattr(P, "_ft_ncbi_get", _ncbi)
    monkeypatch.setattr(P, "s2_headers_paced", lambda: {})
    monkeypatch.delenv("CORE_API_KEY", raising=False)
    return asked


def test_a_missing_answer_is_told_from_a_missing_text():
    assert P._ft_unanswered(None) and P._ft_unanswered(_Answer(429)) and P._ft_unanswered(_Answer(503))
    assert not P._ft_unanswered(_Answer(404)) and not P._ft_unanswered(_Answer(200))
    assert P._ft_failure("unpaywall", None) == "unpaywall:no_answer"
    assert P._ft_failure("openalex", _Answer(502)) == "openalex:http_502"
    reasons = ["pmcid:not_resolved", "unpaywall:http_404", "semanticscholar:http_429",
               "openalex:not_oa(is_oa=False)", "core_api:no_answer", "europepmc:PMC1:http_500",
               "core_api:no_text", "unpaywall:pdf_empty"]
    assert P.fulltext_unanswered(reasons) == ["semanticscholar:http_429", "core_api:no_answer",
                                              "europepmc:PMC1:http_500"]
    assert P.fulltext_unanswered(["unpaywall:http_404", "openalex:http_404"]) == []


def test_a_failed_answer_is_named_even_when_it_reads_false(monkeypatch):
    """A 503 from Europe PMC reads false, as `requests` makes it: `elif _r_pmc:` skipped it,
    and a service down left no trace in the reasons."""
    _services(monkeypatch, lambda url: (_Answer(503) if "europepmc" in url
                                        else None if "efetch" in url else _Answer(404)))
    text_, source, fails = P._fulltext_of({"id": 1, "external_id": "PMC1234567", "doi": None, "pmid": None})
    assert text_ is None and source is None
    assert P.fulltext_unanswered(fails) == ["europepmc:PMC1234567:http_503", "pmc:PMC1234567:no_answer"]
    # NCBI silent while the PMCID is looked up: PMC was never asked, and that is said too.
    _services(monkeypatch, lambda url: None if "idconv" in url else _Answer(404))
    _t, _s, fails = P._fulltext_of({"id": 2, "external_id": "x:1", "doi": "10.1/x", "pmid": None})
    assert "pmc_idconv:no_answer" in fails and "pmcid:not_resolved" in fails


def test_a_service_that_does_not_answer_is_an_error_and_is_asked_again(seeded, monkeypatch):
    """The real cascade, its transport stubbed: Unpaywall resets the connection for paper one,
    Semantic Scholar answers 503 for paper two, every other answer is "unknown paper"."""
    def _outage(url):
        if "unpaywall" in url and "wp10.one" in url:
            return None
        if "semanticscholar" in url and "wp10.two" in url:
            return _Answer(503)
        return _Answer(404)
    _services(monkeypatch, _outage)
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None)
    assert (rep["errors"], rep["not_available"], rep["fetched"], rep["total"]) == (2, 1, 0, 3)
    assert "2 en erreur" in rep["message"]
    assert _checked(seeded) == {i: True for i in IDS}, "an error is an attempt too"
    # A second pass over the same failing rows, errors included, asks nothing of any service
    # within the error's delay: a day of spent OpenAlex budget re-ran the whole cascade, its
    # 429 waits with it, at every step and every relaunch (A1-09).
    asked = _services(monkeypatch, _outage)
    assert P.rows_without_fulltext(SID, "all") == []
    rows = [{"id": i, "external_id": f"crossref:wp10-{n}", "doi": f"10.5555/wp10.{n}", "pmid": None}
            for i, n in zip(IDS, ("one", "two", "three"))]
    out = P.download_fulltext(rows)
    assert (out["fetched"], out["failed"], out["errors"], out["skipped_recent"]) == (0, 0, 0, 3)
    assert asked == []
    # After the error's delay, the two errors come back and the missing text does not; the
    # services answer this time.
    _later(seeded, P.FULLTEXT_ERROR_RETRY_S + 60)
    assert [r["id"] for r in P.rows_without_fulltext(SID, "all")] == [9861, 9862]
    asked = _services(monkeypatch, lambda url: _Answer(404))
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None)
    assert (rep["errors"], rep["not_available"], rep["total"]) == (0, 2, 2)
    assert any("wp10.one" in u for u in asked) and not any("wp10.three" in u for u in asked)
    # Answered, they are set aside for the whole recheck delay now.
    _later(seeded, P.FULLTEXT_ERROR_RETRY_S + 60)
    assert P.rows_without_fulltext(SID, "all") == []


class _Host:
    """The host of an open-access copy, as `_extract_pdf_text_ft` streams it."""

    def __init__(self, status, body=b""):
        self.status_code, self.headers, self.encoding, self._body = status, {"content-type": "application/pdf"}, None, body

    def iter_content(self, chunk_size=1):
        yield self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_a_known_copy_whose_host_does_not_answer_is_an_error_and_comes_back(seeded, monkeypatch):
    """Unpaywall knows an open-access PDF for each paper. Its host times out for paper one,
    answers 503 for paper two and 403 for paper three. Every failure of the download was
    `pdf_empty`: the copy, known and open, was counted "without open access" and set aside
    for a week, although its host answered an hour later."""
    import requests
    import subprocess

    def _unpaywall(url):
        for n in ("one", "two", "three"):
            if "unpaywall" in url and url.endswith(f"wp10.{n}"):
                return _Answer(200, {"best_oa_location": {"url_for_pdf": f"https://oa.example.org/{n}.pdf"}})
        return _Answer(404)
    _services(monkeypatch, _unpaywall)
    pdfs: list = []

    def _host_down(url, **kw):
        pdfs.append(url)
        if url.endswith("/one.pdf"):
            raise requests.ReadTimeout("read timed out")
        return _Host(503 if url.endswith("/two.pdf") else 403)
    monkeypatch.setattr(requests, "get", _host_down)
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None)
    assert (rep["errors"], rep["not_available"], rep["fetched"], rep["total"]) == (2, 1, 0, 3)
    assert sorted(pdfs) == [f"https://oa.example.org/{n}.pdf" for n in ("one", "three", "two")]
    # Within the error's delay nothing comes back; after it, the two copies whose host was
    # silent do, and the copy refused with a 403 does not.
    _later(seeded, P.FULLTEXT_ERROR_RETRY_S - 600)
    assert P.rows_without_fulltext(SID, "all") == []
    _later(seeded, 1200)
    assert [r["id"] for r in P.rows_without_fulltext(SID, "all")] == [9861, 9862]
    # The host answers this time: both copies are read.
    pdfs.clear()
    monkeypatch.setattr(requests, "get", lambda url, **kw: pdfs.append(url) or _Host(200, b"%PDF-1.7\n" + b"x" * 2000))
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(
        returncode=0, stdout=("Avian influenza persists in the environment of poultry farms. " * 40
                              + "Methods. Litter was sampled. Results. 12 of 40 positive. References. 1. Smith J. 2020.")))
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None)
    assert (rep["fetched"], rep["errors"], rep["not_available"], rep["total"]) == (2, 0, 0, 2)
    assert sorted(pdfs) == ["https://oa.example.org/one.pdf", "https://oa.example.org/two.pdf"]
    with seeded.cursor() as cur:
        cur.execute("SELECT DISTINCT document_id FROM document_chunk WHERE chunk_type = 'fulltext_section'"
                    " AND document_id = ANY(%s) ORDER BY document_id", (list(IDS),))
        assert [r[0] for r in cur.fetchall()] == [9861, 9862]


def test_retry_recent_is_offered_on_the_endpoint_behind_the_key(monkeypatch):
    from fastapi.testclient import TestClient
    from conftest import patch_app
    seen: list = []

    def _batch(scenario_id=None, limit=None, scope=None, progress=None, **kw):
        seen.append(kw)
        return {"fetched": 0, "not_available": 0, "errors": 0, "message": "0"}
    patch_app(monkeypatch, "fetch_fulltext_batch", _batch)
    client, hdr = TestClient(main.app), {"X-API-Key": "test-write-key"}
    asked = {"scenario_id": SID, "wait": "true", "retry_recent": "true"}
    assert client.post("/fulltext/fetch", params=asked, headers=hdr).status_code == 200
    assert client.post("/fulltext/fetch", params={"scenario_id": SID, "wait": "true"}, headers=hdr).status_code == 200
    assert seen == [{"retry_recent": True}, {}]
    assert client.post("/fulltext/fetch", params=asked).status_code in (401, 403) and len(seen) == 2


# ── A5-10: the batch skips a recent attempt before its limit, and the panel counts that ─
def test_the_library_batch_leaves_out_recent_attempts_before_its_limit(seeded, monkeypatch):
    """The library-wide batch took its first thousand articles without a text, then set the
    recent attempts aside one by one: every click of the week took the same rows."""
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_checked_at = NOW() WHERE id IN (9861, 9862)")
    taken: list = []

    def _download(rows, progress=None, retry_recent=False):
        taken.append([r["id"] for r in rows])
        return {"total": len(rows), "fetched": 0, "failed": len(rows), "errors": 0, "skipped_recent": 0}
    monkeypatch.setattr(P, "download_fulltext", _download)
    main.fetch_fulltext_batch(scenario_id=None, limit=None)
    every = taken[-1]
    assert 9863 in every and 9861 not in every and 9862 not in every
    # A limit that reaches paper three: the window goes past the papers tried this week.
    k = every.index(9863) + 1
    assert main.fetch_fulltext_batch(scenario_id=None, limit=k)["total"] == k and taken[-1] == every[:k]
    # The library's panel counts what its batch takes; asked to insist, the batch takes them.
    assert main.get_enrichment_status()["fulltext"]["todo"] == len(every)
    main.fetch_fulltext_batch(scenario_id=None, limit=None, retry_recent=True)
    assert {9861, 9862, 9863} <= set(taken[-1])


def test_the_panel_counts_to_do_what_the_batch_takes(seeded, monkeypatch):
    """`todo` is what a batch would take: it counted every article without a text, and the
    panel announced eight hundred to do to a button that took none."""
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_checked_at = NOW() WHERE id = 9861")
        cur.execute("UPDATE literature_document SET fulltext_checked_at = NOW() - make_interval(secs => %s)"
                    " WHERE id = 9862", (P.FULLTEXT_RECHECK_AFTER_S + 3600,))
    status = main.get_enrichment_status(scenario_id=SID, scope="all")
    taken = [r["id"] for r in P.rows_without_fulltext(SID, "all")]
    assert taken == [9862, 9863] and status["fulltext"]["todo"] == len(taken)
    assert P.fulltext_todo_sql() in main._scope_counts_sql()
    monkeypatch.setattr(P, "_fulltext_of", lambda row, accept=None: (None, None, ["unpaywall:http_404"]))
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None)
    assert (rep["total"], rep["not_available"]) == (2, 2)
    assert main.get_enrichment_status(scenario_id=SID, scope="all")["fulltext"]["todo"] == 0
    rep = main.fetch_fulltext_batch(scenario_id=SID, limit=None, scope="all", progress=None, retry_recent=True)
    assert (rep["total"], rep["skipped_recent"]) == (3, 0)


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
    # The in-memory job, which the interface reads, is updated before the gate. Since the
    # admin monitor (#421) the step's state is built by `_step_record` (its status and fields,
    # plus `held_at` for a refusal of the ceiling or the brake), no longer written inline.
    assert src.index('job["steps"][step] = _step_record(job["steps"].get(step), status, kwargs, '
                     'job["heartbeat"])') < src.index("step_write_due(")
    assert P._step_record(None, "running", {"done": 3, "total": 9}, 100.0) == \
        {"status": "running", "done": 3, "total": 9}, "the status and every field, as before"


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


def test_the_abstracts_found_before_a_429_are_written_before_the_stop(seeded, monkeypatch):
    """A 429 threw the page away: the abstracts Crossref had just given were never written,
    and a day of spent OpenAlex budget filled nothing, rerun after rerun."""
    monkeypatch.setattr(A, "ABSTRACT_FETCH_PAUSE_S", 0.0)
    # Crossref knows paper one; OpenAlex, asked for paper two, has spent its budget.
    monkeypatch.setattr(A, "crossref_by_doi",
                        lambda doi, strict_429=False: {"abstract": _LONG} if doi.endswith(".one") else None)

    def _spent(dois):
        raise A.SourceRateLimited("OpenAlex: 429")
    monkeypatch.setattr(A, "_openalex_abstracts_by_dois", _spent)
    out = A.fetch_missing_abstracts(SID)
    assert (out["candidates"], out["filled"], out["stopped"]) == (2, 1, "OpenAlex: 429")
    with seeded.cursor() as cur:
        cur.execute("SELECT abstract FROM literature_document WHERE id = 9861")
        assert cur.fetchone()[0] == _LONG
        cur.execute("SELECT similarity_score FROM article_scenarios WHERE scenario_id = %s AND document_id = 9861",
                    (SID,))
        assert cur.fetchone()[0] is None, "the abstract written before the stop reaches the score"
    job = A._abstract_jobs[SID]
    assert (job["stopped"], job["filled"], job["done"], job["running"]) == ("OpenAlex: 429", 1, 1, False)
    # Crossref's own 429 in the middle of a page: what it gave before is kept, OpenAlex is not asked.
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET abstract = NULL WHERE id = 9861")
    openalex: list = []
    monkeypatch.setattr(A, "_openalex_abstracts_by_dois", lambda dois: openalex.append(dois) or {})

    def _cr(doi, strict_429=False):
        if doi.endswith(".two"):
            raise A.SourceRateLimited("Crossref: 429")
        return {"abstract": _LONG}
    monkeypatch.setattr(A, "crossref_by_doi", _cr)
    out = A.fetch_missing_abstracts(SID)
    assert (out["filled"], out["stopped"]) == (1, "Crossref: 429") and openalex == []
    with seeded.cursor() as cur:
        cur.execute("SELECT abstract FROM literature_document WHERE id = 9861")
        assert cur.fetchone()[0] == _LONG


def test_an_openalex_429_stops_openalex_and_crossref_fills_the_next_pages(seeded, monkeypatch):
    """OpenAlex's 429 stopped the whole job, Crossref with it although it shares no budget:
    the page's Crossref misses stayed at the head of the list, and each rerun of the day
    filled fewer abstracts than the one before."""
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET abstract = NULL WHERE id = 9863")
    monkeypatch.setattr(A, "ABSTRACT_FETCH_PAUSE_S", 0.0)
    monkeypatch.setattr(A, "ABSTRACT_FETCH_PAGE", 1)
    crossref: list = []

    def _cr(doi, strict_429=False):
        crossref.append(doi)
        return {"abstract": _LONG} if doi.endswith(".two") else None
    openalex: list = []

    def _spent(dois):
        openalex.append(list(dois))
        raise A.SourceRateLimited("OpenAlex: 429")
    monkeypatch.setattr(A, "crossref_by_doi", _cr)
    monkeypatch.setattr(A, "_openalex_abstracts_by_dois", _spent)
    out = A.fetch_missing_abstracts(SID)
    # Page one: Crossref misses, OpenAlex answers 429. Page two: Crossref fills it. Page
    # three: Crossref misses, and OpenAlex is not asked again.
    assert (out["candidates"], out["filled"], out["stopped"]) == (3, 1, "OpenAlex: 429")
    assert crossref == ["10.5555/wp10.one", "10.5555/wp10.two", "10.5555/wp10.three"]
    assert openalex == [["10.5555/wp10.one"]], "OpenAlex is knocked on once, not once per page"
    with seeded.cursor() as cur:
        cur.execute("SELECT id, abstract FROM literature_document WHERE id = ANY(%s) ORDER BY id", (list(IDS),))
        assert dict(cur.fetchall()) == {9861: None, 9862: _LONG, 9863: None}
        cur.execute("SELECT similarity_score FROM article_scenarios WHERE scenario_id = %s AND document_id = 9862",
                    (SID,))
        assert cur.fetchone()[0] is None, "the abstract of page two reaches the score"
    # Done counts the filled paper only: one and three did not get OpenAlex's answer.
    job = A._abstract_jobs[SID]
    assert (job["stopped"], job["filled"], job["done"], job["running"]) == ("OpenAlex: 429", 1, 1, False)
    # Crossref's own 429 after OpenAlex's: both are said, and the job stops there.
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET abstract = NULL WHERE id = 9862")
    crossref.clear()
    openalex.clear()

    def _cr_spent(doi, strict_429=False):
        crossref.append(doi)
        if doi.endswith(".two"):
            raise A.SourceRateLimited("Crossref: 429")
        return None
    monkeypatch.setattr(A, "crossref_by_doi", _cr_spent)
    out = A.fetch_missing_abstracts(SID)
    assert out["stopped"] == "OpenAlex: 429, Crossref: 429" and out["filled"] == 0
    assert crossref == ["10.5555/wp10.one", "10.5555/wp10.two"] and openalex == [["10.5555/wp10.one"]]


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
    # One reading of the file gives the whole text and its first pages (WP-19).
    monkeypatch.setattr(A, "pdf_text_and_head", lambda data, head_pages=2: (body, body))
    monkeypatch.setattr(A, "guess_pdf_metadata", lambda text_: {
        "title": "Avian influenza among poultry workers", "abstract": None, "doi": None, "pmid": None,
        "year": 2021, "authors": None, "journal": None})
    recs = A.records_from_pdf(b"%PDF-1.4 fake")
    assert len(recs) == 1 and recs[0]["abstract"] is None and recs[0]["fulltext"]
    assert recs[0]["metadata_from"] == "text"
    assert "[:1500]" not in inspect.getsource(A.records_from_pdf)
