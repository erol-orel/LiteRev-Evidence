"""Un second seuil, sur le score de rerank, parce que le premier ne sépare pas.

Mesuré sur le scénario HPAI (602 articles pertinents) : les articles hors sujet ont une
similarité MÉDIANE PLUS HAUTE que les articles du sujet, 0.398 contre 0.361. Monter le
curseur de similarité y jetait donc d'abord ce qu'on voulait garder. Le rerank sépare les
deux populations, 0.588 contre 0.070.

Ce que ces tests épinglent :

- la porte ne change RIEN par défaut (seuil 0, ou colonne jamais renseignée) ;
- un article sans score de rerank RESTE, là où un article sans similarité SORT. L'asymétrie
  est le coeur de la fonctionnalité : le rerank arrive par lots, et compter l'absence pour
  zéro aurait fait disparaître sans un mot les articles pas encore jugés ;
- un seuil hors de [0, 1] est refusé plutôt qu'appliqué ;
- la courbe du rerank compte les non scorés parmi ceux qui passent d'office.

Tout ce fichier décrit ce second seuil QUAND il s'applique, donc cross-encoder allumé : il
est éteint par défaut depuis la mesure (`test_the_cross_encoder_is_off_and_spends_nothing`,
qui épingle l'autre moitié, à savoir que la porte cesse alors de le lire). Les deux
fichiers disent ensemble le comportement entier, chacun dans son état.
"""
import pytest

pytest.importorskip("fastapi")

import main
from api import relevance as _R
from api.scenario_store import (
    DEFAULT_RERANK_THRESHOLD,
    relevant_gate_sql,
    scenario_rerank_threshold_sql,
)

SID = "rerank-gate"


@pytest.fixture(autouse=True)
def _cross_encoder_on(monkeypatch):
    """Le second seuil ne s'applique que si un score de rerank peut être calculé."""
    monkeypatch.setattr(_R, "CROSS_ENCODER_ENABLED", True)


# ─── La chaîne SQL, sans base ────────────────────────────────────────────────

def test_the_gate_mentions_both_scores():
    sql = relevant_gate_sql()
    assert "similarity_score" in sql and "rerank_score" in sql


def test_an_unscored_rerank_is_let_through_by_the_predicate_itself():
    """Lisible dans la chaîne : la seule façon de ne pas dépendre du lot en cours."""
    assert "ars.rerank_score IS NULL OR" in relevant_gate_sql()


def test_the_rerank_threshold_is_read_in_the_query_not_bound():
    """Quinze appelants partagent cette porte ; aucun n'a de `:rthr` à lier."""
    sql = relevant_gate_sql()
    assert ":rthr" not in sql
    assert "scenario_settings" in sql


def test_the_subquery_is_keyed_on_the_link_row_scenario():
    assert "ars.scenario_id" in scenario_rerank_threshold_sql("ars.scenario_id")


def test_the_default_is_zero_so_the_gate_is_unchanged():
    assert DEFAULT_RERANK_THRESHOLD == 0.0


def test_a_hand_included_article_still_bypasses_both_thresholds():
    sql = relevant_gate_sql()
    head, _, tail = sql.partition("= 'included' OR")
    assert tail, "la branche 'inclus à la main' a disparu de la porte"


# ─── La porte, contre une vraie base ─────────────────────────────────────────

@pytest.fixture()
def seeded(db_conn, engine):
    with db_conn.cursor() as cur:
        # The stored flag `has_fulltext_chunk` and its triggers, on this new table (Cost PR C).
        main._ensure_fulltext_chunk_flag(full=True)
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute(
            "INSERT INTO user_scenarios (id, name, query, mode, filters) "
            "VALUES (%s, 'Rerank', 'hpai', 'boolean', '{}')", (SID,))
        cur.execute(
            "INSERT INTO literature_document (id, title, abstract, source, project_context) VALUES "
            "(1, 'On topic, reranked high', 'abstract one, long enough to count', 'pubmed', 'literev'),"
            "(2, 'Off topic, similar but reranked low', 'abstract two, long enough to count', 'pubmed', 'literev'),"
            "(3, 'Never reranked yet', 'abstract three, long enough to count', 'pubmed', 'literev'),"
            "(4, 'Below the similarity threshold', 'abstract four, long enough to count', 'pubmed', 'literev'),"
            "(5, 'Reranked low but included by hand', 'abstract five, long enough to count', 'pubmed', 'literev')")
        # 2 a une similarité PLUS HAUTE que 1 : c'est la situation réelle du corpus HPAI.
        cur.execute(
            "INSERT INTO article_scenarios (scenario_id, document_id, similarity_score,"
            " rerank_score, screening_status) VALUES "
            "(%s, 1, 0.36, 0.59, NULL),"
            "(%s, 2, 0.40, 0.07, NULL),"
            "(%s, 3, 0.38, NULL, NULL),"
            "(%s, 4, 0.10, 0.90, NULL),"
            "(%s, 5, 0.40, 0.02, 'included')", (SID, SID, SID, SID, SID))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))


