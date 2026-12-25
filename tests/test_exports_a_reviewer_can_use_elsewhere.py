"""The files a reviewer takes to another tool open there as they should (lot 7 of the reviewer
journey audit).

- PDFs: written in a Unicode face (DejaVu Sans), so "β", "≥" and "Łódź" come back as written
  (reporting_living-7); Helvetica only knew Latin-1.
- Authors: every author kept at ingestion (OpenAlex, Crossref and Europe PMC stopped at five),
  stored "Family, Given", and written so in RIS `AU` and BibTeX `author`; the rows stored
  before are split by the exporter, "Li X, Müller T" as two authors (reporting_living-8).
- CSV and RIS: the header on line 1, references only (reporting_living-9).
- The included studies have their own export, beside the relevant set, which says what it is
  (reporting_living-13).
- The coverage line speaks the interface's language, and the PRISMA file says "(no reason
  given)" in English (reporting_living-15).
"""
import io
import json

import pytest

pytest.importorskip("fastapi")

import main
from api import exports


# ── Authors ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("stored,names", [
    ("Li X, Müller T, Wang Y", ["Li X", "Müller T", "Wang Y"]),
    ("Smith J, de Souza M", ["Smith J", "de Souza M"]),
    ("de Souza A", ["de Souza A"]),
    ("O'Brien P", ["O'Brien P"]),
    ("Smith, John", ["Smith, John"]),
    ("Smith, John; Doe, Jane", ["Smith, John", "Doe, Jane"]),
    ("Rossi Maria; Bianchi Luca", ["Rossi Maria", "Bianchi Luca"]),
    ("", []),
])
def test_a_stored_list_splits_into_its_authors(stored, names):
    assert exports._author_names(stored) == names


@pytest.mark.parametrize("row,au", [
    ({"authors": "Li X, Müller T, Wang Y"}, ["Li, X", "Müller, T", "Wang, Y"]),
    ({"authors": "de Souza A"}, ["de Souza, A"]),
    ({"authors": "O'Brien P"}, ["O'Brien, P"]),
    # A PubMed or Crossref row stored before: family name first.
    ({"authors": "Rossi Maria; Bianchi Luca", "source": "pubmed"}, ["Rossi, Maria", "Bianchi, Luca"]),
    # An OpenAlex row stored before: its display names, given name first.
    ({"authors": "John Smith; Maria de Souza", "source": "openalex"}, ["Smith, John", "de Souza, Maria"]),
    # The form stored now, whatever the source.
    ({"authors": "Smith, John; Doe, Jane", "source": "openalex"}, ["Smith, John", "Doe, Jane"]),
    ({"authors": "WHO"}, ["WHO"]),
])
def test_ris_and_bibtex_write_family_comma_given(row, au):
    assert exports.ris_authors(row) == au
    r = {"id": 1, "title": "T", **row}
    ris = exports.to_ris(exports.export_rows([r]))
    assert [ln[6:] for ln in ris.split("\r\n") if ln.startswith("AU  - ")] == au
    assert f"author = {{{' and '.join(au)}}}" in exports.to_bibtex(exports.export_rows([r]))


def test_the_numbered_reference_keeps_family_name_first_without_the_comma():
    from api.report import format_reference
    ref = format_reference(1, {"id": 3, "title": "T", "authors": "Smith, John; Li X; Müller T"})
    assert ref.startswith("1. Smith John, Li X, Müller T.")


def test_every_author_is_kept_and_stored_family_comma_given_at_ingestion():
    from api.sources import parse_crossref, parse_europepmc, parse_openalex

    oa = parse_openalex({"results": [{
        "id": "https://openalex.org/W1", "title": "T", "publication_year": 2024,
        "authorships": [{"author": {"display_name": n}} for n in
                        ("John Smith", "Maria de Souza", "Xiaoming Li", "A B", "C D", "E F", "G H")]}]})
    assert oa[0]["authors"][:3] == ["Smith, John", "de Souza, Maria", "Li, Xiaoming"]
    assert len(oa[0]["authors"]) == 7                                     # it stopped at five

    cr = parse_crossref({"message": {"items": [{
        "DOI": "10.1/x", "title": ["T"],
        "author": [{"family": f"Fam{i}", "given": f"Giv{i}"} for i in range(7)]
        + [{"name": "WHO Collaborators"}]}]}})
    assert cr[0]["authors"] == [f"Fam{i}, Giv{i}" for i in range(7)] + ["WHO Collaborators"]

    listed = parse_europepmc({"resultList": {"result": [{
        "id": "1", "source": "MED", "pmid": "1", "title": "T", "pubYear": "2024",
        "authorString": "ignored",
        "authorList": {"author": [{"lastName": "de Souza", "firstName": "Ana"},
                                  {"lastName": "Li", "initials": "X"},
                                  {"collectiveName": "The CONSORTIUM"}] + [
                                  {"lastName": f"L{i}", "initials": "Q"} for i in range(5)]}}]}})
    assert listed[0]["authors"][:3] == ["de Souza, Ana", "Li, X", "The CONSORTIUM"]
    assert len(listed[0]["authors"]) == 8
    by_string = parse_europepmc({"resultList": {"result": [{
        "id": "2", "source": "MED", "pmid": "2", "title": "T", "pubYear": "2024",
        "authorString": "Li X, Müller T, Wang Y, de Souza A, O'Brien P, Roe B."}]}})
    assert by_string[0]["authors"] == ["Li, X", "Müller, T", "Wang, Y", "de Souza, A", "O'Brien, P", "Roe, B"]


