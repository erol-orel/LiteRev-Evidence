"""The risk-of-bias tools, their domains, their answers and their own algorithms. PURE: no
database, no model call, no route. api/risk_of_bias.py reads a paper with these and keeps what
a reviewer decides.

WHY THIS FILE EXISTS. Until now the only appraisal of a study was one label the model wrote
inside the reading card (`bias_risk`: low, moderate, high, unclear), from the abstract and an
excerpt, with no domain, no justification, no quote, and no way for anyone to correct it
(audit extraction_rob-1, analysis_synthesis-6). A label is not an appraisal: a reviewer judges
a study domain by domain, with the sentence of the paper that supports each judgement, and the
overall judgement follows the tool's own algorithm, never a feeling and never an average.

WHAT IS HERE, AND WHY THESE TOOLS (owner's decision, 29 December 2026).

- **RoB 2** (Cochrane, 2019) for a randomised trial: five domains, the signalling questions
  answered yes / probably yes / probably no / no / no information, the domain judged low risk,
  some concerns or high risk.
- **ROBINS-I** (2016) for a non-randomised study of an INTERVENTION: seven domains judged low,
  moderate, serious, critical or no information.
- **ROBINS-E** (2023) for an observational study of an EXPOSURE: seven domains of its own, the
  same five judgements. It is a tool apart from ROBINS-I, not a renaming: a One Health review
  asks about exposures (a farm, a market, a contact with an animal), and the questions of the
  intervention tool do not fit.
- **Newcastle-Ottawa** (cohort and case-control), SECONDARY and for compatibility with reviews
  that use it: stars per item. The stars are counted and never turned into an overall risk of
  bias; the tool's own entry says so, and `overall_judgement` refuses to invent one.
- **JBI prevalence** (2017) for a prevalence study: nine questions yes / no / unclear / not
  applicable. JBI gives no algorithm: the decision (include, exclude, seek further
  information) belongs to the reviewer, and the answers are counted beside it.

NEVER ALL THE TOOLS ON ONE STUDY. `choose_tool` names ONE tool for a paper, from its design and
from what the review asks (an intervention or an exposure), and says why in both languages. A
design that no tool covers (a model, a guideline, a review, a case report) is told so plainly,
rather than appraised with a tool that was not made for it. QUADAS-2 (diagnostic accuracy) will
be added when the app reads such studies.

HOW A TOOL IS USED (api/risk_of_bias.py): the model answers each signalling question with a
justification and a quote from the article, a reviewer validates or changes every answer, the
domain judgements follow, and the overall judgement is computed by `overall_judgement`. A
reviewer may override it, and the override is kept with its reason, never silently.
"""
from __future__ import annotations

from typing import Any

# ─────────────────────────────────────────────────────────────────────────────
# The answers
# ─────────────────────────────────────────────────────────────────────────────
#: The answers to a signalling question, by answer set. "ni" is "no information": an honest
#: non-answer, never read as a reassuring one.
ANSWERS: dict[str, tuple[tuple[str, str, str], ...]] = {
    # RoB 2, ROBINS-I and ROBINS-E share the five-step scale of the signalling questions.
    "signalling": (("y", "Yes", "Oui"), ("py", "Probably yes", "Probablement oui"),
                   ("pn", "Probably no", "Probablement non"), ("n", "No", "Non"),
                   ("ni", "No information", "Pas d'information")),
    # JBI: the appraisal checklist of a prevalence study.
    "jbi": (("y", "Yes", "Oui"), ("n", "No", "Non"), ("u", "Unclear", "Incertain"),
            ("na", "Not applicable", "Sans objet")),
    # Newcastle-Ottawa: an item earns a star, or it does not.
    "star": (("star", "Star awarded", "Étoile attribuée"), ("none", "No star", "Pas d'étoile"),
             ("na", "Not applicable", "Sans objet")),
}

#: The judgement of a domain, by scale, from the least to the most serious. The last entry of
#: each scale is the honest non-answer and is NOT ranked as the most serious: `overall_judgement`
#: treats it apart.
JUDGEMENTS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "rob2": (("low", "Low risk of bias", "Risque de biais faible"),
             ("some_concerns", "Some concerns", "Quelques réserves"),
             ("high", "High risk of bias", "Risque de biais élevé")),
    "robins": (("low", "Low risk of bias", "Risque de biais faible"),
               ("moderate", "Moderate risk of bias", "Risque de biais modéré"),
               ("serious", "Serious risk of bias", "Risque de biais sérieux"),
               ("critical", "Critical risk of bias", "Risque de biais critique"),
               ("ni", "No information", "Pas d'information")),
    # The stars are not a judgement of bias: an item is awarded or it is not.
    "star": (("star", "Star awarded", "Étoile attribuée"), ("none", "No star", "Pas d'étoile"),
             ("na", "Not applicable", "Sans objet")),
    "jbi": (("y", "Yes", "Oui"), ("n", "No", "Non"), ("u", "Unclear", "Incertain"),
            ("na", "Not applicable", "Sans objet")),
}


