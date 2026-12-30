"""Scenario lookups shared by every domain: existence, threshold, display name.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import datetime as _dt
import os
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import text

from .core import TwoLanguageError, engine, logger, say

# ── Helpers internes ──────────────────────────────────────────────────────────

def _get_user_scenario_or_404(scenario_id: str) -> dict[str, Any]:
    """Retourne la ligne user_scenarios ou lève 404.

    Sans `created_ip`, l'adresse du poste qui a créé la recherche : cette ligne nourrit des
    réponses lues sans clé (la liste, le détail, les exports), et l'adresse ne se lit plus
    que par la clé d'administration, dans le moniteur (api/admin.py)."""
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT id, name, query, mode, filters, result_count, pinned, folder_id, created_at, updated_at,
                   search_strategy, populate_status, pipeline_status, pipeline_step,
                   pipeline_progress, pipeline_started_at, article_count,
                   sub_queries, combinator, kind, duplicated_from, extraction_profile, eligibility
            FROM user_scenarios WHERE id = :id
        """), {"id": scenario_id}).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail=say(f"User scenario '{scenario_id}' not found",
                                                        f"Scénario utilisateur '{scenario_id}' non trouvé"))
    return dict(row)


def _get_scenario_name(scenario_id: str) -> str:
    """A scenario's readable name (`user_scenarios.name`), or its id when no scenario carries
    it. Read by the alerts, the variables, the recommended actions, the evidence brief and the
    clustering. Every scenario is a user scenario: the built-in catalogue it once read first
    was removed on 7 November 2026."""
    with engine.connect() as conn:
        row = conn.execute(text("SELECT name FROM user_scenarios WHERE id = :id"),
                           {"id": scenario_id}).mappings().first()
    return row["name"] if row else scenario_id

#: Le seuil de DÉPART, celui qu'on applique tant que personne n'en a choisi un. Rien ne
#: l'écrit en base : il est lu ici au moment de servir, de sorte qu'un changement de
#: cette constante atteint tous les scénarios auxquels personne n'a touché.
#:
#: Ce n'est pas une valeur défendable en soi, et le code le mesure lui-même (ci-dessous) :
#: sur le corpus HPAI, les articles hors sujet ont une similarité médiane PLUS HAUTE que
#: les articles aviaires, si bien qu'aucune coupe fixe du cosinus ne tient d'un sujet à
#: l'autre. D'où `threshold_chosen`, que les rapports et les exports impriment : « 0.45,
#: par défaut, non choisi » ne se lit pas comme un choix de méthode.
DEFAULT_SIMILARITY_THRESHOLD = 0.45

#: La valeur que la DDL écrivait d'office (`similarity_threshold FLOAT DEFAULT 0.45`)
#: dans TOUTE ligne de réglages, créée pour n'importe quelle raison : un cache de
#: visualisation, un seuil de rerank, un découpage. Une ligne antérieure à
#: `similarity_threshold_set_at` qui porte cette valeur ne dit donc rien d'un choix. Figée
#: ici, et non lue sur DEFAULT_SIMILARITY_THRESHOLD : c'est l'histoire de la base, pas le
#: réglage d'aujourd'hui.
_LEGACY_DDL_THRESHOLD = 0.45

# Le rerank juge la PERTINENCE À LA QUESTION, le cosinus la proximité de vocabulaire, et
# sur un corpus thématique les deux ne disent pas du tout la même chose. Mesuré sur le
# scénario HPAI (602 pertinents) : les articles hors sujet (COVID, dengue, Ebola) ont une
# similarité MÉDIANE PLUS HAUTE que les articles aviaires, 0.398 contre 0.361, si bien que
# monter le curseur de similarité jette d'abord ce qu'on voulait garder. Le rerank, lui,
# les sépare : 0.588 contre 0.070. Un second seuil était donc le seul moyen de nettoyer un
# corpus sans le mutiler, et il ne remplace pas le premier, il s'y ajoute.
#
# Par défaut 0 : la porte se comporte alors EXACTEMENT comme avant, puisque tout score de
# rerank est positif. Rien ne change pour un scénario existant tant que personne n'y touche.
DEFAULT_RERANK_THRESHOLD = 0.0


def cross_encoder_enabled() -> bool:
    """L'interrupteur du cross-encoder, lu À LA LECTURE (cf. api/relevance.py).

    Import tardif parce que `relevance` importe ce module : la dépendance ne va dans ce
    sens qu'ici, à l'appel, et jamais à l'import. Les deux fonctions ci-dessous restent
    pures au sens où elles comptent : aucune connexion, testables hors base, et un
    `monkeypatch` de l'interrupteur les change toutes les deux d'un coup.

    Éteint, le cross-encoder ne calculera plus jamais un score. Les deux endroits où son
    score DÉCIDAIT encore se lisent donc à zéro, sans qu'une seule valeur stockée bouge :
    rallumer l'interrupteur leur rend exactement leur sens d'avant."""
    from . import relevance                    # tardif : relevance importe scenario_store
    return bool(relevance.CROSS_ENCODER_ENABLED)


def threshold_chosen_sql(ss: str = "ss") -> str:
    """Vrai quand une PERSONNE a choisi le seuil de similarité de cette ligne de réglages.

    `ss` est l'alias de scenario_settings. Choisi veut dire : posé par le PATCH du seuil
    (`similarity_threshold_set_at` renseigné), ou, pour une ligne d'avant cette colonne,
    une valeur stockée autre que celle que la DDL écrivait d'office. Pur : la règle est
    écrite ICI, une fois, et lue aussi bien par le SQL que par `scenario_threshold_info`."""
    return (f"({ss}.similarity_threshold IS NOT NULL"
            f" AND ({ss}.similarity_threshold_set_at IS NOT NULL"
            f" OR {ss}.similarity_threshold <> {_LEGACY_DDL_THRESHOLD}))")


def scenario_threshold_chosen_sql(sid: str = ":sid") -> str:
    """Le seuil de ce scénario a-t-il été choisi ? Lu DANS la requête, faux sans ligne."""
    return (f"COALESCE((SELECT {threshold_chosen_sql('ss')} FROM scenario_settings ss"
            f" WHERE ss.scenario_id = {sid}), FALSE)")


def scenario_threshold_info(scenario_id: str) -> dict[str, Any]:
    """Le seuil de similarité EN VIGUEUR et s'il a été choisi, en une lecture.

    Toute lecture du seuil passe par ici (ou par `scenario_threshold_sql`, qui applique la
    même règle dans une requête) : un seuil jamais choisi vaut DEFAULT_SIMILARITY_THRESHOLD,
    quoi que la ligne de réglages porte. Le repli silencieux sur un littéral 0.45, recopié
    dans quatre modules, ne se distinguait pas d'un choix."""
    with engine.connect() as conn:
        row = conn.execute(text(f"""
            SELECT {scenario_threshold_sql(':sid')} AS thr,
                   {scenario_threshold_chosen_sql(':sid')} AS chosen,
                   (SELECT similarity_threshold_set_at FROM scenario_settings
                     WHERE scenario_id = :sid) AS set_at
        """), {"sid": scenario_id}).mappings().first()
    thr = row["thr"] if row else None
    return {
        "threshold": float(thr) if thr is not None else DEFAULT_SIMILARITY_THRESHOLD,
        "chosen": bool(row["chosen"]) if row else False,
        "set_at": row["set_at"].isoformat() if row and row["set_at"] else None,
    }


def _get_scenario_threshold(scenario_id: str) -> float:
    """Retourne le seuil de similarité EN VIGUEUR pour ce scénario (cf. scenario_threshold_info)."""
    return scenario_threshold_info(scenario_id)["threshold"]


