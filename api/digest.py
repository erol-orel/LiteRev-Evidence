"""Corpus digest: what the WHOLE relevant subset of a scenario says, in a compact block.

House rule of this project: every evidence extraction reads ALL the relevant articles
(above the similarity threshold, or included by a reviewer), never a sample. A corpus of
several thousand abstracts cannot be pasted into one prompt, so the rule is honoured the
only way that scales, map then reduce:

  map     per article, once, cached on the article row: PICO (`pico_json`, extracted for
          every article by the pipeline and the background worker, with the article's
          main finding and its direction, see api/pico_map) and typed concepts
          (`concepts_json`);
  reduce  this module aggregates those per-article facts over the ENTIRE relevant subset,
          in SQL, with no LLM and no sampling.

A generator then writes its narrative over the digest, which covers every article, plus
the verbatim text of a few for quotation: the closest to the question, in the corpus's
relevance order. Before this, the brief spoke for 30 articles out of 2,732 while
announcing the full count. And until the findings were counted here, whatever it said
about RESULTS still came from those 30: the digest counted designs and concepts, never
what the studies found.

Everything here is deterministic: the same corpus gives the same digest.
"""
from __future__ import annotations

import copy
import threading
import time
from typing import Any, Callable

from sqlalchemy import text

from .core import _env_int, engine, logger
from .pico_map import FINDING_DIRECTIONS
from .study_design import design_case, raw_design_sql

#: Le devis brut d'un article, écrit une seule fois.
_raw_design_d = raw_design_sql("d")

from .scenario_store import (_get_scenario_threshold, has_fulltext_chunk_sql,  # noqa: E402
                             relevant_gate_sql, screening_status_sql)
from .concept_gaps import (GAP_MAX_SHARED, GAP_MIN_SUPPORT, default_gap_axes, gap_grid,  # noqa: E402
                           grid_from_counts)
from .concept_table import ensure_scenario_concepts  # noqa: E402

# Sous-ensemble PERTINENT : même porte que partout ailleurs (jamais les exclus ; inclus
# manuellement OU au-dessus du seuil). Une seule définition, reprise par chaque agrégat.
#: La porte, construite À L'APPEL : elle lit l'interrupteur du cross-encoder, et une
#: constante de module l'aurait figée à l'import.
def _relevant() -> str:
    return f"""
    FROM literature_document d
    JOIN article_scenarios ars ON ars.document_id = d.id
    WHERE ars.scenario_id = :sid
      AND {relevant_gate_sql('d', 'ars', ':thr')}
"""

# Combien de modalités on garde par distribution : de quoi décrire un corpus sans noyer
# le prompt. Les totaux, eux, portent TOUJOURS sur l'ensemble complet.
_TOP_N = 12
_TOP_CONCEPTS_PER_TYPE = 8
#: Outcomes dont les directions de résultat sont détaillées. Les totaux par direction,
#: eux, portent sur tous les articles pertinents, et le nombre d'outcomes est dit.
_TOP_FINDING_OUTCOMES = 8

#: Taille par défaut d'un bloc de prompt. 2 600 coupait le digest au milieu d'une ligne,
#: si bien que les derniers types de concepts n'atteignaient jamais le modèle.
PROMPT_BLOCK_CHARS = 6000


def _rows(conn, sql: str, sid: str, thr: float, **extra) -> list[dict]:
    return [dict(r) for r in conn.execute(text(sql), {"sid": sid, "thr": thr, **extra}).mappings().all()]


# ─────────────────────────────────────────────────────────────────────────────
# Gap matrix: what the corpus has NOT studied
# ─────────────────────────────────────────────────────────────────────────────
# A commercial report we compared against prints a matrix of theme against dimension with
# a paper count in each cell and "Potential gap" where a cell is empty. It is the most
# useful figure in the document and the least trustworthy one: that report synthesises 50
# of its 216 eligible papers, so a cell reading "No papers" means none of the fifty, and
# an empty cell is as likely to be a sampling artefact as a gap in the literature.
#
# The same figure computed over the WHOLE relevant subset says something a sample cannot:
# that no article in this corpus pairs these two things. Which is why this lives here,
# beside the digest, in SQL, with no LLM: a gap asserted by a model is an opinion, and a
# gap counted over every relevant article is a finding about the corpus.
#
# The axes are two concept TYPES (intervention, outcome, pathogen, vector, population, ...),
# extracted once per article by the map step and read in the concept table
# (api/concept_table.py) with the scenario's synonyms, as the gap map of the concept
# section reads them. Intervention against outcome is the PICO cross-tab a reviewer actually
# wants: it answers "which intervention has nobody measured against which outcome". A gap
# is the one rule of the application (`concept_gaps.is_gap`): two concepts each carried by
# at least GAP_MIN_SUPPORT relevant papers, none carrying both, none naming both in its text.

#: How many labels each axis keeps. The matrix is for reading, and a 40x40 grid is not
#: read. The COUNTS are over the full corpus; only the axes are truncated, and
#: `rows_shown` / `rows_total` say so.
_MATRIX_MAX_LABELS = 10


