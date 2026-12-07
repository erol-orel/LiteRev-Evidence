#!/usr/bin/env python3
"""Build and score an expert gold standard for the PICO extraction.

Every synthesis LiteRev writes reads the PICO fields extracted from each relevant article
(population, intervention, comparator, outcome, design, key finding and its direction). Their
quality was asserted, never measured. This tool measures it against people, blind, and says
which kind of error the model makes:

  omission     the abstract reports the element, the model left it empty
  unsupported  the model wrote an element the abstract does not report (an unjustified claim)
  mismatch     both wrote one, and they do not say the same thing
  agreement    both wrote the same thing, or both said it is not reported

with the agreement between annotators beside it (how hard the task is for people), and, when a
second extraction is run on the same articles, the variability between two runs of the model.

Five steps, each writing files to archive with a paper:

  sample   draw and FREEZE the sample from a scenario's relevant subset (seed, strata, the
           extraction as it stood, the model and the prompt that made it)
  sheets   one blind workbook per annotator: the abstract, empty fields, no model output
  rerun    optional: extract the sample again, to measure the run-to-run variability (paid)
  score    read the filled workbooks, the frozen extraction and the rerun, and report

  python3 scripts/pico_gold_standard.py sample --scenario usr-xxxx --out gold/pico-hpai --n 100
  python3 scripts/pico_gold_standard.py sheets --out gold/pico-hpai --annotators EO,CB
  # annotate gold/pico-hpai/annotation_EO.xlsx and annotation_CB.xlsx by hand, then:
  python3 scripts/pico_gold_standard.py rerun --out gold/pico-hpai --go
  python3 scripts/pico_gold_standard.py score --out gold/pico-hpai

The sample is drawn among articles whose PICO was extracted from the ABSTRACT: the annotator
reads the abstract, and judging an extraction made from a full text against an abstract would
count as unsupported what the full text says. The articles extracted from a full text are
counted, and left out.

The sample is stratified by the extracted design, so that rare designs are seen at all; each
article carries the weight of its stratum (its population over its sample), and the score gives
the weighted figures, which estimate the relevant subset, beside the unweighted ones.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import math
import os
import random
import re
import sys
from datetime import datetime, timezone
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TEXT_FIELDS = ("P", "I", "C", "O", "key_finding")
CATEGORICAL_FIELDS = ("study_design", "finding_direction")
FIELDS = TEXT_FIELDS + CATEGORICAL_FIELDS
DIRECTIONS = ("increase", "decrease", "no_difference", "mixed", "descriptive", "none")
#: Two texts say the same thing when their content words overlap at least this much (F1 of
#: the word sets). An annotator and a model legitimately word a population differently; they
#: do not legitimately name a different one.
MATCH_F1 = 0.5
#: What an annotator writes when the abstract does not report the element (an empty cell too).
NOT_REPORTED = "NR"
#: What a model writes instead of a value.
_ABSENT = {"", "nr", "not reported", "not specified", "not stated", "not applicable", "n/a", "na",
           "none", "unclear", "unknown", "not mentioned", "not available", "-"}
_STOP = set("""a an and are as at be by for from has have in into is it its of on or that the
their this to was were which with within without among between than then these those""".split())


def designs() -> list[str]:
    from api.pico_map import PICO_DESIGNS
    return [d.strip() for d in PICO_DESIGNS.split("|")]


# ── Comparison (pure) ──────────────────────────────────────────────────────────────────


def is_absent(value: Any) -> bool:
    if value is None:
        return True
    v = re.sub(r"[\s.]+$", "", str(value).strip().lower())
    return v in _ABSENT


def tokens(text: Any) -> set[str]:
    words = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", str(text or "").lower())
    return {w for w in words if len(w) >= 2 and w not in _STOP}


def token_f1(a: Any, b: Any) -> float:
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    common = len(ta & tb)
    if not common:
        return 0.0
    p, r = common / len(tb), common / len(ta)
    return 2 * p * r / (p + r)


def canon_design(value: Any, listed: list[str]) -> str:
    """A design as one item of the list: itself, the item it starts with ("Systematic review of
    cohort studies"), or the first item it names; `Not stated` when absent; else `Other`."""
    if is_absent(value):
        return "Not stated"
    v = str(value).strip().lower()
    for d in listed:
        if v == d.lower():
            return d
    for d in listed:
        if v.startswith(d.lower()):
            return d
    for d in listed:
        if d.lower() in v:
            return d
    return "Other"


def canon_direction(value: Any) -> str:
    if is_absent(value):
        return "none"
    v = re.sub(r"[\s-]+", "_", str(value).strip().lower())
    return v if v in DIRECTIONS else "other"


def compare_text(gold: Any, model: Any) -> tuple[str, float | None]:
    """(verdict, F1): `agreement`, `omission`, `unsupported` or `mismatch`; F1 when both wrote."""
    g_abs, m_abs = is_absent(gold), is_absent(model)
    if g_abs and m_abs:
        return "agreement", None
    if m_abs:
        return "omission", None
    if g_abs:
        return "unsupported", None
    f1 = token_f1(gold, model)
    return ("agreement" if f1 >= MATCH_F1 else "mismatch"), round(f1, 4)


def compare_category(gold: str, model: str) -> str:
    if gold == model:
        return "agreement"
    if gold in ("Not stated", "none") and model not in ("Not stated", "none"):
        return "unsupported"
    if model in ("Not stated", "none") and gold not in ("Not stated", "none"):
        return "omission"
    return "mismatch"


def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    """Cohen's kappa of two raters over the same items; None when undefined."""
    n = len(a)
    if n == 0 or n != len(b):
        return None
    po = sum(1 for x, y in zip(a, b, strict=True) if x == y) / n
    labels = set(a) | set(b)
    pe = sum((a.count(lab) / n) * (b.count(lab) / n) for lab in labels)
    if pe >= 1.0:
        return 1.0 if po == 1.0 else None
    return round((po - pe) / (1 - pe), 4)


def canon(field: str, value: Any, listed: list[str]) -> Any:
    if field == "study_design":
        return canon_design(value, listed)
    if field == "finding_direction":
        return canon_direction(value)
    return value


def score_field(field: str, pairs: list[tuple[Any, Any, float]], listed: list[str]) -> dict[str, Any]:
    """The verdicts of one field over (gold, model, weight) pairs, unweighted and weighted."""
    counts = {"agreement": 0, "omission": 0, "unsupported": 0, "mismatch": 0}
    wcounts = dict.fromkeys(counts, 0.0)
    f1s = []
    for gold, model, w in pairs:
        if field in CATEGORICAL_FIELDS:
            verdict = compare_category(canon(field, gold, listed), canon(field, model, listed))
        else:
            verdict, f1 = compare_text(gold, model)
            if f1 is not None:
                f1s.append(f1)
        counts[verdict] += 1
        wcounts[verdict] += w
    n, wn = len(pairs), sum(w for _, _, w in pairs)
    return {
        "n": n, "counts": counts,
        "rates": {k: (round(v / n, 4) if n else None) for k, v in counts.items()},
        "weighted_rates": {k: (round(v / wn, 4) if wn else None) for k, v in wcounts.items()},
        "mean_f1_when_both_wrote": round(sum(f1s) / len(f1s), 4) if f1s else None,
    }


def agreement_between(field: str, a: list[Any], b: list[Any], listed: list[str]) -> dict[str, Any]:
    """How two sources (two annotators, or two runs of the model) agree on one field."""
    if field in CATEGORICAL_FIELDS:
        ca = [canon(field, x, listed) for x in a]
        cb = [canon(field, x, listed) for x in b]
        return {"n": len(ca), "kappa": cohen_kappa(ca, cb),
                "percent_agreement": round(sum(x == y for x, y in zip(ca, cb, strict=False)) / len(ca), 4) if ca else None}
    pa = ["absent" if is_absent(x) else "present" for x in a]
    pb = ["absent" if is_absent(x) else "present" for x in b]
    f1s = [token_f1(x, y) for x, y in zip(a, b, strict=False) if not is_absent(x) and not is_absent(y)]
    verdicts = [compare_text(x, y)[0] for x, y in zip(a, b, strict=False)]
    return {"n": len(a), "kappa_on_presence": cohen_kappa(pa, pb),
            "mean_f1_when_both_wrote": round(sum(f1s) / len(f1s), 4) if f1s else None,
            "percent_agreement": round(verdicts.count("agreement") / len(a), 4) if a else None}


def stratified_pick(rows: list[dict], n: int, rng: random.Random, listed: list[str]) -> tuple[list[dict], dict]:
    """`n` articles, as even as the strata allow across the extracted designs; each with the
    weight of its stratum (population over sample)."""
    strata: dict[str, list[dict]] = {}
    for r in rows:
        strata.setdefault(canon_design((r.get("pico") or {}).get("study_design"), listed), []).append(r)
    order = sorted(strata)
    picked: dict[str, list[dict]] = {s: [] for s in order}
    quota = max(1, math.ceil(n / max(1, len(order))))
    for s in order:
        picked[s] = rng.sample(strata[s], min(quota, len(strata[s])))
    left = n - sum(len(v) for v in picked.values())
    if left > 0:
        rest = [r for s in order for r in strata[s] if r not in picked[s]]
        rng.shuffle(rest)
        for r in rest[:left]:
            s = canon_design((r.get("pico") or {}).get("study_design"), listed)
            picked[s].append(r)
    elif left < 0:
        # More strata than n: keep n, one per stratum from the largest down.
        keep = sorted(order, key=lambda s: -len(strata[s]))[:n]
        picked = {s: picked[s][:1] for s in keep}
    out, info = [], {}
    for s, chosen in picked.items():
        if not chosen:
            continue
        weight = len(strata[s]) / len(chosen)
        info[s] = {"population": len(strata[s]), "sampled": len(chosen), "weight": round(weight, 4)}
        for r in chosen:
            out.append({**r, "stratum": s, "weight": weight})
    rng.shuffle(out)
    return out, info


# ── Steps ──────────────────────────────────────────────────────────────────────────────


def _extraction_config() -> dict:
    from llm_usage import call_settings, model_for

    from api.pico_map import pico_system_prompt
    model = model_for("bulk")
    sent = call_settings(model)
    return {"model": model, "provider": sent.get("provider"),
            "prompt_sha": hashlib.sha256(pico_system_prompt().encode("utf-8")).hexdigest()[:16],
            "reasoning_effort": sent.get("reasoning_effort"), "thinking": sent.get("thinking")}


def _relevant_rows(scenario_id: str) -> list[dict]:
    from sqlalchemy import text

    from api.core import engine
    from api.scenario_store import relevant_gate_sql, scenario_threshold_info
    thr = scenario_threshold_info(scenario_id)["threshold"]
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT d.id, d.title, d.abstract, d.year, d.doi, d.pico_json
              FROM literature_document d
              JOIN article_scenarios ars ON ars.document_id = d.id
             WHERE ars.scenario_id = :sid AND {relevant_gate_sql('d', 'ars', ':thr')}
             ORDER BY d.id
        """), {"sid": scenario_id, "thr": thr}).mappings().all()
    out = []
    for r in rows:
        pico = r["pico_json"]
        if isinstance(pico, str):
            try:
                pico = json.loads(pico)
            except ValueError:
                pico = None
        out.append({"id": int(r["id"]), "title": r["title"], "abstract": r["abstract"],
                    "year": r["year"], "doi": r["doi"], "pico": pico if isinstance(pico, dict) else None})
    return out


def cmd_sample(args: argparse.Namespace) -> int:
    if os.path.exists(os.path.join(args.out, "sample.json")) and not args.force:
        print(f"{args.out}/sample.json exists: a sample is drawn ONCE (--force to replace it)")
        return 1
    listed = designs()
    rows = _relevant_rows(args.scenario)
    extracted = [r for r in rows if r["pico"]]
    from_abstract = [r for r in extracted if (r["pico"].get("pico_source") or "abstract") == "abstract"]
    population = {"relevant": len(rows), "extracted": len(extracted),
                  "extracted_from_abstract": len(from_abstract),
                  "extracted_from_fulltext": len(extracted) - len(from_abstract),
                  "not_extracted": len(rows) - len(extracted)}
    print(f"relevant subset: {population}")
    if not from_abstract:
        print("nothing to sample: no relevant article has a PICO extracted from its abstract")
        return 1
    rng = random.Random(args.seed)
    picked, strata = stratified_pick(from_abstract, args.n, rng, listed)
    os.makedirs(args.out, exist_ok=True)
    sample = {
        "scenario_id": args.scenario, "seed": args.seed,
        "drawn_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "extraction_config": _extraction_config(), "population": population, "strata": strata,
        "match_f1": MATCH_F1,
        "articles": [{"id": r["id"], "title": r["title"], "abstract": r["abstract"], "year": r["year"],
                      "doi": r["doi"], "stratum": r["stratum"], "weight": round(r["weight"], 4)}
                     for r in picked],
    }
    with open(os.path.join(args.out, "sample.json"), "w", encoding="utf-8") as fh:
        json.dump(sample, fh, ensure_ascii=False, indent=1)
    # The extraction as it stood, kept apart from what the annotators see.
    with open(os.path.join(args.out, "extraction.json"), "w", encoding="utf-8") as fh:
        json.dump({str(r["id"]): r["pico"] for r in picked}, fh, ensure_ascii=False, indent=1)
    print(f"wrote {args.out}/sample.json ({len(picked)} articles, {len(strata)} strata, seed {args.seed})")
    print("Sample it ONCE: drawing again after seeing a result is how a validation stops being one.")
    return 0


_INSTRUCTIONS = [
    "Read the title and the abstract only, and fill one row per article.",
    "P, I, C, O: the population, the intervention or exposure, the comparator, the outcome(s), "
    "in the abstract's own words, as short as they can be.",
    f"Write {NOT_REPORTED} in a cell when the abstract does not report that element (an empty "
    "cell counts as NR too).",
    "key_finding: the main result in one sentence, with its number when the abstract gives one; "
    f"{NOT_REPORTED} when it reports none.",
    "study_design: one item of the list. finding_direction: increase, decrease, no_difference, "
    "mixed, descriptive (a result without a comparison), or none (no result).",
    "Do not look up the article elsewhere, and do not compare notes with the other annotator "
    "before both sheets are done.",
]


def cmd_sheets(args: argparse.Namespace) -> int:
    import openpyxl
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
    with open(os.path.join(args.out, "sample.json"), encoding="utf-8") as fh:
        sample = json.load(fh)
    listed = designs()
    for who in [a.strip() for a in args.annotators.split(",") if a.strip()]:
        path = os.path.join(args.out, f"annotation_{who}.xlsx")
        if os.path.exists(path) and not args.force:
            print(f"{path} exists: kept (--force to overwrite a sheet that may hold work)")
            continue
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "articles"
        head = ["id", "title", "abstract", *FIELDS, "notes"]
        ws.append(head)
        for c in ws[1]:
            c.font = Font(bold=True)
        for a in sample["articles"]:
            ws.append([a["id"], a["title"], a["abstract"]] + [None] * (len(FIELDS) + 1))
        widths = {"A": 10, "B": 40, "C": 90}
        for col, w in widths.items():
            ws.column_dimensions[col].width = w
        for i in range(4, 4 + len(FIELDS) + 1):
            ws.column_dimensions[get_column_letter(i)].width = 30
        for row in ws.iter_rows(min_row=2):
            for c in row[:3]:
                c.alignment = Alignment(wrap_text=True, vertical="top")
        # The two lists, as drop-downs: a typed variant would not compare.
        lists = wb.create_sheet("lists")
        for i, d in enumerate(listed, 1):
            lists.cell(row=i, column=1, value=d)
        for i, d in enumerate(DIRECTIONS, 1):
            lists.cell(row=i, column=2, value=d)
        n = len(sample["articles"]) + 1
        for field, ref in (("study_design", f"lists!$A$1:$A${len(listed)}"),
                           ("finding_direction", f"lists!$B$1:$B${len(DIRECTIONS)}")):
            col = get_column_letter(head.index(field) + 1)
            dv = DataValidation(type="list", formula1=f"={ref}", allow_blank=True)
            ws.add_data_validation(dv)
            dv.add(f"{col}2:{col}{n}")
        info = wb.create_sheet("instructions")
        for i, line in enumerate(_INSTRUCTIONS, 1):
            info.cell(row=i, column=1, value=line)
        info.column_dimensions["A"].width = 120
        wb.save(path)
        print(f"wrote {path}")
    return 0


def _read_sheet(path: str) -> dict[str, dict]:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["articles"]
    rows = list(ws.iter_rows(values_only=True))
    head = [str(h) if h is not None else "" for h in rows[0]]
    out = {}
    for r in rows[1:]:
        rec = dict(zip(head, r, strict=False))
        if rec.get("id") is None:
            continue
        out[str(int(rec["id"]))] = {f: rec.get(f) for f in FIELDS}
    return out


def _filled(rec: dict) -> bool:
    return any(rec.get(f) not in (None, "") for f in FIELDS)


def cmd_rerun(args: argparse.Namespace) -> int:
    """The same articles extracted again by the extraction's own call, for the run-to-run
    variability. Paid: one model call per article (--go to send)."""
    with open(os.path.join(args.out, "sample.json"), encoding="utf-8") as fh:
        sample = json.load(fh)
    n = len(sample["articles"])
    if not args.go:
        print(f"Dry run: {n} PICO extractions would be paid for. Add --go to send.")
        return 0
    from llm_usage import MeteredOpenAI

    from api.pico_map import PicoUnreadable, extract_pico
    client = MeteredOpenAI(api_key=os.environ.get("OPENAI_API_KEY", ""), timeout=90.0,
                           purpose="pico_gold_rerun")
    out = {}
    for a in sample["articles"]:
        try:
            pico, _src = extract_pico(client, a["title"], a["abstract"], label="PICO gold rerun")
            out[str(a["id"])] = pico
        except PicoUnreadable as e:
            out[str(a["id"])] = {"unreadable": str(e)[:200]}
    with open(os.path.join(args.out, "extraction_rerun.json"), "w", encoding="utf-8") as fh:
        json.dump({"config": _extraction_config(), "ran_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"), "pico": out}, fh, ensure_ascii=False, indent=1)
    print(f"wrote {args.out}/extraction_rerun.json ({len(out)} articles)")
    return 0


def score(out_dir: str) -> dict[str, Any]:
    with open(os.path.join(out_dir, "sample.json"), encoding="utf-8") as fh:
        sample = json.load(fh)
    with open(os.path.join(out_dir, "extraction.json"), encoding="utf-8") as fh:
        model = json.load(fh)
    listed = designs()
    weights = {str(a["id"]): float(a.get("weight") or 1.0) for a in sample["articles"]}
    sheets = {}
    for path in sorted(glob.glob(os.path.join(out_dir, "annotation_*.xlsx"))):
        who = os.path.basename(path)[len("annotation_"):-len(".xlsx")]
        sheets[who] = _read_sheet(path)
    if not sheets:
        raise SystemExit(f"no annotation_*.xlsx in {out_dir}")
    report: dict[str, Any] = {"sample": {k: sample[k] for k in ("scenario_id", "seed", "drawn_at",
                                                                  "extraction_config", "population",
                                                                  "strata")},
                              "match_f1": MATCH_F1, "annotators": {}, "model_vs_annotator": {},
                              "between_annotators": {}, "between_runs": None}
    for who, rows in sheets.items():
        done = [i for i in weights if i in rows and _filled(rows[i])]
        report["annotators"][who] = {"filled": len(done), "of": len(weights)}
        report["model_vs_annotator"][who] = {
            f: score_field(f, [(rows[i].get(f), (model.get(i) or {}).get(f), weights[i]) for i in done],
                           listed)
            for f in FIELDS}
    names = sorted(sheets)
    for x in range(len(names)):
        for y in range(x + 1, len(names)):
            a, b = sheets[names[x]], sheets[names[y]]
            both = [i for i in weights if i in a and i in b and _filled(a[i]) and _filled(b[i])]
            report["between_annotators"][f"{names[x]}~{names[y]}"] = {
                f: agreement_between(f, [a[i].get(f) for i in both], [b[i].get(f) for i in both], listed)
                for f in FIELDS}
    rerun_path = os.path.join(out_dir, "extraction_rerun.json")
    if os.path.exists(rerun_path):
        with open(rerun_path, encoding="utf-8") as fh:
            rerun = json.load(fh)
        ids = [i for i in weights if i in model and "unreadable" not in (rerun["pico"].get(i) or {"unreadable": 1})]
        report["between_runs"] = {
            "config": rerun.get("config"), "same_config": rerun.get("config") == sample["extraction_config"],
            "fields": {f: agreement_between(f, [model[i].get(f) for i in ids],
                                            [rerun["pico"][i].get(f) for i in ids], listed)
                       for f in FIELDS}}
    return report


def cmd_score(args: argparse.Namespace) -> int:
    report = score(args.out)
    for who, fields in report["model_vs_annotator"].items():
        filled = report["annotators"][who]
        print(f"\nModel against {who} ({filled['filled']} of {filled['of']} articles annotated):")
        print(f"  {'field':<18} {'agree':>6} {'omit':>6} {'unsupp':>7} {'mismatch':>9} {'F1':>6}  (weighted agree)")
        for f, s in fields.items():
            r, w = s["rates"], s["weighted_rates"]
            f1 = s["mean_f1_when_both_wrote"]
            print(f"  {f:<18} {r['agreement'] or 0:>6.2f} {r['omission'] or 0:>6.2f} "
                  f"{r['unsupported'] or 0:>7.2f} {r['mismatch'] or 0:>9.2f} "
                  f"{(f1 if f1 is not None else float('nan')):>6.2f}  ({w['agreement'] or 0:.2f})")
    for pair, fields in report["between_annotators"].items():
        print(f"\nBetween annotators {pair}:")
        for f, s in fields.items():
            k = s.get("kappa", s.get("kappa_on_presence"))
            print(f"  {f:<18} kappa {k if k is not None else 'n/a'}  agreement {s['percent_agreement']}")
    if report["between_runs"]:
        print(f"\nBetween two runs of the model (same configuration: {report['between_runs']['same_config']}):")
        for f, s in report["between_runs"]["fields"].items():
            print(f"  {f:<18} agreement {s['percent_agreement']}")
    path = os.path.join(args.out, "report.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)
    print(f"\nWritten: {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--scenario", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--n", type=int, default=100)
    s.add_argument("--seed", type=int, default=20261031)
    s.add_argument("--force", action="store_true")
    h = sub.add_parser("sheets")
    h.add_argument("--out", required=True)
    h.add_argument("--annotators", required=True, help="initials, comma separated: EO,CB")
    h.add_argument("--force", action="store_true")
    r = sub.add_parser("rerun")
    r.add_argument("--out", required=True)
    r.add_argument("--go", action="store_true")
    c = sub.add_parser("score")
    c.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    return {"sample": cmd_sample, "sheets": cmd_sheets, "rerun": cmd_rerun, "score": cmd_score}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
