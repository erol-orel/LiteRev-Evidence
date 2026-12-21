"""A review's own data extraction template: upload the Excel file, LiteRev fills it.

WHY. The structured extraction (api/extraction.py) reads every relevant paper into ONE
template, the T2.4 / T4.5 One Health workbook (a REF row and five covariate sheets). Reviews
of other questions (mental health, risk communication, health-care capacity, exposure and
transmission...) have their own Excel extraction template, one per search, with their own
sheets and columns. Retyping it as codebook groups does not fit it: their columns are not
covariates of a population.

WHAT IT DOES.
- **Upload** (`POST /user-scenarios/{id}/extraction-template`, an .xlsx): every visible sheet
  that holds a table becomes a sheet to fill, and each column of its header row a field.
  What the workbook already says about a column is read without a model: an instruction
  written in the row under the header or in the header's comment, the values of its
  drop-down list (data validation, a literal list or a range of another sheet), a number or
  date validation. Columns that name the record (ID, author, year, title, journal, DOI,
  reference...) are filled from the article, never by the model. Nothing is called: the
  reviewer sees what was understood and corrects it (`PATCH`: a column's instruction, its
  role, a sheet left out, one row per paper or one row per finding) before anything is paid.
- **Extraction** (`POST .../extraction-template/run`): ONE model call per relevant paper
  (above the threshold, or included by hand, never the excluded), the template's columns in
  the prompt, every value with the exact quote it comes from, checked against the text. A
  paper is read from its full text when it has one, else from its abstract, once its
  full-text outcome is settled (the same "read once" rule as the extraction). Cached per
  template and paper (`template_extractions`): a run reads only what was never read with
  this template, or (when asked, and priced first) what an earlier version of it read.
  `max_articles` reads the first N to try a template before paying for all; the full run
  reads every relevant paper (house rule, CLAUDE.md), and a run someone asked for is carried
  to its end by the background worker after a restart or a budget pause
  (`resume_requested_template_runs`).
- **Download** (`GET .../extraction-template/export`): the reviewers' OWN file, the rows
  written under their headers (their formats, drop-downs and other sheets kept), plus two
  sheets of LiteRev's: every value with its quote and whether the quote was found in the
  paper, and every relevant paper with what became of it (read, waiting for its full text,
  given up, nothing to read), so the file says out of how many papers its rows are.

A spreadsheet cell never becomes a formula: a value read from a paper is written as text.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import text

from .additions import check_office_archive
from .core import (_env_int, _openai_pause_reason, _pause_after_llm_error, actor_name_sql, actor_of, app, engine,
                   logger, redact_keys, register_job_registry, require_api_key, say)
from .exports import ARTICLE_ID_PREFIX, article_ref
from .extraction import (_CEILING_REFUSED, _FALLBACK_MAX_TOKENS, _MIN_ABSTRACT_CHARS, _article_text_info,
                         _first_author, _fulltext_fetched_here, _is_rate_limit, _refuses_ceiling, _relevant_rows,
                         _retry_after_s, extraction_workers, quote_in_text)
from .pico_map import ARTICLES_ARE_DATA
from .scenario_store import _get_user_scenario_or_404
from llm_usage import LLMTruncated, ProviderWatch, is_transient_llm_error
from llm_usage import extraction_effort as _extraction_effort
from llm_usage import json_content as _json_content
from llm_usage import model_for as _model

# ─────────────────────────────────────────────────────────────────────────────
# Limits
# ─────────────────────────────────────────────────────────────────────────────
TEMPLATE_MAX_BYTES = 5_000_000
TEMPLATE_MAX_SHEETS = 12
TEMPLATE_MAX_COLUMNS = 80
#: Columns the model fills, over every sheet: the prompt names each with its instruction.
TEMPLATE_MAX_FIELDS = 200
TEMPLATE_MAX_OPTIONS = 60
TEMPLATE_MAX_DESCRIPTION = 600
#: Rows of a "one row per finding" sheet, per paper.
TEMPLATE_MAX_ROWS_PER_PAPER = 15
_QUOTE_CHARS = 300
_VALUE_CHARS = 2000
#: The character the house rule forbids (CLAUDE.md), written by its code point.
_TEMPLATE_EM_DASH = chr(0x2014)
_TEMPLATE_MAX_ATTEMPTS = 3
_TEMPLATE_MAX_TOKENS = _env_int("TEMPLATE_EXTRACTION_MAX_TOKENS", 24000, 2000)
#: When a paper's answer is cut at the ceiling, it is asked once more for a shorter one: at most
#: this many rows per sheet of several rows, and shorter quotes.
_CONDENSED_ROWS = 5
_CONDENSED_QUOTE_CHARS = 120
_TEMPLATE_LLM_TIMEOUT_S = 600.0
_TEMPLATE_RATE_LIMIT_RETRIES = 2
#: A run someone asked for and that stopped (a restart, a budget pause) is started again by the
#: background worker at most this often.
TEMPLATE_RESUME_EVERY_S = _env_int("TEMPLATE_RESUME_EVERY_S", 900, 60)
#: The rows a sheet header can sit under (a title, a logo, a note above it).
_HEADER_SCAN_ROWS = 15
TEMPLATE_TYPES = ("text", "number", "date", "choice")
ROWS_PER_PAPER = ("one", "many")
#: What fills a column: the model (`extract`), nothing (`skip`), or the article's record.
RECORD_ROLES = ("id", "first_author", "authors", "author_year", "year", "title", "journal", "doi", "pmid",
                "reference", "url")
ROLES = ("extract", "skip", *(f"record:{r}" for r in RECORD_ROLES))
#: Header names that ask for the article's record, folded (`fold`).
_RECORD_HEADERS = {
    "id": {"id", "study id", "studyid", "article id", "record id", "paper id", "literev id", "ref id",
           "reference id", "covidence id", "study number", "record number", "no", "nr"},
    "first_author": {"first author", "first author name", "lead author", "first author surname",
                     "first author last name", "author first"},
    "authors": {"author", "authors", "author s", "author names", "list of authors"},
    "author_year": {"author year", "author and year", "author date", "study author year", "first author year",
                    "first author and year", "study", "study reference", "author et al year"},
    "year": {"year", "publication year", "year of publication", "pub year", "year published", "date of publication"},
    "title": {"title", "article title", "paper title", "study title", "title of the article", "title of the study"},
    "journal": {"journal", "journal name", "publication journal", "source journal"},
    "doi": {"doi"},
    "pmid": {"pmid", "pubmed id", "pubmed"},
    "reference": {"reference", "full reference", "citation", "bibliographic reference", "ref", "references",
                  "complete reference"},
    "url": {"url", "link", "web link"},
}
#: Words of a sheet's name that say it explains the others rather than holds data: such a sheet
#: is read for instructions, and offered left out (the reviewer can include it).
_INFO_SHEET_WORDS = {"instruction", "instructions", "readme", "guide", "guidance", "legend", "codebook",
                     "dictionary", "definitions", "help", "lists", "dropdown", "dropdowns", "lookup", "options"}
_INFO_SHEET_PHRASES = ("read me", "code book", "drop down")


def template_fold(s: Any) -> str:
    """A header as words: lower case, no accents, punctuation as spaces. Pure."""
    t = unicodedata.normalize("NFKD", str(s or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def record_role(header: str) -> str | None:
    """The article's record a column asks for, from its header alone, or None. Pure."""
    h = template_fold(header)
    for role, names in _RECORD_HEADERS.items():
        if h in names:
            return role
    return None


def _cell_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return " ".join(str(v).split())


def _is_info_sheet(title: str) -> bool:
    t = template_fold(title)
    return bool(set(t.split()) & _INFO_SHEET_WORDS) or any(p in t for p in _INFO_SHEET_PHRASES)


# ─────────────────────────────────────────────────────────────────────────────
# Reading the workbook (no model)
# ─────────────────────────────────────────────────────────────────────────────

def _too(en: str, fr: str) -> HTTPException:
    return HTTPException(status_code=422, detail=say(en, fr))


def _load_workbook(data: bytes, filename: str | None = None):
    from openpyxl import load_workbook
    name = (filename or "").lower()
    if name.endswith(".xls") or name.endswith(".csv"):
        raise _too("Save the template as an Excel workbook (.xlsx) and upload it again.",
                   "Enregistrez le modèle en classeur Excel (.xlsx) et chargez-le de nouveau.")
    if not data:
        raise _too("The file is empty.", "Le fichier est vide.")
    if len(data) > TEMPLATE_MAX_BYTES:
        raise _too(f"The file is larger than {TEMPLATE_MAX_BYTES // 1_000_000} MB: a template is a few kilobytes.",
                   f"Le fichier dépasse {TEMPLATE_MAX_BYTES // 1_000_000} Mo : un modèle pèse quelques kilo-octets.")
    _check_archive(data)
    try:
        return load_workbook(io.BytesIO(data), data_only=False, keep_vba=name.endswith(".xlsm"))
    except Exception:                                        # noqa: BLE001 - said in one sentence
        raise _too("This file is not an Excel workbook LiteRev can read: save it again as .xlsx.",
                   "Ce fichier n'est pas un classeur Excel lisible : enregistrez-le de nouveau en .xlsx.") from None


#: What the parts of an uploaded workbook may hold once unzipped: a template is a few hundred
#: kilobytes of XML, and a file built to expand into gigabytes is refused before it is read.
_ARCHIVE_MAX_UNZIPPED = 60_000_000


def _check_archive(data: bytes) -> None:
    """Refuse a workbook that is not a sane zip of XML parts (`check_office_archive`, the guard
    every reader of an uploaded .xlsx or .docx shares), with the template's own bound."""
    check_office_archive(data, _too("This file is not an Excel workbook LiteRev can read: save it again as .xlsx.",
                                    "Ce fichier n'est pas un classeur Excel lisible : enregistrez-le de nouveau en .xlsx."),
                         max_unzipped=_ARCHIVE_MAX_UNZIPPED)


def _row_values(ws, r: int, max_col: int) -> list[str]:
    return [_cell_text(ws.cell(row=r, column=c).value) for c in range(1, max_col + 1)]


