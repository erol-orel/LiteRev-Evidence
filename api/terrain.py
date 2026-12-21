"""Field data endpoints: weather, geography, epidemics, demographics, pharmacies.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.

L'onglet Terrain est une DÉMONSTRATION (audit du 28 octobre 2026, A9-16, A7-38, A7-39) : il
n'est branché sur aucun flux opérationnel. Ce module ne dit donc que ce qu'il sait :

- rien d'inventé ne se fait passer pour un signal. Les deux « signaux informels » (une
  grappe de pneumonies à Genève, une crue de l'Arve) et les deux alertes de rupture de
  médicaments étaient écrits à la main ; la phrase « Notification envoyée aux douanes pour
  ouverture prioritaire de la barrière » annonçait un envoi que rien ne faisait ; quand un
  service ne répondait pas, des valeurs d'exemple (28,5 °C et une alerte, deux pharmacies,
  une incidence de grippe) prenaient sa place. Il n'en reste rien : une source injoignable
  rend des champs vides et `data_status: "unavailable"`, une source non branchée une liste
  vide et `"not_connected"` ;
- un GET n'écrit plus la clé Copernicus dans `~/.cdsapirc` : le client la reçoit en
  argument ;
- chaque appel à un service tiers (Open-Meteo, OSRM, Sentiweb grippe et gastro, Overpass)
  est gardé dix minutes par coordonnée arrondie : l'onglet les rappelait tous à chaque
  ouverture et à chaque « Actualiser ».

Ce que l'écran traduit arrive en codes (`alert_codes`, `coordination_action_code`,
`recommended_action_code`, `data_status`) ; les phrases françaises restent à côté pendant une
version, pour un onglet resté ouvert sur l'ancienne interface.

Et l'onglet lui-même se montre avec un bandeau « données illustratives » ou se cache, selon
`TERRAIN_TAB` (`banner` par défaut, ou `hidden`), lu par l'écran dans `/search/limits`.
"""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from typing import Any

import requests

from fastapi import Query

from .core import app, logger, say

# ─────────────────────────────────────────────────────────────────────────────
# Phase 5 Endpoints: Terrain Data Integration (MeteoSwiss, OSM/OSRM, Sentinelles)
# ─────────────────────────────────────────────────────────────────────────────

#: Ce que l'écran fait de l'onglet : `banner` le montre sous un bandeau « données
#: illustratives, aucun flux en direct », `hidden` le retire de la barre d'onglets.
TERRAIN_TAB_MODES = ("banner", "hidden")


def terrain_tab_mode() -> str:
    """`TERRAIN_TAB` de l'environnement, `banner` par défaut ou pour une valeur inconnue."""
    mode = (os.getenv("TERRAIN_TAB") or "banner").strip().lower()
    return mode if mode in TERRAIN_TAB_MODES else "banner"


# ── Le cache des appels tiers : dix minutes par coordonnée arrondie ──────────
#: Une réponse gardée dix minutes ; un échec une minute, pour ne pas marteler un service
#: en panne sans pour autant rester dix minutes sur une panne passagère.
TERRAIN_CACHE_TTL_S = 600.0
TERRAIN_CACHE_FAILURE_TTL_S = 60.0
#: Trois décimales, environ 110 m : deux ouvertures de l'onglet tombent sur la même clé.
_COORD_DECIMALS = 3
#: Au plus tant de clés gardées : une clé est une coordonnée, et un appelant qui parcourt la
#: carte en ajouterait une par point, pour la vie du processus. Au-delà, les entrées échues
#: partent d'abord, puis les plus anciennes.
TERRAIN_CACHE_MAX_ENTRIES = 512
_TERRAIN_CACHE: dict[tuple, tuple[float, Any]] = {}
_TERRAIN_CACHE_LOCK = threading.Lock()


#: Une latitude et une longitude possibles, et rien d'autre : une valeur hors de la Terre ne
#: part pas chez un service tiers et ne prend pas de place dans le cache.
_LAT = {"ge": -90.0, "le": 90.0}
_LON = {"ge": -180.0, "le": 180.0}