def _get_scenario_rerank_threshold(scenario_id: str) -> float:
    """Retourne le seuil de rerank EN VIGUEUR pour ce scénario (0 = aucun filtrage).

    Zéro quand le cross-encoder est éteint, quelle que soit la valeur stockée, comme
    `scenario_rerank_threshold_sql` : un seuil posé sur un score qui ne sera plus jamais
    calculé coupait le corpus en deux règles. Un article déjà scoré sous le seuil restait
    dehors pour toujours, alors qu'un article arrivé après, sans score, passait d'office.
    Le scénario B de l'ISS porte 0,6412 : 634 de ses articles étaient retenus par un
    signal que plus rien ne peut rendre. La valeur stockée reste, et se lit encore dans
    les réglages (`rerank_threshold`), à côté de celle qui s'applique."""
    if not cross_encoder_enabled():
        return DEFAULT_RERANK_THRESHOLD
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT rerank_threshold FROM scenario_settings WHERE scenario_id = :sid
        """), {"sid": scenario_id}).mappings().first()
    return float(row["rerank_threshold"]) if row and row["rerank_threshold"] is not None else DEFAULT_RERANK_THRESHOLD


def screening_by_threshold_at(scenario_id: str) -> str | None:
    """When a reviewer declared that the relevance threshold IS the title and abstract
    screening, as an ISO date, or None while the records are to be screened by hand.

    A review that skips the manual screening is still a review: the relevant subset is the
    same (above the threshold, plus those included by hand, never the excluded), and the
    declaration only says so, to the steps (screening done, the next action is the reading)
    and to PRISMA, which then reports a screening by the threshold instead of one under way.
    Set by `PATCH /scenarios/{id}/settings` (`screening_by_threshold`), on a chosen
    threshold only. Never raises: an unreadable setting reads as a manual screening."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text("""
                SELECT screening_by_threshold_at AS at FROM scenario_settings WHERE scenario_id = :sid
            """), {"sid": scenario_id}).mappings().first()
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"screening_by_threshold_at {scenario_id}: {_e}")
        return None
    return row["at"].isoformat() if row and row["at"] else None


def rerank_threshold_view(stored: Any) -> dict[str, Any]:
    """The rerank threshold as the settings show it, from the value STORED in
    `scenario_settings.rerank_threshold`: the one in force, the stored one, and whether
    they differ (`dormant`). ONE formula for `GET` and `PATCH /scenarios/{id}/settings`,
    which computed the dormant flag two different ways (audit A3-27): the GET compared the
    stored value with a second read of the one in force, the PATCH tested the switch and
    the truth of the stored value. They agreed only while the default stayed 0.

    In force is `_get_scenario_rerank_threshold`'s rule without its read: the stored value
    (NULL reads as the default) while the cross-encoder is on, the default when it is off.
    Pure but for the switch it reads."""
    stored_f = DEFAULT_RERANK_THRESHOLD if stored is None else float(stored)
    in_force = stored_f if cross_encoder_enabled() else DEFAULT_RERANK_THRESHOLD
    return {"rerank_threshold": in_force, "rerank_threshold_stored": stored_f,
            "rerank_threshold_dormant": stored_f != in_force}


def scenario_rerank_threshold_sql(sid: str = ":sid") -> str:
    """Le seuil de rerank, LU DANS la requête, comme celui de similarité.

    Passé en sous-requête corrélée plutôt qu'en paramètre lié pour que la porte reste UNE
    chaîne utilisable telle quelle par les quinze appelants : ajouter un `:rthr` aurait
    obligé chacun à le lier, et le premier oubli aurait fait diverger un compteur de son
    lot, ce que cette fonction existe précisément pour empêcher.

    Le cross-encoder éteint, c'est le littéral 0 : la sous-requête n'est même plus
    envoyée, et les quinze appelants cessent d'un coup de couper sur lui (cf.
    `_get_scenario_rerank_threshold`, qui dit pourquoi)."""
    if not cross_encoder_enabled():
        return str(DEFAULT_RERANK_THRESHOLD)
    return (f"COALESCE((SELECT ss.rerank_threshold FROM scenario_settings ss"
            f" WHERE ss.scenario_id = {sid}), {DEFAULT_RERANK_THRESHOLD})")


# ── La porte de pertinence, écrite UNE fois ──────────────────────────────────
# « Les articles pertinents d'un scénario » veut dire : jamais un doublon, jamais un
# article qu'un relecteur a exclu, et sinon inclus à la main OU au-dessus du seuil. Un
# article sans score compte pour 0, donc il reste dehors tant que le seuil n'est pas nul.
#
# Cette condition avait été recopiée à la main dans chaque module et les copies ont
# divergé : celle du RAG (`/ask/stream/filtered`) avait perdu l'exclusion des doublons ET
# celle des articles exclus, si bien que l'assistant pouvait citer un article qu'un
# relecteur venait d'écarter, pendant que le compteur affiché sous la réponse, lui,
# comptait le bon sous-ensemble. Une fonction, un seul endroit à corriger.

#: La longueur sous laquelle un résumé n'en est pas un (« [No abstract available] »).
ABSTRACT_MIN_CHARS = 30

#: Bornes d'une page du corpus (`GET .../corpus`). L'interface lit 200 lignes à la fois
#: et pagine par `offset`. Sans `limit`, la route servait le corpus ENTIER (100 000
#: lignes, 109 Mo sur un scénario de 41 000 articles) : le 28 octobre 2026, deux de ces
#: lectures ont suffi à faire tuer le processus pour mémoire sur une machine de 3 Go.
#: Au-dessus du plafond la route répond 422, elle ne rabote plus en silence : un client
#: qui demande tout doit apprendre à paginer, pas recevoir une autre page sans un mot.
CORPUS_PAGE_DEFAULT = 200
CORPUS_PAGE_MAX = 1000
#: The most identifiers one export by ids takes (POST .../articles/export), and so the most a
#: corpus view answers with `ids_only` (the export of exactly the records listed).
CORPUS_IDS_MAX = 20000


def not_duplicate_sql(doc: str = "d") -> str:
    """The predicate "this record is not a duplicate", read on `doc` (literature_document):
    TRUE for FALSE and for NULL, never NULL itself.

    The pipeline wrote it six times as `(d.is_duplicate IS NULL OR d.is_duplicate = FALSE)`,
    the same truth table in another form, beside the gate's `IS NOT TRUE` (audit A1-17).
    Pure."""
    return f"{doc}.is_duplicate IS NOT TRUE"


def has_abstract_sql(doc: str = "d") -> str:
    """Le prédicat « cette notice a un résumé », lu sur `doc` (literature_document).

    Évalué À LA LECTURE, jamais figé sur le lien : une notice dont le résumé est comblé
    plus tard (backfill Europe PMC, une autre source dans une recherche suivante)
    devient d'elle-même une notice avec résumé, éligible au score. Les notices sans
    résumé restent au corpus, signalées, et hors du sous-ensemble pertinent tant qu'un
    relecteur ne les inclut pas à la main (cf. relevant_gate_sql). Pur.

    The cross-encoder's sweep, its probe, the double-blind pools and the abstract backfill
    each tested an abstract their own way (`length(abstract) > 30`, untrimmed): an abstract
    of exactly 30 characters was relevant by its score yet never reranked, and one padded
    with spaces was reranked yet never relevant (audit A7-16). They read this rule now, or
    `has_abstract` on a Python string."""
    return f"({doc}.abstract IS NOT NULL AND length(TRIM({doc}.abstract)) >= {ABSTRACT_MIN_CHARS})"


def has_abstract(abstract: str | None) -> bool:
    """`has_abstract_sql` on a string already read: PostgreSQL's `TRIM` takes off spaces
    only, so `strip(" ")`, not `strip()`. Pure."""
    return abstract is not None and len(abstract.strip(" ")) >= ABSTRACT_MIN_CHARS


def scorable_text_sql(doc: str = "d") -> str:
    """Does `doc` carry enough text, title and abstract together, for a `title_abstract`
    chunk, so for a similarity score? At least 30 characters once trimmed. Read by the
    chunker's rule (`title_abstract_cuttable_sql`) and by the scoring
    (`relevance._scorable_text_sql`), which wrote it apart (audit A3-29). Pure."""
    return f"length(btrim(coalesce({doc}.title, '') || ' ' || coalesce({doc}.abstract, ''))) >= 30"


#: The chunks the embedding worker embeds: the summary and the full-text sections.
EMBEDDED_CHUNK_TYPES = ("title_abstract", "fulltext_section")


def pending_embedding_sql(alias: str = "c") -> str:
    """The predicate "this chunk waits for its embedding", read on `alias` (document_chunk):
    no vector yet, a type the worker embeds, content long enough to carry one (more than
    20 characters), and fewer than three refusals. The rule of the background worker, of the
    pipeline's embedding step, of the scenario's embedding status, of the library's
    statistics and of `/admin/embed-pending`, which held three copies of it (audit A4-15).
    Pure."""
    types = ", ".join(f"'{t}'" for t in EMBEDDED_CHUNK_TYPES)
    return (f"{alias}.embedding IS NULL AND {alias}.chunk_type IN ({types})"
            f" AND LENGTH({alias}.content) > 20 AND COALESCE({alias}.embedding_attempts, 0) < 3")


#: The steps of the full pipeline, in the order they run. The launcher, the restart of a
#: pipeline at startup, the pipeline itself and the response of `POST .../pipeline` each
#: held their own list, and two of those had stopped at an older shape (one `rerank` step
#: where the pipeline has `semantic_scoring` then `cross_encoder`, the full text before the
#: embeddings), so the status map changed its keys a moment after a launch (audit A1-16).
STEP_ORDER = ("ingest", "embed", "semantic_scoring", "cross_encoder", "fulltext",
              "pico", "metadata", "extraction", "clustering", "knowledge_graph",
              "evidence", "variables", "actions")


def pending_steps() -> dict[str, dict[str, str]]:
    """The step map of a pipeline about to start: every step of STEP_ORDER, pending."""
    return {k: {"status": "pending"} for k in STEP_ORDER}


# ── The resume of a pipeline (2 December 2026) ──────────────────────────────
# A pipeline a restart cut, or whose paid steps the AI provider refused (its credit or quota
# spent, its key refused, an outage), resumes by itself: after a restart a minute later, after
# a refusal once the provider answers again. It picks up from the first step the pass left
# unfinished, and never pays again for what that pass did: the steps whose work is incremental
# (the search, the embeddings, the scores, the full texts, the PICO, the metadata) run again
# and find nothing left to do, and the others, finished before that step, are taken over from
# the pass (`RESUME_CARRIED_STEPS`). Before that day a pipeline a deploy cut was left
# "interrupted" unless its scenario was new, and one the provider stopped ended as finished,
# its paid steps undone, until someone relaunched it from its card and paid again for all of it.

#: The steps a resumed pass takes over from the pass it resumes, when they finished there before
#: the step it resumes from: their work is redone in full each time it runs (a clustering, a
#: concept map, a brief, a spec, the actions), or carries on by itself (the extraction, whose
#: request survives a restart: api/extraction.py). The other steps run again and only do what is
#: missing, which costs nothing when nothing is.
RESUME_CARRIED_STEPS = ("extraction", "clustering", "knowledge_graph", "evidence", "variables", "actions")

#: The steps whose cut by the provider leaves the pass to be resumed. Not the search (no model),
#: the cross-encoder (a Cohere hiccup leaves some articles without a second score, and they are
#: kept: resuming from it would pay again for every step after it) nor the full texts (no model).
_RESUMABLE_CUT_STEPS = tuple(s for s in STEP_ORDER if s not in ("ingest", "cross_encoder", "fulltext"))

#: The fields of a step record that carry why it stopped before its end.
_STOP_FIELDS = ("paused", "stopped")
_REASON_FIELDS = ("reason", "error")
#: Words of a refusal by the provider in an error or a skip reason: its quota, its credit, its
#: spend limit, a call refused (by the provider, the master switch or the quota breaker), an
#: outage counted by a `ProviderWatch` ("4 failures in a row").
_REFUSAL_WORDS = ("quota", "credit", "spend limit", "calls refused", "failures in a row", "billing")


def step_cut_by_provider(step: str, record: Any) -> str | None:
    """Why the provider cut this step of a pass before its end, or None: a pause or a stop it
    reports (`paused`, `stopped`: the reason of the `ProviderWatch` that stopped it), or an error
    or a skip whose words are a refusal. Never the daily ceiling's nor the brake's
    (`llm_usage.is_hold_reason`): a pass they held waits on its own mark
    (`pipeline_budget_paused_at`) and its own relaunch rules. Pure."""
    if step not in _RESUMABLE_CUT_STEPS or not isinstance(record, dict):
        return None
    import llm_usage as _lu                                  # lazy: a top-level module
    for key in _STOP_FIELDS + _REASON_FIELDS:
        value = record.get(key)
        if not isinstance(value, str) or not value.strip() or _lu.is_hold_reason(value):
            continue
        if key in _STOP_FIELDS and value != "disabled":
            return value
        if any(w in value.lower() for w in _REFUSAL_WORDS):
            return value
    return None


def _unfinished(step: str, record: Any) -> bool:
    """The pass left this step unfinished: never reached, or running when it was cut. The
    extraction left running in the background is not: its request carries it (pure)."""
    if not isinstance(record, dict):
        return True
    if record.get("status") not in ("pending", "running"):
        return False
    return not (step == "extraction" and record.get("still_running"))


def resume_point(steps: Any, current_step: str | None = None) -> str | None:
    """The step a resumed pass starts from: the first of STEP_ORDER the pass left unfinished
    or the provider cut (`step_cut_by_provider`), or None when it finished them all (a pass cut
    while it wrote its end). Without a step map (a pass of the code before the resume), the step
    the base names (`pipeline_step`), else the first. Pure."""
    if not isinstance(steps, dict) or not steps:
        return current_step if current_step in STEP_ORDER else STEP_ORDER[0]
    for step in STEP_ORDER:
        record = steps.get(step)
        if _unfinished(step, record) or step_cut_by_provider(step, record):
            return step
    return None


def first_provider_cut(steps: Any) -> str | None:
    """The first step of STEP_ORDER the provider cut in this pass, or None. Pure."""
    if not isinstance(steps, dict):
        return None
    return next((s for s in STEP_ORDER if step_cut_by_provider(s, steps.get(s))), None)


def provider_resume_mark(cut: str, resume: Any, at: str) -> dict:
    """The mark a pass the provider cut at `cut` leaves (`user_scenarios.pipeline_resume`): the
    step its resume starts from, why, when (`at`, ISO), and how many resumes in a row the
    provider cut again without the pass getting further (`fruitless`), which lengthens the wait
    before the next one (schema_boot.provider_resume_due). Pure."""
    fruitless = 0
    if isinstance(resume, dict) and resume.get("why") == "provider":
        before = resume.get("from")
        if before in STEP_ORDER and cut in STEP_ORDER and STEP_ORDER.index(cut) <= STEP_ORDER.index(before):
            fruitless = int(resume.get("fruitless") or 0) + 1
    return {"from": cut, "why": "provider", "at": at, "fruitless": fruitless}


def carried_steps(steps: Any, resume_from: str | None) -> dict[str, dict]:
    """The step records a resumed pass takes over (`RESUME_CARRIED_STEPS`): those that finished,
    done or in error, before `resume_from` (all of them when it is None). A skipped step is not
    taken over: it is decided again (a threshold chosen since lets it run). Pure."""
    if not isinstance(steps, dict):
        return {}
    limit = STEP_ORDER.index(resume_from) if resume_from in STEP_ORDER else len(STEP_ORDER)
    return {s: dict(steps[s]) for s in RESUME_CARRIED_STEPS
            if STEP_ORDER.index(s) < limit and isinstance(steps.get(s), dict)
            and steps[s].get("status") in ("done", "error")}


#: Les types de morceau qui portent un TEXTE INTÉGRAL : ce que l'ingestion du texte écrit
#: (`fulltext_section`) et ce que les anciens chemins écrivaient (`full_text`).
FULLTEXT_CHUNK_TYPES = ("fulltext_section", "full_text")


def has_fulltext_chunk_sql(doc: str = "d") -> str:
    """« On DÉTIENT le texte intégral de `doc` » : un morceau de texte intégral rangé en base.

    Jamais le drapeau `has_fulltext`, que l'enrichissement pose dès qu'Unpaywall rend un
    lien, sans un mot de texte derrière. La question s'écrivait de trois façons (le
    drapeau, un seul type de morceau, les deux types), dans le digest, le panneau de
    complétude, l'enrichissement, les compteurs, le portrait et l'extraction, et leurs
    chiffres ne s'accordaient pas (audit A5-11). VRAI ou FAUX, jamais NULL. Pur.

    Elle se lit sur la COLONNE `literature_document.has_fulltext_chunk`, que la base tient
    juste par ses triggers sur `document_chunk` (`schema_boot._ensure_fulltext_chunk_flag`),
    et non plus par un EXISTS corrélé sur les morceaux : sondé ligne à ligne dans les
    prédicats du worker et des panneaux, il empêchait les plans parallèles (la requête du
    worker passait de 2 à 10 s, le statut global de 1,3 à 5,2 s). La règle ne change pas :
    un morceau de type `FULLTEXT_CHUNK_TYPES` rangé, et rien d'autre."""
    return f"({doc}.has_fulltext_chunk IS TRUE)"


#: The values of the corpus filter on the language (`corpus_filter_conditions`): English,
#: another language, or unknown (no language given by the source, none detected, or not yet
#: classified: api/languages.py).
CORPUS_LANGUAGE_FILTERS = ("en", "other", "unknown")


def language_filter_sql(language: str, doc: str = "d") -> str:
    """The predicate of one value of the language filter, read on `doc` (literature_document)
    and its `language_iso` (api/languages.py: the source's language, else the detected one).
    "unknown" holds every record without one, those not yet classified included. Pure."""
    if language == "en":
        return f"{doc}.language_iso = 'en'"
    if language == "other":
        return f"({doc}.language_iso IS NOT NULL AND {doc}.language_iso <> 'en')"
    if language == "unknown":
        return f"{doc}.language_iso IS NULL"
    raise ValueError(f"language filter {language!r}: one of {CORPUS_LANGUAGE_FILTERS}")


def corpus_filter_conditions(abstract: bool | None = None, language: str | None = None,
                             fulltext: bool | None = None, doc: str = "d") -> list[str]:
    """The corpus filters on a record's own properties, as the conditions of a WHERE on `doc`
    (literature_document): an abstract (`has_abstract_sql`) or none, a language
    (`language_filter_sql`), a full text held (`has_fulltext_chunk_sql`) or none; None leaves
    a property free. Written once for the corpus list (GET .../corpus) and the bulk exclusion
    (api/bulk_screening.py), so that the number a confirmation states is the number of the
    records the list shows. Pure."""
    out: list[str] = []
    if abstract is not None:
        out.append(has_abstract_sql(doc) if abstract else f"NOT {has_abstract_sql(doc)}")
    if language is not None:
        out.append(language_filter_sql(language, doc))
    if fulltext is not None:
        out.append(has_fulltext_chunk_sql(doc) if fulltext else f"NOT {has_fulltext_chunk_sql(doc)}")
    return out


def title_abstract_cuttable_sql(doc: str = "d") -> str:
    """Can the chunker cut `doc` into its `title_abstract` chunk? The rule of the two
    writers of that chunk: the ingestion (api/sources.py, at least 30 characters of
    content) and `_backfill_title_abstract_chunks` (api/relevance.py), which reads this
    predicate: a document of the `literev` context, not a duplicate, with at least 30
    characters of title and abstract. A document without a chunk that fails it ('Erratum.'
    with no abstract) stays without one for good, so the indexing card does not wait for
    it (`chunkless_uncuttable`, counted by scenario_counts for /embedding-status only).
    NULL for a document without a context, which a WHERE drops like FALSE: negate it with
    `IS NOT TRUE`. Not cheap: it builds title and abstract into one string and measures
    it, about six times the cost of a chunk lookup per row. Pure."""
    return (f"({doc}.project_context = 'literev'"
            f" AND {not_duplicate_sql(doc)}"
            f" AND {scorable_text_sql(doc)})")


#: Les erreurs du téléchargement (un service sans réponse, le serveur en panne) après
#: lesquelles l'issue du texte intégral est tenue pour DÉFINITIVE : l'article est lu, une
#: fois, depuis son résumé. Une seule erreur ne suffit pas, elle se lève souvent au passage
#: suivant (un budget OpenAlex épuisé jusqu'à minuit UTC, un 429 de Semantic Scholar) ; et
#: une erreur ne compte qu'ESPACÉE de la précédente de `pipeline.FULLTEXT_ERROR_RETRY_S`
#: (`pipeline._stamp_fulltext_check`) : redemandée aussitôt, c'est la même panne.
FULLTEXT_SETTLE_ERRORS = max(1, int(os.getenv("FULLTEXT_SETTLE_ERRORS", "2") or 2))
#: Le seul contexte dont l'étape du texte intégral cherche les textes (le lot, la relance de
#: fond des erreurs, le bouton de l'extraction : `ld.project_context = 'literev'`).
FULLTEXT_PROJECT_CONTEXT = "literev"


def fulltext_settled_sql(doc: str = "d") -> str:
    """« L'issue du texte intégral de `doc` est DÉFINITIVE » : un texte est rangé, ou l'étape
    du texte intégral a essayé et tranché qu'aucun ne viendra.

    VRAI quand un morceau de texte intégral est rangé (`has_fulltext_chunk_sql`) ; quand la
    dernière tentative n'a trouvé aucun texte lisible en accès ouvert (`not_found`) ou a
    refusé une page qui n'était pas l'article (`refused`, api/fulltext_check.py) ; quand les
    tentatives ont échoué en erreur FULLTEXT_SETTLE_ERRORS fois d'affilée, chaque erreur
    comptée espacée de la précédente (`pipeline._stamp_fulltext_check`) ; et pour une
    tentative datée avant que l'issue soit écrite (`fulltext_checked_at` sans
    `fulltext_outcome`, WP-10). Un lien connu dont le texte ne se lit pas est `not_found` :
    `oa_url_found_at` n'y ajoute rien. Et pour un article hors du contexte `literev`
    (FULLTEXT_PROJECT_CONTEXT) : aucune étape ne cherche son texte (le lot, la relance de fond
    et le bouton ne prennent que ce contexte, `pipeline.rows_waiting_for_fulltext`), et il
    attendait, pertinent, une issue qui ne viendrait jamais, sans être jamais lu.

    C'est la porte du « lire une fois » : l'extraction n'appelle le modèle pour un article
    qu'une fois cette issue connue, pour ne pas le lire dans son résumé puis de nouveau quand
    son texte arrive (les 2,6 appels par article pertinent de la facture du 28 octobre). Le
    panneau de complétude lit la même règle pour sa ligne « textes intégraux ». VRAI ou
    FAUX, jamais NULL. Pur."""
    return (f"COALESCE({has_fulltext_chunk_sql(doc)}"
            f" OR {doc}.project_context IS DISTINCT FROM '{FULLTEXT_PROJECT_CONTEXT}'"
            f" OR {doc}.fulltext_outcome IN ('not_found', 'refused')"
            f" OR ({doc}.fulltext_outcome = 'error'"
            f" AND COALESCE({doc}.fulltext_errors, 0) >= {int(FULLTEXT_SETTLE_ERRORS)})"
            f" OR ({doc}.fulltext_outcome IS NULL AND {doc}.fulltext_checked_at IS NOT NULL), FALSE)")


