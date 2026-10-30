"""The owner switches the chat calls between OpenAI and Claude from the admin panel.

Asked for on 29 October 2026: "Would it be possible that I can decide to switch between Claude
and OpenAI on the dashboard/monitor". LLM_PROVIDER is a setting of the panel's allowlist: set
there, it applies to the next call without a restart; refused in place, with the reason, while
the server has no Anthropic key (or no SDK); shown with each role's model under each provider,
embeddings staying on OpenAI. The monitor shows today's spend of each provider, and a switch
lifts the pause a refusal of a provider set, never the ceiling's or the brake's.
"""
from __future__ import annotations

import importlib.util
import re
import secrets
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

import llm_usage  # noqa: E402
import main  # noqa: E402
import runtime_settings as RS  # noqa: E402
from api import admin as AD  # noqa: E402
from api import core as C  # noqa: E402
from api import schema_boot as SB  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
KEY = secrets.token_hex(32)
FAKE_ANTHROPIC_KEY = "sk-ant-test-" + "0" * 24


@pytest.fixture()
def admin(monkeypatch, db_conn):
    """The admin key set, no override, no environment value for any setting of the allowlist,
    no Anthropic key, the default Claude models."""
    monkeypatch.setattr(C, "ADMIN_API_KEY", KEY)
    monkeypatch.setenv("ADMIN_API_KEY", KEY)
    for name in tuple(RS.SETTINGS) + ("ANTHROPIC_API_KEY", "LLM_CLAUDE_MODEL_BULK", "LLM_CLAUDE_MODEL_WRITE",
                                      "LLM_CLAUDE_MODEL_CHAT", "LLM_MODEL_BULK", "LLM_MODEL_WRITE",
                                      "LLM_MODEL_CHAT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "0")
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda sid, lang: "started")
    RS.configure(main.engine)
    llm_usage.configure(main.engine)
    with db_conn.cursor() as cur:
        for sql in RS.DDL + llm_usage.DDL:
            cur.execute(sql)
        cur.execute("DELETE FROM runtime_setting")
        cur.execute("DELETE FROM runtime_setting_change")

    def _reset():
        C.admin_failures.clear()
        RS.reset_cache()
        AD.bust_monitor_cache()
    _reset()
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM runtime_setting")
        cur.execute("DELETE FROM runtime_setting_change")
        cur.execute("DELETE FROM llm_usage WHERE purpose LIKE 'switch-test%'")
    _reset()


def _client() -> TestClient:
    return TestClient(main.app)


def _put(changes):
    return _client().put("/admin/limits", json=changes, headers={"X-Admin-Key": KEY})


def _sdk_present(monkeypatch):
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: object() if name == "anthropic" else real(name, *a))


def _stored(conn) -> list:
    with conn.cursor() as cur:
        cur.execute("SELECT name FROM runtime_setting")
        return cur.fetchall()


def test_the_switch_is_refused_in_place_without_the_key(admin):
    r = _put({"LLM_PROVIDER": "anthropic"})
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"LLM_PROVIDER": "ANTHROPIC_API_KEY is not set on the server"}
    assert _stored(admin) == [], "nothing written"
    assert llm_usage.llm_provider() == "openai"


def test_the_switch_is_refused_without_the_package(admin, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_ANTHROPIC_KEY)
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "anthropic" else real(name, *a))
    r = _put({"LLM_PROVIDER": "anthropic"})
    assert r.status_code == 422
    assert r.json()["detail"]["errors"]["LLM_PROVIDER"] == "the anthropic package is not installed on the server"
    assert FAKE_ANTHROPIC_KEY not in r.text


