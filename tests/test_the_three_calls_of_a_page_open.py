"""The calls behind every page open (WP-14).

Production, 28 October 2026, measured by the browser walk: the home page reached network
idle after 9 to 20 s and the scenario page after 13 to 16 s, each dominated by one call.

- `/filters-options` (every page): seven `SELECT DISTINCT` scans of the library for seven
  lists, six of which no screen read, to frame a year slider with two integers: 6 to 17 s,
  141 KB (audit A0-03, A4-12). Replaced by `/corpus/year-bounds`, one statement, cached.
- `/user-scenarios/{id}/embedding-status` (every scenario page): a correlated NOT EXISTS
  per summary chunk, an aggregate over every full-text chunk of the library, and a pending
  rule of its own: 5 to 10 s (audit A0-05, A4-23). Pinned here by the shape of its SQL and
  by what it counts; the screen reads it only while its panel is visible
  (frontend/src/components/useEmbeddingStatus.test.tsx).
- The scenario list is pinned in tests/test_scenario_list_payload.py.

And, read on the same page opens: the corpus route's later pages, which recomputed the
scenario's counters and distributions for each page (the distributions part of A4-20);
`GET /settings`, which ran `SELECT *` and dragged the cached JSON blobs out of the database
(A3-25); and the dormant flag of the rerank threshold, computed by two formulas (A3-27).
"""
from contextlib import contextmanager
import inspect
import json
import re

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import main  # noqa: E402
from api import corpus as C  # noqa: E402
from api import relevance as R  # noqa: E402
from api import scenarios as SC  # noqa: E402
from api import schema_boot as SB  # noqa: E402
from api.scenario_store import DEFAULT_RERANK_THRESHOLD, rerank_threshold_view  # noqa: E402
from conftest import ensure_document_columns  # noqa: E402

SID = "usr-page-open-test"
DOCS = range(9700, 9720)


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:
        return False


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


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


# ── /corpus/year-bounds ──────────────────────────────────────────────────────

@pytest.fixture()
def years(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    ensure_document_columns(db_conn.cursor())
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9690 AND 9699")
        # Two implausible years (a parsing accident) and one without a year: none of them
        # may frame the slider.
        cur.execute("INSERT INTO literature_document (id, title, source, year) VALUES "
                    "(9690, 'Too old', 'pubmed', 1500), (9691, 'Too new', 'pubmed', 2999), "
                    "(9692, 'No year', 'pubmed', NULL), (9693, 'Old', 'pubmed', 1801), "
                    "(9694, 'Recent', 'pubmed', 2024)")
    C._YEAR_BOUNDS_CACHE.update(at=None, value=None)
    yield db_conn
    C._YEAR_BOUNDS_CACHE.update(at=None, value=None)
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9690 AND 9699")


def test_the_year_bounds_are_one_statement_then_none(years):
    with years.cursor() as cur:
        cur.execute("SELECT MIN(year), MAX(year) FROM literature_document "
                    "WHERE year >= 1800 AND year <= EXTRACT(YEAR FROM CURRENT_DATE)::int")
        expected = cur.fetchone()
    with _statements() as first:
        got = main.get_corpus_year_bounds()
    assert len(first) == 1 and "MIN(year)" in first[0], first
    assert (got["year_min"], got["year_max"]) == tuple(expected)
    assert got["year_min"] <= 1801 and 2024 <= got["year_max"] < 2999
    with _statements() as again:
        assert main.get_corpus_year_bounds() == got
    assert again == [], "served from memory for ten minutes"


def test_the_year_bounds_route_answers_two_integers(years):
    r = _client().get("/corpus/year-bounds")
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"year_min", "year_max"}
    assert len(r.content) < 100


