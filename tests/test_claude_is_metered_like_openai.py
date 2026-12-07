"""One meter, one ceiling, one brake, whichever provider answers.

When the owner switches the chat roles to Claude (LLM_PROVIDER, the admin panel), every Claude
call goes through llm_usage's metered client like an OpenAI call: refused first by the master
switch, the brake and the daily dollar ceiling, then recorded in llm_usage with its model, its
purpose and its tokens (cache reads and writes included), priced from the same table, and so is
a call that failed after Claude began to answer. An exhausted Claude credit takes the long
pause, with its own reason, on the roles Claude answers (never the OpenAI embeddings), and
nothing is ever sent to the other provider instead. No network call, no key: a fake client
answers.
"""
from __future__ import annotations

import asyncio
import time
import types

import pytest

import claude_provider as cp
import llm_usage
from claude_fakes import FakeAsyncClient, FakeAsyncOpenAI, FakeClient, FakeOpenAI, message

HAIKU, OPUS, SONNET = "claude-haiku-5-5", "claude-opus-5-5", "claude-sonnet-5-5"


@pytest.fixture()
def claude(monkeypatch):
    """The provider is Anthropic, a fake key is set, a fake Claude client answers, nothing is
    written to a database and no ceiling or brake holds: each test sets its own."""
    for var in ("LLM_CLAUDE_MODEL_BULK", "LLM_CLAUDE_MODEL_WRITE", "LLM_CLAUDE_MODEL_CHAT",
                "LLM_MODEL_BULK", "LLM_MODEL_WRITE", "LLM_MODEL_CHAT", "LLM_PRICES_JSON"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    monkeypatch.setenv("OPENAI_ENABLED", "1")
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")
    monkeypatch.setattr(llm_usage, "openai_paused", lambda: False)
    monkeypatch.setattr(llm_usage, "daily_cost_budget_usd", lambda: 0.0)
    monkeypatch.setattr(llm_usage, "daily_token_budget", lambda: 0)
    monkeypatch.setattr(llm_usage, "_engine", None)
    recorded: list[tuple] = []
    real_record = llm_usage.record

    def record(purpose, model, usage):
        recorded.append((purpose, model, usage))
        return real_record(purpose, model, usage)
    monkeypatch.setattr(llm_usage, "record", record)
    fake = FakeClient(reply=message('{"ok": true}', input_tokens=40, output_tokens=7, cache_read=500,
                                    cache_write=60))
    afake = FakeAsyncClient(reply=message("Bonjour", model=SONNET), pieces=["Bon", "jour"])
    monkeypatch.setattr(cp, "_make_client", fake.factory)
    monkeypatch.setattr(cp, "_make_async_client", afake.factory)
    with llm_usage._cost_lock:
        llm_usage._cost_cache.update(day=None, usd=0.0, checked_at=0.0, unrecorded=0.0)
    return {"sync": fake, "async": afake, "recorded": recorded}


def _ask(client, role="bulk", **kw):
    return client.chat.completions.create(
        model=llm_usage.model_for(role), max_tokens=300, temperature=0, seed=42,
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": "S"}, {"role": "user", "content": "U"}], **kw)


# ── The route ────────────────────────────────────────────────────────────────

def test_the_provider_decides_the_model_of_each_chat_role_and_never_the_embeddings(claude, monkeypatch):
    assert llm_usage.models_in_use() == {"bulk": HAIKU, "write": OPUS, "chat": SONNET,
                                         "embedding": "text-embedding-3-small"}
    monkeypatch.setenv("LLM_CLAUDE_MODEL_WRITE", "claude-opus-5")
    assert llm_usage.model_for("write") == "claude-opus-5", "overridable by environment"
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "openai")
    assert llm_usage.models_in_use() == {"bulk": "gpt-5.6-luna", "write": "gpt-5.6-luna",
                                         "chat": "gpt-5.6-luna", "embedding": "text-embedding-3-small"}
    assert llm_usage.models_by_provider()["embedding"] == {"openai": "text-embedding-3-small", "anthropic": None}
    assert llm_usage.request_policy()["provider"] == "openai"


def test_health_says_the_effort_each_claude_role_thinks_at(claude, monkeypatch):
    """Under Claude, /health said "high" and "sampling sent" while no temperature was sent: the
    effort and the sampling are said role by role. Since 30 October 2026 the panel's effort is
    each Claude role's from low to max, the bulk role held at high; at none, the role's own."""
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "none")
    assert llm_usage.request_policy()["reasoning_effort"] == {"bulk": "medium", "write": "medium", "chat": "low"}
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "max")
    assert llm_usage.request_policy()["reasoning_effort"] == {"bulk": "high", "write": "max", "chat": "max"}
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "high")
    policy = llm_usage.request_policy()
    assert policy["provider"] == "anthropic"
    assert policy["reasoning_effort"] == {"bulk": "high", "write": "high", "chat": "high"}
    assert policy["sampling_params"] == {"bulk": "dropped", "write": "dropped", "chat": "dropped"}
    assert policy["claude_thinking"] == {"bulk": "off", "write": "adaptive", "chat": "adaptive"}
    assert policy["openai_reasoning_effort"] == "high"
    # A role sent back to OpenAI by its override (the escape hatch) reads the panel's setting.
    monkeypatch.setenv("LLM_CLAUDE_MODEL_BULK", "gpt-5.6-luna")
    policy = llm_usage.request_policy()
    assert policy["reasoning_effort"]["bulk"] == "high" and policy["sampling_params"]["bulk"] == "stripped"
    assert "bulk" not in policy["claude_thinking"]
    # Under OpenAI, the policy reads as it always did.
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "openai")
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "none")
    policy = llm_usage.request_policy()
    assert (policy["reasoning_effort"], policy["sampling_params"]) == ("none", "sent")
    assert "claude_thinking" not in policy and "openai_reasoning_effort" not in policy


