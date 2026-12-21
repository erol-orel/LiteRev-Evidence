"""Narrowing the corpus by cluster or by concept, without inventing a second corpus.

The decision this module makes is a screening decision, so it is written where screening
is written: `screening_status = 'excluded'` on the scenario's own link row. Everything
downstream already reads through that, which is the whole reason for the choice, and these
tests check that it is true rather than assumed: the relevance gate shrinks, the threshold
curve shrinks with it, PRISMA shows the reason, and the same document in ANOTHER scenario
is untouched.

The hazard the pure tests exist for: the clustering is a projection capped at
CLUSTER_MAX_DOCS, and the concept map only covers articles with extracted concepts. "Keep
clusters 3 and 7" therefore says NOTHING about the articles those projections never saw,
and throwing them out on that basis would silently shrink a corpus by thousands. They are
kept unless the caller asks otherwise, and they are counted on their own line either way.
"""
import json

import pytest

pytest.importorskip("fastapi")

import main
from api.subsets import (
    SUBSET_REASON_PREFIX,
    describe_selection,
    plan_subset,
    scope_threshold_of,
)
from conftest import app_client as _client, WRITE_HEADERS as HDR

SID = "usr-subset-test"
OTHER = "usr-subset-other"
IDS = (9601, 9602, 9603, 9604, 9605, 9606)


# ── Pure: who is kept, who goes, and who could not be judged ────────────────
def test_an_article_the_clustering_never_saw_is_kept_not_thrown_out():
    """The clustering stops at CLUSTER_MAX_DOCS. An article past that cap has no cluster,
    which is not the same as "not in the clusters you chose": the projection has no
    opinion about it. Excluding it would shrink a corpus by thousands on the strength of a
    computation that never looked at them."""
    plan = plan_subset([1, 2, 3, 4, 5], cluster_of={1: 0, 2: 0, 3: 1, 4: 1}, clusters_wanted={0})
    assert plan["keep_ids"] == [1, 2, 5]          # 5 was never clustered, and stays
    assert plan["exclude_ids"] == [3, 4]
    assert plan["undecided_ids"] == [5]
    assert plan["by_dimension"]["clusters"] == {"in": 2, "out": 2, "unknown": 1}


def test_the_unjudged_go_only_when_the_caller_says_so():
    plan = plan_subset([1, 2, 3, 4, 5], cluster_of={1: 0, 2: 0, 3: 1, 4: 1},
                       clusters_wanted={0}, unassigned="exclude")
    assert plan["exclude_ids"] == [3, 4, 5]
    assert plan["undecided"] == 1                 # still reported, not absorbed silently


def test_a_dimension_that_cannot_judge_neither_saves_nor_condemns():
    """Article 1 is in the chosen cluster and has no extracted concepts. Under
    `combine='all'` the concept dimension abstains rather than vetoing, so the article
    survives on the cluster's verdict alone."""
    plan = plan_subset([1, 2], cluster_of={1: 0, 2: 0}, clusters_wanted={0},
                       concept_match={2}, concept_known={2}, combine="all")
    assert plan["keep_ids"] == [1, 2]
    assert plan["exclude_ids"] == []
    # ... and an article the concepts DO judge, and reject, still goes.
    plan = plan_subset([1, 2], cluster_of={1: 0, 2: 0}, clusters_wanted={0},
                       concept_match=set(), concept_known={2}, combine="all")
    assert plan["exclude_ids"] == [2] and plan["keep_ids"] == [1]


def test_combine_all_is_an_intersection_and_combine_any_a_union():
    kw = dict(cluster_of={1: 0, 2: 1, 3: 0, 4: 1}, clusters_wanted={0},
              concept_match={1, 2}, concept_known={1, 2, 3, 4})
    assert plan_subset([1, 2, 3, 4], combine="all", **kw)["keep_ids"] == [1]
    assert plan_subset([1, 2, 3, 4], combine="any", **kw)["keep_ids"] == [1, 2, 3]


def test_an_article_no_dimension_can_judge_is_undecided_not_excluded():
    plan = plan_subset([7], cluster_of={}, clusters_wanted={0},
                       concept_match=set(), concept_known=set())
    assert plan["undecided_ids"] == [7] and plan["exclude_ids"] == []
    assert plan["by_dimension"] == {"clusters": {"in": 0, "out": 0, "unknown": 1},
                                    "concepts": {"in": 0, "out": 0, "unknown": 1}}


def test_a_selection_with_no_dimension_is_refused():
    with pytest.raises(ValueError):
        plan_subset([1, 2])
    with pytest.raises(ValueError):
        plan_subset([1], cluster_of={}, clusters_wanted=set(), combine="sometimes")


def test_the_stored_reason_names_the_clusters_rather_than_numbering_them():
    """Cluster ids are positions in one computation and change at the next recompute, so a
    reason reading "scope: not in clusters 3, 7" would be unreadable a week later, and
    wrong. The name goes in, and the string is what PRISMA will show."""
    reason = describe_selection([2], {2: "Vector control"}, ["dengue virus"], "all", "keep")
    assert reason.startswith(SUBSET_REASON_PREFIX)
    assert "Vector control" in reason and "dengue virus" in reason
    assert "cluster 2" not in reason
    assert "hors projection" in describe_selection([2], {2: "V"}, None, "all", "exclude")


def test_the_reason_records_the_threshold_the_narrowing_was_applied_at():
    """A narrowing only ever judged the articles relevant AT THAT MOMENT. Lowering the
    threshold afterwards brings in articles it never saw, and with the threshold absent
    from the record nothing anywhere could say where that boundary is: not PRISMA, not the
    threshold curve, not the person rereading it next month."""
    reason = describe_selection([0], {0: "Vector control"}, None, "all", "keep", threshold=0.6801)
    assert reason.startswith(f"{SUBSET_REASON_PREFIX} (seuil 0.6801) hors de")
    assert scope_threshold_of(reason) == 0.6801
    # A reviewer's own free-text reason carries no threshold, and that is not an error.
    assert scope_threshold_of("wrong population") is None
    assert scope_threshold_of(None) is None
    assert scope_threshold_of("scope: hors de clusters X") is None


