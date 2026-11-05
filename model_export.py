"""Build a spreadsheet (.xlsx) export of a scenario's model from an export bundle.

Pure and importable without the web app: `main.export_model_xlsx` assembles the same
bundle as the JSON export (`export_model_bundle`) and hands it here to serialise. Kept
separate so the workbook layout is unit-testable without FastAPI. openpyxl is imported
lazily so importing this module never fails when the optional dependency is absent.

Sheets:
  - Variables : every model variable (the outcome + each feature) with its role, name,
    machine name, dtype/task, unit, source and provenance article IDs (LR + the id).
  - Dataset   : the actual data - one column per variable + the outcome, one row per
    observation (the values used to train / score the model).
  - Model runs: every trained run with its metrics and hyperparameters.
  - SEIR parameters: the epidemiological block, with its provenance.
  - Export notes: only when the dataset was cut at the export's row cap, both counts.
"""
from __future__ import annotations

import json
from typing import Any


#: The prefix of a LiteRev article ID (`api.exports.ARTICLE_ID_PREFIX`, kept equal by a test):
#: this module stays importable without the web app.
_ID_PREFIX = "LR"


def _ref(x: Any) -> str:
    """`LR123` for an article id, the ID the app and every LiteRev export show; anything that
    is not an id as written."""
    s = str(x).strip()
    return f"{_ID_PREFIX}{int(s)}" if s.isdigit() else s


def _prov(d: dict) -> str:
    ids = d.get("provenance") or []
    return ", ".join(_ref(x) for x in ids if x is not None)


def _cell(v: Any):
    """Coerce a value to something openpyxl can write (str/int/float/None)."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return json.dumps(v, ensure_ascii=False, default=str)


#: The longest column width, in characters.
_MAX_WIDTH = 48


def _width(values) -> float:
    """A column's width from its values, between 10 and _MAX_WIDTH."""
    longest = max((len(str(v)) for v in values if v is not None), default=8)
    return min(max(longest + 2, 10), _MAX_WIDTH)


def _dataset_frame(dataset: dict, rows):
    """The dataset's rows as (columns, an iterator of value lists, widths): from a pandas
    DataFrame when the export read the file (`rows`), else from the bundle's list of dicts."""
    if rows is not None and hasattr(rows, "columns"):
        cols = [str(c) for c in (dataset.get("columns") or list(rows.columns))]
        frame = rows.reindex(columns=cols)
        widths = []
        for c in cols:
            # The width of the column's longest value, measured on the frame, never by
            # holding a cell per value (write-only mode sets widths before the rows).
            lens = frame[c].dropna().astype(str).str.len()
            widths.append(min(max(int(max(lens.max() if len(lens) else 0, len(c))) + 2, 10), _MAX_WIDTH))

        def _values():
            for rec in frame.itertuples(index=False, name=None):
                yield [_cell(None if _isnan(v) else v) for v in rec]
        return cols, _values(), widths
    lst = rows if rows is not None else (dataset.get("rows") or [])
    cols = [str(c) for c in (dataset.get("columns") or (list(lst[0].keys()) if lst else []))]
    widths = [_width([c] + [r.get(c) for r in lst]) for c in cols]
    return cols, ([_cell(r.get(c)) for c in cols] for r in lst), widths


def _isnan(v) -> bool:
    try:
        return v != v                                    # NaN, and pandas' NA, read as empty
    except Exception:                                    # noqa: BLE001 - an ambiguous truth value
        return False


