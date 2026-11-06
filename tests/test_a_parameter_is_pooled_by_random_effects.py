"""An epidemiological parameter is pooled by random effects when its studies say how sure they are.

The parameters (R0, incubation and infectious periods, serial interval, case fatality,
immunity) were pooled by a quality-weighted mean +/- 1.96 standard deviations of the study
values: the spread between studies stood for the uncertainty of their mean, whatever each
study's own precision. When at least three studies carry an uncertainty (an interval, a
standard deviation and a sample size, an interquartile range or a range and a sample size,
a proportion and its sample size), the parameter is now a random-effects meta-analysis:
DerSimonian-Laird tau2, a Hartung-Knapp-Sidik-Jonkman interval, a prediction interval, on the
log scale for the positive quantities and the logit scale for proportions. Quality becomes a
sensitivity analysis. Under three, the old mean stays, and says so.

The checks below are against published numbers (the BCG vaccine trials, Colditz et al. 1994,
the usual benchmark of a random-effects model: DerSimonian-Laird tau2 = 0.3663 and pooled
log odds ratio -0.7474, as `metafor::rma(method = "DL")` and `statsmodels` give them) and
against a hand calculation written out in the test. Pure: no database, no network.
"""
import math
import random
from statistics import NormalDist

import pytest

import seir_model as sm

Z = NormalDist().inv_cdf(0.975)

# 13 trials: cases and non-cases in the vaccinated, then in the controls.
BCG = [(4, 119, 11, 128), (6, 300, 29, 274), (3, 228, 11, 209), (62, 13536, 248, 12619), (33, 5036, 47, 5761),
       (180, 1361, 372, 1079), (8, 2537, 10, 619), (505, 87886, 499, 87892), (29, 7470, 45, 7232),
       (17, 1699, 65, 1600), (186, 50448, 141, 27197), (5, 2493, 3, 2338), (27, 16886, 29, 17825)]


def _bcg_observations():
    """Each trial as a paper reports it: an odds ratio with its 95% confidence interval. A
    ratio is strictly positive, so it is pooled on the log scale like R0."""
    out = []
    for i, (a, b, c, d) in enumerate(BCG, start=1):
        y = math.log((a * d) / (b * c))
        se = math.sqrt(1 / a + 1 / b + 1 / c + 1 / d)
        out.append({"article_id": i, "value": math.exp(y), "ci_low": math.exp(y - Z * se),
                    "ci_high": math.exp(y + Z * se), "interval": "ci", "level": 95})
    return out


# ── Against published numbers ────────────────────────────────────────────────
def test_the_bcg_trials_give_the_published_tau2_and_pooled_value():
    obs = _bcg_observations()
    norm = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": obs}},
                                             valid_ids=set(range(1, 14)), quality_by_id={})
    r0 = norm["params"]["r0"]
    assert r0["method"] == "random_effects" and r0["n_studies"] == 13
    pooling = r0["pooling"]
    assert pooling["scale"] == "log" and pooling["k"] == 13
    assert pooling["heterogeneity"]["tau2"] == pytest.approx(0.3663, abs=1e-4)
    assert math.log(r0["value"]) == pytest.approx(-0.7474, abs=1e-4)
    assert pooling["heterogeneity"]["I2"] == pytest.approx(92.65, abs=0.01)
    assert pooling["heterogeneity"]["Q"] == pytest.approx(163.165, abs=1e-3)
    # Hartung-Knapp interval on 12 degrees of freedom, prediction interval on 11 (statsmodels).
    assert math.log(r0["ci_low"]) == pytest.approx(-1.16629, abs=1e-4)
    assert math.log(r0["ci_high"]) == pytest.approx(-0.32849, abs=1e-4)
    assert math.log(r0["pi_low"]) == pytest.approx(-2.1452, abs=1e-3)
    assert math.log(r0["pi_high"]) == pytest.approx(0.6504, abs=1e-3)
    # The standard error came from each interval, and the weights sum to 100.
    assert pooling["se_from"] == {"ci": 13}
    assert sum(s["weight_pct"] for s in pooling["studies"]) == pytest.approx(100.0)


# ── Against a hand calculation ───────────────────────────────────────────────
def _dl_by_hand(ys, vs):
    """DerSimonian-Laird written out step by step, independently of meta_analysis."""
    w = [1 / v for v in vs]
    y_fixed = sum(wi * yi for wi, yi in zip(w, ys, strict=True)) / sum(w)
    q = sum(wi * (yi - y_fixed) ** 2 for wi, yi in zip(w, ys, strict=True))
    c = sum(w) - sum(wi ** 2 for wi in w) / sum(w)
    tau2 = max(0.0, (q - (len(ys) - 1)) / c)
    w_star = [1 / (v + tau2) for v in vs]
    mu = sum(wi * yi for wi, yi in zip(w_star, ys, strict=True)) / sum(w_star)
    return tau2, mu, q


