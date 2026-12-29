"""Live literature sources: fetchers, parsers, federated search, direct ingestion.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import os
import re
import threading as _threading_ncbi
from typing import Any, NamedTuple

from fastapi import Depends, Query, Request
from requests import HTTPError as _HTTPError
from sqlalchemy import text

from .core import (CONTACT_EMAIL, EXHAUSTIVE_FEDERATION_BUDGET, POPULATE_FEDERATION_BUDGET, RELIEFWEB_APPNAME,
                   actor_of, app, engine, logger, redact_keys, require_api_key)
from .documents import _normalize_doi, _normalize_title, same_work_doi_match, sanitize_db_text
from .languages import SOURCE_GIVEN, classify_language, source_language_text
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404,
                             cross_encoder_enabled, has_abstract_sql, relevant_gate_tail_sql)
from .search import (EXHAUSTIVE_MAX_PER_SOURCE, LIVE_MAX_PER_SOURCE, LIVE_PANEL_SOURCES, RANKED_PASS_MAX,
                     _federated_queries, _plain_keywords, _portable_boolean,
                     source_record_keys)
from llm_usage import model_for as _model


class SourceFetchError(RuntimeError):
    """Une source live a échoué.

    Les cinq fetchers de la recherche en direct avalaient leur propre exception et
    renvoyaient une liste vide. L'appelant, lui, a une branche `error` et une branche
    `empty` : la branche `error` ne pouvait donc jamais s'allumer, et une source
    injoignable s'affichait « aucun résultat », ce qui est une affirmation sur la
    littérature et non sur le réseau."""


class PartialSourceFetch(RuntimeError):
    """Une source a renvoyé une PARTIE de sa réponse, puis a échoué.

    PubMed en est le cas typique : l'esearch réussit et donne le vrai total, l'esummary
    échoue. Ni « ok » ni « error » : ce qui est revenu est utilisable, le compte ne l'est
    pas."""

    def __init__(self, items: list, total: int | None, reason: str):
        super().__init__(reason)
        self.items = items or []
        self.total = total
        self.reason = reason

_NCBI_LOCK = _threading_ncbi.Lock()
_NCBI_LAST = [0.0]
_NCBI_MIN_INTERVAL = 0.4  # ~2.5 req/s, sous la limite de 3/s

#: Semantic Scholar avec une clé : UNE requête par seconde, tous points d'accès et tous appelants
#: confondus. Les recherches et le téléchargement des textes partagent la clé : sans espacement
#: commun, trois tâches simultanées se la disputaient, et la recherche de l'exposition du
#: 13 octobre 2026 s'est arrêtée sur cinq 429 d'affilée après 299 des 10 257 notices.
_S2_LOCK = _threading_ncbi.Lock()
_S2_LAST = [0.0]
S2_MIN_INTERVAL_S = float(os.getenv("S2_MIN_INTERVAL_S", "1.1") or 1.1)


def s2_key() -> str:
    """La clé de Semantic Scholar du serveur, ou une chaîne vide."""
    return (os.getenv("SEMANTIC_SCHOLAR_API_KEY") or "").strip()


def s2_headers_paced() -> dict:
    """Les en-têtes d'un appel à Semantic Scholar, rendus quand l'appel peut partir : avec la
    clé du serveur, un départ toutes les `S2_MIN_INTERVAL_S` secondes pour tout le processus
    (l'API tourne en un seul processus), comme `_ncbi_get` pour NCBI. Sans clé, rien n'est
    espacé ici : le quota anonyme est partagé avec tous les clients du monde, et ses 429
    restent attendus par les appelants."""
    import time as _time
    key = s2_key()
    if not key:
        return {}
    with _S2_LOCK:
        wait = S2_MIN_INTERVAL_S - (_time.time() - _S2_LAST[0])
        if wait > 0:
            _time.sleep(wait)
        _S2_LAST[0] = _time.time()
    return {"x-api-key": key}


#: L'URL de base de la recherche Europe PMC, écrite une fois : quatre appels la répétaient.
EPMC_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
#: La même recherche, ses paramètres dans le CORPS d'un POST. `/search` ne prend que le GET :
#: un POST y répond 405 (mesuré le 5 novembre 2026), si bien que toute requête longue
#: retombait dans l'URL par le repli ci-dessous, et qu'au-delà de 8 Ko d'URL leur serveur
#: répond 414. `/searchPOST` rend le même `hitCount` et le même curseur que le GET.
EPMC_SEARCH_POST_URL = EPMC_SEARCH_URL + "POST"

#: Au-delà de cette longueur de requête ENCODÉE, Europe PMC est interrogée en POST.
#: Mesuré sur trois scénarios de production, la même stratégie envoyée en GET :
#:
#:     EXP_HPAI           4 604 octets encodés   200
#:     EXP_HPAI_criteria  5 598 octets encodés   503
#:     HPAI_team          6 435 octets encodés   503
#:
#: Ce n'est donc pas une panne passagère : toute stratégie de revue un peu longue dépasse
#: ce que leur serveur accepte dans une URL, et aucun nouvel essai ne peut aboutir, puisque
#: c'est la même URL. L'API accepte les mêmes paramètres dans le CORPS d'un POST, où la
#: longueur ne joue plus. Même remède que pour eutils (`EUTILS_POST_ABOVE`). La borne est
#: prise bien en dessous de la première taille observée en échec.
#: Europe PMC takes its query in the body above this encoded length. Lowered from 3,000:
#: the COVID exposure run came back 503 on a GET whose query was under that, and the same
#: query in a body had worked all week on HPAI. A long query has no business in a URL, so
#: the threshold now sits where only short ones stay there.
#: Measured on 5 November 2026, the 503 is not a URL limit: the body went to `/search`,
#: which answered 405, and the call fell back to the URL. Europe PMC answers 503 ("Search
#: service is temporarily unavailable") after about ten seconds when its engine cannot finish
#: a query, in a body as in a URL; a long strategy is therefore split
#: (`EPMC_MAX_QUERY_CHARS`, api/search.py) and a part refused that way is halved
#: (`_fetch_europepmc`, api/pipeline.py).
EPMC_POST_ABOVE_ENCODED = 1200


def epmc_send(requests_mod, params: dict, timeout: float = 20.0, headers: dict | None = None):
    """Un appel à la recherche Europe PMC : GET pour une requête courte, POST pour une
    longue (cf. EPMC_POST_ABOVE_ENCODED).

    Si leur serveur refusait le POST (405/501), l'appel est retenté en GET : on ne perd
    pas la source sur une méthode non supportée, on retombe sur le comportement d'avant.
    Rend la réponse telle quelle ; l'appelant lève pour un code d'erreur, comme avant."""
    import urllib.parse as _up
    encoded = len(_up.quote_plus(str(params.get("query") or "")))
    if encoded <= EPMC_POST_ABOVE_ENCODED:
        return requests_mod.get(EPMC_SEARCH_URL, params=params, timeout=timeout, headers=headers)
    resp = requests_mod.post(EPMC_SEARCH_POST_URL, data=params, timeout=timeout,
                             headers={**(headers or {}), "Content-Type": "application/x-www-form-urlencoded"})
    if getattr(resp, "status_code", 0) in (405, 501):
        logger.warning("Europe PMC refuse le POST (%s) : nouvel essai en GET.", resp.status_code)
        return requests_mod.get(EPMC_SEARCH_URL, params=params, timeout=timeout, headers=headers)
    return resp


def epmc_query(boolean: str) -> str:
    """La requête telle qu'Europe PMC la comprend : SANS les tags de champ de PubMed.

    Europe PMC ne parle pas `[mh]` ni `[tiab]` : elle les apparie comme du TEXTE, que
    presque rien ne contient. Mesuré sur la sonde de production, pour la même question :

        avian influenza AND occupational exposure            2 398 notices
        "Influenza in Birds"[mh] AND "Occupational Exposure"[mh]      3 notices
        "avian influenza"[tiab] AND "occupational*"[tiab]             6 notices

    Les tags coûtaient donc 99,9 % du rappel de la deuxième source biomédicale de la
    fédération, et c'est l'explication du `europepmc: 0` au tableau d'identification du
    scénario HPAI, dont la requête porte des dizaines de ces tags.

    Une TRADUCTION vers la syntaxe d'Europe PMC (`MESH:`, `TITLE:`, `ABSTRACT:`) serait
    plus précise que ce simple retrait, qui élargit la recherche à tous les champs. Elle
    demande d'éprouver chaque nom de champ contre l'API, ce que l'environnement de
    développement ne peut pas faire : à écrire le jour où on peut la vérifier, plutôt
    qu'à deviner. Le retrait, lui, est sûr et va dans le sens du rappel.

    Une entrée faite UNIQUEMENT de tags rend la chaîne vide, et non l'entrée : un repli
    « si le retrait ne laisse rien, garde l'original » rendait précisément le tag que
    cette fonction existe pour enlever.

    Lue comme la recherche la lit (`_portable_boolean`) : une phrase entre apostrophes part
    entre guillemets doubles, et des parenthèses déséquilibrées équilibrées comme le parseur
    les lit. Une requête bien formée est inchangée par cette lecture.

    Une étoile DANS une phrase part aussi : Europe PMC l'ignore (« "household contact*" »
    rend exactement les notices de « "household contact" », mesuré le 5 novembre 2026), et
    elle alourdit une requête que leur moteur doit finir en dix secondes. Un MOT seul entre
    guillemets garde sa troncature, sans les guillemets, comme l'écrit le rendu des morceaux
    (`_boolean_to_epmc`) : entre guillemets, Europe PMC l'ignore aussi (« "forecast*" » rend
    122 290 notices comme « forecast », forecast* en rend 322 517), là où PubMed tronque
    « "forecast*"[tiab] »."""
    return " ".join(_PHRASE_RE.sub(_epmc_phrase, _portable_boolean(boolean or "")).split())


#: Une phrase entre guillemets droits.
_PHRASE_RE = re.compile(r'"[^"]*"')
_TRUNCATED_WORD_RE = re.compile(r"[\w-]+\*")


def _epmc_phrase(m) -> str:
    """Une phrase pour Europe PMC : sans étoile, sauf un mot seul tronqué, sans guillemets."""
    inner = m.group(0)[1:-1].strip()
    return inner if _TRUNCATED_WORD_RE.fullmatch(inner) else m.group(0).replace("*", "")


#: Au-delà de cette longueur de paramètres encodés, eutils est interrogé en POST. NCBI
#: documente le POST pour les requêtes longues, et une URL de GET au-delà de ~2 000
#: caractères est refusée ou tronquée par les proxys. La requête du scénario HPAI fait
#: 3 075 caractères, soit une URL de GET de 4 247 : son esearch partait donc dans une URL
#: que rien ne garantit. `efetch` postait déjà sa longue liste d'identifiants ; c'est
#: `esearch`, qui porte la REQUÊTE, qui ne le faisait pas.
_NCBI_POST_ABOVE = 1800


def _ncbi_get(url: str, params: dict, timeout: int = 12, use_key: bool = True):
    """Requête NCBI throttlée (verrou global), avec un petit retry sur 429/erreur.

    En GET par défaut, en POST dès que les paramètres encodés dépassent
    `_NCBI_POST_ABOVE` : eutils accepte les mêmes paramètres dans le corps, et c'est la
    forme que NCBI prescrit pour une requête longue.

    Le verrou espace le DÉPART des requêtes, ce que NCBI compte (3 par seconde sans clé,
    10 avec) ; il n'est plus tenu pendant la requête elle-même, comme l'efetch du populate
    le faisait déjà. Tenu, il sérialisait tout le trafic NCBI derrière la requête la plus
    lente : un texte intégral PMC de trente secondes bloquait l'esearch d'une recherche.
    `use_key=False` : un service NCBI hors eutils (le convertisseur d'identifiants PMC)
    reçoit les mêmes paramètres qu'avant, sans la clé d'eutils, mais le même espacement."""
    import requests as _req
    import time as _time
    import urllib.parse as _up
    key = os.getenv("NCBI_API_KEY")
    if key and use_key:
        params = {**params, "api_key": key}
    # Avec une clé API, NCBI autorise 10 req/s (vs 3 sans) : on resserre l'espacement
    # pour réduire la sérialisation du verrou global sur le trio PubMed/PROSPERO/Cochrane.
    min_interval = 0.11 if (key and use_key) else _NCBI_MIN_INTERVAL
    _long = len(_up.urlencode({k: v for k, v in params.items() if v is not None})) > _NCBI_POST_ABOVE
    r = None
    last_exc: Exception | None = None
    for attempt in range(3):
        with _NCBI_LOCK:
            wait = min_interval - (_time.time() - _NCBI_LAST[0])
            if wait > 0:
                _time.sleep(wait)
            _NCBI_LAST[0] = _time.time()
        try:
            r = (_req.post(url, data=params, timeout=timeout) if _long
                 else _req.get(url, params=params, timeout=timeout))
        except Exception as _e:  # timeout / ConnectionError : transitoire → retry (cf. docstring)
            last_exc = _e
            r = None
        # Un 429 (quota) et un 5xx (panne) sont transitoires : nouvel essai, espacé. Pas
        # d'attente après le dernier essai : plus rien ne la suit.
        if r is None or r.status_code == 429 or r.status_code >= 500:
            if attempt < 2:
                _time.sleep(0.6 * (attempt + 1))
            continue
        return r
    if r is None:
        raise last_exc if last_exc else RuntimeError("NCBI request a échoué (3 tentatives)")
    # La dernière réponse est encore un refus : elle était RENDUE telle quelle, et un
    # lecteur qui en tirait `esearchresult.idlist` lisait une liste vide, donc « aucun
    # résultat », pour un quota dépassé (audit A2-01). Le refus est dit comme tel, par une
    # erreur de `requests` qui PORTE la réponse : `_with_retries` (api/pipeline.py) ne
    # rattrape que celles-là, et l'esearch du populate garde ainsi ses nouveaux essais
    # espacés (2 s, 4 s, Retry-After lu sur la réponse). Une RuntimeError les court-
    # circuitait : trois essais en deux secondes, puis PubMed en échec. Le message ne
    # reprend pas l'URL, qui porte la clé NCBI.
    raise _HTTPError(f"NCBI HTTP {r.status_code} after 3 attempts", response=r)


# ── PubMed au-delà de 10 000 notices : la même requête, par tranches d'années ─────
#: eutils ne rend aucun identifiant au-delà du 10 000e d'une même recherche PubMed
#: (`retstart + retmax` ≤ 10 000 ; NCBI le documente et conseille de découper la requête).
#: Une requête qui en annonçait 23 000 n'en rapportait donc que les 10 000 premiers, et la
#: carte PRISMA les présentait comme la recherche entière, plafond compris.
NCBI_ESEARCH_CEILING = 10_000
#: Borne NOMINALE d'une tranche ouverte vers le passé : elle sert à calculer un milieu,
#: jamais à écrire la requête. La tranche la plus ancienne s'écrit « NOT (Y:3000[dp]) » et
#: prend tout ce qui précède Y, quelle que soit sa date : une borne basse écrite en dur
#: aurait laissé dehors les notices plus anciennes qu'elle, que PubMed indexe.
_PUBMED_SPLIT_FLOOR = 1800


def pubmed_year_bounds(filters) -> tuple[int | None, int | None]:
    """Les bornes d'années du scénario (`year_min`, `year_max`), en entiers, pour PubMed.

    Une borne illisible est ignorée, et des bornes inversées aussi : la correspondance
    locale (`_build_where`) applique alors sa propre règle, comme avant. PUR."""
    f = filters if isinstance(filters, dict) else {}

    def _year(v) -> int | None:
        if v is None or isinstance(v, bool):
            return None
        try:
            y = int(float(str(v).strip()))
        except (TypeError, ValueError):
            return None
        return y if 1000 <= y <= 9999 else None

    lo, hi = _year(f.get("year_min")), _year(f.get("year_max"))
    if lo is not None and hi is not None and lo > hi:
        return None, None
    return lo, hi


#: The open side of a period, where a database's range needs both ends (`*` is refused by DOAJ).
PERIOD_FLOOR, PERIOD_CEILING = 1000, 3000


def period_query(source: str, query: str, lo: int | None, hi: int | None) -> str:
    """`query` restricted to the publication years [lo, hi] in the syntax of `source`, for the
    databases that read the period in the query itself; as given for the others
    (`period_params`, or PubMed's own `pubmed_years_term`). Each form was checked against the
    live API on 29 December 2026. PURE."""
    if (lo is None and hi is None) or not query:
        return query
    a, b = lo or PERIOD_FLOOR, hi or PERIOD_CEILING
    if source in ("europepmc", "preprints"):
        return f"({query}) AND (PUB_YEAR:[{a} TO {b}])"
    if source == "doaj":
        return f"({query}) AND bibjson.year:[{a} TO {b}]"
    if source == "arxiv":
        return f"({query}) AND submittedDate:[{a}01010000 TO {b}12312359]"
    if source == "core":
        return " AND ".join([f"({query})", *([f"yearPublished>={lo}"] if lo else []),
                             *([f"yearPublished<={hi}"] if hi else [])])
    return query


def period_params(source: str, lo: int | None, hi: int | None) -> dict[str, str]:
    """The same period as a parameter of the request, for the databases that take it beside the
    query. Empty for the others, and for ClinicalTrials.gov: a trial has no publication year.
    PURE."""
    if lo is None and hi is None:
        return {}
    if source == "openalex":
        return {"filter": f"publication_year:{lo or ''}-{hi or ''}" if lo != hi else f"publication_year:{lo}"}
    if source == "semantic_scholar":
        return {"year": f"{lo or ''}-{hi or ''}" if lo != hi else str(lo)}
    if source == "crossref":
        return {"filter": ",".join([*([f"from-pub-date:{lo}"] if lo else []),
                                    *([f"until-pub-date:{hi}"] if hi else [])])}
    if source == "openaire":
        return {**({"fromPublicationDate": f"{lo}-01-01"} if lo else {}),
                **({"toPublicationDate": f"{hi}-12-31"} if hi else {})}
    return {}


def pubmed_years_term(term: str, lo: int | None, hi: int | None) -> str:
    """`term` restreinte aux années de publication [lo, hi] ; None ouvre ce côté.

    « 3000 » est la borne « jusqu'à aujourd'hui » de PubMed. Une tranche ouverte vers le
    passé s'écrit par exclusion, « NOT (hi+1:3000[dp]) », pour ne dépendre d'aucune année
    plancher. [dp] lit la date imprimée ET la date électronique : une notice mise en ligne
    en décembre et imprimée en janvier répond aux deux années, d'où la déduplication des
    identifiants quand les tranches sont réunies. PUR."""
    if lo is None and hi is None:
        return term
    if hi is None:
        return f"({term}) AND ({lo}:3000[dp])"
    if lo is None:
        return f"({term}) NOT ({hi + 1}:3000[dp])"
    return f"({term}) AND ({lo}:{hi}[dp])"


def pubmed_years_label(lo: int | None, hi: int | None) -> str:
    """Le libellé d'une tranche pour la carte PRISMA : « 2021 », « 1995-2010 », « ≤1962 »,
    « ≥2023 ». PUR."""
    if lo is None and hi is None:
        return ""
    if lo is None:
        return f"≤{hi}"
    if hi is None:
        return f"≥{lo}"
    return str(lo) if lo == hi else f"{lo}-{hi}"


def _pubmed_year_halves(lo, hi, floor: int, top: int):
    """Les deux moitiés de la tranche [lo, hi], ou None quand elle ne se coupe plus (une
    seule année, ou une tranche ouverte au-delà de sa borne nominale). PUR."""
    a = floor if lo is None else lo
    b = top if hi is None else hi
    if a >= b:
        return None
    mid = (a + b) // 2
    return (lo, mid), (mid + 1, hi)


def pubmed_slice_quotas(counts: list[int], cap: int, total: int,
                        ceiling: int = NCBI_ESEARCH_CEILING) -> list[int]:
    """Combien d'identifiants demander à chaque tranche.

    Tout ce qu'elle peut rendre (au plus `ceiling`) quand la requête entière tient sous le
    plafond par source. Au-delà, le plafond est PARTAGÉ entre les tranches à proportion de
    leur taille, chacune gardant ses plus pertinentes : prendre les tranches dans l'ordre
    jusqu'au plafond aurait gardé une époque et perdu les autres, ce que le tri par date
    faisait déjà (la littérature H5N1 de 2004 à 2012 perdue). Le reste de l'arrondi va aux
    plus grandes parts fractionnaires, jamais au-delà de ce qu'une tranche peut rendre.
    Déterministe. PUR."""
    counts = [max(0, int(c or 0)) for c in counts]
    avail = [min(c, int(ceiling)) for c in counts]
    cap = max(0, int(cap))
    if int(total) <= cap or sum(avail) <= cap:
        return avail
    weight = sum(counts) or 1
    raw = [cap * c / weight for c in counts]
    quota = [min(a, int(r)) for a, r in zip(avail, raw, strict=True)]
    left = cap - sum(quota)
    order = sorted(range(len(counts)), key=lambda i: (-(raw[i] - int(raw[i])), i))
    while left > 0:
        moved = False
        for i in order:
            if left <= 0:
                break
            if quota[i] < avail[i]:
                quota[i] += 1
                left -= 1
                moved = True
        if not moved:
            break
    return quota


def _interleave_by_rank(lists: list[list[str]]) -> list[str]:
    """Les identifiants de plusieurs tranches, chacune dans son ordre de pertinence, réunis
    par rang RELATIF (le premier dixième de chaque tranche, puis le deuxième...), chacun une
    fois. Une coupure par le budget pendant le téléchargement des notices perd ainsi les
    moins pertinentes de chaque tranche, et non les tranches les plus récentes. PUR."""
    keyed = []
    for i, ids in enumerate(lists):
        n = len(ids) or 1
        keyed.extend((r / n, i, r, pmid) for r, pmid in enumerate(ids))
    keyed.sort(key=lambda k: (k[0], k[1], k[2]))
    out: list[str] = []
    seen: set[str] = set()
    for _f, _i, _r, pmid in keyed:
        if pmid not in seen:
            seen.add(pmid)
            out.append(pmid)
    return out


class _SplitStopped(Exception):
    """Le budget de temps est écoulé pendant le découpage."""


def pubmed_esearch_by_years(esearch, render, *, total: int, cap: int,
                            year_min: int | None = None, year_max: int | None = None,
                            page: int | None = None, ceiling: int | None = None,
                            stop=None, this_year: int | None = None) -> dict:
    """Tous les PMID d'une requête PubMed qui en annonce plus que `ceiling` (10 000), par la
    MÊME requête restreinte à des tranches d'années de publication.

    Décision du propriétaire du produit. La tranche des années du scénario (toutes, sans
    bornes) est coupée en deux, récursivement, jusqu'à ce que chaque tranche en annonce au
    plus `ceiling` ; chaque tranche est lue, et les identifiants sont réunis, chacun une
    fois (une notice électronique en décembre et imprimée en janvier répond aux deux
    années). Une seule année encore au-delà de `ceiling` garde ses `ceiling` plus
    pertinentes, et le dit (`capped`). Quand la requête entière dépasse le plafond par
    source `cap`, une tranche dont la part du plafond tient en une recherche n'est plus
    coupée (cf. `pubmed_slice_quotas`).

    `esearch(term, retstart, retmax)` rend l'objet `esearchresult` d'eutils ou lève : c'est
    l'appelant qui porte ses reprises, son espacement, son tri et le passage en POST d'une
    requête longue (`_ncbi_get`). `render(lo, hi)` écrit la requête d'une tranche, avec ce
    que l'appelant y ajoute (l'exclusion des préprints). `total` est le compte de la
    requête ENTIÈRE, celui que la carte PRISMA garde : la somme des tranches compterait
    deux fois les notices à cheval sur deux années. `stop()` vrai arrête tout (budget).

    Rend {ids, total, slices: [{years, from, to, count, kept, capped}], complete, stopped,
    error}. Un découpage qui n'a pas pu être planifié (erreur, budget) ne rend aucun
    identifiant : l'appelant garde alors ce que la requête entière lui a déjà rendu."""
    ceiling = int(ceiling or NCBI_ESEARCH_CEILING)
    page = max(1, min(int(page or ceiling), ceiling))
    cap = max(0, int(cap))
    total = max(0, int(total or 0))
    if this_year is None:
        from datetime import datetime as _dt
        this_year = _dt.now().year
    floor, top = _PUBMED_SPLIT_FLOOR, int(this_year)
    out = {"ids": [], "total": total, "slices": [], "complete": False, "stopped": False,
           "error": None}

    def _result(term: str, retstart: int, retmax: int) -> dict:
        res = esearch(term, retstart, retmax) or {}
        if res.get("ERROR"):
            raise RuntimeError(f"esearch: {redact_keys(res['ERROR'])[:200]}")
        return res

    def _needs_split(c: int) -> bool:
        if c <= ceiling:
            return False
        # Au-delà du plafond par source, une tranche dont la part tient en une recherche
        # n'a pas à être coupée : on n'en lira que sa part.
        return not (total > cap and c * cap <= ceiling * total)

    leaves: list[tuple[tuple, int, bool]] = []

    def _visit(rng: tuple, c: int) -> None:
        if not _needs_split(c):
            leaves.append((rng, c, False))
            return
        halves = _pubmed_year_halves(rng[0], rng[1], floor, top)
        if halves is None:
            leaves.append((rng, c, True))           # une seule année, encore trop grande
            return
        for half in halves:
            if stop is not None and stop():
                raise _SplitStopped()
            _visit(half, int(_result(render(*half), 0, 0).get("count") or 0))

    try:
        _visit((year_min, year_max), total)
    except _SplitStopped:
        out["stopped"] = True
        return out
    except Exception as e:                                   # noqa: BLE001 - dit, pas avalé
        out["error"] = f"{type(e).__name__}: {e}"[:300]
        return out

    quotas = pubmed_slice_quotas([c for _r, c, _k in leaves], cap, total, ceiling)
    lists: list[list[str]] = []
    for (rng, c, capped), want in zip(leaves, quotas, strict=True):
        got: list[str] = []
        while len(got) < want and not out["stopped"]:
            if stop is not None and stop():
                out["stopped"] = True
                break
            try:
                res = _result(render(*rng), len(got), min(page, want - len(got)))
            except Exception as e:                           # noqa: BLE001 - dit, pas avalé
                out["error"] = f"{type(e).__name__}: {e}"[:300]
                break
            ids = [str(p).strip() for p in (res.get("idlist") or []) if str(p).strip()]
            if not ids:
                break
            got.extend(ids)
        got = got[:want]
        lists.append(got)
        out["slices"].append({"years": pubmed_years_label(*rng), "from": rng[0], "to": rng[1],
                              "count": int(c), "kept": len(got), "capped": bool(capped)})
        if out["stopped"]:
            break
    out["ids"] = _interleave_by_rank(lists)
    out["complete"] = not out["stopped"] and out["error"] is None
    return out


#: Les notices que chaque source du panneau en direct rend au plus, quel que soit
#: `max_per_source` : le panneau compare des nombres par source, ils comptent la même chose.
LIVE_PREVIEW_MAX_PER_SOURCE = 50
#: Le nombre de sources du panneau en direct (`LIVE_PANEL_SOURCES`) : PubMed, OpenAlex,
#: Crossref, Europe PMC et sa facette des préprints.
LIVE_PREVIEW_SOURCES = len(LIVE_PANEL_SOURCES)
#: Les notices qu'un ajout depuis l'aperçu accepte en un appel : tout ce qu'un aperçu peut
#: montrer, cinq sources de cinquante. Le bouton envoie toutes les nouvelles d'un coup.
LIVE_INGEST_MAX_RECORDS = LIVE_PREVIEW_MAX_PER_SOURCE * LIVE_PREVIEW_SOURCES


# ── Fetchers written once: the live panel and the populate (WP-32) ────────────
# PubMed, OpenAlex, Crossref, Europe PMC and its preprint facet were each fetched twice,
# once by the live panel and once by the populate, with their own request and their own
# parser, and the copies answered different questions (audit A2-12): the panel showed
# OpenAlex without the abstract the populate rebuilds, under an identifier the library
# never stores, and counted the records it had fetched where the populate read the total
# each API announces. Each source now has one `fetch_<source>(query, cursor, size)` that
# makes the request and one pure `parse_<source>` that reads the answer, beside the six
# parsers of the other sources; the panel calls the fetcher for one page, the populate's
# paging loop calls it page after page. Where the two copies disagreed, the populate's
# side was kept. `tests/test_fetchers_are_written_once.py` pins both callers to them.
class SourcePage(NamedTuple):
    """One page of a source, as both callers read it."""
    #: The records of the page, parsed by `parse_<source>`, in the order of the answer.
    records: list[dict]
    #: The total the API announces for the query (its site's counter), None when it
    #: announces none or one that does not read as a count.
    total: int | None
    #: Where the next page starts, as the API says it (a cursor), None when it says none.
    next_cursor: Any
    #: How many items the page held before parsing: what a paging loop counts and stops on.
    raw_count: int


class RefusedPage(Exception):
    """Raised by a caller's `send` to take back an answer before the fetcher reads it: the
    populate cuts a query that OpenAlex refuses in two and asks again, instead of failing
    the source on the refusal (`_bisect_boolean`)."""

    def __init__(self, response):
        super().__init__(f"HTTP {getattr(response, 'status_code', None)}")
        self.response = response


def _send(send, request, label: str):
    """The answer to `request()`: directly, or through the caller's `send(request, label)`,
    which is how the populate adds its bounded retries (`_with_retries`)."""
    return request() if send is None else send(request, label)


def _as_total(value) -> int | None:
    """An announced total as a count, or None: the populate's `_note_total` reads it the
    same way (an integer, never negative)."""
    try:
        total = int(value)
    except (TypeError, ValueError):
        return None
    return total if total >= 0 else None


#: The fields of a record that the live panel shows and sends back to be ingested.
_PANEL_FIELDS = ("title", "abstract", "doi", "year", "authors", "journal", "url", "external_id")


def _panel_record(rec: dict, source_name: str) -> dict:
    """A parsed record as the live panel lists it: its fields, and the source it came from."""
    return {**{k: rec.get(k) for k in _PANEL_FIELDS}, "source_name": source_name}


def stored_authors(names) -> str | None:
    """A list of authors as the library stores it: the names joined by « ; », None when
    there is none. The parsers give the list; the populate stores PubMed's this way."""
    return "; ".join(names) if names else None


# ── An author's name: family name, then given names ──────────────────────────
# The library kept "Smith John" (PubMed, Crossref), "John Smith" (OpenAlex) and "Smith J"
# (Europe PMC) side by side, and a reference manager reading "AU  - Smith John" took Smith
# for the given name. A source that gives the two parts apart is now stored "Family, Given"
# (`author_name`); OpenAlex, which gives one display name, is split once at ingestion
# (`split_author_name`). The exports (api/exports.py) split the rows stored before the same
# way, reading their source for the order.

#: The words that belong to the family name that follows them: "Maria de Souza", "Van der Berg".
_NAME_PARTICLES = frozenset({"de", "da", "das", "do", "dos", "du", "des", "del", "della", "di",
                             "van", "von", "der", "den", "ter", "ten", "la", "le", "al", "el"})
#: Initials after a family name: "X", "JA", "J.", "J.-P.", "MC".
_INITIALS = re.compile(r"^(?:[A-Z\u00C0-\u00DE][.\-]?){1,4}\.?$")


def author_name(family: str | None, given: str | None = None) -> str:
    """The stored form of an author given in two parts: "Family, Given", or "Family" alone.
    "" without a family name. PURE."""
    family, given = " ".join((family or "").split()), " ".join((given or "").split())
    if not family:
        return ""
    return f"{family}, {given}" if given else family


def split_author_name(name: str, given_first: bool = False) -> tuple[str, str]:
    """(family, given) of one author's name. PURE.

    "Family, Given" is read as written. Otherwise a last word made of initials ("Li X",
    "de Souza A", "O'Brien P") makes the rest the family name. Otherwise the order is the
    source's: `given_first` ("John Smith", "Maria de Souza": the last word, with the
    particles before it) or family first ("Smith John", "de Souza Maria": the
    first word, with the particles before it). A single word is a family name."""
    name = " ".join((name or "").split()).strip(" ,;")
    if not name:
        return "", ""
    if "," in name:
        family, given = name.split(",", 1)
        return family.strip(), given.strip()
    words = name.split(" ")
    if len(words) == 1:
        return name, ""
    if _INITIALS.match(words[-1]) and not _INITIALS.match(words[0]):
        return " ".join(words[:-1]), words[-1]
    if given_first:
        i = len(words) - 1
        while i > 1 and words[i - 1].lower() in _NAME_PARTICLES:
            i -= 1
        return " ".join(words[i:]), " ".join(words[:i])
    i = 0
    while i < len(words) - 2 and words[i].lower() in _NAME_PARTICLES:
        i += 1
    return " ".join(words[:i + 1]), " ".join(words[i + 1:])


def display_name_author(name: str | None) -> str:
    """OpenAlex's display name ("John Smith") in the stored form ("Smith, John"). PURE."""
    family, given = split_author_name(name or "", given_first=True)
    return author_name(family, given)


def _pubmed_year(article_elem) -> int | None:
    """L'année d'une notice PubMed (efetch XML) : PubDate/Year, sinon les quatre premiers
    chiffres de PubDate/MedlineDate (« 1998 Spring », « 1998-1999 », « Winter 2017 »),
    sinon ArticleDate/Year. Le MedlineDate n'était pas lu : ces notices entraient sans
    année, et toute recherche bornée en années les perdait. PUR/testable."""
    year_text = article_elem.findtext(".//PubDate/Year") or ""
    if not year_text[:4].isdigit():
        _m = re.search(r"(\d{4})", article_elem.findtext(".//PubDate/MedlineDate") or "")
        year_text = _m.group(1) if _m else ""
    if not year_text[:4].isdigit():
        year_text = article_elem.findtext(".//ArticleDate/Year") or ""
    return int(year_text[:4]) if year_text[:4].isdigit() else None


def pubmed_author_names(article_elem) -> list[str]:
    """TOUS les auteurs d'une notice PubMed (efetch XML), « Nom, Prénom » (`author_name`), dans
    l'ordre ; un auteur sans nom de famille (un collectif) n'y est pas. PUR."""
    names = []
    for author in article_elem.findall(".//AuthorList/Author"):
        last = author.findtext("LastName") or ""
        first = author.findtext("ForeName") or author.findtext("Initials") or ""
        if last:
            names.append(author_name(last, first))
    return names


def _pubmed_authors(article_elem) -> str | None:
    """TOUS les auteurs d'une notice PubMed (efetch XML), « Nom, Prénom » séparés par « ; ».
    La liste était coupée aux six premiers, sans « et al. », si bien que les exports (RIS,
    BibTeX) et les citations perdaient les autres. L'affichage abrégé (six puis « et al. »)
    est celui du rapport (report.format_reference), pas celui du stockage. PUR/testable."""
    return stored_authors(pubmed_author_names(article_elem))


#: eutils, PubMed's API.
PUBMED_EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


def pubmed_email() -> str:
    """The address sent to eutils with each call (NCBI asks for one)."""
    return os.getenv("PUBMED_EMAIL", CONTACT_EMAIL)


def pubmed_esearch(term: str, retstart: int = 0, retmax: int = 20, *, send=None, ncbi_get=None,
                   timeout: float = 30) -> dict:
    """One page of PMIDs for `term` (or its count alone, `retmax=0`): PubMed's
    `esearchresult`, whose `count` is its site's counter. `sort=relevance` (PubMed's « Best
    Match »): at the cap, the most relevant are kept, as for OpenAlex and Europe PMC; sorted
    by date, a capped PubMed kept the most recent and lost the H5N1 literature of 2004 to
    2012 (the project owner's decision). Through `_ncbi_get`, the shared throttle that sends
    a long term in a POST body, or the caller's `ncbi_get`. Raises for an HTTP error."""
    get = ncbi_get or _ncbi_get
    params = {"db": "pubmed", "term": term, "retstart": retstart, "retmax": retmax,
              "sort": "relevance", "retmode": "json", "email": pubmed_email()}

    def _request():
        return _refuse_esearch_error(get(f"{PUBMED_EUTILS}/esearch.fcgi", params, timeout=timeout))
    r = _send(send, _request, "PubMed")
    r.raise_for_status()
    return r.json()["esearchresult"]


def _refuse_esearch_error(r):
    """The esearch answer, or an HTTPError when eutils says, in a 200, that it did not search.

    eutils answers HTTP 200 with `{"esearchresult": {"ERROR": "Search Backend failed: ...
    Cannot connect to SOLR"}}` and no `count` when its search engine is down (measured on
    5 November 2026). The populate read `count` with a default of 0, so PubMed was shown as
    a source that answered and found nothing. Raised as an HTTP error, inside the request,
    so the caller's retries (`with_retries`) try it again before the source is failed."""
    if getattr(r, "status_code", None) != 200:
        return r
    try:
        res = (r.json() or {}).get("esearchresult")
    except Exception:                                        # noqa: BLE001 - read by the caller
        return r
    if isinstance(res, dict) and (res.get("ERROR") or "count" not in res):
        raise _HTTPError(f"PubMed esearch did not search: {str(res.get('ERROR') or 'no count')[:160]}",
                         response=r)
    return r


def pubmed_zero_reason(esearchresult: dict | None) -> str:
    """What PubMed said about a search: the quoted phrases it does not know, the fields it
    does not know, the phrases it ignored, its messages ("Unmatched double quote ignored.").
    "" when it said nothing. PURE."""
    res = esearchresult if isinstance(esearchresult, dict) else {}
    said: list[str] = []
    for box in ("errorlist", "warninglist"):
        for key, items in ((res.get(box) or {}) if isinstance(res.get(box), dict) else {}).items():
            if not isinstance(items, list):
                continue
            named = [str(i) for i in items if str(i).strip() and str(i).strip() != "No items found."]
            if named:
                said.append(f"{key}: {', '.join(named)[:120]}")
    return "; ".join(said)[:200]


def pubmed_efetch(ids: list[str], *, send=None, timeout: float = 90):
    """The efetch answer (XML) for these PMIDs, raised for its status. Always a POST, the
    list of PMIDs in its body. Its START is spaced with every other eutils call (the lock
    of `_ncbi_get`), the lock not held during the request, which is slow: held, it
    serialised the whole NCBI traffic behind it."""
    import time as _time

    import requests as _req
    data = {"db": "pubmed", "id": ",".join(ids), "rettype": "xml", "retmode": "xml", "email": pubmed_email()}
    key = os.getenv("NCBI_API_KEY")
    if key:
        data["api_key"] = key

    def _once():
        with _NCBI_LOCK:
            wait = (0.11 if key else _NCBI_MIN_INTERVAL) - (_time.time() - _NCBI_LAST[0])
            if wait > 0:
                _time.sleep(wait)
            _NCBI_LAST[0] = _time.time()
        return _req.post(f"{PUBMED_EUTILS}/efetch.fcgi", data=data, timeout=timeout)
    r = _send(send, _once, "PubMed efetch")
    r.raise_for_status()
    return r


def publication_types_text(types) -> str | None:
    """The publication types a source gives (PubMed's PublicationTypeList, Europe PMC's
    pubTypeList), as one "; "-separated string, in their order, each once; None when there
    is none. PURE."""
    seen: list[str] = []
    for t in types or ():
        name = re.sub(r"\s+", " ", str(t or "")).strip()
        if name and name.lower() not in (x.lower() for x in seen):
            seen.append(name)
    return "; ".join(seen)[:500] or None


def parse_pubmed(xml) -> list[dict]:
    """PubMed efetch XML → records. `external_id` is `pmid:<PMID>`, the convention of every
    source (`s2:`, `nct:`...); the title and the abstract read whole, inline markup
    included; every author (`pubmed_author_names`), the year of `_pubmed_year`, the
    journal's title else its abbreviation. A record without a PMID or a title is left out.
    The panel read esummary, which has no abstract and an abbreviated journal. PURE."""
    return pubmed_page(xml).records


def pubmed_page(xml) -> SourcePage:
    """One efetch answer: its records, and how many articles it held (books included), to
    compare with the PMIDs asked. No total: the esearch announces it. PURE."""
    import xml.etree.ElementTree as _ET
    root = _ET.fromstring(xml)
    out: list[dict] = []
    for article_elem in root.findall(".//PubmedArticle"):
        pmid = article_elem.findtext(".//PMID") or ""
        title_elem = article_elem.find(".//ArticleTitle")
        title = "".join(title_elem.itertext()).strip() if title_elem is not None else ""
        abstract_parts = []
        for node in article_elem.findall(".//Abstract/AbstractText"):
            txt = "".join(node.itertext()).strip()
            if txt:
                abstract_parts.append(txt)
        doi = None
        for id_elem in article_elem.findall(".//ArticleIdList/ArticleId"):
            if id_elem.get("IdType") == "doi":
                doi = id_elem.text
                break
        if not pmid or not title:
            continue
        out.append({
            "title": title,
            "abstract": " ".join(abstract_parts).strip() or None,
            "year": _pubmed_year(article_elem),
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "doi": doi,
            "external_id": f"pmid:{pmid}",
            "source_type": "article",
            "authors": pubmed_author_names(article_elem),
            "journal": (article_elem.findtext(".//Journal/Title")
                        or article_elem.findtext(".//ISOAbbreviation") or None),
            # The languages the article was published in (ISO 639-2: "eng", "fre"), one
            # element each: kept as PubMed says them, normalised at ingestion.
            "language": "; ".join(e.text.strip() for e in article_elem.findall(".//Article/Language")
                                  if e.text and e.text.strip()) or None,
            # The types NLM's indexers gave the article ("Randomized Controlled Trial",
            # "Systematic Review", "Journal Article"...): the design a reader curated, which
            # `study_design.raw_design_sql` reads before the one a model wrote.
            "publication_type": publication_types_text(
                e.text for e in article_elem.findall(".//PublicationTypeList/PublicationType")),
        })
    held = len(root.findall(".//PubmedArticle")) + len(root.findall(".//PubmedBookArticle"))
    return SourcePage(out, None, None, held)


def pubmed_publication_types(xml) -> dict[str, str]:
    """PMID -> its publication types (`publication_types_text`), for each article of an
    efetch answer that has any. PURE."""
    import xml.etree.ElementTree as _ET
    out: dict[str, str] = {}
    for article_elem in _ET.fromstring(xml).findall(".//PubmedArticle"):
        pmid = (article_elem.findtext(".//MedlineCitation/PMID") or article_elem.findtext(".//PMID") or "").strip()
        types = publication_types_text(
            e.text for e in article_elem.findall(".//PublicationTypeList/PublicationType"))
        if pmid and types:
            out[pmid] = types
    return out


#: PMIDs per efetch of the publication-type catch-up: the size of the populate's batches.
PUBTYPE_BATCH = 200


def backfill_publication_types(*, apply: bool = False, after_id: int = 0, limit: int = 2000,
                               batch: int = PUBTYPE_BATCH, fetch=None) -> dict:
    """The publication types of PubMed records stored before they were read at ingestion.

    The populate downloads only the PMIDs the library does not hold, so a record ingested
    before `publication_type` was read never gets it on its own. One page: up to `limit`
    records with a PMID and no type, after `after_id`, asked of efetch `batch` at a time
    (`fetch`, `pubmed_efetch` by default, spaced by its NCBI throttle). A dry run (the
    default) counts what it would write; `apply` writes each type where the row has none
    (never replaces one). Returns the counts, the curated designs found (what
    `study_design.raw_design_sql` now reads first) and `next_after_id` (None at the end)."""
    from .study_design import curated_design
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT id, btrim(pmid) AS pmid FROM literature_document
            WHERE btrim(coalesce(pmid, '')) ~ '^[0-9]+$'
              AND NULLIF(btrim(coalesce(publication_type, '')), '') IS NULL
              AND id > :after
            ORDER BY id LIMIT :n
        """), {"after": int(after_id), "n": max(1, int(limit))}).mappings().all()
    ids_of: dict[str, list[int]] = {}
    for r in rows:
        ids_of.setdefault(str(r["pmid"]), []).append(int(r["id"]))
    pmids = list(ids_of)
    out = {"dry_run": not apply, "records": len(rows), "pmids": len(pmids), "typed": 0,
           "written": 0, "not_returned": 0, "errors": 0, "curated": {},
           "next_after_id": (int(rows[-1]["id"]) if len(rows) >= max(1, int(limit)) else None)}
    get = fetch or (lambda ids: pubmed_efetch(ids, timeout=120))
    for i in range(0, len(pmids), max(1, int(batch))):
        chunk = pmids[i:i + max(1, int(batch))]
        try:
            found = pubmed_publication_types(get(chunk).content)
        except Exception as e:                               # noqa: BLE001 - one batch, counted
            logger.warning(f"publication types batch {i // max(1, int(batch))}: {redact_keys(e)[:160]}")
            out["errors"] += 1
            continue
        out["not_returned"] += sum(1 for p in chunk if p not in found)
        writes = []
        for pmid, types in found.items():
            for doc_id in ids_of.get(pmid, []):
                out["typed"] += 1
                design = curated_design(types)
                if design:
                    out["curated"][design] = out["curated"].get(design, 0) + 1
                writes.append({"id": doc_id, "pt": types})
        if apply and writes:
            with engine.begin() as c:
                for w in writes:
                    out["written"] += c.execute(text("""
                        UPDATE literature_document SET publication_type = :pt
                        WHERE id = :id AND NULLIF(btrim(coalesce(publication_type, '')), '') IS NULL
                    """), w).rowcount or 0
    return out


def fetch_pubmed(query: str, cursor: int = 0, size: int = 20, *, send=None, ncbi_get=None,
                 timeout: float | None = None) -> SourcePage:
    """One page of PubMed for `query`: the PMIDs from `cursor` (`pubmed_esearch`), their
    records (`pubmed_efetch`, `parse_pubmed`), and the total PubMed announces. The populate
    calls the two halves apart, to download only the records the library does not hold.

    A failure after the esearch, or an efetch that returns fewer articles than PMIDs, is a
    `PartialSourceFetch` that carries the total: neither "ok" nor "no results" (A2-01)."""
    esr = pubmed_esearch(query, cursor, size, send=send, ncbi_get=ncbi_get, timeout=timeout or 30)
    total = _as_total(esr.get("count", 0))
    ids = [str(p).strip() for p in (esr.get("idlist") or []) if str(p).strip()][:size]
    if not ids:
        return SourcePage([], total, None, 0)
    try:
        got = pubmed_page(pubmed_efetch(ids, send=send, timeout=timeout or 90).content)
    except Exception as _e:
        raise PartialSourceFetch([], total, redact_keys(_e)[:200]) from _e
    # L'efetch peut RÉUSSIR et rendre moins de notices qu'on lui a demandé d'identifiants.
    # Rien ne lève alors, et une recherche dont l'esearch avait trouvé 306 enregistrements
    # s'affichait « aucun résultat » : c'est le même fetch partiel, dit de la même façon.
    if got.raw_count < len(ids):
        raise PartialSourceFetch(got.records, total,
                                 f"efetch a rendu {got.raw_count} notice(s) pour {len(ids)} identifiant(s)")
    return SourcePage(got.records, total, int(cursor) + len(ids) if len(ids) >= size else None, len(ids))


def _live_fetch_pubmed(query: str, max_results: int) -> tuple[list[dict], int | None]:
    """The live panel's page of PubMed (`fetch_pubmed`), and its real hitcount.

    Renvoie (résultats, hitcount_réel). `hitcount_réel` = esearchresult.count = le NOMBRE
    VRAI d'enregistrements PubMed correspondant à la requête, le même compteur que sur
    pubmed.ncbi.nlm.nih.gov, qui peut dépasser de loin les notices rapatriées dans le
    panneau (cause du « 306 sur PubMed mais 35 ici »). Le même plafond que les quatre autres
    sources du panneau (`LIVE_PREVIEW_MAX_PER_SOURCE`) : il compare des nombres par source.
    Un échec avant l'esearch est un ÉCHEC de la source (`SourceFetchError`), pas une réponse
    à zéro, qui se lisait « aucun résultat » (audit A2-01) ; après, un fetch partiel."""
    try:
        page = fetch_pubmed(query, 0, min(max_results, LIVE_PREVIEW_MAX_PER_SOURCE), timeout=12)
    except PartialSourceFetch as _pe:
        logger.warning(f"_live_fetch_pubmed partial: {_pe.reason}")
        raise PartialSourceFetch([_panel_record(r, "PubMed") for r in _pe.items], _pe.total, _pe.reason) from _pe
    except Exception as _e:
        logger.warning(f"_live_fetch_pubmed error: {redact_keys(_e)[:300]}")
        raise SourceFetchError(redact_keys(_e)[:200]) from _e
    return [_panel_record(r, "PubMed") for r in page.records], page.total


#: L'adresse donnée à OpenAlex avec chaque appel, celle que la recherche donnait déjà.
OPENALEX_MAILTO = CONTACT_EMAIL


def openalex_params(params: dict | None = None) -> dict:
    """Les paramètres d'un appel à OpenAlex : `mailto`, et la clé quand le serveur en a une.

    OpenAlex facture désormais son API : un appel sans clé puise dans un petit budget
    quotidien gratuit, partagé par tous les clients derrière la même adresse IP, et une fois
    ce budget dépensé chaque appel répond 429 « Insufficient budget » jusqu'à minuit UTC.
    C'est ce qui a arrêté la recherche HPAI exposition du 12 octobre 2026 après 1 594
    notices. Une clé gratuite (openalex.org/settings/api, enregistrée sous OPENALEX_API_KEY)
    donne au serveur un budget à lui, plus large ; une page de recherche coûte, une notice
    lue par son identifiant non. La clé voyage dans l'URL : toute erreur qui peut la citer
    passe par `redact_keys` avant d'être journalisée ou enregistrée."""
    out = {"mailto": OPENALEX_MAILTO, **dict(params or {})}
    key = (os.getenv("OPENALEX_API_KEY") or "").strip()
    if key:
        out["api_key"] = key
    return out


#: How `fetch_openalex` sends its query: through the `title_and_abstract.search` filter,
#: which takes the boolean (paged by cursor); through the default search, title, abstract
#: and full text (paged by cursor); or through the default search ranked by relevance,
#: paged by page number (the populate's full-text pass, kept to its ranked cap).
OPENALEX_MODES = ("title_and_abstract", "search", "relevance")


def openalex_abstract(inverted_index) -> str | None:
    """The abstract OpenAlex gives as an inverted index ({word: [positions]}), rebuilt:
    each word at each of its positions, in position order. None when there is none. The
    live panel showed no abstract at all, where the populate rebuilt it. PURE."""
    if not inverted_index:
        return None
    try:
        words = {}
        for w, positions in inverted_index.items():
            for pos in positions:
                words[pos] = w
        return " ".join([words[i] for i in sorted(words.keys())]) or None
    except Exception:                                        # noqa: BLE001 - an index that does not read
        return None


def parse_openalex(payload: dict) -> list[dict]:
    """OpenAlex /works → records. `external_id` is the work's short identifier (W...), the
    one the library stores; `url` its DOI, else its OpenAlex page. A work without an
    identifier or a title is left out. `authors` (the first five) and `journal` are read
    for the live panel; the populate does not store them. PURE."""
    out: list[dict] = []
    for work in payload.get("results") or []:
        ext_id = work.get("id", "").split("/")[-1]
        title = work.get("title") or ""
        if not ext_id or not title:
            continue
        doi = _normalize_doi(work.get("doi"))
        loc = work.get("primary_location") or {}
        out.append({
            "title": title,
            "abstract": openalex_abstract(work.get("abstract_inverted_index")),
            "year": work.get("publication_year"),
            "url": doi or f"https://openalex.org/{ext_id}",
            "doi": doi,
            "external_id": ext_id,
            "source_type": "article",
            # Every author (they were cut at five), "Family, Given" (`display_name_author`).
            "authors": [n for n in (display_name_author(((a or {}).get("author") or {}).get("display_name"))
                                    for a in (work.get("authorships") or [])) if n],
            "journal": (loc.get("source") or {}).get("display_name"),
            "language": work.get("language") or None,
        })
    return out


def openalex_page(payload: dict) -> SourcePage:
    """One answer of OpenAlex: its works, `meta.count`, `meta.next_cursor`. PURE."""
    meta = payload.get("meta") or {}
    return SourcePage(parse_openalex(payload), _as_total(meta.get("count")), meta.get("next_cursor"),
                      len(payload.get("results") or []))


def fetch_openalex(query: str, cursor: Any = "*", size: int = 25, *, mode: str = "title_and_abstract",
                   send=None, timeout: float = 20, filters: list[str] | None = None) -> SourcePage:
    """One page of OpenAlex for `query`, sent as `mode` says (`OPENALEX_MODES`): `cursor` is
    OpenAlex's cursor ("*" for the first page), or the page number in mode `relevance`;
    `size` its `per-page`. Raises for an HTTP error: a 429 or a 500 is not "no results".
    `filters`: more filters, in OpenAlex's syntax (a count within some years). Through
    `openalex_params`: `mailto`, and the key in the URL when the server has one."""
    import requests as _req
    if mode not in OPENALEX_MODES:
        raise ValueError(f"OpenAlex mode {mode!r}: one of {OPENALEX_MODES}")
    if mode == "relevance":
        # sort=relevance_score:desc : au plafond, les plus pertinents (BM25 d'OpenAlex), pas
        # les plus récents. `per-page`, avec un TRAIT D'UNION : `per_page` était refusé.
        params = openalex_params({"search": query, "per-page": size, "page": cursor,
                                  "sort": "relevance_score:desc",
                                  **({"filter": ",".join(filters)} if filters else {})})
    else:
        # Pas de virgule dans un filtre OpenAlex : elle y sépare deux filtres.
        sent = ({"filter": "title_and_abstract.search:" + query.replace(",", " ")}
                if mode == "title_and_abstract" else {"search": query})
        if filters:
            sent["filter"] = ",".join([*([sent["filter"]] if "filter" in sent else []), *filters])
        params = openalex_params({**sent, "per-page": size, "cursor": cursor})
    resp = _send(send, lambda: _req.get("https://api.openalex.org/works", params=params, timeout=timeout),
                 "OpenAlex")
    resp.raise_for_status()
    return openalex_page(resp.json())


def _live_fetch_openalex(query: str, max_results: int,
                         param: str | None = None) -> tuple[list[dict], int | None]:
    """The live panel's page of OpenAlex, and the total OpenAlex announces. `param` says how
    `query` travels, as in the populate (`openalex_source_query`): `title_and_abstract`,
    the filter, which takes the boolean; `search`, the default search, `query` sent as
    given. Absent, `query` is free text and its keyword bag goes to `search`. The panel
    sent eight keywords where the search sends the clean boolean (audit A2-04)."""
    if param in ("title_and_abstract", "search"):
        mode, q = param, query
    else:
        mode, q = "search", (_plain_keywords(query) or query)
    try:
        page = fetch_openalex(q, "*", min(max_results, LIVE_PREVIEW_MAX_PER_SOURCE), mode=mode, timeout=10)
    except Exception as _e:
        # Caviarder AVANT de couper, et avant de journaliser : la clé est un paramètre de
        # l'URL que requests cite (audit A2-02). Même ordre dans les fetchers suivants.
        logger.warning(f"_live_fetch_openalex error: {redact_keys(_e)[:300]}")
        raise SourceFetchError(redact_keys(_e)[:200]) from _e
    return [_panel_record(r, "OpenAlex") for r in page.records], page.total


def _crossref_year(item: dict) -> int | None:
    """L'année de publication d'une notice Crossref : `issued` (la date de publication
    que Crossref retient), puis `published-print`, `published-online`, `published`, et
    `created` en dernier. `created` seul était lu : c'est la date du DÉPÔT du DOI, si
    bien qu'un article de 1995 déposé en 2009 entrait daté de 2009 et que les filtres
    d'années le plaçaient mal. PUR/testable."""
    for key in ("issued", "published-print", "published-online", "published", "created"):
        parts = ((item or {}).get(key) or {}).get("date-parts") or []
        if parts and parts[0] and parts[0][0]:
            try:
                return int(parts[0][0])
            except (TypeError, ValueError):
                continue
    return None


def crossref_abstract(abstract):
    """A Crossref abstract read as text when it is markup that parses on its own; as given
    otherwise (JATS with its `jats:` prefix undeclared does not, and is kept as given, as
    the populate always kept it). PURE."""
    if abstract and abstract.startswith("<"):
        try:
            import xml.etree.ElementTree as _ET
            abstract = "".join(_ET.fromstring(abstract).itertext()).strip()
        except Exception:                                    # noqa: BLE001 - kept as given
            pass
    return abstract


def parse_crossref(payload: dict) -> list[dict]:
    """Crossref /works → records. `external_id` is the DOI, normalised; a work without a DOI
    or a title is left out, as the populate leaves it out (the panel listed it, with its
    DOI as a URL written twice). `year` is the publication's (`_crossref_year`), not the
    deposit's. `authors` (the first five) and `journal` are read for the live panel; the
    populate does not store them. PURE."""
    out: list[dict] = []
    for item in payload.get("message", {}).get("items", []):
        doi = _normalize_doi(item.get("DOI"))
        titles = item.get("title", [])
        title = titles[0] if titles else ""
        if not doi or not title:
            continue
        out.append({
            "title": title,
            "abstract": crossref_abstract(item.get("abstract")) or None,
            "year": _crossref_year(item),
            "url": f"https://doi.org/{doi}",
            "doi": doi,
            "external_id": doi,
            "source_type": "article",
            # Every author (they were cut at five), "Family, Given"; an organisation by its name.
            "authors": [n for n in (author_name(a.get("family") or a.get("name"), a.get("given"))
                                    for a in (item.get("author") or []) if isinstance(a, dict)) if n],
            "journal": (item.get("container-title") or [None])[0],
            "language": item.get("language") or None,
        })
    return out


def fetch_crossref(query: str, cursor: int = 0, size: int = 20, *, send=None, timeout: float = 20,
                   filters: str | None = None) -> SourcePage:
    """One page of Crossref for `query`, free text (Crossref reads no boolean): `cursor` is
    the offset, `size` the rows. No `sort`: Crossref's dates are unreliable, a sort by date
    brings works dated "2121" first; its default is relevance. `next_cursor` is the next
    offset while a page comes back full. Raises for an HTTP error."""
    import requests as _req
    params = {"query": query, "rows": size, "offset": cursor, "mailto": CONTACT_EMAIL,
              **({"filter": filters} if filters else {})}
    resp = _send(send, lambda: _req.get("https://api.crossref.org/works", params=params, timeout=timeout),
                 "Crossref")
    resp.raise_for_status()
    return crossref_page(resp.json(), cursor, size)


def crossref_page(payload: dict, cursor: int = 0, size: int = 20) -> SourcePage:
    """One answer of Crossref, asked at offset `cursor` for `size` rows: its works,
    `total-results`, and the next offset while the page comes back full. PURE."""
    msg = payload.get("message", {})
    items = msg.get("items", [])
    return SourcePage(parse_crossref(payload), _as_total(msg.get("total-results")),
                      int(cursor) + size if len(items) >= size else None, len(items))


def _live_fetch_crossref(query: str, max_results: int) -> tuple[list[dict], int | None]:
    """The live panel's page of Crossref, and the total it announces."""
    try:
        page = fetch_crossref(query, 0, min(max_results, LIVE_PREVIEW_MAX_PER_SOURCE), timeout=10)
    except Exception as _e:
        logger.warning(f"_live_fetch_crossref error: {redact_keys(_e)[:300]}")
        raise SourceFetchError(redact_keys(_e)[:200]) from _e
    return [_panel_record(r, "Crossref") for r in page.records], page.total


def europepmc_abstract(abstract):
    """An Europe PMC abstract without its HTML (`<h4>Background</h4>...`), read as text; as
    given when it does not read as markup. PURE."""
    if abstract and abstract.startswith("<"):
        try:
            import xml.etree.ElementTree as _ET
            abstract = "".join(_ET.fromstring(f"<root>{abstract}</root>").itertext()).strip()
        except Exception:                                    # noqa: BLE001 - kept as given
            pass
    return abstract


def europepmc_authors(res: dict) -> list[str]:
    """Every author of a Europe PMC result, "Family, Given" (they were cut at five): from the
    structured `authorList` of `resultType=core` (last name, then first name or initials, a
    collective by its name), else from `authorString` ("Smith J, de Souza A"). PURE."""
    listed = ((res.get("authorList") or {}).get("author") or []) if isinstance(res.get("authorList"), dict) else []
    names = []
    for a in listed:
        if not isinstance(a, dict):
            continue
        n = (author_name(a.get("lastName"), a.get("firstName") or a.get("initials"))
             or " ".join(str(a.get("collectiveName") or a.get("fullName") or "").split()))
        if n:
            names.append(n)
    if names:
        return names
    return [author_name(*split_author_name(p)) for p in str(res.get("authorString") or "").rstrip(".").split(", ")
            if p.strip()]


def parse_europepmc(payload: dict, preprints: bool = False) -> list[dict]:
    """Europe PMC /search (resultType core) → records. `external_id` is the PMC identifier,
    else the PMID, else the DOI; for the preprint facet (`preprints`), Europe PMC's own
    identifier (PPR...), else the DOI. A record without one or without a title is left
    out. `authors` (the first five) and `journal` are read for the live panel; the populate
    does not store them. PURE."""
    out: list[dict] = []
    for res in payload.get("resultList", {}).get("result", []):
        doi = _normalize_doi(res.get("doi"))
        pmid, pmcid = res.get("pmid"), res.get("pmcid")
        ext_id = (res.get("id") or doi) if preprints else (pmcid or pmid or doi)
        title = res.get("title") or ""
        if not ext_id or not title:
            continue
        yt = res.get("pubYear")
        if preprints:
            url = (f"https://europepmc.org/article/{res.get('source','PPR')}/{res.get('id')}"
                   if res.get("id") else (f"https://doi.org/{doi}" if doi else None))
        else:
            url = (f"https://europepmc.org/article/{pmcid or pmid}" if (pmcid or pmid)
                   else (f"https://doi.org/{doi}" if doi else None))
        out.append({
            "title": title,
            "abstract": europepmc_abstract(res.get("abstractText")) or None,
            "year": int(yt) if yt and str(yt).isdigit() else None,
            "url": url,
            "doi": doi,
            "external_id": ext_id,
            "source_type": "preprint" if preprints else "article",
            "authors": europepmc_authors(res),
            "journal": res.get("journalTitle") or ("Preprint" if preprints else None),
            "language": res.get("language") or None,
            # For a MEDLINE record, the same types as PubMed's (`publication_types_text`).
            "publication_type": publication_types_text(
                ((res.get("pubTypeList") or {}).get("pubType") or [])
                if isinstance(res.get("pubTypeList"), dict) else []),
        })
    return out


def europepmc_page(payload: dict, preprints: bool = False) -> SourcePage:
    """One answer of Europe PMC: its records, `hitCount`, `nextCursorMark`. PURE."""
    return SourcePage(parse_europepmc(payload, preprints), _as_total(payload.get("hitCount")),
                      payload.get("nextCursorMark"), len(payload.get("resultList", {}).get("result", [])))


def fetch_europepmc(query: str, cursor: Any = "*", size: int = 25, *, preprints: bool = False,
                    send=None, timeout: float = 20) -> SourcePage:
    """One page of Europe PMC for `query`, sent as given (`europepmc_source_query`, and for
    the preprint facet `(...) AND (SRC:PPR)`): `cursor` is its `cursorMark` ("*" for the
    first page), `size` its `pageSize`. `resultType=core`, the one that carries the
    abstract. No `sort`: Europe PMC ranks by relevance by default, and `sort=RELEVANCE` is
    a value it refuses with an empty list. A long query goes in a POST body (`epmc_send`).
    Raises for an HTTP error: a 429 or a 500 is not "no results"."""
    import requests as _req
    params = {"query": query, "format": "json", "pageSize": size, "resultType": "core", "cursorMark": cursor}
    resp = _send(send, lambda: epmc_send(_req, params, timeout=timeout),
                 "Europe PMC preprints" if preprints else "Europe PMC")
    resp.raise_for_status()
    return europepmc_page(resp.json(), preprints)


def _live_fetch_europepmc(query: str, max_results: int) -> tuple[list[dict], int | None]:
    """The live panel's page of Europe PMC, and the total it announces. `query` is the one
    `live_source_queries` builds, the populate's (`europepmc_source_query`, without
    PubMed's field tags)."""
    try:
        page = fetch_europepmc(query, "*", min(max_results, LIVE_PREVIEW_MAX_PER_SOURCE), timeout=10)
    except Exception as _e:
        logger.warning(f"_live_fetch_europepmc error: {redact_keys(_e)[:300]}")
        raise SourceFetchError(redact_keys(_e)[:200]) from _e
    return [_panel_record(r, "EuropePMC") for r in page.records], page.total


def _live_fetch_preprints(query: str, max_results: int) -> tuple[list[dict], int | None]:
    """Préprints (bioRxiv, medRxiv, Research Square, …) via Europe PMC (filtre SRC:PPR).
    Europe PMC indexe les préprints AVEC recherche plein-texte par mots-clés - au
    contraire de l'API biorxiv (dates/DOI uniquement) qu'utilisaient les anciens
    scanners medRxiv/bioRxiv (peu/pas de résultats). `query` porte déjà la restriction à
    la collection des préprints (`live_source_queries`), comme celle du populate : le
    panneau l'ajoutait une seconde fois."""
    try:
        page = fetch_europepmc(query, "*", min(max_results, LIVE_PREVIEW_MAX_PER_SOURCE), preprints=True,
                               timeout=10)
    except Exception as _e:
        logger.warning(f"_live_fetch_preprints error: {redact_keys(_e)[:300]}")
        raise SourceFetchError(redact_keys(_e)[:200]) from _e
    return [_panel_record(r, "Preprints") for r in page.records], page.total


def _live_dedup_key(result: dict) -> str | None:
    """La clé de dédup du panneau de recherche en direct : le DOI, sinon le titre normalisé
    quand il fait au moins 20 caractères, comme la dédup de l'ingestion. None : la notice
    reste seule. Le titre exact, sans longueur minimale, fondait en une deux « Editorial »
    ou deux « Correction » sans DOI. PUR/testable."""
    doi = (result.get("doi") or "").strip().lower()
    if doi:
        return "doi:" + doi
    title = re.sub(r"[^a-z0-9]+", " ", (result.get("title") or "").lower()).strip()
    return ("ttl:" + title) if len(title) >= 20 else None


#: Le temps laissé aux sources du panneau en direct, en secondes : au-delà, celles qui
#: n'ont pas répondu sont dites « timeout » et la réponse part SANS les attendre.
LIVE_FEDERATION_CUTOFF_S = 30.0


def library_check_sql() -> str:
    """« Ces résultats du panneau en direct sont-ils déjà en bibliothèque ? » : par
    l'identifiant externe et par le DOI, tous deux repliés en minuscules (paramètres `:eids`
    et `:dois`, déjà repliés). Chaque moitié lit son index d'expression,
    `ix_litdoc_external_id_lower` et `ix_litdoc_doi_lower` (schema_boot) : les expressions
    sont celles des index, à l'identique. Pur."""
    return ("SELECT external_id, LOWER(doi) FROM literature_document "
            "WHERE project_context = 'literev' AND ("
            "  LOWER(external_id) = ANY(CAST(:eids AS text[]))"
            "  OR LOWER(doi) = ANY(CAST(:dois AS text[])))")


def _federated_live_search(
    query: str,
    max_per_source: int = 50,
    pubmed_query: str | None = None,
    general_query: str | None = None,
    filters: dict | None = None,
    cutoff_s: float = LIVE_FEDERATION_CUTOFF_S,
    pubmed_widen: bool | None = None,
) -> tuple[list[dict], list[str], dict[str, int], dict[str, dict]]:
    """Interroge les sources externes en parallèle, déduplique (par DOI puis
    titre normalisé), marque in_local_db, et score chaque résultat
    (sémantique cosinus + lexical + hybride). Réutilisé par /search (fédéré)
    et par la recherche live des scénarios.

    Les requêtes par source sont celles de la recherche (`live_source_queries`,
    api/search.py : bornes d'années et exclusion des préprints pour PubMed, booléen propre
    pour OpenAlex, mots-clés pour Crossref, facette préprints sautée quand les filtres
    l'excluent), et chaque statut dit `query_sent` (audit A2-04). Les sources qui n'ont pas
    répondu sous `cutoff_s` sont dites « timeout » et la réponse part sans les attendre :
    la sortie du `with ThreadPoolExecutor` attendait TOUTES les sources après la coupure,
    puis jetait leurs réponses (audit A2-03).

    Retourne (results triés par hybrid_score desc, sources_queried,
    raw_counts par source avant déduplication, statut par source)."""
    import concurrent.futures
    from .search import live_source_queries  # lazy: circular at module level
    pubmed_query = pubmed_query or query
    general_query = general_query or query
    _queries = live_source_queries(general_query, pubmed_query, filters, widen=pubmed_widen)

    # Les sources du panneau, écrites une fois (`LIVE_PANEL_SOURCES`), et le fetcher de
    # chacune lu au moment de l'appel. Les préprints (bioRxiv/medRxiv/…) passent par Europe
    # PMC (SRC:PPR), recherche par mots-clés réelle, à la place des scanners medRxiv/bioRxiv
    # (dates seules) et des proxys PubMed PROSPERO/Cochrane.
    _fetchers = {name: globals()[f"_live_fetch_{source}"] for name, source in LIVE_PANEL_SOURCES}
    source_fns = [(name, fn, _queries.get(name) or {"query": general_query, "how": "whole"})
                  for name, fn in _fetchers.items()]

    import time as _t_fed
    _t0_fed = _t_fed.time()
    all_results: list[dict] = []
    sources_queried: list[str] = []
    raw_counts: dict[str, int] = {name: 0 for name, _, _ in source_fns}
    # Statut par source pour le diagnostic ("not working / slow") : ok / empty /
    # error / timeout / skipped, + latence et la requête envoyée. Les sources non
    # complétées dans le délai restent "timeout" (auparavant silencieusement absentes de
    # la réponse).
    source_status: dict[str, dict[str, Any]] = {
        name: {"status": "timeout", "count": 0, "latency_ms": None,
               "query_sent": spec.get("query") or "", "query_how": spec.get("how"),
               # Ce que l'aperçu envoie quand la recherche envoie autre chose (OpenAlex en
               # morceaux) : dit, pas tu.
               **({"query_note": spec["note"]} if spec.get("note") else {})}
        for name, _, spec in source_fns
    }
    for name, _, spec in source_fns:
        if spec.get("how") == "skipped":
            source_status[name].update(status="skipped", error=spec.get("note"))
    # L'exécuteur est tenu à la main, comme dans le populate : la sortie d'un `with`
    # appelle shutdown(wait=True), qui attend toutes les sources, coupure comprise.
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=8)
    try:
        futures = {executor.submit(fn, spec["query"], max_per_source, **({"param": spec.get("param")}
                                                                          if name == "OpenAlex" else {})): name
                   for name, fn, spec in source_fns if spec.get("how") != "skipped"}
        try:
            for future in concurrent.futures.as_completed(futures, timeout=cutoff_s):
                name = futures[future]
                _ms = round((_t_fed.time() - _t0_fed) * 1000)
                try:
                    _res = future.result()
                    # Un fetcher renvoie soit une liste, soit (liste, total_trouvé_réel).
                    # PubMed fournit son vrai hitcount (esearchresult.count), qui peut
                    # dépasser les lignes rapatriées → le badge affiche le vrai total.
                    if isinstance(_res, tuple):
                        items, _found = _res
                    else:
                        items, _found = _res, None
                    _found = _found if (_found is not None and _found >= len(items)) else len(items)
                    raw_counts[name] = _found
                    all_results.extend(items)
                    source_status[name].update({
                        "status": "ok" if items else "empty",
                        "count": _found, "fetched": len(items), "latency_ms": _ms,
                    })
                    sources_queried.append(name)      # a répondu, et sa réponse est là
                except PartialSourceFetch as _pe:
                    # La moitié d'une réponse : ce qui est revenu est gardé, et le
                    # panneau le dit « partiel » au lieu de l'afficher complet.
                    logger.warning(f"federated source {name} partial: {_pe.reason}")
                    raw_counts[name] = _pe.total or len(_pe.items)
                    all_results.extend(_pe.items)
                    source_status[name].update({
                        "status": "partial", "count": raw_counts[name],
                        "fetched": len(_pe.items), "latency_ms": _ms,
                        "error": redact_keys(_pe.reason)[:200],
                    })
                    sources_queried.append(name)
                except Exception as _fe:
                    # PAS dans sources_queried : une source en échec n'est pas une
                    # source interrogée, et le panneau la listait parmi celles qu'il
                    # annonçait avoir fouillées.
                    logger.warning(f"federated source {name} error: {_fe}")
                    source_status[name].update({
                        "status": "error", "count": 0, "latency_ms": _ms,
                        "error": redact_keys(_fe)[:200],
                    })
        except concurrent.futures.TimeoutError:
            _late = [n for f, n in futures.items() if not f.done()]
            logger.warning(f"federated search: {len(_late)} source(s) au-delà de {cutoff_s:.0f} s "
                           f"({', '.join(_late)}) ; réponse rendue sans elles.")
    finally:
        # Sans attendre les retardataires : leurs fils finissent seuls et leur réponse
        # n'est plus lue par personne. cancel_futures : celles qui n'ont pas démarré.
        executor.shutdown(wait=False, cancel_futures=True)

    # Marquage in_local_db. external_id est hétérogène selon la source (DOI brut pour
    # Crossref/EuropePMC, "pmid:<id>" pour PubMed, URL pour OpenAlex) : on compare donc
    # l'external_id stocké aux external_id des résultats, ET le DOI stocké aux DOI des
    # résultats, tous deux repliés en minuscules, comme les compare la boucle plus bas (un
    # DOI tenu pour identifiant externe s'écrit en majuscules chez une source, en
    # minuscules chez une autre). Deux recherches INDEXÉES (audit A2-06) : `LOWER(external_id)`
    # (l'index d'expression `ix_litdoc_external_id_lower`, WP-17) et `LOWER(doi)` (l'index
    # d'expression `ix_litdoc_doi_lower`). Sans le premier, le repli en minuscules balayait
    # la table entière à chaque aperçu, et la comparaison était faite telle quelle.
    dois: set[str] = set()
    ext_ids: set[str] = set()
    for r in all_results:
        if r.get("doi"):
            dois.add(str(r["doi"]).strip().lower())
        if r.get("external_id"):
            ext_ids.add(str(r["external_id"]).strip().lower())
    in_db_keys: set[str] = set()
    if dois or ext_ids:
        try:
            with engine.connect() as conn:
                rows_db = conn.execute(text(library_check_sql()),
                                       {"eids": sorted(ext_ids), "dois": sorted(dois)}).fetchall()
                for _r in rows_db:
                    if _r[0]:
                        in_db_keys.add(str(_r[0]).strip().lower())
                    if _r[1]:
                        in_db_keys.add(_r[1])
        except Exception as _dbe:
            logger.warning(f"federated DB check error: {_dbe}")
    for r in all_results:
        _doi = (r.get("doi") or "").strip().lower()
        _eid = str(r.get("external_id") or "").strip().lower()
        r["in_local_db"] = bool((_doi and _doi in in_db_keys) or (_eid and _eid in in_db_keys))

    # Déduplication par DOI (sinon titre normalisé), suivi des sources
    import re as _re2
    deduped: dict[str, dict] = {}
    for r in all_results:
        key = _live_dedup_key(r) or ("id:" + str(id(r)))
        if key in deduped:
            existing = deduped[key]
            srcs = existing.setdefault("also_in_sources", [])
            if r.get("source_name") and r["source_name"] not in srcs and r["source_name"] != existing.get("source_name"):
                srcs.append(r["source_name"])
            for f in ("abstract", "year", "url", "doi"):
                if not existing.get(f) and r.get(f):
                    existing[f] = r[f]
            existing["in_local_db"] = existing.get("in_local_db") or r.get("in_local_db")
        else:
            r.setdefault("also_in_sources", [])
            deduped[key] = r
    deduped_list = list(deduped.values())

    # Scoring sémantique + lexical + hybride
    def _lexical_overlap(q_words: set[str], text_blob: str) -> float:
        if not q_words:
            return 0.0
        hay = set(_re2.findall(r"[a-z0-9]{3,}", (text_blob or "").lower()))
        if not hay:
            return 0.0
        return min(1.0, len(q_words & hay) / max(1, len(q_words)))

    q_words = set(_re2.findall(r"[a-z0-9]{3,}", (query or "").lower()))
    openai_key = os.getenv("OPENAI_API_KEY")
    q_emb = None
    res_embs: list[list[float] | None] = [None] * len(deduped_list)
    if openai_key and deduped_list:
        # Borne anti-latence : le scoring sémantique est sur le chemin de la
        # requête (l'utilisateur attend la réponse). On ne ré-embedde donc QUE les
        # N meilleurs résultats par recouvrement lexical (retrieve-then-rerank) ;
        # au-delà, semantic_score reste 0 (ces résultats sont déjà peu pertinents).
        # Évite d'embedder ~400 résultats par requête. Timeout court + garde par
        # lot pour qu'un appel lent/échoué ne fige pas ni n'annule tout le scoring.
        SEM_SCORE_CAP = 60
        cand_idx = sorted(
            range(len(deduped_list)),
            key=lambda i: _lexical_overlap(
                q_words,
                (deduped_list[i].get("title", "") or "") + " " + (deduped_list[i].get("abstract") or "")),
            reverse=True,
        )[:SEM_SCORE_CAP]
        try:
            from llm_usage import MeteredOpenAI as _OAI
            _client = _OAI(api_key=openai_key, timeout=8.0)
            q_emb = _client.embeddings.create(
                input=[(query or "").replace("\n", " ").strip()],
                model=_model("embedding"),
            ).data[0].embedding
            texts = [((deduped_list[i].get("title", "") or "") + ". " + (deduped_list[i].get("abstract") or "")).replace("\n", " ").strip()[:2000]
                     for i in cand_idx]
            for b in range(0, len(texts), 256):
                try:
                    emb_resp = _client.embeddings.create(input=texts[b:b + 256], model=_model("embedding"))
                    for j, d in enumerate(emb_resp.data):
                        res_embs[cand_idx[b + j]] = d.embedding
                except Exception as _be:
                    logger.warning(f"federated scoring batch error: {_be}")
        except Exception as _ee:
            logger.warning(f"federated scoring embed error: {_ee}")
            q_emb = None

    def _cosine(a, b) -> float:
        if not a or not b:
            return 0.0
        import math as _m
        dot = sum(x * y for x, y in zip(a, b, strict=False))
        na = _m.sqrt(sum(x * x for x in a)); nb = _m.sqrt(sum(y * y for y in b))
        return dot / (na * nb) if na and nb else 0.0

    for i, r in enumerate(deduped_list):
        blob = (r.get("title", "") or "") + " " + (r.get("abstract") or "")
        r["lexical_score"] = round(_lexical_overlap(q_words, blob), 4)
        sem = max(0.0, _cosine(q_emb, res_embs[i])) if (q_emb and res_embs[i]) else 0.0
        r["semantic_score"] = round(sem, 4)

    # ④ Fusion HYBRIDE par Reciprocal Rank Fusion (RRF) au lieu d'une somme pondérée :
    # on classe INDÉPENDAMMENT par lexical puis par sémantique et on somme 1/(k+rang).
    # Sans paramètre à régler, et robuste au fait que seuls les SEM_SCORE_CAP premiers
    # résultats ont un score sémantique (les autres, sem=0, ne comptent que par le
    # lexical) - une somme pondérée mélangeait ces échelles hétérogènes. k=60 (usuel).
    # Un résultat n'obtient de crédit d'un signal que si ce signal est > 0 (sinon tous
    # les ex-æquo à 0 en bas du classement pollueraient le score).
    _RRF_K = 60
    _rrf = [0.0] * len(deduped_list)
    _order_lex = sorted(range(len(deduped_list)),
                        key=lambda i: deduped_list[i]["lexical_score"], reverse=True)
    for _rank, _i in enumerate(_order_lex):
        if deduped_list[_i]["lexical_score"] > 0:
            _rrf[_i] += 1.0 / (_RRF_K + _rank + 1)
    _order_sem = sorted(range(len(deduped_list)),
                        key=lambda i: deduped_list[i]["semantic_score"], reverse=True)
    for _rank, _i in enumerate(_order_sem):
        if deduped_list[_i]["semantic_score"] > 0:
            _rrf[_i] += 1.0 / (_RRF_K + _rank + 1)
    # Normalisation en [0,1] pour l'affichage (le front affiche hybrid_score.toFixed(2)
    # comme badge) : on divise par le meilleur score RRF → 1er résultat ≈ 1.00, l'ORDRE
    # reste identique au RRF brut.
    _rrf_max = (max(_rrf) if _rrf else 0.0) or 1.0
    for _i, r in enumerate(deduped_list):
        r["hybrid_score"] = round(_rrf[_i] / _rrf_max, 4)

    deduped_list.sort(key=lambda r: r.get("hybrid_score", 0.0), reverse=True)
    return deduped_list, sources_queried, raw_counts, source_status


