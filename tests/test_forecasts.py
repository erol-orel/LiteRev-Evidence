"""The forecast workspace, its first delivery (forecast phase F1, 16 November 2026).

What this file pins:

- the engine (forecast_engine.py), on synthetic seasons: a weekly series keeps its holes, the
  thresholds come from the seasons before, the seasonal baseline reads the same weeks of past
  seasons, a predictor is read only as far as it had published on the day of the forecast,
  the quantiles never cross, the weighted interval score cannot be lowered by widening the
  intervals, the lead time counts only warnings that time the onset, and the gate names the
  check that fails;
- the API (api/forecasts.py), on a real Postgres, every feed answered from memory: a
  forecast made from its template, its feeds fetched once a day and kept as versions, a run
  made once a day and read as it was made, what moved since the day before, the scores on
  past seasons and the verdict, the two gates of the statuses, a key that sees only its own
  forecasts, and the schedule that runs each forecast once a day under its lock.
"""
from __future__ import annotations

import hashlib
import math
import random
import re
from datetime import date, timedelta

import pytest

import forecast_engine as FE

DAY = date(2026, 11, 16)


# ── Synthetic seasons ────────────────────────────────────────────────────────

def _season_curve(d: date, seed: int = 7) -> float:
    """A winter epidemic each season, its peak week and height changing from one to the next."""
    s = FE.season_of(d)
    rng = random.Random(seed * 1000 + s)
    centre = date(s, 12, 20) + timedelta(days=rng.randint(-21, 28))
    height = rng.uniform(120, 320)
    weeks = (d - centre).days / 7
    return 4 + height * math.exp(-(weeks ** 2) / (2 * 3.2 ** 2))


def weekly_rows(start: date = date(2017, 1, 2), end: date = date(2026, 11, 2), noise: float = 0.12,
                column: str = "flu_cases") -> list[dict]:
    rng = random.Random(3)
    rows, d = [], start
    while d <= end:
        v = _season_curve(d) * (1 + rng.uniform(-noise, noise))
        rows.append({"date": d.isoformat(), column: round(v, 1), "flu_incidence": round(v / 5.1, 2),
                     "ili_incidence": round(20 + v / 3, 2), "complete": 1.0})
        d += timedelta(days=7)
    return rows


def daily_rows(start: date = date(2022, 2, 7), end: date = date(2026, 11, 2)) -> list[dict]:
    """Wastewater that leads the cases by two weeks."""
    rows, d = [], start
    while d <= end:
        lead = _season_curve(d + timedelta(days=14))
        rows.append({"date": d.isoformat(), "flu_a_load": lead * 1e9, "rsv_load": 5e10})
        d += timedelta(days=1)
    return rows


def weather_rows(start: date = date(2017, 1, 1), end: date = date(2026, 11, 10)) -> list[dict]:
    rows, d = [], start
    while d <= end:
        doy = d.timetuple().tm_yday
        rows.append({"date": d.isoformat(), "temp_mean": 10 - 9 * math.cos(2 * math.pi * (doy - 20) / 365),
                     "relative_humidity_mean": 75.0, "precip_sum": 1.0})
        d += timedelta(days=1)
    return rows


# ── The engine ───────────────────────────────────────────────────────────────

def test_a_weekly_series_keeps_its_holes_and_its_step():
    rows = [{"date": "2026-01-05", "v": 3}, {"date": "2026-01-19", "v": 5}, {"date": "2026-01-26", "v": None}]
    s = FE.series_from_rows(rows, "v")
    assert s.step_days == 7
    assert [d.isoformat() for d in s.dates] == ["2026-01-05", "2026-01-12", "2026-01-19"]
    assert s.values == [3.0, None, 5.0]
    assert s.last_observed() == 2 and s.period_end(2) == date(2026, 1, 25)


def test_thresholds_come_from_the_seasons_before_and_levels_read_them():
    s = FE.series_from_rows(weekly_rows(), "flu_cases")
    th = FE.history_thresholds(s, DAY)
    assert th is not None and 0 < th[0] < th[1]
    # Nothing of the season of DAY is read: a spike in it changes nothing.
    spiked = FE.series_from_rows([r if r["date"] < "2026-07-01" else {**r, "flu_cases": 9999}
                                  for r in weekly_rows()], "flu_cases")
    assert FE.history_thresholds(spiked, DAY) == th
    t = {"strained": 50.0, "critical": 100.0}
    assert [FE.alert_level(v, t) for v in (10, 50, 99, 100)] == ["normal", "strained", "strained", "critical"]
    assert FE.worst_level(["normal", None, "critical", "strained"]) == "critical"
    assert FE.service_thresholds(s, DAY, capacity=200)["source"] == "capacity"
    assert FE.service_thresholds(s, DAY, strained=1, critical=2)["source"] == "manual"
    assert FE.service_thresholds(s, DAY)["source"] == "history"


def test_the_seasonal_baseline_reads_the_same_weeks_of_past_seasons():
    s = FE.series_from_rows(weekly_rows(), "flu_cases")
    target = date(2026, 1, 12)
    q = FE.seasonal_baseline(s, target)
    vals = [v for d, v in zip(s.dates, s.values, strict=True)
            if any(abs((d - (target - timedelta(days=364 * k))).days) <= 7 for k in range(1, 6))]
    assert len(vals) >= 10
    assert q[0.1] <= q[0.5] <= q[0.9]
    assert min(vals) <= q[0.5] <= max(vals)
    assert FE.seasonal_baseline(FE.series_from_rows(weekly_rows(start=date(2025, 9, 1)), "flu_cases"),
                                target) is None


def test_a_predictor_is_read_only_as_far_as_it_had_published():
    t = FE.series_from_rows(weekly_rows(), "flu_cases")
    exo_rows = daily_rows()
    s = FE.Setup(target=t, exogenous={"ww": FE.series_from_rows(exo_rows, "flu_a_load", step_days=1)},
                 target_lag_days=8, exo_lags={"ww": 14})
    i = t.index_of(date(2025, 12, 1))
    before = FE.exogenous_features(s, i)
    # Whatever the wastewater says after the day it would have been read cannot move the feature.
    cutoff = s.as_of(i) - timedelta(days=14)
    later = [r if r["date"] <= cutoff.isoformat() else {**r, "flu_a_load": 1e15} for r in exo_rows]
    s2 = FE.Setup(target=t, exogenous={"ww": FE.series_from_rows(later, "flu_a_load", step_days=1)},
                  target_lag_days=8, exo_lags={"ww": 14})
    assert FE.exogenous_features(s2, i) == before
    assert s.n_steps == math.ceil((8 + 14) / 7)


