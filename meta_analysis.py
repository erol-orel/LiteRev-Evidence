"""Random-effects meta-analysis, the statistics alone: pure, standard library only.

Two callers pool effects with the same method, so the method lives here once:

  - `api/pooling.py`, the proportions and odds ratios of the extraction (on the logit and the
    log scale);
  - `seir_model.py`, the epidemiological parameters (R0, durations on the log scale, the case
    fatality on the logit scale), which the SEIR projection reads.

`seir_model` is pure and imports nothing from the `api` package (whose modules run their DDL
at import), so the statistics cannot stay inside `api/pooling.py`; that module re-exports
every name below, unchanged.

The method is the standard one: DerSimonian-Laird for the between-study variance tau2, the
Hartung-Knapp-Sidik-Jonkman interval on k-1 degrees of freedom with the safeguard that it is
never narrower than the DerSimonian-Laird one, and a 95% prediction interval on k-2 degrees of
freedom (where the effect of a NEW study would fall). The distribution helpers need no scipy;
`tests/test_pooling.py` checks them against `scipy` and the pooling against `statsmodels`.
"""
from __future__ import annotations

import math
from typing import Any

#: Two-sided 95% critical values of Student's t. Exact to 4 decimals up to 30 degrees of
#: freedom; beyond that interpolated in 1/df between the usual table points (error < 0.002).
_T975 = {1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706, 6: 2.4469, 7: 2.3646, 8: 2.3060,
         9: 2.2622, 10: 2.2281, 11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314,
         16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930, 20: 2.0860, 21: 2.0796, 22: 2.0739,
         23: 2.0687, 24: 2.0639, 25: 2.0595, 26: 2.0555, 27: 2.0518, 28: 2.0484, 29: 2.0452,
         30: 2.0423}
_T_TAIL = [(30, 2.0423), (40, 2.0211), (60, 2.0003), (120, 1.9799), (10 ** 9, 1.9600)]


def t975(df: int) -> float:
    if df < 1:
        raise ValueError("degrees of freedom must be at least 1")
    if df in _T975:
        return _T975[df]
    for (d0, t0), (d1, t1) in zip(_T_TAIL, _T_TAIL[1:], strict=False):
        if d0 <= df <= d1:
            f = (1 / df - 1 / d0) / (1 / d1 - 1 / d0)
            return t0 + f * (t1 - t0)
    return 1.96


def _gammainc_lower_series(a: float, x: float) -> float:
    term = total = 1.0 / a
    n = a
    for _ in range(500):
        n += 1
        term *= x / n
        total += term
        if abs(term) < abs(total) * 1e-14:
            break
    return total * math.exp(-x + a * math.log(x) - math.lgamma(a))


def _gammainc_upper_cf(a: float, x: float) -> float:
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for i in range(1, 500):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def chi2_sf(x: float, df: int) -> float:
    """P(chi-square with `df` degrees of freedom > x): the p-value of the heterogeneity test."""
    if df < 1 or x <= 0:
        return 1.0
    a, half = df / 2.0, x / 2.0
    if half < a + 1:
        return max(0.0, min(1.0, 1.0 - _gammainc_lower_series(a, half)))
    return max(0.0, min(1.0, _gammainc_upper_cf(a, half)))


def pool_effects(ys: list[float], vs: list[float]) -> dict[str, Any]:
    """Random-effects pooling of effects `ys` with variances `vs`.

    tau2 by DerSimonian-Laird. The interval is Hartung-Knapp-Sidik-Jonkman, on k-1 degrees of
    freedom, never narrower than the DerSimonian-Laird interval. The prediction interval (k >= 3)
    uses k-2 degrees of freedom. Returns the weights (percent) too."""
    k = len(ys)
    if k < 2 or len(vs) != k or any(v <= 0 for v in vs):
        raise ValueError("pooling needs at least two effects with positive variances")
    w = [1.0 / v for v in vs]
    sw = sum(w)
    y_fe = sum(wi * yi for wi, yi in zip(w, ys, strict=True)) / sw
    q = sum(wi * (yi - y_fe) ** 2 for wi, yi in zip(w, ys, strict=True))
    df = k - 1
    c = sw - sum(wi * wi for wi in w) / sw
    tau2 = max(0.0, (q - df) / c) if c > 0 else 0.0
    ws = [1.0 / (v + tau2) for v in vs]
    sws = sum(ws)
    mu = sum(wi * yi for wi, yi in zip(ws, ys, strict=True)) / sws
    se_dl = math.sqrt(1.0 / sws)
    q_hk = sum(wi * (yi - mu) ** 2 for wi, yi in zip(ws, ys, strict=True)) / df
    se = math.sqrt(max(q_hk, 1.0) / sws)
    tc = t975(df)
    out: dict[str, Any] = {
        "k": k, "mu": mu, "se": se, "se_dl": se_dl, "ci": (mu - tc * se, mu + tc * se),
        "tau2": tau2, "Q": q, "df": df, "p_Q": chi2_sf(q, df),
        "I2": max(0.0, (q - df) / q * 100.0) if q > 0 else 0.0,
        "weights_pct": [wi / sws * 100.0 for wi in ws], "pi": None,
    }
    if k >= 3:
        half = t975(k - 2) * math.sqrt(tau2 + se * se)
        out["pi"] = (mu - half, mu + half)
    return out


def heterogeneity_band(i2: float) -> str:
    """I2 in words (Higgins), so the number is not read without its meaning."""
    return "low" if i2 < 25 else "moderate" if i2 < 50 else "substantial" if i2 < 75 else "considerable"
