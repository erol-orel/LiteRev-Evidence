"""Four small defects a reviewer met, each answered where it happened.

1. **A review created to receive an imported list paid for a search.** Saving a review
   through the API always started the full pipeline, so a caller whose only plan was to
   import a file of references paid model calls on a question that was a placeholder.
   `run_pipeline` lets that caller say so; the creation wizard keeps the default, true.
2. **A file whose every record failed said "0 added" and nothing else.** The reason stayed
   in the server's log, and the reviewer saw a file that had been accepted and had added
   nothing. The file now carries the failure, and counts as a failed file.
3. **The extraction export could keep the included studies only, and no button said so.**
   The route had `included_only` since the exports were made usable elsewhere; the panel
   now has the checkbox that passes it.
4. **The dropped rows were all reported as a sheet or covariate problem.** The count also
   held the rows cut at the limit of one paper and what was not a row at all. Each reason
   is now named, in the workbook's README and in the interface.
"""
import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from api import additions as A
from api import extraction as E
from api import scenarios as S

FRONT = Path(__file__).resolve().parent.parent / "frontend" / "src"


# ── 1. A review created for an import does not pay for a search ──────────────

def test_a_review_saved_through_the_api_can_ask_for_no_pipeline():
    """The field exists, defaults to the wizard's behaviour, and is read where the
    pipeline is launched: both on a new review and on a recent search promoted by a pin."""
    assert S.UserScenarioIn.model_fields["run_pipeline"].default is True, (
        "the creation wizard must keep starting the pipeline: only a caller that says so skips it")
    source = Path(S.__file__).read_text(encoding="utf-8")
    assert "if payload.pinned and payload.run_pipeline:" in source, (
        "a new saved review must honour run_pipeline before it starts a paid pipeline")
    assert source.count("payload.run_pipeline") >= 2, (
        "the promoted search path launches a pipeline too, and must honour run_pipeline")


# ── 2. A file that added nothing says why ────────────────────────────────────

def _report(done: list[dict], records: int = 0) -> dict:
    """The file report `_process_one_file` would have built for these record outcomes."""
    rep = {"name": "refs.ris", "kind": "ris", "records": records or len(done), "error": None,
           "added": sum(1 for d in done if d["status"] == "added"),
           "already_in_corpus": sum(1 for d in done if d["status"] == "already_in_corpus"),
           "skipped": sum(1 for d in done if d["status"] == "failed")}
    if rep["records"] and not rep["added"] and not rep["already_in_corpus"] and not rep["error"]:
        why = next((str(d.get("error")) for d in done if d["status"] == "failed" and d.get("error")), "")
        rep["error"] = (f"no record of this file could be added ({why[:160]})" if why
                        else "no record of this file could be added")
    return rep


def test_a_file_whose_every_record_failed_carries_the_failure():
    rep = _report([{"title": "A", "status": "failed", "error": "not ingested"},
                   {"title": "B", "status": "failed", "error": "not ingested"}])
    assert rep["added"] == 0 and rep["skipped"] == 2
    assert rep["error"] and "not ingested" in rep["error"], "the reason the records failed must be said"


def test_a_file_that_added_something_says_nothing():
    rep = _report([{"title": "A", "status": "added"}, {"title": "B", "status": "failed", "error": "x"}])
    assert rep["error"] is None, "a file that added a record did not fail"


def test_a_file_already_in_the_corpus_did_not_fail():
    rep = _report([{"title": "A", "status": "already_in_corpus"}])
    assert rep["error"] is None, "every record was already there: nothing failed"


def test_the_totals_count_a_file_that_added_nothing_as_failed():
    """`files_failed` used to count only a file with no record at all, so a file whose
    every record was refused was invisible in the totals."""
    reports = [_report([{"title": "A", "status": "failed", "error": "not ingested"}]),
               {"name": "ok.ris", "kind": "ris", "records": 2, "added": 2, "already_in_corpus": 0,
                "skipped": 0, "error": None}]
    totals_failed = sum(1 for r in reports if r["error"] and not r["added"] and not r["already_in_corpus"])
    assert totals_failed == 1
    source = Path(A.__file__).read_text(encoding="utf-8")
    assert '"files_failed": sum(1 for r in reports if r["error"] and not r["added"]' in source, (
        "the summary must count a file that added nothing and carries an error")


