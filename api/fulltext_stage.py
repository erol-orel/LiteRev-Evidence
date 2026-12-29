"""The full-text stage of the double-blind screening: votes, conflicts, kappa, PRISMA figures.

LiteRev had one human stage, the double-blind votes on titles and abstracts
(api/double_blind.py), and the PRISMA payload wrote `eligibility.fulltext_excluded: 0`: an
exclusion on reading the full text could be neither recorded nor reported. This module adds
the second stage, and a scenario that never starts it behaves exactly as before.

- Who enters: every record retained at title and abstract, whatever retained it (the two
  reviewers' agreement, an arbitration, an inclusion by hand): its review decision is
  `included`, and it is not a duplicate. Read at each request, never copied: a record
  included later enters at once, and one whose inclusion is withdrawn before any full-text
  vote leaves. A record voted on at full text stays in the stage whatever happens to it.
- The votes: the same two reviewers, by their codes (`scenario_reviewer`, the role 1 or 2 of
  the first stage), vote independently included or excluded; an exclusion names its reason
  from `FULLTEXT_REASONS`. They sit in `fulltext_screening`, one row per (scenario, record),
  with the column names of the first stage's votes on `article_scenarios` (status, reason,
  decided_at, by), so that `_kappa_stats` reads them as they are. A row exists only once a
  record has a full-text vote: a scenario without one has no row.
- The decision: two votes that agree decide; two that differ are a conflict, settled by an
  arbitration. An exclusion becomes the review's decision (`_write_ars_screening`, with the
  reason prefixed `full text:`), so the record leaves the relevant subset, the analyses and
  the exports' included set; what the title-and-abstract decision said (reason, notes, date,
  author) is kept on the row (`ta_*`), and the notes stay on the link. An inclusion changes
  nothing on the link, which already says `included`.
- One reviewer: while the review has fewer than two registered seats, the person who reads
  decides alone, with no code to enter: the vote IS the decision (reason and note), it can be
  corrected or withdrawn (`undecided`, which puts the title-and-abstract decision back on the
  link), and every change is kept on the row (`history`). It waited for a second vote that
  could never come, and the review's included studies read as none. The double vote applies as
  soon as a second seat is registered: a decision taken alone stands, enters the second
  reviewer's queue, and their vote confirms it or makes it a conflict.
- PRISMA (`fulltext_prisma`): once the stage has a vote, the records assessed, those
  excluded with their reasons, and those included.
"""
from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from .core import MASTER_ACTOR, actor_name_sql, actor_of, app, engine, logger, require_api_key, say
from .double_blind import (_kappa_stats, _learning, _normalise_reviewer_code, _owner_reads_conflicts,
                           _reviewer_index_for_code, _reviewer_index_lookup, _write_ars_screening,
                           visible_reviewer_codes)
from .notices import with_notices
from .scenario_store import (_get_user_scenario_or_404, decision_origin, has_abstract_sql, has_fulltext_chunk_sql,
                             relevance_order_sql)

#: The two stages, as the exports and the interface name them.
STAGE_TITLE_ABSTRACT = "title_abstract"
STAGE_FULL_TEXT = "full_text"

#: The reasons a full-text exclusion may give, in the order of the usual hierarchy: when the
#: two reviewers exclude for different reasons, the decision keeps the first of the two here.
#: `other` carries a free text (`other: <text>`).
FULLTEXT_REASONS = ("wrong_population", "wrong_exposure", "wrong_outcome", "wrong_design",
                    "no_full_text", "retracted", "duplicate", "other")
#: The prefix of the review decision's reason when the full text excluded the record.
FULLTEXT_REASON_PREFIX = "full text:"
_OTHER_MAX_CHARS = 500
_NOTES_MAX_CHARS = 2000