def _q(key: str, en: str, fr: str) -> dict[str, str]:
    return {"key": key, "en": en, "fr": fr}


def _d(key: str, en: str, fr: str, questions: list[dict[str, str]]) -> dict[str, Any]:
    return {"key": key, "en": en, "fr": fr, "questions": questions}


# ─────────────────────────────────────────────────────────────────────────────
# RoB 2 (randomised trials)
# ─────────────────────────────────────────────────────────────────────────────
_ROB2_DOMAINS = [
    _d("randomisation", "Bias arising from the randomisation process",
       "Biais lié au processus de randomisation", [
           _q("allocation_sequence", "Was the allocation sequence random?",
              "La séquence d'allocation était-elle aléatoire ?"),
           _q("allocation_concealed", "Was the allocation sequence concealed until participants were enrolled and assigned?",
              "La séquence d'allocation était-elle masquée jusqu'à l'inclusion et l'affectation des participants ?"),
           _q("baseline_balance", "Do baseline differences between groups suggest a problem with the randomisation process?",
              "Les différences initiales entre les groupes suggèrent-elles un problème de randomisation ?"),
       ]),
    _d("deviations", "Bias due to deviations from intended interventions",
       "Biais lié aux écarts aux interventions prévues", [
           _q("participants_aware", "Were participants aware of their assigned intervention during the trial?",
              "Les participants connaissaient-ils l'intervention qui leur était attribuée ?"),
           _q("carers_aware", "Were carers and people delivering the interventions aware of the assigned intervention?",
              "Les soignants et les personnes administrant l'intervention la connaissaient-ils ?"),
           _q("appropriate_analysis", "Was an appropriate analysis used to estimate the effect of assignment to intervention?",
              "L'analyse utilisée pour estimer l'effet de l'attribution était-elle appropriée ?"),
       ]),
    _d("missing_data", "Bias due to missing outcome data",
       "Biais lié aux données de résultat manquantes", [
           _q("data_available", "Were data for this outcome available for all, or nearly all, participants randomised?",
              "Les données de cette issue étaient-elles disponibles pour tous, ou presque tous, les participants randomisés ?"),
           _q("missingness_depends", "Could missingness in the outcome depend on its true value?",
              "L'absence de données pourrait-elle dépendre de la valeur réelle de l'issue ?"),
       ]),
    _d("measurement", "Bias in measurement of the outcome",
       "Biais lié à la mesure de l'issue", [
           _q("method_appropriate", "Was the method of measuring the outcome appropriate?",
              "La méthode de mesure de l'issue était-elle appropriée ?"),
           _q("differ_between_groups", "Could measurement or ascertainment of the outcome have differed between groups?",
              "La mesure ou le recueil de l'issue a-t-il pu différer entre les groupes ?"),
           _q("assessor_aware", "Were outcome assessors aware of the intervention received?",
              "Les évaluateurs de l'issue connaissaient-ils l'intervention reçue ?"),
       ]),
    _d("reporting", "Bias in selection of the reported result",
       "Biais lié au choix du résultat rapporté", [
           _q("prespecified_plan", "Was the analysis carried out in accordance with a pre-specified plan finalised before unblinded outcome data were available?",
              "L'analyse a-t-elle suivi un plan préétabli, finalisé avant l'accès aux données non masquées ?"),
           _q("multiple_measurements", "Was the reported result selected from multiple outcome measurements within the outcome domain?",
              "Le résultat rapporté a-t-il été choisi parmi plusieurs mesures de la même issue ?"),
           _q("multiple_analyses", "Was the reported result selected from multiple analyses of the data?",
              "Le résultat rapporté a-t-il été choisi parmi plusieurs analyses des données ?"),
       ]),
]

