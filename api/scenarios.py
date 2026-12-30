"""User scenarios: table, CRUD, folders, detail, corpus, jobs, counts, activity.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import os
import re
import threading
from typing import Any
from urllib.parse import parse_qsl, urlencode

from fastapi import Body, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import text

from .core import (SCENARIO_OWNER, _msg, _norm_lang, actor_of, app, caller_of, client_ip, engine,
                   logger, redact_keys, require_api_key, register_job_registry, say, scenario_role,
                   visible_scenarios_sql)
from .documents import _strategy_is_degraded
from .eligibility import (ELIGIBILITY_CHECKS, design_key_sql, eligibility_checks_sql,
                          eligibility_filter_sql, eligibility_text, normalise_eligibility, record_eligibility)
from .notices import with_notices
from .scenario_store import (
    CORPUS_IDS_MAX,
    CORPUS_LANGUAGE_FILTERS,
    CORPUS_PAGE_DEFAULT,
    CORPUS_PAGE_MAX,
    KIND_PREDICTIVE,
    KIND_REVIEW,
    KINDS,
    NEW_SCENARIO_KIND,
    STEP_ORDER,
    _get_user_scenario_or_404,
    corpus_search_ids_sql,
    corpus_search_terms,
    corpus_filter_conditions,
    cross_encoder_enabled,
    delete_scenario_children,
    has_abstract_sql,
    has_fulltext_chunk_sql,
    human_work_sql,
    mark_scenario_deleted,
    new_scenario_profile,
    normalise_kind,
    normalise_profile,
    pending_embedding_sql,
    pending_steps,
    pipeline_enrich_gate,
    relevance_order_sql,
    relevant_gate_sql,
    scenario_capabilities,
    scenario_counts,
    scenario_threshold_info,
    screening_status_sql,
    to_screen_sql,
    undecided_sql,
    set_scenario_exclude_preprints,
    set_scenario_search_option,
    unmark_scenario_deleted,
)
from .schema_boot import (INTERRUPTED_STEP, STARTUP_DDL_LOCK_TIMEOUT, _exec_ddl_isolated, budget_resume_decision_sql,
                          budget_resume_sql, interrupted_message, record_tombstone,
                          relaunch_new_scenario_hours)
from .search import (
    LIVE_MAX_PER_SOURCE,
    _combined_query_text,
    _facet_ops,
    _generate_search_strategy,
    _load_prisma_identification,
    _looks_boolean,
    _normalize_sub_queries,
    _strategy_to_store,
    excludes_preprints,
    source_counters,
)
from .alerts import _clean_email, _ensure_alert_subscription, alert_address_refusal
from .concept_table import (check_concept_mode, concept_filter_sql, ensure_scenario_concepts,
                            parse_concept_param, scenario_synonyms)

# ─────────────────────────────────────────────────────────────────────────────
# USER SCENARIOS : Recherches sauvegardées persistées en base
# ─────────────────────────────────────────────────────────────────────────────
# Chaque recherche sauvegardée devient un vrai scénario utilisateur avec :
#   - son propre corpus (articles ingérés via PubMed)
#   - tous les onglets du ScenarioDetailPage (corpus, PICO, screening, RAG, etc.)
#   - un ID de la forme "usr-<uuid4_court>"
# ─────────────────────────────────────────────────────────────────────────────

# `article_scenarios`, le lien N-N document ↔ scénario, naît au démarrage, en tête du DDL
# de api/schema_boot.py (ARTICLE_SCENARIOS_DDL), avant les colonnes que ses blocs lui
# ajoutent : sur une base neuve, ces blocs la trouvaient absente et se sautaient.


def _ensure_user_scenarios_table() -> None:
    """Crée la table user_scenarios et user_scenario_folders si elles n'existent pas.
    `article_scenarios`, que les ALTER plus bas visent aussi, existe déjà : elle naît en tête
    du DDL de api/schema_boot.py, qui précède ce module."""
    with engine.begin() as conn:
        # Les CREATE TABLE IF NOT EXISTS d'une table qui existe ne prennent aucun verrou de
        # table ; la limite borne le cas d'une base neuve à moitié créée (audit, décembre 2026).
        conn.execute(text(f"SET LOCAL lock_timeout = '{STARTUP_DDL_LOCK_TIMEOUT}'"))
        # Table des dossiers
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS user_scenario_folders (
                id          VARCHAR(40)  PRIMARY KEY,
                name        VARCHAR(255) NOT NULL,
                color       VARCHAR(20)  DEFAULT '#6366f1',
                sort_order  INTEGER      DEFAULT 0,
                created_at  TIMESTAMP    DEFAULT NOW()
            )
        """))
        # Table des scénarios (avec folder_id optionnel)
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS user_scenarios (
                id          VARCHAR(40)  PRIMARY KEY,
                name        VARCHAR(255) NOT NULL,
                query       TEXT         NOT NULL,
                mode        VARCHAR(20)  NOT NULL DEFAULT 'hybrid',
                filters     JSONB        NOT NULL DEFAULT '{}',
                result_count INTEGER     DEFAULT 0,
                pinned      BOOLEAN      DEFAULT FALSE,
                folder_id   VARCHAR(40)  REFERENCES user_scenario_folders(id) ON DELETE SET NULL,
                created_at  TIMESTAMP    DEFAULT NOW(),
                updated_at  TIMESTAMP    DEFAULT NOW()
            )
        """))
        # Colonnes du pipeline d'ingestion/populate (sur tables préexistantes).
        # NB : exécutées hors de cette transaction, une par une (cf. _exec_ddl_isolated),
        # pour qu'un ALTER en échec n'annule pas les CREATE TABLE ci-dessus.
        _pipeline_ddl = (
            # folder_id si la table existait déjà sans cette colonne. Ici et non dans la
            # transaction ci-dessus : `_exec_ddl_isolated` ne l'envoie que si la colonne
            # manque, et sous lock_timeout ; envoyé à chaque démarrage, cet ALTER prenait un
            # verrou ACCESS EXCLUSIVE sur user_scenarios sans limite (audit, décembre 2026).
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS folder_id VARCHAR(40) "
            "REFERENCES user_scenario_folders(id) ON DELETE SET NULL",
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS populate_status VARCHAR(20)",
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_status VARCHAR(20)",
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_step VARCHAR(80)",
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_progress INTEGER DEFAULT 0",
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_started_at TIMESTAMP",
            # Langue de l'interface qui a lancé le dernier populate/pipeline : un job
            # interrompu par un redémarrage est relancé dans la même langue.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_lang VARCHAR(8)",
            # Combien de fois le démarrage a relancé un pipeline ou une recherche interrompus :
            # au-delà de PIPELINE_RESTART_BUDGET le scénario est marqué failed au lieu d'être
            # relancé encore (audit A4-05). Remis à zéro par un pipeline qui finit.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_restarts INTEGER DEFAULT 0",
            # Quand les étapes payantes d'un pipeline ont été refusées par le plafond quotidien
            # de dépense OpenAI (llm_usage.LLM_DAILY_COST_BUDGET_USD) : le pipeline d'un
            # scénario neuf est relancé une fois le lendemain
            # (schema_boot.relaunch_budget_paused_pipelines), celui d'un scénario existant
            # attend qu'on le relance. Effacée au lancement suivant et par un pipeline qui finit.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_budget_paused_at TIMESTAMPTZ",
            # Ce qui a refusé ces étapes, lu avec la marque ci-dessus et seulement avec elle :
            # `ceiling` (NULL avant cette colonne), le plafond, qui reprend le lendemain ;
            # `brake`, le frein d'urgence du panneau d'administration (OPENAI_PAUSED), qui
            # reprend dès qu'il est relâché, quel que soit le jour.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_budget_paused_by VARCHAR(16)",
            # `pipeline_budget_resumes_alone`, la décision prise à ce refus (reprendra-t-il
            # seul ?), est créée À PART, avec son rattrapage : cf. _ensure_budget_resumes_alone.
            # Une recherche qu'un redémarrage a coupée et n'a pas relancée (scénario existant,
            # schema_boot._mark_orphan_stopped) : la carte le dit. Effacée par la recherche ou
            # le pipeline suivants. Le pipeline interrompu, lui, a `pipeline_step`.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS populate_interrupted_at TIMESTAMPTZ",
            # `pipeline_done_at` (la fin du dernier pipeline complet allé au bout) est créée À
            # PART, avec son rattrapage : cf. _ensure_pipeline_done_at, juste après. L'ajouter
            # ici la créerait avant lui, qui la trouverait présente et ne rattraperait rien.
            # Ce que le dernier pipeline FINI, et qui a produit ses sorties, a lu (question,
            # seuil, langue, nature : `pipeline_run_sha`), écrit avec `pipeline_done_at` : un
            # épinglage qui ne change rien n'en relance pas un identique (audit A4-22). Il
            # n'est pas écrit quand le sous-ensemble pertinent a bougé après que le passage a
            # commencé à le lire (cf. pipeline._sha_of_what_was_read).
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_done_sha VARCHAR(40)",
            # L'heure de la base à laquelle ce passage a commencé à LIRE le sous-ensemble
            # pertinent (pipeline._pipeline_read_mark), écrite et effacée avec son empreinte :
            # l'épinglage compare le dernier mouvement du corpus à elle, et non à la fin du
            # passage. Un mouvement daté pendant le passage mais visible seulement après sa
            # fin (une recherche relancée, dont la transaction de liens finit après la sienne)
            # est ainsi un mouvement que le passage n'a pas lu (revue de l'intégration de WP-08).
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_done_read_at TIMESTAMP",
            # The record of the last pass (pipeline._run_user_scenario_full_pipeline): its steps
            # and what it read, written at each of its steps. A resume reads it after a restart,
            # when the job in memory has gone with the process (scenario_store.resume_point).
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_pass JSONB",
            # The resume a pass owes ({from, why, at, fruitless}), or NULL: cut by a restart
            # (`restart`, written at shutdown) or by the AI provider (`provider`, written at its
            # end), it resumes by itself from that step (schema_boot._relaunch_orphans,
            # schema_boot.resume_cut_pipelines). Cleared by the next pass and by every launch.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_resume JSONB",
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS article_count INTEGER DEFAULT 0",
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS search_strategy JSONB",
            # The review's eligibility criteria, as the creation wizard asked them (api/eligibility.py,
            # `normalise_eligibility`): the period, the languages, the study designs. NULL for a
            # review created otherwise, which has none said.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS eligibility JSONB",
            # La MÊME question écrite en une phrase, pour les deux scores de pertinence :
            # ni un plongement ni un cross-encoder ne lisent une stratégie booléenne de
            # 3 000 caractères (cf. SCORING_QUESTION_MAX_CHARS, api/search.py). NULL dit
            # que personne ne l'a posée, et les scores lisent alors la requête, comme
            # avant : c'est l'état de tout scénario antérieur à ce changement.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS scoring_question TEXT",
            # Qui l'a écrite : `model`, `reviewer`, ou `query` quand la requête était déjà
            # une phrase. Un relecteur doit savoir si régénérer lui coûte la sienne.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS scoring_question_by VARCHAR(16)",
            # Chiffres PRISMA « identification » du dernier populate / rebuild (enregistrements
            # par source, doublons, uniques) - cf. _prisma_identification_figures.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS prisma_identification JSONB",
            # Clustering persisté en base (sinon perdu au redémarrage du serveur)
            "ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS cluster_id INTEGER",
            "ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS cluster_label TEXT",
            # Score d'un cross-encoder (rerank Cohere) - précision supérieure au
            # cosinus pour ORDONNER le sous-ensemble pertinent (sélection = cosinus
            # >= seuil ; ordre = rerank_score quand présent).
            "ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS rerank_score FLOAT",
            # La DATE DU LIEN d'un article à un scénario, posée par défaut à l'insertion :
            # les alertes décident par elle de ce qui est nouveau (api/alerts.py). La
            # colonne existait sans que rien ne l'écrive, et un article déjà en
            # bibliothèque lié plus tard au scénario n'était jamais signalé.
            #
            # ATTENTION, LE TYPE DIFFÈRE EN PRODUCTION : la colonne y préexiste en
            # TIMESTAMPTZ, et `ADD COLUMN IF NOT EXISTS` ne la convertit pas. Une base
            # neuve (les tests, un poste local) l'obtient donc NAÏVE et la production
            # AVEC FUSEAU, tandis que les dates de `scenario_settings` sont naïves
            # partout. Comparer les deux en Python lève TypeError : c'est ce qui a mis
            # `GET /user-scenarios/{id}/outputs` en 500 sur tous les scénarios dont le
            # seuil avait été réglé, et seulement là. Toute comparaison côté Python
            # normalise d'abord (cf. `_naive` dans api/outputs.py, et le même piège
            # documenté dans `_process_alert_digests`).
            "ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS assigned_at TIMESTAMP",
            "ALTER TABLE article_scenarios ALTER COLUMN assigned_at SET DEFAULT now()",
            # Les essais du score sémantique (`score_attempts`, `score_failed_reason`)
            # naissent avec la table des balayages de score : schema_boot._ensure_scoring_tables.
            # Borne anti « lot empoisonné » : nb d'échecs d'embedding pour un chunk.
            # Au-delà de 3, il est exclu du worker / du compteur « en attente » / de
            # /admin/embed-pending - sinon un chunk que l'API refuse (contenu invalide)
            # resterait « en attente » à l'infini et serait ré-essayé chaque cycle.
            "ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS embedding_attempts INTEGER DEFAULT 0",
            # Recherche multi-sous-requêtes : liste [{"kind":"boolean"|"natural",
            # "text":...}] + combinateur ("union" = OU, "intersection" = ET) entre
            # leurs ensembles de résultats. NULL = recherche mono-requête classique
            # (colonnes query/mode) → comportement inchangé.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS sub_queries JSONB",
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS combinator VARCHAR(12)",
            # Propriétaire (email) : living review + alertes email par utilisateur.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS owner_email VARCHAR(255)",
            # The owner's switch "Watch this review every day" (api/scheduled_jobs.py,
            # `set_living_watch`): the living review reads the reviews with an address
            # subscribed (`owner_email`) OR this, so an owner who wants no e-mail is watched
            # too. A constant default: no table rewrite.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS living_watch BOOLEAN DEFAULT FALSE",
            # La NATURE de la question. Toute question n'appelle pas un modèle : une
            # revue de littérature se termine par une synthèse, et la moitié
            # prédictive de l'application ne lui sert à rien - elle lui coûte même un
            # passage de modèle par scénario, qui fabrique des variables candidates
            # que personne n'ajustera (cf. api/pipeline.py, étape « variables »).
            # NULL = l'ancien comportement, tout est disponible : aucune ligne
            # existante ne change, et rien n'est caché sur la foi d'une devinette.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS kind VARCHAR(20)",
            # Le profil d'extraction (scenario_store, PROFILES) : one_health, le gabarit
            # T2.4 / T4.5 du groupe qui l'a demandé, ou generic, la fiche d'étude commune
            # et la grille de la revue. Fixé à la création par la clé qui crée ; NULL pour
            # les revues d'avant, qui restent One Health : rien de ce qu'elles tiennent
            # ne change.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS extraction_profile VARCHAR(16)",
            # Provenance d'une recherche enregistrée : l'adresse du poste qui l'a
            # créée, à côté de la date et de l'heure que porte déjà created_at.
            # 45 signes : la plus longue écriture d'une adresse IPv6. NULL pour tout
            # ce qui n'a pas de requête derrière (amorçage de démonstration, scripts)
            # et pour les lignes antérieures à la colonne : l'inconnu se dit, il ne
            # s'invente pas.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS created_ip VARCHAR(45)",
            # Le MODE de la recherche, quand il y en avait deux : NULL ou 'standard' (au
            # plus LIVE_MAX_PER_SOURCE notices par source, par pertinence), 'exhaustive'
            # (toutes les notices que chaque base appariant le booléen renvoie). Toute
            # recherche est exhaustive depuis le 13 octobre 2026 : l'API ne lit plus cette
            # colonne, gardée pour les bases et les scripts qui l'ont. La carte PRISMA de
            # chaque recherche porte son propre mode.
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS search_mode VARCHAR(16)",
            # The scenario a copy was made from (`POST /user-scenarios/{id}/duplicate`), kept
            # after the original is deleted: a copy shares its original's query by design, and
            # neither may be taken for a repeat of the same search (the purge of duplicate
            # searches, the upsert of a search run again, the list's grouping).
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS duplicated_from VARCHAR(40)",
            "CREATE INDEX IF NOT EXISTS ix_user_scenarios_owner ON user_scenarios (owner_email)",
            # Les trois colonnes du catalogue des scénarios intégrés (`is_system`, `hidden`,
            # `title`) ne sont plus créées : le catalogue a été retiré le 7 novembre 2026, et
            # rien ne les lit. Une base qui les a les garde (aucun DROP), sans effet.
            # Les clés par utilisateur (api/core.py, `access_refusal`) : le propriétaire d'un
            # scénario et d'un dossier. NULL : la clé maîtresse seule les voit, ce que sont
            # tous les scénarios d'avant les clés, jusqu'à ce que le panneau d'administration
            # en donne un à un utilisateur.
            """CREATE TABLE IF NOT EXISTS api_users (
                id           VARCHAR(40)  PRIMARY KEY,
                name         VARCHAR(255) NOT NULL,
                email        VARCHAR(255),
                key_hash     CHAR(64)     NOT NULL UNIQUE,
                key_prefix   VARCHAR(16)  NOT NULL,
                created_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
                last_used_at TIMESTAMPTZ,
                revoked_at   TIMESTAMPTZ
            )""",
            "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS owner_user_id VARCHAR(40)",
            "ALTER TABLE user_scenario_folders ADD COLUMN IF NOT EXISTS owner_user_id VARCHAR(40)",
            "CREATE INDEX IF NOT EXISTS ix_user_scenarios_owner_user ON user_scenarios (owner_user_id)",
            # Une clé qui ne fait que lire (la visite publique de démonstration) : toute
            # requête autre qu'une lecture est refusée 403 (api/core.py, `access_refusal`).
            "ALTER TABLE api_users ADD COLUMN IF NOT EXISTS read_only BOOLEAN NOT NULL DEFAULT FALSE",
            # Les aperçus qu'une clé essaie avant tout le monde (api/core.py, `KNOWN_PREVIEWS`) :
            # ce que l'interface montre, jamais ce que le serveur permet.
            "ALTER TABLE api_users ADD COLUMN IF NOT EXISTS previews TEXT[] NOT NULL DEFAULT '{}'",
            # Les rôles d'une revue (api/core.py, `scenario_role` ; api/members.py) : une clé
            # reçue par invitation (`guest`) ne travaille que dans les revues où elle est
            # invitée, et garde qui l'a invitée.
            "ALTER TABLE api_users ADD COLUMN IF NOT EXISTS guest BOOLEAN NOT NULL DEFAULT FALSE",
            "ALTER TABLE api_users ADD COLUMN IF NOT EXISTS invited_by VARCHAR(40)",
            """CREATE TABLE IF NOT EXISTS scenario_members (
                scenario_id  VARCHAR(40)  NOT NULL,
                user_id      VARCHAR(40)  NOT NULL,
                role         VARCHAR(16)  NOT NULL CHECK (role IN ('reviewer', 'viewer')),
                added_by     VARCHAR(40),
                created_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
                PRIMARY KEY (scenario_id, user_id)
            )""",
            "CREATE INDEX IF NOT EXISTS ix_scenario_members_user ON scenario_members (user_id)",
            """CREATE TABLE IF NOT EXISTS scenario_invitations (
                id           BIGSERIAL    PRIMARY KEY,
                scenario_id  VARCHAR(40)  NOT NULL,
                token_hash   CHAR(64)     NOT NULL UNIQUE,
                role         VARCHAR(16)  NOT NULL CHECK (role IN ('reviewer', 'viewer')),
                label        VARCHAR(120),
                created_by   VARCHAR(40),
                created_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
                expires_at   TIMESTAMPTZ  NOT NULL,
                accepted_by  VARCHAR(40),
                accepted_at  TIMESTAMPTZ,
                revoked_at   TIMESTAMPTZ
            )""",
            "CREATE INDEX IF NOT EXISTS ix_scenario_invitations_scenario ON scenario_invitations (scenario_id)",
        )
        # Cache PERSISTANT des stratégies booléennes : même requête (clé normalisée) →
        # MÊME booléen, de façon déterministe, à travers les requêtes, les redémarrages
        # et les workers. Élimine la divergence « Main 57 vs sous-requête 56 » (deux
        # traductions LLM concurrentes de la même phrase). Voir _generate_search_strategy.
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS search_strategy_cache (
                query_key   TEXT       PRIMARY KEY,
                strategy    JSONB      NOT NULL,
                created_at  TIMESTAMP  DEFAULT NOW()
            )
        """))
    # Les ALTER/INDEX en dernier, isolés : ils portent sur des tables qui peuvent ne pas
    # exister encore sur une base neuve, et leur échec ne doit rien annuler.
    _failed = _exec_ddl_isolated(_pipeline_ddl, "_ensure_user_scenarios_table")
    if _failed:
        logger.warning(f"_ensure_user_scenarios_table: {len(_failed)} DDL ignorée(s) - "
                       f"la base est peut-être incomplète : {_failed[:3]}")
    _ensure_pipeline_done_at()
    _ensure_budget_resumes_alone()
    logger.info("Tables user_scenarios et user_scenario_folders vérifiées/créées.")


#: Les artefacts que dépose un pipeline fini, lus par le rattrapage de `pipeline_done_at`
#: quand ils existent (`scenario_settings` et ses colonnes naissent avant, dans
#: api/schema_boot.py ; une base plus ancienne peut ne pas les avoir toutes).
#: Ceux qu'écrit seulement un passage payant (le pipeline, ou la même génération demandée
#: depuis son onglet) : le rapport narratif, les actions recommandées, les variables.
#: Preuve d'un pipeline allé au bout, quel que soit l'âge du scénario.
_PIPELINE_RUN_ARTEFACT_COLUMNS = ("evidence_brief_llm_json", "recommended_actions_json", "variables_json")
#: Ceux qu'écrivent la recherche (le clustering) et l'ouverture de l'onglet Preuves (le
#: portrait, sans appel payant), AVANT tout pipeline : preuve seulement pour un scénario
#: créé il y a plus de RELAUNCH_NEW_SCENARIO_HOURS heures.
_SEARCH_ARTEFACT_COLUMNS = ("clustering_json", "evidence_brief_json")
_PIPELINE_ARTEFACT_COLUMNS = _PIPELINE_RUN_ARTEFACT_COLUMNS + _SEARCH_ARTEFACT_COLUMNS


