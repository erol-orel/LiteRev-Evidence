"""Batch LLM enrichment: PICO, metadata, full text, and the main finding of each article.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from fastapi import Depends, HTTPException
from sqlalchemy import text

from .core import (_env_int, _openai_pause_reason, _pause_after_llm_error, app, engine, logger,
                   require_api_key, register_job_registry, say)
from .documents import (METADATA_UPDATE_SQL, _llm_lang_directive, _metadata_update_params,
                        refresh_reading_card_columns)
from .pico_map import (PicoUnreadable, extract_finding, extract_pico, fulltext_excerpt,
                       json_completion, pico_fulltext_chunks)
from .scenario_store import (SCOPES, _get_scenario_threshold, _get_user_scenario_or_404,
                             has_fulltext_chunk_sql, relevance_order_sql,
                             relevant_gate_sql, scenario_scope_sql)
from llm_usage import LLMTruncated, ProviderWatch, is_transient_llm_error
from llm_usage import model_for as _model


# ── Ce que la passe PICO peut lire, et combien de fois elle réessaie ─────────
#: La longueur sous laquelle le PICO n'a rien à lire. Le résumé est la SEULE entrée de la
#: sélection : un article sans résumé exploitable n'aura jamais de PICO, même avec un texte
#: intégral, parce que le lot ne le prend pas. Écrit ici une fois, lu par les deux
#: sélections de ce module, par celle du worker de fond (schema_boot.background_pico_sql)
#: et par le panneau de complétude, qui comptait un manque que rien ne pouvait combler.
#: 50 et non ABSTRACT_MIN_CHARS (30) : un article de 40 caractères de résumé est pertinent
#: et n'est pas extractible, et c'est exactement l'écart que le panneau affichait.
PICO_MIN_ABSTRACT_CHARS = 50
#: Essais après lesquels un article n'est plus redemandé (échecs déterministes, à
#: température 0). Une panne de l'API n'est comptée à personne.
PICO_MAX_ATTEMPTS = 3


def pico_extractable_sql(doc: str = "d") -> str:
    """Cet article peut-il encore recevoir un PICO ? MÊME prédicat que la sélection du lot.

    Assez de texte à lire, et des essais qui restent. Pur : aucune connexion. Le panneau de
    complétude le lit pour ne plus réclamer un PICO que la passe ne prendra jamais.

    VRAI ou FAUX, jamais NULL, parce que le panneau le prend en `NOT (...)` : un prédicat
    qui rend NULL y perd l'article, qui redevient une lacune à combler."""
    return (f"COALESCE({doc}.abstract IS NOT NULL"
            f" AND LENGTH({doc}.abstract) > {PICO_MIN_ABSTRACT_CHARS}"
            f" AND COALESCE({doc}.pico_attempts, 0) < {PICO_MAX_ATTEMPTS}, FALSE)")


#: Une extraction PICO dont la confiance est sous ce seuil est reprise par le lot. Le 0.5
#: était recopié dans six requêtes (audit A4-29) : il vit ici, et les trois prédicats
#: ci-dessous sont les seuls à le lire.
PICO_WEAK_CONFIDENCE = 0.5


def pico_confidence_sql(doc: str = "ld") -> str:
    """La confiance du PICO de `doc`, en nombre, ou NULL quand elle manque ou n'est pas un
    nombre. Le cast direct (`(pico_json->>'pico_confidence')::float`) levait sur une valeur
    comme "high", et la route qui comptait répondait 500. Pur."""
    return (f"(CASE WHEN jsonb_typeof({doc}.pico_json->'pico_confidence') = 'number'"
            f" THEN ({doc}.pico_json->>'pico_confidence')::float END)")


def weak_pico_sql(doc: str = "ld") -> str:
    """VRAI quand le PICO de `doc` a une confiance chiffrée sous PICO_WEAK_CONFIDENCE ;
    FAUX sinon, jamais NULL. Un PICO sans confiance lisible n'est pas faible : le rédacteur
    en écrit toujours une (pico_map), une ligne qui n'en a pas date d'avant cette règle, et
    la repayer n'est pas une décision qu'un prédicat de comptage peut prendre. NULL faisait
    disparaître l'article des « faits » ET des « à faire » (audit A4-29). Pur."""
    return f"COALESCE({pico_confidence_sql(doc)} < {PICO_WEAK_CONFIDENCE}, FALSE)"


def pico_done_sql(doc: str = "ld") -> str:
    """Un PICO fait : présent, et pas faible. VRAI ou FAUX, jamais NULL. Pur. Le panneau en
    retire ce que la passe reprendra encore (`pico_todo_sql` : un PICO lu dans le résumé
    dont le texte intégral est arrivé depuis), pour que fait et à faire ne se recouvrent pas."""
    return f"({doc}.pico_json IS NOT NULL AND NOT {weak_pico_sql(doc)})"


def pico_todo_sql(doc: str = "ld") -> str:
    """Les articles qu'une passe PICO PREND, et encore extractibles (`pico_extractable_sql`) :
    sans PICO ; d'un PICO de faible confiance ; ou d'un PICO lu dans le résumé alors que le
    texte intégral est arrivé depuis, et pas encore tenté (une seule fois :
    `pico_fulltext_attempted`).

    LA règle, lue par le lot, par l'étape du pipeline, par le worker de fond
    (`schema_boot.background_pico_sql`), par le panneau de complétude et par le statut
    global : chacun avait ses littéraux, le panneau annonçait un « à faire » que le lot ne
    prenait pas (audit A5-10), et le worker en avait une autre encore, qui reprenait le
    texte intégral arrivé mais jamais un PICO faible (A1-08). VRAI ou FAUX, jamais NULL.

    « Le texte intégral est arrivé » se demande aux MORCEAUX rangés, ceux que `pico_one`
    lit (`pico_fulltext_chunks`), par la colonne que la base tient juste
    (`has_fulltext_chunk_sql`), jamais au drapeau `has_fulltext` : un lien Unpaywall l'a
    longtemps posé sans qu'aucun texte soit rangé (`extraction._needs_extraction`). Un
    article ainsi marqué était repris par le lot, relu dans le même résumé, et marqué tenté :
    son texte intégral, téléchargé plus tard, n'aurait jamais été lu."""
    return (f"COALESCE(({doc}.pico_json IS NULL"
            f" OR {weak_pico_sql(doc)}"
            f" OR ({has_fulltext_chunk_sql(doc)}"
            f" AND ({doc}.pico_json->>'pico_source') IS DISTINCT FROM 'fulltext'"
            f" AND {doc}.pico_fulltext_attempted IS NOT TRUE))"
            f" AND {pico_extractable_sql(doc)}, FALSE)")


# ── Les métadonnées : la même règle, le même prompt, un compteur d'essais ────
#: Essais après lesquels un article n'est plus redemandé de métadonnées. La passe n'avait pas
#: de compteur : un échec déterministe (réponse illisible, coupée) était repayé à chaque
#: passage, pour toujours (audit A5-02, A1-07). Une panne de l'API n'est comptée à personne.
METADATA_MAX_ATTEMPTS = 3


def metadata_extractable_sql(doc: str = "ld") -> str:
    """Cet article peut-il encore recevoir des métadonnées ? Un titre à lire, et des essais
    qui restent. MÊME prédicat pour le lot, l'étape du pipeline et le panneau. VRAI ou FAUX,
    jamais NULL."""
    return (f"COALESCE(LENGTH(TRIM(COALESCE({doc}.title, ''))) > 0"
            f" AND COALESCE({doc}.metadata_attempts, 0) < {METADATA_MAX_ATTEMPTS}, FALSE)")


