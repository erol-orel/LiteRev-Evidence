"""The PRISMA 2020 diagram can be exported, and the file shows the card's numbers.

The PRISMA card drew the flow on screen and nothing else: a review going to a journal redrew
it by hand. `GET /user-scenarios/{id}/prisma/export?format=svg|png|docx` draws it from the
PRISMA route's own answer. These tests seed a scenario, read the route, and check that every
number the SVG shows is the field of that answer it names (`data-field`), that the SVG parses,
that the PNG is a PNG, and that the Word file opens with python-docx and carries the same
numbers in its table.
"""
import io
import json
import re
import xml.etree.ElementTree as ET

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import main
from api import review

SID = "usr-prisma-export"
IDS = list(range(9460, 9472))           # 12 articles, a range no other test seeds


@pytest.fixture()
def seeded(db_conn, engine):
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM fulltext_screening WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Influenza & wastewater', 'q', 'boolean', '{}')", (SID,))
        for k, i in enumerate(IDS):
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, is_duplicate, "
                        "project_context) VALUES (%s, %s, %s, %s, false, 'literev')",
                        (i, f"Article {i}", "an abstract long enough to be scored" if k < 10 else None,
                         "pubmed" if k % 2 else "openalex"))
        # Six above the threshold, four below, two without an abstract; two excluded with a
        # reason, one included by hand below the threshold.
        for k, i in enumerate(IDS):
            status = {0: "excluded", 1: "excluded", 7: "included"}.get(k)
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, "
                        "screening_status, screening_reason) VALUES (%s, %s, %s, %s, %s)",
                        (SID, i, 0.9 if k < 6 else 0.1, status,
                         "wrong population" if status == "excluded" else None))
    main._store_prisma_identification(SID, main._prisma_identification_figures(
        {"db_cache": 4, "openalex": 9, "pubmed": 7}, 14, 0, 12, removed_not_matching=2))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM fulltext_screening WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (IDS,))


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


def _at(payload, path: str):
    """The value at a dotted path with list indexes (`a.b[0].c`) of the PRISMA answer."""
    node = payload
    for part in path.split("."):
        m = re.fullmatch(r"([^\[]+)(?:\[(\d+)\])?", part)
        node = node[m.group(1)]
        if m.group(2) is not None:
            node = node[int(m.group(2))]
    return node


def _assert_no_sub_line_exceeds_its_box(flow):
    """Every sub-line (level 1 or 2) of a box is a part of it: never above the box's own
    number, nor a level-2 line above the level-1 line it sits under."""
    for stage in flow["stages"]:
        for lines in (stage["main"], stage["side"]):
            if not lines:
                continue
            head = lines[0]["n"]
            parent = head
            for ln in lines[1:]:
                if ln["level"] == 0:
                    parent = ln["n"]
                    continue
                if head is not None and ln["n"] is not None:
                    assert ln["n"] <= head, (stage["label"], ln["field"], ln["n"], head)
                if ln["level"] == 1:
                    parent = ln["n"]
                elif parent is not None and ln["n"] is not None:
                    assert ln["n"] <= parent, (stage["label"], ln["field"], ln["n"], parent)


def _svg_numbers(svg: bytes) -> dict[str, int]:
    root = ET.fromstring(svg)
    ns = "{http://www.w3.org/2000/svg}"
    out = {}
    for t in root.iter(f"{ns}text"):
        if t.get("data-field"):
            n = int(t.get("data-n"))
            assert f"n = {n:,}" in t.text, (t.get("data-field"), t.text)
            out[t.get("data-field")] = n
    return out


