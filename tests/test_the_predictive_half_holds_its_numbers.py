"""The predictive half: what is trained, monitored, pooled and projected is what it says.

Findings of the 28 October audit pinned here (WP-12):

- A6-03: an extremal forest result carried the scorer OBJECT, and every extremal_rf
  training failed at persistence (`json.dumps`).
- A6-04: the monitor scored the raw CSV, without the column resolution training applied.
- A6-05: re-running the epidemiological extraction rebuilt the whole model spec and wiped
  manual edits, outcome templates and the version; read before its pass and written
  after it, it also erased what was accepted or edited while it ran.
- A6-11: the model comparison picked its winner on the holdout it then reported.
- A6-13: the demo scenario came back at every boot after deletion, with no switch, and its
  hand-written SEIR parameters were served as literature, from the cache too; the tab
  then showed an empty warning box under the demo banner.
- A6-16: a case fatality above 1 was clamped to 1.0, certain death, instead of being read
  as a percentage or dropped.
- A6-17: an empty cached extraction counted as "an article with an epidemiological value".
- A6-18: the outcome templates: no capability check, French names only, `pinball` unknown.
- A6-07: `?population=nan` was a 500; a failing ensemble too; any projection computed on
  demand without the key.
- A6-26, A6-30: the forecast label ignored `lang`; a local `_msg` shadowed the helper.
- A8-20, A8-33: two status tables in the frontend, one of which read an unknown status as
  green; the spec editor never followed a new spec.
"""
from __future__ import annotations

import inspect
import json
import os

import pytest

for _mod in ("numpy", "pandas", "sklearn", "optuna", "fastapi"):
    pytest.importorskip(_mod)

import numpy as np
import pandas as pd

import main
import model_trainer as mt
import seir_model as sm
from conftest import app_client as _client, WRITE_HEADERS as KEY
from frontend_sources import scenario_page_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ── A6-03: an extremal result is JSON ────────────────────────────────────────

def _surge_df(n=160, seed=1):
    rng = np.random.RandomState(seed)
    x1, x2 = rng.normal(0, 1, n), rng.normal(0, 1, n)
    calls = 50 + 8 * x1 - 3 * x2 + rng.gamma(2.0, 4.0, n)
    return pd.DataFrame({"x1": x1, "x2": x2, "calls": calls})


def _surge_spec():
    return {"outcome": {"task_type": "regression", "machine_name": "calls"},
            "features": [{"machine_name": "x1", "dtype": "float"}, {"machine_name": "x2", "dtype": "float"}],
            "algorithm": {"family": "extremal_rf", "metric": "pinball", "quantile": 0.9,
                          "cv": {"strategy": "kfold", "folds": 3}}}


def test_an_extremal_result_is_json_once_its_pipeline_is_taken_out():
    res = mt.train_model(_surge_df(), _surge_spec(), n_trials=2)
    res.pop("pipeline")
    json.dumps({k: v for k, v in res.items() if k not in ("metrics", "best_params", "feature_importances")})
    json.dumps(res["metrics"])
    assert res["scoring"] == "neg_pinball" and res["metric"] == "pinball"
    assert res["cv_score"] > 0 and res["metrics"]["cv_pinball"] == pytest.approx(res["cv_score"])
    # The guardrails speak of the same loss: their interval is a pinball interval, and the
    # folds of the stability check are losses (positive), not negated scores.
    ci = res["guardrails"]["metric_ci"]
    assert ci is None or ci["metric"] == "pinball"
    stab = next(c for c in res["guardrails"]["checks"] if c["key"] == "cv_stability")
    assert stab["scoring"] == "neg_pinball" and stab["mean"] > 0


# ── A6-11: the comparison ranks on cross-validation ──────────────────────────

def _fake_train(results):
    def train(df, spec, **kw):
        fam = spec["algorithm"]["family"]
        holdout, cv, metric = results[fam]
        return {"family": fam, "metric": metric, "metrics": {metric: holdout}, "cv_score": cv,
                "best_params": {}, "n_train": 80, "n_test": 20}
    return train


