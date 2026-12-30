"""The label codebook: a hierarchy of labels (up to three levels) per extraction sheet.

The extraction writes the labels as the paper words them ("males", "Men", "male workers").
To count, compare or pool anything, the same thing must carry the same label: that is what
the codebook is for. Level 1 is a group of covariates (sex or gender, age, occupation...),
level 2 a value in it (male, female...), level 3 an optional detail.

The labels are NORMALISED AT READ TIME and never rewritten in the stored extraction, so a
change to the codebook (a synonym added, the reviewers' Annex 2 loaded) corrects every
extraction already made, with no new model call.

A scenario uses the default codebook until it stores its own (PUT, or a CSV import). The
default is a starting vocabulary drawn from the sheets of the review template; the reviewers'
own hierarchy replaces it.

Matching is deterministic and conservative: case, accents, punctuation and plurals are
folded, a synonym matches whole words only ("male" never matches inside "female"), and a
label that matches nothing stays as it was written and is listed as unmapped so that a
reviewer can map it.
"""
from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from typing import Any

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import text

from .core import TwoLanguageError, actor_of, app, engine, logger, require_api_key, say
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404,
                             relevant_gate_sql)

CODEBOOK_SHEETS = ("human_susc", "human_exp", "env", "animal", "vector")
#: The template's own sheet names, accepted in an imported file, and the spellings a model
#: gives the sheets when it does not copy the key exactly (`sheet_key` folds case and spacing).
_SHEET_ALIASES = {
    "human_cov_susc": "human_susc", "human_cov_exp": "human_exp", "env_cov": "env",
    "animalorreservoir_cov": "animal", "animal_or_reservoir": "animal", "animal": "animal",
    "vector_cov": "vector",
    "human_susceptibility": "human_susc", "susceptibility": "human_susc",
    "human_exposure": "human_exp", "exposure": "human_exp",
    "environment": "env", "environmental": "env",
    "animals": "animal", "animal_reservoir": "animal", "reservoir": "animal", "animal_host": "animal",
    "vectors": "vector",
}
_MAX_NODES = 5000
#: Synonyms per node. A synonym beyond it is REFUSED (422, with the count), never dropped: the
#: mapping endpoint used to append the label, cut the list at 40, store it and answer 200, so the
#: reviewer saw "mapped" while the label stayed unmapped.
_MAX_SYNONYMS = 200


# `scenario_settings.codebook_json` is created at startup (schema_boot._ensure_codebook_column).


# ─────────────────────────────────────────────────────────────────────────────
# Folding a label
# ─────────────────────────────────────────────────────────────────────────────
_IRREGULAR = {"men": "man", "women": "woman", "children": "child", "people": "person",
              "persons": "person", "geese": "goose", "mice": "mouse", "lice": "louse"}
_KEEP_S = {"ss", "us", "is", "as", "os"}


def _singular(w: str) -> str:
    if w in _IRREGULAR:
        return _IRREGULAR[w]
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("sses"):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and w[-2:] not in _KEEP_S:
        return w[:-1]
    return w


def clean_label(s: Any) -> str:
    """A label folded for comparison: ASCII, lower case, punctuation as spaces, singular.
    Characters that carry meaning in a covariate (+ < > %) are kept."""
    if s is None:
        return ""
    t = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[^a-z0-9+<>%]+", " ", t).strip()
    return " ".join(_singular(w) for w in t.split())


def key_slug(s: Any) -> str:
    """A codebook KEY: lower-case ASCII with underscores. Not singularised: "species" stays
    "species" (the folding above is for comparing labels, not for naming a node)."""
    t = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_")


def sheet_key(raw: Any) -> str | None:
    """One of the five sheets, from a sheet as it was written ("Human_Susc", "human exposure",
    "ENV_COV", "ANIMALorRESERVOIR_COV"), or None when it names none of them."""
    s = key_slug(raw)
    s = _SHEET_ALIASES.get(s, s)
    return s if s in CODEBOOK_SHEETS else None


# ─────────────────────────────────────────────────────────────────────────────
# The default codebook
# ─────────────────────────────────────────────────────────────────────────────
def _n(sheet: str, l1: str, l2: str | None = None, syn: tuple[str, ...] = (),
       en: str | None = None, fr: str | None = None) -> dict[str, Any]:
    return {"sheet": sheet, "l1": l1, "l2": l2, "l3": None, "synonyms": list(syn),
            "label_en": en, "label_fr": fr}


