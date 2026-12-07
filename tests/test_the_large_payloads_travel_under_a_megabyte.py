"""The knowledge graph and the PICO list travel under a megabyte (WP-19, audit A0-14).

Measured on 28 October without compression: 3.97 MB for the knowledge graph of the COVID
scenario (400 nodes and nearly every pair of them above the 0.35 edge threshold) and 1.23 MB
for a page of the PICO list. WP-15 compressed the answers; the plan asked to measure them
again and to change their format only if they stayed above 1 MB. They do not: the graph
compresses about tenfold (its edges repeat the same keys and node ids), the PICO list about
threefold. These tests pin the measurement, through the application's own middleware.

Since 6 November 2026 a link is one of an article's k nearest neighbours, not every pair
above a cosine: the densest graph the route can serve (k at its bound) holds at most
400 x k links, and travels under a megabyte before any compression.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("fastapi")

import main
from conftest import patch_app

DOCS = Path(__file__).resolve().parents[1] / "docs"
WORDS = re.findall(r"[A-Za-z]{3,}", " ".join(p.read_text(encoding="utf-8") for p in DOCS.glob("*.md")))
RNG = np.random.RandomState(0)


def _sentence(n: int) -> str:
    return " ".join(WORDS[i] for i in RNG.randint(0, len(WORDS), n))


def _wire(r) -> int:
    """The bytes the answer took on the wire (compressed when it was)."""
    return int(r.num_bytes_downloaded)


def test_the_densest_knowledge_graph_travels_under_a_megabyte(monkeypatch):
    from fastapi.testclient import TestClient

    from api import knowledge_graph as KG
    base = RNG.normal(size=64)
    rows = [{"id": 1_000_000 + int(RNG.randint(0, 900_000)), "title": _sentence(14), "year": 2020,
             "journal": _sentence(3), "design": "cohort", "quality_score": 0.5,
             "emb_str": "[" + ",".join(f"{x:.6f}" for x in 0.7 * base + 0.3 * RNG.normal(size=64)) + "]"}
            for _ in range(400)]
    kg = KG._build_knowledge_graph("usr-kg", rows, 0.0, 41000)
    patch_app(monkeypatch, "_get_user_scenario_or_404", lambda sid: {"id": sid})
    patch_app(monkeypatch, "_load_viz_cache", lambda sid, col, ttl=None: kg)
    r = TestClient(main.app).get(f"/user-scenarios/usr-kg/knowledge-graph?k={KG.KG_MAX_K}",
                                 headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers.get("content-encoding") == "gzip"
    body = r.json()
    assert body["k"] == KG.KG_MAX_K and "_knn" not in body
    # Every pair of these 400 near-identical vectors used to be a link: 79,800, 3.97 MB.
    assert 400 * KG.KG_MAX_K // 2 <= body["n_edges"] <= 400 * KG.KG_MAX_K < 400 * 399 // 2
    assert len(r.content) < 1_000_000, f"{len(r.content)} bytes before compression"
    assert _wire(r) < 1_000_000, f"{_wire(r)} bytes on the wire"


def test_a_page_of_the_pico_list_travels_under_a_megabyte(monkeypatch):
    """A page of 3,000 relevant articles with their PICO, two and a half times production's
    page of 1.23 MB, still travels under a megabyte."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import core
    arts = [{"id": 1_000_000 + i, "title": _sentence(14), "year": 2021, "source": "pubmed",
             "authors": ", ".join(_sentence(2) for _ in range(5)), "doi": f"10.1000/j.{i}",
             "journal": _sentence(4), "study_design": "cohort", "pico_confidence": 0.8,
             "P": _sentence(18), "I": _sentence(12), "C": _sentence(8), "O": _sentence(14),
             "pico_notes": _sentence(10), "has_pico": True, "pico_extracted_at": "2026-10-01T10:00:00",
             "screening_status": None} for i in range(3000)]
    app = FastAPI()
    app.add_middleware(core.CompressionMiddleware, minimum_size=core.GZIP_MINIMUM_SIZE,
                       compresslevel=core.GZIP_COMPRESS_LEVEL)
    app.get("/pico-bulk")(lambda: {"scope": "relevant", "total": 3000, "articles": arts})
    r = TestClient(app).get("/pico-bulk", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip" and len(r.content) > 2_500_000
    assert _wire(r) < 1_000_000, f"{_wire(r)} bytes on the wire"
