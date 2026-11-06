"""The evidence gap map of a scenario, the one rule that says what a gap is, and the concepts
that keep company with one concept, weighted by lift.

What a systematic reviewer asks of a concept map (audit of 5 November 2026, section 2,
"Rethought"): how many relevant studies, of which design, link each intervention (or
exposure) to each outcome; which papers sit behind each cell; where the empty cells are.
Everything here is SQL over the concept table (api/concept_table.py) and the scenario's
relevant gate, over EVERY relevant paper, with the scenario's synonyms: no sampling, no model.

The gap rule, once (`is_gap`)
-----------------------------
The concept map, the Evidence tab and the living-review alert each had their own idea of a
gap: the map took its few drawn concepts with two papers each, the Evidence tab every empty
cell of its grid (a concept carried by one paper made a row of gaps), and the alert called
"new" any concept absent from the sixty the map drew, so it fired on nearly every run. They
read this one rule now:

    two concepts are a GAP when each is carried by at least GAP_MIN_SUPPORT relevant papers,
    at most GAP_MAX_SHARED relevant papers carry both, and no relevant paper's title or
    abstract names both of them (`mentioned`).

Why each clause. The support: an empty cell between two concepts with one paper each says
nothing (independence would put the expected number of shared papers far below one), and
the screen should not paint it as a finding. The shared count: zero by default, the plain
"nobody studied them together". The text: the index holds a few concepts per paper
(`CONCEPTS_PER_ARTICLE_MAX`), so two papers can study A and B without both entering the
index; when a title or abstract names both, the empty cell is a gap of the index, not of the
literature (`_mentions_both` of the concept map did this check; `mentioned_together` does it
in SQL, in one pass over the relevant papers, for the candidate gaps of the grid shown).
Each gap carries `expected`, the papers independence would predict (n_a x n_b / N), and the
gaps are ranked by it: the most surprising first.
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Query
from sqlalchemy import text

from .concept_table import (BEST_LABEL_SQL, concept_filter_sql, concept_frame_sql, concept_label,
                            ensure_scenario_concepts, parse_concept_param, resolve_key, scenario_synonyms)
from .core import app, engine, logger
from .knowledge_graph import CONCEPT_TYPES, concept_index_key
from .scenario_store import (_get_scenario_threshold, _get_user_scenario_or_404, relevance_order_sql,
                             relevant_gate_sql)

#: A concept is well documented, for the gap rule, from this many relevant papers.
GAP_MIN_SUPPORT = 3
#: A pair is empty, for the gap rule, up to this many relevant papers carrying both.
GAP_MAX_SHARED = 0
#: The axes a gap map draws when the reviewer names none: the first pair present.
GAP_DEFAULT_AXES = (("intervention", "outcome"), ("exposure", "outcome"))
#: Concepts per axis: drawn by default, and at most (the payload's bound; "show more" walks
#: up to it, and the screen says how many it does not draw).
GAP_AXIS_DEFAULT = 12
GAP_AXIS_MAX = 60
#: The distinct labels the text check reads in one pass at most; beyond, it is not run and
#: the answer says so (`text_checked`).
GAP_TEXT_LABELS_MAX = 240
#: Papers a cell lists in one page.
CELL_PAPERS_DEFAULT = 50
CELL_PAPERS_MAX = 500
#: Co-occurrence around one concept: the papers a neighbour must share with it to be listed.
LIFT_MIN_SUPPORT = 3
LIFT_LIMIT_MAX = 200
#: The concept type a cell reads its mix of study designs from.
DESIGN_TYPE = "design"


# ── The rule, and the two numbers that go with it (pure) ─────────────────────
def is_gap(n_a: int, n_b: int, n_ab: int, *, mentioned: int = 0,
           min_support: int = GAP_MIN_SUPPORT, max_shared: int = GAP_MAX_SHARED) -> bool:
    """THE gap rule of the application (module docstring): `n_a` and `n_b` relevant papers
    carry each concept, `n_ab` carry both, `mentioned` name both in their title or abstract.
    Read by the gap map, the Evidence tab's matrix (api/digest.py), the living-review alert
    (`gaps_filled`) and the concept map's gap list. Pure."""
    floor = max(1, int(min_support))
    return (int(n_a) >= floor and int(n_b) >= floor and int(n_ab) <= max(0, int(max_shared))
            and int(mentioned or 0) == 0)


def expected_shared(n_a: int, n_b: int, n: int | None) -> float | None:
    """The papers carrying both concepts if they were independent: n_a x n_b / N. Pure."""
    return round(n_a * n_b / n, 2) if n else None


