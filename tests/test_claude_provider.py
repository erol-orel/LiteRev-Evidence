"""claude_provider: an OpenAI request in, a Claude request out; a Claude answer in, an OpenAI answer out.

The owner asked on 29 October 2026 to switch the chat calls between OpenAI and Claude from the
monitor. The thirteen modules that call `chat.completions.create` do not change: this adapter
translates what they send and what they read. These tests pin the translation per call shape,
the answer's mapping, the streams the assistant consumes, and the errors, with a fake client:
no network call, no key. The tests that need the SDK's own classes skip without it; the suite
runs with and without the package.
"""
from __future__ import annotations

import asyncio
import math
import pathlib
import subprocess
import sys

import pytest

import claude_provider as cp
import llm_usage
from claude_fakes import FakeAsyncClient, FakeClient, block, message

ROOT = pathlib.Path(__file__).resolve().parent.parent
HAIKU, OPUS, SONNET = "claude-haiku-5-5", "claude-opus-5-5", "claude-sonnet-5-5"


@pytest.fixture(autouse=True)
def _claude_models(monkeypatch):
    """The default Claude model of each role, whatever the environment of the run says."""
    for var in ("LLM_CLAUDE_MODEL_BULK", "LLM_CLAUDE_MODEL_WRITE", "LLM_CLAUDE_MODEL_CHAT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(cp, "_make_client", None)
    monkeypatch.setattr(cp, "_make_async_client", None)


def _ceil(n: int) -> int:
    """The ceiling a call site's `n` becomes before any thinking room: Claude's tokenizer margin."""
    return math.ceil(n * cp.TOKENIZER_MARGIN)


def _req(model=HAIKU, **kw):
    base = {"model": model, "messages": [{"role": "system", "content": "SYSTEM"},
                                         {"role": "user", "content": "USER"}], "max_tokens": 1000}
    base.update(kw)
    return cp.build_request(base)


# ── The request ──────────────────────────────────────────────────────────────

def test_the_system_messages_are_lifted_and_the_sampling_parameters_are_not_sent():
    req, stream, json_object = _req(temperature=0, top_p=0.9, seed=42, presence_penalty=0.1,
                                    frequency_penalty=0.1, stream_options={"include_usage": True},
                                    user="u", n=1)
    for gone in ("temperature", "top_p", "top_k", "seed", "presence_penalty", "frequency_penalty",
                 "stream_options", "user", "n", "response_format", "max_completion_tokens"):
        assert gone not in req, gone
    assert req["messages"] == [{"role": "user", "content": "USER"}]
    assert req["system"][0]["text"].startswith("SYSTEM\n\n")
    assert req["max_tokens"] == _ceil(1000)
    assert (stream, json_object) == (False, False)


def test_every_shape_the_call_sites_send_is_translated():
    # Two system messages (json_completion's condensed retry appends to the system text), in order.
    req, _, _ = cp.build_request({"model": HAIKU, "max_completion_tokens": 300, "messages": [
        {"role": "system", "content": "FIRST"}, {"role": "system", "content": "SECOND"},
        {"role": "user", "content": "Q"}]})
    assert req["system"][0]["text"].index("FIRST") < req["system"][0]["text"].index("SECOND")
    assert req["max_tokens"] == _ceil(300), "max_completion_tokens is the ceiling too"
    # The cluster summary sends no system message at all: the house rule is still there.
    req, _, _ = cp.build_request({"model": HAIKU, "max_tokens": 200,
                                  "messages": [{"role": "user", "content": "Summarise"}]})
    assert req["system"][0]["text"] == cp.NO_EM_DASH_RULE
    # OpenAI's list of text parts.
    req, _, _ = cp.build_request({"model": HAIKU, "messages": [
        {"role": "user", "content": [{"type": "text", "text": "A"}, {"type": "text", "text": "B"}]}]})
    assert req["messages"][0]["content"] == [{"type": "text", "text": "A"}, {"type": "text", "text": "B"}]
    assert req["max_tokens"] == _ceil(cp.DEFAULT_MAX_TOKENS)


def test_a_prefill_or_a_conversation_that_does_not_start_with_the_user_is_refused_locally():
    with pytest.raises(llm_usage.LLMProviderError) as cut:
        cp.build_request({"model": HAIKU, "messages": [{"role": "user", "content": "Q"},
                                                       {"role": "assistant", "content": "{"}]})
    assert cut.value.category == "bad_request"
    with pytest.raises(llm_usage.LLMProviderError):
        cp.build_request({"model": HAIKU, "messages": [{"role": "system", "content": "S"}]})
    with pytest.raises(llm_usage.LLMProviderError):
        cp.build_request({"model": HAIKU, "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "x"}}]}]})


def test_a_json_object_is_asked_for_in_the_system_prompt_never_by_a_prefill():
    req, _, json_object = _req(response_format={"type": "json_object"})
    assert json_object is True
    text = req["system"][0]["text"]
    assert text.endswith(cp.JSON_OBJECT_RULE) and cp.NO_EM_DASH_RULE in text
    assert "format" not in req.get("output_config", {})
    assert req["messages"][-1]["role"] == "user"


def test_a_json_schema_becomes_structured_outputs():
    pytest.importorskip("anthropic")
    schema = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}}, "required": ["n"]}
    req, _, json_object = _req(response_format={"type": "json_schema",
                                                "json_schema": {"name": "x", "schema": schema}})
    fmt = req["output_config"]["format"]
    assert fmt["type"] == "json_schema" and json_object is False
    assert fmt["schema"]["additionalProperties"] is False
    assert "minimum" not in fmt["schema"]["properties"]["n"], "unsupported constraints moved out"
    assert cp.JSON_OBJECT_RULE not in req["system"][0]["text"]


