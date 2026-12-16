"""The owner changes a fixed list of limits from the admin panel, at run time.

Asked for on 29 October 2026: "it would be good if I could even change some limits (daily
limit, etc.) directly in the dashboard". What these tests pin: the allowlist and nothing else
(an unknown name, an article cap, answers 422); every setting read through the one layer, an
override beating the server's environment beating the code default, a reset going back to the
environment; strict validation, all or none; the admin key only (the write key is refused);
a ceiling raised above today's spend lifting its refusal at once and relaunching only the new
scenarios' pipelines it stopped; the emergency brake refusing chat and embeddings until it is
released; a database failure falling back to the environment without raising; the change log;
and the monitor following a new ceiling at once.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

import llm_usage
import main
import runtime_settings as RS
from api import admin as AD
from api import core as C
from api import extraction as EX
from api import pipeline as P
from api import scenarios as SC
from api import schema_boot as SB
from conftest import app_client as _client

ROOT = Path(__file__).resolve().parents[1]
KEY = secrets.token_hex(32)
NEW, OLD = "usr-limits-new", "usr-limits-old"
ENV_NAMES = tuple(RS.SETTINGS)


@pytest.fixture()
def admin(monkeypatch, db_conn):
    """The admin key set, no override and no change logged, no environment value for any of the
    eight settings, no OpenAI pause, nothing spent in process."""
    monkeypatch.setattr(C, "ADMIN_API_KEY", KEY)
    monkeypatch.setenv("ADMIN_API_KEY", KEY)
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "0")         # the suite's default: no ceiling
    # A ceiling raised relaunches the pipelines it stopped: never a real pipeline thread here.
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
        with llm_usage._cost_lock:
            llm_usage._cost_cache.update(day=None, usd=0.0, checked_at=0.0, unrecorded=0.0)
            llm_usage._ceiling_refusals.update(day=None)
    _reset()
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM runtime_setting")
        cur.execute("DELETE FROM runtime_setting_change")
    _reset()


def _put(changes, key=KEY, header="X-Admin-Key"):
    return _client().put("/admin/limits", json=changes, headers={header: key})


def _delete(name, key=KEY, header="X-Admin-Key"):
    return _client().delete(f"/admin/limits/{name}", headers={header: key})


def _rows(conn, sql, *args):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


# ── The allowlist ────────────────────────────────────────────────────────────

def test_the_allowlist_is_fixed_and_holds_no_article_cap():
    assert set(RS.SETTINGS) == {
        "LLM_DAILY_COST_BUDGET_USD", "OPENAI_PAUSED", "PICO_AUTOEXTRACT_ENABLED", "AUTO_PIPELINE_AFTER_SEARCH",
        "EXTRACTION_WORKERS", "EXTRACTION_MAX_CHARS", "LLM_REASONING_EFFORT", "RELAUNCH_NEW_SCENARIO_HOURS",
        "LLM_PROVIDER", "LLM_REASONING_EFFORT_WRITING", "LLM_REASONING_EFFORT_EXTRACTION", "LLM_FLEX_BACKGROUND",
        "PICO_FULLTEXT_REREADS_PER_HOUR", "LLM_LOCAL_ROLES"}
    for cap in ("EPI_PARAM_MAX_ARTICLES", "CONCEPT_MAX_ARTICLES", "CONCEPT_GRAPH_MAX_ARTICLES",
                "EXTRACTION_MAX_ARTICLES", "FINDINGS_MAX_ARTICLES"):
        assert cap not in RS.SETTINGS, cap
    # The efforts are llm_usage's, plus `default` (send none).
    assert RS.REASONING_CHOICES == llm_usage._REASONING_EFFORTS + ("default",)
    # The writing's and the extraction's: `same` (the general one), then llm_usage's.
    assert RS.OWN_EFFORT_CHOICES == ("same",) + llm_usage._REASONING_EFFORTS
    bounds = {n: (s.minimum, s.maximum) for n, s in RS.SETTINGS.items() if s.kind in ("usd", "int")}
    assert bounds == {"LLM_DAILY_COST_BUDGET_USD": (0, 500), "EXTRACTION_WORKERS": (1, 16),
                      "EXTRACTION_MAX_CHARS": (4000, 1000000), "RELAUNCH_NEW_SCENARIO_HOURS": (0, 720),
                      "PICO_FULLTEXT_REREADS_PER_HOUR": (0, 3000)}


def test_the_layer_imports_nothing_of_the_application():
    """llm_usage is a top-level module that imports the layer: the layer must not import back."""
    src = (ROOT / "runtime_settings.py").read_text(encoding="utf-8")
    top = [line for line in src.splitlines() if line.startswith(("import ", "from "))]
    assert not [line for line in top if "api" in line or "main" in line or "llm_usage" in line], top
    out = subprocess.run([sys.executable, "-c", "import runtime_settings, llm_usage; "
                          "print(llm_usage.reasoning_effort(), llm_usage.daily_cost_budget_usd())"],
                         cwd=ROOT, capture_output=True, text=True, timeout=60,
                         env={"PATH": "/usr/bin:/bin", "LLM_DAILY_COST_BUDGET_USD": "7"})
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["none", "7.0"]


#: A process that pays for OpenAI calls and only meters them, as embed_corpus.py (a daily cron
#: task) and scripts/extract_pico_batch.py do: `llm_usage.configure(engine)` and nothing else.
_METERED_ONLY = '''
import os
from sqlalchemy import create_engine
import llm_usage
llm_usage.configure(create_engine(os.environ["LITEREV_TEST_DB"]))
try:
    llm_usage.check_allowed("embed_corpus")
    print("allowed")
except llm_usage.LLMCallBlocked as e:
    print(type(e).__name__)
'''


def test_a_process_that_only_meters_its_calls_obeys_the_brake(admin):
    """The brake promises that EVERY paid call is refused: a process outside the API that only
    calls llm_usage.configure(engine) read no override at all, and kept paying under the file's
    values while the brake was on."""
    def run() -> str:
        out = subprocess.run([sys.executable, "-c", _METERED_ONLY], cwd=ROOT, capture_output=True, text=True,
                             timeout=120, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                               "LITEREV_TEST_DB": main.engine.url.render_as_string(hide_password=False),
                                               "LLM_DAILY_COST_BUDGET_USD": "0"})
        assert out.returncode == 0, out.stderr[-2000:]
        return out.stdout.strip()
    assert run() == "allowed"
    RS.apply({"OPENAI_PAUSED": True})
    assert run() == "LLMAdminPaused", "the brake reaches a process that only meters its calls"
    RS.reset("OPENAI_PAUSED")
    assert run() == "allowed"
    # And llm_usage gives its engine to the layer, in the API as anywhere else.
    assert RS._engine is llm_usage._engine


# ── Override, then environment, then default ─────────────────────────────────

READERS = {
    "LLM_DAILY_COST_BUDGET_USD": lambda: llm_usage.daily_cost_budget_usd(),
    "OPENAI_PAUSED": lambda: llm_usage.openai_paused(),
    "PICO_AUTOEXTRACT_ENABLED": lambda: RS.value("PICO_AUTOEXTRACT_ENABLED"),
    "AUTO_PIPELINE_AFTER_SEARCH": lambda: P._auto_pipeline_after_search(),
    "EXTRACTION_WORKERS": lambda: EX.extraction_workers(),
    "EXTRACTION_MAX_CHARS": lambda: EX.extraction_max_chars(),
    "LLM_REASONING_EFFORT": lambda: RS.value("LLM_REASONING_EFFORT"),
    "RELAUNCH_NEW_SCENARIO_HOURS": lambda: SB.relaunch_new_scenario_hours(),
    "LLM_PROVIDER": lambda: llm_usage.llm_provider(),
    "LLM_REASONING_EFFORT_WRITING": lambda: RS.value("LLM_REASONING_EFFORT_WRITING"),
    "LLM_REASONING_EFFORT_EXTRACTION": lambda: RS.value("LLM_REASONING_EFFORT_EXTRACTION"),
    "LLM_FLEX_BACKGROUND": lambda: llm_usage.flex_background(),
    "PICO_FULLTEXT_REREADS_PER_HOUR": lambda: SB.pico_rereads_per_hour(),
    "LLM_LOCAL_ROLES": lambda: RS.value("LLM_LOCAL_ROLES"),
}
#: (code default, environment value as written in the file, its reading, the override)
CASES = {
    "LLM_DAILY_COST_BUDGET_USD": (10.0, "3.5", 3.5, 42.25),
    "OPENAI_PAUSED": (False, "1", True, False),
    "PICO_AUTOEXTRACT_ENABLED": (True, "0", False, True),
    "AUTO_PIPELINE_AFTER_SEARCH": (True, "off", False, True),
    "EXTRACTION_WORKERS": (4, "6", 6, 12),
    "EXTRACTION_MAX_CHARS": (300000, "150000", 150000, 500000),
    "LLM_REASONING_EFFORT": ("none", "low", "low", "high"),
    "RELAUNCH_NEW_SCENARIO_HOURS": (48, "100", 100, 12),
    "LLM_PROVIDER": ("openai", "anthropic", "anthropic", "openai"),
    "LLM_REASONING_EFFORT_WRITING": ("same", "high", "high", "medium"),
    "LLM_REASONING_EFFORT_EXTRACTION": ("same", "low", "low", "high"),
    "LLM_FLEX_BACKGROUND": (True, "off", False, True),
    "PICO_FULLTEXT_REREADS_PER_HOUR": (120, "30", 30, 600),
    "LLM_LOCAL_ROLES": ("off", "bulk", "bulk", "all"),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_each_setting_reads_override_then_env_then_default(admin, monkeypatch, name):
    default, raw_env, env_value, override = CASES[name]
    read = READERS[name]
    monkeypatch.delenv(name, raising=False)
    if name == "LLM_LOCAL_ROLES":
        # The panel refuses a role for a server the server does not name (`_local_ready`).
        monkeypatch.setenv("LOCAL_LLM_BASE_URL", "http://llm.example.org/v1")
        monkeypatch.setenv("LOCAL_LLM_MODEL", "gpt-oss-120b")
    # The extraction's two limits are module constants read from the environment at start.
    constant = {"EXTRACTION_WORKERS": "_EXTRACTION_WORKERS", "EXTRACTION_MAX_CHARS": "EXTRACTION_MAX_CHARS"}.get(name)
    if constant:
        monkeypatch.setattr(EX, constant, default)
    assert read() == default
    assert RS.source(name) == "default"
    monkeypatch.setenv(name, raw_env)
    if constant:
        monkeypatch.setattr(EX, constant, env_value)
    assert read() == env_value
    assert RS.source(name) == "env"
    r = _put({name: override})
    assert r.status_code == 200, r.text
    assert read() == override, "the override wins over the server's file"
    row = next(s for s in r.json()["settings"] if s["name"] == name)
    assert (row["value"], row["source"]) == (override, "override")
    assert row["fallback"] == {"value": env_value, "source": "env"}
    r = _delete(name)
    assert r.status_code == 200 and r.json()["changed"][0]["action"] == "reset"
    assert read() == env_value, "a reset goes back to the server's value"
    assert RS.source(name) == "env"
    assert _delete(name).json()["changed"] == [], "nothing left to reset"


def test_the_reasoning_effort_override_reaches_the_request(admin):
    assert llm_usage.shape_chat_kwargs({"model": "gpt-5.6-luna", "temperature": 0})["reasoning_effort"] == "none"
    _put({"LLM_REASONING_EFFORT": "medium"})
    shaped = llm_usage.shape_chat_kwargs({"model": "gpt-5.6-luna", "temperature": 0})
    assert shaped["reasoning_effort"] == "medium" and "temperature" not in shaped
    _put({"LLM_REASONING_EFFORT": "default"})
    assert llm_usage.reasoning_effort() == "", "default sends none"


def test_the_extraction_text_limit_applies_to_the_next_article_read(admin, monkeypatch):
    class _Conn:
        def execute(self, *a, **k):
            return types.SimpleNamespace(all=lambda: [("x" * 9000,)])
    monkeypatch.setattr(EX, "EXTRACTION_MAX_CHARS", 300000)
    assert EX._article_text_info(_Conn(), {"id": 1, "title": "T"})["truncated"] is False
    _put({"EXTRACTION_MAX_CHARS": 5000})
    info = EX._article_text_info(_Conn(), {"id": 1, "title": "T"})
    assert info["max_chars"] == 5000 and info["truncated"] is True and info["chars_read"] == 5000


# ── Strict validation, all or none ───────────────────────────────────────────

@pytest.mark.parametrize("changes", [
    {"LLM_DAILY_COST_BUDGET_USD": 501},
    {"LLM_DAILY_COST_BUDGET_USD": -1},
    {"LLM_DAILY_COST_BUDGET_USD": True},                 # a boolean posing as a number
    {"LLM_DAILY_COST_BUDGET_USD": "12"},                 # a string is not a number
    {"LLM_DAILY_COST_BUDGET_USD": None},
    {"EXTRACTION_WORKERS": 4.5},
    {"EXTRACTION_WORKERS": 0},
    {"EXTRACTION_WORKERS": 17},
    {"EXTRACTION_MAX_CHARS": 3999},
    {"RELAUNCH_NEW_SCENARIO_HOURS": 721},
    {"PICO_FULLTEXT_REREADS_PER_HOUR": 3001},
    {"PICO_FULLTEXT_REREADS_PER_HOUR": -1},
    {"EXTRACTION_WORKERS": 10 ** 400},                   # an integer too large for a float
    {"LLM_DAILY_COST_BUDGET_USD": -(10 ** 400)},
    {"OPENAI_PAUSED": 1},                                # a number is not a switch
    {"PICO_AUTOEXTRACT_ENABLED": "on"},
    {"LLM_REASONING_EFFORT": "turbo"},
    {"EPI_PARAM_MAX_ARTICLES": 20},                      # an article cap is not a setting here
    {"OPENAI_API_KEY": "sk-x"},
    {"LLM_DAILY_COST_BUDGET_USD": 20, "EXTRACTION_WORKERS": 99},   # one bad value: none written
    {"LLM_DAILY_COST_BUDGET_USD": 20, "NOT_A_SETTING": 1},
    {},
])
def test_a_bad_change_is_refused_and_nothing_is_written(admin, changes):
    r = _put(changes)
    assert r.status_code == 422, (changes, r.status_code, r.text)
    assert _rows(admin, "SELECT name FROM runtime_setting") == []
    assert _rows(admin, "SELECT name FROM runtime_setting_change") == []
    errors = r.json()["detail"]["errors"]
    assert errors, r.json()
    # The offending name is named; a valid one beside it is not blamed.
    bad = [n for n in changes if n not in RS.SETTINGS or n == "EXTRACTION_WORKERS" or len(changes) == 1]
    assert set(bad) <= set(errors) or errors.keys() == {"*"}, errors


@pytest.mark.parametrize("body", ['{"LLM_DAILY_COST_BUDGET_USD": NaN}', '{"LLM_DAILY_COST_BUDGET_USD": Infinity}',
                                  '[["LLM_DAILY_COST_BUDGET_USD", 12]]', '"12"'])
def test_a_value_that_is_not_a_finite_number_or_not_an_object_is_refused(admin, body):
    r = _client().put("/admin/limits", content=body,
                      headers={"X-Admin-Key": KEY, "Content-Type": "application/json"})
    assert r.status_code == 422, (body, r.status_code, r.text)
    assert _rows(admin, "SELECT name FROM runtime_setting") == []


def test_a_dollar_amount_is_kept_to_the_cent(admin):
    assert _put({"LLM_DAILY_COST_BUDGET_USD": 12.3456}).status_code == 200
    assert llm_usage.daily_cost_budget_usd() == 12.35
    assert _put({"EXTRACTION_WORKERS": 8.0}).status_code == 200, "a whole number written as 8.0"
    assert EX.extraction_workers() == 8


@pytest.mark.parametrize("value", [-0.004, 500.004, 0.004, 1e-320, -1e-320])
def test_a_dollar_amount_is_bounded_before_it_is_rounded(admin, value):
    """Rounded first, -0.004 became -0.0, inside 0 to 500, and was stored: read as "no
    ceiling". 500.004 became 500, and 0.004 or 1e-320, a tiny ceiling, became 0, no ceiling at
    all. The bounds hold on the number sent; a positive amount that rounds to 0 is refused."""
    r = _put({"LLM_DAILY_COST_BUDGET_USD": value})
    assert r.status_code == 422, (value, r.status_code, r.text)
    assert "LLM_DAILY_COST_BUDGET_USD" in r.json()["detail"]["errors"]
    assert _rows(admin, "SELECT name FROM runtime_setting") == []
    assert _rows(admin, "SELECT name FROM runtime_setting_change") == []
    with pytest.raises(ValueError):
        RS.SETTINGS["LLM_DAILY_COST_BUDGET_USD"].validate(value)


def test_minus_zero_is_stored_as_zero_and_the_bounds_themselves_pass(admin):
    import math
    budget = RS.SETTINGS["LLM_DAILY_COST_BUDGET_USD"]
    assert budget.validate(500) == 500.0 and budget.validate(0) == 0.0 and budget.validate(0.006) == 0.01
    assert math.copysign(1.0, budget.validate(-0.0)) == 1.0
    assert _put({"LLM_DAILY_COST_BUDGET_USD": -0.0}).status_code == 200
    assert _rows(admin, "SELECT value_json::text FROM runtime_setting") == [("0.0",)]


def test_the_write_key_cannot_change_a_limit(admin):
    for header, key in (("X-API-Key", C.WRITE_API_KEY), ("X-Admin-Key", C.WRITE_API_KEY), ("X-Admin-Key", "nope")):
        assert _put({"LLM_DAILY_COST_BUDGET_USD": 50}, key=key, header=header).status_code == 401
        assert _delete("LLM_DAILY_COST_BUDGET_USD", key=key, header=header).status_code == 401
        C.admin_failures.clear()
    assert _client().put("/admin/limits", json={"OPENAI_PAUSED": True}).status_code == 401
    assert _rows(admin, "SELECT name FROM runtime_setting") == []
    assert llm_usage.openai_paused() is False


def test_an_unknown_name_answers_422_on_delete_too(admin):
    r = _delete("EPI_PARAM_MAX_ARTICLES")
    assert r.status_code == 422 and "EPI_PARAM_MAX_ARTICLES" in r.json()["detail"]["errors"]


# ── The log ──────────────────────────────────────────────────────────────────

def test_each_change_is_logged_in_its_table_and_in_one_line_never_with_the_key(admin, caplog):
    with caplog.at_level(logging.WARNING, logger="literev-api"):
        r = _put({"LLM_DAILY_COST_BUDGET_USD": 12.5, "EXTRACTION_WORKERS": 6})
        assert r.status_code == 200, r.text
        assert _delete("EXTRACTION_WORKERS").status_code == 200
    rows = _rows(admin, "SELECT name, action, old_value_json, new_value_json FROM runtime_setting_change ORDER BY id")
    assert rows == [("LLM_DAILY_COST_BUDGET_USD", "set", 0.0, 12.5), ("EXTRACTION_WORKERS", "set", 4, 6),
                    ("EXTRACTION_WORKERS", "reset", 6, 4)]
    cols = {r[0] for r in _rows(admin, "SELECT column_name FROM information_schema.columns "
                                       "WHERE table_name = 'runtime_setting_change'")}
    assert cols == {"id", "name", "action", "old_value_json", "new_value_json", "changed_at"}, "no key, no address"
    lines = [rec.getMessage() for rec in caplog.records if rec.getMessage().startswith("admin: ")]
    assert "admin: LLM_DAILY_COST_BUDGET_USD set from the admin panel: 0.0 -> 12.5" in lines
    assert "admin: EXTRACTION_WORKERS set from the admin panel: 4 -> 6" in lines
    assert "admin: EXTRACTION_WORKERS reset to the server value from the admin panel: 6 -> 4" in lines
    assert KEY not in caplog.text
    changes = _client().get("/admin/limits", headers={"X-Admin-Key": KEY}).json()["changes"]
    assert [(c["name"], c["action"]) for c in changes][:3] == [
        ("EXTRACTION_WORKERS", "reset"), ("EXTRACTION_WORKERS", "set"), ("LLM_DAILY_COST_BUDGET_USD", "set")]


def test_the_limits_list_says_value_source_fallback_bounds_and_effect(admin):
    body = _client().get("/admin/limits", headers={"X-Admin-Key": KEY}).json()
    assert [s["name"] for s in body["settings"]] == list(RS.SETTINGS)
    budget = body["settings"][0]
    assert budget["kind"] == "usd" and (budget["min"], budget["max"]) == (0, 500)
    assert budget["source"] == "env" and budget["applies"] == "immediate" and budget["effect"]
    effort = next(s for s in body["settings"] if s["name"] == "LLM_REASONING_EFFORT")
    assert effort["choices"] == list(RS.REASONING_CHOICES)
    assert set(body["context"]) >= {"cost_today_usd", "daily_cost_budget_usd", "ceiling_refusing", "brake_on"}


# ── The ceiling raised, the brake pulled ─────────────────────────────────────

@pytest.fixture()
def paused_scenarios(admin):
    """NEW (created now) and OLD (ten days old), both stopped by the ceiling a minute ago."""
    conn = admin
    SC._ensure_pipeline_done_at()
    with conn.cursor() as cur:
        for sid in (NEW, OLD):
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_lang, pipeline_status, "
                    "pipeline_budget_paused_at) VALUES (%s, 'new', 'flu', 'boolean', '{}', 'en', 'done', "
                    "NOW() - interval '1 minute')", (NEW,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pipeline_lang, pipeline_status, "
                    "created_at, pipeline_budget_paused_at) VALUES (%s, 'old', 'flu', 'boolean', '{}', 'en', 'done', "
                    "NOW() - interval '10 days', NOW() - interval '1 minute')", (OLD,))
        cur.execute("DELETE FROM llm_usage")
    yield conn
    with conn.cursor() as cur:
        for sid in (NEW, OLD):
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("DELETE FROM llm_usage")


def _spend_today(conn, usd_of_output: float):
    """Rows of gpt-5.6-luna output costing `usd_of_output` dollars, a minute ago: today's only
    with `day_started_two_hours_ago`, or in the first minute after midnight in Geneva they were
    yesterday's."""
    tokens = int(round(usd_of_output / 1.20 * 1_000_000))
    with conn.cursor() as cur:
        cur.execute("INSERT INTO llm_usage (ts, purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                    "VALUES (now() - interval '1 minute', 'test:chat', 'gpt-5.6-luna', 0, %s, %s)", (tokens, tokens))


def test_raising_the_ceiling_above_the_spend_lifts_the_refusal_and_relaunches_only_new_scenarios(
        paused_scenarios, monkeypatch, day_started_two_hours_ago):
    conn = paused_scenarios
    started: list = []
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda sid, lang: started.append(sid) or "started")
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "1")
    _spend_today(conn, 1.20)
    llm_usage.forget_ceiling_refusal()
    # The ceiling refuses, and the application pauses its calls until midnight.
    with pytest.raises(llm_usage.LLMCostCeilingReached) as refused:
        llm_usage.check_allowed("test")
    C._pause_after_llm_error(refused.value)
    assert llm_usage.is_cost_ceiling_reason(C._openai_pause_reason())
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [], "today's pause waits for midnight"

    r = _put({"LLM_DAILY_COST_BUDGET_USD": 20})
    assert r.status_code == 200, r.text
    effects = r.json()["effects"]["budget"]
    assert effects["calls_resume"] is True and effects["pause_lifted"] is True
    assert C._openai_pause_reason() is None, "the pause the refusal set is lifted at once"
    assert llm_usage.calls_allowed() is True
    llm_usage.check_allowed("test")                              # the next call goes through
    assert NEW in effects["relaunched"] and OLD not in effects["relaunched"]
    assert NEW in started and OLD not in started, "only a scenario new at the refusal"
    paused = dict(_rows(conn, "SELECT id, pipeline_budget_paused_at IS NOT NULL FROM user_scenarios "
                              "WHERE id = ANY(%s)", [NEW, OLD]))
    assert paused == {NEW: False, OLD: True}, "the old one still waits, for its card's button"

    # Lowered below today's spend: the next call is refused, as the ceiling does.
    r = _put({"LLM_DAILY_COST_BUDGET_USD": 1})
    assert r.json()["effects"]["budget"]["calls_resume"] is False
    with pytest.raises(llm_usage.LLMCostCeilingReached):
        llm_usage.check_allowed("test")