def card_appraisal_sql(doc: str = "ld") -> str:
    """La fiche de lecture de cet article porte-t-elle ce que la passe métadonnées
    demandait (contexte, financement, risque de biais) ? Vrai depuis la version 2 de sa
    fiche d'étude (api/pico_map, `CARD_VERSION`). VRAI ou FAUX, jamais NULL."""
    return f"(jsonb_typeof({doc}.pico_json->'study_card'->'bias_risk') IS NOT DISTINCT FROM 'string')"


def metadata_done_sql(doc: str = "ld") -> str:
    """Un article dont les métadonnées sont connues : par leur passe (un article lu avant),
    ou par sa fiche de lecture, qui les porte depuis sa version 2."""
    return (f"(({doc}.metadata_json IS NOT NULL AND {doc}.metadata_json <> '{{}}'::jsonb)"
            f" OR {card_appraisal_sql(doc)})")


def metadata_todo_sql(doc: str = "ld") -> str:
    """Les articles qu'un lot de métadonnées PREND : sans métadonnées, sans fiche de lecture
    qui les porte, et encore extractibles. Un article dont le PICO s'écrit aujourd'hui a donc
    ses métadonnées dans le même appel : la passe ne le relit pas, elle ne rattrape plus que
    les articles lus avant, et ceux dont le PICO a échoué."""
    return (f"(({doc}.metadata_json IS NULL OR {doc}.metadata_json = '{{}}'::jsonb)"
            f" AND NOT {card_appraisal_sql(doc)}"
            f" AND {metadata_extractable_sql(doc)})")


_METADATA_SYSTEM_PROMPT = (
    "You are a biomedical librarian. Extract metadata from this article and return ONLY valid JSON:\n"
    '{"study_type":"RCT|Cohort|Case-control|Cross-sectional|Systematic review|Meta-analysis|Case report|Editorial|Other",'
    '"sample_size":null,"country":"ISO2 or null","setting":"hospital|prehospital|community|other|null",'
    '"primary_outcome":"brief description or null","funding":"public|industry|mixed|not reported",'
    '"bias_risk":"low|moderate|high|unclear","metadata_confidence":0.0-1.0}\n'
    "Return ONLY the JSON. Every field except \"primary_outcome\" is an identifier: keep it in "
    "English, exactly from the lists above. Do not use the em dash character."
)


def metadata_system_prompt(lang: Optional[str] = None) -> str:
    """UN prompt de métadonnées pour le lot et pour l'étape du pipeline, qui avaient chacun
    le leur, déjà divergents (audit A1-07). Les champs sont des valeurs d'énumération que le
    code compare et regroupe : ils restent en anglais ; seule `primary_outcome`, de la prose
    affichée, suit la langue de l'interface quand elle est donnée."""
    if lang:
        return (_METADATA_SYSTEM_PROMPT + _llm_lang_directive(lang)
                + " That language applies to \"primary_outcome\" only.")
    return _METADATA_SYSTEM_PROMPT


def _charge_metadata_attempt(article_id: int, spend_all: bool = False) -> None:
    """Une tentative de plus ; `spend_all` les dépense toutes d'un coup (réponse coupée même
    redemandée plus courte : elle ne tiendra jamais). Jamais bloquant."""
    charge = (f"GREATEST(COALESCE(metadata_attempts, 0) + 1, {METADATA_MAX_ATTEMPTS})" if spend_all
              else "COALESCE(metadata_attempts, 0) + 1")
    try:
        with engine.begin() as conn:
            conn.execute(text(f"UPDATE literature_document SET metadata_attempts = {charge} WHERE id = :id"),
                         {"id": article_id})
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"metadata attempts {article_id}: {e}")


def metadata_one(row, client, system_prompt: str, label: str = "metadata",
                 watch: Optional[ProviderWatch] = None) -> str:
    """Un article : ses métadonnées écrites (et le score de qualité qu'elles permettent), ou
    sa tentative comptée. LE rédacteur du lot et de l'étape du pipeline.

    Rend `done` ; `failed` (réponse inutilisable : la tentative est comptée, et toutes d'un
    coup quand la réponse est coupée même redemandée plus courte) ; `transient` (panne,
    quota, appel refusé, configuration : rien n'est compté) ; `skipped` (`watch` a arrêté la
    passe)."""
    aid = int(row["id"])
    if watch is not None and watch.stopped():
        return "skipped"

    def _ask(messages):
        return client.chat.completions.create(
            model=_model("bulk"),
            messages=messages,
            temperature=0.1,
            max_tokens=300,
            response_format={"type": "json_object"},
        )

    try:
        # Coupée au plafond, la réponse est redemandée une fois, plus courte, au lieu de
        # remonter en erreur d'analyse JSON que seul le journal voyait.
        metadata = json.loads(json_completion(
            _ask, [{"role": "system", "content": system_prompt},
                   {"role": "user", "content": f"Title: {row['title']}\n\nAbstract: {(row['abstract'] or '')[:2000]}"}],
            f"{label} {aid}"))
        if not isinstance(metadata, dict):
            raise ValueError("the metadata answer is not a JSON object")
        metadata["metadata_confidence"] = float(metadata.get("metadata_confidence", 0.5) or 0.5)
    except Exception as e:                                   # noqa: BLE001 - un article n'arrête pas la passe
        if is_transient_llm_error(e):
            if watch is not None:
                watch.failure(e)
            _pause_after_llm_error(e)
            logger.warning(f"{label} {aid}: {type(e).__name__}: {str(e)[:160]} (transient: no attempt charged)")
            return "transient"
        if watch is not None:
            watch.success()                                  # le fournisseur a répondu
        logger.warning(f"{label} {aid}: {type(e).__name__}: {str(e)[:160]}")
        _charge_metadata_attempt(aid, spend_all=isinstance(e, LLMTruncated))
        return "failed"
    if watch is not None:
        watch.success()
    try:
        with engine.begin() as conn:
            conn.execute(text(METADATA_UPDATE_SQL), _metadata_update_params(aid, metadata, row))
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"{label} {aid} write: {e}")
        return "failed"
    return "done"


# ── Le PICO : un rédacteur, une réservation ──────────────────────────────────
#: Les exécuteurs PICO parallèles d'une passe. Le lot et l'étape du pipeline traitaient les
#: articles un par un (une pause de 50 ms entre deux) quand le worker de fond en traite cinq.
PICO_WORKERS = 4
#: Les articles qu'un exécuteur de CE processus est en train de traiter : le lot, l'étape du
#: pipeline et le worker de fond tournent côte à côte et pouvaient payer deux fois le même
#: article (audit A1-08).
_pico_claim_lock = threading.Lock()
_pico_in_flight: set[int] = set()


def claim_pico_rows(rows) -> list:
    """Les lignes qu'aucun autre exécuteur de ce processus ne traite, réservées ; une ligne
    déjà réservée est laissée à qui la tient. À rendre par `release_pico_rows`."""
    out = []
    with _pico_claim_lock:
        for r in rows:
            aid = int(r["id"])
            if aid not in _pico_in_flight:
                _pico_in_flight.add(aid)
                out.append(r)
    return out


def release_pico_rows(rows) -> None:
    with _pico_claim_lock:
        for r in rows:
            _pico_in_flight.discard(int(r["id"]))


