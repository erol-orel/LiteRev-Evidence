"""A review's own Excel extraction template (api/extraction_templates.py, 25 November 2026).

What this file pins:

- reading a partner's workbook without a model: the header row under a title, the row of
  instructions under it, a header's comment, a drop-down list (literal, or a range of a hidden
  sheet), a number validation, a group name merged above two columns, an instructions sheet
  whose definitions reach the columns they name, the record columns (ID, author and year,
  title) filled from the article and never asked of the model, an instructions sheet offered
  left out, a hidden sheet ignored; and the refusals of a file that is not a template;
- the prompt (the columns by letter, one row or one row per finding, the allowed values and the
  instructions; never the em dash) and the reading of the answer (a value matched to its allowed
  value, one off the list flagged, every quote checked against the paper, the rows of a sheet
  capped, the columns outside the template dropped);
- the whole flow on a real Postgres with the model stubbed: upload, every relevant paper read
  once (never the excluded or the one under the threshold; the one waiting for its full text
  has it looked for first, network only, and waits while its outcome is not settled), a trial on
  one paper that leaves no request behind, a corrected instruction that makes
  the papers read `stale` and a re-read only when asked, the reviewers' own workbook given back
  filled with LiteRev's evidence and papers sheets, a value shaped like a formula kept as text,
  the request resumed by the worker, and the template removed with its papers.
"""
from __future__ import annotations

import io
import json
import time
import types

import pytest

pytest.importorskip("openpyxl")

from api import extraction_templates as T

SID = "usr-xtemplate-test"
IDS = (9801, 9802, 9803, 9804, 9805, 9806)
PAPER = ("Cross-sectional survey in Italy. Among 240 nurses of three hospitals, the prevalence of depression "
         "was 12.5% measured with the PHQ-9. The overall risk of bias was low. Text messages sent to nurses "
         "improved knowledge of protective measures. Leaflets given to visitors changed no behaviour.")


def template_bytes(outcome: str = "Outcome", risk_communication_first: bool = False) -> bytes:
    """`outcome`: the header of column E (a new version of the file renames it);
    `risk_communication_first`: the new version moves that sheet before the other."""
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = Workbook()
    ws = wb.active
    ws.title = "Mental health"
    ws["A1"] = "Mental health outcomes: extraction form"
    headers = ["Study ID", "Author, year", "Country", "Population", outcome, "Measurement tool",
               "Prevalence (%)", "Risk of bias"]
    for i, h in enumerate(headers, 1):
        ws.cell(row=2, column=i, value=h)
    notes = [None, None, "Country where the study took place", "Who was studied (age, setting)",
             "Mental health outcome measured", "Scale or questionnaire used", "Prevalence as reported",
             "Overall judgement"]
    for i, n in enumerate(notes, 1):
        if n:
            ws.cell(row=3, column=i, value=n)
    ws["E2"].comment = Comment("Depression, anxiety, PTSD, burnout", "ISS")
    lists = wb.create_sheet("Lists")
    for i, v in enumerate(["Low", "Some concerns", "High"], 1):
        lists.cell(row=i, column=1, value=v)
    lists.sheet_state = "hidden"
    for formula, cells in (("Lists!$A$1:$A$3", "H4:H500"), ('"Italy,Switzerland,Other"', "C4:C500")):
        dv = DataValidation(type="list", formula1=formula)
        ws.add_data_validation(dv)
        dv.add(cells)
    num = DataValidation(type="decimal")
    ws.add_data_validation(num)
    num.add("G4:G500")
    rc = wb.create_sheet("Risk communication")
    rc["C1"] = "Message"
    rc.merge_cells("C1:D1")
    for i, h in enumerate(["ID", "Title", "Channel", "Audience", "Effect"], 1):
        rc.cell(row=2, column=i, value=h)
    ins = wb.create_sheet("Instructions")
    ins.append(["Variable", "Definition"])
    ins.append(["Effect", "Change in knowledge or behaviour after the message"])
    if risk_communication_first:
        wb.move_sheet("Risk communication", offset=-wb.sheetnames.index("Risk communication"))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def ref_template_bytes() -> bytes:
    """A workbook shaped like the partners' One Health templates: a dictionary sheet describing
    the columns of the others, in sections; a REF sheet of one row per paper whose "reference" is
    a DOI; covariate sheets carrying only the paper's ID; a threaded comment; a stray cell far
    below a table; a filter that stops at row 20."""
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    wb = Workbook()
    notes = wb.active
    notes.title = "NOTES_how to fill in"
    for row in (["REF_sheet", "Short name", "description of the content", "type of variable", "notes"],
                ["ID", "ID", "Paper identifier", "Text", "reviewer initials and a number"],
                ["reference", "ref", "DOI of the article", "DOI", "DOI or web link"],
                ["Number of cases", "cases", "", "Number", ""],
                [None], ["HUMAN_COV"],
                ["ID", "", "Paper identifier", "Text", "can be repeated"],
                ["COVARIATE_hum", "cov_hum", "name of the covariate from the paper", "Text", ""],
                ["Value_hum", "val_hum", "value of the covariate (proportion, OR...)", "Number", "unit of measure"]):
        notes.append(row)
    ref = wb.create_sheet("REF")
    ref.append(["ID", "first author name", "reference", "year of publication", "Number of cases",
                "Mathematical model (Y/N)", "Model type"])
    ref["G1"].comment = Comment("[Threaded comment]\n\nYour version of Excel allows you to read this threaded "
                                "comment; however, any edits to it will get removed.\n\nComment:\n    "
                                "statistical or mechanistic (SIR)", "ISS")
    hum = wb.create_sheet("HUMAN_COV_EXP")
    hum.append(["ID", "DISEASE", "COVARIATE_hum", "Value_hum", "SEX"])
    hum.auto_filter.ref = "A1:E20"
    hum["E5000"] = "v"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_a_template_with_a_dictionary_sheet_and_covariate_sheets_is_read_as_its_authors_mean_it():
    spec = T.parse_template(ref_template_bytes(), "EXP.xlsx")
    assert [(s["name"], s["include"], s["rows_per_paper"]) for s in spec["sheets"]] == [
        ("NOTES_how to fill in", False, "one"), ("REF", True, "one"), ("HUMAN_COV_EXP", True, "many")], \
        "the dictionary is left out; a sheet with only the paper's ID holds one row per covariate"
    assert _field(spec, "REF", "C")["role"] == "record:doi", "their reference is a DOI, as the dictionary says"
    assert _field(spec, "REF", "E")["type"] == "number" and _field(spec, "REF", "E")["role"] == "extract"
    assert _field(spec, "REF", "F")["options"] == ["Y", "N"]
    assert _field(spec, "REF", "G")["description"] == "statistical or mechanistic (SIR)", "Excel's notice taken off"
    value = _field(spec, "HUMAN_COV_EXP", "D")
    assert value["type"] == "number" and value["description"].startswith("value of the covariate")
    assert "Note: unit of measure" in value["description"]
    assert _field(spec, "HUMAN_COV_EXP", "A")["description"].endswith("can be repeated"), "the section's own entry"


