"""Two figures in the synthesis payload described something other than they claimed.

Neither was rendered, so no screen lied; but the payload is an interface, and both
were read by anyone calling the route rather than using the page.

- `double_blind_stats` was a literal block of zeros, so a scenario screened by two
  reviewers reported that neither had done anything. The columns had been there all
  along.
- `pico_coverage_pct` divided by the WHOLE corpus while every other number beside it
  counts the relevant subset, so it fell with every article below the threshold and
  disagreed with the percentage the screen computes for itself.
"""
import pytest

pytest.importorskip("fastapi")

import main

SID = "payload-truth"


@pytest.fixture()
def seeded(db_conn, engine):
    with db_conn.cursor() as cur:
        # The stored flag `has_fulltext_chunk` and its triggers, on this new table (Cost PR C).
        main._ensure_fulltext_chunk_flag(full=True)
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute(
            "INSERT INTO user_scenarios (id, name, query, mode, filters) "
            "VALUES (%s, 'Truth', 'rsv', 'boolean', '{}')", (SID,))
        # 1 et 2 pertinents et avec PICO, 3 pertinent sans PICO, 4 et 5 sous le seuil.
        cur.execute(
            "INSERT INTO literature_document (id, title, abstract, pico_json, source, project_context) VALUES "
            "(1, 'A', 'abstract one, long enough to count', '{\"P\": \"x\"}', 'pubmed', 'literev'),"
            "(2, 'B', 'abstract two, long enough to count', '{\"P\": \"y\"}', 'pubmed', 'literev'),"
            "(3, 'C', 'abstract three, long enough to count', NULL, 'pubmed', 'literev'),"
            "(4, 'D', 'abstract four, long enough to count', NULL, 'pubmed', 'literev'),"
            "(5, 'E', 'abstract five, long enough to count', NULL, 'pubmed', 'literev')")
        cur.execute(
            "INSERT INTO article_scenarios (scenario_id, document_id, similarity_score,"
            " reviewer_1_status, reviewer_2_status) VALUES "
            "(%s, 1, 0.90, 'included', 'included'),"      # les deux, d'accord
            "(%s, 2, 0.80, 'included', 'excluded'),"      # les deux, en conflit
            "(%s, 3, 0.70, 'included', NULL),"            # un seul
            "(%s, 4, 0.10, NULL, NULL),"
            "(%s, 5, 0.05, NULL, NULL)", (SID, SID, SID, SID, SID))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


def test_the_double_blind_block_counts_what_the_reviewers_really_did(seeded):
    st = main.get_user_scenario_evidence_brief(SID)["double_blind_stats"]
    assert st["reviewer_1_done"] == 3
    assert st["reviewer_2_done"] == 2
    assert st["both_done"] == 2
    assert st["agreements"] == 1
    assert st["conflicts"] == 1


def test_a_scenario_nobody_screened_twice_still_reads_as_zero(seeded, db_conn):
    """Zero must mean zero, which is exactly what the literal block could not say."""
    with db_conn.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET reviewer_1_status = NULL,"
                    " reviewer_2_status = NULL WHERE scenario_id = %s", (SID,))
    st = main.get_user_scenario_evidence_brief(SID)["double_blind_stats"]
    assert set(st.values()) == {0}


def test_pico_coverage_is_counted_over_the_relevant_subset(seeded):
    """Three articles are relevant and two carry a PICO: two thirds, not two fifths."""
    cs = main.get_user_scenario_evidence_brief(SID)["corpus_stats"]
    assert cs["relevant"] == 3 and cs["relevant_with_pico"] == 2
    assert cs["pico_coverage_pct"] == 66.7            # et non 40.0 sur les cinq
