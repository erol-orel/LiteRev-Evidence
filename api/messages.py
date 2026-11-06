"""The language of the person asking, and the sentences written in both languages.

The interface sends its language on every call to the API, in the `X-LiteRev-Lang` header
(`en` or `fr`, frontend/src/lib/api.ts). `RequestLanguageMiddleware` reads it into a context
variable for the time of the request (failing the header, the route's own `lang` query
parameter), and `say(en=..., fr=...)` picks the sentence in that language. Two cases name
none, and they differ:

- a request that names no language (a script, curl) gets English;
- outside any request, a background job's thread (a training, a rebuild, a pipeline) gets
  French, the language these texts were written in before and the one `_msg` (api/core.py)
  and the interface fall back to. A thread does not inherit the request that started it.

`TwoLanguageError` is an error whose message exists in both languages: `str()` gives it in
the language of the request being served, so a route that answers `detail=str(e)` speaks the
interface's language. A background job that stores an error a later request shows keeps both
(`both(e)`: `.en`, `.fr`) and serves it with `pick()` in the reader's language.

Pure: the standard library only, so that the pure modules at the root (model_trainer,
seir_model) can raise a TwoLanguageError without importing the app.
tests/test_messages_come_in_the_interface_language.py keeps every refusal bilingual.
"""
from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator
from urllib.parse import parse_qs

#: The header the interface sends on every call, and the languages it can name.
LANG_HEADER = "X-LiteRev-Lang"
LANGUAGES = ("en", "fr")
_LANG_HEADER_RAW = LANG_HEADER.lower().encode("latin-1")

#: The language the request being served names ('en' or 'fr'), UNNAMED for a request that
#: names none, None outside any request (a background job's thread). Set by
#: RequestLanguageMiddleware; the route runs in a copy of this context, the thread pool
#: included, but a `threading.Thread` it starts begins with an empty one.
_request_lang: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "literev_request_lang", default=None)
#: The value of `_request_lang` in a request that names no language.
UNNAMED = ""
#: Outside a request, and in a request that names none: see the module's docstring.
NO_REQUEST_LANG = "fr"
UNNAMED_REQUEST_LANG = "en"


def norm_lang(value: object) -> str | None:
    """'en' or 'fr' from a header or parameter value ('fr-CH', 'EN'), None for anything else."""
    if not isinstance(value, str):
        return None
    code = value.strip().lower()[:2]
    return code if code in LANGUAGES else None


def asked_lang() -> str | None:
    """The language the request being served names, or None: no request, or none named."""
    return _request_lang.get() or None


def in_request() -> bool:
    """True while an HTTP request is being served, whether or not it names a language."""
    return _request_lang.get() is not None


def request_lang() -> str:
    """'en' or 'fr': the language the request being served names; English in a request that
    names none (a script, curl); French outside any request (a background job's thread)."""
    lang = _request_lang.get()
    if lang is None:
        return NO_REQUEST_LANG
    return lang or UNNAMED_REQUEST_LANG


def say(en: str, fr: str) -> str:
    """The sentence in the language of the request being served (`request_lang`). Both are
    written in full at the call site, with the same {placeholders} filled in."""
    return fr if request_lang() == "fr" else en


@contextlib.contextmanager
def answering(lang: object = None) -> Iterator[None]:
    """Run the block as a request in `lang` is served (`say`, `str()` of a TwoLanguageError):
    without a language, as a request that names none, in English. For a caller outside any
    request that answers someone, a test calling a function as a script calls the API."""
    token = _request_lang.set(norm_lang(lang) or UNNAMED)
    try:
        yield
    finally:
        _request_lang.reset(token)


class TwoLanguageError(ValueError):
    """A refusal or a failure written in both languages. `str()` is the language of the
    request being served (`request_lang`: French outside any request); `.en` and `.fr` stay
    readable for a job that answers later."""

    def __init__(self, en: str, fr: str) -> None:
        super().__init__(en)
        self.en, self.fr = en, fr

    def in_lang(self, lang: object) -> str:
        return self.fr if norm_lang(lang) == "fr" else self.en

    def __str__(self) -> str:
        return say(self.en, self.fr)


def both(error: BaseException, limit: int | None = None) -> dict[str, str]:
    """An error's message in both languages, for a job to keep: the own two of an error that
    carries them (a TwoLanguageError, a PicoUnreadable), any other error's text (a library's,
    in English) twice; each cut at `limit` characters when one is given."""
    en, fr = getattr(error, "en", None), getattr(error, "fr", None)
    if isinstance(en, str) and isinstance(fr, str):
        texts = {"en": en, "fr": fr}
    else:
        texts = {"en": str(error), "fr": str(error)}
    return {k: v[:limit] for k, v in texts.items()} if limit is not None else texts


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
        token = _request_lang.set(lang_from_scope(scope) or UNNAMED)
        try:
            await self.app(scope, receive, send)
        finally:
            _request_lang.reset(token)
