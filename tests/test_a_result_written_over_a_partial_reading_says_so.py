"""A result written while part of the relevant corpus was still unread is not current once
the rest is read, though no article changed side (audit, December 2026).

The brief and the model spec keep the reading state they were written over
(`digest.map_state`). The outputs panel and the recommended actions must judge on it too:
otherwise the panel calls "ready" a report its own page calls stale, and the actions are
served from cache over a digest that has moved. These tests need no database."""
from __future__ import annotations

import inspect
from datetime import datetime

import pytest

pytest.importorskip("fastapi")

import api.actions as actions
import api.outputs as outputs
import api.scenarios as scenarios
from api.outputs import OUTPUTS, READY, STALE, WHY_CODES, WHY_MAP_MOVED

WRITTEN = {"pico": 300, "findings": 280, "concepts": 300, "cards": 250, "fulltext": 40}
NOW = {"pico": 2700, "findings": 2500, "concepts": 2700, "cards": 2600, "fulltext": 400}


def _row(key: str) -> dict:
    return next(o for o in OUTPUTS if o["key"] == key)


@pytest.mark.parametrize("key", ["brief_report", "variables"])
def test_the_panel_calls_stale_a_result_written_over_a_smaller_reading(key):
    settings = {f"has_{key}": True, f"at_{key}": datetime(2026, 12, 20),
                f"map_{key}": WRITTEN}
    o = outputs._state_of(_row(key), settings, {}, datetime(2026, 12, 1),
                          frozenset({_row(key)["needs"]}) if _row(key)["needs"] else frozenset(),
                          None, NOW)
    assert o["state"] == STALE and o["why"] == WHY_MAP_MOVED
    assert WHY_MAP_MOVED in WHY_CODES


@pytest.mark.parametrize("key", ["brief_report", "variables"])
def test_the_same_reading_or_no_recorded_reading_stays_ready(key):
    caps = frozenset({_row(key)["needs"]}) if _row(key)["needs"] else frozenset()
    base = {f"has_{key}": True, f"at_{key}": datetime(2026, 12, 20)}
    same = outputs._state_of(_row(key), {**base, f"map_{key}": NOW}, {},
                             datetime(2026, 12, 1), caps, None, NOW)
    older = outputs._state_of(_row(key), base, {}, datetime(2026, 12, 1), caps, None, NOW)
    failed = outputs._state_of(_row(key), {**base, f"map_{key}": WRITTEN}, {},
                               datetime(2026, 12, 1), caps, None, None)
    assert same["state"] == older["state"] == failed["state"] == READY


def test_the_panel_reads_where_each_result_keeps_its_reading():
    paths = {o["key"]: o.get("map_path") for o in OUTPUTS if o.get("map_path")}
    assert paths == {"brief_report": "evidence_brief_llm_json -> '_map_state'",
                     "variables": "variables_json -> '_meta' -> 'map_state'"}
    src = inspect.getsource(outputs._settings)
    assert "map_path" in src and "AS map_" in src


def test_the_actions_fingerprint_moves_with_the_reading():
    ids, pico = [1, 2, 3], [1, 2]
    a = actions._actions_fingerprint(ids, 0.5, "fr", pico_ids=pico, map_now=WRITTEN)
    b = actions._actions_fingerprint(ids, 0.5, "fr", pico_ids=pico, map_now=NOW)
    c = actions._actions_fingerprint(ids, 0.5, "fr", pico_ids=pico, map_now=dict(NOW))
    assert a != b and b == c
    assert "map_now=map_state(" in inspect.getsource(actions)


def test_the_folder_column_is_added_through_the_guarded_path():
    """Sent at every start inside a plain transaction, this ALTER took an ACCESS EXCLUSIVE
    lock on user_scenarios with no limit. It goes through `_exec_ddl_isolated` now, which
    skips it when the column exists and bounds its wait otherwise."""
    src = inspect.getsource(scenarios._ensure_user_scenarios_table)
    head = src[:src.index("_pipeline_ddl = (")]
    assert "ADD COLUMN IF NOT EXISTS folder_id" not in head
    assert "ADD COLUMN IF NOT EXISTS folder_id" in src[src.index("_pipeline_ddl = ("):]
    assert "lock_timeout" in head
