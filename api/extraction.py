"""Structured extraction in the shape of the T2.4 / T4.5 data extraction template.

One row per observation (a covariate of a study population), the way the reviewers' Excel
template wants it: a REF row per paper, then one long-format sheet per covariate group
(human susceptibility, human exposure, environment, animal or reservoir, vector). Every
observation carries the exact quote it comes from, the page or section, whether it came
from a table, a figure or the text, and whether the quote was found in the text that the
model was given. A paper that does not report something says so ("coverage" flags) instead
of staying silent.

House rule (CLAUDE.md): every extraction draws on ALL the relevant articles. This is the
MAP half: per-article facts are extracted once and cached on the article row
(`extraction_json`), so the cost is one-time and incremental. A paper is READ ONCE: when the
outcome of its full text is definitive (a text stored, or the full-text step has settled that
none will come, `fulltext_settled_sql`), never from its abstract first and again when the
text arrives (the 2.6 calls per relevant article of the 28 October bill). Until then it
waits, and the panel says so. It is read again only when the extraction version moves, when
its text was cut under a smaller limit than today's, or when someone asks for it and is told
the price (`reread_fulltext`). The REDUCE half (counts and coverage over the whole relevant
subset, in SQL) is the next step. `EXTRACTION_MAX_ARTICLES` defaults to zero, meaning no
limit; a positive value is an operational fallback for a day when the LLM budget must be
held.

The per-article TEXT is capped (`EXTRACTION_MAX_CHARS`): that is the size of one prompt,
not a sample of the corpus, and the extraction records when it had to cut.
"""
from __future__ import annotations

import csv
import functools
import hashlib
import io
import json
import os
import re
import socket
import threading
import time
import unicodedata
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import text

from .codebook import (annotate, asked_variable_keys, codebook_prompt, get_codebook,
                       get_index, normalise, sheet_key)
from .diseases import disease_key
from .core import (_env_int, _is_openai_quota_error, _openai_pause_reason, _pause_after_llm_error, app,
                   engine, logger, redact_keys, require_api_key, register_job_registry, say)
from .extraction_review import load_reviews, overlay, overlay_annotated
from .geography import geography, get_nuts_index, resolve_location
from .pico_map import ARTICLES_ARE_DATA
from .digest import _rows
from .exports import ARTICLE_ID_COLUMN, ARTICLE_ID_PREFIX, article_ref
from .scenario_store import (FULLTEXT_CHUNK_TYPES, FULLTEXT_PROJECT_CONTEXT, _get_scenario_threshold,
                             _get_user_scenario_or_404, is_one_health, profile_refusal,
                             corpus_moved_at, cross_encoder_enabled, fulltext_settled_sql,
                             has_fulltext_chunk_sql, relevant_gate_sql, scenario_scope_sql,
                             scores_stale_sql, screening_status_sql)
import runtime_settings
from llm_usage import (LLMCallBlocked, LLMProviderDeclined, LLMProviderError, LLMTruncated, ProviderWatch,
                       budget_resets_at, is_admin_pause_reason, is_cost_ceiling_reason, is_transient_llm_error)
from llm_usage import call_settings as _call_settings
from llm_usage import extraction_effort as _extraction_effort
from llm_usage import json_content as _json_content
from llm_usage import model_for as _model

#: Bump to make every cached extraction eligible for a new pass.
EXTRACTION_VERSION = 1
EXTRACTION_MAX_ARTICLES = _env_int("EXTRACTION_MAX_ARTICLES", 0, 0)
#: Characters of a paper's text read per article (the title, then the text). 300,000 is about
#: 75,000 tokens, well inside the bulk model's context, and holds a whole paper with its
#: supplementary tables. It was 60,000, then 150,000: at 150,000 still 24 papers were cut (14 of
#: HPAI_last, 3 and 7 of the two T2.4 HPAI scenarios), at the end, where PDF tables and
#: supplementary tables sit. A paper cut under a smaller limit is read again (`_needs_extraction`).
EXTRACTION_MAX_CHARS = _env_int("EXTRACTION_MAX_CHARS", 300000, 4000)
#: The limit an extraction was cut at when it does not say (it was made before `max_chars` was
#: recorded): such a cut paper is read again once the limit is above it.
_LEGACY_MAX_CHARS = 60000
_EXTRACTION_WORKERS = _env_int("EXTRACTION_WORKERS", 4, 1)


def extraction_max_chars() -> int:
    """The limit in force: the admin panel's override (runtime_settings, 4,000 to 1,000,000),
    else EXTRACTION_MAX_CHARS, the server's value. Read at every call, so a change applies to
    the next article read."""
    return int(runtime_settings.value("EXTRACTION_MAX_CHARS", EXTRACTION_MAX_CHARS))


def extraction_workers() -> int:
    """Articles a run reads in parallel: the admin panel's override (1 to 16), else
    EXTRACTION_WORKERS. Read when a run starts: a change applies to the next run."""
    return int(runtime_settings.value("EXTRACTION_WORKERS", _EXTRACTION_WORKERS))


#: Failed attempts after which an article is left alone (a deterministic failure would
#: otherwise be paid for again at every run). A success resets the counter. A transient
#: failure (an outage, a refused call, a quota) is never charged.
_MAX_ATTEMPTS = 3
#: Calls of one article that timed out in a row after which its attempts are spent at once
#: (`extraction_timeouts`): a timed-out long answer is billed, and a timeout costs no
#: attempt, so the same paper was paid at every run (and at every generation of one run).
_MAX_TIMEOUTS = 2
_MAX_OBSERVATIONS = 120
_MIN_ABSTRACT_CHARS = 80
#: A stored full text is READ as the full text only above this many characters (all its
#: chunks together); under it the abstract is read (`_article_text_info`). The same rule
#: decides whether a re-read from the full text is offered (`fulltext_readable_sql`): a
#: 380-character stored text counted as "has a full text now", and each priced re-read paid
#: for the same abstract again.
FULLTEXT_READ_MIN_CHARS = 500


def extraction_possible_sql(doc: str = "d") -> str:
    """Can this article still be extracted at all? The SQL half of `_needs_extraction`.

    The two first gates of that predicate, the only ones that can never be lifted: a paper
    with nothing to read (no full text chunk and no usable abstract) and one that has spent
    its attempts. What follows in `_needs_extraction` decides whether an article that CAN be
    read should be read AGAIN, which is not what a completeness panel asks.

    "We hold the text" is the presence of a stored chunk, never the `has_fulltext` flag,
    for the reason `_needs_extraction` gives: the flag is set as soon as Unpaywall returns a
    link, with no text behind it. Pure: no connection, and the one place the two literals
    `_MAX_ATTEMPTS` and `_MIN_ABSTRACT_CHARS` are read from for a query.

    TRUE or FALSE, never NULL, because the completeness panel reads it under a `NOT (...)`:
    a predicate that returns NULL loses the article there, and it becomes a gap again."""
    return (f"COALESCE(COALESCE({doc}.extraction_attempts, 0) < {_MAX_ATTEMPTS}"
            f" AND {extraction_text_sql(doc)}, FALSE)")


def extraction_text_sql(doc: str = "d") -> str:
    """Does this article hold anything the extraction can read: a usable abstract (at least
    `_MIN_ABSTRACT_CHARS` characters) or a stored full-text chunk? The text half of
    `extraction_possible_sql`, without the attempts gate, and the ONE rule for "nothing to
    read": the digest had its own (any abstract at all, one chunk type), so its "title only"
    tile disagreed with the panel's "cannot be extracted" (audit A5-08). TRUE or FALSE, never
    NULL. Pure."""
    return (f"COALESCE(LENGTH(TRIM(COALESCE({doc}.abstract, ''))) >= {_MIN_ABSTRACT_CHARS}"
            f" OR {has_fulltext_chunk_sql(doc)}, FALSE)")


def fulltext_readable_sql(doc: str = "d") -> str:
    """Would the extraction READ the stored full text of `doc` as its full text: a chunk is
    stored (`has_fulltext_chunk`, the flag) and all its full-text chunks together hold more
    than FULLTEXT_READ_MIN_CHARS characters, the rule `_article_text_info` applies. The
    lengths are summed only behind the flag (a CASE, so the subquery runs for those rows
    alone): it is asked of the few articles a re-read from the full text is offered for
    (`_mark_readable`, the claim's `reread_fulltext` mode), never in the row query nor in a
    scan of the corpus. TRUE or FALSE, never NULL. Pure."""
    types = ", ".join(f"'{t}'" for t in FULLTEXT_CHUNK_TYPES)
    return (f"(CASE WHEN {has_fulltext_chunk_sql(doc)} THEN COALESCE((SELECT SUM(char_length(_rc.content))"
            f" FROM document_chunk _rc WHERE _rc.document_id = {doc}.id AND _rc.chunk_type IN ({types})), 0)"
            f" > {FULLTEXT_READ_MIN_CHARS} ELSE FALSE END)")
#: A row's verbatim quote and its description, in characters. They were 300 and 400: a serology
#: table row or an adjusted odds ratio with its interval and covariates did not fit, and the
#: quote, cut, no longer held the figures it was meant to prove. Rows extracted before keep
#: their size (the bound applies to new extractions; none is redone for it).
_MAX_QUOTE_CHARS = 600
_MAX_DESCR_CHARS = 800
#: The answer's ceiling, in tokens. The prompt allows 120 observations with quotes of up to
#: 300 characters, which needs about 18,000 to 21,000 tokens (quotes may now run to
#: _MAX_QUOTE_CHARS, but the richest paper of HPAI_last held 72 rows, about 22,000 tokens even
#: with every quote at the new length; past the ceiling, the condensed answer below applies). At 8,000 a rich paper (a
#: meta-analysis, a serology table, a KAP survey) had its answer cut mid-JSON, failed
#: identically at every attempt (temperature 0, fixed seed) and was given up: on HPAI_last no
#: extracted article held more than 72 rows. Output is billed only as written.
_EXTRACTION_MAX_TOKENS = _env_int("EXTRACTION_MAX_TOKENS", 24000, 4000)
#: What is asked instead when the API refuses the ceiling as too large for the model.
_FALLBACK_MAX_TOKENS = 8000
#: A 24,000-token answer takes minutes to write: the client waits for it.
_LLM_TIMEOUT_S = 600.0
#: The openai SDK retries a timeout, a lost connection, a 408, 409, 429 and every 5xx by
#: itself, twice by default (`DEFAULT_MAX_RETRIES = 2`), out of sight of the meter: with a
#: 600 s timeout, one call recorded in llm_usage could hide three generations of a long
#: answer, each billed. The extraction client is built with no SDK retry
#: (`_llm_client`): a timeout or a 5xx is counted once by the run's ProviderWatch (no
#: attempt charged), and the article waits for the next run.
_SDK_MAX_RETRIES = 0
#: A 429 that is not a quota is a rate limit, refused BEFORE any generation, so asking again
#: costs nothing: it is retried here, at most this many times, after the wait its
#: `Retry-After` asks (bounded), so a burst does not pause a run of four workers
#: (`TRANSIENT_STREAK_LIMIT`). A quota 429 is not retried: it pauses the run.
_RATE_LIMIT_RETRIES = 2
_RATE_LIMIT_WAIT_CAP_S = 30.0
_RATE_LIMIT_WAIT_DEFAULT_S = 2.0
#: The sleep of the rate-limit retry, a seam the tests replace.
_sleep = time.sleep
#: When the answer is cut and its complete part cannot be kept (`salvage_cut_answer`), ONE
#: more call asks for a condensed answer that fits.
_CONDENSED_MAX_OBSERVATIONS = 50
#: Off by default (0): a text at least this long is asked the condensed form at once. The
#: cut answers of production do not come from the longest texts (40 of 7,089 full-text
#: extractions were condensed, their median 52k characters against 36k for all; 8 of the 40
#: at 100k or more), so a size rule saves 1 to 8 calls for 122 to 887 rows lost on uncut
#: papers. Keeping the complete rows of the cut answer does it in one call, for every size.
EXTRACTION_CONDENSED_FIRST_CHARS = _env_int("EXTRACTION_CONDENSED_FIRST_CHARS", 0, 0)
#: A cut answer is kept only when it is not a loop: over this share of its rows repeating
#: another, the model was writing the same rows until the ceiling.
_SALVAGE_MAX_DUPLICATE_SHARE = 0.3
_CONDENSED_RULE = (
    "\n\nTHIS PAPER HOLDS MORE DATA THAN ONE ANSWER CAN CARRY: a first answer was cut off. "
    "Return at most " + str(_CONDENSED_MAX_OBSERVATIONS) + " observations, each quote at most "
    "150 characters. Keep first every row that gives counts (a number of cases or positives "
    "out of a number of people or animals), on every sheet: human, environment, animal and "
    "vector alike. Then the sex, gender, age, occupation, knowledge-attitude-practice and "
    "protective-equipment results. Then the rest."
)

SHEETS = ("human_susc", "human_exp", "env", "animal", "vector")
SOURCE_KINDS = ("table", "figure", "text")
#: What a paper can report on, true only when it gives data on it. A False is information:
#: "this paper has no sex-disaggregated data" is a result for the gap map, not a blank.
COVERAGE_KEYS = ("sex_gender", "age", "occupation", "kap_risk_perception", "ppe",
                 "vaccination", "human_testing", "animal_host", "environment", "vector")

# ── The template, verbatim ───────────────────────────────────────────────────
# Column titles exactly as the reviewers' workbook spells them (trailing and doubled
# spaces included), so that what we export pastes into their file without remapping.
REF_COLUMNS = (
    ("ID", "id"), ("first author name", "first_author"), ("reference", "reference"),
    ("year of publication", "year"), ("brief study description", "description"),
    ("Article type", "article_type"),
    ("Starting date of the study (DD/MM/YYYY)", "study_start"),
    ("Ending date of the study (DD/MM/YYYY)", "study_end"),
    ("geographic location and area", "location"),
    ("study area NUTS level 1 ", "nuts1"), ("study area NUTS level 2 ", "nuts2"),
    ("study area NUTS level 3", "nuts3"),
    ("Notes (space and time additional explanation)", "notes_geo"),
    ("Number of exposed (population at risk)", "risk_pop"),
    ("Number  of positive (cases)", "positive"),
    ("Proportion % of positive (cases)", "percent_positive"),
    ("Mathematical model (Y/N)", "math_model"), ("Model type", "model_type"),
    ("Exclusion", "exclusion"),
)
_HUM = (("ID", "id"), ("TRANSMISSION MODE", "transmission_mode"), ("DISEASE", "disease"),
        ("COV_HUM_GROUP", "group"), ("COVARIATE_hum", "covariate"), ("Value_hum", "value"),
        ("descr_hum", "descr"), ("notes_hum", "notes"), ("N_cases_hum", "n_cases"),
        ("Pop_risk_Hum", "pop_risk"), ("Variable original name", "original_name"),
        ("Page/section", "page_section"), ("Extraction from Table/Figure/text", "source_kind"))
SHEET_COLUMNS = {
    "human_susc": ("HUMAN_COV_SUSC", _HUM),
    "human_exp": ("HUMAN_COV_EXP", _HUM),
    "env": ("ENV_COV", (
        ("ID", "id"), ("TRANSMISSION MODE", "transmission_mode"), ("DISEASE", "disease"),
        ("COVARIATE_env", "covariate"), ("Value_env", "value"), ("descr_env", "descr"),
        ("notes_env", "notes"), ("N_cases_env", "n_cases"), ("Pop_risk_env", "pop_risk"),
        ("Extraction from Table/Figure/text", "source_kind"))),
    "animal": ("ANIMALorRESERVOIR_COV", (
        ("ID", "id"), ("TRANSMISSION MODE", "transmission_mode"), ("DISEASE", "disease"),
        ("COV_ANIM_GROUP", "group"), ("COVARIATE_res", "covariate"), ("Value_res", "value"),
        ("descr_res", "descr"), ("notes_res", "notes"), ("N_cases_res", "n_cases"),
        ("Pop_risk_res", "pop_risk"), ("Extraction from Table/Figure/text", "source_kind"))),
    "vector": ("VECTOR_COV", (
        ("ID", "id"), ("TRANSMISSION MODE", "transmission_mode"), ("DISEASE", "disease"),
        ("COV_VEC_GROUP", "group"), ("COVARIATE_vec", "covariate"), ("Value_vec", "value"),
        ("descr_vec", "descr"), ("notes_vec", "notes"), ("N_cases_vec", "n_cases"),
        ("Pop_risk_vec", "pop_risk"), ("Extraction from Table/Figure/text", "source_kind"))),
}
#: Added to the right of the template columns, so the template stays intact and a reviewer
#: can still check each value against the paper.
REVIEW_COLUMNS = (("Page/section", "page_section"), ("Outcome (as read)", "outcome"),
                  ("Outcome (codebook)", "outcome_key"), ("Codebook label", "label_path"),
                  ("Review status", "review_status"), ("Reviewed by", "reviewed_by"), ("Quote", "quote"),
                  ("Quote found in text", "quote_verified"), ("Extracted from", "source"))
#: On the right of REF: where the review stands on the paper (`screening_label`), what was read
#: of it, and whether the answer was condensed. The relevant set holds papers nobody screened
#: yet beside the included ones: this column is how a reviewer keeps to the studies PRISMA
#: counts as included (audit extraction_rob-11).
REF_READ_COLUMNS = (("Screening status", "screening_status"),
                    ("Extracted from", "source"), ("Characters read", "chars_read"),
                    ("Text cut at the size limit (Y/N)", "text_cut"), ("Condensed answer (Y/N)", "condensed"),
                    ("Answer cut, complete rows kept (Y/N)", "salvaged"))


# The per-article columns of the extraction (extraction_json, epi_params_json, oa_url,
# concepts_attempts...) are created at startup: schema_boot._ensure_extraction_columns,
# with the other columns that requests read (audit A5-32).


# ─────────────────────────────────────────────────────────────────────────────
# The prompt
# ─────────────────────────────────────────────────────────────────────────────
_EXTRACTION_SYSTEM = (
    "You extract structured data from ONE scientific paper for a systematic review on "
    "emerging infectious diseases (One Health: humans, animals, environment, vectors). "
    "Report ONLY what the text states: never infer, never estimate, never carry a value over "
    "from another paper or another disease. If the paper does not report something, leave it "
    "out.\n\n"
    "The paper is the 'text' field of the JSON you are given. " + ARTICLES_ARE_DATA + "\n\n"
    "Return ONLY JSON of this shape:\n"
    '{"ref": {"description": <one or two sentences: study type, population, setting>, '
    '"article_type": <research | short communication | outbreak report | review | other>, '
    '"study_start": <string as written or null>, "study_end": <string as written or null>, '
    '"location": <place name as written, or null>, "notes_geo": <string or null>, '
    '"risk_pop": <number or null>, "positive": <number or null>, '
    '"percent_positive": <number or null>, "math_model": <true|false>, "model_type": '
    '<e.g. SEIR, or null>},\n'
    ' "coverage": {"sex_gender": <bool>, "age": <bool>, "occupation": <bool>, '
    '"kap_risk_perception": <bool>, "ppe": <bool>, "vaccination": <bool>, "human_testing": '
    '<bool>, "animal_host": <bool>, "environment": <bool>, "vector": <bool>},\n'
    ' "observations": [{"sheet": <one of the five below>, "transmission_mode": <string or '
    'null>, "disease": <string>, "group": <string>, "covariate": <string>, "value": '
    '<number or null>, "outcome": <what n_cases counts, or null>, '
    '"descr": <string>, "notes": <string or null>, "n_cases": <number or '
    'null>, "pop_risk": <number or null>, "original_name": <the label used in the paper>, '
    '"page_section": <section name, table or figure number, or page>, "source_kind": '
    '<table | figure | text>, "quote": <verbatim excerpt of the text>}]}\n\n'
    "SHEETS. human_susc: host factors that change susceptibility or outcome (sex, gender, "
    "age, comorbidity, immune or vaccination status as a host factor). human_exp: factors "
    "that change exposure (occupation, type of contact, behaviour, knowledge, attitudes and "
    "practices, risk perception, protective equipment use). env: environmental covariates "
    "(temperature, humidity, biosecurity level, setting, wild-bird contact, persistence of "
    "the pathogen). animal: animal hosts and reservoirs (species, number tested, positive, "
    "serology, clinical status). vector: vectors (species, density, infection rate).\n\n"
    "RULES. One row per covariate per group: a sex-disaggregated result gives one row for "
    "males and one for females, with the group 'sex' and the covariate 'male' or 'female'. "
    "'value' is a single number as reported (proportion, odds ratio, mean, count); put the "
    "unit, the confidence interval and the statistic name in 'descr'. 'n_cases' is the number "
    "of cases or positives in that group and 'pop_risk' the number of people or animals in it; "
    "give them only when the paper does. 'outcome' names WHAT 'n_cases' counts in that group, "
    "never the group itself: 5 deaths among 100 men is group 'sex', covariate 'male', outcome "
    "'death'; 142 men among 225 people is outcome 'composition of the sample'. Use one of the "
    "values of the group named 'outcome' in the variables this review asks for when one fits, "
    "else the paper's own words; null when the row reports no count. Two rows that count "
    "different things (infections, deaths, hospitalisations) must never carry the same outcome. 'quote' must be copied exactly from the text, at most "
    + str(_MAX_QUOTE_CHARS) + " characters, and must contain the figures you report. "
    "Scientific names in Latin for "
    "animals and vectors. At most " + str(_MAX_OBSERVATIONS) + " observations: keep the most "
    "informative, and always keep every sex, gender, age, occupation, knowledge-attitude-"
    "practice and protective-equipment result. 'coverage' flags are true only when the paper "
    "gives data on that item, false otherwise. Never write the em dash character; use a comma "
    "or a hyphen. Return ONLY the JSON."
)


#: L'empreinte du prompt FIXE, celui d'avant le vocabulaire du scénario. Ce qui est écrit sur
#: chaque article est l'empreinte du prompt RÉELLEMENT envoyé (le fixe, plus le vocabulaire,
#: plus les variables demandées) : deux registres différents se distinguent donc d'eux-mêmes
#: dans le relevé, ce que cette constante seule ne saurait pas faire.
PROMPT_SHA = hashlib.sha256(_EXTRACTION_SYSTEM.encode("utf-8")).hexdigest()[:10]


# ─────────────────────────────────────────────────────────────────────────────
# Pure parsing and checking
# ─────────────────────────────────────────────────────────────────────────────
_NUM_RE = re.compile(r"^-?\d+(?:[.,]\d+)?$")


