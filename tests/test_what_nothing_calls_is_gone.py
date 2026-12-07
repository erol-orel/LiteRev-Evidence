"""What nothing calls is gone, and what a test alone read is gone with it (WP-28).

The audit of 28 October 2026 found routes no screen, script or document called, helpers only
their own tests called, two hand-written copies of the catalogue the database owns, scripts
aimed at a route removed long ago, and one-off maintenance scripts beside the maintained
tools. This file pins that they stay gone: the route table, the names `main` re-exports, the
files, and the grep guards named per finding. And the few behaviour fixes that came with the
package: the public address of the links the API writes (`PUBLIC_BASE_URL`).

Kept on purpose, because something still calls them (each reason below, in `KEPT`):
`GET /user-scenarios/{id}/model-status` (scripts/bench_scenario.py measures it),
`GET /scenarios/{id}/change-report` (frontend/src/lib/api.ts, `getChangeReport`),
`POST /living-review/run` (docs/ADMIN_API.md, the operator's launcher) beside
`POST /living-review/trigger` (the interface's, under the GESICA prefix until the built-in
scenarios were removed on 7 November 2026), and `embed_corpus.py` (the root crontab runs it
every night: it leaves with its cron line, a server change first).
"""
import inspect
import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

import main

ROOT = Path(__file__).resolve().parents[1]

#: (method, path) -> the finding that retired it.
DELETED_ROUTES = {
    ("POST", "/scenarios/{scenario_id}/full-pipeline"): "A1-11",
    ("POST", "/user-scenarios/{scenario_id}/model-run"): "A4-25",
    ("POST", "/scenarios/{scenario_id}/model/predict"): "A6-21",
    ("POST", "/model/connectors/{connector_id}/fetch"): "A6-21",
    # The built-in scenarios, their list and the old name of the trigger (7 November 2026).
    ("GET", "/gesica/scenarios"): "built-in scenarios removed",
    ("POST", "/gesica/living-review/trigger"): "built-in scenarios removed",
}

#: (method, path) -> who still calls it.
KEPT = {
    ("GET", "/user-scenarios/{scenario_id}/model-status"): "scripts/bench_scenario.py",
    ("GET", "/scenarios/{scenario_id}/change-report"): "frontend/src/lib/api.ts",
    ("POST", "/living-review/run"): "docs/ADMIN_API.md",
    ("POST", "/living-review/trigger"): "frontend/src/lib/api.ts",
}

#: Names `main` re-exported and nothing but their own test read (or nothing at all).
DELETED_NAMES = (
    "trigger_full_pipeline_with_brief", "run_user_scenario_model", "predict_scenario_model",
    "MODEL_PREDICT_MAX_ROWS", "fetch_data_connector", "ConnectorFetchIn",
    # the four dead search helpers (A2-10); `corpus_search_sql` was the 208-second predicate
    "_live_fetch_pubmed_term", "_parse_openaire", "corpus_search_sql", "_fulltext_types_sql",
    # the catalogue copies and the stale id list (A7-23, A7-25)
    "GESICA_SCENARIO_METADATA", "_GESICA_ENRICHED_LEGACY", "SCENARIO_LIVING_REVIEW_IDS",
    # the built-in scenarios themselves (7 November 2026)
    "GESICA_FOLDER_ID", "get_gesica_scenarios", "_get_db_gesica_scenario_or_404",
    "_list_db_gesica_scenarios", "BUILT_IN_REFUSAL", "built_in_refusal", "caller_may_read",
    "canonical_scenario_id", "scenario_id_aliases",
    # no caller anywhere
    "articles_by_ids", "_process_upload", "visible_scenario_ids", "_openai_pause_until",
    "param_terms_state",
)

DELETED_FILES = (
    "gesica_scenario_enriched_metadata.py",          # A7-23, read by one test
    "ingest_pubmed.py", "scripts/ingest_gesica.py",  # A7-40, A10-27: deduplicated through a removed route
    "scripts/ingest_pipeline.py",                    # A10-26: the same
    "scripts/generate_schema.py",                    # A10-25: would overwrite the hand-kept schema.sql
    # The built-in scenarios (7 November 2026): their catalogue, its English and their routes.
    "api/gesica.py", "api/gesica_routes.py", "gesica_i18n.py",
)

