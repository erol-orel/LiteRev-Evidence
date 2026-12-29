"""Boolean and lexical search, facets, corpus membership, search strategy.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import math
import os
import re
from typing import Any

from fastapi import Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

import lexical_search as _lex

from .core import (_norm_lang, actor_of, app, engine, key_is_valid, logger, require_api_key,
                   require_scenario_access, say)
from .documents import PREPRINT_DOI_RE, _strategy_is_degraded, same_work_survivors, title_key
from .scenario_store import (_get_user_scenario_or_404, added_by_hand_sql, date_own_move, decision_origin,
                             gate_rows_written, has_abstract_sql, relevant_ids_among,
                             reviewer_decision_sql)
from llm_usage import model_for as _model

# ─────────────────────────────────────────────────────────────────────────────
# Préprints : ce qu'on appelle ainsi, en UN endroit
# ─────────────────────────────────────────────────────────────────────────────
# Un préprint arrive par toutes les bases, pas seulement par les serveurs de préprints :
# OpenAlex, Crossref, Semantic Scholar, CORE, OpenAIRE et même PubMed (le programme
# pilote du NIH y indexe bioRxiv, medRxiv, Research Square) en rendent. Le type que la
# source annonce n'est pas toujours enregistré (une notice déjà en base garde le type de
# sa première ingestion) : on reconnaît donc un préprint à ce qui reste sur la ligne.
#
#   - son DOI, quand il est celui d'un serveur de préprints (bioRxiv et medRxiv sous la
#     forme datée « 10.1101/2020.03.05.20031773 » ou l'ancienne à six chiffres, et non
#     « 10.1101/gr. » ou « 10.1101/cshperspect. », qui sont des revues de Cold Spring
#     Harbor) ;
#   - la source ou le type d'ingestion (« preprint », arXiv), l'URL ou le nom de revue
#     d'un serveur de préprints.
#
# Sauf trace d'une version PUBLIÉE sur la même ligne : un DOI de revue (arXiv donne celui
# de la version publiée quand elle existe), ou un nom de revue qui n'est pas celui d'un
# serveur de préprints. La déduplication par titre réunit souvent le préprint et l'article
# publié sous une seule ligne, qui garde le DOI de la première arrivée et reçoit la revue
# de la seconde : cette ligne est un article publié, et l'exclusion ne doit pas l'écarter.
# PREPRINT_DOI_RE : défini dans `documents`, où la dédup par travail le lit aussi.
PREPRINT_URL_RE = (
    r"(biorxiv\.org|medrxiv\.org|arxiv\.org/|researchsquare\.com|ssrn\.com|preprints\.org"
    r"|chemrxiv\.org|psyarxiv\.com|osf\.io/preprints|authorea\.com"
    r"|europepmc\.org/article/ppr/)"
)
#: Nom de revue d'un serveur de préprints, en tête du champ (PubMed écrit « bioRxiv : the
#: preprint server for biology », Crossref « SSRN Electronic Journal »).
PREPRINT_JOURNAL_RE = (
    r"^(biorxiv|medrxiv|arxiv|research ?square|ssrn|preprints?(\.org)?|chemrxiv|techrxiv"
    r"|psyarxiv|socarxiv|osf preprints|authorea|scielo preprints|jmir preprints)\y"
)
PREPRINT_SOURCES = ("preprint", "biorxiv", "medrxiv", "arxiv")


def preprint_sql(doc: str = "d") -> str:
    """Le prédicat SQL « ce document est un préprint » sur l'alias `doc` de
    literature_document. Un seul endroit : le filtre de recherche, la règle de corpus, le
    lien incrémental et les chiffres PRISMA l'emploient tous."""
    _doi = f"lower(COALESCE({doc}.doi, ''))"
    _journal = f"TRIM(COALESCE({doc}.journal, ''))"
    _sources = ", ".join(f"'{s}'" for s in PREPRINT_SOURCES)
    _says_preprint = (
        f"({_doi} ~ '{PREPRINT_DOI_RE}'"
        f" OR {doc}.source_type = 'preprint'"
        f" OR lower(COALESCE({doc}.source, '')) IN ({_sources})"
        f" OR lower(COALESCE({doc}.url, '')) ~ '{PREPRINT_URL_RE}'"
        f" OR {_journal} ~* '{PREPRINT_JOURNAL_RE}')"
    )
    # Le DOI d'une ligne venue d'un serveur ou d'une facette de préprints est celui du
    # préprint, même quand le serveur n'est pas dans la liste (Qeios, ScienceOpen) : il ne
    # vaut pas version publiée. Celui d'arXiv, si.
    _from_server = f"lower(COALESCE({doc}.source, '')) IN ('preprint', 'biorxiv', 'medrxiv')"
    _published = (
        f"(({_doi} ~ '^10\\.' AND NOT {_doi} ~ '{PREPRINT_DOI_RE}' AND NOT {_from_server})"
        f" OR ({_journal} <> '' AND NOT {_journal} ~* '{PREPRINT_JOURNAL_RE}'))"
    )
    return f"({_says_preprint} AND NOT {_published})"


def excludes_preprints(filters: dict[str, Any] | None) -> bool:
    """Les filtres d'une recherche excluent-ils les préprints ?"""
    _v = (filters or {}).get("exclude_preprints")
    return _v is True or str(_v).strip().lower() in ("1", "true", "yes", "on")


def searches_epmc_full_text(filters: dict[str, Any] | None) -> bool:
    """Did the reviewer ask Europe PMC to read the full texts too (`europepmc_full_text`)?
    By default it is searched on titles and abstracts (`epmc_wrap`)."""
    _v = (filters or {}).get("europepmc_full_text")
    return _v is True or str(_v).strip().lower() in ("1", "true", "yes", "on")


# ─────────────────────────────────────────────────────────────────────────────
# Search helpers
# ─────────────────────────────────────────────────────────────────────────────
def _build_where(filters: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    if not filters:
        return "", {}

    # Normaliser project_context : gesica/geoai4ei/eva -> literev (migration)
    if filters.get("project_context") in ("gesica", "geoai4ei", "eva"):
        filters = {**filters, "project_context": "literev"}

    clauses: list[str] = []
    params: dict[str, Any] = {}

    field_map = {
        "source": "d.source",
        "source_type": "d.source_type",
        "disease_or_condition": "d.disease_or_condition",
        "scenario_type": "d.scenario_type",
        "geographic_scope": "d.geographic_scope",
        "evidence_category": "d.evidence_category",
        "project_context": "d.project_context",
    }

    for key, column in field_map.items():
        value = filters.get(key)
        if value not in (None, "", []):
            if key == "scenario_type":
                # Migration 1 (Way B) : filtrer par APPARTENANCE au scénario
                # (article_scenarios) et non par la colonne d'ingestion
                # d.scenario_type. Dernier prédicat encore en Way A ; on l'aligne
                # sur tous les autres compteurs/vues (corpus, stats, PRISMA, RAG…)
                # déjà basculés, sinon /search montre MOINS d'articles que le
                # corpus réel du scénario. Sous-requête corrélée sur d.id
                # (d = literature_document dans tous les appelants de _build_where).
                clauses.append(
                    "EXISTS (SELECT 1 FROM article_scenarios ars "
                    "WHERE ars.document_id = d.id AND ars.scenario_id = :scenario_type)"
                )
            else:
                clauses.append(f"{column} = :{key}")
            params[key] = value

    # Une année INCONNUE n'est pas hors de la période : « d.year >= :year_min » est NULL
    # pour elle, et chaque recherche bornée en années perdait les notices dont la date
    # n'avait pas été lue (le MedlineDate de PubMed, « 1998 Spring »). Elles restent, et
    # le corpus les compte à part (scenario_counts : `year_unknown`).
    # Une borne qui n'est pas un entier est un 422, pas un 500 : `int("abc")` levait hors
    # de tout garde, et la route ouverte de l'assistant répondait une trace pour une
    # faute de frappe dans un filtre.
    def _year(value, name: str) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=say(f"{name} must be a year (an integer)",
                                                            f"{name} doit être une année (entier)")) from None
    year_min = filters.get("year_min")
    year_max = filters.get("year_max")
    if year_min not in (None, ""):
        clauses.append("(d.year IS NULL OR d.year >= :year_min)")
        params["year_min"] = _year(year_min, "year_min")
    if year_max not in (None, ""):
        clauses.append("(d.year IS NULL OR d.year <= :year_max)")
        params["year_max"] = _year(year_max, "year_max")

    # Recherche « sans préprints » : la bibliothèque locale n'en apparie plus aucun.
    if excludes_preprints(filters):
        clauses.append(f"NOT {preprint_sql('d')}")

    if not clauses:
        return "", {}

    return " AND " + " AND ".join(clauses), params

#: Les tags de champ dont le terme N'EST PAS un mot du texte : type de publication, date,
#: langue, sous-ensemble, filtre, revue. Hors de PubMed, personne ne sait les évaluer, et
#: garder le terme comme mot faisait pire que l'ignorer. « NOT ("news"[Publication Type]
#: OR "letter"[Publication Type] OR "comment"[Publication Type] OR "editorial"[Publication
#: Type]) », la clause finale de la requête HPAI de production, devenait en local « aucun
#: article dont le titre, le résumé ou le texte intégral contient news, letter, comment ou
#: editorial » (« newsletter », « comments », « letters to »...), et à Europe PMC la même
#: exclusion en texte libre : un article sur la couverture médiatique du H5N1 sortait du
#: corpus pour le mot « news ». « "2021"[dp] : "3000"[dp] » laissait 2021 et 3000 comme
#: mots requis. Le terme part avec son tag ; PubMed, qui reçoit la requête taguée, reste
#: seul à les appliquer.
_NON_CONTENT_TAGS = (
    "pt", "ptyp", "publication type", "dp", "pdat", "edat", "mhda", "crdt",
    "date - publication", "date - entry", "date - create", "la", "lang", "language",
    "sb", "subset", "filter", "filt", "ta", "journal",
)
_NON_CONTENT_UNIT_RE = re.compile(
    r'(?:"[^"]*"|[^\s()\[\]"]+)\s*\[\s*(?:'
    + "|".join(re.escape(t) for t in _NON_CONTENT_TAGS) + r')\s*\]',
    re.IGNORECASE,
)
#: Les opérateurs tels que PubMed les lit : AND en capitales seulement (un « and » en
#: minuscules est un mot, cf. `_tokenize_boolean`), OR et NOT dans toutes les casses.
_OP_AND_OR = r"(?:AND|(?i:OR))"
_OP_NOT = r"(?i:NOT)"
_OP_ANY = r"(?:AND|(?i:OR|NOT))"
_EMPTY_GROUP_RE = re.compile(rf"\(\s*(?:{_OP_ANY}\s*)*\)")
_DANGLING_OPERATOR_RES = (
    (re.compile(rf"\(\s*{_OP_AND_OR}\b"), "("),                              # « ( OR x »
    (re.compile(rf"\b{_OP_ANY}\s*\)"), ")"),                                 # « x AND ) »
    (re.compile(rf"\b{_OP_AND_OR}\s+(?={_OP_AND_OR}\b)"), ""),                # « x AND OR y »
    (re.compile(rf"\b{_OP_NOT}\s+(?={_OP_NOT}\b)"), ""),                     # « x NOT NOT (y) »
    (re.compile(rf"\b{_OP_NOT}\s*(?={_OP_AND_OR}\b|$)"), ""),                # « NOT AND y », « NOT » final
    (re.compile(rf"^\s*{_OP_AND_OR}\b"), ""),                                 # « OR x » en tête
    (re.compile(rf"\b{_OP_AND_OR}\s*$"), ""),                                 # « x AND » en queue
)


def _tidy_boolean_operators(s: str) -> str:
    """Après le retrait d'unités entières : plus de groupe vide ni d'opérateur orphelin.

    « a NOT ( ) », « ( OR b ) », « a AND AND b », « NOT » en queue : chacun est soit une
    erreur de syntaxe chez une API qui reçoit la chaîne telle quelle (OpenAlex, DOAJ,
    CORE, ClinicalTrials.gov, OpenAIRE), soit, pour le parseur local, un jeton parasite
    dont la tolérance peut retourner le sens (« a NOT NOT (b) » lisait b comme requis).
    Les phrases entre guillemets sont masquées pendant le nettoyage : un « and or » dans
    une phrase n'est pas un opérateur."""
    phrases: list[str] = []

    def _mask(m):
        phrases.append(m.group(0))
        return f'"\x00{len(phrases) - 1}\x00"'

    s = re.sub(r'"[^"]*"', _mask, s)
    prev = None
    while prev != s:
        prev = s
        s = _EMPTY_GROUP_RE.sub(" ", s)
        for rx, rep in _DANGLING_OPERATOR_RES:
            s = rx.sub(rep, s)
    return re.sub(r'"\x00(\d+)\x00"', lambda m: phrases[int(m.group(1))], s)


def _strip_field_tags(query: str) -> str:
    """Enlève les tags de champ PubMed ([MeSH Terms], [Title/Abstract], [tiab]…).
    Ils n'ont pas d'équivalent dans la base locale (on apparie titre+résumé+texte, soit
    l'équivalent de [Title/Abstract]) et, laissés en place, polluaient le parsing en
    devenant des termes REQUIS parasites (« titleabstract », « meshterms »).

    Un terme dont le tag n'est pas un champ de texte (`_NON_CONTENT_TAGS` : type de
    publication, date, langue...) part AVEC son tag, et la requête est renettoyée pour
    rester bien formée. Sans unité de ce genre, la sortie est strictement celle d'avant.

    Des crochets DANS une phrase entre guillemets font partie du nom, pas un tag :
    « "benzo[a]pyrene" » devenait « "benzo pyrene" », que PubMed trouve 20 fois contre
    15 454 (mesuré le 5 novembre 2026), et que la correspondance locale ne trouvait pas
    dans un texte qui écrit « benzo[a]pyrene »."""
    q = query or ""
    if not _NON_CONTENT_UNIT_RE.search(q):
        return _strip_tags_outside_phrases(q)
    q = _NON_CONTENT_UNIT_RE.sub(" ", q)
    q = re.sub(r"(?<!\S):(?!\S)", " ", q)                 # la borne « : » d'une plage de dates
    return _tidy_boolean_operators(_strip_tags_outside_phrases(q))


def _strip_tags_outside_phrases(q: str) -> str:
    """Chaque `[...]` remplacé par une espace, hors des phrases entre guillemets. PUR."""
    out, last = [], 0
    for m in re.finditer(r'"[^"]*"', q):
        out.append(re.sub(r"\[[^\]]*\]", " ", q[last:m.start()]))
        out.append(m.group(0))
        last = m.end()
    out.append(re.sub(r"\[[^\]]*\]", " ", q[last:]))
    return "".join(out)


class _BooleanTerm(str):
    """Un terme normalisé, ce que lisent le parseur et les compilateurs locaux, qui garde
    sa graphie d'origine (`raw`, en minuscules) pour les API qui l'apparient mieux telle
    quelle : « 2.3.4.4b » est un seul mot pour OpenAlex, quatre une fois découpé. Une
    sous-classe de `str`, pour que l'arbre garde sa forme et ses comparaisons. `lead` :
    le mot de liaison écrit devant lui dans la stratégie (« and » en minuscules, que PubMed
    lit comme un mot, pas comme un opérateur), rendu dans une phrase qui le contient."""
    raw: str = ""
    lead: str = ""


#: Une ponctuation à ses deux bouts, retirée de la graphie d'origine.
_EDGE_SEPARATORS_RE = re.compile(rf"^(?:{_lex.SEPARATOR_PATTERN})|(?:{_lex.SEPARATOR_PATTERN})$")


def _unicode_punctuation_to_space(s: str) -> str:
    """Une ponctuation hors ASCII (guillemets courbes ou français, tirets moyens et longs)
    sépare deux mots, comme la ponctuation ASCII. Une requête collée depuis un traitement
    de texte arrive avec des guillemets courbes, que le tokeniseur ne prend pas pour des
    guillemets : ils restaient collés au mot (« “avian »), qui ne correspondait plus à
    rien. Les lettres accentuées et les chiffres de toute écriture restent."""
    return "".join(c if (c.isascii() or c.isalnum() or c.isspace()) else " " for c in s)


def _clean_boolean_term(raw: str) -> str:
    """Normalise un terme ou une phrase : minuscules, ponctuation changée en espace.

    La ponctuation à l'intérieur d'un terme SÉPARE deux mots, du côté du terme comme du
    côté du texte (lexical_search.SEPARATOR_PATTERN, la même règle des deux côtés et
    pour les deux moteurs). Elle était supprimée du terme seul : « 2.3.4.4b » devenait
    « 2344b », « influenza A(H5N1) » « influenza ah5n1 », « A/H5N1 » « ah5n1 », « PM2.5 »
    « pm25 », des formes qu'aucun document ne contient, envoyées telles quelles à
    OpenAlex, DOAJ, CORE et ClinicalTrials.gov. Les lettres accentuées, les chiffres,
    '_' et '-' restent (« cathéter » reste « cathéter »).

    Une '*' FINALE est la troncature PubMed (forecast* = forecast, forecasting,
    forecasts…) : elle est GARDÉE en fin de terme, et chaque compilateur en fait ce
    qu'il sait faire (préfixe en plein texte, sous-chaîne en LIKE, retirée pour arXiv
    et S2). Toute autre '*' est du bruit. La graphie d'origine voyage avec le terme
    (`_BooleanTerm.raw`), pour les API (cf. `_api_phrase`)."""
    # A word processor's apostrophe inside a word is an apostrophe (« parkinson’s »).
    low = _unicode_punctuation_to_space(re.sub(r"(?<=\w)\u2019(?=\w)", "'", (raw or "").lower()))
    t = _lex.separate(low)
    trunc = t.endswith("*")
    t = " ".join(t.replace("*", "").split())
    out = _BooleanTerm(f"{t}*" if (t and trunc) else t)
    orig = " ".join(_EDGE_SEPARATORS_RE.sub("", " ".join(low.replace("*", "").split())).split())
    out.raw = (f"{orig}*" if (orig and trunc) else orig) if t else ""
    return out


def _api_phrase(term, keep: str = ".'") -> str:
    """La forme d'un terme pour une API qui reçoit le booléen dans une URL : la graphie
    d'origine où la ponctuation de `keep` reste quand elle est DANS un mot (le point de
    « 2.3.4.4b » ou de « pm2.5 », que les moteurs d'OpenAlex, DOAJ, CORE ou arXiv lisent
    comme un seul mot), et où toute autre ponctuation devient une espace (une parenthèse
    ou une barre oblique y sépare déjà deux mots, et dans leur syntaxe elles sont des
    opérateurs). Sans étoile. PUR/testable.

    The apostrophe stays too, straightened: written as a space, « parkinson s disease »
    answered 3,424 records on OpenAlex against 261,884, 751 against 140,718 on Europe PMC,
    558 against 34,001 on DOAJ, 7 against 831 on arXiv (25 December 2026)."""
    raw = getattr(term, "raw", "") or str(term or "")
    raw = raw.replace("*", "")
    kept = set(keep)
    out = re.sub(_lex.SEPARATOR_PATTERN,
                 lambda m: m.group(0) if (kept and set(m.group(0)) <= kept) else " ", raw)
    return " ".join(out.split())


def _api_needs_quotes(phrase: str, keep: str = ".'") -> bool:
    """Une phrase, ou un mot qui garde une ponctuation, part entre guillemets."""
    return " " in phrase or any(c in phrase for c in keep)


#: Une phrase entre apostrophes droites, l'habitude d'Embase et d'Ovid ('Monkeypox virus'
#: [tiab]), que les équipes recopient dans leurs chaînes PubMed. L'ouvrante est en début de
#: mot (en tête, après un blanc ou une parenthèse), la fermante en fin de mot (avant un
#: blanc, une parenthèse, un tag, une virgule, ou en fin). Dedans, une apostrophe DANS un
#: mot (Men's, Women's) reste une lettre du mot. Ni guillemet, ni crochet, ni saut de ligne.
_SINGLE_QUOTED_PHRASE_RE = re.compile(
    r"(?<![^\s(])'(?=[^\s'])((?:[^'\"\[\]\n]|(?<=\w)'(?=\w))+?)(?<=[^\s'])'(?=[\s()\[\],;]|$)")
#: Une apostrophe restée seule au bord d'un mot (« Monkeypox' », « 'Mpox ») : une phrase
#: dont l'autre moitié manque, ou un possessif pluriel. Celle qui est DANS un mot reste.
_ORPHAN_SINGLE_QUOTE_RE = re.compile(r"(?<![^\s(])'|'(?=[\s()\[\],;]|$)")


def _parentheses_balanced(s: str) -> bool:
    depth = 0
    for ch in s:
        depth += (ch == "(") - (ch == ")")
        if depth < 0:
            return False
    return depth == 0


def _read_single_quotes(query: str) -> tuple[str, int, int]:
    """(texte, phrases, orphelines) : chaque phrase entre apostrophes droites réécrite entre
    guillemets doubles, chaque apostrophe orpheline au bord d'un mot retirée.

    Le tokeniseur ne connaissait que les guillemets doubles : « 'Monkey Pox*'[tiab] » se
    lisait « monkey » ET « pox* » n'importe où dans le texte, et l'apostrophe orpheline
    de « Monkeypox' » pouvait s'apparier avec la première ouvrante venue. Une phrase n'est
    reconnue que si elle ne contient ni opérateur (AND, OR, NOT en capitales) ni
    parenthèse déséquilibrée : au-delà, c'est une apostrophe oubliée, pas une phrase, et
    les deux apostrophes sont lues comme orphelines. Les phrases entre guillemets doubles
    ne sont pas touchées. Sans apostrophe, le texte est rendu tel quel. PUR."""
    q = query or ""
    if "'" not in q:
        return q, 0, 0
    kept: list[str] = []

    def _keep(s: str) -> str:
        kept.append(s)
        return f"\x00{len(kept) - 1}\x00"

    s = re.sub(r'"[^"]*"', lambda m: _keep(m.group(0)), q)
    phrases = 0

    def _phrase(m) -> str:
        nonlocal phrases
        inner = m.group(1)
        if _STRATEGY_OPERATOR_RE.search(inner) or not _parentheses_balanced(inner):
            return m.group(0)
        phrases += 1
        return _keep(f'"{inner}"')

    s = _SINGLE_QUOTED_PHRASE_RE.sub(_phrase, s)
    s, orphans = _ORPHAN_SINGLE_QUOTE_RE.subn("", s)
    return re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))], s), phrases, orphans


def _boolean_as_read(query: str) -> str:
    """La requête telle que la recherche la LIT, écrite pour une base qui la reçoit en
    texte (PubMed, Europe PMC) : phrases entre apostrophes mises entre guillemets doubles,
    apostrophes orphelines retirées, parenthèses équilibrées comme le parseur les lit (une
    fermante orpheline ferme un groupe ouvert en tête, une ouvrante jamais fermée est
    fermée à la fin ; `_balance_parentheses`). Aucun terme
    retiré, tags de champ gardés. Rendue telle quelle quand rien n'est à lire autrement :
    une requête bien formée part au caractère près. PUR."""
    q = _read_single_quotes(query or "")[0]
    balanced = _balance_parentheses(q)
    return balanced if balanced != q.rstrip() else q


def _portable_boolean(query: str) -> str:
    """Le booléen sans les tags de champ de PubMed, blancs repliés, tel que la recherche le
    lit (`_boolean_as_read`) : ce que reçoivent les bases qui ne parlent pas les tags, et ce
    que les compilateurs découpent. PUR."""
    return " ".join(_strip_field_tags(_boolean_as_read(query)).split())


def _tokenize_boolean(query: str) -> list[tuple[str, str | None]]:
    """Découpe une requête booléenne (tags de champ retirés) en jetons :
    ('(' | ')' | 'AND' | 'OR' | 'NOT', None) ou ('TERM', phrase_normalisée).

    Une phrase entre apostrophes droites est lue comme entre guillemets doubles, et une
    apostrophe orpheline au bord d'un mot est ignorée (`_read_single_quotes`), AVANT le
    retrait des tags : « 'case reports'[pt] » part en entier avec son tag."""
    toks: list[tuple[str, str | None]] = []
    pending_and = False
    # A bare word never takes a double quote: in « OR" Close Contact Transmission*" » (no space
    # after OR, in two ISS strategies) the word swallowed the opening quote, the phrase fell
    # apart into loose words, and « or » became a TERM: the reading was « ... AND or AND
    # close AND contact AND transmission », which CORE refused outright (HTTP 500 "Failed to
    # parse query string"), measured 5 November 2026. A lone quote is skipped.
    for m in re.finditer(r'"[^"]*"|[()]|[^\s()"]+', _strip_field_tags(_read_single_quotes(query)[0])):
        raw = m.group(0)
        if raw in ("(", ")"):
            toks.append((raw, None))
            pending_and = False
            continue
        if raw.startswith('"') and raw.endswith('"'):
            phrase = _clean_boolean_term(raw[1:-1])
            if phrase:
                toks.append(("TERM", phrase))
            pending_and = False
            continue
        up = raw.upper()
        if up == "AND" and raw != "AND":
            # PubMed reads AND as an operator only in capitals. A lowercase « and » is a
            # word: ignored between two words, which stay joined (« mpox OR covid and
            # vaccine » is mpox OR (covid AND vaccine)), and part of the name in a tagged
            # heading (« Sexual and Gender Minorities[Mesh] » is the heading « sexual and
            # gender minorities »). Read as a left-to-right AND, it broke every heading that
            # holds one: ISS e4ef was searched as ((Sexual) AND (Gender Minorities OR Ethnic))
            # AND (Racial Minorities ...). The word after it remembers it (`lead`), so a
            # heading written as a phrase keeps its « and » (CORE: 1,859 records for
            # "sexual and gender minorities", 55 without the « and », 7 November 2026).
            pending_and = True
            continue
        if up in ("AND", "OR", "NOT"):
            toks.append((up, None))
        elif raw == "-":
            toks.append(("NOT", None))
        else:
            term = _clean_boolean_term(raw)
            if term:
                if pending_and and toks and toks[-1][0] == "TERM":
                    term.lead = "and"
                toks.append(("TERM", term))
        pending_and = False
    return toks


def _parse_boolean_ast(tokens: list[tuple[str, str | None]]):
    """Analyse récursive-descendante → AST qui RESPECTE le groupement :
    ('and'|'or', [enfants]) | ('not', enfant) | ('term', phrase) | None.
    Les parenthèses regroupent ; à un même niveau, AND, OR et NOT se lisent de gauche à
    droite, comme PubMed les lit : « A OR B AND C » est (A OR B) AND C, et « A OR B NOT C »
    est (A OR B) NOT C. Seul le ET implicite entre atomes adjacents (des mots non cités côte
    à côte) lie plus fort. Corrige l'ancien parseur plat qui transformait « (A OU B) ET
    (C OU D) » en « A ET C ET (B OU D) », puis la précédence du ET sur le OU qui lisait
    « A OR B AND C » comme A OR (B AND C) (`parse_seq`).

    Robuste aux parenthèses déséquilibrées SANS perdre un terme. Une fermante orpheline
    arrêtait la lecture, et tout ce qui la suivait était ignoré en silence : « (A OR B))
    AND C » se lisait « A OR B ». Sur la stratégie MPOX de l'ISS, quatre fermantes en trop
    avant « AND ((Mpox ... » faisaient chercher la revue sans aucun de ses termes MPOX.

    Une fermante sans ouvrante FERME un groupe ouvert en tête de la requête : ses ouvrantes
    manquantes sont lues au début (`_balance_parentheses` les écrit de même). La sauter
    seulement ne suffisait pas : sur la chaîne MPOX, la première orpheline tombe au milieu
    des blocs d'exposition, et le bloc MPOX ne restreignait plus que le dernier « OU ».
    Lue ainsi, une chaîne « (concepts...)) AND (ancre) » garde son ancre sur le tout. Une
    ouvrante jamais fermée se ferme à la fin."""
    depth = orphans = 0
    for tok in tokens:
        if tok[0] == "(":
            depth += 1
        elif tok[0] == ")":
            if depth:
                depth -= 1
            else:
                orphans += 1
    if orphans:
        tokens = [("(", None)] * orphans + list(tokens)
    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else (None, None)

    def parse_atom():
        nonlocal pos
        t, val = peek()
        if t == "(":
            pos += 1
            node = parse_seq()
            if peek()[0] == ")":
                pos += 1
            return node
        if t == "TERM":
            pos += 1
            return ("term", val)
        # ')' ou opérateur orphelin : on ne consomme pas '(' ni un TERM ici
        if t == ")":
            return None
        pos += 1            # jeton parasite (AND/OR/NOT sans opérande) → ignoré
        return None

    def parse_unit():
        # Atomes adjacents sans opérateur (des mots non cités côte à côte) : un ET implicite,
        # qui lie le plus fort. Un NOT en tête de l'unité la nie (« NOT x » seul).
        nonlocal pos
        if peek()[0] == "NOT":
            pos += 1
            child = parse_unit()
            return ("not", child) if child is not None else None
        nodes = [parse_atom()]
        while peek()[0] in ("TERM", "("):
            nodes.append(parse_atom())
        nodes = [n for n in nodes if n is not None]
        if not nodes:
            return None
        return nodes[0] if len(nodes) == 1 else ("and", nodes)

    def join(op, left, right):
        if left is None:
            return right
        if right is None:
            return left
        if isinstance(left, tuple) and left[0] == op:
            return (op, list(left[1]) + [right])
        return (op, [left, right])

    def parse_seq():
        # AND, OR et NOT de même niveau, lus DE GAUCHE À DROITE, comme PubMed les lit
        # (« PubMed processes searches in a left-to-right sequence ») : « A OR B AND C »
        # est (A OR B) AND C. Une précédence du ET sur le OU lisait A OR (B AND C) : la
        # stratégie HANTA de l'ISS, « (expositions) OR (perception du risque) AND
        # (hantavirus) », trouve 361 notices dans PubMed telle qu'écrite et 1 366 463 lue
        # avec le ET d'abord (comptes PubMed du 6 novembre 2026). Toutes les sources que
        # LiteRev interroge à partir de cet arbre, et le ré-appariement local, perdaient
        # ainsi le ET hantavirus.
        nonlocal pos
        node = parse_unit()
        while True:
            t = peek()[0]
            if t in ("AND", "OR"):
                pos += 1
                node = join(t.lower(), node, parse_unit())
            elif t == "NOT":
                pos += 1
                right = parse_unit()
                node = join("and", node, ("not", right) if right is not None else None)
            else:
                break
        return node

    return parse_seq()