def _default_nodes() -> list[dict[str, Any]]:
    S, E, V, N = "human_susc", "human_exp", "env", "animal"     # no default node on the vector sheet
    return [
        # ── human susceptibility ─────────────────────────────────────────────
        _n(S, "sex_gender", None, ("sex", "gender", "sex gender", "sex/gender", "sexe", "genre"), "Sex or gender", "Sexe ou genre"),
        _n(S, "sex_gender", "male", ("man", "boy", "masculine", "homme", "masculin"), "Male", "Homme"),
        _n(S, "sex_gender", "female", ("woman", "girl", "feminine", "femme", "feminin"), "Female", "Femme"),
        _n(S, "sex_gender", "non_binary", ("non binary", "nonbinary", "transgender", "other gender"), "Non-binary", "Non binaire"),
        _n(S, "age", None, ("age group", "age category", "age band", "age range", "age", "tranche d age"), "Age", "Âge"),
        _n(S, "age", "infant", ("infant", "newborn", "neonate", "under 1", "<1", "nourrisson"), "Infants", "Nourrissons"),
        _n(S, "age", "child", ("child", "pediatric", "paediatric", "minor", "school age", "adolescent", "toddler", "under 5", "<5", "<18", "under 18", "enfant"), "Children", "Enfants"),
        _n(S, "age", "adult", ("adult", "working age", "18 64", "adulte"), "Adults", "Adultes"),
        _n(S, "age", "elderly", ("elderly", "older adult", "older people", "aged 65", "65+", ">65", "senior", "aine"), "Elderly", "Personnes âgées"),
        _n(S, "comorbidity", None, ("comorbidity", "underlying condition", "chronic disease", "chronic condition", "comorbidite"), "Comorbidity", "Comorbidité"),
        _n(S, "comorbidity", "immunocompromised", ("immunocompromised", "immunosuppressed", "immunodeficiency"), "Immunocompromised", "Immunodéprimés"),
        _n(S, "comorbidity", "diabetes", ("diabetes", "diabetic", "diabete"), "Diabetes", "Diabète"),
        _n(S, "comorbidity", "obesity", ("obesity", "obese", "obesite"), "Obesity", "Obésité"),
        _n(S, "pregnancy", None, ("pregnancy", "pregnant", "gestation", "grossesse"), "Pregnancy", "Grossesse"),
        _n(S, "immune_status", None, ("immune status", "immunity", "serostatus", "vaccination status", "vaccination", "immunite"), "Immune status", "Statut immunitaire"),
        _n(S, "immune_status", "vaccinated", ("vaccinated", "immunized", "immunised", "received vaccine", "vaccine recipient", "vaccin"), "Vaccinated", "Vaccinés"),
        _n(S, "immune_status", "unvaccinated", ("unvaccinated", "non vaccinated", "not vaccinated", "non vaccine", "no vaccine", "vaccine naive"), "Unvaccinated", "Non vaccinés"),
        _n(S, "immune_status", "seropositive", ("seropositive", "seroprevalence", "antibody positive", "seroconversion", "antibody"), "Seropositive", "Séropositifs"),
        _n(S, "ethnicity", None, ("ethnicity", "race", "ethnic group", "origine"), "Ethnicity", "Origine ethnique"),
        _n(S, "socioeconomic", None, ("socioeconomic", "socio economic", "income", "education", "deprivation", "socio demographic", "sociodemographic"), "Socioeconomic", "Socio-économique"),
        # ── human exposure ───────────────────────────────────────────────────
        _n(E, "occupation", None, ("occupation", "profession", "job", "work", "occupational group", "workplace", "metier"), "Occupation", "Profession"),
        _n(E, "occupation", "poultry_worker", ("poultry worker", "poultry farm worker", "poultry farmer", "poultry handler", "poultry keeper", "poultry holder", "poultry owner", "farm worker", "avicultural"), "Poultry worker", "Travailleur de la volaille"),
        _n(E, "occupation", "farmer", ("farmer", "farm", "agricultural worker", "livestock worker", "agriculteur"), "Farmer", "Agriculteur"),
        _n(E, "occupation", "veterinarian", ("veterinarian", "veterinary", "vet", "veterinary staff", "veterinary authority staff", "veterinaire"), "Veterinarian", "Vétérinaire"),
        _n(E, "occupation", "health_worker", ("health worker", "healthcare worker", "health care worker", "hcw", "nurse", "physician", "doctor", "clinician", "medical staff", "soignant"), "Health worker", "Soignant"),
        _n(E, "occupation", "slaughterhouse_worker", ("slaughterhouse worker", "slaughterhouse", "abattoir worker", "butcher", "meat processor", "slaughter worker"), "Slaughterhouse worker", "Travailleur d'abattoir"),
        _n(E, "occupation", "culler", ("culler", "culling worker", "culling team", "cull", "depopulation worker", "responder", "first responder", "police officer", "police"), "Culling or response staff", "Personnel d'abattage ou d'intervention"),
        _n(E, "occupation", "market_vendor", ("market vendor", "market worker", "live bird market", "seller", "trader", "vendor"), "Market vendor", "Vendeur de marché"),
        _n(E, "occupation", "laboratory_worker", ("laboratory worker", "lab worker", "laboratory staff", "researcher", "technician"), "Laboratory worker", "Personnel de laboratoire"),
        _n(E, "occupation", "shelter_staff", ("shelter staff", "animal shelter staff", "animal shelter", "animal caretaker", "zoo", "zoo keeper"), "Animal shelter staff", "Personnel de refuge"),
        _n(E, "occupation", "hunter", ("hunter", "hunting", "gamekeeper", "chasseur"), "Hunter", "Chasseur"),
        _n(E, "occupation", "general_public", ("general public", "general population", "community", "resident", "population generale"), "General public", "Grand public"),
        _n(E, "contact_type", None, ("contact", "contact type", "type of contact", "exposure type", "exposure", "type d exposition"), "Type of contact", "Type de contact"),
        _n(E, "contact_type", "direct_contact", ("direct contact", "close contact", "contact with infected bird", "contact with sick bird", "contact with poultry", "handling bird", "handling poultry", "contact with animal"), "Direct contact", "Contact direct"),
        _n(E, "contact_type", "indirect_contact", ("indirect contact", "contaminated environment", "contaminated material", "fomite", "contaminated surface"), "Indirect contact", "Contact indirect"),
        _n(E, "contact_type", "slaughtering", ("slaughtering", "slaughter", "defeathering", "plucking", "butchering", "processing"), "Slaughtering or processing", "Abattage ou transformation"),
        _n(E, "contact_type", "culling", ("culling", "depopulation", "euthanasia", "euthanised", "euthanized", "disposal"), "Culling", "Abattage sanitaire"),
        _n(E, "contact_type", "consumption", ("consumption", "eating", "undercooked", "raw egg", "raw meat", "food"), "Consumption", "Consommation"),
        _n(E, "behaviour_kap", None, ("kap", "knowledge attitude practice", "knowledge attitudes and practices", "knowledge", "attitude", "practice", "behaviour", "behavior", "risk perception", "perceived risk", "awareness", "cap", "connaissance", "comportement"), "Knowledge, attitudes, practices", "Connaissances, attitudes, pratiques"),
        _n(E, "behaviour_kap", "knowledge", ("knowledge", "knowledge score", "knowledge level", "awareness", "aware", "knows", "good knowledge", "poor knowledge"), "Knowledge", "Connaissances"),
        _n(E, "behaviour_kap", "attitude", ("attitude", "attitude score", "belief", "concern", "worry", "worried", "fear", "trust"), "Attitude", "Attitudes"),
        _n(E, "behaviour_kap", "practice", ("practice", "practice score", "hygiene", "hand washing", "handwashing", "hand hygiene", "biosecurity practice", "reporting", "good practice", "poor practice"), "Practice", "Pratiques"),
        _n(E, "behaviour_kap", "risk_perception", ("risk perception", "perceived risk", "perceived susceptibility", "perceived severity", "risk awareness", "perceived threat"), "Risk perception", "Perception du risque"),
        _n(E, "ppe", None, ("ppe", "personal protective equipment", "protective equipment", "protection", "equipement de protection", "epi"), "Protective equipment", "Équipements de protection"),
        _n(E, "ppe", "ppe_full", ("full ppe", "complete ppe", "appropriate ppe", "adequate ppe", "ffp2", "ffp3", "n95", "respirator", "full protection"), "Full PPE", "EPI complet"),
        _n(E, "ppe", "ppe_partial", ("partial ppe", "partial protection", "gloves", "glove", "mask", "surgical mask", "gown", "goggles", "boot", "shoe cover", "inadequate ppe"), "Partial PPE", "EPI partiel"),
        _n(E, "ppe", "ppe_none", ("no ppe", "none", "no protection", "without ppe", "unprotected", "no protective equipment"), "No PPE", "Sans EPI"),
        # ── environment ──────────────────────────────────────────────────────
        _n(V, "biosecurity", None, ("biosecurity", "biosafety", "biosecurity level", "biosecurity measure", "biosecurite"), "Biosecurity", "Biosécurité"),
        _n(V, "biosecurity", "biosecurity_low", ("low biosecurity", "poor biosecurity", "no biosecurity", "weak biosecurity", "inadequate biosecurity", "lack of biosecurity"), "Low biosecurity", "Biosécurité faible"),
        _n(V, "biosecurity", "biosecurity_high", ("high biosecurity", "good biosecurity", "strict biosecurity", "adequate biosecurity"), "High biosecurity", "Biosécurité élevée"),
        _n(V, "setting", None, ("setting", "location type", "farm type", "production system", "housing", "rearing", "contexte"), "Setting", "Contexte"),
        _n(V, "setting", "backyard", ("backyard", "small holding", "smallholder", "hobby farm", "free range", "free ranging", "free roaming", "outdoor", "village"), "Backyard or free-range", "Basse-cour ou plein air"),
        _n(V, "setting", "commercial_farm", ("commercial farm", "commercial poultry", "industrial farm", "intensive", "indoor", "poultry house", "broiler", "layer"), "Commercial farm", "Élevage commercial"),
        _n(V, "setting", "live_bird_market", ("live bird market", "wet market", "live poultry market", "market"), "Live bird market", "Marché d'oiseaux vivants"),
        _n(V, "setting", "wild_bird_contact", ("wild bird", "wild bird contact", "migratory", "waterfowl", "wetland", "lake", "contact with wild bird"), "Wild-bird contact", "Contact avec l'avifaune sauvage"),
        _n(V, "climate", None, ("climate", "weather", "season", "seasonality", "temperature", "humidity", "rainfall", "precipitation", "wind", "climat"), "Climate or season", "Climat ou saison"),
        _n(V, "persistence", None, ("persistence", "survival", "inactivation", "stability", "decay", "half life", "environmental persistence", "persistance"), "Persistence", "Persistance"),
        # ── animals and reservoirs ───────────────────────────────────────────
        _n(N, "species", None, ("species", "host", "animal species", "host species", "animal", "espece"), "Species", "Espèce"),
        _n(N, "species", "chicken", ("chicken", "gallus gallus", "gallus gallus domesticus", "hen", "broiler", "layer hen", "poulet"), "Chicken", "Poulet"),
        _n(N, "species", "duck", ("duck", "anas platyrhynchos", "mallard", "canard"), "Duck", "Canard"),
        _n(N, "species", "turkey", ("turkey", "meleagris gallopavo", "dinde"), "Turkey", "Dinde"),
        _n(N, "species", "goose", ("goose", "anser", "oie"), "Goose", "Oie"),
        _n(N, "species", "wild_bird", ("wild bird", "wild waterfowl", "migratory bird", "gull", "swan", "wild duck", "oiseau sauvage"), "Wild bird", "Oiseau sauvage"),
        _n(N, "species", "cat", ("cat", "felis catus", "domestic cat", "feline", "chat"), "Cat", "Chat"),
        _n(N, "species", "dog", ("dog", "canis lupus familiaris", "canine", "chien"), "Dog", "Chien"),
        _n(N, "species", "swine", ("swine", "pig", "sus scrofa", "porcine", "porc"), "Swine", "Porc"),
        _n(N, "species", "cattle", ("cattle", "cow", "dairy cow", "bos taurus", "bovine", "dairy cattle", "bovin"), "Cattle", "Bovin"),
        _n(N, "species", "wild_mammal", ("wild mammal", "fox", "mink", "seal", "marine mammal", "otter", "mustela vison", "neovison vison", "vulpes vulpes"), "Wild mammal", "Mammifère sauvage"),
        _n(N, "test", None, ("test", "diagnostic test", "assay", "laboratory result", "laboratory test", "pcr", "serology", "elisa", "hi assay", "hemagglutination inhibition", "test result", "dosage"), "Test", "Test"),
        _n(N, "test", "pcr_positive", ("pcr positive", "rt pcr positive", "rt qpcr positive", "virus detection", "viral rna", "pcr result"), "PCR positive", "PCR positive"),
        _n(N, "test", "seropositive", ("seropositive", "antibody positive", "seroprevalence", "elisa positive", "serological", "antibody"), "Seropositive", "Séropositif"),
        # ── vectors ──────────────────────────────────────────────────────────
        _n("vector", "species", None, ("species", "vector", "vector species", "mosquito", "tick", "espece"), "Vector species", "Espèce de vecteur"),
        _n("vector", "density", None, ("density", "abundance", "biting rate", "infection rate", "vector index", "densite"), "Density or infection rate", "Densité ou taux d'infection"),
    ]


