"""Token accounting, a master switch and a daily budget for every OpenAI call.

The app made LLM calls from about thirty places and recorded NOTHING: no call site
read `response.usage`, so the only signal that something was spending was the invoice.
Two token leaks had already been found and fixed by reading code (see the comments in
`main.py` around the PICO worker) because there was no other way to find them.

Every call site constructs its client with a local `from openai import OpenAI as X`.
That single shared line is the seam: point those imports here instead and each call is
metered, without touching the calls themselves.

    from llm_usage import MeteredOpenAI as OpenAI      # was: from openai import OpenAI

`MeteredOpenAI` returns a real client whose `chat.completions.create` and
`embeddings.create` record `response.usage` into the `llm_usage` table, tagged with the
name of the function that built the client. Everything else on the client is untouched.

That seam carries two more things, both of which exist because the call sites are many
and the model is one setting: the model NAME each job uses (`model_for`, so that a switch
is an environment variable rather than an edit in twenty files) and the request SHAPE the
named model accepts (`shape_chat_kwargs`, because the gpt-5 generation refuses the
`max_tokens` and the `temperature` that the gpt-4 generation required). A chat request is
therefore rewritten on its way out; an embedding request is not.

Four controls. The first three are off by default; the fourth, the cost ceiling, is ON,
because the owner decided on 29 October 2026, after a day that cost five times the weekly
average, that a day of OpenAI calls must never cost more than ten dollars (of chat calls, the
same day's second decision, below):

  OPENAI_ENABLED=0             refuse every call, immediately, without a request.
  LLM_DAILY_TOKEN_BUDGET=N     refuse a chat call once N tokens of chat calls have been
                               recorded since midnight UTC (0 = no budget, the default).
  LLM_USAGE_LOGGING=0          stop recording (the accounting itself, not the calls).
  LLM_DAILY_COST_BUDGET_USD=X  refuse a chat call once the chat calls recorded since
                               midnight in Geneva (Europe/Zurich, LLM_BUDGET_TIMEZONE) have
                               cost X dollars at the prices of `DEFAULT_PRICES_USD_PER_MTOK`
                               (overridable with LLM_PRICES_JSON). 10 by default, 0 for no
                               ceiling, and a value that cannot be read means the default,
                               never no ceiling. Chat calls resume by themselves at the next
                               midnight.

The two daily ceilings (the tokens and the dollars) count and refuse the CHAT calls only: the
roles bulk, write and chat of `_MODEL_ROLES`, whatever model answers them. An embedding call
is never refused by them and never counts toward them; it is still metered (its rows, and
`embedding_spend_today_usd`). The owner decided it on 29 October 2026 ("no limits/ceiling for
the embeddings, only for the other usages of LLMs"): that morning the overnight extraction had
spent the ten dollars, and from then on the ceiling refused every call, the embeddings
included, so a new search could not be scored all day (the semantic score needs the vectors),
for embeddings that cost about 1.50 dollars a day in all.

And a fifth, off by default: OPENAI_PAUSED, the emergency brake of the admin panel, which
refuses every call while it is on, the embeddings included (`LLMAdminPaused`): it is the
owner's stop switch, not a ceiling. The brake, the cost ceiling and the reasoning effort can be
changed from the admin panel at run time (runtime_settings, PUT /admin/limits): an override
there wins over the environment until it is reset.

A refusal raises `LLMCallBlocked` (`LLMCostCeilingReached` for the ceiling, which says
when calls resume). Call sites already wrap their LLM calls in
`try/except Exception`, so a blocked call degrades to "this feature is unavailable"
rather than a 500 - the same shape as an API outage, which is what a spend freeze is.

Streams are metered too. The API reports the usage of a stream only when asked
(`stream_options={"include_usage": True}`), in one final chunk that carries `usage` and
an empty `choices`. A streamed request is sent with that option, the iterator handed back
passes every chunk through and records the usage once the stream ends (consumed or
abandoned), and the consumers skip a chunk without choices (`_answer_events`,
api/assistant.py). A stream the API answered without a usage chunk is still a row at zero
tokens, so the gap is visible in the table rather than absent from it. The assistant's
streamed answers were the one spender the daily budget could not see.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from datetime import date, datetime, time as dtime, timedelta, timezone

# The admin panel's overrides (PUT /admin/limits): the daily cost ceiling, the emergency brake
# and the reasoning effort are read through it. A top-level module that imports nothing of the
# application at module level, so this import cannot form a cycle.
import runtime_settings

logger = logging.getLogger("llm-usage")


# ── Which model does which job ───────────────────────────────────────────────
# The model name was written out at 27 call sites, which is why two of them were still
# on gpt-4o-mini long after everything else had moved on: upgrading meant finding and
# editing all 27, so in practice nobody did. Here they are named by JOB, so that a job
# whose economics differ can be moved on its own.
#
# The three jobs happen to share one model today. gpt-5.6-luna is cheaper per token than
# the gpt-4.1-mini it replaces for `bulk` and `chat` ($0.20/$1.20 per million against
# $0.40/$1.60) and an order of magnitude cheaper than the gpt-4.1 it replaces for
# `write` ($2.00/$8.00), so there is no longer a cost argument for a smaller model on the
# bulk path. What still separates the jobs is how hard the model is asked to think, and
# that is `reasoning_effort` below, not the name.
#
# Changing a model INVALIDATES any measurement made against the old one. The gold
# standard records which model it validated (scripts/gold_standard.py), and the figures
# it produced do not carry over to a different one.
_MODEL_ROLES = {
    # Per-article work over the whole corpus: PICO, concepts, epidemiological parameters,
    # cluster summaries, query translation. Thousands of calls, so cost dominates and the
    # output is consumed by code rather than read.
    "bulk": ("LLM_MODEL_BULK", "gpt-5.6-luna"),
    # Prose a person reads and may quote: the evidence brief, the recommended actions,
    # the variables and model spec. Few calls, and the quality is the product.
    "write": ("LLM_MODEL_WRITE", "gpt-5.6-luna"),
    # The assistant's answers. Interactive, so latency counts as much as quality. These
    # two call sites were the ones left on gpt-4o-mini.
    "chat": ("LLM_MODEL_CHAT", "gpt-5.6-luna"),
    # CAREFUL. Every vector already in document_chunk.embedding was produced by this
    # model at 1536 dimensions, and vectors from two models are not comparable. Changing
    # it means re-embedding the entire corpus. A model of a different dimension fails
    # loudly on insert (the column is vector(1536)), which is the good case; one of the
    # SAME dimension would silently degrade every similarity in the database.
    "embedding": ("EMBEDDING_MODEL", "text-embedding-3-small"),
}

#: The roles the daily ceilings (LLM_DAILY_COST_BUDGET_USD, LLM_DAILY_TOKEN_BUDGET) count and
#: refuse: every chat model's. The embedding role is outside them, by the owner's decision of
#: 29 October 2026 (see the module docstring); the pause a ceiling's refusal sets holds these
#: roles only (api/core.py, `_pause_after_llm_error`).
CHAT_ROLES = ("bulk", "write", "chat")
EMBEDDING_ROLE = "embedding"


def model_for(role: str) -> str:
    """The model to use for a job, overridable per role by environment variable.

    Read at CALL time, not at import: a deployment can change a model and restart the
    API without a code change, which is the point of having this at all."""
    try:
        var, default = _MODEL_ROLES[role]
    except KeyError:
        raise ValueError(f"unknown model role {role!r}; known: {sorted(_MODEL_ROLES)}") from None
    return os.getenv(var) or default


def models_in_use() -> dict[str, str]:
    """What every role resolves to right now. Reported by /health so a deployment can be
    asked which models it is actually running, and recorded by any measurement that
    depends on them."""
    return {role: model_for(role) for role in _MODEL_ROLES}


# ── The request shape each generation of model accepts ───────────────────────
# gpt-4.1 took `max_tokens` and any `temperature`. The gpt-5 generation takes neither:
# `max_tokens` is refused outright (400 "Unsupported parameter ... use
# `max_completion_tokens` instead"), and a temperature other than the default is refused
# while the model is reasoning - which it does by default, at effort "medium".
#
# Twenty call sites pass `max_tokens` and most pass a temperature. Pointing LLM_MODEL_*
# at a gpt-5 model without translating the request would therefore 400 EVERY LLM call in
# the application, and each one would disappear into its own `except Exception` branch:
# no PICO, no brief, no assistant, no error page, just features that quietly return
# nothing. So the translation lives here, in the one place every call already passes
# through, for the same reason the model names do: a call site expresses an intent (a
# ceiling on the answer, a low temperature) that does not change when the generation
# answering it changes, and a switch that needs a twenty-file edit does not get made.

#: Families that still take the old shape. A closed set: everything released since
#: (gpt-5, gpt-6, the o-series) takes the new one, so an UNKNOWN name is assumed new.
#: That is the direction the API moved, and a wrong guess either way costs one refused
#: request and a repair learned from it - see `_create_with_repair`.
_LEGACY_REQUEST_SHAPE = ("gpt-4", "gpt-3.5", "chatgpt-4o", "text-davinci", "davinci",
                         "babbage", "curie", "ada")

#: Parameters the gpt-5 generation only accepts while it is NOT reasoning.
_SAMPLING_PARAMS = ("temperature", "top_p", "presence_penalty", "frequency_penalty")

#: Efforts the gpt-5 generation accepts, cheapest first.
_REASONING_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")


def _model_family(model: str) -> str:
    """A model name reduced to what the prefixes below can be matched against: no
    provider prefix (`openai/gpt-5.6-luna`), no fine-tuning wrapper (`ft:gpt-4.1:org`)."""
    m = (model or "").strip().lower().rsplit("/", 1)[-1]
    return m[3:] if m.startswith("ft:") else m


def legacy_request_shape(model: str) -> bool:
    """True if this model wants `max_tokens` and accepts a free temperature."""
    return _model_family(model).startswith(_LEGACY_REQUEST_SHAPE)


def reasoning_effort() -> str:
    """How hard every chat call asks the model to think, or "" to send nothing and let
    the API choose (which means "medium").

    "none" by default, and that default is a decision with three consequences - each of
    them the reason for it:

      - a temperature is only accepted while the effort is "none", and this application
        asks for temperature 0 and seed 42 wherever the answer is parsed as JSON, so the
        reproducibility of every extraction hangs on it;
      - reasoning tokens are billed as output and are absent from the answer, so effort
        "medium" over a corpus of several thousand abstracts spends an unknown multiple
        of what the extraction appears to cost;
      - reasoning tokens come out of the SAME ceiling as the answer, so the 300- and
        800-token ceilings the extraction call sites pass could be consumed entirely by
        thinking and return an empty string - a silent extraction failure, the worst
        shape a failure can take here.

    Raise it (LLM_REASONING_EFFORT=low|medium|high|xhigh|max) for prose, knowing that it
    strips the temperature from every call and needs larger ceilings. The value `default`
    sends nothing at all and accepts the API's own choice.

    The admin panel can override it (runtime_settings, PUT /admin/limits): read at every
    call, so a change applies to the next one."""
    chosen = runtime_settings.value("LLM_REASONING_EFFORT")
    return "" if chosen == "default" else chosen


def _env_reasoning_effort() -> str:
    """LLM_REASONING_EFFORT as the server's environment sets it ("" for `default`): the value
    `reasoning_effort` falls back to when the admin panel sets none."""
    raw = (os.getenv("LLM_REASONING_EFFORT") or "none").strip().lower()
    if raw in _REASONING_EFFORTS:
        return raw
    if raw in ("default", "api", "api-default", ""):
        return ""
    logger.warning(f"LLM_REASONING_EFFORT={raw!r} is not one of {_REASONING_EFFORTS}; "
                   "using 'none'")
    return "none"


def shape_chat_kwargs(kwargs: dict) -> dict:
    """A chat request as the model named in it will actually accept it.

    Pure, and a copy: the caller's dict is never modified."""
    out = dict(kwargs)
    model = out.get("model") or ""
    if legacy_request_shape(model):
        return out
    if "max_tokens" in out:
        # Both present means the caller was explicit; the new name wins and the old one
        # must still go, because leaving it in is the 400 this whole function exists for.
        out.setdefault("max_completion_tokens", out["max_tokens"])
        del out["max_tokens"]
    effort = out.get("reasoning_effort") or reasoning_effort()
    if effort:
        out["reasoning_effort"] = effort
    if effort != "none":
        # Reasoning on: these are refused. Dropping them is not a free choice, it is the
        # only one - but it means the call is no longer reproducible, which is why
        # `reasoning_effort` is recorded next to every measurement.
        for param in _SAMPLING_PARAMS:
            out.pop(param, None)
    return _apply_repairs(model, out)


