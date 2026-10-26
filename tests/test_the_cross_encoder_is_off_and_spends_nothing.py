"""Le cross-encoder est éteint, et aucun chemin ne peut dépenser.

Cohere facture la requête et ses documents. Mesuré sur les 1 447 décisions de l'équipe de
l'ISS, avec la MÊME question pour les deux scores, son cross-encoder classe MOINS BIEN que
le cosinus du plongement, qui est gratuit :

    cosinus de la question   AUC 0,644   19 % des 73 retenus dans les 10 % de tête
    cross-encoder Cohere     AUC 0,585   11 %
    les deux fusionnés       AUC 0,622   12 %

et le même ordre se retrouve sur les trois formulations essayées. Il est donc éteint par
défaut (`COHERE_RERANK_ENABLED`), et ces tests pinent que l'extinction tient :

  1. le refus est dans `_cohere_rerank`, le seul endroit d'où part l'argent : quel que
     soit l'appelant, rien n'est envoyé ;
  2. le balayage ne lit même pas le corpus, et le DIT (`skipped_disabled`) au lieu de
     rendre un zéro qui se lirait comme « rien à faire » ;
  3. le panneau de complétude ne demande plus un passage qui ne viendra pas ;
  4. aucun SCORE stocké ne bouge, mais rien de ce score ne DÉCIDE plus : ni la porte de
     pertinence, ni l'ordre des files. Les deux lisent l'interrupteur à la lecture, donc
     rallumer leur rend exactement leur sens d'avant, et le seuil réglé reste en base.

Le point 4 est une correction du premier jet, qui laissait les deux en place « pour ne rien
déplacer ». Les laisser ne gardait rien : un seuil de rerank (0,6412 sur le scénario B de
l'ISS) retenait pour toujours les articles déjà notés en dessous, pendant qu'un article
arrivé depuis, faute de score, passait d'office, et `(rerank_score IS NOT NULL) DESC`
coupait la file en deux blocs, tous les articles scorés avant tous les autres, quelle que
soit leur pertinence. Ce que cet ordre décide n'est pas l'affichage : c'est l'onglet
Corpus, les exports, l'ordre de l'enrichissement, les articles que le brief cite, ceux que
le clustering et le graphe projettent.
"""
import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import relevance as R  # noqa: E402
from api import scenario_store as S  # noqa: E402


def test_it_is_off_unless_someone_turns_it_on():
    assert R.CROSS_ENCODER_ENABLED is False, (
        "le cross-encoder doit être éteint par défaut : il est payant et classe moins bien")


def test_nothing_is_sent_to_cohere(monkeypatch):
    """LA garantie. On met une clé et un faux transport : si quoi que ce soit partait, le
    transport le dirait."""
    monkeypatch.setenv("COHERE_API_KEY", "co-test")
    import requests

    def _explode(*a, **kw):                                  # noqa: ANN002, ANN003
        raise AssertionError("une requête est partie chez Cohere alors qu'il est éteint")

    monkeypatch.setattr(requests, "post", _explode)
    failure: dict = {}
    assert R._cohere_rerank("a question", ["a document"], failure=failure) is None
    assert "éteint" in (failure.get("message") or "")
    assert failure.get("permanent") is True


def test_the_scan_stops_before_reading_anything(monkeypatch):
    """Un balayage qui parcourt 112 182 articles pour n'en envoyer aucun coûte du temps
    et remplit le journal pour rien : il s'arrête avant, et le dit."""
    monkeypatch.setenv("COHERE_API_KEY", "co-test")

    def _no_db(*a, **kw):                                    # noqa: ANN002, ANN003
        raise AssertionError("le balayage a lu la base alors qu'il est éteint")

    monkeypatch.setattr(R.engine, "connect", _no_db)
    out = R._run_cross_encoder_rerank("usr-whatever", "a question")
    assert out["skipped_disabled"] == 1 and out["stopped"] == "disabled"
    assert out["scored"] == 0


def test_the_completeness_panel_asks_for_nothing_more(monkeypatch):
    """Le prix d'une ligne est ce qu'elle réclame. Éteinte, elle ne s'applique pas : ni
    manquante, ni partielle, et sans bouton. L'interrupteur est lu À LA LECTURE, donc le
    rallumer rend la ligne à son sens entier au lieu de la figer à l'import."""
    row = next(o for o in main.OUTPUTS if o["key"] == "rerank")
    assert row["off"] is not None and row["off"]() is True
    state = main._state_of(row, {}, {"rerank": 0, "rerank__done": 0, "n_corpus": 1_000},
                           None, frozenset(main.capabilities_for("review")))
    assert state["state"] == main.NOT_APPLICABLE
    assert state["rebuild"] is None, "une ligne qui ne s'applique pas n'offre pas de bouton"
    # Rallumé, le panneau redevient ce qu'il était : la ligne compte de nouveau.
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    assert row["off"]() is False
    back = main._state_of(row, {}, {"rerank": 0, "rerank__done": 0, "n_corpus": 1_000},
                          None, frozenset(main.capabilities_for("review")))
    assert back["state"] == main.MISSING