# ─────────────────────────────────────────────────────────────────────────────
# ROBINS-I (non-randomised studies of an intervention)
# ─────────────────────────────────────────────────────────────────────────────
_ROBINS_I_DOMAINS = [
    _d("confounding", "Bias due to confounding", "Biais lié à la confusion", [
        _q("confounding_expected", "Is there potential for confounding of the effect of the intervention in this study?",
           "L'effet de l'intervention peut-il être confondu dans cette étude ?"),
        _q("controlled", "Did the authors use an appropriate analysis method that controlled for all the important confounding domains?",
           "Les auteurs ont-ils contrôlé tous les facteurs de confusion importants par une méthode appropriée ?"),
        _q("measured_well", "Were confounding domains measured validly and reliably by the variables available?",
           "Les facteurs de confusion ont-ils été mesurés de façon valide et fiable ?"),
    ]),
    _d("selection", "Bias in selection of participants into the study",
       "Biais lié à la sélection des participants", [
           _q("selection_related", "Was selection into the study related to the intervention and to the outcome?",
              "La sélection dans l'étude était-elle liée à l'intervention et à l'issue ?"),
           _q("start_of_followup", "Did start of follow-up and start of intervention coincide for most participants?",
              "Le début du suivi et le début de l'intervention coïncidaient-ils pour la plupart des participants ?"),
       ]),
    _d("classification", "Bias in classification of interventions",
       "Biais lié à la classification des interventions", [
           _q("clearly_defined", "Were intervention groups clearly defined?",
              "Les groupes d'intervention étaient-ils clairement définis ?"),
           _q("recorded_at_the_time", "Was the information used to define intervention groups recorded at the start of the intervention?",
              "L'information définissant les groupes a-t-elle été recueillie au début de l'intervention ?"),
           _q("influenced_by_outcome", "Could classification of the intervention have been affected by knowledge of the outcome?",
              "La classification de l'intervention a-t-elle pu être influencée par la connaissance de l'issue ?"),
       ]),
    _d("deviations", "Bias due to deviations from intended interventions",
       "Biais lié aux écarts aux interventions prévues", [
           _q("deviations_beyond", "Were there deviations from the intended intervention beyond what would be expected in usual practice?",
              "Y a-t-il eu des écarts à l'intervention prévue au-delà de la pratique habituelle ?"),
           _q("adherence", "Was adherence to the intervention, and any co-intervention, balanced between groups?",
              "L'observance de l'intervention, et toute co-intervention, étaient-elles équilibrées entre les groupes ?"),
       ]),
    _d("missing_data", "Bias due to missing data", "Biais lié aux données manquantes", [
        _q("data_complete", "Were outcome data available for all, or nearly all, participants?",
           "Les données de l'issue étaient-elles disponibles pour tous, ou presque tous, les participants ?"),
        _q("missingness_depends", "Could missingness in the outcome, the intervention or a confounder depend on its true value?",
           "L'absence de données pourrait-elle dépendre de leur valeur réelle ?"),
    ]),
    _d("measurement", "Bias in measurement of outcomes", "Biais lié à la mesure des issues", [
        _q("could_differ", "Could the outcome measure have differed between intervention groups?",
           "La mesure de l'issue a-t-il pu différer entre les groupes ?"),
        _q("assessor_aware", "Were outcome assessors aware of the intervention received?",
           "Les évaluateurs de l'issue connaissaient-ils l'intervention reçue ?"),
    ]),
    _d("reporting", "Bias in selection of the reported result",
       "Biais lié au choix du résultat rapporté", [
           _q("prespecified_plan", "Was the result reported in accordance with a pre-specified analysis plan?",
              "Le résultat a-t-il été rapporté conformément à un plan d'analyse préétabli ?"),
           _q("selected_from_many", "Was the reported result selected from multiple measurements, analyses or subgroups?",
              "Le résultat rapporté a-t-il été choisi parmi plusieurs mesures, analyses ou sous-groupes ?"),
       ]),
]

