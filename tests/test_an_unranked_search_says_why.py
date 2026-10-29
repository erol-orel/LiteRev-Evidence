"""A search whose semantic scoring produced no score says WHY, from what the pass knows.

The status of such a search (`unranked`) carried one reason whatever had happened: "le
scoring sémantique n'a produit aucun score (clé OpenAI indisponible ?)". On 28 October
2026 the key was fine: the daily OpenAI cost ceiling (#419) was refusing the embeddings,
and the page sent people to check a key instead of saying that calls resume at midnight in
Geneva.

`api.relevance.empty_scoring_reason` names the cause from the pass's report, the number of
articles that have an abstract (the only ones a score lets into the relevant subset), the
key, and the pause in force on the embedding calls, in this order:

    nothing_to_embed   no article has an abstract, and the pass met no error
    no_openai_key      OPENAI_API_KEY is not set
    cost_ceiling       the daily ceiling refused the calls: its figures, and `resumes_at`,
                       the next midnight in Geneva
    openai_paused      another pause, with its kind (`pause_kind`: the quota breaker, the
                       master switch, the daily token budget, a refused key or model, or
                       `other`) and its raw reason (`core._openai_pause_reason`)
    no_scores          no known fact names it: the pass's error when it has one, or the last
                       error of its batches (`last_error`), which a timeout leaves with no pause

There is no admin brake on this base: the ceiling and the pauses are the refusals there are.
The interface translates each code and each kind of pause (frontend/src/lib/unranked.ts): the
raw reason of a pause is an English sentence, which the French page used to copy in the middle
of its own. Amounts are written the way the sentence's language writes them ("10,02 $").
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


def test_a_corpus_without_an_abstract_is_said_so(no_pause, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")          # first: no key cannot be the cause then
    out = R.empty_scoring_reason({}, 0, "en")
    assert out["ok"] is False and out["reason_code"] == "nothing_to_embed"
    assert "abstract" in out["reason"] and "relevant subset" in out["reason"]
    # The pass scores a title alone too (`_scorable_text_sql`): it is the relevant subset that
    # needs an abstract, and the sentence no longer says there was nothing to score.
    for lang in ("en", "fr"):
        said = R.empty_scoring_reason({}, 0, lang)["reason"]
        assert not any(p in said for p in ("nothing to score", "rien à noter",
                                           "compare with the question", "comparer à la question"))
    # An uncounted corpus is not an empty one.
    assert R.empty_scoring_reason({}, None, "en")["reason_code"] == "no_openai_key"


def test_a_pass_that_broke_is_never_blamed_on_missing_abstracts(no_pause):
    """The pipeline ends a corpus with no abstract `done` unless the pass raised
    (`_ok = not _scoring_failed and (_n_scored > 0 or _scorable == 0)`): it asked for a reason
    with `scorable == 0` only when the pass had broken, and the reason blamed the abstracts
    and dropped the error. A title-only corpus whose chunk backfill hit a database timeout
    read "no article has an abstract", when the search would have ended `done` without it."""
    timeout = "OperationalError: canceling statement due to statement timeout"
    out = R.empty_scoring_reason({"error": timeout}, 0, "en")
    assert out["reason_code"] == "no_scores" and out["detail"] == timeout
    assert timeout in out["reason"] and "abstract" not in out["reason"]
    # Nor when a batch of the pass failed: there was something to embed then.
    batch = R.empty_scoring_reason({"last_error": "APITimeoutError: Request timed out."}, 0, "fr")
    assert batch["reason_code"] == "no_scores" and batch["detail"] == "APITimeoutError: Request timed out."
    # A pass that met no error on a corpus with no abstract: that is the cause.
    assert R.empty_scoring_reason({"error": None, "last_error": None}, 0)["reason_code"] == "nothing_to_embed"
    # The pipeline keeps what broke the pass in the report it hands over.
    src = inspect.getsource(P._run_user_scenario_populate)
    assert src.index('_cos_rep["error"] = f"{type(_e_rr).__name__}: {_e_rr}"') \
        < src.index("empty_scoring_reason(_cos_rep, _scorable, lang)")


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
    assert "minuit, heure de Genève" in out["reason"] and "10,02 $ sur 10,00 $" in out["reason"]
    assert "clé" not in out["reason"]
    en = R.empty_scoring_reason({}, 40, "en")
    assert "midnight, Geneva time" in en["reason"] and "$10.02 of $10.00" in en["reason"]


def test_an_amount_is_written_the_way_its_language_writes_it():
    assert R._usd(10.02, "fr") == "10,02" and R._usd(10.02, "en") == "10.02"
    assert R._usd(1234.5, "fr") == "1\u202f234,50" and R._usd(1234.5, "en") == "1,234.50"
    assert R._usd(10, None) == "10,00", "French is the default language of a server sentence"


def test_the_ceiling_is_read_on_the_error_when_the_pause_is_over(no_pause, monkeypatch):
    """The question's own embedding refused, and the pause already lifted: the error says it."""
    out = R.empty_scoring_reason({"error": f"LLMCostCeilingReached: {CEILING.replace('10.02', '10.50')}"}, 7)
    assert out["reason_code"] == "cost_ceiling" and out["spent"] == 10.5
    # A refusal whose figures cannot be read takes the day's own.
    monkeypatch.setattr(llm_usage, "spend_today_usd", lambda force=False: 11.0)
    monkeypatch.setattr(llm_usage, "daily_cost_budget_usd", lambda: 10.0)
    out = R.empty_scoring_reason({"error": "LLMCostCeilingReached: daily OpenAI budget reached"}, 7)
    assert out["reason_code"] == "cost_ceiling" and (out["spent"], out["ceiling"]) == (11.0, 10.0)


