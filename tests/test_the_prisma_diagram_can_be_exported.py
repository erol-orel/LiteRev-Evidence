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
