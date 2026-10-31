"""The search recall benchmark reads a scenario against a review's own list of studies.

A recall figure needs studies someone else chose: the reference sets are Cochrane reviews of
the CLEF eHealth TAR collection (`benchmarks/recall/`, built by
`scripts/build_recall_references.py`), and `scripts/recall_benchmark.py` finds each of their
studies in a scenario, by PMID, DOI or title, to the furthest stage it reached (library,
scenario, relevant, included), with the reason it stopped. These tests pin the reference
files, the parsers of the collection, the matching and the stages, and the whole read against
the real schema, through the same relevance gate every extraction reads.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REFS = sorted((ROOT / "benchmarks" / "recall").glob("*.json"))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RB = _load("recall_benchmark")
BUILD = _load("build_recall_references")


# ── The reference files ─────────────────────────────────────────────────────────────────


def test_the_benchmark_has_its_eight_reviews():
    assert [p.stem for p in REFS] == sorted(BUILD.DEFAULT_TOPICS)


@pytest.mark.parametrize("path", REFS, ids=lambda p: p.stem)
def test_a_reference_file_says_what_it_holds_and_where_it_comes_from(path):
    ref = json.loads(path.read_text(encoding="utf-8"))
    assert ref["id"] == path.stem and re.fullmatch(r"CD\d{6}", ref["id"])
    assert ref["kind"] in ("Intervention", "DTA", "Qualitative")
    assert ref["title"] and ref["reference_query"]
    inc, scr = ref["included"], ref["screened_in"]
    assert inc, "a review with no included study measures nothing"
    for rec in inc + scr:
        assert re.fullmatch(r"\d{1,9}", rec["pmid"]) and set(rec) == {"pmid", "doi", "title", "year"}
    assert len({r["pmid"] for r in scr}) == len(scr), "a study listed twice"
    assert {r["pmid"] for r in inc} <= {r["pmid"] for r in scr}, \
        "a study kept in the review was kept at screening first"
    assert all(r["title"] for r in scr), "every study resolved through PubMed"
    prov = ref["provenance"]
    assert prov["source"] == "https://github.com/CLEF-TAR/tar" and prov["licence"].startswith("MIT")
    assert prov["commit"] and re.fullmatch(r"[0-9a-f]{40}", prov["commit"])
    assert prov["files"] and all(f.startswith("2019-TAR/") for f in prov["files"])
    assert ref["candidates"] >= len(scr)


# ── Parsing the collection ──────────────────────────────────────────────────────────────

_TOPIC = """Topic: CD011420

Title: Lateral flow urine lipoarabinomannan assay for detecting active tuberculosis

Query:
(test[tiab] OR assay[tiab])
AND (LAM[tiab]) AND 1940/01/01:2015/02/28[crdt]

Pids:
    24571362
    25415288
    999
