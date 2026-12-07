"""The owner hears of an AI provider out of credit (api/sources.py, 2 December 2026).

On 1 December 2026 at 22:23 the OpenAI credit ran out: every embedding, extraction, PICO and
brief was refused, and the owner learned it the next day. What this file pins: a refusal for
want of credit is recorded per provider (`core._PROVIDER_CREDIT_REFUSED_AT`); the worker reads
it once a minute without calling anyone, against the provider's last answered call
(`llm_usage`); the state is kept in `source_health` across a restart until a call is answered
again; the owner is emailed once ten minutes into the refusal, once at its end, never without
an address; and the worker calls the watch.
"""
from __future__ import annotations

import inspect
import time
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from api import core as C
from api import schema_boot as SB
from api import sources as S


def test_a_refusal_for_credit_is_recorded_for_its_provider(monkeypatch):
    monkeypatch.setattr(C, "_PROVIDER_CREDIT_REFUSED_AT", {})
    before = time.time()
    C._pause_after_llm_error(RuntimeError("Error code: 429 - {'error': {'code': 'insufficient_quota'}}"))
    assert C._PROVIDER_CREDIT_REFUSED_AT["openai"] >= before
    C._pause_after_llm_error(RuntimeError("Error code: 500 - server error"))
    assert set(C._PROVIDER_CREDIT_REFUSED_AT) == {"openai"}, "a passing failure is not a want of credit"


def test_the_worker_watches_the_providers():
    assert "watch_providers()" in inspect.getsource(SB._enrichment_cycle)


def _answered(cur, at):
    cur.execute("INSERT INTO llm_usage (ts, purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                "VALUES (%s, 'provider_watch_test', 'gpt-test', 1, 1, 2)", (at,))


def test_openai_out_of_credit_is_emailed_once_then_its_return(db_conn, monkeypatch):
    sent: list = []
    from api import alerts as A
    monkeypatch.setenv("SOURCES_WATCH_EMAIL", "owner@example.org")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.org")
    monkeypatch.setattr(A, "_send_email_smtp", lambda host, user, pw, to, subject, html, body, **kw:
                        sent.append((subject, body)))
    monkeypatch.setattr(S, "_providers_in_use", lambda: ["openai"])
    now = datetime.now(timezone.utc)
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM llm_usage")
        cur.execute("DELETE FROM source_health WHERE source = 'openai'")
        _answered(cur, now - timedelta(minutes=30))
    try:
        refused = {"openai": (now - timedelta(minutes=20)).timestamp()}
        assert S.watch_providers(force=True, refused=refused)["openai"]["state"] == "no_credit"
        assert sent == [], "not before ten minutes of refusal"
        with db_conn.cursor() as cur:
            cur.execute("UPDATE source_health SET since = NOW() - interval '15 minutes' WHERE source = 'openai'")
        S.watch_providers(force=True, refused=refused)
        assert len(sent) == 1 and "OpenAI refuses its calls for lack of credit" in sent[0][0]
        assert "platform.openai.com" in sent[0][1]
        S.watch_providers(force=True, refused=refused)
        assert len(sent) == 1, "once per outage"
        # A restart forgets the mark: the state holds until a call is answered.
        assert S.watch_providers(force=True, refused={})["openai"]["state"] == "no_credit"
        with db_conn.cursor() as cur:
            _answered(cur, datetime.now(timezone.utc) + timedelta(seconds=1))
        assert S.watch_providers(force=True, refused=refused)["openai"]["state"] == "up"
        assert len(sent) == 2 and "OpenAI answers again" in sent[1][0]
        row = [r for r in S.source_health_rows() if r["source"] == "openai"][0]
        assert row["state"] == "up" and row["alerted_at"] is None and row["last_ok_at"]
        assert S.watch_providers(refused=refused) == {}, "once a minute"
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM llm_usage WHERE purpose = 'provider_watch_test'")
            cur.execute("DELETE FROM source_health WHERE source = 'openai'")


def test_without_an_address_the_state_is_kept_and_nothing_is_sent(db_conn, monkeypatch):
    sent: list = []
    from api import alerts as A
    monkeypatch.delenv("SOURCES_WATCH_EMAIL", raising=False)
    monkeypatch.setattr(A, "_send_email_smtp", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(S, "_providers_in_use", lambda: ["openai"])
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM llm_usage")
        cur.execute("DELETE FROM source_health WHERE source = 'openai'")
    try:
        S.watch_providers(force=True, refused={"openai": time.time()})
        with db_conn.cursor() as cur:
            cur.execute("UPDATE source_health SET since = NOW() - interval '1 hour' WHERE source = 'openai'")
        S.watch_providers(force=True, refused={"openai": time.time()})
        row = [r for r in S.source_health_rows() if r["source"] == "openai"][0]
        assert row["state"] == "no_credit" and row["alerted_at"] is None and sent == []
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM source_health WHERE source = 'openai'")