def test_every_number_of_the_svg_is_the_field_of_the_prisma_answer_it_names(seeded):
    c = _client()
    prisma = c.get(f"/user-scenarios/{SID}/prisma").json()
    r = c.get(f"/user-scenarios/{SID}/prisma/export?format=svg")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert f'filename="prisma_{SID}.svg"' in r.headers["content-disposition"]
    numbers = _svg_numbers(r.content)
    for field, n in numbers.items():
        assert _at(prisma, field) == n, field
    # The boxes of the flow are all there, from the identification to the inclusion.
    for field in ("identification.total_records", "identification.by_source.pubmed",
                  "identification.by_source.openalex", "identification.records_identified_library",
                  "identification.duplicates_removed", "identification.removed_not_matching",
                  "identification.records_screened", "semantic_screening.above_threshold",
                  "semantic_screening.below_threshold", "semantic_screening.no_abstract",
                  "manual_curation.excluded", "manual_curation.excluded_by_reason[0].articles",
                  "manual_curation.pending", "eligibility.fulltext_assessed", "included.total_included",
                  "evidence.manually_rescued"):
        assert field in numbers, field
    assert numbers["identification.total_records"] == 20
    assert numbers["manual_curation.excluded"] == 2 and numbers["manual_curation.included"] == 1
    # The local library is not counted among the databases.
    assert "identification.by_source.db_cache" not in numbers
    root = ET.fromstring(r.content)
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert "PRISMA 2020" in "".join(root.itertext())


def test_the_svg_speaks_french_when_asked(seeded):
    r = _client().get(f"/user-scenarios/{SID}/prisma/export?format=svg&lang=fr")
    text = "".join(ET.fromstring(r.content).itertext())
    assert "Diagramme de flux PRISMA 2020" in text and "Enregistrements identifiés" in text