# ─────────────────────────────────────────────────────────────────────────────
# ROBINS-E (observational studies of an exposure)
# ─────────────────────────────────────────────────────────────────────────────
_ROBINS_E_DOMAINS = [
    _d("confounding", "Bias due to confounding", "Biais lié à la confusion", [
        _q("confounders_identified", "Were the important confounding factors of this exposure and outcome identified?",
           "Les facteurs de confusion importants de cette exposition et de cette issue ont-ils été identifiés ?"),
        _q("controlled", "Did the analysis control for those factors appropriately?",
           "L'analyse les a-t-elle contrôlés de façon appropriée ?"),
        _q("negative_controls", "Is there evidence, for instance from negative controls, that uncontrolled confounding remains?",
           "Y a-t-il des indices, par exemple des contrôles négatifs, d'une confusion résiduelle ?"),
    ]),
    _d("exposure_measurement", "Bias arising from measurement of the exposure",
       "Biais lié à la mesure de l'exposition", [
           _q("well_characterised", "Was the exposure well defined and measured with a valid method?",
              "L'exposition était-elle bien définie et mesurée par une méthode valide ?"),
           _q("measurement_error", "Could error in measuring the exposure depend on the outcome (recall, interviewer knowledge)?",
              "L'erreur de mesure de l'exposition a-t-elle pu dépendre de l'issue (mémoire, enquêteur informé) ?"),
           _q("changes_over_time", "Did the measurement capture the exposure over the whole period that matters?",
              "La mesure couvrait-elle l'exposition sur toute la période qui compte ?"),
       ]),
    _d("selection", "Bias in selection of participants into the study",
       "Biais lié à la sélection des participants", [
           _q("selection_related", "Was selection into the study, or into the analysis, related to both the exposure and the outcome?",
              "La sélection dans l'étude, ou dans l'analyse, était-elle liée à la fois à l'exposition et à l'issue ?"),
           _q("start_of_followup", "Did follow-up start at, or close to, the start of the exposure?",
              "Le suivi commençait-il au début de l'exposition, ou peu après ?"),
       ]),
    _d("post_exposure", "Bias due to post-exposure interventions",
       "Biais lié aux interventions postérieures à l'exposition", [
           _q("interventions_occurred", "Were there interventions after the exposure that could affect the outcome?",
              "Des interventions postérieures à l'exposition ont-elles pu agir sur l'issue ?"),
           _q("balanced", "Were those interventions balanced between exposure groups, or accounted for?",
              "Ces interventions étaient-elles équilibrées entre les groupes d'exposition, ou prises en compte ?"),
       ]),
    _d("missing_data", "Bias due to missing data", "Biais lié aux données manquantes", [
        _q("data_complete", "Were data on the exposure, the outcome and the confounders available for all, or nearly all, participants?",
           "Les données d'exposition, d'issue et de confusion étaient-elles disponibles pour tous, ou presque tous ?"),
        _q("missingness_depends", "Could missingness depend on the true value of the exposure or of the outcome?",
           "L'absence de données pourrait-elle dépendre de la valeur réelle de l'exposition ou de l'issue ?"),
    ]),
    _d("measurement", "Bias arising from measurement of the outcome",
       "Biais lié à la mesure de l'issue", [
           _q("method_appropriate", "Was the outcome measured with a valid and reliable method?",
              "L'issue a-t-elle été mesurée par une méthode valide et fiable ?"),
           _q("influenced_by_exposure", "Could measurement of the outcome have been influenced by knowledge of the exposure?",
              "La mesure de l'issue a-t-elle pu être influencée par la connaissance de l'exposition ?"),
       ]),
    _d("reporting", "Bias in selection of the reported result",
       "Biais lié au choix du résultat rapporté", [
           _q("prespecified_plan", "Was the result reported in accordance with a pre-specified analysis plan?",
              "Le résultat a-t-il été rapporté conformément à un plan d'analyse préétabli ?"),
           _q("selected_from_many", "Was the reported result selected from multiple exposure definitions, analyses or subgroups?",
              "Le résultat rapporté a-t-il été choisi parmi plusieurs définitions de l'exposition, analyses ou sous-groupes ?"),
       ]),
]

# ─────────────────────────────────────────────────────────────────────────────
# Newcastle-Ottawa (secondary, for compatibility) and JBI prevalence
# ─────────────────────────────────────────────────────────────────────────────
_NOS_DOMAINS = [
    _d("selection", "Selection", "Sélection", [
        _q("representativeness", "Is the exposed cohort, or the case group, representative of its population?",
           "La cohorte exposée, ou le groupe de cas, est-elle représentative de sa population ?"),
        _q("non_exposed", "Was the non-exposed cohort, or the control group, drawn from the same community?",
           "La cohorte non exposée, ou le groupe témoin, vient-elle de la même population ?"),
        _q("exposure_ascertainment", "Was the exposure ascertained from a secure record or a structured interview?",
           "L'exposition a-t-elle été établie à partir d'un registre fiable ou d'un entretien structuré ?"),
        _q("outcome_absent_at_start", "Was the outcome of interest absent at the start of the study?",
           "L'issue étudiée était-elle absente au début de l'étude ?"),
    ]),
    _d("comparability", "Comparability", "Comparabilité", [
        _q("main_factor", "Were the groups comparable on the most important factor, by design or analysis?",
           "Les groupes étaient-ils comparables sur le facteur le plus important, par le devis ou l'analyse ?"),
        _q("other_factors", "Were the groups comparable on any additional factor?",
           "Les groupes étaient-ils comparables sur un facteur supplémentaire ?"),
    ]),
    _d("outcome", "Outcome or exposure", "Issue ou exposition", [
        _q("assessment", "Was the outcome assessed by independent blind assessment or record linkage?",
           "L'issue a-t-elle été évaluée à l'aveugle ou par appariement de registres ?"),
        _q("follow_up_long", "Was the follow-up long enough for the outcome to occur?",
           "Le suivi était-il assez long pour que l'issue survienne ?"),
        _q("follow_up_complete", "Was the follow-up of the cohorts, or the response rate of the groups, adequate?",
           "Le suivi des cohortes, ou le taux de réponse des groupes, était-il satisfaisant ?"),
    ]),
]

