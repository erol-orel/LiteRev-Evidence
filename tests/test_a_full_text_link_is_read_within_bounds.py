"""A full-text link is read within bounds, never whole into memory.

On 28 October 2026 the API process grew from 0.5 GB to 7.5 GB in six minutes during the
full-text step of a pipeline and the kernel killed it: `_extract_pdf_text_ft` read a
non-PDF response whole (`.text`) with no size cap, five workers at a time, and a PDF
stream had no cap either. A link of open access can point at a page without end, an
archive or a video. Now a page is read in chunks up to FULLTEXT_PAGE_MAX_BYTES, a PDF is
streamed to a temporary file up to FULLTEXT_PDF_MAX_BYTES, a Content-Length over the
bound is refused before a byte is read, and the temporary file never survives the call.
The deploy no longer rolls the frontend back when the API is slow to answer.
"""
import inspect
import os
import re
import tempfile
import types
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
requests = pytest.importorskip("requests")

from api import pipeline as P  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class _FakeResponse:
    """What `_extract_pdf_text_ft` touches on a streamed response."""

    def __init__(self, *, status=200, headers=None, chunks=None, encoding="utf-8"):
        self.status_code = status
        self.headers = headers or {}
        self.encoding = encoding
        self._chunks = chunks
        self.iterated = False
        self.closed = False

    @property
    def text(self):
        raise AssertionError("the body must never be read whole")

    def iter_content(self, chunk_size=1):
        self.iterated = True
        yield from self._chunks()

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _endless(chunk=b"x" * 65536):
    def _gen():
        while True:
            yield chunk
    return _gen


def _fixed(body: bytes, size=65536):
    def _gen():
        for i in range(0, len(body), size):
            yield body[i:i + size]
    return _gen


def _serve(monkeypatch, response):
    monkeypatch.setattr(requests, "get", lambda *a, **k: response)
    return response


def test_an_endless_page_is_abandoned_at_its_bound(monkeypatch):
    r = _serve(monkeypatch, _FakeResponse(headers={"content-type": "text/html"}, chunks=_endless()))
    assert P._extract_pdf_text_ft("https://example.org/article") is None
    assert r.iterated and r.closed


def test_a_pdf_announced_over_the_bound_is_refused_before_a_byte_is_read(monkeypatch):
    r = _serve(monkeypatch, _FakeResponse(headers={"content-type": "application/pdf",
                                                   "content-length": str(10 ** 10)},
                                          chunks=_endless()))
    assert P._extract_pdf_text_ft("https://example.org/paper.pdf") is None
    assert not r.iterated and r.closed


def test_an_endless_pdf_stream_stops_at_its_bound_and_leaves_no_file(monkeypatch):
    made: list[str] = []
    real = tempfile.NamedTemporaryFile

    def _tracking(*a, **k):
        f = real(*a, **k)
        made.append(f.name)
        return f
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _tracking)
    monkeypatch.setattr(P, "FULLTEXT_PDF_MAX_BYTES", 200_000)
    r = _serve(monkeypatch, _FakeResponse(headers={"content-type": "application/pdf"}, chunks=_endless()))
    assert P._extract_pdf_text_ft("https://example.org/paper.pdf") is None
    assert r.iterated and r.closed
    assert made and all(not os.path.exists(p) for p in made), "the temporary file must be removed"


_SECTIONS = ("Introduction", "Methods", "Results", "Discussion", "References")


def _article_html(paragraphs: int = 30) -> bytes:
    """A journal's full-text page: a script in the head, five sections, entities."""
    parts = ["<html><head><title>Persistence of avian influenza</title><script>var x = 1;</script></head><body>"]
    for name in _SECTIONS:
        parts.append(f"<h2>{name}</h2>")
        parts.append("".join("<p>Avian influenza persists in the environment &amp; in water. </p>"
                             for _ in range(paragraphs)))
    parts.append("</body></html>")
    return "".join(parts).encode("utf-8")


def _landing_html() -> bytes:
    """A publisher's landing page: the title, a structured abstract, a purchase button, a
    cookie banner. Long enough to pass a length check alone."""
    abstract = ("<h3>Background</h3><p>Poultry workers are exposed. </p>"
                "<h3>Methods</h3><p>A cohort was followed. </p>"
                "<h3>Results</h3><p>Seroprevalence was low. </p>"
                "<h3>Conclusions</h3><p>Exposure matters. </p>")
    filler = "<p>We use cookies to improve your experience and to show you relevant advertising. </p>" * 80
    return ("<html><body><h1>Avian influenza among poultry workers</h1>" + abstract
            + "<button>Purchase PDF</button>" + filler + "</body></html>").encode("utf-8")


def test_an_article_page_still_gives_its_text(monkeypatch):
    body = _article_html()
    _serve(monkeypatch, _FakeResponse(headers={"content-type": "text/html; charset=utf-8"},
                                      chunks=_fixed(body, 100)))
    txt = P._extract_pdf_text_ft("https://example.org/article")
    assert txt and "Avian influenza persists" in txt and "<p>" not in txt
    assert "var x" not in txt and "&amp;" not in txt and "& in water" in txt