def test_a_ceiling_raised_but_still_under_the_spend_lifts_nothing(paused_scenarios, monkeypatch,
                                                                  day_started_two_hours_ago):
    started: list = []
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda sid, lang: started.append(sid) or "started")
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "1")
    _spend_today(paused_scenarios, 3.0)
    with pytest.raises(llm_usage.LLMCostCeilingReached) as refused:
        llm_usage.check_allowed("test")
    C._pause_after_llm_error(refused.value)
    r = _put({"LLM_DAILY_COST_BUDGET_USD": 2})
    assert r.json()["effects"]["budget"]["calls_resume"] is False
    assert llm_usage.is_cost_ceiling_reason(C._openai_pause_reason()), "still refused: the pause stays"
    assert started == []


def _fake_client(calls: list):
    def create(*a, **k):
        calls.append(k.get("model"))
        return types.SimpleNamespace(usage=None, choices=[types.SimpleNamespace(finish_reason="stop")])
    return llm_usage.instrument(types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)),
        embeddings=types.SimpleNamespace(create=create)), "brake_test")


def test_the_brake_refuses_chat_and_embeddings_and_releasing_it_lets_the_next_through(admin):
    calls: list = []
    client = _fake_client(calls)
    client.chat.completions.create(model="gpt-5.6-luna", messages=[])
    assert calls == ["gpt-5.6-luna"]

    r = _put({"OPENAI_PAUSED": True})
    assert r.status_code == 200 and r.json()["effects"]["brake"] == {"on": True}
    with pytest.raises(llm_usage.LLMCallBlocked) as chat:
        client.chat.completions.create(model="gpt-5.6-luna", messages=[])
    with pytest.raises(llm_usage.LLMCallBlocked) as emb:
        client.embeddings.create(model="text-embedding-3-small", input="x")
    assert calls == ["gpt-5.6-luna"], "nothing was sent"
    for exc in (chat.value, emb.value):
        assert isinstance(exc, llm_usage.LLMAdminPaused) and llm_usage.ADMIN_PAUSE_MARKER in str(exc)
        assert llm_usage.is_transient_llm_error(exc), "never charged to an article"
        assert not llm_usage.is_cost_ceiling_reason(exc)
    # Every pass stops the way it stops on any refusal (WP-07): its watch says why.
    watch = llm_usage.ProviderWatch(cooldown=C._openai_pause_reason)
    assert watch.stopped() and llm_usage.ADMIN_PAUSE_MARKER in watch.reason
    watch2 = llm_usage.ProviderWatch()
    assert watch2.preflight("extraction") and llm_usage.ADMIN_PAUSE_MARKER in watch2.reason
    # The application's pause is on now, and the monitor says so.
    assert llm_usage.is_admin_pause_reason(C._openai_pause_reason())
    pauses = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["pauses"]
    assert pauses["brake_on"] is True and pauses["calls_allowed"] is False

    r = _put({"OPENAI_PAUSED": False})
    released = r.json()["effects"]["brake"]
    assert released["on"] is False and released["pause_lifted"] is True and "relaunched" in released
    assert C._openai_pause_reason() is None
    client.chat.completions.create(model="gpt-5.6-luna", messages=[])
    client.embeddings.create(model="text-embedding-3-small", input="x")
    assert calls == ["gpt-5.6-luna", "gpt-5.6-luna", "text-embedding-3-small"]


