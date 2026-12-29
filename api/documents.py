"""Documents and chunks: ingestion models, embeddings, quality score, detail endpoints.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text

from .core import app, caller_of, engine, logger, require_api_key, say, visible_scenarios_sql
from .pico_map import MAX_SAMPLE
from llm_usage import is_transient_llm_error
from llm_usage import model_for as _model

# ── Embedding résilient (anti « lot empoisonné ») ────────────────────────────
# L'API embeddings rejette TOUT le lot si UN SEUL input est invalide - le plus
# souvent trop de tokens : l'ancienne garde tronquait à 8000 CARACTÈRES (pas
# tokens), et du texte dense (CJK, identifiants, références) dépasse la limite de
# 8191 tokens. Sans isolation ni borne de tentatives, le lot fautif était
# ré-échoué à chaque cycle → chunks « en attente » bloqués indéfiniment. Ces
# helpers (1) tronquent par TOKENS, (2) mappent la réponse par index, et (3) si un
# lot échoue hors quota, ré-essaient chunk par chunk pour n'isoler QUE le fautif.
# None = pas encore tenté ; False = tiktoken indisponible (repli caractères, ne plus
# réessayer - sinon un téléchargement BPE qui échoue serait retenté à chaque appel) ;
# sinon = l'encodeur. Repli SÛR : 6000 caractères restent < 8191 tokens pour du texte
# réel (tiktoken, quand présent, préserve bien plus de contenu jusqu'à la vraie limite).
_TIKTOKEN_ENC: list = [None]


def _truncate_to_tokens(s: str, max_tokens: int = 8000) -> str:
    if not s:
        return s
    if _TIKTOKEN_ENC[0] is None:
        try:
            import tiktoken
            _TIKTOKEN_ENC[0] = tiktoken.get_encoding("cl100k_base")
        except Exception:
            _TIKTOKEN_ENC[0] = False
    enc = _TIKTOKEN_ENC[0]
    if not enc:
        return s[:6000]
    try:
        toks = enc.encode(s)
        return s if len(toks) <= max_tokens else enc.decode(toks[:max_tokens])
    except Exception:
        return s[:6000]


#: Caractères de contrôle C0 hors tabulation/saut de ligne/retour chariot. NUL (0x00)
#: est le seul que PostgreSQL REFUSE dans un champ `text` (« PostgreSQL text fields
#: cannot contain NUL (0x00) bytes ») ; les autres sont acceptés mais n'ont aucun sens
#: dans du texte extrait - ils viennent d'un PDF mal formé ou d'un décodage raté, et
#: polluent aussi bien les prompts LLM que l'affichage.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_db_text(s):
    """Retire les caractères de contrôle qui rendent un texte INSTOCKABLE en base.

    Bug corrigé : `pdftotext` renvoie parfois des octets NUL sur un PDF mal formé.
    L'INSERT du chunk lève alors psycopg.DataError, et comme
    `_insert_fulltext_chunks_ft` fait DELETE puis INSERT dans UNE transaction, tout
    est annulé : l'article n'obtient JAMAIS son texte intégral, avec pour seule trace
    un WARNING. Observé 3 fois en 45 min en production.

    Le nettoyage se fait ICI, à l'entrée, et pas à l'INSERT : un NUL casse aussi le
    découpage, le prompt PICO et l'appel d'embedding en aval.

    ATTENTION : `re.sub(r"\\s+", " ", …)`, appliqué juste avant dans les extracteurs,
    ne protège de RIEN - en Python `\\s` ne couvre pas `\\x00`. Vérifié.

    Pur : renvoie `s` inchangé si ce n'est pas une chaîne (None, bytes…)."""
    if not isinstance(s, str) or not s:
        return s
    return _CONTROL_CHARS_RE.sub("", s)


def _embed_one_call(client, batch: list) -> None:
    """Embède `batch` (liste de {id, content}) en UN appel et écrit les vecteurs,
    en mappant chaque vecteur par SON index de réponse (pas positionnel)."""
    resp = client.embeddings.create(
        model=_model("embedding"),
        input=[_truncate_to_tokens(r["content"]) for r in batch],
    )
    by_index = {d.index: d.embedding for d in resp.data}
    with engine.begin() as cu:
        for k, r in enumerate(batch):
            emb = by_index.get(k)
            if emb is None:
                continue
            vec = "[" + ",".join(str(x) for x in emb) + "]"
            cu.execute(
                text("UPDATE document_chunk SET embedding = CAST(:vec AS vector) WHERE id = :cid"),
                {"vec": vec, "cid": r["id"]},
            )


class EmbeddingStopped(Exception):
    """Une passe d'embedding arrêtée par un refus qui ne dit rien de ses morceaux : quota,
    panne, configuration (clé, droits, modèle), appel refusé ici (interrupteur, budget du
    jour). Rien n'est compté aux morceaux. Porte la cause et ce qui avait été fait avant :
    `embedded` morceaux écrits, `failed` morceaux refusés pour eux-mêmes, à compter."""

    def __init__(self, cause: BaseException, embedded: int, failed: list):
        super().__init__(str(cause))
        self.cause = cause
        self.embedded = embedded
        self.failed = failed


def _embed_chunks_resilient(client, rows: list, batch_size: int = 100) -> tuple[int, list]:
    """Embède rows=[{id, content}] par lots ; un lot refusé POUR SON CONTENU (un 400 : un
    morceau illisible) est repris morceau par morceau, pour ne pas bloquer les sains. Renvoie
    (nb_embeddés, [ids_en_échec]) ; les ids en échec sont à compter (`embedding_attempts`).

    Un refus qui ne dit rien des morceaux (`is_transient_llm_error` : quota, panne,
    configuration, appel refusé ici) lève `EmbeddingStopped` sans rien compter : il était
    repris morceau par morceau, cent et un appels pour cent morceaux, tous refusés de même et
    tous comptés, si bien que trois redémarrages pendant une panne sortaient de la file pour
    toujours chaque morceau en attente."""
    embedded, failed = 0, []
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i + batch_size]
        try:
            _embed_one_call(client, batch)
            embedded += len(batch)
        except Exception as e:
            if is_transient_llm_error(e):
                raise EmbeddingStopped(e, embedded, failed) from e
            for r in batch:  # lot empoisonné → on isole le fautif
                try:
                    _embed_one_call(client, [r])
                    embedded += 1
                except Exception as e2:
                    if is_transient_llm_error(e2):
                        raise EmbeddingStopped(e2, embedded, failed) from e2
                    failed.append(r["id"])
                    logger.warning(f"embed chunk {r['id']} échec définitif: {e2}")
    return embedded, failed


def _strategy_is_degraded(strategy: object, query: str | None = None) -> bool:
    """Vrai si une stratégie de recherche est un repli dégradé (échec LLM) :
    marquée degraded, ou dont la requête booléenne 'general' est vide / identique
    au texte brut / sans opérateur booléen - donc à régénérer."""
    if not isinstance(strategy, dict):
        return True
    if strategy.get("degraded"):
        return True
    general = (strategy.get("general") or "").strip()
    if not general:
        return True
    # Une vraie requête booléenne contient des opérateurs ou des guillemets.
    has_operators = any(op in general for op in (" AND ", " OR ", " NOT ", '"')) or "[" in general
    if not has_operators:
        return True
    # NB : on NE traite PLUS `general == query` comme dégradé. Si on atteint ici,
    # `general` contient des opérateurs booléens ; un utilisateur qui saisit un
    # booléen valide que le LLM préserve à l'identique produit légitimement
    # general == query - le marquer dégradé forçait une régénération inutile et
    # jetait les champs pubmed/synonyms fournis (une requête NL sans opérateur est
    # déjà captée par le garde `not has_operators` ci-dessus).
    return False


