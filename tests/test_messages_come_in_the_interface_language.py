"""Every refusal and status message the API sends exists in English and in French, and comes
in the interface's language.

The interface shows the API's `detail` as it is (frontend/src/lib/api.ts, `fail`). About
seventy refusals of `api/` were written in French only, the model tab's messages too, so the
English interface showed French sentences. The interface now sends its language on every
call, in the `X-LiteRev-Lang` header; `RequestLanguageMiddleware` (api/messages.py) keeps it
for the time of the request, and a refusal is written `say(en=..., fr=...)`: English when the
request names no language.

The scan below keeps it so. In `api/` and the root modules:

- an `HTTPException` whose `detail` is a sentence written in French alone (a literal, an
  f-string, a variable bound to one, the `message` of a dict) fails;
- `say(en, fr)`, `_msg(lang, fr, en)` and `TwoLanguageError(en, fr)` take their two
  languages in a fixed order: an English argument that reads as French is a swapped call, and
  the two sentences carry the same {placeholders};
- a refusal named by a code (`coded`) has its sentence in both locale files
  (`errors.api.<code>`), or the interface would fall back to the French `message`.

French is recognised by its accents and by words English does not have.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOCALES = ROOT / "frontend" / "src" / "i18n" / "locales"

_ACCENTS = re.compile(r"[àâçéèêëîïôûùüœÀÂÇÉÈÊÎÔÛŒ«»]")
#: French words with no English twin: one is enough.
_FRENCH_WORDS = re.compile(
    r"\b(le|la|les|des|du|une|est|sont|pas|aucun|aucune|cette|ces|dans|pour|avec|doit|ou|"
    r"inconnu|inconnue|inconnus|invalide|requis|requise|rien|trop|erreur|dossier|fichier|"
    r"il faut|veuillez|introuvable|réessayez)\b", re.IGNORECASE)


def looks_french(text: str) -> bool:
    return bool(_ACCENTS.search(text) or _FRENCH_WORDS.search(text))


def _sources() -> list[Path]:
    return sorted((ROOT / "api").glob("*.py")) + sorted(ROOT.glob("*.py"))


def _name(func: ast.AST) -> str | None:
    return getattr(func, "id", None) or getattr(func, "attr", None)


def _literal_text(node: ast.AST | None) -> str | None:
    """The written part of a string expression (a literal, an f-string, a concatenation, a
    `.replace()` or `.format()` on one), the interpolations left out; None for anything else."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else " " for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal_text(node.left), _literal_text(node.right)
        if left is None and right is None:
            return None
        return (left or " ") + (right or " ")
    if isinstance(node, ast.IfExp):
        parts = [t for t in (_literal_text(node.body), _literal_text(node.orelse)) if t is not None]
        return " ".join(parts) if parts else None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
            and node.func.attr in ("replace", "format", "strip"):
        return _literal_text(node.func.value)
    return None


def _placeholders(node: ast.AST) -> set[str]:
    """The expressions an f-string interpolates, with what each language writes in its own
    words left out: the strings inside them (`' or '.join(...)`, `or 'none'`) and a name's
    `en_` / `_fr` affix (a phrase of the sentence written in each language)."""
    out = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.FormattedValue):
            expr = re.sub(r"'[^']*'|\"[^\"]*\"", "''", ast.unparse(sub.value))
            out.add(re.sub(r"\b(en|fr)_|_(en|fr)\b", "", expr))
    return out


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}


def _bound_literals(name: str, call: ast.AST, parents: dict) -> list[ast.AST]:
    """The literals assigned to `name` in the function around `call` (`_detail = "..."`)."""
    scope = call
    while scope in parents and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
        scope = parents[scope]
    return [node.value for node in ast.walk(scope) if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == name for t in node.targets)]


def _detail(call: ast.Call) -> ast.AST | None:
    for kw in call.keywords:
        if kw.arg == "detail":
            return kw.value
    return call.args[1] if len(call.args) > 1 else None