def test_the_year_bounds_are_read_from_an_index():
    assert "ix_litdoc_year" in dict(SB.PAGE_OPEN_INDEXES)
    assert dict(SB.PAGE_OPEN_INDEXES)["ix_litdoc_year"] == (
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_litdoc_year ON literature_document (year)")
    assert C.YEAR_BOUNDS_TTL_S == 600.0


def test_filters_options_is_gone():
    paths = {getattr(r, "path", None) for r in main.app.routes}
    assert "/filters-options" not in paths and "/corpus/year-bounds" in paths
    assert not hasattr(main, "get_filter_options")
    assert _client().get("/filters-options").status_code == 404


# ── /embedding-status ────────────────────────────────────────────────────────

def test_the_embedding_status_sql_has_the_right_shape():
    sql = SC.embedding_status_sql()
    from api.pipeline import _EMB_TODO_SQL
    # No correlated NOT EXISTS per summary chunk: abstract-only is a flag of the document.
    assert "NOT EXISTS" not in sql and "EXISTS (" not in sql
    # ONE read of the scenario's chunks of both types, grouped once by document: the two
    # aggregates joined by a FULL JOIN cost 0.7 to 1.4 million (JIT on every call).
    assert "FULL JOIN" not in sql
    assert sql.count("document_chunk") == 1 and len(re.findall(r"FROM document_chunk\b", sql)) == 0
    assert "c.chunk_type IN ('title_abstract', 'fulltext_section')" in sql
    assert sql.count("GROUP BY") == 1 and "GROUP BY document_id" in sql
    assert ":sid" in sql and sql.count("FROM article_scenarios") == 1
    # The worker's rule, the same string, for "pending", evaluated once per chunk in the
    # fenced projection: the content never reaches the aggregate.
    assert sql.count(_EMB_TODO_SQL) == 1 and sql.count("c.content") == 1
    assert "OFFSET 0" in sql
    assert "embedding_attempts" in _EMB_TODO_SQL and "LENGTH(c.content) > 20" in _EMB_TODO_SQL
    # One statement for the chunks: the route runs it, and no other chunk aggregate.
    route = inspect.getsource(SC.get_user_scenario_embedding_status)
    assert "embedding_status_sql()" in route and "document_chunk" not in route


def test_the_chunk_index_is_built_without_blocking_writes():
    ddl = dict(SB.PAGE_OPEN_INDEXES)["ix_doc_chunk_doc_type"]
    assert ddl.startswith("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_doc_chunk_doc_type ")
    assert "ON document_chunk (document_id, chunk_type)" in ddl
    perf = inspect.getsource(SB._ensure_performance_indexes)
    assert "for _name, _ddl in PAGE_OPEN_INDEXES:" in perf and "_ensure_concurrent_index(_name, _ddl)" in perf


@pytest.fixture()
def chunks(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    created_chunk_table = ensure_document_columns(db_conn.cursor())
    with db_conn.cursor() as cur:
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding TEXT")
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding_attempts INTEGER DEFAULT 0")
        cur.execute("DELETE FROM document_chunk WHERE document_id BETWEEN 9700 AND 9719")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9700 AND 9719")
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Page open', 'dengue', 'boolean', '{}')", (SID,))
        long_text = "A summary long enough for the worker to embed it."
        for doc in (9700, 9701, 9702, 9703):
            cur.execute("INSERT INTO literature_document (id, title, source, abstract) "
                        "VALUES (%s, %s, 'pubmed', %s)", (doc, f"Doc {doc}", long_text))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, 0.9)", (SID, doc))
        # 9700: abstract-only, embedded.  9701: abstract-only, pending.
        # 9702: full text; its summary waits (the worker embeds it), one section embedded,
        #       one pending, one refused three times (given up).
        # 9703: abstract-only, its summary refused three times: given up, not pending.
        rows = [
            (9700, "title_abstract", long_text, "[1]", 0),
            (9701, "title_abstract", long_text, None, 0),
            (9702, "title_abstract", long_text, None, 0),
            (9702, "fulltext_section", long_text, "[1]", 0),
            (9702, "fulltext_section", long_text, None, 0),
            (9702, "fulltext_section", long_text, None, 3),
            (9703, "title_abstract", long_text, None, 3),
        ]
        for i, (doc, kind, content, emb, attempts) in enumerate(rows):
            cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type, "
                        "embedding, embedding_attempts) VALUES (%s, %s, %s, %s, %s, %s)",
                        (doc, i, content, kind, emb, attempts))
        # A full-text chunk of ANOTHER scenario's document: never read here.
        cur.execute("INSERT INTO literature_document (id, title, source, abstract) "
                    "VALUES (9719, 'Elsewhere', 'pubmed', 'x')")
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                    "VALUES (9719, 0, %s, 'fulltext_section')", (long_text,))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM document_chunk WHERE document_id BETWEEN 9700 AND 9719")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9700 AND 9719")
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        if created_chunk_table:
            cur.execute("DROP TABLE document_chunk")


