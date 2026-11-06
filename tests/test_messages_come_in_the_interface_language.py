"""Every refusal and status message the API sends exists in English and in French, and comes
in the interface's language.

The interface shows the API's `detail` as it is (frontend/src/lib/api.ts, `fail`). About
seventy refusals of `api/` were written in French only, the model tab's messages too, so the
English interface showed French sentences. The interface now sends its language on every
call, in the `X-LiteRev-Lang` header; `RequestLanguageMiddleware` (api/messages.py) keeps it
for the time of the request, and a refusal is written `say(en=..., fr=...)`: English when the
request names no language, French outside any request (a background job's thread, as before).

The scan below keeps it so. In `api/` and the root modules:

- an `HTTPException` whose `detail` is a sentence written in French alone (a literal, an
  f-string, a variable bound to one, the `message` of a dict) fails;
- so does the message of an error raised in a pydantic validator (a 422 the interface shows),
  and that of an error of a class some route puts in a `detail` (`except ValueError as e:
  ... detail=str(e)`), wherever it is raised;
- so does a status message the API answers: a dict returned (or `.update()`d, or assigned
  key by key) with a French-only sentence under `message`, `reason`, `detail`, `error` or
  `note`. A deliberate one carries `# fr-only` on its line or the line above, with its reason;
- `say(en, fr)`, `_msg(lang, fr, en)`, `TwoLanguageError(en, fr)` and `PicoUnreadable(en, fr)`
  take their two languages in a fixed order: an English argument that reads as French is a swapped call, and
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


# ── Errors and status messages that reach the interface by another road ──────────

#: The keys of an answer the interface shows as it is: a status's message, a refusal's reason.
_SHOWN_KEYS = ("message", "reason", "detail", "error", "note")
#: The comment that keeps a deliberate French-only text, on its line or the line above.
_OPT_OUT = "# fr-only"
#: The decorators of a pydantic validator: what it raises is the `msg` of a 422.
_VALIDATORS = ("field_validator", "model_validator", "validator", "root_validator")
#: A handler that catches everything carries a library's text as much as ours, and wraps it
#: in its own two sentences (`say(f"... {e}", f"... {e}")`): its classes are not counted.
_CATCH_ALL = ("Exception", "BaseException")


class _Source:
    def __init__(self, path: Path | None, code: str | None = None) -> None:
        self.rel = path.relative_to(ROOT) if path else "probe.py"
        self.lines = (code if code is not None else path.read_text(encoding="utf-8")).splitlines()
        self.tree = ast.parse("\n".join(self.lines))
        self.parents = _parents(self.tree)

    def french(self, node: ast.AST | None) -> str | None:
        """The French-only text of a string expression, None for anything else or opted out."""
        text = _literal_text(node) if node is not None else None
        if text is None or not looks_french(text):
            return None
        first, last = max(1, node.lineno - 1), node.end_lineno or node.lineno
        if any(_OPT_OUT in self.lines[i - 1] for i in range(first, last + 1)):
            return None
        return text.strip()[:90]

    def texts_of(self, node: ast.AST, at: ast.AST) -> list[ast.AST]:
        """`node`, or the literals bound to it when it is a name."""
        return _bound_literals(node.id, at, self.parents) if isinstance(node, ast.Name) else [node]


_SCANNED: list[_Source] | None = None


def _scanned() -> list[_Source]:
    global _SCANNED
    if _SCANNED is None:
        _SCANNED = [_Source(path) for path in _sources()]
    return _SCANNED


def _handler_names(handler: ast.ExceptHandler) -> set[str]:
    if handler.type is None:
        return {"BaseException"}
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {_name(k) for k in kinds if _name(k)}


def _mentions(node: ast.AST, name: str) -> bool:
    return any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(node))


def _shows_the_error(handler: ast.ExceptHandler) -> bool:
    """The handler puts the caught error's text in a `detail`, or in a returned dict under a
    shown key."""
    for node in ast.walk(handler):
        if isinstance(node, ast.Call) and _name(node.func) == "HTTPException":
            detail = _detail(node)
            if detail is not None and _mentions(detail, handler.name):
                return True
        if isinstance(node, ast.Return) and node.value is not None:
            for d in ast.walk(node.value):
                if isinstance(d, ast.Dict) and any(
                        isinstance(k, ast.Constant) and k.value in _SHOWN_KEYS and _mentions(v, handler.name)
                        for k, v in zip(d.keys, d.values, strict=True)):
                    return True
    return False


def _shown_error_classes() -> set[str]:
    """The exception classes some route shows the text of (`except ValueError as e: raise
    HTTPException(422, detail=str(e))`)."""
    shown: set[str] = set()
    for src in _scanned():
        for node in ast.walk(src.tree):
            if isinstance(node, ast.ExceptHandler) and node.name and _shows_the_error(node):
                shown |= _handler_names(node) - set(_CATCH_ALL)
    return shown


def _ancestors() -> dict[str, set[str]]:
    """Each exception class's name with its ancestors' names: the classes of the scanned
    modules, and the built-in ones."""
    import builtins

    bases = {}
    for src in _scanned():
        for node in ast.walk(src.tree):
            if isinstance(node, ast.ClassDef):
                bases.setdefault(node.name, set()).update(_name(b) for b in node.bases if _name(b))

    def up(name: str, seen: set[str]) -> set[str]:
        if name in seen:
            return seen
        seen.add(name)
        builtin = getattr(builtins, name, None)
        if isinstance(builtin, type) and issubclass(builtin, BaseException):
            seen.update(c.__name__ for c in builtin.__mro__)
        for base in bases.get(name, ()):
            up(base, seen)
        return seen

    return {name: up(name, set()) for name in set(bases) | set(dir(builtins))}


def _raised_messages(tree: ast.AST):
    """(raise or assert node, exception class name, message node) for each message raised."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and node.exc.args:
            yield node, _name(node.exc.func), node.exc.args[0]
        elif isinstance(node, ast.Assert) and node.msg is not None:
            yield node, "AssertionError", node.msg