def _charge_pico_attempt(article_id: int, read_fulltext: bool) -> None:
    """Une tentative de plus (réponse inutilisable, déterministe à température 0) ; jamais
    bloquant. `pico_fulltext_attempted` avec, quand des morceaux de texte intégral ont été
    lus (`read_fulltext`), jamais sur le seul drapeau `has_fulltext` de la ligne."""
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE literature_document
                SET pico_attempts = COALESCE(pico_attempts, 0) + 1,
                    pico_fulltext_attempted = CASE WHEN :ft THEN TRUE ELSE pico_fulltext_attempted END
                WHERE id = :id
            """), {"ft": bool(read_fulltext), "id": article_id})
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"pico attempts {article_id}: {e}")


def pico_one(row, client, lang_directive: str = "", label: str = "PICO",
             watch: Optional[ProviderWatch] = None) -> str:
    """Un article : son PICO écrit, ou sa tentative comptée. LE rédacteur unique du worker de
    fond, de l'étape du pipeline et du lot, qui en avaient trois copies (audit A1-08, A5-10).

    Rend `done` ; `failed` (réponse inutilisable : la tentative est comptée, elle se
    répéterait) ; `transient` (panne, quota, appel refusé, configuration : rien n'est compté ;
    un quota, une configuration refusée ou un appel refusé ici posent une pause, pour que les
    appels déjà soumis la lisent au lieu d'essuyer le même refus les uns après les autres,
    audit A4-03 ; une panne d'un appel n'en pose pas, `_pause_after_llm_error`) ; `skipped`
    (la pause commune ou celle du rôle « bulk » est en cours, ou `watch` a arrêté la passe ;
    un embedding refusé ne l'arrête pas). La pause est lue ICI, avant chaque appel : le
    worker la lisait une fois pour cinquante articles. `watch` d'abord,
    pour qu'une passe arrêtée par la pause dise laquelle.

    `pico_fulltext_attempted` est posé quand des morceaux de texte intégral ont été LUS,
    la question même de `pico_todo_sql`, et non sur le drapeau `has_fulltext` de la ligne :
    un article marqué sans texte rangé était déclaré tenté, et son texte intégral, arrivé
    ensuite, jamais lu."""
    aid = int(row["id"])
    if (watch is not None and watch.stopped()) or _openai_pause_reason("bulk"):
        return "skipped"
    chunks: list[str] = []
    try:
        with engine.connect() as conn:
            chunks = pico_fulltext_chunks(conn, aid)
        pico, _source = extract_pico(client, row.get("title") or "", row.get("abstract") or "",
                                     chunks, lang_directive=lang_directive, label=f"{label} {aid}")
    except PicoUnreadable as bad:
        if watch is not None:
            watch.success()                                  # le fournisseur a répondu
        logger.warning(f"{label} {aid}: {bad}")
        _charge_pico_attempt(aid, bool(chunks))
        return "failed"
    except Exception as e:                                   # noqa: BLE001 - un article n'arrête pas la passe
        if is_transient_llm_error(e):
            if watch is not None:
                watch.failure(e)
            _pause_after_llm_error(e)
            logger.warning(f"{label} {aid}: {type(e).__name__}: {str(e)[:160]} (transient: no attempt charged)")
            return "transient"
        if watch is not None:
            watch.success()
        logger.warning(f"{label} {aid}: {type(e).__name__}: {str(e)[:160]}")
        _charge_pico_attempt(aid, bool(chunks))
        return "failed"
    if watch is not None:
        watch.success()
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE literature_document
                SET pico_json = CAST(:pico AS jsonb), pico_extracted_at = :ts,
                    pico_fulltext_attempted = CASE WHEN :ft THEN TRUE ELSE pico_fulltext_attempted END,
                    pico_attempts = COALESCE(pico_attempts, 0) + 1
                WHERE id = :id
            """), {"pico": json.dumps(pico), "ts": datetime.now(timezone.utc),
                   "ft": bool(chunks), "id": aid})
            # The reading card says the design, the size and the risk of bias: the columns
            # and the quality score follow it in the same transaction, which the metadata
            # pass, no longer asked of this article, used to feed.
            refresh_reading_card_columns(conn, [aid])
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"{label} {aid} write: {e}")
        return "failed"
    return "done"


def run_pico_rows(rows, client, lang_directive: str = "", label: str = "PICO",
                  watch: Optional[ProviderWatch] = None, workers: int = PICO_WORKERS,
                  progress: Optional[Callable[[int, int], None]] = None) -> dict[str, int]:
    """Les articles d'une passe, réservés puis traités en parallèle par `pico_one`. Rend le
    compte par issue : `done`, `failed`, `transient`, `skipped`, et `busy` (réservés par un
    autre exécuteur de ce processus, laissés à lui)."""
    counts = {"done": 0, "failed": 0, "transient": 0, "skipped": 0, "busy": 0}
    mine = claim_pico_rows(rows)
    counts["busy"] = len(rows) - len(mine)
    if not mine:
        return counts
    seen = 0
    try:
        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
            for outcome in ex.map(lambda r: pico_one(r, client, lang_directive, label, watch), mine):
                counts[outcome] = counts.get(outcome, 0) + 1
                seen += 1
                if progress:
                    progress(seen, len(mine))
    finally:
        release_pico_rows(mine)
    return counts


def _scope(scope: Optional[str]) -> str:
    """Valide la portée d'un lot. Par défaut tout le scénario, comme avant."""
    value = (scope or "all").strip().lower()
    if value not in SCOPES:
        raise HTTPException(
            status_code=400,
            detail=say(f"Unknown scope: {scope!r} (expected: {', '.join(SCOPES)})",
                       f"Portée inconnue : {scope!r} (attendu : {', '.join(SCOPES)})"))
    return value


def _tracked(rows, progress: Optional[Callable[[int, int], None]]):
    """Les lignes d'un lot, en disant à `progress(fait, total)` où il en est : c'est ce
    que le suivi d'un lot en arrière-plan affiche (« 340 sur 1 200 »)."""
    total = len(rows)
    for i, row in enumerate(rows):
        if progress:
            progress(i, total)
        yield row
    if progress:
        progress(total, total)

# ─── Enrichissement LLM Batch ────────────────────────────────────────────────
# Les trois fonctions ci-dessous sont les lots eux-mêmes, synchrones. Les routes POST
# qui les servent sont en fin de module : elles les lancent en arrière-plan, ou les
# attendent quand l'appelant passe `wait=true`. `limit` vide ou nul : tout ce qui reste.

def extract_pico_batch(
    scenario_id: Optional[str] = None,
    limit: Optional[int] = None,
    scope: Optional[str] = None,
    progress: Optional[Callable[[int, int], None]] = None,
):
    """
    Extrait le PICO pour un lot d'articles (un scénario, ou tout le corpus).
    Traite uniquement les articles sans PICO ou avec un PICO de faible confiance.

    `scope` : `all` pour tout le scénario, `relevant` pour son seul sous-ensemble
    pertinent. Sans scénario, la portée ne s'applique pas.
    """
    scope = _scope(scope)
    openai_key = os.getenv("OPENAI_API_KEY")
    if not openai_key:
        raise HTTPException(status_code=503, detail=say("No OpenAI key is configured on this server",
                                                        "Clé OpenAI non configurée"))

    # Les articles que le lot prend : LA règle (`pico_todo_sql`), celle du panneau.
    with engine.connect() as conn:
        if scenario_id:
            rows = conn.execute(text(f"""
                SELECT ld.id, ld.title, ld.abstract, ld.has_fulltext
                FROM literature_document ld
                JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
                WHERE ld.project_context = 'literev'
                  AND ({scenario_scope_sql(scope)})
                  AND {pico_todo_sql('ld')}
                ORDER BY ld.id
                LIMIT :lim
            """), {"sid": scenario_id, "lim": limit}).mappings().fetchall()
        else:
            rows = conn.execute(text(f"""
                SELECT ld.id, ld.title, ld.abstract, ld.has_fulltext
                FROM literature_document ld
                WHERE ld.project_context = 'literev'
                  AND {pico_todo_sql('ld')}
                ORDER BY ld.id
                LIMIT :lim
            """), {"lim": limit}).mappings().fetchall()

    # Le lot s'arrête quand le fournisseur ne répond plus (panne, quota, configuration) au
    # lieu d'échouer sur chaque article qui reste (audit A5-04), et ne lance rien quand
    # aucun appel ne peut être fait.
    watch = ProviderWatch(cooldown=_openai_pause_reason)
    if watch.preflight("pico batch"):
        return {"extracted": 0, "skipped": len(rows), "errors": 0, "transient": 0,
                "paused": watch.reason, "message": say(f"no call: {watch.reason}",
                                                       f"aucun appel : {watch.reason}")}
    try:
        from llm_usage import MeteredOpenAI as _OAI
        _client = _OAI(api_key=openai_key, timeout=90.0, purpose="pico_batch", background=True)
        counts = run_pico_rows(rows, _client, label="PICO batch", watch=watch, progress=progress)
    except Exception as e:
        raise HTTPException(status_code=500, detail=say(f"The batch call to the model failed: {e}",
                                                        f"Erreur LLM batch : {e}")) from e

    extracted = counts["done"]
    skipped = counts["skipped"] + counts["busy"]
    errors = counts["failed"] + counts["transient"]
    return {
        "extracted": extracted,
        "skipped": skipped,
        "errors": errors,
        "transient": counts["transient"],
        "paused": watch.reason,
        "message": say(f"{extracted} articles enriched, {skipped} skipped, {errors} errors"
                       + (f"; pass stopped: {watch.reason}" if watch.reason else ""),
                       f"{extracted} articles enrichis, {skipped} ignorés, {errors} erreurs"
                       + (f" ; passe arrêtée : {watch.reason}" if watch.reason else "")),
    }