def _ensure_pipeline_done_at() -> str:
    """La colonne `user_scenarios.pipeline_done_at`, et son rattrapage, UNE fois.

    Elle dit qu'un scénario a déjà fini un pipeline complet, donc qu'il n'est plus neuf : un
    redémarrage ne relance que les pipelines et les recherches des scénarios neufs (cf.
    schema_boot._relaunch_orphans). `_persist_pipeline_end` l'écrit quand un pipeline finit
    « done » sans que le plafond quotidien ait refusé ses étapes payantes.

    Les scénarios d'avant la colonne n'ont pas d'horodatage : ceux dont `pipeline_status`
    est « done », ou qui portent un artefact de pipeline (un brief, un clustering, des
    actions recommandées, des variables), reçoivent leur `updated_at` (à défaut, maintenant).
    Un artefact qu'écrit seulement un passage payant (`_PIPELINE_RUN_ARTEFACT_COLUMNS` : le
    rapport narratif, les actions, les variables) le prouve quel que soit l'âge du
    scénario : un scénario de 20 heures dont le premier pipeline a fini, et dont on relance
    « Tout recalculer » une heure avant le déploiement (statut « running »), a fini un
    pipeline complet ; lu comme neuf, il était relancé, pipeline payant complet, à ce
    déploiement et à chaque redémarrage suivant jusqu'à ses 48 heures. Ceux qu'écrivent la
    recherche et l'onglet Preuves AVANT tout pipeline (`_SEARCH_ARTEFACT_COLUMNS` : le
    clustering, le portrait) ne valent preuve que pour un scénario créé il y a plus de
    RELAUNCH_NEW_SCENARIO_HOURS heures : sans cette borne, un scénario créé une heure avant
    le déploiement, sa recherche finie et son premier pipeline en cours, passait pour
    existant et n'était pas relancé, à ce déploiement-là précisément. Pour un plus vieux, la
    borne d'âge le rend existant de toute façon, et l'artefact ne fait que dater la colonne.
    Le rattrapage tourne dans la MÊME transaction que l'ajout de la colonne, et seulement
    quand elle manque : il ne passe qu'une fois. Repassé plus tard, il ferait d'un scénario
    neuf arrêté par le plafond (statut « done », un clustering déjà écrit) un scénario
    existant, que ni le démarrage ni le lendemain ne relanceraient. Une soixantaine de
    lignes, une sous-requête par clé primaire de `scenario_settings` : rien qui pèse.

    Renvoie « present », « backfilled » ou « failed » (la colonne est alors posée sans
    rattrapage : un scénario de plus de RELAUNCH_NEW_SCENARIO_HOURS heures n'est jamais neuf,
    donc l'enjeu se limite aux scénarios des deux derniers jours)."""
    _probe = ("SELECT column_name FROM information_schema.columns "
              "WHERE table_schema = current_schema() AND table_name = :t AND column_name = ANY(:cols)")
    try:
        with engine.connect() as conn:
            if conn.execute(text(_probe), {"t": "user_scenarios", "cols": ["pipeline_done_at"]}).first():
                return "present"
        with engine.begin() as conn:
            artefacts = [r[0] for r in conn.execute(text(_probe), {
                "t": "scenario_settings", "cols": list(_PIPELINE_ARTEFACT_COLUMNS)})]
            conn.execute(text("ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_done_at TIMESTAMP"))
            evidence = ["us.pipeline_status = 'done'"]
            _run_cols = sorted(c for c in artefacts if c in _PIPELINE_RUN_ARTEFACT_COLUMNS)
            _search_cols = sorted(c for c in artefacts if c in _SEARCH_ARTEFACT_COLUMNS)
            if _run_cols:
                evidence.append(
                    "EXISTS (SELECT 1 FROM scenario_settings ss WHERE ss.scenario_id = us.id AND ("
                    + " OR ".join(f"ss.{c} IS NOT NULL" for c in _run_cols) + "))")
            if _search_cols:
                evidence.append(
                    "((us.created_at IS NULL OR us.created_at < LOCALTIMESTAMP - make_interval(hours => :new_hours))"
                    " AND EXISTS (SELECT 1 FROM scenario_settings ss WHERE ss.scenario_id = us.id AND ("
                    + " OR ".join(f"ss.{c} IS NOT NULL" for c in _search_cols) + ")))")
            n = conn.execute(text(f"""
                UPDATE user_scenarios us
                SET pipeline_done_at = COALESCE(us.updated_at, LOCALTIMESTAMP)
                WHERE us.pipeline_done_at IS NULL AND ({' OR '.join(evidence)})
            """), {"new_hours": relaunch_new_scenario_hours()}).rowcount or 0
        logger.warning(f"pipeline_done_at : colonne créée, {n} scénario(s) déjà allés au bout d'un "
                       f"pipeline rattrapé(s) (statut « done » ou artefact : {sorted(artefacts) or 'aucun'}).")
        return "backfilled"
    except Exception as _e:                                    # noqa: BLE001 - jamais bloquant
        logger.warning(f"_ensure_pipeline_done_at : rattrapage impossible ({_e}) ; colonne posée seule.")
        _exec_ddl_isolated(["ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_done_at TIMESTAMP"],
                           "_ensure_pipeline_done_at")
        return "failed"


def _ensure_budget_resumes_alone() -> str:
    """La colonne `user_scenarios.pipeline_budget_resumes_alone`, et son rattrapage, UNE fois.

    Elle porte la décision prise au refus du plafond quotidien ou du frein du panneau, écrite
    avec `pipeline_budget_paused_at` par la fin du pipeline : le scénario était-il neuf à cet
    instant, donc son pipeline reprend-il seul (schema_boot.budget_resume_sql) ? Sans elle,
    la décision se recalculait à chaque lecture avec l'âge du moment
    (RELAUNCH_NEW_SCENARIO_HOURS), et un changement de cet âge depuis le panneau relançait, au
    cycle suivant du worker, des pipelines que leurs cartes disaient à relancer à la main.

    Le rattrapage fige, dans la MÊME transaction que l'ajout de la colonne, la décision des
    pipelines qui attendent déjà, avec l'âge en vigueur à ce démarrage : ce que leurs cartes
    disaient jusque-là. Il ne passe qu'une fois. Renvoie « present », « backfilled » ou
    « failed » (la colonne est alors posée sans rattrapage, et une marque sans décision relit
    la règle avec l'âge du moment, comme avant)."""
    _probe = ("SELECT column_name FROM information_schema.columns "
              "WHERE table_schema = current_schema() AND table_name = 'user_scenarios' "
              "AND column_name = 'pipeline_budget_resumes_alone'")
    _ddl = "ALTER TABLE user_scenarios ADD COLUMN IF NOT EXISTS pipeline_budget_resumes_alone BOOLEAN"
    try:
        with engine.connect() as conn:
            if conn.execute(text(_probe)).first():
                return "present"
        with engine.begin() as conn:
            conn.execute(text(_ddl))
            n = conn.execute(text(f"""
                UPDATE user_scenarios
                SET pipeline_budget_resumes_alone = {budget_resume_decision_sql('pipeline_budget_paused_at')}
                WHERE pipeline_budget_paused_at IS NOT NULL
            """), {"new_hours": relaunch_new_scenario_hours()}).rowcount or 0
        logger.warning(f"pipeline_budget_resumes_alone : colonne créée, la décision de {n} pipeline(s) "
                       f"en attente du budget ou du frein figée.")
        return "backfilled"
    except Exception as _e:                                    # noqa: BLE001 - jamais bloquant
        logger.warning(f"_ensure_budget_resumes_alone : rattrapage impossible ({_e}) ; colonne posée seule.")
        _exec_ddl_isolated([_ddl], "_ensure_budget_resumes_alone")
        return "failed"


try:
    _ensure_user_scenarios_table()
except Exception as _e:
    logger.warning(f"_ensure_user_scenarios_table: {_e}")


def _truncate_display_name(v: Any, limit: int = 255) -> Any:
    """Tronque un libellé d'affichage à `limit` caractères (colonne VARCHAR(255)).

    `name` est un LIBELLÉ ; la requête complète vit dans `query` (TEXT). Une requête
    booléenne un peu longue dépasse 255 caractères → sans ce garde-fou, Pydantic
    renvoie 422 (max_length) ou la colonne VARCHAR(255) déborde (500). On tronque
    proprement avec « … » pour que la recherche aboutisse quel que soit le client."""
    if isinstance(v, str):
        v = v.strip()
        if len(v) > limit:
            v = v[: limit - 1].rstrip() + "…"
    return v


#: Les bornes des champs, celles des colonnes qui les reçoivent : au-delà, la base levait
#: et l'API répondait 500 au lieu de dire quel champ était refusé (audit A4-26).
_MODE_MAX = 20                  # user_scenarios.mode VARCHAR(20)
_FOLDER_ID_MAX = 40             # user_scenario_folders.id VARCHAR(40)
_COLOR_MAX = 20                 # user_scenario_folders.color VARCHAR(20)
_INT4_MAX = 2_147_483_647       # INTEGER
_SORT_ORDER_BOUND = 1_000_000


class UserScenarioIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    query: str = Field(..., min_length=1)
    mode: str = Field(default="hybrid", max_length=_MODE_MAX)
    filters: dict[str, Any] = Field(default_factory=dict)
    result_count: int = Field(default=0, ge=0, le=_INT4_MAX)
    pinned: bool = Field(default=False)
    folder_id: str | None = Field(default=None, max_length=_FOLDER_ID_MAX)
    # Stratégie booléenne (générée par LLM) déjà calculée côté recherche. Si
    # fournie, on la persiste telle quelle pour que le corpus utilise EXACTEMENT
    # la même requête booléenne que celle affichée/comptée à la recherche.
    search_strategy: dict[str, Any] | None = None
    # Recherche MULTI-sous-requêtes : liste [{"kind":"boolean"|"natural","text":...}]
    # combinée par `combinator` ("union"=OU par défaut, "intersection"=ET explicite).
    # < 2 entrées valides → None (on retombe sur la recherche mono-requête query/mode).
    sub_queries: list[dict[str, Any]] | None = None
    combinator: str = Field(default="union", max_length=_MODE_MAX)
    # Propriétaire (email) : relie le scénario à un utilisateur pour la living review
    # et les alertes email. Optionnel (les scénarios restent utilisables sans compte).
    owner_email: str | None = None
    # La question sur laquelle les deux scores de pertinence jugeront, telle que l'écran de
    # recherche l'a PROPOSÉE et telle que l'utilisateur l'a éventuellement réécrite
    # (`POST /scoring-question`). Elle n'est posée que sur un scénario NEUF : un scénario
    # existant renvoyé par l'upsert garde la sienne, c'est ce qui protège une revue en
    # cours. Absente, le premier populate en écrit une (cf. `ensure_scoring_question`).
    scoring_question: str | None = Field(default=None, max_length=2000)
    #: `model` (proposée telle quelle) ou `reviewer` (réécrite avant de chercher).
    scoring_question_by: str | None = Field(default=None, max_length=16)
    #: The nature of a NEW scenario, `review` or `predictive`; absent, `NEW_SCENARIO_KIND` (a
    #: literature review). A scenario the creation finds and returns instead (a search run
    #: again, a recent search promoted by a pin) keeps its own: only the INSERT writes this.
    kind: str | None = Field(default=None, max_length=_MODE_MAX)
    #: The eligibility criteria the creation wizard asked (period, languages, study designs),
    #: stored as `normalise_eligibility` leaves them; absent, the review keeps what it has.
    eligibility: dict[str, Any] | None = None
    #: Whether a review SAVED here (`pinned`) also starts its full pipeline, which costs model
    #: calls. True, the default, is what the creation wizard does: the review is saved and the
    #: server computes everything. False is for a caller that creates the review to IMPORT a
    #: list of references into it (`POST /user-scenarios/{id}/import`) and never wanted this
    #: question searched: the review is created and NOTHING is launched, so no search and no
    #: paid step runs on a question that is only a placeholder. The reviewer relaunches from
    #: the review's card when there is something to compute.
    run_pipeline: bool = True

    @field_validator("name", mode="before")
    @classmethod
    def _cap_name(cls, v: Any) -> Any:
        return _truncate_display_name(v)

    @field_validator("kind", mode="before")
    @classmethod
    def _known_kind(cls, v: Any) -> Any:
        # Refused (422) rather than stored: an unknown nature reads as predictive, as NULL
        # does, while the caller believed it had chosen.
        if v is None:
            return None
        value = str(v).strip().lower()
        if value not in KINDS:
            raise ValueError(f"unknown nature {v!r} (expected: {', '.join(KINDS)})")
        return value

    @model_validator(mode="after")
    def _clean_sub_queries(self) -> "UserScenarioIn":
        cleaned = _normalize_sub_queries(self.sub_queries)
        self.sub_queries = cleaned if len(cleaned) >= 2 else None
        if self.combinator not in ("union", "intersection"):
            self.combinator = "union"
        self.owner_email = _clean_email(self.owner_email)
        return self


class UserScenarioPatch(BaseModel):
    # A blank name is refused (422) rather than stored: the card and the page had nothing left
    # to show, nor to click to rename it again.
    name: str | None = Field(default=None, min_length=1)
    pinned: bool | None = None
    mode: str | None = Field(default=None, max_length=_MODE_MAX)
    # La nature de la question : « review » ou « predictive ». Modifiable à tout
    # moment et dans les deux sens ; rien n'est supprimé en passant de l'une à
    # l'autre, une spec déjà produite attend simplement qu'on rouvre l'onglet.
    kind: str | None = Field(default=None, max_length=_MODE_MAX)
    filters: dict[str, Any] | None = None
    #: The eligibility criteria, corrected after the creation; sent null, they are removed. Its
    #: period is the search's too: both move together.
    eligibility: dict[str, Any] | None = None
    # Assigner à un dossier (None = hors dossier, "" = retirer du dossier)
    folder_id: str | None = Field(default=None, max_length=_FOLDER_ID_MAX)

    @field_validator("name", mode="before")
    @classmethod
    def _cap_name(cls, v: Any) -> Any:
        return _truncate_display_name(v)


class ScenarioDuplicateIn(BaseModel):
    """`POST /user-scenarios/{id}/duplicate`. Without a name, the copy is called "<name> (copy)"
    in the caller's language. `copy_decisions`: the screening decisions, double-blind votes and
    extraction reviews come with the copy; off, its reviewer screens from scratch."""
    name: str | None = Field(default=None, min_length=1)
    copy_decisions: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def _cap_name(cls, v: Any) -> Any:
        return _truncate_display_name(v)


class FolderIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    color: str = Field(default='#6366f1', max_length=_COLOR_MAX)
    sort_order: int = Field(default=0, ge=-_SORT_ORDER_BOUND, le=_SORT_ORDER_BOUND)


def _check_folder(conn, folder_id: str | None) -> None:
    """Un dossier nommé par un scénario doit exister : sa clé étrangère levait, et l'API
    répondait 500 à un identifiant de dossier inconnu (audit A4-26). None et "" ne nomment
    aucun dossier."""
    if not folder_id:
        return
    if conn.execute(text("SELECT 1 FROM user_scenario_folders WHERE id = :id"),
                    {"id": folder_id}).first() is None:
        raise HTTPException(status_code=422, detail=say(f"Unknown folder: {folder_id!r}",
                                                        f"Dossier inconnu : {folder_id!r}"))


def _model_summary(m: Any) -> dict[str, Any]:
    """The card's line on the active model of a scenario: its family and its headline
    metric (the one the run names, else the first it reports)."""
    if not m:
        return {"has_model": False}
    mj = m["metrics_json"] or {}
    mv = mj.get(m["metric"]) if m["metric"] else (list(mj.values())[0] if mj else None)
    return {"has_model": True, "family": m["family"], "metric": m["metric"],
            "metric_value": (float(mv) if isinstance(mv, (int, float)) else None)}


def _scenario_card_extras(conn, ids: list[str] | None = None) -> tuple[dict[str, dict], dict[str, dict]]:
    """The two set-based reads behind the scenario cards: the reviewers' decisions
    (included, excluded) and the active model, for EVERY scenario of the list at once
    (`ids` None) or for the named ones. The list ran two more queries PER scenario after
    aggregating every link of every scenario (audit A4-18), 3.5 to 7 s per page open.

    The decisions are read from the decided links only (the partial index
    `ix_ars_decided`, a few thousand of the links), each joined to its document by its
    primary key to leave the duplicates out, as `scenario_counts` does: a decision lives
    on the link (`screening_status_sql`), but an article flagged a duplicate after it was
    decided leaves the scenario's corpus, its page and the stored `article_count` the
    card divides by. Counted here, it showed "1 included" on the card and 0 on the page,
    with no row left on the page to find or undo it. The article count is NOT recomputed
    here: the card reads the stored `user_scenarios.article_count`, which the search
    writes and the scenario page heals (`_heal_stored_article_count`).

    The recommended actions are no longer read: they are cached per language as a dict,
    which the card never could use from here, and the card reads them from their own
    route (`GET /scenarios/{id}/recommended-actions`) when it is opened.

    A database without the model table (a fresh one, before any training) gives every card
    "no model" rather than an error."""
    params: dict[str, Any] = {} if ids is None else {"ids": [str(i) for i in ids]}

    def scope(alias: str) -> str:
        return "" if ids is None else f" AND {alias}.scenario_id = ANY(:ids)"

    status = screening_status_sql("d", "ars")
    decided = {
        str(r["scenario_id"]): dict(r)
        for r in conn.execute(text(f"""
            SELECT ars.scenario_id,
                   COUNT(*) FILTER (WHERE {status} = 'included') AS included_count,
                   COUNT(*) FILTER (WHERE {status} = 'excluded') AS excluded_count
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id AND d.is_duplicate IS NOT TRUE
            WHERE {status} IN ('included', 'excluded'){scope("ars")}
            GROUP BY ars.scenario_id
        """), params).mappings().all()
    }
    models: dict[str, dict] = {}
    try:
        for m in conn.execute(text(f"""
            SELECT DISTINCT ON (mr.scenario_id) mr.scenario_id, mr.family, mr.metric, mr.metrics_json
            FROM scenario_model_run mr
            WHERE mr.is_active = TRUE{scope("mr")}
            ORDER BY mr.scenario_id, mr.created_at DESC
        """), params).mappings().all():
            models[str(m["scenario_id"])] = _model_summary(m)
    except Exception as _e:                                  # noqa: BLE001 - table absente
        logger.warning(f"scenario cards, model summaries: {_e}")
    return decided, models


def _user_scenario_card(
    row: dict[str, Any], decided: dict[str, Any] | None = None,
    models: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One scenario as its card on the dashboard reads it, and nothing else.

    The list sent every field a scenario page might want, three of them the full query
    text again (`combined_query`, `description` and the title, for a boolean strategy of
    three thousand characters), plus `living_evidence_note`, `recommended_actions` and
    `relevant_articles` that no screen read: 264 KB for the list on every page open (audit
    A0-04). The query text now travels ONCE, in `query`, with `sub_queries` and
    `combinator`, from which the client composes the full expression of a multi-facet
    search (`scenarioQueryText`, frontend/src/lib/searchText.ts), as it already did for a
    replayed search. `title` is the client's copy of `name`, and a user scenario's
    cluster is always "user": the client sets both.

    `decided` and `models` come from `_scenario_card_extras` (the list reads them once for
    every scenario). A single card (creation, patch) reads its own, by the same two
    queries restricted to it."""
    if decided is None or models is None:
        with engine.connect() as conn:
            decided, models = _scenario_card_extras(conn, [str(row["id"])])
    counts = decided.get(str(row["id"])) or {}
    _sub_clean = _normalize_sub_queries(row.get("sub_queries"))
    return {
        "id": row["id"],
        "name": row["name"],
        "article_count": int(row.get("article_count") or 0),
        "included_count": int(counts.get("included_count") or 0),
        "excluded_count": int(counts.get("excluded_count") or 0),
        "model": models.get(str(row["id"])) or {"has_model": False},
        "pinned": bool(row.get("pinned", False)),
        "query": row["query"],
        "sub_queries": _sub_clean if len(_sub_clean) >= 2 else None,
        "combinator": (row.get("combinator") if len(_sub_clean) >= 2 else None),
        "mode": row["mode"],
        "kind": normalise_kind(row.get("kind")),
        "filters": row.get("filters") or {},
        # The eligibility criteria the creation wizard asked, or None (api/eligibility.py).
        "eligibility": row.get("eligibility") or None,
        "result_count": row.get("result_count", 0),
        "folder_id": row.get("folder_id"),
        # The scenario this one is a copy of, or None: the list does not group a copy with
        # its original as two runs of the same search.
        "duplicated_from": row.get("duplicated_from"),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        # Never `created_ip`: the creator's address is read through the admin key only, in
        # the monitor (api/admin.py). This card is served to anyone.
        "is_user_scenario": True,
        "populate_status": row.get("populate_status", "idle"),
        "pipeline_status": row.get("pipeline_status", "idle"),
        # Le pipeline ou la recherche, interrompus par un redémarrage et non relancés
        # (scénario existant) : la carte le dit, et son bouton « Tout recalculer » les
        # relance. Chacun par sa marque : `pipeline_step` pour le pipeline,
        # `populate_interrupted_at` pour la recherche, qu'une recherche relancée efface.
        "pipeline_interrupted": ((row.get("pipeline_step") == INTERRUPTED_STEP
                                  or row.get("populate_interrupted_at") is not None)
                                 and row.get("pipeline_status") not in ("running", "starting")
                                 and row.get("populate_status") != "running"),
        # Étapes payantes refusées par le plafond quotidien de dépense : « auto », le
        # pipeline d'un scénario neuf AU REFUS repart seul le lendemain ; « manual », celui
        # d'un scénario existant attend qu'on le relance. La règle de la relance
        # (schema_boot.budget_resume_sql), lue seulement par la liste (les autres réponses
        # n'en disent rien : null).
        "pipeline_budget_paused_at": _iso_or_none(row.get("pipeline_budget_paused_at")),
        "pipeline_budget_resume": ((("auto" if row["budget_resumes_alone"] else "manual")
                                    if "budget_resumes_alone" in row else None)
                                   if row.get("pipeline_budget_paused_at") else None),
        # Ce qui l'a arrêté : `ceiling`, le plafond (reprise après minuit), ou `brake`, le
        # frein du panneau d'administration (reprise quand il est relâché). La carte le dit.
        "pipeline_budget_paused_by": ((row.get("pipeline_budget_paused_by") or "ceiling")
                                      if row.get("pipeline_budget_paused_at") else None),
        # The AI provider refused paid steps of its last pass (credit, quota, outage): it resumes
        # by itself from `pipeline_resume_from` once the provider answers again
        # (schema_boot.resume_cut_pipelines). Read by the list only (null elsewhere).
        **_provider_wait_fields(row),
    }


def _provider_wait_fields(row: dict) -> dict[str, Any]:
    """`pipeline_waiting_provider` and `pipeline_resume_from` of a card, from the resume its last
    pass owes (`pipeline_resume`) when the provider cut it and it is not running. Pure."""
    mark = row.get("pipeline_resume")
    waiting = (isinstance(mark, dict) and mark.get("why") == "provider"
               and row.get("pipeline_status") not in ("running", "starting"))
    return {"pipeline_waiting_provider": bool(waiting),
            "pipeline_resume_from": mark.get("from") if waiting else None}


def _iso_or_none(value: Any) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else None


# ── CRUD ──────────────────────────────────────────────────────────────────────

#: Un identifiant de scénario qui peut nommer un dossier sur le disque.
_SAFE_SCENARIO_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")


def _scenario_files(conn, scenario_id: str) -> list[str]:
    """Les fichiers qu'un scénario a laissés sur le disque : ses jeux de données téléversés
    et les artefacts de ses modèles. Lus AVANT que leurs lignes soient supprimées."""
    paths: list[str] = []
    for sql in ("SELECT stored_path FROM scenario_model_dataset WHERE scenario_id = :sid",
                "SELECT artifact_path FROM scenario_model_run WHERE scenario_id = :sid"):
        try:
            with conn.begin_nested():
                paths += [str(p) for p in conn.execute(text(sql), {"sid": scenario_id}).scalars().all() if p]
        except Exception as e:                               # noqa: BLE001 - table absente selon la version
            logger.debug(f"_scenario_files {scenario_id}: {e}")
    return paths


def _remove_scenario_files(scenario_id: str, paths: list[str]) -> int:
    """Efface les fichiers d'un scénario supprimé, puis son dossier `MODEL_DATA_DIR/<id>`.
    Rien qui ne soit SOUS ce dossier : un chemin enregistré ailleurs (un jeu de données de
    démonstration lu dans le dépôt, par exemple) n'est jamais touché, et un identifiant qui
    ne peut pas nommer un dossier n'en efface aucun. Appelé APRÈS la validation de la
    transaction qui a supprimé les lignes. Renvoie le nombre de fichiers effacés."""
    import shutil
    from pathlib import Path
    try:
        from .model_data import MODEL_DATA_DIR               # lazy: model_data se charge après
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"_remove_scenario_files {scenario_id}: {e}")
        return 0
    sid = str(scenario_id or "")
    if not _SAFE_SCENARIO_ID.match(sid) or ".." in sid:
        return 0
    root = Path(MODEL_DATA_DIR).resolve()
    base = (root / sid).resolve()
    if base.parent != root:
        return 0
    removed = 0
    for p in paths or []:
        try:
            rp = Path(p).resolve()
            if base in rp.parents and rp.is_file():
                rp.unlink()
                removed += 1
        except OSError as e:
            logger.warning(f"_remove_scenario_files {sid}: {e}")
    if base.is_dir():
        removed += sum(1 for f in base.rglob("*") if f.is_file())
        shutil.rmtree(base, ignore_errors=True)
    return removed


def _seeded_scenario_ids() -> set[str]:
    """Les scénarios que le démarrage sème (la démonstration)."""
    try:
        import demo_seed
        return {str(demo_seed.DEMO_SCENARIO_ID)}
    except Exception:                                        # noqa: BLE001
        return set()


def _scenario_job_active(scenario_id: str) -> bool:
    """Une recherche ou un pipeline tourne pour ce scénario dans ce processus."""
    from .core import _job_is_active
    with _populate_jobs_lock:
        if _job_is_active(_user_scenario_populate_jobs.get(scenario_id), stale_after=POPULATE_STALE_S):
            return True
    with _pipeline_jobs_lock:
        return _pipeline_job_active(_user_scenario_pipeline_jobs.get(scenario_id))


def _cancel_scenario_jobs(scenario_id: str) -> list[str]:
    """La recherche et le pipeline en cours de ce scénario, marqués annulés. Leurs fils
    lisent `scenario_deleted` à l'étape suivante et s'arrêtent ; l'interface lit ici
    qu'ils l'ont été. Appelée une fois la suppression validée : un fil qui a lu le drapeau
    pendant la transaction s'est déjà arrêté et l'a dit (`cancelled`), il compte aussi.
    Renvoie ce qui a été annulé."""
    cancelled: list[str] = []
    with _pipeline_jobs_lock:
        job = _user_scenario_pipeline_jobs.get(scenario_id)
        if job is not None and job.get("overall_status") in ("running", "starting"):
            job["cancelled"] = True
            job["message"] = say("Scenario deleted: the pipeline stops at its next step.",
                                 "Scénario supprimé : le pipeline s'arrête à son étape suivante.")
            job["overall_status"] = "cancelled"
            cancelled.append("pipeline")
        elif job is not None and job.get("cancelled"):
            cancelled.append("pipeline")
    with _populate_jobs_lock:
        job = _user_scenario_populate_jobs.get(scenario_id)
        if job is not None and job.get("status") == "running":
            job["cancelled"] = True
            job["message"] = say("Scenario deleted: the search stops.",
                                 "Scénario supprimé : la recherche s'arrête.")
            job["status"] = "cancelled"
            cancelled.append("search")
        elif job is not None and job.get("cancelled"):
            cancelled.append("search")
    return cancelled


def _purge_duplicate_searches(conn) -> list[tuple[str, list[str]]]:
    """Supprime les recherches récentes qui doublonnent une autre, AVEC leurs enfants.

    Cette purge vivait dans le GET qui liste les scénarios. Une lecture, sans clé d'API,
    effaçait donc des lignes à chaque ouverture du tableau de bord, y compris par un
    aperçu de lien ou un visiteur anonyme, alors que la route DELETE du même objet exige
    la clé. Pire que la suppression elle-même : elle ne nettoyait rien d'autre, si bien
    que les décisions de relecture (`article_scenarios`), le seuil et les caches
    (`scenario_settings`), l'historique de questions et les entraînements restaient sans
    parent, pour toujours. Un relecteur qui avait passé l'après-midi à trier la copie la
    plus ancienne de sa recherche la perdait au rechargement suivant.

    Elle est désormais appelée depuis la CRÉATION d'un scénario, là où la clé est déjà
    exigée et où l'on sait quelle recherche vient d'arriver, et elle nettoie les tables de
    `SCENARIO_CHILD_TABLES`, les mêmes que la route DELETE (audit A4-19). Une recherche
    dont la recherche ou le pipeline tourne encore n'est pas purgée : elle le sera à la
    création suivante. Renvoie [(id, fichiers sur le disque)] : l'appelant efface les
    fichiers et note les suppressions APRÈS la validation de la transaction.

    Only a search that carries no one's work is a repeat (`human_work_sql`): a decision or a
    double-blind vote, an article added by hand, an extraction review, a threshold chosen, a
    codebook written, a scoring question rewritten, a copy. The purge deleted the older of two
    identical unpinned searches, decisions included; a copy (`duplicate_user_scenario`) and
    its original share their query by design, so the copy, or its original, went at the next
    search its owner ran. A copy and its original are not counted as anyone's twin either
    (`searches`)."""
    doomed = [r[0] for r in conn.execute(text("""
        WITH searches AS (
            SELECT * FROM user_scenarios s
            WHERE s.duplicated_from IS NULL
              AND NOT EXISTS (SELECT 1 FROM user_scenarios c WHERE c.duplicated_from = s.id)
        )
        SELECT id FROM searches
        WHERE pinned = false AND folder_id IS NULL
          AND id NOT IN (
            SELECT DISTINCT ON (owner_user_id, query, mode, sub_queries, combinator) id
            FROM searches
            WHERE pinned = false AND folder_id IS NULL
            ORDER BY owner_user_id, query, mode, sub_queries, combinator, created_at DESC
          )
        UNION
        SELECT u.id FROM searches u
        WHERE u.pinned = false AND u.folder_id IS NULL
          AND EXISTS (
            SELECT 1 FROM searches p
            WHERE p.pinned = true AND p.query = u.query AND p.mode = u.mode
              AND p.owner_user_id IS NOT DISTINCT FROM u.owner_user_id
              AND p.sub_queries IS NOT DISTINCT FROM u.sub_queries
              AND COALESCE(p.combinator, '') = COALESCE(u.combinator, '')
          )
    """))]
    if doomed:
        # Read for these few only: on a large search the decisions clause reads its links.
        doomed = [r[0] for r in conn.execute(text(
            f"SELECT us.id FROM user_scenarios us WHERE us.id = ANY(:ids) AND NOT {human_work_sql('us')}"),
            {"ids": doomed})]
    doomed = [d for d in doomed if not _scenario_job_active(d)]
    if not doomed:
        return []
    files = {d: _scenario_files(conn, d) for d in doomed}
    delete_scenario_children(conn, doomed)
    conn.execute(text("DELETE FROM user_scenarios WHERE id = ANY(:ids)"), {"ids": doomed})
    logger.info(f"Purge des recherches en double : {len(doomed)} supprimées avec leurs enfants.")
    return [(d, files[d]) for d in doomed]


@app.get("/user-scenarios")
def list_user_scenarios(request: Request = None) -> list[dict[str, Any]]:
    """Liste tous les scénarios utilisateur (recherches sauvegardées), au format de leur
    carte (`_user_scenario_card`).

    LECTURE PURE, sous `engine.connect()`. Elle dédupliquait au passage, c'est-à-dire
    qu'elle supprimait des lignes : voir `_purge_duplicate_searches`, qui s'exécute
    maintenant à la création.

    THREE statements, whatever the number of scenarios: the rows (with who shares each,
    api/members.py), the decisions and the models (`_scenario_card_extras`). The article count is the stored one: the list
    aggregated every link of every scenario, joined to the documents, on each page open,
    and then ran two more queries per scenario (audit A4-18)."""
    # Une clé d'utilisateur ne voit que ses scénarios ; la clé maîtresse, tous (api/core.py,
    # `visible_scenarios_sql`). Les décisions et les modèles des cartes sont lus pour ces
    # scénarios-là seulement, et non pour tous ceux du serveur.
    visible, vparams = visible_scenarios_sql(request, owner="us.owner_user_id", id_column="us.id")
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT
                us.id, us.name, us.query, us.mode, us.kind, us.filters,
                us.pinned, us.folder_id, us.duplicated_from, us.created_at,
                us.populate_status, us.pipeline_status, us.pipeline_step,
                us.pipeline_budget_paused_at, us.pipeline_budget_paused_by, us.populate_interrupted_at,
                {budget_resume_sql('us')} AS budget_resumes_alone, us.pipeline_resume,
                COALESCE(us.result_count, 0) AS result_count,
                COALESCE(us.article_count, 0) AS article_count,
                us.sub_queries, us.combinator, us.eligibility,
                -- Who shares it (api/members.py): read here, not in a statement of its own.
                us.owner_user_id AS _owner_id,
                (SELECT ou.name FROM api_users ou WHERE ou.id = us.owner_user_id) AS _owner_name,
                (SELECT COALESCE(json_object_agg(m.user_id, m.role), '{{}}'::json)
                   FROM scenario_members m WHERE m.scenario_id = us.id) AS _members
            FROM user_scenarios us
            WHERE {visible}
            ORDER BY us.pinned DESC, us.created_at DESC
        """), {"new_hours": relaunch_new_scenario_hours(), **vparams}).mappings().all()
        decided, models = _scenario_card_extras(
            conn, None if visible == "TRUE" else [str(r["id"]) for r in rows])
    caller = caller_of(request)
    return [_with_role(_user_scenario_card(dict(r), decided, models), dict(r), caller) for r in rows]


