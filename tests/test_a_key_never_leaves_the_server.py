"""A key never leaves the server: not in a response, not in a traceback, not in a public log.

Audit of 28 October 2026, work package 4. The keys of the metered sources travel in URLs
(OpenAlex, NCBI) or in headers, and an error from `requests` quotes the URL it was asked.
The redaction existed but had gaps, each closed and pinned here:

- `redact_keys` knew one key name; the NCBI, Semantic Scholar and CORE values, and the
  `api-key` field of an NCBI error body, went through untouched (A2-08);
- the live fetchers and the federation cut the error text at 200 characters BEFORE
  redacting, so a key placed first in the URL survived into the live panel (A2-02);
- the log filter sat on one logger and rewrote the message only: a traceback logged with
  `exc_info=True`, or a line from another logger, kept the value (A11-06, A4-09);
- `/health` named the server's configuration files and process internals to anyone
  (A4-11, A11-17); a non-ASCII `X-API-Key` was a 500 with a traceback (A11-16);
- `/sources/health` returned the provider's body verbatim (A2-08).
"""
import io
import json
import logging

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import core  # noqa: E402

KEY = {"X-API-Key": "test-write-key"}
SECRET = "nCbIsecretVALUE0123456789"


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:                                        # noqa: BLE001
        return False


# ── redact_keys: every metered key, in every form it travels ─────────────────

def test_the_three_other_metered_keys_are_redacted_wherever_they_appear(monkeypatch):
    for name in ("NCBI_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "CORE_API_KEY"):
        assert name in core.URL_KEY_SETTINGS, name
        monkeypatch.setenv(name, SECRET)
        out = core.redact_keys(f"429 for url: https://x/?term=flu&api_key={SECRET}&retmax=1 and header {SECRET}")
        assert SECRET not in out and "api_key=<redacted>" in out


def test_the_url_parameter_is_redacted_under_its_other_spellings():
    """CORE takes `apiKey=`, and a proxy may log `x-api-key=`; the value is unknown to the
    process in a test, so only the parameter form can catch it."""
    out = core.redact_keys("https://api.core.ac.uk/v3/search?apiKey=abcdef0123456789&q=flu "
                           "https://x/?x-api-key=0123456789abcdef&y=1")
    assert "abcdef0123456789" not in out and "0123456789abcdef" not in out
    assert "apiKey=<redacted>" in out and "x-api-key=<redacted>" in out


def test_an_api_key_field_of_a_provider_body_is_redacted_too():
    """NCBI answers a rate limit with a JSON body: `{"error": "...", "api-key": "<value>"}`."""
    body = '{"error":"API rate limit exceeded","api-key":"abcdef0123456789","count":"11","limit":"10"}'
    out = core.redact_keys(body)
    assert "abcdef0123456789" not in out and "<redacted>" in out
    assert "rate limit exceeded" in out


# ── the fetchers redact BEFORE they cut ──────────────────────────────────────

def test_a_live_fetcher_redacts_before_it_cuts_the_error(monkeypatch):
    import requests

    from api import sources as S
    key = "oaKEYfirstInTheUrl0123456789abcdefghijklmnopqrstuvwxyz"
    monkeypatch.setenv("OPENALEX_API_KEY", key)

    class _Resp:
        status_code = 403
        text = "{}"

        def raise_for_status(self):
            # The key first and a long tail, as requests would quote it: the 200-character
            # cut used to keep the key and drop the redaction's chance.
            raise requests.HTTPError(f"403 Client Error: Forbidden for url: https://api.openalex.org/works?"
                                     f"api_key={key}&search=" + "x" * 400)

        def json(self):
            return {}
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp())
    with pytest.raises(S.SourceFetchError) as e:
        S._live_fetch_openalex("avian influenza", 10)
    assert key not in str(e.value) and "api_key=<redacted>" in str(e.value)
    assert len(str(e.value)) <= 200


def test_every_live_fetcher_and_the_federation_redact_before_they_cut():
    """The order is the whole point: `redact_keys(...)[:200]`, never `str(...)[:200]`."""
    import inspect
    import re

    from api import sources as S
    for fn in (S._live_fetch_openalex, S._live_fetch_crossref, S._live_fetch_europepmc,
               S._live_fetch_preprints, S._federated_live_search):
        src = inspect.getsource(fn)
        assert not re.search(r"str\(_?\w+\)\[:200\]", src), fn.__name__
        assert "redact_keys(" in src, fn.__name__


def test_the_federation_stores_a_redacted_reason(monkeypatch):
    from api import sources as S
    key = "oaKEYinTheFederation0123456789abcdefghijklmnopqrstuvwxyz"
    monkeypatch.setenv("OPENALEX_API_KEY", key)

    def _refuse(query, max_results, **kw):
        raise S.SourceFetchError(f"403 Client Error for url: https://api.openalex.org/works?api_key={key}&q=" + "y" * 300)
    monkeypatch.setattr(S, "_live_fetch_openalex", _refuse)
    monkeypatch.setattr(S, "_live_fetch_pubmed", lambda *a, **k: ([], 0))
    for name in ("_live_fetch_crossref", "_live_fetch_europepmc", "_live_fetch_preprints"):
        monkeypatch.setattr(S, name, lambda *a, **k: [])
    _all, _queried, _counts, status = S._federated_live_search("avian influenza", 10)
    reasons = [v.get("error") for v in status.values() if v.get("error")]
    assert reasons, status
    assert all(key not in r for r in reasons), reasons
    assert any("api_key=<redacted>" in r for r in reasons), reasons
    assert all(len(r) <= 200 for r in reasons)