# ── What the API itself says it will not accept ───────────────────────────────
#: Repairs learned from the API's own refusals: {model family: {parameter: new name, or
#: None to drop it}}. The API is the authority on what it accepts and it names the
#: offending parameter in the error, so the process learns the shape of a model it has
#: never seen instead of relying on a hand-written table that goes stale with the next
#: release. Learned once per process, then applied before the request rather than after a
#: refusal, so the cost of meeting a new model is a handful of 400s, not one per call.
_REPAIRS: dict[str, dict[str, str | None]] = {}
_REPAIRS_LOCK = threading.Lock()

_RE_UNSUPPORTED_PARAM = re.compile(r"unsupported parameter:\s*'([^']+)'", re.I)
_RE_UNSUPPORTED_VALUE = re.compile(r"unsupported value:\s*'([^']+)'", re.I)
_RE_UNRECOGNIZED = re.compile(
    r"unrecognized request argument supplied:?\s*'?([A-Za-z0-9_]+)", re.I)
#: Not the API refusing but the SDK: `create` takes named parameters and no **kwargs, so
#: an installation that predates `reasoning_effort` raises TypeError before any request.
#: requirements.txt sets a floor that rules this out, and pip has been known to leave an
#: old satisfied requirement in place, so the recovery stays: a call without the effort
#: still works, at the API's own default.
_RE_UNEXPECTED_KWARG = re.compile(r"unexpected keyword argument '([^']+)'", re.I)
_RE_USE_INSTEAD = re.compile(r"use '([^']+)' instead", re.I)

#: A refusal may name one parameter at a time, so a request with several problems needs
#: several rounds. Bounded because each round must END one: the loop cannot run forever.
_MAX_REPAIRS_PER_CALL = 4


def _repair_from_error(exc: Exception, kwargs: dict) -> tuple[str, str | None] | None:
    """(parameter, replacement name or None to drop) if this error names a parameter we
    actually sent, else None - in which case the error is the caller's to see.

    Deliberately narrow. A refusal that names something we did not send (a field inside
    `messages`), or no parameter at all (a rate limit, an oversized context, an outage),
    must propagate untouched: retrying those is how a bounded loop becomes an unbounded
    bill."""
    msg = str(exc)
    for pattern in (_RE_UNSUPPORTED_PARAM, _RE_UNSUPPORTED_VALUE, _RE_UNRECOGNIZED,
                    _RE_UNEXPECTED_KWARG):
        found = pattern.search(msg)
        if not found:
            continue
        param = found.group(1)
        if param not in kwargs:
            continue
        instead = _RE_USE_INSTEAD.search(msg)
        replacement = instead.group(1) if instead else None
        if replacement in (param, *kwargs):
            # Renaming onto a parameter already in the request would overwrite it; the
            # request is then simply wrong, so drop the refused one.
            replacement = None
        return param, replacement
    return None


def _apply_repair(kwargs: dict, param: str, replacement: str | None) -> dict:
    out = dict(kwargs)
    value = out.pop(param, None)
    if replacement:
        out[replacement] = value
    return out


def _remember_repair(model: str, param: str, replacement: str | None) -> None:
    family = _model_family(model) or "unknown"
    with _REPAIRS_LOCK:
        _REPAIRS.setdefault(family, {})[param] = replacement
    logger.warning(
        f"{family} refused {param!r}; "
        f"{'renaming to ' + replacement if replacement else 'dropping it'} "
        "from now on in this process. Check LLM_MODEL_* and llm_usage._LEGACY_REQUEST_SHAPE.")


def _apply_repairs(model: str, kwargs: dict) -> dict:
    with _REPAIRS_LOCK:
        learned = dict(_REPAIRS.get(_model_family(model), {}))
    for param, replacement in learned.items():
        if param in kwargs:
            kwargs = _apply_repair(kwargs, param, replacement)
    return kwargs


def request_policy() -> dict:
    """How chat requests are shaped before they leave, and what the API has taught this
    process about the models it is pointed at.

    Reported by /health: a deployment repairing every call is a deployment whose model
    configuration is wrong, and that is otherwise visible only in the logs."""
    effort = reasoning_effort()
    with _REPAIRS_LOCK:
        learned = {model: {p: (r or "dropped") for p, r in params.items()}
                   for model, params in _REPAIRS.items()}
    return {
        "reasoning_effort": effort or "api-default",
        "sampling_params": "sent" if effort == "none" else "stripped",
        "token_ceiling_param": {
            role: ("max_tokens" if legacy_request_shape(model) else "max_completion_tokens")
            for role, model in models_in_use().items() if role != "embedding"},
        "learned_repairs": learned,
    }


#: Set by `configure()` from main.py. Without it, recording is skipped (never fatal).
_engine = None

#: Cached total of today's recorded tokens of CHAT calls (the token budget counts no
#: embedding), so the budget costs one query a minute instead of one per call. Refreshed from
#: the table so several workers converge.
_spend_lock = threading.Lock()
_spend_cache = {"day": None, "tokens": 0, "checked_at": 0.0}
_SPEND_TTL_SECONDS = 60.0

