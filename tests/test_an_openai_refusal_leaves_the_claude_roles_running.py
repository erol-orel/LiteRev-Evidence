"""An OpenAI refusal pauses the roles OpenAI answers, and no role Claude answers.

On 30 October 2026, the chat roles switched to Claude and the OpenAI credit spent, each
refused embedding set the common pause, which every role reads first: the PICO, the
extraction and the briefs Claude answered stopped with the embeddings, five minutes at a time.
No network call, no key.
"""
from __future__ import annotations

import pytest

import llm_usage

pytest.importorskip("fastapi")

NO_CREDIT = Exception("Error code: 429 - {'error': {'message': 'You have no credits remaining.', "
                      "'type': 'insufficient_quota', 'code': 'insufficient_quota'}}")


class _KeyRefused(Exception):
    status_code = 401


@pytest.fixture()
def core(monkeypatch):
    from api import core as C
    for role in llm_usage.CLAUDE_ROLES:
        monkeypatch.delenv(llm_usage._CLAUDE_MODEL_ROLES[role][0], raising=False)
    C._OPENAI_ROLE_PAUSE.clear()
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    C._OPENAI_COOLDOWN_REASON[0] = (0.0, None)
    yield C
    C._OPENAI_ROLE_PAUSE.clear()
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    C._OPENAI_COOLDOWN_REASON[0] = (0.0, None)


def test_openais_spent_credit_pauses_the_embeddings_alone_once_the_chat_is_on_claude(core, monkeypatch):
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")
    core._pause_after_llm_error(NO_CREDIT, role="embedding")
    assert core._openai_common_pause() is None, "the common pause held every Claude role"
    assert sorted(core._openai_role_pauses()) == ["embedding"]
    assert core._openai_pause_reason("embedding") == "the quota circuit breaker is open"
    assert all(core._openai_pause_reason(role) is None for role in llm_usage.CHAT_ROLES)
    assert core._is_provider_refusal_reason(core._openai_role_pauses()["embedding"][1])


def test_a_chat_role_kept_on_openai_is_paused_with_the_embeddings(core, monkeypatch):
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")
    monkeypatch.setenv("LLM_CLAUDE_MODEL_BULK", "gpt-5.6-luna")
    core._pause_after_llm_error(NO_CREDIT, role="bulk")
    assert core._openai_common_pause() is None
    assert sorted(core._openai_role_pauses()) == ["bulk", "embedding"]


def test_openais_refused_key_pauses_the_embeddings_alone_once_the_chat_is_on_claude(core, monkeypatch):
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")
    core._pause_after_llm_error(_KeyRefused("Error code: 401 - invalid api key"), role="embedding")
    assert core._openai_common_pause() is None and sorted(core._openai_role_pauses()) == ["embedding"]
    assert core._openai_pause_reason("embedding").startswith("calls refused by the provider")


def test_on_openai_the_spent_credit_still_pauses_every_role(core, monkeypatch):
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "openai")
    core._pause_after_llm_error(NO_CREDIT, role="embedding")
    assert core._openai_common_pause() is not None and core._openai_role_pauses() == {}
    assert core._openai_pause_reason("write") == "the quota circuit breaker is open"


def test_the_query_embedding_reads_the_embedding_roles_pause(core, monkeypatch):
    from api import relevance as R
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")

    def refused(*a, **k):
        raise NO_CREDIT
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", refused)
    assert R._embed_query_vector("avian influenza in poultry") is None
    assert sorted(core._openai_role_pauses()) == ["embedding"] and core._openai_common_pause() is None

    def never(*a, **k):
        raise AssertionError("called OpenAI while its embeddings are paused")
    monkeypatch.setattr(llm_usage, "MeteredOpenAI", never)
    assert R._embed_query_vector("avian influenza in poultry") is None