def test_a_case_fatality_from_deaths_and_cases_is_pooled_on_the_logit_scale():
    """Three studies giving a case fatality and the number of cases it was counted on: 2 of
    50, 10 of 120, 9 of 60. Each logit has the binomial variance 1/x + 1/(n - x)."""
    counts = [(2, 50), (10, 120), (9, 60)]
    obs = [{"article_id": i, "value": x / n, "n": n} for i, (x, n) in enumerate(counts, start=1)]
    ys = [math.log(x / (n - x)) for x, n in counts]
    vs = [1 / x + 1 / (n - x) for x, n in counts]
    tau2, mu, q = _dl_by_hand(ys, vs)
    # By hand: weights 1.92, 9.1667, 7.65; fixed-effect logit -2.2070; Q = 3.8517 on 2
    # degrees of freedom; C = 18.7367 - 146.2367 / 18.7367 = 10.9318; tau2 = 1.8517 / 10.9318.
    # Random-effects weights 1.4488, 3.5910, 3.3322; pooled logit -2.2689, a CFR of 9.37%.
    assert q == pytest.approx(3.8517, abs=1e-3)
    assert tau2 == pytest.approx(0.1694, abs=1e-4)
    assert mu == pytest.approx(-2.2689, abs=1e-3)

    norm = sm.normalize_extracted_parameters({"applicable": True, "cfr": {"observations": obs}},
                                             valid_ids={1, 2, 3}, quality_by_id={})
    cfr = norm["params"]["cfr"]
    assert cfr["method"] == "random_effects" and cfr["pooling"]["scale"] == "logit"
    assert cfr["pooling"]["se_from"] == {"binomial_n": 3}
    assert cfr["pooling"]["heterogeneity"]["tau2"] == pytest.approx(tau2, rel=1e-9)
    assert cfr["pooling"]["heterogeneity"]["Q"] == pytest.approx(q, rel=1e-9)
    assert cfr["value"] == pytest.approx(1 / (1 + math.exp(-mu)), rel=1e-9)
    assert cfr["value"] == pytest.approx(0.0937, abs=1e-4)
    # On the logit scale every bound stays a proportion.
    assert 0 < cfr["pi_low"] < cfr["ci_low"] < cfr["value"] < cfr["ci_high"] < cfr["pi_high"] < 1


# ── The conversions to a standard error ──────────────────────────────────────
def test_each_conversion_to_a_standard_error_is_the_textbook_one():
    phi_inv = NormalDist().inv_cdf
    # A 90% confidence interval of an incubation period: the log-scale width over 2 z(0.95).
    e = sm.observation_effect({"value": 5.0, "ci_low": 4.0, "ci_high": 6.2, "interval": "ci", "level": 90},
                              "incubation_period_days")
    assert e["se_from"] == "ci"
    assert e["se"] == pytest.approx((math.log(6.2) - math.log(4.0)) / (2 * phi_inv(0.95)))
    # A standard deviation and a sample size: SD / sqrt(n), then the delta method (/ value).
    e = sm.observation_effect({"value": 6.4, "sd": 2.3, "n": 88}, "incubation_period_days")
    assert e["se_from"] == "sd_n" and e["se"] == pytest.approx(2.3 / math.sqrt(88) / 6.4)
    # A median with its interquartile range and n: Wan et al. (2014).
    e = sm.observation_effect({"value": 5.2, "ci_low": 4.1, "ci_high": 7.0, "interval": "iqr", "n": 125},
                              "incubation_period_days")
    sd = (7.0 - 4.1) / (2 * phi_inv((0.75 * 125 - 0.125) / (125 + 0.25)))
    assert e["se_from"] == "iqr_n_wan" and e["se"] == pytest.approx(sd / math.sqrt(125) / 5.2)
    # A median with its range and n: Wan et al. (2014).
    e = sm.observation_effect({"value": 5.0, "ci_low": 2.0, "ci_high": 14.0, "interval": "range", "n": 40},
                              "incubation_period_days")
    sd = (14.0 - 2.0) / (2 * phi_inv((40 - 0.375) / (40 + 0.25)))
    assert e["se_from"] == "range_n_wan" and e["se"] == pytest.approx(sd / math.sqrt(40) / 5.0)
    # For large n, the IQR divisor tends to 1.35 and the range divisor grows with n.
    assert sm.wan_sd_from_iqr(0.0, 1.349, 100_000) == pytest.approx(1.0, abs=1e-3)
    assert sm.wan_sd_from_range(0.0, 6.0, 50) > sm.wan_sd_from_range(0.0, 6.0, 5_000)
    # A proportion and its sample size, on the logit scale.
    e = sm.observation_effect({"value": 0.1, "n": 200}, "cfr")
    assert e["se_from"] == "binomial_n" and e["se"] == pytest.approx(math.sqrt(1 / 20 + 1 / 180))
    # A symmetric interval crossing zero cannot be logged: the delta method takes it.
    e = sm.observation_effect({"value": 0.6, "ci_low": -0.1, "ci_high": 1.3, "interval": "ci"}, "r0")
    assert e["se"] == pytest.approx((1.3 + 0.1) / (2 * Z) / 0.6)