def extract_metadata_batch(
    scenario_id: Optional[str] = None,
    limit: Optional[int] = None,
    scope: Optional[str] = None,
    progress: Optional[Callable[[int, int], None]] = None,
):
    """
    Enrichit les métadonnées (type d'étude, effectif, pays, risque de biais) via LLM pour
    un lot d'articles, et calcule le score de qualité déterministe qu'elles permettent :
    la même écriture que l'étape du pipeline (`_metadata_update_params`).

    `scope` : `all` pour tout le scénario, `relevant` pour son seul sous-ensemble
    pertinent.
    """
    scope = _scope(scope)
    openai_key = os.getenv("OPENAI_API_KEY")
    if not openai_key:
        raise HTTPException(status_code=503, detail=say("No OpenAI key is configured on this server",
                                                        "Clé OpenAI non configurée"))

    # Ce que la ligne sait déjà entre dans le score : année, citations, accès ouvert, et
    # le devis ou l'effectif qu'une extraction précédente aurait laissés. Les articles pris :
    # LA règle (`metadata_todo_sql`), celle du panneau, du statut global et de l'étape du
    # pipeline, avec ou sans scénario : le lot global exigeait en plus un résumé de 30
    # caractères que son compteur ne demandait pas.
    with engine.connect() as conn:
        if scenario_id:
            rows = conn.execute(text(f"""
                SELECT ld.id, ld.title, ld.abstract, ld.source, ld.year, ld.citation_count,
                       ld.open_access, ld.study_design, ld.sample_size
                FROM literature_document ld
                JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
                WHERE ld.project_context = 'literev'
                  AND ({scenario_scope_sql(scope)})
                  AND {metadata_todo_sql('ld')}
                ORDER BY ld.id
                LIMIT :lim
            """), {"sid": scenario_id, "lim": limit}).mappings().fetchall()
        else:
            rows = conn.execute(text(f"""
                SELECT ld.id, ld.title, ld.abstract, ld.source, ld.year, ld.citation_count,
                       ld.open_access, ld.study_design, ld.sample_size
                FROM literature_document ld
                WHERE ld.project_context = 'literev'
                  AND {metadata_todo_sql('ld')}
                ORDER BY ld.id
                LIMIT :lim
            """), {"lim": limit}).mappings().fetchall()

    extracted = 0
    skipped = 0
    errors = 0
    transient = 0

    # Le lot s'arrête quand le fournisseur ne répond plus, au lieu d'échouer sur chaque
    # article qui reste (audit A5-04), et ne lance rien quand aucun appel ne peut être fait.
    watch = ProviderWatch(cooldown=_openai_pause_reason)
    if watch.preflight("metadata batch"):
        return {"extracted": 0, "skipped": len(rows), "errors": 0, "transient": 0,
                "paused": watch.reason, "message": say(f"no call: {watch.reason}",
                                                       f"aucun appel : {watch.reason}")}
    system_prompt = metadata_system_prompt()
    try:
        from llm_usage import MeteredOpenAI as _OAI
        _client = _OAI(api_key=openai_key, timeout=90.0, purpose="metadata_batch", background=True)

        for row in _tracked(rows, progress):
            outcome = metadata_one(row, _client, system_prompt, label="metadata batch", watch=watch)
            if outcome == "done":
                extracted += 1
            elif outcome == "skipped":
                skipped += 1
            elif outcome == "transient":
                transient += 1
                errors += 1
            else:
                errors += 1
    except Exception as e:
        raise HTTPException(status_code=500, detail=say(f"The batch call to the model failed: {e}",
                                                        f"Erreur LLM batch : {e}")) from e

    return {
        "extracted": extracted,
        "skipped": skipped,
        "errors": errors,
        "transient": transient,
        "paused": watch.reason,
        "message": say(f"{extracted} articles enriched, {skipped} skipped, {errors} errors"
                       + (f"; pass stopped: {watch.reason}" if watch.reason else ""),
                       f"{extracted} articles enrichis, {skipped} ignorés, {errors} erreurs"
                       + (f" ; passe arrêtée : {watch.reason}" if watch.reason else "")),
    }


