"""The built-in (GESICA) catalogue is stored in French; under the English toggle
its titles, descriptions and recommended actions are rendered from gesica_i18n."""
import pytest

pytest.importorskip("fastapi")

import main
from gesica_i18n import GESICA_EN, localize_gesica


#: A catalogue row as the database stores it (French), for the rendering tests. The
#: hand-written French copy of the whole catalogue that the tests read is gone (audit A7-23):
#: the catalogue is the database's.
STROKE_FR = {
    "id": "stroke-detection", "name": "x", "label_short": "AVC",
    "title": "Détection Préhospitalière de l'AVC",
    "description": "Systèmes d'aide à la décision clinique pour l'identification précoce des AVC.",
    "cluster": "Patient-centered prehospital critical care",
    "recommended_actions": ["Intégrer des échelles cliniques d'AVC automatisées",
                            "Orienter directement vers l'Unité Neurovasculaire",
                            "Déclencher une pré-alerte automatique",
                            "Optimiser le délai porte-aiguille"],
}


def test_every_catalogue_entry_has_an_english_rendering():
    assert len(GESICA_EN) == 29 and "stroke-detection" in GESICA_EN
    for sid, en in GESICA_EN.items():
        assert en["title"] and en["description"], sid
        assert isinstance(en["recommended_actions"], list) and en["recommended_actions"], sid
        assert all(isinstance(a, str) and a for a in en["recommended_actions"]), sid
    assert not hasattr(main, "GESICA_SCENARIO_METADATA")


def test_localize_renders_english_and_leaves_french_untouched():
    meta = dict(STROKE_FR)
    en = localize_gesica(meta, "en")
    assert en["title"] == "Prehospital Stroke Detection" and en["name"] == en["title"]
    assert en["label_short"] == en["title"]
    assert en["recommended_actions"][0].startswith("Integrate automated")
    assert en["cluster"] == meta["cluster"]                    # untouched fields
    assert meta["title"].startswith("Détection")               # the input is not mutated
    for lang in ("fr", None, "", "de"):
        assert localize_gesica(meta, lang) is meta


def test_localize_keeps_actions_edited_on_the_server_and_unknown_scenarios():
    meta = {"id": "stroke-detection", "title": "T", "description": "D",
            "recommended_actions": ["une seule action modifiée"]}
    en = localize_gesica(meta, "en")
    assert en["title"] == "Prehospital Stroke Detection"
    assert en["recommended_actions"] == ["une seule action modifiée"]    # count differs → kept
    unknown = {"id": "usr-123", "title": "Mine"}
    assert localize_gesica(unknown, "en") is unknown
    assert localize_gesica("not a dict", "en") == "not a dict"


def test_msg_picks_the_language():
    assert main._msg("en", "Bonjour", "Hello") == "Hello"
    assert main._msg("EN-GB", "Bonjour", "Hello") == "Hello"
    for lang in ("fr", None, "", object()):
        assert main._msg(lang, "Bonjour", "Hello") == "Bonjour"
