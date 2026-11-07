"""The concepts of every article are a table, and the Corpus tab filters by them.

The audit of 5 November 2026 (section 2, "Rethought") asked for the concepts in a table, one
row per (article, concept), so that counts and filters are computed in SQL over every relevant
paper, always fresh; and for a concept filter in the Corpus tab, ready to screen or export.
The concept map's hint pointed to that filter before it existed. Pinned here:

- a row is exactly what the map reads in its article (`_article_concepts`), with its key
  (`concept_index_key`): the filter, the export and the map agree; a duplicate has none;
- the counts of a scenario's concepts are its relevant papers (above the threshold or included
  by hand, without an abstract too), never an excluded or a below-threshold one, nor a
  duplicate: the count the map gives each node;
- whoever writes an article's columns, the database marks it, and the next read sees it; a
  read never misses a relevant article the worker has not reached yet;
- the one-time backfill walks the library and gives every older article its rows, and a new
  version of the reading reads them all again;
- the corpus list keeps the papers carrying any or all of the concepts picked, and a bulk
  exclusion on that filtered set touches exactly those papers.
"""
from __future__ import annotations

import inspect
import json

import pytest

pytest.importorskip("fastapi")

from api import concept_table as CT
from api import knowledge_graph as KG
from api import schema_boot as SB
from conftest import WRITE_HEADERS as KEY, app_client as _client, patch_app

SID = "usr-concept-table"
ABSTRACT = ("A prospective study of dengue transmission in an urban setting, with entomological "
            "surveillance of the vectors and serology of the human cases over three seasons.")


def _concepts(*items: tuple[str, str, str]) -> str:
    return json.dumps({"v": 2, "concepts": [{"t": t, "en": en, "fr": fr} for t, en, fr in items]})


DENGUE = ("pathogen", "dengue virus", "virus de la dengue")
ALBOPICTUS = ("vector", "Aedes albopictus", "Aedes albopictus")
#: id: (similarity, status, abstract, duplicate, concepts_json, keywords, country, pico_json, metadata_json)
DOCS = {
    # Relevant: three AI concepts, the place given twice, a design, author keywords.
    99501: (0.90, None, ABSTRACT, False, _concepts(DENGUE, ALBOPICTUS, ("place", "IT", "IT")),
            "Dengue; Humans; vector control", "IT", {"study_design": "prospective cohort"}, None),
    # Relevant: the same pathogen spelled otherwise (one key), a country and a setting in metadata.
    99502: (0.80, None, ABSTRACT, False, _concepts(("pathogen", "Dengue Virus", "virus de la dengue"),
                                                   ("outcome", "mortality", "mortalité")),
            None, None, None, {"country": "FR", "setting": "hospital"}),
    # Relevant: another pathogen, the same vector.
    99503: (0.70, None, ABSTRACT, False, _concepts(("pathogen", "chikungunya virus", "virus du chikungunya"),
                                                   ALBOPICTUS), None, None, None, None),
    # Below the threshold: in the corpus list, never in a relevant count.
    99504: (0.20, None, ABSTRACT, False, _concepts(DENGUE), None, None, None, None),
    # Excluded by a reviewer: never relevant, whatever its score.
    99505: (0.95, "excluded", ABSTRACT, False, _concepts(DENGUE), None, None, None, None),
    # Included by hand without an abstract: relevant, and counted.
    99506: (None, "included", None, False, _concepts(DENGUE), None, "BR", None, None),
    # A duplicate: no row at all.
    99507: (0.90, None, ABSTRACT, True, _concepts(DENGUE), None, None, None, None),
    # Relevant, no concept at all.
    99508: (0.60, None, ABSTRACT, False, None, None, None, None, None),
    # Below the threshold, no abstract, pending: what a rule on the abstract reaches.
    99509: (0.10, None, None, False, _concepts(DENGUE), None, None, None, None),
}
RELEVANT = {99501, 99502, 99503, 99506, 99508}