def test_a_long_selection_keeps_its_threshold():
    """The reason is cut at 480 characters. With the threshold written last, a selection
    of thirty concepts lost it, and with it `judged_above_threshold` and the curve's
    warning. It is written first now."""
    concepts = [f"a fairly long concept label number {i}" for i in range(30)]
    reason = describe_selection(None, None, concepts, "all", "keep", threshold=0.52)
    assert len(reason) == 480
    assert scope_threshold_of(reason) == 0.52


def test_a_reason_written_before_the_change_is_still_read():
    """Narrowings already in production carry the threshold at the END of their reason."""
    old = "scope: hors de clusters Transmission (seuil 0.45)"
    assert scope_threshold_of(old) == 0.45
    # A cluster NAMED with a threshold-like text does not fool the new reading.
    new = describe_selection([0], {0: "Seuils (seuil 0.3)"}, None, "all", "keep", threshold=0.6)
    assert scope_threshold_of(new) == 0.6


# ── Integration: the decision lands where the rest of the app reads ─────────
def _clustering_cache(groups: dict[int, list[int]], names: dict[int, str]) -> str:
    return json.dumps({
        "n_docs": sum(len(v) for v in groups.values()),
        "n_docs_total": sum(len(v) for v in groups.values()),
        "n_clusters": len(groups),
        "method": "test",
        "lang": "en",
        "clusters": [{"cluster_id": cid, "cluster_name": names[cid], "is_noise": cid == -1,
                      "n_docs": len(ids), "top_words": [], "summary": "",
                      "points": [{"id": i, "x": 0.0, "y": 0.0} for i in ids]}
                     for cid, ids in groups.items()],
    })


@pytest.fixture()
def seeded(db_conn, engine):
    with db_conn.cursor() as cur:
        for sid in (SID, OTHER):
            cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
        for sid, name in ((SID, "Subset"), (OTHER, "Another scenario")):
            cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                        "VALUES (%s, %s, 'dengue', 'boolean', '{}', TRUE)", (sid, name))
        cur.execute(
            "INSERT INTO literature_document (id, title, abstract, source, is_duplicate, project_context) VALUES "
            "(9601, 'Transmission A', 'a study of transmission in households', 'pubmed', false, 'literev'),"
            "(9602, 'Transmission B', 'another transmission study, in schools', 'pubmed', false, 'literev'),"
            "(9603, 'Vector A', 'a study of vector control by larviciding', 'pubmed', false, 'literev'),"
            "(9604, 'Vector B', 'another vector study, with bed nets', 'pubmed', false, 'literev'),"
            "(9605, 'Never clustered', 'past the projection cap of the clustering', 'pubmed', false, 'literev'),"
            "(9606, 'Reviewer excluded', 'thrown out by hand, for its own reason', 'pubmed', false, 'literev')")
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, screening_status, screening_reason) VALUES "
                    "(%s, 9601, 0.90, NULL, NULL), (%s, 9602, 0.85, NULL, NULL),"
                    "(%s, 9603, 0.80, NULL, NULL), (%s, 9604, 0.75, NULL, NULL),"
                    "(%s, 9605, 0.70, NULL, NULL),"
                    "(%s, 9606, 0.95, 'excluded', 'wrong population')", (SID,) * 6)
        # The SAME document also belongs to another scenario, untouched by any of this.
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES (%s, 9603, 0.88)", (OTHER,))
        for sid in (SID, OTHER):
            cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45) "
                        "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45", (sid,))
        # Clusters: 0 = transmission (9601, 9602), 1 = vectors (9603, 9604).
        # 9605 is in NO cluster: the projection stopped before it.
        cur.execute("UPDATE scenario_settings SET clustering_json = %s::jsonb, "
                    "clustering_generated_at = NOW() WHERE scenario_id = %s",
                    (_clustering_cache({0: [9601, 9602], 1: [9603, 9604]},
                                       {0: "Transmission", 1: "Vector control"}), SID))
    yield db_conn
    with db_conn.cursor() as cur:
        for sid in (SID, OTHER):
            cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))


def test_a_preview_writes_nothing(seeded):
    body = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"clusters": [0]}).json()
    assert body["keep"] == 3 and body["exclude"] == 2 and body["undecided"] == 1
    assert body["exclude_sample"] == [9603, 9604]
    assert body["undecided_sample"] == [9605]     # never clustered, kept
    with seeded.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = %s "
                    "AND screening_status = 'excluded'", (SID,))
        assert cur.fetchone()[0] == 1             # only the reviewer's own, from the fixture


def test_applying_excludes_exactly_what_the_preview_announced(seeded):
    out = _client().post(f"/user-scenarios/{SID}/subset/apply",
                         json={"clusters": [0]}, headers=HDR).json()
    assert out["status"] == "applied" and out["applied"] == 2
    assert out["reason"].startswith(SUBSET_REASON_PREFIX) and "Transmission" in out["reason"]
    with seeded.cursor() as cur:
        cur.execute("SELECT document_id FROM article_scenarios WHERE scenario_id = %s "
                    "AND screening_status = 'excluded' AND screening_reason LIKE %s "
                    "ORDER BY document_id", (SID, SUBSET_REASON_PREFIX + "%"))
        assert [r[0] for r in cur.fetchall()] == [9603, 9604]
        # A narrowing is a reviewer's exclusion: it names its key (WP-39), the master's here.
        cur.execute("SELECT DISTINCT screened_by FROM article_scenarios WHERE scenario_id = %s "
                    "AND screening_reason LIKE %s", (SID, SUBSET_REASON_PREFIX + "%"))
        assert cur.fetchall() == [("master",)]


