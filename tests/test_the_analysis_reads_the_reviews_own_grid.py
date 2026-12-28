"""The analysis step reads the review's own grid (api/grid_summary.py).

The audit of 26 December 2026 followed a pharmacokinetics review to its end: its grid was filled
from 15 papers out of 15, and its analysis step was empty. The cells below are that grid's.
Pinned here: what counts as one number, when a column has a median, that several outcomes or
units never make one, and the two routes.
"""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from api import grid_summary as G


@pytest.mark.parametrize("cell, expected", [
    ("85", (85, "")), (12.5, (12.5, "")), ("109 male participants", (109, "")), ("Approximately 30 days", (30, "day")),
    ("\u223c4 weeks", (4, "week")), ("12.5%", (12.5, "%")), ("1,234 patients", (1234, "")), ("2\u00b74", (2.4, "")),
    ("3,5 mg", (3.5, "mg")), ("48.7 \u03bcg/mL", (48.7, "ug/ml")), ("48.7 \u00b5g/mL", (48.7, "ug/ml")),
    ("-0.4", (-0.4, "")), ("5 groups", (5, "")),
])
def test_a_cell_that_is_one_number(cell, expected):
    assert G.single_number(cell) == expected


@pytest.mark.parametrize("cell", [
    "4 of 60", "26.7 (\u00b14.25) days", "25.6 to 28.7 days (mean)", "\u2265 50 \u00b5g/mL", "at least 45", "< 5",
    "24 Japanese healthy male adult volunteers, 18 Caucasian healthy male adult volunteers", "2.9 [1.69\u20135.02]",
    "No antidrug antibodies were detected", "Group A: 0.3 (95% CI, 0.17-0.50)", "65+", "1/week", "", None, True,
])
def test_a_cell_that_leaves_a_choice_is_not_one_number(cell):
    assert G.single_number(cell) is None


def _cells(*values, found=True):
    return [(i, {"value": v, "quote_found": found}) for i, v in enumerate(values)]


TEXT = {"type": "text", "options": []}


def test_the_participants_of_the_audit_review_have_a_median():
    got = G.summarise_column(TEXT, True, _cells(
        "85", "113", "24 Japanese volunteers, 18 Caucasian volunteers", "7 in the run-in cohort and 41 in the expansion",
        "60, comprising 48 subcutaneous and 12 intravenous", "389", "16", "109 male participants", "152 participants",
        "18", "40 Japanese and 24 white subjects", "16", "40", "1", "13 participants, 6 in one cohort and 7 in the other"))
    assert got["papers"] == 15
    assert got["numbers"] == {"papers": 10, "median": 62.5, "min": 1, "max": 389, "unit": None}


def test_several_units_outcomes_or_too_few_numbers_make_no_median():
    def numbers(*values, one_row=True, found=True):
        return G.summarise_column(TEXT, one_row, _cells(*values, found=found))["numbers"]
    assert numbers("30 days", "28 days", "26.8 days")["unit"] == "day"
    assert numbers("30 days", "28 days", "4 weeks") is None
    assert numbers("30 days", "28 days") is None
    assert numbers("12", "14", "16", "a", "b", "c", "d") is None, "less than half of the papers"
    # The antibodies of the audit review: bare counts beside counts out of a total.
    assert numbers("4", "1", "0", "2", "4 of 60") is None
    assert numbers("4", "1", "0", "2", "4/60") is None
    # One row per finding: the rows are different findings of a paper.
    assert numbers("12", "14", "16", one_row=False) is None
    assert numbers("12", "14", "16", found=False) is None


def test_the_values_a_column_repeats_are_counted_in_papers():
    got = G.summarise_column(TEXT, True, _cells("Phase 3 trial", "phase 3 trial", "Cohort", "cohort", "Cohort"))
    assert got["categories"] == [{"value": "Cohort", "papers": 3}, {"value": "Phase 3 trial", "papers": 2}]
    assert G.summarise_column(TEXT, True, _cells("a", "b", "c", "d"))["categories"] is None
    choice = {"type": "choice", "options": ["Low", "High"]}
    assert G.summarise_column(choice, True, _cells("Low"))["categories"] == [{"value": "Low", "papers": 1}]
    # Twice in one paper is one paper.
    twice = [(1, {"value": "Low", "quote_found": True})] * 2
    assert G.summarise_column(choice, False, twice)["categories"] == [{"value": "Low", "papers": 1}]


# ── The routes ───────────────────────────────────────────────────────────────

SPEC = {"sheets": [{"name": "Studies", "include": True, "rows_per_paper": "one", "fields": [
    {"col": "A", "header": "Year", "label": "Year", "role": "record:year", "type": "text", "options": []},
    {"col": "B", "header": "Participants", "label": "Participants", "role": "extract", "type": "text", "options": []}]}]}


@pytest.fixture()
def client(monkeypatch):
    from conftest import app_client
    papers = [{"id": i, "title": f"Paper {i}", "year": 2020, "_state": s,
               "_ext": {"rows": {"S1": [{"B": {"value": v, "quote": "q", "quote_found": True, "where": None}}]}} if v else None}
              for i, (s, v) in enumerate((("done", "10"), ("done", "20"), ("stale", "60"), ("pending", None)), 1)]
    monkeypatch.setattr(G, "_get_user_scenario_or_404", lambda sid: {"id": sid})
    monkeypatch.setattr(G, "active_template", lambda sid: {"id": 1, "name": "Grid", "spec": SPEC, "spec_sha": "x"}
                        if sid == "usr-grid" else None)
    monkeypatch.setattr(G, "_papers", lambda sid, t: papers)
    return app_client()


KEY = {"X-API-Key": "test-write-key"}


def test_the_summary_covers_every_paper_read_and_says_what_is_left(client):
    out = client.get("/user-scenarios/usr-grid/extraction-template/summary", headers=KEY).json()
    assert (out["relevant"], out["read"], out["stale"]) == (4, 3, 1)
    assert [c["label"] for c in out["columns"]] == ["Participants"], "a record column is not a result"
    assert out["columns"][0]["numbers"] == {"papers": 3, "median": 20, "min": 10, "max": 60, "unit": None}


def test_a_column_lists_what_each_paper_says_a_page_at_a_time(client):
    url = "/user-scenarios/usr-grid/extraction-template/summary/values"
    out = client.get(f"{url}?sheet=S1&col=B&limit=2&offset=2", headers=KEY).json()
    assert out["total"] == 3 and [(v["id"], v["value"], v["quote"]) for v in out["values"]] == [(3, "60", "q")]
    assert client.get(f"{url}?sheet=S1&col=A", headers=KEY).status_code == 404


def test_a_review_without_a_grid_is_an_empty_summary_not_an_error(client):
    r = client.get("/user-scenarios/usr-none/extraction-template/summary", headers=KEY)
    assert r.status_code == 200 and r.json()["template"] is None and r.json()["columns"] == []
