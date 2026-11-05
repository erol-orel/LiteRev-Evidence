"""A day of OpenAI chat calls costs ten dollars at most, then every chat call waits for midnight
in Geneva.

The owner's decision of 29 October 2026, after a day that cost five times the weekly average:
a ceiling of 10 US dollars a day on every OpenAI call, after which calls pause until the next
day. The same day's second decision took the embeddings out of it ("no limits/ceiling for the
embeddings, only for the other usages of LLMs"): the ceiling counts and refuses the chat calls
only, and its pause holds the chat roles only (tests/test_embeddings_are_never_stopped_by_the_ceiling.py). The token budget that already existed counted tokens, and a token of gpt-4.1 output costs
forty times a token of gpt-5.6-luna input, so it was a ceiling on nothing anyone pays.

What these tests pin: the price of a set of rows by model, the Geneva day (not the UTC one),
the refusal and its words, the token budget still working beside it, an unknown model priced at
the dearest chat price, the figures GET /llm-usage reports, the spend raised in process after
every call, the pause that follows a refusal (until midnight, not a minute at a time), and that
every metered surface asks first.
"""
import asyncio
import logging
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

import llm_usage
from conftest import WRITE_HEADERS

TEN = "daily LLM cost budget reached ($10.00 of $10.00 today); calls resume at midnight Geneva time"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """The real defaults (ten dollars, Geneva, the default prices), no engine, nothing spent."""
    for var in ("OPENAI_ENABLED", "LLM_DAILY_TOKEN_BUDGET", "LLM_USAGE_LOGGING",
                "LLM_DAILY_COST_BUDGET_USD", "LLM_PRICES_JSON", "LLM_BUDGET_TIMEZONE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(llm_usage, "_engine", None)

    def _reset():
        with llm_usage._spend_lock:
            llm_usage._spend_cache.update(day=None, tokens=0, checked_at=0.0)
        with llm_usage._cost_lock:
            llm_usage._cost_cache.update(day=None, usd=0.0, checked_at=0.0, unrecorded=0.0,
                                         emb_usd=0.0, emb_unrecorded=0.0)
            llm_usage._ceiling_refusals.update(day=None)
        with llm_usage._warned_lock:
            llm_usage._warned.clear()
    _reset()
    yield
    _reset()


class _Usage:
    def __init__(self, p=0, c=0):
        self.prompt_tokens, self.completion_tokens, self.total_tokens = p, c, p + c


def _client(create):
    completions = types.SimpleNamespace(create=create)
    c = types.SimpleNamespace(chat=types.SimpleNamespace(completions=completions),
                              embeddings=types.SimpleNamespace(create=create))
    return llm_usage.instrument(c, "ceiling_test")


# ── the price of a day ───────────────────────────────────────────────────────

def test_the_cost_of_a_set_of_rows_is_their_tokens_at_the_price_of_their_model():
    rows = [
        ("gpt-5.6-luna", 1_000_000, 1_000_000, 2_000_000),        # 0.20 + 1.20
        ("text-embedding-3-small", 1_000_000, 0, 1_000_000),      # 0.02
        ("gpt-4.1-mini-2025-04-14", 500_000, 250_000, 750_000),   # a dated snapshot: 0.20 + 0.40
        {"model": "gpt-4.1", "prompt_tokens": 100_000, "completion_tokens": 10_000,
         "total_tokens": 110_000},                                 # 0.20 + 0.08
        ("gpt-4o-mini", 2_000_000, 1_000_000),                     # 0.30 + 0.60, no total
    ]
    assert llm_usage.cost_of_rows(rows) == pytest.approx(1.40 + 0.02 + 0.60 + 0.28 + 0.90)
    # The table the owner gave, per million tokens, input then output.
    assert llm_usage.DEFAULT_PRICES_USD_PER_MTOK == {
        "gpt-5.6-luna": (0.20, 1.20), "text-embedding-3-small": (0.02, 0.0),
        "gpt-4.1-mini": (0.40, 1.60), "gpt-4.1": (2.00, 8.00), "gpt-4o-mini": (0.15, 0.60)}
    # Tokens a usage reports beyond its prompt and completion are charged at the output price.
    assert llm_usage.cost_usd("gpt-5.6-luna", 0, 0, 1_000_000) == pytest.approx(1.20)


def test_an_unknown_model_is_priced_at_the_dearest_chat_price_with_one_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="llm-usage"):
        first = llm_usage.cost_usd("gpt-9-ultra", 1_000_000, 1_000_000)
        second = llm_usage.cost_usd("gpt-9-ultra", 1_000_000, 1_000_000)
    assert first == second == pytest.approx(2.00 + 8.00), "gpt-4.1 is the dearest chat model"
    warnings = [r for r in caplog.records if "gpt-9-ultra" in r.getMessage()]
    assert len(warnings) == 1, "one warning per model, not one per call"
    # Close names are not the model: a "pro" variant is not priced as the cheap one, and an
    # embedding model is not the dearest chat price's excuse to read as free.
    assert llm_usage.price_of("gpt-5.6-luna-pro") == (2.00, 8.00)
    assert llm_usage.price_of("openai/gpt-5.6-luna") == (0.20, 1.20)


