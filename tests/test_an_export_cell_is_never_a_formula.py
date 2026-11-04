"""An export cell is never a formula.

A spreadsheet reads a cell that starts with `=`, `+`, `-` or `@` as a formula. Titles and
PICO fields are imported text (public sources, the model): one that started so ran at the
opening of the file. The audit found it in the PICO CSV the page built itself (A8-34); the
server's CSV and workbook had the same gap. The PICO button now goes through the server's
export, whose CSV prefixes such a cell with an apostrophe and whose workbook keeps the
text as text.
"""
import csv
import io

import pytest

from api.exports import EXPORT_COLUMNS, _formula_safe, to_csv, to_xlsx

ROW = {"rank": 1, "id": 7, "title": '=HYPERLINK("http://x","click")', "authors": "A",
       "year": 2020, "journal": "+J", "pico_population": "+adults",
       "pico_intervention": "-vaccination", "pico_comparator": "@placebo",
       "pico_outcome": "\t=1+1", "similarity_score": 0.5, "abstract": "-"}


def _cells(text: str) -> dict:
    reader = csv.reader(io.StringIO(text.lstrip("﻿")))
    header = next(reader)
    return dict(zip(header, next(reader), strict=True))


def test_the_csv_prefixes_a_formula_leading_cell_with_an_apostrophe():
    cells = _cells(to_csv([ROW]))
    assert cells["title"] == "'=HYPERLINK(\"http://x\",\"click\")"
    assert cells["pico_population"] == "'+adults" and cells["pico_intervention"] == "'-vaccination"
    assert cells["pico_comparator"] == "'@placebo" and cells["pico_outcome"] == "'\t=1+1"
    assert cells["journal"] == "'+J" and cells["abstract"] == "'-"
    # Plain text and numbers are written as they are.
    assert cells["authors"] == "A" and cells["year"] == "2020" and cells["similarity_score"] == "0.5"


def test_the_workbook_keeps_the_text_as_text():
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.load_workbook(io.BytesIO(to_xlsx([ROW])))
    ws = wb.active
    col = list(EXPORT_COLUMNS).index("title") + 1
    cell = ws.cell(row=2, column=col)
    assert cell.data_type == "s", cell.data_type
    assert cell.value == '=HYPERLINK("http://x","click")'
    col = list(EXPORT_COLUMNS).index("pico_population") + 1
    assert ws.cell(row=2, column=col).value == "+adults"


def test_the_guard_touches_text_only():
    assert _formula_safe(-3) == -3 and _formula_safe(None) is None
    assert _formula_safe(0.5) == 0.5 and _formula_safe("plain title") == "plain title"
    assert _formula_safe("=1") == "'=1" and _formula_safe("\r@x") == "'\r@x"