# Normalisation des types d'étude : le PICO LLM produit du texte libre (des
# centaines de variantes uniques). On regroupe en un jeu canonique fixe au moment
# de l'affichage (les valeurs brutes study_design / pico_json restent intactes).
# `d` = libellé brut en minuscules (cf. _study_design_distinct_cte). 1er match gagne.
# Les deux CASE ci-dessous sont GÉNÉRÉS depuis `api/study_design`, l'unique table du
# vocabulaire et de l'échelle GRADE. Ils étaient écrits à la main ici, et une seconde copie
# des mêmes règles vivait en Python dans `api/evidence.py` ; elles ont divergé, et
# l'interface affichait une distribution de niveaux que la notation des affirmations ne
# reproduisait pas. `tests/test_study_design.py` exécute le SQL généré et le Python sur les
# mêmes chaînes et exige qu'ils répondent pareil.
#
# Ce que la correction change, concrètement : une revue systématique n'est plus « Forte »
# par sa seule forme. Sur un corpus réel, 108 revues d'études observationnelles
# s'affichaient comme preuves fortes alors qu'il ne contenait que 2 essais randomisés.
from .study_design import design_case as _design_case, grade_case as _grade_case  # noqa: E402
from .study_design import (LEVEL_HIGH, LEVEL_LOW, LEVEL_MODERATE, LEVEL_VERY_LOW,  # noqa: E402
                           classify as _classify_design, grade_level as _grade_level)

_STUDY_DESIGN_CASE = _design_case("d")
_GRADE_LEVEL_CASE = _grade_case("d")

# Type d'article normalisé → UN vocabulaire contrôlé aligné sur ce que PubMed / Crossref /
# OpenAlex expriment (liste fusionnée validée). Le champ « Type » brut (source_type) est
# quasi toujours « article » (chaque fetcher jette le type natif de l'API) et study_design
# est du texte libre : ce CASE ramène les deux à une valeur unique et stable. `p` = signal
# brut en minuscules = COALESCE(publication_type, study_design, source_type). Le 1er match
# gagne, du plus spécifique au plus générique (non-randomisé avant randomisé, revue
# systématique avant revue simple, rapport de cas avant cohorte).
_PUB_TYPE_CASE = """CASE
        WHEN p = '' THEN 'Journal article'
        WHEN p LIKE '%systematic review%' OR p LIKE '%meta-analysis%' OR p LIKE '%meta analysis%' OR p LIKE '%umbrella review%' THEN 'Systematic review / Meta-analysis'
        WHEN p LIKE '%practice guideline%' OR p LIKE '%guideline%' OR p LIKE '%recommendation%' OR p LIKE '%consensus statement%' THEN 'Practice guideline'
        WHEN p LIKE '%non-random%' OR p LIKE '%non random%' OR p LIKE '%quasi-experimental%' OR p LIKE '%quasi experimental%' THEN 'Clinical trial (other)'
        WHEN p LIKE '%randomized controlled trial%' OR p LIKE '%randomised controlled trial%' OR p LIKE '%randomi%' OR p LIKE 'rct%' THEN 'Randomized controlled trial'
        WHEN p LIKE '%clinical trial%' OR p LIKE '%controlled trial%' OR p LIKE '%clinical_trial%' THEN 'Clinical trial (other)'
        WHEN p LIKE '%case report%' OR p LIKE '%case series%' OR p LIKE '%case-report%' THEN 'Case report / series'
        WHEN p LIKE '%cohort%' OR p LIKE '%case-control%' OR p LIKE '%case control%' OR p LIKE '%cross-sectional%' OR p LIKE '%cross sectional%' OR p LIKE '%observational%' OR p LIKE '%longitudinal%' OR p LIKE '%retrospective%' OR p LIKE '%prospective%' OR p LIKE '%registry%' OR p LIKE '%surveillance%' OR p LIKE '%ecological%' THEN 'Observational study'
        WHEN p LIKE '%editorial%' OR p LIKE '%letter%' OR p LIKE '%comment%' OR p LIKE '%opinion%' OR p LIKE '%correspondence%' THEN 'Editorial / Letter'
        WHEN p LIKE '%preprint%' OR p LIKE '%posted-content%' OR p LIKE '%posted content%' THEN 'Preprint'
        WHEN p LIKE '%conference%' OR p LIKE '%proceedings%' THEN 'Conference paper'
        WHEN p LIKE '%book%' OR p LIKE '%chapter%' OR p LIKE '%monograph%' OR p LIKE '%reference-entry%' THEN 'Book / Chapter'
        WHEN p LIKE '%dataset%' OR p LIKE '%data paper%' OR p LIKE '%data-set%' THEN 'Dataset / Other'
        WHEN p LIKE '%scoping review%' OR p LIKE '%narrative review%' OR p LIKE '%literature review%' OR p LIKE '%review%' THEN 'Review (narrative / scoping)'
        WHEN p LIKE '%journal%' OR p LIKE '%article%' THEN 'Journal article'
        ELSE 'Journal article'
      END"""

# ─────────────────────────────────────────────────────────────────────────────
# Pydantic models
# ─────────────────────────────────────────────────────────────────────────────
def _normalize_doi(doi: str | None) -> str | None:
    """Normalise un DOI en retirant les préfixes URL courants et la ponctuation finale.
    Exemples : 'https://doi.org/10.1016/...' → '10.1016/...'
               'http://dx.doi.org/10.1016/...' → '10.1016/...'
               '10.1371/journal.pone.0073200.' → '10.1371/journal.pone.0073200'
    Le point final vient d'une phrase recopiée (CORE en livre) : gardé, il faisait de
    l'article et de sa copie deux travaux de DOI différents.
    """
    if not doi:
        return doi
    doi = doi.strip()
    for prefix in ("https://doi.org/", "http://doi.org/",
                   "https://dx.doi.org/", "http://dx.doi.org/"):
        if doi.lower().startswith(prefix):
            doi = doi[len(prefix):]
            break
    return doi.rstrip(".,; ")


# ── Un travail, plusieurs DOI ────────────────────────────────────────────────
# Deux notices de même titre et de DOI différents sont deux travaux (dix éditions d'un
# « situation update », deux « Correction ») : la dédup ne les réunit plus. Mais sur la
# recherche HPAI du 12 octobre, la plupart des DOI différents d'un même titre n'étaient
# pas deux travaux : un préprint et sa version publiée, des versions (/v1, /v2), des
# figures déposées sur figshare sous le titre de l'article. Ils entraient chacun dans le
# corpus et l'extraction comptait la même étude deux fois. Ce qui suit dit quand deux DOI
# désignent le même travail ; deux DOI de revue de racines différentes restent deux.

