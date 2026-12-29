"""What a methods section says of the search (lot 10): the period each database is asked for, the
text it received, the duplicates removed with the record kept, the files imported from elsewhere,
and a PRISMA identification that closes with all of them.
"""
import json
import os

import pytest

pytest.importorskip("fastapi")

from api import pipeline as P
from api import search as S
from api import search_history as H
from api import sources as SRC


# ── The period, in the syntax of each database ───────────────────────────────

@pytest.mark.parametrize("source, text", [
    ("europepmc", "(flu) AND (PUB_YEAR:[2015 TO 2018])"),
    ("preprints", "(flu) AND (PUB_YEAR:[2015 TO 2018])"),
    ("doaj", "(flu) AND bibjson.year:[2015 TO 2018]"),
    ("arxiv", "(flu) AND submittedDate:[201501010000 TO 201812312359]"),
    ("core", "(flu) AND yearPublished>=2015 AND yearPublished<=2018"),
    ("clinicaltrials", "flu"), ("openalex", "flu"),
])
def test_the_period_is_written_in_the_query(source, text):
    assert SRC.period_query(source, "flu", 2015, 2018) == text
    assert SRC.period_query(source, "flu", None, None) == "flu"


def test_an_open_period_has_two_ends_where_the_database_wants_them():
    assert SRC.period_query("doaj", "flu", 2015, None).endswith("[2015 TO 3000]")
    assert SRC.period_query("europepmc", "flu", None, 2018).endswith("[1000 TO 2018])")
    assert SRC.period_query("core", "flu", 2015, None) == "(flu) AND yearPublished>=2015"


@pytest.mark.parametrize("source, lo, hi, params", [
    ("openalex", 2015, 2018, {"filter": "publication_year:2015-2018"}),
    ("openalex", 2015, None, {"filter": "publication_year:2015-"}),
    ("openalex", 2015, 2015, {"filter": "publication_year:2015"}),
    ("semantic_scholar", None, 2018, {"year": "-2018"}),
    ("crossref", 2015, 2018, {"filter": "from-pub-date:2015,until-pub-date:2018"}),
    ("openaire", 2015, None, {"fromPublicationDate": "2015-01-01"}),
    ("clinicaltrials", 2015, 2018, {}), ("openalex", None, None, {}),
])
def test_the_period_is_a_parameter_beside_the_query(source, lo, hi, params):
    assert SRC.period_params(source, lo, hi) == params


def test_a_run_notes_what_each_source_is_asked():
    run = P.FederationRun("usr-asked", max_results=10, cap_strategy=10, cap_ranked=10,
                          pipeline_callback=lambda *_a: None, years=(2015, 2018))
    assert run.asked("doaj", "flu") == "(flu) AND bibjson.year:[2015 TO 2018]"
    run.asked("openalex", "a AND b", "title_and_abstract.search")
    run.asked("doaj", "flu")                                  # a second page says nothing new
    assert run.sent == {
        "doaj": [{"q": "(flu) AND bibjson.year:[2015 TO 2018]"}],
        "openalex": [{"q": "a AND b", "in": "title_and_abstract.search",
                      "limits": "filter=publication_year:2015-2018"}]}
    run.not_asked("openalex", "a AND b")
    assert run.sent["openalex"] == []


def test_the_plan_shows_the_period():
    plan = {r["source"]: r for r in S._source_plan_payload("influenza AND geneva", years=(2015, 2018))["plan"]}
    assert plan["doaj"]["sent"][0].endswith("bibjson.year:[2015 TO 2018]")
    assert plan["openalex"]["limits"] == "filter=publication_year:2015-2018"
    assert "2015" in plan["pubmed"]["sent"][0]
    assert "2015" not in json.dumps(plan["clinicaltrials"])


def test_out_of_the_period_is_counted_apart():
    f = S._prisma_identification_figures({"pubmed": 100}, 90, 0, 50, removed_not_matching=10,
                                         removed_out_of_period=25)
    assert (f["removed_out_of_period"], f["removed_not_matching"], f["removed_other_reasons"]) == (25, 10, 5)
    assert f["removed_before_screening"] == 40
    before = S._prisma_identification_figures({"pubmed": 100}, 90, 0, 50, removed_not_matching=40)
    assert "removed_out_of_period" not in before


