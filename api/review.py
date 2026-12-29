"""PRISMA flow, screening progress, PICO per article and in bulk.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import text

from .core import (actor_name_sql, actor_of, app, caller_of, caller_owns, coded, engine, logger, require_api_key,
                   say)
from .scenario_store import (_get_scenario_rerank_threshold, _get_scenario_threshold,
                             _get_user_scenario_or_404, decision_origin, has_abstract_sql, has_fulltext_chunk_sql,
                             above_threshold_sql, not_duplicate_sql, relevant_gate_sql,
                             relevant_gate_tail_sql,
                             screening_by_threshold_at, screening_status_sql, to_screen_sql,
                             undecided_sql)
from .search import _load_prisma_identification, _reconcile_prisma_identification, _sum_prisma_rounds
from .search_history import with_reported_sources
from .bulk_screening import LEARNED_STOP
from .double_blind import _write_ars_screening, refuse_a_single_decision
from .fulltext_stage import fulltext_prisma
from .enrichment import pico_confidence_sql, pico_done_sql, weak_pico_sql

# Taille maximale d'UNE page de /pico-bulk (borne mémoire, pas une troncature cachée :
# la réponse porte `total`, `returned`, `truncated` et `next_offset`).
PICO_BULK_MAX_PAGE = int(os.getenv("PICO_BULK_MAX_PAGE", "5000") or 5000)

#: The criteria of a bulk rule (api/bulk_screening.BULK_REASONS) that a machine decides: the
#: detected language, the study design read from the reading card, concepts a model extracted.
#: PRISMA 2020 reports what such a rule removes as "marked ineligible by automation tools";
#: the other criteria (no abstract, the period, no full text held) are other reasons.
AUTOMATION_RULE_CRITERIA = ("language_other", "language_unknown", "eligibility_language",
                            "eligibility_design", "concept")

#: The sources that are trial registers: PRISMA 2020 counts them apart from the databases.
PRISMA_REGISTERS = frozenset({"clinicaltrials"})


#: Excluded by a bulk rule before screening. A batch that ENDED a screening on the learned
#: ranking (api/screening_stop.py) is no such rule: its records went through the screening.
#: Never NULL. Reads `:sid`.
_BY_RULE = ("(ars.screening_batch_id IS NOT NULL AND ars.screening_batch_id NOT IN ("
            "SELECT sb.id FROM screening_bulk_action sb WHERE sb.scenario_id = :sid"
            f" AND jsonb_exists(sb.criteria -> 'criteria', '{LEARNED_STOP}')))")


#: Excluded at title and abstract because it is another record of the review: PRISMA counts it
#: with the duplicates removed, not with the records a reviewer excluded.
_CONFIRMED_DUPLICATE = (
    f"{screening_status_sql('d', 'ars')} = 'excluded' AND ars.screening_reason IS NOT DISTINCT FROM 'duplicate'"
    " AND ars.screening_batch_id IS NULL AND NOT EXISTS (SELECT 1 FROM fulltext_screening ft WHERE"
    " ft.scenario_id = ars.scenario_id AND ft.document_id = ars.document_id AND ft.final_status = 'excluded')")


def screening_complete_rule(unique: int, above: int, to_screen: int, by_threshold: bool) -> bool:
    """THE rule for "the title and abstract screening is complete", read by PRISMA, by
    `/screening-progress`, and by the review's step (frontend/src/lib/stepStates.ts,
    `screeningState`, on the same counts of `/counts`): records above the threshold exist, and
    either none of them is left in the queue (`to_screen_sql`), or a reviewer declared that
    the threshold IS the screening. PURE.

    PRISMA used to test `pending == 0`, which the records below the threshold, in no queue,
    kept false for ever: the step said done while PRISMA said "awaiting a decision" for
    thousands of records no one would ever be shown; `/screening-progress` tested every record
    judged, a third rule."""
    return unique > 0 and above > 0 and (to_screen == 0 or bool(by_threshold))


def _title_abstract_flow(*, unique: int, above: int, below: int, no_abstract: int, included: int,
                         excluded: int, by_rule: int, rule_above: int, rule_below: int,
                         by_rule_reasons: list[dict[str, Any]], to_screen: int, kept_above: int,
                         below_undecided: int, unscored_undecided: int, no_abs_undecided: int,
                         complete: bool, by_threshold: bool, stopped: int = 0) -> dict[str, Any]:
    """The title and abstract stage of PRISMA 2020, from the counts of the PRISMA route. PURE.

    Every record that passed the search is in exactly one place, so the diagram closes:

      records entering screening (`unique`)
        = removed before screening by a bulk rule (automation tools, other reasons)
        + records screened, and
      records screened = retained + excluded + not yet screened, where

      - retained: included by a reviewer, plus, when the threshold was declared the
        screening, the records above it that the relevance gate keeps without a decision;
      - excluded: by a reviewer (with reasons), and, once the screening is complete (the
        owner's decision of 25 December 2026), by the automation tool: the records below the
        similarity threshold no one screened, those the rerank threshold leaves out of a
        screening by the threshold, and the records without an abstract no one
        decided, whose queue is apart and optional (they are reported as such, not as judged on their title). At any time, those
        the reviewer left out by stopping on the learned ranking (`stopped`,
        api/screening_stop.py), an automation tool too;
      - not yet screened, while the screening is under way: the queue above the threshold,
        the records below it, those without an abstract; and at any time the records without
        a similarity score yet, which no tool has judged.
    """
    rule_auto = min(by_rule, sum(int(r.get("articles") or 0) for r in by_rule_reasons if r.get("automation")))
    rule_other = by_rule - rule_auto
    rule_no_abs = max(0, by_rule - rule_above - rule_below)
    by_reviewer = max(0, excluded - by_rule - stopped)
    kept = kept_above if by_threshold else 0
    below_rerank = max(0, to_screen - kept_above) if by_threshold else 0
    awaiting = 0 if (complete or by_threshold) else to_screen
    tool_similarity = below_undecided if complete else 0
    no_abs_left_out = no_abs_undecided if complete else 0
    below_not_yet = 0 if complete else below_undecided
    no_abs_not_yet = 0 if complete else no_abs_undecided
    excluded_total = by_reviewer + tool_similarity + below_rerank + no_abs_left_out + stopped
    not_yet = awaiting + below_not_yet + no_abs_not_yet + unscored_undecided
    return {
        "complete": complete,
        "basis": "threshold" if by_threshold else "queue_finished" if complete else None,
        "records_entering": unique,
        "removed_by_rule": by_rule,
        "removed_by_automation_rules": rule_auto,
        "removed_by_other_rules": rule_other,
        "removed_by_rule_reasons": by_rule_reasons,
        "records_screened": max(0, unique - by_rule),
        "above_threshold": max(0, above - rule_above),
        "below_threshold": max(0, below - rule_below),
        "no_abstract": max(0, no_abstract - rule_no_abs),
        "retained": included + kept,
        "included_by_reviewer": included,
        "kept_by_threshold": kept,
        "excluded": excluded_total,
        "excluded_by_reviewer": by_reviewer,
        "excluded_by_automation_tool": tool_similarity,
        "excluded_below_rerank": below_rerank,
        "excluded_by_learned_ranking": stopped,
        "no_abstract_not_screened": no_abs_left_out,
        "not_yet_screened": not_yet,
        "awaiting_in_queue": awaiting,
        "below_threshold_not_yet_screened": below_not_yet,
        "no_abstract_not_yet_screened": no_abs_not_yet,
        "not_scored": unscored_undecided,
    }


def _embedding_model() -> str | None:
    """The embedding model in force (llm_usage, EMBEDDING_MODEL), or None when unreadable."""
    try:
        import llm_usage
        return str(llm_usage.model_for(llm_usage.EMBEDDING_ROLE)) or None
    except Exception as _e:                                  # noqa: BLE001 - a label, never fatal
        logger.warning(f"prisma embedding model: {_e}")
        return None


def _automation_provenance(scenario_id: str, threshold: float, rerank_threshold: float,
                           declared_at: str | None, complete: bool) -> dict[str, Any]:
    """What PRISMA says of the automation tool behind the exclusions below the threshold: the
    similarity method and its model, the threshold, whether a person chose it, when and who
    (`similarity_threshold_set_by`), and when and by whom it was declared the screening.
    A name or a date not recorded is None, never guessed. Never raises."""
    from .scenario_store import threshold_chosen_sql         # with its neighbours' rule
    model = _embedding_model()
    out: dict[str, Any] = {
        "tool": "similarity",
        "method": f"cosine similarity of embeddings ({model})" if model else "cosine similarity of embeddings",
        "model": model, "threshold": threshold, "rerank_threshold": rerank_threshold,
        "threshold_chosen": False, "threshold_set_at": None, "threshold_set_by": None,
        "declared_at": declared_at, "declared_by": None,
        # Since when the tool's verdict counts as an exclusion: the declaration, or the queue
        # finished (no date is recorded for that, the figures are read now).
        "applies": complete,
    }
    try:
        with engine.connect() as conn:
            row = conn.execute(text(f"""
                SELECT {threshold_chosen_sql('ss')} AS chosen, ss.similarity_threshold_set_at AS set_at,
                       {actor_name_sql('ss.similarity_threshold_set_by')} AS set_by,
                       {actor_name_sql('ss.screening_by_threshold_by')} AS declared_by
                FROM scenario_settings ss WHERE ss.scenario_id = :sid
            """), {"sid": scenario_id}).mappings().first()
        if row:
            out.update(threshold_chosen=bool(row["chosen"]),
                       threshold_set_at=row["set_at"].isoformat() if row["set_at"] else None,
                       threshold_set_by=row["set_by"], declared_by=row["declared_by"])
    except Exception as _e:                                  # noqa: BLE001 - a detail of the diagram
        logger.warning(f"prisma threshold provenance {scenario_id}: {_e}")
    return out


def _eligibility_flow(ft: dict[str, Any] | None, retained: int) -> dict[str, Any]:
    """The full-text part of PRISMA 2020. PURE.

    Before any full-text decision (`ft` None, api/fulltext_stage.fulltext_prisma) there is no
    eligibility stage to report, and none is drawn: the payload says so and carries no number
    (it used to report the relevance gate as "reports assessed for eligibility").

    Once the stage has a decision, the reports sought are the records retained at title and
    abstract; "full text not available" (`no_full_text`) is a report not retrieved, never an
    exclusion; the reports assessed are those decided otherwise; the rest awaits, including
    the records retained without entering the stage yet. sought = not retrieved + assessed +
    awaiting, and assessed = excluded + included. A one-reviewer stage (lot 3) only has to
    feed its decisions to `fulltext_prisma`."""
    if not ft:
        return {"fulltext_stage": False, "eligibility_assessed": False}
    reasons = [r for r in (ft.get("excluded_by_reason") or []) if isinstance(r, dict)]
    not_retrieved = sum(int(r.get("articles") or 0) for r in reasons if r.get("reason") == "no_full_text")
    excluded = max(0, int(ft.get("excluded") or 0) - not_retrieved)
    included = int(ft.get("included") or 0)
    sought = max(int(retained or 0), not_retrieved + excluded + included)
    return {
        "fulltext_stage": True,
        "eligibility_assessed": True,
        "reports_sought": sought,
        "reports_not_retrieved": not_retrieved,
        "fulltext_assessed": excluded + included,
        "fulltext_excluded": excluded,
        "fulltext_included": included,
        "fulltext_awaiting": max(0, sought - not_retrieved - excluded - included),
        "fulltext_in_stage": int(ft.get("assessed") or 0),
        "fulltext_conflicts_open": int(ft.get("conflicts_open") or 0),
        "fulltext_excluded_by_reason": [r for r in reasons if r.get("reason") != "no_full_text"],
    }


# ── Le screening, le PICO et le PRISMA d'un scénario ──────────────────────────

@app.get("/user-scenarios/{scenario_id}/screening-progress")
def get_user_scenario_screening_progress(scenario_id: str) -> dict[str, Any]:
    """Progression du screening PRISMA pour un scénario utilisateur."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        stats = conn.execute(text(f"""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN d.is_duplicate = TRUE THEN 1 ELSE 0 END) AS duplicates,
                -- included/excluded/pending comptés sur le sous-ensemble NON dupliqué
                -- (même base que `unique = total - duplicates`), sinon un doublon
                -- marqué inclus/exclu faisait dépasser 100 % / rendait `pending` négatif.
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND {screening_status_sql('d', 'ars')} = 'included' THEN 1 ELSE 0 END) AS included,
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND {screening_status_sql('d', 'ars')} = 'excluded' THEN 1 ELSE 0 END) AS excluded,
                -- `pending` est `unique - screened`, plus bas : une colonne qui le recomptait
                -- ici n'était pas lue (audit A4-30).
                -- What the one "complete" rule reads (`screening_complete_rule`).
                COUNT(*) FILTER (WHERE {not_duplicate_sql('d')} AND {above_threshold_sql('d', 'ars', ':thr')}) AS above,
                COUNT(*) FILTER (WHERE {not_duplicate_sql('d')} AND {to_screen_sql('d', 'ars', ':thr')}) AS to_screen
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid
        """), {"sid": scenario_id, "thr": _get_scenario_threshold(scenario_id)}).mappings().first()
    total = int(stats["total"] or 0)
    duplicates = int(stats["duplicates"] or 0)
    unique = total - duplicates
    included = int(stats["included"] or 0)
    excluded = int(stats["excluded"] or 0)
    screened = included + excluded
    pct = round(screened / unique * 100, 1) if unique > 0 else 0
    by_threshold = unique > 0 and screening_by_threshold_at(scenario_id) is not None
    complete = screening_complete_rule(unique, int(stats["above"] or 0), int(stats["to_screen"] or 0),
                                       by_threshold)
    return {
        "scenario_id": scenario_id,
        "total_in_db": total,
        "total": total,
        "duplicates": duplicates,
        "unique_articles": unique,
        "screened": screened,
        "included": included,
        "excluded": excluded,
        "awaiting": unique - screened,
        "pending": unique - screened,
        "progress_pct": pct,
        # Complete by the one rule PRISMA and the step read (`screening_complete_rule`): the
        # queue above the threshold finished, or the threshold declared the screening.
        "screening_complete": complete,
        "screening_by_threshold": by_threshold,
    }


@app.get("/user-scenarios/{scenario_id}/pico-stats")
def get_user_scenario_pico_stats(scenario_id: str) -> dict[str, Any]:
    """Statistiques PICO pour un scénario utilisateur."""
    _get_user_scenario_or_404(scenario_id)
    # ── UNE définition de « structuré », et DEUX dénominateurs nommés ────────
    # Ce panneau répondait « 100 % » quand celui d'enrichissement, un onglet plus loin,
    # répondait « 98,5 % avec 3 articles à faire ». Deux raisons, cumulées :
    #   - son numérateur comptait tout `pico_json`, y compris les extractions de faible
    #     confiance que le lot d'enrichissement va REPRENDRE (donc pas faites) ;
    #   - son dénominateur était le corpus entier (640 articles) et non le sous-ensemble
    #     pertinent (201), qui est ce que le brief lit réellement.
    # Le chiffre de tête porte désormais sur le sous-ensemble pertinent, avec le même
    # prédicat que l'enrichissement, et celui du corpus est à côté, nommé. Les prédicats
    # sont ceux de l'enrichissement, à deux valeurs : un PICO à confiance absente ou non
    # chiffrée disparaissait des deux comptes, et une valeur comme "high" faisait un 500
    # (audit A4-29).
    _weak = weak_pico_sql("d")
    _done = pico_done_sql("d")
    _gate = relevant_gate_sql("d", "ars", ":thr")
    _thr = _get_scenario_threshold(scenario_id)
    with engine.connect() as conn:
        counts = conn.execute(text(f"""
            SELECT
                COUNT(*) AS corpus_total,
                COUNT(*) FILTER (WHERE {_done}) AS corpus_with_pico,
                COUNT(*) FILTER (WHERE {_gate}) AS total,
                COUNT(*) FILTER (WHERE {_gate} AND {_done}) AS with_pico,
                COUNT(*) FILTER (WHERE {_gate} AND NOT ({_done})) AS without_pico,
                COUNT(*) FILTER (WHERE {_gate} AND d.pico_json IS NOT NULL AND {_weak})
                    AS weak_pico,
                ROUND(AVG({pico_confidence_sql('d')})
                    FILTER (WHERE {_gate} AND d.pico_json IS NOT NULL)::numeric, 2)
                    AS avg_confidence
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
        """), {"sid": scenario_id, "thr": _thr}).mappings().fetchone()
        designs = conn.execute(text("""
            SELECT
                COALESCE(d.pico_json->>'study_design', 'Non extrait') AS design,
                COUNT(*) AS n
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND d.pico_json IS NOT NULL
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
            GROUP BY 1 ORDER BY 2 DESC
        """), {"sid": scenario_id}).mappings().fetchall()
    total = int(counts["total"] or 0) if counts else 0
    with_pico = int(counts["with_pico"] or 0) if counts else 0
    corpus_total = int(counts["corpus_total"] or 0) if counts else 0
    corpus_with = int(counts["corpus_with_pico"] or 0) if counts else 0
    return {
        "scenario_id": scenario_id,
        # Le sous-ensemble PERTINENT : ce que le brief, les extractions et les exports
        # lisent. C'est de lui qu'on parle quand on demande « combien est structuré ».
        "total": total,
        "with_pico": with_pico,
        "without_pico": int(counts["without_pico"] or 0) if counts else 0,
        "weak_pico": int(counts["weak_pico"] or 0) if counts else 0,
        "coverage_pct": round((with_pico / total * 100) if total > 0 else 0, 1),
        # Le corpus entier, à côté, pour que les deux chiffres soient lisibles ensemble
        # au lieu de s'opposer d'un onglet à l'autre.
        "corpus_total": corpus_total,
        "corpus_with_pico": corpus_with,
        "corpus_coverage_pct": round((corpus_with / corpus_total * 100) if corpus_total > 0 else 0, 1),
        "threshold": _thr,
        "counts_weak_as_done": False,
        "avg_confidence": float(counts["avg_confidence"]) if counts and counts["avg_confidence"] else None,
        "study_design_distribution": [{"design": d["design"], "count": d["n"]} for d in designs],
    }


@app.get("/user-scenarios/{scenario_id}/prisma")
def get_user_scenario_prisma(
    scenario_id: str,
    threshold: float = Query(None),
) -> dict[str, Any]:
    """Flow PRISMA modernisé pour un scénario utilisateur.

    Retourne 4 étapes : identification → pré-screening IA → curation manuelle → synthèse.
    Le seuil de similarité sémantique sépare sélection automatique et borderline.
    """
    row = _get_user_scenario_or_404(scenario_id)

    # Seuil effectif : le paramètre, sinon le seuil EN VIGUEUR du scénario, par la lecture
    # commune (un seuil jamais choisi vaut le seuil de départ, pas un 0.45 recopié ici).
    eff_threshold = threshold if threshold is not None else _get_scenario_threshold(scenario_id)
    # Le second seuil de la porte de pertinence (score du cross-encoder). Il façonne
    # l'ensemble de preuves exactement comme le premier, mais n'était servi nulle part.
    rerank_threshold = float(_get_scenario_rerank_threshold(scenario_id) or 0.0)

    with engine.connect() as conn:
        stats = conn.execute(text(f"""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN d.source = 'pubmed'   THEN 1 ELSE 0 END) AS pubmed,
                SUM(CASE WHEN d.source = 'pmc'      THEN 1 ELSE 0 END) AS pmc,
                SUM(CASE WHEN d.source = 'openalex' THEN 1 ELSE 0 END) AS openalex,
                SUM(CASE WHEN d.source = 'europepmc' THEN 1 ELSE 0 END) AS europepmc,
                SUM(CASE WHEN d.source = 'crossref' THEN 1 ELSE 0 END) AS crossref,
                SUM(CASE WHEN d.source = 'preprint' THEN 1 ELSE 0 END) AS preprint,
                SUM(CASE WHEN d.source = 'medrxiv'  THEN 1 ELSE 0 END) AS medrxiv,
                SUM(CASE WHEN d.source = 'biorxiv'  THEN 1 ELSE 0 END) AS biorxiv,
                SUM(CASE WHEN d.source = 'semantic_scholar' THEN 1 ELSE 0 END) AS semantic_scholar,
                SUM(CASE WHEN d.source = 'doaj'     THEN 1 ELSE 0 END) AS doaj,
                SUM(CASE WHEN d.source = 'clinicaltrials' THEN 1 ELSE 0 END) AS clinicaltrials,
                SUM(CASE WHEN d.source = 'core'     THEN 1 ELSE 0 END) AS core,
                SUM(CASE WHEN d.source = 'arxiv'    THEN 1 ELSE 0 END) AS arxiv,
                SUM(CASE WHEN d.source = 'openaire' THEN 1 ELSE 0 END) AS openaire,
                SUM(CASE WHEN d.source = 'db_cache' THEN 1 ELSE 0 END) AS db_cache,
                SUM(CASE WHEN d.is_duplicate = TRUE THEN 1 ELSE 0 END) AS duplicates,
                -- Étapes POST-identification (screening/éligibilité/preuves) comptées
                -- sur le sous-ensemble NON dupliqué - cohérent avec toutes les autres
                -- surfaces "pertinentes" (evidence-brief, RAG, cartes). L'identification
                -- ci-dessus (total/by_source/duplicates) reste sur le corpus ENTIER.
                -- semantic split at effective threshold, over the records that HAVE an
                -- abstract: a record without one is never pre-selected by its score (it
                -- only reads the title) and has its own line, screened by title by hand.
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND COALESCE(ars.similarity_score, 0) >= :thr AND {has_abstract_sql('d')} THEN 1 ELSE 0 END) AS above_threshold,
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND COALESCE(ars.similarity_score, 0) <  :thr AND {has_abstract_sql('d')} THEN 1 ELSE 0 END) AS below_threshold,
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND NOT {has_abstract_sql('d')} THEN 1 ELSE 0 END) AS no_abstract,
                -- manual curation
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND {screening_status_sql('d', 'ars')} = 'included' THEN 1 ELSE 0 END) AS manually_included,
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND {screening_status_sql('d', 'ars')} = 'excluded' THEN 1 ELSE 0 END) AS manually_excluded,
                -- Of them, excluded by a bulk rule (no abstract, a language: api/bulk_screening.py),
                -- PRISMA's records excluded before screening: no reviewer judged them.
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND {screening_status_sql('d', 'ars')} = 'excluded'
                           AND {_BY_RULE} THEN 1 ELSE 0 END) AS excluded_by_rule,
                -- Left out when the reviewer stopped on the learned ranking: screened, by a tool.
                COUNT(*) FILTER (WHERE {not_duplicate_sql('d')} AND {screening_status_sql('d', 'ars')} = 'excluded'
                                   AND ars.screening_batch_id IS NOT NULL AND NOT {_BY_RULE}) AS excluded_by_stop,
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND ({screening_status_sql('d', 'ars')} IS NULL OR {screening_status_sql('d', 'ars')} = 'pending')
                         THEN 1 ELSE 0 END) AS pending,
                -- The undecided records, by where they are: in the screening queue (above the
                -- threshold, with an abstract: `to_screen_sql`), and of those the ones the
                -- relevance gate keeps (the rerank threshold too); below the threshold, in no
                -- queue; without an abstract, in a queue apart. PRISMA reports each apart.
                COUNT(*) FILTER (WHERE {not_duplicate_sql('d')} AND {to_screen_sql('d', 'ars', ':thr')}) AS to_screen,
                COUNT(*) FILTER (WHERE {to_screen_sql('d', 'ars', ':thr')}
                                   AND {relevant_gate_sql('d', 'ars', ':thr')}) AS kept_above,
                COUNT(*) FILTER (WHERE {not_duplicate_sql('d')} AND {undecided_sql('d', 'ars')}
                                   AND ars.similarity_score < :thr AND {has_abstract_sql('d')}) AS below_undecided,
                COUNT(*) FILTER (WHERE {not_duplicate_sql('d')} AND {undecided_sql('d', 'ars')}
                                   AND ars.similarity_score IS NULL AND {has_abstract_sql('d')}) AS unscored_undecided,
                COUNT(*) FILTER (WHERE {not_duplicate_sql('d')} AND {undecided_sql('d', 'ars')}
                                   AND NOT {has_abstract_sql('d')}) AS no_abstract_undecided,
                -- The records a bulk rule excluded, by where the threshold put them: PRISMA
                -- counts them as removed before screening, out of the records screened.
                COUNT(*) FILTER (WHERE {not_duplicate_sql('d')} AND {screening_status_sql('d', 'ars')} = 'excluded'
                                   AND {_BY_RULE}
                                   AND {above_threshold_sql('d', 'ars', ':thr')}) AS rule_above,
                COUNT(*) FILTER (WHERE {not_duplicate_sql('d')} AND {screening_status_sql('d', 'ars')} = 'excluded'
                                   AND {_BY_RULE}
                                   AND NOT {above_threshold_sql('d', 'ars', ':thr')} IS TRUE
                                   AND {has_abstract_sql('d')}) AS rule_below,
                -- manually included but not pre-selected (below threshold, or no abstract)
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND {screening_status_sql('d', 'ars')} = 'included'
                           AND (COALESCE(ars.similarity_score, 0) < :thr OR NOT {has_abstract_sql('d')}) THEN 1 ELSE 0 END) AS manually_rescued,
                -- manually excluded although pre-selected (veto)
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND {screening_status_sql('d', 'ars')} = 'excluded'
                           AND COALESCE(ars.similarity_score, 0) >= :thr AND {has_abstract_sql('d')} THEN 1 ELSE 0 END) AS manually_vetoed,
                -- full text - RESTREINT à l'ensemble de preuves (≥ seuil OU inclus
                -- manuellement, hors exclus), pas au corpus entier : sinon le "X of Y"
                -- du PRISMA pouvait dépasser Y (le fameux "5 of 4").
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
                           AND {has_fulltext_chunk_sql('d')}
                           AND {relevant_gate_tail_sql('d', 'ars', ':thr')}
                  THEN 1 ELSE 0 END) AS with_fulltext,
                -- embeddings : MÊME sous-ensemble non dupliqué que les étapes
                -- post-identification ci-dessus. Sans le filtre, la carte PRISMA pouvait
                -- annoncer plus d'articles « embeddés (recherchables) » que d'articles
                -- passés au screening, et contredire /counts sur la même quantité.
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND EXISTS (
                    SELECT 1 FROM document_chunk c
                    WHERE c.document_id = d.id AND c.embedding IS NOT NULL
                ) THEN 1 ELSE 0 END) AS embedded,
                -- L'ENSEMBLE DE PREUVES, par la porte partagée. Il était calculé par
                -- arithmétique sur `above_threshold`, qui ne connaît que la similarité :
                -- poser un seuil de rerank faisait tomber /counts.relevant et l'onglet
                -- Corpus, pendant que l'étape 4 du PRISMA continuait d'afficher le
                -- chiffre d'avant comme « ensemble de preuves final ». Deux nombres, deux
                -- onglets voisins, la même question.
                COUNT(*) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}) AS relevant_total
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND NOT ({_CONFIRMED_DUPLICATE})
        """), {"sid": scenario_id, "thr": eff_threshold}).mappings().first()
        # Removed as duplicates, on their own count: no reviewer excluded them on the criteria.
        confirmed_dups = int(conn.execute(text(f"""
            SELECT COUNT(*) FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')} AND {_CONFIRMED_DUPLICATE}
        """), {"sid": scenario_id}).scalar() or 0)

    total           = int(stats["total"] or 0)
    duplicates      = int(stats["duplicates"] or 0)
    unique          = max(0, total - duplicates)   # après retrait des doublons
    above           = int(stats["above_threshold"] or 0)
    below           = int(stats["below_threshold"] or 0)
    no_abstract     = int(stats["no_abstract"] or 0)    # gardées, à juger sur le titre
    man_included    = int(stats["manually_included"] or 0)
    man_excluded    = int(stats["manually_excluded"] or 0)
    by_rule         = int(stats["excluded_by_rule"] or 0)    # of man_excluded, by a bulk rule
    pending         = int(stats["pending"] or 0)
    man_rescued     = int(stats["manually_rescued"] or 0)   # below threshold but manually included
    man_vetoed      = int(stats["manually_vetoed"] or 0)    # above threshold but manually excluded
    with_fulltext   = int(stats["with_fulltext"] or 0)
    embedded        = int(stats["embedded"] or 0)

    # ── The full-text stage (api/fulltext_stage.py), once it has a vote ────────
    # Its exclusions are written on the link as the review's decision, so the counters
    # above read them as title-and-abstract exclusions. They were inclusions there: they
    # are counted back as such, and reported under `eligibility` with their reasons. Before
    # the stage's first vote, `_ft` is None and nothing here changes.
    _ft = fulltext_prisma(scenario_id, eff_threshold)
    if _ft:
        _moved = int(_ft.get("excluded_on_link") or 0)
        _moved_rescued = int(_ft.get("excluded_on_link_rescued") or 0)
        man_included += _moved
        man_excluded = max(0, man_excluded - _moved)
        man_vetoed = max(0, man_vetoed - (_moved - _moved_rescued))
        _ta_rescued = man_rescued + _moved_rescued
    else:
        _ta_rescued = man_rescued

    # ── Pourquoi les exclus ont été exclus ───────────────────────────────────
    # `manually_excluded` est un total, et un total ne s'écrit pas dans une section
    # Méthodes. Depuis qu'un relecteur peut restreindre la portée d'un coup (par cluster
    # ou par concept), l'essentiel des exclusions peut venir d'UNE décision de périmètre :
    # sans le motif, un lecteur du PRISMA voit 1 240 articles écartés sans savoir que
    # c'est une seule règle, ni laquelle.
    #
    # C'est un DÉTAIL en plus des chiffres du PRISMA : si sa requête échoue (colonne
    # absente sur un déploiement ancien), le détail disparaît et le reste du diagramme
    # s'affiche. Faire tomber tout l'onglet PRISMA pour une ligne d'explication serait
    # échanger l'essentiel contre l'accessoire.
    excluded_by_reason: list[dict[str, Any]] = []
    # The full-text exclusions have their own reasons, under `eligibility`.
    _not_fulltext = ("""
                      AND NOT EXISTS (SELECT 1 FROM fulltext_screening ft
                                      WHERE ft.scenario_id = ars.scenario_id
                                        AND ft.document_id = ars.document_id
                                        AND ft.final_status = 'excluded')""" if _ft else "")
    try:
        with engine.connect() as conn:
            # Les douze motifs les plus fréquents, et, dans la MÊME instruction, le total
            # et le nombre de motifs distincts : la liste s'arrêtait au douzième sans
            # ligne pour le reste, et ses chiffres sommaient moins que le total des
            # exclus affiché juste au-dessus.
            _reasons = conn.execute(text(f"""
                SELECT reason, n, SUM(n) OVER () AS total, COUNT(*) OVER () AS n_reasons
                FROM (
                    SELECT COALESCE(NULLIF(TRIM(ars.screening_reason), ''), '(sans motif)') AS reason,
                           COUNT(*) AS n
                    FROM article_scenarios ars
                    JOIN literature_document d ON d.id = ars.document_id
                    WHERE ars.scenario_id = :sid
                      AND d.is_duplicate IS NOT TRUE
                      AND {screening_status_sql('d', 'ars')} = 'excluded'{_not_fulltext}
                      AND ars.screening_batch_id IS NULL AND NOT ({_CONFIRMED_DUPLICATE})
                    GROUP BY 1
                ) r
                ORDER BY n DESC, reason LIMIT 12
            """), {"sid": scenario_id}).mappings().all()
        excluded_by_reason = [{"reason": r["reason"], "articles": int(r["n"])} for r in _reasons]
        if _reasons:
            _rest = int(_reasons[0]["total"] or 0) - sum(r["articles"] for r in excluded_by_reason)
            _rest_reasons = int(_reasons[0]["n_reasons"] or 0) - len(excluded_by_reason)
            if _rest > 0:
                # Une ligne « autres motifs » pour que la liste somme au total. `other`
                # et `reasons` laissent l'interface la dire dans sa langue.
                excluded_by_reason.append({
                    "reason": f"(autres motifs : {_rest_reasons})", "articles": _rest,
                    "other": True, "reasons": _rest_reasons})
    except Exception as _e_reasons:
        logger.warning(f"prisma exclusion reasons {scenario_id}: {_e_reasons}")

    # ── The records a bulk rule excluded: removed before screening ────────────
    # No reviewer judged them (api/bulk_screening.py): PRISMA 2020 counts them among the
    # records removed before screening, those a machine classified (a language detector, a
    # design read from the reading card, concepts a model extracted) as "marked ineligible by
    # automation tools", the others (no abstract, the period, no full text held) for other
    # reasons. By reason, with the rule's own words. A detail too: if it fails, every rule
    # exclusion is reported under other reasons, never lost.
    by_rule_reasons: list[dict[str, Any]] = []
    try:
        with engine.connect() as conn:
            _rule_rows = conn.execute(text(f"""
                SELECT COALESCE(NULLIF(TRIM(ars.screening_reason), ''), b.reason, '') AS reason,
                       COALESCE(jsonb_exists_any(b.criteria -> 'criteria',
                                                 CAST(:auto AS text[])), FALSE) AS automation,
                       COUNT(*) AS n
                FROM article_scenarios ars
                JOIN literature_document d ON d.id = ars.document_id
                LEFT JOIN screening_bulk_action b ON b.id = ars.screening_batch_id
                WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
                  AND {screening_status_sql('d', 'ars')} = 'excluded'
                  AND {_BY_RULE}
                GROUP BY 1, 2
                ORDER BY 3 DESC, 1
            """), {"sid": scenario_id, "auto": list(AUTOMATION_RULE_CRITERIA)}).mappings().all()
        by_rule_reasons = [{"reason": r["reason"], "articles": int(r["n"]), "automation": bool(r["automation"])}
                           for r in _rule_rows]
    except Exception as _e_rules:
        logger.warning(f"prisma rule exclusions {scenario_id}: {_e_rules}")

    # L'ensemble de preuves = le sous-ensemble pertinent, tel que la porte le définit,
    # et non une arithmétique sur un compteur qui ignore la moitié de la porte.
    evidence_total  = int(stats["relevant_total"] or 0)
    # Ce que le SECOND seuil (rerank) retire de l'ensemble de preuves, DÉDUIT des compteurs
    # qui passent déjà par la porte partagée plutôt que réécrit à la main : au-dessus du
    # seuil de similarité et non écartés, plus les repêchés sous le seuil, moins
    # l'ensemble de preuves. Nul sans seuil de rerank, par construction. Sans ce compte,
    # l'étape 2 et l'étape 4 se contredisaient dès qu'un seuil de rerank était posé.
    below_rerank    = max(0, above - man_vetoed + man_rescued - evidence_total)
    # ── « Screening terminé » veut dire qu'il ne reste rien à juger ───────────
    # Le test était « au moins une décision existe » : un relecteur excluait UN article
    # hors sujet sur 6 564 et la carte PRISMA affichait aussitôt « Screening terminé :
    # oui », l'étape 4 se titrait « ensemble de preuves final », et l'avertissement
    # disant que 6 563 articles restaient en attente disparaissait. Un partenaire lisant
    # le diagramme y voyait une revue achevée.
    screened        = man_included + man_excluded
    # A reviewer may declare that the threshold IS the screening (scenario_store,
    # `screening_by_threshold_at`): the records it keeps are the evidence set without a manual
    # decision, and the screening is then complete, by the threshold, not under way.
    by_threshold_at = screening_by_threshold_at(scenario_id)
    to_screen          = int(stats["to_screen"] or 0)
    kept_above         = int(stats["kept_above"] or 0)
    below_undecided    = int(stats["below_undecided"] or 0)
    unscored_undecided = int(stats["unscored_undecided"] or 0)
    no_abs_undecided   = int(stats["no_abstract_undecided"] or 0)
    # ONE rule for "the title and abstract screening is complete" (`screening_complete_rule`).
    screening_done  = screening_complete_rule(unique, above, to_screen, by_threshold_at is not None)
    screening_started = screened > 0
    title_abstract = _title_abstract_flow(
        unique=unique, above=above, below=below, no_abstract=no_abstract,
        included=man_included, excluded=man_excluded, by_rule=by_rule,
        rule_above=int(stats["rule_above"] or 0), rule_below=int(stats["rule_below"] or 0),
        by_rule_reasons=by_rule_reasons, to_screen=to_screen, kept_above=kept_above,
        below_undecided=below_undecided, unscored_undecided=unscored_undecided,
        no_abs_undecided=no_abs_undecided, complete=screening_done,
        stopped=int(stats["excluded_by_stop"] or 0),
        by_threshold=by_threshold_at is not None)
    title_abstract["automation"] = _automation_provenance(
        scenario_id, eff_threshold, rerank_threshold, by_threshold_at, screening_done)
    title_abstract["excluded_by_reason"] = excluded_by_reason
    retained = title_abstract["retained"]

    # ── Identification : chiffres de la RECHERCHE quand ils existent ─────────
    # Un populate/rebuild récent a stocké ce que chaque source a ramené, les doublons
    # (recoupements entre sources + lignes fusionnées) et les retraits pour d'autres
    # raisons (cf. _prisma_identification_figures). Sans eux (scénario antérieur), on
    # retombe sur le corpus, qui est DÉJÀ dédupliqué : ses « doublons » sont le flag
    # is_duplicate, posé par aucun runtime - d'où l'ancien « 0 » permanent, signalé
    # ici par figures_from="corpus" pour que l'interface le dise.
    # « Passés au screening » = le corpus tel qu'il est MAINTENANT, hors doublons - la
    # même référence que /counts et l'onglet Corpus. Les chiffres de la recherche sont
    # RÉCONCILIÉS avec lui (_reconcile_prisma_identification) : ce qui a été ajouté ou
    # retiré depuis la recherche apparaît sur sa propre ligne, et l'arithmétique
    # identifiés − doublons − retraits (+ ajoutés − retirés depuis) = screening tient
    # toujours. Avant : `total` (liens, doublons compris) affiché à côté de retraits
    # calculés pour un autre corpus → 3 623 − 731 − 401 ≠ 3 602.
    _figures = _load_prisma_identification(scenario_id)
    if _figures:
        _rec = _reconcile_prisma_identification(_figures, unique + confirmed_dups)
        # Les tours, et ce que la somme de tous les tours a écarté de chacun : une source
        # rejouée du cache qu'un tour plus ancien de la même requête avait déjà comptée
        # (audit A4-28). Chaque tour s'affiche entier à côté de la somme : sans ce détail,
        # la carte montrait des tours dont le total dépassait la somme, sans dire pourquoi.
        _rounds = [r for r in (_figures.get("rounds") or []) if isinstance(r, dict)]
        _summed = _sum_prisma_rounds(_rounds)
        _identification = {
            "total_records": int(_rec.get("records_identified") or 0),
            "by_source": {str(k): int(v or 0) for k, v in (_figures.get("records_by_source") or {}).items()},
            "duplicates_removed": int(_rec.get("duplicates_removed") or 0),
            "duplicate_records_across_sources": int(_figures.get("duplicate_records_across_sources") or 0),
            "duplicate_rows_in_database": int(_figures.get("duplicate_rows_in_database") or 0),
            "unique_records": int(_rec.get("unique_records") or 0),
            "removed_no_abstract": int(_rec.get("removed_no_abstract") or 0),
            "removed_preprints": int(_rec.get("removed_preprints") or 0),
            "removed_not_matching": int(_rec.get("removed_not_matching") or 0),
            # Out of the publication period, apart; absent from a search that did not tell it from
            # what does not match the strategy.
            **({"removed_out_of_period": int(_figures["removed_out_of_period"] or 0)}
               if _figures.get("removed_out_of_period") is not None else {}),
            "removed_other_reasons": int(_rec.get("removed_other_reasons") or 0),
            "removed_before_screening": int(_rec.get("removed_before_screening") or 0),
            # La recherche excluait-elle les préprints, et par quels moyens : la carte le
            # dit sur la ligne de l'exclusion. Faux pour une recherche antérieure.
            "preprints_excluded": bool(_figures.get("preprints_excluded")),
            "preprints_excluded_at_source": list(_figures.get("preprints_excluded_at_source") or []),
            "preprint_sources_not_searched": list(_figures.get("preprint_sources_not_searched") or []),
            "added_after_search": int(_rec.get("added_after_search") or 0),
            "removed_after_search": int(_rec.get("removed_after_search") or 0),
            "records_screened_at_search": int(_rec.get("records_screened_at_search") or 0),
            "records_screened": unique,
            # Dont sans résumé, gardées et à juger sur le titre : compté sur le corpus tel
            # qu'il est (un résumé comblé plus tard en sort de lui-même), comme `unique`.
            "kept_no_abstract": no_abstract,
            # Les facettes OU qu'aucune base n'a reçues, et la borne de la correspondance
            # locale quand elle a mordu : ce que la recherche a enregistré.
            "facets_skipped": [str(f) for f in (_figures.get("facets_skipped") or [])],
            "local_match_capped": bool(_figures.get("local_match_capped")),
            # Passés au screening sans que la recherche les apparie, chacun sur sa ligne :
            # le corpus d'avant une fédération incomplète (et les sources qui ont manqué),
            # puis les liens qu'un relecteur a jugés. Servis quand la recherche les a
            # enregistrés : une recherche antérieure ne disait rien de ce qu'elle gardait.
            **({"kept_previous_links": int(_rec.get("kept_previous_links") or 0),
                "kept_previous_failed_sources": [str(s) for s in
                                                 (_figures.get("kept_previous_failed_sources") or [])],
                "kept_reviewed_links": int(_rec.get("kept_reviewed_links") or 0),
                "kept_added_links": int(_rec.get("kept_added_links") or 0)}
               if _figures.get("kept_previous_links") is not None
               or _figures.get("kept_reviewed_links") is not None else {}),
            "embedded": embedded,
            "figures_from": "search_run",
            # « populate » = une recherche a interrogé les sources ; « rebuild » = la
            # requête a été rejouée sur la bibliothèque locale, sans interroger quoi que
            # ce soit. Le panneau appelait les deux une recherche.
            "method": str(_figures.get("method") or "populate"),
            "last_search": _figures.get("last_search") or None,
            "computed_at": _figures.get("computed_at"),
            # ── Les TOURS de recherche ────────────────────────────────────────
            # PRISMA demande les enregistrements identifiés par base sur TOUTE la revue.
            # `by_source` ci-dessus est le dernier tour, qui est ce que le tableau
            # affichait comme s'il était le total. `rounds` porte chaque recherche avec
            # sa date, et `*_all` leur somme exacte, depuis que les tours sont gardés.
            # Un scénario cherché avant n'a qu'un tour connu : sa somme vaudrait alors ce
            # dernier tour et serait fausse, donc elle n'est pas servie, et c'est le
            # PLANCHER qui l'est, nommé comme tel.
            "rounds": [{"computed_at": r.get("computed_at"),
                        "records_identified_databases": int(r.get("records_identified_databases") or 0),
                        "records_identified_library": int(r.get("records_identified_library") or 0),
                        "by_source": {str(k): int(v or 0)
                                      for k, v in (r.get("records_by_source") or {}).items()},
                        # Les sources que ce tour a rejouées depuis le cache, et, parmi
                        # elles, ce que la somme n'a pas recompté ({source: enregistrements}).
                        "replayed_sources": [str(s) for s in (r.get("replayed_sources") or [])],
                        "replayed_not_counted": _skipped}
                       for r, _skipped in zip(_rounds, _summed["replayed_not_counted_by_round"], strict=True)],
            "rounds_count": int(_figures.get("rounds_count") or 0),
            **({"by_source_all": {str(k): int(v or 0) for k, v
                                  in (_figures.get("records_by_source_all") or {}).items()},
                "records_identified_databases_all":
                    int(_figures.get("records_identified_databases_all") or 0),
                "records_identified_library_all":
                    int(_figures.get("records_identified_library_all") or 0),
                "records_replayed_not_counted": int(_summed["replayed_not_counted"])}
               if int(_figures.get("rounds_count") or 0) > 1 else {}),
            "records_identified_floor": _figures.get("records_identified_floor"),
            "federation_incomplete": bool(_figures.get("federation_incomplete")),
            "per_source_cap": _figures.get("per_source_cap"),
        }
        # ── Ce que la fédération a fait, QUAND la recherche l'a enregistré ────
        # Ces champs ne sont servis que si les chiffres STOCKÉS les portent. Les émettre
        # à zéro pour une recherche antérieure à leur existence remplaçait une inconnue
        # par une affirmation : la carte d'un scénario listant sept sources annonçait
        # « 0 sources interrogées », parce que le repli de l'interface ne s'enclenche que
        # sur une valeur absente, pas sur un zéro.
        if _figures.get("source_outcomes") is not None:
            _identification.update({
                "source_outcomes": {str(k): str(v) for k, v in
                                    (_figures.get("source_outcomes") or {}).items()},
                "sources_launched": int(_figures.get("sources_launched") or 0),
                "sources_searched": int(_figures.get("sources_searched") or 0),
                "sources_failed": list(_figures.get("sources_failed") or []),
                "sources_skipped": list(_figures.get("sources_skipped") or []),
                "sources_cut_off": list(_figures.get("sources_cut_off") or []),
                # Ce que la recherche a RÉELLEMENT fait de plus, et qu'elle a enregistré :
                # les sources passées en mots-clés et les mots-clés reçus, la raison de
                # chaque échec, le total vrai annoncé par chaque API et les sources dont
                # on a gardé moins que ce total. Écrits dans les chiffres stockés depuis
                # #326, ils n'étaient pas relus ici : la carte ne pouvait pas les afficher.
                "keyword_fallback_sources": list(_figures.get("keyword_fallback_sources") or []),
                "keyword_fallback_query": (str(_figures.get("keyword_fallback_query"))
                                           if _figures.get("keyword_fallback_query") else None),
                "keyword_fallback_queries": {str(k): str(v) for k, v in
                                             (_figures.get("keyword_fallback_queries") or {}).items() if v},
                "source_error_reasons": {str(k): str(v)[:200] for k, v in
                                         (_figures.get("source_error_reasons") or {}).items() if v},
                "source_totals": {str(k): int(v) for k, v in
                                  (_figures.get("source_totals") or {}).items()
                                  if isinstance(v, (int, float)) and not isinstance(v, bool)},
                "sources_capped": list(_figures.get("sources_capped") or []),
            })
        # Le mode de la recherche et ce qu'il a changé, source par source, quand la
        # recherche l'a enregistré (absents des recherches antérieures : rien n'est servi).
        if _figures.get("search_mode") is not None:
            _identification.update({
                "search_mode": str(_figures.get("search_mode") or "standard"),
                "source_caps": {str(k): int(v) for k, v in (_figures.get("source_caps") or {}).items()
                                if isinstance(v, (int, float)) and not isinstance(v, bool)},
                "title_abstract_sources": list(_figures.get("title_abstract_sources") or []),
                "unranked_sources": list(_figures.get("unranked_sources") or []),
                "split_queries": {str(k): [str(q) for q in (v or [])]
                                  for k, v in (_figures.get("split_queries") or {}).items() if v},
                # PubMed au-delà de 10 000 notices : lue par tranches d'années, et les
                # années seules encore au-delà. Vides pour une recherche antérieure.
                "year_slices": {str(k): [str(y) for y in (v or [])]
                                for k, v in (_figures.get("year_slices") or {}).items() if v},
                "year_slices_capped": {str(k): {str(y): int(n) for y, n in (v or {}).items()
                                                if isinstance(n, (int, float))}
                                       for k, v in (_figures.get("year_slices_capped") or {}).items()
                                       if isinstance(v, dict) and v},
                # Une source lue avec la stratégie générale parce que la variante du modèle
                # trouvait moins qu'elle (PubMed) : la carte le dit à côté du compte.
                "query_fallbacks": {str(k): dict(v) for k, v in
                                    (_figures.get("query_fallbacks") or {}).items() if isinstance(v, dict)},
            })
        # La séparation « bases interrogées / bibliothèque locale » : prise telle quelle
        # si elle est stockée, sinon DÉDUITE de la ligne `db_cache` que les anciennes
        # recherches portent déjà, au lieu d'afficher deux zéros à côté d'un tableau qui
        # compte 641 enregistrements de la bibliothèque.
        _by_src = {str(k): int(v or 0) for k, v in (_figures.get("records_by_source") or {}).items()}
        _lib = _figures.get("records_identified_library")
        if _lib is None:
            _lib = _by_src.get("db_cache", 0)
        _db = _figures.get("records_identified_databases")
        if _db is None:
            _db = max(0, sum(v for k, v in _by_src.items() if k != "db_cache"))
        if _lib or _db:
            _identification["records_identified_library"] = int(_lib)
            _identification["records_identified_databases"] = int(_db)
            # `by_source` ne doit pas compter la bibliothèque parmi les bases
            # interrogées : la ligne lui appartient en propre (PRISMA 2020, « autres
            # méthodes »).
            _identification["by_source"] = {k: v for k, v in _by_src.items() if k != "db_cache"}
    else:
        _identification = {
            "total_records": total + confirmed_dups,
            "by_source": {
                "pubmed":    int(stats["pubmed"] or 0),
                "pmc":       int(stats["pmc"] or 0),
                "openalex":  int(stats["openalex"] or 0),
                "europepmc": int(stats["europepmc"] or 0),
                "crossref":  int(stats["crossref"] or 0),
                "preprint":  int(stats["preprint"] or 0),
                "medrxiv":   int(stats["medrxiv"] or 0),
                "biorxiv":   int(stats["biorxiv"] or 0),
                "semantic_scholar": int(stats["semantic_scholar"] or 0),
                "doaj":      int(stats["doaj"] or 0),
                "clinicaltrials": int(stats["clinicaltrials"] or 0),
                "core":      int(stats["core"] or 0),
                "arxiv":     int(stats["arxiv"] or 0),
                "openaire":  int(stats["openaire"] or 0),
                "db_cache":  int(stats["db_cache"] or 0),
            },
            "duplicates_removed": duplicates,
            "unique_records": unique,
            "removed_no_abstract": 0,
            "removed_not_matching": 0,
            "removed_other_reasons": 0,
            "removed_before_screening": 0,
            "added_after_search": 0,
            "removed_after_search": 0,
            "records_screened_at_search": unique,
            "records_screened": unique,
            "kept_no_abstract": no_abstract,
            "embedded": embedded,
            "figures_from": "corpus",
        }

    # Registers apart from the databases (PRISMA 2020: "Databases (n =) Registers (n =)"):
    # ClinicalTrials.gov is a trial register, not a bibliographic database.
    _bs = {str(k): int(v or 0) for k, v in (_identification.get("by_source") or {}).items()}
    _identification["register_sources"] = sorted(k for k, v in _bs.items() if k in PRISMA_REGISTERS and v)
    _identification["records_from_registers"] = sum(v for k, v in _bs.items() if k in PRISMA_REGISTERS)
    _identification["records_from_databases"] = sum(v for k, v in _bs.items()
                                                     if k not in PRISMA_REGISTERS and k != "db_cache")
    # The publication period the search asked for: the records the search set aside
    # (`removed_not_matching`) may be outside it, and the diagram must not call them all
    # "not matching the query".
    from .sources import pubmed_year_bounds                  # lazy: a large module
    _lo, _hi = pubmed_year_bounds(row.get("filters"))
    _identification["period"] = {"year_min": _lo, "year_max": _hi} if (_lo or _hi) else None
    _identification = with_reported_sources(scenario_id, _identification, confirmed_dups)

    return {
        "scenario_id": scenario_id,
        "scenario_title": row["name"],
        "identification": _identification,
        "semantic_screening": {
            "threshold": eff_threshold,
            "above_threshold": above,
            "below_threshold": below,
            # Ni au-dessus ni en dessous : sans résumé, à juger sur le titre à la main.
            # above + below + no_abstract = passés au screening.
            "no_abstract": no_abstract,
            # The model in force, read from the configuration (llm_usage, EMBEDDING_MODEL),
            # never a name written here that a change of model would leave behind.
            "method": title_abstract["automation"]["method"],
            # 0 = pas de second seuil. Quand il est posé, `below_rerank_threshold` dit
            # combien d'articles au-dessus du seuil de similarité il retire.
            "rerank_threshold": rerank_threshold,
            "below_rerank_threshold": below_rerank,
        },
        "full_text": {
            # Numérateur ET dénominateur sur le MÊME ensemble (les preuves) : with_fulltext
            # est déjà restreint à l'ensemble de preuves, donc le % se rapporte à evidence_total
            # (auparavant : numérateur sous-ensemble / dénominateur corpus entier → trompeur).
            "with_fulltext": with_fulltext,
            "without_fulltext": max(0, evidence_total - with_fulltext),
            "pct": round(with_fulltext / evidence_total * 100, 1) if evidence_total > 0 else 0.0,
            "note": say("Full text through PMC / EuropePMC / Unpaywall / Semantic Scholar",
                        "Texte intégral via PMC / EuropePMC / Unpaywall / Semantic Scholar"),
        },
        "manual_curation": {
            "included": man_included,
            "excluded": man_excluded,
            # Of `excluded`, those a bulk rule excluded before screening (their reasons are
            # among `excluded_by_reason`): the rest were judged by a reviewer.
            "excluded_by_rule": by_rule,
            # The records a reviewer excluded (the bulk rules apart): `excluded_by_reason`
            # sums to it.
            "excluded_by_reviewer": title_abstract["excluded_by_reviewer"],
            "pending": pending,
            "screening_complete": screening_done,
            # Ce que « terminé » veut dire, en chiffres, pour que l'interface puisse
            # écrire « 2 jugés sur 1 102 » au lieu d'un oui ou d'un non.
            "screening_started": screening_started,
            "screened": screened,
            "to_screen": unique,
            # The screening declared done by the threshold, and since when (None: by hand).
            "screening_by_threshold": by_threshold_at is not None,
            "screening_by_threshold_at": by_threshold_at,
            "manually_rescued": _ta_rescued,
            "manually_vetoed": man_vetoed,
            # Le détail des motifs : sans lui, une restriction de portée appliquée en un
            # clic se lit comme mille décisions article par article.
            "excluded_by_reason": excluded_by_reason,
        },
        "evidence": {
            # = le sous-ensemble pertinent par la porte partagée, donc égal à
            # /counts.relevant, seuil de rerank compris.
            "total": evidence_total,
            # Compté par la MÊME porte que `total` : `above - man_vetoed` ignorait le seuil
            # de rerank, et la somme sélection auto + repêchés dépassait alors le total
            # qu'elle détaille. Ainsi, ai_auto_selected + manually_rescued = total, toujours.
            "ai_auto_selected": max(0, evidence_total - man_rescued),
            "manually_rescued": man_rescued,
            "with_fulltext": with_fulltext,
            "screening_complete": screening_done,
            "screening_started": screening_started,
            "screened": screened,
            "to_screen": unique,
        },
        # Keep legacy fields for backward compatibility
        "screening": {
            "records_screened": unique,   # après retrait des doublons (≠ total identifié)
            "records_excluded_title_abstract": man_excluded,
            "records_included_screening": man_included,
            "records_awaiting_screening": pending,
        },
        # The title and abstract stage as PRISMA 2020 reports it, and closes:
        # records_screened = retained + excluded + not_yet_screened (`_title_abstract_flow`).
        "title_abstract": title_abstract,
        "eligibility": _eligibility_flow(_ft, retained),
        "included": {
            # The studies included, read where the card and the export both read them. Before
            # any full-text decision, no eligibility stage happened: the box is the records
            # retained at title and abstract (`stage` "title_abstract"), never "studies
            # included". It was the relevance gate (`evidence.total`), which also counts the
            # records still in the queue, and the export and the card then disagreed once the
            # full-text stage had a vote. Once it has one, the studies it included.
            "total_included": int(_ft["included"]) if _ft else retained,
            "stage": "full_text" if _ft else "title_abstract",
            "retained_title_abstract": retained,
            **({"fulltext_awaiting": _eligibility_flow(_ft, retained)["fulltext_awaiting"]} if _ft else {}),
            "manually_included": man_included,
            "awaiting_assessment": title_abstract["not_yet_screened"],
            "screening_complete": screening_done,
            "screening_started": screening_started,
            "screened": screened,
            "to_screen": unique,
            "note": (say("Title and abstract screening by the relevance threshold: the records above it "
                         "are kept without a manual decision.",
                         "Sélection sur titre et résumé par le seuil de pertinence : les notices au-dessus "
                         "sont gardées sans décision manuelle.") if by_threshold_at is not None
                     else "" if screening_done
                     else say(f"Manual screening under way: {screened} judged out of {unique}.",
                              f"Screening manuel en cours : {screened} jugés sur {unique}.")),
        },
    }


# ─── The PRISMA 2020 flow diagram as a file: SVG, PNG, Word ──────────────────
# The PRISMA card drew the flow on screen and nothing else: a review going to a journal
# redrew it by hand from the numbers. The export draws it from the PRISMA route's own
# answer (`get_user_scenario_prisma`), so the file and the card can never disagree: every
# number in the file is a field of that answer, and the SVG names the field beside each
# number (`data-field`, `data-n`), which is what the tests check.
#
#   - SVG: written here, no library;
#   - PNG: the same layout drawn by matplotlib (its object API, no pyplot state), installed
#     on the server with prophet and pinned in constraints.txt. Where it is missing the
#     route answers 501 `png_unavailable`, and the Word file goes without the picture;
#   - Word: the picture, then a table of every box and line with its number, written as
#     the other Word exports are (api/extraction_report.py), without python-docx.

#: The formats of `GET /user-scenarios/{id}/prisma/export`.
PRISMA_EXPORT_FORMATS = ("svg", "png", "docx")

#: The names the card gives the sources (PrismaSection.tsx, SOURCE_LABELS_MAP).
_PRISMA_SOURCE_NAMES = {
    "pubmed": "PubMed", "pmc": "PMC", "openalex": "OpenAlex", "europepmc": "Europe PMC",
    "crossref": "Crossref", "medrxiv": "medRxiv", "biorxiv": "bioRxiv",
    "semantic_scholar": "Semantic Scholar", "doaj": "DOAJ", "clinicaltrials": "ClinicalTrials.gov",
    "core": "CORE", "arxiv": "arXiv", "openaire": "OpenAIRE", "preprint": "Preprints (Europe PMC)",
    "preprints": "Preprints (Europe PMC)", "biorxiv_medrxiv": "bioRxiv / medRxiv",
}

#: The words of the diagram, and the full-text exclusion reasons
#: (api/fulltext_stage.FULLTEXT_REASONS) as the card says them.
_PRISMA_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "title": "PRISMA 2020 flow diagram",
        "identification": "Identification", "screening": "Screening",
        "retrieval": "Retrieval", "eligibility": "Eligibility", "included_stage": "Included",
        "retained_stage": "Retained",
        "identified": "Records identified", "databases": "From the databases searched",
        "databases_only": "Databases", "registers": "Registers",
        "library": "From the local library (other methods)",
        "all_searches": "From the databases, over all {n} searches of the review",
        "all_searches_library": "From the local library, over all {n} searches of the review",
        "floor": "At least, over the searches before they were recorded",
        "removed": "Records removed before screening",
        "duplicates": "Duplicate records removed",
        "not_matching": "Not matching the search strategy (automation tool)",
        "out_of_period": "Outside the publication period {period} (automation tool)",
        "imported_databases": "Databases searched outside LiteRev",
        "imported_other": "Other methods (imported files)",
        "dup_confirmed": "Confirmed by a reviewer",
        "not_matching_period": "Outside the publication period ({period}) or not matching the search "
                               "strategy (automation tool)",
        "preprints": "Preprints removed",
        "no_abstract_removed": "Without an abstract",
        "other_reasons": "Removed for other reasons",
        "kept_previous": "Kept from the corpus before an incomplete search",
        "kept_reviewed": "Kept: links a reviewer judged",
        "kept_added": "Kept: papers added by hand",
        "added_after": "Added to the corpus since the search",
        "removed_after": "Removed from the corpus since the search",
        "rule_automation": "Marked ineligible by automation tools (bulk rules)",
        "rule_other": "Removed by a bulk rule for other reasons",
        "screened": "Records screened",
        "above": "Above the similarity threshold ({thr})",
        "below": "Below the similarity threshold",
        "no_abstract": "Without an abstract (in a queue apart)",
        "excluded": "Records excluded",
        "excluded_reviewer": "By a reviewer",
        "excluded_tool": "By an automation tool: similarity below {thr}, {method}; {who}",
        "excluded_rerank": "By an automation tool: rerank score below {thr}",
        "excluded_learned": "By an automation tool: ranking learned from the decisions, screening stopped",
        "no_abstract_out": "Without an abstract: not screened by a reviewer",
        "not_yet": "Not yet screened",
        "awaiting_queue": "In the screening queue (above the threshold)",
        "below_not_yet": "Below the similarity threshold: excluded by the tool once the queue is finished",
        "no_abstract_not_yet": "Without an abstract, to screen apart on the title",
        "not_scored": "Without a similarity score yet",
        "reason_other": "Other reasons ({n})", "no_reason": "(no reason given)",
        "not_assessed": "Full-text eligibility not yet assessed",
        "retained": "Records retained at title and abstract",
        "ret_reviewer": "Included by a reviewer",
        "ret_threshold": "Above the threshold, kept without a manual decision",
        "sought": "Reports sought for retrieval",
        "not_retrieved": "Reports not retrieved",
        "assessed": "Reports assessed for eligibility",
        "ft_excluded": "Reports excluded",
        "ft_awaiting": "Awaiting a full-text decision",
        "included": "Studies included in the review",
        "who_set": "threshold set by {name} on {date}",
        "who_set_date": "threshold set on {date}",
        "who_chosen": "threshold chosen by a reviewer",
        "who_default": "default threshold, not chosen",
        "master": "the master key",
        "in_progress": "Screening in progress: {screened} of {total} records judged.",
        "complete_queue": "Title and abstract screening complete: every record above the similarity "
                          "threshold was screened by a reviewer; the records below it, never screened, "
                          "are reported as excluded by an automation tool.",
        "by_threshold": "Title and abstract screening by the relevance threshold: the records above it were kept without a manual decision ({screened} judged by hand).",
        "declared": "Threshold declared the screening on {date}{by}.",
        "declared_by": " by {name}",
        "footer": "{scenario} · {date} · LiteRev, from the figures of the PRISMA card",
        "table_title": "The figures of the diagram",
        "col_stage": "Stage", "col_item": "Box and line", "col_n": "n",
        "no_picture": "The picture needs matplotlib on the server; the figures are below, "
                      "and the SVG export draws the diagram.",
        "wrong_population": "Wrong population", "wrong_exposure": "Wrong exposure or intervention",
        "wrong_outcome": "Wrong outcome", "wrong_design": "Wrong study design",
        "no_full_text": "Full text not available", "retracted": "Retracted", "duplicate": "Duplicate", "other": "Other",
    },
    "fr": {
        "title": "Diagramme de flux PRISMA 2020",
        "identification": "Identification", "screening": "Sélection",
        "retrieval": "Texte intégral", "eligibility": "Éligibilité", "included_stage": "Inclusion",
        "retained_stage": "Retenus",
        "identified": "Enregistrements identifiés", "databases": "Dans les bases interrogées",
        "databases_only": "Bases de données", "registers": "Registres",
        "library": "Dans la bibliothèque locale (autres méthodes)",
        "all_searches": "Dans les bases, sur les {n} recherches de la revue",
        "all_searches_library": "Dans la bibliothèque locale, sur les {n} recherches de la revue",
        "floor": "Au moins, sur les recherches d'avant leur enregistrement",
        "removed": "Enregistrements retirés avant la sélection",
        "duplicates": "Doublons retirés",
        "not_matching": "Hors de la stratégie de recherche (outil automatique)",
        "out_of_period": "Hors de la période de publication {period} (outil automatique)",
        "imported_databases": "Bases interrogées hors de LiteRev",
        "imported_other": "Autres méthodes (fichiers importés)",
        "dup_confirmed": "Confirmés par un relecteur",
        "not_matching_period": "Hors de la période de publication ({period}) ou de la stratégie de "
                               "recherche (outil automatique)",
        "preprints": "Préprints retirés",
        "no_abstract_removed": "Sans résumé",
        "other_reasons": "Retirés pour d'autres raisons",
        "kept_previous": "Gardés du corpus d'avant une recherche incomplète",
        "kept_reviewed": "Gardés : liens jugés par un relecteur",
        "kept_added": "Gardés : articles ajoutés à la main",
        "added_after": "Ajoutés au corpus depuis la recherche",
        "removed_after": "Retirés du corpus depuis la recherche",
        "rule_automation": "Marqués inéligibles par des outils automatiques (règles en bloc)",
        "rule_other": "Retirés par une règle en bloc pour d'autres raisons",
        "screened": "Enregistrements passés à la sélection",
        "above": "Au-dessus du seuil de similarité ({thr})",
        "below": "Sous le seuil de similarité",
        "no_abstract": "Sans résumé (dans une file à part)",
        "excluded": "Enregistrements exclus",
        "excluded_reviewer": "Par un relecteur",
        "excluded_tool": "Par un outil automatique : similarité sous {thr}, {method} ; {who}",
        "excluded_rerank": "Par un outil automatique : score de rerank sous {thr}",
        "excluded_learned": "Par un outil automatique : classement appris des décisions, tri arrêté",
        "no_abstract_out": "Sans résumé : non triés par un relecteur",
        "not_yet": "Pas encore triés",
        "awaiting_queue": "Dans la file de tri (au-dessus du seuil)",
        "below_not_yet": "Sous le seuil de similarité : exclus par l'outil une fois la file terminée",
        "no_abstract_not_yet": "Sans résumé, à trier à part sur le titre",
        "not_scored": "Sans score de similarité pour l'instant",
        "reason_other": "Autres motifs ({n})", "no_reason": "(sans motif)",
        "not_assessed": "Éligibilité sur texte intégral pas encore évaluée",
        "retained": "Enregistrements retenus sur titre et résumé",
        "ret_reviewer": "Inclus par un relecteur",
        "ret_threshold": "Au-dessus du seuil, gardés sans décision manuelle",
        "sought": "Rapports recherchés",
        "not_retrieved": "Rapports non obtenus",
        "assessed": "Rapports évalués pour l'éligibilité",
        "ft_excluded": "Rapports exclus",
        "ft_awaiting": "En attente d'une décision sur texte intégral",
        "included": "Études incluses dans la revue",
        "who_set": "seuil réglé par {name} le {date}",
        "who_set_date": "seuil réglé le {date}",
        "who_chosen": "seuil choisi par un relecteur",
        "who_default": "seuil par défaut, non choisi",
        "master": "la clé maîtresse",
        "in_progress": "Sélection en cours : {screened} enregistrements jugés sur {total}.",
        "complete_queue": "Sélection sur titre et résumé terminée : chaque enregistrement au-dessus du "
                          "seuil de similarité a été trié par un relecteur ; ceux du dessous, jamais "
                          "triés, sont comptés comme exclus par un outil automatique.",
        "by_threshold": "Sélection sur titre et résumé par le seuil de pertinence : les enregistrements au-dessus ont été gardés sans décision manuelle ({screened} jugés à la main).",
        "declared": "Seuil déclaré comme sélection le {date}{by}.",
        "declared_by": " par {name}",
        "footer": "{scenario} · {date} · LiteRev, d'après les chiffres de la carte PRISMA",
        "table_title": "Les chiffres du diagramme",
        "col_stage": "Étape", "col_item": "Cadre et ligne", "col_n": "n",
        "no_picture": "L'image demande matplotlib sur le serveur ; les chiffres suivent, et "
                      "l'export SVG dessine le diagramme.",
        "wrong_population": "Population hors sujet", "wrong_exposure": "Exposition ou intervention hors sujet",
        "wrong_outcome": "Critère de jugement hors sujet", "wrong_design": "Type d'étude hors sujet",
        "no_full_text": "Texte intégral indisponible", "retracted": "Rétracté", "duplicate": "Doublon", "other": "Autre",
    },
}


def _prisma_n(v: Any) -> int | None:
    """A count of the PRISMA answer, or None when the field is absent or not a number."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return None
    return int(v)


