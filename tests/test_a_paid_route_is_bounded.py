"""A route that pays a model call, or holds the server for seconds, is bounded before it spends.

Audit of 28 October 2026, work package 3 (a ceiling on paid work). Beside the global
ceiling (test_rate_limit_global.py), each paid or heavy route checks its input and its
scenario before any model call, says only a fixed code when the model fails, and sits on
the expensive rate limit:

- the two streaming routes took a bare dict: the question went whole into the chat prompt
  and `top_k` was clamped by hand (A11-15, A7-01); they called the embedding before
  checking the scenario (A7-06); `/ask` answered 500 to a non-numeric year (A11-25);
- the four assistant routes echoed the provider's error text (A11-24, A7-04);
- `/sources/health` fired seven outbound requests under the server's keys for anyone, with
  an unbounded timeout (A2-07, A11-08);
- the exports sat on the general limit while the concept-graph read, now a cache read,
  still sat on the expensive one (A11-20, A5-33); `max_per_source` was unbounded (A2-19);
- the open POST routes that call the model must stay on the expensive limit (A10-44).
"""
import inspect

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
import llm_usage  # noqa: E402
from api import assistant  # noqa: E402
from api.core import EXPENSIVE_PATHS, _EXPENSIVE_PATTERNS  # noqa: E402

SID = "usr-paid-route-test"
KEY = {"X-API-Key": "test-write-key"}
LONG_QUESTION = "avian influenza " * 200          # 3,200 characters


def _client():
    from fastapi.testclient import TestClient
    return TestClient(main.app)


class _NeverBuilt:
    """A model client that must not be constructed: the request has to be refused first."""
    def __init__(self, *a, **k):
        raise AssertionError("a model client was built before the request was validated")


@pytest.fixture()
def no_model(monkeypatch):
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _NeverBuilt)
    monkeypatch.setattr(llm_usage, "MeteredAsyncOpenAI", _NeverBuilt)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")


@pytest.fixture()
def scenario(db_conn):
    try:
        with main.engine.connect():
            pass
    except Exception:                                        # noqa: BLE001
        pytest.skip("main.engine cannot reach the database")
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Paid route', 'avian influenza', 'boolean', '{}')", (SID,))
        db_conn.commit()
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        db_conn.commit()


# ── The streaming routes state their contract, and refuse before spending ────

@pytest.mark.parametrize("path", ["/ask/stream", "/ask/stream/filtered"])
def test_an_over_long_question_is_refused_before_any_model_call(no_model, path):
    c = _client()
    assert c.post(path, json={"question": LONG_QUESTION}).status_code == 422
    assert c.post(path, json={"question": "hi"}).status_code == 422          # under min_length
    assert c.post(path, json={}).status_code == 422
    for bad in (0, 41, -1, "many"):
        assert c.post(path, json={"question": "avian influenza in cats", "top_k": bad}).status_code == 422, bad


@pytest.mark.parametrize("path", ["/ask/stream", "/ask/stream/filtered"])
def test_an_unknown_scenario_is_a_404_before_the_embedding(no_model, path):
    r = _client().post(path, json={"question": "avian influenza in cats", "scenario_id": "usr-nobody-here"})
    assert r.status_code == 404, (r.status_code, r.text[:200])


def test_a_non_numeric_year_in_the_filters_is_a_422_not_a_500(no_model):
    r = _client().post("/ask", json={"question": "avian influenza in cats", "filters": {"year_min": "abc"}})
    assert r.status_code == 422, (r.status_code, r.text[:200])
    assert "year_min" in r.json()["detail"]


def test_the_four_assistant_routes_share_one_body_contract():
    """`AskIn` bounds the question; the streaming routes take a model derived from it,
    not a bare dict with its own hand-written clamps."""
    import typing
    for fn in (assistant.ask_stream, assistant.ask_stream_filtered):
        # `from __future__ import annotations`: the hint is a string until resolved.
        assert typing.get_type_hints(fn)["payload"] is assistant.StreamAskIn, fn.__name__
    assert issubclass(assistant.StreamAskIn, assistant.AskIn)


# ── A failed model call says a fixed code, never the provider's text ─────────

def test_the_error_payload_is_a_fixed_code_without_the_provider_text():
    marker = "org-SECRET request id req_abc123"
    out = assistant._error_payload(RuntimeError(f"invalid api key for {marker}"))
    assert out == {"error": "model_unavailable"}
    blocked = llm_usage.LLMCallBlocked(f"daily LLM budget reached (12345/10000 tokens today) {marker}")
    assert assistant._error_payload(blocked) == {"error": "budget_exhausted"}
    off = llm_usage.LLMCallBlocked("OpenAI calls are disabled (OPENAI_ENABLED=0)")
    assert assistant._error_payload(off) == {"error": "llm_disabled"}
    for e in (RuntimeError(marker), blocked):
        for lang in ("fr", "en", None):
            text = assistant._error_text(e, lang)
            assert marker not in text and "SECRET" not in text
            assert text.strip()


def test_no_assistant_route_puts_the_exception_text_in_its_answer():
    for fn in (assistant.ask_assistant, assistant.ask_stream, assistant.ask_stream_filtered,
               assistant.user_scenario_rag_assistant):
        src = inspect.getsource(fn)
        assert "{str(e)}" not in src, fn.__name__
        assert "'error': str(e)" not in src and '"error": str(e)' not in src, fn.__name__
        assert "_error_payload" in src or "_error_text" in src, fn.__name__


