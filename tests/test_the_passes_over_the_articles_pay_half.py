"""The passes over the articles pay OpenAI's Flex price, and the writing keeps its own effort.

On 2 December 2026 the owner's card was charged seven $10 top-ups in a day: the passes over the
articles (structured extraction, templates, PICO, metadata, concepts, parameters, findings),
thousands of calls nobody waits for, reasoning at "high". Step 1 put the panel's effort back to
none; this is step 2:

  - a client made for such a pass (`MeteredOpenAI(..., background=True)`) sends its OpenAI chat
    calls at the Flex tier: the same model and the same answer at half the price, slower, and
    refused with a 429 when OpenAI lacks the capacity, when the same call goes at once at the
    standard tier and the process stays there FLEX_COOLDOWN_S;
  - a call served at Flex is recorded as `<model>@flex` and priced at half its model's card, so
    the ceiling and every sum of llm_usage count what OpenAI bills;
  - the writing of a scenario's syntheses (brief, recommended actions, variables and model spec)
    sends the panel's LLM_REASONING_EFFORT_WRITING, `same` (the general effort) by default.
"""
import ast
import re
import pathlib
import types

import pytest

import llm_usage

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODEL = "gpt-5.6-luna"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for var in ("LLM_FLEX_BACKGROUND", "LLM_REASONING_EFFORT", "LLM_REASONING_EFFORT_WRITING",
                "LLM_REASONING_EFFORT_EXTRACTION",
                "LLM_USAGE_LOGGING", "LLM_PRICES_JSON", "LLM_DAILY_COST_BUDGET_USD"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(llm_usage, "_engine", None)
    monkeypatch.setattr(llm_usage, "_flex_refused_at", [None])
    with llm_usage._REPAIRS_LOCK:
        llm_usage._REPAIRS.clear()
    yield
    with llm_usage._REPAIRS_LOCK:
        llm_usage._REPAIRS.clear()


class _RateLimitError(Exception):
    """The SDK's 429, by name and status, as `_flex_refusal` reads it."""
    status_code = 429

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


_RateLimitError.__name__ = "RateLimitError"


def _answer(tier=None):
    return types.SimpleNamespace(
        usage=types.SimpleNamespace(prompt_tokens=1000, completion_tokens=500, total_tokens=1500),
        choices=[types.SimpleNamespace(finish_reason="stop", message=types.SimpleNamespace(content="{}"))],
        model=MODEL, service_tier=tier)


def _client(create, background=True, timeout=90.0):
    completions = types.SimpleNamespace(create=create)
    c = types.SimpleNamespace(chat=types.SimpleNamespace(completions=completions),
                              embeddings=types.SimpleNamespace(create=create), timeout=timeout)
    return llm_usage.instrument(c, "extraction", background)


@pytest.fixture()
def recorded(monkeypatch):
    rows = []
    monkeypatch.setattr(llm_usage, "record", lambda purpose, model, usage: rows.append((purpose, model)) or 0)
    return rows


# ── Flex for the passes over the articles ─────────────────────────────────────

def test_a_pass_over_the_articles_asks_flex_and_is_recorded_at_its_price(recorded):
    sent = []

    def create(**kw):
        sent.append(kw)
        return _answer(tier=kw.get("service_tier"))

    _client(create).chat.completions.create(model=MODEL, messages=[], max_tokens=100)
    assert sent[0]["service_tier"] == "flex"
    # A Flex answer may wait for capacity: never the 90 s of a PICO call.
    assert sent[0]["timeout"] >= llm_usage.FLEX_MIN_TIMEOUT_S == 600.0
    assert recorded == [("extraction:chat", MODEL + "@flex")]


def test_any_other_client_sends_no_tier_and_is_recorded_at_the_standard_price(recorded):
    sent = []
    _client(lambda **kw: sent.append(kw) or _answer("default"), background=False).chat.completions.create(
        model=MODEL, messages=[])
    assert "service_tier" not in sent[0] and "timeout" not in sent[0]
    assert recorded == [("extraction:chat", MODEL)]


@pytest.mark.parametrize("kw", [
    {"model": MODEL, "stream": True},                 # a stream: not this path
    {"model": "gpt-4.1-mini"},                        # a model of the old shape
    {"model": MODEL, "service_tier": "default"},      # a call site that named its tier
])
def test_flex_is_not_asked_where_it_does_not_belong(kw):
    assert llm_usage._flex_wanted(kw) is False


def test_a_claude_model_never_meets_flex():
    assert llm_usage._flex_wanted({"model": "claude-haiku-5-5"}) is False


def test_the_panel_switch_turns_it_off(monkeypatch, recorded):
    monkeypatch.setenv("LLM_FLEX_BACKGROUND", "0")
    assert llm_usage.flex_background() is False
    sent = []
    _client(lambda **kw: sent.append(kw) or _answer()).chat.completions.create(model=MODEL, messages=[])
    assert "service_tier" not in sent[0]
    assert recorded == [("extraction:chat", MODEL)]


def test_a_flex_refusal_sends_the_same_call_at_the_standard_tier_then_waits(monkeypatch, recorded):
    sent = []

    def create(**kw):
        sent.append(kw)
        if kw.get("service_tier") == "flex":
            raise _RateLimitError("Resource Unavailable: flex capacity")
        return _answer("default")

    client = _client(create)
    resp = client.chat.completions.create(model=MODEL, messages=[{"role": "user", "content": "x"}])
    assert resp.service_tier == "default"
    assert [k.get("service_tier") for k in sent] == ["flex", None]
    assert sent[1]["messages"] == sent[0]["messages"]
    assert recorded == [("extraction:chat", MODEL)]
    # The next calls of this process go at the standard tier, without a refused round trip...
    client.chat.completions.create(model=MODEL, messages=[])
    assert [k.get("service_tier") for k in sent] == ["flex", None, None]
    # ...until the cooldown has passed: Flex is asked again (and, refused again, so is the standard tier).
    monkeypatch.setattr(llm_usage, "_flex_refused_at", [llm_usage.time.monotonic() - llm_usage.FLEX_COOLDOWN_S - 1])
    client.chat.completions.create(model=MODEL, messages=[])
    assert [k.get("service_tier") for k in sent][3:] == ["flex", None]


def test_an_exhausted_quota_is_not_asked_again(recorded):
    sent = []

    def create(**kw):
        sent.append(kw)
        raise _RateLimitError("You exceeded your current quota", code="insufficient_quota")

    with pytest.raises(_RateLimitError):
        _client(create).chat.completions.create(model=MODEL, messages=[])
    assert len(sent) == 1 and recorded == []
    assert llm_usage._flex_refused_at[0] is None


def test_any_other_failure_is_the_callers_as_before(recorded):
    def create(**kw):
        raise TimeoutError("read timed out")

    with pytest.raises(TimeoutError):
        _client(create).chat.completions.create(model=MODEL, messages=[])
    assert llm_usage._flex_refused_at[0] is None


def test_a_model_that_refuses_the_tier_is_sent_without_it_and_billed_in_full(recorded):
    """The Flex table says it will not be added to new models: a model that refuses the
    parameter loses it (`_create_with_repair`, learned for the process), and its calls are
    recorded at the standard price even when the response names no tier."""
    sent = []

    def create(**kw):
        sent.append(kw)
        if "service_tier" in kw:
            raise ValueError("Unsupported value: 'service_tier' does not support 'flex' with this model.")
        return _answer(tier=None)

    _client(create).chat.completions.create(model=MODEL, messages=[])
    assert [("service_tier" in k) for k in sent] == [True, False]
    assert recorded == [("extraction:chat", MODEL)]


def test_the_tier_the_response_names_wins():
    assert llm_usage.billed_model(MODEL, _answer("flex")) == MODEL + "@flex"
    assert llm_usage.billed_model(MODEL, _answer("default"), {"service_tier": "flex"}) == MODEL
    assert llm_usage.billed_model(MODEL, _answer(None), {"service_tier": "flex"}) == MODEL + "@flex"
    assert llm_usage.billed_model(MODEL, _answer(None)) == MODEL
    assert llm_usage.billed_model(MODEL + "@flex", _answer("flex")) == MODEL + "@flex"


def test_a_flex_row_costs_half_of_its_model():
    full = llm_usage.cost_usd(MODEL, 1_000_000, 1_000_000)
    assert full == pytest.approx(0.20 + 1.20)
    assert llm_usage.cost_usd(MODEL + "@flex", 1_000_000, 1_000_000) == pytest.approx(full / 2)
    assert llm_usage.price_of(MODEL + "@flex") == pytest.approx((0.10, 0.60))
    assert llm_usage.provider_of(MODEL + "@flex") == "openai"
    assert not llm_usage.is_embedding_usage("extraction:chat", MODEL + "@flex")


def test_a_price_named_for_the_flex_row_wins(monkeypatch):
    monkeypatch.setenv("LLM_PRICES_JSON", '{"gpt-5.6-luna@flex": [0.11, 0.66]}')
    assert llm_usage.price_of(MODEL + "@flex") == pytest.approx((0.11, 0.66))


# ── Which clients are the passes over the articles ────────────────────────────

#: (file, the purpose or the function that names the client): the passes over the articles.
BACKGROUND = {
    ("api/extraction.py", "extraction"), ("api/extraction_templates.py", "template_extraction"),
    ("api/variables.py", "epidemic_parameters"), ("api/knowledge_graph.py", "_extract_concepts_unguarded"),
    ("api/enrichment.py", "pico_batch"), ("api/enrichment.py", "metadata_batch"),
    ("api/enrichment.py", "findings"), ("api/pipeline.py", "pipeline_pico"),
    ("api/pipeline.py", "pipeline_metadata"), ("api/schema_boot.py", "_enrichment_cycle"),
}
#: Clients somebody waits for, or whose answer is the writing: never at Flex.
FOREGROUND = {("api/evidence.py", "evidence_brief"), ("api/variables.py", "variables"),
              ("api/variables.py", "translate_strings"), ("api/actions.py", "_generate_recommended_actions"),
              ("api/assistant.py", None), ("api/relevance.py", "semantic_scoring")}


def _clients(path: str) -> list[tuple[str | None, bool]]:
    """(purpose, background) of every metered client built in a file: the `purpose=` keyword,
    else the enclosing function's name (`_caller_name`)."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    out = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name not in ("_OAI", "_OAI2", "_OAI_bg", "MeteredOpenAI"):
                continue
            kws = {k.arg: k.value for k in node.keywords}
            purpose = kws["purpose"].value if isinstance(kws.get("purpose"), ast.Constant) else fn.name
            bg = isinstance(kws.get("background"), ast.Constant) and kws["background"].value is True
            out.append((purpose, bg))
    return out


@pytest.mark.parametrize("path,purpose", sorted(BACKGROUND))
def test_each_pass_over_the_articles_builds_its_client_for_flex(path, purpose):
    built = [bg for p, bg in _clients(path) if p == purpose]
    assert built and all(built), f"{path}: the client of {purpose} is not built with background=True"


@pytest.mark.parametrize("path,purpose", sorted(FOREGROUND, key=str))
def test_the_writing_and_the_waited_for_calls_never_go_at_flex(path, purpose):
    built = [(p, bg) for p, bg in _clients(path) if purpose is None or p == purpose]
    assert built, f"{path}: no client for {purpose}"
    assert not any(bg for _, bg in built), f"{path}: {purpose} is built for Flex"


# ── The writing's own effort ──────────────────────────────────────────────────

def test_the_writing_follows_the_general_effort_by_default(monkeypatch):
    assert llm_usage.writing_effort() == ""
    monkeypatch.setenv("LLM_REASONING_EFFORT", "low")
    shaped = llm_usage.shape_chat_kwargs({"model": MODEL, "reasoning_effort": llm_usage.writing_effort(),
                                          "temperature": 0.2})
    assert shaped["reasoning_effort"] == "low" and "temperature" not in shaped


def test_an_empty_effort_is_never_sent(monkeypatch):
    monkeypatch.setenv("LLM_REASONING_EFFORT", "default")
    shaped = llm_usage.shape_chat_kwargs({"model": MODEL, "reasoning_effort": ""})
    assert "reasoning_effort" not in shaped
    old = llm_usage.shape_chat_kwargs({"model": "gpt-4.1-mini", "reasoning_effort": ""})
    assert "reasoning_effort" not in old


def test_the_writing_keeps_its_effort_while_the_passes_go_to_none(monkeypatch):
    monkeypatch.setenv("LLM_REASONING_EFFORT", "none")
    monkeypatch.setenv("LLM_REASONING_EFFORT_WRITING", "high")
    assert llm_usage.writing_effort() == "high"
    writing = llm_usage.shape_chat_kwargs({"model": MODEL, "reasoning_effort": llm_usage.writing_effort(),
                                           "temperature": 0.2, "max_tokens": 700})
    assert writing["reasoning_effort"] == "high" and "temperature" not in writing
    assert writing["max_completion_tokens"] == 700 + llm_usage.REASONING_HEADROOM_TOKENS["high"]
    bulk = llm_usage.shape_chat_kwargs({"model": MODEL, "temperature": 0, "seed": 42, "max_tokens": 700})
    assert bulk["reasoning_effort"] == "none" and bulk["temperature"] == 0
    # The record of the brief says the effort it was written at.
    assert llm_usage.call_settings(MODEL, "high")["reasoning_effort"] == "high"
    assert llm_usage.call_settings(MODEL)["reasoning_effort"] == "none"
    assert llm_usage.provenance(_answer(), MODEL, "high")["reasoning_effort"] == "high"


def test_claude_honors_the_writing_effort_too(monkeypatch):
    import claude_provider
    monkeypatch.setenv("LLM_REASONING_EFFORT", "none")
    assert claude_provider._effort({"reasoning_effort": "high"}, "write") == "high"
    # "" (same) leaves it to the panel, then to the role.
    assert claude_provider._effort({"reasoning_effort": ""}, "write") == llm_usage.CLAUDE_ROLE_EFFORT["write"]


@pytest.mark.parametrize("path", ["api/evidence.py", "api/actions.py", "api/variables.py"])
def test_each_writing_call_sends_the_writing_effort(path):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    writing = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "create":
            kws = {k.arg: k.value for k in node.keywords}
            model = kws.get("model")
            src = ast.unparse(model) if model is not None else ""
            if 'write' in src:
                writing.append(ast.unparse(kws.get("reasoning_effort")) if "reasoning_effort" in kws else None)
    # variables.py also translates on the write model: a translation keeps the general effort.
    assert writing, path
    assert any(w in ("_writing_effort()", "write_effort") for w in writing), (path, writing)
    if path != "api/variables.py":
        assert all(w in ("_writing_effort()", "write_effort") for w in writing), (path, writing)


def test_the_brief_records_the_effort_it_was_written_at():
    src = (ROOT / "api/evidence.py").read_text(encoding="utf-8")
    assert "write_effort = _writing_effort()" in src
    assert "**_provenance(answers[-1] if answers else None, write_model, write_effort)," in src


def test_an_extraction_says_the_effort_it_was_made_at(monkeypatch):
    from api import extraction as EX
    monkeypatch.setenv("LLM_REASONING_EFFORT", "none")
    assert EX._effort_of(MODEL) == "none"
    assert EX._effort_of(MODEL, "high") == "high"
    monkeypatch.setenv("LLM_REASONING_EFFORT", "high")
    assert EX._effort_of(MODEL) == "high"
    src = (ROOT / "api/extraction.py").read_text(encoding="utf-8")
    assert '"reasoning_effort": _effort_of(model, effort),' in src


def test_the_extraction_keeps_its_effort_while_the_other_passes_go_to_none(monkeypatch):
    """Measured on 3 December 2026: at none the observation table lost a third of the rows whose
    quote is in the text; at high on Flex it costs what none cost at the standard tier."""
    monkeypatch.setenv("LLM_REASONING_EFFORT", "none")
    assert llm_usage.extraction_effort() == ""
    monkeypatch.setenv("LLM_REASONING_EFFORT_EXTRACTION", "high")
    assert llm_usage.extraction_effort() == "high"
    assert llm_usage.writing_effort() == ""
    shaped = llm_usage.shape_chat_kwargs({"model": MODEL, "reasoning_effort": llm_usage.extraction_effort(),
                                          "temperature": 0, "seed": 42, "max_tokens": 1000})
    assert shaped["reasoning_effort"] == "high" and "temperature" not in shaped


def test_the_extraction_sends_it_on_the_flex_tier(monkeypatch, recorded):
    """The extraction's client is a pass over the articles: its effort and Flex together."""
    monkeypatch.setenv("LLM_REASONING_EFFORT_EXTRACTION", "high")
    from api import extraction as EX
    sent = []

    def create(**kw):
        sent.append(kw)
        return _answer(kw.get("service_tier"))
    client = _client(create)
    out = EX.extract_article(client, {"id": 1, "title": "t"}, "text", "abstract", False)
    assert sent and sent[0]["reasoning_effort"] == "high" and sent[0]["service_tier"] == "flex"
    assert out["reasoning_effort"] == "high"
    assert recorded == [("extraction:chat", MODEL + "@flex")]


@pytest.mark.parametrize("path,fn", [("api/extraction.py", "extract_article"),
                                     ("api/extraction_templates.py", "fill_paper")])
def test_each_extraction_call_sends_the_extraction_effort(path, fn):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == fn)
    src = ast.unparse(func)
    assert "effort = _extraction_effort()" in src
    calls = [n for n in ast.walk(func) if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "create"]
    assert calls and all(any(k.arg == "reasoning_effort" and ast.unparse(k.value) == "effort" for k in c.keywords)
                         for c in calls)