def test_rows_are_written_around_what_the_sheet_holds_and_the_filter_follows():
    from openpyxl import load_workbook
    spec = T.parse_template(ref_template_bytes(), "EXP.xlsx")
    papers = []
    for i in range(30):
        papers.append({"id": 100 + i, "title": "t", "year": 2024, "authors": "Rossi M", "_state": "done",
                       "_ext": {"source": "abstract", "rows": {"S2": [{"E": {"value": 3, "quote": "q",
                                                                              "quote_found": True}}],
                                                               "S3": [{"C": {"value": "age", "quote": "q",
                                                                             "quote_found": True}}]}}})
    t = {"file": ref_template_bytes(), "filename": "EXP.xlsx", "spec": spec}
    import api.extraction_templates as TT
    original = TT._record_rows
    TT._record_rows = lambda ids: {i: {"id": i, "doi": f"10.1/{i}", "authors": "Rossi M", "year": 2024} for i in ids}
    try:
        wb = load_workbook(io.BytesIO(T.build_filled_workbook(t, papers)))
    finally:
        TT._record_rows = original
    hum = wb["HUMAN_COV_EXP"]
    assert hum["A2"].value == "LR100" and hum["C2"].value == "age" and hum["A31"].value == "LR129"
    assert hum["E5000"].value == "v", "a cell far below the table is never overwritten"
    assert hum.auto_filter.ref == "A1:E31", "the filter reaches the last row written"
    assert wb["REF"]["C2"].value == "10.1/100" and wb["REF"]["E2"].value == 3


def _field(spec, sheet, col):
    sh = next(s for s in spec["sheets"] if s["name"] == sheet)
    return next(f for f in sh["fields"] if f["col"] == col)


# ── Reading the workbook ─────────────────────────────────────────────────────