# ── Ce qui a DÉJÀ été essayé pour accélérer ce chemin (ne pas refaire) ───────────
# EXPLAIN ANALYZE en production (346 152 documents, 1 245 182 chunks, 1 terme, LIMIT 1000) :
#
#   Seq Scan on literature_document d                        8 496 ms
#     Filter: (title LIKE … OR abstract LIKE … OR (hashed SubPlan 2))
#     SubPlan 2
#       Bitmap Heap Scan on document_chunk                   4 934 ms   ← 50 % de faux
#         Rows Removed by Index Recheck: 8105                             positifs relus
#         Bitmap Index Scan on ix_docchunk_content_trgm         74 ms   ← l'index MARCHE
#
# Les trois index GIN trigrammes existent et sont VALIDES. La lecture tentante est :
# « l'EXISTS dans le OU empêche le BitmapOr, donc les index sur title/abstract ne
# servent jamais ; compilons l'AST en UNION/INTERSECT/EXCEPT sur document_id ».
#
# Cela a été implémenté et MESURÉ (même résultats, à l'ensemble d'id près) :
#
#   corpus              filtre de ligne (actuel)      ensembliste
#    20 000 docs                  556 ms                 1 876 ms
#    50 000 docs                  657 ms                 5 036 ms
#   120 000 docs                1 010 ms                11 865 ms
#
# La version ensembliste est 3 à 12× PLUS LENTE, et l'écart CROÎT avec le corpus. Neuf
# termes donnent 27 sous-requêtes ; les termes fréquents (incidence, prevalence,
# forecasting…) renvoient chacun des dizaines de milliers d'id, et les UNION/INTERSECT
# successifs sur ces ensembles coûtent bien plus qu'un seul balayage séquentiel qui
# court-circuite dès le premier prédicat vrai.
#
# Surtout : le coût dominant (4,9 s des 8,5 s) est la RELECTURE de tas du bitmap - les
# trigrammes rendent 16 338 chunks candidats dont la moitié sont de faux positifs, et
# vérifier un LIKE oblige à relire le texte complet. TOUTE approche fondée sur LIKE paie
# ce prix, y compris la version ensembliste. Le seul vrai levier serait la recherche
# plein texte (tsvector + GIN) : pas de relecture, index bien plus petit - mais la
# sémantique d'appariement change (racinisation, frontières de mots, plus de
# sous-chaînes), donc c'est une décision produit, pas une optimisation transparente.
def _boolean_ast_to_sql(ast, params: dict, idx: list | None = None) -> str | None:
    """Compile l'AST booléen en fragment SQL : chaque feuille apparie le titre, le
    résumé ET le texte du chunk (équivalent [Title/Abstract]) ; AND/OR/NOT préservés."""
    if idx is None:
        idx = [0]
    if ast is None:
        return None
    typ = ast[0]
    if typ == "term":
        key = f"bq_{idx[0]}"
        idx[0] += 1
        needle = ast[1].rstrip('*')
        # Troncature : déjà une sous-chaîne. Les jokers du terme lui-même sont échappés
        # (`_like_escape`) : un « _ » dans un terme valait « n'importe quel caractère »
        # (audit A2-16), et les trois LIKE disent leur caractère d'échappement.
        params[key] = f"%{_like_escape(needle)}%"
        # Appartenance PAR DOCUMENT (pas par chunk) : un terme correspond si le
        # titre, le résumé OU N'IMPORTE QUEL chunk du document le contient (EXISTS
        # corrélé sur d.id). Indispensable pour NOT : compiler `NOT terme` en
        # `(NOT (… OR c.content LIKE …))` évalué PAR LIGNE de chunk laissait
        # entrer un article exclu dès qu'un AUTRE de ses chunks ne contenait pas le
        # terme (SELECT DISTINCT d.id) - fuite d'articles exclus dans le corpus.
        # Corrige aussi le AND inter-chunks (deux termes dans deux chunks distincts).
        if " " not in needle:
            return (f"(LOWER(COALESCE(d.title,'')) LIKE :{key} {LIKE_ESCAPE_SQL}"
                    f" OR LOWER(COALESCE(d.abstract,'')) LIKE :{key} {LIKE_ESCAPE_SQL}"
                    f" OR EXISTS (SELECT 1 FROM document_chunk c2"
                    f" WHERE c2.document_id = d.id AND LOWER(COALESCE(c2.content,'')) LIKE :{key} {LIKE_ESCAPE_SQL}))")
        # Plusieurs mots (une phrase, ou un terme que sa ponctuation sépare : « a h5n1 »
        # pour A(H5N1) comme pour A/H5N1) : le texte passe par la MÊME règle des
        # séparateurs que le terme, sinon « a h5n1 » ne trouve pas « A(H5N1) ». Les mots
        # dans l'ordre sur le texte brut sont une condition nécessaire, que l'index
        # trigramme sait servir ; la règle des séparateurs ne s'applique qu'à ce qui la passe.
        pre = f"{key}_w"
        params[pre] = "%" + "%".join(_like_escape(w) for w in needle.split()) + "%"

        def _match(expr: str) -> str:
            return (f"({expr} LIKE :{pre} {LIKE_ESCAPE_SQL}"
                    f" AND regexp_replace({expr}, {_lex.SEPARATOR_SQL}, ' ', 'g') LIKE :{key} {LIKE_ESCAPE_SQL})")
        in_title = _match("LOWER(COALESCE(d.title,''))")
        in_abstract = _match("LOWER(COALESCE(d.abstract,''))")
        in_chunk = _match("LOWER(COALESCE(c2.content,''))")
        return (f"({in_title} OR {in_abstract}"
                f" OR EXISTS (SELECT 1 FROM document_chunk c2"
                f" WHERE c2.document_id = d.id AND {in_chunk}))")
    if typ == "not":
        inner = _boolean_ast_to_sql(ast[1], params, idx)
        return f"(NOT {inner})" if inner else None
    if typ in ("and", "or"):
        parts = [p for p in (_boolean_ast_to_sql(ch, params, idx) for ch in ast[1]) if p]
        if not parts:
            return None
        joiner = " AND " if typ == "and" else " OR "
        return "(" + joiner.join(parts) + ")"
    return None


def _build_boolean_match_sql_from_query(query: str, params: dict) -> str:
    """Requête booléenne → fragment SQL de correspondance (groupement RESPECTÉ).

    Un AST VIDE (requête sans terme : ponctuation seule, opérateurs/tags de champ
    seuls, ou repli dégradé) renvoie 'FALSE' - AUCUNE correspondance - et NON 'TRUE'.
    'TRUE' faisait exploser le corpus à la base ENTIÈRE (appartenance = tous les
    documents) sur une requête accidentellement sans terme."""
    return _boolean_ast_to_sql(_parse_boolean_ast(_tokenize_boolean(query)), params) or "FALSE"


def _boolean_to_arxiv(ast) -> str | None:
    """AST booléen → syntaxe de recherche arXiv : chaque terme devient all:"phrase",
    AND/OR conservés, parenthèses pour le groupement. Renvoie None si l'AST contient un
    NOT (l'opérateur arXiv ANDNOT est BINAIRE, pas unaire → ambigu) → l'appelant retombe
    alors sur `all:<mots-clés>`. PUR/testable."""
    if ast is None:
        return None
    typ = ast[0]
    if typ == "term":
        return f'all:"{_api_phrase(ast[1])}"'
    if typ == "not":
        return None
    if typ in ("and", "or"):
        parts = [_boolean_to_arxiv(c) for c in ast[1]]
        if any(p is None for p in parts):
            return None
        return "(" + (" AND " if typ == "and" else " OR ").join(parts) + ")"
    return None


def _boolean_to_s2(ast) -> str | None:
    """AST booléen → syntaxe de l'endpoint Semantic Scholar /paper/search/bulk :
    espace = AND, ` | ` = OR, guillemets = phrase, parenthèses = groupe. Renvoie None si
    l'AST contient un NOT (le `-` de S2 est un préfixe contextuel, ambigu isolé) → l'appelant
    retombe sur l'endpoint classique + mots-clés. PUR/testable."""
    if ast is None:
        return None
    typ = ast[0]
    if typ == "term":
        _t = _api_phrase(ast[1])
        return f'"{_t}"' if _api_needs_quotes(_t) else _t
    if typ == "not":
        return None
    if typ in ("and", "or"):
        parts = [_boolean_to_s2(c) for c in ast[1]]
        if any(p is None for p in parts):
            return None
        return "(" + (" " if typ == "and" else " | ").join(parts) + ")"
    return None


def _positive_boolean(ast, keep_not: bool = False):
    """L'arbre aplati, chaque bloc sans doublon, et sans ses exclusions sauf `keep_not`.

    Base de la requête RÉDUITE : un `NOT` n'a pas d'équivalent sûr sur arXiv ni sur
    Semantic Scholar, et le ré-appariement local applique de toute façon la requête
    entière, exclusions comprises. Les OU imbriqués (« ((A OU B) OU C) OU D ») sont fondus
    en un seul bloc pour que la troncature compte des termes, pas des niveaux ; et
    « Environmental Exposure » suivi de « Environmental Exposure* » ne fait qu'un terme
    une fois l'étoile retirée. Avec `keep_not`, les exclusions restent (la forme PROPRE du
    booléen entier, pour les API qui acceptent NOT). PUR/testable."""
    if not isinstance(ast, tuple):
        return None
    typ = ast[0]
    if typ == "term":
        return ast if str(ast[1]).rstrip("*").strip() else None
    if typ == "not":
        if not keep_not:
            return None
        inner = _positive_boolean(ast[1], keep_not=True)
        return ("not", inner) if inner is not None else None
    if typ in ("and", "or"):
        children: list = []
        seen: set = set()
        for child in ast[1]:
            sub = _positive_boolean(child, keep_not=keep_not)
            if sub is None:
                continue
            parts = sub[1] if (isinstance(sub, tuple) and sub[0] == typ) else [sub]
            for p in parts:
                key = (" ".join(str(p[1]).rstrip("*").lower().split()) if p[0] == "term"
                       else repr(p))
                if key in seen:
                    continue
                seen.add(key)
                children.append(p)
        if typ == "or":
            # Les mots seuls d'abord, puis les phrases courtes, et à nombre de mots égal
            # l'ordre de l'auteur, qui met d'ordinaire le concept principal en tête. Sous
            # une troncature serrée (OpenAIRE : quatre opérateurs), « occupational » et
            # « h5n1 » valent mieux que « influenza a virus h5n1 subtype », une vedette
            # MeSH que personne n'écrit ; et trier les mots seuls par longueur gardait
            # « cullers » avant « occupational ».
            children.sort(key=lambda p: ((0, len(str(p[1]).split())) if p[0] == "term" else (1, 0)))
        if not children:
            return None
        return children[0] if len(children) == 1 else (typ, children)
    return None


def _or_width(ast) -> int:
    """Le plus large bloc OU de l'arbre (1 s'il n'y en a pas)."""
    if not isinstance(ast, tuple) or ast[0] == "term":
        return 1
    if ast[0] == "not":
        return _or_width(ast[1])
    width = len(ast[1]) if ast[0] == "or" else 1
    return max([width] + [_or_width(c) for c in ast[1]])


def _truncate_or_groups(ast, keep: int):
    """Chaque bloc OU réduit à ses `keep` premiers termes ; les ET gardent tous les leurs.

    C'est la structure de la requête qui est conservée (le ET entre les concepts, qui dit
    de quoi parle la revue), et c'est la largeur des synonymes qui est sacrifiée."""
    if not isinstance(ast, tuple) or ast[0] == "term":
        return ast
    if ast[0] == "not":
        inner = _truncate_or_groups(ast[1], keep)
        return ("not", inner) if inner is not None else None
    children = [c for c in (_truncate_or_groups(c, keep) for c in ast[1]) if c is not None]
    if ast[0] == "or":
        children = children[:max(1, keep)]
    if not children:
        return None
    return children[0] if len(children) == 1 else (ast[0], children)


def _boolean_to_generic(ast, top: bool = True) -> str | None:
    """AST booléen → la syntaxe commune d'OpenAlex, DOAJ, CORE, ClinicalTrials.gov et
    OpenAIRE : AND/OR en toutes lettres, guillemets pour les phrases, parenthèses pour les
    groupes, pas d'étoile. Un terme garde le point qui est DANS un mot (« 2.3.4.4b »,
    « pm2.5 », entre guillemets), et sa ponctuation devient sinon une espace (cf.
    `_api_phrase`). None sur un NOT (la requête réduite n'en porte pas). PUR/testable."""
    if ast is None:
        return None
    typ = ast[0]
    if typ == "term":
        _t = _api_phrase(ast[1])
        # « and », « or », « not » searched as words: quoted, or CORE's engine (and others
        # with a Lucene parser) reads them as operators and refuses the query.
        return f'"{_t}"' if (_api_needs_quotes(_t) or _t.lower() in ("and", "or", "not")) else _t
    if typ == "not":
        inner = _boolean_to_generic(ast[1], top=False)
        return f"NOT {inner}" if inner else None
    if typ in ("and", "or"):
        parts = [_boolean_to_generic(c, top=False) for c in ast[1]]
        if any(p is None for p in parts):
            return None
        body = (" AND " if typ == "and" else " OR ").join(parts)
        return body if top else "(" + body + ")"
    return None


#: CORE's engine (Azure Search behind its API, as its error messages say) reads a group in
#: parentheses that holds another group as that group's LAST element only. Measured on
#: 6 November 2026: « (europe OR (western AND countries)) » answers 189,646, exactly
#: « western AND countries », when the same without the outer parentheses answers 2,054,720;
#: « ((mental AND health) OR zzqqxx) AND lockdown » answers 0 and « (zzqqxx OR (mental AND
#: health)) AND lockdown » 8,726. A flat group, words and quoted phrases only, is read right:
#: « (europe OR "western countries") AND covid » 28,181. So every ISS strategy whose blocks
#: held phrases written as word groups was read as the last phrase of each block, or as 0.
#: A query of quoted phrases alone, not in parentheses, is refused (HTTP 500); in
#: parentheses it is read (« ("western countries" OR "eastern europe") », 150,235).
#: A NOT block made CORE answer 0 (usr-be61e0ad490a): CORE gets the positive strategy, and
#: LiteRev applies the exclusions to its records (`core_native` False).
#:
#: So CORE receives the strategy as AND-ed flat groups. A group nested in a block (« A OR
#: (B AND C) ») becomes a query of its own, the union of the queries being the strategy,
#: up to CORE_MAX_PARTS queries; past them, the nested groups with the most queries are
#: widened to a superset of flat terms (LiteRev's re-match removes what they let in).
CORE_MAX_PARTS = 24


def _core_positive_ast(boolean: str):
    """The strategy CORE is asked for: the portable boolean (field tags stripped) WITHOUT
    its exclusions. None when there is no boolean. PURE."""
    portable = _portable_boolean(boolean or "")
    if not (portable and _looks_boolean(portable)):
        return None
    try:
        return _positive_boolean(_parse_boolean_ast(_tokenize_boolean(portable)), keep_not=False)
    except Exception:                                    # noqa: BLE001
        return None


def core_drops_exclusions(boolean: str) -> bool:
    """True when the strategy holds a NOT that CORE's query leaves out. PURE."""
    portable = _portable_boolean(boolean or "")
    if not (portable and _looks_boolean(portable)):
        return False
    try:
        ast = _parse_boolean_ast(_tokenize_boolean(portable))
    except Exception:                                    # noqa: BLE001
        return False

    def _walk(node) -> bool:
        if not isinstance(node, tuple):
            return False
        if node[0] == "not":
            return True
        return node[0] in ("and", "or") and any(_walk(c) for c in node[1])
    return _walk(ast)


def _core_term(term) -> str | None:
    """One term as CORE reads it: a word of letters and digits as it is, with its truncation
    star (« countr* » answered 6,856,716 and « countries » 4,831,910); a phrase, or a word
    that keeps a dot or a hyphen (« pm2.5 », « covid-19 »), in double quotes, where no
    character of it is an operator, and without a star, which a phrase ignores; the words
    « and », « or », « not » quoted. PURE."""
    t = _api_phrase(term).replace('"', " ").replace("\\", " ")
    t = " ".join(t.split())
    if not t:
        return None
    plain = re.fullmatch(r"[^\W_]+", t) and t.lower() not in ("and", "or", "not")
    if not plain:
        return f'"{t}"'
    trunc = (getattr(term, "raw", "") or str(term)).rstrip().endswith("*")
    return f"{t}*" if trunc else t


def _core_word_phrases(node, in_or: bool = False):
    """The tree with each group of single words nested in an OR (« ... OR Mental
    Disorders[Mesh] OR ... », which the parser reads as « mental AND disorders ») turned into
    the phrase of those words, as PubMed reads a tagged heading. CORE reads no group nested
    in another, and each such group would otherwise cost a query of its own. PURE."""
    if node[0] == "term":
        return node
    kids = [_core_word_phrases(c, in_or=(node[0] == "or")) for c in node[1]]
    if (in_or and node[0] == "and" and kids
            and all(k[0] == "term" and " " not in _api_phrase(k[1]).strip() for k in kids)):
        words = []
        for k in kids:
            if words and getattr(k[1], "lead", ""):
                words.append(k[1].lead)
            words.append(_api_phrase(k[1]))
        return ("term", " ".join(words))
    return (node[0], kids)


def _core_count(node) -> int:
    """How many flat queries `_core_alternatives` makes of a node. PURE."""
    if node[0] == "term":
        return 1
    if node[0] == "and":
        return math.prod(_core_count(c) for c in node[1])
    has_terms = any(c[0] == "term" for c in node[1])
    return (1 if has_terms else 0) + sum(_core_count(c) for c in node[1] if c[0] != "term")


def _core_superset_terms(node) -> list:
    """Flat terms whose OR matches every record `node` matches: the term itself, every term
    of an OR, and for an AND the terms of ONE of its members (the one with the fewest, the
    narrowest). PURE."""
    if node[0] == "term":
        return [node]
    if node[0] == "or":
        return [t for c in node[1] for t in _core_superset_terms(c)]
    return min((_core_superset_terms(c) for c in node[1]), key=len)


def _core_widen_once(ast):
    """The tree with ONE group nested in an OR replaced by its superset terms, spliced into
    that OR: the nested group that makes the most queries. None when no OR holds a nested
    group any more. PURE."""
    best: list = [None, 0]

    def _walk(node, path):
        if node[0] == "term":
            return
        for i, c in enumerate(node[1]):
            if node[0] == "or" and c[0] != "term" and _core_count(c) > best[1]:
                best[0], best[1] = path + (i,), _core_count(c)
            _walk(c, path + (i,))
    _walk(ast, ())
    if best[0] is None:
        return None

    def _replace(node, path):
        kids = list(node[1])
        if len(path) == 1:
            kids[path[0]:path[0] + 1] = _core_superset_terms(kids[path[0]])
        else:
            kids[path[0]] = _replace(kids[path[0]], path[1:])
        return (node[0], kids)
    return _replace(ast, best[0])


def _core_alternatives(node) -> list[list[list]]:
    """The node as a union of conjunctions of flat OR clauses: a list of alternatives, each a
    list of clauses, each a list of terms. An OR keeps its terms in one clause and makes one
    alternative more per group nested in it; an AND combines its members'. PURE."""
    if node[0] == "term":
        return [[[node]]]
    if node[0] == "and":
        out: list = [[]]
        for c in node[1]:
            out = [a + b for a in out for b in _core_alternatives(c)]
        return out
    terms = [c for c in node[1] if c[0] == "term"]
    out = [[terms]] if terms else []
    for c in node[1]:
        if c[0] != "term":
            out += _core_alternatives(c)
    return out


def _core_render(clauses: list) -> str:
    """One flat query: each clause in parentheses, its terms joined by OR, the clauses by
    AND. A clause of quoted phrases alone is read in parentheses, refused without. PURE."""
    out = []
    for clause in clauses:
        seen: list[str] = []
        for t in clause:
            r = _core_term(t[1])
            if r and r not in seen:
                seen.append(r)
        if seen:
            out.append("(" + " OR ".join(seen) + ")")
    return " AND ".join(out)


def _core_queries(boolean: str) -> list[str]:
    """Every flat query CORE receives for a strategy, their union being its positive part,
    nested groups widened until they are at most CORE_MAX_PARTS. [] without a boolean. PURE."""
    ast = _core_positive_ast(boolean)
    if ast is None:
        return []
    ast = _core_word_phrases(ast)
    while _core_count(ast) > CORE_MAX_PARTS:
        wider = _core_widen_once(ast)
        if wider is None:
            break
        ast = wider
    queries: list[str] = []
    for alt in _core_alternatives(ast):
        q = _core_render(alt)
        if q and q not in queries:
            queries.append(q)
    return queries


def core_source_query(boolean: str) -> str:
    """The query CORE receives for a strategy when one is enough (see CORE_MAX_PARTS): its
    positive part as AND-ed flat groups, phrases in quotes. When a block holds a nested
    group, the search sends `core_source_parts` instead, and this is the first of them.
    "" when the strategy is not a boolean. One function for the search and the plan. PURE."""
    queries = _core_queries(boolean)
    return queries[0] if queries else ""


def core_source_parts(boolean: str) -> list[str]:
    """The queries CORE receives instead of `core_source_query` when a block of the strategy
    holds a nested group (« A OR (B AND C) »), which CORE would read as that group alone:
    one flat query per alternative, their union being the positive strategy. [] when one
    query is enough. PURE."""
    queries = _core_queries(boolean)
    return queries if len(queries) > 1 else []


def _boolean_to_epmc(ast, top: bool = True) -> str | None:
    """AST booléen → la syntaxe d'Europe PMC : celle des autres API (`_boolean_to_generic`),
    mais un MOT tronqué garde son étoile, qu'Europe PMC applique (« transmiss* »), et une
    PHRASE n'en porte jamais. Mesuré sur son API le 5 novembre 2026 : « "household
    contact*" » rend 6 076 notices, exactement « "household contact" », quand « "household
    contacts" » en rend 14 078 : l'étoile d'une phrase est ignorée, et elle alourdit la
    requête que leur moteur doit finir en dix secondes (cf. EPMC_MAX_QUERY_CHARS).
    Les exclusions restent (« AND NOT »). PUR/testable."""
    if ast is None:
        return None
    typ = ast[0]
    if typ == "term":
        _t = _api_phrase(ast[1])
        if not _t:
            return None
        if _api_needs_quotes(_t):
            return f'"{_t}"'
        trunc = (getattr(ast[1], "raw", "") or str(ast[1])).endswith("*")
        return f"{_t}*" if trunc else _t
    if typ == "not":
        inner = _boolean_to_epmc(ast[1], top=False)
        return f"NOT {inner}" if inner else None
    if typ in ("and", "or"):
        parts = [_boolean_to_epmc(c, top=False) for c in ast[1]]
        if any(p is None for p in parts):
            return None
        body = (" AND " if typ == "and" else " OR ").join(parts)
        return body if top else "(" + body + ")"
    return None


def _boolean_to_pubmed_tiab(ast, top: bool = True) -> str | None:
    """The boolean as PubMed reads it on titles and abstracts: every term carries `[tiab]`, a
    truncation kept (PubMed reads it in a word and in a tagged phrase). Without a tag PubMed
    searches all fields and maps each term to its headings and their variants. None when a
    term cannot be written. PURE."""
    if ast is None:
        return None
    typ = ast[0]
    if typ == "term":
        _t = _api_phrase(ast[1])
        if not _t:
            return None
        star = "*" if (getattr(ast[1], "raw", "") or str(ast[1])).endswith("*") else ""
        return f'"{_t}{star}"[tiab]' if _api_needs_quotes(_t) else f"{_t}{star}[tiab]"
    if typ == "not":
        inner = _boolean_to_pubmed_tiab(ast[1], top=False)
        return f"NOT {inner}" if inner else None
    if typ in ("and", "or"):
        parts = [_boolean_to_pubmed_tiab(c, top=False) for c in ast[1]]
        if any(p is None for p in parts):
            return None
        # PubMed reads « a AND NOT b » as « a NOT b ».
        body = (" AND " if typ == "and" else " OR ").join(parts).replace(" AND NOT ", " NOT ")
        return body if top else "(" + body + ")"
    return None


def pubmed_title_abstract(boolean: str) -> str:
    """The general strategy for PubMed, on titles and abstracts (`_boolean_to_pubmed_tiab`).
    "" when it is not a boolean or cannot be rendered. PURE."""
    portable = " ".join(_strip_field_tags(boolean or "").split())
    if not (portable and _looks_boolean(portable)):
        return ""
    try:
        ast = _positive_boolean(_parse_boolean_ast(_tokenize_boolean(portable)), keep_not=True)
    except Exception:                                        # noqa: BLE001 - no such form then
        return ""
    return (_boolean_to_pubmed_tiab(ast) or "") if ast is not None else ""


def _clean_boolean(portable: str) -> str:
    """Le booléen ENTIER, exclusions comprises, dans la syntaxe propre que les API
    acceptent dans une URL : AND/OR/NOT en capitales, phrases entre guillemets, un seul
    espace, pas d'étoile. "" si rien n'en sort.

    Mesuré sur le scénario HPAI_last de production : OpenAlex et DOAJ ont répondu 400 au
    booléen portable brut (« ( "Occupational Exposure" OR "occupational*" OR "farm
    worker*" ... »), pendant que CORE et ClinicalTrials.gov l'acceptaient ; la requête de
    contrôle, sans troncature, passait chez les quatre. L'étoile de troncature n'a pas de
    sens pour ces moteurs, qui racinisent ; elle part, et le reste est rendu depuis
    l'arbre, pas recopié. PUR/testable."""
    try:
        ast = _positive_boolean(_parse_boolean_ast(_tokenize_boolean(portable or "")), keep_not=True)
    except Exception:                                    # noqa: BLE001
        return ""
    return (_boolean_to_generic(ast) or "") if ast is not None else ""


#: OpenAIRE (Graph API v2) refuse toute recherche de plus de QUATRE opérateurs logiques :
#: « Too many logical operators found. Max allowed is 4 », mesuré en production avec la
#: sonde /sources/health : 48 opérateurs sur la requête recommandée, 52 sur la requête
#: HPAI réduite, 95 sur la requête HPAI entière, 400 à chaque fois. Depuis la migration
#: vers cette API, OpenAIRE ne répondait donc qu'aux requêtes sans booléen.
OPENAIRE_MAX_OPERATORS = 4

#: DOAJ sert la première page d'un booléen long et répond 502 à toutes les suivantes,
#: quelle que soit la taille de page. Mesuré depuis le serveur de production sur la
#: requête du scénario HPAI_last : 894 caractères propres, page 2 en 502 (en 100 comme en
#: 10 par page) ; la même requête réduite à 796 caractères pagine normalement, comme la
#: requête de contrôle de 372 caractères et toute requête courte. La limite est prise
#: sous le plus long qui passe, avec de la marge.
DOAJ_MAX_QUERY_CHARS = 700


def _count_operators(rendered: str) -> int:
    """Les opérateurs d'une requête rendue. Les termes sont en minuscules (tokenisation),
    donc un « AND », un « OR » ou un « NOT » en capitales ne vient que des compilateurs.
    Le NOT compte aussi : la requête réduite n'en porte jamais, mais un morceau du booléen
    découpé (`_split_boolean`) garde ses exclusions, et OpenAIRE les compte."""
    return rendered.count(" AND ") + rendered.count(" OR ") + len(re.findall(r"\bNOT ", rendered))


#: La limite d'URL des API qui reçoivent le booléen dans un GET (OpenAlex,
#: ClinicalTrials.gov, arXiv, OpenAIRE), mesurée sur la requête ENCODÉE et non en
#: caractères : les guillemets, les parenthèses et les deux-points y prennent trois
#: octets chacun, et c'est l'URL encodée que les serveurs et les proxys refusent. La
#: même marge que le passage d'eutils en POST (sources._NCBI_POST_ABOVE) : sous les
#: 2 000 caractères d'URL où les requêtes cessent d'être sûres, une fois l'adresse et
#: les autres paramètres comptés.
URL_QUERY_MAX_ENCODED = 1800
#: Semantic Scholar's bulk query rides in a URL exactly like OpenAlex's, and nothing
#: measured it: every other source weighed its query against a limit and shortened or split
#: it, this one rendered the whole tree and sent it. The longest T2.4 string, COVID exposure
#: at 4,519 characters, came back 400 Bad Request, and the source contributed nothing to a
#: 27,405 article corpus. Measured on the encoded form, as the others are.
S2_MAX_QUERY_ENCODED = 1800


def _url_encoded_len(query: str) -> int:
    """La longueur d'une requête une fois encodée dans une URL (comme `requests` le fait)."""
    import urllib.parse as _up
    return len(_up.quote_plus(query or ""))


def _shorten_boolean(portable: str, limit: int = 1200, render=None,
                     max_operators: int | None = None, measure=None) -> str:
    """La requête RÉDUITE : le même booléen, sans exclusions, chaque bloc OU tronqué à ses
    premiers termes jusqu'à tenir sous `limit` caractères (et, si `max_operators` est
    donné, sous ce nombre d'opérateurs : OpenAIRE n'en accepte que quatre). "" si rien
    ne tient.

    Au-delà de la limite d'URL (1 200 caractères portables), cinq sources recevaient huit
    mots-clés sans structure, et chaque moteur en faisait autre chose. Mesuré sur le
    premier run de production après #326 : arXiv et CORE lisaient le sac de mots en OU
    (2 000 notices chacun, sur « exposure » ou « virus », toutes hors requête) ; OpenAlex,
    DOAJ et ClinicalTrials.gov le lisaient en ET de huit mots dont des variantes qui
    s'excluent (« h5n1 » ET « h7n9 »). Le ET entre les concepts est ce qui dit de quoi
    parle la revue : il est gardé ; c'est la largeur des synonymes qui est sacrifiée.
    `render` est le compilateur de la cible (générique par défaut, arXiv sinon), parce que
    la longueur se mesure dans la syntaxe envoyée ; `measure` la mesure (en caractères par
    défaut, `_url_encoded_len` pour une limite d'URL). PUR/testable."""
    render = render or _boolean_to_generic
    measure = measure or len
    try:
        ast = _positive_boolean(_parse_boolean_ast(_tokenize_boolean(portable or "")))
    except Exception:                                    # noqa: BLE001
        return ""
    if ast is None:
        return ""
    for keep in range(_or_width(ast), 0, -1):
        out = render(_truncate_or_groups(ast, keep))
        if not out or measure(out) > limit:
            continue
        if max_operators is not None and _count_operators(out) > max_operators:
            continue
        return out
    return ""


#: Au-delà, une stratégie découpée serait une rafale de requêtes pour une seule source :
#: on garde alors sa requête réduite, et la carte le dit comme avant.
SPLIT_MAX_PARTS = 16

#: OpenAlex refuse (400) une requête de trop d'opérateurs, même courte : sur la stratégie
#: exposition/transmission du scénario T2.4 HPAI, découpée en quatre morceaux à la limite
#: d'URL, celui de 60 opérateurs (1 548 caractères) a été refusé et les trois autres (23 à
#: 47 opérateurs) sont passés. La borne est prise sous le plus grand qui passe, avec de la
#: marge ; un morceau refusé quand même est coupé en deux et relancé (`_bisect_boolean`).
OPENALEX_MAX_OPERATORS = 40
#: Les morceaux d'OpenAlex, bornés en opérateurs, sont plus nombreux que ceux d'une simple
#: limite d'URL.
OPENALEX_SPLIT_MAX_PARTS = 24
#: Combien de fois un morceau refusé est recoupé en deux : 60 opérateurs en 8 morceaux d'environ
#: 8 au bout de trois coupes, et un refus qui tient à autre chose (un filtre) n'insiste pas.
OPENALEX_BISECT_DEPTH = 3

#: Europe PMC answers 503 ("Search service is temporarily unavailable") after about ten
#: seconds when its engine cannot finish a query, in a URL as in a POST body. Measured on 5
#: November 2026 with review strategies shaped like the partners' (PubMed tags stripped,
#: about a hundred terms, truncations): 4,421 characters answered, 4,725 did not, and with
#: wildcards left inside phrases the limit fell under 3,700; under load the same 1,600
#: character strategy answered once and failed once. That is why the MPOX and Ebola
#: scenarios read `europepmc: 0` and `preprints: 0`. A strategy longer than this is sent
#: in parts whose union is the strategy (`europepmc_source_parts`), and a part Europe PMC
#: still cannot finish is halved at search time (`EPMC_BISECT_DEPTH`).
EPMC_MAX_QUERY_CHARS = 1500
#: More parts than the URL-carried sources: a review strategy of four concept blocks splits
#: into eight parts at this length.
EPMC_SPLIT_MAX_PARTS = 24
#: How many times a part that Europe PMC cannot finish (a 5xx or a timeout at its first
#: page, after the retries) is halved and asked again.
EPMC_BISECT_DEPTH = 2


def _halves(children: list) -> list:
    """Deux moitiés d'une liste de termes OU, chacune un nœud (un terme seul reste lui-même)."""
    mid = len(children) // 2
    return [h[0] if len(h) == 1 else ("or", h) for h in (children[:mid], children[mid:])]


def _split_node_once(node, render) -> list | None:
    """Le nœud en DEUX morceaux dont l'union est le nœud, par la distributivité : un OU coupé
    en deux, ou sous un ET le plus large de ses blocs OU coupé en deux. None si rien ne se
    coupe (un terme seul, ou un ET sans bloc OU de plus d'un terme)."""
    if not isinstance(node, tuple) or node[0] not in ("and", "or"):
        return None
    kids = list(node[1])
    if node[0] == "or":
        return _halves(kids) if len(kids) >= 2 else None
    ors = [i for i, k in enumerate(kids) if isinstance(k, tuple) and k[0] == "or" and len(k[1]) > 1]
    if not ors:
        return None
    widest = max(ors, key=lambda i: len(render(kids[i]) or ""))
    return [("and", kids[:widest] + [half] + kids[widest + 1:]) for half in _halves(list(kids[widest][1]))]


def _bisect_boolean(query: str, render=None) -> list[str]:
    """Une requête booléenne en DEUX dont l'union est la requête, exclusions gardées sur les
    deux : ce qu'on relance quand une source refuse un morceau. [] si rien ne se coupe.
    PUR/testable."""
    render = render or _boolean_to_generic
    try:
        ast = _positive_boolean(_parse_boolean_ast(_tokenize_boolean(query or "")), keep_not=True)
    except Exception:                                    # noqa: BLE001
        return []
    pieces = _split_node_once(ast, render) if ast is not None else None
    if not pieces:
        return []
    out = [render(p) for p in pieces]
    return out if all(out) else []


def _split_boolean(portable: str, limit: int, render=None,
                   max_parts: int = SPLIT_MAX_PARTS, measure=None,
                   max_operators: int | None = None) -> list[str]:
    """Le booléen ENTIER en plusieurs requêtes courtes dont l'UNION est le booléen.

    La requête réduite (`_shorten_boolean`) tient sous la limite en retirant des
    synonymes : DOAJ recevait ainsi 428 notices là où le booléen entier en annonce 514,
    parce qu'elle ne pagine pas une requête de plus de DOAJ_MAX_QUERY_CHARS caractères.
    Pour une recherche exhaustive, on garde tous les termes et on découpe à la place.

    La règle est la distributivité : (A1 OU A2) ET B = (A1 ET B) OU (A2 ET B). Un bloc OU
    trop long est coupé en deux, sous un ET le plus large de ses blocs OU est coupé en
    deux, et ainsi de suite jusqu'à ce que chaque morceau tienne. Les exclusions restent
    attachées à chaque morceau, donc l'union est exactement le booléen. [] si un terme
    seul ne tient pas, ou s'il faudrait plus de `max_parts` requêtes.

    `measure` mesure un morceau (caractères par défaut, `_url_encoded_len` pour une limite
    d'URL) ; `max_operators` borne en plus ses opérateurs (OpenAIRE : quatre). PUR/testable."""
    render = render or _boolean_to_generic
    measure = measure or len
    try:
        ast = _positive_boolean(_parse_boolean_ast(_tokenize_boolean(portable or "")), keep_not=True)
    except Exception:                                    # noqa: BLE001
        return []
    if ast is None:
        return []

    def _fits(node) -> bool:
        out = render(node)
        return (bool(out) and measure(out) <= limit
                and (max_operators is None or _count_operators(out) <= max_operators))

    def _split(node) -> list | None:
        if _fits(node):
            return [node]
        pieces = _split_node_once(node, render)      # None : un terme seul trop long
        if pieces is None:
            return None
        out: list = []
        for piece in pieces:
            sub = _split(piece)
            if sub is None:
                return None
            out.extend(sub)
            if len(out) > max_parts:
                return None
        return out

    nodes = _split(ast)
    if not nodes or len(nodes) > max_parts:
        return []
    return [render(n) for n in nodes]


