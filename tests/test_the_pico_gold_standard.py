"""The PICO extraction is measured against people, blind (scripts/pico_gold_standard.py).

Every synthesis reads the PICO fields of each relevant article, and their quality was asserted,
never measured. The tool draws a frozen, stratified sample from a scenario's relevant subset,
writes one blind workbook per annotator, and scores the extraction against each: agreement,
omission (the abstract reports it, the model left it empty), unsupported (the model wrote what
the abstract does not report), mismatch; with the agreement between annotators and between two
runs of the model beside it. These tests pin the comparisons, the sampling and its weights, the
blindness of the sheets, the whole score on filled sheets, and the draw from the real schema.
"""
from __future__ import annotations

import importlib.util
import json
import random
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("pico_gold_standard", ROOT / "scripts" / "pico_gold_standard.py")
G = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(G)

LISTED = ["Randomized controlled trial", "Systematic review", "Cohort study", "Cross-sectional study",
          "Not stated"]


# ── The comparisons ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value,absent", [
    (None, True), ("", True), ("NR", True), ("Not specified.", True), ("n/a", True),
    ("Adults with HIV", False), ("0", False),
])
def test_what_counts_as_not_reported(value, absent):
    assert G.is_absent(value) is absent


def test_two_wordings_of_one_population_agree_and_two_populations_do_not():
    assert G.compare_text("HIV-positive adults in South Africa",
                          "Adults living with HIV, South Africa")[0] == "agreement"
    verdict, f1 = G.compare_text("HIV-positive adults", "Neonates with suspected sepsis")
    assert verdict == "mismatch" and f1 == 0.0


@pytest.mark.parametrize("gold,model,verdict", [
    ("NR", "Not specified", "agreement"),
    ("Placebo", "Not specified", "omission"),
    ("NR", "Placebo", "unsupported"),
])
def test_omission_and_unsupported_claim(gold, model, verdict):
    assert G.compare_text(gold, model)[0] == verdict


@pytest.mark.parametrize("value,design", [
    ("Systematic review of cohort studies", "Systematic review"),
    ("cohort study", "Cohort study"),
    ("A retrospective cohort study design", "Cohort study"),
    ("not specified", "Not stated"),
    ("Mendelian randomisation", "Other"),
])
def test_a_design_is_read_as_one_item_of_the_list(value, design):
    assert G.canon_design(value, LISTED) == design


def test_categories_compare_with_their_own_omission_and_unsupported():
    assert G.compare_category("Cohort study", "Cohort study") == "agreement"
    assert G.compare_category("Not stated", "Cohort study") == "unsupported"
    assert G.compare_category("Cohort study", "Not stated") == "omission"
    assert G.compare_category("Cohort study", "Systematic review") == "mismatch"
    assert G.canon_direction("No difference") == "no_difference"


def test_cohen_kappa():
    a = ["y", "y", "n", "n", "y", "n", "y", "y", "n", "n"]
    b = ["y", "n", "n", "n", "y", "n", "y", "y", "y", "n"]
    # po = 0.8, pe = 0.5 x 0.5 + 0.5 x 0.5 = 0.5: kappa 0.6.
    assert G.cohen_kappa(a, b) == 0.6
    assert G.cohen_kappa(["y", "y"], ["y", "y"]) == 1.0
    assert G.cohen_kappa([], []) is None


def test_a_field_scores_unweighted_and_weighted():
    pairs = [("Adults with HIV", "Adults with HIV", 1.0), ("Placebo", "NR", 3.0), ("NR", "Children", 1.0)]
    s = G.score_field("P", pairs, LISTED)
    assert s["counts"] == {"agreement": 1, "omission": 1, "unsupported": 1, "mismatch": 0}
    assert s["rates"]["agreement"] == 0.3333
    assert s["weighted_rates"]["omission"] == 0.6, "3 of a weight of 5"
    assert s["mean_f1_when_both_wrote"] == 1.0


# ── The sampling ────────────────────────────────────────────────────────────────────────


def test_the_sample_is_spread_over_the_designs_and_weighted_back():
    rows = ([{"id": i, "pico": {"study_design": "Cohort study"}} for i in range(90)]
            + [{"id": 100 + i, "pico": {"study_design": "Randomized controlled trial"}} for i in range(8)]
            + [{"id": 200 + i, "pico": {"study_design": "Systematic review of trials"}} for i in range(2)])
    picked, strata = G.stratified_pick(rows, 30, random.Random(1), LISTED)
    assert len(picked) == 30 and len({r["id"] for r in picked}) == 30
    assert strata["Systematic review"] == {"population": 2, "sampled": 2, "weight": 1.0}
    assert strata["Randomized controlled trial"]["sampled"] == 8
    assert strata["Cohort study"] == {"population": 90, "sampled": 20, "weight": 4.5}
    assert round(sum(r["weight"] for r in picked)) == 100, "the weights add up to the population"