def test_a_partner_workbook_is_read_without_a_model():
    spec = T.parse_template(template_bytes(), "ISS_mental_health.xlsx")
    names = [(s["name"], s["include"]) for s in spec["sheets"]]
    assert names == [("Mental health", True), ("Risk communication", True), ("Instructions", False)], \
        "the hidden list sheet is ignored, the instructions sheet offered left out"
    mh = spec["sheets"][0]
    assert mh["header_row"] == 2 and mh["first_data_row"] == 4, "the title above, the instructions under"
    assert [f["role"] for f in mh["fields"]][:3] == ["record:id", "record:author_year", "extract"]
    country = _field(spec, "Mental health", "C")
    assert country["type"] == "choice" and country["options"] == ["Italy", "Switzerland", "Other"]
    assert country["description"] == "Country where the study took place"
    outcome = _field(spec, "Mental health", "E")
    assert "Mental health outcome measured" in outcome["description"] and "PTSD" in outcome["description"]
    assert _field(spec, "Mental health", "G")["type"] == "number"
    assert _field(spec, "Mental health", "H")["options"] == ["Low", "Some concerns", "High"]
    assert _field(spec, "Risk communication", "C")["label"] == "Message: Channel"
    assert _field(spec, "Risk communication", "B")["role"] == "record:title"
    assert _field(spec, "Risk communication", "E")["description"] == \
        "Change in knowledge or behaviour after the message", "a definition from the instructions sheet"
    assert len(T.extract_fields(spec)) == 9


def test_what_is_not_a_template_is_refused_with_a_sentence():
    from fastapi import HTTPException
    from openpyxl import Workbook
    for data, name in ((b"", "t.xlsx"), (b"not a zip", "t.xlsx"), (template_bytes(), "t.xls")):
        with pytest.raises(HTTPException) as e:
            T.parse_template(data, name)
        assert e.value.status_code == 422
    # A workbook whose XML declares entities (how an XML file is made to expand) is refused.
    import zipfile
    src = zipfile.ZipFile(io.BytesIO(template_bytes()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for item in src.infolist():
            body = src.read(item.filename)
            if item.filename == "xl/workbook.xml":
                body = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]>' + body
            z.writestr(item, body)
    with pytest.raises(HTTPException) as e:
        T.parse_template(out.getvalue(), "t.xlsx")
    assert e.value.status_code == 422
    wb = Workbook()
    wb.active["A1"] = "Only a title"
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(HTTPException) as e:
        T.parse_template(buf.getvalue(), "t.xlsx")
    assert any(w in str(e.value.detail) for w in ("row of column names", "ligne de noms de colonnes"))


def test_the_record_columns_are_named_by_their_header():
    assert T.record_role("Study ID") == "id" and T.record_role("Year of publication") == "year"
    assert T.record_role("First author") == "first_author" and T.record_role("DOI") == "doi"
    assert T.record_role("N") is None, "a sample size is never an article id"
    assert T.record_role("Population") is None
    row = {"id": 9801, "authors": "Rossi M; Bianchi L", "year": 2024, "title": "Nurses", "journal": "BMJ",
           "doi": "10.1/x"}
    assert T.record_value("record:id", row) == "LR9801"
    assert T.record_value("record:author_year", row) == "Rossi et al. (2024)"
    assert T.record_value("record:reference", row) == "Rossi M, Bianchi L. (2024). Nurses. BMJ. doi:10.1/x"
    assert T.record_value("record:url", row) == "https://doi.org/10.1/x"


# ── The prompt and the answer ────────────────────────────────────────────────

def test_the_prompt_names_each_column_and_its_rules():
    spec = T.parse_template(template_bytes(), "t.xlsx")
    spec["sheets"][1]["rows_per_paper"] = "many"
    p = T.template_prompt(spec)
    assert 'Sheet S1 "Mental health": ONE ROW' in p and 'Sheet S2 "Risk communication": ONE ROW PER FINDING' in p
    assert 'C: "Country" allowed values: Italy | Switzerland | Other. Instruction: Country where' in p
    assert 'G: "Prevalence (%)" [number]' in p
    assert '"Study ID"' not in p and "Instructions" not in p, "record columns and left-out sheets are not asked"
    assert chr(0x2014) not in p


def test_the_answer_is_read_against_the_template_and_the_paper():
    spec = T.parse_template(template_bytes(), "t.xlsx")
    spec["sheets"][1]["rows_per_paper"] = "many"
    raw = {"sheets": {
        "S1": [{"values": {"C": "italy", "E": "Depression", "G": 12.5, "H": "Very low", "A": "LR1", "Z": "x"},
                "quotes": {"C": "Cross-sectional survey in Italy", "E": "the prevalence of depression was 12.5%",
                           "G": "was 12.5% measured", "H": "invented quote"}}],
        "S2": [{"values": {"C": "Text messages", "E": "improved knowledge"}, "quotes": {"C": "Text messages sent"}}] * 20,
    }}
    out = T.parse_answer(raw, spec, PAPER)
    row = out["sheets"]["S1"][0]
    assert set(row) == {"C", "E", "G", "H"}, "a record column and a column outside the template are dropped"
    assert row["C"]["value"] == "Italy" and row["C"]["on_list"] is True
    assert row["H"]["value"] == "Very low" and row["H"]["on_list"] is False
    assert row["G"]["value"] == 12.5 and row["G"]["quote_found"] is True
    assert row["H"]["quote_found"] is False
    assert len(out["sheets"]["S2"]) == T.TEMPLATE_MAX_ROWS_PER_PAPER
    assert out["n_off_list"] == 1


# ── The whole flow ───────────────────────────────────────────────────────────

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")


@pytest.fixture()
def seeded(db_conn):
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM extraction_templates WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Mental health of nurses', 'nurses', 'boolean', '{}')", (SID,))
        for i, t in zip(IDS, ("Read", "Read too", "Included by hand", "Below threshold", "Excluded", "Waits"),
                        strict=True):
            cur.execute("INSERT INTO literature_document (id, title, abstract, authors, doi, year, source, "
                        "is_duplicate, project_context, fulltext_outcome) VALUES "
                        "(%s, %s, %s, 'Rossi M; Bianchi L', %s, 2024, 'pubmed', false, 'literev', 'not_found')",
                        (i, t, PAPER, f"10.1/{i}"))
        cur.execute("UPDATE literature_document SET fulltext_outcome = NULL WHERE id = 9806")
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status) "
                    "VALUES (%s, 9801, 0.9, NULL), (%s, 9802, 0.8, NULL), (%s, 9803, 0.1, 'included'), "
                    "(%s, 9804, 0.1, NULL), (%s, 9805, 0.95, 'excluded'), (%s, 9806, 0.9, NULL)", (SID,) * 6)
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45", (SID,))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM extraction_templates WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))


