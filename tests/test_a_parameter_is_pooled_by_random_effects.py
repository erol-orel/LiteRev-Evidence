"""An epidemiological parameter is pooled by random effects when its studies say how sure they are.

The parameters (R0, incubation and infectious periods, serial interval, case fatality,
immunity) were pooled by a quality-weighted mean +/- 1.96 standard deviations of the study
values: the spread between studies stood for the uncertainty of their mean, whatever each
study's own precision. When at least three studies carry an uncertainty (an interval or a
stated standard error; for a duration measured on individual cases, a standard deviation, an
interquartile range or a range and a sample size; for a proportion, its sample size), the
parameter is now a random-effects meta-analysis:
DerSimonian-Laird tau2, a Hartung-Knapp-Sidik-Jonkman interval, a prediction interval, on the
log scale for the positive quantities and the logit scale for proportions. Quality becomes a
sensitivity analysis. Under three, the old mean stays, and says so.

The checks below are against published numbers (the BCG vaccine trials, Colditz et al. 1994,
the usual benchmark of a random-effects model: DerSimonian-Laird tau2 = 0.3663 and pooled
log odds ratio -0.7474, as `metafor::rma(method = "DL")` and `statsmodels` give them) and
against a hand calculation written out in the test. Pure: no database, no network.
"""
import json
import math
import random
from statistics import NormalDist

import pytest

import meta_analysis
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


def test_a_spread_gives_a_standard_error_only_where_it_is_the_spread_of_cases():
    """SD / sqrt(n), and the SD from an IQR or a range (Wan), hold for a duration measured on
    n individual cases. An R0's SD or range is the spread of estimates (a posterior, several
    settings), never of n cases: divided by sqrt(n) it gave one study nearly all the weight.
    A proportion's standard error is binomial, from its n, before any such step."""
    phi_inv = NormalDist().inv_cdf
    # R0: a range of estimates and a large n, an SD and n, an IQR and n: no standard error,
    # so never one below what an interval would give. The study is cited without one.
    assert sm.observation_effect({"value": 3.2, "ci_low": 2.0, "ci_high": 4.5, "interval": "range", "n": 1000},
                                 "r0") is None
    assert sm.observation_effect({"value": 2.2, "sd": 0.3, "n": 425}, "r0") is None
    assert sm.observation_effect({"value": 2.2, "ci_low": 1.9, "ci_high": 2.6, "interval": "iqr", "n": 425},
                                 "r0") is None
    # Its interval, or a standard error stated as such, still count.
    e = sm.observation_effect({"value": 3.2, "ci_low": 2.0, "ci_high": 4.5, "interval": "ci", "n": 1000}, "r0")
    assert e["se_from"] == "ci" and e["se"] == pytest.approx((math.log(4.5) - math.log(2.0)) / (2 * Z))
    e = sm.observation_effect({"value": 2.2, "se": 0.15, "sd": 0.3, "n": 425}, "r0")
    assert e["se_from"] == "se" and e["se"] == pytest.approx(0.15 / 2.2)
    # A case fatality of 3% (range 1 to 5%) over 1,000 cases: the binomial standard error of
    # its logit, 1/x + 1/(n - x) with x = 30, not Wan's from the range.
    e = sm.observation_effect({"value": 0.03, "ci_low": 0.01, "ci_high": 0.05, "interval": "range", "n": 1000},
                              "cfr")
    assert e["se_from"] == "binomial_n" and e["se"] == pytest.approx(math.sqrt(1 / 30 + 1 / 970))
    # Its SD is never divided by sqrt(n) either; nor an IQR of a vaccine efficacy.
    e = sm.observation_effect({"value": 0.03, "sd": 0.01, "n": 1000}, "cfr")
    assert e["se_from"] == "binomial_n" and e["se"] == pytest.approx(math.sqrt(1 / 30 + 1 / 970))
    e = sm.observation_effect({"value": 0.9, "ci_low": 0.85, "ci_high": 0.95, "interval": "iqr", "n": 200},
                              "vaccine_efficacy")
    assert e["se_from"] == "binomial_n" and e["se"] == pytest.approx(math.sqrt(1 / 180 + 1 / 20))
    # A range of a proportion without n gives nothing.
    assert sm.observation_effect({"value": 0.03, "ci_low": 0.01, "ci_high": 0.05, "interval": "range"},
                                 "cfr") is None
    # Each duration measured on individual cases: SD / sqrt(n), and Wan from a range.
    for field in ("serial_interval_days", "incubation_period_days", "infectious_period_days",
                  "immunity_duration_days"):
        e = sm.observation_effect({"value": 5.0, "sd": 2.0, "n": 100}, field)
        assert e["se_from"] == "sd_n" and e["se"] == pytest.approx(2.0 / 10 / 5.0), field
        e = sm.observation_effect({"value": 5.0, "ci_low": 2.0, "ci_high": 14.0, "interval": "range", "n": 40},
                                  field)
        sd = (14.0 - 2.0) / (2 * phi_inv((40 - 0.375) / (40 + 0.25)))
        assert e["se_from"] == "range_n_wan" and e["se"] == pytest.approx(sd / math.sqrt(40) / 5.0), field


