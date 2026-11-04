"""The process forgets its finished jobs, logs its size, and names what it holds (WP-19, A0-16).

The API grew from 0.8 GB to 2.4 GB resident over its life, measured and not explained. Three
things now: every in-memory registry of background jobs forgets its finished records after
JOB_RECORD_TTL_S (it kept every one, a clustering's whole payload among them, for the life of
the process); the end of each search and of each pipeline step writes `rss_mb=` in the log;
and an admin route (ADMIN_API_KEY) traces the allocations and names the lines that grew.
"""
from __future__ import annotations

import ast
import glob
import logging
import os
import secrets
import time

import pytest

pytest.importorskip("fastapi")

import main
from api import admin as AD
from api import core as C
from conftest import app_client as _client

KEY = secrets.token_hex(32)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture()
def registry(monkeypatch):
    """A registry of the test's own, swept ALONE: the application's registries hold the
    finished records earlier tests left, which a sweep at a made-up hour would count too."""
    monkeypatch.setattr(C, "_JOB_REGISTRIES", [])
    monkeypatch.setattr(C, "_job_finished_seen", {})
    reg: dict = {}
    C.register_job_registry("test-registry", reg)
    return reg


def test_a_finished_job_record_expires(registry):
    t0 = 1_000_000.0
    ttl = C.JOB_RECORD_TTL_S
    registry["running"] = {"status": "running", "started_at": t0 - 99_999}
    registry["flag-running"] = {"running": True}
    registry["pipeline"] = {"overall_status": "running", "heartbeat": t0 - 99_999}
    registry["done"] = {"status": "done", "started_at": t0, "result": list(range(1000))}
    registry["stated"] = {"running": False, "finished_at": "1970-01-12T12:46:40+00:00"}   # t0 - 3600
    registry["error"] = {"status": "error"}

    assert C.prune_finished_jobs(now=t0) == 1                         # ended an hour ago, by its own word
    assert "stated" not in registry
    assert C.prune_finished_jobs(now=t0 + ttl - 1) == 0               # first seen finished at t0
    assert C.prune_finished_jobs(now=t0 + ttl) == 2
    assert set(registry) == {"running", "flag-running", "pipeline"}, "a running record is never touched"
    # Days later, the running ones are still there.
    assert C.prune_finished_jobs(now=t0 + 100 * ttl) == 0 and len(registry) == 3


def test_a_new_run_under_the_same_key_starts_the_count_again(registry):
    t0 = 2_000_000.0
    ttl = C.JOB_RECORD_TTL_S
    job = {"status": "done", "started_at": t0 - 10}
    registry["k"] = job
    C.prune_finished_jobs(now=t0)
    # The record is updated in place by a new run that ended between two sweeps.
    job.update(status="done", started_at=t0 + ttl - 20)
    assert C.prune_finished_jobs(now=t0 + ttl) == 0 and "k" in registry
    assert C.prune_finished_jobs(now=t0 + 2 * ttl) == 1 and "k" not in registry
    # A replaced record is a new one too.
    registry["k"] = {"status": "done"}
    C.prune_finished_jobs(now=t0 + 3 * ttl)
    registry["k"] = {"status": "error"}
    assert C.prune_finished_jobs(now=t0 + 4 * ttl - 1) == 0


def test_a_registry_busy_under_its_lock_is_left_for_the_next_sweep(monkeypatch):
    """The module's lock is taken, never waited for, while a record is checked and removed:
    a run starting under the same key at that moment is not the one removed."""
    import threading
    monkeypatch.setattr(C, "_JOB_REGISTRIES", [])
    monkeypatch.setattr(C, "_job_finished_seen", {})
    reg: dict = {"k": {"status": "done", "finished_at": 1.0}}
    lock = threading.Lock()
    C.register_job_registry("test-locked", reg, lock=lock)
    with lock:
        assert C.prune_finished_jobs(now=10_000_000.0) == 0 and "k" in reg
    assert C.prune_finished_jobs(now=10_000_000.0) == 1 and reg == {}
    assert not lock.locked()


def test_every_job_registry_of_the_api_is_registered():
    """Every module-level dictionary of job records of the api package expires: the audit
    counted seven without expiry (plan, counts to re-run at the end)."""
    import importlib

    import api
    registered = {id(entry[1]) for entry in C._JOB_REGISTRIES}
    found = []
    for path in glob.glob(os.path.join(ROOT, "api", "*.py")):
        mod = os.path.basename(path)[:-3]
        if mod not in api.MODULES:
            continue
        for node in ast.parse(open(path, encoding="utf-8").read()).body:
            target = (node.target if isinstance(node, ast.AnnAssign) else
                      node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else None)
            if isinstance(target, ast.Name) and target.id.lower().endswith("jobs"):
                value = getattr(importlib.import_module(f"api.{mod}"), target.id)
                if isinstance(value, dict) and not callable(value):
                    found.append((mod, target.id, id(value) in registered))
    assert len(found) >= 16, found
    assert [f for f in found if not f[2]] == [], "a job registry that keeps its records forever"


