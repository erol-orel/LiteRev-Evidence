"""Semantic scoring, cross-encoder rerank, threshold settings, relevant articles.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import math
import os
import threading
from typing import Any, Callable

from fastapi import Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import text

from .core import (
    _OPENAI_QUOTA_COOLDOWN_UNTIL,
    _OPENAI_ROLE_PAUSE,
    _env_int,
    _job_is_active,
    _msg,
    _openai_pause_reason,
    may_spend,
    _pause_after_llm_error,
    actor_of,
    app,
    engine,
    logger,
    redact_keys,
    register_job_registry,
    require_api_key, say)
from .documents import _truncate_to_tokens
from .scenario_store import (
    _get_scenario_rerank_threshold,
    _get_scenario_threshold,
    _get_user_scenario_or_404,
    above_threshold_sql,
    corpus_change,
    date_left_undated,
    has_abstract,
    has_abstract_sql,
    in_gate_sql,
    relevance_order_sql,
    relevant_gate_sql,
    relevant_ids_among,
    mark_corpus_change,
    mark_corpus_moved,
    not_duplicate_sql,
    rerank_threshold_view,
    scenario_rerank_threshold_sql,
    scenario_threshold_info,
    scenario_threshold_sql,
    scenario_unscored_count,
    scorable_text_sql,
    screening_status_sql,
    title_abstract_cuttable_sql,
    to_screen_sql,
    undecided_sql,
    unscored_sql,
)
from .search import (
    _boolean_corpus_ids,
    _dedup_scenario_links,
    _generate_search_strategy,
    _kept_link_counts,
    _load_prisma_identification,
    _prisma_identification_figures,
    _set_scenario_corpus,
    _store_prisma_identification,
)
from .study_design import raw_design_sql as _raw_design
from llm_usage import is_transient_llm_error
from llm_usage import model_for as _model

#: Borne de sécurité sous les 8 191 jetons de text-embedding-3-small : 20 000 caractères
#: d'une requête booléenne anglaise font environ 5 000 jetons. L'ancienne borne, 2 000
#: caractères, coupait la requête du scénario HPAI (3 075 caractères) à 239 caractères
#: AVANT son bloc « ET (virus aviaires) » : les 201 articles « pertinents » de ce scénario
#: ont été classés par similarité avec un plongement qui ne contenait ni « influenza » ni
#: « H5N1 ». Tout ce qui en découle (extraction, estimations groupées, brief) reposait sur
#: un classement qui n'avait jamais vu la maladie.
EMBED_QUERY_MAX_CHARS = 20_000


def embedding_text_for_query(query: str) -> str:
    """Le texte RÉELLEMENT plongé pour une requête : la requête entière, sans les tags.

    Les tags de champ de PubMed (`[mh]`, `[tiab]`) n'apportent rien à un plongement et
    en gaspillent la place ; les retirer d'abord, c'est exactement ce que fait le reste du
    module pour les sources qui ne les parlent pas. Les blancs sont repliés, et la borne
    est celle du modèle, pas un 2 000 arbitraire. PUR/testable."""
    from .search import _strip_field_tags
    text_ = " ".join(_strip_field_tags(query or "").split())
    return text_[:EMBED_QUERY_MAX_CHARS]


#: Articles par appel d'embedding dans le repli OpenAI du scoring.
_FALLBACK_BATCH = 100
#: Lots d'affilée sans un seul article scoré avant d'arrêter le repli. Un lot qui échoue
#: est sauté et le suivant tente sa chance ; trois de suite, c'est une panne qui dure
#: (réseau, modèle refusé) et continuer ne ferait que la répéter. Le reste est dit, et
#: le scoring automatique repassera (cf. _autoscore_note).
_FALLBACK_MAX_STALLED = 3


def title_abstract_text(title: str | None, abstract: str | None) -> str:
    """Le texte d'un chunk `title_abstract` tel que l'ingestion l'écrit (api/sources.py,
    living_review_scheduler.py) : le titre, une ligne vide, le résumé. PUR."""
    return f"{title or ''}\n\n{abstract or ''}".strip()


def _scorable_text_sql(doc: str = "ld") -> str:
    """Un article a-t-il assez de texte pour porter un chunk `title_abstract`, donc un
    score ? La règle de `_backfill_title_abstract_chunks`, la même ici, pour qu'un article
    ne soit pas scorable par un chemin et pas par l'autre : `scenario_store.scorable_text_sql`,
    que lit aussi la règle du découpeur (`title_abstract_cuttable_sql`)."""
    return scorable_text_sql(doc)


def semantic_scorable_sql(doc: str = "ld") -> str:
    """Cet article peut-il porter un score de similarité ? Assez de texte (titre et résumé,
    au moins 30 caractères) pour un chunk `title_abstract`, la règle même du scoring
    (`_scorable_text_sql`). Le panneau de complétude la lit : il comptait comme un score
    manquant une notice de dix caractères qu'aucun passage ne peut noter, et la ligne ne
    pouvait jamais être prête sur un vrai corpus (audit A3-15). Pur."""
    return _scorable_text_sql(doc)


def rerank_scorable_sql(doc: str = "ld") -> str:
    """Cet article peut-il porter un score de cross-encoder ?

    Un cross-encoder compare une requête à un TEXTE : sans résumé exploitable, il n'y a
    rien à lui donner, et l'article n'aura jamais de score, quoi qu'on dépense. La règle
    vivait écrite trois fois, dont deux ici, et le contrat de complétude l'ignorait : il
    comptait 9 772 scores manquants sur les quatre revues des partenaires là où 471
    seulement peuvent être posés. Une seule écriture, pour que la sélection du balayage,
    le compte qu'il annonce et le panneau ne puissent plus se contredire.

    C'est le résumé exploitable de la porte (`has_abstract_sql`, au moins
    ABSTRACT_MIN_CHARS caractères une fois les espaces ôtés). La règle d'ici en était une
    autre copie, plus de 30 caractères sans TRIM : un résumé de 30 caractères tout juste
    était pertinent par son score sans jamais être reclassé, et un résumé trop court
    rembourré d'espaces était reclassé sans pouvoir être pertinent (audit A7-16)."""
    return has_abstract_sql(doc)


def _fallback_text(row: dict) -> str:
    """Le texte que le repli plonge pour un article : EXACTEMENT celui que le worker plonge
    pour son chunk `title_abstract` (documents._embed_one_call : le contenu du chunk, coupé
    par jetons). Le chunk en base quand il existe, sinon le même texte reconstruit.

    Le repli plongeait `titre + résumé[:1500]` quand le worker plonge le résumé entier : un
    même article recevait deux cosinus selon le chemin pris, face à un seuil dur."""
    return _truncate_to_tokens(row.get("chunk_text") or title_abstract_text(row.get("title"),
                                                                           row.get("abstract")))


# ── Un article que l'API d'embedding refuse n'est pas ré-essayé sans fin ─────────────
#: Essais avant de cesser de re-sélectionner un article pour le scoring automatique.
#: Sans cette borne, un article que l'API omet de sa réponse (son indice manque) ou qui
#: fait échouer son lot restait « sans score », donc re-sélectionné à chaque passage, à
#: chaque ouverture de la page du corpus, indéfiniment : la carte affichait « 5 en
#: cours… » des jours après la fin de la recherche. Le relancer à la main reste possible
#: (`/rerank` sans `missing_only` remet les compteurs à zéro), et l'écran dit ce qui
#: n'a pas pu être scoré au lieu de faire croire à un travail en cours.
SCORE_MAX_ATTEMPTS = _env_int("SCORE_MAX_ATTEMPTS", 3, 1)


def _not_given_up_sql(link: str = "asn") -> str:
    """L'article a encore des essais. Les colonnes d'essais naissent au démarrage
    (schema_boot._ensure_scoring_tables) : elles étaient vérifiées au catalogue à chaque
    appel, deux fois par lot du repli et dans le statut du rerank (audit A3-08). Pur."""
    return f"COALESCE({link}.score_attempts, 0) < {int(SCORE_MAX_ATTEMPTS)}"


# ── Un score déjà calculé n'est pas recalculé pour rien ──────────────────────────────
# Les deux scores sont des fonctions de la QUESTION et du TEXTE de l'article, et de rien
# d'autre : le seuil ne fait que trancher ensuite. Or le pipeline complet relançait les
# deux balayages ENTIERS à chaque passage, sur tout le corpus. Sur le scénario COVID
# exposition, cela fait 81 766 articles renvoyés à Cohere, par lots, à chaque relance du
# pipeline (et une relance a lieu à chaque redémarrage de l'API), pour réécrire des
# scores identiques : des heures d'appels payants et un scénario qui a l'air de scorer
# sans fin, des jours après la recherche.
#
# La règle, désormais : on ne recalcule TOUT que si la question a changé depuis le
# dernier balayage complet ; sinon on ne comble que les manques. Un rescore demandé à la
# main par un relecteur reste complet, lui : qui clique veut tout refaire.
#: La table qui retient quelle question a produit les scores (`scenario_score_pass`) naît
#: au démarrage (schema_boot._ensure_scoring_tables) : elle était recréée ici, à chaque
#: lecture ou écriture d'un balayage (audit A3-08).

#: La ligne de `scenario_score_pass` qui porte le vecteur de la question (sa `kind`).
QUERY_VECTOR_KIND = "query_vector"


def query_vector_sha(embedded_text: str, model: str) -> str:
    """L'empreinte sous laquelle le vecteur d'une question est gardé : le texte RÉELLEMENT
    plongé et le modèle qui l'a plongé. Un autre modèle, un autre vecteur. Pure."""
    return score_query_sha(f"{model}|{embedded_text}")


def _cached_query_vector(scenario_id: str, sha: str) -> list[float] | None:
    """Le vecteur de la question gardé pour ce scénario sous cette empreinte, ou None.
    Jamais bloquant : sans lui, la question est replongée, l'ancien usage."""
    import json as _json
    try:
        with engine.connect() as _c:
            raw = _c.execute(text("""
                SELECT query_vector FROM scenario_score_pass
                 WHERE scenario_id = :sid AND kind = :kind AND query_sha = :sha
            """), {"sid": scenario_id, "kind": QUERY_VECTOR_KIND, "sha": sha}).scalar()
        vec = _json.loads(raw) if raw else None
        return [float(x) for x in vec] if isinstance(vec, list) and vec else None
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"query vector read {scenario_id}: {_e}")
        return None


def _store_query_vector(scenario_id: str, sha: str, vector: list) -> None:
    """Garder le vecteur de la question pour les passages suivants. Jamais bloquant."""
    import json as _json
    try:
        with engine.begin() as _c:
            _c.execute(text("""
                INSERT INTO scenario_score_pass (scenario_id, kind, query_sha, query_vector, updated_at)
                VALUES (:sid, :kind, :sha, :vec, NOW())
                ON CONFLICT (scenario_id, kind)
                DO UPDATE SET query_sha = EXCLUDED.query_sha, query_vector = EXCLUDED.query_vector,
                              updated_at = NOW()
            """), {"sid": scenario_id, "kind": QUERY_VECTOR_KIND, "sha": sha,
                   "vec": _json.dumps([float(x) for x in vector])})
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"query vector write {scenario_id}: {_e}")


def _query_vector(scenario_id: str, query: str, client) -> tuple[list[float], bool]:
    """Le vecteur de la question d'un scénario : relu s'il a déjà été plongé pour ce texte
    et ce modèle, plongé (un appel) et gardé sinon. Rend (vecteur, relu)."""
    model = _model("embedding")
    embedded_text = embedding_text_for_query(query)
    sha = query_vector_sha(embedded_text, model)
    cached = _cached_query_vector(scenario_id, sha)
    if cached is not None:
        return cached, True
    vec = list(client.embeddings.create(model=model, input=embedded_text).data[0].embedding)
    if vec:
        _store_query_vector(scenario_id, sha, vec)
    return vec, False


def _chunk_embedding_is_vector() -> bool:
    """`document_chunk.embedding` est-elle une colonne pgvector ? Une base sans l'extension
    (les tests, une installation réduite) la porte en texte : le repli y écrit alors le
    vecteur en clair, et le passage rapide, qui ne peut pas y tourner, le laisse."""
    try:
        with engine.connect() as _c:
            kind = _c.execute(text("""
                SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a
                 WHERE a.attrelid = to_regclass('document_chunk') AND a.attname = 'embedding'
            """)).scalar()
        return bool(kind) and str(kind).startswith("vector")
    except Exception:                                        # noqa: BLE001
        return False


def _write_back_embeddings(conn, rows: list[dict], as_vector: bool) -> int:
    """Les vecteurs que le repli vient de payer, écrits sur le chunk `title_abstract` de
    chaque article (audit A3-07) : le repli les jetait, et le worker replongeait le même
    texte. Dans la transaction du score, sous un point de sauvegarde : un chunk qui refuse
    l'écriture ne coûte pas les scores du lot. Rend le nombre de chunks écrits."""
    if not rows:
        return 0
    cast = "CAST(:vec AS vector)" if as_vector else ":vec"
    written = 0
    for r in rows:
        try:
            with conn.begin_nested():
                written += conn.execute(text(
                    f"UPDATE document_chunk SET embedding = {cast} WHERE id = :cid AND embedding IS NULL"
                ), {"vec": "[" + ",".join(str(x) for x in r["vec"]) + "]", "cid": r["cid"]}).rowcount or 0
        except Exception as _e:                              # noqa: BLE001 - le score prime
            logger.warning(f"embedding write-back chunk {r['cid']}: {_e}")
    return written


# ── Sur quel texte les deux scores jugent ─────────────────────────────────────────────
# Le cosinus et le cross-encoder comparent chaque article à UN texte. C'était la requête
# du scénario, donc sur une revue de partenaire une stratégie booléenne de 3 211
# caractères, que ni un plongement ni un cross-encoder ne lisent : la mesure est portée
# par le commentaire de `SCORING_QUESTION_MAX_CHARS`, dans api/search.py. Un scénario peut
# désormais porter la MÊME question écrite en une phrase, et les deux scores la reçoivent
# à la place de la stratégie.
#
# `user_scenarios.scoring_question` a trois états, et c'est lui l'interrupteur :
#   NULL  : personne n'a posé la question. Les deux scores lisent la requête, comme avant.
#           C'est l'état des quatre revues des partenaires, et rien ne l'en sort tout
#           seul : seul le premier `populate` d'un scénario NEUF (aucun score encore
#           écrit), ou un relecteur depuis l'onglet Stratégie.
#   ''    : examinée, rien à ajouter (la requête est déjà une phrase). On ne redemande
#           donc plus au modèle à chaque passage.
#   texte : la phrase que les deux scores comparent aux articles.
def scenario_scoring_question(scenario_id: str, conn=None) -> str:
    """La phrase sur laquelle ce scénario juge la pertinence, "" s'il n'en a pas.

    Jamais bloquante : une base qui n'a pas encore la colonne, ou un scénario qui n'existe
    pas, répond "" et les scores lisent la requête, l'ancien comportement exactement."""
    _sql = text("SELECT scoring_question FROM user_scenarios WHERE id = :sid")
    try:
        if conn is not None:
            got = conn.execute(_sql, {"sid": scenario_id}).scalar()
        else:
            with engine.connect() as _c:
                got = _c.execute(_sql, {"sid": scenario_id}).scalar()
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"scenario_scoring_question {scenario_id}: {_e}")
        return ""
    return " ".join(str(got or "").split())


def scoring_query_text(scenario_id: str, query: str) -> str:
    """Le texte que les deux scores comparent aux articles : la question du scénario quand
    il en a une, sinon sa requête.

    IDEMPOTENTE (résoudre une question déjà résolue rend la même question), ce qui permet
    de l'appliquer au bord de chaque fonction de score et de chaque empreinte de passage,
    sans qu'aucun appelant ait à savoir lequel des deux textes il tient."""
    return scenario_scoring_question(scenario_id) or (query or "")


def store_scoring_question(scenario_id: str, question: str, by: str = "model") -> str:
    """Écrire la question d'un scénario, et dire QUI l'a écrite (`model` ou `reviewer`) :
    un relecteur doit pouvoir lire la phrase et savoir si la régénérer lui coûte la
    sienne. Renvoie la question enregistrée, bornée. LÈVE si l'écriture échoue."""
    from .search import SCORING_QUESTION_MAX_CHARS
    text_ = " ".join((question or "").split())[:SCORING_QUESTION_MAX_CHARS]
    with engine.begin() as _c:
        _c.execute(text("UPDATE user_scenarios SET scoring_question = :q, "
                        "scoring_question_by = :by, updated_at = NOW() WHERE id = :sid"),
                   {"q": text_, "by": (by or "model")[:16], "sid": scenario_id})
    return text_


def ensure_scoring_question(scenario_id: str, query: str) -> str | None:
    """Donner sa question à un scénario NEUF, une fois, et ne toucher à aucun autre.

    Appelée au `populate`, avant tout score. Elle n'écrit que si la colonne est NULL
    (personne n'a posé la question) ET que le scénario ne porte encore AUCUN score : un
    corpus déjà scoré garderait sinon des scores répondant à une question et un ordre
    répondant à une autre, et il faudrait tout rescorer, donc tout repayer, pour les
    réconcilier. C'est cette borne qui laisse les quatre revues des partenaires exactement
    où elles sont, pendant qu'un scénario créé après ce changement part avec sa phrase.

    Renvoie la question écrite ; "" quand la requête est déjà une phrase (rien à ajouter,
    et on ne redemandera plus) ; None quand rien n'a été décidé, et qu'un prochain passage
    reposera la question : colonne déjà posée, corpus déjà scoré, ou modèle indisponible."""
    try:
        with engine.connect() as _c:
            row = _c.execute(text("""
                SELECT sc.scoring_question IS NOT NULL AS asked,
                       EXISTS (SELECT 1 FROM article_scenarios a
                                WHERE a.scenario_id = sc.id
                                  AND (a.similarity_score IS NOT NULL
                                       OR a.rerank_score IS NOT NULL)) AS scored
                  FROM user_scenarios sc WHERE sc.id = :sid
            """), {"sid": scenario_id}).mappings().first()
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"ensure_scoring_question {scenario_id}: {_e}")
        return None
    if not row or row["asked"] or row["scored"]:
        return None
    from .search import _generate_scoring_question, _is_boolean_strategy
    try:
        # Une requête qui est déjà une phrase EST la question : on enregistre "" pour ne
        # plus reposer la question à chaque passage, et les scores lisent la requête.
        if not _is_boolean_strategy(query):
            return store_scoring_question(scenario_id, "", by="query")
        question = _generate_scoring_question(query)
        if not question:
            # Modèle absent ou réponse inutilisable : la colonne reste NULL, donc les
            # scores lisent la stratégie et le prochain populate réessaiera.
            return None
        got = store_scoring_question(scenario_id, question, by="model")
        logger.info(f"Scénario {scenario_id} : question de scoring écrite, "
                    f"{len(got)} caractères pour une stratégie de {len(query or '')}.")
        return got
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"ensure_scoring_question {scenario_id} write: {_e}")
        return None


def score_query_sha(query: str) -> str:
    """L'empreinte de la question telle que le score la lit. Pure."""
    import hashlib
    return hashlib.sha1((query or "").strip().encode("utf-8")).hexdigest()[:40]


def needs_full_score_pass(scenario_id: str, query: str, kind: str) -> bool:
    """Faut-il rebalayer TOUT le corpus pour ce score, ou seulement les manques ?

    Vrai quand aucun balayage complet n'est enregistré pour cette question : un corpus
    neuf, une question modifiée, ou une base qui ne retient pas encore la trace.

    L'empreinte porte sur le texte RÉELLEMENT comparé aux articles (`scoring_query_text`),
    sinon un relecteur qui réécrit la phrase du scénario laisserait l'empreinte de la
    stratégie en place, et les scores qui répondent à l'ancienne question ne seraient
    jamais refaits."""
    query = scoring_query_text(scenario_id, query)
    try:
        with engine.connect() as _c:
            got = _c.execute(text("""
                SELECT query_sha FROM scenario_score_pass
                 WHERE scenario_id = :sid AND kind = :kind
            """), {"sid": scenario_id, "kind": kind}).scalar()
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"needs_full_score_pass {scenario_id}/{kind}: {_e}")
        return True
    return got != score_query_sha(query)


def note_full_score_pass(scenario_id: str, query: str, kind: str, scored_sha: str | None = None) -> None:
    """Retenir que le corpus a été balayé en entier pour cette question. Elle est résolue
    comme dans `needs_full_score_pass` : les deux empreintes portent sur le même texte.

    `scored_sha` : l'empreinte du texte que le balayage a RÉELLEMENT comparé aux articles,
    résolu à son DÉBUT (`scored_query_sha` du rapport de `_run_semantic_rerank_inline` et de
    `_run_cross_encoder_rerank`). Résolue ici, à la FIN, la question pouvait être celle qu'un
    relecteur venait d'enregistrer pendant le balayage : la marque `scores_stale` tombait,
    l'extraction payait le sous-ensemble pertinent de l'ancienne question, et le scénario
    n'était jamais rescoré sur la nouvelle (`needs_full_score_pass` la disait faite). Tout
    appelant qui tient le rapport la passe ; sans elle, la question est résolue ici."""
    query = scoring_query_text(scenario_id, query)
    sha = scored_sha or score_query_sha(query)
    try:
        with engine.begin() as _c:
            _c.execute(text("""
                INSERT INTO scenario_score_pass (scenario_id, kind, query_sha, updated_at)
                VALUES (:sid, :kind, :sha, NOW())
                ON CONFLICT (scenario_id, kind)
                DO UPDATE SET query_sha = EXCLUDED.query_sha, updated_at = NOW()
            """), {"sid": scenario_id, "kind": kind, "sha": sha})
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"note_full_score_pass {scenario_id}/{kind}: {_e}")