@pytest.fixture()
def client():
    from conftest import app_client
    return app_client()


@pytest.fixture(autouse=True)
def fulltexts(monkeypatch):
    """The network stubbed: the full texts a run looks for before reading are recorded, and
    settled only when a test says so (`settle`: the outcome written on each paper asked)."""
    asked: list[list[int]] = []
    state = {"settle": None}

    def fake(scenario_id, ids, progress):
        asked.append(list(ids))
        if progress:
            progress(len(ids), len(ids), 0)
        if state["settle"]:
            from api.core import engine
            from sqlalchemy import text
            with engine.begin() as c:
                c.execute(text("UPDATE literature_document SET fulltext_outcome = :o, fulltext_checked_at = NOW() "
                               "WHERE id = ANY(CAST(:ids AS bigint[]))"), {"o": state["settle"], "ids": list(ids)})
        return {"total": len(ids), "fetched": 0, "failed": len(ids), "errors": 0, "passes": 1}

    monkeypatch.setattr(T, "_settle_template_fulltexts", fake)
    return types.SimpleNamespace(asked=asked, state=state)


@pytest.fixture()
def model(monkeypatch):
    """The model stubbed: it answers from the paper it is given, and counts its calls."""
    calls: list[dict] = []

    def create(**kw):
        calls.append(kw)
        body = {"sheets": {
            "S1": [{"values": {"C": "italy", "D": "=1+2", "E": "Depression", "G": 12.5, "H": "low"},
                    "quotes": {"C": "Cross-sectional survey in Italy", "D": "Among 240 nurses",
                               "E": "the prevalence of depression was 12.5%", "G": "was 12.5% measured",
                               "H": "risk of bias was low"}}],
            "S2": [{"values": {"C": "Text messages", "D": "nurses", "E": "improved knowledge"},
                    "quotes": {"C": "Text messages sent to nurses", "E": "improved knowledge"}},
                   {"values": {"C": "Leaflets", "D": "visitors", "E": "no change"},
                    "quotes": {"C": "Leaflets given to visitors"}}]}}
        msg = types.SimpleNamespace(content=json.dumps(body))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])

    fake = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
    monkeypatch.setattr(T, "_template_llm_client", lambda: fake)
    return calls


KEY = {"X-API-Key": "test-write-key"}


def _wait(sid: str = SID, timeout: float = 30.0) -> None:
    end = time.monotonic() + timeout
    while T._job_running(sid) and time.monotonic() < end:
        time.sleep(0.05)
    assert not T._job_running(sid), "the run did not end"