def test_a_ceiling_raised_under_the_brake_relaunches_when_the_brake_is_released(paused_scenarios, monkeypatch):
    """Brake on, the ceiling raised above the spend, then the brake released: the pipelines the
    ceiling stopped today are relaunched then (new scenarios only). The panel sends one setting
    per request, so the release is the moment they can go on; before, they waited for midnight."""
    conn = paused_scenarios
    started: list = []
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda sid, lang: started.append(sid) or "started")
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "1")
    _spend_today(conn, 1.20)
    llm_usage.forget_ceiling_refusal()
    with pytest.raises(llm_usage.LLMCostCeilingReached) as refused:
        llm_usage.check_allowed("test")
    C._pause_after_llm_error(refused.value)
    try:
        assert _put({"OPENAI_PAUSED": True}).status_code == 200
        # The ceiling's refusal is seen apart from the brake, which _refusal() answers first.
        ctx = _client().get("/admin/limits", headers={"X-Admin-Key": KEY}).json()["context"]
        assert ctx["brake_on"] is True and ctx["ceiling_refusing"] is True
        AD.bust_monitor_cache()
        pauses = _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["pauses"]
        assert pauses["ceiling_refusing"] is True and pauses["brake_on"] is True

        r = _put({"LLM_DAILY_COST_BUDGET_USD": 20})
        budget = r.json()["effects"]["budget"]
        assert budget["calls_resume"] is False and budget["brake_holds"] is True and budget["relaunched"] == []
        assert r.json()["context"]["ceiling_refusing"] is False
        assert started == [], "the brake still holds every call"
        assert llm_usage.is_admin_pause_reason(C._openai_pause_reason()), "the brake's pause, not the ceiling's"

        r = _put({"OPENAI_PAUSED": False})
        brake = r.json()["effects"]["brake"]
        assert brake["on"] is False and brake["pause_lifted"] is True
        assert NEW in brake["relaunched"] and OLD not in brake["relaunched"]
        assert started == [NEW], "only a scenario new at the refusal, once"
        assert C._openai_pause_reason() is None and llm_usage.calls_allowed() is True
    finally:
        C.lift_openai_pause(lambda reason: True)


