"""Tests for model_export.build_model_xlsx - the Excel export of a model bundle.

Skips cleanly where openpyxl isn't installed (it is a runtime dep in requirements.txt).
"""
import io

import pytest

pytest.importorskip("openpyxl")
from openpyxl import load_workbook

import model_export


def _bundle():
    return {
        "model_spec": {
            "outcome": {"name": "Influenza-A activity", "machine_name": "flu_a_load",
                        "task_type": "regression", "unit": "gc/day", "source": "public_api",
                        "provenance": [11, 22]},
            "features": [
                {"name": "RSV activity", "machine_name": "rsv_load", "dtype": "float",
                 "source": "public_api", "importance": "medium", "provenance": [33]},
                {"name": "Season (cos)", "machine_name": "season_cos", "dtype": "float",
                 "source": "user", "importance": "high"},
            ],
        },
        "dataset": {
            "columns": ["date", "flu_a_load", "rsv_load", "season_cos"],
            "rows": [
                {"date": "2023-01-30", "flu_a_load": 541443.9, "rsv_load": 2.0e7, "season_cos": 0.55},
                {"date": "2023-02-06", "flu_a_load": 2888804.8, "rsv_load": 2.4e7, "season_cos": 0.64},
            ],
        },
        "runs": [{"run_id": 1, "is_active": True, "family": "random_forest",
                  "task_type": "regression", "metric": "r2",
                  "metrics": {"r2": 0.51, "rmse": 8.3e6},
                  "hyperparameters": {"n_estimators": 387, "max_depth": 13},
                  "trained_at": "2026-07-31T10:00:00Z"}],
    }


def test_xlsx_has_all_sheets_with_values_and_outcome():
    wb = load_workbook(io.BytesIO(model_export.build_model_xlsx(_bundle())))
    assert wb.sheetnames == ["Variables", "Dataset", "Model runs", "SEIR parameters"]

    variables = wb["Variables"]
    assert [c.value for c in variables[1]][:3] == ["role", "name", "machine_name"]
    # outcome first, then features; provenance ids joined
    assert [variables[2][0].value, variables[2][2].value, variables[2][7].value] == ["outcome", "flu_a_load", "11, 22"]
    assert variables[3][0].value == "feature" and variables[3][2].value == "rsv_load"

    dataset = wb["Dataset"]
    assert [c.value for c in dataset[1]] == ["date", "flu_a_load", "rsv_load", "season_cos"]  # every variable + outcome
    assert dataset[2][1].value == 541443.9                     # a real value round-trips
    assert dataset.max_row == 3                                 # header + 2 observations

    runs = wb["Model runs"]
    assert runs[2][2].value == "random_forest"
    assert "n_estimators" in runs[2][6].value                  # hyperparameters serialised


def test_xlsx_handles_empty_bundle_without_crashing():
    wb = load_workbook(io.BytesIO(model_export.build_model_xlsx({})))
    assert wb.sheetnames == ["Variables", "Dataset", "Model runs", "SEIR parameters"]
    assert wb["Dataset"].cell(row=1, column=1).value.startswith("(no dataset")


def test_xlsx_includes_the_seir_block_with_provenance():
    """The epidemiological parameters used to be dropped from the export entirely."""
    b = _bundle()
    b["model_spec"]["epidemic_parameters"] = {
        "applicable": True, "disease": "Influenza (seasonal)",
        "params": {
            "r0": {"value": 1.3, "ci_low": 1.2, "ci_high": 1.4, "unit": "",
                   "n_studies": 4, "provenance": [11, 22]},
            "cfr": {"value": 0.001, "unit": "proportion", "n_studies": 2,
                    "provenance": [33], "overridden": True},
        },
    }
    ws = load_workbook(io.BytesIO(model_export.build_model_xlsx(b)))["SEIR parameters"]
    rows = {r[0].value: r for r in ws.iter_rows(min_row=2) if r[0].value}
    assert [c.value for c in ws[1]][:4] == ["parameter", "value", "ci_low", "ci_high"]
    assert rows["r0"][1].value == 1.3 and rows["r0"][6].value == "11, 22"
    assert rows["cfr"][7].value == "yes"          # user override is flagged
    assert rows["disease"][1].value == "Influenza (seasonal)"


def test_xlsx_seir_sheet_says_so_when_there_is_no_seir_model():
    ws = load_workbook(io.BytesIO(model_export.build_model_xlsx(_bundle())))["SEIR parameters"]
    assert "no SEIR model" in str(ws.cell(row=2, column=1).value)