@app.post("/user-scenarios/{scenario_id}/search/live")
def search_live(
    scenario_id: str,
    # Borné : sans borne, un `max_per_source=5000` faisait rapatrier 5 000 identifiants
    # à PubMed et un esummary de 5 000, pendant que les autres sources en gardaient 50.
    max_per_source: int = Query(50, ge=1, le=200),
    lang: str | None = Query(None),
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Live federated search across the external sources in parallel.

    Un APERÇU, et rien d'autre : la réponse dit ce que chaque base reçoit et rend, et
    marque les notices que la bibliothèque n'a pas. Elle lançait, dès qu'une notice était
    nouvelle, la recherche exhaustive entière et le pipeline payant qui la suit, sous un
    bouton qui disait « aperçu » (audit A2-05, A8-06). Les notices nouvelles entrent au
    corpus par une action explicite, `POST .../search/live/ingest`, et elles seules.

    `lang` est accepté pour les clients qui l'envoient encore ; l'aperçu ne produit rien
    dans une langue."""
    row = _get_user_scenario_or_404(scenario_id)
    query = row["query"]
    # Le booléen que la recherche fédère (sa stratégie, sinon la requête quand elle est
    # absente ou dégradée) et la variante PubMed, choisis par la même règle que le plan :
    # une variante PubMed vide faisait interroger PubMed sur la question tapée. Pliés avec
    # les facettes du scénario comme le populate les plie (`_federated_queries`, sans
    # appel au modèle) : l'aperçu interrogeait la seule requête principale, plus étroite
    # que la recherche qu'il montre.
    fed = _federated_queries(row)

    all_results, sources_queried, raw_counts, source_status = _federated_live_search(
        query, max_per_source, pubmed_query=fed["pubmed"], general_query=fed["general"],
        pubmed_widen=fed["pubmed_widen"],
        filters=row.get("filters") or {},
    )
    # Une facette que l'aperçu n'a pas pu envoyer est dite sur chaque source interrogée.
    if fed["note"]:
        for _st in source_status.values():
            if _st.get("status") != "skipped":
                _st["query_note"] = "; ".join(n for n in (_st.get("query_note"), fed["note"]) if n)
    new_count = sum(1 for r in all_results if not r["in_local_db"])

    # Compteur RÉEL du corpus du scénario (identique à l'onglet Corpus) pour que
    # le panneau « recherche en direct » soit cohérent avec le corpus. Le bloc
    # fédéré ci-dessus n'interroge que les APIs externes (plafonné) ; il ne
    # reflète PAS la correspondance locale réelle.
    _thr = _get_scenario_threshold(scenario_id)
    corpus_total = 0
    corpus_above = 0
    try:
        with engine.connect() as _cc:
            _cr = _cc.execute(text(f"""
                SELECT COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE {relevant_gate_tail_sql('d', 'ars', ':thr')}) AS above
                FROM article_scenarios ars
                JOIN literature_document d ON d.id = ars.document_id
                WHERE ars.scenario_id = :sid AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
            """), {"sid": scenario_id, "thr": _thr}).mappings().first()
        corpus_total = int(_cr["total"] or 0)
        corpus_above = int(_cr["above"] or 0)
    except Exception as _ce:
        logger.warning(f"search_live corpus count {scenario_id}: {_ce}")

    return {
        "results": all_results,
        "total": len(all_results),
        "new_count": new_count,
        "corpus_total": corpus_total,
        "corpus_above_threshold": corpus_above,
        "threshold": _thr,
        "sources_queried": sources_queried,
        "source_raw_counts": raw_counts,
        "source_status": source_status,
        # Les facettes : combien sont pliées dans la requête (dont les ET), et celles qui n'y sont pas.
        "facets_federated": fed["facets"],
        "facets_and_federated": fed["and_facets"],
        "facets_not_shown": fed["untranslated"],
        "facets_skipped": fed["skipped"],
        # Plus jamais vrai : l'aperçu ne lance rien. Gardé pour les clients qui le lisent.
        "ingesting_background": False,
        # Ce que l'action d'ingestion prendrait : les notices que la bibliothèque n'a pas.
        "ingest": {"route": f"/user-scenarios/{scenario_id}/search/live/ingest", "new_count": new_count},
    }


#: Les champs d'une notice de l'aperçu que l'ingestion accepte du client, et rien d'autre.
_LIVE_RECORD_FIELDS = ("title", "abstract", "doi", "year", "authors", "journal", "url",
                       "external_id", "source_name")


#: Le nom d'une base dans l'aperçu, et la `source` que la recherche écrit pour elle. La
#: facette des préprints s'appelle « Preprints » dans le panneau et `preprint` en base :
#: écrite `preprints`, la notice échappait à `preprint_sql` (qui lit `source IN
#: ('preprint', ...)`) et au compte PRISMA des préprints. Tiré de `LIVE_PANEL_SOURCES` et
#: de `source_record_keys`, et non écrit à la main (audit A2-22).
_LIVE_RECORD_SOURCES = {name.lower(): source_record_keys(source)[0] for name, source in LIVE_PANEL_SOURCES}

#: Le nom sous lequel une notice ajoutée depuis l'aperçu est mémorisée dans
#: `scenario_additions`, à la place du fichier d'un ajout par téléversement.
LIVE_PANEL_ADDITION = "live search panel"


def _live_record_source(source_name: str | None) -> str:
    """La `source` sous laquelle une notice de l'aperçu entre en bibliothèque : celle que la
    recherche écrit pour la même base (`pubmed`, `openalex`, `crossref`, `europepmc`,
    `preprint`)."""
    s = (source_name or "").strip().lower().replace(" ", "")
    return _LIVE_RECORD_SOURCES.get(s, "live")


def ingest_live_records(scenario_id: str, records: list[dict], include: bool = False,
                        by: str | None = None) -> dict[str, Any]:
    """Les notices d'un aperçu que la personne a choisi d'ajouter, et elles seules : en
    bibliothèque (`_ingest_doc_direct`, la même écriture que la recherche), liées au
    scénario sans score (le scoring automatique les note), incluses à la main si demandé.
    Jamais un populate. Rend un rapport par notice et les comptes.

    Chaque notice est un AJOUT À LA MAIN, mémorisé dans `scenario_additions` dans la même
    transaction que son lien, comme un fichier téléversé (`additions.add_records`) : la
    recherche suivante supprime les liens qu'elle n'apparie pas, sauf les décisions d'un
    relecteur et les ajouts à la main. Sans cette mémoire, une notice ajoutée par le bouton
    (un résultat Crossref par mots-clés, une notice sans résumé) quittait le corpus à la
    première relance, en silence, et la carte PRISMA ne la comptait nulle part."""
    from .double_blind import _write_ars_screening          # lazy: double_blind is loaded after this module
    from .scenario_store import CORPUS_KEPT, corpus_change, decision_origin, in_gate_sql, mark_corpus_change
    out: list[dict] = []
    added = already = failed = 0
    # Le mouvement du sous-ensemble pertinent, marqué UNE fois après la boucle quand une
    # notice l'a changé (audit A4-34), et non une écriture de réglages par notice. Un lien
    # posé sans score reste hors de la porte, sauf sous un seuil nul : c'est elle qui le
    # dit (`in_gate_sql`), et une notice arrivée dehors ne date rien (audit A3-18). Le plus
    # fort de ce que chaque notice a fait (`corpus_change`) est marqué.
    # Dans un `finally` : une notice qui lève après que d'autres ont validé leur
    # inclusion (chacune dans sa transaction) ne doit pas leur faire perdre la marque.
    change = CORPUS_KEPT
    try:
        for rec in records or []:
            if not isinstance(rec, dict):
                continue
            rec = {k: rec.get(k) for k in _LIVE_RECORD_FIELDS}
            title = sanitize_db_text(str(rec.get("title") or "").strip())
            if not title:
                failed += 1
                out.append({"status": "failed", "error": "no title"})
                continue
            doi = _normalize_doi(rec.get("doi")) if rec.get("doi") else None
            ext_id = str(rec.get("external_id") or "").strip() or doi or None
            authors = rec.get("authors")
            if isinstance(authors, list):
                # Stockés comme la recherche les stocke (`stored_authors`, « ; ») : la virgule
                # sépare déjà le nom du prénom dans bien des notices.
                authors = stored_authors([str(a) for a in authors if a])
            try:
                year = int(rec["year"]) if rec.get("year") not in (None, "") else None
            except (TypeError, ValueError):
                year = None
            try:
                _src = _live_record_source(rec.get("source_name"))
                doc_id, is_new = _ingest_doc_direct(
                    source=_src, title=title,
                    abstract=sanitize_db_text(rec.get("abstract")) if rec.get("abstract") else None,
                    year=year, url=rec.get("url"), external_id=ext_id, doi=doi,
                    authors=authors or None, journal=rec.get("journal") or None,
                    # Le type que la recherche écrit pour la facette des préprints.
                    source_type="preprint" if _src == "preprint" else "article",
                    publication_type=rec.get("publication_type") or None,
                    # Une notice venue du client ne complète pas une ligne qu'une autre
                    # revue lit (`linked_to_another_scenario`).
                    shared_text_of=scenario_id)
            except Exception as e:                               # noqa: BLE001 - une notice, dite
                logger.warning(f"ingest_live_records {scenario_id}: {e}")
                failed += 1
                out.append({"title": title, "status": "failed", "error": redact_keys(e)[:200]})
                continue
            if doc_id is None:
                failed += 1
                out.append({"title": title, "status": "failed", "error": "not ingested"})
                continue
            change_here = CORPUS_KEPT
            with engine.begin() as c:
                _link = c.execute(text(f"""
                    INSERT INTO article_scenarios AS ars (document_id, scenario_id, similarity_score)
                    VALUES (:d, :s, NULL)
                    ON CONFLICT (document_id, scenario_id) DO NOTHING
                    RETURNING ars.document_id, {in_gate_sql('ars')} AS inside
                """), {"d": doc_id, "s": scenario_id}).first()
                linked = _link[0] if _link is not None else None
                change_here = corpus_change(_link is not None and _link[1])
                # L'ajout à la main, mémorisé avec le lien. Un ajout déjà mémorisé (un fichier
                # téléversé) garde sa provenance.
                c.execute(text("""
                    INSERT INTO scenario_additions (scenario_id, document_id, filename)
                    VALUES (:s, :d, :f)
                    ON CONFLICT (scenario_id, document_id) DO NOTHING
                """), {"s": scenario_id, "d": doc_id, "f": LIVE_PANEL_ADDITION})
                if include and linked is not None:
                    decision_origin(c, "added")
                    change_here = max(change_here, _write_ars_screening(
                        c, scenario_id, doc_id, "included", None,
                        "Added by hand from the live search panel", mark_moved=False, by=by))
            # Compté une fois la transaction de la notice validée, pas avant.
            change = max(change, change_here)
            if linked is not None:
                added += 1
            else:
                already += 1
            out.append({"id": int(doc_id), "title": title, "doi": doi, "status": "added" if linked is not None
                        else "already_in_corpus", "new_document": bool(is_new)})
    finally:
        if change:
            with engine.begin() as c:
                mark_corpus_change(c, scenario_id, change)
    # Les liens nouveaux attendent un score : le scoring automatique les note sans délai.
    scored = False
    if added:
        try:
            from .relevance import score_new_links           # lazy: relevance is loaded after this module
            scored = bool(score_new_links(scenario_id))
        except Exception as e:                               # noqa: BLE001 - jamais bloquant
            logger.warning(f"ingest_live_records {scenario_id} scoring: {e}")
    return {"scenario_id": scenario_id, "received": len(records or []), "added": added,
            "already_in_corpus": already, "failed": failed, "scoring_started": scored, "records": out}


@app.post("/user-scenarios/{scenario_id}/search/live/ingest")
def ingest_live_search_records(scenario_id: str, payload: dict, request: Request = None,
                               _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Ajoute au corpus les notices de l'aperçu données dans `records` (celles de la réponse
    de `POST .../search/live`, telles quelles), et elles seules. `include: true` les inclut
    à la main. Au plus `LIVE_INGEST_MAX_RECORDS` notices par appel : tout ce qu'un aperçu
    peut montrer. La borne de 200 refusait d'un bloc un aperçu de 214 nouvelles notices,
    que le bouton envoie en un seul appel."""
    from fastapi import HTTPException
    _get_user_scenario_or_404(scenario_id)
    records = (payload or {}).get("records")
    if not isinstance(records, list) or not records:
        raise HTTPException(status_code=422, detail="records: a non-empty list of preview records is expected")
    if len(records) > LIVE_INGEST_MAX_RECORDS:
        raise HTTPException(status_code=422,
                            detail=f"records: at most {LIVE_INGEST_MAX_RECORDS} records per call")
    return ingest_live_records(scenario_id, records, include=bool((payload or {}).get("include")),
                               by=actor_of(request))


