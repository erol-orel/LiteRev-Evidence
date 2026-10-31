"""The dashboard and the library-wide routes (WP-16).

Production, 28 October 2026, the Stats tab at each activation:

- `/corpus/fulltext-stats`: 44 s and 29 MB, of which `sample_fulltext_docs`, up to 100,000
  documents with their authors, DOI and URL, that no screen displayed (audit A4-14, A0-06);
- `/corpus/stats/by-year/named`: 40 s, two joins of the whole link table, one of them
  probing the chunks with a correlated EXISTS for every link (A7-22), its year series
  counting duplicates while its two matrices did not (A4-17);
- `/corpus/stats`: 4.3 s, five statements, four of them over the whole library;
- and the tab asked all five of its payloads again at each activation (A9-25).

Plus the dead routes: `/gesica/stats`, `/geoai4ei/stats`, `/documents/{id}/scenarios`,
`/gesica/deduplication/status` (a column no startup DDL creates) and `/corpus/stats/by-year`,
folded into `/named` (A7-24, A4-16). The aliases are pinned in
tests/test_one_route_per_payload.py.
"""
from contextlib import contextmanager
import inspect
import threading
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import main  # noqa: E402
from api import corpus as C  # noqa: E402
from conftest import ensure_document_columns  # noqa: E402


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


@contextmanager
def _statements():
    """Every SQL statement `main.engine` sends while the block runs."""
    from sqlalchemy import event
    seen: list[str] = []

    def _on(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)
    event.listen(main.engine, "before_cursor_execute", _on)
    try:
        yield seen
    finally:
        event.remove(main.engine, "before_cursor_execute", _on)


# ── The route table: the dead routes are gone ────────────────────────────────

DELETED = {
    "/gesica/stats": "get_gesica_stats",
    "/geoai4ei/stats": "get_geoai4ei_stats",
    "/documents/{doc_id}/scenarios": "get_document_scenarios",
    "/gesica/deduplication/status": "get_deduplication_status",
    "/corpus/stats/by-year": "get_corpus_stats_by_year",
}


def test_the_deleted_routes_are_not_in_the_route_table():
    paths = {getattr(r, "path", None) for r in main.app.routes}
    assert not (set(DELETED) & paths), sorted(set(DELETED) & paths)
    for name in DELETED.values():
        assert not hasattr(main, name), name
    # Nor their client functions, nor the cache of the regex pass behind /gesica/stats.
    assert not hasattr(main, "_GESICA_STATS_CACHE") and not hasattr(main, "_compute_gesica_stats")
    # What remains of the Stats tab, and the route the year series folded into.
    for path in ("/corpus/stats", "/corpus/fulltext-stats", "/corpus/stats/by-year/named"):
        assert path in paths


@pytest.mark.parametrize("url", [
    "/gesica/stats", "/geoai4ei/stats", "/documents/1/scenarios", "/gesica/deduplication/status",
    "/corpus/stats/by-year",
])
def test_the_deleted_routes_answer_404(url):
    assert _client().get(url).status_code == 404, url


def test_no_client_function_calls_a_deleted_route():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "frontend" / "src"
    sources = "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*.ts*")
                        if ".test." not in p.name)
    for needle in ("/gesica/stats", "/geoai4ei/stats", "/deduplication/status",
                   "/corpus/stats/by-year`", "fetchGesicaStats", "fetchCorpusStatsByYear(",
                   "sample_fulltext_docs"):
        assert needle not in sources, needle


# ── The dashboard cache ──────────────────────────────────────────────────────

