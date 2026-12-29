"""The evidence brief as a citable document: inline citations, numbered references, figures.

What this is for. The commercial report we compared against is a polished ten-page PDF
with numbered figures and a full reference list, and it reads like a paper. Our brief held
the same substance in seventeen JSON fields and a `key_references` list the model wrote
from memory, which reads like a tool's output. The difference is not cosmetic: a claim you
cannot trace to a row is a claim a reviewer cannot check.

So this assembles, from material that already exists and with no LLM call of its own:

  methods      the query, the threshold, the PRISMA counts, the models and the reasoning
               effort that produced the text, and the number of relevant articles the
               synthesis speaks for;
  narrative    the brief's prose, with the `[id]` markers the model was asked to place
               renumbered to the reference list, and any marker that does not resolve
               reported rather than deleted;
  claims       the graded claim table, strengths and their basis (api/evidence.py);
  gaps         the concept matrix, counted over the whole relevant subset (api/digest.py);
  references   built from the DATABASE, not from the model. This is the part a generated
               reference list cannot be trusted with, and the part that makes every
               number in the document resolvable to a row a reviewer can open.

Markdown, deliberately. It needs no new dependency in a deployment whose API boot is
dependency-light, it diffs, and pandoc turns it into whatever a journal asks for. The
interface keeps its own print-to-PDF view for reading on screen.

Everything here is pure except `evidence_report`, which only reads.
"""
from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException, Query
from sqlalchemy import text

from .core import _norm_lang, app, engine, logger, say
from .exports import article_ref
from .notices import with_notices
from .search import _combined_query_text, _federated_queries
from .scenario_store import (_get_scenario_rerank_threshold, _get_scenario_threshold,
                             _get_user_scenario_or_404, relevant_gate_sql,
                             screening_status_sql, threshold_provenance)
from .study_design import level_label

#: `[12]` or `[12, 34]`: what the brief's prompt asks the model to place in its prose. A
#: bare number in brackets is also how a numbered reference appears in a paper, which is
#: the point: the marker the model writes and the marker the reader sees are the same
#: shape, so renumbering is a substitution rather than a rewrite.
_CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")

#: Which brief fields carry prose a citation can appear in. Lists are flattened; the
#: structured fields (claims, key_references) are rendered separately.
_NARRATIVE_FIELDS = (
    ("executive_summary", "Résumé exécutif"),
    ("clinical_context", "Contexte"),
    ("evidence_synthesis", "Synthèse des évidences"),
    ("population_summary", "Populations étudiées"),
    ("intervention_summary", "Interventions et expositions"),
    ("outcome_summary", "Critères de jugement"),
    ("methodological_quality", "Qualité méthodologique"),
    ("clinical_implications", "Implications pratiques"),
    ("future_research", "Recherche future"),
)
_LIST_FIELDS = (
    ("key_findings", "Principaux constats"),
    ("recommended_actions", "Actions recommandées"),
    ("implementation_recommendations", "Recommandations de mise en oeuvre"),
    ("limitations", "Limites"),
    ("research_gaps", "Lacunes identifiées"),
)

#: The same titles in English. The report was French whatever the brief's language: an
#: English brief for a foreign team came out under "Niveau de preuve global" and "Qualité
#: méthodologique", with claim strengths reading "Faible".
_TITLES_EN = {
    "executive_summary": "Executive summary",
    "clinical_context": "Context",
    "evidence_synthesis": "Evidence synthesis",
    "population_summary": "Populations studied",
    "intervention_summary": "Interventions and exposures",
    "outcome_summary": "Outcomes",
    "methodological_quality": "Methodological quality",
    "clinical_implications": "Practical implications",
    "future_research": "Future research",
    "key_findings": "Key findings",
    "recommended_actions": "Recommended actions",
    "implementation_recommendations": "Implementation recommendations",
    "limitations": "Limitations",
    "research_gaps": "Research gaps",
}