def _ensure_fulltext_table() -> None:
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS fulltext_screening (
                scenario_id           TEXT      NOT NULL,
                document_id           BIGINT    NOT NULL,
                reviewer_1_status     VARCHAR(20),
                reviewer_1_reason     TEXT,
                reviewer_1_decided_at TIMESTAMP,
                reviewer_1_by         VARCHAR(40),
                reviewer_2_status     VARCHAR(20),
                reviewer_2_reason     TEXT,
                reviewer_2_decided_at TIMESTAMP,
                reviewer_2_by         VARCHAR(40),
                final_status          VARCHAR(20),
                final_reason          TEXT,
                final_notes           TEXT,
                final_at              TIMESTAMP,
                final_by              VARCHAR(40),
                resolved              BOOLEAN   NOT NULL DEFAULT FALSE,
                ta_reason             TEXT,
                ta_at                 TIMESTAMP,
                ta_by                 VARCHAR(40),
                PRIMARY KEY (scenario_id, document_id)
            )
        """))
        # What a lone reviewer decided, corrected or withdrew, in order:
        # [{status, reason, notes, at, by}].
        conn.execute(text("ALTER TABLE fulltext_screening ADD COLUMN IF NOT EXISTS history JSONB"))


try:
    _ensure_fulltext_table()
except Exception as _e:                                   # noqa: BLE001 - jamais bloquant
    logger.warning(f"_ensure_fulltext_table: {_e}")


# ── The seats ────────────────────────────────────────────────────────────────

def one_reviewer(conn, scenario_id: str) -> bool:
    """The review has no second seat registered: who reads the full text decides alone."""
    return int(conn.execute(text("SELECT COUNT(*) FROM scenario_reviewer WHERE scenario_id = :sid"),
                            {"sid": scenario_id}).scalar() or 0) < 2


def _lone_seat(conn, scenario_id: str, by: str) -> int:
    """The slot a lone reviewer's decision is written in, without a code: the registered
    seat's, or the first. Refused when that seat is another user key's: a second person makes
    it a double reading, and registers."""
    seat = conn.execute(text("SELECT reviewer_index, registered_by FROM scenario_reviewer "
                             "WHERE scenario_id = :sid ORDER BY reviewer_index LIMIT 1"),
                        {"sid": scenario_id}).first()
    if seat is None:
        return 1
    if seat[1] is not None and by not in (seat[1], MASTER_ACTOR):
        raise HTTPException(status_code=409, detail=say(
            "Another reviewer screens this review alone. To read it too, register your own reviewer "
            "code in Double-blind screening: each record then takes two votes.",
            "Un autre relecteur trie seul cette revue. Pour la lire aussi, enregistrez votre propre "
            "code relecteur dans le screening double-aveugle : chaque article prend alors deux votes."))
    return int(seat[0])


# ── Who is in the stage ──────────────────────────────────────────────────────

def fulltext_join_sql(link: str = "ars", ft: str = "ft") -> str:
    """The LEFT JOIN of a link `link` (article_scenarios) to its full-text row `ft`."""
    return (f"LEFT JOIN fulltext_screening {ft} ON {ft}.scenario_id = {link}.scenario_id"
            f" AND {ft}.document_id = {link}.document_id")


def fulltext_population_sql(link: str = "ars", ft: str = "ft", doc: str = "d") -> str:
    """The record is in the full-text stage: retained at title and abstract (its review
    decision is `included`), or already voted on or decided at full text; never a duplicate.
    Reads `link`, its joined row `ft` (`fulltext_join_sql`) and its document `doc`. Pure."""
    return (f"({doc}.is_duplicate IS NOT TRUE AND ({link}.screening_status = 'included'"
            f" OR {ft}.reviewer_1_status IS NOT NULL OR {ft}.reviewer_2_status IS NOT NULL"
            f" OR {ft}.final_status IS NOT NULL))")


def has_fulltext_votes(conn, scenario_id: str, document_id: int) -> bool:
    """The record has a full-text vote in this scenario."""
    return conn.execute(text(
        "SELECT 1 FROM fulltext_screening WHERE scenario_id = :sid AND document_id = :doc"
        " AND (reviewer_1_status IS NOT NULL OR reviewer_2_status IS NOT NULL)"),
        {"sid": scenario_id, "doc": document_id}).first() is not None


def fulltext_started(conn, scenario_id: str) -> bool:
    """The scenario's full-text stage has at least one vote."""
    return bool(conn.execute(text(
        "SELECT EXISTS (SELECT 1 FROM fulltext_screening WHERE scenario_id = :sid"
        " AND (reviewer_1_status IS NOT NULL OR reviewer_2_status IS NOT NULL))"),
        {"sid": scenario_id}).scalar())


# ── Reasons ──────────────────────────────────────────────────────────────────

def fulltext_reason(code: str | None, other: str | None = None) -> str:
    """The reason an exclusion stores: its code, or `other: <text>`; 422 for anything else.
    PURE but for the refusal."""
    code = (code or "").strip().lower()
    if code not in FULLTEXT_REASONS:
        raise HTTPException(status_code=422, detail=say(
            "A full-text exclusion names its reason, one of " + ", ".join(FULLTEXT_REASONS),
            "Une exclusion en texte intégral nomme sa raison, parmi " + ", ".join(FULLTEXT_REASONS)))
    if code != "other":
        return code
    note = " ".join((other or "").split())[:_OTHER_MAX_CHARS]
    if not note:
        raise HTTPException(status_code=422, detail=say("The reason 'other' needs its text (reason_text).",
                                                        "La raison « other » demande son texte (reason_text)."))
    return f"other: {note}"


