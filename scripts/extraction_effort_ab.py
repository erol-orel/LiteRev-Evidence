#!/usr/bin/env python3
"""Does the structured extraction lose anything at a lower reasoning effort? Measure it.

From 30 October to 3 December 2026 every chat call reasoned at effort "high": the extraction
wrote some 7,000 output tokens per paper, most of them reasoning nobody reads, and on 2 December
the owner's card paid seven $10 top-ups. The effort went back to "none" (the design baseline:
temperature 0, seed 42), and the question the owner asked is the right one: what does that cost
in quality? The accuracy of this extraction has never been measured, at either level
(docs/handoff-extraction.md), so this measures the next best thing, on the papers themselves:

  1. draw a sample of articles already extracted at the stored effort (by default, those of
     13 November to 3 December 2026, on OpenAI at "high"), whose prompt (`prompt_sha`) and text
     (`n_chars`) are still the ones the scenario would send today;
  2. read each one again, nothing stored, at the effort to test (`--effort`, default none),
     and, as the noise floor, at the stored effort again (`--baseline`, default high): two runs
     at the SAME effort do not agree perfectly either, and a difference smaller than that one
     is no difference;
  3. compare each answer with the stored one, field by field (`compare`): the reference fields,
     the coverage flags, the observation rows matched by sheet, covariate, group and disease,
     their values, and how many quotes are found in the text (`quote_verified`: a quote not
     found is the closest this extraction has to a hallucination).

What it prints is counts and rates only (the server's logs are public): never a title, a value,
a quote nor an article id. `--out FILE` writes the per-article comparison to a file on the
machine that runs it, for a person to read.

Paid: one call per article and per arm, metered under the purpose `extraction_effort_ab`, at the
standard tier, under the daily ceiling like any call. `--budget-usd` (default 1.50) stops the run
once its own calls have cost that much.

  python3 scripts/extraction_effort_ab.py --n 30
  python3 scripts/extraction_effort_ab.py --n 30 --effort low --baseline none --out /tmp/ab.json

`--effort local` tests the open model of the university's server instead (`local_provider`,
LOCAL_LLM_BASE_URL and LOCAL_LLM_MODEL set on the machine that runs it), whatever the panel's
LLM_LOCAL_ROLES says, at no cost per token and without the fallback to OpenAI, so that every
answer measured is the local model's own:

  python3 scripts/extraction_effort_ab.py --n 30 --effort local --baseline none
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import unicodedata
from collections import Counter
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
#: The window of the extractions made at "high" on OpenAI: the provider back on OpenAI on
#: 13 November 2026 at 03:38 UTC, the effort set to none on 3 December at 06:39 UTC.
DEFAULT_SINCE = "2026-11-13T03:38:00+00:00"
DEFAULT_UNTIL = "2026-12-03T06:39:00+00:00"
#: Two numbers within this relative distance are the same value (a rounding, 12.5 and 12.50).
REL_TOL = 0.01


# ── Comparing two extractions (pure) ──────────────────────────────────────────

def _norm(v: Any) -> str:
    s = unicodedata.normalize("NFKD", str(v or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9%.]+", " ", s).strip()


def _empty(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _same_number(a: Any, b: Any) -> bool:
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return False
    return math.isclose(fa, fb, rel_tol=REL_TOL, abs_tol=1e-9)


def field_verdict(old: Any, new: Any) -> str:
    """same, both_empty, missed (stored had it, the new read did not), added (the reverse), or
    differs."""
    if _empty(old) and _empty(new):
        return "both_empty"
    if _empty(new):
        return "missed"
    if _empty(old):
        return "added"
    if isinstance(old, bool) or isinstance(new, bool):
        return "same" if bool(old) == bool(new) else "differs"
    if isinstance(old, (int, float)) or isinstance(new, (int, float)):
        return "same" if _same_number(old, new) else "differs"
    return "same" if _norm(old) == _norm(new) else "differs"


def _row_key(o: dict) -> tuple:
    return (o.get("sheet"), _norm(o.get("covariate")), _norm(o.get("group")), _norm(o.get("disease")))


def compare(old: dict, new: dict) -> dict[str, Any]:
    """The stored extraction `old` against a new read `new` (both `parse_extraction` records):
    {"ref": {field: verdict}, "coverage": {flag: verdict}, "rows": {...}}. Rows are matched on
    (sheet, covariate, group, disease), normalized; a matched row's value is compared as a field."""
    ref_o, ref_n = old.get("ref") or {}, new.get("ref") or {}
    ref = {k: field_verdict(ref_o.get(k), ref_n.get(k)) for k in sorted(set(ref_o) | set(ref_n))}
    cov_o, cov_n = old.get("coverage") or {}, new.get("coverage") or {}
    coverage = {k: ("same" if bool(cov_o.get(k)) == bool(cov_n.get(k)) else "differs")
                for k in sorted(set(cov_o) | set(cov_n))}
    rows_o = [o for o in old.get("observations") or [] if isinstance(o, dict)]
    rows_n = [o for o in new.get("observations") or [] if isinstance(o, dict)]
    left = Counter(_row_key(o) for o in rows_o)
    right = Counter(_row_key(o) for o in rows_n)
    matched = sum((left & right).values())
    by_key_o: dict[tuple, list] = {}
    for o in rows_o:
        by_key_o.setdefault(_row_key(o), []).append(o)
    values: Counter = Counter()
    for o in rows_n:
        pool = by_key_o.get(_row_key(o))
        if pool:
            values[field_verdict(pool.pop(0).get("value"), o.get("value"))] += 1
    return {
        "ref": ref, "coverage": coverage,
        "rows": {"old": len(rows_o), "new": len(rows_n), "matched": matched,
                 "old_numeric": sum(1 for o in rows_o if o.get("value") is not None),
                 "new_numeric": sum(1 for o in rows_n if o.get("value") is not None),
                 "old_quotes_verified": sum(1 for o in rows_o if o.get("quote_verified")),
                 "new_quotes_verified": sum(1 for o in rows_n if o.get("quote_verified")),
                 "matched_values": dict(values)},
    }