def test_the_prices_can_be_overridden_and_a_bad_entry_is_ignored(monkeypatch):
    monkeypatch.setenv("LLM_PRICES_JSON",
                       '{"gpt-5.6-luna": [0.5, 2], "gpt-7": [3, 12], "broken": "cheap"}')
    assert llm_usage.price_of("gpt-5.6-luna") == (0.5, 2.0)
    assert llm_usage.price_of("gpt-7") == (3.0, 12.0)
    assert llm_usage.price_of("gpt-4.1") == (2.0, 8.0), "the defaults stay under the overrides"
    # The dearest chat price now comes from the override, and "broken" is unpriced.
    assert llm_usage.price_of("broken") == (3.0, 12.0)
    monkeypatch.setenv("LLM_PRICES_JSON", "not json")
    assert llm_usage.price_of("gpt-5.6-luna") == (0.20, 1.20)


# ── the Geneva day ───────────────────────────────────────────────────────────

def test_the_day_starts_at_midnight_in_geneva_not_in_greenwich():
    winter = datetime(2026, 1, 15, 23, 30, tzinfo=timezone.utc)      # 00:30 on the 16th in Geneva
    assert llm_usage.budget_day(winter).isoformat() == "2026-01-16"
    assert llm_usage.budget_day(datetime(2026, 1, 15, 22, 30, tzinfo=timezone.utc)).isoformat() == "2026-01-15"
    start = llm_usage.budget_day_start(winter)
    assert start.isoformat() == "2026-01-16T00:00:00+01:00"
    assert start.astimezone(timezone.utc) == datetime(2026, 1, 15, 23, 0, tzinfo=timezone.utc)
    assert llm_usage.budget_resets_at(winter).isoformat() == "2026-01-17T00:00:00+01:00"
    # Summer time: Geneva is two hours ahead, and the night the clocks go back is still a day.
    summer = datetime(2026, 7, 1, 22, 30, tzinfo=timezone.utc)
    assert llm_usage.budget_day(summer).isoformat() == "2026-07-02"
    assert llm_usage.budget_resets_at(datetime(2026, 10, 24, 12, tzinfo=timezone.utc)).isoformat() \
        == "2026-10-25T00:00:00+02:00"
    assert llm_usage.budget_resets_at(datetime(2026, 10, 25, 12, tzinfo=timezone.utc)).isoformat() \
        == "2026-10-26T00:00:00+01:00"
    # A naive instant is UTC.
    assert llm_usage.budget_day(datetime(2026, 1, 15, 23, 30)).isoformat() == "2026-01-16"


def test_the_budget_zone_can_be_overridden_and_a_bad_one_is_geneva(monkeypatch):
    monkeypatch.setenv("LLM_BUDGET_TIMEZONE", "UTC")
    assert llm_usage.budget_day(datetime(2026, 1, 15, 23, 30, tzinfo=timezone.utc)).isoformat() == "2026-01-15"
    assert "midnight UTC time" in llm_usage.cost_ceiling_message(10, 10)
    monkeypatch.setenv("LLM_BUDGET_TIMEZONE", "Mars/Olympus")
    assert llm_usage.budget_day(datetime(2026, 1, 15, 23, 30, tzinfo=timezone.utc)).isoformat() == "2026-01-16"