def prisma_flow(p: dict[str, Any], lang: str = "en") -> dict[str, Any]:
    """The PRISMA 2020 diagram of the PRISMA answer `p` as stages of boxes. PURE.

    Each stage has a main box (the flow down) and a side box (what leaves it); each box a
    list of lines ``{text, n, field, level, bold}``, where `field` is the path of `n` in `p`
    (`identification.by_source.pubmed`, `manual_curation.excluded_by_reason[0].articles`).
    Nothing is counted here: a line shows a field of `p`, and a line whose field is absent
    is left out, as the card leaves it out.

    A sub-line (level 1 or 2) is always a part of the level-0 line above it, counted over the
    same records: a figure over another population (the searches before this one) is no
    sub-line of a box it could exceed. The title and abstract boxes read `title_abstract`,
    which closes: screened = retained + excluded + not yet screened. Before any full-text
    decision, the diagram says that eligibility was not assessed, with no number, and ends
    on the records retained at title and abstract; once the full-text stage has decisions,
    the reports sought, not retrieved, assessed, excluded with their reasons, and the
    studies included (`eligibility`, `_eligibility_flow`)."""
    T = _PRISMA_TEXT["fr" if lang == "fr" else "en"]
    ident = p.get("identification") or {}
    sem = p.get("semantic_screening") or {}
    mc = p.get("manual_curation") or {}
    el = p.get("eligibility") or {}
    inc = p.get("included") or {}
    ta = p.get("title_abstract") or {}

    def line(text: str, section: dict, key: str, path: str, level: int = 0, bold: bool = False,
             keep_zero: bool = True) -> dict | None:
        n = _prisma_n(section.get(key))
        if n is None or (n == 0 and not keep_zero):
            return None
        return {"text": text, "n": n, "field": f"{path}.{key}", "level": level, "bold": bold}

    def box(*lines: dict | None) -> list[dict]:
        return [ln for ln in lines if ln is not None]

    # ── Identification ──
    # Registers (ClinicalTrials.gov) apart from the databases, as PRISMA 2020 draws them.
    sources = sorted(((k, _prisma_n(v)) for k, v in (ident.get("by_source") or {}).items()
                      if k != "db_cache" and (_prisma_n(v) or 0) > 0), key=lambda kv: -(kv[1] or 0))
    databases = [(k, n) for k, n in sources if k not in PRISMA_REGISTERS]
    registers = [(k, n) for k, n in sources if k in PRISMA_REGISTERS]
    has_library = (_prisma_n(ident.get("records_identified_library")) or 0) > 0
    split = bool(registers) and _prisma_n(ident.get("records_from_registers")) is not None
    rounds = _prisma_n(ident.get("rounds_count")) or 0

    def source_lines(items: list[tuple[str, int | None]], level: int) -> list[dict]:
        return [{"text": _PRISMA_SOURCE_NAMES.get(k, k), "n": n, "field": f"identification.by_source.{k}",
                 "level": level, "bold": False} for k, n in items]

    if split:
        found = [line(T["databases_only"], ident, "records_from_databases", "identification", 1),
                 *source_lines(databases, 2),
                 line(T["registers"], ident, "records_from_registers", "identification", 1),
                 *source_lines(registers, 2)]
    else:
        found = [line(T["databases"], ident, "records_identified_databases", "identification", 1)
                 if has_library else None,
                 *source_lines(sources, 2 if has_library else 1)]
    # The files a reviewer imported, by the database or the method they declared.
    files = [(i, r) for i, r in enumerate(ident.get("imported_by_source") or [])
             if isinstance(r, dict) and _prisma_n(r.get("records")) is not None]
    imported: list[dict] = []
    for origin, label in (("database", T["imported_databases"]), ("other", T["imported_other"])):
        rows_ = [{"text": str(r.get("name") or "-"), "n": _prisma_n(r["records"]), "level": 2, "bold": False,
                  "field": f"identification.imported_by_source[{i}].records"} for i, r in files if r.get("origin") == origin]
        if rows_:
            imported += [{"text": label, "n": sum(x["n"] for x in rows_), "level": 1, "bold": False,
                          "field": None}, *rows_]
    identified = box(
        line(T["identified"], ident, "total_records", "identification", bold=True),
        *found,
        line(T["library"], ident, "records_identified_library", "identification", 1) if has_library else None,
        *imported,
        # Over every search of a review searched more than once: the databases and the library
        # apart, as the card's sum is their sum. Another population than this search's total
        # (they can exceed it), so lines of their own, not parts of it, as the card sets
        # them apart.
        line(T["all_searches"].format(n=rounds), ident, "records_identified_databases_all", "identification", 0)
        if rounds > 1 else None,
        line(T["all_searches_library"].format(n=rounds), ident, "records_identified_library_all",
             "identification", 0, keep_zero=False) if rounds > 1 else None,
        line(T["floor"], ident, "records_identified_floor", "identification", 0, keep_zero=False)
        if rounds <= 1 else None,
    )
    run = ident.get("figures_from") == "search_run"
    # What the search set aside: out of the publication period, when the review has one,
    # or not matching the strategy. Never "not matching the query" for a record of 1987 in
    # a 2015-2024 review.
    period = ident.get("period") if isinstance(ident.get("period"), dict) else None
    # Apart since the period is asked of each database; one line for a search made before.
    apart = _prisma_n(ident.get("removed_out_of_period")) is not None
    not_matching = (T["not_matching_period"].format(period=_period_text(period)) if period and not apart
                    else T["not_matching"])
    removed = box(
        {"text": T["removed"], "n": None, "field": None, "level": 0, "bold": True},
        line(T["duplicates"], ident, "duplicates_removed", "identification", 1),
        line(T["dup_confirmed"], ident, "duplicates_confirmed_by_reviewer", "identification", 2, keep_zero=False),
        *([line(T["out_of_period"].format(period=_period_text(period)), ident, "removed_out_of_period",
                "identification", 1) if period and apart else None,
           line(not_matching, ident, "removed_not_matching", "identification", 1),
           line(T["preprints"], ident, "removed_preprints", "identification", 1)
           if ident.get("preprints_excluded") else None,
           line(T["no_abstract_removed"], ident, "removed_no_abstract", "identification", 1, keep_zero=False),
           line(T["other_reasons"], ident, "removed_other_reasons", "identification", 1, keep_zero=False),
           line(T["kept_previous"], ident, "kept_previous_links", "identification", 1, keep_zero=False),
           line(T["kept_reviewed"], ident, "kept_reviewed_links", "identification", 1, keep_zero=False),
           line(T["kept_added"], ident, "kept_added_links", "identification", 1, keep_zero=False),
           line(T["added_after"], ident, "added_after_search", "identification", 1, keep_zero=False),
           line(T["removed_after"], ident, "removed_after_search", "identification", 1, keep_zero=False)]
          if run else []),
        # Excluded by a bulk rule before anyone screened them (api/bulk_screening.py): PRISMA
        # counts them here, the machine-derived ones as automation tools, each with its rule.
        line(T["rule_automation"], ta, "removed_by_automation_rules", "title_abstract", 1, keep_zero=False),
        *[{"text": str(r.get("reason") or T["other"]), "n": _prisma_n(r.get("articles")),
           "field": f"title_abstract.removed_by_rule_reasons[{i}].articles", "level": 2, "bold": False}
          for i, r in enumerate(ta.get("removed_by_rule_reasons") or [])
          if isinstance(r, dict) and r.get("automation") and _prisma_n(r.get("articles")) is not None],
        line(T["rule_other"], ta, "removed_by_other_rules", "title_abstract", 1, keep_zero=False),
        *[{"text": str(r.get("reason") or T["other"]), "n": _prisma_n(r.get("articles")),
           "field": f"title_abstract.removed_by_rule_reasons[{i}].articles", "level": 2, "bold": False}
          for i, r in enumerate(ta.get("removed_by_rule_reasons") or [])
          if isinstance(r, dict) and not r.get("automation") and _prisma_n(r.get("articles")) is not None],
    )
    # ── Screening ──
    thr = sem.get("threshold")
    thr_txt = f"{float(thr) * 100:.0f}%" if isinstance(thr, (int, float)) else "-"
    rerank = sem.get("rerank_threshold")
    rerank_txt = f"{float(rerank):.2f}" if isinstance(rerank, (int, float)) else "-"
    # The rerank threshold's exclusions, when the threshold is the screening, are in the
    # excluded box; in a manual screening its records are in the queue like the others.
    screened = box(
        line(T["screened"], ta, "records_screened", "title_abstract", bold=True),
        line(T["above"].format(thr=thr_txt), ta, "above_threshold", "title_abstract", 1),
        line(T["below"], ta, "below_threshold", "title_abstract", 1),
        line(T["no_abstract"], ta, "no_abstract", "title_abstract", 1, keep_zero=False),
    )
    reasons = []
    for i, r in enumerate(ta.get("excluded_by_reason") or []):
        if not isinstance(r, dict) or _prisma_n(r.get("articles")) is None:
            continue
        # « (sans motif) » is the payload's mark of an exclusion without a reason: the file
        # says it in its own language (audit reporting_living-15).
        label = (T["reason_other"].format(n=_prisma_n(r.get("reasons")) or 0) if r.get("other")
                 else T["no_reason"] if r.get("reason") == "(sans motif)"
                 else str(r.get("reason") or T["other"]))
        reasons.append({"text": label, "n": _prisma_n(r["articles"]),
                        "field": f"title_abstract.excluded_by_reason[{i}].articles", "level": 2, "bold": False})
    auto = ta.get("automation") if isinstance(ta.get("automation"), dict) else {}
    tool_text = T["excluded_tool"].format(thr=thr_txt, method=str(auto.get("method") or "-"),
                                          who=_threshold_who(auto, T, lang))
    excluded = box(
        line(T["excluded"], ta, "excluded", "title_abstract", bold=True),
        line(T["excluded_reviewer"], ta, "excluded_by_reviewer", "title_abstract", 1),
        *reasons,
        line(tool_text, ta, "excluded_by_automation_tool", "title_abstract", 1, keep_zero=False),
        line(T["excluded_rerank"].format(thr=rerank_txt), ta, "excluded_below_rerank", "title_abstract", 1,
             keep_zero=False),
        line(T["excluded_learned"], ta, "excluded_by_learned_ranking", "title_abstract", 1, keep_zero=False),
        line(T["no_abstract_out"], ta, "no_abstract_not_screened", "title_abstract", 1, keep_zero=False),
        # What no one has judged yet, as a box line of its own: no part of the excluded.
        line(T["not_yet"], ta, "not_yet_screened", "title_abstract", 0, bold=True, keep_zero=False),
        line(T["awaiting_queue"], ta, "awaiting_in_queue", "title_abstract", 1, keep_zero=False),
        line(T["below_not_yet"], ta, "below_threshold_not_yet_screened", "title_abstract", 1, keep_zero=False),
        line(T["no_abstract_not_yet"], ta, "no_abstract_not_yet_screened", "title_abstract", 1, keep_zero=False),
        line(T["not_scored"], ta, "not_scored", "title_abstract", 1, keep_zero=False),
    )
    # ── Eligibility and inclusion ──
    retained = box(
        line(T["retained"], ta, "retained", "title_abstract", bold=True),
        line(T["ret_reviewer"], ta, "included_by_reviewer", "title_abstract", 1),
        line(T["ret_threshold"], ta, "kept_by_threshold", "title_abstract", 1, keep_zero=False),
    )
    if el.get("fulltext_stage"):
        # The full-text stage has decisions: reports sought, not retrieved ("full text not
        # available" is no exclusion), assessed, excluded with their reasons, and included.
        ft_reasons = [{"text": T.get(str(r.get("reason")), str(r.get("reason"))),
                       "n": _prisma_n(r.get("articles")),
                       "field": f"eligibility.fulltext_excluded_by_reason[{i}].articles", "level": 1,
                       "bold": False}
                      for i, r in enumerate(el.get("fulltext_excluded_by_reason") or [])
                      if isinstance(r, dict) and _prisma_n(r.get("articles")) is not None]
        stages = [
            {"label": T["retrieval"], "main": box(line(T["sought"], el, "reports_sought", "eligibility", bold=True)),
             "side": box(line(T["not_retrieved"], el, "reports_not_retrieved", "eligibility", bold=True),
                         line(T["ft_awaiting"], el, "fulltext_awaiting", "eligibility", 0, bold=True))},
            {"label": T["eligibility"],
             "main": box(line(T["assessed"], el, "fulltext_assessed", "eligibility", bold=True)),
             "side": box(line(T["ft_excluded"], el, "fulltext_excluded", "eligibility", bold=True), *ft_reasons)},
            {"label": T["included_stage"],
             "main": box(line(T["included"], inc, "total_included", "included", bold=True)), "side": []},
        ]
    else:
        # No full-text decision: no eligibility stage happened, and the diagram says so, with
        # no number, and ends on the records retained at title and abstract.
        stages = [
            {"label": T["eligibility"],
             "main": [{"text": T["not_assessed"], "n": None, "field": None, "level": 0, "bold": True}],
             "side": []},
            {"label": T["retained_stage"], "main": retained, "side": []},
        ]
    notes = []
    if mc.get("screening_by_threshold"):
        notes.append(T["by_threshold"].format(screened=_prisma_fmt(_prisma_n(mc.get("screened")) or 0, lang)))
        if auto.get("declared_at"):
            notes.append(T["declared"].format(
                date=str(auto["declared_at"])[:10],
                by=T["declared_by"].format(name=_actor_text(auto["declared_by"], T)) if auto.get("declared_by") else ""))
    elif ta.get("complete") or (not ta and mc.get("screening_complete")):
        if ta.get("excluded_by_automation_tool"):
            notes.append(T["complete_queue"])
    elif _prisma_n(mc.get("to_screen")):
        notes.append(T["in_progress"].format(screened=_prisma_fmt(_prisma_n(mc.get("screened")) or 0, lang),
                                             total=_prisma_fmt(_prisma_n(mc.get("to_screen")) or 0, lang)))
    return {
        "lang": "fr" if lang == "fr" else "en",
        "title": T["title"],
        "scenario": str(p.get("scenario_title") or p.get("scenario_id") or ""),
        "scenario_id": str(p.get("scenario_id") or ""),
        "stages": [
            {"label": T["identification"], "main": identified, "side": removed},
            {"label": T["screening"], "main": screened, "side": excluded},
            *stages,
        ],
        "notes": notes,
        "text": T,
    }


