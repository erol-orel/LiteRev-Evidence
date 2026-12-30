"""Every included study is appraised with ONE risk-of-bias tool, and the judgement is a
person's (30 December 2026).

Before this, the only appraisal was one label the model wrote in the reading card
(`bias_risk`): no tool, no domain, no justification, no quote, and nothing a reviewer could
correct (audit extraction_rob-1). The bibliometric `quality_score` meanwhile weighted the
pooled estimates and stood in for a sensitivity analysis (extraction_rob-2,
analysis_synthesis-6). This pins both halves: the tools and the human workflow, and the end
of the bibliometric weight.
"""
import json
import types

import pytest

pytest.importorskip("fastapi")

from api.core import TwoLanguageError
from api.pico_map import PicoUnreadable
from api import core as C
from api import risk_of_bias as RB
from api import rob_tools as RT

SID = "usr-risk-of-bias-test"
IDS = (9931, 9932, 9933, 9934, 9935)
ABSTRACT = ("Randomised controlled trial of a vaccine against Rift Valley fever in 820 adults, "
            "allocated by a computer-generated sequence concealed in opaque envelopes, with "
            "outcome assessors blind to allocation and 4 per cent lost to follow-up. ")


# ── The tools ─────────────────────────────────────────────────────────────────
def test_the_five_tools_are_the_ones_the_review_decided_on():
    assert RT.tool_keys() == ("rob2", "robins_i", "robins_e", "newcastle_ottawa", "jbi_prevalence")
    for key in RT.tool_keys():
        t = RT.tool(key)
        assert t["domains"] and all(d["questions"] for d in t["domains"])
        for lang in ("en", "fr"):
            view = RT.tool_view(key, lang)
            assert view["name"] and view["source"]
            assert all(d["label"] and all(q["label"] for q in d["questions"]) for d in view["domains"])
        assert chr(0x2014) not in json.dumps(t, ensure_ascii=False)


def test_one_tool_per_study_chosen_from_the_design_and_the_question():
    """Never all the tools on one study: the design and what the review asks of it pick one."""
    assert RT.choose_tool("Randomized controlled trial")["tool"] == "rob2"
    assert RT.choose_tool("Randomized controlled trial", "exposure")["tool"] == "rob2"
    # The same cohort: ROBINS-I when the review asks about an intervention, ROBINS-E about an
    # exposure. ROBINS-E is the One Health case, and the two are not the same tool.
    assert RT.choose_tool("Cohort study", "intervention")["tool"] == "robins_i"
    assert RT.choose_tool("Cohort study", "exposure")["tool"] == "robins_e"
    assert RT.choose_tool("Cohort study", "exposure", prefer_nos=True)["tool"] == "newcastle_ottawa"
    assert RT.choose_tool("Cross-sectional study", "prevalence")["tool"] == "jbi_prevalence"
    # A design no tool of this app covers says so, and names the tool that would do it.
    none = RT.choose_tool("Systematic review")
    assert none["tool"] is None and "AMSTAR" in none["why_en"] and none["why_fr"]


def test_the_overall_judgement_is_the_tool_algorithm_never_the_model():
    low = dict.fromkeys(RT.domain_keys("rob2"), "low")
    assert RT.overall_judgement("rob2", low)["overall"] == "low"
    assert RT.overall_judgement("rob2", low | {"deviations": "some_concerns"})["overall"] == "some_concerns"
    assert RT.overall_judgement("rob2", low | {"measurement": "high"})["overall"] == "high"
    # RoB 2: concerns in several domains make the study high risk, by the algorithm.
    many = low | dict.fromkeys(("randomisation", "deviations", "missing_data"), "some_concerns")
    assert RT.overall_judgement("rob2", many)["overall"] == "high"
    robins = dict.fromkeys(RT.domain_keys("robins_e"), "low")
    assert RT.overall_judgement("robins_e", robins | {"selection": "serious"})["overall"] == "serious"
    assert RT.overall_judgement("robins_e", robins | {"selection": "ni"})["overall"] == "ni"
    # An unfinished appraisal says which domains are missing and never a judgement over them.
    part = RT.overall_judgement("rob2", {"randomisation": "low"})
    assert part["complete"] is False and part["missing"] and part["overall"] is None
    # Unless one domain already settles it: a high-risk domain carries the study.
    settled = RT.overall_judgement("rob2", {"randomisation": "high"})
    assert settled["overall"] == "high" and settled["complete"] is False


