"""GET /gesica/scenarios must stay cheap no matter how large the corpora grow.

Production, 2026-09-10: nginx answered 502 on /api/gesica/scenarios ("Failed to load
scenarios") and, when it did answer, the list took minutes. The route loaded EVERY
article of EVERY scenario - user scenarios included, which it does not even list - with
their abstracts, in ONE query, then serialised all of it. A single user scenario whose
lexical search had matched 238 000 documents was enough. The frontend never displays
that list (App.tsx: `false && scenario.relevantArticles…`); a scenario's articles are
read, paginated, from /gesica/scenarios/{id}/corpus.

This seeds one system scenario with a few articles and one user scenario with many more,
and checks that the list answers with the right counts and NO article payload. It owns
the three corpus tables the way the other integration tests do, and skips cleanly when
no Postgres is reachable.
"""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import main

SYS_ID = "sys-list-payload"
USR_ID = "usr-list-payload"
USER_DOCS = 300          # enough that leaking them would show in the response size
MARKER = "USRDOC-ABSTRACT-MUST-NOT-BE-IN-THE-LIST"


@pytest.fixture()
def seeded(db_conn, engine):
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_scenario_folders (id, name) VALUES (%s, %s) "
                    "ON CONFLICT (id) DO NOTHING", (main.GESICA_FOLDER_ID, "GESICA"))
        cur.execute("DELETE FROM user_scenarios WHERE id IN (%s, %s)", (SYS_ID, USR_ID))
        cur.execute(
            "INSERT INTO user_scenarios (id, name, query, mode, filters, is_system, folder_id, hidden) "
            "VALUES (%s, %s, %s, 'boolean', '{}', TRUE, %s, FALSE)",
            (SYS_ID, "System scenario", "influenza AND forecasting", main.GESICA_FOLDER_ID))
        cur.execute(
            "INSERT INTO user_scenarios (id, name, query, mode, filters, is_system, folder_id) "
            "VALUES (%s, %s, %s, 'boolean', '{}', FALSE, NULL)",
            (USR_ID, "User scenario", "AI OR ML AND infection"))
        # system scenario: 3 articles, one of them a duplicate → counts 2
        cur.execute(
            "INSERT INTO literature_document (id, title, source, abstract, year, is_duplicate, screening_status, project_context) VALUES "
            "(1, 'Sys doc one', 'pubmed', 'abstract one', 2021, false, 'included', 'literev'),"
            "(2, 'Sys doc two', 'pubmed', 'abstract two', 2022, false, NULL, 'literev'),"
            "(3, 'Sys doc dup', 'pubmed', 'abstract dup', 2022, true, NULL, 'literev')")
        # La décision de screening vit SUR LE LIEN, pas sur la ligne du document : une
        # exclusion prise dans une revue ne doit pas déplacer le corpus d'une autre.
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, screening_status)"
                    " VALUES (%s, 1, 'included'), (%s, 2, NULL), (%s, 3, NULL)",
                    (SYS_ID, SYS_ID, SYS_ID))
        # user scenario: many articles with long abstracts - the payload that used to leak
        cur.executemany(
            "INSERT INTO literature_document (id, title, source, abstract, year, project_context) VALUES (%s, %s, 'pubmed', %s, 2020, 'literev')",
            [(100 + i, f"User doc {i}", MARKER * 10) for i in range(USER_DOCS)])
        cur.executemany("INSERT INTO article_scenarios (scenario_id, document_id) VALUES (%s, %s)",
                        [(USR_ID, 100 + i) for i in range(USER_DOCS)])
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id IN (%s, %s)", (SYS_ID, USR_ID))


def test_the_list_carries_counts_but_no_articles(seeded):
    from fastapi.testclient import TestClient
    r = TestClient(main.app).get("/gesica/scenarios")
    assert r.status_code == 200, r.text
    rows = {s["id"]: s for s in r.json()}
    assert SYS_ID in rows
    assert USR_ID not in rows                      # user scenarios are not listed here…
    assert MARKER not in r.text                    # …and their articles must not travel either
    sys_row = rows[SYS_ID]
    assert sys_row["article_count"] == 2           # the duplicate is not counted
    assert sys_row["included_count"] == 1
    assert sys_row["excluded_count"] == 0
    assert sys_row["relevant_articles"] == []      # the field stays, empty, for the client type
    # the response must not scale with the corpora: 300 abstracts would be ~120 kB alone
    assert len(r.content) < 20_000, len(r.content)


