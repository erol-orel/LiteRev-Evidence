"""Papers added by hand to a scenario: files uploaded by a reviewer.

A search reaches the databases LiteRev can query. The papers it cannot reach still exist:
the ISS team's HPAI review holds records that only Embase indexes, with no PubMed
identifier, which no query of ours will ever return. A reviewer also simply has papers
on their desk. This module lets them put those papers into a scenario's corpus.

What a file can be:

- a PDF: the text is read (pdftotext, else pypdf), the title, abstract, DOI, PMID and
  year are guessed from the first pages, and when a DOI is found the record is completed
  from Crossref; the whole text is kept as full-text sections for the assistant and the
  extraction;
- a reference file: RIS, BibTeX, PubMed's nbib, or a CSV or Excel table with title,
  abstract, DOI, PMID, year, authors and journal columns.

What happens to a record: it goes through the same ingestion as a search result
(`_ingest_doc_direct`: one row per work, matched on PMID, DOI or title), is linked to the
scenario, and is remembered in `scenario_additions`. That memory is what makes the
addition last: a later search deletes the links it no longer matches, except those a
reviewer decided on and, now, those added by hand (`_set_scenario_corpus`), and the PRISMA
card counts them on their own line. The new links wait for a relevance score like any
other article and the cosine scoring is started at once; `include=true` marks them as
included by hand, which puts them in the relevant set whatever their score.

Pure and tested without a database: the parsers of each format, the metadata guessed
from a PDF's text, the kind of a file. With a database: the whole endpoint.
"""
from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import subprocess
import tempfile
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError
from sqlalchemy import text

from .core import CONTACT_EMAIL, actor_of, app, engine, logger, require_api_key, register_job_registry, say
from .documents import _normalize_doi, sanitize_db_text
from .double_blind import _write_ars_screening
from .learning import schedule_retrain
from .pipeline import _chunk_text_ft, _insert_fulltext_chunks_ft
from .relevance import score_new_links
from .scenario_store import (CORPUS_KEPT, _get_user_scenario_or_404, corpus_change, decision_origin,
                             has_abstract, has_abstract_sql, in_gate_sql, mark_corpus_change)
from .search_history import ImportSourceIn, checked_import_source, record_import
from .sources import _ingest_doc_direct, linked_to_another_scenario

#: Files in one request, and bytes per file. A review's reference export is one file of
#: a few megabytes; a batch of PDFs is a few dozen files of a few megabytes each.
MAX_FILES = 50
MAX_FILE_BYTES = 30 * 1024 * 1024
#: Records read from one reference file: the request is synchronous, and ingesting a record
#: is a few round trips to the database.
MAX_RECORDS_PER_FILE = 5000
#: Bytes in one CSV cell. The `csv` module refuses a cell above 128 KB and raises, which
#: the upload answered with a 500: a notes column holding a whole abstract, or a screening
#: note carrying every label and comment of a record, reaches that size. The file's own
#: size is the limit that should speak, so the cell limit is raised past anything one row
#: can hold, and a cell beyond it is reported rather than raised.
CSV_MAX_FIELD_BYTES = 8 * 1024 * 1024
csv.field_size_limit(CSV_MAX_FIELD_BYTES)
#: pdftotext on one file.
PDF_TIMEOUT_S = 90
#: Pages read to guess a PDF's metadata: the first ones of the one pass over the whole file.
PDF_METADATA_PAGES = 2
#: Crossref, when a PDF carries a DOI: one short call, never a reason to fail the upload.
CROSSREF_TIMEOUT_S = 8
USER_AGENT = f"LiteRev/1.0 (mailto:{CONTACT_EMAIL})"

KINDS = ("pdf", "ris", "bibtex", "nbib", "csv", "xlsx")
#: What the screen offers; `.txt` is sniffed (an nbib, a RIS or a BibTeX file saved as text).
ACCEPTED_EXTENSIONS = (".pdf", ".ris", ".bib", ".bibtex", ".nbib", ".txt", ".csv", ".tsv", ".xlsx")


def _ensure_additions_table() -> None:
    """One row per (scenario, article) added by hand, with the file it came from: what a
    later search must keep, and what the PRISMA card counts."""
    from .schema_boot import _exec_ddl_isolated
    _exec_ddl_isolated([
        """CREATE TABLE IF NOT EXISTS scenario_additions (
               scenario_id TEXT   NOT NULL,
               document_id BIGINT NOT NULL,
               filename    TEXT,
               added_at    TIMESTAMP DEFAULT NOW(),
               PRIMARY KEY (scenario_id, document_id)
           )""",
        # The imported file that brought it (`scenario_import`, api/search_history.py).
        "ALTER TABLE scenario_additions ADD COLUMN IF NOT EXISTS import_id TEXT",
    ], "_ensure_additions_table")


try:
    _ensure_additions_table()
except Exception as _e:  # pragma: no cover - a database without the base tables
    logger.warning(f"_ensure_additions_table: {_e}")


# ── Pure: the kind of a file ───────────────────────────────────────────────────
def detect_kind(filename: str, head: bytes) -> str | None:
    """The format of an uploaded file, from its content first (a PDF is a PDF whatever
    its name), then its extension, then a sniff of the text for the formats that share
    the `.txt` extension. None when nothing recognises it."""
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "xlsx"
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".pdf":
        return "pdf"
    if ext == ".ris":
        return "ris"
    if ext in (".bib", ".bibtex"):
        return "bibtex"
    if ext == ".nbib":
        return "nbib"
    if ext in (".csv", ".tsv"):
        return "csv"
    if ext == ".xlsx":
        return "xlsx"
    sample = head[:4000].decode("utf-8", "ignore").lstrip("﻿")
    if re.search(r"^PMID- ", sample, re.M):
        return "nbib"
    if re.search(r"^TY  - ", sample, re.M):
        return "ris"
    if re.search(r"^\s*@\w+\s*\{", sample, re.M):
        return "bibtex"
    first = sample.splitlines()[0].lower() if sample.strip() else ""
    if "title" in first and any(sep in first for sep in (",", ";", "\t")):
        return "csv"
    return None


# ── Pure: one record ──────────────────────────────────────────────────────────
def _clean(s: Any) -> str | None:
    if s is None:
        return None
    s = " ".join(str(s).split())
    return s or None


def year_of(value: Any) -> int | None:
    """The year in a date field ("2024", "2024/03/01", "2024 Jan 5", "Y1  - 2019///")."""
    m = re.search(r"\b(1[89]\d{2}|20\d{2})\b", str(value or ""))
    return int(m.group(1)) if m else None


def pmid_of(value: Any) -> str | None:
    m = re.search(r"\b(\d{1,9})\b", str(value or ""))
    return m.group(1) if m else None