class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _wait_for(cond, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def test_the_cache_serves_a_fresh_payload_without_computing():
    clock = _Clock()
    cache = C.DashboardCache(ttl_s=600, grace_s=600, clock=clock)
    calls = []
    compute = lambda: calls.append(1) or {"n": len(calls)}  # noqa: E731
    assert cache.get("k", compute) == {"n": 1}
    clock.t += 599
    assert cache.get("k", compute) == {"n": 1} and len(calls) == 1
    assert C.DASHBOARD_TTL_S == 600.0


def test_an_expired_payload_is_served_while_one_background_read_replaces_it():
    clock = _Clock()
    cache = C.DashboardCache(ttl_s=600, grace_s=600, clock=clock)
    release = threading.Event()
    calls = []

    def compute():
        calls.append(1)
        if len(calls) > 1:
            release.wait(2)
        return {"n": len(calls)}
    assert cache.get("k", compute) == {"n": 1}
    clock.t += 700                                # expired, within the grace
    assert cache.get("k", compute) == {"n": 1}    # the stale one, at once
    assert cache.get("k", compute) == {"n": 1}    # still, and no second refresh
    release.set()
    assert _wait_for(lambda: cache.get("k", compute) == {"n": 2})
    assert len(calls) == 2


def test_a_payload_older_than_the_grace_is_never_served():
    clock = _Clock()
    cache = C.DashboardCache(ttl_s=600, grace_s=600, clock=clock)
    n = iter(range(1, 10))
    cache.get("k", lambda: {"n": next(n)})
    clock.t += 1201
    assert cache.get("k", lambda: {"n": next(n)}) == {"n": 2}


def test_ten_visitors_at_once_cost_one_computation():
    cache = C.DashboardCache()
    calls, gate = [], threading.Event()

    def compute():
        calls.append(1)
        gate.wait(2)
        return {"n": len(calls)}
    out: list = []
    threads = [threading.Thread(target=lambda: out.append(cache.get("k", compute))) for _ in range(10)]
    for t in threads:
        t.start()
    time.sleep(0.1)
    gate.set()
    for t in threads:
        t.join(3)
    assert len(calls) == 1 and out == [{"n": 1}] * 10


def test_a_write_drops_the_payload_and_a_computation_in_flight_does_not_store_its_answer():
    cache = C.DashboardCache()
    cache.get("a", lambda: "a1")
    cache.get("b", lambda: "b1")
    cache.invalidate(["a"])
    assert cache.get("a", lambda: "a2") == "a2" and cache.get("b", lambda: "b2") == "b1"

    def compute_then_write_lands():
        cache.invalidate()                         # the write commits mid-computation
        return "before the write"
    assert cache.get("c", compute_then_write_lands) == "before the write"
    assert cache.get("c", lambda: "after the write") == "after the write"


def test_a_failed_computation_stores_nothing():
    clock = _Clock()
    cache = C.DashboardCache(ttl_s=600, grace_s=600, clock=clock)

    def boom():
        raise RuntimeError("db down")
    with pytest.raises(RuntimeError):
        cache.get("k", boom)
    assert cache.get("k", lambda: "ok") == "ok"
    # In the background, the stale payload stays served.
    clock.t += 700
    assert cache.get("k", boom) == "ok"
    assert _wait_for(lambda: "k" not in cache._refreshing)
    assert cache.get("k", lambda: "never") == "ok"


def test_the_writes_that_move_the_figures_drop_the_payloads():
    assert "invalidate_dashboard()" in inspect.getsource(C.corpus_maintenance)
    assert 'invalidate_dashboard(["fulltext"])' in inspect.getsource(C.embed_pending_chunks)
    for route in (C.get_corpus_stats, C.get_fulltext_stats, C.get_corpus_stats_by_year_named):
        assert "DASHBOARD_CACHE.get(" in inspect.getsource(route), route.__name__


# ── The heatmap builder, once ────────────────────────────────────────────────

def test_the_heatmap_builder():
    rows = [
        # per (scenario, source): the articles and those with a full text
        {"scenario_id": "usr-a", "source": "pubmed", "year": None, "per_source": 1, "n": 5, "n_fulltext": 2, "this_year": 2026},
        {"scenario_id": "usr-a", "source": "PubMed Central", "year": None, "per_source": 1, "n": 3, "n_fulltext": 1, "this_year": 2026},
        {"scenario_id": "usr-a", "source": None, "year": None, "per_source": 1, "n": 1, "n_fulltext": 0, "this_year": 2026},
        {"scenario_id": "usr-b", "source": "openalex", "year": None, "per_source": 1, "n": 4, "n_fulltext": 0, "this_year": 2026},
        {"scenario_id": "usr-gone", "source": "openalex", "year": None, "per_source": 1, "n": 9, "n_fulltext": 9, "this_year": 2026},
        # per (scenario, year)
        {"scenario_id": "usr-a", "source": None, "year": 2020, "per_source": 0, "n": 6, "n_fulltext": 2, "this_year": 2026},
        {"scenario_id": "usr-a", "source": None, "year": 1500, "per_source": 0, "n": 1, "n_fulltext": 0, "this_year": 2026},
        {"scenario_id": "usr-a", "source": None, "year": 2999, "per_source": 0, "n": 1, "n_fulltext": 0, "this_year": 2026},
        {"scenario_id": "usr-a", "source": None, "year": None, "per_source": 0, "n": 2, "n_fulltext": 0, "this_year": 2026},
        {"scenario_id": "usr-b", "source": None, "year": 2021, "per_source": 0, "n": 4, "n_fulltext": 0, "this_year": 2026},
        {"scenario_id": "usr-gone", "source": None, "year": 2021, "per_source": 0, "n": 9, "n_fulltext": 9, "this_year": 2026},
    ]
    # Two scenarios of the same name stay two rows of the heatmap.
    heatmap, by_year = C.build_scenario_matrices(rows, {"usr-a": "Flu", "usr-b": "Flu"})
    assert heatmap == {
        "usr-a": {"name": "Flu", "sources": {"PubMed": {"total": 8, "fulltext": 3},
                                             "Non précisé": {"total": 1, "fulltext": 0}}},
        "usr-b": {"name": "Flu", "sources": {"OpenAlex": {"total": 4, "fulltext": 0}}},
    }
    assert by_year == {"Flu": {"2020": 6, "2021": 4}}


# ── The SQL: no per-row probe, one duplicate filter, no per-document list ─────

def test_the_dashboard_sql_has_the_right_shape():
    from api.scenario_store import has_fulltext_chunk_sql
    for sql in (C.SCENARIO_MATRICES_SQL, C.FULLTEXT_BY_SOURCE_SQL):
        assert "EXISTS" not in sql, "a correlated probe per row"
        # The full text held is the stored flag the database keeps (Cost PR C), read on the
        # article's own row: no join to, nor probe of, the chunks.
        assert has_fulltext_chunk_sql("d") in sql
        assert "document_chunk" not in sql
    assert not hasattr(C, "HELD_FULLTEXT_DOCS_SQL")
    # One pass over the links for both matrices, the year series with the same filter.
    assert "GROUPING SETS" in C.SCENARIO_MATRICES_SQL and C.SCENARIO_MATRICES_SQL.count("article_scenarios") == 1
    for sql in (C.SCENARIO_MATRICES_SQL, C.LIBRARY_BY_YEAR_SQL):
        assert "is_duplicate IS NOT TRUE" in sql
    # Each distribution of /corpus/stats from its own index, and no count of the whole
    # library beside them.
    assert set(C.CORPUS_STATS_SQL) == {"by_project", "by_source", "by_year"}
    assert all(sql.count("COUNT(*)") == 1 and "GROUP BY" in sql for sql in C.CORPUS_STATS_SQL.values())
    src = inspect.getsource(C._compute_fulltext_stats)
    assert "LIMIT" not in src and "sample" not in src
    assert C.CHUNKS_BY_TYPE_SQL.count("FROM document_chunk") == 1


# ── Against the database ─────────────────────────────────────────────────────

SID_A, SID_B, SID_GONE = "usr-dash-a", "usr-dash-b", "usr-dash-gone"
DOCS = range(9850, 9880)


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:
        return False


@pytest.fixture()
def library(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    cur = db_conn.cursor()
    created_chunk_table = ensure_document_columns(cur)
    # A suite-bootstrapped database has a minimal chunk table (no pgvector on CI): the two
    # columns the indexing figures read, as production has them.
    cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding TEXT")
    cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding_attempts INTEGER DEFAULT 0")
    # And the identity key the duplicate count reads (`_count_corpus_duplicates`).
    for col in ("doi", "external_id", "authors"):
        cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} TEXT")
    cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
    if cur.fetchone()[0]:
        main._ensure_user_scenarios_table()

    def _clean():
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM article_scenarios WHERE document_id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM user_scenarios WHERE id = ANY(%s)", ([SID_A, SID_B, SID_GONE],))
    _clean()
    cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) VALUES "
                "(%s, 'Dash A', 'q', 'boolean', '{}'), (%s, 'Dash B', 'q', 'boolean', '{}')",
                (SID_A, SID_B))
    # 9850..9859: scenario A, pubmed, 2020; 9850..9853 with a full text (9853 by a legacy
    # 'full_text' chunk, which the held-full-text rule counts). 9860..9864: scenario B,
    # openalex, 2021. 9865: a duplicate in A (out of all three series). 9866: linked only to
    # a scenario that no longer exists.
    for i in DOCS:
        if i > 9866:
            break
        cur.execute("INSERT INTO literature_document (id, title, source, year, is_duplicate, doi) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (i, f"Dashboard doc {i}", "openalex" if 9860 <= i <= 9864 else "pubmed",
                     2021 if 9860 <= i <= 9864 else 2020, i == 9865, f"10.9/dash.{i}"))
        sid = SID_GONE if i == 9866 else (SID_B if 9860 <= i <= 9864 else SID_A)
        cur.execute("INSERT INTO article_scenarios (document_id, scenario_id) VALUES (%s, %s)", (i, sid))
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                    "VALUES (%s, 0, %s, 'title_abstract')", (i, f"Dashboard doc {i} abstract text"))
    for i in (9850, 9851, 9852):
        for k in (1, 2):                          # two sections: still one document
            cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                        "VALUES (%s, %s, 'A full-text section long enough', 'fulltext_section')", (i, k))
    cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                "VALUES (9853, 1, 'A legacy full-text chunk', 'full_text')")
    C.DASHBOARD_CACHE.invalidate()
    yield db_conn
    C.DASHBOARD_CACHE.invalidate()
    _clean()
    if created_chunk_table:
        cur.execute("DROP TABLE document_chunk")


