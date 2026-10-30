"""30 October 2026: the chat roles on Claude, OpenAI's credit spent.

Every search of the afternoon came back without a single score (the embeddings refused), so
nothing was relevant: no full text, no PICO, no brief, no visualisation, and the card said "set
the threshold", which could not help. Seven articles of the extraction failed again and again on
"Expecting value: line 1 column 1" (Claude wrote a sentence or a note round the JSON object), one
was declined by Haiku ("bio"), which has no server-side fallback, and a cluster summary stopped
mid-sentence at 200 tokens. And the owner chose that a new scenario's paid steps run on the
default threshold when it keeps at most 1,500 articles, instead of always waiting for a chosen
one. No network call, no key.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import llm_usage

pytest.importorskip("fastapi")

from api import scenario_store as ST  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


# ── The gate of the paid steps ──────────────────────────────────────────────────────────

def test_nothing_scored_is_unranked_whatever_the_threshold():
    for chosen in (False, True):
        gate = ST.enrich_gate("relevant", chosen, total=2377, scored=0, relevant=0, auto_max=1500,
                              scoring_failed=True)
        assert gate["waits"] and gate["unranked"] and gate["reason"] == ST.ENRICH_UNRANKED_REASON
        assert not gate["auto"]
    # Nothing scored without a failed scoring (a corpus not scored yet) is not "unranked": the
    # default keeps nothing, so it waits for a chosen threshold, as before.
    gate = ST.enrich_gate("relevant", False, total=10, scored=0, relevant=0, auto_max=1500)
    assert gate["waits"] and not gate["unranked"] and gate["reason"] == ST.ENRICH_WAIT_REASON


def test_a_small_relevant_set_runs_alone_and_a_large_one_waits():
    small = ST.enrich_gate("relevant", False, total=4304, scored=4025, relevant=85, auto_max=1500)
    assert not small["waits"] and small["auto"] and not small["unranked"]
    edge = ST.enrich_gate("relevant", False, total=9000, scored=9000, relevant=1500, auto_max=1500)
    assert not edge["waits"] and edge["auto"], "at the bound, it still runs"
    large = ST.enrich_gate("relevant", False, total=100675, scored=94883, relevant=33000, auto_max=1500)
    assert large["waits"] and large["reason"] == ST.ENRICH_WAIT_REASON and large["relevant"] == 33000
    chosen = ST.enrich_gate("relevant", True, total=100675, scored=94883, relevant=33000, auto_max=1500)
    assert not chosen["waits"] and not chosen["auto"], "a chosen threshold is not an automatic run"
    never = ST.enrich_gate("relevant", False, total=10, scored=10, relevant=3, auto_max=0)
    assert never["waits"], "0 waits always, as before the decision"
    none_kept = ST.enrich_gate("relevant", False, total=10, scored=10, relevant=0, auto_max=1500)
    assert none_kept["waits"] and not none_kept["auto"], "the default keeps nothing: a threshold to choose"
    everything = ST.enrich_gate("all", False, total=10, scored=0, relevant=0, auto_max=1500)
    assert not everything["waits"] and not everything["unranked"], "the `all` scope never waited"


def test_the_bound_reads_the_environment(monkeypatch):
    monkeypatch.delenv("PIPELINE_AUTO_ENRICH_MAX_ARTICLES", raising=False)
    assert ST.pipeline_auto_enrich_max() == ST.PIPELINE_AUTO_ENRICH_DEFAULT_MAX == 1500
    monkeypatch.setenv("PIPELINE_AUTO_ENRICH_MAX_ARTICLES", "300")
    assert ST.pipeline_auto_enrich_max() == 300
    monkeypatch.setenv("PIPELINE_AUTO_ENRICH_MAX_ARTICLES", "-4")
    assert ST.pipeline_auto_enrich_max() == 0
    monkeypatch.setenv("PIPELINE_AUTO_ENRICH_MAX_ARTICLES", "many")
    assert ST.pipeline_auto_enrich_max() == 1500


def test_the_pipeline_reads_the_gate_and_says_unranked():
    src = (ROOT / "api" / "pipeline.py").read_text(encoding="utf-8")
    assert "pipeline_enrich_gate(scenario_id, _enrich_scope, scoring_failed=_scoring_failed)" in src
    assert '(_steps_now.get("embed") or {}).get("stopped")' in src
    assert '["unranked"] = True' in src and '["waiting_threshold_articles"]' in src
    assert "_mark_ranked(scenario_id)" in src
    assert 'scenario_threshold_info(scenario_id)["chosen"]\n' not in src.split("pipeline_enrich_gate(scenario_id")[1][:200]
    # A run that scored nothing writes no fingerprint: a pin relaunches it.
    end = src[src.index("elif _unranked:"):]
    assert end.index("pas d'empreinte") < end.index("pipeline_produced_its_outputs(")


def test_the_card_says_why_in_both_languages():
    app = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert 't("scenarios.pipelineUnranked")' in app and 't("scenarios.pipelineWaitingThresholdLarge")' in app
    for lang in ("fr", "en"):
        text = (ROOT / "frontend" / "src" / "i18n" / "locales" / f"{lang}.ts").read_text(encoding="utf-8")
        line = re.search(r'pipelineWaitingThresholdLarge: "([^"]*)"', text).group(1)
        assert "{n}" in line and "{max}" in line, lang
        assert re.search(r'pipelineUnranked: "[^"]+"', text), lang


# ── Claude's JSON, refusals and ceilings ─────────────────────────────────────────────────

def test_the_object_is_cut_out_of_the_text_round_it(caplog):
    import claude_provider as cp
    assert cp.json_object_text('{"a": 1}') == '{"a": 1}'
    assert cp.json_object_text('Here is the extraction:\n{"a": {"b": 2}}') == '{"a": {"b": 2}}'
    assert cp.json_object_text('```json\n{"a": 1}\n```\nNote: no sample size.') == '{"a": 1}'
    assert cp.json_object_text('```json\n{"a": 1}\n```') == '{"a": 1}'
    with caplog.at_level(logging.WARNING, logger="claude-provider"):
        assert cp.json_object_text("I cannot extract anything from this abstract.", "claude-haiku-5-5") \
            == "I cannot extract anything from this abstract."
    assert "is not JSON" in caplog.text and "claude-haiku-5-5" in caplog.text
    message = SimpleNamespace(stop_reason="end_turn", model="claude-haiku-5-5", id="m",
                              content=[SimpleNamespace(type="text", text='Sure. {"x": [1, 2]} Done.')],
                              usage=SimpleNamespace(input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                                                    cache_creation_input_tokens=0, iterations=None))
    out = cp.to_completion(message, "claude-haiku-5-5", json_object=True)
    assert out.choices[0].message.content == '{"x": [1, 2]}'


def _declined(model="claude-haiku-5-5"):
    return llm_usage.LLMProviderDeclined(f"Claude ({model}) declined the request (refusal, category bio)",
                                         refusal_category="bio")


def test_a_refusal_without_a_server_fallback_is_asked_again_on_sonnet(monkeypatch):
    monkeypatch.delenv("LLM_CLAUDE_REFUSAL_RETRY_MODEL", raising=False)
    haiku = {"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": "x"}]}
    again = llm_usage.claude_retry_after_refusal(haiku, _declined())
    assert again == {**haiku, "model": "claude-sonnet-5-5"}
    assert llm_usage.claude_retry_after_refusal({**haiku, "model": "claude-sonnet-5-5"},
                                                _declined("claude-sonnet-5-5")) is None, "its fallback ran"
    assert llm_usage.claude_retry_after_refusal({**haiku, "model": "claude-opus-5-5"}, _declined()) is None
    assert llm_usage.claude_retry_after_refusal({**haiku, "stream": True}, _declined()) is None
    assert llm_usage.claude_retry_after_refusal(haiku, llm_usage.LLMProviderError("x", category="server")) is None
    monkeypatch.setenv("LLM_CLAUDE_REFUSAL_RETRY_MODEL", "off")
    assert llm_usage.claude_retry_after_refusal(haiku, _declined()) is None
    monkeypatch.setenv("LLM_CLAUDE_REFUSAL_RETRY_MODEL", "gpt-5.6-luna")
    assert llm_usage.claude_retry_after_refusal(haiku, _declined()) is None, "never another provider"


def test_the_meter_records_the_refusal_and_the_answer_each_on_its_model(monkeypatch):
    monkeypatch.delenv("LLM_CLAUDE_REFUSAL_RETRY_MODEL", raising=False)
    sent, failed, recorded = [], [], []

    class _Claude:
        @staticmethod
        def has_server_fallback(model):
            return model != "claude-haiku-5-5"

        @staticmethod
        def create(kwargs, timeout=None, max_retries=None):
            sent.append(kwargs["model"])
            if kwargs["model"] == "claude-haiku-5-5":
                raise _declined()
            return SimpleNamespace(model=kwargs["model"], usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2,
                                                                               total_tokens=7),
                                   choices=[SimpleNamespace(finish_reason="stop",
                                                            message=SimpleNamespace(content='{"ok": true}'))])

    monkeypatch.setattr(llm_usage, "_claude", lambda: _Claude)
    monkeypatch.setattr(llm_usage, "_check_for", lambda *a, **k: None)
    monkeypatch.setattr(llm_usage, "_end_of_failed_call", lambda purpose, model, exc: failed.append(model))
    monkeypatch.setattr(llm_usage, "record", lambda purpose, model, usage: recorded.append(model))
    metered = llm_usage._wrap(lambda *a, **k: None, "extraction", "chat")
    resp = metered(model="claude-haiku-5-5", messages=[{"role": "user", "content": "x"}])
    assert resp.choices[0].message.content == '{"ok": true}'
    assert sent == ["claude-haiku-5-5", "claude-sonnet-5-5"]
    assert failed == ["claude-haiku-5-5"] and recorded == ["claude-sonnet-5-5"]


def test_a_cluster_summary_has_room_for_its_hundred_and_twenty_words():
    src = (ROOT / "api" / "clustering.py").read_text(encoding="utf-8")
    body = src[src.index("def _cluster_summary_llm"):src.index("def _clusters_have_lang")]
    assert "max_tokens=400" in body and "max_tokens=200" not in body


# ── The relaunch once the embeddings work ────────────────────────────────────────────────

IDS = ("usr-dry-new", "usr-dry-old", "usr-dry-nopipe", "usr-dry-ranked", "usr-dry-scored")


@pytest.fixture()
def dry(db_conn, monkeypatch):
    import main
    from api import scenarios as SC
    from api import schema_boot as SB
    with db_conn.cursor() as cur:
        main._ensure_user_scenarios_table()
        SC._ensure_pipeline_done_at()
        for sid in IDS:
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        cur.execute("ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS similarity_score DOUBLE PRECISION")
        for sid in IDS:
            cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
        # Searched unranked, then scored by its pipeline: the 100,675-article scenario the first
        # cycle after #436 relaunched.
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) "
                    "VALUES ('usr-dry-scored', 1, 0.61)")
        rows = (("usr-dry-new", "unranked", True, 0), ("usr-dry-old", "unranked", True, 240),
                ("usr-dry-nopipe", "unranked", False, 0), ("usr-dry-ranked", "done", True, 0),
                ("usr-dry-scored", "unranked", True, 0))
        for sid, status, done, age_h in rows:
            cur.execute("INSERT INTO user_scenarios (id, name, query, populate_status, pipeline_status, "
                        "pipeline_done_at, created_at, pipeline_lang) VALUES (%s, %s, 'q', %s, %s, "
                        "CASE WHEN %s THEN LOCALTIMESTAMP END, LOCALTIMESTAMP - %s, 'en')",
                        (sid, sid, status, "done" if done else "idle", done, timedelta(hours=age_h)))
    started: list = []
    monkeypatch.setattr(SB, "_start_full_pipeline", lambda sid, lang: started.append((sid, lang)) or "started")
    monkeypatch.setattr(SB, "_openai_pause_reason", lambda role="bulk": None)
    monkeypatch.setattr(SB._llm_usage, "calls_allowed", lambda: True)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("RELAUNCH_NEW_SCENARIO_HOURS", raising=False)
    SB._UNRANKED_RELAUNCHED.clear()
    yield SB, started
    SB._UNRANKED_RELAUNCHED.clear()
    with db_conn.cursor() as cur:
        for sid in IDS:
            cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (sid,))
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))


def test_a_new_scenario_that_scored_nothing_is_relaunched_once_the_embeddings_work(dry, monkeypatch):
    SB, started = dry
    monkeypatch.setattr(SB, "_openai_pause_reason", lambda role="bulk": "the quota circuit breaker is open"
                        if role == "embedding" else None)
    assert SB.relaunch_unranked_pipelines() == [] and started == [], "nothing while the embeddings wait"
    monkeypatch.setattr(SB, "_openai_pause_reason", lambda role="bulk": None)
    assert SB.relaunch_unranked_pipelines(now=1000.0) == ["usr-dry-new"]
    assert started == [("usr-dry-new", "en")], \
        "not the old one, not one without a pipeline, not a ranked one, not one with scores"
    # Not again before its wait, which doubles at each relaunch.
    assert SB.relaunch_unranked_pipelines(now=1000.0 + SB.UNRANKED_RELAUNCH_FIRST_S - 1) == []
    assert SB.relaunch_unranked_pipelines(now=1000.0 + SB.UNRANKED_RELAUNCH_FIRST_S) == ["usr-dry-new"]
    assert SB._UNRANKED_RELAUNCHED["usr-dry-new"][1] == 4 * SB.UNRANKED_RELAUNCH_FIRST_S


def test_the_worker_calls_it():
    src = (ROOT / "api" / "schema_boot.py").read_text(encoding="utf-8")
    assert '_did["relaunched_unranked"] = len(relaunch_unranked_pipelines() or [])' in src


# ── The OpenAI key, from the GitHub environment ──────────────────────────────────────────

def test_the_deploy_writes_the_openai_key_from_its_own_secret_only():
    text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    step = text[text.index("- name: Install the API keys kept in this environment"):
                text.index("- name: Deploy via SSH")]
    assert re.search(r"P1_LITEREV_OPENAI_API_KEY: \$\{\{ secrets\.LITEREV_OPENAI_API_KEY \}\}", step)
    assert "secrets.OPENAI_API_KEY" not in step and "vars.OPENAI" not in step
    assert re.search(r"^\s*pick OPENAI_API_KEY P1_LITEREV_OPENAI_API_KEY\s*$", step, re.M)
    loops = re.findall(r"for name in ([A-Z_ ]+); do", step)
    assert all("OPENAI_API_KEY" in loop.split() for loop in loops[:2]), loops
    assert "no secret in this environment, server line left as it is" in step


def test_a_search_left_unranked_that_has_scores_reads_done_and_is_never_relaunched(dry, db_conn):
    SB, started = dry
    SB.relaunch_unranked_pipelines(now=1000.0)
    assert ("usr-dry-scored", "en") not in started
    with db_conn.cursor() as cur:
        cur.execute("SELECT populate_status FROM user_scenarios WHERE id = 'usr-dry-scored'")
        assert cur.fetchone()[0] == "done"
        cur.execute("SELECT populate_status FROM user_scenarios WHERE id = 'usr-dry-new'")
        assert cur.fetchone()[0] == "unranked", "no score: still unranked, relaunched"
