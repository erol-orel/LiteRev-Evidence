"""The evidence brief is written last, over the review's analysis.

The steps of a review now run: 4 the extraction (reading cards, codebook, observations), 5
the analysis (what the studies say together: the pooled proportions and odds ratios of the
observations, the pooled epidemiological parameters), 6 the brief. The brief was written
before and without the analysis, so its figures were the model's reading of a handful of
abstracts while the review held pooled estimates over every verified observation. Now its
prompt carries the analysis, with the instruction to cite it as it is.

What these tests pin:

  1. the analysis block is pure, empty without anything pooled, and never offers a lone
     study as a pooled estimate;
  2. its instructions always pass, whatever the cut, and what does not fit is named;
  3. a brief written over an analysis is confirmed while the analysis holds, rewritten when
     it moves, and the page's reader still judges it fresh on the corpus alone.
"""
import hashlib
import json

import pytest

from api.pooling import analysis_to_prompt, epi_params_to_prompt, pooled_to_prompt

pytest.importorskip("fastapi")


def _group(label, p, k, i2, pooled=True, **extra):
    return {"label": label, "label_display": label.title(), "k": k, "n_total": 40 * k,
            "pooled": {"p": p, "ci_low": p * 0.7, "ci_high": p * 1.3} if pooled else None,
            "heterogeneity": {"I2": i2}, **extra}


POOLED = {
    "n_rows_used": 812,
    "pooled": [_group("seroprevalence", 0.12, 7, 82.0), _group("lone study", 0.5, 1, 0.0, pooled=False)],
    "comparisons": [{"a": "cullers", "b": "others", "group": "occupation", "k": 4,
                     "pooled": {"or": 2.4, "ci_low": 1.3, "ci_high": 4.4}, "heterogeneity": {"I2": 35.0}},
                    {"a": "x", "b": "y", "group": "g", "k": 1, "pooled": None}],
}
EPI = {"params": {"R0": {"value": 1.8, "ci_low": 1.4, "ci_high": 2.3, "n_studies": 5, "method": "random_effects"},
                  "incubation_days": {"value": 6.2, "unit": "days", "n_studies": 3},
                  "serial_interval": {"value": None, "n_studies": 0}}}


def test_nothing_pooled_is_no_analysis():
    assert analysis_to_prompt(None, None) == ""
    assert analysis_to_prompt({"pooled": [_group("lone", 0.5, 1, 0, pooled=False)], "comparisons": []},
                              {"params": {"R0": {"value": None}}}) == ""
    assert pooled_to_prompt(None) == [] and epi_params_to_prompt(None) == []


def test_the_analysis_cites_every_pooled_figure_with_its_interval_k_and_heterogeneity():
    block = analysis_to_prompt(POOLED, EPI)
    assert "812 lignes" in block, "it says how many observations it pooled: all of them"
    # Every estimate names its outcome, and one that has none says so: it is never read as a rate
    # of something (lot 4, audit analysis-1).
    assert ("Seroprevalence ; issue non enregistree : 12.0 % (IC95 8.4 % a 15.6 %), k=7 etudes, "
            "n=280, I2=82 %") in block
    assert "issue non enregistree" in block and "UNE issue" in block
    assert "Rapport de cotes cullers contre others (occupation) ; issue non enregistree : 2.40 (IC95 1.30 a 4.40), k=4" in block
    assert "R0 : 1.8 (IC95 1.4 a 2.3), 5 etude(s), methode random_effects" in block
    assert "incubation_days : 6.2 days, 3 etude(s)" in block
    # A lone study is not a pooled estimate, and a parameter without a value is not one.
    assert "Lone" not in block and "lone study" not in block and "serial_interval" not in block
    assert "x contre y" not in block
    # The instructions: cite as is, say when the studies diverge, never recompute.
    assert "IC95" in block and "I2 = 75 %" in block and "ne pas presenter le chiffre" in block
    assert "recalculer" in block
    assert chr(0x2014) not in block, "no em dash in a prompt that writes text"


def test_an_interval_is_named_for_what_it_is_and_only_a_random_effects_pool_is_a_95_ci():
    # The quality-weighted mean's interval is the spread of the studies (mean +/- 1.96 SD), not a
    # CI of the mean; the narrative pass's is the model's. Neither is offered as an IC95.
    params = {"R0": {"value": 2.5, "ci_low": 0.54, "ci_high": 4.46, "n_studies": 2,
                     "method": "quality_weighted_mean"},
              "cfr": {"value": 0.3, "ci_low": 0.2, "ci_high": 0.4, "n_studies": 4, "method": "narrative"},
              "incubation_days": {"value": 4.0, "ci_low": 3.0, "ci_high": 5.0, "n_studies": 5,
                                  "pooling": {"method": "random_effects"}}}
    lines = dict(epi_params_to_prompt({"params": params}))
    assert "(dispersion des etudes 0.54 a 4.46, moyenne +/- 1,96 ET, pas un IC95)" in lines["parametre R0"]
    assert "(intervalle donne par le modele 0.2 a 0.4, pas un IC95)" in lines["parametre cfr"]
    assert "(IC95 3 a 5)" in lines["parametre incubation_days"]
    assert "IC95 0.54" not in lines["parametre R0"]
    block = analysis_to_prompt(None, {"params": params})
    assert "intervalle sous le nom qu'il porte" in block and "intervalle a 95 %" not in block
    assert chr(0x2014) not in block