DDL = (
    """CREATE TABLE IF NOT EXISTS llm_usage (
        id                BIGSERIAL PRIMARY KEY,
        ts                TIMESTAMPTZ NOT NULL DEFAULT now(),
        purpose           TEXT        NOT NULL,
        model             TEXT        NOT NULL,
        prompt_tokens     INTEGER     NOT NULL DEFAULT 0,
        completion_tokens INTEGER     NOT NULL DEFAULT 0,
        total_tokens      INTEGER     NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_llm_usage_ts ON llm_usage (ts DESC)",
    "CREATE INDEX IF NOT EXISTS idx_llm_usage_purpose_ts ON llm_usage (purpose, ts DESC)",
)


class LLMCallBlocked(RuntimeError):
    """An OpenAI call was refused locally - by the master switch or the daily budget.

    `chat_only` is True for a refusal that holds the chat calls only (a daily ceiling: the
    embeddings are outside it), so that the pause the application sets after it holds the chat
    roles only (`CHAT_ROLES`, api/core.py `_pause_after_llm_error`). False for a refusal every
    call meets (the master switch, the brake)."""

    chat_only = False


class LLMCostCeilingReached(LLMCallBlocked):
    """Refused by the daily cost ceiling. An `LLMCallBlocked` like the others, so everything
    that reads those (the watches of the batch jobs, `is_transient_llm_error`, the pause of
    the application) keeps working, with facts more: `resumes_at`, the epoch second of the
    midnight that ends the budget's day whose spend was measured, when calls are allowed
    again, and the figures of the refusal (`spent`, `ceiling`). Only a chat call meets it
    (`chat_only`): the ceiling never refuses an embedding."""

    chat_only = True

    def __init__(self, message: str, resumes_at: float | None = None,
                 spent: float | None = None, ceiling: float | None = None):
        super().__init__(message)
        self.resumes_at = resumes_at
        self.spent = spent
        self.ceiling = ceiling


class LLMTokenBudgetReached(LLMCallBlocked):
    """Refused by the daily token budget (LLM_DAILY_TOKEN_BUDGET), which counts and refuses the
    chat calls only, like the cost ceiling (`chat_only`)."""

    chat_only = True


#: The words every refusal by the admin panel's emergency brake (OPENAI_PAUSED) starts with.
#: The interface recognises it by them (frontend/src/lib/llmPause.ts).
ADMIN_PAUSE_MARKER = "OpenAI calls paused from the admin panel"


class LLMAdminPaused(LLMCallBlocked):
    """Refused by the emergency brake of the admin panel (OPENAI_PAUSED). An `LLMCallBlocked`,
    so every pass stops on it the way it stops on any refusal (WP-07). `resumes_at` is a day
    away: the application's pause after it lasts until the next midnight at most, and the
    panel lifts it at once when the brake is released."""

    def __init__(self, message: str):
        super().__init__(message)
        self.resumes_at = time.time() + 24 * 3600


def is_admin_pause_reason(reason: object) -> bool:
    """True for the brake's refusal, or a reason that reports it (a paused job, the pause of the
    application after it)."""
    return isinstance(reason, LLMAdminPaused) or (isinstance(reason, str) and ADMIN_PAUSE_MARKER in reason)


def is_hold_reason(reason: object) -> bool:
    """True for a refusal after which the work WAITS for calls to be allowed again, rather than
    fails: the daily cost ceiling's (calls resume at midnight, or when the ceiling is raised)
    and the admin brake's (calls resume when it is released). A pipeline whose paid steps one of
    them refused has not finished: it waits (`CeilingScope`, api/pipeline.py)."""
    return is_cost_ceiling_reason(reason) or is_admin_pause_reason(reason)


def hold_kind(reason: object) -> str | None:
    """"brake", "ceiling", or None: which hold `reason` reports. The brake first: its pause
    can be on while the ceiling refuses too, and it is the one the owner releases."""
    if is_admin_pause_reason(reason):
        return "brake"
    if is_cost_ceiling_reason(reason):
        return "ceiling"
    return None


def openai_paused() -> bool:
    """The emergency brake of the admin panel: OPENAI_PAUSED, off by default, read at every call."""
    return bool(runtime_settings.value("OPENAI_PAUSED"))


class LLMTruncated(RuntimeError):
    """The model filled its token ceiling and the answer stops mid-sentence.

    Worth its own type because of how it used to present itself. About a dozen call sites
    do `json.loads(response.choices[0].message.content)`, and a JSON document cut off at
    the ceiling raises `JSONDecodeError: Unterminated string starting at char 18273` -
    which reads exactly like a bug in the prompt or the parser, and sends whoever is
    holding it looking for one. The API already said what happened, in `finish_reason`."""


def json_content(response, label: str = "") -> str:
    """The text of a completion, or `LLMTruncated` if the model ran out of room.

    For every call site that parses the answer as JSON: a truncated answer is not a
    smaller answer, it is no answer, and the ceiling is the thing to raise."""
    try:
        choice = response.choices[0]
    except (AttributeError, IndexError, TypeError) as exc:
        raise RuntimeError(f"a completion with no choices{f' [{label}]' if label else ''}:"
                           f" {exc}") from None
    content = getattr(getattr(choice, "message", None), "content", None) or ""
    if getattr(choice, "finish_reason", None) == "length":
        raise LLMTruncated(
            f"the answer hit its token ceiling after {len(content)} characters"
            f"{f' [{label}]' if label else ''} and is incomplete. Raise the call's "
            "max_tokens, or lower LLM_REASONING_EFFORT: reasoning tokens come out of the "
            "same ceiling as the answer.")
    return content


# ── A failure that says nothing about the question asked ─────────────────────
#: Exception classes (matched by name along the MRO, so the SDK is never imported here) of a
#: call that never got an answer: the openai SDK's, httpx's and the standard library's.
_TRANSIENT_CLASSES = frozenset({
    "RateLimitError", "APITimeoutError", "APIConnectionError", "InternalServerError",
    "TimeoutException", "NetworkError", "RemoteProtocolError", "TimeoutError", "ConnectionError",
})
#: HTTP statuses the SDK itself retries: timeout, conflict, rate limit or quota, and 5xx.
_TRANSIENT_STATUSES = frozenset({408, 409, 429})
_RE_TRANSIENT_TEXT = re.compile(
    r"insufficient_quota|exceeded your current quota|rate limit|error code: (?:429|5\d\d)\b"
    r"|connection error|timed out|timeout", re.I)


#: A call refused for a reason that belongs to the configuration, not to the item: a bad or
#: revoked key (401), a key without the right (403), a model or endpoint that does not exist
#: (404). The SDK's classes for the same three. Every next call is refused the same way.
_CONFIG_CLASSES = frozenset({"AuthenticationError", "PermissionDeniedError", "NotFoundError"})
_CONFIG_STATUSES = frozenset({401, 403, 404})


def is_configuration_llm_error(exc: BaseException) -> bool:
    """True when the provider refused the call because of the configuration (the key, its
    rights, the model name): a 401, 403 or 404, or the SDK class that carries one. Such a
    failure says nothing about the item, so it is never charged to it, and it repeats on every
    call until someone fixes the configuration, so a batch job stops at the first one instead
    of failing through its whole queue (audit A5-01)."""
    if any(c.__name__ in _CONFIG_CLASSES for c in type(exc).__mro__):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and status in _CONFIG_STATUSES


def is_key_llm_error(exc: BaseException) -> bool:
    """True when the provider refused the KEY itself (a 401, or the SDK's AuthenticationError):
    every call made with it is refused, whatever the model. A 403 or a 404 is a configuration
    failure too, but it may concern one model only (a mistyped model name, a project without
    access to that model), and then says nothing about the calls made to the others."""
    if any(c.__name__ == "AuthenticationError" for c in type(exc).__mro__):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and status == 401


def is_transient_llm_error(exc: BaseException) -> bool:
    """True when a failed call says nothing about the item it was about: refused here
    (`LLMCallBlocked`: the master switch or the budget), refused by the provider (quota, rate
    limit, or the configuration: a bad key, a missing right, an unknown model), or never
    answered (timeout, connection, 5xx). The same call may well succeed later, or once the
    configuration is fixed, so a per-item attempt counter must NOT be charged for it: three
    outages used to give up every article still in the queue.

    False for what repeats identically at temperature 0 and fixed seed: an answer cut at its
    ceiling (`LLMTruncated`), an unreadable answer, a refused parameter. Those are charged."""
    if isinstance(exc, LLMCallBlocked):
        return True
    if isinstance(exc, LLMTruncated):
        return False
    if is_configuration_llm_error(exc):
        return True
    if any(c.__name__ in _TRANSIENT_CLASSES for c in type(exc).__mro__):
        return True
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and (status in _TRANSIENT_STATUSES or status >= 500):
        return True
    return bool(_RE_TRANSIENT_TEXT.search(str(exc)))


#: Transient failures in a row, with no answer between them, after which a batch job takes the
#: provider to be down and stops instead of failing through the rest of its queue.
TRANSIENT_STREAK_LIMIT = 4


class ProviderWatch:
    """Whether a batch job should keep calling the provider. One per job, shared by its workers.

    `failure` records a transient failure (never charged to the item); `success` any answer.
    The job stops (`stopped()` true, `reason` says why) at the first refused call, since every
    next one would be refused the same way, after `limit` transient failures in a row, or while
    `cooldown()` is true (the circuit breaker, which lives with the application). A probe that
    returns a string gives the reason; a bare True reads as the quota breaker.

    A watch belongs to the work of the thread that creates it (`CeilingScope`): stopped by the
    daily cost ceiling, or by the pause the application sets after it, it tells that scope,
    whichever worker thread saw it first.

    `embedding`: the job calls the embedding model, which the daily ceilings never refuse, so
    its `preflight` asks as an embedding call does (`check_allowed(embedding=True)`). Its
    `cooldown` reads the embedding role's pause (`_openai_pause_reason("embedding")`)."""

    def __init__(self, limit: int = TRANSIENT_STREAK_LIMIT, cooldown=None, embedding: bool = False):
        self.limit = max(1, int(limit))
        self.n_transient = 0
        self._reason: str | None = None
        #: The epoch second the job was stopped (`reason` first set), or None while it runs on.
        #: A job that drains its calls in flight ends later: its end is not when it was refused.
        self.reason_at: float | None = None
        self._streak = 0
        self._cooldown = cooldown
        self.embedding = bool(embedding)
        self._lock = threading.Lock()
        self._scope = current_ceiling_scope()

    @property
    def reason(self) -> str | None:
        return self._reason

    @reason.setter
    def reason(self, value: str | None) -> None:
        if value is not None and self._reason is None:
            self.reason_at = time.time()
        self._reason = value

    def _tell_scope(self) -> None:
        """Called with the lock held, after `reason` was set. The ceiling's refusal and the
        brake's (`is_hold_reason`): either leaves the work waiting, not finished."""
        if self._scope is not None and is_hold_reason(self.reason):
            self._scope.note(self.reason)

    def preflight(self, purpose: str = "") -> bool:
        """True (and `reason` set) when no call can be made right now: the master switch is
        off, the day's budget is spent (for a chat job), or the circuit breaker is open. A job
        asks before it starts, so it says why instead of queueing calls that would all be
        refused."""
        try:
            check_allowed(purpose, embedding=self.embedding)
        except LLMCallBlocked as exc:
            with self._lock:
                self.reason = f"calls refused: {str(exc)[:200]}"
                self._tell_scope()
        return self.stopped()

    def success(self) -> None:
        with self._lock:
            self._streak = 0

    def failure(self, exc: BaseException) -> None:
        with self._lock:
            self.n_transient += 1
            self._streak += 1
            if self.reason is None and isinstance(exc, LLMCallBlocked):
                self.reason = f"calls refused: {str(exc)[:200]}"
                self._tell_scope()
            elif self.reason is None and is_configuration_llm_error(exc):
                # The key, its rights or the model name: the next call is refused the same
                # way, so the job stops here rather than after `limit` identical refusals.
                self.reason = f"calls refused by the provider (configuration): {str(exc)[:200]}"
            elif self.reason is None and self._streak >= self.limit:
                self.reason = f"{self._streak} failures in a row, the last: {str(exc)[:200]}"

    def stopped(self) -> bool:
        with self._lock:
            if self.reason is None and self._cooldown is not None:
                try:
                    paused = self._cooldown()
                    if paused:
                        self.reason = paused if isinstance(paused, str) else "the quota circuit breaker is open"
                        self._tell_scope()
                except Exception:                      # a broken probe must not stop a job
                    pass
            return self.reason is not None


# ── configuration ────────────────────────────────────────────────────────────

def configure(engine) -> None:
    """Give the module the SQLAlchemy engine to record into. Idempotent.

    The admin panel's overrides (runtime_settings) get the same engine: every process that
    meters its calls (the API, embed_corpus.py, scripts/extract_pico_batch.py) then reads the
    emergency brake and a ceiling changed from the panel, not only the server's file. The
    layer imports nothing of the application, so this forms no cycle."""
    global _engine
    _engine = engine
    runtime_settings.configure(engine)


def _flag(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() not in ("0", "false", "no", "off")


def openai_enabled() -> bool:
    return _flag("OPENAI_ENABLED")


def daily_token_budget() -> int:
    """Tokens of chat calls allowed per UTC day, or 0 for unlimited (the default). Like the cost
    ceiling, it counts and refuses the chat calls only: an embedding's tokens are not counted,
    and an embedding is never refused by it (`LLMTokenBudgetReached`)."""
    try:
        return max(0, int(os.getenv("LLM_DAILY_TOKEN_BUDGET", "0")))
    except (TypeError, ValueError):
        return 0


# ── The daily cost ceiling ───────────────────────────────────────────────────
# The token budget above counts tokens, and a token of gpt-4.1 output costs forty times a
# token of gpt-5.6-luna input: a ceiling in tokens is a ceiling on nothing anyone pays.
# This one is in dollars, at list prices, over the Geneva day, because that is the budget
# the owner set: ten dollars a day of chat calls, after which every chat call waits for the
# next midnight. The embeddings are outside it, neither counted nor refused (the owner's
# decision of 29 October 2026, in the module docstring): their spend is a figure of its own,
# `embedding_spend_today_usd`.

#: US dollars per million tokens, (input, output), at OpenAI's list prices. One table, read
#: by the ceiling and by GET /llm-usage. The cached-input discount is not applied (the
#: table records no cached tokens), so a figure here can only overestimate a day.
DEFAULT_PRICES_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "gpt-5.6-luna": (0.20, 1.20),
    "text-embedding-3-small": (0.02, 0.0),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4o-mini": (0.15, 0.60),
}

#: The owner's decision of 29 October 2026.
DEFAULT_DAILY_COST_BUDGET_USD = 10.0
#: Geneva's zone: the day the budget counts starts at midnight there, not at midnight UTC.
DEFAULT_BUDGET_TIMEZONE = "Europe/Zurich"

#: The words every refusal by the ceiling starts with. The interface recognises the
#: ceiling's reason by them and says it in its own language (frontend/src/lib/llmPause.ts),
#: so they do not change without that file.
COST_CEILING_MARKER = "daily OpenAI budget reached"

_warned: set[str] = set()
_warned_lock = threading.Lock()


def _warn_once(key: str, message: str) -> None:
    """One warning per process for a given configuration problem, not one per call."""
    with _warned_lock:
        if key in _warned:
            return
        _warned.add(key)
    logger.warning(message)


def daily_cost_budget_usd() -> float:
    """Dollars allowed per budget day: 10 by default, 0 for no ceiling.

    The admin panel's override first (runtime_settings, PUT /admin/limits, 0 to 500 dollars),
    read at every call: a ceiling raised there lets the next call through, one lowered below
    today's spend refuses it. Without one, the server's environment (`_env_daily_cost_budget_usd`)."""
    return float(runtime_settings.value("LLM_DAILY_COST_BUDGET_USD"))


def _env_daily_cost_budget_usd() -> float:
    """LLM_DAILY_COST_BUDGET_USD as the server's environment sets it.

    A value that cannot be read (a typo, a negative or infinite number) means the DEFAULT,
    never no ceiling: the token budget reads a typo as "no budget", which is the right
    failure for a setting that is off by default and the wrong one for a ceiling that
    exists to stop a bill."""
    raw = os.getenv("LLM_DAILY_COST_BUDGET_USD")
    if raw is None or not raw.strip():
        return DEFAULT_DAILY_COST_BUDGET_USD
    try:
        value = float(raw.strip())
    except ValueError:
        value = float("nan")
    if not math.isfinite(value) or value < 0:
        _warn_once(f"budget:{raw}", f"LLM_DAILY_COST_BUDGET_USD={raw!r} is not a number of dollars "
                   f"(0 or more); using the default ceiling of ${DEFAULT_DAILY_COST_BUDGET_USD:.2f}")
        return DEFAULT_DAILY_COST_BUDGET_USD
    return value


_PRICES_CACHE: dict = {"raw": None, "table": None}


def _price_overrides(raw: str) -> dict[str, tuple[float, float]]:
    """LLM_PRICES_JSON: a JSON object {model: [input, output]} in dollars per million
    tokens. An entry that cannot be read is skipped with a warning (the default price, or
    the unpriced one, applies to that model); the rest are kept."""
    try:
        data = json.loads(raw)
    except ValueError:
        _warn_once(f"prices:{raw}", "LLM_PRICES_JSON is not JSON; using the default prices")
        return {}
    if not isinstance(data, dict):
        _warn_once(f"prices:{raw}", "LLM_PRICES_JSON is not a JSON object {model: [input, output]}; "
                   "using the default prices")
        return {}
    out: dict[str, tuple[float, float]] = {}
    for model, pair in data.items():
        try:
            if isinstance(pair, (str, bytes)) or len(pair) != 2:
                raise ValueError
            p_in, p_out = float(pair[0]), float(pair[1])
            if not (math.isfinite(p_in) and math.isfinite(p_out)) or p_in < 0 or p_out < 0:
                raise ValueError
        except (TypeError, ValueError):
            _warn_once(f"price:{model}:{pair!r}", f"LLM_PRICES_JSON: the price of {model!r} must be "
                       f"[input, output] in dollars per million tokens, not {pair!r}; ignored")
            continue
        out[str(model).strip().lower()] = (p_in, p_out)
    return out


def prices() -> dict[str, tuple[float, float]]:
    """The price table in force: the defaults, with LLM_PRICES_JSON over them. Read again
    only when the setting changes."""
    raw = os.getenv("LLM_PRICES_JSON") or ""
    if _PRICES_CACHE["table"] is None or _PRICES_CACHE["raw"] != raw:
        table = dict(DEFAULT_PRICES_USD_PER_MTOK)
        if raw.strip():
            table.update(_price_overrides(raw))
        _PRICES_CACHE.update(raw=raw, table=table)
    return dict(_PRICES_CACHE["table"])


def _is_embedding_model(name: str) -> bool:
    return "embedding" in name


#: The suffixes the metered client writes after a call's purpose (`_wrap`): the surface called.
_CHAT_SUFFIX = ":chat"
_EMBEDDING_SUFFIX = ":embeddings"


def is_embedding_usage(purpose: str | None, model: str | None) -> bool:
    """True when a usage row (or a call about to be recorded) is an embedding, which the daily
    ceilings neither count nor refuse: written by the embeddings surface (purpose ending in
    ":embeddings"), or, for a row that names no surface, by an embedding model. A row of the
    chat surface (":chat") is a chat call whatever model answered it. The SQL twin is
    `embedding_row_sql`."""
    p = (purpose or "").strip()
    if p.endswith(_CHAT_SUFFIX):
        return False
    return p.endswith(_EMBEDDING_SUFFIX) or _is_embedding_model((model or "").strip().lower())


#: The bound parameters of `embedding_row_sql`: the patterns as parameters, so that no colon or
#: percent sign of a pattern is read as a parameter by the driver or by SQLAlchemy's text().
EMBEDDING_ROW_PARAMS = {"emb_chat_suffix": "%" + _CHAT_SUFFIX, "emb_suffix": "%" + _EMBEDDING_SUFFIX,
                        "emb_model": "%embedding%"}


def embedding_row_sql(purpose: str = "purpose", model: str = "model") -> str:
    """The SQL predicate of `is_embedding_usage` on the `llm_usage` columns named, for a text()
    query that binds `EMBEDDING_ROW_PARAMS`."""
    return (f"({purpose} NOT LIKE :emb_chat_suffix AND ({purpose} LIKE :emb_suffix"
            f" OR lower({model}) LIKE :emb_model))")


def unpriced_price(table: dict[str, tuple[float, float]] | None = None) -> tuple[float, float]:
    """What a model absent from the table is charged: the most expensive chat input and
    output prices of the table. An unpriced model must never spend freely, and a new
    model is more often dearer than the cheapest one."""
    table = table if table is not None else prices()
    chat = [p for m, p in table.items() if not _is_embedding_model(m)] or list(table.values())
    if not chat:
        return DEFAULT_PRICES_USD_PER_MTOK["gpt-4.1"]
    return max(p[0] for p in chat), max(p[1] for p in chat)


#: A dated snapshot of a model in the table (`gpt-4.1-mini-2025-04-14`, `gpt-4-0613`) is
#: priced as that model. Nothing looser: `gpt-5.6-luna-pro` is not `gpt-5.6-luna`.
_RE_SNAPSHOT = re.compile(r"^(?P<base>.+?)-(?:\d{4}-\d{2}-\d{2}|\d{4})$")


def price_of(model: str) -> tuple[float, float]:
    """(input, output) in dollars per million tokens for one model name, as the table
    records it: exact, then without a provider prefix, then a dated snapshot of a model in
    the table; anything else at `unpriced_price`, with one warning per model."""
    table = prices()
    name = (model or "").strip().lower()
    if name in table:
        return table[name]
    family = _model_family(name)
    if family in table:
        return table[family]
    snap = _RE_SNAPSHOT.match(family)
    if snap and snap.group("base") in table:
        return table[snap.group("base")]
    fallback = unpriced_price(table)
    _warn_once(f"unpriced:{name}", f"no price for the model {model!r}: it is charged at the most "
               f"expensive chat price of the table (${fallback[0]:.2f} / ${fallback[1]:.2f} per "
               "million tokens) until LLM_PRICES_JSON names it")
    return fallback


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int,
             total_tokens: int | None = None) -> float:
    """What these tokens cost, in dollars. Tokens a usage reports beyond its prompt and its
    completion (a total with no breakdown) are charged at the output price: the dearer
    reading of an answer that did not say."""
    p_in, p_out = price_of(model)
    prompt, completion = max(0, int(prompt_tokens or 0)), max(0, int(completion_tokens or 0))
    extra = max(0, int(total_tokens or 0) - prompt - completion) if total_tokens is not None else 0
    return (prompt * p_in + (completion + extra) * p_out) / 1_000_000


