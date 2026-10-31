"""The heavy per-scenario reads ask the database once, and answer the same (WP-18).

Each section pins one finding of the audit: how many statements a read sends (the statement
listener of tests/test_the_three_calls_of_a_page_open.py), and, where a read was rewritten,
that the new read and the old one agree on a seeded corpus. A faster read that changed a
figure would be a regression, not an improvement, so the old reads are kept here, verbatim,
as the reference."""
from __future__ import annotations

import random
from contextlib import contextmanager

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from conftest import ensure_document_columns  # noqa: E402
from sqlalchemy import text  # noqa: E402

SID = "usr-wp18-heavy-reads"
DOCS = range(9610, 9660)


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


_PARAM_TEXTS = ("the basic reproduction number was 2.4", "an incubation period of five days",
                "the case fatality ratio reached 3%", "R0 estimated from the outbreak")
_PLAIN_TEXTS = ("a descriptive surveillance report of the season", "breeding sites in urban settings",
                "questionnaire on household practices and knowledge", "hospital records of the cohort")


def _seed(cur) -> None:
    """Fifty articles with every case the gates distinguish: duplicates, excluded, included,
    pending, unscored, scored by the cross-encoder or not, abstracts long, short or absent,
    and a term of measure in the title, in the abstract, or nowhere."""
    rng = random.Random(18)
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
    cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
    cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                "VALUES (%s, 'Heavy reads', 'dengue', 'boolean', '{}', TRUE)", (SID,))
    for i in DOCS:
        k = i - DOCS[0]
        title = ("Serial interval of dengue" if k % 11 == 0 else f"Article {i}")
        abstract = (None if k % 13 == 0 else "too short" if k % 17 == 0
                    else rng.choice(_PARAM_TEXTS if k % 3 == 0 else _PLAIN_TEXTS) + " " + "x" * 40)
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, is_duplicate, project_context, "
                    "year, journal, language, quality_score, citation_count, doi) "
                    "VALUES (%s, %s, %s, 'pubmed', %s, 'literev', %s, %s, %s, %s, %s, %s)",
                    (i, title, abstract, k % 19 == 0, 2000 + k % 25, rng.choice(["Lancet", "BMJ", "  "]),
                     rng.choice(["en", "fr", None]), rng.choice([0.4, 0.8, None]), rng.choice([3, None]),
                     f"10.1/{i}" if k % 2 else None))
        status = ("excluded" if k % 7 == 0 else "included" if k % 9 == 0
                  else "pending" if k % 23 == 0 else None)
        sim = None if k % 29 == 0 else round(rng.random(), 3)
        rer = None if k % 4 == 0 else round(rng.random(), 3)
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, rerank_score, "
                    "screening_status) VALUES (%s, %s, %s, %s, %s)", (SID, i, sim, rer, status))
    cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, rerank_threshold, "
                "similarity_threshold_set_at) VALUES (%s, 0.45, 0.3, NOW()) "
                "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45, rerank_threshold = 0.3, "
                "similarity_threshold_set_at = NOW()", (SID,))