def test_narrowing_one_scenario_leaves_the_same_document_alone_in_another(seeded):
    """THE reason this writes to article_scenarios and never to the document row: 9603 also
    belongs to another scenario. Restricting the scope of one review must not delete an
    article from someone else's."""
    _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR)
    with seeded.cursor() as cur:
        cur.execute("SELECT screening_status FROM article_scenarios "
                    "WHERE scenario_id = %s AND document_id = 9603", (OTHER,))
        assert cur.fetchone()[0] is None
        # The document row carries no decision at all: the legacy global one is dropped.
        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'literature_document' "
                    "AND column_name = 'screening_status'")
        assert cur.fetchone() is None


def test_the_rest_of_the_app_sees_the_narrowed_corpus(seeded):
    """The point of writing it as a screening decision: nothing else had to be taught
    about it. The full-corpus digest and the threshold curve both shrink on their own,
    because both already read through the shared relevance gate."""
    before = main.corpus_digest(SID, 0.45)["n_articles"]
    curve_before = _client().get(f"/scenarios/{SID}/threshold-curve").json()
    _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR)
    after = main.corpus_digest(SID, 0.45)["n_articles"]
    curve_after = _client().get(f"/scenarios/{SID}/threshold-curve").json()
    assert before == 5 and after == 3
    assert curve_before["candidates"] == 5 and curve_after["candidates"] == 3


def test_prisma_shows_the_reason_so_a_methods_section_can_state_it(seeded):
    _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR)
    prisma = _client().get(f"/user-scenarios/{SID}/prisma").json()
    reasons = {r["reason"]: r["articles"] for r in prisma["manual_curation"]["excluded_by_reason"]}
    assert any(k.startswith(SUBSET_REASON_PREFIX) and v == 2 for k, v in reasons.items())
    assert reasons.get("wrong population") == 1      # the reviewer's own, still its own line
    assert prisma["manual_curation"]["excluded"] == 3


def test_undo_restores_the_scope_exclusions_and_only_those(seeded):
    """A reviewer's per-article exclusions are hours of work and carry their own reasons.
    Undoing a scope narrowing must not touch them."""
    _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR)
    out = _client().post(f"/user-scenarios/{SID}/subset/undo", headers=HDR).json()
    assert out["restored"] == 2
    with seeded.cursor() as cur:
        cur.execute("SELECT document_id, screening_reason FROM article_scenarios "
                    "WHERE scenario_id = %s AND screening_status = 'excluded'", (SID,))
        assert cur.fetchall() == [(9606, "wrong population")]
    assert main.corpus_digest(SID, 0.45)["n_articles"] == 5


def test_a_manual_inclusion_is_never_covered_in_silence_by_a_narrowing(seeded):
    """Un relecteur avait rescapé l'article en le LISANT. Une règle de périmètre
    appliquée en un clic ne défait pas cette lecture.

    Avant : le découpage l'écrivait 'excluded' avec un motif « scope: … », puis `undo`
    remettait littéralement 'pending' et NULL. L'article, sous le seuil et sans
    inclusion, quittait le corpus pertinent, et le travail du relecteur avec lui."""
    with seeded.cursor() as cur:
        # 9603 est dans le cluster « Vector control », donc hors d'une sélection sur le
        # cluster 0 ; et un relecteur l'a inclus à la main.
        cur.execute("UPDATE article_scenarios SET screening_status = 'included',"
                    " screening_reason = 'relu, pertinent malgré le devis'"
                    " WHERE scenario_id = %s AND document_id = 9603", (SID,))
        seeded.commit()
    plan = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"clusters": [0]}).json()
    assert plan["kept_manual"] == 1, "l'inclusion manuelle allait être recouverte"
    assert 9603 in plan["kept_manual_sample"]
    assert 9603 not in plan["exclude_sample"]
    out = _client().post(f"/user-scenarios/{SID}/subset/apply",
                         json={"clusters": [0]}, headers=HDR).json()
    assert out["applied"] == 1 and out["kept_manual"] == 1
    with seeded.cursor() as cur:
        cur.execute("SELECT screening_status, screening_reason FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = 9603", (SID,))
        assert cur.fetchone() == ("included", "relu, pertinent malgré le devis")


def test_undo_restores_the_prior_state_instead_of_writing_a_literal_pending(seeded):
    """`undo` RESTAURE, il ne réécrit pas.

    Il écrivait littéralement 'pending' et NULL sur toute ligne portant un motif
    « scope: … ». Ce qui s'y trouvait avant était donc perdu, quoi que ce fût. Le
    découpage conserve maintenant l'état antérieur, et `undo` le rend ; à défaut (un
    découpage appliqué par une version antérieure), il retombe sur 'pending'."""
    _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR)
    with seeded.cursor() as cur:
        # L'état conservé est rendu tel quel : on le pose ici pour éprouver la
        # restauration elle-même, sans dépendre de ce qu'un découpage recouvre.
        cur.execute("UPDATE article_scenarios SET prior_screening_status = 'included',"
                    " prior_screening_reason = 'relu, pertinent malgré le devis'"
                    " WHERE scenario_id = %s AND document_id = 9603", (SID,))
        seeded.commit()
    _client().post(f"/user-scenarios/{SID}/subset/undo", headers=HDR)
    with seeded.cursor() as cur:
        cur.execute("SELECT document_id, screening_status, screening_reason,"
                    " prior_screening_status FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id IN (9603, 9604)"
                    " ORDER BY document_id", (SID,))
        rows = cur.fetchall()
    assert rows[0] == (9603, "included", "relu, pertinent malgré le devis", None), (
        "l'état conservé n'a pas été rendu : undo écrit encore 'pending' et NULL")
    # 9604 n'avait rien avant le découpage : il revient « en attente », sans motif.
    assert rows[1] == (9604, "pending", None, None)


