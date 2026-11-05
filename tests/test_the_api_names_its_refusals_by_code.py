"""What the API says for the interface to show arrives as a code, the French sentence beside it.

Audit of 28 October 2026, A3-31 and A6-26 (WP-25). The kappa bands ("Substantiel (0.61-0.80)"),
the description of each double-blind stratum, the cross-encoder's "switched off" message and the
refusals of the predictive routes ("Aucun modèle entraîné disponible...") reached the English
interface in French. Each now carries a code (`interpretation_code`, `covers_code`, `code`)
that `frontend/src/i18n/locales/{fr,en}.ts` translate, and keeps its French sentence for one
release, so that a tab left open on the previous interface still reads something.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import main
from api import double_blind

ROOT = Path(__file__).resolve().parents[1]
LOCALES = ROOT / "frontend" / "src" / "i18n" / "locales"


def _locale_keys(block: str) -> set[str]:
    """The keys of `block: { ... }` in both locale files (they must agree)."""
    found = []
    for name in ("fr.ts", "en.ts"):
        text = (LOCALES / name).read_text(encoding="utf-8")
        m = re.search(rf"\n(\s+){block}: \{{\n(.*?)\n\1\}},", text, re.S)
        assert m, f"{name} has no `{block}` block"
        found.append(set(re.findall(r"^\s+([a-z_]+):", m.group(2), re.M)))
    assert found[0] == found[1], f"`{block}` differs between fr.ts and en.ts"
    return found[0]


def _pair(a: str, b: str) -> dict[str, str]:
    return {"reviewer_1_status": a, "reviewer_2_status": b}


@pytest.mark.parametrize(("rows", "band"), [
    ([_pair("included", "included")] * 5 + [_pair("excluded", "excluded")] * 5, "almost_perfect"),
    ([_pair("included", "excluded")] * 5 + [_pair("excluded", "included")] * 5, "slight"),
    ([], "none"),
])
def test_a_kappa_band_is_a_code_with_its_old_sentence(rows, band):
    out = double_blind._kappa_stats(rows)
    assert out["interpretation_code"] == band
    assert out["interpretation"], "the French sentence stays one release, for an old tab"


def test_every_band_and_stratum_is_translated():
    bands = {code for _floor, code, _text in double_blind.KAPPA_BANDS} | {"slight", "none"}
    assert bands <= _locale_keys("kappaBands")
    assert {"relevant", "suggested", "audit_sample"} <= set(double_blind._STRATUM_COVERS)


def test_the_kappa_route_names_each_stratum(client, review_scenario_id):
    body = client.get(f"/user-scenarios/{review_scenario_id}/double-blind/kappa").json()
    assert body["interpretation_code"] == "none"
    for name, stratum in body["strata"].items():
        assert stratum["covers_code"] == name and stratum["covers"]


@pytest.fixture()
def review_scenario_id(db_conn):
    sid = "usr-wp25codes"
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'codes', 'q', 'boolean', '{}'::jsonb)", (sid,))
    return sid


def _codes_in_api() -> set[str]:
    codes = set()
    for f in (ROOT / "api").glob("*.py"):
        codes |= set(re.findall(r"""\bcoded\(\s*["']([a-z_]+)["']""", f.read_text(encoding="utf-8")))
    return codes


def test_every_code_the_api_sends_is_in_the_locales():
    codes = _codes_in_api()
    # A floor that says the scan works: 19 since WP-28 deleted the prediction and connector
    # routes, and their codes with them.
    assert len(codes) >= 15, "the predictive refusals are coded"
    missing = codes - _locale_keys("api")
    assert not missing, f"codes the interface cannot translate: {sorted(missing)}"


def test_coded_keeps_the_old_sentence_and_drops_empty_params():
    assert main.coded("no_dataset", "Aucun dataset branché.") == {
        "code": "no_dataset", "message": "Aucun dataset branché."}
    assert main.coded("seir_calibration_failed", "x", error=None) == {
        "code": "seir_calibration_failed", "message": "x"}
    assert main.coded("unknown_connector", "x", connector="who")["params"] == {"connector": "who"}


def test_a_switched_off_cross_encoder_says_so_by_code(monkeypatch):
    from conftest import patch_app
    patch_app(monkeypatch, "CROSS_ENCODER_ENABLED", False)
    failure: dict = {}
    assert main._cohere_rerank("q", ["doc"], failure=failure) is None
    assert failure["code"] == "cross_encoder_disabled" and failure["message"]
    assert "cross_encoder_disabled" in _locale_keys("api")
