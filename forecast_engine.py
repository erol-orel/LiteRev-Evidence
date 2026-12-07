"""forecast_engine.py - the arithmetic of a forecast, without a database or a network.

A forecast follows one series per service (the weekly influenza cases of a canton, the daily
calls of an emergency line), with other series as its predictors (wastewater, consultations,
weather). This module turns those series into:

- the forecast of the next periods, as quantiles (`forecast_service`): the median and the
  high end (the 90th percentile) of each period to come, from a model trained on the whole
  history again at each run;
- the seasonal baseline the forecast must beat (`seasonal_baseline`): the same weeks of the
  last five seasons, nothing else;
- the scores of every candidate model on past seasons, each forecast made with only what was
  known on its day (`backtest`): the error of the median, the weighted interval score, the
  coverage of the high end, the lead time before the season crosses its strained level, and
  the false alarms;
- the alert level of a value (`alert_level`) against the thresholds of its service, and the
  phase of the season (`season_phase`).

Every forecast is made "as of" a day: the last period observed on that day, each predictor
read only up to what it had published on that day (`exo_lags`, measured on the live feed).
The backtest replays each origin with that same delay, so its scores are those of forecasts
that could really have been made.

Pure: pandas, numpy and scikit-learn only, so the tests run it on small series.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Iterable

ENGINE_VERSION = "2"
#: The quantiles of every forecast. The 10th and 90th make the 80% interval, the 25th and
#: 75th the 50% one; the 90th is "the high end" the alerts and the coverage read.
QUANTILES: tuple[float, ...] = (0.1, 0.25, 0.5, 0.75, 0.9)
HIGH_END = 0.9
#: Alert levels, from the lowest.
LEVELS = ("normal", "strained", "critical")
#: The candidate models scored on past seasons. The seasonal baseline is the bar to clear.
CANDIDATE_BOOSTED = "boosted_quantiles"
CANDIDATE_BOOSTED_TARGET_ONLY = "boosted_quantiles_target_only"
CANDIDATE_PERSISTENCE = "persistence"
CANDIDATE_BASELINE = "seasonal_baseline"
#: The boosted quantiles and the seasonal baseline averaged quantile by quantile (engine 2, 20
#: November 2026): the model's reading of this season, held to the timing of the seasons
#: before. On Geneva's five past seasons it gave the consultations for influenza-like illness
#: their lowest interval score and a better covered high end; it did not warn of the onset
#: earlier (no blend tried did: three weeks out the model's high end crosses too early).
CANDIDATE_ENSEMBLE = "ensemble"
CANDIDATES = (CANDIDATE_BOOSTED, CANDIDATE_BOOSTED_TARGET_ONLY, CANDIDATE_PERSISTENCE, CANDIDATE_ENSEMBLE,
              CANDIDATE_BASELINE)
#: The seasons a baseline and the history thresholds read back.
BASELINE_SEASONS = 5
#: Percentiles of past in-season values where "strained" and "critical" begin, when the
#: service gives neither thresholds nor a capacity.
HISTORY_PCTS = (0.75, 0.90)
#: Shares of the capacity where "strained" and "critical" begin, for a service with one.
CAPACITY_SHARES = (0.85, 0.95)
#: A season runs from 1 July to 30 June; the respiratory window scored is October to May.
SEASON_START_MONTH = 7
DEFAULT_WINDOW = ((10, 1), (5, 31))
#: At most this many periods ahead.
MAX_STEPS = {1: 42, 7: 8}


# ── Series ───────────────────────────────────────────────────────────────────

@dataclass
class Series:
    """A regular series: `dates[i]` starts period i, `step_days` apart (1 or 7); `values[i]`
    is None when the period was not observed."""
    dates: list[date]
    values: list[float | None]
    step_days: int = 1
    name: str = ""

    def __len__(self) -> int:
        return len(self.dates)

    def last_observed(self) -> int | None:
        for i in range(len(self.values) - 1, -1, -1):
            if self.values[i] is not None:
                return i
        return None

    def index_of(self, d: date) -> int | None:
        if not self.dates:
            return None
        k = (d - self.dates[0]).days
        if k < 0 or k % self.step_days:
            return None
        i = k // self.step_days
        return i if i < len(self.dates) else None

    def period_end(self, i: int) -> date:
        return self.dates[i] + timedelta(days=self.step_days - 1)


def _as_date(v: Any) -> date | None:
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def _as_float(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def series_from_rows(rows: Iterable[dict], column: str, step_days: int | None = None,
                     name: str = "") -> Series:
    """A regular series from tidy rows ({"date": ..., column: value}). The step is read from
    the dates (7 when every gap is a multiple of a week) unless given; a period with no value
    stays in the grid as None; several values in one period are averaged."""
    by_day: dict[date, list[float]] = {}
    for r in rows:
        d, v = _as_date(r.get("date")), _as_float(r.get(column))
        if d is None or v is None:
            continue
        by_day.setdefault(d, []).append(v)
    if not by_day:
        return Series([], [], step_days or 1, name)
    days = sorted(by_day)
    if step_days is None:
        gaps = {(b - a).days for a, b in zip(days, days[1:], strict=False)}
        step_days = 7 if gaps and all(g % 7 == 0 for g in gaps) else 1
    first = days[0]
    if step_days == 7:
        first = first - timedelta(days=first.weekday())
    n = (days[-1] - first).days // step_days + 1
    dates = [first + timedelta(days=i * step_days) for i in range(n)]
    sums: list[list[float]] = [[] for _ in range(n)]
    for d, vs in by_day.items():
        sums[(d - first).days // step_days].extend(vs)
    values = [sum(v) / len(v) if v else None for v in sums]
    return Series(dates, values, step_days, name)


def season_of(d: date) -> int:
    """The season a day belongs to, named by the year it starts (1 July)."""
    return d.year if d.month >= SEASON_START_MONTH else d.year - 1


def season_bounds(season: int) -> tuple[date, date]:
    return date(season, SEASON_START_MONTH, 1), date(season + 1, SEASON_START_MONTH, 1) - timedelta(days=1)


def in_window(d: date, window=DEFAULT_WINDOW) -> bool:
    """Is `d` inside the scored window of its season (October to May by default)?"""
    (m1, d1), (m2, d2) = window
    s = season_of(d)
    start = date(s if m1 >= SEASON_START_MONTH else s + 1, m1, d1)
    end = date(s if m2 >= SEASON_START_MONTH else s + 1, m2, d2)
    return start <= d <= end


def window_mean(series: Series, end: date, days: int) -> float | None:
    """The mean of the observed values of `series` whose period starts in (end - days, end]."""
    from bisect import bisect_right
    lo, hi = bisect_right(series.dates, end - timedelta(days=days)), bisect_right(series.dates, end)
    vals = [v for v in series.values[lo:hi] if v is not None]
    return sum(vals) / len(vals) if vals else None


# ── Thresholds and levels ────────────────────────────────────────────────────

def _quantile(values: list[float], q: float) -> float:
    import numpy as np
    return float(np.quantile(np.asarray(values, dtype=float), q))


def history_thresholds(series: Series, before: date, seasons: int = BASELINE_SEASONS,
                       pcts=HISTORY_PCTS, window=DEFAULT_WINDOW) -> tuple[float, float] | None:
    """(strained, critical) from the in-window values of the `seasons` seasons before the
    season of `before`: where the busiest quarter and the busiest tenth of those periods
    began. None with fewer than two seasons of values."""
    first = season_of(before) - seasons
    vals, seen = [], set()
    for d, v in zip(series.dates, series.values, strict=False):
        if v is None or d >= season_bounds(season_of(before))[0] or season_of(d) < first:
            continue
        if in_window(d, window):
            vals.append(v)
            seen.add(season_of(d))
    if len(seen) < 2 or len(vals) < 8:
        return None
    strained, critical = _quantile(vals, pcts[0]), _quantile(vals, pcts[1])
    if critical <= strained:
        critical = strained * 1.25 if strained > 0 else 1.0
    return round(strained, 4), round(critical, 4)


def service_thresholds(series: Series, before: date, *, strained: float | None = None,
                       critical: float | None = None, capacity: float | None = None,
                       window=DEFAULT_WINDOW) -> dict[str, Any] | None:
    """The thresholds of a service and where they come from: those set by hand (`manual`),
    else shares of its capacity (`capacity`), else its history (`history`). None when none of
    the three is available."""
    if strained is not None and critical is not None:
        return {"strained": float(strained), "critical": float(critical), "source": "manual"}
    if capacity:
        return {"strained": round(capacity * CAPACITY_SHARES[0], 4),
                "critical": round(capacity * CAPACITY_SHARES[1], 4), "source": "capacity"}
    h = history_thresholds(series, before, window=window)
    if h is None:
        return None
    return {"strained": h[0], "critical": h[1], "source": "history",
            "seasons": [season_of(before) - BASELINE_SEASONS, season_of(before) - 1]}


def alert_level(value: float | None, thresholds: dict | None) -> str | None:
    """normal, strained or critical; None without a value or thresholds."""
    if value is None or not thresholds:
        return None
    if value >= thresholds["critical"]:
        return "critical"
    if value >= thresholds["strained"]:
        return "strained"
    return "normal"


def worst_level(levels: Iterable[str | None]) -> str | None:
    found = [lv for lv in levels if lv in LEVELS]
    return max(found, key=LEVELS.index) if found else None


#: The five phases of a season, in order.
PHASES = ("before", "rise", "peak", "decline", "after")


def season_phase(series: Series, last: int, median_next: float | None,
                 thresholds: dict | None) -> dict[str, Any] | None:
    """The phase of the season at period `last`, from 1 (before the season) to 5 (after it):
    rising while the forecast climbs toward or above the strained level, at its peak while it
    holds above it, declining while it falls, after once it has crossed it and come back."""
    if thresholds is None or series.values[last] is None:
        return None
    now, strained = series.values[last], thresholds["strained"]
    season = season_of(series.dates[last])
    crossed = any(v is not None and v >= strained and season_of(d) == season
                  for d, v in zip(series.dates[:last + 1], series.values[:last + 1], strict=False))
    nxt = median_next if median_next is not None else now
    if now >= strained:
        if nxt > now * 1.1:
            name = "rise"
        elif nxt < now * 0.9:
            name = "decline"
        else:
            name = "peak"
    elif nxt >= strained or (nxt > now * 1.25 and not crossed):
        name = "rise"
    else:
        name = "after" if crossed else "before"
    return {"phase": PHASES.index(name) + 1, "name": name}


# ── Features ─────────────────────────────────────────────────────────────────

@dataclass
class Setup:
    """How a service is forecast: its series, its predictors and the delays of each, as
    measured on the day of the run."""
    target: Series
    exogenous: dict[str, Series] = field(default_factory=dict)
    #: Days between a period's end and the day its value is known (the target's), and
    #: between the last day a predictor covers and the day it is read (each predictor's).
    target_lag_days: int = 0
    exo_lags: dict[str, int] = field(default_factory=dict)
    horizon_days: int = 14
    window: tuple = DEFAULT_WINDOW
    #: The predictors' features of each origin: they do not depend on the step, and a
    #: backtest asks for the same origin hundreds of times.
    _exo_cache: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def step(self) -> int:
        return self.target.step_days

    @property
    def n_steps(self) -> int:
        """The periods ahead that cover the horizon from the day of the run."""
        n = math.ceil((self.target_lag_days + self.horizon_days) / self.step)
        return max(1, min(n, MAX_STEPS.get(self.step, 42)))

    def as_of(self, i: int) -> date:
        """The day the value of period `i` became known: when a forecast from it was made."""
        return self.target.period_end(i) + timedelta(days=self.target_lag_days)


def _log(v: float | None) -> float:
    return math.log1p(max(v, 0.0)) if v is not None else math.nan


def _season_lag(step: int) -> int:
    return 52 if step == 7 else 364


def feature_names(setup: Setup, with_exogenous: bool = True) -> list[str]:
    names = ["lvl0", "lvl1", "lvl2", "lvl3", "d1", "d2", "mean4", "step", "doy_sin", "doy_cos",
             "ly_target", "ly_origin"]
    if with_exogenous:
        for k in sorted(setup.exogenous):
            names += [f"{k}__lvl", f"{k}__chg"]
    return names


def features(setup: Setup, i: int, h: int, with_exogenous: bool = True) -> list[float] | None:
    """The features of a forecast made at origin `i` (its last observed period) for the
    period `i + h`; None when the origin itself was not observed."""
    t, step = setup.target, setup.step
    if t.values[i] is None:
        return None

    def lvl(k: int) -> float:
        return _log(t.values[k]) if 0 <= k < len(t) else math.nan

    l0, l1, l2, l3 = lvl(i), lvl(i - 1), lvl(i - 2), lvl(i - 3)
    recent = [x for x in (l0, l1, l2, l3) if not math.isnan(x)]
    target_day = t.dates[i] + timedelta(days=h * step)
    doy = 2 * math.pi * (target_day.timetuple().tm_yday / 365.25)
    ly = _season_lag(step)
    row = [l0, l1, l2, l3, l0 - l1, l1 - l2, sum(recent) / len(recent), float(h),
           math.sin(doy), math.cos(doy), lvl(i + h - ly), lvl(i - ly)]
    if with_exogenous:
        row += exogenous_features(setup, i)
    return row


def exogenous_features(setup: Setup, i: int) -> list[float]:
    """The predictors as known on the day a forecast from origin `i` was made: each one's
    last week (two for a weekly one) up to its delay, as a log level and its change on the
    week before."""
    cached = setup._exo_cache.get(i)
    if cached is not None:
        return cached
    made = setup.as_of(i)
    row: list[float] = []
    for k in sorted(setup.exogenous):
        s = setup.exogenous[k]
        end = made - timedelta(days=setup.exo_lags.get(k, 0))
        span = 7 if s.step_days == 1 else 14
        now, before = window_mean(s, end, span), window_mean(s, end - timedelta(days=7), span)
        row += [_log(now), _log(now) - _log(before) if now is not None and before is not None else math.nan]
    setup._exo_cache[i] = row
    return row


def training_rows(setup: Setup, last: int, with_exogenous: bool = True,
                  stride: int = 1) -> tuple[list[list[float]], list[float]]:
    """Every (origin, step) whose target period is observed by period `last`: the features,
    and the change of the log level from the origin to the target."""
    X, y = [], []
    t = setup.target
    for i in range(0, last, stride):
        if t.values[i] is None:
            continue
        for h in range(1, setup.n_steps + 1):
            j = i + h
            if j > last or t.values[j] is None:
                continue
            f = features(setup, i, h, with_exogenous)
            if f is None:
                continue
            X.append(f)
            y.append(_log(t.values[j]) - _log(t.values[i]))
    return X, y


# ── Models ───────────────────────────────────────────────────────────────────

class Fitted:
    """A candidate trained up to a period, able to give the quantiles of the periods after
    any origin up to that period."""

    def __init__(self, setup: Setup, candidate: str, last: int, stride: int = 1):
        self.setup, self.candidate, self.last = setup, candidate, last
        self.rows = 0
        self.models: dict[float, Any] = {}
        self.residuals: dict[int, list[float]] = {}
        if candidate in (CANDIDATE_BOOSTED, CANDIDATE_BOOSTED_TARGET_ONLY, CANDIDATE_ENSEMBLE):
            self._fit_boosted(candidate != CANDIDATE_BOOSTED_TARGET_ONLY, stride)
        elif candidate == CANDIDATE_PERSISTENCE:
            self._fit_persistence()

    def _fit_boosted(self, with_exogenous: bool, stride: int) -> None:
        import numpy as np
        from sklearn.ensemble import HistGradientBoostingRegressor
        self.with_exogenous = with_exogenous
        X, y = training_rows(self.setup, self.last, with_exogenous, stride)
        self.rows = len(y)
        if len(y) < 20:
            raise ValueError(f"not enough history to train ({len(y)} rows)")
        Xa, ya = np.asarray(X, dtype=float), np.asarray(y, dtype=float)
        for q in QUANTILES:
            m = HistGradientBoostingRegressor(loss="quantile", quantile=q, max_iter=150,
                                              learning_rate=0.05, max_depth=3, min_samples_leaf=15,
                                              l2_regularization=1.0, random_state=0)
            m.fit(Xa, ya)
            self.models[q] = m

    def _fit_persistence(self) -> None:
        t = self.setup.target
        for h in range(1, self.setup.n_steps + 1):
            res = [_log(t.values[i + h]) - _log(t.values[i]) for i in range(0, self.last - h + 1)
                   if t.values[i] is not None and t.values[i + h] is not None]
            self.residuals[h] = res
            self.rows += len(res)
        if self.rows < 20:
            raise ValueError(f"not enough history to train ({self.rows} rows)")

    def predict(self, origin: int) -> list[dict[float, float]] | None:
        """For each step 1..n_steps after `origin`, the value at each quantile (sorted, so no
        two cross); None when the origin was not observed."""
        t = self.setup.target
        if t.values[origin] is None:
            return None
        base = _log(t.values[origin])
        steps = range(1, self.setup.n_steps + 1)
        if self.candidate == CANDIDATE_PERSISTENCE:
            by_step = [[base + _quantile(self.residuals.get(h) or [0.0], q) for q in QUANTILES] for h in steps]
        else:
            import numpy as np
            x = np.asarray([features(self.setup, origin, h, self.with_exogenous) for h in steps], dtype=float)
            cols = [self.models[q].predict(x) for q in QUANTILES]
            by_step = [[base + float(c[k]) for c in cols] for k in range(len(steps))]
        path = [{q: max(0.0, math.expm1(v)) for q, v in zip(QUANTILES, sorted(qs), strict=False)} for qs in by_step]
        if self.candidate == CANDIDATE_ENSEMBLE:
            path = [ensemble_point(p, b) for p, b in zip(path, baseline_path(self.setup, origin), strict=False)]
        return path


def ensemble_point(model: dict[float, float], baseline: dict[float, float] | None,
                   weight: float = 0.5) -> dict[float, float]:
    """One period of the ensemble: each quantile the weighted mean of the model's and the
    seasonal baseline's (quantile averaging); the model's alone where the baseline has too few
    seasons. Pure."""
    if not baseline:
        return dict(model)
    vals = sorted(weight * model[q] + (1 - weight) * baseline[q] for q in QUANTILES)
    return dict(zip(QUANTILES, vals, strict=False))


def seasonal_baseline(series: Series, target_day: date, seasons: int = BASELINE_SEASONS
                      ) -> dict[float, float] | None:
    """The seasonal baseline of one period: the quantiles of the values of the same weeks
    (one week either side) in the `seasons` seasons before. None with fewer than three."""
    vals = []
    for s in range(1, seasons + 1):
        centre = target_day - timedelta(days=364 * s)
        for d, v in zip(series.dates, series.values, strict=False):
            if v is not None and abs((d - centre).days) <= 7:
                vals.append(v)
    if len(vals) < 3:
        return None
    return {q: max(0.0, _quantile(vals, q)) for q in QUANTILES}


def baseline_path(setup: Setup, origin: int) -> list[dict[float, float] | None]:
    t = setup.target
    return [seasonal_baseline(t, t.dates[origin] + timedelta(days=h * setup.step))
            for h in range(1, setup.n_steps + 1)]


# ── The forecast of the day ──────────────────────────────────────────────────

def _q_key(q: float) -> str:
    return f"{q:g}"


def forecast_service(setup: Setup, candidate: str = CANDIDATE_BOOSTED, *,
                     thresholds: dict | None = None, tail: int = 26) -> dict[str, Any]:
    """The forecast made from the last observed period of the service: the periods ahead
    with their quantiles, the seasonal baseline of the same periods, the levels now, expected
    (the median's worst) and at the high end (the 90th percentile's worst), the phase of the
    season, the recent observations, and how the model was trained."""
    t = setup.target
    last = t.last_observed()
    if last is None:
        return {"state": "no_data"}
    dates = [t.dates[last] + timedelta(days=h * setup.step) for h in range(1, setup.n_steps + 1)]
    fitted_with = candidate
    try:
        if candidate == CANDIDATE_BASELINE:
            path = baseline_path(setup, last)
            if any(p is None for p in path):
                raise ValueError("not enough seasons for the seasonal baseline")
            rows = 0
        else:
            f = Fitted(setup, candidate, last)
            path, rows = f.predict(last), f.rows
    except ValueError as e:
        # A service with too little history for the model falls back to its baseline, and says so.
        path = baseline_path(setup, last)
        if any(p is None for p in path):
            return {"state": "not_enough_history", "detail": str(e),
                    "last_observed": {"date": t.dates[last].isoformat(), "value": t.values[last]}}
        fitted_with, rows = CANDIDATE_BASELINE, 0
    base = baseline_path(setup, last)
    q = {_q_key(qq): [round(p[qq], 4) for p in path] for qq in QUANTILES}
    medians, highs = q[_q_key(0.5)], q[_q_key(HIGH_END)]
    out: dict[str, Any] = {
        "state": "done",
        "step_days": setup.step,
        "last_observed": {"date": t.dates[last].isoformat(), "value": t.values[last]},
        "dates": [d.isoformat() for d in dates],
        "quantiles": q,
        "baseline": ({_q_key(qq): [round(p[qq], 4) for p in base] for qq in QUANTILES}
                     if all(p is not None for p in base) else None),
        "observed": [{"date": t.dates[k].isoformat(), "value": t.values[k]}
                     for k in range(max(0, last - tail + 1), last + 1)],
        "model": {"candidate": fitted_with, "asked": candidate, "trained_rows": rows,
                  "trained_from": t.dates[0].isoformat(), "trained_to": t.dates[last].isoformat(),
                  "features": feature_names(setup, fitted_with != CANDIDATE_BOOSTED_TARGET_ONLY)
                  if fitted_with in (CANDIDATE_BOOSTED, CANDIDATE_BOOSTED_TARGET_ONLY, CANDIDATE_ENSEMBLE) else [],
                  "n_steps": setup.n_steps, "horizon_days": setup.horizon_days,
                  "target_lag_days": setup.target_lag_days, "exo_lags": dict(setup.exo_lags),
                  "quantiles": list(QUANTILES), "engine": ENGINE_VERSION},
        "thresholds": thresholds,
    }
    if thresholds:
        out["level_now"] = alert_level(t.values[last], thresholds)
        out["level_expected"] = worst_level(alert_level(v, thresholds) for v in medians)
        out["level_high_end"] = worst_level(alert_level(v, thresholds) for v in highs)
        crossing = next((d for d, v in zip(out["dates"], highs, strict=False) if v >= thresholds["strained"]), None)
        out["strained_from"] = crossing
        out["phase"] = season_phase(t, last, medians[0] if medians else None, thresholds)
    return out


# ── Scores on past seasons ───────────────────────────────────────────────────

def interval_score(y: float, lo: float, hi: float, alpha: float) -> float:
    return (hi - lo) + (2 / alpha) * max(0.0, lo - y) + (2 / alpha) * max(0.0, y - hi)


def wis(y: float, q: dict[float, float]) -> float:
    """The weighted interval score of one forecast (Bracher et al. 2021): the median's error
    and the 50% and 80% intervals, each weighted by half its alpha. Lower is better, and a
    forecast cannot lower it by widening its intervals."""
    pairs = [(0.25, 0.75), (0.1, 0.9)]
    total = 0.5 * abs(y - q[0.5])
    for lo, hi in pairs:
        alpha = 1 - (hi - lo)
        total += (alpha / 2) * interval_score(y, q[lo], q[hi], alpha)
    return total / (len(pairs) + 0.5)


def lead_time_days(crossing_by_origin: dict[int, int | None], onset: int | None, step: int,
                   n_steps: int) -> int | None:
    """How long before the season crossed its strained level (period `onset`) the forecasts
    said it would, and kept saying it: the run of origins just before the onset whose high end
    first crosses within one period of the true onset. A forecast that cries wolf too early,
    or too late, or not at all, ends the run. None for a season that never crossed."""
    if onset is None:
        return None
    lead = 0
    for k in range(1, n_steps + 1):
        cross = crossing_by_origin.get(onset - k)
        if cross is not None and abs(cross - onset) <= 1:
            lead = k * step
        else:
            break
    return lead


def _season_scores(points: list[dict], thresholds: dict | None, step: int, n_steps: int,
                   crossing_by_origin: dict[int, int | None], onset: int | None) -> dict[str, Any]:
    """The scores of one candidate over one season, from its (origin, step, observed,
    quantiles) points."""
    if not points:
        return {"n": 0}
    n = len(points)
    mae = sum(abs(p["y"] - p["q"][0.5]) for p in points) / n
    out: dict[str, Any] = {
        "n": n,
        "mae": round(mae, 4),
        "wis": round(sum(wis(p["y"], p["q"]) for p in points) / n, 4),
        "coverage_80": round(sum(p["q"][0.1] <= p["y"] <= p["q"][0.9] for p in points) / n, 4),
        "coverage_high_end": round(sum(p["y"] <= p["q"][HIGH_END] for p in points) / n, 4),
    }
    if thresholds:
        strained = thresholds["strained"]
        high = [p for p in points if p["y"] >= strained]
        out["high_periods"] = len(high)
        out["high_end_coverage"] = (round(sum(p["q"][HIGH_END] >= p["y"] for p in high) / len(high), 4)
                                    if high else None)
        warned = [p for p in points if p["q"][HIGH_END] >= strained]
        out["false_alarm_share"] = (round(sum(p["y"] < strained for p in warned) / len(warned), 4)
                                    if warned else None)
        out["lead_time_days"] = lead_time_days(crossing_by_origin, onset, step, n_steps)
    return out


def _mean(values: list[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 4) if vals else None


def backtest(setup: Setup, *, seasons: int = 5, candidates: Iterable[str] = CANDIDATES,
             retrain_every_days: int = 28, as_of: date | None = None,
             fixed_thresholds: dict | None = None, stride: int = 1) -> dict[str, Any]:
    """Score every candidate on the last `seasons` complete seasons, origin by origin, each
    trained only on what was observed by its origin (again every `retrain_every_days`), each
    predictor read with its delay, the thresholds of a season taken from the seasons before it
    (or `fixed_thresholds`, a service's own).

    The verdict (`gate`): the model beats the seasonal baseline when, over those seasons, its
    weighted interval score is lower (a proper score: no gain from wide intervals), its high
    end covers at least as many of the strained periods, and it warns at least as early."""
    t = setup.target
    last = t.last_observed()
    if last is None:
        return {"state": "no_data", "seasons": []}
    as_of = as_of or setup.as_of(last)
    complete = sorted({season_of(d) for d in t.dates if season_bounds(season_of(d))[1] < as_of})
    scored = complete[-seasons:]
    candidates = [c for c in candidates if c in CANDIDATES]
    retrain = max(1, retrain_every_days // setup.step)
    per_season: list[dict[str, Any]] = []
    for s in scored:
        start, end = season_bounds(s)
        # The origins of the scored window, and the few before it whose forecasts reach into it
        # (a season that crosses in its first week is warned of from September).
        first = next((i for i, d in enumerate(t.dates) if start <= d <= end and in_window(d, setup.window)), None)
        if first is None:
            continue
        origins = [i for i, d in enumerate(t.dates) if i >= first - setup.n_steps and d <= end
                   and t.values[i] is not None and (in_window(d, setup.window) or i < first)]
        if not origins:
            continue
        th = fixed_thresholds or (lambda h: {"strained": h[0], "critical": h[1], "source": "history"}
                                  if h else None)(history_thresholds(t, start, window=setup.window))
        onset = next((i for i in origins if in_window(t.dates[i], setup.window)
                      and th and t.values[i] >= th["strained"]), None)
        results: dict[str, Any] = {}
        for c in candidates:
            points: list[dict] = []
            crossing: dict[int, int | None] = {}
            fitted: Fitted | None = None
            failed = None
            for k, o in enumerate(origins):
                if c == CANDIDATE_BASELINE:
                    path = baseline_path(setup, o)
                    if any(p is None for p in path):
                        continue
                else:
                    if fitted is None or k % retrain == 0:
                        try:
                            fitted = Fitted(setup, c, o, stride=stride)
                        except ValueError as e:
                            failed, fitted = str(e), None
                            continue
                    path = fitted.predict(o)
                    if path is None:
                        continue
                if th:
                    crossing[o] = next((o + h for h, p in enumerate(path, start=1)
                                        if p[HIGH_END] >= th["strained"]), None)
                for h, p in enumerate(path, start=1):
                    j = o + h
                    if j >= len(t) or t.values[j] is None or not in_window(t.dates[j], setup.window):
                        continue
                    points.append({"o": o, "h": h, "y": t.values[j], "q": p})
            res = _season_scores(points, th, setup.step, setup.n_steps, crossing, onset)
            if failed and not points:
                res["error"] = failed
            results[c] = res
        per_season.append({"season": f"{s}-{(s + 1) % 100:02d}", "start": start.isoformat(),
                           "thresholds": th, "onset": t.dates[onset].isoformat() if onset is not None else None,
                           "peak": _peak(t, origins), "candidates": results})
    summary = {c: {
        "wis": _mean([ps["candidates"].get(c, {}).get("wis") for ps in per_season]),
        "mae": _mean([ps["candidates"].get(c, {}).get("mae") for ps in per_season]),
        "coverage_80": _mean([ps["candidates"].get(c, {}).get("coverage_80") for ps in per_season]),
        "high_end_coverage": _mean([ps["candidates"].get(c, {}).get("high_end_coverage") for ps in per_season]),
        "lead_time_days": _mean([ps["candidates"].get(c, {}).get("lead_time_days") for ps in per_season]),
        "false_alarm_share": _mean([ps["candidates"].get(c, {}).get("false_alarm_share") for ps in per_season]),
        "seasons": sum(1 for ps in per_season if ps["candidates"].get(c, {}).get("n")),
    } for c in candidates}
    best = _best(summary)
    return {"state": "done", "as_of": as_of.isoformat(), "seasons": per_season, "summary": summary,
            "best": best, "gate": gate(summary, best),
            "setup": {"step_days": setup.step, "n_steps": setup.n_steps, "horizon_days": setup.horizon_days,
                      "target_lag_days": setup.target_lag_days, "exo_lags": dict(setup.exo_lags),
                      "retrain_every_days": retrain_every_days, "window": [list(w) for w in setup.window],
                      "engine": ENGINE_VERSION}}


def _peak(t: Series, origins: list[int]) -> dict[str, Any] | None:
    vals = [(t.values[i], i) for i in origins if t.values[i] is not None]
    if not vals:
        return None
    v, i = max(vals)
    return {"date": t.dates[i].isoformat(), "value": v}


def _best(summary: dict[str, dict]) -> str | None:
    """The candidate with the lowest weighted interval score over the seasons scored."""
    scored = [(s["wis"], c) for c, s in summary.items() if s.get("wis") is not None]
    return min(scored)[1] if scored else None


#: The fewest past seasons a verdict stands on.
GATE_MIN_SEASONS = 3


def gate(summary: dict[str, dict], best: str | None) -> dict[str, Any]:
    """Does the best model beat the seasonal baseline? On its weighted interval score, its
    coverage of the strained periods by the high end, and its lead time; each check named,
    so a failure says which."""
    base = summary.get(CANDIDATE_BASELINE) or {}
    model = best if best and best != CANDIDATE_BASELINE else None
    if model is None:
        others = [(s["wis"], c) for c, s in summary.items() if c != CANDIDATE_BASELINE and s.get("wis") is not None]
        model = min(others)[1] if others else None
    if model is None or not base.get("wis"):
        return {"passed": False, "model": model, "reason": "no_comparison", "checks": {}}
    m = summary[model]
    checks = {
        "wis": {"model": m.get("wis"), "baseline": base.get("wis"),
                "passed": m.get("wis") is not None and m["wis"] < base["wis"]},
        "high_end_coverage": {"model": m.get("high_end_coverage"), "baseline": base.get("high_end_coverage"),
                              "passed": _at_least(m.get("high_end_coverage"), base.get("high_end_coverage"))},
        "lead_time_days": {"model": m.get("lead_time_days"), "baseline": base.get("lead_time_days"),
                           "passed": _at_least(m.get("lead_time_days"), base.get("lead_time_days"))},
    }
    enough = min(m.get("seasons", 0), base.get("seasons", 0)) >= GATE_MIN_SEASONS
    passed = enough and all(c["passed"] for c in checks.values())
    reason = None if passed else ("too_few_seasons" if not enough else
                                  next(k for k, c in checks.items() if not c["passed"]))
    return {"passed": passed, "model": model, "reason": reason, "checks": checks,
            "min_seasons": GATE_MIN_SEASONS}


def _at_least(a: float | None, b: float | None) -> bool:
    """`a` is at least `b`; a check the baseline cannot be scored on (no strained period, no
    onset) does not count against the model."""
    if b is None:
        return True
    return a is not None and a >= b
