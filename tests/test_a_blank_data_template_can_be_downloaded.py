"""A blank data template can be downloaded, and once filled it passes the upload's check.

The upload wants the headers of the spec's `data_template` exactly, and nothing could be
downloaded: the screen listed the columns, a user retyped them, and a typo was a missing
column. `GET /scenarios/{id}/model/data/template?format=csv|xlsx` gives the headers and what
each column is (a block of # lines above the CSV header, a second Excel sheet). These tests
download it, fill a few rows under the header, and upload it.
"""
import csv
import io
import json
import uuid

import pytest

pytest.importorskip("pandas")
pytest.importorskip("fastapi")

from conftest import WRITE_HEADERS


def _variables():
    return {
        "primary_outcome": {"name": "Emergency visits", "machine_name": "ed_visits",
                            "definition": "Visits to the emergency department in the week.",
                            "measurement": "Counted at triage.", "unit": "visits / week"},
        "predictor_variables": [
            {"name": "Influenza positivity", "machine_name": "flu_positivity",
             "definition": "=Share of positive influenza tests", "unit": "%"},
            {"name": "Mean temperature", "machine_name": "temp_mean",
             "definition": "Weekly mean of the daily temperature.", "unit": "°C"},
        ],
        "model_spec": {
            "schema": "model_spec/1.0",
            "outcome": {"name": "Emergency visits", "machine_name": "ed_visits", "task_type": "regression"},
            "features": [{"name": "Influenza positivity", "machine_name": "flu_positivity", "dtype": "float"},
                         {"name": "Mean temperature", "machine_name": "temp_mean", "dtype": "float",
                          "source": "public_api"}],
            "algorithm": {"family": "random_forest", "metric": "rmse"},
            "data_template": {
                "target_column": "ed_visits",
                "columns": [
                    {"name": "week", "role": "datetime", "dtype": "datetime", "required": True, "source": "user"},
                    {"name": "ed_visits", "role": "outcome", "dtype": "float", "required": True,
                     "source": "user", "description": "Emergency visits"},
                    {"name": "flu_positivity", "role": "feature", "dtype": "float", "required": True,
                     "source": "user", "description": "Influenza positivity"},
                    {"name": "temp_mean", "role": "feature", "dtype": "float", "required": False,
                     "source": "public_api", "public_provider": "open-meteo", "description": "Mean temperature"},
                ],
            },
        },
    }


HEADERS = ["week", "ed_visits", "flu_positivity", "temp_mean"]


@pytest.fixture()
def scenario(tmp_path, monkeypatch):
    import main
    from conftest import patch_app
    from fastapi.testclient import TestClient
    from sqlalchemy import text

    patch_app(monkeypatch, "MODEL_DATA_DIR", tmp_path / "uploads")
    sid = f"usr-tpl-{uuid.uuid4().hex[:10]}"
    try:
        with main.engine.begin() as c:
            c.execute(text("INSERT INTO scenario_settings (scenario_id, variables_json) "
                           "VALUES (:s, CAST(:v AS JSONB))"), {"s": sid, "v": json.dumps(_variables())})
    except Exception as e:
        pytest.skip(f"no reachable database: {e}")
    yield TestClient(main.app), sid
    with main.engine.begin() as c:
        c.execute(text("DELETE FROM scenario_model_dataset WHERE scenario_id = :s"), {"s": sid})
        c.execute(text("DELETE FROM scenario_settings WHERE scenario_id = :s"), {"s": sid})


def _rows(n=24):
    return [[f"2024-{1 + w // 4:02d}-{1 + 7 * (w % 4):02d}", 100 + w, round(0.05 + w / 100, 3), 4.5 + w / 10]
            for w in range(n)]


def _passes(validation):
    assert validation["target_present"] is True
    assert validation["extra_columns"] == [] and validation["renamed"] == []
    assert validation["missing_required"] == [] and validation["missing_user"] == []
    assert validation["n_features_present"] == validation["n_features_total"] == 2
    assert validation["readiness"]["can_train"] is True, validation["readiness"]


def test_the_csv_template_filled_under_its_header_passes_the_upload(scenario):
    cl, sid = scenario
    r = cl.get(f"/scenarios/{sid}/model/data/template?format=csv", headers=WRITE_HEADERS)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert f'data_template_{sid}.csv' in r.headers["content-disposition"]
    body = r.content.decode("utf-8-sig")
    lines = body.splitlines()
    block = [ln for ln in lines if ln.lstrip('"').startswith("#")]
    header = next(ln for ln in lines if not ln.lstrip('"').startswith("#"))
    assert header.split(",") == HEADERS                       # exactly the template's
    # Each column is described: its role, its unit and its meaning from the variables' detail.
    text = "\n".join(block)
    assert "ed_visits: outcome (predicted), required" in text and "visits / week" in text
    assert "Visits to the emergency department in the week. Counted at triage." in text
    assert "temp_mean" in text and "open-meteo" in text and "°C" in text
    # Filled as a user would: rows under the header, the block left in place.
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(_rows())
    filled = body + out.getvalue()
    up = cl.post(f"/scenarios/{sid}/model/data?auto_train=false", headers=WRITE_HEADERS,
                 files={"file": ("filled.csv", filled.encode("utf-8"), "text/csv")})
    assert up.status_code == 200, up.text
    assert up.json()["n_rows"] == 24 and up.json()["n_cols"] == 4
    _passes(up.json()["validation"])