def test_the_narrowing_in_force_is_readable_instead_of_invisible(seeded):
    assert _client().get(f"/user-scenarios/{SID}/subset").json()["narrowed"] is False
    _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR)
    state = _client().get(f"/user-scenarios/{SID}/subset").json()
    assert state["narrowed"] is True and state["excluded_by_scope"] == 2
    assert len(state["steps"]) == 1 and state["steps"][0]["articles"] == 2
    assert "Transmission" in state["steps"][0]["reason"]
    assert state["steps"][0]["applied_at_threshold"] == 0.45
    assert state["judged_above_threshold"] == 0.45


def test_the_corpus_reports_what_the_analyses_read_not_only_what_scores_high(seeded):
    """"N above the threshold" counts SCORES. Once a narrowing can be in force, articles
    above the threshold can be out of scope, and the badge said 291 while the extractions
    read 190.

    The count is taken from the shared gate, never derived as "above the threshold minus
    the excluded": that subtraction drops the articles a reviewer rescued BELOW the
    threshold, which do feed the extractions. On a real corpus it gave 178 for 190."""
    before = _client().get(f"/user-scenarios/{SID}/corpus").json()
    assert before["relevant"] == main.corpus_digest(SID, 0.45)["n_articles"] == 5
    _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR)
    after = _client().get(f"/user-scenarios/{SID}/corpus").json()
    assert after["above_threshold"] == before["above_threshold"]      # the scores did not move
    assert after["relevant"] == 3 == main.corpus_digest(SID, 0.45)["n_articles"]
    # Now the case where the subtraction really bites: rescue 9605 by hand, BELOW the
    # threshold. It feeds the extractions and no arithmetic over above-threshold counts
    # can see it.
    with seeded.cursor() as cur:
        cur.execute("UPDATE article_scenarios SET similarity_score = 0.10, "
                    "screening_status = 'included' WHERE scenario_id = %s AND document_id = 9605",
                    (SID,))
    r = _client().get(f"/user-scenarios/{SID}/corpus").json()
    naive = r["above_threshold"] - 3                  # 9603, 9604 narrowed, 9606 by the reviewer
    assert naive == 2
    assert r["relevant"] == 3 == main.corpus_digest(SID, 0.45)["n_articles"] > naive


def test_the_threshold_curve_warns_that_a_narrowing_judged_only_part_of_the_corpus(seeded):
    """The trap a real walkthrough exposed. After narrowing by cluster at threshold 0.45,
    the curve happily offers thresholds BELOW it, which bring back articles the narrowing
    never judged, with nothing to say so. The curve now carries the boundary."""
    assert _client().get(f"/scenarios/{SID}/threshold-curve").json()["scope"] is None
    _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR)
    scope = _client().get(f"/scenarios/{SID}/threshold-curve").json()["scope"]
    assert scope == {"excluded_by_scope": 2, "judged_above_threshold": 0.45}
    # Undoing takes the warning away with the narrowing.
    _client().post(f"/user-scenarios/{SID}/subset/undo", headers=HDR)
    assert _client().get(f"/scenarios/{SID}/threshold-curve").json()["scope"] is None


def test_a_selection_that_changes_nothing_says_so_instead_of_writing(seeded):
    out = _client().post(f"/user-scenarios/{SID}/subset/apply",
                         json={"clusters": [0, 1]}, headers=HDR).json()
    assert out["status"] == "noop" and out["applied"] == 0
    assert _client().get(f"/user-scenarios/{SID}/subset").json()["narrowed"] is False


def _recluster(conn, groups, names):
    """What recomputing the clustering does, which a second narrowing by cluster REQUIRES:
    applying drops the cached projection, because it described the previous corpus."""
    with conn.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET clustering_json = %s::jsonb, "
                    "clustering_generated_at = NOW() WHERE scenario_id = %s",
                    (_clustering_cache(groups, names), SID))


def test_a_second_narrowing_by_cluster_needs_the_clustering_recomputed_first(seeded):
    """Applying drops the clustering cache on purpose, so the follow-up narrowing cannot
    be computed from a projection of the corpus that no longer exists. It says so rather
    than reusing it."""
    _client().post(f"/user-scenarios/{SID}/subset/apply",
                   json={"clusters": [0, 1], "unassigned": "exclude"}, headers=HDR)
    again = _client().post(f"/user-scenarios/{SID}/subset/apply",
                           json={"clusters": [0]}, headers=HDR)
    detail = again.json()["detail"]
    # Coded since 5 November 2026: the interface says it in its own language.
    assert again.status_code == 404 and detail["code"] in ("clustering_stale", "clustering_missing")
    assert "clustering" in detail["message"].lower()


def test_narrowings_compound_and_the_state_lists_each_step(seeded):
    """Applying twice narrows further rather than replacing, so the state endpoint has to
    carry both steps: undo is how you broaden, and nobody should have to remember what
    they already applied."""
    first = _client().post(f"/user-scenarios/{SID}/subset/apply",
                           json={"clusters": [0, 1], "unassigned": "exclude"}, headers=HDR).json()
    assert first["applied"] == 1                       # the never-clustered 9605
    _recluster(seeded, {0: [9601, 9602], 1: [9603, 9604]},
               {0: "Transmission", 1: "Vector control"})
    second = _client().post(f"/user-scenarios/{SID}/subset/apply",
                            json={"clusters": [0]}, headers=HDR).json()
    assert second["applied"] == 2                      # and now the vector cluster
    state = _client().get(f"/user-scenarios/{SID}/subset").json()
    assert state["excluded_by_scope"] == 3
    assert len(state["steps"]) == 2
    # Undoing without naming a step takes all of them back.
    assert _client().post(f"/user-scenarios/{SID}/subset/undo", headers=HDR).json()["restored"] == 3
    assert main.corpus_digest(SID, 0.45)["n_articles"] == 5


