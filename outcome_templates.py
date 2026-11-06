"""Predefined OUTCOME templates for the GESICA operational targets.

The notes emphasise "bien définir les outcomes": these are ready-made, well-specified
outcomes (emergency-department overload, incoming-call volume, call surge, bed occupancy)
that a user can apply to a scenario's model in one click, then upload a matching hospital
extract and train - instead of hand-defining the target each time. Pure/importable
(no DB, no FastAPI); `main` builds the data_template + persists.

Each template carries:
  - outcome     : name, machine_name, task_type, unit, positive_class
  - algorithm   : family + metric (+ quantile for the extremal/surge template)
  - features    : suggested predictor columns to include (source=user; the operator fills them)
  - alert_thresholds : optional monitor bands (regression), else None (classification auto-bands)
"""
from __future__ import annotations

from typing import Any

TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "ed_overload",
        "name": "Surcharge des urgences",
        "name_en": "Emergency department overload",
        "description": "Prédire si le service d'urgence sera en surcharge (lits disponibles sous le seuil critique).",
        "description_en": "Predict whether the emergency department will be overloaded (available beds under the critical threshold).",
        "outcome": {"name": "Surcharge urgences", "machine_name": "ed_overload",
                    "task_type": "classification", "unit": "", "positive_class": "surcharge"},
        "algorithm": {"family": "gradient_boosting", "metric": "average_precision"},
        "features": [
            {"name": "Lits disponibles", "machine_name": "available_beds", "dtype": "int"},
            {"name": "Taux d'occupation", "machine_name": "occupancy_rate", "dtype": "float"},
            {"name": "Passages aux urgences (24 h)", "machine_name": "ed_visits", "dtype": "int"},
            {"name": "Appels entrants (24 h)", "machine_name": "incoming_calls", "dtype": "int"},
        ],
        "alert_thresholds": None,
    },
    {
        "id": "bed_occupancy",
        "name": "Taux d'occupation des lits",
        "name_en": "Bed occupancy rate",
        "description": "Prédire le taux de remplissage des lits (0–100 %).",
        "description_en": "Predict the bed occupancy rate (0–100 %).",
        "outcome": {"name": "Taux d'occupation", "machine_name": "occupancy_rate",
                    "task_type": "regression", "unit": "%", "positive_class": None},
        "algorithm": {"family": "gradient_boosting", "metric": "rmse"},
        "features": [
            {"name": "Passages aux urgences (24 h)", "machine_name": "ed_visits", "dtype": "int"},
            {"name": "Admissions (24 h)", "machine_name": "admissions", "dtype": "int"},
            {"name": "Sorties (24 h)", "machine_name": "discharges", "dtype": "int"},
        ],
        # `label` is the French one, as stored before; `label_fr` and `label_en` let the
        # monitor and the Variables tab show the band in the interface's language
        # (`band_label`, `localize_bands`).
        "alert_thresholds": {
            "green": {"range": "< 85", "label": "Normal", "label_fr": "Normal", "label_en": "Normal"},
            "orange": {"range": "85–95", "label": "Tendu", "label_fr": "Tendu", "label_en": "Strained"},
            "red": {"range": "> 95", "label": "Saturation", "label_fr": "Saturation",
                    "label_en": "Saturated"},
        },
    },
    {
        "id": "call_volume",
        "name": "Volume d'appels entrants",
        "name_en": "Incoming call volume",
        "description": "Prédire le nombre d'appels entrants au centre de régulation médicale.",
        "description_en": "Predict the number of incoming calls at the emergency dispatch centre.",
        "outcome": {"name": "Appels entrants", "machine_name": "incoming_calls",
                    "task_type": "count", "unit": "appels/jour", "positive_class": None},
        "algorithm": {"family": "gradient_boosting", "metric": "mae"},
        "features": [
            {"name": "Jour de la semaine", "machine_name": "day_of_week", "dtype": "category"},
            {"name": "Température moyenne", "machine_name": "temp_mean", "dtype": "float"},
            {"name": "Pollution (PM2.5)", "machine_name": "pm2_5", "dtype": "float"},
            {"name": "Incidence grippale (ILI)", "machine_name": "ili_incidence", "dtype": "float"},
        ],
        "alert_thresholds": None,
    },
    {
        "id": "call_surge",
        "name": "Pic d'appels (surcharge de la centrale)",
        "name_en": "Call surge (dispatch centre overload)",
        "description": "Anticiper les PICS d'appels (quantile haut), pas la moyenne - via la forêt extrémale (extremal_rf).",
        "description_en": "Anticipate call PEAKS (a high quantile), not the mean, with the extremal forest (extremal_rf).",
        "outcome": {"name": "Pic d'appels", "machine_name": "incoming_calls",
                    "task_type": "regression", "unit": "appels/jour", "positive_class": None},
        "algorithm": {"family": "extremal_rf", "metric": "pinball", "quantile": 0.9},
        "features": [
            {"name": "Jour de la semaine", "machine_name": "day_of_week", "dtype": "category"},
            {"name": "Température moyenne", "machine_name": "temp_mean", "dtype": "float"},
            {"name": "Pollution (PM2.5)", "machine_name": "pm2_5", "dtype": "float"},
            {"name": "Incidence grippale (ILI)", "machine_name": "ili_incidence", "dtype": "float"},
        ],
        "alert_thresholds": None,
    },
]

_BY_ID = {t["id"]: t for t in TEMPLATES}


def _english(lang: str | None) -> bool:
    return str(lang or "").strip().lower().startswith("en")


def as_list(lang: str | None = None) -> list[dict]:
    """JSON-safe catalogue for the picker (id, name, description, outcome, algorithm,
    feature names). `name` and `description` are in the requested language (French by
    default); `name_en` and `description_en` are always there too. The English interface
    showed the French names."""
    en = _english(lang)
    return [
        {
            "id": t["id"],
            "name": t["name_en"] if en else t["name"],
            "description": t["description_en"] if en else t["description"],
            "name_fr": t["name"], "name_en": t["name_en"],
            "description_fr": t["description"], "description_en": t["description_en"],
            "outcome": dict(t["outcome"]), "algorithm": dict(t["algorithm"]),
            "features": [dict(f) for f in t["features"]],
        }
        for t in TEMPLATES
    ]


def band_label(band: Any, lang: str | None) -> str | None:
    """The label of one alert band in `lang`: its `label_en` or `label_fr` when it carries
    them (a template's band), else its `label` as stored (a band the model wrote, which the
    variables' translation renders)."""
    if not isinstance(band, dict):
        return None
    own = band.get("label_en" if _english(lang) else "label_fr")
    return own if isinstance(own, str) and own else band.get("label")


def localize_bands(variables: Any, lang: str | None) -> Any:
    """`variables` with each alert band's `label` in `lang`, where the band carries its two
    labels. The same object when no band does, or when no language is named."""
    bands = variables.get("alert_thresholds") if isinstance(variables, dict) else None
    if not lang or not isinstance(bands, dict) or not any(
            isinstance(b, dict) and ("label_en" in b or "label_fr" in b) for b in bands.values()):
        return variables
    out = dict(variables)
    out["alert_thresholds"] = {
        level: ({**band, "label": band_label(band, lang)} if isinstance(band, dict) else band)
        for level, band in bands.items()}
    return out


def get(template_id: str) -> dict | None:
    t = _BY_ID.get(str(template_id or "").strip())
    return {k: (v if not isinstance(v, list) else [dict(x) for x in v])
            for k, v in t.items()} if t else None
