"""What a scenario is supposed to contain, and whether it does.

Every output of this application had its own storage, its own freshness rule and its own
silent failure mode, and no single place said what a finished scenario holds. Thirteen
pipeline steps, a dozen panels each fetching for itself, and the only detector of a
missing output was a reviewer noticing in front of partners. That is how the evidence
report could be deleted by the tab that displays it for weeks without anything failing:
nothing was ever asked whether it was there.

So the list lives here, once, in `OUTPUTS`, and `scenario_outputs()` answers it over SQL:
present, stale, partial or missing, when it was built, and from how many papers. No model
call, nothing written, and the whole thing is two queries.

Two shapes of output, and they are measured differently:

  - an ARTEFACT is built once and stored (the corpus portrait, the narrative report, the
    clusters, the concept graph, the recommended actions, the variable spec). It is
    MISSING when nothing is stored and STALE when it was built before the corpus last
    moved. A stale artefact is still served everywhere: an output may be old, it must
    never be absent.
  - a COVERAGE is a fact cached on each article (its score, its full text, its PICO, its
    extraction, its concepts, its parameters, its place). It is never stale, it is
    PARTIAL: n of the N papers that should have it. The gap is the work left, and it is
    the number a reviewer needs before deciding to spend.

`tests/test_a_scenario_says_what_it_is_missing.py` pins the contract itself: every output
is declared with a readable name in both languages, a cost, the pipeline stage that
produces it and a way to rebuild it; every stored JSON column of `scenario_settings` is
either declared an output or listed as deliberately not one; and the pipeline's step list
covers every stage the declaration names. A new output cannot be added half wired,
because the suite fails.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any

from fastapi import Depends, HTTPException, Query
from sqlalchemy import text

from .core import (_norm_lang, app, both, engine, logger, pick, require_api_key,
                   register_job_registry, say)
from .digest import _rows, map_state, map_state_moved
from .enrichment import pico_extractable_sql
from .extraction import extraction_possible_sql
from .knowledge_graph import concepts_annotatable_sql
from . import relevance as _rel
from .relevance import rerank_scorable_sql, semantic_scorable_sql
from .variables import epi_has_value_sql
from .scenario_store import (CAP_MODEL, CAP_ONE_HEALTH, DEFAULT_SIMILARITY_THRESHOLD,
                             _get_scenario_threshold, _get_user_scenario_or_404,
                             fulltext_settled_sql, has_fulltext_chunk_sql, normalise_kind,
                             relevant_gate_sql, scenario_capabilities)

# ─────────────────────────────────────────────────────────────────────────────
# The vocabulary of the contract
# ─────────────────────────────────────────────────────────────────────────────
#: Les deux formes d'un résultat. Un ARTEFACT est construit une fois et rangé ; une
#: COUVERTURE est un fait mis en cache sur chaque article. Le premier peut être périmé,
#: la seconde ne peut qu'être partielle.
ARTEFACT, COVERAGE = "artefact", "coverage"

#: Ce que coûte de le refaire. `free` ne dépense rien (du SQL, ou des téléchargements) ;
#: `one_call` est un appel de modèle pour tout le scénario ; `one_pass` est un appel PAR
#: ARTICLE qui n'en a pas, donc la seule classe qu'il faut chiffrer avant de la lancer.
FREE, ONE_CALL, ONE_PASS = "free", "one_call", "one_pass"

#: Les états. `not_applicable` n'est pas un manque : une revue de littérature n'a pas de
#: modèle, et le dire est plus utile que de laisser une case vide. `unknown` non plus n'est
#: pas un manque : c'est la mesure qui a échoué, et la page le dit au lieu de tomber.
READY, PARTIAL, STALE, MISSING, EMPTY, NOT_APPLICABLE, UNKNOWN = (
    "ready", "partial", "stale", "missing", "empty", "not_applicable", "unknown")

#: Pourquoi un artefact n'est pas simplement « prêt ». Un CODE, et non une phrase : la
#: raison s'affiche sur une page qui a deux langues, et une phrase anglaise rendue telle
#: quelle dans l'interface française est une chaîne d'interface qui a échappé aux
#: fichiers de traduction. L'interface les traduit (`readiness.why.*`).
WHY_CORPUS_MOVED = "corpus_moved"           # le corpus a bougé après sa construction
WHY_NO_DATE = "no_date"                     # rien n'a noté quand il a été construit
WHY_DATE_UNREADABLE = "date_unreadable"     # une date qu'on ne sait pas lire
WHY_NOT_MEASURED = "not_measured"           # la lecture a échoué : on ne sait pas
WHY_MAP_MOVED = "map_moved"                 # plus d'articles ont été lus depuis sa rédaction
WHY_ANALYSIS_MOVED = "analysis_moved"       # l'analyse qu'il cite a changé depuis sa rédaction
WHY_CODES = (WHY_CORPUS_MOVED, WHY_NO_DATE, WHY_DATE_UNREADABLE, WHY_NOT_MEASURED, WHY_MAP_MOVED,
             WHY_ANALYSIS_MOVED)


def _artefact(key: str, column: str, stamp: str, stage: str, cost: str,
              name_en: str, name_fr: str, rebuild: str, tab: str,
              needs: str | None = None, map_path: str | None = None) -> dict[str, Any]:
    """`map_path` : où l'artefact range l'état de la lecture sur lequel il a été écrit
    (`digest.map_state`), quand il en range un. Le rapport et la spec en dépendent : écrits
    pendant que 300 des 2 700 articles pertinents étaient lus, ils ne sont plus ceux des
    2 700 une fois le reste lu, alors qu'aucun article n'a changé de côté."""
    return {"key": key, "shape": ARTEFACT, "column": column, "stamp": stamp,
            "stage": stage, "cost": cost, "name_en": name_en, "name_fr": name_fr,
            "rebuild": rebuild, "tab": tab, "needs": needs, "map_path": map_path}


def _coverage(key: str, expr: str, over: str, stage: str, cost: str,
              name_en: str, name_fr: str, rebuild: str, tab: str,
              needs: str | None = None, done: str | None = None,
              off=None) -> dict[str, Any]:
    """`expr` compte les articles qui PORTENT le fait ; `over` dit sur quel ensemble.

    `done` compte ceux sur qui le TRAVAIL a eu lieu, quand ce n'est pas la même chose. Les
    deux se confondent pour la plupart des couvertures : une passe PICO écrit un PICO pour
    chaque article qu'elle lit, donc porter le fait prouve le travail. Deux ne s'y plient
    pas, et c'est l'état, jamais le chiffre affiché, qui en dépend :

      - un article qui ne mesure aucun paramètre épidémiologique n'en portera jamais un,
        quoi qu'on dépense ;
      - une étude dont l'extraction a eu lieu et qui ne nomme aucun lieu n'en nommera pas
        davantage à la relire.

    Sans cette distinction, les deux lignes restaient « partielles » pour toujours, avec un
    coût par article affiché en face : sur les quatre revues des partenaires, « 221 sur
    819 » pour des paramètres extraits de 221 articles candidats sur 221. Un panneau de
    complétude qui réclame un travail déjà fait apprend à ne plus le lire, et c'est
    exactement la panne qu'il existe pour empêcher."""
    return {"key": key, "shape": COVERAGE, "expr": expr, "over": over, "done": done,
            "stage": stage, "cost": cost, "name_en": name_en, "name_fr": name_fr,
            "rebuild": rebuild, "tab": tab, "needs": needs, "off": off}