def _french_only_details(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parents = _parents(tree)
    found = []
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and _name(call.func) == "HTTPException"):
            continue
        detail = _detail(call)
        candidates = [detail]
        if isinstance(detail, ast.Name):
            candidates = _bound_literals(detail.id, call, parents)
        elif isinstance(detail, ast.Dict):
            candidates = [v for k, v in zip(detail.keys, detail.values, strict=True)
                          if isinstance(k, ast.Constant) and k.value in ("message", "detail", "error")]
        for node in candidates:
            text = _literal_text(node)
            if text is not None and looks_french(text):
                found.append(f"{path.relative_to(ROOT)}:{call.lineno}: {text.strip()[:90]!r}")
    return found


def test_no_refusal_is_written_in_french_alone():
    found = [line for path in _sources() for line in _french_only_details(path)]
    assert not found, (
        "a refusal the interface shows is written in French only; write it "
        "say(en=..., fr=...) (api/messages.py):\n  " + "\n  ".join(found))


#: The bilingual helpers and where each takes its English and its French.
_PAIRS = {"say": (0, 1), "TwoLanguageError": (0, 1), "_msg": (2, 1)}


def _pair_calls():
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in ast.walk(tree):
            if isinstance(call, ast.Call) and _name(call.func) in _PAIRS:
                en_at, fr_at = _PAIRS[_name(call.func)]
                args = list(call.args)
                for kw in call.keywords:
                    if kw.arg in ("en", "fr"):
                        args += [None] * (max(en_at, fr_at) + 1 - len(args))
                        args[en_at if kw.arg == "en" else fr_at] = kw.value
                if len(args) > max(en_at, fr_at):
                    yield path, call, args[en_at], args[fr_at]


def test_each_bilingual_call_has_its_english_first_and_the_same_placeholders():
    swapped, unequal, count = [], [], 0
    for path, call, en, fr in _pair_calls():
        count += 1
        where = f"{path.relative_to(ROOT)}:{call.lineno}"
        text = _literal_text(en)
        if text is not None and looks_french(text):
            swapped.append(f"{where}: {text.strip()[:80]!r}")
        if _literal_text(en) is not None and _literal_text(fr) is not None \
                and _placeholders(en) != _placeholders(fr):
            unequal.append(f"{where}: {sorted(_placeholders(en))} != {sorted(_placeholders(fr))}")
    assert count > 150, f"only {count} bilingual calls found: the scan no longer reads them"
    assert not swapped, ("the English argument reads as French (say(en, fr), _msg(lang, fr, en), "
                         "TwoLanguageError(en, fr)):\n  " + "\n  ".join(swapped))
    assert not unequal, "the two languages fill different placeholders:\n  " + "\n  ".join(unequal)


def _locale_api_codes(name: str) -> set[str]:
    text = (LOCALES / f"{name}.ts").read_text(encoding="utf-8")
    start = text.index("\n  errors: {")
    block_start = text.index("\n    api: {", start)
    block_end = text.index("\n    },", block_start)
    return set(re.findall(r"^      ([a-z0-9_]+):", text[block_start:block_end], re.M))


def test_every_coded_refusal_has_its_sentence_in_both_languages():
    codes = set()
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in ast.walk(tree):
            if isinstance(call, ast.Call) and _name(call.func) == "coded" and call.args \
                    and isinstance(call.args[0], ast.Constant):
                codes.add(call.args[0].value)
    assert len(codes) > 20, codes
    for lang in ("en", "fr"):
        missing = sorted(codes - _locale_api_codes(lang))
        assert not missing, f"errors.api of {lang}.ts has no sentence for: {missing}"


