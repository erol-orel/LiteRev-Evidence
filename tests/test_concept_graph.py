"""The concept map: typed concepts per article, co-occurrence links, chains, gaps.

Pure: `_build_concept_graph` works on rows already read from the database. The endpoint
test stubs the row reader and the cache."""
import main
from conftest import patch_app


def _row(i, year=2024, concepts=None, country=None, design=None, keywords=None, pico=None, meta=None, q=0.5):
    return {
        "id": i, "title": f"Article {i}", "year": year, "quality": q, "doi": f"10.1/{i}", "pmid": None,
        "country": country, "study_design": design, "pico_json": pico, "metadata_json": meta,
        "keywords": keywords, "similarity": 0.9,
        "concepts_json": {"v": 1, "concepts": concepts} if concepts is not None else None,
    }


def _c(t, en, fr=None):
    return {"t": t, "en": en, "fr": fr or en}


def test_designs_and_places_are_normalised_from_free_text():
    assert main._normalise_design("Systematic review and meta-analysis") == "systematic_review"
    assert main._normalise_design("Randomized controlled trial") == "rct"
    assert main._normalise_design("Retrospective cohort") == "cohort"
    assert main._normalise_design("Narrative review") == "review"
    assert main._normalise_design("non précisé") is None
    concepts = main._article_concepts(_row(1, country="it", pico={"study_design": "Case series"},
                                           meta={"country": "FR", "setting": "hospital"},
                                           keywords="Humans; Aedes; Chikungunya virus; Italy"))
    types_keys = {(t, k) for t, k, _ in concepts}
    assert ("place", "IT") in types_keys and ("place", "FR") in types_keys
    assert ("design", "case report / series") in types_keys
    assert ("setting", "hospital") in types_keys
    assert ("topic", "humans") not in types_keys                    # MeSH check tag dropped
    assert ("topic", "aedes") in types_keys


def test_the_graph_links_concepts_cited_by_the_same_articles():
    chik = _c("pathogen", "chikungunya virus", "virus du chikungunya")
    aedes = _c("vector", "Aedes albopictus")
    italy = _c("place", "IT")
    auto = _c("outcome", "autochthonous transmission", "transmission autochtone")
    death = _c("outcome", "mortality", "mortalité")
    rows = [
        _row(1, 2025, [chik, aedes, italy, auto]),
        _row(2, 2025, [chik, aedes, auto]),
        _row(3, 2024, [chik, aedes, italy]),
        _row(4, 2024, [chik, death]),
        _row(5, 2023, [chik, death]),
        _row(6, 2023, [aedes]),
        # A third paper on mortality: the gap rule asks three papers of each concept.
        _row(7, 2023, [death]),
    ]
    g = main._build_concept_graph(rows, n_total=7)
    by = {(n["type"], n["label"]["en"]): n for n in g["nodes"]}
    assert by[("pathogen", "chikungunya virus")]["count"] == 5
    assert by[("pathogen", "chikungunya virus")]["label"]["fr"] == "virus du chikungunya"
    assert by[("vector", "Aedes albopictus")]["count"] == 4
    assert g["latest_year"] == 2025 and by[("pathogen", "chikungunya virus")]["new_count"] == 2
    w = {(e["source"], e["target"]): e["weight"] for e in g["edges"]}
    chik_id, aedes_id = by[("pathogen", "chikungunya virus")]["id"], by[("vector", "Aedes albopictus")]["id"]
    assert w[tuple(sorted((chik_id, aedes_id)))] == 3
    assert all(g["nodes"][e["source"]]["type"] != g["nodes"][e["target"]]["type"] for e in g["edges"])
    # chain pathogen › vector › outcome, and a gap: Aedes albopictus was never studied with mortality
    assert g["triples"][0]["count"] == 2
    # A chain carries its papers, and they are in the articles the payload describes: it was
    # plain text that led nowhere (audit of 5 November 2026).
    assert sorted(g["triples"][0]["articles"]) == [1, 2] and g["triples"][0]["articles_listed"] == 2
    assert all(str(a) in g["articles"] for tr in g["triples"] for a in tr["articles"])
    gap_pairs = {tuple(sorted(x["nodes"])) for x in g["gaps"]}
    assert tuple(sorted((aedes_id, by[("outcome", "mortality")]["id"]))) in gap_pairs
    assert str(1) in g["articles"] and g["articles"]["1"]["doi"] == "10.1/1"
    assert g["source"] == "llm" and g["n_missing_concepts"] == 0