#: Les deux dénominateurs d'une couverture. `corpus` = tout ce que la recherche a ramené
#: (le score se mesure là, sinon la mesure serait circulaire : c'est lui qui fait la
#: pertinence) ; `relevant` = le sous-ensemble pertinent, pour tout le reste.
OF_CORPUS, OF_RELEVANT = "corpus", "relevant"

#: Le suffixe de la colonne qui compte le TRAVAIL d'une couverture, à côté de celle qui
#: compte le fait. Une constante, parce que la requête l'écrit et la lecture le lit.
_DONE_SUFFIX = "__done"

#: Depuis quand le spec actif est celui de ce corpus : la plus récente de sa date
#: d'écriture (ou de validation) et du dernier constat que son évidence n'a pas bougé
#: (`variables._confirm_spec_is_current`). Deux colonnes, parce que la première est aussi
#: une date de provenance, affichée « validé par un relecteur humain le » : la réécrire à
#: chaque réutilisation datait une validation que personne n'avait faite (revue de WP-08).
#: GREATEST ignore un NULL.
SPEC_CURRENT_AT = "GREATEST(variables_generated_at, variables_confirmed_at)"

#: La projection SEIR est une fonction du spec : celle qui était à jour de CE spec
#: (calculée après son écriture, la règle de `seir._seir_cache_read`) est confirmée avec
#: lui, sans être recalculée pour les mêmes courbes. Une projection plus vieille que le
#: spec ne l'est pas. Lu ici, jamais écrit dans la date de la projection.
SEIR_CURRENT_AT = ("GREATEST(seir_projection_generated_at, CASE WHEN seir_projection_generated_at"
                   " >= COALESCE(variables_generated_at, seir_projection_generated_at)"
                   " THEN variables_confirmed_at END)")

