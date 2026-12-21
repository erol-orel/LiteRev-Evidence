"""The owner hands chat roles to an open model served at the university, and nothing else moves.

Asked for on 16 December 2026: "use open-source free models", on Hactar, the university's LLM
node. LLM_LOCAL_ROLES (the panel, off by default) hands the passes over the articles, the
assistant or every chat role to the OpenAI-compatible server LOCAL_LLM_BASE_URL names. The call
sites do not change: the metered client sends their requests there, shaped for an open server,
records them at $0 under `local/<model>`, and sends a request the node could not answer to the
role's own provider, unless LOCAL_LLM_FALLBACK is off. A failure of the node never pauses
OpenAI, and its key is masked like the others. No network call: fake clients answer.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import llm_usage
import local_provider as lp
import runtime_settings as RS
from claude_fakes import FakeAsyncOpenAI, FakeOpenAI

URL = "https://llm.example.org/v1"
LOCAL = "local/gpt-oss-120b"


@pytest.fixture()
def local(monkeypatch):
    """A local server named for every chat role, the bulk role handed to it, a fake client for
    it and for OpenAI, no ceiling, no brake, no database."""
    for var in ("LLM_MODEL_BULK", "LLM_MODEL_WRITE", "LLM_MODEL_CHAT", "LLM_PRICES_JSON", "LOCAL_LLM_API_KEY",
                "LOCAL_LLM_MODEL_BULK", "LOCAL_LLM_MODEL_WRITE", "LOCAL_LLM_MODEL_CHAT", "LOCAL_LLM_FALLBACK",
                "LOCAL_LLM_JSON", "LOCAL_LLM_REASONING_EFFORT", "LOCAL_LLM_HEADROOM_TOKENS", "LLM_PROVIDER"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", URL)
    monkeypatch.setenv("LOCAL_LLM_MODEL", "gpt-oss-120b")
    monkeypatch.setenv("OPENAI_ENABLED", "1")
    monkeypatch.setattr(llm_usage, "local_roles", lambda: ("bulk",))
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "openai")
    monkeypatch.setattr(llm_usage, "openai_paused", lambda: False)
    monkeypatch.setattr(llm_usage, "daily_cost_budget_usd", lambda: 0.0)
    monkeypatch.setattr(llm_usage, "daily_token_budget", lambda: 0)
    monkeypatch.setattr(llm_usage, "_engine", None)
    monkeypatch.setattr(llm_usage, "flex_background", lambda: False)
    monkeypatch.setattr(lp, "_down_until", [0.0])
    recorded: list[tuple] = []
    monkeypatch.setattr(llm_usage, "record", lambda purpose, model, usage: recorded.append((purpose, model)) or 0)
    node, anode = FakeOpenAI(), FakeAsyncOpenAI()
    monkeypatch.setattr(lp, "_client", lambda asynchronous, max_retries: anode if asynchronous else node)
    return SimpleNamespace(node=node, anode=anode, recorded=recorded)


def _ask(client, role="bulk", **kw):
    return client.chat.completions.create(
        model=llm_usage.model_for(role), max_completion_tokens=300, temperature=0, seed=42,
        response_format={"type": "json_schema", "json_schema": {"name": "x", "schema": {}}},
        messages=[{"role": "user", "content": "U"}], **kw)


class APIConnectionError(Exception):
    """Named like the SDK's: `local_provider.category_of` reads the class name."""


# ── The route ────────────────────────────────────────────────────────────────

def test_the_panel_hands_a_role_to_the_local_model_only_when_the_server_names_one(local, monkeypatch):
    assert llm_usage.model_for("bulk") == LOCAL
    assert llm_usage.model_for("write") == "gpt-5.6-luna", "a role not handed over stays on its provider"
    assert llm_usage.model_for("embedding") == "text-embedding-3-small", "embeddings never move"
    monkeypatch.setenv("LOCAL_LLM_MODEL_BULK", "qwen3-30b-a3b")
    assert llm_usage.model_for("bulk") == "local/qwen3-30b-a3b", "a model per role"
    monkeypatch.delenv("LOCAL_LLM_BASE_URL")
    assert llm_usage.model_for("bulk") == "gpt-5.6-luna", "no server named: the provider in force"
    monkeypatch.setattr(llm_usage, "local_roles", lambda: ())
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", URL)
    assert llm_usage.model_for("bulk") == "gpt-5.6-luna", "off: nothing goes there"