def test_only_a_reproducible_answer_may_be_remembered_as_unusable(monkeypatch):
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "none")
    assert llm_usage.answers_reproducible("gpt-5.6-luna") is True
    assert llm_usage.answers_reproducible("gpt-4.1-mini") is True
    for claude_model in (HAIKU, OPUS, SONNET):
        assert llm_usage.answers_reproducible(claude_model) is False, "no temperature, no seed sent"
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "medium")
    assert llm_usage.answers_reproducible("gpt-5.6-luna") is False, "a reasoning model loses its temperature"
    assert llm_usage.answers_reproducible("gpt-4.1-mini") is True


def test_a_claude_model_goes_to_claude_and_an_openai_model_to_openai(claude):
    openai = llm_usage.instrument(FakeOpenAI(timeout=90.0), "pico")
    resp = _ask(openai)
    assert openai.chat_calls == [], "nothing sent to OpenAI for a Claude model"
    assert resp.choices[0].message.content == '{"ok": true}'
    assert claude["sync"].requests[0]["model"] == HAIKU
    assert claude["sync"].timeouts == [90.0], "the OpenAI client's timeout is the Claude call's"
    # An OpenAI model under the Anthropic provider (LLM_CLAUDE_MODEL_BULK=gpt-..., the escape
    # hatch) is still OpenAI's; embeddings always are.
    openai.chat.completions.create(model="gpt-5.6-luna", max_tokens=10,
                                   messages=[{"role": "user", "content": "U"}])
    openai.embeddings.create(model=llm_usage.model_for("embedding"), input="x")
    assert len(openai.chat_calls) == 1 and len(openai.embedding_calls) == 1
    assert len(claude["sync"].requests) == 1


def test_the_openai_clients_sdk_retries_are_the_claude_calls(claude):
    """The extraction builds its OpenAI client with max_retries=0, and a call it routed to
    Claude was retried twice by the Anthropic SDK all the same (third review of Cost PR C): the
    client's retries reach the adapter, sync and async. A client that says none (a test double)
    leaves the adapter's MAX_RETRIES."""
    asked: list = []
    for fake in (claude["sync"], claude["async"]):
        fake.with_options = lambda _f=fake, **kw: asked.append(kw) or _f
    for retries in (0, 2):
        openai = FakeOpenAI(timeout=600.0)
        openai.max_retries = retries
        _ask(llm_usage.instrument(openai, "extraction"))
        aopenai = FakeAsyncOpenAI(timeout=600.0)
        aopenai.max_retries = retries
        asyncio.run(llm_usage.instrument_async(aopenai, "assistant").chat.completions.create(
            model=llm_usage.model_for("chat"), max_tokens=50, messages=[{"role": "user", "content": "U"}]))
    assert asked == [{"max_retries": 0}, {"max_retries": 0}, {"max_retries": 2}, {"max_retries": 2}]
    asked.clear()
    _ask(llm_usage.instrument(FakeOpenAI(), "pico"))
    assert asked == [], "nothing said, nothing changed: MAX_RETRIES"
    assert llm_usage._client_max_retries(types.SimpleNamespace(max_retries=True)) is None


