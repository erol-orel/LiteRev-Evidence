"""An open model served at the university answers the chat roles the owner hands it.

Asked for on 16 December 2026: "use open-source free models", served on Hactar, the LLM compute
node of the University of Geneva (two AMD Radeon Pro W7900 of 48 GB, dedicated, no queue), so
that the passes over the articles stop paying OpenAI and, later, so that hospital data never
leave the university.

Any server that speaks OpenAI's chat completions API answers here (vLLM, Ollama's /v1,
llama.cpp's server, LiteLLM, Open WebUI's /api): LOCAL_LLM_BASE_URL names it (the path up to
`/v1`, or `/api` for Open WebUI), LOCAL_LLM_API_KEY its key when it asks for one, LOCAL_LLM_MODEL
the model it serves (LOCAL_LLM_MODEL_BULK, _WRITE and _CHAT one per role). Which roles it
answers is the admin panel's LLM_LOCAL_ROLES (off by default): `llm_usage.model_for` then names
`local/<model>` for those roles, and the metered client of llm_usage hands every chat request
naming such a model to this module, AFTER the switch, the brake and the daily ceiling have let
it through, and records it at $0 under that name.

The call sites do not change: they send an OpenAI request and read an OpenAI answer. Only what
an open server may refuse is taken out of the request (`shape`): OpenAI's tier, its stored
completions and prediction fields, the reasoning effort unless LOCAL_LLM_REASONING_EFFORT names
one the served model reads (gpt-oss does: low, medium, high), and `max_completion_tokens`,
sent as `max_tokens` with LOCAL_LLM_HEADROOM_TOKENS more for the thinking. A JSON schema is kept (vLLM and Ollama both honour it) unless
LOCAL_LLM_JSON says `object` (a plain JSON object asked) or `off`.

The node is experimental. When it cannot answer (unreachable, too slow, overloaded, its key or
its model refused), the same request goes to the role's OpenAI model, and the next calls go
there directly for LOCAL_LLM_COOLDOWN_S, so a pass never waits on a dead server call after
call. LOCAL_LLM_FALLBACK=off forbids that: a call then fails as the node failed, which is what
data that must not leave the university need. A request the node refused as malformed is never
sent elsewhere (it would be refused there too, and it is charged to its item like any other),
except a prompt too long for the node's context window, which OpenAI's wider one may take.

Errors come out as `llm_usage.LLMProviderError` with provider "local", never as the OpenAI
SDK's own exceptions: those would read as OpenAI's account refusing (a 401 from the node would
pause every OpenAI call).
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger("local-llm")

#: The prefix that names a model of the local server in `llm_usage` (`local/gpt-oss-120b`):
#: the model chosen is the server called, and the meter records it at $0 under that name.
PREFIX = "local/"

#: How long a call may take, by default: an extraction writes up to some 12,000 tokens, and a
#: shared node may serve it at a few dozen tokens a second.
DEFAULT_TIMEOUT_S = 900.0
#: How long the calls go straight to OpenAI after the node failed to answer one.
DEFAULT_COOLDOWN_S = 120.0

#: Fields of an OpenAI request an open server may refuse or misread: OpenAI's tier, its stored
#: completions, prediction and verbosity, and the user tag.
_DROPPED = ("service_tier", "store", "metadata", "prediction", "verbosity", "user", "safety_identifier",
            "prompt_cache_key")

#: Tokens added to the ceiling the call site wrote, by default: the open models that reason
#: (gpt-oss, Qwen3) think before they answer, inside the same `max_tokens`, as OpenAI's do
#: inside `max_completion_tokens` (`llm_usage.REASONING_HEADROOM_TOKENS`). LOCAL_LLM_HEADROOM_TOKENS.
DEFAULT_HEADROOM_TOKENS = 4000

#: A request the node refused because the prompt does not fit its context window: refused as
#: malformed, yet OpenAI's window is far wider, so it may go there (`too_long`).
_RE_TOO_LONG = re.compile(r"context length|context window|maximum context|too many tokens|prompt is too long"
                          r"|exceeds the (?:max|context)|input (?:is )?too long", re.I)

#: The categories after which the request may be asked of OpenAI instead (`LOCAL_LLM_FALLBACK`):
#: every failure of the node itself, never a request it refused as malformed.
FALLBACK_CATEGORIES = frozenset({"key", "configuration", "rate_limit", "timeout", "connection", "server"})

_state_lock = threading.Lock()
_down_until = [0.0]
_last_failure: dict[str, Any] = {}
_clients: dict[tuple, Any] = {}


# ── Configuration, read at call time ─────────────────────────────────────────
def base_url() -> str:
    """The server's OpenAI-compatible root (`https://hactar.example/v1`), or ""."""
    return (os.getenv("LOCAL_LLM_BASE_URL") or "").strip().rstrip("/")