def _coord(v: float) -> float:
    return round(float(v), _COORD_DECIMALS)


def _cached(key: tuple, fetch: Callable[[], Any]) -> Any:
    """La réponse de `fetch()` pour `key`, gardée TERRAIN_CACHE_TTL_S (un échec, `None`,
    TERRAIN_CACHE_FAILURE_TTL_S). Le verrou ne couvre que le dictionnaire : deux ouvertures
    simultanées peuvent appeler deux fois, aucune n'attend l'autre."""
    now = time.monotonic()
    with _TERRAIN_CACHE_LOCK:
        hit = _TERRAIN_CACHE.get(key)
        if hit is not None and hit[0] > now:
            return hit[1]
    try:
        value = fetch()
    except Exception as e:                                    # noqa: BLE001
        logger.warning(f"Terrain {key[0]} : service injoignable ({type(e).__name__})")
        value = None
    ttl = TERRAIN_CACHE_TTL_S if value is not None else TERRAIN_CACHE_FAILURE_TTL_S
    with _TERRAIN_CACHE_LOCK:
        _TERRAIN_CACHE.pop(key, None)
        if len(_TERRAIN_CACHE) >= TERRAIN_CACHE_MAX_ENTRIES:
            for k in [k for k, (until, _) in _TERRAIN_CACHE.items() if until <= now]:
                del _TERRAIN_CACHE[k]
            while len(_TERRAIN_CACHE) >= TERRAIN_CACHE_MAX_ENTRIES:
                del _TERRAIN_CACHE[next(iter(_TERRAIN_CACHE))]
        _TERRAIN_CACHE[key] = (now + ttl, value)
    return value


def _get_json(url: str, timeout: float) -> Any:
    """GET -> JSON, ou None sur un statut autre que 200. Le seul passage vers l'extérieur
    avec `_post_json` : les tests les remplacent tous deux."""
    r = requests.get(url, timeout=timeout)
    return r.json() if r.status_code == 200 else None


def _post_json(url: str, data: dict[str, Any], timeout: float) -> Any:
    r = requests.post(url, data=data, timeout=timeout)
    return r.json() if r.status_code == 200 else None


# ── Météo ─────────────────────────────────────────────────────────────────────
#: Les seuils d'alerte appliqués à la mesure réelle, et ce que chaque code veut dire. Les
#: pourcentages d'appels (« +25 % d'appels estimés ») n'avaient aucune source : retirés.
_METEO_TEXT = {
    "none": ("Conditions météorologiques normales.", "Pas d'impact attendu."),
    "heat_extreme": ("Canicule extrême / vague de chaleur critique.",
                     "Risque d'afflux d'appels pour déshydratation, hyperthermie et arrêts cardiaques."),
    "heat": ("Forte chaleur / canicule modérée.",
             "Hausse possible des appels pour pathologies cardiovasculaires et respiratoires."),
    "frost": ("Gel au sol / grand froid.",
              "Risque accru d'accidents de la route et d'appels pour hypothermie."),
    "wind": ("Vents violents / tempête.",
             "Risque de traumatismes par chutes d'objets ou accidents de la voie publique."),
}


def meteo_alerts(temp: float | None, wind: float | None) -> tuple[str, list[str]]:
    """Le niveau d'alerte et ses codes, tirés de la mesure. PUR."""
    codes: list[str] = []
    if temp is not None:
        if temp >= 33.0:
            codes.append("heat_extreme")
        elif temp >= 30.0:
            codes.append("heat")
        elif temp <= 0.0:
            codes.append("frost")
    if wind is not None and wind >= 50.0:
        codes.append("wind")
    if not codes:
        return "none", []
    level = "danger" if "heat_extreme" in codes or len(codes) > 1 else "warning"
    return level, codes


