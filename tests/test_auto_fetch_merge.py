"""Auto-fetch must ADD public covariates to the user's data, not replace it.

Regression guard for a silent data-loss bug: a connector can never supply the variable
being predicted - that comes from the user's own data (ED visits, incoming calls). But
auto-fetch deactivated the uploaded dataset and activated the covariates-only frame it
had just assembled, so the scenario lost its outcome column. Worse, the validation report
was computed on the assembled columns alone, so the response said
`still_needed_user_columns: []` - "nothing is missing" - while the required outcome was
gone. Silent, and wrong in the direction that hides itself.

Needs Postgres; skips cleanly without it.
"""
import json
import uuid

import pytest

pytest.importorskip("pandas")
pytest.importorskip("fastapi")

from conftest import WRITE_HEADERS


def _spec():
    return {
        "schema": "model_spec/1.0",
        "outcome": {"name": "ED visits", "machine_name": "ed_visits",
                    "task_type": "regression"},
        "features": [{"name": "Mean temperature", "machine_name": "temp_mean",
                      "source": "public_api"}],
        "algorithm": {"family": "random_forest", "metric": "r2"},
        "data_template": {
            "target_column": "ed_visits", "datetime_column": "date",
            "columns": [
                {"name": "date", "role": "datetime", "dtype": "datetime",
                 "required": True, "source": "user"},
                {"name": "ed_visits", "role": "outcome", "dtype": "float",
                 "required": True, "source": "user"},
                {"name": "temp_mean", "role": "feature", "dtype": "float",
                 "required": True, "source": "public_api"},
            ],
        },
    }


@pytest.fixture()
def client_and_scenario(tmp_path, monkeypatch):
    """A TestClient plus a scenario whose model_spec is persisted, or skip."""
    import main
    from conftest import patch_app
    from sqlalchemy import text
    from fastapi.testclient import TestClient

    # Datasets are written under MODEL_DATA_DIR, which defaults to /home/ubuntu/... -
    # a path that does not exist on a CI runner and that the runner user cannot create.
    # Point it at the test's own temp directory so this exercises the code, not the
    # filesystem layout of one particular machine.
    patch_app(monkeypatch, "MODEL_DATA_DIR", tmp_path / "uploads")

    sid = f"usr-{uuid.uuid4().hex[:12]}"
    try:
        with main.engine.begin() as c:
            c.execute(text(
                "INSERT INTO scenario_settings (scenario_id, variables_json) "
                "VALUES (:s, CAST(:v AS JSONB)) ON CONFLICT (scenario_id) DO UPDATE "
                "SET variables_json = EXCLUDED.variables_json"),
                {"s": sid, "v": json.dumps({"model_spec": _spec()})})
    except Exception as e:
        pytest.skip(f"no reachable database: {e}")
    try:
        yield TestClient(main.app), sid, main
    finally:
        try:
            with main.engine.begin() as c:
                c.execute(text("DELETE FROM scenario_model_dataset WHERE scenario_id = :s"),
                          {"s": sid})
                c.execute(text("DELETE FROM scenario_settings WHERE scenario_id = :s"),
                          {"s": sid})
        except Exception:
            pass


def _active_columns(main, sid):
    from sqlalchemy import text
    with main.engine.begin() as c:
        row = c.execute(text(
            "SELECT columns_json FROM scenario_model_dataset "
            "WHERE scenario_id = :s AND is_active = TRUE"), {"s": sid}).mappings().first()
    return list(row["columns_json"]) if row else None