@pytest.fixture()
def corpus(db_conn, monkeypatch):
    patch_app(monkeypatch, "_maybe_autorerank", lambda sid: False)
    monkeypatch.setattr(CT, "_WALK", {"done": False, "after": 0})
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters)"
                    " VALUES (%s, 'Concept table', 'dengue', 'boolean', '{}')", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45)", (SID,))
        for doc_id, (sim, status, abstract, dup, cj, kw, country, pico, meta) in DOCS.items():
            cur.execute(
                "INSERT INTO literature_document (id, title, abstract, source, project_context, is_duplicate,"
                " concepts_json, keywords, country, pico_json, metadata_json)"
                " VALUES (%s, %s, %s, 'pubmed', 'literev', %s, %s, %s, %s, %s, %s)",
                (doc_id, f"Paper {doc_id}", abstract, dup, cj, kw, country,
                 json.dumps(pico) if pico else None, json.dumps(meta) if meta else None))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status)"
                        " VALUES (%s, %s, %s, %s)", (SID, doc_id, sim, status))
    yield db_conn


def _rows(conn, doc_id: int) -> set[tuple]:
    with conn.cursor() as cur:
        cur.execute("SELECT type, concept_key, label_en, label_fr, source FROM document_concepts"
                    " WHERE document_id = %s", (doc_id,))
        return set(cur.fetchall())


def _doc(conn, doc_id: int) -> dict:
    with conn.cursor() as cur:
        cur.execute(f"SELECT {CT._DOC_COLUMNS} FROM literature_document WHERE id = %s", (doc_id,))
        cols = [d.name for d in cur.description]
        return dict(zip(cols, cur.fetchone(), strict=True))


def _stale(conn) -> set[int]:
    with conn.cursor() as cur:
        cur.execute("SELECT document_id FROM document_concepts_state WHERE stale")
        return {r[0] for r in cur.fetchall()}


# ── Pure ─────────────────────────────────────────────────────────────────────
def test_a_row_is_what_the_map_reads_in_its_article():
    row = {"concepts_json": _concepts(DENGUE, ("place", "it", "it")), "keywords": "Malaria; Humans",
           "country": "IT", "pico_json": {"study_design": "randomised controlled trial"},
           "metadata_json": {"setting": "community"}}
    got = CT.concept_rows_of(row)
    assert [(t, k) for t, k, *_ in got] == [(t, k) for t, k, _lab in KG._article_concepts(row)]
    assert {(t, k, src) for t, k, _en, _fr, src in got} == {
        ("pathogen", "dengue virus", "annotation"), ("place", "IT", "annotation"),
        ("design", "randomised trial", "fields"), ("setting", "community", "fields"),
        ("topic", "malaria", "keywords")}
    # The key of every row is the one the map, its export and the narrowing look a label up by.
    for t, k, en, _fr, _src in got:
        assert KG.concept_index_key(t, en) == (t, k)
    assert CT.concept_rows_of({**row, "is_duplicate": True}) == []


def test_the_filter_reads_the_key_of_the_map_and_combines_with_or_and_and():
    sql, params = CT.concept_filter_sql([("pathogen", "Dengue Virus"), ("vector", "Aedes albopictus")], "any")
    assert sql.startswith("d.id IN (SELECT") and "HAVING" not in sql
    assert sorted(params.values()) == sorted(["pathogen", "dengue virus", "vector", "aedes albopictus"])
    sql_all, _ = CT.concept_filter_sql([("pathogen", "dengue virus"), ("vector", "Aedes albopictus")], "all")
    assert "HAVING COUNT(DISTINCT cf_v.g) = 2" in sql_all
    # Two spellings of one concept are one concept: "all" over them asks for it once.
    one, p1 = CT.concept_filter_sql([("pathogen", "dengue virus"), ("pathogen", "DENGUE VIRUS")], "all")
    assert "HAVING" not in one and len(p1) == 2
    assert CT.concept_filter_sql([], "any") == ("", {})
    assert CT.concepts_phrase([("pathogen", "dengue virus"), ("place", "IT")], "all") == \
        "dengue virus (pathogen) and IT (place)"


def test_the_table_is_created_at_startup_and_its_step_runs_free_in_every_cycle():
    assert SB._ensure_document_concepts in SB.STARTUP_SCHEMA
    steps = [f.__name__ for f in SB.STARTUP_SCHEMA]
    assert steps.index("_ensure_document_concepts") > max(
        steps.index("_ensure_dedup_columns"), steps.index("_ensure_bibliographic_columns"))
    ddl = " ".join(SB.document_concepts_ddl())
    assert "PRIMARY KEY (document_id, type, concept_key)" in ddl
    assert "ON document_concepts (type, concept_key)" in ddl
    for column in ("concepts_json", "pico_json", "metadata_json", "keywords", "country", "study_design"):
        assert column in SB.CONCEPT_SOURCE_COLUMNS, column
    cycle = inspect.getsource(SB._enrichment_cycle)
    assert cycle.index("concept_index_step()") < cycle.index('os.getenv("OPENAI_API_KEY")'), \
        "the table costs no model call: it is kept without a key"


