"""Claude answers the chat roles when the owner switches the provider to Anthropic.

Asked for on 29 October 2026: "switch between Claude and OpenAI on the dashboard". The switch
is the admin panel's LLM_PROVIDER (runtime_settings); `llm_usage.model_for` then names the
Claude model of each chat role, and the metered client of llm_usage hands every chat request
naming a Claude model to this module, AFTER the master switch, the brake and the daily ceiling
have let it through, and records what it spent the same way. This is the one module that
imports the Anthropic SDK, and only inside its functions: the API boots, and every OpenAI path
works, without the package.

The thirteen modules that call `chat.completions.create` do not change. They send an OpenAI
request (system messages, `max_tokens` or `max_completion_tokens`, `response_format`, a
temperature, a seed, `stream=True` for the assistant) and read an OpenAI answer
(`choices[0].message.content`, `choices[0].finish_reason`, `usage.prompt_tokens`...). This
module translates the one into a Claude request and the other back:

  - the system messages become `system`, followed by two fixed rules: never the em dash (the
    house rule, kept whichever provider answers) and, for a JSON answer, one JSON object and
    nothing else. Fixed and last, so the prefix the prompt cache reads does not move;
  - `max_tokens` is kept, with a margin for Claude's tokenizer (`TOKENIZER_MARGIN`) and room
    for the thinking of a model that cannot turn it off, and a request whose ceiling the SDK
    would refuse to send unstreamed is streamed and read whole (`get_final_message`);
  - the temperature, top_p and seed are dropped: the API version the SDK sends (2026-10-21)
    refuses all three on every model, so an answer is probable rather than reproducible;
  - `response_format` json_schema becomes structured outputs (`output_config.format`);
    json_object, which Claude has no equivalent for, is asked for in the system prompt (never
    by an assistant prefill, which these models refuse), and the object is cut out of any text
    or fence around it (`json_object_text`);
  - the answer's `stop_reason` becomes a `finish_reason` (max_tokens is "length", so the cut
    answer and condensed retry logic keeps working), and its usage OpenAI's three counts plus
    the cache reads and writes, per model when a refusal fallback served the turn;
  - a refusal no fallback recovered is not an answer: it is raised, once its usage is known, as
    `llm_usage.LLMProviderDeclined` (named, with its category, charged to the item like a
    malformed request), and a stream that declined raises it after its usage chunk, so the
    assistant says "declined" instead of archiving the partial as a finished answer;
  - the SDK's exceptions become `llm_usage.LLMProviderError` in the categories the
    application's pause and the batch jobs' watches already read (a credit exhausted or a spend
    limit reached, a key, the configuration, a rate limit, a timeout, a connection, a server
    error, a bad request),
    by the API's error type first (an error event inside a stream carries HTTP 200), and a
    call that fails after the API began to answer carries what it was billed so far (`usage`,
    `streamed_chars`), which llm_usage records and counts before re-raising.

Per role (`llm_usage.claude_role_of`): bulk on Claude Haiku 5.5 with thinking off (its answer is
the only output billed) at effort medium; write on Claude Opus 5.5 (thinking cannot be turned
off) at effort medium; chat on Claude Sonnet 5.5 at effort low. Opus 5.5 and Sonnet 5.5 are
sent with the server-side refusal fallback (`fallbacks: "default"`); Haiku 5.5 has none. Those
efforts are the roles' own: since 30 October 2026 the admin panel's reasoning effort
(LLM_REASONING_EFFORT) drives Claude too, from low to max, `none` keeping them, and the bulk
role held at high so its thinking stays off (`_effort`). The panel and /health say what each
role is sent (`request_settings`).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from types import SimpleNamespace
from typing import Any

import llm_usage

logger = logging.getLogger("claude-provider")

#: Retries the SDK makes of a call it may retry (a connection error, 408, 409, 429, 5xx, 529),
#: with its own backoff and the server's retry-after. 2, the SDK's default and the OpenAI
#: client's, written out so that a change of the SDK's default cannot move it: a call that
#: fails is then three attempts, as on the OpenAI path, so the batch jobs' ProviderWatch
#: (4 transient failures in a row) keeps meaning the same thing, and the wall clock of a
#: failing call stays bounded by three times its timeout. A refusal (4xx) is never retried.
#: It is the DEFAULT, for a caller that says nothing: a caller that says how many (the
#: OpenAI client it built, `max_retries`, which llm_usage passes on to `create` and `acreate`)
#: is honoured. The extraction builds its client with none (`extraction._SDK_MAX_RETRIES`):
#: an unstreamed request retried after a read timeout is a long answer billed again, out of
#: sight of the meter, and the SDK retries a timeout the same way on both providers.
MAX_RETRIES = 2

#: Above this many output tokens a request is streamed and read whole: the skill's limit for
#: an unstreamed request on every current model (the SDK refuses a large unstreamed request
#: only under its default timeout, and the call sites give their own).
STREAM_ABOVE_TOKENS = 16_000

#: Every current model's output ceiling.
MAX_OUTPUT_TOKENS = 128_000

#: The ceiling of a call that names none.
DEFAULT_MAX_TOKENS = 4096

#: The server-side refusal fallback, `"default"` form: on a policy decline the API runs the same
#: request on the model it recommends for that category, inside the same call. Opus 5.5 and
#: Sonnet 5.5 only (Haiku 5.5 has none, and a `fallbacks` list is a 400 there).
FALLBACK_BETA = "server-side-fallback-2026-07-01"

#: What each model a role can be set to (the defaults, and the previous Opus and Sonnet the
#: price table carries, which LLM_CLAUDE_MODEL_* may name) is sent besides the request itself.
#: Opus 5.5 refuses `{"type": "disabled"}` at every effort and Sonnet 5.5 refuses it too: both
#: think adaptively. Haiku 5.5 takes it at effort high or below. Opus 5 and Sonnet 5 think
#: adaptively when `thinking` is omitted, at effort high by default: sent adaptive and the
#: role's effort, as the defaults are. The server-side fallback where the skill documents its
#: "default" form for the model: Opus 5.5, Opus 5 and Sonnet 5.5, not Sonnet 5 nor Haiku 5.5.
#: Any other Claude model is sent none of these fields (an older one may refuse an effort or
#: a fallback) and is given the thinking room all the same (`_thinks`).
_PROFILES: dict[str, dict[str, Any]] = {
    "claude-haiku-5-5": {"thinking": {"type": "disabled"}, "fallback": False},
    "claude-opus-5-5": {"thinking": {"type": "adaptive"}, "fallback": True},
    "claude-sonnet-5-5": {"thinking": {"type": "adaptive"}, "fallback": True},
    "claude-opus-5": {"thinking": {"type": "adaptive"}, "fallback": True},
    "claude-sonnet-5": {"thinking": {"type": "adaptive"}, "fallback": False},
}

#: Room added to the call site's ceiling when the model may think: thinking counts toward
#: `max_tokens`, and the call sites sized theirs for a model that did not reason (the
#: recommended actions ask for 700 tokens, the self-test for 16). Given to every model not
#: known to have its thinking off, an unprofiled one included: several think by default, and
#: a ceiling is not billed.
THINKING_HEADROOM = {"write": 16_000, "chat": 4_000, "bulk": 4_000}

#: The roles whose system prompt is marked for the prompt cache: the same prompt repeated over
#: thousands of articles (bulk) or a conversation's turns (chat). Not `write`: a few calls with
#: per-scenario prompts, where a cache write never read is a pure 25% premium. A prefix under
#: the model's minimum (512 tokens) is simply not cached, at no cost.
_CACHED_ROLES = frozenset({"bulk", "chat"})

#: The house rule (CLAUDE.md), asked of every answer whichever provider writes it. The
#: character is named, never written, in this file.
NO_EM_DASH_RULE = ("Never write the em dash character (Unicode U+2014): use a comma, a colon "
                   "or a plain hyphen instead.")

#: OpenAI's `response_format` json_object, which Claude has no equivalent for: the skill's
#: documented way, an instruction in the system prompt.
JSON_OBJECT_RULE = ("Answer with one JSON object and nothing else: no text before or after it, "
                    "no Markdown code fence.")

#: Keys of an OpenAI request this module reads; any other is dropped (its NAME logged).
_READ_KEYS = frozenset({"model", "messages", "max_tokens", "max_completion_tokens", "response_format",
                        "stream", "reasoning_effort", "stop", "timeout"})

_EFFORTS = ("low", "medium", "high", "xhigh", "max")

#: stop_reason -> OpenAI's finish_reason.
_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "pause_turn": "stop", "compaction": "stop",
           "tool_use": "tool_calls", "max_tokens": "length", "model_context_window_exceeded": "length",
           "refusal": "content_filter"}

#: The only message matches, for two refusals of the account the API has been known to send
#: as a 400 invalid_request_error, which shared/error-codes.md does not document (its answer
#: for a billing problem is a 402 billing_error): a credit balance too low ("Your credit balance
#: is too low..."), and a spend limit reached, the owner's own in the Console or the usage
#: tier's ("You have reached your specified API usage limits. You will regain access on <date>
#: at 00:00 UTC."). A 400 is charged to every article it meets: without these, the last dollars
#: of a prepaid credit, or a monthly limit, would cost each article of a queue its attempts in
#: seconds, three runs would give every relevant paper up for good, and the monitor would show
#: no pause and no reason.
_CREDIT_BALANCE_TEXTS = ("credit balance",)
_SPEND_LIMIT_TEXTS = ("usage limits", "regain access")

#: The API's error type (`APIStatusError.type`, shared/error-codes.md "Error .type Field") ->
#: category, read before the class and the status. An `error` event inside a stream reaches the
#: caller as a plain `APIStatusError` carrying the stream's HTTP status, 200: only its type says
#: that the API was overloaded (and the call may succeed later) rather than that the request was
#: malformed (and the article is to be charged). `billing_error` is read before these.
_ERROR_TYPES = {
    "invalid_request_error": "bad_request", "request_too_large": "bad_request",
    "authentication_error": "key", "permission_error": "configuration", "not_found_error": "configuration",
    "rate_limit_error": "rate_limit", "timeout_error": "timeout",
    "overloaded_error": "server", "api_error": "server",
}

#: The ceiling of a Claude request is the call site's times this, before any thinking room. The
#: call sites sized theirs on OpenAI's tokenizer, where the whole ceiling is answer; Claude's is
#: another, which may count the same text in more tokens (the skill gives about 30% more for its
#: newer tokenizer over the previous one; the French of these prompts was not measured), so a
#: ceiling taken as it is could cut a 120-word cluster summary under 200 tokens, silently. A
#: ceiling is not billed: the margin costs nothing unless the answer needs it.
TOKENIZER_MARGIN = 1.5

#: Test seams: a callable(timeout) -> client, sync and async. None means the SDK's.
_make_client = None
_make_async_client = None

_clients: dict[str, Any] = {}
_clients_lock = threading.Lock()


def _error(message: str, category: str, status_code: int | None = None) -> llm_usage.LLMProviderError:
    return llm_usage.LLMProviderError(message, category=category, status_code=status_code)


# ── The request ──────────────────────────────────────────────────────────────

def _text_of(content: Any) -> str:
    """The text of a message's content: a string, or OpenAI's list of parts."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type", "text") == "text":
                parts.append(str(part.get("text") or ""))
            else:
                raise _error("Claude: only text content can be sent (an image or a file part was given)",
                             "bad_request")
        return "".join(parts)
    return str(content)