DEFAULT_NODES: list[dict[str, Any]] = _default_nodes()


# ─────────────────────────────────────────────────────────────────────────────
# Starter vocabularies
# ─────────────────────────────────────────────────────────────────────────────
# The vocabulary above is the ONE HEALTH one, and it is right for the reviews it was
# written for: poultry worker, live bird market, duck, biosecurity. It is the wrong
# starting point for a review of hospital capacity or of how long a virus survives on a
# surface, and a reviewer who meets it there has to delete most of it before adding
# anything. So it becomes one starter among several, loaded in one click, and the generic
# one holds only what is true of any epidemiological review.
#
# DEFAULT_NODES is NOT changed. A scenario that never stored a codebook reads it at serve
# time, so changing it would silently rewrite the labels of every review already running,
# the four partner ones included. New scenarios are given the generic starter at creation
# instead, which leaves the existing ones exactly as they are.
def _generic_nodes() -> list[dict[str, Any]]:
    """What any epidemiological review asks, with no disease in it.

    The groups of the One Health vocabulary that are not about one pathogen, keeping only
    their disease-agnostic values: an occupation is a health worker or a farmer, not a
    poultry culler; a setting is a household or a hospital, not a live bird market."""
    S, E, V, N = "human_susc", "human_exp", "env", "animal"
    keep_whole = {"sex_gender", "age", "comorbidity", "pregnancy", "ethnicity", "socioeconomic"}
    out = [n for n in DEFAULT_NODES if n["sheet"] == S and n["l1"] in keep_whole]
    out += [
        _n(S, "immune_status", None, ("immune status", "immunity", "serostatus", "vaccination status", "vaccination", "immunite"), "Immune status", "Statut immunitaire"),
        _n(S, "immune_status", "vaccinated", ("vaccinated", "immunized", "immunised", "received vaccine", "vaccin"), "Vaccinated", "Vaccinés"),
        _n(S, "immune_status", "unvaccinated", ("unvaccinated", "not vaccinated", "non vaccine", "vaccine naive"), "Unvaccinated", "Non vaccinés"),
        _n(S, "immune_status", "seropositive", ("seropositive", "seroprevalence", "antibody positive", "seroconversion"), "Seropositive", "Séropositifs"),
        _n(S, "outcome", None, ("outcome", "severity", "clinical outcome", "issue", "evolution"), "Outcome", "Évolution"),
        _n(S, "outcome", "hospitalised", ("hospitalised", "hospitalized", "admitted", "admission", "hospitalisation"), "Hospitalised", "Hospitalisés"),
        _n(S, "outcome", "severe", ("severe", "critical", "intensive care", "icu", "grave", "severe disease"), "Severe or critical", "Grave ou critique"),
        _n(S, "outcome", "death", ("death", "died", "fatal", "fatality", "mortality", "deces", "letalite"), "Death", "Décès"),
        _n(S, "outcome", "recovered", ("recovered", "recovery", "discharged", "guerison"), "Recovered", "Guéris"),
        _n(E, "occupation", None, ("occupation", "profession", "job", "work", "occupational group", "workplace", "metier"), "Occupation", "Profession"),
        _n(E, "occupation", "health_worker", ("health worker", "healthcare worker", "hcw", "nurse", "physician", "doctor", "clinician", "medical staff", "soignant"), "Health worker", "Soignant"),
        _n(E, "occupation", "farmer", ("farmer", "farm worker", "agricultural worker", "livestock worker", "agriculteur"), "Farmer", "Agriculteur"),
        _n(E, "occupation", "laboratory_worker", ("laboratory worker", "lab worker", "laboratory staff", "technician"), "Laboratory worker", "Personnel de laboratoire"),
        _n(E, "occupation", "general_public", ("general public", "general population", "community", "resident", "population generale"), "General public", "Grand public"),
        _n(E, "contact_type", None, ("contact", "contact type", "type of contact", "exposure", "exposure type", "type d exposition"), "Type of contact", "Type de contact"),
        _n(E, "contact_type", "direct_contact", ("direct contact", "close contact", "household contact", "face to face"), "Direct contact", "Contact direct"),
        _n(E, "contact_type", "indirect_contact", ("indirect contact", "contaminated surface", "fomite", "contaminated material"), "Indirect contact", "Contact indirect"),
        _n(E, "contact_type", "airborne", ("airborne", "aerosol", "droplet", "respiratory transmission"), "Airborne or droplet", "Aérien ou gouttelettes"),
        _n(E, "contact_type", "waterborne_foodborne", ("waterborne", "foodborne", "water", "food", "ingestion", "consumption"), "Water or food", "Eau ou aliment"),
        _n(E, "behaviour_kap", None, ("kap", "knowledge attitude practice", "knowledge", "attitude", "practice", "behaviour", "behavior", "risk perception", "awareness", "connaissance", "comportement"), "Knowledge, attitudes, practices", "Connaissances, attitudes, pratiques"),
        _n(E, "ppe", None, ("ppe", "personal protective equipment", "protective equipment", "protection", "mask", "equipement de protection", "epi"), "Protective equipment", "Équipements de protection"),
        _n(V, "setting", None, ("setting", "location type", "place", "contexte", "milieu"), "Setting", "Contexte"),
        _n(V, "setting", "household", ("household", "home", "family", "domestic", "foyer", "menage"), "Household", "Foyer"),
        _n(V, "setting", "healthcare", ("hospital", "healthcare setting", "clinic", "health facility", "nosocomial", "hopital"), "Healthcare setting", "Milieu de soins"),
        _n(V, "setting", "school", ("school", "university", "childcare", "daycare", "ecole"), "School", "École"),
        _n(V, "setting", "workplace", ("workplace", "occupational setting", "factory", "office", "lieu de travail"), "Workplace", "Lieu de travail"),
        _n(V, "setting", "community", ("community", "population based", "general community", "communaute"), "Community", "Communauté"),
        _n(V, "climate", None, ("climate", "weather", "season", "seasonality", "temperature", "humidity", "rainfall", "climat"), "Climate or season", "Climat ou saison"),
        _n(N, "test", None, ("test", "diagnostic test", "assay", "laboratory result", "pcr", "serology", "elisa", "test result"), "Test", "Test"),
        _n(N, "test", "pcr_positive", ("pcr positive", "rt pcr positive", "rt qpcr positive", "nucleic acid", "viral rna"), "PCR positive", "PCR positive"),
        _n(N, "test", "seropositive", ("seropositive", "antibody positive", "elisa positive", "serological"), "Seropositive", "Séropositif"),
    ]
    return out