# ── With a database ──────────────────────────────────────────────────────────
def test_the_table_holds_every_article_as_the_map_reads_it(corpus):
    assert _stale(corpus) >= set(DOCS), "an article is inserted stale, by the database itself"
    done = CT.concept_index_step()
    assert done["indexed"] >= len(DOCS)
    for doc_id in DOCS:
        want = set(CT.concept_rows_of(_doc(corpus, doc_id)))
        assert _rows(corpus, doc_id) == want, doc_id
    assert _rows(corpus, 99507) == set(), "a duplicate has no row"
    assert _rows(corpus, 99508) == set()
    assert ("pathogen", "dengue virus", "Dengue Virus", "virus de la dengue", "annotation") in _rows(corpus, 99502)
    assert ("place", "FR", "FR", "FR", "fields") in _rows(corpus, 99502)
    assert ("topic", "vector control", "vector control", "vector control", "keywords") in _rows(corpus, 99501)
    assert not (_stale(corpus) & set(DOCS))
    with corpus.cursor() as cur:
        cur.execute("SELECT DISTINCT version FROM document_concepts_state WHERE document_id = ANY(%s)", (list(DOCS),))
        assert [r[0] for r in cur.fetchall()] == [CT.CONCEPT_TABLE_VERSION]


def test_the_counts_are_the_relevant_papers_and_the_map_s(corpus, monkeypatch):
    # No worker has run: the read indexes the relevant papers itself, and says what waits.
    monkeypatch.setattr(CT, "READ_OUTSIDE_RELEVANT_MAX", 0)
    body = _client().get(f"/user-scenarios/{SID}/concepts?limit=100").json()
    counts = {(c["type"], c["key"]): c["n"] for c in body["concepts"]}
    # 99501, 99502 (spelled otherwise) and 99506 (by hand, no abstract); never 99504 (below), 99505
    # (excluded), 99507 (duplicate).
    assert counts[("pathogen", "dengue virus")] == 3
    assert counts[("vector", "aedes albopictus")] == 2
    assert body["n_relevant"] == len(RELEVANT)
    assert body["pending_relevant"] == 0 and body["pending"] == 3, "99504, 99505, 99509 wait for the worker"
    # The most used spelling names a concept, as on the map.
    dengue = next(c for c in body["concepts"] if c["key"] == "dengue virus")
    assert dengue["label"] == {"en": "dengue virus", "fr": "virus de la dengue"}
    # Every count is the one the map gives the concept, over the same relevant papers.
    rows, _n = KG._concept_rows(SID)
    index = KG.concept_index(rows)
    assert counts == {key: len(e["articles"]) for key, e in index.items()}
    assert body["total"] == len(index)
    # Searched, by type, and a place by its country's name.
    c = _client()
    assert [x["key"] for x in c.get(f"/user-scenarios/{SID}/concepts?q=DENGUE").json()["concepts"]] == \
        ["dengue virus", "dengue"]
    assert {x["type"] for x in c.get(f"/user-scenarios/{SID}/concepts?type=vector").json()["concepts"]} == {"vector"}
    assert [x["key"] for x in c.get(f"/user-scenarios/{SID}/concepts?q=italy").json()["concepts"]] == ["IT"]
    assert [x["key"] for x in c.get(f"/user-scenarios/{SID}/concepts?q=100%25").json()["concepts"]] == []
    assert c.get(f"/user-scenarios/{SID}/concepts?type=planet").status_code == 422
    assert c.get("/user-scenarios/usr-nobody/concepts").status_code == 404
    # At a threshold being tried, the papers above it.
    low = c.get(f"/user-scenarios/{SID}/concepts?threshold=0.75&type=pathogen").json()
    assert {(x["key"], x["n"]) for x in low["concepts"]} == {("dengue virus", 3)}


