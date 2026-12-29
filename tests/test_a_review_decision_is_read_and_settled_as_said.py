"""What a review decided is read as it was written, and what is sent or counted says so.

Findings of the 28 October audit pinned here (WP-11):

- A4-31: the first word of an imported cell decided the paper. "In vitro study" was an
  inclusion, "No abstract available" and "Non-target population" were exclusions. Only a
  word that is a verdict on its own decides at the head of a longer cell now; a cell that
  is exactly a short word ("yes", "no", "in", "out") is still read.
- A4-33: the rows shown to the model that maps the columns of an unknown export carried
  the reviewers' names and e-mail addresses. They are scrubbed first.
- A4-29: a PICO confidence that is missing or not a number made a row vanish from both the
  "done" and the "to do" counts, and a value like "high" was a 500.
- A4-27: the corpus listing fell back to the global reviewer column, which shows the vote
  of another review.
- A4-02: the copy of the global decisions onto the links ran at every boot, and copied
  them onto the links of scenarios created since. It runs once per database now.
"""
import inspect

import pytest

pytest.importorskip("fastapi")

import main
from conftest import app_client as _client


# ── A4-31: a cell decides only when it says a decision ───────────────────────

@pytest.mark.parametrize("cell, verdict", [
    ("In vitro study", None),                       # a design, not an inclusion
    ("No abstract available", None),                # a remark, not an exclusion
    ("Non-target population", None),                # a reason with no verdict in it
    ("Out of print, check the library", None),
    ("Included (full text)", "included"),           # a verdict carrying its reason
    ("Exclude: wrong population", "excluded"),
])
def test_the_six_cells_of_the_audit_read_as_the_contract_says(cell, verdict):
    assert main.decision_of(cell) == verdict, cell


def test_a_cell_that_is_exactly_a_short_word_is_still_read():
    d = main.decision_of
    for word in ("yes", "Y", "1", "in", "Keep", "oui", "si"):
        assert d(word) == "included", word
    for word in ("no", "N", "0", "out", "Drop", "non"):
        assert d(word) == "excluded", word


def test_only_full_decision_words_decide_at_the_head_of_a_longer_cell():
    leading = main.LEADING_INCLUDED_WORDS | main.LEADING_EXCLUDED_WORDS
    for short in ("in", "no", "yes", "y", "n", "1", "0", "si", "non", "out", "keep", "drop", "oui"):
        assert short not in leading, short
    assert main.decision_of("Eligible after full text") == "included"
    assert main.decision_of("Rejected - duplicate") == "excluded"
    assert main.decision_of("Escluso: popolazione") == "excluded"
    assert main.decision_of("Maybe excluded") is None


# ── A4-33: the mapping model never reads who screened ────────────────────────

NOTE = ('RAYYAN-INCLUSION: {"Claudia"=>"Excluded", "Anna"=>"Included"} | '
        'RAYYAN-EXCLUSION-REASONS: wrong population | contact reviewer.one@example.org')


def test_the_sample_rows_are_scrubbed_before_they_leave():
    rows = [{"Title": "T" * 500, "Notes": NOTE, "Year": 2021, "Empty": None} for _ in range(9)]
    out = main.scrub_sample_rows(rows)
    assert len(out) == main.MAPPING_SAMPLE_ROWS == 5
    cell = out[0]["Notes"]
    assert "Claudia" not in cell and "Anna" not in cell
    assert "@" not in cell and "<email>" in cell
    assert cell.count('"<reviewer>"=>') == 2 and '"Excluded"' in cell, (
        "the decision stays readable: only who made it is gone")
    assert out[0]["Title"] == "T" * main.MAPPING_SAMPLE_CELL_CHARS + "..."
    assert out[0]["Year"] == "2021" and out[0]["Empty"] == ""
    assert main.scrub_sample_rows([]) == [] and main.scrub_sample_rows(None) == []