def build_model_xlsx(bundle: dict, rows=None) -> bytes:
    """Serialise an export bundle (see main.export_model_bundle) to .xlsx bytes.

    `rows`: the dataset's rows when the caller read them apart from the bundle (a pandas
    DataFrame, already cut at the export's row cap), else `bundle["dataset"]["rows"]`.
    Written in openpyxl's write-only mode: no cell object is kept per value, so a dataset of
    50,000 rows does not become a million cells in memory (WP-19, audit A6-15); the widths
    are measured on the values first. When the dataset was cut at the cap
    (`rows_truncated`), the Dataset sheet's name says so, and an Export notes sheet gives
    both counts."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    import io

    bundle = bundle or {}
    spec = bundle.get("model_spec") or {}
    outcome = spec.get("outcome") or {}
    features = spec.get("features") or []
    dataset = bundle.get("dataset") or {}
    runs = bundle.get("runs") or []
    bold = Font(bold=True)

    wb = Workbook(write_only=True)

    def _sheet(title: str, table: list[list], widths: list[float] | None = None):
        """A write-only sheet, its column widths set from `table` (or `widths`) before any row."""
        ws = wb.create_sheet(title)
        if widths is None:
            widths = [_width(col) for col in zip(*table)] if table else []
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        return ws

    def _bold(ws, values: list) -> list:
        out = []
        for v in values:
            c = WriteOnlyCell(ws, value=v)
            c.font = bold
            out.append(c)
        return out

    # ── Sheet 1: Variables ────────────────────────────────────────────────────
    header = ["role", "name", "machine_name", "dtype / task", "unit", "source", "importance",
              "provenance_article_ids"]
    body = []
    if outcome:
        body.append(["outcome", _cell(outcome.get("name")), _cell(outcome.get("machine_name")),
                     _cell(outcome.get("task_type")), _cell(outcome.get("unit")),
                     _cell(outcome.get("source")), "", _prov(outcome)])
    for f in features:
        body.append(["feature", _cell(f.get("name")), _cell(f.get("machine_name")),
                     _cell(f.get("dtype")), _cell(f.get("unit")), _cell(f.get("source")),
                     _cell(f.get("importance")), _prov(f)])
    ws = _sheet("Variables", [header] + body)
    ws.append(_bold(ws, header))
    for r in body:
        ws.append(r)

    # ── Sheet 2: Dataset (all variable values + the outcome) ───────────────────
    truncated = bool(dataset.get("rows_truncated"))
    title = f"Dataset (first {int(dataset.get('n_rows_exported') or 0)} rows)" if truncated else "Dataset"
    cols, values, widths = _dataset_frame(dataset, rows)
    if cols:
        ws2 = _sheet(title, [], widths)
        ws2.append(_bold(ws2, cols))
        for v in values:
            ws2.append(v)
    else:
        ws2 = _sheet(title, [["(no dataset attached to this scenario)"]])
        ws2.append(["(no dataset attached to this scenario)"])

    # ── Sheet 3: Model runs (metrics + hyperparameters) ───────────────────────
    run_header = ["run_id", "active", "family", "task_type", "metric", "metrics",
                  "hyperparameters", "trained_at"]
    run_body = [[
        _cell(r.get("run_id")), "yes" if r.get("is_active") else "",
        _cell(r.get("family")), _cell(r.get("task_type")), _cell(r.get("metric")),
        _cell(r.get("metrics")), _cell(r.get("hyperparameters")), _cell(r.get("trained_at")),
    ] for r in runs]
    ws3 = _sheet("Model runs", [run_header] + run_body)
    ws3.append(_bold(ws3, run_header))
    for r in run_body:
        ws3.append(r)

    # ── Sheet 4: SEIR parameters ──────────────────────────────────────────────
    # The epidemiological block is the one part of the model the export used to drop
    # entirely: R0, CFR, incubation and their provenance never reached the workbook, so
    # an exported "model" silently omitted the parameters driving the projection.
    epi = spec.get("epidemic_parameters") or {}
    seir_header = ["parameter", "value", "ci_low", "ci_high", "unit", "n_studies",
                   "provenance_article_ids", "overridden"]
    seir_body: list[list] = []
    epi_params = epi.get("params") if isinstance(epi.get("params"), dict) else {}
    if epi.get("applicable") and epi_params:
        for name, blk in epi_params.items():
            blk = blk if isinstance(blk, dict) else {}
            seir_body.append([
                _cell(name), _cell(blk.get("value")), _cell(blk.get("ci_low")),
                _cell(blk.get("ci_high")), _cell(blk.get("unit")),
                _cell(blk.get("n_studies")), _prov(blk),
                "yes" if blk.get("overridden") else "",
            ])
        seir_body.append([])
        seir_body.append(["disease", _cell(epi.get("disease"))])
        if epi.get("note"):
            seir_body.append(["note", _cell(epi.get("note"))])
    else:
        seir_body.append(["(no SEIR model for this scenario - not a transmissible-disease "
                          "scenario, or no epidemic parameters extracted)"])
    ws4 = _sheet("SEIR parameters", [seir_header] + [r + [None] * (len(seir_header) - len(r))
                                                     for r in seir_body])
    ws4.append(_bold(ws4, seir_header))
    for r in seir_body:
        ws4.append(r)

    # ── Sheet 5, only for a cut dataset: what the file does not carry ─────────
    if truncated:
        ws5 = _sheet("Export notes", [], [120])
        ws5.append(_bold(ws5, ["Export notes"]))
        ws5.append([f"Dataset: the first {int(dataset.get('n_rows_exported') or 0)} of "
                    f"{int(dataset.get('n_rows_total') or 0)} rows. An export carries at most "
                    f"{int(dataset.get('rows_cap') or 0)} rows; the whole file is the one "
                    f"uploaded to the scenario."])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
