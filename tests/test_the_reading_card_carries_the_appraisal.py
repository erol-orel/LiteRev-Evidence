"""One reading of each article (lot A2, part 2, 9 December 2026).

The metadata pass asked the model, in a call of its own, what the PICO call already read: the
design, the size, the setting, the funding and the risk of bias. Two readings of the same
abstract could disagree, and the second was paid for every article. The reading card (the PICO
and its study card, version 2) now says them all, with the framing of its question (PICO,
PECO or SPIDER), and the quality score is computed on it as soon as it is written. The
metadata pass only catches up the articles read before, or whose PICO failed.

Pinned here: what the card keeps of an answer, the prompts, the score's rule (the curated
type of publication first), the metadata pass stepping aside, and the counts over the whole
relevant subset (the house rule of CLAUDE.md, map then reduce).
"""
import json

import pytest

pytest.importorskip("fastapi")

from api import core as C
from api import digest as D
from api import documents as DOC
from api import enrichment as E
from api import knowledge_graph as KG
from api import pico_map as PM

SID = "usr-reading-card-test"
IDS = (8601, 8602, 8603, 8604)
#: Long enough to be an abstract (`has_abstract_sql`): a record without one is never relevant.
ABSTRACT = ("Prospective cohort of 1,500 adults admitted to three hospitals in Lombardy between 2019 "
            "and 2021, followed for twelve months, with the incidence of the outcome by exposure. ")


# ── The map: what the card keeps of an answer ─────────────────────────────────
def test_the_card_keeps_the_setting_the_funding_and_the_risk_as_closed_words():
    card = PM.normalise_card({"countries": ["IT"], "setting": "ICU", "funding": "Government",
                              "bias_risk": "Some concerns"})
    assert card["v"] == PM.CARD_VERSION == 2
    assert (card["setting"], card["funding"], card["bias_risk"]) == ("hospital", "public", "moderate")
    # What the answer left out reads as unsaid, never guessed.
    empty = PM.normalise_card({})
    assert (empty["setting"], empty["funding"], empty["bias_risk"]) == ("not_stated", "not_reported", "unclear")
    # A setting the model named outside the list is "other"; a funding or a risk it could not
    # say stays unsaid.
    odd = PM.normalise_card({"setting": "prison", "funding": "European Commission", "bias_risk": "dubious"})
    assert (odd["setting"], odd["funding"], odd["bias_risk"]) == ("other", "not_reported", "unclear")
    for value in PM.SETTINGS:
        assert PM.normalise_card({"setting": value})["setting"] == value
    for value in PM.FUNDING_SOURCES:
        assert PM.normalise_card({"funding": value})["funding"] == value
    for value in PM.BIAS_RISKS:
        assert PM.normalise_card({"bias_risk": value})["bias_risk"] == value


def test_the_framing_is_kept_or_read_from_the_design():
    assert PM.normalise_pico({"P": "x", "framing": "SPIDER"})["framing"] == "spider"
    assert PM.normalise_pico({"P": "x", "framing": "PECO", "study_design": "Randomized controlled trial"})["framing"] == "peco"
    # Forgotten, or a word outside the list: the design says it.
    assert PM.normalise_pico({"P": "x", "study_design": "Cohort study"})["framing"] == "peco"
    assert PM.normalise_pico({"P": "x", "study_design": "Systematic review of cohort studies"})["framing"] == "peco"
    assert PM.normalise_pico({"P": "x", "study_design": "Qualitative study", "framing": "?"})["framing"] == "spider"
    assert PM.normalise_pico({"P": "x", "study_design": "Randomized controlled trial"})["framing"] == "pico"
    assert PM.normalise_pico({"P": "x"})["framing"] == "pico"


def test_the_prompts_ask_the_appraisal_and_keep_its_words_in_english():
    pico = PM.pico_system_prompt()
    for field in ('"framing":"ONE of: pico | peco | spider"', '"setting":"ONE of:', '"funding":"ONE of:',
                  '"bias_risk":"ONE of:', "not the authors' affiliations", "the phenomenon of interest"):
        assert field in pico, field
    for words in (PM.SETTINGS, PM.FUNDING_SOURCES, PM.BIAS_RISKS):
        for w in words:
            assert w in pico and w in PM.CARD_SYSTEM_PROMPT, w
    french = PM.pico_system_prompt(" Answer in French.")
    for field in ("framing", "study_design", "finding_direction", "sample_unit", "setting", "funding", "bias_risk"):
        assert f'"{field}"' in french.split("Exception:")[1], field
    for prompt in (pico, PM.CARD_SYSTEM_PROMPT):
        assert chr(0x2014) not in prompt and "em dash" in prompt