#: Every other sentence of the report, in both languages, with the same placeholders.
_REPORT_STRINGS = {
    "fr": {
        "generated": "*Généré le {date}*",
        "methods": "## 1. Méthodes",
        "query": ("Stratégie booléenne envoyée aux bases (telle qu'elle est enregistrée pour "
                  "cette revue) : `{query}`."),
        "query_pubmed": "Variante envoyée à PubMed : `{query}`.",
        "query_typed": ("Texte envoyé aux bases tel qu'il a été saisi (aucune stratégie distincte "
                        "n'est enregistrée) : `{query}`."),
        "query_rounds": ("La revue a été cherchée {n} fois ; le texte de chaque recherche passée "
                         "n'est pas conservé, seule la stratégie actuelle l'est."),
        "query_missing": "non renseignée",
        "ident_sources": "Sources interrogées ({n}) : {list}.",
        "ident_dates": "Date de la recherche : {dates}.",
        "ident_dates_many": "Dates des recherches : {dates}.",
        "ident_period": "Période de publication demandée : {period}.",
        "ident_preprints_out": "Préprints exclus par la recherche.",
        "ident_preprints_in": "Préprints acceptés.",
        "ident_registers": "Registres d'essais comptés à part des bases : {list}.",
        "ident_corpus": ("Ces chiffres d'identification viennent du corpus, la recherche n'ayant "
                         "pas enregistré les siens."),
        "outcome": {"ok": "a répondu", "empty": "aucun résultat", "cached": "réponse rejouée",
                    "skipped": "non interrogée", "error": "en échec",
                    "cut_by_budget": "coupée par le budget"},
        "flow_title": ("Flux PRISMA 2020 (les mêmes chiffres que le diagramme exporté depuis la "
                       "carte PRISMA) :"),
        "relevant": ("Un article est *pertinent* lorsqu'il dépasse le seuil de similarité "
                     "({threshold}){rerank} **ou** qu'un relecteur l'a inclus à la main ; les "
                     "articles écartés au screening ne le sont jamais. La synthèse ci-dessous "
                     "porte sur la **totalité des {n} articles pertinents** : les agrégats "
                     "(années, devis, pays, revues, concepts, matrice de lacunes) sont calculés "
                     "en SQL sur l'ensemble complet, sans échantillonnage. Les articles "
                     "reproduits intégralement dans le prompt du générateur ne servent qu'à "
                     "citer."),
        "rerank": (" et, quand il a été calculé, dont le score de reclassement (cross-encoder) "
                   "atteint {r}"),
        "threshold_default": "par défaut, non choisi",
        "unscored": ("Sans score de similarité : {n} (hors du sous-ensemble pertinent tant "
                     "qu'ils ne sont pas scorés, sauf inclusion à la main)"),
        "warning": ("> **Avertissement** : le calcul des agrégats a échoué, les totaux "
                    "ci-dessus ne décrivent pas le corpus complet."),
        "years": "Années : {a} à {b}",
        "included": "Inclus par un relecteur : {n}",
        "with_pico": "Avec PICO extrait : {n}",
        "with_fulltext": "Avec texte intégral : {n}",
        "model": "modèle de rédaction `{m}`",
        "model_fallback": "modèle de rédaction `{m}` (à la place de `{r}`, qui a décliné la demande)",
        "effort": "effort de raisonnement `{e}`",
        "ceiling": "plafond de certitude du corpus `{c}`",
        "not_recorded": "non renseigné",
        "produced": ("Texte produit avec : {bits}. Les forces de preuve des affirmations ne "
                     "sont pas écrites par le modèle : elles sont calculées d'après les devis "
                     "des articles cités."),
        "results": "## 2. Résultats",
        "single": "une seule étude, abaissé d'un niveau",
        "capped": "plafonné par le corpus (devis cités : {d})",
        "claims_title": "### Figure {n}. Affirmations et force des preuves",
        "claims_headers": ["Affirmation", "Force", "Base du calcul", "Références"],
        "claims_note": ("La force est calculée, non déclarée : le devis le plus solide parmi "
                        "les articles cités fixe le niveau, une affirmation reposant sur une "
                        "seule étude perd un niveau, et le plafond du corpus s'applique en "
                        "dernier. Ce barème n'évalue ni le risque de biais, ni la cohérence, ni "
                        "la précision : ce n'est pas une évaluation GRADE complète."),
        "unverified": ("> **Citations non vérifiables** ({n}) : {ids}. Ces identifiants ne "
                       "correspondent à aucun article du corpus de ce scénario."),
        "matrix_title": "### Figure {n}. Matrice de lacunes ({r} x {c})",
        "matrix_note": ("Nombre d'articles pertinents associant chaque concept en ligne à "
                        "chaque concept en colonne, compté sur l'ensemble du sous-ensemble "
                        "pertinent. Une case vide signifie qu'**aucun article de ce corpus** ne "
                        "traite les deux ensemble ; ce n'est pas une preuve d'absence dans la "
                        "littérature. Lisible sur {a} des {b} articles pertinents : les autres "
                        "n'ont pas de concepts extraits et n'apparaissent pas dans cette "
                        "matrice."),
        "matrix_truncated": ("> Axes tronqués pour la lecture : {r}/{rt} lignes, {c}/{ct} "
                             "colonnes. Les cases hors de cette fenêtre ne sont pas rapportées "
                             "comme lacunes."),
        "level_title": "## 3. Niveau de preuve global",
        "level": "- Niveau de preuve : {v}",
        "grade": "- Grade de recommandation : {v}",
        "refs_title": "## 4. Références",
        "no_refs": "*Aucune citation résolue dans ce brief.*",
        "refs_note": ("Les {n} références ci-dessus sont construites à partir des lignes du "
                      "corpus, et non rédigées par le modèle. `[LR…]` est l'identifiant LiteRev de "
                      "l'article, celui que l'application affiche à côté de chaque article et "
                      "que porte chaque export, par lequel un relecteur retrouve la notice."),
        "unresolved": ("> **Appels de citation non résolus** : {ids}. Ils apparaissent dans le "
                       "texte suivis d'un `?` et ne correspondent à aucun article du corpus."),
        "no_authors": "[auteurs non renseignés]",
        "notice_retracted": "[ARTICLE RÉTRACTÉ]", "notice_concern": "[expression de réserve publiée]",
        "no_title": "[titre non renseigné]",
        "status_excluded": "*(désormais exclu au screening)*",
        "status_below_threshold": "*(désormais sous le seuil de pertinence)*",
        "status_duplicate": "*(désormais marqué comme doublon)*",
        "not_relevant": ("> **Références sorties du sous-ensemble pertinent** ({n}) : {refs}. Le "
                         "brief les citait quand il a été généré ; elles appartiennent toujours "
                         "au corpus du scénario mais ne font plus partie des articles que les "
                         "analyses lisent."),
    },
    "en": {
        "generated": "*Generated on {date}*",
        "methods": "## 1. Methods",
        "query": ("Boolean strategy sent to the databases (as stored for this review): "
                  "`{query}`."),
        "query_pubmed": "Variant sent to PubMed: `{query}`.",
        "query_typed": ("Text sent to the databases as it was typed (no separate strategy is "
                        "stored): `{query}`."),
        "query_rounds": ("The review was searched {n} times; the text of each past search is not "
                         "kept, only the current strategy is."),
        "query_missing": "not provided",
        "ident_sources": "Sources searched ({n}): {list}.",
        "ident_dates": "Date of the search: {dates}.",
        "ident_dates_many": "Dates of the searches: {dates}.",
        "ident_period": "Publication period asked for: {period}.",
        "ident_preprints_out": "Preprints excluded by the search.",
        "ident_preprints_in": "Preprints accepted.",
        "ident_registers": "Trial registers counted apart from the databases: {list}.",
        "ident_corpus": ("These identification figures come from the corpus: the search did not "
                         "record its own."),
        "outcome": {"ok": "answered", "empty": "no results", "cached": "replayed answer",
                    "skipped": "not searched", "error": "failed", "cut_by_budget": "cut off by the budget"},
        "flow_title": ("PRISMA 2020 flow (the same figures as the diagram exported from the PRISMA "
                       "card):"),
        "relevant": ("An article is *relevant* when it passes the similarity threshold "
                     "({threshold}){rerank} **or** a reviewer included it by hand; articles "
                     "excluded at screening never are. The synthesis below covers **all {n} "
                     "relevant articles**: the aggregates (years, designs, countries, journals, "
                     "concepts, gap matrix) are computed in SQL over the complete set, without "
                     "sampling. The articles reproduced in full in the generator's prompt serve "
                     "only for quotation."),
        "rerank": " and, where it was computed, whose reranking (cross-encoder) score reaches {r}",
        "threshold_default": "default, not chosen",
        "unscored": ("Without a similarity score: {n} (outside the relevant set until scored, "
                     "unless included by hand)"),
        "warning": ("> **Warning**: the aggregation failed; the totals above do not describe "
                    "the complete corpus."),
        "years": "Years: {a} to {b}",
        "included": "Included by a reviewer: {n}",
        "with_pico": "With extracted PICO: {n}",
        "with_fulltext": "With full text: {n}",
        "model": "writing model `{m}`",
        "model_fallback": "writing model `{m}` (in place of `{r}`, which declined the request)",
        "effort": "reasoning effort `{e}`",
        "ceiling": "corpus certainty ceiling `{c}`",
        "not_recorded": "not recorded",
        "produced": ("Text produced with: {bits}. The strength of each claim is not written by "
                     "the model: it is computed from the study designs of the articles cited."),
        "results": "## 2. Results",
        "single": "a single study, downgraded one level",
        "capped": "capped by the corpus (designs cited: {d})",
        "claims_title": "### Figure {n}. Claims and strength of evidence",
        "claims_headers": ["Claim", "Strength", "Basis", "References"],
        "claims_note": ("The strength is computed, not declared: the strongest design among the "
                        "articles cited sets the level, a claim resting on a single study loses "
                        "one level, and the corpus ceiling applies last. This scale does not "
                        "assess risk of bias, consistency or precision: it is not a full GRADE "
                        "assessment."),
        "unverified": ("> **Unverifiable citations** ({n}): {ids}. These identifiers match no "
                       "article in this scenario's corpus."),
        "matrix_title": "### Figure {n}. Gap matrix ({r} x {c})",
        "matrix_note": ("Number of relevant articles pairing each row concept with each column "
                        "concept, counted over the whole relevant subset. An empty cell means "
                        "that **no article in this corpus** addresses both together; it is not "
                        "evidence of absence from the literature. Readable on {a} of the {b} "
                        "relevant articles: the others have no extracted concepts and do not "
                        "appear in this matrix."),
        "matrix_truncated": ("> Axes truncated for reading: {r}/{rt} rows, {c}/{ct} columns. "
                             "Cells outside this window are not reported as gaps."),
        "level_title": "## 3. Overall level of evidence",
        "level": "- Level of evidence: {v}",
        "grade": "- Grade of recommendation: {v}",
        "refs_title": "## 4. References",
        "no_refs": "*No citation resolved in this brief.*",
        "refs_note": ("The {n} references above are built from the corpus rows, not written by "
                      "the model. `[LR…]` is the article's LiteRev ID, the one the app shows "
                      "beside each article and every export carries, by which a reviewer finds "
                      "the record."),
        "unresolved": ("> **Unresolved citation markers**: {ids}. They appear in the text "
                       "followed by `?` and match no article in the corpus."),
        "no_authors": "[authors not recorded]",
        "notice_retracted": "[RETRACTED ARTICLE]", "notice_concern": "[expression of concern published]",
        "no_title": "[title not recorded]",
        "status_excluded": "*(now excluded at screening)*",
        "status_below_threshold": "*(now below the relevance threshold)*",
        "status_duplicate": "*(now marked as a duplicate)*",
        "not_relevant": ("> **References no longer in the relevant subset** ({n}): {refs}. The "
                         "brief cited them when it was generated; they still belong to the "
                         "scenario's corpus but are no longer among the articles the analyses "
                         "read."),
    },
}