def test_the_embedding_status_counts_what_the_worker_will_do(chunks):
    st = main.get_user_scenario_embedding_status(SID)
    ta, ft, ao = st["title_abstract_chunks"], st["fulltext"], st["abstract_only"]
    # The summary of the full-text document is pending: the worker embeds it.
    assert (ta["total_docs"], ta["embedded_docs"], ta["pending_docs"]) == (4, 1, 2)
    assert (ft["total_docs"], ft["total_chunks"], ft["embedded_chunks"], ft["pending_chunks"]) == (1, 3, 1, 1)
    assert (ft["docs_pending"], ft["docs_fully_embedded"]) == (1, 0)
    # Abstract-only: the three documents without a full text, by a flag, not a subtraction.
    # Embedded is counted too: 9703, given up, is neither pending nor embedded.
    assert (ao["total_docs"], ao["pending_docs"], ao["embedded_docs"]) == (3, 1, 1)
    assert st["total_pending_chunks"] == 3                      # 9701, 9702's summary, 9702's section
    assert st["docs_pending"] == 2                              # 9701 and 9702, each once
    assert st["given_up_chunks"] == 2                           # refused three times: not waited for
    # 9703 has no vector and nothing pending: neither indexed nor in progress. 9702's
    # refused section leaves the document indexed by its other chunks.
    assert st["given_up_docs"] == 1
    assert st["status"] == "partial"

    # A full-text document whose sections were ALL refused three times, its summary
    # embedded: nothing of its full text is pending, and none of it is searchable. It is
    # not complete in full text (it was, by "nothing pending" alone), and it stays
    # indexed by its summary.
    with chunks.cursor() as cur:
        cur.execute("INSERT INTO literature_document (id, title, source, abstract) "
                    "VALUES (9704, 'Doc 9704', 'pubmed', 'A summary long enough for the worker.')")
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES (%s, 9704, 0.9)", (SID,))
        for i, (kind, emb, attempts) in enumerate((("title_abstract", "[1]", 0),
                                                   ("fulltext_section", None, 3),
                                                   ("fulltext_section", None, 3))):
            cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type, "
                        "embedding, embedding_attempts) VALUES (9704, %s, %s, %s, %s, %s)",
                        (20 + i, "A section long enough for the worker to embed it.", kind, emb, attempts))
    st = main.get_user_scenario_embedding_status(SID)
    ft = st["fulltext"]
    assert (ft["total_docs"], ft["docs_fully_embedded"], ft["docs_pending"]) == (2, 0, 1)
    assert (ft["embedded_chunks"], ft["pending_chunks"]) == (1, 1)
    assert st["given_up_chunks"] == 4 and st["given_up_docs"] == 1


def test_a_corpus_whose_only_leftovers_were_given_up_is_complete(chunks):
    with chunks.cursor() as cur:
        cur.execute("UPDATE document_chunk SET embedding = '[1]' WHERE document_id BETWEEN 9700 AND 9703 "
                    "AND COALESCE(embedding_attempts, 0) < 3")
    st = main.get_user_scenario_embedding_status(SID)
    assert st["total_pending_chunks"] == 0 and st["status"] == "complete", st["status_label"]
    # Complete, since nothing is left for the worker, but 9703 is not counted as indexed:
    # the card shows it apart (frontend/src/lib/embeddingStatus.ts, indexingCoverage).
    assert st["docs_pending"] == 0 and st["given_up_docs"] == 1
    ao = st["abstract_only"]
    assert (ao["total_docs"], ao["pending_docs"], ao["embedded_docs"]) == (3, 0, 2)
    # 9702: two sections embedded and one given up. Complete in full text: the refused
    # section will never carry a vector, and the full text is searchable through the others.
    assert st["fulltext"]["docs_fully_embedded"] == 1


