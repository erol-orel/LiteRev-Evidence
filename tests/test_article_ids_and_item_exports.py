"""One article ID everywhere, and the papers behind each card of "What the papers report".

A reviewer of the ISS asked how to find an article of the screen in the cluster workbook: the
list showed no ID, and the files wrote a bare database number. Every screen now shows `LR` and
the article's id, and every file that lists articles writes that same value in a column named
`ID` (api/exports.py `article_ref`, `ARTICLE_ID_COLUMN`). The second request was to export the
papers that report an item (sex, age...) and the ones that do not, label by label
(api/extraction_items.py): over ALL the relevant articles, the cards' own set, never a sample.
"""
import csv
import io
import json

import pytest

pytest.importorskip("fastapi")
openpyxl = pytest.importorskip("openpyxl")

import main
from api import exports, extraction, extraction_items
from conftest import patch_app
from test_exports import _articles, _client, _cluster_cache
from test_extraction import SID, extracted, seeded  # noqa: F401


# ── The ID itself ───────────────────────────────────────────────────────────
def test_the_id_is_lr_and_the_article_id():
    assert exports.article_ref(12345) == "LR12345" and exports.article_ref("7") == "LR7"
    assert exports.article_ref(None) == "" and exports.article_ref(9, "ISS") == "ISS9"
    assert (exports.ARTICLE_ID_PREFIX, exports.ARTICLE_ID_COLUMN) == ("LR", "ID")


def test_the_modules_that_cannot_import_the_prefix_write_the_same_one():
    import model_export
    from api.scenario_store import _corpus_haystack_sql, corpus_search_terms
    assert model_export._ID_PREFIX == exports.ARTICLE_ID_PREFIX
    assert model_export._prov({"provenance": [11, "22", None, "doi:x"]}) == "LR11, LR22, doi:x"
    assert "' #lr' || d.id::text || '#'" in _corpus_haystack_sql("d")
    assert corpus_search_terms(exports.article_ref(12345)) == ["%#lr12345#%"]


# ── Every file that lists articles carries it, under the same header ────────
def test_every_corpus_format_carries_the_id():
    rows = main.export_rows(_articles())
    assert rows[0]["ID"] == "LR7" and rows[0]["id"] == 7
    lines = list(csv.reader(io.StringIO(main.to_csv(rows).lstrip("\ufeff"))))
    assert lines[0][0] == "ID" and [ln[0] for ln in lines[1:]] == ["LR7", "LR8"]
    ws = openpyxl.load_workbook(io.BytesIO(main.to_xlsx(rows, "T"))).worksheets[0]
    assert ws["A1"].value == "ID" and ws["A2"].value == "LR7"
    assert json.loads(main.to_json(rows))["articles"][0]["ID"] == "LR7"
    ris = main.to_ris(rows)
    assert "TY  - JOUR\r\nID  - LR7\r\n" in ris and "N1  - LiteRev: ID LR7, cosine similarity" in ris
    assert "note = {LiteRev ID LR7, cosine similarity" in main.to_bibtex(rows)
    assert "   `LR7` · Rossi Maria; Bianchi Luca, 2024, Eurosurveillance" in main.to_markdown(rows, "T")
    assert any(ln.startswith("ID: LR and the article's LiteRev id") for ln in main.provenance_lines({"scenario": "s"}))


def test_the_cluster_workbook_has_the_id_the_screen_shows(monkeypatch):
    """The question as it was asked: a paper of the list, found in the cluster's Excel file."""
    client = _client(monkeypatch)
    patch_app(monkeypatch, "_load_viz_cache", lambda sid, col, ttl=None: _cluster_cache())
    r = client.get("/user-scenarios/usr-x/clusters/0/export?format=xlsx")
    assert r.status_code == 200, r.text
    ws = openpyxl.load_workbook(io.BytesIO(r.content)).worksheets[0]
    assert [ws.cell(row=i, column=1).value for i in (1, 2, 3)] == ["ID", "LR7", "LR8"]
    body = client.get("/user-scenarios/usr-x/clusters/0/export?format=csv").text
    assert body.lstrip("\ufeff").startswith("ID,rank,title,") and "\nLR7,1," in body


def test_the_extraction_files_name_the_column_the_same_way():
    arts = [a for a in _extraction_articles() if a["extraction_json"]]
    rows = list(csv.reader(io.StringIO(extraction.build_long_csv(arts))))
    assert rows[0][0] == "ID" and rows[1][0] == "LR77"
    wb = openpyxl.load_workbook(io.BytesIO(extraction.build_workbook(arts, "note")))
    assert wb["REF"]["A1"].value == "ID" and wb["REF"]["A2"].value == "LR77"
    assert wb["ENV_COV"]["A2"].value == "LR77"