def _period_text(period: dict | None) -> str:
    """The publication period as a diagram writes it: 2015-2024, ≥ 2015, ≤ 2024."""
    lo, hi = (period or {}).get("year_min"), (period or {}).get("year_max")
    if lo and hi:
        return f"{lo}-{hi}"
    return f"≥ {lo}" if lo else f"≤ {hi}" if hi else "-"


def _actor_text(name: Any, T: dict[str, str]) -> str:
    """An author as `actor_name_sql` names it: the user's name, or the master key."""
    return T["master"] if name == "master" else str(name)


def _threshold_who(auto: dict, T: dict[str, str], lang: str) -> str:
    """Who set the threshold and when, as far as it is recorded; never a name it does not hold."""
    if not auto.get("threshold_chosen"):
        return T["who_default"]
    date = str(auto.get("threshold_set_at") or "")[:10]
    if auto.get("threshold_set_by") and date:
        return T["who_set"].format(name=_actor_text(auto["threshold_set_by"], T), date=date)
    if date:
        return T["who_set_date"].format(date=date)
    return T["who_chosen"]


def _prisma_fmt(n: int, lang: str) -> str:
    """A count as the reader's language writes it: 3,226 or 3 226."""
    s = f"{int(n):,}"
    return s.replace(",", " ") if lang == "fr" else s