def test_one_step_can_be_undone_by_its_reason(seeded):
    _client().post(f"/user-scenarios/{SID}/subset/apply",
                   json={"clusters": [0, 1], "unassigned": "exclude"}, headers=HDR)
    _recluster(seeded, {0: [9601, 9602], 1: [9603, 9604]},
               {0: "Transmission", 1: "Vector control"})
    _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR)
    steps = _client().get(f"/user-scenarios/{SID}/subset").json()["steps"]
    target = next(s for s in steps if s["articles"] == 2)
    out = _client().post(f"/user-scenarios/{SID}/subset/undo",
                         params={"reason": target["reason"]}, headers=HDR).json()
    assert out["restored"] == 2
    assert _client().get(f"/user-scenarios/{SID}/subset").json()["excluded_by_scope"] == 1


def test_a_selection_that_would_empty_the_corpus_is_refused(seeded):
    """A corpus of zero is not a narrowing, it is a mistake, and every extraction
    downstream would then describe nothing while still looking like it worked."""
    with seeded.cursor() as cur:        # a cluster that holds no article of this scenario
        cur.execute("UPDATE scenario_settings SET clustering_json = %s::jsonb WHERE scenario_id = %s",
                    (_clustering_cache({0: [9601, 9602, 9603, 9604, 9605], 7: [999999]},
                                       {0: "Everything", 7: "Elsewhere"}), SID))
    r = _client().post(f"/user-scenarios/{SID}/subset/apply",
                       json={"clusters": [7]}, headers=HDR)
    assert r.status_code == 422 and "no article" in r.json()["detail"].lower()
    r = _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [7]},
                       headers={**HDR, "X-LiteRev-Lang": "fr"})
    assert r.status_code == 422 and "aucun article" in r.json()["detail"].lower()
    with seeded.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = %s "
                    "AND screening_reason LIKE %s", (SID, SUBSET_REASON_PREFIX + "%"))
        assert cur.fetchone()[0] == 0


def test_a_selection_with_no_dimension_at_all_is_refused(seeded):
    r = _client().post(f"/user-scenarios/{SID}/subset/preview", json={})
    assert r.status_code == 422


def _tag(conn, doc_id: int, *concepts: tuple[str, str]) -> None:
    payload = json.dumps({"concepts": [{"t": t, "en": en, "fr": en} for t, en in concepts]})
    with conn.cursor() as cur:
        cur.execute("UPDATE literature_document SET concepts_json = %s::jsonb WHERE id = %s",
                    (payload, doc_id))


def test_narrowing_by_concept_keeps_the_articles_whose_concepts_were_never_extracted(seeded):
    """The concept map's blind spot is different from the clustering's but has the same
    shape: an article with no extracted concepts is not "about something else", it is
    uncharacterised. 9605 has no concepts_json and must survive a concept narrowing."""
    _tag(seeded, 9601, ("pathogen", "dengue virus"))
    _tag(seeded, 9602, ("pathogen", "dengue virus"))
    _tag(seeded, 9603, ("vector", "Aedes albopictus"))
    _tag(seeded, 9604, ("vector", "Aedes albopictus"))
    body = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"concepts": ["pathogen:dengue virus"]}).json()
    assert body["by_dimension"]["concepts"] == {"in": 2, "out": 2, "unknown": 1}
    assert body["exclude_sample"] == [9603, 9604]
    assert body["undecided_sample"] == [9605]
    assert body["meta"]["concepts"]["labels"] == ["dengue virus"]


def test_a_cluster_and_a_concept_narrow_together(seeded):
    """The composition the reviewer asked for: this cluster, and among it, this concept.
    `combine='all'` is an intersection over the dimensions that can judge."""
    _tag(seeded, 9601, ("pathogen", "dengue virus"))
    _tag(seeded, 9602, ("pathogen", "chikungunya virus"))
    _tag(seeded, 9603, ("pathogen", "dengue virus"))
    _tag(seeded, 9604, ("pathogen", "chikungunya virus"))
    body = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"clusters": [0], "concepts": ["pathogen:dengue virus"],
                                "combine": "all"}).json()
    assert body["exclude_sample"] == [9602, 9603, 9604]    # 9602 wrong pathogen, 9603/4 wrong cluster
    assert body["keep"] == 2                               # 9601, plus the unjudged 9605
    union = _client().post(f"/user-scenarios/{SID}/subset/preview",
                           json={"clusters": [0], "concepts": ["pathogen:dengue virus"],
                                 "combine": "any"}).json()
    assert union["exclude_sample"] == [9604]               # only the one both dimensions reject


def test_a_concept_absent_from_the_map_is_a_404_not_an_empty_selection(seeded):
    _tag(seeded, 9601, ("pathogen", "dengue virus"))
    r = _client().post(f"/user-scenarios/{SID}/subset/preview",
                       json={"concepts": ["pathogen:measles virus"]})
    assert r.status_code == 404 and "measles virus" in r.json()["detail"]


def _many_concepts(conn, n=70):
    """9601 and 9602 cite seventy outcomes each: more than the sixty nodes the map draws.
    9603 and 9604 cite one pathogen; 9605 has no concept at all."""
    with conn.cursor() as cur:
        payload = json.dumps({"concepts": [{"t": "outcome", "en": f"outcome number {k:02d}",
                                            "fr": f"issue {k:02d}"} for k in range(n)]})
        cur.execute("UPDATE literature_document SET concepts_json = %s::jsonb WHERE id IN (9601, 9602)",
                    (payload,))
    _tag(conn, 9603, ("pathogen", "dengue virus"))
    _tag(conn, 9604, ("pathogen", "dengue virus"))