#: LA LISTE. Chaque ligne est un résultat qu'un scénario devrait porter, avec ce qui le
#: produit, ce qu'il coûte à refaire et où il se lit.
OUTPUTS: tuple[dict[str, Any], ...] = (
    # ── Ce qui est construit une fois et rangé ──────────────────────────────
    _artefact("brief_portrait", "evidence_brief_json", "evidence_brief_at",
              "evidence", FREE,
              "Corpus portrait", "Portrait du corpus",
              "POST /user-scenarios/{id}/outputs/rebuild", "evidence"),
    _artefact("brief_report", "evidence_brief_llm_json", "brief_generated_at",
              "evidence", ONE_CALL,
              "Evidence report", "Rapport de preuves",
              "POST /scenarios/{id}/evidence-brief/generate", "evidence",
              map_path="evidence_brief_llm_json -> '_map_state'"),
    # Le calcul (embeddings en cache, UMAP, HDBSCAN) ne dépense rien, mais les RÉSUMÉS
    # de clusters sont un appel par groupe, soit une douzaine : ce n'est pas gratuit, et
    # l'annoncer gratuit est précisément le genre de bouton qui dépense sans prévenir.
    _artefact("clustering", "clustering_json", "clustering_generated_at",
              "clustering", ONE_CALL,
              "Themes and clusters", "Thèmes et clusters",
              "POST /user-scenarios/{id}/outputs/rebuild", "viz"),
    _artefact("knowledge_graph", "knowledge_graph_json", "kg_generated_at",
              "knowledge_graph", FREE,
              "Similarity graph", "Graphe de similarité",
              "POST /user-scenarios/{id}/outputs/rebuild", "viz"),
    # The map is a count of the concepts stored on each article: free to recount, dropped
    # when the corpus moves and recomputed on read (FREE_CACHE_RESET). What it costs, one
    # annotation per article, is the `concepts` coverage below, with its own endpoint.
    _artefact("concept_graph", "concept_graph_json", "concept_graph_generated_at",
              "knowledge_graph", FREE,
              "Concept map", "Carte des concepts",
              "POST /user-scenarios/{id}/outputs/rebuild", "viz"),
    # The predictive half, like the spec below: a literature review's pipeline skips them, and
    # a switch to predictive starts them (`scenarios.start_predictive_steps`).
    _artefact("actions", "recommended_actions_json", "actions_generated_at",
              "actions", ONE_CALL,
              "Recommended actions", "Actions recommandées",
              "POST /user-scenarios/{id}/outputs/rebuild", "review",
              needs=CAP_MODEL),
    _artefact("variables", "variables_json", SPEC_CURRENT_AT,
              "variables", ONE_CALL,
              "Variables and model spec", "Variables et spec du modèle",
              "POST /scenarios/{id}/variables/generate", "variables",
              needs=CAP_MODEL, map_path="variables_json -> '_meta' -> 'map_state'"),
    # Produit à la demande dans son onglet, et non par le pipeline : d'où `on_demand`.
    _artefact("seir", "seir_projection_json", SEIR_CURRENT_AT,
              "on_demand", FREE,
              "SEIR projection", "Projection SEIR",
              "POST /scenarios/{id}/seir/projection", "variables",
              needs=CAP_MODEL),

    # ── Ce qui est mis en cache article par article ─────────────────────────
    # Le bouton de la ligne note ce qui MANQUE (`missing_only`), ce que son étiquette FREE
    # décrit : le rescore complet oublie les passages enregistrés et renvoie au plongement
    # tout ce qui n'était pas vectorisé, ce qui n'est ni gratuit ni ce que demande une
    # ligne « scores manquants » (audit A3-04).
    # `done` : ce que le scoring PEUT noter. Une notice sans assez de texte pour un chunk
    # n'aura jamais de score, et la ligne ne pouvait pas être prête sur un vrai corpus
    # (audit A3-15) ; `n` reste le fait, les articles notés.
    _coverage("scores", "ars.similarity_score IS NOT NULL", OF_CORPUS,
              "semantic_scoring", FREE,
              "Relevance scores", "Scores de pertinence",
              "POST /scenarios/{id}/rerank?missing_only=true", "review",
              done=f"ars.similarity_score IS NOT NULL OR NOT ({semantic_scorable_sql('d')})"),
    # Le cross-encoder est de COHERE, et Cohere facture la requête et ses documents, par
    # lots d'une centaine d'articles : combler 9 772 scores manquants sur les quatre revues
    # des partenaires, c'est une centaine d'appels facturés, pas rien. L'annoncer gratuit
    # est exactement ce que le commentaire du clustering ci-dessus condamne, « le genre de
    # bouton qui dépense sans prévenir », et c'est la même erreur que le clustering portait
    # avant #394. ONE_PASS parce que le coût suit le nombre d'articles : il les lit tous.
    #
    # Et de ces 9 772, 9 301 ne peuvent PAS être notés : un cross-encoder compare une
    # requête à un TEXTE, et ces notices n'ont pas de résumé (ou moins de 30 caractères),
    # d'où la sélection du balayage. `GET /rerank/status` le disait déjà, et pas le
    # panneau : « scorable 106 011, missing 357, unscorable 6 171 » sur la revue COVID.
    # Il reste 471 scores à poser sur les quatre revues, soit cinq lots, et non une
    # centaine. La règle recopie celle du balayage, parce que c'est son travail à lui qui
    # est possible ou non.
    # ÉTEINT depuis la mesure (cf. CROSS_ENCODER_ENABLED, api/relevance.py) : aucun
    # passage ne viendra plus combler ces scores, donc la ligne ne demande rien et ne
    # coûte rien. `off` est lu à CHAQUE lecture, et non figé à l'import : rallumer
    # l'interrupteur rend la ligne à son sens entier, `done` compris.
    _coverage("rerank", "ars.rerank_score IS NOT NULL", OF_CORPUS,
              "cross_encoder", ONE_PASS,
              "Cross-encoder scores", "Scores du cross-encoder",
              "POST /scenarios/{id}/rerank?missing_only=true", "review",
              done=f"ars.rerank_score IS NOT NULL OR NOT ({rerank_scorable_sql('d')})",
              off=lambda: not _rel.CROSS_ENCODER_ENABLED),
    # Le texte DÉTENU (un morceau de texte intégral en base), et non le drapeau d'un lien
    # Unpaywall ; et le travail, c'est l'essai : un article que l'étape a déjà cherché
    # (`fulltext_checked_at`, WP-10) sans trouver de texte en accès ouvert ne le trouvera
    # pas en le redemandant demain (audit A3-16). « Fait » est l'issue DÉFINITIVE que
    # l'extraction attend pour lire l'article une fois (`fulltext_settled_sql`) : un article
    # tombé une fois en erreur n'est pas encore tranché, le panneau et l'extraction le disent
    # ensemble.
    _coverage("fulltext", has_fulltext_chunk_sql("d"), OF_RELEVANT,
              "fulltext", FREE,
              "Full texts", "Textes intégraux",
              "POST /fulltext/fetch", "enrichment",
              done=fulltext_settled_sql("d")),
    # Les trois passes payantes qui LISENT un article. Chacune a sa règle pour « il n'y a
    # rien à lire » et son plafond d'essais, et chacune les écrit là où vit son worker : le
    # panneau les LIT (`done`) au lieu d'en tenir une quatrième copie. Sans cela il réclamait
    # pour toujours, à un appel de modèle par article, un PICO sur une notice de 40
    # caractères de résumé (pertinente à partir de 30, extractible à partir de 50) et une
    # extraction sur un article que trois tentatives avaient déjà abandonné. `n` reste le
    # FAIT : ce que le scénario porte, sans rien arrondir.
    _coverage("pico", "jsonb_typeof(d.pico_json) = 'object'", OF_RELEVANT,
              "pico", ONE_PASS,
              "PICO of each paper", "PICO de chaque article",
              "POST /pico/extract", "evidence",
              done=f"jsonb_typeof(d.pico_json) = 'object' OR NOT ({pico_extractable_sql('d')})"),
    _coverage("extraction", "jsonb_typeof(d.extraction_json) = 'object'", OF_RELEVANT,
              "extraction", ONE_PASS,
              "Extraction of each paper", "Extraction de chaque article",
              "POST /user-scenarios/{id}/extraction/run", "evidence",
              # The One Health template's: a generic review (scenario_store, PROFILES) has none
              # to make, and is never told it is missing.
              needs=CAP_ONE_HEALTH,
              done=f"jsonb_typeof(d.extraction_json) = 'object'"
                   f" OR NOT ({extraction_possible_sql('d')})"),
    _coverage("concepts", "jsonb_typeof(d.concepts_json->'concepts') = 'array'",
              OF_RELEVANT, "knowledge_graph", ONE_PASS,
              "Concepts of each paper", "Concepts de chaque article",
              "POST /user-scenarios/{id}/concept-graph/annotate", "viz",
              done=f"jsonb_typeof(d.concepts_json->'concepts') = 'array'"
                   f" OR NOT ({concepts_annotatable_sql('d')})"),
    # `n` reste le RENDEMENT : combien d'articles rapportent un paramètre (221 sur 819 sur
    # la revue persistance). L'état vient de `epi_params_at`, que la passe tamponne sur
    # CHAQUE article pertinent qu'elle a examiné, celui qui ne mesure rien compris : sans
    # cela, 598 articles qui n'ont aucun terme de mesure dans leur texte restaient un
    # manque à combler, à un appel de modèle par article, pour toujours.
    _coverage("epi_params", epi_has_value_sql("d"), OF_RELEVANT,
              "extraction", ONE_PASS,
              "Epidemiological parameters", "Paramètres épidémiologiques",
              "POST /scenarios/{id}/epidemic-parameters/extract", "evidence",
              done="d.epi_params_at IS NOT NULL"),
    # LE LIEU TEL QUE LE PANNEAU GÉOGRAPHIE LE LIT, c'est-à-dire celui que l'extraction a
    # noté (`extraction_json.ref.location`), résolu ensuite en pays et en région NUTS.
    # Cette ligne mesurait `literature_document.country`, une colonne de métadonnées dont
    # le résolveur ne se sert que comme indice : elle annonçait « 0 sur 881 » sur les
    # quatre revues des partenaires pendant que la carte en plaçait 630 sur 879. Un
    # panneau de complétude qui déclare absent ce qui est là envoie dépenser 881 appels de
    # modèle pour remplir une colonne que personne ne lit, et c'est exactement la panne
    # qu'il existe pour empêcher. Mesurer ce que l'écran affiche, toujours.
    #
    # Le travail, ici, c'est l'extraction : une étude lue qui ne nomme aucun lieu n'en
    # nommera pas plus à la relire. L'état suit donc l'extraction, et `n` reste ce que la
    # carte place. Sans cela la ligne annonçait 189 lieux manquants sur une revue dont les
    # 819 extractions sont faites, au prix d'une passe par article.
    _coverage("place", "COALESCE(TRIM(d.extraction_json->'ref'->>'location'), '') <> ''",
              OF_RELEVANT, "extraction", ONE_PASS,
              "Place of each study", "Lieu de chaque étude",
              "POST /user-scenarios/{id}/extraction/run", "evidence",
              needs=CAP_ONE_HEALTH,
              done="jsonb_typeof(d.extraction_json) = 'object'"),
)