def test_a_claude_answer_is_recorded_with_its_cache_tokens_and_priced_at_their_rates(claude):
    _ask(llm_usage.instrument(FakeOpenAI(), "pico"))
    purpose, model, usage = claude["recorded"][0]
    assert (purpose, model) == ("pico:chat", HAIKU)
    rows = llm_usage._usage_rows(model, usage)
    assert rows == [{"model": HAIKU, "prompt": 600, "completion": 7, "total": 607, "cache_read": 500,
                     "cache_write": 60}]
    # 40 uncached at $0.10, 500 read at $0.01, 60 written at $0.125, 7 out at $0.50, per million.
    expected = (40 * 0.10 + 500 * 0.01 + 60 * 0.125 + 7 * 0.50) / 1_000_000
    assert llm_usage.cost_usd(HAIKU, 600, 7, 607, 500, 60) == pytest.approx(expected)
    assert llm_usage.spend_today_usd() == pytest.approx(expected), "the ceiling counts it at once"


def test_a_fallback_turn_is_recorded_per_model(claude):
    iterations = [type("It", (), {"type": "message", "model": None, "input_tokens": 300, "output_tokens": 0,
                                  "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})(),
                  type("It", (), {"type": "fallback_message", "model": "claude-opus-5", "input_tokens": 300,
                                  "output_tokens": 100, "cache_read_input_tokens": 0,
                                  "cache_creation_input_tokens": 0})()]
    claude["sync"].reply = message("brief", model="claude-opus-5", iterations=iterations)
    _ask(llm_usage.instrument(FakeOpenAI(), "brief"), role="write")
    _, model, usage = claude["recorded"][0]
    rows = llm_usage._usage_rows(model, usage)
    assert [(r["model"], r["prompt"], r["completion"]) for r in rows] == [(OPUS, 300, 0), ("claude-opus-5", 300, 100)]


def test_the_async_stream_is_metered_when_it_ends(claude):
    client = llm_usage.instrument_async(FakeAsyncOpenAI(), "ask_stream")

    async def run():
        stream = await client.chat.completions.create(
            model=llm_usage.model_for("chat"), stream=True, max_tokens=1200, temperature=0.2,
            messages=[{"role": "system", "content": "S"}, {"role": "user", "content": "U"}])
        return [c async for c in stream]
    chunks = asyncio.run(run())
    assert "".join(c.choices[0].delta.content or "" for c in chunks if c.choices) == "Bonjour"
    purpose, model, usage = claude["recorded"][0]
    assert (purpose, model) == ("ask_stream:chat", SONNET) and usage.prompt_tokens == 100
    assert "temperature" not in claude["async"].requests[0]


def test_a_write_call_cut_mid_stream_is_metered_before_it_is_raised(claude):
    """Every write-role call is streamed by the adapter (its ceiling plus the thinking room): an
    overload after the stream opened left no row and nothing on the ceiling."""
    claude["sync"].fail_mid_stream = llm_usage.LLMProviderError(
        "Claude (claude-opus-5-5): server: overloaded_error", category="server")
    claude["sync"].snapshot = message("x" * 30_000, model=OPUS, input_tokens=40_000, output_tokens=1)
    with pytest.raises(llm_usage.LLMProviderError) as cut:
        _ask(llm_usage.instrument(FakeOpenAI(), "brief"), role="write")
    assert claude["sync"].methods == ["stream"]
    assert llm_usage.is_transient_llm_error(cut.value)
    purpose, model, usage = claude["recorded"][0]
    assert (purpose, model, usage.prompt_tokens, usage.completion_tokens) == ("brief:chat", OPUS, 40_000, 1)
    seen = (40_000 * 4.0 + 1 * 20.0) / 1e6
    unseen = (10_000 - 1) * 20.0 / 1e6                     # 30,000 characters at 3 per token
    assert llm_usage.spend_today_usd() == pytest.approx(seen + unseen), "the ceiling counts what it cost"


def test_a_stream_that_failed_before_any_answer_records_nothing(claude):
    claude["sync"].fail_mid_stream = llm_usage.LLMProviderError("Claude: server: overloaded", category="server")
    with pytest.raises(llm_usage.LLMProviderError):
        _ask(llm_usage.instrument(FakeOpenAI(), "brief"), role="write")
    assert claude["recorded"] == [] and llm_usage.spend_today_usd() == 0


def test_a_declined_json_call_is_metered_and_named(claude, monkeypatch):
    monkeypatch.setenv("LLM_CLAUDE_REFUSAL_RETRY_MODEL", "off")
    claude["sync"].reply = message("", stop="refusal", category="bio", input_tokens=700, output_tokens=0)
    with pytest.raises(llm_usage.LLMProviderDeclined) as refused:
        _ask(llm_usage.instrument(FakeOpenAI(), "pico"))
    assert "declined" in str(refused.value) and "bio" in str(refused.value), "never 'Expecting value'"
    purpose, model, usage = claude["recorded"][0]
    assert (purpose, model, usage.prompt_tokens) == ("pico:chat", HAIKU, 700)
    assert llm_usage.spend_today_usd() == pytest.approx(700 * 0.10 / 1e6)


def test_a_declined_bulk_call_is_asked_again_on_sonnet_and_both_are_metered(claude, monkeypatch):
    """Haiku 5.5 has no server-side refusal fallback: its refusal is asked once more on Sonnet
    5.5 (`llm_usage.claude_retry_after_refusal`). Declined there too, the second refusal is the
    one raised, and both are metered."""
    monkeypatch.delenv("LLM_CLAUDE_REFUSAL_RETRY_MODEL", raising=False)
    claude["sync"].reply = message("", stop="refusal", category="bio", input_tokens=700, output_tokens=0)
    with pytest.raises(llm_usage.LLMProviderDeclined):
        _ask(llm_usage.instrument(FakeOpenAI(), "pico"))
    assert [r[0] for r in claude["recorded"]] == ["pico:chat", "pico:chat"]
    assert [r[2].prompt_tokens for r in claude["recorded"]] == [700, 700]


def test_the_async_stream_cut_by_an_error_is_metered_too(claude):
    claude["async"].fail_mid_stream = llm_usage.LLMProviderError("Claude: server: overloaded", category="server")
    claude["async"].snapshot = message("y" * 300, model=SONNET, input_tokens=5_000, output_tokens=1)
    client = llm_usage.instrument_async(FakeAsyncOpenAI(), "digest")
    with pytest.raises(llm_usage.LLMProviderError):
        asyncio.run(client.chat.completions.create(
            model=OPUS, max_tokens=12_000, messages=[{"role": "user", "content": "U"}]))
    assert claude["recorded"][0][2].prompt_tokens == 5_000


def test_each_roles_price_under_each_provider_is_the_ceilings(monkeypatch):
    for var in ("LLM_CLAUDE_MODEL_WRITE", "LLM_MODEL_WRITE", "LLM_PRICES_JSON"):
        monkeypatch.delenv(var, raising=False)
    prices = llm_usage.prices_by_provider()
    assert prices["write"]["anthropic"] == {"input": 4.0, "output": 20.0}
    # Haiku's long-prompt card too: what the confirmation of a switch quotes is what the meter
    # charges a long extraction prompt.
    assert prices["bulk"]["anthropic"] == {"input": 0.10, "output": 0.50, "long_input": 0.50,
                                           "long_output": 2.50, "long_above_tokens": 100_000}
    assert llm_usage.cost_usd(HAIKU, 120_000, 1_000) == pytest.approx(
        (120_000 * prices["bulk"]["anthropic"]["long_input"] + 1_000 * prices["bulk"]["anthropic"]["long_output"]) / 1e6)
    assert prices["embedding"]["anthropic"] is None
    assert prices["write"]["openai"] == {"input": llm_usage.price_of("gpt-5.6-luna")[0],
                                         "output": llm_usage.price_of("gpt-5.6-luna")[1]}


# ── Prices ───────────────────────────────────────────────────────────────────

def test_haikus_long_prompt_card_applies_per_call_and_per_group():
    assert llm_usage.cost_usd(HAIKU, 100_000, 0) == pytest.approx(0.01)
    assert llm_usage.cost_usd(HAIKU, 100_001, 0) == pytest.approx(100_001 * 0.50 / 1e6)
    # A sum of short prompts above the threshold is still priced on the short card when said so.
    assert llm_usage.cost_usd(HAIKU, 300_000, 0, long_prompt=False) == pytest.approx(0.03)
    rows = [(HAIKU, 300_000, 1_000, 301_000, 0, 0, False), (HAIKU, 150_000, 1_000, 151_000, 0, 0, True)]
    assert llm_usage.cost_of_rows(rows) == pytest.approx(0.03 + 0.0005 + 0.075 + 0.0025)
    assert "GROUP BY model, (prompt_tokens > 100000)" in llm_usage.usage_sums_sql("model", "")


def test_the_claude_prices_and_the_unpriced_models_of_each_provider(monkeypatch):
    monkeypatch.delenv("LLM_PRICES_JSON", raising=False)
    assert llm_usage.price_of(OPUS) == (4.0, 20.0) and llm_usage.price_of(SONNET) == (2.0, 10.0)
    assert llm_usage.price_detail_of(OPUS)["cache_read"] == 0.20, "Opus 5.5 reads at 0.05x"
    assert llm_usage.price_of("claude-opus-5") == (5.0, 25.0), "a fallback target is priced"
    assert llm_usage.price_of("claude-next-ultra") == (10.0, 50.0), \
        "an unknown Claude model: the dearest Claude list price, not the dearest of the table"
    assert llm_usage.price_of("gpt-9-ultra") == (2.0, 8.0), "an unknown other model: the dearest OpenAI"
    assert llm_usage.price_of("anthropic/claude-haiku-5-5") == (0.10, 0.50)


def test_the_price_override_reaches_a_claude_model_in_both_forms(monkeypatch):
    monkeypatch.setenv("LLM_PRICES_JSON", '{"claude-haiku-5-5": [0.2, 1.0], "claude-sonnet-5-5": '
                       '{"input": 3, "output": 15, "cache_read": 0.3}, "claude-x": {"inpt": 1}}')
    haiku = llm_usage.price_detail_of(HAIKU)
    assert (haiku["input"], haiku["output"]) == (0.2, 1.0)
    assert haiku["cache_read"] == pytest.approx(0.02) and haiku["cache_write"] == pytest.approx(0.25)
    assert (haiku["long_input"], haiku["long_output"]) == (pytest.approx(1.0), pytest.approx(5.0))
    sonnet = llm_usage.price_detail_of(SONNET)
    assert (sonnet["input"], sonnet["output"], sonnet["cache_read"]) == (3.0, 15.0, 0.3)
    assert sonnet["cache_write"] == pytest.approx(3.75), "derived in proportion"
    assert llm_usage.price_of("claude-x") == (10.0, 50.0), "an unreadable entry is ignored"



def test_a_claude_model_the_table_does_not_carry_is_charged_the_dearest_claude_list_price(
        claude, monkeypatch, caplog):
    """LLM_CLAUDE_MODEL_WRITE=claude-fable-5-1 is a model the skill documents at $10 / $50, and
    the table carries none dearer than $5 / $25 (Opus 5, Opus 4.8): charged at the table's
    dearest, it counted half its cost, and the daily ceiling let twice its dollars through."""
    import logging

    monkeypatch.setenv("LLM_CLAUDE_MODEL_WRITE", "claude-fable-5-1")
    assert max(c["output"] for m, c in llm_usage.CLAUDE_PRICES_USD_PER_MTOK.items()) < 50.0
    with caplog.at_level(logging.WARNING, logger="llm-usage"):
        first = llm_usage.price_detail_of("claude-fable-5-1")
        llm_usage.price_detail_of("claude-fable-5-1")
    assert (first["input"], first["output"]) == llm_usage.CLAUDE_UNPRICED_USD_PER_MTOK == (10.0, 50.0)
    assert (first["cache_read"], first["cache_write"]) == (pytest.approx(1.0), pytest.approx(12.5)), \
        "the cache rates derived from it, never cheaper than the documented 0.025x read"
    said = [r.getMessage() for r in caplog.records if "claude-fable-5-1" in r.getMessage()]
    assert len(said) == 1 and "$10.00 / $50.00" in said[0], "one warning, with the price charged"
    # The panel's switch quotes it, and the ceiling counts it, at that price.
    assert llm_usage.prices_by_provider()["write"]["anthropic"] == {"input": 10.0, "output": 50.0}
    llm_usage.record("brief:chat", "claude-fable-5-1",
                     type("U", (), {"prompt_tokens": 100_000, "completion_tokens": 100_000,
                                    "total_tokens": 200_000})())
    assert llm_usage.spend_today_usd() == pytest.approx(1.0 + 5.0)
    # A dearer Claude price named in LLM_PRICES_JSON still wins; OpenAI's unknown models keep
    # the dearest OpenAI price.
    monkeypatch.setenv("LLM_PRICES_JSON", '{"claude-future-max": [20, 100]}')
    assert llm_usage.price_of("claude-next-ultra") == (20.0, 100.0)
    assert llm_usage.price_of("gpt-9-ultra") == (2.0, 8.0)


# ── The ceiling and the brake refuse a Claude call before it is made ─────────

def test_the_ceiling_refuses_a_claude_call_before_any_request(claude, monkeypatch):
    monkeypatch.setattr(llm_usage, "daily_cost_budget_usd", lambda: 1.0)
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 1.5)
    with pytest.raises(llm_usage.LLMCostCeilingReached):
        _ask(llm_usage.instrument(FakeOpenAI(), "pico"))
    assert claude["sync"].requests == [] and claude["sync"].timeouts == []


def test_the_brake_and_the_master_switch_refuse_a_claude_call_before_any_request(claude, monkeypatch):
    monkeypatch.setattr(llm_usage, "openai_paused", lambda: True)
    with pytest.raises(llm_usage.LLMAdminPaused):
        _ask(llm_usage.instrument(FakeOpenAI(), "pico"))
    monkeypatch.setattr(llm_usage, "openai_paused", lambda: False)
    monkeypatch.setenv("OPENAI_ENABLED", "0")
    with pytest.raises(llm_usage.LLMCallBlocked):
        _ask(llm_usage.instrument(FakeOpenAI(), "pico"))
    async_client = llm_usage.instrument_async(FakeAsyncOpenAI(), "ask_stream")
    with pytest.raises(llm_usage.LLMCallBlocked):
        asyncio.run(async_client.chat.completions.create(
            model=llm_usage.model_for("chat"), stream=True, messages=[{"role": "user", "content": "U"}]))
    assert claude["sync"].requests == [] and claude["async"].requests == []


# ── A spent credit ───────────────────────────────────────────────────────────

def test_a_spent_credit_stops_the_jobs_and_takes_the_long_pause_with_its_reason(claude):
    pytest.importorskip("fastapi")
    from api import core
    spent = llm_usage.LLMProviderQuotaExhausted(
        f"{llm_usage.CREDIT_EXHAUSTED_MARKER} (Anthropic 402 billing_error): top up the Anthropic credit, "
        "or switch the provider back to OpenAI from the admin panel", status_code=402)
    claude["sync"].error = spent
    openai = llm_usage.instrument(FakeOpenAI(), "pico")
    with pytest.raises(llm_usage.LLMProviderQuotaExhausted) as raised:
        _ask(openai)
    assert openai.chat_calls == [], "never a silent switch to the other provider"
    err = raised.value
    assert llm_usage.is_transient_llm_error(err), "no article is charged for it"
    assert core._is_openai_quota_error(err)
    before = time.time()
    try:
        core._pause_after_llm_error(err, role="bulk")
        # The long pause, as for OpenAI's exhausted quota, on every role Claude answers.
        pauses = core._openai_role_pauses()
        assert sorted(pauses) == sorted(llm_usage.CLAUDE_ROLES) == ["bulk", "chat", "write"]
        for until, why in pauses.values():
            assert why.startswith(llm_usage.CREDIT_EXHAUSTED_MARKER) and until >= before + 290
        watch = llm_usage.ProviderWatch(cooldown=core._openai_pause_reason)
        assert watch.stopped() and watch.reason.startswith(llm_usage.CREDIT_EXHAUSTED_MARKER)
        # The embeddings are OpenAI's, whose key and quota are fine: they go on, and the "Force
        # index" button no longer blames OpenAI's quota.
        assert core._openai_common_pause() is None
        assert core._openai_pause_reason("embedding") is None
        assert core.lift_provider_pauses() is True, "a switch lifts it"
        assert core._openai_role_pauses() == {}
    finally:
        core._OPENAI_ROLE_PAUSE.clear()


def test_a_refused_anthropic_key_pauses_the_claude_roles_and_never_the_embeddings(monkeypatch):
    pytest.importorskip("fastapi")
    from api import core
    # The roles are on Claude when Claude refuses (a role on OpenAI is never paused for it).
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")
    key = llm_usage.LLMProviderError("Claude (claude-haiku-5-5): key: authentication_error", category="key",
                                     status_code=401)
    try:
        core._pause_after_llm_error(key, role="bulk")
        assert core._openai_common_pause() is None and core._openai_pause_reason("embedding") is None
        assert sorted(core._openai_role_pauses()) == ["bulk", "chat", "write"]
    finally:
        core._OPENAI_ROLE_PAUSE.clear()
    # OpenAI's own key refused still holds every OpenAI call, the embeddings included.
    openai_401 = type("AuthenticationError", (Exception,), {"status_code": 401})("bad key")
    try:
        core._pause_after_llm_error(openai_401, role="bulk")
        assert core._openai_pause_reason("embedding") is not None
    finally:
        core._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0


def test_a_switch_lifts_a_providers_pause_never_the_ceilings_nor_the_brakes():
    pytest.importorskip("fastapi")
    from api import core
    core._trip_openai_cooldown(300, reason=f"{llm_usage.CREDIT_EXHAUSTED_MARKER} (Anthropic 402 billing_error)")
    core._pause_openai_role("write", 60, "calls refused by the provider (configuration): 404")
    assert core.lift_provider_pauses() is True
    assert core._openai_common_pause() is None and core._openai_role_pauses() == {}
    core._trip_openai_cooldown(300)                                   # OpenAI's quota
    assert core.lift_provider_pauses() is True
    for hold in (f"calls refused: {llm_usage.COST_CEILING_MARKER} ($10.01 of $10.00 today)",
                 f"calls refused: {llm_usage.ADMIN_PAUSE_MARKER}; calls resume when the brake is released"):
        core._trip_openai_cooldown(300, reason=hold)
        assert core.lift_provider_pauses() is False
        assert core._openai_common_pause() is not None
        core._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0


# ── The table ────────────────────────────────────────────────────────────────

def test_the_table_keeps_the_cache_tokens_and_the_day_sums_them_on_the_right_card(db_conn, monkeypatch):
    import main
    monkeypatch.setattr(llm_usage, "_engine", main.engine)
    monkeypatch.setenv("LLM_USAGE_LOGGING", "1")
    monkeypatch.delenv("LLM_PRICES_JSON", raising=False)
    with db_conn.cursor() as cur:
        for sql in llm_usage.DDL:
            cur.execute(sql)
        cur.execute("DELETE FROM llm_usage WHERE purpose LIKE 'claude-meter-test%'")
    before = llm_usage.spend_today_usd(force=True)
    try:
        usage = cp.usage_of(message("x", input_tokens=40, output_tokens=7, cache_read=500, cache_write=60), HAIKU)
        llm_usage.record("claude-meter-test:chat", HAIKU, usage)
        long_usage = cp.usage_of(message("x", input_tokens=150_000, output_tokens=1_000), HAIKU)
        llm_usage.record("claude-meter-test:chat", HAIKU, long_usage)
        with db_conn.cursor() as cur:
            cur.execute("SELECT prompt_tokens, completion_tokens, total_tokens, cache_read_tokens, "
                        "cache_write_tokens FROM llm_usage WHERE purpose = 'claude-meter-test:chat' ORDER BY id")
            assert cur.fetchall() == [(600, 7, 607, 500, 60), (150_000, 1_000, 151_000, 0, 0)]
        short = (40 * 0.10 + 500 * 0.01 + 60 * 0.125 + 7 * 0.50) / 1e6
        long = (150_000 * 0.50 + 1_000 * 2.50) / 1e6
        assert llm_usage.spend_today_usd(force=True) - before == pytest.approx(short + long, abs=1e-9)
        summary = llm_usage.summary(hours=1)
        row = next(r for r in summary["by_purpose"] if r["purpose"] == "claude-meter-test:chat")
        assert row["provider"] == "anthropic" and row["calls"] == 2
        assert (row["cache_read_tokens"], row["cache_write_tokens"]) == (500, 60)
        assert row["estimated_usd"] == pytest.approx(round(short + long, 4), abs=1e-4)
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM llm_usage WHERE purpose LIKE 'claude-meter-test%'")
        with llm_usage._cost_lock:
            llm_usage._cost_cache.update(day=None, usd=0.0, checked_at=0.0, unrecorded=0.0)