def scores_stale_sql(sid: str = ":sid", rerank: bool = False) -> str:
    """« Les scores de ce scénario répondent à une AUTRE question que la sienne » : la
    question de scoring a été changée sur un corpus déjà scoré (`scores_question_sha`,
    posée par `relevance.mark_scoring_question`), et aucun balayage complet n'a encore été
    enregistré pour elle (`scenario_score_pass`, le score sémantique, et le cross-encoder
    quand `rerank`, c'est-à-dire quand il est allumé).

    Enregistrer la question ne rescore rien : jusqu'au prochain balayage complet, le
    sous-ensemble pertinent est celui de l'ANCIENNE question, et `corpus_moved_at` ne bouge
    pas. L'extraction le lit avant chaque appel payant (dans l'instruction qui prend
    l'article) et ne paie rien tant que c'est vrai : 55 à 65 % des appels des 36 heures de la
    facture du 28 octobre sont allés à des articles qu'aucun scénario ne comptait plus,
    la question ayant été régénérée deux heures avant chaque rafale. FAUX sans ligne de
    réglages ou sans marque. VRAI ou FAUX, jamais NULL. Pur."""
    kinds = ("semantic", "rerank") if rerank else ("semantic",)
    missing = " OR ".join(
        f"NOT EXISTS (SELECT 1 FROM scenario_score_pass _sp WHERE _sp.scenario_id = _ssq.scenario_id"
        f" AND _sp.kind = '{k}' AND _sp.query_sha = _ssq.scores_question_sha)" for k in kinds)
    return (f"COALESCE((SELECT _ssq.scores_question_sha IS NOT NULL AND ({missing})"
            f" FROM scenario_settings _ssq WHERE _ssq.scenario_id = {sid}), FALSE)")


def screening_status_sql(doc: str = "d", link: str = "ars") -> str:
    """Le statut de screening d'un article DANS CETTE REVUE.

    Il se lisait `COALESCE(ars.screening_status, d.screening_status)`, c'est-à-dire : à
    défaut de décision dans cette revue, la décision prise dans une AUTRE. Or
    `literature_document` est partagé par tous les scénarios qui contiennent l'article.
    Un relecteur excluait un article dans sa revue, et l'article quittait aussitôt le
    sous-ensemble pertinent de toutes les autres revues qui le contiennent : leur brief,
    leurs extractions, leurs exports et leurs compteurs, sans qu'un seul de leurs écrans
    ne le dise. Deux scénarios de production partagent une requête sur la grippe aviaire
    et se déplaçaient ainsi l'un l'autre.

    Les écritures sur la ligne globale ont été retirées, et les décisions déjà prises y
    ont été recopiées une fois sur les liens (`_backfill_ars_screening_from_document`),
    pour qu'aucune ne soit perdue. `doc` reste dans la signature : il documente de quelle
    table on NE lit plus, et garde les appelants symétriques de `relevant_gate_sql`."""
    return f"{link}.screening_status"


def decision_origin(conn, via: str, by: str | None = None) -> None:
    """Says, for the rest of the caller's transaction, how its decisions come (`via`) and who
    asks for them (`by`, when it is not the author written on the row): what the journal of the
    screening (api/decision_log.py) reads. Local to the transaction, so a pooled connection
    carries nothing to the next one."""
    conn.execute(text("SELECT set_config('literev.via', :via, TRUE), set_config('literev.actor', :by, TRUE)"),
                 {"via": via, "by": by or ""})


def reviewer_decision_sql(link: str = "ars") -> str:
    """Le prédicat « ce lien porte la décision d'un relecteur », lu sur `link`
    (article_scenarios) : inclus ou exclu, un vote de double aveugle, un arbitrage.

    Une décision est un travail humain. Une recherche relancée supprimait les liens que sa
    requête n'appariait plus, décision, motif et votes compris : l'inclusion à la main
    disparaissait du sous-ensemble pertinent (« au-dessus du seuil, plus ce qu'un relecteur
    a inclus »), et l'article revenait « en attente » si une recherche suivante le
    retrouvait. Aucune recherche ne supprime plus un tel lien (`_set_scenario_corpus`).
    Jamais NULL, pour qu'un `NOT` s'y applique tel quel (un statut NULL ferait sinon
    garder tous les liens jamais jugés). Pur."""
    return (f"(COALESCE({link}.screening_status IN ('included', 'excluded'), FALSE)"
            f" OR {link}.reviewer_1_status IS NOT NULL"
            f" OR {link}.reviewer_2_status IS NOT NULL"
            f" OR {link}.kappa_final_status IS NOT NULL)")


def added_by_hand_sql(link: str = "ars") -> str:
    """The predicate "this link was added by hand" (a file uploaded by a reviewer,
    api/additions.py, or a record added from the live search panel, `ingest_live_records`
    in api/sources.py), read on `link` (article_scenarios) through `scenario_additions`.
    Like a reviewer's decision, an addition is human work: no search deletes such a link,
    and the PRISMA card counts it on its own line. Never NULL. Pure."""
    return (f"EXISTS (SELECT 1 FROM scenario_additions sa"
            f" WHERE sa.scenario_id = {link}.scenario_id AND sa.document_id = {link}.document_id)")


def human_work_sql(us: str = "us") -> str:
    """The predicate "this scenario carries a person's work", read on `us` (user_scenarios):
    a screening decision or a double-blind vote (`reviewer_decision_sql`), an article added
    by hand, a double-blind reviewer registered, an extraction review, a threshold chosen
    (`similarity_threshold_set_at`), a codebook a person wrote (`codebook_by`: the starter
    codebook of a new scenario is written by no one), a scoring question a reviewer
    rewrote, or a copy made from it or of it (`duplicated_from`). A search carrying any of
    it is never deleted as a repeat of another, nor overwritten by the same search run again
    (scenarios.py: `_purge_duplicate_searches`, `create_user_scenario`). Never NULL. Pure.

    Read only for the few scenarios a purge or an upsert has already picked: on a large
    scenario without decisions, the links clause reads every link of it."""
    return (f"({us}.duplicated_from IS NOT NULL"
            f" OR EXISTS (SELECT 1 FROM user_scenarios _hw_c WHERE _hw_c.duplicated_from = {us}.id)"
            f" OR COALESCE({us}.scoring_question_by = 'reviewer', FALSE)"
            f" OR EXISTS (SELECT 1 FROM article_scenarios _hw_l WHERE _hw_l.scenario_id = {us}.id"
            f" AND {reviewer_decision_sql('_hw_l')})"
            f" OR EXISTS (SELECT 1 FROM scenario_additions _hw_a WHERE _hw_a.scenario_id = {us}.id)"
            f" OR EXISTS (SELECT 1 FROM scenario_reviewer _hw_r WHERE _hw_r.scenario_id = {us}.id)"
            f" OR EXISTS (SELECT 1 FROM extraction_review _hw_e WHERE _hw_e.scenario_id = {us}.id)"
            f" OR EXISTS (SELECT 1 FROM scenario_settings _hw_s WHERE _hw_s.scenario_id = {us}.id"
            f" AND (_hw_s.similarity_threshold_set_at IS NOT NULL OR _hw_s.codebook_by IS NOT NULL)))")


def above_threshold_sql(doc: str = "d", link: str = "ars", thr: str = ":thr") -> str:
    """"Above the similarity threshold": a score at or over `thr`, and an abstract. Pure.

    Not the relevance gate (`relevant_gate_sql`): it ignores the decisions and the rerank,
    and a record not scored is not above any threshold. It is the counter shown beside
    "relevant" (`scenario_counts_sql`), so that the screen can say what the threshold
    keeps out, and the half of the screening queue the threshold sets (`to_screen_sql`)."""
    return f"({link}.similarity_score >= {thr} AND {has_abstract_sql(doc)})"


def undecided_sql(doc: str = "d", link: str = "ars") -> str:
    """Decided by nobody in this review: neither included nor excluded ("pending" and no
    status at all are both undecided). Pure."""
    status = screening_status_sql(doc, link)
    return f"({status} IS DISTINCT FROM 'included' AND {status} IS DISTINCT FROM 'excluded')"


def to_screen_sql(doc: str = "d", link: str = "ars", thr: str = ":thr") -> str:
    """The records left to screen at the threshold `thr` (Lot C, 10 December 2026): above
    it and decided by nobody. The screening queue lists them (`to_screen=true` on the
    corpus), the next action counts them ("screen 48 records": `above_threshold` less those
    decided among them, from `scenario_counts_sql`), and the edge of the threshold says how
    many a move of the slider adds or takes out (`/threshold-edge`). One definition for the
    three, so that the number the page says is the length of the queue it opens. Pure."""
    return f"({above_threshold_sql(doc, link, thr)} AND {undecided_sql(doc, link)})"


def relevant_gate_sql(doc: str = "d", link: str = "ars", thr: str = ":thr") -> str:
    """Le prédicat SQL du sous-ensemble pertinent, à mettre dans un WHERE.

    `doc` et `link` sont les alias de literature_document et article_scenarios ; `thr` le
    paramètre lié qui porte le seuil de similarité. Pur : aucune connexion, testable hors
    base.

    Le seuil de rerank s'y ajoute, lu dans la requête (`scenario_rerank_threshold_sql`).
    Les deux scores ne sont PAS traités pareil, et l'asymétrie est voulue :

      - pas de score de similarité vaut 0, donc dehors dès que le seuil est non nul ;
      - pas de score de RERANK ne vaut rien du tout, donc l'article reste.

    Parce que le rerank est calculé après coup et par lots : sur le scénario HPAI, 45 des
    602 pertinents n'en avaient pas encore. Le compter pour 0 aurait fait disparaître ces
    45 articles à la seconde où quelqu'un bouge le curseur, sans que rien ne le dise. Un
    article non encore jugé n'est pas un article jugé mauvais.

    Une notice SANS résumé (has_abstract_sql) n'est jamais pertinente par son score, qui
    ne lit que son titre : elle ne l'est que si un relecteur l'inclut à la main."""
    status = screening_status_sql(doc, link)
    rthr = scenario_rerank_threshold_sql(f"{link}.scenario_id")
    return (f"{not_duplicate_sql(doc)}"
            f" AND {status} IS DISTINCT FROM 'excluded'"
            f" AND ({status} = 'included' OR ("
            f"COALESCE({link}.similarity_score, 0) >= {thr}"
            f" AND ({link}.rerank_score IS NULL OR {link}.rerank_score >= {rthr})"
            f" AND {has_abstract_sql(doc)}))")


#: La première clause de la porte, celle que `relevant_gate_tail_sql` retire. Épinglée
#: ici parce que la queue est obtenue en coupant sur le premier « AND » : si la clause
#: des doublons cessait d'arriver en tête, la coupe emporterait autre chose.
_GATE_FIRST_CLAUSE = "is_duplicate IS NOT TRUE"


def relevance_order_sql(doc: str = "d", link: str = "ars", thr: str | None = None) -> str:
    """L'ORDRE DE PERTINENCE d'un corpus, écrit UNE fois.

    Il y en avait trois, pour la même question : l'onglet Corpus triait par
    « au-dessus du seuil, puis reranké, puis rerank, puis similarité, puis année » ;
    l'export relisait « inclus à la main, puis similarité, puis citations » sous une
    docstring promettant « le même ensemble et le même ordre que l'onglet Corpus » ; et
    l'export par identifiants en avait un troisième. Un relecteur qui compare son écran
    au fichier qu'il vient de télécharger ne retrouvait pas ses dix premiers articles.

    `thr` : quand un seuil est donné, les articles qui le passent viennent d'abord,
    comme sur l'écran. Sans seuil, l'ordre est le même, sans cette première coupe.

    `IS TRUE` : un article jamais jugé a un statut NULL, et `NULL = 'included'` vaut NULL,
    que PostgreSQL range EN TÊTE d'un tri décroissant. Les inclusions à la main passaient
    donc après tous les articles jamais jugés, c'est-à-dire presque tout le corpus, au lieu
    d'ouvrir la liste.

    Le cross-encoder ÉTEINT, l'ordre ne le lit plus, et ce n'est pas une question de
    qualité mais de cohérence : `(rerank_score IS NOT NULL) DESC` coupait la file en deux
    blocs, tous les articles scorés avant tous les autres, quelle que soit leur pertinence.
    Tant que le balayage finissait, le bloc valait le corpus ; éteint, il est figé à ce
    qu'il était, et un article arrivé depuis passe derrière 7 900 articles de 2019 quelle
    que soit sa similarité. Ce que l'ordre décide ici n'est pas un détail d'affichage :
    c'est l'onglet Corpus, les exports, quels articles l'enrichissement lit d'abord, ceux
    que le brief cite, et ceux que le clustering et le graphe projettent. Sur le scénario B
    de l'ISS, mesuré sur les 1 467 décisions de l'équipe, le signal qui menait cet ordre
    vaut AUC 0,512, et le cosinus stocké 0,538 : deux fois le hasard, parce que les deux
    répondent à une requête booléenne de 4 041 caractères. La différence n'est donc pas
    dans le classement d'aujourd'hui, elle est dans ce qui peut encore s'améliorer : le
    cosinus se recalcule sur une question (AUC 0,637), le rerank jamais."""
    status = screening_status_sql(doc, link)
    head = (f"CASE WHEN COALESCE({link}.similarity_score, 0) >= {thr} THEN 0 ELSE 1 END ASC, "
            if thr else "")
    rerank = (f"({link}.rerank_score IS NOT NULL) DESC, "
              f"{link}.rerank_score DESC NULLS LAST, " if cross_encoder_enabled() else "")
    return (head
            + f"({status} = 'included') IS TRUE DESC, "
            + rerank
            + f"{link}.similarity_score DESC NULLS LAST, "
            + f"{doc}.year DESC NULLS LAST, "
            + f"{doc}.citation_count DESC NULLS LAST, "
            + f"{doc}.id")


def relevant_gate_tail_sql(doc: str = "d", link: str = "ars", thr: str = ":thr") -> str:
    """La porte SANS sa clause sur les doublons, pour les WHERE qui l'écrivent déjà.

    Treize des requêtes converties portaient la porte en deux morceaux : la clause des
    doublons en haut du WHERE, parmi les prédicats de contexte, et le reste plus bas.
    Leur donner la porte entière ajouterait un prédicat, et je ne veux pas qu'une
    unification change le SQL qui part en base le jour où elle est faite : ce qui doit
    changer, c'est où la condition est ÉCRITE, pas ce qu'elle dit.

    Le reste de leur WHERE exclut déjà les doublons, donc le lot est le même ; et la
    clause ajoutée demain à la porte les atteindra, elles aussi."""
    full = relevant_gate_sql(doc, link, thr)
    head, _, tail = full.partition(" AND ")
    assert _GATE_FIRST_CLAUSE in head, head
    return tail


# ── La nature d'une question, et ce qu'elle rend disponible ──────────────────
# Toute question n'appelle pas un modèle. Beaucoup se terminent par une synthèse :
# ce que la littérature établit, avec quelle certitude, et ce qui manque. Pour
# celles-là, la moitié prédictive de l'application n'est pas seulement du décor,
# elle coûte un passage de modèle par scénario qui fabrique des variables
# candidates que personne n'ajustera jamais.
#
# La coupe n'est pas symétrique : la revue est un sous-ensemble strict sur lequel la
# prédiction est bâtie. Une porte n'a donc jamais qu'à RETIRER la moitié prédictive,
# jamais à retirer quoi que ce soit à un scénario prédictif. D'où deux natures, une
# seule colonne, et NULL qui vaut « tout », c'est-à-dire exactement ce qui existait.
KIND_REVIEW = "review"
KIND_PREDICTIVE = "predictive"
KINDS = (KIND_REVIEW, KIND_PREDICTIVE)
DEFAULT_KIND = KIND_PREDICTIVE          # NULL en base : rien ne change pour l'existant