def test_the_comparison_ranks_on_cross_validation_not_on_the_reported_holdout(monkeypatch):
    # b wins on the holdout, a on the cross-validation: a is chosen, b's luck is not.
    monkeypatch.setattr(mt, "train_model", _fake_train({"a": (0.70, 0.85, "r2"), "b": (0.90, 0.60, "r2")}))
    out = mt.compare_models(None, {"outcome": {"task_type": "regression"}}, families=["a", "b"])
    assert out["best_family"] == "a" and out["ranked_on"] == "cv"
    assert [(e["family"], e["rank"]) for e in out["leaderboard"]] == [("a", 1), ("b", 2)]
    assert out["leaderboard"][0]["value"] == 0.70, "the holdout stays the value reported"


def test_a_lower_is_better_metric_ranks_upwards(monkeypatch):
    monkeypatch.setattr(mt, "train_model", _fake_train({"a": (3.0, 5.0, "rmse"), "b": (4.0, 2.0, "rmse"),
                                                        "c": (1.0, 9.0, "pinball")}))
    out = mt.compare_models(None, {"outcome": {"task_type": "regression"}}, families=["a", "b"])
    assert out["best_family"] == "b" and out["lower_is_better"] is True
    assert mt._lower_is_better("pinball") is True


# ── A6-16: a case fatality above 1 is a percentage, above 100 nothing ────────

def test_a_cfr_of_2_5_pools_to_0_025():
    n = sm.normalize_extracted_parameters(
        {"applicable": True, "cfr": {"observations": [{"article_id": 1, "value": 2.5}]}},
        valid_ids={1}, quality_by_id={1: 0.8})
    assert n["params"]["cfr"]["value"] == pytest.approx(0.025)
    assert n["normalisation"] == {"cfr_read_as_percent": 1, "cfr_dropped": 0}


def test_proportions_percentages_and_nonsense_are_told_apart():
    n = sm.normalize_extracted_parameters(
        {"applicable": True, "cfr": {"observations": [
            {"article_id": 1, "value": 0.02}, {"article_id": 2, "value": 3.0},
            {"article_id": 3, "value": 400.0}]}},
        valid_ids={1, 2, 3}, quality_by_id={1: 0.8, 2: 0.8, 3: 0.8})
    cfr = n["params"]["cfr"]
    assert 0.02 <= cfr["value"] <= 0.03, cfr
    assert 3 not in cfr["provenance"], "a value of 400 % is dropped, not clamped"
    assert n["normalisation"] == {"cfr_read_as_percent": 1, "cfr_dropped": 1}
    assert sm.cfr_as_fraction(1.0) == (1.0, "fraction")
    assert sm.cfr_as_fraction(100.0) == (pytest.approx(1.0), "percent")
    assert sm.cfr_as_fraction(-1) == (None, "dropped") and sm.cfr_as_fraction(None) == (None, None)
    assert sm.cfr_as_fraction(0.5, percent_unit=True) == (pytest.approx(0.005), "percent")


# ── A6-17: "has a value" means a non-empty parameter list ────────────────────

def test_an_empty_cached_extraction_is_not_a_value(engine):
    from sqlalchemy import text
    cases = [('{"parameters": []}', False), ('{"parameters": [{"name": "r0", "value": 2}]}', True),
             (None, False), ('{"parameters": "r0"}', False), ('{"v": 3}', False)]
    with main.engine.connect() as c:
        for raw, expected in cases:
            got = c.execute(text(f"SELECT {main.epi_has_value_sql('d')} FROM (SELECT CAST(:j AS jsonb)"
                                 f" AS epi_params_json) d"), {"j": raw}).scalar()
            assert got is expected, (raw, got)
    for mod in ("outputs", "variables_of_interest"):
        src = open(os.path.join(ROOT, "api", f"{mod}.py"), encoding="utf-8").read()
        assert "jsonb_typeof(d.epi_params_json) = 'object'" not in src, mod
        assert "epi_has_value_sql(" in src, mod


# ── A6-18: the outcome templates ─────────────────────────────────────────────

def test_the_templates_speak_the_interface_language():
    import outcome_templates
    fr, en = outcome_templates.as_list(), outcome_templates.as_list("en")
    assert all(t["name_en"] and t["description_en"] for t in outcome_templates.TEMPLATES)
    assert [t["name"] for t in en] == [t["name_en"] for t in outcome_templates.TEMPLATES]
    assert [t["name"] for t in fr] == [t["name"] for t in outcome_templates.TEMPLATES]
    r = _client().get("/model/outcome-templates?lang=en")
    assert r.status_code == 200 and r.json()["templates"][0]["name"] == "Emergency department overload"