def test_a_streamed_model_failure_is_the_fixed_code(scenario, monkeypatch):
    """End to end on `/ask/stream`: the embedding answers, the chat call fails with a
    message carrying a marker, and the client reads the code, not the marker."""
    marker = "org-SECRET-7"

    class _Embeddings:
        def create(self, **kw):
            return type("R", (), {"data": [type("D", (), {"embedding": [0.01] * 3})()]})()

    class _Sync:
        def __init__(self, *a, **k):
            self.embeddings = _Embeddings()

    class _Completions:
        async def create(self, **kw):
            raise RuntimeError(f"the provider refused: {marker}")

    class _Async:
        def __init__(self, *a, **k):
            self.chat = type("C", (), {"completions": _Completions()})()

    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _Sync)
    monkeypatch.setattr(llm_usage, "MeteredAsyncOpenAI", _Async)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")

    # The retrieval is not under test (it needs pgvector): the database answers one
    # excerpt, so that the chat call is reached.
    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a, **k):
            return self

        def mappings(self):
            return self

        def all(self):
            return [{"content": "an excerpt", "title": "A paper", "year": 2024, "doi": None,
                     "authors": None, "doc_id": 1, "similarity": 0.9, "distance": 0.1}]
    monkeypatch.setattr(assistant, "engine", type("E", (), {"connect": lambda self: _Conn()})())
    body = _client().post("/ask/stream", json={"question": "avian influenza in cats"}).text
    assert "event: error" in body
    assert '"error": "model_unavailable"' in body.replace("\\", "")
    assert marker not in body
    assert "event: done" not in body


# ── /sources/health: a diagnostic, behind the key, with a bounded timeout ────

def test_the_sources_probe_asks_the_key_and_bounds_its_timeout(monkeypatch):
    c = _client()
    assert c.get("/sources/health").status_code == 401
    assert c.get("/sources/health?timeout=99999", headers=KEY).status_code == 422
    assert c.get("/sources/health?timeout=0", headers=KEY).status_code == 422
    # With the key and a sane timeout the probes run (here against a fake network).
    import requests

    class _R:
        status_code = 200
        text = "{}"

        @staticmethod
        def json():
            return {"esearchresult": {"count": "3"}, "meta": {"count": 3}, "message": {"total-results": 3},
                    "hitCount": 3, "header": {"numFound": 3}, "messages": [{"total": 3}], "totalCount": 3}
    monkeypatch.setattr(requests, "get", lambda *a, **k: _R())
    from api import sources as S
    monkeypatch.setattr(S, "_ncbi_get", lambda url, params, timeout=12, use_key=True: _R())
    r = c.get("/sources/health?timeout=5", headers=KEY)
    assert r.status_code == 200, r.text[:200]
    assert r.json()["reachable"] == r.json()["total"] >= 7


# ── The expensive list: what pays or holds the server is on it ───────────────

def _is_expensive(path: str) -> bool:
    return any(rx.match(path) for rx in _EXPENSIVE_PATTERNS)


def test_the_exports_are_expensive_and_the_concept_graph_read_is_not():
    for path in ("/user-scenarios/usr-1/articles/export", "/gesica/scenarios/usr-1/articles/export",
                 "/user-scenarios/usr-1/subset/export"):
        assert _is_expensive(path), path
    assert not _is_expensive("/user-scenarios/usr-1/concept-graph"), "a cache read on the paid limit"
    assert "/user-scenarios/{scenario_id}/concept-graph" not in EXPENSIVE_PATHS
    # The annotation pass stays behind the key, which is its own ceiling.
    assert not _is_expensive("/user-scenarios/usr-1/subset/preview")


def _guards(route) -> set[str]:
    names: set[str] = set()

    def walk(dep):
        for d in dep.dependencies:
            names.add(getattr(d.call, "__name__", str(d.call)))
            walk(d)
    walk(route.dependant)
    return {n for n in names if n.startswith("require_api_key")}


def test_every_open_post_that_calls_the_model_is_on_the_expensive_limit():
    """The thirteen open POST routes the audit counted: the ones that call the model must
    sit on the expensive limit, and a new one cannot slip off it (A10-44)."""
    from fastapi.routing import APIRoute
    paid_markers = ("MeteredOpenAI", "MeteredAsyncOpenAI", "json_completion",
                    "_generate_search_strategy", "_generate_scoring_question")
    off_the_list = []
    seen = 0
    for r in main.app.routes:
        if not isinstance(r, APIRoute) or "POST" not in r.methods or _guards(r):
            continue
        try:
            src = inspect.getsource(r.endpoint)
        except (OSError, TypeError):
            continue
        if not any(m in src for m in paid_markers):
            continue
        seen += 1
        if not _is_expensive(r.path):
            off_the_list.append(f"POST {r.path}")
    assert seen >= 5, "the walk found fewer paid open POST routes than the audit did"
    assert not off_the_list, off_the_list


def test_the_live_search_bounds_how_much_it_asks_each_source(scenario):
    c = _client()
    for bad in (0, 201, 5000):
        r = c.post(f"/user-scenarios/{SID}/search/live?max_per_source={bad}", headers=KEY)
        assert r.status_code == 422, (bad, r.status_code)
    assert c.post(f"/user-scenarios/{SID}/search/live?max_per_source=5000").status_code == 401