def test_newcastle_ottawa_stars_never_become_a_risk_of_bias_judgement():
    answers = {d: {q: {"answer": "star"} for _d, q in RT.question_keys("newcastle_ottawa") if _d == d}
               for d in RT.domain_keys("newcastle_ottawa")}
    out = RT.overall_judgement("newcastle_ottawa", dict.fromkeys(RT.domain_keys("newcastle_ottawa"), "star"),
                               answers)
    assert out["overall"] is None and out["stars"] == out["max_stars"] == 9
    assert "star" in out["rule_en"].lower() and out["rule_fr"]
    # The JBI checklist is likewise the reviewer's decision, not an arithmetic one.
    jbi = RT.overall_judgement("jbi_prevalence", dict.fromkeys(RT.domain_keys("jbi_prevalence"), "y"))
    assert jbi["overall"] is None and jbi["rule_en"]


# ── What the model may answer ─────────────────────────────────────────────────
def test_the_prompt_asks_a_quote_per_answer_and_forbids_guessing():
    p = RB.rob_prompt("rob2")
    assert "copied exactly" in p and "Silence is not reassurance" in p
    assert chr(0x2014) not in p and "em dash" in p
    for _d, q in RT.question_keys("rob2"):
        assert f'"{q}"' in p
    assert RB.rob_prompt("not a tool") == ""


def test_an_answer_keeps_its_quote_only_when_the_article_really_says_it():
    source = ("Allocation was concealed in opaque sequentially numbered envelopes. "
              "Outcome assessors were blind to allocation.")
    raw = {"domains": {"randomisation": {"questions": {
        "allocation_sequence": {"answer": "y", "justification": "a computer-generated sequence",
                                "quote": "Allocation was concealed in opaque sequentially numbered envelopes."},
        "allocation_concealed": {"answer": "py", "justification": "stated",
                                 "quote": "The trial was perfect in every way."},
        "baseline_balance": {"answer": "maybe", "justification": "", "quote": ""}}, "judgement": "low",
        "justification": "randomisation reported in full"}}}
    out = RB.parse_rob(raw, "rob2", source)
    kept = out["answers"]["randomisation"]
    assert kept["allocation_sequence"]["quote_verified"] is True
    assert kept["allocation_concealed"]["quote_verified"] is False      # not in the article
    assert "baseline_balance" not in kept                               # not an answer of the tool
    assert kept["allocation_sequence"]["by"] == "model"
    assert out["domains"]["randomisation"] == {"judgement": "low",
                                               "justification": "randomisation reported in full",
                                               "by": "model", "validated": False}
    with pytest.raises(PicoUnreadable):
        RB.parse_rob({"domains": {"randomisation": {"questions": {
            "allocation_sequence": {"answer": "oui"}}}}}, "rob2", source)


# ── The reviewer's judgement, which is the one that counts ────────────────────
def test_a_reviewer_changes_an_answer_and_the_overall_follows_the_algorithm():
    row = {"answers": {"randomisation": {"allocation_sequence": {
               "answer": "y", "quote": "q", "quote_verified": True, "by": "model"}}},
           "domains": {k: {"judgement": "low", "by": "model", "validated": False}
                       for k in RT.domain_keys("rob2")}}
    out = RB.apply_review(row, "rob2",
                          {"answers": {"randomisation": {"allocation_sequence": {
                               "answer": "n", "justification": "no sequence given"}}},
                           "domains": {"randomisation": {"judgement": "high",
                                                         "justification": "no concealment"}}}, "dr@x")
    kept = out["answers"]["randomisation"]["allocation_sequence"]
    assert kept["answer"] == "n" and kept["by"] == "dr@x" and kept["was"] == "y"
    # The quote is kept, but it was checked against the model's reading: not carried as checked
    # under a justification a person rewrote.
    assert kept["quote"] == "q" and kept["quote_verified"] is True
    assert out["domains"]["randomisation"]["validated"] is True
    assert out["domains"]["randomisation"]["was"] == "low"
    assert out["overall"] == "high" and out["status"] == "validated" and out["reviewed_by"] == "dr@x"