# ─────────────────────────────────────────────────────────────────────────────
# Search (Hybride & Vectorielle pgvector)
# ─────────────────────────────────────────────────────────────────────────────

#: La borne des correspondances locales lues pour définir un corpus. Un LIMIT sans ORDER
#: BY : atteinte, la liste serait un sous-ensemble arbitraire. La bibliothèque compte
#: environ 494 000 documents : la borne est latente, et elle est DITE quand elle mord.
LOCAL_MATCH_LIMIT = 500_000


class _MatchIds(list):
    """Les identifiants d'une correspondance locale ; `capped` : la borne a été atteinte."""
    capped: bool = False


def _search_local_doc_ids(
    query: str,
    mode: str,
    filters: dict,
    limit: int = 10_000,
    threshold: float = 0.45,
) -> list[str]:
    """Run the same local-DB search logic as /search and return matching doc IDs.

    Used by the pipeline to link already-ingested docs to a new scenario
    without re-querying external APIs.
    """
    where_sql, where_params = _build_where(filters)

    openai_key = os.getenv("OPENAI_API_KEY")
    use_vector = mode in ("semantic", "hybrid") and bool(openai_key)

    query_embedding = None
    if use_vector:
        try:
            from llm_usage import MeteredOpenAI as OpenAI
            client = OpenAI(api_key=openai_key, timeout=90.0)
            query_embedding = client.embeddings.create(
                input=[query.replace("\n", " ").strip()],
                model=_model("embedding"),
            ).data[0].embedding
        except Exception as e:
            logger.error(f"_search_local_doc_ids embedding error: {e}")
            use_vector = False

    params: dict[str, Any] = {**where_params, "limit": limit}

    _fts = False
    _ast = None
    if mode == "boolean":
        _ast = _parse_boolean_ast(_tokenize_boolean(query))
        _fts = _lex.use_fts()
        if _fts:
            # Plein texte : UN tsquery pour toute l'expression, évalué dans l'index GIN
            # de document_search - sémantique PAR DOCUMENT, comme le chemin LIKE
            # (cf. lexical_search.py). Un AST vide → FALSE : aucune correspondance.
            any_match_sql = _lex.match_sql(_ast, params) or "FALSE"
        else:
            any_match_sql = _boolean_ast_to_sql(_ast, params) or "FALSE"
    else:
        raw_terms = [t.strip() for t in re.split(r"\s+", query.lower()) if t.strip()]
        query_terms = [re.sub(r"[^a-zA-Z0-9\-_]", "", t) for t in raw_terms if re.sub(r"[^a-zA-Z0-9\-_]", "", t)]
        like_clauses: list[str] = []
        for i, term in enumerate(query_terms):
            key = f"lsd_term_{i}"
            params[key] = f"%{_like_escape(term)}%"
            like_clauses.append(
                f"(LOWER(COALESCE(d.title,'')) LIKE :{key} {LIKE_ESCAPE_SQL}"
                f" OR LOWER(COALESCE(d.abstract,'')) LIKE :{key} {LIKE_ESCAPE_SQL}"
                f" OR LOWER(COALESCE(c.content,'')) LIKE :{key} {LIKE_ESCAPE_SQL})"
            )
        any_match_sql = " OR ".join(like_clauses) if like_clauses else "TRUE"

    # Un document SANS résumé correspond lui aussi, sur son titre (et son texte intégral
    # s'il en a un) : la condition « résumé d'au moins 30 caractères » qui suivait chaque
    # correspondance écartait de la bibliothèque tout article sans résumé, même dont le
    # titre portait la requête. Il entre au corpus signalé (scenario_store.has_abstract_sql),
    # hors du sous-ensemble pertinent tant qu'un relecteur ne l'inclut pas à la main.
    if use_vector:
        params["q_emb"] = str(query_embedding)
        params["threshold"] = threshold
        sql = text(f"""
            SELECT DISTINCT d.id
            FROM document_chunk c
            JOIN literature_document d ON d.id = c.document_id
            WHERE c.embedding IS NOT NULL
              AND (1 - (c.embedding <=> CAST(:q_emb AS vector))) > :threshold
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
              {where_sql}
            LIMIT :limit
        """)
    elif mode == "boolean" and _fts:
        # Plein texte : un seul balayage d'index GIN sur document_search, puis jointure
        # par clé primaire pour les filtres (doublons, facettes). Mêmes filtres externes
        # que le chemin LIKE ci-dessous → même définition du corpus, seule la
        # correspondance des termes change (cf. lexical_search.py).
        sql = text(f"""
            SELECT d.id
            FROM document_search s
            JOIN literature_document d ON d.id = s.document_id
            WHERE ({any_match_sql})
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
              {where_sql}
            LIMIT :limit
        """)
    elif mode == "boolean":
        # Chemin LIKE/trigramme : REPLI tant que document_search n'est pas rempli
        # (ou LEXICAL_SEARCH_ENGINE=like). Lent - 55 à 240 s par requête sur le corpus
        # de production - mais correct.
        # PERF : le match booléen est PAR DOCUMENT - `any_match_sql` n'apparie que
        # d.title / d.abstract + un EXISTS corrélé sur document_chunk ; il ne référence
        # PAS le chunk joint `c`. Piloter la requête depuis literature_document (~207k
        # lignes) au lieu de document_chunk (souvent 1M+ lignes, multipliées par doc
        # puis dédupliquées par DISTINCT) renvoie EXACTEMENT le même ensemble d'IDs en
        # balayant 5-10× moins de lignes - cause majeure de la lenteur de la recherche
        # locale et de la reconstruction du corpus (exécutée une fois PAR sous-requête).
        sql = text(f"""
            SELECT d.id
            FROM literature_document d
            WHERE ({any_match_sql})
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
              {where_sql}
            LIMIT :limit
        """)
    else:
        # Mode mots-clés : `any_match_sql` référence c.content → la jointure au chunk
        # est nécessaire (DISTINCT dédoublonne les docs à plusieurs chunks matchés).
        sql = text(f"""
            SELECT DISTINCT d.id
            FROM document_chunk c
            JOIN literature_document d ON d.id = c.document_id
            WHERE ({any_match_sql})
              AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
              {where_sql}
            LIMIT :limit
        """)

    import time as _time_ls
    _t0 = _time_ls.perf_counter()
    with engine.connect() as conn:
        ids = _MatchIds(conn.execute(sql, params).scalars().all())
    # Un LIMIT sans ORDER BY : atteint, la liste est un sous-ensemble ARBITRAIRE des
    # correspondances. Rien ne le disait ; le journal le dit, et la liste le porte
    # (`capped`) pour que l'appelant le dise dans sa réponse.
    ids.capped = bool(limit) and len(ids) >= int(limit)
    if ids.capped:
        logger.warning(f"lexical search: the limit of {limit} matches was reached - the list "
                       f"is an arbitrary subset of the matches - {query[:100]!r}")
    if mode == "boolean":
        # Une ligne par recherche, avec le moteur utilisé : c'est ce que l'on cherche
        # dans le journal quand « la recherche locale est lente ».
        logger.info(f"lexical search [{'fts' if _fts else 'like'}] {len(ids)} docs in "
                    f"{(_time_ls.perf_counter() - _t0) * 1000:.0f} ms - {query[:100]!r}")
        if _fts:
            _ignored = _lex.stopword_terms(_lex.ast_terms(_ast))
            if _ignored:
                logger.warning(f"lexical search: terms made only of stop words were "
                               f"ignored by PostgreSQL: {_ignored} - {query[:100]!r}")
    return ids


# Limite de récupération par source live (PubMed, OpenAlex, …). Appliquée à l'identique
# à la recherche ET à la construction du corpus. Réglable via l'env LIVE_MAX_PER_SOURCE :
# la mettre très haut (p. ex. 100000) « retire » le plafond - la vraie borne devient alors
# le budget temps (POPULATE_FEDERATION_BUDGET). ⚠ multiplier ce plafond multiplie les
# appels API (risque de 429 PubMed/S2) ET le coût d'embedding OpenAI de CHAQUE recherche.
try:
    LIVE_MAX_PER_SOURCE = int(os.getenv("LIVE_MAX_PER_SOURCE", "2000"))
except (TypeError, ValueError):
    LIVE_MAX_PER_SOURCE = 2000

# Le plafond des passages CLASSÉS PAR PERTINENCE : Crossref, qui ne cherche que des
# mots-clés (2,6 millions de réponses sur la question HPAI, une queue de bruit), et le
# passage « meilleures correspondances en texte intégral » d'OpenAlex. Il ne suit PAS
# LIVE_MAX_PER_SOURCE : mis très haut pour lever le plafond d'une recherche standard, ce
# dernier faisait paginer ces deux passages jusqu'au refus de l'API (400 au-delà de
# 10 000 résultats paginés par décalage ou par numéro de page), et le passage d'OpenAlex
# versait au corpus des milliers d'articles qui ne répondent au booléen que dans leur
# texte intégral. Jamais au-delà de 10 000, la borne de ces API.
def ranked_pass_max_from_env() -> int:
    """RANKED_PASS_MAX tel que l'environnement le donne, lu à l'appel (2 000 par défaut ou
    illisible, jamais au-delà de 10 000) : la constante ci-dessous le lit une fois, à
    l'import, et un test le lit sans recharger le module."""
    try:
        return max(1, min(int(os.getenv("RANKED_PASS_MAX", "2000")), 10000))
    except (TypeError, ValueError):
        return 2000


RANKED_PASS_MAX = ranked_pass_max_from_env()

# Le plafond d'une recherche EXHAUSTIVE, par base appariant le booléen. Ce n'est pas un
# échantillon : c'est un garde-fou, assez haut pour qu'aucune base ne soit coupée sur une
# question de revue (Europe PMC rend 13 810 notices sur la question HPAI, toutes
# récupérées), assez bas pour qu'une stratégie écrite trop large ne verse pas un index
# entier dans la bibliothèque. Une base qui le dépasse est dite « plafonnée » sur la carte.
try:
    EXHAUSTIVE_MAX_PER_SOURCE = int(os.getenv("EXHAUSTIVE_MAX_PER_SOURCE", "20000"))
except (TypeError, ValueError):
    EXHAUSTIVE_MAX_PER_SOURCE = 20000


def _boolean_corpus_ids(boolean_query: str, filters: dict) -> list:
    """LA source de vérité de l'appartenance au corpus : les documents de la base
    locale qui correspondent à la requête booléenne. Recherche et corpus utilisent
    EXACTEMENT ce helper → le compteur de la recherche == la taille du corpus.
    `capped` sur la liste rendue : LOCAL_MATCH_LIMIT a été atteinte."""
    return _search_local_doc_ids(boolean_query, "boolean", filters, limit=LOCAL_MATCH_LIMIT)


def _looks_boolean(text: str) -> bool:
    """Le texte utilise-t-il une SYNTAXE booléenne (→ utilisé tel quel) plutôt que du
    langage naturel (→ traduit) ? Signaux : opérateurs AND/OR/NOT en MAJUSCULES, tags
    de champ ([dp], [tiab], [mesh]…), guillemets doubles appariés, ou parenthèses.
    Pur/déterministe - le même heuristique est reflété côté client (App.tsx:looksBoolean)."""
    if not text:
        return False
    t = text.strip()
    if re.search(r"\[(dp|tiab|ti|ab|mesh|majr|au|tw|la|pt)\]", t, re.IGNORECASE):
        return True
    if re.search(r"\b(AND|OR|NOT)\b", t):          # opérateurs en MAJUSCULES uniquement
        return True
    if t.count('"') >= 2:                           # au moins une phrase entre guillemets
        return True
    if "(" in t and ")" in t:                       # expression groupée
        return True
    return False


def _normalize_sub_queries(sub_queries: Any) -> list[dict]:
    """Nettoie une liste de sous-requêtes : ne garde que les entrées {kind,text} au
    texte non vide. Le `kind` explicite (boolean|natural) est respecté (override
    utilisateur) ; sinon (auto|absent|invalide) il est DÉTECTÉ par _looks_boolean -
    l'utilisateur n'a donc plus à taguer chaque sous-requête. Renvoie [] si aucune."""
    out: list[dict] = []
    if not isinstance(sub_queries, list):
        return out
    for sq in sub_queries:
        if not isinstance(sq, dict):
            continue
        _text = (sq.get("text") or "").strip()
        if not _text:
            continue
        _raw_kind = sq.get("kind")
        if _raw_kind in ("boolean", "natural"):
            _kind = _raw_kind                                      # override explicite
        else:
            _kind = "boolean" if _looks_boolean(_text) else "natural"   # auto-détection
        _raw_op = sq.get("op")
        _op = _raw_op if _raw_op in ("and", "or") else None        # combinateur PAR facette
        out.append({"kind": _kind, "text": _text, "op": _op})
    return out


def _facet_ops(facets: list[dict], combinator: str) -> list[str]:
    """Opérateur EFFECTIF de chaque facette à partir de la 2e ('and'|'or') : l'op porté
    par la facette, sinon le `combinator` global ('intersection'→'and', sinon 'or').
    Une seule source de vérité pour le fold, la règle d'union des sources natives,
    et l'expression affichée."""
    default_op = "and" if combinator == "intersection" else "or"
    out: list[str] = []
    for f in facets[1:]:
        op = f.get("op") if isinstance(f, dict) else None
        out.append(op if op in ("and", "or") else default_op)
    return out


def _facets_intersect(facets: list[dict], combinator: str) -> bool:
    """True dès qu'UNE facette est INTERSECTÉE (ET) avec le résultat courant. Dans ce
    cas un document qui ne correspond qu'à la requête principale n'appartient PAS
    forcément au corpus - les enregistrements booléens-natifs des sources live (qui
    n'ont vu que la requête principale) ne doivent donc pas être unis d'office."""
    return "and" in _facet_ops(facets, combinator)


def _combined_query_text(query: str | None, sub_queries: Any, combinator: str | None) -> str:
    """Expression lisible de la recherche COMPLÈTE : requête principale + sous-requêtes
    avec leurs opérateurs, parenthésée selon le fold gauche→droite réellement appliqué
    (« (A) AND (B) », « ((A) OR (B)) AND (C) »). Mono-requête → la requête telle quelle.
    C'est ce texte qui doit apparaître partout où la recherche est montrée (nom par
    défaut, carte, en-tête, onglet Stratégie) - la colonne `query` ne porte que la
    facette principale, d'où un « ET » invisible auparavant."""
    clean = _normalize_sub_queries(sub_queries)
    if len(clean) < 2:
        return (query or "").strip()
    expr = clean[0]["text"]
    for facet, op in zip(clean[1:], _facet_ops(clean, combinator or "union"), strict=True):
        expr = f"({expr}) {op.upper()} ({facet['text']})"
    return expr


#: La longueur au-delà de laquelle une facette OU n'élargit plus le booléen fédéré. Les
#: sources à limite d'URL reçoivent leur propre forme (réduite, ou découpée en recherche
#: exhaustive), PubMed reçoit le sien en POST et CORE dans un corps JSON : la borne qui
#: reste est celle d'Europe PMC et de Semantic Scholar, qui reçoivent le booléen entier
#: dans un GET. La requête HPAI de production (3 075 caractères) y passe ; 4 000 laisse
#: une facette s'y ajouter, sous les 8 Ko d'URL que ces serveurs acceptent une fois encodé.
#: Une facette ET n'y est pas soumise (cf. `_fold_facets_for_federation`).
FACET_WIDEN_MAX_CHARS = 4000


def _fold_facets_for_federation(boolean: str, pubmed_q: str, sub_queries: Any, combinator: str | None,
                                translate=None, max_len: int = FACET_WIDEN_MAX_CHARS,
                                max_pubmed_len: int | None = None,
                                skipped: list | None = None,
                                untranslated: list | None = None) -> tuple[str, str, int]:
    """Les requêtes envoyées aux sources LIVE pour une recherche multi-facettes : le booléen
    principal plié avec CHAQUE facette, de gauche à droite et avec l'opérateur de chacune,
    le fold même que la recherche applique et que l'écran montre (`_combined_query_text`,
    `_fold_facet_sets`) : « ((principal) AND (facette 2)) OR (facette 3) ».

    Facette OU : la fédération n'interrogeait que la requête PRINCIPALE, et une facette OU
    ne trouvait que ce que la base locale contenait déjà. Elle élargit le booléen, borné
    par `max_len` (celle des sources qui le reçoivent entier dans une URL) ; PubMed ne
    l'est pas (POST au-delà de la limite d'URL, cf. sources._ncbi_get), sauf
    `max_pubmed_len` explicite. Une facette OU qui ne tient pas reste hors de la
    fédération : son texte est ajouté à `skipped`, que la recherche enregistre et que la
    carte PRISMA nomme.

    Facette ET : elle était laissée au ré-appariement local, sur l'idée que ses résultats
    sont un sous-ensemble de ceux du principal. C'est vrai du corpus, pas de ce que les
    bases RENDENT sous leur plafond. Mesuré en production sur la revue MPOX de l'ISS
    (quatre facettes jointes par ET, la première sur la perception du risque) : 184 790
    notices rapatriées, chaque base tronquée à son plafond sur la seule première facette,
    163 913 écartées au ré-appariement, 566 gardées. Le rappel sur MPOX dépendait de ce que
    le plafond avait laissé passer. Une facette ET est donc TOUJOURS pliée, sans borne de
    longueur : elle rétrécit la requête, et la machinerie de chaque source garde chaque
    conjoint (`_shorten_boolean` raccourcit les blocs OU, `_split_boolean` les découpe, le
    sac de mots prend un mot de chaque conjonction à tour de rôle). Les notices des bases
    restent ré-appariées localement (`_facets_intersect`) : l'appartenance au corpus ne
    change pas, seul ce qui est rapatrié devient la recherche entière.

    Chaque partie est pliée telle que la recherche la LIT (`_boolean_as_read`) : une
    parenthèse orpheline dans le principal ne doit pas fermer la parenthèse qui l'entoure.
    PubMed reçoit une facette booléenne telle que saisie, tags de champ compris, comme il
    reçoit le principal ; les autres bases sa forme portable.

    Une facette naturelle est traduite via `translate` (par défaut
    _generate_search_strategy) ; sans traduction utilisable, son texte est utilisé tel
    quel. Quand `untranslated` est donnée, une facette naturelle que `translate` rend None
    (seul le modèle la traduirait : le plan et le panneau en direct ne lisent que le
    cache, cf. `_federated_queries`) reste hors du pli et son texte y est ajouté, au lieu
    d'être envoyée brute sous une forme que la recherche n'enverra pas. Renvoie (booléen,
    requête PubMed, nb de facettes pliées)."""
    clean = _normalize_sub_queries(sub_queries)
    if len(clean) < 2:
        return boolean, pubmed_q, 0
    translate = translate or _generate_search_strategy
    added = 0
    for facet, op in zip(clean[1:], _facet_ops(clean, combinator or "union"), strict=True):
        fb = facet["text"]
        fp = _boolean_as_read(fb) if facet["kind"] == "boolean" else None
        if facet["kind"] != "boolean":
            try:
                gen = translate(facet["text"])
                if gen is None and untranslated is not None:
                    untranslated.append(facet["text"])
                    continue
                if isinstance(gen, dict) and gen.get("general") and not _strategy_is_degraded(gen, facet["text"]):
                    fb, fp = gen["general"], gen.get("pubmed")
            except Exception as _e:                      # noqa: BLE001 - repli texte brut
                logger.warning(f"facette « {facet['text'][:60]} » : traduction échouée ({_e}) ; texte brut")
        portable = _portable_boolean(fb) or fb
        main = _boolean_as_read(boolean)
        if portable in main:
            continue
        word = op.upper()
        new_bool = f"({main}) {word} ({portable})"
        # PubMed's part of the facet. A facet the reviewer typed as a boolean goes as typed.
        # A natural facet goes as the model translated it for PubMed, OR its title-abstract form:
        # the recall fix of `pubmed_source_query`, applied to the part the MODEL wrote only,
        # since a reviewer's main strategy is no longer widened as a whole.
        fpub = fp or portable
        _tiab = pubmed_title_abstract(portable)
        if facet["kind"] != "boolean" and fp and portable not in fp and _tiab and _tiab not in fp:
            fpub = f"({fp}) OR ({_tiab})"
        new_pub = (f"({_boolean_as_read(pubmed_q)}) {word} ({fpub})" if pubmed_q else fpub)
        if op == "or" and (len(new_bool) > max_len
                           or (max_pubmed_len is not None and len(new_pub) > max_pubmed_len)):
            logger.warning(f"facette OU « {facet['text'][:60]} » ignorée pour la fédération live : requête trop longue")
            if skipped is not None:
                skipped.append(facet["text"])
            continue
        boolean, pubmed_q, added = new_bool, new_pub, added + 1
    return boolean, pubmed_q, added


def _fold_facet_sets(id_sets: list[set], facets: list[dict], combinator: str) -> set:
    """Combine les ensembles d'IDs des facettes de GAUCHE À DROITE : la facette 0
    (requête principale) est la base ; chaque facette suivante est UNIE (op='or') ou
    INTERSECTÉE (op='and') selon SON propre opérateur. Un op absent retombe sur le
    `combinator` global ('intersection'→'and', sinon 'or'). Quand tous les opérateurs
    sont uniformes, le résultat est IDENTIQUE à l'ancien tout-union / tout-intersection
    (le fold gauche→droite de ∪ ou ∩ = ∪/∩ de tous). Permet « principale OU #1 ET #2 »."""
    if not id_sets:
        return set()
    default_op = "and" if combinator == "intersection" else "or"
    out = set(id_sets[0])
    for i in range(1, len(id_sets)):
        op = (facets[i].get("op") if i < len(facets) else None) or default_op
        if op == "and":
            out &= id_sets[i]
        else:
            out |= id_sets[i]
    return out


def _multi_query_corpus_ids(sub_queries: list[dict], combinator: str, filters: dict) -> list:
    """Appartenance au corpus pour une recherche MULTI-sous-requêtes.

    Chaque sous-requête produit un ENSEMBLE d'IDs de documents de la base locale
    par correspondance LEXICALE (booléenne) - EXACTEMENT comme la recherche
    mono-requête (_boolean_corpus_ids) et comme le documente l'étape de populate :
      - kind="boolean" → la requête est utilisée telle quelle (AND/OR/NOT),
      - kind="natural" → elle est d'abord TRADUITE en booléen (_generate_search_strategy,
        déterministe : seed=42, avec expansion de synonymes), puis matchée en booléen.

    Le seuil sémantique N'INTERVIENT JAMAIS dans l'appartenance au corpus : il ne
    sert qu'EN AVAL (page scénario, _get_above_threshold_articles) à sélectionner le
    sous-ensemble PERTINENT parmi le corpus. Un corpus défini lexicalement reste
    reproductible et auditable (exigence revue systématique) ; le score sémantique
    classe/priorise ensuite, sans jamais retirer d'article du corpus.

    Les ensembles sont combinés par UNION (OU) ou INTERSECTION (ET) puis dédupliqués
    (ce sont des ensembles)."""
    clean = _normalize_sub_queries(sub_queries)
    id_sets: list[set] = []
    capped = False
    for sq in clean:
        if sq["kind"] == "boolean":
            _boolean = sq["text"]
        else:
            # Naturel → booléen, comme une requête naturelle mono-requête. Ainsi
            # l'appartenance reste LEXICALE (pas de seuil sémantique). Repli sur le
            # texte brut si la traduction échoue / clé OpenAI absente (mode dégradé).
            try:
                _gen = _generate_search_strategy(sq["text"])
                _boolean = (_gen.get("general") or sq["text"]) if isinstance(_gen, dict) else sq["text"]
            except Exception as _e:
                logger.warning(f"_multi_query_corpus_ids: traduction naturel→booléen échouée ({_e}) ; repli lexical brut")
                _boolean = sq["text"]
        _ids = _boolean_corpus_ids(_boolean, filters)
        capped = capped or bool(getattr(_ids, "capped", False))
        id_sets.append(set(_ids))
    if not id_sets:
        return _MatchIds()
    # Fold gauche→droite selon l'op PAR facette (défaut = `combinator` global).
    out = _MatchIds(_fold_facet_sets(id_sets, clean, combinator))
    out.capped = capped
    return out


def _set_scenario_corpus(scenario_id: str, ids: list, allow_empty: bool = False,
                         keep: list | None = None, undated: list | None = None) -> int:
    """Fixe le corpus d'un scénario à `ids` (appartenance booléenne) : insère les liens
    manquants et supprime ceux qui n'en font plus partie, SAUF trois sortes de liens.

      - Ceux qui portent la décision d'un relecteur (`reviewer_decision_sql`). La
        suppression était inconditionnelle : une recherche relancée effaçait une inclusion
        à la main avec son motif et ses votes dès que sa requête n'appariait plus
        l'article. Ils restent, et la carte PRISMA les compte (`kept_reviewed_links`).
      - Ceux ajoutés à la main (`added_by_hand_sql` : un fichier déposé par un relecteur,
        api/additions.py, ou une notice ajoutée depuis le panneau de recherche en direct,
        `ingest_live_records`). Même raison : un article qu'une personne a mis dans le
        corpus n'en sort pas parce qu'une requête ne le retrouve pas. La carte les compte
        (`kept_added_links`), sur une ligne qui nomme les deux façons d'en ajouter.
      - Ceux dont le document est dans `keep` : le corpus d'avant une recherche dont la
        fédération n'a pas abouti (une source en échec, ou coupée par le budget de
        temps). Une source qui n'a pas répondu ne dit rien des liens qu'elle aurait
        ramenés : le 12 octobre 2026, Europe PMC répondait 503 pendant une recherche
        exhaustive de HPAI_last, et le corpus est retombé à 8 494 articles au lieu de
        15 000 à 18 000, sans ce que seul son booléen natif apporte (MeSH, synonymes). La
        carte les compte (`kept_previous_links`) et nomme les sources.

    Si `ids` est vide on ne touche à rien (évite de vider le corpus sur un échec
    transitoire), SAUF si allow_empty=True - cas d'une intersection multi-requêtes
    légitimement vide (deux facettes sans document commun), où le corpus DOIT être
    vidé, les deux sortes de liens ci-dessus exceptées.

    Le mouvement que ce gel fait au sous-ensemble pertinent est daté DANS sa transaction
    (`date_own_move`), et c'est le SIEN : les liens qu'il retire de la porte et ceux qu'il
    y pose, lus sur ses propres lignes (`gate_rows_written`). Daté après elle, il se
    perdait quand un redémarrage tombait entre les deux ; comparé à l'empreinte que la
    recherche relevait à son départ, il datait aussi, des minutes plus tard, ce qu'une
    décision ou un score avait déplacé et déjà daté pendant la fédération (revue de
    WP-13). `undated` : le témoin d'une recherche ([False]), passé à [True] quand la date
    n'a pas pu s'écrire, pour son filet (`date_left_undated`)."""
    if not ids and not allow_empty:
        return 0
    with engine.begin() as _c:
        # Un TABLEAU côté serveur, pas une liste de paramètres qui s'étend : la version
        # `NOT IN :ids` expansée fabriquait un paramètre par identifiant, et Postgres
        # refuse au-delà de 65 535. La suppression levait donc sur tout corpus de plus
        # de ~65 000 articles, l'exception était avalée par l'appelant, et la recherche
        # s'annonçait terminée sur un corpus dont les liens obsolètes étaient restés.
        # Même forme que l'INSERT juste en dessous, qui utilisait déjà un tableau.
        _out = gate_rows_written(_c, f"""
            DELETE FROM article_scenarios a
            WHERE a.scenario_id = :sid
              AND NOT (a.document_id = ANY(CAST(:ids AS bigint[])))
              AND NOT (a.document_id = ANY(CAST(:keep AS bigint[])))
              AND NOT {reviewer_decision_sql('a')}
              AND NOT {_added_by_hand_predicate('a')}
        """, {"sid": scenario_id, "ids": list(ids), "keep": [int(k) for k in (keep or [])]})
        _in = 0
        if ids:
            # Insertion en masse (un seul aller-retour) plutôt qu'une requête par
            # document : la (ré)construction du corpus local doit être quasi immédiate.
            # Sans score, un lien posé n'entre dans la porte que sous un seuil nul.
            _in = gate_rows_written(_c, """
                INSERT INTO article_scenarios (document_id, scenario_id, similarity_score)
                SELECT unnest(CAST(:ids AS bigint[])), :sid, NULL
                ON CONFLICT (document_id, scenario_id) DO NOTHING
            """, {"ids": list(ids), "sid": scenario_id})
        # None : la porte n'a pas pu être lue, et l'on date faute de savoir.
        date_own_move(_c, scenario_id, _out != 0 or _in != 0, undated)
    return len(ids)


def _ids_within_criteria(ids, filters: dict | None) -> list[int]:
    """Les documents de `ids` qui satisfont les critères propres de la recherche : ses
    bornes d'années et, quand elle les exclut, l'absence de préprint.

    La correspondance locale les applique déjà (_build_where), mais l'union des sources
    booléennes-natives entre au corpus sans re-correspondance : une recherche
    « 2015-2024 » gardait les notices PubMed de 1987, une recherche sans préprints ceux
    qu'OpenAlex, Semantic Scholar ou CORE rendent. Deux DELETE les retiraient APRÈS
    l'assemblage ; le filtre passe désormais AVANT, pour que l'appartenance écrite, les
    liens gardés d'une recherche incomplète et les comptes de la carte partent du même
    ensemble. Même sémantique que ces DELETE : un document n'est écarté que si la
    condition le dit VRAIMENT (une année inconnue n'est pas hors période)."""
    ids = [int(i) for i in (ids or [])]
    _f = filters or {}
    conds: list[str] = []
    params: dict[str, Any] = {}
    if excludes_preprints(_f):
        conds.append(f"({preprint_sql('d')}) IS NOT TRUE")
    _years = {k: _f.get(k) for k in ("year_min", "year_max") if _f.get(k) not in (None, "")}
    if _years:
        _yw, _yp = _build_where(_years)
        conds.append(f"(TRUE {_yw}) IS TRUE")
        params.update(_yp)
    if not ids or not conds:
        return ids
    with engine.connect() as _c:
        rows = _c.execute(text(f"SELECT d.id FROM literature_document d "
                               f"WHERE d.id = ANY(CAST(:ids AS bigint[])) AND {' AND '.join(conds)}"),
                          {"ids": ids, **params}).scalars().all()
    return [int(r) for r in rows]


#: `scenario_additions` existe-t-elle ? Mémorisé une fois VRAI (la table est créée au
#: démarrage, cf. api/additions.py), re-sondé tant que la réponse est non : un import qui
#: poserait la question avant la DDL ne doit pas figer « non » pour la vie du processus.
_ADDITIONS_TABLE = [False]


def _added_by_hand_predicate(link: str = "a") -> str:
    """`added_by_hand_sql`, ou `FALSE` quand la table des ajouts n'existe pas.

    Le prédicat est sur le CHEMIN DE LA RECHERCHE (_set_scenario_corpus) : sur une base
    antérieure à la fonctionnalité, ou dont la DDL n'a pas pu passer, une sous-requête vers
    une table absente ferait échouer le DELETE, donc toute recherche. `FALSE` rend
    exactement le comportement d'avant : aucun lien n'est tenu pour ajouté à la main."""
    if not _ADDITIONS_TABLE[0]:
        try:
            with engine.connect() as _c:
                _ADDITIONS_TABLE[0] = bool(_c.execute(text(
                    "SELECT to_regclass('scenario_additions') IS NOT NULL")).scalar())
        except Exception as _e:                              # noqa: BLE001 - jamais bloquant
            logger.warning(f"_added_by_hand_predicate: {_e}")
            return "FALSE"
    return added_by_hand_sql(link) if _ADDITIONS_TABLE[0] else "FALSE"


def _kept_link_counts(scenario_id: str, matched) -> dict[str, int]:
    """Les liens du corpus que la recherche n'a PAS appariés (hors de `matched`) et qui
    sont restés, par raison : la décision d'un relecteur (`reviewed`), sinon un ajout à
    la main (`added`), sinon le corpus d'avant une fédération incomplète (`previous`).

    Lu après l'assemblage et la dédup, sur les documents non doublons : ce sont des
    « passés au screening » que la recherche n'a pas produits. Sans leur ligne,
    identifiés moins doublons moins retraits ne menait plus au corpus, ou les retraits
    étaient rognés pour que le compte retombe juste."""
    _decided = reviewer_decision_sql("a")
    _added = _added_by_hand_predicate("a")
    with engine.connect() as _c:
        row = _c.execute(text(f"""
            SELECT COUNT(DISTINCT a.document_id) FILTER (WHERE {_decided})                    AS reviewed,
                   COUNT(DISTINCT a.document_id) FILTER (WHERE NOT {_decided} AND {_added})     AS added,
                   COUNT(DISTINCT a.document_id) FILTER (WHERE NOT {_decided} AND NOT {_added}) AS previous
            FROM article_scenarios a
            JOIN literature_document d ON d.id = a.document_id
            WHERE a.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
              AND NOT (a.document_id = ANY(CAST(:ids AS bigint[])))
        """), {"sid": scenario_id, "ids": [int(i) for i in (matched or [])]}).mappings().first() or {}
    return {"reviewed": int(row.get("reviewed") or 0), "added": int(row.get("added") or 0),
            "previous": int(row.get("previous") or 0)}