def test_the_png_is_a_png_of_the_diagram(seeded):
    pytest.importorskip("matplotlib")
    pil = pytest.importorskip("PIL.Image")
    r = _client().get(f"/user-scenarios/{SID}/prisma/export?format=png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    img = pil.open(io.BytesIO(r.content))
    flow = review.prisma_flow(_client().get(f"/user-scenarios/{SID}/prisma").json())
    lay = review.prisma_layout(flow)
    assert img.size == (lay["width"] * 2, lay["height"] * 2)      # drawn at twice the SVG's pixels


def test_the_word_file_opens_and_its_table_holds_the_same_numbers(seeded):
    docx = pytest.importorskip("docx")
    c = _client()
    prisma = c.get(f"/user-scenarios/{SID}/prisma").json()
    r = c.get(f"/user-scenarios/{SID}/prisma/export?format=docx")
    assert r.status_code == 200
    assert r.headers["content-type"] == review._PRISMA_MEDIA["docx"]
    doc = docx.Document(io.BytesIO(r.content))
    assert doc.paragraphs[0].text == "PRISMA 2020 flow diagram"
    table = doc.tables[0]
    rows = [[cell.text for cell in row.cells] for row in table.rows][1:]
    flow = review.prisma_flow(prisma)
    expected = [(st["label"], ln) for st in flow["stages"] for ln in st["main"] + st["side"]]
    assert len(rows) == len(expected)
    for (stage, item, n), (label, ln) in zip(rows, expected, strict=True):
        assert stage == label and item.strip() == ln["text"]
        if ln["n"] is None:
            assert n == ""
        else:
            assert int(n.replace(",", "")) == ln["n"] == _at(prisma, ln["field"])
    # The picture is in the file, when matplotlib can draw it.
    if review.prisma_png(flow) is not None:
        assert any(rel.reltype.endswith("/image") for rel in doc.part.rels.values())


def test_a_format_it_does_not_make_is_refused(seeded):
    assert _client().get(f"/user-scenarios/{SID}/prisma/export?format=pdf").status_code == 422
    assert _client().get("/user-scenarios/usr-no-such/prisma/export").status_code == 404


def test_without_matplotlib_the_png_says_so_and_the_word_file_keeps_its_table(seeded, monkeypatch):
    from conftest import patch_app
    patch_app(monkeypatch, "prisma_png", lambda flow, scale=2.0: None)
    c = _client()
    r = c.get(f"/user-scenarios/{SID}/prisma/export?format=png")
    assert r.status_code == 501 and r.json()["detail"]["code"] == "png_unavailable"
    docx = pytest.importorskip("docx")
    doc = docx.Document(io.BytesIO(c.get(f"/user-scenarios/{SID}/prisma/export?format=docx").content))
    assert doc.tables and "matplotlib" in "\n".join(p.text for p in doc.paragraphs)


def test_the_flow_shows_only_fields_of_the_answer():
    """Pure: a field the answer does not carry is no line, and a full-text stage with a
    vote gets its box with the reasons."""
    p = {"scenario_id": "s", "scenario_title": "T",
         "identification": {"total_records": 10, "by_source": {"pubmed": 10}, "records_screened": 9,
                            "duplicates_removed": 1, "figures_from": "corpus"},
         "semantic_screening": {"threshold": 0.45, "above_threshold": 5, "below_threshold": 4},
         "manual_curation": {"included": 0, "excluded": 0, "pending": 9, "excluded_by_reason": [],
                             "screening_complete": False, "screened": 0, "to_screen": 9},
         "eligibility": {"fulltext_stage": True, "fulltext_assessed": 5, "fulltext_excluded": 2,
                         "fulltext_included": 3, "fulltext_awaiting": 0,
                         "fulltext_excluded_by_reason": [{"reason": "wrong_design", "articles": 2}]},
         "evidence": {"ai_auto_selected": 5, "manually_rescued": 0},
         "included": {"total_included": 3}}
    flow = review.prisma_flow(p)
    fields = {ln["field"] for st in flow["stages"] for ln in st["main"] + st["side"] if ln["field"]}
    assert "identification.removed_not_matching" not in fields          # figures_from=corpus
    assert "eligibility.fulltext_excluded_by_reason[0].articles" in fields
    labels = [ln["text"] for ln in flow["stages"][2]["side"]]
    assert "Wrong study design" in labels
    assert flow["notes"] == ["Screening in progress: 0 of 9 records judged."]
    # A review searched twice: the sums over every search, databases and library apart.
    p["identification"].update(rounds_count=2, records_identified_databases_all=30,
                               records_identified_library_all=6)
    lines = {ln["field"]: ln for ln in review.prisma_flow(p)["stages"][0]["main"]}
    assert lines["identification.records_identified_databases_all"]["n"] == 30
    assert lines["identification.records_identified_library_all"]["text"].startswith("From the local library")
    assert chr(0x2014) not in json.dumps(flow, ensure_ascii=False)     # no em dash in the file


def _voted_payload():
    """The figures of a review whose full-text stage has a vote: 467 records in the evidence
    set, 400 of them with a full text, but only the 30 retained at title and abstract enter
    the full-text stage, which included 12. The evidence split (450 selected, 17 rescued)
    and the full texts retrieved are counted over the 467."""
    return {"scenario_id": "s", "scenario_title": "T",
            "identification": {"total_records": 900, "by_source": {"pubmed": 500, "openalex": 400},
                               "records_screened": 800, "duplicates_removed": 100,
                               "figures_from": "corpus"},
            "semantic_screening": {"threshold": 0.45, "above_threshold": 480, "below_threshold": 320},
            "manual_curation": {"included": 30, "excluded": 300, "pending": 470,
                                "excluded_by_reason": [{"reason": "wrong population", "articles": 300}],
                                "screening_complete": False, "screened": 330, "to_screen": 800},
            "eligibility": {"fulltext_stage": True, "fulltext_assessed": 30, "fulltext_retrieved": 400,
                            "fulltext_not_retrieved": 67, "fulltext_excluded": 10, "fulltext_included": 12,
                            "fulltext_awaiting": 8,
                            "fulltext_excluded_by_reason": [{"reason": "wrong_design", "articles": 6},
                                                            {"reason": "wrong_outcome", "articles": 4}]},
            "evidence": {"total": 467, "ai_auto_selected": 450, "manually_rescued": 17, "with_fulltext": 400},
            "included": {"total_included": 12, "fulltext_awaiting": 8}}


def test_with_a_full_text_vote_no_sub_line_exceeds_its_box():
    """Pure. Once the full-text stage has a vote, its boxes are its own figures, as the card
    shows them (PrismaFullTextCard): the records it assessed, of which those awaiting a
    vote, the excluded with their reasons, the studies it included. The full texts retrieved
    and the evidence split, counted over the evidence set, are no sub-lines of them."""
    flow = review.prisma_flow(_voted_payload())
    _assert_no_sub_line_exceeds_its_box(flow)
    eligibility, included = flow["stages"][2], flow["stages"][3]
    assert [ln["field"] for ln in eligibility["main"]] == ["eligibility.fulltext_assessed",
                                                           "eligibility.fulltext_awaiting"]
    assert [ln["field"] for ln in eligibility["side"]] == [
        "eligibility.fulltext_excluded", "eligibility.fulltext_excluded_by_reason[0].articles",
        "eligibility.fulltext_excluded_by_reason[1].articles"]
    assert [ln["field"] for ln in included["main"]] == ["included.total_included"]
    assert included["main"][0]["n"] == 12
    # Before any vote, the same boxes keep their figures of before, each part of its box.
    p = _voted_payload()
    p["eligibility"] = {"fulltext_stage": False, "fulltext_assessed": 467, "fulltext_retrieved": 400,
                        "fulltext_not_retrieved": 67, "fulltext_excluded": 0}
    p["included"] = {"total_included": 467}
    flow = review.prisma_flow(p)
    _assert_no_sub_line_exceeds_its_box(flow)
    assert [ln["field"] for ln in flow["stages"][2]["main"]] == [
        "eligibility.fulltext_assessed", "eligibility.fulltext_retrieved", "eligibility.fulltext_not_retrieved"]
    assert [ln["field"] for ln in flow["stages"][3]["main"]] == [
        "included.total_included", "evidence.ai_auto_selected", "evidence.manually_rescued"]


def test_the_totals_over_every_search_are_no_part_of_this_searchs_total():
    """Pure. A review searched twice: the sums over both searches can exceed the records of
    this one, so they are lines of their own (level 0), as the card sets them apart."""
    p = _voted_payload()
    p["identification"].update(rounds_count=2, records_identified_databases_all=1500,
                               records_identified_library_all=40)
    flow = review.prisma_flow(p)
    _assert_no_sub_line_exceeds_its_box(flow)
    lines = {ln["field"]: ln for ln in flow["stages"][0]["main"]}
    assert lines["identification.records_identified_databases_all"]["level"] == 0
    assert lines["identification.records_identified_library_all"]["level"] == 0


def test_the_exported_diagram_of_a_review_with_a_full_text_vote_closes(seeded):
    """Through the route: one full-text vote on the record included at title and abstract,
    and every number of the SVG is a field of the answer, no sub-line above its box."""
    with seeded.cursor() as cur:
        cur.execute("INSERT INTO fulltext_screening (scenario_id, document_id, reviewer_1_status, "
                    "reviewer_2_status, final_status) VALUES (%s, %s, 'included', 'included', 'included')",
                    (SID, IDS[7]))
    c = _client()
    prisma = c.get(f"/user-scenarios/{SID}/prisma").json()
    assert prisma["eligibility"]["fulltext_stage"] is True
    assert prisma["eligibility"]["fulltext_assessed"] == 1
    # The evidence set is larger than what the full-text stage assessed: the very case where
    # its split and its full texts, as sub-lines, exceeded their boxes.
    assert prisma["evidence"]["total"] > prisma["eligibility"]["fulltext_assessed"]
    flow = review.prisma_flow(prisma)
    _assert_no_sub_line_exceeds_its_box(flow)
    numbers = _svg_numbers(c.get(f"/user-scenarios/{SID}/prisma/export?format=svg").content)
    for field, n in numbers.items():
        assert _at(prisma, field) == n, field
    assert numbers["included.total_included"] == 1
    assert "evidence.ai_auto_selected" not in numbers and "eligibility.fulltext_retrieved" not in numbers
