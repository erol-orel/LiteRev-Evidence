"""The thematic map: UMAP in a process that is stopped, and no article at the centroid (WP-19).

A7-13: UMAP ran in a daemon thread joined with a 60 s timeout; past it the clustering fell
back to K-Means and PCA while UMAP went on beside it, holding a core and its memory. It now
runs in a process of its own (`api.umap_projection`), terminated at UMAP_TIMEOUT_S, and is
not started above UMAP_MAX_DOCS, a size measured to run past the timeout. The payload says
how the map was drawn (`projection`).

A7-14: an article without a stored vector was placed at the corpus centroid. It is now left
out of the map drawn from the vectors and counted (`n_docs_no_vector`); when fewer than half
the articles have a vector, the map is drawn from TF-IDF for all of them.
"""
from __future__ import annotations

import subprocess

import numpy as np
import pytest

pytest.importorskip("sklearn")

from api import clustering as C  # noqa: E402

WORDS = "influenza surveillance wastewater hospital vaccination outbreak model cohort trial".split()


def _docs(n: int, with_vector=lambda i: True):
    rnd = np.random.RandomState(0)
    out = []
    for i in range(n):
        vec = rnd.rand(8) + (i % 3)
        out.append({"id": i + 1, "title": f"Doc {i} " + " ".join(WORDS[(i + k) % len(WORDS)] for k in range(3)),
                    "abstract": " ".join(WORDS[(i * 3 + k) % len(WORDS)] for k in range(40)),
                    "year": 2015, "journal": "J",
                    "embedding_str": ("[" + ",".join(f"{x:.4f}" for x in vec) + "]") if with_vector(i) else None})
    return out


def _texts(docs):
    return [f"{d['title']} {d['abstract']}" for d in docs]


@pytest.fixture()
def processes(monkeypatch):
    """Every process the clustering starts, kept to be looked at."""
    started = []
    real = subprocess.Popen

    class _Recorded(real):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            started.append(self)
    monkeypatch.setattr(subprocess, "Popen", _Recorded)
    return started


def test_umap_is_terminated_at_its_timeout(processes, tmp_path, monkeypatch):
    # A worker that never ends, in place of UMAP: the process is killed at the timeout.
    slow = tmp_path / "api"
    slow.mkdir()
    (slow / "__init__.py").write_text("")
    (slow / "umap_projection.py").write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setattr(C, "_REPO_ROOT", tmp_path)
    out, info = C._umap_2d(np.zeros((20, 4), dtype=np.float32), 5, timeout=1.0)
    assert out is None and info["status"] == "timeout" and info["timeout_s"] == 1.0
    assert len(processes) == 1 and processes[0].poll() is not None, "the process is gone, not left running"


def test_umap_is_not_started_above_its_measured_size(processes, monkeypatch):
    monkeypatch.setattr(C, "UMAP_MAX_DOCS", 10)
    out, info = C._umap_2d(np.zeros((11, 4), dtype=np.float32), 5)
    assert out is None and info == {"timeout_s": C.UMAP_TIMEOUT_S, "max_docs": 10, "status": "skipped"}
    assert processes == []


def test_a_map_drawn_without_umap_says_so(monkeypatch):
    monkeypatch.setattr(C, "_umap_2d", lambda m, n, timeout=None: (None, {"status": "timeout", "timeout_s": 60,
                                                                         "max_docs": 8000, "seconds": 60.0}))
    docs = _docs(30)
    cc = C._cluster_core(docs, _texts(docs), tfidf_min_df=1)
    assert cc["method"] == "kmeans_fallback" and len(cc["labels"]) == 30 and cc["embedding_2d"].shape == (30, 2)
    assert cc["projection"] == {"method": "pca", "umap": {"status": "timeout", "timeout_s": 60, "max_docs": 8000,
                                                          "seconds": 60.0}}
    payload = C._build_clusters_payload("usr-x", docs, cc, n_docs_total=30)
    assert payload["projection"]["method"] == "pca" and payload["projection"]["umap"]["status"] == "timeout"


def test_an_article_without_a_vector_is_left_out_and_counted(monkeypatch):
    seen = {}

    def fake_umap(matrix, n_neighbors, timeout=None):
        seen["rows"] = matrix.shape[0]
        return np.random.RandomState(1).rand(matrix.shape[0], 2), {"status": "done"}
    monkeypatch.setattr(C, "_umap_2d", fake_umap)
    docs = _docs(40, with_vector=lambda i: i % 4 != 0)                # 10 of 40 without
    cc = C._cluster_core(docs, _texts(docs), tfidf_min_df=1)
    assert seen["rows"] == 30 and cc["n_no_vector"] == 10
    assert [d["id"] for d in cc["docs"]] == [d["id"] for d in docs if d["embedding_str"]]
    assert cc["X_dense"].shape[0] == 30 and len(cc["labels"]) == 30
    payload = C._build_clusters_payload("usr-x", docs, cc, n_docs_total=45, n_docs_no_abstract=5)
    points = [p["id"] for c in payload["clusters"] for p in c["points"]]
    assert sorted(points) == sorted(d["id"] for d in cc["docs"]), "no article of the 10 is on the map"
    assert payload["n_docs"] == 30 and payload["n_docs_no_vector"] == 10
    assert payload["n_docs_left_out"] == 15 and payload["n_docs_capped"] == 0

    # Fewer than half with a vector: the map is drawn from TF-IDF, for all of them.
    docs = _docs(40, with_vector=lambda i: i % 4 == 0)
    cc = C._cluster_core(docs, _texts(docs), tfidf_min_df=1)
    assert cc["embedding_source"] == "tfidf" and cc["n_no_vector"] == 0 and len(cc["docs"]) == 40
    assert seen["rows"] == 40


def test_umap_runs_in_its_process_and_draws_the_map():
    pytest.importorskip("umap")
    rng = np.random.RandomState(0)
    centres = rng.normal(size=(3, 16))
    m = (centres[rng.randint(0, 3, 60)] + 0.1 * rng.normal(size=(60, 16))).astype(np.float32)
    out, info = C._umap_2d(m, 8, timeout=300)
    assert info["status"] == "done", info
    assert out.shape == (60, 2) and np.isfinite(out).all()


def test_the_api_no_longer_warms_umap_in_its_own_process():
    import inspect

    from api import schema_boot
    src = inspect.getsource(schema_boot._warm_clustering_kernels)
    assert "import umap" not in src and "hdbscan" in src