def test_pinball_is_a_metric_a_spec_may_carry():
    assert "pinball" in main._METRICS
    assert main._coerce_enum("pinball", main._METRICS, "rmse") == "pinball"
    surge = next(t for t in __import__("outcome_templates").TEMPLATES if t["id"] == "call_surge")
    assert surge["algorithm"]["metric"] in main._METRICS


@pytest.fixture()
def review_scenario(db_conn, engine):
    sid = "usr-wp12-review"
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, kind)"
                    " VALUES (%s, 'Review', 'q', 'boolean', '{}', 'review')", (sid,))
    yield sid
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))


def test_a_template_is_not_applied_to_a_review(review_scenario, db_conn):
    r = _client().post(f"/scenarios/{review_scenario}/model/outcome-template", headers=KEY,
                       json={"template_id": "call_surge"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "not_applicable"
    with db_conn.cursor() as cur:
        cur.execute("SELECT variables_json FROM scenario_settings WHERE scenario_id = %s", (review_scenario,))
        row = cur.fetchone()
    assert row is None or not (row[0] or {}).get("model_spec"), "a review got a model spec"


# ── A6-05: a re-extraction recomputes the epidemic block alone ───────────────

SPEC_SID = "usr-wp12-extract"


@pytest.fixture()
def edited_spec(db_conn, monkeypatch, engine):
    from conftest import patch_app
    spec = {
        "schema": "model_spec/1.0", "version": 3,
        "outcome": {"name": "Calls", "machine_name": "incoming_calls", "task_type": "count"},
        "features": [{"name": "Added by hand", "machine_name": "added_by_hand", "dtype": "float",
                      "source": "user"}],
        "algorithm": {"family": "lightgbm", "metric": "mae"},
        "data_template": {"columns": [{"name": "incoming_calls"}, {"name": "added_by_hand"}]},
        "epidemic_parameters": {"applicable": True, "disease": "flu", "params": {
            "incubation_period_days": {"value": 2.0, "source": "assistant_answer", "question_id": 7}}},
    }
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SPEC_SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, variables_json) VALUES (%s, %s)",
                    (SPEC_SID, json.dumps({"model_spec": spec, "outcome_template_id": "call_volume",
                                           "_meta": {"kept": "yes"}})))
    targeted = {
        "params": {"r0": {"observations": [{"article_id": 9001, "value": 1.8}]},
                   "cfr": {"observations": [{"article_id": 9001, "value": 2.5},
                                            {"article_id": 9002, "value": 250.0}]}},
        "articles": [{"id": 9001, "title": "A cohort", "year": 2024, "quality_score": 0.8},
                     {"id": 9002, "title": "A case series", "year": 2023, "quality_score": 0.5}],
        "n_candidates": 2, "n_with_values": 2, "n_articles_used": 2, "status": "ok",
    }
    patch_app(monkeypatch, "extract_epidemic_observations", lambda sid, **k: targeted)
    patch_app(monkeypatch, "_get_above_threshold_articles", lambda *a, **k: [])
    patch_app(monkeypatch, "_get_scenario_name", lambda sid: "influenza")
    yield SPEC_SID
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SPEC_SID,))


def test_an_edit_then_an_extraction_keeps_features_family_and_version(edited_spec, db_conn):
    out = main._run_epidemic_parameter_extraction(edited_spec)
    assert out["status"] == "ok", out
    with db_conn.cursor() as cur:
        cur.execute("SELECT variables_json FROM scenario_settings WHERE scenario_id = %s", (edited_spec,))
        blob = cur.fetchone()[0]
    spec = blob["model_spec"]
    assert spec["version"] == 3
    assert [f["machine_name"] for f in spec["features"]] == ["added_by_hand"]
    assert spec["algorithm"]["family"] == "lightgbm"
    assert spec["outcome"]["machine_name"] == "incoming_calls"
    assert blob["outcome_template_id"] == "call_volume"
    params = spec["epidemic_parameters"]["params"]
    assert params["r0"]["value"] == pytest.approx(1.8)
    assert params["cfr"]["value"] == pytest.approx(0.025), "2.5 is a percentage; 250 is dropped"
    assert params["incubation_period_days"]["source"] == "assistant_answer", "an adopted value stays"
    assert "9001" in blob["_provenance_index"]
    meta = blob["_meta"]
    assert (meta["cfr_values_read_as_percent"], meta["cfr_values_dropped"]) == (1, 1)
    assert "_epidemic_normalisation" not in blob, "the passing key is removed"


