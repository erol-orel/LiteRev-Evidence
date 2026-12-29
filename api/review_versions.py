"""The frozen versions of a living review.

A living review is updated every night (living_review_scheduler.py) and its brief is
regenerated over time: the app held one current state, and nothing of the state it was in
when a version was published. A PRISMA 2020 flow for an updated review asks for "studies
included in the previous version" and "new studies identified", and a reviewer could not
answer either (audit reporting_living-6).

Freezing a version stores, once and never rewritten, what the review was at that moment:
the date and who froze it, the PRISMA answer exactly as the PRISMA card serves it
(`get_user_scenario_prisma`, read, not reimplemented), the ids of the papers a reviewer
included in this review and of the relevant subset (above the threshold or included by
hand, never the excluded: the relevance gate), the written brief as it stood, and the
threshold. Freezing is the owner's (the access gate: every write of a review that is not a
reviewer's is the owner's); reading is any member's.

The PRISMA diagram of an update (api/prisma_update.py) compares the review with one of these
versions: it reads the ids of every record the version held and of its studies.
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from .core import actor_name_sql, actor_of, app, engine, logger, require_api_key, say
from .scenario_store import _get_scenario_threshold, _get_user_scenario_or_404, relevant_gate_sql

#: The versions a list returns, newest first.
LIST_LIMIT = 100


def _ensure_review_versions_table() -> None:
    """One row per frozen version, written once."""
    from .schema_boot import _exec_ddl_isolated
    _exec_ddl_isolated([
        """CREATE TABLE IF NOT EXISTS review_version (
               id           BIGSERIAL PRIMARY KEY,
               scenario_id  TEXT NOT NULL,
               created_at   TIMESTAMP NOT NULL DEFAULT NOW(),
               created_by   VARCHAR(40),
               label        TEXT,
               threshold    DOUBLE PRECISION,
               prisma       JSONB,
               included_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
               relevant_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
               brief        JSONB
           )""",
        # Lot 8c: every record the version held, and the studies its PRISMA answer counts as
        # included, which the diagram of an update compares (api/prisma_update.py). NULL for a
        # version frozen before.
        "ALTER TABLE review_version ADD COLUMN IF NOT EXISTS corpus_ids JSONB",
        "ALTER TABLE review_version ADD COLUMN IF NOT EXISTS study_ids JSONB",
        "CREATE INDEX IF NOT EXISTS ix_review_version_scenario ON review_version (scenario_id, id DESC)",
    ], "_ensure_review_versions_table")


try:
    _ensure_review_versions_table()
except Exception as _e:  # pragma: no cover - a database without the base tables
    logger.warning(f"_ensure_review_versions_table: {_e}")


class FreezeIn(BaseModel):
    label: str | None = Field(None, max_length=200)


def _ids(conn, sql: str, params: dict) -> list[int]:
    return [int(r[0]) for r in conn.execute(text(sql), params).all()]


def review_snapshot(scenario_id: str) -> dict[str, Any]:
    """What a frozen version holds, read now: the threshold in force, the PRISMA answer of
    the card at that threshold, the included and the relevant ids, the written brief."""
    from .evidence import stored_llm_brief          # lazy: evidence loads after this module
    from .prisma_update import corpus_and_studies    # lazy: loads after this module
    from .review import get_user_scenario_prisma
    thr = float(_get_scenario_threshold(scenario_id))
    # The route's own function, its threshold given: called as Python, a Query() default would
    # be passed as the threshold itself.
    prisma = get_user_scenario_prisma(scenario_id, threshold=None)
    with engine.connect() as conn:
        included = _ids(conn, """
            SELECT ars.document_id FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
              AND ars.screening_status = 'included'
            ORDER BY ars.document_id""", {"sid": scenario_id})
        relevant = _ids(conn, f"""
            SELECT ars.document_id FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
            ORDER BY ars.document_id""", {"sid": scenario_id, "thr": thr})
        corpus, studies = corpus_and_studies(conn, scenario_id, thr, prisma)
    return {"corpus_ids": corpus, "study_ids": studies, "threshold": thr, "prisma": prisma, "included_ids": included,
            "relevant_ids": relevant, "brief": stored_llm_brief(scenario_id)}


def _view(row: Any, full: bool = False) -> dict[str, Any]:
    out = {
        "id": int(row["id"]),
        "scenario_id": row["scenario_id"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "created_by": row["created_by"],
        "created_by_name": row["created_by_name"],
        "label": row["label"],
        "threshold": row["threshold"],
        "n_included": int(row["n_included"] or 0),
        "n_relevant": int(row["n_relevant"] or 0),
        "has_brief": bool(row["has_brief"]),
    }
    if full:
        out.update(prisma=row["prisma"], included_ids=row["included_ids"] or [],
                   relevant_ids=row["relevant_ids"] or [], brief=row["brief"])
    return out


_SELECT = f"""
    SELECT id, scenario_id, created_at, created_by, {actor_name_sql('created_by')} AS created_by_name,
           label, threshold, jsonb_array_length(included_ids) AS n_included,
           jsonb_array_length(relevant_ids) AS n_relevant, brief IS NOT NULL AS has_brief