def test_the_forecast_of_the_day_has_sorted_quantiles_levels_and_its_lineage():
    t = FE.series_from_rows(weekly_rows(), "flu_cases")
    setup = FE.Setup(target=t, exogenous={"ww": FE.series_from_rows(daily_rows(), "flu_a_load", step_days=1)},
                     target_lag_days=7, exo_lags={"ww": 14}, horizon_days=14)
    th = FE.service_thresholds(t, DAY)
    out = FE.forecast_service(setup, FE.CANDIDATE_BOOSTED, thresholds=th)
    assert out["state"] == "done"
    assert len(out["dates"]) == setup.n_steps == 3
    q = out["quantiles"]
    for k in range(3):
        col = [q[FE._q_key(x)][k] for x in FE.QUANTILES]
        assert col == sorted(col) and col[0] >= 0
    assert out["level_now"] in FE.LEVELS and out["level_high_end"] in FE.LEVELS
    assert out["model"]["candidate"] == FE.CANDIDATE_BOOSTED and out["model"]["trained_rows"] > 100
    assert out["model"]["features"][-2:] == ["ww__lvl", "ww__chg"]
    assert out["baseline"] is not None and out["phase"]["phase"] in range(1, 6)
    # Too little history for the model: the seasonal baseline stands in, and says so.
    short = FE.Setup(target=FE.series_from_rows(weekly_rows(start=date(2026, 9, 7)), "flu_cases"))
    assert FE.forecast_service(short, FE.CANDIDATE_BOOSTED)["state"] == "not_enough_history"


def test_the_interval_score_cannot_be_gamed_by_wide_intervals():
    sharp = {0.1: 90, 0.25: 95, 0.5: 100, 0.75: 105, 0.9: 110}
    wide = {0.1: 0, 0.25: 50, 0.5: 100, 0.75: 150, 0.9: 400}
    assert FE.wis(101, sharp) < FE.wis(101, wide)
    missed = {0.1: 10, 0.25: 12, 0.5: 15, 0.75: 18, 0.9: 20}
    assert FE.wis(101, missed) > FE.wis(101, sharp)


def test_the_lead_time_counts_only_warnings_that_time_the_onset():
    onset = 20
    # Warned three periods ahead, each forecast crossing at the onset: 21 days.
    assert FE.lead_time_days({17: 20, 18: 20, 19: 20}, onset, 7, 3) == 21
    # The forecast two periods ahead cried wolf too early (crossing at 16): the run stops there.
    assert FE.lead_time_days({17: 20, 18: 16, 19: 21}, onset, 7, 3) == 7
    # No warning the period before: no lead.
    assert FE.lead_time_days({17: 20, 18: 20, 19: None}, onset, 7, 3) == 0
    assert FE.lead_time_days({}, None, 7, 3) is None


def test_the_backtest_scores_each_season_and_the_gate_names_its_failed_check():
    t = FE.series_from_rows(weekly_rows(), "flu_cases")
    setup = FE.Setup(target=t, target_lag_days=7, horizon_days=14)
    res = FE.backtest(setup, seasons=3, candidates=(FE.CANDIDATE_PERSISTENCE, FE.CANDIDATE_BASELINE),
                      as_of=DAY)
    assert res["state"] == "done"
    assert [s["season"] for s in res["seasons"]] == ["2023-24", "2024-25", "2025-26"]
    for s in res["seasons"]:
        assert s["thresholds"]["source"] == "history" and s["onset"] is not None
        for c in (FE.CANDIDATE_PERSISTENCE, FE.CANDIDATE_BASELINE):
            sc = s["candidates"][c]
            assert sc["n"] > 20 and sc["wis"] > 0 and 0 <= sc["coverage_80"] <= 1
            assert sc["lead_time_days"] in (0, 7, 14, 21)
    assert res["best"] in (FE.CANDIDATE_PERSISTENCE, FE.CANDIDATE_BASELINE)
    g = res["gate"]
    assert set(g["checks"]) == {"wis", "high_end_coverage", "lead_time_days"}
    assert g["passed"] is all(c["passed"] for c in g["checks"].values())
    assert g["passed"] or g["reason"] in g["checks"]


def test_the_ensemble_averages_each_quantile_with_the_seasonal_baseline():
    model = {0.1: 10.0, 0.25: 20.0, 0.5: 30.0, 0.75: 40.0, 0.9: 50.0}
    base = {0.1: 30.0, 0.25: 40.0, 0.5: 50.0, 0.75: 60.0, 0.9: 90.0}
    assert FE.ensemble_point(model, base) == {0.1: 20.0, 0.25: 30.0, 0.5: 40.0, 0.75: 50.0, 0.9: 70.0}
    assert FE.ensemble_point(model, None) == model, "without enough past seasons, the model alone"
    odd = FE.ensemble_point({**model, 0.9: 0.0}, base)
    assert list(odd.values()) == sorted(odd.values()), "quantiles never cross"
    assert FE.CANDIDATE_ENSEMBLE in FE.CANDIDATES and FE.CANDIDATES[-1] == FE.CANDIDATE_BASELINE
    t = FE.series_from_rows(weekly_rows(), "flu_cases")
    setup = FE.Setup(target=t, target_lag_days=7, horizon_days=14)
    f = FE.forecast_service(setup, FE.CANDIDATE_ENSEMBLE, thresholds=FE.service_thresholds(t, DAY))
    assert f["model"]["candidate"] == FE.CANDIDATE_ENSEMBLE and f["model"]["features"]
    for k in range(len(f["dates"])):
        qs = [f["quantiles"][q][k] for q in ("0.1", "0.25", "0.5", "0.75", "0.9")]
        assert qs == sorted(qs)


def test_the_gate_needs_three_seasons_and_the_baseline():
    summary = {FE.CANDIDATE_BOOSTED: {"wis": 1.0, "high_end_coverage": 0.9, "lead_time_days": 14, "seasons": 2},
               FE.CANDIDATE_BASELINE: {"wis": 2.0, "high_end_coverage": 0.5, "lead_time_days": 7, "seasons": 2}}
    g = FE.gate(summary, FE.CANDIDATE_BOOSTED)
    assert g["passed"] is False and g["reason"] == "too_few_seasons"
    summary[FE.CANDIDATE_BOOSTED]["seasons"] = summary[FE.CANDIDATE_BASELINE]["seasons"] = 3
    assert FE.gate(summary, FE.CANDIDATE_BOOSTED)["passed"] is True
    summary[FE.CANDIDATE_BOOSTED]["lead_time_days"] = 0
    assert FE.gate(summary, FE.CANDIDATE_BOOSTED)["reason"] == "lead_time_days"
    assert FE.gate({FE.CANDIDATE_BOOSTED: {"wis": 1.0}}, FE.CANDIDATE_BOOSTED)["reason"] == "no_comparison"


# ── The API ──────────────────────────────────────────────────────────────────

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")