def summarize(comparisons: list[dict]) -> dict[str, Any]:
    """The comparisons of one arm, added up: per reference field and coverage flag, the count of
    each verdict; for the rows, the totals, the recall of the stored rows in the new reads
    (matched / old), their precision (matched / new), and the share of matched values that agree."""
    ref: dict[str, Counter] = {}
    cov: Counter = Counter()
    rows: Counter = Counter()
    values: Counter = Counter()
    for c in comparisons:
        for k, v in c["ref"].items():
            ref.setdefault(k, Counter())[v] += 1
        for v in c["coverage"].values():
            cov[v] += 1
        for k, v in c["rows"].items():
            if k == "matched_values":
                values.update(v)
            else:
                rows[k] += v
    agree = values["same"] + values["both_empty"]
    judged = sum(values.values())
    ref_agree = sum(c["same"] + c["both_empty"] for c in ref.values())
    ref_all = sum(sum(c.values()) for c in ref.values())
    return {
        "articles": len(comparisons),
        "ref_agreement": round(ref_agree / ref_all, 3) if ref_all else None,
        "ref": {k: dict(v) for k, v in sorted(ref.items())},
        "coverage_agreement": round(cov["same"] / sum(cov.values()), 3) if cov else None,
        "rows": dict(rows),
        "row_recall": round(rows["matched"] / rows["old"], 3) if rows["old"] else None,
        "row_precision": round(rows["matched"] / rows["new"], 3) if rows["new"] else None,
        "value_agreement": round(agree / judged, 3) if judged else None,
        "values": dict(values),
        "quotes_verified_old": round(rows["old_quotes_verified"] / rows["old"], 3) if rows["old"] else None,
        "quotes_verified_new": round(rows["new_quotes_verified"] / rows["new"], 3) if rows["new"] else None,
    }