_JBI_PREVALENCE_DOMAINS = [
    _d("sample", "The sample", "L'échantillon", [
        _q("frame_appropriate", "Was the sample frame appropriate to address the target population?",
           "La base de sondage était-elle appropriée à la population cible ?"),
        _q("recruited_appropriately", "Were study participants sampled in an appropriate way?",
           "Les participants ont-ils été échantillonnés de façon appropriée ?"),
        _q("sample_size", "Was the sample size adequate?", "La taille de l'échantillon était-elle suffisante ?"),
        _q("subjects_described", "Were the study subjects and the setting described in detail?",
           "Les sujets et le contexte de l'étude étaient-ils décrits en détail ?"),
        _q("coverage", "Was the data analysis conducted with sufficient coverage of the identified sample?",
           "L'analyse couvrait-elle une part suffisante de l'échantillon identifié ?"),
    ]),
    _d("measurement", "The measurement", "La mesure", [
        _q("valid_methods", "Were valid methods used for the identification of the condition?",
           "Des méthodes valides ont-elles été utilisées pour identifier la condition ?"),
        _q("standard_measurement", "Was the condition measured in a standard, reliable way for all participants?",
           "La condition a-t-elle été mesurée de façon standardisée et fiable pour tous les participants ?"),
    ]),
    _d("analysis", "The analysis", "L'analyse", [
        _q("statistical_analysis", "Was there appropriate statistical analysis?",
           "L'analyse statistique était-elle appropriée ?"),
        _q("response_rate", "Was the response rate adequate, or was a low response rate managed appropriately?",
           "Le taux de réponse était-il satisfaisant, ou un taux faible a-t-il été traité de façon appropriée ?"),
    ]),
]

#: The catalogue. `answers` names the answer set of the signalling questions, `scale` the
#: judgement scale of a domain, and `overall` how the tool reaches its overall judgement:
#: "algorithm" (the tool computes it), "stars" (a count, never a risk of bias) or "reviewer"
#: (the tool gives no algorithm and the decision is the reviewer's).
TOOLS: dict[str, dict[str, Any]] = {
    "rob2": {
        "en": "RoB 2 (randomised trials)", "fr": "RoB 2 (essais randomisés)",
        "answers": "signalling", "scale": "rob2", "overall": "algorithm",
        "source_en": "Cochrane risk-of-bias tool for randomised trials, version 2 (2019).",
        "source_fr": "Outil Cochrane d'évaluation du risque de biais des essais randomisés, version 2 (2019).",
        "domains": _ROB2_DOMAINS,
    },
    "robins_i": {
        "en": "ROBINS-I (non-randomised studies of an intervention)",
        "fr": "ROBINS-I (études non randomisées d'une intervention)",
        "answers": "signalling", "scale": "robins", "overall": "algorithm",
        "source_en": "Risk Of Bias In Non-randomised Studies of Interventions (2016).",
        "source_fr": "Risk Of Bias In Non-randomised Studies of Interventions (2016).",
        "domains": _ROBINS_I_DOMAINS,
    },
    "robins_e": {
        "en": "ROBINS-E (observational studies of an exposure)",
        "fr": "ROBINS-E (études observationnelles d'une exposition)",
        "answers": "signalling", "scale": "robins", "overall": "algorithm",
        "source_en": "Risk Of Bias In Non-randomised Studies of Exposures (2023).",
        "source_fr": "Risk Of Bias In Non-randomised Studies of Exposures (2023).",
        "domains": _ROBINS_E_DOMAINS,
    },
    "newcastle_ottawa": {
        "en": "Newcastle-Ottawa scale (secondary)", "fr": "Échelle de Newcastle-Ottawa (secondaire)",
        "answers": "star", "scale": "star", "overall": "stars",
        "source_en": "Newcastle-Ottawa scale for cohort and case-control studies. Kept for "
                     "reviews that report it: the stars are counted and are NEVER turned into "
                     "an overall risk of bias.",
        "source_fr": "Échelle de Newcastle-Ottawa pour les études de cohorte et cas-témoins. "
                     "Conservée pour les revues qui la rapportent : les étoiles sont comptées "
                     "et ne deviennent JAMAIS un risque de biais global.",
        "domains": _NOS_DOMAINS,
    },
    "jbi_prevalence": {
        "en": "JBI critical appraisal (prevalence studies)",
        "fr": "Grille JBI (études de prévalence)",
        "answers": "jbi", "scale": "jbi", "overall": "reviewer",
        "source_en": "JBI critical appraisal checklist for studies reporting prevalence data "
                     "(2017). JBI gives no scoring algorithm: the decision is the reviewer's.",
        "source_fr": "Grille d'évaluation critique JBI pour les études de prévalence (2017). "
                     "JBI ne donne pas d'algorithme de score : la décision revient au relecteur.",
        "domains": _JBI_PREVALENCE_DOMAINS,
    },
}

#: The order the judgements are ranked in, worst last. "ni" (no information) is not in it: it
#: is not a degree of bias, and `overall_judgement` handles it on its own.
_RANK = {"rob2": ("low", "some_concerns", "high"),
         "robins": ("low", "moderate", "serious", "critical")}

