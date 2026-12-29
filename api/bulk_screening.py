"""The corpus filters on a record's own properties, and the bulk exclusion by a rule.

The ISS team, screening scenarios of 4,000 to 277,000 records, asked for two things: to
see at once which records have no abstract, are not in English, or have no full text, and to
exclude all of them in one gesture rather than one by one. This module serves both.

The filters (`GET .../corpus/facets`) count the scenario's records by each value of three
properties, in one statement with a FILTER per count (`scenario_store.corpus_facets_sql`):
an abstract or none, the language (English, another, unknown: api/languages.py), a full text
held or none. It also says what the relevant subset is made of: records above the threshold
or included by hand, never an excluded one, read from their full text when one is held and
from their abstract otherwise. The list itself is filtered by GET .../corpus, through the
same conditions (`scenario_store.corpus_filter_conditions`).

The bulk exclusion (`POST .../bulk-exclusions`) excludes, in one set-based statement and one
transaction, the records that match the filters, with the PRISMA reason of its rule ("No
abstract", "Language other than English", ...), the key that asked for it (`screened_by`), and
a batch number on each link, so that one call undoes exactly that batch. Three rules hold:

- A reviewer's decision is never overwritten. A record already included or excluded, or that
  either double-blind reviewer has voted on, or whose conflict was arbitrated, keeps its
  decision (`reviewer_decision_sql`); the preview counts those records apart.
- In double-blind screening the rule is a PRE-SCREENING step, PRISMA's "records excluded
  before screening": it never writes a vote, so it never enters a kappa; it takes the
  records out of both reviewers' queues at once (api/double_blind.py), so the blinding holds;
  and it never becomes a training label of the queue's model (api/learning.py). Records
  either reviewer has already seen and voted on are left to the reviewers.
- The number the confirmation states is the number written. The client sends the count it
  showed (`expected`); when the corpus moved meanwhile, nothing is written and the answer
  says how many records now match.

A record's language unknown, or not yet classified, is never excluded as "not English", and a
bulk exclusion by language waits until the scenario's records are classified (a background
pass started by the filters' route, `maybe_classify_languages`).

The concept filter of the Corpus tab (`concepts`, `concept_mode`: api/concept_table.py) scopes
the preview and the exclusion as it scopes the list: only the records carrying the concepts
picked are counted and excluded. A concept is something a record HAS, so beside a criterion it
only narrows what the criterion reaches ("No abstract", among the papers on malaria); alone, it
is the criterion itself, and PRISMA records it ("Concept: malaria (pathogen)"), for the
reviewer who excludes every paper on a wrong population at once.

The review's own eligibility criteria (`eligibility`: period, language or design, set by the
creation wizard and read by api/eligibility.py) make a criterion too: the records that FAIL
that one, never those it cannot read (a year, a language or a design nobody stated stays for
the reviewer). PRISMA records the criterion with its values ("Outside the review's period:
2010-2024"). By language, it waits for the classification, as the language filter does.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from fastapi import Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import text

from .concept_table import (check_concept_mode, concept_filter_sql, concepts_phrase,
                            ensure_scenario_concepts, parse_concept_param, scenario_synonyms)
from .core import actor_name_sql, actor_of, app, coded, engine, logger, may_spend, require_api_key
from .eligibility import ELIGIBILITY_CHECKS, eligibility_filter_sql, eligibility_phrase
from .languages import classify_language
from .scenario_store import (CORPUS_LANGUAGE_FILTERS, _get_user_scenario_or_404, corpus_change,
                             corpus_facets, corpus_filter_conditions, decision_origin, in_gate_sql,
                             mark_corpus_change, not_duplicate_sql, relevant_gate_sql,
                             reviewer_decision_sql, scenario_deleted, scenario_threshold_sql,
                             screening_status_sql)


def _ensure_bulk_screening_tables() -> None:
    """One row per bulk exclusion, and what each link it excluded said before it: that is
    what makes it undoable, link by link, without touching a decision made since. The link
    carries the batch number (`article_scenarios.screening_batch_id`, schema_boot)."""
    from .schema_boot import _exec_ddl_isolated
    _exec_ddl_isolated([
        """CREATE TABLE IF NOT EXISTS screening_bulk_action (
               id           BIGSERIAL PRIMARY KEY,
               scenario_id  TEXT NOT NULL,
               criteria     JSONB NOT NULL,
               reason       TEXT NOT NULL,
               excluded     INTEGER NOT NULL DEFAULT 0,
               was_relevant INTEGER NOT NULL DEFAULT 0,
               double_blind BOOLEAN NOT NULL DEFAULT FALSE,
               created_at   TIMESTAMP NOT NULL DEFAULT NOW(),
               created_by   VARCHAR(40),
               undone_at    TIMESTAMP,
               undone_by    VARCHAR(40),
               restored     INTEGER
           )""",
        "CREATE INDEX IF NOT EXISTS ix_screening_bulk_action_scenario"
        " ON screening_bulk_action (scenario_id, id DESC)",
        """CREATE TABLE IF NOT EXISTS screening_bulk_prior (
               batch_id          BIGINT NOT NULL,
               scenario_id       TEXT NOT NULL,
               document_id       BIGINT NOT NULL,
               prior_status      TEXT,
               prior_reason      TEXT,
               prior_screened_at TIMESTAMP,
               prior_screened_by VARCHAR(40),
               PRIMARY KEY (batch_id, document_id)
           )""",
        "CREATE INDEX IF NOT EXISTS ix_screening_bulk_prior_scenario ON screening_bulk_prior (scenario_id)",
    ], "_ensure_bulk_screening_tables")


try:
    _ensure_bulk_screening_tables()
except Exception as _e:  # pragma: no cover - a database without the base tables
    logger.warning(f"_ensure_bulk_screening_tables: {_e}")


# ── Pure: the rule a set of filters makes ────────────────────────────────────
#: The exclusion criteria a bulk exclusion can apply, and the PRISMA reason each records.
#: Written in English, as PRISMA reports them; the interface names them in its language.
BULK_REASONS = {
    "no_abstract": "No abstract",
    "language_other": "Language other than English",
    "language_unknown": "Language not determined",
    # Recorded by the exclusions made before 25 December 2026, and no longer a criterion.
    "no_fulltext": "No full text available",
    "eligibility_period": "Outside the review's period",
    "eligibility_language": "Language not among the review's languages",
    "eligibility_design": "Study design not among the review's designs",
    "concept": "Concept",
}

#: The criterion of the batch that ends a screening on the learned ranking
#: (api/screening_stop.py): undone like the others, and no filter of the list makes it. PRISMA
#: counts its records as screened and excluded by an automation tool, not as removed before.
LEARNED_STOP = "learned_stop"


def check_filters(abstract: bool | None, language: str | None, fulltext: bool | None,
                  eligibility: str | None = None) -> None:
    """422 for a language the filter does not know, or a check the pre-screen does not."""
    if language is not None and language not in CORPUS_LANGUAGE_FILTERS:
        raise HTTPException(status_code=422,
                            detail=f"language must be one of {', '.join(CORPUS_LANGUAGE_FILTERS)}")
    if eligibility is not None and eligibility not in ELIGIBILITY_CHECKS:
        raise HTTPException(status_code=422,
                            detail=f"eligibility must be one of {', '.join(ELIGIBILITY_CHECKS)}")


def bulk_criteria(abstract: bool | None, language: str | None, fulltext: bool | None,
                  concepts: list[tuple[str, str]] | None = None,
                  eligibility: str | None = None) -> list[str]:
    """The exclusion criteria these filters make, in BULK_REASONS order: what a record
    lacks (an abstract), or a language other than English, or none known, or a
    criterion of the review it fails (`eligibility`). A filter on what a record HAS (an
    abstract, English, a full text) narrows the records a criterion reaches but is no
    criterion itself: excluding every English record is not a screening rule. Nor is a full
    text not held (owner's decision, 25 December 2026): PRISMA 2020 counts it as a report not
    retrieved, at the full-text stage, never as an exclusion on title and abstract. The concepts
    picked (`concepts`) are the criterion only when no other filter makes one: beside one,
    they narrow it. Pure."""
    out: list[str] = []
    if abstract is False:
        out.append("no_abstract")
    if language == "other":
        out.append("language_other")
    elif language == "unknown":
        out.append("language_unknown")
    if eligibility:
        out.append(f"eligibility_{eligibility}")
    if not out and concepts:
        out.append("concept")
    return out


def bulk_reason(criteria: list[str], concepts: list[tuple[str, str]] | None = None,
                concept_mode: str = "any", eligibility: dict[str, Any] | None = None) -> str:
    """The PRISMA reason a rule records: its criteria's reasons, joined; the concept
    criterion names its concepts, a criterion of the review its values (`eligibility`, the
    review's criteria). Pure."""
    def one(c: str) -> str:
        if c == "concept" and concepts:
            return f"{BULK_REASONS[c]}: {concepts_phrase(concepts, concept_mode)}"
        if c.startswith("eligibility_"):
            said = eligibility_phrase(eligibility, c.removeprefix("eligibility_"))
            return f"{BULK_REASONS[c]}: {said}" if said else BULK_REASONS[c]
        return BULK_REASONS[c]
    return "; ".join(one(c) for c in criteria)


def _scope_where(abstract: bool | None, language: str | None, fulltext: bool | None,
                 concept_sql: str = "", eligibility_sql: str = "") -> str:
    """The records of `:sid` the filters hold, never a duplicate: the WHERE of the preview
    and of the exclusion, over `ars` (article_scenarios) and `d` (literature_document).
    `concept_sql`: the concept filter's condition (`concept_filter_sql`); `eligibility_sql`:
    "fails this criterion of the review" (`eligibility_filter_sql`); their parameters bound
    by the caller."""
    return " AND ".join(["ars.scenario_id = :sid", not_duplicate_sql("d"),
                         *corpus_filter_conditions(abstract, language, fulltext, "d"),
                         *([concept_sql] if concept_sql else []),
                         *([eligibility_sql] if eligibility_sql else [])])


#: The relevance gate at the scenario's threshold, read in the statement (one InitPlan).
_GATE_NOW = relevant_gate_sql("d", "ars", f"({scenario_threshold_sql(':sid')})")


def _double_blind(conn, scenario_id: str) -> bool:
    """Is the scenario screened double-blind: a reviewer is registered on it (a vote
    registers its reviewer, api/double_blind.py). What a vote protects does not depend on
    it: a record either reviewer voted on is never excluded by a rule, double-blind or not."""
    return bool(conn.execute(text(
        "SELECT EXISTS (SELECT 1 FROM scenario_reviewer WHERE scenario_id = :sid)"),
        {"sid": scenario_id}).scalar())


def _unclassified(conn, scenario_id: str) -> int:
    """The scenario's records whose language is not classified yet (`language_source`)."""
    return int(conn.execute(text(f"""
        SELECT COUNT(*) FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')} AND d.language_source IS NULL
    """), {"sid": scenario_id}).scalar() or 0)


def _preview(conn, scenario_id: str, abstract: bool | None, language: str | None,
             fulltext: bool | None, concept: tuple[str, dict[str, Any]] = ("", {}),
             eligibility: tuple[str, dict[str, Any]] = ("", {})) -> dict[str, Any]:
    """What the exclusion of these filters would do, in one statement: the records that
    match, those it would exclude (no reviewer decision), and those it leaves alone.
    `concept`, `eligibility`: the concept filter's and the review's criterion's (condition,
    parameters)."""
    status = screening_status_sql("d", "ars")
    decided = reviewer_decision_sql("ars")
    row = conn.execute(text(f"""
        SELECT COUNT(*) AS matching,
               COUNT(*) FILTER (WHERE NOT {decided}) AS excludable,
               COUNT(*) FILTER (WHERE {status} = 'included') AS kept_included,
               COUNT(*) FILTER (WHERE {status} = 'excluded') AS already_excluded,
               COUNT(*) FILTER (WHERE {decided} AND {status} IS DISTINCT FROM 'included'
                                  AND {status} IS DISTINCT FROM 'excluded') AS kept_votes,
               COUNT(*) FILTER (WHERE NOT {decided} AND ({_GATE_NOW}) IS TRUE) AS relevant_now,
               COUNT(*) FILTER (WHERE NOT {decided} AND d.language_iso IS NOT NULL
                                  AND d.language_source = 'detected') AS language_detected
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        WHERE {_scope_where(abstract, language, fulltext, concept[0], eligibility[0])}
    """), {"sid": scenario_id, **concept[1], **eligibility[1]}).mappings().first() or {}
    return {k: int(row.get(k) or 0) for k in ("matching", "excludable", "kept_included",
                                               "already_excluded", "kept_votes", "relevant_now",
                                               "language_detected")}


# ── Classifying the languages of a scenario ──────────────────────────────────
#: Records classified per statement: their titles and abstracts are read this many at once.
CLASSIFY_BATCH = 1000
#: The abstract's characters read for the detector (api/languages.DETECT_MAX_CHARS reads less).
_CLASSIFY_ABSTRACT_CHARS = 3000
#: The scenarios whose languages a background pass is classifying in this process.
_CLASSIFYING: dict[str, float] = {}
_CLASSIFY_LOCK = threading.Lock()


def classify_scenario_languages(scenario_id: str, batch: int = CLASSIFY_BATCH) -> int:
    """Classify the language of the scenario's records that have none yet
    (`language_source IS NULL`: stored before api/languages.py, or added without the
    ingestion), and return how many were classified.

    The ids are read once, then the records `batch` at a time, each batch in its own
    transaction: a scenario of 277,000 records never holds its abstracts in memory, and a
    pass cut short keeps what it wrote. The value an archived backfill stored is read as
    such (`classify_language`, `legacy=True`). Idempotent: a record classified meanwhile
    (by the ingestion, or another pass) is not written again."""
    with engine.connect() as conn:
        ids = [int(i) for i in conn.execute(text(f"""
            SELECT ars.document_id FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')} AND d.language_source IS NULL
            ORDER BY ars.document_id
        """), {"sid": scenario_id}).scalars().all()]
    done = 0
    for start in range(0, len(ids), max(1, int(batch))):
        if scenario_deleted(scenario_id):
            break
        chunk = ids[start:start + max(1, int(batch))]
        with engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT id, title, LEFT(abstract, :n) AS abstract, language
                FROM literature_document
                WHERE id = ANY(CAST(:ids AS bigint[])) AND language_source IS NULL
            """), {"ids": chunk, "n": _CLASSIFY_ABSTRACT_CHARS}).all()
        if not rows:
            continue
        found = [(int(r[0]), *classify_language(r[3], r[1], r[2], legacy=True)) for r in rows]
        with engine.begin() as conn:
            done += conn.execute(text("""
                UPDATE literature_document d
                SET language_iso = v.iso, language_source = v.src
                FROM unnest(CAST(:ids AS bigint[]), CAST(:isos AS text[]), CAST(:srcs AS text[]))
                     AS v(id, iso, src)
                WHERE d.id = v.id AND d.language_source IS NULL
            """), {"ids": [f[0] for f in found], "isos": [f[1] for f in found],
                   "srcs": [f[2] for f in found]}).rowcount or 0
    return done


def languages_classifying(scenario_id: str) -> bool:
    return scenario_id in _CLASSIFYING


def maybe_classify_languages(scenario_id: str) -> bool:
    """Start, in the background, the classification of the scenario's records without a
    language, unless one runs already in this process. True while one runs."""
    with _CLASSIFY_LOCK:
        if scenario_id in _CLASSIFYING:
            return True
        _CLASSIFYING[scenario_id] = time.time()

    def _run() -> None:
        t0 = time.perf_counter()
        try:
            n = classify_scenario_languages(scenario_id)
            logger.info(f"languages {scenario_id}: {n} records classified in {time.perf_counter() - t0:.1f}s")
        except Exception as e:                               # noqa: BLE001 - a background pass
            logger.warning(f"languages {scenario_id}: classification stopped ({e})")
        finally:
            with _CLASSIFY_LOCK:
                _CLASSIFYING.pop(scenario_id, None)

    threading.Thread(target=_run, daemon=True, name=f"languages-{scenario_id}"[:60]).start()
    return True


# ── Endpoints ────────────────────────────────────────────────────────────────
@app.get("/user-scenarios/{scenario_id}/corpus/facets")
def get_corpus_facets(scenario_id: str, threshold: float | None = None) -> dict[str, Any]:
    """The counts the corpus filters show beside each of their values, and what the relevant
    subset is made of, at `threshold` (the slider's) or the scenario's own: one statement
    (`corpus_facets_sql`), on the predicates every other count of the page reads.

    Records whose language is not classified yet start the background classification
    (`maybe_classify_languages`), unless a read-only key asks: a read that writes is a write."""
    _get_user_scenario_or_404(scenario_id)
    c = corpus_facets(scenario_id, threshold=threshold)
    total = c["total"]
    unclassified = c["lang_unclassified"]
    classifying = (maybe_classify_languages(scenario_id) if unclassified and may_spend()
                   else languages_classifying(scenario_id))
    with engine.connect() as conn:
        double_blind = _double_blind(conn, scenario_id)
    relevant = c["relevant"]
    return {
        "scenario_id": scenario_id,
        "threshold": c["threshold"],
        "total": total,
        "abstract": {"yes": total - c["no_abstract"], "no": c["no_abstract"]},
        "language": {"en": c["lang_en"], "other": c["lang_other"],
                     "unknown": max(0, total - c["lang_en"] - c["lang_other"]),
                     # Of `unknown`, those not classified yet, and whether a pass runs.
                     "unclassified": unclassified, "classifying": bool(classifying and unclassified),
                     # Of `en` and `other`, those read in the title and abstract rather than
                     # given by the source.
                     "detected": c["lang_detected"]},
        "fulltext": {"yes": c["with_fulltext"], "no": max(0, total - c["with_fulltext"])},
        # The relevant subset, as the analyses read it: above the threshold or included by
        # hand, never an excluded record; read from the full text when one is held, from
        # the abstract otherwise, from the title alone for a record included by hand
        # without either. A full text is never required.
        "relevant": {"total": relevant, "by_hand": c["relevant_by_hand"],
                     "by_threshold": max(0, relevant - c["relevant_by_hand"]),
                     "fulltext": c["relevant_fulltext"], "title_only": c["relevant_title_only"],
                     "abstract_only": max(0, relevant - c["relevant_fulltext"] - c["relevant_title_only"])},
        "excluded": c["excluded"],
        "excluded_by_rule": c["excluded_by_rule"],
        "double_blind": double_blind,
    }


def _plan(conn, scenario_id: str, abstract: bool | None, language: str | None,
          fulltext: bool | None, counts: bool = True, concepts: list[tuple[str, str]] | None = None,
          concept_mode: str = "any", eligibility: str | None = None,
          review_criteria: dict[str, Any] | None = None) -> dict[str, Any]:
    """The preview of a bulk exclusion: its criteria and reason, its counts (unless
    `counts` is false: the exclusion counts what it writes), the double-blind mode, and
    whether it can be applied now (`ready`, else `blocked`). `concepts` scope it to the
    records carrying them (`concept_mode`: any or all); the caller has brought the concept
    table up to date (`ensure_scenario_concepts`). `eligibility`: the criterion of the
    review (`review_criteria`) whose failing records it excludes; 422 for one the review did
    not set."""
    check_filters(abstract, language, fulltext, eligibility)
    concepts = list(concepts or [])
    criteria = bulk_criteria(abstract, language, fulltext, concepts, eligibility)
    el = eligibility_filter_sql(review_criteria, eligibility) if eligibility else ("", {})
    out: dict[str, Any] = {
        "scenario_id": scenario_id,
        "filters": {"abstract": abstract, "language": language, "fulltext": fulltext,
                    "concepts": [f"{t}:{lab}" for t, lab in concepts], "concept_mode": concept_mode,
                    "eligibility": eligibility},
        "concept_labels": [lab for _t, lab in concepts],
        "criteria": criteria,
        "reason": bulk_reason(criteria, concepts, concept_mode, review_criteria),
        **(_preview(conn, scenario_id, abstract, language, fulltext,
                    concept_filter_sql(concepts, concept_mode,
                                       synonyms=scenario_synonyms(scenario_id, conn)), el)
           if counts else {}),
        "double_blind": _double_blind(conn, scenario_id),
        "languages_pending": 0, "ready": True, "blocked": None,
    }
    if not criteria:
        out.update(ready=False, blocked="no_criterion")
    elif language is not None or eligibility == "language":
        pending = _unclassified(conn, scenario_id)
        out["languages_pending"] = pending
        if pending:
            out.update(ready=False, blocked="languages_pending")
    return out


@app.get("/user-scenarios/{scenario_id}/bulk-exclusions/preview")
def preview_bulk_exclusion(
    scenario_id: str,
    abstract: bool | None = Query(None, description="false: the records without an abstract"),
    language: str | None = Query(None, description="en, other or unknown"),
    fulltext: bool | None = Query(None, description="false: the records without a full text"),
    concepts: str | None = Query(None, description="type:label items separated by |: only the records carrying them"),
    concept_mode: str = Query("any", description="any: at least one of the concepts; all: every one"),
    eligibility: str | None = Query(None, description="period, language or design: the records that fail that criterion of the review"),
) -> dict[str, Any]:
    """What excluding the records these filters hold would do. Writes nothing (but the
    concept table, brought up to date for the scenario before it counts).

    `excludable` is the number the exclusion writes: the matching records no reviewer has
    decided. `kept_included`, `already_excluded` and `kept_votes` (a double-blind vote or an
    arbitration without a final inclusion or exclusion) are left as they are. `relevant_now`
    says how many of the excludable records the analyses read today. `ready` is false, with
    `blocked`, when the filters make no exclusion criterion (`no_criterion`) or when the
    scenario's languages are still being classified (`languages_pending`). With `concepts`,
    only the records carrying them are counted; alone, they are the criterion. With
    `eligibility`, the records that fail that criterion of the review."""
    review = _get_user_scenario_or_404(scenario_id)
    refs = parse_concept_param(concepts)
    concept_mode = check_concept_mode(concept_mode)
    if refs:
        ensure_scenario_concepts(scenario_id)
    with engine.connect() as conn:
        # A short count never pays back its JIT compilation (cf. corpus_facets).
        conn.execute(text("SET LOCAL jit = off"))
        return _plan(conn, scenario_id, abstract, language, fulltext, concepts=refs,
                     concept_mode=concept_mode, eligibility=eligibility or None,
                     review_criteria=review.get("eligibility"))


class BulkExclusionIn(BaseModel):
    """The filters of the records to exclude, and the number the confirmation stated."""
    abstract: bool | None = None
    language: str | None = None
    fulltext: bool | None = None
    #: The concept filter of the list (`type:label` items) and how it combines them.
    concepts: list[str] | None = None
    concept_mode: str = "any"
    #: A criterion of the review (period, language or design): the records that fail it.
    eligibility: str | None = None
    #: The count the person confirmed (`excludable` of the preview): when the corpus moved
    #: meanwhile, nothing is written (409) and the answer says the new count.
    expected: int | None = None


def exclude_batch(conn, scenario_id: str, batch_id: int, ids: list[int], reason: str,
                  by: str | None, via: str = "bulk") -> tuple[int, int]:
    """Exclude these records as one batch, their state before it kept for the undo: how many
    were written, and how many of them the analyses read. Shared by the bulk exclusion and by
    the end of a screening (api/screening_stop.py)."""
    decision_origin(conn, via)
    # ONE statement on those links alone: locked, their state kept, excluded. The
    # decision predicate is read again on the locked rows (READ COMMITTED re-checks a
    # row a concurrent decision changed), so a decision made meanwhile is never
    # overwritten.
    row = conn.execute(text(f"""
        WITH old AS (
            SELECT ars.document_id, ars.screening_status, ars.screening_reason,
                   ars.screened_at, ars.screened_by, ({_GATE_NOW}) IS TRUE AS was_relevant
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND ars.document_id = ANY(CAST(:ids AS bigint[]))
              AND NOT {reviewer_decision_sql('ars')}
            FOR UPDATE OF ars
        ), upd AS (
            UPDATE article_scenarios ars
            SET screening_status = 'excluded', screening_reason = :reason,
                screened_at = NOW(), screened_by = :by, screening_batch_id = :bid
            FROM old
            WHERE ars.scenario_id = :sid AND ars.document_id = old.document_id
            RETURNING ars.document_id
        ), kept AS (
            INSERT INTO screening_bulk_prior (batch_id, scenario_id, document_id, prior_status,
                                              prior_reason, prior_screened_at, prior_screened_by)
            SELECT :bid, :sid, old.document_id, old.screening_status, old.screening_reason,
                   old.screened_at, old.screened_by
            FROM old JOIN upd USING (document_id)
            RETURNING document_id
        )
        SELECT (SELECT COUNT(*) FROM kept) AS excluded,
               (SELECT COUNT(*) FROM old WHERE was_relevant) AS was_relevant
    """), {"sid": scenario_id, "reason": reason, "by": by, "bid": batch_id,
           "ids": ids}).mappings().first()
    return int(row["excluded"] or 0), int(row["was_relevant"] or 0)


@app.post("/user-scenarios/{scenario_id}/bulk-exclusions")
def apply_bulk_exclusion(scenario_id: str, payload: BulkExclusionIn, request: Request = None,
                         _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Exclude, in one transaction, the records these filters hold that no reviewer has
    decided, with the PRISMA reason of the rule, the key that asked (`screened_by`), and the
    batch number that its undo reads (`POST .../bulk-exclusions/{id}/undo`).

    Refused (nothing written): without an exclusion criterion (422), while the scenario's
    languages are being classified for a rule on the language (409), and when the number
    of records differs from `expected` (409, with the new count). With `concepts`, only the
    records carrying them are excluded; alone, they are the criterion PRISMA records. With
    `eligibility`, the records that fail that criterion of the review, PRISMA recording it
    with its values."""
    review = _get_user_scenario_or_404(scenario_id)
    f = payload
    refs = parse_concept_param(f.concepts)
    concept_mode = check_concept_mode(f.concept_mode)
    concept = concept_filter_sql(refs, concept_mode, synonyms=scenario_synonyms(scenario_id))
    if refs:
        ensure_scenario_concepts(scenario_id)
    by = actor_of(request)
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL jit = off"))
        plan = _plan(conn, scenario_id, f.abstract, f.language, f.fulltext, counts=False,
                     concepts=refs, concept_mode=concept_mode, eligibility=f.eligibility or None,
                     review_criteria=review.get("eligibility"))
        el = (eligibility_filter_sql(review.get("eligibility"), f.eligibility) if f.eligibility
              else ("", {}))
        if plan["blocked"] == "no_criterion":
            raise HTTPException(status_code=422, detail=coded(
                "bulk_no_criterion",
                "A bulk exclusion needs an exclusion criterion: no abstract, a language other "
                "than English, an undetermined language, a criterion of the "
                "review, or concepts picked."))
        if plan["blocked"] == "languages_pending":
            raise HTTPException(status_code=409, detail=coded(
                "bulk_languages_pending",
                f"The language of {plan['languages_pending']} records is still being determined: "
                "try again in a moment.", n=plan["languages_pending"]))
        batch_id = int(conn.execute(text("""
            INSERT INTO screening_bulk_action (scenario_id, criteria, reason, double_blind, created_by)
            VALUES (:sid, CAST(:c AS jsonb), :reason, :db, :by)
            RETURNING id
        """), {"sid": scenario_id, "c": json.dumps({**plan["filters"], "criteria": plan["criteria"],
                                                    "concept_labels": plan["concept_labels"]}),
               "reason": plan["reason"], "db": plan["double_blind"], "by": by}).scalar())
        # The records the rule reaches, found first by a read that PostgreSQL runs in
        # parallel (a locking read cannot be): it tests every abstract of the scenario.
        ids = [int(i) for i in conn.execute(text(f"""
            SELECT ars.document_id FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE {_scope_where(f.abstract, f.language, f.fulltext, concept[0], el[0])}
              AND NOT {reviewer_decision_sql('ars')}
        """), {"sid": scenario_id, **concept[1], **el[1]}).scalars().all()]
        excluded, was_relevant = exclude_batch(conn, scenario_id, batch_id, ids, plan["reason"], by)
        if f.expected is not None and excluded != int(f.expected):
            # Raised inside the transaction: everything above is rolled back.
            raise HTTPException(status_code=409, detail=coded(
                "bulk_count_changed",
                f"The corpus changed since the preview: {excluded} records match now, not "
                f"{int(f.expected)}. Nothing was excluded.", n=excluded, expected=int(f.expected)))
        if not excluded:
            raise HTTPException(status_code=409, detail=coded(
                "bulk_nothing_to_exclude",
                "No record without a reviewer's decision matches these filters: nothing was excluded."))
        conn.execute(text("UPDATE screening_bulk_action SET excluded = :n, was_relevant = :r WHERE id = :id"),
                     {"n": excluded, "r": was_relevant, "id": batch_id})
        # The relevant subset moved when one excluded record was in it.
        mark_corpus_change(conn, scenario_id, corpus_change(was_relevant > 0))
    logger.info(f"bulk exclusion {scenario_id} #{batch_id}: {excluded} records ({plan['reason']}), "
                f"{was_relevant} of them relevant, by {by}")
    return {"scenario_id": scenario_id, "batch_id": batch_id, "excluded": excluded,
            "was_relevant": was_relevant, "reason": plan["reason"], "criteria": plan["criteria"],
            "double_blind": plan["double_blind"]}


@app.get("/user-scenarios/{scenario_id}/bulk-exclusions")
def list_bulk_exclusions(scenario_id: str, limit: int = 20) -> dict[str, Any]:
    """The scenario's bulk exclusions, newest first: their rule, who applied and who undid
    each, and how many of their records still carry their exclusion (`still_excluded`; a
    reviewer may have decided some since)."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT b.id, b.criteria, b.reason, b.excluded, b.was_relevant, b.double_blind,
                   b.created_at, b.created_by, b.undone_at, b.undone_by, b.restored,
                   {actor_name_sql('b.created_by')} AS created_by_name,
                   {actor_name_sql('b.undone_by')} AS undone_by_name,
                   -- Read through the batch's own rows (an undone batch has none left).
                   (SELECT COUNT(*) FROM screening_bulk_prior p
                    JOIN article_scenarios ars ON ars.scenario_id = p.scenario_id
                     AND ars.document_id = p.document_id AND ars.screening_batch_id = p.batch_id
                    WHERE p.batch_id = b.id) AS still_excluded
            FROM screening_bulk_action b
            WHERE b.scenario_id = :sid
            ORDER BY b.id DESC LIMIT :n
        """), {"sid": scenario_id, "n": max(1, min(int(limit), 200))}).mappings().all()
    return {"scenario_id": scenario_id, "actions": [
        {"id": int(r["id"]), "criteria": (r["criteria"] or {}).get("criteria", []),
         "filters": {k: (r["criteria"] or {}).get(k)
                     for k in ("abstract", "language", "fulltext", "concepts", "concept_mode")},
         "concept_labels": (r["criteria"] or {}).get("concept_labels") or [],
         "reason": r["reason"], "excluded": int(r["excluded"] or 0),
         "was_relevant": int(r["was_relevant"] or 0), "double_blind": bool(r["double_blind"]),
         "created_at": r["created_at"].isoformat() if r["created_at"] else None,
         "created_by": r["created_by"], "created_by_name": r["created_by_name"],
         "undone_at": r["undone_at"].isoformat() if r["undone_at"] else None,
         "undone_by": r["undone_by"], "undone_by_name": r["undone_by_name"],
         "restored": None if r["restored"] is None else int(r["restored"]),
         "still_excluded": int(r["still_excluded"] or 0)} for r in rows]}


@app.post("/user-scenarios/{scenario_id}/bulk-exclusions/{batch_id}/undo")
def undo_bulk_exclusion(scenario_id: str, batch_id: int, request: Request = None,
                        _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Put back exactly the records this bulk exclusion excluded, each with the status,
    reason, date and author it had before. A record a reviewer has decided since keeps
    that decision (`kept`): its link no longer carries the batch number."""
    _get_user_scenario_or_404(scenario_id)
    by = actor_of(request)
    with engine.begin() as conn:
        batch = conn.execute(text("""
            SELECT id, excluded, undone_at FROM screening_bulk_action
            WHERE id = :id AND scenario_id = :sid FOR UPDATE
        """), {"id": int(batch_id), "sid": scenario_id}).mappings().first()
        if batch is None:
            raise HTTPException(status_code=404, detail=coded(
                "bulk_not_found", "No such bulk exclusion in this scenario."))
        if batch["undone_at"] is not None:
            raise HTTPException(status_code=409, detail=coded(
                "bulk_already_undone", "This bulk exclusion has already been undone."))
        decision_origin(conn, "bulk_undo", by)
        row = conn.execute(text(f"""
            WITH back AS (
                UPDATE article_scenarios ars
                SET screening_status = p.prior_status, screening_reason = p.prior_reason,
                    screened_at = p.prior_screened_at, screened_by = p.prior_screened_by,
                    screening_batch_id = NULL
                FROM screening_bulk_prior p
                WHERE p.batch_id = :bid AND ars.scenario_id = :sid
                  AND ars.document_id = p.document_id AND ars.screening_batch_id = :bid
                RETURNING {in_gate_sql('ars')} AS inside
            )
            SELECT COUNT(*) AS restored, COUNT(*) FILTER (WHERE inside) AS back_in FROM back
        """), {"bid": int(batch_id), "sid": scenario_id}).mappings().first()
        restored, back_in = int(row["restored"] or 0), int(row["back_in"] or 0)
        conn.execute(text("DELETE FROM screening_bulk_prior WHERE batch_id = :bid"), {"bid": int(batch_id)})
        conn.execute(text("""
            UPDATE screening_bulk_action SET undone_at = NOW(), undone_by = :by, restored = :n
            WHERE id = :bid
        """), {"bid": int(batch_id), "by": by, "n": restored})
        mark_corpus_change(conn, scenario_id, corpus_change(back_in > 0))
    logger.info(f"bulk exclusion {scenario_id} #{batch_id} undone: {restored} records restored, by {by}")
    return {"scenario_id": scenario_id, "batch_id": int(batch_id), "restored": restored,
            "kept": max(0, int(batch["excluded"] or 0) - restored), "back_in_relevant": back_in}