def fetch_fulltext_batch(
    scenario_id: Optional[str] = None,
    limit: Optional[int] = None,
    scope: Optional[str] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    retry_recent: bool = False,
):
    """
    Télécharge le texte intégral en ACCÈS OUVERT d'un lot d'articles (PMC et Europe PMC,
    Unpaywall, bioRxiv/medRxiv, Semantic Scholar, OpenAlex), le découpe et le range : les
    fonctions du pipeline complet (`pipeline.download_fulltext`), sur la portée choisie.

    Le lot ne trouvait que des LIENS (Unpaywall) et n'en téléchargeait aucun : seul le
    pipeline complet savait télécharger, et sur tout le scénario. Le lien d'Unpaywall reste
    rangé (`oa_url`), même quand son PDF ne se lit pas. Chaque tentative écrit son issue
    (`fulltext_outcome`) : un article qui attendait son texte pour être extrait est lu une
    fois, depuis lui ; un article déjà lu depuis son résumé n'est relu que sur demande.

    `scope` : `relevant` pour le sous-ensemble pertinent, `all` pour tout le scénario.
    Sans scénario : la bibliothèque entière, ce que seul un administrateur demande.
    Les deux sélections lisent `fulltext_todo_sql`, l'écart des articles cherchés
    récemment AVANT la borne : la bibliothèque l'appliquait après coup, à ses mille
    premiers articles sans texte, et chaque lot de la semaine les écartait sans aller plus
    loin. `retry_recent` : les redemander quand même.
    """
    from .pipeline import (FULLTEXT_ROW_COLUMNS, download_fulltext, fulltext_todo_sql, still_in_scope,  # lazy: pipeline imports this module's neighbours
                           rows_without_fulltext)

    scope = _scope(scope)
    if scenario_id:
        rows = rows_without_fulltext(scenario_id, scope, limit, retry_recent=retry_recent)
    else:
        with engine.connect() as conn:
            rows = [dict(r) for r in conn.execute(text(f"""
                SELECT {FULLTEXT_ROW_COLUMNS}
                FROM literature_document ld
                WHERE ld.project_context = 'literev' AND {fulltext_todo_sql(retry_recent)}
                ORDER BY ld.id
                LIMIT :lim
            """), {"lim": limit}).mappings().fetchall()]
    total = len(rows)

    def _progress(done: int, _total: int, _failed: int) -> None:
        if progress:
            progress(done, total)

    res = download_fulltext(rows, progress=_progress, retry_recent=retry_recent,
                            still_wanted=still_in_scope(scenario_id, scope) if scenario_id else None)
    # Les erreurs RÉELLES du téléchargement (un service ou le serveur a failli), distinctes
    # des articles sans accès ouvert : le lot disait `errors: 0` quoi qu'il arrive (A5-26).
    _errors = int(res.get("errors") or 0)
    _skipped = int(res.get("skipped_recent") or 0)
    # Les articles PERTINENTS du scénario restés en erreur non tranchée (ce lot-ci, ou un
    # passage d'avant encore dans son délai) sont redemandés tout de suite : l'extraction les
    # attend, et le panneau de complétude les comptait à faire quand ce lot n'en prenait
    # aucun (`pipeline.settle_waiting_fulltexts`). Une erreur qui se répète aussitôt ne
    # tranche rien (la même panne) : elle ne compte qu'espacée de FULLTEXT_ERROR_RETRY_S, et
    # la relance de fond reprend l'article à ce terme. Seulement les erreurs : la borne du
    # lot vaut pour les articles jamais cherchés.
    _retried = {"total": 0, "fetched": 0, "failed": 0, "errors": 0}
    if scenario_id:
        from .pipeline import settle_waiting_fulltexts  # lazy: pipeline imports this module's neighbours
        try:
            _retried = settle_waiting_fulltexts(scenario_id, errors_only=True)
        except Exception as _e:                              # noqa: BLE001 - le lot a fait son travail
            logger.warning(f"fetch_fulltext_batch {scenario_id}: settling the errors: {_e}")
    return {
        "fetched": res["fetched"],
        "not_available": res["failed"],
        "errors": _errors,
        "skipped_recent": _skipped,
        "total": total,
        "retried_errors": int(_retried.get("total") or 0),
        "retried_fetched": int(_retried.get("fetched") or 0),
        "message": say(f"{res['fetched']} full texts downloaded out of {total} articles without text, "
                       f"{res['failed']} with no readable open access"
                       + (f", {_errors} in error" if _errors else "")
                       + (f", {_skipped} looked for recently and not asked again" if _skipped else "")
                       + (f"; {_retried['total']} relevant articles in error asked again, "
                          f"{_retried['fetched']} texts found" if _retried.get("total") else ""),
                       f"{res['fetched']} textes intégraux téléchargés sur {total} articles sans texte, "
                       f"{res['failed']} sans accès ouvert lisible"
                       + (f", {_errors} en erreur" if _errors else "")
                       + (f", {_skipped} cherchés récemment et non redemandés" if _skipped else "")
                       + (f" ; {_retried['total']} articles pertinents en erreur redemandés, "
                          f"{_retried['fetched']} textes trouvés" if _retried.get("total") else "")),
    }


def _scope_counts_sql() -> str:
    """Les compteurs d'un scénario, pour les DEUX portées, en UNE instruction.

    Le panneau annonce ce qu'un lot va traiter avant qu'on le lance ; si le total et le
    reste à faire venaient de deux requêtes, il pourrait annoncer un chiffre et en
    traiter un autre. `todo` est le nombre d'articles qu'un lot prendrait réellement,
    c'est-à-dire ce que l'appel au modèle va coûter."""
    # « Fait » doit être le CONTRAIRE de « à faire », sinon la barre et la ligne
    # au-dessous se contredisent : une extraction de faible confiance est reprise par
    # le lot, elle comptait pourtant comme faite, et fait + à faire dépassait le total.
    # Un article épuisé (trois tentatives) n'est dans ni l'un ni l'autre : il est
    # bloqué, ce qui n'est ni un succès ni une dépense à venir.
    # « À faire » est ce que le lot PREND : la même règle que la sienne (audit A5-10, A5-02).
    # Un PICO lu dans le résumé, que la passe relira dans le texte intégral arrivé depuis,
    # est donc à faire, et pas encore fait.
    todo_pico = pico_todo_sql("ld")
    done_pico = f"{pico_done_sql('ld')} AND NOT {todo_pico}"
    done_meta = metadata_done_sql("ld")
    todo_meta = metadata_todo_sql("ld")
    # « Fait » pour le texte intégral veut dire qu'on DÉTIENT le texte : un morceau de
    # texte intégral en base, la même question que pose scenario_counts_sql. Le drapeau
    # `has_fulltext` répondait « un lien d'accès ouvert existe », si bien que ce panneau
    # et l'onglet Corpus annonçaient deux nombres différents pour la même chose.
    _ft_chunk = has_fulltext_chunk_sql("ld")
    done_ft = _ft_chunk
    # Le lot télécharge aussi sans DOI (PMID, PMCID, identifiant OpenAlex) : tout article
    # sans texte est à faire, sauf celui que le lot écarte parce que son texte a été cherché
    # il y a moins d'une semaine (`fulltext_todo_sql`, le prédicat du lot lui-même). Le
    # panneau en annonçait huit cents quand le lot n'en prenait aucun.
    from .pipeline import fulltext_todo_sql  # lazy: pipeline imports this module's neighbours
    todo_ft = fulltext_todo_sql()
    cols = []
    for scope in SCOPES:
        gate = scenario_scope_sql(scope)
        cols.append(f"COUNT(*) FILTER (WHERE {gate}) AS {scope}_total")
        for name, done, todo in (("pico", done_pico, todo_pico),
                                 ("metadata", done_meta, todo_meta),
                                 ("fulltext", done_ft, todo_ft)):
            cols.append(f"COUNT(*) FILTER (WHERE ({gate}) AND ({done})) AS {scope}_{name}_done")
            cols.append(f"COUNT(*) FILTER (WHERE ({gate}) AND ({todo})) AS {scope}_{name}_todo")
        # Of the cards to process, those that exist and are only improved (a weak card, or one
        # read from the abstract before its full text arrived): the brief and the digest count
        # them among the papers WITH a card (`digest.n_with_pico`), this panel among those to
        # process, and both are right. The panel says how many, so the two figures meet.
        cols.append(f"COUNT(*) FILTER (WHERE ({gate}) AND ({todo_pico}) AND ld.pico_json IS NOT NULL)"
                    f" AS {scope}_pico_rewrite")
    return (f"SELECT {', '.join(cols)}\n"
            f"FROM literature_document ld\n"
            f"JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid\n"
            f"WHERE ld.project_context = 'literev'")


def library_fulltext_held_sql() -> str:
    """Combien d'articles de la BIBLIOTHÈQUE ont leur texte intégral en base : la règle
    de `has_fulltext_chunk_sql`, lue sur la colonne que la base tient juste. Le statut
    global posait un prédicat corrélé deux fois dans des `COUNT(*) FILTER` : deux sondes de
    `document_chunk` par ligne, sur le million de lignes de la bibliothèque, à chaque
    ouverture du panneau Corpus ; puis une semi-jointure sur les morceaux. La colonne se
    compte en un balayage, parallélisable. Ce qui reste à faire est ce que le lot prend
    (`library_fulltext_todo_sql`)."""
    return (f"SELECT COUNT(*) FROM literature_document ld\n"
            f"WHERE ld.project_context = 'literev' AND {has_fulltext_chunk_sql('ld')}")


def library_fulltext_todo_sql() -> str:
    """Combien d'articles de la BIBLIOTHÈQUE un lot « texte intégral » prendrait : le
    prédicat du lot lui-même (`pipeline.fulltext_todo_sql` : sans texte détenu, et pas
    cherché cette semaine), posé dans le WHERE, où PostgreSQL fait de son NOT EXISTS une
    anti-jointure au lieu d'une sonde de `document_chunk` par ligne."""
    from .pipeline import fulltext_todo_sql  # lazy: pipeline imports this module's neighbours
    return (f"SELECT COUNT(*) FROM literature_document ld\n"
            f"WHERE ld.project_context = 'literev' AND {fulltext_todo_sql()}")