def _prisma_line_text(ln: dict, lang: str) -> str:
    return ln["text"] if ln["n"] is None else f"{ln['text']} (n = {_prisma_fmt(ln['n'], lang)})"


# Layout, in pixels of the SVG (and of the PNG at 1x): a band for the stage names, the main
# column, the side column. The widths in characters are those of 12 px DejaVu Sans, the
# widest of the fonts the SVG names, so a line drawn in any of them stays in its box.
_PX_W, _PX_BAND_X, _PX_BAND_W = 940, 12, 30
_PX_MAIN_X, _PX_MAIN_W, _PX_SIDE_X, _PX_SIDE_W = 56, 430, 530, 396
_PX_LINE, _PX_PAD, _PX_GAP, _PX_TOP = 16, 10, 34, 64
_WRAP = {"main": 56, "side": 51}


def prisma_layout(flow: dict[str, Any]) -> dict[str, Any]:
    """The diagram as drawing primitives, shared by the SVG and the PNG: rectangles, lines
    of text (with the field of their number) and arrows, in a canvas `width` x `height`. PURE."""
    import textwrap
    lang = flow["lang"]
    rects: list[dict] = []
    texts: list[dict] = []
    arrows: list[tuple[float, float, float, float]] = []
    texts.append({"x": _PX_MAIN_X, "y": 30, "s": flow["title"], "size": 17, "bold": True})
    texts.append({"x": _PX_MAIN_X, "y": 50, "s": flow["scenario"][:120], "size": 12, "bold": False})

    def lay_box(lines: list[dict], x: float, w: float, y: float, column: str, fill: str) -> float:
        rows: list[tuple[str, int, bool, dict | None]] = []
        for ln in lines:
            indent = 12 * ln["level"]
            width = _WRAP[column] - 2 * ln["level"] - (4 if ln["bold"] else 0)
            # The count is never cut from its "(n = ...)": a long label wraps before it, and
            # the number stays whole on the line that names its field.
            nb = "\u00a0"
            glued = (ln["text"] if ln["n"] is None else
                     f"{ln['text']} (n{nb}={nb}{_prisma_fmt(ln['n'], lang).replace(' ', nb)})")
            parts = [part.replace("\u00a0", " ") for part in textwrap.wrap(glued, max(20, width))] or [""]
            for j, part in enumerate(parts):
                rows.append((part, indent + (12 if j else 0), ln["bold"], ln if j == len(parts) - 1 else None))
        h = 2 * _PX_PAD + _PX_LINE * len(rows)
        rects.append({"x": x, "y": y, "w": w, "h": h, "fill": fill, "stroke": "#333333"})
        for i, (s, indent, bold, owner) in enumerate(rows):
            t = {"x": x + _PX_PAD + indent, "y": y + _PX_PAD + _PX_LINE * (i + 1) - 4, "s": s,
                 "size": 12, "bold": bold}
            if owner is not None and owner.get("field"):
                t["field"], t["n"] = owner["field"], owner["n"]
            texts.append(t)
        return h

    y = _PX_TOP
    prev_bottom = None
    for stage in flow["stages"]:
        if not stage["main"]:
            continue
        if prev_bottom is not None:
            arrows.append((_PX_MAIN_X + _PX_MAIN_W / 2, prev_bottom, _PX_MAIN_X + _PX_MAIN_W / 2, y))
        h_main = lay_box(stage["main"], _PX_MAIN_X, _PX_MAIN_W, y, "main", "#FFFFFF")
        h_side = lay_box(stage["side"], _PX_SIDE_X, _PX_SIDE_W, y, "side", "#F4F4F4") if stage["side"] else 0
        if h_side:
            mid = y + min(h_main, h_side) / 2
            arrows.append((_PX_MAIN_X + _PX_MAIN_W, mid, _PX_SIDE_X, mid))
        row_h = max(h_main, h_side)
        rects.append({"x": _PX_BAND_X, "y": y, "w": _PX_BAND_W, "h": row_h, "fill": "#D6E4F2",
                      "stroke": "#7A9CC0", "band": True})
        texts.append({"x": _PX_BAND_X + _PX_BAND_W / 2 + 4, "y": y + row_h / 2, "s": stage["label"],
                      "size": 12, "bold": True, "rotate": True})
        prev_bottom = y + h_main
        y += row_h + _PX_GAP
    y -= _PX_GAP - 24
    for note in flow["notes"]:
        texts.append({"x": _PX_MAIN_X, "y": y, "s": note, "size": 11, "bold": False})
        y += 18
    footer = flow["text"]["footer"].format(scenario=flow["scenario"][:80],
                                           date=datetime.now(timezone.utc).date().isoformat())
    texts.append({"x": _PX_MAIN_X, "y": y + 4, "s": footer, "size": 10, "bold": False, "muted": True})
    return {"width": _PX_W, "height": int(y + 20), "rects": rects, "texts": texts, "arrows": arrows}