def _relevant(thr: float = 0.3) -> set[int]:
    from sqlalchemy import text
    sql = (f"SELECT d.id FROM literature_document d"
           f" JOIN article_scenarios ars ON ars.document_id = d.id"
           f" WHERE ars.scenario_id = :sid AND {relevant_gate_sql()}")
    with main.engine.connect() as conn:
        return {r[0] for r in conn.execute(text(sql), {"sid": SID, "thr": thr})}


def _set_rerank_threshold(value) -> None:
    from sqlalchemy import text
    with main.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO scenario_settings (scenario_id, rerank_threshold)"
            " VALUES (:sid, :v) ON CONFLICT (scenario_id)"
            " DO UPDATE SET rerank_threshold = :v"), {"sid": SID, "v": value})


def test_with_no_setting_at_all_the_gate_is_exactly_the_old_one(seeded):
    """Aucune ligne de réglages : la colonne ne peut pas filtrer."""
    assert _relevant() == {1, 2, 3, 5}          # 4 est sous le seuil de similarité


def test_a_zero_threshold_changes_nothing(seeded):
    _set_rerank_threshold(0)
    assert _relevant() == {1, 2, 3, 5}


def test_a_null_threshold_changes_nothing(seeded):
    """La colonne existe mais n'a jamais été réglée : NULL vaut 0, pas « tout exclure »."""
    _set_rerank_threshold(None)
    assert _relevant() == {1, 2, 3, 5}


def test_the_rerank_cut_drops_the_off_topic_article_the_similarity_cut_could_not(seeded):
    """Le coeur de la fonctionnalité.

    L'article 2 a une similarité PLUS HAUTE que l'article 1. Aucun seuil de similarité ne
    peut retirer 2 en gardant 1. Le rerank le fait."""
    _set_rerank_threshold(0.26)
    kept = _relevant()
    assert 1 in kept, "l'article du sujet a été jeté"
    assert 2 not in kept, "l'article hors sujet a survécu"


def test_no_similarity_threshold_can_do_the_same(seeded):
    """La démonstration par l'absurde, pour que personne ne retire ce code en croyant
    qu'un curseur suffisait."""
    for thr in (0.30, 0.35, 0.37, 0.39, 0.401):
        kept = _relevant(thr)
        assert not (1 in kept and 2 not in kept), (
            f"à {thr}, la similarité aurait séparé les deux : le test ne prouve plus rien")


def test_an_article_not_yet_reranked_survives_any_cut(seeded):
    """45 des 602 pertinents du corpus HPAI étaient dans ce cas."""
    for thr in (0.1, 0.5, 0.95, 1.0):
        _set_rerank_threshold(thr)
        assert 3 in _relevant(), f"l'article non reranké a disparu au seuil {thr}"


def test_a_hand_included_article_survives_the_rerank_cut(seeded):
    """Le rerank ne peut pas défaire la décision d'un relecteur."""
    _set_rerank_threshold(0.95)
    assert 5 in _relevant()


def test_the_rerank_cut_does_not_rescue_an_article_below_the_similarity_cut(seeded):
    """Les deux seuils se cumulent, ils ne se remplacent pas : l'article 4 a le meilleur
    rerank du lot et reste dehors, parce que sa similarité est sous le seuil."""
    _set_rerank_threshold(0.5)
    assert 4 not in _relevant()


