"""The eligibility criteria of a review, and what its search would find, before it exists.

Lot B of the walk-through (9 December 2026): a reviewer creates a review in three screens,
the question, the criteria, then a summary with the expected volume, the duration and the
cost, and "Launch". This module holds the two things the server adds to it.

The criteria (`normalise_eligibility`), stored on the review (`user_scenarios.eligibility`):
the period, the languages and the study designs the reviewer ticked. The period bounds the
search itself (the scenario's `year_min` / `year_max` filters, which every source reads);
the languages and the designs are the review's ELIGIBILITY criteria, as a protocol writes
them: nothing is dropped at the search for them, they are what the screening, and the
eligibility pre-screen to come, judge each record against. Closed lists: the languages
the detector reads (api/languages.py, `DETECTED_LANGUAGES`) and the design vocabulary of
the whole application (api/study_design.py, `STUDY_TYPES`), so that a criterion is always
a value a record can be compared with.

The estimate (`POST /search/estimate`): how many records PubMed holds for the strategy, the
very term the search will send (`pubmed_source_query` then `pubmed_source_term`, with the
years and the preprints, and the model's PubMed variant replaced by the general strategy
when that one finds more, as `_fetch_pubmed` does). PubMed alone is counted beforehand: the
other databases receive the strategy in pieces (OpenAlex) or without the years (Europe
PMC), and a sum of their totals would count the same record several times. One esearch
with `retmax=0`, through the shared NCBI throttle: free, no model.
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

from fastapi import Depends
from pydantic import BaseModel, Field

from sqlalchemy import text

from .core import app, engine, logger, require_api_key
from .languages import DETECTED_LANGUAGES
from .messages import say
from .study_design import STUDY_TYPES

#: The languages a criterion may name: those the detector reads in a title and an abstract,
#: so that a record whose source says nothing can still be compared.
ELIGIBILITY_LANGUAGES: tuple[str, ...] = tuple(DETECTED_LANGUAGES)

#: The study designs a criterion may name: the application's vocabulary, without "design not
#: stated", which is a record's state and not a design one includes.
ELIGIBILITY_DESIGNS: tuple[str, ...] = tuple(k for k in STUDY_TYPES if k != "not_stated")

#: The oldest year a period may start from: below it, a typing error.
YEAR_FLOOR = 1800

#: How fast a pipeline reads its articles (the reading card, `pipeline_pico:chat`), in
#: articles a minute, when too few minutes were metered to measure it: the median of the
#: 60 days to 9 December 2026 was 56 (90th percentile 92), rounded down.
READ_PER_MINUTE_TYPICAL = 50
#: Below this many metered minutes of reading, the typical pace is used instead.
READ_MINUTES_MIN = 30
#: The window the measured pace reads.
READ_WINDOW_DAYS = 60


def _year(value: Any) -> int | None:
    """A year of a period, or None: an integer within [YEAR_FLOOR, next year]. PURE."""
    try:
        y = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return y if YEAR_FLOOR <= y <= _dt.date.today().year + 1 else None


def _closed(values: Any, allowed: tuple[str, ...]) -> list[str]:
    """The values of `values` that `allowed` holds, lower-cased, once each, in the order of
    `allowed`. PURE."""
    if not isinstance(values, (list, tuple)):
        return []
    given = {str(v).strip().lower() for v in values if v is not None}
    return [v for v in allowed if v in given]


def normalise_eligibility(raw: Any) -> dict[str, Any] | None:
    """The criteria as stored: `year_min`, `year_max` (None opens that side; inverted bounds
    are put in order), `languages` (ELIGIBILITY_LANGUAGES) and `study_designs`
    (ELIGIBILITY_DESIGNS), an empty list meaning "any". None when nothing is said: a review
    without criteria. Unknown values are dropped, never stored. PURE."""
    if not isinstance(raw, dict):
        return None
    lo, hi = _year(raw.get("year_min")), _year(raw.get("year_max"))
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    out = {"year_min": lo, "year_max": hi,
           "languages": _closed(raw.get("languages"), ELIGIBILITY_LANGUAGES),
           "study_designs": _closed(raw.get("study_designs"), ELIGIBILITY_DESIGNS)}
    if lo is None and hi is None and not out["languages"] and not out["study_designs"]:
        return None
    return out


class SearchEstimateIn(BaseModel):
    """`POST /search/estimate`: the strategy the wizard shows (`/search-strategy`'s answer,
    as the reviewer left it) and the period."""
    general: str = Field(..., min_length=1, max_length=20000)
    #: PubMed's variant, when the strategy has one.
    pubmed: str | None = Field(default=None, max_length=20000)
    #: `natural` (a question the model translated) or `boolean` (a strategy kept as typed):
    #: the model's PubMed variant is united with the general strategy, a reviewer's is not.
    input_kind: str | None = Field(default=None, max_length=16)
    year_min: int | None = None
    year_max: int | None = None
    exclude_preprints: bool = False


def pubmed_estimate_terms(strategy: dict[str, Any], year_min: int | None, year_max: int | None,
                          exclude_preprints: bool) -> tuple[str, str | None]:
    """(the term the search sends to PubMed, the general strategy's own term or None): the
    second is counted too when the model wrote the PubMed variant, and the larger count is the
    one the search reads (`_fetch_pubmed`). The same helpers as the populate. PURE."""
    from .pipeline import _pubmed_written_by_model
    from .search import pubmed_fallback_query, pubmed_source_query, pubmed_source_term
    general = str(strategy.get("general") or "").strip()
    pubmed = str(strategy.get("pubmed") or "").strip() or general
    by_model = _pubmed_written_by_model(strategy)
    lo, hi = _year(year_min), _year(year_max)
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    base = pubmed_source_query(general, pubmed, widen=by_model)
    term = pubmed_source_term(base, lo, hi, exclude_preprints)
    fallback = None
    if by_model:
        fb = pubmed_fallback_query(general)
        if fb and fb != base:
            fallback = pubmed_source_term(fb, lo, hi, exclude_preprints)
    return term, fallback


def reading_pace() -> tuple[float, str]:
    """(articles a minute, `measured` or `typical`): the median number of reading cards a
    pipeline wrote in a minute when it was reading, over READ_WINDOW_DAYS. Never raises."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text("""
                WITH m AS (
                    SELECT date_trunc('minute', ts) AS mn, COUNT(*) AS n FROM llm_usage
                    WHERE purpose = 'pipeline_pico:chat' AND ts > now() - make_interval(days => :d)
                    GROUP BY 1
                )
                SELECT COUNT(*) AS minutes, percentile_cont(0.5) WITHIN GROUP (ORDER BY n) AS p50 FROM m
            """), {"d": READ_WINDOW_DAYS}).mappings().first()
        if row and int(row["minutes"] or 0) >= READ_MINUTES_MIN and row["p50"]:
            return float(row["p50"]), "measured"
    except Exception as e:                                    # noqa: BLE001 - the typical pace
        logger.warning(f"reading pace not measured ({type(e).__name__})")
    return float(READ_PER_MINUTE_TYPICAL), "typical"


@app.post("/search/estimate")
def post_search_estimate(payload: SearchEstimateIn, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """What the search of a review not yet created would find in PubMed, and the limits it
    runs under, for the summary of the creation wizard. `pubmed` is None, with `pubmed_error`
    saying why in a sentence, when PubMed did not answer: the summary then says it could
    not count, never zero. `read_per_minute` is how fast a pipeline reads its relevant
    articles (`reading_pace`), which the summary turns into a duration."""
    from .sources import pubmed_esearch, search_limits
    strategy = {"general": payload.general, "pubmed": payload.pubmed, "input_kind": payload.input_kind}
    term, fallback = pubmed_estimate_terms(strategy, payload.year_min, payload.year_max,
                                           payload.exclude_preprints)
    count: int | None = None
    error: str | None = None
    try:
        count = int(pubmed_esearch(term, 0, 0, timeout=15).get("count") or 0)
        if fallback:
            fb_count = int(pubmed_esearch(fallback, 0, 0, timeout=15).get("count") or 0)
            # The populate reads the general strategy when it finds clearly more.
            if fb_count > count + max(5, count // 10):
                count = fb_count
    except Exception as e:                                    # noqa: BLE001 - said, not raised
        logger.warning(f"search estimate: PubMed did not count ({type(e).__name__})")
        count = None
        error = say("PubMed did not answer; the search will count it when it runs.",
                    "PubMed n'a pas répondu ; la recherche le comptera en tournant.")
    limits = search_limits()
    pace, basis = reading_pace()
    return {"pubmed": count, "pubmed_error": error,
            "per_source": limits["per_source"], "budget_s": limits["budget_s"],
            # How fast the pipeline reads the relevant articles, for the duration.
            "read_per_minute": pace, "read_basis": basis}
