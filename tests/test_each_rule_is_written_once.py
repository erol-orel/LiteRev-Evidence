"""A rule the backend reads in several places is written once (WP-30, backend half).

Each section pins one helper twice:

- against the copies it replaced, frozen below as they read before the change, on the
  same inputs: the generated SQL, or what PostgreSQL makes of it, is the same. Where two
  copies disagreed, the helper keeps the rule of the copy the live route used, and the
  test names the inputs on which the other copy answered otherwise;
- by a scan of the source: the rule's text appears in its home and nowhere else, so a
  copy cannot come back unnoticed.

Audit findings: A1-17 (the duplicate predicate), A4-15 (the pending embedding), A7-16
(the abstract), A3-29 (the scorable text), A1-16 (the step list), A2-22 (the source
counters), A2-24 (the boolean corpus), A6-19 (the training launcher, the run INSERT),
A3-30 (the two score threads).
"""
import ast
import functools
import inspect
import pathlib
import re

import pytest

pytest.importorskip("fastapi")

from conftest import patch_app, vector_literal

import api.scenario_store as SS

API = pathlib.Path(__file__).resolve().parent.parent / "api"


@functools.lru_cache(maxsize=None)
def _source(module: str) -> str:
    return (API / f"{module}.py").read_text(encoding="utf-8")


def _code_lines(module: str) -> list[tuple[int, str]]:
    """The lines of `module` with their comments taken off (a docstring may still name a
    rule: the scans below look for SQL shapes no prose writes)."""
    out = []
    for i, line in enumerate(_source(module).splitlines(), 1):
        out.append((i, line.split("#", 1)[0] if not line.lstrip().startswith(("'", '"')) else line))
    return out


@functools.lru_cache(maxsize=None)
def _function_span(module: str, name: str) -> range:
    """The line numbers of top-level function `name` in `module`."""
    tree = ast.parse(_source(module))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return range(node.lineno, node.end_lineno + 1)
    raise AssertionError(f"{module}.{name} not found")


def _api_modules() -> list[str]:
    return sorted(p.stem for p in API.glob("*.py"))


# ── A1-17: not a duplicate ───────────────────────────────────────────────────

#: The pipeline's six copies, all on alias `d`, as they read before WP-30.
OLD_NOT_DUPLICATE = "(d.is_duplicate IS NULL OR d.is_duplicate = FALSE)"


def test_not_duplicate_is_the_gate_s_text():
    assert SS.not_duplicate_sql("d") == "d.is_duplicate IS NOT TRUE"
    assert SS.not_duplicate_sql("ld") == "ld.is_duplicate IS NOT TRUE"
    # The gate and the chunker's rule are the same strings as before the helper existed.
    assert SS.relevant_gate_sql("d", "ars", ":thr").startswith("d.is_duplicate IS NOT TRUE AND ")
    assert SS.title_abstract_cuttable_sql("ld") == (
        "(ld.project_context = 'literev' AND ld.is_duplicate IS NOT TRUE"
        " AND length(btrim(coalesce(ld.title, '') || ' ' || coalesce(ld.abstract, ''))) >= 30)")


def test_not_duplicate_answers_as_the_old_two_clause_form(db_conn):
    with db_conn.cursor() as cur:
        cur.execute(f"""
            SELECT d.is_duplicate, {OLD_NOT_DUPLICATE}, {SS.not_duplicate_sql('d')}
            FROM (VALUES (NULL::boolean), (TRUE), (FALSE)) AS d(is_duplicate)
        """)
        rows = cur.fetchall()
    assert len(rows) == 3
    for value, old, new in rows:
        assert old is new, (value, old, new)
        assert new is (value is not True)


_DUPLICATE_PREDICATE = re.compile(
    r"is_duplicate\s+(IS\s+NOT\s+TRUE|IS\s+NULL|IS\s+DISTINCT\s+FROM|=\s*(FALSE|TRUE))", re.I)