def reason_code(reason: str | None) -> str | None:
    """The code of a stored reason (`other: text` is `other`). PURE."""
    return reason.split(":", 1)[0].strip() if reason else None


def first_reason(*reasons: str | None) -> str | None:
    """Of the reasons two reviewers gave, the first in the hierarchy (`FULLTEXT_REASONS`). PURE."""
    given = [r for r in reasons if r]
    order = {code: i for i, code in enumerate(FULLTEXT_REASONS)}
    return min(given, key=lambda r: (order.get(reason_code(r), len(order)), r)) if given else None


# ── The decision ─────────────────────────────────────────────────────────────

def _decide(conn, scenario_id: str, document_id: int, status: str, reason: str | None,
            notes: str | None, by: str, *, resolved: bool) -> None:
    """The full-text decision of a record, written on its row; an exclusion becomes the
    review's decision, the title-and-abstract one kept on the row first."""
    conn.execute(text("""
        UPDATE fulltext_screening ft
        SET final_status = :status, final_reason = :reason, final_notes = :notes,
            final_at = NOW(), final_by = :by, resolved = :resolved,
            ta_reason = CASE WHEN ars.screening_status = 'included' THEN ars.screening_reason ELSE ft.ta_reason END,
            ta_at     = CASE WHEN ars.screening_status = 'included' THEN ars.screened_at ELSE ft.ta_at END,
            ta_by     = CASE WHEN ars.screening_status = 'included' THEN ars.screened_by ELSE ft.ta_by END
        FROM article_scenarios ars
        WHERE ft.scenario_id = :sid AND ft.document_id = :doc
          AND ars.scenario_id = ft.scenario_id AND ars.document_id = ft.document_id
    """), {"status": status, "reason": reason, "notes": notes, "by": by, "resolved": resolved,
           "sid": scenario_id, "doc": document_id})
    if status == "excluded":
        # The link's notes stay (an arbitration's at the first stage): only the decision,
        # its reason, its date and its author change.
        kept_notes = conn.execute(text(
            "SELECT screening_notes FROM article_scenarios WHERE scenario_id = :sid AND document_id = :doc"),
            {"sid": scenario_id, "doc": document_id}).scalar()
        _write_ars_screening(conn, scenario_id, document_id, "excluded",
                             f"{FULLTEXT_REASON_PREFIX} {reason or ''}".strip(), kept_notes, by=by)


def _restore_title_abstract(conn, scenario_id: str, document_id: int) -> bool:
    """Put back on the link the title-and-abstract inclusion a full-text exclusion replaced
    (reason, date, author kept in `ta_*`; the notes never left the link). True when the link
    was changed; a link whose decision was changed by other means since is left alone."""
    row = conn.execute(text("""
        SELECT ft.ta_reason, ft.ta_at, ft.ta_by, ars.screening_notes
        FROM fulltext_screening ft
        JOIN article_scenarios ars ON ars.scenario_id = ft.scenario_id AND ars.document_id = ft.document_id
        WHERE ft.scenario_id = :sid AND ft.document_id = :doc AND ft.final_status = 'excluded'
          AND ars.screening_status = 'excluded' AND ars.screening_reason LIKE :prefix
    """), {"sid": scenario_id, "doc": document_id, "prefix": f"{FULLTEXT_REASON_PREFIX}%"}).first()
    if row is None:
        return False
    _write_ars_screening(conn, scenario_id, document_id, "included", row[0], row[3],
                         screened_at=row[1], by=row[2])
    return True


def _clear_final(conn, scenario_id: str, document_id: int) -> bool:
    """Withdraw a full-text decision: the link gets its title-and-abstract one back. True when
    an exclusion was lifted."""
    lifted = _restore_title_abstract(conn, scenario_id, document_id)
    conn.execute(text("""
        UPDATE fulltext_screening
        SET final_status = NULL, final_reason = NULL, final_notes = NULL, final_at = NULL,
            final_by = NULL, resolved = FALSE
        WHERE scenario_id = :sid AND document_id = :doc
    """), {"sid": scenario_id, "doc": document_id})
    return lifted