def lift(n_ab: int, n_a: int, n_b: int, n: int) -> float | None:
    """P(A and B) / (P(A) P(B)) over the N relevant papers: above 1, the two concepts meet
    more often than their frequencies alone would make them; raw counts mostly measure
    frequency (audit, defect 5). Pure."""
    if not (n and n_a and n_b):
        return None
    return round(n_ab * n / (n_a * n_b), 3)


def default_gap_axes(type_papers: dict[str, int]) -> tuple[str, str]:
    """The axes of a gap map nobody chose: intervention x outcome, else exposure x outcome,
    else the two types carried by the most papers (the design apart: it is each cell's mix).
    ("", "") without any concept. Pure."""
    for r, c in GAP_DEFAULT_AXES:
        if type_papers.get(r) and type_papers.get(c):
            return r, c
    ranked = [t for t, n in sorted(type_papers.items(), key=lambda kv: (-kv[1], kv[0]))
              if n and t != DESIGN_TYPE]
    if not ranked:
        return "", ""
    return ranked[0], (ranked[1] if len(ranked) > 1 else ranked[0])


def grid_from_counts(rows_all: list[dict], cols_all: list[dict], pairs: dict[tuple[str, str], int], *,
                     rows_limit: int = GAP_AXIS_DEFAULT, cols_limit: int = GAP_AXIS_DEFAULT,
                     min_support: int = GAP_MIN_SUPPORT, max_shared: int = GAP_MAX_SHARED,
                     n_relevant: int | None = None,
                     mentioned: dict[tuple[str, str], int] | None = None) -> dict[str, Any]:
    """The grid of a gap map from its counts. Pure.

    `rows_all` / `cols_all`: every concept of each axis, {key, label, n} (n: the relevant
    papers carrying it), most carried first; `pairs`: {(row key, col key): papers carrying
    both}, the empty pairs absent. The axes are cut to their first `rows_limit` and
    `cols_limit` concepts, and the grid says how many it leaves out (`rows_total`).

    `gaps`: the cells of the shown grid that `is_gap` calls gaps, `mentioned` being the text
    check of those cells (absent: not yet checked, so `candidates` lists what to check);
    `index_artefacts`: the empty cells the text names together; `gaps_beyond`: the pairs
    outside the shown grid that the rule, before its text check, would call gaps."""
    rows, cols = rows_all[:max(0, rows_limit)], cols_all[:max(0, cols_limit)]
    floor = max(1, int(min_support))
    cells, candidates, gaps, artefacts = [], [], [], []
    for i, r in enumerate(rows):
        for j, c in enumerate(cols):
            n = int(pairs.get((r["key"], c["key"]), 0))
            if n:
                cells.append({"r": i, "c": j, "n": n})
            if not is_gap(r["n"], c["n"], n, min_support=floor, max_shared=max_shared):
                continue
            candidates.append((i, j))
            m = int((mentioned or {}).get((r["key"], c["key"]), 0))
            if m:
                artefacts.append({"r": i, "c": j, "mentioned": m})
            else:
                gaps.append({"r": i, "c": j, "expected": expected_shared(r["n"], c["n"], n_relevant)})
    gaps.sort(key=lambda g: (-(g["expected"] or 0), g["r"], g["c"]))
    rows_ok = [r for r in rows_all if r["n"] >= floor]
    cols_ok = [c for c in cols_all if c["n"] >= floor]
    ok_r, ok_c = {r["key"] for r in rows_ok}, {c["key"] for c in cols_ok}
    filled = sum(1 for (rk, ck), n in pairs.items() if rk in ok_r and ck in ok_c and n > max(0, int(max_shared)))
    every = len(rows_ok) * len(cols_ok) - filled
    return {
        "rows": rows, "cols": cols, "rows_total": len(rows_all), "cols_total": len(cols_all),
        "rows_supported": len(rows_ok), "cols_supported": len(cols_ok),
        "cells": cells, "candidates": candidates, "gaps": gaps, "index_artefacts": artefacts,
        "gaps_beyond": max(0, every - len(candidates)),
    }


# ── The counts, in SQL over every relevant paper ─────────────────────────────
def _types_sql(types: list[str]) -> tuple[str, dict[str, Any]]:
    return "AND dc.type = ANY(CAST(:gtypes AS text[]))", {"gtypes": sorted(set(types))}