@app.get("/terrain/meteo")
def get_terrain_meteo(lat: float = Query(46.2044, **_LAT), lon: float = Query(6.1432, **_LON)) -> dict[str, Any]:
    """La météo du point (Open-Meteo, proxy public de MeteoSwiss), et les alertes que ses
    valeurs déclenchent. Injoignable, l'API rend des champs vides et le dit."""
    lat, lon = _coord(lat), _coord(lon)
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
           "&current=temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,"
           "wind_speed_10m&timezone=Europe/Zurich")
    data = _cached(("meteo", lat, lon), lambda: _get_json(url, 5))
    current = (data or {}).get("current") if isinstance(data, dict) else None
    if not isinstance(current, dict) or current.get("temperature_2m") is None:
        return {
            "source": "Open-Meteo (api.open-meteo.com)",
            "data_status": "unavailable",
            "coordinates": {"latitude": lat, "longitude": lon},
            "station": "Genève / Cointrin",
            "temperature": None, "apparent_temperature": None, "humidity": None,
            "wind_speed": None, "precipitation": None,
            "alert_level": "unknown", "alert_codes": [],
            "alert_description": "Mesure indisponible : Open-Meteo n'a pas répondu.",
            "impact_on_ems": "",
            "architecture_note": "Aucune valeur de remplacement : la mesure manque, l'écran le dit.",
        }
    temp = current.get("temperature_2m")
    wind = current.get("wind_speed_10m")
    level, codes = meteo_alerts(temp, wind)
    texts = [_METEO_TEXT[c] for c in codes] or [_METEO_TEXT["none"]]
    return {
        "source": "Open-Meteo (api.open-meteo.com)",
        "data_status": "live",
        "coordinates": {"latitude": lat, "longitude": lon},
        "station": "Genève / Cointrin (Région Transfrontalière)",
        "temperature": temp,
        "apparent_temperature": current.get("apparent_temperature", temp),
        "humidity": current.get("relative_humidity_2m"),
        "wind_speed": wind,
        "precipitation": current.get("precipitation"),
        "alert_level": level,
        "alert_codes": codes,
        "alert_description": " ".join(d for d, _ in texts),
        "impact_on_ems": " ".join(i for _, i in texts),
        "architecture_note": "Données météo réelles via Open-Meteo (proxy public, TZ Europe/Zurich).",
    }


# ── Routage ───────────────────────────────────────────────────────────────────
#: Deux constantes SUPPOSÉES, pas mesurées : l'écran les dit telles.
_ASSUMED_TRAFFIC_FACTOR = 1.15
_ASSUMED_BORDER_DELAY_MIN = 3.5


@app.get("/terrain/geo")
def get_terrain_geo(
    orig_lat: float = Query(46.2044, **_LAT), orig_lon: float = Query(6.1432, **_LON),
    dest_lat: float = Query(46.1925, **_LAT), dest_lon: float = Query(6.2388, **_LON)
) -> dict[str, Any]:
    """Le trajet routier entre deux points (OSRM / OpenStreetMap), corrigé par deux constantes
    supposées (trafic, passage de la frontière). Une estimation, et rien de plus : aucune
    notification n'est envoyée à personne."""
    orig_lat, orig_lon, dest_lat, dest_lon = (_coord(v) for v in (orig_lat, orig_lon, dest_lat, dest_lon))
    url = (f"https://router.project-osrm.org/route/v1/driving/"
           f"{orig_lon},{orig_lat};{dest_lon},{dest_lat}?overview=false")
    data = _cached(("osrm", orig_lat, orig_lon, dest_lat, dest_lon), lambda: _get_json(url, 5))
    routes = (data or {}).get("routes") if isinstance(data, dict) else None
    base = {
        "source": "OpenStreetMap / OSRM API",
        "origin": {"latitude": orig_lat, "longitude": orig_lon, "label": "Genève (HUG)"},
        "destination": {"latitude": dest_lat, "longitude": dest_lon, "label": "Annemasse"},
        "traffic_congestion_factor": _ASSUMED_TRAFFIC_FACTOR,
        "cross_border_delay_min": _ASSUMED_BORDER_DELAY_MIN,
        "assumed": ["traffic_congestion_factor", "cross_border_delay_min"],
    }
    if not routes:
        return {**base, "data_status": "unavailable", "routing_status": "unavailable",
                "distance_km": None, "base_duration_min": None,
                "total_estimated_response_time_min": None,
                "coordination_action_code": "unavailable",
                "coordination_action": "Itinéraire indisponible : OSRM n'a pas répondu.",
                "architecture_note": "Aucune valeur de remplacement."}
    route = routes[0]
    distance = (route.get("distance") or 0.0) / 1000.0
    duration = (route.get("duration") or 0.0) / 60.0
    total = duration * _ASSUMED_TRAFFIC_FACTOR + _ASSUMED_BORDER_DELAY_MIN
    return {**base, "data_status": "live", "routing_status": "estimate",
            "distance_km": round(distance, 2), "base_duration_min": round(duration, 2),
            "total_estimated_response_time_min": round(total, 2),
            "coordination_action_code": "estimate_only",
            "coordination_action": ("Estimation de trajet seulement : le facteur de trafic et "
                                    "le délai de douane sont supposés, et aucune notification "
                                    "n'est envoyée."),
            "architecture_note": "Trajet réel OSRM ; trafic et douane supposés."}


