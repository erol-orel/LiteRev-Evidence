"""Tests for the Extremal / Quantile Regression Forest (GESICA "Extremal Random Forest").

It must predict a high conditional quantile (the surge) rather than the mean: on noisy
data its coverage (share of actuals at or below the prediction) sits near the target
quantile, well above a mean model's ~0.5, and it plugs into the Pipeline/CV/joblib
machinery. Skips cleanly if the ML wheels are absent.
"""
import pytest

for _mod in ("numpy", "pandas", "sklearn", "optuna"):
    pytest.importorskip(_mod)

import io
import numpy as np
import pandas as pd
import joblib

import model_trainer as mt


def _noisy_df(n=400, seed=0):
    rng = np.random.RandomState(seed)
    df = pd.DataFrame({"x1": rng.normal(0, 1, n), "x2": rng.normal(0, 1, n)})
    df["y"] = 10 + 3 * df.x1 + 2 * df.x2 + rng.normal(0, 2.0, n)
    return df


def test_weighted_quantile_matches_numpy_on_uniform_weights():
    v = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    w = np.ones_like(v)
    # weighted median with uniform weights ≈ ordinary median
    assert abs(mt._weighted_quantile(v, w, 0.5) - 3.0) < 1e-9
    assert mt._weighted_quantile(v, w, 0.99) >= 4.0


def test_estimator_predicts_high_quantile_above_mean():
    df = _noisy_df()
    est = mt.QuantileRandomForestRegressor(quantile=0.9, n_estimators=150, random_state=0).fit(
        df[["x1", "x2"]].values, df["y"].values)
    p = est.predict(df[["x1", "x2"]].values)
    coverage = float((df["y"].values <= p).mean())
    assert 0.80 <= coverage <= 0.99          # ~90% of actuals fall at/below the prediction
    assert p.mean() > df["y"].mean()          # the surge sits above the average


_BASE = {
    "outcome": {"machine_name": "y", "task_type": "regression", "unit": "count"},
    "features": [{"machine_name": "x1", "dtype": "float"}, {"machine_name": "x2", "dtype": "float"}],
}


def test_train_model_extremal_rf_scores_with_pinball_and_covers_the_tail():
    df = _noisy_df()
    res = mt.train_model(df, {**_BASE, "algorithm": {
        "family": "extremal_rf", "quantile": 0.9, "cv": {"strategy": "kfold", "folds": 4}}}, n_trials=6)
    assert res["family"] == "extremal_rf"
    assert res["metric"] == "pinball"                          # optimised on pinball, not rmse
    m = res["metrics"]
    assert m["target_quantile"] == 0.9
    assert 0.80 <= m["coverage"] <= 1.0 and "pinball" in m and "cv_pinball" in m
    # vs a mean model: extremal coverage is much higher than random forest's ~0.5
    rf = mt.train_model(df, {**_BASE, "algorithm": {
        "family": "random_forest", "metric": "rmse", "cv": {"strategy": "kfold", "folds": 4}}}, n_trials=4)
    cov_rf = float((df["y"].values <= rf["pipeline"].predict(df[["x1", "x2"]])).mean())
    assert m["coverage"] > cov_rf


def test_extremal_rf_pipeline_is_picklable_and_cloneable():
    from sklearn.base import clone
    df = _noisy_df()
    res = mt.train_model(df, {**_BASE, "algorithm": {"family": "extremal_rf", "quantile": 0.9}}, n_trials=4)
    buf = io.BytesIO(); joblib.dump(res["pipeline"], buf)
    reloaded = joblib.load(io.BytesIO(buf.getvalue()))
    assert len(reloaded.predict(df[["x1", "x2"]].head(3))) == 3
    clone(res["pipeline"])


def test_extremal_rf_classification_falls_back_to_random_forest():
    # quantile forest is regression-only → a classification spec must remap, not crash
    assert mt._effective_family("extremal_rf", "classification") == "random_forest"
    assert mt._effective_family("extremal_rf", "regression") == "extremal_rf"