def type_counts(conn, scenario_id: str, thr: float) -> dict[str, dict[str, int]]:
    """{type: {concepts, papers}}: how many concepts of each type the relevant papers carry,
    and how many relevant papers carry one."""
    rows = conn.execute(text(f"""
        WITH {concept_frame_sql()}
        SELECT type, COUNT(DISTINCT ckey) AS concepts, COUNT(DISTINCT document_id) AS papers
        FROM c GROUP BY type
    """), {"sid": scenario_id, "thr": thr}).mappings().all()
    return {r["type"]: {"concepts": int(r["concepts"]), "papers": int(r["papers"])} for r in rows}


def axis_supports(conn, scenario_id: str, thr: float, types: list[str]) -> dict[str, list[dict]]:
    """{type: [{key, label, n}]}: every concept of these types with the relevant papers
    carrying it (`n`), most carried first, then by label: the axes of a gap map, before any
    cut."""
    type_sql, params = _types_sql(types)
    rows = conn.execute(text(f"""
        WITH {concept_frame_sql(type_sql)},
        per AS (SELECT type, ckey, COUNT(DISTINCT document_id) AS n FROM c GROUP BY type, ckey),
        {BEST_LABEL_SQL}
        SELECT p.type, p.ckey AS axis_key, CAST(p.n AS INTEGER) AS n, b.label_en, b.label_fr
        FROM per p JOIN best b ON b.type = p.type AND b.ckey = p.ckey
    """), {"sid": scenario_id, "thr": thr, **params}).mappings().all()
    out: dict[str, list[dict]] = {t: [] for t in types}
    for r in rows:
        out.setdefault(r["type"], []).append({"key": r["axis_key"], "label": concept_label(r), "n": int(r["n"])})
    for items in out.values():
        items.sort(key=lambda x: (-x["n"], x["label"]["en"], x["key"]))
    return out


def pair_counts(conn, scenario_id: str, thr: float, row_type: str, col_type: str) -> dict[tuple[str, str], int]:
    """{(row key, col key): relevant papers carrying both}, for every pair one paper at
    least carries."""
    type_sql, params = _types_sql([row_type, col_type])
    rows = conn.execute(text(f"""
        WITH {concept_frame_sql(type_sql)},
        cd AS (SELECT DISTINCT document_id, type, ckey FROM c)
        SELECT r.ckey AS row_key, k.ckey AS col_key, COUNT(*) AS n
        FROM cd r JOIN cd k ON k.document_id = r.document_id
        WHERE r.type = :rt AND k.type = :ct
        GROUP BY r.ckey, k.ckey
    """), {"sid": scenario_id, "thr": thr, "rt": row_type, "ct": col_type, **params}).all()
    return {(str(rk), str(ck)): int(n) for rk, ck, n in rows}


def design_mix(conn, scenario_id: str, thr: float, row_type: str, col_type: str,
               row_keys: list[str], col_keys: list[str]) -> dict[tuple[str, str], dict[str, int]]:
    """{(row key, col key): {design key: papers}} over the cells of these keys: the study
    designs of the papers behind each cell, "" for a paper without a known design. A paper
    carries one design as a rule (its structured fields); one carrying two counts in both."""
    if not row_keys or not col_keys:
        return {}
    type_sql, params = _types_sql([row_type, col_type, DESIGN_TYPE])
    rows = conn.execute(text(f"""
        WITH {concept_frame_sql(type_sql)},
        cd AS (SELECT DISTINCT document_id, type, ckey FROM c),
        cell AS (
            SELECT r.ckey AS rk, k.ckey AS ck, r.document_id
            FROM cd r JOIN cd k ON k.document_id = r.document_id
            WHERE r.type = :rt AND k.type = :ct
              AND r.ckey = ANY(CAST(:rkeys AS text[])) AND k.ckey = ANY(CAST(:ckeys AS text[]))
        )
        SELECT cell.rk, cell.ck, COALESCE(dz.ckey, '') AS design, COUNT(DISTINCT cell.document_id) AS n
        FROM cell LEFT JOIN cd dz ON dz.document_id = cell.document_id AND dz.type = :dt
        GROUP BY cell.rk, cell.ck, COALESCE(dz.ckey, '')
    """), {"sid": scenario_id, "thr": thr, "rt": row_type, "ct": col_type, "dt": DESIGN_TYPE,
           "rkeys": list(row_keys), "ckeys": list(col_keys), **params}).all()
    out: dict[tuple[str, str], dict[str, int]] = {}
    for rk, ck, design, n in rows:
        out.setdefault((str(rk), str(ck)), {})[str(design)] = int(n)
    return out