def _decide_alone(conn, scenario_id: str, document_id: int, seat: int, status: str,
                  reason: str | None, notes: str | None, by: str) -> bool:
    """A lone reviewer's decision, first or corrected, or its withdrawal (`undecided`), and its
    line in `history`. True when the review's decision on the link may have changed side."""
    col, other = f"reviewer_{seat}", f"reviewer_{3 - seat}"
    params = {"sid": scenario_id, "doc": document_id}
    before = conn.execute(text(f"SELECT final_status, {other}_status FROM fulltext_screening "
                               "WHERE scenario_id = :sid AND document_id = :doc FOR UPDATE"), params).first()
    if before[1] is not None:
        raise HTTPException(status_code=409, detail=say(
            "This record has two reviewers' votes: a disagreement is settled by the arbitration.",
            "Cet article porte les votes de deux relecteurs : un désaccord se tranche par l'arbitrage."))
    undone = status == "undecided"
    conn.execute(text(f"""
        UPDATE fulltext_screening
        SET {col}_status = :status, {col}_reason = :reason, {col}_decided_at = :at_sql_null, {col}_by = :by,
            history = COALESCE(history, '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
                'status', CAST(:said AS text), 'reason', CAST(:reason AS text),
                'notes', CAST(:notes AS text), 'at', NOW(), 'by', CAST(:actor AS text)))
        WHERE scenario_id = :sid AND document_id = :doc
    """.replace(":at_sql_null", "NULL" if undone else "NOW()")),
        {**params, "status": None if undone else status, "said": status, "reason": reason,
         "notes": notes, "by": None if undone else by, "actor": by})
    # An exclusion corrected into another keeps its side: only its reason changes on the link.
    lifted = _clear_final(conn, scenario_id, document_id) if status != "excluded" else False
    if not undone:
        _decide(conn, scenario_id, document_id, status, reason, notes, by, resolved=False)
    return lifted or (status == "excluded" and before[0] != "excluded")


def settle_lone_votes() -> int:
    """The votes a lone reviewer gave while the stage waited for a second one: each becomes the
    decision it was meant to be. Run at startup; nothing is left for the next one."""
    with engine.begin() as conn:
        rows = conn.execute(text("""
            SELECT ft.scenario_id, ft.document_id, ft.reviewer_1_status, ft.reviewer_1_reason, ft.reviewer_1_by,
                   ft.reviewer_2_status, ft.reviewer_2_reason, ft.reviewer_2_by
            FROM fulltext_screening ft
            JOIN article_scenarios ars ON ars.scenario_id = ft.scenario_id AND ars.document_id = ft.document_id
            WHERE ft.final_status IS NULL AND ars.screening_status = 'included'
              AND (ft.reviewer_1_status IS NULL) <> (ft.reviewer_2_status IS NULL)
              AND (SELECT COUNT(*) FROM scenario_reviewer r WHERE r.scenario_id = ft.scenario_id) < 2
            FOR UPDATE OF ft SKIP LOCKED
        """)).mappings().all()
        for r in rows:
            k = 1 if r["reviewer_1_status"] else 2
            _decide(conn, r["scenario_id"], r["document_id"], r[f"reviewer_{k}_status"],
                    r[f"reviewer_{k}_reason"], None, r[f"reviewer_{k}_by"], resolved=False)
    if rows:
        logger.info(f"full text: {len(rows)} lone votes became decisions (no second seat)")
    return len(rows)


try:
    settle_lone_votes()
except Exception as _e:                                   # noqa: BLE001 - a new database has no link yet
    logger.warning(f"settle_lone_votes: {_e}")


class FullTextVoteIn(BaseModel):
    article_id: int
    status: str                       # 'included' | 'excluded', or 'undecided' (one reviewer)
    reason: str | None = None         # one of FULLTEXT_REASONS, for an exclusion
    reason_text: str | None = None    # the text of 'other'
    notes: str | None = None          # a lone reviewer's note, kept with the decision
    reviewer_code: str | None = None  # not needed while one reviewer screens the review