def test_the_house_rule_is_in_every_system_prompt_and_the_character_nowhere_in_the_module():
    for model in (HAIKU, OPUS, SONNET, "claude-opus-5"):
        for rf in (None, {"type": "json_object"}):
            req, _, _ = _req(model, response_format=rf)
            assert cp.NO_EM_DASH_RULE in req["system"][0]["text"]
    assert chr(0x2014) not in (ROOT / "claude_provider.py").read_text(encoding="utf-8")
    assert "em dash" in cp.NO_EM_DASH_RULE


def test_each_role_gets_its_thinking_its_effort_and_its_fallback():
    haiku, _, _ = _req(HAIKU)
    assert haiku["thinking"] == {"type": "disabled"}
    assert haiku["output_config"]["effort"] == "medium"
    assert "betas" not in haiku and "fallbacks" not in haiku, "Haiku 5.5 has no server-side fallback"
    assert haiku["max_tokens"] == _ceil(1000), "no room for a thinking that is off"

    opus, _, _ = _req(OPUS)
    assert opus["thinking"] == {"type": "adaptive"}
    assert opus["output_config"]["effort"] == "medium"
    assert opus["betas"] == ["server-side-fallback-2026-07-01"] and opus["fallbacks"] == "default"
    assert opus["max_tokens"] == _ceil(1000) + cp.THINKING_HEADROOM["write"]

    sonnet, _, _ = _req(SONNET)
    assert sonnet["thinking"] == {"type": "adaptive"}
    assert sonnet["output_config"]["effort"] == "low"
    assert sonnet["betas"] == ["server-side-fallback-2026-07-01"] and sonnet["fallbacks"] == "default"
    assert sonnet["max_tokens"] == _ceil(1000) + cp.THINKING_HEADROOM["chat"]

    # A model no profile names (Opus 4.8, a fallback target the price table carries) is sent
    # none of these fields, and is given the thinking room all the same: a ceiling is not billed.
    other, _, _ = _req("claude-opus-4-8")
    for field in ("thinking", "output_config", "betas", "fallbacks"):
        assert field not in other, f"an unprofiled model is sent no {field}"
    assert other["max_tokens"] == _ceil(1000) + cp.THINKING_HEADROOM["bulk"]


def test_a_role_overridden_to_the_previous_opus_or_sonnet_keeps_its_thinking_room_and_its_effort(monkeypatch):
    """LLM_CLAUDE_MODEL_WRITE=claude-opus-5 and LLM_CLAUDE_MODEL_CHAT=claude-sonnet-5, both
    priced: each thinks adaptively when `thinking` is omitted, at effort high by default, and
    thinking counts toward max_tokens. The recommended actions (700 tokens) went out as 1050,
    room a thinking at effort high could fill: stop_reason max_tokens, then "length", then an
    empty list of actions."""
    monkeypatch.setenv("LLM_CLAUDE_MODEL_WRITE", "claude-opus-5")
    monkeypatch.setenv("LLM_CLAUDE_MODEL_CHAT", "claude-sonnet-5")
    actions, stream, _ = cp.build_request({"model": "claude-opus-5", "max_tokens": 700,
                                           "messages": [{"role": "user", "content": "Actions"}]})
    assert actions["max_tokens"] == _ceil(700) + cp.THINKING_HEADROOM["write"]
    assert actions["thinking"] == {"type": "adaptive"} and actions["output_config"]["effort"] == "medium"
    assert actions["betas"] == ["server-side-fallback-2026-07-01"] and actions["fallbacks"] == "default", \
        "the skill's fallback opt-in on claude-opus-5"
    assert stream is True, "above the unstreamed limit: streamed and read whole"
    chat, _, _ = cp.build_request({"model": "claude-sonnet-5", "max_tokens": 1000,
                                   "messages": [{"role": "user", "content": "Q"}]})
    assert chat["max_tokens"] == _ceil(1000) + cp.THINKING_HEADROOM["chat"]
    assert chat["thinking"] == {"type": "adaptive"} and chat["output_config"]["effort"] == "low"
    assert "fallbacks" not in chat and "betas" not in chat, \
        "the skill documents the default fallback for Sonnet on claude-sonnet-5-5 only"