@pytest.fixture()
def corpus(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created_chunk_table = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col in ("similarity_score", "rerank_score"):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} DOUBLE PRECISION")
        # What the register reads of a link, whatever shape an earlier test left the table in.
        for col, typ in (("screening_status", "TEXT"), ("screening_reason", "TEXT"),
                         ("kappa_final_status", "VARCHAR(20)"), ("reviewer_1_status", "VARCHAR(20)"),
                         ("reviewer_2_status", "VARCHAR(20)")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        # The side table and its triggers, now that the documents table exists (a fresh CI
        # database has none when `main` is imported).
        main._ensure_param_terms()
        _seed(cur)
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM document_param_terms WHERE document_id = ANY(%s)", (list(DOCS),))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        if created_chunk_table:
            cur.execute("DROP TABLE document_chunk")


# ── A3-28: the threshold curve, one read instead of three ────────────────────
def _old_curve_inputs(scenario_id: str, score: str) -> dict:
    """`_threshold_curve_inputs` as it was before WP-18: three statements, and the regex over
    the title and the abstract of every candidate. The reference the new read must match."""
    from api.param_terms import PARAM_RX
    from api.scenario_store import (has_abstract_sql, scenario_rerank_threshold_sql,
                                    scenario_threshold_sql, screening_status_sql)
    rerank = score == "rerank"
    col = "ars.rerank_score" if rerank else "COALESCE(ars.similarity_score, 0)"
    other_half = (f" AND COALESCE(ars.similarity_score, 0) >= {scenario_threshold_sql(':sid')}"
                  if rerank else
                  f" AND (ars.rerank_score IS NULL"
                  f" OR ars.rerank_score >= {scenario_rerank_threshold_sql(':sid')})")
    sql_where = f"""
        FROM literature_document d
        JOIN article_scenarios ars ON ars.document_id = d.id
        WHERE ars.scenario_id = :sid
          AND d.is_duplicate IS NOT TRUE
          AND {screening_status_sql('d', 'ars')} IS DISTINCT FROM 'excluded'
          {other_half}
    """
    only_scored = " AND ars.rerank_score IS NOT NULL" if rerank else ""
    with main.engine.connect() as conn:
        rows = [(float(r["s"]), bool(r["p"])) for r in conn.execute(text(f"""
            SELECT {col} AS s,
                   ((COALESCE(d.title, '') || ' ' || COALESCE(d.abstract, '')) ~* :rx) AS p
            {sql_where}
              AND {screening_status_sql('d', 'ars')} IS DISTINCT FROM 'included'
              AND {has_abstract_sql('d')}
              {only_scored}
            ORDER BY s DESC
        """), {"sid": scenario_id, "rx": PARAM_RX}).mappings()]
        head = conn.execute(text(f"""
            SELECT COUNT(*) FILTER (
                     WHERE {screening_status_sql('d', 'ars')} = 'included') AS included,
                   COUNT(*) FILTER (
                     WHERE {screening_status_sql('d', 'ars')} IS DISTINCT FROM 'included'
                       AND {has_abstract_sql('d')}
                       AND {'ars.rerank_score' if rerank else 'ars.similarity_score'} IS NULL) AS unscored
            {sql_where}
        """), {"sid": scenario_id}).mappings().first() or {}
        decided = [(float(r["s"]), bool(r["inc"])) for r in conn.execute(text(f"""
            SELECT {col} AS s,
                   ({screening_status_sql('d', 'ars')} = 'included') AS inc
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid
              AND d.is_duplicate IS NOT TRUE
              AND {screening_status_sql('d', 'ars')} IN ('included', 'excluded')
              AND {has_abstract_sql('d')}
              {other_half}
              {only_scored}
            ORDER BY s DESC
        """), {"sid": scenario_id}).mappings()]
    return {"rows": rows, "included": int(head.get("included") or 0),
            "unscored": int(head.get("unscored") or 0), "decided": decided}


def _comparable(d: dict) -> tuple:
    return (sorted(d["rows"], reverse=True), d["included"], d["unscored"], sorted(d["decided"], reverse=True))


@pytest.mark.parametrize("score", ["similarity", "rerank"])
def test_the_threshold_curve_reads_once_and_agrees_with_the_three_reads(corpus, score, monkeypatch):
    """One statement, and the same points, counters and decisions as the three statements
    it replaces, whatever state the stored flags are in: fresh, computed from an older text,
    computed with an older regex, or absent. The rerank half of the gate is on, so both
    scores read the other half."""
    from api import relevance
    from api.param_terms import PARAM_RX_VERSION, backfill_param_terms
    monkeypatch.setattr("api.scenario_store.cross_encoder_enabled", lambda: True)
    ref = _comparable(_old_curve_inputs(SID, score))
    assert ref[0], "the seeded corpus has candidates"
    assert any(p for _, p in ref[0]) and not all(p for _, p in ref[0])

    def _check():
        with _statements() as seen:
            got = relevance._threshold_curve_inputs(SID, score)
        assert len(seen) == 1, seen
        assert _comparable(got) == ref

    with main.engine.begin() as c:                          # no flag at all: the regex answers
        c.execute(text("DELETE FROM document_param_terms WHERE document_id = ANY(:ids)"), {"ids": list(DOCS)})
    _check()
    backfill_param_terms()                                    # every flag current
    _check()
    with main.engine.begin() as c:
        # Flags that LIE, which a reader must not trust: inverted, from another text or
        # with another regex. The answer stays the regex's.
        c.execute(text("UPDATE document_param_terms SET in_title_abstract = NOT in_title_abstract, "
                       "ta_hash = ta_hash + 1 WHERE document_id = ANY(:ids) AND document_id % 2 = 0"),
                  {"ids": list(DOCS)})
        c.execute(text("UPDATE document_param_terms SET in_title_abstract = NOT in_title_abstract, "
                       "rx_version = :v WHERE document_id = ANY(:ids) AND document_id % 2 = 1"),
                  {"ids": list(DOCS), "v": PARAM_RX_VERSION + 1})
    _check()


def test_the_flag_is_written_at_ingest_and_follows_the_text(corpus):
    """The trigger writes the flag when an article is inserted, rewrites it when its title
    or abstract changes, and removes it with the article; the backfill then has nothing
    left to write."""
    from api.param_terms import PARAM_RX_VERSION, backfill_param_terms

    def _flag(i):
        with main.engine.connect() as c:
            return c.execute(text("SELECT in_title_abstract, rx_version FROM document_param_terms "
                                  "WHERE document_id = :i"), {"i": i}).first()

    doc = DOCS[-1] + 1
    with main.engine.begin() as c:
        c.execute(text("DELETE FROM literature_document WHERE id = :i"), {"i": doc})
        c.execute(text("INSERT INTO literature_document (id, title, abstract, source) "
                       "VALUES (:i, 'Mpox', 'the serial interval was 9 days', 'pubmed')"), {"i": doc})
    try:
        assert tuple(_flag(doc)) == (True, PARAM_RX_VERSION)
        with main.engine.begin() as c:
            c.execute(text("UPDATE literature_document SET abstract = 'a case series' WHERE id = :i"), {"i": doc})
        assert tuple(_flag(doc)) == (False, PARAM_RX_VERSION)
        backfill_param_terms()
        assert backfill_param_terms()["written"] == 0
    finally:
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM literature_document WHERE id = :i"), {"i": doc})
    assert _flag(doc) is None


# ── A6-08: the parameter candidate scan, cached per corpus fingerprint ───────
def _old_candidate_ids(scenario_id: str) -> list[int]:
    """The candidate scan's selection before WP-18: the regex over the title and the abstract
    of every relevant article, or over its full-text chunks."""
    from api.param_terms import PARAM_RX
    from api.scenario_store import _get_scenario_threshold, relevant_gate_tail_sql
    with main.engine.connect() as conn:
        return sorted(int(r[0]) for r in conn.execute(text(f"""
            SELECT d.id
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            CROSS JOIN LATERAL (
                SELECT EXISTS (SELECT 1 FROM document_chunk c
                               WHERE c.document_id = d.id
                                 AND c.chunk_type IN ('fulltext_section', 'full_text')
                                 AND c.content ~* :rx) AS in_fulltext
            ) ft
            WHERE ars.scenario_id = :sid
              AND d.is_duplicate IS NOT TRUE
              AND {relevant_gate_tail_sql('d', 'ars', ':thr')}
              AND ((COALESCE(d.title, '') || ' ' || COALESCE(d.abstract, '')) ~* :rx OR ft.in_fulltext)
        """), {"sid": scenario_id, "thr": _get_scenario_threshold(scenario_id), "rx": PARAM_RX}))


def _fulltext(cur, doc: int, body: str) -> None:
    cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                "VALUES (%s, 1, %s, 'fulltext_section')", (doc, body))


def test_the_candidate_scan_selects_what_the_regex_selected(corpus):
    """The scan reads the stored flag for the title and the abstract: the same articles as
    the regex, with the flags current or lying."""
    from api import variables
    from api.param_terms import backfill_param_terms
    with corpus.cursor() as cur:
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(DOCS),))
        _fulltext(cur, DOCS[1], "Methods. The generation time was estimated at 12 days.")
    ref = _old_candidate_ids(SID)
    assert ref
    backfill_param_terms()
    assert sorted(a["id"] for a in variables._parameter_candidate_articles(SID)) == ref
    with main.engine.begin() as c:
        c.execute(text("UPDATE document_param_terms SET in_title_abstract = NOT in_title_abstract, "
                       "ta_hash = ta_hash + 1 WHERE document_id = ANY(:ids)"), {"ids": list(DOCS)})
    assert sorted(a["id"] for a in variables._parameter_candidate_articles(SID)) == ref