def make_record(title: Any, abstract: Any = None, doi: Any = None, pmid: Any = None, year: Any = None,
                authors: Any = None, journal: Any = None, url: Any = None, fulltext: str | None = None) -> dict | None:
    """A record the ingestion accepts, or None when it has no usable title."""
    t = _clean(title)
    if not t or len(t) < 5:
        return None
    y = year if isinstance(year, int) else year_of(year)
    if y is not None and not (1800 <= y <= datetime.now(timezone.utc).year + 1):
        y = None
    d = _normalize_doi(_clean(doi)) if doi else None
    if d and not re.match(r"^10\.\d{4,9}/\S+$", d):
        d = None
    p = pmid_of(pmid) if pmid else None
    u = _clean(url)
    if not u:
        u = f"https://doi.org/{d}" if d else (f"https://pubmed.ncbi.nlm.nih.gov/{p}/" if p else None)
    a = _clean(abstract)
    return {"title": t[:500], "abstract": a, "doi": d, "pmid": p, "year": y,
            "authors": (_clean(authors) or None), "journal": _clean(journal), "url": u,
            "fulltext": fulltext}


# ── Pure: the parsers ─────────────────────────────────────────────────────────
def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "ignore")


def screening_note_of(values: list) -> str | None:
    """The note block a screening tool writes into a reference file, or None.

    Rayyan exports its decisions nowhere but inside a note: `N1` in RIS, `note` in BibTeX.
    Only a value carrying its marker is kept, because only that one holds a decision the
    import can read; an ordinary note is left where it is, a reviewer's remark being
    nobody's business here. `api/review_import.py` reads the decision out of it."""
    kept = [str(v) for v in values if v and "RAYYAN-" in str(v)]
    return " | ".join(kept) if kept else None


def parse_ris(text_: str) -> list[dict]:
    """RIS: `TAG  - value` lines, records closed by `ER  -`; a line without a tag
    continues the previous value. Title TI/T1, abstract AB/N2, DOI DO, year PY/Y1/DA,
    authors AU/A1, journal JO/JF/T2. A screening tool's note block rides along as
    `notes`, for the decision import to read."""
    recs: list[dict[str, list[str]]] = []
    cur: dict[str, list[str]] = {}
    last: str | None = None
    for line in text_.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])  -\s?(.*)$", line)
        if not m:
            if cur and last and line.strip():
                cur[last][-1] = (cur[last][-1] + " " + line.strip()).strip()
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "ER":
            if cur:
                recs.append(cur)
            cur, last = {}, None
            continue
        cur.setdefault(tag, []).append(val)
        last = tag
    if cur:
        recs.append(cur)
    out = []
    for r in recs:
        def first(*tags: str, r: dict = r) -> str | None:
            for tg in tags:
                for v in r.get(tg) or []:
                    if v:
                        return v
            return None
        # « ; », the library's separator: a RIS name is "Family, Given", and joined by commas
        # "de Souza, Maria" and "Li, X" could not be told apart again.
        authors = "; ".join(v for v in (r.get("AU") or r.get("A1") or []) if v)
        rec = make_record(first("TI", "T1", "CT"), first("AB", "N2"), first("DO"), first("PM"),
                          first("PY", "Y1", "DA"), authors, first("JO", "JF", "T2", "J2", "JA"), first("UR"))
        if rec:
            note = screening_note_of([v for values in r.values() for v in values])
            if note:
                rec["notes"] = note
            out.append(rec)
    return out


def _bib_fields(body: str) -> dict[str, str]:
    """The `name = value` pairs of one BibTeX entry body (after the key), values in
    braces (nested), in quotes, or bare."""
    fields: dict[str, str] = {}
    i, n = 0, len(body)
    while i < n:
        m = re.compile(r"\s*,?\s*([A-Za-z][\w-]*)\s*=\s*").match(body, i)
        if not m:
            i += 1
            continue
        name, i = m.group(1).lower(), m.end()
        if i >= n:
            break
        if body[i] == "{":
            depth, j = 1, i + 1
            while j < n and depth:
                depth += 1 if body[j] == "{" else (-1 if body[j] == "}" else 0)
                j += 1
            raw, i = body[i + 1:j - 1], j
        elif body[i] == '"':
            j = i + 1
            while j < n and body[j] != '"':
                j += 1
            raw, i = body[i + 1:j], j + 1
        else:
            m2 = re.compile(r"[^,\n}]*").match(body, i)
            raw, i = (m2.group(0) if m2 else ""), (m2.end() if m2 else i + 1)
        val = re.sub(r"[{}]", "", raw)
        val = val.replace("\\&", "&").replace("\\%", "%").replace("\\_", "_")
        fields[name] = " ".join(val.split())
    return fields


def parse_bibtex(text_: str) -> list[dict]:
    """BibTeX entries: title, abstract, doi, year, author ("and" separated), journal or
    booktitle, pmid, url."""
    out = []
    for m in re.finditer(r"@(\w+)\s*\{", text_):
        kind = m.group(1).lower()
        depth, i = 1, m.end()
        while i < len(text_) and depth:
            depth += 1 if text_[i] == "{" else (-1 if text_[i] == "}" else 0)
            i += 1
        if kind in ("comment", "preamble", "string"):
            continue
        body = text_[m.end():i - 1]
        body = body.split(",", 1)[1] if "," in body else ""
        f = _bib_fields(body)
        authors = "; ".join(a.strip() for a in re.split(r"\s+and\s+", f.get("author", "")) if a.strip())
        rec = make_record(f.get("title"), f.get("abstract"), f.get("doi"), f.get("pmid") or f.get("pubmed"),
                          f.get("year") or f.get("date"), authors,
                          f.get("journal") or f.get("journaltitle") or f.get("booktitle"), f.get("url"))
        if rec:
            note = screening_note_of(list(f.values()))       # Rayyan writes its block in `note`
            if note:
                rec["notes"] = note
            out.append(rec)
    return out


def parse_nbib(text_: str) -> list[dict]:
    """PubMed's MEDLINE/nbib format: `TAG - value` lines, continuation lines indented by
    six spaces, records separated by a blank line. PMID, TI, AB, DP (year), AU, JT, and
    the DOI in an AID or LID line ending with [doi]."""
    recs: list[dict[str, list[str]]] = []
    cur: dict[str, list[str]] = {}
    last: str | None = None
    for line in text_.splitlines():
        if not line.strip():
            if cur:
                recs.append(cur)
            cur, last = {}, None
            continue
        m = re.match(r"^([A-Z]{1,4})\s*- (.*)$", line)
        if m:
            tag, val = m.group(1), m.group(2).strip()
            cur.setdefault(tag, []).append(val)
            last = tag
        elif line.startswith("      ") and last and cur.get(last):
            cur[last][-1] = (cur[last][-1] + " " + line.strip()).strip()
    if cur:
        recs.append(cur)
    out = []
    for r in recs:
        doi = next((v[:-6].strip() for v in (r.get("AID") or []) + (r.get("LID") or [])
                    if v.lower().endswith("[doi]")), None)
        rec = make_record(" ".join(r.get("TI") or []), " ".join(r.get("AB") or []), doi,
                          (r.get("PMID") or [None])[0], (r.get("DP") or [None])[0],
                          ", ".join(r.get("AU") or r.get("FAU") or []), (r.get("JT") or r.get("TA") or [None])[0])
        if rec:
            out.append(rec)
    return out