def _content(content: Any) -> Any:
    """A user or assistant message's content as Claude takes it: the string as is, a list of
    text parts as text blocks."""
    if isinstance(content, list):
        return [{"type": "text", "text": _text_of([part])} for part in content]
    return _text_of(content)


def split_messages(messages: Any) -> tuple[list[str], list[dict]]:
    """(system texts, messages): every system (or developer) message lifted out, in order; the
    user and assistant messages kept. Refused locally: a conversation that does not start with
    the user, and one that ends with the assistant (a prefill, which these models refuse)."""
    systems: list[str] = []
    out: list[dict] = []
    for m in messages or []:
        role = (m or {}).get("role")
        if role in ("system", "developer"):
            text = _text_of(m.get("content")).strip()
            if text:
                systems.append(text)
            continue
        if role not in ("user", "assistant"):
            raise _error(f"Claude: a message of role {role!r} cannot be sent", "bad_request")
        out.append({"role": role, "content": _content(m.get("content"))})
    if not out or out[0]["role"] != "user":
        raise _error("Claude: the conversation must start with a user message", "bad_request")
    if out[-1]["role"] != "user":
        raise _error("Claude: the conversation must end with a user message (no assistant prefill)",
                     "bad_request")
    return systems, out


def _schema(response_format: dict) -> dict:
    """OpenAI's json_schema format as a Claude schema, through the SDK's own transformer
    (`additionalProperties: false` on every object, unsupported constraints moved into the
    descriptions)."""
    spec = response_format.get("json_schema") or {}
    schema = spec.get("schema") if isinstance(spec, dict) else None
    if not isinstance(schema, dict):
        raise _error("Claude: a json_schema response_format without a schema", "bad_request")
    return _sdk().transform_schema(schema)