def _upload(client):
    return client.post(f"/user-scenarios/{SID}/extraction-template", headers=KEY,
                       files={"file": ("ISS mental health.xlsx", template_bytes(),
                                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})


def test_a_template_is_uploaded_filled_from_every_relevant_paper_and_given_back(client, seeded, model, fulltexts):
    up = _upload(client)
    assert up.status_code == 200, up.text
    body = up.json()
    assert body["template"]["name"] == "ISS mental health" and body["template"]["fields_to_extract"] == 9
    c = body["counts"]
    assert c["relevant"] == 4 and c["pending"] == 3 and c["waiting_fulltext"] == 1, c
    # The second sheet holds one row per finding.
    r = client.patch(f"/user-scenarios/{SID}/extraction-template", headers=KEY,
                     json={"sheets": [{"name": "Risk communication", "rows_per_paper": "many"}]})
    assert r.status_code == 200, r.text
    # A trial on one paper: one call, and no request left for the worker.
    assert client.post(f"/user-scenarios/{SID}/extraction-template/run?max_articles=1", headers=KEY).status_code == 200
    _wait()
    assert len(model) == 1
    assert T.active_template(SID)["run_requested_at"] is None
    assert fulltexts.asked == [], "a trial that has papers to read looks for no full text"
    # Every relevant paper: the two others, never the excluded nor the one under the threshold;
    # the one waiting for its full text has it looked for first, and while its outcome is not
    # settled it waits, and keeps the request open.
    assert client.post(f"/user-scenarios/{SID}/extraction-template/run", headers=KEY).status_code == 200
    _wait()
    assert fulltexts.asked == [[9806]]
    assert T._template_job_view(SID)["fulltext"]["total"] == 1
    assert len(model) == 3
    st = client.get(f"/user-scenarios/{SID}/extraction-template", headers=KEY).json()
    assert st["counts"]["done"] == 3 and st["counts"]["waiting_fulltext"] == 1
    assert T.active_template(SID)["run_requested_at"] is not None, "a paper still waits: the request stays"
    sent = model[0]["messages"]
    assert "ONE ROW PER FINDING" in sent[0]["content"] and json.loads(sent[1]["content"])["text_is"] == "abstract"
    papers = client.get(f"/user-scenarios/{SID}/extraction-template/papers?state=done", headers=KEY).json()
    assert papers["total"] == 3 and papers["papers"][0]["sheets"]["S1"][0]["C"]["value"] == "Italy"

    # The reviewers' own workbook, filled.
    from openpyxl import load_workbook
    x = client.get(f"/user-scenarios/{SID}/extraction-template/export", headers=KEY)
    assert x.status_code == 200 and "attachment" in x.headers["content-disposition"]
    wb = load_workbook(io.BytesIO(x.content))
    ws = wb["Mental health"]
    assert ws["A2"].value == "Study ID" and ws["C3"].value == "Country where the study took place"
    assert [ws.cell(row=r, column=1).value for r in (4, 5, 6)] == ["LR9801", "LR9802", "LR9803"]
    assert ws["B4"].value == "Rossi et al. (2024)" and ws["C4"].value == "Italy" and ws["G4"].value == 12.5
    assert ws["D4"].value == "=1+2" and ws["D4"].data_type == "s", "a value shaped like a formula stays text"
    assert ws.data_validations.dataValidation, "the drop-downs of their file are kept"
    rc = wb["Risk communication"]
    assert [rc.cell(row=r, column=3).value for r in range(3, 9)] == ["Text messages", "Leaflets"] * 3
    assert rc["B3"].value == "Read"
    ev = wb["LiteRev evidence"]
    head = [c.value for c in ev[1]]
    assert head[:6] == ["Sheet", "Row", "Article ID", "Column", "Value", "Quote"]
    found = {(row[0].value, row[3].value): row[6].value for row in ev.iter_rows(min_row=2) if row[2].value == "LR9801"}
    assert found[("Mental health", "Prevalence (%)")] == "Y"
    st_sheet = wb["LiteRev papers"]
    assert st_sheet["A1"].value.startswith("4 relevant papers in this review; 3 read")
    states = {row[0].value: row[3].value for row in st_sheet.iter_rows(min_row=3)}
    assert states["LR9806"] == "waiting for its full text"

    # A corrected instruction: the papers read are stale, and read again only when asked.
    r = client.patch(f"/user-scenarios/{SID}/extraction-template", headers=KEY,
                     json={"sheets": [{"name": "Mental health", "fields": [{"col": "E", "description": "Only depression"}]}]})
    assert r.json()["counts"]["stale"] == 3
    client.post(f"/user-scenarios/{SID}/extraction-template/run", headers=KEY)
    _wait()
    assert len(model) == 3, "a stale paper is not read again unless asked"
    client.post(f"/user-scenarios/{SID}/extraction-template/run?include_stale=true", headers=KEY)
    _wait()
    assert len(model) == 6
    assert client.get(f"/user-scenarios/{SID}/extraction-template", headers=KEY).json()["counts"]["done"] == 3

    # The worker resumes the request for a paper still waiting only when its full text may be
    # asked again: not while its last error is recent (the same outage every cycle).
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_outcome = 'error', fulltext_errors = 1, "
                    "fulltext_checked_at = NOW() WHERE id = 9806")
    T._last_resume.clear()
    assert T.resume_requested_template_runs()["started"] == 0
    # Its error old enough: the worker asks again, and the paper is read once its outcome is settled.
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_checked_at = NOW() - interval '30 days' WHERE id = 9806")
    asked = len(fulltexts.asked)
    fulltexts.state["settle"] = "not_found"
    T._last_resume.clear()
    assert T.resume_requested_template_runs()["started"] == 1
    _wait()
    assert fulltexts.asked[asked:] == [[9806]]
    assert len(model) == 7
    assert T.active_template(SID)["run_requested_at"] is None, "nothing left: the request is settled"

    # Removed with its papers.
    tid = T.active_template(SID)["id"]
    assert client.delete(f"/user-scenarios/{SID}/extraction-template", headers=KEY).json()["deleted"] is True
    with seeded.cursor() as cur:
        cur.execute("SELECT count(*) FROM template_extractions WHERE template_id = %s", (tid,))
        assert cur.fetchone()[0] == 0