#: Column names a table may use for each field, lower case, punctuation and spaces folded.
TABLE_COLUMNS = {
    "title": ("title", "articletitle", "documenttitle", "ti", "primarytitle"),
    "abstract": ("abstract", "abstractnote", "ab", "summary"),
    "doi": ("doi", "digitalobjectidentifier"),
    "pmid": ("pmid", "pubmedid", "pubmed", "pmcid"),
    "year": ("year", "publicationyear", "pubyear", "py", "date", "publicationdate"),
    "authors": ("authors", "author", "authornames", "au", "creator"),
    "journal": ("journal", "sourcetitle", "publicationtitle", "journalbook", "journaltitle", "venue"),
    "url": ("url", "link", "urls"),
}


def _fold_name(name: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def map_columns(header: list) -> dict[str, Any]:
    """Which column of the table carries each field: the first header that matches a
    known name, by folded comparison."""
    folded = [(_fold_name(h), h) for h in header]
    out: dict[str, Any] = {}
    for field, names in TABLE_COLUMNS.items():
        for fname, h in folded:
            if fname in names and field not in out:
                out[field] = h
    return out


def parse_table_rows(rows: list[dict], header: list) -> list[dict]:
    cols = map_columns(header)
    if "title" not in cols:
        raise ValueError("no title column (expected a header such as Title, Abstract, DOI, PMID, Year)")
    out = []
    for r in rows:
        rec = make_record(r.get(cols["title"]), r.get(cols.get("abstract")), r.get(cols.get("doi")),
                          r.get(cols.get("pmid")), r.get(cols.get("year")), r.get(cols.get("authors")),
                          r.get(cols.get("journal")), r.get(cols.get("url")))
        if rec:
            out.append(rec)
    return out


def parse_csv(data: bytes) -> list[dict]:
    """A CSV or TSV table, the delimiter read from the header line."""
    text_ = _decode(data)
    first = text_.splitlines()[0] if text_.strip() else ""
    delim = max(",;\t|", key=first.count) if first else ","
    reader = csv.DictReader(io.StringIO(text_), delimiter=delim)
    try:
        rows = [{k: v for k, v in r.items() if k is not None} for r in reader]
    except csv.Error as e:                                   # a cell past the limit, a NUL byte
        raise ValueError(f"CSV unreadable: {e}") from None
    return parse_table_rows(rows, list(reader.fieldnames or []))


#: What the parts of an uploaded Office file (.xlsx, .docx) may hold once unzipped, by
#: default: a table of a few thousand records is tens of megabytes of XML, and a file built
#: to expand into gigabytes is refused before a reader holds it in memory. The extraction
#: template and the codebook annex pass a lower bound of their own.
OFFICE_MAX_UNZIPPED = 200_000_000
OFFICE_MAX_PARTS = 2000
_DTD = re.compile(rb"<!(?:DOCTYPE|ENTITY)", re.I)


def check_office_archive(data: bytes, refusal: Exception, max_unzipped: int | None = None,
                         max_parts: int | None = None) -> None:
    """Raise `refusal` for an Office file that is not a sane zip of XML parts: not a zip, too
    many parts, too large once unzipped, or an XML part that declares a DOCTYPE or entities (an
    Office file never does; an entity is how an XML file is made to expand). Every reader of an
    uploaded .xlsx or .docx calls it first. The sizes are those the archive declares, which
    `zipfile`, and so openpyxl and pandas, never read past. The bounds default to
    OFFICE_MAX_UNZIPPED and OFFICE_MAX_PARTS."""
    import zipfile
    max_unzipped = OFFICE_MAX_UNZIPPED if max_unzipped is None else max_unzipped
    max_parts = OFFICE_MAX_PARTS if max_parts is None else max_parts
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise refusal from None
    with z:
        infos = z.infolist()
        if len(infos) > max_parts or sum(i.file_size for i in infos) > max_unzipped:
            raise refusal
        for i in infos:
            if i.filename.lower().endswith((".xml", ".rels", ".vml")):
                with z.open(i) as fh:
                    if _DTD.search(fh.read(4096)):
                        raise refusal


def parse_xlsx(data: bytes) -> list[dict]:
    import pandas as pd
    check_office_archive(data, ValueError(
        f"not an Excel workbook LiteRev can read, or larger than {OFFICE_MAX_UNZIPPED // 1_000_000} MB "
        "once unzipped: save it again as .xlsx, or as .csv"))
    df = pd.read_excel(io.BytesIO(data), dtype=str)
    df = df.where(df.notna(), None)
    return parse_table_rows(df.to_dict(orient="records"), [str(c) for c in df.columns])


# ── Pure: what a PDF's first pages say ────────────────────────────────────────
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>()\[\]]+)", re.I)
_PMID_RE = re.compile(r"\bPMID:?\s*(\d{6,9})\b", re.I)
_YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")
#: A line of a first page that is not a title: a running head, a licence, an address.
_NOT_A_TITLE = re.compile(
    r"(doi|©|\(c\)|copyright|received|accepted|published|available online|www\.|https?:|issn|"
    r"e-?mail|corresponding author|citation:|cite this|open access|creative commons|licen[cs]e|"
    r"volume|\bvol\.|journal of|all rights reserved|downloaded from|elsevier|springer|wiley|"
    r"preprint|peer.?review|research article|original article|review article|short communication|"
    r"^\d+$|@)", re.I)
_ABSTRACT_END = re.compile(r"\n\s*(key ?words?|introduction|background|1\.?\s+introduction|1\.?\s+background|"
                           r"citation|©|copyright)\b", re.I)
#: A digit stuck to the end of a name, as an affiliation marker: "Rossi1, Bianchi2". It
#: never matches a subtype inside a title ("H5N8", "H7N9"), whose digits follow a capital.
_AFFILIATION_MARK = re.compile(r"[a-z]\d(?=[,;\s]|$)")


def _looks_like_title_line(line: str) -> bool:
    """A line that can belong to a title: no running-head words, mostly letters."""
    if not line or _NOT_A_TITLE.search(line):
        return False
    ok = sum(c.isalpha() or c in " -,:;'()" for c in line)
    return ok / max(1, len(line)) >= 0.75


def _looks_like_authors(line: str) -> bool:
    """An author line: affiliation digits on the names, or three or more short pieces
    separated by commas ("Maria Rossi, Luca Bianchi, Anna Verdi")."""
    if _AFFILIATION_MARK.search(line):
        return True
    parts = [p.strip() for p in line.split(",") if p.strip()]
    return len(parts) >= 3 and all(len(p.split()) <= 4 for p in parts)