@app.post("/user-scenarios/{scenario_id}/double-blind/fulltext/decision")
def submit_fulltext_vote(
    scenario_id: str,
    payload: FullTextVoteIn,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """A full-text decision; an exclusion names its reason.

    With two seats: a reviewer's vote, once (a vote is not rewritten, a disagreement is
    arbitrated), its role read from the reviewer's code; two votes that agree decide. While the
    review has no second seat: the decision itself, with its note, no code needed; sent again
    it corrects the first one, and `undecided` withdraws it. With two seats, what the pair
    decided is corrected by the owner (`.../fulltext/resolve`), the votes untouched."""
    _get_user_scenario_or_404(scenario_id)
    if payload.status not in ("included", "excluded", "undecided"):
        raise HTTPException(status_code=422, detail=say("status must be included or excluded",
                                                        "status doit être included ou excluded"))
    reason = fulltext_reason(payload.reason, payload.reason_text) if payload.status == "excluded" else None
    given = (payload.reviewer_code or "").strip()
    code = _normalise_reviewer_code(given) if given else None
    notes = (payload.notes or "").strip()[:_NOTES_MAX_CHARS] or None
    by = actor_of(request)
    params = {"sid": scenario_id, "doc": payload.article_id}
    with engine.begin() as conn:
        inside = conn.execute(text(f"""
            SELECT 1 FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            {fulltext_join_sql()}
            WHERE ars.scenario_id = :sid AND ars.document_id = :doc AND {fulltext_population_sql()}
        """), params).first()
        if not inside:
            raise HTTPException(status_code=409, detail=say(
                "This record is not in the full-text stage: only a record retained at title "
                "and abstract (its decision is included) is read in full.",
                "Cet article n'est pas à l'étape du texte intégral : seul un article retenu sur "
                "titre et résumé (sa décision est included) se lit en entier."))
        # The registry's lock: a second seat registered meanwhile waits for this decision.
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('scenario_reviewer:' || :sid))"),
                     {"sid": scenario_id})
        reviewer = _reviewer_index_for_code(conn, scenario_id, code, by) if code else None   # la place de cette clé
        alone = one_reviewer(conn, scenario_id)
        if not alone and code is None:
            _normalise_reviewer_code(None)              # two seats: the code says which, 422 without one
        if not alone and payload.status == "undecided":
            raise HTTPException(status_code=409, detail=say(
                "With two reviewers a full-text vote is not withdrawn: a disagreement is settled by "
                "the arbitration.",
                "Avec deux relecteurs, un vote en texte intégral ne se retire pas : un désaccord se "
                "tranche par l'arbitrage."))
        if reviewer is None:
            reviewer = _lone_seat(conn, scenario_id, by)
        conn.execute(text("INSERT INTO fulltext_screening (scenario_id, document_id) VALUES (:sid, :doc)"
                          " ON CONFLICT DO NOTHING"), params)
        decision_origin(conn, "full_text")
        if alone:
            retrain = _decide_alone(conn, scenario_id, payload.article_id, reviewer, payload.status,
                                    reason, notes, by)
            agreement, final = None, (None if payload.status == "undecided" else payload.status)
        else:
            agreement, final, retrain = _vote(conn, scenario_id, payload.article_id, reviewer, code,
                                              payload.status, reason, by)
    if retrain:
        _learning().schedule_retrain(scenario_id)
    return {"id": payload.article_id, "stage": STAGE_FULL_TEXT, "reviewer": reviewer,
            "reviewer_code": code, "status": payload.status, "reason": reason,
            "one_reviewer": alone, "agreement": agreement, "final_status": final}


def _vote(conn, scenario_id: str, document_id: int, reviewer: int, code: str | None, status: str,
          reason: str | None, by: str) -> tuple[bool | None, str | None, bool]:
    """One of two reviewers' vote: (agreement, final status, the review's decision may have
    changed side). A decision the first reviewer took alone, before the second seat, is
    confirmed by the same vote and withdrawn by a different one: the pair is then a conflict."""
    col = f"reviewer_{reviewer}"
    params = {"sid": scenario_id, "doc": document_id}
    row = conn.execute(text(f"""
        UPDATE fulltext_screening
        SET {col}_status = :status, {col}_reason = :reason, {col}_decided_at = NOW(), {col}_by = :by
        WHERE scenario_id = :sid AND document_id = :doc AND {col}_status IS NULL
        RETURNING reviewer_1_status, reviewer_2_status, reviewer_1_reason, reviewer_2_reason,
                  final_status, final_notes
    """), {**params, "status": status, "reason": reason, "by": by}).mappings().first()
    if row is None:
        raise HTTPException(status_code=409, detail=say(
            f"Reviewer {reviewer} ({code}) has already voted on this record at full text; "
            "a disagreement is settled by the arbitration.",
            f"Le relecteur {reviewer} ({code}) a déjà voté sur cet article en texte intégral ; "
            "un désaccord se tranche par l'arbitrage."))
    r1, r2 = row["reviewer_1_status"], row["reviewer_2_status"]
    if not (r1 and r2):
        return None, None, False
    if r1 != r2:
        lifted = _clear_final(conn, scenario_id, document_id) if row["final_status"] else False
        return False, "conflict", lifted
    _decide(conn, scenario_id, document_id, r1,
            first_reason(row["reviewer_1_reason"], row["reviewer_2_reason"]) if r1 == "excluded" else None,
            row["final_notes"], by, resolved=False)
    return True, r1, r1 == "excluded" and row["final_status"] != "excluded"