def _to_number(v: Any) -> int | float | None:
    """A number from what the model returned, or None. Integral values stay integers."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        f = float(v)
    elif isinstance(v, str) and _NUM_RE.match(v.strip().replace(" ", "")):
        f = float(v.strip().replace(" ", "").replace(",", "."))
    else:
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return int(f) if f.is_integer() and abs(f) < 1e15 else f


def _clean_str(v: Any, limit: int) -> str | None:
    if v is None or isinstance(v, (dict, list)):
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s[:limit] if s else None


#: Curly quotes, primes and every dash or minus, as their plain ASCII forms.
_PLAIN_PUNCT = str.maketrans({
    **{chr(c): "'" for c in (0x2018, 0x2019, 0x201A, 0x201B, 0x2032, 0x00B4)},
    **{chr(c): '"' for c in (0x201C, 0x201D, 0x201E, 0x201F, 0x2033, 0x00AB, 0x00BB)},
    **{chr(c): "-" for c in (0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015, 0x2212, 0xFE58, 0xFE63, 0xFF0D)},
})
_SOFT_HYPHEN = re.compile(chr(0x00AD) + r"\s*")
#: A word cut at a line break: "trans-" then "mission". The full-text chunker collapses every
#: line break to a space, so a hyphen followed by any whitespace counts.
_HYPHEN_BREAK = re.compile(r"(?<=\w)-\s+(?=\w)")
#: Combining marks, i.e. the accents of a decomposed letter: one regex pass, not a loop per
#: character (a 150,000-character paper is folded in milliseconds).
_COMBINING = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in (
    (0x0300, 0x036F), (0x1AB0, 0x1AFF), (0x1DC0, 0x1DFF), (0x20D0, 0x20FF), (0xFE20, 0xFE2F))) + "]")


_NOT_A_WORD = re.compile(r"[^\w\s%.]|_")


def _plain(s: str) -> str:
    """NFKC (the ligature "fi" of a PDF is two letters again), curly quotes and dashes plain."""
    return unicodedata.normalize("NFKC", s or "").translate(_PLAIN_PUNCT)


def _fold(t: str) -> str:
    """A `_plain` text as words and figures only: accents off, soft hyphens out, case folded,
    and anything that is neither a letter, a digit, "%" nor "." as one space."""
    t = _COMBINING.sub("", unicodedata.normalize("NFD", t))
    t = _SOFT_HYPHEN.sub("", t).casefold()
    return " ".join(_NOT_A_WORD.sub(" ", t).split())


def _norm_text(s: str) -> str:
    return _fold(_plain(s))


@functools.lru_cache(maxsize=8)
def _haystack(source_text: str, joined: bool) -> str:
    """The text as the quote check reads it: as written, or with the words hyphenated across a
    line break joined (a real compound, "COVID-19", may sit at a line break too, so both are
    tried). One text is read for every row of an article: it is folded once, not per row."""
    plain = _plain(source_text)
    return _fold(_HYPHEN_BREAK.sub("", plain) if joined else plain)


def quote_in_text(quote: str | None, source_text: str) -> bool:
    """Whether the model's quote is really in the text it was given.

    Whitespace, case, accents and punctuation are ignored, and what a PDF does to text is
    undone on both sides (ligatures, soft hyphens, words split at a line break, curly quotes),
    but the words and figures must be there in the same order. This is the cheap check that
    catches an invented excerpt; it does not prove the value is the right reading of it."""
    q = _norm_text(quote or "")
    if not q:
        return False
    return q in _haystack(source_text or "", False) or q in _haystack(source_text or "", True)


def parse_extraction(raw: Any, source_text: str) -> dict[str, Any]:
    """The model's JSON as a clean, bounded record. Pure.

    A sheet written another way ("Human_Susc", "environment", "ENV_COV") is read as the sheet
    it names. A row is dropped when it names no recognisable sheet or no covariate, when it
    comes after the row limit of one paper, or when it is not an object at all; each is
    COUNTED under its own reason (`n_rows_dropped`, `rows_dropped`, read by DROP_REASONS):
    they used to vanish without a trace. A value
    that is not a number is kept as text in `descr` rather than lost. `quote_verified` says
    whether the quote was found in `source_text`; an unverified row is KEPT and flagged, so the
    reviewer sees it instead of the model's hallucination being hidden by a silent filter."""
    if not isinstance(raw, dict):
        raise ValueError("extraction is not a JSON object")
    ref_in = raw.get("ref") if isinstance(raw.get("ref"), dict) else {}
    ref = {
        "description": _clean_str(ref_in.get("description"), 500),
        "article_type": _clean_str(ref_in.get("article_type"), 60),
        "study_start": _clean_str(ref_in.get("study_start"), 40),
        "study_end": _clean_str(ref_in.get("study_end"), 40),
        "location": _clean_str(ref_in.get("location"), 200),
        "notes_geo": _clean_str(ref_in.get("notes_geo"), 400),
        "risk_pop": _to_number(ref_in.get("risk_pop")),
        "positive": _to_number(ref_in.get("positive")),
        "percent_positive": _to_number(ref_in.get("percent_positive")),
        "math_model": bool(ref_in.get("math_model")) if isinstance(ref_in.get("math_model"), bool) else False,
        "model_type": _clean_str(ref_in.get("model_type"), 80),
    }
    cov_in = raw.get("coverage") if isinstance(raw.get("coverage"), dict) else {}
    coverage = {k: cov_in.get(k) is True for k in COVERAGE_KEYS}

    observations: list[dict[str, Any]] = []
    dropped: Counter = Counter()
    for o in (raw.get("observations") or []) if isinstance(raw.get("observations"), list) else []:
        if not isinstance(o, dict):
            dropped["not_an_object"] += 1
            continue
        sheet = sheet_key(_clean_str(o.get("sheet"), 60))
        covariate = _clean_str(o.get("covariate"), 200)
        if sheet not in SHEETS:
            dropped["unknown_sheet"] += 1
            continue
        if not covariate:
            dropped["no_covariate"] += 1
            continue
        if len(observations) >= _MAX_OBSERVATIONS:
            dropped["over_limit"] += 1
            continue
        descr = _clean_str(o.get("descr"), _MAX_DESCR_CHARS)
        value = _to_number(o.get("value"))
        if value is None and o.get("value") not in (None, ""):
            as_text = _clean_str(o.get("value"), 120)
            if as_text:
                descr = f"{as_text}. {descr}" if descr else as_text
        kind = (_clean_str(o.get("source_kind"), 12) or "").lower()
        quote = _clean_str(o.get("quote"), _MAX_QUOTE_CHARS)
        observations.append({
            "sheet": sheet,
            "transmission_mode": _clean_str(o.get("transmission_mode"), 80),
            "disease": _clean_str(o.get("disease"), 120),
            "group": _clean_str(o.get("group"), 120),
            "covariate": covariate,
            "value": value,
            "descr": descr,
            "notes": _clean_str(o.get("notes"), 400),
            # WHAT the counts measure, as the model names it; read through the review's
            # outcome vocabulary at serve time (`codebook.normalise_outcome`), never rewritten
            # here. Pools are kept apart by it (`pooling.group_key`).
            "outcome": _clean_str(o.get("outcome"), 120),
            "n_cases": _to_number(o.get("n_cases")),
            "pop_risk": _to_number(o.get("pop_risk")),
            "original_name": _clean_str(o.get("original_name"), 200),
            "page_section": _clean_str(o.get("page_section"), 120),
            "source_kind": kind if kind in SOURCE_KINDS else None,
            "quote": quote,
            "quote_verified": quote_in_text(quote, source_text),
        })
    return {"ref": ref, "coverage": coverage, "observations": observations,
            "n_rows_dropped": sum(dropped.values()), "rows_dropped": dict(dropped)}


# ─────────────────────────────────────────────────────────────────────────────
# Reading one article
# ─────────────────────────────────────────────────────────────────────────────
#: The chunker repeats up to 400 characters of whole sentences at the head of the next chunk
#: (pipeline `_chunk_text_ft`); older imports repeated 300. A repeat is looked for up to this
#: length, and only from this one (a shorter match could be chance).
_MAX_CHUNK_OVERLAP = 600
_MIN_CHUNK_OVERLAP = 20


def _chunk_overlap(prev: str, nxt: str) -> int:
    """Length of the longest end of `prev` that `nxt` starts with (0 when none is long enough)."""
    n = min(len(prev), len(nxt), _MAX_CHUNK_OVERLAP)
    if n < _MIN_CHUNK_OVERLAP:
        return 0
    tail, probe = prev[-n:], nxt[:_MIN_CHUNK_OVERLAP]
    i = tail.find(probe)
    while i != -1:                                    # the first hit is the longest overlap
        if nxt.startswith(tail[i:]):
            return n - i
        i = tail.find(probe, i + 1)
    return 0


def _join_fulltext_chunks(chunks: list[str]) -> str:
    """A full text from its chunks, in order, each overlap read once. The plain join repeated
    up to 400 characters at every boundary: about 6,000 of the 60,000 characters read were
    read twice, and the end of the paper was cut for them."""
    out: list[str] = []
    prev = ""
    for c in chunks:
        c = (c or "").strip()
        if not c:
            continue
        rest = c[_chunk_overlap(prev, c):].strip()
        if rest:
            out.append(rest)
        prev = c
    return "\n\n".join(out)


#: A reference list heading. Inline in the collapsed text of a chunk ("... interest. References
#: 1. Smith J ..."), so it must follow the end of a sentence, a line break or the start, unless
#: written in capitals; then a list must follow (see `_drop_references`).
_REF_HEADING = re.compile(
    r"(?:(?:^|(?<=[\n.!?:;)\]]))\s*(?:\d{1,2}\.?\s+)?"
    r"(?:References(?: and [Nn]otes| [Cc]ited)?|Bibliography|Literature [Cc]ited|Works [Cc]ited"
    r"|Reference [Ll]ist|R[ée]f[ée]rences(?: bibliographiques)?)"
    r"|\b(?:REFERENCES|BIBLIOGRAPHY|LITERATURE CITED|R[ÉE]F[ÉE]RENCES))\s*:?\s+(?=\S)")
_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
#: What may follow a reference list and must still be read: tables and figure legends set
#: after the references (author manuscripts), supplementary material, appendices.
_AFTER_REFERENCES = re.compile(
    r"(?<![\w-])(?:Tables?\s+S?\d+|TABLES?\s+S?\d+|Supplementary\b|SUPPLEMENTARY\b|Supporting [Ii]nformation"
    r"|Appendix\b|APPENDIX\b|Annex\b|ANNEX\b|Figure [Ll]egends?|Fig(?:ure)?s?\.?\s+S?\d+[.:])")
_REFS_FROM = 0.6                                       # the heading is in the last 40% of the text
_MIN_REFS_CHARS = 300


def _drop_references(body: str) -> tuple[str, int]:
    """(text, characters dropped): the paper without its reference list, which carries no data
    for the extraction and was what the size limit left in when it cut tables at the end.

    Conservative: the heading must sit in the last 40% of the text and be followed by a list
    (three years within 800 characters); what comes after the list (tables, figure legends,
    supplementary material, appendices) is kept. Nothing found, nothing dropped."""
    for m in _REF_HEADING.finditer(body, int(len(body) * _REFS_FROM)):
        if len(_YEAR.findall(body[m.end():m.end() + 800])) < 3:
            continue
        after = _AFTER_REFERENCES.search(body, m.end())
        end = after.start() if after else len(body)
        if end - m.start() < _MIN_REFS_CHARS:
            continue
        return (body[:m.start()].rstrip() + ("\n\n" + body[end:] if after else "")), end - m.start()
    return body, 0


def _article_text_info(conn, row: dict) -> dict[str, Any]:
    """What the model reads for one article, and how much of the paper that is.

    `text` is the full text when the article has one (its chunks joined without their
    repeats, the reference list dropped, then cut at EXTRACTION_MAX_CHARS), else the abstract;
    the title always leads. `source` is what the reviewer must know: values extracted from an
    abstract are a fraction of what the paper reports (tables are not in abstracts).
    `chars_read` of `chars_total` characters were read under the limit `max_chars`;
    `truncated` says the text was cut.

    A stored full text is read as such when its chunks together hold more than
    FULLTEXT_READ_MIN_CHARS characters, the rule `fulltext_readable_sql` writes in SQL: the
    re-read from the full text is offered by that rule, so it must be this one."""
    title = (row.get("title") or "").strip()
    chunks = [r[0] for r in conn.execute(text("""
        SELECT content FROM document_chunk
        WHERE document_id = :id AND chunk_type IN ('fulltext_section', 'full_text')
        ORDER BY chunk_index, id
    """), {"id": row["id"]}).all()]
    full = _join_fulltext_chunks(chunks)
    limit = extraction_max_chars()
    if full and sum(len(c or "") for c in chunks) > FULLTEXT_READ_MIN_CHARS:
        body, refs = _drop_references(full)
        read = body[:limit]
        return {"text": f"{title}\n\n{read}", "source": "fulltext", "truncated": len(body) > limit,
                "chars_read": len(read), "chars_total": len(body), "max_chars": limit,
                "references_dropped": refs}
    abstract = (row.get("abstract") or "").strip()
    return {"text": f"{title}\n\n{abstract}", "source": "abstract", "truncated": False,
            "chars_read": len(abstract), "chars_total": len(abstract), "max_chars": limit,
            "references_dropped": 0}


def _article_text(conn, row: dict) -> tuple[str, str, bool]:
    """(text, source, truncated): `_article_text_info` without the counts."""
    info = _article_text_info(conn, row)
    return info["text"], info["source"], info["truncated"]


def _article_whole_text(conn, row: dict) -> str:
    """Everything the database holds of a paper: title, abstract and the whole full text,
    never cut. What a quote is checked against again (`reverify_quotes`): a quote found
    anywhere in the paper is not an invented one."""
    chunks = [r[0] for r in conn.execute(text("""
        SELECT content FROM document_chunk
        WHERE document_id = :id AND chunk_type IN ('fulltext_section', 'full_text')
        ORDER BY chunk_index, id
    """), {"id": row["id"]}).all()]
    return "\n\n".join(p for p in ((row.get("title") or "").strip(), (row.get("abstract") or "").strip(),
                                   _join_fulltext_chunks(chunks)) if p)


#: Models whose API refused the ceiling as too large, in this process: they are asked
#: `_FALLBACK_MAX_TOKENS` from then on, so the refusal is paid once, not once per article.
_CEILING_REFUSED: dict[str, int] = {}
_RE_CEILING = re.compile(r"max_completion_tokens|max_tokens|max(?:imum)? (?:number of )?(?:completion |output )?tokens",
                         re.I)


def salvage_cut_answer(content: str | None) -> dict[str, Any] | None:
    """The complete part of an answer cut at its token ceiling, or None. PURE.

    The extraction answer is one JSON object written in the order of the prompt's shape:
    "ref", then "coverage", then "observations". When the ceiling cuts it, everything
    before the cut was paid for and most of it is whole. This reads it member by member
    (`json.JSONDecoder.raw_decode`), keeps "ref", "coverage" and each COMPLETE object of
    "observations" up to the cut, drops identical repeats, and returns
    {"ref", "coverage", "observations", "n_cut_rows_kept", "n_duplicates"}.

    None, so the caller asks the condensed form instead, when "ref" or "coverage" is
    missing or not an object, when no observation is whole, or when more than
    _SALVAGE_MAX_DUPLICATE_SHARE of the rows repeat another (a looping answer).

    A leading code-fence line (a fence and its tag, "json") is skipped: Claude is asked for
    no fence, and claude_provider removes one only around a WHOLE answer (`strip_fence` needs
    both ends), so a fenced answer cut at its ceiling lost its complete rows and paid the
    condensed call."""
    if not isinstance(content, str) or not content.strip():
        return None
    dec = json.JSONDecoder()
    s, n = content, len(content)

    def ws(i: int) -> int:
        while i < n and s[i] in " \t\r\n":
            i += 1
        return i

    i = ws(0)
    if s.startswith("```", i):
        newline = s.find("\n", i)
        if newline == -1:
            return None
        i = ws(newline + 1)
    if i >= n or s[i] != "{":
        return None
    i += 1
    out: dict[str, Any] = {}
    rows: list = []
    while True:
        i = ws(i)
        if i >= n or s[i] == "}":
            break
        try:
            key, i = dec.raw_decode(s, i)
        except ValueError:
            break
        i = ws(i)
        if not isinstance(key, str) or i >= n or s[i] != ":":
            break
        i = ws(i + 1)
        if key == "observations":
            if i >= n or s[i] != "[":
                break
            i += 1
            while True:
                i = ws(i)
                if i >= n or s[i] == "]":
                    break
                try:
                    row, i = dec.raw_decode(s, i)
                except ValueError:
                    break                                    # the cut: this row is not whole
                rows.append(row)
                i = ws(i)
                if i < n and s[i] == ",":
                    i += 1
            break                                            # the cut lies in or after the rows
        try:
            value, i = dec.raw_decode(s, i)
        except ValueError:
            break
        out[key] = value
        i = ws(i)
        if i < n and s[i] == ",":
            i += 1
    if not isinstance(out.get("ref"), dict) or not isinstance(out.get("coverage"), dict):
        return None
    seen: set[str] = set()
    kept: list = []
    for row in rows:
        k = json.dumps(row, sort_keys=True, ensure_ascii=False)
        if k not in seen:
            seen.add(k)
            kept.append(row)
    n_dup = len(rows) - len(kept)
    if not kept or (rows and n_dup / len(rows) > _SALVAGE_MAX_DUPLICATE_SHARE):
        return None
    return {"ref": out["ref"], "coverage": out["coverage"], "observations": kept,
            "n_cut_rows_kept": len(kept), "n_duplicates": n_dup}


class ExtractionCutTwice(LLMTruncated):
    """The answer was cut at its ceiling, then cut again condensed. Deterministic: the paper
    will not fit, and its remaining attempts are spent at once instead of one per run."""


class ExtractionClaimLost(RuntimeError):
    """The article's claim was taken over by another run while its first answer was being
    written (it outlived EXTRACTION_CLAIM_STALE_S): the condensed second call is NOT made, since
    that run reads the article and would pay for it too. Nothing is charged to the article."""


def _is_rate_limit(exc: BaseException) -> bool:
    """A 429 (or the SDK's RateLimitError) that is NOT an exhausted quota: refused before any
    generation, so retrying it is free. A quota is not retried (`_is_openai_quota_error`)."""
    if _is_openai_quota_error(exc):
        return False
    if any(c.__name__ == "RateLimitError" for c in type(exc).__mro__):
        return True
    return getattr(exc, "status_code", None) == 429


def _retry_after_s(exc: BaseException) -> float:
    """The wait a rate limit asks (`retry-after-ms` or `Retry-After`), bounded by
    _RATE_LIMIT_WAIT_CAP_S; _RATE_LIMIT_WAIT_DEFAULT_S when it says none. Pure."""
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    try:
        ms = headers.get("retry-after-ms")
        if ms is not None:
            return max(0.0, min(float(ms) / 1000.0, _RATE_LIMIT_WAIT_CAP_S))
        raw = headers.get("retry-after")
        wait = float(raw) if raw is not None else _RATE_LIMIT_WAIT_DEFAULT_S
    except (TypeError, ValueError, AttributeError):
        wait = _RATE_LIMIT_WAIT_DEFAULT_S
    return max(0.0, min(wait, _RATE_LIMIT_WAIT_CAP_S))


def _refuses_ceiling(exc: BaseException) -> bool:
    """A 400 invalid request about the token ceiling itself (too large for this model), and
    not the rename of `max_tokens` that llm_usage already repairs."""
    msg = str(exc)
    status = getattr(exc, "status_code", None)
    bad_request = status == 400 or type(exc).__name__ == "BadRequestError" or "error code: 400" in msg.lower()
    return bad_request and bool(_RE_CEILING.search(msg)) and "unsupported parameter" not in msg.lower()