def test_auto_fetch_preserves_the_users_uploaded_outcome(client_and_scenario, monkeypatch):
    import data_connectors

    cl, sid, main = client_and_scenario
    key = WRITE_HEADERS

    # The user uploads their own outcome - no connector can produce this column.
    csv = "date,ed_visits\n" + "\n".join(f"2024-01-{d:02d},{100 + d}" for d in range(1, 29))
    up = cl.post(f"/scenarios/{sid}/model/data", headers=key,
                 files={"file": ("mine.csv", csv, "text/csv")})
    assert up.status_code == 200, up.text
    assert _active_columns(main, sid) == ["date", "ed_visits"]

    # A connector supplies only the covariate.
    monkeypatch.setattr(data_connectors, "fetch_series", lambda cid, params: [
        {"date": f"2024-01-{d:02d}", "temp_mean": 5.0 + d * 0.1} for d in range(1, 29)])

    r = cl.post(f"/scenarios/{sid}/model/data/auto-fetch", headers=key, json={
        "start_date": "2024-01-01", "end_date": "2024-01-28", "frequency": "D",
        "mappings": [{"template_column": "temp_mean",
                      "connector_id": "open-meteo-weather",
                      "connector_variable": "temp_mean"}]})
    assert r.status_code == 200, r.text
    body = r.json()

    cols = _active_columns(main, sid)
    assert "ed_visits" in cols, (
        f"auto-fetch destroyed the user's outcome column; active dataset is {cols}")
    assert "temp_mean" in cols, "the fetched covariate should have been added"
    assert body["merged_from_dataset_id"] is not None
    assert "ed_visits" in body["preserved_columns"]


def test_all_seir_scenario_needs_no_explicit_mappings(client_and_scenario, monkeypatch):
    """A template whose columns are all SEIR-derived was rejected at the door.

    `mappings` carried min_length=1, so the request 422'd before reaching the code that
    auto-adds a mapping for every source="seir" column.
    """
    import data_connectors
    from sqlalchemy import text

    cl, sid, main = client_and_scenario
    key = WRITE_HEADERS

    spec = _spec()
    spec["data_template"]["columns"] = [
        {"name": "date", "role": "datetime", "dtype": "datetime",
         "required": True, "source": "user"},
        {"name": "seir_incidence", "role": "feature", "dtype": "float",
         "required": True, "source": "seir", "seir_column": "seir_incidence"},
    ]
    spec["data_template"]["target_column"] = "seir_incidence"
    with main.engine.begin() as c:
        c.execute(text("UPDATE scenario_settings SET variables_json = CAST(:v AS JSONB) "
                       "WHERE scenario_id = :s"),
                  {"s": sid, "v": json.dumps({"model_spec": spec})})

    monkeypatch.setattr(data_connectors, "fetch_series", lambda cid, params: [
        {"date": f"2024-01-{d:02d}", "seir_incidence": float(d)} for d in range(1, 29)])

    r = cl.post(f"/scenarios/{sid}/model/data/auto-fetch", headers=key, json={
        "start_date": "2024-01-01", "end_date": "2024-01-28", "frequency": "D",
        "mappings": []})
    assert r.status_code == 200, f"the all-SEIR case must be accepted: {r.status_code} {r.text}"
    assert "seir_incidence" in _active_columns(main, sid)


def test_nothing_to_fetch_is_an_explicit_error(client_and_scenario):
    """No mappings AND no SEIR columns is a real error, not a silent empty fetch."""
    from sqlalchemy import text

    cl, sid, main = client_and_scenario
    key = WRITE_HEADERS

    spec = _spec()
    spec["data_template"]["columns"] = [
        {"name": "date", "role": "datetime", "dtype": "datetime",
         "required": True, "source": "user"},
        {"name": "ed_visits", "role": "outcome", "dtype": "float",
         "required": True, "source": "user"},
    ]
    with main.engine.begin() as c:
        c.execute(text("UPDATE scenario_settings SET variables_json = CAST(:v AS JSONB) "
                       "WHERE scenario_id = :s"),
                  {"s": sid, "v": json.dumps({"model_spec": spec})})

    r = cl.post(f"/scenarios/{sid}/model/data/auto-fetch", headers=key, json={
        "start_date": "2024-01-01", "end_date": "2024-01-28", "mappings": []})
    assert r.status_code == 422
    assert "Nothing to fetch" in r.text
    r = cl.post(f"/scenarios/{sid}/model/data/auto-fetch", headers={**key, "X-LiteRev-Lang": "fr"},
                json={"start_date": "2024-01-01", "end_date": "2024-01-28", "mappings": []})
    assert r.status_code == 422 and "Rien à récupérer" in r.text


