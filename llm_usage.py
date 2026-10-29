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

Three controls, all off by default so that installing this changes no behaviour:

  OPENAI_ENABLED=0             refuse every call, immediately, without a request.
  LLM_DAILY_TOKEN_BUDGET=N     refuse once N tokens have been recorded since midnight
                               UTC (0 = no budget, the default).
  LLM_USAGE_LOGGING=0          stop recording (the accounting itself, not the calls).

A refusal raises `LLMCallBlocked`. Call sites already wrap their LLM calls in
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

import logging
import os
import re
import threading
import time
from datetime import datetime, timezone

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
    sends nothing at all and accepts the API's own choice."""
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

#: Cached total of today's recorded tokens, so the budget costs one query a minute
#: instead of one per call. Refreshed from the table so several workers converge.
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
    """An OpenAI call was refused locally - by the master switch or the daily budget."""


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
    returns a string gives the reason; a bare True reads as the quota breaker."""

    def __init__(self, limit: int = TRANSIENT_STREAK_LIMIT, cooldown=None):
        self.limit = max(1, int(limit))
        self.n_transient = 0
        self.reason: str | None = None
        self._streak = 0
        self._cooldown = cooldown
        self._lock = threading.Lock()

    def preflight(self, purpose: str = "") -> bool:
        """True (and `reason` set) when no call can be made right now: the master switch is
        off, the day's budget is spent, or the circuit breaker is open. A job asks before it
        starts, so it says why instead of queueing calls that would all be refused."""
        try:
            check_allowed(purpose)
        except LLMCallBlocked as exc:
            with self._lock:
                self.reason = f"calls refused: {str(exc)[:200]}"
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
                except Exception:                      # a broken probe must not stop a job
                    pass
            return self.reason is not None


# ── configuration ────────────────────────────────────────────────────────────

def configure(engine) -> None:
    """Give the module the SQLAlchemy engine to record into. Idempotent."""
    global _engine
    _engine = engine


def _flag(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() not in ("0", "false", "no", "off")


def openai_enabled() -> bool:
    return _flag("OPENAI_ENABLED")


def daily_token_budget() -> int:
    """Tokens allowed per UTC day, or 0 for unlimited (the default)."""
    try:
        return max(0, int(os.getenv("LLM_DAILY_TOKEN_BUDGET", "0")))
    except (TypeError, ValueError):
        return 0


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


def record(purpose: str, model: str, usage) -> int:
    """Persist one call's usage. Returns the total tokens recorded (0 if not recorded).

    Best effort by construction: a failure here is logged at debug and swallowed. An
    accounting table that can take the app down is worse than no accounting table.
    """
    prompt, completion, total = _usage_fields(usage)
    if not _flag("LLM_USAGE_LOGGING") or _engine is None:
        return total
    try:
        from sqlalchemy import text
        with _engine.begin() as c:
            c.execute(text(
                "INSERT INTO llm_usage (purpose, model, prompt_tokens, completion_tokens,"
                " total_tokens) VALUES (:p, :m, :pt, :ct, :tt)"),
                {"p": (purpose or "unknown")[:120], "m": (model or "unknown")[:80],
                 "pt": prompt, "ct": completion, "tt": total})
    except Exception as e:
        logger.debug(f"llm_usage record failed ({purpose}/{model}): {e}")
        return total
    with _spend_lock:
        if _spend_cache["day"] == _utc_day():
            _spend_cache["tokens"] += total
    return total


def _utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def spend_today(force: bool = False) -> int:
    """Tokens recorded since midnight UTC, cached for `_SPEND_TTL_SECONDS`."""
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
                    "WHERE ts >= date_trunc('day', now() AT TIME ZONE 'UTC')")).scalar() or 0)
        except Exception as e:
            logger.debug(f"llm_usage spend_today failed: {e}")
            # Unknown spend must not act like zero spend under a budget, nor block every
            # call when the table is simply missing. Reuse the last known figure.
            with _spend_lock:
                return int(_spend_cache["tokens"] if _spend_cache["day"] == day else 0)
    with _spend_lock:
        _spend_cache.update(day=day, tokens=total, checked_at=time.time())
    return total


def check_allowed(purpose: str = "") -> None:
    """Raise `LLMCallBlocked` if the master switch is off or the day's budget is spent."""
    if not openai_enabled():
        raise LLMCallBlocked(
            f"OpenAI calls are disabled (OPENAI_ENABLED=0){f' [{purpose}]' if purpose else ''}")
    budget = daily_token_budget()
    if budget and spend_today() >= budget:
        raise LLMCallBlocked(
            f"daily LLM budget reached ({spend_today()}/{budget} tokens today)"
            f"{f' [{purpose}]' if purpose else ''}. Raise LLM_DAILY_TOKEN_BUDGET or wait "
            "for the UTC day to roll over.")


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