def concept_types(scenario_id: str, threshold: float | None = None) -> dict[str, Any]:
    """What the gap matrix can be drawn from: how many relevant articles carry concepts
    (`coverage`) and the concept types they carry, most common first (`available_types`).

    It was computed inside every `concept_matrix` call, and the default view of the gaps
    and the evidence report each called the matrix twice, once with empty axes only to
    learn the types: the coverage, the types and a pair query that could match nothing, all
    run twice (audit A5-22, A7-36). The callers now ask for the types once and hand them to
    the matrix (`types=`). Never raises: a failure comes back as `complete: False`."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    out: dict[str, Any] = {"threshold": thr}
    try:
        with engine.connect() as conn:
            cov = _rows(conn, f"""
                SELECT COUNT(*) AS relevant,
                       COUNT(*) FILTER (
                           WHERE jsonb_typeof(d.concepts_json->'concepts') = 'array') AS with_concepts
                {_relevant()}
            """, scenario_id, thr)
            out["coverage"] = dict(cov[0]) if cov else {"relevant": 0, "with_concepts": 0}

            # Les types disponibles, pour que l'appelant puisse choisir ses axes sans les
            # deviner : un corpus sans « vector » ne doit pas proposer cet axe.
            # La porte `_relevant()` n'est pas réutilisable ici : elle commence par son
            # propre FROM et le CROSS JOIN LATERAL doit s'insérer avant le WHERE. La
            # condition est donc répétée, à l'identique, plutôt que fabriquée par
            # bricolage de chaîne.
            out["available_types"] = _rows(conn, f"""
                SELECT c->>'t' AS value, COUNT(DISTINCT d.id) AS n
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id
                CROSS JOIN LATERAL jsonb_array_elements(d.concepts_json->'concepts') AS c
                WHERE ars.scenario_id = :sid
                  AND {relevant_gate_sql('d', 'ars', ':thr')}
                  AND jsonb_typeof(d.concepts_json->'concepts') = 'array'
                  AND c->>'t' IS NOT NULL
                GROUP BY 1 ORDER BY n DESC
            """, scenario_id, thr)
        out["complete"] = True
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"concept_types {scenario_id}: {e}")
        out.update({"complete": False, "error": str(e)[:300]})
    return out


def default_axes(types: dict[str, Any], rows: str | None = None, cols: str | None = None) -> tuple[str, str]:
    """The axes the matrix is drawn on when the caller names none: those of the gap map
    (`concept_gaps.default_gap_axes`: intervention x outcome, else exposure x outcome, else
    the two most populated types), so that the Evidence tab and the concept section open on
    the same grid. A single axis named keeps it, and the other is the default's or the most
    populated type distinct from it. Pure."""
    names = [t["value"] for t in (types.get("available_types") or [])]
    d_rows, d_cols = default_gap_axes({t["value"]: int(t.get("n") or 0) for t in (types.get("available_types") or [])})
    rows = rows or (d_rows if d_rows != cols else next((t for t in names if t != cols), d_rows))
    cols = cols or (d_cols if d_cols != rows else next((t for t in names if t != rows), rows))
    return rows, cols


def concept_matrix(scenario_id: str, row_type: str, col_type: str,
                   threshold: float | None = None,
                   max_labels: int = _MATRIX_MAX_LABELS,
                   types: dict[str, Any] | None = None,
                   min_support: int = GAP_MIN_SUPPORT) -> dict[str, Any]:
    """Articles pairing each `row_type` concept with each `col_type` concept.

    Every relevant article is counted, in the concept table (api/concept_table.py) with
    the scenario's synonyms, by the grid of the gap map (`concept_gaps.gap_grid`): the
    Evidence tab and the concept section count the same papers and call the same cells
    gaps. An article is counted once per (row, col) pair it carries.

    What an empty cell means, exactly, and what it does not: no article in this corpus
    carries both labels. It is not evidence that the pairing is unstudied in the
    literature, and it cannot be, because the corpus is one search over a few sources. It
    also cannot see articles whose concepts were never extracted, which is why
    `coverage` reports how many relevant articles the matrix could read at all. A gap
    figure that hides its own denominator is the thing this is meant to replace. And an
    empty cell is a GAP only by the one rule (`concept_gaps.is_gap`): both concepts carried
    by at least `min_support` relevant papers, and no relevant title or abstract naming
    both (those are `index_artefacts`).

    `types`: what `concept_types` already returned for this scenario and threshold, so the
    coverage and the types are not read a second time. Without an axis there is no pair to
    count, and the pair query is not sent: its answer could only be empty."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    out: dict[str, Any] = {"scenario_id": scenario_id, "threshold": thr,
                           "row_type": row_type, "col_type": col_type,
                           "min_support": max(1, int(min_support)), "max_shared": GAP_MAX_SHARED}
    if types is None or not types.get("complete") or float(types.get("threshold", thr)) != thr:
        types = concept_types(scenario_id, thr)
    if not types.get("complete"):
        out.update({"complete": False, "error": types.get("error"), "rows": [], "cols": [],
                    "cells": [], "gaps": []})
        return out
    out["coverage"] = types["coverage"]
    out["available_types"] = types["available_types"]
    try:
        grid = None
        if row_type and col_type:
            ensure_scenario_concepts(scenario_id, thr)
            with engine.connect() as conn:
                grid = gap_grid(conn, scenario_id, thr, row_type, col_type, rows_limit=max_labels,
                                cols_limit=max_labels, min_support=min_support,
                                n_relevant=int((types.get("coverage") or {}).get("relevant") or 0))
        out.update(matrix_view(grid) if grid else build_matrix([], max_labels=max_labels))
        out["complete"] = True
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        logger.warning(f"concept_matrix {scenario_id} {row_type}x{col_type}: {e}")
        out.update({"complete": False, "error": str(e)[:300], "rows": [], "cols": [],
                    "cells": [], "gaps": []})
    return out


def matrix_view(grid: dict[str, Any]) -> dict[str, Any]:
    """The Evidence tab's matrix from a gap map grid (`concept_gaps.grid_from_counts`):
    the concepts by their labels, every cell of the shown grid with its count, the gaps and
    the index artefacts by their labels. Pure."""
    rows, cols = grid["rows"], grid["cols"]
    counts = {(c["r"], c["c"]): c["n"] for c in grid["cells"]}
    cells = [{"row": r["label"]["en"], "col": c["label"]["en"], "n": counts.get((i, j), 0)}
             for i, r in enumerate(rows) for j, c in enumerate(cols)]
    return {
        "rows": [{"label": r["label"]["en"], "n": r["n"]} for r in rows],
        "cols": [{"label": c["label"]["en"], "n": c["n"]} for c in cols],
        "rows_total": grid["rows_total"], "cols_total": grid["cols_total"],
        "cells": cells,
        "gaps": [{"row": rows[g["r"]]["label"]["en"], "col": cols[g["c"]]["label"]["en"]} for g in grid["gaps"]],
        "index_artefacts": [{"row": rows[g["r"]]["label"]["en"], "col": cols[g["c"]]["label"]["en"],
                             "mentioned": g["mentioned"]} for g in grid.get("index_artefacts", [])],
        "gaps_beyond": grid.get("gaps_beyond", 0),
        "pairs_observed": len([c for c in cells if c["n"] > 0]),
        "cells_shown": len(cells),
    }


def build_matrix(pairs, max_labels: int = _MATRIX_MAX_LABELS, *, min_support: int = GAP_MIN_SUPPORT,
                 support: dict[str, dict[str, int]] | None = None,
                 mentioned: dict[tuple[str, str], int] | None = None) -> dict[str, Any]:
    """The grid, from (row_label, col_label, n) triples. Pure, so it is testable.

    Axes are ordered by how many articles carry the label, descending, ties by label, and
    truncated to `max_labels`. `rows_total` keeps the untruncated count, because an axis
    silently cut to its ten biggest labels would make the matrix look more complete than it
    is. `support` ({"rows": {label: n}, "cols": {...}}): the articles carrying each label;
    without it, the sum of its pairs.

    `gaps` lists the cells of the SHOWN grid that the one rule calls gaps
    (`concept_gaps.is_gap`, at `min_support`, `mentioned` its text check), which is the only
    region where an empty cell is informative: outside it, a zero may simply be a label
    that was cut."""
    row_totals: dict[str, int] = {}
    col_totals: dict[str, int] = {}
    counts: dict[tuple[str, str], int] = {}
    for p in pairs:
        row, col, n = p["row_label"], p["col_label"], int(p["n"] or 0)
        if not row or not col:
            continue
        counts[(row, col)] = counts.get((row, col), 0) + n
        row_totals[row] = row_totals.get(row, 0) + n
        col_totals[col] = col_totals.get(col, 0) + n
    if support:
        row_totals = {**row_totals, **(support.get("rows") or {})}
        col_totals = {**col_totals, **(support.get("cols") or {})}

    def _axis(totals):
        return [{"key": label, "label": {"en": label, "fr": label}, "n": n}
                for label, n in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))]

    grid = grid_from_counts(_axis(row_totals), _axis(col_totals), counts, rows_limit=max_labels,
                            cols_limit=max_labels, min_support=min_support, mentioned=mentioned)
    return matrix_view(grid)