@app.get("/search/limits")
def search_limits() -> dict[str, Any]:
    """Les plafonds et le budget de temps qu'applique CE serveur, pour l'écran de recherche.

    L'écran les écrivait en dur (« les 2 000 plus pertinentes », « jusqu'à 20 000 ») alors
    qu'ils viennent de l'environnement : la production règle LIVE_MAX_PER_SOURCE à
    100 000, et l'écran annonçait 2 000. Mêmes formules que `_run_user_scenario_populate`
    pour une recherche lancée de l'écran (sans `max_results`, donc LIVE_MAX_PER_SOURCE) :
    ce que la carte PRISMA dira après la recherche. Il n'y a plus qu'une recherche, la
    recherche exhaustive. Lecture seule, aucune clé requise.

    Et l'interrupteur du cross-encoder, que l'écran de recherche lit ici, au chargement :
    éteint, il ne montre ni l'étape « affinage du classement », ni l'avis d'un rerank en
    cours, ni le score de rerank d'un article.
    """
    live = int(LIVE_MAX_PER_SOURCE)
    # L'onglet Terrain (décision 5 de l'audit du 28 octobre 2026, au propriétaire) : `banner`
    # le montre sous un bandeau « données illustratives », `hidden` le retire de la barre
    # d'onglets. Réglé par TERRAIN_TAB, sans changer une ligne de code.
    from .terrain import terrain_tab_mode
    return {
        "cross_encoder_enabled": cross_encoder_enabled(),
        "terrain_tab": terrain_tab_mode(),
        # Toutes les notices que chaque base apparie, jusqu'à ce garde-fou.
        "per_source": max(live, int(EXHAUSTIVE_MAX_PER_SOURCE)),
        # Crossref et le passage en texte intégral d'OpenAlex, classés par pertinence.
        "ranked_per_source": max(1, min(live, int(RANKED_PASS_MAX))),
        # Le temps laissé aux bases pour tout rendre, en secondes.
        "budget_s": int(max(POPULATE_FEDERATION_BUDGET, EXHAUSTIVE_FEDERATION_BUDGET)),
    }