def test_an_r0_range_or_sd_with_a_large_n_is_cited_not_pooled():
    """The reviewer's case: a study of R0 3.2 (range 2.0 to 4.5) on 1,000 cases took 99.6%
    of the weight once its range was divided by sqrt(1000). It is now cited, without an
    uncertainty, with the R0 2.2 (SD 0.3) of 425 cases, and the three studies with an
    interval share the weight."""
    obs = _three_r0()[:3] + [
        {"article_id": 5, "value": 3.2, "ci_low": 2.0, "ci_high": 4.5, "interval": "range", "n": 1000},
        {"article_id": 6, "value": 2.2, "sd": 0.3, "n": 425}]
    out = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": obs}},
                                            {1, 2, 3, 5, 6}, {})
    r0 = out["params"]["r0"]
    assert r0["method"] == "random_effects" and r0["n_studies"] == 3
    assert sorted(r0["pooling"]["without_uncertainty"]) == [5, 6]
    assert r0["pooling"]["se_from"] == {"ci": 3}
    assert max(st["weight_pct"] for st in r0["pooling"]["studies"]) < 60
    assert {5, 6} <= set(out["cited"])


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
                             "reason": "fewer_studies_with_uncertainty",
                             "quality": {"role": "weights", "n_unscored": 0, "unscored_weight": "median_of_scored"},
                             "interval": "study_spread"}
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


def test_an_unscored_study_takes_the_median_of_the_scored_ones():
    """1.0 sat above every real score (they lie in 0..1): the analysis meant to lean on the
    best studies leaned on the one nobody had scored. It now takes the median of the scored
    studies of the pool, and the analysis says so."""
    block = {"applicable": True, "r0": {"observations": _three_r0()}}
    ids = {1, 2, 3, 4}
    partly = sm.normalize_extracted_parameters(block, ids, {1: 0.9, 2: 0.3})["params"]["r0"]
    filled = sm.normalize_extracted_parameters(block, ids, {1: 0.9, 2: 0.3, 3: 0.6})["params"]["r0"]
    as_one = sm.normalize_extracted_parameters(block, ids, {1: 0.9, 2: 0.3, 3: 1.0})["params"]["r0"]
    q = partly["pooling"]["quality"]
    assert q["unscored"] == "median_of_scored" and q["n_unscored"] == 1
    third = next(st for st in partly["pooling"]["studies"] if st["article_id"] == 3)
    assert third["quality"] == pytest.approx(0.6) and third["quality_scored"] is False
    assert q["value"] == pytest.approx(filled["pooling"]["quality"]["value"])
    # Scored 1.0, the unscored study (the highest R0) pulled the analysis up.
    assert q["value"] < as_one["pooling"]["quality"]["value"]
    # Nobody scored: every multiplier is 1.0, and the analysis is the main estimate.
    none = sm.normalize_extracted_parameters(block, ids, {})["params"]["r0"]
    assert none["pooling"]["quality"]["n_unscored"] == 3
    assert none["pooling"]["quality"]["value"] == pytest.approx(none["value"])