#: Le DOI d'un serveur de préprints (bioRxiv et medRxiv sous la forme datée
#: « 10.1101/2020.03.05.20031773 » ou l'ancienne à six chiffres, et non « 10.1101/gr. » ou
#: « 10.1101/cshperspect. », qui sont des revues de Cold Spring Harbor). Un seul motif
#: pour l'exclusion des préprints (`search.preprint_sql`) et la dédup par travail, ici :
#: un DOI de préprint est une version d'un travail, que sa version publiée remplace.
PREPRINT_DOI_RE = (
    r"^10\.1101/(\d{4}\.\d{2}\.\d{2}\.\d+|\d{6}(v\d+)?$)"       # bioRxiv, medRxiv
    # Le préfixe que portent les DOI datés de bioRxiv et medRxiv en 2026 (vu sur HPAI_last :
    # « 10.64898/2026.08.06.26359901 », revue « medRxiv : the preprint server… »).
    r"|^10\.64898/\d{4}\.\d{2}\.\d{2}\.\d+"
    r"|^10\.21203/rs\."                                         # Research Square
    r"|^10\.2139/ssrn\."                                        # SSRN
    r"|^10\.20944/preprints"                                    # Preprints.org
    r"|^10\.48550/arxiv\."                                      # arXiv
    r"|^10\.3123[45]/osf\.io/|^10\.31219/osf\.io/"              # OSF, PsyArXiv, SocArXiv
    r"|^10\.26434/chemrxiv|^10\.36227/techrxiv|^10\.32942/"     # ChemRxiv, TechRxiv, EcoEvoRxiv
    r"|^10\.22541/au\.|^10\.2196/preprints\."                   # Authorea, JMIR Preprints
    r"|^10\.1590/scielopreprints\."                             # SciELO Preprints
)

#: Les dépôts de données : figures, tableaux et jeux de données déposés sous le titre de
#: l'article (figshare en dépose une par figure). Jamais un travail à part de l'article.
DATA_DOI_PREFIXES = (
    "10.6084/",     # figshare
    "10.25387/",    # figshare (revues de la GSA)
    "10.32920/",    # figshare (institutionnel)
    "10.5281/",     # Zenodo
    "10.5061/",     # Dryad
    "10.17632/",    # Mendeley Data
    "10.7910/",     # Harvard Dataverse
    "10.3886/",     # ICPSR
    "10.15482/",    # USDA Ag Data Commons
    # The copies universities and publishers deposit of their articles, under the article's own
    # title (audit of 26 December 2026: seven of a review's 40 same-title groups).
    "10.25384/",    # figshare (SAGE)
    "10.25405/",    # figshare (Newcastle University)
    "10.48350/",    # BORIS (University of Bern)
    "10.5167/",     # ZORA (University of Zurich)
    "10.24451/",    # ARBOR (Bern University of Applied Sciences)
    "10.17615/",    # Carolina Digital Repository (UNC)
)


def doi_work_key(doi: str | None) -> str | None:
    """Le DOI d'un TRAVAIL : normalisé, en minuscules, sans suffixe de version.

    '10.21203/rs.2.14161/v2' et '/v1' → '10.21203/rs.2.14161' ; '...figshare.1528105.v1'
    → '...figshare.1528105' ; les revues F1000 (10.12688) numérotent leurs versions en
    '.1', '.2'. Un suffixe numérique sans « v » n'est PAS une version ailleurs : deux
    éditions '…upd.1' et '…upd.2' restent deux travaux."""
    d = _normalize_doi(doi)
    if not d:
        return None
    d = d.strip().lower()
    # Une version tient en un ou deux chiffres, et « /vN » est un segment à part, après un
    # autre : chez MDPI, « 10.3390/v18040482 » est un article de Viruses, pas une version
    # (le motif sans ces deux bornes ramenait tous les articles de Viruses à « 10.3390 »).
    if d.count("/") >= 2:
        d = re.sub(r"/v\d{1,2}$", "", d)
    d = re.sub(r"\.v\d{1,2}$", "", d)
    if d.startswith("10.12688/"):
        d = re.sub(r"\.\d+$", "", d)
    return d or None


def doi_kind(doi: str | None) -> str | None:
    """« journal », « preprint » ou « data » ; None sans DOI."""
    d = doi_work_key(doi)
    if not d:
        return None
    if d.startswith(DATA_DOI_PREFIXES):
        return "data"
    if re.match(PREPRINT_DOI_RE, d):
        return "preprint"
    return "journal"


def same_work_doi_match(doi: str | None, candidates) -> int | None:
    """L'id, parmi `candidates` ([(id, doi)] de même titre long), de la notice qui porte
    le même travail que `doi`, ou None.

    Même DOI de travail (ponctuation, casse, version) : la même notice. Un préprint ou un
    dépôt de données rejoint la version publiée quand le titre n'en a qu'UNE. Un DOI de
    revue n'est jamais replié sur un préprint : il garde sa notice, et la dédup du
    scénario garde la version publiée (`same_work_survivors`)."""
    key = doi_work_key(doi)
    if not key:
        return None
    rows = [(cid, doi_work_key(cdoi)) for cid, cdoi in candidates]
    for cid, ckey in rows:
        if ckey == key:
            return cid
    if doi_kind(key) == "journal":
        return None
    journals: dict[str, int] = {}
    for cid, ckey in sorted(rows):
        if ckey and doi_kind(ckey) == "journal":
            journals.setdefault(ckey, cid)
    return next(iter(journals.values())) if len(journals) == 1 else None


_KIND_RANK = {"journal": 0, "preprint": 1, "data": 2, None: 3}


def _external_key(external_id: str | None) -> str | None:
    """L'external_id sans préfixe pmid/pmcid, en minuscules (la clé de la dédup SQL)."""
    if not external_id:
        return None
    k = re.sub(r"^(pmid|pmcid):", "", external_id, flags=re.I).strip().lower()
    return k or None


def title_key(title: str | None, title_norm: str | None = None) -> str:
    """The title two records of one work share. `title_norm` keeps a-z and 0-9 alone, so a title
    in Cyrillic, Chinese or Arabic was empty (or "3", or "a") and its copies were never joined:
    such a title keeps its own letters. A Latin title keeps its stored form. PURE."""
    t = (title or "").lower()
    if any(c.isalpha() and not unicodedata.name(c, "").startswith(("LATIN", "GREEK", "MICRO")) for c in t):
        return re.sub(r"[\W_]+", " ", t).strip()
    return title_norm if title_norm is not None else _normalize_title(title)