def _profile(model: str) -> dict[str, Any]:
    return _PROFILES.get(llm_usage._model_family(model), {})


def has_server_fallback(model: str) -> bool:
    """Is this model sent with the server-side refusal fallback (`_PROFILES`)?"""
    return bool(_profile(model).get("fallback"))


def _effort(kwargs: dict, role: str, profile: dict[str, Any] | None = None) -> str:
    """The effort sent: the call site's own when it names one; else the admin panel's reasoning
    effort (LLM_REASONING_EFFORT), the owner's decision of 30 October 2026, one setting for both
    providers; else, the panel at `none` or at the API's default, the role's
    (`CLAUDE_ROLE_EFFORT`: bulk medium, write medium, chat low). From the panel, a model sent
    with its thinking off (Haiku 5.5, the bulk role) is held at `high`: above it the thinking
    could not stay off, and the passes over thousands of articles would start paying for it."""
    asked = str(kwargs.get("reasoning_effort") or "").strip().lower()
    if asked in _EFFORTS:
        return asked
    try:
        panel = str(llm_usage.reasoning_effort() or "").strip().lower()
    except Exception:                                        # noqa: BLE001 - the role's, in doubt
        panel = ""
    if panel not in _EFFORTS:
        return llm_usage.CLAUDE_ROLE_EFFORT.get(role, "medium")
    thinking = (profile or {}).get("thinking") or {}
    if thinking.get("type") == "disabled" and panel in ("xhigh", "max"):
        return "high"
    return panel


def _thinking_of(profile: dict[str, Any], effort: str) -> dict[str, str] | None:
    """The `thinking` sent: the profile's, except a disabled one at an effort above high (a
    400 there), which is left to the model's default; None sends nothing."""
    thinking = profile.get("thinking")
    if thinking and thinking["type"] == "disabled" and effort in ("xhigh", "max"):
        return None
    return thinking


def _thinks(thinking: dict[str, str] | None) -> bool:
    """Whether the model may think, so its ceiling needs the room: anything but a thinking
    sent disabled. Nothing sent means the model's default, which is to think on Opus 5, Sonnet
    5 and every 5.5 model."""
    return thinking is None or thinking["type"] != "disabled"


def sent_settings(request: dict) -> dict[str, Any]:
    """What a built Claude request (`build_request`) carries besides its text: `effort` (None:
    none sent, the model's default), `thinking` ("off", "adaptive", or "default" when none is
    sent) and `fallback` (the server-side refusal fallback). A fallback model runs the same
    request, at the same effort."""
    thinking = request.get("thinking")
    return {"effort": (request.get("output_config") or {}).get("effort"),
            "thinking": ("default" if not thinking
                         else "off" if thinking.get("type") == "disabled" else thinking.get("type")),
            "fallback": bool(request.get("fallbacks"))}