@pytest.mark.parametrize("module", ["pipeline", "scenario_store"])
def test_the_pipeline_and_the_store_write_no_duplicate_predicate_of_their_own(module):
    home = _function_span("scenario_store", "not_duplicate_sql") if module == "scenario_store" else range(0)
    found = [(i, line.strip()) for i, line in _code_lines(module)
             if _DUPLICATE_PREDICATE.search(line) and i not in home
             and "_GATE_FIRST_CLAUSE =" not in line]
    assert not found, f"api/{module}.py writes the duplicate predicate itself: {found}"


# ── A3-29: the text a score needs ────────────────────────────────────────────

def test_the_scorable_text_is_one_expression():
    import api.relevance as R

    old = "length(btrim(coalesce(ld.title, '') || ' ' || coalesce(ld.abstract, ''))) >= 30"
    assert R._scorable_text_sql("ld") == old == SS.scorable_text_sql("ld")
    assert R.semantic_scorable_sql("ld") == old
    for module in _api_modules():
        if module == "scenario_store":
            continue
        assert "coalesce({doc}.abstract, ''))) >= 30" not in _source(module), module


# ── A4-15: a chunk that waits for its embedding ──────────────────────────────

#: `pipeline._EMB_TODO_SQL`, read by the worker, the pipeline's step and the status route.
OLD_EMB_TODO = ("c.embedding IS NULL AND c.chunk_type IN ('title_abstract', 'fulltext_section')"
                " AND LENGTH(c.content) > 20 AND COALESCE(c.embedding_attempts, 0) < 3")
#: `/admin/embed-pending` (api/corpus.py), its own copy.
OLD_ADMIN_ELIGIBLE = (
    "c.embedding IS NULL "
    "AND c.chunk_type IN ('title_abstract','fulltext_section') "
    "AND LENGTH(c.content) > 20 "
    "AND COALESCE(c.embedding_attempts, 0) < 3"
)
#: The library statistics (`corpus.CHUNKS_BY_TYPE_SQL`), unaliased, as it read.
OLD_CHUNKS_BY_TYPE_SQL = """
    SELECT chunk_type, COUNT(*) AS n,
           COUNT(*) FILTER (WHERE embedding IS NOT NULL) AS embedded,
           COUNT(*) FILTER (WHERE embedding IS NULL
                              AND chunk_type IN ('title_abstract', 'fulltext_section')
                              AND LENGTH(content) > 20
                              AND COALESCE(embedding_attempts, 0) < 3) AS pending
    FROM document_chunk
    GROUP BY chunk_type
"""


def _squash(sql: str) -> str:
    return re.sub(r"\s+", " ", sql.replace("','", "', '")).strip()


def test_the_pending_embedding_is_the_text_of_each_old_copy():
    assert SS.pending_embedding_sql("c") == OLD_EMB_TODO
    assert _squash(SS.pending_embedding_sql("c")) == _squash(OLD_ADMIN_ELIGIBLE)


def test_the_library_statistics_count_the_same_pending_chunks(db_conn):
    import api.corpus as C

    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO literature_document (id, title, source, project_context) "
                    "VALUES (930001, 'Pending chunks', 'test', 'literev')")
        rows = []
        i = 0
        for ctype in ("title_abstract", "fulltext_section", "full_text", "other"):
            for content in ("x" * 20, "x" * 21, ""):
                for attempts in (None, 2, 3):
                    for embedded in (False, True):
                        rows.append((930001, i, content, ctype, attempts,
                                     vector_literal(0.1) if embedded else None))
                        i += 1
        cur.executemany("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type, "
                        "embedding_attempts, embedding) VALUES (%s, %s, %s, %s, %s, %s)", rows)
        cur.execute(OLD_CHUNKS_BY_TYPE_SQL)
        old = sorted(cur.fetchall())
        cur.execute(C.CHUNKS_BY_TYPE_SQL)
        new = sorted(cur.fetchall())
    assert old == new
    assert sum(r[3] for r in new) == 4, new        # 21 characters, 0 or 2 refusals, two types


