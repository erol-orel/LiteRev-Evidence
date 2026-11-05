"""The Terrain tab invents nothing, writes no key, and asks each service once per ten minutes.

Audit of 28 October 2026, A9-16, A7-38, A7-39 (WP-25). The tab is a demonstration connected to
no operational feed, and its API dressed that up as live signals: two informal signals written
by hand (a cluster of atypical pneumonia in Geneva, a flood of the Arve), two medication
shortage alerts, the sentence "Notification sent to customs for priority opening of the
barrier" that nothing sent, a COVID-19 row at "epidemic" that alone recommended activating a
crisis cell, Swiss incidences with no feed behind them, trends written by hand, and example
values standing in for a service that did not answer. A GET wrote the Copernicus key into
`~/.cdsapirc`. Every opening of the tab called five third-party services again.

No test here reaches a real service: `_get_json` and `_post_json`, the module's only way out,
fail the test unless the test gives them an answer.
"""
from __future__ import annotations

import json
import sys
import types

import pytest

from api import terrain


@pytest.fixture(autouse=True)
def _no_third_party_call(monkeypatch):
    """Every call out is the test's, and the cache starts and ends empty."""
    def refuse(*_a, **_k):
        raise AssertionError("a test reached a real third-party service")
    monkeypatch.setattr(terrain, "_get_json", refuse)
    monkeypatch.setattr(terrain, "_post_json", refuse)
    terrain._TERRAIN_CACHE.clear()
    yield
    terrain._TERRAIN_CACHE.clear()


def _answer(monkeypatch, get=None, post=None):
    """Route the calls out to `get(url)` and `post(url, data)`, counting them."""
    calls: list[str] = []

    def fake_get(url, timeout):
        calls.append(url)
        return get(url) if get else None

    def fake_post(url, data, timeout):
        calls.append(url)
        return post(url, data) if post else None
    monkeypatch.setattr(terrain, "_get_json", fake_get)
    monkeypatch.setattr(terrain, "_post_json", fake_post)
    return calls


def _down(_url, *_rest):
    raise ConnectionError("unreachable")


def _sentiweb(weeks):
    return {"data": [{"week": w, "inc100": v} for w, v in weeks]}


FABRICATIONS = ("Notification envoyée", "douanes pour ouverture", "COVID", "pneumonies",
                "Arve", "Amoxicilline", "Paracétamol", "Cornavin", "Moillesulaz", "+25%", "+15%")


def _invents_nothing(body) -> None:
    text = json.dumps(body, ensure_ascii=False)
    for word in FABRICATIONS:
        assert word not in text, f"the payload still says {word!r}"


# ── Nothing invented ─────────────────────────────────────────────────────────

def test_no_informal_signal_is_written_by_hand(client):
    body = client.get("/terrain/informal-signals").json()
    assert body["active_signals"] == []
    assert body["data_status"] == "not_connected"
    _invents_nothing(body)


def test_a_route_is_an_estimate_and_notifies_no_one(client, monkeypatch):
    _answer(monkeypatch, get=lambda url: {"routes": [{"distance": 10500.0, "duration": 900.0}]})
    body = client.get("/terrain/geo").json()
    _invents_nothing(body)
    assert body["data_status"] == "live" and body["coordination_action_code"] == "estimate_only"
    assert body["distance_km"] == 10.5 and body["base_duration_min"] == 15.0
    assert set(body["assumed"]) == {"traffic_congestion_factor", "cross_border_delay_min"}
    assert "aucune notification" in body["coordination_action"]


def test_a_route_osrm_cannot_give_is_missing_not_simulated(client, monkeypatch):
    _answer(monkeypatch, get=_down)
    body = client.get("/terrain/geo").json()
    _invents_nothing(body)
    assert body["data_status"] == "unavailable" and body["coordination_action_code"] == "unavailable"
    assert body["distance_km"] is None and body["total_estimated_response_time_min"] is None


def test_the_weather_is_measured_or_missing(client, monkeypatch):
    _answer(monkeypatch, get=_down)
    body = client.get("/terrain/meteo").json()
    assert body["data_status"] == "unavailable" and body["temperature"] is None
    assert body["alert_level"] == "unknown" and body["alert_codes"] == []
    terrain._TERRAIN_CACHE.clear()
    _answer(monkeypatch, get=lambda url: {"current": {"temperature_2m": 34.0, "wind_speed_10m": 12.0,
                                                      "relative_humidity_2m": 30, "precipitation": 0}})
    body = client.get("/terrain/meteo").json()
    _invents_nothing(body)
    assert body["data_status"] == "live" and body["temperature"] == 34.0
    assert body["alert_level"] == "danger" and body["alert_codes"] == ["heat_extreme"]


def test_the_weather_alerts_follow_the_measure():
    assert terrain.meteo_alerts(20.0, 10.0) == ("none", [])
    assert terrain.meteo_alerts(31.0, 10.0) == ("warning", ["heat"])
    assert terrain.meteo_alerts(-2.0, 60.0) == ("danger", ["frost", "wind"])
    assert terrain.meteo_alerts(None, None) == ("none", [])


