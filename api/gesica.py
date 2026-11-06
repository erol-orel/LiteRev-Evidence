"""Built-in (GESICA) catalogue: metadata, listing and detail.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Query, Request
from sqlalchemy import text

from gesica_i18n import localize_gesica as _localize_gesica

from .core import _msg, app, asked_lang, engine, say, visible_scenarios_sql
from .scenario_store import (CORPUS_PAGE_DEFAULT, CORPUS_PAGE_MAX, capabilities_for, cross_encoder_enabled,
                             has_fulltext_chunk_sql, normalise_kind, screening_status_sql)

# `/gesica/stats` (a regex pass over every document of the library, behind a cache) and
# `/geoai4ei/stats` are gone with their client function: no screen called them (audit
# A7-24, WP-16).

# The catalogue (titles, descriptions, recommended actions, queries) lives in the
# database, as the system rows of `user_scenarios` in the GESICA folder. The two
# hand-written copies kept beside it (`GESICA_SCENARIO_METADATA` here and
# `gesica_scenario_enriched_metadata.py`) were read by tests only and are gone
# (audit A7-23); the English rendering is `gesica_i18n.GESICA_EN`.

GESICA_FOLDER_ID = "fld-gesica-main"


def _gesica_title(meta: dict[str, Any]) -> str:
    return str(meta.get("title") or meta.get("name") or meta.get("id") or "Scénario")


def _gesica_actions(meta: dict[str, Any]) -> list[str]:
    actions = meta.get("recommended_actions")
    if actions is None:
        actions = meta.get("recommended_action")
    if isinstance(actions, list):
        return actions
    if isinstance(actions, str) and actions.strip():
        return [actions]
    return []


def _get_db_gesica_scenario_or_404(scenario_id: str, conn=None) -> dict[str, Any]:
    sql = text("""
        SELECT *
        FROM user_scenarios
        WHERE id = :sid
          AND is_system = TRUE
          AND folder_id = :folder_id
    """)
    params = {"sid": scenario_id, "folder_id": GESICA_FOLDER_ID}
    if conn is None:
        with engine.connect() as _conn:
            row = _conn.execute(sql, params).mappings().first()
    else:
        row = conn.execute(sql, params).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail=say(f"Scenario '{scenario_id}' not found",
                                                        f"Scénario '{scenario_id}' non trouvé"))
    return _without_creator_address(dict(row))


def _without_creator_address(row: dict[str, Any]) -> dict[str, Any]:
    """Une ligne `SELECT *` de user_scenarios sans `created_ip` : l'adresse du poste qui a
    créé un scénario ne se lit que par la clé d'administration (api/admin.py), et ces lignes
    nourrissent des réponses publiques."""
    row.pop("created_ip", None)
    return row


def _list_db_gesica_scenarios(conn, who: Any = None) -> list[dict[str, Any]]:
    """The preset scenarios, those `who` may see (`visible_scenarios_sql`): all of them, for
    every key. They are shared showcases, read by every valid key and changed by the master
    key only (api/core.py, `scenario_refusal`)."""
    visible, vparams = visible_scenarios_sql(who, owner="owner_user_id", system="is_system")
    rows = conn.execute(text(f"""
        SELECT *
        FROM user_scenarios
        WHERE is_system = TRUE
          AND folder_id = :folder_id
          AND id <> 'unassigned'
          AND COALESCE(hidden, FALSE) = FALSE
          AND {visible}
        ORDER BY COALESCE(title, name, id) ASC
    """), {"folder_id": GESICA_FOLDER_ID, **vparams}).mappings().all()
    return [_without_creator_address(dict(r)) for r in rows]


@app.get("/gesica/scenarios")
def get_gesica_scenarios(lang: str | None = Query(None), request: Request = None) -> list[dict[str, Any]]:
    """
    Scénarios GESICA dynamiques : retourne les scénarios système stockés en base,
    enrichis avec les articles scientifiques associés depuis la DB (living evidence review).
    Les scénarios sont triés par nombre d'articles décroissant, puis alphabétiquement.
    `lang=en` rend le catalogue (titre, description, actions) en anglais.

    Toute clé valide les reçoit tous : ce sont des vitrines partagées, que toute clé lit et
    que seule la clé maîtresse modifie (api/core.py, `scenario_refusal`). La page d'accueil
    lit cette liste avec celle des scénarios de l'utilisateur : refusée (403), elle faisait
    échouer les deux.
    """
    with engine.connect() as conn:
        scenario_rows = _list_db_gesica_scenarios(conn, request)
        # Compteurs limités AUX scénarios listés : article_scenarios contient aussi les
        # liens de tous les scénarios utilisateur (des centaines de milliers de lignes
        # quand une recherche a « matché » large), qui n'ont rien à faire ici.
        sys_ids = [str(m["id"]) for m in scenario_rows]

        sql_counts = text("""
            SELECT ars.scenario_id, COUNT(DISTINCT ars.document_id) as article_count
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = ANY(CAST(:ids AS text[]))
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
            GROUP BY ars.scenario_id;
        """)
        db_counts = {row["scenario_id"]: row["article_count"]
                     for row in conn.execute(sql_counts, {"ids": sys_ids}).mappings().all()}

        sql_screening = text(f"""
            SELECT
                ars.scenario_id,
                COUNT(CASE WHEN {screening_status_sql('d', 'ars')} = 'included' THEN 1 END) as included_count,
                COUNT(CASE WHEN {screening_status_sql('d', 'ars')} = 'excluded' THEN 1 END) as excluded_count
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = ANY(CAST(:ids AS text[]))
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
            GROUP BY ars.scenario_id;
        """)
        screening_counts = {
            row["scenario_id"]: {"included": row["included_count"], "excluded": row["excluded_count"]}
            for row in conn.execute(sql_screening, {"ids": sys_ids}).mappings().all()
        }

        # Kappa par scénario : il n'existe pas de table `scenario_kappa_cache`
        # (aucun écrivain). Le kappa live est servi par l'endpoint dédié
        # /double-blind/kappa ; ici on ne fournit pas de valeur agrégée.
        kappa_scores: dict[str, Any] = {}

        # `relevant_articles` est VIDE, à dessein. Cette liste chargeait autrefois TOUS
        # les articles de TOUS les scénarios (y compris les scénarios utilisateur, non
        # listés ici) avec leur résumé, en UNE requête : un seul scénario dont la
        # recherche lexicale avait apparié 238 000 documents suffisait à faire dépasser
        # la minute - et la mémoire - à cette route, que l'interface appelle au
        # chargement de CHAQUE page. Réponse observée en production : 502 sur
        # /api/gesica/scenarios, « Failed to load scenarios ». Le front n'affiche
        # d'ailleurs pas cette liste (App.tsx : `false && scenario.relevantArticles…`) ;
        # les articles d'un scénario se lisent, paginés, sur /gesica/scenarios/{id}/corpus.
        result = []
        for meta in scenario_rows:
            meta = _localize_gesica(meta, lang or asked_lang())
            scenario_id = str(meta["id"])
            title = _gesica_title(meta)
            article_count = int(db_counts.get(scenario_id, 0) or 0)
            sc = screening_counts.get(scenario_id, {"included": 0, "excluded": 0})

            articles: list[dict[str, Any]] = []

            result.append({
                "id": scenario_id,
                "name": title,
                "title": title,
                "label_short": meta.get("label_short"),
                "description": meta.get("description") or "",
                "cluster": meta.get("cluster") or "",
                "article_count": article_count,
                "included_count": int(sc["included"] or 0),
                "excluded_count": int(sc["excluded"] or 0),
                "kappa_score": kappa_scores.get(scenario_id),
                "hidden": bool(meta.get("hidden", False)),
                "recommended_actions": _gesica_actions(meta),
                "relevant_articles": articles,
                "living_evidence_note": (
                    _msg(lang,
                         f"Living Evidence Review · {article_count} articles indexés. Mis à jour automatiquement à chaque ingestion.",
                         f"Living Evidence Review · {article_count} articles indexed. Updated automatically with every ingestion.")
                    if article_count > 0
                    else _msg(lang,
                              "Aucun article indexé pour ce scénario. En attente d'ingestion de nouvelles sources.",
                              "No article indexed for this scenario yet. Waiting for new sources to be ingested.")
                )
            })

        result.sort(key=lambda x: (-x["article_count"], x["title"]))
    return result


# ─────────────────────────────────────────────────────────────────────────────
# GESICA Scenario Detail Endpoints (Phase 2 : Refonte interface)
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/gesica/scenarios/{scenario_id}/detail")
def get_scenario_detail(scenario_id: str, lang: str | None = Query(None)) -> dict[str, Any]:
    """
    Retourne toutes les informations enrichies d'un scénario :
    - Métadonnées de base (titre, description, cluster, actions recommandées)
    - Queries booléennes PubMed et requêtes NL pour la recherche sémantique
    - Prompt d'extraction d'évidence spécifique au scénario
    - Informations sur le modèle IA (algorithme, variables, fréquence de mise à jour)
    - Seuils d'alerte vert/orange/rouge
    `lang=en` (ou l'en-tête X-LiteRev-Lang) rend le titre, la description, les actions, le
    contexte clinique et les mots-clés du catalogue en anglais.

    The one detail of a built-in scenario, under either URL: `/user-scenarios/{id}/detail`
    serves it for a built-in (api/scenarios.py). It carries the scenario's `kind` and its
    `capabilities`, read as a user scenario's are (`capabilities_for`), so that the page shows
    the tabs the scenario has.
    """
    with engine.connect() as conn:
        meta = _localize_gesica(_get_db_gesica_scenario_or_404(scenario_id, conn), lang or asked_lang())
        # A full text held: the stored flag (`has_fulltext_chunk`), never a probe per row.
        stats = conn.execute(text(f"""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN {has_fulltext_chunk_sql('d')} THEN 1 ELSE 0 END) AS with_fulltext,
                COUNT(DISTINCT d.year) AS years_covered,
                COUNT(DISTINCT d.journal) AS journals_count,
                MIN(d.year) FILTER (WHERE d.year BETWEEN 1800 AND EXTRACT(YEAR FROM CURRENT_DATE)::int) AS year_min,
                MAX(d.year) FILTER (WHERE d.year BETWEEN 1800 AND EXTRACT(YEAR FROM CURRENT_DATE)::int) AS year_max
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
        """), {"sid": scenario_id}).mappings().first()
    return {
        "id": scenario_id,
        "title": _gesica_title(meta),
        "description": meta.get("description") or "",
        "cluster": meta.get("cluster") or "",
        "recommended_actions": _gesica_actions(meta),
        "boolean_queries": meta.get("boolean_queries") or [],
        "nl_queries": meta.get("nl_queries") or [],
        "evidence_extraction_prompt": meta.get("evidence_extraction_prompt") or "",
        "model_info": meta.get("model_info") or {},
        "alert_thresholds": meta.get("alert_thresholds") or {},
        "databases": meta.get("required_databases") or [],
        "outcome_definition": meta.get("outcome_definition") or "",
        "variables_detail": meta.get("variables_detail") or {},
        "keywords": meta.get("keywords") or [],
        "clinical_rationale": meta.get("clinical_rationale") or "",
        "corpus_stats": {
            "total": int(stats["total"] or 0),
            "with_fulltext": int(stats["with_fulltext"] or 0),
            "years_covered": int(stats["years_covered"] or 0),
            "journals_count": int(stats["journals_count"] or 0),
            "year_min": stats["year_min"],
            "year_max": stats["year_max"],
        },
        "is_user_scenario": False,
        "is_system": True,
        "kind": normalise_kind(meta.get("kind")),
        "capabilities": sorted(capabilities_for(meta.get("kind"))),
        # Comme le détail d'un scénario utilisateur : la page ne montre rien du rerank
        # tant que l'interrupteur du cross-encoder est éteint.
        "cross_encoder_enabled": cross_encoder_enabled(),
    }


@app.get("/gesica/scenarios/{scenario_id}/corpus")
def get_scenario_corpus(
    scenario_id: str,
    # Les MÊMES bornes que la route déléguée : sans elles, ce jumeau servait le corpus
    # entier à qui omettait `limit` (cf. CORPUS_PAGE_MAX dans scenario_store).
    limit: int = Query(CORPUS_PAGE_DEFAULT, ge=1, le=CORPUS_PAGE_MAX),
    offset: int = Query(0, ge=0),
    year_from: int | None = None,
    year_to: int | None = None,
    fulltext_only: bool = False,
    source: str | None = None,
    threshold: float | None = None,
    # "Load more" asks every scenario's later page this way (scenarioBase): passed on,
    # so that the alias answers it as its twin does.
    page_only: bool = False,
    # The corpus filters on a record's own properties (api/bulk_screening.py), passed on.
    with_abstract: bool = False,
    language: str | None = None,
    no_fulltext: bool = False,
    # The concept filter and the ids of the whole view (api/concept_table.py), passed on.
    concepts: str | None = None,
    concept_mode: str = "any",
    ids_only: bool = False,
) -> dict[str, Any]:
    """Delegue a l'implementation user-scenario unifiee (pipeline unique).

    PAR MOTS-CLÉS, et en passant explicitement ce que cette route n'expose pas. L'appel
    positionnel laissait aux paramètres suivants leur valeur par défaut, et celle
    d'`abstract_chars` est un objet `Query(None, ge=0, le=20000)` : FastAPI le résout
    quand il sert la route lui-même, personne ne le résout pour un appel direct. L'objet
    n'est pas None, la requête SQL partait donc en `LEFT(d.abstract, :abstract_chars)` et
    `int(Query(...))` levait : 500 sur cette route pour tous les scénarios, depuis la
    découpe de main.py en modules (#271, 15 septembre)."""
    from .scenarios import get_user_scenario_corpus  # lazy: scenarios is loaded after this module
    return get_user_scenario_corpus(
        scenario_id, limit=limit, offset=offset, year_from=year_from, year_to=year_to,
        fulltext_only=fulltext_only, source=source, threshold=threshold, abstract_chars=None,
        page_only=page_only, with_abstract=with_abstract, language=language, no_fulltext=no_fulltext,
        concepts=concepts, concept_mode=concept_mode, ids_only=ids_only)


def _get_scenario_name(scenario_id: str) -> str:
    """Retourne le nom lisible d'un scénario (user ou GESICA)."""
    if scenario_id.startswith("usr-"):
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT name FROM user_scenarios WHERE id = :id"
            ), {"id": scenario_id}).mappings().first()
        return row["name"] if row else scenario_id
    # GESICA : utiliser la DB
    try:
        meta = _get_db_gesica_scenario_or_404(scenario_id)
        return _gesica_title(meta)
    except Exception:
        return scenario_id
