"""A search whose semantic scoring produced no score says WHY, from what the pass knows.

The status of such a search (`unranked`) carried one reason whatever had happened: "le
scoring sémantique n'a produit aucun score (clé OpenAI indisponible ?)". On 28 October
2026 the key was fine: the daily OpenAI cost ceiling (#419) was refusing the embeddings,
and the page sent people to check a key instead of saying that calls resume at midnight in
Geneva.

`api.relevance.empty_scoring_reason` names the cause from the pass's report, the number of
articles that have an abstract to score, the key, and the pause in force on the embedding
calls, in this order:

    nothing_to_embed   no article has an abstract to compare with the question
    no_openai_key      OPENAI_API_KEY is not set
    cost_ceiling       the daily ceiling refused the calls: its figures, and `resumes_at`,
                       the next midnight in Geneva
    openai_paused      another pause (a refused key or model, the quota breaker, the master
                       switch), with its reason (`core._openai_pause_reason`)
    no_scores          no known fact names it: the pass's error when it has one

There is no admin brake on this base: the ceiling and the pauses are the refusals there are.
The interface translates each code (frontend/src/lib/unranked.ts).
"""
import inspect
import time

import pytest

pytest.importorskip("fastapi")

import llm_usage  # noqa: E402
from api import core  # noqa: E402
from api import pipeline as P  # noqa: E402
from api import relevance as R  # noqa: E402

KEY = "sk-test-unranked-0123456789"
CEILING = "daily OpenAI budget reached ($10.02 of $10.00 today); calls resume at midnight Geneva time"


@pytest.fixture
def no_pause(monkeypatch):
    """No pause in force, whatever an earlier test left, and every pause put back after."""
    saved = (core._OPENAI_QUOTA_COOLDOWN_UNTIL[0], core._OPENAI_COOLDOWN_REASON[0])
    core._OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
    core._OPENAI_COOLDOWN_REASON[0] = (0.0, None)
    monkeypatch.setitem(core._OPENAI_ROLE_PAUSE, "embedding", (0.0, None))
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    yield
    core._OPENAI_QUOTA_COOLDOWN_UNTIL[0], core._OPENAI_COOLDOWN_REASON[0] = saved


def test_a_corpus_without_an_abstract_had_nothing_to_score(no_pause, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")          # first: no key cannot be the cause then
    out = R.empty_scoring_reason({}, 0, "en")
    assert out["ok"] is False and out["reason_code"] == "nothing_to_embed"
    assert "abstract" in out["reason"]
    # An uncounted corpus is not an empty one.
    assert R.empty_scoring_reason({}, None, "en")["reason_code"] == "no_openai_key"


def test_no_key_says_no_key(no_pause, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "  ")
    out = R.empty_scoring_reason({"error": "OpenAIError: api_key must be set"}, 12)
    assert out["reason_code"] == "no_openai_key"
    assert "OPENAI_API_KEY" in out["reason"] and "Aucune clé" in out["reason"]


def test_the_daily_ceiling_is_named_with_its_figures_and_its_midnight_in_geneva(no_pause):
    """The pause the ceiling's refusal sets (core._pause_after_llm_error) is what the pass
    meets on its next batch: the reason is read there."""
    refusal = llm_usage.LLMCostCeilingReached(
        CEILING, resumes_at=llm_usage.budget_resets_at().timestamp(), spent=10.02, ceiling=10.0)
    core._pause_after_llm_error(refusal, role="embedding")
    out = R.empty_scoring_reason({"partial": True, "partial_reason": "cooldown"}, 40, "fr")
    assert out["reason_code"] == "cost_ceiling"
    assert (out["spent"], out["ceiling"]) == (10.02, 10.0)
    assert out["resumes_at"] == llm_usage.budget_resets_at().isoformat()
    assert "minuit, heure de Genève" in out["reason"] and "10.02 $ sur 10.00 $" in out["reason"]
    assert "clé" not in out["reason"]
    en = R.empty_scoring_reason({}, 40, "en")
    assert "midnight, Geneva time" in en["reason"] and "$10.02 of $10.00" in en["reason"]


def test_the_ceiling_is_read_on_the_error_when_the_pause_is_over(no_pause, monkeypatch):
    """The question's own embedding refused, and the pause already lifted: the error says it."""
    out = R.empty_scoring_reason({"error": f"LLMCostCeilingReached: {CEILING.replace('10.02', '10.50')}"}, 7)
    assert out["reason_code"] == "cost_ceiling" and out["spent"] == 10.5
    # A refusal whose figures cannot be read takes the day's own.
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 11.0)
    monkeypatch.setattr(llm_usage, "daily_cost_budget_usd", lambda: 10.0)
    out = R.empty_scoring_reason({"error": "LLMCostCeilingReached: daily OpenAI budget reached"}, 7)
    assert out["reason_code"] == "cost_ceiling" and (out["spent"], out["ceiling"]) == (11.0, 10.0)