def test_the_candidates_route_is_served_from_its_cache_until_the_corpus_moves(corpus, monkeypatch):
    """The route answers exactly what the full scan answers. A second call reads the corpus
    fingerprint only (the threshold, one statement) and does not scan; a full text added to a
    relevant article, an abstract rewritten or a threshold moved changes the fingerprint, and
    the next call scans again and agrees with the scan."""
    from fastapi.testclient import TestClient

    from api import variables
    from api.core import _EXPENSIVE_PATTERNS
    variables._PARAM_CANDIDATES_CACHE.clear()
    # The route is on the expensive list now: its calls here must not spend the per-address
    # budget of the tests that follow.
    monkeypatch.setattr(main.expensive_limiter, "is_allowed", lambda ip: True)
    monkeypatch.setattr(main.global_expensive_limiter, "is_allowed", lambda ip: True)
    scans = []
    real = variables._parameter_candidate_articles

    def _counted(*a, **k):
        scans.append(a)
        return real(*a, **k)
    monkeypatch.setattr(variables, "_parameter_candidate_articles", _counted)
    client = TestClient(main.app)

    def _expected():
        arts = real(SID, None, 0)
        by: dict[str, int] = {}
        for a in arts:
            for p in a["params_mentioned"]:
                by[p] = by.get(p, 0) + 1
        return len(arts), by, [(a["id"], a["params_mentioned"]) for a in arts]

    def _got():
        body = client.get(f"/scenarios/{SID}/epidemic-parameters/candidates").json()
        return body["n_candidates"], body["by_parameter"], [(a["id"], a["parameters"]) for a in body["articles"]]

    with corpus.cursor() as cur:
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(DOCS),))
    assert _got() == _expected() and len(scans) == 1
    want = _expected()
    with _statements() as seen:
        assert _got() == want
    assert len(scans) == 1, "a warm call does not scan"
    # The scenario check, the threshold and the fingerprint: nothing reads a chunk's text.
    assert not any("~*" in s for s in seen), seen
    relevant = [a["id"] for a in main._get_above_threshold_articles(SID, full_rows=0)]
    plain = next(i for i in relevant if i not in {a for a, _ in _expected()[2]})
    for change in (
            lambda cur: _fulltext(cur, plain, "Results. The case fatality ratio was 2%."),
            lambda cur: cur.execute("UPDATE literature_document SET abstract = %s WHERE id = %s",
                                    ("the incubation period lasted a week " + "y" * 40, relevant[0])),
            lambda cur: cur.execute("UPDATE scenario_settings SET similarity_threshold = 0.2 "
                                    "WHERE scenario_id = %s", (SID,))):
        with corpus.cursor() as cur:
            change(cur)
        before = len(scans)
        assert _got() == _expected()
        assert len(scans) == before + 1, "the corpus moved: the scan runs again"
    assert any(rx.match(f"/scenarios/{SID}/epidemic-parameters/candidates") for rx in _EXPENSIVE_PATTERNS)


# ── A6-23: the register reads the relevant subset once for its thirteen variables ──
def _old_value_counts(conn, scenario_id: str, thr: float) -> dict:
    """`_value_counts` before WP-18: one UNION ALL branch, one join and one gate per variable."""
    from api.scenario_store import relevant_gate_sql
    from api.variables_of_interest import _VALUE_SOURCES, _rows
    gate = relevant_gate_sql("d", "ars", ":thr")
    branches = [f"""
        SELECT '{key}' AS var, {expr} AS value, COUNT(*) AS n
        FROM literature_document d
        JOIN article_scenarios ars ON ars.document_id = d.id
        WHERE ars.scenario_id = :sid AND {gate}
        GROUP BY 2
    """ for key, expr in _VALUE_SOURCES]
    out: dict = {}
    for r in _rows(conn, " UNION ALL ".join(branches) + " ORDER BY 1, 3 DESC, 2", scenario_id, thr):
        if (r["value"] or "").strip():
            out.setdefault(r["var"], []).append({"value": r["value"], "n": int(r["n"])})
    return out


def test_the_register_counts_its_values_in_one_scan_and_the_same_counts(corpus):
    from api import variables_of_interest as VOI
    for thr in (0.45, 0.1):
        with main.engine.connect() as conn:
            ref = _old_value_counts(conn, SID, thr)
            with _statements() as seen:
                got = VOI._value_counts(conn, SID, thr)
        assert got == ref
        assert ref.get("language") and ref.get("journal") and ref.get("screening")
        assert len(seen) == 1 and seen[0].count("JOIN article_scenarios") == 1, seen


# ── A6-24: who reads 25 rows asks for 25, who asks "is there one?" asks EXISTS ──
def test_a_limit_reads_the_first_rows_and_exists_answers_like_the_list(corpus):
    from api import relevance as R
    every = R._get_above_threshold_articles(SID, full_rows=3)
    assert len(every) > 5
    assert R._get_above_threshold_articles(SID, full_rows=3, limit=5) == every[:5]
    assert R._get_above_threshold_articles(SID, full_rows=3, limit=0) == []
    with _statements() as seen:
        assert R._has_above_threshold_articles(SID) is True
    assert len(seen) == 2 and "EXISTS" in seen[-1]                 # the threshold, then EXISTS
    # Above every score, the hand-included articles are still relevant; a scenario with no
    # article has none.
    assert R._has_above_threshold_articles(SID, 2.0) is bool(R._get_above_threshold_articles(SID, 2.0)) is True
    assert R._has_above_threshold_articles("usr-wp18-nothing", 0.1) is False
    assert R._get_above_threshold_articles("usr-wp18-nothing", 0.1) == []


def test_the_variables_route_tests_existence_without_loading_the_subset(corpus, monkeypatch):
    """No stored variables and nothing relevant: the route says `empty`, from an EXISTS, and
    never loads the relevant rows."""
    from api import variables as V

    def _never(*a, **k):
        raise AssertionError("the whole relevant subset was loaded to test whether it is empty")
    monkeypatch.setattr(V, "_get_above_threshold_articles", _never)
    with corpus.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET similarity_threshold = 0.999, variables_json = NULL "
                    "WHERE scenario_id = %s", (SID,))
        cur.execute("UPDATE article_scenarios SET screening_status = NULL WHERE scenario_id = %s "
                    "AND screening_status = 'included'", (SID,))
    assert V.get_scenario_variables(SID, lang="en")["status"] == "empty"


