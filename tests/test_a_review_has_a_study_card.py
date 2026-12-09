"""Every review has a study card: where, when and on how many units each relevant paper's data
were collected, whatever the review's question (9 December 2026).

The card is asked with the PICO of a new article, and read by a short pass of its own for an
article whose PICO came before it, once per article, cached in `pico_json` (the map). The
digest counts the cards over the WHOLE relevant subset in SQL (the reduce): the house rule of
CLAUDE.md, pinned here as in test_full_corpus_digest.py. A pass someone asked for keeps its
request on the scenario and is carried to its end by the background worker.
"""
import json
import types

import pytest

pytest.importorskip("fastapi")

from api import core as C
from api import digest as D
from api import pico_map as PM
from api import study_card as SC

SID = "usr-study-card-test"
IDS = (9901, 9902, 9903, 9904, 9905)
ABSTRACT = ("Cross-sectional serosurvey of hantavirus antibodies in 412 rodents trapped in Lombardy "
            "and Piedmont between 2019 and 2021, with risk factors for seropositivity. ")


# ── The map: what is kept of an answer ────────────────────────────────────────
def test_a_card_keeps_iso_countries_plausible_years_and_a_closed_unit():
    card = PM.normalise_card({"countries": ["it", "UK", "France", "Atlantis", "IT"],
                              "region": "  Lombardy " + chr(0x2014) + " Piedmont ",
                              "period_start": "2021", "period_end": 2019,
                              "sample_size": "1,234", "sample_unit": "Rodents"}, "abstract")
    assert card == {"countries": ["FR", "GB", "IT"], "region": "Lombardy, Piedmont",
                    "period_start": 2019, "period_end": 2021, "sample_size": 1234,
                    "sample_unit": "animals", "setting": "not_stated", "funding": "not_reported",
                    "bias_risk": "unclear", "v": PM.CARD_VERSION, "source": "abstract"}


def test_what_an_article_does_not_say_is_left_empty_never_guessed():
    card = PM.normalise_card({"countries": "", "region": "Nationwide", "period_start": 1492,
                              "period_end": "not stated", "sample_size": "several hundred",
                              "sample_unit": "participants"})
    assert card["countries"] == [] and card["region"] == ""
    assert card["period_start"] is None and card["period_end"] is None
    assert card["sample_size"] is None and card["sample_unit"] == "not_stated"
    # A size without a unit is still a size; a unit outside the list is "other".
    assert PM.normalise_card({"sample_size": 30, "sample_unit": "not_stated"})["sample_unit"] == "other"
    assert PM.normalise_card({"sample_size": 30, "sample_unit": "beehives"})["sample_unit"] == "other"
    assert PM.normalise_card({"sample_size": True})["sample_size"] is None
    assert PM.normalise_card("Italy") is None


def test_a_new_pico_carries_its_card_and_one_it_forgot_is_left_for_the_pass():
    with_card = PM.normalise_pico({"P": "rodents", "study_design": "Cross-sectional study",
                                   "study_card": {"countries": ["IT"], "sample_size": 412,
                                                  "sample_unit": "animals"}}, "abstract")
    assert with_card["study_card"]["countries"] == ["IT"] and with_card["study_card"]["source"] == "abstract"
    assert "study_card" not in PM.normalise_pico({"P": "rodents", "study_card": "Italy"})
    assert "study_card" not in PM.normalise_pico({"P": "rodents"})


def test_both_prompts_ask_the_card_and_say_the_articles_are_data():
    pico = PM.pico_system_prompt()
    assert '"study_card":{' in pico and "not the authors' affiliations" in pico
    assert PM.ARTICLES_ARE_DATA in PM.CARD_SYSTEM_PROMPT
    assert "em dash" in PM.CARD_SYSTEM_PROMPT and chr(0x2014) not in PM.CARD_SYSTEM_PROMPT
    for unit in PM.SAMPLE_UNITS:
        assert unit in PM.CARD_SYSTEM_PROMPT


