"""Embeddings are never stopped by the daily ceiling, which counts the chat models only.

The owner's decision of 29 October 2026: "no limits/ceiling for the embeddings, only for the
other usages of LLMs". That morning the overnight extraction had spent the ten dollars of the
ceiling, and from then on the ceiling refused every OpenAI call, the embeddings included: a new
search could not be scored all day (the semantic score needs the vectors), for embeddings that
cost about 1.50 dollars a day in all.

What these tests pin: a ceiling reached by chat spend refuses a chat call and lets an embedding
through, metered apart and never charged against the ceiling; embedding spend alone never trips
it, in process or in the table; the token budget follows the same rule; the pause a ceiling's
refusal sets holds the chat roles until the reset and leaves the embedding role free (the
watches, the worker's record, the panel's lift read it so); the emergency brake and the master
switch still refuse an embedding; GET /llm-usage reports the split.
"""
import asyncio
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

import llm_usage
import runtime_settings
from conftest import WRITE_HEADERS

TEN = "daily LLM cost budget reached ($10.50 of $10.00 today); calls resume at midnight Geneva time"


def _reset_caches():
    with llm_usage._spend_lock:
        llm_usage._spend_cache.update(day=None, tokens=0, checked_at=0.0)
    with llm_usage._cost_lock:
        llm_usage._cost_cache.update(day=None, usd=0.0, checked_at=0.0, unrecorded=0.0,
                                     emb_usd=0.0, emb_unrecorded=0.0)
        llm_usage._ceiling_refusals.update(day=None)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """The real defaults (ten dollars, Geneva), no engine, no override of the panel, nothing spent."""
    for var in ("OPENAI_ENABLED", "OPENAI_PAUSED", "LLM_DAILY_TOKEN_BUDGET", "LLM_USAGE_LOGGING",
                "LLM_DAILY_COST_BUDGET_USD", "LLM_PRICES_JSON", "LLM_BUDGET_TIMEZONE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(llm_usage, "_engine", None)
    monkeypatch.setattr(runtime_settings, "overrides", lambda: {})
    _reset_caches()
    yield
    _reset_caches()


class _Usage:
    def __init__(self, p=0, c=0):
        self.prompt_tokens, self.completion_tokens, self.total_tokens = p, c, p + c


def _client(sent: list, usage=None):
    """A client of both surfaces, metered by the real layer, that records what reaches it."""
    def create(**kw):
        sent.append(kw.get("model"))
        return types.SimpleNamespace(usage=usage, model=kw.get("model"), data=[],
                                     choices=[types.SimpleNamespace(finish_reason="stop")])
    return llm_usage.instrument(types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)),
        embeddings=types.SimpleNamespace(create=create)), "split_test")


# ── the refusal ──────────────────────────────────────────────────────────────