def test_suggest_mapping_sends_the_scrubbed_rows(monkeypatch):
    import llm_usage

    import api.pico_map as pico_map

    class _Client:
        def __init__(self, *a, **k):
            pass

    sent: list[str] = []

    def _fake_completion(call, messages, label=""):
        sent.append(messages[-1]["content"])
        return '{"mapping": {"decision": "Notes", "title": "Title", "doi": "not a column"}}'

    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _Client)
    monkeypatch.setattr(pico_map, "json_completion", _fake_completion)
    header = ["Title", "Notes"]
    got = main.suggest_mapping(header, [{"Title": "A paper", "Notes": NOTE}])
    assert got == {"decision": "Notes", "title": "Title"}, "a column the file lacks is dropped"
    assert sent, "the model was asked"
    assert "Claudia" not in sent[0] and "reviewer.one@example.org" not in sent[0]
    assert "<reviewer>" in sent[0] and "<email>" in sent[0]


# ── A4-29: one PICO confidence predicate, two-valued, typed ──────────────────

def test_the_confidence_predicates_are_typed_and_never_null():
    conf = main.pico_confidence_sql("d")
    assert "jsonb_typeof(d.pico_json->'pico_confidence') = 'number'" in conf
    weak = main.weak_pico_sql("d")
    assert weak.startswith("COALESCE(") and weak.endswith(", FALSE)")
    assert str(main.PICO_WEAK_CONFIDENCE) in weak
    assert main.weak_pico_sql("d") in main.pico_done_sql("d")
    assert main.weak_pico_sql("ld") in main.pico_todo_sql("ld")


def test_the_0_5_is_written_once():
    import api.enrichment as enrichment
    import api.review as review
    for mod in (enrichment, review):
        src = inspect.getsource(mod)
        assert "->>'pico_confidence')::float < 0.5" not in src, mod.__name__


def test_a_confidence_is_shown_as_a_number_or_not_at_all():
    c = main._confidence_of
    assert c({"pico_confidence": 0.8}) == 0.8
    assert c({"pico_confidence": "0.4"}) == 0.4
    assert c({}) == 0.0                            # missing reads 0, as before
    assert c({"pico_confidence": "high"}) is None  # unreadable is not a 500
    assert c({"pico_confidence": None}) is None and c({"pico_confidence": True}) is None


SID = "usr-wp11-review-reads"
DOCS = {                         # id: (pico_json, similarity, global reviewer_1, link reviewer_1)
    9981: ('{"pico_confidence": 0.9, "P": "poultry workers"}', 0.9, "excluded", None),
    9982: ('{"pico_confidence": 0.2}', 0.9, None, "included"),
    9983: ('{"pico_confidence": "high"}', 0.9, None, None),
    9984: ('{"P": "no confidence written"}', 0.9, None, None),
    9985: (None, 0.9, None, None),
}


@pytest.fixture()
def seeded(db_conn):
    ids = tuple(DOCS)
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(ids),))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, kind) "
                    "VALUES (%s, 'Reads', 'avian influenza', 'boolean', '{}', TRUE, 'review')", (SID,))
        for doc_id, (pico, sim, global_r1, link_r1) in DOCS.items():
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, is_duplicate,"
                        " project_context, pico_json, reviewer_1_status)"
                        " VALUES (%s, %s, 'An abstract long enough to be read.', 'pubmed', FALSE,"
                        " 'literev', %s, %s)", (doc_id, f"Paper {doc_id}", pico, global_r1))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score,"
                        " reviewer_1_status) VALUES (%s, %s, %s, %s)", (SID, doc_id, sim, link_r1))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(ids),))


def test_pico_stats_count_every_row_once_and_never_500(seeded):
    r = _client().get(f"/user-scenarios/{SID}/pico-stats")
    assert r.status_code == 200, r.text[:300]
    s = r.json()
    assert s["total"] == 5
    assert s["with_pico"] + s["without_pico"] == s["total"], (
        "a row with an unreadable confidence vanished from both counts")
    # 9981 (0.9), 9983 ("high": unreadable, not weak) and 9984 (no confidence) are done;
    # 9982 (0.2) is weak and 9985 has none.
    assert (s["with_pico"], s["weak_pico"]) == (3, 1)


