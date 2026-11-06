"""The evidence gap map, its one gap rule, the concepts around a concept by lift, and the
synonyms a reviewer merges for one review (api/concept_gaps.py, api/concept_table.py).

The audit of 5 November 2026 (section 2, "Rethought") asked for an evidence gap map as the
concept section's main view, one gap definition for the map, the Evidence tab and the
living-review alert (defect 10: the alert fired on nearly every run), co-occurrence weighted
by lift with a minimum support (defect 5), every concept in a browser (defect 7) and synonym
merging per review. Pinned here, against a brute force over a small seeded corpus:

- every count of the gap map (axes, cells, study designs, papers of a cell) is the brute
  force's over the relevant papers, never an excluded, below-threshold or duplicate one;
- the gap map, the Evidence tab and the alert read the one rule (`is_gap`), with its text
  check; the alert fires when a new paper fills a gap, and not otherwise;
- the lift of each neighbour is P(A and B) / (P(A) P(B)), and the minimum support holds;
- a merge applies in every read of the scenario's concepts, and its undo restores them;
- the browser counts what the concept map counts, node for node.
"""
from __future__ import annotations

import inspect
import json
from collections import Counter

import pytest

pytest.importorskip("fastapi")

from api import alerts as AL
from api import concept_gaps as CG
from api import concept_table as CT
from api import digest as DG
from api import knowledge_graph as KG
from api import scenario_store as SS
from conftest import WRITE_HEADERS as KEY, app_client as _client, patch_app

SID = "usr-gap-map"
ABSTRACT = "A seeded abstract of a field study, long enough to count as one in the corpus."
OLD = "2026-01-01 00:00:00"


def _cj(*items: tuple[str, str]) -> str:
    return json.dumps({"v": 2, "concepts": [{"t": t, "en": en, "fr": en} for t, en in items]})


I, O = "intervention", "outcome"
#: id: (similarity, status, abstract, duplicate, concepts, design of the PICO)
DOCS = {
    1: (0.90, None, ABSTRACT, False, [(I, "bed nets"), (O, "malaria incidence")], "randomised controlled trial"),
    2: (0.85, None, ABSTRACT, False, [(I, "bed nets"), (O, "malaria incidence")], "prospective cohort"),
    3: (0.80, None, ABSTRACT, False, [(I, "bed nets"), (O, "mortality")], "randomized controlled trial"),
    4: (0.80, None, ABSTRACT, False, [(I, "bed nets")], "cohort"),
    5: (0.75, None, ABSTRACT, False, [(I, "larviciding"), (O, "malaria incidence")], None),
    6: (0.70, None, ABSTRACT, False, [(I, "larviciding"), (O, "malaria incidence")], "randomised controlled trial"),
    7: (0.70, None, ABSTRACT, False, [(I, "larviciding")], "retrospective cohort"),
    8: (0.65, None, ABSTRACT, False, [(O, "mortality")], "randomised controlled trial"),
    # Included by hand, without an abstract: relevant.
    9: (None, "included", None, False, [(O, "mortality")], None),
    10: (0.60, None, ABSTRACT, False, [(I, "vaccination"), (O, "anaemia")], None),
    14: (0.60, None, ABSTRACT, False, [(I, "ITN"), (O, "mortality")], None),
    15: (0.55, None, ABSTRACT, False, [(I, "bed nets"), (I, "ITN"), (O, "anaemia")], "cohort study"),
    # Each of these would fill the gap larviciding x mortality, and none may count.
    11: (0.20, None, ABSTRACT, False, [(I, "larviciding"), (O, "mortality")], None),        # below
    12: (0.95, "excluded", ABSTRACT, False, [(I, "larviciding"), (O, "mortality")], None),  # excluded
    13: (0.95, None, ABSTRACT, True, [(I, "larviciding"), (O, "mortality")], None),         # duplicate
}
RELEVANT = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 14, 15}
BASE = 98800