# ── The measurement of what a lower effort costs in quality ───────────────────

def _ab():
    import importlib.util
    spec = importlib.util.spec_from_file_location("extraction_effort_ab", ROOT / "scripts/extraction_effort_ab.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _extraction(rows, **ref):
    return {"ref": {"location": None, "risk_pop": None, "math_model": False, **ref},
            "coverage": {"age": True, "sex_gender": False}, "observations": rows}


def _row(cov, value, group=None, verified=True):
    return {"sheet": "human_exp", "covariate": cov, "group": group, "disease": "HPAI H5N1",
            "value": value, "quote_verified": verified}


def test_the_comparison_tells_agreement_from_omission_and_difference():
    ab = _ab()
    old = _extraction([_row("Poultry contact", 12.5), _row("Age", 40, "adults"), _row("Sex", None)],
                      location="Viet Nam", risk_pop=1200)
    new = _extraction([_row("poultry  contact", 12.50), _row("Age", 41, "Adults"), _row("Culling", 3, verified=False)],
                      location="viet nam", risk_pop=None)
    c = ab.compare(old, new)
    assert c["ref"]["location"] == "same" and c["ref"]["risk_pop"] == "missed"
    assert c["ref"]["math_model"] == "same"
    assert c["coverage"] == {"age": "same", "sex_gender": "same"}
    assert c["rows"]["old"] == 3 and c["rows"]["new"] == 3 and c["rows"]["matched"] == 2
    assert c["rows"]["matched_values"] == {"same": 1, "differs": 1}
    assert c["rows"]["new_quotes_verified"] == 2
    s = ab.summarize([c, ab.compare(old, old)])
    assert s["articles"] == 2
    assert s["row_recall"] == round(5 / 6, 3) and s["row_precision"] == round(5 / 6, 3)
    assert s["value_agreement"] == round(4 / 5, 3)


def test_the_verdicts():
    ab = _ab()
    assert ab.field_verdict(None, "") == "both_empty"
    assert ab.field_verdict(None, "x") == "added"
    assert ab.field_verdict("x", None) == "missed"
    assert ab.field_verdict(100, 100.5) == "same"
    assert ab.field_verdict(100, 102) == "differs"
    assert ab.field_verdict(True, False) == "differs"


def test_the_measurement_prints_no_text_of_the_articles():
    """The server's logs are public: counts and rates only."""
    src = (ROOT / "scripts/extraction_effort_ab.py").read_text(encoding="utf-8")
    prints = re.findall(r"print\((.*)", src)
    for p in prints:
        for word in ("title", "quote", "abstract", "row['id']", 'row["id"]', "info[\"text\"]"):
            assert word not in p, p