# ── Drawing the sample and reading it again (paid) ────────────────────────────

def _candidates(engine, model: str, since: str, until: str, seed: str, limit: int) -> list[dict]:
    """Articles extracted on `model` in the window, cleanly (neither condensed, salvaged nor cut),
    in a scenario that still counts them: (scenario, article) pairs in a seeded random order."""
    from sqlalchemy import text
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT DISTINCT ON (d.id) ars.scenario_id, d.id, d.title, d.abstract, d.extraction_json
            FROM literature_document d
            JOIN article_scenarios ars ON ars.document_id = d.id
            WHERE d.extraction_json IS NOT NULL
              AND d.extraction_json->>'model' = :model
              AND (d.extraction_json->>'extracted_at')::timestamptz >= CAST(:since AS timestamptz)
              AND (d.extraction_json->>'extracted_at')::timestamptz < CAST(:until AS timestamptz)
              AND COALESCE(d.extraction_json->>'condensed', 'false') = 'false'
              AND COALESCE(d.extraction_json->>'salvaged', 'false') = 'false'
              AND COALESCE(d.extraction_json->>'cut_answer', 'false') = 'false'
            ORDER BY d.id, ars.scenario_id
        """), {"model": model, "since": since, "until": until}).mappings().all()
    out = [dict(r) for r in rows]
    out.sort(key=lambda r: hashlib.sha256(f"{seed}:{r['id']}".encode()).hexdigest())
    return out[:limit]


def _forcing(client, effort: str, spent: list):
    """The client's chat surface, sending `effort` whatever the panel says, and adding what each
    call cost to `spent`."""
    import threading

    import llm_usage
    inner = client.chat.completions.create
    lock = threading.Lock()
    local = llm_usage.local_model_for("bulk") if effort == "local" else None

    def create(**kw):
        resp = inner(**({**kw, "model": local} if local else {**kw, "reasoning_effort": effort}))
        u = getattr(resp, "usage", None)
        p, c, _ = llm_usage._usage_fields(u)
        with lock:
            spent[0] += llm_usage.cost_usd(local or kw.get("model") or "", p, c)
            spent[1] += 1
            spent[2] += c
        return resp
    client.chat.completions.create = create
    return client


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--n", type=int, default=30, help="articles to read again (default 30)")
    ap.add_argument("--effort", choices=EFFORTS + ("local",), default="none",
                    help="the effort to test, or local: the university's open model")
    ap.add_argument("--baseline", choices=EFFORTS + ("skip",), default="high",
                    help="the stored effort read again, for the noise floor; skip: no baseline")
    ap.add_argument("--since", default=DEFAULT_SINCE)
    ap.add_argument("--until", default=DEFAULT_UNTIL)
    ap.add_argument("--seed", default="effort-ab-2026-12-03")
    ap.add_argument("--budget-usd", type=float, default=1.50)
    ap.add_argument("--workers", type=int, default=6, help="calls in flight (default 6)")
    ap.add_argument("--out", default="", help="write the per-article comparisons here (local file)")
    a = ap.parse_args(argv)

    from env_files import load_env
    load_env()
    import llm_usage
    from api import extraction as EX
    from api.codebook import codebook_prompt, get_codebook
    from api.core import engine
    from api.scenario_store import _get_user_scenario_or_404
    llm_usage.configure(engine)

    if a.effort == "local":
        if not llm_usage.local_model_for("bulk"):
            print("== no local server or model is set here (LOCAL_LLM_BASE_URL, LOCAL_LLM_MODEL)")
            return 1
        # Every answer measured is the local model's own, never OpenAI's in its place.
        os.environ["LOCAL_LLM_FALLBACK"] = "off"
    model = llm_usage.remote_model_for("bulk")
    if llm_usage.is_claude_model(model):
        print("== the bulk role is on Claude: this measures OpenAI's effort, nothing to do")
        return 1
    pool = _candidates(engine, model, a.since, a.until, a.seed, max(a.n * 6, 60))
    print(f"== model {model} | window {a.since} .. {a.until} | candidates drawn {len(pool)}")
    systems: dict[str, tuple[str, str, str | None]] = {}
    arms = [a.effort] + ([] if a.baseline == "skip" else [a.baseline])
    spent = {arm: [0.0, 0, 0] for arm in arms}
    results: dict[str, list[dict]] = {arm: [] for arm in arms}
    skipped: Counter = Counter()
    clients = {arm: _forcing(llm_usage.MeteredOpenAI(timeout=EX._LLM_TIMEOUT_S, max_retries=0,
                                                     purpose="extraction_effort_ab"), arm, spent[arm])
               for arm in arms}
    chosen: list[tuple[dict, dict, dict, str, str | None]] = []
    for row in pool:
        if len(chosen) >= a.n:
            break
        old = row["extraction_json"] if isinstance(row["extraction_json"], dict) else json.loads(row["extraction_json"])
        sid = row["scenario_id"]
        if sid not in systems:
            system = EX._EXTRACTION_SYSTEM + codebook_prompt(get_codebook(sid)["nodes"])
            try:
                hint = (_get_user_scenario_or_404(sid) or {}).get("name")
            except Exception:                                # noqa: BLE001 - the hint is optional
                hint = None
            systems[sid] = (system, hashlib.sha256(system.encode("utf-8")).hexdigest()[:10], hint)
        system, sha, hint = systems[sid]
        if old.get("prompt_sha") != sha:
            skipped["prompt_changed"] += 1
            continue
        with engine.connect() as conn:
            info = EX._article_text_info(conn, row)
        if int(old.get("n_chars") or -1) != len(info["text"]):
            skipped["text_changed"] += 1
            continue
        chosen.append((row, old, info, system, hint))
    kept = len(chosen)

    def read(job):
        (row, old, info, system, hint), arm = job
        if sum(s[0] for s in spent.values()) >= a.budget_usd:
            return arm, None, "budget"
        try:
            new = EX.extract_article(clients[arm], row, info["text"], info["source"], info["truncated"],
                                     hint, system, text_info=info)
        except Exception as e:                               # noqa: BLE001 - counted, never fatal
            return arm, None, type(e).__name__
        return arm, {"source": info["source"], **compare(old, new)}, None

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as pool_x:
        for arm, result, failure in pool_x.map(read, [(c, arm) for c in chosen for arm in arms]):
            if failure:
                skipped[f"{arm}:{failure}"] += 1
            else:
                results[arm].append(result)
    print(f"== articles read again {kept} | skipped {dict(skipped)}")
    for arm in arms:
        cost, calls, out_tokens = spent[arm]
        s = summarize(results[arm])
        label = (f"{arm} (tested: {llm_usage.local_model_for('bulk')})" if arm == "local"
                 else f"{arm} (tested)" if arm == a.effort else f"{arm} (stored effort again, the noise floor)")
        print(f"== arm {label}: calls {calls} | ${cost:.3f} | output tokens per call "
              f"{(out_tokens / calls if calls else 0):.0f}")
        for k in ("articles", "ref_agreement", "coverage_agreement", "row_recall", "row_precision",
                  "value_agreement", "quotes_verified_old", "quotes_verified_new"):
            print(f"   {k}: {s[k]}")
        print(f"   rows: {s['rows']}")
        print(f"   values: {s['values']}")
        for field, verdicts in s["ref"].items():
            print(f"   ref.{field}: {verdicts}")
        by_source = Counter(r["source"] for r in results[arm])
        print(f"   read from: {dict(by_source)}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump({arm: results[arm] for arm in arms}, f, ensure_ascii=False, indent=1)
        print(f"== per-article comparisons written to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
