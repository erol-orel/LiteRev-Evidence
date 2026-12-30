"""Variables and model spec generated from PICO, with localisation.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import re
import threading
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import Depends, Query, Request
from sqlalchemy import text

from .core import (GENERATION_JOB_STALE_S, _env_int, _job_beat, _job_is_active, _msg, _norm_lang, app,
                   engine, logger, may_spend, require_api_key, register_job_registry, asked_lang, say, TwoLanguageError)
from .documents import _llm_lang_directive
from .scenario_store import (_get_scenario_name, _get_scenario_threshold, relevant_gate_sql,
                             relevant_gate_tail_sql)
from .param_terms import (_PARAM_PHRASES, _PARAM_TOKENS, PARAM_RX, _param_regex,  # noqa: F401 - re-exported
                          param_terms_join_sql, reports_param_ta_sql)
from .pico_map import CutAnswer, json_completion
from .relevance import _evidence_fingerprint, _get_above_threshold_articles, _has_above_threshold_articles
from llm_usage import LLMTruncated, json_content
from llm_usage import model_for as _model
from llm_usage import writing_effort as _writing_effort

# ─── VARIABLES & MODÈLE AUTO-REMPLI DEPUIS PICO ──────────────────────────────

_VARIABLES_GENERATION_JOBS: dict[str, dict] = {}
register_job_registry("variables", _VARIABLES_GENERATION_JOBS)


# ─── EXTRACTION CIBLÉE DES PARAMÈTRES ÉPIDÉMIOLOGIQUES (famille SEIR) ─────────
#
# Le spec est généré à partir des 25 articles LES PLUS PERTINENTS du corpus. Sur un
# corpus de plusieurs milliers d'articles, ceux qui RAPPORTENT un R0 ou une période
# d'incubation n'y figurent quasiment jamais : le bloc epidemic_parameters ressortait
# vide et l'onglet Modèle annonçait « aucun paramètre extrait de la littérature » pour
# un corpus chikungunya de 2 732 articles, où ces valeurs sont pourtant publiées.
#
# On CHERCHE donc, dans tout le sous-ensemble pertinent, les articles qui MESURENT un
# paramètre (termes de mesure dans le titre ou le résumé), et on n'extrait que sur
# ceux-là, une observation par étude, avec ce qu'elle dit de son incertitude (intervalle
# et sa nature, écart-type, effectif). La mise en commun fait le reste : une méta-analyse
# à effets aléatoires dès que trois études disent leur incertitude
# (seir_model.random_effects_pool), la moyenne pondérée par la qualité sinon
# (seir_model.pool_weighted) ; la valeur servie au modèle reste tirée d'études réelles,
# chacune cliquable, et dit comment elle a été mise en commun.

# Les termes de MESURE par paramètre (EN + FR) et leur regex vivent dans api/param_terms.py,
# avec le drapeau rangé par article qui en dit la présence dans le titre ou le résumé : une
# même source pour le pré-filtre SQL, le filtre Python et ce drapeau.

# Paramètres qui PILOTENT la dynamique : un seul d'entre eux, mesuré dans le corpus,
# suffit à démontrer que le scénario est transmissible (cf. _merge_epidemic_observations).
_TRANSMISSION_PARAMS = ("r0", "serial_interval_days", "incubation_period_days")

# Aucun plafond par défaut : l'extraction lit TOUS les articles pertinents qui mesurent
# un paramètre, jamais un échantillon. EPI_PARAM_MAX_ARTICLES > 0 en pose un (secours
# d'exploitation si le budget LLM doit être tenu un jour donné).
EPI_PARAM_MAX_ARTICLES = _env_int("EPI_PARAM_MAX_ARTICLES", 0, 0)
_EPI_PARAM_BATCH = 10
_EPI_PARAM_WORKERS = 4
# Les passages du texte intégral envoyés avec le titre et le résumé : une fenêtre autour de
# chaque terme de mesure (la valeur suit d'ordinaire le terme), quelques milliers de
# caractères au plus par article.
_EPI_WINDOW_BEFORE = 300
_EPI_WINDOW_AFTER = 600
_EPI_PASSAGES_CHARS = 3000


_PARAM_SCAN_RE = re.compile(_param_regex(), re.IGNORECASE)


def params_mentioned(text: str) -> list[str]:
    """Paramètres épidémiologiques dont un terme de MESURE apparaît dans ce texte
    (titre + résumé + passages du texte intégral), dans l'ordre de _PARAM_PHRASES. Pur,
    testé hors ligne."""
    t = text or ""
    found = []
    for name in _PARAM_PHRASES:
        if re.search(_param_regex([name]), t, re.IGNORECASE):
            found.append(name)
    return found


def _parameter_candidate_articles(scenario_id: str, threshold: float | None = None,
                                  limit: int = 0) -> list[dict]:
    """TOUS les articles du sous-ensemble PERTINENT qui rapportent un paramètre (terme de
    mesure dans le titre, le résumé OU le texte intégral), les meilleurs d'abord : synthèses
    en tête, puis qualité, citations et année. Même porte de screening que partout ailleurs.
    `limit <= 0` : aucun plafond (le cas par défaut).

    Il fallait un résumé, et le terme dans le titre ou le résumé : un article qui ne donne
    son R0 ou sa période d'incubation que dans ses résultats n'était jamais lu, et un
    article sans résumé non plus. Ceux dont le texte intégral porte un terme de mesure
    reçoivent les passages qui l'entourent (`fulltext_passages`)."""
    if threshold is None:
        threshold = _get_scenario_threshold(scenario_id)
    sql = text(f"""
        SELECT d.id, d.title, d.abstract, d.year, d.doi, d.study_design,
               d.quality_score, d.citation_count, d.source,
               -- Le résultat DÉJÀ extrait pour cet article, s'il existe : la règle de la
               -- maison veut que le travail par article soit mis en cache sur sa ligne,
               -- et que seule la réduction soit refaite. Cette extraction ne cachait
               -- rien : chaque régénération des variables renvoyait au modèle les mêmes
               -- résumés, 21 appels de dix résumés de 2 000 caractères sur un scénario
               -- de 9 389 articles, en entier, à chaque fois.
               d.epi_params_json,
               COALESCE(ars.similarity_score, 0) AS similarity,
               ft.in_fulltext
        FROM literature_document d
        JOIN article_scenarios ars ON ars.document_id = d.id
        {param_terms_join_sql('d', 'pt')}
        CROSS JOIN LATERAL (
            SELECT EXISTS (SELECT 1 FROM document_chunk c
                           WHERE c.document_id = d.id
                             AND c.chunk_type IN ('fulltext_section', 'full_text')
                             AND c.content ~* :rx) AS in_fulltext
        ) ft
        WHERE ars.scenario_id = :sid
          AND d.is_duplicate IS NOT TRUE
          AND {relevant_gate_tail_sql('d', 'ars', ':thr')}
          -- Le terme dans le titre ou le résumé : le drapeau rangé par article
          -- (api/param_terms.py), l'expression régulière pour un article qu'il n'a pas
          -- encore atteint. La même réponse, sans relire chaque résumé à chaque appel.
          AND ({reports_param_ta_sql('d', 'pt', ':rx')} OR ft.in_fulltext)
        ORDER BY
          CASE WHEN COALESCE(d.study_design, '') ~* 'systematic|meta-analy|méta-analy' THEN 0 ELSE 1 END,
          d.quality_score DESC NULLS LAST,
          d.citation_count DESC NULLS LAST,
          d.year DESC NULLS LAST,
          d.id
        LIMIT :cap
    """)
    # NULL en LIMIT = pas de limite en SQL : le défaut lit tout le corpus pertinent.
    _cap = int(limit) if int(limit or 0) > 0 else None
    rx = PARAM_RX
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            sql, {"sid": scenario_id, "thr": threshold, "rx": rx, "cap": _cap}).mappings().all()]
        passages = _fulltext_passages(conn, [r["id"] for r in rows if r.get("in_fulltext")], rx)
    for r in rows:
        r["fulltext_passages"] = passages.get(r["id"], "")
        # Ce que le modèle lira de cet article : la clé de son cache (`_epi_cache_hit`).
        r["epi_source"] = "fulltext" if r["fulltext_passages"] else "abstract"
        r["params_mentioned"] = params_mentioned(
            f"{r.get('title') or ''} {r.get('abstract') or ''} {r['fulltext_passages']}")
    return [r for r in rows if r["params_mentioned"]]


# ── Le balayage des candidats, mis en cache par empreinte du corpus (audit A6-08) ──
# Le panneau des paramètres et le compteur de l'onglet SEIR posent la même question à chaque
# ouverture : quels articles pertinents rapportent un paramètre, et lesquels. La réponse est
# décidée en Python, sur le titre, le résumé et les PASSAGES du texte intégral autour de
# chaque terme de mesure (fenêtres fusionnées, 3 000 caractères au plus) : un trigger ne la
# reproduit pas, et un drapeau écrit à l'ingestion changerait `by_parameter` aux marges (un
# terme au-delà de la fenêtre, un terme coupé par un saut de ligne). Elle est donc gardée
# telle que la fonction la rend, contre une EMPREINTE du corpus qui la décide : l'ensemble
# pertinent (la porte, seuil et rerank compris), le texte et les colonnes que la liste
# affiche ou trie de chacun de ses articles, les morceaux de texte intégral qu'ils portent
# (leur nombre et la somme de leurs id : un texte ajouté, retiré ou remplacé la change), la
# version de l'expression régulière. L'empreinte est UNE requête sans expression régulière ;
# le balayage, lui, en lance une sur chaque morceau de texte intégral (5 s sur le scénario
# COVID le 28 octobre). Un texte réécrit sur place sans changer de ligne ne la change pas :
# la durée de vie le rattrape.
PARAM_CANDIDATES_TTL_S = _env_int("PARAM_CANDIDATES_TTL_S", 3600, 0)
_PARAM_CANDIDATES_MAX = 64
_PARAM_CANDIDATES_CACHE: dict[str, tuple[str, float, list[dict]]] = {}
_param_candidates_lock = threading.Lock()
#: Ce que la liste des candidats garde de chaque article : ce que l'API sert, rien de plus.
_CANDIDATE_FIELDS = ("id", "title", "year", "doi", "study_design", "quality_score", "params_mentioned")


def _parameter_candidates_fingerprint(scenario_id: str, threshold: float) -> str:
    """L'empreinte de ce qui décide la liste des candidats. Une requête, sans regex."""
    with engine.connect() as conn:
        row = conn.execute(text(f"""
            WITH rel AS (
                SELECT d.id,
                       hashtext(concat_ws('|', d.id, d.title, d.abstract, d.year, d.doi, d.study_design,
                                          d.quality_score, d.citation_count)) AS h
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id
                WHERE ars.scenario_id = :sid
                  AND d.is_duplicate IS NOT TRUE
                  AND {relevant_gate_tail_sql('d', 'ars', ':thr')}
            )
            SELECT (SELECT COUNT(*) FROM rel) AS n,
                   (SELECT COALESCE(SUM(h::bigint), 0) FROM rel) AS h,
                   (SELECT COUNT(*) FROM document_chunk c
                     WHERE c.document_id IN (SELECT id FROM rel)
                       AND c.chunk_type IN ('fulltext_section', 'full_text')) AS n_chunks,
                   (SELECT COALESCE(SUM(c.id), 0) FROM document_chunk c
                     WHERE c.document_id IN (SELECT id FROM rel)
                       AND c.chunk_type IN ('fulltext_section', 'full_text')) AS chunk_ids
        """), {"sid": scenario_id, "thr": threshold}).mappings().first()
    from .param_terms import PARAM_RX_VERSION
    return f"{threshold}|{PARAM_RX_VERSION}|{row['n']}|{row['h']}|{row['n_chunks']}|{row['chunk_ids']}"


def parameter_candidates(scenario_id: str) -> list[dict]:
    """Les articles pertinents qui rapportent un paramètre, avec ceux qu'ils mesurent : la
    sortie de `_parameter_candidate_articles` sur TOUT le corpus (jamais d'échantillon),
    réduite aux champs que l'API sert, et servie depuis le cache tant que l'empreinte du
    corpus n'a pas bougé. L'extraction payante, elle, relit tout (`_parameter_candidate_articles`)."""
    import time as _time
    threshold = _get_scenario_threshold(scenario_id)
    fp = _parameter_candidates_fingerprint(scenario_id, threshold)
    now = _time.time()
    with _param_candidates_lock:
        hit = _PARAM_CANDIDATES_CACHE.get(scenario_id)
    if hit and hit[0] == fp and now - hit[1] < PARAM_CANDIDATES_TTL_S:
        return [dict(a) for a in hit[2]]
    arts = [{k: a.get(k) for k in _CANDIDATE_FIELDS}
            for a in _parameter_candidate_articles(scenario_id, threshold, 0)]
    with _param_candidates_lock:
        _PARAM_CANDIDATES_CACHE[scenario_id] = (fp, now, arts)
        while len(_PARAM_CANDIDATES_CACHE) > _PARAM_CANDIDATES_MAX:
            _PARAM_CANDIDATES_CACHE.pop(min(_PARAM_CANDIDATES_CACHE, key=lambda k: _PARAM_CANDIDATES_CACHE[k][1]))
    return [dict(a) for a in arts]


def _fulltext_passages(conn, ids: list[int], rx: str) -> dict[int, str]:
    """{id: passages} : pour chaque article, le texte intégral autour de chaque terme de
    mesure (une fenêtre par occurrence, les fenêtres qui se chevauchent fusionnées), au
    plus `_EPI_PASSAGES_CHARS` caractères. Le type de morceau actuel d'abord, l'ancien à
    défaut, pour ne pas lire deux fois le même texte."""
    if not ids:
        return {}
    rows = conn.execute(text("""
        SELECT document_id, chunk_type, content
        FROM document_chunk
        WHERE document_id = ANY(CAST(:ids AS bigint[]))
          AND chunk_type IN ('fulltext_section', 'full_text')
          AND content ~* :rx
        ORDER BY document_id, (chunk_type = 'fulltext_section') DESC, chunk_index, id
    """), {"ids": list(ids), "rx": rx}).all()
    by_doc: dict[int, list[tuple[str, str]]] = {}
    for doc_id, kind, content in rows:
        by_doc.setdefault(int(doc_id), []).append((kind, content or ""))
    out: dict[int, str] = {}
    for doc_id, chunks in by_doc.items():
        kind = chunks[0][0]
        kept: list[str] = []
        used = 0
        for k, content in chunks:
            if k != kind:
                continue
            body = " ".join(content.split())
            spans: list[list[int]] = []
            for m in _PARAM_SCAN_RE.finditer(body):
                lo, hi = max(0, m.start() - _EPI_WINDOW_BEFORE), min(len(body), m.end() + _EPI_WINDOW_AFTER)
                if spans and lo <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], hi)
                else:
                    spans.append([lo, hi])
            for lo, hi in spans:
                window = body[lo:hi].strip()
                # Les morceaux se recouvrent : une fenêtre déjà lue n'est pas reprise, et
                # celle qui la prolonge (coupée au bout du morceau précédent) la remplace.
                if not window or any(window in w for w in kept):
                    continue
                shorter = next((j for j, w in enumerate(kept) if w in window), None)
                if shorter is not None:
                    used -= len(kept.pop(shorter))
                room = _EPI_PASSAGES_CHARS - used
                if room < 200:
                    break
                if len(window) > room:
                    window = window[:room].rsplit(" ", 1)[0]
                kept.append(window)
                used += len(window)
            if _EPI_PASSAGES_CHARS - used < 200:
                break
        if kept:
            out[doc_id] = " [...] ".join(kept)
    return out


_EPI_EXTRACT_SYSTEM = (
    "You extract epidemiological parameters from study abstracts and, when an article "
    "carries them, from passages of its full text around the measurement terms, for a "
    "compartmental (SEIR family) model. Report ONLY values the text states for the disease "
    "under study: never infer, never carry a value over from another disease, never invent. "
    "Normalise units: r0 is a ratio; serial_interval_days, incubation_period_days, "
    "infectious_period_days and immunity_duration_days are in DAYS; cfr is a PROPORTION "
    "between 0 and 1 (a case fatality of 1.5 percent is 0.015). When a study gives a "
    "range or an interval, put its central value in value and the bounds in ci_low and "
    "ci_high, and say what the bounds are in interval: \"ci\" for a confidence or credible "
    "interval (its level in percent in level, 95 when the text does not say), \"iqr\" for "
    "an interquartile range, \"range\" for a minimum and a maximum, null when the text does "
    "not say. Give sd when the text reports a standard deviation (in the unit of value), "
    "and n, the number of cases, patients or transmission pairs the estimate rests on, "
    "when the text states it; never guess them. Return ONLY JSON: {\"articles\": [{\"id\": "
    "<id>, \"disease\": <name or null>, \"parameters\": [{\"name\": <one of r0, "
    "serial_interval_days, incubation_period_days, infectious_period_days, cfr, "
    "immunity_duration_days>, \"value\": <number>, \"ci_low\": <number or null>, "
    "\"ci_high\": <number or null>, \"interval\": <\"ci\", \"iqr\", \"range\" or null>, "
    "\"level\": <number or null>, \"sd\": <number or null>, \"n\": <integer or null>, "
    "\"quote\": <the sentence of the text that states this value, copied exactly, at most "
    "300 characters, containing the figure>}]}]}. "
    "An article that reports no usable value gets an empty parameters list."
)