def test_a_document_the_chunker_cannot_cut_is_not_pending(chunks):
    """A document without a chunk waits only if the chunker can still cut it. 'Erratum.'
    with no abstract (under 30 characters) and a record outside the literev context never
    get a chunk (`_backfill_title_abstract_chunks`): counted as pending, they held the
    indexing card in progress, read every 15 s, for good."""
    with chunks.cursor() as cur:
        # The chunker writes created_at, which a table built by an older test may lack.
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT now()")
        cur.execute("UPDATE document_chunk SET embedding = '[1]' WHERE document_id BETWEEN 9700 AND 9703 "
                    "AND COALESCE(embedding_attempts, 0) < 3")
        for doc, title, abstract, ctx in (
                (9705, "Erratum.", None, "literev"),
                (9706, "A record long enough to be cut", "An abstract of its own.", "literev"),
                (9707, "A record kept in another context of the library", "Its abstract.", "gesica")):
            cur.execute("INSERT INTO literature_document (id, title, source, abstract, project_context) "
                        "VALUES (%s, %s, 'pubmed', %s, %s)", (doc, title, abstract, ctx))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                        "VALUES (%s, %s, 0.9)", (SID, doc))
    st = main.get_user_scenario_embedding_status(SID)
    assert (st["chunkless"], st["chunkless_pending"], st["chunkless_uncuttable"]) == (3, 1, 2)
    assert st["status"] == "partial"                           # 9706 is still to cut
    assert st["counts"]["chunkless_uncuttable"] == 2
    # Counted for the embedding status only: the other routes of a page open (/counts,
    # the corpus first page) run the shared statement without it, and say nothing of it
    # rather than a zero that was not counted.
    from api.scenario_store import scenario_counts
    assert "chunkless_uncuttable" not in scenario_counts(SID)
    assert scenario_counts(SID, with_uncuttable=True)["chunkless_uncuttable"] == 2

    # The chunker's own rule agrees: it cuts 9706 and leaves the two others.
    assert R._backfill_title_abstract_chunks(SID) == 1
    st = main.get_user_scenario_embedding_status(SID)
    assert (st["chunkless"], st["chunkless_pending"], st["chunkless_uncuttable"]) == (2, 0, 2)
    assert st["total_pending_chunks"] == 1                      # 9706's new summary

    with chunks.cursor() as cur:
        cur.execute("UPDATE document_chunk SET embedding = '[1]' WHERE document_id = 9706")
    st = main.get_user_scenario_embedding_status(SID)
    # Nothing left for the worker nor the chunker: complete, the two uncut documents
    # neither indexed nor in progress (the card shows them apart).
    assert st["status"] == "complete", st["status_label"]
    assert (st["chunkless_pending"], st["chunkless_uncuttable"], st["total_pending_chunks"]) == (0, 2, 0)


def test_the_chunker_rule_is_written_once():
    from api.scenario_store import scenario_counts_sql, title_abstract_cuttable_sql
    rule = title_abstract_cuttable_sql("ld")
    backfill = inspect.getsource(R._backfill_title_abstract_chunks)
    assert "WHERE {title_abstract_cuttable_sql('ld')}" in backfill and ">= 30" not in backfill
    assert "project_context = 'literev'" in rule and ">= 30" in rule and "is_duplicate IS NOT TRUE" in rule
    # The chunk lookup first: an index probe, false for almost every document, so the row
    # rule (a string built and measured, six times the cost) runs for the chunkless few.
    # The other order cost a 41k scenario 17% more on every count.
    sql = scenario_counts_sql(with_uncuttable=True)
    probe = "NOT EXISTS (SELECT 1 FROM document_chunk c WHERE c.document_id = d.id)"
    assert f"{probe} AND {title_abstract_cuttable_sql('d')} IS NOT TRUE" in sql
    assert "AS chunkless_uncuttable" in sql


def test_the_shared_count_does_not_pay_for_the_uncuttable_documents():
    """/counts and the corpus first page run scenario_counts on every page open, and only
    /embedding-status reads `chunkless_uncuttable`: the shared statement leaves it out, so
    the row rule never runs there (it cost a 41k scenario 0.2 s a count)."""
    from api.scenario_store import scenario_counts_sql, title_abstract_cuttable_sql
    sql = scenario_counts_sql()
    assert "chunkless_uncuttable" not in sql and title_abstract_cuttable_sql("d") not in sql
    assert "AS chunkless," in sql                     # the chunkless count itself stays
    for caller in (SC.get_user_scenario_corpus, SC._scenario_counts):
        assert "with_uncuttable" not in inspect.getsource(caller)
    assert "with_uncuttable=True" in inspect.getsource(SC.get_user_scenario_embedding_status)