# ── GET /user-scenarios: the list behind every scenario page (WP-14) ─────────────
# Production, 28 October 2026: 264 KB and 3.5 to 7 s on every scenario page (audit A0-04,
# A4-18). The route aggregated every link of every scenario joined to the documents, then
# ran two more queries PER scenario, and each row carried the full query text three or
# four times (`query`, `combined_query`, `description`, and the title for a short query),
# with fields no card shows. A boolean strategy of three thousand characters is ordinary.

from contextlib import contextmanager
import json

LONG_QUERY = ("(" + " OR ".join(f'"avian influenza term {i}"[tiab]' for i in range(60)) + ") AND poultry")
FACET_ID = "usr-list-facets"
LONG_ID = "usr-list-long-query"
#: What a row may weigh beyond its own name, query and facets: identifiers, dates, flags
#: and the handful of counters the card shows. Measured at about 600 bytes.
ROW_BUDGET_BYTES = 900


@contextmanager
def _statements():
    """Every SQL statement `main.engine` sends while the block runs, but the refresh of the
    owner's runtime settings: that cache (runtime_settings.CACHE_TTL_S, 5 s) is reread by
    whichever request comes after it expires, whatever the request, so on a fast suite it fell
    inside one measured block and not the other."""
    from sqlalchemy import event
    seen: list[str] = []

    def _on(conn, cursor, statement, parameters, context, executemany):
        if "FROM runtime_setting" in statement:
            return
        seen.append(statement)
    event.listen(main.engine, "before_cursor_execute", _on)
    try:
        yield seen
    finally:
        event.remove(main.engine, "before_cursor_execute", _on)


@pytest.fixture()
def listed(seeded):
    with seeded.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id IN (%s, %s)", (FACET_ID, LONG_ID))
        cur.execute(
            "INSERT INTO user_scenarios (id, name, query, mode, filters, sub_queries, combinator) "
            "VALUES (%s, 'Facets', 'dengue', 'boolean', '{}', %s::jsonb, 'intersection')",
            (FACET_ID, json.dumps([{"kind": "boolean", "text": "dengue"},
                                   {"kind": "natural", "text": "vaccine efficacy in children"}])))
        cur.execute(
            "INSERT INTO user_scenarios (id, name, query, mode, filters, article_count) "
            "VALUES (%s, %s, %s, 'boolean', '{\"projectContext\": \"literev\"}', 41000)",
            (LONG_ID, LONG_QUERY[:120] + "…", LONG_QUERY))
        # Four decisions on the user scenario, one of them on a document flagged a duplicate
        # after it was decided (corpus maintenance keeps its link): the card counts the
        # decisions on the links of the corpus, as the scenario page does, and leaves that
        # one out. The article count is the stored one.
        cur.execute("UPDATE article_scenarios SET screening_status = 'included' "
                    "WHERE scenario_id = %s AND document_id IN (100, 101, 103)", (USR_ID,))
        cur.execute("UPDATE article_scenarios SET screening_status = 'excluded' "
                    "WHERE scenario_id = %s AND document_id = 102", (USR_ID,))
        cur.execute("UPDATE literature_document SET is_duplicate = TRUE WHERE id = 103")
        cur.execute("UPDATE user_scenarios SET article_count = %s WHERE id = %s", (USER_DOCS, USR_ID))
    yield seeded
    with seeded.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id IN (%s, %s)", (FACET_ID, LONG_ID))


def _get_list():
    from fastapi.testclient import TestClient
    r = TestClient(main.app).get("/user-scenarios")
    assert r.status_code == 200, r.text
    return r


def _rows():
    return {row["id"]: row for row in _get_list().json()}