def _extraction_articles():
    from test_extraction import _articles as _ex_articles
    return _ex_articles()


def test_the_screening_suggestions_carry_the_id(monkeypatch):
    from api import learning
    monkeypatch.setattr(learning, "_get_user_scenario_or_404", lambda sid: {"id": sid, "name": "S"})
    monkeypatch.setattr(learning, "learning_summary", lambda sid, **k: {})
    monkeypatch.setattr(learning, "learned_ranking_rows", lambda sid, **k: [
        {"id": 7, "title": "T", "year": 2024, "journal": "J", "doi": None, "learned_score": 0.9,
         "similarity_score": 0.5, "rerank_score": None, "above_threshold": True}])
    body = learning.export_learned_suggestions("usr-2").body.decode("utf-8-sig")
    table = [ln for ln in body.splitlines() if not ln.lstrip("\"").startswith("#")]
    assert table[0].startswith("ID,rank,title") and table[1].startswith("LR7,1,T,")


def test_the_pooled_lists_the_question_sources_and_the_report_name_the_id():
    from api.extraction_report import _author
    from api.pooling import _who, pooled_label_rows
    from api.questions import question_markdown
    s = {"article_id": 42, "first_author": "Smith", "year": 2021}
    assert _who(s) == "Smith 2021 [LR42]" and _author(s) == "Smith 2021 [LR42]"
    assert _who({"first_author": "Roe", "year": 2020}) == "Roe 2020"
    row = pooled_label_rows([{"sheet": "human_susc", "group": "sex", "label": "male", "k": 1, "events_total": 3,
                              "n_total": 10, "studies": [{**s, "x": 3, "n": 10}]}])[0]
    assert "Smith 2021 [LR42]: 3/10" in row
    md = question_markdown({"question": "Q", "answer": "A", "sources": [
        {"title": "Paper", "year": 2025, "doi": "10.1/x", "document_id": 42}]})
    assert "1. Paper. 2025. https://doi.org/10.1/x [LR42]" in md


# ── The corpus search finds an article by its ID ────────────────────────────
def test_the_corpus_search_finds_an_article_by_its_id_and_only_that_one(seeded):
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    got = c.get(f"/user-scenarios/{SID}/corpus", params={"q": "lr9701"}).json()
    assert [a["id"] for a in got["articles"]] == [9701] and got["filtered_total"] == 1
    # LR970 is a prefix of six IDs and the ID of none.
    assert c.get(f"/user-scenarios/{SID}/corpus", params={"q": "LR970"}).json()["filtered_total"] == 0
    both = c.get(f"/user-scenarios/{SID}/corpus", params={"q": "LR9702 threshold"}).json()
    assert [a["id"] for a in both["articles"]] == [9702]


# ── What the papers report, item by item ────────────────────────────────────
def _get(**params):
    from fastapi.testclient import TestClient
    return TestClient(main.app).get(f"/user-scenarios/{SID}/extraction/coverage/export", params=params)


def _sheet(content, name):
    ws = openpyxl.load_workbook(io.BytesIO(content))[name]
    head = [c.value for c in ws[1]]
    return [dict(zip(head, (c.value for c in r), strict=True)) for r in ws.iter_rows(min_row=2)]


def test_an_item_exports_the_papers_that_report_it_with_their_values(extracted):
    """9701 and 9702 report sex (the card says 2); 9704, below the threshold, and 9705, excluded,
    carry the flag too and are never in the file."""
    r = _get(item="sex_gender", which="reports", format="xlsx")
    assert r.status_code == 200, r.text
    assert 'filename="extraction_sex_gender_reports_' in r.headers["content-disposition"]
    assert r.headers["x-article-count"] == "2"
    papers = _sheet(r.content, "Sex or gender")
    assert [p["ID"] for p in papers] == ["LR9702", "LR9701"]
    first = {p["ID"]: p for p in papers}["LR9701"]
    assert first["Read from"] == "Full text" and first["Reports this item (Y/N)"] == "Y"
    assert first["Rows for this item"] == 2 and first["DOI"] == "10.1/9701" and first["Authors"] == "Dressler A"
    assert "sex / Male: 3/10" in first["Values extracted for this item"]
    values = _sheet(r.content, "VALUES")
    assert {v["ID"] for v in values} == {"LR9701", "LR9702"} and {v["Item"] for v in values} == {"Sex or gender"}
    readme = " ".join(str(c.value) for c in openpyxl.load_workbook(io.BytesIO(r.content))["README"]["A"])
    assert "ALL the 4 relevant articles" in readme and "2 of the 3 extracted papers report it" in readme