def _french_only_validator_messages(src: _Source) -> list[str]:
    found = []
    for fn in ast.walk(src.tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any(_name(d.func if isinstance(d, ast.Call) else d) in _VALIDATORS for d in fn.decorator_list):
            continue
        for node, _cls, message in _raised_messages(fn):
            for text_node in src.texts_of(message, node):
                text = src.french(text_node)
                if text:
                    found.append(f"{src.rel}:{node.lineno}: validator {fn.name}: {text!r}")
    return found


def _french_only_shown_errors(src: _Source, shown: set[str], ancestors: dict[str, set[str]]) -> list[str]:
    found = []
    for node, cls, message in _raised_messages(src.tree):
        if not cls or not (ancestors.get(cls, {cls}) & shown):
            continue
        for text_node in src.texts_of(message, node):
            text = src.french(text_node)
            if text:
                found.append(f"{src.rel}:{node.lineno}: {cls}: {text!r}")
    return found


def _shown_values(src: _Source):
    """(key, value) for each value under a shown key: in a dict returned (directly,
    nested, or through a name bound to it), in a dict passed to `.update()`, and in an
    assignment `answer["message"] = ...`."""
    for node in ast.walk(src.tree):
        dicts = []
        if isinstance(node, ast.Return) and node.value is not None:
            for value in src.texts_of(node.value, node):
                dicts += [d for d in ast.walk(value) if isinstance(d, ast.Dict)]
        elif isinstance(node, ast.Call) and _name(node.func) == "update" and node.args \
                and isinstance(node.args[0], ast.Dict):
            dicts = [d for d in ast.walk(node.args[0]) if isinstance(d, ast.Dict)]
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant) \
                        and target.slice.value in _SHOWN_KEYS:
                    yield target.slice.value, node.value
        for d in dicts:
            for k, v in zip(d.keys, d.values, strict=True):
                if isinstance(k, ast.Constant) and k.value in _SHOWN_KEYS:
                    yield k.value, v


def _french_only_status_messages(src: _Source) -> list[str]:
    found = set()
    for key, value in _shown_values(src):
        text = src.french(value)
        if text:
            found.add(f"{src.rel}:{value.lineno}: {key}: {text!r}")
    return sorted(found)


def test_no_validator_message_is_written_in_french_alone():
    found = [line for src in _scanned() for line in _french_only_validator_messages(src)]
    assert not found, (
        "a pydantic validator's message (the 422 the interface shows) is written in French "
        "only; raise TwoLanguageError(en, fr) (api/messages.py):\n  " + "\n  ".join(found))


def test_no_error_a_route_shows_is_raised_in_french_alone():
    shown, ancestors = _shown_error_classes(), _ancestors()
    assert {"ValueError", "PicoUnreadable"} <= shown, shown
    found = [line for src in _scanned() for line in _french_only_shown_errors(src, shown, ancestors)]
    assert not found, (
        "an error of a class a route answers with `detail=str(e)` is raised with a French-only "
        "message; raise TwoLanguageError(en, fr) (api/messages.py):\n  " + "\n  ".join(found))