def guess_pdf_metadata(text_: str) -> dict[str, Any]:
    """Title, abstract, DOI, PMID and year read from the text of a PDF's first pages.

    Heuristics, and said as such: the title is the first group of 4 to 60 words that
    looks like one, where a group ends at a blank line, a running head, an author line or
    a finished sentence (pdftotext does not always leave a blank line between the blocks
    of a page, so grouping cannot rely on them); the abstract is what follows the word
    "Abstract" up to the keywords or the introduction, else the first long paragraph; the
    year is the most frequent plausible year of the first page, the latest on a tie. A
    DOI, when the page carries one, lets Crossref replace the guesses."""
    lines = [ln.strip() for ln in (text_ or "").splitlines()]
    blocks: list[tuple[int, list[str]]] = []
    cur: list[str] = []
    start = 0
    for i, ln in enumerate(lines):
        keep = bool(ln) and _looks_like_title_line(ln) and not (cur and _looks_like_authors(ln))
        if not keep:
            if cur:
                blocks.append((start, cur))
                cur = []
            continue
        if not cur:
            start = i
        cur.append(ln)
        if ln.endswith((".", ":", "?", "!")):            # a finished sentence ends the group
            blocks.append((start, cur))
            cur = []
    if cur:
        blocks.append((start, cur))
    title, title_end = None, None
    for first, b in blocks[:25]:
        joined = " ".join(b)
        words = joined.split()
        if not 4 <= len(words) <= 60 or len(joined) > 400:
            continue
        if _NOT_A_TITLE.search(joined):
            continue
        if sum(c.isalpha() or c in " -,:;'()" for c in joined) / max(1, len(joined)) < 0.75:
            continue
        title, title_end = joined.rstrip(" .;,"), first + len(b)
        break
    abstract = None
    m = re.search(r"\babstract\b[:.\s]*", text_ or "", re.I)
    if m:
        rest = (text_ or "")[m.end():]
        end = _ABSTRACT_END.search(rest)
        cand = " ".join((rest[:end.start()] if end else rest[:3000]).split())
        if len(cand) >= 150:
            abstract = cand[:4000]
    if abstract is None:
        after = title_end or 0
        for _first, b in [bl for bl in blocks if bl[0] >= after][:12]:
            joined = " ".join(b)
            if len(joined) >= 400 and not _NOT_A_TITLE.search(joined[:80]):
                abstract = joined[:4000]
                break
    first_page = (text_ or "")[:6000]
    doi = None
    md = _DOI_RE.search(first_page) or _DOI_RE.search(text_ or "")
    if md:
        doi = _normalize_doi(md.group(1).rstrip(".,;:"))
    mp = _PMID_RE.search(text_ or "")
    years = Counter(int(y) for y in _YEAR_RE.findall(first_page))
    year = None
    if years:
        top = max(years.values())
        year = max(y for y, n in years.items() if n == top)
    return {"title": title, "abstract": abstract, "doi": doi, "pmid": mp.group(1) if mp else None, "year": year}


# ── Reading a PDF, asking Crossref ────────────────────────────────────────────
class PdfReaderMissing(RuntimeError):
    """Neither pdftotext nor pypdf is available on this server."""


def pdf_text(data: bytes, first_pages: int | None = None) -> str:
    """The text of a PDF: pdftotext (poppler), else pypdf when installed. Raises
    PdfReaderMissing when neither can run, ValueError when the file cannot be read."""
    pages = pdf_pages(data)
    return sanitize_db_text("\n\n".join(pages[:first_pages] if first_pages else pages)) or ""


def pdf_text_and_head(data: bytes, head_pages: int = PDF_METADATA_PAGES) -> tuple[str, str]:
    """The whole text of a PDF and that of its first `head_pages` pages, from ONE pass of
    the reader: a large PDF was read twice, whole then its first pages (audit A4-35)."""
    pages = pdf_pages(data)
    return (sanitize_db_text("\n\n".join(pages)) or "",
            sanitize_db_text("\n\n".join(pages[:head_pages])) or "")