def _check_labels(label: dict) -> list[str]:
    """The spellings the text check looks for: the English and French labels longer than
    three characters, lowercased (as `_mentions_both` of the concept map)."""
    return sorted({str(v).lower() for v in (label.get("en"), label.get("fr")) if v and len(str(v)) > 3})


def mentioned_together(conn, scenario_id: str, thr: float, pairs: list[tuple[dict, dict]],
                       exclude_ids: list[int] | None = None) -> list[int] | None:
    """For each (label of A, label of B), how many relevant papers name both in their title
    or abstract: the text check of the gap rule. One pass over the relevant papers, one
    `position` per distinct spelling. None when there are more than GAP_TEXT_LABELS_MAX
    spellings to look for (the check is not run, and the caller says so). `exclude_ids`:
    papers left out of the check (the alert's new arrivals)."""
    if not pairs:
        return []
    spellings = sorted({s for a, b in pairs for s in _check_labels(a) + _check_labels(b)})
    if len(spellings) > GAP_TEXT_LABELS_MAX:
        return None
    if not spellings:
        return [0] * len(pairs)
    index = {s: i for i, s in enumerate(spellings)}
    params: dict[str, Any] = {"sid": scenario_id, "thr": thr, "excl": [int(i) for i in (exclude_ids or [])]}
    hits = []
    for s, i in index.items():
        params[f"s{i}"] = s
        hits.append(f"position(CAST(:s{i} AS text) IN x.hay) > 0")
    gate = relevant_gate_sql("d", "ars", ":thr")
    found: dict[str, set[int]] = {s: set() for s in spellings}
    for row in conn.execute(text(f"""
        SELECT x.id, ARRAY[{', '.join(hits)}] AS hit
        FROM (
            SELECT d.id, lower(COALESCE(d.title, '') || ' ' || COALESCE(d.abstract, '')) AS hay
            FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {gate}
              AND d.id <> ALL(CAST(:excl AS bigint[]))
        ) x
        WHERE {' OR '.join(hits)}
    """), params).all():
        for s, i in index.items():
            if row[1][i]:
                found[s].add(int(row[0]))
    out = []
    for a, b in pairs:
        docs_a = set().union(*(found[s] for s in _check_labels(a))) if _check_labels(a) else set()
        docs_b = set().union(*(found[s] for s in _check_labels(b))) if _check_labels(b) else set()
        out.append(len(docs_a & docs_b))
    return out


def gap_grid(conn, scenario_id: str, thr: float, row_type: str, col_type: str, *,
             rows_limit: int = GAP_AXIS_DEFAULT, cols_limit: int = GAP_AXIS_DEFAULT,
             min_support: int = GAP_MIN_SUPPORT, max_shared: int = GAP_MAX_SHARED,
             n_relevant: int | None = None) -> dict[str, Any]:
    """The gap map's grid of two concept types, counted over every relevant paper, its gaps
    checked against the text: the axes (one statement), the pairs (one), the text check of
    the candidate gaps of the shown grid (one, none without a candidate). The Evidence tab's
    matrix reads it too (api/digest.py)."""
    axes = axis_supports(conn, scenario_id, thr, [row_type, col_type])
    pairs = pair_counts(conn, scenario_id, thr, row_type, col_type)
    rows_all, cols_all = axes.get(row_type, []), axes.get(col_type, [])
    kw = dict(rows_limit=rows_limit, cols_limit=cols_limit, min_support=min_support,
              max_shared=max_shared, n_relevant=n_relevant)
    first = grid_from_counts(rows_all, cols_all, pairs, **kw)
    cand = [(first["rows"][i], first["cols"][j]) for i, j in first["candidates"]]
    counts = mentioned_together(conn, scenario_id, thr, [(r["label"], c["label"]) for r, c in cand])
    if counts is None:
        grid = first
        grid["text_checked"] = False
    else:
        mentioned = {(r["key"], c["key"]): m for (r, c), m in zip(cand, counts, strict=True)}
        grid = grid_from_counts(rows_all, cols_all, pairs, mentioned=mentioned, **kw)
        grid["text_checked"] = True
    grid["pairs_observed"] = len(pairs)
    return grid


# ── The gap map ──────────────────────────────────────────────────────────────
def _check_type(name: str, value: str | None) -> None:
    if value is not None and value not in CONCEPT_TYPES:
        raise HTTPException(status_code=422, detail=f"{name} must be one of {', '.join(CONCEPT_TYPES)}")


def _n_relevant(conn, scenario_id: str, thr: float) -> int:
    return int(conn.execute(text(f"""
        SELECT COUNT(*) FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
        WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
    """), {"sid": scenario_id, "thr": thr}).scalar() or 0)