def test_a_landing_page_is_not_the_article(monkeypatch):
    """A non-PDF body was stored as the article's full text whatever it was (A1-04): the
    extraction then read a landing page as if it were the paper."""
    body = _landing_html()
    assert len(body) > P.ARTICLE_TEXT_MIN_CHARS
    _serve(monkeypatch, _FakeResponse(headers={"content-type": "text/html"}, chunks=_fixed(body, 100)))
    assert P._extract_pdf_text_ft("https://example.org/article/landing") is None


def test_the_article_heuristic_reads_sections_and_length():
    assert P.looks_like_article_text(" ".join(_SECTIONS) + " word" * 2000)
    assert not P.looks_like_article_text("Introduction Methods Results Discussion References short")
    assert not P.looks_like_article_text("Background Methods Results Conclusions" + " word" * 2000), \
        "no references: a structured abstract, not the paper"
    assert P.looks_like_article_text("Introduction Méthodes Résultats Discussion Références" + " mot" * 2000)
    assert P.ARTICLE_TEXT_MIN_CHARS >= 2000 and P.ARTICLE_SECTION_MARKERS_MIN >= 3


def test_a_pdf_served_as_an_octet_stream_is_read_as_a_pdf(monkeypatch):
    import subprocess
    made: list[str] = []
    real = tempfile.NamedTemporaryFile

    def _tracking(*a, **k):
        f = real(*a, **k)
        made.append(f.name)
        return f
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _tracking)
    ran: list = []

    def _pdftotext(cmd, **kw):
        ran.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="Avian influenza persists in the environment. " * 20)
    monkeypatch.setattr(subprocess, "run", _pdftotext)
    body = b"%PDF-1.7\n" + b"x" * 5000
    r = _serve(monkeypatch, _FakeResponse(headers={"content-type": "application/octet-stream"},
                                          chunks=_fixed(body, 1000)))
    txt = P._extract_pdf_text_ft("https://example.org/download?id=42")
    assert txt and "Avian influenza persists" in txt
    assert ran and ran[0][0] == "pdftotext" and r.closed
    assert made and all(not os.path.exists(p) for p in made)


def test_an_oversize_body_sniffed_as_a_pdf_leaves_no_file(monkeypatch):
    made: list[str] = []
    real = tempfile.NamedTemporaryFile

    def _tracking(*a, **k):
        f = real(*a, **k)
        made.append(f.name)
        return f
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _tracking)
    monkeypatch.setattr(P, "FULLTEXT_PDF_MAX_BYTES", 200_000)

    def _gen():
        yield b"%PDF-1.7\n" + b"x" * 65000
        while True:
            yield b"x" * 65536
    r = _serve(monkeypatch, _FakeResponse(headers={"content-type": "application/octet-stream"}, chunks=_gen))
    assert P._extract_pdf_text_ft("https://example.org/download?id=43") is None
    assert r.iterated and r.closed
    assert made and all(not os.path.exists(p) for p in made), "the temporary file must be removed"


def test_a_body_that_is_neither_a_pdf_nor_a_page_is_not_read(monkeypatch):
    r = _serve(monkeypatch, _FakeResponse(headers={"content-type": "video/mp4"}, chunks=_endless()))
    assert P._extract_pdf_text_ft("https://example.org/talk.mp4") is None
    assert r.closed


def test_only_http_links_are_followed(monkeypatch):
    called: list = []
    monkeypatch.setattr(requests, "get",
                        lambda *a, **k: called.append(a) or _FakeResponse(headers={}, chunks=_fixed(b"")))
    assert P._extract_pdf_text_ft("ftp://example.org/paper.pdf") is None
    assert P._extract_pdf_text_ft("file:///etc/passwd") is None
    assert called == []


def test_content_kind_reads_the_bytes_before_the_header():
    assert P.content_kind("application/octet-stream", b"%PDF-1.4 ...") == "pdf"
    assert P.content_kind("text/html", b"%PDF-1.4 ...") == "pdf"
    assert P.content_kind("application/pdf", b"<html>") == "pdf"
    assert P.content_kind("text/html; charset=utf-8", b"<!doctype html>") == "page"
    assert P.content_kind("application/xml", b"<article>") == "page"
    assert P.content_kind("application/jats+xml", b"<article>") == "page"
    assert P.content_kind("", b"<html>") == "page"
    assert P.content_kind("video/mp4", b"\x00\x00\x00 ftyp") == "other"
    assert P.content_kind("text/plain", b"Avian influenza") == "other"
    assert P.content_kind("application/zip", b"PK\x03\x04") == "other"


def test_a_page_over_the_bound_is_abandoned_even_without_content_length(monkeypatch):
    monkeypatch.setattr(P, "FULLTEXT_PAGE_MAX_BYTES", 1000)
    body = b"<p>" + b"word " * 1000 + b"</p>"
    _serve(monkeypatch, _FakeResponse(headers={"content-type": "text/html"}, chunks=_fixed(body, 100)))
    assert P._extract_pdf_text_ft("https://example.org/article") is None


