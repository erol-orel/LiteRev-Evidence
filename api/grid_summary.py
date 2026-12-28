"""What a review's own grid says, column by column: the analysis of a review of any question.

The analysis step held two things: the pooled estimates of the One Health observations and the
epidemiological parameters. A review of another question (the pharmacokinetics of a drug, the
experience of patients) has neither, and its step was empty while the reviewers' own Excel
template (api/extraction_templates.py), filled with every relevant paper, held its numbers.

This DESCRIBES the grid, it does not pool it. The cells are what the papers say ("4 of 60",
"Group A: 0.3 (95% CI 0.17-0.50); group B: 0.2"), a column may hold several outcomes, and a
combined estimate needs to know they are one: that is not decided here. So:

  - every column gives what each paper reports, side by side, with its quote (`column_values`);
  - a median and a range are given only when a column reads as ONE number per paper, in at least
    MIN_NUMBERS papers and half of those that fill it, in one unit. A cell with two numbers, a
    bound ("at least 50") or a quote not found in the paper never enters them, and is counted;
    a column where a paper gives a count out of a total ("4 of 60") has none either: the bare
    counts beside it ("4") are of totals it does not say;
  - the values a column repeats are counted, in papers;
  - a sheet with one row per finding gets no median: its rows are different findings.

No model and no cost: it reads the stored answers, of EVERY relevant paper read with the grid.
"""
from __future__ import annotations

import re
from statistics import median
from typing import Any

from fastapi import HTTPException

from .core import app, say
from .exports import article_ref
from .extraction_templates import _papers, active_template, extract_fields, template_fold, template_sheet_key
from .scenario_store import _get_user_scenario_or_404

#: Papers with one number each below which no median is given (as MIN_STUDIES, api/pooling.py).
MIN_NUMBERS = 3
#: A column is a list of categories when it repeats itself: at most this many distinct values,
#: and no more than half as many as the papers that fill it (its allowed values are always one).
MAX_CATEGORIES = 12
VALUES_PAGE_MAX = 200

_ABOUT = re.compile(r"^(?:approximately|approx\.?|about|around|circa|ca\.|environ|[~\u223c\u2248])\s*", re.I)
_NUMBER = re.compile(r"[-+\u2212]?\d+(?:[.,\u00b7]\d+)*")
#: A count out of a total: "4 of 60", "4/60", "4 sur 60".
_OUT_OF = re.compile(r"\d\s*(?:/|(?:out\s+)?of\b|sur\b)\s*(?:the\s+)?\d", re.I)
#: The units told apart: a column that mixes two of them ("30 days", "4 weeks") has no median.
_UNITS = (("%", r"%|percent|per cent|pour cent"), ("hour", r"h|hrs?|hours?|heures?"), ("day", r"d|days?|jours?"),
          ("week", r"wks?|weeks?|semaines?"), ("month", r"months?|mois"), ("year", r"y|yrs?|years?|ans?|ann[ée]es?"),
          ("minute", r"min|mins|minutes?"), ("mg", r"mg"), ("ug", r"[u\u00b5\u03bc]g|mcg"), ("ng", r"ng"), ("g", r"g"),
          ("kg", r"kg"), ("ml", r"ml"), ("l", r"l"))
_UNIT_RES = tuple((k, re.compile(rf"(?:{p})(?![a-zà-ÿ])", re.I)) for k, p in _UNITS)