def test_the_gate_stops_cutting_on_a_score_nobody_will_compute(monkeypatch):
    """Un seuil de rerank sur un cross-encoder éteint coupait le corpus en DEUX règles :
    l'article déjà noté sous le seuil restait dehors pour toujours, celui arrivé depuis
    passait d'office faute de score. La porte le lit donc 0, et la sous-requête corrélée
    n'est même plus envoyée."""
    assert S.scenario_rerank_threshold_sql(":sid") == "0.0"
    assert "scenario_settings" not in S.relevant_gate_sql("d", "ars", ":thr")
    # Rallumé, la porte redevient ce qu'elle était, à la lecture : le seuil réglé est lu.
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    assert "ss.rerank_threshold" in S.scenario_rerank_threshold_sql(":sid")
    assert "scenario_settings" in S.relevant_gate_sql("d", "ars", ":thr")


def test_the_queue_stops_following_a_frozen_signal(monkeypatch):
    """`(rerank_score IS NOT NULL) DESC` rangeait tous les articles scorés avant tous les
    autres. Tant que le balayage finissait, le bloc valait le corpus ; éteint, il est figé,
    et un article arrivé depuis passe derrière, quelle que soit sa similarité."""
    order = S.relevance_order_sql("d", "ars")
    assert "rerank_score" not in order, order
    assert "ars.similarity_score DESC NULLS LAST" in order
    # L'inclusion à la main ouvre toujours la liste, et le reste de l'ordre est intact.
    assert order.index("= 'included'") < order.index("similarity_score")
    assert order.endswith("d.year DESC NULLS LAST, d.citation_count DESC NULLS LAST, d.id")
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    assert "ars.rerank_score DESC NULLS LAST" in S.relevance_order_sql("d", "ars")


def test_the_threshold_in_force_is_zero_without_asking_the_base(monkeypatch):
    """Éteint, le seuil EN VIGUEUR est 0 sans même une lecture : la question ne se pose
    plus. La valeur stockée, elle, n'est pas touchée, et les réglages la rendent à côté
    (`rerank_threshold_stored`) pour que l'écran nomme un réglage endormi au lieu d'un
    curseur qui ne coupe rien."""
    def _no_db(*a, **kw):                                    # noqa: ANN002, ANN003
        raise AssertionError("le seuil en vigueur a lu la base alors que c'est éteint")

    monkeypatch.setattr(S.engine, "connect", _no_db)
    assert S._get_scenario_rerank_threshold("usr-whatever") == 0.0
    assert S.DEFAULT_RERANK_THRESHOLD == 0.0
    assert S.cross_encoder_enabled() is False
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    assert S.cross_encoder_enabled() is True
    with pytest.raises(AssertionError, match="a lu la base"):
        S._get_scenario_rerank_threshold("usr-whatever")     # rallumé, il la lit de nouveau


def test_the_pipeline_step_says_it_is_ignored_instead_of_doing_nothing():
    """Éteinte, l'étape 5 du pipeline complet est IGNORÉE, avec sa raison. Elle passait par
    « en cours » puis « terminé, 0 noté sur 0 candidat », qui se lit comme un corpus déjà
    noté, et l'interrupteur se lit à l'exécution, pas à l'import du module."""
    import pathlib
    src = (pathlib.Path(__file__).resolve().parent.parent / "api" / "pipeline.py").read_text(
        encoding="utf-8")
    step = src[src.index("# ── Étape 5 : Cross-encoder"):src.index('update_step("cross_encoder", "running")')]
    assert "_rel_mod.CROSS_ENCODER_ENABLED" in step, (
        "l'étape ne lit pas l'interrupteur avant de s'annoncer en cours")
    assert 'update_step("cross_encoder", "skipped", reason="Cross-encoder éteint")' in step
    # Et l'appel payant reste DERRIÈRE l'annonce « en cours », donc derrière l'interrupteur.
    assert "_run_cross_encoder_rerank" not in step


def test_the_measurement_path_is_still_there():
    """On éteint sur une mesure ; il faut pouvoir la refaire. La sonde reste, et elle
    passe par le même interrupteur : la rallumer est un geste explicite, pas un oubli."""
    assert callable(R._cohere_rerank)
    assert any(getattr(r, "path", "") == "/scenarios/{scenario_id}/relevance-probe"
               for r in main.app.routes)