# ── The score: computed on the reading card ───────────────────────────────────
def test_the_score_reads_the_curated_design_the_card_size_and_its_risk():
    row = {"publication_type": "Journal Article; Randomized Controlled Trial", "study_design": None,
           "sample_size": None, "year": 2024, "citation_count": 12, "open_access": True,
           "pico_json": {"study_design": "Cohort study",
                         "study_card": {"sample_size": 840, "sample_unit": "participants", "bias_risk": "low"}},
           "metadata_json": {"bias_risk": "high", "sample_size": 10}}
    p = DOC.reading_card_params(5, row)
    # The indexer's type wins over a PICO of another family; the card's size and risk over the
    # metadata's.
    assert p["study_design"] == "Randomized Controlled Trial"
    assert p["sample_size"] == 840 and p["article_id"] == 5
    assert p["quality_score"] == DOC._compute_quality_score(
        study_design="Randomized Controlled Trial", year=2024, sample_size=840, citation_count=12,
        open_access=True, bias_risk="low")


def test_a_review_counts_studies_not_participants_and_an_old_card_reads_the_metadata():
    review = {"publication_type": None, "study_design": "Systematic review", "sample_size": None, "year": 2023,
              "pico_json": json.dumps({"study_design": "Systematic review of randomized trials",
                                       "study_card": {"sample_size": 25, "sample_unit": "studies",
                                                      "bias_risk": "moderate"}}),
              "metadata_json": None}
    p = DOC.reading_card_params(6, review)
    assert p["sample_size"] is None, "25 studies are not 25 participants: the column is left as it was"
    assert p["quality_score"] == DOC._compute_quality_score(
        study_design="Systematic review of randomized trials", year=2023, bias_risk="moderate")
    # A card of version 1 says no risk: the metadata pass's is read.
    old = {"pico_json": {"study_design": "Cohort study", "study_card": {"sample_size": None, "v": 1}},
           "metadata_json": {"bias_risk": "high", "sample_size": "1,200"}, "year": 2020}
    p = DOC.reading_card_params(7, old)
    assert p["quality_score"] == DOC._compute_quality_score(
        study_design="Cohort study", year=2020, sample_size=1200, bias_risk="high")
    # Nothing known: no score made up.
    assert DOC.reading_card_params(8, {})["quality_score"] is None


def test_every_pico_writer_feeds_the_columns_and_the_score():
    import inspect

    from api import review, study_card
    for fn in (E.pico_one, review.extract_user_scenario_article_pico, study_card._fill_cards):
        assert "refresh_reading_card_columns(conn, [" in inspect.getsource(fn), fn.__name__
    recompute = inspect.getsource(DOC.recompute_quality_scores)
    assert "reading_card_params(" in recompute and "publication_type" in recompute


# ── The concepts: the card says where and in what setting ─────────────────────
def test_the_concepts_read_the_card_countries_and_setting():
    row = {"pico_json": {"study_card": {"countries": ["KE", "UG"], "setting": "farm"}},
           "metadata_json": {"setting": "hospital"}, "country": None}
    got = {(t, k) for t, k, _labels in KG._article_concepts(row)}
    assert ("place", "KE") in got and ("place", "UG") in got
    assert any(t == "setting" and "farm" in k for t, k in got)
    assert not any(t == "setting" and "hospital" in k for t, k in got), "the card's setting wins"


# ── The database: the metadata pass steps aside, the counts are the whole subset ─
@pytest.fixture()
def seeded(db_conn, engine):
    def _clean(cur):
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
    v2 = PM.normalise_card({"countries": ["IT"], "sample_size": 300, "sample_unit": "participants",
                            "setting": "hospital", "funding": "public", "bias_risk": "low"})
    v1 = {"countries": ["FR"], "sample_size": None, "sample_unit": "not_stated", "v": 1}
    with db_conn.cursor() as cur:
        _clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Reading card', 'q', 'boolean', '{}')", (SID,))
        rows = {
            8601: ({"P": "adults", "study_design": "Cohort study", "study_card": v2}, None),  # read today
            8602: ({"P": "adults", "study_design": "Cohort study", "study_card": v1}, None),  # read before
            8603: ({"P": "adults", "study_design": "Cohort study", "study_card": v1},
                   {"study_type": "Cohort", "bias_risk": "low"}),                            # metadata done
            8604: (None, None),                                                              # no PICO yet
        }
        for i, (p, m) in rows.items():
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, is_duplicate, "
                        "project_context, pico_json, metadata_json) VALUES (%s, %s, %s, 2022, "
                        "'pubmed', false, 'literev', CAST(%s AS jsonb), CAST(%s AS jsonb))",
                        (i, f"Paper {i}", ABSTRACT, json.dumps(p) if p else None, json.dumps(m) if m else None))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) VALUES "
                    "(%s, 8601, 0.9), (%s, 8602, 0.9), (%s, 8603, 0.9), (%s, 8604, 0.9)", (SID,) * 4)
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45", (SID,))
    yield db_conn
    with db_conn.cursor() as cur:
        _clean(cur)