# ── The sheets and the score, on files ──────────────────────────────────────────────────


def _sample(tmp_path) -> Path:
    out = tmp_path / "gold"
    out.mkdir()
    sample = {"scenario_id": "usr-x", "seed": 1, "drawn_at": "2026-10-31T00:00:00+00:00",
              "extraction_config": {"model": "m", "prompt_sha": "abc"},
              "population": {"relevant": 3}, "strata": {},
              "articles": [{"id": i, "title": f"Title {i}", "abstract": f"Abstract {i}", "year": 2020,
                            "doi": None, "stratum": "Cohort study", "weight": 1.0} for i in (1, 2, 3)]}
    (out / "sample.json").write_text(json.dumps(sample), encoding="utf-8")
    model = {"1": {"P": "Adults with HIV", "I": "Urine LAM", "C": "Not specified", "O": "Sensitivity",
                   "key_finding": "Sensitivity was 42%", "study_design": "Cohort study",
                   "finding_direction": "descriptive"},
             "2": {"P": "Neonates", "I": "PCR", "C": "Blood culture", "O": "Accuracy",
                   "key_finding": "", "study_design": "Cross-sectional study", "finding_direction": "none"},
             "3": {"P": "Children", "I": "SECRET-MODEL-OUTPUT", "C": "Placebo", "O": "Mortality",
                   "key_finding": "Fewer deaths", "study_design": "Randomized controlled trial",
                   "finding_direction": "decrease"}}
    (out / "extraction.json").write_text(json.dumps(model), encoding="utf-8")
    return out


def _fill(path: Path, rows: dict[int, dict]) -> None:
    import openpyxl
    wb = openpyxl.load_workbook(path)
    ws = wb["articles"]
    head = [c.value for c in ws[1]]
    for row in ws.iter_rows(min_row=2):
        rid = row[0].value
        for f, v in rows.get(rid, {}).items():
            row[head.index(f)].value = v
    wb.save(path)


def test_the_sheets_are_blind_and_offer_the_lists(tmp_path):
    pytest.importorskip("openpyxl")
    pytest.importorskip("api.pico_map")
    import openpyxl
    out = _sample(tmp_path)
    assert G.main(["sheets", "--out", str(out), "--annotators", "EO,CB"]) == 0
    wb = openpyxl.load_workbook(out / "annotation_EO.xlsx")
    cells = [str(c.value) for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None]
    assert not any("SECRET-MODEL-OUTPUT" in c or "Fewer deaths" in c for c in cells), "no model output"
    ws = wb["articles"]
    assert [c.value for c in ws[1]] == ["id", "title", "abstract", *G.FIELDS, "notes"]
    assert [ws.cell(row=i, column=1).value for i in (2, 3, 4)] == [1, 2, 3]
    assert len(ws.data_validations.dataValidation) == 2
    assert "instructions" in wb.sheetnames
    # A sheet that may hold work is never overwritten without --force.
    _fill(out / "annotation_EO.xlsx", {1: {"P": "kept"}})
    G.main(["sheets", "--out", str(out), "--annotators", "EO"])
    assert openpyxl.load_workbook(out / "annotation_EO.xlsx")["articles"]["D2"].value == "kept"


def test_the_score_reads_the_sheets_the_extraction_and_the_rerun(tmp_path):
    pytest.importorskip("openpyxl")
    pytest.importorskip("api.pico_map")
    out = _sample(tmp_path)
    G.main(["sheets", "--out", str(out), "--annotators", "EO,CB"])
    eo = {1: {"P": "HIV-positive adults", "I": "urine LAM assay", "C": "NR", "O": "sensitivity",
              "key_finding": "Sensitivity 42%", "study_design": "Cohort study",
              "finding_direction": "descriptive"},
          2: {"P": "Neonates with suspected sepsis", "I": "PCR assay", "C": "NR", "O": "accuracy",
              "key_finding": "NR", "study_design": "Cross-sectional study", "finding_direction": "none"},
          3: {"P": "Children under five", "I": "Vaccine", "C": "Placebo", "O": "Mortality",
              "key_finding": "Mortality was lower", "study_design": "Randomized controlled trial",
              "finding_direction": "decrease"}}
    cb = {k: dict(v) for k, v in eo.items()}
    cb[3]["study_design"] = "Cohort study"
    _fill(out / "annotation_EO.xlsx", eo)
    _fill(out / "annotation_CB.xlsx", cb)
    rerun = {"config": {"model": "m", "prompt_sha": "abc"}, "pico": json.loads((out / "extraction.json").read_text())}
    rerun["pico"]["2"]["study_design"] = "Cohort study"
    (out / "extraction_rerun.json").write_text(json.dumps(rerun), encoding="utf-8")
    report = G.score(str(out))
    # C: both say none for 1, the model names a blood culture the annotator did not read in 2
    # (an unsupported claim), both say placebo for 3.
    assert report["model_vs_annotator"]["EO"]["C"]["counts"] == \
        {"agreement": 2, "omission": 0, "unsupported": 1, "mismatch": 0}
    assert report["model_vs_annotator"]["EO"]["I"]["counts"]["mismatch"] == 1, "the vaccine is not the output"
    assert report["model_vs_annotator"]["EO"]["study_design"]["counts"]["agreement"] == 3
    assert report["model_vs_annotator"]["CB"]["study_design"]["counts"]["mismatch"] == 1
    assert report["annotators"] == {"EO": {"filled": 3, "of": 3}, "CB": {"filled": 3, "of": 3}}
    pair = report["between_annotators"]["CB~EO"]
    assert pair["study_design"]["percent_agreement"] == 0.6667
    assert pair["P"]["percent_agreement"] == 1.0
    runs = report["between_runs"]
    assert runs["same_config"] is True
    assert runs["fields"]["study_design"]["percent_agreement"] == 0.6667
    assert runs["fields"]["P"]["percent_agreement"] == 1.0


