"""The language of the person asking, and the sentences written in both languages.

The interface sends its language on every call to the API, in the `X-LiteRev-Lang` header
(`en` or `fr`, frontend/src/lib/api.ts). `RequestLanguageMiddleware` reads it into a context
variable for the time of the request (failing the header, the route's own `lang` query
parameter), and `say(en=..., fr=...)` picks the sentence in that language. A request that
names no language (a script, curl) and a background job, which has no request, get English.

`TwoLanguageError` is an error whose message exists in both languages: `str()` gives it in
the language of the request being served, so a route that answers `detail=str(e)` speaks the
interface's language, and a background job keeps both (`.en`, `.fr`) to serve them later.

Pure: the standard library only, so that the pure modules at the root (model_trainer,
seir_model) can raise a TwoLanguageError without importing the app.
tests/test_messages_come_in_the_interface_language.py keeps every refusal bilingual.
"""
from __future__ import annotations

import contextvars
from urllib.parse import parse_qs

#: The header the interface sends on every call, and the languages it can name.
LANG_HEADER = "X-LiteRev-Lang"
LANGUAGES = ("en", "fr")
_LANG_HEADER_RAW = LANG_HEADER.lower().encode("latin-1")

#: The language the request being served names, None when it names none (or outside a
#: request). Set by RequestLanguageMiddleware; the route runs in a copy of this context, the
#: thread pool included.
_request_lang: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "literev_request_lang", default=None)


def norm_lang(value: object) -> str | None:
    """'en' or 'fr' from a header or parameter value ('fr-CH', 'EN'), None for anything else."""
    if not isinstance(value, str):
        return None
    code = value.strip().lower()[:2]
    return code if code in LANGUAGES else None


def asked_lang() -> str | None:
    """The language the request being served names, or None: no request, or none named."""
    return _request_lang.get()


def request_lang() -> str:
    """'en' or 'fr': the language of the request being served, English when it names none."""
    return _request_lang.get() or "en"


def say(en: str, fr: str) -> str:
    """The sentence in the language of the request being served (English by default). Both
    are written in full at the call site, with the same {placeholders} filled in."""
    return fr if request_lang() == "fr" else en


class TwoLanguageError(ValueError):
    """A refusal or a failure written in both languages. `str()` is the language of the
    request being served; `.en` and `.fr` stay readable for a job that answers later."""

    def __init__(self, en: str, fr: str) -> None:
        super().__init__(en)
        self.en, self.fr = en, fr

    def in_lang(self, lang: object) -> str:
        return self.fr if norm_lang(lang) == "fr" else self.en

    def __str__(self) -> str:
        return say(self.en, self.fr)


def both(error: BaseException) -> dict[str, str]:
    """An error's message in both languages, for a job to keep: a TwoLanguageError's own two,
    any other error's text (a library's, in English) twice."""
    if isinstance(error, TwoLanguageError):
        return {"en": error.en, "fr": error.fr}
    return {"en": str(error), "fr": str(error)}


def pick(texts: object) -> object:
    """One of {'en': ..., 'fr': ...} in the language of the request being served; anything
    else as it is."""
    if isinstance(texts, dict) and "en" in texts and "fr" in texts:
        return texts["fr"] if request_lang() == "fr" else texts["en"]
    return texts


def lang_from_scope(scope: dict) -> str | None:
    """The language an HTTP request names: its X-LiteRev-Lang header, else its `lang` query
    parameter, else None."""
    for name, value in scope.get("headers") or ():
        if name.lower() == _LANG_HEADER_RAW:
            found = norm_lang(value.decode("latin-1"))
            if found:
                return found
    query = scope.get("query_string") or b""
    if b"lang=" in query:
        for value in parse_qs(query.decode("latin-1")).get("lang", []):
            found = norm_lang(value)
            if found:
                return found
    return None


class RequestLanguageMiddleware:
    """Puts the language of each HTTP request in `_request_lang` for the time it is served.

    Plain ASGI: it touches no message of the answer, so a stream leaves as it is produced."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = _request_lang.set(lang_from_scope(scope))
        try:
            await self.app(scope, receive, send)
        finally:
            _request_lang.reset(token)