def _plan_nodes(node):
    yield node
    for child in node.get("Plans", []):
        yield from _plan_nodes(child)


def test_the_embedding_status_reads_the_chunks_once_and_groups_no_content(chunks):
    """The plan, read from the database: one scan of document_chunk (the FULL JOIN version
    read it twice), and no aggregate fed with the chunk content (it went through two
    sorts on disk, about 1.3 KB a chunk). Neither depends on the volume of the fixture."""
    from sqlalchemy import text
    with main.engine.connect() as conn:
        doc = conn.execute(text("EXPLAIN (VERBOSE, FORMAT JSON) " + SC.embedding_status_sql()),
                           {"sid": SID}).scalar()
    plan = (doc if isinstance(doc, list) else json.loads(doc))[0]["Plan"]
    nodes = list(_plan_nodes(plan))
    chunk_scans = [n for n in nodes if n.get("Relation Name") == "document_chunk"]
    assert len(chunk_scans) == 1, [n["Node Type"] for n in chunk_scans]
    for agg in (n for n in nodes if n["Node Type"] == "Aggregate"):
        for fed in agg.get("Plans", []):
            assert "c.content" not in fed.get("Output", []), (agg.get("Strategy"), fed["Node Type"])


def test_the_embedding_status_runs_without_jit(chunks):
    """A short count never pays back a JIT compilation (0.45 to 1.3 s measured on the
    previous form, still 57 ms on this one for a 41k scenario, whose estimate crosses
    jit_above_cost): the statement runs under SET LOCAL jit = off."""
    with _statements() as seen:
        main.get_user_scenario_embedding_status(SID)
    at = next(i for i, s in enumerate(seen) if "WITH chunk AS" in s)
    assert seen[at - 1].strip() == "SET LOCAL jit = off", seen[at - 1]


# ── the corpus route: a later page reads its articles only ───────────────────

_FIRST_PAGE_KEYS = ("total", "counts", "filtered_total", "year_distribution", "source_distribution",
                    "source_breakdown", "above_threshold", "relevant")


def test_a_later_page_of_the_corpus_skips_the_counters_and_the_distributions(chunks, monkeypatch):
    calls: list[str] = []
    real = SC.scenario_counts
    monkeypatch.setattr(SC, "scenario_counts", lambda *a, **k: calls.append("counts") or real(*a, **k))
    # The flag is ignored on the first page, which always carries everything.
    first = main.get_user_scenario_corpus(SID, limit=2, offset=0, abstract_chars=None, page_only=True)
    assert calls == ["counts"] and first["page_only"] is False
    assert first["total"] == 4 and first["year_distribution"] is not None and "counts" in first
    with _statements() as seen:
        later = main.get_user_scenario_corpus(SID, limit=2, offset=2, abstract_chars=None, page_only=True)
    assert calls == ["counts"], "a later page does not recount the scenario"
    assert later["page_only"] is True and len(later["articles"]) == 2
    for key in _FIRST_PAGE_KEYS:
        assert key not in later, key
    assert not any("GROUP BY d.year" in s or "GROUP BY d.source" in s for s in seen)
    assert {a["id"] for a in first["articles"]} | {a["id"] for a in later["articles"]} == {9700, 9701, 9702, 9703}