def test_the_switch_applies_to_the_next_call_without_a_restart(admin, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_ANTHROPIC_KEY)
    _sdk_present(monkeypatch)
    assert llm_usage.model_for("write") == "gpt-5.6-luna"
    r = _put({"LLM_PROVIDER": "anthropic"})
    assert r.status_code == 200, r.text
    assert r.json()["effects"]["provider"]["provider"] == "anthropic"
    assert llm_usage.models_in_use() == {"bulk": "claude-haiku-5-5", "write": "claude-opus-5-5",
                                         "chat": "claude-sonnet-5-5", "embedding": "text-embedding-3-small"}
    assert FAKE_ANTHROPIC_KEY not in r.text
    # Back to OpenAI, from the panel too: no key needed for that.
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert _put({"LLM_PROVIDER": "openai"}).status_code == 200
    assert llm_usage.model_for("chat") == "gpt-5.6-luna"


def test_the_panel_shows_each_roles_model_under_each_provider(admin, monkeypatch):
    got = _client().get("/admin/limits", headers={"X-Admin-Key": KEY}).json()
    row = next(s for s in got["settings"] if s["name"] == "LLM_PROVIDER")
    assert (row["kind"], row["value"], row["choices"], row["applies"]) == (
        "choice", "openai", ["openai", "anthropic"], "next_call")
    provider = got["context"]["provider"]
    assert provider["current"] == "openai" and provider["anthropic_key"] is False
    assert provider["models"]["write"] == {"openai": "gpt-5.6-luna", "anthropic": "claude-opus-5-5"}
    assert provider["models"]["embedding"] == {"openai": "text-embedding-3-small", "anthropic": None}
    # What each costs, so the confirmation of a switch can say it before it is made.
    assert provider["prices"]["write"]["anthropic"] == {"input": 4.0, "output": 20.0}
    assert provider["prices"]["chat"]["anthropic"] == {"input": 2.0, "output": 10.0}
    assert provider["prices"]["embedding"]["anthropic"] is None
    assert provider["prices"]["bulk"]["anthropic"]["long_above_tokens"] == 100_000, "Haiku's long-prompt card"
    # Each Claude model's effort and thinking: the panel's reasoning effort is OpenAI's setting.
    assert provider["claude_settings"] == {
        "bulk": {"effort": "medium", "thinking": "off", "fallback": False},
        "write": {"effort": "medium", "thinking": "adaptive", "fallback": True},
        "chat": {"effort": "low", "thinking": "adaptive", "fallback": True}}
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_ANTHROPIC_KEY)
    again = _client().get("/admin/limits", headers={"X-Admin-Key": KEY})
    assert again.json()["context"]["provider"]["anthropic_key"] is True, "by presence"
    assert FAKE_ANTHROPIC_KEY not in again.text, "never the value"


def test_the_monitor_shows_todays_spend_of_each_provider(admin):
    with admin.cursor() as cur:
        cur.execute("INSERT INTO llm_usage (purpose, model, prompt_tokens, completion_tokens, total_tokens, "
                    "cache_read_tokens, cache_write_tokens) VALUES "
                    "('switch-test:chat', 'claude-opus-5-5', 1000000, 100000, 1100000, 500000, 0), "
                    "('switch-test:chat', 'gpt-5.6-luna', 1000000, 0, 1000000, 0, 0)")
    spend = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["spend"]
    assert spend["provider"] == "openai"
    by = {p["provider"]: p for p in spend["by_provider"]}
    # 500K uncached at $4, 500K read at $0.20, 100K out at $20: $2 + $0.10 + $2.
    assert by["anthropic"]["cost_today_usd"] == pytest.approx(4.10, abs=0.01)
    assert by["openai"]["cost_today_usd"] >= 0.20 - 1e-9
    rows = {(r["purpose"], r["model"]): r for r in spend["by_purpose"]}
    assert rows[("switch-test:chat", "claude-opus-5-5")]["provider"] == "anthropic"