def test_the_estimate_counts_the_variant_written_by_hand_as_it_is():
    from api.eligibility import pubmed_estimate_terms
    s = {"general": "flu AND geneva", "pubmed": "influenza[mesh]", "input_kind": "natural"}
    assert "geneva" in pubmed_estimate_terms(s, None, None, False)[0]        # the model's is united
    assert pubmed_estimate_terms({**s, "pubmed_by": "reviewer"}, None, None, False) == ("influenza[mesh]", None)


# ── With a database ──────────────────────────────────────────────────────────
needs_db = pytest.mark.skipif(not os.getenv("DB_URL"), reason="needs a database")
SID = "usr-lot10-report"
AT = "2026-06-15T10:00:00+00:00"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("ACCESS_GATE", "0")
    from fastapi.testclient import TestClient
    from sqlalchemy import text

    import main
    from api.core import engine
    from api.scenario_store import SCENARIO_CHILD_TABLES

    def clean():
        with engine.begin() as c:
            ids = c.execute(text("SELECT id FROM literature_document WHERE external_id LIKE 'lot10:%'")).scalars().all()
            for t in SCENARIO_CHILD_TABLES:
                if c.execute(text("SELECT to_regclass(:t)"), {"t": t}).scalar():
                    c.execute(text(f"DELETE FROM {t} WHERE scenario_id = :s"), {"s": SID})
            c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": SID})
            c.execute(text("DELETE FROM document_chunk WHERE document_id = ANY(:i)"), {"i": ids})
            c.execute(text("DELETE FROM literature_document WHERE id = ANY(:i)"), {"i": ids})
    clean()
    with engine.begin() as c:
        c.execute(text("INSERT INTO user_scenarios (id, name, query, filters, mode) "
                       "VALUES (:s, 'Report', 'influenza', '{\"year_min\": 2015}'::jsonb, 'manual')"), {"s": SID})
    monkeypatch.setattr("api.relevance.score_new_links", lambda _s: False)
    monkeypatch.setattr("api.additions.score_new_links", lambda _s: False)
    yield TestClient(main.app, headers={"X-API-Key": os.getenv("WRITE_API_KEY", "test-write-key")})
    clean()


def _doc(n: int, title: str, doi: str | None = None, linked: bool = True) -> int:
    from sqlalchemy import text

    from api.core import engine
    with engine.begin() as c:
        d = c.execute(text("""
            INSERT INTO literature_document (external_id, source, title, title_norm, abstract, year, doi, project_context)
            VALUES (:e, 'openalex', :t, NULL, :a, 2020, :doi, 'literev') RETURNING id
        """), {"e": f"lot10:{n}", "t": title, "a": f"An abstract of its own, number {n}.", "doi": doi}).scalar()
        if linked:
            c.execute(text("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score) VALUES (:d, :s, 0.9)"),
                      {"d": d, "s": SID})
    return int(d)


def _figures(**over) -> dict:
    return {"records_by_source": {"pubmed": 10}, "source_outcomes": {"_fetch_pubmed": "ok"}, "method": "populate",
            "records_identified": 10, "duplicates_removed": 0, "unique_records": 10, "removed_not_matching": 7,
            "records_screened": 3, "kept_added_links": 0, "kept_reviewed_links": 0, "computed_at": AT, **over}


def _closes(i: dict) -> None:
    kept = sum(i.get(k) or 0 for k in ("kept_previous_links", "kept_reviewed_links", "kept_added_links"))
    removed = sum(i.get(k) or 0 for k in ("removed_no_abstract", "removed_preprints", "removed_out_of_period",
                                          "removed_not_matching", "removed_other_reasons"))
    assert (i["total_records"] - i["duplicates_removed"] - removed + kept + i["added_after_search"]
            - i["removed_after_search"]) == i["records_screened"], i
    if i.get("unique_records") is not None:
        assert i["unique_records"] == i["total_records"] - i["duplicates_removed"], i


