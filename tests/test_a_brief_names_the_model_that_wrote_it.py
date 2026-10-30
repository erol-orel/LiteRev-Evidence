"""The evidence brief names the model that wrote it, and the effort it was sent at.

`_meta.model` is the field a paper takes as the record of what produced the brief, and the
report prints it. It was the model the setting named, read again after the answer, not the
model that answered: Claude Opus 5.5 is sent the server-side refusal fallback
(`fallbacks: "default"`), and on a policy decline the API answers the same request on another
model inside the same call, naming it in the answer's top-level `model`. Its effort was the
role's, not what the adapter sent. Both are now read off the answer (`llm_usage.provenance`),
for both providers, and the report says when a fallback wrote the brief. No network call, no
key: fake clients answer.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import claude_provider as cp
import llm_usage
import main
from claude_fakes import FakeClient, message
from conftest import patch_app

OPUS = "claude-opus-5-5"
FALLBACK = "claude-opus-4-8"
SNAPSHOT = "gpt-5.6-luna-2026-05-01"
BRIEF = {"executive_summary": "Vaccination reduces severe dengue.", "claims": []}


def _iteration(kind: str, model: str, input_tokens: int, output_tokens: int) -> SimpleNamespace:
    return SimpleNamespace(type=kind, model=model, input_tokens=input_tokens, output_tokens=output_tokens,
                           cache_read_input_tokens=0, cache_creation_input_tokens=0)


def _served_by_fallback(text: str = json.dumps(BRIEF)):
    """Opus 5.5 declined before any output; the model the API chose served the answer. The
    served-by signal is the `fallback_message` entry, and the top-level `model` names it."""
    return message(text, model=FALLBACK, input_tokens=900, output_tokens=400,
                   iterations=[_iteration("message", OPUS, 900, 0),
                               _iteration("fallback_message", FALLBACK, 900, 400)])


@pytest.fixture()
def calls(monkeypatch):
    """Calls are allowed and metered without a database; the Claude client is a fake that
    answers as a fallback did, the OpenAI one a fake that names its dated snapshot."""
    for var in ("LLM_CLAUDE_MODEL_BULK", "LLM_CLAUDE_MODEL_WRITE", "LLM_CLAUDE_MODEL_CHAT",
                "LLM_MODEL_BULK", "LLM_MODEL_WRITE", "LLM_MODEL_CHAT", "LLM_PRICES_JSON"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    monkeypatch.setenv("OPENAI_ENABLED", "1")
    monkeypatch.setattr(llm_usage, "openai_paused", lambda: False)
    monkeypatch.setattr(llm_usage, "daily_cost_budget_usd", lambda: 0.0)
    monkeypatch.setattr(llm_usage, "daily_token_budget", lambda: 0)
    monkeypatch.setattr(llm_usage, "_engine", None)
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "none")
    claude = FakeClient(reply=_served_by_fallback())
    monkeypatch.setattr(cp, "_make_client", claude.factory)
    openai_calls: list[dict] = []

    class _OpenAI:
        timeout = 300.0

        def __init__(self):
            def create(**kw):
                openai_calls.append(kw)
                return SimpleNamespace(
                    model=SNAPSHOT,
                    choices=[SimpleNamespace(index=0, finish_reason="stop",
                                             message=SimpleNamespace(role="assistant", content=json.dumps(BRIEF)))],
                    usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15))
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))
            self.embeddings = SimpleNamespace(create=lambda **kw: None)

    monkeypatch.setattr(llm_usage, "MeteredOpenAI",
                        lambda *a, purpose=None, **kw: llm_usage.instrument(_OpenAI(), purpose or "test"))
    return {"claude": claude, "openai": openai_calls}


# ── The adapter's answer says who served it and what it was sent ──────────────

def test_the_adapters_answer_names_the_served_model_the_fallback_and_what_was_sent(calls):
    resp = cp.create({"model": OPUS, "max_tokens": 700, "messages": [{"role": "user", "content": "Q"}]})
    assert resp.model == FALLBACK, "the top-level model of the answer: the model that produced it"
    assert resp.requested_model == OPUS and resp.fallback_from == OPUS
    assert resp.sent == {"effort": "medium", "thinking": "adaptive", "fallback": True}
    assert calls["claude"].requests[0]["output_config"]["effort"] == resp.sent["effort"], \
        "what the answer says was sent is what the request carried"

    calls["claude"].reply = message('{"a": 1}', model=OPUS)
    resp = cp.create({"model": OPUS, "max_tokens": 700, "messages": [{"role": "user", "content": "Q"}]})
    assert (resp.model, resp.fallback_from) == (OPUS, None), "no fallback_message entry: no fallback"
    # A fallback block without its usage entry is not the served-by signal, and a refusal on
    # the final answer means the whole chain declined: neither is a fallback that served.
    assert cp.fallback_served(message("x", model=OPUS)) is False
    assert cp.fallback_served(message("", model=FALLBACK, stop="refusal",
                                      iterations=[_iteration("fallback_message", FALLBACK, 1, 0)])) is False


# ── The provenance, for both providers ───────────────────────────────────────

def test_the_provenance_of_a_claude_answer_is_read_off_the_answer(calls):
    resp = cp.create({"model": OPUS, "max_tokens": 12000, "response_format": {"type": "json_object"},
                      "messages": [{"role": "user", "content": "Q"}]})
    said = llm_usage.provenance(resp, OPUS)
    assert said == {"model": FALLBACK, "provider": "anthropic", "reasoning_effort": "medium",
                    "thinking": "adaptive", "fallback_from": OPUS}
    # The effort is the one the adapter sent, not the role's table nor the panel's setting.
    resp.sent = {"effort": "high", "thinking": "adaptive", "fallback": True}
    assert llm_usage.provenance(resp, OPUS)["reasoning_effort"] == "high"
    resp.sent = {"effort": None, "thinking": "default", "fallback": False}
    assert llm_usage.provenance(resp, OPUS)["reasoning_effort"] == "model-default"


def test_the_provenance_of_an_openai_answer_names_its_snapshot_and_the_effort_sent(calls, monkeypatch):
    resp = SimpleNamespace(model=SNAPSHOT)
    assert llm_usage.provenance(resp, "gpt-5.6-luna") == {
        "model": SNAPSHOT, "provider": "openai", "reasoning_effort": "none"}
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "")
    assert llm_usage.provenance(resp, "gpt-5.6-luna")["reasoning_effort"] == "api-default", \
        "the setting `default` sends no effort"
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "medium")
    assert llm_usage.provenance(SimpleNamespace(model="gpt-4.1-2025-04-14"), "gpt-4.1")[
        "reasoning_effort"] == "api-default", "a model of the old shape is sent no effort at all"
    # An answer that names no model (a fake, a mock) leaves the model asked for.
    assert llm_usage.provenance(MagicMock(), "gpt-5.6-luna")["model"] == "gpt-5.6-luna"
    assert llm_usage.provenance(None, "gpt-5.6-luna")["model"] == "gpt-5.6-luna"
    assert "fallback_from" not in llm_usage.provenance(MagicMock(), "gpt-5.6-luna")


# ── The brief and its report ─────────────────────────────────────────────────

def _brief_inputs(monkeypatch):
    sample = [{"id": i, "title": f"Article {i}", "year": 2020, "study_design": "Cohort study",
               "abstract": "a", "has_pico": True, "pico_json": {"O": "cases"}} for i in range(1, 4)]
    patch_app(monkeypatch, "_get_above_threshold_articles", lambda sid, *a, **k: sample)
    patch_app(monkeypatch, "_get_scenario_name", lambda sid: "Dengue in Europe")
    patch_app(monkeypatch, "_get_scenario_threshold", lambda sid: 0.45)
    patch_app(monkeypatch, "corpus_digest", lambda sid, thr=None: {
        "n_articles": 3, "n_included": 0, "n_with_pico": 3, "n_with_fulltext": 0, "threshold": 0.45,
        "year_min": 2020, "year_max": 2020, "by_design": [], "by_country": [], "by_journal": [],
        "by_year": [], "concepts": {}, "complete": True})
    patch_app(monkeypatch, "extraction_digest", lambda sid, thr=None: {"complete": True, "n_extracted": 0,
                                                                       "n_relevant": 3})

    class _Result:
        def mappings(self): return self
        def first(self): return None

    class _Conn:
        def execute(self, *a, **k): return _Result()
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(main.engine, "begin", lambda: _Conn())


def test_a_brief_a_fallback_wrote_names_that_model_and_the_effort_sent(calls, monkeypatch):
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")
    _brief_inputs(monkeypatch)
    brief = main._generate_evidence_brief_llm("usr-x", force=True, lang="en")
    assert "error" not in brief, brief
    meta = brief["_meta"]
    assert meta["model"] == FALLBACK, "the model that wrote it, not the one the setting names"
    assert meta["fallback_from"] == OPUS
    assert (meta["provider"], meta["reasoning_effort"], meta["thinking"]) == ("anthropic", "medium", "adaptive")
    assert calls["openai"] == [], "nothing went to OpenAI"

    from api.report import build_report
    md = build_report(brief, {"n_articles": 3, "complete": True}, None, None, {}, "S", None, 0.45,
                      lang="en")["markdown"]
    assert f"writing model `{FALLBACK}` (in place of `{OPUS}`, which declined the request)" in md
    assert "reasoning effort `medium`" in md
    md_fr = build_report(brief, {"n_articles": 3, "complete": True}, None, None, {}, "S", None, 0.45,
                         lang="fr")["markdown"]
    assert f"`{FALLBACK}` (à la place de `{OPUS}`" in md_fr


def test_a_brief_claude_wrote_without_a_fallback_or_openai_wrote_says_so_plainly(calls, monkeypatch):
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")
    calls["claude"].reply = message(json.dumps(BRIEF), model=OPUS)
    _brief_inputs(monkeypatch)
    meta = main._generate_evidence_brief_llm("usr-x", force=True, lang="en")["_meta"]
    assert (meta["model"], meta["reasoning_effort"]) == (OPUS, "medium") and "fallback_from" not in meta

    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "openai")
    meta = main._generate_evidence_brief_llm("usr-x", force=True, lang="en")["_meta"]
    assert meta["model"] == SNAPSHOT, "OpenAI's answer names the snapshot that served it"
    assert (meta["provider"], meta["reasoning_effort"]) == ("openai", "none")
    assert "thinking" not in meta and "fallback_from" not in meta
    assert calls["openai"][-1]["model"] == "gpt-5.6-luna"

    from api.report import build_report
    md = build_report({**BRIEF, "_meta": meta}, {"n_articles": 3, "complete": True}, None, None, {}, "S",
                      None, 0.45, lang="en")["markdown"]
    assert f"writing model `{SNAPSHOT}`, reasoning effort `none`" in md and "in place of" not in md


def test_the_shorter_retry_goes_to_the_model_the_generation_asked_first(calls, monkeypatch):
    """The model is read once per generation: a switch of provider between a cut answer and its
    shorter retry no longer sends the retry to the other provider, and the provenance names a
    model this generation asked for."""
    import api.evidence as evidence

    asked: list[str] = []

    def model_for(role):
        # The provider switched to OpenAI right after the generation read its model.
        if role == "write":
            asked.append(role)
            return OPUS if len(asked) == 1 else "gpt-5.6-luna"
        return llm_usage.model_for(role)
    monkeypatch.setattr(evidence, "_model", model_for)
    calls["claude"].reply = message('{"executive_summary": "cut', model=OPUS, stop="max_tokens")
    _brief_inputs(monkeypatch)
    out = main._generate_evidence_brief_llm("usr-x", force=True, lang="en")
    assert len(calls["claude"].requests) == 2 and calls["openai"] == [], \
        "both attempts went to the model asked for first"
    assert "error" in out, "cut twice: an error, never a brief"