def same_work_survivors(records) -> dict[int, int]:
    """{id: id du survivant} pour chaque notice qui double une autre notice du lot.

    `records` : des dict id, doi, title_norm, external_id (les liens d'un scénario). Une
    clé par notice, comme la dédup SQL d'avant (DOI › DOI du même titre long › external_id
    › titre long › id), mais le DOI y est celui du TRAVAIL :
      - même DOI de travail : ponctuation, casse, préfixe d'URL, version ;
      - sous un même titre long (20 caractères normalisés au moins), les préprints et les
        dépôts de données rejoignent la version publiée quand il n'y en a qu'une, et se
        rejoignent entre eux quand il n'y en a aucune ;
      - une notice sans DOI rejoint le travail de même titre long quand il n'y en a qu'un ;
      - two records without a DOI join when they share their title, however short, and their
        whole abstract (`abstract_key`, optional): "Emicizumab" from two sources.
    Deux DOI de revue de racines différentes restent deux travaux, même titre ou non.
    Le survivant est la version publiée, puis le préprint, puis le dépôt, puis la notice
    sans DOI ; à rang égal le plus petit id, la règle de `scripts/_softdedup.py`."""
    from collections import defaultdict

    recs = [r for r in records if r.get("id") is not None]
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    wk = {r["id"]: doi_work_key(r.get("doi")) for r in recs}
    by_title: dict[str, set[str]] = defaultdict(set)
    for r in recs:
        tn = r.get("title_norm") or ""
        if wk[r["id"]]:
            find("w:" + wk[r["id"]])
            if len(tn) >= 20:
                by_title[tn].add(wk[r["id"]])
    for keys in by_title.values():
        journals = sorted(k for k in keys if doi_kind(k) == "journal")
        others = sorted(k for k in keys if doi_kind(k) != "journal")
        anchor = journals[0] if len(journals) == 1 else (others[0] if not journals and others else None)
        if anchor:
            for k in others:
                union("w:" + anchor, "w:" + k)

    def key(r: dict) -> str:
        if wk[r["id"]]:
            return find("w:" + wk[r["id"]])
        tn = r.get("title_norm") or ""
        if len(tn) >= 20:
            roots = {find("w:" + k) for k in by_title.get(tn, ())}
            if len(roots) == 1:
                return next(iter(roots))
        ext = _external_key(r.get("external_id"))
        same = f"ta:{r['abstract_key']}:{tn}" if tn and r.get("abstract_key") else None
        if ext and same:
            union("ext:" + ext, same)
        if ext or same:
            return "ext:" + ext if ext else str(same)
        return "tn:" + tn if len(tn) >= 20 else f"id:{r['id']}"

    groups: dict[str, list[dict]] = defaultdict(list)
    keys = [(key(r), r) for r in recs]
    for k, r in keys:
        # Read once every union is made: a later record can join two keys already given.
        groups[find(k) if k.startswith(("ext:", "ta:")) else k].append(r)
    out: dict[int, int] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        keep = min(members, key=lambda r: (_KIND_RANK[doi_kind(wk[r["id"]])], r["id"]))["id"]
        out.update({r["id"]: keep for r in members if r["id"] != keep})
    return out


def _normalize_title(title: str | None) -> str:
    """Forme canonique d'un titre pour la déduplication inter-sources (minuscules,
    ponctuation → espace, espaces compactés). Le MÊME calcul est reproduit en SQL pour
    le backfill : btrim(regexp_replace(lower(title), '[^a-z0-9]+', ' ', 'g'))."""
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


# Hiérarchie des devis d'étude (evidence pyramid) → score 0–1, pour les études PRIMAIRES.
# Une synthèse (revue systématique, méta-analyse) n'est plus classée par sa forme : son
# palier vient de son niveau GRADE (`_SYNTHESIS_TIERS`, cf. `_design_tier_score`). Toute
# « systematic » valait 0.92, au sommet de la pyramide, quoi qu'elle synthétise, alors que
# le profil de preuve la range en certitude faible tant qu'elle ne dit pas synthétiser des
# essais (audit A5-14).
_STUDY_DESIGN_TIERS = (
    # ⚠ « non-randomi… » AVANT « randomi… » : "non-randomized" CONTIENT "randomized",
    # donc sans ce garde-fou un essai NON randomisé serait surclassé au rang d'ECR.
    # Quasi-expérimental → certitude intermédiaire, cohérent avec _GRADE_LEVEL_CASE
    # qui les classe « Modérée » (au-dessus de l'observationnel, sous l'ECR).
    (("non-randomized", "non-randomised", "non randomi", "quasi-experimental",
      "quasi experimental", "interrupted time series", "controlled before"), 0.68),
    (("randomized", "randomised", "rct", "essai randomisé"), 0.85),
    (("cohort", "cohorte", "longitudinal"), 0.62),
    (("case-control", "cas-témoins", "case control"), 0.52),
    (("cross-sectional", "transversale", "survey", "observational"), 0.42),
    (("case series", "case report", "cas clinique", "série de cas"), 0.28),
    (("editorial", "commentary", "opinion", "letter", "éditorial"), 0.18),
)
_BIAS_RISK_FACTOR = {"low": 1.0, "faible": 1.0, "moderate": 0.85, "modéré": 0.85,
                     "unclear": 0.75, "incertain": 0.75, "high": 0.55, "élevé": 0.55}


def _coerce_int(value: Any) -> int | None:
    """Convertit prudemment une valeur (str/float/None) en int positif, sinon None.

    Below the study card's ceiling (`pico_map.MAX_SAMPLE`): a size above it is a misreading,
    and the INTEGER column it is written to refused it, which failed the whole batch of the
    quality recompute (9 December 2026: "integer out of range" after id 16392)."""
    if value is None:
        return None
    try:
        n = int(float(str(value).replace(",", "").strip()))
        return n if 0 < n < MAX_SAMPLE else None
    except (ValueError, TypeError, OverflowError):
        return None


def _llm_lang_directive(lang: str | None) -> str:
    """Output-language instruction appended to LLM system prompts.
    Defaults to French (the app's default) so existing behaviour is unchanged
    when no language is supplied."""
    # Defensive: only a real string carries a language. Anything else - None, or a
    # FastAPI Query/Depends object leaked by an internal *direct* call to an endpoint
    # whose param defaults to Query(...) - falls back to the French default instead of
    # crashing on `.strip()` ("'Query' object has no attribute 'strip'").
    if not isinstance(lang, str):
        lang = None
    if (lang or "fr").strip().lower().startswith("en"):
        return ("\n\nRESPOND ENTIRELY IN ENGLISH. Every sentence, heading, bullet, "
                "and JSON string value you produce must be written in English, even if "
                "the source articles or the instructions above are in French.")
    return ("\n\nRéponds intégralement en FRANÇAIS. Toutes les phrases, titres, puces "
            "et valeurs de chaîne JSON que tu produis doivent être en français.")


#: Le palier d'une SYNTHÈSE, par le niveau GRADE qu'elle hérite de ce qu'elle synthétise
#: (`study_design.grade_level`) : une synthèse d'essais garde le sommet ; une synthèse
#: d'études observationnelles, ou qui ne dit pas ce qu'elle synthétise, vaut le meilleur
#: palier de ce niveau (la cohorte), et non plus celui d'une méta-analyse d'essais.
_SYNTHESIS_TIERS = {LEVEL_HIGH: 1.00, LEVEL_MODERATE: 0.68, LEVEL_LOW: 0.62, LEVEL_VERY_LOW: 0.28}


def _raw_design_for_quality() -> str:
    """Le devis que le recalcul lit, en SQL : le devis brut de toute l'application
    (`raw_design_sql`, le type de publication curé d'abord), puis la colonne et le type de
    l'extraction de métadonnées, qu'un ancien palier a pu lire."""
    from .study_design import raw_design_sql
    return (f"lower(coalesce({raw_design_sql('literature_document')}, '') || ' ' || "
            "coalesce(literature_document.study_design, '') || ' ' || "
            "coalesce(literature_document.metadata_json->>'study_type', ''))")