def test_the_setting_reads_its_choices_and_refuses_a_server_the_server_does_not_name(monkeypatch):
    assert llm_usage.LOCAL_ROLE_SETS["bulk_chat"] == ("bulk", "chat")
    assert set(llm_usage.LOCAL_ROLE_SETS) == set(RS.LOCAL_ROLE_CHOICES)
    ready = RS.SETTINGS["LLM_LOCAL_ROLES"].requires
    for var in ("LOCAL_LLM_BASE_URL", "LOCAL_LLM_MODEL", "LOCAL_LLM_MODEL_BULK", "LOCAL_LLM_MODEL_CHAT",
                "LOCAL_LLM_MODEL_WRITE"):
        monkeypatch.delenv(var, raising=False)
    assert ready("off") is None
    assert "LOCAL_LLM_BASE_URL" in ready("bulk")
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", URL)
    assert "LOCAL_LLM_MODEL" in ready("bulk")
    monkeypatch.setenv("LOCAL_LLM_MODEL_BULK", "gpt-oss-20b")
    assert ready("bulk") is None
    assert "write" in ready("all") and "chat" in ready("all")


def test_a_local_call_costs_nothing_and_is_recorded_under_its_name(local):
    assert llm_usage.cost_usd(LOCAL, 1_000_000, 1_000_000) == 0.0
    assert llm_usage.provider_of(LOCAL) == "local"
    assert llm_usage.call_settings(LOCAL)["provider"] == "local"
    assert llm_usage.answers_reproducible(LOCAL) is False
    openai = llm_usage.instrument(FakeOpenAI(), "pico", background=True)
    _ask(openai)
    assert openai.chat_calls == []
    assert len(local.node.chat_calls) == 1
    assert local.recorded == [("pico:chat", LOCAL)]


def test_the_request_is_shaped_for_an_open_server(local, monkeypatch):
    openai = FakeOpenAI()
    llm_usage.instrument(openai, "pico", background=True)
    _ask(openai, reasoning_effort="high", service_tier="flex", store=False)
    sent = local.node.chat_calls[0]
    assert sent["model"] == "gpt-oss-120b", "the server's own name, without the prefix"
    assert "max_completion_tokens" not in sent and sent["max_tokens"] == 300 + lp.DEFAULT_HEADROOM_TOKENS
    for gone in ("service_tier", "store", "reasoning_effort"):
        assert gone not in sent
    assert sent["response_format"]["type"] == "json_schema", "a schema is kept by default"
    assert sent["temperature"] == 0 and sent["seed"] == 42, "an open server takes them"
    assert openai.chat_calls == [], "nothing went to OpenAI"
    monkeypatch.setenv("LOCAL_LLM_JSON", "object")
    monkeypatch.setenv("LOCAL_LLM_REASONING_EFFORT", "low")
    shaped = lp.shape({"model": LOCAL, "response_format": {"type": "json_schema"}, "reasoning_effort": "high"})
    assert shaped["response_format"] == {"type": "json_object"} and shaped["reasoning_effort"] == "low"


def test_a_node_that_does_not_answer_sends_the_call_to_the_roles_provider(local, monkeypatch):
    def unreachable(**kwargs):
        raise APIConnectionError("Connection error.")
    local.node.chat.completions.create = unreachable
    openai = FakeOpenAI()
    llm_usage.instrument(openai, "pico", background=True)
    resp = _ask(openai)
    assert resp.choices[0].message.content == '{"ok": true}'
    assert [c["model"] for c in openai.chat_calls] == ["gpt-5.6-luna"]
    assert local.recorded == [("pico:chat", "gpt-5.6-luna")], "billed where it was answered"
    assert lp.down() and lp.last_failure()["category"] == "connection"
    # The next call goes to OpenAI straight away, without waiting on the node again.
    calls = []
    local.node.chat.completions.create = lambda **kw: calls.append(kw)
    _ask(openai)
    assert calls == [] and len(openai.chat_calls) == 2


def test_without_the_fallback_a_call_fails_and_never_leaves_the_university(local, monkeypatch):
    monkeypatch.setenv("LOCAL_LLM_FALLBACK", "off")

    def unreachable(**kwargs):
        raise APIConnectionError("Connection error.")
    local.node.chat.completions.create = unreachable
    openai = FakeOpenAI()
    llm_usage.instrument(openai, "pico")
    with pytest.raises(llm_usage.LLMProviderError) as caught:
        _ask(openai)
    assert caught.value.provider == "local" and caught.value.category == "connection"
    assert llm_usage.is_transient_llm_error(caught.value), "never charged to the article"
    assert openai.chat_calls == []