@needs_db
def test_a_search_is_kept_with_its_text_and_exported(client):
    H.record_search(SID, kind="search", by="master", strategy={"question": "influenza", "general": "flu", "pubmed": "flu[tiab]",
                                                                "pubmed_by": "reviewer"},
                    filters={"year_min": 2015}, figures=_figures(source_totals={"pubmed": 40}),
                    sent={"pubmed": [{"q": "flu[tiab] AND 2015:3000[dp]"}]}, replayed_at={}, resumed=[], started_at=1_780_000_000)
    h = client.get(f"/user-scenarios/{SID}/search-history").json()
    run = h["searches"][0]
    assert run["by"] == "master" and run["text_kept"] and run["kind"] == "search"
    assert run["sources"] == [{"source": "pubmed", "outcome": "ok", "records": 10, "total": 40,
                               "sent": [{"q": "flu[tiab] AND 2015:3000[dp]"}]}]
    for lang, title in (("en", "Search report (PRISMA-S)"), ("fr", "Rapport de recherche (PRISMA-S)")):
        md = client.get(f"/user-scenarios/{SID}/search-history/export?format=md&lang={lang}").text
        assert title in md and "flu[tiab] AND 2015:3000[dp]" in md and "2015" in md
    word = client.get(f"/user-scenarios/{SID}/search-history/export")
    assert word.content[:2] == b"PK"
    assert client.get(f"/user-scenarios/{SID}/search-history/export?format=pdf").status_code == 422


@needs_db
def test_a_search_made_before_is_listed_without_its_text(client):
    S._store_prisma_identification(SID, _figures())
    run = client.get(f"/user-scenarios/{SID}/search-history").json()["searches"][0]
    assert run["text_kept"] is False and run["sources"][0]["records"] == 10


@needs_db
def test_a_duplicate_removed_is_listed_and_can_come_back_for_good(client):
    title = "Influenza vaccination of health workers in Geneva, a cohort study"
    kept, gone = _doc(1, title, "10.1000/lot10.a"), _doc(2, title)
    assert S._dedup_scenario_links(SID) == 1
    page = client.get(f"/user-scenarios/{SID}/duplicates-removed").json()
    assert [(p["removed_id"], p["kept_id"], p["rule"]) for p in page["pairs"]] == [(gone, kept, "title")]
    assert title in client.get(f"/user-scenarios/{SID}/duplicates-removed/export").text

    assert client.post(f"/user-scenarios/{SID}/duplicates-removed/{gone}/undo").status_code == 200
    assert S._dedup_scenario_links(SID) == 0                  # two articles, for every later search
    page = client.get(f"/user-scenarios/{SID}/duplicates-removed").json()
    assert (page["removed"], page["undone"]) == (0, 1)
    assert client.post(f"/user-scenarios/{SID}/duplicates-removed/{kept}/undo").status_code == 404


@needs_db
def test_a_declared_import_is_identified_and_the_diagram_closes(client):
    for n in range(3):
        _doc(n, f"A record the search returned, number {n}, on influenza", f"10.1000/lot10.s{n}")
    S._store_prisma_identification(SID, _figures())
    ris = "".join(f"TY  - JOUR\nTI  - {t}\nDO  - {d}\nER  - \n\n" for t, d in (
        ("A record the search returned, number 0, on influenza", "10.1000/lot10.s0"),
        ("A trial of influenza vaccination only Embase holds", "10.1000/lot10.e1")))
    up = client.post(f"/user-scenarios/{SID}/articles/upload", files=[("files", ("embase.ris", ris.encode()))],
                     data={"origin": "database", "source_name": "Embase", "platform": "Ovid", "searched_on": "2026-06-01",
                           "strategy": "exp influenza/"})
    assert up.status_code == 200, up.text
    try:
        i = client.get(f"/user-scenarios/{SID}/prisma").json()["identification"]
        assert (i["total_records"], i["duplicates_removed"], i["added_after_search"], i["records_screened"]) == (12, 1, 0, 4)
        assert i["imported_by_source"] == [{"origin": "database", "name": "Embase", "records": 2}]
        _closes(i)
        # The declaration taken back, the paper is "added since the search" as before.
        imp = client.get(f"/user-scenarios/{SID}/search-history").json()["imports"][0]
        assert (imp["name"], imp["added"], imp["already"], imp["searched_on"]) == ("Embase", 1, 1, "2026-06-01")
        r = client.patch(f"/user-scenarios/{SID}/imports/{imp['id']}", json={"origin": None})
        assert r.status_code == 200 and r.json()["imports"][0]["origin"] is None
        i = client.get(f"/user-scenarios/{SID}/prisma").json()["identification"]
        assert (i["total_records"], i["added_after_search"]) == (10, 1) and "imported_records" not in i
        _closes(i)
        assert client.patch(f"/user-scenarios/{SID}/imports/{imp['id']}", json={"origin": "database"}).status_code == 422
        assert client.patch(f"/user-scenarios/{SID}/imports/nope", json={"origin": "other", "name": "x"}).status_code == 404
    finally:
        from sqlalchemy import text

        from api.core import engine
        with engine.begin() as c:
            ids = c.execute(text("SELECT id FROM literature_document WHERE doi = '10.1000/lot10.e1'")).scalars().all()
            c.execute(text("DELETE FROM article_scenarios WHERE document_id = ANY(:i)"), {"i": ids})
            c.execute(text("DELETE FROM document_chunk WHERE document_id = ANY(:i)"), {"i": ids})
            c.execute(text("DELETE FROM literature_document WHERE id = ANY(:i)"), {"i": ids})