def _findings(conn, scenario_id: str, thr: float) -> dict[str, Any]:
    """Ce que les études ont TROUVÉ, compté sur TOUS les articles pertinents.

    La direction du résultat principal de chaque article (`pico_json.finding_direction`,
    lue une fois par article, cf. api/pico_map) : au total, puis pour les outcomes les plus
    fréquents. Les outcomes sont les concepts typés « outcome » de `concepts_json` quand le
    corpus en porte ; sinon le texte O du PICO, ramené à un libellé normalisé (minuscules,
    première proposition, sans ponctuation). `n_read` dit combien d'articles ont été lus
    pour leur résultat : les autres ne disent rien, ni dans un sens ni dans l'autre."""
    dirs = ",\n".join(f"COUNT(*) FILTER (WHERE d.pico_json->>'finding_direction' = '{k}') AS f_{k}"
                      for k in FINDING_DIRECTIONS)
    head = _rows(conn, f"""
        SELECT COUNT(*) FILTER (WHERE d.pico_json->>'finding_direction' IS NOT NULL) AS n_read,
               COUNT(*) FILTER (WHERE NULLIF(TRIM(d.pico_json->>'key_finding'), '') IS NOT NULL)
                   AS n_with_finding,
               {dirs}
        {_relevant()}
    """, scenario_id, thr)[0]
    out: dict[str, Any] = {
        "n_read": int(head["n_read"] or 0),
        "n_with_finding": int(head["n_with_finding"] or 0),
        "by_direction": {k: int(head[f"f_{k}"] or 0) for k in FINDING_DIRECTIONS},
    }

    def _by_label(rows: list[dict]) -> list[dict]:
        return [{"label": r["label"], "n": int(r["n"]), "n_read": int(r["n_read"] or 0),
                 "by_direction": {k: int(r[f"f_{k}"] or 0) for k in FINDING_DIRECTIONS}}
                for r in rows]

    # Un article compte UNE fois par libellé (DISTINCT), même s'il porte le concept deux fois.
    per_concept = ",\n".join(
        f"COUNT(DISTINCT d.id) FILTER (WHERE d.pico_json->>'finding_direction' = '{k}') AS f_{k}"
        for k in FINDING_DIRECTIONS)
    try:
        with conn.begin_nested():                            # base sans concepts_json : repli
            rows = _rows(conn, f"""
                SELECT c->>'en' AS label, COUNT(DISTINCT d.id) AS n,
                       COUNT(DISTINCT d.id) FILTER (
                           WHERE d.pico_json->>'finding_direction' IS NOT NULL) AS n_read,
                       {per_concept},
                       COUNT(*) OVER () AS n_labels
                FROM literature_document d
                JOIN article_scenarios ars ON ars.document_id = d.id
                CROSS JOIN LATERAL jsonb_array_elements(d.concepts_json->'concepts') AS c
                WHERE ars.scenario_id = :sid
                  AND {relevant_gate_sql('d', 'ars', ':thr')}
                  AND jsonb_typeof(d.concepts_json->'concepts') = 'array'
                  AND c->>'t' = 'outcome' AND NULLIF(TRIM(c->>'en'), '') IS NOT NULL
                GROUP BY 1 ORDER BY n DESC, 1 LIMIT :top
            """, scenario_id, thr, top=_TOP_FINDING_OUTCOMES)
    except Exception as _ce:                                 # noqa: BLE001
        logger.info(f"corpus_digest outcome concepts {scenario_id}: {_ce}")
        rows = []
    out["outcome_basis"] = "concepts"
    if not rows:
        # Aucun concept « outcome » : le texte O du PICO, à un libellé près.
        label = ("NULLIF(LEFT(TRIM(regexp_replace(regexp_replace(lower(split_part(split_part("
                 "split_part(COALESCE(NULLIF(TRIM(d.pico_json->>'O'), ''), d.pico_json->>'outcome', ''),"
                 " ';', 1), ',', 1), '(', 1)), '[^[:alnum:][:space:]]+', ' ', 'g'),"
                 " '[[:space:]]+', ' ', 'g')), 80), '')")
        per_label = ",\n".join(f"COUNT(*) FILTER (WHERE o.dir = '{k}') AS f_{k}"
                               for k in FINDING_DIRECTIONS)
        rows = _rows(conn, f"""
            SELECT o.label, COUNT(*) AS n, COUNT(*) FILTER (WHERE o.dir IS NOT NULL) AS n_read,
                   {per_label},
                   COUNT(*) OVER () AS n_labels
            FROM (SELECT d.pico_json->>'finding_direction' AS dir, {label} AS label
                  {_relevant()}) o
            WHERE o.label IS NOT NULL
            GROUP BY 1 ORDER BY n DESC, 1 LIMIT :top
        """, scenario_id, thr, top=_TOP_FINDING_OUTCOMES)
        out["outcome_basis"] = "pico_outcome"
    out["by_outcome"] = _by_label(rows)
    out["n_outcome_labels"] = int(rows[0]["n_labels"]) if rows else 0
    return out


# ─────────────────────────────────────────────────────────────────────────────
# The study card: where, when, on how many (api/study_card.py writes it)
# ─────────────────────────────────────────────────────────────────────────────
# The REDUCE half of the card: every relevant article's card (`pico_json.study_card`, written
# once per article by the map), counted in SQL over the whole relevant subset. No model, no
# sample: an article without its card yet is counted as such (`n_with_card`), never guessed.

#: A number of the card, NULL when it is not a JSON number (a card is normalised on the way
#: in, but a row written by hand must not break a count).
def _card_num(field: str, cast: str = "int") -> str:
    return f"(CASE WHEN jsonb_typeof(c->'{field}') = 'number' THEN (c->>'{field}')::{cast} END)"


_CARD_YEAR_FROM = f"COALESCE({_card_num('period_start')}, {_card_num('period_end')})"
_CARD_YEAR_TO = f"COALESCE({_card_num('period_end')}, {_card_num('period_start')})"
_CARD_SIZE = _card_num("sample_size", "bigint")
_CARD_COUNTRIES = "(CASE WHEN jsonb_typeof(c->'countries') = 'array' THEN c->'countries' ELSE '[]'::jsonb END)"
#: How many countries and regions the page lists; the prompt keeps `_TOP_N`. The totals are
#: always the whole subset's.
CARD_TOP = 30


def _cards() -> str:
    """The cards of the relevant subset, as a CTE named `c` with one column `c`."""
    return f"""
        WITH cards AS (
            SELECT d.pico_json->'study_card' AS c
            {_relevant()} AND jsonb_typeof(d.pico_json->'study_card') = 'object'
        )
    """