@pytest.fixture()
def corpus(db_conn, monkeypatch):
    patch_app(monkeypatch, "_maybe_autorerank", lambda sid: False)
    monkeypatch.setattr(CT, "_WALK", {"done": False, "after": 0})
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters)"
                    " VALUES (%s, 'Gap map', 'malaria', 'boolean', '{}')", (SID,))
        cur.execute("INSERT INTO scenario_settings (scenario_id, similarity_threshold) VALUES (%s, 0.45)", (SID,))
        for i, (sim, status, abstract, dup, concepts, design) in DOCS.items():
            cur.execute(
                "INSERT INTO literature_document (id, title, abstract, year, source, project_context,"
                " is_duplicate, concepts_json, pico_json)"
                " VALUES (%s, %s, %s, %s, 'pubmed', 'literev', %s, %s, %s)",
                (BASE + i, f"Paper {i}", abstract, 2020 + i % 4, dup, _cj(*concepts),
                 json.dumps({"study_design": design}) if design else None))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score,"
                        " screening_status, assigned_at) VALUES (%s, %s, %s, %s, %s)",
                        (SID, BASE + i, sim, status, OLD))
    yield db_conn


# ── The brute force: the same reading, in plain Python ───────────────────────
def _concepts_of(i: int, synonyms: dict | None = None) -> set[tuple[str, str]]:
    row = {"concepts_json": _cj(*DOCS[i][4]),
           "pico_json": {"study_design": DOCS[i][5]} if DOCS[i][5] else None}
    return {(t, k) for t, k, _lab, _own in KG.apply_synonyms(KG._article_concepts(row), synonyms)}


def _brute(synonyms: dict | None = None, relevant=RELEVANT):
    per = {i: _concepts_of(i, synonyms) for i in relevant}
    support = Counter(c for cs in per.values() for c in cs)
    pairs = Counter((r[1], c[1]) for cs in per.values() for r in cs for c in cs if r[0] == I and c[0] == O)
    designs: dict[tuple[str, str], Counter] = {}
    for cs in per.values():
        ds = [k for t, k in cs if t == "design"] or [""]
        for r in cs:
            for c in cs:
                if r[0] == I and c[0] == O:
                    designs.setdefault((r[1], c[1]), Counter()).update(ds)
    return per, support, pairs, designs


def _cells(body) -> dict[tuple[str, str], int]:
    return {(body["rows"][c["r"]]["key"], body["cols"][c["c"]]["key"]): c["n"] for c in body["cells"]}


def _gaps(body) -> set[tuple[str, str]]:
    return {(body["rows"][g["r"]]["key"], body["cols"][g["c"]]["key"]) for g in body["gaps"]}


# ── Pure ─────────────────────────────────────────────────────────────────────
def test_the_gap_rule_needs_two_documented_concepts_no_shared_paper_and_no_text():
    assert CG.is_gap(3, 3, 0)
    assert not CG.is_gap(2, 30, 0), "a concept of two papers documents nothing"
    assert not CG.is_gap(30, 30, 1), "one shared paper: not a gap"
    assert CG.is_gap(30, 30, 1, max_shared=1)
    assert not CG.is_gap(30, 30, 0, mentioned=1), "named together in a text: an index artefact"
    assert CG.is_gap(2, 2, 0, min_support=2)
    assert CG.expected_shared(4, 3, 12) == 1.0 and CG.expected_shared(4, 3, 0) is None
    assert CG.lift(2, 5, 4, 12) == 1.2 and CG.lift(1, 0, 4, 12) is None
    assert CG.default_gap_axes({"intervention": 3, "outcome": 4, "pathogen": 9}) == (I, O)
    assert CG.default_gap_axes({"exposure": 3, "outcome": 4, "pathogen": 9}) == ("exposure", O)
    assert CG.default_gap_axes({"pathogen": 9, "design": 20, "place": 5}) == ("pathogen", "place")
    assert CG.default_gap_axes({}) == ("", "")


def test_the_grid_says_what_it_does_not_draw():
    rows = [{"key": k, "label": {"en": k, "fr": k}, "n": n} for k, n in (("a", 9), ("b", 5), ("c", 4))]
    cols = [{"key": k, "label": {"en": k, "fr": k}, "n": n} for k, n in (("x", 9), ("y", 3), ("z", 1))]
    g = CG.grid_from_counts(rows, cols, {("a", "x"): 4}, rows_limit=2, cols_limit=2, n_relevant=20)
    assert [r["key"] for r in g["rows"]] == ["a", "b"] and g["rows_total"] == 3
    assert (g["rows_supported"], g["cols_supported"]) == (3, 2), "z has one paper"
    # Shown: (a,y), (b,x), (b,y); beyond the cut: (c,x), (c,y).
    assert {(g["rows"][x["r"]]["key"], g["cols"][x["c"]]["key"]) for x in g["gaps"]} == {
        ("a", "y"), ("b", "x"), ("b", "y")}
    assert g["gaps"][0]["expected"] == 2.25, "the most surprising gap first: 5 x 9 / 20"
    assert g["gaps_beyond"] == 2
    assert g["cells"] == [{"r": 0, "c": 0, "n": 4}]