def test_the_papers_that_do_not_report_it_are_the_other_extracted_ones(extracted):
    r = _get(item="sex_gender", which="missing", format="csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
    # 9706 is relevant but not extracted: it neither reports nor lacks anything.
    assert [x["ID"] for x in rows] == ["LR9703"] and rows[0]["Read from"] == "Abstract"
    both = list(csv.DictReader(io.StringIO(_get(item="sex_gender", which="both", format="csv")
                                           .content.decode("utf-8-sig"))))
    assert [(x["ID"], x["Reports this item (Y/N)"]) for x in both] == [("LR9702", "Y"), ("LR9701", "Y"), ("LR9703", "N")]
    assert list(both[0])[:3] == ["ID", "Title", "Year"]


def test_every_item_has_its_sheet_and_each_sheet_holds_what_its_card_counts(extracted):
    d = extraction.extraction_digest(SID)
    r = _get(item="all", which="reports", format="xlsx")
    assert r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames[0] == "README" and wb.sheetnames[-1] == "VALUES"
    assert len(wb.sheetnames) == len(extraction.COVERAGE_KEYS) + 2
    for key in extraction.COVERAGE_KEYS:
        title = extraction_items._sheet_title(key, main.item_labels("en"))
        assert wb[title].max_row - 1 == d["coverage"][key], key
    # Asked for the papers that report each item, a paper lists its rows only under the items it flags.
    assert {v["Item"] for v in _sheet(r.content, "VALUES")} == {"Sex or gender"}
    every = list(csv.DictReader(io.StringIO(_get(item="all", which="both", format="csv").content.decode("utf-8-sig"))))
    assert list(every[0])[:2] == ["ID", "Item"] and len(every) == 3 * len(extraction.COVERAGE_KEYS)
    occ_9702 = next(x for x in every if x["ID"] == "LR9702" and x["Item"] == "Occupation")
    assert occ_9702["Reports this item (Y/N)"] == "N" and occ_9702["Values extracted for this item"] == "occupation / farmer"


def test_a_bad_request_says_what_is_accepted(extracted):
    assert _get(item="nope").status_code == 400
    assert _get(item="age", which="some").status_code == 400
    assert _get(item="age", format="pdf").status_code == 400
    from fastapi.testclient import TestClient
    assert TestClient(main.app).get("/user-scenarios/nope/extraction/coverage/export?item=age").status_code == 404


# ── Pure parts ──────────────────────────────────────────────────────────────
def test_a_row_belongs_to_an_item_by_codebook_group_by_its_words_or_by_its_sheet():
    about = extraction_items.row_is_about
    assert about("sex_gender", {"sheet": "human_susc", "group": "Gender"})
    assert about("age", {"sheet": "human_susc", "l1": "age", "group": "years"})
    assert not about("age", {"sheet": "human_susc", "group": "percentage"})     # a word, not a substring
    assert about("vaccination", {"sheet": "human_susc", "group": "immune status", "covariate": "vaccinated"})
    assert about("ppe", {"sheet": "human_exp", "group": "practice", "covariate": "wore a mask"})
    assert about("human_testing", {"sheet": "human_susc", "group": "serology", "covariate": "IgG"})
    assert about("animal_host", {"sheet": "animal", "group": "species"})
    assert not about("sex_gender", {"sheet": "animal", "group": "sex"})        # the sex of a cat is not this item
    assert about("vector", {"sheet": "vector"}) and about("environment", {"sheet": "env"})


def test_a_title_that_looks_like_a_formula_stays_text():
    paper = {"id": 1, "ref": "LR1", "title": "=HYPERLINK(\"x\")", "year": 2020, "authors": "", "doi": "",
             "pmid": "", "read_from": "", "reports": True, "rows": []}
    wb = openpyxl.load_workbook(io.BytesIO(extraction_items.build_items_workbook(
        {"age": [paper]}, main.item_labels("en"), ["readme"])))
    cell = wb["Age"]["B2"]
    assert cell.value == "=HYPERLINK(\"x\")" and cell.data_type == "s"
    assert "'=HYPERLINK" in extraction_items.build_items_csv({"age": [paper]}, main.item_labels("en"))