# ── the log: every logger, the traceback included ────────────────────────────

def test_a_traceback_through_another_logger_comes_out_redacted(monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", SECRET)
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        core.install_log_redaction()           # covers the handlers in place, this one included
        other = logging.getLogger("uvicorn.error.test")
        try:
            raise RuntimeError(f"403 for url: https://api.openalex.org/works?api_key={SECRET}")
        except RuntimeError:
            other.error(f"Exception in ASGI application {SECRET}", exc_info=True)
    finally:
        root.removeHandler(handler)
    out = buf.getvalue()
    assert "Traceback" in out and "RuntimeError" in out, out
    assert SECRET not in out, out
    assert "<redacted>" in out or "<OPENALEX_API_KEY>" in out


def test_the_redaction_is_installed_once_per_handler_and_again_at_startup():
    import inspect

    from api import schema_boot
    handler = logging.StreamHandler(io.StringIO())
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        core.install_log_redaction()
        core.install_log_redaction()
        assert sum(isinstance(f, core._RedactKeysFilter) for f in handler.filters) == 1
    finally:
        root.removeHandler(handler)
    # uvicorn's handlers exist only once the server runs: the startup event covers them.
    assert "install_log_redaction()" in inspect.getsource(schema_boot.startup_event)


# ── /health: a public pulse, the detail behind the key ───────────────────────

def test_the_anonymous_health_body_names_no_path_and_no_internals():
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    body = _client().get("/health").json()
    assert body["status"] == "ok" and body["database"] == "ok"
    assert set(body["schema"]) >= {"ok", "missing_tables", "ddl_failures"}
    assert isinstance(body["schema"]["ddl_failures"], int) and "details" not in body["schema"]
    for hidden in ("config", "process", "models", "llm_requests", "rate_limit"):
        assert hidden not in body, hidden
    assert set(body["lexical_search"]) <= {"engine", "ready", "choice"}
    raw = json.dumps(body)
    assert "/etc/" not in raw and "/opt/" not in raw
    # With the key, the operator reads the whole picture.
    full = _client().get("/health", headers=KEY).json()
    for shown in ("config", "process", "models", "llm_requests", "rate_limit", "lexical_search"):
        assert shown in full, shown
    assert full["process"]["uptime_s"] >= 0
    assert "ddl_failures" in full["lexical_search"]


def test_the_deploy_smoke_test_still_reads_what_it_needs_anonymously():
    """`scripts/check_health.py` runs on the server without a key: the public body has to
    satisfy it. A suite-bootstrapped database (CI: no pgvector, tables created by the
    fixtures as they go) may be degraded at this point: the verdict must then name that
    degradation from the public body alone, and nothing else."""
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    import os
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
    import check_health
    body = _client().get("/health").json()
    found = check_health.problems(body)
    if body["schema"]["ok"]:
        assert found == []
    else:
        assert len(found) == 1 and found[0].startswith("SCHEMA DEGRADED"), found
        assert "write key" in found[0]          # where the statements are, not the statements


def test_a_degraded_schema_shows_its_statements_with_the_key_only():
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    saved = list(main._SCHEMA_DDL_FAILURES)
    try:
        # In place: the list object is shared with api.system. One failure, ours, whatever
        # the boot recorded on this database.
        main._SCHEMA_DDL_FAILURES[:] = ["_ensure_x: ALTER TABLE nope ADD COLUMN y int"]
        anonymous = _client().get("/health").json()
        assert anonymous["schema"]["ok"] is False and anonymous["schema"]["ddl_failures"] == 1
        assert "details" not in anonymous["schema"]
        full = _client().get("/health", headers=KEY).json()
        assert full["schema"]["details"] == ["_ensure_x: ALTER TABLE nope ADD COLUMN y int"]
    finally:
        main._SCHEMA_DDL_FAILURES[:] = saved


# ── a wrong key is a 401, whatever bytes it carries ──────────────────────────

def test_a_non_ascii_key_header_is_a_401_not_a_500():
    from fastapi import HTTPException
    # The function: `compare_digest` on two str raised TypeError for a non-ASCII one.
    with pytest.raises(HTTPException) as e:
        core.require_api_key("clé-étrange")
    assert e.value.status_code == 401
    assert core.key_is_valid("clé-étrange") is False
    # Over HTTP, the header arrives as the latin-1 reading of its UTF-8 bytes: still 401.
    r = _client().post("/scenarios/usr-x/variables/generate",
                       headers={"X-API-Key": "clé-étrange".encode("utf-8")})
    assert r.status_code == 401, (r.status_code, r.text[:200])


# ── /sources/health never relays a provider body ─────────────────────────────

def test_the_sources_probe_reports_a_status_not_the_provider_text(monkeypatch):
    import requests

    from api import sources as S

    class _R:
        status_code = 429
        text = '{"error":"API rate limit exceeded","api-key":"PROVIDERBODYSECRET"}'

        @staticmethod
        def json():
            return {}
    monkeypatch.setattr(requests, "get", lambda *a, **k: _R())
    monkeypatch.setattr(S, "_ncbi_get", lambda url, params, timeout=12, use_key=True: _R())
    body = _client().get("/sources/health?timeout=5", headers=KEY).json()
    errors = [s["error"] for s in body["sources"] if s.get("error")]
    assert errors and all("PROVIDERBODYSECRET" not in e for e in errors), errors
    assert all("429" in e for e in errors), errors