def mark_scoring_question(scenario_id: str, query: str) -> bool:
    """Après qu'une question de scoring est enregistrée : dire si les scores en base
    répondent à une AUTRE, et le retenir pour l'extraction (`scores_question_sha`,
    `scores_stale_since` ; `scenario_store.scores_stale_sql`).

    Enregistrer la question ne rescore rien et ne date aucun mouvement du corpus : sans
    cette marque, une extraction lancée pendant ou juste après payait tout le sous-ensemble
    pertinent de l'ancienne question, que la nouvelle allait défaire. La marque porte
    l'empreinte de la nouvelle question, celle que tout balayage complet enregistrera
    (`note_full_score_pass` résout la question comme ici) ; dès qu'il l'a fait, l'extraction
    reprend.

    Marquée seulement quand le scénario porte des scores, qu'une question NON VIDE est posée
    et qu'aucun balayage complet ne l'a enregistrée (le score sémantique, et le
    cross-encoder quand il est allumé). Sinon la marque est effacée : une question vide fait
    lire la stratégie, dont l'empreinte dépend du texte que chaque passage reçoit, et une
    marque qu'aucun balayage ne pourrait lever bloquerait l'extraction pour toujours.
    Rend True quand la marque est posée. Jamais bloquant."""
    from .scenario_store import cross_encoder_enabled
    try:
        question = scenario_scoring_question(scenario_id)
        with engine.connect() as _c:
            scored = bool(_c.execute(text(
                "SELECT EXISTS (SELECT 1 FROM article_scenarios WHERE scenario_id = :sid "
                "AND (similarity_score IS NOT NULL OR rerank_score IS NOT NULL))"),
                {"sid": scenario_id}).scalar())
        kinds = ("semantic", "rerank") if cross_encoder_enabled() else ("semantic",)
        stale = bool(question) and scored and any(needs_full_score_pass(scenario_id, query, k) for k in kinds)
        with engine.begin() as _c:
            if stale:
                _c.execute(text("""
                    INSERT INTO scenario_settings (scenario_id, scores_question_sha, scores_stale_since, updated_at)
                    VALUES (:sid, :sha, NOW(), NOW())
                    ON CONFLICT (scenario_id) DO UPDATE SET
                        scores_stale_since = CASE WHEN scenario_settings.scores_question_sha
                                                       IS DISTINCT FROM EXCLUDED.scores_question_sha
                                                  THEN NOW()
                                                  ELSE COALESCE(scenario_settings.scores_stale_since, NOW()) END,
                        scores_question_sha = EXCLUDED.scores_question_sha
                """), {"sid": scenario_id, "sha": score_query_sha(question)})
            else:
                _c.execute(text("UPDATE scenario_settings SET scores_question_sha = NULL, scores_stale_since = NULL "
                                "WHERE scenario_id = :sid AND scores_question_sha IS NOT NULL"),
                           {"sid": scenario_id})
        return stale
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"mark_scoring_question {scenario_id}: {_e}")
        return False


def forget_score_passes(scenario_id: str) -> None:
    """Oublier les balayages d'un scénario : le prochain repartira de zéro. Appelé quand
    un relecteur demande un rescore complet.

    Le vecteur de la question (`QUERY_VECTOR_KIND`) est GARDÉ : son empreinte lie déjà le
    texte plongé et le modèle, donc une autre question ou un autre modèle le replongent
    d'eux-mêmes. Oublié avec les balayages, il était replongé à chaque « Recalculer
    scores », un vecteur à peine différent marquait chaque score « changé », le corpus
    bougeait et un article au bord du seuil pouvait changer de côté (audit A3-11)."""
    try:
        with engine.begin() as _c:
            _c.execute(text("DELETE FROM scenario_score_pass WHERE scenario_id = :sid AND kind <> :qv"),
                       {"sid": scenario_id, "qv": QUERY_VECTOR_KIND})
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"forget_score_passes {scenario_id}: {_e}")


def _note_score_attempts(scenario_id: str, doc_ids: list, reason: str) -> None:
    """Compter un essai manqué sur ces articles, avec sa raison. Jamais d'erreur : c'est
    de la comptabilité, elle ne doit pas faire échouer un passage de scoring."""
    if not doc_ids:
        return
    try:
        with engine.begin() as _c:
            _c.execute(text("""
                UPDATE article_scenarios
                   SET score_attempts = COALESCE(score_attempts, 0) + 1,
                       score_failed_reason = :why
                 WHERE scenario_id = :sid AND document_id = ANY(:ids)
            """), {"sid": scenario_id, "ids": [int(d) for d in doc_ids], "why": str(reason)[:200]})
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"Rerank {scenario_id}: essais non comptés ({_e}).")


def _clear_score_attempts(scenario_id: str, doc_ids: list | None = None) -> None:
    """Oublier les essais manqués : le score est tombé, ou on repart de zéro à la demande."""
    try:
        with engine.begin() as _c:
            if doc_ids:
                _c.execute(text("""
                    UPDATE article_scenarios SET score_attempts = 0, score_failed_reason = NULL
                     WHERE scenario_id = :sid AND document_id = ANY(:ids)
                       AND (COALESCE(score_attempts, 0) > 0 OR score_failed_reason IS NOT NULL)
                """), {"sid": scenario_id, "ids": [int(d) for d in doc_ids]})
            else:
                _c.execute(text("""
                    UPDATE article_scenarios SET score_attempts = 0, score_failed_reason = NULL
                     WHERE scenario_id = :sid
                       AND (COALESCE(score_attempts, 0) > 0 OR score_failed_reason IS NOT NULL)
                """), {"sid": scenario_id})
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"Rerank {scenario_id}: essais non remis à zéro ({_e}).")


def scenario_score_failures(scenario_id: str) -> dict[str, Any]:
    """Les articles qu'un passage ne parvient PAS à scorer : combien, et pourquoi.

    C'est ce que l'écran doit montrer à la place d'un « en cours… » qui ne finit jamais."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text(f"""
                SELECT COUNT(*) AS n,
                       MODE() WITHIN GROUP (ORDER BY asn.score_failed_reason) AS reason
                FROM article_scenarios asn
                JOIN literature_document ld ON ld.id = asn.document_id
                WHERE asn.scenario_id = :sid AND ld.is_duplicate IS NOT TRUE
                  AND {unscored_sql('ld', 'asn')} AND {_scorable_text_sql('ld')}
                  AND NOT ({_not_given_up_sql('asn')})
            """), {"sid": scenario_id}).mappings().first() or {}
        return {"n": int(row.get("n") or 0), "reason": row.get("reason")}
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"Rerank {scenario_id}: échecs de score non comptés ({_e}).")
        return {"n": 0, "reason": None}


def _retryable_unscored(scenario_id: str) -> int:
    """Les articles sans score qu'un nouveau passage peut scorer : ceux qui ont du texte
    ET qui n'ont pas déjà épuisé leurs essais. Un article sans titre ni résumé
    exploitables n'en aura jamais, et un article que l'API refuse trois fois de suite non
    plus : relancer pour eux ne ferait que répéter l'échec."""
    with engine.connect() as conn:
        return int(conn.execute(text(f"""
            SELECT COUNT(*) FROM article_scenarios asn
            JOIN literature_document ld ON ld.id = asn.document_id
            WHERE asn.scenario_id = :sid AND ld.is_duplicate IS NOT TRUE
              AND {unscored_sql('ld', 'asn')} AND {_scorable_text_sql('ld')}
              AND {_not_given_up_sql('asn')}
        """), {"sid": scenario_id}).scalar() or 0)


def _embedding_pause_left_s() -> int:
    """Les secondes qui restent à la pause que lisent les appels d'embedding : la pause
    commune (quota, clé, frein d'urgence) ou celle du seul rôle « embedding » (un modèle
    refusé, cf. core._pause_after_llm_error), la plus longue des deux. Jamais celle d'un
    plafond quotidien, qui ne tient que les rôles de chat : l'embedding n'y est pas soumis."""
    import time as _t
    until = max(_OPENAI_QUOTA_COOLDOWN_UNTIL[0], _OPENAI_ROLE_PAUSE.get("embedding", (0.0, None))[0])
    return max(0, int(until - _t.time()) + 1)


def _pass_error_text(exc: BaseException) -> str:
    """Une erreur rencontrée par un passage de scoring, telle que son compte rendu la garde
    (`last_error`) : son type et son texte, sans clé (une erreur de fournisseur peut citer
    une URL, donc une clé), et bornée."""
    return redact_keys(f"{type(exc).__name__}: {exc}")[:300]


def _run_semantic_rerank_inline(scenario_id: str, query: str, report: dict | None = None,
                                missing_only: bool = False,
                                progress: Callable[[dict], None] | None = None) -> int:
    """Score sémantique (cosinus requête↔article) du corpus, mis dans similarity_score.
    Renvoie le nombre de scores écrits ; `report`, s'il est fourni, reçoit le détail.

    `progress` : appelé après le passage rapide et après chaque lot du repli, avec les
    compteurs du moment (`fast`, `fallback`, `fallback_batches`). Les appelants y
    accrochent le signe de vie de leur job : un long passage n'en donnait aucun, au bout de
    quinze minutes il se lisait « stalled » et la page du corpus en lançait un second, en
    parallèle du premier, contre le même fournisseur (audit A3-05).

    LE SCORE EST CELUI DU TITRE ET DU RÉSUMÉ. Il était le MAXIMUM sur tous les chunks de
    l'article, résumé ET sections du texte intégral : un article en texte intégral tirait
    trente fois, un article réduit à son résumé une seule, si bien qu'à seuil égal le texte
    intégral passait la porte plus facilement, et que récupérer un texte intégral ne
    pouvait que monter un score. Sur HPAI_last, 869 des 1 043 pertinents ont un texte
    intégral, contre 4 176 des 15 660 du corpus. Les chunks du texte intégral servent
    toujours la recherche (assistant, extraits), pas la porte.

    Deux chemins, un seul texte :
      1. rapide : le cosinus pgvector EN BASE, en une requête, pour les articles dont le
         chunk `title_abstract` est déjà vectorisé ;
      2. repli OpenAI pour les autres, qui plonge le MÊME texte que le worker
         (`_fallback_text`), par lots, en parcourant les identifiants (`ld.id > dernier`) :
         plus de plafond (il était de 200 lots de 100, soit 20 000 articles par passage),
         un lot en échec est sauté et compté au lieu d'arrêter tout, et trois lots d'affilée
         sans progrès arrêtent le repli. Pendant la pause OpenAI (quota), le passage
         s'arrête « partiel » au lieu de ne rien dire, et le scoring automatique est
         réarmé pour la fin de la pause.

    `missing_only` : le repli ne traite que les articles sans score (le passage
    automatique). Sinon il reprend aussi ceux dont le score ne vient pas du chunk vectorisé
    (calculé par l'ancienne règle) : c'est un RE-scoring. Un article qui n'a ni chunk
    vectorisé ni texte exploitable perd alors son ancien score, qu'aucune règle actuelle ne
    peut plus produire (`cleared`).

    Ce que dit `report` : `fast` et `fallback` (scores écrits par chaque chemin),
    `newly_scored`, `changed` (scores qui ont bougé), `crossed_threshold` (articles passés
    d'un côté à l'autre du seuil), `crossed_gate` (articles entrés dans le sous-ensemble
    pertinent ou sortis : la porte entière, statut, résumé et rerank compris, et la
    seule chose qui date le corpus), `reordered` (articles restés dans la porte dont le
    score a bougé : l'ordre de pertinence, qui efface les caches gratuits sans rien
    dater), `cleared`, `fallback_failed` (articles des lots en
    échec), `partial` et `partial_reason` (`cooldown`, `failures`, `fast_path` ou
    `query_embedding`),
    `retry_after_s`, `unscored` (articles qui attendent un score pour entrer),
    `retryable` (ceux qu'un nouveau passage peut scorer), `error` (ce qui a arrêté le
    passage d'emblée : le plongement de la question) et `last_error` (la dernière erreur
    d'un chemin ou d'un lot, que le passage a journalisée et contournée : un lot sauté sur
    un délai dépassé ne posait aucune pause et n'était écrit nulle part, si bien qu'un
    passage qui finissait sans aucun score se disait arrêté par une panne inconnue)."""
    rep = report if report is not None else {}
    rep.update({"scored_query_sha": None, "fast": 0, "fallback": 0, "newly_scored": 0, "changed": 0,
                "crossed_threshold": 0, "crossed_gate": 0, "reordered": 0, "cleared": 0,
                "fallback_failed": 0,
                "fallback_batches_failed": 0, "fallback_batches": 0, "embedded_back": 0,
                "query_vector_reused": False,
                "partial": False, "partial_reason": None,
                "retry_after_s": None, "unscored": None, "retryable": None, "error": None,
                "last_error": None})

    def _tick() -> None:
        if progress is None:
            return
        try:
            progress({"fast": rep["fast"], "fallback": rep["fallback"],
                      "fallback_batches": rep["fallback_batches"]})
        except Exception as _pe:                             # noqa: BLE001 - un suivi ne casse rien
            logger.warning(f"Rerank {scenario_id}: progress callback: {_pe}")

    # Le texte comparé aux articles : la question du scénario s'il en a une (cf.
    # `scoring_query_text`), sinon sa requête. Résolu ICI, au bord de la fonction, et non
    # chez les six appelants, pour qu'aucun chemin de score ne puisse y échapper.
    query = scoring_query_text(scenario_id, query)
    # Son empreinte, prise ICI, au début : c'est elle que le balayage complet enregistre
    # (`note_full_score_pass(..., scored_sha=)`), et non la question en place à sa fin, qu'un
    # relecteur a pu changer entre-temps.
    rep["scored_query_sha"] = score_query_sha(query)
    try:
        from llm_usage import MeteredOpenAI as _OAI
        _client = _OAI(timeout=90.0, purpose="semantic_scoring")
        # Le vecteur de la question, gardé d'un passage à l'autre (audit A3-11) : à
        # question inchangée, le passage rapide recalcule exactement les mêmes nombres.
        q_emb, rep["query_vector_reused"] = _query_vector(scenario_id, query, _client)
        q_str = str(q_emb)
        thr = _get_scenario_threshold(scenario_id)
    except Exception as _e:
        logger.error(f"Rerank inline {scenario_id} fatal: {_e}", exc_info=True)
        rep["error"] = f"{type(_e).__name__}: {_e}"
        # Rien n'a été scoré : le passage le dit, et le scoring automatique repassera, pas
        # avant la fin de la pause qu'un refus pose (le quota, la clé, le frein). Le plafond
        # quotidien de dépense ne refuse jamais un embedding : le passage n'attend pas minuit.
        rep["partial"], rep["partial_reason"] = True, "query_embedding"
        # Le rôle du modèle appelé : un modèle d'embedding refusé (403, 404) ne met en pause
        # que l'embedding, et non le PICO, la métadonnée ni l'extraction (cf.
        # core._pause_after_llm_error) ; le quota et la clé, tous les rôles qu'OpenAI sert
        # (l'embedding seul quand le chat est passé à Claude) ; le frein, tout le processus.
        _pause_after_llm_error(_e, role="embedding")
        if _openai_pause_reason("embedding") is not None:
            rep["retry_after_s"] = _embedding_pause_left_s()
        _close_scoring_report(scenario_id, rep)
        return 0

    # 1) Rapide : cosinus pgvector en base, sur le chunk title_abstract SEUL. L'ancien score
    #    est relu dans la même instruction : le passage dit combien de scores ont bougé.
    try:
        # `missing_only` (le scoring automatique) ne touche QUE les articles sans score : sans
        # cette borne, le passage rapide réécrivait tous les scores du scénario à la nouvelle
        # règle, et un scénario existant changeait de sous-ensemble pertinent parce qu'un
        # seul de ses articles attendait un score.
        # La borne est DANS la sous-requête groupée : posée sur la seule mise à jour, le
        # cosinus de chaque chunk du scénario était recalculé pour n'en garder que les
        # manquants (audit A3-10).
        _only_missing = " AND a.similarity_score IS NULL" if missing_only else ""
        # Le côté de la porte de chaque article écrit, après (le RETURNING) et avant
        # (`was`, la ligne telle que l'instruction l'a trouvée : la requête principale ne
        # voit pas les écritures de son WITH). Seul un article qui l'a franchie date le
        # corpus ; un premier score sous le seuil ne le datait pas moins (audit A3-18). Un
        # article resté dedans dont le score bouge change de place dans l'ordre, que les
        # projections plafonnées lisent (`reordered`). Les deux sont marqués DANS la
        # transaction des scores (`_mark_scored`) : marqués à la fin du passage, après le
        # repli, ils se perdaient quand un redémarrage tombait entre les deux, et la
        # recherche relancée ne voyait plus rien franchir la porte (revue de WP-13).
        with engine.begin() as _c:
            fast = _c.execute(text("""
                WITH upd AS (
                    UPDATE article_scenarios asn
                    SET similarity_score = sub.sim
                    FROM (
                        SELECT c.document_id,
                               MAX(1 - (c.embedding <=> CAST(:q AS vector))) AS sim,
                               MAX(a.similarity_score) AS old
                        FROM document_chunk c
                        JOIN article_scenarios a
                          ON a.document_id = c.document_id AND a.scenario_id = :sid""" + _only_missing + """
                        WHERE c.embedding IS NOT NULL
                          AND c.chunk_type = 'title_abstract'
                        GROUP BY c.document_id
                    ) sub
                    WHERE asn.scenario_id = :sid AND asn.document_id = sub.document_id
                    RETURNING asn.document_id AS document_id, sub.old AS old, sub.sim AS new,
                              """ + in_gate_sql("asn", ":thr") + """ AS inside
                ), g AS (
                    SELECT upd.old, upd.new, upd.inside, """ + in_gate_sql("was", ":thr") + """ AS was_inside
                    FROM upd
                    JOIN article_scenarios was ON was.scenario_id = :sid AND was.document_id = upd.document_id
                )
                SELECT COUNT(*) AS n,
                       COUNT(*) FILTER (WHERE g.old IS NULL) AS newly,
                       COUNT(*) FILTER (WHERE g.old IS NOT NULL AND abs(g.old - g.new) > 1e-6) AS changed,
                       COUNT(*) FILTER (WHERE (COALESCE(g.old, 0) >= :thr) <> (g.new >= :thr)) AS crossed,
                       COUNT(*) FILTER (WHERE g.inside <> g.was_inside) AS crossed_gate,
                       COUNT(*) FILTER (WHERE g.inside AND g.was_inside
                                        AND (g.old IS NULL OR abs(g.old - g.new) > 1e-6)) AS reordered
                FROM g
            """), {"q": q_str, "sid": scenario_id, "thr": thr}).mappings().first() or {}
            _mark_scored(_c, scenario_id, fast.get("crossed_gate"), fast.get("reordered"))
        rep["fast"] = int(fast.get("n") or 0)
        rep["newly_scored"] += int(fast.get("newly") or 0)
        rep["changed"] += int(fast.get("changed") or 0)
        rep["crossed_threshold"] += int(fast.get("crossed") or 0)
        rep["crossed_gate"] += int(fast.get("crossed_gate") or 0)
        rep["reordered"] += int(fast.get("reordered") or 0)
    except Exception as _e:
        # Le repli ne dépend pas de pgvector : il passe quand même, et le passage se dit
        # partiel au lieu de rendre 0 pour tout le corpus.
        logger.warning(f"Rerank {scenario_id}: cosinus pgvector en échec ({_e}), repli seul.")
        rep["partial"], rep["partial_reason"] = True, "fast_path"
        rep["last_error"] = _pass_error_text(_e)
    _tick()

    # 2) Un ancien score qu'aucune règle actuelle ne peut plus produire : ni chunk
    #    title_abstract vectorisé, ni texte pour le repli. Il venait du texte intégral.
    if not missing_only:
        try:
            with engine.begin() as _c:
                # Le côté de la porte avant (`was`) et après (RETURNING), comme le passage
                # rapide : un score effacé ne date le corpus que s'il en sort un article, et
                # celui d'un article qui reste dedans (inclus à la main) le déplace dans
                # l'ordre.
                _clr = _c.execute(text(f"""
                    WITH clr AS (
                        UPDATE article_scenarios asn SET similarity_score = NULL
                        FROM literature_document ld
                        WHERE asn.scenario_id = :sid AND ld.id = asn.document_id
                          AND asn.similarity_score IS NOT NULL
                          AND NOT ({_scorable_text_sql('ld')})
                          AND NOT EXISTS (
                              SELECT 1 FROM document_chunk c
                              WHERE c.document_id = ld.id AND c.chunk_type = 'title_abstract'
                                AND c.embedding IS NOT NULL)
                        RETURNING asn.document_id AS document_id, {in_gate_sql('asn')} AS inside
                    ), g AS (
                        SELECT clr.inside, {in_gate_sql('was')} AS was_inside
                        FROM clr
                        JOIN article_scenarios was ON was.scenario_id = :sid AND was.document_id = clr.document_id
                    )
                    SELECT COUNT(*) AS n,
                           COUNT(*) FILTER (WHERE g.inside <> g.was_inside) AS crossed_gate,
                           COUNT(*) FILTER (WHERE g.inside AND g.was_inside) AS reordered
                    FROM g
                """), {"sid": scenario_id}).mappings().first() or {}
                _mark_scored(_c, scenario_id, _clr.get("crossed_gate"), _clr.get("reordered"))
                rep["cleared"] = int(_clr.get("n") or 0)
                rep["crossed_gate"] += int(_clr.get("crossed_gate") or 0)
                rep["reordered"] += int(_clr.get("reordered") or 0)
        except Exception as _e:
            logger.warning(f"Rerank {scenario_id}: anciens scores non effacés ({_e}).")

    # 3) Repli OpenAI : le même texte que le worker, par lots, sans plafond.
    _need = ("asn.similarity_score IS NULL" if missing_only else
             "(asn.similarity_score IS NULL OR NOT EXISTS ("
             " SELECT 1 FROM document_chunk c WHERE c.document_id = ld.id"
             " AND c.chunk_type = 'title_abstract' AND c.embedding IS NOT NULL))")
    # Un passage DEMANDÉ (rescore complet) repart de zéro : l'utilisateur qui clique veut
    # qu'on réessaie, y compris ce qui avait échoué. Un passage automatique, lui, laisse
    # de côté ce qui a déjà épuisé ses essais, sinon il le redemande sans fin.
    if not missing_only:
        _clear_score_attempts(scenario_id)
    else:
        _need += f" AND {_not_given_up_sql('asn')}"
    import numpy as _np
    _q = _np.asarray(q_emb, dtype=float)
    _qn = float(_np.linalg.norm(_q)) or 1.0
    after, stalled = 0, 0
    _as_vector: bool | None = None                           # sondé au premier lot seulement
    while True:
        try:
            with engine.connect() as _conn:
                # Le chunk `title_abstract` de l'article, avec son identifiant et son état :
                # le repli plonge son texte, et lui rend le vecteur qu'il vient de payer.
                batch = _conn.execute(text(f"""
                    SELECT ld.id, ld.title, ld.abstract, asn.similarity_score AS old,
                           ch.id AS chunk_id, ch.content AS chunk_text,
                           ch.unembedded AS chunk_unembedded
                    FROM literature_document ld
                    JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
                    LEFT JOIN LATERAL (
                        SELECT c.id, c.content, (c.embedding IS NULL) AS unembedded
                          FROM document_chunk c
                         WHERE c.document_id = ld.id AND c.chunk_type = 'title_abstract'
                         ORDER BY c.id LIMIT 1
                    ) ch ON TRUE
                    WHERE ld.id > :after
                      AND ld.is_duplicate IS NOT TRUE
                      AND {_need}
                      AND {_scorable_text_sql('ld')}
                    ORDER BY ld.id LIMIT :n
                """), {"sid": scenario_id, "after": after, "n": _FALLBACK_BATCH}).mappings().fetchall()
        except Exception as _e:
            logger.warning(f"Rerank fallback {scenario_id}: lecture du lot en échec ({_e}).")
            rep["partial"], rep["partial_reason"] = True, "failures"
            rep["last_error"] = _pass_error_text(_e)
            break
        if not batch:
            break
        if _as_vector is None:
            _as_vector = _chunk_embedding_is_vector()
        if _openai_pause_reason("embedding") is not None:
            # La pause OpenAI (quota, clé, frein, ou modèle d'embedding refusé ; jamais le
            # plafond quotidien, qui ne tient que les rôles de chat) : le passage
            # s'arrête PARTIEL, dit combien restent sans score, et le scoring automatique est
            # réarmé pour la fin de la pause. Il sautait le repli sans un mot, et ces
            # articles restaient à 0 pour la porte.
            rep["partial"], rep["partial_reason"] = True, "cooldown"
            rep["retry_after_s"] = _embedding_pause_left_s()
            break
        after = int(batch[-1]["id"])
        try:
            data = _client.embeddings.create(model=_model("embedding"),
                                             input=[_fallback_text(dict(r)) for r in batch]).data
            by_index = {int(getattr(e, "index", j)): e.embedding for j, e in enumerate(data)}
            ups, backs, moved_scores = [], [], set()
            for j, r in enumerate(batch):
                if j not in by_index:
                    continue
                _d = _np.asarray(by_index[j], dtype=float)
                sim = max(0.0, min(1.0, float(_q @ _d) / (_qn * (float(_np.linalg.norm(_d)) or 1.0))))
                ups.append({"score": sim, "doc_id": r["id"], "sid": scenario_id})
                # Le vecteur plongé est EXACTEMENT celui du chunk (`_fallback_text` lit son
                # contenu) : il lui revient, et le worker n'a plus à le replonger.
                if r.get("chunk_id") is not None and r.get("chunk_unembedded") and r.get("chunk_text"):
                    backs.append({"cid": int(r["chunk_id"]), "vec": by_index[j]})
                old = r["old"]
                if old is None:
                    rep["newly_scored"] += 1
                elif abs(float(old) - sim) > 1e-6:
                    rep["changed"] += 1
                if old is None or abs(float(old) - sim) > 1e-6:
                    moved_scores.add(r["id"])
                if (float(old or 0) >= thr) != (sim >= thr):
                    rep["crossed_threshold"] += 1
            if ups:
                with engine.begin() as _c:
                    # Le côté de la porte des articles du lot, relu avant et après leur
                    # score, dans la même transaction (cf. `in_gate_sql`), et marqué dans
                    # elle aussi (`_mark_scored`).
                    _ids = [u["doc_id"] for u in ups]
                    _was = relevant_ids_among(_c, scenario_id, _ids)
                    _c.execute(text("""
                        UPDATE article_scenarios SET similarity_score = :score
                        WHERE document_id = :doc_id AND scenario_id = :sid
                    """), ups)
                    _now = relevant_ids_among(_c, scenario_id, _ids)
                    _crossed, _reordered = len(_was ^ _now), len(_was & _now & moved_scores)
                    rep["crossed_gate"] += _crossed
                    rep["reordered"] += _reordered
                    rep["embedded_back"] += _write_back_embeddings(_c, backs, bool(_as_vector))
                    _mark_scored(_c, scenario_id, _crossed, _reordered)
            rep["fallback"] += len(ups)
            rep["fallback_failed"] += len(batch) - len(ups)
            rep["fallback_batches"] += 1
            _tick()
            # Un article que l'API a OMIS de sa réponse (son indice manque) : son essai est
            # compté, sinon il revenait à chaque passage sans que rien ne le dise.
            _scored_ids = {u["doc_id"] for u in ups}
            _missed = [r["id"] for r in batch if r["id"] not in _scored_ids]
            _note_score_attempts(scenario_id, _missed, "omitted by the embedding API")
            if _scored_ids:
                _clear_score_attempts(scenario_id, list(_scored_ids))
            stalled = 0 if ups else stalled + 1
        except Exception as _e:
            # Le lot est SAUTÉ (le curseur a déjà avancé) et compté ; les suivants tentent
            # leur chance. Il arrêtait tout le repli, si bien qu'une erreur passagère
            # laissait le reste du corpus sans score, à 0 pour la porte.
            logger.warning(f"Rerank fallback {scenario_id} (lot après l'id {after}): {_e}")
            # Gardée au compte rendu, et non plus au seul journal : un délai dépassé ou une
            # panne du fournisseur (5xx, 429 de débit) ne pose aucune pause, et le passage
            # qui finissait sans aucun score se disait arrêté par une panne inconnue alors
            # qu'il tenait l'erreur (cf. empty_scoring_reason).
            rep["last_error"] = _pass_error_text(_e)
            rep["fallback_failed"] += len(batch)
            rep["fallback_batches_failed"] += 1
            rep["fallback_batches"] += 1
            stalled += 1
            _tick()
            if is_transient_llm_error(_e):
                # Un appel refusé ici (l'interrupteur, le frein d'urgence), refusé par le
                # fournisseur (quota, configuration) ou resté sans réponse ne dit rien des
                # articles du lot : aucun essai ne leur est compté. Un refus que chaque lot
                # suivant essuierait de même comptait un essai à ses cent articles, si bien
                # qu'au bout de SCORE_MAX_ATTEMPTS soirées ils sortaient de la sélection
                # automatique sans score. La pause posée ici arrête le passage au premier
                # refus, PARTIEL, et le scoring automatique est réarmé pour la fin de la
                # pause. Le plafond quotidien de dépense, lui, ne refuse plus un embedding
                # (décision du 29 octobre 2026) : le scoring continue pendant qu'il refuse
                # les appels de chat.
                _pause_after_llm_error(_e, role="embedding")
                if _openai_pause_reason("embedding") is not None:
                    rep["partial"], rep["partial_reason"] = True, "cooldown"
                    rep["retry_after_s"] = _embedding_pause_left_s()
                    break
            else:
                # Un seul article au texte impossible faisait échouer son lot entier, donc
                # quarante-neuf articles sains perdaient leur score à cause de lui, à chaque
                # passage. L'essai est compté sur CHAQUE article du lot : au bout de
                # SCORE_MAX_ATTEMPTS lots qui échouent ensemble, ils sortent de la sélection
                # automatique et l'écran dit lesquels, au lieu d'un « en cours » perpétuel.
                # (Une panne générale, elle, est déjà bornée par _FALLBACK_MAX_STALLED.)
                _note_score_attempts(scenario_id, [r["id"] for r in batch],
                                     f"{type(_e).__name__}: {str(_e)[:120]}")
        if stalled >= _FALLBACK_MAX_STALLED:
            rep["partial"], rep["partial_reason"] = True, "failures"
            break

    _close_scoring_report(scenario_id, rep)
    return rep["fast"] + rep["fallback"]