def _study_card(conn, scenario_id: str, thr: float, top: int) -> dict[str, Any]:
    """The card counted over the whole relevant subset: countries, regions, years of data
    collection, sample sizes by what they count. Raises on a database error."""
    head = _rows(conn, f"""
        {_cards()}
        SELECT COUNT(*) AS n_with_card,
               COUNT(*) FILTER (WHERE jsonb_array_length({_CARD_COUNTRIES}) = 0) AS n_no_country,
               COUNT(*) FILTER (WHERE jsonb_array_length({_CARD_COUNTRIES}) > 1) AS n_multi_country,
               COUNT(*) FILTER (WHERE COALESCE(TRIM(c->>'region'), '') <> '') AS n_with_region,
               COUNT(*) FILTER (WHERE {_CARD_YEAR_FROM} IS NOT NULL) AS n_with_period,
               MIN({_CARD_YEAR_FROM}) AS period_min, MAX({_CARD_YEAR_TO}) AS period_max,
               COUNT(*) FILTER (WHERE {_CARD_SIZE} IS NOT NULL) AS n_with_size,
               COUNT(*) FILTER (WHERE jsonb_typeof(c->'bias_risk') = 'string') AS n_with_appraisal
        FROM cards AS x(c)
    """, scenario_id, thr)
    out: dict[str, Any] = {k: (int(v) if v is not None else None) for k, v in (head[0] if head else {}).items()}
    countries = _rows(conn, f"""
        {_cards()}
        SELECT cc AS value, COUNT(*) AS n, COUNT(*) OVER () AS n_values
        FROM cards AS x(c) CROSS JOIN LATERAL jsonb_array_elements_text({_CARD_COUNTRIES}) AS cc
        GROUP BY cc ORDER BY n DESC, cc LIMIT :top
    """, scenario_id, thr, top=top)
    out["countries_total"] = int(countries[0]["n_values"]) if countries else 0
    out["by_country"] = [{"value": r["value"], "n": int(r["n"])} for r in countries]
    regions = _rows(conn, f"""
        {_cards()}
        SELECT MIN(TRIM(c->>'region')) AS value, c->'countries'->>0 AS country, COUNT(*) AS n,
               COUNT(*) OVER () AS n_values
        FROM cards AS x(c)
        WHERE COALESCE(TRIM(c->>'region'), '') <> ''
        GROUP BY LOWER(TRIM(c->>'region')), c->'countries'->>0
        ORDER BY n DESC, 1 LIMIT :top
    """, scenario_id, thr, top=top)
    out["regions_total"] = int(regions[0]["n_values"]) if regions else 0
    out["by_region"] = [{"value": r["value"], "country": r["country"], "n": int(r["n"])} for r in regions]
    out["by_decade"] = [{"value": int(r["value"]), "n": int(r["n"])} for r in _rows(conn, f"""
        {_cards()}
        SELECT (y / 10) * 10 AS value, COUNT(*) AS n
        FROM (SELECT {_CARD_YEAR_FROM} AS y FROM cards AS x(c)) q
        WHERE y IS NOT NULL GROUP BY 1 ORDER BY 1
    """, scenario_id, thr)]
    # Sizes are summed up per unit only: a median over participants and studies together
    # would mean nothing.
    out["by_unit"] = [{"value": r["value"], "n": int(r["n"]),
                       **{k: (round(float(r[k])) if r[k] is not None else None)
                          for k in ("p25", "median", "p75", "min", "max")}}
                      for r in _rows(conn, f"""
        {_cards()}
        SELECT c->>'sample_unit' AS value, COUNT(*) AS n,
               percentile_cont(0.25) WITHIN GROUP (ORDER BY s) AS p25,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY s) AS median,
               percentile_cont(0.75) WITHIN GROUP (ORDER BY s) AS p75,
               MIN(s) AS min, MAX(s) AS max
        FROM (SELECT c, {_CARD_SIZE} AS s FROM cards AS x(c)) q
        WHERE s IS NOT NULL
        GROUP BY 1 ORDER BY n DESC, 1
    """, scenario_id, thr)]
    # The appraisal the card carries since its version 2 (setting, funding, risk of bias),
    # each a closed word counted over every card that says it: a card read before has none,
    # and `n_with_appraisal` says on how many cards these counts stand.
    appraisal = _rows(conn, f"""
        {_cards()}
        SELECT f.k AS field, c->>f.k AS value, COUNT(*) AS n
        FROM cards AS x(c) CROSS JOIN (VALUES ('setting'), ('funding'), ('bias_risk')) AS f(k)
        WHERE jsonb_typeof(c->f.k) = 'string'
        GROUP BY 1, 2 ORDER BY 1, n DESC, 2
    """, scenario_id, thr)
    for field in ("setting", "funding", "bias_risk"):
        out[f"by_{field}"] = [{"value": r["value"], "n": int(r["n"])} for r in appraisal if r["field"] == field]
    return out


def map_state(scenario_id: str, threshold: float | None = None) -> dict[str, int] | None:
    """How far the MAP half has read the relevant subset: how many relevant articles carry
    their PICO, their finding, their concepts, their study card, and a full text. One SQL row.

    What the brief and the model spec are written over (this digest, the epidemiological
    parameters read in the full texts) moves when these counts move, though no relevant id
    does: a brief written while 300 of 2,700 articles were read is not the brief of the 2,700
    once the background worker has read them. The two generators keep it beside their corpus
    fingerprint, and a result written over another state is no longer current (audit,
    December 2026). None when the count fails: the caller then judges on the corpus alone."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    try:
        with engine.connect() as conn:
            head = _rows(conn, f"""
                SELECT COUNT(*) FILTER (WHERE d.pico_json IS NOT NULL) AS pico,
                       COUNT(*) FILTER (WHERE d.pico_json->>'finding_direction' IS NOT NULL) AS findings,
                       COUNT(*) FILTER (WHERE d.concepts_json IS NOT NULL) AS concepts,
                       COUNT(*) FILTER (WHERE jsonb_typeof(d.pico_json->'study_card') = 'object') AS cards,
                       COUNT(*) FILTER (WHERE {has_fulltext_chunk_sql('d')}) AS fulltext
                {_relevant()}
            """, scenario_id, thr)
    except Exception as e:                                   # noqa: BLE001 - never blocks a page
        logger.warning(f"map_state {scenario_id}: {e}")
        return None
    return {k: int(v or 0) for k, v in (head[0] if head else {}).items()}


def map_state_moved(written: Any, now: dict[str, int] | None) -> bool:
    """True when a result written over the map state `written` is not the result of `now`.
    A result written before the state was kept (`written` None), or a count that failed
    (`now` None), says nothing: judged on the corpus alone, as before."""
    if not isinstance(written, dict) or now is None:
        return False
    return {k: int(written.get(k) or 0) for k in now} != now


def study_card_digest(scenario_id: str, threshold: float | None = None, top: int = CARD_TOP) -> dict[str, Any]:
    """The study card of the WHOLE relevant subset, for the page: how many articles carry
    their card, and what the cards say. `complete` is False when a count failed, and nothing
    is then asserted."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    out: dict[str, Any] = {"scenario_id": scenario_id, "threshold": thr}
    try:
        with engine.connect() as conn:
            head = _rows(conn, f"""
                SELECT COUNT(*) AS n_relevant, COUNT(*) FILTER (WHERE d.pico_json IS NOT NULL) AS n_with_pico
                {_relevant()}
            """, scenario_id, thr)
            out.update({k: int(v or 0) for k, v in (head[0] if head else {}).items()})
            out.update(_study_card(conn, scenario_id, thr, top))
        out["complete"] = True
    except Exception as e:                                   # noqa: BLE001 - never blocks a page
        logger.warning(f"study_card_digest {scenario_id}: {e}")
        out["complete"] = False
        out["error"] = str(e)[:300]
    return out