#: The nature a NEW search writes on the scenario it creates: a literature review (the owner's
#: decision of 6 November 2026). Most questions end in a synthesis, and every search paid, after
#: its corpus, the two steps that only serve a forecast: the variables and model spec, and the
#: recommended actions. A scenario becomes predictive when someone says so, from its header,
#: and the switch starts those two steps then (`scenarios.start_predictive_steps`). Written
#: explicitly at the INSERT: NULL keeps meaning `DEFAULT_KIND`, so every scenario that exists
#: keeps its nature, and a search run again on an existing scenario does not change it.
NEW_SCENARIO_KIND = KIND_REVIEW

# Les deux seules capacités qui RETIRENT quelque chose. Tout le reste (corpus,
# seuil, screening, PICO, concepts, synthèse, graphes, assistant, questions,
# exports, revue vivante, enrichissement) appartient aux deux natures.
CAP_MODEL = "model_spec"                # variables prédictives, spec, actions, entraînement, SEIR
CAPABILITIES = (CAP_MODEL,)

# Il y en avait une deuxième, `field_data`, qui retirait l'onglet des rapports de
# situation. Retirée : la littérature grise de ReliefWeb EST une source de
# littérature, qu'une revue humanitaire veut lire, et la capacité ne gardait rien
# côté serveur, si bien que marquer un scénario « revue » retirait une source de
# l'écran pendant que l'ingestion continuait. Une capacité qui cache sans garder
# n'est pas une porte, c'est un oubli.

_CAPABILITIES_BY_KIND = {
    KIND_REVIEW: frozenset(),
    KIND_PREDICTIVE: frozenset(CAPABILITIES),
}

# Délibérément HORS de CAP_MODEL : les paramètres épidémiologiques mis en commun
# (api/variables.py). Ils se lisent sans modèle, sans appel LLM, sur tout le corpus
# pertinent, et un R0 pondéré par la qualité avec la provenance de chaque étude EST
# un produit de revue. Les ranger avec la prévision les retirerait à une
# méta-analyse de paramètres, qui est précisément une revue.


def normalise_kind(value: Optional[str]) -> str:
    """La nature d'un scénario, NULL et inconnu valant l'ancien comportement."""
    text_value = (value or "").strip().lower()
    return text_value if text_value in KINDS else DEFAULT_KIND


def capabilities_for(kind: Optional[str]) -> frozenset:
    return _CAPABILITIES_BY_KIND[normalise_kind(kind)]


def kind_has(kind: Optional[str], capability: str) -> bool:
    """La seule question que le code pose : ce scénario fait-il cela ?"""
    if capability not in CAPABILITIES:
        raise TwoLanguageError(f"unknown capability: {capability!r}", f"capacité inconnue : {capability!r}")
    return capability in capabilities_for(kind)


def databases_only(filters: Optional[dict], kind: Optional[str], include_live: bool = True) -> bool:
    """Does this search keep ONLY what the databases returned for it (plus the papers the
    team uploads and those a reviewer judged)? PURE.

    The library is every record any search on the server has downloaded, for every user and
    topic. Matching a search against it adds records that no database returned for this
    search, found by LiteRev's own engine on title, abstract and full text with the field
    tags dropped: 85,524 of a systematic review's records on 5 November 2026, brought in by
    other teams' searches. A systematic review reports the databases it searched and what
    each returned, reproducibly; those records cannot be reported, so a literature review
    (`KIND_REVIEW`) leaves them out. The library still stores, deduplicates and ranks every
    record. `filters["databases_only"]`, a boolean, decides for any scenario; a search on
    the library alone (`include_live` False) has no database to keep to, and keeps the
    library."""
    if not include_live:
        return False
    value = (filters or {}).get("databases_only") if isinstance(filters, dict) else None
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    return normalise_kind(kind) == KIND_REVIEW


def scenario_kind(scenario_id: str, conn=None) -> str:
    """La nature enregistrée du scénario. Un scénario absent vaut l'ancien
    comportement : une porte ne doit pas être la première à signaler un 404."""
    sql = text("SELECT kind FROM user_scenarios WHERE id = :sid")
    if conn is not None:
        row = conn.execute(sql, {"sid": scenario_id}).mappings().first()
    else:
        with engine.connect() as c:
            row = c.execute(sql, {"sid": scenario_id}).mappings().first()
    return normalise_kind(row["kind"] if row else None)


def scenario_can(scenario_id: str, capability: str, conn=None) -> bool:
    return kind_has(scenario_kind(scenario_id, conn=conn), capability)


# ── The extraction profile of a review (9 December 2026) ─────────────────────
# Two ways to extract, decided ONCE, when the review is created, by the key that creates it:
#
#   one_health  the One Health template of the T2.4 / T4.5 reviews (api/extraction.py): a REF
#               row and five covariate sheets (human susceptibility and exposure, environment,
#               animal or reservoir, vector), its five-sheet codebook, its coverage cards, its
#               pooled covariates. Written for one group's questions, and kept for them: the
#               master key's reviews, and those of a key the admin panel gives `one_health`.
#   generic     every other review: the common study card that every review wants whatever
#               its subject (the PICO, the study design, the main finding), and the review's
#               own grid (api/extraction_templates.py) for the rest.
#
# A review created before the profiles (`extraction_profile` NULL) is One Health: that is what
# it was, and nothing it holds changes. The admin panel switches a review either way
# (`PUT /admin/scenarios/{id}/profile`); its stored extractions are kept, only shown or not.
# The profile is a door, not a curtain: a generic review never pays for the One Health
# extraction (`extraction.start_extraction`), and its brief and assistant never read it.
PROFILE_ONE_HEALTH = "one_health"
PROFILE_GENERIC = "generic"
PROFILES = (PROFILE_ONE_HEALTH, PROFILE_GENERIC)
#: The capability a One Health review adds to its kind's (`scenario_capabilities`): what the
#: interface reads to show the template's screens.
CAP_ONE_HEALTH = "one_health"


def normalise_profile(value: Optional[str]) -> str:
    """The profile of a review, NULL and unknown being the One Health of the reviews made
    before the profiles."""
    text_value = (value or "").strip().lower()
    return text_value if text_value in PROFILES else PROFILE_ONE_HEALTH


def new_scenario_profile(caller) -> str:
    """The profile of a review this key creates (or duplicates): One Health for a key that has
    the capability (the master key has them all, `core.caller_previews`), generic otherwise.
    Pure."""
    from .core import PREVIEW_ONE_HEALTH, caller_previews
    return PROFILE_ONE_HEALTH if PREVIEW_ONE_HEALTH in caller_previews(caller) else PROFILE_GENERIC


def scenario_profile(scenario_id: str, conn=None) -> str:
    """The stored profile of a review. A scenario absent from `user_scenarios` (the shared
    library's) is One Health, like a review made before the profiles."""
    sql = text("SELECT extraction_profile FROM user_scenarios WHERE id = :sid")
    try:
        if conn is not None:
            row = conn.execute(sql, {"sid": scenario_id}).mappings().first()
        else:
            with engine.connect() as c:
                row = c.execute(sql, {"sid": scenario_id}).mappings().first()
    except Exception as e:                                   # noqa: BLE001 - a column not there yet
        logger.warning(f"scenario_profile {scenario_id}: {e}")
        return PROFILE_ONE_HEALTH
    return normalise_profile(row["extraction_profile"] if row else None)


def is_one_health(scenario_id: str, conn=None) -> bool:
    """Whether this review extracts with the One Health template."""
    return scenario_profile(scenario_id, conn=conn) == PROFILE_ONE_HEALTH


def scenario_capabilities(kind: Optional[str], profile: Optional[str]) -> list[str]:
    """What the interface reads of a review: its kind's capabilities, and the One Health
    template's when it extracts with it. Pure."""
    caps = set(capabilities_for(kind))
    if normalise_profile(profile) == PROFILE_ONE_HEALTH:
        caps.add(CAP_ONE_HEALTH)
    return sorted(caps)


def profile_refusal() -> str:
    """The sentence a generic review answers when asked for the One Health extraction."""
    return say("This review extracts with the common study card and its own grid: the One Health "
               "template is not part of it. The admin panel can switch it.",
               "Cette revue extrait avec la fiche d'étude commune et sa propre grille : le gabarit "
               "One Health n'en fait pas partie. Le panneau d'administration peut la basculer.")


def capability_refusal(scenario_id: str, capability: str) -> dict[str, Any]:
    """La forme d'un refus d'applicabilité.

    L'application en a déjà une (cf. api/seir.py) : `applicable: false`, un
    `reason_code` stable que l'interface traduit, et une phrase lisible. On ne lui en
    ajoute pas une deuxième. Ce n'est pas une erreur : la question posée n'appelle pas
    cette moitié de l'outil, et le dire par un 4xx ferait croire à une panne."""
    return {
        "applicable": False,
        "scenario_id": scenario_id,
        "capability": capability,
        "kind": KIND_REVIEW,
        "reason_code": "review_scenario",
        "reason": say("This scenario is a literature review: the predictive half "
                      "(candidate variables, model specification, recommended actions, "
                      "training, projection) is not on. Change its kind to open it; "
                      "nothing already produced is deleted.",
                      "Ce scénario est une revue de littérature : la moitié prédictive "
                      "(variables candidates, spécification de modèle, actions recommandées, "
                      "entraînement, projection) n'y est pas activée. Changez sa nature pour "
                      "l'ouvrir ; rien de ce qui a déjà été produit n'est supprimé."),
    }


# ── Le périmètre d'un traitement par lot sur un scénario ─────────────────────
# Un enrichissement coûte un appel de modèle PAR ARTICLE. Sur un scénario de six mille
# cinq cents références dont quatre cent soixante-sept passent le seuil, le lancer sur
# tout le scénario coûte quatorze fois le lot utile, pour la même réponse. D'où un
# périmètre explicite, et un seul endroit qui l'écrit.
SCOPES = ("all", "relevant")


def pipeline_enrich_scope() -> str:
    """La portée des étapes d'enrichissement DU PIPELINE (texte intégral, PICO,
    métadonnées), réglée par l'environnement.

    `relevant` par défaut depuis le 12 octobre 2026 (décision d'Erol) : le pipeline
    enchaîné après une recherche enrichissait TOUT le scénario (HPAI_last : 17 510
    articles, dont 1 075 pertinents), et le texte intégral, le PICO et les métadonnées des
    articles hors du sous-ensemble ne servaient à aucune extraction. La règle « toute
    extraction lit tous les articles pertinents » tient toujours : un article que le
    seuil rend pertinent plus tard reçoit son PICO du travail de fond (relevant
    seulement, lui aussi), et le panneau d'enrichissement dit ce qui reste à faire, sur
    l'une ou l'autre portée.

    `PIPELINE_ENRICH_SCOPE=all` pour tout le scénario. Une valeur illisible garde la
    portée par défaut."""
    import os
    value = (os.getenv("PIPELINE_ENRICH_SCOPE") or "relevant").strip().lower()
    return value if value in SCOPES else "relevant"


#: Up to how many relevant articles, at a threshold nobody has chosen (the default), a
#: pipeline runs its paid steps without waiting for one: the owner's decision of 30 October
#: 2026. They all waited for a chosen threshold (audit A1-06), and a new scenario stood with
#: no brief, no PICO and no full text until someone set it. Above the bound they still wait:
#: the default can take a third of a large corpus. 0 waits always.
PIPELINE_AUTO_ENRICH_DEFAULT_MAX = 1500

#: Why the paid steps wait, as the pipeline's steps say it.
ENRICH_WAIT_REASON = ("Seuil de pertinence non choisi : réglez-le, puis relancez le pipeline "
                      "ou les lots du panneau d'enrichissement")
ENRICH_UNRANKED_REASON = ("Aucun article n'a pu être scoré (les embeddings ont été refusés) : "
                          "rien n'est encore pertinent")


def pipeline_auto_enrich_max() -> int:
    """`PIPELINE_AUTO_ENRICH_MAX_ARTICLES`, `PIPELINE_AUTO_ENRICH_DEFAULT_MAX` when unset or
    unreadable, never below 0."""
    import os
    try:
        return max(0, int(os.getenv("PIPELINE_AUTO_ENRICH_MAX_ARTICLES", "")))
    except ValueError:
        return PIPELINE_AUTO_ENRICH_DEFAULT_MAX


def enrich_gate(scope: str, chosen: bool, total: int, scored: int, relevant: int,
                auto_max: int, scoring_failed: bool = False) -> dict[str, Any]:
    """Whether a pipeline's paid steps (full text, PICO, metadata, extraction, concepts,
    brief, variables, actions) run now on the `relevant` scope, and if not, why. Pure.

    - `unranked`: the scenario has articles, not one score, and its scoring failed
      (`scoring_failed`: the embeddings refused, as all through 30 October 2026, OpenAI's
      credit spent): nothing is relevant, whatever the threshold. The card said "set the
      threshold", which could not help.
    - a chosen threshold, or the scope `all`: they run.
    - not chosen: they run on the default threshold when it keeps at least one article and
      at most `auto_max` (`auto`), else they wait for a chosen one (keeping none, the default
      has nothing to give them)."""
    gate: dict[str, Any] = {"waits": False, "unranked": False, "auto": False, "reason": None,
                            "relevant": int(relevant), "scored": int(scored), "auto_max": int(auto_max)}
    if scope != "relevant":
        return gate
    if total > 0 and scored == 0 and scoring_failed:
        gate.update(waits=True, unranked=True, reason=ENRICH_UNRANKED_REASON)
    elif chosen:
        pass
    elif auto_max > 0 and 0 < relevant <= auto_max:
        gate["auto"] = True
    else:
        gate.update(waits=True, reason=ENRICH_WAIT_REASON)
    return gate


def pipeline_enrich_gate(scenario_id: str, scope: str, scoring_failed: bool = False) -> dict[str, Any]:
    """`enrich_gate` on the scenario as it stands, read in one statement (its links outside
    the duplicates: how many, how many scored, how many relevant at the threshold in force)."""
    with engine.connect() as conn:
        row = conn.execute(text(f"""
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE asn.similarity_score IS NOT NULL) AS scored,
                   COUNT(*) FILTER (WHERE {scenario_scope_sql('relevant', 'ld', 'asn')}) AS relevant,
                   {scenario_threshold_chosen_sql(':sid')} AS chosen
            FROM article_scenarios asn
            JOIN literature_document ld ON ld.id = asn.document_id
            WHERE asn.scenario_id = :sid AND {not_duplicate_sql('ld')}
        """), {"sid": scenario_id}).mappings().first()
    row = row or {}
    return enrich_gate(scope, bool(row.get("chosen")), int(row.get("total") or 0),
                       int(row.get("scored") or 0), int(row.get("relevant") or 0),
                       pipeline_auto_enrich_max(), scoring_failed)


def set_scenario_search_option(scenario_id: str, key: str, value: bool | None) -> None:
    """Record one option of the search in the scenario's filters, so that a later run makes the
    same search: `databases_only` (`databases_only`), `europepmc_full_text`
    (`searches_epmc_full_text`). None removes the key: the default applies."""
    if key not in ("databases_only", "europepmc_full_text"):
        raise ValueError(f"not a search option: {key!r}")
    with engine.begin() as conn:
        if value is None:
            conn.execute(text("UPDATE user_scenarios SET filters = filters - CAST(:k AS text) "
                              "WHERE id = :id AND jsonb_typeof(filters) = 'object'"),
                         {"id": scenario_id, "k": key})
        else:
            conn.execute(text(
                "UPDATE user_scenarios SET filters = (CASE WHEN jsonb_typeof(filters) = 'object' "
                "THEN filters ELSE '{}'::jsonb END) || jsonb_build_object(CAST(:k AS text), "
                "CAST(:v AS boolean)) WHERE id = :id"), {"id": scenario_id, "k": key, "v": bool(value)})


