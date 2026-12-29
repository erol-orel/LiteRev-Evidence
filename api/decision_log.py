"""The journal of a review's screening: every decision, vote, move of the threshold and seat of
the double blind, in order, never rewritten (lot 2 of the reviewer audit, 29 December 2026).

A link holds one decision, the last: the screening said who decided last, and nothing of what
was decided before, by whom, nor when the threshold moved. PRISMA asks how the records were
decided, and a review of several months cannot answer from its last state.

The rows are written by triggers (`literev_log_*`), not by the callers: decisions are written
from a dozen places, some of them one statement over thousands of links (a rule, a restriction
of scope), and a journal that one writer forgets is not a journal. What a trigger cannot know,
the caller says in its transaction (`scenario_store.decision_origin`): how the decision came
(`via`), and who asked when the row itself names someone else (an undo puts the former author
back). A change of score, of cluster or of learned score fires nothing: the triggers name the
columns they watch.

The double blind holds in the journal too: a vote is read by the other reviewer only once the
pair is settled, and by the owner without a seat at any time (`_visible`).

`evidence_brief_version` keeps, the same way, each written brief when another replaces it.
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import text

from .core import (MASTER_ACTOR, actor_name_sql, actor_of, app, caller_of, caller_owns, engine, logger, say)
from . import fulltext_stage  # noqa: F401 - its table is made first: a trigger here hangs on it
from .scenario_store import _get_user_scenario_or_404

#: The events one page returns, newest first.
LOG_PAGE = 200
LOG_PAGE_MAX = 1000
#: The stages of an event. A vote's says whose it is.
DECISION, FULL_TEXT, THRESHOLD, THRESHOLD_SCREENING, SEAT = (
    "decision", "full_text", "threshold", "threshold_screening", "seat")
#: A full text supplied for the record (api/fulltext_supply.py): no decision, but it says on what
#: text the record was read.
TEXT_SUPPLIED = "text"
#: The review's eligibility criteria corrected after its creation (api/scenarios.py).
CRITERIA = "criteria"
VOTE_STAGES = {"reviewer_1": 1, "reviewer_2": 2, "full_text_1": 1, "full_text_2": 2}

#: Who asked: what the transaction said, else the author the row names.
_ACTOR = "COALESCE(NULLIF(current_setting('literev.actor', TRUE), ''), {})"
_VIA = "NULLIF(current_setting('literev.via', TRUE), '')"


def _trigger(name: str, table: str, columns: str, when: str) -> str:
    """The creation of a row trigger, once: an existing one is left, so that a restart asks for
    no lock on the largest table of the application. Pure."""
    return f"""
        DO $$
        BEGIN
            IF to_regclass('{table}') IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM pg_trigger t
                               WHERE t.tgname = 'trg_{name}' AND t.tgrelid = to_regclass('{table}')) THEN
                CREATE TRIGGER trg_{name} AFTER UPDATE OF {columns} ON {table}
                    FOR EACH ROW WHEN ({when}) EXECUTE PROCEDURE literev_{name}();
            END IF;
        END
        $$
    """


def _event(stage: str, was: str, now: str, reason: str, notes: str, actor: str, doc: str = "NEW.document_id") -> str:
    return (f"INSERT INTO screening_event (scenario_id, document_id, stage, from_status, to_status,"
            f" reason, notes, actor, via) VALUES (NEW.scenario_id, {doc}, '{stage}', {was}, {now},"
            f" {reason}, {notes}, {_ACTOR.format(actor)}, {_VIA});")


def _function(name: str, body: str) -> str:
    return (f"CREATE OR REPLACE FUNCTION literev_{name}() RETURNS TRIGGER LANGUAGE plpgsql AS $f$\n"
            f"BEGIN\n{body}\nRETURN NULL;\nEND\n$f$")


#: « Never judged » and « pending » read the same: going from one to the other is no decision.
_LINK_DECIDED = ("COALESCE(OLD.screening_status, 'pending') IS DISTINCT FROM COALESCE(NEW.screening_status, 'pending')"
                 " OR (NEW.screening_status IN ('included', 'excluded')"
                 " AND (OLD.screening_reason, OLD.screening_notes, OLD.screened_by)"
                 " IS DISTINCT FROM (NEW.screening_reason, NEW.screening_notes, NEW.screened_by))")


def _voted(k: int) -> str:
    return (f"(OLD.reviewer_{k}_status, OLD.reviewer_{k}_reason) IS DISTINCT FROM"
            f" (NEW.reviewer_{k}_status, NEW.reviewer_{k}_reason)")


def _votes(stage: str) -> str:
    return "\n".join(
        f"IF {_voted(k)} THEN "
        + _event(f"{stage}_{k}", f"OLD.reviewer_{k}_status", f"NEW.reviewer_{k}_status",
                 f"NEW.reviewer_{k}_reason", "NULL", f"NEW.reviewer_{k}_by")
        + " END IF;" for k in (1, 2))


_FT_DECIDED = ("(OLD.final_status, OLD.final_reason, OLD.final_notes) IS DISTINCT FROM"
               " (NEW.final_status, NEW.final_reason, NEW.final_notes)")
_THRESHOLD_MOVED = "OLD.similarity_threshold IS DISTINCT FROM NEW.similarity_threshold"
_DECLARED = "(OLD.screening_by_threshold_at IS NULL) <> (NEW.screening_by_threshold_at IS NULL)"
_VOTE_COLUMNS = "reviewer_1_status, reviewer_1_reason, reviewer_2_status, reviewer_2_reason"

_DDL = (
    """CREATE TABLE IF NOT EXISTS screening_event (
           id          BIGSERIAL PRIMARY KEY,
           scenario_id TEXT        NOT NULL,
           document_id BIGINT,
           at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
           stage       VARCHAR(24) NOT NULL,
           from_status TEXT,
           to_status   TEXT,
           reason      TEXT,
           notes       TEXT,
           actor       VARCHAR(40),
           via         VARCHAR(24)
       )""",
    "CREATE INDEX IF NOT EXISTS ix_screening_event_doc ON screening_event (scenario_id, document_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_screening_event_scenario ON screening_event (scenario_id, id DESC)",
    _function("log_link", f"IF {_LINK_DECIDED} THEN "
              + _event(DECISION, "OLD.screening_status", "NEW.screening_status", "NEW.screening_reason",
                       "NEW.screening_notes", "NEW.screened_by")
              + " END IF;\n" + _votes("reviewer")),
    _trigger("log_link", "article_scenarios",
             f"screening_status, screening_reason, screening_notes, screened_by, {_VOTE_COLUMNS}",
             f"{_LINK_DECIDED} OR {_voted(1)} OR {_voted(2)}"),
    _function("log_fulltext", _votes("full_text") + f"\nIF {_FT_DECIDED} THEN "
              + _event(FULL_TEXT, "OLD.final_status", "NEW.final_status", "NEW.final_reason",
                       "NEW.final_notes", "NEW.final_by")
              + " END IF;"),
    _trigger("log_fulltext", "fulltext_screening", f"final_status, final_reason, final_notes, {_VOTE_COLUMNS}",
             f"{_FT_DECIDED} OR {_voted(1)} OR {_voted(2)}"),
    _function("log_settings", f"IF {_THRESHOLD_MOVED} THEN "
              + _event(THRESHOLD, "OLD.similarity_threshold::text", "NEW.similarity_threshold::text", "NULL", "NULL",
                       "CASE WHEN NEW.similarity_threshold_set_at IS DISTINCT FROM OLD.similarity_threshold_set_at"
                       " THEN NEW.similarity_threshold_set_by END", "NULL")
              + f" END IF;\nIF {_DECLARED} THEN "
              + _event(THRESHOLD_SCREENING, "CASE WHEN OLD.screening_by_threshold_at IS NULL THEN 'off' ELSE 'on' END",
                       "CASE WHEN NEW.screening_by_threshold_at IS NULL THEN 'off' ELSE 'on' END", "NULL", "NULL",
                       "NEW.screening_by_threshold_by", "NULL")
              + " END IF;"),
    _trigger("log_settings", "scenario_settings", "similarity_threshold, screening_by_threshold_at",
             f"{_THRESHOLD_MOVED} OR {_DECLARED}"),
    """CREATE TABLE IF NOT EXISTS evidence_brief_version (
           id          BIGSERIAL PRIMARY KEY,
           scenario_id TEXT        NOT NULL,
           written_at  TIMESTAMP,
           replaced_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
           brief       JSONB       NOT NULL
       )""",
    "CREATE INDEX IF NOT EXISTS ix_evidence_brief_version ON evidence_brief_version (scenario_id, id DESC)",
    _function("keep_brief", "INSERT INTO evidence_brief_version (scenario_id, written_at, brief) "
                            "VALUES (OLD.scenario_id, OLD.brief_generated_at, OLD.evidence_brief_llm_json);"),
    # Another brief written over it, or the brief erased; a mark set on the same brief (its
    # analysis moved) keeps its date and is no version.
    _trigger("keep_brief", "scenario_settings", "evidence_brief_llm_json",
             "jsonb_typeof(OLD.evidence_brief_llm_json) = 'object' AND (NEW.evidence_brief_llm_json IS NULL"
             " OR OLD.brief_generated_at IS DISTINCT FROM NEW.brief_generated_at)"),
)


def _ensure_decision_log() -> None:
    """The journal's table, its functions and its triggers. The functions are replaced at each
    start; a trigger is created once."""
    from .schema_boot import _exec_ddl_isolated
    _exec_ddl_isolated(list(_DDL), "_ensure_decision_log")


try:
    _ensure_decision_log()
except Exception as _e:  # pragma: no cover - a database without the base tables
    logger.warning(f"_ensure_decision_log: {_e}")


def log_seat(conn, scenario_id: str, index: int, was: str | None, now: str | None, by: str | None) -> None:
    """A seat of the double blind taken or released, written by the code that does it: the code
    of the seat is not a secret of the journal's readers, the owner alone reads it (`_visible`)."""
    conn.execute(text("INSERT INTO screening_event (scenario_id, stage, from_status, to_status, reason, actor, via) "
                      "VALUES (:sid, :stage, :was, :now, :n, :by, 'seat')"),
                 {"sid": scenario_id, "stage": SEAT, "was": was, "now": now, "n": str(index), "by": by})