def prisma_svg(flow: dict[str, Any]) -> str:
    """The diagram as an SVG document. Each number carries the field of the PRISMA answer it
    shows (`data-field`) and its value (`data-n`). PURE."""
    from xml.sax.saxutils import quoteattr
    from xml.sax.saxutils import escape as _esc
    lay = prisma_layout(flow)
    w, h = lay["width"], lay["height"]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
           f'font-family="Arial, Helvetica, \'DejaVu Sans\', sans-serif" role="img" '
           f'aria-label={quoteattr(flow["title"])}>',
           f"<title>{_esc(flow['title'])}: {_esc(flow['scenario'])}</title>",
           '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
           'markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#333333"/>'
           "</marker></defs>",
           f'<rect x="0" y="0" width="{w}" height="{h}" fill="#FFFFFF"/>']
    for r in lay["rects"]:
        rx = 4 if r.get("band") else 2
        out.append(f'<rect x="{r["x"]:.1f}" y="{r["y"]:.1f}" width="{r["w"]:.1f}" height="{r["h"]:.1f}" '
                   f'rx="{rx}" fill="{r["fill"]}" stroke="{r["stroke"]}" stroke-width="1"/>')
    for x1, y1, x2, y2 in lay["arrows"]:
        out.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2 - 2 if x1 == x2 else y2:.1f}" '
                   'stroke="#333333" stroke-width="1.2" marker-end="url(#arrow)"/>')
    for t in lay["texts"]:
        attrs = [f'x="{t["x"]:.1f}"', f'y="{t["y"]:.1f}"', f'font-size="{t["size"]}"',
                 f'fill="{"#666666" if t.get("muted") else "#111111"}"']
        if t.get("bold"):
            attrs.append('font-weight="bold"')
        if t.get("rotate"):
            attrs += ['text-anchor="middle"', f'transform="rotate(-90 {t["x"]:.1f} {t["y"]:.1f})"']
        if t.get("field"):
            attrs += [f"data-field={quoteattr(t['field'])}", f'data-n="{t["n"]}"']
        out.append(f"<text {' '.join(attrs)}>{_esc(t['s'])}</text>")
    out.append("</svg>")
    return "\n".join(out)


