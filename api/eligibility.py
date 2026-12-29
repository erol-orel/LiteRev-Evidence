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
when that one finds more, as `_fetch_pubmed` does). Europe PMC, its preprints and OpenAlex are
counted beside it (`other_source_counts`), each with the query the search sends it, so that a
database about to bring ten times the others is seen before the search, not after it. The
counts are not shown added up: the same record sits in several databases; their sum only gives
the range of relevant articles past searches led to (`expected_relevant`). And
`POST /search/widest-terms` names the terms that bring the most records on their own. One
request per count, free, no model.

The eligibility pre-screen (10 December 2026): each record of the review against its
criteria, "meets", "fails" (and which criterion) or "uncertain" (and which one cannot be
read), with no model and no cost. Three checks, each `pass`, `fail` or `unknown`, written once
in SQL (`eligibility_checks_sql`) over what every record already carries: its year, its
language (`language_iso`, api/languages.py) and its study design (`raw_design_sql`: the
curated publication type first, then the reading card, then the metadata), and one verdict
over the three, written once in Python (`eligibility_verdict`). A criterion the review did
not set is not checked. The pre-screen SUGGESTS: the screening queue shows it beside each
record, the Records step counts it over the whole review (`GET .../eligibility-prescreen`),
and a reviewer may exclude, in one gesture, the records that fail one criterion, through the
bulk exclusion and its PRISMA reason (api/bulk_screening.py), never a record a reviewer
decided, and undone in one gesture. An unknown is never a failure: a record whose year,
language or design nobody stated stays for the reviewer to judge.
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
from .study_design import STUDY_TYPES, key_case, raw_design_sql

#: The languages a criterion may name: those the detector reads in a title and an abstract,
#: so that a record whose source says nothing can still be compared.
ELIGIBILITY_LANGUAGES: tuple[str, ...] = tuple(DETECTED_LANGUAGES)

#: The study designs a criterion may name: the application's vocabulary, without "design not
#: stated", which is a record's state and not a design one includes.
ELIGIBILITY_DESIGNS: tuple[str, ...] = tuple(k for k in STUDY_TYPES if k != "not_stated")

#: The oldest year a period may start from: below it, a typing error.
YEAR_FLOOR = 1800

#: The relevant articles of a review (above the default threshold, with an abstract), as shares
#: of the records PubMed, Europe PMC and OpenAlex bring together: 8 searches in 10 fell between
#: the two. Measured on the 39 distinct searches of 26 October to 26 December 2026; on searches
#: left out of the measure the range held 30 times in 39, where "at most PubMed's count", which
#: the summary said before, held 7 times.
RELEVANT_SHARE: tuple[float, float] = (0.08, 0.55)
#: How many relevant articles a pipeline takes from "relevant" to "read" in a minute: their full
#: text is looked for first, and that is what takes the time (the model alone reads 50 or more).
#: The four whole, uninterrupted passes of 10 to 26 December 2026 made 5, 13, 16 and 26.
READ_PER_MINUTE = 14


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


def eligibility_text(e: dict[str, Any] | None) -> str | None:
    """The criteria on one line, for the review's journal: "2010 to 2020 · en, fr · cohort".
    None without criteria. PURE."""
    if not e:
        return None
    lo, hi = e.get("year_min"), e.get("year_max")
    parts = [f"{lo or '...'} to {hi or '...'}"] if lo or hi else []
    parts += [", ".join(e[k]) for k in ("languages", "study_designs") if e.get(k)]
    return " · ".join(parts) or None


class SearchEstimateIn(BaseModel):
    """`POST /search/estimate`: the strategy the wizard shows (`/search-strategy`'s answer,
    as the reviewer left it) and the period."""
    general: str = Field(..., min_length=1, max_length=20000)
    #: PubMed's variant, when the strategy has one.
    pubmed: str | None = Field(default=None, max_length=20000)
    #: `natural` (a question the model translated) or `boolean` (a strategy kept as typed):
    #: the model's PubMed variant is united with the general strategy, a reviewer's is not.
    input_kind: str | None = Field(default=None, max_length=16)
    #: `reviewer`: the PubMed variant was written by hand, and is sent as it is.
    pubmed_by: str | None = Field(default=None, max_length=16)
    year_min: int | None = None
    year_max: int | None = None
    exclude_preprints: bool = False
    #: Europe PMC reads the full texts too, not titles and abstracts alone.
    europepmc_full_text: bool = False