# ── 3. The included-studies export has its button ────────────────────────────

def test_the_panel_can_ask_for_the_included_studies_only():
    api_ts = (FRONT / "lib" / "api.ts").read_text(encoding="utf-8")
    assert "included_only=true" in api_ts, "the client must be able to ask the route for the included set"
    panel = (FRONT / "components" / "ExtractionSection.tsx").read_text(encoding="utf-8")
    assert "exportIncludedOnly" in panel and "extractionExportUrl(scenarioId, f, exportIncludedOnly)" in panel, (
        "the two download links must read the checkbox")
    for lang in ("fr", "en"):
        locale = (FRONT / "i18n" / "locales" / f"{lang}.ts").read_text(encoding="utf-8")
        assert "includedOnly:" in locale and "includedOnlyHint:" in locale, f"{lang} is missing the label"


# ── 4. Each dropped row is counted under its own reason ──────────────────────

def test_every_reason_a_row_is_dropped_has_its_words():
    dropped = set()
    for line in Path(E.__file__).read_text(encoding="utf-8").splitlines():
        if 'dropped["' in line and "+= 1" in line:
            dropped.add(line.split('dropped["', 1)[1].split('"', 1)[0])
    assert dropped, "the parser no longer counts dropped rows"
    assert dropped <= set(E.DROP_REASONS), (
        f"a reason a row is dropped has no words in DROP_REASONS: {sorted(dropped - set(E.DROP_REASONS))}")


def test_the_sentence_names_each_reason_in_its_order():
    assert E.dropped_rows_sentence({}) == ""
    assert E.dropped_rows_sentence({"over_limit": 3}) == "3 came after the row limit of one paper"
    both = E.dropped_rows_sentence({"unknown_sheet": 1, "over_limit": 4})
    assert both == "4 came after the row limit of one paper and 1 named no sheet of the template", both


def test_a_row_cut_at_the_limit_is_not_called_a_sheet_problem():
    """The whole point: a row the limit cut must not be reported as a row that named no
    sheet, in the workbook's README or in the interface."""
    raw = {"observations": [{"sheet": "human_susc", "covariate": "c", "value": 1} for _ in range(400)]}
    parsed = E.parse_extraction(raw, "some source text")
    reasons = parsed.get("rows_dropped") or {}
    assert reasons.get("over_limit"), "400 rows must hit the limit of one paper"
    assert not reasons.get("unknown_sheet"), "these rows name a sheet the template has"
    said = E.dropped_rows_sentence(reasons)
    assert "row limit" in said and "no sheet" not in said, said
    for lang in ("fr", "en"):
        locale = (FRONT / "i18n" / "locales" / f"{lang}.ts").read_text(encoding="utf-8")
        line = next(ln for ln in locale.splitlines() if "rowsDroppedCount:" in ln)
        assert ("limite de lignes" in line if lang == "fr" else "row limit" in line), (
            f"{lang} still says the dropped rows are all a sheet or covariate problem: {line.strip()}")


def test_the_reasons_are_summed_over_the_articles():
    articles = [{"extraction_json": {"rows_dropped": {"over_limit": 2, "no_covariate": 1}}},
                {"extraction_json": {"rows_dropped": {"over_limit": 3}}},
                {"extraction_json": None}]
    assert E._dropped_reasons(articles) == {"over_limit": 5, "no_covariate": 1}
    assert E._dropped_reasons([{"extraction_json": {"rows_dropped": {"x": "not a number"}}}]) == {}


def test_the_readme_of_the_workbook_says_the_reasons():
    source = Path(E.__file__).read_text(encoding="utf-8")
    assert 'f"{n_dropped} rows of the model\'s answers are not in this file"' in source, (
        "the README line must name the reasons instead of one wrong explanation")
    assert json.dumps(sorted(E.DROP_REASONS)) == json.dumps(
        ["no_covariate", "not_an_object", "over_limit", "unknown_sheet"])