def request_settings(model: str) -> dict[str, Any]:
    """What a request of the call sites (none sends an effort) to this Claude model is sent
    besides its own text, read off the request `build_request` makes (`sent_settings`). For the
    admin panel, /health and the records that name an extractor (scripts/gold_standard.py),
    which say the effort each Claude role is sent, the panel's own when it sets one."""
    request, _, _ = build_request({"model": model, "messages": [{"role": "user", "content": "."}]})
    return sent_settings(request)


def build_request(kwargs: dict) -> tuple[dict, bool, bool]:
    """(the Claude request, whether to stream it, whether a JSON object was asked for) for an
    OpenAI chat request. Pure: no SDK call, no key read (the SDK is imported only for a
    json_schema format, whose schema it transforms)."""
    model = str(kwargs.get("model") or "")
    role = llm_usage.claude_role_of(model) or "bulk"
    profile = _profile(model)
    systems, messages = split_messages(kwargs.get("messages"))

    response_format = kwargs.get("response_format")
    rf_type = response_format.get("type") if isinstance(response_format, dict) else None
    json_object = rf_type == "json_object"
    output_config: dict[str, Any] = {}
    if rf_type == "json_schema":
        output_config["format"] = {"type": "json_schema", "schema": _schema(response_format)}
    elif rf_type not in (None, "text", "json_object"):
        raise _error(f"Claude: response_format {rf_type!r} cannot be translated", "bad_request")

    rules = [NO_EM_DASH_RULE] + ([JSON_OBJECT_RULE] if json_object else [])
    block: dict[str, Any] = {"type": "text", "text": "\n\n".join([*systems, *rules])}
    if role in _CACHED_ROLES:
        block["cache_control"] = {"type": "ephemeral"}

    ceiling = kwargs.get("max_completion_tokens") or kwargs.get("max_tokens") or DEFAULT_MAX_TOKENS
    try:
        ceiling = max(1, int(ceiling))
    except (TypeError, ValueError):
        ceiling = DEFAULT_MAX_TOKENS
    ceiling = math.ceil(ceiling * TOKENIZER_MARGIN)
    effort = _effort(kwargs, role, profile)
    thinking = _thinking_of(profile, effort)
    if _thinks(thinking):
        ceiling += THINKING_HEADROOM.get(role, 0)

    request: dict[str, Any] = {"model": model, "max_tokens": min(ceiling, MAX_OUTPUT_TOKENS),
                               "system": [block], "messages": messages}
    if profile:
        output_config["effort"] = effort
        if thinking:
            request["thinking"] = dict(thinking)
        if profile.get("fallback"):
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"
    if output_config:
        request["output_config"] = output_config
    stop = kwargs.get("stop")
    if stop:
        request["stop_sequences"] = [stop] if isinstance(stop, str) else [str(s) for s in stop]
    dropped = sorted(str(k) for k in kwargs if k not in _READ_KEYS)
    if dropped:
        logger.debug(f"Claude request for {model}: not sent: {', '.join(dropped)}")
    stream = bool(kwargs.get("stream")) or request["max_tokens"] > STREAM_ABOVE_TOKENS
    return request, stream, json_object


# ── The answer ───────────────────────────────────────────────────────────────

def strip_fence(text: str) -> str:
    """A JSON answer wrapped whole in one Markdown code fence, without it; any other text as is."""
    s = (text or "").strip()
    if len(s) < 6 or not (s.startswith("```") and s.endswith("```")):
        return text
    inner = s[3:-3]
    newline = inner.find("\n")
    if newline != -1:
        tag = inner[:newline].strip()            # ```json, or a bare ```
        if not tag or tag.isalnum():
            inner = inner[newline + 1:]
    return inner.strip()


def json_object_text(text: str, model: str = "") -> str:
    """The JSON object of an answer asked for as one (`response_format` json_object): the text
    without a fence wrapped round the whole of it (`strip_fence`); when that is not JSON, the
    span from its first brace to its last, when THAT parses. Else the text as is, logged with
    its first characters: the call site's parser says what it says, and the log says what the
    model wrote.

    The system prompt asks for the object and nothing else, and Claude mostly complies; but
    on 30 October 2026 seven articles of the extraction failed, again and again, on "Expecting
    value: line 1 column 1 (char 0)": a sentence before the object, or a fence followed by a
    note, which `strip_fence` (the WHOLE answer fenced) leaves alone. OpenAI's json_object mode
    guaranteed the object; here the text around it is cut instead."""
    s = strip_fence(text)
    try:
        json.loads(s)
        return s
    except (TypeError, ValueError):
        pass
    start, end = (s or "").find("{"), (s or "").rfind("}")
    if 0 <= start < end:
        candidate = s[start:end + 1]
        try:
            json.loads(candidate)
            return candidate
        except ValueError:
            pass
    head = " ".join((s or "").split())[:80]
    logger.warning(f"Claude ({model or 'unknown model'}): an answer asked as one JSON object is not "
                   f"JSON ({len(s or '')} characters): {head!r}")
    return s