#: The databases counted beside PubMed, under the names of the live panel (`LIVE_PANEL_SOURCES`).
#: The others are left out: their total answers a reduced query, or they announce none.
ESTIMATED_SOURCES: tuple[str, ...] = ("EuropePMC", "Preprints", "OpenAlex")


def _count_one_source(name: str, spec: dict[str, Any], lo: int | None, hi: int | None) -> int | None:
    """The total one database announces for the query the search sends it, within the years
    (the search drops the others when it assembles the corpus). None when that query is not
    one whole query: a total of a part or of keywords is not the search's."""
    from .sources import fetch_europepmc, fetch_openalex, period_params, period_query
    query = str(spec.get("query") or "")
    if spec.get("how") != "whole" or not query:
        return None
    if name == "OpenAlex":
        years = list(period_params("openalex", lo, hi).values())
        return fetch_openalex(query, "*", 1, mode=spec.get("param") or "title_and_abstract",
                              timeout=12, filters=years).total
    return fetch_europepmc(period_query("europepmc", query, lo, hi), "*", 1, timeout=12).total


def other_source_counts(strategy: dict[str, Any], year_min: int | None, year_max: int | None,
                        exclude_preprints: bool, europepmc_full_text: bool) -> list[dict[str, Any]]:
    """For each of ESTIMATED_SOURCES the search will query: `source`, `count` (None when it
    could not be counted) and `reason` (`parts`: the search sends it several queries; `failed`:
    it did not answer). Asked at the same time. Never raises."""
    from concurrent.futures import ThreadPoolExecutor

    from .search import live_source_queries
    general = str(strategy.get("general") or "").strip()
    lo, hi = _year(year_min), _year(year_max)
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    specs = live_source_queries(general, None, {"exclude_preprints": exclude_preprints,
                                                "europepmc_full_text": europepmc_full_text})
    asked = [n for n in ESTIMATED_SOURCES if (specs.get(n) or {}).get("how") not in (None, "skipped")]

    def _ask(name: str) -> dict[str, Any]:
        try:
            count = _count_one_source(name, specs[name], lo, hi)
            return {"source": name, "count": count, "reason": None if count is not None else "parts"}
        except Exception as e:                                # noqa: BLE001 - said, not raised
            logger.warning(f"search estimate: {name} did not count ({type(e).__name__})")
            return {"source": name, "count": None, "reason": "failed"}
    if not asked:
        return []
    with ThreadPoolExecutor(max_workers=len(asked)) as pool:
        return list(pool.map(_ask, asked))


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


def _two_figures(n: float) -> int:
    """`n` to two significant figures: a range has no third one to give. PURE."""
    size = 10 ** max(0, len(str(int(n))) - 2)
    return int(round(n / size) * size)


def expected_relevant(pubmed: int | None, others: list[dict[str, Any]], per_source: int,
                      ranked_per_source: int) -> dict[str, Any] | None:
    """The relevant articles to expect (`low`, `high`), from what each database announces:
    RELEVANT_SHARE of the records PubMed, Europe PMC and OpenAlex would bring, each within
    `per_source`, OpenAlex's most relevant full texts (`ranked_per_source`) included.
    `complete` is False when one of the three could not be counted: the range may then be too
    low. None when nothing was counted, or nothing found. PURE."""
    counts = {o["source"]: o["count"] for o in others}
    three = (pubmed, counts.get("EuropePMC"), counts.get("OpenAlex"))
    found = sum(min(n, per_source) for n in three if n)
    if not found:
        return None
    if counts.get("OpenAlex") is not None:
        found += ranked_per_source
    low, high = (_two_figures(found * share) for share in RELEVANT_SHARE)
    return {"low": low, "high": high, "complete": all(n is not None for n in three)}