def _healthcare_capacity_nodes() -> list[dict[str, Any]]:
    """What a review of healthcare capacity asks. The codebook the ISS reviewers asked for."""
    S, E, V = "human_susc", "human_exp", "env"
    return [
        _n(V, "beds", None, ("bed", "beds", "bed capacity", "hospital beds", "beds per", "lits"), "Beds", "Lits"),
        _n(V, "beds", "icu_beds", ("icu bed", "intensive care bed", "critical care bed", "lit de reanimation"), "Intensive care beds", "Lits de réanimation"),
        _n(V, "beds", "acute_beds", ("acute bed", "ward bed", "general bed", "inpatient bed", "lit d hospitalisation"), "Acute care beds", "Lits d'hospitalisation"),
        _n(V, "beds", "occupancy", ("occupancy", "bed occupancy", "occupancy rate", "saturation", "taux d occupation"), "Occupancy", "Taux d'occupation"),
        _n(V, "staff", None, ("staff", "workforce", "personnel", "human resources", "staffing", "effectif"), "Staff", "Personnel"),
        _n(V, "staff", "nurses", ("nurse", "nurses", "nursing staff", "nurse to patient", "infirmier"), "Nurses", "Infirmiers"),
        _n(V, "staff", "physicians", ("physician", "doctor", "medical staff", "intensivist", "medecin"), "Physicians", "Médecins"),
        _n(V, "staff", "shortage", ("shortage", "understaffing", "absenteeism", "burnout", "penurie"), "Shortage", "Pénurie"),
        _n(V, "equipment", None, ("equipment", "ventilator", "oxygen", "supplies", "stockpile", "equipement"), "Equipment", "Équipement"),
        _n(V, "equipment", "ventilators", ("ventilator", "mechanical ventilation", "respirator", "respirateur"), "Ventilators", "Respirateurs"),
        _n(V, "equipment", "oxygen", ("oxygen", "oxygen supply", "medical oxygen", "oxygene"), "Oxygen", "Oxygène"),
        _n(V, "surge", None, ("surge", "surge capacity", "escalation", "contingency", "crisis standard", "plan blanc"), "Surge capacity", "Capacité de montée en charge"),
        _n(V, "access", None, ("access", "accessibility", "catchment", "distance", "travel time", "referral", "acces"), "Access", "Accès"),
        _n(V, "access", "referral", ("referral", "transfer", "inter hospital transfer", "transfert"), "Referral or transfer", "Transfert"),
        _n(V, "access", "triage", ("triage", "prioritisation", "prioritization", "rationing", "tri"), "Triage", "Tri"),
        _n(E, "occupation", None, ("occupation", "staff category", "profession", "metier"), "Occupation", "Profession"),
        _n(E, "occupation", "health_worker", ("health worker", "healthcare worker", "hcw", "nurse", "physician", "soignant"), "Health worker", "Soignant"),
        _n(S, "outcome", None, ("outcome", "mortality", "severity", "length of stay", "evolution"), "Outcome", "Évolution"),
        _n(S, "outcome", "death", ("death", "mortality", "fatality", "died", "deces"), "Death", "Décès"),
        _n(S, "outcome", "length_of_stay", ("length of stay", "los", "duration of stay", "duree de sejour"), "Length of stay", "Durée de séjour"),
        _n(S, "sex_gender", None, ("sex", "gender", "sexe", "genre"), "Sex or gender", "Sexe ou genre"),
        _n(S, "age", None, ("age", "age group", "age band", "tranche d age"), "Age", "Âge"),
    ]


def _persistence_nodes() -> list[dict[str, Any]]:
    """What a review of environmental persistence asks: a matrix, a condition, a survival."""
    V, N = "env", "animal"
    return [
        _n(V, "matrix", None, ("matrix", "medium", "substrate", "surface", "material", "sample type", "matrice"), "Matrix", "Matrice"),
        _n(V, "matrix", "water", ("water", "surface water", "waste water", "wastewater", "sewage", "eau"), "Water", "Eau"),
        _n(V, "matrix", "soil", ("soil", "sediment", "dust", "litter", "manure", "slurry", "sol"), "Soil or litter", "Sol ou litière"),
        _n(V, "matrix", "surface", ("surface", "stainless steel", "plastic", "glass", "fomite", "steel"), "Hard surface", "Surface dure"),
        _n(V, "matrix", "air", ("air", "aerosol", "airborne", "droplet", "dust particle"), "Air", "Air"),
        _n(V, "matrix", "food", ("food", "meat", "egg", "milk", "produce", "aliment"), "Food", "Aliment"),
        _n(V, "persistence", None, ("persistence", "survival", "stability", "viability", "persistance", "survie"), "Persistence", "Persistance"),
        _n(V, "persistence", "survival_time", ("survival time", "half life", "t90", "d value", "time to inactivation", "duree de survie"), "Survival time", "Durée de survie"),
        _n(V, "persistence", "decay_rate", ("decay rate", "inactivation rate", "log reduction", "k value", "taux de decroissance"), "Decay rate", "Taux de décroissance"),
        _n(V, "condition", None, ("condition", "experimental condition", "treatment", "condition experimentale"), "Condition", "Condition"),
        _n(V, "condition", "temperature", ("temperature", "degrees", "celsius", "cold", "heat", "frozen", "temperature"), "Temperature", "Température"),
        _n(V, "condition", "humidity", ("humidity", "relative humidity", "rh", "moisture", "humidite"), "Humidity", "Humidité"),
        _n(V, "condition", "ph", ("ph", "acidity", "alkaline", "acidite"), "pH", "pH"),
        _n(V, "condition", "uv_sunlight", ("uv", "ultraviolet", "sunlight", "solar", "irradiation", "lumiere"), "UV or sunlight", "UV ou lumière"),
        _n(V, "condition", "disinfectant", ("disinfectant", "chlorine", "ethanol", "sodium hypochlorite", "biocide", "desinfectant"), "Disinfectant", "Désinfectant"),
        _n(N, "test", None, ("test", "assay", "detection method", "quantification", "titre"), "Test", "Test"),
        _n(N, "test", "pcr_positive", ("pcr", "rt pcr", "qpcr", "genome copies", "viral rna"), "PCR", "PCR"),
        _n(N, "test", "culture", ("culture", "infectivity", "plaque assay", "tcid50", "eid50", "viable virus"), "Culture or infectivity", "Culture ou infectiosité"),
    ]


#: The starters a reviewer can load, in the order the picker shows them. `nodes` is built
#: lazily by `codebook_template`, so a template is validated the same way an uploaded file
#: is: a starter that would not pass an import must not pass here either.
TEMPLATES: tuple[dict[str, Any], ...] = (
    {"key": "generic_epi", "builder": _generic_nodes,
     "name_en": "Generic epidemiology", "name_fr": "Épidémiologie générique",
     "note_en": "What any epidemiological review asks, with no disease in it. What a new scenario starts from.",
     "note_fr": "Ce que toute revue épidémiologique demande, sans maladie dedans. Le point de départ d'un nouveau scénario."},
    {"key": "one_health", "builder": _default_nodes,
     "name_en": "One Health zoonoses", "name_fr": "Une seule santé, zoonoses",
     "note_en": "Species, settings, contact types, protective equipment and biosecurity: the vocabulary the avian influenza reviews were written with.",
     "note_fr": "Espèces, contextes, types de contact, équipements de protection et biosécurité : le vocabulaire des revues sur la grippe aviaire."},
    {"key": "healthcare_capacity", "builder": _healthcare_capacity_nodes,
     "name_en": "Healthcare capacity", "name_fr": "Capacité de soins",
     "note_en": "Beds, intensive care, staff, equipment, surge capacity, triage and referral.",
     "note_fr": "Lits, réanimation, personnel, équipement, montée en charge, tri et transfert."},
    {"key": "env_persistence", "builder": _persistence_nodes,
     "name_en": "Environmental persistence", "name_fr": "Persistance environnementale",
     "note_en": "Matrix, temperature, humidity, pH, disinfectant, survival time and decay rate.",
     "note_fr": "Matrice, température, humidité, pH, désinfectant, durée de survie et taux de décroissance."},
)
#: The starter a scenario created from now on begins with.
DEFAULT_TEMPLATE = "generic_epi"


def codebook_template(key: str) -> list[dict[str, Any]]:
    """The nodes of one starter, validated. Raises ValueError on an unknown key."""
    spec = next((t for t in TEMPLATES if t["key"] == key), None)
    if spec is None:
        known = ", ".join(t["key"] for t in TEMPLATES)
        raise TwoLanguageError(f"unknown codebook template {key!r}; available: {known}",
                               f"modèle de codebook inconnu {key!r} ; disponibles : {known}")
    return validate_nodes([dict(n) for n in spec["builder"]()])