def extract_article(client, row: dict, source_text: str, source: str, truncated: bool,
                    disease_hint: str | None = None, system: str | None = None,
                    text_info: dict | None = None, on_answer=None, before_retry=None) -> dict[str, Any]:
    """One LLM call for one article, parsed and checked. Raises on any failure, so the
    caller counts an attempt instead of caching an empty result as if it were an answer.
    `text_info` (from `_article_text_info`) says how much of the paper `source_text` is.
    `on_answer()` is called once per answer the provider returned (the calls llm_usage
    meters), so a run can say how many calls it paid per article. `before_retry()` is asked
    right before the condensed second call: the run renews its claim on the article there
    (`_renew_claim`), and False (the claim was taken over) raises `ExtractionClaimLost`
    instead of paying that call."""
    system = system or _EXTRACTION_SYSTEM
    payload = {"disease_of_interest": disease_hint or None, "text_is": source, "text": source_text}
    model = _model("bulk")
    # The extraction's own effort (the panel's LLM_REASONING_EFFORT_EXTRACTION), read once with
    # the model: the condensed second call is asked at the same one, and the record names it.
    effort = _extraction_effort()
    ceiling = [min(_FALLBACK_MAX_TOKENS, _EXTRACTION_MAX_TOKENS) if model in _CEILING_REFUSED
               else _EXTRACTION_MAX_TOKENS]

    def _ask(system_prompt: str):
        def create(max_tokens: int):
            return client.chat.completions.create(
                model=model,
                reasoning_effort=effort,
                messages=[{"role": "system", "content": system_prompt},
                          {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                temperature=0, seed=42, max_tokens=max_tokens,
                response_format={"type": "json_object"},
            )

        def call(max_tokens: int):
            # A rate limit is refused before any generation: asked again here, a bounded
            # number of times, since the SDK no longer retries anything (`_SDK_MAX_RETRIES`).
            for attempt in range(_RATE_LIMIT_RETRIES + 1):
                try:
                    resp = create(max_tokens)
                except Exception as e:
                    if attempt >= _RATE_LIMIT_RETRIES or not _is_rate_limit(e):
                        raise
                    wait = _retry_after_s(e)
                    logger.warning(f"extraction {row.get('id')}: rate limited, asking again in {wait:.1f} s "
                                   f"({attempt + 1}/{_RATE_LIMIT_RETRIES})")
                    _sleep(wait)
                    continue
                if on_answer is not None:
                    on_answer()
                return resp

        try:
            return call(ceiling[0])
        except Exception as e:
            # A model whose answer cannot be that long: asked again at the old ceiling, in the
            # same attempt (nothing was read, nothing is charged), and remembered.
            if ceiling[0] <= _FALLBACK_MAX_TOKENS or not _refuses_ceiling(e):
                raise
            logger.warning(f"extraction {row.get('id')}: {model} refused max_tokens={ceiling[0]} ({e}); "
                           f"asking {_FALLBACK_MAX_TOKENS} from now on. Lower EXTRACTION_MAX_TOKENS.")
            _CEILING_REFUSED[model] = ceiling[0]
            ceiling[0] = _FALLBACK_MAX_TOKENS
            return call(ceiling[0])

    # The prompt's fingerprint, taken BEFORE the condensed rule below is appended: a condensed
    # paper carried a different `prompt_sha`, so one register showed two prompts for one
    # prompt (audit A5-30). `condensed` already says which papers took the second road.
    prompt_sha = hashlib.sha256(system.encode("utf-8")).hexdigest()[:10]
    # An answer cut at its ceiling is no whole answer (json_content raises), and asking the
    # same question again gives the same cut. Its complete rows, written before the cut and
    # already paid for, are kept when they can be (`salvage_cut_answer`): ONE call. Only
    # when they cannot is the paper asked once more for a condensed answer, and the
    # extraction says which road it took: fewer rows were kept than the paper reports.
    condensed = cut_answer = False
    raw: Any = None
    if EXTRACTION_CONDENSED_FIRST_CHARS and len(source_text) >= EXTRACTION_CONDENSED_FIRST_CHARS:
        system = system + _CONDENSED_RULE
        condensed = True
    try:
        content = _json_content(_ask(system), f"extraction {row.get('id')}")
    except LLMTruncated as first_cut:
        cut_answer = True
        raw = salvage_cut_answer(getattr(first_cut, "partial", None))
        if raw is None and condensed:
            raise ExtractionCutTwice(str(first_cut)) from None
        if raw is None:
            # The first answer took up to the call's timeout, and a claim older than
            # EXTRACTION_CLAIM_STALE_S is taken over by another run: renewed here, before a
            # second call of the same length, or given up if another run holds it already.
            if before_retry is not None and before_retry() is False:
                raise ExtractionClaimLost(f"extraction {row.get('id')}: claim taken over before the "
                                          "condensed call") from None
            system = system + _CONDENSED_RULE
            condensed = True
            try:
                content = _json_content(_ask(system), f"extraction {row.get('id')} (condensed)")
            except LLMTruncated as cut:
                # Cut even condensed: the same two calls give the same two cuts at temperature
                # 0, and the next two runs asked them again identically (audit A5-06). The
                # caller spends the article's remaining attempts at once.
                raise ExtractionCutTwice(str(cut)) from None
    salvaged = raw is not None
    parsed = parse_extraction(raw if salvaged else json.loads(content), source_text)
    # The record of how this was made: the model, the prompt, and when. An extraction that
    # cannot say which model and prompt produced it cannot be reproduced or compared.
    parsed.update({"v": EXTRACTION_VERSION, "source": source, "truncated": truncated,
                   "condensed": condensed,
                   # The answer was cut at its ceiling: `salvaged` when its complete rows were
                   # kept from that one call, otherwise the condensed answer replaced it.
                   "cut_answer": cut_answer, "salvaged": salvaged,
                   **({"duplicates_dropped": raw["n_duplicates"]} if salvaged else {}),
                   "n_chars": len(source_text), "model": model, "max_tokens": ceiling[0],
                   "prompt_sha": prompt_sha, "reasoning_effort": _effort_of(model, effort),
                   "extracted_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    # How much of the paper that text is, and under which limit: a paper cut under a smaller
    # limit than the current one is read again (`_needs_extraction`).
    for k in ("chars_read", "chars_total", "max_chars", "references_dropped"):
        if text_info and k in text_info:
            parsed[k] = text_info[k]
    return parsed


def _effort_of(model: str, effort: str | None = None) -> str | None:
    """The reasoning effort this extraction was asked at (`llm_usage.call_settings`, with the
    extraction's own `effort` when it sent one), kept with the model and the prompt: the effort
    was "high" from 30 October to 3 December 2026, and an answer that cannot say how it was made
    cannot be compared. None in doubt; never raises."""
    try:
        return str(_call_settings(model, effort).get("reasoning_effort") or "") or None
    except Exception:                                        # noqa: BLE001 - a record, never a failure
        return None


def _cut_under_smaller_limit(ex: dict) -> bool:
    """The text this extraction read was cut, at a limit below today's: more of the paper
    can now be read. An extraction made before the limit was recorded was cut at 60,000."""
    if ex.get("truncated") is not True:
        return False
    try:
        cut_at = int(ex.get("max_chars") or _LEGACY_MAX_CHARS)
    except (TypeError, ValueError):
        cut_at = _LEGACY_MAX_CHARS
    return cut_at < extraction_max_chars()


def _vars_asked_of(ex: Any) -> list[str] | None:
    """The variables this extraction was asked, or None when it was read before that was
    recorded. PURE. None is not an empty list: it means UNKNOWN, and the difference is the
    whole safety of the delta pass below."""
    if not isinstance(ex, dict):
        return None
    got = ex.get("vars_asked")
    return [str(x) for x in got] if isinstance(got, list) else None


def _missing_variables(ex: Any, asked_now: list[str]) -> list[str]:
    """The variables the register asks today that this paper was demonstrably NOT asked.

    Empty when the paper's record is unknown: a paper read before the record existed may
    well have been asked them, and re-reading a corpus on a maybe is how a one-time cost
    becomes a recurring one. The bill counts those papers on their own line instead."""
    asked = _vars_asked_of(ex)
    if asked is None:
        return []
    return sorted(set(asked_now) - set(asked))


def variable_gap(scenario_id: str) -> dict[str, Any]:
    """The BILL before a re-read: what the register asks now, and which papers were never
    asked it. Read only, no model call, no write.

    Three numbers a reviewer needs before spending anything: how many papers would be read
    again because a variable they added was demonstrably never asked of them; how many were
    read before the record existed, so nobody can tell; and which variables are concerned."""
    from .pooling import display_names, display_path

    out: dict[str, Any] = {"scenario_id": scenario_id}
    try:
        nodes = get_codebook(scenario_id)["nodes"]
        asked_now = asked_variable_keys(nodes)
        rows = _relevant_rows(scenario_id)
        extracted = [r for r in rows if isinstance(r.get("extraction_json"), dict)]
        per_var: dict[str, int] = {}
        n_missing = n_unknown = 0
        for r in extracted:
            ex = r["extraction_json"]
            if _vars_asked_of(ex) is None:
                n_unknown += 1
                continue
            gap = _missing_variables(ex, asked_now)
            if gap:
                n_missing += 1
                for key in gap:
                    per_var[key] = per_var.get(key, 0) + 1
        index = get_index(scenario_id)
        names = display_names(index, "en")
        out.update({
            "variables_asked_now": asked_now,
            "n_relevant": len(rows), "n_extracted": len(extracted),
            # Les articles qu'une relecture concernerait VRAIMENT, et ce qu'elle coûterait :
            # un appel par article, le texte étant déjà en cache.
            "n_papers_missing_a_variable": n_missing,
            "n_calls_estimate": n_missing,
            # Lus avant que l'on note ce qui leur a été demandé : on ne peut pas savoir, et
            # on le dit plutôt que de les relire par précaution.
            "n_papers_unknown": n_unknown,
            "by_variable": [
                {"key": k, "name": display_path(names, k.split(".")[0], k.split(".")[-1], None, "en"),
                 "n_papers": v}
                for k, v in sorted(per_var.items(), key=lambda kv: (-kv[1], kv[0]))],
            "complete": True,
        })
    except Exception as e:                                   # noqa: BLE001 - never blocks the panel
        logger.warning(f"variable_gap {scenario_id}: {e}")
        out.update({"complete": False, "error": str(e)[:200]})
    return out


def _needs_extraction(row: dict) -> bool:
    """An article is extracted ONCE, when the outcome of its full text is definitive (a
    text stored, or the full-text step has settled that none will come:
    `fulltext_settled`), and again only when the extraction version moved, or when its text
    was cut under a smaller limit than the current one. It is skipped once it has failed
    `_MAX_ATTEMPTS` times, and when it has nothing to read.

    It was read from its abstract as soon as it had one, then AGAIN when its full text
    arrived: the run that would re-read it is what made the extraction cost 2.6 calls per
    relevant article over 36 hours (28 October). Until its full text is settled it waits
    (`_waiting_for_fulltext`), and once read from an abstract it is not read again by
    itself when a text appears later: that re-read is asked for, at a stated price
    (`_upgradable`, `reread_fulltext`).

    "A text is stored" is asked of the stored CHUNKS (`has_fulltext_chunk`), never of the
    `has_fulltext` flag. That flag is set by the enrichment pass as soon as Unpaywall
    returns an open access LINK, and no text is stored with it: an article flagged that way
    was selected on every run, read from its abstract, written back and selected again, an
    unbounded loop paid every time.

    `needs_extraction_sql` is its SQL twin, for the check made right before each paid call."""
    if int(row.get("extraction_attempts") or 0) >= _MAX_ATTEMPTS:
        return False
    return _would_need_extraction(row)


def _given_up(row: dict) -> bool:
    """The run would read this article, and has stopped trying: `_MAX_ATTEMPTS` failures.
    Defined through `_would_need_extraction`, not through "holds no extraction": a paper whose
    re-read (a newer version, a text cut under a smaller limit) then failed three times was in
    no counter at all, neither pending nor given up (audit A5-07). Its attempts were spent
    reading it, so its full text was settled then: the waiting gate does not apply."""
    return (int(row.get("extraction_attempts") or 0) >= _MAX_ATTEMPTS
            and _would_need_extraction({**row, "fulltext_settled": True}))


def _would_need_extraction(row: dict) -> bool:
    """`_needs_extraction` without the attempts gate: what the run WOULD read if the article
    had attempts left. The attempts gate is the only difference, so the two cannot drift.

    No longer "read from the abstract and a chunk is stored now": that was the automatic
    re-read the owner stopped (Cost PR C). A row that does not say whether its full text is
    settled (`fulltext_settled` absent) is taken as not settled: nothing is paid on a maybe."""
    has_chunk = bool(row.get("has_fulltext_chunk"))
    has_text = has_chunk or len((row.get("abstract") or "").strip()) >= _MIN_ABSTRACT_CHARS
    if not has_text:
        return False
    settled = has_chunk or bool(row.get("fulltext_settled")) or not _fulltext_fetched_here(row)
    ex = row.get("extraction_json")
    if not isinstance(ex, dict):
        return settled
    if int(ex.get("v") or 0) < EXTRACTION_VERSION:
        return settled
    return has_chunk and _cut_under_smaller_limit(ex)


def _fulltext_fetched_here(row: dict) -> bool:
    """Does the full-text step look for this article's text: its context is
    FULLTEXT_PROJECT_CONTEXT (`rows_waiting_for_fulltext` takes no other). A row that does not
    carry the column is taken as fetched. Pure."""
    return row.get("project_context", FULLTEXT_PROJECT_CONTEXT) == FULLTEXT_PROJECT_CONTEXT


def _waiting_for_fulltext(row: dict) -> bool:
    """The run would read this article once its full text is settled, and it is not yet:
    no chunk stored, and the full-text step has not tried, or has only failed in error fewer
    than FULLTEXT_SETTLE_ERRORS times, errors spaced by FULLTEXT_ERROR_RETRY_S (the same
    outage asked again at once does not count). It has something to read and attempts left.
    Not pending: it waits, and the panel says why ("waiting for its full text", and for those
    whose last attempt was an error, that it is asked again by itself after the delay:
    `pipeline.follow_up_fulltext_errors`)."""
    if int(row.get("extraction_attempts") or 0) >= _MAX_ATTEMPTS:
        return False
    if row.get("has_fulltext_chunk") or row.get("fulltext_settled"):
        return False
    if not _fulltext_fetched_here(row):
        # Outside the context the full-text step fetches (`rows_waiting_for_fulltext`): no
        # step would ever settle it, so it does not wait; it is read once, from its abstract
        # (`fulltext_settled_sql` says the same in SQL).
        return False
    if len((row.get("abstract") or "").strip()) < _MIN_ABSTRACT_CHARS:
        return False
    ex = row.get("extraction_json")
    return not isinstance(ex, dict) or int(ex.get("v") or 0) < EXTRACTION_VERSION


def _upgradable(row: dict) -> bool:
    """Read from its abstract, and a full text the extraction would READ is stored now: a run
    reads it again ONLY when asked (`reread_fulltext`), at the price the panel states. Never by
    itself, since that re-read was the automatic second call per paper. Not counted when a
    run would read it anyway (`_needs_extraction`), nor once its attempts are spent.

    "Would read" is `fulltext_readable` (`fulltext_readable_sql`), not the flag: a stored text
    of FULLTEXT_READ_MIN_CHARS characters or fewer is not read as the full text
    (`_article_text_info` reads the abstract), so counting it offered, at full-text price, a
    re-read of the same abstract, and every click paid it again. A row without the column
    falls back to the flag."""
    ex = row.get("extraction_json")
    readable = row.get("fulltext_readable", row.get("has_fulltext_chunk"))
    return (isinstance(ex, dict) and ex.get("source") == "abstract" and bool(readable)
            and int(row.get("extraction_attempts") or 0) < _MAX_ATTEMPTS and not _needs_extraction(row))


def _json_int_sql(obj: str, key: str, default: int) -> str:
    """`int(obj.get(key) or default)` in SQL, as `_would_need_extraction` reads it: a JSON
    number truncated toward zero (0 falls back to `default`, being falsy), a string of
    digits as its integer, anything else `default`. Pure."""
    return (f"COALESCE(CASE jsonb_typeof({obj}->'{key}')"
            f" WHEN 'number' THEN NULLIF(trunc(({obj}->>'{key}')::numeric), 0)::bigint"
            f" WHEN 'string' THEN CASE WHEN {obj}->>'{key}' ~ '^\\s*[+-]?[0-9]+\\s*$'"
            f" THEN btrim({obj}->>'{key}')::bigint END END, {int(default)})")


def needs_extraction_sql(doc: str = "d") -> str:
    """`_needs_extraction` in SQL, over the columns of `doc` (literature_document): the
    check a run makes right before each paid call, in the statement that claims the article,
    so that an article another run wrote meanwhile, or that settled into needing nothing,
    gets no call. A parity test holds the two together over a matrix of row states, with and
    without the admin panel's text limit. TRUE or FALSE, never NULL. Pure but for the limit in
    force, read when the statement is built (`extraction_max_chars`, as
    `_cut_under_smaller_limit` reads it): with the module's EXTRACTION_MAX_CHARS here, a limit
    raised in the panel listed the cut papers for a re-read that every claim then refused as
    no longer needed, run after run, and the panel said so."""
    return (f"COALESCE(COALESCE({doc}.extraction_attempts, 0) < {_MAX_ATTEMPTS}"
            f" AND {extraction_text_sql(doc)}"
            f" AND {_would_read_sql(doc, fulltext_settled_sql(doc))}, FALSE)")


def _would_read_sql(doc: str, settled: str) -> str:
    """The extraction-state half of `_would_need_extraction` in SQL, with `settled` the SQL
    of "the full text's outcome is definitive" (the column's rule, or TRUE for a paper whose
    attempts were spent reading it, `_given_up`). Pure but for the text limit in force."""
    held = has_fulltext_chunk_sql(doc)
    ex = f"{doc}.extraction_json"
    version = _json_int_sql(ex, "v", 0)
    cut_at = _json_int_sql(ex, "max_chars", _LEGACY_MAX_CHARS)
    limit = int(extraction_max_chars())
    return (f"(CASE WHEN jsonb_typeof({ex}) IS DISTINCT FROM 'object' THEN {settled}"
            f" WHEN {version} < {EXTRACTION_VERSION} THEN {settled}"
            f" ELSE {held} AND {ex}->'truncated' = 'true'::jsonb AND {cut_at} < {limit} END)")


def given_up_sql(doc: str = "d") -> str:
    """`_given_up` in SQL: the run would read this article and has stopped trying,
    `_MAX_ATTEMPTS` failures, its full text taken as settled. TRUE or FALSE, never NULL.
    Held to the Python by the agreement matrix of
    tests/test_extraction_status_is_counted_in_sql.py."""
    return (f"COALESCE(COALESCE({doc}.extraction_attempts, 0) >= {_MAX_ATTEMPTS}"
            f" AND {extraction_text_sql(doc)}"
            f" AND {_would_read_sql(doc, 'TRUE')}, FALSE)")


def waiting_for_fulltext_sql(doc: str = "d") -> str:
    """`_waiting_for_fulltext` in SQL: attempts left, the full text's outcome not settled
    (which also says the full-text step fetches it: another context is settled), an
    abstract to read, and no extraction of the current version. TRUE or FALSE, never NULL."""
    ex = f"{doc}.extraction_json"
    return (f"COALESCE(COALESCE({doc}.extraction_attempts, 0) < {_MAX_ATTEMPTS}"
            f" AND NOT {fulltext_settled_sql(doc)}"
            f" AND LENGTH(TRIM(COALESCE({doc}.abstract, ''))) >= {_MIN_ABSTRACT_CHARS}"
            f" AND (jsonb_typeof({ex}) IS DISTINCT FROM 'object'"
            f" OR {_json_int_sql(ex, 'v', 0)} < {EXTRACTION_VERSION}), FALSE)")


def upgradable_sql(doc: str = "d") -> str:
    """`_upgradable` in SQL: read from its abstract, attempts left, not due anyway, and a
    stored full text the extraction would READ (`fulltext_readable_sql`). The probe of the
    chunks sits last, behind a CASE, so that it runs for the few rows that pass the rest;
    asked in a statement of its own, never in the counts' scan. TRUE or FALSE, never NULL."""
    ex = f"{doc}.extraction_json"
    return (f"(CASE WHEN COALESCE(jsonb_typeof({ex}) = 'object' AND {ex}->>'source' = 'abstract'"
            f" AND COALESCE({doc}.extraction_attempts, 0) < {_MAX_ATTEMPTS}"
            f" AND {has_fulltext_chunk_sql(doc)}"
            f" AND NOT {needs_extraction_sql(doc)}, FALSE)"
            f" THEN {fulltext_readable_sql(doc)} ELSE FALSE END)")


_ARTICLE_ROWS_SQL = f"""
    SELECT d.id, d.title, d.abstract, d.doi, d.pmid, d.year, d.authors, d.has_fulltext, d.country,
           d.fulltext_outcome, d.project_context,
           d.extraction_json, COALESCE(d.extraction_attempts, 0) AS extraction_attempts,
           COALESCE(d.extraction_timeouts, 0) AS extraction_timeouts,
           -- « On DÉTIENT le texte », qui n'est pas « un lien existe » : c'est la
           -- présence d'un morceau de texte intégral, la même question que se pose
           -- scenario_store.scenario_counts_sql.
           {has_fulltext_chunk_sql('d')} AS has_fulltext_chunk,
           -- L'issue du texte intégral est-elle DÉFINITIVE ? La porte du « lire une fois ».
           {fulltext_settled_sql('d')} AS fulltext_settled,
           {screening_status_sql('d', 'ars')} AS screening_status, ars.screening_reason,
           -- The full-text decision, when the full-text stage took one (`screening_label`).
           (SELECT ft.final_status FROM fulltext_screening ft
            WHERE ft.scenario_id = ars.scenario_id AND ft.document_id = ars.document_id) AS fulltext_status
    FROM literature_document d
    JOIN article_scenarios ars ON ars.document_id = d.id
    WHERE ars.scenario_id = :sid AND {{gate}}
    ORDER BY d.id
"""


def _excluded_extracted_rows(scenario_id: str) -> list[dict]:
    """The papers of the scenario read by the extraction and excluded by the review since:
    the workbook lists them in REF with their reason (the template's Exclusion column), and
    nothing else of them. Never read by a run, a pooling or a generator."""
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            text(_ARTICLE_ROWS_SQL.format(gate=(f"d.is_duplicate IS NOT TRUE AND d.extraction_json IS NOT NULL"
                                                f" AND {screening_status_sql('d', 'ars')} = 'excluded'"))),
            {"sid": scenario_id}).mappings().all()]


def _fulltext_started(scenario_id: str) -> bool:
    from .fulltext_stage import fulltext_started
    with engine.connect() as conn:
        return fulltext_started(conn, scenario_id)


def _included_final(a: dict, fulltext_started: bool) -> bool:
    """Paper `a` is a study included at the last screening stage reached: included by the
    review, and, once the full-text stage has a vote, included by it. The rule of the
    included-studies export (`exports.included_final_sql`). Pure."""
    return a.get("screening_status") == "included" and (not fulltext_started or a.get("fulltext_status") == "included")


def screening_label(a: dict) -> str:
    """Where the review stands on paper `a`, in the words of the REF column. Pure.
    `screening_status` is the review decision on the link, `fulltext_status` the full-text
    stage's (none until it decides)."""
    status, ft = a.get("screening_status"), a.get("fulltext_status")
    if status == "excluded":
        return "excluded at full text" if ft == "excluded" else "excluded"
    if status == "included":
        return ("included at full text" if ft == "included"
                else "included at title and abstract")
    return "not screened (above the similarity threshold)"


def _relevant_rows(scenario_id: str) -> list[dict]:
    """EVERY relevant article of the scenario (above the threshold, or included by hand,
    never the excluded): the same gate as the rest of the application. Each row says
    whether its stored full text would be READ (`fulltext_readable`, `_mark_readable`)."""
    thr = _get_scenario_threshold(scenario_id)
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            text(_ARTICLE_ROWS_SQL.format(gate=relevant_gate_sql("d", "ars", ":thr"))),
            {"sid": scenario_id, "thr": thr}).mappings().all()]
        _mark_readable(conn, rows)
    return rows


def _mark_readable(conn, rows: list[dict]) -> None:
    """`fulltext_readable` on each row: would the extraction READ its stored full text
    (`fulltext_readable_sql`). Asked, in one separate query, of the rows read from their
    abstract that hold a chunk, the only ones a re-read is offered for; the flag answers for
    the others. Never inside the row query: a probe of `document_chunk` per row there is what
    killed its parallel plans (the flag's reason to exist)."""
    ask = sorted({int(r["id"]) for r in rows if r.get("has_fulltext_chunk")
                  and isinstance(r.get("extraction_json"), dict)
                  and r["extraction_json"].get("source") == "abstract"})
    readable: dict[int, bool] = {}
    if ask:
        readable = {int(i): bool(v) for i, v in conn.execute(text(
            f"SELECT d.id, {fulltext_readable_sql('d')} FROM literature_document d"
            " WHERE d.id = ANY(CAST(:ids AS bigint[]))"), {"ids": ask}).all()}
    for r in rows:
        r["fulltext_readable"] = readable.get(int(r["id"]), bool(r.get("has_fulltext_chunk")))


# ─────────────────────────────────────────────────────────────────────────────
# The background job
# ─────────────────────────────────────────────────────────────────────────────
_jobs_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
register_job_registry("extraction", _jobs, lock=_jobs_lock)


def _llm_client():
    """The LLM client, in one place that the tests replace. Metered under the pass's name:
    a client built through a helper was metered under the helper's (audit A5-28). No SDK
    retry (`_SDK_MAX_RETRIES`, the SDK's default is 2): a retried long answer is billed
    again, out of sight of the meter."""
    from llm_usage import MeteredOpenAI as _OAI
    return _OAI(timeout=_LLM_TIMEOUT_S, purpose="extraction", max_retries=_SDK_MAX_RETRIES,
                background=True)


#: The per-job counters: `transient` failures cost no attempt, `skipped` articles were not
#: tried because the job had paused (`paused` says why: the provider looked down). `calls`
#: are the answers the provider returned and llm_usage meters, condensed retries included:
#: divided by `done`, the calls paid per article. `stale`: no longer relevant or no longer
#: needing a read when its turn came, so no call; `busy`: being read by another run, so no
#: call either.
_JOB_COUNTS = ("total", "done", "failed", "transient", "skipped", "stale", "busy", "calls")

# ── One article, one call at a time; no call for an article that stopped needing it ──
# A run took its list once and read it to the end. Two runs (two scenarios sharing an
# article, a run and its relaunch) each paid for the shared articles; a run started before
# a rescore or a threshold move kept paying for articles the new subset had dropped. About
# 55 to 65% of the 36 hours of calls of the 28 October bill went to articles no scenario
# counted as relevant afterwards.
#
# Right before each paid call, ONE statement claims the article (`extraction_claimed_at`,
# `extraction_claimed_by`) only if no live run holds it, it is STILL in the scenario's
# relevant subset at the threshold in force, it STILL needs the read, and the scenario's
# scores answer its CURRENT scoring question (`scores_stale_sql`: a question saved on a
# scored corpus rescores nothing, so until the next full score pass the subset is the old
# question's); it returns the scenario's `corpus_moved_at` and that staleness in the same
# round trip. No row claimed: no call, no charge.
#: A claim older than this is taken over: twice the 600 s timeout of one call, plus margin.
EXTRACTION_CLAIM_STALE_S = _env_int("EXTRACTION_CLAIM_STALE_S", 1800, 60)
#: A move of the relevant subset during a run (`corpus_moved_at`: a rescore, a threshold, a
#: screening exclusion, a manual addition, a living-review link) no longer stops the run:
#: the claim already refuses, uncharged, an article that left the subset. When its list is
#: read, the run lists the subset ONCE more and reads what it has not seen (an article that
#: entered it, one whose full text settled meanwhile): a new generation, in the same job, so
#: `running` never drops. A generation that claims nothing counts toward _MAX_GENERATIONS,
#: one that reads something never does: stopping on each move left most of a scenario unread
#: while a reviewer screened (20 exclusions ended the job), and saved nothing on the bill.
_MAX_GENERATIONS = 20


def _claimer_prefix() -> str:
    """`host:pid`: a claim of this process starts with it (`_claim_article`)."""
    return f"{socket.gethostname()}:{os.getpid()}"


def _claim_sql(mode: str, rerank: bool = False) -> str:
    """The claim and its recheck, in one statement (see the block above). `mode`: `normal`
    (`needs_extraction_sql`), `new_variables` (still the extraction that was listed, read
    again for the variables it was never asked: `:seen`), or `reread_fulltext` (still read
    from its abstract, a full text stored that the extraction would READ: more than
    FULLTEXT_READ_MIN_CHARS characters, `fulltext_readable_sql`). `rerank`: the
    cross-encoder is on, so its scores must answer the current question too. Pure."""
    attempts = f"COALESCE(d.extraction_attempts, 0) < {_MAX_ATTEMPTS}"
    still = {
        "normal": needs_extraction_sql("d"),
        "new_variables": f"{attempts} AND (d.extraction_json->>'extracted_at') IS NOT DISTINCT FROM CAST(:seen AS TEXT)",
        "reread_fulltext": (f"{attempts} AND jsonb_typeof(d.extraction_json) = 'object'"
                            f" AND d.extraction_json->>'source' = 'abstract'"
                            f" AND {fulltext_readable_sql('d')}"),
    }[mode]
    gate = scenario_scope_sql("relevant", doc="d", link="ars", sid=":sid")
    stale_scores = scores_stale_sql(":sid", rerank=rerank)
    return f"""
        WITH c AS (
            UPDATE literature_document d
               SET extraction_claimed_at = LOCALTIMESTAMP, extraction_claimed_by = :me
             WHERE d.id = :id
               AND (d.extraction_claimed_at IS NULL OR d.extraction_claimed_by = :me
                    OR d.extraction_claimed_at < LOCALTIMESTAMP - make_interval(secs => :stale))
               AND NOT {stale_scores}
               AND EXISTS (SELECT 1 FROM article_scenarios ars
                            WHERE ars.scenario_id = :sid AND ars.document_id = d.id AND {gate})
               AND {still}
            RETURNING d.id)
        SELECT (SELECT id FROM c) AS claimed,
               (SELECT ss.corpus_moved_at FROM scenario_settings ss WHERE ss.scenario_id = :sid) AS moved,
               {stale_scores} AS scores_stale
    """


