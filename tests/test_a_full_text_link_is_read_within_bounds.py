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


def test_a_small_page_still_gives_its_text(monkeypatch):
    body = ("<html><body>" + "<p>Avian influenza persists in the environment. </p>" * 20
            + "</body></html>").encode("utf-8")
    _serve(monkeypatch, _FakeResponse(headers={"content-type": "text/html"}, chunks=_fixed(body, 100)))
    txt = P._extract_pdf_text_ft("https://example.org/article")
    assert txt and "Avian influenza persists" in txt and "<p>" not in txt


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


def test_read_bounded_honours_the_header_and_the_stream():
    assert P._read_bounded(_FakeResponse(headers={"content-length": "11"}, chunks=_fixed(b"x" * 11)), 10) is None
    assert P._read_bounded(_FakeResponse(headers={}, chunks=_fixed(b"x" * 11, 4)), 10) is None
    assert P._read_bounded(_FakeResponse(headers={}, chunks=_fixed(b"x" * 10, 4)), 10) == b"x" * 10


def test_the_deploy_keeps_the_new_frontend_when_the_api_is_slow():
    src = (ROOT / "deploy.sh").read_text(encoding="utf-8")
    wait = src[src.index("[8/8]"):]
    assert "seq 1 90" in wait, "the deploy waits up to 180 s for the API"
    assert 'mv "$PREVIOUS" "$NGINX_ROOT"' not in wait, "no rollback of the frontend on a slow API"
    assert re.search(r"ÉCHEC - /health ne répond pas après 180 s", wait)