# ── A5-22, A7-36, A5-18: the gaps, the report and the brief read each thing once ──
_CONCEPT_TYPES = ("pathogen", "intervention", "outcome", "population")


def _with_concepts(cur) -> None:
    """Concepts on most articles, so the gap matrix has axes to pick and pairs to count."""
    import json
    rng = random.Random(5)
    for i in DOCS:
        if i % 5 == 0:
            continue
        concepts = [{"t": t, "en": f"{t} {rng.randint(1, 4)}", "fr": "x"} for t in rng.sample(_CONCEPT_TYPES, 3)]
        cur.execute("UPDATE literature_document SET concepts_json = %s WHERE id = %s",
                    (json.dumps({"v": 1, "concepts": concepts}), i))


def _kinds(seen: list[str]) -> dict[str, int]:
    """How many times each gap-matrix query was sent."""
    return {"coverage": sum("AS with_concepts" in s for s in seen),
            "types": sum("c->>'t' AS value" in s for s in seen),
            "pairs": sum("AS row_label" in s for s in seen)}


def test_the_default_gaps_view_reads_the_types_once(corpus):
    """The default view computed the matrix twice, the first time with empty axes only to
    learn the types. It reads the coverage, the types and the pairs once, and answers what
    the matrix computed on its own answers."""
    from api.digest import concept_matrix
    with corpus.cursor() as cur:
        _with_concepts(cur)
    with _statements() as seen:
        got = main.get_user_scenario_evidence_gaps(SID, rows=None, cols=None, max_labels=10)
    assert _kinds(seen) == {"coverage": 1, "types": 1, "pairs": 1}, _kinds(seen)
    assert got["row_type"] and got["col_type"] and got["cells"]
    assert got == concept_matrix(SID, got["row_type"], got["col_type"], max_labels=10)
    with _statements() as seen:                                 # both axes named: no type probe
        main.get_user_scenario_evidence_gaps(SID, rows=got["row_type"], cols=got["col_type"], max_labels=10)
    assert _kinds(seen) == {"coverage": 1, "types": 1, "pairs": 1}


def test_without_concepts_the_gaps_say_so_without_a_pair_query(corpus):
    with corpus.cursor() as cur:
        cur.execute("UPDATE literature_document SET concepts_json = NULL WHERE id = ANY(%s)", (list(DOCS),))
    with _statements() as seen:
        got = main.get_user_scenario_evidence_gaps(SID, rows=None, cols=None, max_labels=10)
    assert "aucun concept" in got["note"] and got["cells"] == [] and got["complete"] is True
    assert _kinds(seen) == {"coverage": 1, "types": 1, "pairs": 0}


def _store_llm_brief(cur) -> None:
    import json
    ids = list(DOCS)[1:4]
    cur.execute("UPDATE scenario_settings SET evidence_brief_llm_json = %s, brief_generated_at = NOW(), "
                "evidence_brief_json = NULL WHERE scenario_id = %s",
                (json.dumps({"executive_summary": f"Summary [{ids[0]}] and [{ids[1]}].",
                             "key_findings": [f"A finding [{ids[2]}]."],
                             "claims": [{"text": "c", "article_ids": [ids[0]]}],
                             "_corpus_fingerprint": "stale", "lang": "en"}), SID))


def test_the_report_reads_the_cached_portrait_and_the_matrix_once(corpus, monkeypatch):
    """With a portrait in cache the report does not recompute it, and it reads the gap
    matrix's coverage, types and pairs once each. The document is the one the recomputed
    portrait gives."""
    from api import evidence
    with corpus.cursor() as cur:
        _with_concepts(cur)
        _store_llm_brief(cur)
    cold = main.evidence_report(SID, download=False, gaps_rows=None, gaps_cols=None, lang=None)
    assert cold["figures"] >= 1
    main.get_user_scenario_evidence_brief(SID)                  # the Evidence tab stores the portrait
    assert evidence.cached_evidence_brief(SID) is not None

    def _never(*a, **k):
        raise AssertionError("the report recomputed a portrait that is in cache")
    monkeypatch.setattr(evidence, "_build_evidence_brief", _never)
    with _statements() as seen:
        warm = main.evidence_report(SID, download=False, gaps_rows=None, gaps_cols=None, lang=None)
    assert _kinds(seen) == {"coverage": 1, "types": 1, "pairs": 1}, _kinds(seen)
    assert warm == cold


def test_the_brief_get_loads_the_relevant_subset_once(corpus, monkeypatch):
    """GET .../evidence-brief/llm loaded the relevant rows for its fingerprint, then again to
    resolve the citations: once now, and the same references."""
    from api import evidence, relevance
    with corpus.cursor() as cur:
        _store_llm_brief(cur)
    loads = []
    real = relevance._get_above_threshold_articles

    def _counted(*a, **k):
        loads.append(a)
        return real(*a, **k)
    monkeypatch.setattr(relevance, "_get_above_threshold_articles", _counted)
    monkeypatch.setattr(evidence, "_get_above_threshold_articles", _counted)
    got = main.get_llm_evidence_brief(SID, lang="en")
    assert len(loads) == 1
    assert got["references"] and got["references"] == evidence.with_resolved_references(
        evidence.stored_llm_brief(SID), SID)["references"]