OUTPUT_KEYS = tuple(o["key"] for o in OUTPUTS)

#: Les colonnes JSON de `scenario_settings` qui ne sont PAS un résultat, avec la raison.
#: Une colonne absente des deux listes fait échouer la suite : c'est le mécanisme qui
#: empêche d'ajouter un résultat sans le déclarer, et donc sans que personne ne puisse
#: voir qu'il manque.
NOT_AN_OUTPUT = {
    "codebook_json": "an input: the vocabulary the review asks for",
    "variables_proposal_json": "a draft of the spec, not the spec",
    "variables_i18n": "a translation cache of an output declared above",
    "seir_observed_json": "data a reviewer uploads, not something we produce",
    "extraction_request": "the state of an extraction someone asked for, carried to its end; "
                          "its result is the extraction declared above",
    "concept_request": "the state of a concept annotation someone asked for, carried to its end; "
                       "its result is the concepts declared above",
    "study_card_request": "the state of a study card pass someone asked for, carried to its end; "
                          "its result is each article's card, in its PICO",
    "analysis_json": "an input: the settings a reviewer chose for the pooled estimates, read by "
                     "the panel, the brief, the report and the exports alike",
    "rob_request": "the state of a risk-of-bias pass someone asked for, carried to its end; its "
                   "result is the appraisal of each study, in the risk_of_bias table",
}


# ─────────────────────────────────────────────────────────────────────────────
# Reading the state
# ─────────────────────────────────────────────────────────────────────────────
def _naive(t: Any) -> datetime | None:
    """Une date comparable, ou None si ce n'en est pas une.

    Deux colonnes de la même base peuvent être l'une avec fuseau et l'autre sans, et
    Python refuse alors de les comparer. Les dix dates que ce module rapproche ont été
    posées par autant de migrations sur quatre ans, et c'est arrivé : en production
    `article_scenarios.assigned_at` est en TIMESTAMPTZ (la colonne y préexistait, et
    `ADD COLUMN IF NOT EXISTS` ne l'a pas convertie) alors que
    `scenario_settings.similarity_threshold_set_at` est naïve. Le `max()` des deux levait
    TypeError, donc HTTP 500, sur tout scénario dont le seuil avait été réglé, et sur
    ceux-là seulement : les deux seuls scénarios qui répondaient étaient ceux dont le
    seuil n'avait jamais été touché. Le panneau qui doit dire ce qui manque ne peut pas
    tomber parce que deux dates ne s'accordent pas."""
    if not isinstance(t, datetime):
        return None
    return t.replace(tzinfo=None) if t.tzinfo is not None else t


def _counts(conn, scenario_id: str, thr: float) -> dict[str, int]:
    """Un seul passage pour toutes les couvertures, sur les deux dénominateurs."""
    gate = relevant_gate_sql("d", "ars", ":thr")
    cov = []
    for o in OUTPUTS:
        if o["shape"] != COVERAGE:
            continue
        scope = gate if o["over"] == OF_RELEVANT else "TRUE"
        cov.append(f"COUNT(*) FILTER (WHERE ({scope}) AND ({o['expr']})) AS {o['key']}")
        # Le travail accompli, quand il ne se lit pas sur le fait lui-même. Un prédicat de
        # colonne, dans la MÊME passe : le panneau est lu devant des partenaires, et une
        # requête de plus par ligne le ferait attendre.
        if o["done"]:
            cov.append(f"COUNT(*) FILTER (WHERE ({scope}) AND ({o['done']}))"
                       f" AS {o['key']}{_DONE_SUFFIX}")
    sql = f"""
        SELECT COUNT(*) AS n_corpus,
               COUNT(*) FILTER (WHERE {gate}) AS n_relevant,
               MAX(ars.assigned_at) AS last_arrival,
               MAX(ars.screened_at) AS last_decision,
               {', '.join(cov)}
        FROM literature_document d
        JOIN article_scenarios ars ON ars.document_id = d.id
        WHERE ars.scenario_id = :sid AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
    """
    rows = _rows(conn, sql, scenario_id, thr)
    return dict(rows[0]) if rows else {}


