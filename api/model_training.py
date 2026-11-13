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

from .core import (TwoLanguageError, _msg, app, asked_lang, both, coded, engine, logger, may_spend, pick,
                   register_job_registry, require_api_key, say)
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


def start_training(scenario_id: str, n_trials: int, compare: bool = False) -> threading.Thread | None:
    """Claim the scenario's training (`_claim_model_train`) and run it in a thread: the thread,
    or None when a training of the scenario already runs. The one launcher of the train and
    compare routes, of the training an uploaded dataset starts when it suffices, and of the
    retraining after a model spec is accepted or edited, which each held a copy of the claim
    and of the thread (audit A6-19)."""
    if not _claim_model_train(scenario_id):
        return None
    thread = threading.Thread(target=_run_model_training, args=(scenario_id, n_trials),
                              kwargs={"compare": True} if compare else {}, daemon=True)
    thread.start()
    return thread


def _active_dataset_id(scenario_id: str) -> Any:
    """The id of the scenario's active dataset, or None: what a training needs before it can
    start. Read by the train and compare routes and by the retraining after a model spec
    decision, which each wrote the query."""
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT id FROM scenario_model_dataset WHERE scenario_id = :sid AND is_active = TRUE LIMIT 1"
        ), {"sid": scenario_id}).first()
    return row[0] if row else None


def _ready_to_train(scenario_id: str) -> bool:
    """The precheck of the train and compare routes, which each wrote it: False when a
    training of the scenario already runs; 400 without a model spec or without an active
    dataset; True otherwise."""
    if _MODEL_TRAIN_JOBS.get(scenario_id, {}).get("status") == "running":
        return False
    if not _get_model_spec(scenario_id):
        raise HTTPException(status_code=400, detail=coded("no_model_spec", "Aucun model_spec. Générez puis validez les Variables & Modèle."))
    if _active_dataset_id(scenario_id) is None:
        raise HTTPException(status_code=400, detail=coded("no_dataset", "Aucun dataset branché. Uploadez un CSV/XLSX d'abord."))
    return True


# `scenario_model_run` naît au démarrage : schema_boot._ensure_model_run_table.

#: The row of a finished training, written active. Its status is bound: 'done' for a
#: training of the application whose `running` row could not be opened, 'ready' for the
#: demo seed. The two wrote the same INSERT apart (audit A6-19).
_RUN_INSERT_SQL = """
    INSERT INTO scenario_model_run
        (scenario_id, dataset_id, status, family, task_type, metric,
         metrics_json, best_params_json, feature_importance_json, summary_json,
         artifact_path, is_active)
    VALUES (:sid, :did, :status, :fam, :tt, :met,
         CAST(:mj AS jsonb), CAST(:bp AS jsonb), CAST(:fi AS jsonb), CAST(:sj AS jsonb),
         :ap, TRUE)
    RETURNING id
"""