@pytest.fixture
def feeds(monkeypatch):
    """Every connector answered from memory; `feeds.calls` counts the fetches, and
    `feeds.extra_week` adds one more week of cases (new data)."""
    import data_connectors

    class Box:
        calls: list[str] = []
        extra_week = False

    def fake(cid, params):
        Box.calls.append(cid)
        if cid == "foph-influenza-cases":
            end = date(2026, 11, 9) if Box.extra_week else date(2026, 11, 2)
            return weekly_rows(end=end)
        if cid == "foph-ili-consultations":
            return weekly_rows()
        if cid == "foph-respiratory-wastewater":
            return daily_rows()
        if cid == "open-meteo-weather":
            return weather_rows()
        if cid == "open-meteo-forecast":
            return weather_rows(start=DAY, end=DAY + timedelta(days=15))
        raise KeyError(cid)

    Box.calls = []
    monkeypatch.setattr(data_connectors, "fetch_series", fake)
    from api import forecasts as F
    monkeypatch.setattr(F, "FORECAST_BACKTEST_CANDIDATES", (FE.CANDIDATE_PERSISTENCE, FE.CANDIDATE_BASELINE))
    F._fc_rows_cache.clear()
    return Box


@pytest.fixture
def client(db_conn):
    from fastapi.testclient import TestClient

    import main
    return TestClient(main.app)


KEY = {"X-API-Key": "test-write-key"}


def _new(client) -> dict:
    r = client.post("/forecasts", json={"template": "geneva-respiratory"}, headers=KEY)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_forecast_starts_from_its_template_in_development(client, feeds):
    fc = _new(client)
    assert fc["id"].startswith("fc-") and fc["status"] == "development" and fc["horizon_days"] == 14
    assert [f["key"] for f in fc["feeds"]] == ["flu_cases", "ili", "wastewater", "weather", "weather_forecast"]
    services = {s["key"]: s for s in fc["services"]}
    assert set(services) == {"flu_cases", "ili", "calls_144", "ed_visits", "beds"}
    assert services["calls_144"]["target"] is None, "the services' own counts await their data agreement"
    assert services["flu_cases"]["target"] == {"feed": "flu_cases", "column": "flu_cases"}
    assert fc["last_run"] is None and fc["last_backtest"] is None and fc["schedule"]["job"] == "forecasts"
    listed = client.get("/forecasts", headers=KEY).json()["forecasts"]
    assert [f["id"] for f in listed] == [fc["id"]]
    assert client.get("/forecast-templates", headers=KEY).json()["templates"][0]["id"] == "geneva-respiratory"
    assert client.post("/forecasts", json={"template": "nowhere"}, headers=KEY).status_code == 422


def test_a_feed_is_fetched_once_a_day_and_kept_as_versions(client, feeds):
    from api import forecasts as F
    fc = _new(client)
    spec = next(s for s in F.FORECAST_TEMPLATES["geneva-respiratory"]["feeds"] if s["key"] == "flu_cases")
    first = F.fc_refresh_feed(spec, DAY)
    assert first["state"] == "new" and first["version_id"] == first["fetch_id"]
    assert first["last_date"] == "2026-11-02" and first["rows"] > 400
    again = F.fc_refresh_feed(spec, DAY)
    assert again["fetch_id"] == first["fetch_id"] and feeds.calls.count("foph-influenza-cases") == 1
    same = F.fc_refresh_feed(spec, DAY, force=True)
    assert same["state"] == "unchanged" and same["version_id"] == first["version_id"]
    feeds.extra_week = True
    newer = F.fc_refresh_feed(spec, DAY + timedelta(days=1))
    assert newer["state"] == "new" and newer["version_id"] != first["version_id"]
    assert newer["last_date"] == "2026-11-09"
    # The weather keeps only the columns its spec names, and resolves "{today}".
    w = next(s for s in F.FORECAST_TEMPLATES["geneva-respiratory"]["feeds"] if s["key"] == "weather")
    fw = F.fc_refresh_feed(w, DAY)
    assert fw["columns"] == ["relative_humidity_mean", "temp_mean"]
    view = client.get(f"/forecasts/{fc['id']}/feeds", headers=KEY).json()["feeds"]
    cases = next(f for f in view if f["key"] == "flu_cases")
    assert cases["versions"] == 2 and [f["state"] for f in cases["fetches"]] == ["new", "unchanged", "new"]
    assert cases["current"]["last_date"] == "2026-11-09" and cases["gaps_last_year"]["step_days"] == 7


def test_a_failed_feed_is_kept_as_a_failed_fetch_without_its_key(client, feeds, monkeypatch):
    import data_connectors
    from api import forecasts as F

    def boom(cid, params):
        raise RuntimeError("HTTP 500 for https://example.org/x?api_key=SECRET123456")

    monkeypatch.setattr(data_connectors, "fetch_series", boom)
    got = F.fc_refresh_feed({"key": "x", "connector": "foph-influenza-cases", "params": {}}, DAY)
    assert got["state"] == "error" and "SECRET123456" not in got["error"] and got["version_id"] is None


def test_a_run_is_made_once_a_day_and_read_as_it_was_made(client, feeds, monkeypatch):
    from api import forecasts as F
    # "Today" is the test's day: the route's run of the day is DAY's, never the calendar's
    # (a run of the real date, made in a thread, raced the list of runs below).
    monkeypatch.setattr(F, "run_day", lambda *a, **k: DAY)
    fc = _new(client)
    made = F.fc_make_run(fc["id"], DAY, "manual")
    assert made["state"] == "done", made
    assert F.fc_make_run(fc["id"], DAY, "manual")["state"] == "existing"
    run = client.get(f"/forecasts/{fc['id']}/runs/{DAY.isoformat()}", headers=KEY).json()
    flu = run["services"]["flu_cases"]
    assert flu["state"] == "done" and flu["last_observed"]["date"] == "2026-11-02"
    # The week of 2 November ends on the 8th: four weeks ahead reach 30 November, DAY + 14.
    assert flu["dates"] == ["2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"]
    assert flu["thresholds"]["source"] == "history" and flu["level_now"] in FE.LEVELS
    assert flu["model"]["why"].startswith("default") and flu["model"]["candidate"] == FE.CANDIDATE_BOOSTED
    # Why this number: the version of every series it read.
    lin = flu["lineage"]
    assert lin["target"]["feed"] == "flu_cases" and lin["target"]["version_id"]
    assert {p["feed"] for p in lin["predictors"]} == {"ili", "wastewater", "weather"}
    assert all(p.get("version_id") for p in lin["predictors"])
    assert run["services"]["calls_144"]["state"] == "awaiting_data"
    assert run["inputs"]["weather_forecast"]["state"] == "new"
    assert run["changes"] == [] and run["level"] in FE.LEVELS
    # Made once: the route refuses a second run of the day.
    r = client.post(f"/forecasts/{fc['id']}/runs", headers=KEY)
    assert r.status_code == 409, r.text
    # The next day: the new week of cases is what moved.
    feeds.extra_week = True
    F.fc_make_run(fc["id"], DAY + timedelta(days=1), "worker")
    runs = client.get(f"/forecasts/{fc['id']}/runs", headers=KEY).json()["runs"]
    assert [r["run_day"] for r in runs] == ["2026-11-17", "2026-11-16"]
    kinds = {(c["kind"], c.get("feed")) for c in runs[0]["changes"]}
    assert ("new_data", "flu_cases") in kinds
    # The first run stays as it was made.
    again = client.get(f"/forecasts/{fc['id']}/runs/{DAY.isoformat()}", headers=KEY).json()
    assert again["services"]["flu_cases"]["quantiles"] == flu["quantiles"]


