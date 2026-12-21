"""Model datasets: upload, validation, public data connectors, auto-fetch, synthetic data.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import os
import os as _os_mod
import re
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Query
from fastapi import UploadFile, File
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import text

from .additions import OFFICE_MAX_UNZIPPED, check_office_archive
from .core import _msg, app, coded, engine, logger, require_api_key, say
from .variables import _norm_col

# HORS de l'arbre git. Le défaut était /opt/literev-api/uploads_datasets, c'est-à-dire
# DANS le répertoire de déploiement, et deploy.sh y fait `git clean -fd` : chaque fusion
# sur main effaçait tous les CSV de données et tous les modèles entraînés, pendant que
# les lignes `scenario_model_dataset` et `scenario_model_run` survivaient avec leurs
# chemins, si bien que /model/run continuait de répondre « prêt » et « utilisable ».
MODEL_DATA_DIR = Path(_os_mod.environ.get("MODEL_DATA_DIR", "/var/lib/literev/model_data"))


# `scenario_model_dataset` naît au démarrage : schema_boot._ensure_model_dataset_table.


def _get_model_spec(scenario_id: str) -> dict | None:
    """Retourne le model_spec stocké (ou None) pour un scénario."""
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT variables_json FROM scenario_settings WHERE scenario_id = :sid"
        ), {"sid": scenario_id}).mappings().first()
    if not (row and row["variables_json"]):
        return None
    return dict(row["variables_json"]).get("model_spec")


def _validate_dataset_against_template(file_columns: list, data_template: dict,
                                       file_dtype_kinds: dict | None = None,
                                       n_rows: int | None = None) -> dict:
    """
    Compare les colonnes d'un fichier au data_template (pur, testable).
    Le matching est insensible à la casse/aux espaces ; on signale les colonnes
    cible/explicatives présentes, manquantes (user vs public_api), en trop, et
    les incompatibilités de type. Conclut sur la possibilité d'entraîner.
    """
    file_dtype_kinds = file_dtype_kinds or {}
    cols = list(file_columns or [])
    norm_to_file: dict[str, Any] = {}
    for c in cols:
        norm_to_file.setdefault(_norm_col(c), c)

    template_cols = data_template.get("columns") or []
    target_col = data_template.get("target_column")

    present_required, missing_required, present_optional = [], [], []
    missing_user, missing_public, missing_seir, matched_features = [], [], [], []
    renamed, dtype_warnings = [], []
    target_present = False
    n_features = n_features_present = 0

    def file_has(canonical):
        f = norm_to_file.get(_norm_col(canonical))
        if f is not None and f != canonical:
            renamed.append({"expected": canonical, "found": f})
        return f

    for col in template_cols:
        name, role = col.get("name"), col.get("role")
        required, source = col.get("required", False), col.get("source", "user")
        if role == "feature":
            n_features += 1
        found = file_has(name)
        if found is not None:
            if role == "outcome":
                target_present = True
            elif role == "feature":
                # UNIQUEMENT les vraies variables explicatives. En comptant ici toute
                # colonne non-outcome, la colonne de DATES était comptée comme une
                # variable explicative : n_features_present dépassait n_features_total
                # (ratio impossible affiché à l'utilisateur) et, plus grave, un fichier
                # ne contenant QUE la date et la cible - zéro variable explicative -
                # satisfaisait `n_features_present >= 1` et se voyait déclarer
                # « prêt à entraîner ».
                n_features_present += 1
                matched_features.append(name)
            (present_required if required else present_optional).append(name)
            kind, exp = file_dtype_kinds.get(_norm_col(found)), col.get("dtype")
            if exp in ("float", "int") and kind == "other":
                dtype_warnings.append({"column": name, "expected": exp, "found_kind": kind})
        else:
            if required:
                missing_required.append(name)
            if source == "public_api":
                missing_public.append(name)
            elif source == "seir":
                missing_seir.append(name)  # dérivée du sous-modèle SEIR → auto-remplie
            elif role != "outcome":
                missing_user.append(name)

    template_norms = {_norm_col(c.get("name")) for c in template_cols}
    extra_columns = [c for c in cols if _norm_col(c) not in template_norms]

    reasons = []
    if not target_present:
        reasons.append(f"Colonne cible '{target_col}' absente (obligatoire pour entraîner).")
    if n_features_present == 0:
        reasons.append("Aucune variable explicative présente dans le fichier.")
    # Assez de lignes ? L'entraînement exige un plancher (model_trainer: min 20).
    # Sans ce contrôle, un fichier de 5 lignes renvoyait « training_started: true »
    # puis échouait silencieusement en arrière-plan.
    _MIN_TRAIN_ROWS = 20
    if n_rows is not None and n_rows < _MIN_TRAIN_ROWS:
        reasons.append(f"Trop peu de lignes ({n_rows}) : minimum {_MIN_TRAIN_ROWS} pour entraîner.")
    # Colonnes numériques contenant des valeurs non numériques : bloquant (sinon
    # l'imputation/mise à l'échelle plante à l'entraînement en arrière-plan).
    if dtype_warnings:
        _bad = ", ".join(str(w.get("column")) for w in dtype_warnings)
        reasons.append(f"Colonne(s) numérique(s) avec des valeurs non numériques : {_bad}. Corrigez ou retirez ces valeurs.")
    can_train = (
        target_present and n_features_present >= 1
        and (n_rows is None or n_rows >= _MIN_TRAIN_ROWS)
        and not dtype_warnings
    )

    return {
        "target_column": target_col,
        "target_present": target_present,
        "n_features_total": n_features,
        "n_features_present": n_features_present,
        "matched_features": matched_features,
        "present_required": present_required,
        "missing_required": missing_required,
        "present_optional": present_optional,
        "missing_user": missing_user,
        "missing_public": missing_public,
        "missing_seir": missing_seir,
        "extra_columns": extra_columns,
        "renamed": renamed,
        "dtype_warnings": dtype_warnings,
        "readiness": {
            "can_train": can_train,
            "reasons": reasons,
            "auto_fetchable": missing_public + missing_seir,
        },
    }


def _dataframe_dtype_kinds(df) -> dict:
    """{col_normalisé: 'numeric'|'datetime'|'bool'|'other'} depuis un DataFrame pandas."""
    import pandas as pd
    kinds = {}
    for c in df.columns:
        s = df[c]
        if pd.api.types.is_bool_dtype(s):
            k = "bool"
        elif pd.api.types.is_numeric_dtype(s):
            k = "numeric"
        elif pd.api.types.is_datetime64_any_dtype(s):
            k = "datetime"
        else:
            k = "other"
        kinds[_norm_col(c)] = k
    return kinds


def _maybe_autotrain(scenario_id: str, report: dict) -> bool:
    """Démarre l'entraînement si les données branchées suffisent (can_train) et
    qu'aucun entraînement n'est déjà en cours. Renvoie True si lancé."""
    from .model_training import start_training  # lazy: model_training is loaded after this module

    if not ((report or {}).get("readiness") or {}).get("can_train"):
        return False
    if not start_training(scenario_id, 25):
        return False   # un entraînement est déjà en cours pour ce scénario (TOCTOU fermé)
    logger.info(f"Auto-entraînement déclenché pour {scenario_id} (données suffisantes).")
    return True


# ─── PHASE 2 : Connecteurs de données publiques (auto-remplissage des variables) ─
# Chaque connecteur récupère une source publique RÉELLE et lisible par machine et
# renvoie une série temporelle quotidienne « tidy » joignable au dataset du modèle
# sur la clé date - au lieu d'un upload CSV manuel. La liste ici ; la récupération et
# l'assemblage du dataset passent par `POST /scenarios/{id}/model/data/auto-fetch`.
@app.get("/model/connectors")
def list_data_connectors(_: None = Depends(require_api_key)) -> dict[str, Any]:
    """Liste les connecteurs de données publiques disponibles (métadonnées : source,
    licence, granularité, variables fournies). Sert à mapper les colonnes `public_api`
    du data_template vers une source récupérable automatiquement."""
    import data_connectors
    return {"connectors": data_connectors.list_connectors()}


def _agg_for_column(col: str) -> str:
    """Fonction d'agrégation au ré-échantillonnage, déduite du nom de colonne :
    précipitations → somme, charge virale (eaux usées) → dernière valeur du bucket,
    tout le reste (température, humidité, qualité de l'air, incidence) → moyenne."""
    c = (col or "").lower()
    if "precip" in c or "rain" in c or "rainfall" in c:
        return "sum"
    if "load" in c or "wastewater" in c or c.endswith("_ww") or "viral" in c:
        return "last"
    return "mean"


def _assemble_connector_frames(frames: dict, mappings: list[dict], freq: str,
                               datetime_col: str | None):
    """PUR : resample chaque série de connecteur à `freq` (moyenne), joint sur la clé
    'date' et renomme chaque `connector_variable` vers sa `template_column`. Renvoie
    (DataFrame assemblé | None, colonnes remplies). Aligne les fréquences hétérogènes
    (météo quotidienne, eaux usées / Sentinella hebdomadaires) sur une grille commune."""
    import pandas as pd
    resampled: dict[str, Any] = {}
    for cid, df in (frames or {}).items():
        try:
            if "date" not in getattr(df, "columns", []):
                continue
            d = df.copy()
            d["date"] = pd.to_datetime(d["date"], errors="coerce")
            d = d.dropna(subset=["date"])
            if d.empty:
                continue
            d = d.set_index("date")
            for _c in list(d.columns):
                d[_c] = pd.to_numeric(d[_c], errors="coerce")
            d = d.resample(freq).agg({_c: _agg_for_column(_c) for _c in d.columns}).reset_index()
            d["date"] = d["date"].dt.strftime("%Y-%m-%d")
            resampled[cid] = d
        except Exception:
            continue
    assembled = None
    filled: list[str] = []
    for m in mappings:
        d = resampled.get(m["connector_id"])
        var = m["connector_variable"]
        if d is None or var not in d.columns:
            continue
        part = d[["date", var]].rename(columns={var: m["template_column"]})
        part = part.dropna(subset=[m["template_column"]]).drop_duplicates(subset=["date"])
        assembled = part if assembled is None else assembled.merge(part, on="date", how="outer")
        filled.append(m["template_column"])
    if assembled is None or assembled.empty:
        return None, []
    if datetime_col and datetime_col not in assembled.columns:
        assembled = assembled.rename(columns={"date": datetime_col})
    assembled = assembled.sort_values(assembled.columns[0]).reset_index(drop=True)
    return assembled, filled


#: Les lignes d'un jeu de données au plus. Le fichier n'est lu que jusqu'à une de plus : le
#: refus ne demande pas de tenir en mémoire tout ce qui dépasse.
_MAX_DATASET_ROWS = 500_000


@app.post("/scenarios/{scenario_id}/model/data")
async def upload_model_dataset(
    scenario_id: str,
    file: UploadFile = File(...),
    auto_train: bool = True,
    lang: str | None = Query(None),
    _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """
    Branche un jeu de données (CSV/XLSX) sur le model_spec d'un scénario.
    Valide les en-têtes contre le data_template, stocke le dataset (actif), et
    renvoie un rapport de validation + l'état de préparation à l'entraînement.
    Si les données suffisent (can_train) et auto_train, l'entraînement démarre
    automatiquement (upload -> entraînement -> modèle en ligne, sans étape manuelle).
    """
    # Le fichier est lu ici ; sa lecture par pandas, sa validation, son écriture sur disque et
    # en base bloquent (jusqu'à 25 Mo, 500 000 lignes) : elles vont dans le pool de threads,
    # jamais sur la boucle, qui sert pendant ce temps toutes les autres requêtes.
    spec = await run_in_threadpool(_get_model_spec, scenario_id)
    # Les messages d'erreur dans la langue de l'interface, qui les affiche tels quels :
    # l'interface anglaise lisait du français (audit A6-26).
    if not spec:
        raise HTTPException(status_code=400, detail=_msg(
            lang, "Aucune spécification de modèle. Générez puis validez les Variables & Modèle d'abord.",
            "No model specification. Generate then validate the Variables & Model first."))
    data_template = spec.get("data_template") or {}
    if not data_template.get("columns"):
        raise HTTPException(status_code=400, detail=_msg(
            lang, "data_template absent du model_spec. Relancez la génération des variables.",
            "The model specification has no data template. Run the variables generation again."))

    filename = file.filename or ""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ("csv", "xlsx", "xls"):
        raise HTTPException(status_code=400, detail=_msg(
            lang, "Seuls les fichiers CSV et Excel (.xlsx, .xls) sont acceptés.",
            "Only CSV and Excel files (.xlsx, .xls) are accepted."))

    # Plafond d'octets AVANT de tout charger en mémoire : lit au plus MAX+1 octets
    # (borne la RAM face à un upload démesuré / malveillant). 25 Mo couvrent largement
    # un CSV/XLSX de 500 000 lignes, qui est de toute façon rejeté plus bas.
    _MAX_UPLOAD_BYTES = 25 * 1024 * 1024
    content = await file.read(_MAX_UPLOAD_BYTES + 1)
    if len(content) > _MAX_UPLOAD_BYTES:
        _mb = _MAX_UPLOAD_BYTES // (1024 * 1024)
        raise HTTPException(status_code=413, detail=_msg(
            lang, f"Fichier trop volumineux (> {_mb} Mo).", f"File too large (> {_mb} MB)."))
    return await run_in_threadpool(_store_model_dataset, scenario_id, filename, ext, content, spec,
                                   auto_train, lang)


def _store_model_dataset(scenario_id: str, filename: str, ext: str, content: bytes, spec: dict[str, Any],
                         auto_train: bool, lang: str | None) -> dict[str, Any]:
    """The uploaded dataset read, checked against the data template, stored and made active
    (`upload_model_dataset`, which runs this in the thread pool)."""
    import io
    import pandas as pd
    from datetime import datetime, timezone

    data_template = spec.get("data_template") or {}
    try:
        if ext == "xlsx":
            # Un classeur bâti pour se décompresser en gigaoctets est refusé avant d'être lu.
            check_office_archive(content, ValueError(_msg(
                lang, "ce n'est pas un classeur .xlsx lisible, ou il dépasse "
                      f"{OFFICE_MAX_UNZIPPED // 1_000_000} Mo une fois décompressé",
                "this is not a readable .xlsx workbook, or it is larger than "
                f"{OFFICE_MAX_UNZIPPED // 1_000_000} MB once unzipped")))
        if ext in ("xlsx", "xls"):
            df = pd.read_excel(io.BytesIO(content), nrows=_MAX_DATASET_ROWS + 1)
        else:
            # The blank template's description block (lines starting with #) may still head
            # the file: it is read past, never taken for the header.
            df = pd.read_csv(io.BytesIO(without_leading_comments(content)), nrows=_MAX_DATASET_ROWS + 1)
    except Exception as e:
        raise HTTPException(status_code=400, detail=_msg(
            lang, f"Lecture du fichier impossible : {e}", f"The file cannot be read: {e}")) from e

    if len(df) == 0:
        raise HTTPException(status_code=400, detail=_msg(
            lang, "Le fichier ne contient aucune ligne.", "The file has no row."))
    if len(df) > _MAX_DATASET_ROWS:
        raise HTTPException(status_code=400, detail=_msg(
            lang, "Fichier trop volumineux (> 500 000 lignes).", "File too large (> 500,000 rows)."))

    report = _validate_dataset_against_template(list(df.columns), data_template, _dataframe_dtype_kinds(df), n_rows=len(df))

    # Stockage (CSV canonique) + métadonnées ; le précédent dataset devient inactif.
    safe = Path(filename).name or "dataset.csv"
    stored_path = None
    try:
        ddir = MODEL_DATA_DIR / scenario_id / "model"
        ddir.mkdir(parents=True, exist_ok=True)
        stored_path = str(ddir / f"{int(datetime.now(timezone.utc).timestamp())}_{safe}.csv")
        df.to_csv(stored_path, index=False)
    except Exception as e:
        logger.error(f"Stockage dataset {scenario_id}: {e}", exc_info=True)

    # Échec de stockage → NE PAS activer un dataset au chemin NULL (il paraîtrait
    # « prêt » mais tout entraînement/monitoring échouerait faute de fichier).
    if stored_path is None:
        raise HTTPException(status_code=500, detail=_msg(
            lang, "Échec du stockage du dataset (espace disque ?). Réessayez.",
            "The dataset could not be stored (disk space?). Try again."))

    with engine.begin() as conn:
        conn.execute(text(
            "UPDATE scenario_model_dataset SET is_active = FALSE WHERE scenario_id = :sid AND is_active = TRUE"
        ), {"sid": scenario_id})
        new_id = conn.execute(text("""
            INSERT INTO scenario_model_dataset
                (scenario_id, filename, stored_path, n_rows, n_cols, columns_json, validation_json, is_active, is_synthetic)
            VALUES (:sid, :fn, :sp, :nr, :nc, CAST(:cj AS jsonb), CAST(:vj AS jsonb), TRUE, FALSE)
            RETURNING id
        """), {
            "sid": scenario_id, "fn": filename, "sp": stored_path,
            "nr": int(len(df)), "nc": int(len(df.columns)),
            "cj": json.dumps([str(c) for c in df.columns]),
            "vj": json.dumps(report),
        }).scalar()

    return {
        "status": "stored",
        "dataset_id": new_id,
        "scenario_id": scenario_id,
        "filename": filename,
        "n_rows": int(len(df)),
        "n_cols": int(len(df.columns)),
        "stored": stored_path is not None,
        "validation": report,
        "training_started": _maybe_autotrain(scenario_id, report) if auto_train else False,
    }


class AutoFetchMapping(BaseModel):
    template_column: str            # colonne du data_template à remplir
    connector_id: str               # ex. open-meteo-weather, eawag-wastewater
    connector_variable: str         # variable fournie par le connecteur (ex. temp_mean)


#: Les grilles de dates que l'assemblage des connecteurs sait produire.
AUTO_FETCH_FREQUENCIES = ("D", "W", "MS")
AUTO_FETCH_FREQUENCY_PATTERN = "^(" + "|".join(AUTO_FETCH_FREQUENCIES) + ")$"


class AutoFetchIn(BaseModel):
    region: str | None = None       # alias Romandie OU lat+lon
    lat: float | None = None
    lon: float | None = None
    start_date: str = Field(..., min_length=8)
    end_date: str = Field(..., min_length=8)
    # W (hebdo, défaut épidémio) | D | MS. Une autre valeur faisait échouer chaque
    # rééchantillonnage en silence, et la réponse disait « aucune donnée » avec des
    # `fetch_errors` vides (audit A6-25) : elle est refusée ici, nommée.
    frequency: str = Field(default="W", pattern=AUTO_FETCH_FREQUENCY_PATTERN)
    # Pas de min_length : un scénario dont TOUTES les colonnes dérivent du sous-modèle
    # SEIR (source="seir") n'a aucun mapping à fournir - le code ci-dessous les ajoute
    # automatiquement. Exiger au moins un mapping rejetait à la porte le cas que la
    # fonction est précisément écrite pour traiter.
    mappings: list[AutoFetchMapping] = Field(default_factory=list)
    auto_train: bool = False


@app.post("/scenarios/{scenario_id}/model/data/auto-fetch")
def auto_fetch_model_dataset(
    scenario_id: str, payload: AutoFetchIn, _: None = Depends(require_api_key),
) -> dict[str, Any]:
    """Phase 2 - assemble le dataset du modèle depuis des connecteurs de données
    PUBLIQUES au lieu d'un upload. Chaque mapping relie une colonne du data_template
    à (connecteur, variable) ; on récupère chaque connecteur, on aligne sur une grille
    de dates commune (frequency) et on joint, on stocke le dataset actif, puis on
    renvoie la couverture (colonnes remplies vs encore requises) + un aperçu."""
    from .seir import _scenario_seed  # lazy: seir is loaded after this module
    import pandas as pd
    from datetime import datetime, timezone
    import data_connectors

    spec = _get_model_spec(scenario_id)
    if not spec:
        raise HTTPException(status_code=400,
                            detail=say("No model specification. Generate then validate the "
                                       "Variables & Model first.",
                                       "Aucune spécification de modèle. Générez puis validez les "
                                       "Variables & Modèle d'abord."))
    data_template = spec.get("data_template") or {}
    if not data_template.get("columns"):
        raise HTTPException(status_code=400, detail=coded("no_data_template", "data_template absent du model_spec. Relancez la génération des variables."))

    base_params = {"start_date": payload.start_date, "end_date": payload.end_date}
    if payload.region:
        base_params["region"] = payload.region
    if payload.lat is not None:
        base_params["lat"] = payload.lat
    if payload.lon is not None:
        base_params["lon"] = payload.lon

    # Mappings = ceux fournis par l'utilisateur + AUTO pour les colonnes dérivées du
    # sous-modèle SEIR (source="seir") : ces features sont remplies par le connecteur
    # SEIR sans que l'utilisateur ait à les mapper à la main.
    mapping_dicts = [m.model_dump() for m in payload.mappings]
    _mapped_cols = {m["template_column"] for m in mapping_dicts}
    for _c in (data_template.get("columns") or []):
        if _c.get("source") == "seir" and _c.get("seir_column") and _c["name"] not in _mapped_cols:
            mapping_dicts.append({
                "template_column": _c["name"],
                "connector_id": data_connectors.SEIR_CONNECTOR_ID,
                "connector_variable": _c["seir_column"],
            })
    if not mapping_dicts:
        raise HTTPException(status_code=422, detail=say(
            "Nothing to fetch: no mapping was given and the data template has no column "
            "derived from the SEIR sub-model.",
            "Rien à récupérer : aucun mapping fourni et aucune colonne dérivée du "
            "sous-modèle SEIR dans le data_template."))

    frames: dict[str, Any] = {}
    fetch_errors: dict[str, str] = {}
    for cid in {m["connector_id"] for m in mapping_dicts}:
        if cid not in data_connectors.CONNECTORS:
            fetch_errors[cid] = "connecteur inconnu"
            continue
        _cparams = dict(base_params)
        if cid == data_connectors.SEIR_CONNECTOR_ID:
            # Le connecteur SEIR n'est PAS géographique : on lui injecte les paramètres
            # épidémiologiques EXTRAITS du corpus (bloc model_spec) du scénario courant,
            # afin que la série d'incidence/prévalence qui alimente le modèle soit
            # paramétrée par la littérature de CE scénario. Population d'exposition + cas
            # initiaux DÉRIVÉS de la géographie du corpus (au lieu d'un 1e6 fixe).
            _cparams["epidemic_parameters"] = spec.get("epidemic_parameters") or {}
            _seir_pop, _seir_i0, _ = _scenario_seed(scenario_id)
            _cparams["population"] = _seir_pop
            _cparams["initial_infected"] = _seir_i0
        try:
            rows = data_connectors.fetch_series(cid, _cparams)
        except Exception as _e:
            fetch_errors[cid] = str(_e)
            continue
        if not rows:
            fetch_errors[cid] = "aucune donnée renvoyée pour cette zone/période"
            continue
        frames[cid] = pd.DataFrame(rows)

    _dt_col = next((c["name"] for c in data_template.get("columns", []) if c.get("dtype") == "datetime"), None)
    freq = (payload.frequency or "W").strip() or "W"
    assembled, filled = _assemble_connector_frames(
        frames, mapping_dicts, freq, _dt_col)
    if assembled is None or assembled.empty:
        raise HTTPException(status_code=422, detail={
            "message": say("No data could be assembled from the connectors (check the mappings "
                           "and the window).",
                           "Aucune donnée assemblée depuis les connecteurs (mappings/fenêtre à vérifier)."),
            "fetch_errors": fetch_errors,
        })

    # Colonnes DEMANDÉES mais absentes du résultat. `_assemble_connector_frames` saute
    # silencieusement un mapping dont la variable manque, si bien que la réponse
    # annonçait « stored » sans dire qu'une colonne - typiquement la colonne dérivée du
    # SEIR - n'avait pas été remplie ; le rapport de validation la rangeait alors dans
    # `missing_seir`, dont le sens est « sera auto-remplie », c'est-à-dire l'inverse de
    # ce qui venait de se produire. On nomme ici ce qui a été écarté ET pourquoi.
    _filled = set(filled)
    dropped_columns = [
        {"template_column": m["template_column"], "connector_id": m["connector_id"],
         "connector_variable": m["connector_variable"],
         "reason": fetch_errors.get(m["connector_id"])
                   or "variable absente des données renvoyées par le connecteur"}
        for m in mapping_dicts if m["template_column"] not in _filled
    ]

    # ── FUSION avec le dataset actif, au lieu de le REMPLACER ────────────────────
    # Un connecteur ne peut PAS fournir la variable à prédire : elle vient des données
    # propres de l'utilisateur (passages aux urgences, appels…). Or l'auto-récupération
    # désactivait le dataset uploadé et activait celui, purement covariables, qu'elle
    # venait d'assembler : le scénario perdait sa colonne d'outcome, et le rapport de
    # validation - calculé sur les seules colonnes assemblées - annonçait pourtant
    # `still_needed_user_columns: []`, c'est-à-dire « rien ne manque ». Silencieux et faux.
    # On fusionne donc sur la colonne de dates ; les colonnes effectivement récupérées
    # écrasent leurs homonymes (l'utilisateur vient de les demander), toutes les autres
    # colonnes du dataset précédent sont CONSERVÉES.
    merged_from, preserved_cols = None, []
    # La clé de la fusion : la colonne de dates du data_template, sinon `date`, celle que
    # l'assemblage des connecteurs écrit toujours. Sans colonne de dates au template, la
    # fusion était sautée et le dataset de l'utilisateur, outcome compris, remplacé par
    # les seules covariables (audit A6-25).
    if not (_dt_col and _dt_col in assembled.columns) and "date" in assembled.columns:
        _dt_col = "date"
    if _dt_col and _dt_col in assembled.columns:
        try:
            with engine.begin() as _c:
                _prev = _c.execute(text(
                    "SELECT id, stored_path FROM scenario_model_dataset "
                    "WHERE scenario_id = :sid AND is_active = TRUE LIMIT 1"),
                    {"sid": scenario_id}).mappings().first()
            if _prev and _prev["stored_path"] and os.path.exists(_prev["stored_path"]):
                _pdf = pd.read_csv(_prev["stored_path"])
                # La colonne de dates du dataset précédent, au nom près (« Date », « date ») :
                # le même repli que l'appariement des en-têtes au data_template.
                _pcol = next((c for c in _pdf.columns if _norm_col(c) == _norm_col(_dt_col)), None)
                if _pcol is not None and _pcol != _dt_col:
                    _pdf = _pdf.rename(columns={_pcol: _dt_col})
                if _dt_col in _pdf.columns and not _pdf.empty:
                    _keep = [c for c in _pdf.columns
                             if c == _dt_col or c not in assembled.columns]
                    if len(_keep) > 1:            # au moins une colonne à préserver
                        _pdf = _pdf[_keep].copy()
                        # Clés de jointure comparables des deux côtés (dates ISO).
                        _pdf[_dt_col] = pd.to_datetime(_pdf[_dt_col], errors="coerce")
                        _adf = assembled.copy()
                        _adf[_dt_col] = pd.to_datetime(_adf[_dt_col], errors="coerce")
                        _pdf = _pdf.dropna(subset=[_dt_col])
                        _merged = _adf.merge(_pdf, on=_dt_col, how="outer").sort_values(_dt_col)
                        _merged[_dt_col] = _merged[_dt_col].dt.strftime("%Y-%m-%d")
                        assembled = _merged.reset_index(drop=True)
                        merged_from = int(_prev["id"])
                        preserved_cols = [c for c in _keep if c != _dt_col]
        except Exception as _e:                   # la fusion ne doit jamais casser le fetch
            logger.warning(f"auto-fetch {scenario_id}: fusion avec le dataset actif ignorée: {_e}")

    report = _validate_dataset_against_template(
        list(assembled.columns), data_template, _dataframe_dtype_kinds(assembled), n_rows=len(assembled))

    stored_path = None
    try:
        ddir = MODEL_DATA_DIR / scenario_id / "model"
        ddir.mkdir(parents=True, exist_ok=True)
        stored_path = str(ddir / f"{int(datetime.now(timezone.utc).timestamp())}_autofetch.csv")
        assembled.to_csv(stored_path, index=False)
    except Exception as _e:
        logger.error(f"Stockage auto-fetch {scenario_id}: {_e}", exc_info=True)
    if stored_path is None:
        raise HTTPException(status_code=500, detail=coded("dataset_store_failed", "Échec du stockage du dataset auto-récupéré."))

    with engine.begin() as conn:
        conn.execute(text(
            "UPDATE scenario_model_dataset SET is_active = FALSE WHERE scenario_id = :sid AND is_active = TRUE"
        ), {"sid": scenario_id})
        new_id = conn.execute(text("""
            INSERT INTO scenario_model_dataset
                (scenario_id, filename, stored_path, n_rows, n_cols, columns_json, validation_json, is_active, is_synthetic)
            VALUES (:sid, :fn, :sp, :nr, :nc, CAST(:cj AS jsonb), CAST(:vj AS jsonb), TRUE, FALSE)
            RETURNING id
        """), {
            "sid": scenario_id, "fn": "auto_fetch.csv", "sp": stored_path,
            "nr": int(len(assembled)), "nc": int(len(assembled.columns)),
            "cj": json.dumps([str(c) for c in assembled.columns]),
            "vj": json.dumps(report),
        }).scalar()

    return {
        "status": "stored",
        "dataset_id": new_id,
        "scenario_id": scenario_id,
        "source": "auto_fetch",
        "frequency": freq,
        "n_rows": int(len(assembled)),
        "n_cols": int(len(assembled.columns)),
        "filled_columns": filled,
        # Traçabilité de la fusion : quel dataset a été repris et quelles colonnes
        # (dont l'outcome de l'utilisateur) ont été conservées.
        "merged_from_dataset_id": merged_from,
        "preserved_columns": preserved_cols,
        # Colonnes demandées et NON remplies, avec la cause réelle (cf. plus haut).
        "dropped_columns": dropped_columns,
        "still_needed_user_columns": report.get("missing_user", []),
        "fetch_errors": fetch_errors,
        "validation": report,
        "preview": json.loads(assembled.head(8).to_json(orient="records")),
        "training_started": _maybe_autotrain(scenario_id, report) if payload.auto_train else False,
    }


@app.get("/scenarios/{scenario_id}/model/data")
def get_model_dataset(scenario_id: str, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Résumé du dataset actif d'un scénario + état de préparation à l'entraînement.
    Authentifié : le schéma des données uploadées par l'utilisateur ne doit pas être
    lisible publiquement par simple connaissance de l'ID de scénario."""
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT id, filename, n_rows, n_cols, columns_json, validation_json, is_synthetic, created_at
            FROM scenario_model_dataset
            WHERE scenario_id = :sid AND is_active = TRUE
            ORDER BY created_at DESC LIMIT 1
        """), {"sid": scenario_id}).mappings().first()

    if not row:
        return {"status": "empty", "message": say(
            "No dataset connected. Upload a CSV or XLSX that matches the data template.",
            "Aucun jeu de données branché. Uploadez un CSV/XLSX correspondant au data_template.")}

    return {
        "status": "ready",
        "dataset_id": row["id"],
        "filename": row["filename"],
        "n_rows": row["n_rows"],
        "n_cols": row["n_cols"],
        "columns": row["columns_json"],
        "validation": row["validation_json"],
        "is_synthetic": bool(row["is_synthetic"]),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


# ─── The blank data template, to download and fill ──────────────────────────
# The upload wants the spec's `data_template` headers exactly, and nothing could be
# downloaded: the screen listed the columns, and a user retyped them. The template is a file
# with those headers and nothing else to type, and says what each column is: in CSV, a block
# of lines starting with # above the header (the upload reads past it,
# `without_leading_comments`); in Excel, a second sheet. The meaning and the unit come from
# the variables' detail (the outcome's definition and unit, each predictor's definition).

#: The formats of `GET /scenarios/{id}/model/data/template`. Excel needs openpyxl, which
#: requirements.txt installs; without it the route says so (501) and CSV still works.
DATA_TEMPLATE_FORMATS = ("csv", "xlsx")

_TEMPLATE_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "intro": "LiteRev data template: {scenario}. The header line below is what the upload "
                 "expects, exactly: one row per observation, under it.",
        "ignored": "Lines starting with # are read past at upload: keep or delete them.",
        "outcome": "outcome (predicted)", "feature": "predictor", "datetime": "date",
        "required": "required", "optional": "optional",
        "float": "decimal number", "int": "whole number", "bool": "true or false (or 1 / 0)",
        "category": "a label (text)", "datetime_fmt": "date, YYYY-MM-DD",
        "user": "your data", "public_api": "public data, the auto-fetch panel fills it ({provider}): "
                "leave it empty or delete the column",
        "seir": "derived by the epidemic submodel: leave it empty or delete the column",
        "unit": "unit", "data_sheet": "data", "columns_sheet": "columns",
        "h_column": "Column", "h_label": "Variable", "h_role": "Role", "h_required": "Required",
        "h_type": "Type", "h_unit": "Unit", "h_meaning": "Meaning", "h_source": "Source",
        "sheet_note": "Fill the sheet \"{sheet}\": one row per observation under its header, "
                      "which is the one the upload expects exactly.",
    },
    "fr": {
        "intro": "Modèle de données LiteRev : {scenario}. La ligne d'en-tête ci-dessous est celle "
                 "que le dépôt attend, exactement : une ligne par observation, en dessous.",
        "ignored": "Les lignes qui commencent par # sont ignorées au dépôt : gardez-les ou "
                   "supprimez-les.",
        "outcome": "issue (à prédire)", "feature": "variable explicative", "datetime": "date",
        "required": "obligatoire", "optional": "facultative",
        "float": "nombre décimal", "int": "nombre entier", "bool": "vrai ou faux (ou 1 / 0)",
        "category": "une modalité (texte)", "datetime_fmt": "date, AAAA-MM-JJ",
        "user": "vos données", "public_api": "donnée publique, le panneau de récupération la "
                "remplit ({provider}) : laissez-la vide ou supprimez la colonne",
        "seir": "dérivée du sous-modèle épidémique : laissez-la vide ou supprimez la colonne",
        "unit": "unité", "data_sheet": "donnees", "columns_sheet": "colonnes",
        "h_column": "Colonne", "h_label": "Variable", "h_role": "Rôle", "h_required": "Obligatoire",
        "h_type": "Type", "h_unit": "Unité", "h_meaning": "Signification", "h_source": "Source",
        "sheet_note": "Remplissez la feuille « {sheet} » : une ligne par observation sous son "
                      "en-tête, qui est celui que le dépôt attend exactement.",
    },
}


def data_template_columns(data_template: dict, variables: dict | None, lang: str = "en") -> list[dict]:
    """Each column of the template, in its order, with what it is: its exact name, its role,
    whether it is required, its type and the format a cell takes, its unit, its meaning and
    who fills it. The label, meaning and unit come from the variables' detail (`variables`:
    the outcome by its role, a predictor by its machine name). PURE."""
    T = _TEMPLATE_TEXT["fr" if lang == "fr" else "en"]
    variables = variables if isinstance(variables, dict) else {}
    po = variables.get("primary_outcome") if isinstance(variables.get("primary_outcome"), dict) else {}
    pvs = {str(pv.get("machine_name")): pv for pv in (variables.get("predictor_variables") or [])
           if isinstance(pv, dict) and pv.get("machine_name")}
    out = []
    for col in data_template.get("columns") or []:
        if not isinstance(col, dict) or not col.get("name"):
            continue
        name, role, dtype = str(col["name"]), str(col.get("role") or "feature"), str(col.get("dtype") or "float")
        detail = po if role == "outcome" else pvs.get(name, {})
        source = str(col.get("source") or "user")
        meaning = str(detail.get("definition") or "").strip()
        if role == "outcome" and str(po.get("measurement") or "").strip():
            meaning = f"{meaning} {str(po['measurement']).strip()}".strip()
        out.append({
            "name": name,
            "label": str(detail.get("name") or col.get("description") or "").strip(),
            "role": T.get(role, role),
            "required": T["required"] if col.get("required") else T["optional"],
            "type": dtype,
            "format": T["datetime_fmt"] if dtype == "datetime" else T.get(dtype, dtype),
            "unit": str(detail.get("unit") or "").strip(),
            "meaning": meaning,
            "source": T.get(source, T["user"]).format(provider=col.get("public_provider") or "-"),
        })
    return out


def data_template_csv(columns: list[dict], scenario: str, lang: str = "en") -> str:
    """The CSV template: the description block, each line one quoted cell starting with #
    (a spreadsheet keeps it in column A, and never reads it as a formula) and held on one
    line, then the header. PURE."""
    import csv
    import io
    T = _TEMPLATE_TEXT["fr" if lang == "fr" else "en"]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    notes = [T["intro"].format(scenario=scenario), T["ignored"], ""]
    for c in columns:
        parts = [f"{c['role']}, {c['required']}", f"{c['format']}"]
        if c["unit"]:
            parts.append(f"{T['unit']}: {c['unit']}")
        sentences = [f"{c['name']}: " + "; ".join(parts)]
        if c["label"] and c["label"] != c["name"]:
            sentences.append(c["label"])
        if c["meaning"]:
            sentences.append(c["meaning"])
        sentences.append(f"{T['h_source']}: {c['source']}")
        notes.append(" ".join(s if s.endswith((".", "!", "?")) else s + "." for s in sentences))
    for note in notes:
        # One physical line per note: a newline inside a meaning or a label made the cell a
        # multi-line quoted one, whose second line does not start with #, and the upload
        # (`without_leading_comments`) took it for the header. All whitespace is collapsed.
        w.writerow([" ".join(f"# {note}".split())])
    w.writerow([c["name"] for c in columns])
    return "﻿" + buf.getvalue()


def data_template_xlsx(columns: list[dict], scenario: str, lang: str = "en") -> bytes:
    """The Excel template: a first sheet with the header row alone (the one the upload
    reads), a second describing each column. Text is kept as text (`xlsx_cell`)."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    from .exports import _xlsx_safe
    T = _TEMPLATE_TEXT["fr" if lang == "fr" else "en"]

    def put(ws, row: int, col: int, value, bold: bool = False):
        cell = ws.cell(row=row, column=col, value=_xlsx_safe(value))
        if isinstance(cell.value, str) and cell.value.startswith("="):
            cell.data_type = "s"                       # a definition, never a formula
        if bold:
            cell.font = Font(bold=True)
        return cell

    wb = Workbook()
    ws = wb.active
    ws.title = T["data_sheet"]
    for j, c in enumerate(columns, 1):
        put(ws, 1, j, c["name"], bold=True)
        ws.column_dimensions[get_column_letter(j)].width = max(12, len(c["name"]) + 4)
    ws.freeze_panes = "A2"
    doc = wb.create_sheet(T["columns_sheet"])
    put(doc, 1, 1, T["intro"].format(scenario=scenario), bold=True)
    put(doc, 2, 1, T["sheet_note"].format(sheet=T["data_sheet"]))
    heads = ("h_column", "h_label", "h_role", "h_required", "h_type", "h_unit", "h_meaning", "h_source")
    keys = ("name", "label", "role", "required", "format", "unit", "meaning", "source")
    for j, h in enumerate(heads, 1):
        put(doc, 4, j, T[h], bold=True)
    for i, c in enumerate(columns, 5):
        for j, k in enumerate(keys, 1):
            put(doc, i, j, c[k])
    for j, width in enumerate((22, 28, 20, 12, 22, 14, 60, 40), 1):
        doc.column_dimensions[get_column_letter(j)].width = width
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def without_leading_comments(content: bytes) -> bytes:
    """A CSV's bytes without the lines before its header that start with # (or with a quote
    then #, as a spreadsheet saves a cell), and without the blank lines among them: the
    description block of the downloaded template. Read on the bytes, whatever the encoding
    the spreadsheet saved; unchanged when there is no such line. PURE."""
    bom = b"\xef\xbb\xbf"
    body = content[len(bom):] if content.startswith(bom) else content
    pos = 0
    while pos < len(body):
        end = body.find(b"\n", pos)
        end = len(body) if end < 0 else end + 1
        line = body[pos:end].strip().lstrip(b'"')
        if line and not line.startswith(b"#"):
            break
        pos = end
    return content if pos == 0 else body[pos:]


@app.get("/scenarios/{scenario_id}/model/data/template")
def download_model_data_template(scenario_id: str, format: str = Query("csv"),
                                 lang: str | None = Query(None),
                                 _: None = Depends(require_api_key)) -> Response:
    """The blank data template of the scenario's model: the exact headers the upload
    (`POST /scenarios/{id}/model/data`) expects, and what each column is, as `csv` (a block
    of # lines above the header, read past at upload) or `xlsx` (a second sheet).
    Authenticated, as the dataset summary is: it gives the data's schema."""
    fmt = (format or "csv").lower()
    if fmt not in DATA_TEMPLATE_FORMATS:
        raise HTTPException(status_code=422, detail=f"format must be one of {', '.join(DATA_TEMPLATE_FORMATS)}")
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT variables_json FROM scenario_settings WHERE scenario_id = :sid"
        ), {"sid": scenario_id}).mappings().first()
    variables = dict(row["variables_json"]) if row and row["variables_json"] else {}
    data_template = (variables.get("model_spec") or {}).get("data_template") or {}
    if not data_template.get("columns"):
        raise HTTPException(status_code=400, detail=coded(
            "no_data_template", "data_template absent du model_spec. Relancez la génération des variables."))
    language = "fr" if str(lang or "").lower().startswith("fr") else "en"
    scenario = str(((variables.get("primary_outcome") or {}).get("name")) or scenario_id)
    columns = data_template_columns(data_template, variables, language)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", scenario_id)
    if fmt == "csv":
        data = data_template_csv(columns, scenario, language).encode("utf-8")
        media = "text/csv; charset=utf-8"
    else:
        try:
            data = data_template_xlsx(columns, scenario, language)
        except ModuleNotFoundError:
            raise HTTPException(status_code=501, detail=coded(
                "excel_unavailable", "Export Excel indisponible (openpyxl absent) : prenez le CSV.")) from None
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return Response(content=data, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="data_template_{safe}.{fmt}"'})


@app.post("/scenarios/{scenario_id}/model/data/synthetic")
def generate_synthetic_model_dataset(scenario_id: str, n_rows: int = 400,
                                     auto_train: bool = True,
                                     _: None = Depends(require_api_key)) -> dict[str, Any]:
    """
    Génère un dataset SYNTHÉTIQUE cohérent avec le data_template du spec et le
    branche comme dataset actif. Permet de faire tourner un vrai modèle de
    démonstration (entraînable immédiatement) sans données réelles - utile pour
    transformer un scénario en démo « modèle en ligne ». Généralisable à tout scénario.
    """
    from datetime import datetime, timezone
    import model_trainer

    spec = _get_model_spec(scenario_id)
    if not spec:
        raise HTTPException(status_code=400,
                            detail=say("No model specification. Generate then validate the "
                                       "Variables & Model first.",
                                       "Aucune spécification de modèle. Générez puis validez les "
                                       "Variables & Modèle d'abord."))
    if not (spec.get("data_template") or {}).get("columns"):
        raise HTTPException(status_code=400, detail=coded("no_data_template", "data_template absent du model_spec. Relancez la génération des variables."))

    n_rows = max(50, min(int(n_rows or 400), 5000))
    try:
        df = model_trainer.generate_synthetic_dataset(spec, n_rows=n_rows)
    except Exception as e:
        logger.error(f"Synthetic gen {scenario_id}: {e}", exc_info=True)
        # Message générique côté client : l'exception (chemins/internes) est journalisée
        # serveur, pas renvoyée à l'appelant.
        raise HTTPException(status_code=500, detail=coded("synthetic_failed", "Génération synthétique impossible.")) from e

    report = _validate_dataset_against_template(list(df.columns), spec["data_template"], _dataframe_dtype_kinds(df))

    stored_path = None
    try:
        ddir = MODEL_DATA_DIR / scenario_id / "model"
        ddir.mkdir(parents=True, exist_ok=True)
        stored_path = str(ddir / f"{int(datetime.now(timezone.utc).timestamp())}_synthetic.csv")
        df.to_csv(stored_path, index=False)
    except Exception as e:
        logger.error(f"Stockage dataset synthétique {scenario_id}: {e}", exc_info=True)

    # MÊME garde que le chemin de téléversement (voir plus haut) : ne pas activer un
    # dataset dont le fichier n'existe pas. Sans elle, disque plein ou répertoire non
    # inscriptible - l'état normal juste après un déploiement qui a effacé le dossier -
    # donnaient un 200 « stored », un rapport de validation disant can_train, un
    # entraînement lancé, et l'ANCIEN dataset désactivé au passage. L'activation ne vient
    # qu'après l'écriture du fichier.
    if stored_path is None:
        raise HTTPException(status_code=500,
                            detail=say("The synthetic dataset could not be stored (disk space, "
                                       "or a missing data directory). The previous dataset is kept.",
                                       "Échec du stockage du dataset synthétique "
                                       "(espace disque, ou répertoire de données absent). "
                                       "Le dataset précédent est conservé."))

    with engine.begin() as conn:
        conn.execute(text(
            "UPDATE scenario_model_dataset SET is_active = FALSE WHERE scenario_id = :sid AND is_active = TRUE"
        ), {"sid": scenario_id})
        new_id = conn.execute(text("""
            INSERT INTO scenario_model_dataset
                (scenario_id, filename, stored_path, n_rows, n_cols, columns_json, validation_json, is_active, is_synthetic)
            VALUES (:sid, :fn, :sp, :nr, :nc, CAST(:cj AS jsonb), CAST(:vj AS jsonb), TRUE, TRUE)
            RETURNING id
        """), {
            "sid": scenario_id, "fn": f"synthetic_{n_rows}.csv", "sp": stored_path,
            "nr": int(len(df)), "nc": int(len(df.columns)),
            "cj": json.dumps([str(c) for c in df.columns]),
            "vj": json.dumps(report),
        }).scalar()

    return {
        "status": "stored",
        "synthetic": True,
        "dataset_id": new_id,
        "scenario_id": scenario_id,
        "n_rows": int(len(df)),
        "n_cols": int(len(df.columns)),
        "columns": [str(c) for c in df.columns],
        "stored": stored_path is not None,
        "validation": report,
        "training_started": _maybe_autotrain(scenario_id, report) if auto_train else False,
        "note": say("Synthetic demonstration data: replace it with real data for operational use.",
                    "Données synthétiques de démonstration - à remplacer par des données réelles "
                    "pour un usage opérationnel."),
    }