#: What the extraction may say of an observation's bounds, and the fields that let the
#: random-effects pool derive its standard error (seir_model.observation_effect). Each is
#: kept only when it is readable; a result cached before they were asked has none, and its
#: bounds are read as a 95 percent interval, named so in the pool.
_EPI_INTERVAL_KINDS = ("ci", "iqr", "range")


def _epi_uncertainty_fields(p: dict, lo: float | None, hi: float | None) -> dict[str, Any]:
    """The uncertainty an extracted parameter carries beyond its bounds, cleaned: the kind
    of its bounds (only with bounds), the level of a confidence interval in percent (one
    written as a fraction, 0.9, is 90 percent), a positive standard deviation, a whole
    sample size of at least 1. Pure."""
    import seir_model as _seir
    out: dict[str, Any] = {}
    kind = str(p.get("interval") or "").strip().lower()
    if lo is not None and hi is not None and kind in _EPI_INTERVAL_KINDS:
        out["interval"] = kind
        level = _seir._num_or_none(p.get("level"))
        if level is not None and 0 < level < 1:
            # A level written as a fraction (0.9) was dropped, and the interval then read
            # as a 95 percent one: as seir_model.z_for_level reads it, it is 90 percent.
            level *= 100.0
        if kind == "ci" and level is not None and 50 <= level < 100:
            out["level"] = level
    sd = _seir._num_or_none(p.get("sd"))
    if sd is not None and sd > 0:
        out["sd"] = sd
    n = _seir._num_or_none(p.get("n"))
    if n is not None and n >= 1 and float(n).is_integer():
        out["n"] = int(n)
    return out


def _epi_llm_client():
    """Client LLM de l'extraction (une seule couture, que les tests remplacent). Mesuré sous
    le nom de la passe : construit par un helper, il l'était sous le nom du helper (audit
    A5-28)."""
    from llm_usage import MeteredOpenAI as _OAI
    return _OAI(timeout=120.0, purpose="epidemic_parameters", background=True)


def _epi_extract_batch(client, batch: list[dict], disease_hint: str | None) -> list[dict]:
    """Un appel LLM pour un lot d'articles. Renvoie [{id, disease, parameters:[...]}].

    LÈVE en cas d'échec, et `LLMTruncated` quand la réponse est coupée au plafond : c'est
    `_epi_extract_resilient` qui décide (scinder le lot, le compter perdu). Le lot perdu
    renvoyait [], indistinguable d'un lot sans valeur, et un lot coupé l'était de nouveau,
    identique, à chaque régénération."""
    import json as _json
    items = []
    for a in batch:
        item = {
            "id": int(a["id"]),
            "title": (a.get("title") or "")[:300],
            "abstract": (a.get("abstract") or "")[:2000],
            "looks_like": a.get("params_mentioned") or [],
        }
        if a.get("fulltext_passages"):
            item["fulltext_passages"] = a["fulltext_passages"]
        items.append(item)
    payload = {"disease_of_interest": disease_hint or None, "articles": items}
    resp = client.chat.completions.create(
        model=_model("bulk"),
        messages=[{"role": "system", "content": _EPI_EXTRACT_SYSTEM},
                  {"role": "user", "content": _json.dumps(payload, ensure_ascii=False)}],
        temperature=0, seed=42, max_tokens=3000,
        response_format={"type": "json_object"},
    )
    data = _json.loads(json_content(resp, f"epidemic parameters ({len(batch)} articles)"))
    return [a for a in (data.get("articles") or []) if isinstance(a, dict)] if isinstance(data, dict) else []


def _epi_extract_resilient(client, batch: list[dict], disease_hint: str | None) -> dict[str, Any]:
    """Un lot, repris s'il est coupé : scindé en deux moitiés, chacune demandée une fois.

    Renvoie {articles, failed_ids, split}. `failed_ids` : les articles qu'aucune réponse
    n'a couverts (lot ou moitié en échec), comptés et rapportés au lieu de disparaître."""
    ids = [int(a["id"]) for a in batch]
    try:
        return {"articles": _epi_extract_batch(client, batch, disease_hint),
                "failed_ids": [], "split": False}
    except LLMTruncated as cut:
        if len(batch) < 2:
            logger.warning(f"epidemic parameter extraction: article {ids} {cut}")
            return {"articles": [], "failed_ids": ids, "split": False}
        logger.warning(f"epidemic parameter extraction: lot de {len(batch)} coupé au plafond, "
                       f"scindé en deux.")
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"epidemic parameter extraction batch: {e}")
        return {"articles": [], "failed_ids": ids, "split": False}
    out: dict[str, Any] = {"articles": [], "failed_ids": [], "split": True}
    half = (len(batch) + 1) // 2
    for part in (batch[:half], batch[half:]):
        try:
            out["articles"] += _epi_extract_batch(client, part, disease_hint)
        except Exception as e:                               # noqa: BLE001 - coupé encore, ou panne
            logger.warning(f"epidemic parameter extraction, demi-lot de {len(part)}: {e}")
            out["failed_ids"] += [int(a["id"]) for a in part]
    return out


#: Version du format mis en cache. L'incrémenter invalide les lignes déjà extraites.
#: Not bumped for the per-parameter standard errors, the fractional level or the prediction
#: draw: the cache keeps the raw answer, and each is applied when it is read.
EPI_PARAM_VERSION = 1


def _epi_hint_key(disease_hint: str | None) -> str | None:
    """La clé sous laquelle l'indice de maladie d'une extraction est comparé : celle de la
    maladie (api/diseases.disease_key), pas le nom du scénario tel quel. Le cache était
    comparé au nom entier : renommer le scénario, ou en ouvrir un second sur la même
    maladie, repayait toute l'extraction (audit A6-10). Pure."""
    if not disease_hint or not str(disease_hint).strip():
        return None
    from .diseases import disease_key                     # lazy: diseases is loaded after this module
    return disease_key(disease_hint) or None


def _epi_cache_hit(row: dict, disease_hint: str | None) -> dict | None:
    """Le résultat en cache de cet article, s'il est utilisable.

    Un résultat VIDE est un fait, pas une absence : « cet article mentionne un paramètre
    et n'en donne aucune valeur exploitable » a coûté un appel au modèle et vaut d'être
    gardé. Le cache porte l'indice de maladie qui a servi, parce que la réponse en
    dépend : un autre indice est un défaut de cache, pas une erreur."""
    cached = row.get("epi_params_json")
    if not isinstance(cached, dict):
        return None
    if int(cached.get("v") or 0) != EPI_PARAM_VERSION:
        return None
    if _epi_hint_key(cached.get("hint")) != _epi_hint_key(disease_hint):
        return None
    # Ce que le modèle avait lu : un résultat tiré du seul résumé ne vaut plus quand des
    # passages du texte intégral sont arrivés depuis (la valeur est souvent là). Les
    # entrées écrites avant ce champ venaient toutes du résumé.
    if (cached.get("src") or "abstract") != (row.get("epi_source") or "abstract"):
        return None
    return {"id": int(row["id"]), "disease": cached.get("disease"),
            "parameters": cached.get("parameters") or []}


def epi_has_value_sql(doc: str = "d") -> str:
    """L'article a DONNÉ au moins un paramètre épidémiologique : son extraction en cache
    porte une liste `parameters` non vide. VRAI ou FAUX, jamais NULL. Pur.

    `jsonb_typeof(epi_params_json) = 'object'` comptait aussi le résultat VIDE qu'on garde
    en cache (« cet article mentionne un paramètre et n'en donne aucune valeur »), si bien
    que le registre et le contrat des sorties annonçaient comme « avec une valeur » des
    articles qui n'en ont aucune (audit A6-17)."""
    return (f"COALESCE(jsonb_typeof({doc}.epi_params_json->'parameters') = 'array'"
            f" AND jsonb_array_length(CASE WHEN jsonb_typeof({doc}.epi_params_json->'parameters')"
            f" = 'array' THEN {doc}.epi_params_json->'parameters' ELSE '[]'::jsonb END) > 0, FALSE)")


def _epi_cache_write(results: list[dict], sources: dict[int, str],
                     disease_hint: str | None) -> int:
    """Écrit sur la ligne de chaque article ce que le modèle en a dit. Une fois pour
    toutes : la réduction (agrégation sur tout le sous-ensemble pertinent) se refait sans
    rien repayer. `sources` : {id candidat: ce que le modèle a lu, abstract ou fulltext}."""
    import json as _json
    rows = [{"id": int(r["id"]),
             "j": _json.dumps({"v": EPI_PARAM_VERSION, "hint": disease_hint or None,
                               "src": sources.get(int(r["id"])) or "abstract",
                               "disease": r.get("disease"),
                               "parameters": r.get("parameters") or []}, ensure_ascii=False)}
            for r in results if _as_int(r.get("id")) in sources]
    if not rows:
        return 0
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE literature_document
                SET epi_params_json = CAST(:j AS jsonb), epi_params_at = NOW()
                WHERE id = :id
            """), rows)
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"cache des paramètres épidémiologiques: {_e}")
        return 0
    return len(rows)


def _epi_stamp_considered(scenario_id: str, threshold: float | None,
                          candidate_ids: list[int]) -> int:
    """Date `epi_params_at` sur chaque article pertinent que la passe vient d'examiner sans
    avoir rien à lui demander : celui dont le texte ne porte aucun terme de mesure.

    « Examiné » ne veut pas dire « envoyé au modèle ». La passe lit le titre, le résumé et
    le texte intégral de TOUT le sous-ensemble pertinent pour choisir ses candidats, et un
    article qui ne mesure aucun paramètre est une réponse, pas un oubli : il n'en portera
    jamais un, quoi qu'on dépense. Sans cette date, le panneau de complétude comptait ces
    articles comme un manque à combler à un appel de modèle par article, pour toujours :
    « 221 sur 819 », partiel, sur une revue dont les 221 candidats sont tous lus.

    Les candidats sont EXCLUS : leur date vient de `_epi_cache_write`, quand le modèle a
    répondu. Celui qu'un plafond a laissé de côté reste donc un manque, et c'en est un.
    Rien n'est écrit dans `epi_params_json`, qui garde son sens : ce que le modèle a dit
    d'un article qu'il a lu."""
    if threshold is None:
        threshold = _get_scenario_threshold(scenario_id)
    try:
        with engine.begin() as conn:
            return int(conn.execute(text(f"""
                UPDATE literature_document AS d
                   SET epi_params_at = NOW()
                  FROM article_scenarios ars
                 WHERE ars.document_id = d.id
                   AND ars.scenario_id = :sid
                   AND d.is_duplicate IS NOT TRUE
                   AND d.epi_params_at IS NULL
                   AND NOT (d.id = ANY(CAST(:cands AS bigint[])))
                   AND {relevant_gate_tail_sql('d', 'ars', ':thr')}
            """), {"sid": scenario_id, "thr": threshold,
                   "cands": [int(i) for i in candidate_ids]}).rowcount or 0)
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"Paramètres épidémiologiques {scenario_id}: date non posée ({_e})")
        return 0


def _as_int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def extract_epidemic_observations(scenario_id: str, disease_hint: str | None = None,
                                  threshold: float | None = None,
                                  max_articles: int = 0,
                                  progress: Callable[[dict], None] | None = None) -> dict[str, Any]:
    """Cherche dans TOUT le corpus pertinent les articles qui rapportent un paramètre
    épidémiologique et en extrait une observation par étude. Aucun échantillonnage :
    `max_articles <= 0` (le défaut) lit tous les articles qui en mesurent un.

    Renvoie ``{params: {nom: {observations: [{article_id, value, ci_low, ci_high}]}},
    disease, n_candidates, n_articles_used, n_with_values}``. Sans clé OpenAI :
    les candidats sont comptés, aucune observation n'est produite."""
    import os as _os
    from concurrent.futures import ThreadPoolExecutor

    candidates = _parameter_candidate_articles(scenario_id, threshold, max_articles or 0)
    # `articles` : de quoi TRACER la provenance. Ces articles sont hors des 25 plus
    # pertinents qui servent au reste du spec ; sans eux dans le pool de provenance,
    # _attach_model_spec filtrerait justement les observations qu'on vient de mesurer.
    out: dict[str, Any] = {
        "params": {}, "disease": None, "n_candidates": len(candidates),
        "n_from_fulltext": sum(1 for a in candidates if a.get("fulltext_passages")),
        "n_articles_used": 0, "n_with_values": 0,
        # Ce que l'extraction a FAIT, pas seulement ce qu'elle a trouvé. Sans ces
        # compteurs, une panne complète du modèle se lisait comme un constat sur la
        # littérature.
        "n_batches": 0, "n_batches_failed": 0, "n_batches_split": 0, "n_from_cache": 0,
        "n_not_examined": 0, "failed_article_ids": [], "n_dated": 0,
        "status": "no_key" if not _os.getenv("OPENAI_API_KEY") else "ok",
        "articles": [{"id": a["id"], "title": a.get("title"), "year": a.get("year"),
                      "doi": a.get("doi"), "quality_score": a.get("quality_score"),
                      "study_design": a.get("study_design"), "source": a.get("source"),
                      "params_mentioned": a.get("params_mentioned"),
                      "from_fulltext": bool(a.get("fulltext_passages"))} for a in candidates],
    }
    if not candidates or not _os.getenv("OPENAI_API_KEY"):
        # Aucun candidat, avec une clé : la passe a bel et bien lu tout le sous-ensemble
        # pertinent et n'y a trouvé aucun terme de mesure. C'est un résultat, et il se date.
        if not candidates and _os.getenv("OPENAI_API_KEY"):
            out["n_dated"] = _epi_stamp_considered(scenario_id, threshold, [])
        return out
    try:
        client = _epi_llm_client()
    except Exception as _e:                                  # noqa: BLE001 - SDK absent ou clé illisible
        logger.warning(f"Extraction des paramètres {scenario_id}: client LLM indisponible ({_e})")
        # Rien n'a été examiné : ni date, ni « ok ». `status` restait « ok » ici, donc une
        # panne du fournisseur se lisait comme une passe réussie sans valeur trouvée.
        out["status"] = "llm_unavailable"
        return out                                           # les candidats restent comptés
    # ── map : ce qui est déjà extrait n'est pas redemandé ────────────────────
    cached, to_ask = [], []
    for a in candidates:
        hit = _epi_cache_hit(a, disease_hint)
        (cached.append(hit) if hit else to_ask.append(a))
    batches = [to_ask[i:i + _EPI_PARAM_BATCH] for i in range(0, len(to_ask), _EPI_PARAM_BATCH)]
    valid_ids = {int(a["id"]) for a in candidates}
    diseases: dict[str, int] = {}
    fresh: list[list[dict]] = []
    runs: list[dict] = []
    if batches:
        _done_batches = [0]

        def _one_batch(b: list[dict]) -> dict[str, Any]:
            run = _epi_extract_resilient(client, b, disease_hint)
            _done_batches[0] += 1
            if progress is not None:
                # Un signe de vie par lot pour le job qui héberge la passe (audit A6-02).
                try:
                    progress({"phase": "epidemic_parameters", "batches_done": _done_batches[0],
                              "batches": len(batches)})
                except Exception as _pe:                     # noqa: BLE001 - un suivi ne casse rien
                    logger.warning(f"Paramètres épidémiologiques {scenario_id}: progress callback: {_pe}")
            return run

        with ThreadPoolExecutor(max_workers=_EPI_PARAM_WORKERS) as ex:
            runs = list(ex.map(_one_batch, batches))
        fresh = [r["articles"] for r in runs]
    # ── Ce que les lots ont fait, compté ─────────────────────────────────────
    # Un lot en échec (quota, délai, clé invalide, réponse malformée) renvoyait [] et
    # devenait indistinguable d'un lot où aucun article ne donne de valeur. Sur une
    # panne complète, le relecteur lisait « aucune valeur exploitable dans les articles
    # qui mentionnent un paramètre » : une affirmation définitive sur 205 articles que
    # le modèle n'a jamais examinés. Un lot coupé au plafond est désormais scindé ; ce qui
    # échoue encore est compté, lot par lot et article par article.
    _failed = sum(1 for r in runs if r["failed_ids"])
    out["n_batches"] = len(batches)
    out["n_batches_failed"] = _failed
    out["n_batches_split"] = sum(1 for r in runs if r["split"])
    out["n_from_cache"] = len(cached)
    out["failed_article_ids"] = sorted({i for r in runs for i in r["failed_ids"]})
    _asked_ids = {int(a["id"]) for b in batches for a in b}
    _answered_ids = {i for r in fresh for a in r if (i := _as_int(a.get("id"))) is not None}
    out["n_not_examined"] = len(_asked_ids - _answered_ids)
    if _failed:
        logger.warning(f"Paramètres épidémiologiques {scenario_id}: {_failed}/{len(batches)} "
                       f"lots en échec ; {out['n_not_examined']} articles non examinés.")
    _written = _epi_cache_write([a for r in fresh for a in r],
                                {int(a["id"]): a.get("epi_source") or "abstract" for a in candidates},
                                disease_hint)
    if _written:
        logger.info(f"Paramètres épidémiologiques {scenario_id}: {_written} articles mis en "
                    f"cache, {len(cached)} relus depuis le cache.")
    import seir_model as _seir
    from .diseases import disease_key                     # lazy: diseases is loaded after this module
    from .extraction import quote_in_text
    # What each article's answer was read from (title, abstract and the full-text passages),
    # exactly as `_epi_extract_batch` sent it.
    texts = {int(a["id"]): " ".join(str(a.get(k) or "") for k in ("title", "abstract", "fulltext_passages"))
             for a in candidates}
    for res in [cached] + fresh:
        for art in res:
            try:
                aid = int(art.get("id"))
            except (TypeError, ValueError):
                continue
            if aid not in valid_ids:
                continue                                     # id inventé : ignoré
            got = False
            # The disease this article measured, on EVERY observation: an R0 of A(H9N2) is
            # not an R0 of A(H5N1), and the pools are kept apart by it below.
            art_disease = str(art.get("disease") or "").strip() or None
            source_text = texts.get(aid, "")
            for p in (art.get("parameters") or []):
                if not isinstance(p, dict):
                    continue
                name = str(p.get("name") or "").strip()
                val = _seir._num_or_none(p.get("value"))
                if name not in _PARAM_PHRASES or val is None:
                    continue
                obs = {"article_id": aid, "value": val, "disease": art_disease,
                       "disease_key": disease_key(art_disease) if art_disease else ""}
                # The sentence the value was read in, and whether it is really in the text
                # the model was given: the structured extraction has checked its quotes
                # since the start, these had none at all (audit analysis-7).
                quote = str(p.get("quote") or "").strip()[:300] or None
                if quote:
                    obs["quote"] = quote
                    obs["quote_verified"] = quote_in_text(quote, source_text) if source_text else None
                lo, hi = _seir._num_or_none(p.get("ci_low")), _seir._num_or_none(p.get("ci_high"))
                if lo is not None and hi is not None and lo < hi:
                    obs["ci_low"], obs["ci_high"] = lo, hi
                else:
                    lo = hi = None
                # What the bounds are, and the sample size and standard deviation: what the
                # random-effects pool needs to weigh the study (seir_model.observation_effect).
                obs.update(_epi_uncertainty_fields(p, lo, hi))
                out["params"].setdefault(name, {"observations": []})["observations"].append(obs)
                got = True
            if got:
                out["n_with_values"] += 1
                if art_disease:
                    diseases[art_disease] = diseases.get(art_disease, 0) + 1
    # Les articles réellement examinés : ceux relus du cache, plus ceux dont un lot a
    # répondu. Il annonçait `len(candidates)` quoi qu'il arrive, donc 205 articles
    # examinés sur une panne où aucun ne l'avait été.
    out["n_articles_used"] = len(cached) + len(_answered_ids)
    # Indisponible quand AUCUN article demandé n'a reçu de réponse ; partiel quand une
    # partie seulement (un demi-lot coupé deux fois ne rend pas le reste du lot muet).
    out["status"] = ("llm_unavailable" if _asked_ids and not (_answered_ids & _asked_ids)
                     else "llm_partial" if _failed or out["n_not_examined"]
                     else "ok")
    if diseases:
        out["disease"] = max(diseases.items(), key=lambda kv: kv[1])[0]
    # Each parameter is pooled WITHIN one disease. Every observation of `r0` went into one
    # pool, so a review of A(H5N1) that also holds A(H9N2) papers published one R0 for both
    # (audit analysis-7). The review's disease stays in `params`; the others are kept aside,
    # named and counted, rather than averaged in.
    out["params"], out["params_other_diseases"], out["n_other_disease_observations"] = \
        split_params_by_disease(out["params"], disease_key(out["disease"]) if out.get("disease") else "")
    if out["n_other_disease_observations"]:
        logger.info(f"Paramètres épidémiologiques {scenario_id}: {out['n_other_disease_observations']} "
                    f"observations d'une autre maladie que {out.get('disease')!r} tenues à part "
                    f"({', '.join(sorted(out['params_other_diseases']))}).")
    # Ce que la passe a lu sans avoir à le demander : les pertinents qui ne mesurent rien.
    out["n_dated"] = _epi_stamp_considered(scenario_id, threshold, sorted(valid_ids))
    logger.info(f"Paramètres épidémiologiques {scenario_id}: {len(candidates)} articles candidats, "
                f"{out['n_with_values']} avec une valeur, {out['n_dated']} sans terme de "
                f"mesure, paramètres={sorted(out['params'])}")
    return out