@app.post("/user-scenarios/{scenario_id}/double-blind/fulltext/resolve")
def resolve_fulltext_conflict(
    scenario_id: str,
    article_id: int,
    final_status: str,
    reason: str | None = None,
    reason_text: str | None = None,
    arbitrator_notes: str | None = None,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """The owner's word on a record both reviewers voted on at full text, with its reason for an
    exclusion: the arbitration of a disagreement, or the correction of what an agreement or a
    former arbitration decided. Both were final, and a mistake seen at the extraction had no
    way back. The votes and the kappa stay as they are; the journal keeps what was decided
    before (api/decision_log.py)."""
    _get_user_scenario_or_404(scenario_id)
    if final_status not in ("included", "excluded"):
        raise HTTPException(status_code=422, detail=say("final_status must be included or excluded",
                                                        "final_status doit être included ou excluded"))
    stored = fulltext_reason(reason, reason_text) if final_status == "excluded" else None
    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT reviewer_1_status, reviewer_2_status, final_status FROM fulltext_screening
            WHERE scenario_id = :sid AND document_id = :doc FOR UPDATE
        """), {"sid": scenario_id, "doc": article_id}).first()
        if row is None or not (row[0] and row[1]):
            raise HTTPException(status_code=409, detail=say(
                "Both reviewers have not voted on this record at full text yet: there is nothing to settle.",
                "Les deux relecteurs n'ont pas encore voté sur cet article en texte intégral : il n'y a "
                "rien à trancher."))
        decision_origin(conn, "arbitration" if row[2] is None else "correction")
        lifted = False
        if row[2] is not None:
            # The title-and-abstract inclusion its exclusion replaced comes back first, so that
            # the new decision keeps it in turn.
            lifted = _clear_final(conn, scenario_id, article_id)
        _decide(conn, scenario_id, article_id, final_status, stored, arbitrator_notes,
                actor_of(request), resolved=True)
    if final_status == "excluded" or lifted:
        _learning().schedule_retrain(scenario_id)
    return {"id": article_id, "stage": STAGE_FULL_TEXT, "final_status": final_status,
            "reason": stored, "resolved": True}


# ── Reading the stage ────────────────────────────────────────────────────────

def fulltext_pairs(conn, scenario_id: str) -> list:
    """Every pair of full-text votes of the scenario, as `_kappa_stats` reads them."""
    return conn.execute(text("""
        SELECT reviewer_1_status, reviewer_2_status FROM fulltext_screening
        WHERE scenario_id = :sid AND reviewer_1_status IS NOT NULL AND reviewer_2_status IS NOT NULL
    """), {"sid": scenario_id}).mappings().all()


def fulltext_counts(conn, scenario_id: str, threshold: float = 0.0) -> dict[str, Any]:
    """The stage's figures: records in it, decided included or excluded, awaiting a vote or
    an arbitration, and the exclusions by reason code in the hierarchy's order.
    `excluded_on_link` counts the exclusions written on the link (the title-and-abstract
    figures count them as included there), and `excluded_on_link_rescued` those of them that
    PRISMA's manual curation counts as rescued by hand (below `threshold`, or without an
    abstract: its `manually_rescued` predicate); the others passed the threshold.
    `decided_alone`: the decisions one reviewer took without a second vote."""
    row = conn.execute(text(f"""
        SELECT COUNT(*) AS assessed,
               COUNT(*) FILTER (WHERE ft.final_status = 'included') AS included,
               COUNT(*) FILTER (WHERE ft.final_status = 'excluded') AS excluded,
               COUNT(*) FILTER (WHERE ft.final_status = 'excluded'
                                  AND ars.screening_status = 'excluded') AS excluded_on_link,
               COUNT(*) FILTER (WHERE ft.final_status = 'excluded' AND ars.screening_status = 'excluded'
                                  AND (COALESCE(ars.similarity_score, 0) < :thr
                                       OR NOT {has_abstract_sql('d')})) AS excluded_on_link_rescued,
               COUNT(*) FILTER (WHERE ft.reviewer_1_status IS NOT NULL
                                  AND ft.reviewer_2_status IS NOT NULL
                                  AND ft.reviewer_1_status <> ft.reviewer_2_status
                                  AND ft.final_status IS NULL) AS conflicts_open,
               COUNT(*) FILTER (WHERE ft.final_status IS NOT NULL
                                  AND (ft.reviewer_1_status IS NULL OR ft.reviewer_2_status IS NULL)) AS decided_alone
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        {fulltext_join_sql()}
        WHERE ars.scenario_id = :sid AND {fulltext_population_sql()}
    """), {"sid": scenario_id, "thr": float(threshold or 0.0)}).mappings().first() or {}
    reasons = {str(r[0]): int(r[1]) for r in conn.execute(text(f"""
        SELECT split_part(COALESCE(ft.final_reason, ''), ':', 1) AS code, COUNT(*)
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        {fulltext_join_sql()}
        WHERE ars.scenario_id = :sid AND {fulltext_population_sql()} AND ft.final_status = 'excluded'
        GROUP BY 1
    """), {"sid": scenario_id})}
    order = {c: i for i, c in enumerate(FULLTEXT_REASONS)}
    counts = {k: int(v or 0) for k, v in dict(row).items()}
    counts["awaiting"] = max(0, counts.get("assessed", 0) - counts.get("included", 0) - counts.get("excluded", 0))
    counts["excluded_by_reason"] = [{"reason": code or "other", "articles": n} for code, n in
                                    sorted(reasons.items(), key=lambda kv: (order.get(kv[0], len(order)), kv[0]))]
    return counts


def fulltext_progress(scenario_id: str) -> dict[str, Any] | None:
    """What is left to read in full, for the review's next action: `awaiting` (records retained
    without a decision, those one reviewer decided alone and the second must confirm included),
    whether the stage has started and whether one reviewer decides. None when it cannot be told.

    Read with every count of the page, so it starts from the records of the stage (the included
    links by their index, the rows with a vote) and never walks the review's whole corpus, as
    `fulltext_counts` does."""
    try:
        with engine.connect() as conn:
            alone = one_reviewer(conn, scenario_id)
            c = conn.execute(text("""
                SELECT COUNT(*) AS assessed,
                       COUNT(*) FILTER (WHERE ft.final_status = 'included') AS included,
                       COUNT(*) FILTER (WHERE ft.final_status = 'excluded') AS excluded,
                       COUNT(*) FILTER (WHERE ft.final_status IS NOT NULL
                                          AND (ft.reviewer_1_status IS NULL OR ft.reviewer_2_status IS NULL)) AS single
                FROM (SELECT document_id FROM article_scenarios
                      WHERE scenario_id = :sid AND screening_status = 'included'
                      UNION
                      SELECT document_id FROM fulltext_screening
                      WHERE scenario_id = :sid AND (reviewer_1_status IS NOT NULL
                            OR reviewer_2_status IS NOT NULL OR final_status IS NOT NULL)) x
                JOIN literature_document d ON d.id = x.document_id AND d.is_duplicate IS NOT TRUE
                LEFT JOIN fulltext_screening ft ON ft.scenario_id = :sid AND ft.document_id = x.document_id
            """), {"sid": scenario_id}).mappings().one()
            n = {k: int(v or 0) for k, v in c.items()}
            single = n.pop("single")
            return {**n, "awaiting": n["assessed"] - n["included"] - n["excluded"] + (0 if alone else single),
                    "started": fulltext_started(conn, scenario_id), "one_reviewer": alone}
    except Exception as e:                                   # noqa: BLE001 - never blocks the counts
        logger.warning(f"fulltext_progress {scenario_id}: {e}")
        return None


def fulltext_prisma(scenario_id: str, threshold: float = 0.0) -> dict[str, Any] | None:
    """The full-text figures PRISMA reports once the stage has a vote, else None (the payload
    then keeps its figures of before). Never raises: a detail of the diagram must not take
    the diagram down."""
    try:
        with engine.connect() as conn:
            if not fulltext_started(conn, scenario_id):
                return None
            return fulltext_counts(conn, scenario_id, threshold)
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"fulltext_prisma {scenario_id}: {e}")
        return None


@app.get("/user-scenarios/{scenario_id}/double-blind/fulltext/kappa")
def get_fulltext_kappa(scenario_id: str) -> dict[str, Any]:
    """Cohen's kappa of the full-text stage, by the first stage's function (`_kappa_stats`), and
    the stage's figures: whether it has started, records in it, decided, awaiting."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        pairs = fulltext_pairs(conn, scenario_id)
        started = fulltext_started(conn, scenario_id)
        counts = fulltext_counts(conn, scenario_id)
        alone = one_reviewer(conn, scenario_id)
    return {"scenario_id": scenario_id, "stage": STAGE_FULL_TEXT, **_kappa_stats(pairs),
            "started": started, "one_reviewer": alone, "counts": counts, "reasons": list(FULLTEXT_REASONS)}