#: Les mots des deux paliers de FORME qu'A5-14 a retirés (méta-analyse 1.00, revue
#: systématique 0.92). Un devis qui les portait a pu changer de palier sans se lire comme
#: une synthèse : « systematic literature review » valait 0.92 par le seul mot
#: « systematic », et `classify` la range en revue narrative, sans palier (plafonnée à
#: 0.55). Le recalcul ciblé (`designs=synthesis`) les relit donc avec les synthèses.
_FORMER_SYNTHESIS_TIER_WORDS = ("meta-analysis", "méta-analyse", "metaanalysis",
                                "systematic review", "revue systématique", "systematic")


def _design_tier_score(study_design: str | None) -> float | None:
    """Score 0–1 du devis d'étude d'après la pyramide des preuves, ou None si inconnu.

    Une synthèse prend le palier de son niveau GRADE (`_SYNTHESIS_TIERS`) : le même
    classement que le profil de preuve et la notation des affirmations, et non la seule
    forme du mot « systematic » (audit A5-14)."""
    if not study_design:
        return None
    if _classify_design(study_design) == "synthesis":
        return _SYNTHESIS_TIERS.get(_grade_level(study_design), _SYNTHESIS_TIERS[LEVEL_LOW])
    s = study_design.strip().lower()
    for keywords, score in _STUDY_DESIGN_TIERS:
        if any(k in s for k in keywords):
            return score
    return None


def _compute_quality_score(
    study_design: str | None = None,
    year: int | None = None,
    sample_size: int | None = None,
    citation_count: int | None = None,
    open_access: bool | None = None,
    bias_risk: str | None = None,
) -> float | None:
    """
    Score de qualité méthodologique déterministe et reproductible, dans [0, 1].

    Combinaison pondérée de signaux objectifs (aucun appel LLM) :
      - devis d'étude (pyramide des preuves) - poids 0.50
      - taille d'échantillon (log) - poids 0.18
      - citations (log) - poids 0.12
      - récence - poids 0.12
      - accès ouvert - poids 0.08
    Le score du devis est en outre modulé par le risque de biais s'il est connu.

    Renvoie None si AUCUN signal n'est disponible (on ne fabrique pas une note).
    Les poids sont renormalisés sur les seuls signaux présents, afin qu'un article
    bien documenté et un article peu documenté restent comparables.
    """
    import math
    from datetime import datetime, timezone

    components: list[tuple[float, float]] = []  # (sous-score 0–1, poids)

    design = _design_tier_score(study_design)
    if design is not None:
        if bias_risk:
            design *= _BIAS_RISK_FACTOR.get(str(bias_risk).strip().lower(), 1.0)
        components.append((min(1.0, design), 0.50))

    if sample_size and sample_size > 0:
        # 10 → 0.25, 1k → ~0.6, 100k → 1.0
        components.append((min(1.0, math.log10(sample_size) / 5.0), 0.18))

    if citation_count is not None and citation_count >= 0:
        # 0 → 0, ~30 → 0.5, 1000 → 1.0
        components.append((min(1.0, math.log10(citation_count + 1) / 3.0), 0.12))

    if year and year > 1950:
        current = datetime.now(timezone.utc).year
        age = max(0, current - int(year))
        # ≤2 ans → 1.0, dégrade linéairement, 0 au-delà de 25 ans
        components.append((max(0.0, min(1.0, (25 - age) / 23.0)), 0.12))

    if open_access is not None:
        components.append((1.0 if open_access else 0.0, 0.08))

    if not components:
        return None
    total_weight = sum(w for _, w in components)
    score = sum(sub * w for sub, w in components) / total_weight
    score = max(0.0, min(1.0, score))
    # Sans devis d'étude connu, on ne peut pas affirmer une qualité « Forte » :
    # on plafonne à 0.55 (au mieux « Modérée ») pour qu'un article récent mais
    # non caractérisé ne soit jamais classé au sommet de la pyramide des preuves.
    if design is None:
        score = min(score, 0.55)
    return round(score, 4)


#: L'écriture d'une extraction de métadonnées, commune aux deux chemins qui en font une
#: (l'étape du pipeline et le lot `/metadata/extract`). `COALESCE` : une valeur que
#: l'extraction n'a pas trouvée ne doit pas effacer celle que la ligne portait.
METADATA_UPDATE_SQL = """
    UPDATE literature_document
    SET metadata_json = CAST(:meta AS jsonb),
        study_design = COALESCE(:study_design, study_design),
        sample_size = COALESCE(:sample_size, sample_size),
        quality_score = COALESCE(:quality_score, quality_score)
    WHERE id = :article_id
"""


def _metadata_update_params(article_id: int, metadata: dict, row: Any) -> dict:
    """Les paramètres de `METADATA_UPDATE_SQL` pour une extraction de métadonnées.

    Une extraction ne remplit pas seulement `metadata_json` : le devis et l'effectif
    qu'elle a trouvés passent dans leurs colonnes, et le score de qualité déterministe
    se calcule dessus. Le lot `/metadata/extract` n'écrivait que le JSON ; sur le
    scénario HPAI_last, 861 des 1 000 articles pertinents gardaient ainsi le 0.0 par
    défaut de la colonne, le brief annonçait « score de qualité moyen 0.08 » et le
    regroupement des paramètres pondérait ces articles non notés à 1.0, au-dessus de
    tout article noté. Une fonction, deux appelants : ils ne peuvent plus diverger.

    `row` porte ce que la ligne savait déjà (year, citation_count, open_access,
    study_design, sample_size) ; une clé absente vaut None."""
    _get = row.get if hasattr(row, "get") else (lambda k: None)
    study_design = metadata.get("study_type") or _get("study_design")
    sample_size = _coerce_int(metadata.get("sample_size")) or _get("sample_size")
    quality_score = _compute_quality_score(
        study_design=study_design,
        year=_get("year"),
        sample_size=sample_size,
        citation_count=_get("citation_count"),
        open_access=_get("open_access"),
        bias_risk=metadata.get("bias_risk"),
    )
    return {"meta": json.dumps(metadata), "study_design": study_design,
            "sample_size": sample_size, "quality_score": quality_score,
            "article_id": article_id}


#: The columns the reading card feeds (`pico_json`, its `study_card` since version 2), and
#: the quality score it allows. `COALESCE`: what the card does not say leaves the row as it was.
READING_CARD_COLUMNS_SQL = """
    UPDATE literature_document
    SET study_design = COALESCE(:study_design, study_design),
        sample_size = COALESCE(:sample_size, sample_size),
        quality_score = COALESCE(:quality_score, quality_score)
    WHERE id = :article_id
"""

#: What `reading_card_params` reads of a row, for the writers that fetch it themselves.
READING_CARD_ROW_SQL = """
    SELECT id, publication_type, study_design, sample_size, year, citation_count, open_access,
           pico_json, metadata_json
    FROM literature_document WHERE id = ANY(:ids)
"""