def test_the_quality_interval_is_hartung_knapp_like_the_main_one():
    """With equal scores the sensitivity analysis is the main pool, interval included: the
    same Hartung-Knapp factor scales its variance. Without it, on heterogeneous studies,
    its interval was narrower than the main one."""
    # One very precise study among dispersed ones: the Hartung-Knapp factor is about 1.2.
    obs = [{"article_id": 1, "value": 2.0, "ci_low": 1.95, "ci_high": 2.05, "interval": "ci"},
           {"article_id": 2, "value": 2.6, "ci_low": 2.0, "ci_high": 3.4, "interval": "ci"},
           {"article_id": 3, "value": 3.0, "ci_low": 2.3, "ci_high": 3.9, "interval": "ci"},
           {"article_id": 4, "value": 1.5, "ci_low": 1.1, "ci_high": 2.0, "interval": "ci"}]
    block = {"applicable": True, "r0": {"observations": obs}}
    r0 = sm.normalize_extracted_parameters(block, {1, 2, 3, 4}, {i: 0.5 for i in range(1, 5)})["params"]["r0"]
    effects, _ = sm.study_effects(obs, "r0")
    p = meta_analysis.pool_effects([e["y"] for e in effects], [e["se"] ** 2 for e in effects])
    assert p["se"] > 1.15 * p["se_dl"]                  # the factor matters on these studies
    q = r0["pooling"]["quality"]
    assert q["interval"] == "hartung_knapp"
    assert q["ci_low"] == pytest.approx(r0["ci_low"], rel=1e-9)
    assert q["ci_high"] == pytest.approx(r0["ci_high"], rel=1e-9)


def test_a_huge_standard_error_never_overflows_the_back_transform():
    """A case fatality of 0.00001 with an interval of 0 to 0.02: its delta-method SE on the
    logit scale is about 510, and expit(y - 1.96 se) raised OverflowError out of the
    normalisation, losing every parameter of the block. It is a study with no weight."""
    obs = [{"article_id": 1, "value": 0.00001, "ci_low": 0.0, "ci_high": 0.02},
           {"article_id": 2, "value": 0.02, "ci_low": 0.01, "ci_high": 0.03, "interval": "ci"},
           {"article_id": 3, "value": 0.03, "ci_low": 0.02, "ci_high": 0.05, "interval": "ci"}]
    out = sm.normalize_extracted_parameters(
        {"applicable": True, "cfr": {"observations": obs}, "r0": {"value": 2.5}}, {1, 2, 3}, {})
    assert set(out["params"]) == {"cfr", "r0"}
    cfr = out["params"]["cfr"]
    assert cfr["method"] == "random_effects"
    tiny = next(st for st in cfr["pooling"]["studies"] if st["article_id"] == 1)
    assert tiny["se"] > 100 and tiny["weight_pct"] < 0.01
    assert tiny["ci_low"] == 0.0 and tiny["ci_high"] == 1.0
    json.dumps(out, allow_nan=False)                   # every number can be served
    # The back-transforms themselves: clamped, never raised, never infinite.
    assert sm._back("logit", -1e4) == 0.0 and sm._back("logit", 1e4) == 1.0
    assert math.isfinite(sm._back("log", 1e4)) and sm._back("log", 1e4) > 1e300
    assert sm._back("log", -1e4) == 0.0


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
def _eight_r0():
    vals = [(1.8, 1.5, 2.2), (2.1, 1.8, 2.5), (2.4, 2.0, 2.9), (2.6, 2.2, 3.1), (2.9, 2.4, 3.5),
            (3.1, 2.6, 3.7), (3.4, 2.8, 4.1), (2.2, 1.9, 2.6)]
    return [{"article_id": i, "value": v, "ci_low": lo, "ci_high": hi, "interval": "ci"}
            for i, (v, lo, hi) in enumerate(vals, start=1)]