# ── CORE, watched (30 November 2026) ─────────────────────────────────────────
# CORE failed for months in ways nobody saw until a search or a backfill came out thin:
# timeouts, 429s, and from November HTTP 500 to every request ("Azure search failed with
# status code: 503", its search backend out of capacity, even for the example of its own
# documentation). Nothing on our side makes CORE answer; what we can do is know at once,
# in its own words, and never let it slow or hold anything (api/pipeline.py: the breaker of the
# full-text step, one try in a search while it is down). The background worker makes one cheap
# search an hour with the server's key, keeps CORE's state in `source_health`, and emails
# SOURCES_WATCH_EMAIL when an outage has lasted CORE_WATCH_ALERT_AFTER_H hours, then when CORE
# is back. /sources/health and the owner's monitor show it.

#: The pause between two checks of CORE, in seconds, and the hours an outage lasts before the
#: owner is told by email.
CORE_WATCH_EVERY_S = int(os.getenv("CORE_WATCH_EVERY_S", "0") or 0) or 3600
CORE_WATCH_ALERT_AFTER_H = float(os.getenv("CORE_WATCH_ALERT_AFTER_H", "0") or 0) or 6.0
#: The search a check makes: one word, one record, the cheapest call CORE has (one token).
CORE_WATCH_QUERY = "influenza"
CORE_SEARCH_URL = "https://api.core.ac.uk/v3/search/works"
#: up: it answered; limited: our key's budget is spent (429); down: no answer, or a refusal
#: that is CORE's (5xx); no_key: CORE_API_KEY is not set, CORE is not queried at all.
SOURCE_STATES = ("up", "limited", "down", "no_key", "no_credit")
_core_watch_last = [0.0]