def _lang_key(lang: str | None) -> str:
    return "en" if (lang or "fr").lower().startswith("en") else "fr"


def _level_text(value: Any, key: str) -> Any:
    """A level as the report's reader should read it. The values stay French on the server
    (they are compared elsewhere); in an English report they are shown in English, from
    the GRADE scale (`level_label`) or, for the older brief labels ("Modéré", "Fort"),
    from the brief's own vocabulary."""
    if key != "en" or not isinstance(value, str):
        return value
    shown = level_label(value, "en")
    if shown != value:
        return shown
    from .evidence import brief_level                       # lazy: evidence imports widely
    return brief_level(value, "en")


def cited_ids(brief: dict) -> list[int]:
    """Every article id the brief refers to, in order of first appearance.

    Both sources count: the `[id]` markers in the prose and the verified `article_ids` of
    the graded claims. A reference list assembled from only one of them would leave
    numbers in the text pointing at nothing."""
    seen: list[int] = []

    def _add(value):
        try:
            n = int(value)
        except (TypeError, ValueError):
            return
        if n not in seen:
            seen.append(n)

    for field, _ in (*_NARRATIVE_FIELDS, *_LIST_FIELDS):
        value = brief.get(field)
        for chunk in (value if isinstance(value, list) else [value]):
            if not isinstance(chunk, str):
                continue
            for match in _CITATION.finditer(chunk):
                for part in match.group(1).split(","):
                    _add(part.strip())
    for claim in (brief.get("claims") or []):
        if isinstance(claim, dict):
            for value in (claim.get("article_ids") or []):
                _add(value)
    return seen