def test_an_unknown_frequency_is_refused_by_name(client_and_scenario, monkeypatch):
    """A6-25: a frequency the resampler does not know made every series fail in silence,
    and the answer said "no data" with empty `fetch_errors`. It is refused up front."""
    import data_connectors

    cl, sid, main = client_and_scenario
    key = WRITE_HEADERS
    monkeypatch.setattr(data_connectors, "fetch_series",
                        lambda cid, params: pytest.fail("fetched with a frequency it cannot use"))
    r = cl.post(f"/scenarios/{sid}/model/data/auto-fetch", headers=key, json={
        "start_date": "2024-01-01", "end_date": "2024-01-28", "frequency": "fortnightly",
        "mappings": [{"template_column": "temp_mean", "connector_id": "open-meteo-weather",
                      "connector_variable": "temp_mean"}]})
    assert r.status_code == 422 and "frequency" in r.text
    for ok in main.AUTO_FETCH_FREQUENCIES:
        assert ok in ("D", "W", "MS")


def test_the_outcome_is_kept_when_the_template_has_no_date_column(client_and_scenario, monkeypatch):
    """A6-25: without a datetime column in the template, the merge was skipped and the
    user's outcome replaced by the covariates alone. The connectors' `date` is the key."""
    import data_connectors
    from sqlalchemy import text

    cl, sid, main = client_and_scenario
    key = WRITE_HEADERS
    spec = _spec()
    spec["data_template"]["datetime_column"] = None
    spec["data_template"]["columns"] = [c for c in spec["data_template"]["columns"] if c["name"] != "date"]
    with main.engine.begin() as c:
        c.execute(text("UPDATE scenario_settings SET variables_json = CAST(:v AS JSONB) "
                       "WHERE scenario_id = :s"), {"s": sid, "v": json.dumps({"model_spec": spec})})
    csv = "Date,ed_visits\n" + "\n".join(f"2024-01-{d:02d},{100 + d}" for d in range(1, 29))
    up = cl.post(f"/scenarios/{sid}/model/data", headers=key, files={"file": ("mine.csv", csv, "text/csv")})
    assert up.status_code == 200, up.text
    monkeypatch.setattr(data_connectors, "fetch_series", lambda cid, params: [
        {"date": f"2024-01-{d:02d}", "temp_mean": 5.0 + d * 0.1} for d in range(1, 29)])
    r = cl.post(f"/scenarios/{sid}/model/data/auto-fetch", headers=key, json={
        "start_date": "2024-01-01", "end_date": "2024-01-28", "frequency": "D",
        "mappings": [{"template_column": "temp_mean", "connector_id": "open-meteo-weather",
                      "connector_variable": "temp_mean"}]})
    assert r.status_code == 200, r.text
    cols = _active_columns(main, sid)
    assert "ed_visits" in cols and "temp_mean" in cols, cols
    assert "ed_visits" in r.json()["preserved_columns"]


def test_an_upload_refusal_speaks_the_interface_language(client_and_scenario):
    """A6-26: the upload's refusals were French whatever the interface; the screen shows
    them as they come."""
    cl, sid, main = client_and_scenario
    key = WRITE_HEADERS
    r = cl.post(f"/scenarios/{sid}/model/data?lang=en", headers=key,
                files={"file": ("notes.txt", "x", "text/plain")})
    assert r.status_code == 400 and r.json()["detail"].startswith("Only CSV and Excel")
    r = cl.post(f"/scenarios/{sid}/model/data", headers=key,
                files={"file": ("notes.txt", "x", "text/plain")})
    assert r.status_code == 400 and r.json()["detail"].startswith("Seuls les fichiers")
    r = cl.post("/scenarios/usr-wp12-no-spec/model/data?lang=en", headers=key,
                files={"file": ("a.csv", "a\n1\n", "text/csv")})
    assert r.status_code == 400 and r.json()["detail"].startswith("No model specification")
