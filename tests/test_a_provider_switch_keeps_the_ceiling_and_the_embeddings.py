"""A switch of provider lifts what the other provider refused, and nothing else.

Since #422 the daily ceiling holds the chat roles alone, as a pause of each of them, and the
embeddings are OpenAI's whatever answers the chat roles. The switch cleared every role's pause:
the ceiling's went with it (the worker and the jobs started again only to be refused), and so
did the embedding role's own. A refusal of the Anthropic account paused every chat role, those
on OpenAI included. And a stream that failed mid-thought counted none of its thinking, which a
model that thinks streams as empty blocks. No network call, no key.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

import llm_usage

pytest.importorskip("fastapi")

CEILING = f"calls refused: {llm_usage.COST_CEILING_MARKER} ($10.01 of $10.00 today)"


@pytest.fixture()
def core():
    from api import core as C
    C._OPENAI_ROLE_PAUSE.clear()
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    C._OPENAI_COOLDOWN_REASON[0] = (0.0, None)
    yield C
    C._OPENAI_ROLE_PAUSE.clear()
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    C._OPENAI_COOLDOWN_REASON[0] = (0.0, None)


def test_the_ceilings_pause_of_the_chat_roles_survives_a_switch(core):
    core._pause_openai_roles(llm_usage.CHAT_ROLES, 3600, CEILING)
    core._pause_openai_role("embedding", 600, "calls refused by the provider (configuration): 404 model")
    assert core.lift_provider_pauses("anthropic") is False, "nothing a switch lifts"
    pauses = core._openai_role_pauses()
    assert sorted(pauses) == ["bulk", "chat", "embedding", "write"]
    assert all(why == CEILING for role, (_, why) in pauses.items() if role != "embedding")
    assert core._openai_pause_reason("bulk") is not None


def test_a_chat_roles_own_refusal_is_lifted_its_model_changed(core):
    core._pause_openai_role("write", 600, "calls refused by the provider (configuration): 404 model")
    core._pause_openai_role("bulk", 3600, CEILING)
    assert core.lift_provider_pauses("anthropic") is True
    pauses = core._openai_role_pauses()
    assert "write" not in pauses and pauses["bulk"][1] == CEILING


def test_openais_quota_pause_stays_on_the_embeddings_after_a_switch_to_claude(core):
    core._trip_openai_cooldown(1800)                                  # OpenAI's quota, common
    before = core._openai_common_pause()
    assert before is not None
    assert core.lift_provider_pauses("anthropic") is True
    assert core._openai_common_pause() is None, "the chat roles go to Claude now"
    until, why = core._openai_role_pauses()["embedding"]
    assert why == before[1] and until >= before[0] - 2, "kept on the embeddings, for its time left"
    assert core._openai_pause_reason("embedding") is not None
    assert core._openai_pause_reason("write") is None


def test_openais_quota_pause_is_lifted_whole_on_a_switch_back_to_openai(core):
    core._trip_openai_cooldown(1800, reason=f"{llm_usage.CREDIT_EXHAUSTED_MARKER} (Anthropic 402)")
    assert core.lift_provider_pauses("openai") is True
    assert core._openai_common_pause() is None and core._openai_role_pauses() == {}


def test_a_claude_account_refusal_pauses_only_the_roles_on_claude(core, monkeypatch):
    monkeypatch.delenv("LLM_CLAUDE_MODEL_BULK", raising=False)
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")
    monkeypatch.setenv("LLM_CLAUDE_MODEL_BULK", "gpt-5.6-luna")       # bulk kept on OpenAI
    spent = llm_usage.LLMProviderQuotaExhausted(f"{llm_usage.CREDIT_EXHAUSTED_MARKER} (Anthropic 402)",
                                                status_code=402)
    core._pause_after_llm_error(spent, role="write")
    assert sorted(core._openai_role_pauses()) == ["chat", "write"], "bulk answers on OpenAI"
    core._OPENAI_ROLE_PAUSE.clear()
    # Switched back to OpenAI while a Claude call was still running: nothing to wait for.
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "openai")
    core._pause_after_llm_error(spent, role="write")
    assert core._openai_role_pauses() == {}


def test_a_stream_cut_mid_thought_charges_the_ceiling_its_bound(monkeypatch):
    added: list[tuple[float, bool]] = []
    monkeypatch.setattr(llm_usage, "_record_quietly", lambda *a, **k: None)
    monkeypatch.setattr(llm_usage, "_add_cost", lambda usd, recorded, embedding=False: added.append((usd, recorded)))
    usage = SimpleNamespace(prompt_tokens=20_000, completion_tokens=1, total_tokens=20_001)
    err = llm_usage.LLMProviderError("Claude (claude-opus-5-5): server: overloaded", category="server",
                                     usage=usage, streamed_chars=0, output_bound_tokens=10_000)
    llm_usage._end_of_failed_call("brief:chat", "claude-opus-5-5", err)
    assert len(added) == 1 and added[0][1] is False, "an in-process estimate, never a row"
    assert added[0][0] == pytest.approx(9_999 * 20.0 / 1_000_000), "the bound, at the output price"
    # Characters received weigh more than the bound when they say more.
    added.clear()
    err = llm_usage.LLMProviderError("x", category="server", usage=usage, streamed_chars=80_000,
                                     output_bound_tokens=10)
    llm_usage._end_of_failed_call("brief:chat", "claude-opus-5-5", err)
    assert added and added[0][0] > 9_999 * 20.0 / 1_000_000


def test_the_bound_is_the_streams_seconds_and_never_more_than_max_tokens(monkeypatch):
    import claude_provider as cp

    snapshot = SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking="")], model="claude-opus-5-5",
                               usage=SimpleNamespace(input_tokens=100, output_tokens=1,
                                                     cache_read_input_tokens=0, cache_creation_input_tokens=0,
                                                     iterations=None))
    stream = SimpleNamespace(current_message_snapshot=snapshot)
    thinking = {"model": "claude-opus-5-5", "max_tokens": 34_000, "thinking": {"type": "adaptive"}}
    now = time.monotonic()
    _, chars, bound = cp._seen(stream, "claude-opus-5-5", thinking, now - 10)
    assert chars == 0 and 10 * cp.OUTPUT_TOKENS_PER_S_BOUND <= bound <= 11 * cp.OUTPUT_TOKENS_PER_S_BOUND
    assert cp._seen(stream, "claude-opus-5-5", thinking, now - 3600)[2] == 34_000, "capped at max_tokens"
    off = {**thinking, "thinking": {"type": "disabled"}}
    assert cp._seen(stream, "claude-haiku-5-5", off, now - 10)[2] == 0, "no hidden thinking: the text says it all"