def _settings(conn, scenario_id: str) -> dict[str, Any]:
    """La présence et la date de chaque artefact, sans rapatrier un seul octet de leur
    contenu : certains pèsent des centaines de kilooctets."""
    cols = []
    for o in OUTPUTS:
        if o["shape"] != ARTEFACT:
            continue
        cols.append(f"jsonb_typeof({o['column']}) = 'object' AS has_{o['key']}")
        cols.append(f"{o['stamp']} AS at_{o['key']}")
        if o.get("map_path"):
            cols.append(f"{o['map_path']} AS map_{o['key']}")
    rows = _rows(conn, f"""
        SELECT {', '.join(cols)}, similarity_threshold_set_at, corpus_moved_at,
               evidence_brief_llm_json ->> '_analysis_moved' = 'true' AS analysis_moved_brief_report
        FROM scenario_settings WHERE scenario_id = :sid
    """, scenario_id, 0.0)
    return dict(rows[0]) if rows else {}


def _state_of(o: dict[str, Any], settings: dict[str, Any], counts: dict[str, int],
              touched, caps: frozenset, unread: set[str] | None = None,
              map_now: dict[str, int] | None = None) -> dict[str, Any]:
    """L'état d'UN résultat. PUR (les deux lectures sont déjà faites).

    `unread` nomme les formes dont la lecture a échoué : leurs lignes valent `unknown`,
    jamais « manquant ». Un panneau qui annonce un résultat absent parce qu'il n'a pas su
    le mesurer envoie refaire un travail déjà fait, ce qui est pire que de se taire."""
    out: dict[str, Any] = {k: o[k] for k in ("key", "shape", "stage", "cost", "tab")}
    out["needs"] = o["needs"]
    if o["needs"] and o["needs"] not in caps:
        return {**out, "state": NOT_APPLICABLE, "n": None, "of": None, "n_done": None,
                "generated_at": None, "why": None, "rebuild": None}
    # Un interrupteur ÉTEINT : la ligne ne s'applique pas, elle n'est pas « manquante ».
    # Un panneau qui réclame un travail qu'aucun passage ne fera plus apprend à ne plus
    # être lu. Interrogé ici, à la lecture, et non figé à l'import du module.
    if o.get("off") and o["off"]():
        return {**out, "state": NOT_APPLICABLE, "n": None, "of": None, "n_done": None,
                "generated_at": None, "why": None, "rebuild": None}
    out["rebuild"] = o["rebuild"]
    if unread and o["shape"] in unread:
        return {**out, "state": UNKNOWN, "n": None, "of": None, "n_done": None,
                "generated_at": None, "why": WHY_NOT_MEASURED}

    if o["shape"] == ARTEFACT:
        at = settings.get(f"at_{o['key']}")
        when = _naive(at)
        has = bool(settings.get(f"has_{o['key']}"))
        state, because = READY, None
        if not has:
            state = MISSING
        elif when and touched and when < touched:
            state, because = STALE, WHY_CORPUS_MOVED
        elif not when:
            state, because = STALE, (WHY_DATE_UNREADABLE if at else WHY_NO_DATE)
        elif o.get("map_path") and map_state_moved(settings.get(f"map_{o['key']}"), map_now):
            state, because = STALE, WHY_MAP_MOVED
        elif settings.get(f"analysis_moved_{o['key']}"):
            state, because = STALE, WHY_ANALYSIS_MOVED
        return {**out, "state": state, "n": None, "of": None, "n_done": None,
                "generated_at": when.isoformat() if when else None, "why": because}

    n = int(counts.get(o["key"]) or 0)
    of = int(counts.get("n_relevant" if o["over"] == OF_RELEVANT else "n_corpus") or 0)
    # Le chiffre affiché reste le fait ; l'ÉTAT suit le travail. Les deux se confondent
    # partout sauf là où un article ne peut pas porter le fait (il ne mesure aucun
    # paramètre, il ne nomme aucun lieu) : le dire autrement réclamait une passe par
    # article pour un travail déjà fait.
    done = int(counts.get(f"{o['key']}{_DONE_SUFFIX}") or 0) if o["done"] else n
    state = EMPTY if of == 0 else READY if done >= of else MISSING if done == 0 else PARTIAL
    return {**out, "state": state, "n": n, "of": of, "over": o["over"], "n_done": done,
            "generated_at": None, "why": None}


def human_work(scenario_id: str, thr: float, one_health: bool) -> dict[str, Any]:
    """What only a person can do, beside what the machine produced: the pairs of the double blind
    left to arbitrate, and the observations of the relevant articles a reviewer accepted,
    corrected or rejected over all of them. A decision left on an observation the last extraction
    no longer holds is not one of them, so `checked` never passes `observations`. Outside a One
    Health review there are no observations: both are 0."""
    from .double_blind import OPEN_PAIR_SQL                  # lazy: loaded after this module
    from .extraction_review import observation_keys
    with engine.connect() as conn:
        conflicts = int(conn.execute(text(f"SELECT COUNT(*) FROM article_scenarios ars "
                                          f"WHERE ars.scenario_id = :sid AND {OPEN_PAIR_SQL}"),
                                     {"sid": scenario_id}).scalar() or 0)
        if not one_health:
            return {"open_conflicts": conflicts, "observations": 0, "checked": 0}
        gate = relevant_gate_sql("d", "ars", ":thr")
        params = {"sid": scenario_id, "thr": thr}
        total = int(conn.execute(text(f"""
            SELECT COALESCE(SUM(jsonb_array_length(CASE WHEN jsonb_typeof(d.extraction_json->'observations') = 'array'
                                                        THEN d.extraction_json->'observations' ELSE '[]' END)), 0)
            FROM literature_document d JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND {gate}"""), params).scalar() or 0)
        # Only the articles somebody reviewed are read: none on most reviews, a few on the others.
        rows = conn.execute(text(f"""
            SELECT d.extraction_json->'observations' AS obs, r.keys
            FROM (SELECT document_id, array_agg(DISTINCT obs_key) AS keys FROM extraction_review
                  WHERE scenario_id = :sid GROUP BY document_id) r
            JOIN literature_document d ON d.id = r.document_id
            JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
            WHERE {gate} AND jsonb_typeof(d.extraction_json->'observations') = 'array'"""), params).mappings().all()
    checked = sum(len(set(observation_keys([o for o in r["obs"] if isinstance(o, dict)])) & set(r["keys"]))
                  for r in rows)
    return {"open_conflicts": conflicts, "observations": total, "checked": checked}