def pdf_pages(data: bytes) -> list[str]:
    """The text of each page of a PDF: pdftotext (poppler), which ends each page with a form
    feed, else pypdf when installed. Raises PdfReaderMissing when neither can run,
    ValueError when the file cannot be read. Unsanitized: the form feeds are control
    characters `sanitize_db_text` would take, so the pages are split first."""
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        f.write(data)
        path = f.name
    try:
        try:
            res = subprocess.run(["pdftotext", path, "-"], capture_output=True, text=True,
                                 timeout=PDF_TIMEOUT_S)
        except FileNotFoundError:
            res = None
        if res is not None:
            if res.returncode != 0:
                raise ValueError((res.stderr or "pdftotext failed").strip()[:200])
            pages = (res.stdout or "").split("\f")
            if pages and not pages[-1].strip():
                pages.pop()                                  # after the last page's form feed
            return pages
        try:
            from pypdf import PdfReader
        except ImportError as e:
            raise PdfReaderMissing("pdftotext (poppler-utils) and pypdf are both missing") from e
        return [(p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages]
    except subprocess.TimeoutExpired as e:
        raise ValueError(f"pdftotext took more than {PDF_TIMEOUT_S} s") from e
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


class SourceRateLimited(RuntimeError):
    """A source answered 429: the work stops there and says so, instead of insisting."""


def crossref_by_doi(doi: str, strict_429: bool = False) -> dict[str, Any] | None:
    """The record Crossref holds for a DOI: title, abstract (JATS tags removed), year,
    authors, journal. None when Crossref does not answer or does not know it; with
    `strict_429`, a 429 raises `SourceRateLimited` so that a batch stops instead of
    knocking again for every record."""
    import requests
    from urllib.parse import quote
    try:
        r = requests.get(f"https://api.crossref.org/works/{quote(doi, safe='')}",
                         headers={"User-Agent": USER_AGENT}, timeout=CROSSREF_TIMEOUT_S)
        if r.status_code == 429 and strict_429:
            raise SourceRateLimited("Crossref: 429")
        if r.status_code != 200:
            return None
        m = r.json().get("message") or {}
    except SourceRateLimited:
        raise
    except Exception as e:                                   # noqa: BLE001 - never fatal
        logger.info(f"crossref_by_doi {doi}: {e}")
        return None
    year = None
    for key in ("issued", "published-print", "published-online", "created"):
        parts = ((m.get(key) or {}).get("date-parts") or [[None]])[0]
        if parts and parts[0]:
            year = int(parts[0])
            break
    abstract = re.sub(r"<[^>]+>", " ", m.get("abstract") or "")
    return {
        "title": _clean((m.get("title") or [None])[0]),
        "abstract": _clean(abstract),
        "year": year,
        "authors": ", ".join(_clean(f"{a.get('family', '')} {a.get('given', '')}") or ""
                             for a in (m.get("author") or [])[:30]) or None,
        "journal": _clean((m.get("container-title") or [None])[0]),
    }


def records_from_pdf(data: bytes) -> list[dict]:
    """The one record of a PDF: its metadata guessed from the first pages, completed from
    Crossref when a DOI was found, and its whole text as full text."""
    full, head = pdf_text_and_head(data)
    guess = guess_pdf_metadata(head if len(full) > 20000 else full)
    meta = dict(guess)
    meta["crossref"] = False
    if guess.get("doi"):
        found = crossref_by_doi(guess["doi"])
        if found and found.get("title"):
            meta.update({k: v for k, v in found.items() if v})
            meta["crossref"] = True
    if not meta.get("title"):
        return []
    # No abstract recognised, none invented: the first 1,500 characters of the text (title
    # block, authors, affiliations) used to stand in for it, and were scored and shown as
    # the abstract (audit A4-36). The whole text is kept as full text either way.
    rec = make_record(meta["title"], meta.get("abstract"), meta.get("doi"), meta.get("pmid"), meta.get("year"),
                      meta.get("authors"), meta.get("journal"), None, fulltext=full if len(full) > 500 else None)
    if rec:
        rec["metadata_from"] = "crossref" if meta["crossref"] else "text"
    return [rec] if rec else []


def records_from_file(kind: str, data: bytes) -> list[dict]:
    if kind == "pdf":
        return records_from_pdf(data)
    if kind == "ris":
        return parse_ris(_decode(data))
    if kind == "bibtex":
        return parse_bibtex(_decode(data))
    if kind == "nbib":
        return parse_nbib(_decode(data))
    if kind == "csv":
        return parse_csv(data)
    if kind == "xlsx":
        return parse_xlsx(data)
    raise ValueError(f"unsupported kind {kind}")


# ── Into the scenario ─────────────────────────────────────────────────────────
def add_records(scenario_id: str, records: list[dict], filename: str, include: bool,
                by: str | None = None) -> list[dict]:
    """Ingest each record (one row per work), link it to the scenario, remember the
    addition, include it by hand when asked, keep a PDF's text. Returns one report per
    record. What the records did to the relevant subset is marked once, after the loop, the
    strongest of them (`corpus_change`: one upsert per record before, audit A4-34). `by`:
    who adds (WP-39, `core.actor_of`), the author of each inclusion by hand."""
    digest = hashlib.sha1(f"{scenario_id}|{filename}".encode()).hexdigest()[:12]
    out = []
    change = CORPUS_KEPT
    try:
        for i, rec in enumerate(records):
            change = max(change, _add_one_record(scenario_id, rec, i, digest, filename, include, out,
                                                 by=by))
    finally:
        if change:
            with engine.begin() as c:
                mark_corpus_change(c, scenario_id, change)
    return out


def _add_one_record(scenario_id: str, rec: dict, i: int, digest: str, filename: str,
                    include: bool, out: list, by: str | None = None) -> int:
    """One record of `add_records`, its report appended to `out`. Returns what its link or
    its inclusion did to the relevant subset (`corpus_change`): moved it (`in_gate_sql`),
    or only reordered it (a paper already above the threshold, included by hand, leads the
    relevance order)."""
    change = CORPUS_KEPT
    pmid, doi = rec.get("pmid"), rec.get("doi")
    ext_id = f"pmid:{pmid}" if pmid else (doi if doi else f"upload:{digest}:{i}")
    # The PMID or the DOI finds the paper when the library holds it. A paper it does not hold
    # enters under an upload id of its own, `source = 'upload'`: a record nobody checked does
    # not take the `pmid:` id that a later PubMed search would merge into. Nor does a record
    # write on a row another scenario links: that text is read by other reviews
    # (`shared_text_of`, `linked_to_another_scenario`).
    try:
        doc_id, is_new = _ingest_doc_direct(
            source="upload", title=rec["title"], abstract=rec.get("abstract"), year=rec.get("year"),
            url=rec.get("url"), external_id=ext_id, doi=doi, authors=rec.get("authors"),
            journal=rec.get("journal"), insert_external_id=f"upload:{digest}:{i}",
            shared_text_of=scenario_id)
    except Exception as e:                                   # noqa: BLE001 - one record, said
        logger.warning(f"add_records {scenario_id}: {e}")
        out.append({"title": rec["title"], "status": "failed", "error": str(e)[:200], "file": filename})
        return CORPUS_KEPT
    if doc_id is None:
        out.append({"title": rec["title"], "status": "failed", "error": "not ingested", "file": filename})
        return CORPUS_KEPT
    included, kept_decision, fulltext_stored = False, False, False
    # The library's row is another review's too: what this record brings (its abstract, its
    # full text) is not written on it, and the report says so.
    shared = (not is_new and bool(rec.get("abstract") or rec.get("fulltext"))
              and linked_to_another_scenario(doc_id, scenario_id))
    with engine.begin() as c:
        # A link made without a score stays outside the gate, unless the threshold is zero:
        # the gate says whether it moved the relevant subset (`in_gate_sql`).
        _link = c.execute(text(f"""
            INSERT INTO article_scenarios AS ars (document_id, scenario_id, similarity_score)
            VALUES (:d, :s, NULL)
            ON CONFLICT (document_id, scenario_id) DO NOTHING
            RETURNING ars.document_id, {in_gate_sql('ars')} AS inside
        """), {"d": doc_id, "s": scenario_id}).first()
        linked = _link[0] if _link is not None else None
        change = corpus_change(_link is not None and _link[1])
        c.execute(text("""
            INSERT INTO scenario_additions (scenario_id, document_id, filename)
            VALUES (:s, :d, :f)
            ON CONFLICT (scenario_id, document_id) DO UPDATE
                SET filename = EXCLUDED.filename, added_at = NOW()
        """), {"s": scenario_id, "d": doc_id, "f": filename[:200]})
        if include:
            status = c.execute(text("SELECT screening_status FROM article_scenarios "
                                    "WHERE scenario_id = :s AND document_id = :d"),
                               {"s": scenario_id, "d": doc_id}).scalar()
            if status in ("included", "excluded"):
                kept_decision = True
            else:
                decision_origin(c, "added")
                change = max(change, _write_ars_screening(c, scenario_id, doc_id, "included", None,
                                                          f"Added by hand from {filename[:120]}",
                                                          mark_moved=False, by=by))
                included = True
    if rec.get("fulltext") and not shared:
        try:
            # A text HELD is a stored chunk (`has_fulltext_chunk`), never the `has_fulltext`
            # flag, which a link found by Unpaywall set with no text behind it: such an
            # article refused the reviewer's own file.
            with engine.connect() as c:
                has_ft = c.execute(text("SELECT has_fulltext_chunk FROM literature_document WHERE id = :d"),
                                   {"d": doc_id}).scalar()
            if is_new or not has_ft:
                chunks = _chunk_text_ft(rec["fulltext"])
                if chunks:
                    # A reviewer's own file is never refused as a landing page: the check
                    # that guards the downloads is only logged here (api/fulltext_check.py).
                    from .fulltext_check import fulltext_verdict
                    _ok, _why, _signals = fulltext_verdict(rec["fulltext"], rec.get("title"),
                                                           rec.get("abstract"), "upload")
                    if not _ok:
                        logger.info(f"add_records {scenario_id}: the full text of {doc_id} reads as "
                                    f"{_why} ({_signals}); kept, a reviewer added it")
                    _insert_fulltext_chunks_ft(doc_id, chunks, "upload", open_access=None)
                    fulltext_stored = True
        except Exception as e:                               # noqa: BLE001 - the record is in
            logger.warning(f"add_records {scenario_id} full text of {doc_id}: {e}")
    out.append({"id": int(doc_id), "title": rec["title"], "year": rec.get("year"), "doi": doi, "pmid": pmid,
                "status": "added" if linked is not None else "already_in_corpus",
                "new_document": bool(is_new), "included": included, "kept_decision": kept_decision,
                "fulltext_stored": fulltext_stored, "metadata_from": rec.get("metadata_from"),
                "shared_text_kept": shared, "file": filename})
    return change


def _process_one_file(scenario_id: str, name: str, data: bytes, include: bool,
                      by: str | None = None, source: dict[str, Any] | None = None) -> tuple[dict, list[dict]]:
    """One uploaded file read and its records added: its report and the reports of its
    records."""
    kind = detect_kind(name, data[:4096])
    rep: dict[str, Any] = {"name": name, "kind": kind, "records": 0, "added": 0, "already_in_corpus": 0,
                           "skipped": 0, "error": None}
    if kind is None:
        rep["error"] = "format not recognised (PDF, RIS, BibTeX, nbib, CSV, Excel .xlsx)"
        return rep, []
    try:
        records = records_from_file(kind, data)
    except PdfReaderMissing as e:
        raise HTTPException(status_code=503, detail=say(f"PDF reading is not available on this server: {e}",
                                                        f"La lecture des PDF n'est pas disponible sur ce serveur : {e}")) from e
    except Exception as e:                                   # noqa: BLE001 - one file, said
        rep["error"] = f"could not be read: {str(e)[:200]}"
        return rep, []
    if len(records) > MAX_RECORDS_PER_FILE:
        rep["error"] = f"{len(records)} records: at most {MAX_RECORDS_PER_FILE} per file"
        return rep, []
    rep["records"] = len(records)
    if not records:
        rep["skipped"] = 1 if kind == "pdf" else 0
        rep["error"] = "no record with a title found" if kind != "pdf" else "no title could be read from the text"
        return rep, []
    done = add_records(scenario_id, records, name, include, by=by)
    rep["added"] = sum(1 for d in done if d["status"] == "added")
    rep["already_in_corpus"] = sum(1 for d in done if d["status"] == "already_in_corpus")
    rep["skipped"] = sum(1 for d in done if d["status"] == "failed")
    # Every record of the file failed: the file as a whole failed, and it says so. Without
    # this the report read "0 added" with no error at all, and the reason stayed in the log:
    # a reviewer saw a file that had been accepted and had added nothing.
    if rep["records"] and not rep["added"] and not rep["already_in_corpus"] and not rep["error"]:
        why = next((str(d.get("error")) for d in done if d["status"] == "failed" and d.get("error")), "")
        rep["error"] = (f"no record of this file could be added ({why[:160]})" if why
                        else "no record of this file could be added")
    if kind != "pdf" or source:                              # a reference file is an import; a PDF, one paper
        rep["import_id"] = record_import(scenario_id, name, source, done, by)
    return rep, done


def _upload_summary(scenario_id: str, include: bool, reports: list[dict], articles: list[dict]) -> dict[str, Any]:
    """The totals of an upload, the scoring of its new links started, the queue taught."""
    totals = {
        "records": sum(r["records"] for r in reports),
        "added": sum(r["added"] for r in reports),
        "new_documents": sum(1 for a in articles if a.get("new_document")),
        "already_in_corpus": sum(r["already_in_corpus"] for r in reports),
        "skipped": sum(r["skipped"] for r in reports),
        "included": sum(1 for a in articles if a.get("included")),
        "kept_decision": sum(1 for a in articles if a.get("kept_decision")),
        "fulltext_stored": sum(1 for a in articles if a.get("fulltext_stored")),
        "shared_text_kept": sum(1 for a in articles if a.get("shared_text_kept")),
        # A file that failed: one unreadable (no record at all) or one whose every record was
        # refused. Both add nothing, so both are counted here and shown as failed.
        "files_failed": sum(1 for r in reports if r["error"] and not r["added"] and not r["already_in_corpus"]),
    }
    scoring_started = False
    if totals["added"] or totals["already_in_corpus"]:
        try:
            scoring_started = bool(score_new_links(scenario_id))
        except Exception as e:                               # noqa: BLE001 - the articles are in
            logger.warning(f"upload {scenario_id}: scoring not started ({e})")
    if totals["included"]:
        schedule_retrain(scenario_id)
    return {"scenario_id": scenario_id, "include": include, "files": reports, "totals": totals,
            "scoring_started": scoring_started, "articles": articles}


@app.post("/user-scenarios/{scenario_id}/articles/upload")
async def upload_scenario_articles(
    scenario_id: str,
    files: list[UploadFile] = File(...),
    include: bool = False,
    origin: str | None = Form(None),
    source_name: str | None = Form(None),
    platform: str | None = Form(None),
    searched_on: str | None = Form(None),
    strategy: str | None = Form(None),
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Add outside papers to a scenario's corpus from uploaded files: PDFs, or reference
    files (RIS, BibTeX, PubMed nbib, CSV or Excel with title, abstract, DOI, PMID and year
    columns). Each record joins the library (one row per work), the corpus, and is
    remembered as added by hand so that a later search keeps it; `include=true` also marks
    it as included by hand. The cosine scoring of the new links starts at once. The
    scenario's own filters (years, preprints) are not applied: a paper added by hand is
    wanted as it is."""
    _get_user_scenario_or_404(scenario_id)
    # Where the files come from, when it is said (`origin` database or other): PRISMA's identification.
    source = None
    if origin:
        try:
            source = checked_import_source(ImportSourceIn(
                origin=origin, name=source_name, platform=platform, searched_on=searched_on or None, strategy=strategy))
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=say("The date or a field of the import is not readable.",
                                                            "La date ou un champ de l'import est illisible.")) from e
    if not files:
        raise HTTPException(status_code=422, detail=say("No file", "Aucun fichier"))
    if len(files) > MAX_FILES:
        raise HTTPException(status_code=422, detail=say(f"At most {MAX_FILES} files per upload",
                                                        f"Au plus {MAX_FILES} fichiers par envoi"))
    # Every size is checked before anything is read or added: the multipart parser has
    # already spooled each file (to disk past a megabyte), and its size is known there.
    for f in files:
        if _upload_size(f) > MAX_FILE_BYTES:
            raise HTTPException(status_code=413,
                                detail=say(f"{f.filename}: larger than {MAX_FILE_BYTES // (1024 * 1024)} MB",
                                           f"{f.filename} : plus de {MAX_FILE_BYTES // (1024 * 1024)} Mo"))
    # Then ONE file in memory at a time: read, processed, released. All fifty were read
    # first, up to 1.5 GB held by one request (audit A4-35).
    reports: list[dict] = []
    articles: list[dict] = []
    for f in files:
        data = await f.read(MAX_FILE_BYTES + 1)
        name = os.path.basename(f.filename or "upload")
        rep, done = await run_in_threadpool(_process_one_file, scenario_id, name, data, include,
                                            actor_of(request), source)
        del data
        await f.close()
        reports.append(rep)
        articles.extend(done)
    return await run_in_threadpool(_upload_summary, scenario_id, include, reports, articles)


def _upload_size(f: UploadFile) -> int:
    """The size of an uploaded file, without reading it into memory."""
    if getattr(f, "size", None) is not None:
        return int(f.size)
    try:
        pos = f.file.tell()
        f.file.seek(0, os.SEEK_END)
        size = f.file.tell()
        f.file.seek(pos)
        return int(size)
    except Exception:                                        # noqa: BLE001 - an unseekable stream
        return 0


@app.get("/user-scenarios/{scenario_id}/articles/added")
def list_scenario_additions(scenario_id: str, limit: int = 500) -> dict[str, Any]:
    """The papers added by hand to this scenario, newest first, with the file each came
    from and its screening status."""
    _get_user_scenario_or_404(scenario_id)
    limit = max(1, min(int(limit), 5000))
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT sa.document_id AS id, d.title, d.year, d.doi, d.pmid, sa.filename, sa.added_at,
                   ars.screening_status, ars.similarity_score,
                   (ars.document_id IS NOT NULL) AS in_corpus
            FROM scenario_additions sa
            LEFT JOIN literature_document d ON d.id = sa.document_id
            LEFT JOIN article_scenarios ars ON ars.document_id = sa.document_id AND ars.scenario_id = sa.scenario_id
            WHERE sa.scenario_id = :s
            ORDER BY sa.added_at DESC, sa.document_id DESC
            LIMIT :n
        """), {"s": scenario_id, "n": limit}).mappings().all()
        total = int(c.execute(text("SELECT COUNT(*) FROM scenario_additions WHERE scenario_id = :s"),
                              {"s": scenario_id}).scalar() or 0)
    return {"scenario_id": scenario_id, "total": total,
            "articles": [{**dict(r), "added_at": r["added_at"].isoformat() if r["added_at"] else None} for r in rows]}