def _with_role(card: dict[str, Any], row: dict[str, Any], caller) -> dict[str, Any]:
    """The card as this caller reads it: its role in the review (`my_role`), how many people it
    is shared with, and, for a review shared with it, its owner's name and no folder (the
    folder is its owner's, which the member does not see). Never the members' ids."""
    members = row.get("_members") or {}
    if isinstance(members, str):
        members = json.loads(members)
    card["members"] = len(members)
    owner_id = row.get("_owner_id")
    if caller.kind == "master" or (owner_id and owner_id == caller.user_id):
        card["my_role"] = SCENARIO_OWNER
        return card
    card["my_role"] = members.get(caller.user_id or "") or SCENARIO_OWNER
    if card["my_role"] != SCENARIO_OWNER:
        card["owner_name"] = row.get("_owner_name")
        card["folder_id"] = None
    return card


@app.post("/user-scenarios", status_code=201)
def create_user_scenario(payload: UserScenarioIn, request: Request = None, lang: str | None = Query(None),
                         _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Crée ou met à jour un scénario utilisateur depuis une recherche sauvegardée.
    Pour les recherches récentes (non épinglées, sans dossier), upsert par query+mode
    afin d'éviter l'accumulation de doublons lors des relances de recherche."""
    # Le scénario est à la clé qui le crée (api/core.py) ; la clé maîtresse : à personne.
    _uid = caller_of(request).user_id
    import uuid
    # Une correction proposée en attente ne vaut que pour l'écran de recherche : elle n'est
    # jamais enregistrée avec la stratégie du scénario (le choix a déjà été fait).
    if payload.search_strategy:
        payload.search_strategy = _strategy_to_store(payload.search_strategy)
    # The criteria as stored (api/eligibility.py): unknown values dropped, None when none said.
    _eligibility = normalise_eligibility(payload.eligibility)
    _eligibility_json = json.dumps(_eligibility) if _eligibility else None
    # La purge des doublons vit ICI désormais, et non plus dans le GET qui liste : une
    # lecture ne doit pas supprimer, et celle-là le faisait sans clé d'API et sans
    # nettoyer les enfants. À la création on a la clé, et on sait qu'une recherche
    # vient d'arriver, donc c'est le moment exact où un doublon peut apparaître.
    try:
        with engine.begin() as _pc:
            _purged = _purge_duplicate_searches(_pc)
        # Après la validation : une transaction annulée ne doit effacer aucun fichier.
        for _sid_p, _files_p in _purged:
            mark_scenario_deleted(_sid_p)
            _remove_scenario_files(_sid_p, _files_p)
    except Exception as _e_purge:                    # la purge ne doit jamais bloquer
        logger.warning(f"purge des doublons à la création : {_e_purge}")
    # Un dossier nommé doit exister : sa clé étrangère levait, d'où un 500 (audit A4-26).
    if payload.folder_id:
        # Et il doit être à la clé qui range : celui d'un autre utilisateur n'existe pas.
        _require_folder_access(request, payload.folder_id)
        with engine.connect() as _fc:
            _check_folder(_fc, payload.folder_id)
    # For unpinned auto-saved searches: upsert by query+mode to avoid duplicates.
    # Skip the upsert for multi-sub-query searches: they share the synthesized
    # display `query` yet are distinct searches, so query+mode dedup would wrongly
    # merge them - always insert a fresh row instead. A copy (`duplicated_from`) is never
    # the search run again: it shares the query of its original by design, and finding it
    # here renamed it, or sent the search into another reviewer's copy.
    if not payload.pinned and not payload.folder_id and not payload.sub_queries:
        with engine.begin() as conn:
            # Un scénario SAUVEGARDÉ (épinglé) est UNIQUE : si CE query l'est déjà, une
            # relance de recherche ne doit PAS créer un doublon « récent ». On renvoie le
            # scénario épinglé existant tel quel (corpus + Variables/Modèle préservés) -
            # la recherche reste visible dans la vue de résultats, sans seconde carte.
            pinned_existing = conn.execute(text("""
                SELECT id FROM user_scenarios
                WHERE query = :query AND mode = :mode AND pinned = true AND folder_id IS NULL
                  AND owner_user_id IS NOT DISTINCT FROM CAST(:uid AS VARCHAR)
                  AND duplicated_from IS NULL
                ORDER BY created_at DESC LIMIT 1
            """), {"query": payload.query, "mode": payload.mode, "uid": _uid}).scalar()
            if pinned_existing:
                return _user_scenario_card(_get_user_scenario_or_404(pinned_existing))
            # Overwritten below (name, filters, strategy, date): never a search that carries
            # someone's work (`human_work_sql`); the search run again gets a row of its own.
            existing = conn.execute(text(f"""
                SELECT us.id FROM user_scenarios us
                WHERE us.query = :query AND us.mode = :mode AND us.pinned = false AND us.folder_id IS NULL
                  AND us.owner_user_id IS NOT DISTINCT FROM CAST(:uid AS VARCHAR)
                  AND NOT {human_work_sql('us')}
                ORDER BY us.created_at DESC LIMIT 1
            """), {"query": payload.query, "mode": payload.mode, "uid": _uid}).scalar()
            if existing:
                conn.execute(text("""
                    UPDATE user_scenarios
                    SET name = :name, filters = CAST(:filters AS jsonb),
                        result_count = :result_count, created_at = now(),
                        search_strategy = COALESCE(CAST(:strategy AS jsonb), search_strategy),
                        eligibility = COALESCE(CAST(:eligibility AS jsonb), eligibility)
                    WHERE id = :id
                """), {
                    "id": existing,
                    "name": payload.name,
                    "filters": json.dumps(payload.filters),
                    "result_count": payload.result_count,
                    "strategy": json.dumps(payload.search_strategy) if payload.search_strategy else None,
                    "eligibility": _eligibility_json,
                })
                row = _get_user_scenario_or_404(existing)
                return _user_scenario_card(row)
    # « Enregistrer comme scénario » (épinglage) : ne PAS créer un doublon vide qui
    # relancerait tout le populate (→ un scénario épinglé « 0 article, ingestion… »
    # EN PLUS de la recherche récente déjà peuplée). On PROMEUT plutôt la recherche
    # récente correspondante - même identité COMPLÈTE (query+mode+sous-requêtes+
    # combinateur) - en l'épinglant, ce qui conserve son corpus déjà construit.
    # Repli sur un INSERT si aucune récente ne correspond (scénario réellement neuf).
    if payload.pinned and not payload.folder_id:
        with engine.begin() as conn:
            existing = conn.execute(text("""
                SELECT id FROM user_scenarios
                WHERE query = :query AND mode = :mode AND pinned = false AND folder_id IS NULL
                  AND sub_queries IS NOT DISTINCT FROM CAST(:sub_queries AS jsonb)
                  AND COALESCE(combinator, '') = COALESCE(:combinator, '')
                  AND owner_user_id IS NOT DISTINCT FROM CAST(:uid AS VARCHAR)
                  AND duplicated_from IS NULL
                ORDER BY created_at DESC LIMIT 1
            """), {"query": payload.query, "mode": payload.mode, "uid": _uid,
                   "sub_queries": json.dumps(payload.sub_queries) if payload.sub_queries else None,
                   "combinator": payload.combinator}).scalar()
            if existing:
                conn.execute(text("""
                    UPDATE user_scenarios
                    SET pinned = true, name = :name, filters = CAST(:filters AS jsonb),
                        result_count = :result_count, updated_at = now(),
                        search_strategy = COALESCE(CAST(:strategy AS jsonb), search_strategy),
                        eligibility = COALESCE(CAST(:eligibility AS jsonb), eligibility)
                    WHERE id = :id
                """), {
                    "id": existing,
                    "name": payload.name,
                    "filters": json.dumps(payload.filters),
                    "result_count": payload.result_count,
                    "strategy": json.dumps(payload.search_strategy) if payload.search_strategy else None,
                    "eligibility": _eligibility_json,
                })
                row = _get_user_scenario_or_404(existing)
                # Scénario SAUVEGARDÉ (épinglé) → tout se calcule côté serveur : on
                # déclenche le pipeline COMPLET d'enrichissement (best-effort, dédupliqué
                # par le verrou). Le front peut aussi l'appeler - le garde empêche le double.
                # Sauf quand rien n'a changé depuis le dernier passage fini (audit A4-22),
                # et sauf quand le créateur a dit qu'il n'y a rien à chercher (`run_pipeline`).
                try:
                    if payload.run_pipeline:
                        _launch_full_pipeline(existing, lang=lang, only_if_changed=True)
                except Exception as _e:
                    logger.warning(f"auto full-pipeline on pin {existing}: {_e}")
                return _user_scenario_card(row)
    new_id = "usr-" + str(uuid.uuid4()).replace("-", "")[:12]
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO user_scenarios (id, name, query, mode, filters, result_count, pinned, folder_id, search_strategy, sub_queries, combinator, owner_email, created_ip, owner_user_id, kind, extraction_profile, eligibility)
            VALUES (:id, :name, :query, :mode, CAST(:filters AS jsonb), :result_count, :pinned, :folder_id, CAST(:strategy AS jsonb), CAST(:sub_queries AS jsonb), :combinator, :owner_email, :created_ip, :owner_user_id, :kind, :profile, CAST(:eligibility AS jsonb))
        """), {
            "id": new_id,
            "eligibility": _eligibility_json,
            # One Health for a key that keeps the template, the common study card otherwise
            # (scenario_store, PROFILES): fixed now, by the key that creates the review.
            "profile": new_scenario_profile(caller_of(request)),
            # A new search is a literature review unless the caller says otherwise: the paid
            # steps that only serve a forecast wait until the scenario is made predictive.
            "kind": payload.kind or NEW_SCENARIO_KIND,
            "name": payload.name,
            "query": payload.query,
            "mode": payload.mode,
            "filters": json.dumps(payload.filters),
            "result_count": payload.result_count,
            "pinned": payload.pinned,
            "folder_id": payload.folder_id,
            "strategy": json.dumps(payload.search_strategy) if payload.search_strategy else None,
            "sub_queries": json.dumps(payload.sub_queries) if payload.sub_queries else None,
            "combinator": payload.combinator if payload.sub_queries else None,
            "owner_email": payload.owner_email,
            "created_ip": client_ip(request) if request is not None else None,
            "owner_user_id": _uid,
        })
        # La question lue à la recherche suit le scénario NEUF, pour que ce sur quoi les
        # scores jugeront soit ce que l'utilisateur a vu et accepté. Sur ce chemin
        # seulement : un scénario existant rendu par l'upsert plus haut garde la sienne.
        _question = " ".join((payload.scoring_question or "").split())
        if _question:
            try:
                conn.execute(text(
                    "UPDATE user_scenarios SET scoring_question = :q, scoring_question_by = :by "
                    "WHERE id = :id"),
                    {"q": _question[:2000], "id": new_id,
                     "by": payload.scoring_question_by
                           if payload.scoring_question_by in ("model", "reviewer") else "model"})
            except Exception as _e:                          # noqa: BLE001 - jamais bloquant
                logger.warning(f"scoring question à la création {new_id}: {_e}")
        # Propriétaire renseigné → l'abonner aux alertes de SON scénario (living review).
        # Une clé d'utilisateur n'abonne que l'adresse enregistrée sur elle
        # (`alert_address_refusal`) : une autre est gardée comme propriétaire, sans digest.
        if payload.owner_email and alert_address_refusal(request, payload.owner_email):
            logger.info(f"auto-subscribe owner {new_id}: not the address recorded on the key, not subscribed")
        elif payload.owner_email:
            try:
                _ensure_alert_subscription(conn, payload.owner_email, new_id)
            except Exception as _e:
                logger.warning(f"auto-subscribe owner {new_id}: {_e}")
    # Le vocabulaire de DÉPART d'un scénario neuf : l'épidémiologie générique, sans maladie
    # dedans. Le vocabulaire « Une seule santé » (travailleur de la volaille, marché
    # d'oiseaux vivants, canard) reste la valeur par défaut LUE par les scénarios qui n'ont
    # rien stocké, donc les revues déjà en cours ne changent pas d'un mot ; les nouvelles
    # partent d'un registre qui ne présume pas de leur sujet et chargent un autre
    # vocabulaire en un clic. Best-effort : un scénario se crée même si cette écriture
    # échoue, il lira alors le vocabulaire par défaut comme avant.
    try:
        from .codebook import DEFAULT_TEMPLATE, _store, codebook_template

        _store(new_id, codebook_template(DEFAULT_TEMPLATE))
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"starter codebook on {new_id}: {_e}")
    # Génération de la stratégie de recherche en arrière-plan : l'appel OpenAI
    # ne doit JAMAIS bloquer (ni faire échouer) la création du scénario. On la
    # saute si le client a déjà fourni la stratégie (recherche booléenne).
    def _bg_strategy(sid: str, q: str) -> None:
        try:
            strategy = _generate_search_strategy(q)
            if _strategy_is_degraded(strategy, q):
                # Repli dégradé (panne LLM/quota) : ne PAS persister, sera
                # régénéré à la prochaine lecture une fois le quota rétabli.
                return
            with engine.begin() as conn2:
                conn2.execute(text("""
                    UPDATE user_scenarios SET search_strategy = CAST(:strategy AS jsonb) WHERE id = :id
                """), {"id": sid, "strategy": json.dumps(_strategy_to_store(strategy))})
        except Exception as _se:
            logger.warning(f"search_strategy generation failed for {sid}: {_se}")
    if not payload.search_strategy:
        try:
            import threading as _threading
            _threading.Thread(target=_bg_strategy, args=(new_id, payload.query), daemon=True).start()
        except Exception as _te:
            logger.warning(f"could not start strategy thread for {new_id}: {_te}")
    # Nouveau scénario SAUVEGARDÉ (épinglé) → enrichissement complet côté serveur, sauf
    # quand le créateur a dit qu'il n'y a rien à chercher (`run_pipeline` faux : une revue
    # créée pour recevoir une liste importée ne paie pas la recherche de sa question).
    if payload.pinned and payload.run_pipeline:
        try:
            _launch_full_pipeline(new_id, lang=lang)
        except Exception as _e:
            logger.warning(f"auto full-pipeline on new pin {new_id}: {_e}")
    row = _get_user_scenario_or_404(new_id)
    return _user_scenario_card(row)


class ScenarioOwnerIn(BaseModel):
    email: str = Field(..., max_length=255)
    frequency: str = Field(default="weekly")