def test_the_three_callers_read_the_one_rule():
    for fn in (CG.grid_from_counts, CG.gaps_filled, KG._build_concept_graph):
        assert "is_gap(" in inspect.getsource(fn), fn.__name__
    assert "gap_grid(" in inspect.getsource(DG.concept_matrix)
    assert "grid_from_counts(" in inspect.getsource(DG.build_matrix)
    assert "gaps_filled(" in inspect.getsource(AL.change_signals)
    assert "_known_concept_labels" not in dir(AL), "the alert no longer compares with the drawn map"


# ── With a database ──────────────────────────────────────────────────────────
def test_the_gap_map_counts_what_a_brute_force_counts(corpus):
    _per, support, pairs, designs = _brute()
    body = _client().get(f"/user-scenarios/{SID}/gap-map").json()
    assert (body["row_type"], body["col_type"]) == (I, O)
    assert body["n_relevant"] == len(RELEVANT)
    assert {r["key"]: r["n"] for r in body["rows"]} == {k: n for (t, k), n in support.items() if t == I}
    assert {c["key"]: c["n"] for c in body["cols"]} == {k: n for (t, k), n in support.items() if t == O}
    assert _cells(body) == dict(pairs)
    # The axes, most carried first.
    assert [r["key"] for r in body["rows"]] == ["bed net", "larviciding", "itn", "vaccination"]
    # Each cell's mix of study designs is its papers'.
    for cell in body["cells"]:
        key = (body["rows"][cell["r"]]["key"], body["cols"][cell["c"]]["key"])
        assert {d["key"]: d["n"] for d in cell["designs"]} == dict(designs[key]), key
    assert {d["key"] for d in body["designs"]} == {"randomised trial", "cohort study", ""}
    # One gap: larviciding x mortality, though three non-relevant papers pair them.
    assert _gaps(body) == {("larviciding", "mortality")}
    assert body["gaps"][0]["expected"] == round(3 * 4 / len(RELEVANT), 2)
    assert body["rule"] == {"min_support": 3, "max_shared": 0} and body["text_checked"] is True
    # The axes cut, and said.
    cut = _client().get(f"/user-scenarios/{SID}/gap-map?rows_limit=1&cols_limit=1").json()
    assert len(cut["rows"]) == 1 and cut["rows_total"] == 4 and cut["cols_total"] == 3
    assert cut["gaps"] == [] and cut["gaps_beyond"] == 1
    # The papers of a cell, all of them, with their design.
    c = _client()
    got = c.get(f"/user-scenarios/{SID}/gap-map/papers?row=intervention:bed%20nets&col=outcome:malaria%20incidence").json()
    assert got["n"] == 2 and {p["id"] for p in got["papers"]} == {BASE + 1, BASE + 2}
    assert {p["design"]["en"] for p in got["papers"]} == {"randomised trial", "cohort study"}
    page = c.get(f"/user-scenarios/{SID}/gap-map/papers?row=intervention:bed%20nets"
                 "&col=outcome:malaria%20incidence&limit=1&offset=1").json()
    assert page["n"] == 2 and len(page["papers"]) == 1
    empty = c.get(f"/user-scenarios/{SID}/gap-map/papers?row=intervention:larviciding&col=outcome:mortality").json()
    assert empty["n"] == 0 and empty["papers"] == []
    # Other axes, a lower support, refusals.
    swapped = c.get(f"/user-scenarios/{SID}/gap-map?rows=outcome&cols=intervention&min_support=1").json()
    assert ("anaemia", "larviciding") in _gaps(swapped)
    assert c.get(f"/user-scenarios/{SID}/gap-map?rows=planet").status_code == 422
    assert c.get(f"/user-scenarios/{SID}/gap-map?rows_limit=61").status_code == 422
    assert c.get("/user-scenarios/usr-nobody/gap-map").status_code == 404
    assert c.get(f"/user-scenarios/{SID}/gap-map/papers?row=bed%20nets&col=outcome:mortality").status_code == 400