def template_list(lang: str = "en") -> list[dict[str, Any]]:
    """The starters as the picker shows them: a name, a note, and how big each one is."""
    en = (lang or "en").lower().startswith("en")
    out = []
    for t in TEMPLATES:
        try:
            nodes = codebook_template(t["key"])
        except ValueError:                                   # pragma: no cover - defensive
            continue
        groups = {(n["sheet"], n["l1"]) for n in nodes}
        out.append({"key": t["key"], "name": t["name_en"] if en else t["name_fr"],
                    "note": t["note_en"] if en else t["note_fr"],
                    "n_nodes": len(nodes), "n_groups": len(groups),
                    "is_default_for_new": t["key"] == DEFAULT_TEMPLATE})
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Validation, CSV, the index
# ─────────────────────────────────────────────────────────────────────────────
def _clean_node(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise TwoLanguageError("a codebook node must be an object",
                               "un nœud du codebook doit être un objet")
    sheet = sheet_key(raw.get("sheet"))
    if sheet is None:
        raise TwoLanguageError(
            f"unknown sheet {raw.get('sheet')!r}; use one of {', '.join(CODEBOOK_SHEETS)}",
            f"feuille inconnue {raw.get('sheet')!r} ; utilisez l'une de {', '.join(CODEBOOK_SHEETS)}")
    l1, l2, l3 = (key_slug(raw.get(k)) or None for k in ("l1", "l2", "l3"))
    if not l1:
        raise TwoLanguageError("level 1 is required", "le niveau 1 est requis")
    if l3 and not l2:
        raise TwoLanguageError("level 3 needs level 2", "le niveau 3 demande le niveau 2")
    syn_in = raw.get("synonyms") or []
    if isinstance(syn_in, str):
        syn_in = re.split(r"[|;]", syn_in)
    syn = []
    for s_ in syn_in:
        c = clean_label(s_)
        if c and c not in syn and len(c) <= 80:
            syn.append(c)
    if len(syn) > _MAX_SYNONYMS:
        # Refused, not cut: the import kept the first 40 and dropped the rest without a word.
        node = f"{sheet} > {l1}" + (f" > {l2}" if l2 else "")
        raise TwoLanguageError(
            f"{node} has {len(syn)} distinct synonyms; the maximum is {_MAX_SYNONYMS}. "
            "Split the node or merge synonyms.",
            f"{node} a {len(syn)} synonymes distincts ; le maximum est {_MAX_SYNONYMS}. "
            "Scindez le nœud ou fusionnez des synonymes.")
    return {"sheet": sheet, "l1": l1, "l2": l2, "l3": l3, "synonyms": syn,
            "label_en": (str(raw.get("label_en") or "").strip()[:120] or None),
            "label_fr": (str(raw.get("label_fr") or "").strip()[:120] or None)}


def validate_nodes(nodes: Any) -> list[dict[str, Any]]:
    """The nodes, cleaned. Raises ValueError with a message a person can act on."""
    if not isinstance(nodes, list) or not nodes:
        raise TwoLanguageError("the codebook needs at least one node",
                               "le codebook demande au moins un nœud")
    if len(nodes) > _MAX_NODES:
        raise TwoLanguageError(f"too many nodes (maximum {_MAX_NODES})",
                               f"trop de nœuds (maximum {_MAX_NODES})")
    out, seen = [], set()
    for i, raw in enumerate(nodes, 1):
        try:
            n = _clean_node(raw)
        except ValueError as e:
            why_en, why_fr = (e.en, e.fr) if isinstance(e, TwoLanguageError) else (str(e), str(e))
            raise TwoLanguageError(f"node {i}: {why_en}", f"nœud {i} : {why_fr}") from None
        key = (n["sheet"], n["l1"], n["l2"], n["l3"])
        if key in seen:
            twin = f"{n['sheet']} > {n['l1']}" + (f" > {n['l2']}" if n["l2"] else "")
            raise TwoLanguageError(f"node {i}: duplicate of {twin}", f"nœud {i} : doublon de {twin}")
        seen.add(key)
        out.append(n)
    return out


def merge_nodes(existing: list[dict[str, Any]],
                incoming: Any) -> tuple[list[dict[str, Any]], int, int]:
    """(nodes, added, merged): `incoming` ADDED to `existing` rather than replacing it. PURE.

    A partner's annex names the covariates of their review, not the universal frame: its
    natural place is beside a starter, not instead of it. So a node whose key is already
    there keeps its position and gains the synonyms the annex gives it (and a label, only
    where it had none), and a key nobody had is appended.

    The result goes back through `validate_nodes`, so a merge that pushes a node past the
    synonym ceiling is refused with the node named, never quietly cut."""
    out = [dict(n) for n in existing]
    at = {(n["sheet"], n["l1"], n.get("l2"), n.get("l3")): i for i, n in enumerate(out)}
    added = merged = 0
    for raw in validate_nodes(incoming):
        key = (raw["sheet"], raw["l1"], raw.get("l2"), raw.get("l3"))
        i = at.get(key)
        if i is None:
            at[key] = len(out)
            out.append(raw)
            added += 1
            continue
        kept = out[i]
        syn = list(kept.get("synonyms") or [])
        for s_ in raw.get("synonyms") or []:
            if s_ not in syn:
                syn.append(s_)
        kept["synonyms"] = syn
        for lab in ("label_en", "label_fr"):
            if not kept.get(lab) and raw.get(lab):
                kept[lab] = raw[lab]
        merged += 1
    return validate_nodes(out), added, merged


def parse_codebook_csv(content: str) -> list[dict[str, Any]]:
    """The reviewers' hierarchy from a CSV with the columns sheet, level1, level2, level3,
    synonyms (separated by | or ;), label_en, label_fr. Headers are matched loosely."""
    reader = csv.DictReader(io.StringIO(content.lstrip("﻿")))
    if not reader.fieldnames:
        raise TwoLanguageError("the file has no header row", "le fichier n'a pas de ligne d'en-tête")
    cols = {re.sub(r"[^a-z0-9]", "", f.lower()): f for f in reader.fieldnames}

    def pick(row: dict, *names: str) -> str:
        for n in names:
            if n in cols and row.get(cols[n]) is not None:
                return str(row[cols[n]])
        return ""

    if "sheet" not in cols or not ({"level1", "l1"} & set(cols)):
        raise TwoLanguageError("the file needs at least the columns: sheet, level1",
                               "le fichier demande au moins les colonnes : sheet, level1")
    nodes = []
    for row in reader:
        if not any((v or "").strip() for v in row.values()):
            continue
        nodes.append({"sheet": pick(row, "sheet"), "l1": pick(row, "level1", "l1"),
                      "l2": pick(row, "level2", "l2"), "l3": pick(row, "level3", "l3"),
                      "synonyms": pick(row, "synonyms", "synonym"),
                      "label_en": pick(row, "labelen", "label"), "label_fr": pick(row, "labelfr")})
    return validate_nodes(nodes)


def codebook_to_csv(nodes: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["sheet", "level1", "level2", "level3", "synonyms", "label_en", "label_fr"])
    for n in nodes:
        w.writerow([n["sheet"], n["l1"], n.get("l2") or "", n.get("l3") or "",
                    "|".join(n.get("synonyms") or []), n.get("label_en") or "", n.get("label_fr") or ""])
    return buf.getvalue()


#: The level-1 group that names, in a codebook, WHAT a row counts: the outcome. A review
#: declares its own outcomes by giving its codebook a group with this key (its values are
#: the outcomes), and that declaration is what the extraction is read against.
OUTCOME_GROUP = "outcome"


def _o(key: str, synonyms: tuple[str, ...], label_en: str, label_fr: str) -> dict[str, Any]:
    return {"sheet": CODEBOOK_SHEETS[0], "l1": OUTCOME_GROUP, "l2": key, "l3": None,
            "synonyms": [clean_label(s) for s in synonyms], "label_en": label_en, "label_fr": label_fr}


#: What a row counts, when the codebook declares no outcome group of its own. It is read
#: ONLY to normalise the free label the extraction proposes: a label that matches nothing
#: keeps its own words and groups by them, so two outcomes are never pooled together
#: whether or not they are in this list.
DEFAULT_OUTCOMES: list[dict[str, Any]] = [
    _o("infection", ("infection", "infected", "case", "confirmed case", "attack rate", "incidence",
                     "positive", "test positive", "virological", "infestation"), "Infection", "Infection"),
    _o("pcr_positive", ("pcr positive", "rt pcr positive", "rt qpcr positive", "viral rna", "genome detected",
                        "molecular detection"), "PCR positive", "PCR positive"),
    _o("seropositive", ("seropositive", "seropositivity", "seroprevalence", "antibody positive", "antibody",
                        "serology positive", "seroconversion", "elisa positive"), "Seropositive", "Séropositif"),
    _o("symptomatic", ("symptomatic", "illness", "disease", "clinical case", "symptom", "febrile",
                       "clinical sign"), "Symptomatic illness", "Maladie symptomatique"),
    _o("severe", ("severe", "severe disease", "critical", "intensive care", "icu", "mechanical ventilation",
                  "pneumonia"), "Severe or critical disease", "Forme grave"),
    _o("hospitalised", ("hospitalised", "hospitalized", "hospitalisation", "hospitalization", "admitted",
                        "admission", "inpatient"), "Hospitalised", "Hospitalisation"),
    _o("death", ("death", "died", "fatal", "fatality", "case fatality", "mortality", "deceased",
                 "lethality"), "Death", "Décès"),
    _o("recovered", ("recovered", "recovery", "discharged", "survived", "survival"), "Recovered", "Guérison"),
    _o("exposure", ("exposure", "exposed", "contact", "reported contact", "practice reported",
                    "adherence", "use"), "Exposure or practice reported", "Exposition ou pratique déclarée"),
    _o("composition", ("composition", "sample composition", "participants", "study population",
                       "distribution"), "Make-up of the sample", "Composition de l'échantillon"),
]


class Index:
    """The codebook prepared for matching: per sheet, the level-1 synonyms and the nodes
    with their folded synonyms (the key itself is always a synonym of its node)."""

    def __init__(self, nodes: list[dict[str, Any]]):
        self.nodes = nodes
        self.by_sheet: dict[str, list[dict[str, Any]]] = {s: [] for s in CODEBOOK_SHEETS}
        self.l1_syn: dict[str, dict[str, str]] = {s: {} for s in CODEBOOK_SHEETS}
        #: The outcomes of the review (`OUTCOME_GROUP`), filled below; the default
        #: vocabulary where the codebook declares none.
        self.outcomes: list[dict[str, Any]] = []
        for n in nodes:
            syns = {clean_label(n["l1"].replace("_", " "))}
            if n.get("l2"):
                syns = {clean_label(n["l2"].replace("_", " "))}
            if n.get("l3"):
                syns = {clean_label(n["l3"].replace("_", " "))}
            syns |= {clean_label(s) for s in (n.get("synonyms") or [])}
            for lab in (n.get("label_en"), n.get("label_fr")):
                if lab:
                    syns.add(clean_label(lab))
            syns.discard("")
            entry = {**n, "_syn": syns, "_tok": {s: tuple(s.split()) for s in syns}}
            self.by_sheet[n["sheet"]].append(entry)
            if n["l1"] == OUTCOME_GROUP and n.get("l2"):
                # The outcomes this review declared, whatever sheet they sit in: a death is
                # one outcome, counted among people or among animals.
                self.outcomes.append(entry)
            self.l1_syn[n["sheet"]].setdefault(clean_label(n["l1"].replace("_", " ")), n["l1"])
            if not n.get("l2"):
                for s in syns:
                    self.l1_syn[n["sheet"]].setdefault(s, n["l1"])
        if not self.outcomes:
            for n in DEFAULT_OUTCOMES:
                syns = {clean_label(n["l2"].replace("_", " "))} | {clean_label(x) for x in n["synonyms"]}
                syns |= {clean_label(lab) for lab in (n.get("label_en"), n.get("label_fr")) if lab}
                syns.discard("")
                self.outcomes.append({**n, "_syn": syns, "_tok": {s: tuple(s.split()) for s in syns},
                                      "_default": True})


def _contains(tokens: tuple[str, ...], sub: tuple[str, ...]) -> bool:
    if not sub or len(sub) > len(tokens):
        return False
    return any(tokens[i:i + len(sub)] == sub for i in range(len(tokens) - len(sub) + 1))


def normalise(index: Index, sheet: str, group: Any, covariate: Any) -> dict[str, Any]:
    """The codebook position of a (group, covariate) as written in a paper.

    Returns l1, l2, l3 (None where nothing matched), `matched` (a position was found) and
    `group_key` / `covariate_key`: the codebook keys when matched, else the folded text, so
    that unmatched labels still group by their own spelling and never merge by accident."""
    g, c = clean_label(group), clean_label(covariate)
    nodes = index.by_sheet.get(sheet, [])
    l1 = index.l1_syn.get(sheet, {}).get(g) if g else None
    cand = [n for n in nodes if n["l2"] and (l1 is None or n["l1"] == l1)]
    best, best_len = None, 0
    if c:
        for n in cand:                                           # exact synonym first
            if c in n["_syn"]:
                best, best_len = n, 99
                break
        if best is None:                                         # then whole-word containment
            ctok = tuple(c.split())
            for n in cand:
                for tok in n["_tok"].values():
                    if len(tok) > best_len and _contains(ctok, tok):
                        best, best_len = n, len(tok)
    if best is not None:
        return {"l1": best["l1"], "l2": best["l2"], "l3": best.get("l3"), "matched": True,
                "group_key": best["l1"], "covariate_key": best["l2"]}
    if l1 is not None:                                           # the group is known, the value is not
        return {"l1": l1, "l2": None, "l3": None, "matched": False,
                "group_key": l1, "covariate_key": c or None}
    return {"l1": None, "l2": None, "l3": None, "matched": False,
            "group_key": g or None, "covariate_key": c or None}


def normalise_outcome(index: Index, outcome: Any) -> dict[str, Any]:
    """WHAT a row counts, normalised: `outcome_key` (the codebook key when the free label the
    extraction proposed matches one of the review's outcomes, else the label folded, so two
    spellings of one outcome meet and two outcomes never do) and `outcome_matched`.

    A row read before the outcome was asked carries none: `outcome_key` is None, and the
    pools say so rather than mixing it with a row that names its outcome. Matching is the
    conservative one the covariates use: an exact synonym, then the longest whole-word
    containment."""
    c = clean_label(outcome)
    if not c:
        return {"outcome_key": None, "outcome_matched": False}
    nodes = getattr(index, "outcomes", None) or []
    for n in nodes:
        if c in n["_syn"]:
            return {"outcome_key": n["l2"], "outcome_matched": True}
    ctok, best, best_len = tuple(c.split()), None, 0
    for n in nodes:
        for tok in n["_tok"].values():
            if len(tok) > best_len and _contains(ctok, tok):
                best, best_len = n, len(tok)
    if best is not None:
        return {"outcome_key": best["l2"], "outcome_matched": True}
    return {"outcome_key": c, "outcome_matched": False}


def outcome_names(index: Index, lang: str = "en") -> dict[str, str]:
    """{outcome key: the name the review gives it}. A key nobody declared reads as itself."""
    out: dict[str, str] = {}
    for n in getattr(index, "outcomes", None) or []:
        name = n.get(f"label_{lang}") or n.get("label_en")
        if name:
            out.setdefault(n["l2"], name)
    return out


def outcome_display(names: dict[str, str], key: Any) -> str | None:
    if not key:
        return None
    return names.get(key) or str(key).replace("_", " ")


def find_variable(index: Index, *texts: Any) -> tuple[str, str] | None:
    """The codebook GROUP a variable's name denotes, as (sheet, l1), or None. PURE.

    The join between a model's predictor and the question the extraction asked. A model
    names its variables in its own words ("occupation of the cases", "temperature"); the
    codebook names what every paper was read for. Matching the two turns a count of
    MENTIONS into a count of READINGS, which is the whole difference between a word that
    appears in an abstract and a figure a paper reports.

    Each text is tried in order, so the variable's own name wins over its keywords. Within
    one text: an exact level-1 synonym first, then the longest whole-word containment, so
    "occupation of the cases" finds `occupation`. Two different groups matching equally
    well return None: an ambiguous join is worth less than no join, because the caller can
    say "not matched" but cannot un-say a wrong variable."""
    for text_ in texts:
        t = clean_label(text_)
        if not t:
            continue
        exact = {(sheet, l1) for sheet, syns in index.l1_syn.items()
                 for syn, l1 in syns.items() if syn == t}
        if len(exact) == 1:
            return next(iter(exact))
        if exact:
            continue                                   # ambiguous: no join rather than a wrong one
        ttok = tuple(t.split())
        best: set[tuple[str, str]] = set()
        best_len = 0
        for sheet, syns in index.l1_syn.items():
            for syn, l1 in syns.items():
                stok = tuple(syn.split())
                if len(stok) >= best_len and _contains(ttok, stok):
                    if len(stok) > best_len:
                        best, best_len = set(), len(stok)
                    best.add((sheet, l1))
        if len(best) == 1:
            return next(iter(best))
    return None


def label_path(n: dict[str, Any]) -> str | None:
    parts = [n.get("l1"), n.get("l2"), n.get("l3")]
    path = " > ".join(p for p in parts if p)
    return path if n.get("matched") and path else None


def annotate(index: Index, obs: dict[str, Any]) -> dict[str, Any]:
    """The observation with its codebook position added (the stored labels are untouched),
    and WHAT it counts (`outcome_key`), read the same way."""
    n = normalise(index, obs.get("sheet") or "", obs.get("group"), obs.get("covariate"))
    return {**obs, "l1": n["l1"], "l2": n["l2"], "l3": n["l3"], "matched": n["matched"],
            "group_key": n["group_key"], "covariate_key": n["covariate_key"], "label_path": label_path(n),
            **normalise_outcome(index, obs.get("outcome"))}


def asked_variable_keys(nodes: list[dict[str, Any]]) -> list[str]:
    """The variables a review asks of every paper, as `sheet.group`, sorted. PURE.

    One list for two uses that must never disagree: the prompt asks for exactly these, and
    each extraction records exactly these as what it was asked. A key here is a register
    row on the Variables of interest page, which is why the shape is the page's."""
    return sorted({f"{n['sheet']}.{n['l1']}" for n in nodes if n.get("l1")})


#: Combien de valeurs par variable le prompt cite, et la taille du bloc. Un codebook de
#: cent groupes ne tient pas dans un prompt à côté du texte de l'article : le bloc est donc
#: borné, et il DIT qu'il est borné plutôt que de laisser croire que la liste est entière.
_ASK_MAX_VALUES = 10
_ASK_MAX_CHARS = 3500
#: Les groupes qui ne tiennent plus en entier dans cette borne sont TOUS nommés après elle,
#: sans borne, chacun avec ses clés de valeurs (au plus ce nombre), comme le vocabulaire
#: qu'il remplace les nommait : borner aussi cette queue (« and N more ») perdait, sur un
#: codebook de 150 groupes, 10 groupes entiers et les valeurs de 130 autres.
_TAIL_MAX_VALUE_KEYS = 8
#: L'en-tête du bloc, présent UNE fois dans le prompt système de l'extraction.
CODEBOOK_PROMPT_HEADER = "VARIABLES THIS REVIEW ASKS FOR"


def codebook_prompt(nodes: list[dict[str, Any]], lang: str = "en") -> str:
    """THE codebook block of the extraction prompt: what THIS review asks of the paper, and
    how a group is named, in ONE list. PURE.

    It was two blocks that said the same names twice in overlapping forms: the vocabulary
    (`PREFERRED GROUP NAMES`: each sheet's group keys with up to eight value keys, no size
    cap) and the asked variables (each group by its label, its sheet and its key, with up to
    ten value labels, capped). With the one_health starter that was 1,006 + 1,913 characters
    of the 6,067 of the system prompt, sent with every call, and an abstract call is half
    system prompt. One line per group now carries both: its label, its sheet, its key (the
    name the model must write in 'group') and its values; one instruction carries both
    rules. Past the bound of those lines (_ASK_MAX_CHARS), EVERY other group is still named,
    with no bound, by its key and up to eight value keys, exactly as the vocabulary named it:
    nothing the two blocks said is lost, whatever the size of the codebook.

    `asked_variable_keys` stays the list of what is asked and recorded (`vars_asked`)."""
    by: dict[str, list[str]] = {}
    value_keys: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    for n in nodes:
        key = f"{n['sheet']}.{n['l1']}"
        by.setdefault(key, [])
        value_keys.setdefault(key, [])
        label = (n.get("label_en") if (lang or "en").lower().startswith("en") else n.get("label_fr"))
        if not n.get("l2"):
            names.setdefault(key, label or n["l1"].replace("_", " "))
        else:
            value = label or n["l2"].replace("_", " ")
            if value not in by[key] and len(by[key]) < _ASK_MAX_VALUES:
                by[key].append(value)
            if n["l2"] not in value_keys[key] and len(value_keys[key]) < _TAIL_MAX_VALUE_KEYS:
                value_keys[key].append(n["l2"])
    if not by:
        return ""
    order = {s: i for i, s in enumerate(CODEBOOK_SHEETS)}
    lines: list[str] = []
    left: dict[str, list[str]] = {}
    size = 0
    for key in sorted(by, key=lambda k: (order.get(k.partition(".")[0], len(order)), k)):
        sheet, _, group = key.partition(".")
        name = names.get(key) or group.replace("_", " ")
        line = f"- {name} (sheet {sheet}, group {group})"
        if by[key]:
            line += ": " + ", ".join(by[key])
        if size + len(line) > _ASK_MAX_CHARS:
            left.setdefault(sheet, []).append(group)
            continue
        lines.append(line)
        size += len(line)
    tail = ""
    if left:
        # Every group past the bound, by sheet, with its value keys: never "and N more".
        n_left = sum(len(v) for v in left.values())
        parts = []
        for sheet in sorted(left, key=lambda s: order.get(s, len(order))):
            items = "; ".join(g + (f" ({', '.join(value_keys[f'{sheet}.{g}'])})"
                                   if value_keys.get(f"{sheet}.{g}") else "")
                              for g in left[sheet])
            parts.append(f"{sheet}: {items}")
        tail = (f"\n{n_left} more variables are not listed here in full for length. Their group "
                f"names, by sheet, with their values:\n" + "\n".join(parts)
                + "\nReport them too when the paper gives data on them.")
    return (f"\n\n{CODEBOOK_PROMPT_HEADER}, from its codebook. Report each of these when the paper "
            "gives data on it, one observation per value, with 'group' spelled exactly as the "
            "group name in brackets and 'covariate' in the paper's own words. A variable the "
            "paper says nothing about is simply left out: never infer it. For data on something "
            "not listed, use a listed group name when one fits, otherwise write your own group.\n"
            + "\n".join(lines) + tail)


def asked_variables_prompt(nodes: list[dict[str, Any]], lang: str = "en") -> str:
    """The name the codebook block had when it was the second of two: `codebook_prompt`,
    which now carries the vocabulary as well. Kept so that its importers keep working."""
    return codebook_prompt(nodes, lang)


# ─────────────────────────────────────────────────────────────────────────────
# A scenario's codebook
# ─────────────────────────────────────────────────────────────────────────────
def get_codebook(scenario_id: str | None) -> dict[str, Any]:
    """{source: 'default' | 'custom', nodes}. The default when the scenario stores none, or
    when the stored one cannot be read."""
    if scenario_id:
        try:
            with engine.connect() as conn:
                raw = conn.execute(text("SELECT codebook_json FROM scenario_settings WHERE scenario_id = :sid"),
                                   {"sid": scenario_id}).scalar()
            if raw:
                data = raw if isinstance(raw, dict) else json.loads(raw)
                return {"source": "custom", "nodes": validate_nodes(data.get("nodes"))}
        except Exception as e:                                   # noqa: BLE001 - fall back, never block
            logger.warning(f"get_codebook {scenario_id}: {e}")
    return {"source": "default", "nodes": [dict(n) for n in DEFAULT_NODES]}


def get_index(scenario_id: str | None) -> Index:
    return Index(get_codebook(scenario_id)["nodes"])


def _store(scenario_id: str, nodes: list[dict[str, Any]] | None, by: str | None = None) -> None:
    """Write the scenario's codebook (None: back to the default), and who wrote it
    (`codebook_by`, WP-39: `core.actor_of`)."""
    payload = json.dumps({"nodes": nodes}, ensure_ascii=False) if nodes else None
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO scenario_settings (scenario_id, codebook_json, codebook_by)
            VALUES (:sid, CAST(:j AS jsonb), :by)
            ON CONFLICT (scenario_id) DO UPDATE SET codebook_json = CAST(:j AS jsonb),
                                                    codebook_by = :by
        """), {"sid": scenario_id, "j": payload, "by": by})


def unmapped_labels(scenario_id: str, top: int = 50, offset: int = 0) -> dict[str, Any]:
    """Labels in the relevant corpus that match nothing in the codebook, most frequent first,
    so a reviewer can map them. Counted over ALL the relevant articles; `offset` pages
    through them, so every label can be reached from the screen, not only the first 500."""
    thr = _get_scenario_threshold(scenario_id)
    gate = relevant_gate_sql("d", "ars", ":thr")
    index = get_index(scenario_id)
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT o->>'sheet' AS sheet, o->>'group' AS grp, o->>'covariate' AS cov,
                   COUNT(*) AS n_rows, COUNT(DISTINCT d.id) AS n_articles
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            CROSS JOIN LATERAL jsonb_array_elements(d.extraction_json->'observations') AS o
            WHERE ars.scenario_id = :sid AND {gate}
              AND jsonb_typeof(d.extraction_json->'observations') = 'array'
            GROUP BY 1, 2, 3
        """), {"sid": scenario_id, "thr": thr}).mappings().all()
    mapped = unmapped = 0
    miss = []
    for r in rows:
        n = normalise(index, r["sheet"] or "", r["grp"], r["cov"])
        if n["matched"]:
            mapped += int(r["n_rows"])
        else:
            unmapped += int(r["n_rows"])
            miss.append({"sheet": r["sheet"], "group": r["grp"], "covariate": r["cov"],
                         "n_rows": int(r["n_rows"]), "n_articles": int(r["n_articles"]),
                         "l1": n["l1"]})
    miss.sort(key=lambda m: (-m["n_rows"], str(m["covariate"])))
    return {"scenario_id": scenario_id, "rows_mapped": mapped, "rows_unmapped": unmapped,
            "n_distinct_unmapped": len(miss), "offset": offset, "unmapped": miss[offset:offset + top]}