@app.get("/enrichment/status")
def get_enrichment_status(scenario_id: Optional[str] = None, scope: Optional[str] = None):
    """Le statut d'enrichissement (PICO, métadonnées, texte intégral).

    Pour un scénario, les compteurs des DEUX portées sont renvoyés dans `by_scope`,
    pour que le panneau puisse dire ce que chaque choix traiterait avant de le lancer.
    Les champs de premier niveau décrivent la portée demandée, `all` par défaut, ce qui
    laisse inchangée la réponse servie jusqu'ici."""
    scope = _scope(scope)
    with engine.connect() as conn:
        if scenario_id:
            row = conn.execute(text(_scope_counts_sql()),
                               {"sid": scenario_id}).mappings().fetchone() or {}
            by_scope = {}
            for name in SCOPES:
                total = int(row.get(f"{name}_total") or 0)
                denom = total or 1
                by_scope[name] = {"total": total}
                for job in ("pico", "metadata", "fulltext"):
                    done = int(row.get(f"{name}_{job}_done") or 0)
                    by_scope[name][job] = {
                        "count": done,
                        "pct": round(done / denom * 100, 1),
                        "todo": int(row.get(f"{name}_{job}_todo") or 0),
                    }
                by_scope[name]["pico"]["rewrite"] = int(row.get(f"{name}_pico_rewrite") or 0)
            chosen = by_scope[scope]
            return {
                "scenario_id": scenario_id,
                "scope": scope,
                "total": chosen["total"],
                "pico": chosen["pico"],
                "metadata": chosen["metadata"],
                "fulltext": chosen["fulltext"],
                "by_scope": by_scope,
            }
        else:
            row = conn.execute(text(f"""
                SELECT
                    COUNT(*) as total,
                    COUNT(*) FILTER (WHERE {pico_done_sql('ld')} AND NOT {pico_todo_sql('ld')}) as with_pico,
                    COUNT(*) FILTER (WHERE {pico_todo_sql('ld')}) as todo_pico,
                    COUNT(*) FILTER (WHERE {pico_todo_sql('ld')} AND ld.pico_json IS NOT NULL) as rewrite_pico,
                    COUNT(*) FILTER (WHERE {metadata_done_sql('ld')}) as with_metadata,
                    COUNT(*) FILTER (WHERE {metadata_todo_sql('ld')}) as todo_metadata
                FROM literature_document ld
                WHERE ld.project_context = 'literev'
            """)).mappings().fetchone()
            # Le texte détenu, compté une fois sur toute la bibliothèque, et non sondé
            # deux fois par ligne (cf. `library_fulltext_held_sql`). Le « à faire » est ce
            # que le lot de la bibliothèque prend (`library_fulltext_todo_sql`) : le total
            # moins le texte détenu comptait aussi les articles cherchés cette semaine, que
            # le lot écarte.
            held = int(conn.execute(text(library_fulltext_held_sql())).scalar() or 0)
            todo = int(conn.execute(text(library_fulltext_todo_sql())).scalar() or 0)
            row = {**row, "with_fulltext": held, "todo_fulltext": todo}

    total = row["total"] or 1
    return {
        "scenario_id": scenario_id,
        "scope": scope,
        "total": row["total"],
        "pico": {"count": row["with_pico"], "pct": round(row["with_pico"] / total * 100, 1),
                 "todo": row["todo_pico"], "rewrite": row["rewrite_pico"]},
        "metadata": {"count": row["with_metadata"], "pct": round(row["with_metadata"] / total * 100, 1),
                     "todo": row["todo_metadata"]},
        "fulltext": {"count": row["with_fulltext"], "pct": round(row["with_fulltext"] / total * 100, 1),
                     "todo": row["todo_fulltext"]},
        "by_scope": None,
    }


# ─── Résultat principal des PICO déjà extraits (key_finding / finding_direction) ──
# Les rédacteurs PICO demandent désormais le résultat principal de chaque article
# (api/pico_map) ; les PICO écrits avant n'en ont pas. Cette passe le complète, une fois
# par article, mis en cache sur la ligne (fusionné dans pico_json), pour TOUS les articles
# pertinents qui en manquent : jamais un échantillon. Le titre et le résumé en entrée, les
# deux champs en sortie, un appel court par article. Lancée par le pipeline après l'étape
# PICO, et par POST /user-scenarios/{id}/findings/run.

#: Aucun plafond par défaut, comme pour toute extraction. FINDINGS_MAX_ARTICLES > 0 en pose
#: un par passe (secours d'exploitation, un jour où le budget LLM doit être tenu).
FINDINGS_MAX_ARTICLES = _env_int("FINDINGS_MAX_ARTICLES", 0, 0)
_FINDINGS_WORKERS = 4
#: Réponses inutilisables (déterministes à température 0) après lesquelles un article n'est
#: plus redemandé. Une panne de l'API, elle, n'est comptée à personne.
_FINDINGS_MAX_ATTEMPTS = 3
_findings_lock = threading.Lock()
_findings_jobs: dict[str, dict[str, Any]] = {}
register_job_registry("findings", _findings_jobs, lock=_findings_lock)

_FINDINGS_ATTEMPTS_SQL = ("CASE WHEN jsonb_typeof(d.pico_json->'findings_attempts') = 'number' "
                          "THEN (d.pico_json->>'findings_attempts')::int ELSE 0 END")
#: Un PICO sans résultat principal : à compléter tant qu'il n'a pas épuisé ses tentatives.
_LACKS_FINDING_SQL = ("d.pico_json IS NOT NULL AND (d.pico_json->>'finding_direction') IS NULL")


def _findings_rows(scenario_id: str) -> list[dict]:
    """Les articles pertinents dont le PICO attend son résultat principal, TOUS (la porte
    de toute l'application), dans l'ordre de pertinence du corpus : un plafond
    d'exploitation prendrait les plus proches de la question, pas les plus petits
    identifiants."""
    thr = _get_scenario_threshold(scenario_id)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(f"""
            SELECT d.id, d.title, d.abstract
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
              AND {_LACKS_FINDING_SQL} AND {_FINDINGS_ATTEMPTS_SQL} < :max_attempts
            ORDER BY {relevance_order_sql('d', 'ars', ':thr')}
        """), {"sid": scenario_id, "thr": thr,
               "max_attempts": _FINDINGS_MAX_ATTEMPTS}).mappings().all()]


def findings_status(scenario_id: str) -> dict[str, Any]:
    """Où en est le scénario, compté sur TOUS ses articles pertinents, en une instruction."""
    thr = _get_scenario_threshold(scenario_id)
    with engine.connect() as conn:
        row = dict(conn.execute(text(f"""
            SELECT COUNT(*) AS n_relevant,
                   COUNT(*) FILTER (WHERE d.pico_json IS NOT NULL) AS n_with_pico,
                   COUNT(*) FILTER (WHERE (d.pico_json->>'finding_direction') IS NOT NULL)
                       AS n_with_finding,
                   COUNT(*) FILTER (WHERE {_LACKS_FINDING_SQL}
                                      AND {_FINDINGS_ATTEMPTS_SQL} < :max_attempts) AS n_pending,
                   COUNT(*) FILTER (WHERE {_LACKS_FINDING_SQL}
                                      AND {_FINDINGS_ATTEMPTS_SQL} >= :max_attempts) AS n_given_up
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
        """), {"sid": scenario_id, "thr": thr,
               "max_attempts": _FINDINGS_MAX_ATTEMPTS}).mappings().first() or {})
    with _findings_lock:
        job = dict(_findings_jobs.get(scenario_id) or {})
    counts = {k: int(row.get(k) or 0) for k in ("n_relevant", "n_with_pico", "n_with_finding",
                                                 "n_pending", "n_given_up")}
    return {
        "scenario_id": scenario_id,
        **counts,
        # Sans PICO, pas de résultat à compléter : c'est le travail des rédacteurs PICO, et
        # le digest compte ces articles comme « pas encore lus pour leur résultat ».
        "n_without_pico": counts["n_relevant"] - counts["n_with_pico"],
        "running": bool(job.get("running")),
        "job": ({**{k: job.get(k, 0) for k in ("total", "done", "failed", "transient", "skipped")},
                 "paused": job.get("paused")} if job else None),
        "error": job.get("error"),
        "max_articles": FINDINGS_MAX_ARTICLES,
    }