def test_a_run_looks_for_the_full_texts_it_waits_for_then_reads_them(client, seeded, model, fulltexts):
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_outcome = NULL WHERE id = ANY(%s)",
                    ([9801, 9802, 9803, 9806],))
    assert _upload(client).json()["counts"]["waiting_fulltext"] == 4
    fulltexts.state["settle"] = "not_found"
    # A trial on two papers, none of them readable yet: it looks for two full texts, not four.
    assert client.post(f"/user-scenarios/{SID}/extraction-template/run?max_articles=2", headers=KEY).status_code == 200
    _wait()
    assert fulltexts.asked == [[9801, 9802]] and len(model) == 2
    # The whole review: the two others looked for, then read in the same run; nothing is left.
    assert client.post(f"/user-scenarios/{SID}/extraction-template/run", headers=KEY).status_code == 200
    _wait()
    assert fulltexts.asked[1:] == [[9803, 9806]] and len(model) == 4
    st = client.get(f"/user-scenarios/{SID}/extraction-template", headers=KEY).json()
    assert st["counts"]["done"] == 4 and st["counts"]["waiting_fulltext"] == 0
    assert st["job"]["phase"] == "extraction" and st["job"]["fulltext_total"] == 2
    assert T.active_template(SID)["run_requested_at"] is None


def test_a_failed_paper_is_charged_and_given_up_after_three(client, seeded, monkeypatch):
    def create(**kw):
        msg = types.SimpleNamespace(content="not json")
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])
    fake = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
    monkeypatch.setattr(T, "_template_llm_client", lambda: fake)
    assert _upload(client).status_code == 200
    for _ in range(3):
        client.post(f"/user-scenarios/{SID}/extraction-template/run", headers=KEY)
        _wait()
    c = client.get(f"/user-scenarios/{SID}/extraction-template", headers=KEY).json()["counts"]
    assert c["given_up"] == 3 and c["pending"] == 0
    rows = client.get(f"/user-scenarios/{SID}/extraction-template/papers?state=given_up", headers=KEY).json()
    assert rows["papers"][0]["error"].startswith("JSONDecodeError")
    client.post(f"/user-scenarios/{SID}/extraction-template/run?retry_given_up=true", headers=KEY)
    _wait()


def test_an_answer_cut_is_asked_shorter_once_then_given_up(client, seeded, monkeypatch):
    asked: list[str] = []

    def create(**kw):
        asked.append(kw["messages"][0]["content"])
        cut = len(asked) % 2 == 1 or len(asked) > 2              # the first cut, the second whole; then always cut
        msg = types.SimpleNamespace(content='{"sheets": {}}')
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="length" if cut else "stop")])
    fake = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
    monkeypatch.setattr(T, "_template_llm_client", lambda: fake)
    monkeypatch.setattr(T, "extraction_workers", lambda: 1)
    assert _upload(client).status_code == 200
    client.post(f"/user-scenarios/{SID}/extraction-template/run?max_articles=1", headers=KEY)
    _wait()
    assert len(asked) == 2 and "WAS CUT OFF" in asked[1] and "WAS CUT OFF" not in asked[0]
    papers = client.get(f"/user-scenarios/{SID}/extraction-template/papers?state=done", headers=KEY).json()
    assert papers["total"] == 1
    client.post(f"/user-scenarios/{SID}/extraction-template/run?max_articles=1", headers=KEY)
    _wait()
    assert len(asked) == 4, "cut, then cut again asked shorter"
    c = client.get(f"/user-scenarios/{SID}/extraction-template", headers=KEY).json()["counts"]
    assert c["given_up"] == 1, "an answer cut twice is given up at once: a third call would pay the same cut"