def set_scenario_exclude_preprints(scenario_id: str, exclude: bool) -> None:
    """Enregistre l'exclusion des préprints dans les filtres du scénario, pour qu'une
    relance refasse la même recherche. La clé n'est écrite que quand elle est vraie : une
    recherche avec préprints garde des filtres identiques à ceux d'avant cette option, et
    donc sa clé dans le cache des sources."""
    with engine.begin() as conn:
        if exclude:
            conn.execute(text(
                "UPDATE user_scenarios SET filters = (CASE WHEN jsonb_typeof(filters) = 'object' "
                "THEN filters ELSE '{}'::jsonb END) || jsonb_build_object('exclude_preprints', true) "
                "WHERE id = :id"), {"id": scenario_id})
        else:
            conn.execute(text(
                "UPDATE user_scenarios SET filters = filters - 'exclude_preprints' "
                "WHERE id = :id AND jsonb_typeof(filters) = 'object'"), {"id": scenario_id})


def scenario_threshold_sql(sid: str = ":sid") -> str:
    """Le seuil du scénario, LU DANS la requête plutôt que passé en paramètre, pour
    que le lot et le compteur qui l'annonce voient le même instantané.

    Même règle que `scenario_threshold_info` : une valeur stockée sans avoir été choisie
    (`threshold_chosen_sql`) ne compte pas, c'est le seuil de départ qui s'applique."""
    return (f"COALESCE((SELECT CASE WHEN {threshold_chosen_sql('ss')} THEN ss.similarity_threshold END"
            f" FROM scenario_settings ss WHERE ss.scenario_id = {sid}),"
            f" {DEFAULT_SIMILARITY_THRESHOLD})")


def scenario_scope_sql(scope: str, doc: str = "ld", link: str = "asn",
                       sid: str = ":sid") -> str:
    """Le prédicat d'un lot sur un scénario, à mettre dans un WHERE après la jointure.

    `all` : tout le scénario, hors doublons et hors articles écartés par un relecteur.
    Exclure ces deux-là n'est pas une restriction du périmètre, c'est la même règle que
    partout : on ne paie pas un modèle pour un doublon ni pour un article déjà écarté.

    `relevant` : le sous-ensemble pertinent, par la porte partagée ci-dessus. Les trois
    lots d'enrichissement filtraient chacun à leur façon, l'un excluant les articles
    écartés et les deux autres non."""
    if scope not in SCOPES:
        raise TwoLanguageError(f"unknown scope: {scope!r} (expected: {', '.join(SCOPES)})",
                               f"portée inconnue : {scope!r} (attendu : {', '.join(SCOPES)})")
    if scope == "relevant":
        return relevant_gate_sql(doc, link, scenario_threshold_sql(sid))
    status = screening_status_sql(doc, link)
    return f"{not_duplicate_sql(doc)} AND {status} IS DISTINCT FROM 'excluded'"


# ── Les compteurs d'articles, comptés UNE fois ───────────────────────────────
# « Combien d'articles ? » recevait des réponses différentes sur le même écran : 433
# dans le bandeau (/detail), 449 dans le titre du corpus (/corpus), 441 scorés sur 433
# (/embedding-status). Trois requêtes, trois connexions, trois instants - et en
# READ COMMITTED, deux instructions d'une MÊME connexion voient déjà deux instantanés
# différents, si bien que « scorés » pouvait dépasser « total » pendant que le pipeline
# écrivait.
#
# La règle : tous les compteurs du corpus viennent d'UNE SEULE instruction SQL. Une
# instruction, un instantané, par construction - quel que soit le niveau d'isolation et
# quoi qu'écrive le pipeline pendant ce temps. Les chiffres peuvent changer d'un appel à
# l'autre pendant une recherche, mais ils bougent ENSEMBLE et restent cohérents entre eux.
#
# Le seuil et la date de création du scénario sont lus DANS la même instruction : les
# passer en paramètres aurait rouvert la porte à deux lectures à deux instants.
def scenario_counts_sql(with_uncuttable: bool = False) -> str:
    """L'instruction unique qui compte le corpus d'un scénario. Pure : aucune
    connexion, testable hors base. Paramètres liés : `sid`, et `thr` (seuil forcé,
    NULL → le seuil en vigueur du scénario, cf. scenario_threshold_sql).

    `with_uncuttable` adds `chunkless_uncuttable`, the documents without a chunk that the
    chunker will never cut, to the same statement, so that it is counted in the same
    snapshot as `chunkless`. Only /embedding-status reads it: the other routes of a page
    open (/counts, the corpus first page) leave it out and do not pay for it.

    One statement, three readings of the scenario's links (10 December 2026). It counted the
    rows in one aggregate with a FILTER per counter: the abstract's test, which reads the
    text, ran about seven times a row, and `COUNT(DISTINCT journal)` with the correlated
    probe of the chunks kept the whole aggregate in one process. On the largest review
    (137,393 links) it took 4.7 s, at every page open. Now:

    - the main reading groups the rows by the answers of every test the counters combine (an
      abstract or none, above the threshold, the decision, the gate, a full text...) and the
      year, each test read ONCE a row, and the outer query adds the groups up, each counter
      its own FILTER over those answers. Each answer is the predicate the counter read
      before, kept with its NULL, so that a counter over the groups is the counter over the
      rows. A few thousand groups: the parallel workers aggregate them;
    - the documents without a chunk (`nc`) are an anti-join, which the workers run, where
      the correlated probe only ran in the leader. The row rule of the uncuttable ones runs
      on those few documents alone;
    - the journals (`jn`) are counted apart: as a key of the groups they made one group a
      row, and the workers could no longer aggregate.

    The three run in the same statement, hence the same snapshot."""
    status = screening_status_sql("d", "ars")
    fulltext = has_fulltext_chunk_sql("d")
    links = (f"FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id"
             f" WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}")
    chunkless = "NOT EXISTS (SELECT 1 FROM document_chunk c WHERE c.document_id = d.id)"
    uncuttable_count = (f", COUNT(*) FILTER (WHERE {title_abstract_cuttable_sql('d')} IS NOT TRUE) AS uncuttable"
                        if with_uncuttable else "")
    uncuttable_col = "(SELECT uncuttable FROM nc) AS chunkless_uncuttable," if with_uncuttable else ""
    in_range = "r.year BETWEEN 1800 AND EXTRACT(YEAR FROM CURRENT_DATE)::int"
    # Les notices sans résumé forment leur propre case : ni au-dessus, ni en dessous du
    # seuil, ni « non scorées » (leur score, s'il existe, ne lit que le titre et n'ouvre
    # pas le sous-ensemble pertinent). above + below + unscored + no_abstract = total.
    has_abs = has_abstract_sql("d")
    # From "above the threshold" to "feed the analyses", the terms of the relevance gate
    # (`relevant_gate_sql`), so the screen can say why the two differ (ISS: "1191 above the
    # threshold", "414 feed the analyses"): relevant = above_threshold - above_excluded
    # - above_rerank_cut + included_below. Excluded by a reviewer; still to screen and under
    # the cross-encoder's cut (0 while it is off); included by hand without being above.
    above = above_threshold_sql("d", "ars", "s.thr")
    undecided = undecided_sql("d", "ars")
    rthr = scenario_rerank_threshold_sql("ars.scenario_id")

    def n(cond: str | None = None) -> str:
        where = f" FILTER (WHERE {cond})" if cond else ""
        return f"COALESCE(SUM(r.n){where}, 0)::bigint"
    return f"""
        WITH s AS (
            SELECT COALESCE(CAST(:thr AS double precision),
                            {scenario_threshold_sql(':sid')}) AS thr,
                   (SELECT created_at FROM user_scenarios WHERE id = :sid) AS screated
        ),
        nc AS (SELECT COUNT(*) AS chunkless{uncuttable_count} {links} AND {chunkless}),
        jn AS (SELECT COUNT(DISTINCT d.journal) AS journals {links})
        SELECT
            MIN(r.thr)                                                        AS threshold,
            {n()}                                                             AS total,
            {n("r.above")}                                                    AS above_threshold,
            {n("r.scored AND r.below AND r.has_abs")}                         AS below_threshold,
            {n("NOT r.scored AND r.has_abs")}                                 AS unscored,
            {n("r.scored AND r.has_abs")}                                     AS scored,
            {n("NOT r.has_abs")}                                              AS no_abstract,
            {n("r.year IS NULL")}                                             AS year_unknown,
            {n("r.reranked")}                                                 AS reranked,
            {n("r.relevant")}                                                 AS relevant,
            {n("r.status = 'excluded' AND r.above")}                          AS above_excluded,
            {n("r.rerank_cut AND r.undecided AND r.above")}                   AS above_rerank_cut,
            {n("r.status = 'included' AND NOT COALESCE(r.above, FALSE)")}     AS included_below,
            {n("r.status = 'included'")}                                      AS included,
            {n("r.status = 'excluded'")}                                      AS excluded,
            {n("r.undecided")}                                                AS pending,
            {n("r.fulltext")}                                                 AS with_fulltext,
            (SELECT chunkless FROM nc)                                        AS chunkless,
            {uncuttable_col}
            {n("r.newly_fetched")}                                            AS newly_fetched,
            {n("r.from_local")}                                               AS from_local,
            COUNT(DISTINCT r.year) FILTER (WHERE {in_range})                  AS years_covered,
            (SELECT journals FROM jn)                                         AS journals_count,
            MIN(r.year) FILTER (WHERE {in_range})                             AS year_min,
            MAX(r.year) FILTER (WHERE {in_range})                             AS year_max
        FROM (
            SELECT MIN(s.thr) AS thr, COUNT(*) AS n, d.year,
                   {has_abs}                                                  AS has_abs,
                   ars.similarity_score IS NOT NULL                           AS scored,
                   ars.similarity_score < s.thr                               AS below,
                   {above}                                                    AS above,
                   ars.rerank_score IS NOT NULL                               AS reranked,
                   {relevant_gate_sql(doc='d', link='ars', thr='s.thr')}      AS relevant,
                   {status}                                                   AS status,
                   {undecided}                                                AS undecided,
                   ars.rerank_score < {rthr}                                  AS rerank_cut,
                   {fulltext}                                                 AS fulltext,
                   s.screated IS NOT NULL AND d.created_at >= s.screated      AS newly_fetched,
                   s.screated IS NULL OR d.created_at < s.screated            AS from_local
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            CROSS JOIN s
            WHERE ars.scenario_id = :sid
              AND {not_duplicate_sql('d')}
            GROUP BY 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15
        ) r
    """


_COUNT_KEYS = ("total", "above_threshold", "below_threshold", "unscored", "scored",
               "no_abstract", "year_unknown",
               "reranked", "relevant", "above_excluded", "above_rerank_cut", "included_below",
               "included", "excluded", "pending",
               "with_fulltext", "chunkless", "newly_fetched", "from_local",
               "years_covered", "journals_count")


def scenario_counts(scenario_id: str, threshold: float | None = None,
                    conn: Any = None, with_uncuttable: bool = False) -> dict[str, Any]:
    """Tous les compteurs d'articles d'un scénario, d'un seul instantané.

    Le SEUL endroit où le corpus d'un scénario est compté. Tout panneau qui affiche
    un nombre d'articles lit ce dictionnaire ; aucun n'écrit son propre COUNT, sinon
    deux chiffres du même écran se remettent à diverger.

    `with_uncuttable` (the embedding status only) adds `chunkless_uncuttable`; without
    it the key is absent, never a zero that was not counted.
    """
    params = {"sid": scenario_id, "thr": float(threshold) if threshold is not None else None}
    sql = text(scenario_counts_sql(with_uncuttable=with_uncuttable))
    keys = _COUNT_KEYS + (("chunkless_uncuttable",) if with_uncuttable else ())
    # No JIT for this statement (5 November 2026): on a 277k-link scenario PostgreSQL spent
    # 5 to 6 s compiling it before running it, on every page open (/detail, /counts, the
    # first /corpus page). LOCAL: it ends with the transaction the count runs in.
    if conn is not None:
        conn.execute(text("SET LOCAL jit = off"))
        row = conn.execute(sql, params).mappings().first()
    else:
        with engine.connect() as _c:
            _c.execute(text("SET LOCAL jit = off"))
            row = _c.execute(sql, params).mappings().first()
    out: dict[str, Any] = {k: int(row[k] or 0) for k in keys} if row else {k: 0 for k in keys}
    out["threshold"] = float(row["threshold"]) if row and row["threshold"] is not None else (
        float(threshold) if threshold is not None else DEFAULT_SIMILARITY_THRESHOLD)
    out["year_min"] = int(row["year_min"]) if row and row["year_min"] is not None else None
    out["year_max"] = int(row["year_max"]) if row and row["year_max"] is not None else None
    return out


# ── What the corpus filters count ────────────────────────────────────────────
#: The counts of `corpus_facets_sql`, in its order.
FACET_KEYS = ("total", "no_abstract", "with_fulltext", "lang_en", "lang_other", "lang_unclassified",
              "lang_detected", "relevant", "relevant_by_hand", "relevant_fulltext",
              "relevant_title_only", "excluded", "excluded_by_rule")


def corpus_facets_sql() -> str:
    """The statement that counts what the corpus filters show beside each of their values
    (api/bulk_screening.py), and what the relevant subset is made of. Pure. Bound: `sid`,
    and `thr` (a threshold being tried, NULL for the scenario's own, as `scenario_counts`).

    Its own statement, and not `scenario_counts_sql` with more columns: that one carries
    `COUNT(DISTINCT ...)` and a chunk probe per row, which keep PostgreSQL from a parallel
    plan: on a seeded copy of 280,000 links (one scenario, 100,000 more documents in the
    library), it took 7.3 s where this one takes 2 to 2.5 s, most of it the abstract test
    of `no_abstract`, which reads every abstract once. Its predicates are the shared ones (the gate,
    `has_abstract_sql`, `has_fulltext_chunk_sql`, `language_filter_sql`), so its `total`,
    `no_abstract`, `with_fulltext`, `relevant` and `excluded` are those of `scenario_counts`
    (tests/test_bulk_screening_filters.py pins it).

    The relevant subset is split by what the analyses read of each article: its full text
    when one is held (`relevant_fulltext`), its title alone for a record included by hand
    without an abstract (`relevant_title_only`), its abstract otherwise (the rest). Each
    FILTER tests its cheap column first, so that the gate, whose abstract test reads the
    whole abstract, runs again only on the few rows it decides: the three are a partition."""
    status = screening_status_sql("d", "ars")
    gate = relevant_gate_sql(doc="d", link="ars", thr="s.thr")
    fulltext = has_fulltext_chunk_sql("d")
    has_abs = has_abstract_sql("d")
    return f"""
        WITH s AS (
            SELECT COALESCE(CAST(:thr AS double precision), {scenario_threshold_sql(':sid')}) AS thr
        )
        SELECT
            MIN(s.thr)                                                        AS threshold,
            COUNT(*)                                                          AS total,
            COUNT(*) FILTER (WHERE NOT {has_abs})                             AS no_abstract,
            COUNT(*) FILTER (WHERE {fulltext})                                AS with_fulltext,
            COUNT(*) FILTER (WHERE {language_filter_sql('en')})               AS lang_en,
            COUNT(*) FILTER (WHERE {language_filter_sql('other')})            AS lang_other,
            COUNT(*) FILTER (WHERE d.language_source IS NULL)                 AS lang_unclassified,
            COUNT(*) FILTER (WHERE d.language_iso IS NOT NULL
                               AND d.language_source = 'detected')            AS lang_detected,
            COUNT(*) FILTER (WHERE {gate})                                    AS relevant,
            COUNT(*) FILTER (WHERE {status} = 'included' AND {gate})          AS relevant_by_hand,
            COUNT(*) FILTER (WHERE {fulltext} AND {gate})                     AS relevant_fulltext,
            COUNT(*) FILTER (WHERE {status} = 'included' AND NOT {fulltext}
                               AND NOT {has_abs} AND {gate})                  AS relevant_title_only,
            COUNT(*) FILTER (WHERE {status} = 'excluded')                     AS excluded,
            COUNT(*) FILTER (WHERE {status} = 'excluded'
                               AND ars.screening_batch_id IS NOT NULL)        AS excluded_by_rule
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        CROSS JOIN s
        WHERE ars.scenario_id = :sid
          AND {not_duplicate_sql('d')}
    """