def corpus_digest(scenario_id: str, threshold: float | None = None) -> dict[str, Any]:
    """Portrait chiffré du corpus PERTINENT COMPLET : volumétrie, couverture, années,
    devis, pays, journaux, concepts typés, et ce que les études ont trouvé (direction du
    résultat principal de chaque article, au total et par outcome).

    Aucun échantillonnage : chaque compteur est calculé sur tous les articles pertinents.
    Les distributions sont tronquées aux modalités les plus fréquentes, mais leur total
    reste celui du corpus entier (champ `n_articles`)."""
    thr = _get_scenario_threshold(scenario_id) if threshold is None else float(threshold)
    out: dict[str, Any] = {"scenario_id": scenario_id, "threshold": thr}
    try:
        with engine.connect() as conn:
            head = _rows(conn, f"""
                SELECT COUNT(*) AS n_articles,
                       COUNT(*) FILTER (WHERE {screening_status_sql('d', 'ars')} = 'included') AS n_included,
                       COUNT(*) FILTER (WHERE d.pico_json IS NOT NULL) AS n_with_pico,
                       COUNT(*) FILTER (WHERE d.concepts_json IS NOT NULL) AS n_with_concepts,
                       -- Le texte DÉTENU, et non le drapeau d'un lien trouvé (A5-11).
                       COUNT(*) FILTER (WHERE {has_fulltext_chunk_sql('d')}) AS n_with_fulltext,
                       COUNT(*) FILTER (WHERE d.abstract IS NOT NULL) AS n_with_abstract,
                       MIN(d.year) AS year_min, MAX(d.year) AS year_max,
                       -- Une moyenne sur les seuls articles NOTÉS, et leur nombre. La
                       -- colonne a longtemps porté un défaut 0.0 : 0 y veut dire « jamais
                       -- calculé » (même convention que api/corpus.py). Sur HPAI_last, 861
                       -- zéros sur 1 000 faisaient une « qualité moyenne 0.08 » que le brief
                       -- recopiait en conclusion.
                       ROUND((AVG(d.quality_score) FILTER (WHERE d.quality_score > 0))::numeric, 3)
                           AS mean_quality,
                       COUNT(*) FILTER (WHERE d.quality_score > 0) AS n_with_quality,
                       -- Un nombre de citations absent est INCONNU, pas nul : la somme ne
                       -- porte que sur les articles qui en ont un, et leur nombre est dit.
                       SUM(d.citation_count) AS total_citations,
                       COUNT(d.citation_count) AS n_with_citations
                {_relevant()}
            """, scenario_id, thr)
            # AVG renvoie un Decimal : coercé en float pour rester sérialisable en JSON.
            _h = dict(head[0]) if head else {}
            if _h.get("mean_quality") is not None:
                _h["mean_quality"] = float(_h["mean_quality"])
            out.update(_h)

            out["by_year"] = _rows(conn, f"""
                SELECT d.year AS value, COUNT(*) AS n
                {_relevant()} AND d.year IS NOT NULL
                GROUP BY d.year ORDER BY d.year DESC LIMIT 20
            """, scenario_id, thr)

            # Devis d'étude : l'expression COMMUNE (cf. api/study_design.raw_design_sql),
            # rangée dans le VOCABULAIRE que l'écran affiche (`design_case`). Le brief
            # recevait le texte libre (« retrospective cohort study », « cohort »,
            # « a cohort of 200 patients » : trois lignes pour un devis), là où le profil de
            # preuve en montrait une (audit A5-09). Ce que la coupe à `_TOP_N` laisse est
            # compté (`by_design_total`) et dit dans le prompt (« +N more »).
            # Les articles SANS devis sont gardés, comme à l'écran : `design_case` les range
            # dans « Devis non précisé » avec ceux dont le devis ne se reconnaît pas. Les
            # écarter laissait sous ce libellé les seuls devis non reconnus, et le brief
            # annonçait un compte que l'écran ne montrait pas.
            _by_design = _rows(conn, f"""
                WITH b AS (
                    SELECT LOWER({_raw_design_d}) AS raw_design
                    {_relevant()}
                )
                SELECT {design_case("raw_design")} AS value, COUNT(*) AS n,
                       COUNT(*) OVER () AS n_values
                FROM b
                GROUP BY 1 ORDER BY n DESC, 1 LIMIT :top
            """, scenario_id, thr, top=_TOP_N)
            out["by_design_total"] = int(_by_design[0]["n_values"]) if _by_design else 0
            out["by_design"] = [{"value": r["value"], "n": r["n"]} for r in _by_design]

            out["by_country"] = _rows(conn, f"""
                SELECT UPPER(TRIM(d.country)) AS value, COUNT(*) AS n
                {_relevant()} AND d.country IS NOT NULL AND LENGTH(TRIM(d.country)) = 2
                GROUP BY 1 ORDER BY n DESC LIMIT :top
            """, scenario_id, thr, top=_TOP_N)

            out["by_journal"] = _rows(conn, f"""
                SELECT TRIM(d.journal) AS value, COUNT(*) AS n
                {_relevant()} AND d.journal IS NOT NULL AND LENGTH(TRIM(d.journal)) > 1
                GROUP BY 1 ORDER BY n DESC LIMIT :top
            """, scenario_id, thr, top=_TOP_N)

            # Concepts typés (concepts_json, un par article, normalisés par le LLM une
            # seule fois) : la vue la plus fidèle de ce dont TOUT le corpus parle.
            try:
                concepts = _rows(conn, f"""
                    SELECT c->>'t' AS type, c->>'en' AS label, COUNT(*) AS n
                    FROM literature_document d
                    JOIN article_scenarios ars ON ars.document_id = d.id
                    CROSS JOIN LATERAL jsonb_array_elements(d.concepts_json->'concepts') AS c
                    WHERE ars.scenario_id = :sid
                      AND {relevant_gate_sql('d', 'ars', ':thr')}
                      AND jsonb_typeof(d.concepts_json->'concepts') = 'array'
                      AND c->>'en' IS NOT NULL
                    GROUP BY 1, 2 ORDER BY n DESC
                """, scenario_id, thr)
            except Exception as _ce:                         # base sans concepts_json
                logger.info(f"corpus_digest concepts {scenario_id}: {_ce}")
                concepts = []
            by_type: dict[str, list] = {}
            labels_per_type: dict[str, int] = {}
            for c in concepts:
                lst = by_type.setdefault(c["type"] or "topic", [])
                labels_per_type[c["type"] or "topic"] = labels_per_type.get(c["type"] or "topic", 0) + 1
                if len(lst) < _TOP_CONCEPTS_PER_TYPE:
                    lst.append({"label": c["label"], "n": c["n"]})
            out["concepts"] = by_type
            # Combien de libellés chaque type porte en tout : le prompt dit « (+N more) »
            # au lieu de laisser croire que les huit premiers sont tout le corpus.
            out["concepts_total"] = labels_per_type

        # Les résultats ont leur propre connexion : une requête de concepts en échec (base
        # sans concepts_json) a annulé la transaction de la première. Un décompte en échec
        # est DIT dans le prompt, jamais rendu comme « aucun résultat ».
        try:
            with engine.connect() as fconn:
                out["findings"] = _findings(fconn, scenario_id, thr)
        except Exception as _fe:                             # noqa: BLE001 - jamais bloquant
            logger.warning(f"corpus_digest findings {scenario_id}: {_fe}")
            out["findings"] = {"error": str(_fe)[:300]}
        # La fiche d'étude (pays, région, période, effectif), comptée de même sur tout le
        # sous-ensemble pertinent ; un décompte en échec est dit, jamais rendu comme vide.
        try:
            with engine.connect() as sconn:
                out["study_card"] = _study_card(sconn, scenario_id, thr, _TOP_N)
        except Exception as _se:                             # noqa: BLE001 - jamais bloquant
            logger.warning(f"corpus_digest study card {scenario_id}: {_se}")
            out["study_card"] = {"error": str(_se)[:300]}
        out["complete"] = True                               # calculé sur TOUT le corpus pertinent
    except Exception as e:                                   # noqa: BLE001 - jamais bloquant
        # `complete` était posé HORS du try : une agrégation en échec renvoyait
        # {"n_articles": 0, "complete": True}, les générateurs retombaient en silence sur
        # leurs 20 à 30 articles reproduits, et la note de couverture annonçait « la
        # TOTALITE des 0 articles ». Le seul mode de panne qui viole la règle de la maison
        # se déclarait conforme.
        logger.warning(f"corpus_digest {scenario_id}: {e}")
        out.setdefault("n_articles", 0)
        out["complete"] = False
        out["error"] = str(e)[:300]
    return out