"""


def test_a_topic_file_is_parsed():
    t = BUILD.parse_topic(_TOPIC)
    assert t["id"] == "CD011420"
    assert t["title"] == "Lateral flow urine lipoarabinomannan assay for detecting active tuberculosis"
    assert t["query"].startswith("(test[tiab]") and t["query"].endswith("[crdt]")
    assert t["pids"] == ["24571362", "25415288", "999"]
    assert BUILD.query_syntax(t["query"]) == "pubmed"


def test_the_qrels_give_the_relevant_ones_of_one_topic():
    qrels = "CD011420 0 24571362 1\nCD011420 0 999 0\nCD000001 0 5 1\nCD011420 0 25415288 1\n"
    assert BUILD.parse_qrels(qrels, "CD011420") == ["24571362", "25415288"]


@pytest.mark.parametrize("query,window", [
    ("x AND 1940/01/01:2015/02/28[crdt]", {"start": "1940-01-01", "end": "2015-02-28", "field": "crdt"}),
    ('limit 16 to ed ="19480101-20170630"', {"start": "1948-01-01", "end": "2017-06-30", "field": "ed"}),
    ('limit 1 to yr="2007 -Current"', {"start": "2007-01-01", "end": None, "field": "yr"}),
    ("exp Bronchiectasis/", {}),
])
def test_the_search_window_is_read_from_the_query(query, window):
    assert BUILD.search_window(query) == window


def test_a_protocol_gives_the_objective_and_the_eligibility():
    xml = ("<root><objective>\nPrimary objectives\nTo assess  the accuracy.</objective>"
           "<type_of_study>We included primary studies.</type_of_study></root>")
    assert BUILD.parse_protocol(xml) == {"objective": "Primary objectives To assess the accuracy.",
                                         "eligibility": "We included primary studies."}
    assert BUILD.parse_protocol("not xml") == {}


def test_the_question_is_the_title_and_the_objective():
    ref = {"title": "Urine LAM for TB.",
           "objective": "Primary objectives To assess the accuracy. Secondary objectives To compare."}
    assert RB.question_of(ref) == "Urine LAM for TB. To assess the accuracy.", "the primary objectives only"
    assert RB.question_of({"title": "Vaccines for preventing typhoid fever"}) == \
        "Vaccines for preventing typhoid fever"


# ── Matching and stages ─────────────────────────────────────────────────────────────────


def test_a_study_is_found_by_pmid_doi_or_title_and_a_duplicate_brings_its_canonical():
    title = "Diagnostic accuracy of a point-of-care urine test for tuberculosis"
    docs = [
        {"id": 1, "pmid": "11"},
        {"id": 2, "external_id": "pmid:12"},
        {"id": 3, "doi": "https://doi.org/10.1/ABC."},
        {"id": 4, "title_norm": RB.norm_title(title)},
        {"id": 5, "pmid": "15", "is_duplicate": True, "canonical_id": 6},
        {"id": 7, "title_norm": "short title"},
    ]
    recs = [{"pmid": "11"}, {"pmid": "12"}, {"pmid": "13", "doi": "10.1/abc"},
            {"pmid": "14", "title": title + "."}, {"pmid": "15"},
            {"pmid": "16", "title": "Short title"}]
    m = RB.match_records(recs, docs)
    assert m == {"11": {1}, "12": {2}, "13": {3}, "14": {4}, "15": {5, 6}, "16": set()}, \
        "a title under 20 characters identifies nothing"


@pytest.mark.parametrize("links,stage,why", [
    ({}, "library", "not in this scenario"),
    ({1: {"status": "included", "relevant": True}}, "included", "included"),
    ({1: {"status": None, "relevant": True}}, "relevant", "relevant"),
    ({1: {"status": "excluded", "relevant": False, "has_abstract": True, "similarity_score": 0.9}},
     "scenario", "excluded"),
    ({1: {"relevant": False, "has_abstract": False, "similarity_score": 0.9}}, "scenario", "no abstract"),
    ({1: {"relevant": False, "has_abstract": True, "similarity_score": 0.31}}, "scenario",
     "similarity 0.310 below the threshold 0.500"),
    ({1: {"relevant": False, "has_abstract": True, "similarity_score": 0.9, "rerank_score": 0.1}},
     "scenario", "rerank score 0.100 below"),
])
def test_the_stage_and_its_reason(links, stage, why):
    st, reason = RB.stage_of({1}, links, 0.5, 0.4)
    assert st == stage and why in reason


def test_a_study_absent_from_the_library_reaches_no_stage():
    assert RB.stage_of(set(), {}, 0.5, 0.0)[0] is None


def test_recall_per_stage_and_pooled():
    s = RB.summarise(4, ["included", "relevant", "library", None])
    assert s["reached"] == {"library": 3, "scenario": 2, "relevant": 2, "included": 1}
    assert s["recall"] == {"library": 0.75, "scenario": 0.5, "relevant": 0.5, "included": 0.25}
    p = RB.pool([{"summary": s}, {"summary": RB.summarise(1, ["relevant"])}])
    assert p["studies"] == 5 and p["micro"]["relevant"] == 0.6
    assert p["macro"]["relevant"] == 0.75, "the mean of 0.5 and 1.0"


# ── The whole read, against the real schema ────────────────────────────────────────────

SID = "usr-recall-bench"
BASE = 8_810_000


@pytest.fixture()
def seeded(db_conn):
    pytest.importorskip("fastapi")
    import main
    from conftest import ensure_document_columns
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        main._ensure_scenario_settings_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("title_norm", "TEXT"), ("doi", "TEXT"), ("pmid", "TEXT"),
                         ("external_id", "TEXT"), ("abstract", "TEXT"), ("source", "TEXT"),
                         ("is_duplicate", "BOOLEAN DEFAULT FALSE"), ("canonical_id", "BIGINT")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"), ("rerank_score", "DOUBLE PRECISION"),
                         ("screening_status", "TEXT"), ("reviewer_1_status", "VARCHAR(20)"),
                         ("reviewer_2_status", "VARCHAR(20)"), ("kappa_final_status", "VARCHAR(20)")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        abstract = "A prospective study of the diagnostic accuracy of the assay in adults. " * 3
        title = "Value of urine lipoarabinomannan grade for clinic-based screening"
        docs = [  # id, pmid, external_id, doi, title, abstract, is_duplicate, canonical_id
            (1, "1001", None, None, "Study A on urine LAM accuracy in adults", abstract, False, None),
            (2, None, None, "https://doi.org/10.9/b", "Study B with another title here", abstract, False, None),
            (3, None, None, None, title, abstract, False, None),
            (4, None, "pmid:1004", None, "Study D, the duplicate record", abstract, True, BASE + 5),
            (5, None, None, None, "Study D, the record that was kept", abstract, False, None),
            (6, "1005", None, None, "Study E, in the library only", abstract, False, None),
            (7, "1007", None, None, "Study G with no abstract at all", None, False, None),
            (8, "1008", None, None, "Study H that a reviewer excluded", abstract, False, None),
            (9, "9999", None, None, "Another article of the corpus, relevant", abstract, False, None),
        ]
        for i, pmid, ext, doi, t, ab, dup, can in docs:
            cur.execute(
                "INSERT INTO literature_document (id, pmid, external_id, doi, title, title_norm, abstract,"
                " source, is_duplicate, canonical_id) VALUES (%s,%s,%s,%s,%s,%s,%s,'test',%s,%s)",
                (BASE + i, pmid, ext, doi, t, RB.norm_title(t), ab, dup, can))
        for i, sim, status in ((1, 0.9, "included"), (2, 0.8, None), (3, 0.2, None), (5, 0.7, None),
                               (7, 0.9, None), (8, 0.9, "excluded"), (9, 0.95, None)):
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score,"
                        " screening_status) VALUES (%s,%s,%s,%s)", (SID, BASE + i, sim, status))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Benchmark CD011420', 'urine LAM', 'hybrid', '{}')", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, "
                    "similarity_threshold_set_at) VALUES (%s, 0.5, now())", (SID,))
    ref = {"id": "CD011420", "title": "Urine LAM", "kind": "DTA", "_path": "x.json", "_sha256": "0" * 64,
           "included": [
               {"pmid": "1001", "doi": None, "title": "Study A", "year": 2014},
               {"pmid": "1002", "doi": "10.9/B", "title": "Not the same title at all", "year": 2014},
               {"pmid": "1003", "doi": None, "title": title + ".", "year": 2015},
               {"pmid": "1004", "doi": None, "title": None, "year": 2015},
               {"pmid": "1005", "doi": None, "title": None, "year": 2013},
               {"pmid": "1006", "doi": None, "title": "Nowhere to be found in this library", "year": 2012},
               {"pmid": "1007", "doi": None, "title": None, "year": 2012},
               {"pmid": "1008", "doi": None, "title": None, "year": 2012},
           ]}
    yield ref
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN %s AND %s", (BASE, BASE + 99))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        if created:
            cur.execute("DROP TABLE IF EXISTS document_chunk")


def test_the_scenario_is_read_to_the_furthest_stage_of_each_study(seeded, monkeypatch):
    import main
    monkeypatch.setattr(RB, "_provenance", lambda conn, sid: {"scenario": {"id": sid}})
    with main.engine.connect() as conn:
        out = RB.score_one(conn, seeded, SID, "included")
    stages = {s["pmid"]: s["stage"] for s in out["studies"]}
    assert stages == {"1001": "included", "1002": "relevant", "1003": "scenario", "1004": "relevant",
                      "1005": "library", "1006": None, "1007": "scenario", "1008": "scenario"}
    why = {s["pmid"]: s["why"] for s in out["studies"]}
    assert "below the threshold 0.500" in why["1003"]
    assert "no abstract" in why["1007"] and "excluded" in why["1008"]
    assert "not in the library" in why["1006"]
    assert out["summary"]["reached"] == {"library": 7, "scenario": 6, "relevant": 3, "included": 1}
    assert out["threshold"]["threshold"] == 0.5
    assert out["corpus"] == {"records": 7, "relevant": 4, "included": 1}