# ── Les notices sans résumé : aller le chercher plutôt que les juger sur le titre ──────
# Une recherche fédérée ramène des notices que leur base rend sans résumé : 402 des 8 164
# articles d'une revue HPAI, 4 182 sur une autre. Elles ne peuvent pas être scorées (le
# score lit le titre et le résumé), donc elles attendent un relecteur qui les juge sur
# leur seul titre. Or le résumé existe souvent ailleurs : 222 de ces 402 portent un DOI,
# et Crossref ou OpenAlex le connaissent. Les chercher transforme du bruit en preuve.
#: Un job par scénario, en mémoire, comme les autres travaux de fond.
_abstract_jobs: dict[str, dict[str, Any]] = {}
register_job_registry("abstracts", _abstract_jobs)
#: Pause entre deux appels, pour rester poli avec des API publiques et gratuites.
ABSTRACT_FETCH_PAUSE_S = 0.2
#: Les notices par PAGE de travail : Crossref une par une, puis UN appel OpenAlex pour ce
#: qui manque encore (`filter=doi:a|b|c`), et non un appel par notice. Le budget quotidien
#: d'OpenAlex est partagé par tout le serveur, et ce travail le dépensait une notice à la
#: fois, sans borne, jusqu'au bout de la liste (audit A4-37).
ABSTRACT_FETCH_PAGE = 50