def test_the_scores_on_past_seasons_choose_the_model_and_feed_the_gate(client, feeds):
    from api import forecasts as F
    fc = _new(client)
    F.fc_refresh_feeds(F.fc_load(fc["id"], None), DAY)
    bt = F.fc_make_backtest(fc["id"], "manual", seasons=3, day=DAY)
    assert bt["state"] == "done", bt
    full = client.get(f"/forecasts/{fc['id']}/backtests/{bt['backtest_id']}", headers=KEY).json()
    flu = full["services"]["flu_cases"]
    assert len(flu["seasons"]) == 3 and flu["best"] in (FE.CANDIDATE_PERSISTENCE, FE.CANDIDATE_BASELINE)
    assert set(flu["summary"]) == {FE.CANDIDATE_PERSISTENCE, FE.CANDIDATE_BASELINE}
    assert "calls_144" not in full["services"], "a service waiting for its data is not scored"
    assert full["passed"] is bt["passed"]
    # The next run reads the best candidate of these scores.
    F.fc_make_run(fc["id"], DAY, "manual")
    run = client.get(f"/forecasts/{fc['id']}/runs/{DAY.isoformat()}", headers=KEY).json()
    assert run["services"]["flu_cases"]["model"]["candidate"] == flu["best"]
    assert run["services"]["flu_cases"]["model"]["backtest_id"] == bt["backtest_id"]
    detail = client.get(f"/forecasts/{fc['id']}", headers=KEY).json()
    assert detail["last_backtest"]["backtest_id"] == bt["backtest_id"]
    assert detail["last_run"]["run_day"] == DAY.isoformat()


def test_the_statuses_wait_for_their_gates(client, feeds, db_conn):
    fc = _new(client)
    url = f"/forecasts/{fc['id']}"
    r = client.patch(url, json={"status": "shadow"}, headers=KEY)
    assert r.status_code == 409 and "agreement" in r.json()["detail"]
    assert client.patch(url, json={"data_agreement_signed": True}, headers=KEY).json()["data_agreement_signed"]
    r = client.patch(url, json={"status": "shadow"}, headers=KEY)
    assert r.status_code == 409 and "baseline" in r.json()["detail"]
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO forecast_backtests (forecast_id, triggered_by, state, passed) "
                    "VALUES (%s, 'manual', 'done', TRUE)", (fc["id"],))
    assert client.patch(url, json={"status": "shadow"}, headers=KEY).json()["status"] == "shadow"
    r = client.patch(url, json={"status": "in_service"}, headers=KEY)
    assert r.status_code == 409 and "confirm" in r.json()["detail"]
    client.patch(url, json={"services_confirmed": True}, headers=KEY)
    assert client.patch(url, json={"status": "in_service"}, headers=KEY).json()["status"] == "in_service"
    assert client.patch(url, json={"status": "nowhere"}, headers=KEY).status_code == 422
    assert client.patch(url, json={"model": "magic"}, headers=KEY).status_code == 422
    assert client.patch(url, json={"horizon_days": 60}, headers=KEY).status_code == 422
    assert client.patch(url, json={"status": "archived"}, headers=KEY).json()["status"] == "archived"
    assert client.get("/forecasts", headers=KEY).json()["forecasts"] == []


def test_a_service_names_a_feed_of_its_forecast_and_both_thresholds(client, feeds):
    fc = _new(client)
    url = f"/forecasts/{fc['id']}/services/beds"
    ok = client.put(url, json={"label": "Beds", "unit": "beds", "capacity": 400}, headers=KEY)
    assert ok.status_code == 200 and next(s for s in ok.json()["services"] if s["key"] == "beds")["capacity"] == 400
    assert client.put(url, json={"label": "Beds", "target": {"feed": "nowhere", "column": "x"}},
                      headers=KEY).status_code == 422
    assert client.put(url, json={"label": "Beds", "strained": 10}, headers=KEY).status_code == 422
    assert client.put(url, json={"label": "Beds", "strained": 10, "critical": 5}, headers=KEY).status_code == 422
    assert client.delete(url, headers=KEY).status_code == 200
    assert client.delete(url, headers=KEY).status_code == 404


def test_a_key_sees_only_its_own_forecasts(client, feeds, db_conn, monkeypatch):
    from api import core as C
    a_key, b_key = "lrk_" + "F" * 43, "lrk_" + "G" * 43
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", "test-write-key")
    C.forget_access_cache()
    C.user_key_failures.clear()
    with db_conn.cursor() as cur:
        for uid, key, ro in (("usk-fc-a", a_key, False), ("usk-fc-b", b_key, False)):
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix, read_only) VALUES (%s, %s, %s, %s, %s)",
                        (uid, uid, hashlib.sha256(key.encode()).hexdigest(), key[:10], ro))
    try:
        a = client.post("/forecasts", json={}, headers={"X-API-Key": a_key})
        assert a.status_code == 200, a.text
        fid = a.json()["id"]
        assert client.get(f"/forecasts/{fid}", headers={"X-API-Key": a_key}).status_code == 200
        assert client.get(f"/forecasts/{fid}", headers={"X-API-Key": b_key}).status_code == 404
        assert client.patch(f"/forecasts/{fid}", json={"name": "x"}, headers={"X-API-Key": b_key}).status_code == 404
        assert client.get("/forecasts", headers={"X-API-Key": b_key}).json()["forecasts"] == []
        assert [f["id"] for f in client.get("/forecasts", headers=KEY).json()["forecasts"]] == [fid]
        assert client.get("/forecasts").status_code == 401
        with db_conn.cursor() as cur:
            cur.execute("UPDATE api_users SET read_only = TRUE WHERE id = 'usk-fc-b'")
        C.forget_access_cache()
        assert client.post("/forecasts", json={}, headers={"X-API-Key": b_key}).status_code == 403
    finally:
        C.forget_access_cache()


def test_the_schedule_runs_each_forecast_once_a_day(client, feeds, monkeypatch, db_conn):
    from api import scheduled_jobs as SJ
    fc = _new(client)
    monkeypatch.setenv("SCHEDULED_JOBS_ENABLED", "1")
    assert SJ.forecasts_day(DAY) is True
    assert SJ.forecasts_day(DAY) is True
    with db_conn.cursor() as cur:
        cur.execute("SELECT state, triggered_by, detail FROM scheduled_job_run WHERE job = 'forecasts' AND scenario_id = %s",
                    (fc["id"],))
        rows = cur.fetchall()
        cur.execute("SELECT COUNT(*) FROM forecast_runs WHERE forecast_id = %s", (fc["id"],))
        runs = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM forecast_backtests WHERE forecast_id = %s", (fc["id"],))
        scores = cur.fetchone()[0]
    assert len(rows) == 1 and rows[0][1] == "worker" and rows[0][0] in ("done", "partial")
    assert rows[0][2]["kind"] == "daily" and rows[0][2]["run"]["run_day"] == DAY.isoformat()
    assert runs == 1 and scores == 1, "the first day scores the past seasons too"
    # An archived forecast is not run.
    client.patch(f"/forecasts/{fc['id']}", json={"status": "archived"}, headers=KEY)
    from api import forecasts as F
    assert fc["id"] not in F.fc_active_forecasts()