@app.get("/user-scenarios/{scenario_id}/double-blind/fulltext/conflicts")
def get_fulltext_conflicts(scenario_id: str, agreed: bool = False, request: Request = None) -> list[dict[str, Any]]:
    """The full-text disagreements, arbitrated or not (`final_status`), with each vote's reason
    and the codes and names behind them, as the first stage's conflicts panel shows them; with
    `agreed`, the records both reviewers decided alike too, which the owner may correct. For the
    review's owner, who arbitrates."""
    _get_user_scenario_or_404(scenario_id)
    _owner_reads_conflicts(request, scenario_id)
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT d.id, d.title, d.year, d.journal, d.doi,
                   ft.reviewer_1_status, ft.reviewer_1_reason,
                   ft.reviewer_2_status, ft.reviewer_2_reason,
                   ft.final_status, ft.final_reason, ft.final_notes, ft.resolved,
                   {actor_name_sql('ft.reviewer_1_by')} AS reviewer_1_by_name,
                   {actor_name_sql('ft.reviewer_2_by')} AS reviewer_2_by_name
            FROM fulltext_screening ft
            JOIN literature_document d ON d.id = ft.document_id
            WHERE ft.scenario_id = :sid
              AND ft.reviewer_1_status IS NOT NULL AND ft.reviewer_2_status IS NOT NULL
              AND (:agreed OR ft.reviewer_1_status <> ft.reviewer_2_status)
            ORDER BY ft.final_status IS NOT NULL, d.id
        """), {"sid": scenario_id, "agreed": agreed is True}).mappings().all()
        # The other reviewer's code is shown to the review's owner only.
        codes = visible_reviewer_codes(conn, scenario_id, request)
    return [{**dict(r), "reviewer_1_code": codes.get(1), "reviewer_2_code": codes.get(2)} for r in rows]


@app.get("/user-scenarios/{scenario_id}/double-blind/fulltext/queue")
def get_fulltext_queue(scenario_id: str, reviewer_code: str | None = None, limit: int = 25,
                       request: Request = None) -> dict[str, Any]:
    """The records retained at title and abstract that THIS reviewer has not yet read in full,
    in the order of relevance, each with what it takes to read it: whether LiteRev holds its
    full text (`fulltext_held`, read in the app from /documents/{id}) or why it found none
    (`fulltext_outcome`, `fulltext_refused_reason`), its open-access address
    (`oa_url`), its DOI, PMID and PMCID. The other reviewer's vote is never shown. Reading
    registers nobody (`_reviewer_index_lookup`).

    While one reviewer screens the review, no code is needed: the queue is the records without
    a full-text decision, and `decided` lists those taken, each one correctable. With two, a
    record the other reviewer decided alone, before this seat, is served too, unsaid."""
    _get_user_scenario_or_404(scenario_id)
    given = (reviewer_code or "").strip()
    decided: list[dict[str, Any]] = []
    with engine.connect() as conn:
        alone = one_reviewer(conn, scenario_id)
        code = _normalise_reviewer_code(given) if given or not alone else None
        reviewer = _reviewer_index_lookup(conn, scenario_id, code, actor_of(request)) if code else None
        waiting = "(ars.screening_status = 'included' AND ft.final_status IS NULL)"
        if not alone:
            waiting = f"ft.reviewer_{reviewer}_status IS NULL AND ({waiting} OR ft.final_status IS NOT NULL)"
        page = conn.execute(text(f"""
            SELECT d.id, d.title, d.abstract, d.year, d.journal, d.doi, d.pmid, d.url, d.oa_url,
                   CASE WHEN d.external_id ~* 'PMC[0-9]{{5,10}}'
                        THEN 'PMC' || substring(upper(d.external_id) from 'PMC([0-9]{{5,10}})') END AS pmcid,
                   {has_fulltext_chunk_sql('d')} AS fulltext_held, d.fulltext_outcome,
                   d.fulltext_refused_reason,
                   COUNT(*) OVER () AS remaining
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            {fulltext_join_sql()}
            WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
              AND {waiting}
            ORDER BY {relevance_order_sql('d', 'ars')}
            LIMIT :lim
        """), {"sid": scenario_id, "lim": max(1, min(int(limit), 200))}).mappings().all()
        if alone:
            decided = [dict(r) for r in conn.execute(text(f"""
                SELECT d.id, d.title, d.year, ft.final_status, ft.final_reason, ft.final_notes, ft.final_at,
                       {actor_name_sql('ft.final_by')} AS final_by_name
                FROM fulltext_screening ft
                JOIN literature_document d ON d.id = ft.document_id
                WHERE ft.scenario_id = :sid AND ft.final_status IS NOT NULL AND d.is_duplicate IS NOT TRUE
                  AND (ft.reviewer_1_status IS NULL OR ft.reviewer_2_status IS NULL)
                ORDER BY ft.final_at DESC, d.id
            """), {"sid": scenario_id}).mappings()]
    remaining = int(page[0]["remaining"]) if page else 0
    return {"scenario_id": scenario_id, "stage": STAGE_FULL_TEXT, "reviewer": reviewer,
            "reviewer_code": code, "remaining": remaining, "returned": len(page),
            "reasons": list(FULLTEXT_REASONS), "one_reviewer": alone, "decided": decided,
            "articles": with_notices({k: v for k, v in r.items() if k != "remaining"} for r in page)}