def test_the_bounds_are_positive_and_the_reader_never_uses_text():
    assert P.FULLTEXT_PDF_MAX_BYTES > 0 and P.FULLTEXT_PAGE_MAX_BYTES > 0
    src = inspect.getsource(P._extract_pdf_text_ft)
    assert "_r.text" not in src and "_read_bounded(" in src and "_announced_over(" in src
    assert "with _requests.get(" in src, "the response is closed by its context manager"


def test_a_host_that_does_not_answer_is_told_from_a_copy_that_does_not_read(monkeypatch):
    """Every failure of the download was `pdf_empty`, a timeout as much as a landing page:
    an open-access copy that Unpaywall, Semantic Scholar or OpenAlex KNOWS, lost to a passing
    outage of its host, set the article aside for a week as one without open access. A
    timeout, a reset in the middle of the body, a 429 or a 5xx is the host's silence; a 4xx,
    a landing page, a video or a redirect loop is its answer."""
    def _raising(exc):
        def _get(*a, **k):
            raise exc
        return _get
    url = "https://example.org/paper.pdf"
    for exc in (requests.ConnectTimeout("connect timed out"), requests.ReadTimeout("read timed out"),
                requests.ConnectionError("connection reset by peer")):
        monkeypatch.setattr(requests, "get", _raising(exc))
        assert P._link_text_ft(url, "unpaywall") == (None, "unpaywall:pdf:no_answer")

    def _cut():
        yield b"%PDF-1.7\n" + b"x" * 1000
        raise requests.exceptions.ChunkedEncodingError("connection broken: incomplete read")
    r = _serve(monkeypatch, _FakeResponse(headers={"content-type": "application/pdf"}, chunks=_cut))
    assert P._link_text_ft(url, "openalex") == (None, "openalex:pdf:no_answer") and r.closed
    for status in (429, 500, 503):
        r = _serve(monkeypatch, _FakeResponse(status=status, chunks=_endless()))
        assert P._link_text_ft(url, "core") == (None, f"core:pdf:http_{status}") and not r.iterated
    # The host answered: the copy does not read, the article has no open-access text.
    for status in (403, 404):
        _serve(monkeypatch, _FakeResponse(status=status, chunks=_endless()))
        assert P._link_text_ft(url, "semanticscholar") == (None, "semanticscholar:pdf_empty")
    _serve(monkeypatch, _FakeResponse(headers={"content-type": "text/html"}, chunks=_fixed(_landing_html(), 100)))
    assert P._link_text_ft(url, "biorxiv") == (None, "biorxiv:pdf_empty")
    _serve(monkeypatch, _FakeResponse(headers={"content-type": "video/mp4"}, chunks=_endless()))
    assert P._link_text_ft(url, "unpaywall") == (None, "unpaywall:pdf_empty")
    monkeypatch.setattr(requests, "get", _raising(requests.TooManyRedirects("exceeded 30 redirects")))
    assert P._link_text_ft(url, "unpaywall") == (None, "unpaywall:pdf_empty")
    # The step reads the host's silence as an error, its answer as a missing text.
    reasons = ["unpaywall:pdf:no_answer", "openalex:pdf:http_503", "semanticscholar:pdf_empty"]
    assert P.fulltext_unanswered(reasons) == reasons[:2]
    # An article page still gives its text, with no reason.
    _serve(monkeypatch, _FakeResponse(headers={"content-type": "text/html"}, chunks=_fixed(_article_html(), 100)))
    txt, why = P._link_text_ft("https://example.org/article", "openalex")
    assert txt and "Avian influenza persists" in txt and why is None


def test_read_bounded_honours_the_header_and_the_stream():
    assert P._read_bounded(_FakeResponse(headers={"content-length": "11"}, chunks=_fixed(b"x" * 11)), 10) is None
    assert P._read_bounded(_FakeResponse(headers={}, chunks=_fixed(b"x" * 11, 4)), 10) is None
    assert P._read_bounded(_FakeResponse(headers={}, chunks=_fixed(b"x" * 10, 4)), 10) == b"x" * 10


def test_the_deploy_keeps_the_new_frontend_when_the_api_is_slow():
    """A slow start is waited for, up to 10 min while its process runs without falling; only a
    fall or a 10-minute silence brings the version before back, frontend included
    (tests/test_the_deploy_installs_the_tested_commit_and_falls_back.py runs both)."""
    src = (ROOT / "deploy.sh").read_text(encoding="utf-8")
    wait = src[src.index("[8/8]"):]
    assert "wait_for_health 180" in wait, "the deploy waits 180 s for the API"
    assert 'wait_for_health 600 "$RESTARTS_AT_START"' in wait, "then up to 10 min for a slow start"
    assert 'mv "$PREVIOUS" "$NGINX_ROOT"' not in wait, "the frontend goes back through restore_previous only"
    assert re.search(r"ÉCHEC - /health ne répond pas après \$HEALTH_WAITED s", wait)