def host() -> str:
    """The server's host alone, for the panel: never its path, never a key."""
    try:
        return urlsplit(base_url()).hostname or ""
    except ValueError:
        return ""


def api_key() -> str:
    """The key the server asks for; a placeholder when it asks for none (the SDK wants one)."""
    return (os.getenv("LOCAL_LLM_API_KEY") or "").strip() or "not-needed"


def has_key() -> bool:
    return bool((os.getenv("LOCAL_LLM_API_KEY") or "").strip())


def served_model(role: str) -> str:
    """The model the server answers a role with: LOCAL_LLM_MODEL_<ROLE>, else LOCAL_LLM_MODEL."""
    return ((os.getenv(f"LOCAL_LLM_MODEL_{role.upper()}") or "").strip()
            or (os.getenv("LOCAL_LLM_MODEL") or "").strip())


def configured(role: str | None = None) -> bool:
    """A server is named, and a model for `role` (for any role when None)."""
    if not base_url():
        return False
    roles = (role,) if role else ("bulk", "write", "chat")
    return any(served_model(r) for r in roles)


def timeout_s() -> float:
    try:
        return max(10.0, float(os.getenv("LOCAL_LLM_TIMEOUT_S") or DEFAULT_TIMEOUT_S))
    except ValueError:
        return DEFAULT_TIMEOUT_S


def cooldown_s() -> float:
    try:
        return max(0.0, float(os.getenv("LOCAL_LLM_COOLDOWN_S") or DEFAULT_COOLDOWN_S))
    except ValueError:
        return DEFAULT_COOLDOWN_S


def headroom_tokens() -> int:
    try:
        return max(0, int(os.getenv("LOCAL_LLM_HEADROOM_TOKENS") or DEFAULT_HEADROOM_TOKENS))
    except ValueError:
        return DEFAULT_HEADROOM_TOKENS


def fallback_allowed() -> bool:
    """LOCAL_LLM_FALLBACK: whether a request the node could not answer goes to OpenAI (on by
    default; off for data that must not leave the university)."""
    return (os.getenv("LOCAL_LLM_FALLBACK") or "on").strip().lower() not in ("0", "off", "false", "no")


def is_local(model: str | None) -> bool:
    return str(model or "").strip().lower().startswith(PREFIX)


def bare(model: str) -> str:
    """The model name the server knows: without PREFIX."""
    m = str(model or "").strip()
    return m[len(PREFIX):] if m.lower().startswith(PREFIX) else m


# ── The node's health, as this process saw it ────────────────────────────────
def down() -> bool:
    """The node failed to answer less than LOCAL_LLM_COOLDOWN_S ago."""
    return time.monotonic() < _down_until[0]


def mark_down(category: str, message: str) -> None:
    with _state_lock:
        _down_until[0] = time.monotonic() + cooldown_s()
        _last_failure.update(category=category, message=message[:300], at=time.time())


def last_failure() -> dict[str, Any]:
    with _state_lock:
        return dict(_last_failure)


# ── The request ──────────────────────────────────────────────────────────────
def shape(kwargs: dict) -> dict:
    """The request as an open OpenAI-compatible server takes it (module docstring)."""
    out = {k: v for k, v in kwargs.items() if k not in _DROPPED and k != "timeout"}
    out["model"] = bare(str(kwargs.get("model") or ""))
    if "max_completion_tokens" in out:
        ceiling = out.pop("max_completion_tokens")
        out.setdefault("max_tokens", ceiling)
    if isinstance(out.get("max_tokens"), int) and out["max_tokens"] > 0:
        out["max_tokens"] += headroom_tokens()
    effort = (os.getenv("LOCAL_LLM_REASONING_EFFORT") or "").strip().lower()
    out.pop("reasoning_effort", None)
    if effort and effort not in ("none", "off"):
        out["reasoning_effort"] = effort
    fmt = out.get("response_format")
    mode = (os.getenv("LOCAL_LLM_JSON") or "schema").strip().lower()
    if isinstance(fmt, dict) and fmt.get("type") == "json_schema":
        if mode == "object":
            out["response_format"] = {"type": "json_object"}
        elif mode == "off":
            out.pop("response_format")
    elif isinstance(fmt, dict) and fmt.get("type") == "json_object" and mode == "off":
        out.pop("response_format")
    return out