def split_params_by_disease(params: dict[str, Any], main_key: str) -> tuple[dict, dict, int]:
    """(the review's disease, the others, how many observations the others hold). PURE.

    `params` is {parameter: {"observations": [...]}} where each observation says which
    disease its article measured (`disease_key`). The parameters of the review's disease,
    and the observations that name no disease, stay in the first block; every other disease
    gets its own, so nothing is lost and nothing is averaged across two diseases. With no
    main disease (none was read), everything stays as it was."""
    if not main_key:
        return params, {}, 0
    kept: dict[str, Any] = {}
    others: dict[str, dict[str, Any]] = {}
    n = 0
    for name, blk in params.items():
        obs = (blk or {}).get("observations") or []
        mine = [o for o in obs if not o.get("disease_key") or o["disease_key"] == main_key]
        if mine:
            kept[name] = {**blk, "observations": mine}
        for o in obs:
            key = o.get("disease_key")
            if key and key != main_key:
                n += 1
                (others.setdefault(key, {}).setdefault(name, {"observations": []})["observations"].append(o))
    return kept, others, n


def _epi_meta(targeted: dict) -> dict[str, Any]:
    """Les compteurs de l'extraction ciblée tels que le spec les garde dans `_meta` : ce
    qu'elle a trouvé, ET ce qu'elle n'a pas pu lire (lots perdus, articles non examinés)."""
    return {
        "epidemic_parameter_candidates": int(targeted.get("n_candidates", 0)),
        "epidemic_parameter_articles_with_values": int(targeted.get("n_with_values", 0)),
        "epidemic_parameter_from_fulltext": int(targeted.get("n_from_fulltext", 0)),
        "epidemic_parameter_batches": int(targeted.get("n_batches", 0)),
        "epidemic_parameter_batches_failed": int(targeted.get("n_batches_failed", 0)),
        "epidemic_parameter_batches_split": int(targeted.get("n_batches_split", 0)),
        "epidemic_parameter_not_examined": int(targeted.get("n_not_examined", 0)),
        "epidemic_parameter_failed_article_ids": list(targeted.get("failed_article_ids") or []),
        # Observations of a disease other than the review's, kept out of the pools and named.
        "epidemic_parameter_other_disease_observations": int(targeted.get("n_other_disease_observations", 0)),
        "epidemic_parameter_other_diseases": sorted(targeted.get("params_other_diseases") or {}),
        "epidemic_parameter_quotes": sum(
            1 for blk in (targeted.get("params") or {}).values()
            for o in (blk or {}).get("observations") or [] if o.get("quote")),
    }


def _uncertainty_size(o: dict) -> int:
    """How much of its uncertainty an observation states: its bounds, their kind, a
    standard deviation, a sample size. Pure."""
    return sum(1 for k in ("ci_low", "interval", "sd", "n") if o.get(k) is not None)


def merge_epidemic_observations(block, targeted) -> dict:
    """Fusionne les observations CIBLÉES dans le bloc `epidemic_parameters` du LLM
    narratif (PUR, testé hors ligne).

    Les observations ciblées viennent d'articles qui MESURENT le paramètre : elles
    s'ajoutent à celles du bloc narratif, dédupliquées par (paramètre, article). Un
    paramètre absent du bloc narratif est créé. `applicable` passe à true lorsqu'un
    paramètre de TRANSMISSION est mesuré par au moins un article : le corpus le
    démontre, quoi qu'ait répondu le premier appel sur ses 25 articles."""
    merged = dict(block) if isinstance(block, dict) else {}
    tparams = (targeted or {}).get("params") or {}
    for name, blk in tparams.items():
        cur = dict(merged.get(name)) if isinstance(merged.get(name), dict) else {}
        obs = [o for o in (cur.get("observations") or []) if isinstance(o, dict)]
        seen = {(o.get("article_id"), o.get("value")): i for i, o in enumerate(obs)}
        for o in blk.get("observations") or []:
            key = (o.get("article_id"), o.get("value"))
            if key not in seen:
                seen[key] = len(obs)
                obs.append(o)
            elif _uncertainty_size(o) > _uncertainty_size(obs[seen[key]]):
                # The same value of the same paper, read by both passes: the targeted one
                # keeps it when it says how sure the paper is (the narrative pass gives the
                # value alone), or the random-effects pool would lose that study's weight.
                obs[seen[key]] = o
        cur["observations"] = obs
        # Provenance = les articles réellement mesurés (l'UI les rend cliquables).
        prov = list(dict.fromkeys([o["article_id"] for o in obs if o.get("article_id") is not None]))
        if prov:
            cur["provenance"] = prov
            cur["n_studies"] = len(prov)
        cur.setdefault("unit", "ratio" if name == "r0" else ("proportion" if name == "cfr" else "days"))
        merged[name] = cur
    if any(tparams.get(p, {}).get("observations") for p in _TRANSMISSION_PARAMS):
        merged["applicable"] = True
    if (targeted or {}).get("disease") and not merged.get("population_disease"):
        merged["population_disease"] = targeted["disease"]
    return merged


# ─── MODEL SPEC (Phase 1) : schéma machine + provenance ──────────────────────
# La littérature définit la SPÉCIFICATION du modèle (outcome, variables
# explicatives, algorithme). Les données d'entraînement viendront ensuite de
# l'utilisateur (CSV/XLSX) et de flux publics. Ces helpers normalisent la sortie
# LLM en un spec déterministe, exploitable par la machine, et tracé (provenance)
# vers les articles sources. Tout est ADDITIF : les clés existantes de
# variables_json restent intactes pour ne pas casser le frontend.

MODEL_SPEC_SCHEMA = "model_spec/1.0"

_TASK_TYPES = {"classification", "regression", "count", "survival"}
_DTYPES = {"float", "int", "bool", "category", "datetime"}
_FEATURE_SOURCES = {"user", "public_api", "seir"}
_ALGO_FAMILIES = {
    "gradient_boosting", "lightgbm", "xgboost", "random_forest", "logistic_regression",
    "linear_regression", "elasticnet", "svm", "mlp", "cox_ph", "knn",
    "prophet", "sarimax", "extremal_rf",
}
# Familles de PRÉVISION de série temporelle (routées hors du flux tabulaire par
# model_trainer). Une cible numérique s'impose → task_type ramené à 'regression'.
_TS_ALGO_FAMILIES = {"prophet", "sarimax"}
_METRICS = {"roc_auc", "average_precision", "rmse", "mae", "r2", "c_index", "pinball"}
_CV_STRATEGIES = {"stratified_kfold", "kfold", "timeseries"}


def _slug_identifier(name: str, used: set[str]) -> str:
    """snake_case, identifiant valide et unique (pour colonnes CSV/DataFrame)."""
    import re as _re
    import unicodedata as _ud
    # Replier les accents (é -> e) avant de slugifier, sinon ils deviennent des "_".
    folded = _ud.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    base = _re.sub(r"[^a-z0-9]+", "_", folded.strip().lower()).strip("_")
    if not base or not _re.match(r"^[a-z_]", base):
        base = ("var_" + base).strip("_") if base else "var"
    candidate, i = base, 2
    while candidate in used:
        candidate = f"{base}_{i}"
        i += 1
    used.add(candidate)
    return candidate


def _coerce_enum(value: Any, allowed: set[str], default: str) -> str:
    v = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return v if v in allowed else default


def _infer_algo_family(text_blob: str) -> str:
    t = (text_blob or "").lower()
    table = [
        (("extremal", "quantile forest", "quantile regression forest", "forêt quantile", "foret quantile", "surge", "extreme quantile"), "extremal_rf"),
        (("xgboost", "lightgbm", "gradient boost", "gradient_boost", "boosting", "gbm"), "gradient_boosting"),
        (("random forest", "random_forest", "forêt aléatoire", "foret aleatoire"), "random_forest"),
        (("logistic", "logistique"), "logistic_regression"),
        (("cox", "proportional hazard", "survie", "survival"), "cox_ph"),
        (("ridge", "lasso", "elastic"), "elasticnet"),
        (("linear regression", "régression linéaire", "regression lineaire", "ols", "moindres carrés"), "linear_regression"),
        (("svm", "support vector"), "svm"),
        (("neural", "mlp", "deep", "réseau de neur", "reseau de neur"), "mlp"),
        (("knn", "nearest neighbor", "plus proches voisins"), "knn"),
    ]
    for keys, fam in table:
        if any(k in t for k in keys):
            return fam
    return "gradient_boosting"


def _dtype_for_var_type(var_type: Any) -> str:
    return {
        "continuous": "float", "binary": "bool", "categorical": "category",
        "time_series": "float", "count": "int", "integer": "int",
    }.get(str(var_type or "").strip().lower(), "float")


def _infer_feature_source(data_source: str, declared: str) -> tuple[str, str | None]:
    """Retourne (source, public_provider) - déclaré LLM sinon heuristique texte."""
    declared = (declared or "").strip().lower()
    if declared in _FEATURE_SOURCES:
        src = declared
    else:
        ds = (data_source or "").lower()
        public_hint = any(k in ds for k in (
            "météo", "meteo", "weather", "temperature", "température", "forecast",
            "prévision", "prevision", "open-meteo", "openmeteo", "insee", "open data",
            "opendata", "données publiques", "donnees publiques", "santé publique",
            "sentinel", "réseau sentinelles", "reseau sentinelles", "pollen", "air quality",
        ))
        src = "public_api" if public_hint else "user"
    provider = None
    if src == "public_api":
        ds = (data_source or "").lower()
        if any(k in ds for k in ("météo", "meteo", "weather", "temp", "forecast", "prévision", "prevision", "open-meteo")):
            provider = "open-meteo"
    return src, provider


def _filter_provenance(raw: Any, valid_ids: set) -> list:
    """Ne garde que les ids réellement présents dans le contexte fourni au LLM."""
    out: list = []
    for x in (raw or []):
        try:
            xi = int(x)
        except (TypeError, ValueError):
            continue
        if xi in valid_ids and xi not in out:
            out.append(xi)
    return out


_TARGET_DTYPE_FOR_TASK = {"classification": "category", "regression": "float", "count": "int", "survival": "float"}


def _derive_data_template(outcome: dict, features: list[dict]) -> dict:
    """Dérive le data_template (noms de colonnes EXACTS attendus à l'upload) depuis
    l'outcome + les features. Fonction PURE partagée par le générateur de spec et
    l'éditeur de spec, pour que le template ne DÉRIVE JAMAIS de la liste réelle des
    variables (sinon la validation d'upload attendrait des colonnes fantômes)."""
    task_type = (outcome.get("task_type") or "classification").strip().lower()
    outcome_mn = outcome.get("machine_name") or "outcome"
    target_dtype = _TARGET_DTYPE_FOR_TASK.get(task_type, "float")
    columns = [{
        "name": outcome_mn, "dtype": target_dtype, "role": "outcome",
        "required": True, "source": "user", "description": outcome.get("name", ""),
    }]
    for f in features:
        col = {
            "name": f["machine_name"], "dtype": f["dtype"], "role": "feature",
            "required": f.get("importance") == "high",
            "source": f.get("source", "user"), "public_provider": f.get("public_provider"),
            "description": f.get("name", ""),
        }
        if f.get("seir_column"):
            col["seir_column"] = f["seir_column"]  # dérivée du sous-modèle SEIR
        columns.append(col)
    return {
        "target_column": outcome_mn,
        "columns": columns,
        "formats": ["csv", "xlsx"],
        "user_columns": [c["name"] for c in columns if c["source"] == "user"],
        "public_columns": [c["name"] for c in columns if c["source"] == "public_api"],
        # Colonnes dérivées du sous-modèle SEIR (remplies automatiquement, pas d'upload).
        "seir_columns": [c["name"] for c in columns if c["source"] == "seir"],
        "notes": ("Les en-têtes du fichier doivent correspondre EXACTEMENT à ces noms. "
                  "Les colonnes 'public_api' pourront être récupérées automatiquement (Phase 2). "
                  "Les colonnes 'seir' sont DÉRIVÉES du sous-modèle épidémique (aucun upload)."),
    }