def _mark_scored(conn, scenario_id: str, crossed, reordered) -> None:
    """Ce qu'une écriture de scores a fait au sous-ensemble pertinent, marqué dans SA
    transaction (`mark_corpus_change`) : daté quand un article a franchi la porte, ses
    caches gratuits effacés quand un article y a seulement changé de place. Sous un point
    de sauvegarde (`quiet`) : une marque qui échoue ne défait pas les scores."""
    mark_corpus_change(conn, scenario_id, corpus_change(crossed, reordered), quiet=True)


def _close_scoring_report(scenario_id: str, rep: dict) -> None:
    """La fin de tout passage de scoring cosinus, réussi ou non : ce qui reste sans score,
    une ligne de journal qui dit ce qui a changé, et la date à laquelle le scoring
    automatique pourra repasser. Le corpus, lui, a été marqué par chaque écriture de
    scores (`_mark_scored`). Jamais d'erreur : c'est un compte rendu."""
    try:
        rep["unscored"] = scenario_unscored_count(scenario_id)
        rep["retryable"] = _retryable_unscored(scenario_id)
    except Exception as _e:
        logger.warning(f"Rerank {scenario_id}: compte des non scorés impossible ({_e}).")
    if rep.get("fallback_failed") and rep.get("retryable"):
        # Des lots sautés ont laissé des articles qu'un nouvel essai peut scorer : le passage
        # est partiel même s'il est allé au bout, et le dit.
        rep["partial"] = True
        if rep.get("partial_reason") in (None, "fast_path"):
            rep["partial_reason"] = "failures"
    logger.info(f"Rerank {scenario_id}: {rep.get('fast', 0)} via pgvector + {rep.get('fallback', 0)} "
                f"via OpenAI (fallback) ; {rep.get('changed', 0)} scores modifiés, "
                f"{rep.get('newly_scored', 0)} nouveaux, {rep.get('cleared', 0)} effacés, "
                f"{rep.get('crossed_threshold', 0)} ont changé de côté du seuil, "
                f"{rep.get('crossed_gate', 0)} de la porte, {rep.get('reordered', 0)} de place "
                f"dedans ; {rep.get('fallback_failed', 0)} en échec, {rep.get('unscored')} sans score"
                + (f" (partiel : {rep.get('partial_reason')})" if rep.get("partial") else "") + ".")
    # Le corpus n'est plus daté ICI : chaque écriture de scores l'a marqué dans sa propre
    # transaction (`_mark_scored`), daté si un article a franchi la porte, ses caches
    # gratuits effacés si un article y a seulement changé de place.
    try:
        _autoscore_note(scenario_id, rep)
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"Rerank {scenario_id}: réarmement du scoring automatique ({_e}).")


#: Les causes d'un passage de scoring sémantique qui n'a écrit AUCUN score, dans l'ordre où
#: elles sont cherchées. Chacune est un `reason_code` que l'interface traduit
#: (frontend/src/lib/unranked.ts) ; `no_scores` est celle qu'aucun fait connu ne nomme.
#: Jamais le plafond quotidien : depuis #422 il ne compte ni ne refuse un embedding, et le
#: scoring ne fait que plonger.
EMPTY_SCORING_CAUSES = ("nothing_to_embed", "no_openai_key", "brake", "openai_paused", "no_scores")

#: Les pauses que l'interface dit dans sa langue (`pause_kind`), reconnues à la raison que
#: `core._openai_pause_reason` rend : une phrase ANGLAISE, écrite par qui pose la pause, que
#: la page française recopiait telle quelle au milieu de sa phrase. Dans l'ordre :
#:   quota         le disjoncteur du quota (core._pause_openai_account, sans raison propre :
#:                 OpenAI a dit le crédit du compte épuisé ; commun, ou du seul rôle embedding
#:                 quand Claude sert le chat, #434) ;
#:   disabled      l'interrupteur OPENAI_ENABLED=0 (llm_usage._refusal) ;
#:   refused       la clé ou le modèle refusé par le fournisseur (core._pause_after_llm_error).
#: Une pause qu'aucune ne reconnaît est `other`, dite avec sa raison brute en détail
#: technique. Le frein d'urgence n'en est pas : il a sa propre cause, `brake`. Ni les budgets
#: quotidiens (les jetons, les dollars) : ils ne refusent jamais un embedding (#422).
OPENAI_PAUSE_KINDS: tuple[tuple[str, str], ...] = (
    ("quota", "quota circuit breaker"),
    ("disabled", "OPENAI_ENABLED=0"),
    ("refused", "refused by the provider"),
)


def openai_pause_kind(reason: str | None) -> str:
    """Le genre d'une pause des appels OpenAI, d'après sa raison (`OPENAI_PAUSE_KINDS`)."""
    text = reason or ""
    return next((kind for kind, marker in OPENAI_PAUSE_KINDS if marker in text), "other")


def empty_scoring_reason(report: dict | None, scorable: int | None,
                         lang: str | None = None) -> dict[str, Any]:
    """Pourquoi un passage de scoring sémantique n'a produit aucun score, dit à partir de ce
    qu'il sait : son compte rendu (`report`, cf. `_run_semantic_rerank_inline` ; `error`,
    ce qui l'a arrêté ou ce que le pipeline a attrapé, sinon `last_error`, la dernière
    erreur d'un de ses lots), le nombre d'articles qui ont un résumé, les seuls qu'un score
    fait entrer dans le sous-ensemble pertinent (`scorable`, None s'il n'a pas pu être
    compté), la clé, et la pause des appels d'embedding en vigueur.

    La raison disait « clé OpenAI indisponible ? » quoi qu'il fût arrivé. Le 28 octobre
    2026, c'était le plafond quotidien de dépense (#419) qui refusait les embeddings : la
    page envoyait vérifier une clé qui fonctionnait. Depuis #422, le plafond ne compte ni ne
    refuse un embedding : il n'est jamais la cause, et la raison ne le nomme pas.

    Dans l'ordre : aucun résumé, quand le passage n'a rencontré aucune erreur, aucune clé
    configurée, le frein d'urgence du panneau d'administration (qui refuse tout appel payant,
    embeddings compris, jusqu'à ce qu'il soit desserré), une autre pause en vigueur (avec son
    genre, `pause_kind`, que l'interface dit dans sa langue, et sa raison brute, `detail`), et
    sinon `no_scores`, avec l'erreur du passage quand il en a une. Ce qu'un fournisseur a
    répondu passe par `redact_keys` : il peut citer une URL, donc une clé.

    « Aucun résumé » ne se dit jamais d'un passage qui a échoué : le pipeline ne déclare pas
    non classé un corpus sans résumé (`_scorable == 0` y vaut `done`), si bien qu'il ne
    demandait cette raison que lorsque le passage avait cassé, et elle cachait alors
    l'erreur (un délai de la base) derrière des résumés manquants. Elle ne dit pas non plus
    que le scoring n'avait rien à noter : il note aussi un titre seul, assez long
    (`_scorable_text_sql`) ; c'est le sous-ensemble pertinent qui demande un résumé.

    Rend {"ok": False, "reason_code", "reason", ...} : `reason` en clair dans la langue
    demandée (le journal, l'API), `reason_code` pour l'interface, qui le traduit."""
    import llm_usage as _lu

    rep = report or {}
    error = redact_keys(str(rep.get("error") or rep.get("last_error") or ""))[:300]
    pause = _openai_pause_reason("embedding")
    pause_text = redact_keys(pause)[:300] if pause else ""
    out: dict[str, Any] = {"ok": False}

    if not error and scorable is not None and int(scorable) <= 0:
        out["reason_code"] = "nothing_to_embed"
        out["reason"] = _msg(
            lang,
            "Aucun article de ce corpus n'a de résumé, et seul un article qui en a un entre "
            "dans le sous-ensemble pertinent par son score de similarité : chacun se juge "
            "sur son titre.",
            "No article of this corpus has an abstract, and only an article with one enters "
            "the relevant subset on its similarity score: each one is screened on its title.")
        return out
    if not (os.getenv("OPENAI_API_KEY") or "").strip():
        out["reason_code"] = "no_openai_key"
        out["reason"] = _msg(
            lang,
            "Aucune clé OpenAI n'est configurée sur le serveur (OPENAI_API_KEY) : le scoring "
            "sémantique ne peut rien plonger. Corpus construit mais non classé.",
            "No OpenAI key is configured on the server (OPENAI_API_KEY): the semantic "
            "scoring cannot embed anything. Corpus built but not ranked.")
        return out
    if _lu.is_admin_pause_reason(pause_text) or _lu.is_admin_pause_reason(error):
        out["reason_code"] = "brake"
        out["reason"] = _msg(
            lang,
            "Le frein d'urgence du panneau d'administration refuse tout appel payant, "
            "embeddings compris : le scoring sémantique n'a rien pu plonger, et reprendra quand "
            "le frein sera desserré. Corpus construit mais non classé.",
            "The admin panel's emergency brake refuses every paid call, embeddings included: "
            "the semantic scoring could not embed anything, and resumes once the brake is "
            "released. Corpus built but not ranked.")
        return out
    if pause_text:
        retry = rep.get("retry_after_s")
        kind = openai_pause_kind(pause_text)
        out.update({
            "reason_code": "openai_paused",
            "pause_kind": kind,
            "detail": pause_text,
            "retry_after_s": int(retry) if retry else _embedding_pause_left_s(),
        })
        # La pause dite dans la langue demandée ; la raison brute, anglaise, ne reste qu'en
        # détail technique, là où elle est la seule à dire quoi (une clé, un modèle refusés).
        fr_why, en_why = {
            "quota": ("OpenAI a signalé le quota du compte épuisé (disjoncteur du quota ouvert)",
                      "OpenAI reported the account's quota as spent (the quota circuit breaker "
                      "is open)"),
            "disabled": ("les appels OpenAI sont coupés sur ce serveur (OPENAI_ENABLED=0)",
                         "OpenAI calls are switched off on this server (OPENAI_ENABLED=0)"),
            "refused": ("OpenAI a refusé la clé ou le modèle d'embedding configuré "
                        f"(détail technique : {pause_text})",
                        "OpenAI refused the configured key or embedding model "
                        f"(technical detail: {pause_text})"),
        }.get(kind, (f"pause sans cause reconnue (détail technique : {pause_text})",
                     f"a pause of no known cause (technical detail: {pause_text})"))
        out["reason"] = _msg(
            lang,
            f"Les appels d'embedding OpenAI sont en pause : {fr_why}. Le scoring sémantique "
            "n'a rien pu plonger. Corpus construit mais non classé.",
            f"OpenAI embedding calls are paused: {en_why}. The semantic scoring could not "
            "embed anything. Corpus built but not ranked.")
        return out
    out["reason_code"] = "no_scores"
    out["detail"] = error or None
    _why_fr = f" ({error})" if error else ""
    out["reason"] = _msg(
        lang,
        f"Le scoring sémantique n'a produit aucun score{_why_fr} : corpus construit mais "
        "non classé. L'ordre des articles et le seuil de similarité ne s'appliquent pas tant "
        "qu'il n'a pas tourné.",
        f"The semantic scoring produced no score{_why_fr}: corpus built but not ranked. The "
        "order of the articles and the similarity threshold do not apply until it has run.")
    return out


#: Le rerank est limité en débit côté fournisseur, et le dépassement est la panne
#: NORMALE d'un balayage, pas l'exception : sur un rattrapage de 119 lots, 99 ont échoué
#: d'affilée après une vingtaine de succès. Sans reprise, un rattrapage ne finit jamais.
_RERANK_RETRIES = _env_int("RERANK_RETRIES", 5, 0)
_RERANK_BACKOFF_S = 4.0

#: Caractères envoyés au cross-encoder par article (titre, ligne vide, résumé). Le résumé
#: était coupé à 1 500 caractères : un résumé structuré y perdait ses résultats et ses
#: conclusions, c'est-à-dire ce qui dit si l'article répond à la question, avant d'être
#: jugé. Cohere facture la requête et ses documents, et découpe au-delà de 500 jetons
#: (requête comprise) : le coût croît à peu près linéairement avec cette borne.
RERANK_DOC_MAX_CHARS = _env_int("RERANK_DOC_MAX_CHARS", 4000, 200)
#: La requête envoyée au cross-encoder, au plus. Bien au-dessus d'une question, et d'une
#: requête booléenne une fois ses tags de champ retirés ; si elle est coupée, le journal
#: le dit.
RERANK_QUERY_MAX_CHARS = 4000


def rerank_document_text(title: str | None, abstract: str | None) -> str:
    """Le texte d'un article tel que le cross-encoder le reçoit. PUR."""
    return title_abstract_text(title, abstract)[:RERANK_DOC_MAX_CHARS]


def rerank_query_text(query: str | None, scenario_id: str | None = None) -> str:
    """La requête telle que le cross-encoder la reçoit : sans les tags de champ PubMed,
    blancs repliés, bornée à RERANK_QUERY_MAX_CHARS.

    Elle partait brute, coupée à 4 000 caractères AVEC ses `[tiab]` et `[mh]` : une longue
    requête booléenne perdait sa fin, le défaut exact que décrit EMBED_QUERY_MAX_CHARS pour
    l'ancienne coupe du plongement, et cela se voyait dans l'ordre du rerank et dans sa
    porte. Retirer les tags d'abord rend la place ; ce qui reste coupé est journalisé
    quand `scenario_id` est donné (une fois par balayage, pas par lot)."""
    from .search import _strip_field_tags
    text_ = " ".join(_strip_field_tags(query or "").split())
    if len(text_) > RERANK_QUERY_MAX_CHARS:
        if scenario_id is not None:
            logger.warning(f"Cross-encoder rerank {scenario_id}: requête de {len(text_)} caractères "
                           f"(sans les tags de champ) coupée à {RERANK_QUERY_MAX_CHARS} : la fin "
                           f"n'est pas vue par le cross-encoder.")
        text_ = text_[:RERANK_QUERY_MAX_CHARS]
    return text_


def _cohere_error_text(resp) -> str:
    """Ce que Cohere dit de son refus : le champ `message` de son JSON, sinon le corps."""
    try:
        payload = resp.json()
        if isinstance(payload, dict) and payload.get("message"):
            return str(payload["message"])
    except Exception:
        pass
    return str(getattr(resp, "text", "") or "")


def _cohere_quota_exhausted(message: str) -> bool:
    """Un 429 qui ne passera pas en attendant une minute : le quota MENSUEL d'une clé
    d'essai (« limited to 1000 API calls / month »). Le plafond par minute, lui, se
    réessaie."""
    return "month" in (message or "").lower()