def test_a_switch_lifts_a_providers_pause_but_not_the_ceilings(admin, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_ANTHROPIC_KEY)
    _sdk_present(monkeypatch)
    C._trip_openai_cooldown(300, reason=f"{llm_usage.CREDIT_EXHAUSTED_MARKER} (Anthropic 402 billing_error)")
    r = _put({"LLM_PROVIDER": "anthropic"})
    assert r.json()["effects"]["provider"]["pause_lifted"] is True
    assert C._openai_common_pause() is None
    C._trip_openai_cooldown(300, reason=f"calls refused: {llm_usage.COST_CEILING_MARKER} ($10.01 of $10.00 today)")
    r = _put({"LLM_PROVIDER": "openai"})
    assert r.json()["effects"]["provider"]["pause_lifted"] is False
    assert C._openai_common_pause() is not None, "the ceiling counts both providers"


def test_health_says_the_provider_only_with_the_key():
    from api import system
    import inspect
    src = inspect.getsource(system.health)
    assert src.index('out["llm_provider"]') > src.index("if not full:"), "behind the key, like the models"
    client = _client()
    anonymous = client.get("/health")
    if anonymous.status_code != 200 or anonymous.json().get("database") != "ok":
        pytest.skip("the database is not reachable")
    assert "llm_provider" not in anonymous.json()
    full = client.get("/health", headers={"X-API-Key": "test-write-key"}).json()
    assert full["llm_provider"] in llm_usage.PROVIDERS


def test_the_providers_are_one_tuple_and_a_bad_environment_value_means_openai(monkeypatch):
    assert llm_usage.PROVIDERS == RS.PROVIDER_CHOICES == ("openai", "anthropic")
    assert RS.SETTINGS["LLM_PROVIDER"].choices == RS.PROVIDER_CHOICES
    monkeypatch.setenv("LLM_PROVIDER", "Claude")
    assert RS.SETTINGS["LLM_PROVIDER"].env_value() == "openai"
    monkeypatch.setenv("LLM_PROVIDER", " ANTHROPIC ")
    assert RS.SETTINGS["LLM_PROVIDER"].env_value() == "anthropic"
    # A stored value is never re-checked against the key: a key removed later fails loudly, as
    # a key error at the next call, never as a silent switch back.
    assert RS.SETTINGS["LLM_PROVIDER"].validate("anthropic") == "anthropic"


def test_no_module_of_the_api_imports_the_anthropic_sdk():
    for path in sorted((ROOT / "api").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import anthropic|from anthropic)", text, re.M), path.name
    assert not re.search(r"^(import anthropic|from anthropic)", (ROOT / "llm_usage.py").read_text(encoding="utf-8"), re.M)


def test_a_switch_relaunches_the_waiting_pipelines_when_calls_are_allowed(admin, monkeypatch):
    """The owner's wish of 30 October 2026: once the chat calls are switched, the work that
    waits starts again, by the rule of a ceiling raise (a scenario new at its refusal, once).
    Not under a ceiling still reached, nor a change that leaves the provider as it was."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_ANTHROPIC_KEY)
    _sdk_present(monkeypatch)
    asked: list[str] = []
    monkeypatch.setattr(AD, "_relaunch_today", lambda why: asked.append(why) or ["usr-waiting"])
    monkeypatch.setattr(AD, "_calls_allowed_now", lambda: True)
    r = _put({"LLM_PROVIDER": "anthropic"})
    assert r.status_code == 200, r.text
    assert r.json()["effects"]["provider"]["relaunched"] == ["usr-waiting"]
    assert asked == ["provider switched"]
    # The same provider again: nothing switched, nothing relaunched.
    r = _put({"LLM_PROVIDER": "anthropic"})
    assert r.json()["effects"].get("provider", {}).get("relaunched", []) == [] and len(asked) == 1
    # The ceiling reached (or the brake on): calls are refused, a relaunch would be too.
    monkeypatch.setattr(AD, "_calls_allowed_now", lambda: False)
    r = _put({"LLM_PROVIDER": "openai"})
    assert r.json()["effects"]["provider"]["relaunched"] == [] and len(asked) == 1