def test_a_write_marks_the_article_and_the_next_read_sees_it(corpus):
    CT.concept_index_step()
    c = _client()
    with corpus.cursor() as cur:
        # The annotation pass writes the column, as any writer would.
        cur.execute("UPDATE literature_document SET concepts_json = %s WHERE id = 99503",
                    (_concepts(DENGUE, ALBOPICTUS),))
        # A keyword written by an ingestion, and a column the reading does not read.
        cur.execute("UPDATE literature_document SET keywords = 'Chikungunya' WHERE id = 99508")
        cur.execute("UPDATE literature_document SET abstract = abstract || ' More.' WHERE id = 99502")
    assert _stale(corpus) & set(DOCS) == {99503, 99508}
    body = c.get(f"/user-scenarios/{SID}/concepts?limit=100").json()
    counts = {(x["type"], x["key"]): x["n"] for x in body["concepts"]}
    assert counts[("pathogen", "dengue virus")] == 4
    assert ("pathogen", "chikungunya virus") not in counts
    assert counts[("topic", "chikungunya")] == 1
    assert _rows(corpus, 99503) == set(CT.concept_rows_of(_doc(corpus, 99503)))
    # A paper that becomes a duplicate leaves the table; a deleted one takes its rows along.
    with corpus.cursor() as cur:
        cur.execute("UPDATE literature_document SET is_duplicate = TRUE WHERE id = 99501")
        cur.execute("DELETE FROM article_scenarios WHERE document_id = 99502")
        cur.execute("DELETE FROM literature_document WHERE id = 99502")
    assert _rows(corpus, 99502) == set()
    with corpus.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM document_concepts_state WHERE document_id = 99502")
        assert cur.fetchone()[0] == 0
    CT.concept_index_step()
    assert _rows(corpus, 99501) == set()


def test_the_backfill_gives_every_older_article_its_rows(corpus, monkeypatch):
    # Articles stored before the table: no state row, no concept.
    with corpus.cursor() as cur:
        cur.execute("DELETE FROM document_concepts_state")
        cur.execute("DELETE FROM document_concepts")
    assert not CT.walk_done()
    done = CT.concept_index_step()
    assert done["walked"] >= len(DOCS) and CT.walk_done()
    for doc_id in DOCS:
        assert _rows(corpus, doc_id) == set(CT.concept_rows_of(_doc(corpus, doc_id))), doc_id
    with corpus.cursor() as cur:
        cur.execute("SELECT 1 FROM schema_migration WHERE name = %s", (CT.CONCEPT_TABLE_MIGRATION,))
        assert cur.fetchone(), "the walk is recorded once done"
    # A new version of the reading reads every article again, through the same walk.
    monkeypatch.setattr(CT, "CONCEPT_TABLE_VERSION", 2)
    monkeypatch.setattr(CT, "CONCEPT_TABLE_MIGRATION", "document_concepts_v2")
    monkeypatch.setattr(CT, "_WALK", {"done": False, "after": 0})
    CT.walk_library(budget_s=30)
    assert _stale(corpus) >= set(DOCS)
    CT.concept_index_step()
    with corpus.cursor() as cur:
        cur.execute("SELECT DISTINCT version FROM document_concepts_state WHERE document_id = ANY(%s)", (list(DOCS),))
        assert [r[0] for r in cur.fetchall()] == [2]


def test_before_the_walk_a_read_misses_no_relevant_article(corpus):
    with corpus.cursor() as cur:
        cur.execute("DELETE FROM document_concepts_state")
        cur.execute("DELETE FROM document_concepts")
    body = _client().get(f"/user-scenarios/{SID}/concepts?type=pathogen").json()
    assert {(x["key"], x["n"]) for x in body["concepts"]} == {("dengue virus", 3), ("chikungunya virus", 1)}