def corpus_facets(scenario_id: str, threshold: float | None = None, conn: Any = None) -> dict[str, Any]:
    """`corpus_facets_sql`, read: FACET_KEYS and the threshold they were counted at. Without
    JIT: its estimate crosses `jit_above_cost` on a large scenario, and compiling its
    FILTERs cost 0.3 s of the 2.4 s it took on 280,000 links (SET LOCAL: this transaction
    only, rolled back when the connection returns to the pool)."""
    params = {"sid": scenario_id, "thr": float(threshold) if threshold is not None else None}
    if conn is not None:
        row = conn.execute(text(corpus_facets_sql()), params).mappings().first()
    else:
        with engine.connect() as _c:
            _c.execute(text("SET LOCAL jit = off"))
            row = _c.execute(text(corpus_facets_sql()), params).mappings().first()
    out: dict[str, Any] = {k: int(row[k] or 0) for k in FACET_KEYS} if row else dict.fromkeys(FACET_KEYS, 0)
    out["threshold"] = float(row["threshold"]) if row and row["threshold"] is not None else (
        float(threshold) if threshold is not None else DEFAULT_SIMILARITY_THRESHOLD)
    return out


# ── Les articles que le scoring n'a pas (encore) atteints ────────────────────
def unscored_sql(doc: str = "d", link: str = "ars") -> str:
    """Un article SANS score de similarité. La porte le compte pour 0 : il reste hors du
    sous-ensemble pertinent tant qu'il n'est pas scoré, sauf inclusion à la main.

    UNE expression, que lisent le rapport, les exports, le brief et le re-scoring
    automatique. C'est ici, et seulement ici, qu'on l'étend pour sortir de ce compte une
    catégorie d'articles qui ne peut pas devenir pertinente par son score (les notices
    sans résumé, par exemple) : `doc` est l'alias de literature_document, prêt pour cela.
    La partition de `scenario_counts` (au-dessus + en dessous + non scorés = total) ne la
    lit pas, puisqu'elle doit rester une partition.

    Les notices sans résumé en sortent : gardées au corpus, elles n'entrent jamais par leur
    score (relevant_gate_sql), seulement par une inclusion à la main ; les compter comme
    « en attente d'un score » relançait le scoring automatique pour rien et gonflait le
    compte que lisent le rapport, les exports et le brief."""
    return f"({link}.similarity_score IS NULL AND {has_abstract_sql(doc)})"


def scenario_unscored_count(scenario_id: str, conn: Any = None) -> int:
    """Combien d'articles du corpus attendent un score pour pouvoir entrer : ni doublon, ni
    décidés à la main (un exclu ne rentrera pas, un inclus est déjà dedans)."""
    status = screening_status_sql("d", "ars")
    sql = text(f"""
        SELECT COUNT(*) FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND {not_duplicate_sql('d')}
          AND {status} IS DISTINCT FROM 'excluded' AND {status} IS DISTINCT FROM 'included'
          AND {unscored_sql('d', 'ars')}
    """)
    if conn is not None:
        return int(conn.execute(sql, {"sid": scenario_id}).scalar() or 0)
    with engine.connect() as _c:
        return int(_c.execute(sql, {"sid": scenario_id}).scalar() or 0)


def threshold_provenance(scenario_id: str) -> dict[str, Any]:
    """Ce qu'un produit de la revue (brief, rapport, export) dit de son seuil : s'il a été
    choisi, et combien d'articles restent hors du sous-ensemble faute de score.

    Jamais d'erreur : une ligne de provenance qui ne peut pas être lue devient `None`
    (« inconnu »), elle ne fait pas tomber le document qu'elle accompagne."""
    try:
        return {"threshold_chosen": scenario_threshold_info(scenario_id)["chosen"],
                "unscored": scenario_unscored_count(scenario_id)}
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"threshold_provenance {scenario_id}: {e}")
        return {"threshold_chosen": None, "unscored": None}


# ── Chercher DANS un corpus ──────────────────────────────────────────────────
# Un corpus de plusieurs milliers d'articles se parcourt par pages de cent : filtrer
# la page affichée ne cherche que dans ces cent-là. La recherche est donc faite en base,
# sur les champs qu'un relecteur a en tête quand il cherche un article qu'il a vu passer :
# titre, résumé, auteurs, revue, mots-clés, DOI, PMID.
#
# Les termes sont CUMULATIFS : « dengue vaccine » ne renvoie que les articles qui portent
# les deux mots, dans n'importe quel ordre et n'importe quel champ. Une suite entre
# guillemets est cherchée telle quelle. unaccent n'étant pas garanti installé, la
# comparaison se fait en minuscules sur un texte dont les accents latins sont repliés,
# des deux côtés : « Lévy » se trouve en tapant « levy », et inversement.
_ACCENT_FROM = "àáâãäåçèéêëìíîïñòóôõöùúûüýÿ"
_ACCENT_TO = "aaaaaaceeeeiiiinooooouuuuyy"


def _corpus_haystack_sql(doc: str = "d") -> str:
    """Le texte où l'on cherche : les sept champs, en minuscules, accents repliés, puis l'ID
    LiteRev de l'article entre dièses (`#lr123#`), que seul un terme d'ID atteint
    (`corpus_search_terms`) : « LR12 » ne trouve pas LR123."""
    fields = (f"{doc}.title", f"{doc}.abstract", f"{doc}.authors", f"{doc}.journal",
              f"{doc}.keywords", f"{doc}.doi", f"{doc}.pmid")
    folded = " || ' ' || ".join(f"COALESCE({f}, '')" for f in fields)
    return (f"translate(lower({folded}), '{_ACCENT_FROM}', '{_ACCENT_TO}')"
            f" || ' #lr' || {doc}.id::text || '#'")


def corpus_search_ids_sql(params: list[str], scope_where: str) -> str:
    """Les identifiants des articles DU SCÉNARIO qui portent tous les termes, en UNE
    instruction. Pur.

    Le prédicat d'un terme replie sept champs par ligne, résumé compris. Postgres le
    chiffre comme une comparaison ordinaire et juge un LIKE très sélectif : posé dans le
    WHERE de la jointure, il pouvait donc filtrer d'abord les 494 213 articles de la
    bibliothèque, puis joindre le scénario. Sur HPAI_last (15 660 articles), « poultry
    cats » avec « Pertinents seulement » prenait 208 secondes en production, et le même
    texte sans ce filtre 8 secondes, répété dans quatre requêtes.

    Ici le texte replié n'est calculé que dans une CTE MATERIALIZED, une barrière que
    l'optimiseur ne traverse pas : elle ne contient que les liens du scénario qui passent
    déjà les filtres bon marché (`scope_where` : doublons, années, source, porte de
    pertinence), une fois par ligne et non une fois par terme. Le LIKE ne s'applique
    qu'après. L'appelant pose ensuite `d.id = ANY(...)` dans ses requêtes.

    `scope_where` lit les alias `d` (literature_document) et `ars` (article_scenarios)
    et le paramètre `:sid` ; `params` nomme les paramètres liés qui portent les termes."""
    likes = " AND ".join(f"hay LIKE :{p}" for p in params) or "TRUE"
    return f"""
        WITH scope AS MATERIALIZED (
            SELECT d.id, {_corpus_haystack_sql("d")} AS hay
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id AND ars.scenario_id = :sid
            WHERE {scope_where}
        )
        SELECT id FROM scope WHERE {likes}
    """


def corpus_search_terms(query: str, max_terms: int = 8) -> list[str]:
    """Les termes d'une recherche dans le corpus, prêts à être liés en paramètres.

    Une suite entre guillemets reste un seul terme ; sinon on coupe aux espaces. Le
    résultat est en minuscules, accents repliés, encadré de `%`. Pur."""
    import re as _re
    text_ = (query or "").strip()
    if not text_:
        return []
    terms: list[str] = []
    for phrase, word in _re.findall(r'"([^"]+)"|(\S+)', text_):
        term = (phrase or word).strip()
        if not term:
            continue
        folded = term.lower().translate(str.maketrans(_ACCENT_FROM, _ACCENT_TO))
        # Un ID LiteRev (« LR12345 », copié depuis la puce d'un article ou un export) trouve
        # cet article-là, et lui seul : il vise le `#lr12345#` de la botte de foin.
        if _re.fullmatch(r"lr\d+", folded):
            terms.append(f"%#{folded}#%")
        else:
            # LIKE : % et _ seraient des jokers ; \ est l'échappement par défaut.
            escaped = folded.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
            terms.append(f"%{escaped}%")
        if len(terms) >= max_terms:
            break
    return terms


# ── Invalidation des artefacts calculés sur le corpus pertinent ───────────────
# Clustering, réseau de similarité, carte des concepts et actions recommandées sont
# tous des FONCTIONS du sous-ensemble pertinent : ils périment dès que ce sous-ensemble
# bouge, c'est-à-dire quand le seuil change ou quand le corpus gagne des articles. Le
# brief et les variables, eux, s'invalident seuls (leur empreinte porte le seuil ET les
# identifiants des articles).
#
# UNE seule liste, parce que deux requêtes à tenir en phase ont déjà divergé : le seuil
# et la living review nettoyaient les trois visualisations mais oubliaient les actions
# recommandées, qui restaient servies indéfiniment alors qu'elles décrivaient le corpus
# précédent.
#
# La PROJECTION SEIR en fait partie. Elle est une fonction des paramètres extraits, qui
# sont eux-mêmes extraits du sous-ensemble pertinent : bouger le seuil changeait le lot
# d'articles que l'extraction lit, et la projection en cache continuait d'être servie
# telle quelle. Son invalidation ne regardait que `variables_generated_at`, donc elle ne
# voyait jamais un changement de seuil. Le commentaire du code prétendait l'inverse.
#
# Le SPEC (`variables_json`) n'y est PAS : il coûte un passage de modèle complet, et
# l'effacer sur un mouvement de curseur ferait perdre un travail que le relecteur a
# peut-être validé. Il porte sa propre empreinte (seuil + identifiants de TOUS les
# articles pertinents, depuis ctx-v9 : elle ne couvrait que les 25 premiers), et la
# génération suivante ne le réutilise tel quel que si elle n'a pas bougé ; c'est ce qu'on
# veut : ne pas détruire.
# CE QUI EST EFFACÉ, ET CE QUI EST DATÉ. La règle tient en une phrase : on efface ce qui
# se refait pour rien, on DATE ce qui se paie.
#
# Tout ce qui précède était effacé, et c'était détruire. Mesuré en production : le
# dernier article d'une revue des partenaires a reçu son score de similarité (15 033 sur
# 15 034 → 15 034), la passe de scoring a invalidé « le corpus a bougé », et le
# clustering, le graphe, la carte des concepts et les actions recommandées ont disparu
# ensemble. Une douzaine d'appels de modèle détruits par UN article, deux fois en quatre
# jours, sur deux revues ; l'onglet Visualisation restait vide et rien ne disait pourquoi.
#
# C'est la même règle que le rapport narratif a déjà obtenue : un résultat peut être
# vieux, il ne doit jamais disparaître. Elle s'applique ici à tout ce qui coûte un appel,
# et la classe de coût est déjà déclarée, résultat par résultat, dans `api/outputs.py`.
FREE_CACHE_RESET = """
    knowledge_graph_json = NULL, kg_generated_at = NULL,
    seir_projection_json = NULL, seir_projection_generated_at = NULL,
    evidence_brief_json = NULL, evidence_brief_at = NULL,
    concept_graph_json = NULL, concept_graph_generated_at = NULL
"""
# Ces quatre-là ne coûtent rien à refaire (pgvector et du SQL), et leur onglet les
# recalcule tout seul en les trouvant absents : les effacer, c'est les rafraîchir.
#
# La CARTE DES CONCEPTS en fait partie depuis le 6 novembre 2026. Ce qu'elle coûte, une
# annotation par article, est rangé SUR L'ARTICLE (`concepts_json`) et n'est jamais
# effacé ; la carte n'est qu'un comptage de ces annotations, refait en SQL et en Python
# sans appel au modèle (`_compute_concept_graph`). Gardée et datée comme un résultat
# payé, elle était servie « périmée » après chaque mouvement du seuil, et son bouton de
# reconstruction lançait la passe payante pour refaire un comptage gratuit.
#
# Le CLUSTERING (un résumé écrit par groupe) et les ACTIONS RECOMMANDÉES (un appel) sont
# gardés et datés : `corpus_moved_at`
# ci-dessous porte la date du dernier mouvement, le panneau de complétude les dit « plus
# vieux que le corpus », et leur propre onglet le dit aussi, sans quoi on servirait
# l'ancien corpus en le présentant comme l'actuel - ce qui serait pire que de l'effacer.
#
# `evidence_brief_llm_json` (le rapport narratif) et `variables_json` (la spec) ne sont
# dans aucune des deux listes : ils portent leur propre empreinte et se datent eux-mêmes.


# ── Ce qui date le corpus : un article qui change de côté de la porte ─────────
# UNE règle pour tous les chemins qui écrivent `corpus_moved_at` : le sous-ensemble
# pertinent a bougé quand un article y est entré ou en est sorti (un score qui passe la
# porte dans un sens ou dans l'autre, une décision qui change l'article de côté, un lien
# posé ou retiré à l'intérieur), ou quand le seuil a été réglé. Un lien qui arrive hors
# de la porte, un score qui bouge sans la franchir, une décision réenregistrée ne datent
# rien. Ils dataient tout : la recherche comparait l'ensemble BRUT des liens et le scoring
# comptait chaque premier score, si bien que deux cents liens arrivés sous le seuil
# rendaient « périmés » le clustering, la carte des concepts, les actions, le rapport et
# les variables, et le panneau proposait de les repayer (audit A3-18, revue de WP-13).
#
# Entre les deux, l'ORDRE : un article qui reste dans la porte mais y change de place (une
# inclusion à la main le met en tête, un score bouge sans franchir le seuil) ne date rien,
# mais efface les caches gratuits que l'ordre décide (`mark_corpus_reordered`). Et la date
# s'écrit DANS la transaction de l'écriture qui a fait bouger la porte, jamais après elle :
# un redémarrage entre les deux gardait le mouvement et perdait la date.
#
# Chaque écriture ne date que SON mouvement, lu sur les lignes qu'elle écrit, jamais sur le
# sous-ensemble entier comparé à une empreinte relevée avant elle : une recherche relevait
# la sienne à son départ, et son gel, des minutes plus tard, datait comme le sien ce qu'une
# décision avait déplacé et daté entre-temps. Les actions payées dans l'intervalle
# lisaient « périmées » sans qu'un article ait bougé depuis (revue de WP-13).
#
# Ce qu'une écriture a fait, du plus faible au plus fort : rien, l'ordre, le contenu.
# Rangés, pour qu'une boucle de décisions garde le plus fort (`max`) et le marque UNE fois
# après elle (`mark_corpus_change`).
CORPUS_KEPT, CORPUS_REORDERED, CORPUS_MOVED = 0, 1, 2


