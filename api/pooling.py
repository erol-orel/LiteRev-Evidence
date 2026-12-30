"""Pooled estimates from the extraction: what the studies say TOGETHER.

The extraction gives, per study, the number of cases in a group and the size of that group
(`n_cases`, `pop_risk`). This pools them across the whole relevant corpus:

  - a proportion per codebook label (how often "male" or "unvaccinated" or "full PPE" is a
    case), by random-effects meta-analysis on the logit scale, with a 95% interval, a 95%
    prediction interval (where a NEW study would fall), and the heterogeneity (Q, I2, tau2);
  - an odds ratio between two labels of one group reported in the same paper (male against
    female, vaccinated against unvaccinated), pooled the same way over the papers that report both.

A pooled number is only as good as the question "are these studies measuring the same
thing?", and this code does not pretend to answer it. So it narrows what it will combine and it
shows its working:

  - rows are pooled only within one codebook label, one sheet and (by default) one disease. The
    disease is recognised whatever the spelling (`api/diseases.py`): "HPAI H5N1", "influenza
    A(H5N1)" and "H5N1" are one disease, A(H5N1), and A(H9N2) is another. Each pool lists the
    spellings it merged, so the merge can be checked;
  - fewer than `MIN_STUDIES` studies get no pooled estimate, only the studies themselves;
  - a row counts only if both counts are whole numbers with 0 <= cases <= population, and (by
    default) the quote it rests on was found in the text; rejected rows and rows two reviewers
    disagree on never count; a reviewer's correction replaces the model's value;
  - rows of one paper, one group and one disease (however spelt) that share their denominator
    and whose counts add up to it (142 men and 81 women among 225 people) give the composition
    of that sample, not groups with their cases. They stay in the proportions, marked, where
    the pooled value is then the share of that label among the people studied; every pair that
    holds one is left out of the odds ratios, and counted;
  - one study contributes one row per label and pool, so per disease however spelt when
    diseases are kept apart (one that counts a group's cases before one that gives the
    composition of the sample, then the largest population), and the ones dropped are counted;
  - every result carries its studies, their weights, and I2, so a wide disagreement is
    visible beside the number and not hidden behind it.

The statistics are the standard ones: DerSimonian-Laird for the between-study variance, the
Hartung-Knapp-Sidik-Jonkman interval (with the safeguard that it is never narrower than the
DerSimonian-Laird one) because the intervals of the plain method are too narrow with few
studies, and the Wilson interval for a single study. They are checked in the tests against
`statsmodels` and `scipy`, which this module does not import.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from itertools import combinations
from typing import Any

from fastapi import Depends, HTTPException, Query, Request
from sqlalchemy import text

# The random-effects statistics, written once for this module and for the epidemiological
# parameters of seir_model: re-exported here under their names.
from meta_analysis import chi2_sf, heterogeneity_band, pool_effects, t975  # noqa: F401

from .codebook import Index, get_index, outcome_display, outcome_names
from .core import TwoLanguageError, actor_of, app, engine, logger, require_api_key
from .exports import article_ref
from .messages import request_lang
from .diseases import disease_key, disease_spellings, fold_disease, spellings_text
from .extraction_review import load_reviews, overlay_annotated
from .notices import notices_for
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404,
                             relevant_gate_sql)

MIN_STUDIES = 3
_MAX_GROUPS = 120
_MAX_PAIRS_PER_GROUP = 15     # LISTED per group in the served page; every pair is computed and counted
_MAX_PAIRS = 40

# ─────────────────────────────────────────────────────────────────────────────
# One study
# ─────────────────────────────────────────────────────────────────────────────
def wilson(x: float, n: float, z: float = 1.959964) -> tuple[float, float]:
    """The Wilson score interval of a proportion, for a single study."""
    p = x / n
    z2 = z * z
    centre = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    # The bounds are exactly 0 with no cases and exactly 1 with all cases, not 0.9999999999999999.
    return (0.0 if x == 0 else max(0.0, centre - half)), (1.0 if x == n else min(1.0, centre + half))


def logit_proportion(x: float, n: float) -> tuple[float, float]:
    """(logit, variance). A study with no cases, or all cases, gets 0.5 added to each cell,
    which is what keeps its logit finite, and only that study."""
    a, b = x, n - x
    if a == 0 or b == 0:
        a, b = a + 0.5, b + 0.5
    return math.log(a / b), 1.0 / a + 1.0 / b


def log_odds_ratio(x1: float, n1: float, x2: float, n2: float) -> tuple[float, float]:
    """(log odds ratio of group 1 against group 2, variance), 0.5 added to every cell of a
    study that has an empty one."""
    a, b, c, d = x1, n1 - x1, x2, n2 - x2
    if 0 in (a, b, c, d):
        a, b, c, d = a + 0.5, b + 0.5, c + 0.5, d + 0.5
    return math.log((a * d) / (b * c)), 1 / a + 1 / b + 1 / c + 1 / d


# ─────────────────────────────────────────────────────────────────────────────
# Pooling
# ─────────────────────────────────────────────────────────────────────────────
def _expit(y: float) -> float:
    return 1.0 / (1.0 + math.exp(-y))


def _het(p: dict[str, Any]) -> dict[str, Any]:
    return {"Q": round(p["Q"], 3), "df": p["df"], "p": round(p["p_Q"], 4), "I2": round(p["I2"], 1),
            "tau2": round(p["tau2"], 4), "band": heterogeneity_band(p["I2"])}


def pool_proportions(studies: list[dict[str, Any]]) -> dict[str, Any]:
    """Pool studies carrying `x` (cases) and `n` (group size). Returns the pooled proportion with
    its interval and prediction interval, the heterogeneity, and each study with its own Wilson
    interval and weight."""
    ys, vs = zip(*(logit_proportion(s["x"], s["n"]) for s in studies), strict=True)
    p = pool_effects(list(ys), list(vs))
    lo, hi = p["ci"]
    pooled = {"p": _expit(p["mu"]), "ci_low": _expit(lo), "ci_high": _expit(hi),
              "pi_low": _expit(p["pi"][0]) if p["pi"] else None,
              "pi_high": _expit(p["pi"][1]) if p["pi"] else None}
    rows = []
    for s, wt in zip(studies, p["weights_pct"], strict=True):
        l, h = wilson(s["x"], s["n"])
        rows.append({**s, "p": s["x"] / s["n"], "ci_low": l, "ci_high": h, "weight_pct": wt})
    return {"pooled": pooled, "heterogeneity": _het(p), "studies": rows}


def pool_odds_ratios(studies: list[dict[str, Any]]) -> dict[str, Any]:
    """Pool studies carrying (`x1`, `n1`) and (`x2`, `n2`): the odds ratio of group 1 against 2."""
    ys, vs = zip(*(log_odds_ratio(s["x1"], s["n1"], s["x2"], s["n2"]) for s in studies), strict=True)
    p = pool_effects(list(ys), list(vs))
    lo, hi = p["ci"]
    pooled = {"or": math.exp(p["mu"]), "ci_low": math.exp(lo), "ci_high": math.exp(hi),
              "pi_low": math.exp(p["pi"][0]) if p["pi"] else None,
              "pi_high": math.exp(p["pi"][1]) if p["pi"] else None}
    rows = []
    for s, y, v, wt in zip(studies, ys, vs, p["weights_pct"], strict=True):
        se = math.sqrt(v)
        rows.append({**s, "or": math.exp(y), "ci_low": math.exp(y - 1.96 * se), "ci_high": math.exp(y + 1.96 * se),
                     "weight_pct": wt})
    return {"pooled": pooled, "heterogeneity": _het(p), "studies": rows}


# ─────────────────────────────────────────────────────────────────────────────
# From extracted rows to groups of studies
# ─────────────────────────────────────────────────────────────────────────────
def _whole(v: Any) -> int | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f == f and f.is_integer() and 0 <= f < 1e12 else None


def row_counts(o: dict[str, Any]) -> tuple[int, int] | str:
    """(cases, population) of an observation, or the reason it cannot be used: `missing`
    (a count is absent) or `invalid` (not whole numbers, or cases above the population)."""
    x_raw, n_raw = o.get("n_cases"), o.get("pop_risk")
    if x_raw is None or n_raw is None:
        return "missing"
    x, n = _whole(x_raw), _whole(n_raw)
    if x is None or n is None or n < 1 or x > n:
        return "invalid"
    return x, n


def group_key(o: dict[str, Any], split_disease: bool, composition: bool = False) -> tuple:
    """(sheet, group, label, disease, outcome, composition): what a pool may combine.

    The outcome is WHAT the row counts (`codebook.normalise_outcome`): deaths among men and
    infections among men are two pools, never one average. A row read before the outcome was
    asked carries "" and pools only with its like, which the panel and the brief say.
    `composition` keeps the make-up of a sample (142 men among 225 people) out of the pool of
    case rates: the two answer different questions."""
    return (o.get("sheet") or "", o.get("group_key") or "", o.get("covariate_key") or "",
            disease_key(o.get("disease")) if split_disease else "",
            o.get("outcome_key") or "", bool(composition))


def _spelt(rows: list[dict[str, Any]]) -> list[Any]:
    """The disease as one study's rows wrote it, each spelling once (a study's two rows of a
    comparison may write it alike or not)."""
    seen: dict[str, Any] = {}
    for r in rows:
        seen.setdefault(fold_disease(r["obs"].get("disease")), r["obs"].get("disease"))
    return list(seen.values())


#: Rows whose counts add up to their shared denominator give or take 2 people or 2% of it,
#: whichever is larger (a few people whose sex was not recorded, a rounding), but never more
#: than 5% of it: in a sample of a handful two people are not a rounding, and two species
#: tested in batches of four (2 and 1 positive) are not one sample split in two.
COMPOSITION_TOLERANCE_PEOPLE = 2
COMPOSITION_TOLERANCE_SHARE = 0.02
COMPOSITION_TOLERANCE_CAP = 0.05


def adds_up_to(total: int, n: int) -> bool:
    """Whether counts that add up to `total` account for the `n` people they are counted out of."""
    tolerance = min(max(COMPOSITION_TOLERANCE_PEOPLE, COMPOSITION_TOLERANCE_SHARE * n), COMPOSITION_TOLERANCE_CAP * n)
    return abs(total - n) <= tolerance


def is_composition_pair(x1: int, n1: int, x2: int, n2: int) -> bool:
    """Whether two rows of one paper, (cases, population) for two labels of one group, give the
    composition of one sample (142 men and 81 women among 225 people) rather than two groups
    with their cases: one denominator, and counts that add up to it. An odds ratio between them
    compares how the sample divides, not a risk. Two real groups each have their own size, so
    different denominators are never composition, and nor are counts well short of the total
    (5 and 20 cases in two arms of 100)."""
    return n1 == n2 and adds_up_to(x1 + x2, n1)


def composition_labels(counts: dict[str, int], n: int) -> set[str]:
    """Of the labels one paper counts out of the same `n` people in one group ({label: count}),
    those whose rows give the composition of that sample: all of them when their counts add up
    to n (children, adults and older adults among the same 225 people, which no two of them do
    alone), else each pair that does."""
    if len(counts) < 2:
        return set()
    if adds_up_to(sum(counts.values()), n):
        return set(counts)
    return {lab for a, b in combinations(sorted(counts), 2) if is_composition_pair(counts[a], n, counts[b], n)
            for lab in (a, b)}


def _sample_cell(r: dict[str, Any]) -> tuple:
    """Where one paper's rows can split one sample: its sheet, its group and its disease, by key
    (`api/diseases.py`), and the paper. "H5N1" on the men's row and "HPAI H5N1" on the women's
    are one disease, so one sample; A(H5N1) and A(H9N2) are two, even when the pools merge
    diseases on request."""
    o = r["obs"]
    return (o.get("sheet") or "", o.get("group_key") or "", disease_key(o.get("disease")),
            o.get("outcome_key") or "", r["article_id"])


def composition_rows(rows: list[dict[str, Any]]) -> set[tuple]:
    """The rows that give the composition of their paper's sample, as (sheet, group, disease
    key, article, label, population): in one paper, one group and one disease, the labels
    counted out of the same population whose counts split it (`composition_labels`). Two rows
    of two diseases that share a denominator are never one sample."""
    cells: dict[tuple, dict[int, dict[str, int]]] = {}
    for r in rows:
        label = r["obs"].get("covariate_key") or ""
        counts = cells.setdefault(_sample_cell(r), {}).setdefault(r["n"], {})
        # One label read twice out of the same population: the larger count is the one that can
        # be a share of the sample (cases counted among everyone would be the smaller).
        counts[label] = max(counts.get(label, 0), r["x"])
    return {(*cell, label, n) for cell, by_n in cells.items() for n, counts in by_n.items()
            for label in composition_labels(counts, n)}


def build_groups(rows: list[dict[str, Any]], split_disease: bool = True) -> tuple[dict[tuple, list[dict]], int]:
    """{(sheet, group, label, disease, outcome, composition): [one row per STUDY]}, and how
    many rows were dropped because one study gave that label twice.

    One STUDY, not one paper: a cohort published as a preprint and as an article, or a
    baseline paper and its follow-up, is one study as soon as a reviewer has marked the pair
    "companion report of the same study" or "same record" (`collect_rows` reads those words
    into `study_id`). Its reports entered the pool twice, each with full weight. The row kept
    is the one with the largest population, the fullest report, and the others are named on it
    (`also_reported_in`).

    The make-up of a sample (142 men among 225 people) and a rate of cases among men are
    separate pools now, by the key, rather than one pool marked afterwards: their average was
    neither a risk nor a share. Each row keeps `composition`, read within one disease and one
    outcome (`composition_rows`) even where `split_disease` is off."""
    composition = composition_rows(rows)
    best: dict[tuple, dict[Any, dict]] = {}
    dropped = 0
    for r in rows:
        label = r["obs"].get("covariate_key") or ""
        is_comp = (*_sample_cell(r), label, r["n"]) in composition
        k = group_key(r["obs"], split_disease, is_comp)
        row = {**r, "composition": is_comp}
        study = r.get("study_id") or r["article_id"]
        cur = best.setdefault(k, {}).get(study)
        if cur is None:
            best[k][study] = row
        else:
            dropped += 1
            # The fullest report of the study, then the larger population.
            keep, other = (row, cur) if row["n"] > cur["n"] else (cur, row)
            also = ({*(keep.get("also_reported_in") or ()), *(other.get("also_reported_in") or ()),
                     other["article_id"]} - {keep["article_id"]})
            best[k][study] = {**keep, "also_reported_in": sorted(also)}
    return {k: list(v.values()) for k, v in best.items()}, dropped


def _by_category(groups: dict[tuple, list[dict]]) -> dict[tuple, dict[str, dict[Any, dict]]]:
    """{(sheet, group, disease, outcome): {label: {study: row}}}: the labels of one group side
    by side, within one outcome, one row per study. Where a study gives both a rate and the
    make-up of its sample for one label, the rate is the row kept here: the odds ratios leave
    the make-up out, and count it (`composition_pairs`)."""
    by_cat: dict[tuple, dict[str, dict[Any, dict]]] = {}
    for (sheet, g, label, disease, outcome, _comp), items in groups.items():
        for r in items:
            at = by_cat.setdefault((sheet, g, disease, outcome), {}).setdefault(label, {})
            study = r.get("study_id") or r["article_id"]
            if at.get(study) is None or (at[study]["composition"] and not r["composition"]):
                at[study] = r
    return by_cat


def composition_pairs(groups: dict[tuple, list[dict]]) -> int:
    """How many pairs of rows (two labels of one group, from one paper) the odds ratios leave out
    because one of the two gives the composition of the sample."""
    n = 0
    for labels in _by_category(groups).values():
        flags: dict[int, list[bool]] = {}
        for by_article in labels.values():
            for aid, r in by_article.items():
                flags.setdefault(aid, []).append(r["composition"])
        n += sum(math.comb(len(f), 2) - math.comb(f.count(False), 2) for f in flags.values())
    return n


def _study(r: dict[str, Any]) -> dict[str, Any]:
    return {"article_id": r["article_id"], "study_id": r.get("study_id") or r["article_id"],
            "title": r["title"], "year": r["year"], "first_author": r["first_author"],
            "x": r["x"], "n": r["n"], "review_status": r["review_status"], "notice": r.get("notice"),
            # The other reports of this study, which a reviewer marked as companions: read
            # once, named here, and never counted a second time in the pool.
            "also_reported_in": list(r.get("also_reported_in") or [])}


def pooled_groups(rows: list[dict[str, Any]], min_studies: int = MIN_STUDIES, split_disease: bool = True,
                  groups: dict[tuple, list[dict]] | None = None) -> list[dict[str, Any]]:
    """`groups`: what `build_groups(rows, split_disease)` already returned, so the rows are
    not grouped again (audit A7-35)."""
    if groups is None:
        groups, _ = build_groups(rows, split_disease)
    out = []
    for (sheet, g, label, disease, outcome, composition), items in groups.items():
        studies = [{**_study(r), "composition": r["composition"]} for r in items]
        entry: dict[str, Any] = {
            "sheet": sheet, "group": g, "label": label, "disease": disease or None,
            # WHAT these studies count, and whether the pool is a rate or the make-up of the
            # samples. A pool of rows read before the outcome was asked says so (None).
            "outcome": outcome or None, "composition": bool(composition),
            "outcome_as_written": sorted({w for r in items if (w := r["obs"].get("outcome"))}),
            "disease_spellings": disease_spellings(r["obs"].get("disease") for r in items),
            "label_path": items[0]["obs"].get("label_path"), "mapped": bool(items[0]["obs"].get("matched")),
            "k": len(studies), "n_total": sum(s["n"] for s in studies), "events_total": sum(s["x"] for s in studies),
            # Studies whose row is the share of this label in their sample: where they are all
            # of k, the pooled value is who was studied, not how often this group is a case.
            "k_composition": sum(1 for s in studies if s["composition"]),
            "k_companion_reports": sum(len(s.get("also_reported_in") or []) for s in studies),
            "pooled": None, "heterogeneity": None, "studies": studies, "reason": None,
        }
        if len(studies) >= max(min_studies, 2):
            entry.update(pool_proportions(studies))
        else:
            entry["reason"] = "too_few_studies"
            for s in studies:
                s["p"], (s["ci_low"], s["ci_high"]) = s["x"] / s["n"], wilson(s["x"], s["n"])
        out.append(entry)
    out.sort(key=lambda e: (-e["k"], -e["n_total"], e["sheet"], e["label"]))
    # AUCUNE coupe ici : la fonction est pure et rend tout ce qu'elle a calculé. La
    # coupe appartient à la réponse servie, qui doit la DIRE (cf. pooled_estimates) : le
    # panneau affichait « Libellés avec moins de 3 études (120) » alors qu'il y en avait
    # 306, parce qu'il comptait la liste déjà tronquée, et le CSV téléchargé ne portait
    # que les 120 premiers sans un mot.
    return out


def pooled_comparisons(rows: list[dict[str, Any]], order: dict[tuple, int], min_studies: int = MIN_STUDIES,
                       split_disease: bool = True, groups: dict[tuple, list[dict]] | None = None) -> list[dict[str, Any]]:
    """Odds ratios between two labels of one group, over the papers that report both. The pair is
    ordered as the codebook orders its labels (male before female). A paper whose row for either
    label gives the composition of its sample is left out of the pair, and counted in
    `excluded_composition`: 142 men and 81 women among 225 people are not two groups with cases.
    A paper whose two rows are of two diseases (possible only with `split_disease` off) is left
    out too, and counted in `excluded_other_disease`.
    `groups`: what `build_groups(rows, split_disease)` already returned (audit A7-35)."""
    if groups is None:
        groups, _ = build_groups(rows, split_disease)
    out = []
    for (sheet, g, disease, outcome), labels in _by_category(groups).items():
        pairs = []
        for a, b in combinations(sorted(labels), 2):
            common = labels[a].keys() & labels[b].keys()
            # With the diseases merged, each label keeps its own row of a paper, so the men's
            # row can be its H9N2 one and the women's its H5N1 one: an odds ratio between them
            # answers no question. A paper's pair is kept only within one disease (by key).
            same = {aid for aid in common
                    if disease_key(labels[a][aid]["obs"].get("disease")) == disease_key(labels[b][aid]["obs"].get("disease"))}
            kept = sorted(aid for aid in same if not (labels[a][aid]["composition"] or labels[b][aid]["composition"]))
            if len(kept) >= max(min_studies, 2):
                pairs.append((len(kept), a, b, kept, len(same) - len(kept), len(common) - len(same)))
        for _k, a, b, kept, left_out, other_disease in sorted(pairs, key=lambda p: p[:3], reverse=True):
            first, second = sorted((a, b), key=lambda lab: (order.get((sheet, g, lab), 10 ** 6), lab))
            studies, written = [], []
            for aid in kept:
                r1, r2 = labels[first][aid], labels[second][aid]
                studies.append({**_study(r1), "x1": r1["x"], "n1": r1["n"], "x2": r2["x"], "n2": r2["n"]})
                written += _spelt([r1, r2])
            out.append({"sheet": sheet, "group": g, "disease": disease or None, "outcome": outcome or None,
                        "disease_spellings": disease_spellings(written), "a": first, "b": second,
                        "k": len(studies), "excluded_composition": left_out,
                        "excluded_other_disease": other_disease, **pool_odds_ratios(studies)})
    out.sort(key=lambda e: (-e["k"], e["sheet"], e["group"], e["a"]))
    return out


# ─────────────────────────────────────────────────────────────────────────────
# From the database
# ─────────────────────────────────────────────────────────────────────────────


#: Words of the title that name a study whose record carries no author, before an ellipsis.
TITLE_LABEL_WORDS = 4


def title_label(title: str | None) -> str:
    """The first words of a title, to name a study whose record carries no author: a study read
    "? 2013" in the forest plot and the workbook, which says nothing a reader can find."""
    words = (title or "").split()
    if not words:
        return ""
    return " ".join(words[:TITLE_LABEL_WORDS]) + ("…" if len(words) > TITLE_LABEL_WORDS else "")


def _pool_first_author(authors: str | None) -> str:
    first = (authors or "").replace("\n", ";").split(";")[0].split(",")[0].strip()
    return first.split()[0] if first else ""


def collect_rows(scenario_id: str, reviewed_only: bool = False, verified_only: bool = True) -> tuple[list[dict], dict[str, int], Index]:
    """The rows that may be pooled, from EVERY relevant extracted article, and why the others
    were left out."""
    thr = _get_scenario_threshold(scenario_id)
    gate = relevant_gate_sql("d", "ars", ":thr")
    index = get_index(scenario_id)
    with engine.connect() as conn:
        arts = conn.execute(text(f"""
            SELECT d.id, d.title, d.year, d.authors, d.extraction_json
            FROM literature_document d JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE ars.scenario_id = :sid AND {gate} AND jsonb_typeof(d.extraction_json->'observations') = 'array'
        """), {"sid": scenario_id, "thr": thr}).mappings().all()
    reviews = load_reviews([int(a["id"]) for a in arts], scenario_id)
    # One study, two records: the pairs a reviewer marked "companion report of the same
    # study" or "same record" (`neighbours.study_ids`). They were pooled as two studies.
    from .neighbours import study_ids as _study_ids
    studies = _study_ids(scenario_id, [int(a["id"]) for a in arts])
    # Pooled all the same: whether a retracted study stays in the review is a reviewer's decision.
    notices = notices_for(a["id"] for a in arts)
    excl = {"rejected": 0, "conflict": 0, "not_reviewed": 0, "quote_not_found": 0, "missing_counts": 0, "invalid_counts": 0}
    rows: list[dict] = []
    for a in arts:
        stored = [o for o in a["extraction_json"].get("observations", []) if isinstance(o, dict)]
        obs, _stale = overlay_annotated(int(a["id"]), stored, index, reviews)
        for o in obs:
            st = o["review_status"]
            if st in ("rejected", "conflict"):
                excl[st] += 1
                continue
            if reviewed_only and st == "unreviewed":
                excl["not_reviewed"] += 1
                continue
            eff = o["effective"]
            if verified_only and eff.get("quote_verified") is not True:
                excl["quote_not_found"] += 1
                continue
            c = row_counts(eff)
            if isinstance(c, str):
                excl[f"{c}_counts"] += 1
                continue
            rows.append({"article_id": int(a["id"]), "title": a["title"], "year": a["year"],
                         "first_author": _pool_first_author(a["authors"]), "x": c[0], "n": c[1],
                         "study_id": studies.get(int(a["id"]), int(a["id"])),
                         "review_status": st, "obs": eff,
                         "notice": (notices.get(int(a["id"])) or {}).get("kind")})
    return rows, excl, index


def display_names(index, lang: str = "en") -> dict[tuple, str]:
    """{(sheet, l1, l2): the name the codebook gives that node}. Pur.

    Le codebook porte deux choses par noeud : une CLÉ (`sex_gender`, `pcr_positive`), qui
    sert à regrouper, et un NOM (`Sex or gender`, `PCR positive`), qui sert à lire. Le
    panneau groupé affichait la clé, underscores remplacés par des espaces, d'où des
    libellés comme « sex gender > pcr positive » qu'un relecteur ne reconnaît pas comme
    son propre vocabulaire."""
    out: dict[tuple, str] = {}
    for n in getattr(index, "nodes", []) or []:
        name = n.get(f"label_{lang}") or n.get("label_en")
        if name:
            out[(n.get("sheet"), n.get("l1"), n.get("l2") or None)] = name
    return out


def display_path(names: dict[tuple, str], sheet: str, group: str, label: str | None,
                 lang: str = "en") -> str:
    """« Sex or gender > Male » : le groupe et sa valeur tels que le codebook les nomme.
    Une clé sans nom retombe sur elle-même, lisible (underscores en espaces). Pur."""
    def _one(l1: str | None, l2: str | None) -> str:
        return names.get((sheet, l1, l2)) or str(l2 or l1 or "").replace("_", " ")

    head = _one(group, None)
    return f"{head} > {_one(group, label)}" if label else head


#: The analysis settings of a review, and what they mean. They are stored on the scenario
#: (`scenario_settings.analysis_json`), so the panel, the evidence brief, the extraction
#: report and the exports all read the SAME ones: a reviewer who asked for the rows a
#: reviewer accepted saw one number on screen while the brief and the report carried
#: another, computed with the defaults (audit analysis-3).
#: The methodological settings of a review, in one place: which rows the pooled estimates
#: rest on, and what the review asks of its studies, which decides the risk-of-bias tool
#: (api/rob_tools.choose_tool). `rob_question_kind`: intervention, exposure or prevalence;
#: `rob_prefer_nos`: the review reports Newcastle-Ottawa on its cohort and case-control
#: studies, for a protocol that names it.
ANALYSIS_DEFAULTS: dict[str, Any] = {"reviewed_only": False, "verified_only": True,
                                     "split_disease": True, "min_studies": MIN_STUDIES,
                                     "rob_question_kind": "exposure", "rob_prefer_nos": False}


def clean_analysis_settings(raw: Any) -> dict[str, Any]:
    """The settings a reviewer may store, validated. PURE. Raises ValueError on a bad one."""
    if not isinstance(raw, dict):
        raise TwoLanguageError("the analysis settings must be an object",
                               "les réglages d'analyse doivent être un objet")
    out = dict(ANALYSIS_DEFAULTS)
    for k, v in raw.items():
        if k in ("reviewed_only", "verified_only", "split_disease", "rob_prefer_nos"):
            if not isinstance(v, bool):
                raise TwoLanguageError(f"{k} must be true or false", f"{k} doit être vrai ou faux")
            out[k] = v
        elif k == "min_studies":
            try:
                n = int(v)
            except (TypeError, ValueError):
                n = -1
            if not 2 <= n <= 20:
                raise TwoLanguageError("min_studies must be between 2 and 20",
                                       "min_studies doit être entre 2 et 20")
            out[k] = n
        elif k == "rob_question_kind":
            from .rob_tools import QUESTION_KINDS           # lazy: rob_tools is loaded after pooling
            if str(v) not in QUESTION_KINDS:
                raise TwoLanguageError(f"rob_question_kind must be one of {', '.join(QUESTION_KINDS)}",
                                       f"rob_question_kind doit valoir {', '.join(QUESTION_KINDS)}")
            out[k] = str(v)
        elif k not in ("updated_at", "updated_by"):
            raise TwoLanguageError(f"unknown setting {k!r}", f"réglage inconnu {k!r}")
    return out


def analysis_settings(scenario_id: str) -> dict[str, Any]:
    """The review's analysis settings, the defaults where it stored none. Never raises."""
    out = dict(ANALYSIS_DEFAULTS)
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT analysis_json FROM scenario_settings WHERE scenario_id = :sid"),
                               {"sid": scenario_id}).mappings().first()
        stored = (row or {}).get("analysis_json")
        if isinstance(stored, dict):
            out.update({k: v for k, v in stored.items() if k in ANALYSIS_DEFAULTS})
            for k in ("updated_at", "updated_by"):
                if stored.get(k):
                    out[k] = stored[k]
    except Exception as e:                                   # noqa: BLE001 - the defaults, never a failure
        logger.warning(f"analysis_settings {scenario_id}: {e}")
    return out