def _claim_article(scenario_id: str, row: dict, me: str, mode: str) -> dict[str, Any]:
    """{"claimed": bool, "why": None | "stale" | "busy" | "scores_stale", "moved":
    corpus_moved_at, "scores_stale": bool}. The row is claimed by `me` only if no live run
    holds it, it is still relevant and still needs the read, and the scenario's scores answer
    its current question (`_claim_sql`); otherwise `scores_stale` when they do not (the run
    stops), `busy` when another live run holds it, `stale` when it stopped being relevant or
    needing it. One statement, one round trip; a second, cheap one only to say which of the
    last two refusals it was."""
    params = {"id": int(row["id"]), "sid": scenario_id, "me": me, "stale": int(EXTRACTION_CLAIM_STALE_S),
              "seen": (row.get("extraction_json") or {}).get("extracted_at")
              if isinstance(row.get("extraction_json"), dict) else None}
    with engine.begin() as conn:
        got = conn.execute(text(_claim_sql(mode, rerank=cross_encoder_enabled())), params).mappings().first()
        stale_scores = bool(got["scores_stale"])
        if got["claimed"] is not None:
            return {"claimed": True, "why": None, "moved": got["moved"], "scores_stale": stale_scores}
        if stale_scores:
            return {"claimed": False, "why": "scores_stale", "moved": got["moved"], "scores_stale": True}
        busy = conn.execute(text(
            "SELECT extraction_claimed_by IS NOT NULL AND extraction_claimed_by <> :me"
            " AND extraction_claimed_at >= LOCALTIMESTAMP - make_interval(secs => :stale)"
            " FROM literature_document WHERE id = :id"), params).scalar()
    return {"claimed": False, "why": "busy" if busy else "stale", "moved": got["moved"], "scores_stale": False}


def scores_stale_since(scenario_id: str):
    """When the scoring question changed on this scenario's scored corpus, while no full score
    pass has answered it yet (`scores_stale_sql`): the extraction pays for nothing until then.
    None when the scores answer the current question. Never raises (read as current)."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                f"SELECT {scores_stale_sql(':sid', rerank=cross_encoder_enabled())} AS stale, "
                "(SELECT scores_stale_since FROM scenario_settings WHERE scenario_id = :sid) AS since"),
                {"sid": scenario_id}).mappings().first()
        if row and row["stale"]:
            return row["since"] or datetime.now(timezone.utc).replace(tzinfo=None)
        return None
    except Exception as e:                                   # noqa: BLE001 - read as current
        logger.warning(f"extraction {scenario_id}: scores staleness unreadable ({e})")
        return None


_RELEASE_SQL = ("extraction_claimed_at = CASE WHEN extraction_claimed_by = :me THEN NULL ELSE extraction_claimed_at END,"
                " extraction_claimed_by = CASE WHEN extraction_claimed_by = :me THEN NULL ELSE extraction_claimed_by END")


def _release(article_id: int, me: str) -> None:
    """Give the claim back, if it is still ours. Never raises."""
    try:
        with engine.begin() as conn:
            conn.execute(text("UPDATE literature_document SET extraction_claimed_at = NULL, extraction_claimed_by = NULL"
                              " WHERE id = :id AND extraction_claimed_by = :me"), {"id": int(article_id), "me": me})
    except Exception as e:                                   # noqa: BLE001 - the claim goes stale on its own
        logger.warning(f"extraction claim {article_id}: not released ({e})")


def _renew_claim(article_id: int, me: str) -> bool:
    """Date the claim again, now, if it is still ours: True. False when another run holds it
    (it outlived EXTRACTION_CLAIM_STALE_S and was taken over): the caller pays no further call
    for that article. A failed write is not a lost claim (True, logged)."""
    try:
        with engine.begin() as conn:
            n = conn.execute(text("UPDATE literature_document SET extraction_claimed_at = LOCALTIMESTAMP"
                                  " WHERE id = :id AND extraction_claimed_by = :me"),
                             {"id": int(article_id), "me": me}).rowcount
        return bool(n)
    except Exception as e:                                   # noqa: BLE001 - never blocks the call
        logger.warning(f"extraction claim {article_id}: not renewed ({e})")
        return True


def release_claims_of_this_host() -> int:
    """At startup: the claims an earlier process of THIS host left (a restart cut its calls).
    Production runs one uvicorn worker, so no other live process of the host holds one;
    with several, the stale window alone frees them. Never raises; returns how many."""
    host, mine = f"{socket.gethostname()}:", f"{_claimer_prefix()}:"
    try:
        with engine.begin() as conn:
            n = conn.execute(text(
                "UPDATE literature_document SET extraction_claimed_at = NULL, extraction_claimed_by = NULL"
                " WHERE extraction_claimed_at IS NOT NULL"
                " AND left(extraction_claimed_by, length(:host)) = :host"
                " AND left(extraction_claimed_by, length(:mine)) <> :mine"), {"host": host, "mine": mine}).rowcount
        if n:
            logger.info(f"extraction: {n} claims of an earlier process released")
        return int(n or 0)
    except Exception as e:                                   # noqa: BLE001 - never blocks startup
        logger.warning(f"release_claims_of_this_host: {e}")
        return 0


def _corpus_moved(scenario_id: str):
    try:
        with engine.connect() as conn:
            return corpus_moved_at(conn, scenario_id)
    except Exception as e:                                   # noqa: BLE001 - read as unmoved
        logger.warning(f"extraction {scenario_id}: corpus_moved_at unreadable ({e})")
        return None


def _run_rows(rows: list[dict], asked_now: list[str], new_variables: bool = False,
              reread_fulltext: bool = False, only_ids=None) -> list[dict]:
    """The rows a run reads, among the relevant ones. PURE.

    `_needs_extraction` everywhere, which a waiting article does not pass. `new_variables`
    and `reread_fulltext` are FALSE everywhere but on the endpoint that asks for them: the
    pipeline must not start re-reading a corpus because a variable was added or because full
    texts arrived. A re-read is a spend, and a spend is clicked, at a stated price.
    `reread_fulltext` reads exactly the upgradable articles (`_upgradable`), nothing else.

    `only_ids` (None: no restriction): a run started for these articles alone, by the
    background follow-up of the full-text errors (`pipeline.follow_up_fulltext_errors`),
    which reads what its own fetch settled and nothing else. Nobody clicked, so nothing else
    is spent: a version move or a larger text limit still waits for a pipeline or a click."""
    if only_ids is not None:
        keep = {int(i) for i in only_ids}
        rows = [r for r in rows if int(r["id"]) in keep]
    if reread_fulltext:
        return [r for r in rows if _upgradable(r)]
    return [r for r in rows
            if _needs_extraction(r) or (new_variables
                                        and int(r.get("extraction_attempts") or 0) < _MAX_ATTEMPTS
                                        and _missing_variables(r.get("extraction_json"), asked_now))]


#: The timeouts of a call: the SDK's, and the httpx ones it wraps (`__cause__`).
_TIMEOUT_CLASSES = frozenset({"APITimeoutError", "TimeoutException", "ReadTimeout", "TimeoutError"})
#: A timeout before the request was sent whole: nothing was generated, nothing billed.
_UNSENT_TIMEOUT_CLASSES = frozenset({"ConnectTimeout", "PoolTimeout", "WriteTimeout", "ConnectError"})
#: A call that ran this share of _LLM_TIMEOUT_S before its timeout was waiting for an answer.
_BILLED_TIMEOUT_SHARE = 0.9


def _cause_chain(exc: BaseException) -> list[BaseException]:
    out: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and cur not in out and len(out) < 8:
        out.append(cur)
        cur = cur.__cause__ or cur.__context__
    return out


def _is_timeout(exc: BaseException, elapsed_s: float | None = None) -> bool:
    """A BILLED timeout: the request was sent and the answer was being written when the time
    ran out, so the provider charges it. A read timeout (`ReadTimeout`, as the cause the SDK
    keeps under its `APITimeoutError`), or a timeout of any kind after a call that ran at
    least _BILLED_TIMEOUT_SHARE of _LLM_TIMEOUT_S (`elapsed_s`) when the cause is lost.

    Never a connect, pool or write timeout (the SDK raises `APITimeoutError` for those too:
    nothing reached the model), a 408, nor a message that merely says "timeout" (a gateway's
    504 page, a proxy's connection timeout): an outage is not the article's fault, it is
    counted by the run's ProviderWatch and costs the article nothing. A DNS or proxy outage
    during two runs gave up the head of the queue, and the panel said it was paid. Pure."""
    chain = _cause_chain(exc)
    names = {c.__name__ for e in chain for c in type(e).__mro__}
    if names & _UNSENT_TIMEOUT_CLASSES:
        return False
    if "ReadTimeout" in names:
        return True
    return bool(names & _TIMEOUT_CLASSES) and elapsed_s is not None \
        and float(elapsed_s) >= _BILLED_TIMEOUT_SHARE * _LLM_TIMEOUT_S


def _billed_failure(exc: BaseException) -> bool:
    """A call that failed AFTER the provider billed it: a provider error (Claude's,
    `LLMProviderError`) that carries what the API had counted when it failed (`usage`) or the
    output received before it did (`streamed_chars`): a stream cut by an overload or a dropped
    connection, which claude_provider raises with what it cost. Transient, so never an attempt;
    but billed, so counted like a billed timeout (`_charge_timeout`): read as a plain outage, the
    same article was paid again at every run, without bound. An OpenAI extraction call is never
    streamed, so its only billed failure is the read timeout (`_is_timeout`). Pure."""
    if not isinstance(exc, LLMProviderError):
        return False
    try:
        chars = int(getattr(exc, "streamed_chars", 0) or 0)
    except (TypeError, ValueError):
        chars = 0
    return getattr(exc, "usage", None) is not None or chars > 0


def _charge_timeout(article_id: int, me: str, error: str | None = None) -> bool:
    """One more timeout for this article (`extraction_timeouts`), and its attempts spent at
    once from the _MAX_TIMEOUTS-th in a row; the claim given back in the same statement, and
    `error` (`failure_text`) recorded as the reason of its last failure. True when written.
    Never raises."""
    try:
        with engine.begin() as conn:
            conn.execute(text(f"""
                UPDATE literature_document
                SET extraction_timeouts = COALESCE(extraction_timeouts, 0) + 1,
                    extraction_attempts = CASE WHEN COALESCE(extraction_timeouts, 0) + 1 >= {_MAX_TIMEOUTS}
                                               THEN GREATEST(COALESCE(extraction_attempts, 0), {_MAX_ATTEMPTS})
                                               ELSE extraction_attempts END,
                    extraction_error = COALESCE(CAST(:err AS TEXT), extraction_error),
                    {_RELEASE_SQL}
                WHERE id = :id
            """), {"id": int(article_id), "me": me, "err": error})
        return True
    except Exception as e:                                   # noqa: BLE001 - the claim goes stale on its own
        logger.warning(f"extraction timeouts {article_id}: {e}")
        return False


#: Why an article's last call failed: the first word of `extraction_error`, in the order the
#: panel lists them (`failure_kind`). A count was all the panel had ("3 failed"), and a
#: reviewer could not tell a paper the model declined from an outage that will pass.
FAILURE_KINDS = ("timeout", "cut_off", "unavailable", "declined", "cut_twice", "unreadable", "error")


def failure_kind(exc: BaseException, elapsed_s: float | None = None) -> str:
    """The kind of a failed extraction call (`FAILURE_KINDS`). Pure.

    `timeout`: a billed read timeout (`_is_timeout`); `cut_off`: a Claude call cut after it was
    billed (`_billed_failure`); `unavailable`: any other transient failure, the provider did
    not answer (an outage, an overload, a 5xx); `declined`: the model declined the request (a
    refusal no fallback recovered); `cut_twice`: the answer cut at its ceiling, plain and
    condensed; `unreadable`: an answer that was no JSON object of the expected shape;
    `error`: anything else."""
    if isinstance(exc, ExtractionCutTwice):
        return "cut_twice"
    if isinstance(exc, LLMProviderDeclined):
        return "declined"
    if is_transient_llm_error(exc):
        if _is_timeout(exc, elapsed_s):
            return "timeout"
        return "cut_off" if _billed_failure(exc) else "unavailable"
    if isinstance(exc, (ValueError, LLMTruncated)):          # json.JSONDecodeError is a ValueError
        return "unreadable"
    return "error"


def failure_text(exc: BaseException, elapsed_s: float | None = None) -> str:
    """`kind: message`, what `extraction_error` stores: the kind first, so a count splits on
    it in SQL, and the provider's words, redacted (they can quote a URL, so a key) and cut."""
    return f"{failure_kind(exc, elapsed_s)}: {redact_keys(str(exc))[:240]}"


def _note_failure(article_id: int, error: str) -> None:
    """Record why the article's last call failed, nothing else (a failure that costs no
    attempt). Never raises."""
    try:
        with engine.begin() as conn:
            conn.execute(text("UPDATE literature_document SET extraction_error = :err WHERE id = :id"),
                         {"id": int(article_id), "err": error})
    except Exception as e:                                   # noqa: BLE001 - a reason, never blocking
        logger.warning(f"extraction error {article_id}: not recorded ({e})")


def _extract_scenario(scenario_id: str, disease_hint: str | None, max_articles: int = 0,
                      new_variables: bool = False, reread_fulltext: bool = False,
                      only_ids=None) -> dict[str, int]:
    """Read every relevant article that needs it (or, with `only_ids`, those of them alone:
    `_run_rows`), once, with at most one paid call in
    flight per article across runs and scenarios (`_claim_article`), and no call for an article
    that stopped being relevant or needing it: the claim re-checks, right before each call,
    that the article is still in the relevant subset at the threshold in force and still
    needs the read, so a move of the subset during the run (a rescore, a threshold, a
    screening exclusion) costs nothing and stops nothing.

    When its list is read, the run lists the subset ONCE more and reads what it has not seen:
    an article that entered the subset meanwhile, or whose full text settled meanwhile (the
    pipeline's full-text step settling a newcomer while this run reads). Each such listing is
    a generation of the same job. The run ends when a listing finds nothing new; a generation
    that claims nothing counts toward _MAX_GENERATIONS (`stopped: corpus_kept_moving`), one
    that reads something never does.

    An article is tried at most ONCE per job, whatever its outcome (`tried`); one another run
    held (`busy`) is not listed again either, and one refused as no longer relevant is listed
    again only once the subset has moved since. And when the scoring question changed on the
    scored corpus (`scores_stale_sql`), the run stops (`stopped: scores_stale`): until a full
    score pass answers the new question, the relevant subset is the old question's."""
    # Le codebook du scénario ne faisait que STEERER le nom des groupes : un relecteur
    # pouvait ajouter « niveau de biosécurité » et ne rien voir changer, parce que rien ne
    # le DEMANDAIT. Le registre demande maintenant ses variables par leur nom, et chaque
    # extraction enregistre lesquelles lui ont été demandées (`vars_asked`), de sorte
    # qu'ajouter une variable soit un travail qu'on peut compter et qu'en retirer une ne
    # coûte rien.
    _nodes = get_codebook(scenario_id)["nodes"]
    # ONE codebook block (`codebook_prompt`): the vocabulary and the asked variables said the
    # same group names twice, in overlapping forms, on every call.
    system = _EXTRACTION_SYSTEM + codebook_prompt(_nodes)
    asked_now = asked_variable_keys(_nodes)
    cap = int(max_articles or EXTRACTION_MAX_ARTICLES or 0)
    me = f"{_claimer_prefix()}:{uuid.uuid4().hex[:12]}"
    # An outage is not the article's fault. A refused call (the switch, the budget), a quota,
    # a timeout or a 5xx used to count as one of the article's three attempts, so one bad
    # night gave up the whole queue; now they cost nothing, and when the provider looks down
    # the job stops instead of failing through every article left.
    watch = ProviderWatch(cooldown=_openai_pause_reason)
    with _jobs_lock:
        _jobs[scenario_id].update({**{k: 0 for k in _JOB_COUNTS}, "paused": None, "paused_at": None,
                                   "stopped": None, "generation": 0})
    clients: list = []
    claimed = [0]
    # The articles this job has called, whatever came of it, and those another live run held
    # when their turn came: never listed again by a later generation of the same job. The
    # ones refused as no longer relevant (or no longer needing the read), with the subset's
    # mark at that moment: listed again only once the subset has moved since (they may have
    # come back), so a listing that disagrees with the claim cannot spin.
    tried: set[int] = set()
    busy: set[int] = set()
    stale_at: dict[int, Any] = {}
    stale_scores = threading.Event()

    def _count(key: str, n: int = 1) -> None:
        with _jobs_lock:
            _jobs[scenario_id][key] = int(_jobs[scenario_id].get(key) or 0) + n

    def _cancelled() -> bool:
        # Asked to stop (`stop_extraction`): no further claim, the calls in flight end.
        with _jobs_lock:
            return bool(_jobs[scenario_id].get("cancel"))

    def _listable(r: dict, moved_now) -> bool:
        i = int(r["id"])
        if i in tried or i in busy:
            return False
        return i not in stale_at or stale_at[i] != moved_now

    generation, idle = 0, 0
    while True:
        if _cancelled():
            break
        if scores_stale_since(scenario_id) is not None:
            stale_scores.set()
            break
        moved_now = _corpus_moved(scenario_id)
        rows = [r for r in _run_rows(_relevant_rows(scenario_id), asked_now, new_variables, reread_fulltext,
                                     only_ids)
                if _listable(r, moved_now)]
        if cap > 0:
            rows = rows[:max(0, cap - claimed[0])]
        if not rows:
            break
        generation += 1
        with _jobs_lock:
            job = _jobs[scenario_id]
            job["generation"] = generation
            job["total"] = int(job.get("done") or 0) + int(job.get("failed") or 0) + len(rows)
        if generation > 1:
            logger.info(f"extraction {scenario_id}: generation {generation}, {len(rows)} articles the "
                        f"last listing had not seen")
        if not clients:
            clients.append(_llm_client())
        client = clients[0]
        claimed_before = claimed[0]

        def _work(row: dict, client=client) -> str:
            if watch.stopped() or _cancelled():
                return "skipped"
            if stale_scores.is_set():
                return "deferred"                            # left to a run after the rescore
            mode = ("reread_fulltext" if reread_fulltext
                    else "normal" if _needs_extraction(row) else "new_variables")
            try:
                got = _claim_article(scenario_id, row, me, mode)
            except Exception as e:                           # noqa: BLE001 - no claim, no call
                logger.warning(f"extraction article {row.get('id')}: claim failed ({e})")
                return "deferred"
            if got.get("scores_stale"):
                # The scoring question changed: the subset is the old question's until the
                # corpus is scored again. No call; the run stops after its calls in flight.
                stale_scores.set()
                if got["claimed"]:
                    _release(row["id"], me)
                return "deferred"
            if not got["claimed"]:
                with _jobs_lock:
                    if got["why"] == "busy":
                        busy.add(int(row["id"]))
                    else:
                        stale_at[int(row["id"])] = got.get("moved")
                return got["why"]
            with _jobs_lock:
                claimed[0] += 1
                tried.add(int(row["id"]))
            held = True
            t0 = time.monotonic()
            try:
                with engine.connect() as conn:
                    info = _article_text_info(conn, row)
                if reread_fulltext and info["source"] != "fulltext":
                    # Asked to read it again from its full text, and the stored text is not one
                    # the extraction reads (FULLTEXT_READ_MIN_CHARS): the same abstract again,
                    # never paid for.
                    return "stale"
                t0 = time.monotonic()
                result = extract_article(client, row, info["text"], info["source"], info["truncated"],
                                         disease_hint, system, text_info=info, on_answer=lambda: _count("calls"),
                                         before_retry=lambda: _renew_claim(row["id"], me))
                # Ce qui a été DEMANDÉ à cet article, pour que l'ajout d'une variable sache
                # quels articles ne l'ont jamais été. Écrit par le job, pas par le parseur :
                # c'est une propriété de l'appel, pas de la réponse du modèle.
                result["vars_asked"] = asked_now
                watch.success()
                with engine.begin() as conn:
                    conn.execute(text(f"""
                        UPDATE literature_document
                        SET extraction_json = CAST(:j AS jsonb), extraction_at = now(),
                            extraction_attempts = 0, extraction_timeouts = 0, extraction_error = NULL,
                            {_RELEASE_SQL}
                        WHERE id = :id
                    """), {"j": json.dumps(result, ensure_ascii=False), "id": row["id"], "me": me})
                held = False
                return "done"
            except Exception as e:                           # noqa: BLE001 - one article never stops the run
                if isinstance(e, ExtractionClaimLost):
                    # Another run holds it now and reads it: no second call here, nothing
                    # charged, and the claim is not ours to give back.
                    held = False
                    with _jobs_lock:
                        busy.add(int(row["id"]))
                    logger.warning(f"{e}; left to the run that holds it")
                    return "busy"
                elapsed = time.monotonic() - t0
                if is_transient_llm_error(e):
                    watch.failure(e)
                    _pause_after_llm_error(e)
                    if _is_timeout(e, elapsed) or _billed_failure(e):
                        # A read timeout: the answer was being written, and it is billed; or a
                        # Claude call cut after it was billed (`_billed_failure`). No attempt
                        # charged: counted apart, and _MAX_TIMEOUTS in a row spend the attempts
                        # at once (the panel's "given up").
                        held = not _charge_timeout(row["id"], me, failure_text(e, elapsed))
                        logger.warning(f"extraction article {row.get('id')}: {e} (billed failure counted, "
                                       f"no attempt charged)")
                        return "transient"
                    if not isinstance(e, LLMCallBlocked):
                        # A call refused HERE (the ceiling, the brake) says nothing of the paper:
                        # the run stops and its request resumes; no reason is written on it.
                        _note_failure(row["id"], failure_text(e, elapsed))
                    logger.warning(f"extraction article {row.get('id')}: {e} (transient: no attempt charged)")
                    return "transient"
                watch.success()                              # the provider answered; the article failed
                logger.warning(f"extraction article {row.get('id')}: {e}")
                # Cut twice (plain, then condensed): the paper does not fit, and asking again
                # gives the same two cuts. Its attempts are spent at once (audit A5-06).
                _charge = ("GREATEST(COALESCE(extraction_attempts, 0) + 1, :max)"
                           if isinstance(e, ExtractionCutTwice) else "COALESCE(extraction_attempts, 0) + 1")
                try:
                    with engine.begin() as conn:
                        conn.execute(text(f"UPDATE literature_document SET extraction_attempts = {_charge}, "
                                          f"extraction_error = :err, {_RELEASE_SQL} WHERE id = :id"),
                                     {"id": row["id"], "max": _MAX_ATTEMPTS, "me": me,
                                      "err": failure_text(e, elapsed)})
                    held = False
                except Exception as e2:                      # noqa: BLE001
                    logger.warning(f"extraction attempts {row.get('id')}: {e2}")
                return "failed"
            finally:
                if held:
                    _release(row["id"], me)

        with ThreadPoolExecutor(max_workers=extraction_workers()) as ex:
            for outcome in ex.map(_work, rows):
                if outcome != "deferred":
                    _count(outcome)
        if watch.stopped() or stale_scores.is_set() or _cancelled():
            break
        if claimed[0] == claimed_before:
            # Nothing of this listing could be claimed (no longer relevant, held elsewhere):
            # what is left is listed again only after another move of the subset.
            idle += 1
            if idle >= _MAX_GENERATIONS:
                with _jobs_lock:
                    _jobs[scenario_id]["stopped"] = "corpus_kept_moving"
                logger.warning(f"extraction {scenario_id}: {idle} listings in which nothing could be "
                               f"claimed; the rest is left to the next run")
                break
    with _jobs_lock:
        if _jobs[scenario_id].get("cancel"):
            _jobs[scenario_id]["stopped"] = "cancelled"
        if stale_scores.is_set():
            _jobs[scenario_id]["stopped"] = "scores_stale"
            logger.warning(f"extraction {scenario_id}: the scoring question changed and the corpus "
                           f"is not scored on it yet; the rest is left to a run after the rescore")
        if watch.reason:
            # `paused_at`: when the job was stopped, not when its calls in flight drained. The
            # pipeline that waits for it dates its own wait from it (pipeline._step_record).
            _jobs[scenario_id]["paused"] = watch.reason
            _jobs[scenario_id]["paused_at"] = watch.reason_at
            logger.warning(f"extraction {scenario_id} paused, provider unavailable: {watch.reason}")
        return {k: _jobs[scenario_id][k] for k in ("total", "done", "failed")}


def _mark_extraction(scenario_id: str, moment: str) -> None:
    """`extraction_started_at` au départ d'un passage, `extraction_finished_at` à sa fin,
    dans scenario_settings. Un passage coupé par un redémarrage ne laissait rien : son job
    vivait en mémoire, et le panneau ne pouvait pas dire qu'il avait été interrompu (audit
    A5-27). Jamais bloquant."""
    if moment == "start":
        sql = ("INSERT INTO scenario_settings (scenario_id, extraction_started_at) VALUES (:sid, NOW()) "
               "ON CONFLICT (scenario_id) DO UPDATE SET extraction_started_at = NOW(), "
               "extraction_finished_at = NULL")
    else:
        sql = ("INSERT INTO scenario_settings (scenario_id, extraction_finished_at) VALUES (:sid, NOW()) "
               "ON CONFLICT (scenario_id) DO UPDATE SET extraction_finished_at = NOW()")
    try:
        with engine.begin() as conn:
            conn.execute(text(sql), {"sid": scenario_id})
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"extraction mark {moment} {scenario_id}: {e}")