def _findings_client():
    """Le client LLM de la passe, en un seul endroit que les tests remplacent. Mesuré sous le
    nom de la passe, non sous celui de ce helper (audit A5-28)."""
    from llm_usage import MeteredOpenAI as _OAI
    return _OAI(timeout=90.0, purpose="findings", background=True)


def _count_finding_attempt(article_id: int) -> None:
    try:
        with engine.begin() as conn:
            conn.execute(text(f"""
                UPDATE literature_document AS d
                SET pico_json = d.pico_json
                    || jsonb_build_object('findings_attempts', {_FINDINGS_ATTEMPTS_SQL} + 1)
                WHERE d.id = :id AND d.pico_json IS NOT NULL
            """), {"id": article_id})
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"findings attempts {article_id}: {e}")


def _fill_findings(scenario_id: str, max_articles: int = 0, lang_directive: str = "") -> dict[str, int]:
    """La passe elle-même, le scénario déjà réservé (`_claim_findings`)."""
    rows = _findings_rows(scenario_id)
    cap = int(max_articles or FINDINGS_MAX_ARTICLES or 0)
    if cap > 0:
        rows = rows[:cap]
    with _findings_lock:
        _findings_jobs[scenario_id].update({"total": len(rows), "done": 0, "failed": 0,
                                            "transient": 0, "skipped": 0, "paused": None})
    if not rows:
        return {"total": 0, "done": 0, "failed": 0}
    # La passe s'arrête quand le fournisseur ne répond plus (panne, quota, configuration)
    # au lieu d'échouer sur chaque article qui reste (audit A5-04).
    watch = ProviderWatch(cooldown=_openai_pause_reason)
    if watch.preflight("findings"):
        with _findings_lock:
            _findings_jobs[scenario_id]["paused"] = watch.reason
            _findings_jobs[scenario_id]["skipped"] = len(rows)
        logger.warning(f"findings {scenario_id}: no call made, {watch.reason}")
        return {"total": len(rows), "done": 0, "failed": 0}
    client = _findings_client()

    def _work(row: dict) -> str:
        aid = row["id"]
        if watch.stopped():
            return "skipped"
        try:
            body, label, source = (row.get("abstract") or "").strip(), "Abstract", "abstract"
            if len(body) < 50:
                # Sans résumé, les méthodes et les résultats du texte intégral.
                with engine.connect() as conn:
                    body = fulltext_excerpt(pico_fulltext_chunks(conn, aid))
                label, source = "Full text, methods and results (excerpt)", "fulltext"
            if not body:
                raise PicoUnreadable("neither an abstract nor a full text to read",
                                     "ni résumé ni texte intégral à lire")
            key_finding, direction = extract_finding(
                client, row.get("title"), body, body_label=label,
                lang_directive=lang_directive, label=f"finding {aid}")
        except PicoUnreadable as e:
            watch.success()                                  # le fournisseur a répondu
            logger.warning(f"finding article {aid}: {e}")
            _count_finding_attempt(aid)
            return "failed"
        except Exception as e:                               # noqa: BLE001
            if is_transient_llm_error(e):
                watch.failure(e)
                _pause_after_llm_error(e)
                logger.warning(f"finding article {aid}: {e} (transient: no attempt charged)")
                return "transient"
            watch.success()
            logger.warning(f"finding article {aid}: {e}")
            _count_finding_attempt(aid)
            return "failed"
        watch.success()
        try:
            with engine.begin() as conn:
                conn.execute(text("""
                    UPDATE literature_document
                    SET pico_json = pico_json || CAST(:f AS jsonb)
                    WHERE id = :id AND pico_json IS NOT NULL
                """), {"id": aid, "f": json.dumps({"key_finding": key_finding,
                                                    "finding_direction": direction,
                                                    "finding_source": source}, ensure_ascii=False)})
        except Exception as e:                               # noqa: BLE001
            logger.warning(f"finding article {aid}: {e}")
            return "failed"
        return "done"

    with ThreadPoolExecutor(max_workers=_FINDINGS_WORKERS) as ex:
        for outcome in ex.map(_work, rows):
            with _findings_lock:
                _findings_jobs[scenario_id][outcome] += 1
    with _findings_lock:
        if watch.reason:
            _findings_jobs[scenario_id]["paused"] = watch.reason
            logger.warning(f"findings {scenario_id} paused, provider unavailable: {watch.reason}")
        return {k: _findings_jobs[scenario_id][k] for k in ("total", "done", "failed")}


def _claim_findings(scenario_id: str) -> bool:
    """Une passe à la fois par scénario : deux passes simultanées paieraient deux fois les
    mêmes articles."""
    with _findings_lock:
        if _findings_jobs.get(scenario_id, {}).get("running"):
            return False
        _findings_jobs[scenario_id] = {"running": True, "started_at": time.time(),
                                       "total": 0, "done": 0, "failed": 0,
                                       "transient": 0, "skipped": 0, "paused": None}
        return True


def _release_findings(scenario_id: str, error: str | None = None) -> None:
    with _findings_lock:
        job = _findings_jobs.setdefault(scenario_id, {})
        job["running"] = False
        if error:
            job["error"] = error[:300]


def run_findings_pass(scenario_id: str, max_articles: int = 0, lang_directive: str = "") -> dict[str, Any]:
    """La passe, SYNCHRONE : pour le pipeline, qui l'enchaîne après l'étape PICO."""
    if not os.getenv("OPENAI_API_KEY"):
        return {"status": "no_llm"}
    if not _claim_findings(scenario_id):
        return {"status": "running"}
    try:
        out = _fill_findings(scenario_id, max_articles, lang_directive)
    except Exception as e:
        _release_findings(scenario_id, str(e))
        raise
    _release_findings(scenario_id)
    return {"status": "done", **out}


def start_findings(scenario_id: str, max_articles: int = 0, lang_directive: str = "") -> dict[str, Any]:
    """La passe en arrière-plan, une à la fois par scénario."""
    if not os.getenv("OPENAI_API_KEY"):
        return {"status": "no_llm"}
    if not _claim_findings(scenario_id):
        return {"status": "running"}

    def _run():
        try:
            _fill_findings(scenario_id, max_articles, lang_directive)
        except Exception as e:                               # noqa: BLE001
            logger.warning(f"findings {scenario_id}: {e}")
            _release_findings(scenario_id, str(e))
            return
        _release_findings(scenario_id)

    threading.Thread(target=_run, daemon=True, name=f"findings-{scenario_id}").start()
    return {"status": "started"}