def test_the_pico_list_shows_an_unreadable_confidence_as_none(seeded):
    r = _client().get(f"/user-scenarios/{SID}/pico-bulk")
    assert r.status_code == 200, r.text[:300]
    conf = {a["id"]: a["pico_confidence"] for a in r.json()["articles"]}
    assert conf.get(9983, "absent") in (None, "absent") and conf.get(9981) == 0.9


def test_the_corpus_listing_shows_no_vote(seeded):
    """It once carried another review's vote, then this review's: a reviewer read there what
    the other had voted (29 December 2026)."""
    r = _client().get(f"/user-scenarios/{SID}/corpus")
    assert r.status_code == 200, r.text[:300]
    assert {9981, 9982} <= {a["id"] for a in r.json()["articles"]}
    assert not [k for a in r.json()["articles"] for k in a if k.startswith("reviewer_")]


# ── A4-02: a one-shot data migration runs once per database ──────────────────

def test_a_migration_runs_once_and_a_failed_one_runs_again(db_conn):
    name = "test-wp11-run-once"
    calls: list[int] = []
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM schema_migration WHERE name = %s", (name,))

    def _fails(conn):
        calls.append(0)
        raise RuntimeError("half done")

    def _works(conn):
        calls.append(1)
        return 7

    try:
        with pytest.raises(RuntimeError):
            main.run_once(name, _fails)
        assert main.run_once(name, _works) is True, "a failed migration is not recorded"
        assert main.run_once(name, _works) is False
        assert main.run_once(name, _works) is False
        assert calls == [0, 1]
        with db_conn.cursor() as cur:
            cur.execute("SELECT detail FROM schema_migration WHERE name = %s", (name,))
            assert cur.fetchone() == ("7",)
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM schema_migration WHERE name = %s", (name,))


def test_the_boot_copies_the_global_decisions_through_the_ledger():
    import api.schema_boot as schema_boot
    src = inspect.getsource(schema_boot)
    assert "run_once(ARS_SCREENING_MIGRATION, _backfill_ars_screening_from_document)" in src
    assert "\n    _backfill_ars_screening_from_document()\n" not in src, (
        "the copy is called bare at boot again: it would run at every start")
    assert main.ARS_SCREENING_MIGRATION == "ars_screening_from_document"


# The copy ran at every boot of every database that has links, production included. The
# first boot of the ledger must not run it once more: it would copy the frozen global
# decisions onto the links created since the previous boot, which never saw them.

LEDGER_SID, LEDGER_DOC = "usr-wp11-ledger-birth", 9989


@pytest.fixture()
def no_ledger(scratch_database):
    """The database as production is before the ledger: links, and no `schema_migration`.
    A database of the test's own, built as the session's is, then its ledger dropped; the
    shared one keeps its own. Production then still carried the legacy global decision,
    which the startup drops now (LEGACY_SCREENING_DROP): it is put back here."""
    with scratch_database.cursor() as cur:
        cur.execute("DROP TABLE schema_migration")
        cur.execute("ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS screening_status TEXT")
    return scratch_database


def _ledger(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute("SELECT name, detail FROM schema_migration")
        return dict(cur.fetchall())


def test_a_ledger_born_where_links_exist_records_the_copy_without_running_it(no_ledger):
    with no_ledger.cursor() as cur:
        cur.execute("DELETE FROM literature_document WHERE id = %s", (LEDGER_DOC,))
        cur.execute("INSERT INTO literature_document (id, title, source, project_context, screening_status)"
                    " VALUES (%s, 'Excluded in an older review', 'pubmed', 'literev', 'excluded')",
                    (LEDGER_DOC,))
        # A link created since the last boot: it never received the copy.
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, %s)",
                    (LEDGER_SID, LEDGER_DOC))
    assert main.run_once(main.ARS_SCREENING_MIGRATION, main._backfill_ars_screening_from_document) is False
    with no_ledger.cursor() as cur:
        cur.execute("SELECT screening_status FROM article_scenarios WHERE scenario_id = %s", (LEDGER_SID,))
        assert cur.fetchone() == (None,), (
            "the first boot of the ledger copied another review's exclusion onto a new link")
    assert _ledger(no_ledger) == {main.ARS_SCREENING_MIGRATION: main.LEDGER_SEEDED_DETAIL}
    assert main.run_once(main.ARS_SCREENING_MIGRATION, main._backfill_ars_screening_from_document) is False


