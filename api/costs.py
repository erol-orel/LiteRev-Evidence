"""What one call of each paid action costs, before it is made (delivery 2, 13 November 2026).

Principle 4 of the redesign: nothing paid without its cost first. A button that calls a model
said how many calls it would make at best, and one of eighteen said a price. The interface
now shows an estimate beside each one: the number of calls it makes, which the page already
knows (the articles to extract, the clusters to summarise, one brief), times the price of one
call of that kind, which this module gives (`GET /costs/per-call`).

The price of one call of a kind is measured: the average prompt and answer of the calls of
that kind metered over 30 days (`llm_usage`, by the purposes the metered client records) on
the model that role answers with NOW (the provider switch moves it), priced from the table the
daily ceiling uses (`llm_usage.cost_usd`, cache reads and writes at their own rates). With
fewer than `MEASURED_MIN_CALLS` such calls, a typical call of that kind, priced the same way.
A pass over the articles goes through OpenAI's Flex tier (`llm_usage.flex_background`), whose
calls are recorded as `<model>@flex`: they are counted with the model's own, and a kind sent at
Flex is priced at the Flex rate (`background` below), never at the standard card.
An estimate, never a quote: the answer says which basis it used.

One statement for every kind, kept `CACHE_TTL_S` in memory: the page asks once per load.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from sqlalchemy import text

from .core import app, engine, logger

#: Below this many calls metered on the model in force, the typical call is used instead.
MEASURED_MIN_CALLS = 20
#: How long the answer is kept in memory.
CACHE_TTL_S = 600.0
#: The window the averages read.
WINDOW_DAYS = 30

#: Each kind of paid call: the role whose model answers it (`llm_usage.model_for`), the
#: purposes it is metered under (the function that asked for the client, then `:chat`), a
#: typical call (prompt tokens, answer tokens) for when too few were metered, and `background`
#: when its client is a pass over the articles (`background=True`), sent at Flex when the panel
#: allows it. The typical
#: calls are the averages production metered over the 30 days to 13 November 2026.
CALL_KINDS: dict[str, dict[str, Any]] = {
    # One article read for the codebook's values (abstract, or full text when there is one).
    "extraction": {"role": "bulk", "purposes": ("extraction:chat",), "typical": (11000, 1500),
                   "background": True},
    # One candidate passage read for an epidemiological parameter.
    "epi_parameters": {"role": "bulk", "purposes": ("epidemic_parameters:chat", "_epi_llm_client:chat"),
                       "typical": (9000, 450), "background": True},
    # One batch of eight articles annotated with their concepts.
    "concepts": {"role": "bulk",
                 "purposes": ("_extract_concepts_for_scenario:chat", "_extract_concepts_unguarded:chat"),
                 "typical": (7000, 1500), "background": True},
    # One cluster's summary.
    "cluster_summary": {"role": "bulk",
                        "purposes": ("_build_clusters_payload:chat", "_summarize_clusters_in_lang:chat"),
                        "typical": (1000, 200)},
    # The evidence report, written over the digest of the whole relevant corpus.
    "brief": {"role": "write", "purposes": ("evidence_brief:chat", "_generate_evidence_brief_llm:chat"),
              "typical": (45000, 7000)},
    # The recommended actions.
    "actions": {"role": "write", "purposes": ("_generate_recommended_actions:chat",), "typical": (5000, 800)},
    # The variables and model spec.
    "variables": {"role": "write", "purposes": ("variables:chat", "_generate_variables_from_pico:chat"),
                  "typical": (35000, 7000)},
    # One question to the assistant over the corpus.
    "assistant": {"role": "chat", "purposes": ("user_scenario_rag_assistant:chat", "event_generator:chat"),
                  "typical": (6000, 800)},
    # The search strategy written from a question.
    "search_strategy": {"role": "bulk", "purposes": ("_generate_search_strategy:chat",), "typical": (1200, 400)},
    # The scoring question written from the search.
    "scoring_question": {"role": "bulk", "purposes": ("_generate_scoring_question:chat",), "typical": (1500, 120)},
    # A partner's codebook document read into the strict table.
    "codebook_read": {"role": "bulk", "purposes": ("read_annex:chat",),
                      "typical": (8000, 1500)},
    # One article read into a review's own Excel extraction template (api/extraction_templates.py).
    "template_extraction": {"role": "bulk", "purposes": ("template_extraction:chat",), "typical": (11000, 2500),
                            "background": True},
    # One article's PICO.
    "pico": {"role": "bulk", "purposes": ("pipeline_pico:chat", "pico_batch:chat", "extract_pico_batch:chat",
                                          "_enrichment_cycle:chat"),
             "typical": (2000, 250), "background": True},
    # One article's study card, for a PICO written before the card (api/study_card.py): the
    # PICO's text, the card alone asked.
    "study_card": {"role": "bulk", "purposes": ("study_card:chat",), "typical": (2600, 90), "background": True},
}

_prices_cache: dict[str, Any] = {"at": 0.0, "value": None}
_prices_lock = threading.Lock()


def _flex_suffix() -> str:
    import llm_usage as _lu
    return _lu.FLEX_SUFFIX


def _priced_model(model: str, spec: dict[str, Any]) -> str:
    """The name a call of this kind is priced under: `<model>@flex` for a pass over the articles
    on an OpenAI model while the panel sends them at Flex (`llm_usage._flex_wanted`'s rule,
    without its short cooldown), else the model itself."""
    import llm_usage as _lu
    try:
        if (spec.get("background") and _lu.flex_background() and not _lu.is_claude_model(model)
                and not _lu.is_local_model(model) and not _lu.legacy_request_shape(model)):
            return f"{model}{_lu.FLEX_SUFFIX}"
    except Exception as e:                                   # noqa: BLE001 - the standard card, in doubt
        logger.debug(f"costs flex: {e}")
    return model


def _measured(models: dict[str, str]) -> dict[tuple[str, str], dict[str, float]]:
    """(purpose, model) -> the calls metered over the window with a prompt (a streamed answer
    without usage records none), their count and average tokens. One statement. A model's calls
    served at Flex (`<model>@flex`) are read too, under their own name."""
    purposes = sorted({p for k in CALL_KINDS.values() for p in k["purposes"]})
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(f"""
                SELECT purpose, model, COUNT(*) AS n, AVG(prompt_tokens) AS p, AVG(completion_tokens) AS c,
                       AVG(COALESCE(cache_read_tokens, 0)) AS r, AVG(COALESCE(cache_write_tokens, 0)) AS w
                FROM llm_usage
                WHERE ts > now() - interval '{int(WINDOW_DAYS)} days' AND prompt_tokens > 0
                  AND purpose = ANY(CAST(:purposes AS text[])) AND model = ANY(CAST(:models AS text[]))
                GROUP BY purpose, model
            """), {"purposes": purposes,
                   "models": sorted({m + suffix for m in models.values() for suffix in ("", _flex_suffix())})}
            ).mappings().all()
    except Exception as e:                                   # noqa: BLE001 - no table: typical calls only
        logger.debug(f"costs: {e}")
        return {}
    return {(r["purpose"], r["model"]): {k: float(r[k] or 0) for k in ("n", "p", "c", "r", "w")} for r in rows}


def call_prices() -> dict[str, Any]:
    """The price of one call of each kind, on the models in force: {provider, window_days,
    kinds: {kind: {usd, basis ("measured" or "typical"), calls_measured, model, role, flex}}}.
    The tokens are averaged over the model's calls at either tier (the tier changes the price,
    not the prompt), and priced at the tier the next call goes at (`_priced_model`)."""
    import llm_usage as _lu
    models = {kind: _lu.model_for(spec["role"]) for kind, spec in CALL_KINDS.items()}
    seen = _measured(models)
    kinds: dict[str, Any] = {}
    for kind, spec in CALL_KINDS.items():
        model = models[kind]
        rows = [seen[(p, m)] for p in spec["purposes"] for m in (model, model + _flex_suffix())
                if (p, m) in seen]
        priced = _priced_model(model, spec)
        n = sum(r["n"] for r in rows)
        if n >= MEASURED_MIN_CALLS:
            avg = {k: sum(r[k] * r["n"] for r in rows) / n for k in ("p", "c", "r", "w")}
            basis = "measured"
        else:
            p, c = spec["typical"]
            avg = {"p": p, "c": c, "r": 0.0, "w": 0.0}
            basis = "typical"
        try:
            usd = _lu.cost_usd(priced, int(avg["p"]), int(avg["c"]),
                               cache_read_tokens=int(avg["r"]), cache_write_tokens=int(avg["w"]))
        except Exception as e:                               # noqa: BLE001 - a price unknown: no estimate
            logger.debug(f"costs {kind}: {e}")
            usd = None
        kinds[kind] = {"usd": round(usd, 6) if usd is not None else None, "basis": basis,
                       "calls_measured": int(n), "model": model, "role": spec["role"], "flex": priced != model}
    return {"provider": _lu.llm_provider(), "window_days": WINDOW_DAYS, "kinds": kinds}


@app.get("/costs/per-call")
def get_call_prices() -> dict[str, Any]:
    """What one call of each paid action costs on the models in force, measured over 30 days
    (or a typical call): the interface multiplies it by the calls a button would make, and
    shows the estimate beside it. Read-only, no model call; kept 10 minutes."""
    import llm_usage as _lu
    # The models in force: a provider switched from the admin panel is priced at once.
    key = (tuple(_lu.model_for(r) for r in sorted({k["role"] for k in CALL_KINDS.values()})),
           bool(_lu.flex_background()))
    now = time.time()
    with _prices_lock:
        if _prices_cache["value"] is not None and _prices_cache.get("key") == key and now - _prices_cache["at"] < CACHE_TTL_S:
            return _prices_cache["value"]
    value = call_prices()
    with _prices_lock:
        _prices_cache.update(at=now, value=value, key=key)
    return value


def forget_call_prices() -> None:
    """The tests, and a provider switched: the next read measures again."""
    with _prices_lock:
        _prices_cache.update(at=0.0, value=None)
