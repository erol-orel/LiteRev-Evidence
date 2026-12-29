"""Evidence briefs: structured, LLM-generated, PDF.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import hashlib
from typing import Any, Callable

from fastapi import Depends, Query
from sqlalchemy import text

from .core import (GENERATION_JOB_STALE_S, _job_beat, _job_is_active, _msg, app, engine, logger,
                   require_api_key, require_api_key_if_refresh, register_job_registry, say)
from .documents import _GRADE_LEVEL_CASE, _STUDY_DESIGN_CASE, _llm_lang_directive
from .notices import notices_for
from .scenario_store import (_get_scenario_name, _get_scenario_threshold, _get_user_scenario_or_404,
                             has_fulltext_chunk_sql, relevance_order_sql, relevant_gate_sql,
                             relevant_gate_tail_sql, screening_status_sql)
from .relevance import _evidence_fingerprint, _get_above_threshold_articles
from .pico_map import json_completion
from llm_usage import model_for as _model
from llm_usage import provenance as _provenance
from llm_usage import writing_effort as _writing_effort

# ─────────────────────────────────────────────────────────────────────────────
# What a claim is allowed to assert
# ─────────────────────────────────────────────────────────────────────────────
# A brief used to carry ONE `evidence_level` for everything it said, so a well-supported
# sentence and a thin one read with the same authority. Commercial tools grade per claim
# and have the model state the grade in prose: "Strong - repeated across reviews". That
# puts the appraisal in the hands of the thing being appraised.
#
# Here the model proposes the claim and names the articles it rests on; the STRENGTH is
# computed from the study designs of those articles, capped by what the corpus as a whole
# can support. The model is explicitly told not to state a strength, because it does not
# decide one.
#
# What this is NOT: a GRADE assessment. GRADE weighs risk of bias, inconsistency,
# indirectness, imprecision and publication bias, none of which is derivable from a design
# label. This is the CEILING that the design mix and the number of studies allow, which is
# the half of GRADE a machine can compute without pretending. `basis` carries the inputs so
# a reader can see why a label came out as it did, and disagree with it.

#: Strongest first. The same four labels as the brief's global `evidence_level`, so a claim
#: and the corpus it comes from are read on one scale.
# Le barème des devis et l'échelle GRADE viennent de `api/study_design`, une seule table
# pour toute l'application. Ils vivaient ici, et une seconde copie en SQL vivait dans
# `api/documents.py` : les deux ont divergé, et l'interface a fini par afficher une
# distribution de niveaux à laquelle la notation des affirmations ne croyait pas.
from .study_design import (LEVEL_HIGH, LEVEL_NA, LEVEL_ORDER, LEVEL_UNKNOWN,
                           LEVEL_VERY_LOW, design_case, design_label, grade_level,
                           level_label, raw_design_sql, strongest, weaken)

#: Le devis brut d'un article, écrit UNE fois (cf. api/study_design.raw_design_sql).
#: Ces requêtes lisaient la colonne avant le PICO alors que le sélecteur de corpus
#: lisait l'inverse : les deux nombres affichés côte à côte ne s'additionnaient pas.
_raw_design_ld = raw_design_sql("ld")
#: Le même, pour les requêtes qui aliasent literature_document en `d` (le PDF).
_raw_design_d = raw_design_sql("d")

_STRENGTH_ORDER = LEVEL_ORDER
design_level = grade_level          # nom conservé : l'API publique de ce module


#: Le niveau GLOBAL du brief (« evidence_level »), dans ses deux langues. Le gabarit du
#: prompt donne les quatre valeurs en français, et le modèle les recopie parfois telles
#: quelles dans un brief anglais : le brief anglais de HPAI_last s'affichait « Level:
#: Faible ». Le plus spécifique d'abord : « très faible » contient « faible ».
_BRIEF_LEVELS = (
    (("très faible", "tres faible", "very low"), "Très faible", "Very low"),
    (("insuffisante", "insuffisant", "insufficient"), "Insuffisant", "Insufficient"),
    (("modérée", "modéré", "moderee", "modere", "moderate"), "Modéré", "Moderate"),
    (("forte", "fort", "élevée", "élevé", "elevee", "eleve", "strong", "high"), "Fort", "Strong"),
    (("faible", "low"), "Faible", "Low"),
)


def brief_level(value: Any, lang: str | None = "fr") -> Any:
    """Le niveau global d'un brief, dans la langue du brief. La tête est traduite, le reste
    (« Faible (corpus observationnel) ») est gardé ; une valeur inconnue est rendue telle
    quelle. PUR/testable."""
    if not isinstance(value, str) or not value.strip():
        return value
    import re as _re
    en = (lang or "fr").lower().startswith("en")
    low = value.strip().lower()
    for synonyms, fr_label, en_label in _BRIEF_LEVELS:
        for s in synonyms:
            m = _re.match(rf"{_re.escape(s)}(?![\w])", low)
            if m:
                return (en_label if en else fr_label) + value.strip()[m.end():]
    return value



def _double_blind_counts(scenario_id: str) -> dict[str, int]:
    """Ce que les deux relecteurs ont réellement fait, en UNE instruction.

    Le bloc était écrit à zéro en dur dans la charge utile de la synthèse : un
    scénario entièrement relu à deux s'y décrivait comme jamais relu. Les colonnes
    existent depuis le début (article_scenarios.reviewer_1_status / _2_status) ; il
    n'y avait qu'à les compter."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text("""
                SELECT
                    COUNT(*) FILTER (WHERE reviewer_1_status IS NOT NULL) AS reviewer_1_done,
                    COUNT(*) FILTER (WHERE reviewer_2_status IS NOT NULL) AS reviewer_2_done,
                    COUNT(*) FILTER (WHERE reviewer_1_status IS NOT NULL
                                       AND reviewer_2_status IS NOT NULL) AS both_done,
                    COUNT(*) FILTER (WHERE reviewer_1_status IS NOT NULL
                                       AND reviewer_2_status IS NOT NULL
                                       AND reviewer_1_status = reviewer_2_status) AS agreements,
                    COUNT(*) FILTER (WHERE reviewer_1_status IS NOT NULL
                                       AND reviewer_2_status IS NOT NULL
                                       AND reviewer_1_status <> reviewer_2_status) AS conflicts
                FROM article_scenarios WHERE scenario_id = :sid
            """), {"sid": scenario_id}).mappings().first()
    except Exception as e:                                            # noqa: BLE001
        # Les colonnes peuvent manquer sur une base ancienne : zéro reste faux, mais
        # il vaut mieux une synthèse servie qu'une synthèse en erreur pour un encadré.
        logger.warning(f"Compteurs double aveugle {scenario_id}: {e}")
        row = None
    keys = ("reviewer_1_done", "reviewer_2_done", "both_done", "agreements", "conflicts")
    return {k: int((row or {}).get(k) or 0) for k in keys}


def corpus_ceiling(designs) -> tuple[str, str]:
    """(label, phrase) pour la meilleure certitude que le mélange de devis du corpus
    autorise, calculé sur les devis de TOUS les articles pertinents."""
    label_ = strongest(grade_level(d) for d in designs)
    sentence = {
        LEVEL_HIGH: ("Élevée possible (essais randomisés ou synthèses d'essais présents), "
                     "à pondérer selon la cohérence et le risque de biais"),
        "Modérée": "Modérée au mieux (essais dont l'allocation n'est pas précisée)",
        "Faible": ("Faible (corpus observationnel : GRADE plafonne la certitude à faible, "
                   "sauf upgrade explicitement justifié)"),
        LEVEL_VERY_LOW: ("Très faible (rapports de cas, revues narratives ou éditoriaux "
                         "uniquement)"),
        LEVEL_NA: ("Non applicable (recommandations, modélisations ou travaux "
                   "qualitatifs : pas de preuve d'effet à graduer)"),
        LEVEL_UNKNOWN: ("Non évaluable (aucun devis identifié dans les notices)"),
    }[label_]
    return label_, sentence


def claim_strength(designs, ceiling: str = LEVEL_HIGH) -> dict[str, Any]:
    """The certainty a claim is allowed to assert, and the inputs that decided it.

    Pure, so it is testable without an LLM and without a database - which is the point:
    the number a reader sees next to a claim comes from a rule they can read, not from the
    model's opinion of its own output.

    Three rules, in order:
      1. the strongest design among the cited articles sets the level;
      2. a SINGLE study drops one level. One study is a result, not a body of evidence,
         and a lone randomised trial should not read like a settled question;
      3. the corpus ceiling caps it. A claim cannot be more certain than the corpus it is
         drawn from, whatever the model cited.
    """
    designs = [d for d in (designs or [])]
    counted: dict[str, int] = {}
    for d in designs:
        key = (d or "").strip().lower() or "non renseigné"
        counted[key] = counted.get(key, 0) + 1
    n = len(designs)
    if not n:
        return {"strength": LEVEL_UNKNOWN,
                "basis": {"n_articles": 0, "designs": {}, "from_designs": LEVEL_UNKNOWN,
                          "downgraded_single_study": False, "capped_by_corpus": False,
                          "note": say("no verifiable article cited",
                                      "aucun article vérifiable cité")}}
    from_designs = strongest(design_level(d) for d in designs)
    level = from_designs
    # Une seule étude perd un niveau, sauf si le devis n'est pas sur l'échelle
    # (recommandation, modélisation, qualitatif, devis non précisé) : on ne descend pas
    # d'un cran une chose qui n'a pas de cran.
    single = n == 1 and level in (LEVEL_HIGH, "Modérée", "Faible")
    if single:
        level = weaken(level)
    # Un plafond ne peut qu'ABAISSER. Les deux non-niveaux sont hors échelle : une
    # affirmation tirée de modélisations ne devient pas « faible » parce que le corpus le
    # permettrait.
    capped = (level in LEVEL_ORDER and ceiling in LEVEL_ORDER
              and LEVEL_ORDER.index(level) < LEVEL_ORDER.index(ceiling))
    if capped:
        level = ceiling
    return {"strength": level,
            "basis": {"n_articles": n, "designs": counted, "from_designs": from_designs,
                      "downgraded_single_study": single, "capped_by_corpus": capped}}


def attach_claim_strength(claims, articles_by_id: dict, ceiling: str = LEVEL_HIGH) -> list[dict]:
    """Verify each claim's citations against the corpus, then grade it.

    Every cited id is checked against the relevant articles actually in this scenario. An
    id that is not there is moved to `unverified_ids` rather than dropped silently: a
    model that cites something absent has told you something about itself, and that
    belongs in the output, not in a log line. This is also the thing a reader cannot do
    with a commercial report, where the corpus is invisible.
    """
    out = []
    for raw in (claims or []):
        if not isinstance(raw, dict):
            continue
        ids, unverified = [], []
        for value in (raw.get("article_ids") or []):
            try:
                article_id = int(value)
            except (TypeError, ValueError):
                unverified.append(value)
                continue
            (ids if article_id in articles_by_id else unverified).append(article_id)
        graded = claim_strength([articles_by_id[i].get("study_design") for i in ids],
                                ceiling=ceiling)
        claim = {
            "claim": str(raw.get("claim") or "").strip(),
            "reasoning": str(raw.get("reasoning") or "").strip(),
            "article_ids": ids,
            "articles": [{"id": i,
                          "title": (articles_by_id[i].get("title") or "")[:300],
                          "year": articles_by_id[i].get("year"),
                          "study_design": articles_by_id[i].get("study_design")}
                         for i in ids],
            **graded,
        }
        if unverified:
            claim["unverified_ids"] = unverified
        if claim["claim"]:
            out.append(claim)
    return out


@app.get("/user-scenarios/{scenario_id}/evidence-gaps")
def get_user_scenario_evidence_gaps(
    scenario_id: str,
    rows: str | None = Query(None, description="concept type for the rows"),
    cols: str | None = Query(None, description="concept type for the columns"),
    max_labels: int = Query(10, ge=2, le=30),
) -> dict[str, Any]:
    """Which pairs of concepts no relevant article in this corpus studies together.

    A cross-tab of two concept types over the WHOLE relevant subset: every article that
    carries both labels is counted, in SQL, with no LLM anywhere in the path. An empty
    cell therefore states a fact about this corpus rather than an impression of a sample,
    which is the whole difference from the same figure in a report that synthesises fifty
    papers out of two hundred.

    Axes default to the two most populated concept types, so the endpoint is useful
    without knowing what was extracted; `available_types` lists the rest. Intervention
    against outcome is usually the one worth reading: it answers which intervention
    nobody has measured against which outcome."""
    _get_user_scenario_or_404(scenario_id)
    from .digest import concept_matrix, concept_types, default_axes

    thr = _get_scenario_threshold(scenario_id)
    types = None
    if not rows or not cols:
        # Les types disponibles UNE fois, puis la matrice sur eux : la vue par défaut
        # calculait la matrice deux fois, la première avec des axes vides pour apprendre
        # les types (audit A5-22).
        types = concept_types(scenario_id, thr)
        rows, cols = default_axes(types, rows, cols)
        if not rows:
            # Rien d'extrait : on le dit, au lieu de renvoyer une grille vide qui se lit
            # comme « aucune lacune ».
            probe = concept_matrix(scenario_id, "", "", thr, max_labels=max_labels, types=types)
            probe["note"] = say("no concept extracted on this corpus: the matrix can assert "
                                "nothing, neither presence nor gap",
                                "aucun concept extrait sur ce corpus : la matrice ne peut "
                                "rien affirmer, ni présence ni lacune")
            return probe
    return concept_matrix(scenario_id, rows, cols, thr, max_labels=max_labels, types=types)


def evidence_brief_stamp(scenario_id: str) -> str:
    """Une empreinte BON MARCHÉ de tout ce qui fait changer le portrait : le nombre de
    liens du corpus, les décisions de screening, les votes des deux relecteurs, la
    dernière décision et le seuil. Une seule table, un seul index : quelques dizaines de
    millisecondes là où le portrait en coûte dix mille.

    Elle existe parce qu'une purge de cache oubliée est pire qu'un cache absent : elle
    sert les chiffres du corpus PRÉCÉDENT sous le corpus actuel. Une empreinte vide veut
    dire « je ne sais pas » et interdit de servir le cache. Ce que l'empreinte ne voit
    pas (un PICO, un texte intégral ou une extraction qui arrivent) est écrit par le
    pipeline, qui recalcule le portrait à son étape Preuves, après ces enrichissements.

    Le PICO et le texte intégral, que le portrait compte, entrent désormais dans
    l'empreinte : arrivés par le travail de fond ou un lot lancé à la main, hors du
    pipeline, ils laissaient le portrait servir les comptes d'avant jusqu'au passage
    suivant, et l'onglet n'avait aucun moyen de le recalculer (audit A5-25). Une jointure
    sur les documents du scénario et une sonde d'index par article : quelques centaines
    de millisecondes sur les plus gros corpus, contre dix secondes pour le portrait."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text(f"""
                SELECT COUNT(*) AS n,
                       COUNT(*) FILTER (WHERE ars.screening_status IS NOT NULL) AS screened,
                       COUNT(*) FILTER (WHERE ars.reviewer_1_status IS NOT NULL) AS r1,
                       COUNT(*) FILTER (WHERE ars.reviewer_2_status IS NOT NULL) AS r2,
                       MAX(ars.screened_at) AS last_at,
                       COUNT(d.pico_json) AS n_pico,
                       COUNT(*) FILTER (WHERE d.id IS NOT NULL AND {has_fulltext_chunk_sql('d')}) AS n_ft
                FROM article_scenarios ars
                LEFT JOIN literature_document d ON d.id = ars.document_id
                WHERE ars.scenario_id = :sid
            """), {"sid": scenario_id}).mappings().fetchone()
        thr = _get_scenario_threshold(scenario_id)
        if not row:
            return ""
        return (f"{row['n']}|{row['screened']}|{row['r1']}|{row['r2']}|"
                f"{row['last_at']}|{thr}|{row['n_pico']}|{row['n_ft']}")
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"evidence_brief_stamp {scenario_id}: {_e}")
        return ""


def cached_evidence_brief(scenario_id: str) -> dict[str, Any] | None:
    """Le portrait du corpus déjà calculé pour ce scénario, ou None. Ne lève pas.

    Rendu seulement si son empreinte est encore celle du scénario : un cache dont
    l'empreinte a bougé n'est pas vieux, il est FAUX."""
    stamp = evidence_brief_stamp(scenario_id)
    if not stamp:
        return None
    try:
        with engine.connect() as conn:
            row = conn.execute(text("""
                SELECT evidence_brief_json AS j, evidence_brief_at AS at
                FROM scenario_settings WHERE scenario_id = :sid
            """), {"sid": scenario_id}).mappings().fetchone()
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"cached_evidence_brief {scenario_id}: {_e}")
        return None
    if not row or not isinstance(row["j"], dict) or not row["j"]:
        return None
    # Un rapport narratif qui traîne dans l'ancienne colonne partagée n'est pas un
    # portrait : le relire comme tel le ferait recalculer puis écraser, ce qui est
    # exactement ce qui faisait disparaître le rapport à l'ouverture de l'onglet.
    if is_llm_brief(row["j"]):
        return None
    if str(row["j"].get("_stamp") or "") != stamp:
        return None
    out = {k: v for k, v in row["j"].items() if k != "_stamp"}
    if not out:                           # une empreinte seule n'est pas un portrait
        return None
    return {**out, "cached_at": row["at"].isoformat() if row["at"] else None}


#: Les clés que seul un rapport narratif porte. Le portrait a `_stamp` et des
#: distributions (dont `evidence_level_distribution`, qui n'est pas `evidence_level`).
_LLM_BRIEF_KEYS = ("executive_summary", "claims", "key_findings", "grade_recommendation",
                   "recommendations", "evidence_level")


def is_llm_brief(payload: Any) -> bool:
    """Whether this stored payload is the narrative REPORT and not the corpus portrait. PURE.

    By shape, not only by stamp: the two lived in one column for a long time, and a report
    written before the fingerprint existed is still a report. A portrait is recognised by
    its own stamp, and `evidence_level_distribution` is deliberately not read as
    `evidence_level`."""
    if not isinstance(payload, dict) or not payload:
        return False
    if payload.get("_stamp"):
        return False
    if payload.get("_corpus_fingerprint"):
        return True
    return any(payload.get(k) for k in _LLM_BRIEF_KEYS)


def stored_llm_brief(scenario_id: str) -> dict[str, Any] | None:
    """The narrative brief stored for this scenario, whatever its freshness, or None.

    Its own column since the two briefs stopped sharing one. The fallback reads the old
    shared column, but ONLY when what sits there has the shape of a report: a scenario
    whose report was written before this change keeps it, and a portrait that happens to
    be sitting there is never mistaken for a report."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text("""
                SELECT evidence_brief_llm_json AS fresh, evidence_brief_json AS legacy,
                       brief_generated_at AS at
                FROM scenario_settings WHERE scenario_id = :sid
            """), {"sid": scenario_id}).mappings().first()
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"stored_llm_brief {scenario_id}: {_e}")
        return None
    if not row:
        return None
    for slot in ("fresh", "legacy"):
        if is_llm_brief(row[slot]):
            out = dict(row[slot])
            out["_generated_at"] = row["at"].isoformat() if row["at"] else None
            return out
    return None


def same_studies(brief: dict[str, Any] | None, doc_ids: list, lang: str | None) -> bool:
    """The report was written over exactly these studies, in this language. Its own threshold is
    used: a threshold moved without a study entering or leaving changes nothing it says. PURE."""
    return bool(brief and brief.get("_corpus_fingerprint")
                and brief["_corpus_fingerprint"] == _evidence_fingerprint(
                    doc_ids, brief.get("_threshold"), lang, BRIEF_CONTEXT_VERSION))


def _relevant_ids(scenario_id: str) -> list:
    return [a["id"] for a in _get_above_threshold_articles(
        scenario_id, _get_scenario_threshold(scenario_id), full_rows=0)]


def _analysis_print(scenario_id: str) -> tuple[str, str]:
    """The analysis a report is written over (step 5, pooled estimates and parameters), as its
    prompt reads it, and its print; both empty without one."""
    from .pooling import analysis_prompt_block
    from .scenario_store import is_one_health
    block = analysis_prompt_block(scenario_id, is_one_health(scenario_id))
    return block, hashlib.sha256(block.encode("utf-8")).hexdigest()[:16] if block else ""


def brief_kept_for_same_studies(scenario_id: str, lang: str | None) -> bool:
    """A pipeline pass keeps this review's report: it exists, over the same studies and in the
    same language. When the analysis it quotes has changed since, the report says it is out of
    date (`_analysis_moved`), for the reviewer to rewrite. Never raises: a doubt writes it."""
    try:
        brief = stored_llm_brief(scenario_id)
        if not same_studies(brief, _relevant_ids(scenario_id), lang):
            return False
        moved = (brief.get("_analysis_fingerprint") or "") != _analysis_print(scenario_id)[1]
        if moved != bool(brief.get("_analysis_moved")):
            with engine.begin() as conn:
                conn.execute(text("""
                    UPDATE scenario_settings
                    SET evidence_brief_llm_json = jsonb_set(evidence_brief_llm_json, '{_analysis_moved}',
                                                            to_jsonb(CAST(:moved AS boolean)))
                    WHERE scenario_id = :sid AND jsonb_typeof(evidence_brief_llm_json) = 'object'
                """), {"sid": scenario_id, "moved": moved})
        return True
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"brief_kept_for_same_studies {scenario_id}: {_e}")
        return False


def report_studies_unchanged(scenario_id: str) -> bool:
    """The stored report covers today's studies, in whatever language it was written: the date
    of a corpus move (a score written, a threshold set) does not make it out of date alone."""
    try:
        brief = stored_llm_brief(scenario_id)
        return any(same_studies(brief, ids, lang) for ids in [_relevant_ids(scenario_id)] for lang in ("fr", "en"))
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"report_studies_unchanged {scenario_id}: {_e}")
        return False


def _confirm_brief_is_current(scenario_id: str) -> bool:
    """Date le rapport d'aujourd'hui sans le réécrire : son corpus n'a pas bougé.

    `brief_generated_at` est la date à laquelle ce rapport a été établi comme étant celui
    de ce corpus. La date d'écriture du texte vit dans `_meta.generated_at`, qui n'est
    jamais touchée ici. Ne lève pas : une date qui ne s'écrit pas ne doit pas faire échouer
    la réponse qu'elle accompagne."""
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE scenario_settings SET brief_generated_at = NOW(), updated_at = NOW()
                WHERE scenario_id = :sid
            """), {"sid": scenario_id})
        return True
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"Rapport de preuves {scenario_id}: date non confirmée ({_e})")
        return False


def store_evidence_brief(scenario_id: str, brief: dict[str, Any]) -> bool:
    """Garde ce portrait jusqu'au prochain changement de corpus. Ne lève pas : un cache
    qui n'arrive pas à s'écrire ne doit pas faire échouer la réponse qu'il accompagne."""
    import json as _json

    try:
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO scenario_settings (scenario_id, updated_at) VALUES (:sid, NOW())
                ON CONFLICT (scenario_id) DO NOTHING
            """), {"sid": scenario_id})
            conn.execute(text("""
                UPDATE scenario_settings
                SET evidence_brief_json = CAST(:j AS jsonb), evidence_brief_at = NOW()
                WHERE scenario_id = :sid
            """), {"sid": scenario_id,
                   "j": _json.dumps({**brief, "_stamp": evidence_brief_stamp(scenario_id)},
                                    ensure_ascii=False, default=str)})
        return True
    except Exception as _e:                                  # noqa: BLE001
        logger.warning(f"store_evidence_brief {scenario_id}: {_e}")
        return False


@app.get("/user-scenarios/{scenario_id}/evidence-brief")
def get_user_scenario_evidence_brief(scenario_id: str, refresh: bool = False,
                                     _: None = Depends(require_api_key_if_refresh)) -> dict[str, Any]:
    """Evidence Brief d'un scénario utilisateur, SERVI DEPUIS LE CACHE quand il existe.

    Le portrait tient en six agrégats sur tout le corpus : dix secondes sur les 52 765
    articles de la stratégie ISS, quatorze sur les 86 716 de l'exposition COVID. L'onglet
    Preuves les relançait à chaque ouverture, d'où « Chargement des statistiques du
    corpus… » à chaque visite. Ils ne dépendent que du corpus, donc ils se calculent une
    fois : le pipeline les écrit après un changement de seuil, et toute modification du
    corpus efface le cache (FREE_CACHE_RESET : le portrait est du SQL, le refaire ne coûte rien). `refresh=1` force le recalcul.

    The recount rewrites the portrait everyone is served: a write, so it needs a key and a
    read-only key is refused it (403), as every other recomputation is
    (`require_api_key_if_refresh`). The plain GET stays a read."""
    _get_user_scenario_or_404(scenario_id)
    if not refresh:
        hit = cached_evidence_brief(scenario_id)
        if hit is not None:
            return {**hit, "cached": True}
    out = _build_evidence_brief(scenario_id)
    store_evidence_brief(scenario_id, out)
    return {**out, "cached": False}


def _build_evidence_brief(scenario_id: str) -> dict[str, Any]:
    """Construit l'Evidence Brief d'un scénario : un seul helper générique. Toutes les
    statistiques (designs, sources, niveaux de preuve, couverture, citations) sont calculées
    sur le SOUS-ENSEMBLE PERTINENT (au-dessus du seuil sémantique)."""
    eff_thr = _get_scenario_threshold(scenario_id)
    with engine.connect() as conn:
        # `relevant*` = sous-ensemble PERTINENT (au-dessus du seuil sémantique) sur
        # lequel l'Evidence Brief / le modèle s'appuient ; `total`/`with_*` couvrent
        # le corpus complet (pour le contexte).
        corpus_stats = conn.execute(text(f"""
            SELECT
                -- total/with_pico/with_fulltext/included/excluded/pending comptés hors
                -- doublons (comme la sortie PDF « (uniques) » et la carte scénario) →
                -- headline cohérent entre le brief à l'écran, le PDF et le tableau de bord.
                COUNT(*) FILTER (WHERE d.is_duplicate IS NOT TRUE) AS total,
                COUNT(*) FILTER (WHERE d.is_duplicate IS TRUE) AS duplicates,
                COUNT(*) FILTER (WHERE d.is_duplicate IS NOT TRUE AND d.pico_json IS NOT NULL) AS with_pico,
                COUNT(*) FILTER (WHERE d.is_duplicate IS NOT TRUE AND {screening_status_sql('d', 'ars')} = 'included') AS included,
                COUNT(*) FILTER (WHERE d.is_duplicate IS NOT TRUE AND {screening_status_sql('d', 'ars')} = 'excluded') AS excluded,
                COUNT(*) FILTER (WHERE d.is_duplicate IS NOT TRUE AND ({screening_status_sql('d', 'ars')} = 'pending' OR {screening_status_sql('d', 'ars')} IS NULL)) AS pending,
                COUNT(*) FILTER (WHERE d.is_duplicate IS NOT TRUE
                                 AND {has_fulltext_chunk_sql('d')}) AS with_fulltext,
                COUNT(*) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}) AS relevant,
                COUNT(*) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}
                    AND d.pico_json IS NOT NULL) AS relevant_with_pico,
                COUNT(*) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}
                    AND {has_fulltext_chunk_sql('d')}) AS relevant_with_fulltext,
                -- Couverture & citations : calculées sur le SOUS-ENSEMBLE PERTINENT
                -- (au-dessus du seuil), pas sur le corpus complet.
                MIN(d.year) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}
                    AND d.year BETWEEN 1800 AND EXTRACT(YEAR FROM CURRENT_DATE)::int) AS year_min,
                MAX(d.year) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}
                    AND d.year BETWEEN 1800 AND EXTRACT(YEAR FROM CURRENT_DATE)::int) AS year_max,
                AVG(d.citation_count) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}
                    AND d.citation_count IS NOT NULL) AS avg_citations,
                MAX(d.citation_count) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}) AS max_citations,
                -- Le DÉNOMINATEUR de la moyenne. Peu de sources renvoient un compte de
                -- citations, si bien que « moyenne 24,0 · max 24 » pouvait décrire UN
                -- article sur quatre cent soixante-sept, sans que rien ne le dise.
                COUNT(*) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}
                    AND d.citation_count IS NOT NULL) AS citations_known
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid
        """), {"sid": scenario_id, "thr": eff_thr}).mappings().fetchone()

        top_articles = conn.execute(text(f"""
            SELECT d.id, d.title, d.abstract, d.year, d.journal, d.authors, d.doi,
                   d.study_design, d.pico_json, d.citation_count, {screening_status_sql('d', 'ars')} AS screening_status,
                   d.quality_score, ars.similarity_score
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid
              AND d.is_duplicate IS NOT TRUE AND d.abstract IS NOT NULL
              AND {relevant_gate_tail_sql('d', 'ars', ':thr')}
            -- L'ordre de pertinence de l'application (`relevance_order_sql`) : le
            -- portrait citait « les articles les plus pertinents » dans un ordre à lui,
            -- inclusions puis citations, que ni le PDF ni la carte des concepts ne
            -- reproduisaient (audit A5-15).
            ORDER BY {relevance_order_sql('d', 'ars', ':thr')}
            LIMIT 15
        """), {"sid": scenario_id, "thr": eff_thr}).mappings().fetchall()

        # Toutes les distributions ci-dessous sont calculées sur le SOUS-ENSEMBLE
        # PERTINENT (au-dessus du seuil sémantique), pas sur le corpus complet :
        # elles doivent sommer au nombre de « pertinents » affiché (ex. 51), pas
        # au total du corpus (ex. 100).
        study_designs = conn.execute(text(f"""
            WITH b AS (
                SELECT lower({_raw_design_ld}) AS d
                FROM article_scenarios ars
                JOIN literature_document ld ON ld.id = ars.document_id
                WHERE ars.scenario_id = :sid AND {relevant_gate_sql('ld', 'ars', ':thr')}
            )
            SELECT {_STUDY_DESIGN_CASE} AS design, COUNT(*) AS n
            FROM b GROUP BY 1 ORDER BY 2 DESC
        """), {"sid": scenario_id, "thr": eff_thr}).mappings().fetchall()

        year_dist = conn.execute(text(f"""
            SELECT d.year, COUNT(*) AS n
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
              AND d.year >= 1800 AND d.year <= EXTRACT(YEAR FROM CURRENT_DATE)::int
            GROUP BY d.year ORDER BY d.year ASC
        """), {"sid": scenario_id, "thr": eff_thr}).mappings().fetchall()

        source_dist = conn.execute(text(f"""
            SELECT d.source, COUNT(*) AS n
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
            GROUP BY d.source ORDER BY n DESC LIMIT 8
        """), {"sid": scenario_id, "thr": eff_thr}).mappings().fetchall()

        # Niveau de preuve = GRADE strict basé sur le DEVIS (cf. _GRADE_LEVEL_CASE),
        # pas sur le quality_score composite : sinon une cohorte/cas-témoins bien
        # citée passait « Modérée » voire « Forte », ce qui contredit GRADE (toute
        # étude observationnelle part en certitude faible).
        evidence_levels = conn.execute(text(f"""
            WITH b AS (
                SELECT lower({_raw_design_ld}) AS d
                FROM article_scenarios ars
                JOIN literature_document ld ON ld.id = ars.document_id
                WHERE ars.scenario_id = :sid AND {relevant_gate_sql('ld', 'ars', ':thr')}
            )
            SELECT {_GRADE_LEVEL_CASE} AS level, COUNT(*) AS n
            FROM b GROUP BY 1 ORDER BY 2 DESC
        """), {"sid": scenario_id, "thr": eff_thr}).mappings().fetchall()

    pico_table = []
    for r in top_articles:
        pj = r["pico_json"] or {}
        pico_table.append({
            "id": r["id"],
            "title": (r["title"] or "")[:120],
            "year": r["year"],
            "journal": r["journal"],
            "citation_count": r["citation_count"],
            "study_design": r["study_design"] or pj.get("study_design", ""),
            "screening_status": r["screening_status"],
            "similarity_score": round(float(r["similarity_score"]), 3) if r["similarity_score"] else None,
            "pico": {
                "population": pj.get("population", pj.get("P", "")),
                "intervention": pj.get("intervention", pj.get("I", "")),
                "comparator": pj.get("comparator", pj.get("C", "")),
                "outcome": pj.get("outcome", pj.get("O", "")),
                "study_design": pj.get("study_design", ""),
                "key_finding": pj.get("key_finding", pj.get("conclusion", "")),
                "limitations": pj.get("limitations", ""),
                "evidence_level": pj.get("evidence_level", ""),
            }
        })

    return {
        "scenario_id": scenario_id,
        "generated_at": __import__('datetime').datetime.now().isoformat(),
        "corpus_stats": {
            "total": int(corpus_stats["total"] or 0),
            "duplicates": int(corpus_stats["duplicates"] or 0),
            "with_pico": int(corpus_stats["with_pico"] or 0),
            "with_fulltext": int(corpus_stats["with_fulltext"] or 0),
            "relevant": int(corpus_stats["relevant"] or 0),
            "relevant_with_pico": int(corpus_stats["relevant_with_pico"] or 0),
            "relevant_with_fulltext": int(corpus_stats["relevant_with_fulltext"] or 0),
            "threshold": eff_thr,
            "included": int(corpus_stats["included"] or 0),
            "excluded": int(corpus_stats["excluded"] or 0),
            "pending": int(corpus_stats["pending"] or 0),
            "year_min": corpus_stats["year_min"],
            "year_max": corpus_stats["year_max"],
            "avg_citations": round(float(corpus_stats["avg_citations"]), 1) if corpus_stats["avg_citations"] else None,
            "max_citations": int(corpus_stats["max_citations"]) if corpus_stats["max_citations"] else None,
            "citations_known": int(corpus_stats["citations_known"] or 0),
            # Compté sur le sous-ensemble PERTINENT, comme tout le reste de cette
            # charge utile et comme l'écran : rapporté sur le corpus entier, ce
            # pourcentage était le seul chiffre ici à décrire une autre population,
            # et il descendait avec chaque article sous le seuil.
            "pico_coverage_pct": round(
                100 * int(corpus_stats["relevant_with_pico"] or 0)
                / max(int(corpus_stats["relevant"] or 1), 1), 1
            ),
        },
        # Les VRAIS compteurs du double aveugle. Ils étaient écrits à zéro en dur :
        # tout appelant de cette route s'entendait dire qu'aucun relecteur n'avait
        # travaillé, y compris sur un scénario entièrement relu à deux.
        "double_blind_stats": _double_blind_counts(scenario_id),
        "top_articles": [
            {
                "id": r["id"],
                "title": r["title"],
                "year": r["year"],
                "journal": r["journal"],
                "authors": r["authors"],
                "doi": r["doi"],
                "study_design": r["study_design"] or (r["pico_json"].get("study_design") if r["pico_json"] else None),
                "citation_count": r["citation_count"],
                "screening_status": r["screening_status"],
                "quality_score": round(float(r["quality_score"]), 2) if r["quality_score"] else None,
                "similarity_score": round(float(r["similarity_score"]), 3) if r["similarity_score"] else None,
                "abstract_excerpt": (r["abstract"] or "")[:500],
                "pico_summary": {
                    "population": r["pico_json"].get("population", r["pico_json"].get("P", "")) if r["pico_json"] else "",
                    "intervention": r["pico_json"].get("intervention", r["pico_json"].get("I", "")) if r["pico_json"] else "",
                    "outcome": r["pico_json"].get("outcome", r["pico_json"].get("O", "")) if r["pico_json"] else "",
                    "key_finding": r["pico_json"].get("key_finding", r["pico_json"].get("conclusion", "")) if r["pico_json"] else "",
                } if r["pico_json"] else None,
            }
            for r in top_articles
        ],
        "pico_table": pico_table,
        # `design` et `level` restent les VALEURS du serveur, celles que le sélecteur
        # de corpus renvoie ; `*_en` n'est qu'un libellé d'affichage. Sans cette
        # séparation, traduire la vue aurait cassé la sélection.
        "study_design_distribution": [
            {"design": d["design"], "design_en": design_label(d["design"], "en"),
             "count": int(d["n"])} for d in study_designs],
        "year_distribution": [{"year": d["year"], "count": int(d["n"])} for d in year_dist],
        "source_distribution": [{"source": s["source"], "count": int(s["n"])} for s in source_dist],
        "evidence_level_distribution": [
            {"level": e["level"], "level_en": level_label(e["level"], "en"),
             "count": int(e["n"])} for e in evidence_levels],
    }


def _pdf_text(value: Any, limit: int, fallback: str = "") -> str:
    """Un texte de base rendu sûr pour un Paragraph reportlab.

    Un Paragraph n'est pas du texte, c'est un mini-balisage : reportlab y lit `<i>`, `<b>`,
    `<sub>`, et une balise non fermée fait LEVER la construction du document, pas rendre
    un caractère de travers. Trois sources de titres sur sept en posent :

      « ... Multidrug-Resistant Bacteria and <i>Candida auris</i> »

    tronqué à 120 caractères par le code d'avant, devenait « ... and <i>Candida auris</ »,
    une balise coupée en deux, et le PDF entier répondait 500. Un seul article sur les 602
    du scénario HPAI suffisait, et l'export était donc cassé sans que rien ne dise lequel.

    On tronque DONC le texte brut d'abord, puis on échappe : dans cet ordre, ni une balise
    ni une entité ne peut sortir coupée en deux, puisque l'échappement arrive après et
    produit forcément des entités entières. Une balise que l'auteur avait vraiment écrite
    s'affiche alors en toutes lettres plutôt que d'être interprétée, ce qui est le bon
    compromis pour une bibliographie : visible et jamais fatal."""
    from xml.sax.saxutils import escape as _esc
    raw = ("" if value is None else str(value)).strip()
    if not raw:
        return _esc(fallback)
    if len(raw) > limit:
        raw = raw[:limit].rstrip() + "…"
    return _esc(raw)


#: Articles the brief's PDF lists, the most relevant first. It printed EVERY relevant article,
#: synchronously (audit A5-16): thousands of entries for a large scenario, a PDF of hundreds
#: of pages built inside the request. The PDF is a summary to hand over; the list of every
#: relevant article is the export (`/relevant/export`), and the PDF says so under its list,
#: with both counts, and in its X-Brief-Articles headers. The counts and the distribution
#: above the list are counted over the whole relevant subset, as before.
BRIEF_PDF_MAX_ARTICLES = 50

#: Every text of the PDF, in the two languages of the interface.
_PDF_TEXT = {
    "fr": {
        "tagline": "LiteRev : Evidence to Scenario",
        "title": "Evidence Brief : {name}",
        "generated": "Scénario utilisateur · Généré le {date} à {time} UTC",
        "corpus": "Corpus documentaire", "indicator": "Indicateur", "value": "Valeur",
        "total": "Articles du corpus (uniques)", "relevant": "Articles pertinents utilisés (≥ {thr})",
        "included": "Articles inclus", "pending": "En attente", "with_pico": "Pertinents avec PICO",
        "period": "Période (pertinents)", "designs": "Distribution par type d'étude",
        "design": "Type d'étude", "count": "Nombre", "top": "Articles les plus pertinents",
        "untitled": "Sans titre", "no_journal": "Journal inconnu",
        "cut": ("Les {n} articles les plus pertinents sur {total}. La liste complète des articles "
                "pertinents est dans l'export des articles pertinents (CSV, Excel, RIS, BibTeX, JSON "
                "ou Markdown)."),
        "all": "Les {n} articles pertinents, du plus pertinent au moins pertinent.",
        "footer": "Ce document a été généré automatiquement par LiteRev.",
    },
    "en": {
        "tagline": "LiteRev: Evidence to Scenario",
        "title": "Evidence Brief: {name}",
        "generated": "User scenario · Generated on {date} at {time} UTC",
        "corpus": "Document corpus", "indicator": "Indicator", "value": "Value",
        "total": "Articles in the corpus (unique)", "relevant": "Relevant articles used (≥ {thr})",
        "included": "Included articles", "pending": "Pending", "with_pico": "Relevant with PICO",
        "period": "Period (relevant)", "designs": "Distribution by study design",
        "design": "Study design", "count": "Count", "top": "Most relevant articles",
        "untitled": "Untitled", "no_journal": "Unknown journal",
        "cut": ("The {n} most relevant of {total} articles. The complete list of the relevant "
                "articles is in the export of the relevant articles (CSV, Excel, RIS, BibTeX, JSON "
                "or Markdown)."),
        "all": "The {n} relevant articles, the most relevant first.",
        "footer": "This document was generated automatically by LiteRev.",
    },
}


def _pdf_articles_from_where(lateral: str = "") -> str:
    """The articles the brief's PDF can list: the relevant ones of the `literev` context that
    carry an abstract. `lateral`, a join the select list reads (the design, computed once per
    row)."""
    return f"""
        FROM article_scenarios ars
        JOIN literature_document d ON d.id = ars.document_id
        {lateral}
        WHERE d.project_context = 'literev' AND ars.scenario_id = :sid
          AND d.is_duplicate IS NOT TRUE AND d.abstract IS NOT NULL
          AND {relevant_gate_tail_sql('d', 'ars', ':thr')}
    """


def pdf_articles_sql(limit: int = BRIEF_PDF_MAX_ARTICLES) -> str:
    """Les articles que le PDF du brief liste, dans l'ordre où il les liste : les `limit` plus
    pertinents. Construit à l'appel : l'ordre lit l'interrupteur du cross-encoder.

    « Articles les plus pertinents » : trier par qualité donnait une liste qui n'est pas
    celle du tri par pertinence de l'application ; puis un COALESCE écrit à la main en
    donnait une troisième. C'est l'ordre de l'application (`relevance_order_sql`), le même
    que le brief et la carte des concepts (audit A5-15). Le devis de chaque article est celui
    de la distribution au-dessus de la liste (`design_case`), donc traduisible : le texte
    brut d'une source n'a pas de libellé anglais."""
    return f"""
        SELECT d.id, d.title, d.year, d.journal, d.authors,
               {design_case("_rd.rd")} AS design
        {_pdf_articles_from_where(f"CROSS JOIN LATERAL (SELECT lower({_raw_design_d}) AS rd) _rd")}
        ORDER BY {relevance_order_sql('d', 'ars', ':thr')}
        LIMIT {max(1, int(limit))}
    """


@app.get("/user-scenarios/{scenario_id}/evidence-brief/pdf")
def get_user_scenario_evidence_brief_pdf(scenario_id: str, lang: str | None = Query(None)):
    """PDF Evidence Brief pour un scénario utilisateur, dans la langue de l'interface (`lang`,
    le français par défaut), daté en UTC : les comptes et la distribution des devis sur tout
    le sous-ensemble pertinent, puis les BRIEF_PDF_MAX_ARTICLES articles les plus pertinents,
    avec une note qui dit combien la liste complète en compte et où la trouver."""
    row = _get_user_scenario_or_404(scenario_id)
    from datetime import datetime as _dt, timezone as _tz
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
    import io as _io

    want = "en" if _msg(lang, "fr", "en") == "en" else "fr"
    T = _PDF_TEXT[want]

    # Comme le panneau Evidences à l'écran : tout porte sur le SOUS-ENSEMBLE
    # PERTINENT (≥ seuil sémantique, via article_scenarios), pas le corpus complet.
    eff_thr = _get_scenario_threshold(scenario_id)
    with engine.connect() as _conn:
        corpus_stats = _conn.execute(text(f"""
            SELECT
                COUNT(*) FILTER (WHERE d.is_duplicate IS NOT TRUE) AS total,
                COUNT(*) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}) AS relevant,
                MIN(d.year) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}
                    AND d.year BETWEEN 1800 AND EXTRACT(YEAR FROM CURRENT_DATE)::int) AS year_min,
                MAX(d.year) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}
                    AND d.year BETWEEN 1800 AND EXTRACT(YEAR FROM CURRENT_DATE)::int) AS year_max,
                COUNT(*) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}
                    AND {screening_status_sql('d', 'ars')} = 'included') AS included,
                COUNT(*) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}
                    AND d.pico_json IS NOT NULL) AS with_pico
            FROM article_scenarios ars
            JOIN literature_document d ON d.id = ars.document_id
            WHERE d.project_context = 'literev' AND ars.scenario_id = :sid
        """), {"sid": scenario_id, "thr": eff_thr}).mappings().first()
        top_articles = _conn.execute(text(pdf_articles_sql()),
                                     {"sid": scenario_id, "thr": eff_thr}).mappings().all()
        n_listable = int(_conn.execute(text(f"SELECT COUNT(*) {_pdf_articles_from_where()}"),
                                       {"sid": scenario_id, "thr": eff_thr}).scalar() or 0)
        # ── La MÊME distribution que l'écran ─────────────────────────────────
        # Celle-ci combinait les deux champs à la main, dans l'autre ordre, sans écarter
        # les marqueurs d'absence, et coupait à huit lignes : le PDF remis au partenaire
        # annonçait 60 revues systématiques là où l'écran en comptait 77, « Non précisé 3 »
        # contre 10, imprimait une phrase de 95 caractères comme libellé de devis, et sa
        # colonne sommait 93 des 201 articles pertinents, sans reste ni note.
        # Même expression, même regroupement, et aucune coupe : une ligne « autres »
        # porterait le reste, mais il n'y en a plus puisque la casse borne les libellés.
        study_designs = _conn.execute(text(f"""
            WITH b AS (
                SELECT lower({_raw_design_d}) AS d
                FROM article_scenarios ars
                JOIN literature_document d ON d.id = ars.document_id
                WHERE d.project_context = 'literev' AND ars.scenario_id = :sid
                  AND {relevant_gate_sql('d', 'ars', ':thr')}
            )
            SELECT {_STUDY_DESIGN_CASE} AS design, COUNT(*) AS n
            FROM b GROUP BY 1 ORDER BY 2 DESC
        """), {"sid": scenario_id, "thr": eff_thr}).mappings().all()

    _buf = _io.BytesIO()
    _doc = SimpleDocTemplate(_buf, pagesize=A4, rightMargin=2*cm, leftMargin=2*cm, topMargin=2*cm, bottomMargin=2*cm)
    # A Unicode face, not Helvetica (Latin-1 only): "β", "≥" and "Łódź" print as written.
    from .pdf_fonts import pdf_bold_font, pdf_font, unicode_styles
    _styles = unicode_styles()
    _bold = pdf_bold_font()
    _dark_green = colors.HexColor("#1a3a2a")
    _brand_green = colors.HexColor("#22c55e")
    _light_text = colors.HexColor("#374151")
    _title_style = ParagraphStyle("UT", parent=_styles["Title"], fontSize=22, textColor=_dark_green, spaceAfter=6, fontName=_bold)
    _h2_style = ParagraphStyle("UH2", parent=_styles["Heading2"], fontSize=13, textColor=_dark_green, spaceBefore=14, spaceAfter=4, fontName=_bold)
    _body_style = ParagraphStyle("UB", parent=_styles["Normal"], fontSize=9, textColor=_light_text, spaceAfter=4, leading=14)
    _small_style = ParagraphStyle("US", parent=_styles["Normal"], fontSize=7, textColor=colors.HexColor("#6b7280"), spaceAfter=2)

    _now = _dt.now(_tz.utc)
    _story = []
    _story.append(Paragraph(_pdf_text(T["tagline"], 200), _small_style))
    _story.append(Paragraph(_pdf_text(T["title"].format(name=row["name"]), 300), _title_style))
    _story.append(Paragraph(T["generated"].format(
        date=_now.strftime("%d/%m/%Y" if want == "fr" else "%d %b %Y"), time=_now.strftime("%H:%M")), _small_style))
    _story.append(HRFlowable(width="100%", thickness=2, color=_brand_green, spaceAfter=12))

    _total = int(corpus_stats["total"] or 0)
    _relevant = int(corpus_stats["relevant"] or 0)
    _included = int(corpus_stats["included"] or 0)
    _with_pico = int(corpus_stats["with_pico"] or 0)
    _year_min = corpus_stats["year_min"] or "N/A"
    _year_max = corpus_stats["year_max"] or "N/A"

    _story.append(Paragraph(T["corpus"], _h2_style))
    _stats_data = [[T["indicator"], T["value"]], [T["total"], str(_total)],
                   [T["relevant"].format(thr=f"{eff_thr:.2f}"), str(_relevant)],
                   [T["included"], str(_included) if _included > 0 else T["pending"]], [T["with_pico"], str(_with_pico)],
                   [T["period"], f"{_year_min} – {_year_max}"]]
    _st = Table(_stats_data, colWidths=[10*cm, 6*cm])
    _st.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), _dark_green), ("TEXTCOLOR", (0,0), (-1,0), colors.white),
                              ("FONTNAME", (0,0), (-1,-1), pdf_font()), ("FONTNAME", (0,0), (-1,0), _bold), ("FONTSIZE", (0,0), (-1,-1), 9),
                              ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.HexColor("#f9fafb"), colors.white]),
                              ("GRID", (0,0), (-1,-1), 0.5, colors.HexColor("#e5e7eb")), ("PADDING", (0,0), (-1,-1), 6)]))
    _story.append(_st)

    if study_designs:
        _story.append(Paragraph(T["designs"], _h2_style))
        _dd = [[T["design"], T["count"]]] + [[design_label(str(d["design"]), want), str(d["n"])] for d in study_designs]
        _dt_ = Table(_dd, colWidths=[10*cm, 6*cm])
        _dt_.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), _dark_green), ("TEXTCOLOR", (0,0), (-1,0), colors.white),
                                  ("FONTNAME", (0,0), (-1,-1), pdf_font()), ("FONTNAME", (0,0), (-1,0), _bold), ("FONTSIZE", (0,0), (-1,-1), 9),
                                  ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.HexColor("#f9fafb"), colors.white]),
                                  ("GRID", (0,0), (-1,-1), 0.5, colors.HexColor("#e5e7eb")), ("PADDING", (0,0), (-1,-1), 6)]))
        _story.append(_dt_)

    if top_articles:
        _story.append(Paragraph(T["top"], _h2_style))
        for _i, _art in enumerate(top_articles, 1):
            _story.append(Paragraph(f"<b>{_i}. {_pdf_text(_art['title'], 120, T['untitled'])}</b>",
                                    ParagraphStyle("at", parent=_body_style, fontSize=9, textColor=_dark_green)))
            _story.append(Paragraph(_pdf_text(_art['authors'], 80), _small_style))
            _story.append(Paragraph(
                f"{_art['year'] or 'N/A'} · {_pdf_text(_art['journal'], 120, T['no_journal'])}"
                f" · {_pdf_text(design_label(str(_art['design']), want), 60)}", _small_style))
            _story.append(Spacer(1, 4))
        # What the list leaves out, said under it: the PDF is read on its own.
        _note = (T["cut"].format(n=len(top_articles), total=n_listable) if n_listable > len(top_articles)
                 else T["all"].format(n=len(top_articles)))
        _story.append(Paragraph(f"<i>{_pdf_text(_note, 600)}</i>", _small_style))

    _story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#e5e7eb"), spaceBefore=16))
    _story.append(Paragraph(T["footer"], _small_style))
    _doc.build(_story)
    _buf.seek(0)
    from fastapi.responses import Response as _Resp
    return _Resp(content=_buf.read(), media_type="application/pdf",
                 headers={"Content-Disposition": f'attachment; filename="evidence_brief_{scenario_id}.pdf"',
                          "X-Brief-Articles": str(len(top_articles)),
                          "X-Brief-Articles-Total": str(n_listable)})


# ─── EVIDENCE BRIEF LLM AUTOMATIQUE ──────────────────────────────────────────

_BRIEF_GENERATION_JOBS: dict[str, dict] = {}
register_job_registry("brief", _BRIEF_GENERATION_JOBS)

# Version du CONTEXTE du brief, partagée par l'écrivain et le lecteur du cache. Une SEULE
# constante, parce que les deux ont divergé une fois (« v4 » écrit, « v3 » cherché) :
# l'empreinte ne correspondait plus jamais, /evidence-brief/llm répondait « génération en
# cours » indéfiniment, relançait un thread à chaque sondage, et le PDF sortait sans sa
# partie narrative. Changer cette valeur invalide UNE fois les briefs existants.
BRIEF_CONTEXT_VERSION = "brief-v4-full-corpus-digest"


def _generate_evidence_brief_llm(scenario_id: str, force: bool = False, lang: str | None = None,
                                 progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    """
    Génère un Evidence Brief narratif complet via LLM à partir des articles
    au-dessus du seuil de similarité (ou validés humainement).
    Sauvegarde le résultat dans scenario_settings.evidence_brief_json.

    `progress(phase)` : le signe de vie du job qui héberge la génération (audit A5-05).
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
            logger.warning(f"Evidence brief {scenario_id}: progress callback: {_pe}")

    threshold = _get_scenario_threshold(scenario_id)
    # Résumés/PICO/texte intégral pour les 30 articles du contexte seulement ; les
    # autres lignes (légères) servent aux statistiques et à l'empreinte du corpus.
    articles = _get_above_threshold_articles(scenario_id, threshold, include_fulltext=True,
                                             fulltext_query=_get_scenario_name(scenario_id),
                                             fulltext_top_docs=30, fulltext_char_cap=2800,
                                             full_rows=30)

    if not articles:
        return {"error": _msg(lang, "Aucun article au-dessus du seuil pour générer le brief.",
                              "No article above the threshold to generate the brief.")}

    # Cache par EMPREINTE DU CORPUS (+ seuil + langue), et non plus par âge (< 24h).
    # On ne régénère que si le sous-ensemble pertinent, le seuil ou la langue ont
    # changé - l'ancien cache « 24h » régénérait un corpus inchangé ET servait un
    # brief périmé (mauvaise langue / corpus modifié) tant qu'il avait moins de 24h.
    # v4 : le prompt porte désormais le digest du corpus COMPLET (et plus seulement les
    # 30 articles reproduits). Le suffixe invalide une fois les briefs écrits sans lui.
    _brief_fp = _evidence_fingerprint([a["id"] for a in articles], threshold, lang, BRIEF_CONTEXT_VERSION)
    # The analysis the brief is written over (step 5: pooled estimates and parameters), read
    # BEFORE the cache: a brief written before the analysis, or before it changed, is not this
    # analysis's brief. Its print is kept BESIDE the corpus's, never in it: the page's reader
    # (`get_llm_evidence_brief`) judges a brief fresh on the corpus alone, without paying for
    # the pooling on every read, and a print folded into the corpus's would have made every
    # brief written over an analysis read as stale forever. "" without an analysis, as the
    # briefs written before it carry, so a review without one keeps its brief.
    _analysis_block, _analysis_fp = _analysis_print(scenario_id)
    # How far the map has read this subset (PICO, findings, concepts, cards, full texts): the
    # digest the brief is written over moves with it while no relevant id does. A brief written
    # while part of the corpus was unread is not this corpus's brief once it is read; kept
    # beside the fingerprint, like the analysis's (`digest.map_state`).
    from .digest import map_state, map_state_moved
    _map = map_state(scenario_id, threshold)
    if not force:
        _cached = stored_llm_brief(scenario_id)
        if (_cached and _cached.get("_corpus_fingerprint") == _brief_fp
                and (_cached.get("_analysis_fingerprint") or "") == _analysis_fp
                and not map_state_moved(_cached.get("_map_state"), _map)):
            # Confirmé : ce rapport est bien celui que ce corpus produit, et on vient de le
            # vérifier. La date le dit, sans appel de modèle.
            #
            # Deux règles de péremption se contredisaient. Celle-ci est la précise : le
            # sous-ensemble pertinent, le seuil et la langue sont inchangés, donc le
            # modèle réécrirait mot pour mot. Le panneau de complétude, lui, compare des
            # DATES, et une passe de scoring qui écrit un score datait le corpus sans rien
            # changer au sous-ensemble : deux des quatre revues des partenaires lisaient
            # « rapport plus vieux que le corpus », le bouton répondait « fait », et la
            # date ne bougeait pas. Un bouton qui dit avoir travaillé sans rien changer est
            # pire qu'un bouton absent.
            #
            # `_meta.generated_at`, DANS le rapport, reste la date d'ÉCRITURE : c'est elle
            # que la page montre (« écrit le … sur n articles »), et seulement quand le
            # corpus a bougé, c'est-à-dire quand aucune confirmation n'a eu lieu.
            _confirm_brief_is_current(scenario_id)
            return _cached

    _beat("context")
    scenario_name = _get_scenario_name(scenario_id)

    # Préparer le contexte : top 30 articles. Trois niveaux de texte, du plus
    # structuré au plus brut : PICO (structure) + abstract (récit) + extrait du
    # TEXTE INTÉGRAL quand disponible (méthodes/résultats que l'abstract résume).
    # Le LLM voit ainsi le texte réel des articles, pas seulement leur PICO.
    context_articles = []
    for a in articles[:30]:
        pj = a.get("pico_json") or {}
        _ca = {
            # L'identifiant est reproduit POUR ÊTRE CITÉ : c'est lui qui rend une
            # affirmation du brief vérifiable, en la rattachant à une ligne du corpus que
            # le relecteur peut ouvrir. Sans lui, le modèle ne pouvait citer qu'un titre,
            # et une citation qu'on ne peut pas résoudre ne se vérifie pas.
            "id": a.get("id"),
            "title": a.get("title", ""),
            "year": a.get("year"),
            "journal": a.get("journal", ""),
            "citation_count": a.get("citation_count"),
            "study_design": a.get("study_design") or pj.get("study_design", ""),
            "screening_status": a.get("screening_status"),
            "P": pj.get("population", pj.get("P", "")),
            "I": pj.get("intervention", pj.get("I", "")),
            "C": pj.get("comparator", pj.get("C", "")),
            "O": pj.get("outcome", pj.get("O", "")),
            # Rempli désormais par chaque rédacteur PICO (api/pico_map) : il était lu ici et
            # toujours vide, puisque aucun ne le demandait au modèle.
            "key_finding": pj.get("key_finding", pj.get("conclusion", "")),
            "finding_direction": pj.get("finding_direction", ""),
            "abstract": (a.get("abstract") or "")[:1500],
        }
        _ft = (a.get("fulltext") or "").strip()
        if _ft:
            _ca["fulltext_excerpt"] = _ft
        context_articles.append(_ca)

    context_str = _json.dumps(context_articles, ensure_ascii=False, indent=2)

    # Le brief parle au nom du corpus ENTIER : le digest (agrégats calculés sur TOUS les
    # articles pertinents, sans échantillonnage) précède les articles reproduits, qui ne
    # sont là que pour citer. Avant, le modèle lisait 30 articles sur 2 732 et annonçait
    # pourtant le total : les distributions décrites étaient celles de son échantillon.
    from .digest import corpus_digest, digest_coverage_note, digest_to_prompt
    _digest = corpus_digest(scenario_id, threshold)
    _digest_block = digest_to_prompt(_digest)
    _coverage = digest_coverage_note(_digest, len(context_articles))
    # Ce que l'extraction structurée a trouvé (sexe, âge, profession, CAP, EPI...), compté
    # sur TOUS les articles pertinents déjà extraits, avec son dénominateur : l'assistant le
    # recevait, le brief non. Bloc vide tant que rien n'est extrait.
    # A generic review (scenario_store, PROFILES) reads no One Health template: its articles
    # may carry one, made for another review, that is not this review's to report.
    from .extraction import extraction_digest, extraction_to_prompt
    from .scenario_store import is_one_health
    _extraction_block = (extraction_to_prompt(extraction_digest(scenario_id, threshold))
                         if is_one_health(scenario_id) else "")
    _extraction_part = f"\n{_extraction_block}\n" if _extraction_block else ""
    # The analysis (step 5 of the review, read above): what the studies say TOGETHER, the pooled
    # proportions and odds ratios of the extraction and the pooled epidemiological parameters,
    # computed over every extracted and verified row. The brief comes after it and cites it; it
    # was written without it, so its figures were the model's reading of a few abstracts.
    _analysis_part = f"\n{_analysis_block}\n" if _analysis_block else ""

    # Stats corpus (sur TOUS les articles pertinents : `has_pico` est renseigné pour
    # chaque ligne, `pico_json` seulement pour les 30 du contexte).
    total = len(articles)
    included = sum(1 for a in articles if a.get("screening_status") == "included")
    with_pico = sum(1 for a in articles if a.get("has_pico") or a.get("pico_json"))
    years = [a["year"] for a in articles if a.get("year")]
    year_range = f"{min(years)}-{max(years)}" if years else "N/A"

    study_designs = {}
    for a in articles:
        pj = a.get("pico_json") or {}
        d = a.get("study_design") or pj.get("study_design", "Non classifié")
        study_designs[d] = study_designs.get(d, 0) + 1

    top_designs = sorted(study_designs.items(), key=lambda x: -x[1])[:5]

    # Plafond GRADE déterministe d'après les devis présents : on empêche le LLM de
    # surclasser un corpus observationnel. En GRADE strict, toute étude
    # observationnelle (cohorte, cas-témoins, transversale, série de cas) démarre
    # en certitude FAIBLE ; seuls les essais randomisés et leurs synthèses peuvent
    # soutenir une certitude élevée.
    #
    # Calculé par `corpus_ceiling`, sur les devis de TOUS les articles pertinents, et
    # partagé avec le barème des affirmations : c'était une liste de mots-clés en ligne
    # ici et il en aurait fallu une seconde pour les affirmations, donc deux règles à
    # faire dériver l'une de l'autre.
    _ceiling_label, _grade_ceiling = corpus_ceiling(study_designs.keys())

    system_prompt = """Tu es un expert en sciences de la santé et en revue systématique de la littérature scientifique.
Tu génères des Evidence Briefs complets, rigoureux et structurés.
Tu dois produire un JSON structuré avec tous les champs demandés.
Sois précis, factuel, et base-toi exclusivement sur les articles fournis.
Ce que les études ont trouvé se lit d'abord dans le bloc RESULTATS, compté sur tout le corpus
pertinent : un article reproduit illustre un résultat, il ne fait pas une tendance.
Ne pas utiliser de tiret cadratin (em dash). Utiliser des tirets simples (-) si nécessaire.""" + _llm_lang_directive(lang)

    user_prompt = f"""Génère un Evidence Brief complet pour le scénario de recherche : "{scenario_name}"

{_digest_block or f"Corpus : {total} articles ({year_range}), {with_pico} avec PICO extrait, {included} validés humainement."}
Designs d'étude principaux : {', '.join(f'{d} ({n})' for d, n in top_designs)}.
{_extraction_part}{_analysis_part}
{_coverage}

Articles reproduits ({len(context_articles)} les plus proches de la question du scénario, dans l'ordre de pertinence du corpus ; pour citer et illustrer, pas pour conclure) :
{context_str}

RÈGLES GRADE (strict) pour « evidence_level » et « grade_recommendation » :
- Le niveau de preuve part du DEVIS d'étude. Essais randomisés et méta-analyses/revues
  systématiques d'essais → certitude potentiellement Forte. TOUTE étude observationnelle
  (cohorte, cas-témoins, transversale, série/rapport de cas) démarre en certitude FAIBLE.
  Ne JAMAIS classer des cas-témoins ou des cohortes en preuve « Forte ».
- « evidence_level » reflète la MEILLEURE preuve du corpus, plafonnée par le devis.
  Plafond estimé d'après les devis présents : {_grade_ceiling}.
- « grade_recommendation » suit le niveau de preuve : A uniquement si preuves Fortes et
  cohérentes (essais/méta-analyses) ; B si preuves modérées ; C si preuves faibles
  (corpus observationnel) ; D si très faibles / avis d'experts ; GPP pour une bonne
  pratique sans preuve directe.

Génère un JSON avec EXACTEMENT ces champs :
{{
  "executive_summary": "Résumé exécutif en 3-4 phrases synthétisant les principales conclusions",
  "clinical_context": "Contexte clinique et importance du sujet (2-3 paragraphes)",
  "key_findings": ["Finding 1", "Finding 2", "Finding 3", "Finding 4", "Finding 5"],
  "recommended_actions": ["Action 1", "Action 2", "Action 3", "Action 4"],
  "evidence_synthesis": "Synthèse narrative détaillée des évidences (4-6 paragraphes)",
  "population_summary": "Résumé des populations étudiées",
  "intervention_summary": "Résumé des interventions/expositions étudiées",
  "outcome_summary": "Résumé des outcomes mesurés",
  "methodological_quality": "Évaluation de la qualité méthodologique globale",
  "limitations": ["Limite 1", "Limite 2", "Limite 3"],
  "research_gaps": ["Gap 1", "Gap 2", "Gap 3"],
  "clinical_implications": "Implications cliniques pratiques (2-3 paragraphes)",
  "implementation_recommendations": ["Recommandation 1", "Recommandation 2", "Recommandation 3"],
  "evidence_level": "Niveau de preuve global (Fort/Modéré/Faible/Insuffisant)",
  "grade_recommendation": "Grade de recommandation (A/B/C/D/GPP)",
  "future_research": "Directions pour la recherche future",
  "claims": [
    {{"claim": "Une affirmation vérifiable, en une phrase",
      "article_ids": [12, 34],
      "reasoning": "Ce que ces articles établissent, et ce qu'ils n'établissent pas"}}
  ],
  "key_references": [
    {{"title": "...", "year": ..., "journal": "...", "key_contribution": "..."}}
  ]
}}

CITATIONS DANS LE TEXTE : place des appels de citation `[12]` ou `[12, 34]` dans les champs
narratifs (`executive_summary`, `clinical_context`, `evidence_synthesis`,
`population_summary`, `intervention_summary`, `outcome_summary`,
`methodological_quality`, `clinical_implications`, `future_research`, et les listes
`key_findings`, `recommended_actions`, `implementation_recommendations`, `limitations`,
`research_gaps`), en utilisant UNIQUEMENT les identifiants des articles reproduits
ci-dessus. Chaque appel est renuméroté vers une bibliographie construite depuis la base ;
un identifiant inconnu reste visible dans le texte suivi d'un `?` et est listé comme non
résolu. Une phrase qui rapporte un résultat sans appel de citation n'est pas vérifiable :
cite, ou n'affirme pas.

RÈGLES pour « claims » (4 à 8 affirmations) :
- `article_ids` ne contient QUE des identifiants présents dans les articles reproduits
  ci-dessus. Chaque identifiant est vérifié contre le corpus : un identifiant absent est
  rapporté comme non vérifié à côté de l'affirmation, visible par le relecteur.
- N'INDIQUE PAS de niveau de preuve, de force ou de grade dans une affirmation. La force
  est CALCULÉE à partir des devis des articles cités et du plafond du corpus, pas
  déclarée. Une affirmation qui s'auto-évalue serait évaluée par ce qu'on évalue.
- Une affirmation porte sur le corpus, pas sur un article. Si un seul article la soutient,
  cite-le quand même : le barème abaisse d'un niveau une affirmation à une seule étude.
- `reasoning` dit aussi ce que les articles cités NE montrent pas (population, devis,
  horizon), car c'est ce qui distingue une affirmation défendable d'un résumé.
Retourne UNIQUEMENT le JSON valide."""

    try:
        # 90 s suffisait pour un plafond de 3000 jetons ; il ne suffit pas pour 12 000. À
        # la cadence observée de ces modèles (~200 jetons/s), un brief complet demande une
        # minute de génération, et un dépassement remplacerait simplement une erreur par
        # une autre. La génération tourne dans un thread de fond avec un statut interrogé
        # par l'interface, donc la latence ne bloque personne.
        client = _OAI(timeout=300.0, purpose="evidence_brief")
        _beat("llm")
        # The model is read once for the generation: the shorter retry goes to the same one,
        # and the provenance below names what this generation asked for. Each answer is kept:
        # the last one is the text of the brief, and it names the model that served it.
        write_model = _model("write")
        # The writing's own effort (the panel's LLM_REASONING_EFFORT_WRITING), read once with the
        # model: the shorter retry is asked at the same one, and the provenance names it.
        write_effort = _writing_effort()
        answers: list[Any] = []

        def _ask(messages):
            answer = client.chat.completions.create(
                model=write_model,
                reasoning_effort=write_effort,
                messages=messages,
                temperature=0.2,
                # 3000 coupait le brief EN PLEINE CHAÎNE : les dix-sept champs demandés
                # ci-dessus, dont quatre de plusieurs paragraphes, font 18 000 caractères de
                # français, et le JSON tronqué remontait comme « Unterminated string starting
                # at char 18273 », c'est-à-dire comme un bug d'analyse. Le plafond n'est pas là
                # pour dimensionner la réponse mais pour borner un emballement : largement
                # au-dessus d'un brief complet, et borné. 12 000 jetons de sortie coûtent
                # 1,4 centime ; un brief tronqué coûte le brief.
                max_tokens=12000,
                response_format={"type": "json_object"},
            )
            answers.append(answer)
            return answer

        # Coupé malgré tout au plafond : redemandé une fois, plus court, plutôt que perdu.
        brief = _json.loads(json_completion(
            _ask, [{"role": "system", "content": system_prompt},
                   {"role": "user", "content": user_prompt}],
            f"evidence brief {scenario_id}"))
        # Le niveau global dans la langue du brief (le gabarit le propose en français).
        if brief.get("evidence_level"):
            brief["evidence_level"] = brief_level(brief["evidence_level"], lang)

        # Les affirmations sont VÉRIFIÉES puis NOTÉES ici, après le modèle et hors de son
        # atteinte : chaque identifiant cité est confronté aux articles pertinents de ce
        # scénario, et la force vient du barème (`claim_strength`) et non du texte généré.
        brief["claims"] = attach_claim_strength(
            brief.get("claims"), {a["id"]: a for a in articles if a.get("id") is not None},
            ceiling=_ceiling_label)

        # Ajouter les métadonnées
        from .scenario_store import threshold_provenance as _thr_provenance  # lazy: provenance du seuil
        brief["_meta"] = {
            "scenario_id": scenario_id,
            "scenario_name": scenario_name,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "articles_used": total,
            "articles_above_threshold": total,
            "threshold": threshold,
            # Le seuil était-il CHOISI (sinon « par défaut, non choisi »), et combien
            # d'articles restent hors du sous-ensemble faute de score.
            **_thr_provenance(scenario_id),
            "human_validated": included,
            "year_range": year_range,
            "study_designs": dict(top_designs),
            "auto_generated": True,
            # Le modèle qui a RÉELLEMENT écrit ce brief, et l'effort de raisonnement avec
            # lui. C'était « gpt-4.1 » en dur : faux depuis que le rôle `write` a changé,
            # et c'est le champ de provenance qu'un article reprend. Le test qui interdit
            # les noms de modèles en dur ne cherchait que les affectations `model = "..."`
            # et passait devant une valeur de dictionnaire.
            # Read off the answer, not the setting: the model that served it (with Claude's
            # server-side refusal fallback, another model than the one asked for, then named
            # in `fallback_from`), its provider, and the effort the request was actually sent
            # at (`llm_usage.provenance`): `model`, `provider`, `reasoning_effort`, and for
            # Claude `thinking`.
            **_provenance(answers[-1] if answers else None, write_model, write_effort),
            # Le plafond que le barème des affirmations a appliqué : sans lui, une force
            # « Faible » ne se distingue pas d'un plafonnement par le corpus.
            "grade_ceiling": _ceiling_label,
            # La langue du brief : le rapport citable s'écrit dans la même.
            "lang": "en" if (lang or "fr").lower().startswith("en") else "fr",
        }

        # Empreinte du corpus : sert de clé de cache « ne pas régénérer si inchangé »
        # (relue en tête de fonction). Stockée DANS le brief pour éviter une colonne.
        brief["_corpus_fingerprint"] = _brief_fp
        # And the analysis it cites, read with the key above (empty without one).
        brief["_analysis_fingerprint"] = _analysis_fp
        # And how far the map had read the subset (None when the count failed).
        brief["_map_state"] = _map
        # Ce SUR QUOI il a été écrit, pour pouvoir le servir daté quand le corpus a bougé
        # plutôt que de le jeter : « écrit le 18 octobre sur 1 019 articles » se lit, une
        # page vide ne se lit pas.
        brief["_corpus_n"] = len(articles)
        brief["_threshold"] = threshold

        # Sauvegarder en DB, dans la colonne du RAPPORT (jamais celle du portrait).
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO scenario_settings (scenario_id, evidence_brief_llm_json, brief_generated_at, updated_at)
                VALUES (:sid, CAST(:brief AS jsonb), NOW(), NOW())
                ON CONFLICT (scenario_id) DO UPDATE
                SET evidence_brief_llm_json = CAST(:brief AS jsonb),
                    brief_generated_at = NOW(),
                    updated_at = NOW()
            """), {"sid": scenario_id, "brief": _json.dumps(brief)})

        logger.info(f"Evidence Brief LLM généré pour {scenario_id}: {len(context_articles)} articles.")
        return brief

    except Exception as e:
        logger.error(f"Evidence Brief LLM {scenario_id}: {e}", exc_info=True)
        return {"error": str(e)}


@app.post("/scenarios/{scenario_id}/evidence-brief/generate")
def generate_evidence_brief(scenario_id: str, force: bool = False, lang: str | None = Query(None), _: None = Depends(require_api_key)) -> dict[str, Any]:
    """
    Déclenche la génération asynchrone de l'Evidence Brief LLM.
    """
    import threading
    import time

    # Le job bat entre ses phases et n'est tenu pour mort qu'après GENERATION_JOB_STALE_S de
    # silence : avec les 180 s communes comptées depuis le départ, un brief de trois minutes
    # laissait un second clic lancer une seconde génération à côté de la première
    # (audit A5-05).
    if _job_is_active(_BRIEF_GENERATION_JOBS.get(scenario_id), stale_after=GENERATION_JOB_STALE_S):
        return {"status": "already_running", "scenario_id": scenario_id}

    _BRIEF_GENERATION_JOBS[scenario_id] = {"status": "running", "started_at": time.time(),
                                           "heartbeat": time.time()}

    def _run():
        try:
            result = _generate_evidence_brief_llm(
                scenario_id, force=force, lang=lang,
                progress=lambda phase: _job_beat(_BRIEF_GENERATION_JOBS, scenario_id, phase=phase))
            if "error" in result:
                _BRIEF_GENERATION_JOBS[scenario_id] = {"status": "error", "error": result["error"]}
            else:
                _BRIEF_GENERATION_JOBS[scenario_id] = {"status": "done", "generated_at": result.get("_meta", {}).get("generated_at")}
        except Exception as e:
            # Without this, an exception (or a killed thread) leaves status stuck
            # at "running" and every retry returns "already_running" forever.
            logger.error(f"Evidence Brief job {scenario_id}: {e}", exc_info=True)
            _BRIEF_GENERATION_JOBS[scenario_id] = {"status": "error", "error": str(e)}

    threading.Thread(target=_run, daemon=True).start()
    return {"status": "started", "scenario_id": scenario_id}


@app.get("/scenarios/{scenario_id}/evidence-brief/generate/status")
def get_brief_generation_status(scenario_id: str) -> dict[str, Any]:
    """Statut du job de génération du brief LLM."""
    return _BRIEF_GENERATION_JOBS.get(scenario_id, {"status": "idle"})


def with_resolved_references(brief: dict, scenario_id: str,
                             relevant: list[dict] | None = None) -> dict:
    """The brief with its citations renumbered and a reference list attached.

    The model is asked to cite by article id, which is the only handle it has. Left
    as written, the reader saw `[8472]`: a database key, pointing at nothing they can
    open. Resolved here at SERVE time rather than baked into the cache, so the
    numbering always matches the articles the corpus holds now.

    The same three helpers the citable report uses, so the numbering on screen, in the
    PDF and in the document agree. An id the corpus cannot resolve is left visible and
    counted, never quietly dropped.

    `relevant`: the relevant rows the caller has already loaded (`full_rows=0`, at the
    scenario's threshold). The brief's GET loaded them for its fingerprint and this
    function loaded them again, twice per poll (audit A5-18)."""
    from .relevance import _get_above_threshold_articles          # lazy: chargé après
    from .report import cited_ids, renumber                       # lazy: chargé après

    ids = cited_ids(brief)
    if not ids:
        return brief
    rows = relevant if relevant is not None else (_get_above_threshold_articles(scenario_id, full_rows=0) or [])
    by_id = {int(a["id"]): a for a in rows if a.get("id") is not None}

    numbers: dict[int, int] = {}
    references: list[dict[str, Any]] = []
    notices = notices_for(ids)
    for article_id in ids:
        article = by_id.get(article_id)
        if article is None:
            continue
        numbers[article_id] = len(references) + 1
        doi = (article.get("doi") or "").strip()
        url = (article.get("url") or "").strip()
        if not url and doi:
            url = f"https://doi.org/{doi}"
        if not url and article.get("pmid"):
            url = f"https://pubmed.ncbi.nlm.nih.gov/{article['pmid']}/"
        references.append({
            "n": len(references) + 1, "id": article_id,
            "title": article.get("title"), "authors": article.get("authors"),
            "year": article.get("year"), "journal": article.get("journal"),
            "doi": doi or None, "url": url or None,
            "notice": notices.get(article_id),
        })

    out = dict(brief)
    unresolved: list[int] = []
    from .report import _LIST_FIELDS, _NARRATIVE_FIELDS
    for field, _ in _NARRATIVE_FIELDS:
        if isinstance(out.get(field), str):
            out[field], missing = renumber(out[field], numbers)
            unresolved += [m for m in missing if m not in unresolved]
    for field, _ in _LIST_FIELDS:
        if isinstance(out.get(field), list):
            rewritten = []
            for item in out[field]:
                if isinstance(item, str):
                    item, missing = renumber(item, numbers)
                    unresolved += [m for m in missing if m not in unresolved]
                rewritten.append(item)
            out[field] = rewritten
    for claim in (out.get("claims") or []):
        if isinstance(claim, dict) and claim.get("article_ids"):
            claim["reference_numbers"] = [numbers[i] for i in claim["article_ids"]
                                          if i in numbers]
    out["references"] = references
    out["unresolved_citations"] = unresolved
    return out


@app.get("/scenarios/{scenario_id}/evidence-brief/llm")
def get_llm_evidence_brief(scenario_id: str, lang: str | None = Query(None)) -> dict[str, Any]:
    """
    Le rapport est TOUJOURS servi s'il existe. Quand le corpus a bougé depuis son
    écriture, ou qu'il a été écrit dans une autre langue, il arrive DATÉ (`stale`, la date,
    le nombre d'articles sur lesquels il a été écrit, le nombre d'aujourd'hui, sa langue) :
    un rapport vieux se lit et se juge, une page vide ne se lit pas. Il n'était pas servi
    du tout, et comme un GET ne dépense pas, il ne se régénérait pas non plus : le panneau
    restait vide pour toujours, et c'est ce que les relecteurs signalaient comme « le
    rapport disparaît ». La régénération reste derrière son POST, qui porte la clé.
    """
    threshold = _get_scenario_threshold(scenario_id)
    articles = _get_above_threshold_articles(scenario_id, threshold, full_rows=0)   # ids/statuts seulement
    # Le rapport est cherché AVANT l'état du corpus : un seuil relevé, un screening en
    # cours ou une recherche relancée peuvent rendre le sous-ensemble momentanément vide,
    # et la page répondait alors « aucun article au-dessus du seuil » en passant sous
    # silence un rapport qui existe. L'état du corpus est un fait à part, dit à côté.
    brief = stored_llm_brief(scenario_id)
    if not articles and not brief:
        return {"status": "empty", "message": _msg(lang,
                "Aucun article au-dessus du seuil. Ajoutez des articles ou abaissez le seuil de similarité.",
                "No article above the threshold. Add articles or lower the similarity threshold.")}

    _want_fp = _evidence_fingerprint([a["id"] for a in articles], threshold, lang,
                                     BRIEF_CONTEXT_VERSION) if articles else ""

    if brief:
        # The corpus, and how far the map has read it: a brief written over a part of the
        # subset still unread is not current once the rest is read (`digest.map_state`).
        from .digest import map_state, map_state_moved
        _map_moved = bool(articles) and map_state_moved(brief.get("_map_state"), map_state(scenario_id, threshold))
        fresh = (brief.get("_corpus_fingerprint") == _want_fp and not _map_moved
                 and not brief.get("_analysis_moved"))
        brief["_cached"] = True
        brief["stale"] = not fresh
        brief["_map_moved"] = _map_moved
        if not fresh:
            # Ce qui a changé, dit en chiffres : le relecteur décide de régénérer ou non.
            brief["_corpus_now"] = len(articles)
            brief["_lang_asked"] = (lang or "fr").lower()[:2]
            brief["_lang_written"] = str(brief.get("lang") or "fr").lower()[:2]
            brief["_lang_mismatch"] = brief["_lang_written"] != brief["_lang_asked"]
        # À la lecture aussi : les briefs écrits avant la normalisation la reçoivent
        # sans être régénérés.
        if brief.get("evidence_level"):
            brief["evidence_level"] = brief_level(brief["evidence_level"], lang)
        return with_resolved_references(brief, scenario_id, articles)

    # Si un job précédent a ÉCHOUÉ, renvoyer l'erreur au lieu de relancer la
    # génération à chaque appel : sinon un échec persistant (mauvaise sortie LLM,
    # quota) boucle en regénération à chaque poll côté front. Le bouton
    # « régénérer » (POST force) reste la voie de reprise explicite.
    _bj = _BRIEF_GENERATION_JOBS.get(scenario_id, {})
    if _bj.get("status") == "error":
        return {"status": "error", "message": _bj.get("error", "Échec de la génération du brief.")}

    # ── Un GET ne DÉPENSE pas ───────────────────────────────────────────────
    # Cette ligne appelait `generate_evidence_brief`, qui est pourtant déclaré avec
    # `Depends(require_api_key)` : invoqué comme une fonction ordinaire, la dépendance
    # ne s'applique pas. N'importe quel GET non authentifié lançait donc une génération
    # LLM complète et ÉCRASAIT le brief en cache, une fois par langue et par changement
    # de corpus. La génération reste derrière son POST, qui porte la clé.
    _job = _BRIEF_GENERATION_JOBS.get(scenario_id, {})
    if _job.get("status") == "running":
        return {"status": "generating",
                "message": _msg(lang, "Génération en cours, réessayez dans 30 secondes.",
                                "Generating, try again in 30 seconds.")}
    return {"status": "not_generated",
            "message": _msg(lang,
                            "Aucune note de synthèse à jour pour ce corpus et cette langue. "
                            "Lancez la génération depuis le bouton dédié.",
                            "No up-to-date evidence brief for this corpus and language. "
                            "Start the generation from its own button.")}