def renumber(prose: str, numbers: dict[int, int]) -> tuple[str, list[int]]:
    """Rewrite `[id]` markers as `[n]` reference numbers. Returns (text, unresolved ids).

    An id with no reference is LEFT IN PLACE and reported, not silently removed: a
    citation the corpus cannot resolve is a fact about the brief, and deleting it would
    make the text look better than it is while destroying the evidence of why."""
    unresolved: list[int] = []

    def _sub(match):
        out = []
        for part in match.group(1).split(","):
            try:
                article_id = int(part.strip())
            except ValueError:
                continue
            if article_id in numbers:
                out.append(str(numbers[article_id]))
            else:
                if article_id not in unresolved:
                    unresolved.append(article_id)
                out.append(f"{article_id}?")
        return f"[{', '.join(out)}]" if out else match.group(0)

    return _CITATION.sub(_sub, prose or ""), unresolved


def format_reference(n: int, article: dict, lang: str | None = "fr") -> str:
    """One numbered reference, Vancouver-ish, from the DATABASE row.

    Not from the model: a generated bibliography is the single easiest thing in an
    evidence product to get confidently wrong, and the row is right there."""
    from .exports import _authors_list

    s = _REPORT_STRINGS[_lang_key(lang)]
    authors = _authors_list(article.get("authors") or "")
    if len(authors) > 6:
        who = ", ".join(authors[:6]) + ", et al."
    elif authors:
        who = ", ".join(authors)
    else:
        who = s["no_authors"]
    # Le point après les auteurs n'est pas cosmétique : sans lui le titre s'enchaîne au
    # dernier auteur ("Roe B A trial of vaccination."), ce qui casse la lecture et tout
    # analyseur de bibliographie. `rstrip` évite le double point après « et al. ».
    bits = [f"{n}. {who.rstrip('.')}.",
            (article.get("title") or s["no_title"]).rstrip(".") + "."]
    if article.get("journal"):
        bits.append(f"{article['journal']}.")
    if article.get("year"):
        bits.append(f"{article['year']}.")
    if article.get("doi"):
        bits.append(f"doi:{article['doi']}")
    elif article.get("pmid"):
        bits.append(f"PMID:{article['pmid']}")
    # L'identifiant interne reste visible : c'est par lui qu'un relecteur retrouve la
    # ligne dans le corpus, et c'est ce qu'un rapport commercial ne peut pas offrir.
    bits.append(f"[{article_ref(article.get('id'))}]")
    if (article.get("notice") or {}).get("kind") in ("retracted", "concern"):
        bits.append(s[f"notice_{article['notice']['kind']}"])
    return " ".join(bits)