# ── The digests the assistant reads, kept per state of the corpus (audit A7-05) ──
# Every question to the assistant recomputed the corpus digest (nine aggregates over the
# relevant subset) and the extraction digest (three more) before the first token. They
# depend on the relevant subset, which moves only when `corpus_moved_at` moves (a threshold,
# a rescore, a decision, a search: `scenario_store.mark_corpus_moved`), and on the facts the
# map step caches per article, which the background workers keep adding without moving it.
# So a digest is kept per (kind, scenario, threshold, corpus_moved_at, cross-encoder switch,
# extraction run dates) and for at most DIGEST_CACHE_TTL_S seconds: a conversation's
# questions share one computation, and what a worker has extracted since reaches the next
# conversation within the TTL. Only a complete digest is kept; a failed one is recomputed.
DIGEST_CACHE_TTL_S = _env_int("DIGEST_CACHE_TTL_S", 300, 0)
_DIGEST_CACHE_MAX = 128
_DIGEST_CACHE: dict[tuple, tuple[float, dict]] = {}
_digest_cache_lock = threading.Lock()


def corpus_state(scenario_id: str) -> tuple:
    """What dates the relevant subset of a scenario and its extraction: one row of its
    settings, plus the cross-encoder switch the gate reads, and the review's extraction
    profile (read in the same statement: switching it is a new key, and a generic review's
    question reads no One Health digest). The key of the digest cache."""
    from .scenario_store import cross_encoder_enabled, normalise_profile
    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT s.corpus_moved_at, s.extraction_started_at, s.extraction_finished_at, "
                "(SELECT u.extraction_profile FROM user_scenarios u WHERE u.id = :sid) "
                "FROM (SELECT 1) k LEFT JOIN scenario_settings s ON s.scenario_id = :sid"),
                {"sid": scenario_id}).first()
    except Exception as e:                                   # noqa: BLE001 - never blocks an answer
        # Unreadable: a key no later call shares, so nothing is served from the cache.
        logger.warning(f"corpus_state {scenario_id}: {e}")
        return ("unreadable", time.time())
    row = tuple(row) if row else (None, None, None, None)
    stamps = tuple(t.isoformat() if t else None for t in row[:3])
    return (*stamps, bool(cross_encoder_enabled()), normalise_profile(row[3]))


def state_profile(scenario_id: str, state: tuple) -> str:
    """The extraction profile a `corpus_state` read; asked of the database only when the state
    could not be read."""
    from .scenario_store import PROFILES, scenario_profile
    if len(state) == 5 and state[4] in PROFILES:
        return state[4]
    return scenario_profile(scenario_id)