def prisma_png(flow: dict[str, Any], scale: float = 2.0) -> bytes | None:
    """The diagram as a PNG, drawn by matplotlib from the same layout, at `scale` times the
    SVG's pixels; None where matplotlib is not installed."""
    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
    except ImportError:
        return None
    import io
    lay = prisma_layout(flow)
    w, h = lay["width"], lay["height"]
    fig = Figure(figsize=(w / 100, h / 100), dpi=100)
    FigureCanvasAgg(fig)
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_xlim(0, w)
    ax.set_ylim(h, 0)
    ax.axis("off")
    for r in lay["rects"]:
        ax.add_patch(FancyBboxPatch((r["x"], r["y"]), r["w"], r["h"], boxstyle="round,pad=0,rounding_size=2",
                                    facecolor=r["fill"], edgecolor=r["stroke"], linewidth=1))
    for x1, y1, x2, y2 in lay["arrows"]:
        ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="-|>", mutation_scale=12,
                                     color="#333333", linewidth=1.2, shrinkA=0, shrinkB=1))
    for t in lay["texts"]:
        # 1 px of the layout is 1 point at 72 dpi: a size in px is size * 0.72 points at 100 dpi.
        ax.text(t["x"], t["y"], t["s"], fontsize=t["size"] * 0.72, parse_math=False,
                fontweight="bold" if t.get("bold") else "normal",
                color="#666666" if t.get("muted") else "#111111",
                rotation=90 if t.get("rotate") else 0,
                ha="center" if t.get("rotate") else "left",
                va="center" if t.get("rotate") else "baseline")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100 * scale, facecolor="#FFFFFF")
    return buf.getvalue()


