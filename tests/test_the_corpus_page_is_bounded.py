"""A page of the corpus is a page, never the corpus.

`GET /user-scenarios/{id}/corpus` took `limit: int = 100000` and clamped to the same
100,000, with the comment "couvre largement le plus gros corpus". That bound WAS the whole
corpus: without `limit`, the route built a 109 MB answer for a 41,000-article scenario, and
on 28 October 2026 two such reads (the second through the GESICA twin of the route) took
the API over the memory of the 3 GB machine; the process was killed and restarted.

The page is now bounded by `Query(CORPUS_PAGE_DEFAULT, ge=1, le=CORPUS_PAGE_MAX)` on both
routes: above the cap the route answers 422, it does not clamp in silence. A direct Python
caller (the GESICA twin, a test) that omits the parameters gets the same defaults and the
same cap. The list also says, per article, whether its abstract was cut by
`abstract_chars`, so the screen can read the full text on demand only when needed.
"""
import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api.scenario_store import CORPUS_PAGE_DEFAULT, CORPUS_PAGE_MAX  # noqa: E402
from conftest import ensure_document_columns  # noqa: E402

SID = "usr-page-bound-test"
LONG = 9971
SHORT = 9972
LONG_ABSTRACT = "An abstract long enough to be cut by a small abstract_chars value, twice over."
SHORT_ABSTRACT = "Short but a real abstract here."     # 31 characters: has_abstract


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


@pytest.fixture()
def seeded(db_conn):
    try:
        with main.engine.connect():
            pass
    except Exception:                                        # noqa: BLE001
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, "
                    "PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"),
                         ("is_duplicate", "BOOLEAN DEFAULT FALSE")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS "
                    "similarity_score DOUBLE PRECISION")
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id IN (%s, %s)", (LONG, SHORT))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned, kind) "
                    "VALUES (%s, 'Page bound', 'avian influenza', 'boolean', '{}', TRUE, 'review')",
                    (SID,))
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, is_duplicate, project_context) "
                    "VALUES (%s, 'A long one', %s, 'pubmed', FALSE, 'literev'), "
                    "(%s, 'A short one', %s, 'pubmed', FALSE, 'literev')",
                    (LONG, LONG_ABSTRACT, SHORT, SHORT_ABSTRACT))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES (%s, %s, 0.90), (%s, %s, 0.80)", (SID, LONG, SID, SHORT))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id IN (%s, %s)", (LONG, SHORT))
        if created:
            cur.execute("DROP TABLE document_chunk")


ROUTES = (f"/user-scenarios/{SID}/corpus", f"/gesica/scenarios/{SID}/corpus")


@pytest.mark.parametrize("route", ROUTES)
def test_a_page_above_the_cap_is_refused_not_clamped(seeded, route):
    """THE defect: `?limit=100000` used to be served (109 MB on a 41k scenario)."""
    for bad in (CORPUS_PAGE_MAX + 1, 100000, 100000000):
        r = _client().get(f"{route}?limit={bad}")
        assert r.status_code == 422, (bad, r.status_code, r.text[:200])
    # The cap itself is served.
    assert _client().get(f"{route}?limit={CORPUS_PAGE_MAX}").status_code == 200


@pytest.mark.parametrize("route", ROUTES)
def test_without_a_limit_the_route_serves_one_default_page(seeded, route):
    r = _client().get(route)
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    assert body["limit"] == CORPUS_PAGE_DEFAULT
    assert body["offset"] == 0
    assert len(body["articles"]) <= CORPUS_PAGE_DEFAULT
    assert [a["id"] for a in body["articles"]] == [LONG, SHORT]


@pytest.mark.parametrize("route", ROUTES)
def test_a_page_of_zero_and_a_negative_offset_are_refused(seeded, route):
    assert _client().get(f"{route}?limit=0").status_code == 422
    assert _client().get(f"{route}?offset=-1").status_code == 422


def test_each_article_says_whether_its_abstract_was_cut(seeded):
    cut = _client().get(f"{ROUTES[0]}?abstract_chars=20").json()
    by_id = {a["id"]: a for a in cut["articles"]}
    assert cut["abstract_truncated"] is True
    assert by_id[LONG]["abstract_cut"] is True
    assert by_id[LONG]["abstract"] == LONG_ABSTRACT[:20]
    assert by_id[SHORT]["abstract_cut"] is True          # 31 characters, cut at 20
    whole = _client().get(ROUTES[0]).json()
    assert whole["abstract_truncated"] is False
    assert all(a["abstract_cut"] is False for a in whole["articles"])
    assert {a["id"]: a["abstract"] for a in whole["articles"]} == {LONG: LONG_ABSTRACT, SHORT: SHORT_ABSTRACT}
    # A limit longer than every abstract cuts nothing, and says so per article.
    loose = _client().get(f"{ROUTES[0]}?abstract_chars=500").json()
    assert loose["abstract_truncated"] is True            # the parameter was given...
    assert all(a["abstract_cut"] is False for a in loose["articles"])   # ...and cut nothing


def test_a_direct_caller_that_omits_the_parameters_gets_the_defaults(seeded):
    """The GESICA twin and the tests call the function without FastAPI: the `Query`
    objects must read as the defaults, and the cap must hold for them too."""
    out = main.get_user_scenario_corpus(SID)
    assert out["limit"] == CORPUS_PAGE_DEFAULT
    assert out["offset"] == 0
    assert [a["id"] for a in out["articles"]] == [LONG, SHORT]
    capped = main.get_user_scenario_corpus(SID, limit=10 * CORPUS_PAGE_MAX)
    assert capped["limit"] == CORPUS_PAGE_MAX


def test_the_bounds_are_what_the_page_and_the_runbook_say():
    assert CORPUS_PAGE_DEFAULT == 200
    assert CORPUS_PAGE_MAX == 1000