@pytest.mark.parametrize("text,french", [
    ("Article non trouvé dans ce scénario", True),
    ("Clé OpenAI non configurée", True),
    ("status invalide", True),
    ("Lot inconnu : {}", True),
    ("Question non trouvée", True),
    ("Article not found in this scenario", False),
    ("format must be one of csv, xlsx", False),
    ("records: a non-empty list of preview records is expected", False),
    ("At most 50 files per upload", False),
])
def test_the_heuristic_tells_french_from_english(text, french):
    assert looks_french(text) is french


# ── The language travels with the request ─────────────────────────────────────

pytest.importorskip("fastapi")

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from api import messages as M


def _probe_app() -> FastAPI:
    """A refusal in each kind of route (async, sync in the thread pool), behind a
    BaseHTTPMiddleware like the API's limiter, and behind the language middleware."""
    app = FastAPI()

    @app.get("/async")
    async def refuse_async():
        raise HTTPException(status_code=409, detail=M.say("Already running", "Déjà en cours"))

    @app.get("/sync")
    def refuse_sync():
        raise HTTPException(status_code=404, detail=M.say("Not found", "Introuvable"))

    @app.get("/error")
    def refuse_with_error():
        raise HTTPException(status_code=422, detail=str(M.TwoLanguageError("Too short", "Trop court")))

    async def passthrough(request, call_next):
        return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=passthrough)
    app.add_middleware(M.RequestLanguageMiddleware)
    return app


@pytest.mark.parametrize("path", ["/async", "/sync", "/error"])
def test_a_refusal_comes_in_the_language_the_request_names(path):
    client = TestClient(_probe_app())
    english = client.get(path).json()["detail"]
    assert client.get(path, headers={"X-LiteRev-Lang": "en"}).json()["detail"] == english
    french = client.get(path, headers={"X-LiteRev-Lang": "fr"}).json()["detail"]
    assert french != english and looks_french(french) and not looks_french(english)
    # The route's own `lang` names it when the header does not; the header wins.
    assert client.get(f"{path}?lang=fr").json()["detail"] == french
    assert client.get(f"{path}?lang=fr", headers={"X-LiteRev-Lang": "en"}).json()["detail"] == english
    # A regional tag is its language; an unknown one is English.
    assert client.get(path, headers={"X-LiteRev-Lang": "fr-CH"}).json()["detail"] == french
    assert client.get(path, headers={"X-LiteRev-Lang": "de"}).json()["detail"] == english


def test_outside_a_request_everything_is_english_and_both_stay_readable():
    err = M.TwoLanguageError("Too short", "Trop court")
    assert str(err) == "Too short" and isinstance(err, ValueError)
    assert err.in_lang("fr") == "Trop court" and err.in_lang("en") == "Too short"
    assert M.both(err) == {"en": "Too short", "fr": "Trop court"}
    assert M.both(KeyError("x")) == {"en": "'x'", "fr": "'x'"}
    assert M.say("Hello", "Bonjour") == "Hello" and M.request_lang() == "en"
    assert M.pick({"en": "Hello", "fr": "Bonjour"}) == "Hello" and M.pick("as is") == "as is"
    token = M._request_lang.set("fr")
    try:
        assert str(err) == "Trop court" and M.pick({"en": "Hello", "fr": "Bonjour"}) == "Bonjour"
    finally:
        M._request_lang.reset(token)


def test_msg_follows_the_route_then_the_request_then_french():
    from api.core import _msg
    assert _msg("en", "Bonjour", "Hello") == "Hello"
    assert _msg(None, "Bonjour", "Hello") == "Bonjour"      # a job, as before
    token = M._request_lang.set("en")
    try:
        assert _msg(None, "Bonjour", "Hello") == "Hello"    # the header, when the route has none
        assert _msg("fr", "Bonjour", "Hello") == "Bonjour"  # the route's own `lang` wins
    finally:
        M._request_lang.reset(token)