def test_a_concept_beyond_the_drawn_map_can_narrow_the_corpus(seeded):
    """THE defect: the narrowing looked concepts up among the map's sixty nodes, so a
    concept of the corpus the map did not draw answered 404, and a "keep the map as
    composed" could only keep what the screen had room for."""
    _many_concepts(seeded)
    rows, n_total = main._concept_rows(SID)
    drawn = {n["label"]["en"] for n in main._build_concept_graph(rows, n_total=n_total)["nodes"]}
    beyond = next(f"outcome number {k:02d}" for k in range(70)
                  if f"outcome number {k:02d}" not in drawn)
    body = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"concepts": [f"outcome:{beyond}"]}).json()
    assert body["by_dimension"]["concepts"] == {"in": 2, "out": 2, "unknown": 1}
    assert body["exclude_sample"] == [9603, 9604]


def test_the_composed_map_narrows_by_its_filters_not_by_what_is_drawn(seeded):
    """Hiding a type, raising the minimum or removing a concept is a choice; the sixty
    nodes and the fourteen per type are not. The composed map is sent as its filters and
    resolved on the full index."""
    _many_concepts(seeded)
    body = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"concept_filter": {"exclude_types": ["pathogen"], "min_count": 1,
                                                   "exclude": []}}).json()
    # Every outcome is kept, not only the ones the map draws: 9601 and 9602 are in.
    assert body["by_dimension"]["concepts"] == {"in": 2, "out": 2, "unknown": 1}
    assert body["exclude_sample"] == [9603, 9604]
    assert body["meta"]["concepts"]["composed"] is True
    assert body["meta"]["concepts"]["n_concepts"] == 70
    assert "carte composée" in body["reason"] and "sans les types pathogen" in body["reason"]
    # Removing the dengue concept by hand instead of its type gives the same corpus.
    same = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"concept_filter": {"exclude": ["pathogen:dengue virus"]}}).json()
    assert same["exclude_sample"] == [9603, 9604]


def test_a_reason_given_by_the_caller_still_records_the_threshold(seeded):
    out = _client().post(f"/user-scenarios/{SID}/subset/apply",
                         json={"clusters": [0], "reason": "hors sujet pour la revue"},
                         headers=HDR).json()
    assert out["reason"] == f"{SUBSET_REASON_PREFIX} (seuil 0.45) hors sujet pour la revue"
    assert _client().get(f"/user-scenarios/{SID}/subset").json()["judged_above_threshold"] == 0.45


def test_a_selection_without_a_clustering_cache_says_so_instead_of_emptying_the_corpus(seeded):
    """Without a cached clustering, EVERY article is unclustered. A naive implementation
    would call them all "not in the clusters you chose" and throw the corpus away."""
    with seeded.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET clustering_json = NULL WHERE scenario_id = %s", (SID,))
    r = _client().post(f"/user-scenarios/{SID}/subset/preview", json={"clusters": [0]})
    detail = r.json()["detail"]
    assert r.status_code == 404 and detail["code"] == "clustering_missing"
    assert "clustering" in detail["message"].lower()


def test_an_unknown_cluster_is_a_404_naming_the_ones_that_exist(seeded):
    r = _client().post(f"/user-scenarios/{SID}/subset/preview", json={"clusters": [42]})
    assert r.status_code == 404 and "42" in r.json()["detail"]


def test_applying_needs_the_write_key(seeded):
    assert _client().post(f"/user-scenarios/{SID}/subset/apply",
                          json={"clusters": [0]}).status_code in (401, 403)
    assert _client().post(f"/user-scenarios/{SID}/subset/undo").status_code in (401, 403)


def test_applying_dates_the_caches_computed_on_the_old_corpus(seeded):
    """The clustering on screen described a corpus that no longer exists. Serving it after
    the narrowing would present the previous corpus as the current one, which is the exact
    failure the threshold slider had.

    It is no longer destroyed for that: each of its groups carries a summary written by
    the model, and a dozen calls were being thrown away by a single article changing
    sides. The narrowing DATES it instead, and the three places that could mislead are
    each closed: the tab shows the two dates, the readiness panel reads it as older than
    the corpus, and a selection by cluster number refuses outright (the test above),
    because group 0 of the previous projection is not group 0 of this one."""
    # Les trois sont là AVANT : le clustering vient du fixture, les deux autres non, et
    # l'ancienne version de ce test lisait leur NULL d'origine comme une destruction.
    with seeded.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET concept_graph_json = %s::jsonb, "
                    "recommended_actions_json = %s::jsonb WHERE scenario_id = %s",
                    (json.dumps({"nodes": []}), json.dumps({"en": ["Watch the markets."]}), SID))
    _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR)
    with seeded.cursor() as cur:
        cur.execute("SELECT clustering_json, concept_graph_json, recommended_actions_json, "
                    "corpus_moved_at FROM scenario_settings WHERE scenario_id = %s", (SID,))
        clustering, concepts, actions, moved = cur.fetchone()
    assert moved is not None, "the narrowing was not recorded, so nothing can read as old"
    for paid in (clustering, actions):
        assert paid is not None, "a paid artefact was destroyed by a narrowing"
    # The concept map is a free count of the annotations stored on each article: dropped,
    # and recounted on read for the narrowed corpus (6 November 2026).
    assert concepts is None, "the concept map of the previous corpus is still served"

    # And it is served as what it is: old, with both dates.
    from api.clustering import _load_viz_cache

    got = _load_viz_cache(SID, "clustering")
    assert got and got["stale"] is True and got["built_at"] and got["corpus_moved_at"]


# ── narrowing by study design and by evidence level ──────────────────────────
# The dimension the user asked for, with the same semantics as the clusters: it EXCLUDES
# from the corpus, so every extraction afterwards reads the narrowed set and the PRISMA
# records it as a reviewer decision rather than a display filter.