def corpus_change(crossed, reordered=0) -> int:
    """Ce que disent les deux comptes d'une écriture : des articles qui ont franchi la
    porte (`crossed`), ou des articles restés dedans dont la place dans l'ordre de
    pertinence a changé (`reordered`). Pur."""
    if crossed:
        return CORPUS_MOVED
    return CORPUS_REORDERED if reordered else CORPUS_KEPT


def in_gate_sql(link: str = "ars", thr: str | None = None) -> str:
    """« Cet article est DANS le sous-ensemble pertinent de son scénario », lu sur la seule
    ligne de lien `link` (article_scenarios) : la porte (`relevant_gate_sql`) avec son
    document, au seuil EN VIGUEUR du scénario de la ligne, lu dans la requête (ou `thr`,
    un paramètre lié qui porte déjà ce seuil). Se pose avant une écriture (un SELECT, ou la
    ligne telle qu'une instruction l'a trouvée) et après (son RETURNING) : un article dont
    la réponse change a changé de côté. VRAI ou FAUX, jamais NULL. Pur."""
    t = thr if thr is not None else scenario_threshold_sql(f"{link}.scenario_id")
    return (f"EXISTS (SELECT 1 FROM literature_document _gd WHERE _gd.id = {link}.document_id"
            f" AND {relevant_gate_sql('_gd', link, t)})")


def relevant_ids_among(conn, scenario_id: str, ids, *, quiet: bool = False) -> set[int] | None:
    """Ceux des articles `ids` du scénario qui sont DANS la porte, à cet instant de la
    transaction `conn`. Lu avant puis après une écriture sur ces lignes : la différence
    symétrique, ce sont les articles qui ont changé de côté. Deux lectures indexées sur
    les seules lignes écrites, et non un balayage du corpus.

    `quiet` : sous un point de sauvegarde, pour une écriture que sa date ne doit jamais
    défaire (la dédup d'une recherche) : une porte illisible rend None, journalisé, et la
    transaction de l'appelant continue."""
    ids = sorted({int(i) for i in (ids or [])})
    if not ids:
        return set()
    sql = text(f"""
        SELECT ars.document_id FROM article_scenarios ars
        WHERE ars.scenario_id = :sid AND ars.document_id = ANY(CAST(:ids AS bigint[]))
          AND {in_gate_sql('ars')}
    """)
    if not quiet:
        return {int(x) for x in conn.execute(sql, {"sid": scenario_id, "ids": ids}).scalars().all()}
    try:
        with conn.begin_nested():
            return {int(x) for x in conn.execute(sql, {"sid": scenario_id, "ids": ids}).scalars().all()}
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"relevant_ids_among {scenario_id}: porte illisible ({e})")
        return None


def gate_rows_written(conn, write_sql: str, params: dict) -> int | None:
    """Exécute, dans la transaction `conn`, une écriture EN BLOC de liens (`write_sql` : un
    INSERT ou un DELETE sur article_scenarios, sans RETURNING, le scénario lié en `:sid`)
    et rend combien des lignes qu'ELLE a posées ou retirées sont DANS la porte
    (`in_gate_sql`) : un lien posé dedans y fait entrer un article, un lien retiré de
    dedans l'en fait sortir.

    La porte est lue sur les lignes de l'instruction même (son RETURNING : la ligne
    retirée telle qu'elle était), et non sur le sous-ensemble entier comparé à une
    empreinte d'avant : une recherche relevait la sienne à son départ, et son gel, des
    minutes plus tard, datait comme le sien le mouvement qu'une décision avait fait et
    daté pendant la fédération (revue de WP-13). Ce que d'autres écrivent pendant ce
    temps n'entre pas dans ce compte.

    Une porte illisible (un schéma incomplet) ne bloque pas l'écriture : elle est faite
    sans elle, hors du point de sauvegarde, et la réponse est None, que l'appelant date
    faute de pouvoir dire que rien n'a bougé."""
    try:
        with conn.begin_nested():
            return int(conn.execute(text(
                f"WITH w AS ({write_sql} RETURNING *) SELECT COUNT(*) FROM w"
                f" WHERE {in_gate_sql('w', scenario_threshold_sql(':sid'))}"), params).scalar() or 0)
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"gate_rows_written {params.get('sid')}: porte illisible, écrit sans elle ({e})")
    conn.execute(text(write_sql), params)
    return None


def mark_corpus_moved(conn, scenario_id: str) -> None:
    """LE SOUS-ENSEMBLE PERTINENT A BOUGÉ. Dans la transaction de l'appelant : la date du
    mouvement est écrite, ce qui se refait pour rien est effacé, ce qui se paie est gardé.

    Appelée par les chemins qui déplacent la porte, et seulement quand elle a bougé (la
    règle ci-dessus) : le seuil, le scoring sémantique, le cross-encoder, la recherche, la
    reconstruction du corpus, un découpage, une décision de relecture, un ajout à la main
    et la veille. Un seul article qui change de côté suffit, et c'est juste : une carte
    calculée sur l'ensemble d'avant décrit l'ensemble d'avant.

    `corpus_moved_at` est la seule chose qui reste de l'ancien effacement total. Elle est
    nécessaire parce qu'aucune des dates que le panneau de complétude regardait ne bouge
    quand un score est écrit : ni la date du lien, ni celle de la décision, ni celle du
    seuil. Sans elle, un résultat payé serait servi comme neuf après un mouvement que
    personne n'a vu passer.

    La copie EN MÉMOIRE du dernier clustering est oubliée : `/clustering` la sert quand la
    base n'a rien, si bien qu'un cache vidé renaissait de là (la même résurrection que
    l'ancienne copie /tmp, cf. _persist_clustering_result). Sans ligne de réglages, il n'y
    a rien à dater : l'INSERT en crée une, sinon le mouvement serait perdu."""
    conn.execute(text(f"""
        INSERT INTO scenario_settings (scenario_id, corpus_moved_at, updated_at)
        VALUES (:sid, NOW(), NOW())
        ON CONFLICT (scenario_id) DO UPDATE
        SET corpus_moved_at = NOW(), {FREE_CACHE_RESET}
    """), {"sid": scenario_id})
    try:
        from .clustering import _forget_clustering_result   # lazy: clustering se charge après
        _forget_clustering_result(scenario_id)
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"mark_corpus_moved {scenario_id}: {e}")


def mark_corpus_reordered(conn, scenario_id: str) -> None:
    """L'ORDRE DU SOUS-ENSEMBLE PERTINENT A CHANGÉ, PAS SON CONTENU. Dans la transaction de
    l'appelant : les caches gratuits sont effacés (FREE_CACHE_RESET), rien n'est daté.

    Une inclusion à la main met l'article en tête de l'ordre de pertinence
    (`relevance_order_sql`), un retour à « en attente » l'en retire, un score qui bouge sans
    franchir le seuil le déplace dans la file : aucun article n'entre ni ne sort, mais les
    projections plafonnées tirent leurs articles dans cet ordre, le graphe de similarité
    ses 400 premiers, le portrait ses quinze. Dater ces mouvements rendait « périmés » les
    résultats payés (audit A3-18) ; les ignorer laissait le graphe en cache, qui vit 30
    jours, servi comme à jour sans l'article que le relecteur venait d'inclure (revue de
    WP-13). Ce qui se refait pour rien est donc effacé. Ce qui se paie (le clustering et sa
    copie en mémoire, la carte des concepts, les actions) n'est ni effacé ni daté : le
    sous-ensemble qu'il décrit n'a pas bougé, et le clustering dit combien d'articles son
    plafond laisse hors de la carte."""
    conn.execute(text(f"UPDATE scenario_settings SET {FREE_CACHE_RESET} WHERE scenario_id = :sid"),
                 {"sid": scenario_id})


def mark_corpus_change(conn, scenario_id: str, change: int, *, quiet: bool = False) -> None:
    """Marque, dans la transaction de l'appelant, ce qu'une écriture a fait au sous-ensemble
    pertinent (`corpus_change`) : son contenu (`mark_corpus_moved`), son seul ordre
    (`mark_corpus_reordered`), ou rien.

    `quiet` : sous un point de sauvegarde, pour les écritures dont la marque ne doit jamais
    défaire le travail (un lot de scores) : une erreur est journalisée, et l'écriture
    qu'elle accompagne est validée quand même."""
    if change not in (CORPUS_MOVED, CORPUS_REORDERED):
        return
    mark = mark_corpus_moved if change == CORPUS_MOVED else mark_corpus_reordered
    if not quiet:
        mark(conn, scenario_id)
        return
    try:
        with conn.begin_nested():
            mark(conn, scenario_id)
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"mark_corpus_change {scenario_id}: corpus non marqué ({e})")


def date_own_move(conn, scenario_id: str, moved: bool, undated: list | None = None) -> bool:
    """Date, DANS la transaction `conn` d'une écriture en bloc de l'appartenance (le gel
    d'une recherche, sa dédup, les liens qu'elle pose en route, une reconstruction), le
    mouvement que CETTE écriture a fait au sous-ensemble pertinent : `moved`, lu sur ses
    propres lignes (`gate_rows_written`, `relevant_ids_among`).

    Dans la transaction, et non après elle : une recherche datait le corpus au bout de son
    assemblage, des dizaines de secondes après le gel sur un gros scénario, et un
    déploiement qui redémarrait l'API entre les deux gardait le gel sans la date. La
    recherche relancée ne voyait plus rien bouger, et les articles pertinents retirés
    restaient décrits par des résultats lus « à jour » (revue de WP-13). L'écriture et sa
    date sont validées ensemble, ou pas du tout.

    Sous un point de sauvegarde : une erreur est journalisée, ne défait pas l'écriture
    qu'elle accompagne (jamais bloquant), et passe le témoin `undated` à [True], pour que
    le filet (`date_left_undated`) date ce mouvement-là, et lui seul. Renvoie si le corpus
    a été daté."""
    if not moved:
        return False
    try:
        with conn.begin_nested():
            mark_corpus_moved(conn, scenario_id)
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"date_own_move {scenario_id}: corpus non daté ({e})")
        if undated is not None:
            undated[0] = True
        return False
    logger.info(f"Corpus {scenario_id} daté comme déplacé par une écriture en bloc")
    return True


def date_left_undated(scenario_id: str, undated: list) -> bool:
    """LE FILET des écritures en bloc d'une recherche ou d'une reconstruction : date, dans
    sa propre transaction, le mouvement qu'une d'elles a fait sans pouvoir le dater
    (`date_own_move` a échoué, le témoin `undated` vaut [True]), et rien d'autre.

    Il comparait l'empreinte du sous-ensemble pertinent à celle relevée au départ de la
    recherche, et datait donc aussi ce que d'autres avaient déplacé, et déjà daté, pendant
    la fédération : une inclusion à la main, un score qui franchit le seuil (revue de
    WP-13). Jamais bloquant ; renvoie si le corpus a été daté."""
    if not (undated and undated[0]):
        return False
    try:
        with engine.begin() as c:
            mark_corpus_moved(c, scenario_id)
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"date_left_undated {scenario_id}: corpus non daté ({e})")
        return False
    undated[0] = False
    return True


def corpus_moved_at(conn, scenario_id: str):
    """La date du dernier mouvement du sous-ensemble pertinent, ou None. Ce qu'un onglet
    compare à la date de son propre résultat pour savoir s'il sert du vieux."""
    row = conn.execute(text(
        "SELECT corpus_moved_at FROM scenario_settings WHERE scenario_id = :sid"
    ), {"sid": scenario_id}).mappings().first()
    return row["corpus_moved_at"] if row else None


def is_stale(built_at, moved_at) -> bool:
    """Un résultat construit AVANT le dernier mouvement du corpus. PURE, et tolérante aux
    deux fuseaux : les dates de cette base ont été posées par une dizaine de migrations
    sur quatre ans, et deux d'entre elles ne s'accordent pas (cf. `_naive` dans
    api/outputs.py, et le HTTP 500 que leur comparaison a coûté)."""
    def _n(t):
        if not isinstance(t, _dt.datetime):
            return None
        return t.replace(tzinfo=None) if t.tzinfo is not None else t

    b, m = _n(built_at), _n(moved_at)
    return bool(b and m and b < m)


# ── Ce qu'un scénario laisse derrière lui, et le travail qui tourne encore pour lui ──
#: Chaque table qui garde des lignes pour UN scénario, par sa colonne `scenario_id`. La
#: suppression d'un scénario et la purge des recherches en double lisent cette liste, et
#: elle seule : la route DELETE nettoyait quatre tables, la purge cinq, et dix autres
#: gardaient des lignes sans parent pour toujours, réglages du scoring, curseurs de
#: reprise, relecteurs, échantillon d'audit, imports de décisions, abonnements aux
#: alertes (audit A4-19). Une table nouvelle qui porte un `scenario_id` s'ajoute ici :
#: `tests/test_a_deleted_scenario_leaves_nothing.py` compare la liste aux CREATE TABLE
#: du paquet.
SCENARIO_CHILD_TABLES = (
    "article_scenarios",
    "scenario_settings",
    "scenario_question",
    "scenario_model_dataset",
    "scenario_model_run",
    "scenario_score_pass",
    "source_fetch_cursor",
    "search_returned_docs",
    # The searches, the duplicates removed and the files imported (api/search_history.py).
    "search_run_log",
    "scenario_dedup_log",
    "scenario_import",
    "scenario_additions",
    "scenario_decision_import",
    "scenario_learning",
    "scenario_reviewer",
    "double_blind_audit",
    "double_blind_suggested",
    # The full-text votes of the double blind (api/fulltext_stage.py).
    "fulltext_screening",
    # The journal of the screening and the briefs replaced (api/decision_log.py).
    "screening_event",
    "evidence_brief_version",
    # The frozen versions of the living review (api/review_versions.py).
    "review_version",
    "alert_subscriptions",
    "situation_report_scenarios",
    # The review's members and its invitations (api/members.py).
    "scenario_members",
    "scenario_invitations",
    # Les décisions sur les observations extraites, propres au scénario depuis le
    # 4 novembre 2026 (api/extraction_review.py) : elles partent avec lui.
    "extraction_review",
    # L'évaluation du risque de biais de chaque étude incluse, jugement humain compris
    # (api/risk_of_bias.py) : elle appartient à la revue et part avec elle.
    "risk_of_bias",
    # Le journal des liens déplacés par la fusion titre + DOI (schema_boot,
    # merge_title_doi_duplicates) : sans le scénario, rien n'est à remettre.
    "document_merge_link_log",
    # The bulk exclusions by a rule, and what each link said before (api/bulk_screening.py).
    "screening_bulk_action",
    "screening_bulk_prior",
    # The concepts a reviewer merged as synonyms for this scenario (api/concept_table.py).
    "scenario_concept_synonyms",
    # The nearest neighbours of each article, the set each graph was built on, and the
    # reviewer's word on a pair of near-duplicates (api/neighbours.py).
    "article_neighbours",
    "article_neighbours_state",
    "duplicate_pair_decision",
    # The daily runs of the schedule for this scenario (its living review, its model's
    # monitor), and the stored monitors of its model (api/scheduled_jobs.py, model_training).
    "scheduled_job_run",
    "model_monitor_runs",
    # A forecast's questions tied to this review, and the versions of their answers read from
    # it (api/forecasts.py): without the review, the question waits for another.
    "forecast_questions",
    "forecast_question_versions",
    # The review's own extraction template; the papers read with it go with it (ON DELETE CASCADE).
    "extraction_templates",
)