def cost_of_rows(rows) -> float:
    """The cost of usage rows: mappings or tuples of (model, prompt_tokens,
    completion_tokens[, total_tokens]), one per call or one per model."""
    total = 0.0
    for r in rows:
        if isinstance(r, dict) or hasattr(r, "keys"):
            total += cost_usd(r["model"], r.get("prompt_tokens") or 0, r.get("completion_tokens") or 0,
                              r.get("total_tokens"))
        else:
            total += cost_usd(r[0], r[1] or 0, r[2] or 0, r[3] if len(r) > 3 else None)
    return total


def budget_timezone_name() -> str:
    return (os.getenv("LLM_BUDGET_TIMEZONE") or "").strip() or DEFAULT_BUDGET_TIMEZONE


def budget_timezone():
    """The zone whose midnight starts the budget's day: Geneva's, unless LLM_BUDGET_TIMEZONE
    names another. A name the zone database does not know falls back to Geneva's."""
    from zoneinfo import ZoneInfo
    name = budget_timezone_name()
    try:
        return ZoneInfo(name)
    except Exception:                                    # noqa: BLE001 - a bad name, or no tz database
        _warn_once(f"tz:{name}", f"LLM_BUDGET_TIMEZONE={name!r} is not a known time zone; "
                   f"using {DEFAULT_BUDGET_TIMEZONE}")
        try:
            return ZoneInfo(DEFAULT_BUDGET_TIMEZONE)
        except Exception:                                # noqa: BLE001 - no tz database at all
            return timezone.utc