@app.post("/user-scenarios/{scenario_id}/owner")
def set_user_scenario_owner(scenario_id: str, payload: ScenarioOwnerIn, request: Request = None,
                            _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Attribue un propriétaire (email) à un scénario existant et l'abonne aux alertes
    de living review pour ce scénario. Permet à un utilisateur de « couvrir » ses
    propres scénarios (notification des nouveaux articles à son email)."""
    email = _clean_email(payload.email)
    if not email:
        raise HTTPException(status_code=400, detail=say("Invalid email address.", "Adresse email invalide."))
    freq = payload.frequency if payload.frequency in ("daily", "weekly", "immediate") else "weekly"
    _get_user_scenario_or_404(scenario_id)
    # Une clé d'utilisateur n'abonne que l'adresse enregistrée sur elle (api/alerts.py).
    refused = alert_address_refusal(request, email)
    if refused:
        raise HTTPException(status_code=403, detail=refused)
    with engine.begin() as conn:
        conn.execute(text("UPDATE user_scenarios SET owner_email = :e, updated_at = NOW() WHERE id = :id"),
                     {"e": email, "id": scenario_id})
        _ensure_alert_subscription(conn, email, scenario_id, freq)
    return {"status": "ok", "scenario_id": scenario_id, "owner_email": email, "frequency": freq,
            "subscribed": True}


@app.get("/user-scenarios/by-owner")
def list_user_scenarios_by_owner(email: str, request: Request = None,
                                 _: None = Depends(require_api_key)) -> list[dict[str, Any]]:
    """Liste les scénarios appartenant à un email (« mes scénarios »).

    Protégé par clé API : à la différence du listing GLOBAL (public, sans email),
    by-owner permet d'ÉNUMÉRER les scénarios d'un email arbitraire - une surface de
    vie privée qu'on ne laisse pas ouverte. Aucun impact UI : le front n'appelle pas
    cet endpoint (les endpoints de qualité de réponse - RAG/recherche - restent, eux,
    publics)."""
    e = _clean_email(email)
    if not e:
        return []
    visible, vparams = visible_scenarios_sql(request, owner="owner_user_id")
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT id, name, query, created_at, article_count FROM user_scenarios "
            f"WHERE owner_email = :e AND {visible} "
            "ORDER BY created_at DESC"
        ), {"e": e, **vparams}).mappings().all()
    return [dict(r) for r in rows]


@app.delete("/user-scenarios/{scenario_id}", status_code=200)
def delete_user_scenario(scenario_id: str, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Supprime un scénario, toutes ses lignes et ses fichiers, et arrête ce qui tourne pour lui.

    La route ne nettoyait que quatre tables, laissait les jeux de données et les
    modèles sur le disque, et un pipeline en cours continuait d'écrire liens, réglages et
    scores pour un scénario qui n'existait plus (audit A4-19). Les tables sont celles de
    `SCENARIO_CHILD_TABLES` ; la recherche et le pipeline en cours sont marqués annulés,
    s'arrêtent à leur étape suivante et effacent ce qu'ils auraient réécrit entre-temps.

    Le drapeau est levé AVANT la transaction, pour que ce qui tourne cesse d'écrire pendant
    qu'elle efface, et baissé si elle échoue : le scénario existe alors toujours, et le
    drapeau resté levé arrêtait chacun de ses pipelines et de ses recherches jusqu'au
    redémarrage. Les jobs ne sont marqués annulés qu'une fois la suppression validée : un
    job marqué annulé ne compte plus comme en cours, et une recherche aurait pu être
    relancée à côté de celle qui continuait."""
    _get_user_scenario_or_404(scenario_id)
    mark_scenario_deleted(scenario_id)
    try:
        with engine.begin() as conn:
            files = _scenario_files(conn, scenario_id)
            removed = delete_scenario_children(conn, [scenario_id])
            conn.execute(text("DELETE FROM user_scenarios WHERE id = :id"), {"id": scenario_id})
            # Le scénario de démonstration que le démarrage sème : supprimé, il le reste
            # (audit A6-13, décision 6). Il revenait à chaque redémarrage.
            if scenario_id in _seeded_scenario_ids():
                record_tombstone(conn, scenario_id)
    except Exception:
        unmark_scenario_deleted(scenario_id)
        raise
    cancelled = _cancel_scenario_jobs(scenario_id)
    n_files = _remove_scenario_files(scenario_id, files)
    return {"deleted": True, "id": scenario_id, "jobs_cancelled": cancelled,
            "rows_removed": {k: v for k, v in removed.items() if v}, "files_removed": n_files}


@app.patch("/user-scenarios/{scenario_id}")
def patch_user_scenario(scenario_id: str, payload: UserScenarioPatch, lang: str | None = Query(None),
                        request: Request = None,
                        _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Met à jour le nom, le pin, le mode ou les filtres d'un scénario utilisateur.

    A review made predictive starts at once the two paid steps its pipeline skipped
    (`start_predictive_steps`), and the answer says, under `predictive_steps`, what became of
    each: never silently left out."""
    before = _get_user_scenario_or_404(scenario_id)
    if payload.folder_id:
        # Le dossier d'un autre utilisateur n'existe pas pour une clé d'utilisateur (404).
        _require_folder_access(request, payload.folder_id)
    updates = []
    params: dict[str, Any] = {"id": scenario_id}
    if payload.name is not None:
        updates.append("name = :name")
        params["name"] = payload.name
    if payload.pinned is not None:
        updates.append("pinned = :pinned")
        params["pinned"] = payload.pinned
    if payload.mode is not None:
        updates.append("mode = :mode")
        params["mode"] = payload.mode
    if payload.kind is not None:
        if payload.kind not in KINDS:
            raise HTTPException(status_code=400,
                                detail=say(f"Unknown kind: {payload.kind!r} (expected: {', '.join(KINDS)})",
                                           f"Nature inconnue : {payload.kind!r} "
                                           f"(attendu : {', '.join(KINDS)})"))
        updates.append("kind = :kind")
        params["kind"] = payload.kind
    if payload.filters is not None:
        updates.append("filters = CAST(:filters AS jsonb)")
        params["filters"] = json.dumps(payload.filters)
    criteria = None
    if "eligibility" in payload.model_fields_set:
        criteria = normalise_eligibility(payload.eligibility)
        updates.append("eligibility = CAST(:eligibility AS jsonb)")
        params["eligibility"] = json.dumps(criteria) if criteria else None
        # The years bound the search itself, by the filters every source reads: the next search
        # follows the corrected period, the records already found stay for the screening to judge.
        years = {k: (criteria or {}).get(k) for k in ("year_min", "year_max")}
        kept = {k: v for k, v in (payload.filters if payload.filters is not None else (before.get("filters") or {})).items()
                if k not in years}
        if payload.filters is None:
            updates.append("filters = CAST(:filters AS jsonb)")
        params["filters"] = json.dumps({**kept, **{k: v for k, v in years.items() if v is not None}})
    if payload.folder_id is not None:
        # Permettre d'assigner ou de retirer d'un dossier ("" = retirer)
        updates.append("folder_id = :folder_id")
        params["folder_id"] = payload.folder_id if payload.folder_id != "" else None
    if not updates:
        row = _get_user_scenario_or_404(scenario_id)
        return _user_scenario_card(row)
    updates.append("updated_at = NOW()")
    with engine.begin() as conn:
        # Un dossier inconnu est un 422 qui le nomme, et non le 500 de la clé étrangère.
        _check_folder(conn, params.get("folder_id"))
        conn.execute(text(f"""
            UPDATE user_scenarios SET {', '.join(updates)} WHERE id = :id
        """), params)
        was = before.get("eligibility") or None
        if "eligibility" in payload.model_fields_set and was != criteria:
            from .decision_log import log_criteria           # lazy: loaded after this module
            log_criteria(conn, scenario_id, eligibility_text(was), eligibility_text(criteria), actor_of(request))
    # Épinglage via PATCH → scénario SAUVEGARDÉ : enrichissement complet côté serveur,
    # sauf quand rien n'a changé depuis le dernier passage fini (audit A4-22).
    if payload.pinned is True:
        try:
            _launch_full_pipeline(scenario_id, lang=lang, only_if_changed=True)
        except Exception as _e:
            logger.warning(f"auto full-pipeline on patch-pin {scenario_id}: {_e}")
    # After the pin: a pipeline it started reaches the two steps itself, and says so.
    predictive = None
    if payload.kind == KIND_PREDICTIVE and normalise_kind((before or {}).get("kind")) == KIND_REVIEW:
        predictive = start_predictive_steps(scenario_id, lang)
    row = _get_user_scenario_or_404(scenario_id)
    out = _user_scenario_card(row)
    if predictive is not None:
        out["predictive_steps"] = predictive
    return out


def start_predictive_steps(scenario_id: str, lang: str | None = None) -> dict[str, Any]:
    """Start the two paid steps a review's pipeline skipped, on its switch to predictive: the
    variables and model spec, and the recommended actions. Each only when it is missing: what
    a predictive past produced is kept, as the switch to review kept it.

    Never silently skipped: the answer says what became of each, and the header shows it.
    `status` is
    - `started`: at least one of them runs now (`variables` and `actions` each say `started`,
      `already_running`, `present` or `not_started`, with the job's last error in `reason`);
    - `present`: both were already there;
    - `in_pipeline`: a full pipeline runs and has not reached them: it reads the nature at that
      step and makes them itself;
    - `waiting`: the relevance threshold is not chosen and the default keeps more papers than
      the pipeline's paid steps take without one (`enrich_gate`): `reason` says it, and the
      Variables tab generates them once the threshold is set;
    - `empty`: no relevant paper to build them on;
    - `error`: a read failed (`reason`). The switch itself is saved either way."""
    out: dict[str, Any] = {"status": None, "variables": None, "actions": None, "reason": None}
    try:
        gate = pipeline_enrich_gate(scenario_id, "relevant")
        # A search that runs (its pipeline follows it) or a pipeline that has not reached the
        # variables reads the nature at that step and makes them itself: starting them here
        # too would pay twice, on the corpus of before. Unless that step will wait for a
        # threshold, as it would here: then the answer is `waiting`, not a promise.
        with _pipeline_jobs_lock:
            job = _user_scenario_pipeline_jobs.get(scenario_id)
            pipeline_past_variables = _pipeline_job_active(job) and (
                ((job or {}).get("steps") or {}).get("variables") or {}).get("status", "pending") != "pending"
        if _scenario_job_active(scenario_id) and not pipeline_past_variables:
            if gate["waits"]:
                return {**out, "status": "waiting", "reason": gate["reason"]}
            return {**out, "status": "in_pipeline", "variables": "in_pipeline", "actions": "in_pipeline"}
        if gate["waits"]:
            return {**out, "status": "waiting", "reason": gate["reason"]}
        if int(gate.get("relevant") or 0) == 0:
            return {**out, "status": "empty"}
        # Lazy: both modules are loaded after this one.
        from .actions import _ACTIONS_JOBS, _actions_by_lang, _maybe_generate_actions
        from .variables import generate_scenario_variables
        lang_norm = _norm_lang(lang) or "fr"
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT variables_json, recommended_actions_json, recommended_actions_lang "
                "FROM scenario_settings WHERE scenario_id = :sid"), {"sid": scenario_id}).mappings().first()
        spec = (row or {}).get("variables_json")
        if isinstance(spec, dict) and spec.get("model_spec"):
            out["variables"] = "present"
        else:
            out["variables"] = generate_scenario_variables(scenario_id, lang=lang_norm).get("status")
        if row and _actions_by_lang(row["recommended_actions_json"],
                                    row["recommended_actions_lang"]).get(lang_norm):
            out["actions"] = "present"
        elif _maybe_generate_actions(scenario_id, lang=lang_norm):
            out["actions"] = "started"
        else:
            last = _ACTIONS_JOBS.get(f"{scenario_id}:{lang_norm}") or {}
            out["actions"] = "already_running" if last.get("status") == "running" else "not_started"
            if out["actions"] == "not_started":
                out["reason"] = last.get("error")
        states = (out["variables"], out["actions"])
        out["status"] = ("present" if states == ("present", "present")
                         else "started" if any(s in ("started", "already_running") for s in states)
                         else "not_started")
    except Exception as e:                                   # noqa: BLE001 - the switch is saved
        logger.warning(f"start_predictive_steps {scenario_id}: {redact_keys(str(e))}")
        return {**out, "status": "error", "reason": redact_keys(str(e))[:300]}
    logger.info(f"Scénario {scenario_id} passé en prédictif : {out}")
    return out


# ── Copie d'un scénario ───────────────────────────────────────────────────────

#: Each column of `user_scenarios` as a copy writes it: "copy" the original's value,
#: "default" the value of a new row (left out of the INSERT), or the SQL it takes over `src`,
#: the original's row, and the parameters of `duplicate_user_scenario`. What the copy's
#: children receive is decided in api/scenario_store.py (SCENARIO_COPY_PLAN).
SCENARIO_ROW_COPY: dict[str, str] = {
    "id": ":dst", "name": ":name", "owner_user_id": ":owner", "created_ip": ":ip",
    "folder_id": ":folder", "duplicated_from": "src.id",
    # A saved scenario: never purged nor hidden as a recent search, whatever the original is.
    "pinned": "TRUE",
    # The copy is a review the caller creates: its profile is the caller's, like a new one
    # (`new_scenario_profile`), never the original's by inheritance.
    "extraction_profile": ":profile",
    "query": "copy", "mode": "copy", "filters": "copy", "kind": "copy", "sub_queries": "copy",
    "combinator": "copy", "search_strategy": "copy", "search_mode": "copy",
    "scoring_question": "copy", "scoring_question_by": "copy",
    # The eligibility criteria of the creation wizard (api/eligibility.py): the copy is the same
    # review, read against the same criteria.
    "eligibility": "copy",
    "prisma_identification": "copy", "result_count": "copy", "article_count": "copy",
    # Ready, and never running: a restart relaunches only what reads running or starting
    # (schema_boot._relaunch_orphans), so a copy is never taken for a new scenario whose search
    # or pipeline was cut. A copy that never had either keeps saying so.
    "populate_status": ("CASE WHEN src.populate_status IS NULL OR src.populate_status IN ('idle', 'done', 'unranked') "
                        "THEN src.populate_status ELSE 'done' END"),
    "pipeline_status": ("CASE WHEN src.pipeline_status IS NULL OR src.pipeline_status = 'idle' "
                        "THEN src.pipeline_status ELSE 'done' END"),
    "created_at": "default", "updated_at": "default",
    # Not watched: a copy enters the living review only when its own owner says so.
    "living_watch": "default",
    # The original's runs, none of them the copy's. `pipeline_done_at` and `pipeline_done_sha`
    # empty: the copy has none of its original's outputs, so pinning it again later runs its own
    # pipeline instead of answering "up to date", and the relaunch of an unranked search, which
    # needs a finished pipeline, never picks it.
    "pipeline_step": "default", "pipeline_progress": "default", "pipeline_started_at": "default",
    "pipeline_lang": "default", "pipeline_restarts": "default",
    "pipeline_budget_paused_at": "default", "pipeline_budget_paused_by": "default",
    "pipeline_budget_resumes_alone": "default", "populate_interrupted_at": "default",
    "pipeline_done_at": "default", "pipeline_done_sha": "default", "pipeline_done_read_at": "default",
    "pipeline_pass": "default", "pipeline_resume": "default",
    # A person's address for the original's alerts.
    "owner_email": "default",
    # LEGACY: the flags and title of the built-in catalogue, removed on 7 November 2026. No
    # code creates or reads these columns any more, but a database made before (production)
    # still has them, and a copy leaves them to their default there. A database without them
    # never meets these rules: the copy walks the live columns only.
    "is_system": "default", "hidden": "default", "title": "default",
}


@app.post("/user-scenarios/{scenario_id}/duplicate", status_code=201)
def duplicate_user_scenario(scenario_id: str, payload: ScenarioDuplicateIn | None = Body(None),
                            request: Request = None, lang: str | None = Query(None),
                            _: None = Depends(require_api_key)) -> dict[str, Any]:
    """A copy of the scenario, the caller's own, usable at once: the same question, strategy,
    filters, settings and codebook, and the same article set with its scores, so that nothing
    is searched, embedded or paid again. Two reviewers with different needs work on the same
    search independently (the ISS team, 5 November 2026: the articles of one task are not
    those of another).

    The screening decisions, double-blind votes and extraction reviews are the original
    reviewer's: copied only with `copy_decisions`. What the original computed from its own
    subset (briefs, clustering, models, the assistant's answers) is left absent, as in a new
    scenario. The column and table rules are SCENARIO_ROW_COPY here and SCENARIO_COPY_PLAN in
    api/scenario_store.py.

    One transaction at REPEATABLE READ, so that every table is copied from the same instant,
    and one INSERT ... SELECT per table (a scenario holds up to 450,000 links). The access gate
    has already refused a scenario the caller cannot read (404) and a read-only key (403).
    Refused 409 while a search or a pipeline runs for the original: the copy would hold a
    half-built article set. Answers the new scenario as the list does."""
    import uuid
    from .core import coded
    from .scenario_store import copy_scenario_children, live_columns
    payload = payload or ScenarioDuplicateIn()
    src = _get_user_scenario_or_404(scenario_id)
    if _scenario_job_active(scenario_id):
        raise HTTPException(status_code=409, detail=coded(
            "scenario_busy", "Une recherche ou un pipeline tourne pour ce scénario : dupliquez-le "
                             "quand il aura fini, pour que la copie en ait tous les articles."))
    caller = caller_of(request)
    name = payload.name or _truncate_display_name(f"{src['name']} {_msg(lang, '(copie)', '(copy)')}")
    # The original's folder, if the caller may file in it (a user key, only its own folders).
    folder = src.get("folder_id")
    if folder and caller.kind == "user":
        with engine.connect() as conn:
            owner = conn.execute(text("SELECT owner_user_id FROM user_scenario_folders WHERE id = :id"),
                                 {"id": folder}).scalar()
        folder = folder if owner == caller.user_id else None
    new_id = "usr-" + uuid.uuid4().hex[:12]
    params = {"src": scenario_id, "dst": new_id, "name": name, "owner": caller.user_id, "folder": folder,
              "ip": client_ip(request) if request is not None else None,
              "profile": new_scenario_profile(caller)}
    with engine.connect() as conn:
        conn.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            cols, exprs = [], []
            for col, _generated in live_columns(conn, "user_scenarios"):
                rule = SCENARIO_ROW_COPY.get(col)
                if rule is None:
                    logger.warning(f"duplicate {scenario_id}: user_scenarios.{col} is in no copy plan, "
                                   f"left to its default")
                if rule in (None, "default"):
                    continue
                cols.append(f'"{col}"')
                exprs.append(f'src."{col}"' if rule == "copy" else rule)
            inserted = conn.execute(text(
                f"INSERT INTO user_scenarios ({', '.join(cols)}) "
                f"SELECT {', '.join(exprs)} FROM user_scenarios src WHERE src.id = :src"), params).rowcount
            if not inserted:                                 # deleted meanwhile
                raise HTTPException(status_code=404, detail=say(
                    f"User scenario '{scenario_id}' not found",
                    f"Scénario utilisateur '{scenario_id}' non trouvé"))
            copied = copy_scenario_children(conn, scenario_id, new_id, decisions=payload.copy_decisions)
    logger.info(f"duplicate {scenario_id} -> {new_id} (decisions: {payload.copy_decisions}): "
                f"{ {k: v for k, v in copied.items() if v} }")
    return _user_scenario_card(_get_user_scenario_or_404(new_id))


# ── Dossiers (folders) ────────────────────────────────────────────────────────

@app.get("/user-scenario-folders")
def list_folders(request: Request = None) -> list[dict[str, Any]]:
    """Liste les dossiers de scénarios utilisateur : tous pour la clé maîtresse, les siens pour
    une clé d'utilisateur (api/core.py). Le nombre de scénarios d'un dossier ne compte, lui
    aussi, que ceux que la clé voit : la clé maîtresse peut ranger n'importe quel scénario
    dans n'importe quel dossier."""
    folders, fparams = visible_scenarios_sql(request, owner="f.owner_user_id")
    scenarios, sparams = visible_scenarios_sql(request, owner="s.owner_user_id", param="visible_uid_s")
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT f.id, f.name, f.color, f.sort_order, f.created_at,
                   COUNT(s.id) AS scenario_count
            FROM user_scenario_folders f
            LEFT JOIN user_scenarios s ON s.folder_id = f.id AND {scenarios}
            WHERE {folders}
            GROUP BY f.id, f.name, f.color, f.sort_order, f.created_at
            ORDER BY f.sort_order ASC, f.created_at DESC
        """), {**fparams, **sparams}).mappings().all()
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "color": r["color"],
            "sort_order": r["sort_order"],
            "scenario_count": r["scenario_count"],
            "created_at": r["created_at"].isoformat() if r.get("created_at") else None,
        }
        for r in rows
    ]


@app.post("/user-scenario-folders", status_code=201)
def create_folder(payload: FolderIn, request: Request = None,
                  _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Crée un nouveau dossier."""
    import uuid
    new_id = "fld-" + str(uuid.uuid4()).replace("-", "")[:12]
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO user_scenario_folders (id, name, color, sort_order, owner_user_id)
            VALUES (:id, :name, :color, :sort_order, :uid)
        """), {"id": new_id, "name": payload.name, "color": payload.color, "sort_order": payload.sort_order,
               "uid": caller_of(request).user_id})
    with engine.connect() as conn:
        row = conn.execute(text("SELECT id, name, color, sort_order, created_at FROM user_scenario_folders WHERE id = :id"), {"id": new_id}).mappings().first()
    # Réponse construite sur les valeurs connues (insérées) : robuste même si le
    # SELECT de relecture ne retrouve pas la ligne (race / connexion distincte).
    return {
        "id": new_id, "name": payload.name, "color": payload.color,
        "sort_order": payload.sort_order, "scenario_count": 0,
        "created_at": row["created_at"].isoformat() if row and row.get("created_at") else None,
    }


def _require_folder_access(request: Request, folder_id: str) -> None:
    """Le dossier d'un autre utilisateur n'existe pas pour une clé d'utilisateur : 404."""
    caller = caller_of(request)
    if caller.kind != "user":
        return
    with engine.connect() as conn:
        owner = conn.execute(text("SELECT owner_user_id FROM user_scenario_folders WHERE id = :id"),
                             {"id": folder_id}).first()
    if owner is None or owner[0] != caller.user_id:
        raise HTTPException(status_code=404, detail=say("Folder not found", "Dossier non trouvé"))


@app.patch("/user-scenario-folders/{folder_id}")
def patch_folder(folder_id: str, payload: FolderIn, request: Request = None,
                 _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Renomme ou recolore un dossier."""
    _require_folder_access(request, folder_id)
    with engine.begin() as conn:
        result = conn.execute(text("""
            UPDATE user_scenario_folders
            SET name = :name, color = :color, sort_order = :sort_order
            WHERE id = :id
        """), {"id": folder_id, "name": payload.name, "color": payload.color, "sort_order": payload.sort_order})
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail=say("Folder not found", "Dossier non trouvé"))
    scenarios, sparams = visible_scenarios_sql(request, owner="s.owner_user_id")
    with engine.connect() as conn:
        row = conn.execute(text(f"""
            SELECT f.id, f.name, f.color, f.sort_order, f.created_at, COUNT(s.id) AS scenario_count
            FROM user_scenario_folders f
            LEFT JOIN user_scenarios s ON s.folder_id = f.id AND {scenarios}
            WHERE f.id = :id
            GROUP BY f.id, f.name, f.color, f.sort_order, f.created_at
        """), {"id": folder_id, **sparams}).mappings().first()
    return {
        "id": row["id"], "name": row["name"], "color": row["color"],
        "sort_order": row["sort_order"], "scenario_count": row["scenario_count"],
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
    }


@app.delete("/user-scenario-folders/{folder_id}")
def delete_folder(folder_id: str, request: Request = None,
                  _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Supprime un dossier (les scénarios sont conservés, leur folder_id devient NULL)."""
    _require_folder_access(request, folder_id)
    with engine.begin() as conn:
        # Désassocier les scénarios
        conn.execute(text("UPDATE user_scenarios SET folder_id = NULL WHERE folder_id = :id"), {"id": folder_id})
        result = conn.execute(text("DELETE FROM user_scenario_folders WHERE id = :id"), {"id": folder_id})
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail=say("Folder not found", "Dossier non trouvé"))
    return {"deleted": True, "id": folder_id}


# ── Detail (compatible ScenarioDetail frontend) ───────────────────────────────

@app.get("/user-scenarios/{scenario_id}/detail")
def get_user_scenario_detail(scenario_id: str, lang: str | None = Query(None),
                             request: Request = None) -> dict[str, Any]:
    """
    Retourne les informations enrichies d'un scénario utilisateur au format ScenarioDetail.
    Compatible avec ScenarioDetailPage (boolean_queries, nl_queries, corpus_stats, etc.)
    """
    row = _get_user_scenario_or_404(scenario_id)
    # UN seul comptage pour toute l'application (cf. scenario_counts) : le bandeau de
    # cette page annonçait 433 articles pendant que le titre du corpus en annonçait 449,
    # chacun ayant compté de son côté à son propre instant.
    counts = scenario_counts(scenario_id)

    # Recherche multi-sous-requêtes : on renvoie les vraies listes booléennes /
    # naturelles. Sinon (mono-requête), la requête sauvegardée est booléenne OU en
    # langage naturel selon le mode réellement utilisé - on ne l'affiche que dans la
    # catégorie employée (évite de montrer la même requête en booléen ET en naturel).
    query_text = row["query"]
    _sub = _normalize_sub_queries(row.get("sub_queries"))
    _combinator = row.get("combinator") if row.get("combinator") in ("union", "intersection") else "union"
    _combined = _combined_query_text(query_text, _sub, _combinator)
    if _sub:
        boolean_queries = [s["text"] for s in _sub if s["kind"] == "boolean"]
        nl_queries = [s["text"] for s in _sub if s["kind"] == "natural"]
        # Facettes DANS L'ORDRE avec l'opérateur effectif de chacune (None pour la
        # principale) : les listes booléen/naturel ci-dessus perdent l'ordre et les
        # opérateurs - c'est ce qui faisait « disparaître » le ET entre deux requêtes.
        _ops = _facet_ops(_sub, _combinator)
        facets = [{"kind": s["kind"], "text": s["text"],
                   "op": (None if i == 0 else _ops[i - 1])} for i, s in enumerate(_sub)]
    else:
        # La requête sauvegardée est classée pour ce qu'elle EST, par l'heuristique que
        # la recherche applique elle-même (_looks_boolean), et non par le `mode` stocké :
        # le sélecteur de l'interface vaut « booléen » par défaut, si bien qu'une question
        # en langage naturel était rangée sous BOOLÉEN (1) / NATUREL (0) alors que la
        # recherche, elle, l'avait bel et bien traduite avant d'interroger les bases.
        _saved = [query_text] if query_text else []
        _is_boolean = bool(query_text) and _looks_boolean(query_text)
        boolean_queries = _saved if _is_boolean else []
        nl_queries = [] if _is_boolean else _saved
        facets = []

    return {
        "id": scenario_id,
        "name": row["name"],
        "title": row["name"],
        "description": _msg(lang, f"Scénario utilisateur basé sur la recherche : {_combined}",
                            f"User scenario built from the search: {_combined}"),
        "cluster": "user",
        "recommended_actions": [],
        "boolean_queries": boolean_queries,
        "nl_queries": nl_queries,
        "evidence_extraction_prompt": "",
        "model_info": {},
        "alert_thresholds": {
            "green": {"label": _msg(lang, "Normal", "Normal"), "threshold": 0},
            "orange": {"label": _msg(lang, "Vigilance", "Watch"), "threshold": 50},
            "red": {"label": _msg(lang, "Alerte", "Alert"), "threshold": 80},
        },
        "databases": ["PubMed"],
        "outcome_definition": "",
        "variables_detail": {},
        "keywords": [w for w in query_text.split() if len(w) > 3][:10],
        "clinical_rationale": "",
        # `corpus_stats` garde sa forme historique, mais ses valeurs viennent du
        # comptage commun. `counts` expose le jeu complet, identique à celui que
        # renvoient /corpus, /embedding-status et /counts.
        "corpus_stats": {
            "total": counts["total"],
            "with_fulltext": counts["with_fulltext"],
            "years_covered": counts["years_covered"],
            "journals_count": counts["journals_count"],
            "year_min": counts["year_min"],
            "year_max": counts["year_max"],
        },
        "counts": counts,
        "is_user_scenario": True,
        "query": query_text,
        "combined_query": _combined,
        "facets": facets,
        "combinator": _combinator if _sub else None,
        "mode": row["mode"],
        "kind": normalise_kind(row.get("kind")),
        "capabilities": scenario_capabilities(row.get("kind"), row.get("extraction_profile")),
        "extraction_profile": normalise_profile(row.get("extraction_profile")),
        # This key's role in the review (api/core.py, `scenario_role`): what the page shows it.
        "my_role": scenario_role(caller_of(request), scenario_id) or SCENARIO_OWNER,
        "filters": row.get("filters") or {},
        # The criteria the screening judges by, shown and corrected at step 1.
        "eligibility": row.get("eligibility") or None,
        "pinned": bool(row.get("pinned", False)),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        # L'interrupteur du cross-encoder, lu À LA LECTURE (cf. scenario_store) : la page
        # du scénario en tire tout ce qu'elle montre du rerank. Éteint, elle n'en montre
        # rien, ni ligne, ni colonne, ni curseur. Elle le devinait d'un champ de
        # `/rerank/status`, une seconde lecture qui arrivait après le reste de la page.
        "cross_encoder_enabled": cross_encoder_enabled(),
    }


# ── Corpus (compatible fetchScenarioCorpus frontend) ──────────────────────────


def _with_eligibility(article: dict[str, Any], checks: tuple[str, ...]) -> dict[str, Any]:
    """A corpus record with its eligibility (`record_eligibility`) in place of the columns it
    was read from; null for a review without criteria."""
    row = {k: article.pop(k) for k in [k for k in article if k.startswith("el_")]}
    article["eligibility"] = record_eligibility(row, checks)
    return article

@app.get("/user-scenarios/{scenario_id}/corpus")
def get_user_scenario_corpus(
    scenario_id: str,
    limit: int = Query(CORPUS_PAGE_DEFAULT, ge=1, le=CORPUS_PAGE_MAX),
    offset: int = Query(0, ge=0),
    year_from: int | None = None,
    year_to: int | None = None,
    fulltext_only: bool = False,
    source: str | None = None,
    threshold: float | None = None,
    q: str | None = None,
    relevant_only: bool = False,
    abstract_chars: int | None = Query(None, ge=0, le=20000),
    sort: str = "relevance",
    no_abstract: bool = False,
    page_only: bool = False,
    with_abstract: bool = False,
    language: str | None = None,
    no_fulltext: bool = False,
    concepts: str | None = None,
    concept_mode: str = "any",
    ids_only: bool = False,
    to_screen: bool = False,
    eligibility: str | None = None,
) -> dict[str, Any]:
    """
    Retourne le corpus d'articles pour un scénario utilisateur.
    Compatible avec fetchScenarioCorpus (même format de réponse).

    `sort` : `relevance` (défaut, l'ordre partagé de l'application), `year_desc` ou
    `year_asc`. Le tri par année se fait ICI, sur tout le corpus : la page de recherche
    n'en télécharge que les deux cents premiers, et les retrier dans le navigateur ne
    montrait que les plus récents de ces deux cents-là.

    `no_abstract` ne liste que les notices SANS résumé : gardées au corpus, hors du
    sous-ensemble pertinent tant qu'un relecteur ne les inclut pas, elles se jugent sur
    leur titre. Chaque article porte `has_abstract`.

    The corpus filters on a record's own properties (api/bulk_screening.py counts each of
    their values): `no_abstract` / `with_abstract`, `language` (`en`, `other`, `unknown`:
    api/languages.py) and `fulltext_only` / `no_fulltext`. Read through the conditions the
    bulk exclusion reads (`corpus_filter_conditions`), so that the list shows exactly the
    records a confirmation counts. Each article carries `language_iso` and
    `language_source`.

    `concepts` (`type:label` items separated by `|`, the label being the concept map's
    canonical English one, a place its ISO2 code) keeps the records carrying at least one of
    them (`concept_mode=any`) or every one (`all`), read in the concept table
    (api/concept_table.py) with the key of the map and of its export; the bulk exclusion
    reads the same condition. The scenario's relevant records are indexed before the list is
    read; `concepts_pending` says how many of its other records wait for the background
    worker.

    `to_screen=true` keeps the records left to screen: above the threshold of the view (a
    score at or over it, and an abstract) and decided by nobody in this review, the likeliest
    first once the model has learned from the decisions (`learned_score`, api/learning.py),
    in the order of relevance before. With `no_abstract=true`, the undecided records without
    an abstract instead, to judge on their title. The screening queue reads them one at a time (Lot C), and their number is
    the one the next action says: the candidates of `screeningState`, `above_threshold`,
    less those already included or excluded. It answers the records and `filtered_total`,
    how many are left, and none of the counts of the whole corpus nor its distributions:
    the queue shows none of them, and on a review of 137,000 records they were 4.8 s of the
    5.1 s each batch of the queue took (production, 10 December 2026). `queue_only` says so.

    `ids_only=true` answers the ids of the whole filtered view, in its order, instead of a
    page (at most CORPUS_IDS_MAX, `truncated` beyond): the export of exactly the records the
    list shows goes through them (POST .../articles/export).

    `abstract_chars` tronque le résumé de chaque article à N caractères : la page de
    résultats de recherche n'affiche qu'un extrait (600 caractères) et lit le résumé
    complet via /documents/{id} au clic - envoyer 10 000 résumés entiers pesait des
    dizaines de Mo pour rien. Sans le paramètre, le résumé complet est renvoyé.

    `q` cherche DANS le corpus : titre, résumé, auteurs, revue, mots-clés, DOI, PMID.
    La liste est paginée côté serveur, donc chercher dans la page affichée n'aurait
    cherché que dans les cent premiers articles sur plusieurs milliers. Les mots sont
    cumulatifs (tous doivent apparaître), insensibles à la casse et aux accents, et
    une suite entre guillemets est cherchée telle quelle. `relevant_only` restreint la
    recherche au sous-ensemble pertinent, par la porte commune (seuil ou inclusion par
    un relecteur, jamais un exclu) - « chercher au moins dans les pertinents ».

    Ces deux paramètres filtrent la VUE : `total` reste la taille du corpus et
    `filtered_total` dit combien d'articles la vue retient.

    A LATER PAGE asked with `page_only=true` (`offset > 0`, "load more") carries its
    articles and nothing it shares with the first one: the counters (`scenario_counts`),
    the filtered total and the two distributions are those of the first page, which the
    screen keeps, and they were recomputed over the whole scenario for every page (audit
    A4-20). Such an answer says so (`page_only: true`) and omits those keys, so that
    merging it over the first page keeps them. The slim answer is asked for, never
    assumed: a later page without the flag is answered whole, as before, because a
    screen loaded before this change replaces its data with the page it receives, and
    without `total` or the distributions its corpus tab threw on the next render. The
    flag is ignored on the first page, which always carries everything.
    """
    from .relevance import _maybe_autorerank, _rerank_job_active  # lazy: relevance is loaded after this module
    if sort not in ("relevance", "year_desc", "year_asc"):
        raise HTTPException(status_code=422,
                            detail=say("sort must be relevance, year_desc or year_asc",
                                       "sort doit valoir relevance, year_desc ou year_asc"))
    # A direct caller (another route that delegates here) leaves these to their defaults.
    with_abstract = with_abstract is True
    no_fulltext = no_fulltext is True
    language = language if isinstance(language, str) and language else None
    if language is not None and language not in CORPUS_LANGUAGE_FILTERS:
        raise HTTPException(status_code=422,
                            detail=f"language must be one of {', '.join(CORPUS_LANGUAGE_FILTERS)}")
    if (no_abstract and with_abstract) or (fulltext_only and no_fulltext):
        raise HTTPException(status_code=422,
                            detail=say("no_abstract and with_abstract, or fulltext_only and no_fulltext, "
                                       "exclude each other",
                                       "no_abstract et with_abstract, ou fulltext_only et no_fulltext, "
                                       "s'excluent l'un l'autre"))
    concept_refs = parse_concept_param(concepts if isinstance(concepts, str) else None)
    concept_mode = check_concept_mode(concept_mode)
    eligibility = eligibility if isinstance(eligibility, str) and eligibility else None
    ids_only = ids_only is True
    to_screen = to_screen is True
    row = _get_user_scenario_or_404(scenario_id)
    # Endpoint ouvert : la page est bornée par `Query(..., le=CORPUS_PAGE_MAX)`, donc un
    # `?limit=100000` répond 422 avant d'arriver ici. L'ancienne borne (100 000, « couvre
    # largement le plus gros corpus ») ÉTAIT le corpus entier : 109 Mo pour 41 000
    # articles, et le processus tué pour mémoire le 28 octobre 2026.
    # Un appelant DIRECT (une autre route qui délègue ici, un test) ne passe pas par
    # FastAPI : les valeurs par défaut sont alors les objets `Query(...)` eux-mêmes. Ce
    # qui n'est pas un entier vaut la valeur par défaut, et la borne tient aussi pour lui.
    if not isinstance(limit, int) or isinstance(limit, bool):
        limit = CORPUS_PAGE_DEFAULT
    if not isinstance(offset, int) or isinstance(offset, bool):
        offset = 0
    limit = max(1, min(int(limit), CORPUS_PAGE_MAX))
    offset = max(0, int(offset))
    # Même protection pour `abstract_chars` : l'objet `Query(None, ...)` n'est pas None, et
    # la requête partait tronquée sur un paramètre impossible à lier. Ce qui n'est pas un
    # entier ne tronque rien, comme l'absence du paramètre.
    if not isinstance(abstract_chars, int) or isinstance(abstract_chars, bool):
        abstract_chars = None
    _abstract_sql = "d.abstract" if abstract_chars is None else "LEFT(d.abstract, :abstract_chars)"
    # Par article : son résumé a-t-il été coupé par `abstract_chars` ? L'écran affiche
    # l'extrait et va chercher le résumé entier (/documents/{id}) au dépliage, seulement
    # quand il manque quelque chose.
    _abstract_cut_sql = ("FALSE" if abstract_chars is None
                         else "(length(d.abstract) > :abstract_chars)")
    _year_order = {"year_desc": "d.year DESC NULLS LAST, ",
                   "year_asc": "d.year ASC NULLS LAST, "}.get(sort, "")
    # Seuil effectif : paramètre explicite (curseur en direct) > seuil EN VIGUEUR du
    # scénario, par la lecture commune (scenario_threshold_info). Elle était recopiée ici
    # avec un 0.45 en dur et un `except: pass` : une erreur de base affichait le corpus à
    # 0.45 sans un mot, comme si c'était son seuil.
    if threshold is not None:
        eff_threshold = float(threshold)
        threshold_chosen = True
    else:
        _thr_info = scenario_threshold_info(scenario_id)
        eff_threshold, threshold_chosen = _thr_info["threshold"], _thr_info["chosen"]
    # Conditions de filtre (article_scenarios géré par JOIN)
    conditions = [
        "(d.is_duplicate IS NULL OR d.is_duplicate = FALSE)",
    ]
    params: dict[str, Any] = {"sid": scenario_id, "limit": limit, "offset": offset}
    if year_from:
        conditions.append("d.year >= :year_from")
        params["year_from"] = year_from
    if year_to:
        conditions.append("d.year <= :year_to")
        params["year_to"] = year_to
    if source:
        conditions.append("d.source = :source")
        params["source"] = source
    # The record's own properties: an abstract or none, a language, a full text held (the
    # stored flag `has_fulltext_chunk`, legacy `full_text` chunks included, as the extraction
    # and the readiness panel read it) or none. The bulk exclusion reads the same conditions.
    conditions.extend(corpus_filter_conditions(
        abstract=False if no_abstract else (True if with_abstract else None),
        language=language,
        fulltext=True if fulltext_only else (False if no_fulltext else None)))
    # Lié une fois pour toutes : la porte de pertinence et le tri le lisent, et les
    # requêtes de distribution partagent le même WHERE.
    params["threshold"] = eff_threshold
    if relevant_only:
        conditions.append(relevant_gate_sql(doc="d", link="ars", thr=":threshold"))
    if to_screen:
        # The records without an abstract are in no other queue: asked for with `no_abstract`,
        # they are the ones left to judge on their title.
        conditions.append(undecided_sql("d", "ars") if no_abstract
                          else to_screen_sql("d", "ars", ":threshold"))
    # The concepts a record carries, in the concept table, brought up to date first for the
    # scenario's relevant records at the threshold of the view.
    concepts_pending = None
    if concept_refs:
        concepts_pending = ensure_scenario_concepts(scenario_id, eff_threshold)["pending"]
        _concept_sql, _concept_params = concept_filter_sql(
            concept_refs, concept_mode, synonyms=scenario_synonyms(scenario_id))
        conditions.append(_concept_sql)
        params.update(_concept_params)
    # The eligibility pre-screen (api/eligibility.py): each record carries its verdict against
    # the review's criteria, and `eligibility=<check>` keeps the records that fail that check,
    # the condition the bulk exclusion of that criterion reads.
    _el_checks, _el_params = eligibility_checks_sql(row.get("eligibility"))
    _el_names = tuple(c for c in ELIGIBILITY_CHECKS if c in _el_checks)
    _el_cols = "".join(f", {_el_checks[c]} AS el_{c}" for c in _el_names)
    if "design" in _el_names:
        _el_cols += f", {design_key_sql()} AS el_design_key"
    if eligibility:
        _el_cond, _el_cond_params = eligibility_filter_sql(row.get("eligibility"), eligibility)
        conditions.append(_el_cond)
        params.update(_el_cond_params)
    # Recherche DANS le corpus : tous les termes doivent apparaître. Les articles qui les
    # portent sont trouvés UNE fois, parmi ceux du scénario qui passent déjà les filtres
    # ci-dessus, puis les quatre requêtes de la vue les lisent par identifiant
    # (cf. corpus_search_ids_sql : posé dans leur WHERE, le prédicat pouvait balayer
    # toute la bibliothèque, quatre fois).
    _terms = corpus_search_terms(q or "")
    _term_params = {f"cq_{_i}": _term for _i, _term in enumerate(_terms)}
    _screated = row.get("created_at")
    _filtered = bool(year_from or year_to or source or fulltext_only or _terms or relevant_only
                     or no_abstract or with_abstract or language or no_fulltext or concept_refs
                     or to_screen or eligibility)
    # The whole answer, unless a later page asks for its articles only (`page_only`). A
    # direct caller gets the plain default, False.
    whole = not (offset > 0 and page_only is True)
    # The queue follows what the decisions taught; a record the model has not scored yet comes
    # after those it has, in the order of relevance.
    if to_screen and not _year_order:
        _year_order = "ars.learned_score DESC NULLS LAST, "
    # The screening queue counts what is left to screen, and nothing else (see above).
    counting = whole and not to_screen
    counts: dict[str, Any] = {}
    filtered_total = None
    unscored = 0
    year_dist: list = []
    source_dist: list = []
    source_breakdown: dict[str, int] = {}
    with engine.connect() as conn:
        if _terms:
            _hits = conn.execute(
                text(corpus_search_ids_sql(list(_term_params), " AND ".join(conditions))),
                {**{k: v for k, v in params.items() if k not in ('limit', 'offset')},
                 **_term_params}).scalars().all()
            conditions.append("d.id = ANY(CAST(:cq_ids AS bigint[]))")
            params["cq_ids"] = [int(i) for i in _hits]
        where = " AND ".join(conditions)
        if ids_only:
            # The whole view, its ids only, in the list's order: what an export of "the
            # records listed" reads, never more than the export by ids takes.
            _ids = [int(i) for i in conn.execute(text(f"""
                SELECT d.id
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
                WHERE {where}
                ORDER BY {_year_order}{relevance_order_sql('d', 'ars', ':threshold')}
                LIMIT :ids_cap
            """), {**{k: v for k, v in params.items() if k not in ('limit', 'offset')},
                   "ids_cap": CORPUS_IDS_MAX + 1}).scalars().all()]
            return {"scenario_id": scenario_id, "threshold": eff_threshold,
                    "ids": _ids[:CORPUS_IDS_MAX], "truncated": len(_ids) > CORPUS_IDS_MAX,
                    "max": CORPUS_IDS_MAX,
                    **({"concepts_pending": concepts_pending} if concept_refs else {})}
        # Les compteurs du corpus viennent du comptage COMMUN (scenario_counts) : une
        # instruction, un instantané, les mêmes nombres que /detail et /embedding-status.
        # Les filtres de la vue (année, source, texte intégral) ne changent PAS la
        # taille du corpus ; quand il y en a, on compte à part la vue filtrée et on
        # renvoie les deux - `total` reste le corpus, `filtered_total` la vue.
        if counting:
            counts = scenario_counts(scenario_id, threshold=eff_threshold, conn=conn)
            unscored = counts["unscored"]
        if whole and _filtered:
            filtered_total = int(conn.execute(text(f"""
                SELECT COUNT(*)
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
                WHERE {where}
            """), {k: v for k, v in params.items() if k not in ('limit', 'offset')}).scalar() or 0)
        articles = conn.execute(text(f"""
            SELECT
                d.id, d.title, {_abstract_sql} AS abstract, {_abstract_cut_sql} AS abstract_cut,
                d.year, d.source, d.url,
                d.authors, d.doi, d.journal, d.keywords, d.language,
                d.language_iso, d.language_source,
                d.study_design, d.sample_size, d.country, d.citation_count,
                d.open_access, d.pmid, d.publication_type, d.quality_score,
                {screening_status_sql('d', 'ars')} AS screening_status,
                -- NULL quand l'article n'est pas encore scoré : l'afficher 0.00 le
                -- confondait avec un vrai zéro. La porte le compte 0, l'écran dit « non scoré ».
                ars.similarity_score AS similarity_score,
                ars.rerank_score AS rerank_score,
                -- Sans résumé, un score ne lit que le titre : il ne place pas l'article
                -- au-dessus du seuil (cf. la porte de pertinence).
                (COALESCE(ars.similarity_score, 0.0) >= :threshold AND {has_abstract_sql('d')}) AS above_threshold,
                {has_abstract_sql('d')} AS has_abstract,
                -- is_new : ingéré pendant CE scénario (vs déjà présent en base).
                -- Donne un sens au badge "Nouveau" vs "Base locale" côté UI.
                (:screated IS NOT NULL AND d.created_at >= :screated) AS is_new,
                {has_fulltext_chunk_sql('d')} AS has_fulltext
                {_el_cols}
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
            WHERE {where}
            -- L'ordre de pertinence, par la fonction partagée : l'export et cet écran
            -- en avaient deux différents, sous une docstring promettant le même. Trié
            -- par année, il départage les années égales.
            ORDER BY {_year_order}{relevance_order_sql('d', 'ars', ':threshold')}
            LIMIT :limit OFFSET :offset
        """), {**params, **_el_params, 'threshold': eff_threshold, 'screated': _screated,
               **({'abstract_chars': int(abstract_chars)} if abstract_chars is not None else {})}).mappings().all()
        if counting:
            year_dist, source_dist, source_breakdown = _corpus_distributions(
                conn, where, {k: v for k, v in params.items() if k not in ('limit', 'offset')}, _screated)

    # Auto-score : si des articles ne sont pas encore scorés, on lance le rerank
    # en arrière-plan (une fois). Le seuil devient alors exploitable. La première page
    # l'a déjà demandé : une page suivante (`page_only`) ne relit pas les compteurs pour le savoir.
    rerank_running = _maybe_autorerank(scenario_id) if unscored > 0 else False

    out: dict[str, Any] = {
        "scenario_id": scenario_id,
        "scenario_title": row["name"],
        # Lu sur le signe de vie du job : une entrée « en cours » laissée par un fil tué
        # au redémarrage faisait afficher un scoring en cours pour toujours.
        "rerank_running": rerank_running or _rerank_job_active(scenario_id),
        "threshold": eff_threshold,
        # Faux tant que personne n'a réglé le seuil : la vue tourne sur le seuil de départ.
        "threshold_chosen": threshold_chosen,
        "offset": offset,
        "limit": limit,
        "abstract_truncated": abstract_chars is not None,
        "articles": [_with_eligibility(a, _el_names) for a in with_notices(articles)],
        "page_only": not whole,
        "is_user_scenario": True,
    }
    if concept_refs:
        out["concepts_pending"] = concepts_pending
    if whole and not counting:
        out.update({"queue_only": True, "filtered_total": filtered_total})
    if not counting:
        return out
    total = counts["total"]
    with_fulltext = counts["with_fulltext"]
    out.update({
        "total": total,
        "above_threshold": counts["above_threshold"],
        "below_threshold": counts["below_threshold"],
        "unscored": unscored,
        # Les notices sans résumé, à juger sur leur titre (`no_abstract=true` les liste) :
        # above + below + unscored + no_abstract = total.
        "no_abstract": counts["no_abstract"],
        # Ce que les extractions lisent VRAIMENT : la porte commune, comptée. Distinct de
        # `above_threshold`, qui n'est qu'un partage par le score.
        "relevant": counts["relevant"],
        "from_local": counts["from_local"] if _screated else None,
        "newly_fetched": counts["newly_fetched"] if _screated else None,
        "docs_with_fulltext": with_fulltext,
        "docs_abstract_only": max(0, total - with_fulltext),
        # Le corpus COMPLET quand la vue est filtrée par année / source / texte
        # intégral : `total` reste la taille du corpus, pas celle de la vue.
        "filtered_total": filtered_total,
        "counts": counts,
        "source_breakdown": source_breakdown,
        "year_distribution": [{"year": r["year"], "count": int(r["cnt"])} for r in year_dist],
        "source_distribution": [{"source": r["source"], "count": int(r["cnt"])} for r in source_dist],
    })
    return out


def _corpus_distributions(conn, where: str, params: dict[str, Any],
                          screated: Any) -> tuple[list, list, dict[str, int]]:
    """The two distributions of the corpus view (by year, by source) and the source badges
    of the search page, over the view's WHERE (`params` binds it, without the page's
    `limit` and `offset`). Not read for a later page asked with `page_only` (cf.
    get_user_scenario_corpus)."""
    year_dist = conn.execute(text(f"""
        SELECT d.year, COUNT(*) AS cnt
        FROM literature_document d
        JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
        WHERE {where}
          AND d.year >= 1800 AND d.year <= EXTRACT(YEAR FROM CURRENT_DATE)::int
        GROUP BY d.year ORDER BY d.year DESC
    """), params).mappings().all()
    # Répartition par source, en distinguant la base locale (docs déjà en base
    # avant ce scénario) des références ramenées en direct par les APIs pendant
    # la construction du corpus (docs créés après la création du scénario).
    # PAS de LIMIT SQL : un ancien « LIMIT 12 » coupait les sources classées #13+
    # (arXiv, bioRxiv, medRxiv, OpenAIRE…) → la SOMME des badges était inférieure au
    # compteur d'en-tête (p.ex. 5758 badges vs 6031 total). On récupère TOUTES les
    # sources et on regroupe la traîne dans « Autres » ci-dessous, si bien que la
    # somme des badges = le total du corpus.
    source_dist = conn.execute(text(f"""
        SELECT d.source,
               COUNT(*) AS cnt,
               COUNT(*) FILTER (WHERE :screated IS NULL OR d.created_at < :screated) AS local_cnt,
               COUNT(*) FILTER (WHERE :screated IS NOT NULL AND d.created_at >= :screated) AS live_cnt
        FROM literature_document d
        JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
        WHERE {where}
        GROUP BY d.source ORDER BY cnt DESC
    """), {**params, 'screated': screated}).mappings().all()
    # Dict {source: n_local, "source (live)": n_live} pour le panneau de recherche.
    # On détaille les 12 plus grosses sources ; le reste est regroupé dans « Autres »
    # (local + live) → les badges totalisent EXACTEMENT le compteur du corpus.
    source_breakdown: dict[str, int] = {}
    _TOP_SOURCES = 12
    _tail_local = _tail_live = 0
    for _i, r in enumerate(source_dist):
        _src = r["source"] or "Autre"
        _lc, _vc = int(r["local_cnt"] or 0), int(r["live_cnt"] or 0)
        if _i < _TOP_SOURCES:
            if _lc > 0:
                source_breakdown[_src] = _lc
            if _vc > 0:
                source_breakdown[f"{_src} (live)"] = _vc
        else:
            _tail_local += _lc
            _tail_live += _vc
    if _tail_local > 0:
        source_breakdown["Autres"] = _tail_local
    if _tail_live > 0:
        source_breakdown["Autres (live)"] = _tail_live
    return year_dist, source_dist, source_breakdown


# Verrous pour protéger l'accès concurrent aux états de jobs en mémoire (H-4)
_populate_jobs_lock = threading.Lock()
_pipeline_jobs_lock = threading.Lock()

_user_scenario_populate_jobs: dict[str, dict] = {}
register_job_registry("search", _user_scenario_populate_jobs, lock=_populate_jobs_lock)
_user_scenario_pipeline_jobs: dict[str, dict] = {}
register_job_registry("pipeline", _user_scenario_pipeline_jobs, lock=_pipeline_jobs_lock)
#: Un pipeline qui a fini ses étapes en laissant son extraction tourner en arrière-plan :
#: son job (`job`, le dict de ce passage-là), ce qu'il a lu (`sha`) et depuis quand
#: (`read_from`), jusqu'à ce que la fin de l'extraction écrive sa date et son empreinte
#: (pipeline._close_pipeline_after_extraction). Lu par l'épinglage
#: (`_pipeline_awaits_its_extraction`), sous `_pipeline_jobs_lock`. À côté du job et non
#: dedans : la route de statut sert le job tel quel.
_pipelines_awaiting_extraction: dict[str, dict] = {}


def _job_snapshot(jobs: dict, lock, key: str) -> dict | None:
    """Une COPIE profonde du job, prise sous son verrou. La réponse se sérialise hors de
    tout verrou pendant que le fil du travail écrit encore dans le dict vivant et dans ses
    sous-dicts (`steps`, `sources`) : itérer le dict vivant pouvait lever « dictionary
    changed size during iteration », et la route de statut répondait 500 (audit A3-14).
    Un écrivain qui ne prend pas le verrou peut encore changer la taille d'un dict pendant
    la copie : elle est alors refaite."""
    import copy
    with lock:
        job = jobs.get(key)
        if job is None:
            return None
        for _ in range(8):
            try:
                return copy.deepcopy(job)
            except RuntimeError:
                continue
        # Toujours en mouvement : chaque champ copié seul, à partir d'une liste prise d'un
        # coup (`list(dict.items())` ne lève pas), et un champ qui bouge encore est omis.
        out: dict = {}
        for k, v in list(job.items()):
            try:
                out[k] = copy.deepcopy(v)
            except RuntimeError:
                continue
        return out


#: Silence au-delà duquel une entrée « en cours » est tenue pour morte : un fil tué ou
#: pendu sur une socket répondait « already_running » jusqu'au redémarrage suivant (audit
#: A4-21). La recherche donne signe de vie à chaque résultat de source (son budget de
#: fédération est de 2 700 s au plus), le pipeline à chaque étape (une étape peut durer
#: des heures).
POPULATE_STALE_S = 3600.0
PIPELINE_STALE_S = 3 * 3600.0
#: Relances d'un pipeline ou d'une recherche interrompus que le démarrage accorde avant de
#: marquer le scénario failed (audit A4-05). Pour un scénario NEUF seulement : celui d'un
#: scénario existant n'est pas relancé du tout (cf. schema_boot._relaunch_orphans).
PIPELINE_RESTART_BUDGET = 3


def _pipeline_job_active(job: dict | None) -> bool:
    """Un pipeline en mémoire qui donne encore signe de vie. `_job_is_active` lit `status` ;
    le pipeline porte `overall_status`, et ses étapes durent plus longtemps."""
    import time as _t
    if not job or job.get("overall_status") not in ("running", "starting"):
        return False
    last = job.get("heartbeat") or job.get("started_at") or 0
    return (_t.time() - float(last)) < PIPELINE_STALE_S


def _clear_populate_interrupted(scenario_id: str) -> None:
    """Une recherche (ou un pipeline, qui la refait) démarre : la marque d'une recherche
    qu'un redémarrage avait coupée s'efface (cf. schema_boot._mark_orphan_stopped). À part,
    pour qu'une base sans la colonne garde au moins l'état du lancement. Jamais bloquant."""
    try:
        with engine.begin() as _c:
            _c.execute(text("UPDATE user_scenarios SET populate_interrupted_at = NULL "
                            "WHERE id = :sid AND populate_interrupted_at IS NOT NULL"), {"sid": scenario_id})
    except Exception as _e:                              # noqa: BLE001 - jamais bloquant
        logger.warning(f"populate_interrupted_at {scenario_id}: {_e}")


def _launch_populate_job(scenario_id: str, query: str, filters: dict, max_results: int,
                         include_live: bool = True, lang: str | None = None,
                         force_live: bool = False, auto_pipeline: bool = True,
                         watch: bool = False, by: str | None = None) -> str:
    """
    Démarre un job d'ingestion en arrière-plan pour un scénario, en garantissant
    qu'un seul job tourne à la fois (verrou partagé). Renvoie l'état : "started"
    ou "already_running". Utilisé par /populate ET /search/live afin qu'aucun des
    deux ne lance un populate concurrent sur le même scénario.
    """
    from .pipeline import _run_user_scenario_populate  # lazy: pipeline is loaded after this module
    from .core import _job_is_active
    import threading
    import time as _t
    with _populate_jobs_lock:
        job = _user_scenario_populate_jobs.get(scenario_id)
        if _job_is_active(job, stale_after=POPULATE_STALE_S):
            return "already_running"
        if job and job.get("status") == "running":
            logger.warning(f"Populate {scenario_id}: entrée « en cours » sans signe de vie depuis "
                           f"{POPULATE_STALE_S:.0f} s, remplacée.")
        _now = _t.time()
        _user_scenario_populate_jobs[scenario_id] = {
            "status": "running", "started_at": _now, "heartbeat": _now,
            "ingested": 0, "errors": 0, "total_found": 0,
            "sources": source_counters(),
        }
    # Persister l'état « en cours » : la liste des scénarios et l'indicateur global
    # (/activity) le lisent en base - une recherche lancée puis quittée (autre page,
    # rechargement) reste ainsi visible et retrouvable. Remis à done/error à la fin
    # du run ; les orphelins d'un redémarrage sont passés à 'error' au démarrage.
    try:
        with engine.begin() as _c:
            _c.execute(text("UPDATE user_scenarios SET populate_status = 'running', pipeline_lang = :lang, "
                            "updated_at = NOW() WHERE id = :sid"),
                       {"sid": scenario_id, "lang": _norm_lang(lang) or "fr"})
    except Exception as _e:                              # noqa: BLE001 - jamais bloquant
        logger.warning(f"populate_status=running {scenario_id}: {_e}")
    _clear_populate_interrupted(scenario_id)
    def _guarded() -> None:
        # The job's own error handling starts inside the function; anything raised
        # before it (a missing dependency at its imports, say) killed the thread and
        # left the job "running" forever, with the search page polling it. Seen by
        # the browser smoke test on an API without `requests`.
        try:
            _run_user_scenario_populate(scenario_id, query, filters or {}, max_results, None, include_live,
                                        _norm_lang(lang) or "fr", force_live=force_live,
                                        auto_pipeline=auto_pipeline, watch=watch, by=by)
        except BaseException as _e:                          # noqa: BLE001
            logger.error(f"Populate {scenario_id} crashed before its own error handling: {_e}", exc_info=True)
            _job = _user_scenario_populate_jobs.get(scenario_id)
            if _job is None or _job.get("status") == "running":
                _user_scenario_populate_jobs[scenario_id] = {
                    "status": "error", "error": f"{type(_e).__name__}: {_e}",
                    "ingested": (_job or {}).get("ingested", 0),
                }
            try:
                with engine.begin() as _c:
                    _c.execute(text("UPDATE user_scenarios SET populate_status = 'error', updated_at = NOW() "
                                    "WHERE id = :sid"), {"sid": scenario_id})
            except Exception as _e2:                          # noqa: BLE001 - jamais bloquant
                logger.warning(f"populate_status=error {scenario_id}: {_e2}")

    threading.Thread(target=_guarded, daemon=True).start()
    return "started"


@app.post("/user-scenarios/{scenario_id}/populate")
def populate_user_scenario(
    scenario_id: str,
    # LE plafond par source de l'application (LIVE_MAX_PER_SOURCE, 2000 par défaut),
    # et non un 100000 écrit ici. `_run_user_scenario_populate` le ramenait de toute
    # façon à LIVE_MAX_PER_SOURCE, mais la valeur annoncée dans la réponse et dans
    # l'OpenAPI était l'autre : la documentation de l'API promettait un corpus que le
    # code ne construit pas.
    max_results: int = LIVE_MAX_PER_SOURCE,
    include_live: bool = True,
    lang: str | None = Query(None),
    force_live: bool = False,
    auto_pipeline: bool = True,
    exclude_preprints: bool | None = None,
    include_library: bool | None = None,
    europepmc_full_text: bool | None = None,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """
    Construit le corpus du scénario = requête booléenne sur (base locale ∪ live).
    Plafond LIVE_MAX_PER_SOURCE par source. include_live=False : base locale seule.
    force_live=True : ignorer le cache des réponses des sources (SOURCE_CACHE_TTL_S).
    La recherche est EXHAUSTIVE : toutes les notices que chaque base appariant le booléen
    renvoie (cf. _run_user_scenario_populate). Il n'y a plus de recherche standard, et un
    paramètre `exhaustive` d'un ancien appelant est ignoré.
    auto_pipeline=false : ne pas enchaîner le pipeline complet après cette recherche.
    exclude_preprints=true : recherche SANS préprints (serveurs de préprints non
    interrogés, préprints rendus par les autres bases retirés avant le screening, et dits
    sur la carte PRISMA) ; false : avec. Enregistré dans les filtres du scénario ; absent,
    c'est le choix déjà enregistré qui s'applique.
    include_library=true: the articles LiteRev already holds that match the strategy join the
    review too; false: the kind's default, for a review only what the databases return
    (`databases_only`). europepmc_full_text=
    true: Europe PMC reads the full texts too; false: titles and abstracts, the default. Both
    are recorded in the scenario's filters; absent, the recorded choice applies.
    """
    row = _get_user_scenario_or_404(scenario_id)
    query = row["query"]
    if exclude_preprints is not None:
        set_scenario_exclude_preprints(scenario_id, bool(exclude_preprints))
    if include_library is not None:
        set_scenario_search_option(scenario_id, "databases_only", False if include_library else None)
    if europepmc_full_text is not None:
        set_scenario_search_option(scenario_id, "europepmc_full_text", True if europepmc_full_text else None)
    if (exclude_preprints, include_library, europepmc_full_text) != (None, None, None):
        row = _get_user_scenario_or_404(scenario_id)

    # `lang` : la langue de l'interface qui lance la recherche : les résumés de clusters
    # précalculés à la fin le sont dans cette langue (plus de première ouverture qui attend).
    if _launch_populate_job(scenario_id, query, row.get("filters") or {}, max_results, include_live,
                            _norm_lang(lang), force_live=force_live,
                            auto_pipeline=auto_pipeline, by=actor_of(request)) == "already_running":
        job = _user_scenario_populate_jobs.get(scenario_id) or {}
        return {
            "scenario_id": scenario_id,
            "status": "already_running",
            "message": say("An ingestion is already running for this scenario.",
                           "Une ingestion est déjà en cours pour ce scénario."),
            "ingested": job.get("ingested", 0),
        }

    return {
        "scenario_id": scenario_id,
        "status": "started",
        "query": query,
        "max_results": max_results,
        "search_mode": "exhaustive",
        "exclude_preprints": excludes_preprints(row.get("filters")),
        "message": say(f"Multi-source ingestion started in the background for '{row['name']}' "
                       + ("(DB Cache + PubMed + OpenAlex + Crossref + EuropePMC + "
                          "Semantic Scholar + DOAJ + ClinicalTrials.gov + CORE + OpenAIRE; "
                          "preprints excluded). "
                          if excludes_preprints(row.get("filters")) else
                          "(DB Cache + PubMed + OpenAlex + Crossref + EuropePMC + Europe PMC preprints + "
                          "Semantic Scholar + DOAJ + ClinicalTrials.gov + CORE + arXiv + OpenAIRE). ")
                       + "Follow its progress with /user-scenarios/{id}/populate/status.",
                       f"Ingestion multi-sources lancée en arrière-plan pour '{row['name']}' "
                       + ("(DB Cache + PubMed + OpenAlex + Crossref + EuropePMC + "
                          "Semantic Scholar + DOAJ + ClinicalTrials.gov + CORE + OpenAIRE ; "
                          "préprints exclus). "
                          if excludes_preprints(row.get("filters")) else
                          "(DB Cache + PubMed + OpenAlex + Crossref + EuropePMC + Préprints Europe PMC + "
                          "Semantic Scholar + DOAJ + ClinicalTrials.gov + CORE + arXiv + OpenAIRE). ")
                       + "Utilisez /user-scenarios/{id}/populate/status pour suivre la progression."),
    }


@app.get("/user-scenarios/{scenario_id}/sources/failed")
def get_user_scenario_failed_sources(scenario_id: str) -> dict[str, Any]:
    """The sources of the last search that did not answer, and what a retry would do.

    A source that failed (an error, or the time budget cutting it off) is the one thing a
    search cannot be asked to live with: whatever only that database holds is missing from
    the corpus, and nothing in the interface said that re-running was cheap. It is: the
    answers of the sources that DID answer are kept for `SOURCE_CACHE_TTL_S` and replayed
    from the database without a network call (`_load_source_cache`), while a failed source
    is never cached. So a retry queries the failing ones and nothing else.

    `retryable` says whether the cache is still warm, so the screen can say "only these
    will be queried again" rather than promise a short run that would be a whole search."""
    _get_user_scenario_or_404(scenario_id)
    from .pipeline import SOURCE_CACHE_TTL_S, _load_source_cache  # lazy: pipeline is loaded after this module
    from .search import _load_prisma_identification, _source_label, scenario_source_hash
    figures = _load_prisma_identification(scenario_id) or {}
    outcomes = {str(k): str(v) for k, v in (figures.get("source_outcomes") or {}).items()}
    failed = sorted(name for name, outcome in outcomes.items() if outcome in ("error", "cut_by_budget"))
    reasons = {str(k): str(v)[:300] for k, v in (figures.get("source_error_reasons") or {}).items()
               if str(k) in failed}
    row = _get_user_scenario_or_404(scenario_id)
    cached: dict[str, dict] = {}
    _hash = scenario_source_hash(scenario_id, row)
    try:
        cached = _load_source_cache(_hash)
    except Exception as _e:                                  # noqa: BLE001 - an answer, never fatal
        logger.warning(f"failed-sources cache {scenario_id}: {_e}")
    replayed = sorted({_source_label(name) for name in cached})
    job = _user_scenario_populate_jobs.get(scenario_id) or {}
    # Où en est une source coupée. Sans cela, l'écran disait « coupée par le budget » sans
    # dire si relancer servait à quelque chose : la reprise repart maintenant de la
    # position retenue, donc chaque tour avance, et le lecteur peut le voir.
    progress: dict[str, dict] = {}
    try:
        from .pipeline import _load_fetch_cursors
        _by_source = {}
        for fetcher, state in _load_fetch_cursors(scenario_id, _hash).items():
            label = _source_label(fetcher)
            _by_source[label] = {"read_so_far": int(state.get("fetched") or 0),
                                 "rounds": int(state.get("rounds") or 0)}
        totals = {str(k): int(v) for k, v in (figures.get("by_source") or {}).items()
                  if isinstance(v, (int, float)) and not isinstance(v, bool)}
        for label, state in _by_source.items():
            state["reported_by_source"] = totals.get(label)
            progress[label] = state
    except Exception as _e:                                  # noqa: BLE001 - an answer, never fatal
        logger.warning(f"failed-sources progress {scenario_id}: {_e}")
    return {
        "scenario_id": scenario_id,
        "failed": failed,
        "reasons": reasons,
        # What a retry would NOT query again: their answers are in the cache, still fresh.
        "replayed_from_cache": replayed,
        "cache_ttl_hours": round(SOURCE_CACHE_TTL_S / 3600, 1),
        "retryable": bool(failed) and job.get("status") != "running",
        "search_running": job.get("status") == "running",
        # Par source coupée : ce qu'elle a déjà lu, en combien de tours, et ce que la base
        # annonce en tout. Une reprise continue de là, elle ne relit pas.
        "resume": progress,
    }


@app.post("/user-scenarios/{scenario_id}/sources/retry-failed")
def retry_user_scenario_failed_sources(
    scenario_id: str,
    lang: str | None = Query(None),
    auto_pipeline: bool = False,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Query again the sources that failed in the last search, and only those.

    The run is an ordinary search with the source cache ON: every source that answered is
    replayed from the database (no network call, same PRISMA counts), so only the failing
    ones are actually queried. Nothing is removed from the corpus by such a run: a
    federation that does not complete keeps the links the corpus already had
    (`_set_scenario_corpus(keep=...)`), and whatever the retried sources bring is added.

    `auto_pipeline` is false by default: a retry fills the corpus, it does not re-run the
    extraction. 409 when a search is already running, 422 when nothing failed."""
    row = _get_user_scenario_or_404(scenario_id)
    state = get_user_scenario_failed_sources(scenario_id)
    if state["search_running"]:
        raise HTTPException(status_code=409, detail=say("A search is already running for this scenario.",
                                                        "Une recherche est déjà en cours pour ce scénario."))
    if not state["failed"]:
        raise HTTPException(status_code=422,
                            detail=say("No source failed in this scenario's last search.",
                                       "Aucune source en échec dans la dernière recherche de ce scénario."))
    status = _launch_populate_job(scenario_id, row["query"], row.get("filters") or {}, LIVE_MAX_PER_SOURCE,
                                  include_live=True, lang=_norm_lang(lang), force_live=False,
                                  auto_pipeline=auto_pipeline, by=actor_of(request))
    if status == "already_running":
        raise HTTPException(status_code=409, detail=say("A search is already running for this scenario.",
                                                        "Une recherche est déjà en cours pour ce scénario."))
    return {
        "scenario_id": scenario_id,
        "status": "started",
        "retrying": state["failed"],
        "replayed_from_cache": state["replayed_from_cache"],
        "message": say("The failed sources are queried again; the others are replayed "
                       "from the answer cache. Follow /user-scenarios/{id}/populate/status.",
                       "Les sources en échec sont interrogées de nouveau ; les autres sont rejouées "
                       "depuis le cache des réponses. Suivre /user-scenarios/{id}/populate/status."),
    }


@app.post("/user-scenarios/{scenario_id}/sources/{source}/rerun")
def rerun_user_scenario_source(
    scenario_id: str,
    source: str,
    lang: str | None = Query(None),
    resume: bool = True,
    auto_pipeline: bool = False,
    request: Request = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Query ONE database again, and only that one.

    `retry-failed` covers the sources that did not answer; this covers the ones that did.
    A reviewer who sees that Semantic Scholar received eight keywords instead of the
    strategy, or that OpenAlex reported a tenth of what its own site reports, had no way to
    ask for that database alone: the only button was a whole search, thirteen sources and
    three quarters of an hour.

    The mechanism is the source cache itself. A search replays from the database whatever
    answer is still fresh (`_load_source_cache`), so forgetting ONE source's row is exactly
    "query that one again, replay the rest". Nothing leaves the corpus: a federation keeps
    the links the corpus already had, and whatever this source brings is added.

    `resume` keeps the position a cut source stopped at, so a database that was cut by the
    time budget continues instead of rereading from the start; `resume=false` forgets it and
    rereads the source whole. `auto_pipeline` is false by default: this fills the corpus, it
    does not re-extract."""
    from .search import FEDERATION_SOURCES, _source_label
    row = _get_user_scenario_or_404(scenario_id)
    name = _source_label((source or "").strip().lower())
    if name not in FEDERATION_SOURCES:
        raise HTTPException(status_code=404,
                            detail=say(f"Unknown source: {source!r} "
                                       f"(expected: {', '.join(FEDERATION_SOURCES)})",
                                       f"Source inconnue : {source!r} "
                                       f"(attendu : {', '.join(FEDERATION_SOURCES)})"))
    job = _user_scenario_populate_jobs.get(scenario_id) or {}
    if job.get("status") == "running":
        raise HTTPException(status_code=409, detail=say("A search is already running for this scenario.",
                                                        "Une recherche est déjà en cours pour ce scénario."))
    from .pipeline import (_clear_fetch_cursor, _clear_source_cache,  # lazy: a later module
                           _load_source_cache)
    from .search import scenario_source_hash
    fetcher = f"_fetch_{name}"
    _hash = scenario_source_hash(scenario_id, row)
    forgotten = _clear_source_cache(_hash, fetcher)
    if not resume:
        _clear_fetch_cursor(scenario_id, fetcher=fetcher, query_hash=_hash)
    replayed = sorted({_source_label(f) for f in _load_source_cache(_hash)})
    status = _launch_populate_job(scenario_id, row["query"], row.get("filters") or {}, LIVE_MAX_PER_SOURCE,
                                  include_live=True, lang=_norm_lang(lang), force_live=False,
                                  auto_pipeline=auto_pipeline, by=actor_of(request))
    if status == "already_running":
        raise HTTPException(status_code=409, detail=say("A search is already running for this scenario.",
                                                        "Une recherche est déjà en cours pour ce scénario."))
    return {
        "scenario_id": scenario_id,
        "status": "started",
        "source": name,
        # True when that source had a cached answer that this call forgot. False means it
        # had none (it failed, or its answer had already expired), and it is queried anyway.
        "forgot_cached_answer": bool(forgotten),
        "resume": bool(resume),
        "replayed_from_cache": replayed,
        "message": say(f"{name} is queried again; the other sources are replayed from "
                       "the answer cache. Follow /user-scenarios/{id}/populate/status.",
                       f"{name} est interrogée de nouveau ; les autres sources sont rejouées depuis "
                       "le cache des réponses. Suivre /user-scenarios/{id}/populate/status."),
    }


# ── The status of a run the process no longer holds ──────────────────────────────────
# The status routes served the in-memory job, and answered `not_started` without one: after
# a restart, and once `prune_finished_jobs` forgot a finished record, a scenario whose
# pipeline had finished read as never run, and its search as never launched (audit A1-18).
# Every run writes its state to the scenario's row as it goes (`populate_status`,
# `pipeline_status`, `pipeline_step`, the budget and interruption marks), so without a job
# the routes answer from those columns, and say so (`from_database`): the detail of each
# step and each source lived in memory only, and is not invented.

def _stored_run_state(scenario_id: str) -> dict | None:
    """The columns of the scenario's row the two status routes fall back on, or None when
    they cannot be read (the routes then answer `not_started`, as before)."""
    try:
        with engine.connect() as _c:
            row = _c.execute(text(f"""
                SELECT populate_status, pipeline_status, pipeline_step, pipeline_progress,
                       pipeline_started_at, pipeline_done_at, pipeline_lang, article_count,
                       pipeline_budget_paused_at, pipeline_budget_paused_by,
                       {budget_resume_sql()} AS budget_resumes_alone, pipeline_resume,
                       populate_interrupted_at, prisma_identification, filters
                FROM user_scenarios WHERE id = :sid
            """), {"sid": scenario_id, "new_hours": relaunch_new_scenario_hours()}).mappings().first()
    except Exception as _e:                                  # noqa: BLE001 - the route still answers
        logger.warning(f"stored run state {scenario_id}: {_e}")
        return None
    return dict(row) if row else None


def populate_status_from_row(row: dict | None) -> dict[str, Any]:
    """The search's status as the scenario's row tells it, for a search no job in memory
    describes. `not_started` when the row names none. Pure."""
    status = (row or {}).get("populate_status")
    if not status or status == "idle":
        return {"status": "not_started",
                "message": say("No ingestion started. Call POST /user-scenarios/{id}/populate.",
                               "Aucune ingestion lancée. Appelez POST /user-scenarios/{id}/populate.")}
    out: dict[str, Any] = {"status": status, "from_database": True}
    if status in ("done", "unranked"):
        out["phase"] = "done"
        out["corpus_total"] = int(row.get("article_count") or 0)
        out["exclude_preprints"] = excludes_preprints(row.get("filters"))
        figures = row.get("prisma_identification")
        if isinstance(figures, str):
            try:
                figures = json.loads(figures)
            except ValueError:
                figures = None
        if isinstance(figures, dict) and figures:
            out["prisma_identification"] = figures
            if figures.get("search_mode"):
                out["search_mode"] = figures["search_mode"]
    elif status == "error" and row.get("populate_interrupted_at") is not None:
        out.update(interrupted=True, error=interrupted_message(row.get("pipeline_lang")))
    return out


def pipeline_status_from_row(row: dict | None) -> dict[str, Any]:
    """The full pipeline's status as the scenario's row tells it, for a pipeline no job in
    memory describes: `failed` reads `error`, the in-memory word, and a pipeline a restart
    cut and did not relaunch says so; one the daily ceiling or the brake stopped says what
    it waits for, as the card does (`waiting_budget`, `waiting_for`). The steps are empty:
    their detail lived in memory. `not_started` when the row names no pipeline. Pure."""
    status = (row or {}).get("pipeline_status")
    if not status or status == "idle":
        return {"overall_status": "not_started",
                "message": say("No pipeline started. Call POST /user-scenarios/{id}/pipeline.",
                               "Aucun pipeline lancé. Appelez POST /user-scenarios/{id}/pipeline."),
                "steps": {}}
    lang = row.get("pipeline_lang")
    out: dict[str, Any] = {
        "overall_status": "error" if status == "failed" else status,
        "current_step": row.get("pipeline_step"),
        "progress": row.get("pipeline_progress"),
        "lang": lang,
        "pipeline_started_at": _iso_or_none(row.get("pipeline_started_at")),
        "pipeline_done_at": _iso_or_none(row.get("pipeline_done_at")),
        "steps": {},
        "from_database": True,
    }
    if status == "failed" and row.get("pipeline_step") == INTERRUPTED_STEP:
        why = interrupted_message(lang)
        out.update(interrupted=True, error=why, message=why)
    if row.get("pipeline_budget_paused_at") is not None:
        out["waiting_budget"] = "auto" if row.get("budget_resumes_alone") else "manual"
        out["waiting_for"] = row.get("pipeline_budget_paused_by") or "ceiling"
    _wait = _provider_wait_fields(row)
    if _wait["pipeline_waiting_provider"]:
        out["waiting_provider"] = True
        out["resume_from"] = _wait["pipeline_resume_from"]
    return out


@app.get("/user-scenarios/{scenario_id}/populate/status")
def get_user_scenario_populate_status(scenario_id: str) -> dict[str, Any]:
    """Retourne l'état de l'ingéstion multi-sources en cours pour un scénario utilisateur :
    le job en mémoire, et sans lui (un redémarrage, un job fini oublié), ce que la ligne du
    scénario en dit (`populate_status_from_row`)."""
    _get_user_scenario_or_404(scenario_id)
    job = _job_snapshot(_user_scenario_populate_jobs, _populate_jobs_lock, scenario_id)
    if not job:
        return {"scenario_id": scenario_id, **populate_status_from_row(_stored_run_state(scenario_id))}
    return {"scenario_id": scenario_id, **job}


def pipeline_run_sha(scenario_id: str, query: str | None, lang: str | None) -> str:
    """L'empreinte de ce qu'un passage complet du pipeline lit : la question réellement
    notée (`scoring_query_text`), le seuil, la langue de production et la nature du
    scénario. Deux passages de même empreinte, sur un corpus qui n'a pas bougé, écrivent
    la même chose. La nature y est parce qu'elle décide des étapes : une revue saute les
    variables, et passer d'une revue à un modèle puis épingler répondait « à jour » sur un
    passage qui ne les avait jamais générées."""
    import hashlib
    from .relevance import scoring_query_text          # lazy: relevance is loaded after this module
    from .scenario_store import scenario_kind, scenario_threshold_info
    try:
        thr = scenario_threshold_info(scenario_id).get("threshold")
    except Exception:                                        # noqa: BLE001 - l'empreinte reste calculable
        thr = None
    try:
        q = scoring_query_text(scenario_id, query or "")
    except Exception:                                        # noqa: BLE001
        q = query or ""
    try:
        kind = scenario_kind(scenario_id)
    except Exception:                                        # noqa: BLE001
        kind = None
    key = f"{(q or '').strip()}|thr={thr}|lang={_norm_lang(lang) or 'fr'}|kind={kind}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:40]


def _pipeline_is_current(scenario_id: str, query: str | None, lang: str | None) -> bool:
    """Le dernier pipeline FINI a lu la même question, le même seuil, la même langue et la
    même nature, il a produit ses sorties, et le sous-ensemble pertinent n'a pas bougé
    depuis : le relancer réécrirait la même chose (audit A4-22). Faux au moindre doute : une
    base sans les colonnes, un passage jamais fini ou fini sans toutes ses sorties (son
    empreinte n'est alors pas écrite, cf. `pipeline.pipeline_produced_its_outputs`), un
    corpus qui a bougé.

    « Depuis » se lit à `pipeline_done_read_at`, l'heure à laquelle ce passage a commencé à
    LIRE le sous-ensemble pertinent, écrite avec son empreinte, et non à `pipeline_done_at`,
    la fin du passage (la colonne qui dit aussi qu'un scénario n'est plus neuf, cf.
    schema_boot.new_scenario_sql). Un mouvement fait par un autre PENDANT le passage est
    daté de sa propre transaction : commencée avant la fin du passage et validée après, elle
    restait invisible à la fin et datée avant elle, et l'épinglage répondait « à jour » sur
    un brief qui ne l'avait pas lue. Comparé à l'heure de lecture, il la suit et relance.
    Une empreinte sans heure de lecture ne dit pas depuis quand : faux."""
    try:
        from .scenario_store import corpus_moved_at, is_stale
        with engine.connect() as _c:
            row = _c.execute(text(
                "SELECT pipeline_status, pipeline_done_sha, pipeline_done_read_at "
                "FROM user_scenarios WHERE id = :sid"), {"sid": scenario_id}).mappings().first()
            moved = corpus_moved_at(_c, scenario_id)
    except Exception as _e:                                  # noqa: BLE001 - dans le doute, on relance
        logger.warning(f"_pipeline_is_current {scenario_id}: {_e}")
        return False
    if not row or row.get("pipeline_status") != "done" or not row.get("pipeline_done_sha"):
        return False
    if row.get("pipeline_done_read_at") is None:
        return False
    if row["pipeline_done_sha"] != pipeline_run_sha(scenario_id, query, lang):
        return False
    return not is_stale(row["pipeline_done_read_at"], moved)


def _pipeline_awaits_its_extraction(scenario_id: str, query: str | None, lang: str | None) -> bool:
    """Le dernier pipeline a fini ses étapes en laissant son extraction tourner en
    arrière-plan, il a lu la même question, le même seuil, la même langue et la même
    nature, et le sous-ensemble pertinent n'a pas bougé depuis qu'il a commencé à le lire :
    la fin de l'extraction écrira sa date et son empreinte
    (pipeline._close_pipeline_after_extraction).

    Jusque-là, la base ne porte ni l'une ni l'autre (#419 : un passage dont l'extraction
    tourne n'est pas allé au bout), et un épinglage sans changement relançait un pipeline
    complet à côté de l'extraction, des heures durant sur un grand corpus : la recherche
    de nouveau, le PICO et les métadonnées des nouveaux liens, le clustering et les
    générateurs, pour retrouver la même extraction partielle et finir de la même façon
    (audit A4-22). Lu en mémoire : l'entrée n'existe que tant que la fin de l'extraction n'a
    pas tout écrit, et seulement pour le job de ce passage-là. Un redémarrage l'efface :
    l'extraction reprend alors de sa demande, et sa fin écrit la date et l'empreinte du passage,
    gardées dans son relevé (`pipeline_pass.awaits_extraction`,
    pipeline.close_pipelines_after_their_extraction) ; jusque-là, l'épinglage relance. Faux au
    moindre doute."""
    with _pipeline_jobs_lock:
        entry = _pipelines_awaiting_extraction.get(scenario_id)
        job = _user_scenario_pipeline_jobs.get(scenario_id)
    if not entry or job is None or entry.get("job") is not job or job.get("overall_status") != "done":
        return False
    sha, read_from = entry.get("sha"), entry.get("read_from")
    if not sha or read_from is None or sha != pipeline_run_sha(scenario_id, query, lang):
        return False
    try:
        from .scenario_store import corpus_moved_at, is_stale
        with engine.connect() as _c:
            moved = corpus_moved_at(_c, scenario_id)
    except Exception as _e:                                  # noqa: BLE001 - dans le doute, on relance
        logger.warning(f"_pipeline_awaits_its_extraction {scenario_id}: {_e}")
        return False
    return not is_stale(read_from, moved)


def _launch_full_pipeline(scenario_id: str, max_results: int = LIVE_MAX_PER_SOURCE,
                          lang: str | None = None, only_if_changed: bool = False,
                          resume: dict | None = None) -> str:
    """Démarre le pipeline COMPLET d'enrichissement en arrière-plan (un seul à la fois
    par scénario). Renvoie 'started' | 'already_running' | 'no_query' | 'up_to_date'.
    Partagé par l'endpoint POST /pipeline, l'auto-déclenchement à l'ÉPINGLAGE (« scénario
    sauvegardé → tout est calculé côté serveur ») et le bouton « tout recalculer ».
    Robuste : ne lève jamais (usage best-effort depuis les handlers de sauvegarde).

    `lang` : la langue de l'interface qui déclenche le pipeline. TOUT ce que le pipeline
    produit et met en cache - résumés de clusters, brief, variables et spécification du
    modèle, actions recommandées - l'est dans cette langue, pour qu'aucun onglet n'ait
    à générer quoi que ce soit à sa première ouverture. Avant : tout en français, puis
    régénéré ou traduit à l'ouverture sous le toggle anglais.

    `only_if_changed` (l'épinglage) : rien n'est lancé, et 'up_to_date' est rendu, quand le
    dernier pipeline fini a lu la même question, le même seuil, la même langue et la même
    nature, et produit ses sorties, sur un corpus qui n'a pas bougé (audit A4-22), et
    aussi quand ce dernier pipeline a fini ses étapes et que seule son extraction tourne
    encore, sur ce même état (`_pipeline_awaits_its_extraction`). Un POST /pipeline
    explicite relance toujours.

    `resume` (schema_boot.resume_cut_pipelines): the pass resumes the one the provider cut, from
    its first unfinished step (`pipeline._run_user_scenario_full_pipeline`). Every launch clears
    the resume a pass owed (`pipeline_resume`): this pass is the one that goes on."""
    from .pipeline import _run_user_scenario_full_pipeline  # lazy: pipeline is loaded after this module
    import threading
    try:
        row = _get_user_scenario_or_404(scenario_id)
    except Exception:
        return "no_query"
    query = row.get("query")
    if not query:
        return "no_query"
    if only_if_changed and _pipeline_is_current(scenario_id, query, lang):
        logger.info(f"Pipeline {scenario_id}: rien n'a changé depuis le dernier passage fini, pas de relance.")
        return "up_to_date"
    if only_if_changed and _pipeline_awaits_its_extraction(scenario_id, query, lang):
        logger.info(f"Pipeline {scenario_id}: rien n'a changé depuis le dernier passage, dont seule "
                    f"l'extraction tourne encore : sa fin l'écrira, pas de relance.")
        return "up_to_date"
    import time as _t
    with _pipeline_jobs_lock:
        job = _user_scenario_pipeline_jobs.get(scenario_id)
        if _pipeline_job_active(job):
            return "already_running"
        if job and job.get("overall_status") in ("running", "starting"):
            logger.warning(f"Pipeline {scenario_id}: entrée « en cours » sans signe de vie depuis "
                           f"{PIPELINE_STALE_S:.0f} s, remplacée.")
        _now = _t.time()
        _user_scenario_pipeline_jobs[scenario_id] = {
            "overall_status": "starting",
            "current_step": "ingest",
            "started_at": _now, "heartbeat": _now,
            "steps": pending_steps(),
            "lang": _norm_lang(lang) or "fr",
            **({"resumed_from": resume.get("from") or "end", "resume_why": resume.get("why")} if resume else {}),
        }
    # Persister l'état « démarre » et la langue : un redémarrage du serveur relance le
    # pipeline interrompu dans la même langue (schema_boot.startup_event), si le scénario
    # est neuf.
    try:
        with engine.begin() as _c:
            _c.execute(text("UPDATE user_scenarios SET pipeline_status = 'starting', pipeline_lang = :lang, "
                            "updated_at = NOW() WHERE id = :sid"),
                       {"sid": scenario_id, "lang": _norm_lang(lang) or "fr"})
    except Exception as _e:                              # noqa: BLE001 - jamais bloquant
        logger.warning(f"pipeline_status=starting {scenario_id}: {_e}")
    # Ce lancement EST la relance qu'attendait un pipeline arrêté par le plafond quotidien :
    # la marque s'efface, et la fin de ce passage la reposera s'il est refusé de nouveau.
    # À part, pour qu'une base sans la colonne garde au moins l'état ci-dessus.
    try:
        with engine.begin() as _c:
            _c.execute(text("UPDATE user_scenarios SET pipeline_budget_paused_at = NULL, "
                            "pipeline_budget_paused_by = NULL, pipeline_budget_resumes_alone = NULL "
                            "WHERE id = :sid AND pipeline_budget_paused_at IS NOT NULL"), {"sid": scenario_id})
    except Exception as _e:                              # noqa: BLE001 - jamais bloquant
        logger.warning(f"pipeline_budget_paused_at {scenario_id}: {_e}")
    # Ce lancement est aussi la reprise qu'un passage devait (un redémarrage, un refus du
    # fournisseur) : la marque s'efface, et la fin de ce passage posera la sienne s'il le faut.
    # Le relevé du passage d'avant aussi, sauf pour une reprise, qui l'emporte avec elle : un
    # redémarrage avant le premier pas de celui-ci ne reprendrait pas ce passage-là, fini.
    try:
        with engine.begin() as _c:
            _c.execute(text("UPDATE user_scenarios SET pipeline_resume = NULL"
                            + ("" if resume else ", pipeline_pass = NULL") + " WHERE id = :sid"),
                       {"sid": scenario_id})
    except Exception as _e:                              # noqa: BLE001 - jamais bloquant
        logger.warning(f"pipeline_resume {scenario_id}: {_e}")
    # Le pipeline refait la recherche (son étape 1) : une recherche interrompue par un
    # redémarrage l'est par lui.
    _clear_populate_interrupted(scenario_id)
    threading.Thread(
        target=_run_user_scenario_full_pipeline,
        args=(scenario_id, query, row.get("filters") or {}, max_results, _norm_lang(lang) or "fr"),
        kwargs={"resume": resume} if resume else {},
        daemon=True,
    ).start()
    return "started"


@app.post("/user-scenarios/{scenario_id}/pipeline")
def start_user_scenario_pipeline(
    scenario_id: str,
    max_results: int = LIVE_MAX_PER_SOURCE,
    lang: str | None = Query(None),
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """
    Déclenche le pipeline complet d'enrichissement en arrière-plan :
    ingest → fulltext → embed → rerank → PICO → métadonnées → clustering →
    knowledge graph → evidence brief → variables & modèle.
    Appelé dès qu'une recherche est sauvegardée en scénario, et par « tout recalculer ».
    Quand le corpus reste à construire, sa recherche est exhaustive, comme toute recherche.
    """
    row = _get_user_scenario_or_404(scenario_id)
    status = _launch_full_pipeline(scenario_id, max_results, lang)
    if status == "already_running":
        job = _user_scenario_pipeline_jobs.get(scenario_id) or {}
        return {
            "scenario_id": scenario_id,
            "status": "already_running",
            "message": say("A pipeline is already running for this scenario.",
                           "Un pipeline est déjà en cours pour ce scénario."),
            "current_step": job.get("current_step"),
        }

    return {
        "scenario_id": scenario_id,
        "status": "started",
        "query": row["query"],
        "max_results": max_results,
        "message": say(f"Full pipeline started for '{row['name']}' "
                       "(ingest → embeddings → semantic score → cross-encoder → full text → PICO → metadata → "
                       "clustering → knowledge graph → evidence brief → variables & model → "
                       "recommended actions). "
                       "Follow its progress with GET /user-scenarios/{id}/pipeline/status.",
                       f"Pipeline complet lancé pour '{row['name']}' "
                       "(ingest → embeddings → score sémantique → cross-encoder → texte intégral → PICO → métadonnées → "
                       "clustering → knowledge graph → evidence brief → variables & modèle → "
                       "actions recommandées). "
                       "Suivez la progression via GET /user-scenarios/{id}/pipeline/status."),
        # STEP_ORDER, la liste du pipeline : une copie s'arrêtait à « variables » alors
        # que l'étape « actions » tourne, donc la barre de progression annonçait un
        # scénario terminé pendant que les actions recommandées se généraient encore.
        "steps": list(STEP_ORDER),
    }


@app.get("/user-scenarios/{scenario_id}/pipeline/status")
def get_user_scenario_pipeline_status(scenario_id: str) -> dict[str, Any]:
    """Retourne l'état détaillé du pipeline d'enrichissement pour un scénario utilisateur :
    le job en mémoire, et sans lui (un redémarrage, un job fini oublié), ce que la ligne du
    scénario en dit (`pipeline_status_from_row`)."""
    _get_user_scenario_or_404(scenario_id)
    job = _job_snapshot(_user_scenario_pipeline_jobs, _pipeline_jobs_lock, scenario_id)
    if not job:
        return {"scenario_id": scenario_id, **pipeline_status_from_row(_stored_run_state(scenario_id))}
    return {"scenario_id": scenario_id, **job}


def _counts_consistency(counts: dict) -> tuple[bool, list[dict]]:
    """Compare entre eux les nombres d'articles que l'interface affiche pour UN scénario.

    Référence = `corpus_links`, les liens en base hors doublons (ce que l'onglet Corpus
    liste). `article_count` est une COPIE stockée, mise à jour par étapes pendant une
    recherche (d'abord les correspondances locales, puis le corpus nettoyé) et réparée
    par `_heal_stored_article_count` une fois la recherche finie ; le PRISMA affiche
    `records_screened`, figé à la fin de la dernière
    recherche ; l'étape 2 compte au-dessus/en dessous du seuil en direct. Le temps d'un
    pipeline, ces trois lectures divergent légitimement ; à la fin, elles doivent
    coïncider - et c'est ce que vérifie cette fonction (pure, testée hors base)."""
    ref = int(counts.get("corpus_links") or 0)
    mismatches: list[dict] = []
    ac = counts.get("article_count")
    if ac is not None and int(ac) != ref:
        mismatches.append({"field": "article_count", "value": int(ac), "expected": ref})
    ps = counts.get("prisma_screened")
    if ps is not None and int(ps) != ref:
        mismatches.append({"field": "prisma_screened", "value": int(ps), "expected": ref})
    ab, be = counts.get("above_threshold"), counts.get("below_threshold")
    if ab is not None and be is not None and int(ab) + int(be) != ref:
        mismatches.append({"field": "above_plus_below", "value": int(ab) + int(be), "expected": ref})
    return (not mismatches), mismatches


def _heal_stored_article_count(scenario_id: str, ref: int) -> bool:
    """Remet la copie stockée du nombre d'articles au compte réel du corpus.

    `user_scenarios.article_count` est un cache écrit par la recherche, et c'est lui que
    les cartes AFFICHENT : la liste des scénarios (`GET /user-scenarios`) et la carte
    qu'une création ou une modification renvoie le lisent tel quel au lieu de compter les
    liens (WP-14, audit A4-18). Rien d'autre ne l'écrit : ni les ajouts à la main
    (api/additions.py), ni l'ingestion en direct (`ingest_live_records`, api/sources.py),
    ni la purge des doublons (api/corpus.py). Cette réparation, que fait `/counts` (la
    page du scénario l'appelle à l'ouverture, puis après un changement du corpus fait
    depuis la page), est donc ce qui remet les cartes d'aplomb après eux : la retirer
    laisserait chaque carte sur un compte périmé. L'écart s'affichait aussi en rouge sur
    la page du scénario : six articles importés à la main donnaient « 52 759, attendu
    52 765 », à charge pour le relecteur de deviner lequel des deux nombres croire. Hors
    recherche en cours, la copie est donc remise au compte réel, sans bannière.

    `updated_at` n'est PAS touché : ouvrir la page d'un scénario ne doit pas le faire
    remonter en tête de la liste, qui est triée par cette colonne.
    """
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE user_scenarios SET article_count = :n
                WHERE id = :sid AND COALESCE(article_count, -1) <> :n
            """), {"sid": scenario_id, "n": int(ref)})
        return True
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"article_count heal {scenario_id}: {_e}")
        return False


def _scenario_counts(scenario_id: str, row: dict | None = None) -> dict[str, Any]:
    """Tous les compteurs d'un scénario utilisateur en une lecture, avec le verdict de
    _counts_consistency et l'état d'avancement (pipeline ou populate en cours)."""
    from datetime import datetime as _dt, timezone as _tz
    row = row or _get_user_scenario_or_404(scenario_id)
    # Le comptage COMMUN (scenario_counts) : une instruction, un instantané, le même
    # jeu de nombres que /detail, /corpus et /embedding-status. Cette fonction comptait
    # auparavant pour son compte, ce qui faisait de la route chargée de RÉCONCILIER les
    # compteurs une source d'écart de plus. Le seuil est lu dans la même instruction.
    with engine.connect() as conn:
        c = scenario_counts(scenario_id, conn=conn)
        embedded = int(conn.execute(text("""
            SELECT COUNT(DISTINCT ars.document_id)
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
              AND EXISTS (SELECT 1 FROM document_chunk ch
                           WHERE ch.document_id = ars.document_id AND ch.embedding IS NOT NULL)
        """), {"sid": scenario_id}).scalar() or 0)
    thr = c["threshold"]
    figures = _load_prisma_identification(scenario_id)
    job = _user_scenario_pipeline_jobs.get(scenario_id) or {}
    pjob = _user_scenario_populate_jobs.get(scenario_id) or {}
    in_progress = (
        row.get("pipeline_status") in ("running", "starting")
        or row.get("populate_status") == "running"
        or job.get("overall_status") in ("running", "starting")
        or pjob.get("status") in ("running", "starting")
    )
    _corpus_links = c["total"]
    _screened_at_search = (int(figures.get("records_screened") or 0) if figures else None)
    counts = {
        "article_count": int(row.get("article_count") or 0),
        "corpus_links": _corpus_links,
        # Le PRISMA réconcilie les chiffres de la recherche avec le corpus tel qu'il est
        # (ajouts/retraits depuis la recherche sur leurs propres lignes) : son « passés au
        # screening » EST le corpus. Le chiffre brut de la recherche et l'écart restent
        # exposés pour l'audit et les journaux.
        "prisma_screened": (_corpus_links if figures else None),
        "prisma_screened_at_search": _screened_at_search,
        "prisma_drift": ((_corpus_links - _screened_at_search) if figures else None),
        "above_threshold": c["above_threshold"],
        # « En dessous » comprend les articles PAS ENCORE scorés, et les notices sans
        # résumé (jamais au-dessus du seuil par leur score) : la somme des deux est le
        # corpus, et c'est cette somme que _counts_consistency vérifie.
        "below_threshold": c["below_threshold"] + c["unscored"] + c["no_abstract"],
        "no_abstract": c["no_abstract"],
        "embedded": embedded,
    }
    ok, mismatches = _counts_consistency(counts)
    # Un cache en retard se répare, il ne s'affiche pas : hors recherche en cours, la
    # copie stockée du compte est remise au compte réel, et la bannière rouge est gardée
    # pour ce qui reste vraiment à expliquer (la somme au-dessus/en dessous du seuil).
    healed = False
    if not in_progress and any(m["field"] == "article_count" for m in mismatches):
        if _heal_stored_article_count(scenario_id, _corpus_links):
            counts["article_count"] = _corpus_links
            healed = True
            ok, mismatches = _counts_consistency(counts)
    return {
        "scenario_id": scenario_id,
        "in_progress": bool(in_progress),
        # Ce que cette lecture a réparé elle-même, pour les journaux et l'audit.
        "stored_count_healed": healed,
        "pipeline_status": row.get("pipeline_status"),
        "populate_status": row.get("populate_status"),
        "current_step": job.get("current_step") or row.get("pipeline_step"),
        "threshold": thr,
        **counts,
        # Le jeu COMPLET, tel que le renvoient aussi /detail, /corpus et
        # /embedding-status : un panneau qui affiche un nombre d'articles lit cet
        # objet plutôt que de compter lui-même.
        "counts": c,
        # What is left to read in full once the titles and abstracts are screened, for the
        # review's next action (api/fulltext_stage.py).
        "fulltext_stage": _fulltext_progress(scenario_id),
        "consistent": ok,
        "mismatches": mismatches,
        "checked_at": _dt.now(_tz.utc).isoformat(),
    }


@app.get("/user-scenarios/{scenario_id}/counts")
def get_user_scenario_counts(scenario_id: str) -> dict[str, Any]:
    """Les nombres d'articles que l'interface affiche pour ce scénario (liste, en-tête,
    PRISMA, étape sémantique), comparés entre eux, et si un pipeline tourne encore.
    Sert la bannière de la page scénario : « pipeline en cours, compteurs provisoires »
    puis « terminé, N articles partout » - ou la liste des écarts."""
    return _scenario_counts(scenario_id)


@app.get("/activity")
def get_activity(request: Request = None) -> dict[str, Any]:
    """Recherches et pipelines EN COURS, tous scénarios utilisateur confondus - pour
    l'indicateur global de l'interface, visible sur toutes les pages.

    Une recherche continue côté serveur quand on change de page ; sans indicateur elle
    « disparaissait » et, non épinglée, on ne savait plus où la retrouver. Source de
    vérité : les statuts persistés (populate_status 'running' posé au lancement,
    pipeline_status 'running'/'starting'), qui survivent au rechargement de la page ;
    l'état en mémoire des jobs n'apporte que l'étape courante. Les statuts orphelins
    d'un redémarrage de l'API sont relancés au démarrage pour un scénario neuf, et passés à
    failed / error, marqués interrompus, pour un scénario existant, qui sort donc d'ici
    (cf. schema_boot._relaunch_orphans)."""
    from datetime import datetime as _dt, timezone as _tz
    # Une clé d'utilisateur : ses scénarios et ceux où elle est invitée (api/core.py,
    # `visible_scenarios_sql`).
    visible, vparams = visible_scenarios_sql(request, owner="owner_user_id", id_column="id")
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT id, name, query, pinned, populate_status, pipeline_status, pipeline_step,
                   COALESCE(article_count, 0) AS article_count, sub_queries, combinator
            FROM user_scenarios
            WHERE (pipeline_status IN ('running', 'starting') OR populate_status = 'running')
              AND {visible}
            ORDER BY updated_at DESC
            LIMIT 30
        """), vparams).mappings().all()
    items: list[dict[str, Any]] = []
    for r in rows:
        pipeline_running = r["pipeline_status"] in ("running", "starting")
        job = (_user_scenario_pipeline_jobs.get(r["id"]) if pipeline_running
               else _user_scenario_populate_jobs.get(r["id"])) or {}
        items.append({
            "scenario_id": r["id"],
            "name": r["name"],
            # Affichage : l'expression complète « (A) AND (B) » d'une recherche multi-facettes.
            "query": _combined_query_text(r["query"], r["sub_queries"], r["combinator"]),
            "pinned": bool(r["pinned"]),
            "kind": "pipeline" if pipeline_running else "search",
            "step": (job.get("current_step") or r["pipeline_step"]) if pipeline_running else job.get("phase"),
            "article_count": int(r["article_count"] or 0),
        })
    return {"running": items, "count": len(items), "checked_at": _dt.now(_tz.utc).isoformat()}


def _fulltext_progress(scenario_id: str) -> dict[str, Any] | None:
    from .fulltext_stage import fulltext_progress  # lazy: fulltext_stage may load after this module
    return fulltext_progress(scenario_id)


def _score_failures_for(scenario_id: str) -> dict[str, Any]:
    """Ce qu'un passage de scoring ne parvient plus à scorer, pour la carte des scores.
    Import tardif : api.relevance est chargé après ce module. Jamais d'erreur."""
    try:
        from .relevance import scenario_score_failures
        got = scenario_score_failures(scenario_id)
        return {"failed": int(got.get("n") or 0), "failed_reason": got.get("reason")}
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"score failures {scenario_id}: {_e}")
        return {"failed": 0, "failed_reason": None}


def embedding_status_sql() -> str:
    """The RAG indexing of ONE scenario's corpus, in one statement (`:sid`).

    - Only the scenario's chunks are read, and once: its non-duplicate documents joined
      to their summary and full-text chunks (`ix_doc_chunk_doc_type (document_id,
      chunk_type)`). The full-text aggregate ran over every full-text chunk of the
      library, then kept the scenario's.
    - `chunk` reduces each chunk to four narrow values (its document, summary or not,
      embedded or not, pending or not) BEFORE anything is grouped: `OFFSET 0` keeps the
      planner from folding it into the aggregate, so the content (about 1.3 KB a chunk)
      never reaches a sort or a hash. `per_doc` then makes ONE row per document over both
      chunk types, and every figure is a count over those rows. The first version
      grouped the two types apart and joined the two aggregates by a FULL JOIN, which the
      planner could not estimate (10 to 13 million rows for 8k to 41k documents): a cost
      of 0.7 to 1.4 million, so full JIT compilation on every call, sorts on disk with the
      content inside, and the whole chunk table read twice on a large scenario. Measured
      on a seeded copy (300k documents, 600k chunks of production width): 0.6 to 0.8 s
      and 2.3 to 3.1 s for the 8k and the 41k scenarios, 0.12 s and 0.36 to 0.45 s in
      this form, which reads document_chunk by index only. Its estimate (39k and 125k
      there) can still cross `jit_above_cost` on a large scenario, so the route runs it
      with JIT off.
    - Abstract-only means a summary and no full-text section: a flag of the document's
      row, where a correlated NOT EXISTS was evaluated for every summary chunk.
    - "Pending" is the worker's rule (`scenario_store.pending_embedding_sql`, the background
      worker and `/admin/embed-pending`): no vector yet, content long enough to carry one, fewer
      than three refusals. The summary chunk of a full-text document is pending like any
      other, since the worker embeds it (it is the document's constant vector for the
      clustering); it was left out here, and a chunk refused three times was kept in, so
      the counter disagreed with the worker both ways. What the worker gives up on is
      counted apart: `given_up_chunks`, and `given_up_docs`, the documents left with no
      vector at all and nothing pending, which are neither indexed nor in progress.
    - A document is complete in full text (`ft_docs_complete`, served as
      `docs_fully_embedded`) when nothing of its full text is pending AND at least one of
      its sections carries a vector. "Nothing pending" alone counted a document whose
      sections were all given up, none searchable, as complete in full text. A section
      given up beside embedded ones does not hold the document back: too short to carry
      a vector (20 characters or fewer), it never will, and the full text is searchable
      through the others.
      Pure."""
    return f"""
        WITH chunk AS (
            SELECT c.document_id,
                   c.chunk_type = 'title_abstract' AS ta,
                   c.embedding IS NOT NULL AS embedded,
                   ({pending_embedding_sql('c')}) IS TRUE AS todo
            FROM article_scenarios ars
            JOIN literature_document ld ON ld.id = ars.document_id
            JOIN document_chunk c ON c.document_id = ars.document_id
                                 AND c.chunk_type IN ('title_abstract', 'fulltext_section')
            WHERE ars.scenario_id = :sid AND ld.is_duplicate IS NOT TRUE
            OFFSET 0
        ),
        per_doc AS (
            SELECT document_id,
                   bool_or(ta) AS has_ta,
                   bool_or(NOT ta) AS has_ft,
                   bool_or(ta AND embedded) AS ta_embedded,
                   bool_or(ta AND todo) AS ta_pending,
                   COUNT(*) FILTER (WHERE ta AND todo) AS ta_pending_chunks,
                   COUNT(*) FILTER (WHERE NOT ta) AS ft_chunks,
                   COUNT(*) FILTER (WHERE NOT ta AND todo) AS ft_pending_chunks,
                   COUNT(*) FILTER (WHERE NOT ta AND embedded) AS ft_embedded_chunks,
                   COUNT(*) FILTER (WHERE embedded) AS embedded_chunks,
                   COUNT(*) FILTER (WHERE todo) AS pending_chunks,
                   COUNT(*) FILTER (WHERE NOT embedded AND NOT todo) AS given_up_chunks
            FROM chunk
            GROUP BY document_id
        )
        SELECT
            COUNT(*) FILTER (WHERE has_ta) AS ta_total_docs,
            COUNT(*) FILTER (WHERE ta_embedded) AS ta_embedded_docs,
            COUNT(*) FILTER (WHERE ta_pending) AS ta_pending_docs,
            COALESCE(SUM(ta_pending_chunks), 0) AS ta_pending_chunks,
            COUNT(*) FILTER (WHERE has_ta AND NOT has_ft) AS abstract_only_docs,
            COUNT(*) FILTER (WHERE has_ta AND NOT has_ft AND ta_pending) AS abstract_only_pending,
            COUNT(*) FILTER (WHERE has_ta AND NOT has_ft AND ta_embedded) AS abstract_only_embedded,
            COUNT(*) FILTER (WHERE has_ft) AS ft_total_docs,
            COUNT(*) FILTER (WHERE has_ft AND ft_pending_chunks = 0
                               AND ft_embedded_chunks > 0) AS ft_docs_complete,
            COUNT(*) FILTER (WHERE ft_pending_chunks > 0) AS ft_docs_pending,
            COALESCE(SUM(ft_chunks), 0) AS ft_total_chunks,
            COALESCE(SUM(ft_pending_chunks), 0) AS ft_pending_chunks,
            COALESCE(SUM(ft_embedded_chunks), 0) AS ft_embedded_chunks,
            COUNT(*) FILTER (WHERE pending_chunks > 0) AS docs_pending,
            COALESCE(SUM(given_up_chunks), 0) AS given_up_chunks,
            COUNT(*) FILTER (WHERE given_up_chunks > 0 AND embedded_chunks = 0
                               AND pending_chunks = 0) AS given_up_docs
        FROM per_doc
    """


@app.get("/user-scenarios/{scenario_id}/embedding-status")
def get_user_scenario_embedding_status(scenario_id: str) -> dict[str, Any]:
    """
    Embedding status for a user scenario.
    Reports separately:
    - title+abstract docs pending (1 chunk each)
    - fulltext papers pending (N chunks each)

    The chunk figures come from one statement over the scenario's own chunks
    (`embedding_status_sql`), and "pending" is the worker's rule. It took 5 to 10 s on
    every scenario page (audit A0-05, A4-23): a correlated NOT EXISTS per summary chunk,
    an aggregate over every full-text chunk of the library, and a pending rule of its
    own, which left the panel "in progress" over chunks the worker would never take.
    The page reads it only when its panel is on screen, every 15 s while work is pending.
    """
    _get_user_scenario_or_404(scenario_id)
    with engine.connect() as conn:
        # Corpus, scorés et rerankés : le comptage COMMUN, donc un seul instantané.
        # Comptés séparément, « scorés » pouvait dépasser « total » (441 sur 433) :
        # en READ COMMITTED, deux instructions d'une même connexion voient deux états
        # de la base, et le pipeline écrivait entre les deux. The documents the chunker
        # will never cut are counted in that same statement, and only here: the other
        # routes of a page open do not read them.
        counts = scenario_counts(scenario_id, conn=conn, with_uncuttable=True)
        # Ce que le rerank PEUT couvrir : les articles qui ont un résumé exploitable.
        from .relevance import _rerank_coverage  # lazy: relevance is loaded after this module
        rerank_cov = _rerank_coverage(scenario_id, conn=conn)

        # L'indexation RAG du corpus, en UNE instruction (`embedding_status_sql`), sans JIT :
        # un comptage court ne rembourse jamais la compilation (0,45 à 1,3 s mesurées sur
        # la forme précédente, encore 57 ms sur celle-ci pour un scénario de 41k, dont
        # l'estimation dépasse jit_above_cost). SET LOCAL ne vaut que pour la transaction
        # de cette connexion, annulée quand elle retourne au pool.
        conn.execute(text("SET LOCAL jit = off"))
        ch = conn.execute(text(embedding_status_sql()), {"sid": scenario_id}).mappings().first()

    # Scores de pertinence (RANKING) - INDÉPENDANT de l'indexation RAG ci-dessus.
    # Le similarity_score affiché est calculé EN LIGNE pendant la phase "scoring"
    # (_run_semantic_rerank_inline : réutilise les embeddings stockés, ré-embedde
    # le reste à la volée), et le rerank Cohere écrit rerank_score sur le
    # sous-ensemble pertinent. Ce sont CES compteurs qui pilotent les voyants
    # "Sémantique" / "Cohere" - PAS le worker d'indexation RAG (chunks).
    # Le classement porte sur les notices qui ONT un résumé : une notice sans résumé ne
    # s'ordonne pas sur son seul titre, elle se juge à la main. La compter dans le total
    # laissait le voyant sémantique « en cours » pour toujours.
    ranking = {"total": counts["total"] - counts["no_abstract"], "scored": counts["scored"],
               "reranked": counts["reranked"], "no_abstract": counts["no_abstract"]}

    ta_total = int(ch["ta_total_docs"] or 0)
    ta_embedded = int(ch["ta_embedded_docs"] or 0)
    ta_pending = int(ch["ta_pending_docs"] or 0)

    corpus_total = counts["total"]
    chunkless = counts["chunkless"]
    # A document without a chunk waits only if the chunker can still cut it
    # (`title_abstract_cuttable_sql`): 'Erratum.' with no abstract never gets a chunk, and
    # counted as pending it kept the indexing card in progress, read every 15 s, for good.
    chunkless_uncuttable = min(chunkless, counts.get("chunkless_uncuttable", 0))
    chunkless_pending = chunkless - chunkless_uncuttable
    ft_total = int(ch["ft_total_docs"] or 0)
    ft_pending_docs = int(ch["ft_docs_pending"] or 0)
    ft_total_chunks = int(ch["ft_total_chunks"] or 0)
    ft_pending_chunks = int(ch["ft_pending_chunks"] or 0)
    ft_embedded_chunks = int(ch["ft_embedded_chunks"] or 0)

    # Les documents sans texte intégral, comptés par la jointure sur les documents à
    # texte intégral (et non plus par une soustraction, qui pouvait devenir négative).
    abstract_only_total = int(ch["abstract_only_docs"] or 0)
    abstract_only_pending = int(ch["abstract_only_pending"] or 0)
    # Counted, not subtracted: a summary the worker gave up on is neither pending nor
    # embedded, and the subtraction counted it as indexed.
    abstract_only_embedded = int(ch["abstract_only_embedded"] or 0)
    # Total pending embedding work: the chunks the worker WILL embed.
    total_pending_chunks = int(ch["ta_pending_chunks"] or 0) + ft_pending_chunks

    # ── Pertinence (ranking) : honnête, découplé de l'indexation RAG ────────────
    rank_total = int(ranking["total"] or 0)
    rank_scored = int(ranking["scored"] or 0)
    rank_reranked = int(ranking["reranked"] or 0)
    cohere_configured = bool(os.getenv("COHERE_API_KEY"))
    # Sémantique : prêt SEULEMENT quand TOUT le corpus est scoré (et non "au moins
    # un chunk vectorisé"). Tant que des articles restent non scorés, le classement
    # sémantique est incomplet → voyant non vert.
    semantic_ready = rank_total > 0 and rank_scored >= rank_total
    # Cohere : prêt quand TOUT ce qui peut être reranké l'est, comme la sémantique.
    # Le voyant passait au vert dès UN score : sur HPAI_last, « 15660 / 15660 scorés » et
    # « Cohere » en vert, pour 100 articles rerankés sur 15 660, pendant que le panneau du
    # seuil disait l'inverse. Partiel, il est ambre et dit combien.
    rerank_scorable = int(rerank_cov.get("scorable") or 0)
    # ÉTEINT : le compte des manquants vaut zéro parce qu'aucun passage ne viendra, et un
    # zéro de cette sorte ne veut PAS dire « tout est scoré ». Sans cette distinction le
    # voyant passait au vert sur un scénario où un article sur six portait un score :
    # exactement le défaut que ce voyant a été écrit pour empêcher, dans l'autre sens.
    # C'est le compte RÉEL qui décide ici (`missing_if_enabled`), et l'extinction se dit
    # sur sa propre clé.
    rerank_off = bool(rerank_cov.get("disabled"))
    rerank_missing = int((rerank_cov.get("missing_if_enabled")
                          if rerank_off else rerank_cov.get("missing")) or 0)
    # Les voyants décrivent LES DONNÉES, et `cohere_disabled` décrit la fonction : un
    # corpus dont tout ce qui peut porter un score en porte un est complet, que le
    # cross-encoder tourne encore ou non. Ce qui ne doit jamais arriver, c'est le vert
    # obtenu par un zéro qui veut dire « éteint » : d'où le compte réel ci-dessus.
    cohere_ready = cohere_configured and rerank_scorable > 0 and rerank_missing == 0
    # PARTIEL reste partiel quand c'est éteint : les scores stockés ne couvrent qu'une
    # partie du corpus, et les files qui s'en servent pour ordonner méritent de le savoir.
    # Ce qui change, c'est qu'aucun bouton ne suit : `cohere_disabled` dit pourquoi.
    cohere_partial = cohere_configured and rank_reranked > 0 and not cohere_ready

    if chunkless_pending > 0:
        status = "partial"
        status_label = f"{chunkless_pending} document(s) pas encore découpé(s) (sans chunk) - invisibles à la recherche"
    elif total_pending_chunks == 0 and ta_total > 0:
        status = "complete"
        status_label = "All embeddings complete"
    elif ta_embedded == 0 and ft_embedded_chunks == 0:
        status = "none"
        status_label = "No embeddings yet - only lexical search available"
    else:
        status = "partial"
        status_label = f"{ta_pending} title+abstract chunks + {ft_pending_chunks} fulltext chunks still to embed"

    return {
        "scenario_id": scenario_id,
        "status": status,
        "status_label": status_label,
        "corpus_total": corpus_total,
        # Every document without a chunk, then split: those the chunker will still cut
        # (pending, the card waits for them) and those it never will (too little text,
        # or outside the literev context), counted apart like `given_up_docs`.
        "chunkless": chunkless,
        "chunkless_pending": chunkless_pending,
        "chunkless_uncuttable": chunkless_uncuttable,
        "counts": counts,
        "abstract_only": {
            "total_docs": abstract_only_total,
            "embedded_docs": abstract_only_embedded,
            "pending_docs": abstract_only_pending,
        },
        "title_abstract_chunks": {
            "total_docs": ta_total,
            "embedded_docs": ta_embedded,
            "pending_docs": ta_pending,
        },
        "fulltext": {
            "total_docs": ft_total,
            "docs_fully_embedded": int(ch["ft_docs_complete"] or 0),
            "docs_pending": ft_pending_docs,
            "total_chunks": ft_total_chunks,
            "embedded_chunks": ft_embedded_chunks,
            "pending_chunks": ft_pending_chunks,
        },
        "total_pending_chunks": total_pending_chunks,
        # The documents with at least one chunk still to embed, each counted once: a
        # full-text document whose summary and sections both wait is one document.
        "docs_pending": int(ch["docs_pending"] or 0),
        # The chunks the worker will NOT embed (refused three times, or too short to
        # carry a vector): neither pending nor indexed, and never waited for.
        "given_up_chunks": int(ch["given_up_chunks"] or 0),
        # The documents those leave with no vector at all and nothing pending: the
        # Assistant's search cannot reach them, so the indexing card counts them apart,
        # neither indexed nor in progress (corpus_total = indexed + docs_pending +
        # chunkless_pending + given_up_docs + chunkless_uncuttable).
        "given_up_docs": int(ch["given_up_docs"] or 0),
        # ── Pertinence (ranking) : compteurs réels du classement affiché ─────────
        # Découplé de l'indexation RAG : `scored`/`reranked` portent sur les scores
        # effectivement présents sur article_scenarios (ce que l'utilisateur voit).
        "ranking": {
            "total": rank_total,
            "scored": rank_scored,
            "reranked": rank_reranked,
            "no_abstract": int(ranking["no_abstract"] or 0),
            "complete": semantic_ready,
            # Les articles qu'un passage de plus ne sauvera pas : l'API d'embedding les
            # refuse ou les omet depuis plusieurs essais. Sans ce compte, l'écran les
            # rangeait dans « en cours… », et cinq articles perdus faisaient croire à un
            # scoring sans fin, des jours après la recherche.
            **_score_failures_for(scenario_id),
            # Le dénominateur du rerank : les articles qui ont un résumé exploitable.
            "rerank_scorable": rerank_scorable,
            "rerank_missing": rerank_missing,
            "rerank_complete": cohere_ready,
            # Le cross-encoder ne tourne plus : un écran qui lit « 0 manquant » doit
            # pouvoir dire pourquoi, au lieu de l'afficher comme un travail terminé.
            "rerank_disabled": rerank_off,
        },
        # Disponibilité RÉELLE de chaque mode de pertinence (plus de voyant "lexical"
        # toujours vert, qui n'apportait aucune information) :
        # - sémantique : vert seulement quand TOUT le corpus est scoré.
        # - cohere     : vert seulement quand tout ce qui peut être reranké l'est.
        # - cohere_partial : une partie seulement (ambre, avec le compte).
        # - cohere_configured : distingue "pas de clé" de "clé OK, rerank pas encore".
        "score_availability": {
            "semantic": semantic_ready,
            "cohere": cohere_ready,
            "cohere_partial": cohere_partial,
            "cohere_configured": cohere_configured,
            "cohere_disabled": rerank_off,
        }
    }


# ─── Endpoint model-status pour user_scenarios ───────────────────────────────
@app.get("/user-scenarios/{scenario_id}/model-status")
def get_user_scenario_model_status(scenario_id: str, lang: str | None = Query(None)) -> dict[str, Any]:
    """
    Statut du modèle pour un scénario utilisateur.
    Retourne un statut neutre (pas de modèle prédictif pour les scénarios utilisateurs).
    """
    _get_user_scenario_or_404(scenario_id)
    from datetime import datetime, timezone
    # Compter les articles récents (30 derniers jours)
    with engine.connect() as conn:
        recent_count = conn.execute(text("""
            SELECT COUNT(*) AS cnt
            FROM literature_document d
            JOIN article_scenarios asn ON asn.document_id = d.id AND asn.scenario_id = :sid
            WHERE d.project_context = 'literev'
              AND d.created_at >= NOW() - INTERVAL '30 days'
        """), {"sid": scenario_id}).scalar()
    return {
        "scenario_id": scenario_id,
        "status_color": "blue",
        "status_label": _msg(lang, "Scénario personnalisé", "Custom scenario"),
        "model_info": {
            "name": "N/A",
            "description": "Les scénarios personnalisés ne disposent pas d'un modèle prédictif intégré. Utilisez l'onglet Variables & Données pour configurer votre propre modèle.",
            "type": "user_defined",
        },
        "alert_thresholds": {},
        "model_result": None,
        "model_error": None,
        "recent_articles_30d": int(recent_count or 0),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


# ─── Les doublons d'une même réponse : 307 vers la route qui reste ───────────
# `/pico` servait `/pico-bulk` à l'octet près, `/screening` `/screening-progress`, et
# `/clustering/status` le résultat de `/clustering` une fois le calcul fini (audit A0-13).
# Aucun écran ni script du dépôt ne les appelle plus. Pendant UNE version, chacune répond
# 307 vers la route qui reste, avec la même requête, le temps qu'un onglet ouvert sur
# l'ancienne interface se recharge ; la version suivante les supprime. (Elles vivaient dans
# api/gesica_routes.py, retiré avec les scénarios intégrés le 7 novembre 2026.)
#: Each path that answers 307: the reference it sends the client to, and the parameters it
#: adds. RELATIVE to the request's own path, never absolute: nginx serves the API under
#: `/api/`, which uvicorn never sees, so `Location: /user-scenarios/...` would land on the
#: single-page app instead of the API.
REDIRECTED_ALIASES: dict[str, tuple[str, dict[str, str]]] = {
    "/user-scenarios/{scenario_id}/pico": ("pico-bulk", {}),
    "/user-scenarios/{scenario_id}/screening": ("screening-progress", {}),
    "/user-scenarios/{scenario_id}/clustering/status": ("../clustering", {"poll": "true"}),
}


def _redirect_307(request: Request, target: str, extra: dict[str, str]) -> RedirectResponse:
    """307 to `target`, relative to the request's own path, with the request's query
    string (and `extra`, which replaces a parameter of the same name)."""
    params = [(k, v) for k, v in parse_qsl(request.url.query, keep_blank_values=True) if k not in extra]
    params += list(extra.items())
    return RedirectResponse(f"{target}?{urlencode(params)}" if params else target, status_code=307)


def _alias_redirect(target: str, extra: dict[str, str]):
    def redirect_alias(scenario_id: str, request: Request) -> RedirectResponse:
        """307 vers la route qui reste (une version, puis supprimée)."""
        return _redirect_307(request, target, extra)
    return redirect_alias


for _alias_path, (_alias_target, _alias_extra) in REDIRECTED_ALIASES.items():
    app.add_api_route(_alias_path, _alias_redirect(_alias_target, _alias_extra), methods=["GET"],
                      response_class=RedirectResponse, include_in_schema=False)
del _alias_path, _alias_target, _alias_extra