def _split_judged_duplicates(conn, scenario_id: str, survivor: dict[int, int]) -> tuple[list[tuple[int, int]], set[int]]:
    """What the merge of these duplicates (`survivor`: duplicate -> record kept) does with the
    reviewers' work: (the pairs whose duplicate gives its decision to a kept record that has
    none, the duplicates left apart because they were judged differently from it).

    A link carries work when a person included or excluded it, or voted on it, at either stage;
    an exclusion by a rule (no abstract, a language) is about that record alone, and says
    nothing of the other. The first duplicate in the order of the identifiers gives its own; the others must say the same."""
    ids = sorted(set(survivor) | set(survivor.values()))
    work: dict[int, tuple] = {}
    for r in conn.execute(text("""
        SELECT a.document_id, a.screening_status, a.reviewer_1_status, a.reviewer_2_status,
               ft.reviewer_1_status, ft.reviewer_2_status, ft.final_status
        FROM article_scenarios a
        LEFT JOIN fulltext_screening ft ON ft.scenario_id = a.scenario_id AND ft.document_id = a.document_id
        WHERE a.scenario_id = :sid AND a.document_id = ANY(CAST(:ids AS bigint[]))
          AND ((a.screening_status IN ('included', 'excluded') AND a.screening_batch_id IS NULL)
               OR a.reviewer_1_status IS NOT NULL
               OR a.reviewer_2_status IS NOT NULL OR ft.document_id IS NOT NULL)
    """), {"sid": scenario_id, "ids": ids}):
        said = (None if r[1] == "pending" else r[1], *r[2:])
        if any(said):
            work[int(r[0])] = said
    carry: list[tuple[int, int]] = []
    apart: set[int] = set()
    for dup, keep in sorted(survivor.items()):
        if dup == keep or dup not in work:
            continue
        if keep not in work:
            carry.append((dup, keep))
            work[keep] = work[dup]
        elif work[keep] != work[dup]:
            apart.add(dup)
    return carry, apart


#: The rows that hang from a link of the review, one per record: they follow the record kept.
_ROWS_OF_A_LINK = ("fulltext_screening", "double_blind_audit", "double_blind_suggested", "scenario_additions")


def _move_judged_rows(conn, scenario_id: str, params: dict) -> None:
    """The rows hanging from the duplicates' links (`params["pairs"]`), moved to the record kept
    when it has none: the full-text votes, the audit sample, the additions by hand, the journal
    of its decisions, the reviews of its extracted data and the grid read on it. They stayed on
    a link that no longer existed, and the review lost them."""
    pairs = "jsonb_to_recordset(CAST(:pairs AS jsonb)) AS x(document_id bigint, keep_id bigint)"
    there = {t: conn.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": t}).scalar()
             for t in (*_ROWS_OF_A_LINK, "screening_event", "extraction_review", "template_extractions")}
    for table in _ROWS_OF_A_LINK:
        if there[table]:
            conn.execute(text(f"""
                UPDATE {table} t SET document_id = m.keep_id
                FROM (SELECT DISTINCT ON (x.keep_id) x.keep_id, o.document_id
                      FROM {pairs} JOIN {table} o ON o.scenario_id = :sid AND o.document_id = x.document_id
                      WHERE x.document_id <> x.keep_id
                        AND NOT EXISTS (SELECT 1 FROM {table} b WHERE b.scenario_id = :sid AND b.document_id = x.keep_id)
                      ORDER BY x.keep_id, o.document_id) m
                WHERE t.scenario_id = :sid AND t.document_id = m.document_id
            """), params)
    if there["screening_event"]:
        conn.execute(text(f"""
            UPDATE screening_event e SET document_id = x.keep_id FROM {pairs}
            WHERE e.scenario_id = :sid AND e.document_id = x.document_id AND x.document_id <> x.keep_id
        """), params)
    if there["extraction_review"]:
        conn.execute(text(f"""
            UPDATE extraction_review r SET document_id = m.keep_id
            FROM (SELECT DISTINCT ON (x.keep_id, o.obs_key, o.reviewer) o.id, x.keep_id
                  FROM {pairs} JOIN extraction_review o ON o.scenario_id = :sid AND o.document_id = x.document_id
                  WHERE x.document_id <> x.keep_id
                    AND NOT EXISTS (SELECT 1 FROM extraction_review b WHERE b.scenario_id = :sid
                                    AND b.document_id = x.keep_id AND b.obs_key = o.obs_key AND b.reviewer = o.reviewer)
                  ORDER BY x.keep_id, o.obs_key, o.reviewer, o.updated_at DESC, o.id) m
            WHERE r.id = m.id
        """), params)
    if there["template_extractions"]:
        conn.execute(text(f"""
            UPDATE template_extractions t SET document_id = m.keep_id
            FROM (SELECT DISTINCT ON (o.template_id, x.keep_id) o.template_id, o.document_id, x.keep_id
                  FROM {pairs} JOIN template_extractions o ON o.document_id = x.document_id
                  JOIN extraction_templates p ON p.id = o.template_id AND p.scenario_id = :sid
                  WHERE x.document_id <> x.keep_id
                    AND NOT EXISTS (SELECT 1 FROM template_extractions b
                                    WHERE b.template_id = o.template_id AND b.document_id = x.keep_id)
                  ORDER BY o.template_id, x.keep_id, o.document_id) m
            WHERE t.template_id = m.template_id AND t.document_id = m.document_id
        """), params)


def _dedup_scenario_links(scenario_id: str, undated: list | None = None) -> int:
    """Supprime les liens `article_scenarios` DOUBLONS d'un scénario : un seul lien
    par article distinct, pour que le « corpus » affiché soit stable entre écrans et
    dans le temps.

    Les index uniques GLOBAUX couvrent le DOI et le titre normalisé, mais PAS le
    PMID : un même article PubMed SANS DOI ingéré via deux chemins (live =
    external_id « pmid:123 », populate = « 123 ») crée deux lignes qui échappent au
    pré-SELECT (external_id différent) ET à l'index DOI (NULL). D'où un article
    compté deux fois, puis un total qui « fond » plus tard quand la maintenance
    marque enfin `is_duplicate`. On fige le compte MAINTENANT, de façon déterministe
    et bornée au scénario : pour chaque clé (DOI › external_id normalisé sans préfixe
    pmid/pmcid › titre normalisé ≥ 20 › id), on ne garde que le lien de plus petit
    `document_id` (le canonique - MÊME règle que `scripts/_softdedup.py`, donc aucun
    « glissement » quand la dédup globale tournera : elle marquera exactement les id
    supérieurs déjà retirés ici). Aucune fusion abusive : seules des clés EXACTES
    (même DOI, même external_id normalisé, ou même titre long) sont réunies ; un
    external_id vide retombe sur le titre puis sur l'id (jamais fusionné). Renvoie le
    nombre de liens supprimés. Tolérant aux pannes (journalise et renvoie 0).

    Le lien supprimé est FUSIONNÉ dans le survivant avant de disparaître. La règle « on
    garde le plus petit document_id » est purement arbitraire vis-à-vis du contenu : le
    lien du plus grand id pouvait porter la décision d'un relecteur, ses motifs, ses
    votes de double aveugle et ses deux scores, et la suppression les emportait sans
    laisser de trace. Un relecteur voyait son exclusion revenir en « en attente » après
    une relance de la recherche. Le travail du relecteur (décision, votes, auteurs, dates,
    lecture en texte intégral, relectures d'extraction) passe en un bloc au survivant qui n'en
    a pas ; deux notices jugées DIFFÉREMMENT restent toutes les deux, au relecteur de dire
    laquelle a raison (`_split_judged_duplicates`). Pour les scores, on ne remplace jamais une
    valeur du survivant, on ne comble que ses trous, et le choix du canonique ne change pas (même règle que
    `scripts/_softdedup.py`, donc aucun glissement quand la dédup globale tournera).

    Le titre ne réunit JAMAIS deux DOI de revue différents : deux articles au titre
    générique (« Avian influenza update », dix éditions) sont deux travaux. Mais la clé
    est le DOI du TRAVAIL (`documents.same_work_survivors`) : la ponctuation finale, la
    casse et les versions (/v1, /v2) ne séparent plus, et sous un même titre long un
    préprint ou une figure déposée sur figshare rejoint la version publiée. Sur la
    recherche HPAI du 12 octobre, 40 paires d'un même article entraient ainsi deux fois
    dans le sous-ensemble pertinent, et l'extraction comptait l'étude deux fois. Une
    notice SANS DOI rejoint le travail de même titre long quand il n'y en a qu'un : c'est
    la règle de l'ingestion (`_ingest_doc_direct`), un DOI manquant ne sépare pas.

    Le survivant est la version publiée plutôt que le préprint ou le dépôt, puis le plus
    petit identifiant, comme la dédup globale. Les notices sans résumé ne sortent plus du
    corpus avant la dédup : quand le survivant n'a pas de
    résumé et qu'un de ses doublons en a un, le résumé est recopié sur le survivant (on
    comble un champ vide, on ne remplace rien), et son chunk titre+résumé reconstruit.

    Une fusion peut déplacer le sous-ensemble pertinent (un lien pertinent supprimé, une
    décision ou un résumé recopiés sur le survivant) : le mouvement est daté dans la
    transaction de la dédup, comme celui du gel (`_set_scenario_corpus`), et c'est le
    sien : le côté de la porte des seuls liens qu'elle écrit, doublons et survivants,
    verrouillés puis lus avant et après ses écritures. `undated` : le témoin d'une
    recherche, comme pour le gel."""
    from .sources import _refresh_title_abstract_chunks  # lazy: sources is loaded after this module
    from .schema_boot import _DECISION_COLUMNS
    _MERGED = ("similarity_score", "rerank_score", "cluster_id", "cluster_label")
    # Le survivant de chaque doublon, calculé une fois en Python (la règle du travail ne
    # s'écrit pas en SQL), puis servi aux trois instructions comme une table.
    _RANKED = """
        ranked AS (
            SELECT x.document_id, x.keep_id
            FROM jsonb_to_recordset(CAST(:pairs AS jsonb)) AS x(document_id bigint, keep_id bigint)
        )
    """
    try:
        with engine.connect() as _r:
            _rows = _r.execute(text("""
                SELECT a.document_id AS id, d.doi, d.title, d.title_norm, d.external_id,
                       CASE WHEN btrim(COALESCE(d.doi, '')) = '' AND length(d.abstract) >= 200
                            THEN md5(lower(regexp_replace(d.abstract, '\\s+', ' ', 'g'))) END AS abstract_key
                FROM article_scenarios a
                JOIN literature_document d ON d.id = a.document_id
                WHERE a.scenario_id = :sid
            """), {"sid": scenario_id}).mappings().all()
        _survivor = same_work_survivors(
            [{**r, "title_norm": title_key(r["title"], r["title_norm"])} for r in _rows])
        from .search_history import distinct_pairs, log_removed_duplicates       # lazy: a later module
        if _survivor:
            # Two articles for good once a reviewer said so of the pair.
            with engine.connect() as _r:
                _distinct = distinct_pairs(_r, scenario_id)
            _survivor = {d: k for d, k in _survivor.items() if (min(d, k), max(d, k)) not in _distinct}
        if not _survivor:
            return 0
        _p = {"sid": scenario_id, "pairs": json.dumps(
            [{"document_id": d, "keep_id": k} for d, k in sorted(_survivor.items())])}
        # Les liens que la dédup écrit : les doublons, qu'elle retire, et leurs survivants,
        # qu'elle comble.
        _touched = sorted(set(_survivor) | set(_survivor.values()))
        with engine.begin() as _c:
            # Verrouillés dans l'ordre, puis leur côté de la porte relu avant et après les
            # écritures : une décision écrite entre les deux lectures attend la fin de la
            # dédup, et n'est pas datée une seconde fois comme si la dédup l'avait faite.
            _c.execute(text("""
                SELECT 1 FROM article_scenarios
                WHERE scenario_id = :sid AND document_id = ANY(CAST(:ids AS bigint[]))
                ORDER BY document_id FOR UPDATE
            """), {"sid": scenario_id, "ids": _touched})
            # ── Le travail des relecteurs, en un bloc ───────────────────────
            # Une décision, ses votes, leurs auteurs et leurs dates vont ENSEMBLE : comblés
            # colonne par colonne, ils donnaient au survivant le statut de l'un et le vote de
            # l'autre, sans auteur. Et deux notices jugées différemment restent deux liens :
            # personne ne tranche à la place du relecteur, qui les lit côte à côte.
            _carry, _apart = _split_judged_duplicates(_c, scenario_id, _survivor)
            _survivor = {d: k for d, k in _survivor.items() if d not in _apart}
            if not _survivor:
                return 0
            _p["pairs"] = json.dumps([{"document_id": d, "keep_id": k} for d, k in sorted(_survivor.items())])
            _was = relevant_ids_among(_c, scenario_id, _touched, quiet=True)
            if _carry:
                decision_origin(_c, "dedup")
                _c.execute(text(f"""
                    UPDATE article_scenarios k SET {", ".join(f"{c} = a.{c}" for c in _DECISION_COLUMNS)}
                    FROM article_scenarios a
                    WHERE k.scenario_id = :sid AND k.document_id = :k
                      AND a.scenario_id = :sid AND a.document_id = :d
                """), [{"sid": scenario_id, "d": d, "k": k} for d, k in _carry])
                # A full-text row the survivor holds without a word in it gives way to the other's.
                _c.execute(text("DELETE FROM fulltext_screening WHERE scenario_id = :sid AND document_id = :k "
                                "AND COALESCE(reviewer_1_status, reviewer_2_status, final_status) IS NULL"),
                           [{"sid": scenario_id, "k": k} for _d, k in _carry])
            _move_judged_rows(_c, scenario_id, _p)
            # ── Fusion AVANT suppression ─────────────────────────────────────
            # Un seul donneur par survivant : celui qui porte le plus d'information
            # (un score de rerank, puis un score de similarité), pour que deux doublons ne
            # se contredisent pas.
            _c.execute(text(f"""
                WITH {_RANKED},
                donor AS (
                    SELECT DISTINCT ON (r.keep_id) r.keep_id, a.*
                    FROM ranked r
                    JOIN article_scenarios a
                      ON a.scenario_id = :sid AND a.document_id = r.document_id
                    WHERE r.document_id <> r.keep_id
                    ORDER BY r.keep_id,
                             (a.rerank_score IS NOT NULL) DESC,
                             (a.similarity_score IS NOT NULL) DESC,
                             a.document_id
                )
                UPDATE article_scenarios k
                SET {", ".join(f"{c} = COALESCE(k.{c}, donor.{c})" for c in _MERGED)}
                FROM donor
                WHERE k.scenario_id = :sid AND k.document_id = donor.keep_id
            """), _p)
            # ── Le résumé d'un doublon comble celui du survivant ─────────────
            _filled = _c.execute(text(f"""
                WITH {_RANKED},
                src AS (
                    SELECT DISTINCT ON (r.keep_id) r.keep_id, d.abstract
                    FROM ranked r
                    JOIN literature_document d ON d.id = r.document_id
                    WHERE r.document_id <> r.keep_id AND {has_abstract_sql('d')}
                    ORDER BY r.keep_id, r.document_id
                )
                UPDATE literature_document k
                SET abstract = src.abstract
                FROM src
                WHERE k.id = src.keep_id AND NOT {has_abstract_sql('k')}
                RETURNING k.id
            """), _p).scalars().all()
            if _filled:
                _refresh_title_abstract_chunks(_c, _filled)
            n = _c.execute(text(f"""
                WITH {_RANKED}
                DELETE FROM article_scenarios a
                USING ranked r
                WHERE a.scenario_id = :sid
                  AND a.document_id = r.document_id
                  AND r.document_id <> r.keep_id
            """), _p).rowcount
            log_removed_duplicates(_c, scenario_id, _survivor, {r["id"]: r for r in _rows})
            _now = relevant_ids_among(_c, scenario_id, _touched, quiet=True)
            # None : la porte n'a pas pu être lue, et l'on date faute de savoir.
            date_own_move(_c, scenario_id, _was is None or _now is None or _was != _now, undated)
        if n:
            logger.info(f"Dédup intra-scénario {scenario_id}: {n} lien(s) doublon(s) "
                        f"supprimé(s) (même travail : DOI, PMID ou titre).")
        return n or 0
    except Exception as _e:
        logger.warning(f"Dédup intra-scénario {scenario_id}: {_e}")
        return 0


#: Les issues possibles d'une source, dans l'ordre où elles se lisent. `ok` et `empty`
#: sont les deux seules qui veuillent dire « interrogée, et sa réponse est dans ces
#: chiffres » ; `cached` les rejoint, la réponse venant d'un appel antérieur identique.
SOURCE_OUTCOMES = ("ok", "empty", "cached", "skipped", "error", "cut_by_budget")
#: Celles qui comptent dans la couverture annoncée.
SOURCE_OUTCOMES_COUNTED = ("ok", "empty", "cached")


def _outcome_summary(outcomes: dict) -> str:
    """« ok: 4 | empty: 2 | error: 5 | skipped: 1 », pour le journal et le message."""
    counts: dict[str, int] = {}
    for v in (outcomes or {}).values():
        counts[str(v)] = counts.get(str(v), 0) + 1
    return " | ".join(f"{k}: {counts[k]}" for k in SOURCE_OUTCOMES if k in counts) or "aucune"


def _source_label(fetcher_name: str) -> str:
    """Le nom de source derrière un nom de fetcher (`_fetch_europepmc` → `europepmc`)."""
    return str(fetcher_name or "").replace("_fetch_", "", 1)


#: La ou les clés sous lesquelles un fetcher ÉCRIT ses enregistrements, quand elles
#: diffèrent de son propre nom : `_fetch_preprints` écrit sous « preprint » au singulier.
#: Le tableau d'identification portait donc une ligne fantôme à zéro juste à côté de la
#: vraie (« preprint 5 » et « preprints 0 »), et l'issue de la source se décidait sur un
#: compteur qui n'était pas le sien. (`_fetch_biorxiv_medrxiv`, qui écrivait sous
#: « biorxiv » et « medrxiv », a quitté la fédération : l'API bioRxiv ne cherche pas par
#: mots-clés, et Europe PMC indexe ces deux serveurs. Les chiffres déjà enregistrés sont
#: stockés tout calculés ; l'interface replie encore ses clés pour les afficher.)
SOURCE_RECORD_KEYS = {
    "preprints": ("preprint",),
}


def source_record_keys(name: str) -> tuple[str, ...]:
    """Les clés de `records_by_source` qu'alimente ce fetcher (ou cette source)."""
    label = _source_label(name)
    return SOURCE_RECORD_KEYS.get(label, (label,))


def _coverage_caveat(outcomes: dict) -> str:
    """Ce que la ligne de couverture doit dire en plus du nombre de sources.

    « Sources interrogées : 7/12 » laissait au lecteur le soin de deviner ce qu'étaient
    les cinq autres. Une recherche dont la moitié des sources ont échoué n'est pas une
    recherche sur sept sources, et un relecteur qui cite cette ligne doit pouvoir le
    lire sans ouvrir les journaux."""
    buckets = {o: sorted(_source_label(k) for k, v in (outcomes or {}).items() if v == o)
               for o in ("error", "skipped", "cut_by_budget")}
    parts = []
    if buckets["error"]:
        parts.append(f"en échec : {', '.join(buckets['error'])}")
    if buckets["cut_by_budget"]:
        parts.append(f"coupées par le budget de temps : {', '.join(buckets['cut_by_budget'])}")
    if buckets["skipped"]:
        parts.append(f"non interrogées (clé d'API absente) : {', '.join(buckets['skipped'])}")
    return (" ; " + " ; ".join(parts)) if parts else ""


def _prisma_identification_figures(records_by_source: dict, unique_records: int,
                                   duplicate_rows_removed: int, corpus_total: int,
                                   method: str = "populate",
                                   federation_incomplete: bool = False,
                                   removed_no_abstract: int = 0,
                                   removed_not_matching: int = 0,
                                   removed_out_of_period: int | None = None,
                                   source_outcomes: dict | None = None,
                                   per_source_cap: int | None = None,
                                   records_from_library: int = 0,
                                   keyword_fallback_sources: list | None = None,
                                   keyword_fallback_query: str | None = None,
                                   source_error_reasons: dict | None = None,
                                   source_totals: dict | None = None,
                                   keyword_fallback_queries: dict | None = None,
                                   search_mode: str = "standard",
                                   source_caps: dict | None = None,
                                   title_abstract_sources: list | None = None,
                                   unranked_sources: list | None = None,
                                   split_queries: dict | None = None,
                                   source_query_hash: str | None = None,
                                   preprints_excluded: bool = False,
                                   removed_preprints: int = 0,
                                   preprints_excluded_at_source: list | None = None,
                                   preprint_sources_not_searched: list | None = None,
                                   kept_no_abstract: int = 0,
                                   facets_skipped: list | None = None,
                                   local_match_capped: bool = False,
                                   kept_previous_links: int = 0,
                                   kept_previous_failed_sources: list | None = None,
                                   kept_reviewed_links: int = 0,
                                   kept_added_links: int = 0,
                                   year_slices: dict | None = None,
                                   year_slices_capped: dict | None = None,
                                   query_fallbacks: dict | None = None) -> dict[str, Any]:
    """Chiffres PRISMA 2020 de l'étape « identification », calculés à partir de ce qu'une
    recherche a RÉELLEMENT ramené - et non du corpus déjà dédupliqué.

    Pourquoi : le PRISMA affichait « doublons retirés : 0 » par construction. La
    déduplication a lieu à l'ingestion (index uniques DOI / titre normalisé : un article
    renvoyé par OpenAlex ET PubMed devient UNE ligne, la seconde arrivée est absorbée
    sans trace) puis au liage (_dedup_scenario_links, dont le compte n'était que
    journalisé). Le flag `is_duplicate` que comptait le PRISMA n'est posé par aucun
    runtime. Ici, on compte à la source, une fois par source qui a renvoyé l'article.

    records_by_source      : enregistrements ramenés PAR SOURCE (« db_cache » = base locale)
    unique_records         : documents distincts derrière ces enregistrements
    duplicate_rows_removed : liens retirés par _dedup_scenario_links (même DOI/PMID/titre
                             sous deux lignes distinctes de la base)
    corpus_total           : liens restants après nettoyage (doublons, préprints exclus)
    source_outcomes        : issue de CHAQUE source lancée (cf. SOURCE_OUTCOMES). Une
                             source à zéro n'est pas une source absente : sans ce
                             paramètre, le tableau ne nommait que celles qui avaient
                             rapporté quelque chose et annonçait pourtant un nombre de
                             sources interrogées.
    per_source_cap         : le plafond par source RÉELLEMENT appliqué à ce run, pour
                             qu'un chiffre puisse être rattaché au run qui l'a produit.
    records_from_library   : les correspondances déjà présentes dans la bibliothèque
                             locale. PRISMA 2020 les met dans « autres méthodes », pas
                             dans « bases de données interrogées » : les y compter
                             gonflait les identifiés ET les doublons de tout article
                             trouvé à la fois en local et en ligne.
    keyword_fallback_*     : les sources qui ont reçu des MOTS-CLÉS et non la requête
                             booléenne, et ces mots-clés. Au-delà de 1 200 caractères de
                             booléen portable, cinq sources sur douze basculent en repli
                             (limite d'URL d'OpenAlex). Rien ne le disait : le tableau
                             montrait leurs notices sous l'étiquette d'une recherche
                             booléenne, et PRISMA-S demande la stratégie RÉELLEMENT
                             soumise à chaque base. Sur le scénario HPAI, arXiv et CORE
                             ont ainsi rapporté 12 438 notices à une requête de huit mots
                             dont aucun ne nommait la grippe.
    search_mode            : « exhaustive » (toutes les notices que chaque base appariant
                             le booléen renvoie), le seul mode d'une recherche depuis le
                             13 octobre 2026 ; « standard » (au plus `per_source_cap`
                             notices par source, dans l'ordre de pertinence de la source)
                             reste celui des cartes des recherches d'avant.
    source_caps            : le plafond APPLIQUÉ à chaque source quand il n'est pas le même
                             pour toutes : Crossref, qui classe des mots-clés au lieu
                             d'appliquer le booléen, garde ses RANKED_PASS_MAX plus
                             pertinentes. « Plafonnée » se juge contre le plafond de la
                             source.
    title_abstract_sources : les sources dont TOUTES les correspondances sur titre et résumé
                             ont été prises (OpenAlex en mode exhaustif : sa recherche par
                             défaut lit aussi le texte intégral, 43 181 notices sur HPAI
                             contre 1 648 pour PubMed), en plus des plus pertinentes de leur
                             recherche par défaut, comme en mode standard.
    unranked_sources       : les sources dont l'ordre N'EST PAS la pertinence (Semantic
                             Scholar, endpoint bulk : ordre des identifiants). Au plafond,
                             ce qui est gardé y est un sous-ensemble arbitraire.
    split_queries          : les sources qui ont reçu le booléen entier découpé en
                             plusieurs requêtes dont l'union est le booléen (DOAJ ne pagine
                             pas une requête longue ; en recherche exhaustive, toute base
                             que l'URL ou le nombre d'opérateurs limite).
    preprints_excluded     : la recherche exclut les préprints (critère choisi par
                             l'utilisateur). Les serveurs de préprints ne sont alors pas
                             interrogés (`preprint_sources_not_searched`), certaines bases
                             les excluent dans la requête elle-même
                             (`preprints_excluded_at_source` : « NOT preprint[pt] » pour
                             PubMed, « NOT SRC:PPR » pour Europe PMC), et ceux que les
                             autres bases rendent sont retirés avant le screening
                             (`removed_preprints`), sur leur propre ligne.
    kept_no_abstract       : les notices SANS résumé gardées au corpus. Elles étaient
                             retirées (`removed_no_abstract`, 2 434 sur HPAI_last) ; elles
                             sont désormais passées au screening, signalées, à juger sur
                             leur titre à la main : un sous-compte de `records_screened`,
                             pas un retrait. `removed_no_abstract` reste servi (0 pour une
                             recherche nouvelle) pour qui le lit encore.
    facets_skipped         : les facettes OU qu'aucune base n'a reçues (requête trop
                             longue) : elles n'apportent que ce que la bibliothèque contient.
    local_match_capped     : la correspondance locale a atteint sa borne (LOCAL_MATCH_LIMIT) ;
                             le corpus en est alors un sous-ensemble arbitraire.
    kept_previous_links    : les liens du corpus d'AVANT la recherche qu'elle n'a pas
                             appariés et qui restent parce que sa fédération n'a pas abouti
                             (`kept_previous_failed_sources` : les sources en échec ou
                             coupées par le budget). Une source qui n'a pas répondu ne dit
                             rien de ce qu'elle aurait ramené ; une recherche complète les
                             retire.
    kept_reviewed_links    : les liens que la recherche n'a pas appariés et qui restent parce
                             qu'un relecteur en a décidé (inclus, exclu, vote, arbitrage).
    kept_added_links       : ceux qui restent parce qu'un relecteur les a ajoutés à la main
                             (un fichier déposé, api/additions.py, ou le panneau de recherche
                             en direct, `ingest_live_records`), sans décision encore.
    year_slices            : les sources dont la requête a été lue par tranches d'années de
                             publication, et ces tranches (PubMed : eutils ne rend pas plus
                             de 10 000 identifiants par recherche). Le total de la source
                             reste celui de la requête entière.
    year_slices_capped     : parmi elles, les tranches d'une seule année qui en annonçaient
                             encore plus de 10 000, et ce qu'elles annonçaient : seules leurs
                             10 000 plus pertinentes ont pu être lues.
    query_fallbacks        : les sources lues avec une autre forme de la stratégie parce que
                             la leur ne trouvait rien, ou moins que la stratégie générale seule
                             (PubMed, quand la variante est celle du modèle) :
                             {source: {why, detail, first, first_found, sent, found}}.

    PRISMA 2020 : identifiés → doublons retirés → (retirés pour d'autres raisons) →
    passés au screening. « Autres raisons » ici : préprint quand la recherche les exclut,
    ou enregistrement d'une source par mots-clés qui ne correspond pas à la requête
    booléenne en local. Les liens gardés sans avoir été appariés s'y AJOUTENT, sur leurs
    lignes : identifiés − doublons − retraits + gardés = passés au screening."""
    from datetime import datetime as _dt, timezone as _tz
    _raw = {str(k): int(v or 0) for k, v in (records_by_source or {}).items()}
    library = max(0, int(records_from_library or 0) or _raw.pop("db_cache", 0))
    _raw.pop("db_cache", None)
    outcomes = {_source_label(k): str(v) for k, v in (source_outcomes or {}).items()}
    # Les sources LANCÉES, y compris celles qui n'ont rien rapporté : le tableau doit
    # porter la ligne et son issue, sinon le lecteur ne peut pas savoir que PubMed a
    # échoué, il peut seulement constater que PubMed n'y est pas. Et chaque source sous
    # SON nom : un fetcher qui écrit ses enregistrements sous une autre clé (« preprint »
    # pour `_fetch_preprints`, et naguère « biorxiv » et « medrxiv ») donnait deux lignes
    # à la carte, « preprint 249 » sans issue et « preprints 0 · a répondu », parce que
    # l'issue et le compte ne se retrouvaient pas sous la même clé.
    records: dict[str, int] = {}
    folded: set[str] = set()
    for name in outcomes:
        keys = source_record_keys(name)
        records[name] = sum(_raw.get(k, 0) for k in keys)
        folded.update(keys)
    for k, v in _raw.items():
        if k not in folded and v > 0:
            records[k] = v
    by_outcome = {o: sorted(k for k, v in outcomes.items() if v == o) for o in SOURCE_OUTCOMES}
    searched = sum(len(by_outcome[o]) for o in SOURCE_OUTCOMES_COUNTED)
    totals = {}
    for k, v in (source_totals or {}).items():
        try:
            totals[_source_label(k)] = int(v)
        except (TypeError, ValueError):
            continue
    # « Plafonnée » = l'API a annoncé PLUS que le plafond par source : c'est le plafond qui
    # a coupé, et le compte est un plancher. Un écart SOUS le plafond n'en est pas un :
    # sur le premier run de production après #326, PubMed avait 1 176 gardés sur 1 182
    # annoncés sous un plafond de 2 000 (six notices perdues au nettoyage), et la carte la
    # disait « plafonnée », avec la phrase sur les 2 000 plus pertinents. Le « n / total »
    # reste affiché, lui, dès que l'API a annoncé plus que ce qu'on a gardé. Une source
    # coupée par le budget ou en échec n'est pas « plafonnée » non plus : son issue le dit.
    caps: dict[str, int] = {}
    for k, v in (source_caps or {}).items():
        try:
            caps[_source_label(k)] = int(v)
        except (TypeError, ValueError):
            continue

    def _cap_of(name: str) -> int:
        return int(caps.get(name, per_source_cap or 0) or 0)

    capped = sorted(name for name in records
                    if _cap_of(name) > 0 and totals.get(name) is not None
                    and totals[name] > _cap_of(name)
                    and outcomes.get(name, "ok") in SOURCE_OUTCOMES_COUNTED)
    from_databases = sum(records.values())
    identified = from_databases + library
    across = max(0, identified - max(0, int(unique_records or 0)))
    rows = max(0, int(duplicate_rows_removed or 0))
    duplicates = min(identified, across + rows)
    unique_after = identified - duplicates
    corpus = max(0, int(corpus_total or 0))
    # Les liens restés au corpus sans que la recherche les apparie : décision d'un
    # relecteur, puis corpus d'avant une fédération incomplète. Ils sont parmi les passés
    # au screening, jamais au-delà.
    kept_reviewed = min(corpus, max(0, int(kept_reviewed_links or 0)))
    kept_added = min(corpus - kept_reviewed, max(0, int(kept_added_links or 0)))
    kept_previous = min(corpus - kept_reviewed - kept_added, max(0, int(kept_previous_links or 0)))
    # Retraits AVANT screening, ventilés : sans résumé (l'ancienne règle, 0 désormais),
    # préprints d'une recherche qui les exclut, hors requête (enregistrement d'une source
    # par mots-clés qui ne correspond pas au booléen en local), et le reste (résiduel -
    # p. ex. un document marqué doublon global). Chacun est borné à ce qui reste à
    # expliquer, dans cet ordre, pour que identifiés − doublons − retraits + gardés =
    # passés au screening tienne toujours.
    to_explain = max(0, unique_after + kept_reviewed + kept_added + kept_previous - corpus)
    # Zéro pour une recherche nouvelle (les notices sans résumé sont gardées, cf.
    # `kept_no_abstract`) ; le paramètre reste pour un appelant qui en retire encore.
    no_abstract = min(to_explain, max(0, int(removed_no_abstract or 0)))
    preprints = min(to_explain - no_abstract, max(0, int(removed_preprints or 0)))
    # Outside the period asked for, apart from what does not match the strategy. None: a caller
    # (or a stored search) that did not tell the two apart.
    out_of_period = min(to_explain - no_abstract - preprints, max(0, int(removed_out_of_period or 0)))
    not_matching = min(to_explain - no_abstract - preprints - out_of_period,
                       max(0, int(removed_not_matching or 0)))
    other = to_explain - no_abstract - preprints - out_of_period - not_matching
    # La requête RÉELLEMENT soumise à chaque source en repli. Elles ne reçoivent pas toutes
    # la même : les sources à la limite d'URL partagent une réduction, arXiv a la sienne
    # (syntaxe `all:`), OpenAIRE la sienne (quatre opérateurs au plus). La chaîne unique
    # `keyword_fallback_query` reste servie pour qui ne lit qu'elle : celle donnée, sinon
    # la plus partagée.
    fb_queries = {_source_label(k): str(v) for k, v in (keyword_fallback_queries or {}).items() if v}
    fb_sources = sorted({_source_label(s) for s in (keyword_fallback_sources or [])} | set(fb_queries))
    fb_query = str(keyword_fallback_query or "") or None
    if fb_query is None and fb_queries:
        from collections import Counter as _Counter
        fb_query = _Counter(fb_queries.values()).most_common(1)[0][0]
    return {
        "method": method,
        "computed_at": _dt.now(_tz.utc).isoformat(),
        "federation_incomplete": bool(federation_incomplete),
        "records_by_source": records,
        "records_identified": identified,
        # Les deux moitiés de l'identification, nommées. « identified » reste leur somme
        # pour que identifiés − doublons − retraits = passés au screening tienne.
        "records_identified_databases": from_databases,
        "records_identified_library": library,
        # Ce que la fédération a fait, source par source. `sources_searched` ne compte
        # que ok/empty/cached : un échec n'est pas une interrogation.
        "source_outcomes": outcomes,
        "sources_launched": len(outcomes),
        "sources_searched": searched,
        # La stratégie RÉELLEMENT soumise, quand elle n'a pas été la même pour toutes :
        # les sources en repli mots-clés, et les mots-clés qu'elles ont reçus.
        "keyword_fallback_sources": fb_sources,
        "keyword_fallback_query": fb_query,
        "keyword_fallback_queries": fb_queries,
        # POURQUOI une source a échoué. L'issue `error` était servie nue : la carte
        # disait « openalex : échec » et diagnostiquer demandait les journaux du serveur.
        "source_error_reasons": {_source_label(k): str(v)[:200]
                                 for k, v in (source_error_reasons or {}).items() if v},
        # Le TOTAL VRAI que chaque API a annoncé, et les sources dont on a gardé MOINS que
        # ce total. Au plafond par source, « pubmed 2 000 » se lisait comme un total : c'est
        # un plancher. Sur le scénario de contrôle de production, cinq sources étaient au
        # plafond et rien ne le disait ; et le lot gardé dépend de l'ordre de la source.
        # PubMed, OpenAlex et Europe PMC sont désormais interrogées par pertinence ; PubMed
        # triait par date et gardait les plus récents. PRISMA-S demande ce nombre.
        "source_totals": totals,
        "sources_capped": capped,
        "sources_ok": by_outcome["ok"],
        "sources_empty": by_outcome["empty"],
        "sources_cached": by_outcome["cached"],
        "sources_skipped": by_outcome["skipped"],
        "sources_failed": by_outcome["error"],
        "sources_cut_off": by_outcome["cut_by_budget"],
        "per_source_cap": (int(per_source_cap) if per_source_cap is not None else None),
        "search_mode": "exhaustive" if search_mode == "exhaustive" else "standard",
        "source_caps": caps,
        "title_abstract_sources": sorted({_source_label(s) for s in (title_abstract_sources or [])}),
        "unranked_sources": sorted({_source_label(s) for s in (unranked_sources or [])}),
        "split_queries": {_source_label(k): [str(q) for q in v]
                          for k, v in (split_queries or {}).items() if v},
        # The key this search wrote the source cache under, so a screen that wants to
        # replay or re-query one source reads it instead of deriving it again.
        "source_query_hash": (str(source_query_hash) if source_query_hash else None),
        "year_slices": {_source_label(k): [str(y) for y in v]
                        for k, v in (year_slices or {}).items() if v},
        "year_slices_capped": {_source_label(k): {str(y): int(n) for y, n in (v or {}).items()}
                               for k, v in (year_slices_capped or {}).items() if v},
        "query_fallbacks": {_source_label(k): {"why": str(v.get("why") or ""),
                                               "detail": str(v.get("detail") or "")[:200],
                                               "first": str(v.get("first") or ""),
                                               "first_found": int(v.get("first_found") or 0),
                                               "sent": str(v.get("sent") or ""),
                                               "found": int(v.get("found") or 0)}
                            for k, v in (query_fallbacks or {}).items() if isinstance(v, dict) and v},
        "duplicate_records_across_sources": across,
        "duplicate_rows_in_database": rows,
        "duplicates_removed": duplicates,
        "unique_records": unique_after,
        "removed_no_abstract": no_abstract,
        "removed_not_matching": not_matching,
        **({"removed_out_of_period": out_of_period} if removed_out_of_period is not None else {}),
        "removed_other_reasons": other,
        "removed_before_screening": to_explain,
        "records_screened": corpus,
        # Passés au screening sans que la recherche les apparie, chacun sur sa ligne : le
        # corpus d'avant une fédération incomplète (et les sources qui ont manqué), puis
        # les liens qu'un relecteur a jugés. identifiés − doublons − retraits + gardés =
        # passés au screening.
        "kept_previous_links": kept_previous,
        "kept_previous_failed_sources": (sorted({_source_label(s) for s in (kept_previous_failed_sources or [])})
                                         if kept_previous else []),
        "kept_reviewed_links": kept_reviewed,
        "kept_added_links": kept_added,
        # Dont sans résumé : gardées, à juger sur le titre à la main (un sous-compte des
        # passés au screening, jamais un retrait).
        "kept_no_abstract": min(corpus, max(0, int(kept_no_abstract or 0))),
        "facets_skipped": [str(f) for f in (facets_skipped or []) if f],
        "local_match_capped": bool(local_match_capped),
        # L'exclusion des préprints, quand la recherche la demande : un critère
        # d'éligibilité appliqué par l'outil, à dire comme tel (PRISMA 2020).
        "preprints_excluded": bool(preprints_excluded),
        "removed_preprints": preprints,
        "preprints_excluded_at_source": sorted({_source_label(s) for s in (preprints_excluded_at_source or [])}),
        "preprint_sources_not_searched": sorted({_source_label(s) for s in (preprint_sources_not_searched or [])}),
    }