def scenario_outputs(scenario_id: str, lang: str = "en",
                     threshold: float | None = None) -> dict[str, Any]:
    """Every output this scenario should hold, and whether it does.

    Read only: two SQL queries, no model call, nothing written. The point is that a
    missing output becomes a fact on a screen instead of a surprise in a meeting."""
    row = _get_user_scenario_or_404(scenario_id)
    kind = normalise_kind(row.get("kind") if isinstance(row, dict) else None)
    caps = frozenset(scenario_capabilities(kind, row.get("extraction_profile") if isinstance(row, dict) else None))
    english = _norm_lang(lang).startswith("en")

    # Chaque lecture peut échouer sans emporter les autres : un panneau de complétude qui
    # tombe est précisément le silence qu'il doit supprimer. D'où UNE CONNEXION PAR
    # LECTURE : les deux partageaient la même, donc la première qui échouait laissait sa
    # transaction en erreur et la seconde ne pouvait plus rien lire (« current transaction
    # is aborted »). La garantie était écrite ici et le code la défaisait : une colonne
    # manquante côté couverture rendait aussi tous les artefacts « non mesurés ».
    counts: dict[str, Any] = {}
    settings: dict[str, Any] = {}
    errors: dict[str, str] = {}
    unread: set[str] = set()

    if threshold is not None:
        thr = float(threshold)
    else:
        try:
            thr = _get_scenario_threshold(scenario_id)
        except Exception as e:                               # noqa: BLE001
            logger.warning(f"scenario_outputs threshold {scenario_id}: {e}")
            errors["threshold"] = str(e)[:300]
            thr = DEFAULT_SIMILARITY_THRESHOLD

    for shape, name, read in ((COVERAGE, "coverage", _counts),
                              (ARTEFACT, "artefact", _settings)):
        with engine.connect() as conn:
            try:
                got = read(conn, scenario_id, thr) if read is _counts else read(conn, scenario_id)
            except Exception as e:                           # noqa: BLE001
                logger.warning(f"scenario_outputs {name} {scenario_id}: {e}")
                errors[name] = str(e)[:300]
                unread.add(shape)
            else:
                if shape == COVERAGE:
                    counts = got
                else:
                    settings = got

    # Ce qui périme un artefact : le sous-ensemble pertinent a BOUGÉ (`corpus_moved_at`,
    # posé par chacun des chemins qui déplacent la porte, une décision qui change un
    # article de côté comprise) ou le seuil a été réglé. Le dernier lien arrivé et la
    # dernière décision en faisaient partie : un article hors de la porte, ou une décision
    # réenregistrée telle quelle, datait « périmé » chaque résultat payé (audit A3-18).
    # A threshold that moves the subset dates it too (`update_scenario_settings`): its own date
    # speaks only for a row no move was ever dated on, or keeping the starting threshold would
    # call every paid result out of date.
    touched = (_naive(settings.get("corpus_moved_at"))
               or _naive(settings.get("similarity_threshold_set_at")))
    # The reviewer's own tasks, never an output: unread, they are said unknown (None) and cost the
    # outputs nothing.
    human = None
    try:
        human = human_work(scenario_id, thr, CAP_ONE_HEALTH in caps)
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"scenario_outputs human {scenario_id}: {e}")
    # L'état de la lecture, une requête de plus, seulement quand un artefact en a rangé un.
    map_now = None
    if any(o.get("map_path") and settings.get(f"map_{o['key']}") for o in OUTPUTS):
        map_now = map_state(scenario_id, thr)
    rows = []
    for o in OUTPUTS:
        state = _state_of(o, settings, counts, touched, caps, unread, map_now)
        # The report keeps the print of the studies it was written over: a corpus that "moved"
        # without a study entering or leaving (a score written, a threshold set) left it
        # exactly as current as it was. Read only when the dates say otherwise.
        if o["key"] == "brief_report" and state["why"] == WHY_CORPUS_MOVED:
            from .evidence import report_studies_unchanged  # lazy: evidence is loaded after this module
            if report_studies_unchanged(scenario_id):
                state = _state_of(o, settings, counts, None, caps, unread, map_now)
        state["name"] = o["name_en"] if english else o["name_fr"]
        rows.append(state)

    tally = {s: sum(1 for r in rows if r["state"] == s)
             for s in (READY, PARTIAL, STALE, MISSING, EMPTY, NOT_APPLICABLE, UNKNOWN)}
    # « À faire » ne compte que ce qu'une action changerait : un résultat sans objet
    # (corpus vide) ou hors de la nature du scénario n'est pas un manque.
    todo = [r["key"] for r in rows if r["state"] in (PARTIAL, STALE, MISSING)]
    return {"scenario_id": scenario_id, "kind": kind,
            "n_corpus": int(counts.get("n_corpus") or 0),
            "n_relevant": int(counts.get("n_relevant") or 0),
            "corpus_touched_at": touched.isoformat() if touched else None,
            "outputs": rows, "tally": tally, "todo": todo, "human": human,
            # `complete` ne peut pas être vrai quand une mesure a échoué : on ne sait pas.
            "complete": not todo and not errors,
            "errors": errors,
            # Ce qu'une mise à jour coûterait, par classe : un relecteur décide avec ça.
            "cost_of_todo": {c: sum(1 for r in rows if r["key"] in todo and r["cost"] == c)
                             for c in (FREE, ONE_CALL, ONE_PASS)}}