def test_a_proposal_accepted_during_the_extraction_stays(edited_spec, db_conn, monkeypatch):
    """The pass runs for minutes in the background. It read the spec before its batches and
    wrote the whole blob after them, so an R0 accepted and a spec edited meanwhile were
    erased without a word. It now reads the row locked, in the transaction that writes it,
    and rebuilds on that blob."""
    from conftest import patch_app
    assert "FOR UPDATE" in inspect.getsource(main._run_epidemic_parameter_extraction)
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (edited_spec,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters)"
                    " VALUES (%s, 'Calls', 'q', 'boolean', '{}')", (edited_spec,))
    try:
        saved = main.save_scenario_question(edited_spec, main.QuestionIn(
            question="R0?", answer="R0 was estimated at 3.6."))
        assert [p["key"] for p in saved["proposals"]] == ["r0"]
        targeted = main.extract_epidemic_observations(edited_spec)      # the fixture's stand-in

        def _while_the_batches_run(sid, **k):
            # The reviewer, in the Q&A tab and the spec editor, while the pass runs.
            main.decide_proposal(sid, saved["id"], main.ProposalDecision(key="r0", decision="accepted"))
            with db_conn.cursor() as cur:
                cur.execute("UPDATE scenario_settings SET variables_json = jsonb_set(jsonb_set("
                            "variables_json, '{model_spec,version}', '4'),"
                            " '{model_spec,algorithm,family}', '\"random_forest\"')"
                            " WHERE scenario_id = %s", (sid,))
            return targeted

        patch_app(monkeypatch, "extract_epidemic_observations", _while_the_batches_run)
        out = main._run_epidemic_parameter_extraction(edited_spec)
        assert out["status"] == "ok", out
        with db_conn.cursor() as cur:
            cur.execute("SELECT variables_json FROM scenario_settings WHERE scenario_id = %s", (edited_spec,))
            blob = cur.fetchone()[0]
        spec = blob["model_spec"]
        assert (spec["version"], spec["algorithm"]["family"]) == (4, "random_forest"), \
            "the spec edited during the pass was erased"
        params = spec["epidemic_parameters"]["params"]
        assert params["r0"]["source"] == "assistant_answer" and params["r0"]["value"] == pytest.approx(3.6), \
            "the R0 accepted during the pass was erased by the extracted 1.8"
        assert out["parameters"]["r0"]["value"] == pytest.approx(3.6)
        assert params["incubation_period_days"]["source"] == "assistant_answer"
        assert params["cfr"]["value"] == pytest.approx(0.025), "the pass still wrote what is its own"
        assert [f["machine_name"] for f in spec["features"]] == ["added_by_hand"]
        assert blob["_meta"]["kept"] == "yes" and blob["_meta"]["cfr_values_read_as_percent"] == 1
    finally:
        with db_conn.cursor() as cur:
            cur.execute("SELECT to_regclass('scenario_question') IS NOT NULL")
            if cur.fetchone()[0]:
                cur.execute("DELETE FROM scenario_question WHERE scenario_id = %s", (edited_spec,))
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (edited_spec,))


def test_the_local_message_no_longer_shadows_the_helper():
    src = inspect.getsource(main._run_epidemic_parameter_extraction)
    assert "_msg =" not in src and "_message =" in src


# ── A6-04: the monitor reads the file as training did ────────────────────────

MON_SID = "usr-wp12-monitor"