def prisma_docx(flow: dict[str, Any], png: bytes | None) -> bytes:
    """The diagram as a Word document: the picture (when there is one), then the table of
    every line with its number. Written without a library, as api/extraction_report.py
    writes its own."""
    import io
    import zipfile
    from xml.sax.saxutils import escape as _esc
    T, lang = flow["text"], flow["lang"]

    def run(txt: str, bold: bool = False, size: int = 21, color: str | None = None, italic: bool = False) -> str:
        pr = (("<w:b/>" if bold else "") + ("<w:i/>" if italic else "")
              + (f'<w:color w:val="{color}"/>' if color else "") + f'<w:sz w:val="{size}"/>')
        return f'<w:r><w:rPr>{pr}</w:rPr><w:t xml:space="preserve">{_esc(str(txt))}</w:t></w:r>'

    def para(txt: str, **kw) -> str:
        return f'<w:p><w:pPr><w:spacing w:before="40" w:after="80"/></w:pPr>{run(txt, **kw)}</w:p>'

    body = [para(flow["title"], bold=True, size=36), para(flow["scenario"], bold=True, size=24)]
    lay = prisma_layout(flow)
    if png:
        cx = int(6.3 * 914400)
        cy = int(cx * lay["height"] / lay["width"])
        body.append(
            '<w:p><w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="1" name={_q(flow["title"])}/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:nvPicPr><pic:cNvPr id="0" name="prisma.png"/><pic:cNvPicPr/></pic:nvPicPr>'
            '<pic:blipFill><a:blip r:embed="rIdPrisma"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData>'
            '</a:graphic></wp:inline></w:drawing></w:r></w:p>')
    else:
        body.append(para(T["no_picture"], italic=True, size=18, color="666666"))
    for note in flow["notes"]:
        body.append(para(note, size=20))
    body.append(para(T["table_title"], bold=True, size=26))
    border = "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
                     for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
    widths = (1900, 6500, 1238)

    def tc(txt: str, width: int, head: bool = False, bold: bool = False, right: bool = False) -> str:
        shade = '<w:shd w:val="clear" w:color="auto" w:fill="E8EEF5"/>' if head else ""
        jc = '<w:jc w:val="right"/>' if right else ""
        return (f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}</w:tcPr><w:p><w:pPr>'
                f'<w:spacing w:before="20" w:after="20"/>{jc}</w:pPr>{run(txt, bold=head or bold, size=18)}</w:p></w:tc>')

    rows = ['<w:tr><w:trPr><w:tblHeader/></w:trPr>' + tc(T["col_stage"], widths[0], True)
            + tc(T["col_item"], widths[1], True) + tc(T["col_n"], widths[2], True, right=True) + "</w:tr>"]
    for stage in flow["stages"]:
        for ln in stage["main"] + stage["side"]:
            rows.append("<w:tr>" + tc(stage["label"], widths[0])
                        + tc("    " * ln["level"] + ln["text"], widths[1], bold=ln["bold"])
                        + tc("" if ln["n"] is None else _prisma_fmt(ln["n"], lang), widths[2], right=True)
                        + "</w:tr>")
    body.append('<w:tbl><w:tblPr><w:tblW w:w="9638" w:type="dxa"/><w:tblBorders>' + border
                + '</w:tblBorders></w:tblPr><w:tblGrid>' + "".join(f'<w:gridCol w:w="{x}"/>' for x in widths)
                + "</w:tblGrid>" + "".join(rows) + "</w:tbl>")
    body.append(para(T["footer"].format(scenario=flow["scenario"][:80],
                                        date=datetime.now(timezone.utc).date().isoformat()),
                     italic=True, size=16, color="666666"))
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"><w:body>'
                + "".join(body) + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
                '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134"/></w:sectPr></w:body></w:document>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + ('<Relationship Id="rIdPrisma" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
               'relationships/image" Target="media/prisma.png"/>' if png else "")
            + "</Relationships>")
    parts = {
        "[Content_Types].xml": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                                '<Default Extension="xml" ContentType="application/xml"/>'
                                '<Default Extension="png" ContentType="image/png"/>'
                                '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
                                'officedocument.wordprocessingml.document.main+xml"/>'
                                '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-'
                                'package.core-properties+xml"/></Types>'),
        "_rels/.rels": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                        'relationships/officeDocument" Target="word/document.xml"/>'
                        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/'
                        'relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>'),
        "docProps/core.xml": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                              '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/'
                              'metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
                              f'<dc:title>{_esc(flow["title"])}: {_esc(flow["scenario"])}</dc:title>'
                              '</cp:coreProperties>'),
        "word/document.xml": document,
        "word/_rels/document.xml.rels": rels,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in parts.items():
            z.writestr(name, content)
        if png:
            z.writestr("word/media/prisma.png", png)
    return buf.getvalue()


def _q(value: str) -> str:
    from xml.sax.saxutils import quoteattr
    return quoteattr(str(value))


