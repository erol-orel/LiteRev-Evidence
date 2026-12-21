"""Nothing paid without its cost first (delivery 2, 13 November 2026).

Of the eighteen buttons that call a model on a scenario's page, one said a price before it
ran. `GET /costs/per-call` (api/costs.py) gives the price of one call of each kind, and the
interface multiplies it by the calls a button makes (frontend/src/components/CostHint.tsx):

- measured: the average prompt and answer of that kind's calls over 30 days, on the model the
  role answers with now, priced from the ceiling's table (`llm_usage.cost_usd`);
- typical: with fewer than 20 such calls, a typical call of that kind, priced the same way;
- a call on another model (before a provider switch) is not averaged in; the answer is kept
  10 minutes, and asked again at once when the models in force change;
- a user key reads it (a route of its own, `_USER_ROUTES`); it calls no model;
- every kind the server prices is a kind the interface knows, and the other way round.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")

from fastapi.testclient import TestClient

import llm_usage as LU
import main
from api import core as C
from api import costs as K
from conftest import WRITE_HEADERS as KEY

ROOT = Path(__file__).resolve().parents[1]


def _rows(db_conn, purpose: str, model: str, n: int, prompt: int, completion: int):
    with db_conn.cursor() as cur:
        for _ in range(n):
            cur.execute("INSERT INTO llm_usage (purpose, model, prompt_tokens, completion_tokens, total_tokens) "
                        "VALUES (%s, %s, %s, %s, %s)", (purpose, model, prompt, completion, prompt + completion))


@pytest.fixture
def fresh():
    K.forget_call_prices()
    yield TestClient(main.app)
    K.forget_call_prices()


def test_a_kind_called_often_is_priced_from_what_its_calls_cost(db_conn, fresh):
    bulk, write = LU.model_for("bulk"), LU.model_for("write")
    _rows(db_conn, "extraction:chat", bulk, 25, 10000, 1000)
    # The same purpose on another model: a provider switched since, not averaged in.
    _rows(db_conn, "extraction:chat", "some-old-model", 40, 90000, 9000)
    # Too few to measure: the typical call.
    _rows(db_conn, "evidence_brief:chat", write, 5, 1000, 100)
    r = fresh.get("/costs/per-call", headers=KEY)
    assert r.status_code == 200, r.text
    kinds = r.json()["kinds"]
    ex = kinds["extraction"]
    assert ex["basis"] == "measured" and ex["calls_measured"] == 25 and ex["model"] == bulk
    # A pass over the articles goes at Flex (the panel's default): priced at the Flex rate.
    assert ex["flex"] is True
    assert ex["usd"] == pytest.approx(LU.cost_usd(bulk + LU.FLEX_SUFFIX, 10000, 1000), rel=1e-4)
    br = kinds["brief"]
    assert br["basis"] == "typical" and br["calls_measured"] == 5
    p, c = K.CALL_KINDS["brief"]["typical"]
    assert br["usd"] == pytest.approx(LU.cost_usd(write, p, c), rel=1e-4)
    # Every kind has a price, on the role's model.
    assert set(kinds) == set(K.CALL_KINDS)
    for kind, v in kinds.items():
        assert v["model"] == LU.model_for(K.CALL_KINDS[kind]["role"]), kind
        assert v["usd"] is None or v["usd"] > 0, kind


def test_two_purposes_of_one_kind_are_averaged_by_their_calls(db_conn, fresh):
    bulk = LU.model_for("bulk")
    _rows(db_conn, "_build_clusters_payload:chat", bulk, 30, 1000, 200)
    _rows(db_conn, "_summarize_clusters_in_lang:chat", bulk, 10, 2000, 400)
    v = fresh.get("/costs/per-call", headers=KEY).json()["kinds"]["cluster_summary"]
    assert v["basis"] == "measured" and v["calls_measured"] == 40
    assert v["usd"] == pytest.approx(LU.cost_usd(bulk, 1250, 250), rel=1e-3)


def test_the_calls_served_at_flex_are_counted_and_priced_at_the_flex_rate(db_conn, fresh, monkeypatch):
    """Every pass over the articles records its calls as `<model>@flex` (llm_usage.billed_model):
    they are the calls of that kind, and they cost half (audit, December 2026)."""
    bulk = LU.model_for("bulk")
    _rows(db_conn, "extraction:chat", bulk + LU.FLEX_SUFFIX, 30, 10000, 1000)
    _rows(db_conn, "pico_batch:chat", bulk + LU.FLEX_SUFFIX, 25, 2000, 200)
    kinds = fresh.get("/costs/per-call", headers=KEY).json()["kinds"]
    ex = kinds["extraction"]
    assert ex["basis"] == "measured" and ex["calls_measured"] == 30 and ex["flex"] is True
    assert ex["usd"] == pytest.approx(LU.cost_usd(bulk, 10000, 1000) * LU.FLEX_PRICE_FACTOR, rel=1e-3)
    assert kinds["pico"]["basis"] == "measured", "the enrichment's PICO is metered as pico_batch"
    # A kind nobody waits on is never priced at Flex, the brief stays at the standard card.
    assert kinds["brief"]["flex"] is False
    # The panel's switch off: the same calls are priced at the standard card.
    monkeypatch.setattr(LU, "flex_background", lambda: False)
    ex = fresh.get("/costs/per-call", headers=KEY).json()["kinds"]["extraction"]
    assert ex["flex"] is False and ex["calls_measured"] == 30
    assert ex["usd"] == pytest.approx(LU.cost_usd(bulk, 10000, 1000), rel=1e-3)


def test_the_answer_is_kept_and_asked_again_when_the_models_change(db_conn, fresh, monkeypatch):
    first = fresh.get("/costs/per-call", headers=KEY).json()
    bulk = LU.model_for("bulk")
    _rows(db_conn, "extraction:chat", bulk, 25, 10000, 1000)
    # Kept: the rows written since are not read yet.
    assert fresh.get("/costs/per-call", headers=KEY).json() == first
    # Another model in force (the provider switched from the admin panel): measured again.
    real = LU.model_for
    monkeypatch.setattr(LU, "model_for", lambda role: "gpt-5.6-luna-next" if role == "write" else real(role))
    again = fresh.get("/costs/per-call", headers=KEY).json()
    assert again["kinds"]["brief"]["model"] == "gpt-5.6-luna-next"
    assert again["kinds"]["extraction"]["basis"] == "measured"


def test_a_user_key_reads_it():
    assert any(m == "GET" and rx.match("/costs/per-call") for m, rx in C._USER_ROUTES)


def test_every_kind_the_server_prices_is_one_the_interface_knows():
    src = (ROOT / "frontend" / "src" / "lib" / "api.ts").read_text(encoding="utf-8")
    m = re.search(r"export type CallKind\s*=([^;]+);", src)
    assert m, "CallKind is not in frontend/src/lib/api.ts"
    front = set(re.findall(r'"([a-z_]+)"', m.group(1)))
    assert front == set(K.CALL_KINDS)
    # And every kind the interface asks for is priced.
    used = set()
    for path in (ROOT / "frontend" / "src").rglob("*.tsx"):
        if path.name.endswith(".test.tsx"):
            continue
        text = path.read_text(encoding="utf-8")
        used |= set(re.findall(r'<CostHint kind="([a-z_]+)"', text))
        used |= set(re.findall(r'\{ kind: "([a-z_]+)", calls:', text))
    assert used and used <= set(K.CALL_KINDS), used - set(K.CALL_KINDS)