def _coerce_family_for_task(family: Any, task_type: str) -> str:
    """Ramène une famille d'algorithme choisie vers une famille COMPATIBLE avec la
    tâche (sans vérifier la présence du paquet - c'est le rôle du trainer). Ex.:
    logistic_regression sur une régression -> linear_regression, et inversement."""
    fam = _coerce_enum(family, _ALGO_FAMILIES, "gradient_boosting")
    tt = (task_type or "classification").strip().lower()
    if tt in ("regression", "count"):
        if fam in ("logistic_regression",):
            return "linear_regression"
    else:  # classification / survival
        if fam in ("linear_regression", "elasticnet"):
            return "logistic_regression"
    return fam


#: Clé de passage, retirée par l'appelant : ce que la lecture des paramètres a converti.
EPI_NORMALISATION_KEY = "_epidemic_normalisation"
#: La source d'un paramètre adopté à la main (une réponse de l'assistant acceptée) : une
#: ré-extraction ne le remplace pas.
_MANUAL_PARAM_SOURCES = {"assistant_answer", "user"}


def _epi_normalisation_meta(variables: dict) -> dict[str, Any]:
    """Retire la clé de passage et la rend sous les noms que `_meta` garde."""
    n = variables.pop(EPI_NORMALISATION_KEY, None) or {}
    return {"cfr_values_read_as_percent": int(n.get("cfr_read_as_percent") or 0),
            "cfr_values_dropped": int(n.get("cfr_dropped") or 0)}


def rob_judgements(scenario_id: str) -> dict[int, str]:
    """Le risque de biais qu'un relecteur a VALIDÉ pour chaque étude de la revue, lu une
    fois et passé au pooling comme analyse de sensibilité (seir_model). Une proposition que
    personne n'a relue n'y entre pas. Ne lève jamais : sans jugement, l'analyse de
    sensibilité dit qu'elle n'a pas pu être faite."""
    try:
        from .risk_of_bias import rob_summary       # lazy: risk_of_bias est chargé après variables
        return dict(rob_summary(scenario_id).get("article_judgement") or {})
    except Exception as e:                          # noqa: BLE001 - jamais bloquant
        logger.warning(f"risque de biais {scenario_id}: jugements illisibles ({e})")
        return {}


def recompute_epidemic_block(variables: dict, prov_articles: list[dict],
                             rob_by_id: dict | None = None) -> dict:
    """Recalcule le SEUL bloc `model_spec.epidemic_parameters` (et la provenance de ses
    articles) à partir de `variables["epidemic_parameters"]`. Le reste du spec ne bouge
    pas : outcome, variables, algorithme, data_template, version. Un paramètre adopté à
    la main (`source` dans _MANUAL_PARAM_SOURCES) reste celui qui a été adopté.

    La ré-extraction appelait `_attach_model_spec`, qui reconstruit le spec entier depuis
    la sortie du modèle : une variable ajoutée, un algorithme choisi, un modèle d'outcome
    appliqué disparaissaient, et la version revenait à 1 (audit A6-05). PUR (sauf
    l'import du module SEIR)."""
    import seir_model as _seir
    spec = dict(variables.get("model_spec") or {})
    valid_ids = {a["id"] for a in prov_articles if a.get("id") is not None}
    prov_meta = {
        a["id"]: {"title": (a.get("title") or "")[:160], "year": a.get("year"), "doi": a.get("doi")}
        for a in prov_articles if a.get("id") is not None
    }
    # Les études pèsent À ÉGALITÉ. Le poids valait le `quality_score` bibliométrique
    # (devis, effectif, citations, récence, accès ouvert) : un score composite qui dit
    # comment un article est publié, pas comment l'étude a été conduite, et qui faisait
    # pencher une estimation sans que personne ne l'ait jugée (audit extraction_rob-2,
    # analysis_synthesis-6). La qualité d'une étude se juge désormais par domaines avec
    # son outil (api/risk_of_bias.py), et ce jugement humain sert d'analyse de
    # sensibilité, jamais de poids. Le plafond de la littérature grise reste, lui, un
    # poids : seir_model le pose sur les observations grises.
    weight_by_id = {a["id"]: 1.0 for a in prov_articles if a.get("id") is not None}
    _epi = _seir.normalize_extracted_parameters(
        variables.get("epidemic_parameters"), valid_ids, weight_by_id, rob_by_id=rob_by_id)
    old_params = ((spec.get("epidemic_parameters") or {}).get("params") or {})
    params = dict(_epi["params"])
    kept = []
    for name, blk in old_params.items():
        if isinstance(blk, dict) and str(blk.get("source") or "") in _MANUAL_PARAM_SOURCES:
            params[name] = blk
            kept.append(name)
    block = dict(spec.get("epidemic_parameters") or {})
    block.update({"applicable": bool(_epi["applicable"] or kept), "disease": _epi["disease"]
                  or block.get("disease"), "params": params})
    spec["epidemic_parameters"] = block
    variables["model_spec"] = spec
    index = dict(variables.get("_provenance_index") or {})
    for i in _epi["cited"]:
        if i in prov_meta:
            index[str(i)] = prov_meta[i]
    variables["_provenance_index"] = index
    variables[EPI_NORMALISATION_KEY] = dict(_epi.get("normalisation") or {})
    if kept:
        variables[EPI_NORMALISATION_KEY]["kept_manual"] = sorted(kept)
    return variables


def _attach_model_spec(variables: dict, prov_articles: list[dict],
                       rob_by_id: dict | None = None) -> dict:
    """
    Construit un `model_spec` déterministe (outcome, features, algorithme,
    data_template) + un index de provenance, à partir de la sortie LLM.
    Robuste : si le LLM omet les champs machine, ils sont reconstruits depuis
    les champs humains existants. N'altère aucune clé existante (ajoute
    seulement `machine_name` en cross-link et les blocs `model_spec`/_provenance_index).
    """
    valid_ids = {a["id"] for a in prov_articles if a.get("id") is not None}
    prov_meta = {
        a["id"]: {"title": (a.get("title") or "")[:160], "year": a.get("year"), "doi": a.get("doi")}
        for a in prov_articles if a.get("id") is not None
    }
    # Les études pèsent À ÉGALITÉ. Le poids valait le `quality_score` bibliométrique
    # (devis, effectif, citations, récence, accès ouvert) : un score composite qui dit
    # comment un article est publié, pas comment l'étude a été conduite, et qui faisait
    # pencher une estimation sans que personne ne l'ait jugée (audit extraction_rob-2,
    # analysis_synthesis-6). La qualité d'une étude se juge désormais par domaines avec
    # son outil (api/risk_of_bias.py), et ce jugement humain sert d'analyse de
    # sensibilité, jamais de poids. Le plafond de la littérature grise reste, lui, un
    # poids : seir_model le pose sur les observations grises.
    weight_by_id = {a["id"]: 1.0 for a in prov_articles if a.get("id") is not None}
    used: set[str] = set()
    cited: set = set()

    # ── Outcome ──
    po = variables.get("primary_outcome") or {}
    outcome_mn = _slug_identifier(po.get("machine_name") or po.get("name") or "outcome", used)
    task_type = _coerce_enum(po.get("task_type"), _TASK_TYPES, "classification")
    outcome_prov = _filter_provenance(po.get("provenance"), valid_ids)
    cited.update(outcome_prov)
    po["machine_name"] = outcome_mn  # cross-link additif
    po["task_type"] = task_type
    outcome = {
        "name": po.get("name", ""),
        "machine_name": outcome_mn,
        "task_type": task_type,
        "unit": po.get("unit") or po.get("measurement") or "",
        "positive_class": po.get("positive_class") if task_type == "classification" else None,
        "provenance": outcome_prov,
    }

    # ── Features ──
    features = []
    has_time_series = False
    for pv in (variables.get("predictor_variables") or []):
        mn = _slug_identifier(pv.get("machine_name") or pv.get("name") or "feature", used)
        dtype = _coerce_enum(pv.get("dtype"), _DTYPES, _dtype_for_var_type(pv.get("type")))
        source, provider = _infer_feature_source(pv.get("data_source", ""), pv.get("source", ""))
        prov = _filter_provenance(pv.get("provenance"), valid_ids)
        cited.update(prov)
        if str(pv.get("type", "")).strip().lower() == "time_series" or dtype == "datetime":
            has_time_series = True
        pv["machine_name"] = mn  # cross-link additif
        features.append({
            "name": pv.get("name", ""),
            "machine_name": mn,
            "dtype": dtype,
            "source": source,
            "public_provider": provider,
            "importance": _coerce_enum(pv.get("importance"), {"high", "medium", "low"}, "medium"),
            "provenance": prov,
        })

    # ── Algorithme ──
    ra = variables.get("recommended_algorithm") or {}
    family = _coerce_enum(
        ra.get("family"), _ALGO_FAMILIES,
        _infer_algo_family(f"{ra.get('primary', '')} {' '.join(ra.get('alternatives') or [])}"),
    )
    metric = _coerce_enum(
        ra.get("metric"), _METRICS,
        {"classification": "roc_auc", "regression": "rmse", "count": "rmse", "survival": "c_index"}[task_type],
    )
    default_cv = "timeseries" if has_time_series else ("stratified_kfold" if task_type == "classification" else "kfold")
    cv_strategy = _coerce_enum(ra.get("cv_strategy"), _CV_STRATEGIES, default_cv)
    try:
        cv_folds = int(ra.get("cv_folds") or 5)
    except (TypeError, ValueError):
        cv_folds = 5
    cv_folds = min(max(cv_folds, 3), 10)
    algo_prov = _filter_provenance(ra.get("provenance"), valid_ids)
    cited.update(algo_prov)
    candidates = [c for c in (_coerce_enum(x, _ALGO_FAMILIES, "") for x in (ra.get("alternatives") or [])) if c]
    algorithm = {
        "family": family,
        "candidates": candidates,
        "rationale": ra.get("rationale", ""),
        "cv": {"strategy": cv_strategy, "folds": cv_folds},
        "metric": metric,
        "provenance": algo_prov,
    }

    # ── Seuils d'alerte (modalités green/orange/red) : on filtre leur provenance
    # sur le POOL PERTINENT (mêmes valid_ids que le reste du spec) pour garantir
    # que chaque modalité est bien sourcée par un article réellement retenu, et on
    # réécrit la provenance nettoyée pour que l'UI puisse lier les articles. ──
    at = variables.get("alert_thresholds")
    if isinstance(at, dict):
        for _lvl in ("green", "orange", "red"):
            band = at.get(_lvl)
            if isinstance(band, dict):
                band_prov = _filter_provenance(band.get("provenance"), valid_ids)
                band["provenance"] = band_prov
                cited.update(band_prov)

    # ── Paramètres épidémiologiques (famille SEIR) ──────────────────────────────
    # Nettoyés (nombres coercés, provenance filtrée sur le pool pertinent) par le
    # module PUR seir_model (même logique testée hors-ligne). Bloc VIDE si le scénario
    # n'est pas une maladie transmissible ou si rien n'est rapporté → le modèle
    # compartimental (Phase 3) ne s'active tout simplement pas.
    import seir_model as _seir
    _epi = _seir.normalize_extracted_parameters(
        variables.get("epidemic_parameters"), valid_ids, weight_by_id, rob_by_id=rob_by_id
    )
    cited.update(_epi["cited"])
    # Les létalités lues en pour-cent ou écartées (audit A6-16) : l'appelant les range
    # dans `_meta`, qu'il réécrit après cette fonction.
    variables[EPI_NORMALISATION_KEY] = dict(_epi.get("normalisation") or {})

    # ── Le SEIR comme SOUS-MODÈLE : reclasser les variables qu'il DÉRIVE ─────────
    # Scénario épidémique (paramètres SEIR extraits) → une variable qui EST un paramètre
    # du modèle (R0, CFR, incubation…) n'est PAS une feature du prédicteur : on la retire
    # (elle vit dans epidemic_parameters). Une variable qui est une SORTIE du modèle
    # (incidence, prévalence, cumul, décès) RESTE une feature mais sa source devient
    # "seir" : remplie automatiquement par le connecteur SEIR (aucun upload / API externe).
    if _epi.get("applicable"):
        _pv_by_mn = {pv.get("machine_name"): pv
                     for pv in (variables.get("predictor_variables") or []) if isinstance(pv, dict)}
        _kept = []
        for f in features:
            _txt = f"{f.get('name', '')} {f.get('machine_name', '')}"
            _pv = _pv_by_mn.get(f["machine_name"])
            if _seir.is_seir_parameter(_txt):
                if _pv is not None:
                    _pv["_seir_role"] = "parameter"  # cross-link additif pour l'UI
                continue  # input de simulation → jamais une feature
            _col = _seir.seir_feature_column(_txt)
            if _col:
                f["source"], f["public_provider"], f["seir_column"] = "seir", None, _col
                if _pv is not None:
                    _pv["source"], _pv["_seir_role"], _pv["_seir_column"] = "seir", "derived", _col
            _kept.append(f)
        features = _kept

    # ── Data template (dérivé → garanti cohérent avec les machine_name ci-dessus) ──
    data_template = _derive_data_template(outcome, features)

    variables["model_spec"] = {
        "schema": MODEL_SPEC_SCHEMA,
        "version": 1,
        "outcome": outcome,
        "features": features,
        "algorithm": algorithm,
        "data_template": data_template,
        "epidemic_parameters": {
            "applicable": _epi["applicable"],
            "disease": _epi["disease"],
            "params": _epi["params"],
        },
    }
    variables["_provenance_index"] = {str(i): prov_meta[i] for i in sorted(cited) if i in prov_meta}
    return variables


def _loads_lenient(raw: str, report: dict | None = None) -> dict:
    """`json.loads` TOLÉRANT aux sorties LLM tronquées (max_tokens atteint) : retire un
    éventuel fence ```json, puis, si le JSON est incomplet, ferme les chaînes / tableaux /
    objets restés ouverts en rognant la fin jusqu'à obtenir un objet valide. Best-effort :
    renvoie le meilleur dict récupérable (au pire {}) - les champs manquants sont
    reconstruits en aval (_attach_model_spec dérive les champs machine des champs humains).
    Évite qu'une réponse coupée d'un caractère fasse échouer TOUTE la génération.

    `report`, s'il est donné, reçoit `repaired`, `kept_chars` et `total_chars` quand la fin
    a été rognée : le spec le dit dans son `_meta` au lieu de le laisser au journal."""
    import json as _j
    s = (raw or "").strip()
    if s.startswith("```"):                                   # fence markdown éventuel
        s = s.strip("`")
        s = s[4:] if s[:4].lower() == "json" else s
        s = s.strip()
    try:
        return _j.loads(s)
    except Exception:
        pass
    # Réparation : on tente de fermer les structures ouvertes à des points de coupe
    # proches de la fin (là où la troncature s'est produite). On borne les essais.
    cut_points = [i for i, ch in enumerate(s) if ch in ',}]"']
    for cut in reversed(cut_points[-3000:]):
        frag = s[:cut + 1].rstrip().rstrip(",")
        if frag.count('"') % 2 == 1:                          # chaîne ouverte → la fermer
            frag = frag[:-1] if frag.endswith('"') else frag + '"'
        opens = frag.count("{") - frag.count("}")
        obrk = frag.count("[") - frag.count("]")
        if opens < 0 or obrk < 0:
            continue
        cand = frag + ("]" * obrk) + ("}" * opens)
        try:
            out = _j.loads(cand)
            if isinstance(out, dict) and out:
                logger.warning("Variables/JSON LLM tronqué → réparé (best-effort, %d/%d caractères).",
                               cut + 1, len(s))
                if report is not None:
                    report.update(repaired=True, kept_chars=cut + 1, total_chars=len(s))
                return out
        except Exception:
            continue
    return {}


#: La règle du compte de preuves d'une variable, recopiée dans le `_meta` du spec.
EVIDENCE_COUNT_RULE = (
    "evidence_count = the number of relevant articles of the scenario (all of them, counted "
    "in SQL, never the articles shown to the model) whose title, abstract or PICO (P, I, C, "
    "O, key finding) mentions the variable's name or one of the keywords the spec gives it, "
    "case-insensitive, as whole words. evidence_level = evidence_count / relevant articles.")