def test_the_two_counters_agree_with_the_gate(seeded):
    """Le compteur du corpus passe par la même porte : il doit bouger avec elle."""
    from sqlalchemy import text
    _set_rerank_threshold(0.26)
    with main.engine.connect() as conn:
        row = conn.execute(text(main.scenario_counts_sql()),
                           {"sid": SID, "thr": 0.3}).mappings().first()
    assert int(row["relevant"]) == len(_relevant())


# ─── Le réglage, par l'API ───────────────────────────────────────────────────

def test_a_threshold_outside_zero_one_is_refused(seeded):
    from fastapi import HTTPException
    for bad in (45, -0.1, 1.5):
        with pytest.raises(HTTPException) as e:
            main.update_scenario_settings(SID, {"rerank_threshold": bad}, None)
        assert e.value.status_code == 422
    with pytest.raises(HTTPException):
        main.update_scenario_settings(SID, {"rerank_threshold": "beaucoup"}, None)


def test_the_setting_round_trips(seeded):
    out = main.update_scenario_settings(SID, {"rerank_threshold": 0.26}, None)
    assert out["rerank_threshold"] == pytest.approx(0.26)
    assert main.get_scenario_settings(SID)["rerank_threshold"] == pytest.approx(0.26)


def test_an_unset_scenario_reads_as_zero_not_as_null(seeded):
    """L'interface affiche ce nombre sur un curseur : None l'aurait laissé vide."""
    assert main.get_scenario_settings(SID)["rerank_threshold"] == DEFAULT_RERANK_THRESHOLD


def test_moving_the_rerank_threshold_invalidates_the_derived_caches(seeded):
    """Le clustering et les actions recommandées sont des fonctions du corpus, et le
    rerank découpe le corpus autant que la similarité."""
    from sqlalchemy import text
    with main.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO scenario_settings (scenario_id, clustering_json)"
            " VALUES (:sid, '{\"stale\": true}'::jsonb) ON CONFLICT (scenario_id)"
            " DO UPDATE SET clustering_json = '{\"stale\": true}'::jsonb"), {"sid": SID})
    main.update_scenario_settings(SID, {"rerank_threshold": 0.4}, None)
    with main.engine.connect() as conn:
        left, moved = conn.execute(text(
            "SELECT clustering_json, corpus_moved_at FROM scenario_settings "
            "WHERE scenario_id = :sid"), {"sid": SID}).first()
    # Il n'est plus détruit (ses résumés coûtent un appel par groupe), mais il ne peut
    # plus passer pour celui du corpus actuel : le mouvement est daté, et tout ce qui le
    # sert compare les deux dates.
    assert left is not None, "un clustering payé a été détruit par un curseur"
    assert moved is not None, "le clustering d'avant la coupe passerait pour l'actuel"


# ─── La courbe ───────────────────────────────────────────────────────────────

def test_the_curve_refuses_a_score_it_does_not_know(seeded):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        main.get_threshold_curve(SID, None, "vibes")
    assert e.value.status_code == 422


def test_the_similarity_curve_is_unchanged(seeded):
    out = main.get_threshold_curve(SID, None, "similarity")
    assert out["score"] == "similarity"
    assert out["unscored_are_kept"] is False
    assert out["always_kept"] == out["included"]


def _set_similarity_threshold(conn, thr: float) -> None:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold)"
                    " VALUES (%s, %s) ON CONFLICT (scenario_id) DO UPDATE"
                    " SET similarity_threshold = %s", (SID, thr, thr))
        conn.commit()


def test_the_rerank_curve_counts_the_unreranked_among_those_kept_for_free(seeded):
    """Un article non reranké passe quel que soit le seuil, donc il appartient au compte
    de ce qui passe d'office, pas à l'axe des seuils."""
    _set_similarity_threshold(seeded, 0.30)        # sinon rien ne passe la similarité
    out = main.get_threshold_curve(SID, None, "rerank")
    assert out["score"] == "rerank"
    assert out["unscored_are_kept"] is True
    assert out["unscored"] == 1                        # l'article 3
    assert out["always_kept"] == out["included"] + 1   # l'inclus à la main, plus lui
    assert all(p["kept"] >= out["always_kept"] for p in out["curve"])