# ── A new version of the file keeps what was paid for ───────────────────────

def _spec(*sheets):
    return {"sheets": [{"name": n, "include": True, "rows_per_paper": rpp, "header_row": 1, "first_data_row": 2,
                        "fields": [{"col": c, "header": h, "label": h, "role": r, "type": "text", "options": [],
                                    "description": d} for c, h, r, d in fields]}
                       for n, rpp, fields in sheets]}


def test_a_new_version_of_the_file_keeps_the_corrections_it_does_not_change():
    base = _spec(("REF", "one", [("A", "ID", "record:id", None), ("B", "Country", "extract", None),
                                 ("C", "Cases", "extract", "As reported"), ("D", "Notes", "extract", None)]))
    ours = json.loads(json.dumps(base))
    ours["sheets"][0]["rows_per_paper"] = "many"
    f = {x["col"]: x for x in ours["sheets"][0]["fields"]}
    f["B"]["description"] = "Country of the study"           # an instruction added in LiteRev
    f["C"]["description"] = "Confirmed cases only"           # changed in LiteRev, and in the new file
    f["D"]["role"] = "skip"                                   # left empty in LiteRev
    f["B"]["options"], f["B"]["type"] = ["Italy", "Other"], "choice"
    # The new file: Country moved from B to C, Cases' instruction rewritten, a column added.
    theirs = _spec(("REF", "one", [("A", "ID", "record:id", None), ("B", "Year", "extract", None),
                                   ("C", "country", "extract", None), ("D", "Cases", "extract", "Cases by week"),
                                   ("E", "Notes", "extract", None)]))
    got, carried = T.carry_corrections(base, ours, theirs)
    g = {x["col"]: x for x in got["sheets"][0]["fields"]}
    assert got["sheets"][0]["rows_per_paper"] == "many"
    assert g["C"]["description"] == "Country of the study" and g["C"]["options"] == ["Italy", "Other"]
    assert g["C"]["type"] == "choice"
    assert g["D"]["description"] == "Cases by week", "what the new file changes wins"
    assert g["E"]["role"] == "skip" and g["B"]["role"] == "extract"
    assert carried == 5
    assert T.carry_corrections(None, ours, theirs) == (theirs, 0), "no earlier reading, nothing carried"


def test_the_papers_read_move_with_their_sheets_and_columns():
    old = _spec(("Mental health", "one", [("A", "Study ID", "record:id", None), ("C", "Country", "extract", None),
                                          ("E", "Outcome", "extract", None)]),
                ("Risk communication", "many", [("C", "Channel", "extract", None)]))
    new = _spec(("Risk communication", "many", [("D", "Channel", "extract", None)]),
                ("Mental health", "one", [("A", "Study ID", "record:id", None), ("C", "Country", "extract", None),
                                          ("E", "Main outcome", "extract", None)]))
    m = T.remap_readings(old, new)
    assert m == {"S1": ("S2", {"C": "C"}), "S2": ("S1", {"C": "D"})}
    cell = {"value": "Italy", "quote": "in Italy", "quote_found": True}
    rows = {"S1": [{"C": cell, "E": {"value": "Depression", "quote_found": False}}],
            "S2": [{"C": {"value": "SMS", "quote_found": True}}, {"C": {"value": "Leaflets", "quote_found": False}}]}
    moved, n_values, n_found = T.remap_rows(rows, m)
    assert moved == {"S2": [{"C": cell}], "S1": [{"D": {"value": "SMS", "quote_found": True}},
                                                 {"D": {"value": "Leaflets", "quote_found": False}}]}
    assert (n_values, n_found) == (3, 2)
    assert T._columns_gone(old, m) == 1, "Outcome is not in the new file"


def test_allowed_values_typed_in_litrev_make_a_choice():
    spec = _spec(("REF", "one", [("B", "Sex", "extract", None)]))
    edit = T.TemplateEdit(sheets=[T.TemplateSheetEdit(name="REF", fields=[
        T.TemplateFieldEdit(col="B", options=["Male", " Female ", "", "Both"])])])
    got = T.apply_edit(spec, edit)["sheets"][0]["fields"][0]
    assert got["options"] == ["Male", "Female", "Both"] and got["type"] == "choice"
    edit.sheets[0].fields[0].options = []
    spec2 = T.apply_edit({"sheets": [{**spec["sheets"][0], "fields": [got]}]}, edit)
    assert spec2["sheets"][0]["fields"][0]["type"] == "text", "no values left, a choice is text again"