def test_an_override_needs_its_reason_and_never_replaces_the_computed_one():
    row = {"answers": {}, "domains": {k: {"judgement": "low"} for k in RT.domain_keys("rob2")}}
    with pytest.raises(TwoLanguageError):
        RB.apply_review(row, "rob2", {"override": "high"}, "dr@x")
    out = RB.apply_review(row, "rob2", {"override": "high", "override_reason": "the trial was stopped early"},
                          "dr@x")
    assert out["overall"] == "low" and out["override"] == "high"
    view = RB.assessment_view({"document_id": 1, "tool": "rob2", "answers": out["answers"],
                               "domains": out["domains"], "override": out["override"],
                               "override_reason": out["override_reason"], "status": "validated"})
    assert view["overall"] == "high" and view["overall_is_override"] is True
    assert view["computed"]["overall"] == "low" and view["computed"]["rule"]
    # A judgement outside the tool's own scale is not a judgement.
    for bad in ({"domains": {"randomisation": {"judgement": "serious"}}},
                {"domains": {"nope": {"judgement": "low"}}},
                {"answers": {"randomisation": {"allocation_sequence": {"answer": "star"}}}},
                {"override": "excellent", "override_reason": "why"}):
        with pytest.raises(TwoLanguageError):
            RB.apply_review(row, "rob2", bad, "dr@x")


# ── The database: one review, five articles ───────────────────────────────────
@pytest.fixture()
def seeded(db_conn, engine):
    def _clean(cur):
        cur.execute("DELETE FROM risk_of_bias WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
    designs = {9931: "Randomized controlled trial", 9932: "Cohort study", 9933: "Cohort study",
               9934: "Randomized controlled trial", 9935: "Systematic review"}
    with db_conn.cursor() as cur:
        _clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Risk of bias', 'rift valley fever', 'boolean', '{}')", (SID,))
        for i, design in designs.items():
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, is_duplicate, "
                        "project_context, pico_json) VALUES (%s, %s, %s, 2023, 'pubmed', false, 'literev', "
                        "CAST(%s AS jsonb))",
                        (i, f"Trial {i}", ABSTRACT, json.dumps({"P": "adults", "study_design": design})))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score, "
                    "screening_status) VALUES (%s, 9931, 0.9, NULL), (%s, 9932, 0.9, 'included'), "
                    "(%s, 9933, 0.9, 'excluded'), (%s, 9934, 0.1, NULL), (%s, 9935, 0.9, NULL)",
                    (SID,) * 5)
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45", (SID,))
    yield db_conn
    with db_conn.cursor() as cur:
        _clean(cur)


def _client(content: str):
    calls: list[dict] = []

    def create(**kw):
        calls.append(kw)
        msg = types.SimpleNamespace(content=content)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))), calls


def _answer(tool_key: str, judgement: str, answer: str = "y") -> str:
    return json.dumps({"domains": {d: {
        "questions": {q: {"answer": answer, "justification": "as reported",
                          "quote": "outcome assessors blind to allocation"}
                      for _d, q in RT.question_keys(tool_key) if _d == d},
        "judgement": judgement, "justification": "as reported"} for d in RT.domain_keys(tool_key)}})