def log_criteria(conn, scenario_id: str, was: str | None, now: str | None, by: str | None) -> None:
    """The eligibility criteria of the review corrected, as text, before and after."""
    conn.execute(text("INSERT INTO screening_event (scenario_id, stage, from_status, to_status, actor, via) "
                      "VALUES (:sid, :stage, :was, :now, :by, NULL)"),
                 {"sid": scenario_id, "stage": CRITERIA, "was": was, "now": now, "by": by})


def held_seat(conn, scenario_id: str, actor: str) -> int | None:
    """The seat of the double blind this key holds, if any (the master key holds none)."""
    if actor == MASTER_ACTOR:
        return None
    n = conn.execute(text("SELECT reviewer_index FROM scenario_reviewer "
                          "WHERE scenario_id = :sid AND registered_by = :by"), {"sid": scenario_id, "by": actor}).scalar()
    return int(n) if n is not None else None


def _visible(owner: bool, seat: int | None) -> str:
    """Which events this caller reads, over the event `e`, its link `ars` and its full-text row
    `ft`. The other reviewer's vote, and the disagreement it opened, stay hidden until the pair
    is settled (for the owner who holds a seat, until both have voted); a seat's code is the
    owner's. The owner without a seat, who arbitrates, reads everything. Pure."""
    if owner and seat is None:
        return "TRUE"
    settled = ("CASE WHEN e.stage LIKE 'full_text%' THEN ft.final_status IS NOT NULL"
               " ELSE ars.kappa_final_status IN ('included', 'excluded') END")
    if owner:
        settled = ("CASE WHEN e.stage LIKE 'full_text%'"
                   " THEN ft.reviewer_1_status IS NOT NULL AND ft.reviewer_2_status IS NOT NULL"
                   " ELSE ars.reviewer_1_status IS NOT NULL AND ars.reviewer_2_status IS NOT NULL END")
    others = [s for s, k in VOTE_STAGES.items() if k != seat]
    seats = "TRUE" if owner else f"e.stage <> '{SEAT}'"
    return (f"({seats} AND ((e.stage <> ALL (ARRAY[{', '.join(repr(s) for s in others)}])"
            f" AND e.via IS DISTINCT FROM 'conflict') OR COALESCE({settled}, FALSE)))")


