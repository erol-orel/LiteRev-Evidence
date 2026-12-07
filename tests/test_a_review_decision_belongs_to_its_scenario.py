"""A reviewer's decision on an extracted observation belongs to the scenario it was made in.

`extraction_review` was keyed per article: (article, observation, reviewer). An article can
sit in the scenarios of several users (each user's scenarios are their own since PR #443),
so a decision made in one scenario showed in every other scenario holding the article, with
its reviewer's name, counted in their summaries and exports, and a decision under the same
reviewer name in another scenario overwrote it. The key is now (scenario, article,
observation, reviewer).

The existing rows are moved once, at startup: each goes to every user scenario holding its
article (in production, on 4 November 2026: 4 decisions, on articles whose user scenarios all
had one owner), a row whose article is in no user scenario is dropped, and the old key gives
way to the new one.
"""
import pytest

pytest.importorskip("fastapi")

import main
from api import extraction_review as rv
from test_extraction import HDR, OTHER, SID, extracted, seeded  # noqa: F401

SHARED = 9704           # in SID (below its threshold) and in OTHER (above)


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


def _obs(c, sid):
    r = c.get(f"/user-scenarios/{sid}/articles/{SHARED}/extraction", headers=HDR)
    assert r.status_code == 200, r.text[:200]
    return r.json()["extraction"]["observations"]


def _decide(c, sid, key, reviewer, status):
    r = c.post(f"/user-scenarios/{sid}/articles/{SHARED}/extraction/review",
               json={"obs_key": key, "reviewer": reviewer, "status": status}, headers=HDR)
    assert r.status_code == 200, r.text[:200]


@pytest.fixture()
def clean(extracted):  # noqa: F811 - the fixture imported above
    with extracted.cursor() as cur:
        cur.execute("DELETE FROM extraction_review WHERE document_id BETWEEN 9701 AND 9799")
    yield extracted
    with extracted.cursor() as cur:
        cur.execute("DELETE FROM extraction_review WHERE document_id BETWEEN 9701 AND 9799")


def test_a_decision_shows_only_in_its_own_scenario(clean):
    c = _client()
    key = _obs(c, OTHER)[0]["obs_key"]
    assert _obs(c, SID)[0]["obs_key"] == key, "the same article, the same observation"
    _decide(c, OTHER, key, "Ana", "accepted")
    assert _obs(c, OTHER)[0]["review_status"] == "accepted"
    mine = _obs(c, SID)[0]
    assert mine["review_status"] == "unreviewed" and mine["reviews"] == []


def test_the_same_reviewer_name_in_another_scenario_overwrites_nothing(clean):
    c = _client()
    key = _obs(c, OTHER)[0]["obs_key"]
    _decide(c, OTHER, key, "Ana", "accepted")
    _decide(c, SID, key, "Ana", "rejected")
    assert _obs(c, OTHER)[0]["review_status"] == "accepted"
    assert _obs(c, SID)[0]["review_status"] == "rejected"
    # Clearing one scenario's decision leaves the other's.
    _decide(c, SID, key, "Ana", "clear")
    assert _obs(c, OTHER)[0]["review_status"] == "accepted"
    assert _obs(c, SID)[0]["review_status"] == "unreviewed"


def test_the_summary_counts_its_own_scenarios_decisions_only(clean):
    c = _client()
    key = _obs(c, OTHER)[0]["obs_key"]
    _decide(c, OTHER, key, "Ana", "accepted")
    s = rv.review_summary(OTHER)
    assert {r["reviewer"] for r in s["reviewers"]} == {"Ana"}
    assert all(r["reviewer"] != "Ana" for r in rv.review_summary(SID)["reviewers"])


def test_the_rows_keyed_per_article_move_to_the_scenarios_of_their_article(clean):
    """The table as it was before: no scenario, the per-article key. The startup step moves
    each row to the user scenarios holding its article, drops the row of an article in no
    user scenario, and gives the table its new key; run again, it changes nothing."""
    with clean.cursor() as cur:
        cur.execute("DROP INDEX IF EXISTS extraction_review_scenario_key")
        cur.execute("ALTER TABLE extraction_review ALTER COLUMN scenario_id DROP NOT NULL")
        cur.execute("ALTER TABLE extraction_review ADD CONSTRAINT "
                    "extraction_review_document_id_obs_key_reviewer_key "
                    "UNIQUE (document_id, obs_key, reviewer)")
        cur.execute("INSERT INTO extraction_review (document_id, obs_key, reviewer, status) "
                    "VALUES (%s, 'k1', 'Old', 'accepted'), (9799, 'k1', 'Old', 'rejected')", (SHARED,))
        cur.execute("SELECT scenario_id FROM article_scenarios WHERE document_id = %s "
                    "AND scenario_id LIKE 'usr-%%' ORDER BY 1", (SHARED,))
        holders = [r[0] for r in cur.fetchall()]
    assert set(holders) >= {SID, OTHER}

    rv._ensure_extraction_review()

    with clean.cursor() as cur:
        cur.execute("SELECT scenario_id, document_id, status FROM extraction_review "
                    "WHERE reviewer = 'Old' ORDER BY 1")
        moved = cur.fetchall()
        cur.execute("SELECT count(*) FROM pg_constraint "
                    "WHERE conname = 'extraction_review_document_id_obs_key_reviewer_key'")
        old_key = cur.fetchone()[0]
        cur.execute("SELECT is_nullable FROM information_schema.columns "
                    "WHERE table_name = 'extraction_review' AND column_name = 'scenario_id'")
        nullable = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_indexes WHERE indexname = 'extraction_review_scenario_key'")
        new_key = cur.fetchone()[0]
    assert moved == [(sid, SHARED, "accepted") for sid in holders]
    assert old_key == 0 and nullable == "NO" and new_key == 1

    rv._ensure_extraction_review()
    with clean.cursor() as cur:
        cur.execute("SELECT count(*) FROM extraction_review WHERE reviewer = 'Old'")
        assert cur.fetchone()[0] == len(holders)