def _quantile(draws, q):
    return draws[int(q * len(draws))]


def _draw_by_hand(obs, field="r0"):
    """mu +/- 1.96 sqrt(tau2 + se^2) on the analysis scale, se the Hartung-Knapp one,
    widened to the interval of the mean when that is wider; back on the natural scale."""
    effects, _ = sm.study_effects(obs, field)
    p = meta_analysis.pool_effects([e["y"] for e in effects], [e["se"] ** 2 for e in effects])
    half = max(Z * math.sqrt(p["tau2"] + p["se"] ** 2), (p["ci"][1] - p["ci"][0]) / 2)
    return math.exp(p["mu"] - half), math.exp(p["mu"] + half), p


def test_the_seir_ensemble_draws_a_pooled_parameter_where_a_new_setting_would_fall():
    """The projection is one more setting: its parameter is drawn where a new study's would
    fall, tau2 included, on the normal (mu +/- 1.96 sqrt(tau2 + se^2) on the pool's scale).
    Drawing in the interval of the MEAN collapsed the band; the reported prediction
    interval, on t with k-2 degrees of freedom, is unusable at small k. With eight studies
    the draw interval stays close to the prediction interval, inside it."""
    obs = _eight_r0()
    r0 = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": obs}},
                                           set(range(1, 9)), {})["params"]["r0"]
    assert r0["method"] == "random_effects"
    lo, hi, _ = _draw_by_hand(obs)
    assert r0["draw_low"] == pytest.approx(lo, rel=1e-9) and r0["draw_high"] == pytest.approx(hi, rel=1e-9)
    assert r0["pooling"]["draw_low"] == r0["draw_low"] and r0["pooling"]["draw_high"] == r0["draw_high"]
    assert r0["pi_low"] < r0["draw_low"] < r0["ci_low"] < r0["ci_high"] < r0["draw_high"] < r0["pi_high"]
    assert r0["draw_low"] == pytest.approx(r0["pi_low"], rel=0.15)
    assert r0["draw_high"] == pytest.approx(r0["pi_high"], rel=0.15)
    dist = sm.params_to_distributions({"r0": r0})["r0"]
    assert isinstance(dist, sm.ParamDist) and dist.scale == "log"
    assert (dist.ci_low, dist.ci_high) == (r0["draw_low"], r0["draw_high"])
    rng = random.Random(7)
    draws = sorted(dist.sample(rng) for _ in range(20_000))
    # The draws reproduce the draw interval, asymmetric on the natural scale, and stay
    # positive; they reach well past the interval of the mean.
    assert _quantile(draws, 0.025) == pytest.approx(r0["draw_low"], rel=0.03)
    assert _quantile(draws, 0.975) == pytest.approx(r0["draw_high"], rel=0.03)
    assert _quantile(draws, 0.5) == pytest.approx(r0["value"], rel=0.02)
    assert _quantile(draws, 0.025) < r0["ci_low"] and _quantile(draws, 0.975) > r0["ci_high"]
    assert draws[0] > 0
    # A whole projection runs on it, with a proportion drawn on the logit scale.
    cfr = sm.normalize_extracted_parameters(
        {"applicable": True, "cfr": {"observations": [{"article_id": i, "value": x / n, "n": n}
                                                      for i, (x, n) in enumerate([(2, 50), (10, 120), (9, 60)], 1)]}},
        {1, 2, 3}, {})["params"]["cfr"]
    dists = sm.params_to_distributions({"r0": r0, "cfr": cfr, "infectious_period_days": {"value": 5.0}})
    assert dists["cfr"].scale == "logit"
    assert (dists["cfr"].ci_low, dists["cfr"].ci_high) == (cfr["draw_low"], cfr["draw_high"])
    assert 0 < cfr["draw_low"] < cfr["draw_high"] < 1
    dists.update({"population": 1_000_000, "initial_infected": 20})
    ens = sm.simulate_ensemble(dists, days=200, n_samples=200, seed=3)
    assert ens["model"] == "SIRD"
    band = ens["summary"]["r0"]
    assert band["lower"] < r0["ci_low"] and band["upper"] > r0["ci_high"]       # not the mean's band
    assert r0["draw_low"] * 0.9 <= band["lower"] <= band["median"] <= band["upper"] <= r0["draw_high"] * 1.1