def category_of(exc: BaseException) -> tuple[str, int | None]:
    """The category of a failure of the OpenAI SDK talking to the node, and its HTTP status."""
    names = {c.__name__ for c in type(exc).__mro__}
    status = getattr(exc, "status_code", None)
    if "APITimeoutError" in names or isinstance(exc, TimeoutError):
        return "timeout", status
    if "APIConnectionError" in names or isinstance(exc, ConnectionError):
        return "connection", status
    if "AuthenticationError" in names or status == 401:
        return "key", status
    if "PermissionDeniedError" in names or "NotFoundError" in names or status in (403, 404):
        return "configuration", status
    if "RateLimitError" in names or status == 429:
        return "rate_limit", status
    if isinstance(status, int) and status >= 500:
        return "server", status
    return "bad_request", status


def _client(asynchronous: bool, max_retries: int | None):
    key = (asynchronous, base_url(), api_key(), max_retries)
    with _state_lock:
        if key not in _clients:
            from openai import AsyncOpenAI, OpenAI
            cls = AsyncOpenAI if asynchronous else OpenAI
            _clients[key] = cls(base_url=base_url(), api_key=api_key(), timeout=timeout_s(),
                                max_retries=0 if max_retries is None else min(int(max_retries), 2))
        return _clients[key]


def _error(exc: BaseException):
    """The SDK's failure as `llm_usage.LLMProviderError`, provider "local", key masked."""
    import llm_usage
    category, status = category_of(exc)
    try:
        from api.core import redact_keys
        said = redact_keys(exc)
    except Exception:                                        # noqa: BLE001 - the plain text then
        said = str(exc)
        if has_key():
            said = said.replace((os.getenv("LOCAL_LLM_API_KEY") or "").strip(), "<LOCAL_LLM_API_KEY>")
    if category in FALLBACK_CATEGORIES:
        mark_down(category, said)
    error = llm_usage.LLMProviderError(f"local server ({host() or 'unset'}): {said[:400]}",
                                       category=category, provider="local", status_code=status)
    error.too_long = category == "bad_request" and bool(_RE_TOO_LONG.search(said))
    return error


def _timeout(timeout: float | None) -> float:
    return max(float(timeout or 0), timeout_s())


def create(kwargs: dict, *, timeout: float | None = None, max_retries: int | None = None):
    """One chat call to the node, the request shaped for it; an OpenAI-shaped answer back, or
    `LLMProviderError` (provider "local")."""
    if not base_url():
        import llm_usage
        raise llm_usage.LLMProviderError("LOCAL_LLM_BASE_URL is not set on the server",
                                         category="configuration", provider="local")
    try:
        return _client(False, max_retries).chat.completions.create(**shape(kwargs), timeout=_timeout(timeout))
    except Exception as exc:                                 # noqa: BLE001 - every failure named
        raise _error(exc) from exc


async def acreate(kwargs: dict, *, timeout: float | None = None, max_retries: int | None = None):
    """Async twin of `create`."""
    if not base_url():
        import llm_usage
        raise llm_usage.LLMProviderError("LOCAL_LLM_BASE_URL is not set on the server",
                                         category="configuration", provider="local")
    try:
        return await _client(True, max_retries).chat.completions.create(**shape(kwargs),
                                                                        timeout=_timeout(timeout))
    except Exception as exc:                                 # noqa: BLE001 - every failure named
        raise _error(exc) from exc


def status() -> dict[str, Any]:
    """What the panel and /admin/limits show: whether a server is named (its host only), the
    model of each role, whether a key is set (never its value), the fallback, and the last
    failure this process saw. Reads nothing over the network."""
    failure = last_failure()
    return {
        "configured": configured(),
        "host": host(),
        "has_key": has_key(),
        "models": {r: served_model(r) or None for r in ("bulk", "write", "chat")},
        "fallback": fallback_allowed(),
        "down": down(),
        "last_failure": ({"category": failure.get("category"), "at": failure.get("at")}
                         if failure else None),
    }