def _reconcile_prisma_identification(figures: dict, corpus_now: int) -> dict[str, Any]:
    """The identification figures of the last search, brought to the corpus AS IT STANDS.

    The figures are computed when a search closes. The corpus can change afterwards: a
    rebuild from the local database, duplicates marked later by the maintenance and -
    before the corpus was frozen at assembly - pages of a slow source arriving after
    the accounting. The panel used to show the live corpus as "records screened" next
    to duplicates and removals computed for another total, so identified − duplicates
    − removals no longer equalled screened (3,623 − 731 − 401 ≠ 3,602). The difference
    is now a line of its own, in the direction it happened:

      added_after_search - documents in the corpus that this search did not count
      removed_after_search - documents the search screened that have left the corpus

    and identified − duplicates − removals + kept + added − removed_after = screened
    holds for every scenario, whatever happened since the search ("kept": the links the
    search did not match but left in place, because its federation did not complete or
    because a reviewer had decided on them; counted at search time). The per-source
    counts and the search-time figures are kept as they were (they describe the search)."""
    identified = int(figures.get("records_identified") or 0)
    duplicates = int(figures.get("duplicates_removed") or 0)
    unique = int(figures.get("unique_records") or 0)
    no_abstract = int(figures.get("removed_no_abstract") or 0)
    preprints = int(figures.get("removed_preprints") or 0)
    not_matching = int(figures.get("removed_not_matching") or 0)
    other = int(figures.get("removed_other_reasons") or 0)
    out_of_period = int(figures.get("removed_out_of_period") or 0)
    screened_then = max(0, int(figures.get("records_screened") or 0))
    corpus_now = max(0, int(corpus_now or 0))
    out = dict(figures)
    out.update({
        "records_identified": identified,
        "duplicates_removed": duplicates,
        "unique_records": unique,
        "removed_no_abstract": no_abstract,
        "removed_preprints": preprints,
        "removed_not_matching": not_matching,
        "removed_other_reasons": other,
        "kept_previous_links": int(figures.get("kept_previous_links") or 0),
        "kept_reviewed_links": int(figures.get("kept_reviewed_links") or 0),
        "kept_added_links": int(figures.get("kept_added_links") or 0),
        "removed_before_screening": no_abstract + preprints + out_of_period + not_matching + other,
        "records_screened_at_search": screened_then,
        "added_after_search": max(0, corpus_now - screened_then),
        "removed_after_search": max(0, screened_then - corpus_now),
        "records_screened": corpus_now,
    })
    return out


#: Combien de tours de recherche la colonne garde. Une revue vivante en fait deux ou
#: trois ; vingt bornent la ligne sans jamais mordre en pratique.
PRISMA_MAX_ROUNDS = 20
#: Ce qu'un tour retient. Pas tout le détail d'une identification (les issues par source,
#: les tranches d'années, les replis mots-clés) : ce qu'il faut pour SOMMER et pour dater.
_PRISMA_ROUND_KEYS = ("computed_at", "records_by_source", "records_identified_databases",
                      "records_identified_library", "duplicates_removed",
                      "source_query_hash", "search_mode", "replayed_sources")


def replayed_record_keys(source_outcomes: dict | None) -> list[str]:
    """Les clés de `records_by_source` des sources qu'un tour a REJOUÉES depuis le cache des
    sources (issue `cached`) : la même réponse qu'une recherche précédente, sans appel. PUR.

    La clé d'une source y est son NOM (`_source_label`), pas la clé brute sous laquelle son
    fetcher écrit : `_prisma_identification_figures` replie celle-ci sous le nom
    (« preprint » sous « preprints »). Rendre la clé brute laissait un préprint rejoué
    compté à chaque relance, la comparaison ne trouvant jamais « preprint » parmi les clés
    du tour."""
    return sorted({_source_label(str(name)) for name, outcome in (source_outcomes or {}).items()
                   if str(outcome) == "cached"})


def _sum_prisma_rounds(rounds: list[dict]) -> dict[str, Any]:
    """La somme par source de tous les tours, une source rejouée depuis le cache n'y étant
    comptée qu'une fois par requête (cf. `_prisma_with_rounds`). Rend `by_source`, le total
    écarté (`replayed_not_counted`) et, tour par tour, ce qui en a été écarté et pour quelle
    source (`replayed_not_counted_by_round`, {source: enregistrements}), pour que la carte
    dise d'où vient l'écart entre la somme et ses tours. PUR."""
    by_source: dict[str, int] = {}
    counted: set[tuple[str, str]] = set()           # (requête, source) déjà comptées
    per_round: list[dict[str, int]] = []
    for r in rounds:
        qh = str(r.get("source_query_hash") or "")
        replayed = {str(k) for k in (r.get("replayed_sources") or [])}
        skipped: dict[str, int] = {}
        for k, v in (r.get("records_by_source") or {}).items():
            try:
                n = int(v or 0)
            except (TypeError, ValueError):
                continue
            k = str(k)
            if qh and k in replayed and (qh, k) in counted:
                skipped[k] = skipped.get(k, 0) + n
                continue
            by_source[k] = by_source.get(k, 0) + n
            if qh:
                counted.add((qh, k))
        per_round.append(skipped)
    return {"by_source": by_source,
            "replayed_not_counted": sum(sum(s.values()) for s in per_round),
            "replayed_not_counted_by_round": per_round}


def _prisma_with_rounds(previous: dict | None, figures: dict) -> dict:
    """Les chiffres à écrire : ceux de CE tour, plus l'historique des tours et leurs sommes.

    PRISMA 2020 demande les enregistrements identifiés PAR BASE pour toute la revue, pas
    au dernier tour. Or une revue vivante est cherchée plusieurs fois, et chaque recherche
    écrasait les chiffres de la précédente : sur la revue COVID exposition, OpenAlex
    lisait 39 521 au dernier tour, et ce que les tours précédents avaient ramené ne
    survivait que sur la ligne « gardés d'avant » (49 039 enregistrements), que personne ne
    lit comme une identification. Le tableau n'était pas faux, il ne répondait pas à la
    question posée.

    Seul un `populate` ajoute un tour : un `rebuild` ne cherche rien, il recompte.

    `records_identified_databases_all` est la somme EXACTE des tours connus. Un scénario
    cherché avant cette comptabilité n'a pas d'historique, et sa somme ne peut pas être
    reconstituée : ce qui reste de ses tours passés est le nombre d'enregistrements gardés
    d'avant, qui en est un PLANCHER, servi comme tel (`records_identified_floor`), jamais
    comme un total.

    Une source REJOUÉE depuis le cache des sources (`replayed_sources` du tour) rend la
    réponse d'une recherche précédente, sans appel : quand un tour plus ancien de ce
    scénario, de la même requête (`source_query_hash`), l'a déjà comptée, elle n'est pas
    recomptée. La somme comptait chaque relance faite dans les douze heures du cache comme
    une identification de plus (audit A4-28). Rejouée sans tour plus ancien qui l'ait
    comptée (un cache écrit par un autre scénario de la même requête), elle compte : c'est
    la seule identification de ces notices pour cette revue. Ce que la somme écarte ainsi
    est gardé à part (`records_replayed_not_counted`), et la route PRISMA le sert, au total
    et tour par tour (`_sum_prisma_rounds`) : la carte affiche chaque tour entier à côté de
    la somme, et doit dire d'où vient l'écart. PUR : ne lit ni base ni horloge."""
    out = dict(figures or {})
    prev = previous if isinstance(previous, dict) else {}
    rounds = [r for r in (prev.get("rounds") or []) if isinstance(r, dict)]
    # The weekly search of the living review (`living_watch`) re-identifies every record of the
    # review each week: as a round, it would add the whole search to the sum every Sunday, and
    # push the review's own searches out of the last PRISMA_MAX_ROUNDS. Its figures are the
    # card's current ones; its new records reach the update's PRISMA through the versions.
    if str(out.get("method") or "") == "populate" and not out.get("living_watch"):
        out["replayed_sources"] = replayed_record_keys(out.get("source_outcomes"))
        rounds = rounds + [{k: out[k] for k in _PRISMA_ROUND_KEYS if out.get(k) is not None}]
        rounds = rounds[-PRISMA_MAX_ROUNDS:]
    out["rounds"] = rounds
    out["rounds_count"] = len(rounds)
    summed = _sum_prisma_rounds(rounds)
    by_source = summed["by_source"]
    out["records_by_source_all"] = by_source
    out["records_identified_databases_all"] = sum(by_source.values())
    out["records_replayed_not_counted"] = summed["replayed_not_counted"]
    out["records_identified_library_all"] = sum(int(r.get("records_identified_library") or 0)
                                                for r in rounds)
    # Le plancher d'un scénario sans historique : ce tour, plus ce qu'il a gardé des tours
    # d'avant. Une borne basse, parce que les doublons de ces tours ne sont plus comptés.
    kept = max(0, int(out.get("kept_previous_links") or 0))
    out["records_identified_floor"] = (
        int(out.get("records_identified_databases") or 0)
        + int(out.get("records_identified_library") or 0) + kept) if kept and len(rounds) <= 1 else None
    return out


def _store_prisma_identification(scenario_id: str, figures: dict) -> None:
    """Persiste les chiffres (colonne JSONB user_scenarios.prisma_identification), en
    gardant l'historique des tours de recherche (cf. `_prisma_with_rounds`) : chaque
    recherche écrasait les chiffres de la précédente, alors que PRISMA demande les
    enregistrements identifiés sur TOUTE la revue.

    best-effort : une colonne absente ou une panne ne doit jamais faire échouer un
    populate - le PRISMA retombe alors sur le calcul historique (cf. get_user_scenario_prisma)."""
    try:
        figures = _prisma_with_rounds(_load_prisma_identification(scenario_id), figures)
    except Exception as _e:                              # noqa: BLE001 - les chiffres du tour tiennent
        logger.warning(f"prisma rounds {scenario_id}: {_e}")
    try:
        with engine.begin() as _c:
            _c.execute(text("UPDATE user_scenarios SET prisma_identification = CAST(:f AS jsonb) "
                            "WHERE id = :sid"), {"f": json.dumps(figures), "sid": scenario_id})
    except Exception as _e:                              # noqa: BLE001
        logger.warning(f"prisma_identification {scenario_id}: {_e}")


def _load_prisma_identification(scenario_id: str) -> dict | None:
    """Chiffres stockés par le dernier populate / rebuild, ou None (scénario antérieur à
    cette comptabilité, ou colonne absente)."""
    try:
        with engine.connect() as _c:
            _raw = _c.execute(text("SELECT prisma_identification FROM user_scenarios WHERE id = :sid"),
                              {"sid": scenario_id}).scalar()
    except Exception:                                    # noqa: BLE001 - colonne absente
        return None
    if isinstance(_raw, str):
        try:
            _raw = json.loads(_raw)
        except Exception:                                # noqa: BLE001
            return None
    return _raw if isinstance(_raw, dict) and _raw.get("records_by_source") is not None else None


# ─────────────────────────────────────────────────────────────────────────────
# Déduplication GLOBALE du corpus : comptage « à la lecture » + marquage on-demand
# ─────────────────────────────────────────────────────────────────────────────
# MÊME clé d'identité d'article que _dedup_scenario_links (scope scénario), mais en
# colonnes NUES (sans alias) pour les requêtes globales : DOI › external_id normalisé
# (préfixe pmid/pmcid retiré, casse ignorée) › titre normalisé ≥ 20 › id. Deux DOI
# différents n'y sont donc jamais réunis ; seule la dédup d'un scénario fait adopter à
# une notice sans DOI le DOI unique de son titre. On PARTITIONNE toujours par
# project_context (un « literev » et un « gesica » de même titre ne sont PAS des doublons
# - cf. l'index unique partiel uq_litdoc_title_norm_doi sur (project_context,…)).
_DUP_KEY_SQL = """COALESCE(
    NULLIF(lower(btrim(doi)), ''),
    NULLIF('ext:' || lower(btrim(regexp_replace(external_id, '^(pmid|pmcid):', '', 'i'))), 'ext:'),
    CASE WHEN title_norm IS NOT NULL AND length(title_norm) >= 20 THEN 'tn:' || title_norm END,
    'id:' || id::text
)"""

# ids (+ project_context) des lignes NON canoniques = les doublons réels, calculés À LA
# LECTURE : aucune écriture, aucune dépendance au flag is_duplicate (qu'aucun runtime ne
# pose). Sert au « badge doublons », au statut dédup et à l'aperçu de maintenance → les
# compteurs affichés reflètent la réalité même si le script de dédup n'a jamais tourné.
_DUP_IDS_SQL = f"""
    SELECT id, project_context FROM (
        SELECT id, project_context,
               ROW_NUMBER() OVER (PARTITION BY project_context, {_DUP_KEY_SQL} ORDER BY id) AS rn
        FROM literature_document
    ) _g WHERE rn > 1
"""

# Doublons « à purger » = détectés par la clé de contenu (_DUP_IDS_SQL) UNION ceux DÉJÀ
# marqués is_duplicate (script de dédup manuel / historique). On ne remplace donc jamais
# le contrat existant fondé sur le flag ; on l'ÉLARGIT à la détection par contenu.
_DUP_ANY_IDS_SQL = f"""
    SELECT id, project_context FROM literature_document WHERE is_duplicate IS TRUE
    UNION
    SELECT id, project_context FROM ({_DUP_IDS_SQL}) _c
"""

# Marque is_duplicate=TRUE + canonical_id (plus petit id du groupe) sur les doublons réels.
# Idempotent (garde IS DISTINCT FROM). Utilisé UNIQUEMENT par la maintenance corpus
# on-demand (jamais en tâche de fond silencieuse) : geste explicite, prévisualisé et
# sauvegardé, donc toute correction de compteur qui en découle est transparente.
_DUP_FLAG_UPDATE_SQL = f"""
    WITH ranked AS (
        SELECT id, MIN(id) OVER (PARTITION BY project_context, {_DUP_KEY_SQL}) AS keep_id
        FROM literature_document
    )
    UPDATE literature_document d
    SET is_duplicate = TRUE, canonical_id = r.keep_id
    FROM ranked r
    WHERE d.id = r.id AND r.id <> r.keep_id
      AND (d.is_duplicate IS DISTINCT FROM TRUE OR d.canonical_id IS DISTINCT FROM r.keep_id)
"""


def _count_corpus_duplicates(conn, project_context: str | None = None) -> int:
    """Nombre de documents DOUBLONS calculé à la lecture = détectés par la clé de contenu
    (même identité que la dédup) UNION ceux déjà marqués is_duplicate. Honnête sans exiger
    qu'un script ait posé le flag. `project_context=None` → tous projets confondus."""
    if project_context:
        return int(conn.execute(
            text(f"SELECT COUNT(*) FROM ({_DUP_ANY_IDS_SQL}) x WHERE x.project_context = :ctx"),
            {"ctx": project_context},
        ).scalar() or 0)
    return int(conn.execute(
        text(f"SELECT COUNT(*) FROM ({_DUP_ANY_IDS_SQL}) x")
    ).scalar() or 0)


# ─────────────────────────────────────────────────────────────────────────────
# Live federated search
# ─────────────────────────────────────────────────────────────────────────────

#: Mots que la syntaxe de PubMed laisse derrière elle (les crochets retirés, le tag
#: reste un mot) et liaisons sans valeur de recherche. « mh » et « tiab » cherchés comme
#: des termes, c'est ce que cinq sources sur douze ont reçu du scénario HPAI.
_TAG_WORDS = {
    "mh", "majr", "tiab", "ti", "ab", "tw", "dp", "pt", "la", "sb", "mesh", "terms",
    "title", "abstract", "noexp", "publication", "type", "all", "fields", "author",
    "journal", "subheading", "supplementary", "concept", "words",
}
_FILLER_WORDS = {"a", "an", "the", "of", "in", "on", "to", "and", "or", "not", "by",
                 "for", "with", "at", "as", "is", "are"}


def _terms_in_order(node) -> list[str]:
    """Les termes d'un sous-arbre, dans l'ordre, ceux sous un NOT exclus.

    Un terme nié est ce que la requête REFUSE : le repli mots-clés le cherchait, parce
    qu'il se contentait de retirer le mot « not » et de garder ses voisins. Une requête
    « ... NOT H1N1 » demandait donc du H1N1 aux sources en repli."""
    if not isinstance(node, tuple):
        return []
    if node[0] == "term":
        return [node[1]]
    if node[0] == "not":
        return []
    if node[0] in ("and", "or"):
        out: list[str] = []
        for child in node[1]:
            out.extend(_terms_in_order(child))
        return out
    return []


def _and_conjuncts(node) -> list:
    """Les conjoints d'un ET, les ET imbriqués dépliés ; [node] pour tout autre noeud."""
    if isinstance(node, tuple) and node[0] == "and":
        out: list = []
        for child in node[1]:
            out.extend(_and_conjuncts(child))
        return out
    return [node]


def _plain_keywords(query: str, max_words: int = 8) -> str:
    """Convertit une requête booléenne en mots-clés simples pour les API qui
    n'acceptent PAS la syntaxe booléenne (OpenAlex `search` renvoie 400, les
    serveurs de prépublications n'ont pas de recherche plein-texte).

    Les mots sont pris UN PAR CONJONCTION, à tour de rôle, et non dans l'ordre du texte.
    La version positionnelle gardait les `max_words` premiers mots, donc le PREMIER bloc
    de concept et lui seul : sur le scénario HPAI, une requête de 3 075 caractères
    structurée en « (exposition OU fomites OU transmission OU perception) ET (virus
    aviaires) SAUF H1N1 » devenait « environmental exposure mh tiab exposure,
    occupational diseases disease ». Pas un terme de grippe. L'ancre de la revue, le bloc
    ET qui dit de quelle maladie il s'agit, n'atteignait aucune des cinq sources en repli,
    qui ont rapporté 6 644 notices depuis arXiv et 5 794 depuis CORE pour une revue sur la
    grippe aviaire. Un tour de table garantit à chaque conjonction d'être représentée.

    PUR/testable : aucune entrée/sortie."""
    import re as _re
    # Les tags de champ D'ABORD : `_strip_field_tags` enlève `[mh]` en entier, là où un
    # simple retrait des crochets laissait `mh` dans les mots cherchés.
    plain = _strip_field_tags(query or "")

    groups: list[list[str]] = []
    parsed = False
    try:
        ast = _parse_boolean_ast(_tokenize_boolean(plain))
        if ast is not None:
            parsed = True
            # Chaque conjonction, ET imbriqués dépliés : une recherche à facettes jointes
            # par ET arrive pliée (« ((F1) AND (F2)) AND (F3) »), et la première facette ne
            # doit pas prendre la place de la deuxième dans le tour de table.
            groups = [_terms_in_order(child) for child in _and_conjuncts(ast)]
    except Exception:                                    # noqa: BLE001 - repli positionnel
        parsed = False
    groups = [g for g in groups if g]
    # L'arbre a été lu et ne contient AUCUN terme positif (« NOT "H5N1" ») : la réponse est
    # « rien ». Retomber sur le balayage positionnel rendrait justement le terme nié, qui
    # est l'ancien bug : il retirait le mot « not » et gardait ses voisins.
    if parsed and not groups:
        return ""

    def _add(word: str, into: list[str]) -> None:
        wl = word.strip().lower().strip(",;:.")
        if not wl or wl in _TAG_WORDS or wl in _FILLER_WORDS or wl in into:
            return
        into.append(wl)

    words: list[str] = []
    if groups:
        # Tour de table : le i-ème terme de chaque conjonction avant de passer au i+1-ème,
        # pour qu'aucun bloc ne soit muet même quand le budget est petit.
        for depth in range(max(len(g) for g in groups)):
            for g in groups:
                if depth >= len(g) or len(words) >= max_words:
                    continue
                # La graphie d'origine, ponctuation séparée sauf le point dans un mot
                # (« 2.3.4.4b » reste un mot-clé, non quatre).
                for w in _re.split(r"[\s\*\"()\[\]]+", _api_phrase(g[depth])):
                    if len(words) >= max_words:
                        break
                    _add(w, words)
            if len(words) >= max_words:
                break
    else:
        for w in _re.split(r"[\s\*\"()\[\]]+", _re.sub(r"[\[\]]", " ", plain)):
            if len(words) >= max_words:
                break
            _add(w, words)
    return " ".join(words[:max_words])


@app.get("/user-scenarios/{scenario_id}/search-strategy")
def get_search_strategy(scenario_id: str, lang: str | None = Query(None, max_length=8),
                        x_api_key: str | None = Header(default=None)) -> dict[str, Any]:
    """Returns the stored search_strategy JSON for this scenario.

    A missing or degraded strategy (generated during an OpenAI outage: the raw query echoed
    back) is regenerated and stored only when the request carries the write key, which the
    scenario page sends. A visitor's read stays a read: it used to pay a model call and
    write the scenario on every open, without any key. Without the key the stored value is
    returned as it is, with `degraded: true` (without a proposed correction either way:
    that is offered on the search screen, and the choice belongs to the user)."""
    row = _get_user_scenario_or_404(scenario_id)
    query = row["query"]
    strategy = row.get("search_strategy")
    # Régénérer si absent OU si la valeur stockée est un repli dégradé (p. ex.
    # généré pendant une panne de quota OpenAI → requête brute échoée). On ne
    # persiste QUE les stratégies valides, pour ne pas figer un cache empoisonné.
    if _strategy_is_degraded(strategy, query):
        if key_is_valid(x_api_key):
            strategy = _strategy_in_lang(_generate_search_strategy(query), lang)
            if not _strategy_is_degraded(strategy, query):
                try:
                    with engine.begin() as conn:
                        conn.execute(text("""
                            UPDATE user_scenarios SET search_strategy = CAST(:strategy AS jsonb) WHERE id = :id
                        """), {"id": scenario_id, "strategy": json.dumps(_strategy_to_store(strategy))})
                except Exception as _e:
                    logger.warning(f"get_search_strategy store error: {_e}")
        else:
            strategy = dict(strategy) if isinstance(strategy, dict) else {"general": query, "pubmed": query}
            strategy["degraded"] = True
    out = dict(strategy) if isinstance(strategy, dict) else {}
    # La question sur laquelle les deux scores jugent, lue à part : elle vit dans sa propre
    # colonne, et non dans ce JSON, pour qu'une stratégie régénérée ne l'emporte pas.
    # `null` dit que personne ne l'a posée (les scores lisent la stratégie), "" qu'il n'y
    # avait rien à ajouter.
    try:
        with engine.connect() as _qc:
            _qrow = _qc.execute(text(
                "SELECT scoring_question, scoring_question_by FROM user_scenarios "
                "WHERE id = :id"), {"id": scenario_id}).mappings().first()
        out["scoring_question"] = " ".join(str((_qrow or {}).get("scoring_question") or "").split()) or None
        out["scoring_question_by"] = (_qrow or {}).get("scoring_question_by")
    except Exception as _e:                                  # noqa: BLE001 - la stratégie reste
        logger.warning(f"get_search_strategy scoring question {scenario_id}: {_e}")
    return out


def _plan_years(row: dict) -> tuple[int | None, int | None]:
    from .sources import pubmed_year_bounds                  # lazy: a later module
    return pubmed_year_bounds(row.get("filters"))


def _source_plan_payload(query: str, pubmed: str | None = None,
                         widen: bool | None = None, epmc_full_text: bool = False,
                         years: tuple[int | None, int | None] = (None, None)) -> dict[str, Any]:
    """The plan of a query, with the shortcuts a screen reads at a glance.

    One shape for both callers: the search page, which has a query and no scenario yet,
    and the scenario's strategy tab, which has a scenario."""
    plan = source_query_plan(query, pubmed=pubmed, widen=widen, epmc_full_text=epmc_full_text)
    if years != (None, None):
        from .sources import period_params, period_query, pubmed_years_term      # lazy: a later module
        for r in plan:
            r["sent"] = [pubmed_years_term(q, *years) if r["source"] == "pubmed"
                         else period_query(r["source"], q, *years) for q in r["sent"]]
            limits = period_params(r["source"], *years)
            if limits:
                r["limits"] = ", ".join(f"{k}={v}" for k, v in limits.items())
    return {
        "query_chars": len(query),
        "query": query,
        "plan": plan,
        # What a reader wants at a glance: nothing to worry about, or which sources are
        # adapted. `reduced` is the only one that loses terms; `parts` and `body` do not.
        "whole": [r["source"] for r in plan if r["how"] == "whole"],
        "body": [r["source"] for r in plan if r["how"] == "body"],
        "parts": {r["source"]: r.get("parts") for r in plan if r["how"] == "parts"},
        "reduced": [r["source"] for r in plan if r["how"] == "reduced"],
        "keywords": [r["source"] for r in plan if r["how"] == "keywords"],
    }


def _federated_boolean(row: dict) -> tuple[str, str, str]:
    """(general, pubmed, where it came from) for a scenario row: the boolean the federation
    ACTUALLY sends, not the question that was typed.

    `_run_user_scenario_populate` federates `search_strategy.general` and gives PubMed
    `search_strategy.pubmed`; it falls back to the raw query only when the stored strategy
    is absent or degraded, which is exactly `_strategy_is_degraded`. The plan read the raw
    query instead, so a scenario created from a natural-language question was told that
    every database would get keywords when in truth they all got the generated boolean.
    PURE: reads the row it is handed, nothing else."""
    query = (row.get("query") or "").strip()
    strategy = row.get("search_strategy")
    if isinstance(strategy, dict) and not _strategy_is_degraded(strategy, query):
        general = str(strategy.get("general") or query)
        return general, str(strategy.get("pubmed") or general), "strategy"
    return query, query, "query"


def _facet_label(text_: str, limit: int = 80) -> str:
    """A facet named in a note: its text, cut at `limit` characters."""
    t = " ".join((text_ or "").split())
    return t if len(t) <= limit else t[:limit - 3].rstrip() + "..."


def _federated_queries(row: dict, general: str | None = None, pubmed: str | None = None) -> dict[str, Any]:
    """What the populate federates for a scenario row, with no model call: the boolean and
    the PubMed variant of `_federated_boolean` (or the `general` and `pubmed` given, a
    strategy just saved), folded with the scenario's facets as the populate folds them
    (`_fold_facets_for_federation`, same facets, same order, same operators, same length
    bound). The plan and the live panel read it, so neither describes another search than
    the one that runs. They used to read `search_strategy` alone, so a scenario with an OR
    facet was planned and previewed on its main boolean only; and the AND facets were sent
    to no database at all.

    A natural-language facet is translated from the strategy cache only
    (`_strategy_without_model`), the translation the search will send, since it reads the
    same cache first: a plan and a preview cost nothing. A facet only the model could
    translate is left out and named in `untranslated`; an OR facet the search leaves out too
    (too long) is named in `skipped`. `note` says both in one line, for each source's note,
    and is empty when every facet is in the query. `facets` counts the facets folded in,
    `and_facets` those joined by AND. `source` is where the main boolean came from
    (`strategy` or `query`)."""
    source = "strategy"
    if general is None:
        general, pubmed, source = _federated_boolean(row)
    pubmed = pubmed or general
    # Whether the search widens PubMed's query, read BEFORE the facets are folded: as the
    # populate reads it (`_pubmed_written_by_model`), the main variant is the model's when
    # it differs from the general strategy and the strategy was not pasted. A folded
    # natural facet widens its own part (`_fold_facets_for_federation`).
    _strategy = row.get("search_strategy") if isinstance(row.get("search_strategy"), dict) else {}
    pubmed_widen = (str(_strategy.get("input_kind") or "").strip().lower() != "boolean"
                    and _strategy.get("pubmed_by") != "reviewer"
                    and " ".join(pubmed.split()) != " ".join(general.split()))
    combinator = row.get("combinator") if row.get("combinator") in ("union", "intersection") else "union"
    skipped: list[str] = []
    untranslated: list[str] = []
    n_facets = 0
    try:
        general, pubmed, n_facets = _fold_facets_for_federation(
            general, pubmed, row.get("sub_queries"), combinator,
            translate=_strategy_without_model, skipped=skipped, untranslated=untranslated)
    except Exception as _e:                                  # noqa: BLE001 - as the populate
        logger.warning(f"_federated_queries {row.get('id')}: facets: {_e}")
    clean = _normalize_sub_queries(row.get("sub_queries"))
    and_texts = [f["text"] for f, op in zip(clean[1:], _facet_ops(clean, combinator), strict=True)
                 if op == "and"] if len(clean) >= 2 else []
    n_and = sum(1 for t in and_texts if t not in untranslated)
    notes = ([f'facet not shown: "{_facet_label(t)}" has no boolean translation yet; the '
              f'search writes one with the model and adds it to this query' for t in untranslated]
             + [f'OR facet sent to no database, too long for the query: "{_facet_label(t)}" '
                f'(matched in the library only)' for t in skipped])
    return {"general": general, "pubmed": pubmed, "pubmed_widen": pubmed_widen,
            "source": source, "facets": n_facets,
            "and_facets": n_and, "skipped": skipped, "untranslated": untranslated,
            "note": "; ".join(notes)}