def probe_core(timeout: float = 15.0) -> dict[str, Any]:
    """One search on CORE with the server's key: its state (SOURCE_STATES), status, time and
    what CORE said (its hit count, or its own error text, the key masked). Never raises."""
    import time as _t
    import requests as _req
    key = (os.getenv("CORE_API_KEY") or "").strip()
    if not key:
        return {"state": "no_key", "http": None, "ms": None, "said": "CORE_API_KEY is not set: CORE is not queried"}
    t0 = _t.monotonic()
    try:
        r = _req.get(CORE_SEARCH_URL, params={"q": CORE_WATCH_QUERY, "limit": 1},
                     headers={"Authorization": f"Bearer {key}", "User-Agent": "LiteRev-Evidence/1.0"}, timeout=timeout)
    except Exception as e:                                   # noqa: BLE001 - a silence is a state
        return {"state": "down", "http": None, "ms": round((_t.monotonic() - t0) * 1000),
                "said": redact_keys(f"{type(e).__name__}: {e}")[:200]}
    ms = round((_t.monotonic() - t0) * 1000)
    if r.status_code == 200:
        try:
            hits = (r.json() or {}).get("totalHits")
        except ValueError:
            hits = None
        return {"state": "up", "http": 200, "ms": ms, "said": f"{hits} records for {CORE_WATCH_QUERY!r}"}
    from .pipeline import core_error_text  # lazy: pipeline is loaded after this module
    return {"state": "limited" if r.status_code == 429 else "down", "http": r.status_code, "ms": ms,
            "said": core_error_text(r)}