"""


@app.post("/user-scenarios/{scenario_id}/versions")
def freeze_review_version(scenario_id: str, payload: FreezeIn | None = None, request: Request = None,
                          _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Freeze the review as it is now: a row of `review_version`, never rewritten."""
    _get_user_scenario_or_404(scenario_id)
    label = ((payload.label if payload else None) or "").strip() or None
    try:
        snap = review_snapshot(scenario_id)
    except HTTPException:
        raise
    except Exception as e:                                   # noqa: BLE001 - said, nothing written
        logger.warning(f"freeze_review_version {scenario_id}: {e}")
        raise HTTPException(status_code=503, detail=say(
            "The review could not be read to freeze a version: nothing was stored.",
            "La revue n'a pas pu être lue pour figer une version : rien n'a été enregistré.")) from e
    with engine.begin() as conn:
        vid = conn.execute(text("""
            INSERT INTO review_version (scenario_id, created_by, label, threshold, prisma,
                                        included_ids, relevant_ids, corpus_ids, study_ids, brief)
            VALUES (:sid, :by, :label, :thr, CAST(:prisma AS jsonb), CAST(:inc AS jsonb),
                    CAST(:rel AS jsonb), CAST(:corpus AS jsonb), CAST(:studies AS jsonb), CAST(:brief AS jsonb))
            RETURNING id
        """), {"sid": scenario_id, "by": actor_of(request), "label": label, "thr": snap["threshold"],
               "prisma": json.dumps(snap["prisma"], default=str),
               "inc": json.dumps(snap["included_ids"]), "rel": json.dumps(snap["relevant_ids"]),
               "corpus": json.dumps(snap["corpus_ids"]), "studies": json.dumps(snap["study_ids"]),
               "brief": json.dumps(snap["brief"], default=str) if snap["brief"] else None}).scalar()
        row = conn.execute(text(_SELECT + ", prisma, included_ids, relevant_ids, brief "
                                "FROM review_version WHERE id = :id"), {"id": vid}).mappings().first()
    return _view(row)


@app.get("/user-scenarios/{scenario_id}/versions")
def list_review_versions(scenario_id: str, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """The frozen versions of a review, newest first, without their content."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        rows = conn.execute(text(_SELECT + " FROM review_version WHERE scenario_id = :sid "
                                 "ORDER BY id DESC LIMIT :lim"),
                            {"sid": scenario_id, "lim": LIST_LIMIT}).mappings().all()
    return {"scenario_id": scenario_id, "versions": [_view(r) for r in rows]}


@app.get("/user-scenarios/{scenario_id}/versions/{version_id}")
def read_review_version(scenario_id: str, version_id: int,
                        _: None = Depends(require_api_key)) -> dict[str, Any]:
    """One frozen version, whole: its PRISMA answer, its ids and its brief."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        row = conn.execute(text(_SELECT + ", prisma, included_ids, relevant_ids, brief "
                                "FROM review_version WHERE scenario_id = :sid AND id = :id"),
                           {"sid": scenario_id, "id": int(version_id)}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail=say("Version not found", "Version introuvable"))
    return _view(row, full=True)