def test_a_new_version_of_the_file_keeps_the_papers_read(client, seeded, model):
    assert _upload(client).status_code == 200
    r = client.patch(f"/user-scenarios/{SID}/extraction-template", headers=KEY,
                     json={"sheets": [{"name": "Risk communication", "rows_per_paper": "many"},
                                      {"name": "Mental health", "fields": [{"col": "G", "description": "In %"}]}]})
    assert r.status_code == 200, r.text
    client.post(f"/user-scenarios/{SID}/extraction-template/run", headers=KEY)
    _wait()
    assert len(model) == 3
    sha = T.active_template(SID)["spec_sha"]
    assert T.active_template(SID)["run_requested_at"] is not None, "a paper waits: the request stays"
    # The same file again: the corrections carry over, the papers read stay read, nothing to pay.
    again = client.post(f"/user-scenarios/{SID}/extraction-template", headers=KEY,
                        files={"file": ("ISS mental health.xlsx", template_bytes())}).json()
    assert again["replaced"] == {"corrections_carried": 2, "papers_kept": 3, "columns_gone": 0}
    assert again["counts"]["done"] == 3 and again["counts"]["stale"] == 0
    assert T.active_template(SID)["spec_sha"] == sha
    assert T.active_template(SID)["run_requested_at"] is None, "the reviewer checks a new reading first"
    # A version that renames a column and moves a sheet: the values follow their sheet, the
    # renamed column's are left out, and the papers are read with an earlier version.
    v2 = client.post(f"/user-scenarios/{SID}/extraction-template", headers=KEY,
                     files={"file": ("ISS mental health v2.xlsx",
                                     template_bytes(outcome="Main outcome", risk_communication_first=True))}).json()
    assert v2["replaced"] == {"corrections_carried": 2, "papers_kept": 3, "columns_gone": 1}
    assert v2["counts"]["stale"] == 3 and v2["counts"]["done"] == 0
    assert [sh["name"] for sh in v2["template"]["spec"]["sheets"]][:2] == ["Risk communication", "Mental health"]
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(client.get(f"/user-scenarios/{SID}/extraction-template/export", headers=KEY).content))
    ws = wb["Mental health"]
    assert ws["E2"].value == "Main outcome" and ws["C4"].value == "Italy" and ws["E4"].value is None
    assert [wb["Risk communication"].cell(row=r, column=3).value for r in (3, 4)] == ["Text messages", "Leaflets"]
    assert len(model) == 3, "nothing was read again"


def test_stop_is_heard_between_two_batches_of_full_texts(client, seeded, model, fulltexts, monkeypatch):
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET fulltext_outcome = NULL WHERE id = ANY(%s)",
                    ([9801, 9802, 9803, 9806],))
    assert _upload(client).status_code == 200
    monkeypatch.setattr(T, "TEMPLATE_FULLTEXT_BATCH", 1)
    looked = T._settle_template_fulltexts

    def stop_after_one(sid, ids, progress):
        out = looked(sid, ids, progress)
        with T._template_jobs_lock:
            T._template_jobs[sid]["cancel"] = True       # Stop, clicked while the texts are looked for
        return out
    monkeypatch.setattr(T, "_settle_template_fulltexts", stop_after_one)
    client.post(f"/user-scenarios/{SID}/extraction-template/run", headers=KEY)
    _wait()
    assert fulltexts.asked == [[9801]] and len(model) == 0


def test_the_template_routes_refuse_what_they_do_not_know(client, seeded, model):
    assert client.get(f"/user-scenarios/{SID}/extraction-template", headers=KEY).json()["template"] is None
    assert client.post(f"/user-scenarios/{SID}/extraction-template/run", headers=KEY).status_code == 404
    assert _upload(client).status_code == 200
    bad = [{"sheets": [{"name": "Nope"}]},
           {"sheets": [{"name": "Mental health", "rows_per_paper": "two"}]},
           {"sheets": [{"name": "Mental health", "fields": [{"col": "E", "role": "guess"}]}]},
           {"sheets": [{"name": "Mental health", "fields": [{"col": "ZZ", "role": "skip"}]}]}]
    for b in bad:
        assert client.patch(f"/user-scenarios/{SID}/extraction-template", headers=KEY, json=b).status_code == 422, b
    assert client.get(f"/user-scenarios/{SID}/extraction-template/papers?state=odd", headers=KEY).status_code == 422