# ── the ceiling ──────────────────────────────────────────────────────────────

def test_the_ceiling_is_ten_dollars_and_a_bad_value_is_never_no_ceiling(monkeypatch):
    assert llm_usage.daily_cost_budget_usd() == 10.0
    for bad in ("lots", "-5", "nan", "inf", "ten"):
        monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", bad)
        assert llm_usage.daily_cost_budget_usd() == 10.0, bad
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "0")
    assert llm_usage.daily_cost_budget_usd() == 0.0, "0 is the explicit 'no ceiling'"
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", " 2.5 ")
    assert llm_usage.daily_cost_budget_usd() == 2.5


def test_the_ceiling_refuses_with_the_owners_words_and_says_when_calls_resume(monkeypatch):
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 9.99)
    llm_usage.check_allowed("pico")                           # still under
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.0)
    before = time.time()
    with llm_usage.ceiling_scope() as scope, pytest.raises(llm_usage.LLMCostCeilingReached) as e:
        llm_usage.check_allowed("pico")
    assert str(e.value) == TEN
    assert isinstance(e.value, llm_usage.LLMCallBlocked), "everything that reads a refusal still does"
    assert e.value.resumes_at == llm_usage.budget_resets_at().timestamp()
    assert e.value.resumes_at > before
    assert (e.value.spent, e.value.ceiling) == (10.0, 10.0)
    assert scope.refused_at is not None and scope.refused_at >= before, "the work of this thread hears it"
    assert llm_usage.current_ceiling_scope() is None, "and the scope closes with it"
    assert llm_usage.calls_allowed() is False
    # 0 lifts the ceiling, whatever the day cost.
    monkeypatch.setenv("LLM_DAILY_COST_BUDGET_USD", "0")
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 1000.0)
    llm_usage.check_allowed("pico")
    assert llm_usage.calls_allowed() is True


def _clock(monkeypatch, *instants):
    """`llm_usage`'s clock reads `instants` one after the other, then stays on the last."""
    ticks = list(instants)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return ticks.pop(0) if len(ticks) > 1 else ticks[0]
    monkeypatch.setattr(llm_usage, "datetime", _Clock)


def test_a_refusal_across_midnight_never_points_a_day_too_far(monkeypatch):
    """The reset used to be read after the spend: a midnight between the two readings gave the
    spend of the day that ended with the reset of the next one, 24 hours away, and the pause
    that follows held every background call, and the next-day relaunch, for a whole day."""
    with llm_usage._cost_lock:
        llm_usage._cost_cache.update(day="2026-01-15", usd=10.4, checked_at=time.time(), unrecorded=0.0)
    # 23:59:59.9 in Geneva, then 00:00:00.1: the new day has spent nothing, nothing is refused.
    _clock(monkeypatch, datetime(2026, 1, 15, 22, 59, 59, 900000, tzinfo=timezone.utc),
           datetime(2026, 1, 15, 23, 0, 0, 100000, tzinfo=timezone.utc))
    assert llm_usage._refusal("probe") is None
    # Both readings in the day that spent it: refused until ITS midnight.
    with llm_usage._cost_lock:
        llm_usage._cost_cache.update(day="2026-01-15", usd=10.4, checked_at=time.time(), unrecorded=0.0)
    _clock(monkeypatch, datetime(2026, 1, 15, 22, 59, 59, 800000, tzinfo=timezone.utc))
    refusal = llm_usage._refusal("probe")
    assert isinstance(refusal, llm_usage.LLMCostCeilingReached)
    assert refusal.resumes_at == datetime(2026, 1, 15, 23, 0, tzinfo=timezone.utc).timestamp()