# ── A7-05: the assistant keeps its digests per state of the corpus ───────────
def test_the_assistant_digests_are_kept_until_the_corpus_moves(corpus, monkeypatch):
    """A second question reads one row of settings and the cluster names, and recomputes no
    digest; a move of the corpus, another threshold or the end of the TTL recompute them.
    The block is the one the uncached digests give."""
    from api import assistant, digest, extraction
    from api.digest import _DIGEST_CACHE, digest_to_prompt
    from api.extraction import extraction_to_prompt
    from api.scenario_store import mark_corpus_moved
    _DIGEST_CACHE.clear()
    calls = {"corpus": 0, "extraction": 0}
    real_c, real_e = digest.corpus_digest, extraction.extraction_digest

    def _c(*a, **k):
        calls["corpus"] += 1
        return real_c(*a, **k)

    def _e(*a, **k):
        calls["extraction"] += 1
        return real_e(*a, **k)
    monkeypatch.setattr(digest, "corpus_digest", _c)
    monkeypatch.setattr(extraction, "extraction_digest", _e)

    d1, block1 = assistant._scenario_digest_blocks(SID, 0.45)
    assert calls == {"corpus": 1, "extraction": 1} and d1["complete"] and d1["n_articles"] > 0
    expected = digest_to_prompt(real_c(SID, 0.45))
    extra = extraction_to_prompt(real_e(SID, 0.45))
    assert block1 == (f"{expected}\n\n{extra}" if extra else expected)
    with _statements() as seen:
        d2, block2 = assistant._scenario_digest_blocks(SID, 0.45)
    assert calls == {"corpus": 1, "extraction": 1}, "a second question recomputed a digest"
    assert (d2, block2) == (d1, block1) and len(seen) == 2, seen      # settings row, cluster names
    assistant._scenario_digest_blocks(SID, 0.3)
    assert calls == {"corpus": 2, "extraction": 2}, "another threshold is another digest"
    with main.engine.begin() as c:
        mark_corpus_moved(c, SID)
    assistant._scenario_digest_blocks(SID, 0.45)
    assert calls == {"corpus": 3, "extraction": 3}, "a move of the corpus is a new digest"
    monkeypatch.setattr(digest, "DIGEST_CACHE_TTL_S", 0)
    assistant._scenario_digest_blocks(SID, 0.45)
    assert calls == {"corpus": 4, "extraction": 4}, "past the TTL the digest is recomputed"


def test_the_vector_scan_ranks_passages_without_their_text():
    """One passage per paper is chosen on the passage id and its distance; the text is read
    for the winners only, and the floor applies after the choice (in the scan, the planner
    computed the distance of every passage of the library before the join)."""
    from api.assistant import _nearest_per_paper_sql
    sql = _nearest_per_paper_sql(select="c.content, d.title", join="", where="AND d.id > 0",
                                 included_first=True, screen="d.screening_status")
    best = sql[sql.index("WITH best AS"):sql.index("), top AS")]
    assert "content" not in best and "DISTINCT ON (d.id)" in best and ":max_dist" not in best
    top = sql[sql.index("), top AS"):]
    assert "distance <= :max_dist" in top and "LIMIT :top_k" in top


def _vector_available(cur) -> bool:
    cur.execute("SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector')")
    return bool(cur.fetchone()[0])