def test_the_rerank_curve_only_sees_what_the_similarity_gate_already_kept(seeded):
    """LE défaut du panneau : son lot candidat ignorait l'autre moitié de la porte.

    Sur le scénario HPAI il annonçait « 640 articles gardés » et « 640 candidats » là où
    toutes les autres surfaces lisent 201, et proposait « mettre 0,7144 pour en garder
    25 ». Sur un scénario de 6 564 articles, il affirmait qu'aucun seuil de rerank ne
    pourrait jamais en laisser moins de 6 323.

    Ici, l'article 4 (similarité 0,10) a le MEILLEUR score de rerank du lot (0,90) : s'il
    entre dans la courbe, elle promet de le garder alors que la porte l'écarte."""
    _set_similarity_threshold(seeded, 0.30)
    out = main.get_threshold_curve(SID, None, "rerank")
    # Candidats = 1 et 2 : scorés au rerank, au-dessus du seuil de similarité, non inclus.
    assert out["candidates"] == 2, (
        "le lot candidat contient des articles que le seuil de similarité écarte déjà")
    assert out["corpus"] == len(_relevant(0.30)), (
        "le corpus annoncé par la courbe n'est pas le sous-ensemble pertinent")
    # Aucun point ne peut promettre de garder l'article 4.
    assert all(p["kept"] <= out["corpus"] for p in out["curve"])
    # Et en remontant le seuil de similarité, le lot du rerank se réduit avec lui.
    _set_similarity_threshold(seeded, 0.39)
    tighter = main.get_threshold_curve(SID, None, "rerank")
    assert tighter["candidates"] == 1               # il ne reste que l'article 2 (0,40)
    assert tighter["unscored"] == 0                 # l'article 3 (0,38) est sorti


def test_the_similarity_curve_only_sees_what_the_rerank_gate_already_kept(seeded):
    """Symétrique : poser un seuil de rerank doit réduire le lot de la courbe de
    similarité, sinon elle propose des coupes sur des articles déjà écartés."""
    _set_similarity_threshold(seeded, 0.30)
    before = main.get_threshold_curve(SID, None, "similarity")["candidates"]
    main.update_scenario_settings(SID, {"rerank_threshold": 0.5})
    after = main.get_threshold_curve(SID, None, "similarity")["candidates"]
    assert after < before, (
        "un seuil de rerank de 0,5 écarte les articles 2 et 4 : la courbe de similarité "
        "les comptait encore")


# ─── Le second seuil, dit dans le PRISMA ─────────────────────────────────────

def test_the_prisma_payload_reports_the_rerank_threshold_and_what_it_removed(seeded):
    """Confirmé par la relecture adversariale : un seuil de rerank posé façonnait
    l'ensemble de preuves sans apparaître nulle part dans le PRISMA. L'étape 2 annonçait
    quatre articles au-dessus du seuil de similarité, l'étape 4 en comptait trois, et la
    sélection automatique (`above - man_vetoed`, aveugle au rerank) en annonçait quatre,
    plus que le total qu'elle détaille."""
    _set_rerank_threshold(0.26)
    out = main.get_user_scenario_prisma(SID, threshold=0.3)
    sem, ev = out["semantic_screening"], out["evidence"]
    assert sem["rerank_threshold"] == pytest.approx(0.26)
    # L'article 2 : similarité 0.40 au-dessus de 0.3, non jugé, rerank 0.07 sous 0.26.
    # Le 5 (inclus à la main) et le 3 (pas encore reranké) ne sont pas retirés.
    assert sem["below_rerank_threshold"] == 1, sem
    assert ev["total"] == len(_relevant(0.3)) == 3
    assert ev["ai_auto_selected"] + ev["manually_rescued"] == ev["total"], ev


def test_without_a_rerank_threshold_the_prisma_says_zero_and_removes_nothing(seeded):
    out = main.get_user_scenario_prisma(SID, threshold=0.3)
    assert out["semantic_screening"]["rerank_threshold"] == 0.0
    assert out["semantic_screening"]["below_rerank_threshold"] == 0
    ev = out["evidence"]
    assert ev["ai_auto_selected"] + ev["manually_rescued"] == ev["total"] == 4