def _json_dict(value: Any) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def reading_card_params(article_id: int, row: Any) -> dict:
    """The parameters of `READING_CARD_COLUMNS_SQL` for an article whose reading card is
    written. PURE.

    The reading card (the PICO and its study card) now says what the metadata pass used to
    ask in a call of its own: the design, the size, the risk of bias. The score is computed
    on it, by the same rule as before (`_compute_quality_score`):

    - the design is the raw design of the whole application (`study_design.raw_design`): the
      type of publication an indexer curated first, then the PICO's, then the column's (or
      the metadata's, for an article read before);
    - the size is the card's, unless it counts studies (a review: 25 studies are not 25
      participants), then the row's, then the metadata's;
    - the risk of bias is the card's, then the metadata's.

    `row` carries publication_type, study_design, sample_size, year, citation_count,
    open_access, pico_json and metadata_json; a missing key reads as None."""
    from .study_design import raw_design
    _get = row.get if hasattr(row, "get") else (lambda k: None)
    pico = _json_dict(_get("pico_json"))
    meta = _json_dict(_get("metadata_json"))
    card = pico.get("study_card") if isinstance(pico.get("study_card"), dict) else {}
    design = raw_design(_get("publication_type"), pico.get("study_design"),
                        _get("study_design") or meta.get("study_type")) or None
    card_size = _coerce_int(card.get("sample_size")) if card.get("sample_unit") != "studies" else None
    sample_size = card_size or _coerce_int(_get("sample_size")) or _coerce_int(meta.get("sample_size"))
    bias_risk = card.get("bias_risk") or meta.get("bias_risk")
    quality_score = _compute_quality_score(
        study_design=design,
        year=_get("year"),
        sample_size=sample_size,
        citation_count=_get("citation_count"),
        open_access=_get("open_access"),
        bias_risk=bias_risk,
    )
    return {"study_design": design, "sample_size": card_size,
            "quality_score": quality_score, "article_id": int(article_id)}


def refresh_reading_card_columns(conn, article_ids) -> int:
    """The columns and the quality score of these articles, recomputed from their reading
    card, in the caller's transaction. Rend le nombre d'articles relus."""
    ids = sorted({int(i) for i in article_ids})
    if not ids:
        return 0
    rows = conn.execute(text(READING_CARD_ROW_SQL), {"ids": ids}).mappings().all()
    batch = [reading_card_params(r["id"], r) for r in rows]
    if batch:
        conn.execute(text(READING_CARD_COLUMNS_SQL), batch)
    return len(batch)


class DocumentIn(BaseModel):
    source: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    abstract: str | None = None
    year: int | None = None
    url: str | None = None
    external_id: str | None = None
    project_context: str | None = None
    source_type: str | None = None
    disease_or_condition: str | None = None
    scenario_type: str | None = None
    geographic_scope: str | None = None
    evidence_category: str | None = None
    # Champs bibliographiques enrichis
    doi: str | None = None
    pmid: str | None = None
    authors: str | None = None
    journal: str | None = None
    open_access: bool | None = None

    @field_validator("doi", mode="before")
    @classmethod
    def _clean_doi(cls, v: str | None) -> str | None:
        return _normalize_doi(v)

class ChunkIn(BaseModel):
    document_id: int = Field(..., ge=1)
    chunk_index: int = Field(..., ge=0)
    content: str = Field(..., min_length=1)
    chunk_type: str | None = None
    section_label: str | None = None
    char_start: int | None = Field(None, ge=0)
    char_end: int | None = Field(None, ge=0)
    token_count: int | None = Field(None, ge=0)
    chunk_weight: float | None = Field(None, ge=0)
    metadata_json: dict[str, Any] | None = None

# ─────────────────────────────────────────────────────────────────────────────
# Write endpoints (protected)
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/study-design-vocabulary")
def get_study_design_vocabulary(lang: str = "fr") -> dict[str, Any]:
    """Which study design maps to which level of evidence, and why.

    The question a reader of the two distribution charts has to be able to answer, and
    could not: the mapping lived in a SQL CASE nobody outside the repository reads. This
    serves the SAME table the charts and the claim grading are computed from, so the
    explanation cannot drift from the behaviour it explains.

    Each row names its MeSH provenance. `note` says plainly that this is the ceiling a
    design allows and not a completed GRADE assessment, because the five domains GRADE
    weighs cannot be read off a design label."""
    from .study_design import LEVEL_ORDER, grade_note, level_label, vocabulary

    return {"levels": [{"value": lv, "label": level_label(lv, lang)} for lv in LEVEL_ORDER],
            "note": grade_note(lang),
            "sources": [
                "NLM MeSH Publication Types, tree V03 Study Characteristics",
                "NLM MeSH Epidemiologic Study Characteristics, tree E05.318",
                "GRADE: randomised trials start at high certainty, observational studies at low",
            ],
            "groups": vocabulary(lang)}


@app.post("/documents")
def create_document(
    doc: DocumentIn, _: None = Depends(require_api_key)
) -> dict[str, Any]:
    sql = text("""
        INSERT INTO literature_document (
            source, title, abstract, year, url, external_id,
            project_context, source_type, disease_or_condition,
            scenario_type, geographic_scope, evidence_category,
            doi, pmid, authors, journal, open_access
        )
        VALUES (
            :source, :title, :abstract, :year, :url, :external_id,
            :project_context, :source_type, :disease_or_condition,
            :scenario_type, :geographic_scope, :evidence_category,
            :doi, :pmid, :authors, :journal, :open_access
        )
        ON CONFLICT DO NOTHING
        RETURNING id
    """)
    params = doc.model_dump()
    with engine.begin() as conn:
        new_id = conn.execute(sql, params).scalar()
        deduplicated = False
        if new_id is None:
            # A unique index refused the row: the DOI (uq_literature_document_doi) or the same
            # notice of the same source in the same project (uq_litdoc_ctx_external_source,
            # api/schema_boot.py). `ON CONFLICT (doi)` named the first only, so the second
            # raised a 500. Return the row that holds the key, never a marked duplicate.
            new_id = conn.execute(text("""
                SELECT id FROM literature_document
                WHERE (CAST(:doi AS text) IS NOT NULL AND doi = :doi)
                   OR (NULLIF(CAST(:external_id AS text), '') IS NOT NULL
                       AND external_id = :external_id AND source = :source
                       AND project_context = :project_context
                       AND (is_duplicate IS NULL OR is_duplicate = FALSE))
                ORDER BY (doi = :doi) IS TRUE DESC, id LIMIT 1
            """), params).scalar()
            deduplicated = True
    return {"id": new_id, "deduplicated": deduplicated}

@app.post("/chunks")
def create_chunk(
    chunk: ChunkIn, _: None = Depends(require_api_key)
) -> dict[str, Any]:
    sql = text("""
        INSERT INTO document_chunk (
            document_id, chunk_index, content, chunk_type, section_label,
            char_start, char_end, token_count, chunk_weight, metadata_json
        )
        VALUES (
            :document_id, :chunk_index, :content, :chunk_type, :section_label,
            :char_start, :char_end, :token_count, :chunk_weight,
            CAST(:metadata_json AS jsonb)
        )
        RETURNING id
    """)
    payload = chunk.model_dump()
    # Serialize metadata_json to a JSON string for the CAST(:x AS jsonb) binding
    meta = payload.get("metadata_json")
    if meta is None or meta == {}:
        payload["metadata_json"] = "{}"
    elif isinstance(meta, dict):
        payload["metadata_json"] = json.dumps(meta)
    # else already a string : leave as-is

    with engine.begin() as conn:
        new_id = conn.execute(sql, payload).scalar_one()
    return {"id": new_id}


# ─────────────────────────────────────────────────────────────────────────────
# What a user key may read of one library document
# ─────────────────────────────────────────────────────────────────────────────
#: The one chunk of a document that is no more than its record: its title and abstract.
RECORD_CHUNK_TYPES = ("title_abstract",)