def test_the_evidence_tab_and_the_gap_map_call_the_same_cells_gaps(corpus):
    body = _client().get(f"/user-scenarios/{SID}/gap-map").json()
    tab = _client().get(f"/user-scenarios/{SID}/evidence-gaps").json()
    assert (tab["row_type"], tab["col_type"]) == (I, O)
    assert {(g["row"], g["col"]) for g in tab["gaps"]} == {("larviciding", "mortality")} == _gaps(body)
    assert {r["label"]: r["n"] for r in tab["rows"]} == {r["label"]["en"]: r["n"] for r in body["rows"]}
    # An empty cell is not a gap by itself: vaccination has one paper.
    cells = {(x["row"], x["col"]): x["n"] for x in tab["cells"]}
    assert cells[("vaccination", "mortality")] == 0 and ("vaccination", "mortality") not in {
        (g["row"], g["col"]) for g in tab["gaps"]}


def test_a_gap_named_in_a_text_is_an_artefact_of_the_index(corpus):
    with corpus.cursor() as cur:
        cur.execute("UPDATE literature_document SET abstract = %s WHERE id = %s",
                    ("Larviciding campaigns and their effect on mortality in the district, a field study.", BASE + 5))
    body = _client().get(f"/user-scenarios/{SID}/gap-map").json()
    assert body["gaps"] == []
    art = body["index_artefacts"]
    assert len(art) == 1 and art[0]["mentioned"] == 1
    assert (body["rows"][art[0]["r"]]["key"], body["cols"][art[0]["c"]]["key"]) == ("larviciding", "mortality")
    tab = _client().get(f"/user-scenarios/{SID}/evidence-gaps").json()
    assert tab["gaps"] == [] and tab["index_artefacts"][0]["row"] == "larviciding"


def test_the_company_of_a_concept_is_weighted_by_lift_with_a_minimum_support(corpus):
    per, support, _pairs, _designs = _brute()
    n = len(RELEVANT)
    a = (I, "bed net")
    shared = Counter(c for cs in per.values() if a in cs for c in cs if c != a)
    c = _client()
    every = c.get(f"/user-scenarios/{SID}/concepts/cooccurring?concept=intervention:bed%20nets&min_support=1").json()
    assert every["concept"]["n"] == support[a] == 5 and every["n_relevant"] == n
    got = {(x["type"], x["key"]): (x["n_ab"], x["n"], x["lift"]) for x in every["neighbours"]}
    assert got == {k: (v, support[k], round(v * n / (support[a] * support[k]), 3)) for k, v in shared.items()}
    lifts = [x["lift"] for x in every["neighbours"]]
    assert lifts == sorted(lifts, reverse=True), "highest lift first"
    # The default floor: three shared papers. Only the cohort design passes (3 of bed nets' 5).
    floor = c.get(f"/user-scenarios/{SID}/concepts/cooccurring?concept=intervention:bed%20nets").json()
    assert floor["min_support"] == 3
    assert [(x["key"], x["n_ab"]) for x in floor["neighbours"]] == [("cohort study", 3)]
    assert floor["neighbours"][0]["lift"] == round(3 * n / (5 * support[("design", "cohort study")]), 3)
    assert floor["below_support"] == len(shared) - 1
    assert c.get(f"/user-scenarios/{SID}/concepts/cooccurring?concept=nets").status_code == 400