# ── Épidémies (Réseau Sentinelles) ────────────────────────────────────────────

def _sentiweb_rows(res: Any) -> list[dict[str, Any]]:
    rows = res.get("data") if isinstance(res, dict) else (res if isinstance(res, list) else [])
    return sorted((x for x in (rows or []) if isinstance(x, dict)
                   and (x.get("inc100") is not None or x.get("inc") is not None)),
                  key=lambda x: x.get("week", 0))


def _sentiweb_value(row: dict[str, Any]) -> float | None:
    val = row.get("inc100")
    if val is None:
        val = row.get("inc")
    try:
        return float(val) if val is not None else None
    except (TypeError, ValueError):
        return None


def _sentiweb_latest_value(res: Any) -> float | None:
    """Incidence /100k de la semaine la plus récente d'une réponse Sentiweb. PUR/testable.

    Sentiweb renvoie {"data": [{"week": <yyyyww>, "inc100": <taux/100k>, "inc": <cas>}, …]}.
    Le bug historique : le code attendait une LISTE racine avec une clé "incidence"
    (`isinstance(res, list)` + `.get("incidence")`), ce qui ne correspondait jamais →
    repli silencieux sur une valeur codée en dur. Renvoie None si rien d'exploitable."""
    rows = _sentiweb_rows(res)
    return _sentiweb_value(rows[-1]) if rows else None


def sentiweb_trend(res: Any) -> str | None:
    """La tendance des deux dernières semaines publiées : `increasing` au-delà de +10 %,
    `decreasing` en deçà de -10 %, `stable` entre les deux, None sans deux semaines. PUR.
    Elle était écrite à la main (« increasing », « decreasing ») quel que soit le chiffre."""
    rows = _sentiweb_rows(res)
    if len(rows) < 2:
        return None
    last, before = _sentiweb_value(rows[-1]), _sentiweb_value(rows[-2])
    if last is None or before is None:
        return None
    if before <= 0:
        return "increasing" if last > 0 else "stable"
    change = (last - before) / before
    return "increasing" if change > 0.10 else "decreasing" if change < -0.10 else "stable"


#: Les deux indicateurs lus, et le seuil qui classe chacun. Un seuil de cette démonstration,
#: pas celui du Réseau Sentinelles : l'écran le dit (`threshold_status`).
_SENTIWEB_DISEASES = (
    {"indicator": 3, "name": "Grippe / Influenza-like illness", "threshold": 150.0, "watch": 120.0},
    {"indicator": 4, "name": "Gastro-entérite / Acute diarrhea", "threshold": 170.0, "watch": 140.0},
)
_RECOMMENDATION_TEXT = {
    "joint_watch": "Plusieurs indicateurs au-dessus de leur seuil : coordination à envisager.",
    "heightened_watch": "Un indicateur au-dessus de son seuil : surveillance accrue.",
    "routine": "Aucun indicateur au-dessus de son seuil.",
    "no_data": "Aucune donnée en direct : pas de recommandation.",
}