def document_reading_scope(request: Request | None, conn, document_id: int) -> str:
    """How much of library document `document_id` this caller may read: "all", "record" or
    "none". PURE but for one query.

    The library is shared: a record that one review's search brought in is the same row for
    every review, and its title and abstract are public bibliographic data. Its full text is
    not always: a reviewer may upload a PDF or a manuscript into their own review, and the text
    is stored as chunks of that same row. So the master key reads everything, and a user key
    reads everything of a document linked to a review it may see (`visible_scenarios_sql`); of
    any other document it reads the record only (`RECORD_CHUNK_TYPES`), and nothing at all of a
    record that entered through an upload (`source = 'upload'`), which is someone's own."""
    caller = caller_of(request)
    if caller.kind != "user":
        return "all"
    cond, params = visible_scenarios_sql(caller, scenario_id="a.scenario_id", param="reader_uid")
    linked = conn.execute(text(
        f"SELECT EXISTS (SELECT 1 FROM article_scenarios a WHERE a.document_id = :document_id AND {cond})"),
        {"document_id": document_id, **params}).scalar()
    if linked:
        return "all"
    source = conn.execute(text("SELECT source FROM literature_document WHERE id = :document_id"),
                          {"document_id": document_id}).scalar()
    return "none" if source == "upload" else "record"


def _chunks_sql(columns: str, scope: str) -> Any:
    """The chunks of one document that `scope` lets the caller read, in their order."""
    only_record = ("AND chunk_type IN (" + ", ".join(f"'{t}'" for t in RECORD_CHUNK_TYPES) + ")"
                   if scope == "record" else "")
    return text(f"""
        SELECT {columns}
        FROM document_chunk
        WHERE document_id = :document_id {only_record}
        ORDER BY chunk_index ASC
    """)


# ─────────────────────────────────────────────────────────────────────────────
# Document detail
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/documents/{document_id}")
def get_document_detail(document_id: int, request: Request = None) -> dict[str, Any]:
    # Détail enrichi ET recentré « santé publique » : on ajoute les champs
    # bibliographiques utiles (auteurs / revue / DOI / pays) et on NORMALISE les deux
    # axes de type à un vocabulaire contrôlé - `study_design` via _STUDY_DESIGN_CASE,
    # `article_type` via _PUB_TYPE_CASE - au lieu du texte libre. `d`/`p` = signaux
    # bruts en minuscules attendus par ces CASE. (source_type/scenario_type restent
    # disponibles mais le front ne montre plus le scénario ni les ids internes.)
    sql_doc = text(f"""
        WITH _doc AS (
            SELECT ld.id, ld.source, ld.title, ld.abstract, ld.year, ld.url, ld.external_id,
                   ld.project_context, ld.source_type, ld.disease_or_condition,
                   ld.scenario_type, ld.geographic_scope, ld.evidence_category,
                   ld.authors, ld.journal, ld.doi, ld.country,
                   lower(coalesce(nullif(trim(ld.study_design), ''), '')) AS d,
                   lower(coalesce(nullif(trim(ld.publication_type), ''),
                                  nullif(trim(ld.study_design), ''),
                                  ld.source_type, '')) AS p
            FROM literature_document ld
            WHERE ld.id = :document_id
            LIMIT 1
        )
        SELECT id, source, title, abstract, year, url, external_id,
               project_context, source_type, disease_or_condition,
               scenario_type, geographic_scope, evidence_category,
               authors, journal, doi, country,
               ({_STUDY_DESIGN_CASE}) AS study_design,
               ({_PUB_TYPE_CASE}) AS article_type
        FROM _doc
    """)
    with engine.connect() as conn:
        scope = document_reading_scope(request, conn, document_id)
        doc = conn.execute(sql_doc, {"document_id": document_id}).mappings().first() if scope != "none" else None
        if not doc:
            raise HTTPException(status_code=404, detail=say("Document not found", "Document introuvable"))
        chunks = conn.execute(_chunks_sql(
            "id, document_id, chunk_index, content, chunk_type, section_label, char_start, char_end, "
            "token_count, chunk_weight, metadata_json", scope), {"document_id": document_id}).mappings().all()
    return {
        "document": dict(doc),
        "chunks": [dict(c) for c in chunks],
    }

# ─────────────────────────────────────────────────────────────────────────────
# GESICA Evidence Signals Extraction Engine
# ─────────────────────────────────────────────────────────────────────────────
def _extract_gesica_evidence(
    title: str | None, abstract: str | None, chunks: list[dict[str, Any]]
) -> dict[str, Any]:
    text_blob = " ".join([
        title or "",
        abstract or "",
        " ".join([c.get("content", "") for c in chunks]),
    ]).lower()

    demand_patterns = [
        "call volume", "demand forecasting", "arrival rate", "forecast",
        "predict", "ambulance demand", "ems demand", "workload", "hourly",
        "daily", "temporal", "timeseries", "time series", "xgboost", "lstm",
        "prophet", "random forest", "neural network", "regression", "mae", "mape", "rmse",
    ]
    resource_patterns = [
        "ambulance", "dispatch", "allocation", "fleet", "staffing",
        "crew", "response time", "location", "coverage", "optimization",
        "heuristics", "genetic algorithm", "simulation", "queuing", "chuv", "hug",
    ]
    crisis_patterns = [
        "disaster", "mass casualty", "mci", "crisis", "sanitarian",
        "epidemic", "pandemic", "influenza", "heatwave", "canicule",
        "flood", "evacuation", "surge", "capacity", "coordination",
    ]
    intervention_patterns = [
        "triage", "priority", "protocol", "diversion", "routing",
        "transfer", "telemedicine", "dispatch policy", "resource allocation",
    ]
    geography_patterns = [
        "geneva", "geneve", "vaud", "lausanne", "neuchatel", "france",
        "switzerland", "suisse", "cross-border", "transfrontalier", "rhone", "alps",
    ]

    setting_patterns = {
        "dispatch_center": ["dispatch", "regulation", "centre 15", "144", "call center"],
        "pre_hospital": ["ambulance", "smur", "paramedic", "ems", "pre-hospital", "rescue"],
        "hospital_er": ["emergency department", "er", "urgences", "hospital", "icu", "bed"],
    }
    scenario_rules = {
        "epidemic-surge": ["pandemic", "epidemic", "influenza", "covid", "outbreak", "virus"],
        "extreme-weather": ["heatwave", "canicule", "cold", "winter", "flood", "storm", "weather"],
        "mass-casualty": ["mci", "mass casualty", "terrorist", "accident", "explosion", "disaster"],
        "daily-operations": ["daily", "routine", "hourly", "weekday", "seasonal", "demand"],
    }

    metrics_patterns = [
        "auc", "auroc", "accuracy", "sensitivity", "specificity",
        "f1-score", "precision", "recall", "rmse", "mae", "mape",
    ]
    uncertainty_patterns = [
        "confidence interval", "uncertainty", "calibration",
        "probabilistic", "bayesian", "ensemble",
    ]

    def matched(patterns: list[str]) -> list[str]:
        return sorted({p for p in patterns if p in text_blob})

    horizon_matches = re.findall(
        r"\b(\d+\s*(?:hour|hours|day|days|week|weeks|month|months|year|years))\b",
        text_blob,
    )
    horizon_match_single = re.search(
        r"(\d+)\s*(hour|hours|day|days|week|weeks|month|months|year|years)",
        text_blob,
    )

    detected_settings = [
        s for s, keys in setting_patterns.items() if any(k in text_blob for k in keys)
    ]
    detected_scenarios = [
        s for s, keys in scenario_rules.items() if any(k in text_blob for k in keys)
    ]

    evidence_strength = "weak"
    if matched(metrics_patterns):
        evidence_strength = "moderate"
    if matched(metrics_patterns) and matched(uncertainty_patterns):
        evidence_strength = "strong"

    return {
        "demand_signals": matched(demand_patterns),
        "resource_types": matched(resource_patterns),
        "intervention_types": matched(intervention_patterns),
        "operational_settings": detected_settings,
        "scenario_tags": detected_scenarios,
        "forecast_horizon": horizon_match_single.group(0) if horizon_match_single else None,
        "forecast_horizons": horizon_matches[:10],
        "cross_border": any(x in text_blob for x in geography_patterns),
        "cross_border_signals": matched(geography_patterns),
        "crisis_signals": matched(crisis_patterns),
        "evidence_strength": evidence_strength,
        "uncertainty_handling": matched(uncertainty_patterns),
        "reported_metrics": matched(metrics_patterns),
        "is_ems_or_crisis_relevant": bool(
            matched(demand_patterns) or matched(resource_patterns) or matched(crisis_patterns)
        ),
    }