def _core_paused_now() -> bool:
    from .pipeline import core_paused  # lazy: pipeline is loaded after this module
    return core_paused()


def source_health_rows() -> list[dict[str, Any]]:
    """What the worker last saw of each watched source, for /sources/health and the monitor."""
    try:
        with engine.connect() as c:
            rows = c.execute(text("SELECT source, state, since, checked_at, last_ok_at, last_http, last_said, "
                                  "last_ms, alerted_at FROM source_health ORDER BY source")).mappings().all()
    except Exception as e:                                   # noqa: BLE001 - before the table exists
        logger.warning(f"source_health: {e}")
        return []
    iso = (lambda v: v.isoformat() if v is not None else None)
    return [{**dict(r), **{k: iso(r[k]) for k in ("since", "checked_at", "last_ok_at", "alerted_at")}} for r in rows]


def _core_watch_mail(kind: str, row: dict[str, Any]) -> bool:
    """The owner told of CORE's outage (`kind` "down") or of its end ("up"), at
    SOURCES_WATCH_EMAIL, when it and SMTP_HOST are set. True when sent."""
    if kind == "down":
        subject = "LiteRev: CORE has not answered for hours"
        body = (f"CORE has not answered LiteRev since {row['since']} (last check {row['checked_at']}).\n\n"
                f"What CORE said: {row.get('last_said') or 'nothing (no answer)'}\n\n"
                "LiteRev goes on without it: searches try CORE once and name it as failed on their PRISMA card, "
                "and the full-text step does not wait for it. Nothing to do on our side; if it lasts, CORE's "
                "support is theteam@core.science. Another email will say when CORE answers again.")
    else:
        subject = "LiteRev: CORE answers again"
        body = (f"CORE answers LiteRev again (since {row['since']}). The searches made during the outage did not "
                "read CORE: run them again from their card if CORE's records matter to them.")
    return _send_watch_mail(subject, body, "CORE watch")


def _send_watch_mail(subject: str, body: str, who: str) -> bool:
    """One email of a watch to SOURCES_WATCH_EMAIL, when it and SMTP_HOST are set. True when
    sent; a failure is logged and the watch tries again at its next check."""
    to = (os.getenv("SOURCES_WATCH_EMAIL") or "").strip()
    host = (os.getenv("SMTP_HOST") or "").strip()
    if not to or not host:
        return False
    from .alerts import _send_email_smtp  # lazy: alerts is loaded after this module
    html = "".join(f"<p>{line}</p>" for line in body.split("\n\n"))
    try:
        _send_email_smtp(host, os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASS", ""), to, subject, html, body)
        return True
    except Exception as e:                                   # noqa: BLE001 - logged, tried again next check
        logger.warning(f"{who}: the email could not be sent: {redact_keys(e)}")
        return False


def watch_core(force: bool = False, probe=None) -> dict[str, Any]:
    """One check of CORE by the background worker, at most once every CORE_WATCH_EVERY_S
    (`force`: the tests; `probe`: a stand-in for `probe_core`). Writes its state to
    `source_health`, keeps since when it holds, and tells the owner once of an outage that has
    lasted CORE_WATCH_ALERT_AFTER_H hours, then once of its end. Never raises."""
    import time as _t
    from datetime import datetime as _dt, timezone as _tz
    if not force and _t.monotonic() - _core_watch_last[0] < CORE_WATCH_EVERY_S and _core_watch_last[0]:
        return {}
    _core_watch_last[0] = _t.monotonic()
    try:
        p = (probe or probe_core)()
        now = _dt.now(_tz.utc)
        with engine.connect() as c:
            old = c.execute(text("SELECT state, since, alerted_at FROM source_health WHERE source = 'core'")).mappings().first()
        state = p["state"]
        since = old["since"] if old and old["state"] == state else now
        alerted_at = old["alerted_at"] if old else None
        row = {"state": state, "since": since.isoformat(), "checked_at": now.isoformat(), "last_said": p.get("said")}
        mailed = None
        if state == "down" and alerted_at is None and (now - since).total_seconds() >= CORE_WATCH_ALERT_AFTER_H * 3600:
            if _core_watch_mail("down", row):
                alerted_at, mailed = now, "down"
        elif state == "up" and alerted_at is not None:
            if _core_watch_mail("up", row):
                mailed = "up"
            alerted_at = None
        with engine.begin() as c:
            c.execute(text("""
                INSERT INTO source_health (source, state, since, checked_at, last_ok_at, last_http, last_said, last_ms,
                                           alerted_at)
                VALUES ('core', :st, :since, :now, :ok_at, :http, :said, :ms, :alerted)
                ON CONFLICT (source) DO UPDATE SET state = EXCLUDED.state, since = EXCLUDED.since,
                    checked_at = EXCLUDED.checked_at,
                    last_ok_at = COALESCE(EXCLUDED.last_ok_at, source_health.last_ok_at),
                    last_http = EXCLUDED.last_http, last_said = EXCLUDED.last_said, last_ms = EXCLUDED.last_ms,
                    alerted_at = EXCLUDED.alerted_at
            """), {"st": state, "since": since, "now": now, "ok_at": now if state == "up" else None, "http": p.get("http"),
                   "said": (p.get("said") or "")[:500], "ms": p.get("ms"), "alerted": alerted_at})
        if old is None or old["state"] != state:
            logger.info(f"CORE watch: {state} ({p.get('said')})")
        return {"state": state, "mailed": mailed}
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"CORE watch: {redact_keys(e)}")
        return {}


# ── The AI providers, watched (2 December 2026) ──────────────────────────────
# On 1 December 2026 at 22:23 the OpenAI credit ran out: every embedding, extraction, PICO and
# brief was refused ("You have no credits remaining"), and the owner learned it the next day.
# The worker now reads, once a minute and without calling anyone, whether a provider has
# refused a call for want of credit (`core._PROVIDER_CREDIT_REFUSED_AT`) since its last call
# that was answered (`llm_usage`): its state in `source_health` (`no_credit` or `up`), and
# SOURCES_WATCH_EMAIL told once PROVIDER_WATCH_ALERT_AFTER_MIN minutes into the refusal, then
# once the provider answers again. OpenAI is always watched (the embeddings are its); Claude
# when a chat role is on it.

#: The providers watched, by the name `source_health` keeps them under, and what they are called.
PROVIDER_NAMES = {"openai": "OpenAI", "anthropic": "Claude (Anthropic)"}
#: The minutes a refusal for credit lasts before the owner is told.
PROVIDER_WATCH_ALERT_AFTER_MIN = float(os.getenv("PROVIDER_WATCH_ALERT_AFTER_MIN", "0") or 0) or 10.0
PROVIDER_WATCH_EVERY_S = 60
_provider_watch_last = [0.0]


def _providers_in_use() -> list[str]:
    """OpenAI always (the embeddings); Claude when one of the chat roles is on it."""
    out = ["openai"]
    try:
        from llm_usage import CLAUDE_ROLES, is_claude_model, model_for
        if any(is_claude_model(model_for(r)) for r in CLAUDE_ROLES):
            out.append("anthropic")
    except Exception:                                        # noqa: BLE001 - OpenAI alone
        pass
    return out


def _last_answered(provider: str):
    """The last call this provider answered, as `llm_usage` metered it, or None."""
    cond = "model LIKE 'claude%'" if provider == "anthropic" else "model NOT LIKE 'claude%'"
    with engine.connect() as c:
        return c.execute(text(f"SELECT ts FROM llm_usage WHERE {cond} ORDER BY ts DESC LIMIT 1")).scalar()


def _provider_mail(provider: str, kind: str, row: dict[str, Any]) -> bool:
    name = PROVIDER_NAMES.get(provider, provider)
    where = ("platform.openai.com, Settings, Billing" if provider == "openai"
             else "console.anthropic.com, Settings, Billing")
    if kind == "down":
        subject = f"LiteRev: {name} refuses its calls for lack of credit"
        body = (f"Since {row['since']}, {name} refuses LiteRev's calls for lack of credit. "
                f"{row.get('last_said') or ''}\n\n"
                + ("New searches cannot be scored, and the extractions, the PICO, the briefs and the assistant wait. "
                   if provider == "openai" else "The chat calls Claude answers (extraction, PICO, briefs) wait. ")
                + f"Add credit ({where}): the work that waits resumes by itself within minutes. Another email will "
                "say when it answers again.")
    else:
        subject = f"LiteRev: {name} answers again"
        body = (f"{name} answers LiteRev again (since {row['since']}). The extractions and the background reading "
                "that were waiting resume by themselves; a pipeline cut during the outage may need relaunching "
                "from its review's card.")
    return _send_watch_mail(subject, body, f"{name} watch")


def watch_providers(force: bool = False, refused: dict | None = None) -> dict[str, Any]:
    """One look at the AI providers by the background worker, at most once a minute
    (`force`, `refused`: the tests). No call to any provider: a refusal for credit recorded
    after its last answered call is `no_credit`, kept until a call is answered again. Writes
    `source_health`, tells the owner once PROVIDER_WATCH_ALERT_AFTER_MIN minutes into the
    refusal and once at its end. Never raises."""
    import time as _t
    from datetime import datetime as _dt, timezone as _tz
    if not force and _provider_watch_last[0] and _t.monotonic() - _provider_watch_last[0] < PROVIDER_WATCH_EVERY_S:
        return {}
    _provider_watch_last[0] = _t.monotonic()
    out: dict[str, Any] = {}
    try:
        from . import core as _core
        marks = dict(_core._PROVIDER_CREDIT_REFUSED_AT if refused is None else refused)
        now = _dt.now(_tz.utc)
        for provider in _providers_in_use():
            last_ok = _last_answered(provider)
            refused_at = marks.get(provider)
            with engine.connect() as c:
                old = c.execute(text("SELECT state, since, alerted_at FROM source_health WHERE source = :p"),
                                {"p": provider}).mappings().first()
            if refused_at and (last_ok is None or last_ok.timestamp() < float(refused_at)):
                state = "no_credit"
            elif old and old["state"] == "no_credit" and (last_ok is None or last_ok <= old["since"]):
                state = "no_credit"                          # refused before a restart, not answered since
            else:
                state = "up"
            since = old["since"] if old and old["state"] == state else now
            said = (f"Refused for lack of credit; its last answered call was at {last_ok.isoformat() if last_ok else 'none'}."
                    if state == "no_credit" else
                    f"Last answered call at {last_ok.isoformat() if last_ok else 'none yet'}.")
            alerted_at = old["alerted_at"] if old else None
            row = {"since": since.isoformat(), "last_said": said}
            mailed = None
            if state == "no_credit" and alerted_at is None and \
                    (now - since).total_seconds() >= PROVIDER_WATCH_ALERT_AFTER_MIN * 60:
                if _provider_mail(provider, "down", row):
                    alerted_at, mailed = now, "down"
            elif state == "up" and alerted_at is not None:
                if _provider_mail(provider, "up", row):
                    mailed = "up"
                alerted_at = None
            with engine.begin() as c:
                c.execute(text("""
                    INSERT INTO source_health (source, state, since, checked_at, last_ok_at, last_said, alerted_at)
                    VALUES (:p, :st, :since, :now, :ok, :said, :alerted)
                    ON CONFLICT (source) DO UPDATE SET state = EXCLUDED.state, since = EXCLUDED.since,
                        checked_at = EXCLUDED.checked_at, last_ok_at = EXCLUDED.last_ok_at,
                        last_said = EXCLUDED.last_said, alerted_at = EXCLUDED.alerted_at
                """), {"p": provider, "st": state, "since": since, "now": now, "ok": last_ok, "said": said,
                       "alerted": alerted_at})
            if old is None or old["state"] != state:
                logger.info(f"{PROVIDER_NAMES[provider]} watch: {state}")
            out[provider] = {"state": state, "mailed": mailed}
    except Exception as e:                                   # noqa: BLE001 - never blocking
        logger.warning(f"provider watch: {redact_keys(e)}")
    return out