def test_releasing_the_brake_relaunches_nothing_while_the_ceiling_still_refuses(paused_scenarios, monkeypatch):
    started: list = []
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda sid, lang: started.append(sid) or "started")
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "1")
    _spend_today(paused_scenarios, 1.20)
    try:
        _put({"OPENAI_PAUSED": True})
        r = _put({"OPENAI_PAUSED": False})
        assert r.json()["effects"]["brake"]["relaunched"] == [] and started == []
    finally:
        C.lift_openai_pause(lambda reason: True)


def test_a_pipeline_still_running_when_the_ceiling_is_raised_is_relaunched_once_it_ends(
        paused_scenarios, monkeypatch):
    """The ceiling refused a new scenario's paid steps; at the raise its pipeline was still
    running its free steps (the Cohere rerank), so the panel's relaunch skipped it. It ends a
    moment later, written ceiling-held with the instant of the refusal: the worker's next
    relaunch takes it, instead of waiting for midnight with calls allowed."""
    conn = paused_scenarios
    started: list = []
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda sid, lang: started.append(sid) or "started")
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "1")
    _spend_today(conn, 1.20)
    llm_usage.forget_ceiling_refusal()
    with pytest.raises(llm_usage.LLMCostCeilingReached) as refused:
        llm_usage.check_allowed("test")
    C._pause_after_llm_error(refused.value)
    with conn.cursor() as cur:                              # running: nothing marked yet
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'running', pipeline_budget_paused_at = NULL "
                    "WHERE id = ANY(%s)", ([NEW, OLD],))
    assert C.ceiling_lifted_at() == 0.0
    r = _put({"LLM_DAILY_COST_BUDGET_USD": 20})
    assert r.json()["effects"]["budget"]["calls_resume"] is True
    assert r.json()["effects"]["budget"]["relaunched"] == [] and started == [], "still running at the raise"
    assert C.ceiling_lifted_at() > 0
    # Both end, ceiling-held, with the instant of the refusal (a minute ago, before the raise).
    with conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'done', "
                    "pipeline_budget_paused_at = NOW() - interval '1 minute' WHERE id = ANY(%s)", ([NEW, OLD],))
    assert SB.relaunch_budget_paused_pipelines() == [NEW], "the next cycle of the worker, a new scenario only"
    assert started == [NEW]
    assert SB.relaunch_budget_paused_pipelines() == [], "once"
    # A refusal AFTER the raise (the ceiling lowered under the spend again, then raised back
    # by another hand) is not taken from the earlier raise: it waits for its own lifting.
    with conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_budget_paused_at = NOW() + interval '1 minute' "
                    "WHERE id = %s", (NEW,))
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == []
    # Yesterday's instant does not move today's cutoff: midnight is the rule again.
    C.note_ceiling_lifted(time.time() - 3 * 86400)
    with conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_budget_paused_at = NOW() - interval '1 minute' "
                    "WHERE id = %s", (NEW,))
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == []


def test_the_release_of_the_brake_notes_the_ceiling_lifted_only_when_calls_go(paused_scenarios, monkeypatch):
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "1")
    _spend_today(paused_scenarios, 1.20)
    try:
        _put({"OPENAI_PAUSED": True})
        _put({"OPENAI_PAUSED": False})
        assert C.ceiling_lifted_at() == 0.0, "the ceiling still refuses: nothing was lifted"
        monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "0")
        llm_usage.forget_ceiling_refusal()
        _put({"OPENAI_PAUSED": True})
        _put({"OPENAI_PAUSED": False})
        assert C.ceiling_lifted_at() > 0
    finally:
        C.lift_openai_pause(lambda reason: True)


def test_a_run_whose_refusal_only_a_step_heard_is_relaunched_after_a_raise_during_it(
        paused_scenarios, monkeypatch):
    """The structured extraction (its own thread, its own client) is refused by the ceiling; the
    run's scope hears nothing of it. The owner raises the ceiling while the run goes on with its
    free steps (the panel's relaunch skips it: running), and the run ends after the raise. It was
    marked with its END: after the raise, so the worker left it for midnight with calls allowed.
    It is marked with the instant the extraction was stopped, and the worker's next cycle takes it."""
    conn = paused_scenarios
    started: list = []
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda sid, lang: started.append(sid) or "started")
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "1")
    _spend_today(conn, 1.20)
    llm_usage.forget_ceiling_refusal()
    with conn.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'running', pipeline_budget_paused_at = NULL "
                    "WHERE id = %s", (NEW,))
    # The extraction's watch, in its own thread with no scope, is stopped by the ceiling.
    t0 = time.time()
    watch = llm_usage.ProviderWatch(cooldown=C._openai_pause_reason)
    assert watch.preflight("extraction") and llm_usage.hold_kind(watch.reason) == "ceiling"
    # What update_step writes for the extraction step, from the job's status (`paused_at`).
    job = {"started_at": t0 - 600, "steps": {"extraction": P._step_record(
        None, "done", {"paused": watch.reason, "held_at": watch.reason_at}, now=time.time())}}
    time.sleep(0.02)
    r = _put({"LLM_DAILY_COST_BUDGET_USD": 20})
    assert r.json()["effects"]["budget"]["calls_resume"] is True
    assert started == [], "still running at the raise"
    assert C.ceiling_lifted_at() > watch.reason_at
    time.sleep(0.02)
    # The run ends now, after the raise; its own scope heard no refusal.
    hold = P._hold_of_this_run(llm_usage.CeilingScope(), job)
    assert hold == (watch.reason_at, "ceiling")
    P._persist_pipeline_end(NEW, "done", step="done", progress=100, budget_paused_at=hold[0],
                            budget_paused_by=hold[1])
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [NEW], "the worker's next cycle, not midnight"
    assert started == [NEW]