def test_the_list_sends_the_query_text_once_per_row(listed):
    r = _get_list()
    on_the_wire = json.dumps(LONG_QUERY, ensure_ascii=False)[1:-1]     # as JSON escapes it
    assert r.text.count(on_the_wire) == 1
    rows = {row["id"]: row for row in r.json()}
    long_row = rows[LONG_ID]
    assert long_row["query"] == LONG_QUERY
    for gone in ("combined_query", "description", "title", "living_evidence_note",
                 "recommended_actions", "relevant_articles", "capabilities", "cluster",
                 "kappa_score", "hidden", "updated_at", "pipeline_step", "pipeline_progress",
                 "pipeline_done_at"):
        assert gone not in long_row, gone
    # A multi-facet search: the full expression is composed by the client from the facets
    # and the combinator, which the row carries; it is not sent ready-made a second time.
    facets = rows[FACET_ID]
    assert facets["sub_queries"][1]["text"] == "vaccine efficacy in children"
    assert facets["combinator"] == "intersection"
    assert "(dengue) AND (vaccine efficacy in children)" not in json.dumps(facets)


def test_every_row_stays_within_its_budget(listed):
    for sid, row in _rows().items():
        own = (len(json.dumps(row.get("query"), ensure_ascii=False))
               + len(json.dumps(row.get("name"), ensure_ascii=False))
               + len(json.dumps(row.get("sub_queries"), ensure_ascii=False))
               + len(json.dumps(row.get("filters"), ensure_ascii=False)))
        size = len(json.dumps(row, ensure_ascii=False))
        assert size - own <= ROW_BUDGET_BYTES, (sid, size - own, row)


def test_the_card_fields_are_still_there(listed):
    row = _rows()[USR_ID]
    assert row["article_count"] == USER_DOCS                 # the stored count
    assert (row["included_count"], row["excluded_count"]) == (2, 1)
    assert row["model"] == {"has_model": False}
    assert row["query"] == "AI OR ML AND infection" and row["name"] == "User scenario"
    for kept in ("pinned", "folder_id", "created_at", "kind", "mode", "filters",
                 "result_count", "populate_status", "pipeline_status", "pipeline_interrupted",
                 "pipeline_budget_paused_at", "pipeline_budget_resume", "pipeline_budget_paused_by",
                 "is_user_scenario"):
        assert kept in row, kept
    # The creator's address is read through the admin key only (#421): never in this list,
    # which anyone reads.
    assert "created_ip" not in row


def test_the_list_runs_the_same_statements_whatever_the_number_of_scenarios(listed):
    """Three statements: the rows, the decisions, the models. The list ran two more per
    scenario, after an aggregate of every link joined to the documents."""
    with _statements() as few:
        main.list_user_scenarios()
    with listed.cursor() as cur:
        for i in range(6):
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                        "VALUES (%s, %s, 'flu', 'boolean', '{}') ON CONFLICT (id) DO NOTHING",
                        (f"usr-list-extra-{i}", f"Extra {i}"))
    try:
        with _statements() as many:
            listed_rows = main.list_user_scenarios()
        assert sum(1 for r in listed_rows if r["id"].startswith("usr-list-extra-")) == 6
        assert len(many) == len(few) == 3, (few, many)
        # The stored count is read: the documents are reached only from the decided links,
        # to leave the duplicates out, never to count a scenario's corpus.
        docs = [s for s in many if "literature_document" in s]
        assert len(docs) == 1 and "screening_status IN ('included', 'excluded')" in docs[0], docs
        assert "is_duplicate IS NOT TRUE" in docs[0]
        assert not any("recommended_actions_json" in s for s in many)
    finally:
        with listed.cursor() as cur:
            cur.execute("DELETE FROM user_scenarios WHERE id LIKE 'usr-list-extra-%%'")


def test_a_decision_on_a_duplicate_is_counted_nowhere(listed):
    """Doc 103 was included, then flagged a duplicate: it left the scenario's corpus, its
    page and the stored article count. The card counted it on the links alone (1 included
    more than the page, and no row on the page to find or undo it); it now says what the
    scenario page says."""
    row = _rows()[USR_ID]
    page = main.scenario_counts(USR_ID)
    assert (row["included_count"], row["excluded_count"]) == (page["included"], page["excluded"]) == (2, 1)


def test_one_card_reads_its_own_extras_the_same_way(listed):
    """Creation and patch answer one card: the same two set-based reads, restricted to it,
    and not the per-row aggregate joined to the documents."""
    row = main._get_user_scenario_or_404(USR_ID)
    with _statements() as seen:
        card = main._user_scenario_to_gesica_format(row)
    assert (card["included_count"], card["excluded_count"]) == (2, 1)
    assert len(seen) == 2 and all("ANY(" in s for s in seen), seen