def test_the_vector_scan_returns_what_the_wide_scan_returned(db_conn):
    """Against the scan it replaces, on passages with vectors: the same paper, passage and
    distance per row, in the same order, with the floor off; with the floor on, the papers
    whose closest passage is above it. On temporary tables of one transaction, which shadow
    the shared ones (the test database keeps `embedding` as text), all rolled back; needs
    pgvector on the server, and is skipped without it."""
    from api.assistant import _nearest_per_paper_sql
    from api.scenario_store import relevant_gate_sql, screening_status_sql
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        if not _vector_available(cur):
            pytest.skip("pgvector is not installed on this server")
    rng = random.Random(3)
    with main.engine.connect() as c:
        # In this transaction only, rolled back at the end: the shared test database keeps
        # no extension it did not have (other tests read its presence).
        c.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        c.execute(text("CREATE TEMP TABLE literature_document (id BIGINT PRIMARY KEY, title TEXT, abstract TEXT, "
                       "year INT, doi TEXT, authors TEXT, is_duplicate BOOLEAN, project_context TEXT)"))
        c.execute(text("CREATE TEMP TABLE article_scenarios (scenario_id TEXT, document_id BIGINT, "
                       "similarity_score FLOAT8, rerank_score FLOAT8, screening_status TEXT)"))
        c.execute(text("CREATE TEMP TABLE document_chunk (id BIGSERIAL PRIMARY KEY, document_id BIGINT, "
                       "content TEXT, chunk_type TEXT, embedding vector(3))"))
        for i in range(1, 41):
            c.execute(text("INSERT INTO literature_document VALUES (:i, :t, :a, 2020, NULL, NULL, :dup, 'literev')"),
                      {"i": i, "t": f"Paper {i}", "a": "an abstract long enough to be read " * 2, "dup": i % 13 == 0})
            c.execute(text("INSERT INTO article_scenarios VALUES (:sid, :i, :s, NULL, :st)"),
                      {"sid": SID, "i": i, "s": rng.random(),
                       "st": "excluded" if i % 7 == 0 else "included" if i % 9 == 0 else None})
            for k in range(3):
                vec = "[" + ",".join(f"{rng.uniform(-1, 1):.5f}" for _ in range(3)) + "]"
                c.execute(text("INSERT INTO document_chunk (document_id, content, chunk_type, embedding) "
                               "VALUES (:i, :c, 'fulltext_section', CAST(:v AS vector))"),
                          {"i": i, "c": f"passage {k} of {i}", "v": vec})
        screen = screening_status_sql("d", "asn")
        join = " JOIN article_scenarios asn ON asn.document_id = d.id AND asn.scenario_id = :scenario_id "
        where = " AND " + relevant_gate_sql(doc="d", link="asn", thr=":threshold")
        old = f"""
            SELECT * FROM (
                SELECT DISTINCT ON (d.id)
                       c.content, d.title, d.year, d.doi, d.authors, d.id AS doc_id,
                       {screen} AS screening_status,
                       1 - (c.embedding <=> CAST(:emb AS vector)) AS similarity,
                       (c.embedding <=> CAST(:emb AS vector)) AS distance
                FROM document_chunk c
                JOIN literature_document d ON d.id = c.document_id
                {join}
                WHERE c.embedding IS NOT NULL {where}
                ORDER BY d.id, c.embedding <=> CAST(:emb AS vector)
            ) best
            ORDER BY CASE WHEN best.screening_status = 'included' THEN 0 ELSE 1 END, best.distance
            LIMIT :top_k"""
        new = _nearest_per_paper_sql(select="c.content, d.title, d.year, d.doi, d.authors, d.id AS doc_id",
                                     join=join, where=where, included_first=True, screen=screen)
        params = {"emb": "[0.5,0.2,-0.3]", "scenario_id": SID, "threshold": 0.3, "top_k": 12}

        def _key(rows):
            return [(r["doc_id"], r["content"], round(float(r["distance"]), 9)) for r in rows]
        raw = c.execute(text(old), params).mappings().all()
        ref = _key(raw)
        assert len(ref) == 12
        assert _key(c.execute(text(new), {**params, "max_dist": 2.0}).mappings().all()) == ref
        floor = sorted(float(r["distance"]) for r in raw)[len(raw) // 2]
        floored = _key(c.execute(text(new), {**params, "max_dist": floor}).mappings().all())
        assert floored and all(d <= floor + 1e-9 for _, _, d in floored)
        assert set(floored) >= {k for k, r in zip(ref, raw) if float(r["distance"]) <= floor}
        c.rollback()


# ── A7-05, A7-17: the clusters reach the prompt by name, and say when they are old ──
def _store_clustering(cur, built_hours_ago: int, moved_hours_ago: int | None) -> None:
    import json
    clusters = [{"cluster_id": k, "cluster_name": f"Theme {k}", "n_docs": 3, "summary": f"About {k}.",
                 "top_words": ["a"], "points": [{"id": i, "x": 0.1, "y": 0.2} for i in list(DOCS)[k::4]]}
                for k in range(4)]
    cur.execute("UPDATE scenario_settings SET clustering_json = %s, "
                "clustering_generated_at = NOW() - make_interval(hours => %s), "
                "corpus_moved_at = CASE WHEN %s::int IS NULL THEN NULL ELSE NOW() - make_interval(hours => %s) END "
                "WHERE scenario_id = %s",
                (json.dumps({"clusters": clusters, "n_docs": 50, "n_docs_total": 50}),
                 built_hours_ago, moved_hours_ago, moved_hours_ago or 0, SID))


def _old_clusters_block(scenario_id: str) -> str:
    """`clusters_to_prompt` before WP-18: the whole cache, points included, read in Python."""
    from api.clustering import _load_viz_cache
    clusters = (_load_viz_cache(scenario_id, "clustering") or {}).get("clusters") or []
    if not clusters:
        return ""
    lines = [f"- {c.get('cluster_name')} ({c.get('n_docs')} articles) : "
             f"{' '.join(str(c.get('summary') or '').split())[:240]}" for c in clusters]
    return ("GROUPES THEMATIQUES (clustering de la projection, calcule sur le sous-ensemble "
            f"pertinent ; {len(clusters)} groupes). Un groupe nomme \"Unclassified\" ou "
            "\"Background noise\" rassemble les articles que l'algorithme n'a pas groupes, ce "
            "n'est pas un theme. Les groupes sont numerotes par l'algorithme et affiches par "
            "taille : citer le NOM, jamais une position dans une liste.\n" + "\n".join(lines))[:2000]


def test_the_cluster_block_reads_names_and_summaries_only(corpus):
    from api.clustering import clusters_to_prompt
    with corpus.cursor() as cur:
        _store_clustering(cur, built_hours_ago=1, moved_hours_ago=5)
    with _statements() as seen:
        block = clusters_to_prompt(SID)
    assert block == _old_clusters_block(SID) and "Theme 3 (3 articles) : About 3." in block
    assert len(seen) == 1 and "jsonb_build_object" in seen[0] and "points" not in seen[0]


def test_a_stale_clustering_is_labelled_in_the_prompt_and_the_export(corpus):
    """A clustering built before the last move of the corpus is refused for narrowing; the
    assistant and the export still serve it, and now say it describes the corpus of before."""
    import json
    from api.clustering import clusters_to_prompt
    with corpus.cursor() as cur:
        _store_clustering(cur, built_hours_ago=5, moved_hours_ago=1)
    block = clusters_to_prompt(SID)
    assert "ATTENTION" in block and "corpus d'avant" in block and "Theme 0" in block
    # The export is a stream since WP-19: read through the application, to its end.
    from fastapi.testclient import TestClient
    client = TestClient(main.app)
    url = f"/user-scenarios/{SID}/clusters/0/export?format=json&include_abstract=false"
    text_ = client.get(url).text
    assert "ATTENTION" in text_ and "corpus d'avant" in text_
    meta = json.loads(text_).get("meta") or {}
    assert meta.get("clustering_stale") is True
    with corpus.cursor() as cur:
        _store_clustering(cur, built_hours_ago=1, moved_hours_ago=5)
    assert "ATTENTION" not in clusters_to_prompt(SID)
    fresh = client.get(url).text
    assert "ATTENTION" not in fresh and json.loads(fresh)["meta"]["clustering_stale"] is False


# ── A5-19: the knowledge graph picks one passage per paper, then reads its vector ──
def _old_kg_rows(scenario_id: str) -> list:
    """The node query before WP-18: every passage of every relevant paper joined, and every
    vector cast to text before DISTINCT ON picked one per paper."""
    from api.scenario_store import (_get_scenario_threshold, relevance_order_sql, relevant_gate_tail_sql,
                                    screening_status_sql)
    sql = f"""
    SELECT * FROM (
        SELECT DISTINCT ON (d.id)
            d.id, d.title, d.year, d.journal, d.study_design, d.quality_score,
            d.citation_count,
            c.embedding::text AS emb_str,
            {screening_status_sql('d', 'ars')} AS screening_status,
            ars.rerank_score, ars.similarity_score,
            COALESCE((d.pico_json->>'study_design'), d.study_design, 'unknown') AS design
        FROM literature_document d
        JOIN article_scenarios ars ON ars.document_id = d.id JOIN document_chunk c ON c.document_id = d.id
        WHERE ars.scenario_id = :sid AND {relevant_gate_tail_sql('d', 'ars', ':thr')}
          AND d.is_duplicate IS NOT TRUE
          AND c.embedding IS NOT NULL
          AND d.abstract IS NOT NULL
        ORDER BY d.id, (c.chunk_type = 'title_abstract') DESC, c.id
    ) sub
    ORDER BY {relevance_order_sql('sub', 'sub')}
    LIMIT :max_nodes
    """
    with main.engine.connect() as conn:
        return [(r["id"], r["emb_str"]) for r in conn.execute(text(sql), {
            "sid": scenario_id, "thr": _get_scenario_threshold(scenario_id), "max_nodes": 12}).mappings()]


def test_the_knowledge_graph_reads_one_vector_per_node_and_the_same_nodes(corpus):
    """The same papers, in the same order, each with the same passage's vector: its summary
    first, another passage when the summary has no vector, a passage of no type before both
    (NULL sorts first, as it did). Only the winners' vectors are cast."""
    from api.knowledge_graph import _kg_node_sql
    from api.scenario_store import _get_scenario_threshold
    with corpus.cursor() as cur:
        cur.execute("ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding TEXT")
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(DOCS),))
        rng = random.Random(9)
        for i in DOCS:
            kinds = [("title_abstract", i % 6 != 1), ("fulltext_section", True), ("fulltext_section", True)]
            if i % 10 == 3:
                kinds.append((None, True))
            for k, (kind, has_vec) in enumerate(kinds):
                vec = "[" + ",".join(f"{rng.uniform(-1, 1):.6g}" for _ in range(4)) + "]" if has_vec else None
                cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type, embedding) "
                            "VALUES (%s, %s, %s, %s, %s)", (i, k, f"passage {k}", kind, vec))
    ref = _old_kg_rows(SID)
    assert len(ref) == 12
    sql = _kg_node_sql().format(join="JOIN article_scenarios ars ON ars.document_id = d.id",
                                where="ars.scenario_id = :sid AND " + __import__(
                                    "api.scenario_store", fromlist=["x"]).relevant_gate_tail_sql('d', 'ars', ':thr'))
    with main.engine.connect() as conn:
        got = [(r["id"], r["emb_str"]) for r in conn.execute(text(sql), {
            "sid": SID, "thr": _get_scenario_threshold(SID), "max_nodes": 12}).mappings()]
    assert got == ref
    assert sql.count("embedding::text") == 1 and "LIMIT 1" in sql
    with _statements() as seen:
        kg = main._compute_user_kg(SID, max_nodes=12, min_similarity=0.1)
    assert kg["n_nodes"] == 12 and len(seen) == 3


