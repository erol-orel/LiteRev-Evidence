"""Targeted extraction of the epidemiological parameters (api/variables.py).

The model spec is built from the 25 most relevant articles; on a corpus of thousands,
those almost never report an R0 or an incubation period, so the SEIR tab said "no
parameter extracted" for a chikungunya corpus of 2,732 articles. The corpus is now
searched for the articles that MEASURE a parameter, and only those are extracted.

The term matching and the merge are pure; the candidate query and the endpoints run
against the test database (skipped when none is reachable)."""
import main
from conftest import patch_app

SID = "usr-epi-test"


def test_measurement_terms_are_recognised_without_false_positives():
    assert main.params_mentioned("Estimating the basic reproduction number of dengue") == ["r0"]
    assert main.params_mentioned("R0 and Rt during the outbreak") == ["r0"]
    assert main.params_mentioned("Nombre de reproduction du chikungunya") == ["r0"]
    assert main.params_mentioned("Serial interval and incubation period of mpox") == [
        "serial_interval_days", "incubation_period_days"]
    assert main.params_mentioned("Case-fatality ratio in hospitalised patients") == ["cfr"]
    assert main.params_mentioned("Waning immunity after vaccination") == ["immunity_duration_days"]
    # A short token never matches inside a word, and an unrelated paper matches nothing.
    assert main.params_mentioned("Macro0 bed occupancy model") == []
    assert main.params_mentioned("Larvicide programmes against Aedes albopictus") == []


def test_the_merge_adds_measured_observations_and_proves_transmissibility():
    narrative = {"applicable": False, "r0": {"value": None, "observations": [{"article_id": 7, "value": 2.0}]}}
    targeted = {
        "params": {
            "r0": {"observations": [{"article_id": 7, "value": 2.0},          # duplicate, kept once
                                    {"article_id": 8, "value": 2.4, "ci_low": 2.0, "ci_high": 2.9}]},
            "incubation_period_days": {"observations": [{"article_id": 9, "value": 3.0}]},
        },
        "disease": "chikungunya",
    }
    merged = main.merge_epidemic_observations(narrative, targeted)
    assert [o["value"] for o in merged["r0"]["observations"]] == [2.0, 2.4]
    assert merged["r0"]["provenance"] == [7, 8] and merged["r0"]["n_studies"] == 2
    assert merged["r0"]["unit"] == "ratio" and merged["incubation_period_days"]["unit"] == "days"
    # A measured transmission parameter settles the question the first pass got wrong.
    assert merged["applicable"] is True
    assert merged["population_disease"] == "chikungunya"

    # A case fatality alone does not make a scenario transmissible.
    only_cfr = main.merge_epidemic_observations(
        {"applicable": False}, {"params": {"cfr": {"observations": [{"article_id": 1, "value": 0.015}]}}})
    assert only_cfr.get("applicable") is False
    assert only_cfr["cfr"]["unit"] == "proportion"

    # Nothing measured: the narrative block comes back untouched.
    assert main.merge_epidemic_observations({"applicable": True, "r0": {"value": 3.0}}, {"params": {}}) == {
        "applicable": True, "r0": {"value": 3.0}}