def test_the_api_s_own_refusals_follow_the_header(monkeypatch):
    import main
    from api import core as C

    monkeypatch.setenv("ACCESS_GATE", "1")
    C.user_key_failures.clear()
    client = TestClient(main.app)
    english = client.get("/corpus/stats")
    french = client.get("/corpus/stats", headers={"X-LiteRev-Lang": "fr"})
    assert english.status_code == french.status_code == 401
    assert english.json()["detail"] == "An access key is required"
    assert french.json()["detail"] == "Une clé d'accès est requise"
    C.user_key_failures.clear()


def test_a_failed_training_is_told_in_the_language_of_the_screen_that_polls_it(monkeypatch):
    import main
    from api import model_training as MT

    sid = "usr-lang-train"
    err = M.TwoLanguageError("The target has a single class.", "La cible n'a qu'une seule classe.")
    monkeypatch.setitem(MT._MODEL_TRAIN_JOBS, sid,
                        {"status": "error", "error": str(err), "error_i18n": M.both(err)})
    client = TestClient(main.app)
    url = f"/scenarios/{sid}/model/train/status"
    assert client.get(url).json() == {"status": "error", "error": "The target has a single class."}
    assert client.get(url, headers={"X-LiteRev-Lang": "fr"}).json()["error"] == "La cible n'a qu'une seule classe."


# ── The labels of the built-in catalogues ─────────────────────────────────────

def test_an_outcome_template_s_bands_come_in_both_languages():
    import outcome_templates as ot

    bands = ot.get("bed_occupancy")["alert_thresholds"]
    assert [ot.band_label(bands[k], "en") for k in ("green", "orange", "red")] == \
        ["Normal", "Strained", "Saturated"]
    assert [ot.band_label(bands[k], "fr") for k in ("green", "orange", "red")] == \
        ["Normal", "Tendu", "Saturation"]
    for t in ot.TEMPLATES:
        for band in (t.get("alert_thresholds") or {}).values():
            assert band["label_en"] and band["label_fr"] == band["label"], t["id"]
    spec = {"alert_thresholds": bands, "primary_outcome": {"name": "x"}}
    assert ot.localize_bands(spec, "en")["alert_thresholds"]["orange"]["label"] == "Strained"
    assert ot.localize_bands(spec, "fr")["alert_thresholds"]["red"]["label"] == "Saturation"
    assert spec["alert_thresholds"]["orange"]["label"] == "Tendu"          # not mutated
    written = {"alert_thresholds": {"red": {"label": "Alerte"}}}            # a band the model wrote
    assert ot.localize_bands(written, "en") is written and ot.localize_bands(spec, None) is spec
    assert ot.band_label({"label": "Alerte"}, "en") == "Alerte"


def test_a_gesica_rationale_and_its_keywords_come_in_english():
    from gesica_i18n import _CONTEXT_EN, GESICA_EN, localize_gesica

    assert len(_CONTEXT_EN) == 11
    for sid, context in _CONTEXT_EN.items():
        assert GESICA_EN[sid]["clinical_rationale"] == context["clinical_rationale"]
        assert not looks_french(context["clinical_rationale"]), sid
    stored = {"id": "stroke-detection", "title": "Détection Préhospitalière de l'AVC",
              "clinical_rationale": "Dans l'accident vasculaire cérébral (AVC), chaque minute ...",
              "keywords": ["AVC", "Thrombolyse", "Thrombectomie", "Score FAST", "Score NIHSS",
                           "Occlusion grand vaisseau", "Time is brain"]}
    en = localize_gesica(stored, "en")
    assert en["clinical_rationale"].startswith("In stroke, every minute lost")
    assert en["keywords"][:3] == ["Stroke", "Thrombolysis", "Thrombectomy"]
    assert localize_gesica(stored, "fr") is stored
    # What the row does not carry is not added; keywords edited on the server stay.
    bare = {"id": "stroke-detection", "title": "T", "keywords": ["AVC"]}
    out = localize_gesica(bare, "en")
    assert "clinical_rationale" not in out and out["keywords"] == ["AVC"]