@pytest.mark.parametrize("fragment", ["embedding_attempts, 0) < 3", "content) > 20"])
def test_the_pending_embedding_rule_lives_in_the_store_only(fragment):
    found = [m for m in _api_modules() if m != "scenario_store" and fragment in _source(m)]
    assert not found, f"{fragment!r} is written again in {found}"


# ── A7-16: an abstract ───────────────────────────────────────────────────────

#: The copies of the rule that disagreed with `has_abstract_sql` (the relevance gate's):
#: the cross-encoder's sweep and coverage (`relevance.rerank_scorable_sql`), the audit pool
#: and the suggestions of the double blind (`double_blind.py`), all `> 30` untrimmed.
OLD_RERANK_SCORABLE = "d.abstract IS NOT NULL AND length(d.abstract) > 30"
#: Inputs on which the old copies answered otherwise, and nothing else: 30 characters
#: exactly (relevant by its score, never reranked; a tab is not trimmed), and fewer than 30
#: padded with spaces past 30 (reranked, never relevant).
ABSTRACT_DISAGREEMENTS = {"a" * 30, "\t" + "a" * 29, "  " + "a" * 28 + " ", "a" * 29 + "  "}
ABSTRACT_INPUTS = sorted(ABSTRACT_DISAGREEMENTS | {
    "", " ", "a" * 29, "a" * 31, "a" * 31 + "   ", "\t" + "a" * 30, "a" * 300,
    "[No abstract available]",
}) + [None]


def test_has_abstract_differs_from_the_old_copies_only_where_named(db_conn):
    with db_conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE _abs (abstract text)")
        cur.executemany("INSERT INTO _abs VALUES (%s)", [(a,) for a in ABSTRACT_INPUTS])
        cur.execute(f"SELECT d.abstract, COALESCE({OLD_RERANK_SCORABLE}, FALSE),"
                    f" COALESCE({SS.has_abstract_sql('d')}, FALSE) FROM _abs d")
        rows = cur.fetchall()
        cur.execute("DROP TABLE _abs")
    assert len(rows) == len(ABSTRACT_INPUTS)
    differ = {a for a, old, new in rows if old is not new}
    assert differ == ABSTRACT_DISAGREEMENTS
    # And the Python reading agrees with PostgreSQL on every input, tabs included.
    for a, _old, new in rows:
        assert SS.has_abstract(a) is new, repr(a)


def test_the_old_python_copies_disagree_where_the_sql_ones_did():
    """The probe and the abstract backfill tested `len(abstract) > 30` in Python."""
    for a in ABSTRACT_INPUTS:
        old = bool(a) and len(a) > 30
        assert (old is not SS.has_abstract(a)) == (a in ABSTRACT_DISAGREEMENTS), repr(a)


@pytest.mark.parametrize("module", ["relevance", "double_blind", "additions"])
def test_the_score_helpers_the_double_blind_and_the_backfill_read_the_one_rule(module):
    src = _source(module)
    assert not re.search(r"length\(\w*\.?abstract\) > 30", src), module
    assert not re.search(r"len\((r\[\"abstract\"\]|abstract)\) > 30", src), module
    assert "length(trim(abstract)) <= 30" not in src, module


# ── A1-16: the steps of the pipeline ─────────────────────────────────────────

#: The pipeline's own list, as `_run_user_scenario_full_pipeline` held it.
OLD_PIPELINE_STEPS = ["ingest", "embed", "semantic_scoring", "cross_encoder", "fulltext",
                      "pico", "metadata", "extraction", "clustering", "knowledge_graph",
                      "evidence", "variables", "actions"]
#: The launcher's and the startup relaunch's list: the pipeline replaced it a moment later.
OLD_SEEDED_STEPS = ["ingest", "fulltext", "embed", "rerank", "pico", "metadata",
                    "extraction", "clustering", "knowledge_graph", "evidence", "variables",
                    "actions"]