def test_without_llm_concepts_the_graph_still_stands_on_structured_fields():
    rows = [_row(i, 2024, None, country="IT", design="Cohort study", keywords="dengue; climate") for i in range(1, 6)]
    g = main._build_concept_graph(rows)
    types = {n["type"] for n in g["nodes"]}
    assert types == {"place", "design", "topic"}
    assert g["source"] == "structured"
    # « Manquants » veut dire « qu'un passage pourrait annoter ». Ces articles n'ont ni
    # PICO ni résumé : aucun passage ne les annotera, et les compter comme manquants
    # faisait repartir un passage payant à chaque affichage de la carte, jusqu'à quarante
    # fois par page, pendant que l'extraction rendait 0.
    assert g["n_missing_concepts"] == 0
    assert g["n_unannotatable"] == 5


def test_an_article_with_an_abstract_is_counted_as_annotatable():
    rows = [_row(1, 2024, None, country="IT", design="Cohort study")]
    rows[0]["abstract"] = "x" * 200
    g = main._build_concept_graph(rows)
    assert g["n_missing_concepts"] == 1 and g["n_unannotatable"] == 0


def test_an_article_that_failed_three_times_stops_being_counted_as_missing():
    rows = [_row(1, 2024, None)]
    rows[0].update({"abstract": "x" * 200, "concepts_attempts": 3})
    g = main._build_concept_graph(rows)
    assert g["n_missing_concepts"] == 0, (
        "un article que trois passages n'ont pas su annoter relançait un passage payant "
        "à chaque affichage")
    assert g["n_unannotatable"] == 1


def test_the_endpoint_serves_the_cache_and_recomputes_without_it(monkeypatch):
    from fastapi.testclient import TestClient

    saved = {}
    patch_app(monkeypatch, "_get_user_scenario_or_404", lambda sid: {"id": sid, "query": "q"})
    patch_app(monkeypatch, "_concept_rows", lambda sid: ([_row(1, 2024, [_c("pathogen", "dengue virus")]),
                                                         _row(2, 2024, [_c("pathogen", "dengue virus")])], 2))
    patch_app(monkeypatch, "_load_viz_cache", lambda sid, col, ttl=None: None)
    patch_app(monkeypatch, "_save_viz_cache", lambda sid, col, payload: saved.setdefault(col, payload))
    monkeypatch.setenv("OPENAI_API_KEY", "")                      # no background enrichment
    client = TestClient(main.app)
    r = client.get("/user-scenarios/usr-x/concept-graph")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "concepts" and body["nodes"][0]["label"]["en"] == "dengue virus"
    assert body["enriching"] is False and "concepts" in saved

    cached = dict(saved["concepts"], n_missing_concepts=0)
    patch_app(monkeypatch, "_load_viz_cache", lambda sid, col, ttl=None: cached)
    patch_app(monkeypatch, "_concept_rows", lambda sid: (_ for _ in ()).throw(AssertionError("must not recompute")))
    r = client.get("/gesica/scenarios/influenza-surveillance/concept-graph")
    assert r.status_code == 200 and r.json()["nodes"][0]["label"]["en"] == "dengue virus"


def test_the_seir_default_projection_comes_from_the_cache_when_fresh(monkeypatch):
    computed = []
    written = {}
    patch_app(monkeypatch, "_seir_projection_payload",
              lambda sid, *a, **k: computed.append(sid) or {"applicable": False, "scenario_id": sid,
                                                              "reason_code": "no_parameters", "reason": "x"})
    patch_app(monkeypatch, "_seir_cache_write", lambda sid, p: written.setdefault(sid, p))
    patch_app(monkeypatch, "_seir_cache_read", lambda sid: None)
    out = main._default_seir_projection("usr-s")
    assert out["from_cache"] is False and computed == ["usr-s"] and "usr-s" in written

    patch_app(monkeypatch, "_seir_cache_read", lambda sid: dict(written[sid]))
    out2 = main._default_seir_projection("usr-s")
    assert out2["from_cache"] is True and computed == ["usr-s"]      # served, not recomputed
    out3 = main._precompute_seir_projection("usr-s")
    assert out3["from_cache"] is False and computed == ["usr-s", "usr-s"]