def _cached_brief(scenario_id: str) -> dict | None:
    """The stored Evidence Brief, or None. Never generates one.

    `GET /scenarios/{id}/evidence-brief/llm` serves the cache but FALLS BACK to launching
    a generation when the fingerprint has moved, which is right for that endpoint and
    wrong for this one: a report is a read, and a GET that quietly spends a minute of
    model time and a few thousand tokens is not. A stale brief is still reported, and says
    when it was generated, so the reader can judge."""
    # Le RAPPORT narratif, par le lecteur qui sait où il est. Lu ici en SQL sur
    # `evidence_brief_json`, il attrapait le portrait du corpus dès que celui-ci avait
    # gagné la course pour cette colonne : un rapport citable sans une seule affirmation,
    # sans rien pour dire pourquoi.
    try:
        from .evidence import stored_llm_brief
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"_cached_brief {scenario_id}: {e}")
        return None
    brief = stored_llm_brief(scenario_id)
    if not brief:
        return None
    return brief if brief.get("error") is None else None


def _cited_articles(scenario_id: str, ids: list[int], threshold: float) -> dict[int, dict]:
    """Les articles cités, cherchés dans TOUT le corpus du scénario (chaque article qui
    lui est lié), avec ce qu'ils sont devenus : `relevance_status` vaut `relevant`,
    `excluded`, `below_threshold` ou `duplicate`.

    Ils étaient cherchés dans le seul sous-ensemble pertinent ACTUEL : un brief en cache
    qui citait un article exclu depuis, ou passé sous un seuil relevé, affichait « ne
    correspond à aucun article du corpus », ce qui était faux, et perdait la référence.
    Un identifiant qui n'est lié à aucun article du scénario reste, lui, non résolu."""
    if not ids:
        return {}
    gate = relevant_gate_sql("d", "ars", ":thr")
    status = screening_status_sql("d", "ars")
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT d.id, d.title, d.authors, d.journal, d.year, d.doi, d.pmid,
                   CASE WHEN {gate} THEN 'relevant'
                        WHEN d.is_duplicate IS TRUE THEN 'duplicate'
                        WHEN {status} = 'excluded' THEN 'excluded'
                        ELSE 'below_threshold' END AS relevance_status
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
            WHERE d.id = ANY(:ids)
        """), {"sid": scenario_id, "thr": threshold,
               "ids": [int(i) for i in ids]}).mappings().all()
    return {int(r["id"]): r for r in with_notices(rows)}


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    """A markdown table, with pipes in cell text escaped so a title cannot break it."""
    def _cell(value):
        return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")
    out = ["| " + " | ".join(_cell(h) for h in headers) + " |",
           "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        out.append("| " + " | ".join(_cell(c) for c in row) + " |")
    return out


def _rerank_clause(rerank_threshold: float | None, lang: str | None = "fr") -> str:
    """La phrase qui dit le SECOND seuil, quand il est posé. La définition de « pertinent »
    de la section Méthodes ne nommait que la similarité : un seuil de rerank retirait des
    articles de l'ensemble analysé sans que le rapport le dise. Vide sans second seuil."""
    try:
        r = float(rerank_threshold or 0.0)
    except (TypeError, ValueError):
        return ""
    if r <= 0:
        return ""
    return _REPORT_STRINGS[_lang_key(lang)]["rerank"].format(r=f"{r:.2f}")


def _identification_lines(prisma: dict, s: dict, lang: str) -> list[str]:
    """The search as PRISMA-S asks it to be reported, from the figures the search STORED
    (`prisma.identification`): the sources and what each did, its records, the date of each
    search, the period and the preprints, the registers apart. A figure not recorded is not
    written. Pure."""
    from .review import _PRISMA_SOURCE_NAMES, PRISMA_REGISTERS     # lazy: review is large
    ident = prisma.get("identification") or {}
    out: list[str] = []
    if ident.get("figures_from") == "corpus":
        out.append(s["ident_corpus"])
    by_source = {str(k): int(v or 0) for k, v in (ident.get("by_source") or {}).items() if k != "db_cache"}
    outcomes = {str(k): str(v) for k, v in (ident.get("source_outcomes") or {}).items()}
    names = sorted(set(by_source) | set(outcomes), key=lambda k: (-by_source.get(k, 0), k))
    fmt = (lambda n: f"{n:,}".replace(",", " ")) if lang == "fr" else (lambda n: f"{n:,}")
    items = []
    for k in names:
        label = _PRISMA_SOURCE_NAMES.get(k, k)
        bit = f"{label} {fmt(by_source[k])}" if k in by_source else label
        o = outcomes.get(k)
        if o and o not in ("ok", "empty"):
            bit += f" ({s['outcome'].get(o, o)})"
        elif o == "empty" and not by_source.get(k):
            bit += f" ({s['outcome']['empty']})"
        items.append(bit)
    if items:
        out.append(s["ident_sources"].format(n=len(items), list=", ".join(items)))
    regs = [_PRISMA_SOURCE_NAMES.get(k, k) for k in by_source if k in PRISMA_REGISTERS and by_source[k]]
    if regs:
        out.append(s["ident_registers"].format(list=", ".join(regs)))
    dates = [str(r.get("computed_at"))[:10] for r in (ident.get("rounds") or [])
             if isinstance(r, dict) and r.get("computed_at")]
    if not dates and ident.get("computed_at"):
        dates = [str(ident["computed_at"])[:10]]
    if dates:
        out.append(s["ident_dates_many" if len(dates) > 1 else "ident_dates"].format(dates=", ".join(dates)))
        if len(dates) > 1:
            out.append(s["query_rounds"].format(n=len(dates)))
    period = ident.get("period") if isinstance(ident.get("period"), dict) else None
    if period:
        from .review import _period_text
        out.append(s["ident_period"].format(period=_period_text(period)))
    if ident.get("figures_from") == "search_run":
        out.append(s["ident_preprints_out" if ident.get("preprints_excluded") else "ident_preprints_in"])
    return [" ".join(out), ""] if out else []