def _add_fulltext_docs(cur, ids):
    for i in ids:
        cur.execute("INSERT INTO literature_document (id, title, source, year, doi, authors, url) "
                    "VALUES (%s, %s, 'pubmed', 2019, %s, %s, %s)",
                    (i, f"A long title for document {i} " * 3, f"10.9/more.{i}",
                     "Somebody A, Somebody B, Somebody C", f"https://example.org/{i}"))
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                    "VALUES (%s, 1, 'A full-text section long enough', 'fulltext_section')", (i,))


def test_the_fulltext_stats_do_not_grow_with_the_library(library):
    c = _client()
    first = c.get("/corpus/fulltext-stats")
    assert first.status_code == 200, first.text[:300]
    body = first.json()
    assert "sample_fulltext_docs" not in body and "computed_at" in body
    assert len(first.content) < 4096, len(first.content)
    # Thirteen more documents with a full text: the answer is the same size, give or take
    # the digits of its counters.
    _add_fulltext_docs(library.cursor(), range(9867, 9880))
    C.DASHBOARD_CACHE.invalidate()
    second = c.get("/corpus/fulltext-stats")
    assert abs(len(second.content) - len(first.content)) < 40, (len(first.content), len(second.content))
    assert second.json()["corpus"]["docs_with_fulltext"] == body["corpus"]["docs_with_fulltext"] + 13