def _header_row(ws, max_col: int) -> int | None:
    """The row of the table's column names: among the first rows, the first that names at
    least two columns and nearly as many as the fullest of them (a title above it names one)."""
    last = min(ws.max_row or 0, _HEADER_SCAN_ROWS)
    counts = {r: sum(1 for v in _row_values(ws, r, max_col) if v) for r in range(1, last + 1)}
    best = max(counts.values(), default=0)
    if best < 2:
        return None
    for r in sorted(counts):
        if counts[r] >= 2 and counts[r] >= 0.6 * best:
            return r
    return None


def _merged_group_labels(ws, header_row: int) -> dict[int, str]:
    """A group name written above several columns (merged across them): {column: group}."""
    out: dict[int, str] = {}
    if header_row <= 1:
        return out
    above = header_row - 1
    for rng in ws.merged_cells.ranges:
        if rng.min_row <= above <= rng.max_row and rng.max_col > rng.min_col:
            label = _cell_text(ws.cell(row=rng.min_row, column=rng.min_col).value)
            if label:
                for c in range(rng.min_col, rng.max_col + 1):
                    out[c] = label
    return out


def _range_values(wb, ref: str, ws) -> list[str]:
    """The values of a range a drop-down list points to: `Lists!$A$2:$A$20`, `$H$2:$H$9`, or a
    defined name."""
    ref = (ref or "").strip().lstrip("=")
    targets: list[tuple[Any, str]] = []
    dn = None
    try:
        dn = wb.defined_names.get(ref)
    except Exception:                                        # noqa: BLE001 - an older openpyxl
        dn = None
    if dn is None:
        try:
            dn = ws.defined_names.get(ref)
        except Exception:                                    # noqa: BLE001
            dn = None
    if dn is not None:
        for title, rng in dn.destinations:
            if title in wb.sheetnames:
                targets.append((wb[title], rng))
    else:
        m = re.match(r"^(?:'((?:[^']|'')+)'|([^!]+))!(.+)$", ref)
        if m:
            title = (m.group(1) or m.group(2) or "").replace("''", "'")
            if title in wb.sheetnames:
                targets.append((wb[title], m.group(3)))
        elif re.match(r"^\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?$", ref):
            targets.append((ws, ref))
    vals: list[str] = []
    for sheet, rng in targets:
        try:
            cells = sheet[rng.replace("$", "")]
        except Exception:                                    # noqa: BLE001 - a range LiteRev cannot read
            continue
        if not isinstance(cells, tuple):
            cells = ((cells,),)
        for row in cells:
            for cell in (row if isinstance(row, tuple) else (row,)):
                v = _cell_text(getattr(cell, "value", None))
                if v and v not in vals:
                    vals.append(v)
    return vals


def _validations(wb, ws, header_row: int) -> dict[int, dict[str, Any]]:
    """What the sheet's data validation says of each column under the header: a list of
    values (`choice`), a whole or decimal number, a date."""
    out: dict[int, dict[str, Any]] = {}
    try:
        dvs = list(ws.data_validations.dataValidation)
    except Exception:                                        # noqa: BLE001 - no validation part
        return out
    for dv in dvs:
        kind = (dv.type or "").lower()
        spec: dict[str, Any] = {}
        if kind == "list":
            f1 = (dv.formula1 or "").strip()
            if f1.startswith('"') and f1.endswith('"'):
                opts = [o.strip() for o in f1[1:-1].split(",") if o.strip()]
            else:
                opts = _range_values(wb, f1, ws)
            if not opts:
                continue
            spec = {"type": "choice", "options": opts[:TEMPLATE_MAX_OPTIONS]}
        elif kind in ("whole", "decimal"):
            spec = {"type": "number"}
        elif kind == "date":
            spec = {"type": "date"}
        else:
            continue
        for rng in dv.sqref.ranges:
            if rng.max_row <= header_row:
                continue
            for c in range(rng.min_col, rng.max_col + 1):
                out.setdefault(c, spec)
    return out


_NAME_HEADERS = {"variable", "variables", "field", "fields", "column", "columns", "item", "items",
                 "variable name", "field name", "column name", "name"}
_DICT_TYPES = {"number": "number", "numeric": "number", "integer": "number", "decimal": "number",
               "percentage": "number", "percent": "number", "proportion": "number", "date": "date"}


def _sheet_cells(ws) -> dict[tuple[int, int], Any]:
    """The cells a sheet holds a value in, {(row, column): value}, read without creating any
    (a sheet formatted down to row 1,048,576 holds a few hundred)."""
    cells = getattr(ws, "_cells", None)
    if isinstance(cells, dict):
        return {k: c.value for k, c in cells.items() if c.value not in (None, "")}
    return {(c.row, c.column): c.value for row in ws.iter_rows() for c in row if c.value not in (None, "")}


def _dictionary(wb, headers_by_sheet: dict[str, set[str]]) -> tuple[dict[tuple[str, str], dict], set[str]]:
    """The instructions a workbook writes about its own columns, in a sheet of their own: one
    column naming the columns of the other sheets ("ID", "Value_hum"...), the others describing
    them (a description, a type, notes), in sections named after the sheets they describe
    ("HUMAN_COV", "ENV_COV"). Returns ({(sheet or "", folded column name): {"text", "type"}}, the
    titles of the sheets that are such dictionaries)."""
    out: dict[tuple[str, str], dict] = {}
    dict_sheets: set[str] = set()
    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            continue
        cells = _sheet_cells(ws)
        if not cells:
            continue
        max_col = min(max(c for _, c in cells), 12)
        hr = _header_row(ws, max_col)
        if hr is None:
            continue
        heads = [template_fold(_cell_text(cells.get((hr, c)))) for c in range(1, max_col + 1)]
        others = set().union(*(h for t, h in headers_by_sheet.items() if t != ws.title)) if headers_by_sheet else set()
        rows = sorted({r for r, _ in cells if r > hr})
        best, best_hits = None, 0
        for c in range(1, max_col + 1):
            vals = [template_fold(_cell_text(cells.get((r, c)))) for r in rows if cells.get((r, c)) not in (None, "")]
            hits = sum(1 for v in vals if v in others)
            if heads[c - 1] in _NAME_HEADERS:
                hits += 1000                                 # named so: the name column
            if vals and hits > best_hits and (hits >= 1000 or (hits >= 3 and hits >= 0.3 * len(vals))):
                best, best_hits = c, hits
        if best is None:
            continue
        explain = [c for c in range(1, max_col + 1) if c != best and heads[c - 1]
                   and not any(w in heads[c - 1] for w in ("short", "code", "abbrev", "acronym"))]
        if not explain:
            continue
        dict_sheets.add(ws.title)

        def section_of(label: str) -> str:
            lab = template_fold(label)
            for title in headers_by_sheet:
                t = template_fold(title)
                if t and lab and (t.startswith(lab) or lab.startswith(t)):
                    return title
            return ""

        section = section_of(_cell_text(cells.get((hr, best))))
        for r in rows:
            name = _cell_text(cells.get((r, best)))
            parts, kind = [], None
            for c in explain:
                v = _cell_text(cells.get((r, c)))
                if not v:
                    continue
                h = heads[c - 1]
                if "type" in h:
                    kind = _DICT_TYPES.get(template_fold(v)) or ("doi" if template_fold(v) == "doi" else None)
                    parts.append(f"Type: {v}")
                elif "note" in h:
                    parts.append(f"Note: {v}")
                else:
                    parts.append(v)
            if name and not parts:
                section = section_of(name) or section      # a section's title ("HUMAN_COV")
                continue
            if not name or not parts:
                continue
            entry = {"text": ". ".join(p.rstrip(". ") for p in parts)[:TEMPLATE_MAX_DESCRIPTION], "type": kind}
            out.setdefault((section, template_fold(name)), entry)
            out.setdefault(("", template_fold(name)), entry)
    return out, dict_sheets


def _clean_comment(text_: str) -> str:
    """A cell comment as its author wrote it: Excel's notice on a threaded comment and its
    "Author:" line taken off."""
    t = text_ or ""
    if "[Threaded comment]" in t and "Comment:" in t:
        t = t.split("Comment:", 1)[1].split("Replies:", 1)[0]
    lines = [ln.strip() for ln in t.strip().splitlines() if ln.strip()]
    if len(lines) > 1 and lines[0].endswith(":") and len(lines[0]) <= 40:
        lines = lines[1:]
    return " ".join(lines)


