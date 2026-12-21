"""What a key may reach and spend, pinned without a database.

- the access gate is on when ACCESS_GATE is unset (production relies on that default), and
  off only for its falsy spellings; with it unset, a request without a key gets 401;
- a request without a key is never counted as a refused key (`user_key_failures`);
- a key lookup that fails for any reason but an older schema refuses the key, and does not
  keep that answer, instead of opening a read-only or guest key as a full one;
- a key made by an invitation does not call the assistant without naming a review;
- a user key subscribes to the digests only the address recorded on it;
- the full-text download refuses private, loopback, link-local and metadata addresses, on
  the link and on every redirect it follows;
- the CSV exports of the variables of interest pass every cell through the formula guard.
"""
from __future__ import annotations

import asyncio
import csv
import io

import pytest

pytest.importorskip("fastapi")

from fastapi import HTTPException
from starlette.requests import Request

from api import alerts as AL
from api import assistant as AS
from api import core as C
from api import pipeline as P
from api import variables_of_interest as VI

requests = pytest.importorskip("requests")


def _request(path="/user-scenarios", method="GET", headers=(), query=b"", ip="10.9.8.7"):
    return Request({"type": "http", "method": method, "path": path, "headers": list(headers),
                    "query_string": query, "client": (ip, 1), "root_path": ""})


# ── The gate's default ───────────────────────────────────────────────────────────────

def test_the_gate_is_on_when_access_gate_is_unset(monkeypatch):
    monkeypatch.delenv("ACCESS_GATE", raising=False)
    assert C.access_gate_enabled() is True
    for on in ("1", "true", "yes", "on", "", "  "):
        monkeypatch.setenv("ACCESS_GATE", on)
        assert C.access_gate_enabled() is True, on
    for off in ("0", "false", "no", "off", " OFF ", "False"):
        monkeypatch.setenv("ACCESS_GATE", off)
        assert C.access_gate_enabled() is False, off


def test_with_access_gate_unset_a_request_without_a_key_is_refused(monkeypatch):
    from fastapi.testclient import TestClient

    import main
    monkeypatch.delenv("ACCESS_GATE", raising=False)
    C.user_key_failures.clear()
    client = TestClient(main.app)
    for path in ("/user-scenarios", "/user-scenarios/usr-anything/counts", "/corpus/stats"):
        assert client.get(path).status_code == 401, path
    assert client.get("/health").status_code != 401


# ── Refused keys ─────────────────────────────────────────────────────────────────────

def test_a_request_without_a_key_is_not_a_refused_key(monkeypatch):
    monkeypatch.setattr(C, "resolve_caller", lambda key: None)
    C.user_key_failures.clear()
    ip = "10.9.8.7"
    for _ in range(80):
        assert C.access_refusal(_request(ip=ip))[0] == 401
    assert C.user_key_failures.blocked(ip) is False
    for _ in range(50):
        assert C.access_refusal(_request(headers=[(b"x-api-key", b"lrk_wrong")], ip=ip))[0] == 401
    assert C.user_key_failures.blocked(ip) is True
    C.user_key_failures.clear()


class _Failing:
    """An engine whose every connection raises `exc`."""

    def __init__(self, exc):
        self.exc = exc

    def begin(self):
        raise self.exc

    connect = begin


class _UndefinedColumn(Exception):
    sqlstate = "42703"


def test_a_key_lookup_that_fails_refuses_the_key_and_is_not_kept(monkeypatch):
    key = "lrk_" + "L" * 43
    C.forget_access_cache()
    monkeypatch.setattr(C, "engine", _Failing(ConnectionError("server closed the connection")))
    fallback: list = []
    monkeypatch.setattr(C, "_resolve_caller_without_flag",
                        lambda digest: fallback.append(digest) or C.Caller("user", "usk-x", "X"))
    assert C.resolve_caller(key) is None
    assert fallback == [], "a passing failure never opens the key without its flags"
    assert C.hash_user_key(key) not in C._user_keys, "the refusal is not kept"
    # An older schema (no `read_only` column yet) still opens the key as it did.
    monkeypatch.setattr(C, "engine", _Failing(_UndefinedColumn("column read_only does not exist")))
    monkeypatch.setattr(C, "_extras_of", lambda uid: ((), False))
    assert C.resolve_caller(key) == C.Caller("user", "usk-x", "X")
    C.forget_access_cache()


def test_flags_that_cannot_be_read_refuse_the_key(monkeypatch):
    monkeypatch.setattr(C, "engine", _Failing(TimeoutError("statement timeout")))
    with pytest.raises(TimeoutError):
        C._extras_of("usk-guest")
    monkeypatch.setattr(C, "engine", _Failing(_UndefinedColumn("column guest does not exist")))
    monkeypatch.setattr(C, "_previews_of", lambda uid: ())
    assert C._extras_of("usk-guest") == ((), False)


# ── What a key spends ────────────────────────────────────────────────────────────────