_PRISMA_MEDIA = {"svg": "image/svg+xml", "png": "image/png",
                 "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


@app.get("/user-scenarios/{scenario_id}/prisma/export")
def export_user_scenario_prisma(
    scenario_id: str,
    format: str = Query("svg"),
    lang: str = Query("en"),
    threshold: float = Query(None),
) -> Response:
    """The PRISMA 2020 flow diagram of the scenario as a file: `svg`, `png` or `docx` (Word,
    the picture and the table of its figures). Drawn from this scenario's
    `GET /user-scenarios/{id}/prisma` answer, at the same threshold, so the file and the card
    show the same numbers. `lang`: en or fr."""
    return prisma_file(lambda: prisma_flow(get_user_scenario_prisma(scenario_id, threshold),
                                           "fr" if str(lang or "").lower().startswith("fr") else "en"),
                       format, f"prisma_{scenario_id}")


def prisma_file(read_flow: Callable[[], dict[str, Any]], format: str, name: str) -> Response:
    """A flow (`prisma_flow`, `prisma_update.prisma_update_flow`) as the file `name`, in one of
    PRISMA_EXPORT_FORMATS, checked before the flow is read."""
    fmt = (format or "svg").lower()
    if fmt not in PRISMA_EXPORT_FORMATS:
        raise HTTPException(status_code=422, detail=f"format must be one of {', '.join(PRISMA_EXPORT_FORMATS)}")
    flow = read_flow()
    if fmt == "svg":
        data = prisma_svg(flow).encode("utf-8")
    elif fmt == "png":
        png = prisma_png(flow)
        if png is None:
            raise HTTPException(status_code=501, detail=coded(
                "png_unavailable", "Export PNG indisponible (matplotlib absent du serveur) : prenez le SVG."))
        data = png
    else:
        data = prisma_docx(flow, prisma_png(flow))
    name = f"{re.sub(r'[^A-Za-z0-9_-]', '_', name)}.{fmt}"
    return Response(content=data, media_type=_PRISMA_MEDIA[fmt],
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


#: Les deux portées de la liste PICO. `relevant` est le défaut, et c'est le seul qui ait
#: du sens par défaut : le PICO ne s'extrait QUE sur les articles pertinents, donc servir
#: tout le scénario, c'est envoyer cinquante mille lignes vides pour en montrer mille.
PICO_SCOPES = ("relevant", "all")


@app.get("/user-scenarios/{scenario_id}/pico-bulk")
def get_user_scenario_pico_bulk(scenario_id: str, limit: int = 100000, offset: int = 0,
                                scope: str = "relevant") -> dict[str, Any]:
    """Articles d'un scénario avec leur PICO extrait, PAGINÉS, et par défaut PERTINENTS.

    Une page vaut au plus `PICO_BULK_MAX_PAGE` articles (borne mémoire : un
    ?limit=100000000 matérialiserait toute la jointure en RAM/JSON). La réponse dit
    combien d'articles existent dans la portée (`total`), combien en porte le corpus
    entier (`corpus_total`), combien sont renvoyés et s'il en reste (`truncated`,
    `next_offset`).

    La PORTÉE est la correction du défaut qui faisait tourner l'onglet PICO sans fin.
    L'onglet suivait les pages jusqu'à quarante, sur TOUT le scénario : 52 765 articles
    pour la stratégie ISS (66 Mo de JSON), 86 716 pour l'exposition COVID (plus de
    100 Mo). Chaque page revenait en deux ou trois secondes, donc rien ne paraissait
    cassé ; c'est le navigateur qui ne finissait jamais. Et c'était inutile : le PICO ne
    s'extrait que sur les articles pertinents, si bien que 51 700 de ces lignes ne
    portaient qu'un `has_pico: false`. `scope=all` reste à un paramètre de distance."""
    _get_user_scenario_or_404(scenario_id)
    scope = (scope or "relevant").strip().lower()
    if scope not in PICO_SCOPES:
        raise HTTPException(status_code=422,
                            detail=say(f"scope must be {' or '.join(PICO_SCOPES)}, not '{scope}'.",
                                       f"scope doit valoir {' ou '.join(PICO_SCOPES)}, pas « {scope} »."))
    _requested = max(1, int(limit))
    limit = min(_requested, PICO_BULK_MAX_PAGE)
    offset = max(0, int(offset))
    thr = _get_scenario_threshold(scenario_id)
    _in_scope = ("AND " + relevant_gate_sql(doc="d", link="ars", thr=":thr")) if scope == "relevant" else ""
    _params = {"sid": scenario_id, "thr": thr}
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT d.id, d.title, d.year, d.source, d.authors, d.doi, d.journal,
                   d.study_design, d.pico_json, d.pico_extracted_at, {screening_status_sql('d', 'ars')} AS screening_status
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE {_in_scope}
            ORDER BY
                CASE WHEN d.pico_json IS NOT NULL THEN 0 ELSE 1 END,
                d.year DESC NULLS LAST, d.id DESC
            LIMIT :limit OFFSET :offset
        """), {**_params, "limit": limit, "offset": offset}).mappings().fetchall()
        total_row = conn.execute(text(f"""
            SELECT COUNT(*) FILTER (WHERE TRUE {_in_scope}) AS total,
                   COUNT(*) FILTER (WHERE d.pico_json IS NOT NULL {_in_scope}) AS with_pico,
                   COUNT(*) AS corpus_total
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
        """), _params).mappings().fetchone()
    articles = []
    for r in rows:
        # Un objet, ou rien : une valeur JSON d'une autre forme n'est pas un PICO lisible.
        pico = r["pico_json"] if isinstance(r["pico_json"], dict) and r["pico_json"] else None
        articles.append({
            "id": r["id"],
            "title": r["title"],
            "year": r["year"],
            "source": r["source"],
            "authors": r["authors"],
            "doi": r["doi"],
            "journal": r["journal"],
            "study_design": pico.get("study_design") if pico else r["study_design"],
            # Absente : 0, comme avant ; illisible ("high") : None, et non un 500 (A4-29).
            "pico_confidence": _confidence_of(pico) if pico else None,
            "P": pico.get("P") if pico else None,
            "I": pico.get("I") if pico else None,
            "C": pico.get("C") if pico else None,
            "O": pico.get("O") if pico else None,
            "pico_notes": pico.get("pico_notes") if pico else None,
            "has_pico": pico is not None,
            "pico_extracted_at": r["pico_extracted_at"].isoformat() if r["pico_extracted_at"] else None,
            "screening_status": r["screening_status"],
        })
    _total = int(total_row["total"]) if total_row else 0
    _returned = len(articles)
    return {
        "scenario_id": scenario_id,
        "scope": scope,
        "total": _total,
        # Le corpus entier, toujours : l'onglet annonce « les 1 011 pertinents sur les
        # 52 765 du corpus » au lieu de laisser croire que le corpus en compte 1 011.
        "corpus_total": int(total_row["corpus_total"]) if total_row else 0,
        "with_pico": int(total_row["with_pico"]) if total_row else 0,
        "offset": offset,
        "limit": limit,
        "returned": _returned,
        # Le client sait s'il tient tout le corpus ou une page : sans cela, un export
        # PICO de plus de PICO_BULK_MAX_PAGE articles se lisait comme complet.
        "truncated": offset + _returned < _total,
        "next_offset": (offset + _returned) if offset + _returned < _total else None,
        "page_max": PICO_BULK_MAX_PAGE,
        "articles": articles,
    }


def _confidence_of(pico: dict) -> float | None:
    """La confiance d'un PICO pour l'affichage : 0 quand elle manque, None quand elle n'est
    pas un nombre. Le `float()` direct levait sur "high" (audit A4-29)."""
    value = pico.get("pico_confidence", 0)
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@app.post("/user-scenarios/{scenario_id}/articles/{article_id}/screen")
def screen_user_scenario_article(
    scenario_id: str,
    article_id: int,
    status: str,
    reason: str | None = None,
    notes: str | None = None,
    expected: str | None = None,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Screening PRISMA pour un article d'un scénario utilisateur. La décision garde la clé
    qui l'a prise (`screened_by`, WP-39).

    `expected`: the decision the screen showed (`pending` for none). When the record says
    something else by now, nothing is written (409): the queue of one reviewer, or the undo of
    their last decision, wrote over what another had decided meanwhile. Refused too (409) where
    one person's decision would go around the double blind or the full-text stage
    (`double_blind.refuse_a_single_decision`)."""
    _get_user_scenario_or_404(scenario_id)
    if status not in ("included", "excluded", "pending"):
        raise HTTPException(status_code=422, detail=say("status must be 'included', 'excluded' or 'pending'",
                                                        "status doit être 'included', 'excluded' ou 'pending'"))
    with engine.connect() as conn:
        exists = conn.execute(text("""
            SELECT 1 FROM article_scenarios WHERE document_id = :doc_id AND scenario_id = :sid
        """), {"doc_id": article_id, "sid": scenario_id}).first()
    if not exists:
        raise HTTPException(status_code=404, detail=say("Article not found in this user scenario",
                                                        "Article non trouvé dans ce scénario utilisateur"))
    # La décision est écrite SUR LA REVUE, et nulle part ailleurs.
    #
    # Elle était aussi écrite sur `literature_document.screening_status`, une ligne
    # partagée par tous les scénarios qui contiennent l'article. Un article exclu dans
    # une revue sortait donc silencieusement du sous-ensemble pertinent de toutes les
    # autres : de leur brief, de leurs extractions, de leurs exports et de leurs
    # compteurs, sans qu'un écran de ces revues ne le dise. Deux scénarios de production
    # partagent une requête sur la grippe aviaire et se déplaçaient ainsi l'un l'autre.
    #
    # Une décision qui change le statut périme aussi les cartes (thèmes, graphe, concepts)
    # dans la même transaction : `_write_ars_screening` s'en charge pour tous ses appelants.
    owner = caller_owns(caller_of(request), scenario_id)
    with engine.begin() as conn:
        now = conn.execute(text("SELECT COALESCE(screening_status, 'pending') FROM article_scenarios "
                                "WHERE scenario_id = :sid AND document_id = :doc_id FOR UPDATE"),
                           {"sid": scenario_id, "doc_id": article_id}).scalar()
        if expected is not None and expected != now:
            raise HTTPException(status_code=409, detail=say(
                "Another decision was written on this record meanwhile: yours was not. Read it again first.",
                "Une autre décision a été écrite entre-temps sur cet article : la vôtre ne l'a pas été. "
                "Relisez-le d'abord."))
        refuse_a_single_decision(conn, scenario_id, article_id, owner)
        decision_origin(conn, "single")
        _write_ars_screening(conn, scenario_id, article_id, status, reason, notes,
                             by=actor_of(request))
    # Every decision teaches the double-blind queue (api/learning.py), once committed.
    from . import learning
    learning.schedule_retrain(scenario_id)
    return {"id": article_id, "status": status, "updated": True, "scope": "scenario"}


@app.post("/user-scenarios/{scenario_id}/articles/{article_id}/pico/extract")
def extract_user_scenario_article_pico(scenario_id: str, article_id: int, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Extraction PICO à la demande pour UN article d'un scénario utilisateur.

    Le prompt, le texte lu et la normalisation sont ceux de tous les rédacteurs PICO
    (api/pico_map) : le résumé, plus les méthodes et les résultats du texte intégral quand
    il existe, et le résultat principal de l'article (`key_finding`, `finding_direction`).
    Le texte intégral remplaçait le résumé, et seuls ses 14 000 premiers caractères (en-tête,
    introduction) étaient lus.
    """
    from .pico_map import PicoUnreadable, extract_pico, pico_fulltext_chunks, pico_source_text
    _get_user_scenario_or_404(scenario_id)
    openai_key = os.getenv("OPENAI_API_KEY")
    if not openai_key:
        raise HTTPException(status_code=503, detail=say("No OpenAI key is configured on this server",
                                                        "Clé OpenAI non configurée"))
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT ld.id, ld.title, ld.abstract
            FROM literature_document ld
            JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
            WHERE ld.id = :aid
            LIMIT 1
        """), {"sid": scenario_id, "aid": article_id}).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail=say("Article not found in this scenario",
                                                        "Article non trouvé dans ce scénario"))
    title = row["title"] or ""
    abstract = row["abstract"] or ""
    with engine.connect() as _ftc:
        chunks = pico_fulltext_chunks(_ftc, article_id)
    if len(abstract.strip()) < 30 and pico_source_text(title, abstract, chunks)[1] != "fulltext":
        raise HTTPException(status_code=422, detail=say("The article has no usable text for the PICO extraction",
                                                        "Article sans texte exploitable pour l'extraction PICO"))
    try:
        from llm_usage import MeteredOpenAI as _OAI
        from datetime import datetime, timezone
        _client = _OAI(api_key=openai_key, timeout=90.0)
        pico, pico_source = extract_pico(_client, title, abstract, chunks,
                                         label=f"PICO article {article_id}")
    except PicoUnreadable as e:
        raise HTTPException(status_code=502, detail=say(f"Unreadable PICO answer: {str(e)[:200]}",
                                                        f"Réponse PICO invalide : {str(e)[:200]}")) from e
    except Exception as e:
        raise HTTPException(status_code=502, detail=say(f"The PICO extraction failed: {str(e)[:200]}",
                                                        f"Échec de l'extraction PICO : {str(e)[:200]}")) from e
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE literature_document
            SET pico_json = CAST(:pico AS jsonb),
                pico_extracted_at = :ts,
                pico_attempts = COALESCE(pico_attempts, 0) + 1
            WHERE id = :aid
        """), {"pico": json.dumps(pico), "ts": datetime.now(timezone.utc), "aid": article_id})
        # The columns and the quality score follow the reading card, as for every PICO writer.
        from .documents import refresh_reading_card_columns
        refresh_reading_card_columns(conn, [article_id])
    return {"article_id": article_id, "pico": pico, "extracted": True, "pico_source": pico_source}


@app.get("/user-scenarios/{scenario_id}/articles/{article_id}/pico")
def get_user_scenario_article_pico(scenario_id: str, article_id: int) -> dict[str, Any]:
    """La fiche de lecture d'un article dans un scénario utilisateur (lecture) : son PICO,
    sa fiche d'étude, et le devis que toute l'application lui lit (`raw_design`, le type de
    publication qu'un indexeur a curé d'abord), avec sa provenance."""
    from .study_design import curated_design, raw_design
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT ld.id, ld.title, ld.pico_json, ld.pico_extracted_at, ld.publication_type,
                   ld.study_design
            FROM literature_document ld
            JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
            WHERE ld.id = :aid
            LIMIT 1
        """), {"sid": scenario_id, "aid": article_id}).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail=say("Article not found in this scenario",
                                                        "Article non trouvé dans ce scénario"))
    pico = row["pico_json"] if isinstance(row["pico_json"], dict) else None
    design = raw_design(row.get("publication_type"), (pico or {}).get("study_design"), row.get("study_design"))
    curated = curated_design(row.get("publication_type"))
    return {
        "article_id": article_id,
        "title": row["title"],
        "pico": pico,
        "design": design or None,
        # "curated" when the indexer's type stands, "refined" when the reading card refines it
        # within its family, "read" when the card (or the column) alone says it.
        "design_source": (None if not design else "curated" if curated and design == curated
                          else "refined" if curated else "read"),
        "extracted": pico is not None,
        "pico_extracted_at": row["pico_extracted_at"].isoformat() if row.get("pico_extracted_at") else None,
    }