def test_extraction_keeps_only_real_values_from_real_articles(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_epi_llm_client", lambda: object())          # no SDK, no network
    patch_app(monkeypatch, "_parameter_candidate_articles", lambda sid, thr=None, cap=40: [
        {"id": 1, "title": "R0 of chikungunya", "abstract": "...", "quality_score": 0.9,
         "year": 2024, "doi": "10.1/a", "study_design": "Systematic review", "source": "pubmed",
         "params_mentioned": ["r0"]},
        {"id": 2, "title": "Incubation period", "abstract": "...", "quality_score": 0.7,
         "year": 2023, "doi": None, "study_design": "Cohort", "source": "pubmed",
         "params_mentioned": ["incubation_period_days"]},
    ])
    patch_app(monkeypatch, "_epi_extract_batch", lambda client, batch, hint: [
        {"id": 1, "disease": "chikungunya", "parameters": [
            {"name": "r0", "value": 2.1, "ci_low": 1.8, "ci_high": 2.6},
            {"name": "cfr", "value": "not reported"},              # not a number: dropped
            {"name": "attack_rate", "value": 0.3}]},               # unknown parameter: dropped
        {"id": 2, "disease": "chikungunya", "parameters": [{"name": "incubation_period_days", "value": 3.0}]},
        {"id": 999, "parameters": [{"name": "r0", "value": 9.9}]},  # id not in the corpus: dropped
    ])
    out = main.extract_epidemic_observations(SID, disease_hint="Chikungunya")
    assert sorted(out["params"]) == ["incubation_period_days", "r0"]
    assert out["params"]["r0"]["observations"] == [
        {"article_id": 1, "value": 2.1, "disease": "chikungunya", "disease_key": "chikungunya",
             "ci_low": 1.8, "ci_high": 2.6}]
    assert out["n_candidates"] == 2 and out["n_with_values"] == 2
    assert out["disease"] == "chikungunya"
    assert [a["id"] for a in out["articles"]] == [1, 2]          # provenance pool for the spec


def test_the_extraction_keeps_what_a_study_says_of_its_uncertainty(monkeypatch):
    """The kind of the bounds, the level of an interval, a standard deviation, the sample
    size: what the random-effects pool derives a study's standard error from. Each is kept
    only when it is readable, and a kind without bounds means nothing."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_epi_llm_client", lambda: object())
    patch_app(monkeypatch, "_epi_cache_write", lambda results, sources, hint: 0)
    patch_app(monkeypatch, "_epi_stamp_considered", lambda sid, thr, ids: 0)
    patch_app(monkeypatch, "_parameter_candidate_articles", lambda sid, thr=None, cap=0: [
        {"id": i, "title": "t", "abstract": "a", "params_mentioned": ["incubation_period_days"],
         "quality_score": 0.5, "year": 2024, "doi": None, "study_design": None, "source": None}
        for i in (1, 2, 3)])
    patch_app(monkeypatch, "_epi_extract_batch", lambda client, batch, hint: [
        {"id": 1, "parameters": [{"name": "incubation_period_days", "value": 5.2, "ci_low": 4.1,
                                  "ci_high": 7.0, "interval": "IQR", "n": 125, "sd": None}]},
        {"id": 2, "parameters": [{"name": "incubation_period_days", "value": 6.4, "sd": 2.3, "n": "88",
                                  "interval": "ci", "level": 90}]},     # a kind without bounds
        {"id": 3, "parameters": [{"name": "incubation_period_days", "value": 5.0, "ci_low": 4.5,
                                  "ci_high": 5.6, "interval": "ci", "level": 90, "n": 12.5}]},
    ])
    obs = main.extract_epidemic_observations(SID)["params"]["incubation_period_days"]["observations"]
    assert obs == [
        {"article_id": 1, "value": 5.2, "disease": None, "disease_key": "", "ci_low": 4.1,
         "ci_high": 7.0, "interval": "iqr", "n": 125},
        {"article_id": 2, "value": 6.4, "disease": None, "disease_key": "", "sd": 2.3, "n": 88},
        {"article_id": 3, "value": 5.0, "disease": None, "disease_key": "", "ci_low": 4.5, "ci_high": 5.6,
         "interval": "ci", "level": 90},
    ]
    # And the three are a random-effects pool, each with the conversion it allows.
    import seir_model as sm
    p = sm.normalize_extracted_parameters({"applicable": True, "incubation_period_days": {"observations": obs}},
                                          {1, 2, 3}, {})["params"]["incubation_period_days"]
    assert p["method"] == "random_effects"
    assert p["pooling"]["se_from"] == {"ci": 1, "sd_n": 1, "iqr_n_wan": 1}


def test_a_level_written_as_a_fraction_is_read_in_percent():
    """A 90 percent interval written `level: 0.9` was dropped, and the interval then read
    as a 95 percent one. A fraction (0 < x < 1) is now x * 100; a level out of 50 to 100
    still means nothing."""
    ci = {"interval": "ci"}
    assert main._epi_uncertainty_fields({**ci, "level": 0.9}, 1.0, 2.0) == {"interval": "ci", "level": 90.0}
    assert main._epi_uncertainty_fields({**ci, "level": 0.95}, 1.0, 2.0)["level"] == 95.0
    assert main._epi_uncertainty_fields({**ci, "level": 90}, 1.0, 2.0)["level"] == 90
    assert "level" not in main._epi_uncertainty_fields({**ci, "level": 0.3}, 1.0, 2.0)    # 30 percent
    assert "level" not in main._epi_uncertainty_fields({**ci, "level": 1}, 1.0, 2.0)      # 1 percent
    # And the pool reads it as 90 percent: the same standard error as `level: 90`.
    import seir_model as sm
    obs = {"value": 5.0, "ci_low": 4.0, "ci_high": 6.2}
    as_fraction = {**obs, **main._epi_uncertainty_fields({**ci, "level": 0.9}, 4.0, 6.2)}
    as_percent = {**obs, "interval": "ci", "level": 90}
    assert (sm.observation_effect(as_fraction, "incubation_period_days")["se"]
            == sm.observation_effect(as_percent, "incubation_period_days")["se"])


def test_the_merge_keeps_the_reading_that_states_its_uncertainty():
    """The narrative pass gives a paper's value alone; the targeted pass, the same value with
    its interval. The interval stays, or the random-effects pool would lose the study."""
    narrative = {"r0": {"observations": [{"article_id": 7, "value": 2.0}, {"article_id": 8, "value": 3.0}]}}
    targeted = {"params": {"r0": {"observations": [
        {"article_id": 7, "value": 2.0, "ci_low": 1.7, "ci_high": 2.4, "interval": "ci"},
        {"article_id": 8, "value": 3.0}]}}}
    merged = main.merge_epidemic_observations(narrative, targeted)["r0"]["observations"]
    assert merged == [{"article_id": 7, "value": 2.0, "ci_low": 1.7, "ci_high": 2.4, "interval": "ci"},
                      {"article_id": 8, "value": 3.0}]


def test_without_an_openai_key_the_candidates_are_still_counted(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    patch_app(monkeypatch, "_parameter_candidate_articles", lambda sid, thr=None, cap=40: [
        {"id": 1, "title": "t", "abstract": "a", "params_mentioned": ["r0"], "quality_score": 0.5,
         "year": 2024, "doi": None, "study_design": None, "source": None}])
    out = main.extract_epidemic_observations(SID)
    assert out["n_candidates"] == 1 and out["params"] == {} and out["n_with_values"] == 0


def _seed(db_conn):
    rows = [
        # Des résumés d'au moins 30 caractères : sans résumé, un article n'est pertinent que
        # si un relecteur l'inclut (scenario_store.has_abstract_sql).
        (9001, "Estimating the basic reproduction number of chikungunya", "R0 was 2.1 in the 2017 outbreak.", "Systematic review", 0.9, 120),
        (9002, "Incubation period of chikungunya virus", "Median incubation period 3 days.", "Cohort", 0.7, 40),
        (9003, "Vector control against Aedes albopictus", "Larvicide programmes only, in two districts.", "Cross-sectional", 0.6, 10),
        (9004, "Macro0 hospital bed occupancy", "Capacity model of hospital beds in winter.", "Modelling", 0.95, 3),
    ]
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", ([r[0] for r in rows],))
        cur.execute("INSERT INTO user_scenarios (id, name, query, created_at, updated_at) "
                    "VALUES (%s, 'Chikungunya', 'chikungunya', NOW(), NOW()) ON CONFLICT (id) DO NOTHING", (SID,))
        for i, t, a, d, q, c in rows:
            cur.execute("INSERT INTO literature_document (id, title, abstract, study_design, quality_score, "
                        "citation_count, source, project_context, year) "
                        "VALUES (%s,%s,%s,%s,%s,%s,'pubmed','literev',2024)", (i, t, a, d, q, c))
            cur.execute("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score) "
                        "VALUES (%s,%s,0.8)", (i, SID))


def test_the_corpus_query_finds_the_measuring_articles_only(db_conn):
    _seed(db_conn)
    cands = main._parameter_candidate_articles(SID)
    assert [c["id"] for c in cands] == [9001, 9002]             # the review first, then the cohort
    assert cands[0]["params_mentioned"] == ["r0"]
    # 9004 has the highest quality score but says nothing about a parameter, and "Macro0"
    # must not be read as R0; 9003 reports none either.
    assert 9003 not in [c["id"] for c in cands] and 9004 not in [c["id"] for c in cands]

    from fastapi.testclient import TestClient
    body = TestClient(main.app).get(f"/scenarios/{SID}/epidemic-parameters/candidates").json()
    assert body["n_candidates"] == 2
    assert body["by_parameter"] == {"r0": 1, "incubation_period_days": 1}
    assert body["articles"][0]["parameters"] == ["r0"]
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9001 AND 9004")
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


# ── The full text, and the batches that are cut ──────────────────────────────
# Candidates needed an abstract and a measurement term in the title or the abstract, and
# only the title and the abstract were sent: a paper that gives its incubation period in
# its results only was never read. And a batch of ten whose answer hit the ceiling was
# lost whole, uncached, and lost again identically at every regeneration, while the
# success response said nothing about it.

def test_a_cut_batch_is_split_and_each_half_is_asked_once(monkeypatch):
    import llm_usage

    calls = []

    def fake_batch(client, batch, hint):
        ids = [a["id"] for a in batch]
        calls.append(ids)
        if len(batch) == 10 or ids[0] == 6:              # the batch, then its second half, cut
            raise llm_usage.LLMTruncated("cut")
        return [{"id": i, "parameters": [{"name": "r0", "value": 2.0}]} for i in ids]

    patch_app(monkeypatch, "_epi_extract_batch", fake_batch)
    out = main._epi_extract_resilient(object(), [{"id": i} for i in range(1, 11)], "dengue")
    assert calls == [list(range(1, 11)), [1, 2, 3, 4, 5], [6, 7, 8, 9, 10]]
    assert out["split"] is True and out["failed_ids"] == [6, 7, 8, 9, 10]
    assert [a["id"] for a in out["articles"]] == [1, 2, 3, 4, 5]
    # Any other failure loses the batch, and says which articles.
    patch_app(monkeypatch, "_epi_extract_batch", lambda c, b, h: (_ for _ in ()).throw(RuntimeError("quota")))
    assert main._epi_extract_resilient(object(), [{"id": 1}, {"id": 2}], None)["failed_ids"] == [1, 2]


def test_the_lost_articles_are_reported_not_hidden(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_epi_llm_client", lambda: object())
    patch_app(monkeypatch, "_epi_cache_write", lambda results, sources, hint: 0)
    patch_app(monkeypatch, "_parameter_candidate_articles", lambda sid, thr=None, cap=0: [
        {"id": i, "title": "R0", "abstract": "R0", "params_mentioned": ["r0"], "epi_source": "abstract"}
        for i in range(1, 13)])

    def fake_batch(client, batch, hint):
        if any(a["id"] == 11 for a in batch):
            raise RuntimeError("timeout")
        return [{"id": a["id"], "parameters": [{"name": "r0", "value": 2.0}]} for a in batch]

    patch_app(monkeypatch, "_epi_extract_batch", fake_batch)
    out = main.extract_epidemic_observations(SID, disease_hint="dengue")
    assert (out["n_batches"], out["n_batches_failed"]) == (2, 1)
    assert out["failed_article_ids"] == [11, 12] and out["n_not_examined"] == 2
    assert out["status"] == "llm_partial" and out["n_with_values"] == 10
    meta = main._epi_meta(out)
    assert meta["epidemic_parameter_failed_article_ids"] == [11, 12]
    assert meta["epidemic_parameter_batches_failed"] == 1 and meta["epidemic_parameter_not_examined"] == 2


def test_a_result_read_from_the_abstract_alone_is_asked_again_once_the_full_text_speaks():
    cached = {"id": 1, "epi_params_json": {"v": main.EPI_PARAM_VERSION, "hint": None, "parameters": []}}
    assert main._epi_cache_hit({**cached, "epi_source": "abstract"}, None) is not None
    assert main._epi_cache_hit({**cached, "epi_source": "fulltext"}, None) is None
    fresh = {"id": 1, "epi_params_json": {"v": main.EPI_PARAM_VERSION, "hint": None, "src": "fulltext",
                                          "parameters": []}, "epi_source": "fulltext"}
    assert main._epi_cache_hit(fresh, None) is not None


# ── What the pass read, and not only what it found ───────────────────────────
# The pass reads the title, the abstract and the full text of the WHOLE relevant subset to
# choose its candidates, and only a candidate ever gets a row. So the completeness panel,
# which counts the rows, read "221 of 819, partial, one model call per paper" on a review
# whose 221 candidates are all extracted, and said it for ever: the other 598 papers hold
# no measurement term and will never carry a parameter, whatever anyone spends. The pass
# now dates every paper it considered, so what it read is a fact of its own.

def _epi_dates(db_conn) -> dict[int, tuple[bool, bool]]:
    """{id: (porte un résultat, porte une date)} pour les quatre articles du seed."""
    with db_conn.cursor() as cur:
        cur.execute("SELECT id, epi_params_json IS NOT NULL, epi_params_at IS NOT NULL "
                    "FROM literature_document WHERE id BETWEEN 9001 AND 9004 ORDER BY id")
        return {r[0]: (r[1], r[2]) for r in cur.fetchall()}


def _epi_clean(db_conn) -> None:
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM literature_document WHERE id BETWEEN 9001 AND 9004")
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))


def test_the_pass_dates_every_paper_it_read_including_those_that_measure_nothing(
        db_conn, monkeypatch):
    _seed(db_conn)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_epi_llm_client", lambda: object())
    # 9001 is answered for; 9002 is a candidate the model never answers about.
    patch_app(monkeypatch, "_epi_extract_batch", lambda client, batch, hint: [
        {"id": 9001, "disease": "chikungunya", "parameters": [{"name": "r0", "value": 2.1}]}])
    try:
        out = main.extract_epidemic_observations(SID, disease_hint="Chikungunya")
        assert out["n_candidates"] == 2
        assert out["n_dated"] == 2, "9003 and 9004 were read and hold no measurement term"
        assert _epi_dates(db_conn) == {
            9001: (True, True),      # read, and it measures something
            9002: (False, False),    # a candidate nobody answered about: still to do
            9003: (False, True),     # read, measures nothing: a result, not a gap
            9004: (False, True),
        }
    finally:
        _epi_clean(db_conn)


def test_a_corpus_where_no_paper_measures_anything_is_a_result_not_a_gap(db_conn, monkeypatch):
    """No candidate at all is the strongest case: not one model call is made, and the whole
    relevant subset has still been read."""
    _seed(db_conn)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    patch_app(monkeypatch, "_parameter_candidate_articles", lambda sid, thr=None, cap=0: [])
    try:
        out = main.extract_epidemic_observations(SID)
        assert (out["n_candidates"], out["n_dated"], out["status"]) == (0, 4, "ok")
        assert all(dated for _json, dated in _epi_dates(db_conn).values())
        assert not any(_json for _json, _dated in _epi_dates(db_conn).values()), (
            "nothing is written into epi_params_json, which keeps its meaning: what the "
            "model said about a paper it read")
    finally:
        _epi_clean(db_conn)


def test_a_provider_that_never_answers_dates_nothing_and_says_so(db_conn, monkeypatch):
    """The rule that keeps the date honest. `status` read "ok" when the client itself could
    not be built, so a provider outage looked like a pass that found nothing."""
    _seed(db_conn)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def _no_client():
        raise RuntimeError("the SDK is not installed")

    patch_app(monkeypatch, "_epi_llm_client", _no_client)
    try:
        out = main.extract_epidemic_observations(SID)
        assert out["status"] == "llm_unavailable" and out["n_dated"] == 0
        assert out["n_candidates"] == 2, "the candidates are still counted"
        assert not any(dated for _json, dated in _epi_dates(db_conn).values()), (
            "nothing was read, so nothing is dated")
    finally:
        _epi_clean(db_conn)


def test_without_a_key_nothing_is_dated(db_conn, monkeypatch):
    """A date that grew with no key would say the work happened when none can."""
    _seed(db_conn)
    monkeypatch.setenv("OPENAI_API_KEY", "")
    try:
        out = main.extract_epidemic_observations(SID)
        assert out["status"] == "no_key" and out["n_dated"] == 0
        assert not any(dated for _json, dated in _epi_dates(db_conn).values())
    finally:
        _epi_clean(db_conn)


FT_IDS = (9011, 9012, 9013, 9014)


def test_the_full_text_makes_candidates_and_its_passages_reach_the_model(db_conn):
    import json
    import types

    _seed(db_conn)                                   # the scenario, and its first four articles
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(FT_IDS),))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (list(FT_IDS),))
        for doc_id, title, abstract in (
                (9011, "Chikungunya in returning travellers", "A case series of travellers returning home."),
                (9012, "Outbreak report", None),
                (9013, "R0 of chikungunya in Reunion", "We estimated R0 at 3.1 from the outbreak curve."),
                (9014, "Vector ecology", "Larval habitats only, mapped across the island.")):
            cur.execute("INSERT INTO literature_document (id, title, abstract, study_design, quality_score, "
                        "citation_count, source, project_context, year) "
                        "VALUES (%s,%s,%s,'Cohort',0.5,1,'pubmed','literev',2024)", (doc_id, title, abstract))
            cur.execute("INSERT INTO article_scenarios (document_id, scenario_id, similarity_score) "
                        "VALUES (%s,%s,0.8)", (doc_id, SID))
        # 9012 has no abstract: it never enters on its score, a reviewer included it.
        cur.execute("UPDATE article_scenarios SET screening_status = 'included' "
                    "WHERE document_id = 9012 AND scenario_id = %s", (SID,))
        cur.execute("INSERT INTO document_chunk (document_id, chunk_index, content, chunk_type) VALUES "
                    "(9011, 0, %s, 'fulltext_section'), (9012, 0, %s, 'fulltext_section'), "
                    "(9014, 0, %s, 'fulltext_section')",
                    ("Introduction. " + "Travel history was recorded. " * 40
                     + "The median incubation period was 4.2 days (95% CI 3.1-5.0) in this series. "
                     + "Symptoms resolved. " * 40,
                     "The basic reproduction number was estimated at 1.8 during the first month.",
                     "Breeding sites were mapped across the island."))
    try:
        cands = {c["id"]: c for c in main._parameter_candidate_articles(SID)}
        # 9011: nothing in its abstract, the value in its full text; 9012: no abstract at all.
        assert cands[9011]["params_mentioned"] == ["incubation_period_days"]
        assert "4.2 days" in cands[9011]["fulltext_passages"]
        assert len(cands[9011]["fulltext_passages"]) <= 3000
        assert "Travel history was recorded. " * 20 not in cands[9011]["fulltext_passages"]
        assert cands[9011]["epi_source"] == "fulltext"
        assert cands[9012]["params_mentioned"] == ["r0"] and "1.8" in cands[9012]["fulltext_passages"]
        assert (cands[9013]["epi_source"], cands[9013]["fulltext_passages"]) == ("abstract", "")
        assert 9014 not in cands

        sent = []

        def _create(**kw):
            sent.append(json.loads(kw["messages"][1]["content"]))
            msg = types.SimpleNamespace(content='{"articles": []}')
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])

        client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_create)))
        main._epi_extract_batch(client, [cands[9011], cands[9013]], "chikungunya")
        items = {a["id"]: a for a in sent[0]["articles"]}
        assert "4.2 days" in items[9011]["fulltext_passages"]
        assert "fulltext_passages" not in items[9013]
    finally:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (list(FT_IDS),))
            cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
            cur.execute("DELETE FROM literature_document WHERE id = ANY(%s) OR id BETWEEN 9001 AND 9004",
                        (list(FT_IDS),))
            cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