# ── CSV and RIS: data only ───────────────────────────────────────────────────
def _rows():
    return exports.export_rows([{"id": 7, "title": "Paper", "authors": "Roe B", "year": 2024}])


_META = {"scenario": "S", "scenario_id": "usr-x", "query": "q", "subset_label": "relevant-articles",
         "n_articles": 1, "similarity_threshold": 0.5, "coverage": "c"}


def test_the_csv_header_is_its_first_line_and_pandas_reads_it():
    body = exports.render_export("csv", _rows(), "S", _META).decode("utf-8")
    assert body.startswith("\ufeffID,rank,title,")                       # the BOM, then the header
    assert "# " not in body.splitlines()[0]
    import csv
    rows = list(csv.DictReader(io.StringIO(body.lstrip("\ufeff"))))
    assert rows[0]["ID"] == "LR7" and rows[0]["title"] == "Paper"


def test_a_ris_file_holds_references_only():
    body = exports.render_export("ris", _rows(), "S", _META).decode("utf-8")
    assert body.startswith("TY  - JOUR")
    assert body.count("TY  - ") == 1 and "TY  - GEN" not in body and "provenance" not in body


def test_the_provenance_stays_in_the_formats_that_have_room_for_it():
    assert json.loads(exports.render_export("json", _rows(), "S", _META))["meta"]["coverage"] == "c"
    assert "% Scenario: S" in exports.render_export("bibtex", _rows(), "S", _META).decode("utf-8")
    assert "> Scenario: S" in exports.render_export("md", _rows(), "S", _META).decode("utf-8")
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.load_workbook(io.BytesIO(exports.render_export("xlsx", _rows(), "S", _META)))
    assert "Provenance" in wb.sheetnames


# ── PDFs in a Unicode face ───────────────────────────────────────────────────
_UNICODE = "R0 β ≥ 2 in Łódź"


def _pdf_text(data: bytes) -> str:
    pypdf = pytest.importorskip("pypdf")
    return " ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages)


def _unicode_font_or_skip():
    from api.pdf_fonts import register_unicode_font
    if not register_unicode_font():
        pytest.skip("no DejaVu Sans on this machine: the PDFs fall back to Helvetica")


def test_a_paragraph_in_the_pdf_font_reads_back_as_written():
    _unicode_font_or_skip()
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    from api.pdf_fonts import unicode_styles
    st = unicode_styles()
    buf = io.BytesIO()
    SimpleDocTemplate(buf).build([Paragraph(_UNICODE, st["BodyText"]),
                                  Paragraph(f"<b>{_UNICODE}</b>", st["Heading1"])])
    assert _pdf_text(buf.getvalue()).count(_UNICODE) == 2


def test_the_answer_and_extraction_pdfs_read_back_as_written():
    _unicode_font_or_skip()
    from api.extraction_report import report_to_pdf
    from api.questions import _pdf_bytes

    assert _UNICODE in _pdf_text(_pdf_bytes(f"# {_UNICODE}\n\n- {_UNICODE}\n\n**{_UNICODE}**", "t"))
    doc = {"title": _UNICODE, "subtitle": "s", "meta": "m",
           "blocks": [("h2", _UNICODE), ("p", _UNICODE), ("table", ["h"], [[_UNICODE]])]}
    assert _pdf_text(report_to_pdf(doc)).count(_UNICODE) >= 4


def test_no_pdf_writer_names_a_latin1_face():
    """Every reportlab user takes its faces from api/pdf_fonts.py."""
    from pathlib import Path
    api = Path(__file__).resolve().parents[1] / "api"
    for path in api.glob("*.py"):
        src = path.read_text(encoding="utf-8")
        if "reportlab" not in src or path.name == "pdf_fonts.py":
            continue
        assert "getSampleStyleSheet" not in src, f"{path.name}: use pdf_fonts.unicode_styles()"
        assert '"Helvetica' not in src, f"{path.name}: use pdf_fonts.pdf_font() / pdf_bold_font()"


def test_without_dejavu_the_pdfs_fall_back_to_helvetica(monkeypatch):
    from api import pdf_fonts
    monkeypatch.setattr(pdf_fonts, "_registered", None)
    monkeypatch.setattr(pdf_fonts, "_find", lambda filename: None)
    assert pdf_fonts.pdf_font() == "Helvetica" and pdf_fonts.pdf_bold_font() == "Helvetica-Bold"
    assert pdf_fonts.unicode_styles()["Title"].fontName == "Helvetica-Bold"
    monkeypatch.setattr(pdf_fonts, "_registered", None)                  # registered again after