def _aware(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)


def budget_day(now: datetime | None = None) -> date:
    """The budget's day of `now` (a naive `now` is UTC): the date in Geneva. A call at
    23:30 UTC on a winter evening is already tomorrow there."""
    return _aware(now).astimezone(budget_timezone()).date()


def budget_day_start(now: datetime | None = None) -> datetime:
    """The midnight that opened the budget's day of `now`, aware, in the budget's zone."""
    return datetime.combine(budget_day(now), dtime(0), tzinfo=budget_timezone())


def budget_resets_at(now: datetime | None = None) -> datetime:
    """The next midnight in the budget's zone, aware: when refused calls resume."""
    return datetime.combine(budget_day(now) + timedelta(days=1), dtime(0), tzinfo=budget_timezone())


def _resume_place() -> str:
    name = budget_timezone_name()
    return "Geneva" if name == DEFAULT_BUDGET_TIMEZONE else name


def cost_ceiling_message(spent: float, ceiling: float) -> str:
    """The refusal, in the words the owner asked for. It is what a paused job reports."""
    return (f"{COST_CEILING_MARKER} (${spent:.2f} of ${ceiling:.2f} today); "
            f"calls resume at midnight {_resume_place()} time")


#: Cached cost of today's calls, like `_spend_cache` for the tokens: one query a minute,
#: refreshed from the table so several processes converge, and raised in process after
#: every call so a burst does not run a minute ahead of it. `unrecorded` is what this
#: process spent without a row (logging off, no table, a failed insert): the table will
#: never show it, so it is added to the table's figure instead of being lost at the next
#: refresh. `usd` and `unrecorded` are the CHAT calls', the figure the ceiling compares;
#: `emb_usd` and `emb_unrecorded` the embeddings', which the ceiling never counts.
_cost_lock = threading.Lock()
_cost_cache = {"day": None, "usd": 0.0, "checked_at": 0.0, "unrecorded": 0.0,
               "emb_usd": 0.0, "emb_unrecorded": 0.0}

#: The budget day of the last refusal by the ceiling, so the log says it once a day. Which
#: WORK a refusal stopped is not a fact of the process: see `CeilingScope`.
_ceiling_refusals = {"day": None}


def _add_cost(usd: float, recorded: bool, embedding: bool = False) -> None:
    day = budget_day().isoformat()
    with _cost_lock:
        if _cost_cache["day"] != day:
            # A new day, or the first call of the process: the table is read at the next
            # check (checked_at 0), and what was not recorded starts again from zero.
            _cost_cache.update(day=day, usd=0.0, unrecorded=0.0, checked_at=0.0,
                               emb_usd=0.0, emb_unrecorded=0.0)
        key = ("usd" if recorded else "unrecorded") if not embedding else \
            ("emb_usd" if recorded else "emb_unrecorded")
        _cost_cache[key] = float(_cost_cache.get(key) or 0.0) + max(0.0, float(usd))


def _cached_split() -> tuple[float, float]:
    """(chat, embedding) dollars of the cached day. Under `_cost_lock`."""
    return (float(_cost_cache["usd"] + _cost_cache["unrecorded"]),
            float((_cost_cache.get("emb_usd") or 0.0) + (_cost_cache.get("emb_unrecorded") or 0.0)))


def _spend_split(force: bool = False) -> tuple[float, float]:
    """(chat, embedding): what the calls recorded since the start of the budget's day cost, in
    dollars, apart (`is_embedding_usage`, `embedding_row_sql`): the table summed by model and
    priced by `price_of`, cached for `_SPEND_TTL_SECONDS`.

    A table that cannot be read is not zero spend: the last known figures stand, as for the
    tokens, so a broken accounting can never lift the ceiling."""
    day = budget_day().isoformat()
    with _cost_lock:
        if (not force and _cost_cache["day"] == day
                and (time.time() - _cost_cache["checked_at"]) < _SPEND_TTL_SECONDS):
            return _cached_split()
    chat = emb = 0.0
    if _engine is not None:
        try:
            from sqlalchemy import text
            since = budget_day_start().astimezone(timezone.utc)
            with _engine.connect() as c:
                rows = c.execute(text(
                    f"SELECT model, {embedding_row_sql()} AS emb, COALESCE(SUM(prompt_tokens), 0),"
                    " COALESCE(SUM(completion_tokens), 0), COALESCE(SUM(total_tokens), 0)"
                    " FROM llm_usage WHERE ts >= :since GROUP BY 1, 2"),
                    {"since": since, **EMBEDDING_ROW_PARAMS}).all()
            chat = cost_of_rows([(r[0], r[2], r[3], r[4]) for r in rows if not r[1]])
            emb = cost_of_rows([(r[0], r[2], r[3], r[4]) for r in rows if r[1]])
        except Exception as e:
            logger.debug(f"llm_usage spend_today_usd failed: {e}")
            with _cost_lock:
                if _cost_cache["day"] == day:
                    return _cached_split()
                return 0.0, 0.0
    with _cost_lock:
        if _cost_cache["day"] != day:
            _cost_cache.update(unrecorded=0.0, emb_unrecorded=0.0)
        _cost_cache.update(day=day, usd=chat, emb_usd=emb, checked_at=time.time())
        return _cached_split()