def _flow_lines(prisma: dict, s: dict, lang: str) -> list[str]:
    """The PRISMA flow as nested lists: the diagram's own lines (`review.prisma_flow`), in
    the order and with the figures the exported diagram shows, and its notes. Pure."""
    from .review import _prisma_line_text, prisma_flow       # lazy: review is large
    flow = prisma_flow(prisma, lang)
    out = [s["flow_title"], ""]
    for stage in flow["stages"]:
        for box in (stage["main"], stage["side"]):
            for i, ln in enumerate(box):
                if i == 0 and box is stage["main"]:
                    out.append(f"- **{stage['label']}**")
                out.append(f"{'  ' * (ln['level'] + 1)}- {_prisma_line_text(ln, lang)}")
    out.append("")
    for note in flow["notes"]:
        out += [f"> {note}", ""]
    return out


def build_report(brief: dict, digest: dict, matrix: dict | None, prisma: dict | None,
                 articles_by_id: dict, scenario_name: str, query: str | None,
                 threshold: float, rerank_threshold: float | None = None,
                 lang: str | None = "fr", threshold_chosen: bool | None = None,
                 unscored: int | None = None, strategy: dict | None = None) -> dict[str, Any]:
    """The whole document as markdown, plus what could not be resolved. Pure.

    Figures are numbered in the order they appear, as a paper numbers them, so the text
    can refer to "figure 2" and mean it. `lang` is the language of the document around
    the brief's own prose (French by default, as before).

    `threshold_chosen=False` prints the threshold as "default, not chosen": a starting
    value nobody set must not read as a methods decision. `unscored` is the number of
    articles left out of the relevant set for want of a score; both are omitted when
    unknown (None).

    `prisma` is the PRISMA route's answer (`get_user_scenario_prisma`): the identification
    paragraph (sources and their outcome, records per source, search dates, filters,
    duplicates) and the flow, line for line the diagram's (`review.prisma_flow`), are written
    from it, so the methods and the exported diagram cannot disagree. `query` is the boolean
    the federation sends (`search._federated_queries`), and `strategy` that answer whole: its
    PubMed variant, and `source` "query" when no strategy was stored and the typed text went
    out as it is. Nothing is said that is not stored: the text of each past search is not."""
    from .evidence import brief_level                       # lazy: evidence imports widely

    key = _lang_key(lang)
    s = _REPORT_STRINGS[key]
    numbers = {}
    references = []
    # Les références qui ne sont PLUS pertinentes : un brief en cache peut citer un
    # article exclu depuis, ou passé sous un seuil relevé. Il reste une référence (le
    # texte le cite), et la liste dit ce qu'il est devenu au lieu de le perdre.
    not_relevant: list[str] = []
    for article_id in cited_ids(brief):
        article = articles_by_id.get(article_id)
        if article is None:
            continue                                  # compté comme non résolu plus bas
        numbers[article_id] = len(references) + 1
        line = format_reference(len(references) + 1, article, key)
        status = article.get("relevance_status")
        if status in ("excluded", "below_threshold", "duplicate"):
            line += " " + s[f"status_{status}"]
            not_relevant.append(f"[{numbers[article_id]}]")
        references.append(line)

    unresolved: list[int] = []
    lines: list[str] = []
    meta = brief.get("_meta") or {}

    lines += [f"# {scenario_name}", ""]
    if meta.get("generated_at"):
        lines += [s["generated"].format(date=str(meta["generated_at"])[:19]), ""]

    # ── Méthodes ─────────────────────────────────────────────────────────────
    lines += [s["methods"], ""]
    n_relevant = digest.get("n_articles") or 0
    _thr_shown = f"{threshold:.2f}" + (f", {s['threshold_default']}" if threshold_chosen is False else "")
    strategy = strategy or {}
    lines += [s["query_typed" if strategy.get("source") == "query" else "query"].format(
        query=query or s["query_missing"])]
    if strategy.get("pubmed") and " ".join(str(strategy["pubmed"]).split()) != " ".join(str(query or "").split()):
        lines += [s["query_pubmed"].format(query=strategy["pubmed"])]
    lines += [""]
    if prisma:
        lines += _identification_lines(prisma, s, key)
        lines += _flow_lines(prisma, s, key)
    lines += [
        s["relevant"].format(threshold=_thr_shown,
                             rerank=_rerank_clause(rerank_threshold, key), n=n_relevant),
        "",
    ]
    if digest.get("complete") is False:
        lines += [s["warning"], ""]
    facts = []
    if digest.get("year_min") and digest.get("year_max"):
        facts.append(s["years"].format(a=digest["year_min"], b=digest["year_max"]))
    if digest.get("n_included"):
        facts.append(s["included"].format(n=digest["n_included"]))
    if digest.get("n_with_pico") is not None:
        facts.append(s["with_pico"].format(n=digest["n_with_pico"]))
    if digest.get("n_with_fulltext") is not None:
        facts.append(s["with_fulltext"].format(n=digest["n_with_fulltext"]))
    if unscored is not None:
        facts.append(s["unscored"].format(n=unscored))
    if facts:
        lines += ["- " + "\n- ".join(facts), ""]
    # The model that served the brief; with Claude's server-side refusal fallback, another
    # than the one asked for, which is then named too.
    written_by = meta.get("model", s["not_recorded"])
    model_bits = [s["model_fallback"].format(m=written_by, r=meta["fallback_from"])
                  if meta.get("fallback_from") else s["model"].format(m=written_by)]
    if meta.get("reasoning_effort"):
        model_bits.append(s["effort"].format(e=meta["reasoning_effort"]))
    if meta.get("grade_ceiling"):
        model_bits.append(s["ceiling"].format(c=_level_text(meta["grade_ceiling"], key)))
    lines += [s["produced"].format(bits=", ".join(model_bits)), ""]

    # ── Résultats ────────────────────────────────────────────────────────────
    lines += [s["results"], ""]
    for field, title in _NARRATIVE_FIELDS:
        value = brief.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        rewritten, missing = renumber(value, numbers)
        unresolved += [m for m in missing if m not in unresolved]
        title = _TITLES_EN.get(field, title) if key == "en" else title
        lines += [f"### {title}", "", rewritten.strip(), ""]
    for field, title in _LIST_FIELDS:
        values = brief.get(field)
        if not isinstance(values, list) or not values:
            continue
        title = _TITLES_EN.get(field, title) if key == "en" else title
        lines += [f"### {title}", ""]
        for item in values:
            rewritten, missing = renumber(str(item), numbers)
            unresolved += [m for m in missing if m not in unresolved]
            lines.append(f"- {rewritten.strip()}")
        lines.append("")

    # ── Affirmations ─────────────────────────────────────────────────────────
    figure = 1
    claims = [c for c in (brief.get("claims") or []) if isinstance(c, dict)]
    if claims:
        rows = []
        for claim in claims:
            refs = ", ".join(f"[{numbers[i]}]" for i in (claim.get("article_ids") or [])
                             if i in numbers) or "-"
            basis = claim.get("basis") or {}
            why = [f"{basis.get('n_articles', 0)} article(s)"]
            if basis.get("designs"):
                why.append(", ".join(f"{d} ({n})" for d, n in basis["designs"].items()))
            if basis.get("downgraded_single_study"):
                why.append(s["single"])
            if basis.get("capped_by_corpus"):
                why.append(s["capped"].format(d=_level_text(basis.get("from_designs"), key)))
            # La force est une VALEUR de l'échelle (française, comparée ailleurs) : on en
            # affiche le libellé dans la langue du rapport.
            rows.append([claim.get("claim", ""), _level_text(claim.get("strength", ""), key),
                         " ; ".join(why) if key == "fr" else "; ".join(why), refs])
        lines += [s["claims_title"].format(n=figure), ""]
        lines += _table(s["claims_headers"], rows)
        lines += ["", s["claims_note"], ""]
        unverified = [str(x) for c in claims for x in (c.get("unverified_ids") or [])]
        if unverified:
            lines += [s["unverified"].format(n=len(unverified), ids=", ".join(unverified)), ""]
        figure += 1

    # ── Matrice de lacunes ───────────────────────────────────────────────────
    if matrix and matrix.get("rows") and matrix.get("cols"):
        cells = {(c["row"], c["col"]): c["n"] for c in matrix["cells"]}
        headers = [f"{matrix.get('row_type', '')} \\ {matrix.get('col_type', '')}"]
        headers += [c["label"] for c in matrix["cols"]]
        rows = [[r["label"]] + [str(cells.get((r["label"], c["label"]), 0) or "-")
                                for c in matrix["cols"]]
                for r in matrix["rows"]]
        lines += [s["matrix_title"].format(n=figure, r=matrix.get("row_type"),
                                           c=matrix.get("col_type")), ""]
        lines += _table(headers, rows)
        cov = matrix.get("coverage") or {}
        lines += ["", s["matrix_note"].format(a=cov.get("with_concepts", 0),
                                              b=cov.get("relevant", 0)), ""]
        if matrix.get("rows_total", 0) > len(matrix["rows"]) or \
                matrix.get("cols_total", 0) > len(matrix["cols"]):
            lines += [s["matrix_truncated"].format(r=len(matrix["rows"]), rt=matrix["rows_total"],
                                                   c=len(matrix["cols"]), ct=matrix["cols_total"]), ""]
        figure += 1

    # ── Conclusion et références ─────────────────────────────────────────────
    if brief.get("evidence_level") or brief.get("grade_recommendation"):
        lines += [s["level_title"], "",
                  s["level"].format(v=brief_level(brief.get("evidence_level"), key) or s["not_recorded"]),
                  s["grade"].format(v=brief.get("grade_recommendation") or s["not_recorded"]),
                  ""]
    lines += [s["refs_title"], ""]
    if references:
        lines += references
    else:
        lines += [s["no_refs"]]
    lines += ["", s["refs_note"].format(n=len(references)), ""]
    if not_relevant:
        lines += [s["not_relevant"].format(n=len(not_relevant), refs=", ".join(not_relevant)), ""]
    if unresolved:
        lines += [s["unresolved"].format(ids=", ".join(str(u) for u in unresolved)), ""]

    return {"markdown": "\n".join(lines).rstrip() + "\n",
            "references": len(references),
            "references_not_relevant": len(not_relevant),
            "citations_unresolved": unresolved,
            "figures": figure - 1}