def test_a_definition_written_over_several_lines_keeps_the_template_readable(scenario):
    """A newline inside a column's meaning or label made its # cell a multi-line quoted one:
    its second line did not start with #, and the upload took it for the header. Each note
    is one physical line now, whatever whitespace its text holds."""
    import main
    from sqlalchemy import text
    cl, sid = scenario
    variables = _variables()
    variables["primary_outcome"]["definition"] = "Visits to the emergency department,\nin the week.\r\n\tAll ages."
    variables["predictor_variables"][0]["name"] = "Influenza\npositivity"
    with main.engine.begin() as c:
        c.execute(text("UPDATE scenario_settings SET variables_json = CAST(:v AS JSONB) WHERE scenario_id = :s"),
                  {"s": sid, "v": json.dumps(variables)})
    r = cl.get(f"/scenarios/{sid}/model/data/template?format=csv", headers=WRITE_HEADERS)
    assert r.status_code == 200, r.text
    body = r.content.decode("utf-8-sig")
    lines = body.splitlines()
    header_at = lines.index(",".join(HEADERS))
    # Every line above the header is a note, on its own line, and the definition is whole.
    assert all(ln.lstrip('"').startswith("#") for ln in lines[:header_at])
    assert "Visits to the emergency department, in the week. All ages. Counted at triage." in body
    assert "Influenza positivity" in body
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(_rows())
    up = cl.post(f"/scenarios/{sid}/model/data?auto_train=false", headers=WRITE_HEADERS,
                 files={"file": ("filled.csv", (body + out.getvalue()).encode("utf-8"), "text/csv")})
    assert up.status_code == 200, up.text
    assert up.json()["n_rows"] == 24 and up.json()["n_cols"] == 4
    _passes(up.json()["validation"])


def test_the_excel_template_filled_on_its_first_sheet_passes_the_upload(scenario):
    openpyxl = pytest.importorskip("openpyxl")
    cl, sid = scenario
    r = cl.get(f"/scenarios/{sid}/model/data/template?format=xlsx&lang=fr", headers=WRITE_HEADERS)
    assert r.status_code == 200, r.text
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    data, doc = wb.worksheets
    assert [c.value for c in data[1]] == HEADERS and data.max_row == 1
    assert doc.title == "colonnes"
    described = {doc.cell(row=i, column=1).value: [c.value for c in doc[i]] for i in range(5, doc.max_row + 1)}
    assert list(described) == HEADERS
    assert described["flu_positivity"][5] == "%"
    # A definition that starts with "=" stays text, never a formula.
    cell = doc.cell(row=7, column=7)
    assert cell.value == "=Share of positive influenza tests" and cell.data_type == "s"
    for row in _rows():
        data.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    up = cl.post(f"/scenarios/{sid}/model/data?auto_train=false", headers=WRITE_HEADERS,
                 files={"file": ("filled.xlsx", buf.getvalue(),
                                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert up.status_code == 200, up.text
    _passes(up.json()["validation"])


def test_without_a_template_or_a_key_nothing_is_served(scenario):
    import main
    from sqlalchemy import text
    cl, sid = scenario
    assert cl.get(f"/scenarios/{sid}/model/data/template").status_code == 401
    assert cl.get(f"/scenarios/{sid}/model/data/template?format=json", headers=WRITE_HEADERS).status_code == 422
    with main.engine.begin() as c:
        c.execute(text("UPDATE scenario_settings SET variables_json = '{}'::jsonb WHERE scenario_id = :s"),
                  {"s": sid})
    r = cl.get(f"/scenarios/{sid}/model/data/template", headers=WRITE_HEADERS)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "no_data_template"


def test_the_upload_reads_past_the_block_however_a_spreadsheet_saved_it():
    from api.model_data import without_leading_comments
    saved = ('﻿"# a note, with a comma"\r\n# another,,,\r\n\r\n'
             'week,ed_visits\r\n2024-01-01,3\r\n').encode("utf-8")
    assert without_leading_comments(saved) == b"week,ed_visits\r\n2024-01-01,3\r\n"
    latin = "# résumé des colonnes\nweek,ed_visits\n".encode("cp1252")
    assert without_leading_comments(latin) == b"week,ed_visits\n"
    plain = b"week,ed_visits\n2024-01-01,#3\n"
    assert without_leading_comments(plain) is plain              # untouched without a block