def test_a_number_that_is_not_finite_is_stored_as_null():
    from api import forecasts as F
    assert F.fc_dumps({"a": [1.0, float("nan")], "b": float("inf")}) == '{"a": [1.0, null], "b": null}'


# ── The season and the decision log (forecast phase F2) ──────────────────────

def test_the_season_shows_every_forecast_made_as_it_was_made(client, feeds):
    from api import forecasts as F
    fc = _new(client)
    F.fc_make_run(fc["id"], DAY, "worker")
    feeds.extra_week = True
    F.fc_make_run(fc["id"], DAY + timedelta(days=1), "worker")
    r = client.get(f"/forecasts/{fc['id']}/season?service=flu_cases", headers=KEY)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["season"] == "2026-27" and v["start"] == "2026-07-01"
    assert v["observed"][0]["date"] >= "2026-07-01" and v["observed"][-1]["date"] == "2026-11-09"
    assert v["previous_season"] and all("2026-07-01" <= p["date"] <= "2027-06-30" for p in v["previous_season"])
    assert [x["run_day"] for x in v["runs"]] == ["2026-11-16", "2026-11-17"]
    first = v["runs"][0]
    assert len(first["q50"]) == len(first["dates"]) == 4 and first["q10"][0] <= first["q50"][0] <= first["q90"][0]
    assert v["thresholds"]["source"] == "history"
    # A service with no run, or waiting for its data, has no season to show.
    assert client.get(f"/forecasts/{fc['id']}/season?service=nowhere", headers=KEY).status_code == 404


def test_a_decision_is_tied_to_the_run_and_the_levels_it_answered(client, feeds):
    from api import forecasts as F
    fc = _new(client)
    url = f"/forecasts/{fc['id']}/decisions"
    assert client.post(url, json={"service": "flu_cases", "action": "acknowledged"}, headers=KEY).status_code == 404
    F.fc_make_run(fc["id"], DAY, "worker")
    assert client.post(url, json={"service": "flu_cases", "action": "panic"}, headers=KEY).status_code == 422
    assert client.post(url, json={"service": "flu_cases", "action": "other"}, headers=KEY).status_code == 422
    ok = client.post(url, json={"service": "flu_cases", "action": "staff", "note": "Two nurses added on the night shift."},
                     headers=KEY)
    assert ok.status_code == 200, ok.text
    assert ok.json()["run_day"] == DAY.isoformat()
    client.post(url, json={"service": "flu_cases", "action": "acknowledged", "run_day": DAY.isoformat()}, headers=KEY)
    got = client.get(url, headers=KEY).json()
    assert got["actions"] == list(F.FORECAST_DECISION_ACTIONS)
    assert [d["action"] for d in got["decisions"]] == ["acknowledged", "staff"]
    staff = got["decisions"][1]
    run = client.get(f"/forecasts/{fc['id']}/runs/{DAY.isoformat()}", headers=KEY).json()
    assert staff["level_now"] == run["services"]["flu_cases"]["level_now"]
    assert staff["level_high_end"] == run["services"]["flu_cases"]["level_high_end"]
    assert staff["by"] == "master" and staff["note"].startswith("Two nurses") and staff["run_day"] == DAY.isoformat()
    assert client.post(url, json={"service": "flu_cases", "action": "beds", "run_day": "2020-01-01"},
                       headers=KEY).status_code == 404


def test_the_forecast_is_a_preview_a_key_can_be_given():
    from api import core as C
    assert C.PREVIEW_FORECAST == "forecast" and C.PREVIEW_FORECAST in C.KNOWN_PREVIEWS
    assert C.caller_previews(C.MASTER_CALLER) == C.KNOWN_PREVIEWS


# ── The six questions of the evidence (forecast phase F3) ────────────────────

SPEC_V1 = {"model_spec": {
    "features": [{"machine_name": "flu_a_load", "name": "Influenza A in wastewater", "dtype": "float",
                  "source": "foph-respiratory-wastewater", "provenance": [11, 12]}],
    "outcome": {"machine_name": "flu_cases", "task_type": "regression", "provenance": [11]},
    "algorithm": {"family": "gradient_boosting", "provenance": [13]},
    "epidemic_parameters": {"applicable": True, "params": {"R0": {"value": 1.3, "provenance": [14]}}},
}, "alert_thresholds": {"orange": {"value": 90, "provenance": [15]}, "red": {"value": 230}}}


@pytest.fixture
def review(db_conn):
    sid = "usr-fc-review-1"
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query, pipeline_status) VALUES (%s, %s, 'influenza', 'done')",
                    (sid, "Predictors of respiratory demand"))
        cur.execute("INSERT INTO scenario_settings (scenario_id, variables_json, variables_generated_at) "
                    "VALUES (%s, %s, NOW())", (sid, __import__("json").dumps(SPEC_V1)))
    return sid


def test_a_question_takes_its_review_s_answer_as_a_version(client, feeds, review):
    fc = _new(client)
    base = f"/forecasts/{fc['id']}/questions"
    qs = client.get(base, headers=KEY).json()["questions"]
    assert [q["question"] for q in qs] == ["L1", "L2", "L3", "L4", "L5", "L6"]
    assert all(q["scenario"] is None and q["in_use"] is None for q in qs)
    linked = client.put(f"{base}/L1", json={"scenario_id": review}, headers=KEY)
    assert linked.status_code == 200, linked.text
    l1 = linked.json()["questions"][0]
    assert l1["scenario"] == {"id": review, "name": "Predictors of respiratory demand"}
    assert l1["in_use"]["version"] == 1 and l1["in_use"]["state"] == "in_use" and l1["proposal"] is None
    ans = l1["in_use"]["answer"]
    assert ans["part"] == "predictors" and ans["body"][0]["machine_name"] == "flu_a_load"
    assert ans["cited_papers"] == [11, 12] and ans["relevant_papers"] == 0
    for q, part in (("L2", "parameters"), ("L3", "algorithm"), ("L4", "outcome"), ("L5", "alert_thresholds")):
        a = next(x for x in client.put(f"{base}/{q}", json={"scenario_id": review}, headers=KEY).json()["questions"]
                 if x["question"] == q)["in_use"]["answer"]
        assert a["part"] == part and not a["empty"]
    assert client.put(f"{base}/L9", json={"scenario_id": review}, headers=KEY).status_code == 422
    assert client.put(f"{base}/L1", json={"scenario_id": "usr-nowhere"}, headers=KEY).status_code == 404