def test_the_sweep_runs_from_the_request_path_at_most_every_few_minutes(monkeypatch):
    calls = []
    monkeypatch.setattr(C, "prune_finished_jobs", lambda *a, **k: calls.append(1) or 0)
    # The last sweep, longer ago than the interval. Not 0.0: the monotonic clock counts from
    # the machine's boot, and a runner up for less than JOB_SWEEP_EVERY_S would find a sweep
    # at 0.0 recent, and sweep nothing.
    monkeypatch.setattr(C, "_job_sweep_at", [time.monotonic() - C.JOB_SWEEP_EVERY_S - 1])
    from fastapi.testclient import TestClient
    client = TestClient(main.app)
    client.get("/version")
    client.get("/version")
    assert len(calls) <= 1
    C.maybe_prune_finished_jobs()
    assert len(calls) == 1, "not again before JOB_SWEEP_EVERY_S"


def test_the_size_of_the_process_is_logged_after_each_step(caplog):
    with caplog.at_level(logging.INFO, logger="literev-api"):
        rss = C.log_rss("pipeline step clustering (done)", "usr-x")
    if rss is None:
        pytest.skip("no /proc on this system")
    assert f"rss_mb={rss}" in caplog.text and "after pipeline step clustering (done) (usr-x)" in caplog.text
    import inspect

    from api import pipeline as P
    src = inspect.getsource(P._run_user_scenario_full_pipeline)
    assert "log_rss(f\"pipeline step {step} ({status})\", scenario_id)" in src
    populate = inspect.getsource(P._run_user_scenario_populate)
    assert 'log_rss("search", scenario_id)' in populate and 'log_rss("search (error)", scenario_id)' in populate


# ── The memory route, behind the admin key ───────────────────────────────────
@pytest.fixture()
def admin_key(monkeypatch):
    monkeypatch.setattr(C, "ADMIN_API_KEY", KEY)
    monkeypatch.setenv("ADMIN_API_KEY", KEY)
    C.admin_failures.clear()
    yield KEY
    C.admin_failures.clear()
    import tracemalloc
    if tracemalloc.is_tracing():
        tracemalloc.stop()
    AD._trace.update(baseline=None, started_at=None)


HELD: list = []


def _grow():
    HELD.append([bytearray(1024) for _ in range(3000)])               # about 3 MB, held


def test_the_memory_route_names_the_lines_that_grew(admin_key):
    c = _client()
    hdr = {"X-Admin-Key": KEY}
    idle = c.get("/admin/memory/tracemalloc", headers=hdr).json()
    assert idle["tracing"] is False and "hint" in idle and idle["rss_mb"] is None or idle["rss_mb"] > 0
    assert "extraction" in idle["job_records"] and idle["job_record_ttl_s"] == C.JOB_RECORD_TTL_S
    started = c.post("/admin/memory/tracemalloc?frames=5", headers=hdr).json()
    assert started["tracing"] is True and started["frames"] == 5
    try:
        _grow()
        snap = c.get("/admin/memory/tracemalloc?limit=10", headers=hdr).json()
        assert len(snap["top"]) <= 10 and snap["traced_mb"] > 0
        assert snap["growth"][0]["where"].startswith("tests/test_the_process_forgets_and_says_what_it_holds.py:")
        assert snap["growth"][0]["size_diff_kb"] > 2000
        tb = c.get("/admin/memory/tracemalloc?group_by=traceback&limit=3", headers=hdr).json()
        assert " <- " in tb["top"][0]["where"] or tb["top"][0]["where"]
        assert c.get("/admin/memory/tracemalloc?group_by=nope", headers=hdr).status_code == 422
    finally:
        HELD.clear()
        stopped = c.delete("/admin/memory/tracemalloc", headers=hdr).json()
    assert stopped["tracing"] is False


def test_the_memory_route_takes_the_admin_key_only(admin_key, monkeypatch):
    c = _client()
    for method in ("get", "post", "delete"):
        assert getattr(c, method)("/admin/memory/tracemalloc").status_code == 401
        assert getattr(c, method)("/admin/memory/tracemalloc",
                                  headers={"X-API-Key": C.WRITE_API_KEY}).status_code == 401
    C.admin_failures.clear()
    # A sub-path or a trailing slash meets the gate before the router.
    assert c.get("/admin/memory/").status_code == 401
    C.admin_failures.clear()
    monkeypatch.setattr(C, "ADMIN_API_KEY", "")
    assert c.get("/admin/memory/tracemalloc", headers={"X-Admin-Key": KEY}).status_code == 404
    main.app.openapi_schema = None
    assert "/admin/memory/tracemalloc" not in c.get("/openapi.json").json()["paths"]
