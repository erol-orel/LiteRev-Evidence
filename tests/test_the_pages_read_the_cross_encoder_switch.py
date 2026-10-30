"""The pages read the cross-encoder's switch from the server, in the payloads they already load.

The owner, 29 October 2026: "In the relevance scores section, we still see info on the
Cohere rerank. This should be removed as we have muted everything related to it." The
cross-encoder had been switched off (`COHERE_RERANK_ENABLED`), yet the scenario page still
showed a rerank line, a "Cohere (rerank)" light, a dormant threshold and an "off" badge, and
the search page a "Refining the ranking (Cohere)" step. The scenario page guessed the switch
from a field of `/rerank/status`, a second read that arrived after the rest of the page.

One source of truth now: the server's switch (`scenario_store.cross_encoder_enabled`, read
at the time of the request), served as `cross_encoder_enabled` in the scenario's detail
(both kinds of scenario) and in `/search/limits`, which the search page loads when it opens.
No new request. Off, the interface shows nothing of a rerank (frontend/src/lib/crossEncoder.ts,
and the vitest files RelevanceSection.test.tsx and SearchRerank.test.tsx); the scores and the
threshold stored stay in the database, untouched.
"""
import datetime as dt

import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api import gesica as G  # noqa: E402
from api import relevance as R  # noqa: E402
from api import sources as SRC  # noqa: E402
from conftest import patch_app  # noqa: E402

SID = "usr-ce-switch-0001"


def test_the_search_page_reads_it_with_its_limits(monkeypatch):
    assert SRC.search_limits()["cross_encoder_enabled"] is False
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    assert SRC.search_limits()["cross_encoder_enabled"] is True


def test_the_route_serves_it(monkeypatch):
    from fastapi.testclient import TestClient

    j = TestClient(main.app).get("/search/limits").json()
    assert j["cross_encoder_enabled"] is False
    assert {"per_source", "ranked_per_source", "budget_s"} <= set(j), "the limits are still there"


def _counts() -> dict:
    return {"total": 3, "with_fulltext": 0, "years_covered": 1, "journals_count": 1,
            "year_min": 2021, "year_max": 2021}


def test_a_user_scenario_detail_carries_it_read_at_the_request(monkeypatch):
    row = {"id": SID, "name": "Switch", "query": "avian influenza AND poultry workers",
           "mode": "boolean", "kind": "review", "filters": {}, "pinned": False,
           "created_at": dt.datetime(2026, 10, 29), "created_ip": None}
    patch_app(monkeypatch, "_get_user_scenario_or_404", lambda sid: row)
    patch_app(monkeypatch, "scenario_counts", lambda sid: _counts())
    assert main.get_user_scenario_detail(SID)["cross_encoder_enabled"] is False
    # Read at the request, not frozen at import: switching it on is seen on the next read.
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    assert main.get_user_scenario_detail(SID)["cross_encoder_enabled"] is True


class _Rows:
    def mappings(self):
        return self

    def first(self):
        return {"total": 0, "with_fulltext": 0, "years_covered": 0, "journals_count": 0,
                "year_min": None, "year_max": None}


class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, *a, **k):
        return _Rows()


class _Engine:
    def connect(self):
        return _Conn()


def test_a_catalogue_scenario_detail_carries_it_too(monkeypatch):
    monkeypatch.setattr(G, "engine", _Engine())
    monkeypatch.setattr(G, "_get_db_gesica_scenario_or_404", lambda sid, conn: {"title": "Catalogue"})
    assert G.get_scenario_detail("gesica-1")["cross_encoder_enabled"] is False
    monkeypatch.setattr(R, "CROSS_ENCODER_ENABLED", True)
    assert G.get_scenario_detail("gesica-1")["cross_encoder_enabled"] is True


def test_the_scenario_page_takes_it_from_the_detail_and_nowhere_else():
    """The `disabled` field of `/rerank/status` is no longer how the page knows: a save made
    before that read came back used to send the in-force 0 over the stored threshold."""
    import pathlib

    src = (pathlib.Path(__file__).resolve().parents[1] / "frontend" / "src" / "components"
           / "ScenarioDetailPage.tsx").read_text(encoding="utf-8")
    assert "<CrossEncoderContext.Provider value={crossEncoderOnIn(detail)}>" in src
    assert "coverage?.disabled" not in src and "disabled: s.disabled" not in src
    assert "const rerankLive = ceOn;" in src