@app.get("/user-scenarios/{scenario_id}/evidence-report")
def evidence_report(scenario_id: str, download: bool = Query(False),
                    gaps_rows: str | None = Query(None),
                    gaps_cols: str | None = Query(None),
                    lang: str | None = Query(None)) -> Any:
    """The brief, its claim table, its gap matrix and a database-built reference list, as
    one markdown document.

    Reads only: it assembles what is already cached and computed, and makes no LLM call of
    its own, so asking for the report twice costs nothing and gives the same document."""
    _get_user_scenario_or_404(scenario_id)
    from fastapi.responses import PlainTextResponse

    from .digest import concept_matrix, concept_types, corpus_digest, default_axes

    threshold = _get_scenario_threshold(scenario_id)
    # Le brief LLM EN CACHE, jamais une génération. Le rapport doit pouvoir être demandé
    # deux fois sans coûter deux briefs, et une génération ici prendrait une minute et
    # dépenserait des jetons derrière un simple GET. Pas de brief en cache : on le dit.
    llm = _cached_brief(scenario_id)
    if llm is None:
        _detail = say("No Evidence Brief has been generated for this scenario. Generate it "
                      "first: the report assembles an existing brief, it does not write one.",
                      "Aucun Evidence Brief généré pour ce scénario. Générez-le "
                      "d'abord : le rapport assemble un brief existant, il n'en "
                      "produit pas.")
        if download:
            # Le navigateur suit un <a download> : renvoyer 200 avec un corps JSON
            # d'erreur lui faisait enregistrer un fichier de 166 octets PORTANT LE NOM
            # DU RAPPORT. Un refus doit être un refus.
            raise HTTPException(status_code=409, detail=_detail)
        return {"status": "no_brief", "message": _detail}
    digest = corpus_digest(scenario_id, threshold)

    # La matrice UNE fois : les types disponibles, puis la grille sur eux. Elle était
    # calculée deux fois, la première avec des axes vides pour apprendre les types, soit la
    # couverture, les types et une requête de paires vide, deux fois (audit A7-36).
    matrix = None
    try:
        types = concept_types(scenario_id, threshold)
        rows, cols = default_axes(types, gaps_rows, gaps_cols)
        if rows:
            matrix = concept_matrix(scenario_id, rows, cols, threshold, types=types)
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"evidence_report matrix {scenario_id}: {e}")

    # The screening funnel is the PRISMA route's answer, the one the diagram draws: the
    # funnel read `corpus_stats`, whose "duplicates" is a flag no runtime sets (always 0)
    # and whose "excluded" mixed the full-text exclusions in, beside a diagram of the same
    # day that said otherwise. SQL only, no LLM.
    prisma = None
    try:
        from .review import get_user_scenario_prisma
        prisma = get_user_scenario_prisma(scenario_id, threshold=None)
    except Exception as e:                                   # noqa: BLE001
        logger.info(f"evidence_report prisma {scenario_id}: {e}")

    # Les références contre le corpus ENTIER du scénario, pas contre le seul sous-ensemble
    # pertinent du jour : voir `_cited_articles`.
    by_id = _cited_articles(scenario_id, cited_ids(llm), threshold)

    name = scenario_id
    query = None
    strategy = None
    try:
        row = _get_user_scenario_or_404(scenario_id)
        name = row["name"] or scenario_id
        # The boolean the federation SENDS, every facet folded in (`_federated_queries`, no
        # model call): the methods printed the typed question as "the Boolean query".
        strategy = _federated_queries(row)
        query = strategy["general"]
    except Exception as e:                                   # noqa: BLE001
        logger.info(f"evidence_report strategy {scenario_id}: {e}")
        try:
            query = _combined_query_text(row["query"], row["sub_queries"], row["combinator"])
        except Exception:                                    # noqa: BLE001
            query = None

    # La langue du document : celle demandée, sinon celle du brief, sinon le français.
    _lang = _norm_lang(lang) or str((llm.get("_meta") or {}).get("lang") or "") or "fr"
    # Le seuil était-il choisi, et combien d'articles restent dehors faute de score.
    _prov = threshold_provenance(scenario_id)
    out = build_report(llm, digest, matrix, prisma, by_id, name, query, threshold,
                       rerank_threshold=_get_scenario_rerank_threshold(scenario_id),
                       lang=_lang, threshold_chosen=_prov["threshold_chosen"],
                       unscored=_prov["unscored"], strategy=strategy)
    if download:
        return PlainTextResponse(
            out["markdown"], media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition":
                     f'attachment; filename="evidence-report-{scenario_id}.md"'})
    return out