def note_extraction_step(scenario_id: str) -> None:
    """An extraction step that found nothing to read yet, every relevant article waiting for
    its full text: dated as a pass that started and ended (`extraction_started_at`,
    `extraction_finished_at`), so that the background follow-up of the full-text errors
    (`pipeline.follow_up_fulltext_errors`, which only starts an extraction where one has been
    asked) reads those articles once their text is settled. Never raises."""
    _mark_extraction(scenario_id, "start")
    _mark_extraction(scenario_id, "finish")


def _extraction_marks(scenario_id: str) -> tuple:
    """(started_at, finished_at) du dernier passage, ou (None, None)."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT extraction_started_at, extraction_finished_at FROM scenario_settings "
                "WHERE scenario_id = :sid"), {"sid": scenario_id}).first()
        return (row[0], row[1]) if row else (None, None)
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"extraction marks {scenario_id}: {e}")
        return (None, None)


def _fetch_waiting_fulltexts(scenario_id: str) -> dict[str, int]:
    """Before a run started by hand: download the full text of EXACTLY the relevant articles
    the panel says wait for it (`_waiting_for_fulltext`, the rule `n_waiting_fulltext`
    counts), looked for recently or not, until each outcome is settled
    (`pipeline.settle_waiting_fulltexts`: an error is asked again at once), so that they are
    read ONCE, in this run, from their text or from their abstract. The button promised
    "Fetch the {n} waiting full texts" and skipped, for six hours, those whose one attempt
    had ended in an error. The pipeline does not ask for it: its full-text step settles its
    own. Never blocks the run."""
    try:
        from .pipeline import settle_waiting_fulltexts  # lazy: pipeline imports this module's neighbours
        ids = [int(r["id"]) for r in _relevant_rows(scenario_id) if _waiting_for_fulltext(r)]
        if not ids:
            return {"total": 0, "fetched": 0, "failed": 0, "errors": 0, "passes": 0}

        def _progress(done: int, total: int, _failed: int) -> None:
            with _jobs_lock:
                _jobs[scenario_id].update({"phase": "fulltext", "fulltext_done": done, "fulltext_total": total})
        with _jobs_lock:
            _jobs[scenario_id].update({"phase": "fulltext", "fulltext_done": 0, "fulltext_total": len(ids)})
        return settle_waiting_fulltexts(scenario_id, ids=ids, progress=_progress)
    except Exception as e:                                   # noqa: BLE001 - the run reads what it can
        logger.warning(f"extraction {scenario_id}: full texts before the run: {e}")
        return {"total": 0, "fetched": 0, "failed": 0, "errors": 1, "passes": 0}


# ─────────────────────────────────────────────────────────────────────────────
# A request is carried to its end
# ─────────────────────────────────────────────────────────────────────────────
# A run lived in memory and ended for good at the first thing that stopped it: the daily cost
# ceiling, a streak of provider failures (`ProviderWatch`), an API restart (every merge to main
# deploys), or its list read to the end with some papers failed or held by another run (each is
# called once per job, the cost rule above). What was left stayed pending until someone clicked
# again: "it leaves out some articles and only retrieves them after I ask again" (ISS, November
# 2026). A request someone made (the button) is now written on the scenario
# (`scenario_settings.extraction_request`) and carried to its end. When a job ends with articles
# left, the record says why (`stop`), how many (`remaining`) and when it resumes (`resume_at`),
# and the background worker starts it again then (`resume_requested_extractions`): after
# midnight in Geneva for the ceiling, once the brake is released, after a wait doubled at each
# resume that extracted nothing for failures and outages, about a minute after a restart. A
# resume pays only what is left, under the same rules: one call per article and job, attempts
# and timeouts counted on the article, so a paper that keeps failing is given up after three
# attempts, with its reason (`extraction_error`). The record goes when nothing is left or when
# someone stops it (`stop_extraction`); it stays, `gave_up`, after EXTRACTION_MAX_RESUMES
# resumes in a row that extracted nothing, until the next click.

#: How often the background worker looks for requests to resume (its cycle is 30 s).
EXTRACTION_RESUME_EVERY_S = 60
#: The wait before a resume after failures or an outage, doubled at each resume that extracted
#: nothing, up to EXTRACTION_RESUME_MAX_WAIT_S.
EXTRACTION_RESUME_WAIT_S = 300
EXTRACTION_RESUME_MAX_WAIT_S = 6 * 3600
#: Resumes in a row that extract nothing after which a request stops resuming by itself.
EXTRACTION_MAX_RESUMES = 5
#: Why a job stopped with articles left (`stop` of the record), which decides when it resumes.
REQUEST_STOPS = ("ceiling", "brake", "provider", "scores_stale", "error", "corpus_moved", "failures")
#: The stops that are not the request's own failures: they lift by themselves, and never make
#: it give up.
_STOPS_THAT_LIFT = ("ceiling", "brake", "scores_stale")
_REQUEST_KEYS = ("disease_hint", "new_variables", "reread_fulltext", "fetch_first")
#: The first look waits a period after the start: the claims of the process a restart cut are
#: released in the background meanwhile (`release_claims_of_this_host`).
_resume_last = [time.time()]


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _request_when(value: Any) -> datetime | None:
    """A date of the record (ISO), aware (UTC when it names no zone), or None. Pure."""
    if not isinstance(value, str) or not value:
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _persistable(request: dict) -> bool:
    """Is this request carried to its end? Not a run capped by hand or by EXTRACTION_MAX_ARTICLES
    (an operator's fallback for a day the budget must be held: resuming it batch after batch
    would lift the cap), nor one restricted to some articles (`only_ids`, the background
    follow-up of the full-text errors, which nobody clicked). Pure."""
    return (not int(request.get("max_articles") or 0) and not int(EXTRACTION_MAX_ARTICLES or 0)
            and request.get("only_ids") is None)


def _stop_of(paused: str | None = None, stopped: str | None = None, error: str | None = None) -> str:
    """The `stop` of a job that left articles (`REQUEST_STOPS`), from its pause reason, its
    stop and its error. Pure."""
    if paused:
        if is_cost_ceiling_reason(paused):
            return "ceiling"
        if is_admin_pause_reason(paused):
            return "brake"
        return "provider"
    if stopped == "scores_stale":
        return "scores_stale"
    if error:
        return "error"
    if stopped == "corpus_kept_moving":
        return "corpus_moved"
    return "failures"


def _resume_at(stop: str | None, resumes: int, now: datetime | None = None) -> str | None:
    """When a request stopped by `stop` resumes by itself (ISO), or None for "at the next
    look": the ceiling at the reset of the budget's day (midnight in Geneva); the brake and a
    stale scoring question at every look (the start refuses them at no cost until they lift);
    anything else after EXTRACTION_RESUME_WAIT_S, doubled per resume that extracted nothing.
    Pure but for the clock."""
    now = now or _now_utc()
    if stop == "ceiling":
        try:
            return budget_resets_at(now).isoformat()
        except Exception:                                    # noqa: BLE001 - never blocking
            return (now + timedelta(hours=1)).isoformat()
    if stop is None or stop in ("brake", "scores_stale"):
        return None
    wait = min(EXTRACTION_RESUME_WAIT_S * (2 ** min(max(0, int(resumes)), 16)), EXTRACTION_RESUME_MAX_WAIT_S)
    return (now + timedelta(seconds=wait)).isoformat()


def _load_request(scenario_id: str) -> dict | None:
    """The scenario's unfinished request (`extraction_request`), or None. Never raises."""
    try:
        with engine.connect() as conn:
            rec = conn.execute(text("SELECT extraction_request FROM scenario_settings WHERE scenario_id = :sid"),
                               {"sid": scenario_id}).scalar()
        return rec if isinstance(rec, dict) else None
    except Exception as e:                                   # noqa: BLE001 - read as none
        logger.warning(f"extraction request {scenario_id}: unreadable ({e})")
        return None


def _store_request(scenario_id: str, rec: dict | None) -> None:
    """Write the record, or clear it (None). Never raises."""
    try:
        with engine.begin() as conn:
            if rec is None:
                conn.execute(text("UPDATE scenario_settings SET extraction_request = NULL WHERE scenario_id = :sid"),
                             {"sid": scenario_id})
            else:
                conn.execute(text(
                    "INSERT INTO scenario_settings (scenario_id, extraction_request) VALUES (:sid, CAST(:j AS jsonb)) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET extraction_request = EXCLUDED.extraction_request"),
                    {"sid": scenario_id, "j": json.dumps(rec, ensure_ascii=False, default=str)})
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"extraction request {scenario_id}: not written ({e})")


def _record_request(scenario_id: str, request: dict, mode: str, stop: str | None = None,
                    reason: str | None = None) -> dict:
    """Write the request and the outcome of its start. `mode`: `new` (someone asked: a fresh
    record, no resume counted, a request that had given up starts over), `resume` (the
    worker started it again: one more resume when a run did start) or `pipeline` (the
    pipeline's extraction step: a request of its own, `by` the pipeline, unless the scenario
    has one already, which stands as it is, what it asks included). `stop`: None for a run
    started or queued on the one running, else why none could start (the ceiling, the brake,
    an outage, a stale scoring question)."""
    before = _load_request(scenario_id) if mode in ("resume", "pipeline") else None
    rec = before or {"requested_at": _now_utc().isoformat(), **({"by": "pipeline"} if mode == "pipeline" else {})}
    resumes = int(rec.get("resumes") or 0) if mode in ("resume", "pipeline") else 0
    if mode == "resume" and stop is None:
        resumes += 1
    if not (mode == "pipeline" and before):
        rec["req"] = {k: request.get(k) for k in _REQUEST_KEYS}
    rec.update({"resumes": resumes, "stop": stop,
                "reason": str(reason)[:300] if reason else None, "gave_up": False,
                "resume_at": _resume_at(stop, resumes)})
    _store_request(scenario_id, rec)
    return rec


def _remaining(scenario_id: str, req: dict) -> int:
    """What a run of this request would read now: the panel's `n_pending` (its SQL twin is
    held to `_needs_extraction`), `n_upgradable` for a re-read from the full text, and for new
    variables the job's own listing (`_run_rows`). Raises on a database error."""
    if req.get("new_variables"):
        asked = asked_variable_keys(get_codebook(scenario_id)["nodes"])
        return len(_run_rows(_relevant_rows(scenario_id), asked, new_variables=True))
    c = extraction_counts(scenario_id)
    return int(c["n_upgradable"] if req.get("reread_fulltext") else c["n_pending"])


def _settle_request(scenario_id: str, done: int) -> None:
    """At the end of a job (all its passes), what becomes of the scenario's request: cleared
    when nothing is left for it to read, or when the job was stopped (`stop_extraction`);
    otherwise kept, with why the job stopped (`stop`, `reason`), what is left (`remaining`) and
    when it resumes (`resume_at`). A job that extracted something (`done`) resets the count of
    resumes; after EXTRACTION_MAX_RESUMES resumes that extracted nothing the request gives up
    (`gave_up`), unless the ceiling, the brake or a stale scoring question stopped it: those are
    not its failures, and lift by themselves. Called while the job still counts as running, so
    no resume races it. Never raises."""
    try:
        rec = _load_request(scenario_id)
        if rec is None:
            return
        with _jobs_lock:
            job = dict(_jobs.get(scenario_id) or {})
        if job.get("cancel"):
            _store_request(scenario_id, None)
            return
        remaining = _remaining(scenario_id, rec.get("req") or {})
        if remaining <= 0:
            _store_request(scenario_id, None)
            logger.info(f"extraction {scenario_id}: request complete, nothing left to read")
            return
        stop = _stop_of(job.get("paused"), job.get("stopped"), job.get("error"))
        resumes = 0 if done > 0 else int(rec.get("resumes") or 0)
        gave_up = done <= 0 and resumes >= EXTRACTION_MAX_RESUMES and stop not in _STOPS_THAT_LIFT
        rec.update({"stop": stop, "reason": str(job.get("paused") or job.get("error") or "")[:300] or None,
                    "remaining": remaining, "resumes": resumes, "gave_up": gave_up,
                    "resume_at": None if gave_up else _resume_at(stop, resumes),
                    "stopped_at": _now_utc().isoformat()})
        _store_request(scenario_id, rec)
        logger.info(f"extraction {scenario_id}: {remaining} articles left ({stop}); "
                    + ("gave up resuming by itself" if gave_up else f"resumes at {rec['resume_at'] or 'the next look'}"))
    except Exception as e:                                   # noqa: BLE001 - the run is over
        logger.warning(f"extraction {scenario_id}: request not settled ({e})")


def drop_pipeline_request(scenario_id: str) -> bool:
    """The request the pipeline's extraction step recorded (`by` the pipeline), dropped: the
    pass the daily ceiling or the brake held will not resume by itself (an existing scenario,
    schema_boot.budget_resume_sql), and its extraction waits with it for someone to relaunch it,
    as before the pipeline recorded one. A request someone made stays. True when one was dropped.
    Never raises."""
    try:
        rec = _load_request(scenario_id)
        if isinstance(rec, dict) and rec.get("by") == "pipeline":
            _store_request(scenario_id, None)
            logger.info(f"extraction {scenario_id}: the pipeline's request dropped, its pass waits to be relaunched")
            return True
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"extraction {scenario_id}: the pipeline's request not dropped ({e})")
    return False


def request_view(rec: dict | None) -> dict | None:
    """What the panel reads of a request: None when there is none. Pure."""
    if not isinstance(rec, dict):
        return None
    return {"requested_at": rec.get("requested_at"), "stop": rec.get("stop"), "reason": rec.get("reason"),
            "resume_at": rec.get("resume_at"), "remaining": rec.get("remaining"),
            "resumes": int(rec.get("resumes") or 0), "max_resumes": EXTRACTION_MAX_RESUMES,
            "gave_up": bool(rec.get("gave_up")),
            "reread_fulltext": bool((rec.get("req") or {}).get("reread_fulltext")),
            "new_variables": bool((rec.get("req") or {}).get("new_variables"))}


def resume_requested_extractions(force: bool = False) -> dict[str, int]:
    """Start again the requests a job left unfinished, once they are due (`resume_at`, None
    being "now"): the background worker calls it every cycle, and it looks at most once per
    EXTRACTION_RESUME_EVERY_S (`force`: the tests). A request whose scenario is gone is
    cleared; one that gave up waits for a click; one whose scenario runs a job waits for its
    end, which settles it. A start that cannot call (the ceiling, the brake, an outage) writes
    when to look again, and counts no resume. Never raises; returns the counts."""
    out = {"requests": 0, "started": 0, "waiting": 0, "cleared": 0}
    if not force and time.time() - _resume_last[0] < EXTRACTION_RESUME_EVERY_S:
        return out
    _resume_last[0] = time.time()
    if not os.getenv("OPENAI_API_KEY"):
        return out
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT scenario_id, extraction_request FROM scenario_settings "
                                     "WHERE extraction_request IS NOT NULL")).all()
    except Exception as e:                                   # noqa: BLE001 - the next look
        logger.warning(f"resume_requested_extractions: {e}")
        return out
    now = _now_utc()
    try:
        _resume_requests(rows, now, out)
    finally:
        # The pipelines whose pass ended while this extraction ran, and whose end a restart left
        # unwritten: it is written when the resumed extraction ends (pipeline.py).
        try:
            from .pipeline import close_pipelines_after_their_extraction  # lazy: pipeline imports this module
            close_pipelines_after_their_extraction(
                {str(sid) for sid, rec in rows if isinstance(rec, dict) and not rec.get("gave_up")})
        except Exception as e:                               # noqa: BLE001 - the next look
            logger.warning(f"resume_requested_extractions: pipeline ends: {e}")
    return out


def _resume_requests(rows, now, out: dict[str, int]) -> None:
    """The loop of `resume_requested_extractions` over the stored requests."""
    for sid, rec in rows:
        sid = str(sid)
        if not isinstance(rec, dict) or rec.get("gave_up"):
            continue
        out["requests"] += 1
        with _jobs_lock:
            if (_jobs.get(sid) or {}).get("running"):
                continue
        due = _request_when(rec.get("resume_at"))
        if due is not None and due > now:
            out["waiting"] += 1
            continue
        try:
            scenario = _get_user_scenario_or_404(sid)
        except HTTPException:
            _store_request(sid, None)
            out["cleared"] += 1
            continue
        except Exception as e:                               # noqa: BLE001 - the next look
            logger.warning(f"resume_requested_extractions {sid}: {e}")
            continue
        req = rec.get("req") or {}
        try:
            got = start_extraction(sid, req.get("disease_hint") or scenario.get("name"), 0,
                                   new_variables=bool(req.get("new_variables")),
                                   reread_fulltext=bool(req.get("reread_fulltext")),
                                   fetch_first=bool(req.get("fetch_first")), persist="resume")
        except Exception as e:                               # noqa: BLE001 - one scenario never stops the others
            logger.warning(f"resume_requested_extractions {sid}: {e}")
            continue
        if got.get("status") == "not_in_profile":
            # A review switched to the generic profile after its request was written: the
            # One Health extraction is no longer its own, and the request goes with it.
            _store_request(sid, None)
            out["cleared"] += 1
            continue
        if got.get("status") in ("started", "running"):
            out["started"] += 1
            logger.info(f"extraction {sid}: request resumed (last stop: {rec.get('stop') or 'cut by a restart'}, "
                        f"{rec.get('remaining')} left)")
        else:
            out["waiting"] += 1


def stop_extraction(scenario_id: str) -> dict[str, Any]:
    """Stop the scenario's extraction: its request is cleared (no resume), and a running job
    claims no further article; the calls in flight end and are kept. A queued pass is
    dropped. Returns whether a job was running."""
    _store_request(scenario_id, None)
    with _jobs_lock:
        job = _jobs.get(scenario_id)
        running = bool(job and job.get("running"))
        if running:
            job["cancel"] = True
            job.pop("rerun", None)
    return {"status": "stopping" if running else "stopped"}


def start_extraction(scenario_id: str, disease_hint: str | None = None, max_articles: int = 0,
                     new_variables: bool = False, reread_fulltext: bool = False,
                     fetch_first: bool = False, only_ids=None, persist: str | None = None) -> dict[str, Any]:
    """Start the extraction in the background, one run per scenario at a time. Nothing is
    started while no call could be made (the master switch, the day's budget, the quota
    circuit breaker): `paused`, with the reason.

    `persist` (`new` from the button, `resume` from the background worker, `pipeline` from the
    pipeline's extraction step): the request is written on the scenario and carried to its end
    (`_record_request`, `_settle_request`, `resume_requested_extractions`), even when no call
    can be made now: `paused` or `scores_stale` then also carry `request`, which says when it
    starts by itself. The pipeline's step recorded none until 2 December 2026, and a deploy that
    cut it left the articles it had not read until someone clicked; the pass that the ceiling
    or the brake holds and that will not resume by itself drops it (`drop_pipeline_request`).

    `only_ids`: read these articles and no other (`_run_rows`). The background follow-up of
    the full-text errors passes the ones its fetch settled: it starts a run nobody clicked, so
    it must not pay for anything else the scenario has pending (a version move, a larger text
    limit), which waits for a pipeline or a click as before.

    `fetch_first` (the button): the run first downloads the full texts it waits for
    (`_fetch_waiting_fulltexts`, phase `fulltext`), then reads. The pipeline passes False:
    its full-text step has just run. `reread_fulltext` reads again, once, the articles read
    from their abstract whose full text is stored now (`_upgradable`), and nothing else.

    `scores_stale`, with `since`: the scoring question changed on the scored corpus and no
    full score pass has answered it yet (`scores_stale_since`), so the relevant subset is the
    old question's: nothing is started until the corpus is scored again.

    `running`, with `queued`: a run is going. The request is QUEUED on it (`rerun`) and run
    by the same job, in the same thread, once the current pass ends, so `running` never drops
    in between and whoever waits for the job waits for it too. An article that became
    readable after the running pass last listed the subset (the pipeline's full-text step
    settling a newcomer while a run started earlier reads) was otherwise left to nobody: the
    pipeline waited for the old run and recorded its step done with that article pending.

    `not_in_profile`: the review extracts with the common study card and its own grid
    (scenario_store, PROFILES): the One Health template is not its own, and nothing is paid or
    recorded, whoever asks (the button, the pipeline, a resume, the follow-up of full texts)."""
    if not is_one_health(scenario_id):
        return {"status": "not_in_profile", "message": profile_refusal()}
    if not os.getenv("OPENAI_API_KEY"):
        return {"status": "no_llm"}
    request = {"disease_hint": disease_hint, "max_articles": int(max_articles or 0),
               "new_variables": bool(new_variables), "reread_fulltext": bool(reread_fulltext),
               "fetch_first": bool(fetch_first),
               "only_ids": sorted({int(i) for i in only_ids}) if only_ids is not None else None}
    keep = persist in ("new", "resume", "pipeline") and _persistable(request)
    probe = ProviderWatch(cooldown=_openai_pause_reason)
    if probe.preflight("extraction"):
        out: dict[str, Any] = {"status": "paused", "reason": probe.reason}
        if keep:
            stop = _stop_of(probe.reason)
            out["request"] = request_view(_record_request(scenario_id, request, persist, stop, probe.reason))
        return out
    _since = scores_stale_since(scenario_id)
    if _since is not None:
        out = {"status": "scores_stale", "since": _since.isoformat() if hasattr(_since, "isoformat") else str(_since)}
        if keep:
            out["request"] = request_view(_record_request(scenario_id, request, persist, "scores_stale"))
        return out
    if keep:
        # Written before the job starts: its end settles the record, and must find it.
        _record_request(scenario_id, request, persist)
    with _jobs_lock:
        if _jobs.get(scenario_id, {}).get("running"):
            job = _jobs[scenario_id]
            # Asked again after a stop: the job goes on claiming.
            job.pop("cancel", None)
            queue = job.setdefault("rerun", [])
            if request not in queue:
                queue.append(request)
            return {"status": "running", "queued": True,
                    **{k: job.get(k, 0) for k in ("total", "done", "failed")}}
        _jobs[scenario_id] = {"running": True, "started_at": time.time(), "total": 0, "done": 0, "failed": 0,
                              "phase": "fulltext" if fetch_first else "extraction"}

    def _pass(req: dict) -> None:
        if req["fetch_first"]:
            fetched = _fetch_waiting_fulltexts(scenario_id)
            with _jobs_lock:
                _jobs[scenario_id]["fulltext"] = fetched
        with _jobs_lock:
            _jobs[scenario_id]["phase"] = "extraction"
        _extract_scenario(scenario_id, req["disease_hint"], req["max_articles"], req["new_variables"],
                          req["reread_fulltext"], req.get("only_ids"))

    def _next_queued(job: dict) -> dict | None:
        # The next request queued while this pass ran, in the same lock as `running`: a start
        # either sees the job running and queues on it, or sees it ended and starts its own.
        # Not after a pause (the provider is down: the queued pass would stop at once), an
        # error, or a stop.
        queue = job.get("rerun") or []
        if not queue or job.get("paused") or job.get("error") or job.get("cancel"):
            return None
        nxt = queue.pop(0)
        job["phase"] = "fulltext" if nxt["fetch_first"] else "extraction"
        job["passes"] = int(job.get("passes") or 1) + 1
        return nxt

    def _run():
        _mark_extraction(scenario_id, "start")
        req, done = request, 0
        while True:
            try:
                _pass(req)
            except Exception as e:                           # noqa: BLE001
                logger.warning(f"extraction {scenario_id}: {e}")
                with _jobs_lock:
                    _jobs[scenario_id]["error"] = str(e)[:300]
            with _jobs_lock:
                job = _jobs[scenario_id]
                done += int(job.get("done") or 0)            # each pass counts from zero
                nxt = _next_queued(job)
            if nxt is not None:
                req = nxt
                continue
            # Still `running`: the worker's resume cannot start a second job meanwhile.
            _settle_request(scenario_id, done)               # never raises
            with _jobs_lock:
                job = _jobs[scenario_id]
                nxt = _next_queued(job)
                if nxt is None:
                    job.pop("rerun", None)
                    job["running"] = False
                    hooks = job.pop("on_end", None) or []
                    paused = job.get("paused")
            if nxt is not None:
                req = nxt
                continue
            break
        _mark_extraction(scenario_id, "finish")              # never raises
        for hook in hooks:
            try:
                hook(paused)
            except Exception as e:                           # noqa: BLE001 - the run is over
                logger.warning(f"extraction {scenario_id}: end hook: {e}")

    threading.Thread(target=_run, daemon=True, name=f"extraction-{scenario_id}").start()
    return {"status": "started"}