def test_a_ceiling_reached_by_chat_refuses_a_chat_call_and_lets_an_embedding_through_metered_apart():
    sent: list = []
    chat = _client(sent, usage=_Usage(1_000_000, 1_000_000))            # $1.40 a call
    for _ in range(8):
        chat.chat.completions.create(model="gpt-5.6-luna", messages=[])
    assert llm_usage.spend_today_usd() == pytest.approx(11.20)
    with pytest.raises(llm_usage.LLMCostCeilingReached) as refused:
        chat.chat.completions.create(model="gpt-5.6-luna", messages=[])
    assert refused.value.chat_only is True
    assert len(sent) == 8, "the ninth chat call was refused before it was sent"
    assert llm_usage.calls_allowed() is False
    assert llm_usage.calls_allowed(embedding=True) is True

    # The embedding goes through, whatever its model, is metered, and is never charged against
    # the ceiling: the chat spend stays where it was.
    emb = _client(sent, usage=_Usage(10_000_000, 0))                     # $0.20 a call
    with llm_usage.ceiling_scope() as scope:
        emb.embeddings.create(model="text-embedding-3-small", input=["a", "b"])
        emb.embeddings.create(model="some-custom-encoder", input=["c"])  # the surface decides
    assert sent[-2:] == ["text-embedding-3-small", "some-custom-encoder"]
    assert scope.refused_at is None, "an embedding let through is no refusal of the work"
    assert llm_usage.spend_today_usd() == pytest.approx(11.20)
    assert llm_usage.embedding_spend_today_usd() == pytest.approx(
        0.20 + llm_usage.cost_usd("some-custom-encoder", 10_000_000, 0, 10_000_000))
    llm_usage.check_allowed("embed", embedding=True)                    # must not raise

    # The async client (the assistant) too: its embedding goes, its chat is refused.
    async def _create(**kw):
        sent.append(("async", kw.get("model")))
        return types.SimpleNamespace(usage=None, model=kw.get("model"), data=[])
    a = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_create)),
                              embeddings=types.SimpleNamespace(create=_create))
    llm_usage.instrument_async(a, "assistant")
    asyncio.run(a.embeddings.create(model="text-embedding-3-small", input="q"))
    with pytest.raises(llm_usage.LLMCostCeilingReached):
        asyncio.run(a.chat.completions.create(model="gpt-5.6-luna", messages=[]))
    assert sent[-1] == ("async", "text-embedding-3-small")


def test_embedding_spend_alone_never_trips_the_ceiling():
    sent: list = []
    emb = _client(sent, usage=_Usage(2_500_000_000, 0))                 # $50 of embeddings
    emb.embeddings.create(model="text-embedding-3-small", input=["x"])
    assert llm_usage.embedding_spend_today_usd() == pytest.approx(50.0)
    assert llm_usage.spend_today_usd() == 0.0
    assert llm_usage.calls_allowed() is True
    llm_usage.check_allowed("pico")                                     # a chat call: not refused
    chat = _client(sent, usage=None)
    chat.chat.completions.create(model="gpt-5.6-luna", messages=[])
    assert sent[-1] == "gpt-5.6-luna"


def test_the_token_budget_counts_and_refuses_the_chat_calls_only(monkeypatch):
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "1000")
    monkeypatch.setattr(llm_usage, "spend_today", lambda force=False: 1000)
    with pytest.raises(llm_usage.LLMTokenBudgetReached) as refused:
        llm_usage.check_allowed("pico")
    assert refused.value.chat_only is True and "1000/1000 tokens" in str(refused.value)
    assert not isinstance(refused.value, llm_usage.LLMCostCeilingReached)
    llm_usage.check_allowed("embed", embedding=True)                    # must not raise
    assert llm_usage.calls_allowed(embedding=True) is True and llm_usage.calls_allowed() is False
    assert "chat" in llm_usage.daily_token_budget.__doc__


def test_a_row_is_an_embedding_by_its_surface_and_a_chat_row_counts_whatever_model():
    E = llm_usage.is_embedding_usage
    assert E("pipeline_embed:embeddings", "text-embedding-3-small")
    assert E("pipeline_embed:embeddings", "some-custom-encoder"), "the surface decides"
    assert not E("pico:chat", "gpt-5.6-luna")
    assert not E("odd:chat", "text-embedding-3-small"), "a chat call counts whatever model answered"
    assert E("legacy_row", "text-embedding-3-small"), "a row with no surface: by its model"
    assert not E("legacy_row", "gpt-4.1") and not E(None, None)
    # A purpose too long for the column keeps the suffix that says which ceiling counts it.
    long = "x" * 300
    for suffix in (":chat", ":embeddings"):
        kept = llm_usage._stored_purpose(long + suffix)
        assert len(kept) == llm_usage._PURPOSE_MAX_CHARS and kept.endswith(suffix)
    assert llm_usage._stored_purpose("short:chat") == "short:chat"
    assert llm_usage.CHAT_ROLES == ("bulk", "write", "chat")
    assert set(llm_usage.CHAT_ROLES) | {llm_usage.EMBEDDING_ROLE} == set(llm_usage._MODEL_ROLES)