@app.get("/sources/health")
def sources_health(query: str = Query("cardiac arrest", max_length=300),
                   timeout: int = Query(12, ge=1, le=30), raw: bool = False,
                   _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Diagnostic des sources externes (live search).

    Interroge en parallèle les SEPT sondes (PubMed, OpenAlex, Crossref, Europe PMC,
    OpenAIRE, l'API bioRxiv/medRxiv, ReliefWeb) avec une requête minimale et renvoie, par
    sonde, le statut HTTP, la latence (ms), un compteur de résultats et l'erreur
    éventuelle. Permet de diagnostiquer « sources lentes / ne répondent plus »
    directement en production (où l'accès réseau sortant diffère du sandbox). L'API
    bioRxiv/medRxiv n'est plus une source de la recherche (elle ne cherche pas par
    mots-clés ; Europe PMC indexe ces deux serveurs) : elle reste sondée parce que l'étape
    du texte intégral l'interroge par DOI. ReliefWeb est un flux séparé.

    ATTENTION : les autres fetchers de la fédération (Semantic Scholar, DOAJ,
    ClinicalTrials.gov, CORE, arXiv) ne sont PAS sondés. « 7 joignables sur 7 » ne
    signifie donc pas que toute la fédération est saine ; la réponse porte `probed` et
    `not_probed` pour que ce soit explicite.

    `raw=true` : OpenAlex reçoit la requête TELLE QUELLE (et non ses mots-clés), et DOAJ
    est sondée de la même façon. C'est le mode qui permet de bissecter, depuis la
    production et sans créer de scénario, ce qu'une de ces deux API refuse d'un booléen :
    sur HPAI_last, toutes deux ont répondu 400 au booléen portable brut.
    Lecture seule, aucune écriture ; mais sept requêtes sortantes à chaque appel, dont deux
    sous les clés du serveur (NCBI, et OpenAlex dont le budget quotidien est celui du
    populate) : la clé d'écriture est demandée, comme pour tout diagnostic d'exploitation,
    et `timeout` est borné (une sonde tenait un fil de l'API aussi longtemps qu'un hôte
    gardait la connexion ouverte).
    """
    import concurrent.futures
    import time as _t
    from datetime import datetime as _dtm, timezone as _tz
    import requests as _req

    ua = {"User-Agent": f"LiteRev/1.0 (mailto:{CONTACT_EMAIL})"}
    # La clé NCBI n'est plus posée ici : la sonde PubMed passe par `_ncbi_get`, qui la
    # porte et espace les départs comme le reste du trafic NCBI.
    eutils_params = {"db": "pubmed", "term": query, "retmax": 1, "retmode": "json",
                     "tool": "literev", "email": CONTACT_EMAIL}

    # (nom, url, params, headers, extracteur de compteur depuis le JSON)
    probes = [
        # `esearchresult.count` : le VRAI nombre d'enregistrements, celui du site PubMed.
        # Le sondage lisait la longueur de `idlist`, qui vaut au plus `retmax` (1 ici) :
        # PubMed affichait donc « 1 » dans le diagnostic là où les cinq autres sondes
        # rendaient leur total réel, et la source la plus fournie passait pour la plus
        # maigre. Le compteur sert à comparer les sources entre elles : il doit compter
        # la même chose chez toutes.
        ("PubMed (eutils)", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
         eutils_params, ua,
         lambda j: int(j.get("esearchresult", {}).get("count", 0) or 0)),
        ("OpenAlex", "https://api.openalex.org/works",
         openalex_params({"search": (query if raw else _plain_keywords(query)), "per-page": 1,
                          "select": "id,title"}), ua,
         lambda j: j.get("meta", {}).get("count")),
        ("Crossref", "https://api.crossref.org/works",
         {"query": query, "rows": 1, "select": "DOI,title"}, ua,
         lambda j: j.get("message", {}).get("total-results")),
        ("EuropePMC", EPMC_SEARCH_URL,
         {"query": epmc_query(query), "resultType": "lite", "pageSize": 1, "format": "json"}, ua,
         lambda j: j.get("hitCount")),
        # OpenAIRE (Graph API v2) : sondée AUSSI, parce que la fédération l'a vue répondre
        # 400 au booléen entier de la requête HPAI de production sans que rien d'autre que
        # le journal du populate ne le dise. `search=` reçoit la requête telle quelle :
        # sonder avec le booléen portable d'un scénario dit si c'est la syntaxe ou la
        # longueur qu'elle refuse. `header.numFound` est son total.
        ("OpenAIRE", "https://api.openaire.eu/graph/v2/researchProducts",
         {"search": query, "pageSize": 1}, {**ua, "Accept": "application/json"},
         lambda j: int((j.get("header") or {}).get("numFound"))),
        # Plus une source de recherche : l'API du texte intégral des préprints, par DOI.
        ("bioRxiv/medRxiv (full text)", "https://api.biorxiv.org/details/biorxiv/2024-01-01/2024-01-07/0/json",
         None, ua,
         lambda j: (j.get("messages", [{}])[0] or {}).get("total")),
        # ReliefWeb (flux SÉPARÉ, littérature grise) : sondé ici pour qu'une panne, un
        # appname non approuvé ou un quota épuisé soit VISIBLE dans le diagnostic de
        # production, et pas seulement au moment d'une ingestion.
        ("ReliefWeb (situation reports)", "https://api.reliefweb.int/v2/reports",
         {"appname": RELIEFWEB_APPNAME or "unconfigured", "limit": 0,
          "filter[field]": "disaster_type.name", "filter[value]": "Epidemic"}, ua,
         lambda j: j.get("totalCount")),
    ]

    if raw:
        import urllib.parse as _ulib
        # Le même chemin que le fetcher du populate : la requête dans le CHEMIN de l'URL.
        probes.append(("DOAJ", f"https://doaj.org/api/search/articles/{_ulib.quote(query, safe='')}",
                       {"pageSize": 1}, ua, lambda j: j.get("total")))

    def _probe(name: str, url: str, params, headers, count_fn) -> dict[str, Any]:
        t0 = _t.time()
        try:
            # La sonde PubMed passe par `_ncbi_get` : la clé NCBI et l'espacement du verrou
            # global, sans quoi une sonde pouvait provoquer le 429 qui arrête l'esearch
            # d'un populate en cours.
            if url.startswith("https://eutils.ncbi.nlm.nih.gov/"):
                r = _ncbi_get(url, params, timeout=timeout)
            else:
                r = _req.get(url, params=params, headers=headers, timeout=timeout)
            ms = round((_t.time() - t0) * 1000)
            count = None
            if r.status_code == 200:
                try:
                    count = count_fn(r.json())
                except Exception:
                    count = None
            # Le corps du fournisseur n'est pas relayé : NCBI y répète la clé du serveur,
            # et un corps est un texte tiers sans borne (audit A2-08). Le statut HTTP dit
            # l'essentiel (429 : quota ; 400 : syntaxe refusée ; 403 : clé refusée) ; le
            # corps se lit en appelant le fournisseur soi-même.
            reason = str(getattr(r, "reason", "") or "").strip()
            return {"source": name, "ok": r.status_code == 200, "http": r.status_code,
                    "latency_ms": ms, "count": count,
                    "error": None if r.status_code == 200 else
                    f"HTTP {r.status_code}" + (f" {reason}" if reason else "") + " from the provider"}
        except Exception as e:
            # Un refus que `_ncbi_get` lève après ses essais porte sa réponse : son statut
            # (429 : quota) reste dit, comme quand la réponse était rendue.
            return {"source": name, "ok": False,
                    "http": getattr(getattr(e, "response", None), "status_code", None),
                    "latency_ms": round((_t.time() - t0) * 1000), "count": None,
                    "error": redact_keys(f"{type(e).__name__}: {e}")[:200]}

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(probes)) as ex:
        futs = {ex.submit(_probe, *p): p[0] for p in probes}
        try:
            for f in concurrent.futures.as_completed(futs, timeout=timeout + 5):
                results.append(f.result())
        except concurrent.futures.TimeoutError:
            done = {r["source"] for r in results}
            for name in futs.values():
                if name not in done:
                    results.append({"source": name, "ok": False, "http": None,
                                    "latency_ms": None, "count": None,
                                    "error": "probe timed out"})
    results.sort(key=lambda r: r["source"])
    # Les fetchers de la fédération que ce diagnostic NE sonde PAS. Les nommer dans la
    # réponse évite de lire « 6 joignables sur 6 » comme « toute la fédération est saine ».
    # CORE, probed with the server's key (one token): its own error text is relayed, the key
    # masked and bounded, because it is what tells CORE's outage ("Azure search failed with
    # status code: 503") from a query it refused.
    # Without its key CORE is not queried at all, by the search either: not probed, and
    # `config.core_api_key` says why.
    _core = probe_core(timeout=float(timeout))
    if _core["state"] != "no_key":
        results.append({"source": "CORE", "ok": _core["state"] == "up", "http": _core["http"],
                        "latency_ms": _core["ms"], "count": None,
                        "error": None if _core["state"] == "up" else f"{_core['state']}: {_core['said']}"})
        results.sort(key=lambda r: r["source"])
    not_probed = [s for s in ("Semantic Scholar", "DOAJ", "ClinicalTrials.gov", "arXiv")
                  + (("CORE",) if _core["state"] == "no_key" else ()) if not (raw and s == "DOAJ")]
    return {
        "query": query,
        "checked_at": _dtm.now(_tz.utc).isoformat(),
        "sources": results,
        "reachable": sum(1 for r in results if r["ok"]),
        "total": len(results),
        "probed": [r["source"] for r in results],
        "not_probed": not_probed,
        # Sept sondes, dont deux ne sont pas des sources de la recherche (ReliefWeb, flux
        # séparé ; l'API bioRxiv, texte intégral) : « 7 sur 12 fetchers » additionnait
        # des sondes et des fetchers. On nomme ce qui n'est pas testé, sans compte.
        "coverage_note": (
            f"{len(results)} sondes ; sources de la recherche non testées par cet endpoint : "
            f"{', '.join(not_probed) or 'aucune'}."
        ),
        # What the background worker saw of the sources it watches, hour after hour
        # (`watch_core`), and whether the full-text step leaves CORE out at this moment.
        "watched": source_health_rows(),
        "core_left_out_of_full_texts": _core_paused_now(),
        "config": {
            "ncbi_api_key": bool(os.getenv("NCBI_API_KEY")),
            "openai_api_key": bool(os.getenv("OPENAI_API_KEY")),
            # Présence seulement, jamais la valeur : « Semantic Scholar : 429 après 3
            # tentatives » ne dit pas si la clé est configurée, et c'est la première
            # question à se poser.
            "semantic_scholar_api_key": bool(os.getenv("SEMANTIC_SCHOLAR_API_KEY")),
            "core_api_key": bool(os.getenv("CORE_API_KEY")),
            # Sans elle, OpenAlex puise dans un budget quotidien partagé par l'adresse IP du
            # serveur, et répond 429 « Insufficient budget » une fois ce budget dépensé.
            "openalex_api_key": bool(os.getenv("OPENALEX_API_KEY")),
        },
    }


# ── Parseurs de sources littéraires (PURS / testables) ───────────────────────
# Chaque parseur transforme la réponse brute d'une API en une liste de docs
# {title, abstract, year, url, external_id, doi, source_type}. Le fetcher (closure
# dans le populate) ne fait que le HTTP + la pagination puis délègue ici - de sorte
# que la forme de chaque réponse est vérifiée par des tests SANS réseau. Les cinq
# sources que le panneau en direct partage avec le populate ont le leur plus haut, avec
# leur fetcher (`parse_pubmed`, `parse_openalex`, `parse_crossref`, `parse_europepmc`).
def _parse_semantic_scholar(payload: dict) -> list[dict]:
    """Semantic Scholar Graph API /paper/search → docs. external_id = s2:<paperId>."""
    out: list[dict] = []
    for it in (payload.get("data") or []) if isinstance(payload, dict) else []:
        if not isinstance(it, dict):
            continue
        title = (it.get("title") or "").strip()
        pid = it.get("paperId")
        if not title or not pid:
            continue
        ext = it.get("externalIds") or {}
        doi = ext.get("DOI") or ext.get("doi")
        year = it.get("year")
        out.append({
            "title": title, "abstract": (it.get("abstract") or None),
            "year": int(year) if isinstance(year, int) else None,
            "url": it.get("url") or (f"https://doi.org/{doi}" if doi else None),
            "doi": doi, "external_id": f"s2:{pid}", "source_type": "article",
        })
    return out


def _parse_doaj(payload: dict) -> list[dict]:
    """DOAJ /api/search/articles → docs. external_id = doaj:<id>."""
    out: list[dict] = []
    for it in (payload.get("results") or []) if isinstance(payload, dict) else []:
        bj = (it.get("bibjson") or {}) if isinstance(it, dict) else {}
        title = (bj.get("title") or "").strip()
        did = it.get("id") if isinstance(it, dict) else None
        if not title or not did:
            continue
        doi = None
        for ident in (bj.get("identifier") or []):
            if isinstance(ident, dict) and str(ident.get("type", "")).lower() == "doi":
                doi = ident.get("id"); break
        url = None
        for lk in (bj.get("link") or []):
            if isinstance(lk, dict) and lk.get("url"):
                url = lk.get("url"); break
        try:
            year = int(bj.get("year")) if bj.get("year") else None
        except (TypeError, ValueError):
            year = None
        # DOAJ gives the JOURNAL's languages, not the article's: read only when the journal
        # publishes in one language, which is then the article's.
        _langs = (bj.get("journal") or {}).get("language") if isinstance(bj.get("journal"), dict) else None
        out.append({
            "title": title, "abstract": (bj.get("abstract") or None), "year": year,
            "url": url or (f"https://doi.org/{doi}" if doi else None), "doi": doi,
            "external_id": f"doaj:{did}", "source_type": "article",
            "language": _langs[0] if isinstance(_langs, list) and len(_langs) == 1 else None,
        })
    return out


def _parse_clinicaltrials(payload: dict) -> list[dict]:
    """ClinicalTrials.gov API v2 /studies → docs. external_id = nct:<id>."""
    out: list[dict] = []
    for st in (payload.get("studies") or []) if isinstance(payload, dict) else []:
        ps = (st.get("protocolSection") or {}) if isinstance(st, dict) else {}
        idm = ps.get("identificationModule") or {}
        nct = idm.get("nctId")
        title = (idm.get("briefTitle") or idm.get("officialTitle") or "").strip()
        if not nct or not title:
            continue
        desc = ps.get("descriptionModule") or {}
        year = None
        date = ((ps.get("statusModule") or {}).get("startDateStruct") or {}).get("date") or ""
        if len(date) >= 4 and date[:4].isdigit():
            year = int(date[:4])
        out.append({
            "title": title,
            "abstract": (desc.get("briefSummary") or desc.get("detailedDescription") or None),
            "year": year, "url": f"https://clinicaltrials.gov/study/{nct}",
            "doi": None, "external_id": f"nct:{nct}", "source_type": "clinical_trial",
        })
    return out


def _parse_core(payload: dict) -> list[dict]:
    """CORE API v3 /search/works → docs. external_id = core:<id>."""
    out: list[dict] = []
    for it in (payload.get("results") or []) if isinstance(payload, dict) else []:
        if not isinstance(it, dict):
            continue
        title = (it.get("title") or "").strip()
        cid = it.get("id")
        if not title or cid is None:
            continue
        doi = it.get("doi")
        try:
            year = int(it.get("yearPublished")) if it.get("yearPublished") else None
        except (TypeError, ValueError):
            year = None
        out.append({
            "title": title, "abstract": (it.get("abstract") or None), "year": year,
            "url": it.get("downloadUrl") or (f"https://doi.org/{doi}" if doi else None),
            "doi": doi, "external_id": f"core:{cid}", "source_type": "article",
            # {"code": "en", "name": "English"}, read by api/languages.py as it comes.
            "language": it.get("language") or None,
        })
    return out


def _parse_arxiv(xml_text: str) -> list[dict]:
    """arXiv Atom feed (export.arxiv.org/api/query) → docs. external_id = arxiv:<id>."""
    import xml.etree.ElementTree as _ET
    _ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    out: list[dict] = []
    try:
        root = _ET.fromstring(xml_text)
    except Exception:
        return out
    for e in root.findall("a:entry", _ns):
        title = (e.findtext("a:title", default="", namespaces=_ns) or "").strip()
        aid_url = (e.findtext("a:id", default="", namespaces=_ns) or "").strip()
        if not title or not aid_url:
            continue
        aid = aid_url.rsplit("/abs/", 1)[-1] if "/abs/" in aid_url else aid_url.rsplit("/", 1)[-1]
        summary = (e.findtext("a:summary", default="", namespaces=_ns) or "").strip() or None
        published = e.findtext("a:published", default="", namespaces=_ns) or ""
        year = int(published[:4]) if published[:4].isdigit() else None
        out.append({
            "title": " ".join(title.split()), "abstract": summary, "year": year,
            "url": aid_url, "doi": e.findtext("arxiv:doi", default=None, namespaces=_ns),
            "external_id": f"arxiv:{aid}", "source_type": "preprint",
        })
    return out


def _parse_arxiv_total(xml_text: str) -> int | None:
    """Le total annoncé par arXiv (`opensearch:totalResults`), ou None.

    arXiv ne rendait aucun total au tableau d'identification : « arxiv 2 000 » au plafond
    se lisait comme ce qu'arXiv contient. Sur le premier run de production après #326, le
    sac de huit mots, lu en OU, y avait 2 000 notices ; ce total aurait dit combien de
    dizaines de milliers il y en avait derrière, et donc que la requête reçue n'était pas
    la bonne. PUR/testable."""
    import re as _re
    m = _re.search(r"<opensearch:totalResults[^>]*>\s*(\d+)\s*<", xml_text or "")
    return int(m.group(1)) if m else None


def _openaire_text(v: Any) -> str | None:
    """Extrait une chaîne d'un champ OpenAIRE (str, dict {"$":…}, ou liste)."""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return v.get("$")
    if isinstance(v, list):
        for x in v:
            t = _openaire_text(x)
            if t:
                return t
    return None


def _parse_openaire_graph(payload: dict) -> list[dict]:
    """OpenAIRE Graph API v2 (/graph/v2/researchProducts) → docs. DÉFENSIF : les champs
    (descriptions, pids, publicationDate) varient en forme. external_id = openaire:<id>.
    Remplace l'ancien /search/publications (retiré le 2026-05-31)."""
    out: list[dict] = []
    results = (payload.get("results") if isinstance(payload, dict) else None) or []
    for r in results:
        if not isinstance(r, dict):
            continue
        title = (r.get("mainTitle") or _openaire_text(r.get("title")) or "").strip()
        oid = r.get("id")
        if not title or not oid:
            continue
        _desc = r.get("descriptions") or r.get("description")
        if isinstance(_desc, list):
            _desc = " ".join((d.get("value") if isinstance(d, dict) else str(d)) or "" for d in _desc)
        elif isinstance(_desc, dict):
            _desc = _desc.get("value")
        abstract = (_desc or "").strip() or None
        _pd = str(r.get("publicationDate") or r.get("publicationYear") or "")
        year = int(_pd[:4]) if _pd[:4].isdigit() else None
        doi = None
        for p in (r.get("pids") or r.get("pid") or []):
            if isinstance(p, dict):
                _sch = str(p.get("scheme") or p.get("type") or p.get("@classid") or "").lower()
                _val = p.get("value") or p.get("id") or p.get("$")
                if _sch == "doi" and _val:
                    doi = _val
                    break
        doi = _normalize_doi(doi)
        out.append({
            "title": title, "abstract": abstract, "year": year,
            "url": (f"https://doi.org/{doi}" if doi else None),
            "doi": doi, "external_id": f"openaire:{oid}", "source_type": "article",
            "language": r.get("language") or None,
        })
    return out


#: Le titre normalisé réunit une notice à une ligne existante quand un DOI au plus est
#: connu, ou que les deux sont égaux ; jamais quand les deux en portent un, différent.
#: Paramètres liés : has_tn, tn, has_doi, doi (cf. _ingest_doc_direct).
_TITLE_MATCH_SQL = ("(:has_tn AND title_norm = :tn AND (NOT :has_doi"
                    " OR NULLIF(btrim(doi), '') IS NULL"
                    " OR lower(btrim(doi)) = lower(CAST(:doi AS text))))")

#: Parmi les notices qui répondent aux clés de l'ingestion, celle qu'elle renvoie : une
#: notice NON marquée doublon d'abord, puis par l'identifiant externe, puis par le DOI, puis
#: la plus ancienne. Une notice marquée garde son identifiant et son titre (on ne l'efface
#: jamais) : sans le premier critère, une notice déjà fusionnée pouvait être renvoyée au
#: hasard de la table, liée au scénario, et cachée par toutes les lectures, qui écartent les
#: doublons. `IS TRUE` : une comparaison à NULL (une notice sans identifiant ou sans DOI) trie
#: comme FALSE, et non en tête, où DESC range NULL. Paramètres liés : eid, has_doi, doi.
_MATCH_ORDER_SQL = ("is_duplicate IS TRUE, (external_id = :eid) IS TRUE DESC, "
                    "(:has_doi AND doi = :doi) IS TRUE DESC")


def _refresh_title_abstract_chunks(conn, doc_ids) -> list[int]:
    """Reconstruit le chunk `title_abstract` des documents dont le résumé est arrivé APRÈS
    lui, dans la transaction de l'appelant.

    Une notice ingérée sans résumé reçoit un chunk fait de son seul titre, vectorisé et
    scoré tel quel. Quand le résumé arrive (une autre source, le backfill Europe PMC, la
    dédup qui le recopie d'un doublon), le chunk restait celui du titre : le document
    gardait un score de titre, que la porte de pertinence lit désormais comme un vrai
    score. Le chunk est réécrit (titre + résumé), son vecteur effacé pour que le worker
    le recalcule, et le score de ses liens remis à NULL : « pas encore scoré sur son
    résumé », que le scoring suivant comble, plutôt qu'un score de titre. Seuls les
    chunks qui ne contiennent pas le début du résumé sont touchés. Dans un point de
    sauvegarde : un échec (schéma sans colonne d'embedding) ne défait pas l'appelant.
    Renvoie les documents dont le chunk a été réécrit."""
    ids = sorted({int(i) for i in (doc_ids or []) if i is not None})
    if not ids:
        return []
    try:
        with conn.begin_nested():
            changed = conn.execute(text(f"""
                UPDATE document_chunk c
                   SET content = btrim(coalesce(d.title, '') || E'\\n\\n' || d.abstract),
                       embedding = NULL
                  FROM literature_document d
                 WHERE d.id = c.document_id
                   AND c.chunk_type = 'title_abstract'
                   AND d.id = ANY(CAST(:ids AS bigint[]))
                   AND {has_abstract_sql('d')}
                   AND strpos(c.content, left(btrim(d.abstract), 60)) = 0
                RETURNING c.document_id
            """), {"ids": ids}).scalars().all()
            changed = sorted({int(x) for x in changed})
            if changed:
                conn.execute(text("UPDATE article_scenarios SET similarity_score = NULL "
                                  "WHERE document_id = ANY(CAST(:ids AS bigint[]))"), {"ids": changed})
        return changed
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"_refresh_title_abstract_chunks: {_e}")
        return []


def linked_to_another_scenario(document_id: int, scenario_id: str) -> bool:
    """Does a scenario other than `scenario_id` link this document (`article_scenarios`)?
    Its text is then read by another review, and what one review adds by hand is not
    written on it. A failure to tell answers True: nothing is written."""
    try:
        with engine.connect() as _c:
            return bool(_c.execute(text(
                "SELECT EXISTS (SELECT 1 FROM article_scenarios "
                "WHERE document_id = :d AND scenario_id <> :s)"),
                {"d": document_id, "s": scenario_id}).scalar())
    except Exception as e:                                   # noqa: BLE001 - nothing written
        logger.warning(f"linked_to_another_scenario {document_id}: {e}")
        return True


def _take_over_an_uploaded_row(doc_id: int, *, source: str, source_type: str, external_id: str | None,
                               project_context: str, abstract: str | None, year: int | None,
                               url: str | None, authors: str | None, journal: str | None,
                               doi: str | None, pmid: str | None,
                               publication_type: str | None) -> bool:
    """A row a reviewer uploaded (`source = 'upload'`) that a real source now finds takes
    that source's record: what the source gives replaces what the file said, and the row
    takes the source's name and identifier, so that it reads as checked from then on.

    An uploaded record is nobody's check: its abstract, authors or year come from a file.
    The usual merge only fills EMPTY fields, so the file's text stayed on a row that every
    review the search links then reads. A field the source leaves empty keeps the file's
    value. The identifier is taken only when no other row holds it (the unique index on
    project, identifier and source). The `title_abstract` chunk is rebuilt when the abstract
    changed (`_refresh_title_abstract_chunks`). Returns whether the row was taken over."""
    try:
        with engine.begin() as c:
            took = c.execute(text("""
                UPDATE literature_document d SET
                    abstract = COALESCE(NULLIF(btrim(COALESCE(CAST(:abstract AS text), '')), ''), d.abstract),
                    year     = COALESCE(CAST(:year AS integer), d.year),
                    url      = COALESCE(NULLIF(btrim(COALESCE(CAST(:url AS text), '')), ''), d.url),
                    authors  = COALESCE(NULLIF(btrim(COALESCE(CAST(:authors AS text), '')), ''), d.authors),
                    journal  = COALESCE(NULLIF(btrim(COALESCE(CAST(:journal AS text), '')), ''), d.journal),
                    doi      = COALESCE(NULLIF(btrim(COALESCE(CAST(:doi AS text), '')), ''), d.doi),
                    pmid     = COALESCE(NULLIF(btrim(COALESCE(CAST(:pmid AS text), '')), ''), d.pmid),
                    publication_type = COALESCE(NULLIF(btrim(COALESCE(CAST(:ptype AS text), '')), ''),
                                                d.publication_type),
                    source_type = :stype,
                    source = CASE WHEN free.ok THEN :source ELSE d.source END,
                    external_id = CASE WHEN free.ok THEN :eid ELSE d.external_id END
                FROM (SELECT CAST(:eid AS text) IS NOT NULL AND NOT EXISTS (
                          SELECT 1 FROM literature_document o
                           WHERE o.project_context = :ctx AND o.external_id = :eid
                             AND o.source = :source AND o.id <> :id) AS ok) free
                WHERE d.id = :id AND d.source = 'upload'
                RETURNING d.id
            """), {"id": doc_id, "abstract": abstract, "year": year, "url": url,
                   "authors": authors, "journal": journal, "doi": doi, "pmid": pmid,
                   "ptype": publication_type, "stype": source_type, "source": source,
                   "eid": external_id, "ctx": project_context}).scalar()
            if took is None:
                return False
            if abstract:
                _refresh_title_abstract_chunks(c, [doc_id])
        return True
    except Exception as e:                                   # noqa: BLE001 - the merge goes on
        logger.warning(f"_ingest_doc_direct reprise de la notice téléversée {doc_id}: {e}")
        return False


def _ingest_doc_direct(
    source: str,
    title: str,
    abstract: str | None,
    year: int | None,
    url: str | None,
    external_id: str | None,
    doi: str | None,
    authors: str | None = None,
    journal: str | None = None,
    source_type: str = "article",
    project_context: str = "literev",
    language: Any = None,
    publication_type: str | None = None,
    insert_external_id: str | None = None,
    shared_text_of: str | None = None,
) -> tuple[int | None, bool]:
    """INSERT SQL direct d'un document + chunk title_abstract.

    `insert_external_id` : l'identifiant sous lequel une ligne NOUVELLE est rangée, quand il
    n'est pas `external_id` (qui sert alors à retrouver la ligne existante seulement). Un
    téléversement retrouve un article par son `pmid:`, mais ne range pas une notice que
    personne n'a vérifiée sous cet identifiant (api/additions.py).
    `shared_text_of` : le scénario qui ajoute la notice à la main. Une ligne existante
    qu'un AUTRE scénario lie n'est alors pas complétée : ce que la notice apporte n'est
    pas écrit sur un texte que d'autres revues lisent (`linked_to_another_scenario`).

    `language` : what the source says of the record's language ("eng", "en", a list, CORE's
    mapping), kept as given in `language` and normalised to ISO 639-1 in `language_iso`
    (api/languages.py); when the source says nothing, the language is read in the title and
    abstract by the deterministic detector, and `language_source` says which it was.
    Évite les appels HTTP à l'API locale (POST /documents + POST /chunks).
    Retourne (id_document, is_new) : is_new=True si la ligne vient d'être INSÉRÉE,
    False si le document existait déjà (dédup pré-SELECT, ou course entre fetchers
    parallèles résolue par ON CONFLICT). Le compteur « ingested » ne s'incrémente
    que sur les vrais INSERT - sinon il surcompte les doublons inter-sources.
    """
    # Même classe de bug que le texte intégral, sur le chemin d'ingestion PRINCIPAL :
    # une API JSON peut renvoyer la séquence d'échappement u+0000, que json.loads décode
    # en NUL RÉEL. L'INSERT échoue alors et le document est perdu pour cette recherche.
    # On nettoie à l'entrée, avant `title_norm` (la dédup doit voir le titre déjà
    # normalisé) et avant la construction du chunk title_abstract.
    title = sanitize_db_text(title)
    abstract = sanitize_db_text(abstract)
    authors = sanitize_db_text(authors)
    journal = sanitize_db_text(journal)
    publication_type = sanitize_db_text(publication_type) or None
    doi = _normalize_doi(doi)
    title_norm = _normalize_title(title)
    content_text = f"{title}\n\n{abstract or ''}".strip()
    language = sanitize_db_text(source_language_text(language))
    lang_iso, lang_src = classify_language(language, title, abstract)
    _lang_params = {"language": language, "liso": lang_iso, "lsrc": lang_src}

    # PMID dérivé de l'external_id (« pmid:123 » - format PubMed unifié, cf.
    # _live_fetch_pubmed et le populate) ou d'un external_id purement numérique
    # d'une source PubMed. Renseigne la colonne `pmid` (jusqu'ici NULL par ce
    # chemin) pour que la dédup PMID (maintenance corpus / _softdedup) opère -
    # sans dépendre du format d'external_id. Aucune signature d'appelant modifiée.
    _pmid: str | None = None
    if external_id:
        _eid_s = external_id.strip()
        _mp = re.match(r"^pmid:(\d+)$", _eid_s, re.I)
        if _mp:
            _pmid = _mp.group(1)
        elif source == "pubmed" and _eid_s.isdigit():
            _pmid = _eid_s

    # Dédup en UN SEUL aller-retour (au lieu de deux SELECT séparés) : par external_id,
    # sinon par DOI, sinon par TITRE normalisé - capte les doublons sans DOI (préprints,
    # essais). Titres < 20 car. normalisés ignorés (faux positifs). Le try/except couvre
    # le cas d'une colonne title_norm absente (migration).
    # Le titre ne réunit JAMAIS deux DOI de revue différents : dix éditions d'un « Avian
    # influenza situation update » ou deux « Correction » de même libellé sont des travaux
    # distincts, et la seconde arrivée était repliée sur la première sans laisser de trace.
    # Un DOI manquant d'un côté, ou le même DOI, réunit encore (cf. _TITLE_MATCH_SQL et
    # l'index uq_litdoc_title_norm_doi) ; deux DOI du même travail aussi (plus bas).
    _has_tn = bool(title_norm and len(title_norm) >= 20)
    _insert_eid = insert_external_id or external_id
    _match_params = {"ctx": project_context, "eid": external_id, "ieid": _insert_eid,
                     "tn": title_norm, "has_tn": _has_tn,
                     "doi": doi, "has_doi": bool(doi)}
    try:
        with engine.connect() as _c:
            existing = _c.execute(text(f"""
                SELECT id FROM literature_document
                WHERE project_context = :ctx AND (
                    external_id = :eid OR external_id = :ieid
                    OR {_TITLE_MATCH_SQL}
                    OR (:has_doi AND doi = :doi))
                ORDER BY {_MATCH_ORDER_SQL}, id
                LIMIT 1
            """), _match_params).scalar()
    except Exception:
        with engine.connect() as _c:   # repli : dédup external_id seul (colonne title_norm absente)
            existing = _c.execute(text(
                "SELECT id FROM literature_document "
                "WHERE external_id = :eid AND project_context = :ctx LIMIT 1"
            ), {"eid": external_id, "ctx": project_context}).scalar()
    if not existing and _has_tn and doi:
        # Même titre long, autre DOI : un autre travail, SAUF si les deux DOI désignent le
        # même (une version /v2, une figure figshare ou un préprint d'un article publié sous
        # ce titre ; cf. documents.same_work_doi_match). Sans cela, chaque source qui
        # renvoie une autre version ajoutait une notice, et l'étude comptait deux fois.
        try:
            with engine.connect() as _c:
                _same_title = _c.execute(text("""
                    SELECT id, doi FROM literature_document
                    WHERE project_context = :ctx AND title_norm = :tn
                      AND NULLIF(btrim(doi), '') IS NOT NULL
                    ORDER BY id LIMIT 200
                """), {"ctx": project_context, "tn": title_norm}).all()
            existing = same_work_doi_match(doi, [(r[0], r[1]) for r in _same_title])
        except Exception as _se:
            logger.warning(f"_ingest_doc_direct même travail {doi}: {_se}")
    if existing:
        # ── La notice retrouvée peut être MEILLEURE que celle en base ────────
        # Le document existait, donc on le renvoyait tel quel et on jetait le reste.
        # Or la ligne en base vient souvent de PubMed eSummary, qui ne donne PAS de
        # résumé : l'article restait sans résumé, et la règle « pas de résumé → hors
        # corpus » l'écartait de toutes les recherches à venir, alors qu'Europe PMC ou
        # Crossref venaient précisément de le fournir dans la même fédération.
        # On ne REMPLACE rien : on ne comble que les champs vides.
        # Une notice ajoutée à la main ne comble rien sur une ligne qu'un autre scénario lie.
        if shared_text_of is not None and linked_to_another_scenario(existing, shared_text_of):
            return (existing, False)
        if source != "upload":
            _take_over_an_uploaded_row(existing, source=source, source_type=source_type,
                                       external_id=_insert_eid, project_context=project_context,
                                       abstract=abstract, year=year, url=url, authors=authors,
                                       journal=journal, doi=doi, pmid=_pmid,
                                       publication_type=publication_type)
        if any((abstract, year, authors, journal, doi, _pmid, publication_type)) or lang_src == SOURCE_GIVEN:
            try:
                with engine.begin() as _uc:
                    _uc.execute(text("""
                        UPDATE literature_document SET
                            abstract = COALESCE(NULLIF(TRIM(COALESCE(abstract, '')), ''), :abstract),
                            year     = COALESCE(year, :year),
                            authors  = COALESCE(NULLIF(TRIM(COALESCE(authors, '')), ''), :authors),
                            journal  = COALESCE(NULLIF(TRIM(COALESCE(journal, '')), ''), :journal),
                            doi      = COALESCE(NULLIF(TRIM(COALESCE(doi, '')), ''), :doi),
                            pmid     = COALESCE(NULLIF(TRIM(COALESCE(pmid, '')), ''), :pmid),
                            publication_type = COALESCE(NULLIF(TRIM(COALESCE(publication_type, '')), ''),
                                                        :ptype),
                            -- The language a source GIVES replaces one that was detected,
                            -- undetermined, or stored before it was classified (an archived
                            -- backfill wrote "en" for every record without one).
                            language = CASE WHEN CAST(:lsrc AS text) = 'source'
                                             AND language_source IS DISTINCT FROM 'source'
                                            THEN :language ELSE language END,
                            language_iso = CASE WHEN CAST(:lsrc AS text) = 'source'
                                                 AND language_source IS DISTINCT FROM 'source'
                                                THEN :liso ELSE language_iso END,
                            language_source = CASE WHEN CAST(:lsrc AS text) = 'source'
                                                    AND language_source IS DISTINCT FROM 'source'
                                                   THEN 'source' ELSE language_source END
                        WHERE id = :id
                    """), {"id": existing, "abstract": abstract, "year": year,
                           "authors": authors, "journal": journal, "doi": doi,
                           "pmid": _pmid, "ptype": publication_type, **_lang_params})
                    # Résumé enfin présent : le chunk title_abstract doit exister, sinon
                    # le document reste invisible au scoring sémantique.
                    if abstract:
                        _uc.execute(text("""
                            INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type)
                            SELECT :id, 0, :content, 'title_abstract'
                            WHERE NOT EXISTS (
                                SELECT 1 FROM document_chunk
                                WHERE document_id = :id AND chunk_type = 'title_abstract')
                        """), {"id": existing, "content": content_text})
                        # Et s'il existait déjà, construit sur le titre seul, il est
                        # reconstruit : sinon le score resterait celui du titre.
                        _refresh_title_abstract_chunks(_uc, [existing])
            except Exception as _ue:
                logger.warning(f"_ingest_doc_direct enrichissement {existing}: {_ue}")
        return (existing, False)   # dédup pré-SELECT (external_id / titre normalisé / DOI)

    # INSERT document + chunk dans UNE SEULE transaction : sinon un crash entre
    # les deux laisse un document sans chunk (jamais indexable/cherchable) - c'est
    # l'origine des documents orphelins observés en production.
    with engine.begin() as _c:
        # ON CONFLICT DO NOTHING SANS cible : capte un conflit sur N'IMPORTE quel
        # index unique - uq_literature_document_doi (DOI), uq_litdoc_title_norm_doi
        # (titre normalisé len≥20, et DOI) ET uq_litdoc_ctx_external_source (projet,
        # identifiant externe, source ; schema_boot). Ferme la course entre fetchers
        # parallèles qui pouvaient tous deux passer le pré-SELECT puis INSÉRER deux lignes
        # pour le même article sans DOI (préprint, essai), ou la même notice deux fois.
        doc_id = _c.execute(text("""
            INSERT INTO literature_document (
                source, title, abstract, year, url, external_id,
                project_context, source_type, doi, authors, journal, title_norm, pmid,
                language, language_iso, language_source, publication_type
            ) VALUES (
                :source, :title, :abstract, :year, :url, :external_id,
                :project_context, :source_type, :doi, :authors, :journal, :title_norm, :pmid,
                :language, :liso, :lsrc, :ptype
            )
            ON CONFLICT DO NOTHING
            RETURNING id
        """), {
            "source": source, "title": title, "abstract": abstract,
            "year": year, "url": url, "external_id": _insert_eid,
            "project_context": project_context, "source_type": source_type,
            "doi": doi, "authors": authors, "journal": journal,
            "title_norm": (title_norm or None), "pmid": _pmid, "ptype": publication_type,
            **_lang_params,
        }).scalar()
        is_new = doc_id is not None
        if doc_id is None:
            # Un INSERT concurrent a gagné la course (conflit DOI ou titre normalisé).
            # On récupère la ligne canonique via les MÊMES clés que le pré-SELECT, au
            # lieu de supposer que le conflit portait sur le DOI (qui peut être NULL).
            # En dernier recours, le même titre quel que soit le DOI : tant que l'ancien
            # index unique (project_context, title_norm) n'est pas remplacé (migration au
            # démarrage), c'est lui qui a refusé la ligne, et la notice n'est pas perdue.
            doc_id = _c.execute(text(f"""
                SELECT id FROM literature_document
                WHERE project_context = :ctx AND (
                    external_id = :eid OR external_id = :ieid
                    OR (:has_tn AND title_norm = :tn)
                    OR (:has_doi AND doi = :doi))
                ORDER BY {_MATCH_ORDER_SQL}, ({_TITLE_MATCH_SQL}) IS TRUE DESC, id
                LIMIT 1
            """), _match_params).scalar()

        # INSERT du chunk title_abstract, idempotent : ne crée PAS de second chunk
        # si le document en a déjà un (cas d'un doc atteint via dédup DOI avec un
        # external_id différent - l'origine des chunks dupliqués observés).
        if doc_id is not None and len(content_text) >= 30:
            _c.execute(text("""
                INSERT INTO document_chunk (
                    document_id, chunk_index, content, chunk_type,
                    token_count, chunk_weight, metadata_json
                )
                SELECT :doc_id, 0, :content, 'title_abstract', :token_count, 1.0, '{}'
                WHERE NOT EXISTS (
                    SELECT 1 FROM document_chunk
                    WHERE document_id = :doc_id AND chunk_type = 'title_abstract'
                )
            """), {
                "doc_id": doc_id,
                "content": content_text,
                "token_count": len(content_text.split()),
            })
    # title_norm est désormais inséré directement (colonne présente) → plus d'UPDATE séparé.
    return (doc_id, is_new)