def collapse(events: list[dict]) -> list[dict]:
    """The events of one transaction on one record and stage, as one: a full-text correction
    withdraws the decision and writes the next, and the reader sees the change, not its two
    halves. `events` are in the order they were written. Pure."""
    out: list[dict] = []
    last: dict[tuple, int] = {}
    for e in events:
        key = (e["document_id"], e["stage"], e["at"])
        if e["document_id"] is not None and key in last:
            out[last[key]] = {**e, "from_status": out[last[key]]["from_status"]}
            continue
        last[key] = len(out)
        out.append(dict(e))
    return [e for e in out if e["from_status"] != e["to_status"] or e["to_status"] is not None]


def events_sql(where: str, tail: str) -> str:
    """The events with the name of who acted. Pure."""
    return f"""
        SELECT e.id, e.document_id, e.at, e.stage, e.from_status, e.to_status, e.reason, e.notes, e.via,
               e.actor, {actor_name_sql('e.actor')} AS by_name
        FROM screening_event e
        LEFT JOIN article_scenarios ars ON ars.scenario_id = e.scenario_id AND ars.document_id = e.document_id
        LEFT JOIN fulltext_screening ft ON ft.scenario_id = e.scenario_id AND ft.document_id = e.document_id
        WHERE e.scenario_id = :sid AND {where} {tail}
    """