# ── the brake and the switch are not ceilings ────────────────────────────────

def test_the_brake_still_refuses_an_embedding_and_pauses_every_role(monkeypatch):
    from api import core as C
    sent: list = []
    client = _client(sent)
    monkeypatch.setenv("OPENAI_PAUSED", "1")
    assert llm_usage.openai_paused() is True
    with pytest.raises(llm_usage.LLMAdminPaused) as braked:
        client.embeddings.create(model="text-embedding-3-small", input="x")
    assert sent == [] and braked.value.chat_only is False
    assert llm_usage.calls_allowed(embedding=True) is False
    watch = llm_usage.ProviderWatch(cooldown=lambda: C._openai_pause_reason("embedding"), embedding=True)
    assert watch.preflight("pipeline_embed") and llm_usage.ADMIN_PAUSE_MARKER in watch.reason
    # The application's pause after it is the common one: the embedding role reads it too.
    C._pause_after_llm_error(braked.value, role="embedding")
    assert llm_usage.ADMIN_PAUSE_MARKER in (C._openai_pause_reason("embedding") or "")
    assert llm_usage.ADMIN_PAUSE_MARKER in (C._openai_pause_reason("bulk") or "")
    monkeypatch.delenv("OPENAI_PAUSED")
    C.lift_openai_pause(llm_usage.is_admin_pause_reason)
    # The master switch, a configuration refusal, keeps its rule: every call, embeddings included.
    monkeypatch.setenv("OPENAI_ENABLED", "0")
    with pytest.raises(llm_usage.LLMCallBlocked) as off:
        client.embeddings.create(model="text-embedding-3-small", input="x")
    assert "OPENAI_ENABLED=0" in str(off.value) and sent == []


# ── the pause after a refusal by the ceiling ─────────────────────────────────

def test_the_ceiling_pause_holds_the_chat_roles_until_the_reset_and_leaves_the_embedding_free(monkeypatch):
    from api import core as C
    from api import relevance as R
    from api import schema_boot as SB
    midnight = time.time() + 3 * 3600
    monkeypatch.setattr(llm_usage, "budget_resets_at",
                        lambda now=None: datetime.fromtimestamp(midnight, timezone.utc))
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.5)
    refusal = llm_usage.LLMCostCeilingReached(TEN, resumes_at=midnight)
    # Met by a chat pass, or reported by an embedding writer: the chat roles, never the embedding.
    C._pause_after_llm_error(refusal, role="embedding")
    assert not C._openai_in_cooldown(), "no common pause: it held the embedding writers too"
    pauses = C._openai_role_pauses()
    assert set(pauses) == set(llm_usage.CHAT_ROLES)
    for role in llm_usage.CHAT_ROLES:
        until, why = pauses[role]
        assert midnight <= until < midnight + 2 and llm_usage.COST_CEILING_MARKER in why
        assert llm_usage.COST_CEILING_MARKER in C._openai_pause_reason(role)
    assert C._openai_pause_reason("embedding") is None
    assert R._embedding_pause_left_s() == 0
    # The watches read it so: a chat pass stops, the embed step goes on, its preflight too.
    chat_watch = llm_usage.ProviderWatch(cooldown=C._openai_pause_reason)
    assert chat_watch.stopped() and llm_usage.hold_kind(chat_watch.reason) == "ceiling"
    emb_watch = llm_usage.ProviderWatch(cooldown=lambda: C._openai_pause_reason("embedding"), embedding=True)
    assert not emb_watch.preflight("pipeline_embed") and not emb_watch.stopped() and emb_watch.reason is None
    # The worker's record names the PICO's pause, and its embedding phase reads its own role.
    summary = C.openai_pause_summary(SB._WORKER_ROLES)
    assert summary.startswith("bulk: ") and "embedding:" not in summary
    # Never shortened: a short refusal after it leaves the deadline at midnight.
    C._pause_after_llm_error(llm_usage.LLMTokenBudgetReached("daily LLM budget reached (1/1 tokens today)"))
    assert C._openai_role_pauses()["bulk"][0] >= midnight
    # A configuration refusal of the embedding model keeps its own pause, apart.
    C._pause_openai_role("embedding", 60, "calls refused by the provider (configuration): 404 model")
    # The panel's raise lifts the ceiling's pause on every chat role, and nothing else.
    assert C.lift_openai_pause(llm_usage.is_cost_ceiling_reason) is True
    assert all(C._openai_pause_reason(r) is None for r in llm_usage.CHAT_ROLES)
    assert "404 model" in C._openai_pause_reason("embedding")
    assert C.lift_openai_pause(llm_usage.is_cost_ceiling_reason) is False, "nothing left to lift"