def _num(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def usage_of(message: Any, requested_model: str) -> SimpleNamespace:
    """The usage of an answer in OpenAI's three counts, with the cache reads and writes and a
    row per model (`by_model`). The prompt is the whole prompt: Claude's `input_tokens` is only
    its uncached part. `usage.iterations`, when present, is the per-attempt truth: the top-level
    figures cover only the attempt that served the answer, and a declined attempt before a
    fallback is billed too."""
    usage = getattr(message, "usage", None)
    entries = list(getattr(usage, "iterations", None) or []) if usage is not None else []
    if not entries and usage is not None:
        entries = [usage]
    per_model: dict[str, dict[str, Any]] = {}
    for entry in entries:
        model = str(getattr(entry, "model", None) or (getattr(message, "model", None)
                                                      if entry is usage else None) or requested_model)
        uncached = _num(getattr(entry, "input_tokens", 0))
        read = _num(getattr(entry, "cache_read_input_tokens", 0))
        write = _num(getattr(entry, "cache_creation_input_tokens", 0))
        row = per_model.setdefault(model, {"model": model, "prompt_tokens": 0, "completion_tokens": 0,
                                           "cache_read_tokens": 0, "cache_write_tokens": 0})
        row["prompt_tokens"] += uncached + read + write
        row["completion_tokens"] += _num(getattr(entry, "output_tokens", 0))
        row["cache_read_tokens"] += read
        row["cache_write_tokens"] += write
    rows = list(per_model.values())
    prompt = sum(r["prompt_tokens"] for r in rows)
    completion = sum(r["completion_tokens"] for r in rows)
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion,
                           cache_read_tokens=sum(r["cache_read_tokens"] for r in rows),
                           cache_write_tokens=sum(r["cache_write_tokens"] for r in rows),
                           by_model=rows)


def _refusal_category(message: Any) -> str | None:
    details = getattr(message, "stop_details", None)
    return getattr(details, "category", None) if details is not None else None


def fallback_served(message: Any) -> bool:
    """Whether a fallback model, not the one requested, served this answer: a `fallback_message`
    entry in `usage.iterations`, the signal the API documents (a turn served by the fallback
    from its start carries no fallback block), on an answer that is not a refusal (a fallback
    model can decline too)."""
    if getattr(message, "stop_reason", None) == "refusal":
        return False
    usage = getattr(message, "usage", None)
    entries = getattr(usage, "iterations", None) if usage is not None else None
    return any(getattr(entry, "type", None) == "fallback_message" for entry in (entries or []))


def to_completion(message: Any, requested_model: str, json_object: bool = False,
                  request: dict | None = None) -> SimpleNamespace:
    """A Claude message as the OpenAI completion the call sites read. The text is the text
    blocks in order (thinking, redacted thinking and fallback markers are not text); a refusal
    has none, even after a partial.

    For a record of what wrote it (`llm_usage.provenance`): `model` is the model that SERVED
    the answer, as the API names it (a refusal fallback answers on another model inside the
    same call), `requested_model` the one asked for, `fallback_from` the requested model when a
    fallback served (else None), and `sent` what the request carried besides its text
    (`sent_settings`: the effort and the thinking actually sent), None when not given."""
    stop = getattr(message, "stop_reason", None)
    text = "".join(str(getattr(b, "text", "") or "") for b in (getattr(message, "content", None) or [])
                   if getattr(b, "type", None) == "text")
    if stop == "refusal":
        logger.warning(f"Claude ({getattr(message, 'model', None) or requested_model}) declined the "
                       f"request (refusal, category {_refusal_category(message)!r})")
        text = ""
    elif json_object:
        text = json_object_text(text, str(getattr(message, "model", None) or requested_model))
    return SimpleNamespace(
        id=getattr(message, "id", None), object="chat.completion", provider="anthropic",
        model=str(getattr(message, "model", None) or requested_model), stop_reason=stop,
        requested_model=requested_model,
        fallback_from=requested_model if fallback_served(message) else None,
        sent=sent_settings(request) if request is not None else None,
        choices=[SimpleNamespace(index=0, finish_reason=_FINISH.get(stop or "", "stop"),
                                 message=SimpleNamespace(role="assistant", content=text))],
        usage=usage_of(message, requested_model))


def _chunk(model: str, content: str | None = None, finish_reason: str | None = None,
           usage: Any = None, last: bool = False) -> SimpleNamespace:
    """One OpenAI stream chunk: a piece of text, the finish, or the closing usage (no choices,
    which the stream consumers skip)."""
    choices = [] if last else [SimpleNamespace(index=0, finish_reason=finish_reason,
                                               delta=SimpleNamespace(role=None, content=content))]
    return SimpleNamespace(object="chat.completion.chunk", model=model, choices=choices, usage=usage)


def _final_chunks(final: Any, model: str) -> list[SimpleNamespace]:
    stop = getattr(final, "stop_reason", None)
    return [_chunk(model, finish_reason=_FINISH.get(stop or "", "stop")),
            _chunk(model, usage=usage_of(final, model), last=True)]


def declined(message: Any, requested_model: str, *, with_usage: bool = True) -> llm_usage.LLMProviderDeclined | None:
    """The error a refusal is raised as, or None for an answer. A refusal no fallback recovered
    (Haiku 5.5 has none; Sonnet 5.5's and Opus 5.5's do not retry every category) has no answer
    to hand over: an empty text failed the JSON call sites as "Expecting value: line 1 column 1",
    and a streamed partial ended in `done`, archived as a finished answer, though the skill says
    to discard it. The error names the model and the category, and carries the usage (the input
    and any partial output are billed) for the meter (`with_usage`; a stream has already handed
    its usage chunk to its meter, so it raises without)."""
    if getattr(message, "stop_reason", None) != "refusal":
        return None
    model = str(getattr(message, "model", None) or requested_model)
    category = _refusal_category(message)
    logger.warning(f"Claude ({model}) declined the request (refusal, category {category!r})")
    return llm_usage.LLMProviderDeclined(
        f"Claude ({model}) declined the request (refusal, category {category or 'unspecified'}): "
        "rephrase it, or switch the provider back to OpenAI from the admin panel",
        refusal_category=category, usage=usage_of(message, requested_model) if with_usage else None)