def spend_today_usd(force: bool = False) -> float:
    """What the CHAT calls recorded since the start of the budget's day cost, in dollars: the
    figure the daily ceiling compares with `daily_cost_budget_usd`. The embeddings are not in
    it (`embedding_spend_today_usd`). Cached for `_SPEND_TTL_SECONDS`; a table that cannot be
    read keeps the last known figure."""
    return _spend_split(force)[0]


def embedding_spend_today_usd(force: bool = False) -> float:
    """What the embedding calls recorded since the start of the budget's day cost, in dollars:
    metered and reported (GET /llm-usage, the admin monitor), never capped."""
    return _spend_split(force)[1]


def forget_ceiling_refusal() -> None:
    """The ceiling was raised from the admin panel above today's spend: the refusal noted today
    is forgotten (a new one, after a later lowering, is logged again), and the spend is read
    from the table at the next check."""
    with _cost_lock:
        _ceiling_refusals["day"] = None
        _cost_cache["checked_at"] = 0.0


def _note_ceiling_refusal(refusal: "LLMCostCeilingReached") -> None:
    """Say once a day in the log that the ceiling refuses calls, with its figures."""
    day = budget_day().isoformat()
    with _cost_lock:
        first = _ceiling_refusals["day"] != day
        _ceiling_refusals["day"] = day
    if first:
        logger.warning(f"{refusal}: every OpenAI chat call is refused until then "
                       "(LLM_DAILY_COST_BUDGET_USD); the embeddings go on, never capped.")


# ── Whose work the ceiling stopped ───────────────────────────────────────────
# The ceiling is common to the process: once it is reached, every chat call is refused, whoever
# makes it (an embedding never is). A pipeline must still know whether ITS paid steps were
# refused, and not merely
# whether something was refused while it ran: the background worker, the assistant or another
# scenario's pipeline can be refused a second after this run's last paid call went through,
# and that run has finished, not stopped. A scope is that unit of work. It is opened in the
# thread that runs it (`ceiling_scope`), and it hears a refusal by the ceiling:
#   - of a call checked in that thread (`check_allowed`);
#   - of a call made by a metered client created in that thread, from whichever thread the
#     call is made: the batch passes create their client, then hand it to a pool of workers;
#   - of a `ProviderWatch` created in that thread, stopped by the ceiling, or by the pause the
#     application sets after a refusal by the ceiling (its reason carries COST_CEILING_MARKER).
# Nothing else: a refusal of someone else's call is not this work's.
#
# The admin panel's emergency brake (`LLMAdminPaused`, its pause carrying ADMIN_PAUSE_MARKER)
# is heard the same way (`is_hold_reason`): a pipeline whose paid steps it refused went to its
# end with those steps skipped, and was recorded as finished, no longer new, never relaunched.
# It now waits like a pipeline the ceiling stopped, until the brake is released.

class CeilingScope:
    """The refusals by the daily cost ceiling, or by the admin brake, of one unit of work.
    `refused_at` is the epoch second of the first one, `reason` its words (`hold_kind` says
    which hold); both None while none happened."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.refused_at: float | None = None
        self.reason: str | None = None

    def note(self, reason: object) -> None:
        with self._lock:
            if self.refused_at is None:
                self.refused_at = time.time()
                self.reason = str(reason)[:300]


_scope_local = threading.local()


def current_ceiling_scope() -> CeilingScope | None:
    """The scope open in this thread, or None."""
    return getattr(_scope_local, "scope", None)


def enter_ceiling_scope() -> tuple[CeilingScope, CeilingScope | None]:
    """Open a scope in this thread. Returns (the scope, the one it hides), the second to
    hand back to `leave_ceiling_scope`."""
    previous = current_ceiling_scope()
    scope = CeilingScope()
    _scope_local.scope = scope
    return scope, previous


def leave_ceiling_scope(previous: CeilingScope | None) -> None:
    _scope_local.scope = previous


class ceiling_scope:                                     # noqa: N801 - used as a context manager
    """`with ceiling_scope() as scope:` the same as enter / leave."""

    def __enter__(self) -> CeilingScope:
        self._scope, self._previous = enter_ceiling_scope()
        return self._scope

    def __exit__(self, *exc) -> None:
        leave_ceiling_scope(self._previous)


def _note_scopes(reason: object, *scopes: CeilingScope | None) -> None:
    """Tell each distinct scope given that the ceiling refused its work."""
    seen: set[int] = set()
    for scope in scopes:
        if scope is not None and id(scope) not in seen:
            seen.add(id(scope))
            scope.note(reason)


def is_cost_ceiling_reason(reason: object) -> bool:
    """True for the ceiling's refusal, or a reason that reports it (a paused job, the pause of
    the application after it)."""
    return isinstance(reason, LLMCostCeilingReached) or (
        isinstance(reason, str) and COST_CEILING_MARKER in reason)


# ── recording ────────────────────────────────────────────────────────────────

def _usage_fields(usage) -> tuple[int, int, int]:
    """(prompt, completion, total) from a response's `usage`, whatever shape it has.

    Embedding responses carry no `completion_tokens`; a streamed response may carry no
    usage at all. Missing means zero, never an exception - accounting must not be able
    to break the call it is accounting for.
    """
    def _int(v):
        try:
            return max(0, int(v))
        except (TypeError, ValueError):
            return 0
    if usage is None:
        return 0, 0, 0
    get = usage.get if isinstance(usage, dict) else lambda k, d=None: getattr(usage, k, d)
    prompt = _int(get("prompt_tokens", 0))
    completion = _int(get("completion_tokens", 0))
    total = _int(get("total_tokens", 0)) or (prompt + completion)
    return prompt, completion, total


#: The longest purpose the table keeps (its column is TEXT, the insert clips it).
_PURPOSE_MAX_CHARS = 120


def _stored_purpose(purpose: str | None) -> str:
    """The purpose as the row keeps it: clipped to `_PURPOSE_MAX_CHARS`, the surface suffix
    (":chat", ":embeddings") kept, since it says which ceiling counts the row."""
    p = purpose or "unknown"
    if len(p) <= _PURPOSE_MAX_CHARS:
        return p
    for suffix in (_CHAT_SUFFIX, _EMBEDDING_SUFFIX):
        if p.endswith(suffix):
            return p[:_PURPOSE_MAX_CHARS - len(suffix)] + suffix
    return p[:_PURPOSE_MAX_CHARS]


def record(purpose: str, model: str, usage) -> int:
    """Persist one call's usage. Returns the total tokens recorded (0 if not recorded).

    Best effort by construction: a failure here is logged at debug and swallowed. An
    accounting table that can take the app down is worse than no accounting table.

    An embedding (`is_embedding_usage`) is metered like any call, and kept apart: its cost
    goes to the embedding figure and its tokens to no budget, the daily ceilings counting the
    chat calls only.
    """
    prompt, completion, total = _usage_fields(usage)
    embedding = is_embedding_usage(purpose, model)
    # What the call cost, for the ceiling: added in process whether or not a row is written,
    # so the ceiling neither lags a burst nor forgets a call the table did not keep.
    try:
        usd = cost_usd(model or "unknown", prompt, completion, total)
    except Exception as e:                           # noqa: BLE001 - accounting never breaks a call
        logger.debug(f"llm_usage cost failed ({purpose}/{model}): {e}")
        usd = 0.0
    if not _flag("LLM_USAGE_LOGGING") or _engine is None:
        _add_cost(usd, recorded=False, embedding=embedding)
        return total
    try:
        from sqlalchemy import text
        with _engine.begin() as c:
            c.execute(text(
                "INSERT INTO llm_usage (purpose, model, prompt_tokens, completion_tokens,"
                " total_tokens) VALUES (:p, :m, :pt, :ct, :tt)"),
                {"p": _stored_purpose(purpose), "m": (model or "unknown")[:80],
                 "pt": prompt, "ct": completion, "tt": total})
    except Exception as e:
        logger.debug(f"llm_usage record failed ({purpose}/{model}): {e}")
        _add_cost(usd, recorded=False, embedding=embedding)
        return total
    _add_cost(usd, recorded=True, embedding=embedding)
    if not embedding:
        with _spend_lock:
            if _spend_cache["day"] == _utc_day():
                _spend_cache["tokens"] += total
    return total


def _utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def spend_today(force: bool = False) -> int:
    """Tokens of CHAT calls recorded since midnight UTC, cached for `_SPEND_TTL_SECONDS`: the
    figure the token budget compares. The embeddings' tokens are not in it."""
    day = _utc_day()
    with _spend_lock:
        fresh = (not force and _spend_cache["day"] == day
                 and (time.time() - _spend_cache["checked_at"]) < _SPEND_TTL_SECONDS)
        if fresh:
            return int(_spend_cache["tokens"])
    total = 0
    if _engine is not None:
        try:
            from sqlalchemy import text
            with _engine.connect() as c:
                total = int(c.execute(text(
                    "SELECT COALESCE(SUM(total_tokens), 0) FROM llm_usage "
                    "WHERE ts >= date_trunc('day', now() AT TIME ZONE 'UTC')"
                    f" AND NOT {embedding_row_sql()}"), EMBEDDING_ROW_PARAMS).scalar() or 0)
        except Exception as e:
            logger.debug(f"llm_usage spend_today failed: {e}")
            # Unknown spend must not act like zero spend under a budget, nor block every
            # call when the table is simply missing. Reuse the last known figure.
            with _spend_lock:
                return int(_spend_cache["tokens"] if _spend_cache["day"] == day else 0)
    with _spend_lock:
        _spend_cache.update(day=day, tokens=total, checked_at=time.time())
    return total