def test_the_pause_never_outlasts_the_next_midnight_and_ends_after_it(monkeypatch):
    from api import core as C
    midnight = time.time() + 2 * 3600 + 0.4
    monkeypatch.setattr(llm_usage, "budget_resets_at",
                        lambda now=None: datetime.fromtimestamp(midnight, timezone.utc))
    try:
        # A refusal that names a reset a day too far is held to the next midnight seen from here.
        # The pause is the chat roles' (29 October 2026: the embeddings are outside the ceiling).
        C._pause_after_llm_error(llm_usage.LLMCostCeilingReached(TEN, resumes_at=midnight + 86400))
        for role in llm_usage.CHAT_ROLES:
            until = C._OPENAI_ROLE_PAUSE[role][0]
            assert midnight <= until < midnight + 2, "rounded up: the pause ends at midnight, never just before"
    finally:
        C._OPENAI_ROLE_PAUSE.clear()


# ── whose work the ceiling refused ───────────────────────────────────────────

def test_a_scope_hears_its_own_refusals_and_no_one_elses(monkeypatch):
    """A pipeline must know whether ITS paid steps were refused, not merely whether the process
    was refused something while it ran: its own thread, the workers of a client it created, and
    a watch it created stopped by the ceiling or by the pause after it. Nothing else."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.5)

    def _refused_elsewhere():
        try:
            llm_usage.check_allowed("bg")
        except llm_usage.LLMCallBlocked:
            pass

    with llm_usage.ceiling_scope() as scope:
        t = threading.Thread(target=_refused_elsewhere)
        t.start()
        t.join()
        stranger = _client(lambda **kw: None)
    assert scope.refused_at is None, "a refusal in another thread, with no scope, is not this work's"
    with pytest.raises(llm_usage.LLMCostCeilingReached):
        stranger.chat.completions.create(model="gpt-5.6-luna", messages=[])
    assert scope.refused_at is not None, "a client created in the scope reports to it from anywhere"

    with llm_usage.ceiling_scope() as pooled:
        client = _client(lambda **kw: None)

        def _work(_):
            # A chat call: the ceiling never refuses an embedding (29 October 2026).
            try:
                client.chat.completions.create(model="gpt-5.6-luna", messages=[])
            except llm_usage.LLMCallBlocked:
                return "transient"
        with ThreadPoolExecutor(max_workers=2) as ex:
            assert list(ex.map(_work, range(3))) == ["transient"] * 3
    assert pooled.refused_at is not None

    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 0.0)
    with llm_usage.ceiling_scope() as watched:
        other = llm_usage.ProviderWatch(cooldown=lambda: "calls refused: a refused key")
        ceiling = llm_usage.ProviderWatch(cooldown=lambda: f"calls refused: {TEN}")
    assert other.stopped() and watched.refused_at is None, "another pause is not the ceiling"
    t = threading.Thread(target=ceiling.stopped)
    t.start()
    t.join()
    assert watched.refused_at is not None and llm_usage.COST_CEILING_MARKER in watched.reason, \
        "a watch stopped by the pause after the ceiling tells the work that created it"
    assert llm_usage.current_ceiling_scope() is None


# ── a stream cut before its usage ────────────────────────────────────────────

class _Chunk:
    def __init__(self, text=None, usage=None):
        self.choices = [types.SimpleNamespace(delta=types.SimpleNamespace(content=text))] if text else []
        self.usage = usage


def test_a_stream_cut_before_its_usage_still_counts_against_the_ceiling(monkeypatch):
    """The assistant's answer arrives as a stream, and its usage only with the last chunk. A tab
    closed mid-answer left a row at zero: OpenAI bills the prompt it read (the RAG context, 10 to
    30 thousand tokens) and what it wrote, and the ceiling saw none of it. The row still says
    what was seen; the ceiling counts an estimate."""
    context = "x" * 30_000                                   # 10 000 tokens at three characters each
    messages = [{"role": "system", "content": context}, {"role": "user", "content": "why?"}]

    def _create(**kw):
        return iter([_Chunk("a" * 300), _Chunk("b" * 300), _Chunk(usage=_Usage(12_000, 400))])
    cl = _client(_create)
    chunks = iter(cl.chat.completions.create(model="gpt-5.6-luna", stream=True, messages=messages))
    next(chunks)
    chunks.close()                                           # the client went away after one chunk
    spent = llm_usage.spend_today_usd()
    expected = llm_usage.estimated_stream_cost_usd("gpt-5.6-luna", {"messages": messages}, 300)
    assert expected >= 10_000 * 0.20 / 1_000_000, "at least the prompt it read"
    assert spent == pytest.approx(expected)
    # A stream that ends with its usage is charged that, and nothing estimated.
    with llm_usage._cost_lock:
        llm_usage._cost_cache.update(day=None, usd=0.0, checked_at=0.0, unrecorded=0.0)
    for _ in cl.chat.completions.create(model="gpt-5.6-luna", stream=True, messages=messages):
        pass
    assert llm_usage.spend_today_usd() == pytest.approx(llm_usage.cost_usd("gpt-5.6-luna", 12_000, 400))


def test_an_async_stream_cut_before_its_usage_counts_too():
    async def _chunks():
        yield _Chunk("a" * 90)
        yield _Chunk(usage=_Usage(5_000, 30))

    async def _create(**kw):
        return _chunks()
    a = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_create)),
                              embeddings=types.SimpleNamespace(create=_create))
    llm_usage.instrument_async(a, "assistant")
    messages = [{"role": "user", "content": "y" * 3_000}]

    async def _read_one():
        stream = await a.chat.completions.create(model="gpt-5.6-luna", stream=True, messages=messages)
        agen = stream.__aiter__()
        await agen.__anext__()
        await agen.aclose()                                   # the client went away
    asyncio.run(_read_one())
    assert llm_usage.spend_today_usd() == pytest.approx(
        llm_usage.estimated_stream_cost_usd("gpt-5.6-luna", {"messages": messages}, 90))


def test_a_probe_is_not_a_refusal(monkeypatch):
    """The relaunch of paused pipelines asks whether calls are allowed every thirty seconds:
    that must not count as the ceiling refusing a call of a pipeline running meanwhile."""
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 11.0)
    with llm_usage.ceiling_scope() as scope:
        assert llm_usage.calls_allowed() is False
    assert scope.refused_at is None


def test_the_token_budget_still_works_beside_the_ceiling(monkeypatch):
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "1000")
    monkeypatch.setattr(llm_usage, "spend_today", lambda force=False: 1000)
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 0.01)
    with pytest.raises(llm_usage.LLMCallBlocked) as e:
        llm_usage.check_allowed("pico")
    assert not isinstance(e.value, llm_usage.LLMCostCeilingReached)
    assert "1000/1000 tokens" in str(e.value) and "pico" in str(e.value)


def test_every_metered_surface_asks_the_ceiling_before_sending(monkeypatch):
    """Chat, a stream and the async client (the assistant): the owner asked that calls pause, so
    all of them, and none reaches the API. The embeddings ask too, and are let through: the
    owner's second decision of 29 October 2026 took them out of the ceiling."""
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.5)
    sent = []
    cl = _client(lambda **kw: sent.append(kw))
    for call in (lambda: cl.chat.completions.create(model="gpt-5.6-luna", messages=[]),
                 lambda: cl.chat.completions.create(model="gpt-5.6-luna", stream=True, messages=[])):
        with pytest.raises(llm_usage.LLMCostCeilingReached):
            call()
    cl.embeddings.create(model="text-embedding-3-small", input="x")
    assert [kw["model"] for kw in sent] == ["text-embedding-3-small"], "only the embedding was sent"
    sent.clear()

    async def _create(**kw):
        sent.append(kw)
    a = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_create)),
                              embeddings=types.SimpleNamespace(create=_create))
    llm_usage.instrument_async(a, "assistant")
    with pytest.raises(llm_usage.LLMCostCeilingReached):
        asyncio.run(a.chat.completions.create(model="gpt-5.6-luna", stream=True, messages=[]))
    assert sent == []