def test_what_carries_no_uncertainty_gets_none():
    assert sm.observation_effect({"value": 2.0}, "r0") is None
    assert sm.observation_effect({"value": 2.0, "sd": 1.0}, "r0") is None          # no n
    assert sm.observation_effect({"value": 5.0, "ci_low": 4, "ci_high": 7, "interval": "iqr"},
                                 "incubation_period_days") is None                    # IQR, no n
    assert sm.observation_effect({"value": -1.0, "ci_low": -2, "ci_high": 0}, "r0") is None
    # Bounds that leave out their own value are a misreading, not an interval.
    assert sm.observation_effect({"value": 9.0, "ci_low": 1.0, "ci_high": 2.0}, "r0") is None
    assert sm.observation_effect({"value": 0.0}, "cfr") is None                      # 0 with no n


def test_an_interval_of_unstated_kind_is_read_as_a_95_interval_and_named_so():
    e = sm.observation_effect({"value": 2.0, "ci_low": 1.5, "ci_high": 2.7}, "r0")
    assert e["se_from"] == "interval_assumed_ci95"
    assert e["se"] == pytest.approx((math.log(2.7) - math.log(1.5)) / (2 * Z))
    obs = [{"article_id": 1, "value": 2.0, "ci_low": 1.5, "ci_high": 2.7},
           {"article_id": 2, "value": 2.4, "ci_low": 2.0, "ci_high": 2.9, "interval": "ci"},
           {"article_id": 3, "value": 1.9, "ci_low": 1.6, "ci_high": 2.3, "interval": "ci"}]
    r0 = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": obs}},
                                           {1, 2, 3}, {})["params"]["r0"]
    assert r0["pooling"]["n_interval_assumed"] == 1
    assert r0["pooling"]["se_from"] == {"ci": 2, "interval_assumed_ci95": 1}


# ── One study is one paper ───────────────────────────────────────────────────
def test_a_paper_never_weighs_more_than_its_best_single_estimate():
    twice = [{"article_id": 1, "value": 2.0, "ci_low": 1.8, "ci_high": 2.2, "interval": "ci"},
             {"article_id": 1, "value": 2.0, "ci_low": 1.8, "ci_high": 2.2, "interval": "ci"}]
    effects, without = sm.study_effects(twice + [{"article_id": 2, "value": 3.0}], "r0")
    assert len(effects) == 1 and effects[0]["n_estimates"] == 2
    once = sm.observation_effect(twice[0], "r0")
    assert effects[0]["se"] == pytest.approx(once["se"])          # not divided by sqrt(2)
    assert without == [{"article_id": 2, "value": 3.0}]


# ── Under three studies with an uncertainty, the old mean, labelled ─────────
def test_under_three_studies_with_an_uncertainty_the_quality_weighted_mean_stays_and_says_why():
    obs = [{"article_id": 1, "value": 2.0, "ci_low": 1.8, "ci_high": 2.2, "interval": "ci"},
           {"article_id": 2, "value": 2.6, "ci_low": 2.1, "ci_high": 3.2, "interval": "ci"},
           {"article_id": 3, "value": 3.1}]
    quality = {1: 0.9, 2: 0.6, 3: 0.4}
    r0 = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": obs}},
                                           {1, 2, 3}, quality)["params"]["r0"]
    old = sm.pool_weighted(obs, quality)
    assert r0["method"] == "quality_weighted_mean"
    assert r0["value"] == pytest.approx(old["value"]) and r0["ci_low"] == pytest.approx(old["ci_low"])
    assert r0["pooling"] == {"method": "quality_weighted_mean", "k_with_uncertainty": 2, "min_studies": 3,
                             "reason": "fewer_studies_with_uncertainty", "quality": {"role": "weights"}}
    assert "scale" not in r0 and "pi_low" not in r0
    one = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": obs[:1]}},
                                            {1}, quality)["params"]["r0"]
    assert one["method"] == "single_study"
    narrative = sm.normalize_extracted_parameters({"applicable": True, "r0": {"value": 2.5}},
                                                  {1}, quality)["params"]["r0"]
    assert narrative["method"] == "narrative" and "pooling" not in narrative


# ── Quality is a sensitivity analysis ────────────────────────────────────────
def _three_r0():
    return [{"article_id": 1, "value": 1.8, "ci_low": 1.6, "ci_high": 2.0, "interval": "ci"},
            {"article_id": 2, "value": 2.4, "ci_low": 2.0, "ci_high": 2.9, "interval": "ci"},
            {"article_id": 3, "value": 3.4, "ci_low": 2.6, "ci_high": 4.4, "interval": "ci"},
            {"article_id": 4, "value": 2.2}]