def _refusal(purpose: str = "", *, embedding: bool = False) -> LLMCallBlocked | None:
    """Why a call would be refused right now, or None. Builds the refusal, never raises.

    `embedding`: the call is an embedding. The master switch and the admin brake refuse it like
    any call; the daily ceilings (the tokens, the dollars) never do: they count and refuse the
    chat calls only, the owner's decision of 29 October 2026."""
    if not openai_enabled():
        return LLMCallBlocked(
            f"OpenAI calls are disabled (OPENAI_ENABLED=0){f' [{purpose}]' if purpose else ''}")
    if openai_paused():
        return LLMAdminPaused(f"{ADMIN_PAUSE_MARKER}{f' [{purpose}]' if purpose else ''}; "
                              "calls resume when the brake is released")
    if embedding:
        return None
    budget = daily_token_budget()
    if budget:
        spent = spend_today()
        if spent >= budget:
            return LLMTokenBudgetReached(
                f"daily LLM budget reached ({spent}/{budget} tokens today)"
                f"{f' [{purpose}]' if purpose else ''}. Raise LLM_DAILY_TOKEN_BUDGET or wait "
                "for the UTC day to roll over.")
    ceiling = daily_cost_budget_usd()
    if ceiling > 0:
        # The reset is read BEFORE the spend. The other way round, a midnight passing between
        # the two readings gave a refusal with the spend of the day that ended and the reset
        # of the day that had just begun, 24 hours away: the pause of the application then
        # held every background call, and the next-day relaunch, for a whole day with nothing
        # spent. In this order a midnight between the two makes the spend that of the new
        # day, which refuses nothing.
        resets = budget_resets_at()
        spent_usd = spend_today_usd()
        if spent_usd >= ceiling:
            # The message is the owner's sentence, word for word: the jobs report it, and
            # the interface recognises it (COST_CEILING_MARKER).
            return LLMCostCeilingReached(cost_ceiling_message(spent_usd, ceiling),
                                         resumes_at=resets.timestamp(), spent=spent_usd, ceiling=ceiling)
    return None


def check_allowed(purpose: str = "", *, embedding: bool = False) -> None:
    """Raise `LLMCallBlocked` if the master switch is off, the brake is on, or, for a chat call,
    the day's token budget is spent or the day's cost ceiling is reached
    (`LLMTokenBudgetReached`, `LLMCostCeilingReached`). Every metered call asks first (chat,
    embeddings with `embedding=True`, streams, the assistant), before any request is sent. A
    refusal by the ceiling, or by the admin brake, is told to the scope open in this thread
    (`CeilingScope`): the work waits for calls to be allowed again."""
    refusal = _refusal(purpose, embedding=embedding)
    if refusal is None:
        return
    if isinstance(refusal, LLMCostCeilingReached):
        _note_ceiling_refusal(refusal)
        _note_scopes(refusal, current_ceiling_scope())
    elif isinstance(refusal, LLMAdminPaused):
        _note_scopes(refusal, current_ceiling_scope())
    raise refusal


def calls_allowed(*, embedding: bool = False) -> bool:
    """True when a call would be let through right now: a chat call, or an embedding with
    `embedding=True` (which the daily ceilings never refuse). A probe: unlike `check_allowed`,
    it is not a refusal, and the ceiling does not count it as one."""
    return _refusal(embedding=embedding) is None


# ── the metered client ───────────────────────────────────────────────────────

def _caller_name(depth: int = 2) -> str:
    """Name of the function that asked for a client - used as the usage `purpose`."""
    try:
        import inspect
        f = inspect.currentframe()
        for _ in range(depth):
            f = f.f_back if f is not None else None
        return f.f_code.co_name if f is not None else "unknown"
    except Exception:
        return "unknown"


def _create_with_repair(create, args: tuple, kwargs: dict):
    """Make one chat call in the shape the model accepts, and if the API refuses a
    parameter anyway, do what the refusal says and try again.

    The retry is bounded and strictly shrinking: every round removes one parameter from
    the request, so at most `_MAX_REPAIRS_PER_CALL` rounds can happen and the last
    attempt always raises. A refused parameter costs nothing (the request is rejected
    before any tokens are read), which is what makes retrying it safe to do silently."""
    kwargs = shape_chat_kwargs(kwargs)
    for attempt in range(_MAX_REPAIRS_PER_CALL + 1):
        try:
            return create(*args, **kwargs)
        except Exception as exc:
            repair = (None if attempt == _MAX_REPAIRS_PER_CALL
                      else _repair_from_error(exc, kwargs))
            if repair is None:
                raise
            param, replacement = repair
            _remember_repair(kwargs.get("model") or "", param, replacement)
            kwargs = _apply_repair(kwargs, param, replacement)
    raise AssertionError("unreachable: the last attempt re-raises")  # pragma: no cover


def _ask_for_stream_usage(kwargs: dict) -> dict:
    """A streamed request asks the API to append its usage: without `stream_options` a
    stream carries no usage at all (see the module docstring). The caller's own
    `stream_options` are kept. Pure, and a copy."""
    if not kwargs.get("stream") or "stream_options" in kwargs:
        return kwargs
    return {**kwargs, "stream_options": {"include_usage": True}}


def _record_quietly(purpose: str, model: str, usage) -> None:
    try:
        record(purpose, model, usage)
    except Exception as e:
        logger.debug(f"llm_usage stream metering failed ({purpose}): {e}")


#: Characters per token for the ESTIMATE of a stream that ended without its usage. A token
#: of English prose is about four characters, of French a little less: three overestimates
#: both, and an estimate that feeds a spending ceiling errs on the dear side.
_CHARS_PER_TOKEN_ESTIMATE = 3


def _delta_chars(chunk) -> int:
    """Characters of answer text a streamed chunk carries (its `delta.content`)."""
    try:
        n = 0
        for choice in getattr(chunk, "choices", None) or []:
            content = getattr(getattr(choice, "delta", None), "content", None)
            if isinstance(content, str):
                n += len(content)
        return n
    except Exception:                                    # noqa: BLE001 - accounting never breaks a call
        return 0


def estimated_stream_cost_usd(model: str, request: dict | None, completion_chars: int) -> float:
    """What a stream that ended without its usage cost, at the dear end: the whole request
    (its messages and tools, as JSON, keys included) at the input price, and the answer text
    seen before the end at the output price. Reasoning tokens a model spent and never showed
    cannot be seen, so they are not in it."""
    request = request or {}
    sent = json.dumps({k: request.get(k) for k in ("messages", "tools") if request.get(k) is not None},
                      ensure_ascii=False, default=str)
    prompt = math.ceil(len(sent) / _CHARS_PER_TOKEN_ESTIMATE)
    completion = math.ceil(max(0, int(completion_chars or 0)) / _CHARS_PER_TOKEN_ESTIMATE)
    return cost_usd(model or "unknown", prompt, completion)


def _end_of_stream(purpose: str, model: str, usage, request: dict | None, completion_chars: int) -> None:
    """A stream has ended, however it ended. Its row is what was seen, nothing invented: the
    usage when its last chunk brought it. Without it (the client went away mid-answer, the
    connection dropped), OpenAI still bills the prompt it read and the tokens it wrote, and a
    row at zero let that spend pass under the daily ceiling: the assistant sends a context of
    10 to 30 thousand tokens, and every answer a closed tab cut was free for the ceiling. The
    ceiling now counts an estimate of it, in this process (`_add_cost`, the share no row
    holds), while the row keeps saying what was seen."""
    _record_quietly(purpose, model, usage)
    if usage is not None:
        return
    try:
        usd = estimated_stream_cost_usd(model, request, completion_chars)
        _add_cost(usd, recorded=False)
        logger.info(f"llm_usage: stream {purpose} ({model}) ended without its usage; "
                    f"${usd:.4f} estimated for the daily ceiling")
    except Exception as e:                               # noqa: BLE001 - accounting never breaks a call
        logger.debug(f"llm_usage stream estimate failed ({purpose}): {e}")


class _MeteredStream:
    """A stream passed through chunk by chunk. The usage sits in the chunk that carries
    it (the last one when the API was asked for it); it is recorded when the iteration
    ends, however it ends: a client that goes away after the first token still leaves a
    row, at what was seen, and nothing invented, and the ceiling counts an estimate of what
    it cost (`_end_of_stream`). The SDK stream's other surface stays reachable through
    attribute access."""

    def __init__(self, inner, purpose: str, model: str, request: dict | None = None):
        self._inner, self._purpose, self._model, self._request = inner, purpose, model, request

    def __iter__(self):
        usage = None
        chars = 0
        try:
            for chunk in self._inner:
                seen = getattr(chunk, "usage", None)
                if seen is not None:
                    usage = seen
                chars += _delta_chars(chunk)
                yield chunk
        finally:
            _end_of_stream(self._purpose, self._model, usage, self._request, chars)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)


class _MeteredAsyncStream:
    """Async twin of `_MeteredStream`."""

    def __init__(self, inner, purpose: str, model: str, request: dict | None = None):
        self._inner, self._purpose, self._model, self._request = inner, purpose, model, request

    async def __aiter__(self):
        usage = None
        chars = 0
        try:
            async for chunk in self._inner:
                seen = getattr(chunk, "usage", None)
                if seen is not None:
                    usage = seen
                chars += _delta_chars(chunk)
                yield chunk
        finally:
            _end_of_stream(self._purpose, self._model, usage, self._request, chars)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)