def _calls_allowed(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(C, "_OPENAI_QUOTA_COOLDOWN_UNTIL", [0.0])
    monkeypatch.setattr(C, "_OPENAI_COOLDOWN_REASON", [(0.0, None)])
    monkeypatch.setattr(C, "_OPENAI_ROLE_PAUSE", {})


def test_the_pass_reads_every_included_study_and_nothing_else(seeded, monkeypatch):
    """The whole included subset, as CLAUDE.md asks: never a sample, never a top 20. An
    excluded paper, one under the threshold and one no tool covers are left alone."""
    counts = RB.rob_counts(SID)
    assert counts["n_studies"] == 3 and counts["n_with_tool"] == 2 and counts["n_no_tool"] == 1
    assert counts["by_tool"] == {"rob2": 1, "robins_e": 1} and counts["n_pending"] == 2

    _calls_allowed(monkeypatch)
    client, calls = _client(_answer("rob2", "low"))
    monkeypatch.setattr(RB, "_rob_client", lambda: client)
    out = RB._pass(SID, 0, None) if RB._claim_rob(SID) else None
    assert out["total"] == 2 and out["done"] == 2 and len(calls) == 2
    row = RB.load_assessment(SID, 9931)
    assert row["tool"] == "rob2" and row["status"] == "proposed" and row["proposed_by"] == "model"
    assert row["overall"] == "low"
    assert row["answers"]["randomisation"]["allocation_sequence"]["quote_verified"] is True
    assert RB.load_assessment(SID, 9933) is None and RB.load_assessment(SID, 9934) is None
    # Read once: a second pass reads nothing more.
    assert RB._claim_rob(SID) and RB._pass(SID, 0, None)["total"] == 0 and len(calls) == 2


def test_a_pass_never_writes_over_what_a_person_judged(seeded, monkeypatch):
    RB.save_review(SID, 9931, "rob2", {"domains": {k: {"judgement": "high"} for k in RT.domain_keys("rob2")}},
                   "dr@x")
    _calls_allowed(monkeypatch)
    client, calls = _client(_answer("rob2", "low"))
    monkeypatch.setattr(RB, "_rob_client", lambda: client)
    assert RB._claim_rob(SID) and RB._pass(SID, 0, None)["total"] == 1     # only the other study
    row = RB.load_assessment(SID, 9931)
    assert row["status"] == "validated" and row["overall"] == "high" and row["reviewed_by"] == "dr@x"
    assert RB.rob_counts(SID)["n_validated"] == 1
    # A reviewer who wants it read again says so for that study, and only then.
    RB.reset_assessment(SID, 9931)
    assert RB.load_assessment(SID, 9931) is None and RB.rob_counts(SID)["n_pending"] == 1


def test_an_unusable_answer_charges_an_attempt_and_an_outage_none(seeded, monkeypatch):
    _calls_allowed(monkeypatch)
    client, _calls = _client("not json at all")
    monkeypatch.setattr(RB, "_rob_client", lambda: client)
    assert RB._claim_rob(SID) and RB._pass(SID, 0, None)["failed"] == 2
    row = RB.load_assessment(SID, 9931)
    assert row["attempts"] == 1 and row["status"] == "unread"

    class APITimeoutError(Exception):
        pass

    def create(**kw):
        raise APITimeoutError("timed out")
    monkeypatch.setattr(RB, "_rob_client", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))))
    assert RB._claim_rob(SID) and RB._pass(SID, 0, None)
    assert RB.load_assessment(SID, 9931)["attempts"] == 1


def test_the_table_and_the_export_say_who_judged_what(seeded, monkeypatch):
    _calls_allowed(monkeypatch)
    client, _calls = _client(_answer("rob2", "some_concerns"))
    monkeypatch.setattr(RB, "_rob_client", lambda: client)
    assert RB._claim_rob(SID) and RB._pass(SID, 0, None)
    view = RB.rob_view(SID, "fr")
    assert len(view["studies"]) == 3
    no_tool = next(s for s in view["studies"] if s["article_id"] == 9935)
    assert no_tool["tool"] is None and no_tool["status"] == "no_tool" and no_tool["why"]
    judged = next(s for s in view["studies"] if s["article_id"] == 9931)
    assert judged["assessment"]["status"] == "proposed" and judged["assessment"]["computed"]["rule"]
    csv = RB.rob_csv(view)
    assert "tool algorithm" in csv and "allocation_sequence" in csv and "9935" in csv
    assert csv.count("\n") > len(view["studies"])              # one line per domain and question
    summary = RB.rob_summary(SID)
    assert summary["n_proposed"] == 2 and summary["n_validated"] == 0 and summary["article_judgement"] == {}
    RB.save_review(SID, 9931, "rob2", {"domains": {k: {"judgement": "high"} for k in RT.domain_keys("rob2")}},
                   "dr@x")
    assert RB.rob_summary(SID)["article_judgement"] == {9931: "high"}