#: RoB 2: a trial with concerns in several domains is at high risk overall, even where no
#: single domain is. Cochrane says "multiple domains in a way that substantially lowers
#: confidence"; this is the number of domains that triggers it here, and the panel says so.
ROB2_CONCERNS_FOR_HIGH = 3


def tool_keys() -> tuple[str, ...]:
    return tuple(TOOLS)


def tool(key: str | None) -> dict[str, Any] | None:
    """The tool named, or None. PURE."""
    return TOOLS.get(str(key or "").strip().lower()) or None


def _pick(entry: dict[str, Any], lang: str, field: str = "") -> str:
    fr = str(lang).lower().startswith("fr")
    return str(entry.get(("fr" if fr else "en") if not field else f"{field}_{'fr' if fr else 'en'}") or "")


def tool_view(key: str, lang: str = "en") -> dict[str, Any] | None:
    """A tool as the interface and the prompt read it: its name, its domains, its questions and
    its answers, in one language. None when the key names no tool. PURE."""
    t = tool(key)
    if not t:
        return None
    return {
        "key": key, "name": _pick(t, lang), "source": _pick(t, lang, "source"),
        "overall": t["overall"],
        "answers": [{"key": k, "label": fr if str(lang).lower().startswith("fr") else en}
                    for k, en, fr in ANSWERS[t["answers"]]],
        "judgements": [{"key": k, "label": fr if str(lang).lower().startswith("fr") else en}
                       for k, en, fr in JUDGEMENTS[t["scale"]]],
        "domains": [{"key": d["key"], "label": _pick(d, lang),
                     "questions": [{"key": q["key"], "label": _pick(q, lang)} for q in d["questions"]]}
                    for d in t["domains"]],
    }


def domain_keys(key: str) -> tuple[str, ...]:
    t = tool(key)
    return tuple(d["key"] for d in t["domains"]) if t else ()


def question_keys(key: str) -> tuple[tuple[str, str], ...]:
    """(domain, question) of every signalling question of the tool, in order. PURE."""
    t = tool(key)
    return tuple((d["key"], q["key"]) for d in (t["domains"] if t else []) for q in d["questions"])


def valid_answer(key: str, answer: Any) -> bool:
    t = tool(key)
    return bool(t) and str(answer) in {a for a, _, _ in ANSWERS[t["answers"]]}


def valid_judgement(key: str, judgement: Any) -> bool:
    t = tool(key)
    return bool(t) and str(judgement) in {j for j, _, _ in JUDGEMENTS[t["scale"]]}


