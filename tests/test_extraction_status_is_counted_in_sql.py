"""The extraction's status is counted in SQL (WP-19, audit A5-03, A5-23).

`extraction_status` loaded every relevant article's whole extraction (`_relevant_rows`:
observations, quotes, coverage) to count it in Python, and the Extraction tab and the
pipeline asked for it every 3 to 4 seconds for the whole of a run. It is now two statements
that return integers (`extraction_counts`), with SQL twins of the job's predicates
(`needs_extraction_sql`, `waiting_for_fulltext_sql`, `given_up_sql`, `upgradable_sql`).

The job keeps the Python predicates (`_run_rows`), so the two must not drift. The agreement
matrix below seeds every combination of the states the predicates read (attempts, timeouts,
abstract, stored text and its length, full-text outcome, context, extraction version, cut,
source, flags, observations) and holds, for the text limit of the server, of the admin panel
raised above it, and of the panel lowered under it:

- each SQL twin to its Python predicate, row by row;
- every count of the status to the count the Python implementation it replaced made over
  `_relevant_rows`, which is kept here as the reference.
"""
from __future__ import annotations

import itertools
import json

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import extraction as X  # noqa: E402
from conftest import ensure_document_columns, patch_app  # noqa: E402

SID = "usr-status-in-sql"
FROM = 97000
LONG_ABSTRACT = ("Outbreak of avian influenza A(H5N1) in a poultry holding. Seventeen exposed persons were "
                 "identified; none seroconverted. Among the staff, 7 of 7 were not vaccinated.")


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                        # noqa: BLE001
        return False


def _extractions():
    v = X.EXTRACTION_VERSION
    obs = [{"sheet": "human_exp", "quote": "q"}] * 3
    return [
        None,
        {"v": v, "source": "abstract", "observations": obs},
        {"v": v, "source": "fulltext", "observations": [], "condensed": True},
        {"v": v, "source": "fulltext", "truncated": True, "max_chars": 60000, "salvaged": True},
        {"v": v, "source": "fulltext", "truncated": True, "n_rows_dropped": 2},
        {"v": v, "source": "fulltext", "truncated": True, "max_chars": X.EXTRACTION_MAX_CHARS,
         "n_rows_dropped": "3"},
        {"v": v - 1, "source": "abstract", "observations": obs[:1], "condensed": "true"},
        {"v": str(v), "source": "abstract", "truncated": "true"},
        {"v": v, "source": "abstract", "observations": None, "n_rows_dropped": 1.7},
        # Not an object: read by neither side as an extraction (the SQL reads the value
        # through `|| '{}'`, which makes an array of anything but an object).
        [], "a legacy text",
    ]


def _states():
    return list(itertools.product(
        (0, 2, 3),                                           # attempts
        ("short", "long"),                                   # abstract
        (None, "short", "long"),                             # stored full text
        (None, "not_found", "error1", "error2", "legacy"),   # full-text outcome
        ("literev", "other"),                                # project context
        range(len(_extractions())),
    ))