# ── The request, carried to its end ───────────────────────────────────────────
def test_a_request_is_kept_while_studies_are_left_and_cleared_when_none_is(seeded, monkeypatch):
    from llm_usage import COST_CEILING_MARKER
    RB._record_rob_request(SID)
    RB._settle_rob_request(SID, {"done": 0, "paused": f"{COST_CEILING_MARKER} (test)", "error": None})
    rec = RB._load_rob_request(SID)
    assert rec["stop"] == "ceiling" and rec["remaining"] == 2 and rec["resume_at"] and not rec["gave_up"]
    assert RB.rob_view(SID)["request"]["stop"] == "ceiling"

    started: list[str] = []
    monkeypatch.setattr(RB, "start_rob_pass", lambda sid, **k: started.append(sid) or {"status": "started"})
    rec["resume_at"] = None
    RB._store_rob_request(SID, rec)
    _calls_allowed(monkeypatch)
    assert RB.resume_requested_rob_passes(force=True)["started"] == 1 and started == [SID]

    for aid in (9931, 9932):
        RB.save_review(SID, aid, "rob2", {"domains": {k: {"judgement": "low"}
                                                      for k in RT.domain_keys("rob2")}}, "dr@x")
    RB._settle_rob_request(SID, {"done": 2, "paused": None, "error": None})
    assert RB._load_rob_request(SID) is None


def test_the_worker_carries_the_request_and_the_settings_choose_the_tool(seeded):
    import inspect
    from api import pooling, schema_boot
    assert "resume_requested_rob_passes()" in inspect.getsource(schema_boot)
    assert "rob_question_kind" in inspect.getsource(pooling)
    assert RB.rob_settings(SID) == {"question_kind": "exposure", "prefer_nos": False}
    pooling.clean_analysis_settings({"rob_question_kind": "intervention", "rob_prefer_nos": True})
    with pytest.raises(TwoLanguageError):
        pooling.clean_analysis_settings({"rob_question_kind": "whatever"})


# ── The end of the bibliometric weight ────────────────────────────────────────
def test_the_bibliometric_score_no_longer_weighs_an_estimate():
    """`quality_score` (design, sample size, citations, recency, open access) says how a paper
    is published, not how the study was conducted: it moved pooled estimates and stood in for
    a sensitivity analysis (audit extraction_rob-2, analysis_synthesis-6)."""
    import inspect

    import seir_model
    from api import variables
    source = inspect.getsource(variables)
    assert "quality_by_id" not in source
    assert 'a["id"]: a.get("quality_score")' not in source       # no weight dict built from it
    assert "rob_judgements(scenario_id)" in source
    seir = inspect.getsource(seir_model)
    assert "quality_weighted_mean" not in seir and "_quality_multipliers" not in seir
    assert "HIGH_RISK_JUDGEMENTS" in seir
    # The sensitivity analysis is the human judgement, and only a validated one.
    obs = [{"article_id": 1, "value": 1.8, "ci_low": 1.6, "ci_high": 2.0, "interval": "ci"},
           {"article_id": 2, "value": 2.4, "ci_low": 2.0, "ci_high": 2.9, "interval": "ci"},
           {"article_id": 3, "value": 3.4, "ci_low": 2.6, "ci_high": 4.4, "interval": "ci"}]
    block = {"applicable": True, "r0": {"observations": obs}}
    r0 = seir_model.normalize_extracted_parameters(block, {1, 2, 3}, {1: 1.0, 2: 1.0, 3: 1.0},
                                                   rob_by_id={1: "low", 2: "low", 3: "high"})["params"]["r0"]
    assert r0["pooling"]["weights"] == "inverse_variance_random_effects"
    assert r0["pooling"]["risk_of_bias"]["dropped"] == [3]