# ── The language of the files ────────────────────────────────────────────────
def test_the_prisma_file_says_no_reason_in_its_language():
    from api import review
    p = {"identification": {"records_screened": 3},
         "title_abstract": {"records_screened": 3, "excluded": 2, "excluded_by_reviewer": 2,
                            "excluded_by_reason": [{"reason": "(sans motif)", "articles": 2}]}}
    texts = lambda lang: [ln["text"] for st in review.prisma_flow(p, lang)["stages"]
                          for ln in st["main"] + st["side"]]
    assert "(no reason given)" in texts("en") and "(sans motif)" not in texts("en")
    assert "(sans motif)" in texts("fr")


# ── The included studies, beside the relevant set ────────────────────────────
SID = "usr-export-included"
IDS = range(9230, 9236)


def _seed(db_conn):
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM fulltext_screening WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9230 AND 9239")
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, created_at, updated_at) "
                    "VALUES (%s,'Included','q',NOW(),NOW()) ON CONFLICT (id) DO NOTHING", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.5)", (SID,))
        # (id, similarity, screening status, duplicate): 9230 and 9231 included at title and
        # abstract, 9232 above the threshold and never screened, 9233 excluded, 9234 a duplicate
        # included, 9235 below the threshold and never screened.
        for i, sim, status, dup in ((9230, 0.9, "included", False), (9231, 0.3, "included", False),
                                    (9232, 0.8, None, False), (9233, 0.9, "excluded", False),
                                    (9234, 0.9, "included", True), (9235, 0.1, None, False)):
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, project_context, "
                        "is_duplicate) VALUES (%s,%s,'an abstract long enough to count',2024,'pubmed','literev',%s)",
                        (i, f"Included paper {i}", dup))
            cur.execute("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score, "
                        "screening_status) VALUES (%s,%s,%s,%s)", (i, SID, sim, status))


def _ids(r):
    return sorted(a["id"] for a in json.loads(r.text)["articles"])


def test_the_included_studies_are_the_last_stage_reached(db_conn):
    from fastapi.testclient import TestClient

    _seed(db_conn)
    c = TestClient(main.app)
    rel = c.get(f"/user-scenarios/{SID}/relevant/export?format=json")
    assert _ids(rel) == [9230, 9231, 9232]                     # the evidence set: 9232 unscreened
    assert "NOT the final included studies" in json.loads(rel.text)["meta"]["coverage"]

    inc = c.get(f"/user-scenarios/{SID}/included/export?format=json")
    assert inc.status_code == 200, inc.text
    assert inc.headers["x-export-subset"] == "included"
    assert _ids(inc) == [9230, 9231]                           # title and abstract decided
    meta = json.loads(inc.text)["meta"]
    assert meta["screening_stage"] == "title_abstract" and "title and abstract" in meta["coverage"]

    # The full-text stage votes: 9230 included, 9231 still awaiting its second vote.
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO fulltext_screening (scenario_id, document_id, reviewer_1_status, "
                    "reviewer_2_status, final_status, resolved) VALUES (%s, 9230, 'included', 'included', "
                    "'included', TRUE), (%s, 9231, 'included', NULL, NULL, FALSE)", (SID, SID))
    inc = c.get(f"/user-scenarios/{SID}/included/export?format=json")
    assert _ids(inc) == [9230]
    meta = json.loads(inc.text)["meta"]
    assert meta["screening_stage"] == "full_text" and meta["fulltext_awaiting"] == 1
    assert "1 still await" in meta["coverage"]

    # In the interface's language.
    fr = c.get(f"/user-scenarios/{SID}/included/export?format=json", headers={"X-LiteRev-Lang": "fr"})
    assert "attendent encore" in json.loads(fr.text)["meta"]["coverage"]
    fr_rel = c.get(f"/user-scenarios/{SID}/relevant/export?format=json", headers={"X-LiteRev-Lang": "fr"})
    assert "PAS les études finalement incluses" in json.loads(fr_rel.text)["meta"]["coverage"]

    csv_body = c.get(f"/user-scenarios/{SID}/included/export?format=csv").content.decode("utf-8")
    assert csv_body.startswith("\ufeffID,") and "Included paper 9230" in csv_body
    assert c.get(f"/user-scenarios/{SID}/included/export?format=doc").status_code == 400


def test_an_exported_reference_file_comes_back_with_the_same_authors():
    """The names of a RIS or BibTeX file are "Family, Given": joined by commas at the upload,
    "de Souza, Maria" and "Li, X" came back as three people."""
    from api.additions import parse_bibtex, parse_ris
    from api.exports import ris_authors
    ris = "TY  - JOUR\nTI  - A title long enough\nAU  - de Souza, Maria\nAU  - Li, X\nPY  - 2020\nER  - \n"
    bib = "@article{k, title={A title long enough}, author={de Souza, Maria and Li, X}, year={2020}}"
    for rec in (parse_ris(ris)[0], parse_bibtex(bib)[0]):
        assert rec["authors"] == "de Souza, Maria; Li, X"
        assert ris_authors({"authors": rec["authors"], "source": "upload"}) == ["de Souza, Maria", "Li, X"]