# ─────────────────────────────────────────────────────────────────────────────
# Endpoints
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/user-scenarios/{scenario_id}/codebook")
def read_codebook(scenario_id: str) -> dict[str, Any]:
    _get_user_scenario_or_404(scenario_id)
    cb = get_codebook(scenario_id)
    return {"scenario_id": scenario_id, "source": cb["source"], "n_nodes": len(cb["nodes"]),
            "nodes": cb["nodes"]}


@app.get("/user-scenarios/{scenario_id}/codebook/export")
def export_codebook(scenario_id: str) -> Response:
    _get_user_scenario_or_404(scenario_id)
    body = codebook_to_csv(get_codebook(scenario_id)["nodes"]).encode("utf-8-sig")
    return Response(content=body, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="codebook_{re.sub(r"[^A-Za-z0-9_-]", "_", scenario_id)}.csv"'})


@app.put("/user-scenarios/{scenario_id}/codebook")
def write_codebook(scenario_id: str, payload: dict[str, Any], request: Request = None,
                   _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Write `{"nodes": [...]}` as the scenario's codebook.

    `"mode": "add"` keeps the vocabulary already there and folds the nodes into it, which
    is what an annex wants: it names a review's own covariates, next to a starter rather
    than over it. Without it the write REPLACES, as an import does."""
    _get_user_scenario_or_404(scenario_id)
    add = str(payload.get("mode") or "replace").strip().lower() == "add"
    try:
        if add:
            nodes, n_added, n_merged = merge_nodes(get_codebook(scenario_id)["nodes"],
                                                   payload.get("nodes"))
        else:
            nodes, n_added, n_merged = validate_nodes(payload.get("nodes")), 0, 0
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    _store(scenario_id, nodes, by=actor_of(request))
    return {"scenario_id": scenario_id, "source": "custom", "n_nodes": len(nodes),
            "mode": "add" if add else "replace", "n_added": n_added, "n_merged": n_merged}


@app.post("/user-scenarios/{scenario_id}/codebook/import")
async def import_codebook(scenario_id: str, request: Request, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Replace the codebook with a CSV (sheet, level1, level2, level3, synonyms, label_en,
    label_fr) sent as the request body: the reviewers' hierarchy."""
    _get_user_scenario_or_404(scenario_id)
    body = (await request.body()).decode("utf-8", "replace")
    try:
        nodes = parse_codebook_csv(body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    _store(scenario_id, nodes, by=actor_of(request))
    return {"scenario_id": scenario_id, "source": "custom", "n_nodes": len(nodes)}


@app.delete("/user-scenarios/{scenario_id}/codebook")
def reset_codebook(scenario_id: str, request: Request = None,
                   _: None = Depends(require_api_key)) -> dict[str, Any]:
    _get_user_scenario_or_404(scenario_id)
    _store(scenario_id, None, by=actor_of(request))
    return {"scenario_id": scenario_id, "source": "default", "n_nodes": len(DEFAULT_NODES)}


@app.get("/codebook/templates")
def read_codebook_templates(lang: str = Query("en", max_length=8)) -> dict[str, Any]:
    """The starter vocabularies a reviewer can load, and which one a new scenario begins
    with. Not per scenario: a starter is the same for everyone, which is the point."""
    return {"templates": template_list(lang), "default_for_new": DEFAULT_TEMPLATE}


@app.post("/user-scenarios/{scenario_id}/codebook/template/{key}")
def load_codebook_template(scenario_id: str, key: str, request: Request = None,
                           _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Replace the scenario's codebook with a starter.

    It REPLACES, like an import does, and says how many nodes it wrote: a starter loaded
    on top of a hand-mapped codebook would otherwise lose the mapping silently. The stored
    extractions are untouched, because labels are normalised at read time: loading a
    starter re-reads every extraction already made through the new vocabulary, with no new
    model call."""
    _get_user_scenario_or_404(scenario_id)
    try:
        nodes = codebook_template(key)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    _store(scenario_id, nodes, by=actor_of(request))
    return {"scenario_id": scenario_id, "source": "custom", "template": key,
            "n_nodes": len(nodes)}


@app.get("/user-scenarios/{scenario_id}/codebook/unmapped")
def read_unmapped(scenario_id: str, top: int = Query(50, ge=1, le=500),
                  offset: int = Query(0, ge=0)) -> dict[str, Any]:
    _get_user_scenario_or_404(scenario_id)
    return unmapped_labels(scenario_id, top, offset)


@app.post("/user-scenarios/{scenario_id}/codebook/synonym")
def add_synonym(scenario_id: str, payload: dict[str, Any], request: Request = None,
                _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Map a label as a paper wrote it to a codebook node: adds it as a synonym of
    (sheet, l1, l2). The default codebook is copied into the scenario first."""
    _get_user_scenario_or_404(scenario_id)
    sheet = sheet_key(payload.get("sheet"))
    l1, l2 = key_slug(payload.get("l1")) or None, key_slug(payload.get("l2")) or None
    label = clean_label(payload.get("label"))
    if sheet is None or not l1 or not label:
        raise HTTPException(status_code=422, detail=say("sheet, l1 and label are required",
                                                        "sheet, l1 et label sont requis"))
    cb = get_codebook(scenario_id)
    target = next((n for n in cb["nodes"] if n["sheet"] == sheet and n["l1"] == l1 and n.get("l2") == l2), None)
    if target is None:
        raise HTTPException(status_code=404, detail=say("no such node in the codebook: add it first",
                                                        "ce nœud n'est pas dans le codebook : ajoutez-le d'abord"))
    if label not in target["synonyms"]:
        if len(target["synonyms"]) >= _MAX_SYNONYMS:
            # Said, not stored: the label used to be appended then cut off, with a 200.
            node = f"{sheet} > {l1}" + (f" > {l2}" if l2 else "")
            raise HTTPException(status_code=422, detail=say(
                f"{node} already has {_MAX_SYNONYMS} synonyms, the maximum: '{label}' was not "
                "added. Split the node, or remove a synonym first.",
                f"{node} a déjà {_MAX_SYNONYMS} synonymes, le maximum : « {label} » n'a pas été "
                "ajouté. Scindez le nœud, ou retirez d'abord un synonyme."))
        target["synonyms"] = target["synonyms"] + [label]
    _store(scenario_id, cb["nodes"], by=actor_of(request))
    return {"scenario_id": scenario_id, "source": "custom", "node": {"sheet": sheet, "l1": l1, "l2": l2},
            "synonyms": target["synonyms"]}
