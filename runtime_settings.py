"""Limits the owner changes from the admin panel, at run time, without a restart.

The owner asked on 29 October 2026 to change "some limits (daily limit, etc.) directly in the
dashboard". A FIXED allowlist of settings (`SETTINGS`) can be changed that way, and nothing
else: there is no "set any environment variable", and an unknown name is refused. The article
caps (EPI_PARAM_MAX_ARTICLES, CONCEPT_MAX_ARTICLES, EXTRACTION_MAX_ARTICLES...) are not in it:
CLAUDE.md makes them an operational fallback, not a setting to flip from a panel.

Precedence, for every setting of the allowlist:

    1. the dashboard override (the `runtime_setting` table, written by PUT /admin/limits);
    2. the server's environment (/etc/literev-api.env, read at start);
    3. the code default.

`value(name)` is THE reader, used by every allowlisted setting. It is cached in memory a few
seconds (`CACHE_TTL_S`) and refreshed from the database, so several processes converge, and it
NEVER raises: a database that cannot be read (down, the table missing) keeps the overrides
this process last knew, and means the environment value only in a process that never read
them, with one warning per outage. Each write is logged in `runtime_setting_change`
(append-only: the name, the old and new values, when), never a key and never an address.

A top-level module, like llm_usage, which imports it: it imports nothing of the application at
module level (the readers of the environment that live elsewhere are imported inside the
functions that need them), so no import cycle can form.
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

logger = logging.getLogger("runtime-settings")

#: Set by `configure()` (api/schema_boot.py, with the other boot DDL). Without it, no override
#: is read and none can be written: every setting is its environment value.
_engine = None

DDL = (
    """CREATE TABLE IF NOT EXISTS runtime_setting (
        name        TEXT PRIMARY KEY,
        value_json  JSONB NOT NULL,
        updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    # Append-only: what changed, from what to what, and when. Never the key that made the change
    # nor the address it came from.
    """CREATE TABLE IF NOT EXISTS runtime_setting_change (
        id              BIGSERIAL PRIMARY KEY,
        name            TEXT NOT NULL,
        action          TEXT NOT NULL,
        old_value_json  JSONB,
        new_value_json  JSONB,
        changed_at      TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS idx_runtime_setting_change_at ON runtime_setting_change (changed_at DESC, id DESC)",
)

#: Seconds an override stays cached in memory before the table is read again.
CACHE_TTL_S = 5.0

_FALSY = ("0", "false", "no", "off")
_TRUTHY = ("1", "true", "yes", "on")


def configure(engine) -> None:
    """Give the layer the SQLAlchemy engine to read and write overrides with. Idempotent.

    Every process that pays for OpenAI calls must call it, or it never sees the overrides (the
    brake, a lowered ceiling): `llm_usage.configure` does, so any process that meters its
    calls reads them (the API, embed_corpus.py, scripts/extract_pico_batch.py)."""
    global _engine
    _engine = engine
    _forget_everything()


# ── Readers of the environment ───────────────────────────────────────────────
def _env_flag(name: str, default: bool) -> bool:
    """A switch read from the environment. On by default: anything but 0, false, no or off is
    on (the reading the application always had). Off by default: only 1, true, yes or on."""
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw not in _FALSY if default else raw in _TRUTHY


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    """`api.core._env_int`, here because this module may not import the application."""
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_budget() -> float:
    import llm_usage                                       # lazy: llm_usage imports this module
    return llm_usage._env_daily_cost_budget_usd()


def _env_reasoning_effort() -> str:
    import llm_usage                                       # lazy: llm_usage imports this module
    return llm_usage._env_reasoning_effort() or "default"


#: The providers that can answer the chat roles (llm_usage.PROVIDERS is this tuple).
PROVIDER_CHOICES = ("openai", "anthropic")
_warned_env: set[str] = set()


def _env_choice(name: str, choices: tuple[str, ...], default: str) -> str:
    """A choice read from the environment; a value outside `choices` means `default`, with one
    warning per process."""
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    if raw in choices:
        return raw
    if name not in _warned_env:
        _warned_env.add(name)
        logger.warning(f"{name}={raw!r} is not one of {', '.join(choices)}; using {default!r}")
    return default


def _provider_ready(value: Any) -> str | None:
    """Why the chat roles cannot be switched to `value` now, or None. Anthropic needs its key
    (checked by presence, never read) and its SDK on the server: a switch without either would
    refuse every chat call. Checked when the panel sets the value, not when a stored one is
    read: a key removed later fails loudly, as a key error, never as a silent switch back."""
    if value != "anthropic":
        return None
    if not (os.getenv("ANTHROPIC_API_KEY") or "").strip():
        return "ANTHROPIC_API_KEY is not set on the server"
    import importlib.util
    if importlib.util.find_spec("anthropic") is None:
        return "the anthropic package is not installed on the server"
    return None


#: Which chat roles the open model served at the university answers (LLM_LOCAL_ROLES): none,
#: the passes over the articles, those and the assistant, or every chat role. Here, since
#: llm_usage, which reads it, imports this module.
LOCAL_ROLE_CHOICES = ("off", "bulk", "bulk_chat", "all")
_LOCAL_ROLES_OF = {"bulk": ("bulk",), "bulk_chat": ("bulk", "chat"), "all": ("bulk", "write", "chat")}


def _local_ready(value: Any) -> str | None:
    """Why the roles `value` names cannot go to the local server now, or None: the server's
    address (LOCAL_LLM_BASE_URL) and a model for each of them (LOCAL_LLM_MODEL, or
    LOCAL_LLM_MODEL_<ROLE>) must be set on the server. Checked by presence; the key is never read."""
    roles = _LOCAL_ROLES_OF.get(str(value), ())
    if not roles:
        return None
    if not (os.getenv("LOCAL_LLM_BASE_URL") or "").strip():
        return "LOCAL_LLM_BASE_URL is not set on the server"
    missing = [r for r in roles if not ((os.getenv(f"LOCAL_LLM_MODEL_{r.upper()}") or "").strip()
                                        or (os.getenv("LOCAL_LLM_MODEL") or "").strip())]
    if missing:
        return f"no local model is named for {', '.join(missing)} (LOCAL_LLM_MODEL)"
    return None


# ── The allowlist ────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Setting:
    """One setting the admin panel may change. `kind` is usd (dollars, two decimals), int,
    bool or choice. `env` reads the server's value (its environment, else the code default),
    exactly as the code read it before this layer. `applies` says when a change takes effect.
    `requires`, when set, is asked about a valid value the panel sets: the reason the server
    cannot take it now (refused, 422), or None."""
    name: str
    kind: str
    default: Any
    env: Callable[[], Any]
    effect: str
    applies: str
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] = field(default_factory=tuple)
    unit: str = ""
    requires: Callable[[Any], str | None] | None = None

    def validate(self, raw: Any) -> Any:
        """The value, typed, or ValueError saying why not. Strict: a boolean is not a number,
        a number is not a switch, a string is not a number, and nothing infinite or NaN."""
        if self.kind == "bool":
            if not isinstance(raw, bool):
                raise ValueError("expected true or false")
            return raw
        if self.kind == "choice":
            if not isinstance(raw, str) or raw.strip().lower() not in self.choices:
                raise ValueError(f"expected one of {', '.join(self.choices)}")
            return raw.strip().lower()
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError("expected a number")
        try:
            number = float(raw)
        except OverflowError:
            # A JSON integer too large for a float (a 1 followed by 400 zeros): beyond every
            # bound of the allowlist, refused like any value out of bounds, never a 500.
            raise ValueError(self._bounds_text()) from None
        if not math.isfinite(number):
            raise ValueError("expected a finite number")
        # The bounds on the number as sent, BEFORE any rounding: rounded first, -0.004 became
        # -0.0, inside 0 to 500, and was stored, read as "no ceiling"; 500.004 became 500.
        if (self.minimum is not None and number < self.minimum) or \
                (self.maximum is not None and number > self.maximum):
            raise ValueError(self._bounds_text())
        if self.kind == "int":
            if not number.is_integer():
                raise ValueError("expected a whole number")
            return int(number)
        # usd: stored to the cent. A positive amount below half a cent would round to 0, which
        # means NO ceiling: the opposite of what a tiny ceiling asks for, so it is refused.
        cents = round(number, 2)
        if number > 0 and cents == 0:
            raise ValueError("expected 0 (no ceiling) or at least 0.01")
        return cents + 0.0                                  # -0.0 is stored as 0.0

    def _bounds_text(self) -> str:
        if self.minimum is None and self.maximum is None:
            return "expected a finite number"
        return f"expected a value from {_fmt(self.minimum)} to {_fmt(self.maximum)}"

    def env_value(self) -> Any:
        """The value without an override: the environment's, else the default. Never raises."""
        try:
            return self.env()
        except Exception as e:                              # noqa: BLE001 - a reader never breaks a call
            logger.warning(f"{self.name}: the server value could not be read ({type(e).__name__}); "
                           "using the code default")
            return self.default

    def env_source(self) -> str:
        return "env" if (os.getenv(self.name) or "").strip() else "default"


def _fmt(v: float | None) -> str:
    if v is None:
        return "any"
    return str(int(v)) if float(v).is_integer() else str(v)


#: Efforts llm_usage accepts (`llm_usage._REASONING_EFFORTS`), and `default`, which sends none
#: and lets the API choose. Pinned against llm_usage by the tests.
REASONING_CHOICES = ("none", "low", "medium", "high", "xhigh", "max", "default")
#: The efforts of their own that the writing and the extraction may send
#: (`llm_usage.writing_effort`, `llm_usage.extraction_effort`): `same` follows
#: LLM_REASONING_EFFORT, anything else is the effort their calls send. No `default` here: "send
#: none" is what the general setting is for.
OWN_EFFORT_CHOICES = ("same", "none", "low", "medium", "high", "xhigh", "max")

SETTINGS: dict[str, Setting] = {s.name: s for s in (
    Setting("LLM_DAILY_COST_BUDGET_USD", "usd", 10.0, _env_budget,
            "Every chat call (the chat models, OpenAI or Claude: per-article, writing, "
            "assistant) is refused once the Geneva day's chat spend reaches this many dollars; "
            "the embeddings are neither counted nor refused. 0 means no ceiling.",
            "immediate", minimum=0, maximum=500, unit="USD"),
    Setting("OPENAI_PAUSED", "bool", False, lambda: _env_flag("OPENAI_PAUSED", False),
            "Emergency brake: while on, every paid LLM call (OpenAI or Claude, chat and embeddings) "
            "is refused and every pass stops at its next call.",
            "immediate"),
    Setting("LLM_PROVIDER", "choice", "openai",
            lambda: _env_choice("LLM_PROVIDER", PROVIDER_CHOICES, "openai"),
            "Which provider answers the chat calls (bulk, write, chat); embeddings stay on OpenAI.",
            "next_call", choices=PROVIDER_CHOICES, requires=_provider_ready),
    Setting("LLM_LOCAL_ROLES", "choice", "off",
            lambda: _env_choice("LLM_LOCAL_ROLES", LOCAL_ROLE_CHOICES, "off"),
            "Which chat roles the open model served at the university (LOCAL_LLM_BASE_URL) answers, "
            "at no cost per token: bulk is the passes over the articles, chat the assistant, all adds "
            "the syntheses people read. When the server does not answer, the call goes to the "
            "provider above, unless LOCAL_LLM_FALLBACK is off.",
            "next_call", choices=LOCAL_ROLE_CHOICES, requires=_local_ready),
    Setting("PICO_AUTOEXTRACT_ENABLED", "bool", True, lambda: _env_flag("PICO_AUTOEXTRACT_ENABLED", True),
            "The background worker's automatic PICO extraction of the relevant articles; "
            "checked at each cycle (every 30 seconds).",
            "next_cycle"),
    Setting("PICO_FULLTEXT_REREADS_PER_HOUR", "int", 120,
            lambda: _env_int("PICO_FULLTEXT_REREADS_PER_HOUR", 120, 0),
            "Reading cards the background worker writes again per hour, spread evenly, from a "
            "full text that arrived after the card was written from the abstract. The full texts "
            "are still fetched at their own pace, and a new or weak card is never held: only "
            "these re-reads wait. 0 holds them all.",
            "next_cycle", minimum=0, maximum=3000, unit="rereads"),
    Setting("AUTO_PIPELINE_AFTER_SEARCH", "bool", True, lambda: _env_flag("AUTO_PIPELINE_AFTER_SEARCH", True),
            "A finished search launches the full pipeline (every paid step) by itself.",
            "next_search"),
    Setting("EXTRACTION_WORKERS", "int", 4, lambda: _env_int("EXTRACTION_WORKERS", 4, 1),
            "Articles a structured extraction run reads in parallel.",
            "next_run", minimum=1, maximum=16, unit="workers"),
    Setting("EXTRACTION_MAX_CHARS", "int", 300000, lambda: _env_int("EXTRACTION_MAX_CHARS", 300000, 4000),
            "Characters of a paper's text sent to the structured extraction, per article.",
            "next_call", minimum=4000, maximum=1000000, unit="characters"),
    Setting("LLM_REASONING_EFFORT", "choice", "none", _env_reasoning_effort,
            "How hard every chat call asks the model to think. Above none, the temperatures are "
            "dropped and the reasoning tokens are billed as output.",
            "next_call", choices=REASONING_CHOICES),
    Setting("LLM_REASONING_EFFORT_WRITING", "choice", "same",
            lambda: _env_choice("LLM_REASONING_EFFORT_WRITING", OWN_EFFORT_CHOICES, "same"),
            "How hard the writing of a scenario's syntheses (the evidence brief, the recommended "
            "actions, the variables and model spec) asks the model to think; same follows the "
            "reasoning effort. A handful of calls per scenario, against thousands for the passes "
            "over its articles.",
            "next_call", choices=OWN_EFFORT_CHOICES),
    Setting("LLM_REASONING_EFFORT_EXTRACTION", "choice", "same",
            lambda: _env_choice("LLM_REASONING_EFFORT_EXTRACTION", OWN_EFFORT_CHOICES, "same"),
            "How hard the structured extraction and a review's own template ask the model to think "
            "for each paper; same follows the reasoning effort. Measured on 3 December 2026 on 30 "
            "papers: at none the table of observations lost a third of its rows found in the text.",
            "next_call", choices=OWN_EFFORT_CHOICES),
    Setting("LLM_FLEX_BACKGROUND", "bool", True, lambda: _env_flag("LLM_FLEX_BACKGROUND", True),
            "The passes over a scenario's articles (structured extraction, templates, PICO, "
            "metadata, concepts, parameters, findings) ask OpenAI's Flex tier: the same model and "
            "the same answer at half price, slower, and refused when OpenAI is busy, when the call "
            "goes again at the standard tier. Claude has no such tier.",
            "next_call"),
    Setting("RELAUNCH_NEW_SCENARIO_HOURS", "int", 48, lambda: _env_int("RELAUNCH_NEW_SCENARIO_HOURS", 48, 0),
            "Age under which a scenario is new: only a new scenario's interrupted or ceiling-paused "
            "pipeline is relaunched, at a restart or the next day. A ceiling-paused pipeline's age "
            "is read when the ceiling stops it, so a change never relaunches one already waiting.",
            "next_restart", minimum=0, maximum=720, unit="hours"),
)}


# ── The override cache ───────────────────────────────────────────────────────
_cache_lock = threading.Lock()
_load_lock = threading.Lock()
#: `values` the overrides served until `loaded_at` (monotonic) is CACHE_TTL_S old; `known` the
#: last overrides this process knows for sure (a successful read, then its own writes), or None
#: while it knows none; `gen` counts the invalidations, so that a read begun before a write does
#: not pass for fresh after it.
_cache: dict[str, Any] = {"values": {}, "loaded_at": None, "known": None, "gen": 0}
#: True while the table cannot be read: the outage is logged once, not at every refresh.
_failing = [False]


def reset_cache() -> None:
    """Make the next read go to the table: after every write. What this process last knew of
    the overrides (`known`) is kept, for a read that fails meanwhile."""
    with _cache_lock:
        _cache.update(values={}, loaded_at=None, gen=_cache["gen"] + 1)


def _forget_everything() -> None:
    """A new engine (`configure`): nothing read before it counts any more."""
    with _cache_lock:
        _cache.update(values={}, loaded_at=None, known=None, gen=_cache["gen"] + 1)


def _remember(written: dict[str, Any] | None = None, removed: str | None = None) -> None:
    """A write of this process went through: what it knows of the overrides follows it, so a
    read that fails right after it (a pool timed out, Postgres restarting) does not bring back
    the values from before it, a brake released or a ceiling at the file's value."""
    from datetime import datetime, timezone
    stamp = datetime.now(timezone.utc).isoformat()
    with _cache_lock:
        known = dict(_cache["known"] or {})
        for name, new in (written or {}).items():
            known[name] = {"value": new, "updated_at": stamp}
        if removed is not None:
            known.pop(removed, None)
        _cache["known"] = known


def _load() -> dict[str, dict[str, Any]] | None:
    """{name: {"value", "updated_at"}} from the table, or None when it cannot be read. A row
    whose value no longer validates (edited by hand) is skipped with a warning."""
    if _engine is None:
        return {}
    try:
        from sqlalchemy import text
        with _engine.connect() as c:
            rows = c.execute(text("SELECT name, value_json, updated_at FROM runtime_setting")).all()
    except Exception as e:                                  # noqa: BLE001 - never raises
        if not _failing[0]:
            _failing[0] = True
            logger.warning(f"runtime settings unreadable ({type(e).__name__}): the overrides last read "
                           "apply (the server's file values where none was ever read) until the table "
                           "can be read again")
        return None
    if _failing[0]:
        _failing[0] = False
        logger.warning("runtime settings readable again: the overrides of the admin panel apply")
    out: dict[str, dict[str, Any]] = {}
    for name, raw, updated_at in rows:
        setting = SETTINGS.get(name)
        if setting is None:
            continue
        try:
            out[name] = {"value": setting.validate(raw),
                         "updated_at": updated_at.isoformat() if updated_at else None}
        except ValueError as e:
            logger.warning(f"runtime setting {name}: the stored value is not valid ({e}); ignored")
    return out


def _fresh() -> dict[str, dict[str, Any]] | None:
    """The cached overrides while they are fresh, else None. Under `_cache_lock`."""
    loaded_at = _cache["loaded_at"]
    if loaded_at is not None and time.monotonic() - loaded_at < CACHE_TTL_S:
        return _cache["values"]
    return None


def overrides() -> dict[str, dict[str, Any]]:
    """The overrides in force, cached `CACHE_TTL_S` seconds. Never raises.

    A table that cannot be read keeps what this process last knew of the overrides (`known`: a
    successful read, then its own writes), as `llm_usage.spend_today_usd` keeps the last known
    spend: one failed refresh must not release the brake or put a lowered ceiling back to the
    file's value. Only a process that has never read the table falls back to the environment.
    The table is tried again after the TTL.

    One thread reads the table at a time. While a value is cached, the others keep it meanwhile;
    when none is (at start, after a write), they wait for that read and take its result,
    instead of each reading the table again in turn behind the lock."""
    with _cache_lock:
        fresh = _fresh()
        if fresh is not None:
            return fresh
        loaded_at, stale = _cache["loaded_at"], _cache["values"]
    if not _load_lock.acquire(blocking=loaded_at is None):
        return stale
    try:
        with _cache_lock:
            fresh = _fresh()                                 # filled while this thread waited
            if fresh is not None:
                return fresh
            gen = _cache["gen"]
        loaded = _load()
        with _cache_lock:
            current = _cache["gen"] == gen
            if loaded is None:
                values = _cache["known"] if _cache["known"] is not None else {}
            else:
                values = loaded
                if current:
                    _cache["known"] = loaded
            # A write since this read began (`gen` moved on): what it read may predate the
            # write, so it is served to this caller only, never cached as fresh nor known.
            _cache.update(values=values, loaded_at=time.monotonic() if current else None)
        return values
    finally:
        _load_lock.release()


_UNSET = object()


def value(name: str, fallback: Any = _UNSET) -> Any:
    """THE reader of an allowlisted setting: the dashboard override, else `fallback` when the
    caller gives one (the module constant that already holds the environment value), else the
    environment, else the code default. Never raises for a known name."""
    setting = SETTINGS[name]
    try:
        found = overrides().get(name)
    except Exception:                                       # noqa: BLE001 - never raises
        found = None
    if found is not None:
        return found["value"]
    return fallback if fallback is not _UNSET else setting.env_value()


def source(name: str) -> str:
    """Where the value in force comes from: override, env or default."""
    if overrides().get(name) is not None:
        return "override"
    return SETTINGS[name].env_source()


def describe() -> list[dict[str, Any]]:
    """Every allowlisted setting as the admin panel shows it: the value in force and its source,
    the value it would fall back to, its bounds or choices, and its one-line effect."""
    found = overrides()
    out: list[dict[str, Any]] = []
    for name, s in SETTINGS.items():
        server_value, server_source = s.env_value(), s.env_source()
        over = found.get(name)
        out.append({
            "name": name, "kind": s.kind,
            "value": over["value"] if over else server_value,
            "source": "override" if over else server_source,
            "updated_at": over["updated_at"] if over else None,
            "fallback": {"value": server_value, "source": server_source},
            "default": s.default, "min": s.minimum, "max": s.maximum,
            "choices": list(s.choices), "unit": s.unit,
            "applies": s.applies, "effect": s.effect,
        })
    return out


# ── Writing ──────────────────────────────────────────────────────────────────
class SettingsRejected(ValueError):
    """A change refused before anything was written: `errors` maps each name to why."""

    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


class SettingsUnavailable(RuntimeError):
    """The table cannot be written: nothing changed."""


def validate(changes: Any) -> dict[str, Any]:
    """Every name known and every value valid, or `SettingsRejected` naming each problem."""
    if not isinstance(changes, dict) or not changes:
        raise SettingsRejected({"*": "expected an object {name: value} naming at least one setting"})
    errors: dict[str, str] = {}
    clean: dict[str, Any] = {}
    for name, raw in changes.items():
        setting = SETTINGS.get(name) if isinstance(name, str) else None
        if setting is None:
            errors[str(name)[:80]] = "not a setting the admin panel can change"
            continue
        try:
            clean[name] = setting.validate(raw)
        except ValueError as e:
            errors[name] = str(e)
            continue
        if setting.requires is not None:
            why = setting.requires(clean[name])
            if why:
                errors[name] = why
    if errors:
        raise SettingsRejected(errors)
    return clean


def _stored(conn, names: list[str]) -> dict[str, Any]:
    from sqlalchemy import text
    rows = conn.execute(text("SELECT name, value_json FROM runtime_setting WHERE name = ANY(:names) "
                             "FOR UPDATE"), {"names": names}).all()
    out = {}
    for name, raw in rows:
        try:
            out[name] = SETTINGS[name].validate(raw)
        except (KeyError, ValueError):
            continue
    return out


def apply(changes: Any) -> list[dict[str, Any]]:
    """Set the overrides of `changes` ({name: value}): all of them, or none. Validated first
    (`SettingsRejected`, nothing written), then written in ONE transaction with a log row each
    (`SettingsUnavailable`, nothing written, when the table cannot be written). Returns, per
    setting, the value in force before and after."""
    clean = validate(changes)
    if _engine is None:
        raise SettingsUnavailable("no database configured")
    from sqlalchemy import text
    done: list[dict[str, Any]] = []
    try:
        with _engine.begin() as c:
            before = _stored(c, list(clean))
            for name, new in clean.items():
                old = before[name] if name in before else SETTINGS[name].env_value()
                c.execute(text(
                    "INSERT INTO runtime_setting (name, value_json, updated_at) "
                    "VALUES (:n, CAST(:v AS jsonb), now()) "
                    "ON CONFLICT (name) DO UPDATE SET value_json = EXCLUDED.value_json, updated_at = now()"),
                    {"n": name, "v": json.dumps(new)})
                c.execute(text(
                    "INSERT INTO runtime_setting_change (name, action, old_value_json, new_value_json) "
                    "VALUES (:n, 'set', CAST(:o AS jsonb), CAST(:v AS jsonb))"),
                    {"n": name, "o": json.dumps(old), "v": json.dumps(new)})
                done.append({"name": name, "action": "set", "old": old, "new": new})
    except Exception as e:                                  # noqa: BLE001 - said to the caller
        reset_cache()
        raise SettingsUnavailable(f"{type(e).__name__}") from None
    _remember(written=clean)
    reset_cache()
    return done


def reset(name: str) -> dict[str, Any] | None:
    """Remove the override of `name`: back to the environment value, else the default. A log
    row when there was one; None when there was nothing to remove."""
    setting = SETTINGS.get(name)
    if setting is None:
        raise SettingsRejected({str(name)[:80]: "not a setting the admin panel can change"})
    if _engine is None:
        raise SettingsUnavailable("no database configured")
    from sqlalchemy import text
    done: dict[str, Any] | None = None
    try:
        with _engine.begin() as c:
            before = _stored(c, [name])
            if name in before:
                c.execute(text("DELETE FROM runtime_setting WHERE name = :n"), {"n": name})
                new = setting.env_value()
                c.execute(text(
                    "INSERT INTO runtime_setting_change (name, action, old_value_json, new_value_json) "
                    "VALUES (:n, 'reset', CAST(:o AS jsonb), CAST(:v AS jsonb))"),
                    {"n": name, "o": json.dumps(before[name]), "v": json.dumps(new)})
                done = {"name": name, "action": "reset", "old": before[name], "new": new}
    except Exception as e:                                  # noqa: BLE001 - said to the caller
        reset_cache()
        raise SettingsUnavailable(f"{type(e).__name__}") from None
    _remember(removed=name)
    reset_cache()
    return done


def recent_changes(limit: int = 20) -> list[dict[str, Any]]:
    """The last `limit` changes, newest first. Never raises: [] when the table cannot be read."""
    if _engine is None:
        return []
    try:
        from sqlalchemy import text
        with _engine.connect() as c:
            rows = c.execute(text(
                "SELECT name, action, old_value_json, new_value_json, changed_at FROM runtime_setting_change "
                "ORDER BY changed_at DESC, id DESC LIMIT :lim"), {"lim": max(1, int(limit))}).all()
    except Exception as e:                                  # noqa: BLE001 - never raises
        logger.debug(f"runtime setting changes unreadable: {type(e).__name__}")
        return []
    return [{"name": r[0], "action": r[1], "old": r[2], "new": r[3],
             "changed_at": r[4].isoformat() if r[4] else None} for r in rows]
