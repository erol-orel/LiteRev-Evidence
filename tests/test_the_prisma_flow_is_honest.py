"""The PRISMA 2020 flow says what happened, and closes (lot 1 of the reviewer-journey audit).

- The records below the similarity threshold, which no queue shows, are "not yet screened"
  while the queue above it is being screened, and "excluded by an automation tool" (the
  threshold, the method, who set it) once the queue is finished or the threshold was declared
  the screening: the owner's decision of 25 December 2026. Never "awaiting a decision".
- Records without an abstract no one decided are said not screened, never "judged on the title".
- A bulk rule's exclusions are removed before screening, as automation tools when a machine
  decided (language, design, concepts), never inside the records screened.
- Before any full-text decision, no eligibility figure is drawn; "full text not available" is
  a report not retrieved, never an exclusion.
- ClinicalTrials.gov is a register; the out-of-period records are not "not matching the query".
- ONE rule says the screening is complete: PRISMA, /screening-progress and the step.
"""
import itertools
import pathlib
import random

from api import review
from api.bulk_screening import BULK_REASONS

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _flow(**kw):
    base = dict(unique=0, above=0, below=0, no_abstract=0, included=0, excluded=0, by_rule=0,
                rule_above=0, rule_below=0, by_rule_reasons=[], to_screen=0, kept_above=0,
                below_undecided=0, unscored_undecided=0, no_abs_undecided=0, complete=False,
                by_threshold=False)
    base.update(kw)
    return review._title_abstract_flow(**base)


def _random_corpus(rng):
    """A corpus as the route counts it: each record above, below, unscored or without an
    abstract; included, excluded by a reviewer, excluded by a rule, or undecided."""
    recs = []
    for _ in range(rng.randint(1, 80)):
        where = rng.choice(["above", "above_low_rerank", "below", "unscored", "no_abstract"])
        state = rng.choice(["included", "excluded", "rule", "rule_auto", "undecided"])
        recs.append((where, state))
    above = sum(1 for w, _ in recs if w.startswith("above"))
    below = sum(1 for w, _ in recs if w in ("below", "unscored"))
    no_abs = sum(1 for w, _ in recs if w == "no_abstract")
    rule = [r for r in recs if r[1] in ("rule", "rule_auto")]
    to_screen = sum(1 for w, st in recs if w.startswith("above") and st == "undecided")
    by_threshold = rng.random() < 0.3
    complete = review.screening_complete_rule(len(recs), above, to_screen, by_threshold)
    return dict(
        unique=len(recs), above=above, below=below, no_abstract=no_abs,
        included=sum(1 for _, st in recs if st == "included"),
        excluded=sum(1 for _, st in recs if st in ("excluded", "rule", "rule_auto")),
        by_rule=len(rule),
        rule_above=sum(1 for w, _ in rule if w.startswith("above")),
        rule_below=sum(1 for w, _ in rule if w in ("below", "unscored")),
        by_rule_reasons=[{"reason": "Language not determined", "automation": True,
                          "articles": sum(1 for _, st in rule if st == "rule_auto")},
                         {"reason": "No abstract", "automation": False,
                          "articles": sum(1 for _, st in rule if st == "rule")}],
        to_screen=to_screen,
        kept_above=sum(1 for w, st in recs if w == "above" and st == "undecided"),
        below_undecided=sum(1 for w, st in recs if w == "below" and st == "undecided"),
        unscored_undecided=sum(1 for w, st in recs if w == "unscored" and st == "undecided"),
        no_abs_undecided=sum(1 for w, st in recs if w == "no_abstract" and st == "undecided"),
        complete=complete, by_threshold=by_threshold)


def test_the_title_and_abstract_flow_always_closes():
    rng = random.Random(20261225)
    for _ in range(500):
        kw = _random_corpus(rng)
        ta = _flow(**kw)
        assert ta["records_entering"] == ta["removed_by_rule"] + ta["records_screened"], kw
        assert ta["removed_by_rule"] == ta["removed_by_automation_rules"] + ta["removed_by_other_rules"]
        assert ta["records_screened"] == ta["retained"] + ta["excluded"] + ta["not_yet_screened"], kw
        assert ta["records_screened"] == ta["above_threshold"] + ta["below_threshold"] + ta["no_abstract"]
        assert ta["excluded"] == (ta["excluded_by_reviewer"] + ta["excluded_by_automation_tool"]
                                  + ta["excluded_below_rerank"] + ta["no_abstract_not_screened"])
        assert ta["not_yet_screened"] == (ta["awaiting_in_queue"] + ta["below_threshold_not_yet_screened"]
                                          + ta["no_abstract_not_yet_screened"] + ta["not_scored"])
        if not ta["complete"]:
            assert ta["excluded_by_automation_tool"] == 0, "no tool exclusion before the rule says so"
        flow = review.prisma_flow({"title_abstract": ta, "manual_curation": {}, "identification": {},
                                   "semantic_screening": {"threshold": 0.5}})
        for stage in flow["stages"]:
            for lines in (stage["main"], stage["side"]):
                head = lines[0]["n"] if lines else None
                for ln in lines[1:]:
                    if ln["level"] == 0:
                        head = ln["n"]
                    elif head is not None and ln["n"] is not None:
                        assert ln["n"] <= head, (stage["label"], ln)