# ── The database: one review, five articles ───────────────────────────────────
@pytest.fixture()
def seeded(db_conn, engine):
    def _clean(cur):
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(IDS),))
    card = {"countries": ["IT"], "region": "Lombardy", "period_start": 2019, "period_end": 2021,
            "sample_size": 412, "sample_unit": "animals", "v": 1}
    with db_conn.cursor() as cur:
        _clean(cur)
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters) "
                    "VALUES (%s, 'Study card', 'hantavirus', 'boolean', '{}')", (SID,))
        picos = {
            9901: {"P": "rodents", "study_design": "Cross-sectional study", "study_card": card},
            9902: {"P": "rodents", "study_design": "Cohort study"},                        # to read
            9903: {"P": "rodents", "study_design": "Cohort study", "card_attempts": 3},   # given up
            9904: {"P": "rodents", "study_design": "Cohort study"},                        # not relevant
            9905: None,                                                                    # no PICO yet
        }
        for i, p in picos.items():
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, is_duplicate, "
                        "project_context, pico_json) VALUES (%s, %s, %s, 2022, 'pubmed', false, 'literev', "
                        "CAST(%s AS jsonb))", (i, f"Paper {i}", ABSTRACT, json.dumps(p) if p else None))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score) VALUES "
                    "(%s, 9901, 0.9), (%s, 9902, 0.9), (%s, 9903, 0.9), (%s, 9904, 0.1), (%s, 9905, 0.9)",
                    (SID,) * 5)
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45) "
                    "ON CONFLICT (scenario_id) DO UPDATE SET similarity_threshold = 0.45", (SID,))
    yield db_conn
    with db_conn.cursor() as cur:
        _clean(cur)


def _pico(conn, i):
    with conn.cursor() as cur:
        cur.execute("SELECT pico_json FROM literature_document WHERE id = %s", (i,))
        return cur.fetchone()[0]


def _client(content: str):
    calls: list[dict] = []

    def create(**kw):
        calls.append(kw)
        msg = types.SimpleNamespace(content=content)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))), calls


def _calls_allowed(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(C, "_OPENAI_QUOTA_COOLDOWN_UNTIL", [0.0])
    monkeypatch.setattr(C, "_OPENAI_COOLDOWN_REASON", [(0.0, None)])
    monkeypatch.setattr(C, "_OPENAI_ROLE_PAUSE", {})


def test_the_counts_are_the_whole_relevant_subset(seeded):
    assert SC.card_counts(SID) == {"n_relevant": 4, "n_with_pico": 3, "n_with_card": 1, "n_pending": 1,
                                   "n_given_up": 1, "n_without_pico": 1}


def test_the_pass_reads_each_relevant_paper_without_a_card_once_and_nothing_else(seeded, monkeypatch):
    _calls_allowed(monkeypatch)
    client, calls = _client(json.dumps({"study_card": {"countries": ["IT"], "region": "Piedmont",
                                                       "period_start": 2018, "period_end": 2018,
                                                       "sample_size": 90, "sample_unit": "patients"}}))
    monkeypatch.setattr(SC, "_card_client", lambda: client)
    out = SC.run_card_pass(SID)
    assert out["status"] == "done" and out["done"] == 1 and len(calls) == 1
    assert calls[0]["messages"][0]["content"] == PM.CARD_SYSTEM_PROMPT
    got = _pico(seeded, 9902)
    assert got["study_card"]["region"] == "Piedmont" and got["P"] == "rodents"     # merged, PICO kept
    assert "study_card" not in _pico(seeded, 9903)                                 # given up: not asked
    assert "study_card" not in _pico(seeded, 9904)                                 # not relevant
    assert SC.card_counts(SID)["n_pending"] == 0
    # Read once: a second pass reads nothing.
    assert SC.run_card_pass(SID)["done"] == 0 and len(calls) == 1


def test_an_unusable_answer_charges_an_attempt_and_an_outage_none(seeded, monkeypatch):
    _calls_allowed(monkeypatch)
    client, _calls = _client("not json at all")
    monkeypatch.setattr(SC, "_card_client", lambda: client)
    SC.run_card_pass(SID)
    assert _pico(seeded, 9902)["card_attempts"] == 1

    class APITimeoutError(Exception):
        pass

    def create(**kw):
        raise APITimeoutError("timed out")
    monkeypatch.setattr(SC, "_card_client", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))))
    SC.run_card_pass(SID)
    assert _pico(seeded, 9902)["card_attempts"] == 1