def overall_judgement(key: str, domains: dict[str, Any], answers: dict[str, Any] | None = None) -> dict[str, Any]:
    """The overall judgement the TOOL'S OWN algorithm gives for these domain judgements, with
    the rule it applied, in both languages. Never an average, never a score.

    `domains` maps a domain key to its judgement. A domain nobody judged leaves the overall
    judgement unfinished (`complete: False`) and the panel says which ones are missing: a tool
    does not judge a study it has only half read. PURE.
    """
    t = tool(key)
    if not t:
        return {"overall": None, "complete": False, "missing": [], "rule_en": "", "rule_fr": ""}
    wanted = domain_keys(key)
    have = {d: str(domains.get(d)) for d in wanted if domains.get(d) and valid_judgement(key, domains.get(d))}
    missing = [d for d in wanted if d not in have]
    out: dict[str, Any] = {"overall": None, "complete": not missing, "missing": missing,
                           "n_domains": len(wanted), "n_judged": len(have)}
    values = list(have.values())
    if t["overall"] == "stars":
        # A star is earned item by item, not domain by domain: the count reads the answers.
        flat = {f"{d}.{q}": a for d, qs in (answers or {}).items() if isinstance(qs, dict)
                for q, a in qs.items()}
        stars = sum(1 for d, q in question_keys(key)
                    if str((flat.get(f"{d}.{q}") or {}).get("answer")
                           if isinstance(flat.get(f"{d}.{q}"), dict) else flat.get(f"{d}.{q}")) == "star")
        out.update({"overall": None, "stars": stars, "max_stars": len(question_keys(key)),
                    "rule_en": "Newcastle-Ottawa counts stars. They are not a risk-of-bias "
                               "judgement and this tool never turns them into one.",
                    "rule_fr": "Newcastle-Ottawa compte des étoiles. Elles ne sont pas un "
                               "jugement de risque de biais et ne le deviennent jamais ici."})
        return out
    if t["overall"] == "reviewer":
        out.update({"overall": None,
                    "counts": {a: values.count(a) for a, _, _ in JUDGEMENTS[t["scale"]]},
                    "rule_en": "JBI gives no algorithm: include, exclude or seek further "
                               "information is the reviewer's decision, recorded as the override.",
                    "rule_fr": "JBI ne donne pas d'algorithme : inclure, exclure ou chercher "
                               "plus d'information est la décision du relecteur, enregistrée "
                               "comme la décision humaine."})
        return out
    if not values:
        return out | {"rule_en": "No domain judged yet.", "rule_fr": "Aucun domaine jugé pour l'instant."}
    scale = t["scale"]
    rank = _RANK[scale]
    worst = max((v for v in values if v in rank), key=rank.index, default=None)
    def _unfinished(res: dict[str, Any]) -> dict[str, Any]:
        """A study only half appraised gets no overall judgement, unless what IS judged
        already settles it at the worst end: one domain at high, serious or critical risk
        carries the study whatever the others say, and waiting changes nothing."""
        if not missing or res.get("overall") in ("high", "serious", "critical"):
            return res
        left = ", ".join(missing)
        return res | {"overall": None,
                      "rule_en": f"Not judged yet: {left} still to appraise.",
                      "rule_fr": f"Pas encore jugée : il reste {left} à évaluer."}

    if scale == "rob2":
        concerns = values.count("some_concerns")
        if worst == "high":
            out.update({"overall": "high",
                        "rule_en": "RoB 2: high risk of bias in at least one domain.",
                        "rule_fr": "RoB 2 : risque élevé dans au moins un domaine."})
        elif concerns >= ROB2_CONCERNS_FOR_HIGH:
            out.update({"overall": "high",
                        "rule_en": f"RoB 2: some concerns in {concerns} domains, which lowers "
                                   "confidence enough to judge the result at high risk.",
                        "rule_fr": f"RoB 2 : quelques réserves dans {concerns} domaines, ce qui "
                                   "abaisse assez la confiance pour juger le résultat à risque élevé."})
        elif worst == "some_concerns":
            out.update({"overall": "some_concerns",
                        "rule_en": "RoB 2: some concerns in at least one domain, none at high risk.",
                        "rule_fr": "RoB 2 : quelques réserves dans au moins un domaine, aucun à risque élevé."})
        else:
            out.update({"overall": "low", "rule_en": "RoB 2: low risk of bias in every domain.",
                        "rule_fr": "RoB 2 : risque faible dans tous les domaines."})
        return _unfinished(out)
    # ROBINS-I and ROBINS-E: the most serious domain carries the study. "No information"
    # stands only while no domain is serious or critical, and is never read as low risk.
    if worst in ("serious", "critical"):
        out.update({"overall": worst,
                    "rule_en": f"ROBINS: {worst} risk of bias in at least one domain.",
                    "rule_fr": f"ROBINS : risque {'critique' if worst == 'critical' else 'sérieux'} "
                               "dans au moins un domaine."})
    elif "ni" in values:
        out.update({"overall": "ni",
                    "rule_en": "ROBINS: no information in at least one domain, and no domain "
                               "serious or critical: the study cannot be judged.",
                    "rule_fr": "ROBINS : pas d'information dans au moins un domaine, et aucun "
                               "domaine sérieux ou critique : l'étude ne peut pas être jugée."})
    elif worst == "moderate":
        out.update({"overall": "moderate",
                    "rule_en": "ROBINS: moderate risk of bias in at least one domain.",
                    "rule_fr": "ROBINS : risque modéré dans au moins un domaine."})
    else:
        out.update({"overall": "low", "rule_en": "ROBINS: low risk of bias in every domain.",
                    "rule_fr": "ROBINS : risque faible dans tous les domaines."})
    return _unfinished(out)


#: The designs no tool here covers, and why, in both languages. A study of one of these is not
#: appraised rather than appraised with a tool made for something else.
_NO_TOOL = {
    "synthesis": ("a systematic review is appraised with AMSTAR 2 or ROBIS, not with a tool for "
                  "primary studies", "une revue systématique s'évalue avec AMSTAR 2 ou ROBIS, "
                  "pas avec un outil fait pour les études primaires"),
    "narrative_review": ("a narrative review, an editorial or a commentary reports no study to appraise",
                         "une revue narrative, un éditorial ou un commentaire ne rapporte pas d'étude à évaluer"),
    "guideline": ("a guideline is appraised with AGREE II", "une recommandation s'évalue avec AGREE II"),
    "modelling": ("a modelling study is appraised on its assumptions and its calibration, which "
                  "no risk-of-bias tool here covers",
                  "une étude de modélisation s'évalue sur ses hypothèses et sa calibration, ce "
                  "qu'aucun outil de risque de biais présent ici ne couvre"),
    "qualitative": ("a qualitative study is appraised with CASP or JBI qualitative, and its "
                    "confidence with CERQual",
                    "une étude qualitative s'évalue avec CASP ou la grille qualitative JBI, et "
                    "sa confiance avec CERQual"),
    "case_report": ("a case report or a case series carries no comparison to appraise",
                    "un cas clinique ou une série de cas ne porte pas de comparaison à évaluer"),
    "preclinical": ("an in-vitro or animal study is appraised with SYRCLE, not with these tools",
                    "une étude in vitro ou animale s'évalue avec SYRCLE, pas avec ces outils"),
    "not_stated": ("the design is not stated: read the article, then choose the tool",
                   "le devis n'est pas indiqué : lire l'article, puis choisir l'outil"),
}