def test_below_the_threshold_is_not_yet_screened_then_excluded_by_the_tool():
    under_way = _flow(unique=10, above=4, below=6, included=1, excluded=1, to_screen=2,
                      kept_above=2, below_undecided=6)
    assert (under_way["awaiting_in_queue"], under_way["below_threshold_not_yet_screened"],
            under_way["excluded_by_automation_tool"]) == (2, 6, 0)
    done = _flow(unique=10, above=4, below=6, included=3, excluded=1, below_undecided=6, complete=True)
    assert (done["awaiting_in_queue"], done["below_threshold_not_yet_screened"],
            done["excluded_by_automation_tool"], done["basis"]) == (0, 0, 6, "queue_finished")
    # Declared: the records above go on without a decision, those the rerank threshold
    # leaves out are excluded by the tool too.
    declared = _flow(unique=10, above=4, below=6, included=1, excluded=0, to_screen=3, kept_above=2,
                     below_undecided=6, complete=True, by_threshold=True)
    assert (declared["retained"], declared["kept_by_threshold"], declared["excluded_below_rerank"],
            declared["excluded_by_automation_tool"], declared["basis"]) == (3, 2, 1, 6, "threshold")


def test_records_without_an_abstract_no_one_decided_are_said_not_screened():
    ta = _flow(unique=5, above=3, no_abstract=2, included=3, no_abs_undecided=2, complete=True)
    assert ta["no_abstract_not_screened"] == 2
    text = {ln["text"] for st in review.prisma_flow({"title_abstract": ta})["stages"]
            for ln in st["main"] + st["side"]}
    assert "Without an abstract: not screened by a reviewer" in text
    assert not any("judged on the title" in t for t in text)
    for lang in ("en", "fr"):
        assert not any("judged on the title" in v or "jugés sur le titre" in v
                       for v in review._PRISMA_TEXT[lang].values())


def test_one_rule_says_the_screening_is_complete():
    for unique, above, to_screen, by in itertools.product((0, 5), (0, 3), (0, 2), (False, True)):
        expected = unique > 0 and above > 0 and (to_screen == 0 or by)
        assert review.screening_complete_rule(unique, above, to_screen, by) is expected
    # The step reads the same rule (frontend/src/lib/stepStates.ts, `screeningState`): done
    # once every record above the threshold is decided, or the threshold declared.
    ts = (ROOT / "frontend/src/lib/stepStates.ts").read_text(encoding="utf-8")
    assert "screening_complete_rule" in ts and "decided >= candidates" in ts


def test_the_rule_criteria_that_a_machine_decides_are_rule_criteria():
    assert set(review.AUTOMATION_RULE_CRITERIA) <= set(BULK_REASONS)
    assert {"no_abstract", "eligibility_period", "no_fulltext"}.isdisjoint(review.AUTOMATION_RULE_CRITERIA)


def test_before_any_full_text_decision_no_eligibility_figure_exists():
    assert review._eligibility_flow(None, 40) == {"fulltext_stage": False, "eligibility_assessed": False}


def test_full_text_not_available_is_a_report_not_retrieved():
    ft = {"assessed": 9, "included": 3, "excluded": 4, "conflicts_open": 0,
          "excluded_by_reason": [{"reason": "wrong_design", "articles": 2},
                                 {"reason": "no_full_text", "articles": 2}]}
    el = review._eligibility_flow(ft, retained=12)
    assert (el["reports_sought"], el["reports_not_retrieved"], el["fulltext_assessed"],
            el["fulltext_excluded"], el["fulltext_included"], el["fulltext_awaiting"]) == (12, 2, 5, 2, 3, 5)
    assert el["reports_sought"] == el["reports_not_retrieved"] + el["fulltext_assessed"] + el["fulltext_awaiting"]
    assert [r["reason"] for r in el["fulltext_excluded_by_reason"]] == ["wrong_design"]


def test_registers_are_apart_and_the_period_is_named():
    p = {"identification": {"total_records": 30, "by_source": {"pubmed": 20, "clinicaltrials": 10},
                            "records_from_databases": 20, "records_from_registers": 10,
                            "figures_from": "search_run", "removed_not_matching": 4,
                            "period": {"year_min": 2015, "year_max": 2024}}}
    lines = {ln["text"]: ln for ln in review.prisma_flow(p)["stages"][0]["main"]}
    assert lines["Databases"]["n"] == 20 and lines["Registers"]["n"] == 10
    assert lines["ClinicalTrials.gov"]["level"] == 2 and lines["PubMed"]["level"] == 2
    side = [ln["text"] for ln in review.prisma_flow(p, "fr")["stages"][0]["side"]]
    assert "Hors de la période de publication (2015-2024) ou de la stratégie de recherche (outil automatique)" in side
    p["identification"]["period"] = None
    side = [ln["text"] for ln in review.prisma_flow(p)["stages"][0]["side"]]
    assert "Not matching the search strategy (automation tool)" in side
    for lang in ("en", "fr"):
        assert not any("Not matching the query" in v or "Hors de la requête" in v
                       for v in review._PRISMA_TEXT[lang].values())


def test_the_embedding_model_is_read_not_written():
    src = (ROOT / "api/review.py").read_text(encoding="utf-8")
    assert "text-embedding" not in src