def test_what_each_role_is_sent_is_said_as_the_request_is_built(monkeypatch):
    assert cp.request_settings(HAIKU) == {"effort": "medium", "thinking": "off", "fallback": False}
    assert cp.request_settings(OPUS) == {"effort": "medium", "thinking": "adaptive", "fallback": True}
    assert cp.request_settings(SONNET) == {"effort": "low", "thinking": "adaptive", "fallback": True}
    assert cp.request_settings("claude-opus-4-8") == {"effort": None, "thinking": "default", "fallback": False}
    # The same decisions as the request: the panel cannot say one thing and the call send another.
    for model in (HAIKU, OPUS, SONNET):
        req, _, _ = _req(model)
        said = cp.request_settings(model)
        assert req["output_config"]["effort"] == said["effort"]
        assert {"disabled": "off"}.get(req["thinking"]["type"], req["thinking"]["type"]) == said["thinking"]
        assert ("fallbacks" in req) is said["fallback"]
    # The panel's reasoning effort drives Claude too (the owner's decision of 30 October 2026):
    # from low to max it is each role's effort; at none, or the API's default, the role's own.
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "high")
    assert _req(SONNET)[0]["output_config"]["effort"] == "high"
    req = _req(HAIKU)[0]
    assert req["output_config"]["effort"] == "high" and req["thinking"] == {"type": "disabled"}
    monkeypatch.setattr(llm_usage, "reasoning_effort", lambda: "max")
    req = _req(HAIKU)[0]
    assert req["output_config"]["effort"] == "high" and req["thinking"] == {"type": "disabled"}, \
        "the bulk role is held at high: its thinking stays off"
    assert _req(OPUS)[0]["output_config"]["effort"] == "max"
    assert cp.request_settings(OPUS)["effort"] == "max", "what the panel and /health show"
    for unset in ("none", ""):
        monkeypatch.setattr(llm_usage, "reasoning_effort", lambda unset=unset: unset)
        assert _req(SONNET)[0]["output_config"]["effort"] == "low"
        assert _req(HAIKU)[0]["output_config"]["effort"] == "medium"


def test_a_call_sites_own_effort_wins_and_never_pairs_disabled_thinking_with_xhigh():
    req, _, _ = _req(HAIKU, reasoning_effort="high")
    assert req["output_config"]["effort"] == "high" and req["thinking"] == {"type": "disabled"}
    req, _, _ = _req(HAIKU, reasoning_effort="xhigh")
    assert req["output_config"]["effort"] == "xhigh" and "thinking" not in req
    req, _, _ = _req(SONNET, reasoning_effort="none")
    assert req["output_config"]["effort"] == "low", "OpenAI's none is not a Claude effort"