def delete_scenario_children(conn, scenario_ids) -> dict[str, int]:
    """Supprime, dans la transaction de l'appelant, les lignes de ces scénarios dans chaque
    table de SCENARIO_CHILD_TABLES. Chaque table dans son point de sauvegarde : une table
    absente de cette base (une version plus ancienne, une base de test) est passée sans
    annuler les autres. Renvoie {table: lignes supprimées}."""
    ids = sorted({str(s) for s in (scenario_ids or []) if s})
    out: dict[str, int] = {}
    if not ids:
        return out
    for table in SCENARIO_CHILD_TABLES:
        try:
            with conn.begin_nested():
                n = conn.execute(text(f"DELETE FROM {table} WHERE scenario_id = ANY(CAST(:ids AS text[]))"),
                                 {"ids": ids}).rowcount
            out[table] = int(n or 0)
        except Exception as e:                               # noqa: BLE001 - table absente selon la version
            logger.debug(f"delete_scenario_children {table}: {e}")
    return out


# ── La copie d'un scénario : ce qui la suit, et ce qui reste au relecteur ───────────
# Two reviewers with different needs work on the same search (the ISS team's request of
# 5 November 2026: the articles of task T4.5 are not those of T2.4). A copy is a new scenario
# with the same article set and scores, usable at once: nothing is searched, embedded or paid
# again. What a reviewer DID (decisions, reasons, double-blind votes, extraction reviews)
# stays theirs unless the copy asks for it; what the original COMPUTED from its own subset
# (briefs, clustering, models, the assistant's answers) is left absent, and the copy computes
# its own. The facts cached on the article row (`pico_json`, `concepts_json`, the extraction)
# are shared anyway. Each rule below says which, table by table and column by column, and
# `tests/test_a_scenario_can_be_duplicated.py` fails on a table or a column nobody decided.

#: What a copy does with the rows of each table of SCENARIO_CHILD_TABLES: "always" copies
#: them, "decisions" only when the copy asks for the screening decisions, "never" leaves the
#: copy without; "links" and "settings" are copied column by column (the two plans below).
SCENARIO_COPY_PLAN: dict[str, str] = {
    "article_scenarios": "links",
    "scenario_settings": "settings",
    # Which question the copied scores answer: without it the copy would score them again.
    "scenario_score_pass": "always",
    # Where a source cut by its budget stopped: the copy holds what was read up to there.
    "source_fetch_cursor": "always",
    # What the databases returned for the search, read with the cursors above.
    "search_returned_docs": "always",
    # The articles added by hand belong to the article set (and no search removes them).
    "scenario_additions": "always",
    # How that article set was found: the searches, the duplicates removed, the files imported.
    "search_run_log": "always",
    "scenario_dedup_log": "always",
    "scenario_import": "always",
    # The field reports linked to the scenario, like its articles.
    "situation_report_scenarios": "always",
    # The double-blind reviewers, their audit sample and suggestions, the screening model
    # learnt from the decisions, and the reviews of extracted observations: a reviewer's work.
    "scenario_reviewer": "decisions",
    "double_blind_audit": "decisions",
    "double_blind_suggested": "decisions",
    "scenario_learning": "decisions",
    "extraction_review": "decisions",
    # L'évaluation du risque de biais : le jugement d'un relecteur sur chaque étude,
    # qui suit la copie comme les autres décisions (api/risk_of_bias.py).
    "risk_of_bias": "decisions",
    # The original's history: an import's undo would act on the copy as if it had imported.
    "scenario_decision_import": "never",
    # The assistant's questions and answers, the datasets and models (files under the
    # original's folder): outputs of the original, which the copy produces for itself.
    "scenario_question": "never",
    "scenario_model_dataset": "never",
    "scenario_model_run": "never",
    # A person's email subscription to the original's alerts.
    "alert_subscriptions": "never",
    # A copy is its maker's own review: the original's members and invitations stay with it.
    "scenario_members": "never",
    "scenario_invitations": "never",
    # The undo journal of a title + DOI merge: the copy's links are already the merged ones.
    "document_merge_link_log": "never",
    # A bulk exclusion's batch and the prior state it can restore are the original's own
    # undo history: a copy taking the decisions gets the decisions, not that history.
    # The full-text stage's votes and settlements: a reviewer's work, like the first stage's.
    "fulltext_screening": "decisions",
    # How the decisions came about goes with them; the briefs replaced are the original's.
    "screening_event": "decisions",
    "evidence_brief_version": "never",
    "screening_bulk_action": "never",
    "screening_bulk_prior": "never",
    # The synonyms a reviewer merged (dengue / DENV as one concept): a reviewer's editorial
    # work on this review, like the double-blind reviewers and the learnt screening model,
    # so a copy takes them with the decisions and starts without them otherwise.
    "scenario_concept_synonyms": "decisions",
    # The nearest neighbours: free to compute again (SQL over the embeddings), and the copy
    # computes its own on its first read. A reviewer's word on a pair of near-duplicates is
    # a decision, and follows the decisions.
    "article_neighbours": "never",
    "article_neighbours_state": "never",
    "duplicate_pair_decision": "decisions",
    # The original's daily runs and the monitors of its model: its history, not the copy's,
    # which has no model yet and is reviewed by the schedule under its own name.
    "scheduled_job_run": "never",
    "model_monitor_runs": "never",
    # A forecast is tied to the review it chose, not to a copy of it (api/forecasts.py).
    "forecast_questions": "never",
    "forecast_question_versions": "never",
    # The original's extraction template and the papers read with it: the copy uploads its own
    # template (its file is the original's file, filled for the original's papers).
    "extraction_templates": "never",
    # The versions the original froze and published: its history, not the copy's.
    "review_version": "never",
}

#: The columns of a link (`article_scenarios`): "always" the article set and its scores,
#: "decisions" a reviewer's work, "never" what the original computed (its clustering).
ARTICLE_LINK_COPY: dict[str, str] = {
    "scenario_id": "key",
    "document_id": "always", "similarity_score": "always", "rerank_score": "always",
    "assigned_at": "always", "score_attempts": "always", "score_failed_reason": "always",
    "cluster_id": "never", "cluster_label": "never",
    "screening_status": "decisions", "screening_reason": "decisions", "screening_notes": "decisions",
    # The batch that excluded a link by rule: an undo handle of the original scenario only.
    "screening_batch_id": "never",
    "screened_at": "decisions", "screened_by": "decisions",
    "prior_screening_status": "decisions", "prior_screening_reason": "decisions",
    "reviewer_1_status": "decisions", "reviewer_1_reason": "decisions", "reviewer_1_by": "decisions",
    "reviewer_1_decided_at": "decisions", "reviewer_1_changes": "decisions",
    "reviewer_2_status": "decisions", "reviewer_2_reason": "decisions", "reviewer_2_by": "decisions",
    "reviewer_2_decided_at": "decisions", "reviewer_2_changes": "decisions",
    "kappa_resolved": "decisions", "kappa_final_status": "decisions",
    "reviewer_1_first_status": "decisions", "reviewer_2_first_status": "decisions",
    # Learnt from the decisions (api/learning.py): it follows them.
    "learned_score": "decisions",
}

#: The columns of `scenario_settings`: "always" what a person chose (thresholds, audit
#: sample, codebook, observed series) and the state of the copied scores, "now" the date the
#: copy's relevant subset came into being, "never" the derived outputs and the extraction
#: passes of the original, absent as in a new scenario (each tab computes them when it finds
#: them absent, the paid ones when asked).
SCENARIO_SETTINGS_COPY: dict[str, str] = {
    "scenario_id": "key",
    "similarity_threshold": "always", "similarity_threshold_set_at": "always",
    "similarity_threshold_set_by": "always",
    "rerank_threshold": "always", "double_blind_below_sample": "always",
    "scores_question_sha": "always", "scores_stale_since": "always",
    "codebook_json": "always", "codebook_by": "always", "seir_observed_json": "always",
    "analysis_json": "always",
    "corpus_moved_at": "now", "updated_at": "now",
    "evidence_brief_json": "never", "evidence_brief_at": "never", "brief_generated_at": "never",
    "evidence_brief_llm_json": "never",
    "variables_json": "never", "variables_validated": "never", "variables_generated_at": "never",
    "variables_confirmed_at": "never", "variables_proposal_json": "never",
    "proposal_generated_at": "never", "variables_lang": "never", "variables_i18n": "never",
    "spec_decided_by": "never", "spec_decision": "never", "spec_decided_at": "never",
    "recommended_actions_json": "never", "actions_generated_at": "never",
    "recommended_actions_lang": "never",
    "clustering_json": "never", "clustering_generated_at": "never",
    "knowledge_graph_json": "never", "kg_generated_at": "never",
    "concept_graph_json": "never", "concept_graph_generated_at": "never",
    "seir_projection_json": "never", "seir_projection_generated_at": "never",
    # The original's extraction passes: dated, they make the background follow-up start
    # extractions nobody asked for in the copy (pipeline.follow_up_fulltext_errors).
    "extraction_started_at": "never", "extraction_finished_at": "never",
    # A pending extraction request is the original reviewer's: the copy starts with none.
    "extraction_request": "never",
    # Likewise for a pending concept annotation request.
    "concept_request": "never",
    # Likewise for a pending study card pass.
    "study_card_request": "never",
    "rob_request": "never",
    # "The threshold is the screening": a screening decision of the original reviewer, over
    # the whole subset. It follows the decisions, copied with them or not at all.
    "screening_by_threshold_at": "decisions", "screening_by_threshold_by": "decisions",
}


def live_columns(conn, table: str) -> list[tuple[str, bool]]:
    """(column, generated) for each column of `table` in this database, in order: generated is
    a serial or identity column, which an INSERT leaves to the database."""
    return [(str(r[0]), bool(r[1])) for r in conn.execute(text(
        "SELECT column_name, (left(COALESCE(column_default, ''), 8) = 'nextval(' OR is_identity = 'YES') "
        "FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = :t "
        "ORDER BY ordinal_position"), {"t": table}).all()]


def _copy_by_plan(conn, table: str, plan: dict[str, str] | None, keep: frozenset[str],
                  src: str, dst: str) -> int:
    """INSERT ... SELECT of the rows of `src` in `table` as rows of `dst`, one statement: the
    columns whose rule is in `keep` (every column that is not generated when `plan` is None),
    `scenario_id` set to `dst`, "now" columns to NOW(). A column the plan does not name is
    left to its default, and said in the log."""
    names, values = [], []
    for col, generated in live_columns(conn, table):
        rule = "always" if plan is None and not generated else (plan or {}).get(col)
        if col == "scenario_id":
            names.append(col)
            values.append(":dst")
        elif rule == "now":
            names.append(col)
            values.append("NOW()")
        elif rule in keep:
            names.append(col)
            values.append(f'"{col}"')
        elif rule is None and plan is not None:
            logger.warning(f"copy of {src}: {table}.{col} is in no copy plan, left to its default")
    cols = ", ".join(f'"{c}"' for c in names)
    return int(conn.execute(text(
        f"INSERT INTO {table} ({cols}) SELECT {', '.join(values)} FROM {table} WHERE scenario_id = :src"),
        {"src": src, "dst": dst}).rowcount or 0)


def copy_scenario_children(conn, src: str, dst: str, *, decisions: bool) -> dict[str, int]:
    """Copies, in the caller's transaction, the rows of scenario `src` that SCENARIO_COPY_PLAN
    gives a copy, as rows of the new scenario `dst`: one INSERT ... SELECT per table, whatever
    the number of links (a scenario holds up to 450,000). `decisions`: the reviewer's work
    too. A table this database does not have is passed over. Every copy gets a settings row,
    dated now (`corpus_moved_at`). Returns {table: rows copied}."""
    keep = frozenset({"always", "decisions"} if decisions else {"always"})
    out: dict[str, int] = {}
    for table, rule in SCENARIO_COPY_PLAN.items():
        if rule == "never" or (rule == "decisions" and not decisions):
            continue
        if conn.execute(text("SELECT to_regclass(:t)"), {"t": table}).scalar() is None:
            continue
        if rule == "links":
            out[table] = _copy_by_plan(conn, table, ARTICLE_LINK_COPY, keep, src, dst)
        elif rule == "settings":
            out[table] = _copy_by_plan(conn, table, SCENARIO_SETTINGS_COPY, keep, src, dst)
            if not out[table]:
                conn.execute(text("INSERT INTO scenario_settings (scenario_id, corpus_moved_at, updated_at) "
                                  "VALUES (:dst, NOW(), NOW())"), {"dst": dst})
        else:
            out[table] = _copy_by_plan(conn, table, None, keep, src, dst)
    return out


class ScenarioDeleted(Exception):
    """Le scénario a été supprimé pendant que ce travail tournait pour lui : le travail
    s'arrête à sa prochaine étape au lieu d'écrire pour un scénario qui n'existe plus."""


#: Les scénarios supprimés par CE processus, et quand. Le pipeline et la recherche le
#: lisent à chaque étape (`scenario_deleted`) et s'arrêtent ; ils continuaient d'écrire
#: des liens, des réglages et des scores pour un scénario disparu (audit A4-19). Un autre
#: processus de l'API le voit par la base : la ligne du scénario n'existe plus. Les
#: identifiants sont tirés au hasard et jamais réutilisés : une suppression validée n'a
#: pas à effacer l'entrée. Une suppression qui échoue, si (`unmark_scenario_deleted`).
_DELETED_SCENARIOS: dict[str, float] = {}


def mark_scenario_deleted(scenario_id: str) -> None:
    import time
    _DELETED_SCENARIOS[str(scenario_id)] = time.time()


def unmark_scenario_deleted(scenario_id: str) -> None:
    """La suppression n'a pas eu lieu (sa transaction a échoué) : le scénario existe
    toujours. Le drapeau resté levé jusqu'au redémarrage arrêtait chaque pipeline et
    chaque recherche lancés pour lui, sans rien lier."""
    _DELETED_SCENARIOS.pop(str(scenario_id), None)


def scenario_deleted(scenario_id: str) -> bool:
    """Ce processus a supprimé ce scénario. Une lecture de dict, assez légère pour être
    faite à chaque page d'une source et à chaque tic du pipeline."""
    return str(scenario_id) in _DELETED_SCENARIOS


def scenario_row_exists(scenario_id: str, conn=None) -> bool:
    """La ligne du scénario existe encore. Une panne de la base répond « oui » : on ne
    déclare pas un scénario supprimé sur une erreur de connexion."""
    try:
        if conn is not None:
            return conn.execute(text("SELECT 1 FROM user_scenarios WHERE id = :sid"),
                                {"sid": scenario_id}).first() is not None
        with engine.connect() as c:
            return c.execute(text("SELECT 1 FROM user_scenarios WHERE id = :sid"),
                             {"sid": scenario_id}).first() is not None
    except Exception as e:                                   # noqa: BLE001
        logger.warning(f"scenario_row_exists {scenario_id}: {e}")
        return True


def clean_after_deleted_scenario(scenario_id: str) -> dict[str, int]:
    """Ce qu'un travail encore en cours a réécrit après la suppression (un réglage qu'un
    mouvement du corpus recrée, un lien, un score), supprimé à son tour. Seulement quand la
    ligne du scénario n'existe plus : jamais les lignes d'un scénario vivant."""
    try:
        with engine.begin() as conn:
            if scenario_row_exists(scenario_id, conn=conn):
                return {}
            return delete_scenario_children(conn, [scenario_id])
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"clean_after_deleted_scenario {scenario_id}: {e}")
        return {}