def _raise_if_declined(message: Any, requested_model: str, *, with_usage: bool = True) -> None:
    refusal = declined(message, requested_model, with_usage=with_usage)
    if refusal is not None:
        raise refusal


# ── The errors ───────────────────────────────────────────────────────────────

def _error_type(exc: BaseException) -> str | None:
    """The API's error type of an `APIStatusError`: its `.type`, which the SDK reads from the
    documented body (`{"type": "error", "error": {"type": ...}}`), else a bare `{"type": ...}`
    body's own."""
    said = getattr(exc, "type", None)
    if isinstance(said, str) and said:
        return said
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        inner = body.get("error")
        if isinstance(inner, dict) and isinstance(inner.get("type"), str):
            return inner["type"]
        if isinstance(body.get("type"), str) and body["type"] != "error":
            return body["type"]
    return None


def _api_message(exc: BaseException, fallback: str) -> str:
    """The API's own sentence (`error.message` of the documented body), else `fallback`."""
    body = getattr(exc, "body", None)
    inner = body.get("error") if isinstance(body, dict) else None
    said = inner.get("message") if isinstance(inner, dict) else None
    return said.strip() if isinstance(said, str) and said.strip() else fallback


def _transport_category(exc: BaseException) -> str | None:
    """A transport failure the SDK lets through unwrapped while a stream is read (its retries
    wrap only the opening of the request): a read timeout, a connection dropped mid-answer.
    Matched by class name along the MRO, as llm_usage does, so the SDK's HTTP package is never
    imported here."""
    names = {c.__name__ for c in type(exc).__mro__}
    if "TimeoutException" in names:
        return "timeout"
    if "TransportError" in names:
        return "connection"
    return None


def _translate(exc: BaseException, model: str) -> llm_usage.LLMProviderError | None:
    """The SDK's exception as an `LLMProviderError`, or None when it is not the SDK's (it then
    propagates as it is). An `APIStatusError` is read by its error type first (an error event in
    a stream carries the stream's HTTP status, 200, and a plain `APIStatusError`), then by its
    class and status; the 402 the API documents for a billing problem has no class and is read
    from its status and type."""
    if isinstance(exc, llm_usage.LLMProviderError):
        return None
    try:
        import anthropic
    except ImportError:
        return None
    if isinstance(exc, TypeError):
        # The SDK refused a parameter of the request before sending it: an installed release
        # older than the floor of requirements.txt. Every call would fail the same way.
        return _error(f"Claude ({model}): configuration: the installed anthropic package does not take "
                      f"this request ({str(exc)[:200]}); upgrade it", "configuration")
    if not isinstance(exc, anthropic.AnthropicError):
        transport = _transport_category(exc)
        if transport is None:
            return None
        return _error(f"Claude ({model}): {transport}: {type(exc).__name__}: {str(exc)[:300]}", transport)
    status = getattr(exc, "status_code", None)
    request_id = getattr(exc, "request_id", None)
    detail = str(getattr(exc, "message", None) or exc)
    where = f" [request {request_id}]" if request_id else ""
    if isinstance(exc, anthropic.APITimeoutError):
        category = "timeout"
    elif isinstance(exc, anthropic.APIConnectionError):
        category = "connection"
    elif isinstance(exc, anthropic.APIResponseValidationError):
        category = "server"
    elif isinstance(exc, anthropic.APIStatusError):
        kind = _error_type(exc)
        said = " ".join(str(x) for x in (status if status != 200 else None, kind) if x)
        code = status if isinstance(status, int) and status >= 400 else None
        lowered = detail.lower()
        refused_400 = isinstance(exc, anthropic.BadRequestError) or kind == "invalid_request_error"
        if refused_400 and any(t in lowered for t in _SPEND_LIMIT_TEXTS):
            # The API's own sentence says when access returns: kept, it carries no key.
            return llm_usage.LLMProviderQuotaExhausted(
                f"{llm_usage.SPEND_LIMIT_MARKER} (Anthropic {said}: {_api_message(exc, detail)[:200]}): "
                f"raise the spend limit in the Anthropic Console, or switch the provider back to "
                f"OpenAI from the admin panel{where}", status_code=code)
        if status == 402 or kind == "billing_error" or (
                refused_400 and any(t in lowered for t in _CREDIT_BALANCE_TEXTS)):
            return llm_usage.LLMProviderQuotaExhausted(
                f"{llm_usage.CREDIT_EXHAUSTED_MARKER} (Anthropic {said}): top up the Anthropic "
                f"credit, or switch the provider back to OpenAI from the admin panel{where}",
                status_code=code)
        if kind in _ERROR_TYPES:
            category = _ERROR_TYPES[kind]
        elif isinstance(exc, anthropic.AuthenticationError):
            category = "key"
        elif isinstance(exc, (anthropic.PermissionDeniedError, anthropic.NotFoundError)):
            category = "configuration"
        elif isinstance(exc, anthropic.RateLimitError):
            category = "rate_limit"
        elif isinstance(exc, (anthropic.InternalServerError, anthropic.OverloadedError,
                              anthropic.ServiceUnavailableError, anthropic.DeadlineExceededError,
                              anthropic.ConflictError)) or (isinstance(status, int) and status >= 500):
            category = "server"
        elif isinstance(status, int) and status >= 400:  # 400, 413, 422 and any other 4xx: the request
            category = "bad_request"
        else:
            # An error inside a stream the API had accepted (HTTP 200) whose type says nothing
            # this module knows: the request was taken, so the failure is the provider's.
            category = "server"
        if kind and kind not in detail:
            detail = f"{kind}: {detail}"
    else:                                        # credentials that could not be loaded, and the like
        category = "configuration"
    return _error(f"Claude ({model}): {category}: {detail[:300]}{where}", category,
                  status if isinstance(status, int) and status >= 400 else None)