_MAX_EVIDENCE_TERMS = 12


def _evidence_terms(pv: dict) -> list[str]:
    """Le nom d'une variable et ses mots-clés / synonymes tels que le spec les donne,
    dédupliqués sans tenir compte de la casse. PUR."""
    raw: list = [pv.get("name")]
    for key in ("keywords", "synonyms"):
        val = pv.get(key)
        raw += val if isinstance(val, list) else ([val] if isinstance(val, str) else [])
    out: list[str] = []
    seen: set[str] = set()
    for term in raw:
        t = " ".join(str(term).split()) if isinstance(term, str) else ""
        if len(t) >= 3 and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:_MAX_EVIDENCE_TERMS]


def variable_evidence_counts(scenario_id: str, threshold: float,
                             variables: dict) -> dict[str, Any]:
    """Pour chaque variable prédictive, combien d'articles PERTINENTS la mentionnent :
    compté en SQL sur TOUT le sous-ensemble pertinent, selon `EVIDENCE_COUNT_RULE`.

    « evidence_level : Nombre d'études qui la mentionnent » était demandé au modèle, qui
    comptait parmi les 25 articles qu'il voyait sur un corpus de plusieurs milliers. Le
    compte est écrit sur chaque variable (`evidence_count`, `evidence_level` « n/N » et les
    termes cherchés, `evidence_terms`) ; renvoie {denominator, counted}."""
    pvs = [pv for pv in (variables.get("predictor_variables") or []) if isinstance(pv, dict)]
    terms = [_evidence_terms(pv) for pv in pvs]
    rxs = {f"rx{i}": r"\y(" + "|".join(re.escape(t) for t in ts) + r")\y"
           for i, ts in enumerate(terms) if ts}
    cols = "".join(f", COUNT(*) FILTER (WHERE t.txt ~* :{k}) AS {k}" for k in rxs)
    with engine.connect() as conn:
        row = conn.execute(text(f"""
            SELECT COUNT(*) AS n_relevant{cols}
            FROM (
                SELECT concat_ws(' ', d.title, d.abstract,
                                 d.pico_json->>'P', d.pico_json->>'I', d.pico_json->>'C',
                                 d.pico_json->>'O', d.pico_json->>'population',
                                 d.pico_json->>'intervention', d.pico_json->>'outcome',
                                 d.pico_json->>'key_finding') AS txt
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id
                WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
            ) t
        """), {"sid": scenario_id, "thr": threshold, **rxs}).mappings().first()
    denominator = int(row["n_relevant"] or 0) if row else 0
    for i, (pv, ts) in enumerate(zip(pvs, terms, strict=True)):
        n = int(row[f"rx{i}"] or 0) if (row and ts) else None
        pv["evidence_count"] = n
        pv["evidence_level"] = f"{n}/{denominator}" if n is not None else None
        pv["evidence_terms"] = ts
    return {"denominator": denominator, "counted": sum(1 for ts in terms if ts)}


#: Version du contexte du spec, dans son empreinte. Le suffixe invalide UNE FOIS les specs
#: générés avec un contexte plus pauvre, régénérés puis réutilisés à évidence constante.
#: v6 : paramètres épidémiologiques par extraction CIBLÉE ; v8 : digest sans faux zéros et
#: articles enrichis notés ; v9 : l'empreinte porte TOUS les articles pertinents, comme
#: celle du brief, et le contexte compte les résultats et les preuves en SQL.
VARIABLES_CONTEXT_VERSION = "ctx-v9-whole-corpus-fingerprint"


def _reusable_spec(scenario_id: str, evidence_fingerprint: str,
                   map_now: dict[str, int] | None = None) -> tuple[dict | None, str | None]:
    """Le spec déjà construit sur la MÊME évidence, s'il existe : le spec validé
    (`variables_json`) d'abord, sinon la dernière proposition. Rend (spec, emplacement).

    La même évidence, c'est aussi la même lecture du corpus (`digest.map_state`, `map_now`) :
    un spec écrit quand une partie des articles pertinents n'était pas encore lue (PICO,
    résultats, concepts, fiches, textes intégraux où se lisent les paramètres) n'est plus
    celui de ce corpus une fois la lecture finie, même si aucun identifiant n'a bougé."""
    from .digest import map_state_moved
    with engine.connect() as _rc:
        _row = _rc.execute(text(
            "SELECT variables_json, variables_proposal_json FROM scenario_settings WHERE scenario_id = :sid"
        ), {"sid": scenario_id}).mappings().first()
    for _slot in ("variables_json", "variables_proposal_json"):
        _cand = _row.get(_slot) if _row else None
        if (isinstance(_cand, dict)
                and _cand.get("model_spec")
                and _cand.get("_meta", {}).get("evidence_fingerprint") == evidence_fingerprint
                and not map_state_moved(_cand.get("_meta", {}).get("map_state"), map_now)):
            return _cand, _slot
    return None, None


def _confirm_spec_is_current(scenario_id: str) -> bool:
    """Constate, daté d'aujourd'hui, que le spec actif est toujours celui de ce corpus : son
    évidence n'a pas bougé. Rien d'autre n'est écrit.

    La même règle que le rapport (`evidence._confirm_brief_is_current`) et les actions : un
    spec réutilisé sans être daté restait « plus vieux que le corpus » dans le panneau de
    complétude après toute passe qui date le corpus sans changer le sous-ensemble
    pertinent, et le rebuild du panneau, qui retombe sur cette réutilisation, n'y changeait
    rien. Le panneau lit donc la plus récente des deux dates (cf. `outputs.SPEC_CURRENT_AT`).

    Le constat a SA colonne, `variables_confirmed_at`. Il réécrivait `variables_generated_at`,
    qui n'est pas qu'une date de fraîcheur : l'onglet Variables l'affiche dans « validé par
    un relecteur humain le », et `GET /model/spec` et la comparaison des propositions la
    servent comme date du spec. Un spec validé le 1er octobre et réutilisé le 29 se disait
    validé le 29, et la date bougeait encore à chaque passage du pipeline (revue de WP-08).

    La projection SEIR n'est pas touchée non plus : elle se juge contre la date d'écriture
    du spec (`seir._seir_cache_read`), qui ne bouge plus, et celle qui était à jour de CE
    spec le reste sans être recalculée (audit A6-06). Ne lève pas."""
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE scenario_settings SET variables_confirmed_at = NOW(), updated_at = NOW()
                WHERE scenario_id = :sid
            """), {"sid": scenario_id})
        return True
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"Variables {scenario_id}: date du spec non confirmée ({_e})")
        return False


def _generate_variables_from_pico(scenario_id: str, persist: str = "active", lang: str | None = None,
                                  progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    """
    Génère automatiquement les variables du modèle et l'outcome à partir des articles
    pertinents (PICO structuré + titre/résumé + extrait de texte intégral quand
    disponible), et non des seuls PICO. Sauvegarde dans scenario_settings.variables_json.

    `progress(phase)` : le signe de vie du job qui héberge la génération (audit A6-01).
    """
    import json as _json
    from datetime import datetime, timezone
    from llm_usage import MeteredOpenAI as _OAI

    def _beat(phase: str) -> None:
        if progress is None:
            return
        try:
            progress(phase)
        except Exception as _pe:                             # noqa: BLE001 - un suivi ne casse rien
            logger.warning(f"Variables {scenario_id}: progress callback: {_pe}")

    threshold = _get_scenario_threshold(scenario_id)
    scenario_name = _get_scenario_name(scenario_id)
    # ── Déterminisme du recheck : l'empreinte D'ABORD, sur les lignes légères ────────
    # Empreinte de l'évidence = ensemble des articles (au-dessus du seuil) qui alimentent
    # le modèle. Si elle est INCHANGÉE depuis le dernier spec validé, on RÉUTILISE ce
    # spec tel quel : « rechecker » sur la même évidence donne exactement le même
    # résultat (plus d'appel LLM non déterministe). On ne régénère via le LLM QUE lorsque
    # l'évidence change réellement. Empreinte partagée avec l'Evidence Brief
    # (_evidence_fingerprint) : ensemble ORDONNÉ des IDs pertinents + seuil + langue +
    # version de contexte. Seuil et langue inclus : un spec FR au seuil 0.45 ne doit pas
    # être resservi pour une requête EN ni pour un autre seuil.
    # Elle se lisait APRÈS le texte intégral (un appel d'embedding), les résumés des 25
    # articles et le digest du corpus : la réutilisation les payait tous pour rien
    # (audit A6-09). Les lignes légères suffisent à la prendre.
    light = _get_above_threshold_articles(scenario_id, threshold, full_rows=0)
    if not light:
        return {"error": _msg(lang, "Aucun article au-dessus du seuil pour générer les variables.",
                              "No article above the threshold to generate the variables.")}
    evidence_fingerprint = _evidence_fingerprint(
        [a.get("id") for a in light if a.get("id") is not None],
        threshold, lang, VARIABLES_CONTEXT_VERSION)[:16]
    from .digest import map_state
    _map = map_state(scenario_id, threshold)
    _reused, _reused_slot = _reusable_spec(scenario_id, evidence_fingerprint, _map)
    _beat("context")

    if _reused is None:
        # Résumés/PICO/texte intégral pour les 25 articles du contexte seulement.
        articles = _get_above_threshold_articles(scenario_id, threshold, include_fulltext=True,
                                                 fulltext_query=scenario_name,
                                                 fulltext_top_docs=25, fulltext_char_cap=2200,
                                                 full_rows=25)
    else:
        articles = light

    # On n'EXIGE plus un PICO extrait : tout article pertinent contribue au choix des
    # variables/outcome/algorithme via son titre+abstract (+texte intégral si dispo).
    # Le PICO, quand présent, ajoute la structure P/I/C/O. Auparavant, un article
    # pertinent sans PICO était purement ignoré (perte de signal injustifiée).
    # `pico_articles` = désormais l'ensemble pertinent complet (nom conservé pour le
    # reste du flux ; le PICO reste optionnel par article).
    pico_articles = articles
    if not pico_articles:
        return {"error": _msg(lang, "Aucun article au-dessus du seuil pour générer les variables.",
                              "No article above the threshold to generate the variables.")}
    _n_with_pico = sum(1 for a in pico_articles if a.get("has_pico") or a.get("pico_json"))

    # Contexte à trois niveaux (PICO structuré → abstract → extrait de TEXTE
    # INTÉGRAL quand disponible) : le LLM choisit les prédicteurs/métriques sur le
    # texte réel des articles, pas seulement sur la compression PICO. Un spec réutilisé
    # n'en a pas besoin : rien n'est construit pour lui.
    pico_context = []
    for a in (pico_articles[:25] if _reused is None else []):
        pj = a.get("pico_json") or {}
        _entry = {
            "id": a.get("id"),
            "title": a.get("title", "")[:100],
            "year": a.get("year"),
            "study_design": a.get("study_design") or pj.get("study_design", ""),
            "P": pj.get("population", pj.get("P", "")),
            "I": pj.get("intervention", pj.get("I", "")),
            "C": pj.get("comparator", pj.get("C", "")),
            "O": pj.get("outcome", pj.get("O", "")),
            # Rempli désormais par chaque rédacteur PICO (api/pico_map) ; il était lu ici et
            # toujours vide.
            "key_finding": pj.get("key_finding", pj.get("conclusion", "")),
            "finding_direction": pj.get("finding_direction", ""),
            "abstract": (a.get("abstract") or "")[:1200],
        }
        _ft = (a.get("fulltext") or "").strip()
        if _ft:
            _entry["fulltext_excerpt"] = _ft
        pico_context.append(_entry)

    context_str = _json.dumps(pico_context, ensure_ascii=False, indent=2)

    # Le spec engage le corpus ENTIER : le digest (agrégats sur TOUS les articles
    # pertinents, sans échantillonnage) précède les 25 articles reproduits, qui servent
    # à choisir des variables concrètes et à citer. Pas de digest pour un spec réutilisé.
    _digest_block, _coverage = "", ""
    if _reused is None:
        from .digest import corpus_digest, digest_coverage_note, digest_to_prompt
        _digest = corpus_digest(scenario_id, threshold)
        _digest_block = digest_to_prompt(_digest)
        _coverage = digest_coverage_note(_digest, len(pico_context))

    system_prompt = """Tu es un expert en modélisation prédictive appliquée à la santé.
A partir d'une revue systématique de la littérature, tu identifies les variables clés,
l'outcome principal, et le meilleur algorithme pour un modèle prédictif.
Tu génères un JSON structuré. Ne pas utiliser de tiret cadratin (em dash).""" + _llm_lang_directive(lang)

    user_prompt = f"""Scénario : "{scenario_name}"

{_digest_block or f"Basé sur {len(pico_articles)} articles pertinents ({_n_with_pico} avec PICO extrait)."}

{_coverage}