_DESIGNS = {1: "Essai contrôlé randomisé", 2: "Cohorte", 3: "Essai contrôlé randomisé",
            4: "Devis non précisé"}
_LEVELS = {1: "Élevée", 2: "Faible", 3: "Élevée", 4: "Non évaluée"}


def test_keeping_only_one_design_excludes_the_rest():
    got = plan_subset([1, 2, 3, 4], design_of=_DESIGNS,
                      designs_wanted={"Essai contrôlé randomisé"})
    assert got["keep_ids"] == [1, 3] and got["exclude_ids"] == [2, 4]


def test_keeping_only_strong_evidence():
    got = plan_subset([1, 2, 3, 4], level_of=_LEVELS, levels_wanted={"Élevée"})
    assert got["keep_ids"] == [1, 3] and got["exclude_ids"] == [2, 4]


def test_an_unstated_design_is_a_verdict_not_an_abstention():
    """Unlike a cluster, which can genuinely not know an article (capped projection), the
    design map has READ every relevant article. "Devis non précisé" is what it found, so a
    reviewer can decide to keep or drop those rather than have the dimension abstain."""
    got = plan_subset([1, 2, 3, 4], design_of=_DESIGNS, designs_wanted={"Devis non précisé"})
    assert got["keep_ids"] == [4]
    assert got["undecided_ids"] == [], "nothing abstained: every article was judged"


def test_an_article_missing_from_the_map_still_abstains():
    """A row added after the map was built is genuinely unjudged, and `unassigned` decides
    its fate as it does everywhere else."""
    got = plan_subset([1, 99], design_of=_DESIGNS, designs_wanted={"Cohorte"})
    assert got["undecided_ids"] == [99] and 99 in got["keep_ids"]
    strict = plan_subset([1, 99], design_of=_DESIGNS, designs_wanted={"Cohorte"},
                         unassigned="exclude")
    assert 99 in strict["exclude_ids"]


def test_design_and_level_combine_like_every_other_dimension():
    """`all` keeps what both accept; `any` keeps what either does. A dimension that cannot
    judge still does not vote."""
    both = plan_subset([1, 2, 3, 4], design_of=_DESIGNS, designs_wanted={"Cohorte"},
                       level_of=_LEVELS, levels_wanted={"Élevée"}, combine="all")
    assert both["keep_ids"] == [], "no article is both a cohort and strong evidence"
    either = plan_subset([1, 2, 3, 4], design_of=_DESIGNS, designs_wanted={"Cohorte"},
                         level_of=_LEVELS, levels_wanted={"Élevée"}, combine="any")
    assert either["keep_ids"] == [1, 2, 3]


def test_the_tally_names_the_new_dimensions():
    got = plan_subset([1, 2, 3, 4], design_of=_DESIGNS, designs_wanted={"Cohorte"},
                      level_of=_LEVELS, levels_wanted={"Élevée"})
    assert set(got["by_dimension"]) == {"designs", "levels"}
    assert got["by_dimension"]["designs"] == {"in": 1, "out": 3, "unknown": 0}


def test_selecting_nothing_at_all_is_still_refused():
    # Outside a request (a job, this test), the French one (api/messages.py); a request
    # that names no language reads the English one.
    with pytest.raises(ValueError, match="aucune dimension") as refused:
        plan_subset([1, 2])
    assert refused.value.en.startswith("no dimension of selection")


def test_the_reason_names_the_designs_in_words():
    """It lands in `screening_reason` and has to read in a Methods section, so it names
    what was kept rather than an internal code."""
    reason = describe_selection(None, None, None, "all", "keep", threshold=0.45,
                                designs=["Essai contrôlé randomisé"])
    assert "devis Essai contrôlé randomisé" in reason
    assert "seuil 0.45" in reason

    both = describe_selection(None, None, None, "all", "keep",
                              designs=["Essai contrôlé randomisé"], levels=["Élevée"])
    assert "devis" in both and "niveaux de preuve Élevée" in both and " et " in both


# ── 6. Par pays : le lieu de l'ÉTUDE, lu comme l'onglet Géographie ──────────
# Le panneau « D'où vient la preuve » compte les pays depuis le lieu que l'extraction a
# relevé dans le papier. Un relecteur qui le lit veut ensuite pouvoir dire « garde l'Italie
# et la France », et que tout ce qui suit (extraction, estimations groupées, brief,
# assistant) parle de ce sous-corpus. C'est un découpage comme les autres, donc il passe
# par le même mécanisme, avec la même règle sur les articles qu'il ne sait pas juger.

def _place(conn, doc_id: int, location: str) -> None:
    with conn.cursor() as cur:
        cur.execute("UPDATE literature_document SET extraction_json = %s::jsonb WHERE id = %s",
                    (json.dumps({"v": 1, "source": "abstract", "truncated": False,
                                 "ref": {"location": location}, "coverage": {},
                                 "observations": []}), doc_id))


@pytest.fixture()
def placed(seeded):
    """9601 Italy, 9602 France, 9603 China, 9604 extracted with no place, 9605 never
    extracted. 9606 is the reviewer's own exclusion and is out of every count."""
    _place(seeded, 9601, "Lombardy, Italy")
    _place(seeded, 9602, "Paris, France")
    _place(seeded, 9603, "Guangdong, China")
    _place(seeded, 9604, "")
    return seeded


def test_narrowing_by_country_keeps_the_studies_done_there(placed):
    body = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"countries": ["IT"]}).json()
    assert body["exclude_sample"] == [9602, 9603], body
    # Neither 9604 (extracted, no place) nor 9605 (never extracted) can be judged.
    assert body["undecided_sample"] == [9604, 9605]
    assert (body["keep"], body["exclude"], body["undecided"]) == (3, 2, 2)
    assert body["by_dimension"]["countries"] == {"in": 1, "out": 2, "unknown": 2}
    assert body["meta"]["countries"]["n_placed"] == 3
    assert {c["value"] for c in body["meta"]["countries"]["countries"]} == {"IT", "FR", "CN"}