@app.get("/user-scenarios/{scenario_id}/outputs")
def get_scenario_outputs(scenario_id: str, lang: str = Query("en", max_length=8),
                         threshold: float | None = Query(None, ge=0.0, le=1.0)) -> dict[str, Any]:
    """What this scenario should contain, and what it actually holds.

    One list, two SQL queries, no model call, nothing written. Each output says whether it
    is ready, partial, stale, missing, without object or outside this scenario's nature,
    when it was built, out of how many papers, what it costs to rebuild and where it is
    read. `todo` is the subset an action would change.

    A read that fails costs its own rows, not the answer: they come back `unknown`, the
    reason lands in `errors`, and `complete` is then false. A panel built to end a silence
    must not be able to become one."""
    return scenario_outputs(scenario_id, lang=lang, threshold=threshold)


# ─────────────────────────────────────────────────────────────────────────────
# Rebuilding what is missing, and only that
# ─────────────────────────────────────────────────────────────────────────────
# Reading the list was half the answer. The other half is being able to act on it: a
# reviewer who sees "Themes and clusters: missing" had exactly one button, "recompute
# everything", which re-searches ten databases for a corpus of eighty thousand papers
# before touching the clustering. Nobody presses that in front of partners, so the
# visualisations stayed missing and looked like a product that does not work.
#
# This rebuilds the artefacts the contract reports as missing or stale, one by one, and
# NEVER re-searches. Two rules keep it honest:
#
#   - it spends only what it was authorised to spend. `spend=free` is the default and
#     refuses anything with a model call, naming what it refused and what it costs. The
#     ladder is cumulative: `one_call` also allows the free ones, `one_pass` allows all.
#   - it is the same code the pipeline runs. Each artefact is rebuilt by the function the
#     pipeline step calls, so a figure rebuilt here cannot differ from the same figure
#     rebuilt by a full run.
#
# Coverages (the PICO, the extraction, the places) are deliberately NOT rebuilt here:
# each has its own endpoint, its own progress and its own invoice, and the strip links to
# them. An "update everything" that quietly starts eighty thousand model calls is the
# opposite of what this panel is for.
_SPEND_LADDER = {FREE: (FREE,), ONE_CALL: (FREE, ONE_CALL), ONE_PASS: (FREE, ONE_CALL, ONE_PASS)}

#: L'état du dernier rebuild par scénario, en mémoire : le panneau interroge, comme pour
#: le pipeline. Rien n'est persisté, parce que l'état DURABLE est le résultat lui-même,
#: que `GET /outputs` lit en base.
_REBUILD_JOBS: dict[str, dict[str, Any]] = {}
register_job_registry("outputs", _REBUILD_JOBS)


def _rebuild_steps(scenario_id: str, lang: str) -> dict[str, Any]:
    """Pour chaque artefact, la fonction qui le refait, fermée sur son scénario et sa
    langue. Importées tard : ce module est chargé avant la plupart d'entre elles, et
    fermées sur leurs arguments plutôt que sur un état partagé, parce que deux rebuilds
    de deux scénarios tournent dans deux fils."""
    def _portrait() -> None:
        from .evidence import _build_evidence_brief, store_evidence_brief
        store_evidence_brief(scenario_id, _build_evidence_brief(scenario_id))

    def _report() -> None:
        from .evidence import _generate_evidence_brief_llm
        _generate_evidence_brief_llm(scenario_id, lang=lang)

    def _clustering() -> None:
        from .clustering import _run_clustering_background
        _run_clustering_background(scenario_id, lang)

    def _kg() -> None:
        from .knowledge_graph import _precompute_user_kg
        _precompute_user_kg(scenario_id)

    def _concepts() -> None:
        # The recount only: the annotation each article lacks is the `concepts` coverage,
        # paid on its own endpoint, never by rebuilding a free map.
        from .knowledge_graph import _precompute_concept_graph
        _precompute_concept_graph(scenario_id, extract=False)

    def _actions() -> None:
        from .actions import _generate_recommended_actions
        _generate_recommended_actions(scenario_id, lang=lang)

    def _variables() -> None:
        from .variables import _generate_variables_from_pico
        _generate_variables_from_pico(scenario_id, lang=lang)

    def _seir() -> None:
        from .seir import _precompute_seir_projection
        _precompute_seir_projection(scenario_id)

    return {"brief_portrait": _portrait, "brief_report": _report, "clustering": _clustering,
            "knowledge_graph": _kg, "concept_graph": _concepts, "actions": _actions,
            "variables": _variables, "seir": _seir}


#: Les clés que ce bouton sait refaire. Une couverture n'y est pas : elle a son endpoint,
#: sa progression et sa facture, et le panneau y renvoie.
REBUILDABLE = tuple(_rebuild_steps("", "en").keys())

#: Un seul rebuild à la fois par scénario, et jamais pendant un pipeline complet : les
#: deux écrivent les mêmes colonnes.
_REBUILD_LOCK = threading.Lock()

#: Au-delà de quoi un travail « en cours » est tenu pour mort. Un verrou en mémoire qui
#: ne se relâche jamais interdirait de refaire ce scénario jusqu'au prochain redémarrage,
#: et c'est le genre de blocage qu'on ne découvre que devant quelqu'un.
_REBUILD_STALE_S = 3600.0


def _rebuild_in_flight(scenario_id: str) -> dict[str, Any] | None:
    """Le travail VRAIMENT en cours, ou None. Un fil peut mourir sans écrire sa fin."""
    job = _REBUILD_JOBS.get(scenario_id)
    if not job or job.get("status") != "running":
        return None
    if time.monotonic() - float(job.get("started_at") or 0) > _REBUILD_STALE_S:
        job["status"] = "abandoned"
        return None
    return job