def test_the_step_order_is_the_pipeline_s():
    assert list(SS.STEP_ORDER) == OLD_PIPELINE_STEPS
    assert SS.pending_steps() == {k: {"status": "pending"} for k in OLD_PIPELINE_STEPS}
    # The disagreement: the seeded map named a `rerank` step the pipeline does not have,
    # and lacked its two scoring steps. The status a client polls carries STEP_ORDER from
    # the pipeline's first instant on, so that is the list every seed writes now.
    assert set(OLD_SEEDED_STEPS) - set(SS.STEP_ORDER) == {"rerank"}
    assert set(SS.STEP_ORDER) - set(OLD_SEEDED_STEPS) == {"semantic_scoring", "cross_encoder"}


def test_the_step_list_is_written_in_the_store_only():
    needle = re.compile(r"""["']knowledge_graph["'],\s*["']evidence["']""")
    found = [m for m in _api_modules() if m != "scenario_store" and needle.search(_source(m))]
    assert not found, f"a step list is written again in {found}"
    for module, name in (("scenarios", "_launch_full_pipeline"),
                         ("schema_boot", "_relaunch_orphans"),
                         ("pipeline", "_run_user_scenario_full_pipeline")):
        span = _function_span(module, name)
        src = "\n".join(line for i, line in _code_lines(module) if i in span)
        assert "pending_steps()" in src, f"{module}.{name} does not seed the steps from STEP_ORDER"


def test_the_launch_route_answers_the_step_order(monkeypatch, client, write_headers, engine):
    import api.scenarios as S

    from sqlalchemy import text
    sid = "usr-wp30-steps"
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO user_scenarios (id, name, query) VALUES (:id, 'Steps', 'q')"),
                     {"id": sid})
    monkeypatch.setattr(S, "_launch_full_pipeline", lambda *a, **k: "started")
    r = client.post(f"/user-scenarios/{sid}/pipeline", headers=write_headers)
    assert r.status_code == 200, r.text
    assert r.json()["steps"] == OLD_PIPELINE_STEPS


# ── A2-22: the source counters ───────────────────────────────────────────────

#: The counters the populate job and the launcher of a search each wrote by hand.
OLD_SOURCE_COUNTERS = {
    "db_cache": 0, "pubmed": 0, "openalex": 0, "crossref": 0,
    "europepmc": 0, "preprint": 0, "semantic_scholar": 0, "doaj": 0,
    "clinicaltrials": 0, "core": 0, "arxiv": 0, "openaire": 0,
}


def test_the_source_counters_are_built_from_the_federation():
    import api.search as S

    assert S.source_counters() == OLD_SOURCE_COUNTERS
    assert S.source_counters() is not S.source_counters()         # a fresh dict each time
    for module in _api_modules():
        if module == "search":
            continue
        assert '"db_cache": 0' not in _source(module), module


# ── A2-24: the boolean corpus ────────────────────────────────────────────────

def test_the_boolean_corpus_is_read_through_its_helper(monkeypatch):
    import api.search as S

    calls = []

    def _local(q, mode, filters, limit=None):
        calls.append((q, mode, dict(filters), limit))
        return S._MatchIds([1, 2])

    patch_app(monkeypatch, "_search_local_doc_ids", _local)
    assert list(S._boolean_corpus_ids("a AND b", {"year_min": 2000})) == [1, 2]
    assert calls == [("a AND b", "boolean", {"year_min": 2000}, S.LOCAL_MATCH_LIMIT)]
    lines = [(i, line) for i, line in _code_lines("search") if "_search_local_doc_ids(" in line
             and "def _search_local_doc_ids" not in line]
    home = _function_span("search", "_boolean_corpus_ids")
    assert [i for i, _ in lines if i not in home] == [], lines


# ── A6-19: the training launcher and the run INSERT ──────────────────────────