@pytest.fixture()
def accented_model(db_conn, tmp_path, engine):
    import joblib
    rng = np.random.RandomState(0)
    n = 160
    df = pd.DataFrame({"Température max (J1)": rng.normal(20, 5, n), "Pluie (mm)": rng.gamma(2, 2, n)})
    df["Appels entrants"] = 100 + 3 * df["Température max (J1)"] + rng.normal(0, 4, n)
    spec = {"outcome": {"task_type": "regression", "machine_name": "appels_entrants"},
            "features": [{"machine_name": "temperature_max_j1", "dtype": "float"},
                         {"machine_name": "pluie_mm", "dtype": "float"}],
            "algorithm": {"family": "linear_regression", "metric": "rmse", "cv": {"strategy": "kfold", "folds": 3}}}
    res = mt.train_model(df, spec, n_trials=2)
    pipeline = res.pop("pipeline")
    artifact = tmp_path / "artifact.joblib"
    joblib.dump(pipeline, artifact)
    csv = tmp_path / "data.csv"
    df.to_csv(csv, index=False)
    summary = {"features_used": res["features_used"], "target": res["target"], "classes": None}
    with db_conn.cursor() as cur:
        for t in ("scenario_model_run", "scenario_model_dataset", "scenario_settings"):
            cur.execute(f"DELETE FROM {t} WHERE scenario_id = %s", (MON_SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, variables_json) VALUES (%s, %s)",
                    (MON_SID, json.dumps({"model_spec": spec})))
        cur.execute("INSERT INTO scenario_model_dataset (scenario_id, filename, stored_path, is_active)"
                    " VALUES (%s, 'data.csv', %s, TRUE)", (MON_SID, str(csv)))
        cur.execute("INSERT INTO scenario_model_run (scenario_id, status, family, task_type, metric,"
                    " metrics_json, summary_json, artifact_path, is_active)"
                    " VALUES (%s, 'done', 'linear_regression', 'regression', 'rmse', '{}', %s, %s, TRUE)",
                    (MON_SID, json.dumps(summary), str(artifact)))
    yield MON_SID
    with db_conn.cursor() as cur:
        for t in ("scenario_model_run", "scenario_model_dataset", "scenario_settings"):
            cur.execute(f"DELETE FROM {t} WHERE scenario_id = %s", (MON_SID,))


def test_a_monitor_on_accented_headers_returns_bands(accented_model):
    r = _client().get(f"/scenarios/{accented_model}/model/monitor?window=7&lang=en", headers=KEY)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready", body
    assert isinstance(body["value"], float)
    bands = body["bands"]
    assert bands["orange"] is not None and bands["red"] is not None and bands["orange"] < bands["red"]


def test_the_frame_for_a_model_takes_the_training_columns():
    df = pd.DataFrame({"Température max (J1)": [1.0, 2.0], "Other": [3, 4], "Appels": [5, 6]})
    spec = {"outcome": {"machine_name": "appels"},
            "features": [{"machine_name": "temperature_max_j1"}, {"machine_name": "absent_here"}]}
    X, y = mt.frame_for_model(df, spec)
    assert list(X.columns) == ["temperature_max_j1", "absent_here"]
    assert X["temperature_max_j1"].tolist() == [1.0, 2.0] and X["absent_here"].isna().all()
    assert y.tolist() == [5, 6]
    X2, y2 = mt.frame_for_model(df.drop(columns=["Appels"]), spec, features_used=["temperature_max_j1"])
    assert list(X2.columns) == ["temperature_max_j1"] and y2 is None


def test_the_forecast_label_follows_the_language():
    src = inspect.getsource(main._monitor_model)
    assert '_DEFAULT_ALERT_LABELS.get("unavailable"' not in src
    assert main._alert_labels("en")["unavailable"] != main._alert_labels("fr")["unavailable"]


# ── A6-13: the demo seed is behind a switch, and its deletion is final ───────

def test_the_seed_is_behind_a_switch(monkeypatch):
    import demo_seed
    monkeypatch.setenv("SEED_DEMO_SCENARIO", "0")
    monkeypatch.setattr(demo_seed, "train_demo", lambda *a, **k: pytest.fail("seeded with the switch off"))
    main._seed_demo_scenarios()


@pytest.fixture()
def demo_row(db_conn, engine):
    import demo_seed
    sid = demo_seed.DEMO_SCENARIO_ID
    from api.schema_boot import SCHEMA_MIGRATION_DDL, TOMBSTONE_PREFIX
    with db_conn.cursor() as cur:
        cur.execute(SCHEMA_MIGRATION_DDL)
        cur.execute("DELETE FROM schema_migration WHERE name = %s", (TOMBSTONE_PREFIX + sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned)"
                    " VALUES (%s, 'Demo', 'flu', 'hybrid', '{}', TRUE)", (sid,))
    yield sid
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM schema_migration WHERE name = %s", (TOMBSTONE_PREFIX + sid,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (sid,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
    from api import scenario_store
    scenario_store._DELETED_SCENARIOS.pop(sid, None)