def test_a_later_page_without_the_flag_is_answered_whole(chunks):
    """The slim later page is asked for, never assumed. A screen loaded before it replaced
    its data with the page it received ({...next, articles: [...]}): without `total` and
    the distributions, its corpus tab threw on the next render, for every tab left open
    across the deploy. Without the flag, a later page is answered as before."""
    later = main.get_user_scenario_corpus(SID, limit=2, offset=2, abstract_chars=None)
    assert later["page_only"] is False and len(later["articles"]) == 2
    for key in _FIRST_PAGE_KEYS:
        assert key in later, key
    assert later["total"] == 4 and later["counts"]["total"] == 4
    assert sum(r["count"] for r in later["source_distribution"]) == 4
    # Through HTTP: the query parameter, read by FastAPI.
    c = _client()
    slim = c.get(f"/user-scenarios/{SID}/corpus", params={"limit": 2, "offset": 2, "page_only": "true"}).json()
    whole = c.get(f"/user-scenarios/{SID}/corpus", params={"limit": 2, "offset": 2}).json()
    assert slim["page_only"] is True and "total" not in slim
    assert whole["page_only"] is False and whole["total"] == 4


# ── GET /settings ────────────────────────────────────────────────────────────

@pytest.fixture()
def settings_row(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('scenario_settings') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_scenario_settings_table()
        for ensure in ("_ensure_variables_columns", "_ensure_model_spec_columns"):
            if hasattr(main, ensure):
                getattr(main, ensure)()
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, rerank_threshold, "
                    "clustering_json, evidence_brief_json, variables_json, updated_at) "
                    "VALUES (%s, 0.6, 0.64, %s::jsonb, '{}'::jsonb, 'null'::jsonb, NOW())",
                    (SID, '{"clusters": [' + ",".join(['{"x": 1}'] * 5000) + "]}"))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))


def test_settings_select_the_scalars_and_flag_the_blobs_in_the_database(settings_row):
    with _statements() as seen:
        r = _client().get(f"/scenarios/{SID}/settings")
    assert r.status_code == 200, r.text
    body = r.json()
    assert not any("SELECT *" in s for s in seen), seen
    read = [s for s in seen if '"has:' in s]
    assert len(read) == 1, seen
    # The blobs appear only inside their flags, never as a selected column.
    assert '"ss"."clustering_json"' not in read[0] and 'ss."clustering_json",' not in read[0]
    assert 'jsonb_typeof(ss."clustering_json") IS NOT NULL' in read[0]
    assert body["cached"]["clustering"] is True
    # An empty object and a JSON null are not a cached artefact, as `bool()` said before.
    assert body["cached"]["evidence_brief"] is False and body["cached"]["variables"] is False
    assert "clustering_json" not in body and len(r.content) < 2_000
    assert body["similarity_threshold"] == 0.6 and body["scenario_id"] == SID


# ── one rerank_threshold_view for GET and PATCH ──────────────────────────────

def test_the_rerank_view_is_one_formula(monkeypatch):
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", False)
    assert rerank_threshold_view(0.64) == {"rerank_threshold": DEFAULT_RERANK_THRESHOLD,
                                           "rerank_threshold_stored": 0.64,
                                           "rerank_threshold_dormant": True}
    assert rerank_threshold_view(None)["rerank_threshold_dormant"] is False
    assert rerank_threshold_view(0)["rerank_threshold_dormant"] is False
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    assert rerank_threshold_view(0.64) == {"rerank_threshold": 0.64, "rerank_threshold_stored": 0.64,
                                           "rerank_threshold_dormant": False}
    get_src = inspect.getsource(R.get_scenario_settings)
    patch_src = inspect.getsource(R.update_scenario_settings)
    for src in (get_src, patch_src):
        assert "rerank_threshold_view(" in src
        assert "rerank_threshold_dormant\"]" not in src and "not CROSS_ENCODER_ENABLED and bool(" not in src


def test_get_and_patch_agree_on_a_dormant_threshold(settings_row, monkeypatch):
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", False)
    with settings_row.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Page open', 'dengue', 'boolean', '{}') ON CONFLICT (id) DO NOTHING", (SID,))
    try:
        c = _client()
        got = c.get(f"/scenarios/{SID}/settings").json()
        patched = c.patch(f"/scenarios/{SID}/settings", json={"rerank_threshold": 0.64},
                          headers={"X-API-Key": "test-write-key"}).json()
        keys = ("rerank_threshold", "rerank_threshold_stored", "rerank_threshold_dormant")
        assert {k: got[k] for k in keys} == {k: patched[k] for k in keys} == {
            "rerank_threshold": 0.0, "rerank_threshold_stored": 0.64, "rerank_threshold_dormant": True}
    finally:
        with settings_row.cursor() as cur:
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