#: The design keys (api/study_design.classify) each tool is for, when the review asks about an
#: intervention. An exposure question sends the observational designs to ROBINS-E.
_FOR_INTERVENTION = {"rct": "rob2", "clinical_trial": "rob2", "nonrandomised_trial": "robins_i",
                     "cohort": "robins_i", "case_control": "robins_i", "observational": "robins_i",
                     "cross_sectional": "robins_i", "surveillance": "robins_i"}
_FOR_EXPOSURE = {"rct": "rob2", "clinical_trial": "rob2", "nonrandomised_trial": "robins_i",
                 "cohort": "robins_e", "case_control": "robins_e", "observational": "robins_e",
                 "cross_sectional": "robins_e", "surveillance": "robins_e"}
#: A prevalence question: a study that counts how many, with no comparison, is appraised with
#: the JBI checklist whatever its observational label.
_FOR_PREVALENCE = {"cross_sectional": "jbi_prevalence", "surveillance": "jbi_prevalence",
                   "observational": "jbi_prevalence", "cohort": "jbi_prevalence"}

#: What the review asks of its studies. The reviewer sets it once; `choose_tool` reads it.
QUESTION_KINDS = ("intervention", "exposure", "prevalence")


def choose_tool(design: str | None, question_kind: str = "exposure",
                framing: str | None = None, prefer_nos: bool = False) -> dict[str, Any]:
    """ONE tool for one study, never several, with the reason in both languages.

    `design` is the raw design of the article (api/study_design.classify reads it), `question_kind`
    what the review asks (intervention, exposure, prevalence), `framing` the article's own framing
    when it has one (pico = an intervention, peco = an exposure), which refines the review's
    question for that article. `prefer_nos` is the review asking for Newcastle-Ottawa on its
    cohort and case-control studies, for compatibility with a protocol that names it.

    Returns {"tool": key or None, "design": the design key, "why_en", "why_fr"}. PURE.
    """
    from .study_design import classify                         # lazy: study_design has no deps here
    key = classify(design)
    kind = str(question_kind or "").strip().lower()
    if kind not in QUESTION_KINDS:
        kind = "exposure"
    # The article's own framing wins over the review's default for that article: a review of
    # exposures may include one trial, and that trial is still a trial of an intervention.
    fr = str(framing or "").strip().lower()
    if fr == "pico" and kind == "exposure":
        kind = "intervention"
    elif fr == "peco" and kind == "intervention":
        kind = "exposure"
    if key in _NO_TOOL:
        en, frx = _NO_TOOL[key]
        return {"tool": None, "design": key, "question_kind": kind,
                "why_en": f"No tool: {en}.", "why_fr": f"Pas d'outil : {frx}."}
    table = {"intervention": _FOR_INTERVENTION, "exposure": _FOR_EXPOSURE,
             "prevalence": _FOR_PREVALENCE}[kind]
    chosen = table.get(key) or _FOR_EXPOSURE.get(key)
    if prefer_nos and key in ("cohort", "case_control") and chosen in ("robins_i", "robins_e"):
        return {"tool": "newcastle_ottawa", "design": key, "question_kind": kind,
                "why_en": "The review asks for the Newcastle-Ottawa scale on its cohort and "
                          "case-control studies. Its stars are counted, never read as a risk of bias.",
                "why_fr": "La revue demande l'échelle de Newcastle-Ottawa pour ses études de "
                          "cohorte et cas-témoins. Ses étoiles sont comptées, jamais lues comme "
                          "un risque de biais."}
    if not chosen:
        return {"tool": None, "design": key, "question_kind": kind,
                "why_en": "No tool: this design is not one these tools appraise.",
                "why_fr": "Pas d'outil : ce devis n'est pas évalué par ces outils."}
    why = {
        "rob2": ("a randomised trial is appraised with RoB 2",
                 "un essai randomisé s'évalue avec RoB 2"),
        "robins_i": ("a non-randomised study of an intervention is appraised with ROBINS-I",
                     "une étude non randomisée d'une intervention s'évalue avec ROBINS-I"),
        "robins_e": ("an observational study of an exposure is appraised with ROBINS-E",
                     "une étude observationnelle d'une exposition s'évalue avec ROBINS-E"),
        "jbi_prevalence": ("a study reporting a prevalence is appraised with the JBI checklist",
                           "une étude rapportant une prévalence s'évalue avec la grille JBI"),
    }[chosen]
    return {"tool": chosen, "design": key, "question_kind": kind,
            "why_en": f"{why[0]}.", "why_fr": f"{why[1]}."}