def test_a_changed_answer_is_proposed_and_never_applied_alone(client, feeds, review, db_conn):
    from api import forecasts as F
    fc = _new(client)
    base = f"/forecasts/{fc['id']}/questions"
    client.put(f"{base}/L1", json={"scenario_id": review}, headers=KEY)
    # Nothing changed: nothing proposed.
    assert client.post(f"{base}/refresh", headers=KEY).json()["proposed"] == {"L1": None}
    # The review's design is generated again with one more predictor.
    v2 = __import__("copy").deepcopy(SPEC_V1)
    v2["model_spec"]["features"].append({"machine_name": "temp_mean", "name": "Temperature", "provenance": [16]})
    with db_conn.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET variables_json = %s WHERE scenario_id = %s",
                    (__import__("json").dumps(v2), review))
    got = client.post(f"{base}/refresh", headers=KEY).json()
    assert got["proposed"] == {"L1": 2}
    l1 = got["questions"][0]
    assert l1["in_use"]["version"] == 1 and len(l1["in_use"]["answer"]["body"]) == 1, "the version in use stays"
    assert l1["proposal"]["version"] == 2 and len(l1["proposal"]["answer"]["body"]) == 2
    # A run records the version it stood on: the one in use, not the proposal.
    F.fc_make_run(fc["id"], DAY, "worker")
    run = client.get(f"/forecasts/{fc['id']}/runs/{DAY.isoformat()}", headers=KEY).json()
    assert run["inputs"]["_questions"] == {"L1": {"version": 1, "scenario_id": review}}
    # Accepted, it becomes the one in use; the first is kept, superseded.
    after = client.post(f"{base}/L1/proposal", json={"accept": True}, headers=KEY).json()["questions"][0]
    assert after["in_use"]["version"] == 2 and after["proposal"] is None and after["versions"] == 2
    hist = client.get(f"{base}/L1/versions", headers=KEY).json()["versions"]
    assert [(v["version"], v["state"]) for v in hist] == [(2, "in_use"), (1, "superseded")]
    assert hist[0]["decided_by"] == "master"
    assert client.post(f"{base}/L1/proposal", json={"accept": True}, headers=KEY).status_code == 404
    # Rejected, the one in use stays; the same answer is not proposed again.
    with db_conn.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET variables_json = %s WHERE scenario_id = %s",
                    (__import__("json").dumps(SPEC_V1), review))
    assert client.post(f"{base}/refresh", headers=KEY).json()["proposed"] == {"L1": 3}
    kept = client.post(f"{base}/L1/proposal", json={"accept": False}, headers=KEY).json()["questions"][0]
    assert kept["in_use"]["version"] == 2 and kept["proposal"] is None
    # Untied, it keeps its versions and has none in use.
    untied = client.put(f"{base}/L1", json={"scenario_id": None}, headers=KEY).json()["questions"][0]
    assert untied["scenario"] is None and untied["in_use"] is None and untied["versions"] == 3


def test_the_daily_job_proposes_what_changed(client, feeds, review, db_conn):
    from api import forecasts as F
    fc = _new(client)
    client.put(f"/forecasts/{fc['id']}/questions/L2", json={"scenario_id": review}, headers=KEY)
    v2 = __import__("copy").deepcopy(SPEC_V1)
    v2["model_spec"]["epidemic_parameters"]["params"]["R0"]["value"] = 1.6
    with db_conn.cursor() as cur:
        cur.execute("UPDATE scenario_settings SET variables_json = %s WHERE scenario_id = %s",
                    (__import__("json").dumps(v2), review))
    out = F.fc_daily(fc["id"], DAY, "worker")
    assert out["proposed"] == {"L2": 2}
    l2 = next(q for q in F.fc_questions(fc["id"]) if q["question"] == "L2")
    assert l2["in_use"]["answer"]["body"]["params"]["R0"]["value"] == 1.3
    assert l2["proposal"]["answer"]["body"]["params"]["R0"]["value"] == 1.6


# ── The services' own counts (forecast phase F4) ─────────────────────────────

def _daily_counts(start=date(2024, 7, 1), end=date(2026, 11, 14)) -> str:
    lines, d = ["date,value"], start
    while d <= end:
        lines.append(f"{d.isoformat()},{round(40 + _season_curve(d) / 4)}")
        d += timedelta(days=1)
    return "\n".join(lines) + "\n"


def _upload(client, fid, key, body: str):
    return client.post(f"/forecasts/{fid}/services/{key}/data", headers=KEY,
                       files={"file": ("counts.csv", body.encode("utf-8"), "text/csv")})


def test_the_services_counts_wait_for_the_agreement_and_are_counts_only(client, feeds):
    fc = _new(client)
    fid = fc["id"]
    assert client.get(f"/forecasts/{fid}/services/calls_144/template", headers=KEY).text.startswith("date,value\n")
    r = _upload(client, fid, "calls_144", _daily_counts())
    assert r.status_code == 409 and "agreement" in r.json()["detail"]
    client.patch(f"/forecasts/{fid}", json={"data_agreement_signed": True}, headers=KEY)
    for body, why in (("date,value,patient_name\n2026-11-01,3,Jane\n", "two columns"),
                      ("date,value\n01.11.2026,3\n", "YYYY-MM-DD"),
                      ("date,value\n2026-11-01,-3\n", "at least zero"),
                      ("date,value\n2026-11-01,3\n2026-11-01,4\n", "twice"),
                      ("date,value\n", "no row")):
        bad = _upload(client, fid, "calls_144", body)
        assert bad.status_code == 422 and why in bad.json()["detail"], (body, bad.text)
    assert _upload(client, fid, "nowhere", _daily_counts()).status_code == 404