def test_the_age_of_a_new_scenario_changed_from_the_panel_relaunches_nothing(paused_scenarios, monkeypatch):
    """RELAUNCH_NEW_SCENARIO_HOURS raised from 48 to 720 hours: the worker's next cycle relaunched
    every pipeline the ceiling had stopped on an earlier day for a month, each with its paid
    steps, though their cards and the panel said "relaunch it from the scenario". Lowered, it
    dropped those whose cards promised "resumes on its own". Each keeps the decision written at
    its refusal; the setting applies to the next restart and the next refusal."""
    started: list = []
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda sid, lang: started.append(sid) or "started")
    # Both stopped by the ceiling 30 hours ago, on an earlier day: OLD ten days old then.
    paused = time.time() - 30 * 3600
    for sid in (NEW, OLD):
        P._persist_pipeline_end(sid, "done", step="done", progress=100, budget_paused_at=paused)
    waiting = {w["scenario_id"]: w["resumes_alone"]
               for w in _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()
               ["processes"]["budget_waiting"] if w["scenario_id"] in (NEW, OLD)}
    assert waiting == {NEW: True, OLD: False}

    r = _put({"RELAUNCH_NEW_SCENARIO_HOURS": 720})
    assert r.status_code == 200, r.text
    AD.bust_monitor_cache()
    waiting = {w["scenario_id"]: w["resumes_alone"]
               for w in _client().get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()
               ["processes"]["budget_waiting"] if w["scenario_id"] in (NEW, OLD)}
    assert waiting == {NEW: True, OLD: False}, "what the panel and the cards said still holds"
    assert SB.relaunch_budget_paused_pipelines(only=OLD) == [] and started == [], "no paid run started"

    assert _put({"RELAUNCH_NEW_SCENARIO_HOURS": 0}).status_code == 200
    assert SB.budget_pause_resumes_alone(NEW) is True
    assert SB.relaunch_budget_paused_pipelines(only=NEW) == [NEW] and started == [NEW], "what its card promised"


