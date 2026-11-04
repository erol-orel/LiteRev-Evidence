"""Model training, comparison, prediction, export and monitoring.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Query
from sqlalchemy import text

from .core import _msg, app, coded, engine, logger, require_api_key, register_job_registry
from .variables import _TS_ALGO_FAMILIES
from .model_data import (
    MODEL_DATA_DIR,
    _dataframe_dtype_kinds,
    _get_model_spec,
    _validate_dataset_against_template,
)

# ─── MODEL TRAINING (Phase 3) : sklearn + Optuna sur le dataset branché ───────
# Entraîne un vrai modèle à partir du model_spec (Phase 1) et du dataset
# uploadé (Phase 2) : préprocessing, HPO par validation croisée (Optuna),
# holdout, importances. Le pipeline entraîné est sérialisé (joblib) et sert les
# prédictions. Remplace les formules mock par un modèle réellement appris.

_MODEL_TRAIN_JOBS: dict[str, dict] = {}
_model_train_lock = threading.Lock()
register_job_registry("model_training", _MODEL_TRAIN_JOBS, lock=_model_train_lock)


def _claim_model_train(scenario_id: str) -> bool:
    """Réserve ATOMIQUEMENT le job d'entraînement d'un scénario. True si réservé (aucun
    entraînement en cours), False si un est déjà en cours. Ferme le TOCTOU où deux
    requêtes quasi simultanées lisaient toutes deux "non en cours" et lançaient deux
    entraînements concurrents (calcul redondant + un artefact écrasait l'autre)."""
    with _model_train_lock:
        if _MODEL_TRAIN_JOBS.get(scenario_id, {}).get("status") == "running":
            return False
        _MODEL_TRAIN_JOBS[scenario_id] = {"status": "running"}
        return True


# `scenario_model_run` naît au démarrage : schema_boot._ensure_model_run_table.


def _seed_demo_scenarios() -> None:
    """Seed a built-in, model-ready DEMO scenario - a real influenza dataset + a
    freshly trained model - so the real-dataset trial is visible in the scenario
    list instead of living only as a script + committed files. Idempotent (guarded
    by a stable id) and strictly best-effort: any failure is logged and swallowed,
    the server boots regardless. Runs in a startup daemon thread.

    The four rows the dashboard/monitor need (user_scenarios + scenario_settings
    with a model_spec + an active dataset CSV + an active run with a joblib artifact)
    are written to mirror the app's own upload/train inserts. The scenario is pinned
    (so the recent-search dedup never purges it) and left non-system.

    Behind a switch, and final once deleted (audit A6-13): `SEED_DEMO_SCENARIO=0` turns
    the seed off, and a demo a user deleted leaves a tombstone (`record_tombstone`, written
    by the DELETE route) that every later boot reads, instead of re-creating the scenario
    at each start."""
    import os
    import joblib
    from datetime import datetime, timezone
    from .schema_boot import _startup_flag, has_tombstone
    if not _startup_flag("SEED_DEMO_SCENARIO"):
        logger.info("seed demo: SEED_DEMO_SCENARIO is off, nothing seeded.")
        return
    try:
        import demo_seed
    except Exception as _e:
        logger.warning(f"seed demo: import demo_seed failed: {_e}")
        return
    sid = demo_seed.DEMO_SCENARIO_ID
    try:
        with engine.connect() as conn:
            if conn.execute(text("SELECT 1 FROM user_scenarios WHERE id = :id"), {"id": sid}).first():
                return  # already seeded → idempotent no-op
            if has_tombstone(sid, conn=conn):
                logger.info(f"seed demo: {sid} was deleted by a user, not seeded again.")
                return
        # Racine du DÉPÔT : ce module a été extrait de main.py, et le chemin est resté
        # relatif à api/. demo_seed cherchait scripts/trial_output/ sous api/, qui n'a pas
        # de sous-dossier scripts : le scénario de démonstration ne pouvait jamais être
        # semé, et c'est aussi lui qui produisait les seuls runs 'ready'.
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if not os.path.exists(demo_seed.dataset_path(repo_root)):
            logger.warning(f"seed demo: dataset missing at {demo_seed.dataset_path(repo_root)}")
            return
        # Train the real model FIRST (fresh, sklearn-version-matched); abort before any
        # DB write if it fails, so we never leave a modelless demo card.
        df, spec, result = demo_seed.train_demo(repo_root, n_trials=20)
        pipeline = result.pop("pipeline", None)
        if pipeline is None:
            logger.warning("seed demo: training produced no pipeline")
            return
        # Persist the dataset CSV + joblib artifact under MODEL_DATA_DIR (as upload/train do).
        ddir = MODEL_DATA_DIR / sid / "model"
        ddir.mkdir(parents=True, exist_ok=True)
        ts = int(datetime.now(timezone.utc).timestamp())
        stored_path = str(ddir / f"{ts}_influenza_ch.csv")
        df.to_csv(stored_path, index=False)
        artifact_path = str(ddir / f"artifact_{ts}.joblib")
        joblib.dump(pipeline, artifact_path)
        try:
            report = _validate_dataset_against_template(
                list(df.columns), spec["data_template"], _dataframe_dtype_kinds(df))
        except Exception:
            report = {"ok": True, "note": "demo seed"}
        summary = {k: v for k, v in result.items()
                   if k not in ("metrics", "best_params", "feature_importances")}
        with engine.begin() as conn:
            if conn.execute(text("SELECT 1 FROM user_scenarios WHERE id = :id"), {"id": sid}).first():
                return  # race: seeded by another worker between the checks
            conn.execute(text("""
                INSERT INTO user_scenarios
                    (id, name, query, mode, filters, result_count, pinned,
                     pipeline_status, pipeline_step, pipeline_progress)
                VALUES (:id, :name, :query, 'hybrid', CAST('{}' AS jsonb), 0, TRUE,
                     'done', 'done', 100)
                ON CONFLICT (id) DO NOTHING
            """), {"id": sid, "name": demo_seed.DEMO_SCENARIO_NAME, "query": demo_seed.DEMO_SCENARIO_QUERY})
            conn.execute(text("""
                INSERT INTO scenario_settings (scenario_id, variables_json, variables_validated, updated_at)
                VALUES (:sid, CAST(:vj AS jsonb), TRUE, NOW())
                ON CONFLICT (scenario_id) DO UPDATE
                    SET variables_json = CAST(:vj AS jsonb), variables_validated = TRUE, updated_at = NOW()
            """), {"sid": sid, "vj": json.dumps(demo_seed.demo_variables_json())})
            conn.execute(text(
                "UPDATE scenario_model_dataset SET is_active = FALSE WHERE scenario_id = :sid AND is_active = TRUE"
            ), {"sid": sid})
            did = conn.execute(text("""
                INSERT INTO scenario_model_dataset
                    (scenario_id, filename, stored_path, n_rows, n_cols, columns_json, validation_json, is_active, is_synthetic)
                VALUES (:sid, :fn, :sp, :nr, :nc, CAST(:cj AS jsonb), CAST(:vj AS jsonb), TRUE, FALSE)
                RETURNING id
            """), {"sid": sid, "fn": "influenza_ch_weekly.csv", "sp": stored_path,
                   "nr": int(len(df)), "nc": int(len(df.columns)),
                   "cj": json.dumps([str(c) for c in df.columns]),
                   "vj": json.dumps(report, default=str)}).scalar()
            conn.execute(text(
                "UPDATE scenario_model_run SET is_active = FALSE WHERE scenario_id = :sid AND is_active = TRUE"
            ), {"sid": sid})
            conn.execute(text("""
                INSERT INTO scenario_model_run
                    (scenario_id, dataset_id, status, family, task_type, metric,
                     metrics_json, best_params_json, feature_importance_json, summary_json,
                     artifact_path, is_active)
                VALUES (:sid, :did, 'ready', :fam, :tt, :met,
                     CAST(:mj AS jsonb), CAST(:bp AS jsonb), CAST(:fi AS jsonb), CAST(:sj AS jsonb),
                     :ap, TRUE)
            """), {"sid": sid, "did": did, "fam": result.get("family"), "tt": result.get("task_type"),
                   "met": result.get("metric"),
                   "mj": json.dumps(result.get("metrics", {}), default=str),
                   "bp": json.dumps(result.get("best_params", {}), default=str),
                   "fi": json.dumps(result.get("feature_importances", []), default=str),
                   "sj": json.dumps(summary, default=str), "ap": artifact_path})
        logger.info(f"seed demo scenario {sid} created (family={result.get('family')}, "
                    f"R2={(result.get('metrics') or {}).get('r2')})")
    except Exception as _e:
        logger.warning(f"seed demo scenario skipped: {_e}")


def _open_model_run(scenario_id: str, dataset_id) -> int | None:
    """Ouvre la ligne de l'entraînement à `running` AVANT d'entraîner : un entraînement
    coupé par un redémarrage ne laissait rien en base, et le panneau montrait le modèle
    précédent comme l'actuel (audit A6-14). Le démarrage marque `interrupted` les lignes
    restées à `running` (schema_boot._mark_interrupted_runs). None si la ligne n'a pas pu
    être ouverte : l'entraînement écrit alors sa ligne à la fin, comme avant."""
    try:
        with engine.begin() as conn:
            return conn.execute(text("""
                INSERT INTO scenario_model_run (scenario_id, dataset_id, status, is_active)
                VALUES (:sid, :did, 'running', FALSE) RETURNING id
            """), {"sid": scenario_id, "did": dataset_id}).scalar()
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"model run open {scenario_id}: {e}")
        return None