def _ids(conn, predicate: str) -> set[int]:
    with conn.cursor() as cur:
        cur.execute(f"SELECT ld.id FROM literature_document ld WHERE ld.id = ANY(%s) AND {predicate}", (list(IDS),))
        return {r[0] for r in cur.fetchall()}


def test_the_metadata_pass_only_catches_up_what_the_card_does_not_say(seeded):
    assert _ids(seeded, E.card_appraisal_sql("ld")) == {8601}
    assert _ids(seeded, E.metadata_done_sql("ld")) == {8601, 8603}
    assert _ids(seeded, E.metadata_todo_sql("ld")) == {8602, 8604}
    # The panel counts the same rule.
    assert E.metadata_done_sql("ld") in E._scope_counts_sql()


def test_the_pico_writer_writes_the_score_in_the_same_transaction(seeded, monkeypatch):
    monkeypatch.setattr(C, "_OPENAI_QUOTA_COOLDOWN_UNTIL", [0.0])
    monkeypatch.setattr(C, "_OPENAI_COOLDOWN_REASON", [(0.0, None)])
    monkeypatch.setattr(C, "_OPENAI_ROLE_PAUSE", {})
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET publication_type = 'Journal Article; Observational Study', "
                    "quality_score = NULL WHERE id = 8604")
    answer = PM.normalise_pico({"P": "adults", "study_design": "Cohort study",
                                "study_card": {"sample_size": 1500, "sample_unit": "participants",
                                               "bias_risk": "moderate"}}, "abstract")
    monkeypatch.setattr(E, "extract_pico", lambda *a, **k: (answer, "abstract"))
    assert E.pico_one({"id": 8604, "title": "t", "abstract": ABSTRACT}, client=None, label="test") == "done"
    with seeded.cursor() as cur:
        cur.execute("SELECT study_design, sample_size, quality_score FROM literature_document WHERE id = 8604")
        design, size, score = cur.fetchone()
    # "Observational Study" is refined by the PICO within its family.
    assert design == "Cohort study" and size == 1500
    assert score == pytest.approx(DOC._compute_quality_score(
        study_design="Cohort study", year=2022, sample_size=1500, bias_risk="moderate"))
    # Read today, the article leaves the metadata pass.
    assert 8604 not in _ids(seeded, E.metadata_todo_sql("ld"))


def test_the_digest_counts_the_appraisal_over_every_card(seeded):
    out = D.study_card_digest(SID)
    assert out["complete"], out
    assert out["n_with_card"] == 3 and out["n_with_appraisal"] == 1, out
    assert out["by_setting"] == [{"value": "hospital", "n": 1}]
    assert out["by_funding"] == [{"value": "public", "n": 1}]
    assert out["by_bias_risk"] == [{"value": "low", "n": 1}]
    text = D.study_card_prompt(out, 4)
    assert "Contexte de l'etude, sur 1 fiches qui le disent: hospital (1)" in text
    assert "Risque de biais" in text and chr(0x2014) not in text


def test_the_article_card_says_its_design_and_where_it_comes_from(seeded, client, write_headers):
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET publication_type = 'Journal Article; Observational Study' "
                    "WHERE id = 8601")
        cur.execute("UPDATE literature_document SET publication_type = 'Journal Article' WHERE id = 8602")
    refined = client.get(f"/user-scenarios/{SID}/articles/8601/pico", headers=write_headers).json()
    assert refined["design"] == "Cohort study" and refined["design_source"] == "refined"
    assert refined["pico"]["study_card"]["bias_risk"] == "low"
    read = client.get(f"/user-scenarios/{SID}/articles/8602/pico", headers=write_headers).json()
    assert read["design"] == "Cohort study" and read["design_source"] == "read"
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET publication_type = 'Randomized Controlled Trial' WHERE id = 8602")
    curated = client.get(f"/user-scenarios/{SID}/articles/8602/pico", headers=write_headers).json()
    assert curated["design"] == "Randomized Controlled Trial" and curated["design_source"] == "curated"
    none = client.get(f"/user-scenarios/{SID}/articles/8604/pico", headers=write_headers).json()
    assert none["pico"] is None and none["design"] is None and none["design_source"] is None