def abstract_from_inverted_index(inv) -> str | None:
    """Le résumé qu'OpenAlex sert en index inversé, remis dans l'ordre. PUR."""
    if not isinstance(inv, dict) or not inv:
        return None
    words: dict[int, str] = {}
    for w, positions in inv.items():
        for pos in (positions or []):
            try:
                words[int(pos)] = str(w)
            except (TypeError, ValueError):
                continue
    return _clean(" ".join(words[i] for i in sorted(words))) or None


def _openalex_abstracts_by_dois(dois: list[str]) -> dict[str, str]:
    """Les résumés qu'OpenAlex garde pour ces DOI (ABSTRACT_FETCH_PAGE au plus), par DOI en
    minuscules, en UN appel. Lève `SourceRateLimited` sur un 429 ; {} sur toute autre
    défaillance. Un DOI qui porte un séparateur de filtre (`,` ou `|`) n'est pas demandé."""
    import requests
    from .sources import openalex_params
    _dois = sorted({d.strip().lower() for d in (dois or []) if d and d.strip()
                    and "," not in d and "|" not in d})
    if not _dois:
        return {}
    try:
        r = requests.get("https://api.openalex.org/works",
                         params=openalex_params({"filter": "doi:" + "|".join(_dois),
                                                 "select": "doi,abstract_inverted_index",
                                                 "per-page": max(1, min(200, len(_dois)))}),
                         headers={"User-Agent": USER_AGENT}, timeout=30)
    except Exception as e:                                   # noqa: BLE001 - jamais fatal
        from .core import redact_keys
        logger.info(f"openalex abstracts: {redact_keys(str(e))}")
        return {}
    if r.status_code == 429:
        raise SourceRateLimited("OpenAlex: 429")
    if r.status_code != 200:
        return {}
    out: dict[str, str] = {}
    try:
        results = (r.json() or {}).get("results") or []
    except ValueError:
        return {}
    for w in results:
        _doi = str((w or {}).get("doi") or "").strip().lower()
        _doi = _doi.replace("https://doi.org/", "").replace("http://doi.org/", "")
        _abs = abstract_from_inverted_index((w or {}).get("abstract_inverted_index"))
        if _doi and _abs:
            out[_doi] = _abs
    return out


def _articles_missing_an_abstract(scenario_id: str) -> list[dict[str, Any]]:
    """Les articles de ce scénario sans résumé exploitable ET avec un DOI : les seuls
    qu'on puisse aller compléter."""
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(f"""
            SELECT d.id, d.doi
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
              AND NOT {has_abstract_sql('d')}
              AND d.doi IS NOT NULL AND length(trim(d.doi)) > 5
            ORDER BY d.id
        """), {"sid": scenario_id}).mappings().all()]


def _after_abstracts_filled(scenario_id: str, ids: list[int]) -> list[int]:
    """Un résumé arrivé rend l'article scorable : son chunk titre+résumé est RÉÉCRIT, son
    vecteur effacé et le score de ses liens remis à NULL (`_refresh_title_abstract_chunks`,
    celui de la dédup et du backfill Europe PMC) ; un article qui n'avait aucun chunk en
    reçoit un (`_backfill_title_abstract_chunks`) ; le scoring automatique fait le reste.
    Le créateur seul était appelé : un article dont le chunk de titre existait déjà gardait
    ce chunk et son score de titre, et le résumé n'atteignait jamais le score (audit A4-32).
    Renvoie les documents dont le chunk a été réécrit."""
    changed: list[int] = []
    try:
        from .sources import _refresh_title_abstract_chunks
        with engine.begin() as conn:
            changed = list(_refresh_title_abstract_chunks(conn, ids))
    except Exception as e:                                   # noqa: BLE001 - jamais fatal
        logger.warning(f"refresh chunks after abstracts {scenario_id}: {e}")
    try:
        from .relevance import _backfill_title_abstract_chunks, _maybe_autorerank
        _backfill_title_abstract_chunks(scenario_id)
        _maybe_autorerank(scenario_id)
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"after abstracts {scenario_id}: {e}")
    return changed


