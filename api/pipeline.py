"""Corpus build (populate) and the full enrichment pipeline of a scenario.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time as _time
from typing import Any, Callable

import requests as _requests

from sqlalchemy import text

from .core import (CONTACT_EMAIL, EXHAUSTIVE_FEDERATION_BUDGET, POPULATE_FEDERATION_BUDGET,
                   _openai_pause_reason, _pause_after_llm_error, engine, logger, redact_keys,
                   register_job_registry, log_rss)
from .documents import (
    _llm_lang_directive,
    _normalize_doi,
    _strategy_is_degraded,
    _truncate_to_tokens,
    sanitize_db_text,
)
from .scenario_store import (ENRICH_WAIT_REASON, FULLTEXT_SETTLE_ERRORS, STEP_ORDER, ScenarioDeleted,
                             _get_scenario_threshold, _get_user_scenario_or_404,
                             clean_after_deleted_scenario, databases_only, date_left_undated,
                             date_own_move,
                             enrich_gate, fulltext_settled_sql, gate_rows_written, has_abstract_sql,
                             has_fulltext_chunk_sql, not_duplicate_sql, pending_embedding_sql,
                             carried_steps, first_provider_cut,
                             pending_steps, provider_resume_mark, pipeline_enrich_gate, pipeline_enrich_scope,
                             scenario_deleted, scenario_row_exists, scenario_scope_sql,
                             scenario_threshold_info)
from .search import (
    core_source_parts,
    core_source_query,
    DOAJ_MAX_QUERY_CHARS,
    EPMC_BISECT_DEPTH,
    EXHAUSTIVE_MAX_PER_SOURCE,
    LIVE_MAX_PER_SOURCE,
    OPENAIRE_MAX_OPERATORS,
    OPENALEX_BISECT_DEPTH,
    RANKED_PASS_MAX,
    SOURCE_OUTCOMES_COUNTED,
    S2_MAX_QUERY_ENCODED,
    URL_QUERY_MAX_ENCODED,
    _url_encoded_len,
    _boolean_corpus_ids,
    _bisect_boolean,
    _boolean_to_arxiv,
    _boolean_to_epmc,
    _boolean_to_s2,
    _count_operators,
    _build_where,
    _clean_boolean,
    _combined_query_text,
    _dedup_scenario_links,
    _facet_ops,
    _facets_intersect,
    _generate_search_strategy,
    _ids_within_criteria,
    _kept_link_counts,
    _looks_boolean,
    excludes_preprints,
    preprint_sql,
    _coverage_caveat,
    _multi_query_corpus_ids,
    _normalize_sub_queries,
    _outcome_summary,
    _parse_boolean_ast,
    _plain_keywords,
    _prisma_identification_figures,
    _set_scenario_corpus,
    _shorten_boolean,
    _source_label,
    _split_boolean,
    _store_prisma_identification,
    _strategy_to_store,
    source_counters,
    source_record_keys,
    _boolean_as_read,
    _portable_boolean,
    _tokenize_boolean,
    _fold_facets_for_federation,
    epmc_wrap,
    europepmc_source_parts,
    europepmc_source_query,
    searches_epmc_full_text,
    openalex_source_query,
    pubmed_fallback_query,
    pubmed_source_query,
    pubmed_variant_problem,
    pubmed_source_term,
)
from .sources import (
    NCBI_ESEARCH_CEILING,
    RefusedPage,
    fetch_crossref,
    fetch_europepmc,
    fetch_openalex,
    openalex_page,
    pubmed_efetch,
    pubmed_esearch,
    pubmed_page,
    pubmed_zero_reason,
    stored_authors,
    _ingest_doc_direct,
    _ncbi_get,
    openalex_params,
    pubmed_esearch_by_years,
    s2_headers_paced,
    s2_key,
    pubmed_year_bounds,
    period_params,
    period_query,
    _parse_arxiv,
    _parse_arxiv_total,
    _parse_clinicaltrials,
    _parse_core,
    _parse_doaj,
    _parse_openaire_graph,
    _parse_semantic_scholar,
)
from .clustering import (
    _build_clusters_payload,
    _cluster_core,
    _clustering_docs,
    _persist_clustering_result,
    _run_clustering_background,
)
from .knowledge_graph import _precompute_user_kg
from llm_usage import model_for as _model


#: Combien de temps le pipeline ATTEND son étape d'extraction avant de passer à la suite.
#: Elle ne s'arrête pas pour autant : passé ce budget elle continue en arrière-plan, et
#: l'étape le dit (`still_running`). Sans borne, un corpus de plusieurs milliers
#: d'articles pertinents retiendrait le pipeline des heures ; sans attente du tout, le
#: brief et les variables liraient une extraction qui n'a pas encore écrit une ligne.
#: `PIPELINE_EXTRACTION_WAIT_S=0` pour ne pas attendre.
EXTRACTION_WAIT_S = 3600


def _extraction_wait_budget_s() -> float:
    """Le budget d'attente, en secondes, lu dans l'environnement. Une valeur illisible
    ou negative garde le defaut. Pur, hors la lecture de l'environnement."""
    raw = (os.getenv("PIPELINE_EXTRACTION_WAIT_S") or "").strip()
    if not raw:
        return float(EXTRACTION_WAIT_S)
    try:
        value = float(raw)
    except ValueError:
        return float(EXTRACTION_WAIT_S)
    return value if value >= 0 else float(EXTRACTION_WAIT_S)



def _enrich_coverage(scenario_id: str, done_sql: str) -> tuple[int, int]:
    """(articles du périmètre des étapes d'enrichissement, ceux qui portent le fait). Le
    pourcentage d'une étape se calcule sur CE périmètre, celui qu'elle couvre : il l'était
    sur tout le corpus, et une étape PICO finie sur les 1 075 articles pertinents de
    HPAI_last affichait 6 % des 17 510 (audit A1-21)."""
    with engine.connect() as _c:
        row = _c.execute(text(f"""
            SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE {done_sql}) AS done
            FROM literature_document ld
            JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
            WHERE {_enrich_gate()}
        """), {"sid": scenario_id}).mappings().first() or {}
    return int(row.get("total") or 0), int(row.get("done") or 0)


def _enrich_gate() -> str:
    """Le périmètre des étapes d'enrichissement du pipeline, en SQL.

    `all` par défaut, soit exactement la sélection d'avant : hors doublons et hors
    articles écartés, ce qui n'a jamais été une restriction mais la même règle que
    partout. `PIPELINE_ENRICH_SCOPE=relevant` la réduit au sous-ensemble pertinent,
    pour un jour où le budget de modèle doit être tenu."""
    return scenario_scope_sql(pipeline_enrich_scope(), doc="ld", link="asn")


def _auto_pipeline_after_search() -> bool:
    """Le pipeline complet d'enrichissement enchaîne-t-il automatiquement après une
    recherche (corpus construit ET scoré) ? Oui par défaut ; AUTO_PIPELINE_AFTER_SEARCH=0
    pour s'en tenir à la recherche (les onglets calculent alors à l'ouverture). Le panneau
    d'administration peut le changer à chaud (runtime_settings) : lu à la fin de chaque
    recherche."""
    import runtime_settings as _rs
    return bool(_rs.value("AUTO_PIPELINE_AFTER_SEARCH"))


#: Les tâches d'arrière-plan qu'une recherche finie lance avant le pipeline complet
#: (reclassement, clustering et ses résumés payants, knowledge graph : cf. la fin de
#: `_run_user_scenario_populate`), par scénario : {"started_at", "phase"}. Sa recherche se
#: lit déjà « done » et aucun autre registre ne les tient ; le moniteur d'administration les
#: lit ici (GET /admin/monitor).
_POST_SEARCH_JOBS: dict[str, dict] = {}
# Removed by its owner when the work ends: registered so that every registry is
# accounted for, never pruned while it holds a record.
register_job_registry("post_search", _POST_SEARCH_JOBS, running=lambda job: True)


# ── Une page qui échoue se réessaie, un nombre BORNÉ de fois ─────────────────────
# Neuf boucles de pagination sur onze s'arrêtaient au premier délai dépassé, au premier
# 429 ou 5xx d'une page N : la source finissait en `error` avec les pages d'avant N, et
# tout ce qui suivait était perdu ; un lot efetch de PubMed (200 notices) en échec était
# sauté. Trois tentatives, 2 s puis 4 s d'attente (8 s pour une quatrième, si on la
# règle), un `Retry-After` respecté jusqu'à FETCH_RETRY_AFTER_CAP_S, et jamais une
# attente au-delà du budget de fédération. Après la dernière, la source reste en
# `error`, nommée sur la carte, comme avant. Lus à l'appel : un test les règle à zéro.
FETCH_RETRY_ATTEMPTS = max(1, int(os.getenv("FETCH_RETRY_ATTEMPTS", "3") or 3))
FETCH_RETRY_BACKOFF_S = (2.0, 4.0, 8.0)
FETCH_RETRY_AFTER_CAP_S = 30.0
#: Les attentes d'un 429 quand l'appel porte la clé du serveur (Semantic Scholar). Avec la clé
#: et l'espacement d'une requête par seconde, la recherche de l'exposition du 13 octobre 2026
#: s'arrêtait encore à la deuxième page (200 notices sur 10 257) après les quatre attentes de
#: 2 à 8 s faites pour le quota anonyme, qu'insister durcit. Une clé ne l'est pas pour avoir
#: attendu : huit tentatives, quatre minutes au plus, jamais au-delà du budget de fédération.
#: Lues à l'appel : un test les raccourcit.
KEYED_429_WAITS_S = (5.0, 10.0, 20.0, 40.0, 60.0, 60.0, 60.0)


def retry_after_wait(value, default: float = 10.0, cap: float | None = None) -> float:
    """L'attente qu'un en-tête `Retry-After` demande, en secondes, bornée à
    FETCH_RETRY_AFTER_CAP_S (ou `cap`) ; `default` quand il manque ou ne se lit pas. Les
    appels de l'étape texte intégral dormaient le temps que l'en-tête disait, sans borne
    (audit A1-26). PUR/testable."""
    _cap = FETCH_RETRY_AFTER_CAP_S if cap is None else float(cap)
    try:
        _raw = str(value).strip() if value is not None else ""
        _s = float(_raw) if _raw else float(default)
    except (TypeError, ValueError):
        _s = float(default)
    return max(0.0, min(_s, _cap))


def retry_after_seconds(headers, now: Any = None) -> float | None:
    """How long a refusing service asks to wait, in seconds, from its response headers:
    `Retry-After` as seconds or as an HTTP date, or CORE's `X-RateLimit-Retry-After`, an
    instant ("2026-11-30T12:49:42+0000", on its 429s and on its 500s alike). None when none of
    them says, or says it unreadably. A moment already passed is 0. CORE's header was never
    read: each of its refusals was waited out by a guess. Pure."""
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime
    h = {str(k).lower(): v for k, v in (headers or {}).items()} if hasattr(headers, "items") else {}
    t = now or datetime.now(timezone.utc)
    raw = str(h.get("retry-after") or "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            try:
                when = parsedate_to_datetime(raw)
                return max(0.0, (when - t).total_seconds())
            except (TypeError, ValueError, IndexError):
                pass
    raw = str(h.get("x-ratelimit-retry-after") or "").strip()
    if raw:
        for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
            try:
                return max(0.0, (datetime.strptime(raw, fmt) - t).total_seconds())
            except ValueError:
                continue
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return None


#: Les liens source-union s'écrivent par LOTS, en une instruction : jusqu'à LINK_FLUSH_EVERY
#: liens, ou dès que LINK_FLUSH_INTERVAL_S s'est écoulé depuis le dernier lot, et à la fin
#: de chaque source. Chaque notice booléenne-native ouvrait sa propre transaction sous le
#: verrou du corpus (audit A1-12) : vingt mille notices Europe PMC, vingt mille
#: transactions, les autres fils en attente du verrou pendant chacune.
LINK_FLUSH_EVERY = 100
LINK_FLUSH_INTERVAL_S = 2.0

#: Le job du pipeline s'écrit en base à chaque TRANSITION (autre étape ou autre statut) et
#: sinon toutes les PIPELINE_STEP_WRITE_EVERY_S secondes au plus : chaque tic de
#: progression (un lot de cosinus, dix textes) faisait un UPDATE et une ligne INFO
#: (audit A1-22). L'état en mémoire, que l'interface lit, suit chaque tic.
PIPELINE_STEP_WRITE_EVERY_S = 15.0


def step_write_due(state: dict, step: str, status: str, now: float,
                   every_s: float = PIPELINE_STEP_WRITE_EVERY_S) -> bool:
    """Faut-il écrire ce tic du pipeline en base, et le journaliser ? Oui à une transition
    (autre étape ou autre statut), oui quand la dernière écriture date de `every_s` ou
    plus ; `state` retient (étape, statut) et la date de la dernière écriture. PUR."""
    _key = (step, status)
    if state.get("key") != _key or (float(now) - float(state.get("at") or 0.0)) >= float(every_s):
        state["key"], state["at"] = _key, float(now)
        return True
    return False


# ── Les appels NCBI de l'étape « texte intégral » ────────────────────────────────
# Ils partaient par un `requests.get` à eux, sans le throttle partagé, sans la clé d'API
# et sans le passage en POST, pendant que cinq fils les lançaient en parallèle : au-delà
# des 3 requêtes par seconde que NCBI accepte sans clé, des 429, et des textes intégraux
# PMC perdus. Ils passent désormais par `sources._ncbi_get`, comme l'esearch du populate.
_NCBI_EUTILS_FT = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
_PMC_IDCONV_URL = "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/"


def _ft_ncbi_get(url: str, params: dict, timeout: int = 20, use_key: bool = True):
    """Un appel NCBI de l'étape texte intégral, par le helper throttlé ; None sur échec
    (le contrat de `_ft_get`, que ces appels empruntaient)."""
    try:
        if use_key:
            return _ncbi_get(url, params, timeout=timeout)
        return _ncbi_get(url, params, timeout=timeout, use_key=False)
    except Exception as _e:                                  # noqa: BLE001
        logger.debug(f"_ft_ncbi_get {url}: {_e}")
        return None


def _ft_resolve_pmcid(ext_id: str, pmid_val, doi_val: str, email: str,
                      fails: list | None = None) -> str | None:
    """Le PMCID d'un document : lu dans son identifiant externe, sinon demandé à NCBI
    (esummary par PMID, puis le convertisseur d'identifiants PMC par DOI). Un PMCID resté
    introuvable parce que NCBI n'a pas répondu le dit dans `fails` (`_ft_failure`) : PMC
    n'a alors pas été demandé, et l'article n'est pas « sans accès ouvert »."""
    _unanswered: list[str] = []
    if ext_id and "PMC" in ext_id.upper():
        _m = re.search(r"(\d{5,10})", ext_id)
        if _m:
            return f"PMC{_m.group(1)}"
    if ext_id and re.match(r"^PMC\d+$", ext_id.upper()):
        return ext_id.upper()
    _cand = None
    if ext_id and ext_id.isdigit():
        _cand = ext_id
    elif pmid_val:
        _cand = str(pmid_val).replace("PMID:", "").strip()
    if _cand:
        _r2 = _ft_ncbi_get(f"{_NCBI_EUTILS_FT}/esummary.fcgi",
                           {"db": "pubmed", "id": _cand, "retmode": "json"})
        if _ft_unanswered(_r2):
            _unanswered.append(_ft_failure("ncbi_esummary", _r2))
        elif _r2.status_code == 200:
            try:
                _aids = _r2.json().get("result", {}).get(_cand, {}).get("articleids", [])
                for _aid in _aids:
                    if _aid.get("idtype") == "pmcid":
                        _pmc = _aid.get("value", "").replace("PMC", "")
                        if _pmc:
                            return f"PMC{_pmc}"
            except Exception:
                pass
    if doi_val:
        # Le convertisseur PMC n'est pas eutils : sa requête reste celle d'avant, sans la
        # clé d'eutils, mais espacée par le même verrou.
        _r3 = _ft_ncbi_get(_PMC_IDCONV_URL,
                           {"ids": doi_val, "format": "json", "tool": "literev", "email": email},
                           use_key=False)
        if _ft_unanswered(_r3):
            _unanswered.append(_ft_failure("pmc_idconv", _r3))
        elif _r3.status_code == 200:
            try:
                _recs = _r3.json().get("records", [])
                if _recs and _recs[0].get("pmcid"):
                    return _recs[0]["pmcid"]
            except Exception:
                pass
    if fails is not None:
        fails.extend(_unanswered)
    return None


def _ft_fetch_pmc_xml(pmcid: str):
    """Le texte intégral XML d'un article PMC, par efetch (db=pmc) ; None sur échec."""
    return _ft_ncbi_get(f"{_NCBI_EUTILS_FT}/efetch.fcgi",
                        {"db": "pmc", "id": pmcid.replace("PMC", ""), "rettype": "full", "retmode": "xml"},
                        timeout=30)


# ── Le texte intégral en accès ouvert d'un article ──────────────────────────────
# Il vivait dans une fermeture de `_run_user_scenario_full_pipeline` : seul le pipeline
# complet savait télécharger un texte, et sur TOUT le corpus d'un scénario (17 510
# articles pour HPAI_last, dont 1 075 pertinents), pendant que le lot « texte intégral »
# du panneau d'enrichissement ne trouvait que des LIENS. Les mêmes fonctions servent
# désormais aux deux (`download_fulltext`), sur la portée que l'appelant choisit.
_EPMC_BASE_FT = "https://www.ebi.ac.uk/europepmc/webservices/rest"
_CHUNK_SIZE_FT = 4000
_CHUNK_OVERLAP_FT = 400
#: Les articles traités en parallèle : les appels NCBI restent espacés par le verrou partagé.
FULLTEXT_WORKERS = 5


def _unpaywall_email() -> str:
    return os.getenv("UNPAYWALL_EMAIL", CONTACT_EMAIL)


def _ft_get(url, params=None, timeout=20, headers=None, *, attempts: int = 3, wait_on_429: bool = True):
    """Un appel GET de l'étape texte intégral : `attempts` tentatives (trois) ; un 429 attend
    ce que `Retry-After` demande, borné à FETCH_RETRY_AFTER_CAP_S (`retry_after_wait`), ou
    est rendu aussitôt (`wait_on_429` faux : CORE, `_core_get`) ; None quand rien n'a
    répondu."""
    import time as _time
    import requests as _requests
    for _att in range(max(1, int(attempts))):
        try:
            _r = _requests.get(url, params=params, timeout=timeout,
                               headers={"User-Agent": "LiteRev-Evidence/1.0", **(headers or {})})
            if _r.status_code == 429:
                if not wait_on_429:
                    return _r
                _time.sleep(retry_after_wait(retry_after_seconds(getattr(_r, "headers", None))))
                continue
            return _r
        except Exception as _fe:
            logger.debug(f"_ft_get {url}: attempt {_att+1} failed: {_fe}")
            _time.sleep(1)
    logger.debug(f"_ft_get {url}: all retries exhausted")
    return None


def _ft_unanswered(r) -> bool:
    """Un appel de l'étape texte intégral resté SANS réponse : rien n'a répondu (délai,
    connexion, trois 429 : `_ft_get` et `_ft_ncbi_get` rendent None), ou le service a dit
    sa panne (429, 5xx). Un 404 est une réponse : le service ne connaît pas l'article. PUR."""
    if r is None:
        return True
    _code = int(getattr(r, "status_code", 0) or 0)
    return _code == 429 or _code >= 500


def _ft_failure(service: str, r) -> str:
    """La raison d'un appel qui n'a pas rendu le texte : `<service>:no_answer` quand rien
    n'a répondu, `<service>:http_<code>` sinon. PUR."""
    return f"{service}:no_answer" if r is None else f"{service}:http_{getattr(r, 'status_code', 0)}"


#: Les raisons d'un service qui n'a pas répondu (`_ft_failure` d'un appel `_ft_unanswered`,
#: et CORE laissé de côté par son disjoncteur, `core_api:paused`).
_FT_UNANSWERED_RE = re.compile(r":(?:no_answer|paused|http_(?:429|5\d\d))$")


def fulltext_unanswered(reasons) -> list[str]:
    """Parmi les raisons d'un échec (`_fulltext_of`), celles d'un service qui n'a pas
    répondu : l'article n'est pas « sans accès ouvert », sa recherche est à refaire. PUR."""
    return [str(r) for r in (reasons or []) if _FT_UNANSWERED_RE.search(str(r))]


def _parse_pmc_xml_ft(xml_str):
    import xml.etree.ElementTree as _ET_ft
    _skip = {"ref-list", "ack", "fn-group", "glossary", "app-group", "notes", "bio", "author-notes"}
    try:
        _root = _ET_ft.fromstring(xml_str)
    except _ET_ft.ParseError:
        xml_str = re.sub(r"&(?!amp;|lt;|gt;|apos;|quot;)", "&amp;", xml_str)
        try:
            _root = _ET_ft.fromstring(xml_str)
        except Exception:
            return None
    _parts = []

    def _walk(n):
        _tag = n.tag.split("}")[-1] if "}" in n.tag else n.tag
        if _tag in _skip:
            return
        if n.text and n.text.strip():
            _parts.append(n.text.strip())
        for _ch in n:
            _walk(_ch)
        if n.tail and n.tail.strip():
            _parts.append(n.tail.strip())
    _walk(_root)
    _txt = re.sub(r"\s+", " ", " ".join(_parts)).strip()
    return _txt if len(_txt) > 50 else None


#: Bornes de lecture d'un lien de texte intégral : au-delà, le lien est abandonné sans être
#: lu. Un lien d'accès ouvert mène parfois à une page sans fin, une archive ou une vidéo ;
#: lu en entier en mémoire (`.text`), par cinq fils à la fois, il a fait tuer l'API par le
#: noyau (7,5 Go, le 28 octobre 2026). Un PDF va dans un fichier temporaire, jamais en
#: mémoire, et s'arrête à sa borne (50 Mo) ; une page se lit par morceaux jusqu'à la sienne.
FULLTEXT_PDF_MAX_BYTES = int(os.getenv("FULLTEXT_PDF_MAX_BYTES", "0") or 0) or 50 * 1024 * 1024
FULLTEXT_PAGE_MAX_BYTES = int(os.getenv("FULLTEXT_PAGE_MAX_BYTES", "0") or 0) or 4 * 1024 * 1024
#: Un lien de texte intégral se suit en http(s) seulement : un `ftp://` ou un `file://`
#: porté par une notice n'est pas ouvert.
_FULLTEXT_URL_RE = re.compile(r"^https?://", re.I)
#: Les types de contenu qu'un corps NON PDF peut porter pour être lu comme une page
#: d'article : HTML ou XML. Une vidéo, une archive, une image ou du texte brut : rien n'en
#: est lu. Tout corps non PDF était pris pour une page et rangé comme texte intégral, une
#: page d'accueil comprise (audit A1-04).
_PAGE_CONTENT_TYPES = ("text/html", "application/xhtml+xml", "text/xml", "application/xml")
#: Ce qu'une page doit contenir pour être prise pour l'ARTICLE, et non pour sa page
#: d'accueil (titre, résumé structuré, bouton d'accès) : au moins ARTICLE_TEXT_MIN_CHARS
#: caractères, et au moins ARTICLE_SECTION_MARKERS_MIN sections d'un article nommées dans
#: le texte, dont les références.
ARTICLE_TEXT_MIN_CHARS = 6000
ARTICLE_SECTION_MARKERS_MIN = 3
_ARTICLE_SECTION_RE = re.compile(
    r"\b(introduction|background|m[ée]thod(?:s|es|ology)?|r[ée]sult(?:s|ats)?|discussion|"
    r"conclusions?|r[ée]f[ée]rences)\b", re.I)


def _announced_over(response, max_bytes: int) -> bool:
    """Vrai quand l'en-tête Content-Length annonce plus que la borne : rien n'est lu."""
    _cl = str(response.headers.get("content-length") or "").strip()
    return _cl.isdigit() and int(_cl) > max_bytes


def _read_bounded(response, max_bytes: int, first: bytes = b"", chunks=None) -> bytes | None:
    """Le corps d'une réponse, lu par morceaux ; None dès qu'il dépasse `max_bytes`.
    `first` et `chunks` : un premier morceau déjà lu (pour reconnaître le type du corps)
    et la suite du flux."""
    if _announced_over(response, max_bytes):
        return None
    _buf = bytearray(first or b"")
    if len(_buf) > max_bytes:
        return None
    for _chunk in (chunks if chunks is not None else response.iter_content(chunk_size=65536)):
        _buf.extend(_chunk)
        if len(_buf) > max_bytes:
            return None
    return bytes(_buf)


def content_kind(content_type, head: bytes) -> str:
    """Ce qu'un corps est : `pdf`, `page` (HTML ou XML) ou `other` (rien n'en est lu).

    Le type annoncé ne suffit pas : un PDF servi en `application/octet-stream` se reconnaît
    à ses premiers octets (`%PDF-`), et une page servie en HTML n'est pas un PDF parce que
    son adresse finit en `.pdf`. PUR/testable."""
    _ct = str(content_type or "").split(";")[0].strip().lower()
    _head = bytes(head or b"")[:1024].lstrip()
    if _head.startswith(b"%PDF-"):
        return "pdf"
    if "pdf" in _ct:
        return "pdf"                 # annoncé PDF : pdftotext tranche
    if _ct in _PAGE_CONTENT_TYPES or _ct.endswith("+xml"):
        return "page"
    if not _ct and _head.startswith(b"<"):
        return "page"
    return "other"


def page_text(body: bytes, encoding: str | None = None) -> str:
    """Le texte d'une page HTML ou XML : scripts, styles et balises retirés, entités
    décodées, espaces repliés, nettoyé pour la base."""
    import html as _html
    _src = (body or b"").decode(encoding or "utf-8", errors="replace")
    _src = re.sub(r"(?is)<(script|style|noscript)\b[^>]*>.*?</\1\s*>", " ", _src)
    _txt = _html.unescape(re.sub(r"<[^>]+>", " ", _src))
    return sanitize_db_text(re.sub(r"\s+", " ", _txt)).strip()


def looks_like_article_text(txt: str) -> bool:
    """Une page qui se lit comme l'ARTICLE, et non comme sa page d'accueil : assez longue
    (ARTICLE_TEXT_MIN_CHARS) et nommant au moins ARTICLE_SECTION_MARKERS_MIN sections d'un
    article (introduction, méthodes, résultats, discussion, conclusion, références), les
    références comprises. Une page d'accueil porte le titre, le résumé, souvent structuré
    (Background, Methods, Results, Conclusions), et un bouton d'accès : rangée comme texte
    intégral, l'extraction la lisait comme si c'était l'article. PUR/testable."""
    _t = txt or ""
    if len(_t) < ARTICLE_TEXT_MIN_CHARS:
        return False
    _found = {m.group(1).lower().replace("é", "e").replace("è", "e")[:5]
              for m in _ARTICLE_SECTION_RE.finditer(_t)}
    return len(_found) >= ARTICLE_SECTION_MARKERS_MIN and "refer" in _found


#: Les redirections qu'un lien de texte intégral peut suivre, chacune vérifiée.
FULLTEXT_MAX_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _address_is_public(addr) -> bool:
    """Une adresse joignable depuis Internet : ni privée, ni de bouclage, ni lien-local
    (169.254.x, dont l'adresse des métadonnées d'un nuage), ni réservée, ni multicast."""
    _mapped = getattr(addr, "ipv4_mapped", None)
    if _mapped is not None:
        addr = _mapped
    return bool(addr.is_global) and not addr.is_multicast


def fulltext_url_refused(url) -> bool:
    """Vrai pour un lien que le téléchargement du texte intégral ne suit pas : hors http(s),
    ou dont l'hôte est, ou se résout en, une adresse qui n'est pas publique
    (`_address_is_public`). Les liens viennent de métadonnées de tiers (Unpaywall, Semantic
    Scholar, OpenAlex) et de leurs redirections : sans cela, une redirection vers
    127.0.0.1 ou 169.254.169.254 faisait parler le serveur à son propre réseau. Un hôte
    qui ne se résout pas n'est pas refusé ici : la connexion échoue de toute façon."""
    import ipaddress as _ipaddress
    import socket as _socket
    from urllib.parse import urlsplit as _urlsplit
    _s = str(url or "")
    if not _FULLTEXT_URL_RE.match(_s):
        return True
    try:
        _parts = _urlsplit(_s)
        _host = _parts.hostname
        _port = _parts.port or (443 if _parts.scheme.lower() == "https" else 80)
    except ValueError:
        return True
    if not _host:
        return True
    try:
        _addrs = [_ipaddress.ip_address(_host)]
    except ValueError:
        try:
            _infos = _socket.getaddrinfo(_host, _port, proto=_socket.IPPROTO_TCP)
        except (OSError, UnicodeError):
            return False
        _addrs = []
        for _info in _infos:
            try:
                _addrs.append(_ipaddress.ip_address(str(_info[4][0]).split("%")[0]))
            except ValueError:
                return True
    return not _addrs or not all(_address_is_public(_a) for _a in _addrs)


def _get_public_ft(url, **kwargs):
    """La réponse (en flux) d'un lien de texte intégral, ou None : chaque saut de
    redirection est suivi à la main et vérifié (`fulltext_url_refused`), au plus
    FULLTEXT_MAX_REDIRECTS fois. Une redirection sans fin rend None, comme un refus."""
    import requests as _requests
    from urllib.parse import urljoin as _urljoin
    _url = url
    for _hop in range(FULLTEXT_MAX_REDIRECTS + 1):
        if fulltext_url_refused(_url):
            logger.info(redact_keys(f"_extract_pdf_text_ft: {_url} not followed (not a public address)"))
            return None
        _r = _requests.get(_url, allow_redirects=False, **kwargs)
        _loc = (_r.headers.get("location") or _r.headers.get("Location")
                if _r.status_code in _REDIRECT_STATUSES else None)
        if not _loc:
            return _r
        _r.close()
        _url = _urljoin(_url, _loc)
    return None


def _extract_pdf_text_ft(pdf_url, fails: list | None = None, service: str = "pdf"):
    """Le texte d'un lien de texte intégral, ou None : un PDF (annoncé tel, ou reconnu à
    ses premiers octets) lu par pdftotext depuis un fichier temporaire borné ; une page
    HTML ou XML lue par morceaux jusqu'à sa borne, gardée si elle se lit comme l'article ;
    rien d'autre, et rien hors http(s).

    Un hôte qui n'a pas répondu (délai, connexion refusée ou coupée en cours de lecture,
    429, 5xx) le dit dans `fails` (`_ft_failure(service, …)`, que `fulltext_unanswered`
    reconnaît) : le texte n'est pas illisible, il n'a pas été lu (`_link_text_ft`)."""
    import itertools as _itertools
    import subprocess as _subprocess
    import tempfile as _tempfile
    import requests as _requests
    if not _FULLTEXT_URL_RE.match(str(pdf_url or "")):
        return None
    _tmp = None
    try:
        # 60 s pour le téléchargement, 120 s pour pdftotext : à 30 s chacun, les
        # gros PDF (suppléments, rapports) perdaient leur texte.
        # Chaque saut vérifié : aucune adresse privée, de bouclage ou lien-local
        # (`_get_public_ft`).
        _resp = _get_public_ft(pdf_url, timeout=60, stream=True,
                               headers={"User-Agent": "LiteRev-Evidence/1.0"})
        if _resp is None:
            return None
        with _resp as _r:
            if _r.status_code != 200:
                if fails is not None and _ft_unanswered(_r):
                    fails.append(_ft_failure(service, _r))
                return None
            # Plus que la plus grande des bornes annoncé : rien n'est lu, quel que soit le type.
            if _announced_over(_r, max(FULLTEXT_PDF_MAX_BYTES, FULLTEXT_PAGE_MAX_BYTES)):
                return None
            _chunks = _r.iter_content(chunk_size=65536)
            _first = next(_chunks, b"") or b""
            _kind = content_kind(_r.headers.get("content-type", ""), _first)
            if _kind == "page":
                # Une page, pas un PDF : lue par morceaux jusqu'à sa borne, jamais d'un bloc,
                # et gardée seulement si elle se lit comme l'article.
                _body = _read_bounded(_r, FULLTEXT_PAGE_MAX_BYTES, first=_first, chunks=_chunks)
                if _body is None:
                    return None
                _txt = page_text(_body, _r.encoding or "utf-8")
                return _txt if looks_like_article_text(_txt) else None
            if _kind != "pdf":
                return None
            if _announced_over(_r, FULLTEXT_PDF_MAX_BYTES):
                return None
            _written = 0
            with _tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as _f:
                _tmp = _f.name
                for _chunk in _itertools.chain([_first], _chunks):
                    _written += len(_chunk)
                    if _written > FULLTEXT_PDF_MAX_BYTES:
                        return None                      # trop gros : abandonné, fichier effacé
                    _f.write(_chunk)
        _res = _subprocess.run(["pdftotext", "-layout", _tmp, "-"],
                               capture_output=True, text=True, timeout=120)
        if _res.returncode == 0 and _res.stdout.strip():
            # pdftotext émet des NUL sur certains PDF mal formés ; sans ce
            # nettoyage l'INSERT du chunk échoue et l'article perd son texte.
            _txt = sanitize_db_text(re.sub(r"\s+", " ", _res.stdout)).strip()
            return _txt if len(_txt) > 500 else None
    except (_requests.ConnectionError, _requests.Timeout, _requests.exceptions.ChunkedEncodingError) as _ne:
        # Rien n'a répondu, ou la connexion s'est coupée : un passage de l'hôte, non un
        # texte illisible. Une redirection sans fin ou un pdftotext qui échoue restent
        # « vides » (ci-dessous) : l'hôte a répondu.
        logger.debug(redact_keys(f"_extract_pdf_text_ft {pdf_url}: {_ne}"))
        if fails is not None:
            fails.append(_ft_failure(service, None))
    except Exception:
        pass
    finally:
        if _tmp:
            try:
                os.unlink(_tmp)
            except OSError:
                pass
    return None


def _link_text_ft(url, source: str) -> tuple[str | None, str | None]:
    """Le texte du lien qu'une source de `_fulltext_of` désigne, ou la raison de l'échec :
    `<source>:pdf:no_answer`, `:http_429` ou `:http_5xx` quand l'hôte qui sert la copie n'a
    pas répondu (`fulltext_unanswered` la reconnaît : l'article est une erreur, redemandée
    au bout de FULLTEXT_ERROR_RETRY_S), `<source>:pdf_empty` quand il a répondu sans texte
    lisible (un 4xx, une page d'accueil, un PDF vide). Tout échec du téléchargement se
    disait `pdf_empty` : une copie en accès ouvert CONNUE, perdue au passage d'une panne de
    son hôte, rangeait l'article parmi les « sans accès ouvert » pour une semaine."""
    _why: list[str] = []
    _txt = _extract_pdf_text_ft(url, fails=_why, service=f"{source}:pdf")
    if _txt and len(_txt) > 500:
        return _txt, None
    return None, (_why[0] if _why else f"{source}:pdf_empty")


def _chunk_text_ft(text_str):
    """Découpage SÉMANTIQUE par phrases : on coupe aux frontières de phrases (et non au
    milieu d'un mot ou d'une idée), puis on fusionne en chunks d'environ _CHUNK_SIZE_FT
    caractères avec un recouvrement au niveau de la phrase."""
    text_str = re.sub(r"\s+", " ", text_str).strip()
    if not text_str:
        return []
    _sentences = re.split(r"(?<=[.!?])\s+", text_str)
    _chunks: list[str] = []
    _cur: list[str] = []
    _cur_len = 0
    for _s in _sentences:
        if _cur and _cur_len + len(_s) + 1 > _CHUNK_SIZE_FT:
            _chunks.append(" ".join(_cur).strip())
            _ov: list[str] = []
            _olen = 0
            for _p in reversed(_cur):
                if _olen + len(_p) <= _CHUNK_OVERLAP_FT:
                    _ov.insert(0, _p)
                    _olen += len(_p)
                else:
                    break
            _cur = _ov
            _cur_len = sum(len(_p) + 1 for _p in _cur)
        _cur.append(_s)
        _cur_len += len(_s) + 1
    if _cur:
        _chunks.append(" ".join(_cur).strip())
    # Phrase unique trop longue (> 1.5x la cible) : re-découpe en fenêtre mot.
    _final: list[str] = []
    _max = int(_CHUNK_SIZE_FT * 1.5)
    for _c in _chunks:
        if len(_c) <= _max:
            _final.append(_c)
            continue
        _st = 0
        while _st < len(_c):
            _en = min(_st + _CHUNK_SIZE_FT, len(_c))
            if _en < len(_c):
                _cut = _c.rfind(" ", _st, _en)
                if _cut > _st:
                    _en = _cut
            _final.append(_c[_st:_en].strip())
            _st = _en
    return [c for c in _final if len(c) > 50]


def _insert_fulltext_chunks_ft(doc_id, chunks, source_label, emb_client=None, open_access: bool | None = True):
    """Insère les chunks fulltext_section et les embedde immédiatement si possible.
    `open_access` : None pour un fichier fourni par un relecteur, qui ne dit rien de l'accès."""
    import time as _time
    with engine.begin() as _c:
        _c.execute(text(
            "DELETE FROM document_chunk WHERE document_id = :did "
            "AND chunk_type IN ('fulltext_section', 'full_text')"
        ), {"did": doc_id})
        for _i, _chunk_text in enumerate(chunks):
            _meta = json.dumps({"source": source_label, "chunk_index": _i})
            # `sanitize_db_text` est un filet de sécurité au POINT D'ÉCRITURE : l'extracteur
            # nettoie déjà, mais le texte vient de plusieurs provenances (PMC, Europe PMC,
            # PDF) et un seul NUL fait échouer toute la transaction, DELETE compris.
            _c.execute(text("""
                INSERT INTO document_chunk
                    (document_id, content, chunk_index, chunk_type, chunk_weight, metadata_json)
                VALUES (:did, :content, :idx, 'fulltext_section', 1.0, CAST(:meta AS jsonb))
            """), {"did": doc_id, "content": sanitize_db_text(_chunk_text),
                   "idx": _i, "meta": _meta})
        # L'issue du texte intégral est DÉFINITIVE dès qu'un texte est rangé, dépose d'un
        # relecteur comprise (`fulltext_settled_sql`) : l'extraction peut lire l'article.
        _c.execute(text(
            "UPDATE literature_document SET has_fulltext = true, open_access = COALESCE(:oa, open_access),"
            " fulltext_outcome = 'stored', fulltext_errors = 0, fulltext_refused_reason = NULL"
            " WHERE id = :did"
        ), {"did": doc_id, "oa": open_access})
    # Embedder les nouveaux chunks immédiatement si client OpenAI disponible
    if emb_client and chunks:
        try:
            with engine.connect() as _c2:
                _new_chunks = _c2.execute(text("""
                    SELECT id, content FROM document_chunk
                    WHERE document_id = :did AND chunk_type = 'fulltext_section'
                      AND embedding IS NULL ORDER BY chunk_index
                """), {"did": doc_id}).mappings().fetchall()
            for _bi in range(0, len(_new_chunks), 50):
                _batch = _new_chunks[_bi:_bi + 50]
                _texts = [_truncate_to_tokens(r["content"]) for r in _batch]
                _emb_resp = emb_client.embeddings.create(model=_model("embedding"), input=_texts)
                # Une transaction par LOT de vecteurs, non une par vecteur (audit A1-15) :
                # un article de cinquante morceaux faisait cinquante allers-retours, commit
                # compris, pendant que les autres fils attendaient la base.
                _rows = [{"vec": "[" + ",".join(str(x) for x in _ed.embedding) + "]",
                          "cid": _batch[_k]["id"]} for _k, _ed in enumerate(_emb_resp.data)]
                if _rows:
                    with engine.begin() as _c3:
                        _c3.execute(text(
                            "UPDATE document_chunk SET embedding = CAST(:vec AS vector) WHERE id = :cid"
                        ), _rows)
                _time.sleep(0.1)
        except Exception as _emb_e:
            logger.warning(f"Fulltext embed doc {doc_id}: {_emb_e}")
    return len(chunks)


def _note_oa_link(doc_id: int, url: str) -> None:
    """Le lien d'accès ouvert qu'Unpaywall donne, gardé même quand son PDF ne se lit pas :
    c'est ce que le lot « texte intégral » rangeait seul avant de savoir télécharger."""
    try:
        with engine.begin() as _c:
            _c.execute(text("""
                UPDATE literature_document
                SET oa_url = COALESCE(oa_url, :url), oa_url_found_at = COALESCE(oa_url_found_at, NOW()),
                    url = COALESCE(NULLIF(TRIM(COALESCE(url, '')), ''), :url)
                WHERE id = :did
            """), {"url": url, "did": doc_id})
    except Exception as _e:                                  # noqa: BLE001
        logger.debug(f"oa_url doc {doc_id}: {_e}")


#: Le lien de téléchargement de CORE, que sa notice porte en `url` : le PDF en accès ouvert.
_CORE_DOWNLOAD_RE = re.compile(r"^https?://core\.ac\.uk/download/", re.I)
#: L'API de CORE (v3), que la recherche interroge déjà avec la même clé (`CORE_API_KEY`).
_CORE_API = "https://api.core.ac.uk/v3"


# ── CORE's API does not hold the full-text step (30 November 2026) ─────────────────
# With the search's key, CORE's API answered HTTP 500 to every request (a DOI search, a work by
# its id), and 429 once its budget of 150 was spent; `_ft_get` waited out each 429 ten seconds
# at a time, three times per paper, with a 30 s timeout behind each try. The backfill of the
# full texts never looked for read about one paper a minute. CORE is now asked with a short
# timeout, one retry, no wait on a 429, and a breaker shared by the download's workers: after
# CORE_BREAKER_FAILS calls in a row without an answer, CORE is left out for
# CORE_BREAKER_PAUSE_S, then asked again once. A paper CORE could not be asked about is still
# `unanswered` (`core_api:paused`): it waits and is asked again, never read from its abstract
# on CORE's silence (the read once rule).

#: The records CORE's search pages through by `offset`, per query (its documentation: "limited
#: to 10,000 items").
CORE_OFFSET_MAX = 10_000
#: The share of CORE's budget (`X-RateLimit-Limit` for its current window) the full-text step
#: leaves to the searches: below it, CORE is left out of the full-text step until the moment
#: CORE names (`X-RateLimit-Retry-After`). A registered key has 1,000 tokens a day, a DOI
#: lookup costs one or two, and a backfill of 4,000 papers would spend the searches' day.
CORE_FULLTEXT_RESERVE = float(os.getenv("CORE_FULLTEXT_RESERVE", "0") or 0) or 0.5
#: The timeout of one call to CORE's API in the full-text step, in seconds.
CORE_FULLTEXT_TIMEOUT_S = float(os.getenv("CORE_FULLTEXT_TIMEOUT_S", "0") or 0) or 10.0
#: Calls in a row without an answer (none, a 429, a 5xx) after which CORE is left out.
CORE_BREAKER_FAILS = int(os.getenv("CORE_BREAKER_FAILS", "0") or 0) or 3
#: How long CORE is left out, in seconds; then it is asked again once.
CORE_BREAKER_PAUSE_S = float(os.getenv("CORE_BREAKER_PAUSE_S", "0") or 0) or 900.0
_core_breaker = {"fails": 0, "paused_until": 0.0}
_core_breaker_lock = threading.Lock()


def core_breaker_reset() -> None:
    with _core_breaker_lock:
        _core_breaker.update({"fails": 0, "paused_until": 0.0})


def core_paused(now: float | None = None) -> bool:
    """Is CORE left out of the full-text step at this instant?"""
    import time as _t
    with _core_breaker_lock:
        return (_t.monotonic() if now is None else now) < float(_core_breaker["paused_until"])


def core_down(now: float | None = None) -> bool:
    """Is CORE left out because it stopped answering (CORE_BREAKER_FAILS calls in a row without
    an answer), not because the full-text step leaves the rest of its budget to the searches
    (`_core_budget_note`, which pauses CORE after an answer, so with no failure counted)?"""
    with _core_breaker_lock:
        failed = int(_core_breaker["fails"]) >= CORE_BREAKER_FAILS
    return failed and core_paused(now)


def _core_note(answered: bool, now: float | None = None) -> None:
    """One call to CORE's API: an answer closes the breaker, a call without one counts, and
    CORE_BREAKER_FAILS of them in a row leave CORE out for CORE_BREAKER_PAUSE_S. After the
    pause the count stays reached: one more silence leaves it out again."""
    import time as _t
    t = _t.monotonic() if now is None else now
    with _core_breaker_lock:
        if answered:
            _core_breaker.update({"fails": 0, "paused_until": 0.0})
            return
        _core_breaker["fails"] = int(_core_breaker["fails"]) + 1
        if _core_breaker["fails"] >= CORE_BREAKER_FAILS and t >= float(_core_breaker["paused_until"]):
            _core_breaker["paused_until"] = t + CORE_BREAKER_PAUSE_S
            logger.warning(f"CORE's API did not answer {_core_breaker['fails']} calls in a row: the full-text step "
                           f"leaves it out for {int(CORE_BREAKER_PAUSE_S // 60)} min")


def core_error_text(resp) -> str:
    """What CORE said of a refused call: its status and the `message` of its JSON body, the
    key masked, at most 200 characters ("HTTP 500: Azure search failed with status code: 503.
    ..."). Pure but for the body it reads."""
    code = int(getattr(resp, "status_code", 0) or 0)
    said = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            said = str(body.get("message") or body.get("error") or "")
    except Exception:                                        # noqa: BLE001 - a body that is not JSON
        said = str(getattr(resp, "text", "") or "")
    said = " ".join(said.split())
    return redact_keys(f"HTTP {code}" + (f": {said}" if said else ""))[:200]


def core_silence_ignored(unanswered: list[str], row) -> bool:
    """Whether a paper's outcome is settled although CORE did not answer for it: only while
    CORE is left out (its breaker open, `core_paused`), only when CORE is the one service that
    did not answer, and only for a paper with a DOI that is not one of CORE's own records (a
    CORE record often has no DOI, and only CORE holds its text). CORE answered HTTP 500 to
    everything for weeks in November 2026 ("Azure search failed with status code: 503": its
    search backend out of capacity), and every paper not found elsewhere waited on it, asked
    again six hours later, and only in reviews that had run an extraction. The price: a paper
    whose only open copy is in CORE is read from its abstract.

    Never while CORE is only held back for its budget reserve (`_core_budget_note`): CORE answers,
    and the paper waits for the reserve to lift (`core_down`, not `core_paused`). Settled then,
    the papers whose only open copy is in CORE were read from their abstract for good every day
    the reserve was reached."""
    if not unanswered or not all(str(u).startswith("core_api:") for u in unanswered):
        return False
    get = row.get if hasattr(row, "get") else (lambda k, d=None: d)
    if not (get("doi") or "").strip() or str(get("external_id") or "").startswith("core:"):
        return False
    return core_down()


def _core_budget_note(resp, now: float | None = None) -> None:
    """CORE's budget as its answer states it: below CORE_FULLTEXT_RESERVE of its window, the
    full-text step leaves CORE out until the moment CORE names (or CORE_BREAKER_PAUSE_S), so
    that the searches keep the rest. Headers it does not send change nothing."""
    import time as _t
    h = {str(k).lower(): v for k, v in (getattr(resp, "headers", None) or {}).items()}
    try:
        limit, remaining = int(h.get("x-ratelimit-limit")), int(h.get("x-ratelimit-remaining"))
    except (TypeError, ValueError):
        return
    if limit <= 0 or remaining >= CORE_FULLTEXT_RESERVE * limit:
        return
    t = _t.monotonic() if now is None else now
    wait = retry_after_seconds(h)
    until = t + max(60.0, wait if wait is not None else CORE_BREAKER_PAUSE_S)
    with _core_breaker_lock:
        if until > float(_core_breaker["paused_until"]):
            _core_breaker["paused_until"] = until
            logger.info(f"CORE's budget at {remaining} of {limit}: the full-text step leaves the rest to the "
                        f"searches for {int((until - t) // 60)} min")


def _core_get(url, params=None, headers=None):
    """One call to CORE's API for the full-text step (the breaker above): `_ft_get` with a short
    timeout, one retry and no wait on a 429; its answer, or its silence, noted, and its budget
    read (`_core_budget_note`)."""
    r = _ft_get(url, params=params, timeout=CORE_FULLTEXT_TIMEOUT_S, headers=headers, attempts=2, wait_on_429=False)
    _core_note(not _ft_unanswered(r))
    if r is not None:
        _core_budget_note(r)
    return r


def _core_fulltext(ext_id: str, doi: str) -> tuple[str | None, str | None]:
    """Le texte que CORE a déjà extrait de sa copie en dépôt (`fullText`), lu par son API avec
    la clé de la recherche : par son identifiant pour une notice venue de CORE, sinon par le DOI,
    et un résultat dont le DOI diffère n'est pas pris. Rend (texte, raison d'un échec)."""
    key = (os.getenv("CORE_API_KEY") or "").strip()
    if not key:
        return None, "core_api:no_key"
    headers = {"Authorization": f"Bearer {key}"}
    cid = ext_id[5:] if ext_id.startswith("core:") else ""
    if not cid.isdigit() and not doi:
        return None, "core_api:no_identifier"
    if core_paused():
        return None, "core_api:paused"
    if cid.isdigit():
        r = _core_get(f"{_CORE_API}/works/{cid}", headers=headers)
    else:
        r = _core_get(f"{_CORE_API}/search/works", params={"q": f'doi:"{doi}"', "limit": 3}, headers=headers)
    if r is None or r.status_code != 200:
        return None, _ft_failure("core_api", r)
    try:
        body = r.json()
    except ValueError:
        return None, "core_api:not_json"
    items = [body] if cid.isdigit() else (body.get("results") or []) if isinstance(body, dict) else []
    for it in items:
        if not isinstance(it, dict) or (not cid.isdigit()
                                        and (_normalize_doi(it.get("doi") or "") or "").lower() != doi.lower()):
            continue                                             # un DOI ne distingue pas la casse
        text = str(it.get("fullText") or "").strip()
        if len(text) > 500:
            return text, None
    return None, "core_api:no_text"


def _fulltext_of(row, accept=None) -> tuple[str | None, str | None, list[str]]:
    """Le texte intégral en accès ouvert d'un article, sa provenance, et pourquoi chaque
    source a échoué : PMC (Europe PMC puis NCBI, en XML), Unpaywall, bioRxiv/medRxiv,
    Semantic Scholar, OpenAlex, puis la copie de CORE, son texte par son API ou son PDF (les
    PDF lus par pdftotext).

    `accept(texte, source)` juge CHAQUE texte rapporté, source par source : il rend la raison
    d'un refus (une page d'accueil, un mur de connexion, le résumé seul, un autre article :
    api/fulltext_check.py) ou None. Un texte refusé est noté `<source>:refused:<raison>` et la
    cascade passe à la source SUIVANTE : jugé seulement à la fin, le premier texte rapporté
    arrêtait la cascade, et une page d'accueil d'Unpaywall faisait perdre la copie que
    Semantic Scholar ou CORE tenait, pour toujours (l'issue `refused` est définitive). Sans
    `accept`, tout texte est pris (les appelants qui jugent eux-mêmes).

    Un service qui n'a pas répondu (rien, un 429, un 5xx), ou l'hôte d'une copie en accès
    ouvert qu'une source désigne (`_link_text_ft`), est nommé par `_ft_failure`
    (`:no_answer`, `:http_429`, `:http_5xx`, que `fulltext_unanswered` reconnaît) : sans
    texte, l'article est alors une ERREUR à redemander, non un article sans accès ouvert.
    Ces pannes se perdaient : une réponse 4xx ou 5xx de `requests` est fausse en booléen, et
    l'absence de réponse n'était pas toujours dite."""
    _ext_id = row["external_id"] or ""
    _doi = _normalize_doi(row["doi"] or "") or ""
    _pmid = row["pmid"] or ""
    _fulltext = None
    _source_used = None
    _fail: list[str] = []
    _email = _unpaywall_email()

    def _keep(txt, src) -> bool:
        """Ce texte de cette source est-il pris ? Un refus est noté, et la cascade continue."""
        if accept is None:
            return True
        why = accept(txt, src)
        if why:
            _fail.append(f"{src}:refused:{why}")
            return False
        return True

    # Source 1 : PMC (les appels NCBI par le helper throttlé, cf. _ft_ncbi_get)
    _pmcid = _ft_resolve_pmcid(_ext_id, _pmid, _doi, _email, fails=_fail)
    if _pmcid:
        _r_pmc = _ft_get(f"{_EPMC_BASE_FT}/{_pmcid}/fullTextXML", timeout=30)
        if _r_pmc is not None and _r_pmc.status_code == 200 and _r_pmc.text.strip().startswith("<"):
            _fulltext = _parse_pmc_xml_ft(_r_pmc.text)
            if _fulltext and len(_fulltext) > 500:
                if _keep(_fulltext, f"europepmc:{_pmcid}"):
                    _source_used = f"europepmc:{_pmcid}"
                else:
                    _fulltext = None
            else:
                _fulltext = None
                _fail.append(f"europepmc:{_pmcid}:xml_parse_empty")
        else:
            _fail.append(_ft_failure(f"europepmc:{_pmcid}", _r_pmc))
        if not _fulltext:
            _r_ncbi = _ft_fetch_pmc_xml(_pmcid)
            if _r_ncbi is not None and _r_ncbi.status_code == 200 and _r_ncbi.text.strip().startswith("<"):
                _fulltext = _parse_pmc_xml_ft(_r_ncbi.text)
                if _fulltext and len(_fulltext) > 500:
                    if _keep(_fulltext, f"pmc:{_pmcid}"):
                        _source_used = f"pmc:{_pmcid}"
                    else:
                        _fulltext = None
                else:
                    _fulltext = None
                    _fail.append(f"pmc:{_pmcid}:xml_parse_empty")
            else:
                _fail.append(_ft_failure(f"pmc:{_pmcid}", _r_ncbi))
    else:
        _fail.append("pmcid:not_resolved")

    # Source 2 : Unpaywall
    if not _fulltext and _doi and _doi.startswith("10."):
        _r_uw = _ft_get(f"https://api.unpaywall.org/v2/{_doi}", params={"email": _email})
        if _r_uw is not None and _r_uw.status_code == 200:
            try:
                _uw_data = _r_uw.json()
                _best = _uw_data.get("best_oa_location") or {}
                _pdf_url = _best.get("url_for_pdf") or _best.get("url")
                if not _pdf_url:
                    for _loc in _uw_data.get("oa_locations", []):
                        if _loc.get("url_for_pdf"):
                            _pdf_url = _loc["url_for_pdf"]
                            break
                if _pdf_url:
                    _note_oa_link(row["id"], _pdf_url)
                    _fulltext, _why = _link_text_ft(_pdf_url, "unpaywall")
                    if not _fulltext:
                        _fail.append(_why)
                    elif _keep(_fulltext, "unpaywall"):
                        _source_used = "unpaywall"
                    else:
                        _fulltext = None
                else:
                    _fail.append(f"unpaywall:not_oa(is_oa={_uw_data.get('is_oa')})")
            except Exception as _uw_e:
                _fail.append(f"unpaywall:parse_error:{_uw_e}")
        else:
            _fail.append(_ft_failure("unpaywall", _r_uw))
    elif not _doi:
        _fail.append("unpaywall:skipped_no_doi")

    # Source 3 : bioRxiv/medRxiv
    if not _fulltext and _doi and _doi.startswith("10.1101/"):
        for _srv in ["biorxiv", "medrxiv"]:
            _r_bx = _ft_get(f"https://api.biorxiv.org/details/{_srv}/{_doi}/na/json")
            if _ft_unanswered(_r_bx):
                _fail.append(_ft_failure(_srv, _r_bx))
            elif _r_bx.status_code == 200:
                try:
                    _coll = _r_bx.json().get("collection", [])
                    if _coll:
                        _fulltext, _why = _link_text_ft(f"https://www.{_srv}.org/content/{_doi}.full.pdf", _srv)
                        if _fulltext and _keep(_fulltext, _srv):
                            _source_used = _srv
                            break
                        if not _fulltext:
                            _fail.append(_why)
                        _fulltext = None
                    else:
                        _fail.append(f"{_srv}:not_found")
                except Exception as _bx_e:
                    _fail.append(f"{_srv}:parse_error:{_bx_e}")

    # Source 4 : Semantic Scholar
    if not _fulltext:
        # Une notice venue de Semantic Scholar sans DOI ni PMID se cherche par son propre
        # identifiant (`s2:<paperId>`), que l'API lit tel quel.
        _ss_id = (f"DOI:{_doi}" if _doi else f"PMID:{_pmid}" if _pmid
                  else f"PMCID:{_ext_id}" if _ext_id and _ext_id.upper().startswith("PMC")
                  else _ext_id[3:] if _ext_id.startswith("s2:") and len(_ext_id) > 3 else None)
        if _ss_id:
            # La clé de Semantic Scholar quand le serveur en a une, comme la recherche :
            # sans elle, l'appel puise dans le quota anonyme, souvent épuisé (429). Avec
            # elle, l'appel attend son tour (une requête par seconde pour tout le serveur).
            _r_ss = _ft_get(f"https://api.semanticscholar.org/graph/v1/paper/{_ss_id}",
                            params={"fields": "openAccessPdf,abstract"},
                            headers=s2_headers_paced() or None)
            if _r_ss is not None and _r_ss.status_code == 200:
                try:
                    _oa_pdf = _r_ss.json().get("openAccessPdf")
                    if _oa_pdf and _oa_pdf.get("url"):
                        _fulltext, _why = _link_text_ft(_oa_pdf["url"], "semanticscholar")
                        if not _fulltext:
                            _fail.append(_why)
                        elif _keep(_fulltext, "semanticscholar"):
                            _source_used = "semanticscholar"
                        else:
                            _fulltext = None
                    else:
                        _fail.append("semanticscholar:no_oa_pdf")
                except Exception as _ss_e:
                    _fail.append(f"semanticscholar:parse_error:{_ss_e}")
            else:
                _fail.append(_ft_failure("semanticscholar", _r_ss))
        else:
            _fail.append("semanticscholar:no_identifier")

    # Source 5 : OpenAlex
    if not _fulltext and (_ext_id.startswith("W") or _doi):
        _oa_work_url = (f"https://api.openalex.org/works/{_ext_id}" if _ext_id.startswith("W")
                        else f"https://api.openalex.org/works/doi:{_doi}")
        _r_oa = _ft_get(_oa_work_url, params=openalex_params({"select": "open_access"}))
        if _r_oa is not None and _r_oa.status_code == 200:
            try:
                _oa_info = _r_oa.json().get("open_access", {})
                _oa_url = _oa_info.get("oa_url")
                if _oa_url:
                    _fulltext, _why = _link_text_ft(_oa_url, "openalex")
                    if not _fulltext:
                        _fail.append(_why)
                    elif _keep(_fulltext, "openalex_oa"):
                        _source_used = "openalex_oa"
                    else:
                        _fulltext = None
                else:
                    _fail.append(f"openalex:not_oa(is_oa={_oa_info.get('is_oa')})")
            except Exception as _oa_e:
                _fail.append(f"openalex:parse_error:{_oa_e}")
        else:
            _fail.append(_ft_failure("openalex", _r_oa))

    # Source 6 : la copie que CORE a moissonnée. CORE agrège des dépôts en accès ouvert, et son
    # API rend le texte qu'il en a déjà extrait : par son identifiant pour une notice venue de
    # CORE (elles n'ont souvent ni DOI ni PMID : 41 des 536 articles pertinents sans texte de
    # HPAI_last, le 12 octobre 2026), par le DOI pour les autres. Son lien de téléchargement,
    # le PDF lui-même, ne se lisait pas depuis le serveur (1 sur 41) : il reste le dernier recours.
    if not _fulltext and (_ext_id.startswith("core:") or _doi):
        _core_text, _core_why = _core_fulltext(_ext_id, _doi)
        if _core_text:
            if _keep(_core_text, "core"):
                _fulltext, _source_used = _core_text, "core"
        elif _core_why != "core_api:no_key":
            _fail.append(_core_why)
    _own_url = str((row.get("url") if hasattr(row, "get") else None) or "")
    if not _fulltext and _CORE_DOWNLOAD_RE.match(_own_url):
        _fulltext, _why = _link_text_ft(_own_url, "core")
        if not _fulltext:
            _fail.append(_why)
        elif _keep(_fulltext, "core"):
            _source_used = "core"
        else:
            _fulltext = None
    return (_fulltext if _source_used else None), _source_used, _fail


#: Un article dont le texte a été cherché n'est pas recherché de nouveau avant ce délai,
#: texte trouvé ou non : jusqu'à sept services étaient interrogés pour lui à CHAQUE passage
#: de l'étape ou du lot, sans marque de tentative ni borne de temps (audit A1-09). La date
#: de la tentative est `fulltext_checked_at`, posée à CHAQUE essai, erreurs comprises
#: (`_stamp_fulltext_check`). `fulltext_todo_sql` la lit, pour le lot et pour son « à
#: faire », `download_fulltext` aussi, et le panneau de complétude la lira (WP-13).
FULLTEXT_RECHECK_AFTER_S = int(os.getenv("FULLTEXT_RECHECK_AFTER_S", "0") or 0) or 7 * 24 * 3600
#: Une ERREUR (un service sans réponse, le serveur en panne) revient plus tôt : au bout de
#: ce délai, non d'une semaine. Datée comme le reste, une panne d'un après-midi écartait
#: une semaine les articles en vol (audit A5-26) ; non datée, elle était redemandée à
#: chaque passage, pour toujours : un jour de budget OpenAlex épuisé (429 jusqu'à minuit
#: UTC), chaque étape et chaque relance redemandaient aux six services, attentes de 429
#: comprises, tous les articles sans texte, et une erreur déterministe ne s'arrêtait
#: jamais. Borné par FULLTEXT_RECHECK_AFTER_S.
FULLTEXT_ERROR_RETRY_S = int(os.getenv("FULLTEXT_ERROR_RETRY_S", "0") or 0) or 6 * 3600
#: Les raisons d'un échec qui veulent dire « aucun texte lisible en accès ouvert », par
#: opposition à une erreur d'un service ou du serveur, qu'un prochain passage peut lever.
#: `refused` : un texte rapporté qui n'était pas l'article (une page d'accueil, un mur de
#: connexion, le résumé seul, un autre article), refusé avant d'être rangé
#: (api/fulltext_check.py) ; une issue définitive, comme l'absence de texte.
FULLTEXT_NOT_FOUND_REASONS = ("not_found", "0_chunks", "refused")
#: La raison d'un article sans texte dont un service n'a pas répondu (`fulltext_unanswered`).
FULLTEXT_UNANSWERED = "unanswered"


def fulltext_recently_checked_sql(doc: str = "ld") -> str:
    """Vrai pour un article dont le texte a été cherché il y a moins de
    FULLTEXT_RECHECK_AFTER_S secondes, texte trouvé ou non (moins de
    FULLTEXT_ERROR_RETRY_S pour une erreur, cf. `_stamp_fulltext_check`)."""
    return (f"{doc}.fulltext_checked_at IS NOT NULL AND {doc}.fulltext_checked_at > "
            f"NOW() - make_interval(secs => {int(FULLTEXT_RECHECK_AFTER_S)})")


def fulltext_error_backdate_s() -> int:
    """De combien la date d'une erreur est reculée pour qu'elle revienne au bout de
    FULLTEXT_ERROR_RETRY_S, et non de FULLTEXT_RECHECK_AFTER_S : leur écart, jamais
    négatif. PUR."""
    return max(0, int(FULLTEXT_RECHECK_AFTER_S) - int(FULLTEXT_ERROR_RETRY_S))


def fulltext_error_spacing_s() -> int:
    """La borne, sur `fulltext_checked_at` (reculée pour une erreur), en deçà de laquelle une
    erreur précédente est trop récente pour qu'une nouvelle compte : sa vraie date est
    `fulltext_checked_at + fulltext_error_backdate_s()`, et il lui faut FULLTEXT_ERROR_RETRY_S.
    PUR."""
    return int(fulltext_error_backdate_s()) + int(FULLTEXT_ERROR_RETRY_S)


#: Les issues d'une tentative de texte intégral (`fulltext_outcome`) : un texte rangé, aucun
#: texte lisible en accès ouvert, une erreur d'un service ou du serveur, une page refusée
#: parce qu'elle n'était pas l'article (api/fulltext_check.py).
FULLTEXT_OUTCOMES = ("stored", "not_found", "error", "refused")


def _stamp_fulltext_check(doc_id, error: bool = False, outcome: str | None = None,
                          refused_reason: str | None = None) -> None:
    """La date de cette tentative, texte trouvé ou non, et son issue (`fulltext_outcome`,
    FULLTEXT_OUTCOMES ; `error` par défaut pour une erreur). Une erreur est datée aussi, mais
    reculée de `fulltext_error_backdate_s()` : le délai de FULLTEXT_RECHECK_AFTER_S, que
    `fulltext_recently_checked_sql` mesure depuis cette date, s'achève alors au bout de
    FULLTEXT_ERROR_RETRY_S. Une seule colonne, un seul prédicat : le lot, son « à faire »
    et le panneau de complétude la lisent sans savoir s'il s'agissait d'une erreur.

    L'issue, elle, dit si elle est DÉFINITIVE (`fulltext_settled_sql`) : les erreurs sont
    comptées d'affilée (`fulltext_errors`, remis à zéro par toute autre issue), et
    l'extraction attend, pour lire l'article une seule fois, qu'un texte soit rangé, qu'il
    n'y en ait aucun, qu'une page ait été refusée, ou que FULLTEXT_SETTLE_ERRORS erreurs se
    soient suivies.

    Une erreur n'est COMPTÉE que si la précédente a au moins FULLTEXT_ERROR_RETRY_S
    (`fulltext_error_spacing_s`) : redemandée aussitôt, elle se heurte à la même panne (le
    budget OpenAlex épuisé jusqu'à minuit UTC, le 429 d'un service), et deux erreurs à
    quelques secondes d'écart tranchaient l'article dans la même étape du pipeline. Il était
    alors lu depuis son résumé, et son texte, trouvé le lendemain, ne se relisait plus que sur
    un clic payant. La date de l'erreur précédente se lit sur `fulltext_checked_at`, reculée
    de `fulltext_error_backdate_s()` comme toute erreur ; une erreur non comptée ne la
    déplace pas : le délai court depuis la première erreur de la série, et la relance de fond
    la reprend à son terme (`follow_up_fulltext_errors`), quels que soient les essais faits
    entre-temps."""
    _back = fulltext_error_backdate_s() if error else 0
    _out = outcome or ("error" if error else None)
    if _out is not None and _out not in FULLTEXT_OUTCOMES:
        _out = "error"
    # La même panne, redemandée trop tôt : ni comptée, ni datée de nouveau.
    _too_soon = ("CAST(:out AS TEXT) = 'error' AND fulltext_outcome = 'error'"
                 " AND COALESCE(fulltext_errors, 0) > 0 AND fulltext_checked_at IS NOT NULL"
                 " AND fulltext_checked_at > NOW() - make_interval(secs => CAST(:spacing AS double precision))")
    try:
        with engine.begin() as _c:
            _c.execute(text(
                "UPDATE literature_document "
                f"SET fulltext_checked_at = CASE WHEN {_too_soon} THEN fulltext_checked_at"
                "   ELSE NOW() - make_interval(secs => CAST(:back AS double precision)) END,"
                " fulltext_outcome = COALESCE(CAST(:out AS TEXT), fulltext_outcome),"
                " fulltext_errors = CASE WHEN CAST(:out AS TEXT) IS NULL THEN fulltext_errors"
                f"   WHEN {_too_soon} THEN fulltext_errors"
                "   WHEN CAST(:out AS TEXT) = 'error' THEN COALESCE(fulltext_errors, 0) + 1 ELSE 0 END,"
                " fulltext_refused_reason = CASE WHEN CAST(:out AS TEXT) IS NULL THEN fulltext_refused_reason"
                "   WHEN CAST(:out AS TEXT) = 'refused' THEN CAST(:why AS TEXT) ELSE NULL END"
                " WHERE id = :did"),
                {"did": int(doc_id), "back": int(_back), "out": _out, "spacing": fulltext_error_spacing_s(),
                 "why": (refused_reason or None) if _out == "refused" else None})
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.debug(f"fulltext_checked_at doc {doc_id}: {_e}")


def _recently_checked_ids(ids) -> set[int]:
    """Parmi ces articles, ceux dont le texte a été cherché il y a moins de
    FULLTEXT_RECHECK_AFTER_S : `download_fulltext` ne les redemande pas."""
    _ids = sorted({int(i) for i in (ids or []) if i is not None})
    if not _ids:
        return set()
    try:
        with engine.connect() as _c:
            return {int(x) for x in _c.execute(text(
                "SELECT ld.id FROM literature_document ld WHERE ld.id = ANY(CAST(:ids AS bigint[])) "
                f"AND {fulltext_recently_checked_sql('ld')}"), {"ids": _ids}).scalars().all()}
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.debug(f"_recently_checked_ids: {_e}")
        return set()


def _refusal_of(row, fulltext: str, source: str) -> tuple[str | None, dict]:
    """(raison, signaux) quand le texte rapporté n'est pas l'article (une page d'accueil, un
    mur de connexion, le résumé seul, un autre article : api/fulltext_check.py), (None, …)
    sinon. Le titre et le résumé sont ceux de la ligne, lus en base quand elle ne les porte
    pas. Une vérification qui échoue ne refuse rien."""
    from .fulltext_check import fulltext_verdict           # lazy: un module pur, chargé à la demande
    try:
        _get = row.get if hasattr(row, "get") else (lambda k, d=None: d)
        title, abstract = _get("title"), _get("abstract")
        if title is None and abstract is None:
            with engine.connect() as _c:
                _r = _c.execute(text("SELECT title, abstract FROM literature_document WHERE id = :d"),
                                {"d": int(row["id"])}).first()
            title, abstract = (_r[0], _r[1]) if _r else (None, None)
        ok, why, signals = fulltext_verdict(fulltext, title, abstract, source)
        if ok and signals.get("unconfirmed"):
            # Gardé : il se lit comme un article (sections, références, longueur), mais ni son
            # titre ni son résumé n'y sont. La même étude dans une autre langue ou une autre
            # version que la notice, le plus souvent ; un refus serait définitif.
            logger.info(f"Fulltext doc {row['id']}: {source} kept unconfirmed, neither title nor "
                        f"abstract found ({signals})")
        return (None if ok else why), signals
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.debug(f"fulltext verdict doc {row['id']}: {_e}")
        return None, {}


def _fetch_and_store_fulltext(row, emb_client=None) -> tuple[bool, str | None]:
    """Un article : son texte téléchargé, découpé et rangé ; (succès, raison d'un échec :
    `not_found` ou `0_chunks` quand aucun texte lisible n'est en accès ouvert, `refused`
    quand le texte rapporté n'était pas l'article (`_refusal_of`, la raison écrite dans
    `fulltext_refused_reason`), `unanswered` quand un service n'a pas répondu, le message de
    l'erreur sinon). Chaque issue est écrite (`fulltext_outcome`) : l'extraction lit
    l'article une fois, quand elle est définitive.

    Chaque tentative est datée (`fulltext_checked_at`), erreurs comprises. Une erreur est
    comptée comme telle et revient au bout de FULLTEXT_ERROR_RETRY_S, non d'une semaine :
    datée comme le reste, une panne d'un après-midi rangeait les articles en vol parmi les
    « sans accès ouvert » et les écartait une semaine (audit A5-26) ; non datée, elle était
    redemandée à chaque passage, sans borne (audit A1-09).

    Le texte de CHAQUE source est jugé à son arrivée (`_fulltext_of(row, accept=…)`) : un
    refus fait passer à la source suivante. L'issue n'est `refused` que si aucune source n'a
    rendu un texte pris et qu'au moins une a été refusée ; un service resté sans réponse
    l'emporte alors (`error`, redemandé) : il tenait peut-être l'article."""
    _refused = None
    _refusals: list[str] = []
    _taken: dict[str, Any] = {"text": None}

    def _accept(txt, src):
        why, signals = _refusal_of(row, txt, src)
        if why:
            # Pas l'article : rien n'est rangé, l'extraction ne paiera pas le prix d'un texte
            # intégral pour une page d'accueil, et la source suivante est essayée.
            _refusals.append(why)
            logger.info(f"Fulltext doc {row['id']}: {src} refused, {why} ({signals})")
        else:
            _taken["text"] = txt
        return why
    try:
        _fulltext, _source_used, _fail = _fulltext_of(row, accept=_accept)
        if _fulltext and _source_used:
            # Jugé dans la cascade, ou ici quand `_fulltext_of` ne l'a pas fait (un appelant
            # qui la remplace) : aucun texte n'est rangé sans verdict.
            _refused = None if _fulltext is _taken["text"] else _accept(_fulltext, _source_used)
            _chunks_ft = [] if _refused else _chunk_text_ft(_fulltext)
            if _refused:
                ok, why = False, "refused"
            elif _chunks_ft:
                _insert_fulltext_chunks_ft(row["id"], _chunks_ft, _source_used, emb_client)
                ok, why = True, None
            else:
                logger.warning(f"Fulltext doc {row['id']}: text retrieved but produced 0 chunks (source={_source_used})")
                ok, why = False, "0_chunks"
        else:
            _unanswered = fulltext_unanswered(_fail)
            if core_silence_ignored(_unanswered, row):
                # CORE is down (its breaker open): its silence does not hold a paper every
                # other service answered for.
                _fail.append("core_api:down_not_waited_for")
                _unanswered = []
            _get = row.get if hasattr(row, "get") else (lambda k, d=None: d)
            logger.info(f"Fulltext {'unanswered' if _unanswered else 'refused' if _refusals else 'unavailable'} "
                        f"doc {row['id']} (ext_id={_get('external_id') or ''}, doi={_get('doi') or ''}): "
                        f"{' | '.join(_fail) or 'no_sources_tried'}")
            if _unanswered:
                ok, why = False, FULLTEXT_UNANSWERED
            elif _refusals:
                ok, why, _refused = False, "refused", _refusals[0]
            else:
                ok, why = False, "not_found"
    except Exception as _ft_e:
        logger.warning(f"Fulltext doc {row['id']}: {_ft_e}")
        ok, why = False, str(_ft_e) or "error"
    _error = not (ok or why in FULLTEXT_NOT_FOUND_REASONS)
    _stamp_fulltext_check(row["id"], error=_error,
                          outcome=("stored" if ok else "refused" if why == "refused"
                                   else "error" if _error else "not_found"),
                          refused_reason=_refused)
    return ok, why


#: Un article SANS texte intégral, c'est un article sans chunk de texte intégral : la
#: même question que l'extraction se pose (`has_fulltext_chunk`, la colonne que la base
#: tient juste par ses triggers sur `document_chunk`). Le drapeau `has_fulltext` ne la
#: tranche pas : un lien trouvé l'a longtemps posé sans qu'aucun texte soit rangé, et un
#: article ainsi marqué n'était plus jamais téléchargé.
NO_FULLTEXT_CHUNK_SQL = f"NOT {has_fulltext_chunk_sql('ld')}"


def fulltext_todo_sql(retry_recent: bool = False) -> str:
    """Ce qu'un lot « texte intégral » PREND (sur `ld`) : un article sans chunk de texte
    intégral, moins ceux dont le texte a été cherché il y a moins de
    FULLTEXT_RECHECK_AFTER_S, sauf `retry_recent`. La sélection du lot, d'un scénario ou de
    la bibliothèque, et le « à faire » du panneau lisent CE prédicat, avant toute borne : la
    bibliothèque reprenait ses mille premiers articles sans texte et les écartait après
    coup, à chaque clic de la semaine, et le panneau comptait à faire ce que le lot ne
    prendrait pas (audit A5-10, A5-02)."""
    if retry_recent:
        return f"({NO_FULLTEXT_CHUNK_SQL})"
    return f"({NO_FULLTEXT_CHUNK_SQL} AND NOT ({fulltext_recently_checked_sql('ld')}))"


#: Ce qu'une ligne du lot « texte intégral » porte : de quoi chercher le texte, et le titre
#: et le résumé contre lesquels une page est reconnue pour l'article (api/fulltext_check.py).
FULLTEXT_ROW_COLUMNS = "ld.id, ld.external_id, ld.doi, ld.pmid, ld.source, ld.url, ld.title, ld.abstract"


def rows_without_fulltext(scenario_id: str, scope: str, limit: int | None = None,
                          retry_recent: bool = False) -> list[dict]:
    """Les articles d'un scénario dont aucun texte intégral n'est rangé, dans la portée
    donnée (`relevant` : le sous-ensemble pertinent, `all` : tout le scénario), moins ceux
    dont le texte a été cherché il y a moins de FULLTEXT_RECHECK_AFTER_S, sauf
    `retry_recent` (`fulltext_todo_sql`)."""
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(f"""
            SELECT {FULLTEXT_ROW_COLUMNS}
            FROM literature_document ld
            JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
            WHERE ld.project_context = 'literev'
              AND ({scenario_scope_sql(scope, doc="ld", link="asn")})
              AND {fulltext_todo_sql(retry_recent)}
            ORDER BY ld.id
            LIMIT :lim
        """), {"sid": scenario_id, "lim": limit}).mappings().fetchall()]


def still_in_scope(scenario_id: str, scope: str) -> Callable[[int], bool]:
    """Whether an article is STILL in the scope of the lot that is being downloaded, asked
    just before each fetch (`download_fulltext(still_wanted=...)`). The lot was listed once
    and fetched for an hour: 1,257 texts were asked for in a review whose reviewer had
    finished the screening meanwhile with 15 studies. One read by key per article; a read
    that fails keeps the article."""
    sql = text(f"""
        SELECT 1 FROM literature_document ld
        JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
        WHERE ld.id = :doc AND ({scenario_scope_sql(scope, doc="ld", link="asn")})
    """)

    def _wanted(document_id: int) -> bool:
        try:
            with engine.connect() as conn:
                return conn.execute(sql, {"sid": scenario_id, "doc": int(document_id)}).first() is not None
        except Exception as e:                               # noqa: BLE001 - never loses a paper
            logger.warning(f"still_in_scope {scenario_id} {document_id}: {e}")
            return True
    return _wanted


def rows_waiting_for_fulltext(scenario_id: str, ids: list[int] | None = None,
                              errors_only: bool = False, due_only: bool = False) -> list[dict]:
    """Les articles PERTINENTS d'un scénario dont l'extraction attend le texte : sans texte
    intégral rangé, et dont l'issue du texte n'est pas encore définitive
    (`fulltext_settled_sql`), qu'ils aient été cherchés récemment ou non. Tous, jamais un
    échantillon ; `ids` les restreint à ces articles, `errors_only` à ceux dont la dernière
    tentative a fini en erreur.

    Le délai de FULLTEXT_ERROR_RETRY_S ne s'y applique PAS : une erreur non tranchée retenait
    l'article six heures hors de tout lot, pendant que l'extraction l'attendait et que le
    bouton promettait de le chercher. `settle_waiting_fulltexts` les reprend ici. Sauf
    `due_only` (la relance de fond, `follow_up_fulltext_errors`) : ceux dont ce délai est
    passé, les seuls dont une nouvelle erreur compte (`fulltext_error_spacing_s`)."""
    extra = " AND ld.id = ANY(CAST(:ids AS bigint[]))" if ids is not None else ""
    if errors_only:
        extra += " AND ld.fulltext_outcome = 'error'"
    if due_only:
        extra += f" AND NOT ({fulltext_recently_checked_sql('ld')})"
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(f"""
            SELECT {FULLTEXT_ROW_COLUMNS}
            FROM literature_document ld
            JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
            WHERE ld.project_context = 'literev'
              AND ({scenario_scope_sql("relevant", doc="ld", link="asn")})
              AND NOT ({fulltext_settled_sql('ld')}){extra}
            ORDER BY ld.id
        """), {"sid": scenario_id, "ids": [int(i) for i in (ids or [])]}).mappings().fetchall()]


def settle_waiting_fulltexts(scenario_id: str, ids: list[int] | None = None, errors_only: bool = False,
                             progress=None) -> dict[str, int]:
    """Les articles pertinents dont l'issue du texte intégral n'est pas définitive
    (`rows_waiting_for_fulltext`) sont cherchés MAINTENANT, fenêtre d'erreur comprise
    (`retry_recent`), en FULLTEXT_SETTLE_ERRORS passages au plus. Du réseau seulement, aucun
    appel payant. Un article jamais cherché reçoit son issue ; un texte rangé, aucun texte ou
    une page refusée le tranchent ; une erreur passagère (un 503 d'un instant) a sa seconde
    chance aussitôt, gratuitement.

    Une erreur qui se RÉPÈTE aussitôt ne tranche rien : c'est la même panne (le budget
    OpenAlex épuisé jusqu'à minuit UTC, un 429), et la compter tranchait l'article dans la
    même étape : il était lu depuis son résumé, et son texte, trouvé le lendemain, ne se
    relisait plus que sur un clic payant (la double lecture de la facture du 28 octobre,
    revenue derrière un bouton). Une erreur ne compte que FULLTEXT_ERROR_RETRY_S après la
    précédente (`_stamp_fulltext_check`) : l'article ATTEND, le panneau dit pourquoi, et la
    relance de fond (`follow_up_fulltext_errors`) le redemande quand ce délai est passé,
    puis lance la lecture : un scénario sans surveillance est complet sans un clic.

    L'étape « texte intégral » du pipeline, le bouton d'extraction et le lot d'un scénario
    finissent par ce passage. `errors_only` : seulement les erreurs (le lot, dont la borne
    vaut pour les articles jamais cherchés). Rend les comptes cumulés, et `passes`."""
    out = {"total": 0, "fetched": 0, "failed": 0, "errors": 0, "passes": 0}
    for k in range(max(1, int(FULLTEXT_SETTLE_ERRORS))):
        rows = rows_waiting_for_fulltext(scenario_id, ids=ids, errors_only=errors_only or k > 0)
        if not rows:
            break
        res = download_fulltext(rows, progress=progress, retry_recent=True,
                                still_wanted=still_in_scope(scenario_id, "relevant"))
        out["passes"] += 1
        out["total"] += len(rows) if k == 0 else 0
        out["fetched"] += int(res.get("fetched") or 0)
        out["failed"] += int(res.get("failed") or 0)
        out["errors"] = int(res.get("errors") or 0)
    return out


#: Le pas de la relance de fond des erreurs (`follow_up_fulltext_errors`), lue par le worker
#: d'enrichissement à chaque cycle de trente secondes : une requête sur la table, au plus une
#: fois par ce délai.
FULLTEXT_FOLLOW_UP_EVERY_S = int(os.getenv("FULLTEXT_FOLLOW_UP_EVERY_S", "0") or 0) or 900
#: Les scénarios qu'une relance traite au plus, les suivants au passage d'après.
FULLTEXT_FOLLOW_UP_MAX_SCENARIOS = 20
_follow_up_last = [0.0]


def follow_up_fulltext_errors(force: bool = False) -> dict[str, int]:
    """Relancer, quand leur délai est passé, les articles PERTINENTS qui attendent leur texte
    intégral sur une erreur, puis lire ce que la relance a tranché. Appelée par le worker
    d'enrichissement, au plus une fois par FULLTEXT_FOLLOW_UP_EVERY_S (`force` : les tests).

    Une erreur ne compte qu'espacée de FULLTEXT_ERROR_RETRY_S de la précédente
    (`_stamp_fulltext_check`) : après une panne, l'article attend, et personne ne revenait le
    chercher (la prochaine relance du pipeline, peut-être jamais). Ici, pour les scénarios
    dont une extraction a déjà tourné (`extraction_started_at`, que l'étape d'extraction du
    pipeline date aussi quand tous ses articles attendaient : on n'en commence pas une
    qu'aucune personne ni aucun pipeline n'a demandée), les articles dont le délai est passé
    sont redemandés (réseau seulement) : un texte rangé, aucun, une page refusée ou une
    seconde erreur espacée les tranchent tous. Puis, quand l'extraction a de quoi lire, elle
    est lancée (ou mise à la suite de celle qui tourne) : chacun est lu UNE fois, depuis son
    texte ou depuis son résumé. Jamais bloquant ; rend les comptes.

    Cette extraction ne lit QUE les articles que la relance vient de trancher (`only_ids`) :
    personne ne l'a demandée, elle ne paie donc rien d'autre. Lancée sans restriction, elle
    lisait tout ce que le scénario avait en attente (une nouvelle version de l'extraction,
    une limite de texte relevée : tout le corpus relu), toutes les quinze minutes, dans chaque
    scénario dont un article avait une erreur échue, sans un clic."""
    import time as _t
    out = {"scenarios": 0, "fetched": 0, "settled": 0, "extractions": 0}
    if not force and _t.time() - _follow_up_last[0] < FULLTEXT_FOLLOW_UP_EVERY_S:
        return out
    _follow_up_last[0] = _t.time()
    try:
        with engine.connect() as conn:
            sids = [str(x) for x in conn.execute(text(f"""
                SELECT DISTINCT asn.scenario_id
                FROM literature_document ld
                JOIN article_scenarios asn ON asn.document_id = ld.id
                JOIN scenario_settings ss ON ss.scenario_id = asn.scenario_id
                WHERE ss.extraction_started_at IS NOT NULL
                  AND ld.fulltext_outcome = 'error'
                  AND ld.project_context = 'literev'
                  AND NOT ({fulltext_settled_sql('ld')})
                  AND NOT ({fulltext_recently_checked_sql('ld')})
                LIMIT :lim
            """), {"lim": FULLTEXT_FOLLOW_UP_MAX_SCENARIOS}).scalars().all()]
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"follow_up_fulltext_errors: {_e}")
        return out
    for sid in sids:
        try:
            rows = rows_waiting_for_fulltext(sid, errors_only=True, due_only=True)
            if not rows:
                continue
            out["scenarios"] += 1
            res = download_fulltext(rows)
            out["fetched"] += int(res.get("fetched") or 0)
            from .extraction import _relevant_rows, _needs_extraction, start_extraction  # lazy: loaded after this module
            ids = {int(r["id"]) for r in rows}
            readable = [r for r in _relevant_rows(sid) if int(r["id"]) in ids and _needs_extraction(r)]
            out["settled"] += len(readable)
            if readable:
                try:
                    name = (_get_user_scenario_or_404(sid) or {}).get("name")
                except Exception:                            # noqa: BLE001
                    name = None
                got = start_extraction(sid, name, 0, only_ids=[int(r["id"]) for r in readable])
                out["extractions"] += int(got.get("status") in ("started", "running"))
                logger.info(f"follow_up_fulltext_errors {sid}: {len(rows)} redemandés, {len(readable)} à lire, "
                            f"extraction {got.get('status')}")
        except Exception as _e:                              # noqa: BLE001 - un scénario n'arrête pas les autres
            logger.warning(f"follow_up_fulltext_errors {sid}: {_e}")
    return out


# ── The full texts never looked for ──────────────────────────────────────────
# The full-text step runs inside a full pipeline, on the relevant subset of that moment. A paper
# that becomes relevant afterwards (a threshold chosen later, scores recomputed, a search that
# links papers already in the database, an inclusion by hand) was never looked for: on
# 30 November 2026, 4,482 relevant papers of 26 reviews whose pipeline runs, 4,459 of them
# already in the database when that pipeline last ran. Every extraction waited for them (the read
# once rule), or read them from their abstract only. The background worker now looks for them,
# with no model call (a text found is embedded, as every full text is), in the reviews whose
# pipeline's steps may run
# (`pipeline_enrich_gate`); a review that waits for its threshold is left to it, and joins once
# the threshold is chosen.
#
# Since 10 December 2026 a review that waits for its threshold is looked for too, on the relevant
# set of the default threshold, after the others: a full text costs no model call (its embedding,
# about $0.0002), and on production 32,040 relevant papers of the eight largest reviews were never
# looked for while their reviewers had not chosen a threshold. Only a review whose scoring failed
# (`unranked`: nothing is relevant) is left out. And the texts stay up to date: a paper for which no
# open-access text was found is looked for again once FULLTEXT_RECHECK_NOT_FOUND_DAYS have passed
# (an embargo ends, a preprint or a repository copy appears), with what a pass has left.

#: Papers looked for per pass, the pause between the starts of two passes (a pass that runs
#: longer is followed by the next as soon as it ends), and the downloads of a pass at once.
#: 500 and 10 since 30 November 2026: 100 papers a pass with the step's 5 workers took about an
#: hour each while CORE held every paper, and 4,183 papers were left.
FULLTEXT_BACKFILL_PER_PASS = int(os.getenv("FULLTEXT_BACKFILL_PER_PASS", "0") or 0) or 500
FULLTEXT_BACKFILL_EVERY_S = int(os.getenv("FULLTEXT_BACKFILL_EVERY_S", "0") or 0) or 900
FULLTEXT_BACKFILL_WORKERS = int(os.getenv("FULLTEXT_BACKFILL_WORKERS", "0") or 0) or 10
#: After how many days a relevant paper with no open-access text found is looked for again.
FULLTEXT_RECHECK_NOT_FOUND_DAYS = int(os.getenv("FULLTEXT_RECHECK_NOT_FOUND_DAYS", "0") or 0) or 60
_backfill_state: dict[str, Any] = {"last": 0.0, "running": False, "last_pass": None}
_backfill_lock = threading.Lock()


def fulltext_backfill_last_pass() -> dict[str, Any] | None:
    """What the last pass since the start did (`at`, UTC ISO; `asked`, `rechecked`, `fetched`,
    `reviews`, `left`: the papers never looked for that it left for the next), for the owner's
    overview of the library; None before the first."""
    last = _backfill_state.get("last_pass")
    return dict(last) if last else None


def fulltext_backfill_shares(waiting: dict[str, int], budget: int) -> dict[str, int]:
    """How many never-looked-for papers each review gets in one pass: the budget shared evenly,
    what a review does not need going to the others, never more than it has. Pure."""
    out = {sid: 0 for sid in waiting}
    left = max(0, int(budget))
    open_ = sorted(sid for sid, n in waiting.items() if n > 0)
    while left > 0 and open_:
        share = max(1, left // len(open_))
        nxt = []
        for sid in open_:
            take = min(share, waiting[sid] - out[sid], left)
            out[sid] += take
            left -= take
            if out[sid] < waiting[sid]:
                nxt.append(sid)
            if left <= 0:
                break
        open_ = nxt
    return {sid: n for sid, n in out.items() if n > 0}


def _never_looked_rows(scenario_id: str, limit: int | None = None) -> list[dict]:
    """The relevant papers of a review whose full text no step has looked for yet, oldest id
    first."""
    lim = " LIMIT :lim" if limit is not None else ""
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(f"""
            SELECT {FULLTEXT_ROW_COLUMNS}
            FROM literature_document ld
            JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
            WHERE ld.project_context = 'literev'
              AND ({scenario_scope_sql("relevant", doc="ld", link="asn")})
              AND NOT ({fulltext_settled_sql('ld')})
              AND ld.fulltext_checked_at IS NULL
            ORDER BY ld.id{lim}
        """), {"sid": scenario_id, "lim": int(limit or 0)}).mappings().fetchall()]


def _stale_not_found_rows(limit: int) -> list[dict]:
    """Relevant papers of any review for which no open-access text was found
    FULLTEXT_RECHECK_NOT_FOUND_DAYS ago or more, the oldest attempt first."""
    if limit <= 0:
        return []
    gate = scenario_scope_sql("relevant", doc="ld", link="asn", sid="asn.scenario_id")
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(f"""
            SELECT {FULLTEXT_ROW_COLUMNS}
            FROM literature_document ld
            WHERE ld.project_context = 'literev'
              AND ld.fulltext_outcome = 'not_found'
              AND ld.fulltext_checked_at < now() - make_interval(days => :days)
              AND NOT ({has_fulltext_chunk_sql('ld')})
              AND EXISTS (SELECT 1 FROM article_scenarios asn
                          WHERE asn.document_id = ld.id
                            AND asn.scenario_id IN (SELECT id FROM user_scenarios)
                            AND ({gate}))
            ORDER BY ld.fulltext_checked_at, ld.id
            LIMIT :lim
        """), {"days": int(FULLTEXT_RECHECK_NOT_FOUND_DAYS), "lim": int(limit)}).mappings().fetchall()]


def _count_never_looked(scenario_id: str) -> int:
    with engine.connect() as conn:
        return int(conn.execute(text(f"""
            SELECT COUNT(*) FROM literature_document ld
            JOIN article_scenarios asn ON asn.document_id = ld.id AND asn.scenario_id = :sid
            WHERE ld.project_context = 'literev'
              AND ({scenario_scope_sql("relevant", doc="ld", link="asn")})
              AND NOT ({fulltext_settled_sql('ld')})
              AND ld.fulltext_checked_at IS NULL
        """), {"sid": scenario_id}).scalar() or 0)


def backfill_never_looked_fulltexts(force: bool = False, wait: bool = False) -> dict[str, int]:
    """One pass of the background worker: the full text of up to FULLTEXT_BACKFILL_PER_PASS
    relevant papers never looked for, shared among the reviews whose pipeline is not running (its
    own step looks for them), those whose steps may run first and then those that wait for their
    threshold; with what is left, the papers whose last attempt found no open-access text
    FULLTEXT_RECHECK_NOT_FOUND_DAYS ago or more. FULLTEXT_BACKFILL_WORKERS at once, in a thread of
    its own so the worker's cycle goes on. At most once every
    FULLTEXT_BACKFILL_EVERY_S (`force`: the tests; `wait`: the pass runs in the caller). No model
    call: a text found is embedded, as every full text is. Never raises. Returns what the pass
    asked for, or `started` when it runs in its thread."""
    import time as _t
    out = {"reviews": 0, "asked": 0, "fetched": 0, "rechecked": 0, "started": 0}
    with _backfill_lock:
        if _backfill_state["running"]:
            return out
        if not force and _t.time() - _backfill_state["last"] < FULLTEXT_BACKFILL_EVERY_S:
            return out
        _backfill_state["last"] = _t.time()
        _backfill_state["running"] = True

    def _pass() -> dict[str, int]:
        res = {"reviews": 0, "asked": 0, "fetched": 0, "rechecked": 0}
        try:
            scope = pipeline_enrich_scope()
            with engine.connect() as conn:
                sids = [str(x) for x in conn.execute(text("SELECT id FROM user_scenarios ORDER BY id")).scalars()]
            waiting: dict[str, int] = {}
            provisional: set[str] = set()
            for sid in sids:
                with _pipeline_jobs_lock:
                    if _pipeline_job_active(_user_scenario_pipeline_jobs.get(sid)):
                        continue
                try:
                    gate = pipeline_enrich_gate(sid, scope)
                    if gate.get("unranked"):
                        continue
                    n = _count_never_looked(sid)
                except Exception as e:                       # noqa: BLE001 - one review never stops the pass
                    logger.warning(f"fulltext backfill {sid}: {e}")
                    continue
                if n:
                    waiting[sid] = n
                    if gate.get("waits"):
                        provisional.add(sid)
            # The reviews whose steps run first, then those that wait for their threshold with what
            # is left of the pass.
            shares = fulltext_backfill_shares({s: n for s, n in waiting.items() if s not in provisional},
                                              FULLTEXT_BACKFILL_PER_PASS)
            shares.update(fulltext_backfill_shares({s: n for s, n in waiting.items() if s in provisional},
                                                   FULLTEXT_BACKFILL_PER_PASS - sum(shares.values())))
            # Every review's share in one download, so that the workers stay busy across them; a
            # paper relevant to two reviews is looked for once.
            batch: dict[int, dict] = {}
            for sid, take in shares.items():
                try:
                    rows = _never_looked_rows(sid, take)
                except Exception as e:                       # noqa: BLE001
                    logger.warning(f"fulltext backfill {sid}: {e}")
                    continue
                if rows:
                    res["reviews"] += 1
                    for r in rows:
                        batch.setdefault(int(r["id"]), r)
            try:
                stale = _stale_not_found_rows(FULLTEXT_BACKFILL_PER_PASS - len(batch))
            except Exception as e:                           # noqa: BLE001
                logger.warning(f"fulltext backfill, recheck: {e}")
                stale = []
            for r in stale:
                if int(r["id"]) not in batch:
                    batch[int(r["id"])] = r
                    res["rechecked"] += 1
            if batch:
                got = download_fulltext(list(batch.values()), workers=FULLTEXT_BACKFILL_WORKERS)
                res["asked"] = len(batch)
                res["fetched"] = int(got.get("fetched") or 0)
            left = max(0, sum(waiting.values()) - (res["asked"] - res["rechecked"]))
            if res["asked"]:
                logger.info(f"fulltext backfill: {res['asked']} papers of {res['reviews']} reviews looked for "
                            f"({res['rechecked']} again after {FULLTEXT_RECHECK_NOT_FOUND_DAYS} days), "
                            f"{res['fetched']} texts stored; {left} left")
            from datetime import datetime as _dtm, timezone as _tz
            _backfill_state["last_pass"] = {"at": _dtm.now(_tz.utc).isoformat(timespec="seconds"),
                                            **res, "left": left}
        except Exception as e:                               # noqa: BLE001 - never blocking
            logger.warning(f"fulltext backfill: {e}")
        finally:
            with _backfill_lock:
                _backfill_state["running"] = False
        return res

    if wait:
        return {**out, **_pass()}
    threading.Thread(target=_pass, daemon=True, name="fulltext-backfill").start()
    return {**out, "started": 1}


#: La migration qui donne une issue aux tentatives datées avant que l'issue soit écrite.
FULLTEXT_LEGACY_OUTCOME_MIGRATION = "fulltext_legacy_outcome_v1"


def classify_legacy_fulltext_outcomes(conn) -> str:
    """UNE fois par base (`schema_boot.run_once`, au démarrage) : une issue pour les
    tentatives que WP-10 a datées avant que cette PR écrive l'issue (`fulltext_checked_at`
    sans `fulltext_outcome`, et aucun texte rangé). `fulltext_settled_sql` les tenait toutes
    pour définitives, y compris les ERREURS, qu'une panne avait laissées : elles auraient été
    lues depuis leur résumé dès le déploiement.

    Une erreur de WP-10 est datée en arrière de `fulltext_error_backdate_s()` (six jours et
    dix-huit heures) ; une tentative sans erreur, à son heure. Une tentative datée de plus de
    la moitié de ce recul avant ce démarrage est donc une erreur (`error`, une erreur
    comptée : la suivante, espacée, la tranche), les autres `not_found`. Le sens sûr : une
    erreur n'est jamais prise pour `not_found` ; une tentative sans erreur plus ancienne que
    ce seuil (WP-10 déployé plus de trois jours avant) serait prise pour une erreur, et
    redemandée gratuitement. Rend le compte."""
    back = int(fulltext_error_backdate_s())
    has_table = conn.execute(text("SELECT to_regclass('literature_document') IS NOT NULL")).scalar()
    if not has_table or back <= 0:
        return "nothing to classify" if has_table else "no table"
    # The catalogue read of this one-off migration lives with the cleanup of the stored texts
    # (api/fulltext_check.py): no module whose DDL moved to schema_boot probes the catalogue
    # (WP-17).
    from .fulltext_check import _columns  # lazy: keeps the import list short
    cols = _columns(conn, "literature_document")
    if not {"fulltext_checked_at", "fulltext_outcome", "fulltext_errors", "has_fulltext_chunk"} <= cols:
        return "columns missing"
    got = conn.execute(text("""
        WITH c AS (
            UPDATE literature_document ld
            SET fulltext_outcome = CASE WHEN ld.fulltext_checked_at < NOW() - make_interval(secs => :half)
                                        THEN 'error' ELSE 'not_found' END,
                fulltext_errors = CASE WHEN ld.fulltext_checked_at < NOW() - make_interval(secs => :half)
                                       THEN 1 ELSE 0 END
            WHERE ld.fulltext_outcome IS NULL AND ld.fulltext_checked_at IS NOT NULL
              AND ld.has_fulltext_chunk IS NOT TRUE
            RETURNING ld.fulltext_outcome)
        SELECT COUNT(*) FILTER (WHERE fulltext_outcome = 'error') AS errors,
               COUNT(*) FILTER (WHERE fulltext_outcome = 'not_found') AS not_found
        FROM c
    """), {"half": back / 2.0}).mappings().first()
    detail = f"errors={int(got['errors'] or 0)} not_found={int(got['not_found'] or 0)}"
    logger.info(f"{FULLTEXT_LEGACY_OUTCOME_MIGRATION}: {detail}")
    return detail


#: The answer of a download that was not made: the article left the scope meanwhile.
_NO_LONGER_WANTED = "no_longer_wanted"


def download_fulltext(rows: list[dict], progress=None, retry_recent: bool = False,
                      workers: int | None = None,
                      still_wanted: Callable[[int], bool] | None = None) -> dict[str, int]:
    """Télécharge le texte intégral en accès ouvert de ces articles, en parallèle, et le
    range en chunks (embeddés si une clé OpenAI est réglée). `progress(done, total,
    failed)` est appelé au fil de l'eau. Chaque tentative écrit son issue
    (`fulltext_outcome`) : l'extraction lit un article UNE fois, quand cette issue est
    définitive (`fulltext_settled_sql`) ; un article déjà lu depuis son résumé ne l'est
    plus de lui-même quand son texte arrive (une relecture se demande et dit son prix).

    Rend `total` (les lignes reçues), `fetched`, `failed` (aucun texte lisible en accès
    ouvert), `errors` (un service n'a pas répondu, ou le serveur a failli : la ligne est
    redemandée au bout de FULLTEXT_ERROR_RETRY_S) et `skipped_recent` (cherchés il y a
    moins de FULLTEXT_RECHECK_AFTER_S, ou de FULLTEXT_ERROR_RETRY_S pour une erreur, non
    redemandés sauf `retry_recent`) et `no_longer_wanted` (`still_wanted(id)`, demandé juste
    avant chaque téléchargement, a répondu non : l'article a été exclu depuis que le lot a
    été dressé ; rien n'est demandé ni écrit pour lui). Le lot disait `errors: 0` quoi qu'il arrive (audit
    A5-26)."""
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed
    _empty = {"total": 0, "fetched": 0, "failed": 0, "errors": 0, "skipped_recent": 0,
              "no_longer_wanted": 0}
    if not rows:
        return dict(_empty)
    emb_client = None
    if os.getenv("OPENAI_API_KEY"):
        try:
            from llm_usage import MeteredOpenAI as _OAI_ft
            emb_client = _OAI_ft(api_key=os.getenv("OPENAI_API_KEY"))
        except Exception:                                    # noqa: BLE001
            emb_client = None
    _recent = set() if retry_recent else _recently_checked_ids([r.get("id") for r in rows])
    todo = [r for r in rows if r.get("id") not in _recent]
    skipped = len(rows) - len(todo)
    total, fetched, failed, errors, done = len(rows), 0, 0, 0, skipped
    dropped = 0
    lock = threading.Lock()

    def _one(row):
        if still_wanted is not None and not still_wanted(row["id"]):
            return False, _NO_LONGER_WANTED
        return _fetch_and_store_fulltext(row, emb_client)

    if not todo:
        return {**_empty, "total": total, "skipped_recent": skipped}
    with ThreadPoolExecutor(max_workers=max(1, int(workers or FULLTEXT_WORKERS))) as executor:
        futures = [executor.submit(_one, row) for row in todo]
        for future in as_completed(futures):
            try:
                ok, why = future.result()
            except Exception as e:                           # noqa: BLE001
                ok, why = False, f"worker: {e}"
                logger.error(f"Error in fulltext worker: {e}")
            with lock:
                done += 1
                if ok:
                    fetched += 1
                elif why == _NO_LONGER_WANTED:
                    dropped += 1
                elif why is None or why in FULLTEXT_NOT_FOUND_REASONS:
                    failed += 1
                else:
                    errors += 1
                if progress and (done % 10 == 0 or done == total):
                    try:
                        progress(done, total, failed)
                    except Exception:                        # noqa: BLE001
                        pass
    return {"total": total, "fetched": fetched, "failed": failed, "errors": errors,
            "skipped_recent": skipped, "no_longer_wanted": dropped}


# ── Cache des réponses des sources (par fetcher et par requête) ──────────────────
# Une recherche relancée quelques heures après la première redemandait à chaque source
# tout son résultat, jusqu'au plafond par source, pour ne rien insérer (les documents
# étaient déjà en base) : trois minutes de fédération pour rien. On mémorise, par fetcher
# et par requête (requête, filtres, plafond), les documents qu'il a renvoyés quand sa
# pagination est allée au bout sans erreur. Une relance dans le délai SOURCE_CACHE_TTL_S
# rejoue ces liens (mêmes compteurs PRISMA, même source-union) sans appel réseau ; les
# fetchers coupés par le budget ou en erreur ne sont pas mémorisés. force_live=True sur
# /populate ignore le cache.
SOURCE_CACHE_TTL_S = int(os.getenv("SOURCE_CACHE_TTL_S", str(12 * 3600)) or 0)


# Les deux tables de ce cache et de la reprise (`source_query_cache`,
# `source_fetch_cursor`) naissent au démarrage, dans api/schema_boot.py
# (`_ensure_source_query_cache`, `_ensure_source_fetch_cursor`), comme toute table
# qu'une requête lit (WP-17, audit A1-25).


# ── Où une source COUPÉE par le budget s'était arrêtée de lire ───────────────────────
# Une recherche exhaustive demande à chaque base TOUT ce qu'elle apparie. Europe PMC en
# annonce 72 847 sur la question COVID exposition, OpenAlex 66 395 : cela ne tient pas dans
# le budget d'une fédération, donc la source est coupée en route et la carte le dit.
# Jusqu'ici la reprise repartait du DÉBUT (curseur « * », décalage 0) : elle relisait les
# mêmes pages, le budget s'épuisait au même endroit, et la quatrième reprise sur ce
# scénario n'a rapporté AUCUNE notice nouvelle. Autrement dit, enchaîner les reprises ne
# convergeait pas, et « exhaustif » ne pouvait pas se terminer au-delà d'une certaine
# taille. La position de lecture est donc gardée, par scénario, par source et par requête,
# et la reprise continue là où la précédente s'est arrêtée.
def cursor_action(outcome: str, has_position: bool, resumed: bool) -> str | None:
    """Que faire de la position de lecture d'une source, selon son issue.

    `save` : coupée en route, on garde où elle en était pour que la prochaine reprise
    continue. `clear` : elle a fini de lire (plus rien à reprendre), ou elle est repartie
    d'une position mémorisée et n'a pas pu lire une seule page, ce qui arrive quand l'API
    a périmé le curseur : l'oublier fait repartir le tour suivant du début plutôt que de
    rester bloqué. `None` : rien à changer (une source rejouée depuis le cache, écartée
    faute de clé, ou en erreur sans reprise en cours).
    """
    if outcome == "cut_by_budget":
        return "save" if has_position else None
    if outcome in ("ok", "empty"):
        return "clear"
    if outcome == "error" and resumed and not has_position:
        return "clear"
    return None


def resume_within(skip: dict | None, parts) -> dict:
    """La position retenue d'une source qui lit requête par requête (un booléen découpé),
    si elle nomme encore l'une des requêtes de ce tour (`q`) ; sinon {} : la source repart
    du début. Une position qui ne nommait plus rien (la liste des morceaux a changé) faisait
    sauter TOUTES les requêtes comme « déjà lues » : la source finissait vide, et cette
    réponse vide était mise en cache pour douze heures (audit A1-02). PUR/testable."""
    if not isinstance(skip, dict) or not skip:
        return {}
    return dict(skip) if skip.get("q") in list(parts or []) else {}


def openalex_resume_within(skip: dict | None, passes) -> dict | None:
    """La même chose pour OpenAlex, dont la position nomme le passage par son type ET sa
    requête (`kind`, `q`) ; None quand aucun passage de ce tour ne la porte. PUR/testable."""
    if not isinstance(skip, dict) or not skip:
        return None
    _names = {(p[0], p[1]) for p in (passes or []) if len(p) >= 2}
    return dict(skip) if (skip.get("kind"), skip.get("q")) in _names else None


def _period_text(years) -> str | None:
    """A period as the cursors keep it ("2015-2018", "2015-"), None without one. PURE."""
    lo, hi = years or (None, None)
    return f"{lo or ''}-{hi or ''}" if lo or hi else None


def _load_fetch_cursors(scenario_id: str, query_hash: str, period: Any = ...) -> dict[str, dict]:
    """{fetcher: {position, fetched, rounds}} pour CETTE requête et CE scénario.

    `period` : la période demandée aux bases (`_period_text`). Une position prise avant
    qu'elles la reçoivent ne vaut rien pour la requête bornée : elle est ignorée, et la source
    repart du début. Omise, toutes les positions.

    La clé porte le hash de la requête : changer la requête invalide la position, puisque
    le curseur d'une base ne veut rien dire pour une autre question."""
    out: dict[str, dict] = {}
    try:
        with engine.connect() as _c:
            rows = _c.execute(text(
                "SELECT fetcher, position, fetched, rounds, period FROM source_fetch_cursor "
                "WHERE scenario_id = :s AND query_hash = :h"
            ), {"s": scenario_id, "h": query_hash}).mappings().all()
        for r in rows:
            if period is not ... and (r["period"] or None) != (period or None):
                continue
            out[r["fetcher"]] = {"position": r["position"], "fetched": int(r["fetched"] or 0),
                                 "rounds": int(r["rounds"] or 0)}
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"_load_fetch_cursors: {_e}")
    return out


def _save_fetch_cursor(scenario_id: str, fetcher: str, query_hash: str,
                       position: Any, fetched: int, rounds: int, period: str | None = None) -> None:
    try:
        with engine.begin() as _c:
            _c.execute(text("""
                INSERT INTO source_fetch_cursor (scenario_id, fetcher, query_hash, position,
                                                 fetched, rounds, period, updated_at)
                VALUES (:s, :f, :h, :p, :n, :r, :y, NOW())
                ON CONFLICT (scenario_id, fetcher, query_hash) DO UPDATE
                SET position = :p, fetched = :n, rounds = :r, period = :y, updated_at = NOW()
            """), {"y": period, "s": scenario_id, "f": fetcher, "h": query_hash,
                   "p": None if position is None else str(position)[:2000],
                   "n": int(fetched or 0), "r": int(rounds or 0)})
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"_save_fetch_cursor {fetcher}: {_e}")


def _returned_by_databases(scenario_id: str, query_hash: str, returned: set, native: set,
                           fresh: bool, links: dict[str, list] | None = None) -> tuple[set, set, set]:
    """(every record the databases returned for this scenario's search, those of them
    returned by a source that applied the real boolean, those the databases had returned
    to the same query before this run), over every round of the SAME query: a search cut
    by its budget resumes where it stopped (`source_fetch_cursor`), and what it read before
    the cut belongs to it as much as what it reads after.

    This run's records are written first (`search_returned_docs`), then the whole set is
    read back. `fresh` (a search asked to read everything again, `force_live`) forgets the
    earlier rounds; a changed query forgets the rows of the old one. The third set is read
    before either: when a source fails this run, the review keeps what a database returned
    to this query before, and only that (never the library's own matches). On any database
    error, this run's own sets: never fewer records than the run itself saw.

    `links` ({fetcher: [(document, source, native)]}, `FederationRun.run_links`): the databases
    that returned each record are kept with it, for the exports' source column."""
    of: dict[int, set] = {}
    for rows_ in (links or {}).values():
        for doc_id, source, _native in rows_:
            of.setdefault(int(doc_id), set()).add(str(source))
    returned = {int(x) for x in (returned or ())}
    native = {int(x) for x in (native or ())}
    try:
        with engine.begin() as _c:
            earlier = {int(x) for x in _c.execute(text(
                "SELECT document_id FROM search_returned_docs "
                "WHERE scenario_id = :s AND query_hash = :h"),
                {"s": scenario_id, "h": query_hash}).scalars().all()}
            if fresh:
                _c.execute(text("DELETE FROM search_returned_docs WHERE scenario_id = :s"),
                           {"s": scenario_id})
            else:
                _c.execute(text("DELETE FROM search_returned_docs "
                                "WHERE scenario_id = :s AND query_hash <> :h"),
                           {"s": scenario_id, "h": query_hash})
            if returned:
                _ids = sorted(returned)
                _c.execute(text("""
                    INSERT INTO search_returned_docs (scenario_id, query_hash, document_id, native, sources)
                    SELECT :s, :h, d, d = ANY(CAST(:nat AS bigint[])), NULLIF(src, '')
                    FROM unnest(CAST(:ids AS bigint[]), CAST(:src AS text[])) AS t(d, src)
                    ON CONFLICT (scenario_id, query_hash, document_id)
                    DO UPDATE SET native = search_returned_docs.native OR EXCLUDED.native,
                        sources = (SELECT string_agg(DISTINCT x, ' ' ORDER BY x) FROM unnest(string_to_array(
                            CONCAT_WS(' ', search_returned_docs.sources, EXCLUDED.sources), ' ')) x)
                """), {"s": scenario_id, "h": query_hash, "ids": _ids, "nat": sorted(native),
                       "src": [" ".join(sorted(of.get(i, ()))) for i in _ids]})
            rows = _c.execute(text("SELECT document_id, native FROM search_returned_docs "
                                   "WHERE scenario_id = :s AND query_hash = :h"),
                              {"s": scenario_id, "h": query_hash}).all()
        return ({int(r[0]) for r in rows} | returned, {int(r[0]) for r in rows if r[1]} | native,
                earlier)
    except Exception as _e:                                  # noqa: BLE001 - this run's own sets
        logger.warning(f"_returned_by_databases {scenario_id}: {_e}")
        return returned, native, set()


def _clear_fetch_cursor(scenario_id: str, fetcher: str | None = None,
                        query_hash: str | None = None) -> None:
    """Oublier la position : la source a fini de lire, ou la requête a changé."""
    try:
        where = ["scenario_id = :s"]
        params: dict[str, Any] = {"s": scenario_id}
        if fetcher:
            where.append("fetcher = :f")
            params["f"] = fetcher
        if query_hash:
            where.append("query_hash = :h")
            params["h"] = query_hash
        with engine.begin() as _c:
            _c.execute(text("DELETE FROM source_fetch_cursor WHERE " + " AND ".join(where)), params)
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"_clear_fetch_cursor: {_e}")


def _source_query_hash(query: str, filters: dict | None, max_results: int,
                       mode: str = "standard", boolean: str | None = None,
                       pubmed_as_written: bool = False) -> str:
    """Clé de cache : même requête, mêmes filtres, même plafond par source, même mode, et
    même BOOLÉEN fédéré.

    Le mode n'entre dans la clé que s'il n'est pas `standard`, celui des recherches d'avant
    le mode exhaustif : une recherche, désormais toujours exhaustive, ne rejoue jamais la
    réponse plafonnée d'une recherche standard.

    Le booléen non plus n'y entre que s'il DIFFÈRE de la requête, de sorte que toute clé
    déjà écrite pour une stratégie collée telle quelle (les revues des partenaires) reste
    la même et garde son cache. Il y entre parce que la clé décrivait la requête SAISIE
    quand le cache garde ce qu'une base a répondu au booléen RÉELLEMENT envoyé, et deux
    choses changent celui-ci sans changer celle-là : la traduction d'une question en
    langage naturel, et l'élargissement aux facettes OU. Mesuré en production : trois
    scénarios portaient la même question de 62 caractères, l'un en intersection (le booléen
    principal seul), l'autre en union (« (principal) OR (Machine learning) »), le troisième
    sans facette. Même clé pour trois fédérations différentes : le premier à chercher
    écrivait le cache, les autres rejouaient ses notices et les comptaient pour les leurs."""
    import hashlib
    _p = {"q": (query or "").strip(), "f": filters or {}, "m": int(max_results)}
    if mode and mode != "standard":
        _p["x"] = str(mode)
    if boolean and boolean.strip() != (query or "").strip():
        _p["b"] = boolean.strip()
    # A reviewer's strategy reaches PubMed as written since 5 November 2026; before, it was
    # OR-ed with its untagged copy (`pubmed_source_query`). The key says which, so a new
    # search never replays a PubMed answer to the widened query.
    if pubmed_as_written:
        _p["pw"] = 1
    # How the strategy is READ: since 6 November 2026, AND, OR and NOT of one level left to
    # right, as PubMed reads them (`_parse_boolean_ast`). Before, AND came first, and every
    # query sent to the other databases could lose a condition (the ISS HANTA strategy lost
    # its hantavirus block). The key changes with the reading, so no search replays an
    # answer to a query built from the old reading, nor keeps its records as returned
    # (`search_returned_docs`).
    _p["rd"] = 2
    # What PubMed and Europe PMC READ: since 25 December 2026, titles and abstracts
    # (`epmc_wrap`, `pubmed_title_abstract`). A new search never replays, nor keeps as
    # returned, the answers to the full-text query.
    _p["sc"] = 1
    payload = json.dumps(_p, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:40]


def _load_source_cache(query_hash: str, ttl_s: int | None = None) -> dict[str, dict]:
    """{fetcher: {links: [[doc_id, source, boolean_native], ...], n_records, totals, meta,
    age_s}} pour les entrées plus fraîches que le TTL. Vide (jamais d'erreur) si la table
    manque. `totals` : {source: total annoncé par l'API}, {} pour une entrée antérieure à la
    colonne ; `meta` : ce que la carte doit encore en dire (les tranches d'années de
    PubMed), {} de même."""
    ttl = SOURCE_CACHE_TTL_S if ttl_s is None else ttl_s
    if ttl <= 0:
        return {}
    out: dict[str, dict] = {}
    try:
        rows = []
        with engine.connect() as _c:
            # Du plus récent au plus ancien schéma : une colonne pas encore là n'empêche pas
            # de rejouer les liens.
            for _cols in ("totals, meta", "totals, NULL AS meta", "NULL AS totals, NULL AS meta"):
                try:
                    rows = _c.execute(text(
                        f"SELECT fetcher, links, n_records, {_cols}, "
                        "EXTRACT(EPOCH FROM (NOW() - fetched_at)) AS age_s "
                        "FROM source_query_cache WHERE query_hash = :h"
                    ), {"h": query_hash}).mappings().all()
                    break
                except Exception:                        # noqa: BLE001 - colonne pas encore là
                    _c.rollback()
        for r in rows:
            age = float(r["age_s"] or 0)
            if age > ttl:
                continue
            links = r["links"] if isinstance(r["links"], list) else json.loads(r["links"] or "[]")
            totals = r["totals"] if isinstance(r["totals"], dict) else json.loads(r["totals"] or "{}")
            meta = r["meta"] if isinstance(r["meta"], dict) else json.loads(r["meta"] or "{}")
            out[r["fetcher"]] = {"links": [tuple(x) for x in links if isinstance(x, list) and len(x) == 3],
                                 "n_records": int(r["n_records"] or 0), "age_s": age,
                                 "totals": {str(k): int(v) for k, v in (totals or {}).items()
                                            if isinstance(v, (int, float)) and not isinstance(v, bool)},
                                 "meta": meta if isinstance(meta, dict) else {}}
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"_load_source_cache: {_e}")
    return out


def _clear_source_cache(query_hash: str, fetcher: str | None = None) -> int:
    """Forget the cached answer of one source, or of every source, for this query.

    A search replays from `source_query_cache` whatever is still fresh, which is what makes
    retrying a failed source cheap. The other side of that coin: a source that ANSWERED
    cannot be queried again while its row is fresh. Dropping its row is therefore the whole
    mechanism of "search this database again", and dropping every row is what an edited
    strategy needs, because the cache key is the scenario's query and not the strategy.

    Returns how many rows were forgotten. Never raises: the caller is answering a reviewer."""
    try:
        sql = "DELETE FROM source_query_cache WHERE query_hash = :h"
        params: dict = {"h": query_hash}
        if fetcher:
            sql += " AND fetcher = :f"
            params["f"] = fetcher
        with engine.begin() as _c:
            return int(_c.execute(text(sql), params).rowcount or 0)
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"_clear_source_cache {fetcher or 'all'}: {_e}")
        return 0


def _save_source_cache(fetcher: str, query_hash: str, query: str, links: list,
                       totals: dict | None = None, meta: dict | None = None) -> None:
    try:
        with engine.begin() as _c:
            _c.execute(text("""
                INSERT INTO source_query_cache (fetcher, query_hash, query, links, n_records, totals,
                                                meta, fetched_at)
                VALUES (:f, :h, :q, CAST(:l AS jsonb), :n, CAST(:t AS jsonb), CAST(:m AS jsonb), NOW())
                ON CONFLICT (fetcher, query_hash) DO UPDATE
                SET links = CAST(:l AS jsonb), n_records = :n, query = :q,
                    totals = CAST(:t AS jsonb), meta = CAST(:m AS jsonb), fetched_at = NOW()
            """), {"f": fetcher, "h": query_hash, "q": (query or "")[:4000],
                   "l": json.dumps([list(x) for x in links]), "n": len(links),
                   "t": json.dumps(dict(totals or {})), "m": json.dumps(dict(meta or {}))})
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"_save_source_cache {fetcher}: {_e}")
from .scenarios import (_pipeline_job_active, _pipeline_jobs_lock, _pipelines_awaiting_extraction,  # noqa: E402
                        _scenario_counts, _user_scenario_pipeline_jobs, _user_scenario_populate_jobs)

# ── La fédération : un objet pour son état partagé, une fonction par source (WP-38) ─────
# Les onze fetchers étaient des fermetures de `_run_user_scenario_populate`, sur une
# soixantaine de cellules mutables (audit A1-29) : aucun ne se lisait ni ne se testait sans
# lancer une recherche entière. L'état qu'ils partagent (le budget et son échéance, les
# compteurs et les issues par source, les positions de lecture et la reprise, les liens au
# corpus et son gel) est maintenant un `FederationRun`, et chaque fetcher une fonction du
# module qui le reçoit : `run.run_fetcher(_fetch_doaj)` lit DOAJ, reprise comprise, sans
# rien d'autre de la recherche (tests/test_a_fetcher_runs_without_a_federation.py).

#: Un 429 se réessaie un nombre BORNÉ de fois. Trois fetchers bouclaient sans limite
#: (`if 429: sleep(2); continue`) : Semantic Scholar répond 429 à la moindre rafale sans clé
#: d'API, la boucle tenait donc son fil jusqu'au budget (180 s par défaut), frappait l'API une
#: quarantaine de fois de plus - ce qui durcit la limite - et en sortait avec zéro article
#: SANS marquer d'erreur. Toute recherche neuve y perdait trois minutes, et le panneau PRISMA
#: lisait « Semantic Scholar : aucun résultat ». Cinq tentatives par page, 2 s puis 4, 6, 8 s
#: (20 s au plus), et non trois pour 6 s : mesuré depuis le serveur de production, le quota
#: anonyme de Semantic Scholar répond 200 puis 429 deux secondes plus tard. Sur HPAI_last, la
#: première recherche a perdu la seconde page (977 notices puis erreur) et la seconde l'a
#: obtenue (1 961) : la même requête, à six minutes de patience près. Une clé d'API reste le
#: vrai remède ; chaque fil de source attend seul, les onze autres ne l'attendent pas.
RATE_LIMIT_ATTEMPTS = 5
RATE_LIMIT_MAX_SLEEP_S = 12.0

#: Les PMID inconnus de la bibliothèque partent à efetch par lots de cette taille (l'URL
#: d'eutils et l'adresse envoyée avec chaque appel : `pubmed_efetch`, api/sources.py).
PUBMED_EFETCH_BATCH = 200


#: La valeur d'une requête que la préparation n'a pas atteinte (cf. `SourceQueries`).
UNPLANNED = object()

#: La forme de la requête de CORE, gardée avec sa réponse en cache. 2 : la partie positive
#: de la stratégie en groupes plats, phrases entre guillemets, un groupe imbriqué en requête
#: à part (6 novembre 2026, `core_source_parts`). Une réponse en cache d'une autre forme
#: n'est pas rejouée.
CORE_QUERY_FORM = 2

#: La forme de la requête d'OpenAlex, gardée avec sa réponse en cache. 2 : la stratégie
#: raccourcie (plan `reduced`) lue sur le titre et le résumé, plus en texte intégral
#: (7 novembre 2026). Une réponse en cache d'une autre forme n'est pas rejouée.
OPENALEX_QUERY_FORM = 2


class SourceQueries:
    """Ce que chaque source reçoit, tel que la recherche l'a préparé : le booléen de PubMed,
    celui d'Europe PMC, la forme d'OpenAlex, les morceaux d'un booléen découpé, les notices
    natives ou non, source par source. Un attribut que la préparation n'a pas atteint (elle
    a levé avant) est ABSENT : le fetcher qui le lit échoue alors en erreur de sa source,
    comme quand c'était un nom resté non lié dans la fonction de la recherche."""

    def __init__(self, **queries: Any) -> None:
        for name, value in queries.items():
            if value is not UNPLANNED:
                setattr(self, name, value)



class FederationRun:
    """L'état partagé d'UNE fédération, que les fils des fetchers lisent et écrivent.

    - le budget : `deadline`, l'échéance au-delà de laquelle chaque source cesse de paginer
      (`budget_exhausted`), et `incomplete`, vrai dès qu'une source a été coupée ;
    - par source, sous `lock` : le total que chaque API annonce (`source_totals`, et par
      fetcher `fetcher_totals`), les échecs et leur raison (`fetcher_errors`), les sources
      non interrogées (`fetcher_skipped`), coupées (`fetcher_cut`), la position de lecture
      (`fetch_pos`) et celle d'où chacune repart (`resume_state`) ;
    - le corpus, sous `corpus_lock` : les liens en attente d'écriture, les enregistrements
      par source et les documents distincts (PRISMA), les documents booléens-natifs, les
      liens de chaque fetcher pour le cache des sources, et `frozen`, le drapeau d'arrêt :
      posé à l'assemblage final, il fait ignorer tout ce qu'une source lente rapporte encore.

    Chaque fetcher est lancé par `run_fetcher`, qui nomme le fil (`fetcher`) : les aides
    lisent ce nom au lieu que chaque boucle se nomme. `queries` : ce que chaque source reçoit
    (`SourceQueries`)."""

    def __init__(self, scenario_id: str, *, max_results: int, cap_strategy: int, cap_ranked: int,
                 no_preprints: bool = False, epmc_full_text: bool = False, pipeline_callback=None,
                 queries: SourceQueries | None = None,
                 years: tuple[int | None, int | None] = (None, None)) -> None:
        self.scenario_id = scenario_id
        self.max_results = max_results
        self.cap_strategy = cap_strategy
        self.cap_ranked = cap_ranked
        self.no_preprints = no_preprints
        #: Europe PMC reads the full texts too (`europepmc_full_text`), not its default scope.
        self.epmc_full_text = epmc_full_text
        #: The publication period, asked of every database that can filter on it (`asked`).
        self.years = years
        #: What each source was really asked, {source: [{"q", "in", "limits"}]}, in order: the
        #: search history keeps it (api/search_history.py).
        self.sent: dict[str, list[dict]] = {}
        # Sous un pipeline complet, la recherche n'a pas de job à elle : le pipeline reçoit ses
        # signes de vie par ce rappel.
        self.pipeline_callback = pipeline_callback
        self.queries = queries if queries is not None else SourceQueries()
        # Garde-temps partagé entre les boucles de pagination des sources lentes : quand le
        # budget fédération est dépassé, elles s'arrêtent d'elles-mêmes au lieu de continuer
        # à paginer en arrière-plan. Réglé juste avant le lancement de la fédération.
        self.deadline = float("inf")
        self.lock = threading.Lock()
        self.tls = threading.local()
        # ③ Santé de la fédération, pour décider si un corpus PEUT rétrécir / se vider :
        # `source_errors`, le nombre de sources ayant échoué, et `incomplete`, vrai si le
        # budget a coupé une source. Un résultat, vide ou plus petit, n'est fiable que si la
        # fédération a réussi (aucune source en erreur ET pas de coupure).
        self.source_errors = 0
        self.incomplete = False
        # Sources en ÉCHEC, et la raison de chacune : l'issue `error` était servie nue, donc la
        # carte PRISMA disait « échec » sans dire de quoi.
        self.fetcher_errors: dict[str, str] = {}
        # Sources écartées SANS appel réseau, et pourquoi. Une source sans clé d'API n'a pas
        # répondu « rien » : elle n'a pas été interrogée.
        self.fetcher_skipped: dict[str, str] = {}
        # Sources ARRÊTÉES EN COURS de pagination par le budget : leur compteur est un
        # plancher, pas un total, et leur « 0 article » ne dit rien de la littérature.
        self.fetcher_cut: set[str] = set()
        # Où chaque source en est de sa lecture, {fetcher: (position, notices lues en tout)},
        # et d'où elle repart, lu en base au début de la fédération.
        self.fetch_pos: dict[str, tuple] = {}
        self.resume_state: dict[str, dict] = {}
        # Fetchers dont la réponse ne doit pas être mise en cache même complète : OpenAlex
        # quand son filtre titre+résumé a été refusé, pour que la relance le retente.
        self.no_cache: set[str] = set()
        # Le TOTAL VRAI que chaque API annonce pour la requête, et les mêmes rangés par
        # fetcher, mémorisés avec ses liens dans le cache des sources.
        self.source_totals: dict[str, int] = {}
        self.fetcher_totals: dict[str, dict[str, int]] = {}
        # Ce que la carte PRISMA doit dire de ce run, source par source : interrogée sur titre
        # et résumé seulement, ou avec le booléen découpé ; et les tranches d'années de PubMed.
        self.title_abstract_sources: set[str] = set()
        self.split_queries: dict[str, list[str]] = {}
        self.year_slices: dict[str, list[str]] = {}
        self.year_slices_capped: dict[str, dict[str, int]] = {}
        # Les sources lues avec une autre forme de la stratégie parce que la leur trouvait
        # moins que la stratégie générale seule (PubMed, quand le modèle a écrit sa
        # variante), et ce qui a été envoyé : la carte le dit à côté du compte.
        self.query_fallbacks: dict[str, dict] = {}
        # Le corpus. GEL : dès que l'assemblage final commence (`frozen`), un enregistrement
        # qui arrive encore d'une source lente est ingéré dans la base mais n'est NI compté NI
        # lié à CETTE recherche. Le verrou couvre le test ET l'insertion : aucun lien ne peut se
        # glisser entre le gel et l'assemblage.
        self.corpus_lock = threading.Lock()
        self.frozen = False
        # Les liens source-union en attente d'écriture (cf. LINK_FLUSH_EVERY), et la date du
        # dernier lot écrit, sous `corpus_lock`.
        self.pending_links: list[int] = []
        self.links_flushed_at = _time.time()
        # Le témoin d'une date du mouvement du corpus qui n'a pas pu s'écrire
        # (`date_own_move`, `date_left_undated`) : une liste, que ces fonctions modifient.
        self.move_undated: list[bool] = [False]
        self.bool_native_ids: set = set()        # SOURCE-UNION - voir `link`
        # Comptabilité PRISMA « identification » : enregistrements ramenés PAR SOURCE (un
        # article renvoyé par trois sources = trois enregistrements) et documents DISTINCTS.
        self.ident_records: dict[str, int] = {}
        self.ident_docs: set = set()
        # What the DATABASES returned in this run, new rows and rows already in the library
        # alike, replays from the source cache included; never the library's own matches
        # (`db_cache`, which never pass through `link`). A literature review is made of
        # these (`databases_only`).
        self.returned_ids: set = set()
        # Par fetcher, les liens qu'il produit (document, source, booléen-natif), rejoués à la
        # prochaine relance de la même requête depuis le cache des sources.
        self.run_links: dict[str, list] = {}
        self.ingested_total = 0
        self.errors_total = 0

    # ── Le fil d'une source ──────────────────────────────────────────────────────────
    @property
    def fetcher(self) -> str | None:
        """Le fetcher que ce fil exécute (cf. `run_fetcher`), None hors d'un fetcher."""
        return getattr(self.tls, "fetcher", None)

    def run_fetcher(self, fn):
        """Lance `fn(self)` dans ce fil, sous son nom, puis écrit les derniers liens de cette
        source, en un lot."""
        self.tls.fetcher = fn.__name__
        try:
            return fn(self)
        finally:
            self.tls.fetcher = None
            self.flush_links()

    def pubmed_term(self, lo: int | None, hi: int | None) -> str:
        """La requête PubMed d'une tranche d'années (None, None : toutes les années du
        scénario), l'exclusion des préprints en dernier sur CHAQUE tranche. Écrite par
        `pubmed_source_term`, que le panneau en direct lit aussi."""
        return pubmed_source_term(self.queries.pubmed_base, lo, hi, self.no_preprints)

    # ── Ce que chaque source reçoit ─────────────────────────────────────────────────
    def asked(self, source: str, query: str, where: str | None = None) -> str:
        """`query` as `source` receives it, the period included (`period_query`), noted for the
        search history with the field it is searched in (`where`) and the period sent as a
        parameter (`period_params`)."""
        text_ = period_query(source, query, *self.years)
        limits = ", ".join(f"{k}={v}" for k, v in period_params(source, *self.years).items())
        entry = {"q": text_, **({"in": where} if where else {}), **({"limits": limits} if limits else {})}
        with self.lock:
            rows = self.sent.setdefault(source, [])
            if entry not in rows:
                rows.append(entry)
        return text_

    def not_asked(self, source: str, query: str) -> None:
        """A query the source refused, sent again in two halves: it brought nothing."""
        text_ = period_query(source, query, *self.years)
        with self.lock:
            self.sent[source] = [r for r in self.sent.get(source) or [] if r["q"] != text_]

    # ── Ce que chaque source dit d'elle-même ────────────────────────────────────────
    def note_total(self, source: str, total) -> None:
        try:
            _t = int(total)
        except (TypeError, ValueError):
            return
        if _t >= 0:
            with self.lock:
                self.source_totals[source] = max(_t, self.source_totals.get(source, 0))
                _f = self.fetcher
                if _f:
                    _ft = self.fetcher_totals.setdefault(_f, {})
                    _ft[source] = max(_t, _ft.get(source, 0))

    def mark_source_error(self, reason: object = None) -> None:
        """Cette source a ÉCHOUÉ, et pourquoi.

        L'issue `error` était servie nue : la carte PRISMA affichait « openalex : échec »
        sans rien de plus, et diagnostiquer demandait de retrouver la ligne de journal du
        serveur. La raison est désormais enregistrée avec l'issue et servie avec elle."""
        self.source_errors += 1
        _f = self.fetcher
        if _f:
            with self.lock:
                self.fetcher_errors[_f] = (redact_keys(reason)[:200] if reason is not None
                                           else self.fetcher_errors.get(_f) or "")

    def mark_source_skipped(self, reason: str) -> None:
        """Cette source n'a pas été interrogée. À dire, pas à compter comme vide."""
        _f = self.fetcher
        if _f:
            with self.lock:
                self.fetcher_skipped[_f] = reason

    def budget_exhausted(self) -> bool:
        """Le budget de fédération est-il écoulé ? Si oui, la source est MARQUÉE coupée.

        Les treize boucles de pagination testaient le budget et sortaient en silence.
        Deux conséquences : l'issue annoncée de la source devenait `ok`/`empty` comme si
        elle avait fini de répondre, et `incomplete` restait faux tant que `as_completed`
        ne débordait pas lui-même, donc le corpus était autorisé à se VIDER sur une
        fédération pourtant partielle. Une fédération incomplète ne retire plus aucun lien
        d'avant la recherche, vide ou non (cf. l'assemblage final).

        Un scénario supprimé pendant la recherche épuise le budget : chaque source cesse de
        paginer à sa page suivante au lieu de lire jusqu'à 45 minutes pour personne (audit
        A4-19).
        """
        if _time.time() < self.deadline and not scenario_deleted(self.scenario_id):
            return False
        self.incomplete = True          # fetch partiel : le corpus ne peut pas se VIDER
        _f = self.fetcher
        if _f:
            with self.lock:
                self.fetcher_cut.add(_f)
        return True

    # ── La position de lecture, pour que la reprise continue au lieu de recommencer ──
    # Chaque boucle de pagination dit où elle en est ; une source coupée garde sa position
    # (voir `_save_fetch_cursor`), une source qui va au bout l'efface. Les boucles lisent
    # le nom du fil comme `budget_exhausted`, donc elles n'ont pas à se nommer.
    def note_pos(self, position: Any, fetched: int) -> None:
        _f = self.fetcher
        if not _f:
            return
        with self.lock:
            self.fetch_pos[_f] = (position, int(fetched or 0))

    def resume(self, default: Any = None) -> Any:
        """La position d'où repartir, ou `default` pour une première lecture."""
        _f = self.fetcher
        got = (self.resume_state.get(_f) or {}).get("position") if _f else None
        return default if got in (None, "") else got

    def resume_fetched(self) -> int:
        """Ce que cette source a DÉJÀ rapporté lors des tours précédents, pour que le
        plafond par source compte la lecture entière et non le seul tour en cours."""
        _f = self.fetcher
        return int((self.resume_state.get(_f) or {}).get("fetched") or 0) if _f else 0

    def part_resume(self) -> dict:
        """La position retenue pour une source qui lit le booléen morceau par morceau."""
        try:
            return json.loads(self.resume("") or "") or {}
        except Exception:                                    # noqa: BLE001 - position illisible
            return {}

    # ── Les requêtes, réessayées dans le budget ──────────────────────────────────────
    def wait_out_rate_limit(self, resp, attempt: int, source: str, keyed: bool = False) -> None:
        """Attendre un 429 une fois de plus, ou LEVER quand il n'y a plus lieu d'attendre.

        `attempt` compte les 429 déjà reçus pour cette page. Lève au-delà de
        `RATE_LIMIT_ATTEMPTS`, et lève aussi quand le budget ne laisse plus le temps
        d'une attente : dans les deux cas la source finit en `error`, nommée dans la
        ligne de couverture, au lieu de passer pour vide. `keyed` : l'appel porte la clé
        du serveur, et les attentes sont celles de `KEYED_429_WAITS_S`.
        """
        _waits = KEYED_429_WAITS_S if keyed else ()
        if attempt + 1 >= (len(_waits) + 1 if keyed else RATE_LIMIT_ATTEMPTS):
            raise RuntimeError(f"{source} : 429 après {len(_waits) + 1 if keyed else RATE_LIMIT_ATTEMPTS} "
                               "tentatives " + ("malgré la clé d'API (limite de débit de la source)" if keyed
                                                else "(limite de débit ; une clé d'API la relèverait)"))
        _after = retry_after_seconds(getattr(resp, "headers", None)) or 0.0
        _delay = (max(_after, _waits[attempt]) if keyed
                  else min(max(_after, 2.0 * (attempt + 1)), RATE_LIMIT_MAX_SLEEP_S))
        _delay = min(_delay, max(0.0, self.deadline - _time.time()))
        if _delay <= 0:
            raise RuntimeError(f"{source} : 429 et budget de fédération épuisé")
        _time.sleep(_delay)

    def with_retries(self, send, source: str, retry_429: bool = True, min_wait: float = 0.0,
                     attempts: int | None = None):
        """Une requête de page, réessayée sur délai dépassé, erreur de connexion, 5xx (et
        429 si `retry_429`), FETCH_RETRY_ATTEMPTS fois au plus (cf. sa note en tête du
        module). Rend la dernière réponse, que l'appelant juge comme avant (son
        `raise_for_status` nomme le statut), ou lève la dernière erreur réseau. N'attend
        jamais au-delà du budget de fédération : quand l'attente n'y tient plus, la
        tentative suivante n'a pas lieu. `min_wait` : l'espacement qu'une API exige
        (arXiv, 3 s). Semantic Scholar et CORE gardent leur propre attente des 429
        (`wait_out_rate_limit`) : `retry_429=False`."""
        resp, last_exc = None, None
        _attempts = max(1, int(attempts or FETCH_RETRY_ATTEMPTS))
        for attempt in range(_attempts):
            resp = None
            try:
                resp = send()
            except _requests.RequestException as _re_exc:
                last_exc = _re_exc
            if resp is not None:
                _code = int(getattr(resp, "status_code", 200) or 200)
                if not (_code >= 500 or (retry_429 and _code == 429)):
                    return resp
            if attempt + 1 >= _attempts:
                break
            _backoff = FETCH_RETRY_BACKOFF_S
            _wait = max(float(min_wait), float(_backoff[min(attempt, len(_backoff) - 1)]))
            # Le refus que porte l'erreur, quand il y en a un : `_ncbi_get` lève son dernier
            # 429 ou 5xx avec sa réponse, dont le Retry-After compte comme celui d'une
            # réponse rendue.
            _said = resp if resp is not None else getattr(last_exc, "response", None)
            if _said is not None:
                _after = retry_after_seconds(getattr(_said, "headers", None)) or 0.0
                _wait = max(_wait, min(_after, FETCH_RETRY_AFTER_CAP_S))
            # Le temps qui reste au budget, comme `wait_out_rate_limit` le mesure : une
            # attente qui le dépasserait n'a pas lieu, et la source finit sur la dernière
            # réponse (son statut nommé sur la carte), pas sur une attente coupée.
            _left = max(0.0, self.deadline - _time.time())
            if _wait > _left:
                break
            logger.info(f"Populate {self.scenario_id} [{source}]: tentative {attempt + 2} dans {_wait:.0f} s "
                        f"({'HTTP ' + str(resp.status_code) if resp is not None else last_exc})")
            _time.sleep(_wait)
        if resp is not None:
            return resp
        raise last_exc if last_exc is not None else RuntimeError(f"{source} : aucune réponse")

    # ── Le corpus : ce que les sources y lient, jusqu'au gel ─────────────────────────
    def flush_links_unlocked(self) -> None:
        """Écrit les liens en attente, en UNE instruction. Appelé sous `corpus_lock`.
        Sans score, un lien n'entre dans la porte que sous un seuil nul : il date alors son
        mouvement (`gate_rows_written`)."""
        if not self.pending_links:
            return
        _ids = sorted(set(self.pending_links))
        self.pending_links.clear()
        self.links_flushed_at = _time.time()
        try:
            with engine.begin() as _lc:
                _in = gate_rows_written(
                    _lc,
                    "INSERT INTO article_scenarios (document_id, scenario_id, similarity_score) "
                    "SELECT d.id, :sid, NULL FROM literature_document d "
                    "WHERE d.id = ANY(CAST(:ids AS bigint[]))"
                    + (f" AND NOT {preprint_sql('d')}" if self.no_preprints else "")
                    + " ON CONFLICT (document_id, scenario_id) DO NOTHING",
                    {"ids": _ids, "sid": self.scenario_id})
                date_own_move(_lc, self.scenario_id, _in != 0, self.move_undated)
        except Exception as _le:                             # noqa: BLE001 - best-effort
            logger.debug(f"Populate {self.scenario_id}: {len(_ids)} liens source-union non écrits ({_le})")

    def flush_links(self) -> None:
        with self.corpus_lock:
            if not self.frozen:
                self.flush_links_unlocked()

    def link(self, doc_id, boolean_native=False, source=None):
        with self.corpus_lock:
            if self.frozen or scenario_deleted(self.scenario_id):
                return None            # arrivé après l'assemblage, ou scénario supprimé
            return self.link_unlocked(doc_id, boolean_native, source)

    def link_unlocked(self, doc_id, boolean_native=False, source=None):
        # Comptabilité PRISMA : un enregistrement par source qui a renvoyé l'article,
        # que la ligne soit nouvelle ou déjà connue : c'est justement le recoupement
        # entre sources (et avec la base locale) qui fait le doublon.
        if doc_id is not None and source:
            with self.lock:
                self.ident_records[source] = self.ident_records.get(source, 0) + 1
                self.ident_docs.add(doc_id)
                self.returned_ids.add(int(doc_id))
                _f = self.fetcher
                if _f:
                    self.run_links.setdefault(_f, []).append((int(doc_id), source, bool(boolean_native)))
        # NE LIE PLUS pendant la fédération : ingérer un article live ne l'ajoute PAS
        # d'office au corpus. L'appartenance est recalculée après ingestion via la
        # correspondance booléenne - sinon le corpus gonflait avec des résultats live
        # (mots-clés) ne correspondant pas à la requête.
        # EXCEPTION - SOURCE-UNION : les sources BOOLÉENNES-NATIVES (PubMed, Europe PMC,
        # préprints EPMC) ont appliqué la VRAIE requête booléenne (MeSH / texte intégral).
        # On mémorise leurs docs pour les INCLURE directement dans le corpus, sans les
        # re-filtrer localement (le re-filtrage titre+résumé perdait leurs correspondances
        # MeSH sans phrase littérale dans le résumé - d'où « 109 PubMed → 6 »). Les
        # sources par MOTS-CLÉS, elles, restent re-filtrées (leur tri est lâche).
        if boolean_native and doc_id is not None:
            self.bool_native_ids.add(doc_id)
            # Lien INCRÉMENTAL : un doc booléen-natif appartient au corpus par source-union
            # (confirmé tel quel à l'assemblage final). On le lie DÈS l'ingestion pour que
            # le compteur du corpus grandisse EN DIRECT pendant la recherche (172 → … →
            # total), au lieu de sauter d'un coup à la fin. Score NULL ici → renseigné au
            # scoring. best-effort : l'assemblage final refait l'union de toute façon.
            # Sans préprints, un préprint n'est pas lié : le compteur en direct ne doit pas
            # monter de notices que l'assemblage retirera.
            # Par LOTS et en une instruction (cf. LINK_FLUSH_EVERY, `flush_links_unlocked`) :
            # une transaction par notice sous le verrou du corpus tenait les autres fils
            # (audit A1-12).
            self.pending_links.append(int(doc_id))
            if (len(self.pending_links) >= LINK_FLUSH_EVERY
                    or _time.time() - self.links_flushed_at >= LINK_FLUSH_INTERVAL_S):
                self.flush_links_unlocked()
        return None

    def inc(self, source_name, count=1, err=0) -> None:
        with self.lock:
            self.ingested_total += count
            self.errors_total += err
            # Après le gel, une page tardive d'une source coupée insère encore ses lignes
            # en base, mais elle ne fait plus partie de cette recherche : le corpus et les
            # chiffres PRISMA l'ignorent déjà (cf. `frozen`). Le job servi à l'interface
            # l'ignorait pas : `ingested` et `sources` continuaient de monter après la
            # publication, jusqu'à afficher une ventilation par source plus grande que le
            # total qu'elle détaille (relecture adversariale, reproduit).
            if self.pipeline_callback is None and not self.frozen:
                job = _user_scenario_populate_jobs[self.scenario_id]
                job["heartbeat"] = _time.time()     # signe de vie : lu par le garde « already_running »
                job["ingested"] = self.ingested_total
                # Remonter les erreurs dans l'état du job : sans cela, errors=0
                # masquait toute perte de données par source (échec silencieux).
                job["errors"] = self.errors_total
                job.setdefault("errors_by_source", {})
                if err:
                    job["errors_by_source"][source_name] = \
                        job["errors_by_source"].get(source_name, 0) + err
                job["sources"][source_name] = job["sources"].get(source_name, 0) + count

    def ingest_parsed(self, source, docs, boolean_native=False) -> int:
        """Ingère une liste de docs parsés (helper commun aux sources REST).
        Renvoie le nombre ingéré. Chaque doc : {title, abstract, year, url,
        external_id, doi, source_type}. Les docs <30 caractères sont ignorés.
        boolean_native=True : la source a appliqué un VRAI booléen → source-union."""
        c = 0
        for _d in docs:
            if len(f"{_d.get('title','')}\n\n{_d.get('abstract') or ''}".strip()) < 30:
                continue
            try:
                _doc_id, _new = _ingest_doc_direct(
                    source=source, title=_d["title"], abstract=_d.get("abstract"),
                    year=_d.get("year"), url=_d.get("url"), external_id=_d["external_id"],
                    doi=_d.get("doi"), source_type=_d.get("source_type", "article"),
                    language=_d.get("language"), publication_type=_d.get("publication_type"),
                )
                self.link(_doc_id, boolean_native=boolean_native, source=source)
                if _new:
                    c += 1
                    self.inc(source)
            except Exception:
                self.inc(source, 0, 1)
        return c


# ── Les onze fetchers, un par source ──────────────────────────────────────────────────
# Chacun prend la fédération (`run`) et rend (source, articles nouveaux). Lancés en
# parallèle par la recherche (`run.run_fetcher`) ; europepmc sert deux facettes, la sienne
# et les préprints. Sans préprints, la facette préprints et arXiv ne partent pas.

def _fetch_pubmed(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    count = 0
    try:
        # Throttle partagé eutils (verrou global + clé API + retry 429) : sinon
        # PubMed se faisait évincer par PROSPERO/Cochrane (mêmes serveurs eutils,
        # 3 req/s sans clé) → esearch 429 → total_found=0 → 0 article ingéré.
        # Identifiants D'ABORD : esearch renvoie la liste des PMID (du plus récent au
        # plus ancien, jusqu'au plafond par source). Les PMID déjà en base sont liés
        # sans rien télécharger ; seuls les inconnus passent par efetch. Avant, chaque
        # relance retéléchargeait les notices complètes de tout le résultat pour
        # n'insérer aucune ligne (ON CONFLICT) : la quasi-totalité du trafic PubMed.
        def _esearch(term: str, retstart: int, retmax: int) -> dict:
            """Une page d'identifiants (ou le seul compte, retmax=0), ou une exception.
            L'esearch du panneau en direct (`pubmed_esearch`, api/sources.py) : trié par
            pertinence, par le helper throttlé `_ncbi_get`, avec les nouveaux essais."""
            return pubmed_esearch(term, retstart, retmax, send=run.with_retries, ncbi_get=_ncbi_get)

        # eutils ne rend pas plus de 10 000 identifiants par recherche : la requête
        # entière d'abord, qui donne son vrai total et, sous 10 000, toute sa réponse.
        _ceiling = int(NCBI_ESEARCH_CEILING)
        _first_n = max(0, min(run.cap_strategy, _ceiling))
        run.asked("pubmed", q.pubmed_q)
        search_result = _esearch(q.pubmed_q, 0, _first_n)
        total_found = int(search_result.get("count", 0))
        # La variante PubMed que le MODÈLE a écrite (une question traduite) est réunie à la
        # stratégie générale dans UNE chaîne (`pubmed_source_query`) : un seul guillemet
        # qu'elle laisse ouvert décale tous les suivants, et PubMed répond « Unmatched double
        # quote ignored. No items found. » à la réunion entière, mesuré le 5 novembre 2026
        # (0 notice, contre 7 835 pour la stratégie générale seule). Une réunion ne peut
        # qu'AJOUTER à la stratégie générale : quand celle-ci, seule et rendue depuis son
        # arbre (`pubmed_fallback_query`), trouve davantage, la variante a cassé la requête,
        # et c'est la stratégie générale qui est lue. La carte dit les deux
        # (`query_fallbacks`). Une variante écrite par le relecteur, elle, est sa requête.
        _fb = getattr(q, "pubmed_fallback", None)
        if _fb:
            _fb_count = int(_esearch(_fb["term"], 0, 0).get("count", 0))
            if _fb_count > total_found + max(5, total_found // 10):
                _said = "; ".join(x for x in (_fb.get("problem"), pubmed_zero_reason(search_result)) if x)
                _fb_result = _esearch(_fb["term"], 0, _first_n)
                _fb_found = int(_fb_result.get("count", 0))
                with run.lock:
                    run.query_fallbacks["pubmed"] = {
                        "why": "no_results" if total_found == 0 else "narrower_than_general",
                        "detail": _said, "first": q.pubmed_q, "first_found": total_found,
                        "sent": _fb["term"], "found": _fb_found}
                logger.warning(f"PubMed populate {run.scenario_id}: la variante du modèle trouve {total_found}"
                               + (f" ({_said})" if _said else "")
                               + f", la stratégie générale seule {_fb_found} : c'est elle qui est lue")
                search_result, total_found = _fb_result, _fb_found
                run.not_asked("pubmed", q.pubmed_q)
                run.asked("pubmed", _fb["term"])
                q.pubmed_q, q.pubmed_base = _fb["term"], _fb["base"]
        run.note_total("pubmed", total_found)
        if run.pipeline_callback:
            run.pipeline_callback("pubmed_found", total_found)
        _pmids = [str(p).strip() for p in (search_result.get("idlist") or []) if str(p).strip()]
        _pmids = _pmids[:_first_n]
        # Au-delà, quand le plafond par source en demande davantage : la MÊME requête par
        # tranches d'années de publication, coupées en deux jusqu'à tenir sous 10 000
        # chacune (décision du propriétaire du produit). Une requête qui en annonçait
        # 23 000 n'en rapportait que 10 000. Le total de la carte reste celui de la
        # requête entière, lu ci-dessus, et non la somme des tranches, qui compterait
        # deux fois les notices à cheval sur deux années.
        if total_found > _ceiling and run.cap_strategy > _ceiling:
            _split = pubmed_esearch_by_years(
                _esearch, run.pubmed_term, total=total_found, cap=run.cap_strategy,
                year_min=q.pubmed_years[0], year_max=q.pubmed_years[1],
                ceiling=_ceiling, stop=run.budget_exhausted)
            if _split["error"]:
                run.mark_source_error(f"PubMed, découpage par années : {_split['error']}")
            if _split["slices"]:
                with run.lock:
                    run.year_slices["pubmed"] = [s["years"] for s in _split["slices"]]
                    _over = {s["years"]: int(s["count"]) for s in _split["slices"] if s["capped"]}
                    if _over:
                        run.year_slices_capped["pubmed"] = _over
            # Les tranches d'abord, puis ce que la requête entière a déjà rendu : un
            # découpage qui n'a pas pu aller au bout garde au moins ces 10 000-là.
            _merged: list[str] = []
            _seen_pm: set[str] = set()
            for _pm in list(_split["ids"]) + _pmids:
                if _pm not in _seen_pm:
                    _seen_pm.add(_pm)
                    _merged.append(_pm)
            _pmids = _merged[:max(0, int(run.cap_strategy))]
            logger.info(f"PubMed populate {run.scenario_id}: {total_found} résultats annoncés, "
                        f"requête découpée en {len(_split['slices'])} tranche(s) d'années "
                        f"({', '.join(s['years'] for s in _split['slices'])}) ; "
                        f"{len(_split['ids'])} PMID distincts"
                        + ("" if _split["complete"] else " (découpage incomplet)"))
        _pmid_set = set(_pmids)
        _known: dict[str, int] = {}
        for _ki in range(0, len(_pmids), 1000):
            _chunk = _pmids[_ki:_ki + 1000]
            try:
                with engine.connect() as _kc:
                    # Deux recherches indexées réunies par UNION, et non un OR sur
                    # deux colonnes : Postgres ne peut pas combiner deux index pour
                    # un OR portant sur des colonnes différentes, il balayait donc
                    # toute la table literature_document (des centaines de milliers
                    # de lignes) une fois par lot de 1 000 PMID, par recherche.
                    # `pmid::text` écartait de surcroît l'index : on compare la
                    # colonne telle quelle à un tableau de texte.
                    # Une notice NON marquée doublon d'abord, puis la plus ancienne : un
                    # doublon fusionné garde son PMID, et `setdefault` plus bas liait au
                    # scénario la première ligne venue, cachée ensuite par les lectures.
                    _krows = _kc.execute(text("""
                        SELECT id, pmid, external_id FROM (
                            SELECT id, pmid::text AS pmid, external_id, is_duplicate
                            FROM literature_document WHERE pmid = ANY(:p)
                            UNION
                            SELECT id, pmid::text AS pmid, external_id, is_duplicate
                            FROM literature_document WHERE external_id = ANY(:e)
                        ) _k ORDER BY is_duplicate IS TRUE, id
                    """), {"p": _chunk,
                           "e": [f"pmid:{p}" for p in _chunk]}).mappings().all()
            except Exception:                            # base sans colonne external_id
                with engine.connect() as _kc:
                    _krows = _kc.execute(text(
                        "SELECT id, pmid::text AS pmid, NULL AS external_id FROM literature_document "
                        "WHERE pmid::text = ANY(:p)"
                    ), {"p": _chunk}).mappings().all()
            for _kr in _krows:
                _pm = str(_kr["pmid"] or "").strip()
                if not _pm and _kr["external_id"]:
                    _pm = str(_kr["external_id"]).strip()[5:]
                if _pm in _pmid_set:
                    _known.setdefault(_pm, int(_kr["id"]))
        for _pm in _pmids:
            _did = _known.get(_pm)
            if _did is not None:
                run.link(_did, boolean_native=True, source="pubmed")   # déjà en base
        _unknown = [p for p in _pmids if p not in _known]
        logger.info(f"PubMed populate {run.scenario_id}: {total_found} résultats, {len(_pmids)} PMID retenus, "
                    f"{len(_known)} déjà en base, {len(_unknown)} à télécharger")
        n_batches = math.ceil(len(_unknown) / PUBMED_EFETCH_BATCH) if _unknown else 0
        for batch_idx in range(n_batches):
            # Budget fédération dépassé → on ARRÊTE la pagination PubMed (comme
            # toutes les autres sources). Sans ce garde, PubMed continuait à
            # ingérer APRÈS la reconstruction finale du corpus (liens
            # boolean_native écrits trop tard) → membres non scorés + divergence
            # de article_count.
            if run.budget_exhausted():
                break
            _batch_ids = _unknown[batch_idx * PUBMED_EFETCH_BATCH:(batch_idx + 1) * PUBMED_EFETCH_BATCH]
            if not _batch_ids:
                break
            try:
                # L'efetch du panneau en direct (`pubmed_efetch`, api/sources.py) : un
                # POST, son départ espacé des autres appels eutils. Un lot qui échoue se
                # RÉESSAIE avant d'être sauté.
                r2 = pubmed_efetch(_batch_ids, send=run.with_retries)
            except Exception as _e_fetch:
                # Un lot perdu = jusqu'à PUBMED_EFETCH_BATCH notices absentes du corpus et des
                # chiffres PRISMA. On continue (corpus partiel plutôt que rien) mais on
                # MARQUE la source en erreur : sans cela, le fetcher passait pour
                # complet et sa liste amputée était mémorisée dans le cache des
                # sources, donc rejouée telle quelle pendant douze heures.
                logger.warning(f"PubMed efetch batch {batch_idx}: {_e_fetch}")
                run.mark_source_error(_e_fetch)
                _time.sleep(1)
                continue
            # La lecture du panneau en direct (`parse_pubmed`) : external_id « pmid:<id> »,
            # la convention des autres sources (« s2: », « nct: », …) ; brut (« <id> »),
            # le même article sans DOI entrait deux fois selon le chemin d'ingestion.
            for rec in pubmed_page(r2.content).records:
                if len(f"{rec['title']}\n\n{rec['abstract'] or ''}".strip()) < 30:
                    continue
                try:
                    doc_id, _new = _ingest_doc_direct(
                        source="pubmed", title=rec["title"], abstract=rec["abstract"],
                        year=rec["year"], url=rec["url"], external_id=rec["external_id"], doi=rec["doi"],
                        # tous les auteurs, pas les six premiers
                        authors=stored_authors(rec["authors"]), journal=rec["journal"],
                        language=rec.get("language"), publication_type=rec.get("publication_type"),
                    )
                    run.link(doc_id, boolean_native=True, source="pubmed")   # source-union
                    if _new:
                        count += 1
                        run.inc("pubmed")
                except Exception as e:
                    logger.warning(f"PubMed PMID {rec['external_id'].removeprefix('pmid:')}: {e}")
                    run.inc("pubmed", 0, 1)
    except Exception as _e:
        logger.warning(f"PubMed populate {run.scenario_id}: {_e}")
        run.mark_source_error(_e)
    return ("pubmed", count)

def _fetch_openalex(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    count = 0
    # Deux passages : TOUTES les correspondances sur titre et résumé (filtre
    # title_and_abstract.search, qui accepte le booléen ; pagination par curseur, celle
    # par numéro de page s'arrêtant à 10 000), PUIS la recherche par défaut (titre,
    # résumé ET texte intégral), par pertinence, jusqu'au plafond classé : sans elle,
    # 30 articles pertinents de HPAI_last, trouvés par le texte intégral, sortaient du
    # corpus. Une notice rendue par les deux passages n'est comptée qu'une fois.
    # Un plan de passages (passage, requête, notices natives, plafond). Le booléen
    # découpé (trop long pour l'URL) donne un passage par morceau : leur union est le
    # booléen, et le passage en texte intégral se partage le plafond classé entre les
    # morceaux.
    _oa_split = list(q.openalex_parts)
    # Ce que valent ses notices : le booléen entier ou ses morceaux y répondent tels quels
    # (natifs) ; la forme réduite, plus large que la stratégie, passe par le même filtre
    # titre et résumé, et ses notices sont ré-appariées localement (`native` du plan).
    _ox_plan_native = bool((getattr(q, "oa_plan", None) or {}).get("native", True))
    if "openalex" in run.title_abstract_sources and _oa_split:
        _top_each = max(1, math.ceil(run.cap_ranked / len(_oa_split)))
        _passes = ([("scoped", p, _ox_plan_native, run.cap_strategy) for p in _oa_split]
                   + [("fulltext_top", p, _ox_plan_native, _top_each) for p in _oa_split])
    elif "openalex" in run.title_abstract_sources:
        _passes = [("scoped", q.oa_plan["sent"][0], _ox_plan_native, run.cap_strategy),
                   ("fulltext_top", q.oa_plan["sent"][0], _ox_plan_native, run.cap_ranked)]
    else:
        # Les mots-clés (pas de booléen) : ce que `openalex_source_query` a écrit, par la
        # recherche par défaut.
        _passes = [("fulltext_all", q.oa_plan["sent"][0], q.oa_plan["native"], run.cap_strategy)]
    _seen: set = set()
    # Reprise : OpenAlex lit passage par passage (un par morceau du booléen découpé),
    # et sa liste de passages se réécrit en cours de route (un morceau refusé est coupé
    # en deux). Un NUMÉRO de passage ne serait donc pas stable d'un tour à l'autre : la
    # position retenue nomme le passage par son type ET sa requête, et le tour suivant
    # saute les passages déjà lus jusqu'à retrouver celui-là. Si la liste a changé au
    # point de ne plus le contenir, on repart du début (`openalex_resume_within`) :
    # une position orpheline faisait sauter TOUS les passages, et la source finissait
    # vide, mise en cache vide pour douze heures (audit A1-02).
    _oa_skip = None
    try:
        _oa_skip = openalex_resume_within(json.loads(run.resume("") or "") or None, _passes)
    except Exception:                                    # noqa: BLE001 - position illisible
        _oa_skip = None
    # Ce que les tours précédents ont rapporté ne compte que si la lecture continue :
    # repartie du début, la source recompte depuis zéro.
    _oa_total = [run.resume_fetched() if _oa_skip else 0]
    # Un morceau qu'OpenAlex refuse (4xx à sa première page) est coupé en deux et relancé,
    # jusqu'à OPENALEX_BISECT_DEPTH fois : un seul morceau refusé faisait échouer toute la
    # source (le 400 levait), et les morceaux suivants n'étaient jamais demandés.
    _oa_depth: dict[str, int] = {}
    _oa_bisected = [False]
    _oa_filters = [v for v in [period_params("openalex", *run.years).get("filter")] if v]
    try:
        while _passes:
            _pass, _ox_q, _ox_native, _oa_limit = _passes.pop(0)
            _oa_page, _oa_fetched = 1, 0
            _oa_cursor = "*"
            if _oa_skip is not None:
                if _oa_skip.get("kind") != _pass or _oa_skip.get("q") != _ox_q:
                    continue                 # passage déjà lu lors d'un tour précédent
                _oa_cursor = _oa_skip.get("cursor") or "*"
                _oa_page = int(_oa_skip.get("page") or 1)
                _oa_fetched = int(_oa_skip.get("fetched_pass") or 0)
                _oa_skip = None
            run.asked("openalex", _ox_q, {
                "scoped": "title_and_abstract.search",
                "fulltext_top": f"search (title, abstract, full text), first {_oa_limit} by relevance",
            }.get(_pass, "search (title, abstract, full text)"))
            while _oa_fetched < _oa_limit:
                if run.budget_exhausted():
                    break  # budget fédération dépassé - on arrête de paginer
                # Le passage en texte intégral page par NUMÉRO : OpenAlex y lit le décalage
                # (page - 1) × per-page, donc un per-page réduit à la dernière page relisait des
                # rangs déjà lus et laissait la fin hors d'atteinte. Il garde 200 et la dernière
                # page est coupée ici ; les passages par curseur demandent juste ce qui manque.
                _oa_room = _oa_limit - _oa_fetched
                _oa_batch = 200 if _pass == "fulltext_top" else min(200, _oa_room)

                def _oa_send(request, label, _first=(_oa_fetched == 0)):
                    """La page, réessayée comme toutes ; un refus (4xx) à la PREMIÈRE page
                    d'un passage est rendu à cette boucle avant d'être lu, pour qu'elle
                    coupe la requête en deux ou retombe sur la recherche par défaut."""
                    _r = run.with_retries(request, label)
                    if _first and 400 <= _r.status_code < 500:
                        raise RefusedPage(_r)
                    return _r
                try:
                    # La requête et la lecture de la réponse sont celles du panneau en
                    # direct (`fetch_openalex`, api/sources.py) : le passage en texte
                    # intégral trie par pertinence et page par numéro, les deux autres
                    # suivent le curseur d'OpenAlex.
                    _oa_got = fetch_openalex(
                        _ox_q, _oa_page if _pass == "fulltext_top" else _oa_cursor, _oa_batch,
                        mode={"fulltext_top": "relevance", "scoped": "title_and_abstract"}.get(_pass, "search"),
                        send=_oa_send, **({"filters": _oa_filters} if _oa_filters else {}))
                except RefusedPage as _refused:
                    oa_resp = _refused.response
                    if (oa_resp.status_code != 429
                            and _oa_depth.get(_ox_q, 0) < OPENALEX_BISECT_DEPTH):
                        _halves = _bisect_boolean(_ox_q)
                        if len(_halves) == 2:
                            run.not_asked("openalex", _ox_q)
                            for _h in _halves:
                                _oa_depth[_h] = _oa_depth.get(_ox_q, 0) + 1
                            _share = max(1, math.ceil(_oa_limit / 2)) if _pass == "fulltext_top" else _oa_limit
                            _passes[:0] = [(_pass, _h, _ox_native, _share) for _h in _halves]
                            with run.lock:
                                _sq = run.split_queries.setdefault("openalex", [])
                                if _ox_q in _sq:
                                    _sq[_sq.index(_ox_q):_sq.index(_ox_q) + 1] = _halves
                                else:
                                    _sq.extend(h for h in _halves if h not in _sq)
                                run.no_cache.add("_fetch_openalex")
                            _oa_bisected[0] = True
                            logger.warning(f"OpenAlex populate {run.scenario_id}: requête refusée ({oa_resp.status_code}, "
                                           f"{_count_operators(_ox_q)} opérateurs) ; coupée en deux et relancée")
                            break
                    if oa_resp.status_code == 429:
                        # Un 429 (la limite par seconde, ou « Insufficient budget » sans clé)
                        # n'est pas un filtre refusé : `with_retries` l'a déjà réessayé, la
                        # source échoue sur lui et reprend de sa position. Lu comme un refus du
                        # filtre, il envoyait le booléen dans le texte intégral, jusqu'au
                        # plafond de la stratégie, et la carte ne disait plus « titre et résumé ».
                        oa_resp.raise_for_status()
                    if _pass == "scoped":
                        # Le filtre titre+résumé refusé : toute la recherche par défaut, et
                        # la carte ne dit plus « titre et résumé ». Pas de mise en cache :
                        # une relance doit retenter le filtre.
                        logger.warning(f"OpenAlex populate {run.scenario_id}: filtre title_and_abstract.search "
                                       f"refusé ({oa_resp.status_code}) ; recherche par défaut")
                        with run.lock:
                            run.title_abstract_sources.discard("openalex")
                            run.no_cache.add("_fetch_openalex")
                        run.not_asked("openalex", _ox_q)
                        _passes = [("fulltext_all", q, n, run.cap_strategy)
                                   for (k, q, n, _l) in [(_pass, _ox_q, _ox_native, _oa_limit)] + _passes
                                   if k == "scoped"]
                        break
                    oa_resp.raise_for_status()
                    _oa_got = openalex_page(oa_resp.json())
                # Le total de la recherche faite : celui du passage qui prend tout ; le
                # passage en texte intégral n'en est qu'un ajout. Celui d'un booléen
                # découpé n'est pas la somme des morceaux (ils se recoupent) : il n'est
                # pas annoncé, comme pour DOAJ.
                if _pass != "fulltext_top" and not _oa_split and not _oa_bisected[0]:
                    run.note_total("openalex", _oa_got.total)
                if not _oa_got.raw_count:
                    break
                # Une notice rendue par les deux passages n'est ingérée qu'une fois.
                _oa_docs = []
                _oa_records, _oa_read = _oa_got.records, _oa_got.raw_count
                if _pass == "fulltext_top" and _oa_read > _oa_room:
                    _oa_records, _oa_read = _oa_records[:_oa_room], _oa_room   # la dernière page, coupée
                for _d in _oa_records:
                    if _d["external_id"] not in _seen:
                        _seen.add(_d["external_id"])
                        _oa_docs.append(_d)
                count += run.ingest_parsed("openalex", _oa_docs, boolean_native=_ox_native)  # source-union si booléen
                _oa_fetched += _oa_read
                _oa_total[0] += _oa_read
                if _pass == "fulltext_top":
                    if _oa_got.raw_count < _oa_batch or _oa_fetched >= _oa_limit:
                        break
                    _oa_page += 1
                else:
                    _oa_cursor = _oa_got.next_cursor
                    if not _oa_cursor or _oa_fetched >= _oa_limit:
                        break
                run.note_pos(json.dumps({"kind": _pass, "q": _ox_q, "cursor": _oa_cursor,
                                      "page": _oa_page, "fetched_pass": _oa_fetched}),
                          _oa_total[0])
                _time.sleep(0.3)
    except Exception as _e:
        # Caviardée : l'erreur de requests cite l'URL, qui porte la clé d'OpenAlex.
        logger.warning(f"OpenAlex populate {run.scenario_id}: {redact_keys(_e)}")
        run.mark_source_error(_e)
    return ("openalex", count)

def _fetch_crossref(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    count = 0
    try:
        # Reprise : le décalage est la position, et il vaut pour la même requête.
        _cr_offset = int(run.resume(0) or 0)
        _cr_fetched = run.resume_fetched()
        _cr_limit = run.cap_ranked
        _cr_rows = min(1000, _cr_limit)   # max Crossref : 10× moins d'allers-retours
        _cr_filter = period_params("crossref", *run.years).get("filter")
        run.asked("crossref", q.plain_q, f"query (free text), first {_cr_limit} by relevance")
        while _cr_fetched < _cr_limit:
            if run.budget_exhausted():
                break  # budget fédération dépassé - on arrête de paginer
            # La requête et la lecture de la réponse sont celles du panneau en direct
            # (`fetch_crossref`, api/sources.py) : mots-clés, par PERTINENCE (le défaut ;
            # les dates de Crossref ne sont pas fiables, un tri par date remonte des
            # notices datées « 2121 »).
            _cr_got = fetch_crossref(q.plain_q, _cr_offset, _cr_rows, send=run.with_retries,
                                     **({"filters": _cr_filter} if _cr_filter else {}))
            run.note_total("crossref", _cr_got.total)
            if not _cr_got.raw_count:
                break
            count += run.ingest_parsed("crossref", _cr_got.records)
            _cr_fetched += _cr_got.raw_count
            if _cr_got.raw_count < _cr_rows or _cr_fetched >= _cr_limit:
                break
            _cr_offset += _cr_rows
            run.note_pos(_cr_offset, _cr_fetched)
            _time.sleep(0.3)
    except Exception as _e:
        logger.warning(f"Crossref populate {run.scenario_id}: {_e}")
        run.mark_source_error(_e)
    return ("crossref", count)

#: Combien d'échecs d'affilée d'Europe PMC (une requête qu'il n'a pas finie, après ses
#: nouveaux essais et ses coupes) disent une panne plutôt qu'une requête trop lourde : la
#: source s'arrête alors, en échec et nommée, au lieu de couper encore pendant tout le budget.
EPMC_FAILURES_IN_A_ROW = 3


def _read_europepmc(run: FederationRun, source: str, queries: list[str], page_size: int, *,
                    ingest, note, preprints: bool = False, send=None) -> int:
    """Europe PMC, ou sa facette préprints, lue requête par requête, page par page.

    `queries` : la requête entière, ou les morceaux du booléen dont l'union est le booléen
    (`europepmc_source_parts`) ; chacune part entourée de la restriction de sa facette
    (`epmc_wrap`). Une notice rendue par deux morceaux n'est ingérée qu'une fois.
    `ingest(docs)` ingère une page (et rend les notices nouvelles), `note(page)` relève le
    total qu'Europe PMC annonce, celui d'une requête entière seulement : les fetchers les
    écrivent sous LEUR nom de source.

    Une requête qu'Europe PMC ne finit pas (5xx ou délai dépassé dès sa première page, après
    les nouveaux essais de `send`) est coupée en deux et relancée, EPMC_BISECT_DEPTH fois au
    plus (`_bisect_boolean`, son propre rendu) : leur moteur abandonne une requête lourde
    au bout de dix secondes, et la même requête en deux passe. Une requête qui échoue
    encore est NOMMÉE : les autres sont lues quand même, puis la source finit en échec avec
    sa raison, jamais en « 0 ». EPMC_FAILURES_IN_A_ROW échecs d'affilée arrêtent la source.

    Rend le nombre de notices nouvelles, ou lève à la fin si une requête n'a pas été lue."""
    split = len(queries) > 1
    # Reprise : la position nomme la requête (`resume_within`, audit A1-02). Une position
    # d'avant les morceaux est le curseur seul, d'une requête entière.
    skip = resume_within(run.part_resume(), queries)
    _legacy = run.resume("")
    if not skip and not split and _legacy and not str(_legacy).startswith("{"):
        skip = {"q": queries[0], "pos": _legacy, "fetched_part": run.resume_fetched()}
    total = run.resume_fetched() if skip else 0
    todo = [(qq, 0) for qq in queries]
    seen: set = set()
    count, failed, in_a_row, bisected = 0, [], 0, False
    while todo:
        qq, depth = todo.pop(0)
        cursor, fetched = "*", 0
        if skip:
            if skip.get("q") != qq:
                continue                       # requête déjà lue lors d'un tour précédent
            cursor, fetched = skip.get("pos") or "*", int(skip.get("fetched_part") or 0)
            skip = {}
        _wrapped = epmc_wrap(qq, preprints=preprints, no_preprints=run.no_preprints,
                             full_text=run.epmc_full_text)
        _asked = run.asked(source, _wrapped)
        while total < run.cap_strategy:
            if run.budget_exhausted():
                todo.clear()                  # coupée : ce qui a échoué reste dit
                break
            try:
                got = fetch_europepmc(_asked, cursor, page_size, preprints=preprints, send=send)
            except _requests.RequestException as _e:
                _code = int(getattr(getattr(_e, "response", None), "status_code", 0) or 0)
                _unfinished = _code >= 500 or isinstance(_e, (_requests.Timeout, _requests.ConnectionError))
                in_a_row += 1
                halves = (_bisect_boolean(qq, render=_boolean_to_epmc)
                          if cursor == "*" and _unfinished and depth < EPMC_BISECT_DEPTH
                          and in_a_row < EPMC_FAILURES_IN_A_ROW else [])
                if len(halves) == 2:
                    todo[:0] = [(h, depth + 1) for h in halves]
                    run.not_asked(source, _wrapped)
                    bisected = True
                    # The card shows what is sent: each query with its scope (`epmc_wrap`).
                    _shown, *_shown_halves = [epmc_wrap(x, full_text=run.epmc_full_text)
                                              for x in (qq, *halves)]
                    with run.lock:
                        _sq = run.split_queries.setdefault(source, [
                            epmc_wrap(x, full_text=run.epmc_full_text) for x in queries] if split else [])
                        if _shown in _sq:
                            _sq[_sq.index(_shown):_sq.index(_shown) + 1] = _shown_halves
                        else:
                            _sq.extend(h for h in _shown_halves if h not in _sq)
                    logger.warning(f"{source} populate {run.scenario_id}: requête de {len(qq)} caractères "
                                   f"non finie ({redact_keys(_e)[:80]}) ; coupée en deux et relancée")
                else:
                    failed.append(f"{redact_keys(_e)[:120]} ({len(qq)} caractères)")
                    if in_a_row >= EPMC_FAILURES_IN_A_ROW:
                        todo.clear()          # une panne, pas une requête trop lourde
                break
            in_a_row = 0
            # Le total d'une requête entière ; celui de morceaux qui se recoupent n'est pas
            # leur somme, et n'est pas annoncé (comme pour OpenAlex et DOAJ).
            if not split and not bisected:
                note(got)
            if not got.raw_count:
                break
            docs = [d for d in got.records if d["external_id"] not in seen]
            seen.update(d["external_id"] for d in docs)
            count += ingest(docs)
            fetched += got.raw_count
            total += got.raw_count
            nxt = got.next_cursor
            if not nxt or nxt == cursor or got.raw_count < page_size or total >= run.cap_strategy:
                break
            cursor = nxt
            run.note_pos(json.dumps({"q": qq, "pos": cursor, "fetched_part": fetched}), total)
            _time.sleep(0.3)
    if failed:
        raise RuntimeError(f"Europe PMC n'a pas fini {len(failed)} requête(s) : {'; '.join(failed)[:160]}")
    return count


def _fetch_europepmc(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    count = 0
    try:
        # La requête et la lecture de la réponse sont celles du panneau en direct
        # (`fetch_europepmc`, api/sources.py). Pas de tri par date : la PERTINENCE (défaut
        # d'Europe PMC), au plafond on garde les plus pertinents. Une stratégie longue part
        # en morceaux (`q.epmc_parts`) : leur moteur répond 503 à une requête qu'il ne finit
        # pas en dix secondes, dans une URL comme dans un corps (cf. EPMC_MAX_QUERY_CHARS).
        count = _read_europepmc(
            run, "europepmc", list(q.epmc_parts or [q.epmc_base]), 1000,   # 1000 : son maximum
            ingest=lambda docs: run.ingest_parsed("europepmc", docs, boolean_native=True),   # source-union
            note=lambda page: run.note_total("europepmc", page.total), send=run.with_retries)
    except Exception as _e:
        logger.warning(f"EuropePMC populate {run.scenario_id}: {_e}")
        run.mark_source_error(_e)
    return ("europepmc", count)

def _fetch_preprints(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    # Préprints (bioRxiv, medRxiv, Research Square, …) via Europe PMC (SRC:PPR) :
    # recherche par mots-clés RÉELLE. L'API bioRxiv ne fait que dates et DOI : le
    # fetcher natif qui scannait ses 45 derniers jours et filtrait côté client ne
    # trouvait rien, et a quitté la fédération ; Europe PMC indexe les deux serveurs.
    count = 0
    try:
        # Par PERTINENCE (le tri par défaut d'Europe PMC), comme toutes les bases qui le
        # permettent : au plafond, on garde les préprints les plus pertinents. Les mêmes
        # requêtes qu'Europe PMC, chacune restreinte à `SRC:PPR` (`epmc_wrap`). Le plafond
        # compte la lecture ENTIÈRE, tours précédents compris (audit A2-26).
        count = _read_europepmc(
            run, "preprints", list(q.epmc_parts or [q.epmc_base]), 100,
            ingest=lambda docs: run.ingest_parsed("preprint", docs, boolean_native=True),    # source-union
            # Le total annoncé : au plafond, la carte dit « n / total » et « plafonnée ».
            note=lambda page: run.note_total("preprints", page.total),
            preprints=True, send=run.with_retries)
    except Exception as _e:
        logger.warning(f"Préprints (Europe PMC) populate {run.scenario_id}: {_e}")
        run.mark_source_error(_e)
    return ("preprints", count)

def _fetch_semantic_scholar(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    count = 0
    # Les en-têtes (la clé) se demandent à chaque tentative : avec une clé, chaque requête
    # attend son tour, une par seconde pour tout le serveur (`s2_headers_paced`).
    _fields = "title,abstract,year,externalIds,url"
    # Vrai booléen → endpoint BULK (opérateurs AND/OR + jusqu'à 10M via token) +
    # source-union. Sinon → endpoint classique (relevance, offset≤1000) + mots-clés.
    # L'endpoint bulk rend les notices dans l'ordre des identifiants, PAS par pertinence
    # (calculé avec les autres requêtes, plus haut, pour que la carte le dise).
    _s2_bool = q.s2_bool_q
    # Un seul booléen, ou les morceaux dont l'union est le booléen entier. Liste vide :
    # pas de booléen pour cette source, et c'est l'endpoint classique qui répond, dans
    # le `else` plus bas. `for ... else` ne dirait PAS cela : son else s'exécute quand
    # la boucle finit sans break, donc après un passage réussi.
    _s2_queries = list(q.s2_parts) or ([_s2_bool] if _s2_bool else [])
    _s2_years = period_params("semantic_scholar", *run.years)
    try:
        # Une position qui ne nomme plus aucune requête de ce tour est oubliée
        # (`resume_within`, audit A1-02) : la source repart du début au lieu de tout
        # sauter et de finir vide.
        _skip = resume_within(run.part_resume(), _s2_queries)
        _total = [run.resume_fetched() if _skip else 0]
        for _s2_bool in _s2_queries:
            _tok, _fetched, _429 = None, 0, 0
            if _skip:
                if _skip.get("q") != _s2_bool:
                    continue
                _tok, _fetched = _skip.get("pos"), int(_skip.get("fetched_part") or 0)
                _skip = {}
            run.asked("semantic_scholar", _s2_bool)
            while _fetched < run.cap_strategy:
                if run.budget_exhausted():
                    break
                _p = {"query": _s2_bool, "fields": _fields, **_s2_years}
                if _tok:
                    _p["token"] = _tok
                _r = run.with_retries(lambda _p=_p: _requests.get(
                    "https://api.semanticscholar.org/graph/v1/paper/search/bulk",
                    params=_p, headers=s2_headers_paced(), timeout=25), "Semantic Scholar", retry_429=False)
                if _r.status_code == 429:
                    run.wait_out_rate_limit(_r, _429, "Semantic Scholar", keyed=bool(s2_key()))
                    _429 += 1
                    continue
                _429 = 0                      # cette page est passée
                _r.raise_for_status()
                _payload = _r.json()
                run.note_total("semantic_scholar", _payload.get("total"))
                _n = len(_payload.get("data") or [])
                count += run.ingest_parsed("semantic_scholar", _parse_semantic_scholar(_payload),
                                        boolean_native=q.s2_native)
                _fetched += _n
                _tok = _payload.get("token")
                if not _tok or _n == 0:
                    break
                _total[0] += _n
                run.note_pos(json.dumps({"q": _s2_bool, "pos": _tok, "fetched_part": _fetched}),
                          _total[0])
                _time.sleep(0.3)
        if not _s2_queries:
            _off, _cap, _429 = 0, min(run.max_results, 1000), 0   # search classique : offset+limit ≤ 1000
            run.asked("semantic_scholar", q.plain_q, f"paper/search (keywords), first {_cap} by relevance")
            while _off < _cap:
                if run.budget_exhausted():
                    break
                _bulk = min(100, _cap - _off)
                _r = run.with_retries(lambda _off=_off, _bulk=_bulk: _requests.get(
                    "https://api.semanticscholar.org/graph/v1/paper/search",
                    params={"query": q.plain_q, "offset": _off, "limit": _bulk, "fields": _fields, **_s2_years},
                    headers=s2_headers_paced(), timeout=20,
                ), "Semantic Scholar", retry_429=False)
                if _r.status_code == 429:
                    run.wait_out_rate_limit(_r, _429, "Semantic Scholar", keyed=bool(s2_key()))
                    _429 += 1
                    continue
                _429 = 0                      # cette page est passée
                _r.raise_for_status()
                _payload = _r.json()
                run.note_total("semantic_scholar", _payload.get("total"))
                _got = len(_payload.get("data") or [])
                count += run.ingest_parsed("semantic_scholar", _parse_semantic_scholar(_payload))
                if _got < _bulk:
                    break
                _off += _bulk
                _time.sleep(0.3)
    except Exception as _e:
        logger.warning(f"Semantic Scholar populate {run.scenario_id}: {_e}")
        run.mark_source_error(_e)
    return ("semantic_scholar", count)

def _fetch_doaj(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    count = 0
    try:
        import urllib.parse as _ulib
        # Une requête, ou le booléen découpé : une notice rendue
        # par deux morceaux n'est comptée qu'une fois, sinon elle gonflerait le compte de
        # DOAJ et les doublons du PRISMA d'une notice que la base n'a rendue qu'une fois.
        _seen: set = set()
        _doaj_queries = list(q.doaj_parts or [q.doaj_q])
        _skip = resume_within(run.part_resume(), _doaj_queries)      # cf. audit A1-02
        _total = [run.resume_fetched() if _skip else 0]
        for _dq in _doaj_queries:
            _page, _fetched = 1, 0
            if _skip:
                if _skip.get("q") != _dq:
                    continue              # morceau déjà lu lors d'un tour précédent
                _page, _fetched = int(_skip.get("pos") or 1), int(_skip.get("fetched_part") or 0)
                _skip = {}
            _asked = run.asked("doaj", _dq)
            while _fetched < run.cap_strategy:
                if run.budget_exhausted():
                    break
                _r = run.with_retries(lambda _asked=_asked, _page=_page: _requests.get(
                    f"https://doaj.org/api/search/articles/{_ulib.quote(_asked, safe='')}",
                    params={"pageSize": 100, "page": _page}, timeout=20,
                ), "DOAJ")
                # DOAJ sert la première page d'un booléen long et répond 502 à toutes les
                # suivantes, quelle que soit la taille de page (reproduit depuis le serveur
                # de production sur HPAI_last ; une requête courte pagine normalement). La
                # raison servie à la carte dit la page et ce qui a été gardé, au lieu d'une
                # URL de 1 300 caractères coupée avant le numéro de page.
                if _r.status_code >= 500 and _page > 1:
                    raise RuntimeError(
                        f"DOAJ : {_r.status_code} à la page {_page} ({_fetched} notices de la "
                        f"première page gardées, {FETCH_RETRY_ATTEMPTS} tentatives) ; l'API ne "
                        f"pagine pas plus loin sur une requête de cette longueur")
                _r.raise_for_status()
                _payload = _r.json()
                _n = len(_payload.get("results") or [])
                if _n == 0:
                    break
                # Le total d'UNE requête ; celui d'un booléen découpé n'est pas la somme
                # des morceaux (ils se recoupent), il n'est donc pas annoncé.
                if not q.doaj_parts:
                    run.note_total("doaj", _payload.get("total"))
                _docs = [d for d in _parse_doaj(_payload) if d.get("external_id") not in _seen]
                _seen.update(d.get("external_id") for d in _docs)
                count += run.ingest_parsed("doaj", _docs, boolean_native=q.doaj_native)
                _fetched += _n
                if _n < 100:
                    break
                _page += 1
                _total[0] += _n
                run.note_pos(json.dumps({"q": _dq, "pos": _page, "fetched_part": _fetched}),
                          _total[0])
                _time.sleep(0.3)
    except Exception as _e:
        logger.warning(f"DOAJ populate {run.scenario_id}: {_e}")
        run.mark_source_error(_e)
    return ("doaj", count)

def _fetch_clinicaltrials(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    count = 0
    try:
        # Une requête, ou le booléen découpé (trop long pour l'URL) : une étude rendue
        # par deux morceaux n'est comptée qu'une fois.
        _ct_seen: set = set()
        _ct_native = q.send_bool or bool(q.ct_parts)
        _ct_queries = list(q.ct_parts or [q.bool_query])
        # Reprise PAR MORCEAU, comme DOAJ : le jeton de page d'un morceau ne vaut rien
        # pour les autres, et il était appliqué à chacun, si bien qu'un booléen découpé
        # reprenait chaque morceau au milieu du premier (audit A2-25, A1-13). Une
        # position qui ne nomme plus aucun morceau est oubliée (audit A1-02).
        _skip = resume_within(run.part_resume(), _ct_queries)
        _total = [run.resume_fetched() if _skip else 0]
        for _ctq in _ct_queries:
            _ct_token, _ct_fetched = None, 0
            if _skip:
                if _skip.get("q") != _ctq:
                    continue              # morceau déjà lu lors d'un tour précédent
                _ct_token = _skip.get("pos") or None
                _ct_fetched = int(_skip.get("fetched_part") or 0)
                _skip = {}
            run.asked("clinicaltrials", _ctq, "query.term")
            while _ct_fetched < run.cap_strategy:
                if run.budget_exhausted():
                    break
                # `countTotal` : le total annoncé, pour que « clinicaltrials 2 000 » au
                # plafond ne se lise pas comme ce que le registre contient.
                _params = {"query.term": _ctq, "pageSize": 100, "format": "json",
                           "countTotal": "true"}
                if _ct_token:
                    _params["pageToken"] = _ct_token
                _r = run.with_retries(lambda _params=_params: _requests.get("https://clinicaltrials.gov/api/v2/studies",
                                                         params=_params, timeout=20), "ClinicalTrials.gov")
                _r.raise_for_status()
                _payload = _r.json()
                if not q.ct_parts:
                    run.note_total("clinicaltrials", _payload.get("totalCount"))
                _n = len(_payload.get("studies") or [])
                if _n == 0:
                    break
                _docs = [d for d in _parse_clinicaltrials(_payload) if d.get("external_id") not in _ct_seen]
                _ct_seen.update(d.get("external_id") for d in _docs)
                count += run.ingest_parsed("clinicaltrials", _docs, boolean_native=_ct_native)
                _ct_fetched += _n
                _ct_token = _payload.get("nextPageToken")
                if not _ct_token:
                    break
                _total[0] += _n
                run.note_pos(json.dumps({"q": _ctq, "pos": _ct_token, "fetched_part": _ct_fetched}),
                          _total[0])
                _time.sleep(0.3)
    except Exception as _e:
        logger.warning(f"ClinicalTrials.gov populate {run.scenario_id}: {_e}")
        run.mark_source_error(_e)
    return ("clinicaltrials", count)

def _fetch_core(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    # CORE exige une clé API (gratuite). Sans clé → source ignorée proprement
    # (comme NCBI_API_KEY : optionnelle, le déploiement reste vert).
    _core_key = os.getenv("CORE_API_KEY")
    if not _core_key:
        logger.info(f"CORE populate {run.scenario_id}: CORE_API_KEY absent - source ignorée.")
        run.mark_source_skipped("no_api_key")
        return ("core", 0)
    count = 0
    try:
        # Une requête, ou la stratégie en morceaux quand un bloc tient un groupe imbriqué
        # (`core_source_parts`) : une notice rendue par deux morceaux n'est comptée qu'une
        # fois. Reprise PAR MORCEAU, comme arXiv.
        _core_seen: set = set()
        _core_queries = list(q.core_parts or [q.core_q])
        # La position nomme la requête : un décalage écrit pour une autre requête (celle
        # d'avant, exclusions comprises) ne vaut rien pour celle-ci, la source repart du début.
        _skip = resume_within(run.part_resume(), _core_queries)
        _total = [run.resume_fetched() if _skip else 0]
        for _i, _cq in enumerate(_core_queries):
            _core_offset, _429 = 0, 0
            if _skip:
                if _skip.get("q") != _cq:
                    continue                  # morceau déjà lu lors d'un tour précédent
                _core_offset = int(_skip.get("pos") or 0)
                _skip = {}
            _asked = run.asked("core", _cq)
            # Le plafond par source vaut pour TOUS les morceaux ensemble, partagé entre ceux
            # qui restent : CORE cherche aussi le texte intégral, et un morceau en annonce
            # des centaines de milliers (« workplace » ET « influenza », 478 986, mesuré le
            # 6 novembre 2026). Ce qu'un petit morceau ne prend pas revient aux suivants.
            _left = run.cap_strategy - _total[0]
            # CORE pages by `offset` up to CORE_OFFSET_MAX records a query, no further (its
            # documentation; `scroll` costs more of its budget): the 10,001st asked for made the
            # whole source an `error` after 10,000 records read. The total CORE announced
            # (`note_total`) says what was left.
            _part_end = min(_core_offset + max(0, -(-_left // (len(_core_queries) - _i))), CORE_OFFSET_MAX)
            while _core_offset < min(run.cap_strategy, _part_end):
                if run.budget_exhausted():
                    break
                _bulk = min(100, min(run.cap_strategy, _part_end) - _core_offset)
                # Dans le corps JSON d'un POST, qu'aucune limite d'URL ne concerne.
                # CORE known to be down (the full-text step's breaker, `core_paused`): one try,
                # not a minute of retries that hold the whole search behind the slowest source.
                _r = run.with_retries(lambda _asked=_asked, _bulk=_bulk, _core_offset=_core_offset: _requests.post(
                    "https://api.core.ac.uk/v3/search/works",
                    headers={"Authorization": f"Bearer {_core_key}"},
                    json={"q": _asked, "limit": _bulk, "offset": _core_offset},
                    timeout=25,
                ), "CORE", retry_429=False, attempts=1 if core_paused() else None)
                _core_note(not _ft_unanswered(_r))
                if _r.status_code == 429:
                    # The call carries the server's key: a 429 is CORE's limit for that key,
                    # waited out as CORE says (`X-RateLimit-Retry-After`).
                    run.wait_out_rate_limit(_r, _429, "CORE", keyed=True)
                    _429 += 1
                    continue
                _429 = 0                      # cette page est passée
                if _r.status_code >= 400:
                    # CORE's own words, not a bare status: "Azure search failed with status
                    # code: 503" is CORE's backend out of capacity, a 400 says what it refused.
                    raise RuntimeError(f"CORE answered {core_error_text(_r)}")
                _payload = _r.json()
                if not q.core_parts:
                    run.note_total("core", _payload.get("totalHits"))
                _n = len(_payload.get("results") or [])
                if _n == 0:
                    break
                _docs = [d for d in _parse_core(_payload) if d.get("external_id") not in _core_seen]
                _core_seen.update(d.get("external_id") for d in _docs)
                count += run.ingest_parsed("core", _docs, boolean_native=q.core_native)
                _core_offset += _bulk
                _total[0] += _n
                run.note_pos(json.dumps({"q": _cq, "pos": _core_offset}), _total[0])
                if _n < _bulk:
                    break
                _time.sleep(0.3)
    except Exception as _e:
        logger.warning(f"CORE populate {run.scenario_id}: {_e}")
        run.mark_source_error(_e)
    return ("core", count)

def _fetch_arxiv(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    count = 0
    try:
        # Une requête, ou le booléen découpé : une notice rendue par deux morceaux n'est
        # comptée qu'une fois.
        _ax_seen: set = set()
        _arxiv_queries = list(q.arxiv_parts or [q.arxiv_q])
        _skip = resume_within(run.part_resume(), _arxiv_queries)     # cf. audit A1-02
        _total = [run.resume_fetched() if _skip else 0]
        for _axq in _arxiv_queries:
            _ax_start = 0
            if _skip:
                if _skip.get("q") != _axq:
                    continue
                _ax_start = int(_skip.get("pos") or 0)
                _skip = {}
            _asked = run.asked("arxiv", _axq)
            while _ax_start < run.cap_strategy:
                if run.budget_exhausted():
                    break
                _bulk = min(100, run.cap_strategy - _ax_start)
                _r = run.with_retries(lambda _asked=_asked, _ax_start=_ax_start, _bulk=_bulk: _requests.get(
                    "http://export.arxiv.org/api/query",
                    params={"search_query": _asked, "start": _ax_start, "max_results": _bulk},
                    timeout=25,
                ), "arXiv", min_wait=3.0)   # arXiv demande ≥3 s entre requêtes, retries compris
                _r.raise_for_status()
                if not q.arxiv_parts:
                    run.note_total("arxiv", _parse_arxiv_total(_r.text))
                _page_docs = _parse_arxiv(_r.text)
                if not _page_docs:
                    break
                _docs = [d for d in _page_docs if d.get("external_id") not in _ax_seen]
                _ax_seen.update(d.get("external_id") for d in _docs)
                count += run.ingest_parsed("arxiv", _docs, boolean_native=q.arxiv_native)
                if len(_page_docs) < _bulk:
                    break
                _ax_start += _bulk
                _total[0] += len(_page_docs)
                run.note_pos(json.dumps({"q": _axq, "pos": _ax_start}), _total[0])
                _time.sleep(3)      # arXiv demande ≥3 s entre requêtes
            if q.arxiv_parts:
                _time.sleep(3)
    except Exception as _e:
        logger.warning(f"arXiv populate {run.scenario_id}: {_e}")
        run.mark_source_error(_e)
    return ("arxiv", count)

def _fetch_openaire(run: FederationRun) -> tuple[str, int]:
    q = run.queries
    count = 0
    # Migration vers l'API Graph v2 : l'ancien /search/publications a été RETIRÉ le
    # 2026-05-31. `search=` accepte AND/OR/NOT + parenthèses + guillemets, mais QUATRE
    # opérateurs au plus (mesuré en production). Pagination par CURSEUR.
    # Sa propre réduction, bornée à OPENAIRE_MAX_OPERATORS opérateurs (calculée avec les
    # autres requêtes, plus haut) ; jamais « native » : ses notices sont ré-appariées
    # en local contre le booléen entier.
    _oa_q, _oa_native = q.openaire_q, False
    # Le booléen ENTIER en morceaux de quatre opérateurs au plus
    # (`q.openaire_parts`, quand il en faut SPLIT_MAX_PARTS au plus). Leur union est le
    # booléen : ces notices-là sont natives ; la réduction, elle, ne l'est jamais.
    if q.openaire_parts:
        _oa_native = True
    try:
        _oa_seen: set = set()
        _oa_years = period_params("openaire", *run.years)
        _openaire_queries = list(q.openaire_parts or [_oa_q])
        _skip = resume_within(run.part_resume(), _openaire_queries)  # cf. audit A1-02
        _total = [run.resume_fetched() if _skip else 0]
        for _oaq in _openaire_queries:
            _cursor, _fetched = "*", 0
            if _skip:
                if _skip.get("q") != _oaq:
                    continue
                _cursor = _skip.get("pos") or "*"
                _fetched = int(_skip.get("fetched_part") or 0)
                _skip = {}
            run.asked("openaire", _oaq, "search")
            while _fetched < run.cap_strategy:
                if run.budget_exhausted():
                    break
                _r = run.with_retries(lambda _oaq=_oaq, _cursor=_cursor: _requests.get(
                    "https://api.openaire.eu/graph/v2/researchProducts",
                    params={"search": _oaq, "pageSize": 50, "cursor": _cursor, **_oa_years},
                    headers={"Accept": "application/json"}, timeout=25,
                ), "OpenAIRE")
                _r.raise_for_status()
                _payload = _r.json()
                # Le total qu'OpenAIRE annonce pour sa requête : un « 0 » de la carte se lit
                # alors contre lui. Pas celui de morceaux, qui se recoupent.
                if not q.openaire_parts:
                    run.note_total("openaire", (_payload.get("header") or {}).get("numFound"))
                _page_docs = _parse_openaire_graph(_payload)
                _docs = [d for d in _page_docs if d.get("external_id") not in _oa_seen]
                _oa_seen.update(d.get("external_id") for d in _docs)
                count += run.ingest_parsed("openaire", _docs, boolean_native=_oa_native)
                _fetched += len(_page_docs)
                _next = (_payload.get("header") or {}).get("nextCursor")
                if not _page_docs or not _next or _next == _cursor:
                    break
                _cursor = _next
                _total[0] += len(_page_docs)
                run.note_pos(json.dumps({"q": _oaq, "pos": _cursor, "fetched_part": _fetched}),
                          _total[0])
                _time.sleep(0.5)
    except Exception as _e:
        logger.warning(f"OpenAIRE (Graph API v2) populate {run.scenario_id}: {_e}")
        run.mark_source_error(_e)
    return ("openaire", count)


#: Les fetchers de la fédération, dans l'ordre où la recherche les lance.
FETCHERS = (
    _fetch_pubmed, _fetch_openalex, _fetch_crossref,
    _fetch_europepmc, _fetch_preprints,
    _fetch_semantic_scholar, _fetch_doaj, _fetch_clinicaltrials, _fetch_core,
    _fetch_arxiv, _fetch_openaire,
)


def _pubmed_written_by_model(strategy: object) -> bool:
    """Is the PubMed variant of this strategy the MODEL's (a natural-language question it
    translated), and not the reviewer's strategy? A pasted strategy is `general` and
    `pubmed` at once, character for character (`_finish_strategy`); a stored strategy from
    before `input_kind` is told by that alone. PURE."""
    if not isinstance(strategy, dict):
        return False
    if str(strategy.get("input_kind") or "").strip().lower() == "boolean":
        return False
    if strategy.get("pubmed_by") == "reviewer":        # written, or read again and kept, by a person
        return False
    pubmed = str(strategy.get("pubmed") or "").strip()
    return bool(pubmed) and pubmed != str(strategy.get("general") or "").strip()


def _run_user_scenario_populate(
    scenario_id: str,
    query: str,
    filters: dict,
    # LE plafond par source de l'application, et non 500 : chaque appelant passait
    # LIVE_MAX_PER_SOURCE, et un appelant nouveau qui l'aurait omis aurait reçu, en
    # silence, un corpus quatre fois plus petit par source.
    max_results: int = LIVE_MAX_PER_SOURCE,
    _pipeline_callback=None,
    include_live: bool = True,
    lang: str | None = None,
    force_live: bool = False,
    auto_pipeline: bool = True,
    watch: bool = False,
    by: str | None = None,
) -> int:
    """
    Construit le corpus d'un scénario = résultat de la REQUÊTE BOOLÉENNE sur
    (base locale ∪ articles récupérés en direct). Les sources live ne servent qu'à
    ENRICHIR la base ; l'appartenance au corpus est ensuite décidée UNIQUEMENT par
    la correspondance booléenne (_boolean_corpus_ids) - la même que la recherche.
    Plafond : LIVE_MAX_PER_SOURCE articles par source. include_live=False = base
    locale seulement. Retourne le nombre total d'articles ingérés.

    Toute recherche est EXHAUSTIVE (la recherche « standard », qui gardait les notices les
    plus pertinentes de chaque base, a été retirée : avec le plafond de production, elle ne
    différait plus que par ce qu'elle laissait de côté). Chaque base qui applique le booléen
    renvoie TOUT ce qu'elle apparie (jusqu'à EXHAUSTIVE_MAX_PER_SOURCE, ou
    LIVE_MAX_PER_SOURCE s'il est plus haut : un garde-fou, non un échantillon), avec le
    budget EXHAUSTIVE_FEDERATION_BUDGET (POPULATE_FEDERATION_BUDGET s'il est plus long) ;
    Crossref, qui classe des mots-clés au lieu d'appliquer le booléen et dont la liste
    complète est l'index entier, garde ses RANKED_PASS_MAX plus pertinentes ; OpenAlex rend
    toutes ses correspondances sur titre et résumé (sa recherche par défaut lit le texte
    intégral : 43 181 notices sur la question HPAI, contre 1 648 pour PubMed), plus ses
    RANKED_PASS_MAX meilleures correspondances en texte intégral ; DOAJ reçoit le booléen
    entier découpé en requêtes courtes, qu'elle sait paginer, et chaque base que la longueur
    d'URL ou le nombre d'opérateurs limite (OpenAlex, ClinicalTrials.gov, arXiv, OpenAIRE)
    le reçoit découpé de même au lieu de sa forme réduite, quand il tient en
    SPLIT_MAX_PARTS requêtes.
    `auto_pipeline=False` : ne pas enchaîner le pipeline complet après la recherche.
    `watch=True` : la recherche hebdomadaire de la veille (living_review_scheduler.py). Elle
    est la même, à deux choses près : sa carte PRISMA dit qu'elle vient de la veille
    (`living_watch`), sans ajouter de tour à la somme des recherches de la revue (chaque
    semaine réidentifierait les mêmes notices), et elle ne précalcule ni le clustering ni le
    graphe (leurs résumés sont des appels au modèle : ils se calculent à l'ouverture).
    """
    from .relevance import _backfill_title_abstract_chunks, _run_semantic_rerank_inline  # lazy: relevance is loaded after this module
    from .relevance import empty_scoring_reason  # lazy, like the line above
    # NB : sur Python <3.11, as_completed() lève concurrent.futures.TimeoutError,
    # qui n'EST PAS le TimeoutError natif. On l'importe explicitement pour pouvoir
    # l'attraper (cf. bloc fédération plus bas).
    from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as _FuturesTimeout

    # Plafond par source identique pour recherche et corpus (déterminisme).
    max_results = min(max_results, LIVE_MAX_PER_SOURCE)
    # Une seule recherche, exhaustive : le plafond des bases qui appliquent le booléen est
    # un garde-fou. Le mode reste écrit sur la carte PRISMA et dans la clé du cache des
    # sources, où les recherches standard d'avant gardent le leur.
    _search_mode = "exhaustive"
    _cap_strategy = max(int(max_results), EXHAUSTIVE_MAX_PER_SOURCE)
    # Les passages classés par pertinence (Crossref, le texte intégral d'OpenAlex) gardent
    # leur plafond propre, quel que soit `max_results` : cf. RANKED_PASS_MAX.
    _cap_ranked = max(1, min(int(max_results), RANKED_PASS_MAX))
    _fed_budget = max(POPULATE_FEDERATION_BUDGET, EXHAUSTIVE_FEDERATION_BUDGET)
    # Recherche SANS préprints (filtre `exclude_preprints` du scénario) : les serveurs de
    # préprints ne sont pas interrogés, PubMed et Europe PMC les excluent dans la requête,
    # et ceux que rendent les autres bases sont retirés du corpus avant le screening.
    _no_preprints = excludes_preprints(filters)
    _preprints_at_source: list[str] = []
    # L'état que la fédération partage avec les fils de ses sources (`FederationRun`) : le
    # budget, les compteurs et les issues par source, les positions de lecture, les liens au
    # corpus et leur gel. L'assemblage qui la suit lit ses compteurs sous les noms qu'ils
    # avaient quand ils étaient des cellules de cette fonction.
    fed = FederationRun(scenario_id, max_results=max_results, cap_strategy=_cap_strategy,
                        cap_ranked=_cap_ranked, no_preprints=_no_preprints,
                        epmc_full_text=searches_epmc_full_text(filters),
                        pipeline_callback=_pipeline_callback, years=pubmed_year_bounds(filters))
    # Ce que la carte PRISMA doit dire de ce run, source par source : interrogée sur titre
    # et résumé seulement, gardée dans un ordre qui n'est pas la pertinence, ou interrogée
    # avec le booléen découpé.
    _title_abstract_sources = fed.title_abstract_sources
    _unranked_sources: set[str] = set()
    _split_queries = fed.split_queries

    if _pipeline_callback is None:
        # L'horodatage que le lanceur a posé survit à cette réinitialisation : la garde
        # d'inactivité (POPULATE_STALE_S, api/scenarios.py) lit `started_at` et `heartbeat`
        # sur cette entrée. Remplacée sans eux, une recherche figée avant son premier
        # signe de vie restait « en cours » pour toujours (audit A1-19).
        _launched_at = (_user_scenario_populate_jobs.get(scenario_id) or {}).get("started_at")
        _user_scenario_populate_jobs[scenario_id] = {
            "status": "running", "ingested": 0, "errors": 0, "total_found": 0,
            "started_at": _launched_at or _time.time(), "heartbeat": _time.time(),
            # `phase` reflète l'ÉTAPE RÉELLE du backend (et non un minuteur côté
            # client) : local → federation → scoring → rerank → done. `rerank_status`
            # suit le cross-encoder qui tourne en arrière-plan après l'affichage.
            "phase": "local", "rerank_status": "idle",
            "search_mode": _search_mode,
            "exclude_preprints": _no_preprints,
            "sources": source_counters(),
        }

    def _set_phase(_phase: str, **extra):
        """Met à jour la phase réelle du job (no-op pour le pipeline complet)."""
        if _pipeline_callback is None:
            job = _user_scenario_populate_jobs.get(scenario_id)
            if job is not None:
                job["phase"] = _phase
                job.update(extra)

    _counter_lock = fed.lock
    _bool_native_ids = fed.bool_native_ids
    _ident_records = fed.ident_records
    _ident_docs = fed.ident_docs
    _corpus_lock = fed.corpus_lock
    _run_links = fed.run_links
    _fetcher_errors = fed.fetcher_errors
    _fetcher_skipped = fed.fetcher_skipped
    _fetcher_cut = fed.fetcher_cut
    _fetch_pos = fed.fetch_pos
    _resume_state = fed.resume_state
    _no_cache = fed.no_cache
    _source_totals = fed.source_totals
    _fetcher_totals = fed.fetcher_totals
    _year_slices = fed.year_slices
    _year_slices_capped = fed.year_slices_capped
    # UNE RECHERCHE QUI DÉPLACE LE SOUS-ENSEMBLE PERTINENT LE DATE, comme les autres chemins
    # qui le déplacent. Elle ne le faisait pas, et c'est le plus gros mouvement de tous :
    # mesuré sur la revue exposition COVID, la reprise a porté le corpus de 86 716 à 112 182
    # liens sans que `corpus_moved_at` bouge. Chacune de ses écritures de liens (ceux de la
    # base locale et des sources booléennes-natives posés en route, le gel, la dédup) date
    # SON mouvement dans sa transaction (`date_own_move`), lu sur ses propres lignes : un
    # article qui entre dans la porte ou en sort. Un lien posé sans score reste dehors sous
    # un seuil non nul et ne date rien ; comparer l'ensemble BRUT des liens rendait
    # « périmés » tous les résultats payés à chaque recherche (audit A3-18), et ceux qui
    # entrent par leur score, le passage de scoring les date. Elle comparait ensuite le
    # sous-ensemble à une empreinte relevée à son départ, si bien que son gel, des minutes
    # plus tard, datait aussi ce qu'une inclusion à la main ou un score avait déplacé, et
    # déjà daté, pendant la fédération : les actions payées entre les deux lisaient
    # « périmées » (revue de WP-13). Ce témoin passe à [True] quand une de ses dates n'a pas
    # pu s'écrire, et le filet (`date_left_undated`) la rattrape.
    _move_undated = fed.move_undated

    def _scenario_gone() -> bool:
        """Le scénario a-t-il été supprimé pendant cette recherche ? Le drapeau de ce
        processus d'abord, puis la base, qu'une autre instance de l'API a pu modifier."""
        return scenario_deleted(scenario_id) or not scenario_row_exists(scenario_id)

    def _stop_for_deleted_scenario(where: str) -> int:
        """La recherche d'un scénario supprimé s'arrête : plus aucun lien, même d'une page
        tardive d'une source lente, ce qu'elle a écrit entre-temps est effacé, et son job
        le dit (audit A4-19)."""
        with fed.corpus_lock:
            # Ce qui attendait d'être lié ne l'est pas : il n'y a plus de scénario.
            fed.pending_links.clear()
            fed.frozen = True
        _removed = clean_after_deleted_scenario(scenario_id)
        if _pipeline_callback is None:
            _user_scenario_populate_jobs[scenario_id] = {
                **(_user_scenario_populate_jobs.get(scenario_id) or {}),
                "cancelled": True,
                "message": "Scénario supprimé pendant la recherche : arrêtée.",
                "status": "cancelled", "phase": "cancelled",
            }
        logger.info(f"Populate {scenario_id}: scénario supprimé ({where}), recherche arrêtée ; "
                    f"lignes effacées : {sum(_removed.values()) if _removed else 0}")
        return 0

    # Le corpus tel qu'il est AVANT cette recherche, relevé avant qu'elle ne lie quoi que
    # ce soit. Une fédération qui n'aboutit pas (une source en échec, ou coupée par le
    # budget) ne dit rien des liens qu'elle n'a pas ramenés : l'assemblage final garde
    # alors ceux-ci, et seulement ceux-ci (les liens que cette recherche a posés en route
    # restent soumis à sa propre requête).
    _previous_links: list[int] | None = None
    try:
        with engine.connect() as _plc:
            _previous_links = [int(x) for x in _plc.execute(text(
                "SELECT document_id FROM article_scenarios WHERE scenario_id = :sid"),
                {"sid": scenario_id}).scalars().all()]
    except Exception as _e_prev:
        logger.warning(f"Populate {scenario_id}: corpus précédent non relevé ({_e_prev})")

    # ── Étape 0 : Linking depuis la base locale (séquentiel, rapide) ─────────
    # Le CORPUS est défini par une correspondance LEXICALE (requête booléenne),
    # indépendante du seuil sémantique : base locale ∪ nouvelles références live.
    # Le seuil sémantique n'intervient QUE dans la page scénario pour sélectionner
    # le sous-ensemble pertinent (_get_above_threshold_articles).
    local_linked = 0
    # Lié ICI et non dans le try : les chiffres PRISMA, écrits bien plus bas dans un AUTRE
    # bloc, les lisent. Assignés seulement dans le try, une exception avant leur ligne les
    # laissait non liés, et le NameError, avalé par le try du bloc PRISMA, faisait sauter
    # l'enregistrement des chiffres sans trace.
    _kw_fallback: list[str] = []
    # Les compteurs par source au gel du corpus (cf. le bloc du gel) ; None tant qu'il n'a
    # pas eu lieu, et alors le statut final relit le dict vivant, comme avant.
    _sources_snapshot: dict | None = None
    _plain_q = query
    # Lié ICI, hors du try, pour la même raison que les suivants : la clé du cache des
    # sources le lit, bien plus bas et dans un AUTRE bloc. Le try l'assigne aussitôt, mais
    # un NameError y serait avalé et la recherche écrirait son cache sous une clé qui
    # n'existe pas.
    _boolean = query
    _fallback_q = query
    _openaire_q = query
    _fallback_queries: dict[str, str] = {}
    # Liés ICI, hors du try, pour la même raison que `_kw_fallback` : les fetchers les lisent.
    _doaj_parts: list[str] = []                 # DOAJ : le booléen découpé
    # Les autres bases que l'URL limite : le booléen découpé.
    _openalex_parts: list[str] = []
    # Ce qu'OpenAlex reçoit et par quel paramètre (`openalex_source_query`, que le plan, le
    # panneau en direct et la carte PRISMA lisent aussi). Mots-clés par défaut.
    _oa_plan: dict = {"how": "keywords", "sent": [_plain_keywords(query) or query], "param": "search",
                      "native": False}
    _ct_parts: list[str] = []
    _arxiv_parts: list[str] = []
    # CORE : sa requête en une fois, ou en morceaux quand un bloc tient un groupe imbriqué,
    # que son moteur lirait seul (`core_source_parts`).
    _core_parts: list[str] = []
    # Europe PMC et sa facette préprints : la requête entière, ou le booléen en morceaux
    # quand leur moteur ne la finirait pas (`europepmc_source_parts`).
    _epmc_parts: list[str] = []
    _openaire_parts: list[str] = []             # chaque morceau ≤ OPENAIRE_MAX_OPERATORS opérateurs
    _s2_bool_q: list = [None]                   # la forme bulk de Semantic Scholar, ou None
    _s2_parts: list[str] = []                   # son booléen découpé, union = le booléen
    _s2_native: list = [True]                   # faux dès que sa requête est réduite
    _s2_reduced: list = [False]                 # ce que la carte doit dire de cette source
    # Les facettes OU qu'aucune base n'a reçues (requête trop longue), et la correspondance
    # locale qui aurait atteint sa borne : dits dans les chiffres de la recherche.
    _facets_skipped: list[str] = []
    _local_capped = [False]
    # Le plafond RÉELLEMENT appliqué à une source quand il diffère du plafond commun :
    # l'endpoint classique de Semantic Scholar (offset + limit ≤ 1 000).
    _source_caps_run: dict[str, int] = {}
    # PubMed : sa requête AVANT les bornes d'années et l'exclusion des préprints, et ces
    # bornes. Le découpage par années (au-delà de 10 000 notices) réécrit la requête tranche
    # par tranche à partir d'elles. Liés ici, hors du try, parce que `_fetch_pubmed` les lit.
    _pubmed_base = query
    _pubmed_years = pubmed_year_bounds(filters)
    # Ce que la préparation qui suit assigne dans son try, et que les fetchers lisent : sans
    # valeur (`UNPLANNED`) tant qu'elle ne l'a pas atteint, et alors absent de ce que
    # chaque source reçoit (`SourceQueries`).
    _pubmed_q = _epmc_base = _send_bool = _bool_query = UNPLANNED
    # PubMed : la variante que le modèle a écrite (une question traduite), et la requête
    # qui la remplace si elle trouve moins que la stratégie générale seule
    # (`pubmed_fallback_query`).
    _pubmed_by_model: list = [False]
    _pubmed_fallback: dict | None = None
    # A literature review keeps only what the databases returned for this search, never
    # the library's own matches (`databases_only`, api/scenario_store.py).
    try:
        with engine.connect() as _kc:
            _kind = _kc.execute(text("SELECT kind FROM user_scenarios WHERE id = :sid"),
                                {"sid": scenario_id}).scalar()
    except Exception as _ke:                                  # noqa: BLE001 - the filters decide
        logger.warning(f"Populate {scenario_id}: kind unreadable ({_ke})")
        _kind = None
    _db_only = databases_only(filters, _kind, include_live)
    if _db_only:
        logger.info(f"Populate {scenario_id}: databases only, the library adds nothing of its own")
    _core_q = _core_native = _arxiv_q = _arxiv_native = _doaj_q = _doaj_native = UNPLANNED

    try:
        # Le corpus = résultat de la REQUÊTE BOOLÉENNE (générée par LLM). On
        # récupère search_strategy.general ; à défaut on la génère depuis la requête.
        _boolean = query
        _pubmed_q = query
        # Recherche multi-sous-requêtes : l'appartenance au corpus est l'union /
        # l'intersection des ensembles locaux de chaque sous-requête. La fédération
        # live part de la stratégie booléenne de la facette principale, pliée ensuite avec
        # chaque autre facette (ci-dessous) ; elle ne fait qu'ENRICHIR la base,
        # l'appartenance est recalculée après.
        _sub_queries: list[dict] = []
        _combinator = "union"
        _strat_kept: dict = {}
        try:
            with engine.connect() as _sc:
                _srow = _sc.execute(text(
                    "SELECT search_strategy, sub_queries, combinator FROM user_scenarios WHERE id = :sid"),
                    {"sid": scenario_id}).mappings().first()
            _strat = _srow["search_strategy"] if _srow else None
            if isinstance(_strat, dict):
                _strat_kept = {k: _strat.get(k) for k in ("input_kind", "pubmed_by", "edited_at", "edited_by")}
            _sub_queries = _normalize_sub_queries(_srow["sub_queries"]) if _srow else []
            if _srow and _srow["combinator"] in ("union", "intersection"):
                _combinator = _srow["combinator"]
            if isinstance(_strat, dict) and not _strategy_is_degraded(_strat, query):
                _boolean = _strat["general"]
                _pubmed_q = _strat.get("pubmed") or _strat["general"]
                _pubmed_by_model[0] = _pubmed_written_by_model(_strat)
            else:
                # Absent ou dégradé (cache empoisonné pendant une panne quota) → régénérer.
                # Une stratégie saisie reste la requête saisie : une correction proposée
                # n'est jamais appliquée ici, ni enregistrée (l'écran de recherche la propose).
                _gen = _generate_search_strategy(query)
                _boolean = _gen.get("general") or query
                _pubmed_q = _gen.get("pubmed") or _boolean
                _pubmed_by_model[0] = _pubmed_written_by_model(_gen)
                if not _strategy_is_degraded(_gen, query):
                    with engine.begin() as _sc2:
                        _sc2.execute(text("UPDATE user_scenarios SET search_strategy = CAST(:s AS jsonb) WHERE id = :id"),
                                     {"s": json.dumps(_strategy_to_store(_gen)), "id": scenario_id})
        except Exception as _be:
            logger.warning(f"Populate {scenario_id} boolean strategy: {_be}")
        # La question sur laquelle les deux scores jugeront, écrite UNE FOIS, et seulement
        # pour un scénario qui ne porte encore aucun score (cf. `ensure_scoring_question`,
        # api/relevance.py) : la stratégie dit quels articles entrent, la phrase dit
        # comment ils sont ordonnés. Ici parce que c'est le seul moment où un scénario a
        # sa stratégie et pas encore de score. Jamais bloquante, jamais payante deux fois.
        try:
            from .relevance import ensure_scoring_question  # lazy: relevance vient après
            # La requête TELLE QUE SAISIE, et non le booléen fédéré : une stratégie collée
            # est la requête au caractère près, et une question posée en langage naturel
            # EST déjà la question. La régénérer depuis sa traduction booléenne ferait un
            # aller-retour qui ne peut que perdre ce que le relecteur a écrit.
            # Multi-facettes : TOUTES les facettes avec leurs opérateurs, l'expression que
            # l'écran montre. `query` n'est que la première : la revue MPOX de l'ISS (quatre
            # facettes jointes par ET) a reçu une question sur la perception du risque et
            # les comportements sexuels, sans MPOX ni transmission, et chaque article a été
            # classé contre elle.
            ensure_scoring_question(scenario_id, _combined_query_text(query, _sub_queries, _combinator))
        except Exception as _qe:                             # noqa: BLE001 - jamais bloquant
            logger.warning(f"Populate {scenario_id} question de scoring: {_qe}")
        # Les autres facettes d'une recherche multi-facettes, pliées dans les requêtes live
        # avec leur opérateur, dans l'ordre du fold (`_fold_facets_for_federation`) : une
        # facette OU élargit (« principal OR facette »), une facette ET restreint
        # (« principal AND facette »), et les bases reçoivent la recherche entière au lieu
        # de la première facette seule, tronquée à leur plafond. Les notices restent
        # ré-appariées localement dès qu'une facette est ET (`_facets_intersect`). Le plan
        # et le panneau en direct plient de même, sans le modèle (`_federated_queries`).
        if _sub_queries:
            try:
                _boolean, _pubmed_q, _n_facets = _fold_facets_for_federation(
                    _boolean, _pubmed_q, _sub_queries, _combinator, skipped=_facets_skipped)
                if _n_facets:
                    logger.info(f"Populate {scenario_id}: fédération pliée avec {_n_facets} facette(s) - "
                                f"{_boolean[:160]!r}")
            except Exception as _we:                      # noqa: BLE001
                logger.warning(f"Populate {scenario_id} facettes: {_we}")
        # Variante par type de source (comme le font déjà les _live_fetch_*) :
        #  - _pubmed_q : booléen MeSH → sources proxyfiées PubMed (eutils)
        #  - _boolean  : booléen général → API qui acceptent les opérateurs (EuropePMC)
        #  - _plain_q  : mots-clés simples (sans opérateurs ni '?') → OpenAlex / Crossref / preprints
        # CORRECTIF : auparavant TOUTES les sources recevaient la requête BRUTE en
        # langage naturel (avec le '?'), d'où OpenAlex 400 et booléens Cochrane/
        # PROSPERO malformés → 0 article récupéré en direct.
        _plain_q = _plain_keywords(_boolean) or _plain_keywords(query) or query
        # ── Routage BOOLÉEN par source (docs vérifiées 2026) ────────────────────────
        # Beaucoup d'API acceptent un vrai booléen (AND/OR/NOT + parenthèses + guillemets),
        # pas seulement PubMed/EuropePMC : OpenAlex, DOAJ, CORE, ClinicalTrials, arXiv. On
        # leur envoie donc le booléen PORTABLE (tags de champ PubMed retirés) au lieu de
        # mots-clés aplatis, et on les traite en SOURCE-UNION. Repli mots-clés si pas de vrai
        # booléen (mode dégradé) ou si l'URL dépasse ~4 Ko (limite OpenAlex).
        # Europe PMC et ses preprints : SANS les tags de champ de PubMed, qu'elle apparie
        # comme du texte. 2 398 notices sans tags contre 3 avec, mesure faite sur la sonde
        # de production : les tags coutaient 99,9 % du rappel de cette source. Écrite par
        # `europepmc_source_query` (`epmc_query`), que le plan et le panneau lisent aussi.
        # Europe PMC répond 503 à une requête que son moteur ne finit pas en dix secondes,
        # dans une URL comme dans un corps : au-delà d'EPMC_MAX_QUERY_CHARS, le booléen en
        # morceaux dont l'union est le booléen, chacun restreint ou non aux préprints au
        # moment de partir (`epmc_wrap`). Un seul morceau : la même requête, plus courte
        # une fois rendue (doublons repliés, étoiles hors des phrases).
        _epmc_base = europepmc_source_query(_boolean)
        _epmc_parts[:] = europepmc_source_parts(_boolean)
        if len(_epmc_parts) > 1:
            _epmc_sent = [epmc_wrap(_p, full_text=fed.epmc_full_text) for _p in _epmc_parts]
            _split_queries["europepmc"] = list(_epmc_sent)
            if not _no_preprints:
                _split_queries["preprints"] = list(_epmc_sent)
        # Lu comme la recherche le lit (apostrophes, parenthèses orphelines), sans les tags.
        _portable_bool = _portable_boolean(_boolean)
        _bool_is_real = bool(_portable_bool) and _looks_boolean(_portable_bool)
        # La forme PROPRE du booléen entier pour les API qui le reçoivent dans une URL
        # (OpenAlex, DOAJ, CORE, ClinicalTrials.gov) : rendue depuis l'arbre, guillemets
        # normalisés, sans étoile de troncature, exclusions comprises. Sur HPAI_last,
        # OpenAlex et DOAJ répondaient 400 au booléen portable recopié tel quel
        # (« "occupational*" », « "farm worker*" »), CORE et ClinicalTrials.gov l'acceptaient.
        _clean_bool = _clean_boolean(_portable_bool) if _bool_is_real else ""
        # La limite d'URL se mesure sur la requête ENCODÉE (URL_QUERY_MAX_ENCODED) : 1 200
        # caractères en clair n'en disaient rien, les guillemets et les parenthèses y
        # prenant trois octets chacun.
        _send_bool = bool(_clean_bool) and _url_encoded_len(_clean_bool) <= URL_QUERY_MAX_ENCODED
        # Au-delà de la limite (ou devant un NOT, pour arXiv) : la requête RÉDUITE, pas
        # huit mots. Même arbre, chaque bloc OU tronqué à ses premiers termes, les
        # exclusions retirées, jusqu'à tenir sous la limite. Le sac de mots perdait la
        # structure et chaque moteur en faisait autre chose, mesuré sur le premier run de
        # production après #326 : arXiv et CORE le lisaient en OU (2 000 notices chacun,
        # sur « exposure » ou « virus », toutes hors requête), OpenAlex, DOAJ et
        # ClinicalTrials.gov en ET de huit mots dont des variantes qui s'excluent
        # (« h5n1 » ET « h7n9 »). Les notices de ces sources restent ré-appariées en local
        # contre le booléen entier (boolean_native=False) ; le sac de mots ne sert plus
        # qu'à Crossref (texte libre) et quand il n'y a pas de booléen du tout.
        _short_bool = (_shorten_boolean(_portable_bool, URL_QUERY_MAX_ENCODED, measure=_url_encoded_len)
                       if _bool_is_real else "")
        _fallback_q = _short_bool or _plain_q
        _bool_query = _clean_bool if _send_bool else _fallback_q          # OpenAlex/DOAJ/CT
        # CORE reçoit sa requête dans le CORPS d'un POST JSON : aucune limite d'URL ne la
        # concerne. Son moteur lit un groupe qui en contient un autre comme son DERNIER
        # élément seul : il reçoit donc la stratégie en groupes plats, phrases entre
        # guillemets (`core_source_query`), et un groupe imbriqué dans un bloc part en
        # requête à part (`core_source_parts`), l'union des requêtes étant la stratégie.
        # Sans ses exclusions : un bloc NOT lui faisait répondre 0. Ses notices sont donc
        # ré-appariées contre la vraie stratégie, exclusions comprises (non natives), et la
        # carte montre la forme envoyée.
        _core_bool = core_source_query(_boolean) if _bool_is_real else ""
        _core_q, _core_native = (_core_bool, False) if _core_bool else (_bool_query, False)
        _core_parts[:] = core_source_parts(_boolean) if _bool_is_real else []
        if _core_parts:
            _split_queries["core"] = list(_core_parts)
        _arxiv_q, _arxiv_native = f"all:{_plain_q}", False                # arXiv : syntaxe dédiée
        if _bool_is_real:
            try:
                _ax = _boolean_to_arxiv(_parse_boolean_ast(_tokenize_boolean(_portable_bool)))
                if _ax and _url_encoded_len(_ax) <= URL_QUERY_MAX_ENCODED:
                    _arxiv_q, _arxiv_native = _ax, True
                else:
                    _ax_short = _shorten_boolean(_portable_bool, URL_QUERY_MAX_ENCODED,
                                                 render=_boolean_to_arxiv, measure=_url_encoded_len)
                    if _ax_short:
                        _arxiv_q = _ax_short
                    # Le booléen entier en morceaux qui tiennent dans l'URL, au lieu de
                    # synonymes en moins (impossible devant un NOT, qu'arXiv ne sait pas
                    # écrire seul).
                    if _ax:
                        _ax_parts = _split_boolean(_portable_bool, URL_QUERY_MAX_ENCODED,
                                                   render=_boolean_to_arxiv, measure=_url_encoded_len)
                        if _ax_parts:
                            _arxiv_parts[:] = _ax_parts
                            _arxiv_native = True
                            _split_queries["arxiv"] = list(_ax_parts)
            except Exception:
                pass
        # Booléen trop long pour l'URL : OpenAlex et ClinicalTrials.gov le reçoivent découpé
        # en requêtes dont l'union est le booléen (exclusions attachées à chaque morceau),
        # comme DOAJ, au lieu de sa forme réduite. Leurs notices sont alors natives. Au-delà
        # de SPLIT_MAX_PARTS morceaux, la forme réduite reste.
        if _bool_is_real and _clean_bool and not _send_bool:
            _url_parts = _split_boolean(_portable_bool, URL_QUERY_MAX_ENCODED, measure=_url_encoded_len)
            if _url_parts:
                _ct_parts[:] = _url_parts
                _split_queries["clinicaltrials"] = list(_url_parts)
        # OpenAlex refuse aussi une requête de TROP D'OPÉRATEURS, même courte : le morceau de
        # 60 opérateurs du scénario T2.4 exposition/transmission (400), quand ceux de 23 à 47
        # passaient. Ses morceaux sont donc bornés en longueur ET en opérateurs, et un booléen
        # qui tient dans l'URL mais dépasse OPENALEX_MAX_OPERATORS est découpé lui aussi.
        # Ce qu'OpenAlex reçoit (entier, en morceaux, réduit ou en mots-clés) et par quel
        # paramètre est écrit par UNE fonction, `openalex_source_query`, que le plan, le
        # panneau en direct et la carte PRISMA lisent aussi (audit A2-04, A2-13) : le plan
        # montrait une réduction bornée en opérateurs que la recherche n'envoyait jamais.
        _oa_plan.update(openalex_source_query(_boolean, plain=_plain_q))
        if _oa_plan["how"] == "parts":
            _openalex_parts[:] = _oa_plan["sent"]
            _split_queries["openalex"] = list(_oa_plan["sent"])
        # Les sources qui n'ont PAS reçu le booléen entier, à DIRE : PRISMA-S demande la
        # stratégie réellement soumise à chaque base, et le tableau d'identification
        # présentait leurs notices comme le produit d'une recherche booléenne. Un booléen
        # portable de plus de 1 200 caractères y basculait les six sources ci-dessous en
        # silence.
        # OpenAIRE n'accepte que QUATRE opérateurs logiques (« Too many logical operators
        # found. Max allowed is 4 », mesuré en production : 48 sur la requête recommandée,
        # 95 sur la requête HPAI entière). Toute stratégie booléenne lui valait donc un 400
        # depuis la migration vers l'API Graph v2 : elle reçoit sa propre réduction, bornée
        # en opérateurs, et ses notices sont ré-appariées en local.
        _openaire_q = (_shorten_boolean(_portable_bool, URL_QUERY_MAX_ENCODED,
                                        max_operators=OPENAIRE_MAX_OPERATORS, measure=_url_encoded_len)
                       if _bool_is_real else "") or _plain_q
        # Le booléen entier en morceaux de quatre opérateurs au plus chacun, quand il en faut
        # SPLIT_MAX_PARTS au plus (une stratégie de revue en demande d'ordinaire bien
        # davantage, et garde alors la réduction ci-dessus).
        if _clean_bool:
            _oaire_parts = _split_boolean(_portable_bool, URL_QUERY_MAX_ENCODED, measure=_url_encoded_len,
                                          max_operators=OPENAIRE_MAX_OPERATORS)
            if _oaire_parts:
                _openaire_parts[:] = _oaire_parts
                _split_queries["openaire"] = list(_oaire_parts)
        # DOAJ ne pagine pas au-delà de DOAJ_MAX_QUERY_CHARS (502 dès la page 2, mesuré en
        # production) : au-delà, sa propre réduction, et ses notices ré-appariées en local.
        _doaj_q, _doaj_native = _bool_query, _send_bool
        if _bool_is_real and len(_doaj_q) > DOAJ_MAX_QUERY_CHARS:
            _doaj_q = _shorten_boolean(_portable_bool, DOAJ_MAX_QUERY_CHARS) or _plain_q
            _doaj_native = False
        # Au lieu de synonymes en moins, le booléen ENTIER découpé en requêtes que DOAJ
        # pagine. Leur union est le booléen, exclusions comprises : les notices sont donc
        # natives, comme celles d'une requête entière.
        if _bool_is_real and not _doaj_native:
            _parts = _split_boolean(_portable_bool, DOAJ_MAX_QUERY_CHARS)
            if _parts:
                _doaj_parts[:] = _parts
                _doaj_native = True
                _split_queries["doaj"] = list(_parts)
        # Les sources qui ont reçu une forme RÉDUITE (ou des mots-clés), source par source.
        _kw_fallback = ([] if _oa_plan["native"] else ["openalex"]) \
            + ([] if _doaj_native else ["doaj"]) \
            + ([] if (_core_native or _core_parts) else ["core"]) \
            + ([] if (_send_bool or _ct_parts) else ["clinicaltrials"]) \
            + ([] if _arxiv_native else ["arxiv"]) \
            + ([] if _openaire_parts else ["openaire"])
        # Semantic Scholar : un vrai booléen part vers l'endpoint BULK, qui ne classe pas par
        # pertinence (ordre des identifiants). Au plafond, ce qu'on y garde est un
        # sous-ensemble arbitraire : la carte doit le dire, que la réponse soit fraîche ou
        # rejouée depuis le cache.
        if _bool_is_real:
            try:
                _s2_bool_q[0] = _boolean_to_s2(_parse_boolean_ast(_tokenize_boolean(_portable_bool)))
            except Exception:                            # noqa: BLE001
                _s2_bool_q[0] = None
            # Sa requête part dans une URL, comme celle d'OpenAlex, et RIEN ne la mesurait :
            # la plus longue chaîne T2.4 (COVID exposition, 4 519 caractères) revenait en
            # 400 Bad Request et la source ne versait rien. Même traitement que les autres :
            # entière si elle tient, sinon RÉDUITE, et ses notices ne sont alors plus
            # natives puisqu'elles ne répondent plus au booléen entier (ré-appariement
            # local, qui applique la requête complète, exclusions comprises).
            if _s2_bool_q[0] and _url_encoded_len(_s2_bool_q[0]) > S2_MAX_QUERY_ENCODED:
                _enc = _url_encoded_len(_s2_bool_q[0])
                # D'ABORD le DÉCOUPAGE, comme pour OpenAlex et ClinicalTrials.gov : des
                # requêtes dont l'UNION est le booléen entier, donc rien de perdu et des
                # notices natives. La forme réduite ne vient qu'après, si le booléen ne
                # tient pas en SPLIT_MAX_PARTS morceaux.
                _sp = _split_boolean(_portable_bool, S2_MAX_QUERY_ENCODED,
                                     render=_boolean_to_s2, measure=_url_encoded_len)
                if _sp:
                    _s2_parts[:] = _sp
                    _split_queries["semantic_scholar"] = list(_sp)
                    _s2_bool_q[0] = None               # le lot des morceaux remplace la requête
                    logger.warning("Semantic Scholar : requete de %d caracteres encodes, "
                                   "au-dela de %d ; decoupee en %d requetes dont l'union est "
                                   "le booleen.", _enc, S2_MAX_QUERY_ENCODED, len(_sp))
                else:
                    _short_s2 = _shorten_boolean(_portable_bool, S2_MAX_QUERY_ENCODED,
                                                 render=_boolean_to_s2, measure=_url_encoded_len)
                    logger.warning(
                        "Semantic Scholar : requete de %d caracteres encodes, au-dela de %d ; "
                        "%s.", _enc, S2_MAX_QUERY_ENCODED,
                        "forme reduite envoyee" if _short_s2 else "repli sur l'endpoint classique")
                    _s2_bool_q[0] = _short_s2 or None
                    _s2_native[0] = False
                    if _short_s2:
                        _s2_reduced[0] = True
        if _s2_bool_q[0]:
            _unranked_sources.add("semantic_scholar")
        else:
            # L'endpoint classique (sans booléen, ou devant un NOT) ne rend pas plus de
            # 1 000 notices (offset + limit) : c'est SON plafond, et « plafonnée » se juge
            # contre lui. Comparé au plafond commun de 2 000, un total entre 1 001 et 2 000
            # passait pour complet.
            _source_caps_run["semantic_scholar"] = min(int(max_results), 1000)
        # OpenAlex : TOUTES ses correspondances sur titre et résumé (filtre
        # title_and_abstract.search, qui accepte le booléen), plus ses meilleures en texte
        # intégral. Sa recherche par défaut lit aussi le texte intégral, d'où 43 181 notices
        # sur HPAI.
        if _oa_plan["param"] == "title_and_abstract":
            _title_abstract_sources.add("openalex")
        # La requête RÉELLEMENT soumise à chacune : la même pour les sources à la limite
        # d'URL, la syntaxe `all:` pour arXiv, la forme à quatre opérateurs pour OpenAIRE,
        # la forme courte pour DOAJ.
        _fallback_queries = {s: _fallback_q for s in _kw_fallback if s not in ("arxiv", "openaire", "doaj")}
        if "openalex" in _kw_fallback:
            _fallback_queries["openalex"] = _oa_plan["sent"][0]       # ce que le plan montre
        if "arxiv" in _kw_fallback:
            _fallback_queries["arxiv"] = _arxiv_q
        if "doaj" in _kw_fallback:
            _fallback_queries["doaj"] = _doaj_q
        if "openaire" in _kw_fallback:
            _fallback_queries["openaire"] = _openaire_q
        if "core" in _kw_fallback and _core_q:
            _fallback_queries["core"] = _core_q                         # phrases en mots
        logger.info(f"Populate {scenario_id}: requête réduite pour {', '.join(_kw_fallback) or 'aucune source'} "
                    f"(booléen propre de {len(_clean_bool)} caractères, {_url_encoded_len(_clean_bool)} encodés) ; "
                    f"soumis = « {_fallback_q} » ; OpenAIRE = « {_openaire_q} » ; "
                    f"découpé pour {', '.join(sorted(_split_queries)) or 'aucune source'}")
        # PubMed RECALL : la requête MeSH générée par le LLM (_pubmed_q) est parfois
        # BEAUCOUP plus étroite que le booléen général - p. ex. 35 résultats contre 306
        # pour le même booléen collé sur le site PubMed. On interroge donc PubMed sur
        # l'UNION « (MeSH) OR (booléen portable) » : on garde les correspondances MeSH
        # ET les correspondances de phrase (all-fields). Ne peut qu'AJOUTER des résultats.
        # SEULEMENT quand le MODÈLE a écrit la variante PubMed : la stratégie d'un
        # relecteur part telle quelle. L'union cherchait sa copie sans tags dans tous les
        # champs, et faisait d'une stratégie validée une autre stratégie (14 296 notices
        # telle qu'écrite, 55 492 avec l'union, mesuré le 5 novembre 2026).
        # Quelle que soit la longueur : `_ncbi_get` envoie en POST ce qui ne tient pas
        # dans une URL. Écrite par `pubmed_source_query`, que le plan et le panneau en
        # direct lisent aussi : le panneau unissait le booléen BRUT, tags compris (audit
        # A2-04).
        _pubmed_q = pubmed_source_query(_boolean, _pubmed_q, widen=_pubmed_by_model[0])
        # Sans préprints : PubMed et Europe PMC les écartent dans la requête elle-même (le
        # type de publication « Preprint » de PubMed, la collection PPR d'Europe PMC), et le
        # total qu'elles annoncent est celui de la recherche réellement faite. Les autres
        # bases n'ont pas de filtre sûr ; leurs préprints sont retirés à l'assemblage.
        # Les années du scénario partent AUSSI dans la requête PubMed ([dp]). Elles n'y
        # étaient pas : PubMed rendait ses plus pertinentes TOUTES années confondues, et
        # l'assemblage jetait ensuite celles d'hors période, si bien qu'une recherche bornée
        # perdait des notices de sa période au-delà des 10 000 premières, et annonçait le
        # total de toutes les années. Le découpage par années reste dans ces bornes.
        # L'assemblage garde son propre filtre d'années, inchangé.
        _pubmed_base = _pubmed_q
        _pubmed_q = pubmed_source_term(_pubmed_base, *_pubmed_years, _no_preprints)
        if _pubmed_by_model[0]:
            _pm_fb = pubmed_fallback_query(_boolean)
            if _pm_fb and _pm_fb != _pubmed_base:
                _pubmed_fallback = {"base": _pm_fb,
                                    "term": pubmed_source_term(_pm_fb, *_pubmed_years, _no_preprints),
                                    "problem": pubmed_variant_problem(_pubmed_base)}
        if _no_preprints:
            # Europe PMC : « NOT SRC:PPR » sur chacune de ses requêtes (`epmc_wrap`).
            _preprints_at_source[:] = ["pubmed", "europepmc"]
        # Le MÊME helper que l'assemblage final (ligne ~1290) et que la recherche :
        # ce bloc appelait `_search_local_doc_ids(..., limit=100_000)` là où
        # `_boolean_corpus_ids` coupe à 500 000. Deux plafonds pour une seule question
        # (« quels documents locaux correspondent ») donnaient deux corpus différents
        # au même scénario selon l'étape, et le plus bas des deux était sous la taille
        # de la table.
        # A literature review links nothing from the library here: what enters it is what
        # the databases return, below (`databases_only`).
        _local_ids = ([] if _db_only else
                      _multi_query_corpus_ids(_sub_queries, _combinator, filters)
                      if _sub_queries else _boolean_corpus_ids(_boolean, filters))
        _local_capped[0] = bool(getattr(_local_ids, "capped", False))

        if _local_ids:
            with engine.begin() as _lc2:
                # Les correspondances locales sont liées tout de suite, et RIEN n'est
                # supprimé ici. Ce bloc remettait le corpus à la seule correspondance
                # locale AVANT la fédération : les liens que seules les sources
                # booléennes-natives apportent (MeSH, synonymes d'Europe PMC)
                # disparaissaient avant même de savoir si ces sources répondraient. Le
                # 12 octobre 2026, Europe PMC répondait 503 et le corpus de HPAI_last est
                # retombé à 8 494 articles au lieu de 15 000 à 18 000. Les liens obsolètes
                # sont retirés à l'assemblage final, qui sait si la fédération a abouti
                # (_set_scenario_corpus).
                # Insertion en masse (un seul aller-retour), tableau côté serveur : le
                # corpus local doit être lié quasi instantanément, sans une requête ni
                # un paramètre par document. Sans score, un lien n'entre dans la porte que
                # sous un seuil nul : il date alors son mouvement, ici, et non au gel.
                _in = gate_rows_written(_lc2, """
                    INSERT INTO article_scenarios (document_id, scenario_id, similarity_score)
                    SELECT unnest(CAST(:ids AS bigint[])), :sid, NULL
                    ON CONFLICT (document_id, scenario_id) DO NOTHING
                """, {"ids": list(_local_ids), "sid": scenario_id})
                date_own_move(_lc2, scenario_id, _in != 0, _move_undated)
                local_linked = len(_local_ids)
            fed.inc("db_cache", local_linked)
            # La base locale est une source interrogée comme les autres : ses
            # correspondances sont des enregistrements identifiés (PRISMA).
            _ident_records["db_cache"] = local_linked
            _ident_docs.update(_local_ids)
            logger.info(f"Populate {scenario_id}: corpus booléen = {local_linked} docs (base locale)")

        if local_linked > 0:
            with engine.begin() as _uc:
                _uc.execute(text("""
                    UPDATE user_scenarios SET article_count = :cnt WHERE id = :sid
                """), {"cnt": local_linked, "sid": scenario_id})

    except Exception as _e_local:
        logger.warning(f"Local DB link failed for {scenario_id}: {_e_local}")

    # ── Étape 1 : Interrogation parallèle des 11 sources externes ────────────
    # (11 fetchers, `FETCHERS` ; Europe PMC sert 2 facettes - europepmc + préprints. Sans
    #  préprints, la facette préprints et arXiv ne partent pas.) Ce que chaque source reçoit,
    # tel que la préparation ci-dessus l'a écrit :
    fed.queries = SourceQueries(
        pubmed_q=_pubmed_q, pubmed_base=_pubmed_base, pubmed_years=_pubmed_years,
        pubmed_fallback=_pubmed_fallback,
        oa_plan=_oa_plan, openalex_parts=_openalex_parts, plain_q=_plain_q,
        epmc_base=_epmc_base, epmc_parts=_epmc_parts,
        s2_bool_q=_s2_bool_q[0], s2_parts=_s2_parts, s2_native=_s2_native[0],
        doaj_parts=_doaj_parts, doaj_q=_doaj_q, doaj_native=_doaj_native,
        ct_parts=_ct_parts, bool_query=_bool_query, send_bool=_send_bool,
        core_q=_core_q, core_native=_core_native, core_parts=_core_parts,
        arxiv_parts=_arxiv_parts, arxiv_q=_arxiv_q, arxiv_native=_arxiv_native,
        openaire_parts=_openaire_parts, openaire_q=_openaire_q)

    # Lancer toutes les sources en parallèle. bioRxiv et medRxiv n'y sont plus en direct :
    # leur API ne cherche pas par mots-clés (fenêtre de dates seulement), le fetcher
    # scannait les 45 derniers jours et filtrait côté client, et rendait 0 notice sur
    # HPAI_last quand la facette préprints d'Europe PMC, qui indexe ces deux serveurs, en
    # rendait 457 (tous serveurs confondus). L'API bioRxiv reste employée pour le texte
    # intégral, par DOI.
    source_funcs = list(FETCHERS)
    # Sans préprints : les serveurs de préprints ne sont pas interrogés du tout. Ils ne
    # sont pas « lancés », donc ni comptés parmi les sources interrogées ni annoncés en
    # échec : la carte PRISMA les nomme sur la ligne de l'exclusion.
    _preprint_servers = (_fetch_preprints, _fetch_arxiv)
    _preprint_servers_skipped = ([_source_label(fn.__name__) for fn in _preprint_servers]
                                 if _no_preprints else [])
    if _no_preprints:
        source_funcs = [fn for fn in source_funcs if fn not in _preprint_servers]
    t_start = _time.time()
    _completed_ok: set[str] = set()
    # Fetchers qui ont RÉPONDU pendant ce run (cache rejoué inclus) : la couverture
    # annoncée à l'utilisateur en fin de recherche doit être celle-là, pas un « 13 »
    # constant. Une source coupée par le budget n'y figure pas.
    _queried: set[str] = set()
    # Ce que chaque fetcher a RENVOYÉ (nombre d'articles ingérés), et l'issue nommée
    # qu'on en tire : ok, empty, cached, skipped, error, cut_by_budget. Le PRISMA et la
    # ligne de couverture lisent celle-ci, plus un compte de sources « interrogées » qui
    # incluait les échecs.
    _returned: dict[str, int] = {}
    _fetcher_outcome: dict[str, str] = {}
    _replayed_at: dict[str, float] = {}       # a replayed answer: when the database gave it
    # Le booléen fédéré entre dans la clé : c'est lui que les bases ont reçu, pas la
    # question saisie (cf. `_source_query_hash`). `_boolean` est ici celui d'après
    # le pli des facettes (OU et ET), donc exactement ce qui part. Lu comme la recherche
    # le lit (`_boolean_as_read`) : une chaîne collée aux parenthèses ou apostrophes
    # orphelines part désormais entière, et la clé change avec elle, sans quoi un nouveau
    # passage rejouerait les réponses de l'ancienne lecture tronquée. Une chaîne bien
    # formée garde sa clé, et son cache.
    _qhash = _source_query_hash(query, filters, max_results, mode=_search_mode,
                                boolean=_boolean_as_read(_boolean),
                                pubmed_as_written=not _pubmed_by_model[0])
    if include_live:
        _set_phase("federation")
        # Garde-temps : passé ce délai, les boucles de pagination des sources lentes
        # s'arrêtent (cf. `fed.deadline`) et on poursuit avec le corpus partiel.
        fed.deadline = t_start + _fed_budget
        # Cache des sources : les fetchers dont la réponse à CETTE requête est encore
        # fraîche (SOURCE_CACHE_TTL_S) sont rejoués depuis la base, sans appel réseau,
        # avec les mêmes compteurs ; les autres partent normalement.
        _cached = {} if force_live else _load_source_cache(_qhash)
        # Une réponse de CORE à la forme d'avant (exclusions envoyées, blocs de phrases
        # entiers, à quoi il répondait 0) n'est pas rejouée : la clé du cache ne décrit pas
        # ce que chaque source reçoit.
        if (_cached.get("_fetch_core", {}).get("meta") or {}).get("core_form") != CORE_QUERY_FORM:
            _cached.pop("_fetch_core", None)
        # De même pour OpenAlex : une réponse lue en texte intégral sur la stratégie
        # raccourcie (des dizaines de milliers de notices) n'est pas rejouée.
        if (_cached.get("_fetch_openalex", {}).get("meta") or {}).get("oa_form") != OPENALEX_QUERY_FORM:
            _cached.pop("_fetch_openalex", None)
        # D'où chaque source coupée doit repartir. `force_live` veut dire « relis tout
        # depuis le début », donc il oublie aussi les positions : sans cela, une relance
        # demandée pour repartir à neuf aurait sauté ce qui avait déjà été lu.
        if force_live:
            _clear_fetch_cursor(scenario_id, query_hash=_qhash)
        else:
            _resume_state.update(_load_fetch_cursors(scenario_id, _qhash, _period_text(fed.years)))
            if _resume_state:
                logger.info(f"Populate {scenario_id}: reprise de "
                            + ", ".join(f"{k} (après {v.get('fetched')} notices, "
                                        f"tour {int(v.get('rounds') or 0) + 1})"
                                        for k, v in sorted(_resume_state.items())))
        for _fname, _entry in _cached.items():
            for _cd, _cs, _cn in _entry["links"]:
                fed.link(_cd, boolean_native=_cn, source=_cs)
            fed.flush_links()                # les liens rejoués, en un lot par source
            # Le total annoncé par la source rejoue avec ses liens : la carte peut encore
            # dire qu'elle a été plafonnée.
            for _src, _tot in (_entry.get("totals") or {}).items():
                fed.note_total(_src, _tot)
            # Et les tranches d'années de PubMed, quand il a fallu découper.
            _meta = _entry.get("meta") or {}
            with _counter_lock:
                for _src, _sl in (_meta.get("year_slices") or {}).items():
                    if isinstance(_sl, list) and _sl:
                        _year_slices[str(_src)] = [str(x) for x in _sl]
                for _src, _ov in (_meta.get("year_slices_capped") or {}).items():
                    if isinstance(_ov, dict) and _ov:
                        _year_slices_capped[str(_src)] = {str(k): int(v) for k, v in _ov.items()
                                                          if isinstance(v, (int, float))}
                for _src, _fbk in (_meta.get("query_fallbacks") or {}).items():
                    if isinstance(_fbk, dict) and _fbk:
                        fed.query_fallbacks[str(_src)] = dict(_fbk)
            if _pipeline_callback is None:
                with _counter_lock:
                    _job = _user_scenario_populate_jobs.get(scenario_id)
                    if _job is not None:
                        _job.setdefault("cached_sources", []).append(_fname.replace("_fetch_", ""))
            _queried.add(_fname)                     # servie, sans appel réseau
            fed.sent[_source_label(_fname)] = list(_meta.get("sent") or [])
            _replayed_at[_source_label(_fname)] = _time.time() - float(_entry.get("age_s") or 0)
            logger.info(f"Populate {scenario_id} [{_fname}]: {len(_entry['links'])} liens rejoués depuis le "
                        f"cache des sources ({_entry['age_s'] / 60:.0f} min)")
        _to_run = [fn for fn in source_funcs if fn.__name__ not in _cached]
        # IMPORTANT : on N'UTILISE PAS `with ThreadPoolExecutor(...)` : sa sortie
        # appelle shutdown(wait=True), qui attend TOUTES les sources (jusqu'à ~5 min
        # quand OpenAlex/Crossref paginent vers 2000), annulant de fait le budget.
        # On gère l'executor manuellement et on l'arrête SANS attendre.
        executor = ThreadPoolExecutor(max_workers=12)
        try:
            futures = {executor.submit(fed.run_fetcher, fn): fn.__name__ for fn in _to_run}
            try:
                # Budget global : ne pas attendre indéfiniment une source lente.
                for future in as_completed(futures, timeout=_fed_budget):
                    _fname = futures[future]
                    try:
                        src_name, src_count = future.result()
                        _returned[_fname] = int(src_count or 0)
                        logger.info(f"Populate {scenario_id} [{src_name}]: {src_count} articles ingérés")
                        # Pagination allée au bout AVANT le budget, sans erreur et sans
                        # avoir été écartée faute de clé : la réponse de ce fetcher peut
                        # être rejouée à la prochaine relance. Mémoriser une source NON
                        # INTERROGÉE revenait à cacher douze heures une réponse vide
                        # qu'aucune source n'avait donnée.
                        if (_time.time() < fed.deadline and _fname not in _fetcher_errors
                                and _fname not in _fetcher_skipped):
                            _completed_ok.add(_fname)
                    except Exception as _fe:
                        logger.warning(f"Populate {scenario_id} source future error: {_fe}")
                        with _counter_lock:
                            _fetcher_errors[_fname] = redact_keys(_fe)[:200]
            # CRITIQUE - sur Python <3.11, as_completed lève
            # concurrent.futures.TimeoutError (≠ TimeoutError natif). Sans
            # _FuturesTimeout dans le except, l'exception remontait, le bloc
            # plantait, et la reconstruction du corpus + le scoring + le passage à
            # « done » étaient SAUTÉS → corpus figé sur la base locale, statut
            # bloqué sur « running », résultats live perdus.
            except (TimeoutError, _FuturesTimeout):
                fed.incomplete = True       # fetch partiel → corpus non autorisé à rétrécir
                _done = sum(1 for _f in futures if _f.done())
                logger.warning(
                    f"Populate {scenario_id}: budget fédération {_fed_budget:.0f}s dépassé - "
                    f"{_done}/{len(futures)} sources terminées ; poursuite avec le corpus partiel "
                    f"(les sources lentes continuent en arrière-plan)."
                )
        finally:
            # wait=False : ne PAS bloquer sur les sources lentes. cancel_futures=True
            # annule celles qui n'ont pas démarré ; celles en cours s'arrêteront au
            # prochain tour de pagination grâce à `fed.deadline`.
            executor.shutdown(wait=False, cancel_futures=True)
        for _fname in _completed_ok:
            if _fname in _no_cache:
                continue
            with _counter_lock:
                _links_now = list(_run_links.get(_fname, []))
                _totals_now = dict(_fetcher_totals.get(_fname) or {})
                _meta_now = ({"year_slices": {"pubmed": list(_year_slices["pubmed"])},
                              "year_slices_capped": {"pubmed": dict(_year_slices_capped.get("pubmed") or {})}}
                             if _fname == "_fetch_pubmed" and _year_slices.get("pubmed") else {})
                # Rejouée, la réponse de PubMed redit qu'elle venait de la stratégie générale.
                if _fname == "_fetch_pubmed" and fed.query_fallbacks.get("pubmed"):
                    _meta_now["query_fallbacks"] = {"pubmed": dict(fed.query_fallbacks["pubmed"])}
                if _fname == "_fetch_core":
                    _meta_now["core_form"] = CORE_QUERY_FORM
                if _fname == "_fetch_openalex":
                    _meta_now["oa_form"] = OPENALEX_QUERY_FORM
                _meta_now["sent"] = list(fed.sent.get(_source_label(_fname)) or [])
            _save_source_cache(_fname, _qhash, query, _links_now, totals=_totals_now, meta=_meta_now)
        # ── L'issue de CHAQUE source, nommée ─────────────────────────────────
        # `_queried` ne distinguait pas « a répondu » de « a échoué » : un fetcher qui
        # lève est tout de même passé par la boucle, donc la ligne de couverture
        # annonçait « 12/12 sources interrogées » pour une recherche où la moitié
        # avaient échoué, et le PRISMA ne nommait que celles qui avaient rapporté
        # quelque chose. Cinq issues, exclusives, et aucune muette.
        for _fn in source_funcs:
            _n = _fn.__name__
            if _n in _cached:
                _outcome = "cached"
            elif _n in _fetcher_skipped:
                _outcome = "skipped"
            elif _n in _fetcher_errors:
                _outcome = "error"
            elif _n in _fetcher_cut or _n not in _returned:
                # Coupée par le budget : soit elle n'est pas revenue du tout, soit elle a
                # cessé de paginer en cours de route. Les deux se disent de la même
                # façon, parce que le lecteur doit en tirer la même conclusion : cette
                # source n'a pas été lue jusqu'au bout. Les enregistrements qu'elle a
                # tout de même rapportés restent dans le tableau par source ; c'est son
                # compte qui n'est pas un total, et son zéro qui ne vaut pas « rien ».
                _outcome = "cut_by_budget"
            else:
                # Ce que la source a RENVOYÉ, et non les lignes qu'on en a insérées.
                # `_returned` porte le compteur du fetcher, qui ne s'incrémente que sur une
                # ligne NOUVELLE : une source dont les 500 notices étaient déjà toutes en
                # bibliothèque rendait donc 0, et l'issue calculée était `empty`, c'est-à-dire
                # « cette base n'a rien sur le sujet ». La carte affichait « openalex 500 ·
                # aucun résultat », un compte et son démenti côte à côte.
                with _counter_lock:
                    _recs = sum(int(_ident_records.get(_k) or 0)
                                for _k in source_record_keys(_n))
                _outcome = "ok" if _recs > 0 else "empty"
            _fetcher_outcome[_n] = _outcome
            if _outcome in SOURCE_OUTCOMES_COUNTED:
                _queried.add(_n)
            # ── La position de lecture, gardée ou oubliée selon l'issue ──────────
            # Coupée : on garde où elle en était, pour que la prochaine reprise
            # continue au lieu de relire les mêmes pages. Terminée : on oublie, sinon
            # une relance de la même question repartirait du milieu.
            with _counter_lock:
                _pos = _fetch_pos.get(_n)
            _prev = _resume_state.get(_n) or {}
            _act = cursor_action(_outcome, _pos is not None, bool(_prev))
            if _act == "save":
                _save_fetch_cursor(scenario_id, _n, _qhash, _pos[0], _pos[1],
                                   int(_prev.get("rounds") or 0) + 1, _period_text(fed.years))
            elif _act == "clear":
                _clear_fetch_cursor(scenario_id, _n, _qhash)
        t_elapsed = _time.time() - t_start
        logger.info(f"Populate {scenario_id}: fédération terminée en {t_elapsed:.1f}s "
                    f"({len(_cached)} fetcher(s) depuis le cache, {len(_completed_ok)} mémorisé(s)) ; "
                    f"issues = {_outcome_summary(_fetcher_outcome)}")
    else:
        logger.info(f"Populate {scenario_id}: include_live=False - base locale uniquement")

    ingested = fed.ingested_total
    errors = fed.errors_total

    # Supprimé pendant la fédération : rien à assembler pour personne (audit A4-19).
    if _scenario_gone():
        return _stop_for_deleted_scenario("après la fédération")

    # ── Corpus = correspondance BOOLÉENNE (ou multi-sous-requêtes) sur base enrichie ─
    # Après ingestion des articles live, on recalcule l'appartenance au corpus via
    # EXACTEMENT le même helper que la recherche : _boolean_corpus_ids en mono-requête,
    # _multi_query_corpus_ids (union/intersection) en multi-sous-requêtes. Le corpus
    # devient donc strictement « résultat de la requête sur base locale ∪ live ».
    # allow_empty=True en multi : une intersection légitimement vide DOIT vider le corpus.
    # L'ensemble APPARIÉ par cette recherche (None tant qu'il n'est pas assemblé), et les
    # sources dont la réponse n'est pas complète : les chiffres PRISMA les lisent plus bas.
    _matched: list[int] | None = None
    _incomplete_sources: list[str] = []
    try:
        # Gel : à partir d'ici, ce qui arrive encore des sources ne fait plus partie de
        # cette recherche (cf. `fed.frozen`). Le corpus et ses chiffres sont figés ensemble.
        with _corpus_lock:
            fed.flush_links_unlocked()       # les derniers liens source-union, avant le gel
            fed.frozen = True
            # Les enregistrements que les sources ont RENVOYÉS, recoupements compris : le
            # « identifiés » du PRISMA. Lu APRÈS le gel, et sous les deux verrous dans
            # l'ordre du reste du module (corpus puis compteurs) : lu avant, une source
            # lente pouvait encore lier des notices entre la lecture et le gel, et le
            # `total_found` servi au job était plus petit que le `records_identified`
            # servi dans la même réponse. `ingested`, lui, ne compte que les lignes
            # nouvelles : servi sous ce nom, il annonçait moins que ce que la recherche
            # avait identifié.
            with _counter_lock:
                total_found = sum(_ident_records.values())
                # Le même instant pour les compteurs du job : lus plus tôt, ou relus après
                # le scoring, ils ne décrivaient pas la même recherche que `total_found`.
                ingested = fed.ingested_total
                errors = fed.errors_total
                _sources_snapshot = dict(
                    (_user_scenario_populate_jobs.get(scenario_id) or {}).get("sources") or {})
        # Appartenance = re-match booléen LOCAL (base locale ∪ live) pour les sources par
        # mots-clés + la base existante…
        if _sub_queries:
            _final_ids = _multi_query_corpus_ids(_sub_queries, _combinator, filters)
        else:
            _final_ids = _boolean_corpus_ids(_boolean, filters)
        _local_capped[0] = _local_capped[0] or bool(getattr(_final_ids, "capped", False))
        # A literature review (`databases_only`): the library's matches count only for the
        # records a database returned for this search. The match still filters what the
        # keyword sources sent (their ranking is loose); it no longer adds what no database
        # returned. Over every round of this query (`_returned_by_databases`).
        _native_union = _bool_native_ids
        _db_returned: set = set()
        _db_earlier: set = set()
        if _db_only:
            _db_returned, _native_union, _db_earlier = _returned_by_databases(
                scenario_id, _qhash, fed.returned_ids, _bool_native_ids, fresh=force_live,
                links=fed.run_links)
            _final_ids = [d for d in _final_ids if int(d) in _db_returned]
            logger.info(f"Populate {scenario_id}: databases only, {len(_db_returned)} records "
                        f"returned by the databases, {len(_final_ids)} of them matched")
        # … ∪ SOURCE-UNION : les docs des sources booléennes-natives (PubMed, Europe PMC,
        # préprints EPMC) qui ont appliqué la VRAIE requête booléenne sont inclus DIRECTEMENT,
        # sans re-filtrage local (qui supprimait leurs correspondances MeSH/texte-intégral -
        # « 109 PubMed → 6 »). Leurs notices sans résumé restent, signalées comme les autres.
        # …SAUF en INTERSECTION multi-requêtes : le corpus doit matcher TOUTES les facettes,
        # or un doc booléen-natif ne matche que la requête PRINCIPALE (les fetchers live
        # interrogent la requête principale) → l'unir casserait l'intersection. On garde
        # alors le re-match local strict. L'intersection peut venir du combinateur
        # GLOBAL ou d'un « ET » posé sur UNE facette (bouton par sous-requête) : ne
        # tester que le combinateur global laissait passer ces docs et le « ET » entre
        # deux requêtes booléennes n'était pas appliqué au corpus.
        _union_native = not (_sub_queries and _facets_intersect(_sub_queries, _combinator))
        _n_native = len(_native_union) if _union_native else 0
        if _union_native:
            _final_ids = list(set(_final_ids) | _native_union)
        # Les critères propres de la recherche (bornes d'années, préprints exclus), que la
        # correspondance locale applique déjà et que l'union native n'a pas vus : l'ensemble
        # APPARIÉ, c'est-à-dire ce que cette recherche dit appartenir au corpus.
        _matched = _ids_within_criteria(_final_ids, filters)
        # ③ La fédération a-t-elle abouti ? Lu sur l'issue de chaque source, en plus des
        # deux compteurs : un fetcher qui lève hors de son propre `except` finit en `error`
        # sans passer par `fed.mark_source_error`.
        _incomplete_sources = sorted({_source_label(_n) for _n, _o in _fetcher_outcome.items()
                                      if _o in ("error", "cut_by_budget")})
        _fetch_ok = (not fed.incomplete) and fed.source_errors == 0 and not _incomplete_sources
        # Ce qui peut être RETIRÉ du corpus :
        #  • fédération aboutie, ou base locale seule : tout lien que la recherche n'apparie
        #    pas, sauf ceux qu'un relecteur a jugés (_set_scenario_corpus) ;
        #  • fédération incomplète : rien de ce que le corpus avait AVANT la recherche,
        #    tant que ses critères le laissent (années, préprints). Une source en échec ne
        #    dit rien des liens qu'elle n'a pas ramenés ; la carte PRISMA compte ces liens
        #    gardés, nomme les sources, et demande de relancer. Seuls les liens que cette
        #    recherche a posés en route et qu'elle n'apparie pas sont retirés.
        # Un résultat vide ne vide le corpus qu'en multi-requêtes (une intersection
        # légitimement vide), en base locale seule (déterministe), ou après une
        # fédération aboutie ; sinon il ne touche à rien.
        _allow_empty = bool(_sub_queries) or (not include_live) or _fetch_ok
        _keep: list[int] | None = None
        if not _fetch_ok:
            _before = _previous_links
            if _before is None:
                # Relevé manqué au départ : les liens présents, au plus large.
                with engine.connect() as _pbc:
                    _before = [int(x) for x in _pbc.execute(text(
                        "SELECT document_id FROM article_scenarios WHERE scenario_id = :sid"),
                        {"sid": scenario_id}).scalars().all()]
            _keep = _ids_within_criteria(_before, filters)
            # A literature review keeps, from before, only what a database returned to this
            # query (this run or an earlier one): a failed source must not bring back the
            # library's matches that an earlier version of the search had linked. A
            # reviewer's decision and a record added by hand stay whatever happens
            # (`_set_scenario_corpus`).
            if _db_only:
                _keep = [d for d in _keep if int(d) in _db_returned or int(d) in _db_earlier]
        _n_corpus = _set_scenario_corpus(scenario_id, _matched, allow_empty=_allow_empty, keep=_keep,
                                         undated=_move_undated)
        # « assemblé, AVANT nettoyage » : les lignes doublons sont retirées juste après -
        # le corpus retenu (article_count, « passés au screening » du PRISMA) est
        # journalisé plus bas avec les chiffres PRISMA. Étiqueté « final » auparavant, ce
        # nombre était lu comme le corpus.
        logger.info(f"Populate {scenario_id}: corpus assemblé (avant nettoyage) = {_n_corpus} docs "
                    f"(re-match local ∪ {_n_native} docs booléens-natifs PubMed/EPMC/préprints ; "
                    f"{'multi ' + '/'.join(_facet_ops(_sub_queries, _combinator)) if _sub_queries else 'mono'})"
                    + (f" ; fédération incomplète ({', '.join(_incomplete_sources) or 'budget'}) : "
                       f"les {len(_keep)} liens d'avant la recherche restent" if _keep is not None else ""))
    except Exception as _e_corpus:
        logger.warning(f"Rebuild corpus {scenario_id}: {_e_corpus}")
        _assembly_error = _e_corpus
    else:
        _assembly_error = None

    try:
        # Un assemblage qui a échoué (la base coupée, un délai dépassé pendant l'appariement
        # local) ne finit pas « done » : les liens de la fédération restaient, les liens
        # périmés aussi, les correspondances de la bibliothèque manquaient, et la carte, le
        # statut et les chiffres PRISMA disaient une recherche aboutie. Elle finit en erreur,
        # par le gestionnaire de fin ci-dessous, et se relance depuis sa carte.
        if _assembly_error is not None:
            raise RuntimeError(f"corpus assembly failed: {type(_assembly_error).__name__}: "
                               f"{_assembly_error}") from _assembly_error
        # ── Les notices SANS résumé RESTENT au corpus ────────────────────────
        # Elles en étaient retirées ici (2 434 sur HPAI_last : les notices Crossref,
        # Semantic Scholar et OpenAlex que les éditeurs livrent sans résumé, les lettres,
        # les éditoriaux, le PubMed ancien), et le backfill qui pouvait leur trouver un
        # résumé passait après sans jamais les relier. Elles restent, signalées
        # (scenario_store.has_abstract_sql, lu à la lecture), hors du sous-ensemble
        # pertinent tant qu'un relecteur ne les inclut pas : le titre se juge à la main.
        # Un résumé comblé plus tard les rend éligibles d'elles-mêmes.

        # Les préprints d'une recherche qui les exclut, et ce qui sort de ses bornes
        # d'années, ne sont plus retirés ici après coup : l'assemblage ne lie que ce qui
        # satisfait ces critères (_ids_within_criteria), avant la dédup, et ne garde de
        # l'ancien corpus, quand la fédération n'a pas abouti, que ce qui les satisfait
        # aussi. Un lien qu'un relecteur a jugé reste, comme partout ailleurs.

        # ── Dédup INTRA-scénario : un seul lien par article distinct ─────────
        # Fige le compte de façon déterministe (cf. _dedup_scenario_links). Une copie
        # sans résumé gardée au détriment d'une copie complète du même article reçoit le
        # résumé de l'autre : la dédup le recopie sur le survivant.
        _n_dup_rows = _dedup_scenario_links(scenario_id, undated=_move_undated)

        # ── Mettre à jour article_count (avant rerank) ──────────────────────
        # NB : on ne marque PAS encore populate_status='done' ici - le scoring
        # n'a pas tourné. Le marquer prématurément faisait paraître "prêt" un
        # scénario dont les similarity_score restaient NULL (compteurs divergents).
        with engine.begin() as conn:
            conn.execute(text(f"""
                UPDATE user_scenarios
                SET article_count = (
                    SELECT COUNT(DISTINCT ars.document_id) FROM article_scenarios ars
                    JOIN literature_document d ON d.id = ars.document_id
                    WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
                ),
                updated_at = NOW()
                WHERE id = :sid
            """), {"sid": scenario_id})

        # ── Chiffres PRISMA « identification » de CETTE recherche ────────────
        # Enregistrements par source (base locale comprise), documents distincts,
        # doublons (recoupements + lignes fusionnées), retirés pour d'autres raisons.
        # Stockés sur le scénario : le PRISMA les lit au lieu de compter un flag
        # `is_duplicate` que rien ne pose (→ « doublons retirés : 0 » à vie).
        _pi_corpus_total: int | None = None
        _pi_figures: dict | None = None
        try:
            with engine.connect() as _pc:
                _corpus_now = _pc.execute(text(f"""
                    SELECT COUNT(DISTINCT ars.document_id) FROM article_scenarios ars
                    JOIN literature_document d ON d.id = ars.document_id
                    WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
                """), {"sid": scenario_id}).scalar() or 0
            with _counter_lock:
                _recs_snapshot = dict(_ident_records)
                _totals_snapshot = dict(_source_totals)
                _ids_snapshot = list(_ident_docs)
                _year_slices_snapshot = {k: list(v) for k, v in _year_slices.items()}
                _year_slices_capped_snapshot = {k: dict(v) for k, v in _year_slices_capped.items()}
                _query_fallbacks_snapshot = {k: dict(v) for k, v in fed.query_fallbacks.items()}
            # Ventilation des documents identifiés mais ABSENTS du corpus : préprints quand
            # la recherche les exclut (écartés avant la dédup), ou non liés (source par
            # mots-clés hors requête booléenne, ou ligne fusionnée par la dédup, d'où la
            # soustraction). Les notices sans résumé n'y sont plus : elles sont gardées, et
            # comptées à part parmi les passées au screening (`kept_no_abstract`).
            # « Passé au screening PAR cette recherche » = lié ET apparié par elle : un
            # document identifié qui n'est resté que parce que le corpus l'avait déjà
            # (fédération incomplète) ou qu'un relecteur en avait décidé compte parmi les
            # retraits, et revient sur la ligne des liens gardés (_kept_link_counts).
            _kept = {"reviewed": 0, "added": 0, "previous": 0}
            if _matched is not None:
                _kept = _kept_link_counts(scenario_id, _matched)
            _kept_no_abs, _not_linked, _pp_out, _out_of_period = 0, 0, 0, 0
            if _ids_snapshot:
                _yw, _yp = _build_where({k: filters.get(k) for k in ("year_min", "year_max")
                                         if (filters or {}).get(k) not in (None, "")} if filters else {})
                _in_period = f"((TRUE {_yw}) IS TRUE)"
                _is_pp = preprint_sql("d") if _no_preprints else "FALSE"
                _here = ("(EXISTS (SELECT 1 FROM article_scenarios a"
                         " WHERE a.scenario_id = :sid AND a.document_id = d.id)"
                         + (" AND d.id = ANY(CAST(:matched AS bigint[])))" if _matched is not None else ")"))
                with engine.connect() as _bc:
                    _br = _bc.execute(text(f"""
                        SELECT COUNT(*) FILTER (WHERE {_is_pp} AND NOT {_here})     AS preprints,
                               COUNT(*) FILTER (WHERE NOT {_is_pp} AND NOT {_here} AND {_in_period}) AS not_linked,
                               COUNT(*) FILTER (WHERE NOT {_is_pp} AND NOT {_here}
                                                  AND NOT {_in_period}) AS out_of_period
                        FROM literature_document d
                        WHERE d.id = ANY(CAST(:ids AS bigint[]))
                    """), {**_yp, "sid": scenario_id, "ids": _ids_snapshot,
                           **({"matched": list(_matched)} if _matched is not None else {})}).mappings().first()
                _pp_out = int(_br["preprints"] or 0)
                _not_linked = int(_br["not_linked"] or 0)
                _out_of_period = int(_br["out_of_period"] or 0)
            with engine.connect() as _kc2:
                _kept_no_abs = int(_kc2.execute(text(f"""
                    SELECT COUNT(DISTINCT ars.document_id) FROM article_scenarios ars
                    JOIN literature_document d ON d.id = ars.document_id
                    WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
                      AND NOT {has_abstract_sql('d')}
                """), {"sid": scenario_id}).scalar() or 0)
            _figures = _prisma_identification_figures(
                _recs_snapshot, len(_ids_snapshot), _n_dup_rows or 0, int(_corpus_now),
                method="populate", federation_incomplete=bool(fed.incomplete),
                kept_no_abstract=_kept_no_abs,
                removed_not_matching=max(0, _not_linked - int(_n_dup_rows or 0)),
                removed_out_of_period=_out_of_period,
                # L'issue de chaque source lancée, et le plafond qui a servi : sans eux,
                # le tableau d'identification taisait les sources en échec ou coupées et
                # annonçait quand même un nombre de sources interrogées.
                source_outcomes=(dict(_fetcher_outcome) if include_live else {}),
                per_source_cap=int(_cap_strategy),
                keyword_fallback_sources=(list(_kw_fallback) if include_live else []),
                keyword_fallback_queries=(dict(_fallback_queries) if include_live else {}),
                source_error_reasons=(dict(_fetcher_errors) if include_live else {}),
                source_totals=(_totals_snapshot if include_live else {}),
                # Le mode, et le plafond de chaque source quand il diffère : Crossref, classé
                # par pertinence, garde le sien (RANKED_PASS_MAX) ; le passage titre et
                # résumé d'OpenAlex a le plafond commun. PubMed n'en a plus de propre :
                # au-delà des 10 000 identifiants qu'eutils rend par recherche, sa requête
                # est découpée par années (`year_slices`).
                search_mode=_search_mode,
                # Et l'endpoint classique de Semantic Scholar, qui ne rend pas plus de
                # 1 000 notices.
                source_caps=(({"crossref": int(_cap_ranked)}
                              if _cap_ranked < int(_cap_strategy) else {})
                             | dict(_source_caps_run)
                             if include_live else {}),
                title_abstract_sources=(sorted(_title_abstract_sources) if include_live else []),
                unranked_sources=(sorted(_unranked_sources) if include_live else []),
                split_queries=(dict(_split_queries) if include_live else {}),
                # La clé sous laquelle CETTE recherche a écrit le cache des sources. Les
                # écrans qui veulent rejouer ou relancer une source la relisent au lieu de
                # la recalculer : le booléen fédéré en fait partie, et le recalculer hors
                # du job demanderait de retraduire la question (un appel au modèle) et de
                # réélargir les facettes. Une clé recalculée de travers ferait croire
                # qu'aucune réponse n'est en cache, et relancer une seule base relancerait
                # les treize.
                source_query_hash=_qhash,
                # PubMed au-delà de 10 000 notices : ses tranches d'années, et celles d'une
                # seule année encore au-delà (gardées à 10 000, leurs plus pertinentes).
                year_slices=(_year_slices_snapshot if include_live else {}),
                year_slices_capped=(_year_slices_capped_snapshot if include_live else {}),
                # PubMed réinterrogée avec la stratégie générale quand la variante du modèle
                # n'a rien trouvé : ce qu'elle a reçu d'abord, puis ensuite.
                query_fallbacks=(_query_fallbacks_snapshot if include_live else {}),
                # L'exclusion des préprints, et ses trois moyens : serveurs non interrogés,
                # exclusion dans la requête, retrait avant le screening.
                preprints_excluded=_no_preprints,
                removed_preprints=_pp_out,
                preprints_excluded_at_source=(list(_preprints_at_source) if include_live else []),
                preprint_sources_not_searched=(list(_preprint_servers_skipped) if include_live else []),
                # Les facettes OU qu'aucune base n'a reçues, et la borne de la
                # correspondance locale quand elle a mordu.
                facets_skipped=(list(_facets_skipped) if include_live else []),
                local_match_capped=bool(_local_capped[0]),
                # Passés au screening sans que cette recherche les apparie : le corpus
                # d'avant une fédération incomplète (et les sources qui l'ont rendue
                # incomplète), puis les liens qu'un relecteur a jugés.
                kept_previous_links=_kept["previous"],
                kept_previous_failed_sources=list(_incomplete_sources),
                kept_reviewed_links=_kept["reviewed"],
                kept_added_links=_kept.get("added", 0))
            if watch:
                _figures["living_watch"] = True
            _store_prisma_identification(scenario_id, _figures)
            from .search_history import record_search            # lazy: a later module
            record_search(
                scenario_id, kind="weekly" if watch else "search" if include_live else "library", by=by,
                strategy={"question": query, "general": _boolean, "pubmed": _pubmed_base,
                          **{k: v for k, v in _strat_kept.items() if v}},
                filters=filters, figures=_figures, sent=fed.sent, replayed_at=_replayed_at,
                resumed=[_source_label(k) for k in _resume_state], started_at=t_start)
            # Le même total pour tout le monde : le statut du job expose le corpus
            # RETENU (= article_count = « passés au screening » du PRISMA), et non le
            # seul compteur d'ingestion (local + nouveaux documents), qui n'est pas un
            # total de corpus et se lisait comme tel. Repris dans l'état final ci-dessous.
            _pi_corpus_total = int(_corpus_now)
            _pi_figures = _figures
            if _pipeline_callback is None:
                _job_now = _user_scenario_populate_jobs.get(scenario_id)
                if _job_now is not None:
                    _job_now["corpus_total"] = _pi_corpus_total
                    _job_now["prisma_identification"] = _pi_figures
            logger.info(f"Populate {scenario_id}: PRISMA identification = "
                        f"{_figures['records_identified']} enregistrements, "
                        f"{_figures['duplicates_removed']} doublons, "
                        f"{_figures['unique_records']} uniques, "
                        f"{_figures['removed_other_reasons']} retirés (autres raisons), "
                        f"{_figures['kept_previous_links']} gardés de l'ancien corpus, "
                        f"{_figures['kept_reviewed_links']} gardés pour une décision, "
                        f"{_figures['records_screened']} au screening.")
        except Exception as _e_pi:
            logger.warning(f"Populate {scenario_id}: chiffres PRISMA non stockés: {_e_pi}")

        # ── Une recherche qui déplace le sous-ensemble pertinent le date ─────
        # Ses écritures l'ont daté dans leur transaction ; ici le filet, avant le scoring,
        # qui date lui-même ce qu'il fait entrer : la date qu'une d'elles n'a pas pu écrire
        # (cf. `_move_undated`), et rien d'autre. Pas pour un scénario supprimé : la date
        # recréerait sa ligne de réglages.
        if _move_undated[0] and not _scenario_gone():
            date_left_undated(scenario_id, _move_undated)

        # ── Scores sémantiques (cosinus) - SANS suppression ─────────────────
        # Soft filter : le seuil filtre l'affichage et l'aval, JAMAIS par
        # suppression. Réduire le seuil fait donc réapparaître des articles.
        _set_phase("scoring")
        _n_scored = 0
        _scoring_failed = False
        _auto_ok = [False]           # corpus scoré → le pipeline complet peut enchaîner
        _cos_rep: dict = {}
        try:
            _backfill_title_abstract_chunks(scenario_id)  # docs liés sans chunk résumé
            # Chaque lot du passage donne signe de vie à la recherche (et au pipeline qui
            # l'héberge) : un long passage se lisait mort au bout du délai (audit A3-05).
            _n_scored = _run_semantic_rerank_inline(
                scenario_id, query, report=_cos_rep,
                progress=lambda p: _populate_heartbeat(scenario_id, _pipeline_callback, p))
            logger.info(f"Post-populate scoring {scenario_id}: {_n_scored} articles scorés (cosinus, aucune suppression).")
            # Un passage COMPLET qui est allé au bout est enregistré : le pipeline qui suit
            # ne comble alors que les manques au lieu de rebalayer le corpus (audit A3-07).
            if not _cos_rep.get("partial") and not _cos_rep.get("error"):
                from .relevance import note_full_score_pass
                note_full_score_pass(scenario_id, query, "semantic", scored_sha=_cos_rep.get("scored_query_sha"))
        except Exception as _e_rr:
            _scoring_failed = True
            logger.warning(f"scoring post-populate {scenario_id}: {_e_rr}")
            # Ce qui a cassé le passage, pour la raison que le statut donnera.
            if not _cos_rep.get("error"):
                _cos_rep["error"] = f"{type(_e_rr).__name__}: {_e_rr}"

        # ── Honnêteté de l'état : trois issues DISTINCTES, pas deux ──────────
        # `_run_semantic_rerank_inline` avale ses erreurs et renvoie 0 (OpenAI
        # indisponible, quota épuisé). Deux états ne suffisaient pas à le dire :
        #   - 'done'     : corpus construit ET scoré, tout est utilisable ;
        #   - 'unranked' : corpus construit, AUCUN score produit. Les articles sont
        #                  là et se lisent, mais l'ordre et le seuil ne veulent rien
        #                  dire tant qu'ils ne sont pas calculés ;
        #   - 'error'    : la construction du corpus elle-même a échoué (posé
        #                  ailleurs : lancement, redémarrage).
        # Le marquer 'error' jetait un corpus parfaitement lisible : sur une panne
        # OpenAI, l'utilisateur voyait « la construction du corpus a échoué » alors
        # que ses articles étaient en base. 'done' mentait dans l'autre sens.
        _scoring_state = "ok"
        # Le nombre d'articles qui ont un résumé, les seuls qu'un score fait entrer dans le
        # sous-ensemble pertinent (le passage note aussi un titre seul) : None tant qu'il
        # n'est pas compté, et la raison d'un corpus non classé ne dit pas « aucun résumé »
        # sur un compte raté, ni sur un passage qui a cassé (son erreur, dans `_cos_rep`).
        _scorable = None
        try:
            with engine.begin() as conn:
                _scorable = conn.execute(text(f"""
                    SELECT COUNT(DISTINCT ars.document_id) FROM article_scenarios ars
                    JOIN literature_document d ON d.id = ars.document_id
                    WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
                      AND {has_abstract_sql('d')}
                """), {"sid": scenario_id}).scalar() or 0
                _ok = (not _scoring_failed) and (_n_scored > 0 or _scorable == 0)
                _auto_ok[0] = bool(_ok)
                _scoring_state = "ok" if _ok else "unranked"
                conn.execute(text("""
                    UPDATE user_scenarios SET populate_status = :st, updated_at = NOW() WHERE id = :sid
                """), {"st": "done" if _ok else "unranked", "sid": scenario_id})
                if not _ok:
                    logger.warning(f"Populate {scenario_id}: scoring n'a produit aucun score "
                                   f"({_scorable} articles scorables) → populate_status='unranked' "
                                   f"(corpus construit, non classé).")
        except Exception as _e_st:
            logger.warning(f"populate_status update {scenario_id}: {_e_st}")
        # Ce qui a vraiment empêché le classement, dit d'après ce que le passage sait : le
        # plafond quotidien, une pause, une clé absente, rien à noter. La raison disait
        # « clé OpenAI indisponible ? » en toutes circonstances (cf. empty_scoring_reason).
        _unranked_scoring = None
        if not _auto_ok[0]:
            try:
                _unranked_scoring = empty_scoring_reason(_cos_rep, _scorable, lang)
            except Exception as _e_why:                       # noqa: BLE001 - un compte rendu
                logger.warning(f"Populate {scenario_id}: raison du non-classement illisible ({_e_why}).")
                _unranked_scoring = {"ok": False, "reason_code": "no_scores", "detail": None,
                                     "reason": "Le scoring sémantique n'a produit aucun score : "
                                               "corpus construit mais non classé."}
            logger.warning(f"Populate {scenario_id}: non classé, {_unranked_scoring['reason_code']} : "
                           f"{_unranked_scoring['reason']}")

        # Supprimé pendant l'assemblage ou le scoring : ce qu'ils ont écrit est effacé, et
        # ni statut final ni travail d'arrière-plan ne part pour un scénario disparu.
        if _scenario_gone():
            return _stop_for_deleted_scenario("après l'assemblage")

        # ── Le corpus est scoré (cosinus) → on le publie MAINTENANT ──────────
        # Le cross-encoder Cohere (plus lent) et les visualisations tournent
        # ENSUITE en arrière-plan : l'utilisateur voit les résultats ordonnés par
        # cosinus immédiatement, puis la liste se réordonne quand le rerank arrive
        # (rerank_status). Plus d'attente synchrone sur l'API Cohere.
        _cohere_enabled = _cross_encoder_available()
        if _pipeline_callback is None:
            # L'instantané pris au gel, en COPIE : le dict vivant du job était publié tel
            # quel, et tout ce qui l'aurait encore modifié réécrivait le statut final.
            _sources_final = dict(_sources_snapshot if _sources_snapshot is not None else
                                  _user_scenario_populate_jobs.get(scenario_id, {}).get("sources", {}))
            _src_parts = [f"{src}: {cnt}" for src, cnt in _sources_final.items() if cnt > 0]
            _src_summary = " | ".join(_src_parts) if _src_parts else "aucune source"
            _user_scenario_populate_jobs[scenario_id] = {
                # L'entrée est COMPLÉTÉE, pas remplacée : started_at, heartbeat et ce que
                # d'autres y ont écrit survivent à l'état final (audit A1-19).
                **(_user_scenario_populate_jobs.get(scenario_id) or {}),
                # Le statut SERVI à l'interface dit la même chose que celui écrit en base.
                # Il laissait « done » quand le scoring n'avait produit aucun score : la
                # page affichait une recherche terminée dont tous les scores sont NULL
                # (classement et seuil sans signification), sans un mot nulle part.
                "status": "done" if _auto_ok[0] else "unranked",
                "phase": "done",
                "search_mode": _search_mode,
                "exclude_preprints": _no_preprints,
                **({} if _auto_ok[0] else {
                    # PAS une erreur de recherche : le corpus est construit et lisible,
                    # c'est son CLASSEMENT qui manque. L'interface l'affiche donc avec un
                    # avertissement, au lieu de jeter des articles qui sont bien là, et
                    # dit pourquoi : `reason_code` ("nothing_to_embed", "no_openai_key",
                    # "brake", "openai_paused", sinon "no_scores"), qu'elle traduit.
                    "scoring": _unranked_scoring,
                }),
                # Sources rejouées depuis le cache : l'état final remplace le dict du job,
                # la liste serait perdue et la page de résultats ne pourrait plus dire
                # pourquoi la recherche a pris trois secondes au lieu de trois minutes.
                "cached_sources": sorted(_cached) if include_live else [],
                "rerank_status": "running" if _cohere_enabled else "skipped",
                "ingested": ingested,
                # `ingested` = base locale + NOUVEAUX documents : un compteur de travail,
                # pas un total de corpus. Le corpus retenu est `corpus_total`.
                "corpus_total": _pi_corpus_total,
                "prisma_identification": _pi_figures,
                "errors": errors,
                "total_found": total_found,
                "sources": _sources_final,
                # Ce message est la ligne qu'un relecteur citerait pour justifier la
                # couverture de la recherche : il dit ce qui a RÉELLEMENT été interrogé,
                # pas « 13 sources » en toutes circonstances (base locale seule, budget
                # de fédération épuisé, sources rejouées depuis le cache).
                "message": (
                    f"{ingested} articles ingérés, {errors} erreurs. "
                    + ("Base locale uniquement (sources externes non interrogées)."
                       if not include_live else
                       f"Sources interrogées : {len(_queried)}/{len(source_funcs)} "
                       f"({_src_summary})"
                       + _coverage_caveat(_fetcher_outcome)
                       + (f" ; préprints exclus (non interrogés : {', '.join(_preprint_servers_skipped)})"
                          if _no_preprints else "")
                       + (f" ; {len(_cached)} rejouée(s) depuis le cache de la recherche identique."
                          if _cached else "."))
                ),
                # L'issue de chaque source, servie telle quelle : la ligne de couverture
                # résume, le panneau peut nommer.
                "source_outcomes": {_source_label(k): v for k, v in _fetcher_outcome.items()},
                # La correspondance locale a atteint sa borne (LIMIT sans ORDER BY) : le
                # corpus est alors un sous-ensemble arbitraire des correspondances.
                "local_match_capped": bool(_local_capped[0]),
            }

        # Arrière-plan, sur TOUS les chemins, /populate comme le pipeline complet : le
        # cross-encoder, puis le pipeline s'il suit, puis les cartes qu'aucun pipeline ne
        # calculera (`_post_search_background`). Un garde le réservait autrefois à /populate,
        # et le cross-encoder n'était alors jamais appelé sur le chemin normal.
        # Enrichissement COMPLET automatique (embeddings, PICO, métadonnées, résumés,
        # brief, variables et modèle, actions, carte des concepts) dès que le corpus
        # est construit et scoré : un scénario est prêt sans qu'on ait à l'épingler.
        # AUTO_PIPELINE_AFTER_SEARCH=0 pour s'en tenir à la recherche seule ;
        # `auto_pipeline=False` pour cette recherche-ci (une recherche dont on
        # enrichit soi-même le sous-ensemble pertinent, par exemple).
        _follow = bool(_auto_ok[0] and _auto_pipeline_after_search() and auto_pipeline)
        try:
            import threading as _vth
            _vth.Thread(target=_post_search_background, args=(scenario_id, query, lang, _follow),
                        kwargs={"maps": not watch}, daemon=True).start()
        except Exception as _e_viz:
            logger.warning(f"Tâches arrière-plan {scenario_id}: {_e_viz}")

        logger.info(f"Populate user_scenario {scenario_id}: {ingested} articles ingérés "
                    f"({len(source_funcs)} sources, parallèle).")
        log_rss("search", scenario_id)
        return ingested

    except Exception as e:
        logger.error(f"Populate user_scenario {scenario_id} fatal: {e}", exc_info=True)
        # Le gel a pu déplacer le sous-ensemble pertinent avant l'erreur sans pouvoir le
        # dater : il l'est, sauf pour un scénario supprimé (la date recréerait sa ligne de
        # réglages).
        if _move_undated[0] and not _scenario_gone():
            date_left_undated(scenario_id, _move_undated)
        if _pipeline_callback is None:
            _user_scenario_populate_jobs[scenario_id] = {
                **(_user_scenario_populate_jobs.get(scenario_id) or {}),   # complétée, pas remplacée
                "status": "error",
                "error": redact_keys(e)[:500],
                "ingested": fed.ingested_total,
            }
        # En base aussi : le statut persistant restait « running », l'indicateur global
        # listait la recherche pour toujours et chaque redémarrage la relançait (audit A1-03).
        try:
            with engine.begin() as _c_err:
                _c_err.execute(text("UPDATE user_scenarios SET populate_status = 'error', updated_at = NOW() "
                                    "WHERE id = :sid"), {"sid": scenario_id})
        except Exception as _e2:                              # noqa: BLE001 - jamais bloquant
            logger.warning(f"populate_status=error {scenario_id}: {_e2}")
        log_rss("search (error)", scenario_id)
        return 0


def _populate_heartbeat(scenario_id: str, pipeline_callback, progress: dict | None = None) -> None:
    """Le signe de vie d'une recherche pendant son passage de scoring : l'entrée du job
    (lue par le garde « already_running ») et, sous un pipeline, l'étape d'ingestion."""
    import time as _t
    job = _user_scenario_populate_jobs.get(scenario_id)
    if job is not None:
        job["heartbeat"] = _t.time()
        if progress:
            job["scoring"] = dict(progress)
    if pipeline_callback is not None:
        try:
            pipeline_callback("scoring", dict(progress or {}))
        except Exception as _e:                              # noqa: BLE001 - un suivi ne casse rien
            logger.warning(f"populate heartbeat {scenario_id}: {_e}")


#: Les cartes qu'une recherche finie calcule elle-même, sauf si un pipeline les calcule après.
POST_SEARCH_MAPS = ("clustering", "knowledge_graph")


def post_search_plan(left_to_pipeline=frozenset()) -> dict[str, bool]:
    """Ce qu'une recherche finie calcule elle-même en arrière-plan. Le cross-encoder,
    toujours. Le clustering, ses résumés payants et le graphe de connaissances SEULEMENT
    quand aucun pipeline ne les calculera sur ce corpus (`left_to_pipeline`, cf.
    `_maps_left_to_pipeline`) : le pipeline complet les recalcule, avec d'autres
    paramètres, si bien que chaque recherche les payait deux fois (audit A1-05). Pure."""
    return {"cross_encoder": True,
            "clustering": "clustering" not in left_to_pipeline,
            "knowledge_graph": "knowledge_graph" not in left_to_pipeline}


def _maps_pending_in_pipeline(scenario_id: str) -> frozenset:
    """Les cartes dont l'étape attend encore dans un pipeline VIVANT du scénario."""
    job = _user_scenario_pipeline_jobs.get(scenario_id)
    if not _pipeline_job_active(job):
        return frozenset()
    steps = job.get("steps") or {}
    return frozenset(k for k in POST_SEARCH_MAPS if (steps.get(k) or {}).get("status") == "pending")


def _maps_left_to_pipeline(scenario_id: str, launch_status: str | None,
                           pending_at_corpus=frozenset()) -> frozenset:
    """Les cartes qu'un pipeline calcule APRÈS l'écriture du corpus de cette recherche :
    toutes quand la recherche vient d'en lancer un (`started`) ; sinon celles dont l'étape
    attend encore dans un pipeline VIVANT, celui qui héberge la recherche ou celui qui
    tournait déjà ; et celles dont l'étape attendait quand le corpus a été écrit
    (`pending_at_corpus`, relevé au début de `_post_search_background`) et qu'un pipeline a
    atteintes depuis : elles ont lu ce corpus.

    Ce dernier cas manquait. La décision se lisait APRÈS le cross-encoder de la recherche ;
    le pipeline hôte, dont le texte intégral, le PICO et les métadonnées sont sautés tant
    que le seuil n'est pas choisi, pouvait finir son propre cross-encoder le premier et
    entrer dans son clustering : la recherche le lisait « en cours », non « en attente »,
    et refaisait le clustering, ses résumés payants et le graphe à côté de lui (revue de
    WP-08, audit A1-05). Une carte dont l'étape attendait et attend toujours dans un
    pipeline mort n'a rien lu : la recherche la calcule. Un pipeline déjà au-delà de son
    clustering, un lancement qui a levé ou qui n'a rien lancé n'en calculeront aucune : la
    recherche les calcule alors elle-même."""
    if launch_status == "started":
        return frozenset(POST_SEARCH_MAPS)
    left = set(_maps_pending_in_pipeline(scenario_id))
    job = _user_scenario_pipeline_jobs.get(scenario_id) or {}
    steps = job.get("steps") or {}
    left |= {k for k in pending_at_corpus
             if (steps.get(k) or {}).get("status") not in (None, "pending")}
    return frozenset(left)


def _post_search_background(scenario_id: str, query: str, lang: str | None,
                            follow_with_pipeline: bool, maps: bool = True) -> None:
    """Après une recherche : le cross-encoder (réordonne le sous-ensemble pertinent), puis
    le pipeline complet s'il suit, puis le clustering UMAP/HDBSCAN et le knowledge graph
    (cache DB) qu'AUCUN pipeline ne calculera sur ce corpus.

    Le lancement d'abord, la décision ensuite. Prise avant de savoir si le pipeline
    partait, elle laissait les cartes à un pipeline qui ne partait pas : une recherche
    lancée pendant un pipeline déjà au-delà de son clustering recevait `already_running`,
    et les thèmes restaient ceux du corpus précédent (revue de WP-08).

    Ce qui attendait dans un pipeline vivant se relève, lui, ICI, avant le cross-encoder :
    le corpus de la recherche est écrit, donc toute étape encore en attente le lira, même
    si elle démarre pendant ce cross-encoder (cf. `_maps_left_to_pipeline`)."""
    import time as _pclock
    # Inscrite au registre que lit le moniteur d'administration le temps de ses étapes : la
    # recherche se lit déjà « done », et ce qui suit paie (Cohere, puis les résumés de
    # clusters) avant même le pipeline complet.
    _me = {"started_at": _pclock.time(), "phase": "rerank"}
    _POST_SEARCH_JOBS[scenario_id] = _me
    try:
        _pending_at_corpus = _maps_pending_in_pipeline(scenario_id)
        _ce = None
        try:
            # Après une recherche, la question n'a pas changé : seuls les articles que la
            # recherche vient d'ajouter n'ont pas de note. Les renvoyer tous à Cohere coûtait
            # un corpus entier d'appels payants par recherche.
            from .relevance import (_run_cross_encoder_rerank, needs_full_score_pass,  # lazy: relevance is loaded after this module
                                    note_full_score_pass)
            _full = needs_full_score_pass(scenario_id, query, "rerank")
            _ce = _run_cross_encoder_rerank(scenario_id, query, only_missing=not _full)
            if _full and not _ce.get("stopped") and not _ce.get("skipped_no_key"):
                note_full_score_pass(scenario_id, query, "rerank", scored_sha=_ce.get("scored_query_sha"))
            if _ce.get("scored"):
                logger.info(f"Post-populate cross-encoder {scenario_id}: {_ce['scored']}/"
                            f"{_ce['candidates']} notés, {_ce['batches_failed']} lots en échec"
                            f" ({'complet' if _full else 'manques seulement'}).")
        except Exception as _ece:
            logger.warning(f"cross-encoder arrière-plan {scenario_id}: {_ece}")
            _ce = {"stopped": f"{type(_ece).__name__}: {_ece}"}
        finally:
            _job = _user_scenario_populate_jobs.get(scenario_id)
            if _job is not None:
                # « skipped » quand rien n'a pu être écrit (éteint, sans clé) : la page de
                # recherche lisait « done » pour un reclassement qui n'avait rien écrit
                # (audit A3-17).
                _job["rerank_status"] = _rerank_status_after(_ce)
        _st = None
        if follow_with_pipeline:
            _me["phase"] = "auto_pipeline"
            try:
                from .scenarios import _launch_full_pipeline
                _st = _launch_full_pipeline(scenario_id, lang=lang)
                logger.info(f"Auto full-pipeline après recherche {scenario_id}: {_st}")
            except Exception as _e3:
                logger.warning(f"Auto full-pipeline {scenario_id}: {_e3}")
        _left = _maps_left_to_pipeline(scenario_id, _st, _pending_at_corpus)
        plan = post_search_plan(_left)
        if not maps:
            # The weekly watch's search: the maps are computed when they are opened, and their
            # summaries are model calls the watch does not pay for (`watch`, above).
            plan = {**plan, "clustering": False, "knowledge_graph": False}
        if _left:
            logger.info(f"Post-populate {scenario_id}: {', '.join(sorted(_left))} laissé(s) au pipeline complet.")
        if plan["clustering"]:
            _me["phase"] = "clustering"
            try:
                # clustering → cache DB, résumés dans la langue de l'interface qui a lancé la
                # recherche (sinon la première ouverture attendait le LLM)
                _run_clustering_background(scenario_id, lang)
            except Exception as _e1:
                logger.warning(f"Précalcul clustering {scenario_id}: {_e1}")
        if plan["knowledge_graph"]:
            _me["phase"] = "knowledge_graph"
            try:
                _precompute_user_kg(scenario_id)                 # knowledge graph → cache DB
            except Exception as _e2:
                logger.warning(f"Précalcul KG {scenario_id}: {_e2}")
    finally:
        if _POST_SEARCH_JOBS.get(scenario_id) is _me:
            _POST_SEARCH_JOBS.pop(scenario_id, None)


def _corpus_already_built(row) -> bool:
    """Le corpus de la recherche est là : construit (`done`), ou construit mais non classé
    (`unranked`, le scoring n'a rien produit), avec au moins un lien. Le pipeline le lisait
    sur le seul `done`, et re-fédérait un corpus `unranked` (audit A1-18)."""
    if not row:
        return False
    return str(row.get("populate_status") or "") in ("done", "unranked") and int(row.get("n") or 0) > 0


#: Cadence de l'attente d'une recherche déjà en cours sur le scénario (secondes).
_INGEST_WAIT_POLL_S = 10.0


def _ingest_under_the_search_slot(scenario_id: str, query: str, filters: dict, max_results: int,
                                  ingest_callback) -> int:
    """La fédération du pipeline, sous le créneau de recherche du scénario.

    Le pipeline fédérait à côté d'une recherche déjà en cours sur le même scénario : deux
    fédérations, deux corpus qui se recouvrent (audit A1-10). Il attend maintenant la fin
    de celle-ci (jusqu'au budget de fédération), relit ce qu'elle a construit, et ne fédère
    lui-même que s'il manque encore un corpus ; pendant sa propre fédération il tient le
    créneau (`by: "pipeline"`), donc /populate et /search/live répondent « already_running »
    au lieu d'en lancer une seconde."""
    import time as _t
    from .core import _job_is_active
    from .scenarios import POPULATE_STALE_S, _populate_jobs_lock

    def _claim() -> None:
        now = _t.time()
        _user_scenario_populate_jobs[scenario_id] = {
            "status": "running", "by": "pipeline", "started_at": now, "heartbeat": now,
            "ingested": 0, "errors": 0, "total_found": 0, "sources": {},
        }

    deadline = _t.monotonic() + max(POPULATE_FEDERATION_BUDGET, EXHAUSTIVE_FEDERATION_BUDGET)
    waited = False
    while True:
        with _populate_jobs_lock:
            if not _job_is_active(_user_scenario_populate_jobs.get(scenario_id), stale_after=POPULATE_STALE_S):
                _claim()
                break
        if _t.monotonic() >= deadline:
            logger.warning(f"Pipeline {scenario_id}: une recherche tourne encore après le budget de "
                           f"fédération ; le pipeline fédère quand même.")
            with _populate_jobs_lock:
                _claim()
            break
        waited = True
        _t.sleep(_INGEST_WAIT_POLL_S)
    try:
        if waited:
            # La recherche attendue a peut-être construit le corpus : le relire avant de fédérer.
            with engine.connect() as _c:
                row = _c.execute(text(
                    "SELECT populate_status, "
                    "(SELECT COUNT(DISTINCT document_id) FROM article_scenarios WHERE scenario_id = :sid) AS n "
                    "FROM user_scenarios WHERE id = :sid"), {"sid": scenario_id}).mappings().first()
            if _corpus_already_built(row):
                logger.info(f"Pipeline {scenario_id}: corpus construit par la recherche attendue "
                            f"({row['n']} docs), fédération sautée.")
                return int(row["n"])
        return _run_user_scenario_populate(scenario_id, query, filters, max_results,
                                           _pipeline_callback=ingest_callback)
    finally:
        with _populate_jobs_lock:
            job = _user_scenario_populate_jobs.get(scenario_id)
            if job is not None and job.get("by") == "pipeline" and job.get("status") == "running":
                job["status"] = "done"
                job["heartbeat"] = _t.time()


def _mark_ranked(scenario_id: str) -> None:
    """A search left `unranked` (no score at its end: the embeddings refused) is ranked once a
    pipeline finds scores: its status says so, and the background worker stops relaunching it
    (`schema_boot.relaunch_unranked_pipelines`). Never blocking."""
    try:
        with engine.begin() as conn:
            conn.execute(text("UPDATE user_scenarios SET populate_status = 'done' "
                              "WHERE id = :sid AND populate_status = 'unranked'"), {"sid": scenario_id})
    except Exception as e:                                    # noqa: BLE001 - jamais bloquant
        logger.warning(f"Pipeline {scenario_id}: statut de recherche non mis à jour ({e})")


def _pipeline_read_mark(scenario_id: str):
    """L'heure de la BASE, prise quand le passage commence à lire le sous-ensemble
    pertinent, ou None si elle ne se lit pas. Un mouvement du corpus postérieur
    (`corpus_moved_at`, écrite elle aussi par la base : une horloge de la base contre une
    autre, jamais celle du serveur d'API) est un mouvement que le passage n'a pas lu : sa fin
    n'écrit alors pas d'empreinte (`_sha_of_what_was_read`), et l'heure est gardée avec
    l'empreinte (`pipeline_done_read_at`) pour que l'épinglage compare à elle un mouvement
    validé après la fin. `pipeline_done_at`, elle, reste la fin du passage, la date qui dit
    aussi qu'un scénario n'est plus neuf."""
    try:
        with engine.connect() as _c:
            return _c.execute(text("SELECT NOW()")).scalar()
    except Exception as _e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"Pipeline {scenario_id}: heure de lecture du corpus non prise: {_e}")
        return None


def _read_mark_of(value: Any):
    """The read mark a pass record keeps (`pipeline_pass.read_from`, ISO), as the aware datetime
    `_pipeline_read_mark` gives, or None when it names none or cannot be read. Pure."""
    from datetime import datetime as _dt_mark, timezone as _tz_mark
    if not isinstance(value, str) or not value:
        return None
    try:
        when = _dt_mark.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=_tz_mark.utc)


def _pipeline_run_sha_or_none(scenario_id: str, query: str | None, lang: str | None) -> str | None:
    """`scenarios.pipeline_run_sha`, ou None quand elle ne se calcule pas. Jamais bloquant :
    sans empreinte, l'épinglage relance, ce qui est le sens sûr."""
    try:
        from .scenarios import pipeline_run_sha              # lazy: scenarios is loaded after this module
        return pipeline_run_sha(scenario_id, query, lang)
    except Exception as _e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"Pipeline {scenario_id}: empreinte du passage non calculée: {_e}")
        return None


def _persist_pipeline_end(scenario_id: str, status: str, *, step: str | None = None,
                          progress: int | None = None, article_count: int | None = None,
                          budget_paused_at: float | None = None, extraction_left_running: bool = False,
                          done_sha: str | None = None, read_from=None,
                          budget_paused_by: str | None = None, resume_mark: dict | None = None) -> None:
    """L'état final d'un pipeline, EN BASE, sur chacune de ses sorties : corpus vide, fin
    normale, handler fatal. Deux sorties ne l'écrivaient pas et laissaient `running` :
    l'indicateur global listait le scénario pour toujours et chaque redémarrage le
    relançait (audit A1-01). Un pipeline qui finit rend son budget de relances
    (`pipeline_restarts`), dans une instruction à part : une base sans la colonne garde
    au moins l'état.

    Un pipeline qui finit « done » est ALLÉ AU BOUT : `pipeline_done_at`, la fin du dernier
    passage complet, et le scénario n'est plus neuf (un redémarrage ne relance que les
    scénarios neufs). Sauf si le plafond quotidien de dépense a refusé ses étapes payantes
    (`budget_paused_at`, l'instant du refus, en secondes) : il est alors marqué en attente du
    budget (`pipeline_budget_paused_at`), et ce n'est pas un pipeline fini. Ni l'un ni
    l'autre quand son extraction tourne encore (`extraction_left_running`) : c'est la fin de
    l'extraction qui le dira (`_close_pipeline_after_extraction`).

    `done_sha` : l'empreinte de ce que le passage a lu (question, seuil, langue), écrite avec
    `pipeline_done_at`, pour qu'un épinglage sans changement ne le refasse pas (audit A4-22).
    Elle n'est écrite que par un passage allé au bout : un passage arrêté par le plafond, ou
    dont l'extraction tourne encore, efface celle d'avant, qui ne dit plus ce que portent
    les sorties (la fin de l'extraction l'écrit, cf. `_close_pipeline_after_extraction`).

    `read_from` : l'heure à laquelle le passage a commencé à LIRE le sous-ensemble pertinent
    (`_pipeline_read_mark`). Un passage dont le sous-ensemble a bougé depuis, par un autre
    acteur pendant qu'il tournait, après que ses générateurs l'avaient lu, n'écrit pas
    d'empreinte : daté de sa fin, il cachait ce mouvement à l'épinglage (revue de WP-08).
    Elle est écrite avec l'empreinte (`pipeline_done_read_at`), et c'est à elle que
    l'épinglage compare le corpus : un mouvement daté pendant le passage mais validé après
    sa fin, que cette lecture ne voit pas encore, la suit tout de même. Sans elle, pas
    d'empreinte. `pipeline_done_at` reste la fin du passage : une colonne, un sens, que
    lisent aussi la nouveauté d'un scénario (schema_boot.new_scenario_sql) et la reprise
    après le plafond.

    Le frein d'urgence du panneau d'administration (OPENAI_PAUSED) arrête un pipeline de la
    même façon (`budget_paused_by="brake"`, `ceiling` sinon) : ses étapes payantes refusées,
    il n'est pas allé au bout, et il attend que le frein soit relâché
    (`pipeline_budget_paused_by`, cf. schema_boot.relaunch_budget_paused_pipelines). Il
    s'écrivait « fini » : le scénario neuf n'était plus jamais relancé, à moitié construit.

    `resume_mark` (`scenario_store.provider_resume_mark`): the provider cut a paid step of this
    pass, which resumes by itself from that step once it answers again
    (schema_boot.resume_cut_pipelines). Written as `pipeline_resume`, and the pass is not
    finished either: no `pipeline_done_at`, no fingerprint. Every end writes its own mark, or
    clears the one before (a restart's, a refusal's): a pass that ends owes no resume but its own."""
    sets = ["pipeline_status = :status", "updated_at = NOW()"]
    params: dict[str, Any] = {"status": status, "sid": scenario_id}
    if step is not None:
        sets.append("pipeline_step = :step")
        params["step"] = step
    if progress is not None:
        sets.append("pipeline_progress = :progress")
        params["progress"] = int(progress)
    if article_count is not None:
        sets.append("article_count = :cnt")
        params["cnt"] = int(article_count)
    try:
        with engine.begin() as _conn:
            _conn.execute(text(f"UPDATE user_scenarios SET {', '.join(sets)} WHERE id = :sid"), params)
    except Exception as _e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"Pipeline {scenario_id}: état final '{status}' non écrit en base: {_e}")
    try:
        with engine.begin() as _conn:
            _conn.execute(text("UPDATE user_scenarios SET pipeline_resume = CAST(:m AS jsonb) WHERE id = :sid"),
                          {"m": json.dumps(resume_mark) if resume_mark else None, "sid": scenario_id})
    except Exception as _e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"Pipeline {scenario_id}: resume mark not written: {_e}")
    if status == "done":
        try:
            with engine.begin() as _conn:
                _conn.execute(text("UPDATE user_scenarios SET pipeline_restarts = 0 WHERE id = :sid"),
                              {"sid": scenario_id})
        except Exception as _e:                               # noqa: BLE001 - jamais bloquant
            logger.warning(f"Pipeline {scenario_id}: budget de relances non remis à zéro: {_e}")
        # Sans `done_sha` (un passage qui n'a pas produit toutes ses sorties, un corpus vide,
        # un passage arrêté par le plafond ou dont l'extraction tourne encore), l'empreinte
        # d'un passage précédent est EFFACÉE : elle ne dit plus ce que les sorties portent, et
        # un épinglage doit relancer.
        try:
            with engine.begin() as _conn:
                if budget_paused_at:
                    _conn.execute(text(_hold_mark_sql() + " WHERE id = :sid"),
                                  {"sid": scenario_id, "t": float(budget_paused_at),
                                   "by": "brake" if budget_paused_by == "brake" else "ceiling",
                                   "new_hours": _relaunch_new_scenario_hours()})
                    _write_run_sha(_conn, scenario_id, None)
                elif extraction_left_running or resume_mark:
                    _write_run_sha(_conn, scenario_id, None)
                    if extraction_left_running:
                        _mark_awaiting_extraction(_conn, scenario_id, done_sha, read_from)
                else:
                    _conn.execute(text("UPDATE user_scenarios SET pipeline_done_at = NOW(), "
                                       "pipeline_budget_paused_at = NULL, pipeline_budget_paused_by = NULL, "
                                       "pipeline_budget_resumes_alone = NULL "
                                       "WHERE id = :sid"), {"sid": scenario_id})
                    _write_run_sha(_conn, scenario_id,
                                   _sha_of_what_was_read(_conn, scenario_id, done_sha, read_from), read_from)
        except Exception as _e:                               # noqa: BLE001 - jamais bloquant
            logger.warning(f"Pipeline {scenario_id}: fin du pipeline (fini / en attente du budget) "
                           f"non écrite: {_e}")


def _hold_mark_sql() -> str:
    """La marque d'un passage que le plafond quotidien ou le frein du panneau a laissé en
    attente, sans sa clause WHERE : l'instant du refus (`:t`, en secondes), ce qui l'a refusé
    (`:by`), et la DÉCISION prise à cet instant, écrite avec elle : le scénario y était-il
    neuf, donc reprendra-t-il seul (schema_boot.budget_resume_decision_sql, avec l'âge en
    vigueur à ce refus, `:new_hours`) ? Écrite une fois, elle ne suit plus l'âge que le
    panneau change ensuite : sa carte dit ce que la relance fera (schema_boot.budget_resume_sql)."""
    from .schema_boot import budget_resume_decision_sql  # lazy: keeps the import list short
    return ("UPDATE user_scenarios SET pipeline_budget_paused_at = to_timestamp(:t), "
            "pipeline_budget_paused_by = :by, "
            f"pipeline_budget_resumes_alone = {budget_resume_decision_sql('to_timestamp(:t)')}")


def _relaunch_new_scenario_hours() -> int:
    """L'âge d'un scénario neuf en vigueur maintenant (schema_boot.relaunch_new_scenario_hours)."""
    from .schema_boot import relaunch_new_scenario_hours  # lazy: keeps the import list short
    return relaunch_new_scenario_hours()


def _sha_of_what_was_read(conn, scenario_id: str, sha: str | None, read_from) -> str | None:
    """`sha`, ou None quand le sous-ensemble pertinent a bougé (`corpus_moved_at`) après
    `read_from`, l'heure à laquelle le passage a commencé à le lire : ses générateurs ne
    l'ont pas lu, et un épinglage doit relancer. Sans `read_from`, None : on ne peut pas dire
    depuis quand le passage a lu, et l'épinglage compare le corpus à cette heure-là (cf.
    scenarios._pipeline_is_current). Lu dans la transaction de la fin du passage, sous un
    point de sauvegarde ; dans le doute, None."""
    if not sha:
        return None
    if read_from is None:
        logger.info(f"Pipeline {scenario_id}: heure de lecture inconnue : pas d'empreinte, l'épinglage relancera.")
        return None
    from .scenario_store import corpus_moved_at, is_stale
    try:
        with conn.begin_nested():
            moved = corpus_moved_at(conn, scenario_id)
    except Exception as _e:                                   # noqa: BLE001 - dans le doute, pas d'empreinte
        logger.warning(f"Pipeline {scenario_id}: mouvement du corpus non lu: {_e}")
        return None
    if is_stale(read_from, moved):
        logger.info(f"Pipeline {scenario_id}: le sous-ensemble pertinent a bougé pendant le passage, après "
                    f"qu'il a commencé à le lire : pas d'empreinte, l'épinglage relancera.")
        return None
    return sha


def _write_run_sha(conn, scenario_id: str, sha: str | None, read_from=None) -> None:
    """L'empreinte de ce que le dernier passage complet a lu (`pipeline_done_sha`) et l'heure
    à laquelle il a commencé à le lire (`pipeline_done_read_at`, `read_from`), ou leur
    effacement (None), ensemble, dans la transaction qui écrit la fin du passage, sous un
    point de sauvegarde : une base sans les colonnes garde au moins la fin du passage, et
    une empreinte n'est jamais écrite sans son heure (`_sha_of_what_was_read` n'en rend pas
    sans elle). Jamais bloquant."""
    try:
        with conn.begin_nested():
            conn.execute(text("UPDATE user_scenarios SET pipeline_done_sha = :sha, "
                              "pipeline_done_read_at = CAST(:at AS TIMESTAMP) WHERE id = :sid"),
                         {"sid": scenario_id, "sha": sha, "at": read_from if sha else None})
    except Exception as _e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"Pipeline {scenario_id}: empreinte du passage non écrite: {_e}")


def _mark_awaiting_extraction(conn, scenario_id: str, done_sha: str | None, read_from) -> None:
    """What the end of a pass that left its extraction running needs to write that end later,
    kept in its record (`pipeline_pass.awaits_extraction`: `sha`, `read_from` ISO): the hook in
    memory goes with the process, while the extraction's request survives a restart and
    resumes (extraction.resume_requested_extractions). Without this, a pass whose extraction a
    deploy cut never got `pipeline_done_at` nor its fingerprint, and every pin relaunched a full
    paid pass on an unchanged corpus. Under a savepoint; never blocking."""
    _rf = read_from.isoformat() if hasattr(read_from, "isoformat") else read_from
    try:
        with conn.begin_nested():
            conn.execute(text(
                "UPDATE user_scenarios SET pipeline_pass = COALESCE(pipeline_pass, '{}'::jsonb) "
                "|| jsonb_build_object('awaits_extraction', CAST(:a AS jsonb)) WHERE id = :sid"),
                {"sid": scenario_id, "a": json.dumps({"sha": done_sha, "read_from": _rf})})
    except Exception as _e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"Pipeline {scenario_id}: pass awaiting its extraction not recorded: {_e}")


#: The scenarios whose pass end waits on an extraction hook in THIS process (the pass's own, or
#: one `close_pipelines_after_their_extraction` set after a restart): never two hooks for one end.
_pipeline_end_hooked: set[str] = set()


def close_pipelines_after_their_extraction(requested: set[str]) -> int:
    """The passes that ended leaving their extraction running and whose end is still unwritten
    (`pipeline_pass.awaits_extraction`, status `done`) with no hook in this process: a restart
    took the hook. Their end is written when their extraction ends: a hook on the job running
    now (the request resumed after the restart), or at once when none runs and no request is
    left to resume (`requested`: the scenarios whose request still resumes by itself), as the
    hook would have when the job ended. Called by the extraction's resume loop, after it started
    the due requests. Returns how many passes it hooked or closed. Never raises."""
    from .extraction import extraction_running, when_extraction_ends  # lazy, like the extraction step
    try:
        with engine.connect() as _c:
            rows = _c.execute(text(
                "SELECT id, pipeline_pass->'awaits_extraction' AS a FROM user_scenarios "
                "WHERE pipeline_status = 'done' AND pipeline_pass->'awaits_extraction' IS NOT NULL")).all()
    except Exception as _e:                                   # noqa: BLE001 - the next look
        logger.warning(f"close_pipelines_after_their_extraction: {_e}")
        return 0
    count = 0
    for sid, awaits in rows:
        sid = str(sid)
        awaits = awaits if isinstance(awaits, dict) else {}
        running = extraction_running(sid)
        with _pipeline_jobs_lock:
            if sid in _pipeline_end_hooked or (not running and sid in requested):
                continue
            _pipeline_end_hooked.add(sid)

        def _at_the_end(_paused, _sid=sid, _a=awaits):
            try:
                _close_pipeline_after_extraction(_sid, _paused, done_sha=_a.get("sha"),
                                                 read_from=_read_mark_of(_a.get("read_from")))
            finally:
                with _pipeline_jobs_lock:
                    _pipeline_end_hooked.discard(_sid)
        try:
            when_extraction_ends(sid, _at_the_end)
            count += 1
            logger.info(f"Pipeline {sid}: its end, cut by a restart while its extraction ran, is written "
                        + ("when the resumed extraction ends." if running else "now."))
        except Exception as _e:                               # noqa: BLE001 - one scenario never stops the others
            with _pipeline_jobs_lock:
                _pipeline_end_hooked.discard(sid)
            logger.warning(f"close_pipelines_after_their_extraction {sid}: {_e}")
    return count


def _close_pipeline_after_extraction(scenario_id: str, paused: str | None,
                                     done_sha: str | None = None, read_from=None) -> None:
    """La fin, en base, d'un pipeline qui a laissé son extraction tourner en arrière-plan,
    appelée par la fin de l'extraction (`extraction.when_extraction_ends`).

    Le pipeline n'attend l'extraction qu'un temps borné (EXTRACTION_WAIT_S), puis finit ses
    étapes et rend la main pendant qu'elle continue. Il écrivait alors `pipeline_done_at`,
    sans rien savoir de la suite : l'extraction arrêtée une heure plus tard par le plafond
    quotidien de dépense restait partielle, et le scénario neuf, devenu « fini », n'était
    jamais relancé le lendemain. C'est maintenant la fin de l'extraction qui le dit :
      - arrêtée par le plafond (`paused` en porte la raison) : en attente du budget
        (`pipeline_budget_paused_at`), avec la règle de toute pause par le plafond
        (schema_boot.budget_resume_sql) : un scénario neuf à ce refus reprend seul le
        lendemain, un existant attend qu'on le relance ;
      - arrêtée par le frein du panneau d'administration : de même, en attente
        (`pipeline_budget_paused_by = 'brake'`), et un scénario neuf reprend dès que le frein
        est relâché ;
      - sinon : le pipeline est allé au bout, `pipeline_done_at`, comme à sa fin, avec
        l'empreinte de ce qu'il a lu (`done_sha`, depuis `read_from`, cf.
        `_persist_pipeline_end`).
    Seulement si ce pipeline est encore le dernier, fini « done » : un pipeline relancé
    depuis attend la même extraction et lira sa fin lui-même. Jamais bloquant.

    La marque est datée de l'arrêt de l'extraction (`extraction_paused_at`), pas de sa fin :
    entre les deux, ses appels en vol finissent, et un plafond relevé dans cet intervalle
    laissait la marque postérieure au relèvement, donc attendre minuit (cf. `_hold_of_this_run`)."""
    import time as _t
    import llm_usage as _lu
    by = _lu.hold_kind(paused)
    refused = by is not None
    _stopped_at = None
    if refused:
        try:
            from .extraction import extraction_paused_at  # lazy, like the extraction step
            _stopped_at = extraction_paused_at(scenario_id)
        except Exception:                                     # noqa: BLE001 - then its end dates it
            _stopped_at = None
    try:
        with engine.begin() as _conn:
            # Its record no longer waits: this end is written (or a newer pass owns the row).
            _conn.execute(text("UPDATE user_scenarios SET pipeline_pass = pipeline_pass - 'awaits_extraction' "
                               "WHERE id = :sid AND pipeline_pass IS NOT NULL"), {"sid": scenario_id})
            if refused:
                hit = _conn.execute(text(
                    _hold_mark_sql() + " WHERE id = :sid AND pipeline_status = 'done' RETURNING id"),
                    {"sid": scenario_id, "t": _stopped_at if _stopped_at is not None else _t.time(),
                     "by": by, "new_hours": _relaunch_new_scenario_hours()}).first()
            else:
                hit = _conn.execute(text(
                    "UPDATE user_scenarios SET pipeline_done_at = NOW(), pipeline_budget_paused_at = NULL, "
                    "pipeline_budget_paused_by = NULL, pipeline_budget_resumes_alone = NULL "
                    "WHERE id = :sid AND pipeline_status = 'done' RETURNING id"), {"sid": scenario_id}).first()
                if hit:
                    _write_run_sha(_conn, scenario_id,
                                   _sha_of_what_was_read(_conn, scenario_id, done_sha, read_from), read_from)
    except Exception as _e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"Pipeline {scenario_id}: fin après l'extraction non écrite: {_e}")
        return
    if not hit or not refused:
        return
    from .schema_boot import budget_pause_resumes_alone  # lazy: keeps the import list short
    _resume = "auto" if budget_pause_resumes_alone(scenario_id) else "manual"
    if _resume == "manual":
        # Its extraction waits with it, as before the pipeline's step recorded a request.
        from .extraction import drop_pipeline_request  # lazy, like the extraction step
        drop_pipeline_request(scenario_id)
    # Le job en mémoire de ce passage, s'il est encore là, le dit aussi (cf. _end_pipeline_job).
    _job = _user_scenario_pipeline_jobs.get(scenario_id)
    if _job is not None and _job.get("overall_status") == "done":
        _job["waiting_budget"] = _resume
        _job["waiting_for"] = by
    _what = ("le frein du panneau d'administration" if by == "brake"
             else "le plafond quotidien de dépense")
    logger.warning(f"Pipeline {scenario_id}: extraction arrêtée par {_what} après la fin du pipeline, "
                   f"en attente ({by}, {_resume}).")


def _number_or_none(value: Any) -> float | None:
    """`value` en secondes quand c'en est un nombre fini (pas un booléen), sinon None."""
    import math
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _step_record(before: Any, status: str, fields: dict, now: float) -> dict:
    """L'état d'une étape tel que l'écrit `update_step` : son statut et ses champs, et, quand
    un champ porte la raison d'un refus du plafond quotidien ou du frein du panneau
    (llm_usage.hold_kind), `held_at`, l'instant en secondes où ce refus a eu lieu : celui que
    l'étape donne (`held_at`, l'instant où le job qu'elle attend a été arrêté, cf.
    l'extraction structurée), celui que l'état précédent de l'étape portait déjà, le plus tôt
    des deux, à défaut `now`. Lu par `_hold_of_this_run` pour dater le refus d'un travail
    que la portée du passage n'entend pas (son propre fil, son propre client)."""
    import llm_usage as _lu
    record = {"status": status, **{k: v for k, v in fields.items() if k != "held_at"}}
    try:
        held = any(_lu.hold_kind(v) for k, v in record.items() if k != "status")
    except Exception:                                         # noqa: BLE001 - jamais bloquant
        held = False
    if held:
        known = [t for t in (_number_or_none(fields.get("held_at")),
                             _number_or_none(before.get("held_at")) if isinstance(before, dict) else None)
                 if t is not None]
        record["held_at"] = min(known) if known else float(now)
    return record


def _hold_of_this_run(scope, job: dict | None) -> tuple[float, str] | None:
    """(l'instant en secondes, `ceiling` ou `brake`) du premier refus qui a laissé CE passage
    en attente, ou None : le plafond quotidien de dépense, ou le frein d'urgence du panneau
    d'administration (llm_usage.is_hold_reason). Les mêmes témoins que
    `_budget_refusal_of_this_run`, qui en est la première moitié.

    L'instant d'un refus que seule une étape rapporte (l'extraction structurée, dans son
    propre fil avec son propre client, que la portée n'entend pas) est celui de l'étape
    (`held_at`, cf. `_step_record`), le plus tôt de toutes ; à défaut le départ du passage
    (`started_at`), jamais sa fin. Daté de la fin, un passage refusé par le plafond AVANT que
    le panneau le relève, et fini APRÈS, passait pour refusé après : le worker, qui ne relance
    le jour même que ce que le plafond a refusé avant le relèvement (`ceiling_lifted_at`),
    le laissait attendre minuit alors que les appels étaient permis. Plus tôt que le refus,
    l'instant ne relance rien de trop : la relance attend aussi que les appels soient permis."""
    import time as _t
    try:
        import llm_usage as _lu
        if scope is not None and scope.refused_at:
            return float(scope.refused_at), (_lu.hold_kind(scope.reason) or "ceiling")
        found: tuple[float, str] | None = None
        _start = _number_or_none((job or {}).get("started_at"))
        for _st in ((job or {}).get("steps") or {}).values():
            if not isinstance(_st, dict):
                continue
            for _v in _st.values():
                _kind = _lu.hold_kind(_v)
                if _kind:
                    _at = _number_or_none(_st.get("held_at"))
                    _at = _at if _at is not None else (_start if _start is not None else _t.time())
                    if found is None or _at < found[0]:
                        found = (_at, _kind)
                    break
        return found
    except Exception:                                         # noqa: BLE001 - jamais bloquant
        return None


def _budget_refusal_of_this_run(scope, job: dict | None) -> float | None:
    """L'instant (secondes) où le plafond quotidien de dépense OpenAI a refusé du travail de
    CE passage, ou None.

    Décidé par passage, jamais par processus. Le plafond est commun au processus, et un
    refus du worker de fond, de l'assistant ou du pipeline d'un autre scénario, une seconde
    après le dernier appel payant de ce passage (souvent celui qui a fait franchir les dix
    dollars), marquait ce passage « en attente du budget » : sa carte le disait en pause,
    et un scénario neuf restait neuf, relancé le lendemain (brief, actions et variables
    repayés) et à chaque redémarrage pendant 48 heures. Deux témoins, tous deux de ce
    passage :
      - sa portée (`llm_usage.CeilingScope`, ouverte au départ du passage dans son fil) :
        un appel vérifié dans ce fil, un client créé dans ce fil (les lots le passent à
        leurs ouvriers), ou un `ProviderWatch` créé dans ce fil, arrêtés par le plafond ou
        par la pause qu'il pose ;
      - ses étapes : une étape dont un champ (`error`, `reason`, `paused`, `stopped`) porte
        la raison du plafond, pour le travail qu'elle attend dans un autre fil, avec son
        propre client (l'extraction structurée).

    Le frein d'urgence du panneau d'administration compte comme le plafond : un passage dont
    il a refusé les étapes payantes attend qu'il soit relâché (`_hold_of_this_run` dit lequel)."""
    found = _hold_of_this_run(scope, job)
    return found[0] if found else None


def _stop_pipeline_for_deleted_scenario(scenario_id: str) -> None:
    """Le pipeline d'un scénario supprimé pendant qu'il tournait : arrêté à l'étape où il en
    était, ce que cette étape a écrit depuis la suppression est effacé, et rien n'est écrit
    en base pour un scénario qui n'existe plus ; le job le dit (audit A4-19)."""
    _removed = clean_after_deleted_scenario(scenario_id)
    with _pipeline_jobs_lock:
        _job = _user_scenario_pipeline_jobs.setdefault(scenario_id, {})
        _stopped_at = _job.get("current_step")
        _end_pipeline_job(_job, "cancelled", cancelled=True,
                          message=f"Scénario supprimé pendant le pipeline : arrêté à l'étape « {_stopped_at} ».")
    logger.info(f"Pipeline {scenario_id}: scénario supprimé, arrêté à l'étape {_stopped_at} "
                f"({sum(_removed.values()) if _removed else 0} ligne(s) réécrite(s) effacée(s)).")


def _end_pipeline_job(job: dict, status: str, **fields) -> None:
    """L'état final du job en mémoire : les champs d'abord (message, compteurs, erreur),
    puis `overall_status`, en dernier, pour qu'un lecteur qui voit « done » lise aussi le
    message de ce passage et non celui d'avant (audit A1-19). Le dict est complété, jamais
    remplacé : started_at, heartbeat et les étapes restent."""
    for k, v in fields.items():
        job[k] = v
    job["overall_status"] = status


def _cross_encoder_available() -> bool:
    """Le cross-encoder peut écrire des scores : l'interrupteur est allumé ET une clé est
    là. Lu à l'exécution, comme l'interrupteur lui-même (cf. CROSS_ENCODER_ENABLED) : la
    recherche annonçait un reclassement « en cours » sur la seule présence de la clé."""
    from . import relevance as _rel_mod
    return bool(_rel_mod.CROSS_ENCODER_ENABLED) and bool(os.getenv("COHERE_API_KEY"))


def _rerank_status_after(ce: dict | None) -> str:
    """Ce que le statut d'une recherche dit du cross-encoder une fois son passage fini :
    « skipped » quand il n'a rien pu écrire (éteint, sans clé), « done » sinon. Il disait
    « done » dans les deux cas, et la page lisait un reclassement qui n'existait pas."""
    ce = ce or {}
    if ce.get("skipped_disabled") or ce.get("skipped_no_key") or ce.get("stopped") == "disabled":
        return "skipped"
    return "done"


def _embed_scenario_chunks(scenario_id: str, client, watch, progress=None, page_size: int = 500) -> dict:
    """L'étape 3 du pipeline : les morceaux en attente du scénario, vectorisés.

    Lus PAR PAGE et non tous en mémoire (un corpus de 250 000 articles en met des centaines de
    milliers), écrits par le rédacteur du worker de fond (`_embed_chunks_resilient`) : un lot
    refusé pour son contenu est repris morceau par morceau au lieu d'être perdu entier, et un
    morceau refusé trois fois sort de la file (`embedding_attempts`) au lieu d'être repayé à
    chaque passage (audit A1-14).

    Un refus qui ne dit rien des morceaux (quota, panne, configuration, appel refusé ici) ne
    leur est pas compté, et la page REPREND au premier morceau non tenté : une seule erreur
    passagère sautait le reste de la page, jusqu'à 500 articles sans vecteur pour ce passage,
    donc sans score sémantique et hors du sous-ensemble pertinent que lisent les extractions
    qui suivent. `watch` dit quand s'arrêter : au premier refus de configuration, pendant la
    pause qu'il lit, ou après plusieurs pannes d'affilée sans réponse entre elles.

    `progress(chunks_done, chunks_total, docs_done, docs_total)` après chaque page. Rend
    chunks_total, docs_total, chunks_done, docs_done et errors (les morceaux comptés)."""
    from .documents import EmbeddingStopped, _embed_chunks_resilient
    with engine.connect() as conn:
        total, docs_total = conn.execute(text(f"""
            SELECT COUNT(*), COUNT(DISTINCT c.document_id)
            FROM document_chunk c
            JOIN article_scenarios ars ON ars.document_id = c.document_id
            WHERE ars.scenario_id = :sid AND {pending_embedding_sql('c')}
        """), {"sid": scenario_id}).one()
    total, docs_total = int(total or 0), int(docs_total or 0)
    done, errors, after = 0, 0, 0
    docs_done: set = set()
    while not watch.stopped():
        with engine.connect() as conn:
            page = conn.execute(text(f"""
                SELECT c.id, c.document_id, c.content
                FROM document_chunk c
                JOIN article_scenarios ars ON ars.document_id = c.document_id
                WHERE ars.scenario_id = :sid AND {pending_embedding_sql('c')} AND c.id > :after
                ORDER BY c.id
                LIMIT :n
            """), {"sid": scenario_id, "after": after, "n": page_size}).mappings().fetchall()
        if not page:
            break
        try:
            n_ok, failed_ids = _embed_chunks_resilient(client, [dict(r) for r in page])
            watch.success()
        except EmbeddingStopped as stop:
            n_ok, failed_ids = stop.embedded, stop.failed
            if n_ok or failed_ids:
                watch.success()                      # le fournisseur a répondu au début de la page
            watch.failure(stop.cause)
            _pause_after_llm_error(stop.cause, role="embedding")
            logger.warning(f"Embed {scenario_id}: page interrompue, rien n'est compté aux morceaux"
                           f" non tentés ({redact_keys(stop.cause)[:200]})")
        # Le rédacteur traite la page dans l'ordre : ce qu'il a écrit ou refusé en est le début.
        # Le curseur s'arrête au dernier morceau traité, et le reste est relu au tour suivant.
        handled = page[:n_ok + len(failed_ids)]
        if handled:
            after = int(handled[-1]["id"])
        done += n_ok
        errors += len(failed_ids)
        failed_set = set(failed_ids)
        docs_done.update(r["document_id"] for r in handled if r["id"] not in failed_set)
        if failed_ids:
            with engine.begin() as conn:
                conn.execute(text(
                    "UPDATE document_chunk SET embedding_attempts = COALESCE(embedding_attempts, 0) + 1 "
                    "WHERE id = ANY(CAST(:ids AS bigint[]))"), {"ids": [int(i) for i in failed_ids]})
        if progress is not None:
            progress(done, total, len(docs_done), docs_total)
    return {"chunks_total": total, "docs_total": docs_total, "chunks_done": done,
            "docs_done": len(docs_done), "errors": errors}


def _evidence_step(scenario_id: str, lang: str, enrich_waits: bool, wait_reason: str, update_step) -> None:
    """L'étape « evidence » du pipeline complet : le portrait du corpus, puis le rapport.

    Le portrait est du SQL, il ne coûte rien, et il est MIS EN CACHE : c'est lui que
    l'onglet Preuves attend pendant dix à quatorze secondes à chaque ouverture. Il se
    calcule donc TOUJOURS, attente du seuil comprise ; seul le rapport narratif, un appel
    de modèle sur le sous-ensemble pertinent, attend que le seuil soit choisi (audit
    A1-06). L'attente sautait l'étape entière, portrait compris, et la première ouverture
    de l'onglet repayait les quatorze secondes que ce calcul existe pour épargner.

    Un rapport rendu en erreur (quota, délai, aucun article pertinent) met l'étape en
    ERREUR : elle se lisait « done », et la fin du passage ne pouvait pas savoir qu'il
    n'avait pas produit ce qu'il devait (cf. `pipeline_produced_its_outputs`).

    A report already written over the SAME studies, in the same language, is kept as it is:
    a pass rewrote it an hour later, without being asked, over a reviewer's own (and over the
    one a frozen version quotes). What was read or analysed since makes it out of date, which
    the page says, and its button rewrites it."""
    from .evidence import (brief_kept_for_same_studies, _build_evidence_brief, _generate_evidence_brief_llm,  # lazy: evidence is loaded after this module
                           store_evidence_brief)
    try:
        update_step("evidence", "running")
        _portrait = False
        try:
            _portrait = bool(store_evidence_brief(scenario_id, _build_evidence_brief(scenario_id)))
        except Exception as _e_bs:                           # noqa: BLE001
            logger.warning(f"Evidence brief cache {scenario_id}: {_e_bs}")
        if enrich_waits:
            update_step("evidence", "skipped", reason=wait_reason, portrait=_portrait)
            return
        if brief_kept_for_same_studies(scenario_id, lang):
            update_step("evidence", "done", kept=True)
            return
        _brief = _generate_evidence_brief_llm(scenario_id, lang=lang)
        if isinstance(_brief, dict) and _brief.get("error"):
            update_step("evidence", "error", error=str(_brief["error"])[:500])
        else:
            update_step("evidence", "done")
    except Exception as _e_ev:
        logger.warning(f"Evidence brief pipeline {scenario_id}: {_e_ev}")
        update_step("evidence", "error", error=str(_e_ev))


def pipeline_produced_its_outputs(steps: dict | None, waited_for_threshold: bool,
                                  threshold_chosen_now: bool) -> bool:
    """Le passage a produit ce qu'il devait : aucune étape en erreur, et aucun générateur
    laissé à attendre un seuil qui est choisi depuis. Seul un tel passage écrit l'empreinte
    de ce qu'il a lu (`pipeline_done_sha`), sur laquelle un épinglage répond « à jour » sans
    rien relancer (audit A4-22) : elle s'écrivait pour TOUT passage fini, si bien qu'un
    épinglage ne relançait plus un passage dont le brief, les variables et les actions
    avaient échoué pendant une pause du quota, ni celui qui avait attendu un seuil appliqué
    pendant qu'il tournait. Pure."""
    if waited_for_threshold and threshold_chosen_now:
        return False
    return not any(isinstance(s, dict) and s.get("status") == "error" for s in (steps or {}).values())


def _run_user_scenario_full_pipeline(scenario_id: str, query: str, filters: dict,
                                     max_results: int = LIVE_MAX_PER_SOURCE, lang: str | None = None,
                                     resume: dict | None = None) -> None:
    # max_results : MÊME plafond par source que le populate appelé par l'API
    # (LIVE_MAX_PER_SOURCE, 2000 par défaut). Il valait 500 ici, d'où deux corpus
    # différents pour la même requête selon qu'elle partait de l'interface ou de l'API
    # (25 140 contre 30 511 documents sur « (AI OR ML OR DL) AND infection »).
    """
    Pipeline complet d'enrichissement pour un scénario utilisateur.
    Ordre optimal :
    1. ingest    – Ingestion multi-sources (PubMed+OpenAlex+Crossref+EuropePMC+Preprints+SemanticScholar+DOAJ+ClinicalTrials.gov+CORE+arXiv+OpenAIRE)
    2. fulltext  – Récupération full-text (PMC→EuropePMC→Unpaywall) pendant que les IDs sont frais
    3. embed     – Embeddings sur title+abstract+fulltext chunks (contenu enrichi)
    4. rerank    – Score cosinus via pgvector (pas de re-embedding API)
    5. pico      – Extraction PICO (LLM) : le résumé, plus les méthodes et les résultats du
                   texte intégral quand il existe, et le résultat principal de l'article ;
                   puis ce résultat pour les PICO pertinents écrits avant ce champ
    6. metadata  – Extraction métadonnées étude (LLM)
    7. clustering – K-means sur embeddings pgvector

    `resume` (a pass that resumes another one: schema_boot._relaunch_orphans after a restart,
    schema_boot.resume_cut_pipelines once the provider answers again): {"from": the first step
    the pass it resumes left unfinished or the provider cut, None when it finished them all,
    "why": "restart", "crash" or "provider", "pass": that pass's record (`pipeline_pass`),
    "fruitless": the resumes in a row the provider cut again at the same step}. Every step
    runs as in any pass, and finds nothing left to do where that pass did it, except the
    steps it takes over from that pass (`scenario_store.carried_steps`), never redone: a
    clustering, a concept map, a brief, a spec or actions it finished before `from`, and its
    extraction, whose request carries it on by itself. Taken over only while the question, the
    threshold, the language and the nature are those that pass read (`pipeline_run_sha`).
    """
    from .variables import _generate_variables_from_pico  # lazy: variables is loaded after this module
    # Ces deux noms n'étaient importés nulle part dans ce module : l'étape cross-encoder
    # (depuis #322) et les étapes PICO et métadonnées (depuis #278) levaient un NameError à
    # chaque pipeline complet, rattrapé par le try de l'étape et rangé en « error ». Le
    # PICO, extrait aussi en arrière-plan à l'ingestion, ne manquait guère ; les
    # MÉTADONNÉES, elles, n'avaient pas d'autre chemin automatique : sur HPAI_last, 23 %
    # des articles en portaient (type d'étude, effectif, risque de biais, quality_score),
    # et les niveaux de preuve du brief se calculaient sur ce quart.
    # `tests/test_no_undefined_names.py` passe désormais tout le paquet au crible.
    from .relevance import _run_cross_encoder_rerank, _run_semantic_rerank_inline  # lazy: relevance is loaded after this module
    import time as _time
    import llm_usage as _llm_usage

    # L'étape 4 s'appelait « rerank » et n'était qu'un cosinus sur les embeddings
    # stockés : elle n'écrivait JAMAIS rerank_score. L'utilisateur voyait donc une étape
    # de rerank réussir sans qu'un seul score de rerank existe, et le cross-encoder, lui,
    # ne tournait que sur le chemin /populate. Deux étapes, nommées pour ce qu'elles font.
    # Leur ordre : `scenario_store.STEP_ORDER`, que lisent aussi le lanceur, la relance au
    # démarrage et la réponse de la route (audit A1-16).

    _step_write_state: dict = {}
    # This pass's record in the base (`pipeline_pass`): its steps and what it read, which a
    # resume reads after a restart (the job in memory goes with the process). `_carry`: the steps
    # this pass takes over from the pass it resumes (decided once the question it reads is known).
    _pass_meta: dict[str, Any] = {"sha_at_start": None, "read_from": None}
    _resumed_pass: dict = resume.get("pass") if resume and isinstance(resume.get("pass"), dict) else {}
    # The steps it may take over, in its own record from its start: a restart that cuts this
    # resumed pass before it reaches them leaves them to the next resume, never to be paid again.
    # With what that pass read, which they were written from.
    _carry: dict[str, dict] = carried_steps(_resumed_pass.get("steps"), resume.get("from")) if resume else {}
    if resume:
        _pass_meta["resumed"] = {"from": resume.get("from"), "why": resume.get("why")}
        if _carry:
            _pass_meta.update(sha_at_start=_resumed_pass.get("sha_at_start"),
                              read_from=_resumed_pass.get("read_from"))
    _taken: set[str] = set()

    def _write_pass(steps_now: dict) -> None:
        """This pass's record in the base, its steps as they stand. Never blocking: a pass whose
        record is not written is resumed from the step the base names (`pipeline_step`)."""
        try:
            _rec = json.dumps({**_pass_meta, "steps": steps_now}, default=str)
            with engine.begin() as _conn:
                _conn.execute(text("UPDATE user_scenarios SET pipeline_pass = CAST(:p AS jsonb) WHERE id = :sid"),
                              {"p": _rec, "sid": scenario_id})
        except Exception as _e:                               # noqa: BLE001 - jamais bloquant
            logger.warning(f"Pipeline {scenario_id}: pass record not written: {_e}")

    def update_step(step: str, status: str, **kwargs):
        import time as _hb
        # Un scénario supprimé pendant le pipeline : on s'arrête ICI, avant d'écrire quoi
        # que ce soit, et le gestionnaire de fin efface ce que l'étape en cours a écrit. Le
        # pipeline continuait d'écrire liens, réglages et scores pour un scénario disparu
        # (audit A4-19). Chaque étape commence par cet appel : il s'arrête au plus tard à
        # l'étape suivante.
        if scenario_deleted(scenario_id):
            raise ScenarioDeleted(scenario_id)
        # Sous le verrou des jobs : la route de statut en prend une copie sous le même
        # verrou (audit A3-14).
        with _pipeline_jobs_lock:
            job = _user_scenario_pipeline_jobs.get(scenario_id, {})
            job["current_step"] = step
            job["heartbeat"] = _hb.time()           # signe de vie : lu par le garde « already_running »
            job["steps"] = job.get("steps", {})
            # `held_at` : l'instant d'un refus du plafond ou du frein que l'étape rapporte (cf.
            # _step_record), qui date la marque d'attente du passage (_hold_of_this_run).
            job["steps"][step] = _step_record(job["steps"].get(step), status, kwargs, job["heartbeat"])
            job["overall_status"] = "running"
            _user_scenario_pipeline_jobs[scenario_id] = job
            _steps_snapshot = {k: (dict(v) if isinstance(v, dict) else v) for k, v in job["steps"].items()}
        # La base et le journal à chaque transition, sinon toutes les
        # PIPELINE_STEP_WRITE_EVERY_S secondes au plus (`step_write_due`, audit A1-22) ;
        # l'état en mémoire ci-dessus suit chaque tic.
        if not step_write_due(_step_write_state, step, status, _hb.time()):
            logger.debug(f"Pipeline {scenario_id} [{step}]: {status} {kwargs}")
            return
        step_idx = STEP_ORDER.index(step) if step in STEP_ORDER else 0
        progress = int((step_idx / len(STEP_ORDER)) * 100)
        _written = None
        try:
            with engine.begin() as _conn:
                _written = _conn.execute(text("""
                    UPDATE user_scenarios
                    SET pipeline_status = 'running',
                        pipeline_step = :step,
                        pipeline_progress = :progress,
                        pipeline_started_at = COALESCE(pipeline_started_at, NOW())
                    WHERE id = :sid
                """), {"step": step, "progress": progress, "sid": scenario_id}).rowcount
        except Exception as _e:
            logger.warning(f"update_step DB write failed: {_e}")
        if _written == 0:
            # La ligne du scénario n'existe plus : supprimé, par ce processus ou un autre.
            raise ScenarioDeleted(scenario_id)
        _write_pass(_steps_snapshot)
        logger.info(f"Pipeline {scenario_id} [{step}]: {status} {kwargs}")
        if status not in ("running", "pending"):
            # La mémoire du processus à la fin de chaque étape : une croissance se date et se
            # place dans le journal (WP-19, audit A0-16).
            log_rss(f"pipeline step {step} ({status})", scenario_id)

    def _taken_over(step: str) -> bool:
        """Does this resumed pass take `step` over from the pass it resumes (`_carry`)? Its record
        is written once, marked `taken_over`, and its work is not redone."""
        if step in _taken:
            return True
        record = _carry.get(step)
        if record is None:
            return False
        fields = {k: v for k, v in record.items() if k != "status"}
        fields["taken_over"] = True
        if step == "extraction":
            # Its job runs again by its request, or has ended: the record says which, now, and
            # the end of this pass waits for it only if it runs (`when_extraction_ends`).
            try:
                from .extraction import extraction_status
                fields["still_running"] = bool(extraction_status(scenario_id).get("running"))
            except Exception:                                 # noqa: BLE001 - then it is not waited for
                fields["still_running"] = False
        update_step(step, str(record.get("status") or "done"), **fields)
        _taken.add(step)
        return True

    def ingest_callback(event: str, value):
        if event == "pubmed_found":
            update_step("ingest", "running", found=value)
        elif event == "scoring":
            # Le passage de scoring de la recherche hébergée : chaque lot est un signe de
            # vie du pipeline (audit A3-05).
            update_step("ingest", "running", scoring=value)

    # Le seuil AU DÉPART de ce passage : s'il a changé en route (quelqu'un a déplacé le
    # curseur pendant que le pipeline tournait), les étapes déjà faites l'ont été sur un
    # autre sous-ensemble, et il faut repasser. Sans cela, appliquer un seuil pendant un
    # pipeline laissait un corpus analysé moitié sur l'ancien, moitié sur le nouveau.
    try:
        _thr_at_start = scenario_threshold_info(scenario_id)["threshold"]
    except Exception:                                        # noqa: BLE001
        _thr_at_start = None
    # L'entrée que le lanceur vient de poser est COMPLÉTÉE, jamais remplacée (audit A1-16) :
    # son heure de départ (le moniteur d'administration dit depuis quand ce passage tourne,
    # et le garde « already_running » lit le signe de vie), et ce que la relance au
    # démarrage y écrit, `auto_restarted` et `restarts`, que ce passage effaçait à son
    # premier pas. Une entrée d'un passage fini (un appel sans lanceur) est remplacée :
    # son message, son erreur ou ses marques d'attente ne sont pas ceux de ce passage-ci.
    import time as _start_clock
    _now = _start_clock.time()
    _this_run = {
        "overall_status": "running",
        "current_step": "ingest",
        "lang": lang or "fr",
        "threshold_at_start": _thr_at_start,
        "started_at": _now, "heartbeat": _now,
        "steps": {**pending_steps(), **{k: dict(v) for k, v in _carry.items()}},
    }
    if resume:
        # A resumed pass says so, and from which step (None: the pass it resumes had finished its
        # steps and was cut while it wrote its end).
        _this_run["resumed_from"] = resume.get("from") or "end"
        _this_run["resume_why"] = resume.get("why")
    with _pipeline_jobs_lock:
        _launcher = _user_scenario_pipeline_jobs.get(scenario_id)
        if _launcher is not None and _launcher.get("overall_status") in ("starting", "running"):
            _this_run["started_at"] = _launcher.get("started_at") or _now
            _launcher.update(_this_run)
        else:
            _user_scenario_pipeline_jobs[scenario_id] = _this_run

    # La portée de CE passage, dans son fil : un refus du plafond quotidien de dépense
    # qu'elle entend est un refus de ses étapes payantes, et de rien d'autre (cf.
    # _budget_refusal_of_this_run). Refermée en sortant, quelle que soit la sortie.
    _ceiling_scope, _ceiling_scope_before = _llm_usage.enter_ceiling_scope()
    try:
        # ── Étape 1 : Ingestion multi-sources ────────────────────────────────────
        update_step("ingest", "running")
        # Si le scénario a DÉJÀ été peuplé (populate terminé - typiquement par la
        # recherche, ensuite sauvegardée en scénario), on NE RE-FÉDÈRE PAS. Une 2ᵉ
        # fédération (live, non déterministe) recalculerait le corpus booléen sur une
        # base entre-temps enrichie par les threads d'arrière-plan de la 1ʳᵉ
        # fédération → le compteur dérivait (recherche = 7, carte = 8). On réutilise
        # le corpus existant et on passe directement à l'enrichissement.
        with engine.connect() as _psc:
            _ps_row = _psc.execute(text(
                "SELECT populate_status, "
                "(SELECT COUNT(DISTINCT document_id) FROM article_scenarios WHERE scenario_id = :sid) AS n "
                "FROM user_scenarios WHERE id = :sid"
            ), {"sid": scenario_id}).mappings().first()
        _corpus_ready = _corpus_already_built(_ps_row)
        if _corpus_ready:
            ingested = int(_ps_row["n"])
            logger.info(f"Pipeline {scenario_id}: corpus déjà construit ({ingested} docs, "
                        f"populate={_ps_row.get('populate_status')}) - fédération sautée pour "
                        f"éviter la dérive du compteur.")
        else:
            # Sous le créneau de recherche du scénario : une recherche déjà en cours est
            # attendue, pas doublée (cf. _ingest_under_the_search_slot).
            ingested = _ingest_under_the_search_slot(scenario_id, query, filters, max_results, ingest_callback)
        # `ingested` from populate is a raw cumulative counter (includes ON CONFLICT duplicates
        # and DB-cache articles). Get the real unique count from DB as the source of truth.
        with engine.connect() as _ic:
            _real_ingested = _ic.execute(text(
                "SELECT COUNT(DISTINCT document_id) FROM article_scenarios WHERE scenario_id = :sid"
            ), {"sid": scenario_id}).scalar() or 0
        update_step("ingest", "done", ingested=_real_ingested, api_results_raw=ingested)

        if _real_ingested == 0:
            # Le détail de ce que chaque source a fait est sur la carte PRISMA : un nombre de
            # sources écrit ici en dur était faux dès qu'une source échouait ou n'était pas
            # lancée (recherche sans préprints). En base aussi : cette sortie laissait
            # `running`, donc un scénario listé pour toujours par /activity et relancé à
            # chaque redémarrage (audit A1-01).
            _persist_pipeline_end(scenario_id, "done", step="done", progress=100, article_count=0)
            _end_pipeline_job(_user_scenario_pipeline_jobs[scenario_id], "done",
                              message="Aucun article trouvé (le détail par source est sur la carte PRISMA).")
            return


        # ── Étape 3 : Embeddings (title_abstract + fulltext_section - contenu enrichi) ────────
        update_step("embed", "running")
        try:
            openai_key = os.getenv("OPENAI_API_KEY")
            if openai_key:
                from llm_usage import MeteredOpenAI as _OAI_emb, ProviderWatch as _EmbWatch
                # Un délai, comme les autres clients du pipeline : sans lui (600 s et deux
                # reprises par défaut), une API pendue gelait l'étape.
                _emb_client = _OAI_emb(api_key=openai_key, timeout=90.0, purpose="pipeline_embed")
                # La pause lue avant chaque page est celle de l'embedding : la commune, ou celle
                # qu'un modèle d'embedding refusé pose sur son seul rôle. Une étape qui ne peut
                # faire aucun appel (interrupteur, frein) n'en tente aucun. Le plafond quotidien
                # ne l'arrête pas (`embedding=True`) : il ne compte que les modèles de chat.
                _emb_watch = _EmbWatch(cooldown=lambda: _openai_pause_reason("embedding"), embedding=True)
                _emb_watch.preflight("pipeline_embed")
                _emb = _embed_scenario_chunks(
                    scenario_id, _emb_client, _emb_watch,
                    progress=lambda d, t, dd, dt: update_step(
                        "embed", "running", docs_done=dd, docs_total=dt, chunks_done=d, chunks_total=t,
                        pct=round(d / t * 100, 1) if t > 0 else 0))
                update_step("embed", "done",
                            docs_embedded=_emb["docs_done"], docs_total=_emb["docs_total"],
                            chunks_embedded=_emb["chunks_done"], chunks_total=_emb["chunks_total"],
                            errors=_emb["errors"], stopped=_emb_watch.reason)
            else:
                update_step("embed", "skipped", reason="Clé OpenAI non configurée")
        except Exception as _emb_ex:
            update_step("embed", "error", error=str(_emb_ex))

        # L'empreinte de ce que le passage va lire (question, seuil, langue, nature), prise
        # AVANT les scores et après la recherche hébergée, qui pose la question d'un
        # scénario neuf (`ensure_scoring_question`). La fin du passage la reprend et
        # n'écrit la sienne que si les deux concordent : prise à la fin seulement, elle
        # enregistrait comme lue une question enregistrée pendant le passage, après ses
        # scores, ou une nature changée après l'étape des variables, et l'épinglage
        # répondait « à jour » sur des scores et un spec qui ne les avaient jamais vues
        # (revue de WP-08). None si elle ne se calcule pas : pas d'empreinte, dans le doute.
        _sha_at_start = _pipeline_run_sha_or_none(scenario_id, query, lang)
        if not _carry:
            _pass_meta["sha_at_start"] = _sha_at_start
        if resume:
            # What this resumed pass takes over from the pass it resumes, never redone: only
            # while it reads what that pass read (question, threshold, language, nature).
            if _carry and (not _sha_at_start or _resumed_pass.get("sha_at_start") != _sha_at_start):
                logger.info(f"Pipeline {scenario_id}: question, threshold, language or nature changed since "
                            f"the pass it resumes: nothing taken over, every step runs.")
                with _pipeline_jobs_lock:
                    _steps_job = (_user_scenario_pipeline_jobs.get(scenario_id) or {}).get("steps")
                    if isinstance(_steps_job, dict):
                        _steps_job.update({k: {"status": "pending"} for k in _carry})
                _carry = {}
                _pass_meta["sha_at_start"] = _sha_at_start
            logger.info(f"Pipeline {scenario_id}: resumed ({resume.get('why')}) from "
                        f"{resume.get('from') or 'its end'}; taken over: {sorted(_carry) or 'nothing'}.")

        # ── Étape 4 : Score SÉMANTIQUE via pgvector (cosinus sur embeddings stockés) ───
        # Ce qui est écrit ici est `similarity_score`, et rien d'autre. Le cross-encoder
        # est l'étape 5, séparée, parce que c'est elle qui écrit `rerank_score`.
        update_step("semantic_scoring", "running")
        try:
            openai_key = os.getenv("OPENAI_API_KEY")
            if openai_key:
                # LA fonction de score de la recherche, et non une copie. Celle-ci plongeait
                # `query[:2000]`, la requête BRUTE avec ses tags PubMed, quand la recherche
                # plonge `embedding_text_for_query` (requête entière, sans tags, #327) : deux
                # vecteurs de requête pour un même scénario, selon le dernier chemin passé.
                # Mesuré sur HPAI_last : les 6 453 articles communs aux deux chemins ont
                # tous changé de score (−0,024 en moyenne), et le seuil réglé pour garder
                # 1 000 articles n'en gardait plus que 288 après une recherche relancée.
                # Tout rebalayer, ou seulement combler les manques ? Le score est le
                # cosinus question-article : à question inchangée, un article déjà scoré
                # donnerait exactement le même nombre. Le pipeline rebalayait pourtant
                # tout à chaque passage, et il repart à chaque redémarrage de l'API.
                from .relevance import needs_full_score_pass, note_full_score_pass
                _full_sem = needs_full_score_pass(scenario_id, query, "semantic")
                _sem_rep: dict = {}
                n_reranked = _run_semantic_rerank_inline(
                    scenario_id, query, missing_only=not _full_sem, report=_sem_rep,
                    # Chaque lot du repli est un signe de vie de l'étape (audit A3-05).
                    progress=lambda p: update_step("semantic_scoring", "running", **p))
                if _full_sem:
                    # L'empreinte du texte que le balayage a comparé, prise à son début : une
                    # question enregistrée pendant ce balayage reste à rescorer, et
                    # l'extraction qui suit ne paie pas le sous-ensemble de l'ancienne.
                    note_full_score_pass(scenario_id, query, "semantic",
                                         scored_sha=_sem_rep.get("scored_query_sha"))
                update_step("semantic_scoring", "done", updated=n_reranked, full_pass=_full_sem)

                # Seuil SÉMANTIQUE = SOFT : on ne supprime JAMAIS d'article du
                # corpus. Le corpus = résultat INTÉGRAL de la requête booléenne
                # (base locale ∪ live) ; le seuil ne fait que distinguer, à
                # l'affichage et en aval (page scénario, modèle), les articles
                # « au-dessus du seuil » (mis en avant) des « sous le seuil »
                # (conservés). Voir get_user_scenario_corpus (above/below_threshold).
                # On recalcule simplement article_count sur le corpus complet.
                try:
                    with engine.begin() as _ac:
                        _ac.execute(text(f"""
                            UPDATE user_scenarios
                            SET article_count = (
                                SELECT COUNT(DISTINCT ars.document_id)
                                FROM article_scenarios ars
                                JOIN literature_document d ON d.id = ars.document_id
                                WHERE ars.scenario_id = :sid
                                  AND {not_duplicate_sql('d')}
                            )
                            WHERE id = :sid
                        """), {"sid": scenario_id})
                except Exception as _ce:
                    logger.warning(f"Post-rerank article_count update {scenario_id}: {_ce}")
            else:
                update_step("semantic_scoring", "skipped", reason="Clé OpenAI non configurée")
        except Exception as e:
            update_step("semantic_scoring", "error", error=str(e))

        # ── Étape 5 : Cross-encoder (c'est CELLE-CI qui écrit rerank_score) ────────────
        # Elle manquait au pipeline complet, c'est-à-dire au chemin normal : huit
        # scénarios de production n'avaient aucun score de rerank pour cette seule
        # raison, et le second seuil ne pouvait donc rien filtrer chez eux.
        # Éteinte, l'étape est dite IGNORÉE, avec sa raison, comme pour une clé absente.
        # Elle passait par « en cours » puis « terminé, 0 noté sur 0 candidat », ce qui se
        # lit comme un corpus déjà noté. L'interrupteur est lu ICI, à l'exécution : le
        # rallumer rend l'étape au pipeline sans toucher à ce code.
        from . import relevance as _rel_mod
        try:
            if not _rel_mod.CROSS_ENCODER_ENABLED:
                update_step("cross_encoder", "skipped", reason="Cross-encoder éteint")
            elif not os.getenv("COHERE_API_KEY"):
                update_step("cross_encoder", "skipped", reason="Clé Cohere non configurée")
            else:
                update_step("cross_encoder", "running")
                # Celle-ci appelle une API PAYANTE, un lot d'articles à la fois : la
                # relancer en entier sur un corpus déjà noté, c'est renvoyer 81 766
                # articles à Cohere pour réécrire les mêmes nombres. À question
                # inchangée, on ne note donc que ce qui n'a pas de note.
                from .relevance import needs_full_score_pass, note_full_score_pass
                _full_ce = needs_full_score_pass(scenario_id, query, "rerank")
                _ce_res = _run_cross_encoder_rerank(scenario_id, query, only_missing=not _full_ce)
                if _ce_res.get("skipped_no_key"):
                    update_step("cross_encoder", "skipped", reason="Clé Cohere non configurée")
                else:
                    if _full_ce and not _ce_res.get("stopped"):
                        note_full_score_pass(scenario_id, query, "rerank",
                                             scored_sha=_ce_res.get("scored_query_sha"))
                    # `stopped` : le fournisseur a refusé et le balayage s'est arrêté avant
                    # la fin (les articles non notés restent sans score, donc gardés).
                    update_step("cross_encoder", "done",
                                scored=_ce_res.get("scored", 0),
                                candidates=_ce_res.get("candidates", 0),
                                batches_failed=_ce_res.get("batches_failed", 0),
                                stopped=_ce_res.get("stopped"),
                                full_pass=_full_ce)
        except Exception as _ce_ex:
            update_step("cross_encoder", "error", error=str(_ce_ex))

        # ── Étape 5 bis : le texte intégral en accès ouvert, dans la portée du pipeline ──
        # Après les scores : la portée « relevant » se lit sur eux, et ils ne lisent que le
        # titre et le résumé (étape 4), si bien que le texte n'avait rien à faire avant.
        # L'étape téléchargeait le texte de TOUT le scénario (17 510 articles pour HPAI_last,
        # dont 1 075 pertinents). Tant qu'une personne n'a pas choisi le seuil, le sous-
        # ensemble pertinent est celui du seuil de départ (0,45), qui peut prendre un tiers
        # d'un corpus : le texte intégral, le PICO et les métadonnées l'ATTENDENT, et le
        # statut du pipeline le dit (`waiting_threshold`).
        #
        # ICI le passage commence à LIRE le sous-ensemble pertinent, et ses propres
        # mouvements du corpus sont derrière lui : la recherche hébergée, le scoring et le
        # cross-encoder, les seules étapes qui écrivent ce qui décide de la pertinence, sont
        # faits ; aucune étape qui suit n'en écrit. Cette heure-ci (la marque de lecture) est
        # ce que l'épinglage compare au corpus : un mouvement fait par un autre après elle
        # (une recherche relancée, une décision de relecture), que les générateurs n'ont pas
        # lu, retient l'empreinte du passage (`_sha_of_what_was_read`), et la marque est
        # gardée avec l'empreinte (`pipeline_done_read_at`) pour qu'un mouvement validé après
        # la fin la suive aussi. Sans cela, l'épinglage répondait « à jour » sur un brief écrit
        # avant ce mouvement, sans le texte intégral ni le PICO des nouveaux articles (revue
        # de WP-08). `pipeline_done_at`, elle, reste la fin du passage.
        _read_from = _pipeline_read_mark(scenario_id)
        if _carry:
            # What this pass takes over was written from what the pass it resumes read, from that
            # pass's mark: the earlier one, so that a move of the corpus since it is one the
            # steps taken over did not read (`_sha_of_what_was_read`). Unknown: no fingerprint.
            _read_from = _read_mark_of(_resumed_pass.get("read_from"))
        if not _carry:
            _pass_meta["read_from"] = _read_from.isoformat() if hasattr(_read_from, "isoformat") else None
        _enrich_scope = pipeline_enrich_scope()
        # Les étapes payantes attendent-elles ? Un seuil choisi, ou un sous-ensemble pertinent
        # au seuil par défaut qui tient sous PIPELINE_AUTO_ENRICH_MAX_ARTICLES (décision du
        # 30 octobre 2026), et elles passent ; aucun article scoré (les embeddings refusés),
        # et rien n'est pertinent : la carte le dit, au lieu de « réglez le seuil »
        # (`pipeline_enrich_gate`).
        # La notation a-t-elle échoué ? L'étape d'embedding arrêtée par une pause, l'étape de
        # score en erreur, ou les embeddings en pause à cet instant (un corpus sans score dont
        # la notation n'a pas échoué attend le seuil, comme avant).
        _steps_now = (_user_scenario_pipeline_jobs.get(scenario_id) or {}).get("steps") or {}
        _scoring_failed = (bool((_steps_now.get("embed") or {}).get("stopped"))
                           or (_steps_now.get("semantic_scoring") or {}).get("status") == "error"
                           or _openai_pause_reason("embedding") is not None)
        try:
            _gate = pipeline_enrich_gate(scenario_id, _enrich_scope, scoring_failed=_scoring_failed)
        except Exception as _e_gate:                          # noqa: BLE001 - l'ancienne règle
            logger.warning(f"Pipeline {scenario_id}: porte de l'enrichissement illisible ({_e_gate})")
            _gate = enrich_gate(_enrich_scope, bool(scenario_threshold_info(scenario_id)["chosen"]),
                                1, 1, 0, 0)
        _enrich_waits = _gate["waits"]
        _unranked = _gate["unranked"]
        _WAIT_REASON = _gate["reason"] or ENRICH_WAIT_REASON
        if _gate["scored"] > 0:
            _mark_ranked(scenario_id)
        if _unranked:
            _user_scenario_pipeline_jobs[scenario_id]["unranked"] = True
        elif _enrich_waits:
            _user_scenario_pipeline_jobs[scenario_id]["waiting_threshold"] = True
            _user_scenario_pipeline_jobs[scenario_id]["waiting_threshold_articles"] = _gate["relevant"]
            _user_scenario_pipeline_jobs[scenario_id]["auto_enrich_max"] = _gate["auto_max"]
        elif _gate["auto"]:
            _user_scenario_pipeline_jobs[scenario_id]["auto_threshold_articles"] = _gate["relevant"]
        if _enrich_waits:
            update_step("fulltext", "skipped", reason=_WAIT_REASON)
        else:
            update_step("fulltext", "running")
            try:
                _ft = download_fulltext(
                    rows_without_fulltext(scenario_id, _enrich_scope),
                    # An article excluded while the step runs is no longer looked for.
                    still_wanted=still_in_scope(scenario_id, _enrich_scope),
                    progress=lambda d, t, f: update_step("fulltext", "running", done=d, total=t, paywall=f,
                                                         pct=round(d / t * 100, 1) if t else 0))
                # Ce que l'étape vient de laisser en erreur, et les erreurs d'avant encore dans
                # leur délai, sont tranchés ICI (réseau seulement) : l'étape d'extraction qui
                # suit lit alors chaque article pertinent, depuis son texte ou depuis son
                # résumé, sans attendre une action que personne ne ferait.
                try:
                    _settle = settle_waiting_fulltexts(scenario_id)
                except Exception as _st_e:                   # noqa: BLE001 - the batch stands
                    logger.warning(f"fulltext {scenario_id}: settling the errors: {_st_e}")
                    _settle = {"total": 0, "fetched": 0, "failed": 0, "errors": 0}
                update_step("fulltext", "done", fetched=_ft["fetched"] + _settle["fetched"], total=_ft["total"],
                            paywall_or_failed=_ft["failed"], errors=_ft.get("errors", 0),
                            retried=_settle["total"], still_errors=_settle["errors"],
                            skipped_recent=_ft.get("skipped_recent", 0),
                            no_longer_wanted=_ft.get("no_longer_wanted", 0), scope=_enrich_scope)
            except Exception as e:
                update_step("fulltext", "error", error=str(e))

        # ── Étape 6 : Extraction PICO ─────────────────────────────────────────────────────
        update_step("pico", "running")
        try:
            openai_key = os.getenv("OPENAI_API_KEY")
            if openai_key and not _enrich_waits:
                from llm_usage import MeteredOpenAI as _OAI, ProviderWatch as _PicoWatch
                from .enrichment import pico_todo_sql, run_pico_rows
                _client = _OAI(api_key=openai_key, timeout=90.0, purpose="pipeline_pico", background=True)
                # Le PICO est AFFICHÉ tel quel (onglet PICO, export CSV) : sa PROSE suit
                # donc la langue de l'interface, comme le reste du pipeline. `study_design`
                # et `finding_direction` restent en anglais : ce sont des identifiants que
                # le code regroupe et compte (digest, carte des concepts), et les traduire
                # scinderait « cohort » et « cohorte » en deux catégories pour le même devis.
                # La sélection (`pico_todo_sql`) et le rédacteur (`run_pico_rows`) sont ceux
                # du lot et du worker de fond : cette étape avait ses propres littéraux, une
                # boucle série, et pouvait payer un article que le worker traitait au même
                # moment (audit A1-08, A5-10).
                _pico_lang = _llm_lang_directive(lang)
                with engine.connect() as conn:
                    pico_rows = conn.execute(text(f"""
                        SELECT ld.id, ld.title, ld.abstract, ld.has_fulltext
                        FROM literature_document ld
                        JOIN article_scenarios asn ON asn.document_id = ld.id
                        WHERE asn.scenario_id = :sid
                          AND ld.project_context = 'literev'
                          AND ({_enrich_gate()})
                          AND {pico_todo_sql('ld')}
                        ORDER BY ld.id
                    """), {"sid": scenario_id}).mappings().fetchall()

                _pico_watch = _PicoWatch(cooldown=_openai_pause_reason)
                _pc = run_pico_rows(pico_rows, _client, lang_directive=_pico_lang, label="Pipeline PICO",
                                    watch=_pico_watch,
                                    progress=lambda d, t: update_step("pico", "running", done=d, total=t))
                pico_extracted = _pc["done"]
                pico_errors = _pc["failed"] + _pc["transient"]
                pico_skipped = _pc["skipped"] + _pc["busy"]
                # Le résultat principal des articles PERTINENTS dont le PICO précède ce champ
                # (écrit avant qu'un rédacteur ne le demande) : une passe courte, une fois
                # par article et mise en cache, sur tous ceux qui en manquent. Le brief,
                # les actions et le spec, plus loin dans ce pipeline, comptent les
                # résultats sur le corpus complet.
                _findings: dict[str, Any] = {}
                try:
                    from .enrichment import run_findings_pass
                    _findings = run_findings_pass(scenario_id, lang_directive=_pico_lang)
                except Exception as _fe:
                    logger.warning(f"Pipeline résultats principaux {scenario_id}: {_fe}")
                    _findings = {"status": "error", "error": str(_fe)[:300]}
                # La fiche d'étude (pays, région, période, effectif) des PICO écrits avant
                # qu'on la demande : une passe courte de même, une fois par article et mise
                # en cache (api/study_card.py). Le brief la compte sur tout le corpus.
                _cards: dict[str, Any] = {}
                try:
                    from .study_card import run_card_pass
                    _cards = run_card_pass(scenario_id)
                except Exception as _ce:
                    logger.warning(f"Pipeline fiches d'étude {scenario_id}: {_ce}")
                    _cards = {"status": "error", "error": str(_ce)[:300]}
                # La couverture sur le périmètre que l'étape couvre (A1-21), PICO de faible
                # confiance compris comme « à reprendre » : la règle du lot.
                from .enrichment import pico_done_sql
                _pico_total_in_scenario, _pico_total_with = _enrich_coverage(
                    scenario_id, pico_done_sql("ld"))
                update_step("pico", "done",
                            extracted_this_run=pico_extracted,
                            total_with_pico=_pico_total_with,
                            total_articles=_pico_total_in_scenario, scope=_enrich_scope,
                            pct=round(_pico_total_with / _pico_total_in_scenario * 100, 1) if _pico_total_in_scenario > 0 else 0,
                            errors=pico_errors,
                            skipped=pico_skipped,
                            paused=_pico_watch.reason,
                            findings_status=_findings.get("status"),
                            findings_filled=_findings.get("done", 0),
                            findings_failed=_findings.get("failed", 0),
                            cards_status=_cards.get("status"),
                            cards_filled=_cards.get("done", 0),
                            cards_failed=_cards.get("failed", 0))
            else:
                update_step("pico", "skipped",
                            reason=_WAIT_REASON if _enrich_waits else "Clé OpenAI non configurée")
        except Exception as e:
            update_step("pico", "error", error=str(e))

        # ── Étape 7 : Extraction métadonnées ─────────────────────────────────
        # Un rattrapage seulement : la fiche de lecture que l'étape PICO vient d'écrire porte
        # le contexte, le financement et le risque de biais, et le score de qualité se
        # calcule dessus (`metadata_todo_sql` écarte ces articles). Restent ceux dont le
        # PICO a été lu avant, ou a échoué.
        update_step("metadata", "running")
        try:
            openai_key = os.getenv("OPENAI_API_KEY")
            if openai_key and not _enrich_waits:
                from llm_usage import MeteredOpenAI as _OAI2, ProviderWatch as _MetaWatch
                from .enrichment import metadata_done_sql, metadata_one, metadata_system_prompt, metadata_todo_sql
                # Un délai, comme tous les autres appels : sans lui, une requête pendue
                # bloquait l'étape, et le pipeline avec elle.
                _client2 = _OAI2(api_key=openai_key, timeout=90.0, purpose="pipeline_metadata", background=True)
                # Le prompt, la sélection et le rédacteur sont ceux du lot /metadata/extract :
                # l'étape avait les siens, déjà divergents, et sans compteur d'essais un
                # échec déterministe était repayé à chaque passage (audit A1-07, A5-02).
                # Seul `primary_outcome` est de la prose affichée : il suit la langue de
                # l'interface, les autres champs restent des identifiants anglais.
                system_prompt_meta = metadata_system_prompt(lang)
                with engine.connect() as conn:
                    meta_rows = conn.execute(text(f"""
                        SELECT ld.id, ld.title, ld.abstract, ld.source, ld.year,
                               ld.citation_count, ld.open_access,
                               ld.study_design, ld.sample_size
                        FROM literature_document ld
                        JOIN article_scenarios asn ON asn.document_id = ld.id
                        WHERE asn.scenario_id = :sid
                          AND ld.project_context = 'literev'
                          AND ({_enrich_gate()})
                          AND {metadata_todo_sql('ld')}
                        ORDER BY ld.id
                    """), {"sid": scenario_id}).mappings().fetchall()

                _meta_watch = _MetaWatch(cooldown=_openai_pause_reason)
                meta_extracted = 0
                meta_errors = 0
                meta_skipped = 0
                for _k, row in enumerate(meta_rows):
                    if _meta_watch.stopped():
                        # Le reste est sauté d'un coup : il dormait 50 ms par article sans
                        # rien demander, des heures sur un grand corpus.
                        meta_skipped += len(meta_rows) - _k
                        break
                    _mo = metadata_one(row, _client2, system_prompt_meta, label="Pipeline metadata",
                                       watch=_meta_watch)
                    if _mo == "done":
                        meta_extracted += 1
                    elif _mo == "skipped":
                        meta_skipped += 1
                    else:
                        meta_errors += 1
                    _time.sleep(0.05)
                # Total coverage from DB (includes previously extracted articles)
                _meta_total_in_scenario, _meta_total_with = _enrich_coverage(
                    scenario_id, metadata_done_sql("ld"))
                update_step("metadata", "done",
                            extracted_this_run=meta_extracted,
                            total_with_metadata=_meta_total_with,
                            total_articles=_meta_total_in_scenario, scope=_enrich_scope,
                            pct=round(_meta_total_with / _meta_total_in_scenario * 100, 1) if _meta_total_in_scenario > 0 else 0,
                            errors=meta_errors,
                            skipped=meta_skipped,
                            paused=_meta_watch.reason)
            else:
                update_step("metadata", "skipped",
                            reason=_WAIT_REASON if _enrich_waits else "Clé OpenAI non configurée")
        except Exception as e:
            update_step("metadata", "error", error=str(e))

        # ── Étape 8 : Extraction structurée ───────────────────────────────────
        # Les observations (sexe, age, profession, EPI, cas et populations, avec leur
        # citation) ne s'extrayaient QUE sur un bouton. Un relecteur qui posait un seuil
        # voyait donc, indéfiniment, « extraire les 472 articles restants », et tout ce
        # qui lit l'extraction (le brief, la géographie, les estimations groupées, les
        # réponses de l'assistant) portait sur une extraction partielle sans le dire.
        # C'est maintenant une étape comme les autres : TOUS les articles pertinents qui
        # n'en ont pas encore, jamais un échantillon, et le pipeline l'ATTEND pour que
        # les étapes suivantes lisent ce qu'elle vient d'écrire.
        if _taken_over("extraction"):
            pass
        else:
            update_step("extraction", "running")
            try:
                from .extraction import extraction_status, start_extraction
                from .scenario_store import is_one_health, profile_refusal
                # A generic review (scenario_store, PROFILES) has no One Health extraction to
                # make: its common study card and its own grid are read elsewhere.
                _one_health = is_one_health(scenario_id)
                _ex0 = extraction_status(scenario_id) if _one_health else {}
                if not _one_health:
                    update_step("extraction", "skipped", reason=profile_refusal())
                elif _enrich_waits:
                    update_step("extraction", "skipped", reason=_WAIT_REASON)
                elif not os.getenv("OPENAI_API_KEY"):
                    update_step("extraction", "skipped", reason="Clé OpenAI non configurée")
                elif not _ex0.get("n_pending"):
                    # Rien à lire : y compris quand des articles ATTENDENT leur texte intégral
                    # (lus une fois, quand son issue sera définitive, `n_waiting_fulltext`). Le
                    # passage est daté : la relance de fond des erreurs de texte intégral lancera
                    # leur lecture une fois leur issue tranchée.
                    if _ex0.get("n_waiting_fulltext"):
                        from .extraction import note_extraction_step
                        note_extraction_step(scenario_id)
                    update_step("extraction", "done", relevant=_ex0.get("n_relevant", 0),
                                extracted=_ex0.get("n_extracted", 0), pending=0,
                                waiting_fulltext=_ex0.get("n_waiting_fulltext", 0),
                                observations=_ex0.get("n_observations", 0))
                else:
                    # Le nom du scénario sert d'indice de maladie dans le prompt, comme
                    # pour le bouton : sans lui l'étape extrairait autrement que lui.
                    try:
                        _ex_hint = (_get_user_scenario_or_404(scenario_id) or {}).get("name")
                    except Exception:                            # noqa: BLE001
                        _ex_hint = None
                    # Recorded as the scenario's request (`persist="pipeline"`): a restart or an
                    # outage that cuts it, it resumes by itself (api/extraction.py), and a resume
                    # of this pass that starts after this step takes it over instead of waiting.
                    _ex_out = start_extraction(scenario_id, _ex_hint, 0, persist="pipeline")
                    # `scores_stale` : la question de scoring a changé et le corpus n'est pas
                    # encore rescoré sur elle (un balayage arrêté en route) : rien n'est payé
                    # sur le sous-ensemble de l'ancienne question.
                    if _ex_out.get("status") in ("no_llm", "paused", "scores_stale"):
                        update_step("extraction", "skipped",
                                    reason=_ex_out.get("reason") or _ex_out.get("status"))
                    else:
                        # Attente bornée : une extraction qui dure (plusieurs milliers
                        # d'articles) ne doit pas retenir le pipeline pour toujours. Passé le
                        # budget, elle CONTINUE en arrière-plan et l'étape le dit, au lieu de
                        # se déclarer finie.
                        _ex_budget = _extraction_wait_budget_s()
                        _ex_t0 = _time.time()
                        _ex = _ex0
                        while True:
                            _time.sleep(3)
                            _ex = extraction_status(scenario_id)
                            if not _ex.get("running"):
                                break
                            _job = _ex.get("job") or {}
                            _tot, _dn = int(_job.get("total") or 0), int(_job.get("done") or 0)
                            update_step("extraction", "running", done=_dn, total=_tot,
                                        failed=int(_job.get("failed") or 0),
                                        pct=round(_dn / _tot * 100, 1) if _tot else 0)
                            if _time.time() - _ex_t0 > _ex_budget:
                                break
                        # `paused` : la raison qui a arrêté l'extraction avant la fin (son job tourne
                        # dans son propre fil, avec son propre client), lue par la fin du passage ;
                        # `held_at`, l'instant où elle a été arrêtée, qui date l'attente du passage.
                        update_step("extraction",
                                    "running" if _ex.get("running") else "done",
                                    relevant=_ex.get("n_relevant", 0),
                                    extracted=_ex.get("n_extracted", 0),
                                    pending=_ex.get("n_pending", 0),
                                    waiting_fulltext=_ex.get("n_waiting_fulltext", 0),
                                    observations=_ex.get("n_observations", 0),
                                    still_running=bool(_ex.get("running")),
                                    paused=(_ex.get("job") or {}).get("paused"),
                                    held_at=(_ex.get("job") or {}).get("paused_at"))
            except Exception as e:
                update_step("extraction", "error", error=str(e))

        # ── Étape 9 : Clustering (UMAP+HDBSCAN avec fallback KMeans) ────────────
        if _taken_over("clustering"):
            pass
        else:
            update_step("clustering", "running")
            try:
                # Clustering du pipeline sur le SOUS-ENSEMBLE PERTINENT (≥ seuil sémantique
                # OU inclus manuellement ; jamais exclus) - cohérent avec le clustering à la
                # demande et le knowledge graph.
                _thr = _get_scenario_threshold(scenario_id)
                cl_docs, _cl_total = _clustering_docs(scenario_id, _thr)   # plafonné (CLUSTER_MAX_DOCS)

                if len(cl_docs) >= 5:
                    texts = [f"{d['title']} {d['abstract'] or ''}" for d in cl_docs]

                    # ── Embeddings → UMAP → HDBSCAN (cœur partagé _cluster_core) ──
                    _cc = _cluster_core(cl_docs, texts, openai_key=None,
                                        allow_openai_embeddings=False, tfidf_min_df=1)
                    # Les documents PROJETÉS : un document sans vecteur stocké est laissé hors de
                    # la carte (et compté), plus posé au centroïde (audit A7-14).
                    cl_docs = _cc["docs"]
                    labels = _cc["labels"]
                    method_used = _cc["method"]
                    logger.info(f"Pipeline clustering {scenario_id}: {len(cl_docs)} docs projected "
                                f"({_cc['n_no_vector']} without a vector left out), "
                                f"source={_cc['embedding_source']}, method={method_used}, "
                                f"projection={_cc['projection']}")

                    n_clusters = len(set(int(l) for l in labels if int(l) != -1))

                    # ── Persister en DB ───────────────────────────────────────────
                    with engine.begin() as _cl_conn:
                        for _cl_idx, _cl_doc in enumerate(cl_docs):
                            _cl_id = int(labels[_cl_idx])
                            _cl_conn.execute(text("""
                                UPDATE article_scenarios
                                SET cluster_id = :cid, cluster_label = :clabel
                                WHERE scenario_id = :sid AND document_id = :did
                            """), {
                                "cid": _cl_id,
                                "clabel": f"Cluster {_cl_id + 1}" if _cl_id != -1 else "Non-classés",
                                "sid": scenario_id,
                                "did": _cl_doc["id"],
                            })

                    # Cache de visualisation : MÊME helper que le calcul en arrière-plan
                    # (plus de duplication) → le cache DB, et lui seul. AVEC les résumés,
                    # dans la langue de l'interface qui a lancé le pipeline : la première
                    # ouverture de l'onglet ne doit rien attendre (avant : « sans résumés, générés
                    # à la première ouverture » - soit 12 appels LLM sous les yeux de l'utilisateur).
                    _cl_payload = _build_clusters_payload(scenario_id, cl_docs, _cc, with_summaries=True,
                                                          openai_key=os.getenv("OPENAI_API_KEY"),
                                                          lang=lang or "fr", n_docs_total=_cl_total)
                    _persist_clustering_result(scenario_id, _cl_payload)
                    update_step("clustering", "done", n_clusters=n_clusters, n_docs=len(cl_docs),
                                n_docs_total=_cl_total, method=method_used)
                else:
                    update_step("clustering", "skipped", reason=f"Corpus insuffisant ({len(cl_docs)} articles)")
            except Exception as e:
                update_step("clustering", "error", error=str(e))

        # ── Knowledge graph (cache DB) - visualisation prête ──────────────────
        if _taken_over("knowledge_graph"):
            pass
        else:
            try:
                update_step("knowledge_graph", "running")
                _precompute_user_kg(scenario_id, concepts=False)     # the concept map is computed below, once
                # Carte des concepts : annotation LLM (une fois par article) des articles
                # pertinents sans concepts, puis cache - l'onglet n'a rien à calculer. Tant que
                # le seuil n'est pas choisi, l'annotation attend comme le PICO : le sous-ensemble
                # qu'elle paierait n'est pas celui qui sera retenu (audit A1-06) ; la carte se
                # calcule sur ce qui est déjà en base.
                from .knowledge_graph import _precompute_concept_graph  # lazy: keeps the import list short
                _cg = _precompute_concept_graph(scenario_id, extract=not _enrich_waits) or {}
                _kg_note = {"concepts_waiting": True, "reason": _WAIT_REASON} if _enrich_waits else {}
                update_step("knowledge_graph", "done", concepts_articles=_cg.get("n_with_concepts"),
                            concept_nodes=len(_cg.get("nodes") or []), **_kg_note)
            except Exception as _e_kg:
                logger.warning(f"Précalcul KG pipeline {scenario_id}: {_e_kg}")
                update_step("knowledge_graph", "error", error=str(_e_kg))

        # ── Evidence Brief (narratif LLM, mis en cache) - prêt sans clic ───────
        # Les trois générateurs (brief, variables, actions) écrivent sur le sous-ensemble
        # pertinent : tant que le seuil n'est pas choisi, ils attendent, comme le texte
        # intégral, le PICO et les métadonnées (audit A1-06).
        # Le portrait du corpus, lui, est du SQL : il se calcule même pendant l'attente.
        if not _taken_over("evidence"):
            _evidence_step(scenario_id, lang or "fr", _enrich_waits, _WAIT_REASON, update_step)

        # ── Variables & Modèle (spec déterministe : outcome, features, algorithme,
        # data_template, paramètres SEIR) - le scénario est « modèle-prêt » d'emblée.
        #
        # One of the two steps that only serve a predictive scenario, with the actions below,
        # and each costs a model call for a question that does not call for one. A literature
        # review (the nature of every new search since 6 November 2026) skips both: the
        # decision is taken BEFORE the spend, read once for the two, instead of being found
        # out afterwards by the screens that then refuse to open. Made predictive later, the
        # scenario gets both from its switch (`scenarios.start_predictive_steps`).
        # La lecture de la nature est DANS le try de l'étape : elle ouvre une connexion,
        # et une connexion peut échouer. Laissée dehors, son exception remontait au
        # gestionnaire du pipeline entier, qui saute alors non seulement cette étape
        # mais toute la fin de la course, si bien qu'un run complet de onze étapes
        # n'écrivait jamais son « done » pour un SELECT d'une ligne.
        try:
            from .scenario_store import CAP_MODEL, scenario_can
            _wants_model = scenario_can(scenario_id, CAP_MODEL)
        except Exception as _e_kind:                                  # noqa: BLE001
            # On ne sait pas : on fait comme avant, c'est-à-dire tout. Une porte ne
            # doit pas retirer une moitié de l'application sur une panne de lecture.
            logger.warning(f"Nature du scénario illisible pour {scenario_id}: {_e_kind}")
            _wants_model = True
        if _taken_over("variables"):
            pass
        elif not _wants_model:
            update_step("variables", "skipped",
                        reason="Revue de littérature : pas de variables prédictives")
            logger.info(f"Variables & modèle ignorés pour {scenario_id} : revue de littérature")
        elif _enrich_waits:
            update_step("variables", "skipped", reason=_WAIT_REASON)
        else:
            try:
                update_step("variables", "running")
                _vars = _generate_variables_from_pico(scenario_id, lang=lang or "fr")
                # Un spec RÉUTILISÉ (évidence inchangée) garde sa projection : la recalculer
                # redonnait les mêmes courbes (audit A6-06).
                _spec_reused = bool(isinstance(_vars, dict)
                                    and (_vars.get("_meta") or {}).get("reused"))
                # Projection SEIR par défaut (365 j, 300 tirages) calculée et mise en cache ICI :
                # l'onglet Modèle l'affiche sans simuler sous les yeux de l'utilisateur.
                try:
                    from .seir import _default_seir_projection  # lazy: seir is loaded after this module
                    _default_seir_projection(scenario_id, refresh=not _spec_reused)
                except Exception as _e_seir:
                    logger.warning(f"Précalcul SEIR {scenario_id}: {_e_seir}")
                # Un spec rendu en erreur est une étape en erreur : elle se lisait « done »
                # (cf. `pipeline_produced_its_outputs`).
                if isinstance(_vars, dict) and _vars.get("error"):
                    update_step("variables", "error", error=str(_vars["error"])[:500])
                else:
                    update_step("variables", "done", reused=_spec_reused)
            except Exception as _e_var:
                logger.warning(f"Génération variables pipeline {scenario_id}: {_e_var}")
                update_step("variables", "error", error=str(_e_var))

        # ── Actions recommandées (carte du tableau de bord) : générées ICI, dans la
        # langue de l'interface - elles l'étaient à la première ouverture de la carte.
        # They serve the forecast too: a review skips them, on the nature read above.
        if _taken_over("actions"):
            pass
        elif not _wants_model:
            update_step("actions", "skipped",
                        reason="Revue de littérature : pas d'actions recommandées")
            logger.info(f"Actions recommandées ignorées pour {scenario_id} : revue de littérature")
        elif _enrich_waits:
            update_step("actions", "skipped", reason=_WAIT_REASON)
        else:
            try:
                update_step("actions", "running")
                from .actions import _generate_recommended_actions  # lazy: actions is loaded after this module
                _acts = _generate_recommended_actions(scenario_id, lang=lang or "fr")
                if _acts:
                    update_step("actions", "done", count=len(_acts))
                else:
                    # Rien produit n'est pas un succès (cf. `_maybe_generate_actions`).
                    update_step("actions", "error",
                                error="La génération n'a produit aucune action (appel au modèle "
                                      "en échec, ou corpus sans article pertinent).")
            except Exception as _e_act:
                logger.warning(f"Actions recommandées pipeline {scenario_id}: {_e_act}")
                update_step("actions", "error", error=str(_e_act))

        # Supprimé pendant la dernière étape : pas de « done » pour un scénario disparu.
        if scenario_deleted(scenario_id) or not scenario_row_exists(scenario_id):
            raise ScenarioDeleted(scenario_id)

        # ── Fin du pipeline ───────────────────────────────────────────────────
        # L'ordre compte (audit A1-19) : le compte final, l'état EN BASE, les compteurs de
        # cohérence, puis le message et, en dernier, `overall_status = "done"`. Il était
        # écrit en premier : un lecteur qui voyait « done » lisait encore le message et
        # les compteurs du passage d'avant, et le message d'attente du seuil était écrasé
        # par le compte.
        _final_count: int | None = None
        try:
            with engine.connect() as _conn:
                _final_count = int(_conn.execute(text(f"""
                    SELECT COUNT(DISTINCT ars.document_id) FROM article_scenarios ars
                    JOIN literature_document d ON d.id = ars.document_id
                    WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
                """), {"sid": scenario_id}).scalar() or 0)
        except Exception as _e:
            logger.warning(f"Pipeline {scenario_id}: compte final non lu: {_e}")
        # Le plafond quotidien de dépense, ou le frein du panneau d'administration, a-t-il
        # refusé des étapes payantes de CE passage ? Alors il n'est pas allé au bout : il
        # attend le budget du lendemain, ou que le frein soit relâché, et le scénario reste
        # neuf (cf. _persist_pipeline_end, schema_boot.relaunch_budget_paused_pipelines).
        _hold = _hold_of_this_run(_ceiling_scope, _user_scenario_pipeline_jobs.get(scenario_id))
        _budget_refused = _hold[0] if _hold else None
        _held_by = _hold[1] if _hold else None
        # The AI provider cut a paid step of this pass (its credit or quota spent, its key
        # refused, an outage): the pass has not finished. It resumes by itself from that step
        # once the provider answers again (schema_boot.resume_cut_pipelines), paying only what is
        # left. Not when the ceiling or the brake held it: that pass waits on its own mark.
        _cut = None if _budget_refused else first_provider_cut(
            (_user_scenario_pipeline_jobs.get(scenario_id) or {}).get("steps"))
        _resume_mark = None
        if _cut:
            from datetime import datetime as _dt_cut, timezone as _tz_cut
            _resume_mark = provider_resume_mark(_cut, resume, _dt_cut.now(_tz_cut.utc).isoformat())
        # L'extraction a dépassé son attente et tourne encore : ce passage n'est fini, ou en
        # attente du budget, que quand elle l'est (cf. _close_pipeline_after_extraction). Pas
        # un passage que le fournisseur a coupé : sa reprise le finira.
        _extraction_left_running = (not _budget_refused and not _cut and bool(
            ((_user_scenario_pipeline_jobs.get(scenario_id) or {}).get("steps") or {})
            .get("extraction", {}).get("still_running")))
        # L'empreinte de ce passage : un épinglage qui ne change rien ne relance pas un
        # pipeline identique (audit A4-22). Écrite avec `pipeline_done_at`, quand le passage
        # est allé au bout (cf. _persist_pipeline_end), et seulement pour un passage qui a
        # produit ce qu'il devait (`pipeline_produced_its_outputs`) : sans elle, l'épinglage
        # relance. Seulement pour un passage dont l'heure de lecture s'est lue (`_read_from`) :
        # sans elle, on ne peut pas dire si le corpus a bougé depuis qu'il a lu.
        # Le seuil est-il choisi MAINTENANT ? None quand la lecture échoue : pas
        # d'empreinte dans le doute.
        try:
            _chosen_now = bool(scenario_threshold_info(scenario_id)["chosen"])
        except Exception:                                     # noqa: BLE001 - dans le doute, pas à jour
            _chosen_now = None
        _done_sha = None
        try:
            if _read_from is None:
                logger.info(f"Pipeline {scenario_id}: heure de lecture inconnue : pas d'empreinte, "
                            f"l'épinglage relancera.")
            elif _unranked:
                logger.info(f"Pipeline {scenario_id}: aucun article scoré : pas d'empreinte, "
                            f"l'épinglage relancera.")
            elif _cut:
                logger.info(f"Pipeline {scenario_id}: step {_cut} cut by the provider: no fingerprint, "
                            f"the resume writes it.")
            elif pipeline_produced_its_outputs(_user_scenario_pipeline_jobs[scenario_id].get("steps"),
                                               _enrich_waits, _chosen_now is not False):
                # L'empreinte de la fin doit être celle du début (`_sha_at_start`) : une
                # question, un seuil ou une nature changés pendant le passage ne sont pas ce
                # qu'il a lu, et ni la question ni la nature ne relancent rien d'elles-mêmes.
                _done_sha = _pipeline_run_sha_or_none(scenario_id, query, lang)
                if _done_sha != _sha_at_start:
                    logger.info(f"Pipeline {scenario_id}: question, seuil ou nature changés pendant "
                                f"le passage (ou empreinte illisible) : pas d'empreinte, "
                                f"l'épinglage relancera.")
                    _done_sha = None
            else:
                logger.info(f"Pipeline {scenario_id}: passage fini sans toutes ses sorties (étape en "
                            f"erreur, ou seuil choisi pendant l'attente) : pas d'empreinte, "
                            f"l'épinglage relancera.")
        except Exception as _e_sha:                           # noqa: BLE001 - jamais bloquant
            logger.warning(f"Pipeline {scenario_id}: empreinte du passage non calculée: {_e_sha}")
            _done_sha = None
        # Persister pipeline_status = done et mettre à jour article_count (source de vérité = DB)
        _persist_pipeline_end(scenario_id, "done", step="done", progress=100, article_count=_final_count,
                              budget_paused_at=_budget_refused, budget_paused_by=_held_by,
                              extraction_left_running=_extraction_left_running,
                              done_sha=_done_sha, read_from=_read_from, resume_mark=_resume_mark)
        # ── Vérification finale : liste = en-tête = PRISMA = étape sémantique ──
        # Pendant le pipeline ces lectures divergent (copie stockée, chiffres figés à
        # la recherche, base en direct) ; à la fin elles doivent coïncider. Exposé dans
        # le statut du pipeline (bannière de la page) et journalisé.
        _cc = None
        try:
            _cc = _scenario_counts(scenario_id)
            if _cc["consistent"]:
                logger.info(f"Pipeline complet {scenario_id}: compteurs cohérents - "
                            f"{_cc['corpus_links']} articles (liste, en-tête, PRISMA, étape 2).")
            else:
                logger.warning(f"Pipeline complet {scenario_id}: compteurs INCOHÉRENTS - {_cc['mismatches']}")
        except Exception as _e_cc:
            logger.warning(f"Pipeline {scenario_id}: vérification des compteurs impossible: {_e_cc}")
        _message = (f"{_final_count} articles dans le corpus." if _final_count is not None
                    else "Pipeline terminé.")
        if _unranked:
            _message += (" Aucun article n'a pu être scoré (les embeddings ont été refusés) : le "
                         "texte intégral, le PICO, le brief et les visualisations attendent.")
        elif _enrich_waits:
            _message += (" Le texte intégral, le PICO et les métadonnées attendent le seuil de "
                         "pertinence : réglez-le, puis relancez.")
        _budget_fields: dict[str, Any] = {}
        if _budget_refused:
            # « auto » : un scénario NEUF À L'INSTANT DU REFUS repart seul le lendemain ;
            # « manual » : un scénario existant attend qu'on le relance. La carte du scénario
            # le dit dans sa langue. Lu dans la base, sur la marque qui vient d'y être
            # écrite, par la même règle que la relance (schema_boot.budget_resume_sql) :
            # la nouveauté se décide une fois, au refus, et ce que la carte promet ici est
            # ce que la relance fera.
            from .schema_boot import budget_pause_resumes_alone  # lazy: keeps the import list short
            _resume = "auto" if budget_pause_resumes_alone(scenario_id) else "manual"
            if _resume == "manual":
                # Its extraction waits with it, as before the step recorded a request.
                from .extraction import drop_pipeline_request  # lazy, like the extraction step
                drop_pipeline_request(scenario_id)
            _budget_fields = {"waiting_budget": _resume, "waiting_for": _held_by}
            if _held_by == "brake":
                # Le frein d'urgence : la reprise vient quand il est relâché, pas à minuit.
                _message += (" Des étapes payantes ont été refusées : les appels LLM payants sont suspendus "
                             "depuis le panneau d'administration. " + (
                                 "Le pipeline reprendra de lui-même quand ils seront rétablis."
                                 if _resume == "auto" else "Relancez-le quand ils seront rétablis."))
                logger.warning(f"Pipeline {scenario_id}: étapes payantes refusées par le frein du panneau "
                               f"d'administration, en attente de sa levée ({_resume}).")
            else:
                _message += (" Des étapes payantes ont été refusées par le plafond quotidien de dépense "
                             "LLM : " + ("le pipeline reprendra de lui-même après minuit, heure de Genève."
                                            if _resume == "auto" else
                                            "relancez-le après minuit, heure de Genève."))
                logger.warning(f"Pipeline {scenario_id}: étapes payantes refusées par le plafond quotidien "
                               f"de dépense, en attente du budget ({_resume}).")
        if _cut:
            _budget_fields.update(waiting_provider=True, resume_from=_cut)
            _message += (f" Des étapes payantes ont été refusées par le fournisseur d'IA (crédit, quota ou "
                         f"panne) : le pipeline reprendra de lui-même à l'étape « {_cut} » dès qu'il "
                         f"répondra, sans repayer ce qui est fait.")
            logger.warning(f"Pipeline {scenario_id}: step {_cut} cut by the provider "
                           f"({_resume_mark.get('fruitless') if _resume_mark else 0} fruitless resume(s) "
                           f"before): resumes by itself once it answers again.")
        # Ce que ce passage a lu, tant que son extraction tourne : la base n'en porte rien
        # avant la fin de l'extraction (#419), et un épinglage sans changement relançait un
        # pipeline complet à côté d'elle (cf. scenarios._pipeline_awaits_its_extraction).
        # Posé avant l'état « done » en mémoire, qu'il accompagne ; celui d'un passage
        # précédent s'efface, ce passage-ci étant le dernier.
        _awaiting = ({"job": _user_scenario_pipeline_jobs[scenario_id], "sha": _done_sha,
                      "read_from": _read_from} if _extraction_left_running and _done_sha else None)
        with _pipeline_jobs_lock:
            if _awaiting is not None:
                _pipelines_awaiting_extraction[scenario_id] = _awaiting
            else:
                _pipelines_awaiting_extraction.pop(scenario_id, None)
        _end_pipeline_job(_user_scenario_pipeline_jobs[scenario_id], "done", message=_message,
                          **_budget_fields, **({"counts": _cc} if _cc is not None else {}))
        logger.info(f"Pipeline complet {scenario_id}: terminé.")
        if _extraction_left_running:
            # Après l'état « done », en base et en mémoire : une extraction déjà finie entre-temps
            # appelle tout de suite, et sa fin doit trouver ce passage fini pour l'écrire.
            from .extraction import when_extraction_ends  # lazy: extraction is loaded after this module

            def _at_the_extraction_end(_paused, _entry=_awaiting):
                try:
                    _close_pipeline_after_extraction(scenario_id, _paused, done_sha=_done_sha,
                                                     read_from=_read_from)
                finally:
                    with _pipeline_jobs_lock:
                        _pipeline_end_hooked.discard(scenario_id)
                    # Écrite ou non, la fin est maintenant dans la base, que l'épinglage lit :
                    # l'entrée de CE passage s'efface, jamais celle d'un passage plus récent.
                    if _entry is not None:
                        with _pipeline_jobs_lock:
                            if _pipelines_awaiting_extraction.get(scenario_id) is _entry:
                                _pipelines_awaiting_extraction.pop(scenario_id, None)
            with _pipeline_jobs_lock:
                _pipeline_end_hooked.add(scenario_id)
            if when_extraction_ends(scenario_id, _at_the_extraction_end):
                logger.info(f"Pipeline complet {scenario_id}: l'extraction continue en arrière-plan ; sa fin "
                            f"dira si le pipeline est allé au bout ou attend le budget du lendemain.")

        # Le seuil a-t-il bougé pendant ce passage ? Alors ce qui vient d'être calculé
        # l'a été sur le sous-ensemble d'avant : on repasse UNE fois, sur le nouveau.
        # Le garde-fou contre la boucle est le seuil lui-même : la relance repart du
        # seuil courant, donc le passage suivant ne trouvera plus de différence.
        #
        # Et même à valeur égale : un seuil APPLIQUÉ pendant que ce passage attendait
        # (`_enrich_waits`), au défaut de 0,45 que l'interface propose, ne change pas la
        # valeur mais rend possible tout ce que le passage a sauté (texte intégral, PICO,
        # brief, variables, actions). Le PATCH qui l'applique trouvait ce passage en cours
        # (`already_running`) et rien ne reprenait ces étapes : le scénario restait sans
        # brief jusqu'à un épinglage. La relance lit le seuil choisi et n'attend plus, donc
        # elle ne relance pas à son tour. Le seuil est relu ICI, après `done` : un PATCH
        # arrivé avant est vu par cette lecture, un PATCH arrivé après lance lui-même son
        # passage, et l'un des deux lancements trouve l'autre en cours.
        try:
            _thr_info = scenario_threshold_info(scenario_id)
            _thr_now = _thr_info["threshold"]
            _thr_moved = (_thr_at_start is not None and _thr_now is not None
                          and abs(float(_thr_now) - float(_thr_at_start)) > 1e-9)
            _chosen_since = bool(_enrich_waits and _thr_info["chosen"])
            if _thr_moved or _chosen_since:
                from .scenarios import _launch_full_pipeline  # lazy: ordre de chargement
                logger.info(f"Pipeline {scenario_id}: "
                            + (f"seuil passé de {_thr_at_start} à {_thr_now}" if _thr_moved
                               else "seuil choisi pendant l'attente")
                            + " pendant le passage, relance sur le sous-ensemble choisi.")
                _launch_full_pipeline(scenario_id, lang=lang)
        except Exception as _e_relaunch:                     # noqa: BLE001 - jamais bloquant
            logger.warning(f"Pipeline {scenario_id}: relance après changement de seuil: {_e_relaunch}")

    except ScenarioDeleted:
        _stop_pipeline_for_deleted_scenario(scenario_id)

    except Exception as e:
        # Une étape qui échoue PARCE QUE la ligne a disparu (une lecture qui ne trouve plus
        # le scénario) : c'est une suppression, pas une panne.
        if scenario_deleted(scenario_id) or not scenario_row_exists(scenario_id):
            _stop_pipeline_for_deleted_scenario(scenario_id)
            return
        logger.error(f"Pipeline user_scenario {scenario_id} fatal: {e}", exc_info=True)
        # Persister l'échec en DB (symétrique du succès) : sinon la carte lit
        # pipeline_status='running' indéfiniment et le scénario est relancé comme
        # « orphelin » au redémarrage. L'étape qui a échoué reste écrite.
        _persist_pipeline_end(scenario_id, "failed")
        _end_pipeline_job(_user_scenario_pipeline_jobs.setdefault(scenario_id, {}), "error",
                          error=redact_keys(e)[:500])
    finally:
        _llm_usage.leave_ceiling_scope(_ceiling_scope_before)