@needs_db
def test_an_import_with_an_unreadable_date_is_refused_before_anything_is_read(client):
    r = client.post(f"/user-scenarios/{SID}/articles/upload", files=[("files", ("a.ris", b"TY  - JOUR\nER  - \n"))],
                    data={"origin": "database", "source_name": "Embase", "searched_on": "June"})
    assert r.status_code == 422


@needs_db
def test_a_duplicate_named_by_a_reviewer_is_a_duplicate_removed(client):
    from sqlalchemy import text

    from api.core import engine
    ids = [_doc(n, f"A record the search returned, number {n}, on influenza", f"10.1000/lot10.s{n}") for n in range(3)]
    S._store_prisma_identification(SID, _figures())
    with engine.begin() as c:
        c.execute(text("UPDATE article_scenarios SET screening_status = 'excluded', screening_reason = "
                       "CASE WHEN document_id = :a THEN 'duplicate' ELSE 'Wrong population' END "
                       "WHERE scenario_id = :s AND document_id IN (:a, :b)"), {"a": ids[0], "b": ids[1], "s": SID})
    p = client.get(f"/user-scenarios/{SID}/prisma").json()
    i = p["identification"]
    assert (i["duplicates_removed"], i["duplicates_confirmed_by_reviewer"], i["records_screened"]) == (1, 1, 2)
    assert p["title_abstract"]["excluded_by_reviewer"] == 1 and p["title_abstract"]["records_screened"] == 2
    assert [r["reason"] for r in p["title_abstract"]["excluded_by_reason"]] == ["Wrong population"]
    _closes(i)


@needs_db
def test_an_export_names_the_databases_of_this_review(client):
    d = _doc(1, "A record two databases returned for this review on influenza", "10.1000/lot10.x")
    P._returned_by_databases(SID, "hash", {d}, set(), fresh=True, links={"_fetch_pubmed": [(d, "pubmed", True)]})
    P._returned_by_databases(SID, "hash", {d}, set(), fresh=False, links={"_fetch_doaj": [(d, "doaj", True)]})
    out = client.get(f"/user-scenarios/{SID}/corpus/export?format=csv").text
    assert "doaj; pubmed" in out


@needs_db
def test_a_position_read_without_the_period_is_not_taken_up(client):
    P._save_fetch_cursor(SID, "_fetch_doaj", "h", "3", 200, 1)
    assert "_fetch_doaj" in P._load_fetch_cursors(SID, "h", None)
    assert P._load_fetch_cursors(SID, "h", "2015-") == {}
    P._save_fetch_cursor(SID, "_fetch_doaj", "h", "3", 200, 1, "2015-")
    assert "_fetch_doaj" in P._load_fetch_cursors(SID, "h", "2015-")


@needs_db
def test_a_pubmed_variant_written_by_hand_is_sent_as_it_is(client):
    url = f"/user-scenarios/{SID}/search-strategy"
    client.put(url, json={"general": "flu AND geneva", "pubmed": "influenza[mesh] AND geneva[tiab]"})
    row = client.get(f"/user-scenarios/{SID}/source-query-plan").json()
    sent = next(r for r in row["plan"] if r["source"] == "pubmed")["sent"][0]
    assert "influenza[mesh]" in sent and "flu AND geneva" not in sent
    client.put(url, json={"general": "flu AND basel"})        # the API without a variant: as before
    row = client.get(f"/user-scenarios/{SID}/source-query-plan").json()
    assert row["pubmed_query"] == "flu AND basel"