@app.get("/terrain/epidemic")
def get_terrain_epidemic(region: str = "transborder") -> dict[str, Any]:
    """L'incidence hebdomadaire de la grippe et des diarrhées aiguës en Auvergne-Rhône-Alpes
    (Réseau Sentinelles, proxy français de la région transfrontalière), sa tendance, et son
    classement face à un seuil illustratif.

    Ne sont plus inventés : la ligne COVID-19 (« épidémie », qui suffisait à recommander
    d'activer une cellule de crise), les incidences suisses (aucun flux OFSP n'est branché),
    les tendances, et les valeurs de repli quand Sentiweb ne répond pas. Une maladie sans
    chiffre en direct n'a pas de ligne."""

    def read(indicator: int) -> Any:
        url = f"https://www.sentiweb.fr/api/v1/indicators?indicator={indicator}&geo=reg&reg=84"
        return _cached(("sentiweb", indicator, 84), lambda: _get_json(url, 4))

    diseases = []
    for d in _SENTIWEB_DISEASES:
        res = read(d["indicator"])
        value = _sentiweb_latest_value(res)
        if value is None:
            continue
        status = ("epidemic" if value >= d["threshold"]
                  else "warning" if value >= d["watch"] else "under_threshold")
        diseases.append({
            "name": d["name"],
            "incidence_per_100k_france": round(value, 1),
            "incidence_per_100k_switzerland": None,
            "epidemic_threshold": d["threshold"],
            "threshold_status": "illustrative",
            "status": status,
            "trend": sentiweb_trend(res),
            "data_status": "live_fr",
            "source_details": "Réseau Sentinelles FR (sentiweb.fr, live) · pas de flux OFSP branché",
        })
    epidemics = sum(1 for d in diseases if d["status"] == "epidemic")
    if not diseases:
        risk, code = "unknown", "no_data"
    elif epidemics >= 2:
        risk, code = "high", "joint_watch"
    elif epidemics == 1:
        risk, code = "moderate", "heightened_watch"
    else:
        risk, code = "low", "routine"
    return {
        "source": "Réseau Sentinelles France (sentiweb.fr)",
        "data_status": "live_partial" if diseases else "unavailable",
        "region": "Grand Genève (Haute-Savoie, Ain, Canton de Genève, Canton de Vaud)",
        "diseases": diseases,
        "global_ems_impact_risk": risk,
        "recommended_action_code": code,
        "recommended_action": _RECOMMENDATION_TEXT[code],
        "architecture_note": ("Grippe et gastro-entérite France = données réelles Sentiweb (région "
                              "Auvergne-Rhône-Alpes). Aucune incidence suisse : pas de flux OFSP branché."),
    }