def _cohere_rerank(query: str, docs: list[str], model: str = "rerank-v3.5",
                   failure: dict | None = None) -> list[float] | None:
    """Cross-encoder rerank via Cohere, avec reprise sur limite de débit.

    Renvoie un score par document (aligné sur `docs`), ou None après épuisement des
    tentatives. Appel REST direct, aucune dépendance ajoutée. En cas d'échec, `failure`
    (si fourni) reçoit le code HTTP, le message du fournisseur et `permanent` : vrai quand
    réessayer ne changera rien, pour que l'appelant cesse d'envoyer des lots.

    429 et 5xx sont RÉESSAYÉS avec une attente qui double, en respectant `Retry-After`
    quand le serveur le donne. Une erreur de requête (4xx autre que 429) ne l'est pas,
    puisque la réessayer donnera la même réponse, ni un 429 de quota mensuel épuisé.

    Le code le promettait déjà, et réessayait pourtant les 400, 401 et 403 : il passait
    par `raise_for_status()`, dont l'exception est une `RequestException`, attrapée par la
    branche « panne réseau ». Une clé refusée coûtait ainsi deux minutes d'attentes par
    lot, et un balayage de 157 lots plus de cinq heures, sans un mot à l'écran.

    ÉTEINT PAR DÉFAUT (cf. `CROSS_ENCODER_ENABLED`). Le refus est ici, au seul endroit
    d'où part l'argent : quel que soit l'appelant, rien n'est dépensé tant que
    l'interrupteur est à zéro."""
    if not CROSS_ENCODER_ENABLED:
        if failure is not None:
            # `code` pour l'interface, qui le dit dans sa langue (WP-25, audit A3-31) ; la
            # phrase reste dans `message`, dans la langue de la requête (api/messages.py).
            failure.update({"status": None, "permanent": True, "unsent": True,
                            "code": "cross_encoder_disabled",
                            "message": say("The cross-encoder is off (COHERE_RERANK_ENABLED). "
                                           "Measured on the ISS's decisions, it ranks worse "
                                           "than the semantic score, which is free.",
                                           "Le cross-encoder est éteint (COHERE_RERANK_ENABLED). "
                                           "Mesuré sur les décisions de l'ISS, il classe moins "
                                           "bien que le score sémantique, qui est gratuit.")})
        return None
    key = os.getenv("COHERE_API_KEY")
    if not key:
        if failure is not None:
            failure.update({"status": None, "permanent": True, "unsent": True,
                            "message": say("No Cohere key (COHERE_API_KEY): nothing was sent.",
                                           "Aucune clé Cohere (COHERE_API_KEY) : rien n'a été envoyé.")})
        return None
    if not docs:
        return None
    import time as _t

    import requests as _rq

    def _failed(status: int | None, message: str, permanent: bool) -> None:
        if failure is not None:
            failure.update({"status": status, "message": (message or "")[:300],
                            "permanent": permanent})
        return None

    wait = _RERANK_BACKOFF_S
    for attempt in range(_RERANK_RETRIES + 1):
        try:
            resp = _rq.post(
                "https://api.cohere.com/v2/rerank",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": model, "query": rerank_query_text(query), "documents": docs,
                      "top_n": len(docs)},
                timeout=60,
            )
        except _rq.exceptions.RequestException as _e:
            # Panne réseau ou délai dépassé : réessayable, contrairement à un 400.
            if attempt >= _RERANK_RETRIES:
                logger.warning(f"Cohere rerank failed after {_RERANK_RETRIES} retries: {_e}")
                return _failed(None, f"{type(_e).__name__}: {_e}", False)
            _t.sleep(wait)
            wait *= 2
            continue
        try:
            if resp.status_code == 429 or resp.status_code >= 500:
                detail = _cohere_error_text(resp)
                if resp.status_code == 429 and _cohere_quota_exhausted(detail):
                    logger.warning(f"Cohere rerank: monthly quota exhausted: {detail[:200]}")
                    return _failed(429, detail, True)
                if attempt >= _RERANK_RETRIES:
                    logger.warning(f"Cohere rerank: {resp.status_code} after "
                                   f"{_RERANK_RETRIES} retries, giving up on this batch")
                    return _failed(resp.status_code, detail, False)
                # Le serveur sait mieux que nous combien attendre quand il le dit.
                try:
                    hinted = float(resp.headers.get("Retry-After") or 0)
                except ValueError:
                    hinted = 0.0
                _t.sleep(max(wait, hinted))
                wait *= 2
                continue
            if resp.status_code >= 400:
                detail = _cohere_error_text(resp)
                logger.warning(f"Cohere rerank: {resp.status_code} {detail[:200]}")
                return _failed(resp.status_code, detail, True)
            data = resp.json()
            scores: list[float | None] = [None] * len(docs)
            for item in data.get("results", []):
                idx = item.get("index")
                if idx is not None and 0 <= idx < len(docs):
                    scores[idx] = float(item.get("relevance_score", 0.0))
            return scores  # type: ignore[return-value]
        except Exception as _e:
            logger.warning(f"Cohere rerank failed: {_e}")
            return _failed(getattr(resp, "status_code", None), f"{type(_e).__name__}: {_e}", False)
    return None


def _describe_rerank_failure(failure: dict) -> str:
    """Une ligne lisible pour l'écran : « Cohere 429 : <message> »."""
    status = failure.get("status")
    head = f"Cohere {status}" if status else "Cohere"
    msg = (failure.get("message") or "").strip()
    return f"{head}: {msg}" if msg else head


# Aucun plafond par défaut : le rerank note TOUT le corpus du scénario, jamais un
# échantillon. Il y avait `top_k: int = 1000` en dur dans la signature, qu'aucun appelant
# ne surchargeait, et la conséquence se mesure : sur l'installation, 10 480 lignes
# pertinentes de 7 scénarios n'ont pas de score parce qu'elles tombaient au-delà du
# millième rang. RERANK_MAX_ARTICLES > 0 repose un plafond (secours d'exploitation),
# comme EPI_PARAM_MAX_ARTICLES pour l'extraction.
RERANK_MAX_ARTICLES = _env_int("RERANK_MAX_ARTICLES", 0, 0)
#: Documents par requête Cohere. Tout partait en UN appel, donc un scénario de 3 424
#: candidats tentait de les envoyer ensemble, et la moindre erreur perdait le lot entier.
_RERANK_BATCH = 100
#: Pause entre deux lots. Mieux vaut ne pas déclencher la limite que la rattraper.
_RERANK_PAUSE_S = float(os.getenv("RERANK_PAUSE_S", "1.0") or 1.0)
#: Lots refusés d'affilée, reprises épuisées, avant d'arrêter le balayage. Chaque lot a
#: déjà attendu deux minutes de reprises : trois refus de suite ne sont plus une limite
#: par minute, et continuer ne ferait que brûler le temps et le quota restant.
_RERANK_MAX_CONSECUTIVE_FAILURES = _env_int("RERANK_MAX_CONSECUTIVE_FAILURES", 3, 1)

# ── L'interrupteur du cross-encoder ───────────────────────────────────────────────────
# ÉTEINT par défaut, et c'est une décision mesurée, pas une précaution. Sur les 1 447
# décisions de l'équipe de l'ISS, avec la MÊME question pour les deux scores, le cosinus
# du plongement classe mieux que le cross-encoder de Cohere à toutes les coupes qu'un
# relecteur ferait : AUC 0,644 contre 0,585, et dans les 10 % de tête 19 % des articles
# retenus contre 11 %. Les fusionner par les rangs tombe entre les deux (0,622). Le même
# ordre se retrouve sur les trois formulations essayées (booléen 0,538 contre 0,512 ;
# phrase écrite à la main 0,593 contre 0,584). Le gratuit gagne, et le payant avait
# accumulé 151 dollars.
#
# Ce qui reste : les scores DÉJÀ écrits (960 321 documents) ne bougent pas, la porte et
# l'ordre des revues qui s'en servent ne changent pas, et la sonde `/relevance-probe`
# reste le chemin par lequel on rouvrirait la question. Pour remesurer, poser
# COHERE_RERANK_ENABLED=1 le temps de la mesure.
CROSS_ENCODER_ENABLED = (os.getenv("COHERE_RERANK_ENABLED", "") or "").strip().lower() \
    in ("1", "true", "yes", "on")


def _run_cross_encoder_rerank(scenario_id: str, query: str, top_k: int | None = None,
                              only_missing: bool = False, progress=None) -> dict[str, Any]:
    """Note le corpus du scénario avec le cross-encoder, par lots, en écrivant au fur.

    Trois choses ont changé, et chacune corrigeait une cause mesurée de trous :

    1. LA SÉLECTION NE LIT PLUS LE SEUIL. Elle le lisait au moment du lancement, si bien
       que tout ce qui passait sous le curseur n'était JAMAIS envoyé. Sur HPAI la coupure
       se voyait à six décimales : plus bas score noté 0.303309, plus haut non noté
       0.299115, rien entre les deux. Une variable continue ne se partitionne pas toute
       seule, seul un filtre le fait. Or c'est exactement l'article sous le seuil dont on
       a besoin du score pour décider de le faire entrer. On note donc tout le corpus.
    2. PLUS DE PLAFOND (voir RERANK_MAX_ARTICLES).
    3. PAR LOTS, ÉCRITS AU FUR ET À MESURE. Un lot qui échoue n'emporte plus les autres :
       avant, une seule requête portait tout et `return 0` jetait le travail entier.

    `only_missing` ne note que les lignes sans score : c'est le balayage de rattrapage,
    qui ne redépense rien pour ce qui est déjà noté.

    Renvoie le compte de ce qui s'est passé, au lieu d'un entier qui ne disait pas la
    différence entre « rien à faire » et « tout a échoué ». `last_error` dit le dernier
    refus du fournisseur ; `stopped` dit pourquoi le balayage s'est arrêté avant la fin
    (refus définitif, ou `_RERANK_MAX_CONSECUTIVE_FAILURES` lots refusés d'affilée) ; les
    articles non notés restent sans score, donc gardés par la porte, jamais comptés zéro.

    `progress`, s'il est fourni, reçoit ces compteurs après chaque lot : c'est ce que lit
    l'écran pendant le balayage, qui affichait « Lancement du scoring... » pendant des
    heures sans rien dire."""
    out: dict[str, Any] = {"scored_query_sha": None, "scored": 0, "crossed_gate": 0, "reordered": 0, "batches_ok": 0,
                           "batches_failed": 0, "candidates": 0, "skipped_no_key": 0,
                           "skipped_disabled": 0,
                           "last_error": None, "stopped": None}
    # Éteint : on ne lit même pas le corpus. `_cohere_rerank` refuserait de toute façon
    # (c'est là qu'est la garantie), mais un balayage qui parcourt 112 182 articles pour
    # n'en envoyer aucun coûte du temps et remplit le journal pour rien.
    if not CROSS_ENCODER_ENABLED:
        out["skipped_disabled"] = 1
        out["stopped"] = "disabled"
        return out
    # Même résolution que pour le cosinus, au même endroit : les deux scores d'un scénario
    # répondent toujours à la même question, sinon son ordre et sa porte divergeraient.
    query = scoring_query_text(scenario_id, query)
    # L'empreinte du texte comparé, prise au début (cf. `_run_semantic_rerank_inline`).
    out["scored_query_sha"] = score_query_sha(query)

    def _report() -> None:
        if progress is not None:
            try:
                progress(dict(out))
            except Exception:
                pass

    if not os.getenv("COHERE_API_KEY"):
        out["skipped_no_key"] = 1
        return out
    cap = RERANK_MAX_ARTICLES if top_k is None else top_k
    try:
        with engine.connect() as _tc:
            rows = _tc.execute(text(f"""
                SELECT ld.id, ld.title, ld.abstract
                FROM literature_document ld
                JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
                WHERE ld.is_duplicate IS NOT TRUE
                  AND {rerank_scorable_sql("ld")}
                  {"AND asn.rerank_score IS NULL" if only_missing else ""}
                ORDER BY asn.similarity_score DESC NULLS LAST, ld.id
                {"LIMIT :k" if cap > 0 else ""}
            """), ({"sid": scenario_id, "k": cap} if cap > 0 else {"sid": scenario_id})).mappings().all()
        out["candidates"] = len(rows)
        _report()
        if not rows:
            return out
        import time as _t_batch
        consecutive = 0
        # Préparée une fois : la coupe éventuelle est dite une fois, pas à chaque lot.
        _query = rerank_query_text(query, scenario_id)
        for _b in range(0, len(rows), _RERANK_BATCH):
            if _b:
                _t_batch.sleep(_RERANK_PAUSE_S)
            chunk = rows[_b:_b + _RERANK_BATCH]
            docs = [rerank_document_text(r["title"], r["abstract"]) for r in chunk]
            failure: dict[str, Any] = {}
            scores = _cohere_rerank(_query, docs, failure=failure)
            ups = [{"s": s, "doc_id": r["id"], "sid": scenario_id}
                   for r, s in zip(chunk, scores or [], strict=False) if s is not None]
            if not ups:
                # Le lot échoue, les suivants continuent : c'est tout l'intérêt des lots.
                # Mais pas indéfiniment : un refus définitif (clé refusée, quota du mois
                # épuisé) ou trois refus d'affilée arrêtent le balayage, et le disent.
                out["batches_failed"] += 1
                consecutive += 1
                out["last_error"] = _describe_rerank_failure(failure) if failure else \
                    "Cohere: no score returned"
                if failure.get("permanent") or consecutive >= _RERANK_MAX_CONSECUTIVE_FAILURES:
                    out["stopped"] = out["last_error"]
                    logger.warning(f"Cross-encoder rerank {scenario_id} arrêté après "
                                   f"{out['batches_failed']} lot(s) refusé(s) : {out['stopped']}")
                    _report()
                    break
                _report()
                continue
            consecutive = 0
            with engine.begin() as _c:
                # Un score de rerank ne déplace la porte que sous un seuil de rerank : le
                # côté de chaque article du lot, avant et après, le dit (cf. `in_gate_sql`).
                # Resté dedans, l'article a reçu un score que l'ordre de pertinence lit (le
                # cross-encoder allumé, seul cas où ce balayage écrit) : compté comme un
                # changement de place, ce qui n'efface que des caches gratuits.
                _ids = [u["doc_id"] for u in ups]
                _was = relevant_ids_among(_c, scenario_id, _ids)
                _c.execute(text("""
                    UPDATE article_scenarios SET rerank_score = :s
                    WHERE document_id = :doc_id AND scenario_id = :sid
                """), ups)
                _now = relevant_ids_among(_c, scenario_id, _ids)
                out["crossed_gate"] += len(_was ^ _now)
                out["reordered"] += len(_was & _now)
            out["scored"] += len(ups)
            out["batches_ok"] += 1
            _report()
        logger.info(f"Cross-encoder rerank {scenario_id}: {out['scored']}/{out['candidates']} notés, "
                    f"{out['batches_ok']} lots OK, {out['batches_failed']} en échec.")
        return out
    except Exception as _e:
        logger.warning(f"Cross-encoder rerank {scenario_id} failed: {_e}")
        out["last_error"] = out["stopped"] = f"{type(_e).__name__}: {_e}"
        return out


# ═══════════════════════════════════════════════════════════════
# SCORING SÉMANTIQUE + EVIDENCE BRIEF LLM + VARIABLES + HEATMAP
# ═══════════════════════════════════════════════════════════════

# ─── SCORING SÉMANTIQUE POST-INGESTION ───────────────────────────────────────

_RERANK_JOBS: dict[str, dict] = {}
#: Le verrou qui rend « lire puis écrire » indivisible. Deux appels simultanés
#: pouvaient tous deux voir « pas de job » et démarrer leur fil.
_rerank_jobs_lock = threading.Lock()
register_job_registry("scoring", _RERANK_JOBS, lock=_rerank_jobs_lock)


#: Silence au-delà duquel un scoring « en cours » est tenu pour mort. Lu sur le dernier
#: signe de vie (`heartbeat`, posé après chaque lot), et non sur l'heure de départ : avec
#: les 180 secondes communes comptées depuis le départ, un balayage de 157 lots était
#: « mort » au bout de trois minutes, et le clic suivant en lançait un SECOND, en
#: parallèle du premier, contre le même fournisseur. Un lot, reprises comprises, tient
#: sous dix minutes.
_RERANK_STALE_S = 900.0


def _rerank_job_active(scenario_id: str) -> bool:
    return _job_is_active(_RERANK_JOBS.get(scenario_id), stale_after=_RERANK_STALE_S)


def _claim_rerank_job(scenario_id: str) -> str | None:
    """Vérifie qu'aucun scoring ne tourne et pose l'entrée « en cours », SOUS LE VERROU.

    Renvoie l'identifiant du job, ou None si un autre tourne déjà. La vérification se
    faisait hors du verrou, avant la pose de l'entrée : deux clics simultanés pouvaient
    tous deux la passer. L'entrée porte `started_at` ET `heartbeat` sous une seule forme
    (une entrée sans horodatage était jugée vieille de 1970, donc morte), et l'identifiant
    sert à ce qu'un fil ancien ne réécrive pas l'entrée d'un job plus récent."""
    import time as _t
    import uuid as _uuid
    with _rerank_jobs_lock:
        if _job_is_active(_RERANK_JOBS.get(scenario_id), stale_after=_RERANK_STALE_S):
            return None
        job_id = _uuid.uuid4().hex[:12]
        now = _t.time()
        _RERANK_JOBS[scenario_id] = {"status": "running", "updated": 0, "job": job_id,
                                     "started_at": now, "heartbeat": now}
        return job_id


def _rerank_job_update(scenario_id: str, job_id: str, **fields) -> None:
    """Avancement d'un scoring en cours (phase, lots, dernier refus) et signe de vie.
    N'écrit que dans l'entrée de CE job."""
    import time as _t
    with _rerank_jobs_lock:
        job = _RERANK_JOBS.get(scenario_id)
        if job is not None and job.get("job") == job_id and job.get("status") == "running":
            job.update(fields)
            job["heartbeat"] = _t.time()


def _rerank_job_finish(scenario_id: str, job_id: str, entry: dict) -> None:
    """L'état final d'un scoring, sauf si un job plus récent a pris la place."""
    with _rerank_jobs_lock:
        job = _RERANK_JOBS.get(scenario_id)
        if job is None or job.get("job") in (None, job_id):
            _RERANK_JOBS[scenario_id] = {**entry, "job": job_id}


def _cosine_left_behind(cos: dict | None) -> bool:
    """Le passage cosinus a laissé sans score des articles qu'un nouvel essai PEUT scorer :
    c'est ce que « partial » veut dire dans un statut. Un passage dont seul le chemin
    pgvector a échoué, mais dont le repli a tout rattrapé, n'a rien laissé derrière lui."""
    return bool(cos and cos.get("partial") and int(cos.get("retryable") or 0) > 0)


def _cosine_entry(cos: dict | None) -> dict:
    """Ce que le passage cosinus laisse à lire dans le statut d'un job : combien d'articles
    restent sans score, combien ont échoué, et ce que le RE-scoring a changé. Vide sans
    compte rendu (le rattrapage du seul rerank ne fait pas de cosinus)."""
    if not cos:
        return {}
    out = {
        "unscored": cos.get("unscored"),
        "unscored_retryable": cos.get("retryable"),
        "cosine_failed": cos.get("fallback_failed", 0),
        "cosine_changed": cos.get("changed", 0),
        "cosine_newly_scored": cos.get("newly_scored", 0),
        "cosine_cleared": cos.get("cleared", 0),
        "cosine_crossed_threshold": cos.get("crossed_threshold", 0),
        "cosine_partial": bool(cos.get("partial")),
        "cosine_partial_reason": cos.get("partial_reason"),
        # CE QUE LE FOURNISSEUR A RÉPONDU, et pas seulement qu'il a dit non. Le compte rendu
        # le portait déjà (`rep["error"]`) et le statut le jetait : un passage qui échoue sur
        # le plongement de la requête n'annonçait que « query_embedding », et personne ne
        # pouvait distinguer un quota d'un délai dépassé, d'une clé refusée ou d'un modèle
        # inconnu. Mesuré sur la revue exposition COVID : 23 532 articles sont restés sans
        # score, le sous-ensemble pertinent est resté celui du corpus d'avant, et le journal
        # du serveur était le seul endroit à dire pourquoi. Redigé : une erreur de
        # fournisseur peut porter une URL, donc une clé.
        "cosine_error": (redact_keys(str(cos["error"]))[:300] if cos.get("error") else None),
        "retry_after_s": cos.get("retry_after_s"),
    }
    if _cosine_left_behind(cos):
        out["message"] = say(f"{cos.get('unscored') or 0} article(s) without a score, "
                             f"tried again automatically ({cos.get('partial_reason')})."
                             + (f" The provider answered: {out['cosine_error']}"
                                if out.get("cosine_error") else ""),
                             f"{cos.get('unscored') or 0} article(s) sans score, "
                             f"nouvel essai automatique ({cos.get('partial_reason')})."
                             + (f" Le fournisseur a répondu : {out['cosine_error']}"
                                if out.get("cosine_error") else ""))
    return out


def _rerank_final_entry(n_cosine: int, ce: dict, cos: dict | None = None) -> dict:
    """Ce qu'un scoring terminé laisse à lire : le cosinus, le cross-encoder, et, quand le
    fournisseur a refusé, pourquoi. Un balayage arrêté par un refus finit en « error » :
    finir en « done » avec 100 articles sur 15 660 se lisait comme un succès. Un cosinus
    PARTIEL (pause OpenAI, lots en échec) finit en « partial » : des articles restent hors
    de la porte faute de score, le statut le dit avec leur nombre, et un nouvel essai est
    prévu.

    Un interrupteur éteint n'est pas un refus : le balayage désactivé rend `stopped =
    "disabled"`, et le lire comme un refus faisait finir CHAQUE « Recalculer les scores »
    en rouge, « scoring arrêté : 0 sur 0, raison : disabled » (audit A3-01). Il finit en
    « done », et le dit (`rerank_disabled`)."""
    disabled = bool(ce.get("skipped_disabled")) or ce.get("stopped") == "disabled"
    refused = bool(ce.get("stopped")) and not disabled
    entry = {
        "status": ("error" if refused
                   else "partial" if _cosine_left_behind(cos) else "done"),
        "updated": n_cosine,
        "reranked": ce.get("scored", 0),
        "rerank_candidates": ce.get("candidates", 0),
        "rerank_batches_ok": ce.get("batches_ok", 0),
        "rerank_batches_failed": ce.get("batches_failed", 0),
        "rerank_skipped_no_key": bool(ce.get("skipped_no_key")),
        "rerank_disabled": disabled,
        "rerank_last_error": ce.get("last_error"),
        "rerank_stopped": None if disabled else ce.get("stopped"),
        **_cosine_entry(cos),
    }
    if refused:
        entry["error"] = ce["stopped"]
    return entry


# `scenario_settings` naît au démarrage, avant les colonnes que d'autres modules lui
# ajoutent : schema_boot._ensure_scenario_settings_table.


def _query_embedding_refusal() -> str:
    """Pourquoi le plongement d'une requête n'a rien rendu, en une phrase : pas de clé, une
    pause OpenAI en cours, ou un échec que le journal de l'API détaille."""
    if not os.getenv("OPENAI_API_KEY"):
        return "Aucune clé OpenAI (OPENAI_API_KEY) : la requête n'a pas pu être plongée."
    paused = _openai_pause_reason("embedding")
    if paused is not None:
        return redact_keys(f"Plongements OpenAI en pause : {paused}")[:200]
    return "Le plongement de la requête a échoué (le journal de l'API dit pourquoi)."


def _embed_query_vector(query: str) -> str | None:
    """Embedding d'une requête → chaîne vecteur pgvector « [x,y,…] », ou None si
    indisponible (pas de clé, cooldown quota, ou erreur). Sert à classer les chunks
    de texte intégral par pertinence à la requête du scénario."""
    if not query or not query.strip():
        return None
    if not os.getenv("OPENAI_API_KEY") or _openai_pause_reason("embedding") is not None:
        return None
    try:
        from llm_usage import MeteredOpenAI as _OAI2
        _emb = _OAI2(api_key=os.getenv("OPENAI_API_KEY"), timeout=30.0).embeddings.create(
            input=[embedding_text_for_query(query)],
            model=_model("embedding"),
        ).data[0].embedding
        return "[" + ",".join(str(x) for x in _emb) + "]"
    except Exception as _e:
        _pause_after_llm_error(_e, role="embedding")
        logger.warning(f"_embed_query_vector: {_e}")
        return None