def test_the_fulltext_stats_count_what_they_did_in_three_statements_then_none(library):
    with library.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM literature_document")
        total = cur.fetchone()[0]
        cur.execute("SELECT COUNT(DISTINCT document_id) FROM document_chunk "
                    "WHERE chunk_type IN ('fulltext_section', 'full_text')")
        with_ft = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*), COUNT(*) FILTER (WHERE chunk_type = 'fulltext_section'), "
                    "COUNT(*) FILTER (WHERE chunk_type = 'title_abstract') FROM document_chunk")
        n_chunks, n_ft_chunks, n_abs_chunks = cur.fetchone()
    with _statements() as cold:
        body = main.get_fulltext_stats()
    assert len(cold) == 3, cold
    assert body["corpus"]["total_documents"] == total
    assert body["corpus"]["docs_with_fulltext"] == with_ft
    assert body["corpus"]["docs_abstract_only"] == total - with_ft
    assert body["chunks"]["total"] == n_chunks and body["chunks"]["fulltext"] == n_ft_chunks
    assert body["chunks"]["abstract"] == n_abs_chunks
    pubmed = next(s for s in body["by_source"] if s["source"] == "PubMed")
    assert pubmed["with_fulltext"] >= 4 and pubmed["abstract_only"] == pubmed["total"] - pubmed["with_fulltext"]
    with _statements() as warm:
        assert main.get_fulltext_stats() is body
    assert warm == []


def test_the_corpus_stats_in_four_statements_then_none(library):
    with library.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM literature_document")
        total = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM document_chunk")
        chunks = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM literature_document WHERE year = 2020")
        in_2020 = cur.fetchone()[0]
    with _statements() as cold:
        body = main.get_corpus_stats()
    assert len(cold) == 4, cold
    assert body["total_documents"] == total == sum(body["by_project"].values())
    assert body["total_chunks"] == chunks and sum(body["by_source"].values()) == total
    assert body["by_year"][2020] == in_2020
    assert list(body["by_year"]) == sorted(body["by_year"], reverse=True)
    with _statements() as warm:
        main.get_corpus_stats()
    assert warm == []


def test_the_named_matrices_leave_duplicates_and_deleted_scenarios_out(library):
    with library.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM literature_document WHERE year = 2020 AND is_duplicate IS NOT TRUE")
        in_2020 = cur.fetchone()[0]
    with _statements() as cold:
        r = _client().get("/corpus/stats/by-year/named")
    assert r.status_code == 200, r.text[:300]
    assert len(cold) == 3, cold
    body = r.json()
    # The year series without the duplicate, like the two matrices.
    assert body["by_year"]["2020"] == in_2020
    assert body["heatmap_scenario_source"][SID_A] == {
        "name": "Dash A", "sources": {"PubMed": {"total": 10, "fulltext": 4}}}
    assert body["heatmap_scenario_source"][SID_B] == {
        "name": "Dash B", "sources": {"OpenAlex": {"total": 5, "fulltext": 0}}}
    assert SID_GONE not in body["heatmap_scenario_source"]
    assert body["scenario_by_year"]["Dash A"] == {"2020": 10}
    assert body["scenario_by_year"]["Dash B"] == {"2021": 5}
    with _statements() as warm:
        assert _client().get("/corpus/stats/by-year/named").json() == body
    assert warm == []
