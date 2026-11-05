"""What the papers report, item by item, as files: the cards of the extraction view, exported.

The extraction view counts, for each item a paper can report (sex or gender, age, occupation,
knowledge-attitudes-practices, protective equipment, vaccination, human testing, animal hosts,
environment, vectors), the extracted papers that report it. A reviewer then wants those papers,
and the ones that do not report it, as a list to work from: this module writes them, for one
item or for every item, as a workbook or a CSV.

The same set and the same flag as the cards (`extraction_digest`): EVERY relevant article of
the scenario (`_relevant_rows`: above the threshold or included by hand, never the excluded),
never a sample; of them the extracted ones, since an unread paper neither reports nor lacks
anything; and the paper-level `coverage` flag the extraction stored. Beside each paper, its
extracted rows that belong to the item, with the reviewers' corrections applied and their
rejections left out, as the extraction workbook writes them (`template_rows`). No model call.

Every row carries the article's ID (`LR` and its id), the one the app shows beside the article
and every other LiteRev export writes, so a paper of this file is found on the screen and in
the cluster or corpus workbook by that one value.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, Query
from fastapi.responses import Response

from .codebook import get_index
from .core import app
from .exports import ARTICLE_ID_COLUMN, ARTICLE_ID_PREFIX, _formula_safe, article_ref
from .extraction import COVERAGE_KEYS, SHEET_COLUMNS, _cell, _relevant_rows, template_rows
from .extraction_report import item_labels
from .extraction_review import load_reviews
from .scenario_store import _get_scenario_threshold, _get_user_scenario_or_404

#: Which papers of an item a file lists: those that report it, those that do not, or every
#: extracted paper with a Y/N column (reporting ones first).
ITEM_EXPORT_WHICH = ("reports", "missing", "both")
ITEM_EXPORT_FORMATS = ("xlsx", "csv")

# Which extracted rows belong to an item. The flag is the paper's ("it gives data on sex"),
# the rows are what the model wrote down, so the two are joined here: by the codebook group
# the row was matched to (the keys of the starter codebooks), else by the words of the row's
# own group (a custom codebook, an unmatched label), and for the three items that ARE a sheet
# of the template, by the sheet. `cov` also reads the covariate, for the items a paper writes
# as a value of another group ("vaccinated" under immune status, "mask" under practice).
_HUMAN = ("human_susc", "human_exp")
_ITEM_RULES: dict[str, dict[str, Any]] = {
    "sex_gender": {"sheets": _HUMAN, "l1": {"sex_gender"}, "words": r"\b(sex|gender)\b"},
    "age": {"sheets": _HUMAN, "l1": {"age"}, "words": r"\bage(s|d)?\b|\bage[ -]?(group|band|class)"},
    "occupation": {"sheets": _HUMAN, "l1": {"occupation"}, "words": r"occupation|profession|\bjobs?\b|\bwork"},
    "kap_risk_perception": {"sheets": _HUMAN, "l1": {"behaviour_kap"},
                            "words": r"knowledge|attitude|practice|\bkap\b|perception|behaviou?r|awareness"},
    "ppe": {"sheets": _HUMAN, "l1": {"ppe"}, "cov": True,
            "words": r"\bppe\b|protective|\bmasks?\b|gloves?\b|respirator|goggles|\bgowns?\b"},
    "vaccination": {"sheets": _HUMAN, "l2": {"vaccinated", "unvaccinated"}, "cov": True, "words": r"vaccin"},
    "human_testing": {"sheets": _HUMAN, "cov": True,
                      "words": r"\btest|\bpcr\b|serolog|antibod|seropos|seroprev|elisa|diagnos"},
    "animal_host": {"sheet": "animal"},
    "environment": {"sheet": "env"},
    "vector": {"sheet": "vector"},
}

#: A sheet title holds 31 characters: the one item whose name is longer gets a short form.
_SHEET_TITLES = {"kap_risk_perception": "KAP, risk perception"}

PAPER_COLUMNS = (ARTICLE_ID_COLUMN, "Title", "Year", "Authors", "DOI", "PMID", "Read from",
                 "Reports this item (Y/N)", "Rows for this item", "Values extracted for this item")
#: One line per extracted row of an item, on the VALUES sheet: (header, field of the row).
VALUE_COLUMNS = ((ARTICLE_ID_COLUMN, "id"), ("Item", "item_label"), ("Sheet", "sheet_title"),
                 ("Group", "group"), ("Covariate", "covariate"), ("Codebook label", "label_path"),
                 ("Value", "value"), ("Description", "descr"), ("Cases", "n_cases"),
                 ("Population", "pop_risk"), ("Page/section", "page_section"),
                 ("Extraction from Table/Figure/text", "source_kind"), ("Quote", "quote"),
                 ("Quote found in text", "quote_verified"), ("Review status", "review_status"))
_READ_FROM = {"fulltext": "Full text", "abstract": "Abstract"}


def row_is_about(item: str, row: dict[str, Any]) -> bool:
    """Whether an extracted row (annotated by the codebook) belongs to `item`. Pure."""
    rule = _ITEM_RULES[item]
    sheet = row.get("sheet")
    if "sheet" in rule:
        return sheet == rule["sheet"]
    if sheet not in rule["sheets"]:
        return False
    if row.get("l1") in rule.get("l1", ()) or row.get("l2") in rule.get("l2", ()):
        return True
    said = str(row.get("group") or "")
    if rule.get("cov"):
        said += " " + str(row.get("covariate") or "")
    return re.search(rule["words"], said.lower()) is not None


def reports_item(extraction: dict[str, Any], item: str) -> bool:
    """The paper's own flag, read as the digest's SQL reads it (`->>'item' = 'true'`). Pure."""
    v = (extraction.get("coverage") or {}).get(item) if isinstance(extraction.get("coverage"), dict) else None
    return v is True or str(v).lower() == "true"


def _number(v: Any) -> str:
    return f"{v:g}" if isinstance(v, float) else str(v)


def value_text(row: dict[str, Any]) -> str:
    """One extracted row in a line: `sex / female: 0.42, proportion, 42/100 [Table 2]`. Pure."""
    head = " / ".join(str(x) for x in (row.get("group"), row.get("covariate")) if x)
    bits = []
    if row.get("value") is not None:
        bits.append(_number(row["value"]))
    if row.get("descr"):
        bits.append(str(row["descr"]))
    cases, pop = row.get("n_cases"), row.get("pop_risk")
    if cases is not None and pop is not None:
        bits.append(f"{_number(cases)}/{_number(pop)}")
    elif cases is not None:
        bits.append(f"{_number(cases)} cases")
    elif pop is not None:
        bits.append(f"n={_number(pop)}")
    text = f"{head}: {', '.join(bits)}" if bits else head
    return f"{text} [{row['page_section']}]" if row.get("page_section") else text


def item_papers(articles: list[dict], rows_by_ref: dict[str, list[dict]], item: str, which: str) -> list[dict]:
    """The extracted papers of `articles` that `which` asks for, each with its flag and its rows
    of `item`: reporting papers first, then the most recent. Pure."""
    out = []
    for a in articles:
        ex = a.get("extraction_json")
        if not isinstance(ex, dict):
            continue
        flag = reports_item(ex, item)
        if (which == "reports" and not flag) or (which == "missing" and flag):
            continue
        ref = article_ref(a["id"])
        out.append({"id": int(a["id"]), "ref": ref, "title": (a.get("title") or "").strip(), "year": a.get("year"),
                    "authors": (a.get("authors") or "").strip(), "doi": (a.get("doi") or "").strip(),
                    "pmid": str(a.get("pmid") or "").strip(), "read_from": _READ_FROM.get(ex.get("source"), ""),
                    "reports": flag, "rows": [r for r in rows_by_ref.get(ref, []) if row_is_about(item, r)]})
    out.sort(key=lambda p: (not p["reports"], -(p["year"] or 0), -p["id"]))
    return out


def paper_line(p: dict[str, Any]) -> list[Any]:
    """A paper as the cells of PAPER_COLUMNS. Pure."""
    return [p["ref"], p["title"], p["year"], p["authors"], p["doi"], p["pmid"], p["read_from"],
            "Y" if p["reports"] else "N", len(p["rows"]), " | ".join(value_text(r) for r in p["rows"])]


def _rows_by_ref(done: list[dict], scenario_id: str) -> dict[str, list[dict]]:
    """Every extracted row of these papers, by ID, with the reviewers' corrections applied and
    their rejections left out, annotated by the codebook: the rows of the extraction workbook."""
    reviews = load_reviews([int(a["id"]) for a in done], scenario_id)
    by_sheet = template_rows(done, ARTICLE_ID_PREFIX, get_index(scenario_id), reviews)
    out: dict[str, list[dict]] = {}
    for sheet, rows in by_sheet.items():
        if sheet == "ref":
            continue
        for r in rows:
            out.setdefault(r["id"], []).append({**r, "sheet": sheet, "sheet_title": SHEET_COLUMNS[sheet][0]})
    return out


def _sheet_title(item: str, labels: dict[str, str]) -> str:
    return _SHEET_TITLES.get(item) or re.sub(r"[\[\]:*?/\\]", " ", labels[item])[:31]


def _append(ws, values: list[Any]) -> None:
    """A row of plain cells; a text that starts with `=` stays a text, never a formula."""
    ws.append([_cell(v) for v in values])
    for c in ws[ws.max_row]:
        if isinstance(c.value, str) and c.value.startswith("="):
            c.data_type = "s"


def _items_table(ws, header: list[str], lines: list[list[Any]], widths: dict[int, int]) -> None:
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
    for line in lines:
        _append(ws, line)
    for i in range(1, len(header) + 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(i, 14)
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(header))}{len(lines) + 1}"


#: Column widths of a paper sheet, by position (1 = ID).
_PAPER_WIDTHS = {2: 60, 4: 36, 5: 24, 7: 11, 8: 12, 9: 10, 10: 90}


def build_items_workbook(by_item: dict[str, list[dict]], labels: dict[str, str], readme: list[str]) -> bytes:
    """README, one sheet of papers per item, and VALUES: every listed row of every item."""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "README"
    for line in readme:
        _append(ws, [line])
    ws.column_dimensions["A"].width = 120
    values: list[list[Any]] = []
    for item, papers in by_item.items():
        _items_table(wb.create_sheet(_sheet_title(item, labels)), list(PAPER_COLUMNS),
                     [paper_line(p) for p in papers], _PAPER_WIDTHS)
        values += [[labels[item] if f == "item_label" else r.get(f) for _h, f in VALUE_COLUMNS]
                   for p in papers for r in p["rows"]]
    _items_table(wb.create_sheet("VALUES"), [h for h, _f in VALUE_COLUMNS], values,
                 {2: 22, 3: 22, 4: 22, 5: 28, 6: 28, 8: 30, 13: 80})
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_items_csv(by_item: dict[str, list[dict]], labels: dict[str, str]) -> str:
    """The papers of each item as one table; with several items, an Item column after the ID."""
    several = len(by_item) > 1
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    head = list(PAPER_COLUMNS)
    w.writerow(head[:1] + ["Item"] + head[1:] if several else head)
    for item, papers in by_item.items():
        for p in papers:
            line = [_formula_safe(v) for v in paper_line(p)]
            w.writerow(line[:1] + [labels[item]] + line[1:] if several else line)
    return "\ufeff" + buf.getvalue()


def _readme(scenario: dict, scenario_id: str, threshold: float, n_relevant: int, done: list[dict],
            by_item: dict[str, list[dict]], counts: dict[str, tuple[int, int]], which: str,
            labels: dict[str, str]) -> list[str]:
    n = len(done)
    listed = {"reports": "the extracted papers that report it",
              "missing": "the extracted papers that do not report it",
              "both": "every extracted paper, those that report it first (column 'Reports this item')"}[which]
    lines = [
        "LiteRev, what the papers report: " + ", ".join(labels[k] for k in by_item) + ".",
        f"Scenario: {scenario.get('name') or scenario_id} ({scenario_id}). Similarity threshold {threshold}.",
        f"Counts are over ALL the {n_relevant} relevant articles of the scenario (above the similarity threshold, "
        f"or included by a reviewer, never the excluded), as the cards of the extraction view count them: "
        f"{n} are extracted, {n_relevant - n} not yet, and those are in no list.",
    ]
    for item in by_item:
        rep, ft = counts[item]
        lines.append(f"{labels[item]}: {rep} of the {n} extracted papers report it ({ft} read from the full text), "
                     f"{n - rep} do not.")
    lines += [
        f"Each item's sheet lists {listed}.",
        "'Reports this item' is the paper's own flag, set when it was extracted: the paper gives data on the item. "
        "'Values extracted for this item' are its extracted rows that belong to the item (by codebook group, by "
        "the row's group name, or by sheet for animal hosts, environment and vectors); a paper can report an item "
        "with no row. Edited values are the reviewers' corrections; rows a reviewer rejected are left out. "
        "VALUES lists those rows one per line, with their quote.",
        "'Read from' = Abstract means the full text was not available: tables are not in abstracts, so for those "
        "papers 'does not report' is weaker than for a paper read from its full text.",
        f"{ARTICLE_ID_COLUMN} is {ARTICLE_ID_PREFIX} + the LiteRev article id: the ID the app shows beside each "
        "article, and the ID column of every LiteRev export (extraction workbook, corpus, clusters, concepts, "
        "selections), so a row of this file matches a row of those.",
        f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')}.",
    ]
    return lines


@app.get("/user-scenarios/{scenario_id}/extraction/coverage/export")
def export_extraction_coverage(scenario_id: str, item: str = Query(..., max_length=40),
                               which: str = Query("reports"), format: str = Query("xlsx")) -> Response:
    """The papers behind a card of "What the papers report": `item` is one of COVERAGE_KEYS, or
    `all` for every item (one sheet each). `which`: `reports`, `missing` or `both`. `xlsx` holds
    a README, the papers and the VALUES sheet of their rows; `csv` is the papers alone. Over ALL
    the relevant articles, the cards' own set, never a sample."""
    scenario = _get_user_scenario_or_404(scenario_id)
    fmt, which, item = (format or "xlsx").lower(), (which or "reports").lower(), (item or "").lower()
    if fmt not in ITEM_EXPORT_FORMATS:
        raise HTTPException(status_code=400, detail="format must be xlsx or csv")
    if which not in ITEM_EXPORT_WHICH:
        raise HTTPException(status_code=400, detail="which must be reports, missing or both")
    if item != "all" and item not in COVERAGE_KEYS:
        raise HTTPException(status_code=400, detail=f"item must be all or one of {', '.join(COVERAGE_KEYS)}")
    items = list(COVERAGE_KEYS) if item == "all" else [item]
    labels = item_labels("en")
    rows = _relevant_rows(scenario_id)
    done = [a for a in rows if isinstance(a.get("extraction_json"), dict)]
    by_ref = _rows_by_ref(done, scenario_id)
    by_item = {k: item_papers(done, by_ref, k, which) for k in items}
    counts = {k: (sum(1 for a in done if reports_item(a["extraction_json"], k)),
                  sum(1 for a in done if reports_item(a["extraction_json"], k) and a["extraction_json"].get("source") == "fulltext"))
              for k in items}
    readme = _readme(scenario, scenario_id, _get_scenario_threshold(scenario_id), len(rows), done, by_item,
                     counts, which, labels)
    if fmt == "csv":
        body, media = build_items_csv(by_item, labels).encode("utf-8"), "text/csv; charset=utf-8"
    else:
        body, media = (build_items_workbook(by_item, labels, readme),
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    slug = re.sub(r"[^A-Za-z0-9_-]", "_", scenario_id)
    name = f"extraction_{'all-items' if item == 'all' else item}_{which}_{slug}.{fmt}"
    return Response(content=body, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{name}"',
        "X-Article-Count": str(sum(len(p) for p in by_item.values())),
        "X-Coverage": f"{len(done)} of the {len(rows)} relevant articles are extracted"
                      + (f"; {counts[item][0]} report {item}" if item != "all" else "") + ".",
    })