def _fetch_fulltext_excerpts(top_ids: list, query_emb: str | None,
                             char_cap: int, chunks_per_doc: int) -> dict:
    """Pour chaque doc, concatène ses chunks `fulltext_section` les PLUS PERTINENTS
    à la requête (cosinus sur l'embedding déjà stocké du chunk), jusqu'à `char_cap`.
    Dépenser le budget de tokens sur les passages pertinents (méthodes/résultats)
    plutôt que sur les premiers caractères (souvent l'intro) : meilleure profondeur
    à coût égal. Repli sur l'ordre du document (par id) pour les docs dont les chunks
    ne sont pas (encore) embeddés, ou si aucun embedding de requête n'est disponible."""
    result: dict = {}
    if not top_ids:
        return result
    # 1) Sélection par pertinence (nécessite un embedding de requête + chunks embeddés)
    if query_emb is not None:
        try:
            with engine.connect() as conn:
                rows = conn.execute(text("""
                    SELECT document_id, string_agg(content, E'\n\n' ORDER BY rn) AS fulltext
                    FROM (
                        SELECT document_id, content,
                               ROW_NUMBER() OVER (PARTITION BY document_id
                                   ORDER BY embedding <=> CAST(:qemb AS vector)) AS rn
                        FROM document_chunk
                        WHERE document_id = ANY(CAST(:ids AS bigint[]))
                          AND chunk_type = 'fulltext_section'
                          AND embedding IS NOT NULL
                          AND content IS NOT NULL AND length(TRIM(content)) > 0
                    ) ranked
                    WHERE rn <= :cpd
                    GROUP BY document_id
                """), {"ids": top_ids, "qemb": query_emb, "cpd": chunks_per_doc}).mappings().fetchall()
            result = {r["document_id"]: (r["fulltext"] or "")[:char_cap] for r in rows}
        except Exception as _e:
            logger.warning(f"_fetch_fulltext_excerpts relevance: {_e}")
    # 2) Repli par ordre de document pour les docs sans résultat pertinent.
    _missing = [i for i in top_ids if i not in result]
    if _missing:
        try:
            with engine.connect() as conn:
                rows = conn.execute(text("""
                    SELECT document_id, string_agg(content, E'\n\n' ORDER BY id) AS fulltext
                    FROM document_chunk
                    WHERE document_id = ANY(CAST(:ids AS bigint[]))
                      AND chunk_type = 'fulltext_section'
                      AND content IS NOT NULL AND length(TRIM(content)) > 0
                    GROUP BY document_id
                """), {"ids": _missing}).mappings().fetchall()
            for r in rows:
                result[r["document_id"]] = (r["fulltext"] or "")[:char_cap]
        except Exception as _e:
            logger.warning(f"_fetch_fulltext_excerpts fallback: {_e}")
    return result