# ── the figure behind the ceiling ────────────────────────────────────────────

def test_the_spend_is_raised_in_process_after_each_call(monkeypatch):
    """A burst of parallel calls must not run a minute ahead of the cached figure: each call
    adds its own cost at once. With no table (or logging off), it is kept apart and added to
    whatever the table says, so a refresh does not forget it."""
    calls = 0

    def _create(**kw):
        nonlocal calls
        calls += 1
        return types.SimpleNamespace(usage=_Usage(1_000_000, 1_000_000), model="gpt-5.6-luna")
    cl = _client(_create)
    for _ in range(7):
        cl.chat.completions.create(model="gpt-5.6-luna", messages=[])
    assert llm_usage.spend_today_usd() == pytest.approx(7 * 1.40)
    cl.chat.completions.create(model="gpt-5.6-luna", messages=[])      # $9.80: still under
    with pytest.raises(llm_usage.LLMCostCeilingReached):
        cl.chat.completions.create(model="gpt-5.6-luna", messages=[])  # $11.20: refused
    assert calls == 8, "the ninth call was refused before it was sent"
    assert llm_usage.spend_today_usd(force=True) == pytest.approx(11.20), "a refresh keeps what no row holds"


def test_an_unreadable_table_keeps_the_last_known_cost(monkeypatch):
    class _BrokenEngine:
        def connect(self):
            raise RuntimeError("no database")
    monkeypatch.setattr(llm_usage, "_engine", _BrokenEngine())
    with llm_usage._cost_lock:
        llm_usage._cost_cache.update(day=llm_usage.budget_day().isoformat(), usd=12.5,
                                     checked_at=0.0, unrecorded=0.0)
    assert llm_usage.spend_today_usd(force=True) == 12.5, "unknown spend is not zero spend"
    with pytest.raises(llm_usage.LLMCostCeilingReached):
        llm_usage.check_allowed()