def test_a_token_budget_refusal_pauses_the_chat_roles_shortly_and_not_the_embedding():
    from api import core as C
    before = time.time()
    C._pause_after_llm_error(llm_usage.LLMTokenBudgetReached("daily LLM budget reached (5/5 tokens today)"))
    assert not C._openai_in_cooldown()
    for role in llm_usage.CHAT_ROLES:
        until, why = C._openai_role_pauses()[role]
        assert until <= before + C.OPENAI_SHORT_COOLDOWN_S + 5 and "budget" in why
    assert C._openai_pause_reason("embedding") is None
    # A bare refusal here that is no ceiling (the master switch) still pauses every role.
    C._pause_after_llm_error(llm_usage.LLMCallBlocked("OpenAI calls are disabled (OPENAI_ENABLED=0)"))
    assert C._openai_in_cooldown() and C._openai_pause_reason("embedding")


def test_the_pause_and_the_ceiling_say_the_rule_in_the_code():
    import inspect

    from api import core as C
    from api import pipeline as P
    src = inspect.getsource(C._pause_after_llm_error)
    assert "chat_only" in src and "CHAT_ROLES" in src
    step = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert 'cooldown=lambda: _openai_pause_reason("embedding"), embedding=True' in step, \
        "the pipeline's embed step asks as an embedding"
    assert 'embedding = kind == "embeddings"' in inspect.getsource(llm_usage._wrap)
    effect = runtime_settings.SETTINGS["LLM_DAILY_COST_BUDGET_USD"].effect
    assert "chat" in effect and "embeddings are neither counted nor refused" in effect


# ── the table: the split, the token budget and the report ────────────────────

@pytest.fixture()
def usage_table(db_conn, monkeypatch):
    import main
    llm_usage.configure(main.engine)
    monkeypatch.setattr(runtime_settings, "overrides", lambda: {})
    with db_conn.cursor() as cur:
        for ddl in llm_usage.DDL:
            cur.execute(ddl)
        cur.execute("DELETE FROM llm_usage")
    monkeypatch.setattr(llm_usage, "_engine", main.engine)
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM llm_usage")


def _row(cur, purpose, model, prompt, completion, ts=None):
    cur.execute("INSERT INTO llm_usage (ts, purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                "VALUES (COALESCE(%s, now()), %s, %s, %s, %s, %s)",
                (ts, purpose, model, prompt, completion, prompt + completion))


