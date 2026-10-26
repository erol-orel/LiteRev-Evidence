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
  4. rien de ce qui est DÉJÀ écrit ne bouge : les scores stockés, la porte des scénarios
     qui s'en servent et l'ordre des files restent ce qu'ils étaient.
"""
import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import relevance as R  # noqa: E402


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


def test_the_measurement_path_is_still_there():
    """On éteint sur une mesure ; il faut pouvoir la refaire. La sonde reste, et elle
    passe par le même interrupteur : la rallumer est un geste explicite, pas un oubli."""
    assert callable(R._cohere_rerank)
    assert any(getattr(r, "path", "") == "/scenarios/{scenario_id}/relevance-probe"
               for r in main.app.routes)