#: A10-28 and A10-29: run once, kept as a record, no longer beside the maintained tools.
ARCHIVED_SCRIPTS = (
    "_audit_db.py", "_build_hnsw.py", "_chunk_cleanup.py", "_chunk_preflight.py",
    "_dedup_analyze.py", "_phase2_execute.py", "_phase2_preflight.py", "_softdedup.py",
    "_vacuum_dropbak.py", "migration1_scenario_type_diff.py", "deduplicate_corpus.py",
)


def _routes() -> set[tuple[str, str]]:
    return {(m, r.path) for r in main.app.routes if hasattr(r, "methods") for m in r.methods}


def test_no_deleted_route_is_registered():
    routes = _routes()
    back = {k: f for k, f in DELETED_ROUTES.items() if k in routes}
    assert not back, f"retired routes registered again: {back}"


def test_the_routes_kept_for_their_callers_are_still_there():
    routes = _routes()
    for key, caller in KEPT.items():
        assert key in routes, (key, caller)
        assert (ROOT / caller).exists(), caller


def test_no_client_script_or_guide_calls_a_deleted_route():
    """The interface, the browser tests, the scripts, the guides and the workflows: none
    names a retired route (the audit and the archive keep their history)."""
    texts = []
    for base, pattern in (("frontend/src", "*.ts*"), ("frontend/e2e", "*.ts"), ("scripts", "*.py"),
                          ("scripts", "*.sh"), ("docs", "*.md"), (".github/workflows", "*.yml")):
        for p in (ROOT / base).rglob(pattern):
            if "audit" in p.parts or "archive" in p.parts or "node_modules" in p.parts:
                continue
            texts.append((p, p.read_text(encoding="utf-8")))
    texts.append((ROOT / "living_review_scheduler.py",
                  (ROOT / "living_review_scheduler.py").read_text(encoding="utf-8")))
    guards = {"/scenarios/{scenario_id}/full-pipeline": r"/full-pipeline\b",
              "/user-scenarios/{scenario_id}/model-run": r"/model-run\b",
              "/scenarios/{scenario_id}/model/predict": r"/model/predict\b",
              "/model/connectors/{connector_id}/fetch": r"/model/connectors/[^\s\"'`)]*/fetch\b",
              "/gesica/scenarios": r"/gesica/scenarios\b",
              "/gesica/living-review/trigger": r"/gesica/living-review/trigger\b"}
    assert set(guards) == {path for _m, path in DELETED_ROUTES}
    for path, rx in guards.items():
        for p, text in texts:
            assert not re.search(rx, text), f"{p} still names {path}"


def test_no_deleted_name_is_reexported():
    back = [n for n in DELETED_NAMES if hasattr(main, n)]
    assert not back, back


def test_the_deleted_files_are_gone_and_the_one_offs_archived():
    assert not [f for f in DELETED_FILES if (ROOT / f).exists()]
    for name in ARCHIVED_SCRIPTS:
        assert not (ROOT / "scripts" / name).exists(), name
        assert (ROOT / "scripts" / "archive" / name).exists(), name
    assert (ROOT / "scripts" / "archive" / "MAINTENANCE_OPS.md").exists()


def test_the_runtime_audit_reads_the_canonical_env_file():
    """A10-30: it listed the names of /opt/literev-api/secrets.env, a file the service
    never reads, as if it were the configuration."""
    script = (ROOT / "scripts" / "_audit_runtime.sh").read_text(encoding="utf-8")
    assert "awk -F= '/^[A-Za-z]/{print \"  \"$1}' /etc/literev-api.env" in script
    assert "/opt/literev-api/secrets.env; ls" not in script


# ── The grep guards named per finding ────────────────────────────────────────
def test_no_dead_conditional_and_no_empty_rule_column():
    """A1-23: an `if True:` that a removed guard left behind. A7-45: the `none_of` column of
    the study-design rules, empty in every rule (the order does that work)."""
    for p in (ROOT / "api").glob("*.py"):
        assert not re.search(r"^\s*if True:", p.read_text(encoding="utf-8"), re.M), p
    from api import study_design
    assert all(len(rule) == 2 for rule in study_design._RULES)
    assert "none_of" not in inspect.getsource(study_design.classify)