def test_the_limits_say_how_many_waiting_pipelines_a_release_relaunches(paused_scenarios):
    """The release of the brake relaunches at once every waiting pipeline of a new scenario:
    the confirmation says how many, from the limits' context and from the monitor."""
    ctx = _client().get("/admin/limits", headers={"X-Admin-Key": KEY}).json()["context"]
    assert ctx["relaunchable"] >= 1, "NEW waits and resumes alone; OLD does not count"
    with paused_scenarios.cursor() as cur:
        cur.execute("UPDATE user_scenarios SET pipeline_status = 'running' WHERE id = %s", (NEW,))
    after = _client().get("/admin/limits", headers={"X-Admin-Key": KEY}).json()["context"]
    assert after["relaunchable"] == ctx["relaunchable"] - 1, "a running pipeline is not relaunched"


def test_a_reset_of_the_brake_releases_it_too(admin):
    _put({"OPENAI_PAUSED": True})
    assert llm_usage.openai_paused() is True
    r = _delete("OPENAI_PAUSED")
    assert r.json()["effects"]["brake"]["pause_lifted"] is True
    assert llm_usage.openai_paused() is False and C._openai_pause_reason() is None


# ── The reader never raises ──────────────────────────────────────────────────

class _BrokenEngine:
    def connect(self):
        raise RuntimeError("connection refused")

    def begin(self):
        raise RuntimeError("connection refused")


def test_a_database_failure_in_the_reader_falls_back_to_env_without_raising(admin, monkeypatch, caplog):
    """A process that never could read the table: the server's file values, never an exception."""
    assert _put({"LLM_DAILY_COST_BUDGET_USD": 99, "OPENAI_PAUSED": True}).status_code == 200
    _put({"OPENAI_PAUSED": False})
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "7")
    monkeypatch.setattr(RS, "_engine", RS._engine)               # given back at the end
    monkeypatch.setattr(RS, "CACHE_TTL_S", 0.0)
    monkeypatch.setattr(RS, "_failing", [False])
    RS.configure(_BrokenEngine())                                # a process starting on a broken database
    with caplog.at_level(logging.WARNING, logger="runtime-settings"):
        for _ in range(3):
            assert llm_usage.daily_cost_budget_usd() == 7.0, "nothing ever read: the file applies"
            assert RS.source("LLM_DAILY_COST_BUDGET_USD") == "env"
            assert EX.extraction_workers() == EX._EXTRACTION_WORKERS
    warnings = [r for r in caplog.records if r.name == "runtime-settings"]
    assert len(warnings) == 1 and "unreadable" in warnings[0].getMessage(), "logged once per outage"
    assert RS.recent_changes() == []
    with pytest.raises(RS.SettingsUnavailable):
        RS.apply({"EXTRACTION_WORKERS": 5})
    r = _put({"EXTRACTION_WORKERS": 5})
    assert r.status_code == 503