def test_another_pause_is_named_with_its_reason(no_pause, monkeypatch):
    monkeypatch.setitem(core._OPENAI_ROLE_PAUSE, "embedding",
                        (time.time() + 60, "calls refused by the provider (configuration): model not found"))
    out = R.empty_scoring_reason({"retry_after_s": 42}, 9, "en")
    assert out["reason_code"] == "openai_paused"
    assert out["detail"] == "calls refused by the provider (configuration): model not found"
    assert out["retry_after_s"] == 42
    assert "paused" in out["reason"] and "model not found" in out["reason"]


def test_the_quota_breaker_is_a_pause(no_pause):
    core._trip_openai_cooldown(300)                     # the quota spent: no reason of its own
    out = R.empty_scoring_reason({}, 9)
    assert out["reason_code"] == "openai_paused" and out["detail"] == "the quota circuit breaker is open"
    assert out["retry_after_s"] > 0


def test_the_master_switch_is_a_pause_with_its_reason(no_pause):
    core._pause_after_llm_error(llm_usage.LLMCallBlocked("OpenAI calls are disabled (OPENAI_ENABLED=0)"),
                                role="embedding")
    out = R.empty_scoring_reason({}, 9, "en")
    assert out["reason_code"] == "openai_paused" and "OPENAI_ENABLED=0" in out["detail"]


def test_without_a_known_cause_it_says_no_score_and_the_error_never_a_guess(no_pause):
    out = R.empty_scoring_reason({"error": "APITimeoutError: Request timed out."}, 9, "en")
    assert out["reason_code"] == "no_scores" and out["detail"] == "APITimeoutError: Request timed out."
    bare = R.empty_scoring_reason(None, 9)
    assert bare["reason_code"] == "no_scores" and bare["detail"] is None
    for o in (out, bare, R.empty_scoring_reason({}, 9, "fr")):
        assert "?" not in o["reason"], "a reason states a cause, it does not guess one"


def test_a_key_in_a_provider_error_is_never_repeated(no_pause):
    out = R.empty_scoring_reason({"error": f"AuthenticationError: Incorrect API key provided: {KEY}"}, 9)
    assert KEY not in out["detail"] and KEY not in out["reason"]


def test_every_cause_is_one_the_interface_maps():
    """A code the interface does not know would be said as "no score": each one is mapped."""
    import pathlib

    src = (pathlib.Path(__file__).resolve().parents[1] / "frontend" / "src" / "lib" / "unranked.ts"
           ).read_text(encoding="utf-8")
    for code in R.EMPTY_SCORING_CAUSES[:-1]:
        assert f'case "{code}"' in src, code


def test_the_search_status_carries_the_cause_not_the_old_guess():
    src = inspect.getsource(P._run_user_scenario_populate)
    assert "empty_scoring_reason(_cos_rep, _scorable, lang)" in src
    assert '"scoring": _unranked_scoring' in src
    assert "(clé OpenAI indisponible ?)" not in src
    # What broke the pass is kept for the reason, when the pass itself raised.
    assert '_cos_rep["error"] = f"{type(_e_rr).__name__}: {_e_rr}"' in src