def test_uploaded_counts_become_the_service_s_series_and_every_access_is_logged(client, feeds):
    from api import forecasts as F
    fc = _new(client)
    fid = fc["id"]
    client.patch(f"/forecasts/{fid}", json={"data_agreement_signed": True}, headers=KEY)
    up = _upload(client, fid, "calls_144", _daily_counts())
    assert up.status_code == 200, up.text
    assert up.json()["rows"] > 800 and up.json()["last_date"] == "2026-11-14" and up.json()["fetch"]["state"] == "new"
    detail = client.get(f"/forecasts/{fid}", headers=KEY).json()
    calls = next(s for s in detail["services"] if s["key"] == "calls_144")
    assert calls["target"] == {"feed": "service_calls_144", "column": "value"}
    assert any(f["key"] == "service_calls_144" and f["connector"] == "service-upload" for f in detail["feeds"])
    # The same file again is the same version.
    assert _upload(client, fid, "calls_144", _daily_counts()).json()["fetch"]["state"] == "unchanged"
    F.fc_make_run(fid, DAY, "worker")
    run = client.get(f"/forecasts/{fid}/runs/{DAY.isoformat()}", headers=KEY).json()
    svc = run["services"]["calls_144"]
    assert svc["state"] == "done" and svc["step_days"] == 1 and svc["last_observed"]["date"] == "2026-11-14"
    assert len(svc["dates"]) == 16, "two days late and fourteen ahead"
    log = client.get(f"/forecasts/{fid}/access-log", headers=KEY).json()["entries"]
    actions = [e["action"] for e in log]
    assert "upload" in actions and "run" in actions and "read" in actions
    upload = next(e for e in log if e["action"] == "upload")
    assert upload["by"] == "master" and upload["service"] == "calls_144" and upload["detail"]["rows"] > 800
    assert next(e for e in log if e["action"] == "run")["by"] == "schedule"
    # Deleted, the counts are gone, and so are the values the runs had copied.
    gone = client.delete(f"/forecasts/{fid}/services/calls_144/data", headers=KEY).json()
    assert gone["versions_deleted"] == 2 and gone["runs_scrubbed"] == 1
    after = client.get(f"/forecasts/{fid}/runs/{DAY.isoformat()}", headers=KEY).json()["services"]["calls_144"]
    assert after["observed"] == [] and after["last_observed"] is None
    detail = client.get(f"/forecasts/{fid}", headers=KEY).json()
    assert next(s for s in detail["services"] if s["key"] == "calls_144")["target"] is None
    assert not any(f["key"] == "service_calls_144" for f in detail["feeds"])
    assert client.get(f"/forecasts/{fid}/access-log", headers=KEY).json()["entries"][0]["action"] in ("delete", "read")


def test_a_forecast_without_the_services_counts_logs_nothing(client, feeds):
    fc = _new(client)
    client.get(f"/forecasts/{fc['id']}", headers=KEY)
    assert client.get(f"/forecasts/{fc['id']}/access-log", headers=KEY).json()["entries"] == []


# ── Sharing, and the email of a level that changed (forecast phase F5) ───────

@pytest.fixture
def gate(db_conn, monkeypatch):
    """The access gate on, the master key known, and two user keys: `a` (who will own a
    forecast) and `b` (who will not)."""
    from api import core as C
    monkeypatch.setenv("ACCESS_GATE", "1")
    monkeypatch.setattr(C, "WRITE_API_KEY", "test-write-key")
    C.forget_access_cache()
    C.user_key_failures.clear()
    keys = {"a": "lrk_" + "S" * 43, "b": "lrk_" + "T" * 43}
    with db_conn.cursor() as cur:
        for name, key in keys.items():
            cur.execute("INSERT INTO api_users (id, name, key_hash, key_prefix) VALUES (%s, %s, %s, %s)",
                        (f"usk-sh-{name}", name.upper(), hashlib.sha256(key.encode()).hexdigest(), key[:10]))
    yield {k: {"X-API-Key": v} for k, v in keys.items()}
    C.forget_access_cache()


def _invite_to(client, fid: str, headers: dict, role: str) -> str:
    r = client.post(f"/forecasts/{fid}/invitations", json={"role": role, "label": "the night shift"}, headers=headers)
    assert r.status_code == 201, r.text
    token = r.json()["token"]
    assert token.startswith("lrf_") and r.json()["invitation"]["state"] == "open"
    return token


def test_a_forecast_is_shared_with_viewers_and_deciders_by_invitation(client, feeds, gate, db_conn):
    from api import forecasts as F
    a, b = gate["a"], gate["b"]
    made = client.post("/forecasts", json={}, headers=a)
    assert made.status_code == 200, made.text
    fid = made.json()["id"]
    assert made.json()["my_role"] == "owner"
    F.fc_make_run(fid, DAY, "worker")
    token = _invite_to(client, fid, a, "viewer")
    with db_conn.cursor() as cur:
        cur.execute("SELECT token_hash FROM forecast_invitations WHERE forecast_id = %s", (fid,))
        assert cur.fetchone()[0] == hashlib.sha256(token.encode()).hexdigest(), "the token is kept as its hash"

    # Seen without a key, through the reviews' open route; accepted with a name, a key made.
    p = client.post("/invitations/preview", json={"token": token}).json()
    assert p["state"] == "open" and p["kind"] == "forecast" and p["role"] == "viewer"
    assert p["forecast_name"] == "Geneva respiratory season" and p["invited_by"] == "A"
    joined = client.post("/invitations/accept", json={"token": token, "name": "Night nurse"})
    assert joined.status_code == 200, joined.text
    body = joined.json()
    assert body["kind"] == "forecast" and body["forecast_id"] == fid and body["key"].startswith("lrk_")
    g = {"X-API-Key": body["key"]}
    assert client.post("/invitations/accept", json={"token": token, "name": "Again"}).status_code == 410

    # A viewer reads everything, and changes nothing.
    listed = client.get("/forecasts", headers=g).json()["forecasts"]
    assert [(f["id"], f["my_role"]) for f in listed] == [(fid, "viewer")]
    assert client.get(f"/forecasts/{fid}", headers=g).json()["my_role"] == "viewer"
    assert client.get(f"/forecasts/{fid}/runs/{DAY.isoformat()}", headers=g).status_code == 200
    assert client.get(f"/forecasts/{fid}/questions", headers=g).status_code == 200
    decision = {"service": "flu_cases", "action": "acknowledged"}
    assert client.post(f"/forecasts/{fid}/decisions", json=decision, headers=g).status_code == 403
    assert client.patch(f"/forecasts/{fid}", json={"name": "x"}, headers=g).status_code == 403
    assert client.post(f"/forecasts/{fid}/runs", headers=g).status_code == 403
    assert client.post(f"/forecasts/{fid}/invitations", json={"role": "viewer"}, headers=g).status_code == 403
    assert client.post("/forecasts", json={}, headers=g).status_code == 403, "a guest key starts nothing"
    members = client.get(f"/forecasts/{fid}/members", headers=g).json()
    assert members["my_role"] == "viewer" and members["invitations"] == []
    guest_id = members["members"][0]["user_id"]
    assert members["members"][0]["guest"] is True and members["owner"]["name"] == "A"

    # A decider logs decisions; a key it is not shared with does not see it.
    assert client.put(f"/forecasts/{fid}/members/{guest_id}", json={"role": "decider"}, headers=a).status_code == 200
    assert client.post(f"/forecasts/{fid}/decisions", json=decision, headers=g).status_code == 200
    assert client.get(f"/forecasts/{fid}", headers=b).status_code == 404
    assert client.get("/forecasts", headers=b).json()["forecasts"] == []
    # With a key of one's own; the master key and the owner cannot accept.
    token_b = _invite_to(client, fid, a, "viewer")
    assert client.post("/invitations/accept", json={"token": token_b}, headers=KEY).status_code == 409
    assert client.post("/invitations/accept", json={"token": token_b}, headers=a).status_code == 409
    assert client.post("/invitations/accept", json={"token": token_b}, headers=b).json()["key"] is None
    assert client.get(f"/forecasts/{fid}", headers=b).json()["my_role"] == "viewer"
    assert client.delete(f"/forecasts/{fid}/members/me", headers=b).json()["left"] is True
    assert client.get(f"/forecasts/{fid}", headers=b).status_code == 404
    assert client.delete(f"/forecasts/{fid}/members/me", headers=a).status_code == 409, "the owner stays"
    # A revoked invitation says so; a member removed loses the forecast and its emails.
    token_c = _invite_to(client, fid, a, "decider")
    inv_id = client.get(f"/forecasts/{fid}/members", headers=a).json()["invitations"][0]["id"]
    assert client.delete(f"/forecasts/{fid}/invitations/{inv_id}", headers=a).status_code == 200
    assert client.post("/invitations/preview", json={"token": token_c}).json()["state"] == "revoked"
    assert client.post(f"/forecasts/{fid}/subscriptions", json={"email": "Nurse@Example.org"},
                       headers=g).json()["mine"][0]["email"] == "nurse@example.org"
    assert client.delete(f"/forecasts/{fid}/members/{guest_id}", headers=a).status_code == 200
    assert client.get(f"/forecasts/{fid}", headers=g).status_code == 404
    assert client.get(f"/forecasts/{fid}/subscriptions", headers=a).json()["others_count"] == 0