def test_no_status_message_is_written_in_french_alone():
    found = [line for src in _scanned() for line in _french_only_status_messages(src)]
    assert not found, (
        "a status message the API answers (message, reason, detail, error, note) is written in "
        "French only; write it say(en=..., fr=...) (api/messages.py), or mark a deliberate one "
        "`# fr-only` with its reason:\n  " + "\n  ".join(found))


def test_the_scan_sees_each_road_and_honours_the_opt_out():
    code = (
        "class In(BaseModel):\n"
        "    @field_validator('email')\n"
        "    def check(cls, v):\n"
        "        raise ValueError('Adresse email invalide')\n"
        "def f():\n"
        "    raise Oops('portée inconnue')\n"
        "def g():\n"
        "    out = {'status': 'x', 'message': 'Aucun calcul lancé.'}\n"
        "    return out\n"
        "def h(job):\n"
        "    job['note'] = 'Texte intégral via PMC'\n"
        "    job.update({'reason': 'Aucune clé Cohere'})\n"
        "    return {'steps': {'a': {'error': 'Erreur inconnue'}}}\n"
        "def ok():\n"
        "    # fr-only: a French source's own word\n"
        "    return {'message': 'Aucun calcul lancé.', 'status': 'Erreur'}\n"
        "def fine():\n"
        "    raise RuntimeError('Erreur interne')\n"
        "    return {'message': say('No computation started.', 'Aucun calcul lancé.')}\n"
    )
    src = _Source(None, code)
    ancestors = {"ValueError": {"ValueError"}, "Oops": {"Oops", "ValueError"},
                 "RuntimeError": {"RuntimeError"}}

    def lines(found):
        return sorted((line.split(":")[1] for line in found), key=int)

    assert lines(_french_only_validator_messages(src)) == ["4"]
    assert lines(_french_only_shown_errors(src, {"ValueError"}, ancestors)) == ["4", "6"]
    assert lines(_french_only_status_messages(src)) == ["8", "11", "12", "13"]


#: The bilingual helpers and where each takes its English and its French.
_PAIRS = {"say": (0, 1), "TwoLanguageError": (0, 1), "PicoUnreadable": (0, 1), "_msg": (2, 1)}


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


def test_outside_a_request_a_job_speaks_french_and_keeps_both():
    """A background job's thread has no request: French, as these texts were before the two
    languages, and as `_msg` and the interface fall back to."""
    assert M.asked_lang() is None and not M.in_request()
    err = M.TwoLanguageError("Too short", "Trop court")
    assert str(err) == "Trop court" and isinstance(err, ValueError)
    assert err.in_lang("fr") == "Trop court" and err.in_lang("en") == "Too short"
    assert M.both(err) == {"en": "Too short", "fr": "Trop court"}
    assert M.both(err, 5) == {"en": "Too s", "fr": "Trop "}
    assert M.both(KeyError("x")) == {"en": "'x'", "fr": "'x'"}
    assert M.say("Hello", "Bonjour") == "Bonjour" and M.request_lang() == "fr"
    assert M.pick({"en": "Hello", "fr": "Bonjour"}) == "Bonjour" and M.pick("as is") == "as is"


def test_a_request_that_names_no_language_gets_english():
    """A script, curl: a request, but no language named."""
    err = M.TwoLanguageError("Too short", "Trop court")
    token = M._request_lang.set(M.UNNAMED)
    try:
        assert M.in_request() and M.asked_lang() is None and M.request_lang() == "en"
        assert str(err) == "Too short" and M.say("Hello", "Bonjour") == "Hello"
        assert M.pick({"en": "Hello", "fr": "Bonjour"}) == "Hello"
    finally:
        M._request_lang.reset(token)
    for named, expected in (("fr", "Trop court"), ("en", "Too short")):
        token = M._request_lang.set(named)
        try:
            assert str(err) == expected and M.asked_lang() == named
        finally:
            M._request_lang.reset(token)


def test_an_unreadable_pico_answer_is_told_in_both_languages():
    """The single-article PICO route shows the reason (`detail=say(f"... {e}", ...)`)."""
    from api.pico_map import PicoUnreadable, _parse_object

    with pytest.raises(PicoUnreadable) as caught:
        _parse_object("[1]", "PICO")
    bad = caught.value
    assert str(bad) == "PICO: la réponse n'est pas un objet JSON"      # no request: French
    assert M.both(bad) == {"en": "PICO: the answer is not a JSON object",
                           "fr": "PICO: la réponse n'est pas un objet JSON"}
    token = M._request_lang.set(M.UNNAMED)
    try:
        assert str(bad) == "PICO: the answer is not a JSON object"
        assert str(PicoUnreadable("garbage")) == "garbage"                # one text serves both
    finally:
        M._request_lang.reset(token)