def test_a_merge_applies_in_every_read_and_its_undo_restores_them(corpus):
    c = _client()
    syn = {(I, "itn"): "bed net"}
    _per, support, pairs, _d = _brute(syn)
    assert c.post(f"/user-scenarios/{SID}/concept-synonyms",
                  json={"type": I, "source": "ITN", "target": "bed nets"}).status_code == 401
    r = c.post(f"/user-scenarios/{SID}/concept-synonyms", headers=KEY,
               json={"type": I, "source": "ITN", "target": "Bed Nets"})
    assert r.status_code == 200, r.text
    assert [(s["type"], s["from_key"], s["to_key"], s["from_label"]) for s in r.json()["synonyms"]] == [
        (I, "itn", "bed net", "ITN")]
    assert r.json()["synonyms"][0]["created_by"] == "master"
    # The concepts route (the Corpus tab's filter and the browser): one concept, counted once
    # for the paper that carries both spellings.
    listed = c.get(f"/user-scenarios/{SID}/concepts?type=intervention").json()
    by = {x["key"]: x for x in listed["concepts"]}
    assert "itn" not in by and by["bed net"]["n"] == support[(I, "bed net")] == 6
    assert by["bed net"]["merged"] == ["itn"] and by["bed net"]["label"]["en"] == "bed nets"
    assert [x["key"] for x in c.get(f"/user-scenarios/{SID}/concepts?q=itn").json()["concepts"]] == ["bed net"]
    # The gap map and the Evidence tab.
    body = c.get(f"/user-scenarios/{SID}/gap-map").json()
    assert _cells(body) == dict(pairs) and "itn" not in {r["key"] for r in body["rows"]}
    tab = c.get(f"/user-scenarios/{SID}/evidence-gaps").json()
    assert {x["label"]: x["n"] for x in tab["rows"]}["bed nets"] == 6
    # The corpus concept filter, by either spelling, and the bulk exclusion's count.
    ids = {a["id"] for a in c.get(f"/user-scenarios/{SID}/corpus?concepts=intervention:ITN&relevant_only=true").json()["articles"]}
    assert ids == {BASE + i for i in (1, 2, 3, 4, 14, 15)}
    both = c.get(f"/user-scenarios/{SID}/corpus?concepts=intervention:ITN%7Coutcome:anaemia&concept_mode=all").json()
    assert {a["id"] for a in both["articles"]} == {BASE + 15}
    assert c.get(f"/user-scenarios/{SID}/bulk-exclusions/preview?concepts=intervention:ITN").json()["matching"] == 6
    # The concept map (its cache dropped by the merge), its export and its narrowing.
    graph = c.get(f"/user-scenarios/{SID}/concept-graph").json()
    nodes = {(n["type"], n["label"]["en"]): n["count"] for n in graph["nodes"]}
    assert nodes[(I, "bed nets")] == 6 and (I, "ITN") not in nodes
    rows, _n = KG._concept_rows(SID)
    sel = KG.select_concepts(rows, concepts=[(I, "ITN")], synonyms=CT.scenario_synonyms(SID))
    assert sel["ids"] == {BASE + i for i in (1, 2, 3, 4, 14, 15)}
    # A merge the other way round would loop: refused. A concept into itself: refused.
    assert c.post(f"/user-scenarios/{SID}/concept-synonyms", headers=KEY,
                  json={"type": I, "source": "bed nets", "target": "ITN"}).status_code == 409
    assert c.post(f"/user-scenarios/{SID}/concept-synonyms", headers=KEY,
                  json={"type": I, "source": "bed nets", "target": "Bed nets"}).status_code == 422
    # Kept flat: bed nets into vaccination takes ITN along.
    r = c.post(f"/user-scenarios/{SID}/concept-synonyms", headers=KEY,
               json={"type": I, "source": "bed nets", "target": "vaccination"})
    assert {(s["from_key"], s["to_key"]) for s in r.json()["synonyms"]} == {("itn", "vaccination"),
                                                                            ("bed net", "vaccination")}
    assert c.delete(f"/user-scenarios/{SID}/concept-synonyms?type=intervention&source=bed%20nets",
                    headers=KEY).status_code == 200
    # Undone: every read counts the spellings apart again.
    assert c.delete(f"/user-scenarios/{SID}/concept-synonyms?type=intervention&source=ITN").status_code == 401
    r = c.delete(f"/user-scenarios/{SID}/concept-synonyms?type=intervention&source=ITN", headers=KEY)
    assert r.status_code == 200 and r.json()["synonyms"] == []
    assert c.delete(f"/user-scenarios/{SID}/concept-synonyms?type=intervention&source=ITN",
                    headers=KEY).status_code == 404
    _per, support, pairs, _d = _brute()
    by = {x["key"]: x["n"] for x in c.get(f"/user-scenarios/{SID}/concepts?type=intervention").json()["concepts"]}
    assert by == {"bed net": 5, "larviciding": 3, "itn": 2, "vaccination": 1}
    assert _cells(c.get(f"/user-scenarios/{SID}/gap-map").json()) == dict(pairs)
    graph = c.get(f"/user-scenarios/{SID}/concept-graph").json()
    assert {(n["type"], n["label"]["en"]): n["count"] for n in graph["nodes"]}[(I, "ITN")] == 2