@app.post("/user-scenarios/{scenario_id}/findings/run")
def run_scenario_findings(scenario_id: str, max_articles: int = 0, lang: Optional[str] = None,
                          _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Complète, en arrière-plan, le résultat principal (`key_finding`,
    `finding_direction`) de TOUS les articles pertinents dont le PICO n'en a pas. Aucun
    plafond sauf `max_articles` ou FINDINGS_MAX_ARTICLES. `lang` : langue de la phrase de
    résultat (anglais sans) ; la direction reste un identifiant anglais.
    Suivi : GET /user-scenarios/{id}/findings/status."""
    _get_user_scenario_or_404(scenario_id)
    directive = _llm_lang_directive(lang) if isinstance(lang, str) and lang.strip() else ""
    out = start_findings(scenario_id, max(0, int(max_articles or 0)), directive)
    status = findings_status(scenario_id)
    return {**out, "n_relevant": status["n_relevant"], "n_pending": status["n_pending"]}


@app.get("/user-scenarios/{scenario_id}/findings/status")
def get_scenario_findings_status(scenario_id: str) -> dict[str, Any]:
    _get_user_scenario_or_404(scenario_id)
    return findings_status(scenario_id)


# ─── Les lots en ARRIÈRE-PLAN ─────────────────────────────────────────────────
# Les trois POST bouclaient sur les appels au modèle DANS la requête, jusqu'à 90 s
# chacun : un lot de quelques centaines d'articles dépassait le délai du proxy,
# l'écran affichait une erreur, et le serveur continuait de travailler (et de payer)
# sans que personne ne le voie. Un lot démarre maintenant en arrière-plan, un à la fois
# par type et par scénario, et se suit par GET /enrichment/jobs, comme l'extraction
# structurée. `wait=true` garde la réponse synchrone d'avant, telle quelle, pour les
# scripts qui appellent ces POST et lisent leur JSON.

ENRICHMENT_KINDS = ("pico", "metadata", "fulltext")
_enrich_jobs_lock = threading.Lock()
_enrich_jobs: dict[tuple[str, str], dict[str, Any]] = {}
register_job_registry("enrichment", _enrich_jobs, lock=_enrich_jobs_lock)


def _batch_worker(kind: str) -> Callable[..., dict]:
    """Le lot synchrone d'un type. Lu à l'appel, pour que les tests puissent le remplacer."""
    return {"pico": extract_pico_batch, "metadata": extract_metadata_batch,
            "fulltext": fetch_fulltext_batch}[kind]


def _job_view(job: dict[str, Any]) -> dict[str, Any]:
    out = dict(job)
    out["elapsed_s"] = round((job.get("finished_ts") or time.time()) - job["started_ts"], 1)
    out.pop("started_ts", None)
    out.pop("finished_ts", None)
    return out


def start_enrichment_batch(kind: str, scenario_id: Optional[str], limit: Optional[int],
                           scope: Optional[str], wait: bool = False,
                           retry_recent: bool = False) -> dict[str, Any]:
    """Lance (ou attend, avec `wait`) le lot `kind`. La portée et la clé du modèle sont
    vérifiées AVANT de lancer quoi que ce soit : une erreur de saisie répond 400 et une
    configuration manquante 503, au lieu d'un job qui échoue dans le dos de l'écran.
    `retry_recent` (texte intégral seulement) : redemander aussi les articles cherchés il
    y a moins de FULLTEXT_RECHECK_AFTER_S."""
    if kind not in ENRICHMENT_KINDS:
        raise HTTPException(status_code=400, detail=say(f"Unknown batch: {kind!r}", f"Lot inconnu : {kind!r}"))
    scope_v = _scope(scope)
    lim = int(limit) if limit and int(limit) > 0 else None
    if kind != "fulltext" and not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(status_code=503, detail=say("No OpenAI key is configured on this server",
                                                        "Clé OpenAI non configurée"))
    worker = _batch_worker(kind)
    # Passé au lot seulement quand on le demande : les autres lots ne le connaissent pas.
    opts: dict[str, Any] = {"retry_recent": True} if (kind == "fulltext" and retry_recent) else {}
    if wait:
        return worker(scenario_id=scenario_id, limit=lim, scope=scope_v, **opts)

    key = (kind, scenario_id or "*")
    with _enrich_jobs_lock:
        current = _enrich_jobs.get(key)
        if current and current.get("status") == "running":
            return {"status": "running", "job": _job_view(current)}
        job: dict[str, Any] = {
            "kind": kind, "scenario_id": scenario_id, "scope": scope_v, "limit": lim, **opts,
            "status": "running", "processed": 0, "total": None,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "started_ts": time.time(), "finished_ts": None,
            "result": None, "error": None,
        }
        _enrich_jobs[key] = job

    def _progress(done: int, total: int) -> None:
        with _enrich_jobs_lock:
            job["processed"], job["total"] = int(done), int(total)

    def _run() -> None:
        try:
            result = worker(scenario_id=scenario_id, limit=lim, scope=scope_v, progress=_progress, **opts)
            with _enrich_jobs_lock:
                job.update(status="done", result=result)
        except HTTPException as e:
            with _enrich_jobs_lock:
                job.update(status="error", error=str(e.detail)[:300])
        except Exception as e:                               # noqa: BLE001 - dit au suivi, jamais avalé
            logger.warning(f"enrichment {kind} {scenario_id}: {e}")
            with _enrich_jobs_lock:
                job.update(status="error", error=str(e)[:300])
        finally:
            with _enrich_jobs_lock:
                job["finished_ts"] = time.time()

    threading.Thread(target=_run, daemon=True,
                     name=f"enrich-{kind}-{scenario_id or 'corpus'}").start()
    with _enrich_jobs_lock:
        return {"status": "started", "job": _job_view(job)}


@app.post("/pico/extract")
def start_pico_batch(scenario_id: Optional[str] = None, limit: int = 0,
                     scope: Optional[str] = None, wait: bool = False,
                     _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Extrait le PICO des articles qui n'en ont pas (ou d'un PICO de faible confiance),
    en arrière-plan ; suivi par GET /enrichment/jobs. `limit` 0 : tout ce qui reste.
    `wait=true` : synchrone, la réponse d'avant ({extracted, skipped, errors, message}).
    `scope` : `all` pour tout le scénario, `relevant` pour son sous-ensemble pertinent."""
    return start_enrichment_batch("pico", scenario_id, limit, scope, wait)


@app.post("/metadata/extract")
def start_metadata_batch(scenario_id: Optional[str] = None, limit: int = 0,
                         scope: Optional[str] = None, wait: bool = False,
                         _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Les métadonnées (devis, effectif, pays, risque de biais) et le score de qualité,
    en arrière-plan ; mêmes paramètres que /pico/extract."""
    return start_enrichment_batch("metadata", scenario_id, limit, scope, wait)


@app.post("/fulltext/fetch")
def start_fulltext_batch(scenario_id: Optional[str] = None, limit: int = 0,
                         scope: Optional[str] = None, wait: bool = False,
                         retry_recent: bool = False,
                         _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Le texte intégral en accès ouvert, téléchargé et rangé, en arrière-plan ; mêmes
    paramètres que /pico/extract. La réponse compte des textes, pas des liens.
    `retry_recent=true` : redemander aussi les articles dont le texte a été cherché il y a
    moins de FULLTEXT_RECHECK_AFTER_S, que le lot écarte sinon."""
    return start_enrichment_batch("fulltext", scenario_id, limit, scope, wait, retry_recent=retry_recent)


@app.get("/enrichment/jobs")
def get_enrichment_jobs(scenario_id: Optional[str] = None) -> dict[str, Any]:
    """Où en sont les lots de ce scénario (ou du corpus entier, sans scénario) : par
    type, `status` (running, done, error), `processed` sur `total`, puis le résultat ou
    l'erreur. `null` : aucun lot lancé depuis le démarrage de l'API."""
    sid = scenario_id or "*"
    with _enrich_jobs_lock:
        jobs = {kind: (_job_view(_enrich_jobs[(kind, sid)]) if (kind, sid) in _enrich_jobs else None)
                for kind in ENRICHMENT_KINDS}
    return {"scenario_id": scenario_id, "jobs": jobs}