@app.post("/search/estimate")
def post_search_estimate(payload: SearchEstimateIn, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """What the search of a review not yet created would find in PubMed, and the limits it
    runs under, for the summary of the creation wizard. `pubmed` is None, with `pubmed_error`
    saying why in a sentence, when PubMed did not answer: the summary then says it could
    not count, never zero. `relevant` is the range of articles the review would have to read
    (`expected_relevant`), `read_per_minute` how fast a pipeline gets through them, and
    `auto_read_max` how many it reads without asking: above, its paid steps wait for a chosen
    threshold (`enrich_gate`). The summary makes a duration and a cost of the three."""
    from .scenario_store import pipeline_auto_enrich_max
    from .sources import pubmed_esearch, search_limits
    strategy = {"general": payload.general, "pubmed": payload.pubmed, "input_kind": payload.input_kind,
                "pubmed_by": payload.pubmed_by}
    term, fallback = pubmed_estimate_terms(strategy, payload.year_min, payload.year_max,
                                           payload.exclude_preprints)
    others = other_source_counts(strategy, payload.year_min, payload.year_max,
                                 payload.exclude_preprints, payload.europepmc_full_text)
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
    return {"pubmed": count, "pubmed_error": error, "others": others,
            "per_source": limits["per_source"], "budget_s": limits["budget_s"],
            "relevant": expected_relevant(count, others, limits["per_source"], limits["ranked_per_source"]),
            "read_per_minute": READ_PER_MINUTE, "auto_read_max": pipeline_auto_enrich_max()}


# ── The terms that widen a strategy ─────────────────────────────────────────
#: Above this many terms the strategy is a librarian's, written term by term: nothing is asked.
WIDEST_MAX_TERMS = 40
#: A term is named when the strategy finds at least this share fewer records without it.
WIDEST_MIN_SHARE = 0.15
#: How many are named, the widest first.
WIDEST_SHOWN = 5


class WidestTermsIn(BaseModel):
    """`POST /search/widest-terms`: the strategy and its period."""
    general: str = Field(..., min_length=1, max_length=20000)
    year_min: int | None = None
    year_max: int | None = None


def strategies_without_each_term(general: str) -> tuple[str, list[tuple[str, str]]]:
    """(the strategy for PubMed on titles and abstracts, [(term, the same strategy without
    that term)]): one entry per term of an OR group, the only terms that widen, but the one
    written first, which is the concept the group is about (COVID-19 brings most of a
    COVID-19 search, and is not a term to take out). A term met in several groups is taken
    out of all of them. ("", []) when the text is not a boolean.
    PURE."""
    from .search import (_boolean_to_pubmed_tiab, _looks_boolean, _parse_boolean_ast,
                         _portable_boolean, _positive_boolean, _tokenize_boolean)
    portable = _portable_boolean(general or "")
    if not (portable and _looks_boolean(portable)):
        return "", []
    try:
        ast = _positive_boolean(_parse_boolean_ast(_tokenize_boolean(portable)), keep_not=True)
    except Exception:                                         # noqa: BLE001 - nothing to name
        return "", []
    whole = _boolean_to_pubmed_tiab(ast) or ""
    names: list[str] = []
    heads: set[str] = set()
    typed = portable.lower()

    def _bare(name: str) -> str:
        return name.removesuffix("[tiab]").strip('"')

    def _collect(node) -> None:
        if node[0] not in ("and", "or"):
            return
        terms = [n for n in (_boolean_to_pubmed_tiab(c) for c in node[1] if c[0] == "term") if n]
        if node[0] == "or" and terms:
            # The tree sorts its terms: the first is read in the strategy as written.
            heads.add(min(terms, key=lambda n: (typed.find(_bare(n)) + 1) or len(typed) + 2))
            names.extend(n for n in terms if n not in names)
        for child in node[1]:
            _collect(child)

    def _without(node, name: str):
        if node[0] == "term":
            return None if _boolean_to_pubmed_tiab(node) == name else node
        if node[0] == "not":
            return node
        kids = [k for k in (_without(c, name) for c in node[1]) if k is not None]
        # A group emptied by the removal empties the AND it conditions, never widens it.
        if not kids or (node[0] == "and" and len(kids) < len(node[1])):
            return None
        return kids[0] if len(kids) == 1 else (node[0], kids)

    if ast is None or not whole:
        return "", []
    _collect(ast)
    out = []
    for name in names:
        if name in heads:
            continue
        rest = _without(ast, name)
        rendered = _boolean_to_pubmed_tiab(rest) if rest is not None else None
        if rendered:
            out.append((_bare(name), rendered))
    return whole, out


@app.post("/search/widest-terms")
def post_widest_terms(payload: WidestTermsIn, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The terms of a strategy that bring the most PubMed records nothing else in it brings:
    how many the strategy finds on titles and abstracts (`total`), and for each of the widest
    how many it would no longer find without it (`only`). `terms` is empty when no term stands
    out, when the strategy has more than WIDEST_MAX_TERMS terms (`skipped`), or when PubMed did
    not answer (`failed`). The reviewer decides: nothing is removed from the strategy."""
    from .search import pubmed_source_term
    from .sources import pubmed_esearch
    lo, hi = _year(payload.year_min), _year(payload.year_max)
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    whole, without = strategies_without_each_term(payload.general)
    out: dict[str, Any] = {"total": None, "terms": [], "skipped": len(without) > WIDEST_MAX_TERMS,
                           "failed": False}
    if not whole or not without or out["skipped"]:
        return out

    def _count(term: str) -> int:
        return int(pubmed_esearch(pubmed_source_term(term, lo, hi), 0, 0, timeout=15).get("count") or 0)
    try:
        total = out["total"] = _count(whole)
        found = [{"term": name, "only": max(0, total - _count(rest))} for name, rest in without] if total else []
    except Exception as e:                                    # noqa: BLE001 - said, not raised
        logger.warning(f"widest terms: PubMed did not count ({type(e).__name__})")
        out["failed"] = True
        return out
    named = [f for f in found if f["only"] >= WIDEST_MIN_SHARE * total]
    out["terms"] = sorted(named, key=lambda f: -f["only"])[:WIDEST_SHOWN]
    return out


# ── The eligibility pre-screen ───────────────────────────────────────────────
#: The checks of the pre-screen, in the order the interface names them.
ELIGIBILITY_CHECKS: tuple[str, ...] = ("period", "language", "design")


def design_key_sql(raw: str | None = None) -> str:
    """The vocabulary key of a design (`key_case`, a long CASE that repeats its input in every
    WHEN). Over `raw`, a lower-cased raw design a grouping already read; by default over the
    record `d`, whose raw design (`raw_design_sql`, itself several CASEs) is read ONCE in a
    fenced sub-select (`OFFSET 0` keeps the planner from writing it back into every WHEN).
    PURE."""
    if raw is not None:
        return key_case(raw)
    return (f"(SELECT {key_case('el_d.raw')}"
            f" FROM (SELECT lower({raw_design_sql('d')}) AS raw OFFSET 0) el_d)")


def eligibility_checks_sql(criteria: dict[str, Any] | None, *, year: str = "d.year",
                           language: str = "d.language_iso",
                           design: str | None = None) -> tuple[dict[str, str], dict[str, Any]]:
    """({check: SQL that reads 'pass', 'fail' or 'unknown'}, the parameters they bind), for
    the criteria the review set: none for a criterion it left open. `year`, `language` and
    `design` are the expressions to read (`design`: a LOWER-CASED raw design, by default the
    record's, `design_key_sql`), so that the corpus reads them on its rows and the pre-screen
    on its groups. The position of the design's key in the criterion's list (the list, then
    'not_stated') says pass, unknown or fail. PURE."""
    crit = normalise_eligibility(criteria) or {}
    checks: dict[str, str] = {}
    params: dict[str, Any] = {}
    lo, hi = crit.get("year_min"), crit.get("year_max")
    if lo is not None or hi is not None:
        inside = " AND ".join([*([f"{year} >= :el_year_min"] if lo is not None else []),
                               *([f"{year} <= :el_year_max"] if hi is not None else [])])
        checks["period"] = (f"(CASE WHEN {year} IS NULL THEN 'unknown'"
                            f" WHEN {inside} THEN 'pass' ELSE 'fail' END)")
        params.update({k: v for k, v in (("el_year_min", lo), ("el_year_max", hi)) if v is not None})
    langs = list(crit.get("languages") or [])
    if langs:
        params["el_languages"] = [*langs, "?"]
        checks["language"] = (f"(CASE COALESCE(array_position(CAST(:el_languages AS text[]),"
                              f" COALESCE({language}, '?')), 0)"
                              f" WHEN 0 THEN 'fail' WHEN {len(langs) + 1} THEN 'unknown' ELSE 'pass' END)")
    designs = list(crit.get("study_designs") or [])
    if designs:
        params["el_designs"] = [*designs, "not_stated"]
        checks["design"] = (f"(CASE COALESCE(array_position(CAST(:el_designs AS text[]),"
                            f" {design_key_sql(design)}), 0)"
                            f" WHEN 0 THEN 'fail' WHEN {len(designs) + 1} THEN 'unknown' ELSE 'pass' END)")
    return checks, params


def eligibility_verdict(checks: dict[str, str | None]) -> str | None:
    """'fails' when a check fails, else 'uncertain' when one could not be read, else 'meets';
    None when nothing was checked (a review without criteria). PURE."""
    values = [v for v in checks.values() if v is not None]
    if not values:
        return None
    if "fail" in values:
        return "fails"
    return "uncertain" if "unknown" in values else "meets"


def record_eligibility(row: dict[str, Any], checks: tuple[str, ...]) -> dict[str, Any] | None:
    """What the corpus says of one record: its verdict, each check's answer, and the design's
    key, from the `el_<check>` and `el_design_key` columns of its row. None without criteria.
    PURE."""
    if not checks:
        return None
    answers = {c: row.get(f"el_{c}") for c in checks}
    return {"verdict": eligibility_verdict(answers), "checks": answers,
            "design": row.get("el_design_key") if "design" in checks else None}


def eligibility_filter_sql(criteria: dict[str, Any] | None, check: str) -> tuple[str, dict[str, Any]]:
    """(the condition "this record fails `check`", its parameters): the corpus filter and the
    bulk exclusion's criterion. 422 for a check the pre-screen does not know, or one the
    review did not set."""
    from fastapi import HTTPException
    if check not in ELIGIBILITY_CHECKS:
        raise HTTPException(status_code=422, detail=f"eligibility must be one of {', '.join(ELIGIBILITY_CHECKS)}")
    checks, params = eligibility_checks_sql(criteria)
    if check not in checks:
        raise HTTPException(status_code=422, detail=say(
            f"This review sets no {check} criterion.",
            {"period": "Cette revue ne fixe pas de période.",
             "language": "Cette revue ne fixe pas de langue.",
             "design": "Cette revue ne fixe pas de type d'étude."}[check]))
    return f"{checks[check]} = 'fail'", params


def eligibility_phrase(criteria: dict[str, Any] | None, check: str) -> str:
    """The review's criterion `check` in the words of the PRISMA reason its bulk exclusion
    records, in English as PRISMA reports: "2010-2024", "from 2010" or "until 2024"; "en, fr";
    "Randomized controlled trial, Cohort". Empty for a criterion the review did not set. PURE."""
    crit = normalise_eligibility(criteria) or {}
    if check == "period":
        lo, hi = crit.get("year_min"), crit.get("year_max")
        if lo is not None and hi is not None:
            return f"{lo}-{hi}"
        return f"from {lo}" if lo is not None else f"until {hi}" if hi is not None else ""
    if check == "language":
        return ", ".join(crit.get("languages") or [])
    if check == "design":
        return ", ".join(STUDY_TYPES[k]["en"] for k in crit.get("study_designs") or [])
    return ""


def eligibility_prescreen_sql(checks: dict[str, str]) -> str:
    """The records still to decide, counted by the answers of `checks` and by whether they wait
    in the screening queue (`in_queue`, `to_screen_sql` at the review's threshold). The rows are
    grouped first by what the checks read (the year, the language, the raw design, read ONCE a
    row), then the checks run on those groups, so that the design's vocabulary, a long CASE,
    runs once a group and not once a row. PURE."""
    from .scenario_store import (not_duplicate_sql, scenario_threshold_sql, to_screen_sql,
                                 undecided_sql)
    names = [c for c in ELIGIBILITY_CHECKS if c in checks]
    cols = ", ".join(f"{checks[c]} AS el_{c}" for c in names)
    keys = ", ".join(f"el_{c}" for c in names)
    return f"""
        SELECT {keys}, g.in_queue, SUM(g.n)::bigint AS n
        FROM (
            SELECT d.year, d.language_iso, lower({raw_design_sql('d')}) AS raw_design,
                   {to_screen_sql('d', 'ars', f"({scenario_threshold_sql(':sid')})")} AS in_queue,
                   COUNT(*) AS n
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')} AND {undecided_sql('d', 'ars')}
            GROUP BY 1, 2, 3, 4
        ) g
        CROSS JOIN LATERAL (SELECT {cols}) c
        GROUP BY {keys}, g.in_queue
    """


def tally_prescreen(rows: list[dict[str, Any]], names: list[str]) -> dict[str, Any]:
    """The counts the Records step shows, from the groups of `eligibility_prescreen_sql`: for
    the records still to decide and for those in the queue, how many meet the criteria, fail
    them, or are uncertain, and per check how many fail it and how many it cannot read. PURE."""
    def empty() -> dict[str, Any]:
        return {"total": 0, "meets": 0, "fails": 0, "uncertain": 0,
                "by_check": {c: {"fail": 0, "unknown": 0} for c in names}}
    out = {"undecided": empty(), "queue": empty()}
    for r in rows:
        n = int(r["n"] or 0)
        answers = {c: r[f"el_{c}"] for c in names}
        verdict = eligibility_verdict(answers) or "meets"
        for scope in ("undecided", "queue") if r["in_queue"] else ("undecided",):
            t = out[scope]
            t["total"] += n
            t[verdict] += n
            for c, a in answers.items():
                if a in ("fail", "unknown"):
                    t["by_check"][c][a] += n
    return out


@app.get("/user-scenarios/{scenario_id}/eligibility-prescreen")
def get_eligibility_prescreen(scenario_id: str) -> dict[str, Any]:
    """The eligibility pre-screen of a review: its criteria, and its records still to decide,
    all of them and those in the screening queue, counted by verdict and by check. One grouped
    statement, no model. `criteria` is null, with nothing counted, for a review created without
    criteria. A language not classified yet is unknown: the classification is started, as by
    the corpus filters (`languages_pending` says how many records wait for it)."""
    from .bulk_screening import _unclassified, languages_classifying, maybe_classify_languages
    from .core import may_spend
    from .scenario_store import _get_user_scenario_or_404
    row = _get_user_scenario_or_404(scenario_id)
    criteria = normalise_eligibility(row.get("eligibility"))
    if not criteria:
        return {"scenario_id": scenario_id, "criteria": None, "checks": []}
    checks, params = eligibility_checks_sql(criteria, year="g.year", language="g.language_iso",
                                            design="g.raw_design")
    names = [c for c in ELIGIBILITY_CHECKS if c in checks]
    if not names:
        return {"scenario_id": scenario_id, "criteria": criteria, "checks": []}
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL jit = off"))
        rows = [dict(r) for r in conn.execute(text(eligibility_prescreen_sql(checks)),
                                              {"sid": scenario_id, **params}).mappings().all()]
        pending = _unclassified(conn, scenario_id) if "language" in names else 0
    if pending and may_spend():
        maybe_classify_languages(scenario_id)
    return {"scenario_id": scenario_id, "criteria": criteria, "checks": names,
            **tally_prescreen(rows, names),
            "languages_pending": pending,
            "languages_classifying": bool(pending) and languages_classifying(scenario_id)}