@app.get("/user-scenarios/{scenario_id}/decision-log")
def get_decision_log(scenario_id: str, article_id: int | None = None, limit: int = LOG_PAGE,
                     before: int | None = None, request: Request = None) -> dict[str, Any]:
    """The journal of the review's screening, newest first: each decision, vote, move of the
    threshold and seat, with what it replaced, who, when and how. `article_id`: one record's
    history. `before`: the events older than this id (`next_before` of the page before). A vote
    of the other reviewer is not shown while the pair is open."""
    _get_user_scenario_or_404(scenario_id)
    caller, actor = caller_of(request), actor_of(request)
    n = max(1, min(int(limit), LOG_PAGE_MAX))
    params: dict[str, Any] = {"sid": scenario_id, "lim": n + 1}
    where = []
    if article_id is not None:
        where.append("e.document_id = :doc")
        params["doc"] = int(article_id)
    if before is not None:
        where.append("e.id < :before")
        params["before"] = int(before)
    with engine.connect() as conn:
        where.append(_visible(caller_owns(caller, scenario_id), held_seat(conn, scenario_id, actor)))
        rows = [dict(r) for r in conn.execute(text(events_sql(" AND ".join(where), "ORDER BY e.id DESC LIMIT :lim")),
                                              params).mappings()]
    more = len(rows) > n
    rows = rows[:n]
    events = collapse(rows[::-1])[::-1]
    return {"scenario_id": scenario_id, "article_id": article_id,
            "events": [{k: v for k, v in e.items() if k != "actor"} for e in events],
            "next_before": rows[-1]["id"] if more else None}


@app.get("/user-scenarios/{scenario_id}/evidence-brief/versions")
def list_brief_versions(scenario_id: str) -> dict[str, Any]:
    """The briefs written for this review and replaced since, newest first, without their text."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT id, written_at, replaced_at, brief -> '_corpus_n' AS corpus_n, brief -> '_threshold' AS threshold,
                   brief #>> '{_meta,lang}' AS lang, brief #>> '{_meta,model}' AS model
            FROM evidence_brief_version WHERE scenario_id = :sid ORDER BY id DESC LIMIT :lim
        """), {"sid": scenario_id, "lim": LOG_PAGE}).mappings().all()
    return {"scenario_id": scenario_id, "versions": [dict(r) for r in rows]}


@app.get("/user-scenarios/{scenario_id}/evidence-brief/versions/{version_id}")
def get_brief_version(scenario_id: str, version_id: int) -> dict[str, Any]:
    """One replaced brief, as it was written, its citations resolved as the current one's are."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        row = conn.execute(text("SELECT id, written_at, replaced_at, brief FROM evidence_brief_version "
                                "WHERE scenario_id = :sid AND id = :id"),
                           {"sid": scenario_id, "id": version_id}).mappings().first()
        if row is None:
            raise HTTPException(status_code=404, detail=say("No such version of the brief in this review",
                                                            "Pas de telle version de la note dans cette revue"))
        from .evidence import with_resolved_references          # lazy: loaded with their neighbours
        from .report import cited_ids
        # The papers it cited, those excluded since included: they are what it was written on.
        cited = [dict(r) for r in conn.execute(text("""
            SELECT d.id, d.title, d.authors, d.year, d.journal, d.doi, d.url, d.pmid
            FROM literature_document d WHERE d.id = ANY(CAST(:ids AS bigint[]))
              AND EXISTS (SELECT 1 FROM article_scenarios a WHERE a.scenario_id = :sid AND a.document_id = d.id)
        """), {"sid": scenario_id, "ids": [int(i) for i in cited_ids(row["brief"])]}).mappings()]
    return {**row, "brief": with_resolved_references(row["brief"], scenario_id, relevant=cited)}