def test_the_corpus_list_keeps_the_papers_carrying_any_or_all_of_the_concepts(corpus):
    c = _client()

    def ids(query: str) -> list[int]:
        body = c.get(f"/user-scenarios/{SID}/corpus?{query}").json()
        assert body["filtered_total"] == len(body["articles"]), body
        assert body["concepts_pending"] == 0
        return [a["id"] for a in body["articles"]]

    dengue = "concepts=pathogen:dengue%20virus"
    # The whole corpus carrying it: below the threshold and excluded too, never a duplicate.
    assert set(ids(dengue)) == {99501, 99502, 99504, 99505, 99506, 99509}
    assert set(ids(f"{dengue}&relevant_only=true")) == {99501, 99502, 99506}
    # Any spelling that reduces to the key.
    assert set(ids("concepts=pathogen:Dengue%20Virus")) == set(ids(dengue))
    both = "concepts=pathogen:dengue%20virus%7Cvector:Aedes%20albopictus"
    assert set(ids(f"{both}&concept_mode=all")) == {99501}
    assert set(ids(f"{both}&concept_mode=any")) == {99501, 99502, 99503, 99504, 99505, 99506, 99509}
    assert set(ids(f"{dengue}&no_abstract=true")) == {99506, 99509}
    # The ids of the whole view, in its order: what the export of the list reads.
    page = [a["id"] for a in c.get(f"/user-scenarios/{SID}/corpus?{both}").json()["articles"]]
    whole = c.get(f"/user-scenarios/{SID}/corpus?{both}&ids_only=true").json()
    assert whole["ids"] == page and whole["truncated"] is False
    r = c.post(f"/user-scenarios/{SID}/articles/export", json={"ids": whole["ids"], "format": "json"})
    assert r.status_code == 200 and "X-Missing-Ids" not in r.headers
    # A direct call (as the GESICA alias, removed with the built-in scenarios, made one) passes
    # the filter on.
    from api.scenarios import get_user_scenario_corpus
    direct = get_user_scenario_corpus(SID, limit=50, concepts="vector:Aedes albopictus", concept_mode="any")
    assert {a["id"] for a in direct["articles"]} == {99501, 99503}
    # A form the filter cannot read is said, never ignored.
    assert c.get(f"/user-scenarios/{SID}/corpus?concepts=dengue").status_code == 400
    assert c.get(f"/user-scenarios/{SID}/corpus?concepts=planet:mars").status_code == 422
    assert c.get(f"/user-scenarios/{SID}/corpus?{dengue}&concept_mode=some").status_code == 422


def _status(conn) -> dict[int, str | None]:
    with conn.cursor() as cur:
        cur.execute("SELECT document_id, screening_status FROM article_scenarios WHERE scenario_id = %s", (SID,))
        return dict(cur.fetchall())


def test_a_bulk_exclusion_on_the_filtered_set_touches_exactly_those_papers(corpus):
    c = _client()
    before = _status(corpus)
    # Alone, the concepts are the criterion PRISMA records.
    q = "concepts=vector:Aedes%20albopictus"
    preview = c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?{q}").json()
    assert preview["criteria"] == ["concept"] and preview["ready"] is True
    assert preview["reason"] == "Concept: Aedes albopictus (vector)"
    assert (preview["matching"], preview["excludable"], preview["relevant_now"]) == (2, 2, 2)
    r = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY,
               json={"concepts": ["vector:Aedes albopictus"], "expected": 2})
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["excluded"] == 2 and done["reason"] == "Concept: Aedes albopictus (vector)"
    after = _status(corpus)
    assert {d for d in DOCS if after[d] != before[d]} == {99501, 99503}
    listed = c.get(f"/user-scenarios/{SID}/bulk-exclusions").json()["actions"][0]
    assert listed["criteria"] == ["concept"] and listed["concept_labels"] == ["Aedes albopictus"]
    assert listed["filters"]["concepts"] == ["vector:Aedes albopictus"]
    assert c.post(f"/user-scenarios/{SID}/bulk-exclusions/{done['batch_id']}/undo", headers=KEY).status_code == 200
    assert _status(corpus) == before
    # Beside a criterion, they only narrow it: no abstract, among the papers on dengue.
    q = "abstract=false&concepts=pathogen:dengue%20virus"
    preview = c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?{q}").json()
    assert preview["criteria"] == ["no_abstract"] and preview["reason"] == "No abstract"
    assert (preview["matching"], preview["excludable"], preview["kept_included"]) == (2, 1, 1)
    r = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY,
               json={"abstract": False, "concepts": ["pathogen:dengue virus"], "expected": 1})
    assert r.status_code == 200, r.text
    after = _status(corpus)
    assert {d for d in DOCS if after[d] != before[d]} == {99509}, "the record without an abstract on dengue only"
    # A filter that makes no criterion is still refused, and says what would.
    r = c.post(f"/user-scenarios/{SID}/bulk-exclusions", headers=KEY, json={"language": "en"})
    assert r.status_code == 422 and "concepts picked" in r.json()["detail"]["message"]