def test_the_vector_literal_is_read_into_the_same_float32():
    """numpy parses the pgvector literal into the float32 the regex and float() gave."""
    import re

    import numpy as np
    rng = np.random.default_rng(1)
    vals = rng.standard_normal(20000).astype(np.float32) * np.float32(0.05)
    lit = "[" + ",".join(repr(float(v)) if i % 2 else str(v) for i, v in enumerate(vals)) + "]"
    old = np.array([float(x) for x in re.findall(r"[-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?", lit)],
                   dtype=np.float32)
    new = np.fromstring(lit.strip().strip("[]"), sep=",", dtype=np.float32)
    assert new.shape == old.shape and np.array_equal(new, old) and np.array_equal(new, vals)


# ── A5-17: the concept to-do in SQL, the reset in one UPDATE ─────────────────
def _concept_cases(cur) -> None:
    """Every case `_concepts_annotatable` distinguishes: concepts present, empty or JSON
    null; attempts below and at the ceiling; a PICO, a long abstract, a short one."""
    import json
    from api.knowledge_graph import CONCEPTS_MAX_ATTEMPTS
    for i in DOCS:
        k = i - DOCS[0]
        concepts = (None if k % 4 == 0 else json.dumps({"v": 1, "concepts": [{"t": "outcome", "en": "x"}]})
                    if k % 4 == 1 else "{}" if k % 4 == 2 else "null")
        pico = json.dumps({"P": "adults"}) if k % 3 == 0 else None
        cur.execute("UPDATE literature_document SET concepts_json = %s::jsonb, pico_json = %s::jsonb, "
                    "concepts_attempts = %s, abstract = CASE WHEN %s THEN 'short abstract' ELSE abstract END "
                    "WHERE id = %s",
                    (concepts, pico, CONCEPTS_MAX_ATTEMPTS if k % 5 == 0 else k % 2, k % 7 == 0, i))


def test_the_concept_to_do_is_the_rows_the_python_predicate_kept(corpus):
    from api import knowledge_graph as K
    with corpus.cursor() as cur:
        _concept_cases(cur)
    rows, _ = K._concept_rows(SID)
    ref = [r for r in rows if K._concepts_annotatable(r)]
    assert ref and len(ref) < len(rows)
    with _statements() as seen:
        todo = K._concepts_todo(SID)
    assert [r["id"] for r in todo] == [r["id"] for r in ref] and todo == ref
    assert len(seen) == 2                                          # the threshold, the to-do
    assert [r["id"] for r in K._concepts_todo(SID, 2)] == [r["id"] for r in ref][:2]


def test_the_given_up_concepts_are_reset_in_one_update(corpus):
    from api import knowledge_graph as K
    with corpus.cursor() as cur:
        _concept_cases(cur)
    rows, _ = K._concept_rows(SID)
    expected = sorted(int(r["id"]) for r in rows if not r.get("concepts_json")
                      and int(r.get("concepts_attempts") or 0) >= K.CONCEPTS_MAX_ATTEMPTS)
    assert expected
    with _statements() as seen:
        assert K.reset_concepts_given_up(SID) == len(expected)
    assert sum(s.lstrip().startswith("UPDATE") for s in seen) == 1 and len(seen) == 2
    with corpus.cursor() as cur:
        cur.execute("SELECT id FROM literature_document WHERE id = ANY(%s) AND concepts_attempts = 0 "
                    "AND id = ANY(%s)", (list(DOCS), expected))
        assert sorted(r[0] for r in cur.fetchall()) == expected
    assert K.reset_concepts_given_up(SID) == 0


# ── A5-20: a document's review overlay reads its own decisions only ──────────
def test_the_overlay_reads_one_document_without_walking_the_others():
    from api.extraction_review import Reviews, observation_keys, overlay
    obs = [{"label": "male", "n_cases": 3, "pop_risk": 10}, {"label": "female", "n_cases": 2, "pop_risk": 9}]
    keys = observation_keys(obs)
    plain: dict = {}
    for doc in range(1, 400):
        plain[(doc, keys[0])] = [{"reviewer": "R-A", "status": "accepted", "edits": None, "note": None}]
        plain[(doc, "gone")] = [{"reviewer": "R-B", "status": "rejected", "edits": None, "note": "old"}]
    indexed = Reviews(plain)

    class _NoWalk(Reviews):
        def __iter__(self):
            raise AssertionError("the overlay walked every review")
        items = keys = __iter__
    guarded = _NoWalk(plain)
    for doc in (1, 250, 999):
        ref = overlay(doc, obs, plain)
        assert overlay(doc, obs, indexed) == ref == overlay(doc, obs, guarded)
    assert overlay(250, obs, indexed)[1] == [{"obs_key": "gone", "reviewer": "R-B", "status": "rejected",
                                              "edits": None, "note": "old"}]


