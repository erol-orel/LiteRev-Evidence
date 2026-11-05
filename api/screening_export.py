"""Each reviewer's screening decisions, side by side: the file a review deposits (CSV, XLSX).

A registered protocol promises to deposit, on publication, "each reviewer's decisions at each
screening stage, with reasons for exclusion and the final decision". The corpus exports carry
the final decision of each record only (`screening_status`, api/exports.py). This export
carries, for every record of a scenario that bears a reviewer's decision
(`reviewer_decision_sql`: a decision by hand, a double-blind vote, an arbitration):

- each double-blind vote (api/double_blind.py): its decision, reason and date, and the stratum
  the queue served the record under (the relevant subset, a model suggestion, the audit
  sample), or `outside_queue` for a record no reviewer voted on;
- the review's final decision, its reason and notes, who wrote it (`screened_by`, WP-39) and
  when, and the decision a corpus narrowing replaced (`prior_screening_*`, api/subsets.py);
- Cohen's kappa per stratum and over every pair, by the app's own functions (`kappa_pairs`,
  `kappa_strata`, `_kappa_stats`), read in the same snapshot as the rows.

Reviewers are coded "Reviewer 1", "Reviewer 2"... (`reviewers=codes`, the default), numbered
by their first recorded decision: the file is meant for a public deposit, so no name, email,
reviewer code or key leaves in it. `reviewers=names` writes the display names instead, for the
scenario's owner or the master key. No abstract is ever written (publisher rights).

Set-based: two aggregate statements (the counts, each reviewer's activity) and the pairs of the
kappa, then the rows over a server-side cursor, all in ONE snapshot; only the links that bear a
decision are read, through the scenario's primary key, so a scenario of 100 000 links costs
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

from .core import MASTER_ACTOR, app, caller_of, caller_owns, logger
from .double_blind import (AUDIT_SAMPLE_DEFAULT, _audit_recorded_sql, _audit_sample_size,
                           _kappa_stats, _suggested_recorded_sql, kappa_pairs, kappa_strata,
                           kappa_stratum)
from .exports import (_CONTENT_TYPES, EXPORT_CHUNK_CHARS, EXPORT_FETCH_ROWS, _formula_safe,
                      _slug, open_snapshot, send_spooled_xlsx, xlsx_cell)
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404,
                             reviewer_decision_sql, threshold_provenance)

DECISION_FORMATS = ("csv", "xlsx")
REVIEWER_MODES = ("codes", "names")

#: The stratum of a record in the file, from the kappa's own (`kappa_stratum`); a record no
#: reviewer voted on was decided outside the double-blind queue.
STRATUM_NAMES = {"relevant": "relevant", "suggested": "suggested", "audit_sample": "audit"}
OUTSIDE_QUEUE = "outside_queue"

#: The columns, in a stable order: a deposited file is read by scripts.
RECORD_COLUMNS = ("id", "doi", "pmid", "title", "year", "source", "duplicate_of", "stratum")
VOTE_COLUMNS = ("reviewer", "decision", "reason", "date")
FINAL_COLUMNS = ("conflict", "final_decision", "final_reason", "final_notes", "decided_by",
                 "decided_on", "prior_decision", "prior_reason")
#: The CSV: one row per vote (the "Votes" sheet), the record and its final decision on each;
#: a record without a vote has one row, its vote columns empty.
CSV_COLUMNS = RECORD_COLUMNS + VOTE_COLUMNS + FINAL_COLUMNS
VOTES_SHEET_COLUMNS = ("id", "reviewer", "decision", "reason", "date", "stratum")
AGREEMENT_COLUMNS = ("stratum", "n_pairs", "kappa", "observed_agreement", "expected_agreement",
                     "conflicts", "both_included", "both_excluded", "both_pending",
                     "interpretation", "covers")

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
    "overall": "Every pair of votes, all strata together.",
}

_XLSX_WIDTHS = {"title": 60, "doi": 26, "reason": 40, "final_reason": 40, "final_notes": 40,
                "prior_reason": 40, "date": 20, "decided_on": 20, "covers": 90, "item": 28,
                "value": 110, "reviewer": 18, "decided_by": 18}


# ── Who is a reviewer ────────────────────────────────────────────────────────
# A double-blind vote sits in one of two slots, each held by a reviewer code
# (`scenario_reviewer`), with the key that cast it (`reviewer_N_by`); a final decision names
# only its key (`screened_by`). A slot is one reviewer, whatever key voted in it: the app
# defines the double blind by the code. A key that voted in exactly one slot is that slot's
# reviewer when it writes a final decision (reviewer 1's arbitration is reviewer 1's); any
# other key is a reviewer of its own (an arbitrator, a decision by hand, an import). A key
# that voted in both slots (two codes on one key) cannot say which of the two decided: its
# final decisions are a reviewer of their own.

def _naive(at: datetime | None) -> datetime | None:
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
        at = _naive(at)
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


def record_of(r: dict, slot_label: dict[int, str], final_label: dict[str, str]) -> dict:
    """One record of the file from its link row `r`: its fields, its votes (one per slot that
    voted, in the reviewers' order) and its final decision. PURE."""
    votes_by_slot = {slot: r[f"reviewer_{slot}_status"] for slot in (1, 2)}
    voted = {s: st for s, st in votes_by_slot.items() if st is not None}
    stratum = STRATUM_NAMES[kappa_stratum(r)] if voted else OUTSIDE_QUEUE
    record = {
        "id": r["id"], "doi": _text(r.get("doi")), "pmid": _text(r.get("pmid")),
        "title": _text(r.get("title")), "year": r.get("year") if r.get("year") is not None else "",
        "source": _text(r.get("source")),
        "duplicate_of": (r.get("canonical_id") if r.get("canonical_id") is not None else "unknown")
                        if r.get("is_duplicate") else "",
        "stratum": stratum,
    }
    votes = [{"slot": s, "reviewer": slot_label.get(s, ""), "decision": st,
              "reason": _text(r.get(f"reviewer_{s}_reason")), "date": _when(r.get(f"reviewer_{s}_decided_at"))}
             for s, st in voted.items()]
    order = list(slot_label)
    votes.sort(key=lambda v: order.index(v["slot"]) if v["slot"] in order else v["slot"])
    by = r.get("screened_by")
    final = {
        "conflict": "yes" if len(voted) == 2 and voted[1] != voted[2] else "no",
        "final_decision": _text(r.get("screening_status")),
        "final_reason": _text(r.get("screening_reason")),
        "final_notes": _text(r.get("screening_notes")),
        "decided_by": final_label.get(str(by), "") if by else "",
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


def agreement_rows(pairs: list, audit_size: int) -> list[dict]:
    """The kappa of each stratum and over every pair, by the app's functions (`kappa_strata`,
    `_kappa_stats`) on the pairs `kappa_pairs` read: the figures of the Double-blind panel."""
    strata = kappa_strata(pairs, audit_size)
    out = []
    for name, s in [*strata.items(), ("overall", _kappa_stats(pairs))]:
        agree = s.get("agreements") or {}
        out.append({
            "stratum": STRATUM_NAMES.get(name, name), "n_pairs": s["n_evaluated"],
            "kappa": s["kappa"], "observed_agreement": s.get("po_observed"),
            "expected_agreement": s.get("pe_expected"), "conflicts": s["conflicts"],
            "both_included": agree.get("included", 0), "both_excluded": agree.get("excluded", 0),
            "both_pending": agree.get("pending", 0),
            "interpretation": BAND_LABELS.get(s["interpretation_code"], s["interpretation_code"]),
            "covers": STRATUM_COVERS[name].format(n=audit_size or AUDIT_SAMPLE_DEFAULT),
        })
    return out


#: What each column means, for the About sheet: a deposited file has to read on its own.
COLUMN_MEANINGS = (
    ("id", "LiteRev's record identifier: the same value as the id column of the corpus exports."),
    ("doi, pmid, title, year", "The record's bibliographic fields, as stored. No abstract is "
                               "included (publisher rights)."),
    ("source", "The database the record was first retrieved from. The other databases that also "
               "returned it are not stored per record (the PRISMA counts give them per database)."),
    ("duplicate_of", "Empty for a unique record; for a record later found to duplicate another, "
                     "the id of the record kept. A duplicate's decisions stay on it, and may have "
                     "been copied to the record kept, which then shows them too."),
    ("stratum", "How the double-blind queue served the record: relevant (the review's relevant "
                "subset), suggested (below the threshold, suggested by the model learned from the "
                "decisions), audit (random audit sample below the threshold), outside_queue (no "
                "double-blind vote: decided by hand, by an import or by a corpus narrowing)."),
    ("Reviewer N: decision, reason, date", "Decisions sheet: one group per double-blind reviewer, "
                                           "their vote on the record."),
    ("reviewer, decision, reason, date", "Votes sheet and CSV: one row per vote. decision is "
                                         "included, excluded or pending (undecided, a maybe); "
                                         "date is when the vote was cast or last changed."),
    ("conflict", "yes when the two reviewers' votes differ (the app's definition, as in its "
                 "conflicts panel), even once arbitrated; no otherwise."),
    ("final_decision", "The review's decision: included, excluded, pending (awaiting a vote or "
                       "an arbitration), or empty (none yet)."),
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
        ("File", "LiteRev: each reviewer's screening decisions"),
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
        ("Abstracts", "Not included (publisher rights)."),
        ("Free text", "Reasons and notes are as the reviewers wrote them: read them before a "
                      "public deposit."),
        ("Records", counts.get("records", 0)),
        ("Records with a double-blind vote", counts.get("voted", 0)),
        ("Votes", counts.get("votes", 0)),
        ("Records with both votes (pairs)", counts.get("pairs", 0)),
        ("Conflicts (pairs whose votes differ)", counts.get("conflicts", 0)),
        ("Records decided outside the double-blind queue", counts.get("outside_queue", 0)),
        ("Final decisions: included", counts.get("final_included", 0)),
        ("Final decisions: excluded", counts.get("final_excluded", 0)),
        ("Final decisions: pending", counts.get("final_pending", 0)),
        ("Final decisions: none yet", counts.get("final_none", 0)),
        ("Duplicates among the records", counts.get("duplicates", 0)),
    ]
    for rv in reviewers:
        parts = []
        if rv.get("votes"):
            parts.append(f"double-blind reviewer, {rv['votes']} votes")
        if rv.get("finals"):
            parts.append(f"wrote {rv['finals']} final decisions (agreements, arbitrations, "
                         f"decisions by hand or imports)")
        rows.append((rv["label"], "; ".join(parts)))
    rows.append(("Sheets", "Decisions: one row per record, each reviewer's vote side by side, "
                           "then the final decision. Votes: one row per vote. Agreement: Cohen's "
                           "kappa per stratum and over every pair, as the app computes it. The "
                           "CSV holds the Votes rows with the record and its final decision on "
                           "each row, a record without a vote on one row."))
    rows.append(("Agreement", "Cohen's kappa over the records both reviewers voted on, three "
                              "categories (included, excluded, pending), per stratum as the "
                              "Double-blind panel shows it; bands of Landis and Koch."))
    rows.append(("Records exported", "Every record of the scenario that bears a decision: a "
                                     "double-blind vote, an arbitration, or a final decision "
                                     "included or excluded. A record still pending with no vote "
                                     "is not exported."))
    rows.extend((f"Column: {name}", meaning) for name, meaning in COLUMN_MEANINGS)
    return rows


# ── Writing the workbook ─────────────────────────────────────────────────────

def _cell(ws, value: Any) -> Any:
    """A cell of the workbook: an empty value is an empty cell, not an empty string."""
    return None if value is None or value == "" else xlsx_cell(ws, value)


def write_decisions_xlsx(out, records: Iterable[dict], voters: list[tuple[int, str]],
                         agreement: list[dict], about: list[tuple[str, Any]]) -> int:
    """The workbook: Decisions, Votes, Agreement, About, written in openpyxl's write-only mode
    (each row goes to its sheet's temporary file as it comes). `voters`: (slot, label) of each
    double-blind reviewer, in the reviewers' order. Returns the number of records. PURE but for
    the temporary files."""
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    wb = Workbook(write_only=True)
    sheets = {name: wb.create_sheet(name) for name in ("Decisions", "Votes", "Agreement", "About")}
    decisions_header = (list(RECORD_COLUMNS)
                        + [f"{label}: {c}" for _, label in voters for c in ("decision", "reason", "date")]
                        + list(FINAL_COLUMNS))
    headers = {"Decisions": decisions_header, "Votes": list(VOTES_SHEET_COLUMNS),
               "Agreement": list(AGREEMENT_COLUMNS), "About": ["item", "value"]}
    for name, ws in sheets.items():
        for i, col in enumerate(headers[name], 1):
            key = col.rsplit(": ", 1)[-1]
            ws.column_dimensions[get_column_letter(i)].width = _XLSX_WIDTHS.get(key, 14)
        ws.freeze_panes = "A2"
        ws.append(headers[name])
    dec, votes = sheets["Decisions"], sheets["Votes"]
    n = n_votes = 0
    for rec in records:
        by_slot = {v["slot"]: v for v in rec["votes"]}
        row = [rec["record"][c] for c in RECORD_COLUMNS]
        for slot, _ in voters:
            v = by_slot.get(slot) or {}
            row += [v.get("decision", ""), v.get("reason", ""), v.get("date", "")]
        row += [rec["final"][c] for c in FINAL_COLUMNS]
        dec.append([_cell(dec, x) for x in row])
        for v in rec["votes"]:
            vr = {**v, "id": rec["record"]["id"], "stratum": rec["record"]["stratum"]}
            votes.append([_cell(votes, vr[c]) for c in VOTES_SHEET_COLUMNS])
            n_votes += 1
        n += 1
    dec.auto_filter.ref = f"A1:{get_column_letter(len(decisions_header))}{n + 1}"
    votes.auto_filter.ref = f"A1:{get_column_letter(len(VOTES_SHEET_COLUMNS))}{n_votes + 1}"
    for a in agreement:
        sheets["Agreement"].append([_cell(sheets["Agreement"], a[c]) for c in AGREEMENT_COLUMNS])
    for item, value in about:
        sheets["About"].append([_cell(sheets["About"], item), _cell(sheets["About"], value)])
    wb.save(out)
    return n


# ── Reading the scenario, in one snapshot ────────────────────────────────────

def _counts_sql() -> str:
    decided = reviewer_decision_sql("ars")
    return f"""
        SELECT COUNT(*) AS records,
               COUNT(*) FILTER (WHERE ars.reviewer_1_status IS NOT NULL
                                   OR ars.reviewer_2_status IS NOT NULL) AS voted,
               COUNT(ars.reviewer_1_status) + COUNT(ars.reviewer_2_status) AS votes,
               COUNT(*) FILTER (WHERE ars.reviewer_1_status IS NOT NULL
                                  AND ars.reviewer_2_status IS NOT NULL) AS pairs,
               COUNT(*) FILTER (WHERE ars.reviewer_1_status <> ars.reviewer_2_status) AS conflicts,
               COUNT(*) FILTER (WHERE ars.reviewer_1_status IS NULL
                                  AND ars.reviewer_2_status IS NULL) AS outside_queue,
               COUNT(*) FILTER (WHERE ars.screening_status = 'included') AS final_included,
               COUNT(*) FILTER (WHERE ars.screening_status = 'excluded') AS final_excluded,
               COUNT(*) FILTER (WHERE ars.screening_status = 'pending') AS final_pending,
               COUNT(*) FILTER (WHERE ars.screening_status IS NULL
                                   OR ars.screening_status NOT IN ('included', 'excluded', 'pending'))
                   AS final_none,
               COUNT(*) FILTER (WHERE d.is_duplicate IS TRUE) AS duplicates
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND {decided}
    """


def _activity_sql() -> str:
    """Who voted in each slot and who wrote final decisions, with their first date: one row
    per slot and key (slot 0 for the final decisions)."""
    decided = reviewer_decision_sql("ars")
    votes = " UNION ALL ".join(f"""
        SELECT {s} AS slot, ars.reviewer_{s}_by AS by, MIN(ars.reviewer_{s}_decided_at) AS first_at,
               COUNT(*) AS n
        FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND ars.reviewer_{s}_status IS NOT NULL
        GROUP BY ars.reviewer_{s}_by""" for s in (1, 2))
    return f"""{votes}
        UNION ALL
        SELECT 0 AS slot, ars.screened_by AS by, MIN(ars.screened_at) AS first_at, COUNT(*) AS n
        FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND {decided} AND ars.screened_by IS NOT NULL
        GROUP BY ars.screened_by
    """


def _rows_sql() -> str:
    return f"""
        SELECT d.id, d.doi, d.pmid, d.title, d.year, d.source, d.is_duplicate, d.canonical_id,
               ars.reviewer_1_status, ars.reviewer_1_reason, ars.reviewer_1_decided_at,
               ars.reviewer_2_status, ars.reviewer_2_reason, ars.reviewer_2_decided_at,
               ars.screening_status, ars.screening_reason, ars.screening_notes,
               ars.screened_at, ars.screened_by,
               ars.prior_screening_status, ars.prior_screening_reason,
               {_audit_recorded_sql('ars')} AS audit,
               {_suggested_recorded_sql('ars')} AS suggested
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND {reviewer_decision_sql('ars')}
        ORDER BY d.id
    """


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
        counts = {k: int(v or 0) for k, v in
                  dict(conn.execute(text(_counts_sql()), params).mappings().first() or {}).items()}
        activity = [dict(r) for r in conn.execute(text(_activity_sql()), params).mappings()]
        registry = {int(r["reviewer_index"]): r for r in conn.execute(text(
            "SELECT reviewer_index, reviewer_code, registered_at FROM scenario_reviewer "
            "WHERE scenario_id = :sid"), params).mappings()}
        pairs = kappa_pairs(conn, scenario_id)
        votes = [a for a in activity if a["slot"] in (1, 2)]
        finals = [a for a in activity if a["slot"] == 0]
        order, final_of = code_reviewers(votes, finals,
                                         {s: r["registered_at"] for s, r in registry.items()})
        names: dict[str, str] = {}
        slot_keys: dict[int, list[str]] = {}
        if reviewers == "names":
            for v in sorted(votes, key=lambda a: (_naive(a["first_at"]) is None, _naive(a["first_at"]) or datetime.min)):
                if v["by"]:
                    slot_keys.setdefault(int(v["slot"]), []).append(str(v["by"]))
            keys = sorted({str(a["by"]) for a in activity if a["by"] and a["by"] != MASTER_ACTOR})
            names = {str(r[0]): str(r[1] or "") for r in conn.execute(text(
                "SELECT id, name FROM api_users WHERE id = ANY(:ids)"), {"ids": keys})} if keys else {}
        labels = reviewer_labels(order, reviewers, slot_keys=slot_keys, names=names,
                                 codes={s: r["reviewer_code"] for s, r in registry.items()})
        slot_label = {int(i.split(":", 1)[1]): labels[i] for i in order if i.startswith("slot:")}
        final_label = {by: labels[ident] for by, ident in final_of.items()}
        # What each reviewer did, for the About sheet: votes (a slot's) and final decisions.
        done: dict[str, dict[str, int]] = {i: {"votes": 0, "finals": 0} for i in order}
        for a in votes:
            done[f"slot:{int(a['slot'])}"]["votes"] += int(a["n"] or 0)
        for a in finals:
            done[final_of[str(a["by"])]]["finals"] += int(a["n"] or 0)
        who = [{"label": labels[i], **done[i]} for i in order]
        meta = {"scenario": scenario.get("name") or scenario_id, "scenario_id": scenario_id,
                "query": scenario.get("query"), "threshold": threshold,
                "threshold_chosen": provenance.get("threshold_chosen"),
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        agreement = agreement_rows(pairs, audit_size)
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
        voters = [(s, label) for s, label in slot_label.items()]
        return send_spooled_xlsx(lambda out: write_decisions_xlsx(out, records(), voters, agreement, about),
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
    """Each reviewer's screening decisions for one scenario, side by side, as csv or xlsx
    (sheets Decisions, Votes, Agreement, About): every double-blind vote, every final decision
    and who made it, and Cohen's kappa as the app computes it. Reviewers are coded "Reviewer 1",
    "Reviewer 2"... unless `reviewers=names` (the owner or the master key). No abstracts."""
    return screening_decisions_export(scenario_id, format, reviewers, request)