#: An upper bound of a Claude model's output speed, in tokens per second, above every published
#: figure (fast mode included): what a stream that failed mid-thought may have written per
#: second it ran (`_seen`).
OUTPUT_TOKENS_PER_S_BOUND = 250


def _seen(stream: Any, model: str, request: dict | None = None,
          started: float | None = None) -> tuple[Any, int, int]:
    """What a stream that failed after it opened had been billed, as far as the API said: the
    usage of its message so far (from `message_start`: the whole prompt with its cache reads and
    writes), the characters of output (text and thinking) received since, and, for a request
    that lets the model think (`_thinks`: its thinking is streamed as empty blocks,
    display "omitted", billed as output no character shows), the bound of the output it may have written unseen
    since `started` (`time.monotonic()` when the stream was opened): its seconds times
    `OUTPUT_TOKENS_PER_S_BOUND`, never more than the request's `max_tokens`. (None, 0, 0) when
    the API had sent nothing yet."""
    try:
        snapshot = stream.current_message_snapshot
    except Exception:                            # noqa: BLE001 - nothing yet (the SDK asserts), or no snapshot
        return None, 0, 0
    if snapshot is None:
        return None, 0, 0
    chars = 0
    for block in getattr(snapshot, "content", None) or []:
        for field in ("text", "thinking"):
            piece = getattr(block, field, None)
            if isinstance(piece, str):
                chars += len(piece)
    bound = 0
    if started is not None and _thinks((request or {}).get("thinking")):
        elapsed = max(0.0, time.monotonic() - started)
        bound = min(int((request or {}).get("max_tokens") or 0), math.ceil(elapsed * OUTPUT_TOKENS_PER_S_BOUND))
    return usage_of(snapshot, model), chars, bound


def _raise_translated(exc: BaseException, model: str, seen: tuple[Any, int, int] = (None, 0, 0)):
    """Raise the exception translated (`_translate`), carrying what the call had been billed
    when it failed after the API began to answer (`seen`, from `_seen`): llm_usage records it
    before re-raising, so a stream cut by an error still counts toward the daily ceiling."""
    translated = _translate(exc, model)
    target = translated if translated is not None else exc
    usage, chars, bound = seen
    if (isinstance(target, llm_usage.LLMProviderError) and target.usage is None
            and (usage is not None or chars)):
        target.usage, target.streamed_chars = usage, chars
        target.output_bound_tokens = bound
    if translated is None:
        raise exc
    raise translated from exc


# ── The client ───────────────────────────────────────────────────────────────

def _sdk():
    try:
        import anthropic
    except ImportError:
        raise _error("Claude: the anthropic package is not installed on the server",
                     "configuration") from None
    return anthropic


def _api_key() -> str:
    """ANTHROPIC_API_KEY, required: the SDK would otherwise look for other credentials (a token,
    a profile on disk), and the server must call with the key it was given or not at all."""
    key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if not key:
        raise _error("Claude: key: ANTHROPIC_API_KEY is not set on the server", "key")
    return key


def _retries(max_retries: Any) -> int | None:
    """The caller's retries, a whole number from 0, or None when it said none (MAX_RETRIES
    then applies). Pure."""
    if isinstance(max_retries, bool) or not isinstance(max_retries, int):
        return None
    return max(0, max_retries)


def _with_retries(client: Any, retries: int | None) -> Any:
    """A client from a test seam with the caller's retries, when it takes them (the SDK's
    `with_options`); a fake without that method is handed back as it is."""
    if retries is None:
        return client
    with_options = getattr(client, "with_options", None)
    return with_options(max_retries=retries) if callable(with_options) else client


def _client(timeout: float | None, max_retries: int | None = None):
    """The process's client (one per key: a rotated key replaces it), with this call's timeout
    and the caller's retries (`max_retries`, MAX_RETRIES when None)."""
    key = _api_key()
    retries = _retries(max_retries)
    if _make_client is not None:
        return _with_retries(_make_client(timeout), retries)
    anthropic = _sdk()
    fingerprint = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    with _clients_lock:
        client = _clients.get(fingerprint)
        if client is None:
            _clients.clear()
            client = _clients[fingerprint] = anthropic.Anthropic(api_key=key, max_retries=MAX_RETRIES)
    options: dict[str, Any] = {}
    if timeout:
        options["timeout"] = timeout
    if retries is not None and retries != MAX_RETRIES:
        options["max_retries"] = retries
    return client.with_options(**options) if options else client


def _async_client(timeout: float | None, max_retries: int | None = None):
    """A client for one async call, closed when the call (or its stream) ends: an async client
    is tied to the event loop it first ran on. The caller's retries as in `_client`."""
    key = _api_key()
    retries = _retries(max_retries)
    if _make_async_client is not None:
        return _with_retries(_make_async_client(timeout), retries)
    anthropic = _sdk()
    options: dict[str, Any] = {"api_key": key, "max_retries": MAX_RETRIES if retries is None else retries}
    if timeout:
        options["timeout"] = timeout
    return anthropic.AsyncAnthropic(**options)