def test_europe_is_every_nuts_country_and_the_articles_with_no_single_country(placed):
    # An article whose place says "Europe" is European without being placeable on a map.
    _place(placed, 9604, "Europe")
    body = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"countries": ["EUROPE"]}).json()
    assert body["exclude_sample"] == [9603], body          # China, and only China
    assert body["undecided_sample"] == [9605]              # never extracted
    assert (body["keep"], body["exclude"]) == (4, 1)
    # Asking for Italy alone JUDGES that article and leaves it out: it is not unknown.
    only_it = _client().post(f"/user-scenarios/{SID}/subset/preview",
                             json={"countries": ["IT"]}).json()
    assert 9604 in only_it["exclude_sample"] and 9604 not in only_it["undecided_sample"]


def test_several_countries_narrow_together(placed):
    body = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"countries": ["IT", "FR"]}).json()
    assert body["exclude_sample"] == [9603]
    assert body["by_dimension"]["countries"] == {"in": 2, "out": 1, "unknown": 2}


def test_a_country_absent_from_the_corpus_is_a_404_not_an_empty_selection(placed):
    r = _client().post(f"/user-scenarios/{SID}/subset/preview", json={"countries": ["JP"]})
    assert r.status_code == 404 and "JP" in r.json()["detail"]


def test_applying_a_country_narrowing_writes_the_country_in_the_reason(placed):
    out = _client().post(f"/user-scenarios/{SID}/subset/apply",
                         json={"countries": ["IT"]}, headers=HDR).json()
    assert out["status"] == "applied" and out["applied"] == 2
    assert "pays Italy" in out["reason"], out["reason"]
    with placed.cursor() as cur:
        cur.execute("SELECT document_id FROM article_scenarios WHERE scenario_id = %s "
                    "AND screening_status = 'excluded' AND screening_reason LIKE %s "
                    "ORDER BY document_id", (SID, SUBSET_REASON_PREFIX + "%"))
        assert [r[0] for r in cur.fetchall()] == [9602, 9603]


def test_a_country_and_a_cluster_narrow_together(placed):
    """The point of the whole module: the criteria compose. Cluster 0 is 9601 and 9602;
    keeping Italy as well leaves 9601 alone, plus whatever nothing could judge."""
    body = _client().post(f"/user-scenarios/{SID}/subset/preview",
                          json={"clusters": [0], "countries": ["IT"]}).json()
    assert body["exclude_sample"] == [9602, 9603, 9604], body
    assert body["undecided_sample"] == [9605]              # neither dimension judges it
    assert (body["keep"], body["exclude"]) == (2, 3)


def test_the_geography_panel_offers_the_narrowing_in_both_languages():
    """The countries are read in the Geography panel, so that is where they are ticked.
    Pinned here because the dimension is useless if nothing sends it: the panel must post
    `countries`, and both locales must carry the same strings with the same placeholders."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    panel = (root / "frontend" / "src" / "components" / "GeographyPanel.tsx").read_text(encoding="utf-8")
    sel = '{ countries: picked, unassigned: strict ? "exclude" : "keep" }'
    assert f"previewScenarioSubset(scenarioId, {sel})" in panel
    assert f"applyScenarioSubset(scenarioId, {sel})" in panel
    # The strict option is off until ticked: a paper no place can judge is kept by default.
    assert "React.useState(false);" in panel.split("const [strict, setStrict] =")[1][:30]
    assert 'setPicked(["EUROPE"])' in panel, "the one selection nobody assembles by hand"

    keys = ("narrowEurope", "narrowPick", "narrowPicked", "narrowPlan", "narrowUnjudged",
            "narrowApply", "narrowClear", "narrowNeedsKey", "narrowHint", "narrowApplied",
            "narrowStrict", "narrowStrictCount")
    import re
    seen = {}
    for loc in ("fr", "en"):
        txt = (root / "frontend" / "src" / "i18n" / "locales" / f"{loc}.ts").read_text(encoding="utf-8")
        for k in keys:
            line = next((l for l in txt.splitlines() if l.strip().startswith(f"{k}:")), None)
            assert line, f"{loc}: {k} manquant"
            seen.setdefault(k, {})[loc] = set(re.findall(r"\{(\w+)\}", line))
    for k in keys:
        assert seen[k]["fr"] == seen[k]["en"], f"{k}: placeholders différents entre fr et en"


def test_an_inclusion_made_while_the_plan_was_computed_is_not_covered(seeded, monkeypatch):
    """The plan is computed outside the write transaction: an article a reviewer includes in
    between keeps its inclusion, the rule the plan applies, checked again on the locked rows."""
    import api.subsets as S
    real = S._build_plan

    def plan_then_a_reviewer_includes(scenario_id, payload):
        plan = real(scenario_id, payload)
        with seeded.cursor() as cur:
            cur.execute("UPDATE article_scenarios SET screening_status = 'included',"
                        " screening_reason = 'included by hand meanwhile'"
                        " WHERE scenario_id = %s AND document_id = 9603", (SID,))
        return plan

    monkeypatch.setattr(S, "_build_plan", plan_then_a_reviewer_includes)
    out = _client().post(f"/user-scenarios/{SID}/subset/apply", json={"clusters": [0]}, headers=HDR).json()
    assert 9603 in out["exclude_sample"], "the plan was computed before the inclusion"
    assert out["included_since"] == 1 and out["applied"] == 1
    with seeded.cursor() as cur:
        cur.execute("SELECT screening_status, screening_reason, prior_screening_status FROM article_scenarios"
                    " WHERE scenario_id = %s AND document_id = 9603", (SID,))
        assert cur.fetchone() == ("included", "included by hand meanwhile", None)