def gap_map(scenario_id: str, row_type: str | None = None, col_type: str | None = None, *,
            rows_limit: int = GAP_AXIS_DEFAULT, cols_limit: int = GAP_AXIS_DEFAULT,
            min_support: int = GAP_MIN_SUPPORT, threshold: float | None = None) -> dict[str, Any]:
    """The evidence gap map of a scenario: two concept types as axes (the reviewer's, else
    `default_gap_axes`), each cell the relevant papers carrying both concepts with their mix
    of study designs, and the gaps of the shown grid by the one rule (`is_gap`). Every count
    is over every relevant paper, after the scenario's synonyms; only the axes are cut, to
    their first `rows_limit` / `cols_limit` concepts, and the answer says how many it leaves
    out (`rows_total`, `cols_total`, `gaps_beyond`)."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    state = ensure_scenario_concepts(scenario_id, thr)
    rows_limit = max(1, min(int(rows_limit), GAP_AXIS_MAX))
    cols_limit = max(1, min(int(cols_limit), GAP_AXIS_MAX))
    floor = max(1, int(min_support))
    with engine.connect() as conn:
        n_relevant = _n_relevant(conn, scenario_id, thr)
        types = type_counts(conn, scenario_id, thr)
        default_r, default_c = default_gap_axes({t: v["papers"] for t, v in types.items()})
        rt, ct = row_type or default_r, col_type or default_c
        out: dict[str, Any] = {
            "scenario_id": scenario_id, "threshold": thr, "n_relevant": n_relevant,
            "row_type": rt, "col_type": ct,
            "types": [{"type": t, **v} for t, v in sorted(types.items(), key=lambda kv: (-kv[1]["papers"], kv[0]))],
            "rule": {"min_support": floor, "max_shared": GAP_MAX_SHARED},
            "rows": [], "cols": [], "rows_total": 0, "cols_total": 0, "rows_supported": 0,
            "cols_supported": 0, "cells": [], "gaps": [], "index_artefacts": [], "gaps_beyond": 0,
            "designs": [], "text_checked": True,
            "pending": state["pending"], "pending_relevant": state["pending_relevant"],
        }
        if not rt or not ct:
            return out
        grid = gap_grid(conn, scenario_id, thr, rt, ct, rows_limit=rows_limit, cols_limit=cols_limit,
                        min_support=floor, n_relevant=n_relevant)
        mix = design_mix(conn, scenario_id, thr, rt, ct, [r["key"] for r in grid["rows"]],
                         [c["key"] for c in grid["cols"]])
        design_labels = {d["key"]: d for d in axis_supports(conn, scenario_id, thr, [DESIGN_TYPE]).get(DESIGN_TYPE, [])}
    used: dict[str, int] = {}
    for cell in grid["cells"]:
        key = (grid["rows"][cell["r"]]["key"], grid["cols"][cell["c"]]["key"])
        designs = sorted(mix.get(key, {}).items(), key=lambda kv: (-kv[1], kv[0]))
        cell["designs"] = [{"key": k, "n": n} for k, n in designs]
        for k, n in designs:
            used[k] = used.get(k, 0) + n
    grid.pop("candidates", None)
    out.update(grid)
    out["designs"] = [{"key": k, "label": design_labels[k]["label"] if k in design_labels else {"en": "", "fr": ""},
                       "n": design_labels[k]["n"] if k in design_labels else 0}
                      for k in sorted(used, key=lambda k: (-used[k], k))]
    return out


@app.get("/user-scenarios/{scenario_id}/gap-map")
def get_gap_map(
    scenario_id: str,
    rows: str | None = Query(None, description="The concept type of the rows; intervention by default."),
    cols: str | None = Query(None, description="The concept type of the columns; outcome by default."),
    rows_limit: int = Query(GAP_AXIS_DEFAULT, ge=1, le=GAP_AXIS_MAX, description="Row concepts drawn."),
    cols_limit: int = Query(GAP_AXIS_DEFAULT, ge=1, le=GAP_AXIS_MAX, description="Column concepts drawn."),
    min_support: int = Query(GAP_MIN_SUPPORT, ge=1, le=1000,
                             description="Relevant papers a concept needs for an empty cell to be a gap."),
    threshold: float | None = Query(None, description="The threshold being tried; the scenario's own by default."),
) -> dict[str, Any]:
    """The evidence gap map (`gap_map`): the relevant papers pairing each row concept with
    each column concept, their study designs, and the gaps by the one rule of the
    application (`is_gap`, shared with the Evidence tab and the living-review alert)."""
    _get_user_scenario_or_404(scenario_id)
    _check_type("rows", rows)
    _check_type("cols", cols)
    return gap_map(scenario_id, rows, cols, rows_limit=rows_limit, cols_limit=cols_limit,
                   min_support=min_support, threshold=threshold)


def cell_papers(scenario_id: str, row: tuple[str, str], col: tuple[str, str], *,
                limit: int = CELL_PAPERS_DEFAULT, offset: int = 0,
                threshold: float | None = None) -> dict[str, Any]:
    """The relevant papers carrying both concepts of a cell (each a (type, label), read with
    the scenario's synonyms), in the corpus's relevance order, a page at a time, with each
    paper's study design. `n` is all of them."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    ensure_scenario_concepts(scenario_id, thr)
    synonyms = scenario_synonyms(scenario_id)
    cond, params = concept_filter_sql([row, col], "all", synonyms=synonyms)
    keys = [(t, resolve_key(synonyms, t, concept_index_key(t, lab)[1])) for t, lab in (row, col)]
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT d.id, d.title, d.year, d.doi, d.pmid,
                   (SELECT dc.label_en FROM document_concepts dc
                     WHERE dc.document_id = d.id AND dc.type = :dt ORDER BY dc.concept_key LIMIT 1) AS design_en,
                   (SELECT dc.label_fr FROM document_concepts dc
                     WHERE dc.document_id = d.id AND dc.type = :dt ORDER BY dc.concept_key LIMIT 1) AS design_fr,
                   COUNT(*) OVER () AS total
            FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
            WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')} AND {cond}
            ORDER BY {relevance_order_sql('d', 'ars', ':thr')}
            LIMIT :limit OFFSET :offset
        """), {"sid": scenario_id, "thr": thr, "dt": DESIGN_TYPE, "limit": int(limit),
               "offset": max(0, int(offset)), **params}).mappings().all()
        if not rows and offset:
            total = int(conn.execute(text(f"""
                SELECT COUNT(*) FROM article_scenarios ars JOIN literature_document d ON d.id = ars.document_id
                WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')} AND {cond}
            """), {"sid": scenario_id, "thr": thr, **params}).scalar() or 0)
        else:
            total = int(rows[0]["total"]) if rows else 0
    return {
        "scenario_id": scenario_id, "threshold": thr,
        "row": {"type": keys[0][0], "key": keys[0][1]}, "col": {"type": keys[1][0], "key": keys[1][1]},
        "n": total, "offset": max(0, int(offset)),
        "papers": [{"id": int(r["id"]), "title": r["title"] or "", "year": r["year"], "doi": r["doi"],
                    "pmid": r["pmid"],
                    "design": ({"en": r["design_en"] or "", "fr": r["design_fr"] or r["design_en"] or ""}
                               if r["design_en"] else None)} for r in rows],
    }


def _one_ref(name: str, value: str) -> tuple[str, str]:
    refs = parse_concept_param([value])
    if len(refs) != 1:
        raise HTTPException(status_code=422, detail=f"{name} names one concept, as type:label.")
    return refs[0]


@app.get("/user-scenarios/{scenario_id}/gap-map/papers")
def get_gap_map_papers(
    scenario_id: str,
    row: str = Query(..., max_length=240, description="The row concept, type:label."),
    col: str = Query(..., max_length=240, description="The column concept, type:label."),
    limit: int = Query(CELL_PAPERS_DEFAULT, ge=1, le=CELL_PAPERS_MAX),
    offset: int = Query(0, ge=0),
    threshold: float | None = Query(None, description="The threshold being tried; the scenario's own by default."),
) -> dict[str, Any]:
    """The papers behind a cell of the gap map (`cell_papers`): the relevant papers carrying
    both concepts, with their ID, year, title, DOI or PMID and study design."""
    _get_user_scenario_or_404(scenario_id)
    return cell_papers(scenario_id, _one_ref("row", row), _one_ref("col", col), limit=limit,
                       offset=offset, threshold=threshold)


# ── Around one concept: its company, by lift ─────────────────────────────────
def cooccurring(scenario_id: str, concept: tuple[str, str], *, min_support: int = LIFT_MIN_SUPPORT,
                limit: int = 30, threshold: float | None = None) -> dict[str, Any]:
    """The concepts that keep company with one concept over the N relevant papers, weighted
    by lift (P(A and B) / (P(A) P(B))) rather than by raw count, which mostly measures how
    frequent the neighbour is. A neighbour is listed when at least `min_support` relevant
    papers carry both (a lift on one shared paper is noise); `below_support` says how many
    were left out by that floor. Highest lift first, then the most shared papers."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    ensure_scenario_concepts(scenario_id, thr)
    t, lab = concept
    synonyms = scenario_synonyms(scenario_id)
    key = resolve_key(synonyms, t, concept_index_key(t, lab)[1])
    floor = max(1, int(min_support))
    with engine.connect() as conn:
        n = _n_relevant(conn, scenario_id, thr)
        rows = conn.execute(text(f"""
            WITH {concept_frame_sql()},
            cd AS (SELECT DISTINCT document_id, type, ckey FROM c),
            a AS (SELECT document_id FROM cd WHERE type = :t AND ckey = :k),
            nb AS (
                SELECT cd.type, cd.ckey, COUNT(*) AS n_ab FROM cd JOIN a ON a.document_id = cd.document_id
                WHERE NOT (cd.type = :t AND cd.ckey = :k)
                GROUP BY cd.type, cd.ckey
            ),
            per AS (
                SELECT cd.type, cd.ckey, COUNT(*) AS n FROM cd
                WHERE (cd.type, cd.ckey) IN (SELECT type, ckey FROM nb WHERE n_ab >= :floor)
                GROUP BY cd.type, cd.ckey
            ), {BEST_LABEL_SQL}
            SELECT nb.type, nb.ckey, CAST(nb.n_ab AS INTEGER) AS n_ab, CAST(per.n AS INTEGER) AS n,
                   b.label_en, b.label_fr, (SELECT COUNT(*) FROM a) AS n_a
            FROM nb LEFT JOIN per ON per.type = nb.type AND per.ckey = nb.ckey
            LEFT JOIN best b ON b.type = nb.type AND b.ckey = nb.ckey
        """), {"sid": scenario_id, "thr": thr, "t": t, "k": key, "floor": floor}).mappings().all()
        n_a = int(rows[0]["n_a"]) if rows else int(conn.execute(text(f"""
            WITH {concept_frame_sql()}
            SELECT COUNT(DISTINCT document_id) FROM c WHERE type = :t AND ckey = :k
        """), {"sid": scenario_id, "thr": thr, "t": t, "k": key}).scalar() or 0)
        label_row = conn.execute(text(f"""
            WITH {concept_frame_sql('AND dc.type = :t')}, {BEST_LABEL_SQL}
            SELECT label_en, label_fr FROM best WHERE type = :t AND ckey = :k
        """), {"sid": scenario_id, "thr": thr, "t": t, "k": key}).mappings().first()
    kept = [r for r in rows if r["n_ab"] >= floor]
    neighbours = [{"type": r["type"], "key": r["ckey"], "label": concept_label(r), "n": int(r["n"]),
                   "n_ab": int(r["n_ab"]), "lift": lift(int(r["n_ab"]), n_a, int(r["n"]), n)} for r in kept]
    neighbours.sort(key=lambda x: (-(x["lift"] or 0), -x["n_ab"], x["label"]["en"], x["type"], x["key"]))
    return {
        "scenario_id": scenario_id, "threshold": thr, "n_relevant": n,
        "concept": {"type": t, "key": key, "n": n_a,
                    "label": concept_label(label_row) if label_row else {"en": lab, "fr": lab}},
        "min_support": floor, "n_neighbours": len(neighbours), "below_support": len(rows) - len(kept),
        "neighbours": neighbours[:max(1, int(limit))],
    }


@app.get("/user-scenarios/{scenario_id}/concepts/cooccurring")
def get_concept_cooccurring(
    scenario_id: str,
    concept: str = Query(..., max_length=240, description="The concept, type:label."),
    min_support: int = Query(LIFT_MIN_SUPPORT, ge=1, le=1000,
                             description="Relevant papers a neighbour must share with the concept."),
    limit: int = Query(30, ge=1, le=LIFT_LIMIT_MAX),
    threshold: float | None = Query(None, description="The threshold being tried; the scenario's own by default."),
) -> dict[str, Any]:
    """The concepts co-occurring with one concept, weighted by lift with a minimum support
    (`cooccurring`), over every relevant paper, with the scenario's synonyms."""
    _get_user_scenario_or_404(scenario_id)
    return cooccurring(scenario_id, _one_ref("concept", concept), min_support=min_support,
                       limit=limit, threshold=threshold)


# ── The living-review alert: a gap the new papers fill ───────────────────────
def gaps_filled(scenario_id: str, new_ids: list[int], threshold: float) -> dict[str, Any]:
    """The pairs of the scenario's default gap axes (`default_gap_axes`) that were gaps by
    the one rule among the relevant papers BEFORE the new ones (`new_ids`), and that a new
    relevant paper now carries together: what the alert digest signals (api/alerts.py). It
    replaced "concepts absent from the concept map", which compared the new papers with the
    sixty concepts the map drew and fired on nearly every run.

    {"papers": new papers filling at least one gap, "pairs": [{row, col, papers}]}, the
    pairs most filled first. Empty on a first digest (every paper is new, so nothing was a
    gap before). The text check runs over the papers before, as for any gap."""
    out: dict[str, Any] = {"papers": 0, "pairs": []}
    new = sorted({int(i) for i in new_ids or []})
    if not new:
        return out
    ensure_scenario_concepts(scenario_id, threshold)
    params = {"sid": scenario_id, "thr": float(threshold), "new": new}
    with engine.connect() as conn:
        types = type_counts(conn, scenario_id, float(threshold))
        rt, ct = default_gap_axes({t: v["papers"] for t, v in types.items()})
        if not rt or not ct:
            return out
        type_sql, tparams = _types_sql([rt, ct])
        frame = f"""
            WITH {concept_frame_sql(type_sql)},
            cd AS (SELECT DISTINCT document_id, type, ckey FROM c)"""
        fresh = conn.execute(text(f"""
            {frame}
            SELECT r.ckey AS rk, k.ckey AS ck, array_agg(DISTINCT r.document_id) AS docs
            FROM cd r JOIN cd k ON k.document_id = r.document_id
            WHERE r.type = :rt AND k.type = :ct AND r.document_id = ANY(CAST(:new AS bigint[]))
            GROUP BY r.ckey, k.ckey
        """), {**params, **tparams, "rt": rt, "ct": ct}).all()
        if not fresh:
            return out
        cand = {(str(rk), str(ck)): {int(d) for d in docs} for rk, ck, docs in fresh}
        before = conn.execute(text(f"""
            {frame},
            old AS (SELECT * FROM cd WHERE document_id <> ALL(CAST(:new AS bigint[])))
            SELECT 'n' AS part, type, ckey AS a, '' AS b, COUNT(*) AS n FROM old
            WHERE (type = :rt AND ckey = ANY(CAST(:rks AS text[]))) OR (type = :ct AND ckey = ANY(CAST(:cks AS text[])))
            GROUP BY type, ckey
            UNION ALL
            SELECT 'p', '', r.ckey, k.ckey, COUNT(*) FROM old r JOIN old k ON k.document_id = r.document_id
            WHERE r.type = :rt AND k.type = :ct
              AND r.ckey = ANY(CAST(:rks AS text[])) AND k.ckey = ANY(CAST(:cks AS text[]))
            GROUP BY r.ckey, k.ckey
        """), {**params, **tparams, "rt": rt, "ct": ct, "rks": sorted({a for a, _b in cand}),
               "cks": sorted({b for _a, b in cand})}).all()
        support: dict[tuple[str, str], int] = {}
        shared: dict[tuple[str, str], int] = {}
        for part, t, a, b, n in before:
            if part == "n":
                support[(str(t), str(a))] = int(n)
            else:
                shared[(str(a), str(b))] = int(n)
        was_gap = [(a, b) for (a, b) in cand
                   if is_gap(support.get((rt, a), 0), support.get((ct, b), 0), shared.get((a, b), 0))]
        if not was_gap:
            return out
        labels = axis_supports(conn, scenario_id, float(threshold), [rt, ct])
        lab = {(t, x["key"]): x["label"] for t in (rt, ct) for x in labels.get(t, [])}
        pairs = [(lab.get((rt, a), {"en": a, "fr": a}), lab.get((ct, b), {"en": b, "fr": b})) for a, b in was_gap]
        mentioned = mentioned_together(conn, scenario_id, float(threshold), pairs, exclude_ids=new)
    filled = [(a, b) for (a, b), m in zip(was_gap, mentioned or [0] * len(was_gap), strict=True) if not m]
    papers: set[int] = set()
    rows = []
    for a, b in filled:
        papers |= cand[(a, b)]
        rows.append({"row": lab.get((rt, a), {"en": a})["en"], "col": lab.get((ct, b), {"en": b})["en"],
                     "row_type": rt, "col_type": ct, "papers": len(cand[(a, b)])})
    rows.sort(key=lambda x: (-x["papers"], x["row"], x["col"]))
    out.update(papers=len(papers), pairs=rows)
    if rows:
        logger.info(f"gaps filled {scenario_id}: {len(rows)} pairs by {len(papers)} new papers")
    return out