# ── the database: the day's rows, by model, and the report ───────────────────

@pytest.fixture()
def usage_table(db_conn, monkeypatch):
    import main
    llm_usage.configure(main.engine)
    with db_conn.cursor() as cur:
        for ddl in llm_usage.DDL:
            cur.execute(ddl)
        cur.execute("DELETE FROM llm_usage WHERE purpose LIKE 'ceiling_test%'")
    monkeypatch.setattr(llm_usage, "_engine", main.engine)
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM llm_usage WHERE purpose LIKE 'ceiling_test%'")


def test_the_spend_of_the_geneva_day_is_read_from_the_table_by_model(usage_table, monkeypatch):
    start = llm_usage.budget_day_start().astimezone(timezone.utc)
    with usage_table.cursor() as cur:
        cur.execute("DELETE FROM llm_usage")
        cur.execute("INSERT INTO llm_usage (ts, purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                    "VALUES (%s, 'ceiling_test:chat', 'gpt-5.6-luna', 1000000, 1000000, 2000000)",
                    (start + timedelta(minutes=5),))
        cur.execute("INSERT INTO llm_usage (ts, purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                    "VALUES (%s, 'ceiling_test:embeddings', 'text-embedding-3-small', 1000000, 0, 1000000)",
                    (start + timedelta(minutes=6),))
        # One minute before midnight in Geneva: yesterday, whatever the UTC date says.
        cur.execute("INSERT INTO llm_usage (ts, purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                    "VALUES (%s, 'ceiling_test:chat', 'gpt-4.1', 1000000, 1000000, 2000000)",
                    (start - timedelta(minutes=1),))
    # The chat spend only: the embedding row is metered apart and never counts (29 October 2026).
    assert llm_usage.spend_today_usd(force=True) == pytest.approx(1.40)
    assert llm_usage.embedding_spend_today_usd() == pytest.approx(0.02)
    # A recorded call raises the cached figure at once, and the table agrees at the next read.
    llm_usage.record("ceiling_test:chat", "gpt-4.1-mini", _Usage(1_000_000, 0))
    assert llm_usage.spend_today_usd() == pytest.approx(1.80)
    assert llm_usage.spend_today_usd(force=True) == pytest.approx(1.80)