def test_the_instructions_pass_whatever_the_cut_and_what_is_left_out_is_named():
    many = {"n_rows_used": 9000, "comparisons": [],
            "pooled": [_group(f"label number {i}", 0.1, 5, 10.0) for i in range(200)]}
    block = analysis_to_prompt(many, None, max_chars=1500)
    assert len(block) <= 1500
    assert block.startswith("ANALYSE DE LA REVUE") and "recalculer" in block
    assert "more" in block.splitlines()[-1], "the estimates cut are named on a last line"
    for line in block.splitlines()[2:-1]:
        assert line.startswith("- Proportion"), "cut by whole lines, never mid-line"


# ── The brief's cache, over the analysis ─────────────────────────────────────

SID = "usr-brief-analysis"
ANALYSIS = "ANALYSE DE LA REVUE (...) :\n- Proportion Seroprevalence : 12.0 %"
FP_OF = hashlib.sha256(ANALYSIS.encode("utf-8")).hexdigest()[:16]


@pytest.fixture()
def scenario(db_conn, engine):
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, pinned) "
                    "VALUES (%s, 'Brief over analysis', 'avian influenza', 'boolean', '{}', TRUE)", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45)", (SID,))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


def _report(cur, **stamp):
    import main
    fp = main._evidence_fingerprint([9901, 9902], 0.45, "fr", main.BRIEF_CONTEXT_VERSION)
    body = {"executive_summary": "Cullers are the most exposed.", "claims": [], "lang": "fr",
            "_corpus_fingerprint": fp, "_meta": {"generated_at": "2026-12-01T10:00:00+00:00"}, **stamp}
    cur.execute("UPDATE scenario_settings SET evidence_brief_llm_json = %s::jsonb, brief_generated_at = NOW() "
                "WHERE scenario_id = %s", (json.dumps(body), SID))


@pytest.fixture()
def wired(scenario, monkeypatch):
    """Two relevant papers, an analysis, and a model that must not be called unless asked."""
    import llm_usage

    from api import pooling
    from conftest import patch_app
    calls = []

    def _model(*a, **kw):                                    # noqa: ANN002, ANN003
        calls.append(1)
        raise RuntimeError("the model was called")

    monkeypatch.setattr(llm_usage, "MeteredOpenAI", _model)
    patch_app(monkeypatch, "_get_above_threshold_articles", lambda sid, thr, **kw: [{"id": 9901}, {"id": 9902}])
    monkeypatch.setattr(pooling, "analysis_prompt_block", lambda sid, one_health: ANALYSIS)
    return calls


def test_a_brief_written_over_the_same_analysis_is_confirmed_and_reads_fresh(wired, scenario):
    import main
    with scenario.cursor() as cur:
        _report(cur, _analysis_fingerprint=FP_OF)
    out = main._generate_evidence_brief_llm(SID, lang="fr")
    assert wired == [], "nothing moved, so nothing is paid"
    assert out["_meta"]["generated_at"] == "2026-12-01T10:00:00+00:00"
    # The page's reader judges it on the corpus alone, as before: an analysis print folded into
    # the corpus's would have made every brief written over an analysis read stale for good.
    assert main.get_llm_evidence_brief(SID, lang="fr")["stale"] is False


def test_a_brief_written_before_the_analysis_is_written_again_over_it(wired, scenario):
    import main
    with scenario.cursor() as cur:
        _report(cur)                                         # no analysis print: written before
    try:
        main._generate_evidence_brief_llm(SID, lang="fr")
    except RuntimeError:
        pass
    assert wired, "the analysis moved under the brief: it is written again, over it"


def test_a_review_without_analysis_keeps_its_brief(wired, scenario, monkeypatch):
    import main

    from api import pooling
    monkeypatch.setattr(pooling, "analysis_prompt_block", lambda sid, one_health: "")
    with scenario.cursor() as cur:
        _report(cur)                                         # written before, and still current
    main._generate_evidence_brief_llm(SID, lang="fr")
    assert wired == [], "no analysis, nothing moved: the briefs written before it stay"
