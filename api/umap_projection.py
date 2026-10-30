"""UMAP's 2D projection of a clustering, in a process of its own (WP-19, audit A7-13).

It ran in a daemon thread of the API, joined with a 60 s timeout: past the timeout the
clustering fell back to K-Means and PCA while UMAP went on computing beside it, holding
its memory and a core, and nothing could stop a thread. In a process of its own it is
terminated at the timeout (`clustering._umap_2d`), and the memory it takes (the nearest
neighbour graph, numba's compiled kernels) leaves with it instead of staying in the
API's resident set.

Run as `python -m api.umap_projection IN.npy OUT.npy N_NEIGHBORS`: it reads the matrix,
writes the (n, 2) projection. It imports numpy and umap only, never the application, so
that it starts without a database or the application's startup work. Not in
`api.MODULES`: nothing in it is served or re-exported.
"""
from __future__ import annotations

import sys


def project(matrix, n_neighbors: int):
    """The 2D projection, with the configuration the clustering has always used."""
    import umap
    reducer = umap.UMAP(n_neighbors=int(n_neighbors), n_components=2, metric="cosine",
                        random_state=42, low_memory=True, n_epochs=200)
    return reducer.fit_transform(matrix)


def run_worker(argv: list[str] | None = None) -> int:
    import numpy as np
    src, dst, n_neighbors = (argv if argv is not None else sys.argv[1:])[:3]
    out = project(np.load(src), int(n_neighbors))
    np.save(dst, np.asarray(out, dtype=np.float64))
    return 0


if __name__ == "__main__":
    sys.exit(run_worker())
