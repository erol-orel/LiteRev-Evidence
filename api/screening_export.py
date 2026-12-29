"""Each reviewer's screening decisions, side by side: the file a review deposits (CSV, XLSX).

A registered protocol promises to deposit, on publication, "each reviewer's decisions at each
screening stage, with reasons for exclusion and the final decision". The corpus exports carry
the final decision of each record only (`screening_status`, api/exports.py). This export
carries, for every record of a scenario that bears a decision (`reviewer_decision_sql`: a
decision by hand, a double-blind vote, an arbitration; or a full-text vote):

- each double-blind vote at each stage, title and abstract (api/double_blind.py) and full text
  (api/fulltext_stage.py): its decision, reason and date; and the stratum the title-and-
  abstract queue served the record under (the relevant subset, a model suggestion, the audit
  sample), or `outside_queue` for a record no reviewer voted on there;
- the full-text decision, its reason, notes, author and date; the review's final decision,
  its reason and notes, who wrote it (`screened_by`, WP-39) and when, and the decision a
  corpus narrowing replaced (`prior_screening_*`, api/subsets.py);
- the journal of the screening, in the workbook (api/decision_log.py): what each decision, vote
  and threshold replaced, when, by whom and how;
- Cohen's kappa per stratum and over every pair at title and abstract, and at full text, by
  the app's own functions (`kappa_pairs`, `kappa_strata`, `_kappa_stats`, `fulltext_pairs`),
  read in the same snapshot as the rows.

A record is named by `ID`, "LR" and its number (`article_ref`), first column, as every export
of the release names it.

Reviewers are coded "Reviewer 1", "Reviewer 2"... (`reviewers=codes`, the default), numbered
by their first recorded decision: the file is meant for a public deposit, so no name, email,
reviewer code or key leaves in it. `reviewers=names` writes the display names instead, for the
scenario's owner or the master key. No abstract is ever written (publisher rights).

Set-based: two aggregate statements (the counts, each reviewer's activity) and the pairs of the
kappas, then the rows over a server-side cursor, all in ONE snapshot; only the links that bear
a decision are read, through the scenario's primary key, so a scenario of 100 000 links costs
what its decisions cost.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator

from fastapi import HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import text
from starlette.background import BackgroundTask

from .core import MASTER_ACTOR, actor_of, app, caller_of, caller_owns, logger, say
from .decision_log import SEAT, TEXT_SUPPLIED, VOTE_STAGES, collapse, events_sql, held_seat
from .double_blind import (AUDIT_SAMPLE_DEFAULT, OPEN_PAIR_SQL, _audit_recorded_sql, _audit_sample_size,
                           _kappa_stats, _suggested_recorded_sql, kappa_pairs, kappa_strata,
                           kappa_stratum)
from .exports import (_CONTENT_TYPES, EXPORT_CHUNK_CHARS, EXPORT_FETCH_ROWS, _formula_safe,
                      _slug, open_snapshot, send_spooled_xlsx, xlsx_cell, article_ref)
from .fulltext_stage import (FULLTEXT_REASONS, STAGE_FULL_TEXT, STAGE_TITLE_ABSTRACT,
                             fulltext_join_sql, fulltext_pairs)
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404,
                             reviewer_decision_sql, threshold_provenance)

DECISION_FORMATS = ("csv", "xlsx")
REVIEWER_MODES = ("codes", "names")
#: The two screening stages, in their order: the column prefix of each one's votes.
STAGES = (STAGE_TITLE_ABSTRACT, STAGE_FULL_TEXT)
#: The table of each stage's votes, by alias in the statements below.
_STAGE_ALIAS = {STAGE_TITLE_ABSTRACT: "ars", STAGE_FULL_TEXT: "ft"}


#: The stratum of a record in the file, from the kappa's own (`kappa_stratum`); a record no
#: reviewer voted on at title and abstract was decided outside the double-blind queue.
STRATUM_NAMES = {"relevant": "relevant", "suggested": "suggested", "audit_sample": "audit"}
OUTSIDE_QUEUE = "outside_queue"

#: The columns, in a stable order: a deposited file is read by scripts.
RECORD_COLUMNS = ("ID", "doi", "pmid", "title", "year", "source", "duplicate_of", "stratum")
VOTE_COLUMNS = ("stage", "reviewer", "decision", "reason", "date")
FINAL_COLUMNS = ("title_abstract_conflict", "full_text_conflict", "full_text_decision",
                 "full_text_reason", "full_text_notes", "full_text_decided_by",
                 "full_text_decided_on", "final_decision", "final_reason", "final_notes",
                 "decided_by", "decided_on", "prior_decision", "prior_reason")
#: The CSV: one row per vote (the "Votes" sheet), the record and its decisions on each; a
#: record without a vote has one row, its vote columns empty.
CSV_COLUMNS = RECORD_COLUMNS + VOTE_COLUMNS + FINAL_COLUMNS
VOTES_SHEET_COLUMNS = ("ID", "stage", "reviewer", "decision", "reason", "date", "stratum")
AGREEMENT_COLUMNS = ("stage", "stratum", "n_pairs", "kappa", "observed_agreement",
                     "expected_agreement", "conflicts", "both_included", "both_excluded",
                     "with_a_maybe", "interpretation", "covers")
#: The journal of the screening (api/decision_log.py), the "History" sheet.
HISTORY_COLUMNS = ("date", "ID", "what", "from", "to", "reason", "notes", "reviewer", "how")
#: What each event is, and how it came, in the file's language.
HISTORY_WHAT = {
    "decision": "title and abstract decision", "reviewer_1": "title and abstract vote",
    "reviewer_2": "title and abstract vote", "full_text": "full-text decision",
    "full_text_1": "full-text vote", "full_text_2": "full-text vote",
    "threshold": "similarity threshold", "threshold_screening": "screening by the threshold",
    "seat": "double-blind seat", "criteria": "eligibility criteria",
}
HISTORY_HOW = {
    "single": "one reviewer", "vote": "double blind", "agreement": "agreement of the two votes",
    "conflict": "disagreement, to arbitrate", "vote_changed": "a vote corrected", "arbitration": "arbitration",
    "correction": "correction by the owner", "full_text": "full-text stage", "bulk": "exclusion by a rule",
    "bulk_undo": "exclusion by a rule undone", "stop": "screening stopped on the learned ranking",
    "scope": "corpus narrowing", "scope_undo": "corpus narrowing undone", "import": "imported file",
    "import_undo": "import undone", "added": "added by hand", "duplicate": "duplicate named by a reviewer",
    "dedup": "duplicate records merged", "merge": "duplicate records merged", "seat": "double blind",
}

#: The Landis and Koch bands of `kappa_band`, in the file's language.
BAND_LABELS = {
    "almost_perfect": "almost perfect (0.81 to 1.00)",
    "substantial": "substantial (0.61 to 0.80)",
    "moderate": "moderate (0.41 to 0.60)",
    "fair": "fair (0.21 to 0.40)",
    "slight": "slight (below 0.21)",
    "none": "no pair of votes",
}
#: What each stratum's kappa covers (the English of `_STRATUM_COVERS`); `{n}` is the size of
#: the audit sample.
STRATUM_COVERS = {
    "relevant": ("Records the review kept (above the similarity threshold, or included by "
                 "hand), as the queue served them: agreement on the machine's selection, not "
                 "on what it set aside."),
    "suggested": ("Records below the threshold that the model learned from the decisions "
                  "suggested, served to the reviewers as such."),
    "audit_sample": ("A random sample of records below the threshold (at most {n}), served to "
                     "the reviewers to check the automatic exclusion."),
    "overall": "Every pair of title-and-abstract votes, all strata together.",
    STAGE_FULL_TEXT: ("Every pair of full-text votes: the records retained at title and "
                      "abstract, read in full."),
}

_DECISIONS_XLSX_WIDTHS = {"title": 60, "doi": 26, "reason": 40, "final_reason": 40, "final_notes": 40,
                "full_text_reason": 30, "full_text_notes": 40, "prior_reason": 40, "date": 20,
                "what": 28, "how": 34, "notes": 40, "decided_on": 20, "full_text_decided_on": 20, "covers": 90, "item": 28,
                "value": 110, "reviewer": 18, "decided_by": 18, "full_text_decided_by": 18}


# ── Who is a reviewer ────────────────────────────────────────────────────────
# A double-blind vote sits in one of two slots, each held by a reviewer code
# (`scenario_reviewer`), with the key that cast it (`reviewer_N_by`); a final decision names
# only its key (`screened_by`). A slot is one reviewer, whatever key voted in it: the app
# defines the double blind by the code. A key that voted in exactly one slot is that slot's
# reviewer when it writes a final decision (reviewer 1's arbitration is reviewer 1's); any
# other key is a reviewer of its own (an arbitrator, a decision by hand, an import). A key
# that voted in both slots (two codes on one key) cannot say which of the two decided: its
# final decisions are a reviewer of their own.

def _utc_naive(at: datetime | None) -> datetime | None:
    """`at` comparable with the others: the columns are TIMESTAMP, an aware one is UTC."""
    if at is not None and at.tzinfo is not None:
        return at.astimezone(timezone.utc).replace(tzinfo=None)
    return at


def code_reviewers(votes: Iterable[dict], finals: Iterable[dict],
                   registered: dict[int, datetime | None] | None = None,
                   ) -> tuple[list[str], dict[str, str]]:
    """(the reviewers in the order they are numbered, the reviewer of each key that wrote a
    final decision). A reviewer is `slot:N` (a double-blind slot) or `key:<actor>`. PURE.

    `votes`: one row per slot and key that voted (`slot`, `by` or None, `first_at`);
    `finals`: one row per key that wrote a final decision (`by`, `first_at`); `registered`:
    when each slot's code was registered. The order is the first recorded decision, a slot
    from the registration of its code, which a changed vote does not move; a reviewer with
    no date comes last, and a tie puts the slots first, then the identifiers in order."""
    first: dict[str, datetime | None] = {}

    def seen(ident: str, at: datetime | None) -> None:
        at = _utc_naive(at)
        if ident not in first:
            first[ident] = at
        elif at is not None and (first[ident] is None or at < first[ident]):
            first[ident] = at

    slots_of: dict[str, set[int]] = {}
    for v in votes:
        slot = int(v["slot"])
        seen(f"slot:{slot}", v.get("first_at"))
        seen(f"slot:{slot}", (registered or {}).get(slot))
        if v.get("by"):
            slots_of.setdefault(str(v["by"]), set()).add(slot)
    final_of: dict[str, str] = {}
    for f in finals:
        by = str(f["by"])
        slots = slots_of.get(by, set())
        ident = f"slot:{min(slots)}" if len(slots) == 1 else f"key:{by}"
        final_of[by] = ident
        seen(ident, f.get("first_at"))
    order = sorted(first, key=lambda i: (first[i] is None, first[i] or datetime.min,
                                         0 if i.startswith("slot:") else 1, i))
    return order, final_of


def display_name(by: str | None, names: dict[str, str]) -> str:
    """The name a key shows in a `reviewers=names` file: the user's name, never its email
    (a name typed as an address keeps what comes before the @), its key or its identifier."""
    if by == MASTER_ACTOR:
        return "Master key"
    name = str(names.get(str(by)) or "").strip()
    if "@" in name:
        name = name.split("@", 1)[0].strip()
    return name or "Unknown user"


def reviewer_labels(order: list[str], mode: str, *, slot_keys: dict[int, list[str]] | None = None,
                    codes: dict[int, str] | None = None, names: dict[str, str] | None = None,
                    ) -> dict[str, str]:
    """The label of each reviewer: "Reviewer N" in `codes` mode, and nothing else; in `names`
    mode the display names of the keys behind it, a slot with its reviewer code. PURE."""
    out: dict[str, str] = {}
    used: set[str] = set()
    for i, ident in enumerate(order, 1):
        if mode != "names":
            label = f"Reviewer {i}"
        elif ident.startswith("slot:"):
            slot = int(ident.split(":", 1)[1])
            who = " / ".join(dict.fromkeys(display_name(k, names or {}) for k in (slot_keys or {}).get(slot, [])))
            code = (codes or {}).get(slot) or ""
            label = (f"{who} ({code})" if who and code else who or code) or f"Double-blind reviewer {i}"
        else:
            label = display_name(ident.split(":", 1)[1], names or {})
        if label in used:
            label = f"{label} [{i}]"
        used.add(label)
        out[ident] = label
    return out


# ── The rows ─────────────────────────────────────────────────────────────────

def _when(at: Any) -> str:
    return at.isoformat(sep=" ", timespec="seconds") if isinstance(at, datetime) else ""


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _stage_votes(r: dict, stage: str, slot_label: dict[int, str]) -> list[dict]:
    """The votes of `r` at `stage`, one per slot that voted; the full-text columns of the row
    carry the prefix `ft_`. PURE."""
    prefix = "ft_" if stage == STAGE_FULL_TEXT else ""
    return [{"stage": stage, "slot": s, "reviewer": slot_label.get(s, ""),
             "decision": r[f"{prefix}reviewer_{s}_status"],
             "reason": _text(r.get(f"{prefix}reviewer_{s}_reason")),
             "date": _when(r.get(f"{prefix}reviewer_{s}_decided_at"))}
            for s in (1, 2) if r.get(f"{prefix}reviewer_{s}_status") is not None]


def _conflict(votes: list[dict]) -> str:
    """yes when the two votes of a stage differ or one is a maybe, the app's definition (its
    conflicts panel)."""
    said = [v["decision"] for v in votes]
    return "yes" if len(said) == 2 and (said[0] != said[1] or "pending" in said) else "no"


def record_of(r: dict, slot_label: dict[int, str], final_label: dict[str, str]) -> dict:
    """One record of the file from its row `r` (link and full-text row): its fields, its votes
    (by stage, then in the reviewers' order) and its decisions. PURE."""
    ta = _stage_votes(r, STAGE_TITLE_ABSTRACT, slot_label)
    ft = _stage_votes(r, STAGE_FULL_TEXT, slot_label)
    order = list(slot_label)
    votes = sorted(ta + ft, key=lambda v: (STAGES.index(v["stage"]),
                                           order.index(v["slot"]) if v["slot"] in order else v["slot"]))

    def who(by: Any) -> str:
        return final_label.get(str(by), "") if by else ""

    record = {
        "ID": article_ref(r["id"]), "doi": _text(r.get("doi")), "pmid": _text(r.get("pmid")),
        "title": _text(r.get("title")), "year": r.get("year") if r.get("year") is not None else "",
        "source": _text(r.get("source")),
        "duplicate_of": (article_ref(r["canonical_id"]) if r.get("canonical_id") is not None else "unknown")
                        if r.get("is_duplicate") else "",
        "stratum": STRATUM_NAMES[kappa_stratum(r)] if ta else OUTSIDE_QUEUE,
    }
    final = {
        "title_abstract_conflict": _conflict(ta),
        "full_text_conflict": _conflict(ft),
        "full_text_decision": _text(r.get("ft_final_status")),
        "full_text_reason": _text(r.get("ft_final_reason")),
        "full_text_notes": _text(r.get("ft_final_notes")),
        "full_text_decided_by": who(r.get("ft_final_by")),
        "full_text_decided_on": _when(r.get("ft_final_at")),
        "final_decision": _text(r.get("screening_status")),
        "final_reason": _text(r.get("screening_reason")),
        "final_notes": _text(r.get("screening_notes")),
        "decided_by": who(r.get("screened_by")),
        "decided_on": _when(r.get("screened_at")),
        "prior_decision": _text(r.get("prior_screening_status")),
        "prior_reason": _text(r.get("prior_screening_reason")),
    }
    return {"record": record, "votes": votes, "final": final}


def _csv_value(value: Any) -> Any:
    return "" if value is None else _formula_safe(value)


def iter_decisions_csv(records: Iterable[dict]) -> Iterator[str]:
    """The CSV, header then one line per vote (one per record without a vote), in chunks of
    about EXPORT_CHUNK_CHARS characters; the BOM at the first byte (Excel reads the accents).
    No comment line: a deposited CSV is read by scripts, the About sheet documents it. PURE."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    buf.write("﻿")
    w.writerow(CSV_COLUMNS)
    for rec in records:
        for vote in rec["votes"] or [{}]:
            row = {**rec["record"], **vote, **rec["final"]}
            w.writerow([_csv_value(row.get(c)) for c in CSV_COLUMNS])
        if buf.tell() >= EXPORT_CHUNK_CHARS:
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate()
    yield buf.getvalue()


def agreement_rows(pairs: list, audit_size: int, fulltext: list | None = None) -> list[dict]:
    """The kappa of each title-and-abstract stratum and over all its pairs, then over the
    full-text pairs, by the app's functions (`kappa_strata`, `_kappa_stats`) on the pairs
    `kappa_pairs` and `fulltext_pairs` read: the figures of the Double-blind panel."""
    strata = [(STAGE_TITLE_ABSTRACT, name, s) for name, s in kappa_strata(pairs, audit_size).items()]
    strata += [(STAGE_TITLE_ABSTRACT, "overall", _kappa_stats(pairs)),
               (STAGE_FULL_TEXT, "overall", _kappa_stats(fulltext or []))]
    out = []
    for stage, name, s in strata:
        agree = s.get("agreements") or {}
        covers = STRATUM_COVERS[STAGE_FULL_TEXT if stage == STAGE_FULL_TEXT else name]
        out.append({
            "stage": stage, "stratum": STRATUM_NAMES.get(name, name), "n_pairs": s["n_evaluated"],
            "kappa": s["kappa"], "observed_agreement": s.get("po_observed"),
            "expected_agreement": s.get("pe_expected"), "conflicts": s["conflicts"],
            "both_included": agree.get("included", 0), "both_excluded": agree.get("excluded", 0),
            "with_a_maybe": s.get("maybes", 0),
            "interpretation": BAND_LABELS.get(s["interpretation_code"], s["interpretation_code"]),
            "covers": covers.format(n=audit_size or AUDIT_SAMPLE_DEFAULT),
        })
    return out


#: What each column means, for the About sheet: a deposited file has to read on its own.
COLUMN_MEANINGS = (
    ("ID", "The record's identifier: LR and LiteRev's record number (LR123), as in every "
           "export of LiteRev (the corpus exports, the extraction workbook)."),
    ("doi, pmid, title, year", "The record's bibliographic fields, as stored. No abstract is "
                               "included (publisher rights)."),
    ("source", "The database the record was first retrieved from. The other databases that also "
               "returned it are not stored per record (the PRISMA counts give them per database)."),
    ("duplicate_of", "Empty for a unique record; for a record later found to duplicate another, "
                     "the ID of the record kept. A duplicate's decisions stay on it, and may have "
                     "been copied to the record kept, which then shows them too."),
    ("stratum", "How the title-and-abstract queue served the record: relevant (the review's "
                "relevant subset), suggested (below the threshold, suggested by the model learned "
                "from the decisions), audit (random audit sample below the threshold), "
                "outside_queue (no title-and-abstract vote: decided by hand, by an import or by "
                "a corpus narrowing)."),
    ("stage", "The screening stage of a vote: title_abstract (the double-blind screening of titles "
              "and abstracts) or full_text (the records retained at title and abstract, read in "
              "full by the same two reviewers)."),
    ("Reviewer N: <stage> decision, reason, date", "Decisions sheet: one group per double-blind "
                                                    "reviewer and stage, their vote on the record."),
    ("reviewer, decision, reason, date", "Votes sheet and CSV: one row per vote. decision is "
                                         "included, excluded or pending (undecided, a maybe, at "
                                         "title and abstract only); date is when the vote was cast "
                                         "or last changed. A full-text exclusion's reason is one of "
                                         + ", ".join(FULLTEXT_REASONS)
                                         + " (other: followed by the reviewer's text)."),
    ("title_abstract_conflict, full_text_conflict", "yes when the two reviewers' votes at that "
                                                     "stage differ or hold a maybe (the app's definition, as in its "
                                                     "conflicts panel), even once arbitrated; no "
                                                     "otherwise."),
    ("full_text_decision, full_text_reason, full_text_notes", "The full-text decision: the two "
                                                               "votes' agreement, or the "
                                                               "arbitration of their conflict "
                                                               "(its notes); empty while awaited. "
                                                               "Two exclusions for different "
                                                               "reasons keep the first reason in "
                                                               "the order listed above."),
    ("full_text_decided_by, full_text_decided_on", "The reviewer whose vote completed the pair, or "
                                                   "the arbitrator, and when."),
    ("final_decision", "The review's decision: included, excluded, pending (awaiting a vote or "
                       "an arbitration), or empty (none yet). A full-text exclusion is the "
                       "review's exclusion, its reason starting with full text:."),
    ("final_reason, final_notes", "The reason and the notes written with the final decision "
                                  "(an arbitration's notes are in final_notes)."),
    ("decided_by", "The reviewer whose action wrote the final decision: for a double-blind "
                   "agreement, the vote that completed the pair; for a conflict, the arbitrator; "
                   "for a decision by hand or an import, its author. Empty when the app did not "
                   "record it (before 4 November 2026, or a background job)."),
    ("decided_on", "When the final decision was written."),
    ("prior_decision, prior_reason", "The decision and reason a corpus narrowing (final_reason "
                                     "starting with scope:) replaced; undoing the narrowing "
                                     "puts them back. Empty otherwise."),
)


def about_rows(meta: dict, counts: dict, reviewers: list[dict], mode: str) -> list[tuple[str, Any]]:
    """The About sheet: what the file is, its scenario and its counts, what each column means
    and how the reviewers are coded. PURE."""
    thr = meta.get("threshold")
    rows: list[tuple[str, Any]] = [
        ("File", "LiteRev: each reviewer's screening decisions, at each stage"),
        ("Scenario", meta.get("scenario") or ""),
        ("Scenario id", meta.get("scenario_id") or ""),
        ("Query", meta.get("query") or ""),
        ("Exported (UTC)", meta.get("generated_at") or ""),
        ("Similarity threshold", "" if thr is None else
         f"{thr}" + (" (default, not chosen)" if meta.get("threshold_chosen") is False else "")),
        ("Reviewers", ("Display names (reviewers=names): for the review team, not for a public "
                       "deposit." if mode == "names" else
                       "Coded Reviewer 1, Reviewer 2... for a public deposit: no name, email, "
                       "reviewer code or key appears in this file.")
                      + " Numbered in the order of their first recorded decision in this "
                        "scenario (a double-blind reviewer from the registration of their code)."),
        ("Record identifier", "ID, first column of every sheet: LR and LiteRev's record number."),
        ("Stages", "title_abstract, then full_text: the records retained at title and abstract "
                   "are read in full by the same two reviewers, who vote again, independently."),
        ("Abstracts", "Not included (publisher rights)."),
        ("Free text", "Reasons and notes are as the reviewers wrote them: read them before a "
                      "public deposit."),
        ("Records", counts.get("records", 0)),
        ("Records with a title-and-abstract vote", counts.get("voted", 0)),
        ("Title-and-abstract votes", counts.get("votes", 0)),
        ("Title-and-abstract pairs (both votes)", counts.get("pairs", 0)),
        ("Title-and-abstract conflicts (pairs whose votes differ)", counts.get("conflicts", 0)),
        ("Records decided outside the title-and-abstract queue", counts.get("outside_queue", 0)),
        ("Full-text votes", counts.get("ft_votes", 0)),
        ("Full-text pairs (both votes)", counts.get("ft_pairs", 0)),
        ("Full-text conflicts (pairs whose votes differ)", counts.get("ft_conflicts", 0)),
        ("Full-text decisions: included", counts.get("ft_included", 0)),
        ("Full-text decisions: excluded", counts.get("ft_excluded", 0)),
        ("Final decisions: included", counts.get("final_included", 0)),
        ("Final decisions: excluded", counts.get("final_excluded", 0)),
        ("Final decisions: pending", counts.get("final_pending", 0)),
        ("Final decisions: none yet", counts.get("final_none", 0)),
        ("Duplicates among the records", counts.get("duplicates", 0)),
    ]
    for rv in reviewers:
        parts = []
        if rv.get("votes"):
            parts.append(f"double-blind reviewer, {rv['votes']} title-and-abstract votes")
        if rv.get("ft_votes"):
            parts.append(f"{rv['ft_votes']} full-text votes")
        if rv.get("finals"):
            parts.append(f"wrote {rv['finals']} decisions (agreements, arbitrations, decisions "
                         f"by hand or imports)")
        rows.append((rv["label"], "; ".join(parts)))
    rows.append(("Sheets", "Decisions: one row per record, each reviewer's votes side by side at "
                           "each stage, then the decisions. Votes: one row per vote. Agreement: "
                           "Cohen's kappa per stratum and over every pair, at each stage, as the "
                           "app computes it. History: the journal of the screening. The CSV holds the Votes rows with the record and its "
                           "decisions on each row, a record without a vote on one row."))
    rows.append(("Agreement", "Cohen's kappa over the records both reviewers included or excluded at "
                              "a stage, on their first votes: a vote corrected once both were in "
                              "is no longer independent, and the Votes sheet, which shows the votes "
                              "as they stand, may then differ. A pair with a maybe is counted apart "
                              "(with_a_maybe) and arbitrated. Per stratum at title and abstract as "
                              "the Double-blind panel shows it; bands of Landis and Koch."))
    rows.append(("History", "The journal of the screening, in order: each decision, vote and move of "
                            "the threshold, what it replaced, when, by whom and how. Kept since 29 "
                            "December 2026: what was decided before then is in the other sheets, "
                            "with its last date only."))
    rows.append(("Records exported", "Every record of the scenario that bears a decision: a vote "
                                     "at either stage, an arbitration, or a final decision "
                                     "included or excluded. A record still pending with no vote "
                                     "is not exported."))
    rows.extend((f"Column: {name}", meaning) for name, meaning in COLUMN_MEANINGS)
    return rows


# ── Writing the workbook ─────────────────────────────────────────────────────

def _sheet_cell(ws, value: Any) -> Any:
    """A cell of the workbook: an empty value is an empty cell, not an empty string."""
    return None if value is None or value == "" else xlsx_cell(ws, value)


def write_decisions_xlsx(out, records: Iterable[dict], voters: list[tuple[int, str]],
                         agreement: list[dict], about: list[tuple[str, Any]],
                         history: Iterable[dict] = ()) -> int:
    """The workbook: Decisions, Votes, Agreement, History, About, written in openpyxl's write-only mode
    (each row goes to its sheet's temporary file as it comes). `voters`: (slot, label) of each
    double-blind reviewer, in the reviewers' order. Returns the number of records. PURE but for
    the temporary files."""
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    wb = Workbook(write_only=True)
    sheets = {name: wb.create_sheet(name) for name in ("Decisions", "Votes", "Agreement", "History", "About")}
    decisions_header = (list(RECORD_COLUMNS)
                        + [f"{label}: {stage} {c}" for stage in STAGES for _, label in voters
                           for c in ("decision", "reason", "date")]
                        + list(FINAL_COLUMNS))
    headers = {"Decisions": decisions_header, "Votes": list(VOTES_SHEET_COLUMNS),
               "Agreement": list(AGREEMENT_COLUMNS), "History": list(HISTORY_COLUMNS), "About": ["item", "value"]}
    for name, ws in sheets.items():
        for i, col in enumerate(headers[name], 1):
            key = col.rsplit(" ", 1)[-1] if ": " in col else col
            ws.column_dimensions[get_column_letter(i)].width = _DECISIONS_XLSX_WIDTHS.get(key, 14)
        ws.freeze_panes = "A2"
        ws.append(headers[name])
    dec, votes = sheets["Decisions"], sheets["Votes"]
    n = n_votes = 0
    for rec in records:
        by_key = {(v["stage"], v["slot"]): v for v in rec["votes"]}
        row = [rec["record"][c] for c in RECORD_COLUMNS]
        for stage in STAGES:
            for slot, _ in voters:
                v = by_key.get((stage, slot)) or {}
                row += [v.get("decision", ""), v.get("reason", ""), v.get("date", "")]
        row += [rec["final"][c] for c in FINAL_COLUMNS]
        dec.append([_sheet_cell(dec, x) for x in row])
        for v in rec["votes"]:
            vr = {**v, "ID": rec["record"]["ID"], "stratum": rec["record"]["stratum"]}
            votes.append([_sheet_cell(votes, vr[c]) for c in VOTES_SHEET_COLUMNS])
            n_votes += 1
        n += 1
    dec.auto_filter.ref = f"A1:{get_column_letter(len(decisions_header))}{n + 1}"
    votes.auto_filter.ref = f"A1:{get_column_letter(len(VOTES_SHEET_COLUMNS))}{n_votes + 1}"
    for a in agreement:
        sheets["Agreement"].append([_sheet_cell(sheets["Agreement"], a[c]) for c in AGREEMENT_COLUMNS])
    for e in history:
        sheets["History"].append([_sheet_cell(sheets["History"], e[c]) for c in HISTORY_COLUMNS])
    for item, value in about:
        sheets["About"].append([_sheet_cell(sheets["About"], item), _sheet_cell(sheets["About"], value)])
    wb.save(out)
    return n


# ── Reading the scenario, in one snapshot ────────────────────────────────────

def _from_sql() -> str:
    """The rows of the file: the scenario's links that bear a decision, or a full-text vote,
    with their document and their full-text row."""
    return f"""
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        {fulltext_join_sql('ars', 'ft')}
        WHERE ars.scenario_id = :sid
          AND ({reviewer_decision_sql('ars')} OR ft.document_id IS NOT NULL)"""


def _counts_sql() -> str:
    def votes(a: str) -> str:
        return f"COUNT({a}.reviewer_1_status) + COUNT({a}.reviewer_2_status)"

    def pairs(a: str, differ: bool = False) -> str:
        cond = f"{a}.reviewer_1_status <> {a}.reviewer_2_status" if differ else \
            f"{a}.reviewer_1_status IS NOT NULL AND {a}.reviewer_2_status IS NOT NULL"
        return f"COUNT(*) FILTER (WHERE {cond})"

    return f"""
        SELECT COUNT(*) AS records,
               COUNT(*) FILTER (WHERE ars.reviewer_1_status IS NOT NULL
                                   OR ars.reviewer_2_status IS NOT NULL) AS voted,
               {votes('ars')} AS votes, {pairs('ars')} AS pairs, {pairs('ars', True)} AS conflicts,
               COUNT(*) FILTER (WHERE ars.reviewer_1_status IS NULL
                                  AND ars.reviewer_2_status IS NULL) AS outside_queue,
               {votes('ft')} AS ft_votes, {pairs('ft')} AS ft_pairs, {pairs('ft', True)} AS ft_conflicts,
               COUNT(*) FILTER (WHERE ft.final_status = 'included') AS ft_included,
               COUNT(*) FILTER (WHERE ft.final_status = 'excluded') AS ft_excluded,
               COUNT(*) FILTER (WHERE ars.screening_status = 'included') AS final_included,
               COUNT(*) FILTER (WHERE ars.screening_status = 'excluded') AS final_excluded,
               COUNT(*) FILTER (WHERE ars.screening_status = 'pending') AS final_pending,
               COUNT(*) FILTER (WHERE ars.screening_status IS NULL
                                   OR ars.screening_status NOT IN ('included', 'excluded', 'pending'))
                   AS final_none,
               COUNT(*) FILTER (WHERE d.is_duplicate IS TRUE) AS duplicates
        {_from_sql()}
    """


def _activity_sql() -> str:
    """Who voted in each slot at each stage, and who wrote decisions (slot 0), with their first
    date: one row per kind, stage, slot and key, over the rows of the file."""
    parts = [f"""
        SELECT 'vote' AS kind, '{stage}' AS stage, {s} AS slot, {a}.reviewer_{s}_by AS by,
               MIN({a}.reviewer_{s}_decided_at) AS first_at, COUNT(*) AS n
        {_from_sql()} AND {a}.reviewer_{s}_status IS NOT NULL
        GROUP BY {a}.reviewer_{s}_by""" for stage, a in _STAGE_ALIAS.items() for s in (1, 2)]
    parts += [f"""
        SELECT 'final' AS kind, '{stage}' AS stage, 0 AS slot, {by} AS by, MIN({at}) AS first_at,
               COUNT(*) AS n
        {_from_sql()} AND {by} IS NOT NULL
        GROUP BY {by}""" for stage, by, at in ((STAGE_TITLE_ABSTRACT, "ars.screened_by", "ars.screened_at"),
                                              (STAGE_FULL_TEXT, "ft.final_by", "ft.final_at"))]
    return " UNION ALL ".join(parts)


def _rows_sql() -> str:
    ft_votes = ", ".join(f"ft.reviewer_{s}_{c} AS ft_reviewer_{s}_{c}"
                         for s in (1, 2) for c in ("status", "reason", "decided_at"))
    return f"""
        SELECT d.id, d.doi, d.pmid, d.title, d.year, d.source, d.is_duplicate, d.canonical_id,
               ars.reviewer_1_status, ars.reviewer_1_reason, ars.reviewer_1_decided_at,
               ars.reviewer_2_status, ars.reviewer_2_reason, ars.reviewer_2_decided_at,
               ars.screening_status, ars.screening_reason, ars.screening_notes,
               ars.screened_at, ars.screened_by,
               ars.prior_screening_status, ars.prior_screening_reason,
               {ft_votes},
               ft.final_status AS ft_final_status, ft.final_reason AS ft_final_reason,
               ft.final_notes AS ft_final_notes, ft.final_by AS ft_final_by,
               ft.final_at AS ft_final_at,
               {_audit_recorded_sql('ars')} AS audit,
               {_suggested_recorded_sql('ars')} AS suggested
        {_from_sql()}
        ORDER BY d.id
    """


def history_rows(events: Iterable[dict], slot_label: dict[int, str], final_label: dict[str, str]) -> Iterator[dict]:
    """The journal as the History sheet writes it, the reviewers under the labels of the other
    sheets: a vote's by its seat, any other event's by its author. A seat's own code, which would
    name a reviewer, is left out. PURE."""
    for e in events:
        stage = e["stage"]
        seat = VOTE_STAGES.get(stage)
        moved = stage != SEAT
        yield {"date": _when(e["at"]), "ID": (article_ref(e["document_id"]) if e["document_id"] is not None
                                                else f"{e['n']} records" if e.get("n") else ""),
               "what": HISTORY_WHAT.get(stage, stage), "from": _text(e["from_status"]) if moved else "",
               "to": _text(e["to_status"]) if moved else ("taken" if e["to_status"] else "released"),
               "reason": _text(e["reason"]) if moved else f"reviewer {_text(e['reason'])}", "notes": _text(e["notes"]),
               "reviewer": slot_label.get(seat, "") if seat else final_label.get(str(e["actor"] or ""), ""),
               "how": HISTORY_HOW.get(e["via"] or "", _text(e["via"]))}


#: The decisions written by the thousand in one statement: one line of the History sheet each,
#: with how many records it wrote (the Decisions sheet names them).
_IN_BULK = ("bulk", "bulk_undo", "stop", "scope", "scope_undo")


def _journal(conn, scenario_id: str) -> list[dict]:
    """The journal in order, the bulk writes gathered. A full text supplied is no decision, and
    the name of its file could name a reviewer: left out of a file made for a public deposit."""
    params = {"sid": scenario_id, "bulk": list(_IN_BULK)}
    single = [dict(r) for r in conn.execute(text(events_sql(
        f"e.stage <> '{TEXT_SUPPLIED}' AND (e.via IS NULL OR e.via <> ALL (:bulk))", "ORDER BY e.id")), params).mappings()]
    gathered = [dict(r) for r in conn.execute(text("""
        SELECT MIN(id) AS id, NULL AS document_id, at, stage, from_status, to_status, reason, NULL AS notes,
               via, actor, COUNT(*) AS n
        FROM screening_event WHERE scenario_id = :sid AND via = ANY(:bulk)
        GROUP BY at, stage, from_status, to_status, reason, via, actor
    """), params).mappings()]
    return sorted(collapse(single) + gathered, key=lambda e: e["id"])


def _refuse_while_blind(conn, scenario_id: str, request: Request | None) -> None:
    """403: the file holds both reviewers' votes. A reviewer reads it once nothing is left to
    vote on or arbitrate among the records voted on; the owner, who arbitrates, at any time."""
    if caller_owns(caller_of(request), scenario_id) or held_seat(conn, scenario_id, actor_of(request)) is None:
        return
    still_open = conn.execute(text(f"""
        SELECT EXISTS (SELECT 1 FROM article_scenarios ars WHERE ars.scenario_id = :sid
                       AND ({OPEN_PAIR_SQL} OR (ars.reviewer_1_status IS NULL) <> (ars.reviewer_2_status IS NULL)))
            OR EXISTS (SELECT 1 FROM fulltext_screening ft WHERE ft.scenario_id = :sid
                       AND ft.reviewer_1_status IS DISTINCT FROM ft.reviewer_2_status AND ft.final_status IS NULL)
    """), {"sid": scenario_id}).scalar()
    if still_open:
        raise HTTPException(status_code=403, detail=say(
            "This file holds both reviewers' votes: you can read it once every record you both screen is "
            "decided. The review's owner can export it now.",
            "Ce fichier contient les votes des deux relecteurs : vous pourrez le lire quand chaque article "
            "que vous triez à deux sera décidé. Le propriétaire de la revue peut l'exporter dès maintenant."))


def _may_name_reviewers(request: Request | None, scenario_id: str) -> bool:
    """Names are for the scenario's owner or the master key; never a read-only key (the public
    demo tour's), which may open a scenario it does not work on."""
    caller = caller_of(request)
    if caller.kind == "master":
        return True
    return not caller.read_only and caller_owns(caller, scenario_id)


def screening_decisions_export(scenario_id: str, fmt: str, reviewers: str,
                               request: Request | None = None) -> Response:
    fmt, reviewers = (fmt or "csv").lower(), (reviewers or "codes").lower()
    if fmt not in DECISION_FORMATS:
        raise HTTPException(status_code=400, detail=f"format must be one of {', '.join(DECISION_FORMATS)}")
    if reviewers not in REVIEWER_MODES:
        raise HTTPException(status_code=400, detail=f"reviewers must be one of {', '.join(REVIEWER_MODES)}")
    scenario = _get_user_scenario_or_404(scenario_id)
    if reviewers == "names" and not _may_name_reviewers(request, scenario_id):
        raise HTTPException(status_code=403, detail=("Reviewer names are for the scenario's owner "
                                                     "or the master key; reviewers=codes is the "
                                                     "file for a public deposit."))
    threshold = _get_scenario_threshold(scenario_id)
    provenance = threshold_provenance(scenario_id)
    audit_size = _audit_sample_size(scenario_id)
    params = {"sid": scenario_id}
    conn = open_snapshot()
    try:
        _refuse_while_blind(conn, scenario_id, request)
        counts = {k: int(v or 0) for k, v in
                  dict(conn.execute(text(_counts_sql()), params).mappings().first() or {}).items()}
        activity = [dict(r) for r in conn.execute(text(_activity_sql()), params).mappings()]
        registry = {int(r["reviewer_index"]): r for r in conn.execute(text(
            "SELECT reviewer_index, reviewer_code, registered_at FROM scenario_reviewer "
            "WHERE scenario_id = :sid"), params).mappings()}
        pairs, ft_pairs = kappa_pairs(conn, scenario_id), fulltext_pairs(conn, scenario_id)
        votes = [a for a in activity if a["kind"] == "vote"]
        finals = [a for a in activity if a["kind"] == "final"]
        # The authors the journal alone still names: a decision another replaced since. Read for
        # both formats, so that a reviewer has one number in the two files.
        known = {str(a["by"]) for a in finals}
        finals += [{"kind": "final", "stage": STAGE_TITLE_ABSTRACT, "slot": 0, "by": r[0], "first_at": r[1], "n": 0}
                   for r in conn.execute(text(
                       "SELECT actor, MIN(at) FROM screening_event WHERE scenario_id = :sid AND actor IS NOT NULL "
                       "AND stage <> ALL (:votes) GROUP BY actor"), {**params, "votes": list(VOTE_STAGES)})
                   if str(r[0]) not in known]
        journal = _journal(conn, scenario_id) if fmt == "xlsx" else []
        order, final_of = code_reviewers(votes, finals,
                                         {s: r["registered_at"] for s, r in registry.items()})
        names: dict[str, str] = {}
        slot_keys: dict[int, list[str]] = {}
        if reviewers == "names":
            for v in sorted(votes, key=lambda a: (_utc_naive(a["first_at"]) is None, _utc_naive(a["first_at"]) or datetime.min)):
                if v["by"] and str(v["by"]) not in slot_keys.get(int(v["slot"]), []):
                    slot_keys.setdefault(int(v["slot"]), []).append(str(v["by"]))
            keys = sorted({str(a["by"]) for a in votes + finals if a["by"] and a["by"] != MASTER_ACTOR})
            names = {str(r[0]): str(r[1] or "") for r in conn.execute(text(
                "SELECT id, name FROM api_users WHERE id = ANY(:ids)"), {"ids": keys})} if keys else {}
        labels = reviewer_labels(order, reviewers, slot_keys=slot_keys, names=names,
                                 codes={s: r["reviewer_code"] for s, r in registry.items()})
        slot_label = {int(i.split(":", 1)[1]): labels[i] for i in order if i.startswith("slot:")}
        final_label = {by: labels[ident] for by, ident in final_of.items()}
        # What each reviewer did, for the About sheet: votes at each stage, decisions written.
        done: dict[str, dict[str, int]] = {i: {"votes": 0, "ft_votes": 0, "finals": 0} for i in order}
        for a in votes:
            done[f"slot:{int(a['slot'])}"]["ft_votes" if a["stage"] == STAGE_FULL_TEXT else "votes"] += int(a["n"] or 0)
        for a in finals:
            done[final_of[str(a["by"])]]["finals"] += int(a["n"] or 0)
        who = [{"label": labels[i], **done[i]} for i in order]
        meta = {"scenario": scenario.get("name") or scenario_id, "scenario_id": scenario_id,
                "query": scenario.get("query"), "threshold": threshold,
                "threshold_chosen": provenance.get("threshold_chosen"),
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        agreement = agreement_rows(pairs, audit_size, ft_pairs)
        about = about_rows(meta, counts, who, reviewers)
    except BaseException:
        conn.close()
        raise

    def records() -> Iterator[dict]:
        try:
            result = conn.execute(text(_rows_sql()), params,
                                  execution_options={"stream_results": True,
                                                     "max_row_buffer": EXPORT_FETCH_ROWS})
            for part in result.mappings().partitions(EXPORT_FETCH_ROWS):
                for r in part:
                    yield record_of(dict(r), slot_label, final_label)
        finally:
            _close(conn)

    n = counts.get("records", 0)
    name = str(scenario.get("name") or scenario_id)
    suffix = "screening-decisions" + ("-named" if reviewers == "names" else "")
    headers = {"Content-Disposition": f'attachment; filename="{_slug(name)}_{suffix}_{n}.{fmt}"',
               "X-Article-Count": str(n)}
    if fmt == "xlsx":
        voters = list(slot_label.items())
        return send_spooled_xlsx(lambda out: write_decisions_xlsx(out, records(), voters, agreement, about,
                                                                        history_rows(journal, slot_label,
                                                                                     final_label)),
                                 headers, lambda: _close(conn))
    return StreamingResponse((part.encode("utf-8") for part in iter_decisions_csv(records())),
                             media_type=_CONTENT_TYPES["csv"], headers=headers,
                             background=BackgroundTask(_close, conn))


def _close(conn) -> None:
    try:
        conn.close()                                          # rolls the read back
    except Exception as e:                                    # noqa: BLE001 - nothing was written
        logger.debug(f"screening decisions export close: {e}")


@app.get("/user-scenarios/{scenario_id}/screening-decisions/export")
def export_screening_decisions(
    scenario_id: str,
    format: str = Query("csv"),
    reviewers: str = Query("codes"),
    request: Request = None,
) -> Response:
    """Each reviewer's screening decisions for one scenario, side by side, at each stage (title
    and abstract, full text), as csv or xlsx (sheets Decisions, Votes, Agreement, History, About): every
    double-blind vote, every decision and who made it, and Cohen's kappa as the app computes
    it. Reviewers are coded "Reviewer 1", "Reviewer 2"... unless `reviewers=names` (the owner
    or the master key). No abstracts. A reviewer who holds a seat reads it once no pair is open."""
    return screening_decisions_export(scenario_id, format, reviewers, request)