def test_the_epidemic_rows_are_sentiweb_s_or_none(client, monkeypatch):
    _answer(monkeypatch, get=_down)
    body = client.get("/terrain/epidemic").json()
    _invents_nothing(body)
    assert body["diseases"] == [] and body["data_status"] == "unavailable"
    assert body["global_ems_impact_risk"] == "unknown" and body["recommended_action_code"] == "no_data"

    terrain._TERRAIN_CACHE.clear()
    flu = _sentiweb([(202443, 100.0), (202444, 160.0)])
    gastro = _sentiweb([(202443, 120.0), (202444, 118.0)])
    _answer(monkeypatch, get=lambda url: flu if "indicator=3" in url else gastro)
    body = client.get("/terrain/epidemic").json()
    _invents_nothing(body)
    names = [d["name"] for d in body["diseases"]]
    assert len(names) == 2 and not any("COVID" in n for n in names)
    flu_row, gastro_row = body["diseases"]
    assert flu_row["incidence_per_100k_france"] == 160.0 and flu_row["trend"] == "increasing"
    assert flu_row["status"] == "epidemic" and flu_row["threshold_status"] == "illustrative"
    assert gastro_row["trend"] == "stable" and gastro_row["status"] == "under_threshold"
    assert all(d["incidence_per_100k_switzerland"] is None for d in body["diseases"])
    assert body["global_ems_impact_risk"] == "moderate"
    assert body["recommended_action_code"] == "heightened_watch"


def test_the_trend_is_computed_from_the_last_two_weeks():
    assert terrain.sentiweb_trend(_sentiweb([(1, 100.0), (2, 120.0)])) == "increasing"
    assert terrain.sentiweb_trend(_sentiweb([(2, 80.0), (1, 100.0)])) == "decreasing"
    assert terrain.sentiweb_trend(_sentiweb([(1, 100.0), (2, 105.0)])) == "stable"
    assert terrain.sentiweb_trend(_sentiweb([(1, 100.0)])) is None
    assert terrain.sentiweb_trend({"nope": 1}) is None


def test_no_pharmacy_and_no_shortage_is_written_by_hand(client, monkeypatch):
    _answer(monkeypatch, post=_down)
    body = client.get("/terrain/pharmacies").json()
    _invents_nothing(body)
    assert body["pharmacies_nearby"] == [] and body["data_status"] == "unavailable"
    assert body["critical_medication_alerts"] == []
    assert body["medication_alerts_status"] == "not_connected"

    terrain._TERRAIN_CACHE.clear()
    _answer(monkeypatch, post=lambda url, data: {"elements": [
        {"lat": 46.2, "lon": 6.14, "tags": {"name": "Pharmacie du Rhône", "addr:city": "Genève"}}]})
    body = client.get("/terrain/pharmacies").json()
    assert body["data_status"] == "live" and [p["name"] for p in body["pharmacies_nearby"]] == ["Pharmacie du Rhône"]
    assert body["critical_medication_alerts"] == []


# ── No key written by a GET ──────────────────────────────────────────────────

def test_a_get_writes_no_copernicus_key_to_disk(client, monkeypatch, tmp_path):
    made = []

    class FakeClient:
        def __init__(self, **kwargs):
            made.append(kwargs)
    monkeypatch.setitem(sys.modules, "cdsapi", types.SimpleNamespace(Client=FakeClient))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CDS_API_KEY", "a-key-that-must-not-reach-the-disk")
    body = client.get("/terrain/climate").json()
    assert body["api_status"] == "connection_verified_data_not_fetched"
    assert made and made[0]["key"] == "a-key-that-must-not-reach-the-disk"
    assert not (tmp_path / ".cdsapirc").exists(), "a GET wrote the key file"
    assert list(tmp_path.iterdir()) == []


# ── Ten minutes per rounded coordinate ───────────────────────────────────────

def test_each_service_is_asked_once_per_ten_minutes_per_rounded_point(client, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(terrain.time, "monotonic", lambda: clock[0])
    calls = _answer(monkeypatch, get=lambda url: {"current": {"temperature_2m": 12.0}})
    client.get("/terrain/meteo", params={"lat": 46.20441, "lon": 6.14321})
    client.get("/terrain/meteo", params={"lat": 46.20439, "lon": 6.14318})   # the same 110 m
    assert len(calls) == 1
    client.get("/terrain/meteo", params={"lat": 46.5, "lon": 6.6})          # another point
    assert len(calls) == 2
    clock[0] += terrain.TERRAIN_CACHE_TTL_S + 1                             # ten minutes on
    client.get("/terrain/meteo", params={"lat": 46.2044, "lon": 6.1432})
    assert len(calls) == 3


def test_a_failure_is_kept_one_minute_only(client, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(terrain.time, "monotonic", lambda: clock[0])
    calls = _answer(monkeypatch, get=_down)
    client.get("/terrain/geo")
    client.get("/terrain/geo")
    assert len(calls) == 1
    clock[0] += terrain.TERRAIN_CACHE_FAILURE_TTL_S + 1
    client.get("/terrain/geo")
    assert len(calls) == 2


def test_sentiweb_is_cached_per_indicator(client, monkeypatch):
    calls = _answer(monkeypatch, get=lambda url: _sentiweb([(1, 10.0), (2, 11.0)]))
    client.get("/terrain/epidemic")
    client.get("/terrain/epidemic")
    assert len(calls) == 2                                  # flu and gastro, once each


# ── The owner's switch ───────────────────────────────────────────────────────

@pytest.mark.parametrize(("value", "mode"), [
    (None, "banner"), ("banner", "banner"), ("hidden", "hidden"), (" HIDDEN ", "hidden"), ("off", "banner"),
])
def test_the_screen_reads_the_tab_switch(client, monkeypatch, value, mode):
    if value is None:
        monkeypatch.delenv("TERRAIN_TAB", raising=False)
    else:
        monkeypatch.setenv("TERRAIN_TAB", value)
    assert client.get("/search/limits").json()["terrain_tab"] == mode