@app.get("/evidence-summary/{document_id}")
def get_evidence_summary(document_id: int, request: Request = None) -> dict[str, Any]:
    sql_doc = text("""
        SELECT
            id, source, title, abstract, year, url, external_id,
            project_context, source_type, disease_or_condition,
            scenario_type, geographic_scope, evidence_category
        FROM literature_document
        WHERE id = :document_id
        LIMIT 1
    """)
    with engine.connect() as conn:
        scope = document_reading_scope(request, conn, document_id)
        doc_row = conn.execute(sql_doc, {"document_id": document_id}).mappings().first() if scope != "none" else None
        if not doc_row:
            raise HTTPException(status_code=404, detail=say("Document not found", "Document introuvable"))
        chunk_rows = conn.execute(_chunks_sql("id, document_id, chunk_index, content", scope),
                                  {"document_id": document_id}).mappings().all()

    document = dict(doc_row)
    chunks = [dict(r) for r in chunk_rows]
    signals = _extract_gesica_evidence(
        document.get("title"), document.get("abstract"), chunks
    )

    return {
        "document": document,
        "summary": {
            "project_context": document.get("project_context"),
            "scenario_type": document.get("scenario_type"),
            "evidence_category": document.get("evidence_category"),
            "geographic_scope": document.get("geographic_scope"),
            "disease_or_condition": document.get("disease_or_condition"),
        },
        "gesica_signals": signals,
        "chunk_count": len(chunks),
    }


@app.post("/admin/recompute-quality-scores")
def recompute_quality_scores(
    limit: int = 5000,
    only_missing: bool = True,
    scenario_id: str | None = None,
    after_id: int = 0,
    designs: str | None = None,
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """
    (Re)calcule le quality_score déterministe sur le corpus existant, par la règle de la
    fiche de lecture (`reading_card_params`) : le type de publication curé, le PICO et sa
    fiche d'étude, puis les colonnes structurées et metadata_json (study_type,
    sample_size, bias_risk) d'un article lu avant.
    Idempotent. `only_missing=True` ne traite que les documents sans score
    (quality_score NULL ou 0). À appeler par lots (`limit`) pour le backfill.
    `scenario_id` borne le calcul aux articles d'un scénario, pour réparer celui-là
    sans toucher au reste de la bibliothèque.

    `after_id` : le curseur d'un lot à l'autre (`next_after_id` de la réponse). Sans lui,
    `only_missing=false` relisait toujours les mêmes premières lignes, et « relancez tant
    que scanned == limit » ne finissait jamais. `designs=synthesis` borne le calcul aux
    articles dont le palier a pu changer quand une synthèse est passée par le niveau
    GRADE (audit A5-14) : ceux dont le devis se lit comme une synthèse, ET ceux qui
    portaient un mot des deux paliers retirés (`_FORMER_SYNTHESIS_TIER_WORDS`). Les
    seconds manquaient : une « systematic literature review » gardait son ancien score de
    0.92, et avec lui son poids dans la mise en commun, quand le même devis arrivé après
    le déploiement recevait le nouveau. Un lot s'écrit en UNE transaction.
    """
    if designs not in (None, "", "synthesis"):
        raise HTTPException(status_code=422, detail=say("designs: 'synthesis' or nothing.",
                                                        "designs : 'synthesis' ou rien."))
    from .study_design import design_words_sql, synthesis_design_sql
    where_missing = "AND (quality_score IS NULL OR quality_score = 0)" if only_missing else ""
    where_scenario = ("AND id IN (SELECT document_id FROM article_scenarios WHERE scenario_id = :sid)"
                      if scenario_id else "")
    _raw = _raw_design_for_quality()
    where_design = (f"AND ({synthesis_design_sql(_raw)}"
                    f" OR {design_words_sql(_raw, _FORMER_SYNTHESIS_TIER_WORDS)})"
                    if designs == "synthesis" else "")
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT id, year, citation_count, open_access, study_design, sample_size,
                   publication_type, pico_json, metadata_json
            FROM literature_document
            WHERE project_context = 'literev'
              AND id > :after
              {where_missing}
              {where_scenario}
              {where_design}
            ORDER BY id
            LIMIT :limit
        """), {"limit": max(1, min(limit, 50000)), "after": int(after_id or 0),
               **({"sid": scenario_id} if scenario_id else {})}).mappings().fetchall()

    updated = 0
    skipped_no_signal = 0
    batch: list[dict] = []
    for r in rows:
        # The rule of the reading card (`reading_card_params`): the curated type of
        # publication first, the card's risk of bias, then what the metadata pass wrote.
        p = reading_card_params(r["id"], r)
        if p["quality_score"] is None:
            skipped_no_signal += 1
            continue
        meta = _json_dict(r["metadata_json"])
        batch.append({"score": p["quality_score"], "study_design": p["study_design"],
                      "sample_size": (p["sample_size"] or _coerce_int(r["sample_size"])
                                      or _coerce_int(meta.get("sample_size"))),
                      "id": r["id"]})
        updated += 1
    if batch:
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE literature_document
                SET quality_score = :score,
                    study_design = COALESCE(:study_design, study_design),
                    sample_size = COALESCE(:sample_size, sample_size)
                WHERE id = :id
            """), batch)

    return {
        "scanned": len(rows),
        "updated": updated,
        "skipped_no_signal": skipped_no_signal,
        "only_missing": only_missing,
        "designs": designs or None,
        "limit": limit,
        "next_after_id": int(rows[-1]["id"]) if rows else None,
        "message": say("Call the endpoint again with after_id=next_after_id while 'scanned' == "
                       "'limit' to go through the whole corpus.",
                       "Relancez l'endpoint avec after_id=next_after_id tant que 'scanned' == "
                       "'limit' pour traiter tout le corpus."),
    }