def _get_above_threshold_articles(scenario_id: str, threshold: float | None = None,
                                  include_fulltext: bool = False,
                                  fulltext_query: str | None = None,
                                  fulltext_top_docs: int = 25,
                                  fulltext_char_cap: int = 2500,
                                  fulltext_chunks_per_doc: int = 5,
                                  full_rows: int | None = None,
                                  require_pico: bool = False,
                                  limit: int | None = None) -> list[dict]:
    """
    Retourne les articles au-dessus du seuil de similarité OU validés humainement.
    Priorité : included > similarity_score >= threshold > autres.

    include_fulltext=True attache à chaque article un champ `fulltext` : un extrait
    du TEXTE INTÉGRAL (chunks `fulltext_section`) pour les `fulltext_top_docs` plus
    pertinents. Quand `fulltext_query` est fourni, on choisit par doc les
    `fulltext_chunks_per_doc` chunks les PLUS PERTINENTS à cette requête (et non les
    premiers), plafonné à `fulltext_char_cap` caractères - le budget de tokens est
    ainsi dépensé sur les passages utiles. Les documents sans texte intégral gardent
    `fulltext=""` (title+abstract seuls).

    `full_rows=N` : TOUS les articles pertinents sont renvoyés (ids, année, statut,
    devis, `has_pico`… - de quoi compter et prendre l'empreinte du corpus) mais seuls
    les N premiers portent `abstract` et `pico_json`. Les générateurs LLM n'utilisent
    que 20 à 30 articles : charger 25 000 résumés + PICO (120 Mo) pour en lire 30 était
    inutile, et ces générateurs tournent en parallèle. `require_pico=True` restreint
    aux articles disposant d'un PICO extrait.

    `limit=N` : les N PREMIERS articles pertinents seulement, dans le même ordre. Un appelant
    qui n'en lit que 25 recevait toutes les lignes du sous-ensemble pour les couper ensuite
    (audit A6-24) ; la question « y en a-t-il un ? » a son propre EXISTS
    (`_has_above_threshold_articles`).
    """
    if threshold is None:
        threshold = _get_scenario_threshold(scenario_id)
    _fr = -1 if full_rows is None else max(0, int(full_rows))
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT id, title, year, journal, authors, doi, study_design, citation_count,
                   screening_status, quality_score, similarity_score, has_pico,
                   CASE WHEN :fr < 0 OR rn <= :fr THEN abstract END AS abstract,
                   CASE WHEN :fr < 0 OR rn <= :fr THEN pico_json END AS pico_json
            FROM (
                -- `study_design` est le devis RÉSOLU, par l'expression partagée : deux
                -- passes indépendantes écrivent un devis depuis le même résumé (PICO et
                -- métadonnées), et chacune se tait parfois en écrivant un marqueur.
                -- Lire la seule colonne laissait 61 % du corpus HPAI sans devis pour la
                -- notation des affirmations, pendant que le profil de preuve, juste à
                -- côté, en classait 95 % : une étude transversale de 65 622 travailleurs
                -- exposés soutenait une affirmation marquée « Non évaluée », trois
                -- lignes sous un profil qui la classait en certitude faible.
                SELECT ld.id, ld.title, ld.abstract, ld.year, ld.journal, ld.authors, ld.doi,
                       NULLIF({_raw_design('ld')}, '') AS study_design,
                       ld.pico_json, ld.citation_count,
                       {screening_status_sql('ld', 'asn')} AS screening_status,
                       ld.quality_score, asn.similarity_score,
                       (ld.pico_json IS NOT NULL) AS has_pico,
                       -- MÊME ordre que l'onglet Corpus, par la fonction partagée : la
                       -- docstring de l'export promettait « le même ensemble et le même
                       -- ordre », et en livrait un troisième.
                       ROW_NUMBER() OVER (ORDER BY
                           {relevance_order_sql('ld', 'asn', ':threshold')}) AS rn
                FROM literature_document ld
                JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
                -- La porte de pertinence, appelée et non recopiée : jamais un doublon,
                -- jamais un article exclu par un relecteur, sinon inclus à la main OU
                -- au-dessus des deux seuils. Un article non scoré compte pour 0.
                --
                -- Et RIEN d'autre : un filtre `project_context = 'literev'` vivait ici, et
                -- nulle part ailleurs. Les compteurs, la PRISMA, les graphes, les
                -- découpages et le double aveugle comptaient pertinent un article d'un
                -- autre contexte que ce chargeur, donc les exports et les extractions,
                -- ne rendaient jamais. « Pertinent » veut dire la même chose partout.
                WHERE {relevant_gate_sql('ld', 'asn', ':threshold')}
                  {"AND ld.pico_json IS NOT NULL" if require_pico else ""}
            ) ranked
            ORDER BY rn
            LIMIT :lim
        """), {"sid": scenario_id, "threshold": threshold, "fr": _fr,
               # NULL en LIMIT = pas de limite : le défaut rend tout le sous-ensemble.
               "lim": max(0, int(limit)) if limit is not None else None}).mappings().fetchall()
    articles = [dict(r) for r in rows]
    if include_fulltext and articles:
        _top_ids = [a["id"] for a in articles[:fulltext_top_docs]]
        _qemb = _embed_query_vector(fulltext_query) if fulltext_query else None
        _ft = _fetch_fulltext_excerpts(_top_ids, _qemb, fulltext_char_cap, fulltext_chunks_per_doc)
        for a in articles:
            a["fulltext"] = _ft.get(a["id"], "")
    return articles


def _has_above_threshold_articles(scenario_id: str, threshold: float | None = None) -> bool:
    """Le sous-ensemble pertinent a-t-il au moins un article ? Un EXISTS sur la porte
    partagée, là où l'on chargeait toutes ses lignes pour tester si la liste était vide
    (audit A6-24). La même porte que `_get_above_threshold_articles`, donc la même réponse
    que `bool(_get_above_threshold_articles(...))`."""
    if threshold is None:
        threshold = _get_scenario_threshold(scenario_id)
    with engine.connect() as conn:
        return bool(conn.execute(text(f"""
            SELECT EXISTS (
                SELECT 1
                FROM literature_document ld
                JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
                WHERE {relevant_gate_sql('ld', 'asn', ':threshold')})
        """), {"sid": scenario_id, "threshold": threshold}).scalar())


def _evidence_fingerprint(doc_ids: list, threshold: float | None, lang: str | None, ctx: str) -> str:
    """Empreinte du corpus pertinent d'un scénario : hash de l'ensemble ORDONNÉ des
    IDs de documents + seuil + langue + version de contexte. Sert de clé de cache
    « ne pas régénérer si le corpus n'a pas changé » pour l'Evidence Brief et les
    Variables (seuil et langue inclus : un brief FR ne doit pas être resservi pour
    une requête EN, ni un corpus au seuil 0.45 pour un seuil 0.60)."""
    import hashlib
    _ids = "|".join(str(i) for i in sorted(doc_ids))
    _key = f"{ctx}|thr={threshold}|lang={(lang or 'fr').lower()[:2]}|{_ids}"
    return hashlib.sha256(_key.encode("utf-8")).hexdigest()


def _scenario_and_query(scenario_id: str) -> tuple[dict[str, Any], str]:
    """(the scenario's row, the query its articles are scored against). 404 when the scenario
    does not exist. The two score threads each looked it up (audit A3-30)."""
    row = _get_user_scenario_or_404(scenario_id)
    return row, row["query"]


def _score_scenario(scenario_id: str, job_id: str, query: str,
                    missing_only: bool) -> tuple[int, dict[str, Any]]:
    """The cosine phase of a scoring job, written once for its two threads, the rescore
    asked by hand (`trigger_rerank`) and the automatic one (`_maybe_autorerank`), which each
    held a copy (audit A3-30). The job says `cosine`; the documents without a summary chunk
    get one, so they become searchable; then the articles are scored, each batch a sign of
    life of the job (audit A3-05). `missing_only`: the articles still without a score, and
    nothing is forgotten or recorded. Otherwise every article, and the full passes are
    forgotten first and recorded after, so the automatic passes that follow only fill what
    is missing (the question's vector is kept, see `forget_score_passes`).
    (articles scored, the pass's report)."""
    report: dict[str, Any] = {}
    _rerank_job_update(scenario_id, job_id, phase="cosine")
    _backfill_title_abstract_chunks(scenario_id)  # docs sans chunk résumé -> searchable

    def _beat(p: dict) -> None:
        _rerank_job_update(scenario_id, job_id, phase="cosine", **p)

    if missing_only:
        n = _run_semantic_rerank_inline(scenario_id, query, report=report, missing_only=True,
                                        progress=_beat)
    else:
        forget_score_passes(scenario_id)
        n = _run_semantic_rerank_inline(scenario_id, query, report=report, progress=_beat)
        note_full_score_pass(scenario_id, query, "semantic", scored_sha=report.get("scored_query_sha"))
    return n, report


@app.post("/scenarios/{scenario_id}/rerank")
def trigger_rerank(scenario_id: str, missing_only: bool = False,
                   _: None = Depends(require_api_key)) -> dict[str, Any]:
    """
    Déclenche le scoring sémantique post-ingestion pour un scénario.
    """
    import threading

    _row, query = _scenario_and_query(scenario_id)

    job_id = _claim_rerank_job(scenario_id)
    if job_id is None:
        # L'écran affichait « Lancement du scoring... » et attendait un « done » qui
        # pouvait ne venir que des heures plus tard : il reçoit maintenant l'avancement du
        # scoring en cours, et peut le dire.
        return {"status": "already_running", "scenario_id": scenario_id,
                "job": {k: v for k, v in (_RERANK_JOBS.get(scenario_id) or {}).items()
                        if k != "job"}}

    def _run():
        try:
            # `missing_only` : les articles encore sans score cosinus, et eux seuls : c'est le
            # seul passage à la demande qui les note. Il sautait toute la phase cosinus et
            # lançait le seul cross-encoder, donc ne faisait rien quand celui-ci est éteint
            # (audit A3-02). Sinon, un rescore demandé à la main refait TOUT, et le dit.
            n, _cos = _score_scenario(scenario_id, job_id, query, missing_only)
            # Recalcul COMPLET : après le cosinus, relancer AUSSI le cross-encoder Cohere
            # sur le sous-ensemble pertinent - sinon « Recalculer scores » ne rafraîchissait
            # que le cosinus et les rerank_score restaient figés/partiels.
            _rerank_job_update(scenario_id, job_id, phase="rerank", updated=n,
                               **_cosine_entry(_cos))
            _ce: dict[str, Any] = {"scored": 0, "candidates": 0, "batches_failed": 0,
                                   "skipped_no_key": 0}
            if not CROSS_ENCODER_ENABLED:
                # Éteint : rien à balayer, rien à appeler, et le statut final le dit
                # (`rerank_disabled`) au lieu de lire l'extinction comme un refus.
                _ce["skipped_disabled"] = 1
            else:
                try:
                    _ce = _run_cross_encoder_rerank(
                        scenario_id, query, only_missing=missing_only,
                        progress=lambda p: _rerank_job_update(
                            scenario_id, job_id, phase="rerank",
                            reranked=p.get("scored", 0), rerank_candidates=p.get("candidates", 0),
                            rerank_batches_ok=p.get("batches_ok", 0),
                            rerank_batches_failed=p.get("batches_failed", 0),
                            rerank_last_error=p.get("last_error")))
                    if not missing_only and not _ce.get("stopped") and not _ce.get("skipped_no_key"):
                        note_full_score_pass(scenario_id, query, "rerank", scored_sha=_ce.get("scored_query_sha"))
                    logger.info(f"Rerank manuel {scenario_id}: {n} cosinus + {_ce['scored']} cross-encoder.")
                except Exception as _ece:
                    logger.warning(f"cross-encoder (recalcul manuel) {scenario_id}: {_ece}")
                    _ce["stopped"] = f"{type(_ece).__name__}: {_ece}"
            _maps_follow_rerank(scenario_id, _ce)
            # Le job disait « done » avec le seul compte du cosinus, quoi qu'ait fait le
            # cross-encoder : un échec total ressortait identique à un succès. Il porte
            # maintenant les deux, dit si des lots ont échoué, et pourquoi il s'est arrêté.
            _rerank_job_finish(scenario_id, job_id, _rerank_final_entry(n, _ce, _cos))
        except Exception as e:
            # Sans ce filet, une exception laisse le job en "running" pour toujours
            # (→ "already_running" + badge "recalcul en cours" figé jusqu'au restart).
            logger.error(f"Rerank job {scenario_id}: {e}", exc_info=True)
            _rerank_job_finish(scenario_id, job_id, {"status": "error", "error": str(e), "updated": 0})

    threading.Thread(target=_run, daemon=True).start()
    return {"status": "started", "scenario_id": scenario_id, "query": query}


def _maps_follow_rerank(scenario_id: str, ce: dict | None) -> None:
    """Des scores de rerank viennent d'être écrits : quand un seuil de rerank est posé, ils
    peuvent faire entrer ou sortir des articles, et ce qui avait été calculé sur l'état
    d'avant est alors périmé (mark_corpus_moved). Seulement alors : un balayage qui ne
    change aucun article de côté ne date rien, comme le scoring cosinus (audit A3-18).
    Mais il les déplace dans l'ordre de pertinence, où le graphe de similarité tire ses
    nœuds : ses caches gratuits sont effacés (`reordered`, `mark_corpus_reordered`)."""
    change = corpus_change((ce or {}).get("crossed_gate"), (ce or {}).get("reordered"))
    if not change:
        return
    try:
        with engine.begin() as _c:
            mark_corpus_change(_c, scenario_id, change)
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"Rerank {scenario_id}: caches dérivés non invalidés ({_e}).")


# ─────────────────────────────────────────────────────────────────────────────
# Essayer une formulation de requête sans rien écrire ni rien repayer
# ─────────────────────────────────────────────────────────────────────────────
# Les deux scores qui décident de la pertinence reçoivent la STRATÉGIE BOOLÉENNE comme
# requête : sur les revues des partenaires, 3 200 caractères de termes MeSH et de synonymes
# entre parenthèses, une fois les tags de champ retirés. Un cross-encoder est entraîné sur
# des questions en langue naturelle ; un plongement s'accommode mieux d'un sac de termes.
# Personne ne pouvait le vérifier : changer la requête voulait dire relancer le scoring de
# tout un corpus, donc payer, écrire, et déplacer le sous-ensemble pertinent.
#
# Cette sonde répond à la question sans rien de tout cela. Elle prend un TEXTE, le plonge
# avec le modèle de production, rend le cosinus de chaque article demandé, éventuellement
# son score de cross-encoder pour le même texte, et la décision du relecteur à côté. Elle
# n'écrit rien, jamais : c'est une mesure, pas une passe.
#: Au-delà, la sonde refuse : elle est faite pour mesurer sur un jeu étiqueté, pas pour
#: reranker un corpus par la bande (ce que fait `POST /rerank`, qui lui est compté).
PROBE_MAX_DOCS = 5_000


class RelevanceProbeIn(BaseModel):
    """Le texte à essayer, et sur quels articles."""
    query: str | None = None          # à défaut, le texte sur lequel ce scénario juge
    ids: list[int] | None = None      # à défaut, les articles que des relecteurs ont tranchés
    cross_encoder: bool = False       # explicite : c'est la seule moitié qui est facturée


@app.post("/scenarios/{scenario_id}/relevance-probe")
def relevance_probe(scenario_id: str, body: RelevanceProbeIn,
                    _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Ce que vaudrait CETTE formulation de la requête, sur ces articles, sans rien écrire.

    Un appel de plongement pour la requête, puis du SQL ; le cross-encoder seulement s'il
    est demandé, et la réponse dit combien de lots il a coûté. Les scores stockés ne sont
    pas touchés : la sonde sert à comparer deux façons de poser la même question avant de
    décider laquelle le pipeline doit poser."""
    row = _get_user_scenario_or_404(scenario_id)
    # À défaut de texte, celui que les deux scores de ce scénario reçoivent RÉELLEMENT :
    # sa question s'il en a une, sinon sa requête. Autrement la mesure « sans rien passer »
    # serait celle d'un texte que le scénario n'utilise plus, et comparer une formulation
    # à la formulation courante ne voudrait plus rien dire.
    query = (body.query if body.query is not None
             else scoring_query_text(scenario_id, row.get("query") or "")).strip()
    if not query:
        raise HTTPException(status_code=400, detail=say("No query to try.", "Aucune requête à essayer."))

    ids = [int(i) for i in (body.ids or [])]
    with engine.connect() as conn:
        if not ids:
            ids = [int(r[0]) for r in conn.execute(text(f"""
                SELECT d.id
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
                WHERE {screening_status_sql('d', 'ars')} IN ('included', 'excluded')
                ORDER BY d.id
            """), {"sid": scenario_id}).all()]
        if len(ids) > PROBE_MAX_DOCS:
            raise HTTPException(status_code=400,
                                detail=say(f"{len(ids)} articles asked for, {PROBE_MAX_DOCS} at most.",
                                           f"{len(ids)} articles demandés, {PROBE_MAX_DOCS} au plus."))
        if not ids:
            return {"scenario_id": scenario_id, "n": 0, "articles": [],
                    "message": say("No article decided by a reviewer, and no list given.",
                                   "Aucun article tranché par un relecteur, et aucune liste donnée.")}
        rows = conn.execute(text(f"""
            SELECT d.id, d.title, d.abstract,
                   {screening_status_sql('d', 'ars')} AS status,
                   ars.similarity_score AS stored_cosine, ars.rerank_score AS stored_rerank
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
            WHERE d.id = ANY(CAST(:ids AS bigint[]))
            ORDER BY d.id
        """), {"sid": scenario_id, "ids": ids}).mappings().all()

    out: dict[int, dict[str, Any]] = {
        int(r["id"]): {"id": int(r["id"]), "status": r["status"],
                       "stored_cosine": r["stored_cosine"], "stored_rerank": r["stored_rerank"],
                       "cosine": None, "rerank": None} for r in rows}

    # ── Le cosinus, avec le modèle de production, sans écrire le score ───────
    # La moitié qui échoue n'emporte pas l'autre : sans pgvector (le cas de l'intégration
    # continue) ou sans clé, la sonde rend quand même les décisions et, si on l'a demandé,
    # les scores du cross-encoder, et DIT ce qui lui a manqué.
    qv = _embed_query_vector(query)
    cosine_error: str | None = None
    if not qv:
        # Sans plongement de la requête, la moitié cosinus est vide AVANT tout SQL : la
        # sonde le taisait, et rendait des cosinus à None sans dire pourquoi (audit A3-13).
        cosine_error = _query_embedding_refusal()
    else:
        try:
            with engine.connect() as conn:
                for r in conn.execute(text("""
                    SELECT c.document_id AS id, MAX(1 - (c.embedding <=> CAST(:q AS vector))) AS sim
                    FROM document_chunk c
                    WHERE c.document_id = ANY(CAST(:ids AS bigint[]))
                      AND c.embedding IS NOT NULL AND c.chunk_type = 'title_abstract'
                    GROUP BY c.document_id
                """), {"q": qv, "ids": list(out)}).mappings():
                    if int(r["id"]) in out:
                        out[int(r["id"])]["cosine"] = float(r["sim"])
        except Exception as _e:                              # noqa: BLE001
            cosine_error = redact_keys(str(_e))[:200]
            logger.warning(f"relevance_probe {scenario_id}: cosinus indisponible ({_e})")

    # ── Le cross-encoder, seulement si on l'a demandé, et chiffré ────────────
    ce: dict[str, Any] = {"asked": bool(body.cross_encoder), "scored": 0, "calls": 0,
                          "failed": 0, "last_error": None}
    if body.cross_encoder:
        # La requête passe par la même préparation que le balayage (tags de champ retirés,
        # bornée), sinon la version booléenne mesurée ici ne serait pas celle qui tourne.
        ce_query = rerank_query_text(query)
        scorable = [r for r in rows if has_abstract(r["abstract"])]      # rerank_scorable_sql
        for i in range(0, len(scorable), _RERANK_BATCH):
            batch = scorable[i:i + _RERANK_BATCH]
            failure: dict[str, Any] = {}
            scores = _cohere_rerank(ce_query, [rerank_document_text(b["title"], b["abstract"]) for b in batch],
                                    failure=failure)
            if failure.get("unsent"):
                # Éteint ou sans clé : rien n'est parti, rien n'est compté, et la sonde dit
                # pourquoi. Elle comptait un appel par lot qu'elle n'avait pas fait (A3-13).
                ce["last_error"] = redact_keys(str(failure.get("message") or ""))[:200] or None
                break
            ce["calls"] += 1
            if scores is None or len(scores) != len(batch):
                ce["failed"] += 1
                ce["last_error"] = redact_keys(str(failure.get("message") or ""))[:200] or None
                ce["last_error_code"] = failure.get("code")
                if failure.get("permanent"):
                    break
                continue
            for b, s in zip(batch, scores, strict=True):
                out[int(b["id"])]["rerank"] = float(s)
                ce["scored"] += 1

    return {"scenario_id": scenario_id,
            "query_chars": len(query), "query_head": query[:120],
            "n": len(out),
            "n_cosine": sum(1 for v in out.values() if v["cosine"] is not None),
            "cross_encoder": ce,
            "embedded": bool(qv),
            "cosine_error": cosine_error,
            "articles": list(out.values())}


@app.get("/scenarios/{scenario_id}/rerank/status")
def get_rerank_status(scenario_id: str) -> dict[str, Any]:
    """Statut du job de reranking, ET l'état réel de la couverture en base.

    Le job vit en mémoire, donc tout redémarrage le remet à « idle », et l'API redémarre
    à chaque déploiement. « idle » ne voulait donc pas dire « à jour », il voulait dire
    « je ne me souviens de rien ». Les deux compteurs ci-dessous viennent de la base, en
    UNE instruction, et disent ce qui est vrai maintenant : combien d'articles du corpus
    pourraient porter un score, et combien n'en ont pas. L'interface peut enfin écrire
    sur le bouton ce qu'il va faire.

    Un job « running » sans signe de vie depuis `_RERANK_STALE_S` se lit « stalled » :
    l'écran qui attendait sa fin cesse d'attendre, et un nouveau lancement est permis."""
    out = dict(_RERANK_JOBS.get(scenario_id, {"status": "idle"}))
    out.pop("job", None)
    if out.get("status") == "running" and not _rerank_job_active(scenario_id):
        out["status"] = "stalled"
    try:
        out.update(_rerank_coverage(scenario_id))
        # Et la similarité : les articles qui attendent un score pour pouvoir entrer.
        out["similarity_unscored"] = scenario_unscored_count(scenario_id)
        # Parmi eux, ceux qu'un passage de plus ne sauvera pas : l'API les refuse ou les
        # omet depuis SCORE_MAX_ATTEMPTS essais. Les dire, plutôt que de les laisser dans
        # « en attente d'un score » où ils se lisent comme un travail en cours.
        _failed = scenario_score_failures(scenario_id)
        out["similarity_failed"] = _failed["n"]
        out["similarity_failed_reason"] = _failed["reason"]
        out["similarity_retryable"] = max(0, int(out["similarity_unscored"]) - int(_failed["n"]))
    except Exception as _e:
        logger.warning(f"rerank coverage {scenario_id}: {_e}")
    return out


def _rerank_coverage(scenario_id: str, conn=None) -> dict[str, Any]:
    """Combien d'articles du corpus peuvent porter un score de rerank (`scorable`),
    combien n'en ont pas encore (`missing`), et combien n'en auront jamais faute de
    résumé exploitable (`unscorable`). Une instruction, lue en base."""
    _scorable = rerank_scorable_sql("ld")
    sql = text(f"""
        SELECT COUNT(*) FILTER (WHERE {_scorable})                         AS scorable,
               COUNT(*) FILTER (WHERE ({_scorable})
                                  AND asn.rerank_score IS NULL)            AS missing,
               COUNT(*) FILTER (WHERE NOT ({_scorable}))                   AS unscorable
        FROM article_scenarios asn
        JOIN literature_document ld ON ld.id = asn.document_id
        WHERE asn.scenario_id = :sid AND ld.is_duplicate IS NOT TRUE
    """)
    if conn is None:
        with engine.connect() as _c:
            row = _c.execute(sql, {"sid": scenario_id}).mappings().first() or {}
    else:
        row = conn.execute(sql, {"sid": scenario_id}).mappings().first() or {}
    # Un article sans résumé utilisable ne peut PAS recevoir de score : le dire, plutôt
    # que de laisser croire qu'un lancement de plus le rattrapera. Et quand le
    # cross-encoder est éteint, il n'y a plus de manque du tout : aucun passage ne viendra,
    # donc l'écran ne doit proposer ni compter un rattrapage (`disabled` le dit).
    _missing = int(row.get("missing") or 0)
    return {"scorable": int(row.get("scorable") or 0),
            "missing": 0 if not CROSS_ENCODER_ENABLED else _missing,
            "missing_if_enabled": _missing,
            "disabled": not CROSS_ENCODER_ENABLED,
            "unscorable": int(row.get("unscorable") or 0)}


@app.post("/scenarios/{scenario_id}/rebuild-corpus")
def rebuild_corpus(scenario_id: str, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Reconstruit l'appartenance au corpus (article_scenarios) d'un scénario à
    partir de SA requête booléenne sur la base LOCALE (aucune ré-ingestion live),
    PUIS recalcule les scores (cosinus + cross-encoder).

    Pourquoi : /rerank ne SCORE que les liens article_scenarios EXISTANTS ; il ne
    peut donc rien faire pour un scénario dont le corpus est vide (jamais peuplé,
    ou seulement via l'ancien champ scenario_type). Cette route reconstruit leur
    appartenance puis les score.

    Ce que cela coûte (la sélection se fait en base locale, aucune source n'est
    interrogée), tout dans la tâche de fond, rien dans la requête :
      - un appel au modèle de chat quand le scénario n'a ni stratégie enregistrée ni
        requête booléenne : la stratégie est alors générée depuis sa requête ;
      - l'embedding de la requête, PLUS celui de chaque article du corpus dont le résumé
        n'est pas encore vectorisé (le repli du cosinus, `_run_semantic_rerank_inline`) :
        sur un corpus reconstruit, ce peut être tout le corpus ;
      - le cross-encoder (Cohere, un appel par lot de candidats) quand il est allumé.
    La docstring annonçait « ~1 embedding de requête », et la stratégie était générée
    dans la requête HTTP, avant même de savoir si une reconstruction tournait déjà :
    un second clic payait l'appel pour répondre `already_running` (audit A3-12).
    Suivi via /scenarios/{id}/rerank/status."""
    import threading
    with engine.connect() as _conn:
        row = _conn.execute(
            text("SELECT * FROM user_scenarios WHERE id = :id"), {"id": scenario_id}
        ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail=say(f"Scenario '{scenario_id}' not found",
                                                        f"Scénario '{scenario_id}' non trouvé"))
    row = dict(row)

    # Requête en langage naturel (sert à l'embedding de scoring).
    query = row.get("query") or row.get("name") or ""
    filters = row.get("filters") or {}

    # Requête BOOLÉENNE (définit l'appartenance, sur la base locale). Priorité :
    # stratégie stockée → génération depuis la requête, qui appelle le modèle et se fait
    # donc DANS la tâche, une fois le job réservé.
    _strat = row.get("search_strategy")
    boolean: str | None = None
    if isinstance(_strat, dict) and _strat.get("general"):
        boolean = _strat["general"]
    elif not query:
        raise HTTPException(status_code=422,
                            detail=say("This scenario has no usable query: it cannot be rebuilt.",
                                       "Scénario sans requête exploitable : reconstruction impossible."))

    job_id = _claim_rerank_job(scenario_id)
    if job_id is None:
        return {"status": "already_running", "scenario_id": scenario_id,
                "job": {k: v for k, v in (_RERANK_JOBS.get(scenario_id) or {}).items()
                        if k != "job"}}

    def _run():
        try:
            _boolean = boolean
            if _boolean is None:                               # un appel au modèle, ici
                try:
                    _boolean = _generate_search_strategy(query).get("general") or query
                except Exception:                              # noqa: BLE001 - la requête suffit
                    _boolean = query
            ids = _boolean_corpus_ids(_boolean, filters)       # base LOCALE uniquement
            # Le gel et la dédup datent chacun LEUR mouvement DANS leur transaction
            # (`date_own_move`), lu sur leurs propres lignes : une reconstruction coupée
            # entre l'écriture et la date gardait l'une sans l'autre, et une empreinte du
            # sous-ensemble relevée avant elle datait aussi ce qu'un autre avait déplacé
            # entre-temps. `_undated` passe à [True] quand une date n'a pas pu s'écrire.
            _undated = [False]
            n_corpus = _set_scenario_corpus(scenario_id, ids, undated=_undated)  # fixe l'appartenance
            _n_dup_rows = _dedup_scenario_links(scenario_id, undated=_undated)   # un seul lien / article distinct
            # Les liens qu'un relecteur a jugés, ou ajoutés à la main, restent, même hors
            # de la correspondance locale (_set_scenario_corpus) : ils sont au corpus, et
            # la carte les compte sur leur ligne. La reconstruction les supprimait avec
            # leur décision.
            _kept = _kept_link_counts(scenario_id, ids)
            n_corpus = n_corpus - _n_dup_rows + _kept["reviewed"] + _kept.get("added", 0)
            # L'appartenance a pu changer : un article pertinent RETIRÉ (que le scoring qui
            # suit ne voit pas) laisse les cartes décrire l'ancien corpus, et elles
            # restaient servies jusqu'à 30 jours. C'est la porte qui le dit, et non
            # l'ensemble brut des liens : un lien posé ou retiré hors de la porte ne date
            # rien (audit A3-18). Le scoring périme de nouveau ce qu'il fait entrer.
            # Ici le filet : la date que le gel ou la dédup n'a pas pu écrire.
            date_left_undated(scenario_id, _undated)
            # PRISMA : une reconstruction n'interroge AUCUNE source. Elle rejoue la
            # requête booléenne sur la bibliothèque locale, et ses doublons sont les
            # lignes fusionnées par la dédup.
            #
            # Elle écrasait les chiffres de la dernière VRAIE recherche par une
            # identification à une seule source fabriquée (« db_cache »), et le panneau
            # continuait d'appeler le résultat une recherche : la trace de ce qui avait
            # été interrogé, et de ce qui avait échoué, disparaissait sans retour. On
            # garde donc ce que la dernière recherche avait établi, sous son propre nom.
            _figs = _prisma_identification_figures(
                {}, len(set(ids)), _n_dup_rows, max(0, n_corpus), method="rebuild",
                records_from_library=len(ids), kept_reviewed_links=_kept["reviewed"],
                kept_added_links=_kept.get("added", 0))
            _prev = _load_prisma_identification(scenario_id) or {}
            if _prev.get("method") == "populate":
                _figs["last_search"] = {
                    k: _prev.get(k) for k in (
                        "computed_at", "records_identified", "records_identified_databases",
                        "records_by_source", "source_outcomes", "sources_launched",
                        "sources_searched", "sources_failed", "sources_skipped",
                        "sources_cut_off", "per_source_cap", "federation_incomplete")
                    if _prev.get(k) is not None}
            _store_prisma_identification(scenario_id, _figs)
            _rerank_job_update(scenario_id, job_id, phase="cosine")
            _backfill_title_abstract_chunks(scenario_id)       # chunks résumé manquants
            _cos: dict[str, Any] = {}
            n = _run_semantic_rerank_inline(
                scenario_id, query or _boolean, report=_cos,
                progress=lambda p: _rerank_job_update(scenario_id, job_id, phase="cosine", **p))
            _rerank_job_update(scenario_id, job_id, phase="rerank", updated=n, **_cosine_entry(_cos))
            _ce: dict[str, Any] = {}
            if not CROSS_ENCODER_ENABLED:
                _ce = {"skipped_disabled": 1}          # éteint : rien à balayer, rien à appeler
            else:
                try:
                    _ce = _run_cross_encoder_rerank(                         # Cohere (si clé)
                        scenario_id, query or _boolean,
                        progress=lambda p: _rerank_job_update(
                            scenario_id, job_id, reranked=p.get("scored", 0),
                            rerank_candidates=p.get("candidates", 0),
                            rerank_batches_failed=p.get("batches_failed", 0),
                            rerank_last_error=p.get("last_error")))
                except Exception as _ece:
                    logger.warning(f"rebuild-corpus cross-encoder {scenario_id}: {_ece}")
                    _ce = {"stopped": f"{type(_ece).__name__}: {_ece}"}
            _maps_follow_rerank(scenario_id, _ce)
            _rerank_job_finish(scenario_id, job_id,
                               {**_rerank_final_entry(n, _ce, _cos), "corpus": n_corpus})
            logger.info(f"Rebuild corpus {scenario_id}: {n_corpus} liens, {n} scorés.")
        except Exception as _e:
            _rerank_job_finish(scenario_id, job_id, {"status": "error", "error": str(_e)})
            logger.error(f"Rebuild corpus {scenario_id}: {_e}", exc_info=True)

    threading.Thread(target=_run, daemon=True).start()
    # `boolean` : la requête de l'appartenance quand elle était déjà écrite ; None quand la
    # tâche la génère.
    return {"status": "started", "scenario_id": scenario_id,
            "boolean": str(boolean)[:200] if boolean is not None else None}


def _backfill_title_abstract_chunks(scenario_id: str | None = None) -> int:
    """
    Crée un chunk `title_abstract` (embedding NULL) pour les documents qui ont un
    titre/résumé mais AUCUN chunk title_abstract - typiquement les docs liés depuis
    la base locale sans création de chunk. Le worker d'enrichissement les embed
    ensuite : recherche sémantique au niveau résumé + compteurs réconciliés.
    Idempotent (NOT EXISTS). Si scenario_id est None, traite tout le corpus literev.
    """
    scope = "JOIN article_scenarios ars ON ars.document_id = ld.id AND ars.scenario_id = :sid" if scenario_id else ""
    params = {"sid": scenario_id} if scenario_id else {}
    try:
        with engine.begin() as conn:
            n = conn.execute(text(f"""
                INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type, created_at)
                SELECT DISTINCT ld.id,
                       (SELECT COALESCE(MAX(c2.chunk_index), -1) + 1 FROM document_chunk c2 WHERE c2.document_id = ld.id),
                       btrim(coalesce(ld.title, '') || E'\\n\\n' || coalesce(ld.abstract, '')),
                       'title_abstract', now()
                FROM literature_document ld
                {scope}
                -- The chunker's rule, written once (scenario_store): the indexing card
                -- reads it too, to tell a document still to cut from one never cut.
                WHERE {title_abstract_cuttable_sql('ld')}
                  AND NOT EXISTS (
                      SELECT 1 FROM document_chunk c
                      WHERE c.document_id = ld.id AND c.chunk_type = 'title_abstract'
                  )
            """), params).rowcount
        if n:
            logger.info(f"Backfill title_abstract chunks ({scenario_id or 'global'}): {n} créés (embedding par le worker).")
        return n
    except Exception as e:
        logger.warning(f"Backfill title_abstract chunks {scenario_id}: {e}")
        return 0


# ── Le scoring automatique, réarmé tant qu'il reste des articles sans score ──────
# Il ne passait qu'UNE fois par processus : un statut « done » le bloquait jusqu'au
# redémarrage suivant. Les articles liés ou vectorisés après coup (living review, worker)
# restaient sans score, donc à 0 pour la porte, jusqu'à un pipeline, un redémarrage ou un
# recalcul à la main. Il repasse maintenant tant qu'il reste des articles qu'un passage
# PEUT scorer (`_retryable_unscored`), borné dans le temps : au plus un passage par
# intervalle, et l'intervalle double à chaque passage qui n'avance pas (jusqu'à six
# heures). Jamais une boucle serrée.

#: Délai minimal entre deux passages automatiques sur un même scénario (secondes).
AUTOSCORE_RETRY_S = _env_int("AUTOSCORE_RETRY_S", 600, 60)
_AUTOSCORE_MAX_RETRY_S = 6 * 3600
#: Passages d'affilée sans un article scoré avant de cesser de se réarmer tout seul. La
#: page du corpus peut encore le relancer, à l'intervalle le plus long.
_AUTOSCORE_MAX_STALLS = 8
_AUTOSCORE: dict[str, dict] = {}
_autoscore_lock = threading.Lock()


def score_new_links(scenario_id: str) -> bool:
    """Start the automatic cosine scoring now for the links that wait for a score (an
    article just added by hand, api/additions.py), without the pause between two
    automatic passes: the reviewer who added a paper is looking at the corpus. Returns
    True when a pass was started (not when one is already running, or when OpenAI is not
    configured: the corpus page triggers the next one)."""
    with _autoscore_lock:
        _AUTOSCORE.setdefault(scenario_id, {"interval": AUTOSCORE_RETRY_S, "stalls": 0})["not_before"] = 0.0
    return _maybe_autorerank(scenario_id)


def _schedule_autoscore(scenario_id: str, delay_s: float) -> threading.Timer:
    """Un passage automatique dans `delay_s` secondes (fil démon)."""
    timer = threading.Timer(delay_s, _maybe_autorerank, args=(scenario_id,))
    timer.daemon = True
    timer.start()
    return timer


def _autoscore_note(scenario_id: str, rep: dict) -> None:
    """Après chaque passage de scoring cosinus, automatique ou non : quand le prochain
    passage automatique est permis, et s'il faut le programmer.

    Il est programmé quand le passage a fini PARTIEL (pause OpenAI, lots en échec) et
    qu'il reste des articles scorables : « N sans score, nouvel essai à la fin de la
    pause ». Un passage qui a avancé remet l'intervalle au minimum ; un passage qui n'a
    rien pu faire de ce qu'il restait double le suivant, et au-delà de
    `_AUTOSCORE_MAX_STALLS` passages stériles d'affilée il ne se reprogramme plus."""
    import time as _t
    retryable = int(rep.get("retryable") or 0)
    progressed = int(rep.get("newly_scored") or 0) > 0
    with _autoscore_lock:
        st = _AUTOSCORE.setdefault(scenario_id, {"interval": AUTOSCORE_RETRY_S, "stalls": 0})
        if progressed or retryable == 0:
            st["interval"], st["stalls"] = AUTOSCORE_RETRY_S, 0
        # Pas avant la fin de la pause OpenAI, s'il y en a une.
        delay = max(float(st["interval"]), float(rep.get("retry_after_s") or 0) + 5.0)
        st["not_before"] = _t.time() + delay
        if not progressed and retryable > 0:
            st["interval"] = min(_AUTOSCORE_MAX_RETRY_S, st["interval"] * 2)
            st["stalls"] += 1
        timer = st.get("timer")
        if (rep.get("partial") and retryable > 0 and st["stalls"] <= _AUTOSCORE_MAX_STALLS
                and not (timer is not None and timer.is_alive()) and _openai_configured()):
            st["timer"] = _schedule_autoscore(scenario_id, delay + 1.0)


#: Between two looks at the reviews whose records wait for a score, and how many of them one
#: look starts scoring.
LATE_SCORE_EVERY_S = _env_int("LATE_SCORE_EVERY_S", 600, 60)
_LATE_SCORE_REVIEWS = 3
_late_score_last = [0.0]


def score_late_records(force: bool = False) -> list[str]:
    """Start the cosine scoring of the reviews already ranked that hold records waiting for
    a score; the reviews started. Called by the background worker.

    A record found again with its abstract after the ranking (`_backfill_abstracts_once`) has
    its score erased, since it read the title alone, and nothing gave it another before a
    corpus page was opened: a reviewer who screened in the queue kept "ranking the records"
    in the header, and the record out of the queue and of the PRISMA flow. A review searching
    or running its pipeline is left to it; a pass that got nothing waits its interval
    (`_maybe_autorerank`)."""
    import time as _t
    if not force and _t.time() - _late_score_last[0] < LATE_SCORE_EVERY_S:
        return []
    _late_score_last[0] = _t.time()
    with engine.connect() as conn:
        ids = conn.execute(text(f"""
            SELECT us.id FROM user_scenarios us
            WHERE COALESCE(us.populate_status, '') <> 'running'
              AND COALESCE(us.pipeline_status, '') NOT IN ('running', 'starting')
              AND EXISTS (SELECT 1 FROM article_scenarios s
                          WHERE s.scenario_id = us.id AND s.similarity_score IS NOT NULL)
              AND EXISTS (SELECT 1 FROM article_scenarios asn
                          JOIN literature_document ld ON ld.id = asn.document_id
                          WHERE asn.scenario_id = us.id AND ld.is_duplicate IS NOT TRUE
                            AND {unscored_sql('ld', 'asn')} AND {_scorable_text_sql('ld')}
                            AND {_not_given_up_sql('asn')})
            ORDER BY us.updated_at DESC NULLS LAST, us.id
        """)).scalars().all()
    started: list[str] = []
    for sid in ids:
        if len(started) >= _LATE_SCORE_REVIEWS:
            break
        if _maybe_autorerank(str(sid)):
            started.append(str(sid))
    if started:
        logger.info(f"late records: scoring started in {len(started)} reviews of {len(ids)}")
    return started


def _openai_configured() -> bool:
    """Ce processus peut-il appeler OpenAI ? Sans clé, ou avec OPENAI_ENABLED=0, un nouvel
    essai programmé ne pourrait pas réussir avant un redémarrage, qui relance de toute façon
    le scoring : rien n'est programmé (la page du corpus peut encore le relancer)."""
    if not os.getenv("OPENAI_API_KEY"):
        return False
    try:
        import llm_usage
        return bool(llm_usage.openai_enabled())
    except Exception:                                        # noqa: BLE001
        return True


def _scenario_is_busy(meta: dict | None) -> bool:
    """Vrai tant que le populate ou le pipeline du scénario tourne : ils scorent eux-mêmes
    à leur fin, une passe lancée à côté refait leur travail sur un corpus à moitié ramené."""
    if not meta:
        return False
    return (meta.get("populate_status") == "running"
            or meta.get("pipeline_status") in ("running", "starting"))


def _maybe_autorerank(scenario_id: str) -> bool:
    """
    Lance le scoring sémantique en arrière-plan quand des articles du scénario attendent
    un score qu'un passage peut leur donner (auto-score), et complète au passage les chunks
    title_abstract manquants (recherche + compteurs). Pas plus d'un passage par intervalle
    (cf. _autoscore_note). Renvoie True si lancé.
    """
    import threading
    import time as _t

    if not may_spend():
        # A read-only key reads the page as it is: the scoring pass is paid, and writes.
        return False
    # `_job_is_active`, comme les autres gardes : lire `status == "running"` nu
    # traitait une entrée laissée par un fil tué au redémarrage comme vivante (donc
    # blocage définitif), et une entrée POSÉE SANS HORODATAGE comme morte (donc un
    # second scoring concurrent du même scénario).
    if _rerank_job_active(scenario_id):
        return False
    if _t.time() < (_AUTOSCORE.get(scenario_id) or {}).get("not_before", 0.0):
        return False
    try:
        meta, query = _scenario_and_query(scenario_id)
        if not query:
            return False
        # Une LECTURE (la page du corpus appelle ceci à chaque affichage) ne lance pas un
        # scoring à côté d'un populate ou d'un pipeline en cours : la passe partait pendant
        # la fédération, en concurrence avec eux pour la base et le quota, sur un corpus
        # qui n'était pas encore là.
        if _scenario_is_busy(meta):
            return False
        if _retryable_unscored(scenario_id) == 0:
            # Rien qu'un passage puisse scorer : pas de job, et pas de nouvelle lecture
            # avant l'intervalle (la page du corpus appelle ceci à chaque affichage).
            with _autoscore_lock:
                _AUTOSCORE.setdefault(scenario_id, {"interval": AUTOSCORE_RETRY_S, "stalls": 0})[
                    "not_before"] = _t.time() + AUTOSCORE_RETRY_S
            return False
    except Exception:
        return False

    job_id = _claim_rerank_job(scenario_id)
    if job_id is None:
        return False

    def _run():
        try:
            n, _cos = _score_scenario(scenario_id, job_id, query, missing_only=True)
            _rerank_job_finish(scenario_id, job_id, {
                "status": "partial" if _cosine_left_behind(_cos) else "done", "updated": n,
                **_cosine_entry(_cos)})
            logger.info(f"Auto-rerank {scenario_id}: {n} articles scorés.")
        except Exception as e:
            logger.warning(f"Auto-rerank {scenario_id}: {e}")
            _rerank_job_finish(scenario_id, job_id, {"status": "error", "error": str(e)})

    threading.Thread(target=_run, daemon=True).start()
    return True


#: Les colonnes JSON volumineuses de `scenario_settings`, dont /settings n'indique que
#: la PRÉSENCE. La liste en oubliait cinq, et notamment les trois plus grosses : une
#: lecture de deux flottants rapatriait 208 776 octets sur le scénario HPAI, dont
#: 122 863 de projection SEIR, 63 672 de carte des concepts et 38 924 de traductions.
#: Toute colonne JSON de cette table y appartient : si une nouvelle est ajoutée sans
#: être listée, elle repart dans chaque ouverture de page (cf. test_scenario_payload_sizes).
_SETTINGS_BLOB_COLUMNS = ("evidence_brief_json", "evidence_brief_llm_json",
                          "variables_json", "variables_proposal_json",
                          "variables_i18n", "clustering_json", "knowledge_graph_json",
                          "concept_graph_json", "seir_projection_json", "seir_observed_json",
                          "codebook_json", "recommended_actions_json", "extraction_request",
                          "concept_request", "study_card_request", "analysis_json", "rob_request")


def _blob_key(column: str) -> str:
    """La clé servie pour une colonne JSON. Le suffixe `_json` était retiré par une
    coupe de cinq caractères, ce qui mutilerait `variables_i18n` en `variables_`."""
    return column[:-5] if column.endswith("_json") else column


#: Les types des colonnes JSON de `scenario_settings` : jamais servies par /settings.
_JSON_COLUMN_TYPES = ("json", "jsonb")


def _settings_columns(conn) -> list[tuple[str, str]]:
    """Les colonnes VIVANTES de `scenario_settings` (nom, type), lues dans le catalogue.
    La table reçoit ses colonnes de plusieurs modules, au démarrage ou à leur première
    utilisation : une liste écrite ici en nommerait une qui manque sur une base, et la
    lecture répondrait 500. Une lecture de `pg_attribute` par son OID, sans coût."""
    return [(str(r[0]), str(r[1])) for r in conn.execute(text("""
        SELECT a.attname, format_type(a.atttypid, a.atttypmod)
        FROM pg_attribute a
        WHERE a.attrelid = to_regclass('scenario_settings') AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum
    """)).all()]


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _blob_present_sql(column: str, typ: str) -> str:
    """Le drapeau « en cache » d'une colonne JSON, calculé DANS la base : la valeur ne
    voyage pas (`jsonb_typeof(col) IS NOT NULL`, audit A3-25). Il garde le sens du
    `bool(valeur)` qu'il remplace : NULL, le null JSON et un objet, une liste ou une
    chaîne vides ne sont pas un artefact en cache."""
    col = f"ss.{_quote_ident(column)}"
    if typ not in _JSON_COLUMN_TYPES:
        return f"COALESCE({col} IS NOT NULL AND CAST({col} AS text) <> '', FALSE)"
    v = col if typ == "jsonb" else f"CAST({col} AS jsonb)"
    return (f"COALESCE(jsonb_typeof({v}) IS NOT NULL AND jsonb_typeof({v}) <> 'null'"
            f" AND {v} NOT IN ('{{}}'::jsonb, '[]'::jsonb, '\"\"'::jsonb), FALSE)")


@app.get("/scenarios/{scenario_id}/settings")
def get_scenario_settings(scenario_id: str) -> dict[str, Any]:
    """Retourne les paramètres du scénario (seuil, dates de génération, variables validées).

    Les artefacts JSON en cache (brief, variables, clustering, graphe, actions) ne sont
    PAS renvoyés : chacun a son endpoint. Avec `SELECT *`, la page scénario téléchargeait
    à chaque ouverture, pour lire un seul seuil, le clustering complet et le graphe de
    connaissances (2,5 Mo pour 25 000 articles). Seule leur présence est indiquée, et elle
    est calculée DANS la base : la requête ne lit que les colonnes scalaires et, pour
    chaque colonne JSON, un booléen (audit A3-25). Le `SELECT *` les faisait encore sortir
    de la base à chaque ouverture de page, pour les jeter dans Python.

    `similarity_threshold` est le seuil EN VIGUEUR (jamais un NULL ni une valeur stockée
    d'office), et `threshold_chosen` dit si une personne l'a réglé : un seuil de départ
    ne se présente pas comme un choix.

    `rerank_threshold` est de même celui EN VIGUEUR, donc 0 quand le cross-encoder est
    éteint ; `rerank_threshold_stored` garde la valeur réglée et `rerank_threshold_dormant`
    dit que les deux diffèrent (`rerank_threshold_view`, la même lecture que le PATCH).
    Trois clés plutôt qu'une parce qu'un curseur qui montre 0,6412 sans filtrer rien, ou
    un 0 qui effacerait de l'écran un réglage que la base porte encore, mentent tous les
    deux."""
    with engine.connect() as conn:
        columns = _settings_columns(conn)
        blobs = [(n, t) for n, t in columns if t in _JSON_COLUMN_TYPES or n in _SETTINGS_BLOB_COLUMNS]
        blob_names = {n for n, _ in blobs}
        scalars = [n for n, _ in columns if n not in blob_names]
        row = None
        if scalars:
            select = ", ".join([f"ss.{_quote_ident(n)}" for n in scalars]
                               + [f"{_blob_present_sql(n, t)} AS {_quote_ident('has:' + n)}"
                                  for n, t in blobs])
            row = conn.execute(text(f"""
                SELECT {select} FROM scenario_settings ss WHERE ss.scenario_id = :sid
            """), {"sid": scenario_id}).mappings().first()
    info = scenario_threshold_info(scenario_id)
    if not row:
        return {
            "scenario_id": scenario_id,
            "similarity_threshold": info["threshold"],
            "threshold_chosen": False,
            "similarity_threshold_set_at": None,
            **rerank_threshold_view(None),
            "double_blind_below_sample": 0,
            "screening_by_threshold": False,
            "screening_by_threshold_at": None,
            "brief_generated_at": None,
            "variables_validated": False,
            "variables_generated_at": None,
            "cached": {_blob_key(c): False for c in _SETTINGS_BLOB_COLUMNS},
        }
    out = {k: v for k, v in dict(row).items() if not k.startswith("has:")}
    out["similarity_threshold"] = info["threshold"]
    out["threshold_chosen"] = info["chosen"]
    # NULL en base veut dire « jamais réglé », et la porte le lit comme 0. L'interface doit
    # lire la même chose, sans quoi le curseur s'afficherait vide sur un corpus non filtré.
    out.update(rerank_threshold_view(out.get("rerank_threshold")))
    out["double_blind_below_sample"] = int(out.get("double_blind_below_sample") or 0)
    # The threshold declared as the screening (scenario_store.screening_by_threshold_at): the
    # flag the steps read, beside its date.
    out["screening_by_threshold"] = out.get("screening_by_threshold_at") is not None
    out["cached"] = {_blob_key(n): bool(row[f"has:{n}"]) for n, _ in blobs}
    return out


def _corpus_already_ingested(scenario_id: str) -> bool:
    """Ce scénario a-t-il DÉJÀ ses articles ? Vrai quand la recherche s'est terminée et
    que le corpus n'est pas vide.

    C'est la condition pour qu'un seuil déclenche une reconstruction : sur un scénario
    jamais peuplé, le pipeline commencerait par l'ÉTAPE D'INGESTION, c'est-à-dire par
    interroger les sources. Appliquer un seuil ne lance pas une recherche, jamais.
    Ne lève pas : en cas de doute, on ne lance rien."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text("""
                SELECT us.populate_status AS st,
                       EXISTS (SELECT 1 FROM article_scenarios a
                               WHERE a.scenario_id = us.id) AS has_links
                FROM user_scenarios us WHERE us.id = :sid
            """), {"sid": scenario_id}).mappings().fetchone()
        return bool(row and row["has_links"] and (row["st"] or "") == "done")
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"_corpus_already_ingested {scenario_id}: {_e}")
        return False


def _reading_waits_for_the_threshold(scenario_id: str) -> bool:
    """The paid steps wait for a person to choose the threshold (`pipeline_enrich_gate`). Read
    before the choice is written; in doubt, yes: a pass too many only finds little left to do."""
    from .scenario_store import pipeline_enrich_gate, pipeline_enrich_scope
    try:
        return bool(pipeline_enrich_gate(scenario_id, pipeline_enrich_scope())["waits"])
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"_reading_waits_for_the_threshold {scenario_id}: {e}")
        return True


@app.patch("/scenarios/{scenario_id}/settings")
def update_scenario_settings(scenario_id: str, payload: dict[str, Any],
                             lang: str | None = None,
                             _: None = Depends(require_api_key),
                             request: Request = None) -> dict[str, Any]:
    """Met à jour les paramètres du scénario (seuil, variables validées, etc.).

    Régler `similarity_threshold` est un CHOIX, daté (`similarity_threshold_set_at`) : le
    seuil cesse alors d'être « par défaut, non choisi » dans les rapports et les exports.
    `double_blind_below_sample` règle l'échantillon d'audit du double aveugle (0 l'éteint).
    `screening_by_threshold` (a boolean) declares that the relevance threshold IS the title and
    abstract screening, or takes the declaration back (scenario_store.screening_by_threshold_at).
    Declared on a threshold nobody chose, it is refused (409): the threshold would then decide
    the review on a starting value that no one set. It moves nothing: the relevant subset is the
    same with or without it, so no cache is forgotten and no pipeline is launched.
    Both choices keep their author (`similarity_threshold_set_by`, `screening_by_threshold_by`,
    as `actor_of` names it): PRISMA names who set the threshold its automation exclusions read."""
    from .double_blind import AUDIT_SAMPLE_MAX              # lazy: même ordre que les autres
    # Un identifiant inconnu est un 404, pas une ligne de réglages créée pour rien : la
    # route acceptait n'importe quel id, insérait sa ligne et répondait « updated ».
    _get_user_scenario_or_404(scenario_id)
    allowed = {"similarity_threshold", "rerank_threshold", "variables_json", "variables_validated",
               "double_blind_below_sample", "screening_by_threshold"}
    updates = {k: v for k, v in payload.items() if k in allowed}
    if not updates:
        raise HTTPException(status_code=422, detail=say("No valid field to update",
                                                        "Aucun champ valide à mettre à jour"))
    # Les deux seuils bornent un score, et un score hors de [0, 1] ne veut rien dire. Sans
    # cette garde, un 45 tapé pour 0.45 vidait le corpus sans un mot d'explication.
    for _k in ("similarity_threshold", "rerank_threshold"):
        if _k in updates:
            try:
                _v = float(updates[_k])
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail=say(f"{_k} must be a number",
                                                                f"{_k} doit être un nombre")) from None
            if not (0.0 <= _v <= 1.0):
                raise HTTPException(status_code=422, detail=say(f"{_k} must be between 0 and 1",
                                                                f"{_k} doit être compris entre 0 et 1"))
            updates[_k] = _v
    if "double_blind_below_sample" in updates:
        try:
            _n = int(updates["double_blind_below_sample"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=say("double_blind_below_sample must be an integer",
                                                            "double_blind_below_sample doit être un entier")) from None
        if not (0 <= _n <= AUDIT_SAMPLE_MAX):
            raise HTTPException(status_code=422, detail=say(
                f"double_blind_below_sample must be between 0 and {AUDIT_SAMPLE_MAX}",
                f"double_blind_below_sample doit être compris entre 0 et {AUDIT_SAMPLE_MAX}"))
        updates["double_blind_below_sample"] = _n
    if "screening_by_threshold" in updates:
        _by = updates.pop("screening_by_threshold")
        if not isinstance(_by, bool):
            raise HTTPException(status_code=422, detail=say("screening_by_threshold must be true or false",
                                                            "screening_by_threshold doit valoir true ou false"))
        # Chosen in this very request counts: the threshold and the declaration can go together.
        if _by and "similarity_threshold" not in updates and not scenario_threshold_info(scenario_id)["chosen"]:
            raise HTTPException(status_code=409, detail=say(
                "Choose the relevance threshold first: it decides which records the review keeps.",
                "Choisissez d'abord le seuil de pertinence : c'est lui qui décide des notices que la revue garde."))
        # A timestamp column: NOW() when declared, NULL when taken back. Written as SQL below,
        # never as a value, so the column keeps its type.
        updates["screening_by_threshold_at"] = _by

    # Un champ DORMANT n'est pas un déplacement : le cross-encoder éteint, `rerank_threshold`
    # ne découpe rien (cf. cross_encoder_enabled), donc l'enregistrer ne doit ni oublier les
    # caches ni relancer le pipeline. La réponse le dit déjà (`rerank_threshold_dormant`).
    # The threshold already in force, applied as it is, is a choice and not a move: the relevant
    # articles are the same, and nothing written from them is out of date. The next action offers
    # to keep the starting value in one click, which must not redo the review.
    kept = ("similarity_threshold" in updates
            and abs(updates["similarity_threshold"] - scenario_threshold_info(scenario_id)["threshold"]) < 1e-9)
    moved = (("similarity_threshold" in updates and not kept)
             or ("rerank_threshold" in updates and CROSS_ENCODER_ENABLED))
    # Too many articles to read without a choice: the last pass ended without its paid steps, and
    # its print says "up to date" (same question, same threshold). This choice is what it awaited.
    awaited = kept and _reading_waits_for_the_threshold(scenario_id)

    with engine.begin() as conn:
        # Upsert
        conn.execute(text("""
            INSERT INTO scenario_settings (scenario_id, updated_at)
            VALUES (:sid, NOW())
            ON CONFLICT (scenario_id) DO NOTHING
        """), {"sid": scenario_id})

        for key, val in updates.items():
            import json as _json
            if isinstance(val, (dict, list)):
                val = _json.dumps(val)
            if key == "screening_by_threshold_at":
                # Declared again, it keeps its first date: the screening was done by the
                # threshold since then, whatever the threshold is now.
                conn.execute(text(f"""
                    UPDATE scenario_settings
                    SET screening_by_threshold_at = {"COALESCE(screening_by_threshold_at, NOW())" if val else "NULL"},
                        screening_by_threshold_by = {"COALESCE(screening_by_threshold_by, :by)" if val else "NULL"},
                        updated_at = NOW()
                    WHERE scenario_id = :sid
                """), {"sid": scenario_id, "by": actor_of(request)})
                continue
            # Le seuil de similarité réglé ici est choisi par une personne : on le date, et
            # on garde qui l'a choisi.
            _set_at = (", similarity_threshold_set_at = NOW(), similarity_threshold_set_by = :by"
                       if key == "similarity_threshold" else "")
            conn.execute(text(f"""
                UPDATE scenario_settings SET {key} = :val{_set_at}, updated_at = NOW()
                WHERE scenario_id = :sid
            """), {"val": val, "sid": scenario_id,
                   **({"by": actor_of(request)} if _set_at else {})})

        # Les artefacts mis en cache sont des FONCTIONS du seuil (clustering, graphe de
        # similarité, carte des concepts) ou du spec (projection SEIR par défaut). Ils
        # n'étaient invalidés par rien : déplacer le curseur de pertinence laissait servir,
        # jusqu'à 30 jours, des visualisations calculées sur un sous-ensemble qui n'existe
        # plus, et une édition du spec laissait une projection issue des anciens paramètres.
        # Le seuil de rerank découpe le corpus exactement comme celui de similarité, donc
        # il périme exactement les mêmes artefacts. L'oublier ici aurait servi un
        # clustering et des actions recommandées calculés sur le corpus d'avant.
        if moved:
            # Les actions recommandées étaient les seules oubliées : elles sont générées
            # sur les articles pertinents ET sur le digest du corpus, mais leur cache
            # n'est indexé que par (scénario, langue). Déplacer le seuil de 0.45 à 0.60
            # continuait donc de servir, indéfiniment, des actions tirées du corpus
            # PRÉCÉDENT, présentées comme celles du corpus actuel. La liste est partagée
            # avec la living review (`mark_corpus_moved`) pour qu'un résultat
            # ajouté demain ne soit pas oublié d'un côté ; mark_corpus_moved
            # l'applique, et oublie aussi le clustering gardé en mémoire.
            mark_corpus_moved(conn, scenario_id)
        if "variables_json" in updates:
            conn.execute(text("""
                UPDATE scenario_settings
                SET seir_projection_json = NULL, seir_projection_generated_at = NULL,
                    variables_i18n = NULL
                WHERE scenario_id = :sid
            """), {"sid": scenario_id})

    # ── Un seuil appliqué REFAIT tout ce qui en dépend, tout de suite ────────────────
    # Le seuil définit le sous-ensemble pertinent, et le sous-ensemble pertinent est
    # l'entrée du texte intégral, du PICO, des métadonnées, du clustering, du graphe de
    # connaissances, du brief, des variables, du modèle et des actions. Jusqu'ici,
    # l'appliquer ne faisait qu'INVALIDER ces artefacts (juste au-dessus) : l'écran
    # repartait vide et attendait que l'utilisateur presse un bouton par onglet. Pire,
    # le pipeline SAUTE ces étapes tant qu'aucun seuil n'est choisi (`waiting_threshold`),
    # et rien ne les reprenait ensuite : un scénario pouvait rester sans brief pour
    # toujours alors que tout était prêt à le produire.
    #
    # La fédération n'est PAS relancée : l'étape d'ingestion d'un corpus déjà peuplé se
    # saute d'elle-même, et les deux scores ne comblent que leurs manques (cf.
    # needs_full_score_pass). Un seuil appliqué coûte donc le texte intégral, le PICO et
    # les générations LLM, c'est-à-dire exactement le travail qu'il rend possible.
    #
    # ET SEULEMENT SUR UN CORPUS DÉJÀ RAMENÉ. Un seuil posé sur un scénario qui n'a
    # jamais été peuplé n'a rien à reconstruire : lancer le pipeline lui ferait faire
    # une RECHERCHE, c'est-à-dire exactement ce que « appliquer un seuil » ne doit
    # jamais déclencher. Le test de la règle est donc l'ingestion, pas le nom du
    # scénario.
    # The fields as the request named them (the declaration is written under its date's name).
    _asked = ["screening_by_threshold" if k == "screening_by_threshold_at" else k for k in updates]
    rebuild = None
    if moved or kept:
        try:
            if _corpus_already_ingested(scenario_id):
                from .scenarios import _launch_full_pipeline  # lazy: ordre de chargement
                rebuild = _launch_full_pipeline(scenario_id, lang=lang,
                                                only_if_changed=not (moved or awaited))
            else:
                rebuild = "no_corpus"
        except Exception as _e:                              # noqa: BLE001 - jamais bloquant
            logger.warning(f"rebuild after threshold {scenario_id}: {_e}")
            rebuild = "error"

    # Retourner l'objet settings complet mis à jour
    with engine.connect() as conn:
        updated_row = conn.execute(text("""
            SELECT scenario_id, rerank_threshold, brief_generated_at, double_blind_below_sample,
                   variables_validated, variables_generated_at, updated_at, screening_by_threshold_at
            FROM scenario_settings WHERE scenario_id = :sid
        """), {"sid": scenario_id}).mappings().first()
    if updated_row:
        # Le seuil EN VIGUEUR et s'il a été choisi, par la même lecture que partout : plus
        # de repli sur un littéral 0.45 qui ne se distinguait pas d'un choix.
        info = scenario_threshold_info(scenario_id)
        return {
            "status": "updated",
            "scenario_id": scenario_id,
            "updated": _asked,
            # Ce que ce changement a relancé derrière : l'écran peut le dire au lieu de
            # laisser croire qu'il ne s'est rien passé.
            "rebuild": rebuild,
            "similarity_threshold": info["threshold"],
            "threshold_chosen": info["chosen"],
            "similarity_threshold_set_at": info["set_at"],
            # En vigueur, stocké, et si les deux diffèrent : la même lecture que le GET
            # (`rerank_threshold_view`), sans quoi l'écran afficherait après un PATCH un
            # seuil que la porte n'applique pas, et le rechargement le contredirait.
            **rerank_threshold_view(updated_row["rerank_threshold"]),
            "double_blind_below_sample": int(updated_row["double_blind_below_sample"] or 0),
            "variables_validated": bool(updated_row["variables_validated"]),
            "screening_by_threshold": updated_row["screening_by_threshold_at"] is not None,
            "screening_by_threshold_at": (updated_row["screening_by_threshold_at"].isoformat()
                                          if updated_row["screening_by_threshold_at"] else None),
            "updated_at": updated_row["updated_at"].isoformat() if updated_row["updated_at"] else None,
        }
    return {"status": "updated", "scenario_id": scenario_id, "updated": _asked,
            "rebuild": rebuild}


# ─── Courbe du seuil : choisir par le NOMBRE d'articles, pas au jugé ─────────
# Le seuil se réglait à l'aveugle (« essayez 0.30, voyez ce que ça donne »). Or les
# scores sont déjà en base : « quel seuil garde 100 articles » est une question à réponse
# exacte, et « combien d'articles rapportant un paramètre ce seuil écarte-t-il » en fait
# un choix défendable dans une section Méthodes. C'est cette seconde colonne qui vaut le
# détour : un seuil justifié par « aucun article mesurant un paramètre n'est exclu »
# s'écrit dans un article, « nous avons pris 0.45 » non.
_CURVE_TARGETS = (25, 50, 100, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 5000)


def _floor4(x: float) -> float:
    """Tronque à 4 décimales VERS LE BAS. Le seuil renvoyé est donc toujours ≤ au score
    de l'article frontière : régler le curseur dessus garde bien ce qu'on a annoncé.
    Arrondir au plus proche pouvait remonter au-dessus du score et couper un article de
    plus que le compte affiché."""
    return math.floor(float(x) * 10000) / 10000


CURVE_SCORES = ("similarity", "rerank")


def _threshold_curve_inputs(scenario_id: str, score: str = "similarity") -> dict[str, Any]:
    """Lit d'un coup ce dont la courbe a besoin : un point par article CANDIDAT, plus les
    compteurs que la courbe ne peut pas déduire.

    Candidat = ni doublon, ni exclu, ni inclus à la main. Les inclus passent QUEL QUE SOIT
    le seuil (c'est la porte de pertinence commune à toute l'app) : ils s'ajoutent donc à
    chaque total sans jamais peser sur le choix du seuil, d'où leur comptage à part.

    `score` choisit la métrique, et les deux ne traitent PAS l'article non scoré pareil,
    parce que la porte ne le traite pas pareil :

      - `similarity` : un article sans score vaut 0, donc il sort dès que le seuil est non
        nul. Il est dans `rows`, à 0.
      - `rerank` : un article sans score n'est pas jugé, donc il reste quel que soit le
        seuil. Il n'est PAS dans `rows`, il rejoint le compte des articles qui passent
        d'office, sans quoi la courbe promettrait une coupe que la base ne ferait pas.

    `unscored_are_kept` dit laquelle des deux règles s'applique, pour que l'interface
    puisse l'écrire au lieu de laisser deviner.

    Le lot candidat passe par l'AUTRE moitié de la porte : une courbe de rerank ne porte
    que sur les articles qui passent déjà le seuil de similarité, et réciproquement. Sans
    cela, le panneau comptait le corpus entier et promettait des coupes que la base
    n'aurait jamais faites."""
    from .param_terms import PARAM_RX, param_terms_join_sql, reports_param_ta_sql   # lazy: chargé après
    if score not in CURVE_SCORES:
        raise HTTPException(status_code=422,
                            detail=say(f"Unknown score: '{score}' (expected: {', '.join(CURVE_SCORES)})",
                                       f"score inconnu : '{score}' (attendu : {', '.join(CURVE_SCORES)})"))
    rerank = score == "rerank"
    col = "ars.rerank_score" if rerank else "COALESCE(ars.similarity_score, 0)"
    raw = "ars.rerank_score" if rerank else "ars.similarity_score"
    # ── L'AUTRE moitié de la porte est déjà appliquée ────────────────────────
    # Le lot candidat était « ni doublon, ni exclu, ni inclus à la main », et rien de
    # plus : le seuil de l'autre score était ignoré. Le panneau annonçait donc, pour le
    # rerank du scénario HPAI, « 640 articles gardés » et « 640 articles candidats » là
    # où toutes les autres surfaces de l'application en lisent 201, et proposait
    # « mettre 0,7144 pour en garder 25 ». Sur un scénario de 6 564 articles, il
    # affirmait qu'aucun seuil de rerank ne pourrait jamais en laisser moins de 6 323.
    #
    # Une courbe de seuil doit montrer ce que CE seuil fait, à partir de ce que l'autre
    # a déjà retenu : c'est exactement ce que la porte calcule.
    other_half = (f" AND COALESCE(ars.similarity_score, 0) >= {scenario_threshold_sql(':sid')}"
                  if rerank else
                  f" AND (ars.rerank_score IS NULL"
                  f" OR ars.rerank_score >= {scenario_rerank_threshold_sql(':sid')})")
    status = screening_status_sql('d', 'ars')
    # ── UNE lecture, trois ensembles ─────────────────────────────────────────
    # Les points de la courbe, les compteurs et les décisions des relecteurs étaient trois
    # requêtes sur le même lot (audit A3-28) : trois balayages, et l'expression régulière
    # des termes de mesure passée sur le titre et le résumé de CHAQUE candidat à chaque
    # appel (4,5 s des 4,9 s d'une courbe sur 41 000 articles, mesure locale). Une seule
    # lecture rend, par article du lot, son score, son statut, s'il a un résumé exploitable
    # et s'il rapporte un paramètre, et les trois ensembles se partagent ici, en Python,
    # par les mêmes règles qu'en SQL. Le « rapporte un paramètre » est le drapeau rangé par
    # article (api/param_terms.py), l'expression régulière seulement pour un article que le
    # drapeau n'a pas encore atteint : la même réponse, sans la relire à chaque fois.
    #
    # Ce que chaque ensemble garde, et qui ne change pas :
    #   - `rows` (un point par CANDIDAT) : ni inclus ni exclu, un résumé exploitable (une
    #     notice sans résumé n'entre par aucun seuil, cf. relevant_gate_sql), et pour le
    #     rerank un score (le non scoré passe d'office, il n'a pas de place sur l'axe) ;
    #   - les compteurs : les inclus à la main (ils passent quel que soit le seuil), et les
    #     non scorés parmi les candidats avec résumé ;
    #   - `decided` (ce que la coupe aurait TROUVÉ) : les articles qu'un relecteur a jugés,
    #     exclus compris, avec un résumé exploitable et, pour le rerank, un score. Ils
    #     passent la porte par leur STATUT quel que soit le seuil : cette colonne MESURE la
    #     coupe en répondant « aurait-elle trouvé ce que la revue a choisi ? », sur le MÊME
    #     lot que `rows` (l'autre moitié de la porte s'applique), sans quoi « gardés 1 019 »
    #     et « retenus trouvés 11 sur 73 » porteraient sur deux ensembles différents.
    with engine.connect() as conn:
        # Le résumé exploitable (`has_abstract_sql`, un TRIM puis une longueur) se lit UNE
        # fois par article : c'est l'expression la plus chère de la ligne après l'expression
        # régulière (200 ms sur 41 000 articles), et la sous-requête la garde en une colonne
        # (OFFSET 0 : sans lui, PostgreSQL remonte la sous-requête et la recalcule partout
        # où `ab` est lu). Le « rapporte un paramètre » n'est lu que pour les candidats : le
        # drapeau, ou l'expression régulière d'un article qu'il n'a pas encore atteint.
        lot = conn.execute(text(f"""
            SELECT x.s, x.unscored, x.st, x.ab,
                   CASE WHEN x.st IS DISTINCT FROM 'included' AND x.st IS DISTINCT FROM 'excluded'
                             AND x.ab
                        THEN {reports_param_ta_sql('x', 'x', ':rx')} END AS p
            FROM (
                SELECT {col} AS s, ({raw} IS NULL) AS unscored, {status} AS st,
                       {has_abstract_sql('d')} AS ab, d.title, d.abstract,
                       pt.rx_version, pt.ta_hash, pt.in_title_abstract
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id
                {param_terms_join_sql('d', 'pt')}
                WHERE ars.scenario_id = :sid
                  AND d.is_duplicate IS NOT TRUE
                  {other_half}
                OFFSET 0
            ) x
            ORDER BY x.s DESC NULLS LAST
        """), {"sid": scenario_id, "rx": PARAM_RX}).all()
    rows: list[tuple[float, bool]] = []
    decided: list[tuple[float, bool]] = []
    included = unscored = 0
    for s_, unscored_, st, ab, p in lot:
        if st == "included":
            included += 1
        elif st != "excluded" and ab:
            if unscored_:
                unscored += 1
            if s_ is not None:
                rows.append((float(s_), bool(p)))
        if (st == "included" or st == "excluded") and ab and s_ is not None:
            decided.append((float(s_), st == "included"))
    return {"rows": rows, "included": included, "unscored": unscored, "decided": decided,
            "score": score, "unscored_are_kept": rerank}


def threshold_curve(rows: list[tuple[float, bool]], included: int = 0, targets=_CURVE_TARGETS,
                    current: float | None = None,
                    decided: list[tuple[float, bool]] = ()) -> list[dict]:
    """La courbe seuil ↔ nombre d'articles gardés. PURE, testable hors base.

    `rows` : (score, rapporte un paramètre) par candidat, DÉCROISSANT. `included` : les
    articles retenus à la main, qui passent quel que soit le seuil et s'ajoutent donc à
    chaque total.

    `decided` : (score, retenu ?) par article qu'un relecteur a JUGÉ. Pour chaque coupe,
    `found` dit combien des articles retenus passeraient sur le seul score, sur `found_of`.
    C'est la seule mesure honnête d'un seuil : « combien des papiers que cette revue a
    choisis cette coupe aurait-elle trouvés ? ». Ces articles passent la porte par leur
    statut, quel que soit le seuil, donc ce n'est pas ce que la coupe retire ; c'est ce
    qu'elle vaut. `found_rejected` fait le pendant sur les articles écartés, de quoi lire
    une densité : 11 retenus et 265 écartés au-dessus d'une coupe, c'est 4 %, à comparer
    au 5 % du lot jugé entier.

    Les ÉGALITÉS empêchent d'atteindre un nombre rond : viser 100 sur un corpus où trente
    articles partagent le score frontière en garde 115, pas 100. Chaque point renvoie donc
    le nombre RÉELLEMENT gardé et `exact`, jamais le nombre demandé reformulé en réponse."""
    n = len(rows)
    if n == 0:
        return []
    total_param = sum(1 for _, p in rows if p)
    # Cumul des articles « à paramètre » : with_parameter_kept au rang i se lit en O(1).
    cum: list[int] = [0] * (n + 1)
    for i, (_, p) in enumerate(rows):
        cum[i + 1] = cum[i] + (1 if p else 0)
    scores = [s for s, _ in rows]
    inc_scores = sorted((s for s, inc in decided if inc), reverse=True)
    exc_scores = sorted((s for s, inc in decided if not inc), reverse=True)

    here = _floor4(current) if current is not None else None

    def _point(thr: float, label: int | None) -> dict:
        # Compté AU SEUIL RENVOYÉ, pas au score brut : le chiffre affiché est celui que
        # donnera le curseur une fois posé là. Tous les ex aequo passent, comme en SQL.
        kept_scored = sum(1 for s in scores if s >= thr)
        kept_param = cum[kept_scored]
        return {
            "threshold": thr,
            "kept": kept_scored + included,
            "kept_scored": kept_scored,
            # « Où j'en suis » est une propriété du point, pas une ligne à part : quand une
            # cible du barème tombe exactement sur le seuil courant, le point n'était
            # ajouté qu'une fois, étiqueté par la cible, et l'interface n'avait plus rien
            # pour dire où était le curseur.
            "is_current": here is not None and thr == here,
            "requested": label,
            # None = « sans objet » (point du seuil courant, personne n'a demandé de
            # nombre) ; False = on a visé et les ex aequo ont fait rater la cible.
            "exact": None if label is None else (kept_scored + included) == label,
            "with_parameter_kept": kept_param,
            "with_parameter_cut": total_param - kept_param,
            # Ce que la coupe aurait trouvé des décisions de la revue. None, et non 0,
            # quand personne n'a encore jugé : « aucune décision » et « aucune trouvée »
            # ne se lisent pas pareil sur un écran.
            "found": sum(1 for s in inc_scores if s >= thr) if inc_scores else None,
            "found_of": len(inc_scores) or None,
            "found_rejected": sum(1 for s in exc_scores if s >= thr) if exc_scores else None,
            "found_rejected_of": len(exc_scores) or None,
        }

    out: list[dict] = []
    seen: set[float] = set()
    # L'ORDRE de `targets` fait la priorité : deux cibles voisines peuvent tomber sur le
    # même seuil (un gros paquet d'ex aequo), et le point ne garde qu'une étiquette. La
    # cible explicitement demandée est donc passée en tête par l'appelant, sans quoi elle
    # se ferait absorber par une cible du barème et ressortirait comme « hors de portée ».
    for t in dict.fromkeys(int(x) for x in targets):
        want = t - included                     # les inclus manuels comptent déjà dedans
        if want < 1 or want > n:
            continue
        thr = _floor4(scores[want - 1])
        if thr in seen:
            continue                            # deux cibles tombent dans le même paquet
        seen.add(thr)
        out.append(_point(thr, t))
    if here is not None and here not in seen:
        seen.add(here)
        out.append(_point(here, None))
    out.sort(key=lambda p: -p["threshold"])
    return out


def _scope_note(scenario_id: str) -> dict[str, Any] | None:
    """Le découpage en vigueur, ou None. Lazy : `subsets` se charge après `relevance`.
    Silencieux en cas d'échec : la courbe reste utile sans cette mise en garde, elle
    n'a pas à tomber avec elle."""
    try:
        from .subsets import scope_state
        st = scope_state(scenario_id)
        return {k: st[k] for k in ("excluded_by_scope", "judged_above_threshold")} if st["narrowed"] else None
    except Exception as e:                                   # pragma: no cover - défensif
        logger.warning(f"threshold-curve scope note {scenario_id}: {e}")
        return None


@app.get("/scenarios/{scenario_id}/threshold-curve")
def get_threshold_curve(scenario_id: str, target: int | None = None,
                        score: str = "similarity") -> dict[str, Any]:
    """« Quel seuil garde N articles ? » - répondu sur les scores réellement en base.

    Aucun échantillonnage et aucun LLM : un point par article candidat, agrégé en
    mémoire. `curve` donne, pour une série de tailles de corpus, le seuil qui les
    approche et ce que ce seuil coûte en articles rapportant un paramètre
    épidémiologique (le seuil se justifie alors par « ce qu'il écarte », pas par
    l'habitude). `target` ajoute une cible libre et la renvoie dans `suggestion`, ou
    `null` si aucun seuil ne l'atteint : `reachable` dit alors ce que le seuil PEUT faire,
    plutôt que de rendre le point voisin en le faisant passer pour la réponse.

    Chaque point dit aussi ce que la coupe AURAIT TROUVÉ : `found` sur `found_of`, les
    articles que les relecteurs ont retenus qui passeraient sur le seul score, et
    `found_rejected` sur ceux qu'ils ont écartés. C'est la seule façon de choisir un seuil
    autrement qu'à l'habitude, et elle répond à la question qu'on se pose vraiment : « ce
    seuil aurait-il trouvé les papiers que cette revue a choisis ? ». Sur le scénario B de
    l'ISS, 1 467 décisions dont 73 retenus, la coupe en vigueur (0,5755) en trouve 11 sur
    les scores STOCKÉS, qui répondent à une requête booléenne, et 43 sur les mêmes articles
    rescorés sur une question : le seuil n'est pas seul en cause, le texte scoré aussi.
    Attention : ces articles passent la porte par leur STATUT quel que soit le seuil, donc
    `found` ne dit pas ce que la coupe retire du corpus pertinent, mais ce qu'elle vaut.

    Ce que la réponse ne cache pas : `unscored` (des articles sans score, comptés 0 comme
    partout ailleurs, donc gardés seulement à seuil 0) et `scoring_in_progress` (la courbe
    bouge encore). Aucun point n'est « exact » par construction : les ex aequo font qu'une
    cible ronde est rarement atteignable, et c'est `kept` qui fait foi."""
    _get_user_scenario_or_404(scenario_id)
    data = _threshold_curve_inputs(scenario_id, score)
    rows, included = data["rows"], data["included"]
    # Ce qui passe quel que soit le seuil : les inclus à la main, plus, pour le rerank,
    # les articles que le rerank n'a pas encore jugés. La courbe les ajoute à chaque
    # point, exactement comme la porte les laissera passer.
    free = included + (data["unscored"] if data["unscored_are_kept"] else 0)
    if score == "rerank":
        current, current_chosen = _get_scenario_rerank_threshold(scenario_id), None
    else:
        # Le seuil de similarité peut n'être qu'un point de départ : la courbe le dit, pour
        # qu'un 0.45 jamais choisi ne se lise pas comme la décision de la revue.
        _info = scenario_threshold_info(scenario_id)
        current, current_chosen = _info["threshold"], _info["chosen"]
    targets = list(_CURVE_TARGETS)
    if target is not None:
        t = int(target)
        if t < 1:
            raise HTTPException(status_code=422, detail=say("target must be a positive integer",
                                                            "target doit être un entier positif"))
        targets.insert(0, t)                    # en tête : elle l'emporte sur le barème
    curve = threshold_curve(rows, free, targets, current, data["decided"])
    out: dict[str, Any] = {
        "scenario_id": scenario_id,
        "score": score,
        "current_threshold": current,
        "current_threshold_chosen": current_chosen,
        "candidates": len(rows),
        "included": included,
        "unscored": data["unscored"],
        # Le point sur lequel les deux courbes diffèrent, écrit plutôt que sous-entendu :
        # un article non scoré sort (similarité) ou reste (rerank).
        "unscored_are_kept": data["unscored_are_kept"],
        "always_kept": free,
        "corpus": len(rows) + free,
        # Ce que le seuil peut atteindre : en deçà de `min`, les articles qui passent
        # d'office passent quoi qu'on fasse ; au-delà de `max`, il n'y a plus d'articles.
        "reachable": {"min": free + 1, "max": len(rows) + free} if rows else None,
        "with_parameter_total": sum(1 for _, p in rows if p),
        # La vérité terrain de CETTE revue, et le taux de base auquel toute coupe se
        # compare : sans lui, « 11 retenus au-dessus du seuil » ne se lit pas.
        "decided": {
            "included": sum(1 for _, inc in data["decided"] if inc),
            "excluded": sum(1 for _, inc in data["decided"] if not inc),
            "total": len(data["decided"]),
        },
        "scoring_in_progress": _rerank_job_active(scenario_id),
        # Une courbe de rerank sur un cross-encoder éteint propose des coupes que la porte
        # ne fera plus : le score est figé à ce qui a été payé, et le seuil se lit 0 partout
        # ailleurs. La courbe reste calculée, pour celui qui rallume et pour la mesure,
        # mais elle le DIT, et l'interface n'offre pas de curseur.
        "disabled": score == "rerank" and not CROSS_ENCODER_ENABLED,
        # Un découpage par clusters ou par concepts ne juge que les articles pertinents AU
        # MOMENT où il est posé. Descendre le seuil sous cette frontière fait donc rentrer
        # des articles que la sélection n'a jamais vus, et la courbe les propose avec le
        # même aplomb que les autres. Elle doit dire à partir d'où elle ment par omission.
        "scope": _scope_note(scenario_id),
        "curve": curve,
    }
    if target is not None:
        # La cible peut être hors de portée (plus grande que le corpus, ou entièrement
        # couverte par les inclus manuels) : on le dit, plutôt que de renvoyer un point
        # voisin en le faisant passer pour la réponse.
        out["suggestion"] = next((p for p in curve if p["requested"] == int(target)), None)
    return out


#: How many records the edge shows on each side of the threshold, at most.
THRESHOLD_EDGE_MAX = 10


@app.get("/scenarios/{scenario_id}/threshold-edge")
def get_threshold_edge(scenario_id: str, at: float = Query(..., ge=0.0, le=1.0),
                       n: int = Query(3, ge=1, le=THRESHOLD_EDGE_MAX)) -> dict[str, Any]:
    """What the similarity threshold `at` does to the screening, next to the saved one.

    The step "Records" sets the threshold; a slider alone said nothing of what it moved
    (Lot C, 10 December 2026). This answers, on the scores in the database, with no LLM:

      - `to_screen` and `to_screen_saved`: the records left to screen at `at` and at the
        saved threshold, the queue of the step "Screening" (`to_screen=true` on the corpus);
      - `entering` and `leaving`: those the move from the saved threshold to `at` adds to
        the queue or takes out of it;
      - `decided_in_band`: the records between the two thresholds a reviewer has decided
        on. Their decision holds whatever the threshold: an included record stays, an
        excluded one stays out;
      - `just_above` and `just_below`: the `n` records on each side of `at`, nearest first,
        each with `moves` when the move from the saved threshold takes it in or out.

    A record counts as the queue counts it (`to_screen_sql`): not a duplicate, above the
    threshold (a score at or over it, and an abstract: a title alone is never above it), and
    no decision yet. A record not scored is above no threshold, and never an example: its
    place at the edge says nothing."""
    _get_user_scenario_or_404(scenario_id)
    info = scenario_threshold_info(scenario_id)
    saved, chosen = float(info["threshold"]), bool(info["chosen"])
    at = float(at)
    low, high = min(at, saved), max(at, saved)
    base = (f"FROM literature_document d"
            f" JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid"
            f" WHERE {not_duplicate_sql('d')}")

    def decided_above(thr: str) -> str:
        return f"({above_threshold_sql('d', 'ars', thr)} AND NOT {undecided_sql('d', 'ars')})"

    params = {"sid": scenario_id, "at": at, "saved": saved, "low": low, "high": high, "n": int(n)}
    with engine.connect() as conn:
        c = conn.execute(text(f"""
            SELECT
              COUNT(*) FILTER (WHERE {to_screen_sql('d', 'ars', ':at')}) AS to_screen,
              COUNT(*) FILTER (WHERE {to_screen_sql('d', 'ars', ':saved')}) AS to_screen_saved,
              COUNT(*) FILTER (WHERE {to_screen_sql('d', 'ars', ':low')}) AS open_low,
              COUNT(*) FILTER (WHERE {to_screen_sql('d', 'ars', ':high')}) AS open_high,
              COUNT(*) FILTER (WHERE {decided_above(':low')}) AS decided_low,
              COUNT(*) FILTER (WHERE {decided_above(':high')}) AS decided_high
            {base}
        """), params).mappings().one()

        def side(where: str, order: str) -> list[dict[str, Any]]:
            rows = conn.execute(text(f"""
                SELECT d.id, d.title, d.year, ars.similarity_score AS similarity_score
                {base} AND {where}
                ORDER BY {order}, d.id
                LIMIT :n
            """), params).mappings().all()
            return [{"id": r["id"], "title": r["title"], "year": r["year"],
                     "similarity_score": float(r["similarity_score"]),
                     "moves": low <= float(r["similarity_score"]) < high}
                    for r in rows]

        # Just above: the queue at `at`, its lowest scores. Just below: undecided records with
        # an abstract and a score under `at`, its highest.
        above = side(to_screen_sql("d", "ars", ":at"), "ars.similarity_score ASC")
        below = side(f"ars.similarity_score < :at AND {has_abstract_sql('d')} AND {undecided_sql('d', 'ars')}",
                     "ars.similarity_score DESC")
    band = int(c["open_low"]) - int(c["open_high"])
    return {
        "scenario_id": scenario_id,
        "threshold": at,
        "saved": saved,
        # A threshold never chosen is the starting point, not the review's decision.
        "saved_chosen": chosen,
        "to_screen": int(c["to_screen"]),
        "to_screen_saved": int(c["to_screen_saved"]),
        "entering": band if at < saved else 0,
        "leaving": band if at > saved else 0,
        "decided_in_band": int(c["decided_low"]) - int(c["decided_high"]),
        "just_above": above,
        "just_below": below,
    }