def _run_model_training(scenario_id: str, n_trials: int = 25, compare: bool = False) -> None:
    """Job d'entraînement (thread) : charge le dataset actif, entraîne, persiste.
    compare=True entraîne PLUSIEURS familles (lightgbm/xgboost/GB/RF/linéaire),
    persiste la MEILLEURE et joint le classement complet au résumé."""
    import json as _json
    import pandas as pd
    from datetime import datetime, timezone
    import model_trainer

    run_id = None
    try:
        spec = _get_model_spec(scenario_id)
        if not spec:
            raise ValueError("Aucun model_spec (générez/validez les Variables & Modèle).")

        with engine.connect() as conn:
            ds = conn.execute(text("""
                SELECT id, stored_path, is_synthetic FROM scenario_model_dataset
                WHERE scenario_id = :sid AND is_active = TRUE
                ORDER BY created_at DESC LIMIT 1
            """), {"sid": scenario_id}).mappings().first()
        if not ds or not ds["stored_path"]:
            raise ValueError("Aucun dataset branché. Uploadez d'abord un CSV/XLSX.")
        run_id = _open_model_run(scenario_id, ds["id"])

        df = pd.read_csv(ds["stored_path"])
        if compare:
            comparison = model_trainer.compare_models(df, spec, n_trials=n_trials)
            result = comparison.get("best")
            if not result:
                raise ValueError("Aucun modèle n'a pu être entraîné lors de la comparaison.")
            # Classement complet joint au résumé (affiché dans l'onglet Modèle).
            result["leaderboard"] = comparison["leaderboard"]
            result["families_compared"] = comparison["families_tried"]
            result["leaderboard_lower_is_better"] = comparison["lower_is_better"]
        else:
            result = model_trainer.train_model(df, spec, n_trials=n_trials)

        # Traçabilité : modèle entraîné sur des données SYNTHÉTIQUES (démo) vs réelles.
        result["is_synthetic"] = bool(ds.get("is_synthetic"))

        # Sérialiser le pipeline entraîné.
        pipeline = result.pop("pipeline")
        artifact_path = None
        try:
            import joblib
            adir = MODEL_DATA_DIR / scenario_id / "model"
            adir.mkdir(parents=True, exist_ok=True)
            artifact_path = str(adir / f"artifact_{int(datetime.now(timezone.utc).timestamp())}.joblib")
            joblib.dump(pipeline, artifact_path)
        except Exception as e:
            logger.error(f"Sérialisation artefact {scenario_id}: {e}", exc_info=True)
            artifact_path = None

        _run_params = {
            "sid": scenario_id, "did": ds["id"], "fam": result["family"],
            "tt": result["task_type"], "met": result["metric"],
            "mj": _json.dumps(result["metrics"]),
            "bp": _json.dumps(result["best_params"]),
            "fi": _json.dumps(result["feature_importances"]),
            "sj": _json.dumps({k: v for k, v in result.items()
                               if k not in ("metrics", "best_params", "feature_importances")}),
            "ap": artifact_path,
        }
        if run_id:
            # La ligne ouverte à `running` au départ est FERMÉE ici (A6-14).
            _run_params["rid"] = run_id
            _close_sql = """
                UPDATE scenario_model_run
                SET status = 'done', dataset_id = :did, family = :fam, task_type = :tt, metric = :met,
                    metrics_json = CAST(:mj AS jsonb), best_params_json = CAST(:bp AS jsonb),
                    feature_importance_json = CAST(:fi AS jsonb), summary_json = CAST(:sj AS jsonb),
                    artifact_path = :ap, is_active = TRUE
                WHERE id = :rid AND scenario_id = :sid
                RETURNING id
            """
        else:
            _close_sql = """
                INSERT INTO scenario_model_run
                    (scenario_id, dataset_id, status, family, task_type, metric,
                     metrics_json, best_params_json, feature_importance_json, summary_json,
                     artifact_path, is_active)
                VALUES (:sid, :did, 'done', :fam, :tt, :met,
                     CAST(:mj AS jsonb), CAST(:bp AS jsonb), CAST(:fi AS jsonb), CAST(:sj AS jsonb),
                     :ap, TRUE)
                RETURNING id
            """
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE scenario_model_run SET is_active = FALSE WHERE scenario_id = :sid AND is_active = TRUE"
            ), {"sid": scenario_id})
            run_id = conn.execute(text(_close_sql), _run_params).scalar()

        _MODEL_TRAIN_JOBS[scenario_id] = {
            "status": "done", "run_id": run_id, "metrics": result["metrics"],
            "family": result["family"], "task_type": result["task_type"],
        }
        logger.info(f"Modèle entraîné {scenario_id}: run {run_id}, {result['metrics']}")
    except Exception as e:
        logger.error(f"Entraînement modèle {scenario_id}: {e}", exc_info=True)
        _MODEL_TRAIN_JOBS[scenario_id] = {"status": "error", "error": str(e)}
        try:
            with engine.begin() as conn:
                if run_id:
                    conn.execute(text("UPDATE scenario_model_run SET status = 'error', error = :err "
                                      "WHERE id = :rid"), {"rid": run_id, "err": str(e)[:2000]})
                else:
                    conn.execute(text("""
                        INSERT INTO scenario_model_run (scenario_id, status, error, is_active)
                        VALUES (:sid, 'error', :err, FALSE)
                    """), {"sid": scenario_id, "err": str(e)[:2000]})
        except Exception:
            pass