def scenario_source_hash(scenario_id: str, row: dict | None = None) -> str:
    """The key the last search wrote this scenario's source cache under.

    Read from the PRISMA figures when the search recorded it there, because deriving it
    again outside the job would mean re-translating a natural-language question with the
    model and re-widening the OR facets: a key derived slightly differently reads as "no
    answer is cached", and asking for one database again would then query all thirteen.

    Derived from the row for a scenario searched before the key was recorded. For a pasted
    strategy, which is every partner review, that derivation is byte for byte the old key,
    so those caches stay readable."""
    try:
        stored = (_load_prisma_identification(scenario_id) or {}).get("source_query_hash")
        if isinstance(stored, str) and stored:
            return stored
    except Exception as _e:                                  # noqa: BLE001 - fall back below
        logger.warning(f"scenario_source_hash {scenario_id}: {_e}")
    row = row or _get_user_scenario_or_404(scenario_id)
    general, _pubmed, _src = _federated_boolean(row)
    from .pipeline import _source_query_hash                  # lazy: a later module
    return _source_query_hash(row.get("query") or "", row.get("filters") or {},
                              LIVE_MAX_PER_SOURCE, "exhaustive", boolean=_boolean_as_read(general))


@app.get("/user-scenarios/{scenario_id}/source-query-plan")
def get_source_query_plan(scenario_id: str) -> dict[str, Any]:
    """What each database will receive of this scenario's strategy, BEFORE a search runs.

    Until now a reviewer learned this afterwards, from the PRISMA notes, and only for the
    sources that were reduced or split: a source that refused the query outright simply
    appeared as failed. The plan is computed with the same renderers and the same limits
    the search uses, so it costs a few milliseconds and no network, and every row now
    carries `sent`: the exact string that database receives, to paste into its own site and
    check the count LiteRev reports against the count the database reports.

    The facets of a multi-facet scenario are folded into the planned query as they are
    into the search's (`_federated_queries`), AND facets included: `query` is the whole
    boolean federated, `sent` shows each database receiving every facet, and a facet that
    could not be planned is named in each row's `note`."""
    row = _get_user_scenario_or_404(scenario_id)
    general, pubmed, source = _federated_boolean(row)
    fed = _federated_queries(row, general, pubmed)
    out = _source_plan_payload(fed["general"], pubmed=fed["pubmed"], widen=fed["pubmed_widen"],
                               epmc_full_text=searches_epmc_full_text(row.get("filters")),
                               years=_plan_years(row))
    _note_or_facets(out, fed)
    out["scenario_id"] = scenario_id
    # Which text was planned, so a screen never implies the typed question was federated.
    out["planned_from"] = source
    # The strategy's own PubMed variant, as stored (the screen edits it).
    out["pubmed_query"] = pubmed
    return out


def _note_or_facets(payload: dict[str, Any], fed: dict[str, Any]) -> None:
    """The facets of `_federated_queries` on a plan payload: how many are folded into the
    query (`facets_and_federated` of them joined by AND, so every database receives them),
    which ones are not in it, and why, in every row's `note`."""
    payload["facets_federated"] = fed["facets"]
    payload["facets_and_federated"] = fed["and_facets"]
    payload["facets_not_shown"] = list(fed["untranslated"])
    payload["facets_skipped"] = list(fed["skipped"])
    if fed["note"]:
        for r in payload.get("plan") or []:
            r["note"] = "; ".join(n for n in (r.get("note"), fed["note"]) if n)


# ── Une stratégie collée : gardée telle quelle, vérifiée, une correction PROPOSÉE ──────
# Décision du propriétaire du produit : une stratégie de revue collée passe par le chemin
# du modèle quelle que soit sa longueur, elle est utilisée TELLE QUE SAISIE, et si elle a
# une erreur réelle, une correction est PROPOSÉE à l'utilisateur, qui l'accepte ou garde
# sa requête. Jamais de réécriture silencieuse. Le prompt disait à la fois « préserve le
# booléen » et « 2 à 4 groupes de concepts au plus, des requêtes pas trop longues » : une
# stratégie de 3 000 caractères en ressortait raccourcie, sans que rien ne le dise.

#: La plus longue requête que la traduction en stratégie accepte. Une stratégie de revue
#: systématique écrite pour PubMed fait couramment 3 000 à 8 000 caractères (la requête
#: HPAI de production en fait 3 075) : la borne de 2 000 la refusait d'un 422.
SEARCH_STRATEGY_MAX_CHARS = 8000
#: Le plafond de la réponse du modèle. Une correction proposée réécrit la stratégie ENTIÈRE
#: (8 000 caractères, de l'ordre de 2 500 tokens), avec son explication ; une traduction,
#: ses synonymes. 1 500 coupait une correction en son milieu (finish_reason « length »).
SEARCH_STRATEGY_MAX_TOKENS = 6000
#: Le plafond du second essai quand le modèle refuse le premier sans dire le sien : la plus
#: basse des limites de sortie des modèles qu'on peut lui avoir pointés.
_SEARCH_STRATEGY_FALLBACK_TOKENS = 4096
#: Les champs d'une correction proposée : servis à l'écran de recherche, jamais enregistrés
#: sur un scénario (le choix appartient à l'utilisateur, et il le fait une fois).
_PROPOSAL_KEYS = ("proposed_query", "proposal_reason", "proposal_reasons", "proposal_issues")

_STRATEGY_OPERATOR_RE = re.compile(r"\b(AND|OR|NOT)\b")
_STRATEGY_FIELD_TAG_RE = re.compile(r"\[[A-Za-z][A-Za-z /:\-]{0,40}\]")
_TYPOGRAPHIC_DOUBLE_QUOTES = "“”„‟«»"


def _is_boolean_strategy(query: str) -> bool:
    """Une stratégie booléenne ÉCRITE : un opérateur en majuscules ou un tag de champ.

    Plus strict que `_looks_boolean`, qui compte aussi des guillemets ou des parenthèses :
    « influenza (H5N1) in poultry workers » reste une phrase à traduire, et c'est alors le
    modèle qui en juge. Une stratégie ainsi reconnue est gardée telle que saisie, quoi que
    le modèle en dise. PUR."""
    q = query or ""
    return bool(_STRATEGY_OPERATOR_RE.search(q) or _STRATEGY_FIELD_TAG_RE.search(q))


def _balance_parentheses(query: str) -> str:
    """Les parenthèses de `query` équilibrées comme la recherche les LIT
    (`_parse_boolean_ast`) : une fermante sans ouvrante ferme un groupe ouvert en tête de
    la requête, et ses ouvrantes manquantes sont écrites au début ; quand la retirer se lit
    exactement pareil (« (a OR b)) AND c »), elle est retirée, la correction la plus
    courte. Une ouvrante jamais fermée est fermée à la fin. Les phrases entre guillemets et
    les tags de champ ne comptent pas, comme pour le tokeniseur. Aucun terme n'est retiré.
    PUR."""
    out: list[str] = []
    depth = orphans = 0
    in_quote = in_tag = False
    for ch in query or "":
        if in_quote:
            in_quote = ch != '"'
        elif in_tag:
            in_tag = ch != "]"
        elif ch == '"':
            in_quote = True
        elif ch == "[":
            in_tag = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                orphans += 1
                continue                                  # fermante orpheline
            depth -= 1
        out.append(ch)
    removed = "".join(out).rstrip() + ")" * depth
    if not orphans:
        return removed
    opened = "(" * orphans + (query or "").rstrip() + ")" * depth
    same = _parse_boolean_ast(_tokenize_boolean(removed)) == _parse_boolean_ast(_tokenize_boolean(opened))
    return removed if same else opened


def _boolean_syntax_check(query: str) -> dict[str, Any]:
    """Ce qu'un booléen collé a de déséquilibré, dit SANS modèle, et la correction la plus
    prudente : {issues: [{kind, count}], fixed: str | None}.

    Le tokeniseur et le parseur de la recherche (`_tokenize_boolean`, `_parse_boolean_ast`)
    sont tolérants, et c'est ce qui rend l'erreur muette : un guillemet orphelin colle au
    mot voisin, une parenthèse fermante en trop est lue comme fermant un groupe ouvert en
    tête (ce que l'utilisateur doit vérifier), une ouvrante jamais fermée garde tout ce qui
    suit dans son groupe, des guillemets typographiques (“ ” « », ceux d'un traitement de
    texte) ne font pas une phrase, et une phrase entre apostrophes ('Monkey Pox*', la
    syntaxe d'Embase) n'est une phrase pour aucune des bases qui la reçoivent. Les
    parenthèses sont lues par CE tokeniseur : le contrôle voit ce que la recherche voit,
    même quand le modèle passe à côté. PUR."""
    t = query or ""
    issues: list[dict[str, Any]] = []
    n_typo = sum(t.count(c) for c in _TYPOGRAPHIC_DOUBLE_QUOTES)
    if n_typo:
        t = re.sub(r"«\s*", '"', t)
        t = re.sub(r"\s*»", '"', t)
        t = re.sub("[“”„‟]", '"', t)
        issues.append({"kind": "typographic_quotes", "count": n_typo})
    if t.count('"') % 2:
        # Le tokeniseur apparie les guillemets de gauche à droite : le dernier est
        # l'orphelin, et la recherche le lit comme s'il n'était pas là.
        _i = t.rfind('"')
        t = t[:_i] + t[_i + 1:]
        issues.append({"kind": "unpaired_quote", "count": 1})
    # Les apostrophes AVANT les parenthèses : une parenthèse dans une phrase n'en est pas une.
    t, n_single, n_orphan = _read_single_quotes(t)
    if n_single:
        issues.append({"kind": "single_quotes", "count": n_single})
    if n_orphan:
        issues.append({"kind": "unpaired_single_quote", "count": n_orphan})
    depth = closing = 0
    for kind, _v in _tokenize_boolean(t):
        if kind == "(":
            depth += 1
        elif kind == ")":
            if depth:
                depth -= 1
            else:
                closing += 1
    if closing:
        issues.append({"kind": "unmatched_closing_parenthesis", "count": closing})
    if depth:
        issues.append({"kind": "unclosed_parenthesis", "count": depth})
    if closing or depth:
        t = _balance_parentheses(t)
    fixed = t if issues else None
    # Une correction qui ne laisse rien à chercher n'en est pas une.
    if fixed is not None and _parse_boolean_ast(_tokenize_boolean(fixed)) is None:
        fixed = None
    return {"issues": issues, "fixed": fixed}


#: Ce que dit le contrôle sans modèle, dans les deux langues de l'interface.
_SYNTAX_REASONS: dict[str, dict[str, str]] = {
    "typographic_quotes": {
        "en": "Typographic quotes (“ ” « ») do not make a phrase for the search: the proposal "
              "uses straight quotes.",
        "fr": "Les guillemets typographiques (“ ” « ») ne font pas une phrase pour la recherche : "
              "la proposition met des guillemets droits.",
    },
    "unpaired_quote": {
        "en": "A double quote has no partner: the proposal removes the last one, which the "
              "search ignores anyway.",
        "fr": "Un guillemet double n'a pas son pendant : la proposition retire le dernier, que la "
              "recherche ignore de toute façon.",
    },
    "single_quotes": {
        "en": "Phrases in single quotes ('...'): {n}. The search reads them as phrases, but "
              "PubMed and the other databases only know double quotes: the proposal puts "
              "double quotes.",
        "fr": "Phrases entre apostrophes ('...') : {n}. La recherche les lit comme des phrases, "
              "mais PubMed et les autres bases ne connaissent que les guillemets doubles : la "
              "proposition met des guillemets doubles.",
    },
    "unpaired_single_quote": {
        "en": "Single quotes without a partner at the edge of a word (as in Monkeypox'): {n}. "
              "The search ignores them; the proposal removes them. An apostrophe inside a word "
              "(Men's) is kept.",
        "fr": "Apostrophes sans leur pendant au bord d'un mot (comme dans Monkeypox') : {n}. La "
              "recherche les ignore ; la proposition les retire. Une apostrophe dans un mot "
              "(Men's) reste.",
    },
    "unmatched_closing_parenthesis": {
        "en": "Closing parentheses without an opening one: {n}. The search reads each one as "
              "closing a group that starts at the beginning of the query, so nothing after it "
              "is lost; the proposal writes that grouping out. Check that it is the one you "
              "meant.",
        "fr": "Parenthèses fermantes sans ouvrante : {n}. La recherche lit chacune comme la fin "
              "d'un groupe ouvert au début de la requête, et rien de ce qui suit n'est perdu ; "
              "la proposition écrit ce groupement. Vérifiez que c'est bien celui que vous "
              "vouliez.",
    },
    "unclosed_parenthesis": {
        "en": "Opening parentheses never closed: {n}. The proposal closes them at the end of "
              "the query.",
        "fr": "Parenthèses ouvrantes jamais fermées : {n}. La proposition les ferme à la fin de "
              "la requête.",
    },
}
_GENERIC_PROPOSAL_REASON = {
    "en": "The query seems to contain an error: a correction is proposed.",
    "fr": "La requête semble contenir une erreur : une correction est proposée.",
}


def _syntax_reasons(issues: list[dict[str, Any]]) -> dict[str, str]:
    return {lang: " ".join(_SYNTAX_REASONS[i["kind"]][lang].replace("{n}", str(i.get("count", 1)))
                           for i in issues if i.get("kind") in _SYNTAX_REASONS)
            for lang in ("en", "fr")}


def _strategy_terms(query: str) -> int:
    return sum(1 for kind, _v in _tokenize_boolean(query or "") if kind == "TERM")


def _strategy_proposal(entered: str, model_query: object = None, model_reason: object = None) -> dict[str, Any]:
    """La correction PROPOSÉE d'une requête utilisée telle que saisie, ou {} : celle du
    modèle quand elle tient, sinon celle du contrôle sans modèle.

    Celle du modèle est écartée quand elle ne change rien (aux espaces près) ou quand elle
    perd plus d'un quart des termes d'une longue stratégie : une « correction » qui
    raccourcit une stratégie de revue est la simplification que ce chemin ne fait plus, et
    elle passerait inaperçue au milieu de 8 000 caractères. Une correction du modèle qui
    laisse des parenthèses ou des guillemets déséquilibrés est complétée par celle du
    contrôle. Rien n'est appliqué ici : l'utilisateur accepte, ou garde sa requête."""
    def _same(a: str, b: str) -> bool:
        return " ".join(a.split()) == " ".join(b.split())

    def _reasons(raw: object) -> dict[str, str]:
        if isinstance(raw, dict):
            got = {k: str(raw.get(k) or "").strip() for k in ("en", "fr")}
        else:
            got = {k: str(raw or "").strip() for k in ("en", "fr")}
        return {k: v for k, v in got.items() if v}

    entered = entered or ""
    check = _boolean_syntax_check(entered)
    issues = [i["kind"] for i in check["issues"]]
    proposal = model_query.strip() if isinstance(model_query, str) else ""
    if proposal and _same(proposal, entered):
        proposal = ""
    if proposal:
        n0, n1 = _strategy_terms(entered), _strategy_terms(proposal)
        if n0 >= 12 and n1 < 0.75 * n0:
            logger.warning(f"_strategy_proposal: correction du modèle écartée, elle perd des termes "
                           f"({n1} contre {n0} dans la stratégie saisie)")
            proposal = ""
    reasons: dict[str, str] = {}
    if proposal:
        reasons = _reasons(model_reason)
        rest = _boolean_syntax_check(proposal)
        if rest["fixed"]:
            proposal = rest["fixed"]
            extra = _syntax_reasons(rest["issues"])
            reasons = {k: " ".join(x for x in (reasons.get(k, ""), extra[k]) if x) for k in ("en", "fr")}
        issues = issues + ["model"]
    elif check["fixed"]:
        proposal = check["fixed"]
        reasons = _syntax_reasons(check["issues"])
    if not proposal or _same(proposal, entered):
        return {}
    reasons = {k: (reasons.get(k) or reasons.get("en" if k == "fr" else "fr") or _GENERIC_PROPOSAL_REASON[k])
               for k in ("en", "fr")}
    return {"proposed_query": proposal, "proposal_reasons": reasons, "proposal_issues": issues}


def _finish_strategy(query: str, result: object, strict: bool) -> dict[str, Any]:
    """La stratégie servie. Une stratégie booléenne saisie est gardée TELLE QUELLE : `general`
    et `pubmed` sont la requête saisie, au caractère près, quelle que soit sa longueur ; une
    phrase est traduite. Une requête utilisée telle que saisie est vérifiée, et sa correction
    éventuelle est PROPOSÉE (`proposed_query`, sa raison dans les deux langues) sans être
    appliquée. Calculé à chaque appel, jamais mis en cache : le cache garde la réponse du
    modèle. PUR (hors journal)."""
    out = dict(result) if isinstance(result, dict) else {}
    raw_query, raw_reason = out.get("proposed_query"), out.get("proposal_reason")
    for k in _PROPOSAL_KEYS:
        out.pop(k, None)
    kept = strict or str(out.get("input_kind") or "").strip().lower() == "boolean"
    if kept:
        out["general"] = query
        out["pubmed"] = query
    out["input_kind"] = "boolean" if kept else "natural"
    out["entered_query"] = query
    # Une correction n'a de sens que pour une requête utilisée telle que saisie : une phrase
    # traduite n'est pas lue, sa traduction l'est. Un repli dégradé utilise la saisie, lui.
    as_entered = (kept or bool(out.get("degraded"))
                  or str(out.get("general") or "").strip() == (query or "").strip())
    proposal = _strategy_proposal(query, raw_query if kept else None, raw_reason) if as_entered else {}
    out["proposed_query"] = proposal.get("proposed_query")
    out["proposal_reasons"] = proposal.get("proposal_reasons")
    out["proposal_issues"] = proposal.get("proposal_issues") or []
    out["proposal_reason"] = (proposal.get("proposal_reasons") or {}).get("fr")
    return out


def _strategy_in_lang(strategy: object, lang: str | None) -> dict[str, Any]:
    """La raison de la correction proposée dans la langue de l'interface (français par
    défaut, comme le reste de l'application). PUR."""
    out = dict(strategy) if isinstance(strategy, dict) else {}
    reasons = out.get("proposal_reasons") if isinstance(out.get("proposal_reasons"), dict) else {}
    if out.get("proposed_query") and reasons:
        lang_ = _norm_lang(lang) or "fr"
        out["proposal_reason"] = reasons.get(lang_) or reasons.get("fr") or reasons.get("en")
    return out


def _strategy_to_store(strategy: object) -> dict[str, Any]:
    """La stratégie telle qu'un scénario l'enregistre : sans correction proposée en
    attente, qui ne vaut que pour l'écran de recherche. PUR."""
    out = dict(strategy) if isinstance(strategy, dict) else {}
    for k in _PROPOSAL_KEYS:
        out.pop(k, None)
    return out


_RE_CEILING_REFUSED = re.compile(r"\b(max_tokens|max_completion_tokens)\b.{0,80}?"
                                 r"(too large|at most|maximum|exceed)", re.I | re.S)
_RE_CEILING_AT_MOST = re.compile(r"(?:at most|maximum(?: value)?(?: is| of)?)\s*(\d{3,6})", re.I)


def _ceiling_refused(exc: BaseException) -> int | None:
    """Le plafond à redemander quand le modèle refuse celui de la requête, ou None si
    l'erreur est autre. L'API répond « max_tokens is too large: 6000. This model supports at
    most 4096 completion tokens » : refusée avant toute lecture, la requête ne coûte rien,
    et `llm_usage` ne répare que les paramètres refusés, pas leurs valeurs. PUR."""
    msg = str(exc or "")
    if not _RE_CEILING_REFUSED.search(msg):
        return None
    m = _RE_CEILING_AT_MOST.search(msg)
    n = int(m.group(1)) if m else _SEARCH_STRATEGY_FALLBACK_TOKENS
    return max(256, min(n, SEARCH_STRATEGY_MAX_TOKENS - 1))


_STRATEGY_SYSTEM_PROMPT = (
    "You are a systematic review librarian. The user gives EITHER a natural-language research "
    "question OR a Boolean search strategy they wrote (AND/OR/NOT operators, quoted phrases, "
    "parentheses, field tags such as [tiab] or [Mesh]). Decide which it is, and set "
    "\"input_kind\" to \"boolean\" or \"natural\".\n"
    "If it is a BOOLEAN strategy:\n"
    "- It is used exactly as the user wrote it, however long. Do NOT rewrite, shorten, "
    "simplify, reorder or translate it, and do not repeat it: leave \"general\" and \"pubmed\" "
    "empty, and say in \"explanation\" that the strategy was kept as entered.\n"
    "- CHECK it for real errors only: unbalanced parentheses or double quotes; operators that "
    "make no sense (an operator doubled, an operator at the start or the end of a group, NOT "
    "with nothing after it); misspelled or lowercase operators clearly meant as operators "
    "(ANDD, OT, \"and\" between two parenthesized groups), but a lowercase \"and\" inside a "
    "heading or a tagged phrase (Sexual and Gender Minorities[Mesh]) is part of its name, as "
    "PubMed reads it, and is not an error; a group that cannot match anything "
    "(an empty group, X AND NOT X); a misused PubMed field tag (a tag that does not exist, "
    "such as [tiabs], or a tag placed on an operator). Style, synonyms, missing concepts and "
    "breadth are NOT errors.\n"
    "- If you find at least one real error, put in \"proposed_query\" the WHOLE strategy with "
    "only those errors corrected and every other character unchanged, and in "
    "\"proposal_reason\" one or two sentences saying what is wrong and what you changed, in "
    "English under \"en\" and in French under \"fr\". Otherwise leave both empty.\n"
    "If it is NATURAL language: translate it into a Boolean query. \"general\" uses AND/OR/NOT "
    "and quotes for phrases; \"pubmed\" is the PubMed version with MeSH terms [MeSH Terms] and "
    "field tags [Title/Abstract]. The search must not miss a relevant article: screening comes "
    "after it. Keep ONLY the concepts without which an article cannot be relevant, joined by "
    "AND: usually two (the condition or population, and the intervention, exposure or "
    "phenomenon studied), a third only when the question is meaningless without it. NEVER "
    "require a group for an outcome, efficacy or safety, a comparator, a study design, an "
    "analysis method, a duration or a setting: many relevant abstracts do not state them; when "
    "one of them is the only thing that names the phenomenon, add its terms with OR inside the "
    "phenomenon's group. When the question joins several interventions or conditions, they go "
    "in ONE group with OR. A group holds one concept: its exact term, its true synonyms, "
    "acronyms, older names, spelling variants, singular and plural, and its subtypes, all of "
    "them, since a missing synonym loses articles. Write each in the shortest form authors use "
    "(statin, not high-dose statin therapy): a long phrase matches almost no abstract. An idea "
    "made of two concepts is written as two groups, never as one phrase that joins them. For "
    "an action or a change, give its everyday words and their truncations (vaccin*, "
    "immuniz*), not only its technical name. Never widen a group to a broader or a "
    "neighbouring concept the question does not name (a question on the postpartum period is "
    "not one on pregnancy, birth or maternal health; a question on COVID-19 is not one on "
    "pandemics), and never put in a group, on its own, a word most articles carry (health, "
    "risk, impact, women, patients). Put EVERY term of several words between double quotes. "
    "Leave \"proposed_query\" and \"proposal_reason\" empty.\n"
    "Return ONLY valid JSON with these fields:\n"
    '{"input_kind": "boolean or natural",\n'
    '"general": "the Boolean query, empty for a Boolean input",\n'
    '"pubmed": "the PubMed query, empty for a Boolean input",\n'
    '"explanation": "1-2 sentences on the term choices, or that the strategy was kept as entered",\n'
    '"synonyms": [["term1", "synonym1a", "synonym1b"], ["term2", "synonym2a"]],\n'
    '"proposed_query": "the corrected strategy, or an empty string",\n'
    '"proposal_reason": {"en": "1-2 sentences, or empty", "fr": "1-2 phrases, ou vide"}}\n'
    "Never write the em dash character; use a comma, a colon or a hyphen."
)


# Cache mémoire des traductions naturel→booléen. La fonction est DÉTERMINISTE
# (temperature=0, seed=42) → même requête, même stratégie : on évite de rappeler le
# LLM à chaque frappe débouncée de /search-facets puis à nouveau à la recherche. Seuls
# les résultats VALIDES sont mis en cache (jamais un repli dégradé → réessai quand la
# clé/OpenAI redevient disponible). Borné par un flush simple à la capacité.
_STRATEGY_CACHE: dict[str, dict] = {}
_STRATEGY_CACHE_MAX = 512


def _strategy_key(query: str) -> str:
    """Clé de cache NORMALISÉE : minuscules + espaces compactés + rognés. La même
    phrase en langage naturel (à la casse et aux espaces près) mappe donc toujours
    sur la même stratégie booléenne - condition d'un résultat déterministe."""
    return re.sub(r"\s+", " ", (query or "").strip().lower())


#: La VERSION du prompt de la stratégie, dans sa clé de cache, comme pour la question de
#: scoring (`_SCORING_QUESTION_PROMPT_VERSION`) : sans elle, une stratégie écrite pour une
#: phrase était resservie pour toujours, et améliorer le prompt n'atteignait que les
#: phrases jamais vues (audit A2-17). À incrémenter à chaque changement du prompt qui doit
#: produire une autre stratégie.
#:   v1 : la première version portant un numéro (les clés d'avant, sans numéro, sont
#:        laissées en place et ne sont plus lues).
#:   v2 : un groupe garde le concept de la question et ses vrais synonymes, jamais un concept
#:        plus large ou voisin (« postpartum » n'est pas « pregnancy »).
#:   v3 : la forme la plus courte de chaque terme, deux concepts en deux groupes, et une
#:        réécriture quand PubMed ne trouve presque rien (`_rewrite_narrow_strategy`).
_STRATEGY_PROMPT_VERSION = 3

#: Under this many PubMed records on titles and abstracts, a strategy written from a question is
#: sent back to its writer once. On nine published reviews (25 December 2026) the strategies
#: under it found 9 of the 73 articles expected, one of them none of 35.
STRATEGY_NARROW_BELOW = 200
#: A rewriting that finds more than this is not kept: it left the question (53 records became
#: 18,088 for a rare laboratory task). The figure from which the wizard calls a search wide.
STRATEGY_REWRITE_MAX = 5_000


def _open_truncated_phrases(general: str) -> str:
    """A model's strategy with each truncated phrase written as its words: « "white matter
    hyperintensit*" » becomes « ("white matter" AND hyperintensit*) ». Only PubMed truncates
    inside a phrase; the other databases drop the star and look for the stem as a word, which no
    abstract holds (1 of 10 expected articles on Europe PMC, 25 December 2026). Never applied to
    a strategy a reviewer wrote. PURE."""
    def _open(m) -> str:
        words = m.group(1).split()
        if len(words) == 1:
            return f"{words[0]}*"
        head = " ".join(words[:-1])
        return f'("{head}" AND {words[-1]}*)' if len(words) > 2 else f"({head} AND {words[-1]}*)"
    return re.sub(r'"([^"*]*\w)\*"', _open, general or "")


def _strategy_groups(general: str) -> list[str]:
    """The groups a strategy joins by AND, each for PubMed on titles and abstracts, exclusions
    left out. [] when it joins none. PURE."""
    portable = _portable_boolean(general or "")
    if not (portable and _looks_boolean(portable)):
        return []
    try:
        ast = _positive_boolean(_parse_boolean_ast(_tokenize_boolean(portable)))
    except Exception:                                        # noqa: BLE001 - no group to count
        return []
    if ast is None or ast[0] != "and":
        return []
    return [g for g in (_boolean_to_pubmed_tiab(c, top=False) for c in ast[1]) if g]


def _rewrite_narrow_strategy(first: dict, answer, count) -> dict:
    """`first`, or its rewriting when PubMed finds fewer than STRATEGY_NARROW_BELOW records for
    it on titles and abstracts. The writer is told how many each group finds alone and answers
    once (`answer(message)`, the parsed JSON); its rewriting is kept only when it is a boolean
    that finds more, up to STRATEGY_REWRITE_MAX, and carries `broadened` ({before, after}), which the interface says.
    `count(term)` is PubMed's count. Whatever fails, the first strategy stands."""
    try:
        whole = pubmed_title_abstract(str(first.get("general") or ""))
        groups = _strategy_groups(str(first.get("general") or ""))
        if not whole or len(groups) < 2 or len(groups) > 8:
            return first
        before = count(whole)
        if before >= STRATEGY_NARROW_BELOW:
            return first
        lines = "\n".join(f"- {count(g)} records for {g}" for g in groups)
        second = answer(
            f"PubMed finds only {before} records for this strategy on titles and abstracts: it "
            f"misses relevant articles. Each group alone finds:\n{lines}\n"
            "Write the strategy again, less strict, following the same rules: replace the long "
            "phrases with the short words authors use, split a phrase that joins two concepts, "
            "add the missing synonyms and everyday words, and remove any group a relevant "
            "abstract could leave out. Stay on the question. Return the same JSON.")
        if not isinstance(second, dict) or _strategy_is_degraded(second):
            return first
        after = count(pubmed_title_abstract(str(second.get("general") or "")) or whole)
        if after <= before or after > STRATEGY_REWRITE_MAX:
            return first
        return {**second, "input_kind": "natural", "broadened": {"before": before, "after": after}}
    except Exception as e:                                   # noqa: BLE001 - never blocks a search
        logger.warning(f"narrow strategy not rewritten ({type(e).__name__})")
        return first


def _pubmed_count(term: str) -> int:
    """How many records PubMed announces for `term`."""
    from .sources import pubmed_esearch  # lazy: sources is loaded after this module
    return int(pubmed_esearch(term, 0, 0, timeout=15).get("count") or 0)


def _strategy_cache_key(query: str, strict: bool) -> str:
    """La clé de cache d'une requête. Une phrase : sa forme normalisée (`_strategy_key`).
    Une stratégie écrite : son texte EXACT, espaces compactés, la casse d'un opérateur y
    ayant un sens (« and » n'est pas « AND » pour PubMed) et sa vérification ne valant que
    pour elle. Le préfixe dit la nature (`b` écrite, `n` phrase) ET la version du prompt.
    Au-delà de 2 000 caractères, l'empreinte du texte : `query_key` est la clé
    primaire d'un index btree, dont une entrée ne passe pas ~2 700 octets, et une stratégie
    de 8 000 caractères n'aurait jamais été enregistrée."""
    head = f"{'b' if strict else 'n'}{_STRATEGY_PROMPT_VERSION}:"
    key = head + (re.sub(r"\s+", " ", (query or "").strip()) if strict else _strategy_key(query))
    if len(key) > 2000:
        import hashlib
        key = f"{head}sha256:{hashlib.sha256(key.encode('utf-8')).hexdigest()}"
    return key


#: Le caractère d'échappement des LIKE de la correspondance locale, dit dans chaque LIKE.
#: Postgres l'applique par défaut, mais le dire protège d'un `standard_conforming_strings`
#: différent et rend le motif lisible dans le journal.
LIKE_ESCAPE_SQL = "ESCAPE '\\'"