def _check_for(purpose: str, scope: CeilingScope | None, embedding: bool = False) -> None:
    """`check_allowed`, and a refusal by the ceiling or the admin brake told to the scope of the
    work that created the client as well as to the scope of this thread (`CeilingScope`). An
    embedding call (`embedding`) is asked as one: the daily ceilings never refuse it."""
    try:
        check_allowed(purpose, embedding=embedding)
    except (LLMCostCeilingReached, LLMAdminPaused) as exc:
        _note_scopes(exc, scope)
        raise


def _wrap(create, purpose: str, kind: str):
    # The work this client was created for: a pass creates its client, then hands it to a pool
    # of workers whose threads have no scope of their own.
    scope = current_ceiling_scope()
    # The surface decides what the call is, whatever model it names: `embeddings.create` is an
    # embedding, outside the daily ceilings; `chat.completions.create` is a chat call.
    embedding = kind == "embeddings"

    def metered(*args, **kwargs):
        _check_for(purpose, scope, embedding)
        kwargs = _ask_for_stream_usage(kwargs)
        resp = (_create_with_repair(create, args, kwargs) if kind == "chat"
                else create(*args, **kwargs))
        try:
            model = kwargs.get("model") or getattr(resp, "model", "") or "unknown"
            if kwargs.get("stream"):
                # A stream is an iterator, not a response object: its usage comes with its
                # last chunk, so the wrapper handed back records it when the stream ends.
                return _MeteredStream(resp, f"{purpose}:{kind}", model, kwargs)
            record(f"{purpose}:{kind}", model, getattr(resp, "usage", None))
            # A truncated answer, named at the moment it happens. Every call site here is
            # wrapped in `except Exception`, so a completion cut off at the ceiling used to
            # surface as whatever the caller then failed to do with it - a JSONDecodeError
            # about an unterminated string, pointing at the parser instead of the ceiling.
            _warn_if_truncated(resp, f"{purpose}:{kind}", model, kwargs)
        except Exception as e:
            logger.debug(f"llm_usage metering failed ({purpose}/{kind}): {e}")
        return resp
    return metered


def _warn_if_truncated(resp, purpose: str, model: str, kwargs: dict) -> None:
    """Log once per truncated completion, with the ceiling that cut it."""
    try:
        if getattr(resp.choices[0], "finish_reason", None) != "length":
            return
    except (AttributeError, IndexError, TypeError):
        return
    ceiling = kwargs.get("max_completion_tokens") or kwargs.get("max_tokens") or "unset"
    logger.warning(
        f"{purpose} ({model}): the answer hit its ceiling of {ceiling} tokens and is "
        "incomplete. Anything parsing it as JSON will fail on a syntax error that is not "
        "a syntax error.")


def instrument(client, purpose: str):
    """Wrap a live OpenAI client's two spending surfaces in place, then return it."""
    for attr, kind in (("chat", "chat"), ("embeddings", "embeddings")):
        try:
            target = client.chat.completions if attr == "chat" else client.embeddings
            target.create = _wrap(target.create, purpose, kind)
        except Exception as e:                       # SDK shape changed - never fatal
            logger.warning(f"llm_usage could not instrument {attr}: {e}")
    return client


def MeteredOpenAI(*args, purpose: str | None = None, **kwargs):
    """Drop-in for `openai.OpenAI` that records what every call spends.

    Named like a class because it replaces one at the import site; it is a factory, so
    the real client (and any future SDK surface) passes through unchanged.
    """
    from openai import OpenAI
    return instrument(OpenAI(*args, **kwargs), purpose or _caller_name())


async def _acreate_with_repair(create, a: tuple, kw: dict):
    """Async twin of `_create_with_repair`; same bound, same reasoning."""
    kw = shape_chat_kwargs(kw)
    for attempt in range(_MAX_REPAIRS_PER_CALL + 1):
        try:
            return await create(*a, **kw)
        except Exception as exc:
            repair = (None if attempt == _MAX_REPAIRS_PER_CALL
                      else _repair_from_error(exc, kw))
            if repair is None:
                raise
            param, replacement = repair
            _remember_repair(kw.get("model") or "", param, replacement)
            kw = _apply_repair(kw, param, replacement)
    raise AssertionError("unreachable: the last attempt re-raises")  # pragma: no cover


def instrument_async(client, purpose: str):
    """Async twin of `instrument`: the same two surfaces, awaited, and a streamed call
    handed back as a metered async iterator (see `_MeteredAsyncStream`)."""
    scope = current_ceiling_scope()

    def _wrap_async(create, kind: str):
        async def metered(*a, **kw):
            _check_for(purpose, scope, kind == "embeddings")
            kw = _ask_for_stream_usage(kw)
            resp = (await _acreate_with_repair(create, a, kw) if kind == "chat"
                    else await create(*a, **kw))
            try:
                model = kw.get("model") or getattr(resp, "model", "") or "unknown"
                if kw.get("stream"):
                    return _MeteredAsyncStream(resp, f"{purpose}:{kind}", model, kw)
                record(f"{purpose}:{kind}", model, getattr(resp, "usage", None))
            except Exception as e:
                logger.debug(f"llm_usage async metering failed ({purpose}/{kind}): {e}")
            return resp
        return metered

    for attr, kind in (("chat", "chat"), ("embeddings", "embeddings")):
        try:
            target = client.chat.completions if attr == "chat" else client.embeddings
            target.create = _wrap_async(target.create, kind)
        except Exception as e:
            logger.warning(f"llm_usage could not instrument async {attr}: {e}")
    return client


def MeteredAsyncOpenAI(*args, purpose: str | None = None, **kwargs):
    """Async counterpart of `MeteredOpenAI`. Both current async call sites stream: the
    switch, the budget and, since the stream asks for its usage, the token counts apply."""
    from openai import AsyncOpenAI
    return instrument_async(AsyncOpenAI(*args, **kwargs), purpose or _caller_name())


# ── reporting ────────────────────────────────────────────────────────────────

def summary(hours: int = 24) -> dict:
    """Usage over the last `hours`, broken down by purpose and model.

    This is the query the app could not answer before: which loop is spending, and how
    much. Sorted by tokens so the top row is the thing to look at first.

    And what it costs: `cost_today_usd` is the figure the ceiling compares with
    `daily_cost_budget_usd` (0 means no ceiling), over the budget's day, which started at
    the last midnight in `budget_timezone` and ends at `budget_resets_at`. Each row carries
    `estimated_usd`, at the prices of `prices()`.

    The ceiling counts the chat calls only, so the day is split: `chat_cost_today_usd` (the
    same figure as `cost_today_usd`, the one the ceiling compares) and
    `embedding_cost_today_usd` (metered, never capped). `tokens_today` is the chat calls'
    tokens, the figure the token budget compares.
    """
    resets = budget_resets_at()
    out: dict = {"hours": hours, "enabled": openai_enabled(),
                 "daily_token_budget": daily_token_budget(),
                 "tokens_today": 0, "total_tokens": 0, "total_calls": 0, "by_purpose": [],
                 "daily_cost_budget_usd": daily_cost_budget_usd(),
                 "cost_today_usd": 0.0,
                 "chat_cost_today_usd": 0.0,
                 "embedding_cost_today_usd": 0.0,
                 "budget_timezone": budget_timezone_name(),
                 "budget_resets_at": resets.isoformat(),
                 "total_estimated_usd": 0.0}
    try:
        chat = round(spend_today_usd(force=True), 4)
        out["cost_today_usd"] = out["chat_cost_today_usd"] = chat
        out["embedding_cost_today_usd"] = round(embedding_spend_today_usd(), 4)
    except Exception as e:                           # noqa: BLE001 - a report never fails on its figures
        logger.debug(f"llm_usage summary cost failed: {e}")
    if _engine is None:
        out["error"] = "no database configured"
        return out
    try:
        from sqlalchemy import text
        with _engine.connect() as c:
            rows = c.execute(text("""
                SELECT purpose, model, COUNT(*) AS calls,
                       SUM(prompt_tokens) AS prompt_tokens,
                       SUM(completion_tokens) AS completion_tokens,
                       SUM(total_tokens) AS total_tokens,
                       MAX(ts) AS last_call
                FROM llm_usage WHERE ts >= now() - make_interval(hours => :h)
                GROUP BY purpose, model ORDER BY SUM(total_tokens) DESC NULLS LAST
            """), {"h": max(1, int(hours))}).mappings().all()
        out["by_purpose"] = [{
            "purpose": r["purpose"], "model": r["model"], "calls": int(r["calls"] or 0),
            "prompt_tokens": int(r["prompt_tokens"] or 0),
            "completion_tokens": int(r["completion_tokens"] or 0),
            "total_tokens": int(r["total_tokens"] or 0),
            "estimated_usd": round(cost_usd(r["model"], int(r["prompt_tokens"] or 0),
                                            int(r["completion_tokens"] or 0),
                                            int(r["total_tokens"] or 0)), 4),
            "last_call": r["last_call"].isoformat() if r["last_call"] else None,
        } for r in rows]
        out["total_tokens"] = sum(r["total_tokens"] for r in out["by_purpose"])
        out["total_calls"] = sum(r["calls"] for r in out["by_purpose"])
        out["total_estimated_usd"] = round(sum(r["estimated_usd"] for r in out["by_purpose"]), 4)
        out["tokens_today"] = spend_today(force=True)
    except Exception as e:
        out["error"] = str(e)
    return out
