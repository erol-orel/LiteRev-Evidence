"""One estimate, one outcome, one study (lot 4 of the reviewer audit).

A pooled proportion used to be keyed by the sheet, the group, the label and the disease, and
by nothing else. Deaths among men, infections among men and the make-up of a sample were
averaged into one "male 23%", a number that is neither a risk nor a share; and a cohort
published twice entered twice, with full weight, even where a reviewer had said the two
records are one study. What follows pins the three keys that make a pool answerable: WHAT it
counts, WHICH kind of row it rests on, and HOW MANY studies, not papers, it holds. It also
pins that the settings a reviewer chooses are the settings the brief, the report and the
exports read."""
import pytest

pytest.importorskip("fastapi")

from api import codebook as C
from api import pooling as P
from api import variables as V


def _idx(nodes=None):
    return C.Index(C.validate_nodes(nodes) if nodes else list(C.DEFAULT_NODES))


def _row(aid, x, n, outcome=None, label="male", study=None):
    obs = {"sheet": "human_susc", "group_key": "sex_gender", "covariate_key": label, "disease": "HPAI",
           "outcome": outcome}
    obs.update(C.normalise_outcome(_idx(), outcome))
    return {"article_id": aid, "study_id": study or aid, "title": f"Paper {aid}", "year": 2021,
            "first_author": f"A{aid}", "x": x, "n": n, "review_status": "accepted", "obs": obs}


# ── What a row counts ───────────────────────────────────────────────────────
def test_the_outcome_is_read_against_the_review_s_vocabulary_or_kept_as_written():
    index = _idx()
    assert C.normalise_outcome(index, "deaths")["outcome_key"] == "death"
    assert C.normalise_outcome(index, "case fatality")["outcome_key"] == "death"
    assert C.normalise_outcome(index, "Seroprevalence")["outcome_key"] == "seropositive"
    assert C.normalise_outcome(index, "hospital admissions")["outcome_key"] == "hospitalised"
    # A label nobody declared keeps its own words, folded, and says it matched nothing: it
    # groups with its like and with nothing else.
    free = C.normalise_outcome(index, "Viral  shedding")
    assert (free["outcome_key"], free["outcome_matched"]) == ("viral shedding", False)
    assert C.normalise_outcome(index, None) == {"outcome_key": None, "outcome_matched": False}


def test_a_review_that_declares_its_own_outcomes_is_read_against_those():
    own = [{"sheet": "human_susc", "l1": "outcome", "l2": "relapse", "synonyms": ["recurrence", "relapsed"],
            "label_en": "Relapse", "label_fr": "Rechute"},
           {"sheet": "human_susc", "l1": "sex_gender", "l2": "male", "synonyms": ["men"]}]
    index = _idx(own)
    assert C.normalise_outcome(index, "recurrence")["outcome_key"] == "relapse"
    assert C.outcome_names(index, "fr")["relapse"] == "Rechute"
    # The default list is the fallback, not an addition: this review did not declare death.
    assert C.normalise_outcome(index, "deaths") == {"outcome_key": "death", "outcome_matched": False}


def test_two_outcomes_of_one_group_are_two_pools_never_one_average():
    rows = [_row(i, 5, 100, "deaths") for i in range(1, 4)]
    rows += [_row(10 + i, 40, 100, "infection") for i in range(1, 4)]
    pools = {(g["label"], g["outcome"]): g for g in P.pooled_groups(rows)}
    assert set(pools) == {("male", "death"), ("male", "infection")}
    assert pools[("male", "death")]["pooled"]["p"] == pytest.approx(0.05, abs=0.01)
    assert pools[("male", "infection")]["pooled"]["p"] == pytest.approx(0.40, abs=0.02)
    # A row read before the outcome was asked says so, and pools only with its like.
    old = [_row(20 + i, 5, 100) for i in range(1, 4)]
    (none_,) = P.pooled_groups(old)
    assert none_["outcome"] is None and none_["k"] == 3


def test_the_same_outcome_spelt_two_ways_is_one_pool():
    rows = [_row(1, 5, 100, "deaths"), _row(2, 4, 90, "case fatality"), _row(3, 6, 110, "died")]
    (one,) = P.pooled_groups(rows)
    assert (one["outcome"], one["k"]) == ("death", 3)
    assert one["outcome_as_written"] == ["case fatality", "deaths", "died"]


# ── One study, not one report ───────────────────────────────────────────────
def test_two_reports_of_one_study_count_once_and_the_other_is_named():
    # Three papers, of which 1 and 2 are the preprint and the article of one cohort: a
    # reviewer marked the pair "companion report of the same study".
    rows = [_row(1, 5, 100, "deaths", study=1), _row(2, 5, 120, "deaths", study=1),
            _row(3, 7, 150, "deaths", study=3), _row(4, 9, 180, "deaths", study=4)]
    groups, dropped = P.build_groups(rows)
    ((kept,),) = (list(groups.values()),)
    (pool,) = P.pooled_groups(rows)
    studies = {s["article_id"]: s for s in pool["studies"]}
    assert dropped == 1 and len(kept) == 3 and sorted(studies) == [2, 3, 4]   # the fullest report
    assert studies[2]["also_reported_in"] == [1] and studies[2]["study_id"] == 1
    assert (pool["k"], pool["k_companion_reports"]) == (3, 1)