def test_the_auto_pipeline_flag_defaults_on_and_reads_the_environment(monkeypatch):
    monkeypatch.delenv("AUTO_PIPELINE_AFTER_SEARCH", raising=False)
    assert main._auto_pipeline_after_search() is True
    monkeypatch.setenv("AUTO_PIPELINE_AFTER_SEARCH", "0")
    assert main._auto_pipeline_after_search() is False


def test_a_node_and_an_edge_say_how_many_articles_they_actually_carry():
    """`count` and `weight` are the real totals, but the payload only carries the first
    40 articles of a node and the first 20 of a link. The panel announced 1200 in the
    header and then listed 40 with nothing explaining the gap, so both now report
    `articles_listed` and the interface says when it is below the total."""
    chik = _c("pathogen", "chikungunya virus")
    aedes = _c("vector", "Aedes albopictus")
    # 45 articles citing both: above ARTICLES_PER_NODE (40) and ARTICLES_PER_EDGE (20).
    rows = [_row(i, 2024, [chik, aedes]) for i in range(1, 46)]
    g = main._build_concept_graph(rows, n_total=45)

    node = next(n for n in g["nodes"] if n["label"]["en"] == "chikungunya virus")
    assert node["count"] == 45                       # the truth about the corpus
    assert node["articles_listed"] == main.ARTICLES_PER_NODE == 40
    assert len(node["articles"]) == node["articles_listed"]

    edge = g["edges"][0]
    assert edge["weight"] == 45
    assert edge["articles_listed"] == main.ARTICLES_PER_EDGE == 20
    assert len(edge["articles"]) == edge["articles_listed"]


def test_a_small_concept_lists_every_one_of_its_articles():
    """The truncation notice must not appear when nothing is truncated."""
    chik = _c("pathogen", "chikungunya virus")
    aedes = _c("vector", "Aedes albopictus")
    rows = [_row(i, 2024, [chik, aedes]) for i in range(1, 4)]
    g = main._build_concept_graph(rows, n_total=3)

    node = next(n for n in g["nodes"] if n["label"]["en"] == "chikungunya virus")
    assert node["count"] == node["articles_listed"] == 3
    assert g["edges"][0]["weight"] == g["edges"][0]["articles_listed"] == 3


# ── Merging surface variants of one concept ─────────────────────────────────
def test_singular_and_plural_are_one_concept():
    """`arterial calcification` (10) and `arterial calcifications` (3) sat as two nodes on
    a real map. The graph was fragmented and EVERY count understated, which is worse than
    a sparse graph because the numbers looked right."""
    for a, b in [("arterial calcification", "arterial calcifications"),
                 ("vascular smooth muscle cell", "vascular smooth muscle cells"),
                 ("study", "studies"), ("artery", "arteries"),
                 ("guideline", "guidelines")]:
        assert main._concept_key(a) == main._concept_key(b), (a, b)


def test_a_cohort_phrasing_is_the_same_population():
    """`patients with X` and `X` are one population, and were two nodes."""
    assert main._concept_key("patients with pseudoxanthoma elasticum") == \
           main._concept_key("pseudoxanthoma elasticum")
    assert main._concept_key("adults with chronic kidney disease") == \
           main._concept_key("chronic kidney disease")
    # The prefix is only stripped when something substantial remains.
    assert main._concept_key("patients with") == "patient with"


def test_medical_words_ending_in_s_are_left_alone():
    """The cost of a wrong merge is silent, so the rule refuses anything it is unsure of:
    these are not plurals and must survive untouched."""
    for w in ("analysis", "sepsis", "virus", "bias", "tuberculosis", "stenosis",
              "fibrosis", "abscess", "consensus"):
        assert main._concept_key(w) == w, w


def test_synonyms_are_deliberately_not_merged():
    """`arterial` and `vascular` calcification stay two concepts. Merging them needs a
    synonym dictionary, which is a claim about the domain rather than a normalisation of
    surface form, and a wrong merge is invisible once made."""
    assert main._concept_key("arterial calcification") != main._concept_key("vascular calcification")
    assert main._concept_key("myopathy") != main._concept_key("myositis")