class _MeteredStream:
    """A stream passed through chunk by chunk. The usage sits in the chunk that carries
    it (the last one when the API was asked for it); it is recorded when the iteration
    ends, however it ends: a client that goes away after the first token still leaves a
    row, at what was seen, and nothing invented. The SDK stream's other surface stays
    reachable through attribute access."""

    def __init__(self, inner, purpose: str, model: str):
        self._inner, self._purpose, self._model = inner, purpose, model

    def __iter__(self):
        usage = None
        try:
            for chunk in self._inner:
                seen = getattr(chunk, "usage", None)
                if seen is not None:
                    usage = seen
                yield chunk
        finally:
            _record_quietly(self._purpose, self._model, usage)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)


class _MeteredAsyncStream:
    """Async twin of `_MeteredStream`."""

    def __init__(self, inner, purpose: str, model: str):
        self._inner, self._purpose, self._model = inner, purpose, model

    async def __aiter__(self):
        usage = None
        try:
            async for chunk in self._inner:
                seen = getattr(chunk, "usage", None)
                if seen is not None:
                    usage = seen
                yield chunk
        finally:
            _record_quietly(self._purpose, self._model, usage)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)


def _wrap(create, purpose: str, kind: str):
    def metered(*args, **kwargs):
        check_allowed(purpose)
        kwargs = _ask_for_stream_usage(kwargs)
        resp = (_create_with_repair(create, args, kwargs) if kind == "chat"
                else create(*args, **kwargs))
        try:
            model = kwargs.get("model") or getattr(resp, "model", "") or "unknown"
            if kwargs.get("stream"):
                # A stream is an iterator, not a response object: its usage comes with its
                # last chunk, so the wrapper handed back records it when the stream ends.
                return _MeteredStream(resp, f"{purpose}:{kind}", model)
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
    def _wrap_async(create, kind: str):
        async def metered(*a, **kw):
            check_allowed(purpose)
            kw = _ask_for_stream_usage(kw)
            resp = (await _acreate_with_repair(create, a, kw) if kind == "chat"
                    else await create(*a, **kw))
            try:
                model = kw.get("model") or getattr(resp, "model", "") or "unknown"
                if kw.get("stream"):
                    return _MeteredAsyncStream(resp, f"{purpose}:{kind}", model)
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
    """
    out: dict = {"hours": hours, "enabled": openai_enabled(),
                 "daily_token_budget": daily_token_budget(),
                 "tokens_today": 0, "total_tokens": 0, "total_calls": 0, "by_purpose": []}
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
            "last_call": r["last_call"].isoformat() if r["last_call"] else None,
        } for r in rows]
        out["total_tokens"] = sum(r["total_tokens"] for r in out["by_purpose"])
        out["total_calls"] = sum(r["calls"] for r in out["by_purpose"])
        out["tokens_today"] = spend_today(force=True)
    except Exception as e:
        out["error"] = str(e)
    return out