class _ProviderRefusal(Exception):
    """A provider's refusal of the configuration, as the SDK raises it: a status code."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _paused(lang=None):
    return R.empty_scoring_reason({}, 9, lang)


def _english_reason_leaks_into(french: str) -> bool:
    """The raw reasons of the pauses are English sentences: none is copied as French text."""
    return any(p in french for p in ("circuit breaker is open", "calls are disabled",
                                     "daily LLM budget reached", "calls refused:"))


def test_a_model_refused_by_the_provider_is_named_with_its_detail(no_pause, monkeypatch):
    """A 404 on the embedding model pauses that role only (core._pause_after_llm_error)."""
    core._pause_after_llm_error(_ProviderRefusal(404, "model not found"), role="embedding")
    assert core._OPENAI_ROLE_PAUSE["embedding"][0] > time.time()
    out = R.empty_scoring_reason({"retry_after_s": 42}, 9, "en")
    assert out["reason_code"] == "openai_paused" and out["pause_kind"] == "refused"
    assert out["detail"] == "calls refused by the provider (configuration): model not found"
    assert out["retry_after_s"] == 42
    assert "refused the configured key or embedding model" in out["reason"]
    assert "technical detail: calls refused by the provider (configuration): model not found" in out["reason"]
    fr = _paused("fr")["reason"]
    assert "a refusé la clé ou le modèle" in fr and "détail technique : calls refused" in fr


def test_a_key_refused_by_the_provider_is_the_same_kind(no_pause):
    """A 401 refuses the key itself: the pause is common, and the kind the same."""
    core._pause_after_llm_error(_ProviderRefusal(401, "Incorrect API key provided"), role="embedding")
    assert core._openai_in_cooldown()
    assert _paused()["pause_kind"] == "refused"


def test_the_quota_breaker_is_a_pause_said_in_its_language(no_pause):
    core._pause_after_llm_error(Exception("Error code: 429 - insufficient_quota"), role="embedding")
    out = _paused()
    assert out["reason_code"] == "openai_paused" and out["pause_kind"] == "quota"
    assert out["detail"] == "the quota circuit breaker is open", "the raw reason stays for the log"
    assert out["retry_after_s"] > 0
    assert "quota du compte épuisé" in out["reason"]
    assert not _english_reason_leaks_into(out["reason"])
    assert "the account's quota as spent" in _paused("en")["reason"]


def test_the_master_switch_is_a_pause_said_in_its_language(no_pause, monkeypatch):
    monkeypatch.setattr(llm_usage, "openai_enabled", lambda: False)
    core._pause_after_llm_error(llm_usage._refusal("embedding"), role="embedding")
    out = _paused()
    assert out["reason_code"] == "openai_paused" and out["pause_kind"] == "disabled"
    assert "OPENAI_ENABLED=0" in out["detail"]
    assert "coupés sur ce serveur (OPENAI_ENABLED=0)" in out["reason"]
    assert not _english_reason_leaks_into(out["reason"])
    assert "switched off on this server" in _paused("en")["reason"]


def test_the_daily_token_budget_is_a_pause_said_in_its_language(no_pause, monkeypatch):
    monkeypatch.setattr(llm_usage, "openai_enabled", lambda: True)
    monkeypatch.setattr(llm_usage, "daily_token_budget", lambda: 1_000)
    monkeypatch.setattr(llm_usage, "spend_today", lambda force=False: 2_000)
    refusal = llm_usage._refusal("embedding")
    assert refusal is not None and llm_usage.COST_CEILING_MARKER not in str(refusal)
    core._pause_after_llm_error(refusal, role="embedding")
    out = _paused()
    assert out["reason_code"] == "openai_paused" and out["pause_kind"] == "token_budget"
    assert "budget quotidien de jetons" in out["reason"] and "LLM_DAILY_TOKEN_BUDGET" in out["reason"]
    assert not _english_reason_leaks_into(out["reason"])


def test_a_pause_of_no_known_kind_keeps_its_reason_as_a_detail(no_pause, monkeypatch):
    monkeypatch.setitem(core._OPENAI_ROLE_PAUSE, "embedding", (time.time() + 60, "something new"))
    out = _paused("en")
    assert out["reason_code"] == "openai_paused" and out["pause_kind"] == "other"
    assert "technical detail: something new" in out["reason"]
    assert "détail technique : something new" in _paused("fr")["reason"]


def test_without_a_known_cause_it_says_no_score_and_the_error_never_a_guess(no_pause):
    out = R.empty_scoring_reason({"error": "APITimeoutError: Request timed out."}, 9, "en")
    assert out["reason_code"] == "no_scores" and out["detail"] == "APITimeoutError: Request timed out."
    bare = R.empty_scoring_reason(None, 9)
    assert bare["reason_code"] == "no_scores" and bare["detail"] is None
    for o in (out, bare, R.empty_scoring_reason({}, 9, "fr")):
        assert "?" not in o["reason"], "a reason states a cause, it does not guess one"


def test_the_last_error_of_a_batch_is_the_detail_when_the_pass_had_none(no_pause):
    """A timeout, a connection error, a 5xx or a rate limit on a fallback batch sets no pause
    (core._pause_after_llm_error leaves them to the ProviderWatch) and was only logged: after
    three such batches the pass stopped with no error and no pause, and the page said "a
    failure the server could not identify" while the log held the APITimeoutError."""
    rep = {"error": None, "last_error": "APITimeoutError: Request timed out.",
           "partial": True, "partial_reason": "failures"}
    out = R.empty_scoring_reason(rep, 9, "en")
    assert out["reason_code"] == "no_scores" and out["detail"] == "APITimeoutError: Request timed out."
    assert "APITimeoutError" in out["reason"]
    # What stopped the pass outright comes first.
    both = R.empty_scoring_reason({"error": "OpenAIError: boom", "last_error": "APITimeoutError: x"}, 9)
    assert both["detail"] == "OpenAIError: boom"
    # A batch refused by the ceiling, once its pause is over, is still read as the ceiling.
    ceiling = R.empty_scoring_reason({"last_error": f"LLMCostCeilingReached: {CEILING}"}, 9, "en")
    assert ceiling["reason_code"] == "cost_ceiling" and ceiling["spent"] == 10.02
    # And a key in a batch's error is never repeated.
    leaked = R.empty_scoring_reason({"last_error": f"AuthenticationError: bad key {KEY}"}, 9)
    assert KEY not in leaked["detail"] and KEY not in leaked["reason"]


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
    # And each kind of pause: a kind it does not know keeps the raw reason as a detail.
    for kind, _marker in R.OPENAI_PAUSE_KINDS:
        assert f'"{kind}"' in src, kind


def test_the_search_status_carries_the_cause_not_the_old_guess():
    src = inspect.getsource(P._run_user_scenario_populate)
    assert "empty_scoring_reason(_cos_rep, _scorable, lang)" in src
    assert '"scoring": _unranked_scoring' in src
    assert "(clé OpenAI indisponible ?)" not in src
    # What broke the pass is kept for the reason, when the pass itself raised.
    assert '_cos_rep["error"] = f"{type(_e_rr).__name__}: {_e_rr}"' in src