def test_rerun_without_go_pays_nothing(tmp_path, capsys):
    out = _sample(tmp_path)
    assert G.main(["rerun", "--out", str(out)]) == 0
    assert "Dry run" in capsys.readouterr().out
    assert not (out / "extraction_rerun.json").exists()


# ── The draw, from the real schema ──────────────────────────────────────────────────────

SID = "usr-pico-gold"
BASE = 8_820_000


@pytest.fixture()
def seeded(db_conn):
    pytest.importorskip("fastapi")
    import main
    from conftest import ensure_document_columns
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        main._ensure_scenario_settings_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created = ensure_document_columns(cur)
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("doi", "TEXT"), ("pico_json", "JSONB"),
                         ("is_duplicate", "BOOLEAN DEFAULT FALSE"), ("source", "TEXT")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"), ("rerank_score", "DOUBLE PRECISION"),
                         ("screening_status", "TEXT")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        abstract = "We studied the accuracy of the assay in a cohort of adults over two years. " * 3
        rows = []
        for i in range(12):
            src = "fulltext" if i in (10, 11) else "abstract"
            pico = None if i == 9 else {"P": "adults", "study_design": "Cohort study" if i < 6 else
                                        "Randomized controlled trial", "pico_source": src}
            rows.append((BASE + i, f"Article {i} on the accuracy of an assay", abstract,
                         json.dumps(pico) if pico else None))
        for i, t, ab, pico in rows:
            cur.execute("INSERT INTO literature_document (id, title, abstract, source, pico_json)"
                        " VALUES (%s,%s,%s,'test',%s)", (i, t, ab, pico))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s,%s,0.9)", (SID, i))
        # One below the threshold: not in the relevant subset, never drawn.
        cur.execute("INSERT INTO literature_document (id, title, abstract, source, pico_json)"
                    " VALUES (%s,'Below the threshold',%s,'test',%s)",
                    (BASE + 50, abstract, json.dumps({"P": "x", "study_design": "Cohort study"})))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                    " VALUES (%s,%s,0.1)", (SID, BASE + 50))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold, "
                    "similarity_threshold_set_at) VALUES (%s, 0.5, now())", (SID,))
    yield
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN %s AND %s", (BASE, BASE + 99))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        if created:
            cur.execute("DROP TABLE IF EXISTS document_chunk")


def test_the_sample_is_drawn_from_the_relevant_abstract_extractions_and_frozen(seeded, tmp_path, monkeypatch):
    monkeypatch.setattr(G, "_extraction_config", lambda: {"model": "m", "prompt_sha": "abc"})
    out = tmp_path / "gold"
    assert G.main(["sample", "--scenario", SID, "--out", str(out), "--n", "6", "--seed", "7"]) == 0
    sample = json.loads((out / "sample.json").read_text())
    assert sample["population"] == {"relevant": 12, "extracted": 11, "extracted_from_abstract": 9,
                                    "extracted_from_fulltext": 2, "not_extracted": 1}
    ids = {a["id"] for a in sample["articles"]}
    assert len(ids) == 6 and not ids & {BASE + 9, BASE + 10, BASE + 11, BASE + 50}
    assert set(sample["strata"]) == {"Cohort study", "Randomized controlled trial"}
    frozen = json.loads((out / "extraction.json").read_text())
    assert set(frozen) == {str(i) for i in ids} and all(v["P"] == "adults" for v in frozen.values())
    assert "pico" not in json.dumps(sample["articles"]), "the sample the sheets read holds no model output"
    # Drawn once.
    assert G.main(["sample", "--scenario", SID, "--out", str(out), "--n", "6"]) == 1