def test_the_merged_node_shows_the_commonest_spelling():
    """Three articles say "arterial calcification", one says the plural. The node must
    display the majority form, not whichever article happened to come first."""
    c = _c("outcome", "arterial calcifications")          # the odd one out, listed FIRST
    c2 = _c("outcome", "arterial calcification")
    rows = [_row(1, 2025, [c])] + [_row(i, 2025, [c2]) for i in (2, 3, 4)]
    g = main._build_concept_graph(rows, n_total=4)
    node = next(n for n in g["nodes"] if n["type"] == "outcome")
    assert node["count"] == 4, "all four articles are behind one concept"
    assert node["label"]["en"] == "arterial calcification"


def test_the_map_cache_version_moved_with_the_rule():
    """A cached map carries the old fragmented nodes, so the version has to move or users
    keep seeing the split. It must NOT force a re-extraction: the per-article concepts are
    reused, only the graph is rebuilt."""
    assert main.CONCEPTS_VERSION >= 2


# ── The full index: what the export and the narrowing read ───────────────────
def _wide(n=70, per=2):
    """`n` outcomes, each cited by `per` articles: more concepts than the map draws."""
    return [_row(100 + per * k + j, 2024, [_c("outcome", f"outcome {k:02d}")])
            for k in range(n) for j in range(per)]


def test_the_map_says_what_it_does_not_draw():
    """The map draws 60 nodes out of 70 concepts. The payload says so, and carries per
    type how many concepts are cited by how many articles, so the screen can state
    "14 of N" for any minimum the user picks."""
    g = main._build_concept_graph(_wide(), n_total=140)
    assert len(g["nodes"]) == 60 and g["max_nodes"] == 60
    assert g["concepts_total"] == 70 and g["min_count"] == 2          # 30 articles or more: 2
    assert g["concept_counts"] == {"outcome": {"2": 70}}


def test_the_index_carries_every_concept_with_every_article():
    rows = _wide()
    index = main.concept_index(rows)
    assert len(index) == 70
    entry = index[main.concept_index_key("outcome", "Outcome 69")]
    assert entry["articles"] == [238, 239] and entry["label"]["en"] == "outcome 69"
    # The map draws fewer, and the index does not care.
    drawn = {n["label"]["en"] for n in main._build_concept_graph(rows)["nodes"]}
    assert len(drawn) == 60 and set(e["label"]["en"] for e in index.values()) > drawn


def test_a_concept_is_found_under_any_spelling_the_index_folds():
    rows = [_row(1, 2024, [_c("outcome", "arterial calcifications")]),
            _row(2, 2024, [_c("outcome", "Arterial calcification")]),
            _row(3, 2024, [_c("place", "IT")])]
    sel = main.select_concepts(rows, concepts=[("outcome", "arterial calcification")])
    assert sel["ids"] == {1, 2} and sel["missing"] == []
    assert main.select_concepts(rows, concepts=[("place", "it")])["ids"] == {3}
    assert main.select_concepts(rows, concepts=[("outcome", "mortality")])["missing"] == ["outcome:mortality"]


def test_the_composed_selection_applies_only_the_users_filters():
    rows = _wide(5) + [_row(900, 2024, [_c("pathogen", "dengue virus")]),
                       _row(901, 2024, [_c("vector", "Aedes aegypti")]),
                       _row(902, 2024, [_c("vector", "Aedes aegypti")])]
    assert main.select_concepts(rows)["ids"] == {int(r["id"]) for r in rows}
    sel = main.select_concepts(rows, exclude_types={"outcome"}, min_count=2)
    assert sel["ids"] == {901, 902} and sel["n_concepts"] == 1
    assert "sans les types outcome" in sel["description"] and "au moins 2" in sel["description"]
    sel = main.select_concepts(rows, exclude_types={"outcome"}, exclude=[("vector", "aedes aegypti")])
    assert sel["ids"] == {900}
    import pytest
    with pytest.raises(ValueError):
        main.parse_concept_refs(["no colon here"])
    assert main.parse_concept_refs([" Pathogen : dengue virus ", ""]) == [("pathogen", "dengue virus")]