# ── WP-19 (audit A6-15): the dataset is capped, said so, and read once ───────
SID = "usr-model-export-cap"


def _seed_dataset(db_conn, tmp_path, n_rows):
    import pandas as pd

    import main
    path = tmp_path / "data.csv"
    pd.DataFrame({"date": [f"2024-01-{1 + i % 28:02d}" for i in range(n_rows)],
                  "cases": list(range(n_rows)), "temp": [0.5] * n_rows}).to_csv(path, index=False)
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("DELETE FROM scenario_model_dataset WHERE scenario_id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, created_at, updated_at) VALUES "
                    "(%s, 'Model export', 'q', NOW(), NOW()) ON CONFLICT (id) DO NOTHING", (SID,))
        cur.execute("INSERT INTO scenario_model_dataset (scenario_id, filename, stored_path, n_rows, n_cols, "
                    "columns_json, is_active) VALUES (%s, 'data.csv', %s, %s, 3, %s, TRUE)",
                    (SID, str(path), n_rows, '["date", "cases", "temp"]'))


def _cleanup(db_conn):
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_model_dataset WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


def test_the_export_carries_the_first_rows_and_says_it_was_cut(db_conn, tmp_path, monkeypatch):
    """A dataset holds up to 500,000 rows; the export carries MODEL_EXPORT_MAX_ROWS of them
    and says so in the JSON, the headers and the workbook. The file is read once, and the
    monitor scores the frame it was handed."""
    import json

    import pandas as pd
    from fastapi.testclient import TestClient

    import main
    from api import model_training as M

    _seed_dataset(db_conn, tmp_path, 130)
    monkeypatch.setattr(M, "MODEL_EXPORT_MAX_ROWS", 100)
    reads = []
    real_read = pd.read_csv
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: reads.append(a[0]) or real_read(*a, **k))
    handed = []
    real_monitor = M._monitor_model
    monkeypatch.setattr(M, "_monitor_model", lambda sid, window=7, lang=None, frame=None: (
        handed.append(frame) or real_monitor(sid, window, lang, frame=frame)))
    client = TestClient(main.app)
    key = {"X-API-Key": "test-write-key"}
    try:
        r = client.get(f"/scenarios/{SID}/model/export", headers=key)
        assert r.status_code == 200, r.text
        ds = json.loads(r.text)["dataset"]
        assert len(ds["rows"]) == 100 and ds["rows"][0] == {"date": "2024-01-01", "cases": 0, "temp": 0.5}
        assert ds["rows_truncated"] is True and ds["n_rows_total"] == 130 and ds["n_rows_exported"] == 100
        assert r.headers["x-dataset-rows"] == "100" and r.headers["x-dataset-rows-total"] == "130"
        assert "100 premières lignes sur 130" in json.loads(r.text)["reproducibility_note"]
        assert len(reads) == 1 and handed and len(handed[0]) == 130, "read once, and the monitor got it"

        reads.clear()
        x = client.get(f"/scenarios/{SID}/model/export.xlsx", headers=key)
        assert x.status_code == 200 and x.headers["x-dataset-rows-total"] == "130"
        wb = load_workbook(io.BytesIO(x.content))
        assert wb.sheetnames == ["Variables", "Dataset (first 100 rows)", "Model runs", "SEIR parameters",
                                 "Export notes"]
        assert wb["Dataset (first 100 rows)"].max_row == 101
        assert "first 100 of 130 rows" in wb["Export notes"]["A2"].value
        assert len(reads) == 1

        # Under the cap: the whole dataset, flagged as such.
        monkeypatch.setattr(M, "MODEL_EXPORT_MAX_ROWS", 500)
        ds = json.loads(client.get(f"/scenarios/{SID}/model/export", headers=key).text)["dataset"]
        assert len(ds["rows"]) == 130 and ds["rows_truncated"] is False
        assert client.get(f"/scenarios/{SID}/model/export?include_data=false", headers=key).json()["dataset"].get("rows") is None
    finally:
        _cleanup(db_conn)


def test_a_prediction_request_is_bounded():
    from fastapi.testclient import TestClient

    import main
    from api import model_training as M
    r = TestClient(main.app).post(f"/scenarios/{SID}/model/predict", headers={"X-API-Key": "test-write-key"},
                                  json={"rows": [{"x": 1}] * (M.MODEL_PREDICT_MAX_ROWS + 1)})
    assert r.status_code == 413 and str(M.MODEL_PREDICT_MAX_ROWS) in r.json()["detail"]