def test_the_stable_system_prompt_is_marked_for_the_cache_on_bulk_and_chat_only():
    assert _req(HAIKU)[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert _req(SONNET)[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in _req(OPUS)[0]["system"][0], "a write call's prompt is never read back"
    assert "cache_control" not in _req(HAIKU)[0], "never the automatic marker on the unique user message"


def test_the_ceiling_has_a_margin_for_claudes_tokenizer():
    # The cluster summary: up to 120 words of French under 200 OpenAI tokens, cut silently when
    # sent to Haiku as 200 (its finish_reason is not read).
    req, _, _ = cp.build_request({"model": HAIKU, "max_tokens": 200,
                                  "messages": [{"role": "user", "content": "Summarise"}]})
    assert req["max_tokens"] == 300 and req["thinking"] == {"type": "disabled"}
    assert cp.TOKENIZER_MARGIN >= 1.3, "at least the skill's 30% between tokenizer generations"


def test_a_large_ceiling_is_streamed_and_read_whole():
    req, stream, _ = _req(HAIKU, max_tokens=10_666)
    assert req["max_tokens"] <= cp.STREAM_ABOVE_TOKENS and stream is False
    req, stream, _ = _req(HAIKU, max_tokens=10_667)
    assert req["max_tokens"] > cp.STREAM_ABOVE_TOKENS and stream is True
    _, stream, _ = _req(OPUS, max_tokens=12000)
    assert stream is True, "the brief's 12,000 plus the thinking room"
    req, _, _ = _req(HAIKU, max_tokens=500_000)
    assert req["max_tokens"] == cp.MAX_OUTPUT_TOKENS

    fake = FakeClient(reply=message("x"))
    cp._make_client = fake.factory
    try:
        _with_key(lambda: cp.create({"model": HAIKU, "max_tokens": 24000,
                                     "messages": [{"role": "user", "content": "Q"}]}, timeout=600))
        _with_key(lambda: cp.create({"model": HAIKU, "max_tokens": 300,
                                     "messages": [{"role": "user", "content": "Q"}]}, timeout=90))
    finally:
        cp._make_client = None
    assert fake.methods == ["stream", "create"]
    assert fake.closed_streams == 1, "the stream is closed once read"
    assert fake.timeouts == [600, 90], "the call site's timeout"


# ── The answer ───────────────────────────────────────────────────────────────

def test_the_answer_reads_like_an_openai_completion():
    msg = message("", blocks=[block("thinking"), block("text", "Hello "), block("fallback"),
                              block("text", "world")], input_tokens=40, output_tokens=7,
                  cache_read=500, cache_write=60)
    resp = cp.to_completion(msg, HAIKU)
    assert resp.choices[0].message.content == "Hello world"
    assert resp.choices[0].finish_reason == "stop"
    assert (resp.usage.prompt_tokens, resp.usage.completion_tokens, resp.usage.total_tokens) == (600, 7, 607)
    assert (resp.usage.cache_read_tokens, resp.usage.cache_write_tokens) == (500, 60)
    assert resp.usage.by_model == [{"model": HAIKU, "prompt_tokens": 600, "completion_tokens": 7,
                                    "cache_read_tokens": 500, "cache_write_tokens": 60}]
    assert llm_usage._usage_fields(resp.usage) == (600, 7, 607)


@pytest.mark.parametrize("stop,finish", [
    ("end_turn", "stop"), ("stop_sequence", "stop"), ("pause_turn", "stop"), ("compaction", "stop"),
    ("tool_use", "tool_calls"), ("max_tokens", "length"), ("model_context_window_exceeded", "length"),
    ("refusal", "content_filter"), (None, "stop")])
def test_each_stop_reason_has_its_finish_reason(stop, finish):
    assert cp.to_completion(message("x", stop=stop), HAIKU).choices[0].finish_reason == finish


def test_a_refusal_has_no_text_and_a_cut_answer_is_named_by_json_content():
    refused = cp.to_completion(message("partial", stop="refusal", category="bio"), HAIKU)
    assert refused.choices[0].message.content == ""
    cut = cp.to_completion(message('{"a": "unfinis', stop="max_tokens"), HAIKU, json_object=True)
    with pytest.raises(llm_usage.LLMTruncated):
        llm_usage.json_content(cut)


def test_a_fence_around_a_json_answer_is_removed_and_nothing_else():
    fenced = message('```json\n{"a": 1}\n```')
    assert cp.to_completion(fenced, HAIKU, json_object=True).choices[0].message.content == '{"a": 1}'
    assert cp.to_completion(fenced, HAIKU, json_object=False).choices[0].message.content.startswith("```")
    assert cp.strip_fence('```\n{"a": 1}\n```') == '{"a": 1}'
    assert cp.strip_fence('Here: ```{"a": 1}```') == 'Here: ```{"a": 1}```'
    assert cp.strip_fence('{"a": "```"}') == '{"a": "```"}'


def test_a_fallback_turn_is_counted_per_model_and_every_attempt_is_counted():
    iterations = [
        type("It", (), {"type": "message", "model": None, "input_tokens": 300, "output_tokens": 0,
                        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})(),
        type("It", (), {"type": "fallback_message", "model": "claude-opus-5", "input_tokens": 310,
                        "output_tokens": 90, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})(),
    ]
    msg = message("answer", model="claude-opus-5", input_tokens=310, output_tokens=90, iterations=iterations)
    usage = cp.to_completion(msg, OPUS).usage
    assert [r["model"] for r in usage.by_model] == [OPUS, "claude-opus-5"]
    assert (usage.prompt_tokens, usage.completion_tokens) == (610, 90), "the declined attempt is billed too"


# ── The streams the assistant consumes ───────────────────────────────────────

def _with_key(fn, key="sk-ant-test-0000000000"):
    import os
    before = os.environ.get("ANTHROPIC_API_KEY")
    os.environ["ANTHROPIC_API_KEY"] = key
    try:
        return fn()
    finally:
        if before is None:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        else:
            os.environ["ANTHROPIC_API_KEY"] = before


def test_a_sync_stream_yields_openai_chunks_then_the_finish_then_the_usage():
    fake = FakeClient(pieces=["Hel", "lo"], reply=message("Hello", stop="max_tokens", input_tokens=9,
                                                          output_tokens=2, model=SONNET))
    cp._make_client = fake.factory
    try:
        stream = _with_key(lambda: cp.create({"model": SONNET, "stream": True, "max_tokens": 50,
                                              "messages": [{"role": "user", "content": "Q"}]}, timeout=90))
        chunks = list(stream)
    finally:
        cp._make_client = None
    assert [c.choices[0].delta.content for c in chunks[:2]] == ["Hel", "lo"]
    assert chunks[2].choices[0].finish_reason == "length"
    assert chunks[3].choices == [] and chunks[3].usage.prompt_tokens == 9
    assert fake.closed_streams == 1


def test_an_async_stream_feeds_the_assistants_events_and_says_when_it_was_cut(monkeypatch):
    pytest.importorskip("fastapi")
    from api.assistant import _answer_events
    fake = FakeAsyncClient(pieces=["Bon", "jour"], reply=message("Bonjour", stop="max_tokens", model=SONNET))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    monkeypatch.setattr(cp, "_make_async_client", fake.factory)

    async def run():
        stream = await cp.acreate({"model": SONNET, "stream": True, "max_tokens": 3000,
                                   "messages": [{"role": "user", "content": "Q"}]}, timeout=90)
        return [e async for e in _answer_events(stream, 3000, "test")]
    events = asyncio.run(run())
    assert events[0].startswith("data: ") and "Bon" in events[0]
    assert events[-1].startswith("event: cut"), "a Claude answer cut at its ceiling says so"
    assert fake.closed_streams == 1 and fake.closed == 1, "the stream and its call's client are closed"


def test_a_refused_call_raises_at_create_not_during_the_iteration(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    fake = FakeClient(fail_on_enter=RuntimeError("401 from the API"))
    monkeypatch.setattr(cp, "_make_client", fake.factory)
    with pytest.raises(RuntimeError, match="401"):
        cp.create({"model": SONNET, "stream": True, "messages": [{"role": "user", "content": "Q"}]})
    afake = FakeAsyncClient(fail_on_enter=RuntimeError("429 from the API"))
    monkeypatch.setattr(cp, "_make_async_client", afake.factory)
    with pytest.raises(RuntimeError, match="429"):
        asyncio.run(cp.acreate({"model": SONNET, "stream": True,
                                "messages": [{"role": "user", "content": "Q"}]}))
    assert afake.closed == 1, "a client whose stream never opened is closed at once"


def test_an_async_call_closes_its_client():
    fake = FakeAsyncClient(reply=message("ok"))
    cp._make_async_client = fake.factory
    try:
        resp = _with_key(lambda: asyncio.run(cp.acreate({"model": HAIKU, "max_tokens": 10,
                                                         "messages": [{"role": "user", "content": "Q"}]})))
    finally:
        cp._make_async_client = None
    assert resp.choices[0].message.content == "ok" and fake.closed == 1


# ── The key, the package, the errors ─────────────────────────────────────────

def test_no_key_means_no_client_and_a_key_error(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "   ")
    built = []
    monkeypatch.setattr(cp, "_make_client", lambda t: built.append(t))
    with pytest.raises(llm_usage.LLMProviderError) as no_key:
        cp.create({"model": HAIKU, "messages": [{"role": "user", "content": "Q"}]})
    assert no_key.value.category == "key" and built == []
    assert llm_usage.is_key_llm_error(no_key.value) and llm_usage.is_transient_llm_error(no_key.value)
    assert "ANTHROPIC_API_KEY" in str(no_key.value)


def test_no_package_means_a_configuration_error_before_any_request(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    monkeypatch.setitem(sys.modules, "anthropic", None)          # an import of it fails
    monkeypatch.setattr(cp, "_clients", {})
    with pytest.raises(llm_usage.LLMProviderError) as no_sdk:
        cp.create({"model": HAIKU, "messages": [{"role": "user", "content": "Q"}]})
    assert no_sdk.value.category == "configuration"
    assert llm_usage.is_configuration_llm_error(no_sdk.value)


def test_importing_the_adapter_does_not_import_the_sdk():
    out = subprocess.run([sys.executable, "-c", "import sys, llm_usage, claude_provider; "
                          "print('anthropic' in sys.modules)"],
                         cwd=ROOT, capture_output=True, text=True, timeout=60,
                         env={"PATH": "/usr/bin:/bin", "PYTHONPATH": ":".join(sys.path)})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"


def _sdk_error(cls_name: str, status: int, body: dict | None = None, message_text: str = "boom"):
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request, headers={"request-id": "req_test"})
    cls = getattr(anthropic, cls_name)
    return cls(message_text, response=response, body=body)


@pytest.mark.parametrize("cls_name,status,category", [
    ("AuthenticationError", 401, "key"),
    ("PermissionDeniedError", 403, "configuration"),
    ("NotFoundError", 404, "configuration"),
    ("RateLimitError", 429, "rate_limit"),
    ("InternalServerError", 500, "server"),
    ("OverloadedError", 529, "server"),
    ("ServiceUnavailableError", 503, "server"),
    ("DeadlineExceededError", 504, "server"),
    ("ConflictError", 409, "server"),
    ("BadRequestError", 400, "bad_request"),
    ("RequestTooLargeError", 413, "bad_request"),
    ("UnprocessableEntityError", 422, "bad_request"),
])
def test_each_typed_sdk_error_maps_to_its_category(cls_name, status, category):
    err = cp._translate(_sdk_error(cls_name, status), SONNET)
    assert isinstance(err, llm_usage.LLMProviderError) and err.category == category
    assert err.status_code == status and "req_test" in str(err)
    assert llm_usage.is_transient_llm_error(err) is (category != "bad_request")


def test_the_timeout_and_the_connection_errors_are_transient():
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    assert cp._translate(anthropic.APITimeoutError(request=request), HAIKU).category == "timeout"
    assert cp._translate(anthropic.APIConnectionError(request=request), HAIKU).category == "connection"
    assert cp._translate(ValueError("not ours"), HAIKU) is None, "anything else propagates as it is"


def test_a_spent_credit_is_a_quota_refusal_by_status_and_by_type_never_charged():
    plain = pytest.importorskip("anthropic").APIStatusError
    httpx2 = pytest.importorskip("httpx2")
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(402, request=request)
    billing = plain("Billing or payment problem", response=response,
                    body={"type": "error", "error": {"type": "billing_error", "message": "x"}})
    err = cp._translate(billing, HAIKU)
    assert isinstance(err, llm_usage.LLMProviderQuotaExhausted)
    assert str(err).startswith(llm_usage.CREDIT_EXHAUSTED_MARKER) and "402 billing_error" in str(err)
    assert llm_usage.is_transient_llm_error(err) and not llm_usage.is_configuration_llm_error(err)
    # The documented exceptions to "no message matching": a 400 that says the credit is low.
    low = _sdk_error("BadRequestError", 400, message_text="Your credit balance is too low to access the API")
    assert isinstance(cp._translate(low, HAIKU), llm_usage.LLMProviderQuotaExhausted)


SPEND_LIMIT = ("You have reached your specified API usage limits. "
               "You will regain access on 2026-11-01 at 00:00 UTC.")


def test_a_spend_limit_reached_is_a_quota_refusal_with_its_own_reason_never_charged():
    """The 400 the API sends once the account's monthly spend limit (the owner's, or the usage
    tier's) is reached. Read as a bad request, it charged every article of an extraction queue
    an attempt in seconds, with no pause and no reason in the monitor."""
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": SPEND_LIMIT}}
    err = cp._translate(_sdk_error("BadRequestError", 400, body=body,
                                   message_text=f"Error code: 400 - {body}"), HAIKU)
    assert isinstance(err, llm_usage.LLMProviderQuotaExhausted) and err.category == "quota"
    assert str(err).startswith(llm_usage.SPEND_LIMIT_MARKER)
    assert "regain access on 2026-11-01" in str(err) and "Console" in str(err)
    assert err.status_code == 400 and "req_test" in str(err)
    assert llm_usage.is_transient_llm_error(err) and not llm_usage.is_configuration_llm_error(err)
    # The same refusal as an error event inside a stream (HTTP 200, a plain APIStatusError).
    event = cp._translate(_stream_error("invalid_request_error", {
        "type": "error", "error": {"type": "invalid_request_error", "message": SPEND_LIMIT}}), OPUS)
    assert isinstance(event, llm_usage.LLMProviderQuotaExhausted) and event.status_code is None
    # Any other malformed request is still the article's.
    other = cp._translate(_sdk_error("BadRequestError", 400, message_text="messages: roles must alternate"), HAIKU)
    assert other.category == "bad_request" and not isinstance(other, llm_usage.LLMProviderQuotaExhausted)


def test_a_spend_limit_takes_the_long_pause_on_the_claude_roles_and_a_switch_lifts_it(monkeypatch):
    pytest.importorskip("fastapi")
    from api import core
    # The roles are on Claude when Claude refuses (a role on OpenAI is never paused for it).
    monkeypatch.setattr(llm_usage, "llm_provider", lambda: "anthropic")
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": SPEND_LIMIT}}
    err = cp._translate(_sdk_error("BadRequestError", 400, body=body, message_text=SPEND_LIMIT), HAIKU)
    try:
        core._pause_after_llm_error(err, role="bulk")
        pauses = core._openai_role_pauses()
        assert sorted(pauses) == ["bulk", "chat", "write"]
        assert all(why.startswith(llm_usage.SPEND_LIMIT_MARKER) for _, why in pauses.values())
        assert core._openai_pause_reason("embedding") is None, "the OpenAI embeddings go on"
        assert core._is_provider_refusal_reason(next(iter(pauses.values()))[1])
        assert core.lift_provider_pauses() is True, "a switch of provider lifts it"
    finally:
        core._OPENAI_ROLE_PAUSE.clear()


def test_the_real_client_is_built_with_the_key_and_two_retries(monkeypatch):
    pytest.importorskip("anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    monkeypatch.setattr(cp, "_clients", {})
    client = cp._client(42.0)
    assert client.max_retries == cp.MAX_RETRIES == 2
    assert client.timeout == 42.0
    assert client.api_key == "sk-ant-test-0000000000"
    assert cp._client(10.0).timeout == 10.0, "one client per key, this call's timeout"
    assert len(cp._clients) == 1


def test_the_callers_retries_are_the_sdks_retries(monkeypatch):
    """The extraction builds its client with no SDK retry (`extraction._SDK_MAX_RETRIES`): an
    unstreamed request retried after a read timeout is a long answer billed again, out of sight
    of the meter. A call routed to Claude went through a client built with MAX_RETRIES whatever
    the caller said (third review of Cost PR C). The caller's retries are the SDK's now; None
    keeps MAX_RETRIES. Counted on the real SDK over a mocked transport: no network."""
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    monkeypatch.setattr(cp, "_clients", {})
    assert cp._client(42.0, 0).max_retries == 0 and cp._client(42.0, 0).timeout == 42.0
    assert cp._client(42.0).max_retries == cp.MAX_RETRIES == cp._client(42.0, None).max_retries
    assert cp._client(42.0, 1).max_retries == 1 and len(cp._clients) == 1, "one client per key"
    for retries, expected in ((0, 0), (None, cp.MAX_RETRIES)):
        aclient = cp._async_client(42.0, retries)
        assert aclient.max_retries == expected
        asyncio.run(aclient.close())

    hits: list = []
    mode = {"fail": "500"}

    def handler(request):
        hits.append(1)
        if mode["fail"] == "timeout":
            raise httpx2.ReadTimeout("read timed out", request=request)
        return httpx2.Response(500, headers={"retry-after-ms": "1"},
                               json={"type": "error", "error": {"type": "api_error", "message": "boom"}})

    def make(timeout):
        client = anthropic.Anthropic(api_key="sk-ant-test-0000000000", max_retries=cp.MAX_RETRIES,
                                     http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
        return client.with_options(timeout=timeout) if timeout else client
    monkeypatch.setattr(cp, "_make_client", make)
    request = {"model": HAIKU, "max_tokens": 8000, "messages": [{"role": "user", "content": "Q"}]}
    assert cp.build_request(request)[1] is False, "unstreamed: a timeout is retried after the answer was written"
    for fail in ("500", "timeout"):
        mode["fail"] = fail
        for retries, expected in ((None, 1 + cp.MAX_RETRIES), (0, 1), (1, 2)):
            hits.clear()
            with pytest.raises(llm_usage.LLMProviderError):
                cp.create(request, timeout=60, max_retries=retries)
            assert len(hits) == expected, (fail, retries, len(hits))


# ── An error inside a stream, read by its type ───────────────────────────────

def _stream_error(error_type: str | None, body: dict | None = None):
    """The plain `APIStatusError` the SDK raises for an `error` event inside a stream: the
    stream's HTTP status, 200, and the event's body."""
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(200, request=request)
    if body is None:
        body = {"type": "error", "error": {"type": error_type, "message": "x"}}
    return anthropic.APIStatusError(str(body), response=response, body=body)


@pytest.mark.parametrize("error_type,category", [
    ("overloaded_error", "server"), ("api_error", "server"), ("rate_limit_error", "rate_limit"),
    ("timeout_error", "timeout"), ("authentication_error", "key"), ("permission_error", "configuration"),
    ("not_found_error", "configuration"), ("invalid_request_error", "bad_request"),
    ("request_too_large", "bad_request"), ("some_new_error", "server"),
])
def test_an_error_event_inside_a_stream_is_read_by_its_type(error_type, category):
    err = cp._translate(_stream_error(error_type), OPUS)
    assert isinstance(err, llm_usage.LLMProviderError) and err.category == category
    assert err.status_code is None, "never the stream's 200"
    assert llm_usage.is_transient_llm_error(err) is (category != "bad_request")
    assert error_type in str(err)


def test_a_bare_error_body_and_a_billing_event_are_read_too():
    assert cp._translate(_stream_error(None, body={"type": "overloaded_error"}), HAIKU).category == "server"
    spent = cp._translate(_stream_error("billing_error"), HAIKU)
    assert isinstance(spent, llm_usage.LLMProviderQuotaExhausted) and spent.status_code is None
    assert "200" not in str(spent).split("(Anthropic", 1)[1].split(")", 1)[0]


def test_a_connection_dropped_mid_stream_is_named_and_transient():
    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("anthropic")
    err = cp._translate(httpx2.ReadTimeout("read timed out"), HAIKU)
    assert err.category == "timeout" and llm_usage.is_transient_llm_error(err)
    err = cp._translate(httpx2.RemoteProtocolError("peer closed connection"), HAIKU)
    assert err.category == "connection" and llm_usage.is_transient_llm_error(err)


_SSE_START = ('event: message_start\ndata: {"type":"message_start","message":{"id":"msg_1","type":"message",'
              '"role":"assistant","model":"MODEL","content":[],"stop_reason":null,"stop_sequence":null,'
              '"usage":{"input_tokens":1200,"output_tokens":1,"cache_read_input_tokens":800,'
              '"cache_creation_input_tokens":0}}}\n\n'
              'event: content_block_start\ndata: {"type":"content_block_start","index":0,'
              '"content_block":{"type":"text","text":""}}\n\n'
              'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
              '"delta":{"type":"text_delta","text":"partial answer"}}\n\n')
_SSE_OVERLOADED = 'event: error\ndata: {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}\n\n'


def _real_client(model: str, asynchronous: bool = False):
    """The real SDK over a mocked transport: a stream that starts, writes, then breaks on an
    overload. No network, no key but a fake one."""
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    body = (_SSE_START.replace("MODEL", model) + _SSE_OVERLOADED).encode("utf-8")

    def handler(request):
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)
    transport = httpx2.MockTransport(handler)
    if asynchronous:
        return anthropic.AsyncAnthropic(api_key="sk-ant-test-0000000000", max_retries=0,
                                        http_client=httpx2.AsyncClient(transport=transport))
    return anthropic.Anthropic(api_key="sk-ant-test-0000000000", max_retries=0,
                               http_client=httpx2.Client(transport=transport))


@pytest.mark.parametrize("model,ceiling", [(HAIKU, 24000), (OPUS, 12000)])
def test_a_real_stream_cut_by_an_overload_is_transient_and_carries_what_it_cost(monkeypatch, model, ceiling):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    client = _real_client(model)
    monkeypatch.setattr(cp, "_make_client", lambda timeout: client)
    request = {"model": model, "max_tokens": ceiling, "messages": [{"role": "user", "content": "Q"}]}
    assert cp.build_request(request)[1] is True, "streamed by the adapter"
    with pytest.raises(llm_usage.LLMProviderError) as cut:
        cp.create(request, timeout=60)
    err = cut.value
    assert err.category == "server" and err.status_code is None
    assert llm_usage.is_transient_llm_error(err), "an overload is never charged to the article"
    assert err.usage.prompt_tokens == 2000 and err.usage.cache_read_tokens == 800
    assert err.streamed_chars == len("partial answer")

    # The same through the async client, and through a stream the caller asked for.
    aclient = _real_client(model, asynchronous=True)
    monkeypatch.setattr(cp, "_make_async_client", lambda timeout: aclient)
    with pytest.raises(llm_usage.LLMProviderError) as acut:
        asyncio.run(cp.acreate(request, timeout=60))
    assert acut.value.category == "server" and acut.value.usage.prompt_tokens == 2000
    monkeypatch.setattr(cp, "_make_client", lambda timeout: _real_client(model))
    stream = cp.create({**request, "stream": True}, timeout=60)
    with pytest.raises(llm_usage.LLMProviderError) as scut:
        list(stream)
    assert scut.value.category == "server" and llm_usage.is_transient_llm_error(scut.value)


# ── A refusal ────────────────────────────────────────────────────────────────

def test_a_refusal_is_raised_named_with_its_usage(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    fake = FakeClient(reply=message("", stop="refusal", category="bio", model=OPUS, input_tokens=900,
                                    output_tokens=0))
    monkeypatch.setattr(cp, "_make_client", fake.factory)
    with pytest.raises(llm_usage.LLMProviderDeclined) as refused:
        cp.create({"model": OPUS, "max_tokens": 12000, "response_format": {"type": "json_object"},
                   "messages": [{"role": "user", "content": "Brief"}]})
    err = refused.value
    assert "declined" in str(err) and "bio" in str(err) and OPUS in str(err)
    assert err.refusal_category == "bio" and err.category == "bad_request"
    assert not llm_usage.is_transient_llm_error(err), "the same request would be declined again: charged"
    assert err.usage.prompt_tokens == 900, "the declined call is billed, so it is metered"


def test_a_streamed_refusal_ends_in_an_error_after_its_usage_never_in_done(monkeypatch):
    pytest.importorskip("fastapi")
    from api.assistant import _answer_events, _error_payload, _error_text
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    fake = FakeAsyncClient(pieces=["Les mutations ", "PB2"],
                           reply=message("Les mutations PB2", stop="refusal", category="bio", model=SONNET))
    monkeypatch.setattr(cp, "_make_async_client", fake.factory)
    seen: list = []

    async def run():
        stream = await cp.acreate({"model": SONNET, "stream": True, "max_tokens": 3000,
                                   "messages": [{"role": "user", "content": "Q"}]}, timeout=90)

        async def watched():
            async for chunk in stream:
                seen.append(chunk)
                yield chunk
        async for event in _answer_events(watched(), 3000, "test"):
            seen.append(event)
    with pytest.raises(llm_usage.LLMProviderDeclined) as refused:
        asyncio.run(run())
    assert any(getattr(c, "usage", None) is not None for c in seen), "the usage chunk came first, for the meter"
    assert not any(isinstance(e, str) and e.startswith("event: cut") for e in seen)
    assert refused.value.usage is None, "the stream's meter has it already: never counted twice"
    assert _error_payload(refused.value) == {"error": "declined"}
    assert "declined" in _error_text(refused.value, "en")