def test_the_digest_counts_the_cards_over_the_relevant_subset(seeded):
    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET pico_json = pico_json || CAST(%s AS jsonb) WHERE id = 9902",
                    (json.dumps({"study_card": {"countries": ["IT", "FR"], "region": "", "period_start": 2008,
                                                "period_end": 2010, "sample_size": 100, "sample_unit": "animals"}}),))
        # A card on a paper that is not relevant is never counted.
        cur.execute("UPDATE literature_document SET pico_json = pico_json || CAST(%s AS jsonb) WHERE id = 9904",
                    (json.dumps({"study_card": {"countries": ["US"], "sample_size": 5, "sample_unit": "animals"}}),))
    d = D.study_card_digest(SID)
    assert d["complete"] and d["n_relevant"] == 4 and d["n_with_card"] == 2
    assert d["by_country"] == [{"value": "IT", "n": 2}, {"value": "FR", "n": 1}] and d["countries_total"] == 2
    assert d["n_multi_country"] == 1 and d["n_no_country"] == 0
    assert d["by_region"] == [{"value": "Lombardy", "country": "IT", "n": 1}]
    assert (d["period_min"], d["period_max"], d["n_with_period"]) == (2008, 2021, 2)
    assert d["by_decade"] == [{"value": 2000, "n": 1}, {"value": 2010, "n": 1}]
    assert d["by_unit"] == [{"value": "animals", "n": 2, "p25": 178, "median": 256, "p75": 334,
                             "min": 100, "max": 412}]
    corpus = D.corpus_digest(SID)
    assert corpus["study_card"]["n_with_card"] == 2
    block = D.digest_to_prompt(corpus)
    assert "Fiche d'etude (lue sur 2 articles / 4" in block and "IT (2), FR (1)" in block


def test_the_prompt_says_nothing_of_a_card_nobody_read_and_says_a_failed_count():
    assert D.study_card_prompt({"n_with_card": 0}, 10) == ""
    assert D.study_card_prompt(None, 10) == ""
    assert "ne rien en affirmer" in D.study_card_prompt({"error": "boom"}, 10)


# ── The request, carried to its end ───────────────────────────────────────────
def test_a_request_is_kept_while_papers_are_left_and_cleared_when_none_is(seeded, monkeypatch):
    from llm_usage import COST_CEILING_MARKER
    SC._record_card_request(SID)
    SC._settle_card_request(SID, {"done": 0, "paused": f"{COST_CEILING_MARKER} (test)", "error": None})
    rec = SC._load_card_request(SID)
    assert rec["stop"] == "ceiling" and rec["remaining"] == 1 and rec["resume_at"] and not rec["gave_up"]
    view = SC.study_card_view(SID)
    assert view["request"]["stop"] == "ceiling" and view["n_pending"] == 1

    started: list[str] = []
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(SC, "start_card_pass", lambda sid, **k: started.append(sid) or {"status": "started"})
    rec["resume_at"] = None
    SC._store_card_request(SID, rec)
    _calls_allowed(monkeypatch)
    assert SC.resume_requested_card_passes(force=True)["started"] == 1 and started == [SID]

    with seeded.cursor() as cur:
        cur.execute("UPDATE literature_document SET pico_json = pico_json || "
                    "'{\"study_card\": {\"countries\": []}}'::jsonb WHERE id = 9902")
    SC._settle_card_request(SID, {"done": 1, "paused": None, "error": None})
    assert SC._load_card_request(SID) is None


def test_the_pipeline_and_the_worker_run_the_pass():
    import inspect
    from api import pipeline, schema_boot
    assert "run_card_pass(scenario_id)" in inspect.getsource(pipeline)
    assert "resume_requested_card_passes()" in inspect.getsource(schema_boot)