def test_the_table_splits_the_day_and_embeddings_alone_never_trip_the_ceiling(usage_table):
    start = llm_usage.budget_day_start().astimezone(timezone.utc)
    with usage_table.cursor() as cur:
        for _ in range(5):                                       # $50: the column is an INTEGER
            _row(cur, "pipeline_embed:embeddings", "text-embedding-3-small", 500_000_000, 0)
        _row(cur, "legacy_embed", "text-embedding-3-small", 500_000_000, 0)                  # $10, by its model
        _row(cur, "pico:chat", "gpt-5.6-luna", 1_000_000, 1_000_000)                          # $1.40
        _row(cur, "odd:chat", "text-embedding-3-small", 1_000_000, 0)                         # $0.02, a chat call
        _row(cur, "old:chat", "gpt-4.1", 1_000_000, 1_000_000, start - timedelta(minutes=1))  # yesterday
    assert llm_usage.spend_today_usd(force=True) == pytest.approx(1.42)
    assert llm_usage.embedding_spend_today_usd() == pytest.approx(60.0)
    assert llm_usage.calls_allowed() is True, "sixty dollars of embeddings, and the ceiling is far"
    llm_usage.check_allowed("pico")
    # The SQL predicate and the Python one agree, row by row.
    import main
    from sqlalchemy import text
    with main.engine.connect() as c:
        rows = c.execute(text(f"SELECT purpose, model, {llm_usage.embedding_row_sql()} FROM llm_usage"),
                         dict(llm_usage.EMBEDDING_ROW_PARAMS)).all()
    assert len(rows) == 9
    for purpose, model, is_emb in rows:
        assert bool(is_emb) == llm_usage.is_embedding_usage(purpose, model), (purpose, model)
    # A recorded embedding goes to its own figure at once; a recorded chat call to the ceiling's.
    llm_usage.record("split_test:embeddings", "text-embedding-3-small", _Usage(50_000_000, 0))
    assert llm_usage.embedding_spend_today_usd() == pytest.approx(61.0)
    assert llm_usage.spend_today_usd() == pytest.approx(1.42)
    llm_usage.record("split_test:chat", "gpt-4.1-mini", _Usage(1_000_000, 0))
    assert llm_usage.spend_today_usd() == pytest.approx(1.82)
    assert llm_usage.spend_today_usd(force=True) == pytest.approx(1.82)


def test_the_token_budget_reads_the_chat_tokens_from_the_table(usage_table, monkeypatch):
    with usage_table.cursor() as cur:
        _row(cur, "pico:chat", "gpt-5.6-luna", 400, 200)
        _row(cur, "pipeline_embed:embeddings", "text-embedding-3-small", 50_000, 0)
    assert llm_usage.spend_today(force=True) == 600
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "1000")
    llm_usage.check_allowed("pico")                                      # 600 of 1000: allowed
    # A recorded embedding adds nothing to the budget's figure, a chat call does.
    llm_usage.record("split_test:embeddings", "text-embedding-3-small", _Usage(10_000, 0))
    assert llm_usage.spend_today() == 600
    llm_usage.record("split_test:chat", "gpt-5.6-luna", _Usage(300, 100))
    assert llm_usage.spend_today() == 1000
    with pytest.raises(llm_usage.LLMTokenBudgetReached):
        llm_usage.check_allowed("pico")
    llm_usage.check_allowed("embed", embedding=True)


def test_get_llm_usage_keeps_its_fields_and_adds_the_split(usage_table):
    from fastapi.testclient import TestClient
    import main
    with usage_table.cursor() as cur:
        _row(cur, "pico:chat", "gpt-5.6-luna", 500_000, 100_000)                             # $0.22
        _row(cur, "pipeline_embed:embeddings", "text-embedding-3-small", 25_000_000, 0)      # $0.50
    body = TestClient(main.app).get("/llm-usage", headers=WRITE_HEADERS).json()
    for key in ("hours", "enabled", "daily_token_budget", "tokens_today", "total_tokens", "total_calls",
                "by_purpose", "daily_cost_budget_usd", "cost_today_usd", "budget_timezone",
                "budget_resets_at", "total_estimated_usd"):
        assert key in body, f"an existing key is gone: {key}"
    assert body["cost_today_usd"] == pytest.approx(0.22), "the figure the ceiling compares: the chat spend"
    assert body["chat_cost_today_usd"] == pytest.approx(0.22)
    assert body["embedding_cost_today_usd"] == pytest.approx(0.50)
    assert body["total_estimated_usd"] == pytest.approx(0.72), "the rows still say every call"
    assert body["tokens_today"] == 600_000, "the token budget's figure: the chat calls'"