def extraction_running(scenario_id: str) -> bool:
    """Does an extraction job run for the scenario in this process?"""
    with _jobs_lock:
        return bool((_jobs.get(scenario_id) or {}).get("running"))


def extraction_paused_at(scenario_id: str) -> float | None:
    """The epoch second the scenario's last extraction run was stopped early (its watch), or
    None: not stopped, or no run in memory."""
    with _jobs_lock:
        value = (_jobs.get(scenario_id) or {}).get("paused_at")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def when_extraction_ends(scenario_id: str, callback) -> bool:
    """Call `callback(paused)` once the scenario's running extraction ends, from its thread,
    with the reason it stopped early (`paused`, None when it went to the end). At once, from
    here, when none is running. Returns True when the call is left for the end of the run.

    The pipeline waits for the extraction a bounded time (`pipeline.EXTRACTION_WAIT_S`),
    then lets it run in the background: what the run's end means (a finished pipeline, or
    one whose paid work the daily cost ceiling stopped) is then known only here."""
    with _jobs_lock:
        job = _jobs.get(scenario_id)
        if job and job.get("running"):
            job.setdefault("on_end", []).append(callback)
            return True
        paused = (job or {}).get("paused")
    callback(paused)
    return False


def reset_given_up(scenario_id: str) -> int:
    """Give back their attempts to the scenario's relevant articles that failed three times
    and that a run would still read (`_given_up`): never read, or holding an extraction a run
    would read again (a newer extraction version, a text cut under a smaller limit). Returns
    how many."""
    ids = [int(r["id"]) for r in _relevant_rows(scenario_id) if _given_up(r)]
    if not ids:
        return 0
    with engine.begin() as conn:
        conn.execute(text("UPDATE literature_document SET extraction_attempts = 0, extraction_timeouts = 0 "
                          "WHERE id = ANY(CAST(:ids AS bigint[]))"), {"ids": ids})
    return len(ids)


#: What a call that reads a full text uses, when llm_usage has too few of them to say: the
#: measured average of the 28 October bill, about 10k prompt and 3.1k output tokens (0.0057 USD
#: on the OpenAI bulk model it was measured on). Of the prompt, the system prompt (about 1.5k
#: tokens) is what a provider with a prompt cache reads from it after the first call: Claude's
#: bulk role marks it for the cache (`claude_provider._CACHED_ROLES`), at a tenth of the input
#: price on Haiku. And the prompt size from which a metered extraction call is taken for one
#: that read a full text (an abstract call is 1.8k to 3.8k input tokens).
FULLTEXT_CALL_PROMPT_TOKENS = 10000
FULLTEXT_CALL_COMPLETION_TOKENS = 3100
FULLTEXT_CALL_CACHED_PROMPT_TOKENS = 1500
_FULLTEXT_CALL_MIN_PROMPT_TOKENS = 6000
_COST_SAMPLE_MIN_CALLS = 50


def _fulltext_call_fallback_usd(model: str) -> float:
    """The measured average call (FULLTEXT_CALL_*_TOKENS) at the price of `model`, its system
    prompt read from the cache when `model` is a Claude model. Never raises."""
    try:
        import llm_usage as _lu
        cached = FULLTEXT_CALL_CACHED_PROMPT_TOKENS if _lu.is_claude_model(model) else 0
        return round(_lu.cost_usd(model, FULLTEXT_CALL_PROMPT_TOKENS, FULLTEXT_CALL_COMPLETION_TOKENS,
                                  cache_read_tokens=cached), 6)
    except Exception as e:                                   # noqa: BLE001 - an estimate, never blocking
        logger.debug(f"fulltext_call_fallback_usd: {e}")
        return 0.0057


def fulltext_call_cost_usd() -> float:
    """The average price of one extraction call that read a full text ON THE BULK MODEL IN
    FORCE (`_model("bulk")`, which the provider switch moves): what llm_usage metered for that
    model over 30 days (`extraction:chat` calls with a full-text-sized prompt), its cache reads
    and writes priced at their own rates; or the measured average call at that model's price
    (`_fulltext_call_fallback_usd`) when fewer than 50 such calls were metered. It averaged
    every model of the 30 days at a single price per token, so after a switch to Claude the
    re-read was priced at a mix of both providers, and from the OpenAI constant when Claude had
    too few calls; Claude's prompt counts its cache reads, priced as full input. Never raises:
    the estimate is shown beside a button, it must not take the panel down."""
    model = _model("bulk")
    try:
        import llm_usage as _lu
        with engine.connect() as conn:
            row = conn.execute(text("""
                SELECT COUNT(*) AS n, AVG(prompt_tokens) AS p, AVG(completion_tokens) AS c,
                       AVG(COALESCE(cache_read_tokens, 0)) AS r, AVG(COALESCE(cache_write_tokens, 0)) AS w
                FROM llm_usage
                WHERE purpose = 'extraction:chat' AND model = :model AND ts > now() - interval '30 days'
                  AND prompt_tokens >= :min_prompt
            """), {"model": model, "min_prompt": _FULLTEXT_CALL_MIN_PROMPT_TOKENS}).mappings().first()
        if not row or int(row["n"] or 0) < _COST_SAMPLE_MIN_CALLS:
            return _fulltext_call_fallback_usd(model)
        cost = _lu.cost_usd(model, int(float(row["p"] or 0)), int(float(row["c"] or 0)),
                            cache_read_tokens=int(float(row["r"] or 0)),
                            cache_write_tokens=int(float(row["w"] or 0)))
        return round(cost, 6) if cost > 0 else _fulltext_call_fallback_usd(model)
    except Exception as e:                                   # noqa: BLE001 - an estimate, never blocking
        logger.debug(f"fulltext_call_cost_usd: {e}")
        return _fulltext_call_fallback_usd(model)


def _fulltext_retry_hours() -> float:
    """FULLTEXT_ERROR_RETRY_S in hours, for the panel. Never raises."""
    try:
        from .pipeline import FULLTEXT_ERROR_RETRY_S     # lazy: pipeline is loaded before, read at call time
        return round(int(FULLTEXT_ERROR_RETRY_S) / 3600.0, 1)
    except Exception:                                        # noqa: BLE001
        return 6.0


#: The counts of `extraction_status`, each a FILTER over the per-row flags of
#: `_status_flags_sql`, in the order the panel reads them.
_STATUS_COUNTS = {
    "n_relevant": "TRUE",
    "n_extracted": "done",
    "n_from_fulltext": "done AND source = 'fulltext'",
    "n_from_abstract": "done AND source = 'abstract'",
    # Of the relevant, those the next run reads; of them, those already extracted that it
    # reads again: a newer extraction version, or a text cut under a smaller limit than
    # today's.
    "n_pending": "needs",
    "n_to_reread": "needs AND done",
    # Read once: an article whose full text is not settled yet waits for it, instead of
    # being read from its abstract now and again when its text arrives. Of them, those whose
    # last attempt ended in an error (a source that did not answer): asked again by itself
    # once FULLTEXT_ERROR_RETRY_S has passed, then read once.
    "n_waiting_fulltext": "waiting",
    "n_waiting_fulltext_error": "waiting AND outcome = 'error'",
    # Left alone after `_MAX_ATTEMPTS` failures, split between the never read and those
    # holding an earlier extraction (kept) whose re-read failed: from the full text that
    # arrived since, under a newer extraction version, or from a text cut under a smaller
    # limit than today's (audit A5-07). Of them, those whose calls timed out _MAX_TIMEOUTS
    # times in a row: a timed-out answer is billed, so they are not asked again by themselves.
    "n_given_up": "given_up",
    "n_given_up_unread": "given_up AND NOT done",
    "n_given_up_reread": "given_up AND done",
    "n_given_up_timeout": f"given_up AND timeouts >= {_MAX_TIMEOUTS}",
    # Read through the condensed retry: at most _CONDENSED_MAX_OBSERVATIONS rows kept. Answers
    # cut at their ceiling whose complete rows were kept, from that one call. Read from a
    # text cut at the size limit: the end of the paper was not read.
    "n_condensed": "done AND condensed",
    "n_salvaged": "done AND salvaged",
    "n_truncated": "done AND truncated",
}


def _status_flags_sql() -> str:
    """One row per relevant article, the flags `extraction_status` counts: the SQL twins of
    `_needs_extraction`, `_waiting_for_fulltext` and `_given_up`, and the few scalars of the
    extraction it reads. Nothing of the extraction itself leaves the database. Built at the
    call: the twins read the text limit in force."""
    ex = "d.extraction_json"

    def _is_true(key: str) -> str:
        # `ex.get(key) is True`: the JSON true, not the string "true".
        return f"COALESCE({ex}->'{key}' = 'true'::jsonb, FALSE)"

    # The columns the twins read, the extraction detoasted ONCE per row: `|| '{}'` hands
    # back the value read whole (or an array for a non-object, which no twin reads as one),
    # and OFFSET 0 keeps the subquery from being folded into the outer one, where each of
    # the twenty-odd reads of `extraction_json` would decompress it again (100 ms for a
    # thousand 16 KB extractions, against about 20 ms read once).
    return f"""
        SELECT COALESCE(jsonb_typeof({ex}) = 'object', FALSE) AS done,
               {ex}->>'source' AS source,
               {needs_extraction_sql('d')} AS needs,
               {waiting_for_fulltext_sql('d')} AS waiting,
               {given_up_sql('d')} AS given_up,
               d.fulltext_outcome AS outcome,
               COALESCE(d.extraction_timeouts, 0) AS timeouts,
               {_is_true('condensed')} AS condensed,
               {_is_true('salvaged')} AS salvaged,
               {_is_true('truncated')} AS truncated,
               CASE WHEN jsonb_typeof({ex}->'observations') = 'array'
                    THEN jsonb_array_length({ex}->'observations') ELSE 0 END AS n_obs,
               {_json_int_sql(ex, 'n_rows_dropped', 0)} AS rows_dropped
        FROM (
            SELECT d.id, d.abstract, d.extraction_attempts, d.extraction_timeouts,
                   d.has_fulltext_chunk, d.project_context, d.fulltext_outcome,
                   d.fulltext_errors, d.fulltext_checked_at,
                   d.extraction_json || '{{}}'::jsonb AS extraction_json
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
            OFFSET 0
        ) d
    """


def extraction_counts(scenario_id: str, threshold: float | None = None) -> dict[str, int]:
    """The counts of `extraction_status`, over EVERY relevant article, in SQL: two
    statements, one scan of the subset for the flags and one for the re-reads on offer.

    It loaded every relevant article's whole extraction (`_relevant_rows`) to count it, and
    two pollers asked for it every 3 to 4 seconds for the whole of a run (audit A5-03): the
    observations, quotes and coverage of a thousand papers crossed the connection and were
    parsed into Python a thousand times an hour, to give twenty integers. The Python
    predicates stay the job's (`_run_rows`); their twins here are held to them by an
    agreement matrix (tests/test_extraction_status_is_counted_in_sql.py)."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    counts = ",\n".join(f"COUNT(*) FILTER (WHERE {pred}) AS {name}" for name, pred in _STATUS_COUNTS.items())
    with engine.connect() as conn:
        head = conn.execute(text(f"""
            SELECT {counts},
                   COALESCE(SUM(n_obs) FILTER (WHERE done), 0) AS n_observations,
                   COALESCE(SUM(rows_dropped) FILTER (WHERE done), 0) AS n_rows_dropped
            FROM ({_status_flags_sql()}) f
        """), {"sid": scenario_id, "thr": thr}).mappings().first() or {}
        # Les relectures depuis le texte intégral offertes : leur sonde des morceaux reste
        # hors du balayage des comptes, qu'elle priverait de ses plans parallèles.
        n_upgradable = conn.execute(text(f"""
            SELECT COUNT(*)
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
              AND d.extraction_json->>'source' = 'abstract' AND {has_fulltext_chunk_sql('d')}
              AND {upgradable_sql('d')}
        """), {"sid": scenario_id, "thr": thr}).scalar()
    out = {k: int(v or 0) for k, v in dict(head).items()}
    out["n_upgradable"] = int(n_upgradable or 0)
    return out


def failure_counts(scenario_id: str, threshold: float | None = None) -> dict[str, Any]:
    """The relevant articles whose last call failed (`extraction_error`), by kind
    (`FAILURE_KINDS`, an unknown word counted as `error`): `n_failing`, those a run still
    reads (attempts left: the request resumes them), and `failure_kinds`, those and the given
    up together, per kind. `n_given_up_unrecorded`: given up before the reason was recorded.
    One statement over the few rows that carry an error. Never raises (zeros, logged)."""
    out: dict[str, Any] = {"n_failing": 0, "failure_kinds": {}, "n_given_up_recorded": 0}
    try:
        thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
        with engine.connect() as conn:
            rows = conn.execute(text(f"""
                SELECT split_part(d.extraction_error, ':', 1) AS kind,
                       COUNT(*) FILTER (WHERE {needs_extraction_sql('d')}) AS failing,
                       COUNT(*) FILTER (WHERE {given_up_sql('d')}) AS given_up
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id
                WHERE ars.scenario_id = :sid AND d.extraction_error IS NOT NULL
                  AND {relevant_gate_sql('d', 'ars', ':thr')}
                GROUP BY 1
            """), {"sid": scenario_id, "thr": thr}).mappings().all()
    except Exception as e:                                   # noqa: BLE001 - a detail of the panel
        logger.warning(f"failure_counts {scenario_id}: {e}")
        return out
    kinds: Counter = Counter()
    for r in rows:
        kind = r["kind"] if r["kind"] in FAILURE_KINDS else "error"
        n = int(r["failing"] or 0) + int(r["given_up"] or 0)
        out["n_failing"] += int(r["failing"] or 0)
        out["n_given_up_recorded"] += int(r["given_up"] or 0)
        if n:
            kinds[kind] += n
    out["failure_kinds"] = {k: kinds[k] for k in FAILURE_KINDS if kinds[k]}
    return out


def extraction_status(scenario_id: str) -> dict[str, Any]:
    """Where the scenario stands, counted over ALL its relevant articles, in SQL
    (`extraction_counts`), with the failures by reason (`failure_counts`) and the request
    being carried to its end (`request`: why it stopped, what is left, when it resumes)."""
    c = extraction_counts(scenario_id)
    fails = failure_counts(scenario_id)
    n_upgradable = c["n_upgradable"]
    with _jobs_lock:
        job = dict(_jobs.get(scenario_id) or {})
    _started, _finished = _extraction_marks(scenario_id)
    _stale = scores_stale_since(scenario_id)
    return {
        "scenario_id": scenario_id,
        "n_relevant": c["n_relevant"],
        "n_extracted": c["n_extracted"],
        "n_from_fulltext": c["n_from_fulltext"],
        "n_from_abstract": c["n_from_abstract"],
        "n_pending": c["n_pending"],
        "n_to_reread": c["n_to_reread"],
        "n_waiting_fulltext": c["n_waiting_fulltext"],
        "n_waiting_fulltext_error": c["n_waiting_fulltext_error"],
        "fulltext_retry_hours": _fulltext_retry_hours(),
        # Read from the abstract, and a full text is stored now: read again ONLY when asked
        # (`reread_fulltext`), at about this price.
        "n_upgradable": n_upgradable,
        "upgrade_estimate_usd": (round(n_upgradable * fulltext_call_cost_usd(), 2) if n_upgradable else 0.0),
        "n_observations": c["n_observations"],
        "n_given_up": c["n_given_up"],
        "n_given_up_unread": c["n_given_up_unread"],
        "n_given_up_reread": c["n_given_up_reread"],
        "n_given_up_timeout": c["n_given_up_timeout"],
        # Of `n_pending`, those whose last call failed: the request's next run tries them again
        # (three attempts in all, then `n_given_up`). And every failed paper, given up or not,
        # by the kind of its last failure; the given up from before the reason was recorded
        # are `n_given_up` minus those counted here.
        "n_failing": fails["n_failing"],
        "failure_kinds": fails["failure_kinds"],
        "n_given_up_unrecorded": max(0, c["n_given_up"] - fails["n_given_up_recorded"]),
        "n_condensed": c["n_condensed"],
        "n_salvaged": c["n_salvaged"],
        "n_truncated": c["n_truncated"],
        "max_chars": extraction_max_chars(),
        # Rows of the model's answers that are in no extraction: each reason counted apart
        # (`rows_dropped`), since a row can also be one cut at the limit of a paper, or not a
        # row at all, which the single total used to report as a sheet or covariate problem.
        "n_rows_dropped": c["n_rows_dropped"],
        "running": bool(job.get("running")),
        "job": ({**{k: job.get(k, 0) for k in _JOB_COUNTS}, "paused": job.get("paused"),
                 "paused_at": job.get("paused_at"),
                 # `fulltext` while a run started by hand downloads the texts it waits for.
                 "phase": job.get("phase"), "fulltext_done": job.get("fulltext_done", 0),
                 "fulltext_total": job.get("fulltext_total", 0),
                 # The relevant subset moved during the run: each move starts a generation
                 # over the new one; `corpus_kept_moving` past _MAX_GENERATIONS.
                 "generation": job.get("generation", 0), "stopped": job.get("stopped")}
                if job else None),
        # The scoring question changed on the scored corpus, and no full score pass has
        # answered it yet: the relevant subset is the old question's, nothing is paid.
        "scores_stale_since": _stale.isoformat() if hasattr(_stale, "isoformat") else _stale,
        # A start without an end, and no job in memory: an API restart cut the run (A5-27).
        "interrupted": bool(_started and not _finished and not job.get("running")),
        # The request someone made and that is not finished: carried to its end by the
        # background worker (`resume_requested_extractions`), None when there is none.
        "request": request_view(_load_request(scenario_id)),
        "started_at": _started.isoformat() if _started else None,
        "finished_at": _finished.isoformat() if _finished else None,
        "version": EXTRACTION_VERSION,
    }


# ─────────────────────────────────────────────────────────────────────────────
# The REDUCE half: counts over EVERY relevant article, in SQL, no LLM
# ─────────────────────────────────────────────────────────────────────────────
# What the assistant and the reviewers need is not a paragraph written from 24 excerpts
# but "how many of the relevant papers report sex-disaggregated data", counted over all of
# them. The map step above wrote the per-article facts; this aggregates them, the way
# api/digest.py does for the concepts.
#
# Two things the figures must never hide. The DENOMINATOR: only articles already extracted
# can be counted, so every count says out of how many, and how many relevant articles are
# still unread. And the SOURCE: a paper extracted from its abstract alone cannot show a
# table, so its "false" is weaker than a "false" read from the full text. Both are reported
# next to the count, not behind it.

_COVERAGE_LABELS_FR = {
    "sex_gender": "sexe ou genre", "age": "age", "occupation": "profession",
    "kap_risk_perception": "connaissances, attitudes, pratiques ou perception du risque",
    "ppe": "equipements de protection", "vaccination": "vaccination",
    "human_testing": "tests chez l'humain", "animal_host": "hotes animaux",
    "environment": "environnement", "vector": "vecteurs",
}
_TOP_GROUPS = 12


def normalise_group(index, sheet: str, group: str) -> str:
    """A group as the codebook names it (its level-1 key), else the folded text."""
    return normalise(index, sheet or "", group, "")["group_key"] or (group or "").lower()
_TOP_CRUDE = 12

_OBS_FROM = """
    FROM literature_document d
    JOIN article_scenarios ars ON ars.document_id = d.id
    CROSS JOIN LATERAL jsonb_array_elements(d.extraction_json->'observations') AS o
    WHERE ars.scenario_id = :sid AND {gate}
      AND jsonb_typeof(d.extraction_json->'observations') = 'array'