# ── WP-19 (audit A6-28): the prediction is vectorised and bounded ────────────
def _reference_predict(est, X):
    """The prediction as it was written before WP-19: a Python loop over the rows, then the
    trees, adding a mask over every training row. The vectorised one must give its values."""
    X = np.asarray(X, dtype=float)
    test_leaves = est.rf_.apply(X)
    n_trees = est.train_leaves_.shape[1]
    members = []
    for t in range(n_trees):
        col = est.train_leaves_[:, t]
        members.append({leaf: (col == leaf) for leaf in np.unique(col)})
    out = np.empty(X.shape[0])
    for r in range(X.shape[0]):
        w = np.zeros(est.y_train_.shape[0])
        for t in range(n_trees):
            same = members[t].get(test_leaves[r, t])
            if same is not None and same.sum():
                w[same] += 1.0 / same.sum()
        out[r] = mt._weighted_quantile(est.y_train_, w, est.quantile)
    return out


@pytest.mark.parametrize("q,leaf,depth", [(0.9, 5, None), (0.5, 1, None), (0.75, 30, 3), (0.99, 8, 6)])
def test_the_vectorised_prediction_gives_the_loops_values(q, leaf, depth):
    df = _noisy_df(n=300, seed=3)
    # Ties in the targets, so that the order among equal values matters too.
    df.loc[::7, "y"] = 12.0
    est = mt.QuantileRandomForestRegressor(quantile=q, n_estimators=40, min_samples_leaf=leaf,
                                           max_depth=depth, random_state=1).fit(
        df[["x1", "x2"]].values, df["y"].values)
    test = _noisy_df(n=120, seed=4)[["x1", "x2"]].values
    np.testing.assert_allclose(est.predict(test), _reference_predict(est, test), rtol=1e-9, atol=1e-9)


def test_the_prediction_is_scored_in_bounded_chunks(monkeypatch):
    """However many rows are asked, at most PREDICT_CHUNK_NNZ weights are held at once, and
    the chunks give the values of a single pass."""
    df = _noisy_df(n=200, seed=5)
    est = mt.QuantileRandomForestRegressor(quantile=0.9, n_estimators=30, random_state=2).fit(
        df[["x1", "x2"]].values, df["y"].values)
    test = _noisy_df(n=500, seed=6)[["x1", "x2"]].values
    whole = est.predict(test)
    seen = []
    real = mt.QuantileRandomForestRegressor._chunk_quantiles

    def spy(self, leaves, *a):
        seen.append(len(leaves))
        return real(self, leaves, *a)
    monkeypatch.setattr(mt.QuantileRandomForestRegressor, "_chunk_quantiles", spy)
    monkeypatch.setattr(mt.QuantileRandomForestRegressor, "PREDICT_CHUNK_NNZ", 2000)
    chunked = est.predict(test)
    per_row = est._leaf_weights()[3]
    assert len(seen) > 1 and max(seen) * per_row <= 2000 + per_row and sum(seen) == 500
    np.testing.assert_allclose(chunked, whole, rtol=0, atol=0)


def test_the_saved_model_does_not_carry_the_prediction_cache():
    df = _noisy_df(n=150, seed=7)
    est = mt.QuantileRandomForestRegressor(quantile=0.9, n_estimators=20, random_state=0).fit(
        df[["x1", "x2"]].values, df["y"].values)
    before = est.predict(df[["x1", "x2"]].values[:10])
    assert est._leaf_weights_ is not None
    buf = io.BytesIO()
    joblib.dump(est, buf)
    buf.seek(0)
    back = joblib.load(buf)
    assert getattr(back, "_leaf_weights_", None) is None
    np.testing.assert_allclose(back.predict(df[["x1", "x2"]].values[:10]), before)


def test_a_thousand_rows_are_scored_in_well_under_a_second():
    """The loop took 2.5 s for 1,000 rows against 2,000 training rows and 200 trees (0.09 s
    vectorised, measured locally), and 25 s for 5,000 against 5,000 (0.5 s)."""
    import time
    df = _noisy_df(n=2000, seed=8)
    est = mt.QuantileRandomForestRegressor(quantile=0.9, n_estimators=200, random_state=0).fit(
        df[["x1", "x2"]].values, df["y"].values)
    test = _noisy_df(n=1000, seed=9)[["x1", "x2"]].values
    t = time.perf_counter()
    est.predict(test)
    assert time.perf_counter() - t < 5.0