def test_three_studies_draw_far_inside_their_prediction_interval():
    """Three studies of R0 (1.8, 2.4, 3.4): the prediction interval on t with one degree of
    freedom runs from about 0.03 to 184, which no projection can use. The draw interval
    contains the interval of the mean and is far narrower: the normal bound (1.23 to 4.70)
    falls inside the interval of the mean (1.10 to 5.29, on t with two degrees of freedom),
    so the draw is that interval, never narrower."""
    r0 = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": _three_r0()}},
                                           {1, 2, 3, 4}, {})["params"]["r0"]
    assert r0["n_studies"] == 3
    assert r0["pi_low"] < 0.05 and r0["pi_high"] > 150                    # reported, unchanged
    assert r0["draw_low"] <= r0["ci_low"] < r0["ci_high"] <= r0["draw_high"]
    assert math.log(r0["draw_high"] / r0["draw_low"]) < 0.25 * math.log(r0["pi_high"] / r0["pi_low"])
    lo, hi, p = _draw_by_hand(_three_r0()[:3])
    assert (r0["draw_low"], r0["draw_high"]) == (pytest.approx(lo, rel=1e-9), pytest.approx(hi, rel=1e-9))
    normal_half = Z * math.sqrt(p["tau2"] + p["se"] ** 2)
    assert math.exp(p["mu"] - normal_half) == pytest.approx(1.234, abs=1e-3)
    assert math.exp(p["mu"] + normal_half) == pytest.approx(4.700, abs=1e-3)
    dist = sm.params_to_distributions({"r0": r0})["r0"]
    assert (dist.ci_low, dist.ci_high, dist.scale) == (r0["draw_low"], r0["draw_high"], "log")


def test_without_a_draw_interval_the_draw_is_from_the_interval():
    # A quality-weighted mean has no scale and no draw interval: its own interval, drawn as
    # a normal on the natural scale.
    obs = [{"article_id": 1, "value": 2.0, "ci_low": 1.8, "ci_high": 2.2, "interval": "ci"},
           {"article_id": 2, "value": 2.6}, {"article_id": 3, "value": 3.1}]
    mean = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": obs}},
                                             {1, 2, 3}, {1: 0.7, 2: 0.7, 3: 0.7})["params"]["r0"]
    assert mean["method"] == "quality_weighted_mean" and "draw_low" not in mean
    d = sm.params_to_distributions({"r0": mean})["r0"]
    assert (d.ci_low, d.ci_high, d.scale) == (mean["ci_low"], mean["ci_high"], "linear")
    # A pool stored with no draw interval (no tau2 nor se kept): its interval, on its scale,
    # never the t-based prediction interval.
    d = sm.params_to_distributions({"r0": {"value": 2.5, "ci_low": 2.0, "ci_high": 3.1, "scale": "log",
                                           "pi_low": 0.04, "pi_high": 150.0}})["r0"]
    assert (d.ci_low, d.ci_high, d.scale) == (2.0, 3.1, "log")
    # A value typed by hand over a pool (api/seir.py drops the scale and the bounds): the
    # interval as typed.
    d = sm.params_to_distributions({"r0": {"value": 2.0, "ci_low": 1.9, "ci_high": 2.1, "draw_low": 0.5,
                                           "draw_high": 9.0, "overridden": True}})["r0"]
    assert (d.ci_low, d.ci_high, d.scale) == (1.9, 2.1, "linear")