@pytest.fixture()
def matrix(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        created = ensure_document_columns(cur)
        main._ensure_extraction_columns()
        _clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                    "VALUES (%s, 'Status in SQL', 'h5n1', 'boolean', '{}', TRUE)", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45", (SID,))
        docs, links, chunks = [], [], []
        exs = _extractions()
        for k, (attempts, abstract, text_, outcome, context, e) in enumerate(_states()):
            i = FROM + k
            ex = exs[e]
            out = {"error1": "error", "error2": "error", "legacy": None}.get(outcome, outcome)
            errors = {"error1": 1, "error2": 2}.get(outcome, 0)
            docs.append((i, f"Paper {i}", LONG_ABSTRACT if abstract == "long" else "Too short.", context,
                         attempts, (k // len(exs)) % 3, json.dumps(ex) if ex is not None else None, out, errors,
                         outcome is not None))
            # Most above the threshold; one in seven included by hand under it.
            links.append((SID, i, 0.9 if k % 7 else 0.1, None if k % 7 else "included"))
            if text_:
                body = "Methods. " + ("x" * (40 if text_ == "short" else 900))
                chunks.append((i, body))
        cur.executemany(
            "INSERT INTO literature_document (id, title, abstract, is_duplicate, project_context, source, "
            "extraction_attempts, extraction_timeouts, extraction_json, fulltext_outcome, fulltext_errors, "
            "fulltext_checked_at) VALUES (%s, %s, %s, false, %s, 'pubmed', %s, %s, %s::jsonb, %s, %s, "
            "CASE WHEN %s THEN now() END)", docs)
        cur.executemany("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, "
                        "screening_status) VALUES (%s, %s, %s, %s)", links)
        cur.executemany("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) "
                        "VALUES (%s, 0, %s, 'fulltext_section')", chunks)
    X._jobs.pop(SID, None)
    yield db_conn
    X._jobs.pop(SID, None)
    with db_conn.cursor() as cur:
        _clean(cur)
        if created:
            cur.execute("DROP TABLE document_chunk")


def _clean(cur):
    cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
    cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
    cur.execute("DELETE FROM document_chunk WHERE document_id >= %s AND document_id < %s", (FROM, FROM + 10000))
    cur.execute("DELETE FROM literature_document WHERE id >= %s AND id < %s", (FROM, FROM + 10000))


def _python_counts(rows: list[dict]) -> dict[str, int]:
    """The counts as `extraction_status` made them before WP-19, over `_relevant_rows`: the
    reference the SQL is held to."""
    done = [r for r in rows if isinstance(r.get("extraction_json"), dict)]
    pending = [r for r in rows if X._needs_extraction(r)]
    given_up = [r for r in rows if X._given_up(r)]
    waiting = [r for r in rows if X._waiting_for_fulltext(r)]
    return {
        "n_relevant": len(rows),
        "n_extracted": len(done),
        "n_from_fulltext": sum(1 for r in done if r["extraction_json"].get("source") == "fulltext"),
        "n_from_abstract": sum(1 for r in done if r["extraction_json"].get("source") == "abstract"),
        "n_pending": len(pending),
        "n_to_reread": sum(1 for r in pending if isinstance(r.get("extraction_json"), dict)),
        "n_waiting_fulltext": len(waiting),
        "n_waiting_fulltext_error": sum(1 for r in waiting if r.get("fulltext_outcome") == "error"),
        "n_upgradable": sum(1 for r in rows if X._upgradable(r)),
        "n_observations": sum(len(r["extraction_json"].get("observations") or []) for r in done),
        "n_given_up": len(given_up),
        "n_given_up_unread": sum(1 for r in given_up if not isinstance(r.get("extraction_json"), dict)),
        "n_given_up_reread": sum(1 for r in given_up if isinstance(r.get("extraction_json"), dict)),
        "n_given_up_timeout": sum(1 for r in given_up if int(r.get("extraction_timeouts") or 0) >= X._MAX_TIMEOUTS),
        "n_condensed": sum(1 for r in done if r["extraction_json"].get("condensed") is True),
        "n_salvaged": sum(1 for r in done if r["extraction_json"].get("salvaged") is True),
        "n_truncated": sum(1 for r in done if r["extraction_json"].get("truncated") is True),
        "n_rows_dropped": sum(int(r["extraction_json"].get("n_rows_dropped") or 0) for r in done),
    }


def _panels(monkeypatch):
    """The text limit of the server, of the admin panel raised above it, of the panel lowered
    under the legacy cut."""
    import runtime_settings
    real = runtime_settings.overrides
    for panel in (None, 2 * X.EXTRACTION_MAX_CHARS, 50000):
        monkeypatch.setattr(runtime_settings, "overrides", (lambda: {}) if panel is None else
                            (lambda p=panel: {**real(), "EXTRACTION_MAX_CHARS": {"value": p}}))
        assert X.extraction_max_chars() == (panel or X.EXTRACTION_MAX_CHARS)
        yield panel


def test_each_sql_twin_says_what_its_python_predicate_says(matrix, monkeypatch):
    from sqlalchemy import text
    seen = {"needs": set(), "waiting": set(), "given_up": set(), "upgradable": set()}
    for panel in _panels(monkeypatch):
        rows = {int(r["id"]): r for r in X._relevant_rows(SID)}
        # A short abstract is relevant only when included by hand (`has_abstract_sql`).
        assert 0 < len(rows) < len(_states())
        with main.engine.connect() as conn:
            flags = conn.execute(text(f"""
                SELECT d.id, {X.needs_extraction_sql('d')} AS needs,
                       {X.waiting_for_fulltext_sql('d')} AS waiting,
                       {X.given_up_sql('d')} AS given_up, {X.upgradable_sql('d')} AS upgradable
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
                WHERE d.id >= :lo AND d.id < :hi
            """), {"sid": SID, "lo": FROM, "hi": FROM + 10000}).mappings().all()
        flags = [f for f in flags if int(f["id"]) in rows]
        for f in flags:
            r = rows[int(f["id"])]
            want = {"needs": X._needs_extraction(r), "waiting": X._waiting_for_fulltext(r),
                    "given_up": X._given_up(r), "upgradable": X._upgradable(r)}
            for name, value in want.items():
                assert f[name] is value, (panel, name, dict(r))
                seen[name].add(value)
        assert len(flags) == len(rows)
    # The matrix reaches both answers of every predicate.
    assert all(v == {True, False} for v in seen.values()), seen


def test_every_count_is_the_one_python_made_for_every_limit(matrix, monkeypatch):
    totals = {}
    for panel in _panels(monkeypatch):
        want = _python_counts(X._relevant_rows(SID))
        got = X.extraction_counts(SID)
        assert got == want, (panel, {k: (got.get(k), v) for k, v in want.items() if got.get(k) != v})
        totals[panel] = got
    # Every count is exercised (none is zero for want of a state), and the limit moves them.
    assert [k for k, v in totals[None].items() if v <= 0] == [], totals[None]
    assert totals[2 * X.EXTRACTION_MAX_CHARS]["n_pending"] > totals[None]["n_pending"] > totals[50000]["n_pending"]


def test_the_status_reads_no_extraction_into_python(matrix, monkeypatch):
    """The status never calls `_relevant_rows` again, and what its statements return are
    integers, not the extractions."""
    def _forbidden(*a, **k):
        raise AssertionError("extraction_status loaded the relevant rows")
    patch_app(monkeypatch, "_relevant_rows", _forbidden)
    st = X.extraction_status(SID)
    assert st["n_relevant"] > 0 and st["n_extracted"] > 0
    assert all(isinstance(X.extraction_counts(SID)[k], int) for k in X._STATUS_COUNTS)


def test_the_report_no_longer_asks_for_the_status():
    """A5-23: `build_extraction_report` read the whole status and never used it."""
    import inspect

    from api import extraction_report
    assert "extraction_status" not in inspect.getsource(extraction_report.build_extraction_report)