def test_the_clustering_job_takes_no_flag_it_never_reads():
    """A7-12: `force_refresh` reached the background job, which never read it."""
    from api import clustering
    assert list(inspect.signature(clustering._run_clustering_background).parameters) == [
        "scenario_id", "lang"]


def test_the_key_check_has_no_branch_that_cannot_run_and_the_settings_one_parser():
    """A4-13: WRITE_API_KEY is required at import, so `require_api_key` could never answer
    503 for its absence; and five settings had each their own try/except beside `_env_int`."""
    from api import core
    assert "status_code=503" not in inspect.getsource(core.require_api_key)
    src = inspect.getsource(core)
    for name in ("RAG_MIN_SIMILARITY", "POPULATE_FEDERATION_BUDGET", "EXHAUSTIVE_FEDERATION_BUDGET"):
        assert f'{name} = _env_float("{name}",' in src, name
    for name in ("_SLOW_REQUEST_MS", "_TRUSTED_PROXY_HOPS"):
        assert re.search(rf'{name} = _env_int\("{name.lstrip("_")}",', src), name


def test_a_decimal_setting_falls_back_on_its_default(monkeypatch):
    from api import core
    monkeypatch.setenv("WP28_PROBE_FLOAT", "0.5")
    assert core._env_float("WP28_PROBE_FLOAT", 0.18) == 0.5
    monkeypatch.setenv("WP28_PROBE_FLOAT", "not a number")
    assert core._env_float("WP28_PROBE_FLOAT", 0.18) == 0.18
    monkeypatch.setenv("WP28_PROBE_FLOAT", "-3")
    assert core._env_float("WP28_PROBE_FLOAT", 600.0, minimum=1.0) == 1.0
    monkeypatch.delenv("WP28_PROBE_FLOAT")
    assert core._env_float("WP28_PROBE_FLOAT", 600.0) == 600.0


def test_the_connectors_and_the_trainer_keep_no_function_for_a_test_alone():
    """A7-42 and A6-21: the generic CSV parser of the connectors was called by its test
    only, and the local explanation of the model served `/model/predict` only."""
    import data_connectors
    import model_trainer
    assert not hasattr(data_connectors, "_parse_generic_csv")
    assert not hasattr(model_trainer, "explain_prediction")
    assert not hasattr(model_trainer, "explain_background")


# ── The address of the links the API writes (PUBLIC_BASE_URL) ────────────────
def test_the_alert_email_links_to_the_public_base_url(monkeypatch):
    """The digest linked to the production host written by hand, whatever the deployment:
    a staging server's email sent its reader to production."""
    articles = [{"id": 1, "title": "A paper", "year": 2025, "doi": "10.x/1", "url": None}]
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    _s, html, text = main._render_alert_digest("usr-1", articles, 1)
    assert "https://literev-scenario.com/?scenario=usr-1" in html + text
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://staging.example.org/")
    _s, html, text = main._render_alert_digest("usr-1", articles, 1)
    assert "https://staging.example.org/?scenario=usr-1" in html + text
    assert "literev-scenario.com" not in html + text


def test_the_learned_ranking_export_links_to_the_public_base_url(monkeypatch):
    from api import learning
    monkeypatch.setattr(learning, "_get_user_scenario_or_404", lambda sid: {"id": sid, "name": "S"})
    monkeypatch.setattr(learning, "learning_summary", lambda sid, **k: {})
    monkeypatch.setattr(learning, "learned_ranking_rows", lambda sid, **k: [
        {"id": 7, "title": "T", "year": 2024, "journal": "J", "doi": None, "learned_score": 0.9,
         "similarity_score": 0.5, "rerank_score": None, "above_threshold": True}])
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:5173")
    body = learning.export_learned_suggestions("usr-2").body.decode("utf-8-sig")
    assert "http://localhost:5173/scenarios/usr-2?article=7" in body
    assert "literev-scenario.com" not in body
    monkeypatch.delenv("PUBLIC_BASE_URL")
    body = learning.export_learned_suggestions("usr-2").body.decode("utf-8-sig")
    assert "https://literev-scenario.com/scenarios/usr-2?article=7" in body