def test_the_report_says_what_the_day_cost_and_when_it_resets(usage_table):
    with usage_table.cursor() as cur:
        cur.execute("DELETE FROM llm_usage")
        cur.execute("INSERT INTO llm_usage (purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                    "VALUES ('ceiling_test:chat', 'gpt-5.6-luna', 500000, 100000, 600000)")
    out = llm_usage.summary(hours=24)
    for key in ("hours", "enabled", "daily_token_budget", "tokens_today", "total_tokens",
                "total_calls", "by_purpose"):
        assert key in out, f"an existing key is gone: {key}"
    assert out["daily_cost_budget_usd"] == 10.0
    assert out["cost_today_usd"] == pytest.approx(0.22)
    assert out["chat_cost_today_usd"] == pytest.approx(0.22) and out["embedding_cost_today_usd"] == 0.0
    assert out["budget_resets_at"] == llm_usage.budget_resets_at().isoformat()
    assert datetime.fromisoformat(out["budget_resets_at"]) > datetime.now(timezone.utc)
    row = next(r for r in out["by_purpose"] if r["purpose"] == "ceiling_test:chat")
    assert row["estimated_usd"] == pytest.approx(0.10 + 0.12)
    assert out["total_estimated_usd"] == pytest.approx(0.22)


def test_get_llm_usage_serves_the_cost_figures(usage_table):
    from fastapi.testclient import TestClient
    import main
    body = TestClient(main.app).get("/llm-usage", headers=WRITE_HEADERS).json()
    assert {"cost_today_usd", "daily_cost_budget_usd", "budget_resets_at",
            "chat_cost_today_usd", "embedding_cost_today_usd"} <= set(body)
    assert all("estimated_usd" in r for r in body["by_purpose"])


# ── after a refusal: the application pauses until midnight, and says why ─────

def test_a_ceiling_refusal_pauses_the_background_calls_until_midnight_not_a_minute(monkeypatch):
    """With a one-minute pause the background worker asked again every minute for hours: every
    call refused before it was sent, so nothing spent, but a warning a minute. It now stops once,
    with the reason, and resumes by itself at midnight.

    The pause was the COMMON one, which held the embedding writers too: since the owner's
    decision of 29 October 2026 it holds the chat roles only (bulk, write, chat), and the
    embedding role stays free."""
    from api import core as C
    resumes = time.time() + 3 * 3600
    # Midnight three hours from now, whatever the clock of the machine running this says.
    monkeypatch.setattr(llm_usage, "budget_resets_at",
                        lambda now=None: datetime.fromtimestamp(resumes, timezone.utc))
    C._pause_after_llm_error(llm_usage.LLMCostCeilingReached(TEN, resumes_at=resumes))
    assert not C._openai_in_cooldown(), "no common pause: the embeddings are outside the ceiling"
    for role in llm_usage.CHAT_ROLES:
        assert abs(C._OPENAI_ROLE_PAUSE[role][0] - resumes) < 5
        assert llm_usage.COST_CEILING_MARKER in C._openai_pause_reason(role)
    assert C._openai_pause_reason("embedding") is None
    watch = llm_usage.ProviderWatch(cooldown=C._openai_pause_reason)
    assert watch.stopped() and llm_usage.COST_CEILING_MARKER in watch.reason
    # A refusal of the master switch keeps its one-minute common pause; the token budget's, a
    # ceiling too, its one minute on the chat roles.
    C._OPENAI_ROLE_PAUSE.clear()
    before = time.time()
    C._pause_after_llm_error(llm_usage.LLMCallBlocked("OpenAI calls are disabled (OPENAI_ENABLED=0)"))
    assert C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] <= before + C.OPENAI_SHORT_COOLDOWN_S + 5
    C._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    C._OPENAI_COOLDOWN_REASON[0] = (0.0, None)
    C._pause_after_llm_error(llm_usage.LLMTokenBudgetReached("daily LLM budget reached (9/9 tokens today)"))
    assert not C._openai_in_cooldown()
    assert C._OPENAI_ROLE_PAUSE["bulk"][0] <= before + C.OPENAI_SHORT_COOLDOWN_S + 5


def test_a_refused_call_is_never_charged_to_an_article_and_stops_a_job_at_once(monkeypatch):
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 10.0)
    refusal = llm_usage.LLMCostCeilingReached(TEN, resumes_at=time.time() + 60)
    assert llm_usage.is_transient_llm_error(refusal)
    watch = llm_usage.ProviderWatch()
    assert watch.preflight("pico") and watch.reason == f"calls refused: {TEN}"
    late = llm_usage.ProviderWatch()
    late.failure(refusal)
    assert late.stopped() and TEN in late.reason


def test_the_assistant_reads_the_ceiling_as_its_budget():
    from api import assistant as A
    assert A._error_payload(llm_usage.LLMCostCeilingReached(TEN)) == {"error": "budget_exhausted"}