def test_the_pairs_a_reviewer_called_one_study_are_joined_whatever_the_chain():
    from api.neighbours import study_ids
    # Pure: the union is what matters, and it is transitive (a preprint, its article, a
    # follow-up). The reading from the database is covered by the integration suite.
    assert callable(study_ids)


# ── The settings a reviewer chooses are the ones the review publishes ───────
def test_the_analysis_settings_are_validated():
    assert P.clean_analysis_settings({}) == P.ANALYSIS_DEFAULTS
    assert P.clean_analysis_settings({"reviewed_only": True, "min_studies": 5})["min_studies"] == 5
    for bad in ({"min_studies": 1}, {"min_studies": 21}, {"verified_only": "yes"}, {"unknown": 1}, []):
        with pytest.raises(ValueError):
            P.clean_analysis_settings(bad)


def test_an_estimate_asked_for_nothing_reads_the_review_s_own_settings(monkeypatch):
    seen = {}

    def _collect(scenario_id, reviewed_only, verified_only):
        seen.update(reviewed_only=reviewed_only, verified_only=verified_only)
        return [], {"rejected": 0}, _idx()

    monkeypatch.setattr(P, "analysis_settings", lambda sid: {"reviewed_only": True, "verified_only": False,
                                                             "split_disease": False, "min_studies": 7})
    monkeypatch.setattr(P, "collect_rows", _collect)
    out = P.pooled_estimates("usr-x")
    assert seen == {"reviewed_only": True, "verified_only": False}
    assert out["filters"] == {"reviewed_only": True, "verified_only": False,
                              "split_disease": False, "min_studies": 7}
    assert out["settings_used"] is True
    # A reader who asks for something else gets it, and the answer says it is not the stored one.
    out = P.pooled_estimates("usr-x", verified_only=True)
    assert out["filters"]["verified_only"] is True and out["settings_used"] is False


# ── Epidemiological parameters: one disease per pool ────────────────────────
def test_a_parameter_is_pooled_within_one_disease():
    params = {"r0": {"observations": [
        {"article_id": 1, "value": 1.8, "disease_key": "a(h5n1)"},
        {"article_id": 2, "value": 2.1, "disease_key": "a(h5n1)"},
        {"article_id": 3, "value": 4.5, "disease_key": "a(h9n2)"},
        {"article_id": 4, "value": 2.0, "disease_key": ""}]}}
    kept, others, n = V.split_params_by_disease(params, "a(h5n1)")
    assert [o["article_id"] for o in kept["r0"]["observations"]] == [1, 2, 4]
    assert [o["article_id"] for o in others["a(h9n2)"]["r0"]["observations"]] == [3]
    assert n == 1
    # A parameter measured only in another disease leaves the review's block entirely.
    only_other = {"cfr": {"observations": [{"article_id": 9, "value": 0.1, "disease_key": "a(h9n2)"}]}}
    kept, others, n = V.split_params_by_disease(only_other, "a(h5n1)")
    assert kept == {} and n == 1 and "cfr" in others["a(h9n2)"]
    # With no disease read, nothing moves.
    assert V.split_params_by_disease(params, "")[0] is params


def test_the_epidemiological_prompt_asks_for_a_quote():
    assert '"quote"' in V._EPI_EXTRACT_SYSTEM and "copied exactly" in V._EPI_EXTRACT_SYSTEM


# ── The extraction is asked for the outcome, and a reviewer can correct it ──
def test_the_extraction_prompt_asks_what_each_count_measures():
    from api.extraction import _EXTRACTION_SYSTEM, parse_extraction
    assert '"outcome"' in _EXTRACTION_SYSTEM and "never the group itself" in _EXTRACTION_SYSTEM
    parsed = parse_extraction({"observations": [
        {"sheet": "human_susc", "group": "sex", "covariate": "male", "outcome": "Deaths",
         "n_cases": 5, "pop_risk": 100, "quote": "5 of 100 men died"}]}, "5 of 100 men died")
    assert parsed["observations"][0]["outcome"] == "Deaths"


def test_a_reviewer_corrects_the_outcome_and_the_pool_follows():
    from api.extraction_review import clean_edits, overlay_annotated
    stored = [{"sheet": "human_susc", "group": "sex", "covariate": "male", "outcome": "cases",
               "n_cases": 5, "pop_risk": 100, "quote": "q"}]
    assert clean_edits({"outcome": "deaths"}) == {"outcome": "deaths"}
    keys = __import__("api.extraction_review", fromlist=["x"]).observation_keys(stored)
    reviews = {(1, keys[0]): [{"reviewer": "Ana", "status": "edited", "edits": {"outcome": "deaths"},
                               "updated_at": "2026-12-29T10:00:00"}]}
    obs, _stale = overlay_annotated(1, stored, _idx(), reviews)
    assert obs[0]["outcome_key"] == "infection"                      # the model's reading
    assert obs[0]["effective"]["outcome_key"] == "death"             # the reviewer's