def test_one_launcher_starts_a_training(monkeypatch):
    import api.model_training as MT

    started = []
    monkeypatch.setattr(MT, "_run_model_training",
                        lambda sid, n, compare=False: started.append((sid, n, compare)))
    monkeypatch.setattr(MT, "_MODEL_TRAIN_JOBS", {})
    thread = MT.start_training("usr-wp30-train", 25)
    assert thread is not None
    thread.join(5)
    assert started == [("usr-wp30-train", 25, False)]
    # Claimed: a second launch does nothing until the first ends.
    assert MT.start_training("usr-wp30-train", 25) is None
    MT._MODEL_TRAIN_JOBS.clear()
    MT.start_training("usr-wp30-train", 15, compare=True).join(5)
    assert started[-1] == ("usr-wp30-train", 15, True)
    for module in _api_modules():
        if module == "model_training":
            continue
        assert "target=_run_model_training" not in _source(module), module
    assert _source("model_training").count("target=_run_model_training") == 1


#: The two INSERTs of a finished run: the training's, when its `running` row could not be
#: opened, and the demo seed's. They differed in their status only ('done', 'ready').
OLD_RUN_INSERT = """
                INSERT INTO scenario_model_run
                    (scenario_id, dataset_id, status, family, task_type, metric,
                     metrics_json, best_params_json, feature_importance_json, summary_json,
                     artifact_path, is_active)
                VALUES (:sid, :did, '{status}', :fam, :tt, :met,
                     CAST(:mj AS jsonb), CAST(:bp AS jsonb), CAST(:fi AS jsonb), CAST(:sj AS jsonb),
                     :ap, TRUE)
"""


@pytest.mark.parametrize("status", ["done", "ready"])
def test_one_run_insert_with_its_status_bound(status):
    import api.model_training as MT

    new = MT._RUN_INSERT_SQL.replace(":status", f"'{status}'")
    assert _squash(new) == _squash(OLD_RUN_INSERT.format(status=status) + " RETURNING id")
    assert _source("model_training").count("INSERT INTO scenario_model_run\n") <= 1


def test_the_active_dataset_is_looked_up_once():
    needle = "SELECT id FROM scenario_model_dataset WHERE scenario_id = :sid AND is_active = TRUE LIMIT 1"
    found = {m: _source(m).count(needle) for m in _api_modules() if needle in _source(m)}
    assert found == {"model_training": 1}, found


# ── A3-30: the two score threads ─────────────────────────────────────────────

def test_the_two_score_threads_share_their_cosine_phase():
    import api.relevance as R

    for fn in (R.trigger_rerank, R._maybe_autorerank):
        src = inspect.getsource(fn)
        assert "_score_scenario(" in src, fn.__name__
        assert "_run_semantic_rerank_inline(" not in src, fn.__name__
        assert "_backfill_title_abstract_chunks(" not in src, fn.__name__
        assert "_scenario_and_query(scenario_id)" in src, fn.__name__


# ── A5-34: the condensed reading's row count ─────────────────────────────────

#: The limitation as the report wrote it, the count typed in.
OLD_LIM_CONDENSED = {
    "en": "3 articles held more data than one answer of the model can carry and were read in a "
          "condensed form (at most 50 rows each, rows with counts first): some of their rows are missing.",
    "fr": "3 articles contenaient plus de données qu'une réponse du modèle ne peut en porter et ont "
          "été lus sous forme condensée (au plus 50 lignes chacun, les lignes avec effectifs d'abord) : "
          "une partie de leurs lignes manque.",
}


def test_the_report_formats_the_condensed_count_from_its_constant():
    import api.extraction as E
    import api.extraction_report as ER

    for lang, old in OLD_LIM_CONDENSED.items():
        template = ER._S[lang]["lim_condensed"]
        assert "50" not in template and "{max_rows}" in template, lang
        assert template.format(n=3, max_rows=E._CONDENSED_MAX_OBSERVATIONS) == old, lang
    assert "max_rows=_CONDENSED_MAX_OBSERVATIONS" in _source("extraction_report")