def test_a_deleted_demo_is_not_seeded_again(demo_row, monkeypatch, db_conn):
    import demo_seed
    monkeypatch.setenv("SEED_DEMO_SCENARIO", "1")
    assert _client().delete(f"/user-scenarios/{demo_row}", headers=KEY).status_code == 200
    assert main.has_tombstone(demo_row) is True
    monkeypatch.setattr(demo_seed, "train_demo", lambda *a, **k: pytest.fail("the deleted demo came back"))
    main._seed_demo_scenarios()
    with db_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM user_scenarios WHERE id = %s", (demo_row,))
        assert cur.fetchone()[0] == 0


def test_a_demo_whose_model_files_are_gone_is_trained_again(demo_row, monkeypatch, db_conn, tmp_path):
    """Production, 12 November 2026: the demo's files had been written under the old data
    directory, wiped since, and the monitor failed on it every morning; the seed saw the
    scenario's row and never wrote them again. Now a boot trains it again, and keeps the
    scenario as it is."""
    import demo_seed
    from api import model_training as MT
    monkeypatch.setenv("SEED_DEMO_SCENARIO", "1")
    monkeypatch.setattr(MT, "MODEL_DATA_DIR", tmp_path)
    trained = []

    def fake_train(repo_root, n_trials=20):
        trained.append(n_trials)
        df = pd.DataFrame({"flu_a_load": [1.0, 2.0], "flu_b_load": [0.1, 0.2]})
        return df, demo_seed.demo_model_spec(), {
            "pipeline": {"fake": True}, "family": "random_forest", "task_type": "regression",
            "metric": "r2", "metrics": {"r2": 0.5}, "best_params": {}, "feature_importances": []}
    monkeypatch.setattr(demo_seed, "train_demo", fake_train)

    def active():
        with db_conn.cursor() as cur:
            cur.execute("SELECT r.id, r.artifact_path, d.stored_path FROM scenario_model_run r "
                        "JOIN scenario_model_dataset d ON d.id = r.dataset_id "
                        "WHERE r.scenario_id = %s AND r.is_active", (demo_row,))
            return cur.fetchall()

    # The row is there, no model: trained, and the scenario kept as it was.
    main._seed_demo_scenarios()
    (run1, art1, data1), = active()
    assert len(trained) == 1 and os.path.exists(art1) and os.path.exists(data1)
    assert str(tmp_path) in art1
    with db_conn.cursor() as cur:
        cur.execute("SELECT name FROM user_scenarios WHERE id = %s", (demo_row,))
        assert cur.fetchone()[0] == "Demo"
        cur.execute("SELECT variables_json->'model_spec'->'outcome'->>'machine_name' FROM scenario_settings "
                    "WHERE scenario_id = %s", (demo_row,))
        assert cur.fetchone()[0] == "flu_a_load"
    # Its files there: nothing is trained again.
    main._seed_demo_scenarios()
    assert len(trained) == 1
    # Its artifact gone: trained again, the old run no longer active.
    os.remove(art1)
    main._seed_demo_scenarios()
    (run2, art2, _), = active()
    assert len(trained) == 2 and run2 != run1 and os.path.exists(art2)


def test_deleting_another_scenario_leaves_no_tombstone(review_scenario):
    assert _client().delete(f"/user-scenarios/{review_scenario}", headers=KEY).status_code == 200
    assert main.has_tombstone(review_scenario) is False


def test_the_demo_projection_says_it_is_a_demo(db_conn, engine):
    import demo_seed
    sid = "usr-wp12-demo-seir"
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, variables_json) VALUES (%s, %s)",
                    (sid, json.dumps(demo_seed.demo_variables_json())))
    try:
        p = main._seir_projection_payload(sid, days=60, n_samples=20)
        assert p["applicable"] is True and p["is_demo"] is True
        assert p["r0_source"] == "demo"
        assert p["parameter_sources"]["r0"] == "demo" and "literature" not in p["parameter_sources"].values()
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))


