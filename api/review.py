"""PRISMA flow, screening progress, PICO per article and in bulk.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import os
from typing import Any

from fastapi import Depends, HTTPException, Query, Request
from sqlalchemy import text

from .core import actor_of, app, engine, logger, require_api_key, say
from .scenario_store import (_get_scenario_rerank_threshold, _get_scenario_threshold,
                             _get_user_scenario_or_404, has_abstract_sql, has_fulltext_chunk_sql,
                             relevant_gate_sql, relevant_gate_tail_sql, screening_status_sql)
from .search import _load_prisma_identification, _reconcile_prisma_identification, _sum_prisma_rounds
from .double_blind import _write_ars_screening
from .fulltext_stage import fulltext_prisma
from .enrichment import pico_confidence_sql, pico_done_sql, weak_pico_sql

# Taille maximale d'UNE page de /pico-bulk (borne mémoire, pas une troncature cachée :
# la réponse porte `total`, `returned`, `truncated` et `next_offset`).
PICO_BULK_MAX_PAGE = int(os.getenv("PICO_BULK_MAX_PAGE", "5000") or 5000)

# ── Proxy endpoints : rediriger les appels /gesica/scenarios/{usr-*}/... ──────
# Les endpoints existants (screening, pico, evidence-brief, clustering, rag, etc.)
# valident maintenant l'ID via la DB (user_scenarios is_system=TRUE).
# Pour les scénarios utilisateur (usr-*), on intercepte avant ce check.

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
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND {screening_status_sql('d', 'ars')} = 'excluded' THEN 1 ELSE 0 END) AS excluded
                -- `pending` est `unique - screened`, plus bas : une colonne qui le recomptait
                -- ici n'était pas lue (audit A4-30).
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid
        """), {"sid": scenario_id}).mappings().first()
    total = int(stats["total"] or 0)
    duplicates = int(stats["duplicates"] or 0)
    unique = total - duplicates
    included = int(stats["included"] or 0)
    excluded = int(stats["excluded"] or 0)
    screened = included + excluded
    pct = round(screened / unique * 100, 1) if unique > 0 else 0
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
        "screening_complete": pct >= 100,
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
                           AND ars.screening_batch_id IS NOT NULL THEN 1 ELSE 0 END) AS excluded_by_rule,
                SUM(CASE WHEN (d.is_duplicate IS NULL OR d.is_duplicate = FALSE) AND ({screening_status_sql('d', 'ars')} IS NULL OR {screening_status_sql('d', 'ars')} = 'pending')
                         THEN 1 ELSE 0 END) AS pending,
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
            WHERE ars.scenario_id = :sid
        """), {"sid": scenario_id, "thr": eff_threshold}).mappings().first()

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
    screening_done  = unique > 0 and pending == 0
    screening_started = screened > 0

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
        _rec = _reconcile_prisma_identification(_figures, unique)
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
            "total_records": total,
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
            "method": "cosine similarity (text-embedding-3-small)",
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
            "pending": pending,
            "screening_complete": screening_done,
            # Ce que « terminé » veut dire, en chiffres, pour que l'interface puisse
            # écrire « 2 jugés sur 1 102 » au lieu d'un oui ou d'un non.
            "screening_started": screening_started,
            "screened": screened,
            "to_screen": unique,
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
        "eligibility": {
            # Éligibilité = ensemble de preuves évalué en texte intégral. `above` seul
            # (≥ seuil) excluait les rescapés manuels sous le seuil et pouvait rendre
            # `not_retrieved` négatif (with_fulltext > above). On borne sur evidence_total.
            "fulltext_assessed": evidence_total,
            "fulltext_retrieved": with_fulltext,
            "fulltext_not_retrieved": max(0, evidence_total - with_fulltext),
            "fulltext_excluded": 0,
            # The full-text stage has no vote yet: these are the figures of before it.
            "fulltext_stage": False,
            # Once it has one: the records that entered it (retained at title and abstract),
            # those it excluded, with their reasons, and those it included.
            **({"fulltext_stage": True,
                "fulltext_assessed": int(_ft["assessed"]),
                "fulltext_excluded": int(_ft["excluded"]),
                "fulltext_included": int(_ft["included"]),
                "fulltext_awaiting": int(_ft["awaiting"]),
                "fulltext_conflicts_open": int(_ft.get("conflicts_open") or 0),
                "fulltext_excluded_by_reason": _ft["excluded_by_reason"]} if _ft else {}),
        },
        "included": {
            # UNE définition, toujours la même : le sous-ensemble pertinent. Le
            # dénominateur basculait sur `man_included` dès la première décision d'un
            # relecteur, si bien que la case passait de 467 à 1 dans la même réponse que
            # `fulltext_assessed: 467`, et un partenaire lisant l'API obtenait un
            # diagramme de flux qui ne se referme pas. Once the full-text stage has a vote,
            # the studies included are those it included, and the flow closes on its own
            # figures: assessed = excluded + included + awaiting (`eligibility`).
            "total_included": int(_ft["included"]) if _ft else evidence_total,
            **({"fulltext_awaiting": int(_ft["awaiting"])} if _ft else {}),
            "manually_included": man_included,
            "awaiting_assessment": pending,
            "screening_complete": screening_done,
            "screening_started": screening_started,
            "screened": screened,
            "to_screen": unique,
            "note": "" if screening_done
                    else say(f"Manual screening under way: {screened} judged out of {unique}.",
                             f"Screening manuel en cours : {screened} jugés sur {unique}."),
        },
    }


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
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Screening PRISMA pour un article d'un scénario utilisateur. La décision garde la clé
    qui l'a prise (`screened_by`, WP-39)."""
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
    with engine.begin() as conn:
        _write_ars_screening(conn, scenario_id, article_id, status, reason, notes,
                             by=actor_of(request))
    # Every decision teaches the double-blind queue (api/learning.py), once committed.
    from . import learning
    learning.schedule_retrain(scenario_id)
    return {"id": article_id, "status": status, "updated": True, "scope": "scenario"}


@app.post("/user-scenarios/{scenario_id}/articles/{article_id}/pico/extract")
def extract_user_scenario_article_pico(scenario_id: str, article_id: int, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Extraction PICO à la demande pour UN article d'un scénario utilisateur.

    Implémentation réelle (les endpoints GESICA `.../pico/extract` délèguent ici).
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
    return {"article_id": article_id, "pico": pico, "extracted": True, "pico_source": pico_source}


@app.get("/user-scenarios/{scenario_id}/articles/{article_id}/pico")
def get_user_scenario_article_pico(scenario_id: str, article_id: int) -> dict[str, Any]:
    """PICO d'un article dans un scénario utilisateur (lecture).

    Implémentation réelle (les endpoints GESICA `.../pico` délèguent ici)."""
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT ld.id, ld.title, ld.pico_json, ld.pico_extracted_at
            FROM literature_document ld
            JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
            WHERE ld.id = :aid
            LIMIT 1
        """), {"sid": scenario_id, "aid": article_id}).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail=say("Article not found in this scenario",
                                                        "Article non trouvé dans ce scénario"))
    pico = row["pico_json"] if isinstance(row["pico_json"], dict) else None
    return {
        "article_id": article_id,
        "title": row["title"],
        "pico": pico,
        "extracted": pico is not None,
        "pico_extracted_at": row["pico_extracted_at"].isoformat() if row.get("pico_extracted_at") else None,
    }