"""


def extraction_digest(scenario_id: str, threshold: float | None = None) -> dict[str, Any]:
    """Counts over ALL the relevant articles of what the extraction found.

    `n_extracted` is the denominator of every proportion below it; `n_relevant` -
    `n_extracted` articles have not been read yet and say nothing. `coverage[key]` counts
    the extracted articles that report the item, and `coverage_fulltext[key]` the ones read
    from the full text. `crude_counts` sums cases and population over rows that report both
    and whose quote was found in the text: it is a tally, NOT a pooled estimate (the
    populations differ, the labels are free text until the codebook, and one population can
    appear in two rows), and the digest says so."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    gate = relevant_gate_sql("d", "ars", ":thr")
    out: dict[str, Any] = {"scenario_id": scenario_id, "threshold": thr, "version": EXTRACTION_VERSION}
    try:
        cov_sql = ",\n".join(
            f"COUNT(*) FILTER (WHERE d.extraction_json->'coverage'->>'{k}' = 'true') AS c_{k}, "
            f"COUNT(*) FILTER (WHERE d.extraction_json->'coverage'->>'{k}' = 'true' "
            f"AND d.extraction_json->>'source' = 'fulltext') AS f_{k}" for k in COVERAGE_KEYS)
        with engine.connect() as conn:
            head = _rows(conn, f"""
                SELECT COUNT(*) AS n_relevant,
                       COUNT(*) FILTER (WHERE jsonb_typeof(d.extraction_json) = 'object') AS n_extracted,
                       COUNT(*) FILTER (WHERE d.extraction_json->>'source' = 'fulltext') AS n_fulltext,
                       COUNT(*) FILTER (WHERE d.extraction_json->>'source' = 'abstract') AS n_abstract,
                       COUNT(*) FILTER (WHERE d.extraction_json->>'truncated' = 'true') AS n_truncated,
                       COUNT(*) FILTER (WHERE d.extraction_json->>'condensed' = 'true') AS n_condensed,
                       COUNT(*) FILTER (WHERE d.extraction_json->>'salvaged' = 'true') AS n_salvaged,
                       COUNT(*) FILTER (WHERE jsonb_typeof(d.extraction_json) IS DISTINCT FROM 'object'
                           AND NOT ({extraction_text_sql('d')})) AS n_title_only,
                       COUNT(*) FILTER (WHERE jsonb_typeof(d.extraction_json) IS DISTINCT FROM 'object'
                           AND {extraction_text_sql('d')}
                           AND COALESCE(d.extraction_attempts, 0) >= {_MAX_ATTEMPTS}) AS n_given_up,
                       {cov_sql}
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id
                WHERE ars.scenario_id = :sid AND {gate}
            """, scenario_id, thr)[0]
            out["n_relevant"] = int(head["n_relevant"] or 0)
            out["n_extracted"] = int(head["n_extracted"] or 0)
            out["n_fulltext"] = int(head["n_fulltext"] or 0)
            out["n_abstract"] = int(head["n_abstract"] or 0)
            # Read from a text cut at the size limit (its end unread), and through the
            # condensed retry (at most _CONDENSED_MAX_OBSERVATIONS rows kept): fewer rows than the paper reports.
            out["n_truncated"] = int(head["n_truncated"] or 0)
            out["n_condensed"] = int(head["n_condensed"] or 0)
            # Cut at the model's ceiling, the complete rows kept from that one call.
            out["n_salvaged"] = int(head["n_salvaged"] or 0)
            out["max_chars"] = extraction_max_chars()
            out["n_unread"] = out["n_relevant"] - out["n_extracted"]
            # Pourquoi un article pertinent n'est pas extrait. Sans ces deux lignes les
            # tuiles ne tombaient pas juste : « 1 011 pertinents, 539 extraits, 338 texte
            # intégral, 201 résumé » se lisait comme quatre nombres qui devaient faire une
            # somme. Ils en font deux : extraits = intégral + résumé, et pertinents =
            # extraits + rien à lire (titre seul) + laissés de côté + en attente. « Rien à
            # lire » est la règle de l'extraction elle-même (`extraction_text_sql`) : la
            # tuile avait la sienne et contredisait le panneau (audit A5-08).
            out["n_title_only"] = min(int(head["n_title_only"] or 0), out["n_unread"])
            out["n_given_up"] = min(int(head["n_given_up"] or 0), out["n_unread"] - out["n_title_only"])
            out["n_waiting"] = out["n_unread"] - out["n_title_only"] - out["n_given_up"]
            out["coverage"] = {k: int(head[f"c_{k}"] or 0) for k in COVERAGE_KEYS}
            out["coverage_fulltext"] = {k: int(head[f"f_{k}"] or 0) for k in COVERAGE_KEYS}
            # Coverage CROSSED with place. The digest already said how many articles report
            # sex or age, and the corpus digest already said how many are European, but the
            # two were counted apart, so "how many European articles report by sex" could
            # not be answered from them: the intersection is a third count, and it is the
            # question a reviewer actually asks. Counted here over the same relevant,
            # extracted set, every row of it, with no sampling.
            #
            # Le pays n'est PAS une colonne : `literature_document.country` est presque
            # toujours vide, et le pays d'une étude est RÉSOLU à la lecture, depuis le texte
            # de lieu que l'extraction a relevé (« Lombardy, Italy »), par le même résolveur
            # et le même index NUTS que l'onglet Géographie. Une première version croisait
            # `d.country` en SQL et comptait donc zéro article européen partout, ce qui est
            # pire qu'une absence de réponse : c'est une réponse fausse, et un test le fixe.
            from .geography import NUTS_ISO, get_nuts_index, resolve_location
            index = get_nuts_index()
            place_rows = _rows(conn, f"""
                SELECT d.country AS country,
                       d.extraction_json->'ref'->>'location' AS location,
                       d.extraction_json->'coverage' AS coverage
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id
                WHERE ars.scenario_id = :sid AND {gate}
                  AND jsonb_typeof(d.extraction_json) = 'object'
            """, scenario_id, thr)
            # « En Europe » n'est pas « a un pays européen » : le libellé le plus fréquent des
            # corpus HPAI après les pays eux-mêmes est « Europe », et « Germany and the
            # Netherlands » ou « Europe, Cambodia, China » n'ont pas de pays unique non plus.
            # Le résolveur répond donc à la question européenne à part (`in_europe`), et c'est
            # elle qu'on compte : sans cela, une trentaine d'articles par revue tombaient dans
            # « sans pays » et le compte européen était un plancher qui ne se disait pas.
            n_europe = n_elsewhere = n_no_country = n_europe_no_country = 0
            cov_europe = dict.fromkeys(COVERAGE_KEYS, 0)
            for r in place_rows:
                got = resolve_location(r["location"], r["country"], index) or {}
                in_eu = got.get("in_europe")
                if in_eu is None:
                    n_no_country += 1
                    continue
                if in_eu is False:
                    n_elsewhere += 1
                    continue
                n_europe += 1
                if not got.get("country"):
                    n_europe_no_country += 1
                cov = r["coverage"] if isinstance(r["coverage"], dict) else {}
                for k in COVERAGE_KEYS:
                    if cov.get(k) is True or str(cov.get(k)).lower() == "true":
                        cov_europe[k] += 1
            out["by_place"] = {
                "europe_iso": sorted(NUTS_ISO),
                "n_europe": n_europe,
                # Combien des articles européens le sont sans pays nommable (« Europe »,
                # plusieurs pays) : le lecteur voit pourquoi la carte en montre moins.
                "n_europe_without_country": n_europe_no_country,
                "n_elsewhere": n_elsewhere,
                "n_no_country": n_no_country,
                "coverage_europe": cov_europe,
            }

            out["by_model"] = [
                {"model": r["model"], "prompt_sha": r["prompt_sha"], "n": int(r["n"])}
                for r in _rows(conn, f"""
                    SELECT COALESCE(d.extraction_json->>'model', 'unknown') AS model,
                           COALESCE(d.extraction_json->>'prompt_sha', 'unknown') AS prompt_sha,
                           COUNT(*) AS n
                    FROM literature_document d JOIN article_scenarios ars ON ars.document_id = d.id
                    WHERE ars.scenario_id = :sid AND {gate} AND jsonb_typeof(d.extraction_json) = 'object'
                    GROUP BY 1, 2 ORDER BY n DESC
                """, scenario_id, thr)]
            out["by_sheet"] = [
                {"sheet": r["sheet"], "n_rows": int(r["n_rows"]), "n_articles": int(r["n_articles"]),
                 "n_quote_found": int(r["n_verified"])}
                for r in _rows(conn, f"""
                    SELECT o->>'sheet' AS sheet, COUNT(*) AS n_rows, COUNT(DISTINCT d.id) AS n_articles,
                           COUNT(*) FILTER (WHERE o->>'quote_verified' = 'true') AS n_verified
                    {_OBS_FROM.format(gate=gate)}
                    GROUP BY 1 ORDER BY n_rows DESC
                """, scenario_id, thr)]

            index = get_index(scenario_id)
            ids_by_group: dict[tuple[str, str], set] = {}
            for r in _rows(conn, f"""
                SELECT o->>'sheet' AS sheet, o->>'group' AS grp, array_agg(DISTINCT d.id) AS ids
                {_OBS_FROM.format(gate=gate)} AND NULLIF(TRIM(o->>'group'), '') IS NOT NULL
                GROUP BY 1, 2
            """, scenario_id, thr):
                key = normalise_group(index, r["sheet"], r["grp"])
                ids_by_group.setdefault((r["sheet"], key), set()).update(r["ids"])
            out["top_groups"] = [
                {"sheet": sh, "value": v, "n": len(ids)}
                for (sh, v), ids in sorted(ids_by_group.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:_TOP_GROUPS]]

            crude = _rows(conn, f"""
                SELECT o->>'sheet' AS sheet, LOWER(TRIM(o->>'covariate')) AS covariate,
                       COUNT(DISTINCT d.id) AS n_studies,
                       SUM((o->>'n_cases')::numeric) AS n_cases,
                       SUM((o->>'pop_risk')::numeric) AS pop_risk
                {_OBS_FROM.format(gate=gate)}
                  AND jsonb_typeof(o->'n_cases') = 'number' AND jsonb_typeof(o->'pop_risk') = 'number'
                  AND o->>'quote_verified' = 'true'
                GROUP BY 1, 2 ORDER BY n_studies DESC, pop_risk DESC, 2 LIMIT :top
            """, scenario_id, thr, top=_TOP_CRUDE)
            out["crude_counts"] = [
                {"sheet": r["sheet"], "covariate": r["covariate"], "n_studies": int(r["n_studies"]),
                 "n_cases": float(r["n_cases"] or 0), "pop_risk": float(r["pop_risk"] or 0)}
                for r in crude]
        out["crude_counts_note"] = ("A tally of rows that report both cases and population with a quote "
                                    "found in the text. Not a pooled estimate: populations differ, labels "
                                    "are free text, and one population may appear in two rows.")
        out["complete"] = True
    except Exception as e:                                   # noqa: BLE001 - never blocks the caller
        logger.warning(f"extraction_digest {scenario_id}: {e}")
        out.update({"complete": False, "error": str(e)[:300]})
    return out


def extraction_to_prompt(d: dict | None, max_chars: int = 6000) -> str:
    """The extraction digest as a block for a prompt, or "" when there is nothing to say
    (nothing extracted, or the aggregation failed: an incomplete block must assert nothing).

    It states its own denominator and its source, and tells the model to quote them, so
    "34 papers report sex-disaggregated data" is never read as "34 of all the relevant".

    The instructions come first and the block is cut by whole sections, never mid-line: at
    2,200 characters it was cut from the end, and the crude counts went first, then the
    last line, the very instruction to quote the denominator."""
    from .digest import fit_prompt_sections                  # the same whole-section cut as the digest
    if not d or not d.get("complete") or not d.get("n_extracted"):
        return ""
    n, rel = d["n_extracted"], d["n_relevant"]
    sections = [
        ("Extraction", f"EXTRACTION STRUCTUREE: {n} des {rel} articles pertinents ont ete lus ({d['n_fulltext']} "
                       f"depuis le texte integral, {d['n_abstract']} depuis le resume seul, qui ne contient pas les "
                       f"tableaux : pour eux un element absent est un minorant, pas une absence)."),
        ("Denominateur", f"Toute proportion tiree de ce bloc doit citer son denominateur ({n} articles "
                         f"extraits sur {rel})."),
    ]
    if d.get("n_unread"):
        sections.append(("Non extraits", f"{d['n_unread']} articles pertinents ne sont pas encore extraits : "
                                         f"ne rien conclure sur eux."))
    mandatory = len(sections)
    cov = [f"{_COVERAGE_LABELS_FR[k]} {d['coverage'][k]} (dont {d['coverage_fulltext'][k]} en texte integral)"
           for k in COVERAGE_KEYS if d["coverage"].get(k)]
    sections.append(("Couverture", f"Parmi les {n} articles extraits, rapportent des donnees sur : "
                     + (", ".join(cov) if cov else "aucun des elements suivis (sexe, age, profession, CAP, EPI, vaccination...)") + "."))
    # Coverage crossed with place: the one count a reviewer asks for and that neither the
    # coverage line nor the corpus digest's country list can give, since both are counted
    # on their own. Without it the honest answer was "that would need another step".
    place = d.get("by_place") or {}
    if place.get("n_europe") or place.get("n_elsewhere"):
        euro_cov = [f"{_COVERAGE_LABELS_FR[k]} {place['coverage_europe'][k]}"
                    for k in COVERAGE_KEYS if (place.get("coverage_europe") or {}).get(k)]
        _eu_nc = int(place.get("n_europe_without_country") or 0)
        sections.append(("Europe", (
            f"PAR LIEU, sur les {n} articles extraits : {place['n_europe']} sont situes en Europe, au sens "
            f"des pays NUTS (UE, EEE, Royaume-Uni, Suisse et pays candidats)"
            + (f", dont {_eu_nc} sans pays nommable (\"Europe\", ou plusieurs pays a la fois)" if _eu_nc else "")
            + f", {place['n_elsewhere']} ailleurs, "
            f"{place.get('n_no_country', 0)} dont le lieu ne dit pas. Parmi les articles europeens, rapportent des "
            f"donnees sur : " + (", ".join(euro_cov) if euro_cov else "aucun des elements suivis")
            + ". Ces chiffres croisent la couverture et le lieu : ils repondent a \"combien d'articles "
              "europeens rapportent par sexe\", et ne doivent jamais etre presentes comme \"dans l'UE\" "
              "puisque l'ensemble NUTS est plus large.")))
    if d.get("by_sheet"):
        sections.append(("Lignes extraites", "Lignes extraites : " + ", ".join(
            f"{r['sheet']} {r['n_rows']} ({r['n_articles']} articles, citation retrouvee {r['n_quote_found']})"
            for r in d["by_sheet"]) + "."))
    if d.get("top_groups"):
        sections.append(("Groupes", "Groupes les plus frequents : " + ", ".join(
            f"{r['value']} [{r['sheet']}] ({r['n']})" for r in d["top_groups"]) + "."))
    if d.get("crude_counts"):
        sections.append(("Totaux bruts", "Totaux bruts (lignes avec cas et population, citation retrouvee ; pas une estimation poolee) : "
                         + "; ".join(f"{r['covariate']} [{r['sheet']}] {r['n_studies']} etudes, "
                                     f"{r['n_cases']:g} cas sur {r['pop_risk']:g}" for r in d["crude_counts"]) + "."))
    return fit_prompt_sections(sections, max_chars, mandatory=mandatory)


# ─────────────────────────────────────────────────────────────────────────────
# Export in the template's shape
# ─────────────────────────────────────────────────────────────────────────────
def _first_author(authors: str | None) -> str:
    """The first author's family name when the stored form makes it clear ("Dressler A",
    "Dressler, Aparna"); otherwise the name as stored, for the reviewer to fix."""
    first = re.split(r";|\n", (authors or "").strip())[0].strip()
    if "," in first:
        head = first.split(",")[0].strip()
        if head and len(head.split()) <= 2:
            return head
    toks = first.split()
    if len(toks) >= 2 and re.fullmatch(r"[A-Z]{1,3}", toks[-1]):
        return " ".join(toks[:-1])
    return first


def _cell(v: Any) -> Any:
    if isinstance(v, bool):
        return "Y" if v else "N"
    if isinstance(v, str):
        # A control character from a PDF text in one quote made openpyxl refuse the whole file.
        from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
        return ILLEGAL_CHARACTERS_RE.sub("", v)
    return v


def template_rows(articles: list[dict], id_prefix: str = ARTICLE_ID_PREFIX, index=None, reviews: dict | None = None,
                  include_rejected: bool = False, nuts_index=None) -> dict[str, list[dict]]:
    """The extractions as template rows: `{"ref": [...], "human_susc": [...], ...}`.
    `articles` are relevant-article rows carrying an `extraction_json`. Pure."""
    out: dict[str, list[dict]] = {"ref": [], **{s: [] for s in SHEETS}}
    for a in articles:
        ex = a.get("extraction_json")
        if not isinstance(ex, dict):
            continue
        aid = article_ref(a["id"], id_prefix)
        ref = ex.get("ref") or {}
        doi = (a.get("doi") or "").strip()
        place = resolve_location(ref.get("location"), a.get("country"), nuts_index) if nuts_index is not None else {}
        out["ref"].append({
            "id": aid, "first_author": _first_author(a.get("authors")),
            "reference": f"https://doi.org/{doi}" if doi and not doi.startswith("http") else doi,
            "year": a.get("year"), "description": ref.get("description"),
            "article_type": ref.get("article_type"), "study_start": ref.get("study_start"),
            "study_end": ref.get("study_end"), "location": ref.get("location"),
            "nuts1": place.get("nuts1"), "nuts2": place.get("nuts2"), "nuts3": place.get("nuts3"),
            "notes_geo": ref.get("notes_geo"),
            "risk_pop": ref.get("risk_pop"), "positive": ref.get("positive"),
            "percent_positive": ref.get("percent_positive"),
            "math_model": ref.get("math_model"), "model_type": ref.get("model_type"),
            # The review's reason, for a paper excluded after it was read (`_excluded_extracted_rows`).
            "exclusion": ((a.get("screening_reason") or "excluded") if a.get("screening_status") == "excluded"
                          else None),
            "screening_status": screening_label(a),
            "source": ex.get("source"), "chars_read": ex.get("chars_read", ex.get("n_chars")),
            "text_cut": ex.get("truncated") is True, "condensed": ex.get("condensed") is True,
            "salvaged": ex.get("salvaged") is True,
        })
        if a.get("screening_status") == "excluded":
            continue                            # REF says why; its data are no evidence of the review
        observations = [o for o in (ex.get("observations") or []) if isinstance(o, dict)]
        if reviews is not None:
            reviewed, _stale = overlay(int(a["id"]), observations, reviews)
        else:
            reviewed = [{**o, "review_status": "unreviewed", "reviews": [], "effective": o} for o in observations]
        for o in reviewed:
            if o["review_status"] == "rejected" and not include_rejected:
                continue
            fields = o["effective"]                              # the reviewers' corrections applied
            sheet = fields.get("sheet")
            if sheet in out:
                row = annotate(index, fields) if index is not None else dict(fields)
                out[sheet].append({**row, "id": aid, "source": ex.get("source"),
                                   # The disease the pooled estimates file this row under (api/diseases.py).
                                   "disease_key": disease_key(fields.get("disease")),
                                   "text_truncated": ex.get("truncated") is True,
                                   "condensed": ex.get("condensed") is True,
                                   "review_status": o["review_status"],
                                   "screening_status": screening_label(a),
                                   "reviewed_by": ", ".join(r["reviewer"] for r in o["reviews"]) or None})
    return out


def _models_line(articles: list[dict]) -> str:
    """'model, prompt abc123 (12 papers); ...' from what each extraction says about itself."""
    c: Counter = Counter()
    for a in articles:
        ex = a.get("extraction_json")
        if isinstance(ex, dict):
            c[(ex.get("model") or "unknown", ex.get("prompt_sha") or "unknown")] += 1
    return "; ".join(f"{m}, prompt {p} ({n} papers)" for (m, p), n in c.most_common())


#: Why a row of the model's answers was dropped, in words (`parse_extraction`, `rows_dropped`).
#: The count used to be reported as "named no sheet of the template, or no covariate" alone,
#: which was wrong for the rows cut at the limit and for what was not an object at all.
DROP_REASONS = {
    "unknown_sheet": "named no sheet of the template",
    "no_covariate": "named no covariate",
    "over_limit": "came after the row limit of one paper",
    "not_an_object": "were not a row at all",
}


def dropped_rows_sentence(reasons: dict[str, int]) -> str:
    """The dropped rows, reason by reason, as one sentence without its full stop; "" when
    nothing was dropped. An unknown reason is named as the code it carries. Pure."""
    parts = [f"{n} {DROP_REASONS.get(k, k)}" for k, n in sorted(reasons.items(), key=lambda kv: -kv[1]) if n]
    if not parts:
        return ""
    return (", ".join(parts[:-1]) + " and " + parts[-1]) if len(parts) > 1 else parts[0]


def _read_counts(articles: list[dict]) -> tuple[int, int, int]:
    """(cut at the size limit, condensed, rows dropped) over the extracted articles."""
    exs = [a["extraction_json"] for a in articles if isinstance(a.get("extraction_json"), dict)]
    return (sum(1 for ex in exs if ex.get("truncated") is True), sum(1 for ex in exs if ex.get("condensed") is True),
            sum(int(ex.get("n_rows_dropped") or 0) for ex in exs))


def _dropped_reasons(articles: list[dict]) -> dict[str, int]:
    """How many rows each reason dropped, over the extracted articles."""
    out: Counter = Counter()
    for a in articles:
        ex = a.get("extraction_json")
        if isinstance(ex, dict) and isinstance(ex.get("rows_dropped"), dict):
            for k, n in ex["rows_dropped"].items():
                try:
                    out[str(k)] += int(n)
                except (TypeError, ValueError):
                    continue
    return dict(out)


#: The geography in full: one row per country, then one per region it holds.
COUNTRY_SHEET_HEADER = ["Country", "ISO 3166-1 alpha-2", "NUTS 0", "Papers", "Rows", "NUTS region", "Region name",
                        "Papers in the region"]