def _run_rebuild(scenario_id: str, keys: list[str], lang: str) -> None:
    """Refait les artefacts demandés, dans l'ordre de la déclaration. Ne lève jamais : un
    artefact qui échoue est rangé en erreur avec sa raison, et les suivants passent."""
    steps = _rebuild_steps(scenario_id, lang)
    job = _REBUILD_JOBS[scenario_id]
    try:
        for key in keys:
            job["current"] = key
            job["steps"][key] = {"status": "running"}
            try:
                steps[key]()
                job["steps"][key] = {"status": "done"}
            except Exception as e:                           # noqa: BLE001
                logger.warning(f"rebuild {key} {scenario_id}: {e}")
                # Both languages kept: this thread has no request, and the status route
                # serves the reason in the language of the screen that polls it.
                job["steps"][key] = {"status": "error", "error": str(e)[:300],
                                     "error_i18n": both(e, 300)}
    finally:
        # TOUJOURS : un travail qui reste « en cours » après la mort de son fil interdit
        # de refaire ce scénario, et rien ne dirait pourquoi.
        job["current"] = None
        job["status"] = "done"


@app.post("/user-scenarios/{scenario_id}/outputs/rebuild")
def rebuild_scenario_outputs(scenario_id: str, lang: str = Query("en", max_length=8),
                             spend: str = Query(FREE, pattern="^(free|one_call|one_pass)$"),
                             keys: str | None = Query(None, max_length=300),
                             _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Rebuild the outputs this scenario is missing, and nothing else.

    No search, ever: this touches the artefacts computed FROM the corpus, never the corpus
    itself. `spend` is the authorisation, and it is the point of the endpoint: `free` (the
    default) refuses anything that calls a model and says what it refused and what that
    would cost, `one_call` allows the per-scenario calls, `one_pass` allows the ones that
    read every paper. `keys` names outputs explicitly; without it, everything the contract
    reports as missing or stale is rebuilt.

    Returns at once with what it started; `GET .../outputs/rebuild/status` follows it, and
    `GET .../outputs` says, from the database, what is actually there now."""
    _get_user_scenario_or_404(scenario_id)
    state = scenario_outputs(scenario_id, lang=lang)
    by_key = {r["key"]: r for r in state["outputs"]}
    allowed = _SPEND_LADDER[spend]

    asked = [k.strip() for k in keys.split(",") if k.strip()] if keys else list(state["todo"])
    unknown = [k for k in asked if k not in OUTPUT_KEYS]
    if unknown:
        raise HTTPException(status_code=422, detail=say(f"Unknown outputs: {unknown}", f"Résultats inconnus : {unknown}"))

    # Ce qui ne se refait PAS d'ici, chacun avec sa raison : la réponse le dit plutôt que
    # de laisser croire qu'un bouton a tout couvert.
    refused: list[dict[str, Any]] = []
    run: list[str] = []
    for key in asked:
        row, declared = by_key.get(key) or {}, next(o for o in OUTPUTS if o["key"] == key)
        if key not in REBUILDABLE:
            refused.append({"key": key, "why": "has its own endpoint",
                            "rebuild": row.get("rebuild"), "cost": declared["cost"]})
        elif row.get("state") == NOT_APPLICABLE:
            refused.append({"key": key, "why": "not for this scenario", "cost": declared["cost"]})
        elif declared["cost"] not in allowed:
            refused.append({"key": key, "why": "costs more than authorised",
                            "cost": declared["cost"], "spend_needed": declared["cost"]})
        else:
            run.append(key)

    with _REBUILD_LOCK:
        running = _rebuild_in_flight(scenario_id)
        if running:
            return {"scenario_id": scenario_id, "status": "already_running",
                    "current": running.get("current"), "started": list(running["steps"])}
        # Un pipeline complet écrit les mêmes colonnes : les laisser courir ensemble, c'est
        # deux versions du même artefact selon qui finit en dernier.
        from .scenarios import _user_scenario_pipeline_jobs
        pipe = _user_scenario_pipeline_jobs.get(scenario_id) or {}
        if pipe.get("overall_status") in ("running", "starting"):
            return {"scenario_id": scenario_id, "status": "pipeline_running",
                    "current": pipe.get("current_step"),
                    "message": say("A full pipeline writes the same outputs: wait for it to finish.",
                                   "Un pipeline complet écrit les mêmes résultats : attendez qu'il finisse.")}
        if not run:
            return {"scenario_id": scenario_id, "status": "nothing_to_do",
                    "refused": refused, "spend": spend,
                    "n_relevant": state["n_relevant"], "todo": state["todo"]}
        _REBUILD_JOBS[scenario_id] = {"status": "running", "current": None, "lang": lang,
                                      "spend": spend, "started_at": time.monotonic(),
                                      "steps": {k: {"status": "pending"} for k in run}}
    try:
        threading.Thread(target=_run_rebuild, args=(scenario_id, run, lang), daemon=True).start()
    except Exception as e:                                   # noqa: BLE001
        # Le fil n'a pas démarré : le travail ne doit pas rester « en cours » pour autant.
        _REBUILD_JOBS[scenario_id]["status"] = "error"
        _REBUILD_JOBS[scenario_id]["error"] = str(e)[:300]
        raise HTTPException(status_code=503, detail=say(f"The rebuild did not start: {e}",
                                                        f"La reconstruction n'a pas démarré : {e}")) from e
    return {"scenario_id": scenario_id, "status": "started", "started": run,
            "refused": refused, "spend": spend, "n_relevant": state["n_relevant"]}


@app.get("/user-scenarios/{scenario_id}/outputs/rebuild/status")
def get_rebuild_status(scenario_id: str) -> dict[str, Any]:
    """Where the rebuild is. `GET .../outputs` remains the truth about what exists."""
    _get_user_scenario_or_404(scenario_id)
    job = _REBUILD_JOBS.get(scenario_id)
    if not job:
        return {"scenario_id": scenario_id, "status": "not_started", "steps": {}}
    steps = {}
    for key, step in (job.get("steps") or {}).items():
        if isinstance(step, dict) and "error_i18n" in step:
            step = {**{k: v for k, v in step.items() if k != "error_i18n"},
                    "error": pick(step["error_i18n"])}
        steps[key] = step
    return {"scenario_id": scenario_id, **job, "steps": steps}