def fetch_missing_abstracts(scenario_id: str, limit: int = 0) -> dict[str, Any]:
    """Compléter les résumés manquants depuis Crossref (une notice à la fois), puis OpenAlex
    (un appel par page de ABSTRACT_FETCH_PAGE notices). Renvoie le compte.

    Le travail avance par pages et n'insiste pas sur une source qui répond 429 (`stopped`).
    Un 429 d'OpenAlex ARRÊTE OpenAlex pour le reste du travail, au lieu d'insister jusqu'au
    bout de la liste sur le budget que tout le serveur partage (audit A4-37), mais Crossref,
    qui n'a pas ce budget, continue page par page : arrêter tout le travail laissait en
    tête de liste, à chaque relance du jour, les notices qu'OpenAlex n'avait pas pu
    servir, et chaque relance comblait moins que la précédente. Un 429 de Crossref arrête
    le travail. Les résumés que la page a déjà trouvés sont écrits AVANT l'arrêt : un 429
    jetait ceux que Crossref venait de rendre. Écrit UNIQUEMENT le résumé : rien d'autre de
    la notice n'est touché, et un article qui en reçoit un redevient scorable : son chunk
    est réécrit et son score remis à NULL (`_after_abstracts_filled`, audit A4-32)."""
    import time as _t
    rows = _articles_missing_an_abstract(scenario_id)
    if limit and limit > 0:
        rows = rows[:limit]
    job = _abstract_jobs.setdefault(scenario_id, {})
    job.update({"running": True, "candidates": len(rows), "done": 0, "filled": 0, "stopped": None,
                "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None})
    filled_ids: list[int] = []
    stopped: str | None = None
    openalex_off = False

    def _stop(e: SourceRateLimited) -> None:
        nonlocal stopped
        stopped = f"{stopped}, {e}" if stopped else str(e)
        job["stopped"] = stopped

    try:
        for _start in range(0, len(rows), ABSTRACT_FETCH_PAGE):
            page = rows[_start:_start + ABSTRACT_FETCH_PAGE]
            found: dict[int, str] = {}
            # La page a reçu toutes ses réponses : Crossref pour chaque notice, OpenAlex pour
            # ce qui manquait encore.
            answered = False
            crossref_stopped = False
            try:
                # Crossref d'abord, une notice à la fois : pas de budget partagé de ce côté.
                for r in page:
                    doi = (r.get("doi") or "").strip()
                    got = crossref_by_doi(doi, strict_429=True)
                    abstract = (got or {}).get("abstract") or None
                    if has_abstract(abstract):
                        found[int(r["id"])] = abstract
                    _t.sleep(ABSTRACT_FETCH_PAUSE_S)
            except SourceRateLimited as e:
                # L'arrêt est noté, la page écrite, puis le travail s'arrête : ce que Crossref
                # a déjà rendu n'est pas jeté avec la page.
                _stop(e)
                crossref_stopped = True
            if not crossref_stopped:
                # OpenAlex ensuite, UN appel pour ce qui manque encore dans la page, tant
                # qu'il n'a pas répondu 429.
                rest = [r for r in page if int(r["id"]) not in found]
                answered = not rest
                if rest and not openalex_off:
                    try:
                        by_doi = _openalex_abstracts_by_dois([(r.get("doi") or "") for r in rest])
                        answered = True
                    except SourceRateLimited as e:
                        _stop(e)
                        openalex_off = True
                        by_doi = {}
                        logger.warning(f"abstracts {scenario_id}: {e}, OpenAlex n'est plus appelé, "
                                       f"Crossref continue")
                    for r in rest:
                        abstract = by_doi.get((r.get("doi") or "").strip().lower())
                        if has_abstract(abstract):
                            found[int(r["id"])] = abstract
            for r in page:
                abstract = found.get(int(r["id"]))
                if abstract:
                    try:
                        with engine.begin() as conn:
                            n = conn.execute(text(f"""
                                UPDATE literature_document d SET abstract = :a
                                WHERE d.id = :id AND NOT {has_abstract_sql('d')}
                            """), {"a": abstract, "id": int(r["id"])}).rowcount
                        if n:
                            filled_ids.append(int(r["id"]))
                    except Exception as e:                   # noqa: BLE001
                        logger.warning(f"abstract write {r['id']}: {e}")
                # Une page à qui une source a manqué ne compte comme faites que les notices
                # qu'elle a comblées : les autres n'ont pas reçu toutes leurs réponses.
                if abstract or answered:
                    job["done"] = job.get("done", 0) + 1
                job["filled"] = len(filled_ids)
            if crossref_stopped:
                logger.warning(f"abstracts {scenario_id}: arrêt après {job.get('done', 0)} notices, "
                               f"{len(filled_ids)} résumés écrits, {stopped}")
                break
    except Exception as e:                                   # noqa: BLE001 - jamais fatal
        stopped = f"error: {e}"
        logger.warning(f"abstracts {scenario_id}: {e}")
    job["stopped"] = stopped
    if filled_ids:
        _after_abstracts_filled(scenario_id, filled_ids)
    job.update({"running": False, "finished_at": datetime.now(timezone.utc).isoformat()})
    return {"candidates": len(rows), "filled": len(filled_ids), "stopped": stopped,
            "scenario_id": scenario_id}


@app.get("/user-scenarios/{scenario_id}/abstracts/missing")
def get_missing_abstracts(scenario_id: str) -> dict[str, Any]:
    """Combien de notices sans résumé pourraient en recevoir un, et où en est la recherche."""
    rows = _articles_missing_an_abstract(scenario_id)
    job = dict(_abstract_jobs.get(scenario_id) or {})
    return {"scenario_id": scenario_id, "with_doi": len(rows), **job}


@app.post("/user-scenarios/{scenario_id}/abstracts/fetch")
def start_fetch_missing_abstracts(
    scenario_id: str,
    limit: int = 0,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Aller chercher les résumés manquants, en arrière-plan."""
    import threading
    job = _abstract_jobs.get(scenario_id)
    if job and job.get("running"):
        return {"status": "already_running", **job}
    rows = _articles_missing_an_abstract(scenario_id)
    if not rows:
        return {"status": "nothing_to_do", "candidates": 0}
    threading.Thread(target=fetch_missing_abstracts, args=(scenario_id, limit),
                     daemon=True, name=f"abstracts-{scenario_id}").start()
    return {"status": "started", "candidates": len(rows)}