def test_a_copy_takes_the_merges_only_with_the_decisions(corpus):
    from api.core import engine
    assert SS.SCENARIO_COPY_PLAN["scenario_concept_synonyms"] == "decisions"
    CT.merge_concepts(SID, I, "ITN", "bed nets", by="master")
    with engine.begin() as conn:
        SS.copy_scenario_children(conn, SID, "usr-gap-map-plain", decisions=False)
        SS.copy_scenario_children(conn, SID, "usr-gap-map-work", decisions=True)
    assert CT.scenario_synonyms("usr-gap-map-plain") == {}
    assert CT.scenario_synonyms("usr-gap-map-work") == {(I, "itn"): "bed net"}


def test_the_browser_counts_what_the_map_counts(corpus):
    c = _client()
    for syn in ({}, {(I, "itn"): "bed net"}):
        if syn:
            CT.merge_concepts(SID, I, "ITN", "bed nets")
        listed = c.get(f"/user-scenarios/{SID}/concepts?limit=500&years=true").json()
        counts = {(x["type"], x["key"]): x["n"] for x in listed["concepts"]}
        rows, n_total = KG._concept_rows(SID)
        graph = KG._build_concept_graph(rows, n_total=n_total, synonyms=CT.scenario_synonyms(SID))
        for node in graph["nodes"]:
            key = KG.concept_index_key(node["type"], node["label"]["en"])
            assert counts[(key[0], CT.resolve_key(syn, *key))] == node["count"], node
        index = KG.concept_index(rows, CT.scenario_synonyms(SID))
        assert counts == {k: len(e["articles"]) for k, e in index.items()}
        assert listed["total"] == len(index)
        # The trend: each concept's relevant papers per year, and the year of every one of them.
        per, _s, _p, _d = _brute(syn)
        for x in listed["concepts"]:
            years = Counter(str(2020 + i % 4) for i, cs in per.items() if (x["type"], x["key"]) in cs)
            assert x["years"] == dict(years), x["key"]
        assert sum(listed["relevant_by_year"].values()) == len(RELEVANT)
    # Every concept, by pages.
    first = c.get(f"/user-scenarios/{SID}/concepts?limit=3").json()
    second = c.get(f"/user-scenarios/{SID}/concepts?limit=3&offset=3").json()
    assert second["offset"] == 3 and not {x["key"] for x in first["concepts"]} & {x["key"] for x in second["concepts"]}


def test_the_alert_fires_when_a_new_paper_fills_a_gap_and_not_otherwise(corpus):
    since = "2026-06-01 00:00:00"
    with corpus.cursor() as cur:
        for i, concepts in ((16, [(I, "bed nets"), (O, "malaria incidence")]),):
            cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, project_context,"
                        " concepts_json) VALUES (%s, %s, %s, 2026, 'pubmed', 'literev', %s)",
                        (BASE + i, f"Paper {i}", ABSTRACT, _cj(*concepts)))
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                        " VALUES (%s, %s, 0.9)", (SID, BASE + i))
    out = AL.change_signals(SID, since, 0.45)
    assert out["new_relevant"] == 1
    assert "gaps_filled" not in {s["code"] for s in out["signals"]}, "a known pair fills no gap"
    with corpus.cursor() as cur:
        cur.execute("INSERT INTO literature_document (id, title, abstract, year, source, project_context,"
                    " concepts_json) VALUES (%s, 'Paper 17', %s, 2026, 'pubmed', 'literev', %s)",
                    (BASE + 17, ABSTRACT, _cj((I, "larviciding"), (O, "mortality"))))
        cur.execute("INSERT INTO article_scenarios (scenario_id, document_id, similarity_score)"
                    " VALUES (%s, %s, 0.9)", (SID, BASE + 17))
    out = AL.change_signals(SID, since, 0.45)
    signal = next(s for s in out["signals"] if s["code"] == "gaps_filled")
    assert signal["n"] == 1 and signal["detail"] == "larviciding × mortality" and signal["tab"] == "concepts"
    # A first digest: every paper is new, nothing was a gap before.
    assert "gaps_filled" not in {s["code"] for s in AL.change_signals(SID, None, 0.45)["signals"]}
