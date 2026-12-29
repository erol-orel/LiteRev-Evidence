"""When a reviewer screening alone can stop (27 December 2026).

The screening queue serves the likeliest records first, once the model has learned from the
decisions (api/learning.py). Nothing told the reviewer when reading on had stopped paying:
the audit of a review of 1,258 candidates for 15 studies read all of them.

Two cues, measured on three published reviews (SYNERGY: 2,197, 4,473 and 6,840 records with an
abstract, 25, 38 and 577 included), the queue simulated batch by batch, six starts each:

- `run`: RUN_CUE exclusions in a row since the last inclusion. No study was lost on the
  three, for 15 to 50 % of the records read (medians). It is a habit, not a proof. A shorter
  run is not offered: 50 in a row stopped one simulation at 4 % of the studies, 100 too;
- `statistical`: the test of Callaghan and Müller-Hansen (Systematic Reviews 2020, 9:273).
  For every point of the screening, had the records read since been drawn at random among
  those left, how likely is it to have found so few inclusions if RECALL_TARGET of them were
  not reached yet? Below 1 - CONFIDENCE, the target is held as reached. The queue serves the
  likeliest first, so the test errs on the side of reading more. No study was lost, for 55
  to 83 % of the records read.

Both speak of the records ABOVE the threshold, the queue's own: a study the search missed or
the threshold left below is no part of them.

Stopping is the reviewer's act. The records left in the queue are then excluded by the learned
ranking, an automation tool in PRISMA's sense, never by the reviewer: they are written as one
batch of the bulk exclusions (api/bulk_screening.py), so one call undoes it, they teach the
model nothing, and PRISMA reports them on a line of their own among the records screened. With
two reviewers registered, every record keeps its two votes: no stop is offered.
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from .bulk_screening import LEARNED_STOP, exclude_batch
from .core import actor_of, app, coded, engine, logger, require_api_key
from .fulltext_stage import one_reviewer
from .learning import MIN_PER_CLASS, prior_ratio, status_row
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404, above_threshold_sql,
                             corpus_change, has_abstract_sql, mark_corpus_change, not_duplicate_sql,
                             reviewer_decision_sql, screening_by_threshold_at, screening_status_sql,
                             to_screen_sql, undecided_sql)

#: Exclusions in a row since the last inclusion before the first cue.
RUN_CUE = 200
#: The statistical cue: this share of the queue's studies found, with this confidence.
RECALL_TARGET = 0.95
CONFIDENCE = 0.95


# ── Pure ─────────────────────────────────────────────────────────────────────
def since_last_inclusion(sequence: list[int]) -> int:
    """The exclusions since the last inclusion of a sequence of decisions (1 included)."""
    run = 0
    for v in reversed(sequence):
        if v:
            break
        run += 1
    return run


def recall_p_value(sequence: list[int], population: int, target: float = RECALL_TARGET) -> float:
    """The probability of the decisions seen if `target` of the inclusions were NOT reached.

    `sequence`: the decisions in the order taken (1 included, 0 excluded); `population`: the
    records of the queue, decided or not. For each start i of a final stretch, the records
    read since i are taken as a random draw among those not yet read at i; the smallest
    number of inclusions left at i that keeps the recall below the target is tested against
    what the stretch found (hypergeometric). The smallest p over the starts, as published."""
    n = len(sequence)
    found = sum(sequence)
    if not n or not found or population < n:
        return 1.0
    if population == n:
        return 0.0
    import numpy as np
    from scipy.stats import hypergeom
    before = np.concatenate([[0], np.cumsum(np.asarray(sequence, dtype=int))])[:n]
    start = np.arange(n)
    left = population - start                                   # records not read at i
    # The fewest inclusions in all that would leave the recall under the target, less those
    # found before i.
    missing = int(np.floor(found / target + 1e-9)) + 1 - before
    possible = missing <= left
    p = np.where(possible, hypergeom.cdf(found - before, left, np.minimum(missing, left), n - start), 0.0)
    return float(np.min(p))


def stop_level(*, trained: bool, left: int, included: int, run: int, p_value: float) -> str | None:
    """`statistical`, `run`, or None: nothing to say while the model has not learned, while no
    study was included, or once nothing is left."""
    if not trained or left <= 0 or included <= 0:
        return None
    if p_value < 1 - CONFIDENCE:
        return "statistical"
    return "run" if run >= RUN_CUE else None


# ── Read ─────────────────────────────────────────────────────────────────────
def screening_cue(conn, scenario_id: str) -> dict[str, Any]:
    """Where the screening of the queue stands, and whether it can stop."""
    status = status_row(scenario_id, conn) or {}
    trained = bool(status.get("trained"))
    thr = _get_scenario_threshold(scenario_id)
    ratio = prior_ratio(int(status.get("n_included") or 0), int(status.get("n_excluded") or 0))
    status_sql = screening_status_sql("d", "ars")
    todo = to_screen_sql("d", "ars", ":thr")
    row = conn.execute(text(f"""
        SELECT COUNT(*) FILTER (WHERE {todo}) AS left_to_screen,
               SUM(ars.learned_score * :ratio / (ars.learned_score * :ratio + 1.0 - ars.learned_score))
                   FILTER (WHERE {todo}) AS expected_left,
               COUNT(*) FILTER (WHERE NOT {has_abstract_sql('d')} AND {undecided_sql('d', 'ars')}) AS titles_left
        FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
    """), {"sid": scenario_id, "thr": thr, "ratio": ratio}).mappings().one()
    # The decisions on the queue's records, in the order taken. A rule's exclusion is no
    # decision. Decisions written together (an import) have no order of their own: their
    # inclusions are read last, which can only delay a cue.
    sequence = [int(r[0]) for r in conn.execute(text(f"""
        SELECT CASE WHEN {status_sql} = 'included' THEN 1 ELSE 0 END AS v
        FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
          AND {above_threshold_sql('d', 'ars', ':thr')}
          AND {status_sql} IN ('included', 'excluded') AND ars.screening_batch_id IS NULL
        ORDER BY ars.screened_at ASC NULLS FIRST, v, ars.document_id
    """), {"sid": scenario_id, "thr": thr})]
    left, included = int(row["left_to_screen"] or 0), sum(sequence)
    run = since_last_inclusion(sequence)
    alone = one_reviewer(conn, scenario_id)
    p = recall_p_value(sequence, len(sequence) + left) if trained and left else 1.0
    level = stop_level(trained=trained, left=left, included=included, run=run, p_value=p)
    if not alone or screening_by_threshold_at(scenario_id) is not None:
        level = None
    expected = row["expected_left"]
    return {
        "scenario_id": scenario_id,
        "ordering": "learned" if trained else "relevance",
        "min_per_class": MIN_PER_CLASS,
        "decided": len(sequence), "included": included, "excluded": len(sequence) - included,
        "left": left, "titles_left": int(row["titles_left"] or 0),
        "since_last_inclusion": run, "run_cue": RUN_CUE,
        "expected_left": None if not trained or expected is None else round(float(expected), 1),
        "recall_target": RECALL_TARGET, "confidence": CONFIDENCE, "p_value": round(p, 4),
        "level": level, "one_reviewer": alone,
    }


@app.get("/user-scenarios/{scenario_id}/screening-stop")
def get_screening_stop(scenario_id: str) -> dict[str, Any]:
    """The order of the screening queue, how far the screening is, and the stopping cue
    (`level`: `run`, `statistical`, or null). `titles_left`: the records without an abstract
    nobody decided, which the queue lists apart (`to_screen=true&no_abstract=true`)."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL jit = off"))
        return screening_cue(conn, scenario_id)