def test_a_guest_key_names_a_review_to_ask_the_assistant():
    req = _request(path="/ask/stream/filtered", method="POST")
    req.state.caller = C.Caller("user", "usk-guest", "Rita", guest=True)
    payload = AS.StreamAskIn(question="what works?")
    with pytest.raises(HTTPException) as e:
        asyncio.run(AS.ask_stream_filtered(payload, req))
    assert e.value.status_code == 403 and "invitation" in e.value.detail


def test_a_user_key_subscribes_only_its_own_address(monkeypatch):
    user = _request()
    user.state.caller = C.Caller("user", "usk-u", "Uma")
    monkeypatch.setattr(AL, "_key_email", lambda uid: None)
    assert "email" in AL.alert_address_refusal(user, "uma@example.org")
    monkeypatch.setattr(AL, "_key_email", lambda uid: "uma@example.org")
    assert AL.alert_address_refusal(user, " Uma@Example.org ") is None
    assert AL.alert_address_refusal(user, "someone@example.org")
    master = _request()
    master.state.caller = C.MASTER_CALLER
    assert AL.alert_address_refusal(master, "someone@example.org") is None


# ── The full-text download stays on public addresses ─────────────────────────────────

def test_private_loopback_link_local_and_metadata_addresses_are_refused():
    for url in ("http://127.0.0.1/x.pdf", "http://169.254.169.254/latest/meta-data/",
                "http://10.0.0.5/a", "http://192.168.1.1/", "http://172.16.0.1/", "http://[::1]/",
                "http://[::ffff:127.0.0.1]/", "http://100.64.0.1/", "http://0.0.0.0/", "http://localhost:8000/",
                "ftp://example.org/a.pdf", "file:///etc/passwd", "http:///nohost"):
        assert P.fulltext_url_refused(url) is True, url
    assert P.fulltext_url_refused("https://93.184.215.14/paper.pdf") is False


class _Hop:
    def __init__(self, status=200, location=None):
        self.status_code = status
        self.headers = {"location": location} if location else {"content-type": "text/html"}
        self.closed = False
        self.encoding = "utf-8"

    def iter_content(self, chunk_size=1):
        yield b"<p>landing</p>"

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def test_every_redirect_is_checked_before_it_is_followed(monkeypatch):
    calls: list = []
    answers = {"https://93.184.215.14/paper.pdf": _Hop(302, "http://169.254.169.254/latest/meta-data/")}

    def _get(url, **kw):
        calls.append((url, kw.get("allow_redirects")))
        return answers[url]
    monkeypatch.setattr(requests, "get", _get)
    assert P._extract_pdf_text_ft("https://93.184.215.14/paper.pdf") is None
    assert calls == [("https://93.184.215.14/paper.pdf", False)], "the internal hop is never requested"
    assert answers["https://93.184.215.14/paper.pdf"].closed
    # A relative redirect to a public host is followed, by hand.
    calls.clear()
    answers.update({"https://93.184.215.14/a": _Hop(301, "/b"), "https://93.184.215.14/b": _Hop(200)})
    P._extract_pdf_text_ft("https://93.184.215.14/a")
    assert [u for u, _ in calls] == ["https://93.184.215.14/a", "https://93.184.215.14/b"]
    assert all(follow is False for _, follow in calls)
    # A loop ends after FULLTEXT_MAX_REDIRECTS hops.
    calls.clear()
    answers["https://93.184.215.14/loop"] = _Hop(302, "/loop")
    assert P._extract_pdf_text_ft("https://93.184.215.14/loop") is None
    assert len(calls) == P.FULLTEXT_MAX_REDIRECTS + 1


# ── The CSV exports of the variables of interest ─────────────────────────────────────

def _cells(resp) -> list[list[str]]:
    return list(csv.reader(io.StringIO(resp.body.decode("utf-8").lstrip("\ufeff"))))


def test_the_variables_exports_write_no_formula(monkeypatch):
    monkeypatch.setattr(VI, "_get_user_scenario_or_404", lambda sid: {"id": sid})
    monkeypatch.setattr(VI, "variables_of_interest", lambda sid, lang="en": {"variables": [{
        "key": "=cmd()", "name": "+name", "family": "-fam", "source": "@src", "cost": "free", "type": "range",
        "n_with_value": 3, "denominator": 9, "denominator_of": "relevant", "n_values": 1,
        "values": [{"label": "-5 to 10", "n": 3}], "unmapped": False}]})
    row = _cells(VI.export_variables_of_interest("s1"))[1]
    assert row[:4] == ["'=cmd()", "'+name", "'-fam", "'@src"] and row[10] == "'-5 to 10=3"
    monkeypatch.setattr(VI, "crosstab", lambda sid, rows, cols, lang: {
        "complete": True, "cells": [{"row": "a", "col": "b", "n": 2}],
        "rows": [{"value": "a", "label": "=HYPERLINK(\"x\")", "n": 2}],
        "cols": [{"value": "b", "label": "@b", "n": 2}],
        "n_both": 2, "n_rows_only": 0, "n_cols_only": 0, "pairs_observed": 1, "cells_shown": 1,
        "threshold": 0.3})
    cells = _cells(VI.export_variables_crosstab("s1", rows="r", cols="c"))
    assert cells[0][1] == "'@b" and cells[1][0] == "'=HYPERLINK(\"x\")" and cells[1][1] == "2"