def test_quality_moves_the_sensitivity_analysis_never_the_main_estimate():
    block = {"applicable": True, "r0": {"observations": _three_r0()}}
    even = sm.normalize_extracted_parameters(block, {1, 2, 3, 4}, {1: 0.5, 2: 0.5, 3: 0.5})["params"]["r0"]
    tilted = sm.normalize_extracted_parameters(block, {1, 2, 3, 4}, {1: 0.9, 2: 0.5, 3: 0.1})["params"]["r0"]
    assert tilted["value"] == pytest.approx(even["value"])         # the weights are the precision
    assert even["pooling"]["quality"]["value"] == pytest.approx(even["value"])
    q = tilted["pooling"]["quality"]
    assert q["role"] == "sensitivity" and q["value"] < tilted["value"]   # pulled to the best study
    assert q["shift_pct"] == pytest.approx((q["value"] - tilted["value"]) / tilted["value"] * 100)
    assert q["ci_low"] < q["value"] < q["ci_high"]
    # The study without an uncertainty is named, cited, and not pooled.
    assert tilted["pooling"]["without_uncertainty"] == [4] and tilted["pooling"]["n_without_uncertainty"] == 1
    assert tilted["n_studies"] == 3 and tilted["provenance"] == [1, 2, 3]


def test_grey_literature_never_enters_a_random_effects_pool():
    obs = _three_r0()[:3] + [{"article_id": 99, "value": 6.0, "ci_low": 5.5, "ci_high": 6.5, "interval": "ci"}]
    out = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": obs}},
                                            {1, 2, 3, 99}, {1: 0.7, 2: 0.7, 3: 0.7, 99: 0.55}, grey_ids={99})
    r0 = out["params"]["r0"]
    papers = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": obs[:3]}},
                                               {1, 2, 3}, {1: 0.7, 2: 0.7, 3: 0.7})["params"]["r0"]
    assert r0["method"] == "random_effects" and r0["value"] == pytest.approx(papers["value"])
    assert 99 not in r0["provenance"]
    ctx = out["params_context"]["r0"]
    assert ctx["grey"] is True and ctx["value"] == 6.0 and "not pooled" in ctx["reason"]


# ── The SEIR projection reads the pooled values ──────────────────────────────
def test_the_seir_ensemble_draws_a_pooled_parameter_on_its_own_scale():
    r0 = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": _three_r0()}},
                                           {1, 2, 3, 4}, {})["params"]["r0"]
    dist = sm.params_to_distributions({"r0": r0})["r0"]
    assert isinstance(dist, sm.ParamDist) and dist.scale == "log"
    rng = random.Random(7)
    draws = sorted(dist.sample(rng) for _ in range(20_000))
    # The draws reproduce the pooled interval, asymmetric on the natural scale, and stay positive.
    assert draws[int(0.025 * len(draws))] == pytest.approx(r0["ci_low"], rel=0.03)
    assert draws[int(0.975 * len(draws))] == pytest.approx(r0["ci_high"], rel=0.03)
    assert draws[len(draws) // 2] == pytest.approx(r0["value"], rel=0.02)
    assert draws[0] > 0
    # A whole projection runs on it, with a proportion drawn on the logit scale.
    cfr = sm.normalize_extracted_parameters(
        {"applicable": True, "cfr": {"observations": [{"article_id": i, "value": x / n, "n": n}
                                                      for i, (x, n) in enumerate([(2, 50), (10, 120), (9, 60)], 1)]}},
        {1, 2, 3}, {})["params"]["cfr"]
    dists = sm.params_to_distributions({"r0": r0, "cfr": cfr, "infectious_period_days": {"value": 5.0}})
    assert dists["cfr"].scale == "logit"
    dists.update({"population": 1_000_000, "initial_infected": 20})
    ens = sm.simulate_ensemble(dists, days=200, n_samples=60, seed=3)
    assert ens["model"] == "SIRD"
    band = ens["summary"]["r0"]
    assert r0["ci_low"] * 0.9 <= band["lower"] <= band["median"] <= band["upper"] <= r0["ci_high"] * 1.1


def test_a_linear_interval_is_drawn_as_before():
    """Nothing pooled by random effects: the normal on the natural scale, unchanged."""
    d = sm.ParamDist(2.5, 2.0, 3.0)
    assert d.scale == "linear" and d.sd() == pytest.approx(1.0 / (2 * 1.959963984540054))
    rng_a, rng_b = random.Random(1), random.Random(1)
    assert d.sample(rng_a) == pytest.approx(rng_b.gauss(2.5, d.sd()))