def test_a_write_or_chat_call_falls_back_to_its_own_model_not_the_bulk_one(local, monkeypatch):
    """One LOCAL_LLM_MODEL serves every role, so the name alone cannot tell a brief from an
    extraction: the fallback reads the role the model was resolved for (audit, December 2026)."""
    monkeypatch.setattr(llm_usage, "local_roles", lambda: ("bulk", "write", "chat"))
    monkeypatch.setenv("LLM_MODEL_BULK", "bulk-model")
    monkeypatch.setenv("LLM_MODEL_WRITE", "write-model")
    monkeypatch.setenv("LLM_MODEL_CHAT", "chat-model")

    def unreachable(**kwargs):
        raise APIConnectionError("Connection error.")
    local.node.chat.completions.create = unreachable
    openai = FakeOpenAI()
    llm_usage.instrument(openai, "evidence_brief")
    for role in ("write", "chat", "bulk"):
        assert llm_usage.model_for(role) == LOCAL, "the same local name for every role"
        _ask(openai, role)
    assert [c["model"] for c in openai.chat_calls] == ["write-model", "chat-model", "bulk-model"]
    # A name that lost its role (a plain string) shared by several roles goes to the dearest.
    assert llm_usage.local_role_of(str(LOCAL)) == "write"
    assert llm_usage.local_role_of(llm_usage.model_for("bulk")) == "bulk"


def test_a_local_role_without_a_server_never_leaves_the_university_when_the_fallback_is_off(local, monkeypatch):
    monkeypatch.delenv("LOCAL_LLM_BASE_URL")
    assert llm_usage.model_for("bulk") == "gpt-5.6-luna", "fallback on: the provider in force"
    monkeypatch.setenv("LOCAL_LLM_FALLBACK", "off")
    assert llm_usage.model_for("bulk") == "local/" + llm_usage.LOCAL_MODEL_UNSET
    openai = FakeOpenAI()
    llm_usage.instrument(openai, "pico")
    with pytest.raises(llm_usage.LLMProviderError) as caught:
        _ask(openai)
    assert caught.value.provider == "local" and caught.value.category == "configuration"
    assert openai.chat_calls == [] and local.node.chat_calls == []


def test_a_malformed_request_is_not_sent_elsewhere_but_a_prompt_too_long_is(local):
    class BadRequestError(Exception):
        status_code = 400
    openai = FakeOpenAI()
    llm_usage.instrument(openai, "extraction")

    def refuses(**kwargs):
        raise BadRequestError("invalid 'messages'")
    local.node.chat.completions.create = refuses
    with pytest.raises(llm_usage.LLMProviderError) as caught:
        _ask(openai)
    assert caught.value.category == "bad_request" and not lp.down()
    assert openai.chat_calls == []

    def too_long(**kwargs):
        raise BadRequestError("This model's maximum context length is 32768 tokens")
    local.node.chat.completions.create = too_long
    _ask(openai)
    assert [c["model"] for c in openai.chat_calls] == ["gpt-5.6-luna"]
    assert not lp.down(), "a long prompt says nothing of the node's health"


def test_the_async_client_takes_the_same_route(local):
    openai = FakeAsyncOpenAI()
    llm_usage.instrument_async(openai, "assistant")
    asyncio.run(_ask(openai))
    assert len(local.anode.chat_calls) == 1 and openai.chat_calls == []
    assert local.recorded == [("assistant:chat", LOCAL)]


# ── What a failure of the node must not touch ────────────────────────────────

def test_a_refusal_by_the_node_never_pauses_openai(local, monkeypatch):
    pytest.importorskip("fastapi")
    from api import core as C
    touched = []
    for name in ("_pause_openai_account", "_pause_openai_role", "_pause_claude_roles", "_trip_openai_cooldown",
                 "_pause_openai_roles"):
        monkeypatch.setattr(C, name, lambda *a, _n=name, **k: touched.append(_n))
    for category in ("key", "configuration", "quota", "connection"):
        C._pause_after_llm_error(llm_usage.LLMProviderError("refused", category=category, provider="local"))
    assert touched == []


def test_an_openai_outage_does_not_hold_the_roles_the_node_answers(local, monkeypatch):
    pytest.importorskip("fastapi")
    from api import core as C
    held = []
    monkeypatch.setattr(C, "_trip_openai_cooldown", lambda *a, **k: held.append("all"))
    monkeypatch.setattr(C, "_pause_openai_roles", lambda roles, *a, **k: held.append(tuple(roles)))
    C._pause_openai_account(60, "quota")
    assert held == [("embedding", "write", "chat")]


def test_the_key_is_masked_and_the_panel_sees_the_host_only(local, monkeypatch):
    pytest.importorskip("fastapi")
    from api import core as C
    key = "loc-" + "k" * 40
    monkeypatch.setenv("LOCAL_LLM_API_KEY", key)
    assert key not in C.redact_keys(f"401 Unauthorized: bad key {key}")
    error = lp._error(type("AuthenticationError", (Exception,), {"status_code": 401})(f"key {key}"))
    assert key not in str(error) and error.category == "key"
    status = lp.status()
    assert status["host"] == "llm.example.org" and status["has_key"] is True
    assert key not in repr(status) and "/v1" not in repr(status)