def _like_escape(needle: str) -> str:
    """Un terme tel qu'un LIKE doit le recevoir : ses `\\`, `%` et `_` échappés, pour qu'ils
    valent eux-mêmes. Un « _ » dans un terme (« sars_cov », un identifiant) valait
    « n'importe quel caractère », et « % » tout (audit A2-16). Pure."""
    return (needle or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _strategy_without_model(query: str) -> dict | None:
    """La stratégie que `_generate_search_strategy` rendrait pour `query`, sans JAMAIS
    appeler le modèle : celle de son cache (mémoire, puis base), ou, sans clé OpenAI, la
    requête telle quelle en mode dégradé, comme lui. None quand seul le modèle la donnerait.

    La première moitié de `_generate_search_strategy`, qui la lit d'abord : le plan et le
    panneau en direct, qui ne coûtent rien, traduisent une facette par cette fonction
    (`_federated_queries`) et lisent donc la traduction que la recherche enverra."""
    _strict = _is_boolean_strategy(query)
    _cache_key = _strategy_cache_key(query, _strict)
    _cached = _STRATEGY_CACHE.get(_cache_key)
    if _cached is not None:
        return _finish_strategy(query, _cached, _strict)
    # Cache PERSISTANT (DB) : même clé normalisée → MÊME stratégie à travers les
    # requêtes, les redémarrages et les workers. C'est ce qui garantit qu'une même
    # phrase produit toujours le même booléen (fin de « Main 57 vs sous-requête 56 »).
    try:
        with engine.connect() as _scc:
            _srow = _scc.execute(text(
                "SELECT strategy FROM search_strategy_cache WHERE query_key = :k"),
                {"k": _cache_key}).mappings().first()
        if _srow and isinstance(_srow["strategy"], dict):
            _STRATEGY_CACHE[_cache_key] = dict(_srow["strategy"])
            return _finish_strategy(query, _srow["strategy"], _strict)
    except Exception as _ce:
        logger.warning(f"_generate_search_strategy DB cache read: {_ce}")
    if not os.getenv("OPENAI_API_KEY"):
        return _finish_strategy(query, {"general": query, "pubmed": query, "explanation": "",
                                        "synonyms": [], "degraded": True}, _strict)
    return None


def _generate_search_strategy(query: str) -> dict:
    """La stratégie booléenne d'une requête, par le modèle `bulk`. Une phrase est traduite
    (`general` : booléen ; `pubmed` : MeSH et tags de champ ; `explanation`, `synonyms`).
    Une stratégie booléenne saisie est gardée TELLE QUELLE, quelle que soit sa longueur, et
    vérifiée : une erreur réelle donne une correction PROPOSÉE (`proposed_query`,
    `proposal_reasons`), jamais appliquée (cf. `_finish_strategy`). `entered_query` porte la
    requête saisie, `input_kind` ce qu'elle était.

    Résultats déterministes mis en cache (mémoire puis base) ; renvoie une COPIE."""
    _known = _strategy_without_model(query)
    if _known is not None:
        return _known
    _strict = _is_boolean_strategy(query)
    _cache_key = _strategy_cache_key(query, _strict)
    openai_key = os.getenv("OPENAI_API_KEY")
    try:
        from llm_usage import LLMTruncated as _LLMTruncated, MeteredOpenAI as _OAI_ss, json_content as _json_content
        _client = _OAI_ss(api_key=openai_key)
        _messages = [{"role": "system", "content": _STRATEGY_SYSTEM_PROMPT},
                     {"role": "user", "content": f"Research query: {query}"}]

        def _ask(ceiling: int):
            return _client.chat.completions.create(
                model=_model("bulk"),
                messages=_messages,
                temperature=0,
                seed=42,
                # Une correction réécrit la stratégie entière : cf. SEARCH_STRATEGY_MAX_TOKENS.
                # Une coupure qui reste est nommée (`_json_content`), jamais servie tronquée.
                max_tokens=ceiling,
                response_format={"type": "json_object"},
            )
        try:
            response = _ask(SEARCH_STRATEGY_MAX_TOKENS)
        except Exception as _ce:
            # Un modèle dont la limite de sortie est plus basse refuse le plafond : un second
            # essai à la sienne, plutôt qu'une recherche qui part en mode dégradé.
            _lower = _ceiling_refused(_ce)
            if _lower is None:
                raise
            logger.warning(f"_generate_search_strategy: plafond de {SEARCH_STRATEGY_MAX_TOKENS} tokens "
                           f"refusé ({str(_ce)[:160]}) ; nouvel essai à {_lower}")
            response = _ask(_lower)
        try:
            _content = _json_content(response, label="search strategy")
        except _LLMTruncated as _te:
            # Une réponse coupée n'est pas une réponse plus courte : c'est l'absence de
            # réponse, et elle se dit comme telle (jamais mise en cache, réessayée).
            logger.warning(f"_generate_search_strategy: {_te}")
            return _finish_strategy(query, {
                "general": query, "pubmed": query, "explanation": "", "synonyms": [],
                "degraded": True, "truncated": True, "degraded_reason": "truncated",
                "reason": say("The Boolean strategy the model wrote was cut at the token "
                              "ceiling: the search uses the query as it was typed.",
                              "La stratégie booléenne rédigée par le modèle a été coupée au plafond "
                              "de tokens : la recherche utilise la requête telle qu'elle a été saisie.")},
                _strict)
        _result = json.loads(_content)
        # Une stratégie booléenne saisie est la requête, au caractère près : le modèle ne la
        # recopie pas (il raccourcissait une stratégie longue), le code la remet.
        if isinstance(_result, dict) and (_strict or str(_result.get("input_kind") or "").strip().lower() == "boolean"):
            _result["general"] = query
            _result["pubmed"] = query
        elif isinstance(_result, dict) and not _strategy_is_degraded(_result):
            def _answer(message: str) -> object:
                _messages.extend([{"role": "assistant", "content": _content},
                                  {"role": "user", "content": message}])
                return json.loads(_json_content(_ask(SEARCH_STRATEGY_MAX_TOKENS), label="search strategy"))
            _result = _rewrite_narrow_strategy(_result, _answer, _pubmed_count)
            _result["general"] = _open_truncated_phrases(str(_result.get("general") or ""))
        # Validité au sens du RESTE du code (_strategy_is_degraded : `general` vide, ou
        # sans opérateur booléen), pas seulement l'absence du drapeau `degraded`. Une
        # traduction qui « réussit » en renvoyant une requête inexploitable était sinon
        # épinglée à vie dans le cache persistant (ON CONFLICT DO NOTHING, jamais
        # réécrit), et le réessai promis « quand OpenAI redevient disponible » n'avait
        # jamais lieu pour cette requête.
        if isinstance(_result, dict) and not _result.get("degraded") and not _strategy_is_degraded(_result):
            # Persiste ; le PREMIER writer gagne (ON CONFLICT DO NOTHING), puis on RELIT
            # la valeur gagnante → deux traductions LLM concurrentes de la même phrase
            # convergent vers UNE seule stratégie persistée et déterministe.
            try:
                with engine.begin() as _scw:
                    _scw.execute(text(
                        "INSERT INTO search_strategy_cache (query_key, strategy) "
                        "VALUES (:k, CAST(:s AS jsonb)) ON CONFLICT (query_key) DO NOTHING"),
                        {"k": _cache_key, "s": json.dumps(_result)})
                    _wrow = _scw.execute(text(
                        "SELECT strategy FROM search_strategy_cache WHERE query_key = :k"),
                        {"k": _cache_key}).mappings().first()
                if _wrow and isinstance(_wrow["strategy"], dict):
                    _result = _wrow["strategy"]      # la valeur PERSISTÉE fait foi
            except Exception as _we:
                logger.warning(f"_generate_search_strategy DB cache write: {_we}")
            if len(_STRATEGY_CACHE) >= _STRATEGY_CACHE_MAX:
                _STRATEGY_CACHE.clear()          # borne simple : flush à la capacité
            _STRATEGY_CACHE[_cache_key] = dict(_result)
        return _finish_strategy(query, _result, _strict)
    except Exception as _e:
        logger.warning(f"_generate_search_strategy failed: {_e}")
        return _finish_strategy(query, {"general": query, "pubmed": query, "explanation": "",
                                        "synonyms": [], "degraded": True}, _strict)


# ── La question sur laquelle les deux scores jugent ───────────────────────────────────
# Les deux scores de pertinence comparent chaque article à UNE REQUÊTE : le cosinus d'un
# plongement OpenAI, puis le cross-encoder de Cohere. Ils recevaient la stratégie
# booléenne elle-même, soit 3 211 caractères de termes MeSH, de synonymes et de
# parenthèses sur les revues des partenaires, une fois les tags de champ retirés. Or ces
# deux modèles sont entraînés sur des questions en langue naturelle : mesurés sur les
# 1 467 décisions de l'équipe de l'ISS (sonde `/relevance-probe`, aucune écriture, les
# 1 447 qui portent un résumé pour le cross-encoder), les deux lisaient la stratégie au
# hasard : AUC 0,538 pour le cosinus et 0,512 pour Cohere.
# La MÊME question écrite en une phrase les fait remonter tous les deux (+0,055 et +0,072
# en appariant article par article) et porte de 11 à 50, sur les 73 articles que l'équipe
# a retenus, ceux qui passent le seuil du scénario.
#
# La phrase ne remplace PAS la stratégie, et ne touche à rien de ce qui définit le corpus :
# la stratégie dit ce que chaque base reçoit et donc quels articles entrent, la phrase dit
# seulement comment ils sont ORDONNÉS et où tombe le seuil. Rien d'autre ne la lit.
#: La plus longue question qu'on enregistre. La phrase mesurée en faisait 657. Le même
#: contenu en un paragraphe de 1 263 caractères a été mesuré aussi, et c'est le témoin qui
#: compte : il ne valait pas mieux que la stratégie pour le cosinus (AUC 0,537 contre
#: 0,538) et restait sous la phrase pour Cohere (0,552 contre 0,584). Plus de texte n'est
#: pas mieux : la borne protège de la dérive vers un second sac de termes.
SCORING_QUESTION_MAX_CHARS = 1500

_SCORING_QUESTION_SYSTEM_PROMPT = (
    "You are a systematic review methodologist. The user gives you the Boolean search "
    "strategy of a review. Write that review's question as prose, for a semantic relevance "
    "model which will compare your text to the title and the abstract of each record.\n"
    "Rules:\n"
    "- One or two sentences, 40 to 90 words, and nothing else. Plain prose: no Boolean "
    "operators (AND, OR, NOT), no quotation marks around phrases, no field tags such as "
    "[tiab] or [Mesh], no wildcards, no bullet points, no line breaks.\n"
    "- OPEN with the population the review is about and the exposure, intervention or "
    "disease it studies, then give the outcomes, then the settings. A strategy lists its "
    "term groups in whatever order it was written; your sentence must not inherit that "
    "order, because the first words carry the most weight.\n"
    "- Keep the acronyms and the key subtypes the strategy names (H5N1, SARS-CoV-2, PPE), "
    "because the records use them too.\n"
    "- Cover every concept group of the strategy and add no concept it does not ask for. "
    "Mention what it excludes only when that exclusion is central, and put it last.\n"
    "- Write in English whatever the language of the strategy: the records are in English.\n"
    "Return ONLY valid JSON: {\"question\": \"the sentence\"}\n"
    "Never write the em dash character; use a comma, a colon or a hyphen."
)

#: Cache mémoire des questions, borné comme celui des stratégies. Le cache persistant est
#: la MÊME table (`search_strategy_cache`), sous une clé préfixée.
_SCORING_QUESTION_CACHE: dict[str, str] = {}


#: La VERSION du prompt, dans la clé de cache. Sans elle, une question déjà écrite pour
#: une stratégie serait resservie pour toujours : améliorer le prompt n'aurait atteint que
#: les stratégies jamais vues, et aucune des revues en cours. À incrémenter à chaque
#: changement du prompt qui doit produire une autre phrase.
#:   v1 : première version.
#:   v2 : ouvrir sur la population et l'exposition, et non sur le premier groupe de termes
#:        de la stratégie ; exclusions en dernier. Mesuré : la question écrite en v1 depuis
#:        la stratégie T2.4 HPAI exposition ouvrait sur la supertransmission et le genre.
_SCORING_QUESTION_PROMPT_VERSION = 2


def _scoring_question_cache_key(query: str) -> str:
    """La clé de cache de la question d'une requête. Le préfixe la distingue de la
    stratégie de la même requête, qui partage la table, et porte la VERSION du prompt. Le
    texte EXACT (blancs repliés), et au-delà de 2 000 caractères son empreinte :
    `query_key` est la clé primaire d'un index btree, dont une entrée ne passe pas
    ~2 700 octets. PUR."""
    head = f"sq{_SCORING_QUESTION_PROMPT_VERSION}:"
    key = head + re.sub(r"\s+", " ", (query or "").strip())
    if len(key) > 2000:
        import hashlib
        key = f"{head}sha256:{hashlib.sha256(key.encode('utf-8')).hexdigest()}"
    return key


def _remember_unusable_question(cache_key: str, model: str) -> None:
    """La marque négative d'une stratégie dont le modèle n'a pas su faire une question : en
    mémoire, et en base sous la clé versionnée du prompt. Jamais bloquant.

    Seulement quand la réponse était reproductible (`llm_usage.answers_reproducible` : un
    modèle OpenAI qui reçoit la température 0 et la graine) : Claude, qui ne les reçoit pas
    (la version de l'API que le SDK envoie les refuse), ou un modèle OpenAI qui raisonne,
    répondraient sans doute autrement la fois suivante. Rien n'est alors retenu, et le
    prochain passage redemande, pour le prix d'un appel `bulk`."""
    from llm_usage import answers_reproducible
    if not answers_reproducible(model):
        logger.info(f"_generate_scoring_question: réponse inutilisable de {model}, non retenue "
                    "(réponse non reproductible) : le prochain passage redemandera.")
        return
    _SCORING_QUESTION_CACHE[cache_key] = ""
    try:
        with engine.begin() as _qw:
            _qw.execute(text(
                "INSERT INTO search_strategy_cache (query_key, strategy) "
                "VALUES (:k, CAST(:s AS jsonb)) ON CONFLICT (query_key) DO NOTHING"),
                {"k": cache_key, "s": json.dumps({"question": "", "unusable": True})})
    except Exception as _we:                                 # noqa: BLE001 - jamais bloquant
        logger.warning(f"_generate_scoring_question negative cache write: {_we}")


def _generate_scoring_question(query: str) -> str:
    """La question d'une stratégie booléenne, en une phrase, par le modèle `bulk`.

    Demandée à température 0 avec une graine (42), que seul OpenAI reçoit, et mise en cache,
    mémoire puis base, comme la stratégie : elle est écrite une fois par scénario et relue à
    chaque passage de score. Une réponse utilisable est retenue quel que soit le fournisseur ;
    une réponse inutilisable seulement quand elle était reproductible
    (`_remember_unusable_question`).

    Renvoie "" quand le modèle manque, refuse, ou ne répond rien d'utilisable : l'appelant
    garde alors la requête du scénario, l'ancien comportement, et réessaiera. Jamais de
    repli bricolé : une phrase fausse déplacerait le sous-ensemble pertinent d'une revue."""
    _cache_key = _scoring_question_cache_key(query)
    _cached = _SCORING_QUESTION_CACHE.get(_cache_key)
    if _cached is not None:
        return _cached
    try:
        with engine.connect() as _qc:
            _qrow = _qc.execute(text(
                "SELECT strategy FROM search_strategy_cache WHERE query_key = :k"),
                {"k": _cache_key}).mappings().first()
        if _qrow and isinstance(_qrow["strategy"], dict):
            _stored = str(_qrow["strategy"].get("question") or "").strip()
            if _stored:
                _SCORING_QUESTION_CACHE[_cache_key] = _stored
                return _stored
            if _qrow["strategy"].get("unusable"):
                # Le modèle a déjà répondu, et sa réponse ne faisait pas une question : la
                # même stratégie lui redonnerait la même réponse (température 0 et graine,
                # qu'un modèle OpenAI reçoit : la marque n'est écrite que pour une réponse
                # reproductible). La marque porte la version du prompt (dans la clé) : un
                # prompt nouveau redemande une fois (audit A2-20).
                _SCORING_QUESTION_CACHE[_cache_key] = ""
                return ""
    except Exception as _ce:                                 # noqa: BLE001 - jamais bloquant
        logger.warning(f"_generate_scoring_question DB cache read: {_ce}")
    openai_key = os.getenv("OPENAI_API_KEY")
    if not openai_key:
        return ""
    # Read once: the model asked is the one whose answer is judged reproducible below, even
    # if the provider is switched while the call runs.
    _bulk = _model("bulk")
    try:
        from llm_usage import MeteredOpenAI as _OAI_sq, json_content as _json_content
        _client = _OAI_sq(api_key=openai_key)
        _response = _client.chat.completions.create(
            model=_bulk,
            messages=[{"role": "system", "content": _SCORING_QUESTION_SYSTEM_PROMPT},
                      {"role": "user", "content": f"Search strategy: {query}"}],
            temperature=0,
            seed=42,
            # Une phrase de 90 mots, en JSON : 600 tokens laissent de la marge sans
            # permettre au modèle de rendre un paragraphe à la place.
            max_tokens=600,
            response_format={"type": "json_object"},
        )
        _parsed = json.loads(_json_content(_response, label="scoring question"))
        _question = " ".join(str((_parsed or {}).get("question") or "").split())
    except Exception as _e:                                  # noqa: BLE001
        from llm_usage import is_transient_llm_error as _is_transient
        if _is_transient(_e):
            # Panne, quota, appel refusé : rien n'est retenu, le prochain passage redemande.
            logger.warning(f"_generate_scoring_question failed (transient): {_e}")
            return ""
        # Réponse coupée ou illisible : retenue comme inutilisable si elle était reproductible.
        logger.warning(f"_generate_scoring_question: réponse inutilisable ({_e}), la requête est gardée.")
        _remember_unusable_question(_cache_key, _bulk)
        return ""
    # Ce que le modèle rend n'est une question que s'il a suivi la consigne : une stratégie
    # recopiée (opérateurs, tags de champ) serait exactement le texte qu'on cherche à
    # quitter, et une phrase vide ou tronquée n'ordonne rien. Dans ces cas : pas de
    # question, la requête reste, et la réponse, si elle était reproductible, est retenue
    # comme inutilisable pour que chaque populate ne la repaie pas (audit A2-20).
    if not _question or len(_question) < 40 or _is_boolean_strategy(_question):
        if _question:
            logger.warning(f"_generate_scoring_question: réponse inutilisable "
                           f"({len(_question)} caractères), la requête est gardée.")
        _remember_unusable_question(_cache_key, _bulk)
        return ""
    _question = _question[:SCORING_QUESTION_MAX_CHARS]
    try:
        with engine.begin() as _qw:
            _qw.execute(text(
                "INSERT INTO search_strategy_cache (query_key, strategy) "
                "VALUES (:k, CAST(:s AS jsonb)) ON CONFLICT (query_key) DO NOTHING"),
                {"k": _cache_key, "s": json.dumps({"question": _question})})
            _wrow = _qw.execute(text(
                "SELECT strategy FROM search_strategy_cache WHERE query_key = :k"),
                {"k": _cache_key}).mappings().first()
        # Le PREMIER writer gagne, puis on RELIT : deux scénarios créés en même temps sur
        # la même stratégie reçoivent la même phrase, donc le même ordre.
        if _wrow and isinstance(_wrow["strategy"], dict):
            _question = str(_wrow["strategy"].get("question") or _question)
    except Exception as _we:                                 # noqa: BLE001
        logger.warning(f"_generate_scoring_question DB cache write: {_we}")
    if len(_SCORING_QUESTION_CACHE) >= _STRATEGY_CACHE_MAX:
        _SCORING_QUESTION_CACHE.clear()          # borne simple : flush à la capacité
    _SCORING_QUESTION_CACHE[_cache_key] = _question
    return _question


class StrategyTranslateIn(BaseModel):
    # BORNÉE. Ce texte devient le prompt d'un appel au modèle ET la clé d'une ligne de
    # cache persistée : sans longueur maximale, une chaîne arbitrairement longue
    # coûtait un appel et laissait une ligne, autant de fois qu'on la faisait varier.
    # 8 000 et non 2 000 : la longueur d'une stratégie de revue collée telle quelle.
    query: str = Field(..., min_length=1, max_length=SEARCH_STRATEGY_MAX_CHARS)
    # La langue de l'interface, celle de l'explication d'une correction proposée.
    lang: str | None = Field(default=None, max_length=8)


@app.post("/search-strategy")
def post_search_strategy(payload: StrategyTranslateIn) -> dict[str, Any]:
    """Traduit une requête en langage naturel en stratégie booléenne (LLM), ou garde telle
    quelle une stratégie booléenne saisie, en la vérifiant.

    Permet à la recherche d'AFFICHER la requête booléenne et de l'utiliser comme
    base du corpus : la même stratégie est ensuite persistée sur le scénario, de
    sorte que le compteur de recherche == la taille du corpus (même requête).
    Une stratégie saisie qui a une erreur réelle revient avec une correction PROPOSÉE
    (`proposed_query`, `proposal_reason` dans la langue `lang`) : `general` reste la
    requête saisie, et c'est l'utilisateur qui accepte la correction ou garde sa requête.
    """
    return _strategy_in_lang(_generate_search_strategy(payload.query), payload.lang)


class SourcePlanIn(BaseModel):
    # Même plafond que la stratégie elle-même : on veut pouvoir planifier la requête
    # la plus longue qu'un utilisateur puisse coller, pas une version coupée.
    query: str = Field(..., min_length=1, max_length=SEARCH_STRATEGY_MAX_CHARS)


@app.post("/source-query-plan")
def post_source_query_plan(payload: SourcePlanIn) -> dict[str, Any]:
    """Ce que chaque base recevra d'une requête, AVANT qu'un scénario existe.

    La page de recherche affiche la requête booléenne compilée puis lance la recherche :
    c'est là, et non après coup dans les notes PRISMA, qu'il faut dire qu'OpenAlex la
    recevra en neuf morceaux et que DOAJ n'en prendra qu'une forme réduite. Fonction pure,
    aucun appel réseau, aucun modèle."""
    return _source_plan_payload(payload.query)


class StrategyEditIn(BaseModel):
    """An edited strategy: the boolean the federation sends, and optionally PubMed's own."""
    general: str = Field(..., min_length=1, max_length=SEARCH_STRATEGY_MAX_CHARS)
    #: PubMed's variant, the only one that may carry field tags. Absent means "same as
    #: general", which is what a reviewer who writes one boolean expects.
    pubmed: str | None = Field(default=None, max_length=SEARCH_STRATEGY_MAX_CHARS)


@app.put("/user-scenarios/{scenario_id}/search-strategy")
def put_search_strategy(scenario_id: str, payload: StrategyEditIn, request: Request = None,
                        _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Replace this scenario's search strategy with the one a reviewer wrote.

    Saved AS TYPED, never rewritten: a real imbalance comes back as `issues` and a PROPOSED
    `fixed`, which the screen offers and the reviewer accepts or ignores. The explanation
    and the synonyms of the previous strategy are kept, and `edited_at` marks the strategy
    as a reviewer's, so nothing later mistakes it for a generated one.

    Saving does NOT move the corpus: the corpus still answers the boolean of the last
    search, and only running the search again redefines it. The answer says so
    (`corpus_stale`), and returns the plan of the new strategy so the reviewer sees at once
    what each database would receive.

    One trap handled here: the source cache is keyed by the scenario's QUERY, not by its
    strategy (`_source_query_hash`). Left alone, the next search would replay every source's
    answer to the OLD boolean and report it under the new one. So an edit forgets the whole
    cache of this scenario, and the cut positions with it: the next search really queries
    every database with what this endpoint just stored."""
    row = _get_user_scenario_or_404(scenario_id)
    general = payload.general.strip()
    pubmed = (payload.pubmed or general).strip()
    if not general:
        raise HTTPException(status_code=422, detail=say("The strategy cannot be empty.",
                                                        "La stratégie ne peut pas être vide."))
    previous = row.get("search_strategy") if isinstance(row.get("search_strategy"), dict) else {}
    stored = {k: v for k, v in previous.items() if k in ("explanation", "synonyms")}
    from datetime import datetime as _datetime
    stored.update(general=general, pubmed=pubmed,
                  edited_at=_datetime.utcnow().isoformat(timespec="seconds"), edited_by=actor_of(request))
    # PubMed's variant written by hand is sent as it is, never widened nor replaced as the
    # model's is; left as it was, it keeps its author.
    if pubmed != general:
        by_hand = bool(payload.pubmed) and pubmed != str(previous.get("pubmed") or "").strip()
        if by_hand or previous.get("pubmed_by") == "reviewer":
            stored["pubmed_by"] = "reviewer"
    with engine.begin() as conn:
        conn.execute(text("UPDATE user_scenarios SET search_strategy = CAST(:s AS jsonb), "
                          "updated_at = NOW() WHERE id = :id"),
                     {"s": json.dumps(stored), "id": scenario_id})
    forgotten = 0
    try:
        from .pipeline import _clear_fetch_cursor, _clear_source_cache  # lazy: a later module
        # The key the LAST SEARCH wrote under. The new strategy will usually hash to a
        # different key on its own, since the federated boolean is part of it; clearing
        # the old one covers the case where an edit lands back on the previous key.
        _hash = scenario_source_hash(scenario_id, row)
        forgotten = _clear_source_cache(_hash)
        _clear_fetch_cursor(scenario_id, query_hash=_hash)
    except Exception as _e:                                  # noqa: BLE001 - the save stands
        logger.warning(f"put_search_strategy cache {scenario_id}: {_e}")
    check = _boolean_syntax_check(general)
    # The plan the next search will follow, facets included: the one the strategy tab
    # reads afterwards (`get_source_query_plan`).
    fed = _federated_queries(row, general, pubmed)
    out = _source_plan_payload(fed["general"], pubmed=fed["pubmed"], widen=fed["pubmed_widen"],
                               epmc_full_text=searches_epmc_full_text(row.get("filters")),
                               years=_plan_years(row))
    _note_or_facets(out, fed)
    # A question written from the PREVIOUS strategy still answers that one. The screen says
    # so and offers to write another: regenerating here would overwrite a sentence the
    # reviewer may have written themselves, and would re-score the corpus on a text nobody
    # has read. False when the scenario carries no question, so nothing new is implied.
    _question_stale = False
    try:
        from .relevance import scenario_scoring_question
        _question_stale = bool(scenario_scoring_question(scenario_id))
    except Exception as _e:                                  # noqa: BLE001 - la sauvegarde tient
        logger.warning(f"put_search_strategy question {scenario_id}: {_e}")
    out.update(scenario_id=scenario_id, planned_from="strategy", pubmed_query=pubmed,
               saved=True, forgotten_source_answers=forgotten,
               # The corpus answers the PREVIOUS boolean until a search runs again.
               corpus_stale=True, scoring_question_stale=_question_stale,
               issues=check.get("issues") or [], fixed=check.get("fixed"))
    return out


#: Le plus long texte dont l'écran de recherche demande la question : l'expression
#: COMPLÈTE d'une recherche multi-facettes (`combinedQueryText`), quatre stratégies collées
#: de la longueur maximale. Le plafond d'une seule (8 000) refusait d'un 422 la question
#: d'une recherche à plusieurs facettes longues, qui partait alors sans question.
SCORING_QUESTION_INPUT_MAX_CHARS = 4 * SEARCH_STRATEGY_MAX_CHARS


class ScoringQuestionProposalIn(BaseModel):
    # C'est une stratégie collée qu'on rend en phrase, ou l'expression complète de facettes.
    query: str = Field(..., min_length=1, max_length=SCORING_QUESTION_INPUT_MAX_CHARS)


@app.post("/scoring-question")
def post_scoring_question(payload: ScoringQuestionProposalIn) -> dict[str, Any]:
    """La question qu'une stratégie donnerait, AVANT qu'un scénario existe.

    L'écran de recherche la propose pendant que la stratégie est encore modifiable : la
    phrase part ensuite avec le scénario (`POST /user-scenarios`), de sorte que ce qui a
    été lu à la recherche est ce sur quoi les scores jugent. Rien n'est écrit ici.

    `question` est nulle quand il n'y a rien à proposer : une requête qui est déjà une
    phrase EST la question (`input_kind: natural`), et un modèle indisponible ne donne
    pas une phrase inventée (cf. `_generate_scoring_question`). Le même appel que ferait
    le premier `populate`, au même cache : le proposer ici ne coûte rien de plus."""
    query = payload.query.strip()
    boolean = _is_boolean_strategy(query)
    question = _generate_scoring_question(query) if boolean else ""
    return {"question": question or None, "chars": len(question),
            "strategy_chars": len(query),
            "input_kind": "boolean" if boolean else "natural"}


class ScoringQuestionIn(BaseModel):
    """La question de scoring qu'un relecteur enregistre.

    Trois intentions, et elles se distinguent : une PHRASE l'enregistre ; `""` dit qu'il
    n'en veut pas, et les deux scores relisent la stratégie ; `null` (champ absent) en
    demande une au modèle, depuis la stratégie du scénario."""
    question: str | None = Field(default=None, max_length=SCORING_QUESTION_MAX_CHARS)
    #: Changer la question d'une revue DÉJÀ SCORÉE périme tous ses scores, et les refaire
    #: repasse le corpus entier au cross-encoder, que Cohere facture. L'appel est donc
    #: refusé une première fois, avec le nombre d'articles concernés, et c'est ce drapeau
    #: qui dit « oui, je l'ai lu ». Un scénario sans score n'en a pas besoin.
    confirm: bool = False


@app.put("/user-scenarios/{scenario_id}/scoring-question")
def put_scoring_question(scenario_id: str, payload: ScoringQuestionIn,
                         _: None = Depends(require_api_key)) -> dict[str, Any]:
    """La phrase sur laquelle les deux scores de pertinence jugent ce scénario.

    Les deux scores comparent chaque article à un texte. Par défaut c'est la stratégie
    booléenne, que ni le plongement ni le cross-encoder ne lisent : mesuré sur les 1 467
    décisions de l'équipe de l'ISS, les deux classaient au hasard (AUC 0,538 et 0,512), et
    la même question en une phrase les relève tous les deux. Un scénario créé depuis ce
    changement reçoit la sienne au premier `populate` ; cet appel est le seul autre chemin,
    ce qui laisse une revue déjà scorée exactement où elle est jusqu'à ce qu'un relecteur
    la demande.

    Enregistrer NE RESCORE RIEN et ne déplace aucun article tout seul : les scores en base
    répondent encore à l'ancien texte, la réponse le dit (`scores_stale`), et c'est le
    prochain passage de score, lancé depuis le panneau, qui les refait, en entier.

    Sur un scénario qui porte DÉJÀ des scores, le premier appel est refusé (409) avec leur
    nombre et ce que les refaire coûte ; `confirm: true` passe outre. C'est la seule
    protection des revues en cours, puisque les refaire se paie."""
    row = _get_user_scenario_or_404(scenario_id)
    from .relevance import (needs_full_score_pass, scenario_scoring_question,
                            store_scoring_question)
    general, _pubmed, _src = _federated_boolean(row)
    # Combien de scores répondent au texte actuel, AVANT de toucher à quoi que ce soit, et
    # avant tout appel au modèle : changer la question d'un corpus déjà scoré les périme
    # tous, et les refaire repasse chaque article au cross-encoder, que Cohere facture.
    scored = 0
    try:
        with engine.connect() as _c:
            scored = int(_c.execute(text(
                "SELECT COUNT(*) FROM article_scenarios WHERE scenario_id = :sid "
                "AND (similarity_score IS NOT NULL OR rerank_score IS NOT NULL)"),
                {"sid": scenario_id}).scalar() or 0)
    except Exception as _e:                                  # noqa: BLE001 - la lecture seule
        logger.warning(f"put_scoring_question {scenario_id} scores: {_e}")
    if scored and not payload.confirm:
        _s = "" if scored == 1 else "s"
        from .scenario_store import cross_encoder_enabled
        # Le cross-encoder n'est nommé que s'il est allumé : éteint, rien de payant ne
        # repasse, et annoncer une dépense qui ne viendra pas fait hésiter pour rien.
        _ce_note = ", cross-encoder payant compris" if cross_encoder_enabled() else ""
        _ce_note_en = ", the paid cross-encoder included" if cross_encoder_enabled() else ""
        raise HTTPException(
            status_code=409,
            detail=say(f"This scenario already holds {scored:,} scored article{_s}, whose scores "
                       "answer the current text. Changing the question makes them stale: the "
                       f"next pass will score the whole corpus again{_ce_note_en}. And the "
                       "relevance threshold will have to be chosen AGAIN: another text gives "
                       "another scale of scores, so the current threshold no longer cuts the "
                       "same subset. Confirm to save it anyway.",
                       f"Ce scénario porte déjà {scored:,} article{_s} scoré{_s}".replace(",", " ")
                       + ", dont les scores répondent au texte actuel. Changer la question les "
                         f"périme : le prochain passage rescorera le corpus entier{_ce_note}. "
                         "Et le seuil de pertinence sera à REchoisir : un autre "
                         "texte donne une autre échelle de scores, donc le seuil actuel ne "
                         "découpe plus le même sous-ensemble. Confirmez pour l'enregistrer "
                         "quand même."))
    asked = payload.question
    if asked is None:
        # Une recherche multi-facettes : la question de TOUTES ses facettes, avec leurs
        # opérateurs (`_combined_query_text`), comme au premier populate. `general` n'est
        # que la stratégie de la première.
        _facets = _normalize_sub_queries(row.get("sub_queries"))
        question = _generate_scoring_question(
            _combined_query_text(row.get("query"), _facets, row.get("combinator"))
            if len(_facets) >= 2 else general)
        if not question:
            raise HTTPException(
                status_code=503,
                detail=say("The model returned no usable question for this strategy. The "
                           "strategy stays the question of both scores; try again, or write "
                           "the sentence yourself.",
                           "Le modèle n'a pas rendu de question utilisable pour cette "
                           "stratégie. La stratégie reste la question des deux scores ; "
                           "réessayez, ou écrivez la phrase vous-même."))
        by = "model"
    else:
        question = " ".join(asked.split())
        by = "reviewer" if question else "query"
    try:
        stored = store_scoring_question(scenario_id, question, by=by)
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"put_scoring_question {scenario_id}: {_e}")
        raise HTTPException(status_code=500, detail=say("The question could not be saved.",
                                                        "La question n'a pas pu être "
                                                        "enregistrée.")) from _e
    # Les scores en base répondent-ils à un autre texte que celui qu'on vient d'écrire ?
    # `needs_full_score_pass` résout la question elle-même : elle compare donc bien la
    # NOUVELLE phrase à l'empreinte du dernier balayage complet.
    stale = bool(scored) and any(needs_full_score_pass(scenario_id, general, k)
                                 for k in ("semantic", "rerank"))
    # Tant que le corpus n'est pas rescoré sur la nouvelle question, son sous-ensemble
    # pertinent est celui de l'ANCIENNE : l'extraction ne paie rien jusque-là, passage en
    # cours compris (Cost PR C ; `relevance.mark_scoring_question`).
    from .relevance import mark_scoring_question
    extraction_waits = mark_scoring_question(scenario_id, general)
    return {"scenario_id": scenario_id, "question": scenario_scoring_question(scenario_id) or None,
            "scoring_question_by": by, "chars": len(stored),
            "strategy_chars": len(general or ""), "saved": True,
            "scored_articles": scored, "scores_stale": stale,
            "extraction_waits_for_rescore": extraction_waits}


class FacetPreviewIn(BaseModel):
    sub_queries: list[dict[str, Any]] | None = None
    combinator: str = Field(default="union")
    filters: dict[str, Any] = Field(default_factory=dict)


@app.post("/search-facets")
def post_search_facets(payload: FacetPreviewIn, request: Request = None,
                       _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Prévisualise l'appartenance au corpus AVANT de lancer la recherche.

    Pour chaque facette (requête principale + sous-requêtes) : détecte le type
    (booléen/naturel), TRADUIT le naturel en booléen (renvoyé pour affichage), puis
    COMPTE les correspondances LEXICALES dans la bibliothèque locale via EXACTEMENT le
    helper qui définit le corpus (_search_local_doc_ids en mode booléen). Renvoie le
    compte par facette + les totaux par UNION (OU) et INTERSECTION (ET).

    Aucun score sémantique/Cohere ici : l'appartenance au corpus est purement lexicale.
    NB : ces comptes portent sur la BIBLIOTHÈQUE INDEXÉE - la recherche en direct
    ajoute ensuite des articles des sources externes avant de refixer le corpus."""
    clean = _normalize_sub_queries(payload.sub_queries)
    filters = payload.filters if isinstance(payload.filters, dict) else {}
    # A scenario named in the filters counts its articles: a user key, its own only.
    require_scenario_access(request, filters.get("scenario_type"), need="read")
    facets: list[dict[str, Any]] = []
    id_sets: list[set] = []
    for sq in clean:
        if sq["kind"] == "boolean":
            boolean = sq["text"]
        else:
            try:
                _gen = _generate_search_strategy(sq["text"])
                boolean = (_gen.get("general") or sq["text"]) if isinstance(_gen, dict) else sq["text"]
            except Exception as _e:
                logger.warning(f"post_search_facets: traduction naturel→booléen échouée ({_e})")
                boolean = sq["text"]
        _found = _boolean_corpus_ids(boolean, filters)
        ids = set(_found)
        id_sets.append(ids)
        facets.append({"kind": sq["kind"], "text": sq["text"],
                       "boolean": boolean, "count": len(ids), "op": sq.get("op"),
                       # La borne atteinte : le compte est un plancher, pas un total.
                       "capped": bool(getattr(_found, "capped", False))})
    if id_sets:
        union = len(set().union(*id_sets))
        intersection = len(set.intersection(*id_sets))
        # `combined` reflète le fold gauche→droite avec l'op PAR facette (les totaux
        # union/intersection restent affichés comme repères).
        combined = len(_fold_facet_sets(id_sets, clean, payload.combinator))
    else:
        union = intersection = combined = 0
    return {"facets": facets, "union": union, "intersection": intersection,
            "combined": combined, "combinator": payload.combinator,
            "capped": any(f["capped"] for f in facets)}


# ─── What each source will actually receive, before anything is sent ─────────
#: One row per source: its name, how its query travels, and the limit it is measured
#: against. The pipeline tailors the query to nine APIs, and until now the only way to
#: learn what each one got was to run the search and read the PRISMA notes afterwards. A
#: reviewer writing a strategy deserves to know beforehand which sources will take it
#: whole, which will receive it reduced, and which would refuse it.
#:
#: This mirrors the decisions `_run_populate_job` makes; the constants are the SAME objects,
#: so a limit cannot drift between the plan and the search, and a test pins the pairing.
SOURCE_QUERY_CARRIAGE = (
    ("pubmed", "body", None),                 # eutils takes a long query in a POST body
    ("europepmc", "body_above", None),        # EPMC_POST_ABOVE_ENCODED, read at call time
    ("core", "body", None),                   # its query goes in a POST JSON body
    ("openalex", "url", "URL_QUERY_MAX_ENCODED"),
    ("clinicaltrials", "url", "URL_QUERY_MAX_ENCODED"),
    ("semantic_scholar", "url", "S2_MAX_QUERY_ENCODED"),
    ("doaj", "url", "DOAJ_MAX_QUERY_CHARS"),
    ("openaire", "operators", "OPENAIRE_MAX_OPERATORS"),
    ("arxiv", "url", "URL_QUERY_MAX_ENCODED"),
    ("crossref", "keywords", None),           # free text only, never a boolean
)

#: Every source the federation queries, by its public name: the ten above, which receive
#: the boolean, plus Europe PMC's preprint facet, which receives the same boolean
#: restricted to the preprint servers and so has no query of its own to show. A fetcher is
#: `_fetch_<name>`, which is what the source cache and the cursors are keyed by.
FEDERATION_SOURCES = tuple(name for name, _c, _l in SOURCE_QUERY_CARRIAGE) + ("preprints",)

#: The live panel's sources, written once: the name the panel shows each one under, and the
#: source of the federation it previews. The panel's fetcher of each is
#: `api.sources._live_fetch_<source>`, its query `live_source_queries`, and a record added
#: from it is stored as the search stores that source's (`source_record_keys`). The panel's
#: list was written in four places (audit A2-22).
LIVE_PANEL_SOURCES = (("PubMed", "pubmed"), ("OpenAlex", "openalex"), ("Crossref", "crossref"),
                      ("EuropePMC", "europepmc"), ("Preprints", "preprints"))


def source_counters() -> dict[str, int]:
    """The per-source counters of a search job, all at zero: the local database, then
    every source of the federation under the key its records are counted by
    (`source_record_keys`: the preprints under « preprint »). The launcher of a search and
    the populate job each wrote the twelve keys by hand (audit A2-22). A new dict each
    call."""
    out = {"db_cache": 0}
    for name in FEDERATION_SOURCES:
        for key in source_record_keys(name):
            out[key] = 0
    return out


#: The renderer each URL-carried source compiles the boolean with, and the measure its
#: limit is expressed in. Read by the plan AND by nothing else: the search holds the same
#: pairing inline, and `test_every_database_shows_its_own_query` pins the two together, so
#: a source cannot be shown a query it will not receive.
def _url_source_limits(name: str) -> dict:
    """What bounds the query of a source that travels in the URL: `render` (the compiler
    the search SPLITS with), `measure` (the measure its limit is expressed in), `cap` (that
    limit), and for OpenAlex `max_operators` and `max_parts` as well: it refuses a query of
    too many logical operators even when it fits the URL, so its split is bounded in
    operators too. The plan and the populate both read this one table (audit A2-13): the
    plan used to split OpenAlex on the URL limit alone while the search also split it on
    the operator cap, and the test pinned the plan's side."""
    limits = {"render": _boolean_to_generic, "measure": _url_encoded_len, "cap": URL_QUERY_MAX_ENCODED,
              "max_operators": None, "max_parts": SPLIT_MAX_PARTS}
    if name == "semantic_scholar":
        limits.update(render=_boolean_to_s2, cap=S2_MAX_QUERY_ENCODED)
    elif name == "arxiv":
        limits.update(render=_boolean_to_arxiv)
    elif name == "doaj":
        limits.update(measure=len, cap=DOAJ_MAX_QUERY_CHARS)
    elif name == "openalex":
        limits.update(max_operators=OPENALEX_MAX_OPERATORS, max_parts=OPENALEX_SPLIT_MAX_PARTS)
    return limits


def _url_source_render(name: str):
    """(render, measure, cap) for a source whose query travels in the URL: the compiler the
    search SPLITS with, the measure its limit is expressed in, and that limit. The three
    generic sources are split with `_boolean_to_generic`, the syntax `_clean_boolean`
    already writes, so their whole form and their parts speak the same language; Semantic
    Scholar and arXiv have their own compilers for both. See `_url_source_limits` for the
    operator cap of OpenAlex."""
    limits = _url_source_limits(name)
    return limits["render"], limits["measure"], limits["cap"]


def _url_source_parts(name: str, portable: str) -> list[str]:
    """The parts a URL-carried source receives when the whole boolean does not fit its
    limits: split with the source's own renderer, measure, cap, operator cap and part
    cap. Empty when the boolean fits whole, or cannot be split within the caps (the
    search then sends a reduced form). One function for the plan and the populate."""
    limits = _url_source_limits(name)
    return _split_boolean(portable, limits["cap"], render=limits["render"], measure=limits["measure"],
                          max_operators=limits["max_operators"], max_parts=limits["max_parts"]) or []


def _url_source_fits_whole(name: str, rendered: str) -> bool:
    """Does the rendered boolean travel whole to this source: under its length limit and,
    for OpenAlex, under its operator cap."""
    limits = _url_source_limits(name)
    if limits["measure"](rendered) > limits["cap"]:
        return False
    cap_ops = limits["max_operators"]
    return cap_ops is None or _count_operators(rendered) <= cap_ops


# ─── The query of a source, built once ───────────────────────────────────────
#: PubMed, Europe PMC and OpenAlex each receive a query that one function builds: the
#: populate sends what it returns, and the plan, the live panel and the PRISMA card read
#: the same function (audit A2-04, A2-13). Each used to derive its own copy, and the
#: copies drifted: the panel gave PubMed the raw boolean where the search gives it the
#: portable one, and the plan showed OpenAlex an operator-capped reduction that the search
#: never sends. The boolean they are handed is one too: `_federated_queries`, the strategy
#: folded with the scenario's facets as the populate folds it (the plan and the panel
#: used to read the main boolean alone). `tests/test_the_live_panel_says_what_it_did.py`
#: runs the populate and pins what it sends against the plan's route and the panel's route.
def pubmed_source_query(boolean: str, pubmed: str | None = None,
                        widen: bool | None = None) -> str:
    """The query PubMed receives, before its year bounds and its preprint exclusion
    (`pubmed_source_term`): the strategy's PubMed variant (else the boolean), OR the general
    boolean on titles and abstracts (`pubmed_title_abstract`) when that is a real boolean the
    variant does not already contain. Whatever the length: eutils takes a long query in a
    POST body.

    The OR is the recall fix for a PubMed variant the MODEL wrote: a MeSH translation of a
    question found 35 records where the same boolean pasted on PubMed's site found 306.
    That second half went untagged until 25 December 2026: PubMed read it in all fields,
    affiliations and journal names included, and mapped « mothers » to every variant.
    It is never applied to a strategy a REVIEWER wrote (`widen` False): PubMed searches the
    untagged copy in all fields, which turned a validated strategy into another one.
    Measured on 5 November 2026 on a pasted systematic-review strategy, from 2015, without
    preprints: 14,296 records as written, 55,492 with the OR. A review reports the strategy
    it ran, so PubMed runs the one it was given. `widen` None: the variant is the model's
    when it differs from the general strategy (a pasted strategy is both at once,
    character for character, `_finish_strategy`); the populate passes what it knows
    (`_pubmed_written_by_model`).

    Both halves as the search READS them (`_boolean_as_read`): a phrase in single quotes is
    sent in double quotes, the only phrase syntax PubMed knows, and an unbalanced
    parenthesis is balanced the way the local re-match reads it, so PubMed and the library
    answer the same query. A well-formed strategy is sent character for character. PURE."""
    pm = _boolean_as_read(pubmed or boolean or "")
    if widen is None:
        widen = bool((pubmed or "").strip()) and \
            " ".join((pubmed or "").split()) != " ".join((boolean or "").split())
    if not widen:
        return pm
    portable = _portable_boolean(boolean or "")
    tiab = pubmed_title_abstract(portable)
    if tiab and pm and portable not in pm and tiab not in pm:
        return f"({pm}) OR ({tiab})"
    return pm


def pubmed_fallback_query(boolean: str) -> str:
    """The query PubMed reads instead when the strategy the MODEL wrote for it finds less
    than this one alone (`_fetch_pubmed`): the general strategy, rendered from its tree, so its
    quotes and parentheses are balanced whatever the model wrote, on titles and abstracts
    (`pubmed_title_abstract`): in all fields it nearly always found more than the model's
    variant, and replaced it with a wider search. Truncations are kept. A model's variant with one unbalanced quote turns the
    rest of the string into one phrase PubMed does not know, and the OR with the portable
    boolean (`pubmed_source_query`) sits inside that same string. "" when the strategy is not
    a boolean. PURE."""
    return pubmed_title_abstract(boolean)


def pubmed_variant_problem(query: str) -> str:
    """What makes a PubMed query unreadable as written, or "": a double quote left open
    (PubMed then pairs every later quote with the wrong one, and finds nothing),
    parentheses that do not close, typographic quotes PubMed does not read as quotes.
    Parentheses inside a phrase do not count. PURE."""
    q = query or ""
    if any(c in q for c in "\u201c\u201d\u00ab\u00bb"):
        return "typographic quotes"
    if q.count('"') % 2:
        return "unbalanced double quote"
    depth = 0
    for part in re.split(r'"[^"]*"', q):
        for c in part:
            depth += 1 if c == "(" else -1 if c == ")" else 0
            if depth < 0:
                return "unbalanced parentheses"
    return "unbalanced parentheses" if depth else ""


def pubmed_source_term(base: str, lo: int | None = None, hi: int | None = None,
                       no_preprints: bool = False) -> str:
    """The term of one PubMed esearch: `base` (`pubmed_source_query`) within the years
    [lo, hi] (None opens that side), preprints excluded last when the filters say so. The
    whole range and every year slice of the split are written by this one function. PURE."""
    from .sources import pubmed_years_term  # lazy: sources is loaded after this module
    term = pubmed_years_term(base, lo, hi)
    return f"({term}) NOT preprint[pt]" if no_preprints else term


def _epmc_bare_phrases(query: str) -> str:
    """A strategy with a term of several words left without quotes (« efficacy OR adverse
    effects »), written so that Europe PMC reads it as every other database does: its words
    joined by AND, in parentheses. Europe PMC does not read them so: measured on 25 December
    2026, on titles and abstracts, « "Wilson disease" OR hepatolenticular degeneration »
    answered 201,148 records against 8,238 with the quotes, and « efficacy OR adverse effects
    OR controlled trial » fewer than « efficacy » alone. Any other query is returned as it is,
    and so is one that names a field of Europe PMC itself (« AUTH:... »). PURE."""
    if not _looks_boolean(query) or re.search(r"\b[A-Z_]{2,}:", query):
        return query
    outside = re.sub(r'"[^"]*"', " \x00 ", query)
    words = re.findall(r"[()]|[^\s()]+", outside)
    operand = [w not in ("(", ")", "AND", "OR", "NOT") for w in words]
    if not any(a and b for a, b in zip(operand, operand[1:], strict=False)):
        return query
    try:
        return _boolean_to_epmc(_parse_boolean_ast(_tokenize_boolean(query))) or query
    except Exception:                                        # noqa: BLE001 - sent as written then
        return query


def europepmc_source_query(boolean: str, no_preprints: bool = False) -> str:
    """The boolean for Europe PMC: without PubMed's field tags, which it matches as text
    (`epmc_query`), and without its preprint collection when the filters exclude preprints.
    Its scope, titles and abstracts, is added when it is sent (`epmc_wrap`). PURE."""
    from .sources import epmc_query  # lazy: sources is loaded after this module
    q = _epmc_bare_phrases(epmc_query(boolean))
    return f"({q}) NOT SRC:PPR" if no_preprints else q


def europepmc_source_parts(boolean: str) -> list[str]:
    """The queries Europe PMC receives instead of `europepmc_source_query` when that one is
    longer than EPMC_MAX_QUERY_CHARS: the strategy split with `_boolean_to_epmc` into
    queries of at most that length whose UNION is the strategy, exclusions kept on each.
    One query when the strategy fits once rendered that way (duplicates folded, wildcards
    out of the phrases); [] when the query fits as it is, or when no split fits in
    EPMC_SPLIT_MAX_PARTS (the search then sends it whole and halves what Europe PMC cannot
    finish). Without the preprint restriction or exclusion, which the search wraps around
    each part (`epmc_wrap`). PURE."""
    from .sources import epmc_query  # lazy: sources is loaded after this module
    if len(epmc_query(boolean)) <= EPMC_MAX_QUERY_CHARS:
        return []
    # Read as the search reads it (single-quoted phrases, orphan parentheses), tags out.
    portable = _portable_boolean(boolean or "")
    if not (portable and _looks_boolean(portable)):
        return []
    return _split_boolean(portable, EPMC_MAX_QUERY_CHARS, render=_boolean_to_epmc,
                          max_parts=EPMC_SPLIT_MAX_PARTS)


def epmc_wrap(query: str, preprints: bool = False, no_preprints: bool = False,
              full_text: bool = False) -> str:
    """One Europe PMC query as a facet sends it: on titles and abstracts, restricted to the
    preprint servers for the preprint facet, without them when the filters exclude preprints.

    Without a field Europe PMC also reads the full texts, and a paper that names a term once
    in its discussion answers: measured on 25 December 2026, 34,009 records for « COVID-19
    and postpartum » against 2,951 on titles and abstracts, all kept, since its records enter
    without a local re-match. `TITLE_ABS:( ... )` applies to the whole group, exclusions
    included (same totals as the field on every term, same day). `full_text` (the filter
    `europepmc_full_text`) leaves the scope out. PURE."""
    if query and not full_text:
        query = f"TITLE_ABS:({query})"
    if preprints:
        return f"({query}) AND (SRC:PPR)"
    return f"({query}) NOT SRC:PPR" if no_preprints else query


def openalex_source_query(boolean: str, plain: str | None = None) -> dict:
    """What the search sends OpenAlex, and through which parameter.

    `how` and `sent` (the strings, in order), `param` (`title_and_abstract`: the
    `title_and_abstract.search` filter, which takes the boolean; `search`: the default
    search, title, abstract and full text) and `native` (its records answer the whole
    boolean, so they need no local re-match):

    - `whole`: the clean boolean, when it fits the URL and the operator cap; and also when
      it fits the URL only and cannot be split within OpenAlex's caps: the search sends it
      whole and halves it when OpenAlex refuses it (`_bisect_boolean`);
    - `parts`: the boolean split under the URL limit AND the operator cap
      (`_url_source_parts`); their union is the boolean;
    - `reduced`: over the URL limit and unsplittable, the reduced form under the URL limit
      (`_shorten_boolean`, no operator cap: a refused query is halved too), through the
      title-and-abstract filter like the boolean it stands for, its records re-matched
      locally. It went through `search`, which reads full texts too, and the search read
      every match: 62,627 records for ISS bcf0 (7 November 2026), where PubMed finds 2,026
      for the same strategy on title and abstract, and OpenAlex's daily allowance was spent
      before the other searches ran;
    - `keywords`: no boolean, the keyword bag through `search`.

    `plain` is the keyword bag of the caller (the populate's falls back on the typed query).
    PURE."""
    portable = _portable_boolean(boolean or "")
    if plain is None:
        plain = _plain_keywords(boolean or "") or (boolean or "").strip()
    if not (portable and _looks_boolean(portable)):
        return {"how": "keywords", "sent": [plain], "param": "search", "native": False}
    clean = _clean_boolean(portable)
    limits = _url_source_limits("openalex")
    if clean and limits["measure"](clean) <= limits["cap"]:
        parts = [] if _url_source_fits_whole("openalex", clean) else _url_source_parts("openalex", portable)
        if parts:
            return {"how": "parts", "sent": parts, "param": "title_and_abstract", "native": True}
        return {"how": "whole", "sent": [clean], "param": "title_and_abstract", "native": True}
    parts = _url_source_parts("openalex", portable) if clean else []
    if parts:
        return {"how": "parts", "sent": parts, "param": "title_and_abstract", "native": True}
    short = _shorten_boolean(portable, limits["cap"], render=limits["render"], measure=limits["measure"])
    if short:
        return {"how": "reduced", "sent": [short], "param": "title_and_abstract", "native": False}
    return {"how": "keywords", "sent": [plain], "param": "search", "native": False}


#: The live panel's five sources and the query each one receives, built by the SAME
#: functions as the populate's (audit A2-04): the panel searched a different question than
#: the search it previews (OpenAlex got eight keywords where the search sends the clean
#: boolean; no year bounds nor preprint exclusion for PubMed; preprints searched although
#: the filters excluded them).
def live_source_queries(boolean: str, pubmed: str | None = None, filters: dict | None = None,
                        widen: bool | None = None) -> dict[str, dict]:
    """For each live source: the query it receives (`query`), how the search derives that
    source's query (`how`: `whole`, `parts`, `reduced`, `keywords`, `skipped`), and `note`.
    PURE: no network, no database.

    PubMed, Europe PMC and OpenAlex read the functions the populate sends with
    (`pubmed_source_query` and `pubmed_source_term`, `europepmc_source_query`,
    `openalex_source_query`), within the scenario's year bounds and without preprints when
    the filters say so. A preview runs ONE query per source: when the search sends OpenAlex
    several (`parts`), or one over its operator cap that it halves on a refusal, the
    preview sends the reduced form under that cap through the same parameter, and `note`
    says so. Crossref reads free text only: the keyword bag. The preprint facet is not
    searched at all when the filters exclude preprints."""
    from .sources import period_query, pubmed_year_bounds  # lazy: sources is loaded after this module
    boolean = (boolean or "").strip()
    pubmed = (pubmed or "").strip() or boolean
    portable = _portable_boolean(boolean)
    plain = _plain_keywords(boolean) or boolean
    no_preprints = excludes_preprints(filters)
    full_text = searches_epmc_full_text(filters)
    lo, hi = pubmed_year_bounds(filters)
    out: dict[str, dict] = {}
    # PubMed: the populate's union, its year bounds and its preprint exclusion.
    pm = pubmed_source_term(pubmed_source_query(boolean, pubmed, widen=widen), lo, hi, no_preprints)
    out["PubMed"] = {"query": pm, "how": "whole", "years": [lo, hi], "preprints_excluded": no_preprints}
    # OpenAlex: what the search sends when that is one query OpenAlex accepts.
    oa = openalex_source_query(boolean, plain=plain)
    one = oa["sent"][0] if len(oa["sent"]) == 1 else ""
    if one and (oa["how"] == "keywords" or _count_operators(one) <= OPENALEX_MAX_OPERATORS):
        out["OpenAlex"] = {"query": one, "how": oa["how"], "param": oa["param"]}
    else:
        limits = _url_source_limits("openalex")
        short = _shorten_boolean(portable, limits["cap"], render=limits["render"], measure=limits["measure"],
                                 max_operators=limits["max_operators"])
        what = (f"the whole boolean in {len(oa['sent'])} parts" if oa["how"] == "parts"
                else f"one query of {_count_operators(one)} operators, halved when OpenAlex refuses it")
        out["OpenAlex"] = {"query": short or plain, "how": oa["how"],
                           "param": oa["param"] if short else "search",
                           "note": (f"the search sends {what}; a preview runs one query, so it sends "
                                    + ("this reduced form, under OpenAlex's operator cap" if short
                                       else "the keywords"))}
    out["Crossref"] = {"query": plain, "how": "keywords", "note": "this API reads free text, never a boolean"}
    # Europe PMC: its query, or, when the search sends the strategy in parts (its engine
    # cannot finish a longer one, `EPMC_MAX_QUERY_CHARS`), the reduced form under that length,
    # since a preview runs one query and the whole one would come back 503.
    epmc, epmc_how, epmc_note = (europepmc_source_query(boolean) if boolean else plain), "whole", None
    epmc_parts = europepmc_source_parts(boolean) if boolean else []
    if len(epmc_parts) == 1:
        epmc = epmc_parts[0]
    elif epmc_parts:
        short = _shorten_boolean(portable, EPMC_MAX_QUERY_CHARS, render=_boolean_to_epmc)
        epmc, epmc_how = short or plain, "parts"
        epmc_note = (f"the search sends the whole boolean in {len(epmc_parts)} parts; a preview runs "
                     f"one query, so it sends " + ("this reduced form" if short else "the keywords"))
    out["EuropePMC"] = {"query": (period_query("europepmc", epmc_wrap(epmc, no_preprints=no_preprints,
                                                                        full_text=full_text), lo, hi)
                                  if boolean else plain), "how": epmc_how,
                        "preprints_excluded": no_preprints, **({"note": epmc_note} if epmc_note else {})}
    if no_preprints:
        out["Preprints"] = {"query": "", "how": "skipped", "note": "the filters exclude preprints"}
    else:
        # The facet of the search: Europe PMC's query, restricted to its preprint collection.
        out["Preprints"] = {"query": period_query("preprints", epmc_wrap(epmc, preprints=True, full_text=full_text),
                                                  lo, hi), "how": epmc_how,
                            **({"note": epmc_note} if epmc_note else {})}
    return out


def source_query_plan(boolean: str, pubmed: str | None = None, widen: bool | None = None,
                      epmc_full_text: bool = False) -> list[dict]:
    """For each source, what it will receive of `boolean`, and why.

    `how` is one of: `whole` (the query as written), `body` (whole, in the request body, so
    no length applies), `parts` (split into queries whose union is the query), `reduced`
    (the same tree with each OR block cut to its first terms, exclusions dropped) or
    `keywords` (free text, this source takes no boolean).

    `sent` is the thing a reviewer actually asked for: the EXACT string, or strings, that
    database receives, in its own syntax, ready to paste into its own site. Saying
    "openalex: 4 parts" told a reader that something was split but not what was sent, and
    PRISMA-S asks for the strategy as submitted to each database. One entry normally, one
    per part when the query is split, and the keyword bag when a source cannot express the
    boolean at all. `pubmed` is the strategy's own PubMed variant, the only one that keeps
    its field tags (eutils reads them; every other API matches them as text).

    A `note` comes with its `note_code` (and `note_detail`, the PubMed problem), which the
    interface translates: the note itself is English, for the logs and the API's readers.

    PURE: no network, no database, no model."""
    from .sources import EPMC_POST_ABOVE_ENCODED  # lazy: sources is loaded after this module
    out: list[dict] = []
    portable = _portable_boolean(boolean or "")
    real = bool(portable) and _looks_boolean(portable)
    clean = _clean_boolean(portable) if real else ""
    # The keyword bag, rendered once: up to six sources can fall back to it.
    plain = _plain_keywords(boolean or "") or (boolean or "").strip()
    for name, carriage, limit_name in SOURCE_QUERY_CARRIAGE:
        row: dict = {"source": name, "limit": limit_name, "carriage": carriage}
        if not real:
            row.update(how="keywords", note="no boolean query: every source gets keywords",
                       note_code="no_boolean", sent=[plain])
            out.append(row)
            continue
        if carriage == "keywords":
            row.update(how="keywords", note="this API reads free text, never a boolean",
                       note_code="free_text", sent=[plain])
        elif carriage == "body":
            # PubMed is the one source that keeps the field tags: it takes the strategy's
            # own PubMed variant when there is one, OR-ed with the portable boolean, as the
            # search sends it (`pubmed_source_query`). Its year bounds and the preprint
            # exclusion are appended per slice at search time (`pubmed_source_term`).
            sent = (pubmed_source_query(boolean, pubmed, widen=widen) if name == "pubmed"
                    else (core_source_query(boolean) or clean or portable) if name == "core"
                    else (clean or portable))
            _core_parts = core_source_parts(boolean) if name == "core" else []
            if _core_parts:
                # A block of word groups longer than CORE reads whole: one query per
                # combination of its chunks, whose union is the positive strategy.
                row.update(how="parts", encoded=_url_encoded_len(sent), parts=len(_core_parts),
                           sent=_core_parts)
            else:
                row.update(how="body", encoded=_url_encoded_len(sent), sent=[sent])
            if name == "core" and core_drops_exclusions(boolean):
                row["note"] = ("sent without its exclusions, which made CORE answer nothing: "
                               "LiteRev applies them to the records CORE returns")
                row["note_code"] = "core_exclusions"
            # A PubMed variant of its own that PubMed cannot read (a quote left open makes the
            # whole query find nothing): said before the search, which checks it against the
            # general strategy alone when the model wrote it (`_fetch_pubmed`).
            _problem = (pubmed_variant_problem(pubmed) if name == "pubmed" and pubmed
                        and pubmed.strip() != (boolean or "").strip() else "")
            if _problem:
                row["note"] = (f"the PubMed variant cannot be read as written ({_problem}): PubMed would find nothing or "
                               f"too little; a model-written variant is replaced by the general "
                               f"strategy when that alone finds more")
                row.update(note_code="pubmed_unreadable", note_detail=_problem)
        elif carriage == "body_above":
            # Above EPMC_MAX_QUERY_CHARS, Europe PMC's engine cannot finish the query in
            # time and answers 503, in a body as in a URL: the search sends the parts.
            whole = europepmc_source_query(boolean)
            parts = europepmc_source_parts(boolean)
            if len(parts) > 1:
                # Measured in characters against its limit, like DOAJ's.
                row.update(how="parts", encoded=len(whole), limit_value=EPMC_MAX_QUERY_CHARS,
                           parts=len(parts), sent=[epmc_wrap(p, full_text=epmc_full_text) for p in parts])
            else:
                sent = epmc_wrap(parts[0] if parts else whole, full_text=epmc_full_text)
                enc = _url_encoded_len(sent)
                row.update(how="body" if enc > EPMC_POST_ABOVE_ENCODED else "whole",
                           encoded=enc, limit_value=EPMC_POST_ABOVE_ENCODED, sent=[sent])
                if not parts and len(whole) > EPMC_MAX_QUERY_CHARS:
                    row["note"] = ("too long for Europe PMC to finish in one query and no split "
                                   "fits: sent whole, and halved if Europe PMC refuses it")
                    row["note_code"] = "epmc_too_long"
        elif carriage == "operators":
            # OpenAIRE's query is ALWAYS compiled by `_shorten_boolean`, which also drops
            # the exclusions, or replaced by the split when one exists: the search never
            # hands it the clean boolean. So the plan compares the two forms instead of
            # guessing from the operator count. It guessed before, and on a strategy whose
            # parts fit in four operators but not in the URL it announced parts where the
            # search sent a reduction, and the whole boolean where the search dropped a NOT.
            n = _count_operators(clean)
            cap = OPENAIRE_MAX_OPERATORS
            parts = _split_boolean(portable, URL_QUERY_MAX_ENCODED, measure=_url_encoded_len,
                                   max_operators=cap)
            short = _shorten_boolean(portable, URL_QUERY_MAX_ENCODED, max_operators=cap,
                                     measure=_url_encoded_len)
            row.update(how=("parts" if parts else ("whole" if short and short == clean
                                                   else "reduced")),
                       operators=n, limit_value=cap, parts=len(parts) or None,
                       sent=parts or [short or plain])
        elif name == "openalex":
            # What the search sends, read off the function it sends with
            # (`openalex_source_query`): whole, split under the URL and operator caps, or,
            # when no split fits those caps, whole within the URL (halved on a refusal) or
            # reduced under the URL limit alone. The plan used to show an operator-capped
            # reduction there, which the search never sends (audit A2-13).
            oa = openalex_source_query(boolean, plain=plain)
            row.update(how=oa["how"], encoded=_url_encoded_len(clean) if clean else None,
                       operators=_count_operators(clean) if clean else None,
                       limit_value=URL_QUERY_MAX_ENCODED,
                       parts=len(oa["sent"]) if oa["how"] == "parts" else None,
                       param=oa["param"], sent=list(oa["sent"]))
            if oa["how"] == "keywords":
                row.update(note="no form of the boolean fits this API's URL limit",
                           note_code="url_limit")
        else:                                   # url
            render, measure, cap = _url_source_render(name)
            if name in ("semantic_scholar", "arxiv"):
                try:
                    rendered = render(_parse_boolean_ast(_tokenize_boolean(portable))) or ""
                except Exception:                        # noqa: BLE001 - a plan, never fatal
                    rendered = ""
            else:
                rendered = clean       # OpenAlex, ClinicalTrials.gov, DOAJ: the clean boolean
            if not rendered:
                row.update(how="keywords", note="this API cannot express the query (a NOT it "
                                                "has no syntax for)", note_code="no_syntax",
                           sent=[plain])
            elif _url_source_fits_whole(name, rendered):
                row.update(how="whole", encoded=measure(rendered), limit_value=cap,
                           sent=[rendered])
            else:
                # The split of the SEARCH: the same renderer, measure, caps and, for
                # OpenAlex, the same operator cap (`_url_source_parts`, audit A2-13).
                parts = _url_source_parts(name, portable)
                _ops = _url_source_limits(name)["max_operators"]
                row.update(how="parts" if parts else "reduced", encoded=measure(rendered),
                           operators=_count_operators(rendered) if _ops is not None else None,
                           limit_value=cap, parts=len(parts) or None,
                           sent=parts or [_shorten_boolean(portable, cap, render=render,
                                                           measure=measure, max_operators=_ops) or plain])
        # Never a null and never a blank: a row always names what that database receives.
        row["sent"] = [s for s in (row.get("sent") or []) if isinstance(s, str) and s.strip()]
        out.append(row)
    return out