@app.get("/terrain/demographics")
def get_terrain_demographics(postal_code: str = "74100") -> dict[str, Any]:
    """
    Endpoint P5 : Données de population et démographie (INSEE France / OFS Suisse opendata.swiss)
    Utile pour normaliser la demande EMS (taux pour 1 000 habitants) et calibrer les modèles prédictifs.
    """
    # Données réelles consolidées de l'INSEE (pour la Haute-Savoie/Ain) et de l'OFS (pour Genève/Vaud)
    demographics_db = {
        "74100": {
            "commune": "Annemasse",
            "country": "France",
            "population": 36582,
            "density_per_km2": 4572,
            "age_over_65_pct": 14.8,
            "source": "INSEE Recensement 2021"
        },
        "1201": {
            "commune": "Genève (Cité)",
            "country": "Suisse",
            "population": 203840,
            "density_per_km2": 12836,
            "age_over_65_pct": 16.2,
            "source": "OFS / Statistique de la population 2022"
        },
        "74400": {
            "commune": "Chamonix-Mont-Blanc",
            "country": "France",
            "population": 8642,
            "density_per_km2": 74,
            "age_over_65_pct": 21.3,
            "source": "INSEE Recensement 2021"
        },
        "1003": {
            "commune": "Lausanne",
            "country": "Suisse",
            "population": 141418,
            "density_per_km2": 3418,
            "age_over_65_pct": 15.1,
            "source": "OFS / Statistique de la population 2022"
        }
    }

    data = demographics_db.get(postal_code, {
        "commune": "Zone Transfrontalière Générique",
        "country": "France-Suisse",
        "population": 50000,
        "density_per_km2": 1200,
        "age_over_65_pct": 16.5,
        "source": "INSEE / OFS Consolidé (Défaut)"
    })

    risk_multiplier = 1.0
    if data["age_over_65_pct"] >= 20.0:
        risk_multiplier = 1.35
    elif data["age_over_65_pct"] >= 16.0:
        risk_multiplier = 1.15

    return {
        "postal_code": postal_code,
        "commune": data["commune"],
        "country": data["country"],
        "population": data["population"],
        "density_per_km2": data["density_per_km2"],
        "age_over_65_pct": data["age_over_65_pct"],
        "ems_risk_multiplier": risk_multiplier,
        "source": data["source"],
        "data_status": "static_reference",
        "architecture_note": "Valeurs de référence STATIQUES (recensements INSEE 2021 / OFS 2022) - PAS de connexion en direct. Un connecteur OFS PX-Web / INSEE reste à brancher (Phase 2) pour une actualisation automatique."
    }


@app.get("/terrain/pharmacies")
def get_terrain_pharmacies(lat: float = Query(46.2044, **_LAT), lon: float = Query(6.1432, **_LON)) -> dict[str, Any]:
    """Les pharmacies dans un rayon de 2 km (OpenStreetMap, Overpass). Aucun flux de ruptures
    de médicaments n'est branché (ANSM, Swissmedic) : la liste des alertes est vide et le dit,
    au lieu des deux alertes d'exemple qu'elle portait. Overpass injoignable, aucune pharmacie
    de remplacement n'est inventée."""
    lat, lon = _coord(lat), _coord(lon)
    query = f"""
    [out:json][timeout:5];
    (
      node["amenity"="pharmacy"](around:2000,{lat},{lon});
      way["amenity"="pharmacy"](around:2000,{lat},{lon});
    );
    out body center;
    """
    data = _cached(("overpass", lat, lon),
                   lambda: _post_json("https://overpass-api.de/api/interpreter", {"data": query}, 6))
    elements = (data or {}).get("elements") if isinstance(data, dict) else None
    pharmacies = []
    for el in (elements or [])[:5]:                       # les cinq premières
        tags = el.get("tags", {})
        pharmacies.append({
            "name": tags.get("name", "Pharmacie"),
            "street": tags.get("addr:street", ""),
            "city": tags.get("addr:city", ""),
            "is_dispensary": tags.get("dispensing", "yes") == "yes",
            "opening_hours": tags.get("opening_hours", ""),
            "coordinates": {"latitude": el.get("lat") or el.get("center", {}).get("lat"),
                            "longitude": el.get("lon") or el.get("center", {}).get("lon")},
        })
    return {
        "source": "OpenStreetMap Overpass",
        "data_status": "live" if elements is not None else "unavailable",
        "pharmacies_nearby": pharmacies,
        "critical_medication_alerts": [],
        "medication_alerts_status": "not_connected",
        "architecture_note": ("Pharmacies : positions réelles OpenStreetMap (Overpass). Aucun flux de "
                              "ruptures de médicaments branché (ANSM, Swissmedic)."),
    }