def test_a_failed_refresh_keeps_the_overrides_last_read(admin, monkeypatch, caplog):
    """One failed read (a pool timed out while pipelines hold it, Postgres restarting) must not
    release the brake nor put a lowered ceiling back to the file's value for the next seconds:
    the overrides last read stay, as llm_usage keeps the last known spend."""
    RS.apply({"OPENAI_PAUSED": True, "LLM_DAILY_COST_BUDGET_USD": 3})
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "10")
    assert llm_usage.openai_paused() is True and llm_usage.daily_cost_budget_usd() == 3.0
    monkeypatch.setattr(RS, "_engine", _BrokenEngine())
    monkeypatch.setattr(RS, "CACHE_TTL_S", 0.0)
    monkeypatch.setattr(RS, "_failing", [False])
    RS.reset_cache()
    with caplog.at_level(logging.WARNING, logger="runtime-settings"):
        for _ in range(3):
            assert llm_usage.openai_paused() is True, "the brake holds through the outage"
            assert llm_usage.daily_cost_budget_usd() == 3.0, "and so does the lowered ceiling"
            assert RS.source("OPENAI_PAUSED") == "override"
            assert isinstance(llm_usage._refusal("test"), llm_usage.LLMAdminPaused)
    assert len([r for r in caplog.records if r.name == "runtime-settings"]) == 1


def test_a_write_is_known_even_when_the_read_after_it_fails(admin, monkeypatch):
    """The brake pulled, then the next read fails: what was just written stands, not the values
    from before it."""
    assert llm_usage.openai_paused() is False                    # read: no override
    RS.apply({"OPENAI_PAUSED": True})
    monkeypatch.setattr(RS, "_engine", _BrokenEngine())
    monkeypatch.setattr(RS, "_failing", [False])
    assert llm_usage.openai_paused() is True
    monkeypatch.setattr(RS, "_engine", main.engine)
    RS.reset("OPENAI_PAUSED")
    monkeypatch.setattr(RS, "_engine", _BrokenEngine())
    assert llm_usage.openai_paused() is False, "a reset is known too"


def test_readers_waiting_for_a_read_take_its_result(admin, monkeypatch):
    """When nothing is cached (at start, after every write), the threads that wait for the one
    reading the table take what it read, instead of each reading it again behind the lock: with
    the pool exhausted, the k-th waiter on a paid call waited k times the pool timeout."""
    real, calls, gate = RS._load, [], threading.Event()

    def slow_load():
        calls.append(1)
        gate.wait(10)
        return real()
    monkeypatch.setattr(RS, "_load", slow_load)
    RS.apply({"EXTRACTION_WORKERS": 6})                         # a write: the cache is empty
    got: list = []
    threads = [threading.Thread(target=lambda: got.append(RS.value("EXTRACTION_WORKERS"))) for _ in range(6)]
    for th in threads:
        th.start()
    time.sleep(0.3)
    gate.set()
    for th in threads:
        th.join(15)
    assert got == [6] * 6
    assert len(calls) == 1, "one read of the table for all of them"


def test_a_read_begun_before_a_write_does_not_hide_it(admin, monkeypatch):
    real = RS._load

    def load_then_write():
        before = real()
        if not getattr(load_then_write, "done", False):
            load_then_write.done = True
            RS.apply({"EXTRACTION_WORKERS": 9})                 # lands while this read is in flight
        return before
    monkeypatch.setattr(RS, "_load", load_then_write)
    RS.reset_cache()
    assert RS.value("EXTRACTION_WORKERS") == 4, "this read began before the write: served to its caller"
    assert RS.value("EXTRACTION_WORKERS") == 9, "but never cached as fresh: the next read sees the write"


# ── The monitor follows ──────────────────────────────────────────────────────

def test_the_monitor_budget_follows_a_write_at_once(admin):
    client = _client()
    first = client.get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["spend"]
    assert first["daily_cost_budget_usd"] == 0.0 and first["budget_source"] == "env"
    _put({"LLM_DAILY_COST_BUDGET_USD": 15})
    # Within the monitor's cache of a few seconds: the write busted it.
    second = client.get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["spend"]
    assert second["daily_cost_budget_usd"] == 15.0 and second["budget_source"] == "override"
    _delete("LLM_DAILY_COST_BUDGET_USD")
    third = client.get("/admin/monitor", headers={"X-Admin-Key": KEY}).json()["spend"]
    assert third["daily_cost_budget_usd"] == 0.0


def test_the_limits_say_how_many_papers_a_higher_text_limit_reads_again(admin):
    """Raising EXTRACTION_MAX_CHARS makes every paper cut at a smaller limit due again, and
    paid for, at the next extraction of its scenario: the confirmation needs their count, by
    the limit they were cut at (60,000 for one made before the limit was recorded)."""
    ids = (987101, 987102, 987103, 987104, 987105)
    rows = (('{"truncated": true, "max_chars": 300000}',), ('{"truncated": true, "max_chars": 300000}',),
            ('{"truncated": true, "max_chars": 100000}',), ('{"truncated": true}',),
            ('{"truncated": false, "max_chars": 300000}',))

    def counted() -> dict:
        got = _client().get("/admin/limits", headers={"X-Admin-Key": KEY}).json()["context"]["extraction_cut"]
        assert isinstance(got, list)
        return {g["max_chars"]: g["papers"] for g in got}
    with admin.cursor() as cur:
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(ids),))
    before = counted()
    try:
        with admin.cursor() as cur:
            for i, (js,) in zip(ids, rows, strict=True):
                cur.execute("INSERT INTO literature_document (id, title, source, project_context, extraction_json) "
                            "VALUES (%s, 'cut', 'test', 'literev', CAST(%s AS jsonb))", (i, js))
        after = counted()
        delta = {k: after.get(k, 0) - before.get(k, 0) for k in set(after) | set(before)}
        assert {k: v for k, v in delta.items() if v} == {300000: 2, 100000: 1, 60000: 1}
    finally:
        with admin.cursor() as cur:
            cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(ids),))


def test_the_stored_value_is_json_of_its_type(admin):
    _put({"LLM_DAILY_COST_BUDGET_USD": 7.5, "OPENAI_PAUSED": False, "LLM_REASONING_EFFORT": "low"})
    stored = dict(_rows(admin, "SELECT name, value_json FROM runtime_setting"))
    assert stored == {"LLM_DAILY_COST_BUDGET_USD": 7.5, "OPENAI_PAUSED": False, "LLM_REASONING_EFFORT": "low"}
    assert json.dumps(stored)                                    # plain JSON values, nothing else