def test_a_level_that_changed_is_emailed_levels_only(client, feeds, monkeypatch, db_conn):
    from api import alerts as AL
    from api import forecast_sharing as FS
    from api import forecasts as F
    fc = _new(client)
    fid = fc["id"]
    sub = client.post(f"/forecasts/{fid}/subscriptions", json={"email": "duty@example.org", "lang": "fr"},
                      headers=KEY).json()
    assert sub["mine"][0]["lang"] == "fr" and sub["delivery"]["smtp_configured"] is False
    assert client.post(f"/forecasts/{fid}/subscriptions", json={"email": "not an address"},
                       headers=KEY).status_code == 422
    sent: list[dict] = []
    monkeypatch.setattr(FS, "_send_email_smtp", lambda host, user, pw, to, subject, html_body, text_body, **kw:
                        sent.append({"to": to, "subject": subject, "text": text_body, "html": html_body, **kw}))
    monkeypatch.setenv("ALERT_UNSUBSCRIBE_SECRET", "s" * 40)
    # The first day moves nothing: no email.
    F.fc_make_run(fid, DAY, "worker")
    assert sent == []
    # A day whose level changed: one email, in the language asked, naming levels and no count.
    change = {"kind": "level_changed", "service": "flu_cases", "level": "level_now", "from": "normal", "to": "strained"}
    monkeypatch.setattr(F, "fc_changes", lambda *a, **k: [change])
    monkeypatch.setenv("SMTP_HOST", "smtp.example.org")
    rid = F.fc_make_run(fid, DAY + timedelta(days=1), "worker")["run_id"]
    assert len(sent) == 1 and sent[0]["to"] == "duty@example.org"
    mail = sent[0]
    assert mail["subject"].startswith("LiteRev, prévision Geneva respiratory season") and "2026-11-17" in mail["subject"]
    assert "- Lab-confirmed influenza cases, canton of Geneva : niveau actuel, normal → tendu" in mail["text"]
    run = client.get(f"/forecasts/{fid}/runs/2026-11-17", headers=KEY).json()
    observed = run["services"]["flu_cases"]["last_observed"]["value"]
    # The body without its link (the forecast's id is random hex, and can hold any figure) and its date.
    body = re.sub(r"https?://\S+", "", mail["text"].split("--")[0]).replace("2026-11-17", "")
    assert str(int(observed)) not in body, "a level, never a count"
    assert f"#ops={fid}" in mail["text"] and mail["headers"]["List-Unsubscribe"].startswith("<http")
    # Once per run and address.
    assert FS.fc_notify_levels(fid, rid)["sent"] == 0 and len(sent) == 1
    with db_conn.cursor() as cur:
        cur.execute("SELECT state FROM forecast_notifications WHERE forecast_id = %s", (fid,))
        assert [r[0] for r in cur.fetchall()] == ["sent"]
    assert client.get(f"/forecasts/{fid}/notifications", headers=KEY).json()["notifications"][0]["email"] == "d***@example.org"
    # Its link unsubscribes without a key, and says it is a forecast.
    sub_id = sub["mine"][0]["id"]
    token = AL.forecast_unsubscribe_token(sub_id, "duty@example.org")
    assert token.startswith("f") and AL.subscription_for_token(token)["kind"] == "forecast"
    assert AL.subscription_for_token("f" + AL.unsubscribe_token(sub_id, "duty@example.org")) is None, \
        "a review's signature does not open a forecast's subscription"
    page = client.get(f"/alerts/unsubscribe?token={token}", headers={"Accept": "application/json"})
    assert page.status_code == 200 and page.json()["status"] == "confirm"
    done = client.post(f"/alerts/unsubscribe?token={token}&lang=en", headers={"Accept": "application/json"})
    assert done.json()["status"] == "unsubscribed" and "forecast" in done.json()["message"]
    assert client.get(f"/forecasts/{fid}/subscriptions", headers=KEY).json()["mine"] == []
    # Without SMTP, the email is kept as not sent.
    client.post(f"/forecasts/{fid}/subscriptions", json={"email": "duty@example.org"}, headers=KEY)
    monkeypatch.delenv("SMTP_HOST")
    F.fc_make_run(fid, DAY + timedelta(days=2), "worker")
    with db_conn.cursor() as cur:
        cur.execute("SELECT state, error FROM forecast_notifications WHERE forecast_id = %s ORDER BY id", (fid,))
        assert cur.fetchall()[-1] == ("not_sent", "smtp_not_configured")
    assert len(sent) == 1


def test_the_schedule_makes_every_run_before_any_scores(client, feeds, monkeypatch):
    from api import forecasts as F
    from api import scheduled_jobs as SJ
    one, two = _new(client)["id"], _new(client)["id"]
    order: list[tuple[str, str]] = []
    real_run, real_scores = F.fc_make_run, F.fc_make_backtest
    monkeypatch.setattr(F, "fc_make_run", lambda fid, *a, **k: order.append(("run", fid)) or real_run(fid, *a, **k))
    monkeypatch.setattr(F, "fc_make_backtest",
                        lambda fid, *a, **k: order.append(("scores", fid)) or real_scores(fid, *a, **k))
    monkeypatch.setenv("SCHEDULED_JOBS_ENABLED", "1")
    assert SJ.forecasts_day(DAY) is True
    assert order == [("run", one), ("run", two), ("scores", one), ("scores", two)]
    detail = client.get(f"/forecasts/{one}", headers=KEY).json()
    assert {w["kind"] for w in detail["recent_work"]} == {"daily", "scores"}
    # The day again: nothing more.
    order.clear()
    assert SJ.forecasts_day(DAY) is True and order == []