# ── A5-21: a batch of quality scores is written in one transaction ───────────
def test_the_quality_recompute_writes_its_batch_in_one_statement(corpus):
    """One executemany in one transaction, not one transaction per row (up to 50,000)."""
    from sqlalchemy import event
    batches = []

    def _on(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().startswith("UPDATE literature_document"):
            batches.append((executemany, len(parameters) if executemany else 1))
    event.listen(main.engine, "before_cursor_execute", _on)
    try:
        out = main.recompute_quality_scores(limit=5000, only_missing=False, scenario_id=SID)
    finally:
        event.remove(main.engine, "before_cursor_execute", _on)
    assert out["updated"] > 1
    assert batches == [(True, out["updated"])], batches


# ── A3-23: the queue counts what is left from its own rows ───────────────────
def test_the_queue_takes_its_counts_from_the_rows_query(corpus):
    """The page and the three counts in one statement: the counts are those the second
    statement computed, and the page is unchanged."""
    from api.double_blind import get_user_scenario_double_blind_queue
    with corpus.cursor() as cur:
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS learned_score DOUBLE PRECISION")
        for t in ("scenario_reviewer", "double_blind_audit", "double_blind_suggested"):
            cur.execute(f"DELETE FROM {t} WHERE scenario_id = %s", (SID,))
        cur.execute("INSERT INTO scenario_reviewer (scenario_id, reviewer_code, reviewer_index) "
                    "VALUES (%s, 'R-WP18', 1)", (SID,))
        cur.execute("UPDATE article_scenarios SET learned_score = (document_id %% 10) / 10.0 "
                    "WHERE scenario_id = %s", (SID,))
    try:
        with _statements() as seen:
            out = get_user_scenario_double_blind_queue(SID, reviewer_code="R-WP18", limit=5)
        assert sum("WITH audit AS" in s for s in seen) == 1, "the pending lot is computed once"
        with main.engine.connect() as conn:
            ref = conn.execute(text(f"""
                SELECT COUNT(*) FILTER (WHERE NOT au AND NOT sg) AS relevant,
                       COUNT(*) FILTER (WHERE au) AS audit, COUNT(*) FILTER (WHERE sg) AS suggested
                FROM (SELECT (document_id IN (SELECT document_id FROM double_blind_audit WHERE scenario_id = :sid)) AS au,
                             FALSE AS sg
                      FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
                      WHERE ars.scenario_id = :sid AND ars.reviewer_1_status IS NULL
                        AND {__import__('api.scenario_store', fromlist=['x']).relevant_gate_sql('d', 'ars', ':thr')}) q
            """), {"sid": SID, "thr": 0.45}).mappings().first()
        assert out["remaining_relevant"] == ref["relevant"] > 5
        assert out["returned"] == 5 and all("n_relevant_left" not in a for a in out["articles"])
        assert out["remaining"] == out["remaining_relevant"] + out["remaining_audit"] + out["remaining_suggested"]
    finally:
        with corpus.cursor() as cur:
            for t in ("scenario_reviewer", "double_blind_audit", "double_blind_suggested"):
                cur.execute(f"DELETE FROM {t} WHERE scenario_id = %s", (SID,))


# ── A7-35: the pooled estimates group their rows once ────────────────────────
def test_the_pooled_estimates_group_the_rows_once(monkeypatch):
    from api import pooling as P

    def _row(aid, x, n, label, disease="HPAI"):
        return {"article_id": aid, "title": f"Paper {aid}", "year": 2020, "first_author": f"A{aid}", "x": x, "n": n,
                "review_status": "accepted", "obs": {"sheet": "human_susc", "group_key": "sex_gender",
                                                     "covariate_key": label, "disease": disease,
                                                     "label_path": f"sex_gender > {label}", "matched": True}}
    rows = [_row(a, 2 + a % 3, 20 + a, lab) for a in range(1, 9) for lab in ("male", "female")]
    rows += [_row(3, 5, 30, "male")]                                  # a duplicate row
    index = type("I", (), {"nodes": [{"sheet": "human_susc", "l1": "sex_gender", "l2": "male"},
                                     {"sheet": "human_susc", "l1": "sex_gender", "l2": "female"}]})()
    monkeypatch.setattr(P, "collect_rows", lambda *a, **k: ([dict(r) for r in rows], {"rejected": 0}, index))
    calls = []
    real = P.build_groups

    def _counted(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(P, "build_groups", _counted)
    out = P.pooled_estimates("usr-x")
    assert len(calls) == 1, "the rows were grouped more than once"
    monkeypatch.setattr(P, "build_groups", real)
    order = {("human_susc", "sex_gender", "male"): 0, ("human_susc", "sex_gender", "female"): 1}
    assert [{k: v for k, v in g.items() if not k.endswith("_display")} for g in out["pooled"]] == P.pooled_groups(rows)
    assert [{k: v for k, v in c.items() if not k.endswith("_display")} for c in out["comparisons"]] == \
        P.pooled_comparisons(rows, order)


# ── A2-14, A2-15: the full-text search trusts its worker and remembers stop words ──
def test_readiness_trusts_the_worker_and_stop_words_are_asked_once(monkeypatch):
    import time

    import lexical_search as lex

    class _Boom:
        def connect(self):
            raise AssertionError("the request path went to the database")
    monkeypatch.setattr(lex, "_engine", _Boom())
    monkeypatch.setattr(lex, "_worker_started", True)
    monkeypatch.setattr(lex, "_STATE", {**lex._STATE, "ready": True, "missing_checked_at": time.time() - 240,
                                        "checked_at": time.time() - 20})
    assert lex.is_ready() is True                   # four minutes after the worker's count: its flag
    monkeypatch.setattr(lex, "_STATE", {**lex._STATE, "checked_at": time.time() - lex._WORKER_TRUST_S - 1})
    assert lex.is_ready() is False                  # a silent worker: the request measures (and fails safe)

    sent = []

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, stmt, params):
            # The database's answer for the terms it is sent: "the" is a stop word.
            sent.append(str(stmt))
            empty = [i for i, v in enumerate(params.values()) if v == "the"]
            return type("R", (), {"scalars": lambda s: type("S", (), {"all": lambda s2: empty})()})()

    monkeypatch.setattr(lex, "_engine", type("E", (), {"connect": lambda s: _Conn()})())
    lex._STOPWORD_MEMO.clear()
    assert lex.stopword_terms(["the", "ambulance"]) == ["the"] and len(sent) == 1
    assert lex.stopword_terms(["ambulance", "the", "the"]) == ["the", "the"] and len(sent) == 1
    assert lex.stopword_terms(["the", "influenza"]) == ["the"] and len(sent) == 2   # one new term asked
    lex._STOPWORD_MEMO.clear()