def _to_float(s: str) -> float | None:
    """"1,234" and "1,234.5" are thousands, "2·4" and "3,5" decimals. PURE."""
    s = s.replace("\u2212", "-").replace("\u00b7", ".")
    if re.fullmatch(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", s):
        s = s.replace(",", "")
    elif s.count(",") == 1 and "." not in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def single_number(value: Any) -> tuple[float, str] | None:
    """(the number, its unit) of a cell that states one number and nothing else to choose from,
    else None: "85", "109 male participants" and "Approximately 30 days" do; "4 of 60",
    "26.7 (4.25)", "25.6 to 28.7 days" and "at least 50" do not. The unit is "" when it is none
    of those told apart, and what follows a slash is kept with it ("ug/ml"). PURE."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value), ""
    s = _ABOUT.sub("", str(value).strip())
    found = _NUMBER.findall(s)
    if len(found) != 1 or not s.startswith(found[0]):
        return None
    n = _to_float(found[0])
    rest = s[len(found[0]):].strip()
    if n is None or rest[:1] in ("+", "/"):              # "65+", "1/week": not a plain number
        return None
    for key, rx in _UNIT_RES:
        m = rx.match(rest)
        if m:
            per = re.match(r"\s*/\s*([^\s,;()]+)", rest[m.end():])
            return n, key + (f"/{per.group(1).lower()}" if per else "")
    return n, ""


def summarise_column(field: dict[str, Any], one_row: bool, cells: list[tuple[int, dict[str, Any]]]) -> dict[str, Any]:
    """One column over the papers read: `cells` are (paper id, cell). PURE."""
    papers = {i for i, _ in cells}
    out: dict[str, Any] = {"papers": len(papers), "values": len(cells),
                           "quote_not_found": sum(1 for _, c in cells if not c.get("quote_found")),
                           "numbers": None, "categories": None}
    sure = [(i, c) for i, c in cells if c.get("quote_found")]
    shares = any(_OUT_OF.search(str(c.get("value"))) for _, c in cells)
    if one_row and field.get("type") != "date" and not shares:
        read = [r for r in (single_number(c.get("value")) for _, c in sure) if r]
        if len(read) >= max(MIN_NUMBERS, len(papers) / 2) and len({u for _, u in read}) == 1:
            ns = [n for n, _ in read]
            out["numbers"] = {"papers": len(ns), "median": median(ns), "min": min(ns), "max": max(ns),
                              "unit": read[0][1] or None}
            return out
    by_value: dict[str, dict[str, Any]] = {}
    for i, c in cells:
        v = by_value.setdefault(template_fold(c.get("value")), {"value": c.get("value"), "ids": set()})
        v["ids"].add(i)
    if by_value and (field.get("options") or
                     (len(by_value) <= MAX_CATEGORIES and len(by_value) * 2 <= len(papers))):
        out["categories"] = sorted(({"value": str(v["value"]), "papers": len(v["ids"])} for v in by_value.values()),
                                   key=lambda c: (-c["papers"], c["value"].lower()))[:MAX_CATEGORIES]
        out["categories_total"] = len(by_value)
    return out


def _read_papers(scenario_id: str) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """(the grid, every relevant paper, those read with it), or a 404 without a grid."""
    _get_user_scenario_or_404(scenario_id)
    t = active_template(scenario_id)
    if t is None:
        raise HTTPException(status_code=404, detail=say("This review has no extraction template yet.",
                                                        "Cette revue n'a pas encore de modèle d'extraction."))
    papers = _papers(scenario_id, t)
    return t, papers, [p for p in papers if p["_state"] in ("done", "stale")]


def _cells(read: list[dict[str, Any]], sheet: str, col: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [(p, row[col]) for p in read for row in ((p["_ext"].get("rows") or {}).get(sheet) or [])
            if isinstance(row, dict) and isinstance(row.get(col), dict)]


@app.get("/user-scenarios/{scenario_id}/extraction-template/summary")
def get_grid_summary(scenario_id: str) -> dict[str, Any]:
    """The review's own grid, column by column, over every relevant paper read with it. See the
    module note for when a column has a median, and why nothing here is a pooled estimate.
    `template` is null when the review has no grid: the step then says how to add one."""
    _get_user_scenario_or_404(scenario_id)
    if active_template(scenario_id) is None:
        return {"scenario_id": scenario_id, "template": None, "relevant": 0, "read": 0, "stale": 0, "columns": []}
    t, papers, read = _read_papers(scenario_id)
    columns = []
    for i, sh, f in extract_fields(t["spec"]):
        key = template_sheet_key(i)
        one_row = sh.get("rows_per_paper") != "many"
        cells = [(int(p["id"]), c) for p, c in _cells(read, key, f["col"])]
        columns.append({"sheet": key, "sheet_name": sh["name"], "col": f["col"], "label": f.get("label") or f["header"],
                        "one_row": one_row, **summarise_column(f, one_row, cells)})
    return {"scenario_id": scenario_id, "template": {"id": int(t["id"]), "name": t["name"]},
            "relevant": len(papers), "read": len(read),
            # Read with an earlier version of the grid: counted here, and said.
            "stale": sum(1 for p in read if p["_state"] == "stale"), "columns": columns}


@app.get("/user-scenarios/{scenario_id}/extraction-template/summary/values")
def get_grid_column_values(scenario_id: str, sheet: str, col: str, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """What each paper reports in one column, with its quote, a page at a time."""
    t, _papers_all, read = _read_papers(scenario_id)
    if not any(template_sheet_key(i) == sheet and f["col"] == col for i, _sh, f in extract_fields(t["spec"])):
        raise HTTPException(status_code=404, detail=say("This grid has no such column.",
                                                        "Cette grille n'a pas cette colonne."))
    cells = _cells(read, sheet, col)
    limit, offset = max(1, min(int(limit), VALUES_PAGE_MAX)), max(0, int(offset))
    return {"scenario_id": scenario_id, "sheet": sheet, "col": col, "total": len(cells), "offset": offset, "limit": limit,
            "values": [{"id": int(p["id"]), "ref": article_ref(p["id"]), "title": p.get("title"), "year": p.get("year"),
                        "value": c.get("value"), "quote": c.get("quote"), "quote_found": bool(c.get("quote_found")),
                        "where": c.get("where")} for p, c in cells[offset:offset + limit]]}