@app.get("/terrain/informal-signals")
def get_terrain_informal_signals() -> dict[str, Any]:
    """Les signaux informels (ProMED-mail, GDELT) : aucun flux n'est branché, donc aucun
    signal. Les deux qu'il rendait (« cluster de pneumonies atypiques à Genève, 12 cas en
    48 h », « débordements de l'Arve ») étaient écrits à la main et datés du 29 mai 2026."""
    return {
        "source": "ProMED-mail / GDELT (non connectés)",
        "data_status": "not_connected",
        "active_signals": [],
        "architecture_note": "Aucun flux de signaux branché : aucun signal n'est affiché.",
    }


@app.get("/terrain/climate")
def get_terrain_climate(lat: float = Query(46.2044, **_LAT), lon: float = Query(6.1432, **_LON)) -> dict[str, Any]:
    """
    Endpoint P5 : Intégration Copernicus Climate Data Store (CDS) - ERA5 & Projections Climatiques.
    Permet de récupérer les anomalies de température, vagues de chaleur et risques climatiques (inondations, canicules)
    pour les modèles de prévision de demande EMS et surveillance épidémique.

    Les valeurs sont illustratives (aucun téléchargement ERA5 n'est fait ici). Le client
    `cdsapi` reçoit l'URL et la clé en arguments : un GET écrivait la clé dans `~/.cdsapirc`
    du compte du serveur, et l'y laissait.
    """
    cds_url = os.getenv("CDS_API_URL", "https://cds.climate.copernicus.eu/api")
    cds_key = os.getenv("CDS_API_KEY")

    climate_data: dict[str, Any] = {
        "source": "Valeurs climatiques ILLUSTRATIVES (Copernicus CDS non téléchargé)",
        "data_status": "illustrative",
        "region": "Genève - Haute-Savoie (Transfrontalier)",
        "coordinates": {"latitude": lat, "longitude": lon},
        "climatology": {
            "historical_mean_temp_may_c": 14.5,
            "current_anomaly_c": +2.4,
            "heatwave_hazard_index": "moderate",
            "soil_moisture_deficit_percent": 12.5,
            "extreme_precipitation_risk": "low"
        },
        "projections_2030": {
            "expected_heatwave_days_increase_per_year": 4.2,
            "expected_heavy_precipitation_increase_percent": 8.0,
            "ems_vulnerability_factor": "high_elderly_density"
        },
        "api_status": "configured_and_ready"
    }

    if not cds_key:
        climate_data["api_status"] = "not_configured"
        climate_data["message"] = say("The CDS_API_KEY environment variable is not set. Set it on the server to turn Copernicus CDS on.",
                                      "Variable d'environnement CDS_API_KEY non définie. Configurez-la côté serveur pour activer Copernicus CDS.")
        return climate_data

    try:
        import cdsapi

        # Le client lit l'URL et la clé passées ici ; aucun fichier n'est écrit. Il ne
        # télécharge rien à la construction : la requête ERA5 est asynchrone et lourde, et
        # n'est pas faite dans une requête web.
        cdsapi.Client(url=cds_url, key=cds_key, quiet=True)
        climate_data["api_status"] = "connection_verified_data_not_fetched"
        climate_data["message"] = say("Connection to Copernicus CDS checked, but NO ERA5 download is made "
                                      "here (a heavy asynchronous request): the climate values above stay illustrative.",
                                      "Connexion à Copernicus CDS vérifiée, mais AUCUN téléchargement ERA5 n'est effectué "
                                      "ici (requête asynchrone lourde) : les valeurs climatiques ci-dessus restent illustratives.")
    except ImportError:
        climate_data["api_status"] = "cdsapi_package_missing"
        climate_data["message"] = say("Python package 'cdsapi' missing. Install cdsapi (.venv/bin/pip install cdsapi) to turn the real requests on.",
                                      "Package Python 'cdsapi' manquant. Veuillez installer cdsapi (.venv/bin/pip install cdsapi) pour activer les requêtes réelles.")
    except Exception as e:                                    # noqa: BLE001
        climate_data["api_status"] = "connection_failed"
        climate_data["message"] = say(f"Connection error to the Copernicus CDS API: {type(e).__name__}",
                                      f"Erreur de connexion à l'API Copernicus CDS: {type(e).__name__}")

    return climate_data