def test_a_tombstone_written_before_the_ledger_lets_the_ledger_be_born_whole(no_ledger):
    """WP-12 writes the deletion of the seeded demo in the same register
    (`record_tombstone`). Written on a database without the register, its bare DDL made the
    register be born empty: the next boot then ran the copy of the global decisions on a
    database with links, the defect the ledger's birth avoids. The tombstone now lets the
    register be born by `_ensure_migration_ledger`."""
    with no_ledger.cursor() as cur:
        cur.execute("DELETE FROM literature_document WHERE id = %s", (LEDGER_DOC,))
        cur.execute("INSERT INTO literature_document (id, title, source, project_context, screening_status)"
                    " VALUES (%s, 'Excluded in an older review', 'pubmed', 'literev', 'excluded')",
                    (LEDGER_DOC,))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, %s)",
                    (LEDGER_SID, LEDGER_DOC))
    with main.engine.begin() as c:
        main.record_tombstone(c, "demo-wp12-tombstone")
    assert _ledger(no_ledger) == {main.ARS_SCREENING_MIGRATION: main.LEDGER_SEEDED_DETAIL,
                                  main.TOMBSTONE_PREFIX + "demo-wp12-tombstone": "deleted"}
    assert main.run_once(main.ARS_SCREENING_MIGRATION, main._backfill_ars_screening_from_document) is False
    with no_ledger.cursor() as cur:
        cur.execute("SELECT screening_status FROM article_scenarios WHERE scenario_id = %s", (LEDGER_SID,))
        assert cur.fetchone() == (None,)


def test_a_ledger_born_on_a_database_without_links_runs_the_copy(no_ledger):
    with no_ledger.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM article_scenarios")
        assert cur.fetchone() == (0,), "a database without links"
    assert main.run_once(main.ARS_SCREENING_MIGRATION, main._backfill_ars_screening_from_document) is True
    assert _ledger(no_ledger) == {main.ARS_SCREENING_MIGRATION: "0"}, "the copy did not run"


def _has_legacy_column(conn) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                    "AND table_name = 'literature_document' AND column_name = 'screening_status'")
        return cur.fetchone() is not None


def test_the_startup_drops_the_legacy_global_decision_once(scratch_database):
    """The owner's decision (16 December 2026): the global `literature_document.screening_status`,
    read and written by nothing, goes, once per database and after the copy of the decisions it
    held. A new database never has it: the startup no longer creates it."""
    import api.schema_boot as schema_boot
    src = inspect.getsource(schema_boot)
    assert "ADD COLUMN IF NOT EXISTS screening_status" not in src[src.index("def _ensure_bibliographic_columns"):
                                                                  src.index("def _ensure_scoring_tables")]
    boot = src[src.index("def ensure_startup_schema"):]
    assert boot.index("run_once(ARS_SCREENING_MIGRATION") < boot.index("run_once(LEGACY_SCREENING_DROP")
    assert "ix_litdoc_scenario_type" in main.STALE_INDEXES
    assert all(name != "ix_litdoc_scenario_type" for name, _ in main.LIBRARY_INDEXES)
    assert not _has_legacy_column(scratch_database), "the session's database is built without it"

    with scratch_database.cursor() as cur:
        cur.execute("ALTER TABLE literature_document ADD COLUMN screening_status TEXT")
        cur.execute("DELETE FROM schema_migration WHERE name = %s", (main.LEGACY_SCREENING_DROP,))
    assert main.run_once(main.ARS_SCREENING_MIGRATION, main._backfill_ars_screening_from_document) is False
    assert main.run_once(main.LEGACY_SCREENING_DROP, main._drop_legacy_screening_status) is True
    assert not _has_legacy_column(scratch_database)
    assert _ledger(scratch_database)[main.LEGACY_SCREENING_DROP] == "1"
    assert main.run_once(main.LEGACY_SCREENING_DROP, main._drop_legacy_screening_status) is False
    # Without the column, the copy finds nothing to copy and does not fail.
    with main.engine.begin() as c:
        assert main._backfill_ars_screening_from_document(c) == 0