Articles reproduits ({len(pico_context)} les plus proches de la question du scénario, dans l'ordre de pertinence du corpus ; PICO, abstract et extrait de texte intégral quand disponibles) :

{context_str}

Génère un JSON avec EXACTEMENT ces champs :
{{
  "primary_outcome": {{
    "name": "Nom de l'outcome principal",
    "definition": "Définition clinique précise",
    "measurement": "Comment le mesurer",
    "timeframe": "Horizon temporel",
    "machine_name": "identifiant_snake_case_court",
    "task_type": "classification|regression|count|survival",
    "unit": "Unité de mesure (ex: bool, jours, /100k)",
    "positive_class": "Classe positive si classification, sinon null",
    "provenance": [ids d'articles de la liste ci-dessus soutenant cet outcome]
  }},
  "secondary_outcomes": [
    {{"name": "...", "definition": "..."}}
  ],
  "predictor_variables": [
    {{
      "name": "Nom de la variable",
      "type": "continuous|binary|categorical|time_series",
      "definition": "Définition clinique",
      "data_source": "Source de données recommandée",
      "importance": "high|medium|low",
      "keywords": ["3 à 8 mots-clés ou synonymes, en anglais ET en français, tels qu'un article les écrirait (ex: temperature, température, heat)"],
      "machine_name": "identifiant_snake_case_court (ex: temp_max_j1)",
      "dtype": "float|int|bool|category|datetime",
      "source": "user (fournie par l'utilisateur) | public_api (récupérable: météo, open data...) | seir (DÉRIVÉE du sous-modèle épidémique: incidence/prévalence/cumul/décès)",
      "public_provider": "open-meteo si météo, sinon null",
      "provenance": [ids d'articles de la liste ci-dessus mentionnant cette variable]
    }}
  ],
  "recommended_algorithm": {{
    "primary": "Algorithme principal recommandé",
    "alternatives": ["Alternative 1", "Alternative 2"],
    "rationale": "Justification basée sur la littérature",
    "validation_method": "Méthode de validation recommandée",
    "family": "gradient_boosting|random_forest|logistic_regression|linear_regression|elasticnet|svm|mlp|cox_ph|knn",
    "metric": "roc_auc|average_precision|rmse|mae|c_index",
    "cv_strategy": "stratified_kfold|kfold|timeseries",
    "cv_folds": 5,
    "provenance": [ids d'articles de la liste ci-dessus justifiant l'algorithme]
  }},
  "required_databases": ["Base 1", "Base 2"],
  "sample_size_recommendation": "Estimation de la taille d'échantillon nécessaire",
  "update_frequency": "Fréquence de mise à jour recommandée",
  "alert_thresholds": {{
    "green":  {{"label": "Normal",  "range": "Plage de valeurs de l'OUTCOME considérée normale, NUMÉRIQUE et cohérente avec son unit/task_type (ex: '< 0.10' pour une probabilité, '< 5 /100k' pour un taux, '0-2' pour un compte)", "rationale": "Justification fondée sur les évidences (cite les seuils rapportés dans la littérature si disponibles)", "provenance": [ids d'articles]}},
    "orange": {{"label": "Tension", "range": "Plage intermédiaire (ex: '0.10-0.30')", "rationale": "...", "provenance": [ids d'articles]}},
    "red":    {{"label": "Alerte",  "range": "Plage critique (ex: '> 0.30')", "rationale": "...", "provenance": [ids d'articles]}}
  }},
  "epidemic_parameters": {{
    "applicable": true si le scénario porte sur une MALADIE TRANSMISSIBLE (épidémie / infection) modélisable par un compartimental SEIR, false sinon,
    "population_disease": "maladie / agent pathogène concerné si applicable, sinon null",
    "r0": {{"value": nombre|null, "ci_low": nombre|null, "ci_high": nombre|null, "unit": "ratio", "n_studies": entier, "provenance": [ids d'articles rapportant cette valeur], "observations": [{{"article_id": id, "value": nombre}}]}},
    "infectious_period_days": {{"value": nombre|null, "ci_low": nombre|null, "ci_high": nombre|null, "unit": "days", "n_studies": entier, "provenance": [ids], "observations": [{{"article_id": id, "value": nombre}}]}},
    "incubation_period_days": {{"value": nombre|null, "ci_low": nombre|null, "ci_high": nombre|null, "unit": "days", "n_studies": entier, "provenance": [ids], "observations": [{{"article_id": id, "value": nombre}}]}},
    "cfr": {{"value": nombre|null, "ci_low": nombre|null, "ci_high": nombre|null, "unit": "proportion", "n_studies": entier, "provenance": [ids], "observations": [{{"article_id": id, "value": nombre}}]}},
    "immunity_duration_days": {{"value": nombre|null, "ci_low": nombre|null, "ci_high": nombre|null, "unit": "days", "n_studies": entier, "provenance": [ids], "observations": [{{"article_id": id, "value": nombre}}]}},
    "serial_interval_days": {{"value": nombre|null, "ci_low": nombre|null, "ci_high": nombre|null, "unit": "days", "n_studies": entier, "provenance": [ids], "observations": [{{"article_id": id, "value": nombre}}]}}
  }},
  "implementation_notes": "Notes d'implémentation pratiques",
  "validation_status": "pending"
}}

IMPORTANT pour les champs "provenance" : ce sont des listes d'identifiants (champ "id")
des articles figurant dans la liste ci-dessus. N'invente AUCUN id : n'utilise que des id
réellement présents. Les "machine_name" doivent être de courts identifiants snake_case
(minuscules, chiffres, underscores) utilisables comme noms de colonnes.

IMPORTANT pour "keywords" : le serveur compte, sur TOUS les articles pertinents, ceux dont
le titre, le résumé ou le PICO contient le nom de la variable ou l'un de ces mots-clés. Donne
les termes qu'un article emploierait (pas des phrases), en anglais et en français ; ne
compte pas toi-même les études.

IMPORTANT pour "alert_thresholds" : donne des plages de valeurs NUMÉRIQUES concrètes de
l'OUTCOME (pas des phrases vagues), cohérentes avec son "unit" et son "task_type", et
fondées sur les seuils rapportés dans les évidences quand ils existent (sinon des seuils
cliniquement plausibles). Les trois plages doivent être contiguës et couvrir tout le
domaine. Tu PEUX renommer les catégories si l'outcome s'y prête (ex. pour un compte :
"Faible"/"Modéré"/"Élevé"), mais garde 3 niveaux du plus sûr au plus critique.

IMPORTANT - le SEIR est un SOUS-MODÈLE, pas des features (scénarios de maladie
transmissible) : ne mets JAMAIS un PARAMÈTRE du modèle compartimental (R0, Rt, létalité/
CFR, période d'incubation, période infectieuse, durée d'immunité, intervalle sériel) dans
"predictor_variables" - ces valeurs vont dans "epidemic_parameters", pas dans les features.
En revanche, une SORTIE du sous-modèle (incidence, prévalence, cas actifs, infections
cumulées, décès) PEUT être une variable prédictive utile : liste-la normalement mais mets
son "source": "seir" - le serveur la remplira automatiquement depuis le sous-modèle
(aucune donnée externe requise). Les autres variables (météo, vaccination, mobilité, lits…)
gardent "source": "user" ou "public_api".

IMPORTANT pour "epidemic_parameters" : ne renseigne ces paramètres qu'à partir de
valeurs RÉELLEMENT rapportées dans les articles ci-dessus (avec leur provenance) ; mets
"value": null pour tout paramètre non rapporté - n'invente AUCUN chiffre. Donne une
estimation centrale + un intervalle (ci_low/ci_high, idéalement l'IC 95 %) reflétant la
dispersion entre études quand plusieurs la rapportent. Pour agréger, PRIVILÉGIE les
estimations des synthèses de meilleure qualité (revues systématiques / méta-analyses,
cf. "study_design") sur les études isolées. "cfr" en PROPORTION (0..1, pas en
pourcentage). Pour CHAQUE paramètre, renseigne aussi "observations" : la liste des
valeurs par étude RÉELLEMENT rapportées ({{"article_id": id, "value": nombre}}), une
entrée par article rapportant ce paramètre (mets [] si aucune). Ces observations
individuelles servent à un regroupement pondéré par la qualité côté serveur. Si le
scénario ne porte PAS sur une maladie transmissible, mets "applicable": false et tous
les "value" à null.

Retourne UNIQUEMENT le JSON valide."""

    try:
        _carried: dict[str, Any] = {}
        _parse: dict[str, Any] = {}
        _cut = False
        if _reused is not None:
            variables = dict(_reused)
            # Ce que la génération d'origine a constaté reste vrai du spec réutilisé.
            _carried = {k: v for k, v in (variables.get("_meta") or {}).items()
                        if k.startswith(("epidemic_parameter_", "truncated", "evidence_count_"))}
            logger.info(f"Variables {scenario_id}: évidence inchangée (fingerprint {evidence_fingerprint}) "
                        f"→ spec réutilisé (déterministe, sans appel LLM).")
            if persist == "active" and _reused_slot == "variables_json":
                # Le spec ACTIF est déjà celui de cette évidence : rien à réécrire. La
                # réécriture le rétrogradait « non validé », effaçait ses traductions et
                # forçait la projection SEIR à se refaire pour les mêmes nombres
                # (audit A6-06). Ce qui est rendu dit la réutilisation ; la ligne n'est
                # que DATÉE de ce constat (`_confirm_spec_is_current`).
                variables["_meta"] = {**(variables.get("_meta") or {}), "reused": True,
                                      "reused_at": datetime.now(timezone.utc).isoformat()}
                _confirm_spec_is_current(scenario_id)
                _beat("done")
                return variables
        else:
            # 90 s pour une réponse de 8 000 jetons, qui en demande 40 à 80 : au bord, et un
            # dépassement relançait la requête entière dans le SDK. La génération tourne en
            # arrière-plan, la latence ne bloque personne.
            client = _OAI(timeout=300.0, purpose="variables")
            _beat("llm")

            def _ask(messages):
                return client.chat.completions.create(
                    model=_model("write"),
                    reasoning_effort=_writing_effort(),
                    messages=messages,
                    temperature=0,
                    seed=42,
                    max_tokens=8000,  # 3000 tronquait le spec (observations par étude + SEIR) → JSON invalide
                    response_format={"type": "json_object"},
                )

            # Coupé au plafond : redemandé une fois, plus court. Coupé encore, la réponse est
            # réparée au mieux (TOLÉRANT : sa fin est rognée) et le spec le DIT dans son
            # `_meta`, au lieu de le laisser au seul journal.
            try:
                _raw = json_completion(_ask, [{"role": "system", "content": system_prompt},
                                              {"role": "user", "content": user_prompt}],
                                       f"variables {scenario_id}")
            except CutAnswer as _c:
                _raw, _cut = _c.content, True
            variables = _loads_lenient(_raw, report=_parse)
            if not variables:
                raise TwoLanguageError("The model's answer (variables) is empty or unreadable, even repaired.",
                                       "Réponse LLM (variables) vide ou illisible même après réparation.")

            # Paramètres épidémiologiques : extraction CIBLÉE sur les articles du corpus
            # qui les MESURENT (les 25 plus pertinents n'en rapportent presque jamais).
            # Sans candidat, aucun appel LLM : un scénario non transmissible ne coûte rien.
            _beat("epidemic_parameters")
            _epi_targeted: dict[str, Any] = {}
            try:
                _epi_targeted = extract_epidemic_observations(
                    scenario_id, disease_hint=scenario_name, threshold=threshold,
                    progress=lambda _p: _beat("epidemic_parameters"))
                if _epi_targeted.get("params"):
                    variables["epidemic_parameters"] = merge_epidemic_observations(
                        variables.get("epidemic_parameters"), _epi_targeted)
            except Exception as _epi_err:                    # jamais bloquant
                logger.warning(f"Extraction ciblée des paramètres {scenario_id}: {_epi_err}")

            # Phase 1 : normaliser en model_spec déterministe (machine_name, dtype,
            # algorithme/CV/métrique, data_template) + provenance tracée vers les articles.
            # Pool de provenance = les 25 articles du contexte UNION les articles qui ont
            # fourni une mesure (sinon leur provenance serait filtrée et le pooling vide).
            _prov_pool = list(pico_articles[:25])
            _prov_seen = {a.get("id") for a in _prov_pool}
            for _a in (_epi_targeted.get("articles") or []):
                if _a.get("id") not in _prov_seen:
                    _prov_pool.append(_a)
                    _prov_seen.add(_a.get("id"))
            try:
                variables = _attach_model_spec(variables, _prov_pool,
                                               rob_judgements(scenario_id))
            except Exception as spec_err:  # le spec machine ne doit jamais bloquer la génération
                logger.error(f"model_spec build {scenario_id}: {spec_err}", exc_info=True)
            _carried.update(_epi_normalisation_meta(variables))

            # Le compte de preuves de chaque variable, sur TOUT le corpus pertinent, en SQL :
            # il était demandé au modèle, qui comptait parmi ses 25 articles.
            try:
                _counts = variable_evidence_counts(scenario_id, threshold, variables)
                _carried["evidence_count_rule"] = EVIDENCE_COUNT_RULE
                _carried["evidence_count_denominator"] = _counts["denominator"]
            except Exception as _ev_err:                     # jamais bloquant, jamais le compte du modèle
                logger.warning(f"Comptes de preuves des variables {scenario_id}: {_ev_err}")
                for _pv in (variables.get("predictor_variables") or []):
                    if isinstance(_pv, dict):
                        _pv["evidence_count"], _pv["evidence_level"] = None, None
                _carried["evidence_count_error"] = str(_ev_err)[:300]

            # Et ce que l'extraction a VRAIMENT lu de chaque variable : le compte ci-dessus
            # compte les mentions dans un résumé, celui-ci les articles dont l'extraction
            # rapporte la variable du codebook que le nom du prédicteur désigne. Les deux
            # restent, nommés séparément : une mention n'est pas une lecture.
            try:
                from .variables_of_interest import (REGISTER_EVIDENCE_RULE,
                                                    register_evidence)

                _reg = register_evidence(scenario_id, variables, threshold, lang or "en")
                _carried["register_evidence_rule"] = REGISTER_EVIDENCE_RULE
                _carried["register_evidence"] = _reg
            except Exception as _rg_err:                     # jamais bloquant
                logger.warning(f"Jointure au registre {scenario_id}: {_rg_err}")
                _carried["register_evidence_error"] = str(_rg_err)[:300]
            _carried.update(_epi_meta(_epi_targeted))
            _carried["truncated"] = bool(_cut or _parse.get("repaired"))
            if _parse.get("repaired"):
                _carried["truncated_repair"] = {"kept_chars": _parse["kept_chars"],
                                                "total_chars": _parse["total_chars"]}

        try:
            with engine.connect() as _cc:
                _corpus_total = _cc.execute(text("""
                    SELECT COUNT(*) FROM article_scenarios ars
                    JOIN literature_document d ON d.id = ars.document_id
                    WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
                """), {"sid": scenario_id}).scalar() or 0
        except Exception:
            _corpus_total = len(articles)
        variables["_meta"] = {
            "scenario_id": scenario_id,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            # Outcome/variables/algorithme dérivés du sous-ensemble PERTINENT.
            "corpus_total": int(_corpus_total),            # corpus complet
            "relevant_total": len(articles),               # au-dessus du seuil
            "pico_articles_used": len(pico_articles),      # articles pertinents (entrée du modèle ; PICO optionnel par article)
            "auto_generated": True,
            "validation_status": "pending",
            "evidence_fingerprint": evidence_fingerprint,
            # Jusqu'où la lecture du corpus était allée (`digest.map_state`) : relu par
            # `_reusable_spec`, un spec écrit sur une lecture partielle se refait une fois
            # la lecture avancée.
            "map_state": _map,
            "reused": _reused is not None,
            # Combien d'articles du corpus MESURENT un paramètre, combien en ont donné une
            # valeur, et ce que l'extraction n'a pas pu lire : l'onglet Modèle peut dire « 0
            # sur 2 732 » au lieu de « aucun paramètre extrait », qui laissait croire à une
            # panne. Puis la règle du compte de preuves des variables, et si la réponse a dû
            # être réparée (`truncated`).
            **_carried,
        }

        # Sauvegarder en DB. persist="proposal" (Phase 5) écrit dans un slot
        # de staging sans toucher le spec actif validé.
        _beat("write")
        with engine.begin() as conn:
            if persist == "proposal":
                conn.execute(text("""
                    INSERT INTO scenario_settings (scenario_id, variables_proposal_json, proposal_generated_at, updated_at)
                    VALUES (:sid, CAST(:vars AS jsonb), NOW(), NOW())
                    ON CONFLICT (scenario_id) DO UPDATE
                    SET variables_proposal_json = CAST(:vars AS jsonb),
                        proposal_generated_at = NOW(),
                        updated_at = NOW()
                """), {"sid": scenario_id, "vars": _json.dumps(variables)})
            else:
                # variables_lang = langue de génération (pour l'affichage localisé) ;
                # variables_i18n remis à NULL car les traductions en cache sont périmées.
                conn.execute(text("""
                    INSERT INTO scenario_settings (scenario_id, variables_json, variables_validated, variables_generated_at, variables_lang, variables_i18n, updated_at)
                    VALUES (:sid, CAST(:vars AS jsonb), FALSE, NOW(), :vlang, NULL, NOW())
                    ON CONFLICT (scenario_id) DO UPDATE
                    SET variables_json = CAST(:vars AS jsonb),
                        variables_validated = FALSE,
                        variables_generated_at = NOW(),
                        variables_lang = :vlang,
                        variables_i18n = NULL,
                        updated_at = NOW()
                """), {"sid": scenario_id, "vars": _json.dumps(variables), "vlang": (_norm_lang(lang) or "fr")})

        logger.info(f"Variables & Modèle générés ({persist}) pour {scenario_id}: {len(pico_articles)} articles PICO.")
        return variables

    except Exception as e:
        logger.error(f"Variables generation {scenario_id}: {e}", exc_info=True)
        # A job has no request: the language is the one the generation was asked in.
        return {"error": _msg(lang, e.fr, e.en) if isinstance(e, TwoLanguageError) else str(e)}


def _detect_variables_lang(variables: dict) -> str:
    """Heuristique FR/EN pour les lignes LEGACY dépourvues de variables_lang."""
    po = (variables or {}).get("primary_outcome") or {}
    sample = " ".join(str(po.get(k, "")) for k in ("name", "definition", "measurement")).lower()
    for pv in (variables.get("predictor_variables") or [])[:3]:
        sample += " " + str((pv or {}).get("definition", "")).lower()
    if not sample.strip():
        return "fr"
    fr = sum(sample.count(m) for m in (" le ", " la ", " les ", " des ", " une ", " du ", " et ",
                                       " pour ", " être", " taux ", "é", "è", "à", "ç"))
    en = sum(sample.count(m) for m in (" the ", " of ", " and ", " for ", " rate ", " number ",
                                       " is ", " to ", " in ", " with "))
    return "en" if en > fr else "fr"


def _translate_batch(client, texts: list, lang_name: str, may_split: bool = True,
                     model: str | None = None) -> list:
    """Un appel de traduction. Coupé au plafond, le lot est scindé en deux moitiés, chacune
    demandée une fois : une traduction coupée n'est pas une traduction plus courte. LÈVE
    sur toute autre panne et sur une réponse de mauvaise forme. `model` : celui que
    l'appelant a lu une fois (les deux moitiés vont au même), le modèle d'écriture sinon."""
    model = model or _model("write")
    import json as _json
    sys = (f"You are a professional medical translator. Translate each string in the input "
           f"array to {lang_name}. Preserve medical/technical terms, units (e.g. /100k, mg, %), "
           "acronyms (ARI, RSV, SARIMAX, ED), and all numbers. Do NOT add explanations or notes. "
           "Do not use the em dash character. "
           'Return ONLY a JSON object {"items": [...]} whose "items" is a JSON array of the '
           "translated strings, in the SAME order and with EXACTLY the same length as the input.")
    usr = _json.dumps({"items": list(texts)}, ensure_ascii=False)
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": sys}, {"role": "user", "content": usr}],
            temperature=0, seed=42, max_tokens=4000,
            response_format={"type": "json_object"},
        )
        out = _json.loads(json_content(resp, f"translate_strings ({len(texts)} strings)"))
    except LLMTruncated:
        if not may_split or len(texts) < 2:
            raise
        half = (len(texts) + 1) // 2
        return (_translate_batch(client, texts[:half], lang_name, may_split=False, model=model)
                + _translate_batch(client, texts[half:], lang_name, may_split=False, model=model))
    items = out.get("items") if isinstance(out, dict) else None
    if isinstance(items, list) and len(items) == len(texts) and all(isinstance(x, str) for x in items):
        return items
    raise ValueError(f"shape mismatch ({type(items).__name__}, "
                     f"{len(items) if isinstance(items, list) else 'n/a'} vs {len(texts)})")


#: La version du prompt de traduction. Une traduction que le modèle n'a pas su rendre (forme
#: fausse, réponse coupée deux fois) est retenue avec elle dans `variables_i18n` : la
#: redemander donnerait la même réponse (température 0 et graine, qu'un modèle OpenAI reçoit),
#: et elle l'était à chaque affichage (audit A2-20). Un prompt nouveau redemande une fois.
_TRANSLATE_PROMPT_VERSION = 1
#: Les réponses inutilisables d'affilée qu'il faut, quand elles ne sont pas reproductibles
#: (Claude, qui ne reçoit ni température ni graine, ou un modèle OpenAI qui raisonne :
#: `llm_usage.answers_reproducible`), pour retenir la marque. Une seule, et un tirage malchanceux
#: servait l'original pour de bon ; aucune, et un spec que le modèle ne sait pas traduire
#: repayait un appel `write` (Claude Opus 5.5, avec sa réflexion) à chaque affichage.
_TRANSLATE_STRIKES_UNREPRODUCIBLE = 2
#: Ce que le dernier appel de traduction de CE fil a laissé : `final` vrai quand l'échec n'est
#: pas une panne, `reproducible` quand la même demande redonnerait la même réponse. Posés par
#: `_llm_translate_strings`, lus par `_translate_variables` juste après, dans le même fil ; un
#: remplaçant de test qui ne les pose pas vaut « transitoire ».
_translate_outcome = threading.local()


def _translation_marker_holds(marker: object) -> bool:
    """La marque d'une traduction impossible sert l'original sans appel : écrite pour ce prompt,
    et sur une réponse reproductible ou après assez de réponses inutilisables d'affilée. Une
    marque d'avant ce champ (`reproducible` absent) venait d'OpenAI à température 0."""
    if not (isinstance(marker, dict) and marker.get("v") == _TRANSLATE_PROMPT_VERSION):
        return False
    if marker.get("reproducible", True):
        return True
    try:
        return int(marker.get("strikes") or 0) >= _TRANSLATE_STRIKES_UNREPRODUCIBLE
    except (TypeError, ValueError):
        return False


def _translation_marker_key(lang: str) -> str:
    return f"{lang}:unusable"


def _llm_translate_strings(texts: list, target_lang: str) -> list | None:
    """Traduit une liste de chaînes vers 'en'/'fr' (ordre + longueur conservés).

    Renvoie None en cas d'échec : il renvoyait les chaînes d'ORIGINE, que l'appelant
    mettait en cache COMME la traduction, si bien qu'une panne passagère figeait l'anglais
    dans l'affichage français jusqu'à la prochaine régénération du spec. `_translate_outcome.final`
    dit si l'échec se répétera (réponse de mauvaise forme, coupée deux fois) ou non (panne)."""
    from llm_usage import MeteredOpenAI as _OAI, answers_reproducible, is_transient_llm_error
    _translate_outcome.final = False
    # Read once: the model whose answers are judged reproducible is the one the batch is sent
    # to, even if the provider is switched while it runs.
    write_model = _model("write")
    _translate_outcome.reproducible = answers_reproducible(write_model)
    if not texts:
        return texts
    lang_name = "English" if target_lang == "en" else "French"
    try:
        return _translate_batch(_OAI(timeout=90.0, purpose="translate_strings"), list(texts), lang_name,
                                model=write_model)
    except Exception as e:
        _translate_outcome.final = not is_transient_llm_error(e)
        logger.warning(f"translate_strings failed ({'final' if _translate_outcome.final else 'transient'}): {e}")
        return None


def _translate_variables_payload(variables: dict, target_lang: str) -> dict:
    """Copie TRADUITE de variables_json : seuls les champs d'AFFICHAGE sont traduits
    (noms, définitions, libellés, justifications, listes de bases/notes). machine_name,
    dtype, task_type, family, metric, cv, provenance, ranges numériques et structure du
    model_spec restent identiques. Les noms/justification traduits sont propagés dans le
    model_spec miroir (lu par /model/spec)."""
    return _translate_variables(variables, target_lang)[0]


def _translate_variables(variables: dict, target_lang: str) -> tuple[dict, bool]:
    """(copie traduite, traduite ou non). Une traduction en échec rend la copie NON
    traduite et False : servie telle quelle, elle ne doit pas être mise en cache."""
    import copy
    v = copy.deepcopy(variables or {})
    texts: list = []
    setters: list = []

    def _add(container, key):
        val = container.get(key)
        if isinstance(val, str) and val.strip():
            texts.append(val)
            setters.append((len(texts) - 1, lambda new, c=container, k=key: c.__setitem__(k, new)))

    def _add_list(lst):
        if isinstance(lst, list):
            for i, item in enumerate(lst):
                if isinstance(item, str) and item.strip():
                    texts.append(item)
                    setters.append((len(texts) - 1, lambda new, l=lst, idx=i: l.__setitem__(idx, new)))

    po = v.get("primary_outcome") or {}
    for k in ("name", "definition", "measurement", "timeframe"):
        _add(po, k)
    for so in (v.get("secondary_outcomes") or []):
        if isinstance(so, dict):
            for k in ("name", "definition"):
                _add(so, k)
    for pv in (v.get("predictor_variables") or []):
        if isinstance(pv, dict):
            for k in ("name", "definition", "data_source"):
                _add(pv, k)
    ra = v.get("recommended_algorithm") or {}
    for k in ("primary", "rationale", "validation_method"):
        _add(ra, k)
    _add_list(ra.get("alternatives"))
    at = v.get("alert_thresholds") or {}
    for lvl in ("green", "orange", "red"):
        band = at.get(lvl)
        if isinstance(band, dict):
            for k in ("label", "rationale", "description"):
                _add(band, k)
    _add_list(v.get("required_databases"))
    for k in ("sample_size_recommendation", "update_frequency", "implementation_notes"):
        _add(v, k)

    if not texts:
        return v, True
    _translate_outcome.final = False
    _translate_outcome.reproducible = True
    translated = _llm_translate_strings(texts, target_lang)
    if not isinstance(translated, list) or len(translated) != len(texts):
        return v, False   # sécurité : ne jamais corrompre, et ne rien mettre en cache
    for idx, setter in setters:
        setter(translated[idx])

    # Propager les noms/justification traduits dans le model_spec miroir.
    ms = v.get("model_spec")
    if isinstance(ms, dict):
        if isinstance(ms.get("outcome"), dict) and po.get("name"):
            ms["outcome"]["name"] = po["name"]
        name_by_mn = {pv.get("machine_name"): pv.get("name")
                      for pv in (v.get("predictor_variables") or []) if isinstance(pv, dict)}
        for f in (ms.get("features") or []):
            if isinstance(f, dict) and name_by_mn.get(f.get("machine_name")):
                f["name"] = name_by_mn[f["machine_name"]]
        if isinstance(ms.get("algorithm"), dict) and ra.get("rationale"):
            ms["algorithm"]["rationale"] = ra["rationale"]
    return v, True


def _get_localized_variables(scenario_id: str, lang, base_variables: dict | None = None,
                             variables_lang=None, variables_i18n=None) -> dict | None:
    """variables_json rendu dans la langue demandée (traduction non destructive mise en
    cache par langue dans variables_i18n). Charge depuis la DB si base_variables absent."""
    import json as _json
    req = _norm_lang(lang)
    if base_variables is None:
        with engine.connect() as conn:
            r = conn.execute(text(
                "SELECT variables_json, variables_lang, variables_i18n "
                "FROM scenario_settings WHERE scenario_id = :sid"
            ), {"sid": scenario_id}).mappings().first()
        if not (r and r["variables_json"]):
            return None
        base_variables = dict(r["variables_json"])
        variables_lang, variables_i18n = r.get("variables_lang"), r.get("variables_i18n")
    if not req:
        return base_variables
    base = _norm_lang(variables_lang) or _detect_variables_lang(base_variables)
    if req == base:
        return base_variables
    cache = variables_i18n if isinstance(variables_i18n, dict) else {}
    if isinstance(cache.get(req), dict):
        return cache[req]
    _marker = cache.get(_translation_marker_key(req))
    if _translation_marker_holds(_marker):
        # Le modèle n'a pas su traduire ce spec avec ce prompt : la même demande redonnerait
        # la même réponse. L'original est servi, sans appel, jusqu'à un prompt nouveau ou
        # une régénération (qui remet variables_i18n à NULL).
        return base_variables
    if not may_spend():
        # A read-only key reads the stored language: a translation is a paid call and a write.
        return base_variables
    translated, ok = _translate_variables(base_variables, req)
    if not ok:
        # Un échec n'est pas une traduction : servi tel quel, NON mis en cache, pour que le
        # prochain affichage réessaie au lieu de resservir l'original pour toujours. Un
        # échec qui n'est pas une panne, lui, est retenu avec la version du prompt (audit
        # A2-20) : la marque sert l'original sans appel quand la réponse était reproductible,
        # ou à la deuxième réponse inutilisable d'affilée quand elle ne l'était pas.
        if getattr(_translate_outcome, "final", False):
            _reproducible = bool(getattr(_translate_outcome, "reproducible", True))
            _before = (_marker if isinstance(_marker, dict) and _marker.get("v") == _TRANSLATE_PROMPT_VERSION
                       else {})
            try:
                _strikes = int(_before.get("strikes") or 0) + 1
            except (TypeError, ValueError):
                _strikes = 1
            try:
                with engine.begin() as conn:
                    conn.execute(text(
                        "UPDATE scenario_settings SET variables_i18n = "
                        "jsonb_set(COALESCE(variables_i18n, '{}'::jsonb), :path, CAST(:val AS jsonb), true) "
                        "WHERE scenario_id = :sid"
                    ), {"sid": scenario_id, "path": "{" + _translation_marker_key(req) + "}",
                        "val": _json.dumps({"v": _TRANSLATE_PROMPT_VERSION,
                                            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                            "reproducible": _reproducible, "strikes": _strikes})})
            except Exception as e:
                logger.warning(f"translation marker {scenario_id}/{req}: {e}")
        return translated
    try:  # cache best-effort ; l'affichage ne doit pas échouer si l'écriture échoue
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE scenario_settings SET variables_i18n = "
                "jsonb_set(COALESCE(variables_i18n, '{}'::jsonb), :path, CAST(:val AS jsonb), true) "
                "WHERE scenario_id = :sid"
            ), {"sid": scenario_id, "path": "{" + req + "}", "val": _json.dumps(translated)})
    except Exception as e:
        logger.warning(f"cache variables_i18n {scenario_id}/{req}: {e}")
    return translated


@app.post("/scenarios/{scenario_id}/variables/generate")
def generate_scenario_variables(scenario_id: str, lang: str | None = Query(None), _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Déclenche la génération asynchrone des Variables & Modèle depuis les articles pertinents."""
    import threading
    import time

    # Une revue de littérature ne fabrique pas de variables prédictives : on le dit
    # dans la forme que l'API parle déjà, plutôt que par une erreur.
    from .scenario_store import CAP_MODEL, capability_refusal, scenario_can
    if not scenario_can(scenario_id, CAP_MODEL):
        return {"status": "not_applicable", **capability_refusal(scenario_id, CAP_MODEL)}

    if _job_is_active(_VARIABLES_GENERATION_JOBS.get(scenario_id), stale_after=GENERATION_JOB_STALE_S):
        return {"status": "already_running"}

    _VARIABLES_GENERATION_JOBS[scenario_id] = {"status": "running", "started_at": time.time(),
                                               "heartbeat": time.time()}

    def _run():
        try:
            result = _generate_variables_from_pico(
                scenario_id, lang=lang,
                progress=lambda phase: _job_beat(_VARIABLES_GENERATION_JOBS, scenario_id, phase=phase))
            if "error" in result:
                _VARIABLES_GENERATION_JOBS[scenario_id] = {"status": "error", "error": result["error"]}
            else:
                _VARIABLES_GENERATION_JOBS[scenario_id] = {
                    "status": "done",
                    "generated_at": result.get("_meta", {}).get("generated_at"),
                    "variables_count": len(result.get("predictor_variables", [])),
                }
        except Exception as e:
            logger.error(f"Variables job {scenario_id}: {e}", exc_info=True)
            _VARIABLES_GENERATION_JOBS[scenario_id] = {"status": "error", "error": str(e)}

    threading.Thread(target=_run, daemon=True).start()
    return {"status": "started", "scenario_id": scenario_id}


@app.get("/scenarios/{scenario_id}/variables/generate/status")
def get_variables_generation_status(scenario_id: str) -> dict[str, Any]:
    """Statut du job de génération des variables."""
    return _VARIABLES_GENERATION_JOBS.get(scenario_id, {"status": "idle"})


@app.get("/scenarios/{scenario_id}/epidemic-parameters/candidates")
def get_epidemic_parameter_candidates(scenario_id: str, limit: int = 0) -> dict[str, Any]:
    """Les articles du corpus pertinent qui RAPPORTENT un paramètre épidémiologique, avec
    le ou les paramètres que chacun mesure. Lecture seule, sans LLM : dit ce que la
    littérature du scénario contient avant toute extraction.

    `n_candidates` compte TOUT le corpus, comme le fait l'extraction : cet endroit
    répondait « 40 » pour n'importe quel corpus au-delà de 40, donc un chiffre différent
    de celui annoncé par l'extraction pour le même scénario. `limit > 0` ne tronque que la
    LISTE renvoyée (`articles`), jamais les compteurs."""
    arts = parameter_candidates(scenario_id)        # tout le corpus, jamais d'échantillon ; en cache
    by_param: dict[str, int] = {}
    for a in arts:
        for p in a["params_mentioned"]:
            by_param[p] = by_param.get(p, 0) + 1
    _shown = arts if int(limit or 0) <= 0 else arts[:int(limit)]
    return {
        "scenario_id": scenario_id,
        "n_candidates": len(arts),                 # tout le corpus
        "by_parameter": by_param,                  # compté sur tout le corpus
        "articles_listed": len(_shown),
        "articles": [{"id": a["id"], "title": (a.get("title") or "")[:200], "year": a.get("year"),
                      "doi": a.get("doi"), "study_design": a.get("study_design"),
                      "quality_score": a.get("quality_score"),
                      "parameters": a["params_mentioned"]} for a in _shown],
    }


#: Les extractions ciblées en cours, par scénario. L'endpoint tournait la passe entière
#: (des dizaines de lots payants) DANS la requête, sans verrou : deux clics, deux passes
#: en parallèle, et un délai HTTP qui tuait la lecture sans arrêter la dépense (audit A6-02).
_EPI_EXTRACT_JOBS: dict[str, dict] = {}
_epi_extract_lock = threading.Lock()
register_job_registry("epi_parameters", _EPI_EXTRACT_JOBS, lock=_epi_extract_lock)
#: Silence au-delà duquel une extraction « en cours » est tenue pour morte. Un lot donne
#: signe de vie à chaque réponse ; dix minutes couvrent un lot scindé et repris.
EPI_EXTRACT_STALE_S = 600.0


def _run_epidemic_parameter_extraction(scenario_id: str, max_articles: int = 0,
                                       progress: Callable[[dict], None] | None = None) -> dict[str, Any]:
    """L'extraction CIBLÉE des paramètres épidémiologiques, fusionnée dans le spec déjà
    stocké (le reste du spec est inchangé et n'est PAS régénéré), puis le pooling pondéré
    par la qualité. Le corps de l'endpoint, synchrone : le job l'héberge."""
    import json as _json

    name = _get_scenario_name(scenario_id)
    targeted = extract_epidemic_observations(scenario_id, disease_hint=name, max_articles=max_articles,
                                             progress=progress)
    if not targeted.get("params"):
        # ── Dire ce qui s'est passé, pas ce que dirait la littérature ────────
        # « Aucune valeur exploitable dans les articles qui mentionnent un paramètre »
        # est une affirmation définitive sur les articles. Elle était servie telle quelle
        # quand TOUS les lots avaient échoué (quota, délai, clé invalide, réponse
        # malformée) : le modèle n'avait jamais examiné un seul des 205 articles.
        _st = str(targeted.get("status") or "ok")
        _failed = int(targeted.get("n_batches_failed") or 0)
        _nb = int(targeted.get("n_batches") or 0)
        _unexamined = int(targeted.get("n_not_examined") or 0)
        # In both languages: the pass runs in a thread, which has no reader's language, and
        # `_epi_extract_job_view` says it in the one of whoever reads (audit of 26 December 2026:
        # a French sentence in an English review).
        if _st == "no_key":
            _message = {"fr": "Aucune clé de modèle n'est configurée : l'extraction n'a pas eu lieu. "
                              "Ce n'est pas un constat sur les articles.",
                        "en": "No model key is configured: the extraction did not run. "
                              "This says nothing about the articles."}
        elif _st == "llm_unavailable":
            _message = {"fr": f"L'extraction n'a pas pu être faite : les {_nb} lots ont tous échoué et "
                              f"{_unexamined} articles n'ont pas été examinés. Ce n'est pas un constat "
                              "sur les articles.",
                        "en": f"The extraction could not be done: all {_nb} batches failed and "
                              f"{_unexamined} articles were not examined. This says nothing about the articles."}
        elif _st == "llm_partial":
            _message = {"fr": f"Extraction partielle : {_failed} lots sur {_nb} ont échoué et {_unexamined} "
                              "articles n'ont pas été examinés. Aucune valeur exploitable dans ceux qui l'ont été.",
                        "en": f"Partial extraction: {_failed} batches of {_nb} failed and {_unexamined} articles "
                              "were not examined. No usable value in those that were."}
        elif targeted.get("n_candidates"):
            _message = {"fr": "Aucune valeur exploitable dans les articles qui mentionnent un paramètre.",
                        "en": "No usable value in the articles that mention a parameter."}
        else:
            _message = {"fr": "Aucun article du corpus ne rapporte de paramètre épidémiologique.",
                        "en": "No article of the corpus reports an epidemiological parameter."}
        return {"status": ("llm_unavailable" if _st in ("llm_unavailable", "no_key")
                           else "partial" if _st == "llm_partial" else "no_parameters"),
                "scenario_id": scenario_id,
                "n_candidates": targeted.get("n_candidates", 0),
                "n_articles_examined": targeted.get("n_articles_used", 0),
                "n_batches": _nb, "n_batches_failed": _failed,
                "n_not_examined": _unexamined,
                "message": _message["fr"], "message_i18n": _message}

    # Pool de provenance : les articles du contexte UNION ceux qui ont fourni une mesure.
    thr = _get_scenario_threshold(scenario_id)
    pool = _get_above_threshold_articles(scenario_id, thr, full_rows=25, limit=25)
    seen = {a.get("id") for a in pool}
    for a in (targeted.get("articles") or []):
        if a.get("id") not in seen:
            pool.append(a)
            seen.add(a.get("id"))
    from .scenario_store import CAP_MODEL, scenario_can
    can_model = scenario_can(scenario_id, CAP_MODEL)

    # ── Le spec est lu sous verrou APRÈS la passe, pas avant ─────────────────
    # Il était lu avant la passe (des minutes de lots payants) puis réécrit en entier :
    # un paramètre adopté ou un spec modifié entre les deux était effacé sans un mot, le
    # symptôme d'A7-33 avec les rôles inversés. La ligne est relue verrouillée
    # (`FOR UPDATE`) dans la transaction qui l'écrit, et tout est reconstruit sur ce
    # blob-là : son spec, sa version et ses paramètres adoptés restent, et la passe n'y
    # change que ce qui est à elle (les observations, le bloc épidémiologique, la
    # provenance de ses articles, ses compteurs). Sous le verrou, du calcul pur seulement.
    with engine.begin() as conn:
        # Un FOR UPDATE sur une ligne absente ne verrouille rien : elle est posée d'abord.
        conn.execute(text(
            "INSERT INTO scenario_settings (scenario_id, updated_at) VALUES (:sid, NOW())"
            " ON CONFLICT (scenario_id) DO NOTHING"), {"sid": scenario_id})
        row = conn.execute(text(
            "SELECT variables_json FROM scenario_settings WHERE scenario_id = :sid FOR UPDATE"
        ), {"sid": scenario_id}).mappings().first()
        # Une revue de littérature n'aura JAMAIS de spécification : l'étape qui en écrit
        # une lui est retirée. Exiger une spécification ici revenait à lui demander de
        # faire d'abord une chose qu'elle ne peut pas faire, pour obtenir une mise en
        # commun qui est pourtant un produit de revue à part entière.
        variables = dict(row["variables_json"]) if (row and row["variables_json"]) else {}
        variables["epidemic_parameters"] = merge_epidemic_observations(
            variables.get("epidemic_parameters"), targeted)
        if can_model and isinstance(variables.get("model_spec"), dict) and variables["model_spec"]:
            # Le bloc épidémiologique SEUL : les modifications du spec (variables,
            # algorithme, modèle d'outcome, version) restent (audit A6-05).
            variables = recompute_epidemic_block(variables, pool, rob_judgements(scenario_id))
        elif can_model:
            variables = _attach_model_spec(variables, pool, rob_judgements(scenario_id))
        else:
            # Le regroupement des observations vit dans un module PUR : on l'appelle
            # seul. Une revue obtient ses paramètres mis en commun, avec leurs intervalles
            # et la provenance de chaque étude, sans qu'on lui fabrique un outcome, des
            # variables explicatives et un algorithme dont elle n'a que faire.
            import seir_model as _seir
            _ids = {a["id"] for a in pool if a.get("id") is not None}
            # Études à égalité, le jugement humain du risque de biais en sensibilité.
            _w = {a["id"]: 1.0 for a in pool if a.get("id") is not None}
            _pooled = _seir.normalize_extracted_parameters(
                variables.get("epidemic_parameters"), _ids, _w,
                rob_by_id=rob_judgements(scenario_id))
            variables["epidemic_parameters_pooled"] = {
                k: v for k, v in _pooled.items() if k not in ("cited", "normalisation")}
            variables[EPI_NORMALISATION_KEY] = dict(_pooled.get("normalisation") or {})
        meta = dict(variables.get("_meta") or {})
        meta.update(_epi_meta(targeted))
        meta.update(_epi_normalisation_meta(variables))
        variables["_meta"] = meta
        conn.execute(text("""
            UPDATE scenario_settings
            SET variables_json = CAST(:v AS jsonb), variables_i18n = NULL,
                seir_projection_json = NULL, seir_projection_generated_at = NULL,
                updated_at = NOW()
            WHERE scenario_id = :sid
        """), {"v": _json.dumps(variables, default=str), "sid": scenario_id})

    _epi = ((variables.get("model_spec") or {}).get("epidemic_parameters")
            or variables.get("epidemic_parameters_pooled") or {})
    return {
        "status": "ok",
        "scenario_id": scenario_id,
        "n_candidates": targeted.get("n_candidates", 0),
        "n_articles_with_values": targeted.get("n_with_values", 0),
        # Ce qui n'a PAS pu être lu, même quand le reste a donné des valeurs : la réponse
        # de succès taisait les lots perdus.
        "n_articles_examined": targeted.get("n_articles_used", 0),
        "n_from_fulltext": targeted.get("n_from_fulltext", 0),
        "n_batches": targeted.get("n_batches", 0),
        "n_batches_failed": targeted.get("n_batches_failed", 0),
        "n_batches_split": targeted.get("n_batches_split", 0),
        "n_not_examined": targeted.get("n_not_examined", 0),
        "failed_article_ids": targeted.get("failed_article_ids") or [],
        "disease": _epi.get("disease") or targeted.get("disease"),
        "applicable": bool(_epi.get("applicable")),
        # With how each was pooled (`method`, `pooling`: random effects, quality-weighted
        # mean, one study or the narrative estimate), which the panel says beside the value.
        "parameters": {k: {"value": v.get("value"), "ci_low": v.get("ci_low"), "ci_high": v.get("ci_high"),
                           "n_studies": v.get("n_studies"), "unit": v.get("unit"),
                           "method": v.get("method"), "pi_low": v.get("pi_low"),
                           "pi_high": v.get("pi_high"), "pooling": v.get("pooling")}
                       for k, v in (_epi.get("params") or {}).items()},
    }


def _epi_extract_job_view(scenario_id: str) -> dict[str, Any]:
    """Le job d'extraction d'un scénario tel que l'interface le lit : `running`, `done`
    (avec `result`, la réponse de la passe), `error`, `stalled` (en cours sans signe de vie
    depuis EPI_EXTRACT_STALE_S) ou `idle`."""
    job = dict(_EPI_EXTRACT_JOBS.get(scenario_id) or {"status": "idle"})
    if job.get("status") == "running" and not _job_is_active(job, stale_after=EPI_EXTRACT_STALE_S):
        job["status"] = "stalled"
    said = (job.get("result") or {}).get("message_i18n")
    if said:
        job["result"] = {**job["result"], "message": say(said["en"], said["fr"])}
        del job["result"]["message_i18n"]
    return {"scenario_id": scenario_id, **job}


@app.post("/scenarios/{scenario_id}/epidemic-parameters/extract")
def extract_scenario_epidemic_parameters(scenario_id: str, max_articles: int = 0, wait: bool = False,
                                         _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Relance la seule extraction CIBLÉE des paramètres épidémiologiques et la fusionne
    dans le spec déjà stocké (le reste du spec est inchangé et n'est PAS régénéré).

    Utile quand le corpus a grandi, ou pour un scénario dont le spec a été construit
    avant cette extraction. Le pooling pondéré par la qualité est refait ensuite.

    La passe tourne en arrière-plan, une seule à la fois par scénario : la réponse est
    `started` (ou `already_running`), et `GET .../epidemic-parameters/extract/status` dit
    où elle en est puis porte son `result`. Elle tournait DANS la requête, sans verrou
    (audit A6-02). `wait=true` l'attend, pour les scripts."""
    import time as _t

    def _beat(p: dict) -> None:
        _job_beat(_EPI_EXTRACT_JOBS, scenario_id, **p)

    with _epi_extract_lock:
        if _job_is_active(_EPI_EXTRACT_JOBS.get(scenario_id), stale_after=EPI_EXTRACT_STALE_S):
            return {**_epi_extract_job_view(scenario_id), "status": "already_running"}
        now = _t.time()
        _EPI_EXTRACT_JOBS[scenario_id] = {"status": "running", "started_at": now, "heartbeat": now,
                                          "max_articles": int(max_articles or 0)}

    def _run() -> None:
        try:
            result = _run_epidemic_parameter_extraction(scenario_id, max_articles, progress=_beat)
            _EPI_EXTRACT_JOBS[scenario_id] = {"status": "done", "result": result,
                                              "finished_at": _t.time()}
        except Exception as e:                               # noqa: BLE001 - l'état dit l'échec
            logger.error(f"Extraction des paramètres épidémiologiques {scenario_id}: {e}", exc_info=True)
            _EPI_EXTRACT_JOBS[scenario_id] = {"status": "error", "error": str(e)[:500],
                                              "finished_at": _t.time()}

    if wait:
        _run()
        return _epi_extract_job_view(scenario_id)
    threading.Thread(target=_run, daemon=True).start()
    return {"status": "started", "scenario_id": scenario_id}


@app.get("/scenarios/{scenario_id}/epidemic-parameters/extract/status")
def get_epidemic_parameter_extraction_status(scenario_id: str) -> dict[str, Any]:
    """Où en est l'extraction ciblée lancée par le POST, et son résultat une fois finie."""
    return _epi_extract_job_view(scenario_id)


@app.get("/scenarios/{scenario_id}/variables")
def get_scenario_variables(scenario_id: str, lang: str | None = Query(None)) -> dict[str, Any]:
    """
    Retourne les variables & modèle générés.
    Si absent, dit qu'ils ne sont pas générés : la génération reste derrière son POST.
    """
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT variables_json, variables_validated, variables_generated_at,
                   variables_lang, variables_i18n
            FROM scenario_settings WHERE scenario_id = :sid
        """), {"sid": scenario_id}).mappings().first()

    if row and row["variables_json"]:
        # Affichage localisé (traduction non destructive mise en cache par langue) :
        # le contenu fonctionnel (machine_name, model_spec) reste celui de variables_json.
        # The bands of an outcome template carry their two labels: shown in the language asked.
        import outcome_templates
        result = dict(outcome_templates.localize_bands(_get_localized_variables(
            scenario_id, lang, base_variables=dict(row["variables_json"]),
            variables_lang=row.get("variables_lang"), variables_i18n=row.get("variables_i18n")),
            lang or asked_lang()))
        result["_validated"] = row["variables_validated"]
        result["_generated_at"] = row["variables_generated_at"].isoformat() if row["variables_generated_at"] else None
        return result

    # Vérifier qu'il y a des articles avant de déclencher la génération
    threshold = _get_scenario_threshold(scenario_id)
    if not _has_above_threshold_articles(scenario_id, threshold):                   # existence seulement
        return {"status": "empty", "message": _msg(lang,
                "Aucun article au-dessus du seuil. Ajoutez des articles ou abaissez le seuil de similarité.",
                "No article above the threshold. Add articles or lower the similarity threshold.")}

    # Une revue de littérature ne fabrique pas de variables prédictives : la même réponse
    # que le POST, dans la forme que l'API parle déjà, sans passer par lui.
    from .scenario_store import CAP_MODEL, capability_refusal, scenario_can
    if not scenario_can(scenario_id, CAP_MODEL):
        return {"status": "not_applicable", **capability_refusal(scenario_id, CAP_MODEL)}

    # Job en échec : renvoyer l'erreur au lieu de relancer à chaque poll (évite
    # une boucle de regénération quand la génération échoue de façon persistante).
    _vj = _VARIABLES_GENERATION_JOBS.get(scenario_id, {})
    if _vj.get("status") == "error":
        return {"status": "error", "message": _vj.get("error") or _msg(
            lang, "Échec de la génération des variables.", "The variables could not be generated.")}

    # ── Un GET ne DÉPENSE pas ───────────────────────────────────────────────
    # Cette lecture appelait `generate_scenario_variables`, pourtant déclaré avec
    # `Depends(require_api_key)` : invoqué comme une fonction ordinaire, la dépendance ne
    # s'applique pas, et n'importe quel GET non authentifié lançait une génération LLM
    # complète (une par langue, à chaque ouverture de l'onglet tant que rien n'était
    # stocké). La génération reste derrière son POST, qui porte la clé ; ici on dit
    # seulement où elle en est, comme pour le brief (api/evidence.py).
    if _job_is_active(_vj):
        return {"status": "generating", "message": _msg(lang, "Génération en cours, réessayez dans 30 secondes.",
                                                        "Generating, try again in 30 seconds.")}
    return {"status": "not_generated",
            "message": _msg(lang,
                            "Variables et modèle pas encore générés pour ce corpus. "
                            "Lancez la génération depuis le bouton dédié.",
                            "Variables and model not generated yet for this corpus. "
                            "Start the generation from its own button.")}


@app.post("/scenarios/{scenario_id}/variables/validate")
def validate_scenario_variables(scenario_id: str, payload: dict[str, Any], request: Request = None,
                                _: None = Depends(require_api_key)) -> dict[str, Any]:
    """
    Valide (ou modifie) les variables & modèle générés par LLM.
    payload peut contenir les variables modifiées. La validation garde qui l'a faite
    (`spec_decided_by`, WP-39).
    """
    from .core import actor_of
    import json as _json
    from datetime import datetime, timezone

    variables_json = payload.get("variables_json")
    with engine.begin() as conn:
        if variables_json:
            # La projection SEIR en cache est calculée à partir de ce spec : un spec
            # remplacé par l'utilisateur la rend caduque. Sans cette invalidation, l'onglet
            # Modèle resservait, en la marquant « from_cache », une courbe issue des
            # paramètres que l'utilisateur venait justement de corriger.
            conn.execute(text("""
                UPDATE scenario_settings
                SET variables_json = CAST(:vars AS jsonb),
                    variables_validated = TRUE,
                    variables_lang = NULL,
                    variables_i18n = NULL,
                    seir_projection_json = NULL,
                    seir_projection_generated_at = NULL,
                    updated_at = NOW(),
                    spec_decided_by = :by, spec_decision = 'validated', spec_decided_at = NOW()
                WHERE scenario_id = :sid
            """), {"sid": scenario_id, "vars": _json.dumps(variables_json), "by": actor_of(request)})
        else:
            conn.execute(text("""
                UPDATE scenario_settings
                SET variables_validated = TRUE, updated_at = NOW(),
                    spec_decided_by = :by, spec_decision = 'validated', spec_decided_at = NOW()
                WHERE scenario_id = :sid
            """), {"sid": scenario_id, "by": actor_of(request)})

    return {"status": "validated", "scenario_id": scenario_id, "validated_at": datetime.now(timezone.utc).isoformat()}


def _norm_col(s: Any) -> str:
    """Normalise un nom de colonne pour l'appariement fichier↔data_template. MÊMES
    règles que model_trainer._norm (repli NFKD des accents, minuscules, non-alnum →
    « _ ») pour que la VALIDATION et l'ENTRAÎNEMENT s'accordent : un en-tête réel
    « Température max (J1) » s'apparie au machine_name « temperature_max_j1 »."""
    import unicodedata as _ud
    _s = _ud.normalize("NFKD", str(s if s is not None else "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", _s.lower()).strip("_")