def test_a_user_override_drops_the_pools_bounds(monkeypatch):
    """Through the projection: a value typed over a pooled R0 keeps none of the pool's
    scale, prediction interval or draw interval, and the literature parameter keeps them
    all, so the SEIR tab shows each as what it is."""
    import main
    from conftest import patch_app
    r0 = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": _eight_r0()}},
                                           set(range(1, 9)), {})["params"]["r0"]
    spec = {"epidemic_parameters": {"applicable": True, "disease": "X",
                                    "params": {"r0": r0, "infectious_period_days": {"value": 5.0, "unit": "days"}}}}
    patch_app(monkeypatch, "_get_model_spec", lambda _sid: spec)
    out = main._seir_projection_payload("usr-test00000001", days=60, n_samples=20,
                                        overrides={"r0": {"value": 2.0, "ci_low": 1.9, "ci_high": 2.1}})
    eff = out["effective_parameters"]["r0"]
    assert eff["overridden"] is True and (eff["ci_low"], eff["ci_high"]) == (1.9, 2.1)
    assert not {"scale", "pi_low", "pi_high", "draw_low", "draw_high"} & set(eff)
    src = out["parameters"]["r0"]
    assert (src["draw_low"], src["draw_high"]) == (r0["draw_low"], r0["draw_high"])
    # Without the override, the projection carries the draw interval it drew from.
    out = main._seir_projection_payload("usr-test00000001", days=60, n_samples=20)
    assert out["effective_parameters"]["r0"]["draw_low"] == r0["draw_low"]


def test_a_linear_interval_is_drawn_as_before():
    """Nothing pooled by random effects: the normal on the natural scale, unchanged."""
    d = sm.ParamDist(2.5, 2.0, 3.0)
    assert d.scale == "linear" and d.sd() == pytest.approx(1.0 / (2 * 1.959963984540054))
    rng_a, rng_b = random.Random(1), random.Random(1)
    assert d.sample(rng_a) == pytest.approx(rng_b.gauss(2.5, d.sd()))


def test_an_unscored_study_weighs_the_median_of_the_scored_ones_never_more():
    """Two scored studies (0.7) say 2.0 and 2.2, an unscored one 6.0. The unscored study took
    1.0, above every real score (0..1), and pulled the mean to 3.725; at the median of the
    scored it weighs as they do, the plain mean 3.4, and the pooling says how many were filled."""
    obs = [{"article_id": 1, "value": 2.0}, {"article_id": 2, "value": 2.2}, {"article_id": 3, "value": 6.0}]
    for unscored in ({1: 0.7, 2: 0.7}, {1: 0.7, 2: 0.7, 3: None}, {1: 0.7, 2: 0.7, 3: 0.0}):
        p = sm.pool_weighted(obs, unscored)
        assert p["value"] == pytest.approx(3.4) and p["n_unscored"] == 1
        r0 = sm.normalize_extracted_parameters({"applicable": True, "r0": {"observations": obs}},
                                               {1, 2, 3}, unscored)["params"]["r0"]
        assert r0["value"] == pytest.approx(3.4)
        assert r0["pooling"]["quality"]["n_unscored"] == 1
    # The median of the scored, not their mean: 0.2, 0.4 and 0.9 give 0.4 to the unscored.
    p = sm.pool_weighted(obs + [{"article_id": 4, "value": 4.0}], {1: 0.2, 2: 0.4, 4: 0.9})
    assert p["value"] == pytest.approx((2.0 * 0.2 + 2.2 * 0.4 + 6.0 * 0.4 + 4.0 * 0.9) / 1.9)
    # Nobody scored: equal weights, the plain mean.
    assert sm.pool_weighted(obs, {})["value"] == pytest.approx(3.4)
    assert sm.pool_weighted(obs, {})["n_unscored"] == 3
