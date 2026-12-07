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

import main
from api import relevance as R
from api import scenario_store as S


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


# ── Audit du 28 octobre 2026, WP-05 : un rescore finit proprement, éteint ───────────
# Le balayage désactivé rend `stopped = "disabled"`, et tout ce qui lisait `stopped` comme
# un refus finissait en rouge : chaque « Recalculer les scores » se terminait par « scoring
# arrêté : 0 sur 0, raison : disabled » (A3-01) ; `?missing_only=true` sautait la phase
# cosinus et ne lançait que le cross-encoder, donc ne faisait rien (A3-02) ; la recherche
# lisait « done » pour un reclassement qui n'avait rien écrit (A3-17) ; la ligne « scores »
# du panneau de complétude, étiquetée FREE, pointait sur le rescore complet (A3-04).

def test_a_rescore_with_the_cross_encoder_off_ends_done_not_error():
    entry = R._rerank_final_entry(5, R._run_cross_encoder_rerank("usr-whatever", "a question"),
                                  {"partial": False})
    assert entry["status"] == "done", entry
    assert "error" not in entry and entry["rerank_stopped"] is None
    assert entry["rerank_disabled"] is True and entry["reranked"] == 0
    # Un vrai refus finit toujours en erreur.
    refused = R._rerank_final_entry(5, {"scored": 1, "candidates": 9, "stopped": "Cohere 429"})
    assert refused["status"] == "error" and refused["error"] == "Cohere 429"
    assert refused["rerank_disabled"] is False


class _SyncThread:
    """`threading.Thread` qui exécute sa cible à `start()` : le fil du job, dans le test."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


@pytest.fixture()
def rescoring(monkeypatch):
    """Un rescore branché sur des enregistreurs : ce que chaque branche de `trigger_rerank`
    exécute, sans base ni fournisseur."""
    import threading
    calls: list = []
    monkeypatch.setattr(R, "_RERANK_JOBS", {})
    monkeypatch.setattr(R, "_get_user_scenario_or_404", lambda sid: {"id": sid, "query": "a question"})
    monkeypatch.setattr(R, "_backfill_title_abstract_chunks", lambda sid=None: 0)
    monkeypatch.setattr(R, "forget_score_passes", lambda sid: calls.append("forget"))
    monkeypatch.setattr(R, "note_full_score_pass",
                        lambda sid, q, kind, scored_sha=None: calls.append(("note", kind)))
    monkeypatch.setattr(R, "_run_semantic_rerank_inline",
                        lambda sid, q, report=None, missing_only=False, progress=None:
                        calls.append(("cosine", missing_only)) or 3)
    monkeypatch.setattr(R, "_run_cross_encoder_rerank",
                        lambda *a, **k: calls.append("cross-encoder") or {"scored": 0, "candidates": 0})
    monkeypatch.setattr(R, "_maps_follow_rerank", lambda sid, ce: None)
    monkeypatch.setattr(threading, "Thread", _SyncThread)
    return calls


def test_missing_only_fills_the_missing_cosine_scores_and_forgets_nothing(rescoring):
    out = R.trigger_rerank("usr-missing-only", missing_only=True)
    assert out["status"] == "started"
    assert ("cosine", True) in rescoring
    assert "forget" not in rescoring and ("note", "semantic") not in rescoring
    job = R._RERANK_JOBS["usr-missing-only"]
    assert job["status"] == "done" and job["updated"] == 3 and "error" not in job
    assert job["rerank_disabled"] is True


def test_a_full_rescore_still_forgets_and_renotes_its_passes(rescoring):
    R.trigger_rerank("usr-full-rescore", missing_only=False)
    assert ("cosine", False) in rescoring and "forget" in rescoring and ("note", "semantic") in rescoring
    assert rescoring.index("forget") < rescoring.index(("cosine", False)) < rescoring.index(("note", "semantic"))


def test_the_cross_encoder_is_not_even_called_while_it_is_off(rescoring):
    R.trigger_rerank("usr-no-call", missing_only=False)
    assert "cross-encoder" not in rescoring, "l'interrupteur est éteint : rien à balayer, rien à appeler"


def test_the_rebuild_skips_the_cross_encoder_the_same_way():
    import inspect
    src = inspect.getsource(R.rebuild_corpus)
    assert "if not CROSS_ENCODER_ENABLED:" in src
    assert src.index("if not CROSS_ENCODER_ENABLED:") < src.index("_run_cross_encoder_rerank(")


def test_the_scores_row_rebuild_fills_the_gaps_rather_than_rescoring_everything():
    row = next(o for o in main.OUTPUTS if o["key"] == "scores")
    assert row["rebuild"].endswith("?missing_only=true"), row["rebuild"]


def test_a_search_says_its_rerank_was_skipped_when_the_switch_is_off(monkeypatch):
    """La page de recherche lisait `rerank_status == "done"` pour un reclassement qui
    n'avait rien écrit, et l'annonçait « en cours » sur la seule présence de la clé."""
    import inspect

    from api import pipeline as P
    monkeypatch.setenv("COHERE_API_KEY", "co-test")
    assert P._cross_encoder_available() is False          # éteint, clé ou pas
    assert P._rerank_status_after({"skipped_disabled": 1, "stopped": "disabled"}) == "skipped"
    assert P._rerank_status_after({"skipped_no_key": 1}) == "skipped"
    assert P._rerank_status_after(None) == "done"
    assert P._rerank_status_after({"scored": 12, "candidates": 12}) == "done"
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    assert P._cross_encoder_available() is True
    monkeypatch.delenv("COHERE_API_KEY")
    assert P._cross_encoder_available() is False
    src = inspect.getsource(P._run_user_scenario_populate)
    assert "_cohere_enabled = _cross_encoder_available()" in src
    # Le reclassement d'après-recherche vit dans `_post_search_background`.
    bg = inspect.getsource(P._post_search_background)
    assert '_job["rerank_status"] = _rerank_status_after(_ce)' in bg
    assert '_job["rerank_status"] = "done"' not in src and '_job["rerank_status"] = "done"' not in bg


def test_the_question_change_warning_names_the_cross_encoder_only_when_it_is_on():
    import inspect

    from api import search as SE
    src = inspect.getsource(SE.put_scoring_question)
    assert "cross_encoder_enabled()" in src
    assert '", cross-encoder payant compris" if cross_encoder_enabled() else ""' in src
    # The same warning in English (api/messages.py, `say`), with the same condition.
    assert '", the paid cross-encoder included" if cross_encoder_enabled() else ""' in src