def memo_digest(kind: str, scenario_id: str, threshold: float, state: tuple,
                compute: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """`compute()`, or the copy kept for the same scenario, threshold and `corpus_state`."""
    key = (kind, scenario_id, float(threshold), state)
    now = time.time()
    with _digest_cache_lock:
        hit = _DIGEST_CACHE.get(key)
    if hit and now - hit[0] < DIGEST_CACHE_TTL_S:
        return copy.deepcopy(hit[1])
    value = compute()
    if value.get("complete"):
        with _digest_cache_lock:
            _DIGEST_CACHE[key] = (now, copy.deepcopy(value))
            while len(_DIGEST_CACHE) > _DIGEST_CACHE_MAX:
                _DIGEST_CACHE.pop(min(_DIGEST_CACHE, key=lambda k: _DIGEST_CACHE[k][0]))
    return value


def _quality_and_citation_lines(d: dict) -> list[str]:
    """Le score de qualité et les citations, chacun avec ce qu'il couvre.

    La ligne d'avant, « Qualite moyenne: 0.08; citations cumulees: 0 », donnait au modèle
    deux chiffres sans dénominateur ni définition, et il en tirait une conclusion : « la
    qualité méthodologique d'ensemble est faible, avec un score moyen de 0.08 et zéro
    citation ». Le 0.08 était une moyenne sur 861 articles jamais notés ; le zéro, une
    somme de nombres de citations que personne n'avait collectés. Ici, un chiffre vient
    avec sa définition et le nombre d'articles qu'il couvre, et une donnée absente est
    dite absente."""
    n = d.get("n_articles") or 0
    lines: list[str] = []
    nq = d.get("n_with_quality") or 0
    if d.get("mean_quality") is not None and nq:
        lines.append(f"Score de qualite composite (0 a 1; devis 50 %, effectif 18 %, citations "
                     f"12 %, recence 12 %, acces ouvert 8 %; pas une evaluation GRADE): moyenne "
                     f"{d['mean_quality']} sur {nq} articles notes / {n}.")
    else:
        lines.append("Score de qualite composite: non calcule pour ce corpus.")
    nc = d.get("n_with_citations") or 0
    if nc:
        lines.append(f"Citations: {d.get('total_citations') or 0} au total sur {nc} articles "
                     f"dont le nombre est connu / {n}.")
    else:
        lines.append("Citations: inconnues pour tous les articles (non collectees), pas nulles.")
    return lines


def _more_marker(labels: list[str]) -> str:
    shown = ", ".join(labels[:6]) + (", ..." if len(labels) > 6 else "")
    return f"(+{len(labels)} more, left out for length: {shown})"


def fit_prompt_sections(sections: list[tuple[str, str]], max_chars: int = PROMPT_BLOCK_CHARS,
                        mandatory: int = 1) -> str:
    """Les sections d'un bloc de prompt, ENTIÈRES, dans l'ordre où on les donne.

    Les blocs étaient coupés à `max_chars` caractères au milieu d'une ligne : la fin d'une
    liste, puis des sections entières disparaissaient sans un mot, et avec elles la
    dernière ligne, qui portait l'instruction de citer le dénominateur. Ici, les
    `mandatory` premières sections passent toujours (l'en-tête et les instructions, que
    l'appelant place en tête pour cela) ; les suivantes passent entières tant qu'elles
    tiennent, et celles qui ne tiennent pas sont nommées sur une dernière ligne
    « (+N more ...) ». `sections` : des paires (nom, texte), le texte vide est ignoré. PUR."""
    sections = [(label, t) for label, t in sections if t]
    if sum(len(t) + 1 for _, t in sections) - 1 <= max_chars:
        return "\n".join(t for _, t in sections)
    kept = [i for i in range(min(mandatory, len(sections)))]
    used = sum(len(sections[i][1]) + 1 for i in kept)
    for i in range(len(kept), len(sections)):
        if used + len(sections[i][1]) + 1 <= max_chars:
            kept.append(i)
            used += len(sections[i][1]) + 1

    def _marker() -> str:
        return _more_marker([sections[i][0] for i in range(len(sections)) if i not in kept])

    # La ligne « (+N more) » doit tenir aussi : on retire, au besoin, les dernières
    # sections facultatives retenues.
    while len(kept) > mandatory and used + len(_marker()) > max_chars:
        used -= len(sections[kept.pop()][1]) + 1
    return "\n".join([sections[i][1] for i in kept] + [_marker()])


#: Les directions de résultat, telles que le prompt les nomme.
_DIRECTION_LABELS = {"increase": "hausse", "decrease": "baisse", "no_difference": "sans difference",
                     "mixed": "mixte", "descriptive": "descriptif", "none": "aucun resultat"}


def _findings_sections(d: dict) -> list[tuple[str, str]]:
    """Ce que les études ont trouvé, en une ou deux lignes, sur TOUS les articles pertinents.

    Rien si le digest ne porte pas ce décompte (forme ancienne) ; une ligne qui le DIT s'il
    a échoué ou si aucun article n'a encore été lu pour son résultat, pour que le modèle
    n'en déduise pas « aucun résultat » ni ne parte des seuls articles reproduits."""
    f = d.get("findings")
    if not isinstance(f, dict):
        return []
    n = d.get("n_articles") or 0
    if f.get("error"):
        return [("Resultats", "RESULTATS: le decompte des resultats sur le corpus complet a echoue: "
                              "n'enonce aucune tendance des resultats du corpus.")]
    read = int(f.get("n_read") or 0)
    if not read:
        return [("Resultats", f"RESULTATS: aucun des {n} articles pertinents n'a encore ete lu pour "
                              f"son resultat principal: n'enonce aucune tendance des resultats du "
                              f"corpus, et ne la deduis pas des seuls articles reproduits.")]
    by_dir = f.get("by_direction") or {}
    line = (f"RESULTATS sur les {n} articles pertinents (resultat principal de chaque article, lu "
            f"une fois et compte ici sur tous): {read} lus, dont {f.get('n_with_finding') or 0} "
            f"rapportent un resultat. Direction: "
            + ", ".join(f"{_DIRECTION_LABELS[k]} {by_dir.get(k, 0)}" for k in FINDING_DIRECTIONS) + ".")
    if read < n:
        line += f" {n - read} articles ne sont pas encore lus pour leur resultat: ne conclus rien sur eux."
    out = [("Resultats", line)]
    rows = f.get("by_outcome") or []
    if rows:
        basis = ("concepts d'outcome" if f.get("outcome_basis") == "concepts"
                 else "outcome du PICO, libelle normalise")

        def _one(r: dict) -> str:
            parts = [f"{_DIRECTION_LABELS[k]} {r['by_direction'][k]}" for k in FINDING_DIRECTIONS
                     if r["by_direction"].get(k)]
            if r["n"] > r["n_read"]:
                parts.append(f"non lus {r['n'] - r['n_read']}")
            return f"{r['label']} ({r['n']} articles: {', '.join(parts)})"

        more = int(f.get("n_outcome_labels") or len(rows)) - len(rows)
        out.append(("Resultats par outcome",
                    f"Directions par outcome ({basis}, les {len(rows)} plus frequents): "
                    + "; ".join(_one(r) for r in rows)
                    + (f" (+{more} more)" if more > 0 else "") + "."))
    return out


def study_card_prompt(card: dict | None, n_articles: int) -> str:
    """The study card's lines of the prompt: what the cards say and on how many articles they
    were read. Empty when no article carries its card yet; a failed count is said. PURE."""
    if not isinstance(card, dict):
        return ""
    if card.get("error"):
        return "Fiche d'etude: decompte indisponible (erreur), ne rien en affirmer."
    n = int(card.get("n_with_card") or 0)
    if n <= 0:
        return ""
    lines = [f"Fiche d'etude (lue sur {n} articles / {n_articles}; les autres ne l'ont pas encore):"]
    countries = card.get("by_country") or []
    if countries:
        more = int(card.get("countries_total") or len(countries)) - len(countries)
        lines.append("- Pays ou les donnees ont ete collectees: "
                     + ", ".join(f"{r['value']} ({r['n']})" for r in countries)
                     + (f" (+{more} more)" if more > 0 else "")
                     + f"; {card.get('n_multi_country') or 0} articles multi-pays, "
                       f"{card.get('n_no_country') or 0} sans pays dit.")
    regions = card.get("by_region") or []
    if regions:
        more = int(card.get("regions_total") or len(regions)) - len(regions)
        lines.append("- Regions: " + ", ".join(
            f"{r['value']}{' [' + r['country'] + ']' if r.get('country') else ''} ({r['n']})" for r in regions)
            + (f" (+{more} more)" if more > 0 else "") + ".")
    if card.get("n_with_period"):
        decades = ", ".join(f"{r['value']}s: {r['n']}" for r in card.get("by_decade") or [])
        lines.append(f"- Periode de collecte des donnees: {card.get('period_min')} a {card.get('period_max')} "
                     f"({card['n_with_period']} articles la disent; debut par decennie: {decades}).")
    units = card.get("by_unit") or []
    if units:
        lines.append("- Taille d'echantillon, par ce qu'elle compte (articles, mediane [IQR]): " + "; ".join(
            f"{r['value']}: {r['n']}, {r.get('median')} [{r.get('p25')}-{r.get('p75')}]" for r in units) + ".")
    n_appraisal = int(card.get("n_with_appraisal") or 0)
    for field, label in (("setting", "Contexte de l'etude"), ("funding", "Financement declare"),
                         ("bias_risk", "Risque de biais (appreciation du modele a la lecture)")):
        rows = card.get(f"by_{field}") or []
        if n_appraisal and rows:
            lines.append(f"- {label}, sur {n_appraisal} fiches qui le disent: "
                         + ", ".join(f"{r['value']} ({r['n']})" for r in rows) + ".")
    return "\n".join(lines)


def digest_to_prompt(digest: dict, max_chars: int = PROMPT_BLOCK_CHARS) -> str:
    """Le digest en un bloc de texte compact pour un prompt. Dit d'emblée sur combien
    d'articles il porte, pour que le modèle ne parle jamais au nom d'un échantillon.

    Coupé par sections ENTIÈRES (`fit_prompt_sections`), jamais au milieu d'une ligne, dans
    l'ordre de ce qui compte : l'en-tête, ce que les études ont trouvé, puis les
    distributions, les concepts, et en dernier les revues et les années récentes."""
    # Un digest incomplet ne doit RIEN affirmer : mieux vaut un bloc vide (le générateur
    # reprend alors son repli explicite) qu'un total faux présenté comme exhaustif.
    if not digest or not digest.get("n_articles") or not digest.get("complete"):
        return ""
    d = digest
    sections: list[tuple[str, str]] = [(
        "Corpus",
        f"CORPUS COMPLET: {d['n_articles']} articles pertinents "
        f"(seuil {d.get('threshold')}), dont {d.get('n_included') or 0} inclus par un relecteur, "
        f"{d.get('n_with_pico') or 0} avec PICO extrait, {d.get('n_with_concepts') or 0} annotes en concepts, "
        f"{d.get('n_with_fulltext') or 0} avec texte integral.")]
    sections += _findings_sections(d)
    card = study_card_prompt(d.get("study_card"), d["n_articles"])
    if card:
        sections.append(("Fiche d'etude", card))
    if d.get("year_min") and d.get("year_max"):
        sections.append(("Annees", f"Annees: {d['year_min']} a {d['year_max']}."))
    sections.append(("Qualite et citations", "\n".join(_quality_and_citation_lines(d))))

    def _dist(label, rows, fmt=lambda r: f"{r['value']} ({r['n']})"):
        if rows:
            sections.append((label, f"{label}: " + ", ".join(fmt(r) for r in rows if r.get("value"))))

    _dist("Devis d'etude", d.get("by_design"))
    _more_designs = int(d.get("by_design_total") or 0) - len(d.get("by_design") or [])
    if d.get("by_design") and _more_designs > 0:
        sections[-1] = (sections[-1][0], sections[-1][1] + f" (+{_more_designs} more)")
    _dist("Pays", d.get("by_country"))
    totals = d.get("concepts_total") or {}
    # Le dénominateur des concepts : les articles annotés, pas tout le corpus. Une passe de
    # concepts arrêtée en route en laisse une partie sans annotation, et « 120 » sur 400
    # annotés n'est pas « 120 » sur 2 700 (audit, décembre 2026).
    _base = f" [base: {d.get('n_with_concepts') or 0} articles annotes sur {d['n_articles']}]"
    for t, items in (d.get("concepts") or {}).items():
        if items:
            more = int(totals.get(t) or len(items)) - len(items)
            sections.append((f"Concepts [{t}]", f"Concepts [{t}]: "
                             + ", ".join(f"{i['label']} ({i['n']})" for i in items)
                             + (f" (+{more} more)" if more > 0 else "") + _base))
    _dist("Revues", (d.get("by_journal") or [])[:6])
    _dist("Annees recentes", (d.get("by_year") or [])[:8], lambda r: f"{r['value']}: {r['n']}")
    return fit_prompt_sections(sections, max_chars, mandatory=1)


#: Comment les articles reproduits sont choisis, dit tel que le code le fait. Le prompt les
#: appelait « les mieux établis (qualité, citations) » alors qu'ils sont pris dans l'ordre
#: de pertinence du corpus (`relevance_order_sql`) : le modèle pouvait leur prêter une
#: autorité qu'ils n'ont pas, et s'y appuyer plutôt que sur le corpus complet.
VERBATIM_BY_RELEVANCE = ("les plus proches de la question du scenario (ordre de pertinence du "
                         "corpus: score de rerank, puis similarite semantique)")
#: Pour l'assistant : des extraits pris par proximité avec la question posée.
VERBATIM_BY_QUESTION = ("les plus proches de la question posee (similarite semantique, un "
                        "extrait par article)")


def digest_coverage_note(digest: dict, n_verbatim: int,
                         chosen_by: str = VERBATIM_BY_RELEVANCE) -> str:
    """La phrase que chaque prompt porte : le digest couvre tout, le verbatim illustre.

    Si le digest est INCOMPLET, la phrase s'inverse au lieu de disparaître. Elle
    affirmait « la TOTALITE des 0 articles » au-dessus d'un bloc de chiffres que
    `digest_to_prompt` venait justement de supprimer : le modèle lisait une garantie
    d'exhaustivité portant sur rien, alors qu'il n'avait sous les yeux que les articles
    reproduits, c'est-à-dire l'échantillon que la règle de la maison interdit. Dans ce
    cas il faut le lui DIRE, et lui interdire de généraliser, plutôt que se taire."""
    if not digest or not digest.get("complete") or not digest.get("n_articles"):
        return (f"ATTENTION : l'agregation du corpus complet a echoue. Tu ne disposes que "
                f"des {n_verbatim} articles reproduits ci-dessous. N'enonce AUCUN total, "
                f"AUCUNE proportion et AUCUNE tendance d'ensemble : limite-toi a ce que "
                f"ces {n_verbatim} articles etablissent, et dis explicitement que la vue "
                f"d'ensemble du corpus n'etait pas disponible.")
    n = digest.get("n_articles") or 0
    return (f"Les chiffres ci-dessus portent sur la TOTALITE des {n} articles pertinents; un "
            f"compteur lu sur une partie seulement (PICO, concepts, fiches, resultats) dit sur "
            f"combien d'articles il porte, et une part se calcule sur ce nombre-la. "
            f"Les {n_verbatim} articles reproduits ensuite en sont {chosen_by}; ils ne sont "
            f"choisis ni pour leur qualite ni pour leurs citations, et ne forment pas un "
            f"echantillon representatif. Ils servent a citer et a illustrer: tes conclusions, y "
            f"compris sur les resultats, doivent rester coherentes avec les chiffres du corpus "
            f"complet, jamais tirees de ces seuls {n_verbatim} articles.")
