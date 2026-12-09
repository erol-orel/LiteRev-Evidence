"""The design an indexer curated comes before the one a model wrote (lot A2, 9 December 2026).

PubMed's publication types ("Randomized Controlled Trial", "Systematic Review", "Case Reports")
are assigned by NLM's indexers from the full text. The design LiteRev charted and graded was
the PICO pass's reading of the abstract, else the metadata pass's: two model readings, and no
fetcher kept the curated one. Now the search keeps it (`publication_type`), and
`study_design.raw_design_sql` reads it first. The PICO still refines it within the same family
(a systematic review "of cohort studies", whose level depends on what it includes), and still
decides alone where no curated type names a design ("Journal Article", "Review", "Letter").
"""
from __future__ import annotations

import json

import main  # noqa: F401  (the API's modules, loaded in order)

from api.sources import (backfill_publication_types, parse_europepmc, publication_types_text,
                         pubmed_page, pubmed_publication_types)
from api.study_design import classify, curated_design, raw_design, raw_design_sql

XML = b"""<?xml version="1.0"?>
<PubmedArticleSet>
 <PubmedArticle><MedlineCitation><PMID>111</PMID><Article>
  <ArticleTitle>A trial of something</ArticleTitle>
  <Abstract><AbstractText>Long enough abstract for the parser to keep it.</AbstractText></Abstract>
  <PublicationTypeList>
   <PublicationType UI="D016428">Journal Article</PublicationType>
   <PublicationType UI="D016449">Randomized Controlled Trial</PublicationType>
  </PublicationTypeList>
 </Article></MedlineCitation></PubmedArticle>
 <PubmedArticle><MedlineCitation><PMID>222</PMID><Article>
  <ArticleTitle>No types at all</ArticleTitle>
 </Article></MedlineCitation></PubmedArticle>
</PubmedArticleSet>"""


def test_the_types_are_one_string_in_order_each_once():
    assert publication_types_text(["Journal Article", " Review ", "journal article", "", None]) \
        == "Journal Article; Review"
    assert publication_types_text([]) is None


def test_pubmed_and_europe_pmc_records_carry_their_types():
    recs = {r["external_id"]: r for r in pubmed_page(XML).records}
    assert recs["pmid:111"]["publication_type"] == "Journal Article; Randomized Controlled Trial"
    assert recs["pmid:222"]["publication_type"] is None
    assert pubmed_publication_types(XML) == {"111": "Journal Article; Randomized Controlled Trial"}
    payload = {"resultList": {"result": [{
        "pmid": "333", "title": "An EPMC record", "pubYear": "2024",
        "pubTypeList": {"pubType": ["Systematic Review", "Journal Article"]}}]}}
    assert parse_europepmc(payload)[0]["publication_type"] == "Systematic Review; Journal Article"


def test_only_a_type_that_names_a_design_is_curated():
    assert curated_design("Journal Article; Meta-Analysis; Systematic Review") == "Meta-Analysis"
    assert curated_design("Journal Article; Randomized Controlled Trial, Veterinary") \
        == "Randomized Controlled Trial"
    for none in ("Journal Article", "Journal Article; Review", "Letter", "Comment", "", None):
        assert curated_design(none) is None, none
    # Every curated name reads, through `classify`, as the family it names.
    assert classify(curated_design("Randomized Controlled Trial")) == "rct"
    assert classify(curated_design("Systematic Review")) == "synthesis"
    assert classify(curated_design("Case Reports")) == "case_report"
    assert classify(curated_design("Observational Study")) == "observational"


CASES = [
    # (publication_type, pico design, metadata column, expected raw design)
    ("Journal Article; Randomized Controlled Trial", "Cohort study", None, "Randomized Controlled Trial"),
    ("Systematic Review", "Systematic review of cohort studies", None, "Systematic review of cohort studies"),
    ("Observational Study", "Retrospective cohort", None, "Retrospective cohort"),
    ("Observational Study", "Randomized controlled trial", None, "Observational Study"),
    ("Clinical Trial", "Single-arm trial", None, "Single-arm trial"),
    ("Journal Article; Review", "Narrative review", "Other", "Narrative review"),
    ("Letter", "Cross-sectional study", None, "Cross-sectional study"),
    (None, "not specified", "Cohort", "Cohort"),
    ("Meta-Analysis", None, "Cohort", "Meta-Analysis"),
    (None, None, None, ""),
]


def test_the_precedence_in_python():
    for pt, pico, column, expected in CASES:
        assert raw_design(pt, pico, column) == expected, (pt, pico, column)


def test_the_sql_says_what_python_says(db_conn):
    """The same precedence in SQL, row by row, against a real database."""
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 8800 AND 8899")
        for i, (pt, pico, column, _) in enumerate(CASES):
            cur.execute("INSERT INTO literature_document (id, title, source, project_context, "
                        "publication_type, study_design, pico_json) VALUES (%s,%s,'pubmed','literev',%s,%s,%s)",
                        (8800 + i, f"Design {i}", pt, column,
                         json.dumps({"study_design": pico}) if pico is not None else None))
        cur.execute(f"SELECT d.id, {raw_design_sql('d')} FROM literature_document d "
                    "WHERE d.id BETWEEN 8800 AND 8899 ORDER BY d.id")
        got = cur.fetchall()
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 8800 AND 8899")
    assert [g[1] for g in got] == [c[3] for c in CASES]


class _Answer:
    def __init__(self, content: bytes):
        self.content = content


def test_the_catch_up_fills_only_what_is_empty(db_conn):
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 8700 AND 8799")
        cur.execute("INSERT INTO literature_document (id, title, source, project_context, pmid, publication_type) "
                    "VALUES (8700,'a','pubmed','literev','111',NULL), (8701,'b','pubmed','literev','222',NULL), "
                    "(8702,'c','pubmed','literev','111','Editorial'), (8703,'d','crossref','literev',NULL,NULL)")
    asked: list[list[str]] = []

    def fetch(ids):
        asked.append(list(ids))
        return _Answer(XML)
    try:
        dry = backfill_publication_types(after_id=8699, limit=50, fetch=fetch)
        assert dry["dry_run"] and dry["written"] == 0 and dry["typed"] == 1
        assert dry["curated"] == {"Randomized Controlled Trial": 1}
        assert sorted(asked[0]) == ["111", "222"]           # 8702 has a type, 8703 no PMID
        done = backfill_publication_types(apply=True, after_id=8699, limit=50, fetch=fetch)
        assert done["written"] == 1 and done["not_returned"] == 1
        with db_conn.cursor() as cur:
            cur.execute("SELECT id, publication_type FROM literature_document "
                        "WHERE id BETWEEN 8700 AND 8799 ORDER BY id")
            rows = dict(cur.fetchall())
        assert rows[8700] == "Journal Article; Randomized Controlled Trial"
        assert rows[8701] is None and rows[8702] == "Editorial"
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM literature_document WHERE id BETWEEN 8700 AND 8799")