class ScreeningStopIn(BaseModel):
    #: The number of records left the person confirmed: another one, and nothing is written.
    expected: int


@app.post("/user-scenarios/{scenario_id}/screening-stop")
def stop_screening(scenario_id: str, payload: ScreeningStopIn, request: Request = None,
                   _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Stop here: the records left in the queue are excluded by the learned ranking, as one
    batch that `POST .../bulk-exclusions/{batch_id}/undo` puts back. Refused (409) without a
    cue, with two reviewers, or when the number left is no longer the one confirmed."""
    _get_user_scenario_or_404(scenario_id)
    by = actor_of(request)
    thr = _get_scenario_threshold(scenario_id)
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL jit = off"))
        cue = screening_cue(conn, scenario_id)
        if cue["level"] is None:
            raise HTTPException(status_code=409, detail=coded(
                "stop_not_reached", "Nothing says yet that this screening can stop: nothing was excluded."))
        reason = (f"Not screened: the screening stopped on the learned ranking, after {cue['decided']} decisions "
                  + (f"({RECALL_TARGET:.0%} recall held as reached, {CONFIDENCE:.0%} confidence)"
                     if cue["level"] == "statistical"
                     else f"({cue['since_last_inclusion']} exclusions in a row)"))
        if cue["left"] != int(payload.expected):
            raise HTTPException(status_code=409, detail=coded(
                "bulk_count_changed",
                f"The queue changed meanwhile: {cue['left']} records are left now, not "
                f"{int(payload.expected)}. Nothing was excluded.", n=cue["left"], expected=int(payload.expected)))
        # A record that carries a vote of the double-blind stage keeps it, and stays to screen.
        ids = [int(i) for i in conn.execute(text(f"""
            SELECT ars.document_id FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
              AND {to_screen_sql('d', 'ars', ':thr')} AND NOT {reviewer_decision_sql('ars')}
        """), {"sid": scenario_id, "thr": thr}).scalars().all()]
        batch_id = int(conn.execute(text("""
            INSERT INTO screening_bulk_action (scenario_id, criteria, reason, double_blind, created_by)
            VALUES (:sid, CAST(:c AS jsonb), :reason, FALSE, :by) RETURNING id
        """), {"sid": scenario_id, "reason": reason, "by": by, "c": json.dumps({
            "criteria": [LEARNED_STOP], "level": cue["level"], "decided": cue["decided"],
            "included": cue["included"], "since_last_inclusion": cue["since_last_inclusion"],
            "p_value": cue["p_value"], "expected_left": cue["expected_left"]})}).scalar())
        excluded, was_relevant = exclude_batch(conn, scenario_id, batch_id, ids, reason, by, via="stop")
        conn.execute(text("UPDATE screening_bulk_action SET excluded = :n, was_relevant = :r WHERE id = :id"),
                     {"n": excluded, "r": was_relevant, "id": batch_id})
        mark_corpus_change(conn, scenario_id, corpus_change(was_relevant > 0))
    logger.info(f"screening stopped {scenario_id} #{batch_id}: {excluded} records left out ({cue['level']}), by {by}")
    return {"scenario_id": scenario_id, "batch_id": batch_id, "excluded": excluded, "level": cue["level"]}