def _demo_model_files_present(conn, sid: str) -> bool:
    """Do the files of the demo's active model exist: its joblib artifact and its dataset CSV.
    On 12 November 2026 production's monitor failed on the demo every morning: its files had
    been written under the old MODEL_DATA_DIR (/opt/literev-api/uploads_datasets), wiped since,
    and the seed, which saw the scenario's row, never wrote them again."""
    import os
    row = conn.execute(text("""
        SELECT r.artifact_path, d.stored_path
        FROM scenario_model_run r LEFT JOIN scenario_model_dataset d ON d.id = r.dataset_id
        WHERE r.scenario_id = :sid AND r.is_active ORDER BY r.id DESC LIMIT 1
    """), {"sid": sid}).first()
    if row is None or not row[0] or not os.path.exists(row[0]):
        return False
    return not row[1] or os.path.exists(row[1])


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
    at each start.

    Repaired at boot: a demo whose active model's files are gone (a data directory moved or
    wiped) is trained again and given a new dataset and run, its scenario row, owner and
    settings kept as they are (`_demo_model_files_present`)."""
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
    repair = False
    try:
        with engine.connect() as conn:
            if conn.execute(text("SELECT 1 FROM user_scenarios WHERE id = :id"), {"id": sid}).first():
                if _demo_model_files_present(conn, sid):
                    return  # already seeded → idempotent no-op
                repair = True
                logger.warning(f"seed demo: the files of {sid}'s model are gone, trained again.")
            elif has_tombstone(sid, conn=conn):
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
            if not repair and conn.execute(text("SELECT 1 FROM user_scenarios WHERE id = :id"), {"id": sid}).first():
                return  # race: seeded by another worker between the checks
            if not repair:
                conn.execute(text("""
                INSERT INTO user_scenarios
                    (id, name, query, mode, filters, result_count, pinned,
                     pipeline_status, pipeline_step, pipeline_progress)
                VALUES (:id, :name, :query, 'hybrid', CAST('{}' AS jsonb), 0, TRUE,
                     'done', 'done', 100)
                ON CONFLICT (id) DO NOTHING
            """), {"id": sid, "name": demo_seed.DEMO_SCENARIO_NAME, "query": demo_seed.DEMO_SCENARIO_QUERY})
            # A repair keeps the settings the demo has, and writes them only where none are.
            on_conflict = ("NOTHING" if repair else
                           "UPDATE SET variables_json = CAST(:vj AS jsonb), variables_validated = TRUE, "
                           "updated_at = NOW()")
            conn.execute(text(f"""
                INSERT INTO scenario_settings (scenario_id, variables_json, variables_validated, updated_at)
                VALUES (:sid, CAST(:vj AS jsonb), TRUE, NOW())
                ON CONFLICT (scenario_id) DO {on_conflict}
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
            conn.execute(text(_RUN_INSERT_SQL), {
                   "sid": sid, "did": did, "status": "ready",
                   "fam": result.get("family"), "tt": result.get("task_type"),
                   "met": result.get("metric"),
                   "mj": json.dumps(result.get("metrics", {}), default=str),
                   "bp": json.dumps(result.get("best_params", {}), default=str),
                   "fi": json.dumps(result.get("feature_importances", []), default=str),
                   "sj": json.dumps(summary, default=str), "ap": artifact_path})
        logger.info(f"seed demo scenario {sid} {'repaired' if repair else 'created'} (family={result.get('family')}, "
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
            raise TwoLanguageError("No model specification (generate and validate the Variables & Model).",
                                   "Aucun model_spec (générez/validez les Variables & Modèle).")

        with engine.connect() as conn:
            ds = conn.execute(text("""
                SELECT id, stored_path, is_synthetic FROM scenario_model_dataset
                WHERE scenario_id = :sid AND is_active = TRUE
                ORDER BY created_at DESC LIMIT 1
            """), {"sid": scenario_id}).mappings().first()
        if not ds or not ds["stored_path"]:
            raise TwoLanguageError("No dataset connected. Upload a CSV or XLSX first.",
                                   "Aucun dataset branché. Uploadez d'abord un CSV/XLSX.")
        run_id = _open_model_run(scenario_id, ds["id"])

        df = pd.read_csv(ds["stored_path"])
        if compare:
            comparison = model_trainer.compare_models(df, spec, n_trials=n_trials)
            result = comparison.get("best")
            if not result:
                raise TwoLanguageError("No model could be trained in the comparison.",
                                       "Aucun modèle n'a pu être entraîné lors de la comparaison.")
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
            _run_params["status"] = "done"
            _close_sql = _RUN_INSERT_SQL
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
        # Both languages kept: the thread has no request, and the status route serves the
        # error in the language of the screen that polls it (`error_i18n`).
        _MODEL_TRAIN_JOBS[scenario_id] = {"status": "error", "error": str(e), "error_i18n": both(e)}
        # The run's `error` column, which no route serves, keeps the thread's text: French,
        # outside any request (api/messages.py), as it was before the two languages.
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
    if not _ready_to_train(scenario_id):
        return {"status": "already_running", "scenario_id": scenario_id}
    n_trials = max(5, min(int(n_trials or 25), 100))
    if not start_training(scenario_id, n_trials):
        return {"status": "already_running", "scenario_id": scenario_id}
    return {"status": "started", "scenario_id": scenario_id, "n_trials": n_trials}


@app.post("/scenarios/{scenario_id}/model/compare")
def compare_scenario_models(scenario_id: str, n_trials: int = 15,
                            _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Entraîne PLUSIEURS familles (lightgbm/xgboost/GB/RF/linéaire) sur le dataset
    branché, garde la meilleure comme modèle actif et joint le classement complet.
    Partage le registre de jobs et le endpoint de statut avec /model/train."""
    if not _ready_to_train(scenario_id):
        return {"status": "already_running", "scenario_id": scenario_id}
    # La comparaison entraîne N familles → on limite le budget d'essais par famille
    # (défaut 15) pour garder un temps de calcul raisonnable.
    n_trials = max(5, min(int(n_trials or 15), 50))
    if not start_training(scenario_id, n_trials, compare=True):
        return {"status": "already_running", "scenario_id": scenario_id}
    return {"status": "started", "scenario_id": scenario_id, "n_trials": n_trials, "mode": "compare"}


@app.get("/scenarios/{scenario_id}/model/train/status")
def get_model_train_status(scenario_id: str) -> dict[str, Any]:
    """Statut du job d'entraînement. Sans job en mémoire, la dernière ligne de
    `scenario_model_run` dit si un redémarrage a coupé un entraînement (`interrupted`)."""
    job = _MODEL_TRAIN_JOBS.get(scenario_id)
    if job:
        if "error_i18n" in job:
            served = {k: v for k, v in job.items() if k != "error_i18n"}
            served["error"] = pick(job["error_i18n"])
            return served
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
        return {"status": "empty", "message": say(
            "No trained model. Start the training once data is connected.",
            "Aucun modèle entraîné. Lancez l'entraînement après avoir branché des données.")}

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
                    say("The trained model is no longer on disk (did a deployment clean the "
                        "data directory?): prediction and monitoring are unavailable. Train "
                        "the model again.",
                        "Le modèle entraîné n'est plus sur le disque (un déploiement a-t-il "
                        "nettoyé le répertoire de données ?) : prédiction et monitoring "
                        "indisponibles. Relancez l'entraînement.")
                    if row["has_artifact"] else
                    say("The training finished but the model could not be saved: prediction "
                        "and monitoring are unavailable. Train the model again.",
                        "Entraînement terminé mais le modèle n'a pas pu être enregistré : "
                        "prédiction et monitoring indisponibles. Relancez l'entraînement.")),
        "run_id": row["id"],
        "dataset_id": row["dataset_id"],
        "family": row["family"],
        "task_type": row["task_type"],
        "metric": row["metric"],
        "metrics": row["metrics_json"],
        "best_params": row["best_params_json"],
        "feature_importances": row["feature_importance_json"],
        "summary": _summary_in_reader_lang(row["summary_json"]),
        "has_artifact": row["has_artifact"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


def _summary_in_reader_lang(summary: Any) -> Any:
    """A run's summary with the reason of each failed family of its comparison in the
    language of the request (`pick`): the comparison ran in the training's thread, outside
    any request, and kept both (`model_trainer.compare_models`, `error_i18n`)."""
    board = summary.get("leaderboard") if isinstance(summary, dict) else None
    if not isinstance(board, list) or not any(isinstance(e, dict) and "error_i18n" in e for e in board):
        return summary
    served = []
    for entry in board:
        if isinstance(entry, dict) and "error_i18n" in entry:
            texts = entry["error_i18n"]
            entry = {k: v for k, v in entry.items() if k != "error_i18n"}
            entry["error"] = pick(texts)
        served.append(entry)
    return {**summary, "leaderboard": served}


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


def _bands_in(alert_thresholds: dict, lang) -> dict:
    """The monitor's bands with each label in the language asked (the route's `lang`, else the
    request's): an outcome template's band carries its two labels (outcome_templates)."""
    import outcome_templates
    return outcome_templates.localize_bands({"alert_thresholds": alert_thresholds},
                                            lang or asked_lang())["alert_thresholds"]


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


# ─── The stored monitor: once a day, on demand, and dated ────────────────────
# GET .../model/monitor scored the last rows of the uploaded file each time the page opened,
# stored nothing, and said `generated_at`: the moment of viewing, not of any computation. The
# monitor is now a stored run (`model_monitor_runs`), computed once a day by the API's worker
# (api/scheduled_jobs.py) and on demand (POST .../model/monitor/run), and served with the date
# it was computed and the history of the last runs. A read computes one only when the active
# model has none yet.

#: Rows of the dataset a stored monitor scores.
MONITOR_WINDOW = 7
#: Runs of the history a read serves, oldest first: a month of the daily schedule.
MONITOR_HISTORY = 30


@app.get("/scenarios/{scenario_id}/model/monitor")
def monitor_scenario_model(scenario_id: str, window: int = Query(MONITOR_WINDOW, ge=1, le=200),
                           lang: str | None = Query(None),
                           _: None = Depends(require_api_key)) -> dict[str, Any]:
    """
    Le moniteur du modèle entraîné, tel qu'il est STOCKÉ : le dernier calcul pour le modèle
    actif, avec sa vraie date (`computed_at`), et l'historique des MONITOR_HISTORY derniers
    calculs (`history`). Le worker de l'API le calcule une fois par jour
    (MODEL_MONITOR_SCHEDULE_AT), et POST .../model/monitor/run sur demande ; cette lecture
    n'en calcule un que lorsque le modèle actif n'en a encore aucun (sur `window` lignes), et
    le stocke, sauf pour une clé en lecture seule.

    Authentifié, comme /model/data : la valeur courante est calculée sur les dernières
    lignes des données chargées, qui ne sont pas publiques.
    """
    run = _active_model_run(scenario_id)
    history = _monitor_history(scenario_id)
    if run is None:
        return _monitor_answer(None, _monitor_compute(scenario_id, run=None), lang, history)
    row = _latest_monitor(scenario_id, run["id"])
    if row is None:
        payload = _monitor_compute(scenario_id, window, run=run)
        if may_spend():
            row = _store_monitor(scenario_id, payload, "first_read")
            history = _monitor_history(scenario_id)
        else:
            return _monitor_answer(None, payload, lang, history)
    return _monitor_answer(row, row["metrics"], lang, history)


@app.post("/scenarios/{scenario_id}/model/monitor/run")
def run_scenario_model_monitor(scenario_id: str, window: int = Query(MONITOR_WINDOW, ge=1, le=200),
                               lang: str | None = Query(None),
                               _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Calcule le moniteur du modèle actif MAINTENANT et le stocke (le bouton « Calculer
    maintenant »), puis le sert comme GET .../model/monitor. Sans modèle actif, rien n'est
    calculé ni stocké. Demande la clé d'écriture : une clé en lecture seule est refusée
    avant le routeur."""
    row = compute_and_store_monitor(scenario_id, window=window, triggered_by="manual")
    history = _monitor_history(scenario_id)
    if row is None:
        return _monitor_answer(None, _monitor_compute(scenario_id, run=None), lang, history)
    return _monitor_answer(row, row["metrics"], lang, history)


def _active_model_run(scenario_id: str) -> dict | None:
    """The scenario's active trained model (with its artifact), or None."""
    with engine.connect() as conn:
        run = conn.execute(text("""
            SELECT id, family, task_type, metric, metrics_json, summary_json, artifact_path
            FROM scenario_model_run
            WHERE scenario_id = :sid AND is_active = TRUE AND artifact_path IS NOT NULL
            ORDER BY created_at DESC LIMIT 1
        """), {"sid": scenario_id}).mappings().first()
    return dict(run) if run else None


def scenarios_with_an_active_model() -> list[str]:
    """The scenarios the daily monitor scores: those with an active trained model."""
    with engine.connect() as conn:
        return [str(r[0]) for r in conn.execute(text("""
            SELECT DISTINCT r.scenario_id FROM scenario_model_run r
              JOIN user_scenarios s ON s.id = r.scenario_id
             WHERE r.is_active = TRUE AND r.artifact_path IS NOT NULL
             ORDER BY 1
        """)).all()]


def _clean_for_json(v: Any) -> Any:
    """A payload JSONB can hold: numpy scalars as Python ones, NaN and infinities as None."""
    import math
    v = _jsonable(v)
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, dict):
        return {str(k): _clean_for_json(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean_for_json(x) for x in v]
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


def _monitor_row(r: Any) -> dict[str, Any]:
    m = dict(r._mapping if hasattr(r, "_mapping") else r)
    return {"id": m["id"], "scenario_id": m["scenario_id"], "model_run_id": m["model_run_id"],
            "computed_at": m["computed_at"], "status": m["status"], "status_color": m["status_color"],
            "value": m["value"], "metrics": m["metrics_json"] if isinstance(m["metrics_json"], dict) else {},
            "triggered_by": m["triggered_by"]}


_MONITOR_COLUMNS = "id, scenario_id, model_run_id, computed_at, status, status_color, value, metrics_json, triggered_by"


def _store_monitor(scenario_id: str, payload: dict, triggered_by: str) -> dict[str, Any]:
    """Store one computed monitor; returns its row."""
    payload = _clean_for_json(payload)
    value = payload.get("value")
    with engine.begin() as conn:
        r = conn.execute(text(f"""
            INSERT INTO model_monitor_runs
                (scenario_id, model_run_id, status, status_color, value, metrics_json, triggered_by)
            VALUES (:sid, :rid, :status, :color, :value, CAST(:m AS jsonb), :by)
            RETURNING {_MONITOR_COLUMNS}
        """), {"sid": scenario_id, "rid": (payload.get("model") or {}).get("run_id"),
               "status": str(payload.get("status") or "error")[:20],
               "color": payload.get("status_color"),
               "value": float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None,
               "m": json.dumps(payload, ensure_ascii=False), "by": triggered_by}).first()
    return _monitor_row(r)


def compute_and_store_monitor(scenario_id: str, *, window: int = MONITOR_WINDOW,
                              triggered_by: str = "manual") -> dict[str, Any] | None:
    """Compute the monitor of the scenario's active model and store it: its row, or None when
    the scenario has no active model (nothing computed, nothing stored). The daily worker and
    POST .../model/monitor/run call it."""
    run = _active_model_run(scenario_id)
    if run is None:
        return None
    return _store_monitor(scenario_id, _monitor_compute(scenario_id, window, run=run), triggered_by)


def _latest_monitor(scenario_id: str, model_run_id: Any) -> dict[str, Any] | None:
    """The last stored monitor of this model run, or None."""
    with engine.connect() as conn:
        r = conn.execute(text(f"""
            SELECT {_MONITOR_COLUMNS} FROM model_monitor_runs
             WHERE scenario_id = :sid AND model_run_id = :rid
             ORDER BY computed_at DESC, id DESC LIMIT 1
        """), {"sid": scenario_id, "rid": model_run_id}).first()
    return _monitor_row(r) if r is not None else None


def _monitor_history(scenario_id: str, limit: int = MONITOR_HISTORY) -> list[dict[str, Any]]:
    """The last `limit` stored monitors of the scenario, oldest first: the sparkline."""
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT {_MONITOR_COLUMNS} FROM model_monitor_runs WHERE scenario_id = :sid
             ORDER BY computed_at DESC, id DESC LIMIT :n
        """), {"sid": scenario_id, "n": int(limit)}).all()
    out = []
    for r in reversed(rows):
        m = _monitor_row(r)
        out.append({"id": m["id"], "computed_at": _iso_utc(m["computed_at"]), "status": m["status"],
                    "status_color": m["status_color"], "value": m["value"],
                    "model_run_id": m["model_run_id"], "triggered_by": m["triggered_by"]})
    return out


def _iso_utc(v: Any) -> str | None:
    from datetime import datetime, timezone
    if v is None:
        return None
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()
    return str(v)


def _monitor_answer(row: dict | None, payload: dict, lang: str | None,
                    history: list[dict]) -> dict[str, Any]:
    """What the monitor routes serve: the payload labelled in `lang`, the date it was computed
    (`computed_at`; `generated_at` repeats it for the readers of before), whether it is stored,
    who computed it, the history, and when the schedule computes the next."""
    from datetime import datetime, timezone
    from .scheduled_jobs import JOB_MODEL_MONITOR, job_schedule, next_run_at, run_day
    out = _monitor_labels(payload, lang)
    when = _iso_utc(row["computed_at"]) if row else (
        datetime.now(timezone.utc).isoformat() if payload.get("model") else None)
    today = run_day()
    ran_today = any(h["triggered_by"] == "worker" and h["computed_at"]
                    and run_day(datetime.fromisoformat(h["computed_at"])) == today for h in history)
    out.update({
        "computed_at": when,
        "generated_at": when,
        "stored": row is not None,
        "monitor_run_id": row["id"] if row else None,
        "triggered_by": row["triggered_by"] if row else None,
        "history": history,
        "schedule": job_schedule(JOB_MODEL_MONITOR),
        "next_run_at": _iso_utc(next_run_at(JOB_MODEL_MONITOR, ran_today=ran_today)) if payload.get("model") else None,
    })
    return out


def _monitor_model(scenario_id: str, window: int = 7, lang: str | None = None,
                   frame=None) -> dict[str, Any]:
    """The monitor computed now, labelled in `lang`, not stored: the prediction of the export.
    `frame`: the active dataset already read by the caller (the export), so that the file is
    not read a second time."""
    from datetime import datetime, timezone
    payload = _monitor_compute(scenario_id, window, frame=frame)
    out = _monitor_labels(payload, lang)
    if payload.get("model"):
        out["generated_at"] = datetime.now(timezone.utc).isoformat()
    return out


#: The words of a monitor that is not a value, by its code: (status label, message), each
#: (French, English). Kept apart from the computation, so that a stored monitor is served in
#: the language of whoever reads it, not of whoever computed it.
_MONITOR_WORDS = {
    "not_trained": (("Modèle non entraîné", "Model not trained"),
                    ("Entraînez le modèle après avoir branché des données.",
                     "Train the model once data is connected.")),
    "forecast_unavailable": (None, ("Prévision indisponible ; ré-entraînez le modèle.",
                                    "Forecast unavailable; retrain the model.")),
    "no_dataset": (("Aucune donnée", "No data"), ("Aucun dataset branché.", "No dataset connected.")),
    "load_error": (("Erreur de chargement", "Loading error"), None),
    "score_error": (("Erreur de scoring", "Scoring error"), None),
}


def _monitor_labels(payload: dict, lang: str | None) -> dict[str, Any]:
    """The payload with its `status_label` and `message` in `lang`. Pure but for the labels."""
    out = {k: v for k, v in payload.items() if k not in ("code", "error")}
    code = payload.get("code")
    labels = _alert_labels(lang)
    if payload.get("status") == "ready":
        level = payload.get("status_color")
        # The bands of an outcome template carry their label in both languages
        # (outcome_templates): the stored monitor has none, the reader's is put here.
        thresholds = _bands_in(payload.get("alert_thresholds") or {}, lang)
        if "alert_thresholds" in out:
            out["alert_thresholds"] = thresholds
        # 'unavailable' (NaN / pas de données / seuils non interprétables, ou une prévision
        # sans bornes) ne doit jamais réutiliser le libellé « Normal » : jamais vert par défaut.
        out["status_label"] = (labels["unavailable"] if level == "unavailable"
                               else ((thresholds.get(level) or {}).get("label")
                                     or labels.get(level) or _msg(lang, "Indisponible", "Unavailable")))
        return out
    label, message = _MONITOR_WORDS.get(code, (None, None))
    out["status_label"] = _msg(lang, *label) if label else labels["unavailable"]
    out["message"] = _msg(lang, *message) if message else str(payload.get("error") or "")
    return out


def _monitor_compute(scenario_id: str, window: int = MONITOR_WINDOW, frame=None,
                     run: dict | None | bool = False) -> dict[str, Any]:
    """The monitor of the scenario's active model, in no language: `status` (ready,
    unavailable, error), `status_color`, the value and its bands, the model it scored, and for
    a monitor that is not a value its `code` (and `error`), which `_monitor_labels` turns into
    words. `run`: the active model already read by the caller (None: there is none).
    `frame`: the active dataset already read by the caller (the export)."""
    if run is False:
        run = _active_model_run(scenario_id)
    if not run:
        return {"status": "unavailable", "status_color": "unavailable", "code": "not_trained"}
    # Imports lourds (pandas + pile d'entraînement, ~160 Mo de RSS au premier appel)
    # APRÈS le test « pas de modèle » : la page d'un scénario sans modèle les payait
    # à chaque ouverture de l'onglet Variables & Modèle.
    import pandas as pd
    import model_trainer

    model = {"run_id": run["id"], "family": run["family"], "task_type": run["task_type"],
             "metric": run["metric"], "metrics": run["metrics_json"]}
    spec = _get_model_spec(scenario_id) or {}
    outcome = spec.get("outcome") or {}
    with engine.connect() as conn:
        vj = conn.execute(text(
            "SELECT variables_json FROM scenario_settings WHERE scenario_id = :sid"
        ), {"sid": scenario_id}).scalar()
    alert_thresholds = (dict(vj).get("alert_thresholds") if vj else None) or {}

    # ── Modèle de PRÉVISION (Prophet/SARIMAX) : pas de scoring ligne-à-ligne. La
    # valeur « courante » est le PROCHAIN point prévu, lu dans le résumé. Les bandes
    # d'alerte numériques (seuils littéraires) s'appliquent si présentes. ──
    if run["family"] in _TS_ALGO_FAMILIES or run["task_type"] == "forecast":
        summ = run["summary_json"] or {}
        fc = summ.get("forecast") or {}
        preds = fc.get("predicted") or []
        if not preds:
            return {"status": "unavailable", "status_color": "unavailable",
                    "code": "forecast_unavailable", "model": model}
        next_val = float(preds[0])
        orange, red = model_trainer._alert_bounds(alert_thresholds)
        # Sans bornes littérature, NE JAMAIS afficher "green/Normal" par défaut (règle
        # "jamais vert par défaut", cf. compute_monitoring / _level_from_value qui renvoient
        # 'unavailable'). Un point de prévision élevé ne doit pas apparaître "Normal" faute
        # de seuils. Dans la langue de la lecture : le libellé était toujours le français
        # (audit A6-26).
        level = (model_trainer._level_from_value(next_val, orange, red)
                 if orange is not None and red is not None else "unavailable")
        return {
            "status": "ready", "scenario_id": scenario_id,
            "status_color": level,
            "value": next_val, "kind": "forecast",
            "unit": outcome.get("unit"), "outcome": outcome.get("name"),
            "bands": {"orange": orange, "red": red},
            "forecast": {"dates": (fc.get("dates") or [])[:12], "predicted": [float(v) for v in preds[:12]]},
            "horizon": summ.get("horizon"), "n_scored": len(preds),
            "model": model,
            "alert_thresholds": alert_thresholds,
        }

    with engine.connect() as conn:
        ds = conn.execute(text("""
            SELECT stored_path FROM scenario_model_dataset
            WHERE scenario_id = :sid AND is_active = TRUE
            ORDER BY created_at DESC LIMIT 1
        """), {"sid": scenario_id}).mappings().first()
    if not ds or not ds["stored_path"]:
        return {"status": "unavailable", "status_color": "unavailable", "code": "no_dataset", "model": model}

    try:
        import joblib
        pipeline = joblib.load(run["artifact_path"])
        df = frame if frame is not None else pd.read_csv(ds["stored_path"])
    except Exception as e:
        logger.error(f"Monitor load {scenario_id}: {e}", exc_info=True)
        return {"status": "error", "status_color": "unavailable", "code": "load_error",
                "error": str(e), "model": model}

    summary = run["summary_json"] or {}
    task_type = run["task_type"]
    classes = summary.get("classes")
    target = summary.get("target")

    window = max(1, min(int(window or MONITOR_WINDOW), 200))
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

    positive_class = outcome.get("positive_class")
    try:
        mon = model_trainer.compute_monitoring(
            pipeline, recent, task_type, classes=classes,
            positive_class=positive_class, target_values=target_values,
            alert_thresholds=alert_thresholds)
    except Exception as e:
        logger.error(f"Monitor score {scenario_id}: {e}", exc_info=True)
        return {"status": "error", "status_color": "unavailable", "code": "score_error",
                "error": str(e), "model": model}

    return {
        "status": "ready",
        "scenario_id": scenario_id,
        "status_color": mon["level"],
        "value": _jsonable(mon["value"]),
        "kind": mon["kind"],
        "unit": outcome.get("unit"),
        "outcome": outcome.get("name"),
        "positive_class": mon.get("positive_class"),
        "bands": mon["bands"],
        "n_scored": mon["n_scored"],
        "window": window,
        "model": model,
        "alert_thresholds": alert_thresholds,
    }