def test_a_thread_a_route_starts_is_outside_the_request():
    """The training, the rebuild: a thread started by an English request answers later, so
    what it writes alone is French and what it stores for a reader keeps both."""
    import threading

    app = FastAPI()

    @app.get("/job")
    def start_job():
        seen = {}

        def job():
            seen["say"] = M.say("Failed", "Échec")
            seen["both"] = M.both(M.TwoLanguageError("Failed", "Échec"))

        thread = threading.Thread(target=job)
        thread.start()
        thread.join()
        return {"in_route": M.say("Failed", "Échec"), **seen}

    app.add_middleware(M.RequestLanguageMiddleware)
    got = TestClient(app).get("/job", headers={"X-LiteRev-Lang": "en"}).json()
    assert got == {"in_route": "Failed", "say": "Échec", "both": {"en": "Failed", "fr": "Échec"}}
    assert TestClient(app).get("/job").json()["in_route"] == "Failed"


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


def test_a_validator_s_422_comes_in_the_language_the_request_names():
    """A pydantic validator raises while the request is served: its `msg` is the reader's."""
    import main

    client = TestClient(main.app)
    body = {"email": "not-an-address", "scenario_id": "s1", "frequency": "weekly"}
    headers = {"X-API-Key": "test-write-key"}
    english = client.post("/alerts/subscribe", json=body, headers=headers)
    french = client.post("/alerts/subscribe", json=body, headers={**headers, "X-LiteRev-Lang": "fr"})
    assert english.status_code == french.status_code == 422
    assert "Invalid email address" in english.json()["detail"][0]["msg"]
    assert "Adresse email invalide" in french.json()["detail"][0]["msg"]


def test_a_comparison_s_failed_family_is_told_in_the_reader_s_language(monkeypatch):
    """The comparison runs in the training's thread and keeps both reasons; /model/run picks."""
    from api import model_training as MT
    import model_trainer

    def boom(*a, **k):
        raise M.TwoLanguageError("Not enough usable rows (3). At least 20.",
                                 "Pas assez de lignes exploitables (3). Au moins 20.")

    monkeypatch.setattr(model_trainer, "train_model", boom)
    out = model_trainer.compare_models(None, {"outcome": {"task_type": "regression"}},
                                       families=["ridge"])
    entry = out["leaderboard"][0]
    assert entry["error"].startswith("Pas assez")            # the thread's own text: French
    assert entry["error_i18n"]["en"].startswith("Not enough")
    summary = {"leaderboard": [entry, {"family": "rf", "rank": 1}], "other": 1}
    token = M._request_lang.set(M.UNNAMED)
    try:
        served = MT._summary_in_reader_lang(summary)
        assert served["leaderboard"][0] == {"family": "ridge",
                                            "error": "Not enough usable rows (3). At least 20."}
        assert served["leaderboard"][1] == {"family": "rf", "rank": 1} and served["other"] == 1
    finally:
        M._request_lang.reset(token)
    token = M._request_lang.set("fr")
    try:
        assert MT._summary_in_reader_lang(summary)["leaderboard"][0]["error"].startswith("Pas assez")
    finally:
        M._request_lang.reset(token)
    assert "error_i18n" in summary["leaderboard"][0], "the stored summary is not mutated"
    assert MT._summary_in_reader_lang(None) is None and MT._summary_in_reader_lang({"a": 1}) == {"a": 1}


def test_a_rebuild_step_s_failure_is_told_in_the_reader_s_language(monkeypatch):
    import main
    from api import outputs as O

    sid = "usr-lang-rebuild"
    err = M.TwoLanguageError("The brief needs a corpus.", "Le brief a besoin d'un corpus.")
    monkeypatch.setattr(O, "_get_user_scenario_or_404", lambda _sid: {"id": _sid})
    monkeypatch.setitem(O._REBUILD_JOBS, sid, {
        "status": "done", "current": None,
        "steps": {"brief": {"status": "error", "error": str(err), "error_i18n": M.both(err)},
                  "graph": {"status": "done"}}})
    client = TestClient(main.app)
    url = f"/user-scenarios/{sid}/outputs/rebuild/status"
    headers = {"X-API-Key": "test-write-key"}
    english = client.get(url, headers=headers).json()
    assert english["steps"] == {"brief": {"status": "error", "error": "The brief needs a corpus."},
                                "graph": {"status": "done"}}
    french = client.get(url, headers={**headers, "X-LiteRev-Lang": "fr"}).json()
    assert french["steps"]["brief"]["error"] == "Le brief a besoin d'un corpus."
    assert "error_i18n" in O._REBUILD_JOBS[sid]["steps"]["brief"], "the job keeps both"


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