@app.get("/user-scenarios/{scenario_id}/analysis/settings")
def get_analysis_settings(scenario_id: str) -> dict[str, Any]:
    """The settings every pooled estimate of this review is computed with."""
    _get_user_scenario_or_404(scenario_id)
    return {"scenario_id": scenario_id, "settings": analysis_settings(scenario_id),
            "defaults": dict(ANALYSIS_DEFAULTS)}


@app.put("/user-scenarios/{scenario_id}/analysis/settings")
def put_analysis_settings(scenario_id: str, payload: dict, request: Request = None,
                          _: None = Depends(require_api_key)) -> dict[str, Any]:
    """Stores the analysis settings of the review. The panel, the brief, the extraction
    report and the exports read them from here, so what a reviewer sees on screen is what
    the review publishes."""
    _get_user_scenario_or_404(scenario_id)
    try:
        settings = clean_analysis_settings(payload)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    settings["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    settings["updated_by"] = actor_of(request)
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO scenario_settings (scenario_id, analysis_json) VALUES (:sid, CAST(:j AS jsonb))
            ON CONFLICT (scenario_id) DO UPDATE SET analysis_json = EXCLUDED.analysis_json
        """), {"sid": scenario_id, "j": json.dumps(settings)})
    return {"scenario_id": scenario_id, "settings": settings}


def pooled_estimates(scenario_id: str, reviewed_only: bool | None = None, verified_only: bool | None = None,
                     split_disease: bool | None = None, min_studies: int | None = None, full: bool = False,
                     lang: str = "en") -> dict[str, Any]:
    """A setting left at None is the review's own (`analysis_settings`), so the brief, the
    report and the exports compute what the panel shows."""
    stored = analysis_settings(scenario_id)
    asked = {"reviewed_only": reviewed_only, "verified_only": verified_only,
             "split_disease": split_disease, "min_studies": min_studies}
    used = {k: (stored[k] if v is None else v) for k, v in asked.items()}
    reviewed_only, verified_only = used["reviewed_only"], used["verified_only"]
    split_disease, min_studies = used["split_disease"], used["min_studies"]
    rows, excl, index = collect_rows(scenario_id, reviewed_only, verified_only)
    order = {(n["sheet"], n["l1"], n["l2"]): i for i, n in enumerate(index.nodes) if n.get("l2")}
    names = display_names(index, lang)
    out_names = outcome_names(index, lang)
    # The rows grouped ONCE: the proportions, the odds ratios and the count of composition
    # pairs each grouped them again (audit A7-35). Read-only from here on.
    _groups, dropped = build_groups(rows, split_disease)
    # Pairs, where the other reasons count rows: a row that gives the composition of a sample
    # still counts in the proportions, marked, and only the odds ratios leave it out.
    excl = {**excl, "composition": composition_pairs(_groups)}
    _all_pooled = pooled_groups(rows, min_studies, split_disease, groups=_groups)
    _all_comps = pooled_comparisons(rows, order, min_studies, split_disease, groups=_groups)
    # Le nom lisible, à côté de la clé qui reste la clé : rien en aval ne change de
    # regroupement, seul l'affichage cesse de montrer l'identifiant interne.
    for g in _all_pooled:
        g["label_display"] = display_path(names, g["sheet"], g["group"], g["label"], lang)
        g["group_display"] = display_path(names, g["sheet"], g["group"], None, lang)
        g["outcome_display"] = outcome_display(out_names, g.get("outcome"))
    for c in _all_comps:
        c["group_display"] = display_path(names, c["sheet"], c["group"], None, lang)
        c["outcome_display"] = outcome_display(out_names, c.get("outcome"))
        c["a_display"] = display_path(names, c["sheet"], c["group"], c["a"], lang).split(" > ")[-1]
        c["b_display"] = display_path(names, c["sheet"], c["group"], c["b"], lang).split(" > ")[-1]
    pooled, pooled_total = (_all_pooled if full else _all_pooled[:_MAX_GROUPS]), len(_all_pooled)
    (comps, over_group), comps_total = ((_all_comps, 0) if full else _listed_comparisons(_all_comps)), len(_all_comps)
    # Compté sur TOUT ce qui existe, pas sur la page servie : c'est la ligne que le
    # panneau affiche, et elle disait 120 pour 306.
    _too_few = sum(1 for g in _all_pooled if g.get("reason") == "too_few_studies")
    return {
        "scenario_id": scenario_id,
        "filters": {"reviewed_only": reviewed_only, "verified_only": verified_only,
                    "split_disease": split_disease, "min_studies": min_studies},
        # The review's stored settings, and whether this reading used them as they are: the
        # brief, the report and the exports always do.
        "settings": stored, "settings_used": all(v is None for v in asked.values()),
        # Pools whose rows were read before the outcome was asked of the extraction: they say
        # nothing of WHAT they count, and are not mixed with the pools that do.
        "groups_without_outcome": sum(1 for g in _all_pooled if not g.get("outcome")),
        "groups_composition": sum(1 for g in _all_pooled if g.get("composition")),
        "companion_rows_dropped": sum(g.get("k_companion_reports") or 0 for g in _all_pooled),
        "n_rows_used": len(rows), "n_duplicate_rows_dropped": dropped, "excluded": excl,
        "pooled": pooled,
        "comparisons": comps,
        # Ce qui EXISTE, à côté de ce qui est servi. Le panneau comptait ses libellés
        # « trop peu nombreux » sur la liste tronquée, et le CSV téléchargé ne portait
        # que les 120 premiers sans le dire.
        "groups_total": pooled_total,
        "groups_returned": len(pooled),
        "groups_truncated": pooled_total > len(pooled),
        "groups_too_few_studies": _too_few,
        "comparisons_total": comps_total,
        "comparisons_returned": len(comps),
        "comparisons_truncated": comps_total > len(comps),
        "comparisons_over_group_cap": over_group, "full": bool(full),
        "caps": {"groups": _MAX_GROUPS, "comparisons": _MAX_PAIRS,
                 "pairs_per_group": _MAX_PAIRS_PER_GROUP},
    }


@app.get("/user-scenarios/{scenario_id}/extraction/pooled")
def get_pooled_estimates(scenario_id: str, reviewed_only: bool | None = Query(None),
                         verified_only: bool | None = Query(None), split_disease: bool | None = Query(None),
                         min_studies: int | None = Query(None, ge=2, le=20),
                         full: bool = Query(False)) -> dict[str, Any]:
    """Pooled proportions and odds ratios over the whole relevant corpus. See the module note
    for what is pooled, what is left out, and how to read it."""
    _get_user_scenario_or_404(scenario_id)
    try:
        return pooled_estimates(scenario_id, reviewed_only, verified_only, split_disease, min_studies, full,
                               lang=request_lang())
    except Exception as e:                                       # noqa: BLE001
        logger.warning(f"pooled_estimates {scenario_id}: {e}")
        raise


# ─────────────────────────────────────────────────────────────────────────────
# What is listed, and everything as tables (the CSV download, the Excel export)
# ─────────────────────────────────────────────────────────────────────────────
def _listed_comparisons(comps: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """The comparisons a served page lists: the `_MAX_PAIRS_PER_GROUP` with the most papers in
    each group (one group with many labels, occupation has 55 possible pairs, does not fill the
    page), then the first `_MAX_PAIRS`; and how many were passed over for their group's cap.
    Every pair is computed and counted all the same: the cap was 6, applied before anything was
    counted, so the seventh odds ratio of a group was never computed."""
    per_group: dict[tuple, int] = {}
    listed, over = [], 0
    for c in comps:                                   # already ordered by papers, most first
        key = (c["sheet"], c["group"], c["disease"])
        if per_group.get(key, 0) >= _MAX_PAIRS_PER_GROUP:
            over += 1
            continue
        per_group[key] = per_group.get(key, 0) + 1
        listed.append(c)
    return listed[:_MAX_PAIRS], over


POOLED_LABEL_HEADER = ["Sheet", "Group", "Label", "Codebook label", "Outcome", "Kind", "Disease",
                       "Studies", "Cases", "People",
                       "Pooled proportion", "95% CI low", "95% CI high", "95% PI low", "95% PI high",
                       "I2 (%)", "tau2", "Disagreement", "Pooled", "Studies (first author year [ID]: cases/people)",
                       "Studies giving the composition of the sample", "Companion reports folded in",
                       "Disease as written (studies)"]
COMPARISON_HEADER = ["Sheet", "Group", "Disease", "Outcome", "Label A", "Label B", "Studies",
                     "Odds ratio (A against B)",
                     "95% CI low", "95% CI high", "95% PI low", "95% PI high", "I2 (%)", "tau2", "Disagreement",
                     "Studies (first author year [ID]: A cases/people vs B cases/people)",
                     "Papers left out (composition of the sample)", "Disease as written (studies)"]


def _who(s: dict[str, Any]) -> str:
    """`Smith 2021 [LR123]`: the study as a reader names it, and the LiteRev ID that finds it in
    the app and in every other export."""
    name = s.get("first_author") or title_label(s.get("title")) or "?"
    who = f"{name} {s.get('year') or ''}".strip()
    return f"{who} [{article_ref(s['article_id'])}]" if s.get("article_id") is not None else who


def pooled_label_rows(groups: list[dict[str, Any]]) -> list[list[Any]]:
    """One row per label, pooled or not (`Pooled` = N: fewer studies than asked), ending with how
    many of its studies give the composition of their sample and the disease as written."""
    out = []
    for g in groups:
        p, h = g.get("pooled") or {}, g.get("heterogeneity") or {}
        out.append([g["sheet"], g["group"], g["label"], g.get("label_path"),
                    g.get("outcome_display") or g.get("outcome") or "not recorded",
                    "composition of the sample" if g.get("composition") else "rate",
                    g.get("disease"), g["k"],
                    g["events_total"], g["n_total"], p.get("p"), p.get("ci_low"), p.get("ci_high"),
                    p.get("pi_low"), p.get("pi_high"), h.get("I2"), h.get("tau2"), h.get("band"),
                    "Y" if g.get("pooled") else "N",
                    "; ".join(f"{_who(s)}: {s['x']}/{s['n']}" for s in g.get("studies") or []),
                    g.get("k_composition"), g.get("k_companion_reports"),
                    spellings_text(g.get("disease_spellings") or [])])
    return out


def comparison_rows(comps: list[dict[str, Any]]) -> list[list[Any]]:
    """One row per comparison between two labels of a group, ending with how many papers were
    left out because a row gives the composition of their sample, and the disease as written."""
    out = []
    for c in comps:
        p, h = c.get("pooled") or {}, c.get("heterogeneity") or {}
        out.append([c["sheet"], c["group"], c.get("disease"),
                    c.get("outcome_display") or c.get("outcome") or "not recorded",
                    c["a"], c["b"], c["k"], p.get("or"),
                    p.get("ci_low"), p.get("ci_high"), p.get("pi_low"), p.get("pi_high"), h.get("I2"),
                    h.get("tau2"), h.get("band"),
                    "; ".join(f"{_who(s)}: {s.get('x1')}/{s.get('n1')} vs {s.get('x2')}/{s.get('n2')}"
                              for s in c.get("studies") or []),
                    c.get("excluded_composition"), spellings_text(c.get("disease_spellings") or [])])
    return out


def pooled_csv(result: dict[str, Any]) -> str:
    """Every label and every comparison of a `full` result, one long table: `kind` is
    `proportion` (label B and the odds ratio empty) or `odds_ratio` (cases and people empty).
    The last three columns say what the panel marks beside each number: `k_composition`, the
    studies of a proportion whose row gives the composition of their sample (a share of who was
    studied, not a rate); `excluded_composition`, the papers an odds ratio left out for that;
    `disease_as_written`, the spellings merged under the disease."""
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["kind", "sheet", "group", "label", "label_b", "codebook_label", "outcome", "row_kind",
                "disease", "studies", "cases", "people", "estimate", "ci_low", "ci_high", "pi_low", "pi_high",
                "I2", "tau2", "disagreement", "pooled", "study_list", "k_composition", "k_companion_reports",
                "excluded_composition", "disease_as_written"])
    for r in pooled_label_rows(result["pooled"]):
        # r: sheet, group, label, codebook label, outcome, kind, disease, k, cases, people, ...
        w.writerow(["proportion", r[0], r[1], r[2], None, r[3], r[4], r[5], r[6], *r[7:20], r[20], r[21],
                    None, r[22]])
    for r in comparison_rows(result["comparisons"]):
        # r: sheet, group, disease, outcome, A, B, k, OR, ...
        w.writerow(["odds_ratio", r[0], r[1], r[4], r[5], None, r[3], "rate", r[2], r[6], None, None,
                    *r[7:15], "Y", r[15], None, None, r[16], r[17]])
    return buf.getvalue()


@app.get("/user-scenarios/{scenario_id}/extraction/pooled/export")
def export_pooled_estimates(scenario_id: str, reviewed_only: bool | None = Query(None),
                            verified_only: bool | None = Query(None), split_disease: bool | None = Query(None),
                            min_studies: int | None = Query(None, ge=2, le=20)):
    """EVERY label (pooled or with too few studies) and EVERY comparison as one CSV, with the
    same filters as the panel. The panel lists a capped page; this is the whole of it."""
    import re

    from fastapi.responses import Response
    _get_user_scenario_or_404(scenario_id)
    res = pooled_estimates(scenario_id, reviewed_only, verified_only, split_disease, min_studies, full=True)
    return Response(content=pooled_csv(res).encode("utf-8-sig"), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="pooled_{re.sub(r"[^A-Za-z0-9_-]", "_", scenario_id)}.csv"',
        "X-Labels": str(len(res["pooled"])), "X-Comparisons": str(len(res["comparisons"]))})


# ─────────────────────────────────────────────────────────────────────────────
# The analysis, for the evidence brief (step 6 writes over step 5)
# ─────────────────────────────────────────────────────────────────────────────
#: The longest the analysis block of the brief's prompt may be, cut by whole lines.
ANALYSIS_PROMPT_CHARS = 5000


def _prompt_pct(v: float) -> str:
    return f"{100 * v:.1f} %"


def _prompt_num(v: Any) -> str:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or v != v:
        return "?"
    return f"{v:.3g}"


def pooled_to_prompt(p: dict[str, Any] | None) -> list[tuple[str, str]]:
    """The pooled proportions and odds ratios of `pooled_estimates` as prompt sections, one per
    estimate, each with its interval, its number of studies and its heterogeneity. Only the
    groups that HAVE a pooled value (at least `min_studies` studies): a lone study is no pooled
    estimate and is not offered as one. [] when nothing is pooled. PURE."""
    if not p:
        return []
    groups = [g for g in (p.get("pooled") or []) if g.get("pooled")]
    comps = [c for c in (p.get("comparisons") or []) if c.get("pooled")]
    out: list[tuple[str, str]] = []
    for g in groups:
        pl, het = g["pooled"], g.get("heterogeneity") or {}
        disease = f" [{g['disease']}]" if g.get("disease") else ""
        # WHAT the pool counts, beside the group it counts it in: the brief said "proportion
        # male 23 %" of a pool that mixed deaths, infections and the make-up of samples.
        issue = (f" ; issue : {g.get('outcome_display') or g['outcome']}" if g.get("outcome")
                 else " ; issue non enregistree")       # dit une fois dans la consigne
        note = (" ; part de ce groupe parmi les personnes etudiees, pas une frequence de cas"
                if g.get("composition") or (g.get("k_composition") and g["k_composition"] == g["k"]) else "")
        out.append((f"proportion {g.get('label_display') or g.get('label')}{issue}",
                    f"- Proportion {g.get('label_display') or g.get('label')}{disease}{issue} : {_prompt_pct(pl['p'])} "
                    f"(IC95 {_prompt_pct(pl['ci_low'])} a {_prompt_pct(pl['ci_high'])}), k={g['k']} etudes, "
                    f"n={g.get('n_total', 0)}, I2={het.get('I2', 0):.0f} %{note}"))
    for c in comps:
        pl, het = c["pooled"], c.get("heterogeneity") or {}
        disease = f" [{c['disease']}]" if c.get("disease") else ""
        a = c.get("a_display") or c.get("a")
        b = c.get("b_display") or c.get("b")
        issue = (f" ; issue : {c.get('outcome_display') or c['outcome']}" if c.get("outcome")
                 else " ; issue non enregistree")
        out.append((f"rapport de cotes {a}/{b}{issue}",
                    f"- Rapport de cotes {a} contre {b} ({c.get('group_display') or c.get('group')})"
                    f"{disease}{issue} : "
                    f"{pl['or']:.2f} (IC95 {pl['ci_low']:.2f} a {pl['ci_high']:.2f}), k={c['k']} etudes, "
                    f"I2={het.get('I2', 0):.0f} %"))
    return out


def epi_params_to_prompt(block: dict[str, Any] | None) -> list[tuple[str, str]]:
    """The epidemiological parameters pooled over the corpus (`model_spec.epidemic_parameters`)
    as prompt sections: value, interval, unit, studies and how they were pooled. A parameter
    without a value is left out. [] when there is none. PURE."""
    params = (block or {}).get("params") or {}
    out: list[tuple[str, str]] = []
    for name, v in sorted(params.items()):
        if not isinstance(v, dict) or not isinstance(v.get("value"), (int, float)):
            continue
        method = v.get("method") or (v.get("pooling") or {}).get("method")
        # The interval is named for what it is. Only a random-effects pool has a 95% CI of
        # its mean; the mean of the studies has their spread (mean +/- 1.96 SD,
        # seir_model.pool_weighted), and the narrative pass's is the model's.
        ci_name, ci_note = {"random_effects": ("IC95", ""),
                            "weighted_mean": ("dispersion des etudes",
                                                      ", moyenne +/- 1,96 ET, pas un IC95"),
                            "narrative": ("intervalle donne par le modele", ", pas un IC95"),
                            }.get(method, ("intervalle", ""))
        ci = (f" ({ci_name} {_prompt_num(v.get('ci_low'))} a {_prompt_num(v.get('ci_high'))}{ci_note})"
              if v.get("ci_low") is not None and v.get("ci_high") is not None else "")
        het = ((v.get("pooling") or {}).get("heterogeneity") or {}).get("I2")
        out.append((f"parametre {name}",
                    f"- {name} : {_prompt_num(v['value'])}{(' ' + v['unit']) if v.get('unit') else ''}{ci}, "
                    f"{v.get('n_studies') or '?'} etude(s)" + (f", methode {method}" if method else "")
                    + (f", I2={het:.0f} %" if isinstance(het, (int, float)) else "")))
    return out


def analysis_to_prompt(pooled: dict[str, Any] | None, epi_block: dict[str, Any] | None,
                       max_chars: int = ANALYSIS_PROMPT_CHARS) -> str:
    """The analysis (step 5 of the review) as one block of the brief's prompt, or "" when it has
    nothing pooled. The instructions come first and always pass; the estimates follow, cut by
    whole lines, and the ones that do not fit are named on a last line. The numbers are
    computed over EVERY extracted and verified row of the relevant corpus, never a sample: the
    brief cites them, it does not recompute them. PURE."""
    from .digest import fit_prompt_sections              # the same whole-line cut as the digest
    rows = pooled_to_prompt(pooled)
    params = epi_params_to_prompt(epi_block)
    if not rows and not params:
        return ""
    head = [("Analyse", "ANALYSE DE LA REVUE (meta-analyses a effets aleatoires, calculees sur TOUTES les "
                        "observations extraites et verifiees des articles pertinents"
                        + (f", {pooled.get('n_rows_used', 0)} lignes" if pooled else "") + ") :"),
            ("Consigne", "Ces estimations combinees sont les resultats chiffres de la revue : les citer telles "
                         "quelles, avec leur intervalle sous le nom qu'il porte (IC95, ou dispersion des etudes, qui n'est "
                         "pas un IC95), leur nombre d'etudes (k) et leur heterogeneite "
                         "(I2). Au-dela de I2 = 75 %, dire que les etudes divergent et ne pas presenter le chiffre "
                         "comme une valeur commune. Ne jamais presenter une etude seule comme une estimation "
                         "combinee, ni recalculer ces chiffres. Chaque estimation porte sur UNE issue, "
                         "nommee avec elle : citer l'issue avec le chiffre, ne jamais additionner ni "
                         "comparer deux issues, et ne jamais presenter la composition d'un echantillon "
                         "comme une frequence de cas. Une estimation marquee \"issue non enregistree\" "
                         "porte sur des articles lus avant que l'issue soit demandee : la citer en disant "
                         "que l'on ignore ce qu'elle compte.")]
    sections = head + (rows if rows else []) + (
        [("Parametres", "PARAMETRES EPIDEMIOLOGIQUES COMBINES :")] + params if params else [])
    return fit_prompt_sections(sections, max_chars, mandatory=len(head))


def analysis_prompt_block(scenario_id: str, one_health: bool) -> str:
    """The analysis block of the brief, read from the database: the pooled estimates of a One
    Health review's extraction, and the epidemiological parameters pooled for any review that
    has them. "" when there is nothing, or when a read fails: an analysis that cannot be read
    must assert nothing, and the brief is written without it."""
    pooled = None
    if one_health:
        try:
            pooled = pooled_estimates(scenario_id, full=True, lang="fr")
        except Exception as e:                                   # noqa: BLE001
            logger.warning(f"analysis block, pooled {scenario_id}: {e}")
    epi = None
    try:
        with engine.connect() as conn:
            row = conn.execute(text("""
                SELECT variables_json -> 'model_spec' -> 'epidemic_parameters' AS epi
                FROM scenario_settings WHERE scenario_id = :sid
            """), {"sid": scenario_id}).mappings().first()
        epi = row["epi"] if row and isinstance(row["epi"], dict) else None
    except Exception as e:                                       # noqa: BLE001
        logger.warning(f"analysis block, parameters {scenario_id}: {e}")
    return analysis_to_prompt(pooled, epi)