@app.post("/scenarios/{scenario_id}/model/train")
def train_scenario_model(scenario_id: str, n_trials: int = 25,
                         _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Lance l'entraînement réel (async) du modèle sur le dataset branché."""
    import threading

    if _MODEL_TRAIN_JOBS.get(scenario_id, {}).get("status") == "running":
        return {"status": "already_running", "scenario_id": scenario_id}

    if not _get_model_spec(scenario_id):
        raise HTTPException(status_code=400, detail=coded("no_model_spec", "Aucun model_spec. Générez puis validez les Variables & Modèle."))
    with engine.connect() as conn:
        ds = conn.execute(text(
            "SELECT id FROM scenario_model_dataset WHERE scenario_id = :sid AND is_active = TRUE LIMIT 1"
        ), {"sid": scenario_id}).first()
    if not ds:
        raise HTTPException(status_code=400, detail=coded("no_dataset", "Aucun dataset branché. Uploadez un CSV/XLSX d'abord."))

    n_trials = max(5, min(int(n_trials or 25), 100))
    if not _claim_model_train(scenario_id):
        return {"status": "already_running", "scenario_id": scenario_id}
    threading.Thread(target=_run_model_training, args=(scenario_id, n_trials), daemon=True).start()
    return {"status": "started", "scenario_id": scenario_id, "n_trials": n_trials}


@app.post("/scenarios/{scenario_id}/model/compare")
def compare_scenario_models(scenario_id: str, n_trials: int = 15,
                            _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Entraîne PLUSIEURS familles (lightgbm/xgboost/GB/RF/linéaire) sur le dataset
    branché, garde la meilleure comme modèle actif et joint le classement complet.
    Partage le registre de jobs et le endpoint de statut avec /model/train."""
    import threading

    if _MODEL_TRAIN_JOBS.get(scenario_id, {}).get("status") == "running":
        return {"status": "already_running", "scenario_id": scenario_id}

    if not _get_model_spec(scenario_id):
        raise HTTPException(status_code=400, detail=coded("no_model_spec", "Aucun model_spec. Générez puis validez les Variables & Modèle."))
    with engine.connect() as conn:
        ds = conn.execute(text(
            "SELECT id FROM scenario_model_dataset WHERE scenario_id = :sid AND is_active = TRUE LIMIT 1"
        ), {"sid": scenario_id}).first()
    if not ds:
        raise HTTPException(status_code=400, detail=coded("no_dataset", "Aucun dataset branché. Uploadez un CSV/XLSX d'abord."))

    # La comparaison entraîne N familles → on limite le budget d'essais par famille
    # (défaut 15) pour garder un temps de calcul raisonnable.
    n_trials = max(5, min(int(n_trials or 15), 50))
    if not _claim_model_train(scenario_id):
        return {"status": "already_running", "scenario_id": scenario_id}
    threading.Thread(
        target=_run_model_training, args=(scenario_id, n_trials), kwargs={"compare": True}, daemon=True
    ).start()
    return {"status": "started", "scenario_id": scenario_id, "n_trials": n_trials, "mode": "compare"}


@app.get("/scenarios/{scenario_id}/model/train/status")
def get_model_train_status(scenario_id: str) -> dict[str, Any]:
    """Statut du job d'entraînement. Sans job en mémoire, la dernière ligne de
    `scenario_model_run` dit si un redémarrage a coupé un entraînement (`interrupted`)."""
    job = _MODEL_TRAIN_JOBS.get(scenario_id)
    if job:
        return job
    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT id, status FROM scenario_model_run WHERE scenario_id = :sid "
                "ORDER BY created_at DESC, id DESC LIMIT 1"), {"sid": scenario_id}).first()
        if row and row[1] == "interrupted":
            return {"status": "interrupted", "run_id": row[0]}
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"model train status {scenario_id}: {e}")
    return {"status": "idle"}


@app.get("/scenarios/{scenario_id}/model/run")
def get_model_run(scenario_id: str, _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Dernier modèle entraîné actif : métriques, hyperparamètres, importances.

    Authentifié, comme /model/data : les importances, les hyperparamètres et le résumé
    sont tirés des données chargées, qui ne sont pas publiques."""
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT id, dataset_id, status, family, task_type, metric, metrics_json,
                   best_params_json, feature_importance_json, summary_json, error,
                   artifact_path, (artifact_path IS NOT NULL) AS has_artifact, created_at
            FROM scenario_model_run
            WHERE scenario_id = :sid AND is_active = TRUE
            ORDER BY created_at DESC LIMIT 1
        """), {"sid": scenario_id}).mappings().first()

    if not row:
        return {"status": "empty", "message": "Aucun modèle entraîné. Lancez l'entraînement après avoir branché des données."}

    # « Prêt » veut dire que le FICHIER est là, pas que la colonne porte un chemin. Le
    # dossier des modèles était sous la racine de déploiement, et `git clean -fd` de
    # deploy.sh l'effaçait à chaque fusion sur main : les lignes survivaient avec leurs
    # chemins, l'onglet Modèle annonçait « prêt » et « utilisable », et la prédiction
    # répondait 400.
    _artifact_on_disk = False
    try:
        _ap = row["artifact_path"]
        _artifact_on_disk = bool(_ap) and Path(str(_ap)).exists()
    except Exception as _e:                                  # noqa: BLE001 - jamais bloquant
        logger.warning(f"model artifact check {scenario_id}: {_e}")

    return {
        # « ready » était renvoyé en dur, y compris pour un run dont la sérialisation du
        # modèle avait échoué (artifact_path NULL) : l'onglet Modèle annonçait un modèle
        # prêt pendant que la prédiction répondait 400 et le monitoring « unavailable ».
        "status": ("ready" if _artifact_on_disk
                   else "artifact_missing" if row["has_artifact"] else "no_artifact"),
        "usable": _artifact_on_disk,
        "message": (None if _artifact_on_disk else
                    "Le modèle entraîné n'est plus sur le disque (un déploiement a-t-il "
                    "nettoyé le répertoire de données ?) : prédiction et monitoring "
                    "indisponibles. Relancez l'entraînement."
                    if row["has_artifact"] else
                    "Entraînement terminé mais le modèle n'a pas pu être enregistré : "
                    "prédiction et monitoring indisponibles. Relancez l'entraînement."),
        "run_id": row["id"],
        "dataset_id": row["dataset_id"],
        "family": row["family"],
        "task_type": row["task_type"],
        "metric": row["metric"],
        "metrics": row["metrics_json"],
        "best_params": row["best_params_json"],
        "feature_importances": row["feature_importance_json"],
        "summary": row["summary_json"],
        "has_artifact": row["has_artifact"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


#: Rows one prediction request may ask to score.
MODEL_PREDICT_MAX_ROWS = 10_000


@app.post("/scenarios/{scenario_id}/model/predict")
def predict_scenario_model(scenario_id: str, payload: dict[str, Any],
                           _: None = Depends(require_api_key)) -> dict[str, Any]:
    """
    Prédit avec le modèle entraîné actif. Body: {"rows": [{feature: value, ...}, ...]}.
    Renvoie les prédictions (et probabilités si classification).
    """
    import pandas as pd

    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise HTTPException(status_code=400, detail=coded("predict_rows_expected", "Body attendu: {\"rows\": [ {feature: value, ...} ]}"))
    # Rien ne bornait les lignes à scorer (audit A6-28) : la forêt quantile les score par
    # paquets bornés, mais une requête synchrone garde une borne à elle.
    if len(rows) > MODEL_PREDICT_MAX_ROWS:
        raise HTTPException(status_code=413,
                            detail=f"Au plus {MODEL_PREDICT_MAX_ROWS} lignes par requête ({len(rows)} reçues).")

    with engine.connect() as conn:
        run = conn.execute(text("""
            SELECT artifact_path, task_type, summary_json FROM scenario_model_run
            WHERE scenario_id = :sid AND is_active = TRUE AND artifact_path IS NOT NULL
            ORDER BY created_at DESC LIMIT 1
        """), {"sid": scenario_id}).mappings().first()
    if not run:
        raise HTTPException(status_code=400, detail=coded("no_trained_model", "Aucun modèle entraîné disponible. Entraînez d'abord le modèle."))

    # Modèle de prévision : pas de prédiction ligne-à-ligne (la sortie est la
    # prévision temporelle, disponible dans l'onglet Modèle / le monitoring).
    if run["task_type"] == "forecast":
        raise HTTPException(status_code=400,
                            detail="Modèle de prévision : la prédiction se fait sur l'horizon temporel, pas ligne par ligne. Voir la prévision dans l'onglet Modèle.")

    try:
        import joblib
        pipeline = joblib.load(run["artifact_path"])
    except Exception as e:
        logger.error(f"Model load failed: {e}", exc_info=True)   # détail journalisé serveur, pas renvoyé
        raise HTTPException(status_code=500, detail=coded("model_load_failed", "Chargement du modèle impossible.")) from e

    df = pd.DataFrame(rows)
    classes = (run["summary_json"] or {}).get("classes")
    try:
        preds = pipeline.predict(df)
        # Classification : reconvertir les entiers encodés vers les labels d'origine.
        if run["task_type"] == "classification" and classes:
            predictions = [classes[int(p)] if 0 <= int(p) < len(classes) else _jsonable(p) for p in preds]
        else:
            predictions = [_jsonable(p) for p in preds]
        out: dict[str, Any] = {"status": "ok", "predictions": predictions}
        if run["task_type"] == "classification" and hasattr(pipeline, "predict_proba"):
            proba = pipeline.predict_proba(df)
            out["classes"] = classes
            out["probabilities"] = [[float(x) for x in r] for r in proba]
        # Explication LOCALE par prédiction (contribution de chaque variable) - sans
        # dépendance externe, via ablation vers le fond. Plafonnée pour rester rapide.
        summ = run["summary_json"] or {}
        background = summ.get("explain_background")
        if background and len(df) <= 50:
            import model_trainer as _mt
            used = [{"machine_name": k} for k in background]
            explanations = []
            for i in range(len(df)):
                try:
                    explanations.append(_mt.explain_prediction(
                        pipeline, df.iloc[[i]], used, run["task_type"], background))
                except Exception:
                    explanations.append(None)
            out["explanations"] = explanations
        return out
    except Exception as e:
        raise HTTPException(status_code=400, detail=coded("predict_failed", f"Prédiction impossible (colonnes manquantes ?) : {e}",
                                                         error=str(e)[:200])) from e


def _jsonable(v):
    """Convertit les scalaires numpy en types Python natifs."""
    try:
        import numpy as np
        if isinstance(v, (np.integer,)):
            return int(v)
        if isinstance(v, (np.floating,)):
            return float(v)
        if isinstance(v, (np.bool_,)):
            return bool(v)
    except Exception:
        pass
    return v


# ─── MODEL MONITORING (Phase 4) : statut live piloté par le modèle entraîné ───
# Score les données récentes via le modèle réel (Phase 3) et en déduit un niveau
# d'alerte green/orange/red, avec les libellés des alert_thresholds du spec.

_DEFAULT_ALERT_LABELS = {
    "green": "Normal", "orange": "Vigilance", "red": "Alerte critique",
    "unavailable": "Données insuffisantes",
}
_DEFAULT_ALERT_LABELS_EN = {
    "green": "Normal", "orange": "Watch", "red": "Critical alert",
    "unavailable": "Insufficient data",
}


def _alert_labels(lang) -> dict[str, str]:
    """Libellés par défaut des niveaux d'alerte du moniteur, dans la langue demandée."""
    return _DEFAULT_ALERT_LABELS_EN if _msg(lang, "fr", "en") == "en" else _DEFAULT_ALERT_LABELS


#: Rows of a model's dataset an export carries. A larger file is cut there and the export
#: says so (`rows_truncated`, `n_rows_exported`, `n_rows_total`), in the JSON, in the
#: workbook (the Dataset sheet's name and an Export notes sheet), in the X-Dataset-Rows
#: headers and in the interface. A dataset holds up to 500,000 rows (the upload's limit):
#: whole, it was a single synchronous answer of hundreds of megabytes (audit A6-15). The
#: whole file is the one uploaded; the model is trained and monitored on all of it.
MODEL_EXPORT_MAX_ROWS = 50_000


def _model_bundle(scenario_id: str, include_data: bool = True, lang: str | None = None):
    """The reproducibility bundle of a scenario's model, without its rows, and the rows
    apart: a DataFrame cut at MODEL_EXPORT_MAX_ROWS, or None. The dataset is read ONCE and
    handed to the monitor for the prediction, where the bundle read the file, then the
    monitor read it again with the model (audit A6-15)."""
    from datetime import datetime, timezone
    with engine.connect() as conn:
        srow = conn.execute(text(
            "SELECT name, query, mode FROM user_scenarios WHERE id = :sid"
        ), {"sid": scenario_id}).mappings().first()
        runs = conn.execute(text("""
            SELECT id, dataset_id, family, task_type, metric, metrics_json,
                   best_params_json, feature_importance_json, summary_json, is_active, created_at
            FROM scenario_model_run
            -- 'done' est le statut qu'écrit l'entraînement réel ; 'ready' n'était produit
            -- que par le seeder de démonstration. Le bundle de reproductibilité filtrait
            -- sur 'ready' et ressortait donc TOUJOURS vide : aucun run, aucun
            -- hyperparamètre, aucune métrique, pour un modèle affiché comme entraîné.
            WHERE scenario_id = :sid AND status IN ('done', 'ready')
            ORDER BY created_at DESC
        """), {"sid": scenario_id}).mappings().all()
        ds = conn.execute(text("""
            SELECT id, filename, stored_path, n_rows, n_cols, columns_json, validation_json,
                   is_synthetic, created_at
            FROM scenario_model_dataset WHERE scenario_id = :sid AND is_active = TRUE
            ORDER BY created_at DESC LIMIT 1
        """), {"sid": scenario_id}).mappings().first()

    runs_out = [{
        "run_id": r["id"], "dataset_id": r["dataset_id"], "family": r["family"],
        "task_type": r["task_type"], "metric": r["metric"], "metrics": r["metrics_json"],
        "hyperparameters": r["best_params_json"], "feature_importances": r["feature_importance_json"],
        "summary": r["summary_json"], "is_active": bool(r["is_active"]),
        "trained_at": r["created_at"].isoformat() if r["created_at"] else None,
    } for r in runs]

    dataset_out = None
    frame = None
    if ds:
        dataset_out = {
            "dataset_id": ds["id"], "filename": ds["filename"], "n_rows": ds["n_rows"],
            "n_cols": ds["n_cols"], "columns": ds["columns_json"], "validation": ds["validation_json"],
            "is_synthetic": bool(ds["is_synthetic"]),
            "created_at": ds["created_at"].isoformat() if ds["created_at"] else None,
        }
        if include_data and ds["stored_path"]:
            try:
                import pandas as pd
                frame = pd.read_csv(ds["stored_path"])
            except Exception as _e:
                dataset_out["rows_error"] = str(_e)
        if frame is not None:
            n_total = int(len(frame))
            dataset_out.update({
                "n_rows_total": n_total,
                "n_rows_exported": min(n_total, MODEL_EXPORT_MAX_ROWS),
                "rows_cap": MODEL_EXPORT_MAX_ROWS,
                "rows_truncated": n_total > MODEL_EXPORT_MAX_ROWS,
            })

    prediction = None
    try:
        prediction = _monitor_model(scenario_id, 7, lang, frame=frame)
    except Exception as _e:
        prediction = {"status": "error", "error": str(_e)}

    bundle = {
        "schema": "literev_model_export/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scenario": {
            "id": scenario_id,
            "name": srow["name"] if srow else None,
            "query": srow["query"] if srow else None,
            "mode": srow["mode"] if srow else None,
        },
        "model_spec": _get_model_spec(scenario_id) or {},
        "runs": runs_out,
        "active_run_id": next((r["run_id"] for r in runs_out if r["is_active"]), None),
        "dataset": dataset_out,
        "prediction": prediction,
        "reproducibility_note": (
            "Chaque run inclut sa famille d'algorithme, ses hyperparamètres (hyperparameters), "
            "ses métriques et ses importances. Le model_spec (cible, variables, provenance vers "
            "les articles) + le jeu de données (schéma + lignes) permettent de ré-entraîner le "
            "modèle et de reproduire la prédiction - rien n'est une boîte noire."
            + (f" Le jeu de données exporté s'arrête à ses {MODEL_EXPORT_MAX_ROWS} premières lignes "
               f"sur {dataset_out['n_rows_total']} : le fichier entier est celui qui a été chargé."
               if dataset_out and dataset_out.get("rows_truncated") else "")
        ),
    }
    return bundle, (frame.head(MODEL_EXPORT_MAX_ROWS) if frame is not None else None)


def _dataset_headers(bundle: dict) -> dict[str, str]:
    """How many rows of the dataset the file carries, and of how many."""
    ds = bundle.get("dataset") or {}
    if "n_rows_total" not in ds:
        return {}
    return {"X-Dataset-Rows": str(ds["n_rows_exported"]), "X-Dataset-Rows-Total": str(ds["n_rows_total"])}


@app.get("/scenarios/{scenario_id}/model/export")
def export_model_bundle(scenario_id: str, include_data: bool = True, lang: str | None = Query(None),
                        _: None = Depends(require_api_key)):
    """Bundle de REPRODUCTIBILITÉ d'un modèle (« pas une boîte noire ») : le model_spec
    (cible, variables, algorithme, data_template, provenance vers les articles), TOUS les
    runs entraînés avec leurs HYPERPARAMÈTRES / métriques / importances, le JEU DE DONNÉES
    (schéma + lignes, au plus MODEL_EXPORT_MAX_ROWS, `rows_truncated` le dit) et la
    PRÉDICTION courante. Tout ce qu'il faut pour ré-entraîner et reproduire la prédiction.
    Authentifié (expose le schéma/les données du scénario).

    Les lignes sont écrites par pandas en une chaîne JSON et placées telles quelles dans la
    réponse : les relire en objets Python pour les réencoder doublait la mémoire."""
    import uuid
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import Response
    bundle, rows = _model_bundle(scenario_id, include_data, lang)
    mark = None
    if rows is not None and bundle.get("dataset") is not None:
        mark = f"__rows_{uuid.uuid4().hex}__"
        bundle["dataset"]["rows"] = mark
    body = json.dumps(jsonable_encoder(bundle), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if mark is not None:
        body = body.replace(f'"{mark}"', rows.to_json(orient="records", force_ascii=False), 1)
    return Response(content=body.encode("utf-8"), media_type="application/json",
                    headers=_dataset_headers(bundle))


@app.get("/scenarios/{scenario_id}/model/export.xlsx")
def export_model_xlsx(scenario_id: str, lang: str | None = Query(None), _: None = Depends(require_api_key)):
    """Même contenu que /model/export, mais en CLASSEUR EXCEL (.xlsx) : une feuille
    Variables (cible + chaque variable, avec provenance), une feuille Dataset (les VALEURS
    des variables + l'issue, une ligne par observation, au plus MODEL_EXPORT_MAX_ROWS) et
    une feuille Model runs (métriques + hyperparamètres). Bouton « Excel » du tableau de bord.
    Authentifié (expose le schéma/les données du scénario)."""
    from fastapi.responses import Response
    import model_export
    bundle, rows = _model_bundle(scenario_id, True, lang)
    try:
        data = model_export.build_model_xlsx(bundle, rows=rows)
    except ModuleNotFoundError:
        raise HTTPException(status_code=501, detail=coded("excel_unavailable", "Export Excel indisponible (openpyxl absent).")) from None
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="model_{scenario_id}.xlsx"',
                 **_dataset_headers(bundle)},
    )


@app.get("/scenarios/{scenario_id}/model/monitor")
def monitor_scenario_model(scenario_id: str, window: int = 7, lang: str | None = Query(None),
                           _: None = Depends(require_api_key)) -> dict[str, Any]:
    """
    Statut live du modèle entraîné : score les `window` dernières lignes du
    dataset branché et renvoie un niveau d'alerte + la valeur courante.

    Authentifié, comme /model/data : la valeur courante est calculée sur les dernières
    lignes des données chargées, qui ne sont pas publiques.
    """
    return _monitor_model(scenario_id, window, lang)


def _monitor_model(scenario_id: str, window: int = 7, lang: str | None = None,
                   frame=None) -> dict[str, Any]:
    """The monitor's answer. `frame`: the active dataset already read by the caller (the
    export), so that the file is not read a second time."""
    from datetime import datetime, timezone

    with engine.connect() as conn:
        run = conn.execute(text("""
            SELECT id, family, task_type, metric, metrics_json, summary_json, artifact_path
            FROM scenario_model_run
            WHERE scenario_id = :sid AND is_active = TRUE AND artifact_path IS NOT NULL
            ORDER BY created_at DESC LIMIT 1
        """), {"sid": scenario_id}).mappings().first()
    if not run:
        return {"status": "unavailable", "status_color": "unavailable",
                "status_label": _msg(lang, "Modèle non entraîné", "Model not trained"),
                "message": _msg(lang, "Entraînez le modèle après avoir branché des données.",
                                "Train the model once data is connected.")}
    # Imports lourds (pandas + pile d'entraînement, ~160 Mo de RSS au premier appel)
    # APRÈS le test « pas de modèle » : la page d'un scénario sans modèle les payait
    # à chaque ouverture de l'onglet Variables & Modèle.
    import pandas as pd
    import model_trainer

    # ── Modèle de PRÉVISION (Prophet/SARIMAX) : pas de scoring ligne-à-ligne. La
    # valeur « courante » est le PROCHAIN point prévu, lu dans le résumé. Les bandes
    # d'alerte numériques (seuils littéraires) s'appliquent si présentes. ──
    if run["family"] in _TS_ALGO_FAMILIES or run["task_type"] == "forecast":
        summ = run["summary_json"] or {}
        fc = summ.get("forecast") or {}
        preds = fc.get("predicted") or []
        spec = _get_model_spec(scenario_id) or {}
        outcome = spec.get("outcome") or {}
        if not preds:
            return {"status": "unavailable", "status_color": "unavailable",
                    "status_label": _alert_labels(lang)["unavailable"],
                    "message": _msg(lang, "Prévision indisponible ; ré-entraînez le modèle.",
                                    "Forecast unavailable; retrain the model.")}
        next_val = float(preds[0])
        with engine.connect() as conn:
            vj = conn.execute(text(
                "SELECT variables_json FROM scenario_settings WHERE scenario_id = :sid"
            ), {"sid": scenario_id}).scalar()
        alert_thresholds = (dict(vj).get("alert_thresholds") if vj else None) or {}
        orange, red = model_trainer._alert_bounds(alert_thresholds)
        if orange is not None and red is not None:
            level = model_trainer._level_from_value(next_val, orange, red)
            label = (alert_thresholds.get(level) or {}).get("label") or _alert_labels(lang).get(level, "-")
        else:
            # Sans bornes littérature, NE JAMAIS afficher "green/Normal" par défaut
            # (règle "jamais vert par défaut", cf. compute_monitoring / _level_from_value
            # qui renvoient 'unavailable'). Un point de prévision élevé ne doit pas
            # apparaître "Normal" faute de seuils.
            level = "unavailable"
            # Dans la langue demandée : le libellé était toujours le français (audit A6-26).
            label = _alert_labels(lang)["unavailable"]
        return {
            "status": "ready", "scenario_id": scenario_id,
            "status_color": level, "status_label": label,
            "value": next_val, "kind": "forecast",
            "unit": outcome.get("unit"), "outcome": outcome.get("name"),
            "bands": {"orange": orange, "red": red},
            "forecast": {"dates": (fc.get("dates") or [])[:12], "predicted": [float(v) for v in preds[:12]]},
            "horizon": summ.get("horizon"), "n_scored": len(preds),
            "model": {"run_id": run["id"], "family": run["family"], "task_type": run["task_type"],
                      "metric": run["metric"], "metrics": run["metrics_json"]},
            "alert_thresholds": alert_thresholds,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }

    with engine.connect() as conn:
        ds = conn.execute(text("""
            SELECT stored_path FROM scenario_model_dataset
            WHERE scenario_id = :sid AND is_active = TRUE
            ORDER BY created_at DESC LIMIT 1
        """), {"sid": scenario_id}).mappings().first()
    if not ds or not ds["stored_path"]:
        return {"status": "unavailable", "status_color": "unavailable",
                "status_label": _msg(lang, "Aucune donnée", "No data"),
                "message": _msg(lang, "Aucun dataset branché.", "No dataset connected.")}

    try:
        import joblib
        pipeline = joblib.load(run["artifact_path"])
        df = frame if frame is not None else pd.read_csv(ds["stored_path"])
    except Exception as e:
        logger.error(f"Monitor load {scenario_id}: {e}", exc_info=True)
        return {"status": "error", "status_color": "unavailable",
                "status_label": _msg(lang, "Erreur de chargement", "Loading error"), "message": str(e)}

    summary = run["summary_json"] or {}
    task_type = run["task_type"]
    classes = summary.get("classes")
    target = summary.get("target")

    window = max(1, min(int(window or 7), 200))
    # Récupérer la classe positive + libellés d'alerte depuis le spec.
    spec = _get_model_spec(scenario_id) or {}
    # Le fichier tel que l'entraînement l'a lu : colonnes ramenées à leur machine_name et
    # restreintes aux variables du modèle (`frame_for_model`). Le CSV brut était scoré tel
    # quel, et un en-tête accentué ou ponctué faisait échouer le scoring (audit A6-04).
    _spec_for_frame = dict(spec)
    if target and not (_spec_for_frame.get("outcome") or {}).get("machine_name"):
        _spec_for_frame["outcome"] = {"machine_name": target}
    X_all, y_all = model_trainer.frame_for_model(df, _spec_for_frame, summary.get("features_used"))
    recent = X_all.tail(window)
    target_values = None
    if task_type in ("regression", "count") and y_all is not None:
        target_values = pd.to_numeric(y_all, errors="coerce").tolist()

    positive_class = (spec.get("outcome") or {}).get("positive_class")
    with engine.connect() as conn:
        vj = conn.execute(text(
            "SELECT variables_json FROM scenario_settings WHERE scenario_id = :sid"
        ), {"sid": scenario_id}).scalar()
    alert_thresholds = (dict(vj).get("alert_thresholds") if vj else None) or {}

    try:
        mon = model_trainer.compute_monitoring(
            pipeline, recent, task_type, classes=classes,
            positive_class=positive_class, target_values=target_values,
            alert_thresholds=alert_thresholds)
    except Exception as e:
        logger.error(f"Monitor score {scenario_id}: {e}", exc_info=True)
        return {"status": "error", "status_color": "unavailable",
                "status_label": _msg(lang, "Erreur de scoring", "Scoring error"), "message": str(e)}

    level = mon["level"]
    # 'unavailable' (NaN / pas de données / seuils non interprétables) ne doit
    # jamais réutiliser le libellé « Normal ».
    label = (
        _alert_labels(lang)["unavailable"] if level == "unavailable"
        else ((alert_thresholds.get(level) or {}).get("label")
              or _alert_labels(lang).get(level, _msg(lang, "Indisponible", "Unavailable")))
    )
    outcome = (spec.get("outcome") or {})

    return {
        "status": "ready",
        "scenario_id": scenario_id,
        "status_color": level,
        "status_label": label,
        "value": _jsonable(mon["value"]),
        "kind": mon["kind"],
        "unit": outcome.get("unit"),
        "outcome": outcome.get("name"),
        "positive_class": mon.get("positive_class"),
        "bands": mon["bands"],
        "n_scored": mon["n_scored"],
        "window": window,
        "model": {"run_id": run["id"], "family": run["family"],
                  "task_type": task_type, "metric": run["metric"],
                  "metrics": run["metrics_json"]},
        "alert_thresholds": alert_thresholds,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