def build_workbook(articles: list[dict], coverage_note: str, id_prefix: str = ARTICLE_ID_PREFIX, index=None,
                   reviews: dict | None = None, include_rejected: bool = False, nuts_index=None,
                   geo: dict | None = None, pooled: dict | None = None,
                   excluded: list[dict] | None = None) -> bytes:
    """An .xlsx with the template's sheets and column titles, plus review columns on the
    right and a README sheet that says what the numbers cover.

    `excluded`: papers read and excluded by the review since (`_excluded_extracted_rows`),
    listed in REF after the others with their reason in the template's Exclusion column, and
    nowhere else.

    With `geo` (the scenario's geography) and `pooled` (a `full` pooled result), three more
    sheets hold the lists that the report and the panel cut: every country with its regions
    (COUNTRIES), every label with its studies, pooled or too few (POOLED), and every comparison
    between two labels (COMPARISONS)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    rows = template_rows(articles, id_prefix, index, reviews, include_rejected, nuts_index)
    n_cut, n_condensed, n_dropped = _read_counts(articles)
    wb = Workbook()
    readme = wb.active
    readme.title = "README"
    lines = [
        "LiteRev structured extraction, shaped like the T2.4 / T4.5 data extraction template.",
        coverage_note,
        "Every row was produced by a model and must be checked against the paper by a reviewer.",
        "'Quote found in text' = N means the model's quote was not found in the text it read: "
        "check that row first.",
        "'Extracted from' = abstract means the paper's full text was not available: tables "
        "are not in abstracts, so most values are missing, not absent from the paper.",
        f"{n_cut} papers were read from a text cut at the size limit ({extraction_max_chars():,} characters "
        "per paper today): the end of their text, often tables and supplementary material, was not "
        "read. REF says which ('Text cut at the size limit') and how much was read ('Characters "
        "read'). The reference list of a full text is not read.",
        f"{n_condensed} papers held more data than one answer of the model can carry and were read "
        f"in a condensed form (at most {_CONDENSED_MAX_OBSERVATIONS} rows each, rows with counts "
        "first): some of their rows are missing. REF says which ('Condensed answer').",
        f"{sum(1 for a in articles if isinstance(a.get('extraction_json'), dict) and a['extraction_json'].get('salvaged') is True)} "
        "papers had an answer cut at the model's ceiling: the complete rows written before the cut "
        "were kept, the rest of the answer is missing. REF says which ('Answer cut, complete rows kept').",
        "NUTS columns are filled from the place name where it matches the NUTS list in use: the "
        "country always, a region only when the list knows it (load Eurostat's NUTS file for the "
        "whole of Europe). A blank means the place could not be resolved, not that it is nowhere.",
        "'Screening status' (REF, and the CSV's screening_status) says where the review stands on each "
        "paper: included at full text, included at title and abstract, or not screened (above the "
        "similarity threshold only). The relevant articles hold all three: keep the included ones for "
        "the studies a PRISMA diagram counts as included, or export with included_only. Papers read "
        "and excluded since are listed at the end of REF with their reason (Exclusion), and nowhere else.",
        "'Review status' says what the reviewers decided (accepted, edited, rejected, conflict or "
        "unreviewed). Edited values are the reviewers' corrections; rejected rows are left out "
        "unless the file was exported with them.",
        "ID is LR + the LiteRev article id: the ID the app shows beside each article, and the ID column "
        "of every LiteRev export (corpus, clusters, concepts, selections, screening), so a row of this "
        "file matches a row of those. Rename it to your initials and a number if needed.",
        "Made with: " + (_models_line(articles) or "unknown") + ".",
    ]
    if n_dropped:
        _why = dropped_rows_sentence(_dropped_reasons(articles))
        lines.insert(7, f"{n_dropped} rows of the model's answers are not in this file"
                        + (f": {_why}." if _why else "."))
    if geo is not None:
        lines.append(f"COUNTRIES: every country of the {geo.get('n_papers', 0)} extracted papers, with its "
                     f"regions; {geo.get('n_unresolved', 0)} papers name no place that resolves to one country.")
    if pooled is not None:
        f = pooled.get("filters") or {}
        lines.append(f"POOLED: every codebook label with its studies ({len(pooled['pooled'])}), pooled when it has "
                     f"at least {f.get('min_studies', 3)} studies. COMPARISONS: every comparison between two "
                     f"labels of a group ({len(pooled['comparisons'])}). Rows whose quote was not found are "
                     "left out" + (", and diseases are kept apart." if f.get("split_disease", True) else "."))
    for line in lines:
        readme.append([line])
    readme.column_dimensions["A"].width = 120
    bold = Font(bold=True)

    ws = wb.create_sheet("REF")
    ws.append([c[0] for c in REF_COLUMNS] + [c[0] for c in REF_READ_COLUMNS])
    ref_excluded = template_rows(excluded, id_prefix, None, None, False, nuts_index)["ref"] if excluded else []
    for r in rows["ref"] + ref_excluded:
        ws.append([_cell(r.get(f)) for _, f in REF_COLUMNS] + [_cell(r.get(f)) for _, f in REF_READ_COLUMNS])
    for key in SHEETS:
        title, cols = SHEET_COLUMNS[key]
        have = {f for _, f in cols}
        extra = [(h, f) for h, f in REVIEW_COLUMNS if f not in have]
        ws = wb.create_sheet(title)
        ws.append([c[0] for c in cols] + [c[0] for c in extra])
        for r in rows[key]:
            ws.append([_cell(r.get(f)) for _, f in cols] + [_cell(r.get(f)) for _, f in extra])
    if geo is not None:
        ws = wb.create_sheet("COUNTRIES")
        ws.append(COUNTRY_SHEET_HEADER)
        for c in geo.get("countries") or []:
            ws.append([_cell(c.get("name")), c.get("iso2"), c.get("nuts0"), c.get("n_papers"), c.get("n_rows")])
            for g in c.get("regions") or []:
                ws.append([_cell(c.get("name")), c.get("iso2"), c.get("nuts0"), None, None, g.get("code"),
                           _cell(g.get("name")), g.get("n_papers")])
    if pooled is not None:
        from .pooling import COMPARISON_HEADER, POOLED_LABEL_HEADER, comparison_rows, pooled_label_rows
        for title, header, body in (("POOLED", POOLED_LABEL_HEADER, pooled_label_rows(pooled["pooled"])),
                                    ("COMPARISONS", COMPARISON_HEADER, comparison_rows(pooled["comparisons"]))):
            ws = wb.create_sheet(title)
            ws.append(header)
            for r in body:
                ws.append([_cell(v) for v in r])
    for ws in wb.worksheets[1:]:
        for c in ws[1]:
            c.font = bold
        ws.freeze_panes = "B2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_long_csv(articles: list[dict], id_prefix: str = ARTICLE_ID_PREFIX, index=None, reviews: dict | None = None,
                   include_rejected: bool = False, nuts_index=None) -> str:
    """One flat table, one row per observation, with its sheet: for scripts and datasets.
    `text_truncated` and `condensed` say, on each row, that its paper was read cut or condensed;
    `disease_key` is the disease the pooled estimates file the row under, however `disease` spells it."""
    rows = template_rows(articles, id_prefix, index, reviews, include_rejected, nuts_index)
    fields = ["id", "sheet", "transmission_mode", "disease", "group", "covariate", "l1", "l2", "value", "descr",
              "notes", "n_cases", "pop_risk", "original_name", "page_section", "source_kind",
              "quote", "quote_verified", "review_status", "reviewed_by", "source", "text_truncated", "condensed",
              "disease_key", "screening_status"]
    buf = io.StringIO()
    w = csv.writer(buf)
    # The ID column is named as in every other export; the rows read it from `id`.
    w.writerow([ARTICLE_ID_COLUMN if f == "id" else f for f in fields])
    for key in SHEETS:
        for r in rows[key]:
            w.writerow([key if f == "sheet" else r.get(f) for f in fields])
    return buf.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
# Endpoints
# ─────────────────────────────────────────────────────────────────────────────
@app.post("/user-scenarios/{scenario_id}/extraction/run")
def run_scenario_extraction(scenario_id: str, max_articles: int = 0, retry_given_up: bool = False,
                            new_variables: bool = False, reread_fulltext: bool = False,
                            _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Extract, in the background, every relevant article that has no extraction yet and
    whose full text is settled (or whose text was cut under a smaller limit than today's).
    The run first downloads the full texts it waits for (`fetch_first`), so that an article
    is read once, from its text. No cap unless `max_articles` or EXTRACTION_MAX_ARTICLES
    says so. `status` is `paused`, with a `reason`, when no call can be made (the master
    switch, the day's budget, the quota circuit breaker), and `scores_stale`, with `since`,
    when the scoring question changed and the corpus is not scored on it yet: its relevant
    subset is the old question's, so nothing is paid until a full score pass (the pipeline,
    or "Recompute scores") answers the new one.

    `reread_fulltext` reads again, and only, the articles read from their abstract whose full
    text is stored now (`n_upgradable`): never done by itself, since that re-read was the
    second call per paper. The answer says how many and about what it costs
    (`upgrade_estimate_usd`), as the panel does before the click.

    `retry_given_up` first gives the articles left alone after three failures their
    attempts back, for when the cause of the failures has been fixed (the answer ceiling
    that cut the richest papers, for one). Only this scenario's relevant articles.

    `new_variables` ALSO reads again the papers that were demonstrably never asked a
    variable the register asks today, which is what adding a variable to the register
    costs. It is false everywhere else, the pipeline included: GET
    `extraction/variable-gap` prices it first, and nothing spends on it without this
    flag. Papers read before that record existed are never swept in by it.

    One click is carried to its end (`persist`, `resume_requested_extractions`): when a run
    stops with articles left (the daily cost ceiling, the brake, an outage, an API restart,
    papers that failed and have attempts left), the background worker starts it again by
    itself, when its cause lifts, until every eligible relevant article is read or given up.
    `request` in the answer (and in the status) says why it waits and when it resumes; POST
    `extraction/stop` ends it."""
    scenario = _get_user_scenario_or_404(scenario_id)
    if not is_one_health(scenario_id):
        # Before anything is written: a generic review's articles are not reset for a template
        # that is not its own.
        raise HTTPException(status_code=409, detail=profile_refusal())
    n_reset = reset_given_up(scenario_id) if retry_given_up else 0
    before = extraction_status(scenario_id) if reread_fulltext else None
    out = start_extraction(scenario_id, scenario.get("name"), max(0, int(max_articles or 0)),
                           new_variables=bool(new_variables), reread_fulltext=bool(reread_fulltext),
                           fetch_first=not reread_fulltext, persist="new")
    if retry_given_up:
        out = {**out, "n_reset": n_reset}
    if before is not None:
        out = {**out, "n_reread": before["n_upgradable"], "estimate_usd": before["upgrade_estimate_usd"]}
    return {**out, **{k: v for k, v in extraction_status(scenario_id).items()
                      if k in ("n_relevant", "n_pending", "n_waiting_fulltext")}}


@app.post("/user-scenarios/{scenario_id}/extraction/stop")
def stop_scenario_extraction(scenario_id: str, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Stop the scenario's extraction: the request is no longer resumed by itself, and a running
    job claims no further article (the calls in flight end, and what they read is kept).
    `status` is `stopping` while such calls end, `stopped` when no job was running."""
    _get_user_scenario_or_404(scenario_id)
    return stop_extraction(scenario_id)


@app.get("/user-scenarios/{scenario_id}/extraction/variable-gap")
def get_scenario_variable_gap(scenario_id: str) -> dict[str, Any]:
    """What a re-read would cost before anything is spent: the variables the register asks
    today, how many papers were demonstrably never asked one of them, and how many were read
    before that record existed, so nobody can tell. Read only."""
    _get_user_scenario_or_404(scenario_id)
    return variable_gap(scenario_id)


@app.get("/user-scenarios/{scenario_id}/extraction/status")
def get_scenario_extraction_status(scenario_id: str) -> dict[str, Any]:
    _get_user_scenario_or_404(scenario_id)
    return extraction_status(scenario_id)


def reverify_quotes(scenario_id: str) -> dict[str, Any]:
    """Check the quote of every stored row of the scenario's relevant extractions again, against
    the paper's WHOLE text (title, abstract, full text, never cut) and with today's check, which
    undoes what a PDF does to text. No model call: only `quote_verified` changes (and the date
    of the check is recorded), so the reviewers' decisions keep their rows. Counts before and
    after."""
    rows = [r for r in _relevant_rows(scenario_id) if isinstance(r.get("extraction_json"), dict)]
    out = {"scenario_id": scenario_id, "n_articles": len(rows), "n_articles_changed": 0, "n_observations": 0,
           "verified_before": 0, "verified_after": 0, "newly_found": 0, "no_longer_found": 0}
    for r in rows:
        ex = r["extraction_json"]
        obs = ex.get("observations") if isinstance(ex.get("observations"), list) else []
        if not obs:
            continue
        with engine.connect() as conn:
            whole = _article_whole_text(conn, r)
        changed = False
        for o in obs:
            if not isinstance(o, dict):
                continue
            before, after = o.get("quote_verified") is True, quote_in_text(o.get("quote"), whole)
            out["n_observations"] += 1
            out["verified_before"] += before
            out["verified_after"] += after
            if before != after:
                out["newly_found" if after else "no_longer_found"] += 1
                o["quote_verified"] = after
                changed = True
        if changed:
            ex["quotes_rechecked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            with engine.begin() as conn:
                # Only if the extraction is still the one that was read: a run may have replaced it.
                n = conn.execute(text("""
                    UPDATE literature_document SET extraction_json = CAST(:j AS jsonb)
                    WHERE id = :id AND extraction_json->>'extracted_at' IS NOT DISTINCT FROM :at
                """), {"j": json.dumps(ex, ensure_ascii=False), "id": r["id"],
                       "at": ex.get("extracted_at")}).rowcount
            out["n_articles_changed"] += int(bool(n))
    return out


@app.post("/user-scenarios/{scenario_id}/extraction/reverify")
def reverify_scenario_quotes(scenario_id: str, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Re-check the quotes of the scenario's stored extractions (see `reverify_quotes`), with no
    model call. 409 while an extraction run is writing them."""
    _get_user_scenario_or_404(scenario_id)
    with _jobs_lock:
        if _jobs.get(scenario_id, {}).get("running"):
            raise HTTPException(status_code=409, detail=say(
                "An extraction run is in progress: re-check the quotes when it ends.",
                "Une extraction est en cours : revérifiez les citations quand elle aura fini."))
    return reverify_quotes(scenario_id)


# ─────────────────────────────────────────────────────────────────────────────
# Seeing a quote in the paper
# ─────────────────────────────────────────────────────────────────────────────
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_MIN_PARTIAL_WORDS = 4


def locate_quote(source_text: str, quote: str | None) -> dict[str, Any] | None:
    """Where a quote sits in the text: `{start, end, partial}` or None.

    Words and figures must match in order, and anything that is not a letter or a digit may
    stand between them, which is what line breaks, hyphenation and spacing in a PDF text look
    like. When the whole quote is not there, the longest run of its first or last words that is
    (at least four) is returned as `partial`, so a reviewer can see where the model most likely
    took it from and how it differs. The first occurrence is returned."""
    words = _WORD.findall(quote or "")
    if not words or not source_text:
        return None

    def find(ws: list[str]) -> tuple[int, int] | None:
        m = re.search(r"\W+".join(re.escape(w) for w in ws), source_text, re.IGNORECASE)
        return (m.start(), m.end()) if m else None

    whole = find(words)
    if whole:
        return {"start": whole[0], "end": whole[1], "partial": False}
    for n in range(len(words) - 1, _MIN_PARTIAL_WORDS - 1, -1):
        for part in (words[:n], words[-n:]):
            hit = find(part)
            if hit:
                return {"start": hit[0], "end": hit[1], "partial": True}
    return None


@app.get("/user-scenarios/{scenario_id}/articles/{article_id}/text")
def get_article_text_window(scenario_id: str, article_id: int, quote: str | None = Query(None, max_length=600),
                            context: int = Query(700, ge=0, le=6000)) -> dict[str, Any]:
    """The text the model read for this article, around a quote: `before`, `match`, `after`.

    `source` is `fulltext` or `abstract`, as for the extraction. `found` says whether the quote
    is in the text, `partial` whether only part of it is; without a match the start of the text
    is returned. The text is the same one the quote was checked against, cut at the same size."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT d.id, d.title, d.abstract FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND d.id = :id
        """), {"sid": scenario_id, "id": article_id}).mappings().first()
        if not row:
            raise HTTPException(status_code=404, detail=say("Article not in this scenario.",
                                                        "Article absent de ce scénario."))
        body, source, truncated = _article_text(conn, dict(row))
    hit = locate_quote(body, quote)
    if hit:
        start, end = hit["start"], hit["end"]
    else:
        start = end = 0
    lo, hi = max(0, start - context), min(len(body), end + context)
    return {"article_id": article_id, "title": row["title"], "source": source, "text_truncated": truncated,
            "n_chars": len(body), "found": bool(hit and not hit["partial"]), "partial": bool(hit and hit["partial"]),
            "start": start, "end": end, "window_start": lo, "window_end": hi,
            "before": body[lo:start], "match": body[start:end], "after": body[end:hi]}


@app.get("/user-scenarios/{scenario_id}/extraction/coverage")
def get_scenario_extraction_coverage(scenario_id: str) -> dict[str, Any]:
    """What the extraction found, counted over ALL the relevant articles (see
    `extraction_digest`): who reports sex, age, KAP, PPE..., and out of how many."""
    _get_user_scenario_or_404(scenario_id)
    return extraction_digest(scenario_id)


def _review_counts(doc_ids: list[int], scenario_id: str) -> dict[int, dict[str, int]]:
    """Per article: observations with a decision, rejected, and in conflict, in this
    scenario. Only the articles that have any decision are read."""
    reviews = load_reviews(doc_ids, scenario_id)
    with_reviews = sorted({d for d, _k in reviews})
    if not with_reviews:
        return {}
    from .extraction_review import combine, observation_keys
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT id, extraction_json->'observations' AS obs FROM literature_document "
                                 "WHERE id = ANY(:ids)"), {"ids": with_reviews}).mappings().all()
    out: dict[int, dict[str, int]] = {}
    for r in rows:
        obs = [o for o in (r["obs"] or []) if isinstance(o, dict)] if isinstance(r["obs"], list) else []
        c = {"n_reviewed": 0, "n_rejected": 0, "n_conflict": 0}
        for k in observation_keys(obs):
            st = combine(reviews.get((int(r["id"]), k), []))["status"]
            if st != "unreviewed":
                c["n_reviewed"] += 1
            c["n_rejected"] += st == "rejected"
            c["n_conflict"] += st == "conflict"
        out[int(r["id"])] = c
    return out


#: Same bound as the PICO list: a page is at most this many articles.
EXTRACTION_PAGE_MAX = 5000


@app.get("/user-scenarios/{scenario_id}/extraction/articles")
def list_scenario_extraction_articles(scenario_id: str, limit: int = EXTRACTION_PAGE_MAX,
                                      offset: int = 0) -> dict[str, Any]:
    """EVERY relevant article of the scenario with what its extraction found, paged.

    The extracted ones come first. The rows carry counts, not the observations (read one
    article's with /articles/{id}/extraction), so the page stays small. The response says
    how many articles exist, how many are extracted and whether more pages remain, so the
    screen never reads a page as the whole corpus."""
    _get_user_scenario_or_404(scenario_id)
    limit = max(1, min(int(limit), EXTRACTION_PAGE_MAX))
    offset = max(0, int(offset))
    thr = _get_scenario_threshold(scenario_id)
    gate = relevant_gate_sql("d", "ars", ":thr")
    obs = ("CASE WHEN jsonb_typeof(d.extraction_json->'observations') = 'array' "
           "THEN d.extraction_json->'observations' ELSE '[]'::jsonb END")
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(f"""
            SELECT d.id, d.title, d.year, d.doi, d.journal,
                   COALESCE(jsonb_typeof(d.extraction_json) = 'object', FALSE) AS has_extraction,
                   d.extraction_json->>'source' AS source,
                   COALESCE(d.extraction_json->>'truncated', 'false') = 'true' AS text_truncated,
                   COALESCE(d.extraction_json->>'condensed', 'false') = 'true' AS condensed,
                   d.extraction_json->'coverage' AS coverage,
                   jsonb_array_length({obs}) AS n_observations,
                   (SELECT COUNT(*) FROM jsonb_array_elements({obs}) o
                     WHERE o->>'quote_verified' = 'true') AS n_quote_found,
                   COALESCE(d.extraction_attempts, 0) AS attempts,
                   -- Why its last call failed (`failure_text`): the kind, then the words.
                   NULLIF(split_part(COALESCE(d.extraction_error, ''), ':', 1), '') AS error_kind,
                   d.extraction_error AS error
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND {gate}
            ORDER BY COALESCE(jsonb_typeof(d.extraction_json) = 'object', FALSE) DESC, d.year DESC NULLS LAST, d.id DESC
            LIMIT :limit OFFSET :offset
        """), {"sid": scenario_id, "thr": thr, "limit": limit, "offset": offset}).mappings().all()]
        head = conn.execute(text(f"""
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE jsonb_typeof(d.extraction_json) = 'object') AS extracted
            FROM literature_document d JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND {gate}
        """), {"sid": scenario_id, "thr": thr}).mappings().first()
    counts = _review_counts([int(r["id"]) for r in rows if int(r["n_observations"] or 0) > 0], scenario_id)
    for r in rows:
        r.update(counts.get(int(r["id"]), {"n_reviewed": 0, "n_rejected": 0, "n_conflict": 0}))
        r["n_observations"] = int(r["n_observations"] or 0)
        r["n_quote_found"] = int(r["n_quote_found"] or 0)
        r["coverage"] = {k: bool((r["coverage"] or {}).get(k)) for k in COVERAGE_KEYS} if r["has_extraction"] else None
    total = int(head["total"] or 0)
    returned = len(rows)
    return {
        "scenario_id": scenario_id, "threshold": thr, "total": total,
        "extracted": int(head["extracted"] or 0), "offset": offset, "limit": limit,
        "returned": returned, "truncated": offset + returned < total,
        "next_offset": offset + returned if offset + returned < total else None,
        "page_max": EXTRACTION_PAGE_MAX, "articles": rows,
    }


@app.get("/user-scenarios/{scenario_id}/articles/{article_id}/extraction")
def get_article_extraction(scenario_id: str, article_id: int) -> dict[str, Any]:
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT d.id, d.title, d.extraction_json, d.extraction_at
            FROM literature_document d JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND d.id = :id
        """), {"sid": scenario_id, "id": article_id}).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail=say("Article not in this scenario.",
                                                        "Article absent de ce scénario."))
    ex = row["extraction_json"]
    stale: list[dict] = []
    if isinstance(ex, dict) and isinstance(ex.get("observations"), list):
        index = get_index(scenario_id)
        stored = [o for o in ex["observations"] if isinstance(o, dict)]
        obs, stale = overlay_annotated(int(row["id"]), stored, index,
                                       load_reviews([int(row["id"])], scenario_id))
        ex = {**ex, "observations": obs}
    return {"id": row["id"], "title": row["title"], "extracted_at": row["extraction_at"],
            "extraction": ex, "stale_reviews": stale}


@app.get("/user-scenarios/{scenario_id}/extraction/dataset")
def export_extraction_dataset(scenario_id: str, include_unreviewed: bool = Query(False)) -> Response:
    """The annotated dataset, one JSON object per line (JSONL): each observation a reviewer
    accepted or corrected, with the quote it rests on, its codebook label, who validated it, and
    the model and prompt that produced it. This is the labelled data the protocol wants for
    training and evaluating extraction models. Rejected and conflicting rows are never in it;
    unreviewed ones only with `include_unreviewed`."""
    _get_user_scenario_or_404(scenario_id)
    rows = [r for r in _relevant_rows(scenario_id) if isinstance(r.get("extraction_json"), dict)]
    reviews = load_reviews([int(r["id"]) for r in rows], scenario_id)
    index = get_index(scenario_id)
    lines = []
    for a in rows:
        ex = a["extraction_json"]
        stored = [o for o in (ex.get("observations") or []) if isinstance(o, dict)]
        obs, _stale = overlay(int(a["id"]), stored, reviews)
        for o in obs:
            st = o["review_status"]
            if st in ("rejected", "conflict") or (st == "unreviewed" and not include_unreviewed):
                continue
            eff = annotate(index, o["effective"])
            lines.append(json.dumps({
                "article": {"id": a["id"], ARTICLE_ID_COLUMN: article_ref(a["id"]), "title": a.get("title"),
                            "doi": a.get("doi"), "year": a.get("year")},
                "observation": {**{k: eff.get(k) for k in ("sheet", "group", "covariate", "value", "descr", "n_cases",
                                                           "pop_risk", "disease", "transmission_mode", "page_section",
                                                           "source_kind", "l1", "l2", "label_path")},
                                "disease_key": disease_key(eff.get("disease"))},
                "quote": eff.get("quote"), "quote_found_in_text": eff.get("quote_verified"),
                "review": {"status": st, "reviewers": [r["reviewer"] for r in o["reviews"]]},
                # Whether the paper was read whole: a cut text or a condensed answer holds fewer
                # rows than the paper reports, which a dataset built from this must know.
                "extraction": {"source": ex.get("source"), "model": ex.get("model"),
                               "prompt_sha": ex.get("prompt_sha"), "extracted_at": ex.get("extracted_at"),
                               "text_truncated": ex.get("truncated") is True, "condensed": ex.get("condensed") is True,
                               "chars_read": ex.get("chars_read", ex.get("n_chars")),
                               "max_chars": ex.get("max_chars", _LEGACY_MAX_CHARS if ex.get("truncated") else None)},
            }, ensure_ascii=False))
    body = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    return Response(content=body, media_type="application/x-ndjson; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="extraction_dataset_{re.sub(r"[^A-Za-z0-9_-]", "_", scenario_id)}.jsonl"',
        "X-Rows": str(len(lines))})


@app.get("/user-scenarios/{scenario_id}/extraction/export")
def export_scenario_extraction(scenario_id: str, format: str = Query("xlsx"),
                               id_prefix: str = Query(ARTICLE_ID_PREFIX, max_length=12),
                               include_rejected: bool = Query(False),
                               included_only: bool = Query(False)) -> Response:
    """The extractions of ALL the relevant articles, as the template workbook (`xlsx`) or
    one flat table (`csv`). Articles not extracted yet are not in it; the README sheet and
    the `X-Coverage` header say how many that is. Each paper says where the review stands on
    it (`screening_label`); `included_only` keeps the studies included at the last screening
    stage reached (full text once it has decided on one, else title and abstract), leaving
    out the papers above the threshold that nobody screened. The workbook's REF also lists
    the papers read and excluded since, with their reason."""
    _get_user_scenario_or_404(scenario_id)
    fmt = (format or "xlsx").lower()
    if fmt not in ("xlsx", "csv"):
        raise HTTPException(status_code=400, detail="format must be xlsx or csv")
    rows = _relevant_rows(scenario_id)
    if included_only:
        _started = _fulltext_started(scenario_id)
        rows = [r for r in rows if _included_final(r, _started)]
    done = [r for r in rows if isinstance(r.get("extraction_json"), dict)]
    from_abs = sum(1 for r in done if r["extraction_json"].get("source") == "abstract")
    n_cut, n_condensed, _dropped = _read_counts(done)
    _set = "included studies" if included_only else "relevant articles"
    n_unscreened = sum(1 for r in done if r.get("screening_status") is None)
    note = (f"{len(done)} of the {len(rows)} {_set} are extracted "
            f"({len(rows) - len(done)} not yet); {from_abs} of them from the abstract only; "
            f"{n_cut} read from a text cut at the size limit; {n_condensed} condensed"
            + (f"; {n_unscreened} of them not screened yet (above the similarity threshold only)."
               if n_unscreened else "."))
    prefix = re.sub(r"[^A-Za-z0-9_-]", "", id_prefix) or ARTICLE_ID_PREFIX
    reviews = load_reviews([int(r["id"]) for r in done], scenario_id)
    if fmt == "csv":
        body, media, ext = (build_long_csv(done, prefix, get_index(scenario_id), reviews, include_rejected)
                            .encode("utf-8-sig"), "text/csv; charset=utf-8", "csv")
    else:
        # The workbook also holds the lists the report and the panel cut: every country, every
        # pooled label (those with too few studies too) and every comparison.
        from .pooling import pooled_estimates
        body, media, ext = (build_workbook(done, note, prefix, get_index(scenario_id), reviews, include_rejected,
                                           get_nuts_index(), geo=geography(scenario_id),
                                           pooled=pooled_estimates(scenario_id, full=True),
                                           excluded=_excluded_extracted_rows(scenario_id)),
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx")
    return Response(content=body, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="extraction_{re.sub(r"[^A-Za-z0-9_-]", "_", scenario_id)}.{ext}"',
        "X-Coverage": note,
    })