def test_a_cached_projection_written_before_is_demo_is_recomputed_once(db_conn, engine):
    """The SEIR tab is served the cached default projection, and the demo's cache was
    written before the payload said `is_demo`. Nothing else invalidates it: the demo has
    no corpus and no `variables_generated_at`. A payload without the key is stale,
    recomputed once (a simulation, no model call), then served from the cache."""
    import demo_seed
    sid = "usr-wp12-demo-cache"
    before = {"applicable": True, "scenario_id": sid, "model": "SEIR", "r0_source": "literature",
              "parameter_sources": {"r0": "literature", "infectious_period_days": "literature"},
              "population": 1e6, "initial_infected": 10, "effective_parameters": {}}
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, variables_json, seir_projection_json,"
                    " seir_projection_generated_at) VALUES (%s, %s, %s, NOW())",
                    (sid, json.dumps(demo_seed.demo_variables_json()), json.dumps(before)))
    try:
        c = _client()
        r = c.get(f"/scenarios/{sid}/seir/projection")
        assert r.status_code == 200, r.text
        first = r.json()
        assert first["from_cache"] is False, "the payload without is_demo was served as stored"
        assert first["is_demo"] is True and first["r0_source"] == "demo"
        assert "literature" not in first["parameter_sources"].values()
        again = c.get(f"/scenarios/{sid}/seir/projection").json()
        assert again["from_cache"] is True and again["is_demo"] is True, "recomputed once, then cached"
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))


# ── A6-07: a projection computed on demand is checked and keyed ──────────────

def test_a_nan_population_is_a_422_and_the_key_is_asked(review_scenario):
    c = _client()
    url = f"/scenarios/{review_scenario}/seir/projection"
    assert c.get(f"{url}?population=nan").status_code == 401, "a projection on demand without the key"
    r = c.get(f"{url}?population=nan", headers=KEY)
    # A code the interface translates, and the old sentence beside it (WP-25, A6-26).
    detail = r.json()["detail"]
    assert r.status_code == 422 and detail["code"] == "seir_out_of_range", r.text
    assert detail["params"]["name"] == "population" and "population" in detail["message"]
    assert c.get(f"{url}?population=-5", headers=KEY).status_code == 422
    assert c.get(f"{url}?population=1000&initial_infected=5000", headers=KEY).status_code == 422
    assert c.post(url, json={"days": 30}).status_code == 401
    assert c.post(url, headers=KEY, json={"overrides": {"r0": {"value": -2}}}).status_code == 422
    assert c.get(f"{url}?refresh=true").status_code == 401, "refresh rewrites the shared cache"
    assert c.get(url).status_code == 200, "the default projection stays open"


def test_an_ensemble_that_fails_is_a_422(db_conn, monkeypatch, engine):
    import demo_seed
    sid = "usr-wp12-seir-422"
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, variables_json) VALUES (%s, %s)",
                    (sid, json.dumps(demo_seed.demo_variables_json())))

    def _boom(*a, **k):
        raise ValueError("SEIR ensemble: aucune trajectoire valide")

    monkeypatch.setattr(sm, "simulate_ensemble", _boom)
    try:
        r = _client().post(f"/scenarios/{sid}/seir/projection", headers=KEY, json={"days": 30})
        assert r.status_code == 422, r.text
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (sid,))


# ── A8-20, A8-33: one status table; the spec editor follows the spec ─────────

def _page() -> str:
    return scenario_page_source()


def test_one_status_table_and_an_unknown_status_is_never_green():
    src = _page()
    assert "STATUS_COLORS" not in src and "_DASH_STATUS" not in src
    # One status card since delivery 1 (the dashboard; the "live status" card that repeated
    # its value is gone), and it reads the status through the one table.
    assert src.count("modelStatus(monitor?.status_color)") >= 1
    assert "scenarioDetail.model.liveStatus" not in src
    assert '? (color as ModelStatus) : "unavailable"' in src


def test_the_spec_editor_is_keyed_on_the_spec_version():
    src = _page()
    i = src.index("<SpecEditor ")
    assert "key={`spec-${modelSpec.version" in src[i:i + 200]


def test_the_demo_gets_no_empty_warning_box():
    """r0_source "demo" is neither typed nor assumed, and the demo banner already says
    where it comes from. The second banner opened on any source but "literature" and had
    no sentence for "demo": an empty gold box under the demo's explanation. It now opens
    on what it has to say."""
    src = _page()
    assert 'notSourced = r0Source !== "literature"' not in src
    assert 'const notSourced = r0Note !== "" || assumed.length > 0;' in src
    i = src.index("const r0Note =")
    note = src[i:src.index("const notSourced =", i)]
    assert note.count('t("scenarioDetail.seirTab.') == 2 and '"demo"' not in note
    # The separator before the assumed parameters follows the sentence actually written.
    assert '{r0Note !== "" ? " " : ""}' in src
    assert '{r0Source !== "literature" || proj.forced === true ? " " : ""}' not in src