# ── The calls ────────────────────────────────────────────────────────────────

class _Stream:
    """A Claude stream as OpenAI chunks: one per piece of text, then the finish (its
    finish_reason), then the usage. Opened before it is handed back, so a refused key, an
    exhausted credit or a rate limit is raised by the call, as OpenAI raises it. A refusal is
    raised after the usage chunk (`declined`): the meter has the usage, and the consumer an
    error instead of an end, so a declined partial is never taken for a finished answer."""

    def __init__(self, manager: Any, stream: Any, model: str, request: dict | None = None,
                 started: float | None = None):
        self._manager, self._stream, self._model = manager, stream, model
        self._request, self._started = request, started

    def __iter__(self):
        try:
            for text in self._stream.text_stream:
                if text:
                    yield _chunk(self._model, content=text)
            final = self._stream.get_final_message()
        except Exception as exc:                 # noqa: BLE001 - translated, or re-raised as is
            _raise_translated(exc, self._model, _seen(self._stream, self._model, self._request, self._started))
        else:
            yield from _final_chunks(final, self._model)
            _raise_if_declined(final, self._model, with_usage=False)
        finally:
            self.close()

    def close(self) -> None:
        manager, self._manager = self._manager, None
        if manager is not None:
            try:
                manager.__exit__(None, None, None)
            except Exception as e:               # noqa: BLE001 - closing never fails a call
                logger.debug(f"Claude stream close: {type(e).__name__}")


class _AsyncStream:
    """Async twin of `_Stream`; it closes its call's client when it ends."""

    def __init__(self, manager: Any, stream: Any, model: str, client: Any, request: dict | None = None,
                 started: float | None = None):
        self._manager, self._stream, self._model, self._client = manager, stream, model, client
        self._request, self._started = request, started

    async def __aiter__(self):
        try:
            async for text in self._stream.text_stream:
                if text:
                    yield _chunk(self._model, content=text)
            final = await self._stream.get_final_message()
        except Exception as exc:                 # noqa: BLE001 - translated, or re-raised as is
            _raise_translated(exc, self._model, _seen(self._stream, self._model, self._request, self._started))
        else:
            for chunk in _final_chunks(final, self._model):
                yield chunk
            _raise_if_declined(final, self._model, with_usage=False)
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        manager, self._manager = self._manager, None
        client, self._client = self._client, None
        for closing in ((manager.__aexit__(None, None, None) if manager is not None else None),
                        (_close_async(client) if client is not None else None)):
            if closing is None:
                continue
            try:
                await closing
            except Exception as e:               # noqa: BLE001 - closing never fails a call
                logger.debug(f"Claude stream close: {type(e).__name__}")


async def _close_async(client: Any) -> None:
    close = getattr(client, "close", None)
    if close is not None:
        result = close()
        if hasattr(result, "__await__"):
            await result


def create(kwargs: dict, timeout: float | None = None, max_retries: int | None = None):
    """An OpenAI chat request answered by Claude: an OpenAI-shaped completion, or for a call
    that asked to stream, an iterator of OpenAI-shaped chunks (`_Stream`). A refusal is raised
    (`declined`), with its usage; so is a stream read here that fails after it opened, with what
    it had been billed (`_seen`). `max_retries`: the SDK's retries the caller asked for (its
    OpenAI client's), MAX_RETRIES when None."""
    request, stream, json_object = build_request(kwargs)
    model = request["model"]
    client = _client(timeout, max_retries)
    started = time.monotonic()
    try:
        if kwargs.get("stream"):
            manager = client.beta.messages.stream(**request)
            return _Stream(manager, manager.__enter__(), model, request, started)
        if stream:
            with client.beta.messages.stream(**request) as s:
                try:
                    message = s.get_final_message()
                except Exception as exc:         # noqa: BLE001 - translated, or re-raised as is
                    _raise_translated(exc, model, _seen(s, model, request, started))
        else:
            message = client.beta.messages.create(**request)
    except Exception as exc:                     # noqa: BLE001 - translated, or re-raised as is
        _raise_translated(exc, model)
    _raise_if_declined(message, model)
    return to_completion(message, model, json_object, request)


async def acreate(kwargs: dict, timeout: float | None = None, max_retries: int | None = None):
    """Async twin of `create`."""
    request, stream, json_object = build_request(kwargs)
    model = request["model"]
    client = _async_client(timeout, max_retries)
    handed_over = False
    started = time.monotonic()
    try:
        if kwargs.get("stream"):
            manager = client.beta.messages.stream(**request)
            opened = await manager.__aenter__()
            handed_over = True
            return _AsyncStream(manager, opened, model, client, request, started)
        if stream:
            async with client.beta.messages.stream(**request) as s:
                try:
                    message = await s.get_final_message()
                except Exception as exc:         # noqa: BLE001 - translated, or re-raised as is
                    _raise_translated(exc, model, _seen(s, model, request, started))
        else:
            message = await client.beta.messages.create(**request)
    except Exception as exc:                     # noqa: BLE001 - translated, or re-raised as is
        _raise_translated(exc, model)
    finally:
        if not handed_over:
            try:
                await _close_async(client)
            except Exception as e:               # noqa: BLE001 - closing never fails a call
                logger.debug(f"Claude client close: {type(e).__name__}")
    _raise_if_declined(message, model)
    return to_completion(message, model, json_object, request)