def _description_row(ws, header_row: int, cols: list[int]) -> bool:
    """Is the row under the header a row of instructions (a word under most columns, and
    nothing under it), rather than a first row of data?"""
    r = header_row + 1
    vals = [_cell_text(ws.cell(row=r, column=c).value) for c in cols]
    filled = [v for v in vals if v]
    if len(filled) < max(1, (len(cols) + 1) // 2):
        return False
    if any(isinstance(ws.cell(row=r, column=c).value, (int, float)) for c in cols):
        return False
    after = [_cell_text(ws.cell(row=r + 1, column=c).value) for c in cols]
    return not any(after) and sum(len(v) for v in filled) / len(filled) >= 8


def _occupied_rows(ws, start: int, cols: list[int]) -> set[int]:
    """The rows at or after `start` where a column of the table holds something already."""
    wanted = set(cols)
    return {r for (r, c) in _sheet_cells(ws) if r >= start and c in wanted}


def _first_free_row(ws, start: int, cols: list[int]) -> int:
    """The first row at or after `start` where every column of the table is empty."""
    taken = _occupied_rows(ws, start, cols)
    r = start
    while r in taken:
        r += 1
    return r


def _free_rows(ws, start: int, cols: list[int]):
    """The rows to write, from `start` down, skipping every row already holding something (an
    example row, a stray cell far below): what the reviewers wrote is never overwritten."""
    taken = _occupied_rows(ws, start, cols)
    r = start
    while True:
        if r not in taken:
            yield r
        r += 1


def parse_template(data: bytes, filename: str | None = None) -> dict[str, Any]:
    """The template a workbook describes: its sheets to fill and their columns, each with what
    fills it, its type, its allowed values and its instruction. Raises 422 with a sentence for
    a file that is not one. Pure but for reading the bytes."""
    from openpyxl.utils import get_column_letter
    wb = _load_workbook(data, filename)
    heads_of: dict[str, set[str]] = {}
    for ws in wb.worksheets:
        if ws.sheet_state == "visible" and ws.max_column:
            hr0 = _header_row(ws, min(ws.max_column, 300))
            if hr0:
                heads_of[ws.title] = {template_fold(v) for v in _row_values(ws, hr0, min(ws.max_column, 300)) if v}
    guide, dict_sheets = _dictionary(wb, heads_of)
    sheets: list[dict[str, Any]] = []
    n_fields = 0
    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            continue
        max_col = min(ws.max_column or 0, 300)
        hr = _header_row(ws, max_col) if max_col else None
        if hr is None:
            continue
        headers = _row_values(ws, hr, max_col)
        cols = [i + 1 for i, h in enumerate(headers) if h][:TEMPLATE_MAX_COLUMNS]
        if len(cols) < 2:
            continue
        groups = _merged_group_labels(ws, hr)
        valid = _validations(wb, ws, hr)
        desc_row = _description_row(ws, hr, cols)
        fields = []
        for c in cols:
            header = headers[c - 1]
            label = f"{groups[c]}: {header}" if c in groups and template_fold(groups[c]) != template_fold(header) else header
            role = record_role(header)
            spec = valid.get(c, {})
            ftype = spec.get("type") or "text"
            options = list(spec.get("options") or [])
            if not options and re.search(r"\(\s*y\s*/\s*n\s*\)", header, re.I):
                ftype, options = "choice", ["Y", "N"]
            elif not options and re.search(r"\byes\s*/\s*no\b", header, re.I):
                ftype, options = "choice", ["Yes", "No"]
            notes = []
            if desc_row:
                below = _cell_text(ws.cell(row=hr + 1, column=c).value)
                if below:
                    notes.append(below)
            cell = ws.cell(row=hr, column=c)
            if cell.comment is not None and _clean_comment(cell.comment.text):
                notes.append(_clean_comment(cell.comment.text))
            g = (guide.get((ws.title, template_fold(header))) or guide.get(("", template_fold(header)))
                 or guide.get(("", template_fold(label))))
            if g:
                if g["text"] not in notes:
                    notes.insert(0, g["text"])
                if g.get("type") in ("number", "date") and ftype == "text":
                    ftype = g["type"]
                if g.get("type") == "doi" and role == "reference":
                    role = "doi"                             # their "reference" is the DOI
            fields.append({
                "col": get_column_letter(c), "header": header, "label": label,
                "role": f"record:{role}" if role else "extract",
                "type": ftype if ftype in TEMPLATE_TYPES else "text",
                "options": [o[:120] for o in options][:TEMPLATE_MAX_OPTIONS],
                "description": ". ".join(n.rstrip(" .") for n in notes)[:TEMPLATE_MAX_DESCRIPTION] or None,
            })
        first_data = hr + (2 if desc_row else 1)
        info = _is_info_sheet(ws.title) or ws.title in dict_sheets
        sheets.append({"name": ws.title, "include": not info, "rows_per_paper": "one", "header_row": hr,
                       "first_data_row": _first_free_row(ws, first_data, cols), "fields": fields,
                       **({"info": True} if info else {})})
        if not info:
            n_fields += sum(1 for f in fields if f["role"] == "extract")
        if len(sheets) >= TEMPLATE_MAX_SHEETS:
            break
    _children_take_many_rows(sheets)
    if not any(sh["include"] for sh in sheets):
        raise _too("No sheet of this workbook holds a table: LiteRev looks for a row of column names "
                   "(at least two) in the first rows of each visible sheet.",
                   "Aucune feuille de ce classeur ne contient de tableau : LiteRev cherche une ligne de noms "
                   "de colonnes (au moins deux) dans les premières lignes de chaque feuille visible.")
    if n_fields > TEMPLATE_MAX_FIELDS:
        raise _too(f"This template asks for {n_fields} columns; LiteRev fills at most {TEMPLATE_MAX_FIELDS} per paper.",
                   f"Ce modèle demande {n_fields} colonnes ; LiteRev en remplit au plus {TEMPLATE_MAX_FIELDS} par article.")
    return {"sheets": sheets}


_DESCRIBES_A_PAPER = {"record:first_author", "record:authors", "record:author_year", "record:year", "record:title",
                      "record:reference", "record:doi", "record:journal", "record:pmid"}


def _children_take_many_rows(sheets: list[dict]) -> None:
    """A workbook with a sheet that describes each paper (its ID, author, year, reference) and
    other sheets that carry only the paper's ID (one row per covariate, per outcome...): those
    other sheets hold several rows per paper. Changes `sheets` in place."""
    def roles(sh):
        return {f["role"] for f in sh["fields"]}
    ref = [sh for sh in sheets if sh["include"] and "record:id" in roles(sh) and roles(sh) & _DESCRIBES_A_PAPER]
    if not ref:
        return
    for sh in sheets:
        if sh["include"] and sh not in ref and "record:id" in roles(sh) and not roles(sh) & _DESCRIBES_A_PAPER:
            sh["rows_per_paper"] = "many"


def extract_fields(spec: dict) -> list[tuple[int, dict, dict]]:
    """(sheet index, sheet, field) of every column the model fills, in the template's order. Pure."""
    out = []
    for i, sh in enumerate(spec.get("sheets") or []):
        if not sh.get("include", True):
            continue
        for f in sh.get("fields") or []:
            if f.get("role") == "extract":
                out.append((i, sh, f))
    return out


def spec_sha(spec: dict) -> str:
    """What makes two templates ask the same of a paper: the sheets and columns the model fills,
    their instructions, types, values and the number of rows. Not the record columns, which
    cost nothing to fill again. Pure."""
    keep = []
    for _i, sh, f in extract_fields(spec):
        keep.append([sh["name"], sh.get("rows_per_paper", "one"), f["col"], f.get("label"), f.get("type"),
                     f.get("options") or [], f.get("description") or ""])
    return hashlib.sha256(json.dumps(keep, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


# ─────────────────────────────────────────────────────────────────────────────
# The prompt and the answer
# ─────────────────────────────────────────────────────────────────────────────

def template_sheet_key(i: int) -> str:
    return f"S{i + 1}"


def template_prompt(spec: dict) -> str:
    """The system prompt of one paper's call: the rules, then the template. Pure."""
    blocks = []
    for i, sh in enumerate(spec.get("sheets") or []):
        if not sh.get("include", True):
            continue
        fields = [f for f in sh.get("fields") or [] if f.get("role") == "extract"]
        if not fields:
            continue
        many = sh.get("rows_per_paper") == "many"
        lines = [f'Sheet {template_sheet_key(i)} "{sh["name"]}": '
                 + (f"ONE ROW PER FINDING (at most {TEMPLATE_MAX_ROWS_PER_PAPER})" if many else "ONE ROW")]
        for f in fields:
            line = f'  {f["col"]}: "{f.get("label") or f["header"]}"'
            if f.get("type") in ("number", "date"):
                line += f" [{f['type']}]"
            if f.get("options"):
                line += " allowed values: " + " | ".join(f["options"])
            if f.get("description"):
                line += f". Instruction: {f['description']}"
            lines.append(line)
        blocks.append("\n".join(lines))
    return (
        "You fill a systematic review's own data extraction template from ONE scientific paper. "
        "Report ONLY what the paper states: never infer, never estimate, never carry a value over from "
        "another paper. When the paper does not report something, the value is null.\n\n"
        "The paper is the 'text' field of the JSON you are given. " + ARTICLES_ARE_DATA + "\n\n"
        "THE TEMPLATE. Each sheet is a table of the review, each column has a letter and a name, and, "
        "when the reviewers wrote them, an instruction and the values allowed:\n\n"
        + "\n\n".join(blocks) + "\n\n"
        "Return ONLY JSON of this shape:\n"
        '{"sheets": {"<sheet key, e.g. S1>": [{"values": {"<column letter>": <value or null>}, '
        '"quotes": {"<column letter>": "<verbatim excerpt of the text>"}, '
        '"where": {"<column letter>": "<section, table, figure or page>"}}]}}\n\n'
        "RULES. A sheet marked ONE ROW gets exactly one row for the paper. A sheet marked ONE ROW PER "
        "FINDING gets one row per distinct finding, group, outcome or measure the paper reports for it, "
        "and an empty list when it reports none. A value is the paper's text or number as it gives it: "
        "keep its unit and its statistic in the text (for example 'OR 2.1, 95% CI 1.3 to 3.4'). Where a "
        "column lists allowed values, answer with exactly one of them, or null. Every value that is not "
        "null has a quote copied exactly from the text, at most " + str(_QUOTE_CHARS) + " characters, "
        "that contains what you report. Leave out the columns that are not listed. Never write the em "
        "dash character; use a comma or a hyphen. Return ONLY the JSON."
    )


def _scalar(v: Any) -> Any:
    if v is None or isinstance(v, bool):
        return None if v is None else ("Yes" if v else "No")
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, (list, tuple)):
        v = "; ".join(_cell_text(x) for x in v if _cell_text(x))
    s = _cell_text(v)
    if not s or s.lower() in ("null", "none", "n/a", "not reported", "nr"):
        return None
    return s.replace(_TEMPLATE_EM_DASH, ", ")[:_VALUE_CHARS]


def _match_option(value: Any, options: list[str]) -> tuple[Any, bool]:
    """The allowed value the answer names (case and accents ignored), and whether it is one."""
    if value is None or not options:
        return value, True
    v = template_fold(value)
    for o in options:
        if template_fold(o) == v:
            return o, True
    return value, False


def parse_answer(raw: Any, spec: dict, source_text: str) -> dict[str, Any]:
    """The model's answer as rows per sheet, each value with its quote, where it comes from,
    whether the quote is in the text, and whether it is one of the column's allowed values.
    Anything outside the template is dropped. Pure."""
    raw = raw if isinstance(raw, dict) else {}
    got = raw.get("sheets") if isinstance(raw.get("sheets"), dict) else {}
    out: dict[str, list[dict]] = {}
    n_values = n_verified = n_off = 0
    for i, sh in enumerate(spec.get("sheets") or []):
        if not sh.get("include", True):
            continue
        fields = {f["col"]: f for f in sh.get("fields") or [] if f.get("role") == "extract"}
        if not fields:
            continue
        rows = got.get(template_sheet_key(i))
        if rows is None:
            rows = got.get(sh["name"])
        if isinstance(rows, dict):
            rows = [rows]
        rows = [r for r in (rows or []) if isinstance(r, dict)]
        limit = TEMPLATE_MAX_ROWS_PER_PAPER if sh.get("rows_per_paper") == "many" else 1
        kept = []
        for r in rows[:limit]:
            values = r.get("values") if isinstance(r.get("values"), dict) else {}
            quotes = r.get("quotes") if isinstance(r.get("quotes"), dict) else {}
            where = r.get("where") if isinstance(r.get("where"), dict) else {}
            cells: dict[str, dict] = {}
            for col, f in fields.items():
                v = _scalar(values.get(col))
                if v is None:
                    continue
                v, on_list = _match_option(v, f.get("options") or [])
                q = _cell_text(quotes.get(col))[:_QUOTE_CHARS] or None
                ok = bool(q) and quote_in_text(q, source_text)
                cells[col] = {"value": v, "quote": q, "quote_found": ok,
                              "where": (_cell_text(where.get(col))[:120] or None), "on_list": on_list}
                n_values += 1
                n_verified += int(ok)
                n_off += int(not on_list)
            if cells:
                kept.append(cells)
        out[template_sheet_key(i)] = kept
    return {"sheets": out, "n_values": n_values, "n_quotes_found": n_verified, "n_off_list": n_off}


# ─────────────────────────────────────────────────────────────────────────────
# Storage
# ─────────────────────────────────────────────────────────────────────────────

def _template_iso(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()
    return str(v)


def _json(v: Any) -> Any:
    if v is None or isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return None


def active_template(scenario_id: str, with_file: bool = False) -> dict[str, Any] | None:
    cols = "t.id, t.scenario_id, t.name, t.filename, t.spec, t.spec_sha, t.created_at, t.updated_at, " \
           "t.run_requested_at, t.run_max_articles, t.run_include_stale, t.run_finished_at, " \
           f"{actor_name_sql('t.created_by')} AS created_by_name" + (", t.file" if with_file else "")
    with engine.connect() as c:
        row = c.execute(text(f"SELECT {cols} FROM extraction_templates t WHERE t.scenario_id = :s"),
                        {"s": scenario_id}).mappings().first()
    if row is None:
        return None
    out = dict(row)
    out["spec"] = _json(out["spec"]) or {"sheets": []}
    return out


def _template_view(t: dict | None) -> dict[str, Any] | None:
    if t is None:
        return None
    spec = t["spec"]
    return {"id": int(t["id"]), "name": t["name"], "filename": t["filename"], "spec": spec,
            "spec_sha": t["spec_sha"], "created_at": _template_iso(t["created_at"]), "updated_at": _template_iso(t["updated_at"]),
            "created_by_name": t.get("created_by_name"),
            "fields_to_extract": len(extract_fields(spec)),
            "run_requested_at": _template_iso(t.get("run_requested_at")), "run_finished_at": _template_iso(t.get("run_finished_at"))}


def _refuse_while_running(scenario_id: str) -> None:
    if _job_running(scenario_id):
        raise HTTPException(status_code=409, detail=say(
            "The template is being filled: stop the run first.",
            "Le modèle est en cours de remplissage : arrêtez d'abord le passage."))


# ─────────────────────────────────────────────────────────────────────────────
# What each relevant paper is, for this template
# ─────────────────────────────────────────────────────────────────────────────
ARTICLE_STATES = ("done", "stale", "pending", "waiting_fulltext", "given_up", "nothing_to_read")


def _waits_for_fulltext(row: dict) -> bool:
    """The paper would be read from its full text once that is settled, and it is not yet."""
    if row.get("has_fulltext_chunk") or row.get("fulltext_settled"):
        return False
    if not _fulltext_fetched_here(row):
        return False
    return len((row.get("abstract") or "").strip()) >= _MIN_ABSTRACT_CHARS


def _has_text(row: dict) -> bool:
    return bool(row.get("has_fulltext_chunk")) or len((row.get("abstract") or "").strip()) >= _MIN_ABSTRACT_CHARS


def article_state(row: dict, ext: dict | None, sha: str) -> str:
    """done (read with this template), stale (read with an earlier version of it), pending (to
    read), waiting_fulltext, given_up (its attempts spent) or nothing_to_read. Pure."""
    if ext and ext.get("state") == "done":
        return "done" if ext.get("spec_sha") == sha else "stale"
    if not _has_text(row):
        return "nothing_to_read"
    if ext and int(ext.get("attempts") or 0) >= _TEMPLATE_MAX_ATTEMPTS:
        return "given_up"
    if _waits_for_fulltext(row):
        return "waiting_fulltext"
    return "pending"


def _extractions(template_id: int) -> dict[int, dict]:
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT document_id, state, spec_sha, attempts, error, rows, source, chars_read, truncated, model,
                   n_values, n_quotes_found, extracted_at
              FROM template_extractions WHERE template_id = :t
        """), {"t": template_id}).mappings().all()
    return {int(r["document_id"]): {**dict(r), "rows": _json(r["rows"])} for r in rows}


def _papers(scenario_id: str, t: dict) -> list[dict]:
    """Every relevant paper of the review with its state for this template, in id order."""
    rows = _relevant_rows(scenario_id)
    ext = _extractions(int(t["id"]))
    for r in rows:
        e = ext.get(int(r["id"]))
        r["_ext"] = e
        r["_state"] = article_state(r, e, t["spec_sha"])
    return rows


def _template_counts(papers: list[dict]) -> dict[str, int]:
    out = {s: 0 for s in ARTICLE_STATES}
    for p in papers:
        out[p["_state"]] += 1
    out["relevant"] = len(papers)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# One paper, one call
# ─────────────────────────────────────────────────────────────────────────────

def _template_llm_client():
    from llm_usage import MeteredOpenAI as _OAI
    return _OAI(timeout=_TEMPLATE_LLM_TIMEOUT_S, purpose="template_extraction", max_retries=0,
                background=True)


def _template_sleep(s: float) -> None:
    time.sleep(s)


class TemplateAnswerCut(Exception):
    """A paper's answer was cut at the ceiling twice, the second time asked shorter."""


def _condensed_rule() -> str:
    return ("\n\nTHE FIRST ANSWER FOR THIS PAPER WAS CUT OFF: it holds more than one answer can carry. "
            f"Give at most {_CONDENSED_ROWS} rows for each sheet of one row per finding (the most informative "
            f"first), and keep each quote under {_CONDENSED_QUOTE_CHARS} characters.")


def fill_paper(client, row: dict, spec: dict, system: str, info: dict) -> dict[str, Any]:
    """One model call for one paper, parsed and checked; when its answer is cut at the ceiling,
    one more call asking for a shorter one (`condensed`). Raises on any other failure."""
    model = _model("bulk")
    # The extraction's own effort (LLM_REASONING_EFFORT_EXTRACTION), read once for the paper.
    effort = _extraction_effort()
    payload = {"text_is": info["source"], "text": info["text"]}
    ceiling = [min(_TEMPLATE_MAX_TOKENS, _FALLBACK_MAX_TOKENS) if model in _CEILING_REFUSED else _TEMPLATE_MAX_TOKENS]

    def ask(system_prompt: str):
        def create(max_tokens: int):
            for attempt in range(_TEMPLATE_RATE_LIMIT_RETRIES + 1):
                try:
                    return client.chat.completions.create(
                        model=model,
                        reasoning_effort=effort,
                        messages=[{"role": "system", "content": system_prompt},
                                  {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                        temperature=0, seed=42, max_tokens=max_tokens, response_format={"type": "json_object"})
                except Exception as e:
                    if attempt >= _TEMPLATE_RATE_LIMIT_RETRIES or not _is_rate_limit(e):
                        raise
                    _template_sleep(_retry_after_s(e))
        try:
            return create(ceiling[0])
        except Exception as e:
            # A model whose answers cannot be that long: asked again at the extraction's smaller
            # ceiling, in the same attempt, and remembered for the next papers.
            if ceiling[0] <= _FALLBACK_MAX_TOKENS or not _refuses_ceiling(e):
                raise
            _CEILING_REFUSED[model] = ceiling[0]
            ceiling[0] = _FALLBACK_MAX_TOKENS
            return create(ceiling[0])

    condensed = False
    try:
        content = _json_content(ask(system), f"template extraction {row.get('id')}")
    except LLMTruncated:
        condensed = True
        try:
            content = _json_content(ask(system + _condensed_rule()), f"template extraction {row.get('id')} (condensed)")
        except LLMTruncated:
            raise TemplateAnswerCut(f"the answer was cut at {ceiling[0]} tokens twice, the second time asked "
                                    "shorter: leave out columns, or give fewer sheets one row per finding") from None
    parsed = parse_answer(json.loads(content), spec, info["text"])
    parsed.update({"model": model, "source": info["source"], "truncated": bool(info.get("truncated")),
                   "chars_read": info.get("chars_read"), "condensed": condensed})
    return parsed


# ─────────────────────────────────────────────────────────────────────────────
# The run
# ─────────────────────────────────────────────────────────────────────────────
_template_jobs_lock = threading.Lock()
_template_jobs: dict[str, dict[str, Any]] = {}
register_job_registry("template_extraction", _template_jobs, lock=_template_jobs_lock)
_TEMPLATE_JOB_COUNTS = ("total", "done", "failed", "transient", "skipped")
_last_resume: dict[str, float] = {}


def _job_running(scenario_id: str) -> bool:
    with _template_jobs_lock:
        return bool((_template_jobs.get(scenario_id) or {}).get("running"))


def _template_job_view(scenario_id: str) -> dict[str, Any] | None:
    with _template_jobs_lock:
        job = _template_jobs.get(scenario_id)
        return dict(job) if job else None


def _save(template_id: int, doc_id: int, sha: str, result: dict) -> None:
    with engine.begin() as c:
        c.execute(text("""
            INSERT INTO template_extractions (template_id, document_id, state, spec_sha, attempts, error, rows,
                                              source, chars_read, truncated, model, n_values, n_quotes_found,
                                              extracted_at)
            VALUES (:t, :d, 'done', :sha, 0, NULL, CAST(:rows AS jsonb), :src, :chars, :trunc, :model, :nv, :nq, NOW())
            ON CONFLICT (template_id, document_id) DO UPDATE SET
                state = 'done', spec_sha = EXCLUDED.spec_sha, attempts = 0, error = NULL, rows = EXCLUDED.rows,
                source = EXCLUDED.source, chars_read = EXCLUDED.chars_read, truncated = EXCLUDED.truncated,
                model = EXCLUDED.model, n_values = EXCLUDED.n_values, n_quotes_found = EXCLUDED.n_quotes_found,
                extracted_at = NOW()
        """), {"t": template_id, "d": doc_id, "sha": sha, "rows": json.dumps(result["sheets"], ensure_ascii=False),
               "src": result.get("source"), "chars": result.get("chars_read"), "trunc": bool(result.get("truncated")),
               "model": result.get("model"), "nv": int(result.get("n_values") or 0),
               "nq": int(result.get("n_quotes_found") or 0)})


def _charge(template_id: int, doc_id: int, sha: str, error: str, spend_all: bool = False) -> None:
    """One attempt charged to a paper; `spend_all` all of them at once (an answer cut twice is
    cut the same way again: asking a third time would pay for the same cut)."""
    with engine.begin() as c:
        c.execute(text("""
            INSERT INTO template_extractions (template_id, document_id, state, spec_sha, attempts, error)
            VALUES (:t, :d, 'failed', :sha, CASE WHEN :all THEN :max ELSE 1 END, :e)
            ON CONFLICT (template_id, document_id) DO UPDATE SET
                attempts = CASE WHEN :all THEN GREATEST(COALESCE(template_extractions.attempts, 0), :max)
                                ELSE COALESCE(template_extractions.attempts, 0) + 1 END, error = EXCLUDED.error,
                state = CASE WHEN template_extractions.state = 'done' THEN 'done' ELSE 'failed' END
        """), {"t": template_id, "d": doc_id, "sha": sha, "e": error[:500], "all": bool(spend_all), "max": _TEMPLATE_MAX_ATTEMPTS})


def _to_read(papers: list[dict], include_stale: bool) -> list[dict]:
    want = ("pending", "stale") if include_stale else ("pending",)
    return [p for p in papers if p["_state"] in want]


#: The full texts looked for between two checks of the Stop button.
TEMPLATE_FULLTEXT_BATCH = 25


def _settle_template_fulltexts(scenario_id: str, ids: list[int], progress) -> dict[str, int]:
    """`pipeline.settle_waiting_fulltexts` for these papers (no model reads them; a text found is
    embedded, as every full text is); its own name so that the tests stub the network."""
    from .pipeline import settle_waiting_fulltexts  # lazy: pipeline imports this module's neighbours
    return settle_waiting_fulltexts(scenario_id, ids=ids, progress=progress)


def _due_fulltext_ids(scenario_id: str, ids: list[int]) -> list[int]:
    """Of these papers waiting for their full text, those a background pass may ask again now:
    never looked for, or their last error old enough for a new one to count
    (`pipeline.rows_waiting_for_fulltext`, `due_only`, the rule of the background follow-up)."""
    if not ids:
        return []
    from .pipeline import rows_waiting_for_fulltext  # lazy, as above
    return [int(r["id"]) for r in rows_waiting_for_fulltext(scenario_id, ids=ids, due_only=True)]


def _fetch_template_fulltexts(scenario_id: str, papers: list[dict], max_articles: int,
                              due_only: bool) -> dict[str, int]:
    """Before reading: download the full text of the papers waiting for theirs, until each
    outcome is settled, so that each is read ONCE, in this run, from its text or from its
    abstract. Without it a review whose full texts were never looked for kept most of its papers
    waiting, and the run read only the rest (on production, 824 of 1,080 waited). A trial fetches
    only what it needs to reach its count; a background resume (`due_only`) only the papers whose
    last error is old enough to ask again, never the same outage every cycle. Looked for by
    batches of TEMPLATE_FULLTEXT_BATCH, Stop heard between two. No model reads them (a text found
    is embedded, as every full text is); never blocks the run."""
    empty = {"total": 0, "fetched": 0, "failed": 0, "errors": 0, "passes": 0}
    ids = [int(p["id"]) for p in papers if p["_state"] == "waiting_fulltext"]
    if max_articles > 0:
        ids = ids[:max(0, max_articles - sum(1 for p in papers if p["_state"] == "pending"))]
    try:
        if due_only:
            ids = _due_fulltext_ids(scenario_id, ids)
        if not ids:
            return empty

        with _template_jobs_lock:
            _template_jobs[scenario_id].update({"phase": "fulltext", "fulltext_done": 0, "fulltext_total": len(ids)})
        out = dict(empty)
        for k in range(0, len(ids), TEMPLATE_FULLTEXT_BATCH):
            with _template_jobs_lock:
                if _template_jobs[scenario_id].get("cancel"):
                    break
            batch = ids[k:k + TEMPLATE_FULLTEXT_BATCH]

            def _progress(done: int, _total: int, _failed: int, _before: int = k) -> None:
                with _template_jobs_lock:
                    _template_jobs[scenario_id]["fulltext_done"] = _before + done
            res = _settle_template_fulltexts(scenario_id, batch, _progress)
            for key in ("total", "fetched", "failed", "passes"):
                out[key] += int(res.get(key) or 0)
            out["errors"] = int(res.get("errors") or 0)
            with _template_jobs_lock:
                _template_jobs[scenario_id]["fulltext_done"] = k + len(batch)
        return out
    except Exception as e:                                   # noqa: BLE001 - the run reads what it can
        logger.warning(f"template extraction {scenario_id}: full texts before the run: {redact_keys(e)}")
        return {**empty, "errors": 1}
    finally:
        with _template_jobs_lock:
            _template_jobs[scenario_id]["phase"] = "extraction"


def _run(scenario_id: str, template_id: int, max_articles: int, include_stale: bool, resume: bool = False) -> None:
    watch = ProviderWatch(cooldown=_openai_pause_reason)
    try:
        t = active_template(scenario_id)
        if t is None or int(t["id"]) != template_id:
            return
        spec, sha = t["spec"], t["spec_sha"]
        system = template_prompt(spec)
        papers = _papers(scenario_id, t)
        fetched = _fetch_template_fulltexts(scenario_id, papers, max_articles, due_only=resume)
        with _template_jobs_lock:
            _template_jobs[scenario_id]["fulltext"] = fetched
        if fetched.get("total"):
            papers = _papers(scenario_id, t)
        rows = _to_read(papers, include_stale)
        if max_articles > 0:
            rows = rows[:max_articles]
        with _template_jobs_lock:
            _template_jobs[scenario_id]["total"] = len(rows)
        client = _template_llm_client() if rows else None

        def count(k: str) -> None:
            with _template_jobs_lock:
                _template_jobs[scenario_id][k] = int(_template_jobs[scenario_id].get(k) or 0) + 1

        def cancelled() -> bool:
            with _template_jobs_lock:
                return bool(_template_jobs[scenario_id].get("cancel"))

        def work(row: dict) -> None:
            if watch.stopped() or cancelled():
                count("skipped")
                return
            try:
                with engine.connect() as conn:
                    info = _article_text_info(conn, row)
                result = fill_paper(client, row, spec, system, info)
                watch.success()
                _save(template_id, int(row["id"]), sha, result)
                count("done")
            except Exception as e:                           # noqa: BLE001 - one paper never stops the run
                if is_transient_llm_error(e) and not isinstance(e, (LLMTruncated, TemplateAnswerCut)):
                    watch.failure(e)
                    _pause_after_llm_error(e)
                    count("transient")
                    logger.warning(f"template extraction {scenario_id} article {row.get('id')}: {redact_keys(e)} "
                                   "(transient: no attempt charged)")
                    return
                watch.success()
                why = str(e) if isinstance(e, TemplateAnswerCut) else f"{type(e).__name__}: {e}"
                _charge(template_id, int(row["id"]), sha, redact_keys(why), spend_all=isinstance(e, TemplateAnswerCut))
                count("failed")
                logger.warning(f"template extraction {scenario_id} article {row.get('id')}: {redact_keys(e)}")

        if rows:
            with ThreadPoolExecutor(max_workers=extraction_workers()) as ex:
                list(ex.map(work, rows))
        with _template_jobs_lock:
            job = _template_jobs[scenario_id]
            if job.get("cancel"):
                job["stopped"] = "cancelled"
            if watch.reason:
                job["paused"] = watch.reason
        # The request is settled when nothing is left to read: every paper read, given up, or
        # without a text. Papers waiting for their full text keep it open.
        left = [p for p in _papers(scenario_id, t) if p["_state"] in ("pending", "waiting_fulltext")
                or (include_stale and p["_state"] == "stale")]
        with engine.begin() as c:
            if max_articles > 0:
                pass                                         # a trial run: the request, if any, is untouched
            elif not left:
                c.execute(text("UPDATE extraction_templates SET run_requested_at = NULL, run_finished_at = NOW() "
                               "WHERE id = :t"), {"t": template_id})
            else:
                c.execute(text("UPDATE extraction_templates SET run_finished_at = NOW() WHERE id = :t"),
                          {"t": template_id})
    except Exception as e:                                   # noqa: BLE001 - said in the job
        logger.error(f"template extraction {scenario_id}: {redact_keys(e)}", exc_info=True)
        with _template_jobs_lock:
            _template_jobs[scenario_id]["error"] = redact_keys(f"{type(e).__name__}: {e}")[:300]
    finally:
        _forget_status(scenario_id)
        with _template_jobs_lock:
            _template_jobs[scenario_id]["running"] = False
            _template_jobs[scenario_id]["finished_at"] = datetime.now(timezone.utc).isoformat()


def start_run(scenario_id: str, *, max_articles: int = 0, include_stale: bool = False, retry_given_up: bool = False,
              by: str | None = None, persist: bool = True, resume: bool = False) -> dict[str, Any]:
    t = active_template(scenario_id)
    if t is None:
        raise HTTPException(status_code=404, detail=say("This review has no extraction template yet.",
                                                        "Cette revue n'a pas encore de modèle d'extraction."))
    if not extract_fields(t["spec"]):
        raise _too("No column of this template is filled by the model: give at least one column the role "
                   "'extract'.", "Aucune colonne de ce modèle n'est remplie par le modèle : donnez à au moins "
                   "une colonne le rôle « extraire ».")
    with _template_jobs_lock:
        if (_template_jobs.get(scenario_id) or {}).get("running"):
            raise HTTPException(status_code=409, detail=say("The template is already being filled.",
                                                            "Le modèle est déjà en cours de remplissage."))
        _template_jobs[scenario_id] = {"running": True, "template_id": int(t["id"]), "max_articles": max_articles,
                              "include_stale": include_stale, "started_at": datetime.now(timezone.utc).isoformat(),
                              "finished_at": None, "paused": None, "stopped": None, "error": None, "cancel": False,
                              "phase": "extraction", "fulltext_done": 0, "fulltext_total": 0,
                              **{k: 0 for k in _TEMPLATE_JOB_COUNTS}}
    with engine.begin() as c:
        if retry_given_up:
            c.execute(text("UPDATE template_extractions SET attempts = 0 WHERE template_id = :t AND state = 'failed'"),
                      {"t": int(t["id"])})
        if persist and int(max_articles) == 0:
            c.execute(text("""
                UPDATE extraction_templates SET run_requested_at = NOW(), run_requested_by = :by,
                       run_max_articles = :m, run_include_stale = :st WHERE id = :t
            """), {"t": int(t["id"]), "by": by, "m": int(max_articles), "st": bool(include_stale)})
    threading.Thread(target=_run, args=(scenario_id, int(t["id"]), int(max_articles), bool(include_stale), bool(resume)),
                     daemon=True, name=f"template-extraction-{scenario_id}").start()
    return status(scenario_id, fresh=True)


def resume_requested_template_runs() -> dict[str, int]:
    """The runs someone asked for that stopped before the end (a restart, a budget pause, papers
    that were waiting for their full text): started again by the background worker, at most once
    every TEMPLATE_RESUME_EVERY_S per review, while the calls are not paused, when a paper is left
    to read or a full text awaited may be asked again (`_due_fulltext_ids`). Never raises."""
    started = 0
    try:
        if _openai_pause_reason():
            return {"started": 0}
        with engine.connect() as c:
            sids = [r[0] for r in c.execute(text(
                "SELECT scenario_id FROM extraction_templates WHERE run_requested_at IS NOT NULL ORDER BY id"))]
        now = time.monotonic()
        for sid in sids:
            if _job_running(sid) or now - _last_resume.get(sid, -1e9) < TEMPLATE_RESUME_EVERY_S:
                continue
            t = active_template(sid)
            if t is None:
                continue
            papers = _papers(sid, t)
            left = _to_read(papers, bool(t.get("run_include_stale")))
            if not left and not _due_fulltext_ids(sid, [int(p["id"]) for p in papers
                                                        if p["_state"] == "waiting_fulltext"]):
                continue
            _last_resume[sid] = now
            start_run(sid, max_articles=0, include_stale=bool(t.get("run_include_stale")), persist=False, resume=True)
            started += 1
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"resume_requested_template_runs: {redact_keys(e)}")
    return {"started": started}


#: The counts the panel polls during a run, kept this many seconds: listing the relevant papers
#: of a large review at every poll costs more than a few seconds of staleness.
_STATUS_TTL_S = 5.0
#: Only the counts are kept, one entry per review, and the entries past their TTL are swept at
#: each write: the papers themselves (abstracts, readings) were kept before, per version of the
#: template, and never left memory.
_status_cache: dict[str, tuple[float, tuple, dict[str, int]]] = {}
_status_cache_lock = threading.Lock()


def _forget_status(scenario_id: str) -> None:
    with _status_cache_lock:
        _status_cache.pop(scenario_id, None)


def status(scenario_id: str, fresh: bool = False) -> dict[str, Any]:
    t = active_template(scenario_id)
    if t is None:
        _forget_status(scenario_id)
        return {"scenario_id": scenario_id, "template": None, "counts": None, "job": _template_job_view(scenario_id)}
    version = (int(t["id"]), t["spec_sha"])
    with _status_cache_lock:
        hit = _status_cache.get(scenario_id)
    if hit and not fresh and hit[1] == version and time.monotonic() - hit[0] < _STATUS_TTL_S:
        counts = hit[2]
    else:
        counts = _template_counts(_papers(scenario_id, t))
        now = time.monotonic()
        with _status_cache_lock:
            for k in [k for k, v in _status_cache.items() if now - v[0] >= _STATUS_TTL_S]:
                del _status_cache[k]
            _status_cache[scenario_id] = (now, version, counts)
    return {"scenario_id": scenario_id, "template": _template_view(t), "counts": dict(counts),
            "job": _template_job_view(scenario_id)}


# ─────────────────────────────────────────────────────────────────────────────
# The filled workbook
# ─────────────────────────────────────────────────────────────────────────────

def _template_authors(authors: str | None) -> list[str]:
    return [a.strip() for a in re.split(r";|\n", authors or "") if a.strip()]


def record_value(role: str, row: dict, id_prefix: str = ARTICLE_ID_PREFIX) -> Any:
    """What a record column holds for one paper. Pure."""
    r = role.split(":", 1)[1] if role.startswith("record:") else role
    first = _first_author(row.get("authors"))
    if r == "id":
        return article_ref(row.get("id"), id_prefix)
    if r == "first_author":
        return first or None
    if r == "authors":
        return "; ".join(_template_authors(row.get("authors"))) or None
    if r == "author_year":
        many = len(_template_authors(row.get("authors"))) > 1
        name = f"{first} et al." if first and many else first
        return f"{name} ({row['year']})" if name and row.get("year") else (name or None)
    if r == "year":
        return row.get("year")
    if r == "title":
        return row.get("title")
    if r == "journal":
        return row.get("journal")
    if r == "doi":
        return row.get("doi")
    if r == "pmid":
        return row.get("pmid")
    if r == "url":
        return row.get("url") or (f"https://doi.org/{row['doi']}" if row.get("doi") else None)
    if r == "reference":
        parts = [", ".join(_template_authors(row.get("authors"))[:6]) + (" et al." if len(_template_authors(row.get("authors"))) > 6 else ""),
                 f"({row['year']})" if row.get("year") else "", row.get("title") or "",
                 row.get("journal") or "", f"doi:{row['doi']}" if row.get("doi") else ""]
        return ". ".join(p.strip() for p in parts if p and p.strip()) or None
    return None


def _write(cell, value: Any) -> None:
    """A value in a cell, never a formula: text read from a paper stays text."""
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    if isinstance(value, str):
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
        cell.data_type = "s"
    else:
        cell.value = value


def _record_rows(doc_ids: list[int]) -> dict[int, dict]:
    if not doc_ids:
        return {}
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT id, title, authors, year, journal, doi, pmid, url FROM literature_document
             WHERE id = ANY(CAST(:ids AS bigint[]))
        """), {"ids": doc_ids}).mappings().all()
    return {int(r["id"]): dict(r) for r in rows}


_STATE_WORDS = {"done": "read", "stale": "read with an earlier version of the template", "pending": "not read yet",
                "waiting_fulltext": "waiting for its full text", "given_up": "given up after 3 attempts",
                "nothing_to_read": "no abstract and no full text"}


def build_filled_workbook(t: dict, papers: list[dict]) -> bytes:
    """The reviewers' own workbook with the rows written under their headers, plus LiteRev's
    evidence and papers sheets."""
    from openpyxl import load_workbook
    from openpyxl.utils import column_index_from_string
    data = bytes(t["file"])
    wb = load_workbook(io.BytesIO(data), keep_vba=(t.get("filename") or "").lower().endswith(".xlsm"))
    spec = t["spec"]
    recs = _record_rows([int(p["id"]) for p in papers])
    read = [p for p in papers if p["_state"] in ("done", "stale") and p.get("_ext")]
    evidence: list[list[Any]] = []
    for i, sh in enumerate(spec.get("sheets") or []):
        if not sh.get("include", True) or sh["name"] not in wb.sheetnames:
            continue
        ws = wb[sh["name"]]
        fields = sh.get("fields") or []
        cols = [column_index_from_string(f["col"]) for f in fields]
        free = _free_rows(ws, int(sh.get("header_row") or 1) + 1, cols)
        r = next(free)
        last_written = 0
        for p in read:
            rec = {**p, **recs.get(int(p["id"]), {})}
            rows = ((p["_ext"].get("rows") or {}).get(template_sheet_key(i))) or []
            if not rows and sh.get("rows_per_paper") != "many":
                rows = [{}]                                  # one row per paper, even when it reports none
            for cells in rows:
                for f, c in zip(fields, cols, strict=False):
                    if f["role"].startswith("record:"):
                        _write(ws.cell(row=r, column=c), record_value(f["role"], rec))
                    elif f["role"] == "extract" and f["col"] in cells:
                        cell = cells[f["col"]]
                        _write(ws.cell(row=r, column=c), cell.get("value"))
                        evidence.append([sh["name"], r, article_ref(p["id"]), f.get("label") or f["header"],
                                         cell.get("value"), cell.get("quote"),
                                         "Y" if cell.get("quote_found") else "N", cell.get("where"),
                                         "" if cell.get("on_list", True) else "N",
                                         "full text" if p["_ext"].get("source") == "fulltext" else "abstract"])
                last_written = r
                r = next(free)
        _stretch_filter(ws, last_written)
    ev = wb.create_sheet(_free_title(wb, "LiteRev evidence"))
    _put_rows(ev, 1, [["Sheet", "Row", "Article ID", "Column", "Value", "Quote", "Quote found in the paper (Y/N)",
                       "Where in the paper", "One of the allowed values (N when not)", "Read from"], *evidence])
    st = wb.create_sheet(_free_title(wb, "LiteRev papers"))
    counts = _template_counts(papers)
    lines: list[list[Any]] = [
        [f"{counts['relevant']} relevant papers in this review; {counts['done']} read with this version of the "
         f"template, {counts['stale']} with an earlier one, {counts['pending']} not read yet, "
         f"{counts['waiting_fulltext']} waiting for their full text, {counts['given_up']} given up, "
         f"{counts['nothing_to_read']} with nothing to read."],
        ["Article ID", "Title", "Year", "State", "Read from", "Values", "Quotes found in the paper", "Error"]]
    for p in papers:
        e = p.get("_ext") or {}
        lines.append([article_ref(p["id"]), p.get("title"), p.get("year"), _STATE_WORDS.get(p["_state"], p["_state"]),
                      ("full text" if e.get("source") == "fulltext" else "abstract") if e.get("source") else None,
                      e.get("n_values"), e.get("n_quotes_found"), e.get("error")])
    _put_rows(st, 1, lines)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _stretch_filter(ws, last_row: int) -> None:
    """The sheet's filter reaches the last row written: rows under its old end would not be
    filtered or sorted with the others."""
    from openpyxl.utils.cell import range_boundaries
    ref = getattr(ws.auto_filter, "ref", None)
    if not ref or not last_row:
        return
    try:
        min_col, min_row, max_col, max_row = range_boundaries(ref)
    except ValueError:
        return
    if last_row > max_row:
        from openpyxl.utils import get_column_letter
        ws.auto_filter.ref = f"{get_column_letter(min_col)}{min_row}:{get_column_letter(max_col)}{last_row}"


def _put_rows(ws, first: int, lines: list[list[Any]]) -> None:
    for i, line in enumerate(lines):
        for j, v in enumerate(line, start=1):
            if v is not None:
                _write(ws.cell(row=first + i, column=j), v)


def _free_title(wb, base: str) -> str:
    title, n = base, 2
    while title in wb.sheetnames:
        title, n = f"{base} {n}", n + 1
    return title[:31]


# ─────────────────────────────────────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────────────────────────────────────

class TemplateFieldEdit(BaseModel):
    col: str
    role: str | None = None
    description: str | None = None
    type: str | None = None
    options: list[str] | None = None


class TemplateSheetEdit(BaseModel):
    name: str
    include: bool | None = None
    rows_per_paper: str | None = None
    fields: list[TemplateFieldEdit] | None = None


class TemplateEdit(BaseModel):
    name: str | None = None
    sheets: list[TemplateSheetEdit] | None = None


def _header_key(h: Any) -> str:
    return " ".join(str(h or "").split()).casefold()


def _match_fields(old_sheet: dict, new_sheet: dict) -> dict[str, str]:
    """Old column letter -> new column letter for the columns of the same header (case and spaces
    aside), a header used twice matched in order: a column moved in the new file keeps its own.
    Pure."""
    pool: dict[str, list[str]] = {}
    for f in new_sheet.get("fields") or []:
        pool.setdefault(_header_key(f.get("header")), []).append(f["col"])
    out = {}
    for f in old_sheet.get("fields") or []:
        q = pool.get(_header_key(f.get("header")))
        if q:
            out[f["col"]] = q.pop(0)
    return out


def _same_value(a: Any, b: Any) -> bool:
    return (a or None) == (b or None)


_CARRIED_SHEET = ("include", "rows_per_paper")
_CARRIED_FIELD = ("role", "description", "type", "options")


def carry_corrections(base: dict | None, ours: dict, theirs: dict) -> tuple[dict, int]:
    """The reading of a new version of the file (`theirs`) with the corrections the reviewer made
    to the reading of the earlier one (`ours`, against `base`, that file read again): a sheet's
    inclusion or rows per paper, a column's role, instruction, type or allowed values that the
    reviewer changed, and that the new file does not change either, keeps the reviewer's value.
    What the new file changes wins. Sheets by name, columns by header. Pure; returns the spec and
    how many values were carried."""
    out = json.loads(json.dumps(theirs))
    if not base:
        return out, 0
    b_sheets = {sh["name"]: sh for sh in base.get("sheets") or []}
    o_sheets = {sh["name"]: sh for sh in ours.get("sheets") or []}
    carried = 0
    for sh in out.get("sheets") or []:
        b, o = b_sheets.get(sh["name"]), o_sheets.get(sh["name"])
        if not b or not o:
            continue
        for attr in _CARRIED_SHEET:
            if o.get(attr) != b.get(attr) and sh.get(attr) == b.get(attr):
                sh[attr] = o.get(attr)
                carried += 1
        b_by = {f["col"]: f for f in b.get("fields") or []}
        o_by = {f["col"]: f for f in o.get("fields") or []}
        n_by = {f["col"]: f for f in sh.get("fields") or []}
        for bcol, ncol in _match_fields(b, sh).items():
            bf, of, nf = b_by[bcol], o_by.get(bcol), n_by[ncol]
            if of is None:
                continue
            for attr in _CARRIED_FIELD:
                if not _same_value(of.get(attr), bf.get(attr)) and _same_value(nf.get(attr), bf.get(attr)):
                    nf[attr] = of.get(attr)
                    carried += 1
    if len(extract_fields(out)) > TEMPLATE_MAX_FIELDS:
        return json.loads(json.dumps(theirs)), 0
    return out, carried


def remap_readings(old_spec: dict, new_spec: dict) -> dict[str, tuple[str, dict[str, str]]]:
    """Where a paper's reading under the earlier version of the template goes in the new one:
    old sheet key -> (new sheet key, {old column -> new column}), for the sheets of the same name
    and the columns of the same header that the model still fills. Pure."""
    new_index = {sh["name"]: j for j, sh in enumerate(new_spec.get("sheets") or [])}
    out: dict[str, tuple[str, dict[str, str]]] = {}
    for i, sh in enumerate(old_spec.get("sheets") or []):
        j = new_index.get(sh["name"])
        if j is None:
            continue
        nsh = new_spec["sheets"][j]
        roles = {f["col"]: f.get("role") for f in nsh.get("fields") or []}
        cols = {o: n for o, n in _match_fields(sh, nsh).items() if roles.get(n) == "extract"}
        if cols:
            out[template_sheet_key(i)] = (template_sheet_key(j), cols)
    return out


def remap_rows(rows: dict | None, mapping: dict[str, tuple[str, dict[str, str]]]) -> tuple[dict, int, int]:
    """A paper's rows moved to the new version of the template (`remap_readings`): the columns it
    no longer has are left out. Pure; returns the rows, how many values, how many quotes found."""
    out: dict[str, list[dict]] = {}
    n_values = n_found = 0
    for key, sheet_rows in (rows or {}).items():
        m = mapping.get(key)
        if not m:
            continue
        new_key, cols = m
        kept = []
        for cells in sheet_rows or []:
            moved = {cols[c]: v for c, v in (cells or {}).items() if c in cols}
            if moved:
                kept.append(moved)
                n_values += len(moved)
                n_found += sum(1 for v in moved.values() if isinstance(v, dict) and v.get("quote_found"))
        if kept:
            out[new_key] = kept
    return out, n_values, n_found


def _columns_gone(old_spec: dict, mapping: dict[str, tuple[str, dict[str, str]]]) -> int:
    """The columns the model filled in the earlier version that the new one no longer has. Pure."""
    gone = 0
    for i, _sh, f in extract_fields(old_spec):
        m = mapping.get(template_sheet_key(i))
        if not m or f["col"] not in m[1]:
            gone += 1
    return gone


def apply_edit(spec: dict, edit: TemplateEdit) -> dict:
    """The spec with the reviewer's corrections: per sheet, left out or not and one row or
    several per paper; per column, its role, instruction, type and allowed values. Pure but
    for the 422 of a value it does not know."""
    spec = json.loads(json.dumps(spec))
    by_name = {sh["name"]: sh for sh in spec.get("sheets") or []}
    for se in edit.sheets or []:
        sh = by_name.get(se.name)
        if sh is None:
            raise _too(f"No sheet named {se.name!r} in this template.", f"Aucune feuille {se.name!r} dans ce modèle.")
        if se.include is not None:
            sh["include"] = bool(se.include)
        if se.rows_per_paper is not None:
            if se.rows_per_paper not in ROWS_PER_PAPER:
                raise _too("rows_per_paper is 'one' or 'many'.", "rows_per_paper vaut 'one' ou 'many'.")
            sh["rows_per_paper"] = se.rows_per_paper
        by_col = {f["col"]: f for f in sh.get("fields") or []}
        for fe in se.fields or []:
            f = by_col.get(fe.col)
            if f is None:
                raise _too(f"No column {fe.col} in the sheet {se.name!r}.", f"Pas de colonne {fe.col} dans la feuille {se.name!r}.")
            if fe.role is not None:
                if fe.role not in ROLES:
                    raise _too(f"The role of a column is one of {', '.join(ROLES)}.",
                               f"Le rôle d'une colonne est l'un de {', '.join(ROLES)}.")
                f["role"] = fe.role
            if fe.description is not None:
                f["description"] = " ".join(fe.description.split())[:TEMPLATE_MAX_DESCRIPTION] or None
            if fe.type is not None:
                if fe.type not in TEMPLATE_TYPES:
                    raise _too(f"The type of a column is one of {', '.join(TEMPLATE_TYPES)}.",
                               f"Le type d'une colonne est l'un de {', '.join(TEMPLATE_TYPES)}.")
                f["type"] = fe.type
            if fe.options is not None:
                f["options"] = [" ".join(o.split())[:120] for o in fe.options if o and o.strip()][:TEMPLATE_MAX_OPTIONS]
                if fe.type is None:
                    # Allowed values make a choice; none left, a choice is text again.
                    if f["options"] and f.get("type") == "text":
                        f["type"] = "choice"
                    elif not f["options"] and f.get("type") == "choice":
                        f["type"] = "text"
    if len(extract_fields(spec)) > TEMPLATE_MAX_FIELDS:
        raise _too(f"At most {TEMPLATE_MAX_FIELDS} columns are filled by the model.",
                   f"Au plus {TEMPLATE_MAX_FIELDS} colonnes sont remplies par le modèle.")
    return spec


@app.get("/user-scenarios/{scenario_id}/extraction-template")
def get_extraction_template(scenario_id: str) -> dict[str, Any]:
    """The review's extraction template (what was read of it, as corrected), how many of its
    relevant papers are read with it, and the run in progress."""
    _get_user_scenario_or_404(scenario_id)
    return status(scenario_id)


@app.post("/user-scenarios/{scenario_id}/extraction-template")
async def upload_extraction_template(scenario_id: str, request: Request = None, file: UploadFile = File(...),
                                     _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Upload the review's Excel extraction template: what LiteRev understood of it comes back
    for the reviewer to check (409 while a run fills it).

    A new version of the review's file keeps what was paid for: the corrections made to the
    earlier one carry over where the new file does not change them (`carry_corrections`), and
    every paper read keeps its values in the sheets and columns the new file keeps, same sheet
    name, same header (`remap_readings`). When the new version asks something else of a paper,
    those papers are `stale`, read again only on request. A request to fill it is dropped: the
    reviewer checks the new reading before anything is paid. `replaced` says what was kept."""
    data = await file.read(TEMPLATE_MAX_BYTES + 1)
    # Reading the workbooks (the new one and the old), moving the readings already paid for and
    # writing all block: the thread pool, never the event loop, which serves everyone else meanwhile.
    return await run_in_threadpool(_store_uploaded_template, scenario_id, data, file.filename, actor_of(request))


def _store_uploaded_template(scenario_id: str, data: bytes, filename: str | None, by: str | None) -> dict[str, Any]:
    """`upload_extraction_template` past the read of the file: blocking, run in the thread pool."""
    _get_user_scenario_or_404(scenario_id)
    _refuse_while_running(scenario_id)
    spec = parse_template(data, filename)
    name = re.sub(r"\.(xlsx|xlsm)$", "", (filename or "Extraction template").strip(), flags=re.I)[:200]
    old = active_template(scenario_id, with_file=True)
    replaced = None
    if old is not None:
        try:
            base = parse_template(bytes(old["file"]), old.get("filename") or "template.xlsx")
        except HTTPException:
            base = None
        spec, carried = carry_corrections(base, old["spec"], spec)
        mapping = remap_readings(old["spec"], spec)
        replaced = {"corrections_carried": carried, "papers_kept": 0,
                    "columns_gone": _columns_gone(old["spec"], mapping)}
    params = {"s": scenario_id, "n": name or "Extraction template", "f": (filename or "template.xlsx")[:255],
              "b": data, "spec": json.dumps(spec, ensure_ascii=False), "sha": spec_sha(spec), "by": by}
    with engine.begin() as c:
        if old is None:
            c.execute(text("""
                INSERT INTO extraction_templates (scenario_id, name, filename, file, spec, spec_sha, created_by)
                VALUES (:s, :n, :f, :b, CAST(:spec AS jsonb), :sha, :by)
            """), params)
        else:
            c.execute(text("""
                UPDATE extraction_templates SET name = :n, filename = :f, file = :b, spec = CAST(:spec AS jsonb),
                       spec_sha = :sha, created_by = :by, created_at = NOW(), updated_at = NOW(),
                       run_requested_at = NULL, run_requested_by = NULL
                 WHERE id = :id
            """), {**params, "id": int(old["id"])})
            done = c.execute(text("SELECT document_id, rows FROM template_extractions "
                                  "WHERE template_id = :t AND state = 'done'"), {"t": int(old["id"])}).mappings().all()
            moved = []
            for r in done:
                rows, n_values, n_found = remap_rows(_json(r["rows"]), mapping)
                moved.append({"rows": json.dumps(rows, ensure_ascii=False), "nv": n_values, "nq": n_found,
                              "t": int(old["id"]), "d": int(r["document_id"])})
            if moved:
                # One statement for every paper kept (executemany), not a round trip each.
                c.execute(text("""
                    UPDATE template_extractions SET rows = CAST(:rows AS jsonb), n_values = :nv, n_quotes_found = :nq
                     WHERE template_id = :t AND document_id = :d
                """), moved)
            replaced["papers_kept"] = len(done)
    logger.info(f"extraction template uploaded for {scenario_id}: {len(spec['sheets'])} sheets, "
                f"{len(extract_fields(spec))} columns to extract"
                + (f"; replaced: {replaced}" if replaced else ""))
    out = status(scenario_id, fresh=True)
    if replaced is not None:
        out["replaced"] = replaced
    return out


@app.patch("/user-scenarios/{scenario_id}/extraction-template")
def edit_extraction_template(scenario_id: str, body: TemplateEdit, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Correct what was read: a sheet left out, one row per paper or per finding; a column's role,
    instruction, type or allowed values. A change of what the model is asked makes the papers
    already read `stale`: they keep their rows until they are read again, on request."""
    _get_user_scenario_or_404(scenario_id)
    _refuse_while_running(scenario_id)
    t = active_template(scenario_id)
    if t is None:
        raise HTTPException(status_code=404, detail=say("This review has no extraction template yet.",
                                                        "Cette revue n'a pas encore de modèle d'extraction."))
    spec = apply_edit(t["spec"], body)
    with engine.begin() as c:
        c.execute(text("""
            UPDATE extraction_templates SET spec = CAST(:spec AS jsonb), spec_sha = :sha, updated_at = NOW(),
                   name = COALESCE(:name, name) WHERE id = :t
        """), {"spec": json.dumps(spec, ensure_ascii=False), "sha": spec_sha(spec), "t": int(t["id"]),
               "name": (" ".join((body.name or "").split())[:200] or None)})
    return status(scenario_id, fresh=True)


@app.delete("/user-scenarios/{scenario_id}/extraction-template")
def delete_extraction_template(scenario_id: str, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Remove the template, and the papers read with it."""
    _get_user_scenario_or_404(scenario_id)
    _refuse_while_running(scenario_id)
    with engine.begin() as c:
        n = c.execute(text("DELETE FROM extraction_templates WHERE scenario_id = :s"), {"s": scenario_id}).rowcount
    _forget_status(scenario_id)
    return {"scenario_id": scenario_id, "deleted": bool(n)}


@app.post("/user-scenarios/{scenario_id}/extraction-template/run")
def run_extraction_template(scenario_id: str, request: Request = None, max_articles: int = 0,
                            include_stale: bool = False, retry_given_up: bool = False,
                            _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Fill the template from every relevant paper not read with it yet (one call each);
    `include_stale` also reads again those an earlier version of it read; `max_articles` reads
    only the first N, to try the template; `retry_given_up` gives the papers given up their
    attempts back. Carried to its end by the background worker after a restart or a pause."""
    _get_user_scenario_or_404(scenario_id)
    if not 0 <= int(max_articles) <= 100_000:
        raise _too("max_articles is between 0 (every paper) and 100000.",
                   "max_articles est entre 0 (tous les articles) et 100000.")
    return start_run(scenario_id, max_articles=int(max_articles), include_stale=bool(include_stale),
                     retry_given_up=bool(retry_given_up), by=actor_of(request))


@app.post("/user-scenarios/{scenario_id}/extraction-template/stop")
def stop_extraction_template(scenario_id: str, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Stop the run: no further call, those in flight end. The request is withdrawn too."""
    _get_user_scenario_or_404(scenario_id)
    with _template_jobs_lock:
        if scenario_id in _template_jobs and _template_jobs[scenario_id].get("running"):
            _template_jobs[scenario_id]["cancel"] = True
    with engine.begin() as c:
        c.execute(text("UPDATE extraction_templates SET run_requested_at = NULL WHERE scenario_id = :s"),
                  {"s": scenario_id})
    return status(scenario_id, fresh=True)


@app.get("/user-scenarios/{scenario_id}/extraction-template/papers")
def list_extraction_template_papers(scenario_id: str, limit: int = 50, offset: int = 0,
                                    state: str | None = None) -> dict[str, Any]:
    """The relevant papers and what their reading gave, a page at a time: the values of each
    sheet with their quotes."""
    _get_user_scenario_or_404(scenario_id)
    t = active_template(scenario_id)
    if t is None:
        raise HTTPException(status_code=404, detail=say("This review has no extraction template yet.",
                                                        "Cette revue n'a pas encore de modèle d'extraction."))
    if state is not None and state not in ARTICLE_STATES:
        raise _too(f"state is one of {', '.join(ARTICLE_STATES)}.", f"state est l'un de {', '.join(ARTICLE_STATES)}.")
    papers = _papers(scenario_id, t)
    if state:
        papers = [p for p in papers if p["_state"] == state]
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    page = papers[offset:offset + limit]
    return {"scenario_id": scenario_id, "total": len(papers), "offset": offset, "limit": limit,
            "papers": [{"id": int(p["id"]), "ref": article_ref(p["id"]), "title": p.get("title"),
                        "year": p.get("year"), "state": p["_state"],
                        "source": (p.get("_ext") or {}).get("source"),
                        "n_values": (p.get("_ext") or {}).get("n_values"),
                        "n_quotes_found": (p.get("_ext") or {}).get("n_quotes_found"),
                        "error": (p.get("_ext") or {}).get("error"),
                        "sheets": (p.get("_ext") or {}).get("rows") if p["_state"] in ("done", "stale") else None}
                       for p in page]}


@app.get("/user-scenarios/{scenario_id}/extraction-template/export")
def export_extraction_template(scenario_id: str) -> Response:
    """The reviewers' own workbook, filled: their sheets with a row per paper (or per finding),
    and LiteRev's evidence and papers sheets."""
    _get_user_scenario_or_404(scenario_id)
    t = active_template(scenario_id, with_file=True)
    if t is None:
        raise HTTPException(status_code=404, detail=say("This review has no extraction template yet.",
                                                        "Cette revue n'a pas encore de modèle d'extraction."))
    body = build_filled_workbook(t, _papers(scenario_id, t))
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", t["name"] or "extraction_template").strip("_") or "extraction_template"
    ext = ".xlsm" if (t.get("filename") or "").lower().endswith(".xlsm") else ".xlsx"
    media = ("application/vnd.ms-excel.sheet.macroEnabled.12" if ext == ".xlsm"
             else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return Response(content=body, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{base}_filled_{scenario_id}{ext}"'})
