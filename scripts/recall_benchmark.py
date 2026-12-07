#!/usr/bin/env python3
"""The search recall benchmark: how many of a systematic review's studies LiteRev finds.

Each reference set in `benchmarks/recall/` is a Cochrane review of the CLEF eHealth TAR
collection (`scripts/build_recall_references.py`): its question, and the studies it kept, at
title and abstract screening (`screened_in`) and in the final review (`included`). A scenario
is built on the review's question, the way the interface builds one (strategy, scenario,
full pipeline), and its corpus is then read for each reference study, to the furthest stage
the study reached:

  library    a record of the study is in the library (by PMID, DOI or normalised title)
  scenario   the scenario's search brought it in (a link to the scenario)
  relevant   it passes the relevance gate every extraction reads (similarity threshold,
             rerank threshold, an abstract, not excluded by a reviewer)
  included   a reviewer, or the AI screening, included it

The recall at a stage is the share of the review's studies that reached it; a study that
stopped earlier is listed with the stage and the reason. The corpus size and the relevant
subset's size go with every figure: a recall of 0.95 over 40,000 records and over 400 are not
the same result. The report also records what produced the figure (the scenario's query and
strategy, the sources' counts and caps, its threshold, the commit), so that it can be
reproduced and compared.

  python3 scripts/recall_benchmark.py list
  python3 scripts/recall_benchmark.py question CD011420
  # Build the scenario (costs one full pipeline of LLM budget; --go to send):
  LITEREV_API_KEY=... python3 scripts/recall_benchmark.py create CD011420 --base https://literev-scenario.com/api --go
  # Once its pipeline is done, on the server (read-only, needs DB_URL):
  python3 scripts/recall_benchmark.py score --pair CD011420=usr-xxxx --out benchmarks/results

docs/recall-benchmark.md says how to run it, read it, and what it does not measure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timezone
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REFERENCE_DIR = os.path.join(ROOT, "benchmarks", "recall")
STAGES = ("library", "scenario", "relevant", "included")
LEVELS = ("included", "screened_in")
#: A title shorter than this matches too many works to identify one (the title index uses the
#: same floor, api/schema_boot.py).
TITLE_MATCH_MIN = 20


# ── Reference sets ─────────────────────────────────────────────────────────────────────


def reference_path(ref: str) -> str:
    return ref if ref.endswith(".json") and os.path.exists(ref) else os.path.join(REFERENCE_DIR, f"{ref}.json")


def load_reference(ref: str) -> dict:
    path = reference_path(ref)
    with open(path, "rb") as fh:
        raw = fh.read()
    data = json.loads(raw)
    data["_sha256"] = hashlib.sha256(raw).hexdigest()
    data["_path"] = os.path.relpath(path, ROOT)
    return data


def reference_ids() -> list[str]:
    if not os.path.isdir(REFERENCE_DIR):
        return []
    return sorted(f[:-5] for f in os.listdir(REFERENCE_DIR) if f.endswith(".json"))


def question_of(ref: dict) -> str:
    """What is typed as the scenario's question: the review's title, and its objective when the
    collection gives one (the diagnostic accuracy reviews)."""
    q = ref["title"].strip().rstrip(".")
    objective = (ref.get("objective") or "").strip()
    # The primary objectives only: the secondary ones (heterogeneity, comparisons) widen the
    # question past what the review searched for.
    objective = re.split(r"\bsecondary objectives?\b", objective, maxsplit=1, flags=re.I)[0].strip()
    if objective:
        objective = re.sub(r"^(primary objectives?|objectives?)\s*", "", objective, flags=re.I)
        q = f"{q}. {objective}"
    return q


# ── Matching and stages (pure) ─────────────────────────────────────────────────────────


def norm_title(title: str | None) -> str:
    """The library's `title_norm` (api/documents.py `_normalize_title`), computed the same way."""
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def norm_doi(doi: str | None) -> str:
    d = (doi or "").strip().lower()
    d = re.sub(r"^https?://(dx\.)?doi\.org/", "", d)
    return d.rstrip(".,; ")


def match_records(records: list[dict], docs: list[dict]) -> dict[str, set[int]]:
    """For each reference record (by PMID), the library rows that are the same work: same
    PMID, same DOI, or same normalised title of at least TITLE_MATCH_MIN characters; a
    duplicate row brings its canonical row with it, which is the one a scenario links."""
    by_pmid: dict[str, set[int]] = {}
    by_doi: dict[str, set[int]] = {}
    by_title: dict[str, set[int]] = {}
    canonical: dict[int, int] = {}
    for d in docs:
        if d.get("pmid"):
            by_pmid.setdefault(str(d["pmid"]).strip(), set()).add(d["id"])
        ext = str(d.get("external_id") or "")
        if ext.startswith("pmid:"):
            by_pmid.setdefault(ext[5:].strip(), set()).add(d["id"])
        if d.get("doi"):
            by_doi.setdefault(norm_doi(d["doi"]), set()).add(d["id"])
        if d.get("title_norm") and len(d["title_norm"]) >= TITLE_MATCH_MIN:
            by_title.setdefault(d["title_norm"], set()).add(d["id"])
        if d.get("is_duplicate") and d.get("canonical_id"):
            canonical[d["id"]] = d["canonical_id"]
    out: dict[str, set[int]] = {}
    for r in records:
        ids = set(by_pmid.get(str(r["pmid"]), set()))
        if r.get("doi"):
            ids |= by_doi.get(norm_doi(r["doi"]), set())
        tn = norm_title(r.get("title"))
        if len(tn) >= TITLE_MATCH_MIN:
            ids |= by_title.get(tn, set())
        ids |= {canonical[i] for i in ids if i in canonical}
        out[str(r["pmid"])] = ids
    return out


def stage_of(matched: set[int], links: dict[int, dict], thr: float, rthr: float) -> tuple[str | None, str]:
    """The furthest stage a study reached, and why it stopped there.

    `links`: the scenario's links among the matched rows, each with `relevant` (the gate),
    `status`, `has_abstract`, `similarity_score`, `rerank_score`, `is_duplicate`."""
    if not matched:
        return None, "not in the library: no source of the search returned it, or it was never searched"
    mine = [links[i] for i in matched if i in links]
    if not mine:
        return "library", "in the library, not in this scenario: the scenario's search did not bring it in"
    if any(l.get("status") == "included" for l in mine):
        return "included", "included"
    if any(l.get("relevant") for l in mine):
        return "relevant", "relevant, not (yet) included by screening"
    best = max(mine, key=lambda l: (l.get("similarity_score") or 0.0))
    if best.get("status") == "excluded":
        why = "excluded by a reviewer or the AI screening"
    elif best.get("is_duplicate"):
        why = "linked only through a row marked duplicate"
    elif not best.get("has_abstract"):
        why = "no abstract: the score reads the title only, so it stays out until included by hand"
    elif (best.get("similarity_score") or 0.0) < thr:
        why = f"similarity {best.get('similarity_score') or 0.0:.3f} below the threshold {thr:.3f}"
    elif best.get("rerank_score") is not None and best["rerank_score"] < rthr:
        why = f"rerank score {best['rerank_score']:.3f} below the rerank threshold {rthr:.3f}"
    else:
        why = "below the relevance gate"
    return "scenario", why


def summarise(n: int, stages: list[str | None]) -> dict[str, Any]:
    """How many reached at least each stage, and the recall at each."""
    order = {s: i for i, s in enumerate(STAGES)}
    reached = {s: sum(1 for st in stages if st is not None and order[st] >= order[s]) for s in STAGES}
    return {"n": n, "reached": reached,
            "recall": {s: (round(reached[s] / n, 4) if n else None) for s in STAGES}}


def pool(results: list[dict]) -> dict[str, Any]:
    """Micro (all studies together) and macro (the mean of the reviews) recall."""
    n = sum(r["summary"]["n"] for r in results)
    micro = {s: (round(sum(r["summary"]["reached"][s] for r in results) / n, 4) if n else None)
             for s in STAGES}
    per = [r["summary"]["recall"] for r in results if r["summary"]["n"]]
    macro = {s: (round(sum(p[s] for p in per) / len(per), 4) if per else None) for s in STAGES}
    return {"reviews": len(results), "studies": n, "micro": micro, "macro": macro}


# ── Reading the database (read-only) ───────────────────────────────────────────────────


def _library_rows(conn, records: list[dict]) -> list[dict]:
    from sqlalchemy import text
    pmids = sorted({str(r["pmid"]) for r in records})
    dois = sorted({norm_doi(r["doi"]) for r in records if r.get("doi")})
    tns = sorted({t for t in (norm_title(r.get("title")) for r in records) if len(t) >= TITLE_MATCH_MIN})
    rows = conn.execute(text("""
        SELECT id, pmid, external_id, doi, title_norm, is_duplicate, canonical_id
          FROM literature_document
         WHERE pmid = ANY(:pmids)
            OR external_id = ANY(:ext)
            OR regexp_replace(lower(btrim(doi)), '^https?://(dx\\.)?doi\\.org/', '') = ANY(:dois)
            OR title_norm = ANY(:tns)
    """), {"pmids": pmids, "ext": [f"pmid:{p}" for p in pmids], "dois": dois, "tns": tns}).mappings().all()
    rows = [dict(r) for r in rows]
    # The canonical rows of matched duplicates, which a scenario links instead.
    extra = sorted({r["canonical_id"] for r in rows if r.get("is_duplicate") and r.get("canonical_id")}
                   - {r["id"] for r in rows})
    if extra:
        rows += [dict(r) for r in conn.execute(text(
            "SELECT id, pmid, external_id, doi, title_norm, is_duplicate, canonical_id "
            "FROM literature_document WHERE id = ANY(:ids)"), {"ids": extra}).mappings().all()]
    return rows


def _links(conn, sid: str, ids: list[int], thr: float) -> dict[int, dict]:
    from sqlalchemy import text

    from api.scenario_store import has_abstract_sql, relevant_gate_sql, screening_status_sql
    if not ids:
        return {}
    rows = conn.execute(text(f"""
        SELECT ars.document_id, ars.similarity_score, ars.rerank_score,
               {screening_status_sql('d', 'ars')} AS status,
               {has_abstract_sql('d')} AS has_abstract,
               d.is_duplicate,
               ({relevant_gate_sql('d', 'ars', ':thr')}) AS relevant
          FROM article_scenarios ars
          JOIN literature_document d ON d.id = ars.document_id
         WHERE ars.scenario_id = :sid AND ars.document_id = ANY(:ids)
    """), {"sid": sid, "ids": ids, "thr": thr}).mappings().all()
    return {r["document_id"]: dict(r) for r in rows}


def _corpus(conn, sid: str, thr: float) -> dict[str, int]:
    from sqlalchemy import text

    from api.scenario_store import relevant_gate_sql, screening_status_sql
    row = conn.execute(text(f"""
        SELECT count(*) AS records,
               count(*) FILTER (WHERE {relevant_gate_sql('d', 'ars', ':thr')}) AS relevant,
               count(*) FILTER (WHERE {screening_status_sql('d', 'ars')} = 'included') AS included
          FROM article_scenarios ars
          JOIN literature_document d ON d.id = ars.document_id
         WHERE ars.scenario_id = :sid AND d.is_duplicate IS NOT TRUE
    """), {"sid": sid, "thr": thr}).mappings().first()
    return {k: int(row[k] or 0) for k in ("records", "relevant", "included")}


def _jsonable(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, (dict, list, str, int, float, bool)) or v is None:
        return v
    return str(v)


def _provenance(conn, sid: str) -> dict[str, Any]:
    """What produced the figure: the scenario as searched, its sources and caps, the code."""
    from sqlalchemy import text
    row = conn.execute(text("SELECT * FROM user_scenarios WHERE id = :sid"), {"sid": sid}).mappings().first()
    if row is None:
        raise SystemExit(f"{sid}: no such scenario")
    keep = ("name", "query", "mode", "filters", "search_strategy", "created_at", "updated_at",
            "pipeline_status", "pipeline_done_at", "pipeline_done_sha", "populate_status",
            "populate_interrupted_at", "scoring_question")
    scen = {k: _jsonable(row[k]) for k in keep if k in row}
    prisma = None
    try:
        from api.search import _load_prisma_identification
        prisma = _load_prisma_identification(sid)
    except Exception as e:                                  # noqa: BLE001
        prisma = {"unreadable": type(e).__name__}
    try:
        sha = subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True,
                             text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        sha = None
    return {"scenario": scen, "prisma_identification": _jsonable(prisma), "code_commit": sha,
            "scored_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def score_one(conn, ref: dict, sid: str, level: str = "included") -> dict[str, Any]:
    from api.scenario_store import _get_scenario_rerank_threshold, scenario_threshold_info
    records = ref[level]
    thr_info = scenario_threshold_info(sid)
    thr, rthr = thr_info["threshold"], _get_scenario_rerank_threshold(sid)
    docs = _library_rows(conn, records)
    matched = match_records(records, docs)
    links = _links(conn, sid, sorted({i for ids in matched.values() for i in ids}), thr)
    studies, stages = [], []
    for r in records:
        st, why = stage_of(matched[str(r["pmid"])], links, thr, rthr)
        stages.append(st)
        studies.append({"pmid": r["pmid"], "doi": r.get("doi"), "year": r.get("year"),
                        "title": r.get("title"), "stage": st, "why": why})
    return {
        "reference": ref["id"], "reference_title": ref["title"], "kind": ref.get("kind"),
        "reference_file": ref["_path"], "reference_sha256": ref["_sha256"],
        "reference_window": ref.get("search_window"), "level": level, "scenario": sid,
        "threshold": thr_info, "rerank_threshold": rthr,
        "corpus": _corpus(conn, sid, thr),
        "summary": summarise(len(records), stages),
        "studies": studies,
        "provenance": _provenance(conn, sid),
    }


# ── Commands ───────────────────────────────────────────────────────────────────────────


def cmd_list(args) -> int:
    for rid in reference_ids():
        ref = load_reference(rid)
        print(f"{rid}  {ref.get('kind', ''):<12} included {len(ref['included']):>3}  "
              f"screened in {len(ref['screened_in']):>4}  {ref['title'][:70]}")
    return 0


def cmd_question(args) -> int:
    ref = load_reference(args.reference)
    print(question_of(ref))
    win = ref.get("search_window") or {}
    if win:
        print(f"\n(the review searched {win.get('start')} to {win.get('end') or 'its search date'};"
              " LiteRev searches without a date limit, a superset)", file=sys.stderr)
    return 0


def _api_key() -> str:
    key = os.environ.get("LITEREV_API_KEY") or os.environ.get("WRITE_API_KEY") or ""
    if not key:
        raise SystemExit("LITEREV_API_KEY (or WRITE_API_KEY) is needed: every route needs a key")
    return key


def cmd_create(args) -> int:
    """The interface's three calls: the strategy from the question, the scenario (pinned, with
    that strategy), the full pipeline. Costs one full pipeline of LLM budget: --go sends."""
    import requests
    ref = load_reference(args.reference)
    question = question_of(ref)
    name = f"Benchmark {ref['id']}: {ref['title']}"[:255]
    base = args.base.rstrip("/")
    print(f"Scenario: {name}\nQuestion: {question}\nAt: {base}")
    if not args.go:
        print("Dry run: nothing sent. Add --go to build it (one full pipeline of LLM budget).")
        return 0
    h = {"X-API-Key": _api_key(), "Content-Type": "application/json"}
    s = requests.post(f"{base}/search-strategy", json={"query": question, "lang": "en"}, headers=h, timeout=180)
    s.raise_for_status()
    c = requests.post(f"{base}/user-scenarios?lang=en", headers=h, timeout=120, json={
        "name": name, "query": question, "mode": "hybrid", "pinned": True,
        "search_strategy": s.json(), "filters": {}})
    c.raise_for_status()
    sid = c.json()["id"]
    p = requests.post(f"{base}/user-scenarios/{sid}/pipeline?lang=en", headers=h, timeout=120)
    print(f"Created {sid}; pipeline: HTTP {p.status_code} {p.text[:200]}")
    print(f"When its pipeline is done: python3 scripts/recall_benchmark.py score --pair {ref['id']}={sid}")
    return 0 if p.ok else 1


def _table(results: list[dict], pooled: dict) -> str:
    lines = ["| review | kind | n | library | scenario | relevant | included | corpus | relevant set |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in results:
        s, rec = r["summary"], r["summary"]["recall"]
        lines.append(f"| {r['reference']} | {r.get('kind') or ''} | {s['n']} | "
                     + " | ".join(f"{rec[k]:.2f}" if rec[k] is not None else "n/a" for k in STAGES)
                     + f" | {r['corpus']['records']} | {r['corpus']['relevant']} |")
    for label in ("micro", "macro"):
        v = pooled[label]
        lines.append(f"| all ({label}) | | {pooled['studies']} | "
                     + " | ".join(f"{v[k]:.2f}" if v[k] is not None else "n/a" for k in STAGES) + " | | |")
    return "\n".join(lines)


def cmd_score(args) -> int:
    from api.core import engine
    pairs = []
    for p in args.pair:
        ref_id, _, sid = p.partition("=")
        if not ref_id or not sid:
            raise SystemExit(f"--pair REFERENCE=SCENARIO, got {p!r}")
        pairs.append((ref_id, sid))
    results = []
    with engine.connect() as conn:
        for ref_id, sid in pairs:
            results.append(score_one(conn, load_reference(ref_id), sid, args.level))
    pooled = pool(results)
    print(_table(results, pooled))
    for r in results:
        missed = [s for s in r["studies"] if s["stage"] not in ("relevant", "included")]
        if missed:
            print(f"\n{r['reference']}: {len(missed)} of {r['summary']['n']} not relevant")
            for s in missed[: args.show]:
                print(f"  {s['pmid']:>9} {s.get('year') or '':>4}  {s['why']}  :: {(s.get('title') or '')[:70]}")
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = os.path.join(args.out, f"recall-{args.level}-{stamp}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"level": args.level, "pooled": pooled, "results": results}, fh,
                      ensure_ascii=False, indent=1)
        print(f"\nWritten: {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="the reference sets")
    q = sub.add_parser("question", help="the question a scenario is built on")
    q.add_argument("reference")
    c = sub.add_parser("create", help="build the scenario through the API (--go to send)")
    c.add_argument("reference")
    c.add_argument("--base", required=True, help="the API, e.g. https://literev-scenario.com/api")
    c.add_argument("--go", action="store_true", help="send: one full pipeline of LLM budget")
    s = sub.add_parser("score", help="read a built scenario against its reference (read-only, DB_URL)")
    s.add_argument("--pair", action="append", required=True, metavar="REFERENCE=SCENARIO")
    s.add_argument("--level", choices=LEVELS, default="included")
    s.add_argument("--out", help="write the full report (JSON) into this directory")
    s.add_argument("--show", type=int, default=20, help="missed studies listed per review")
    args = ap.parse_args(argv)
    sys.path.insert(0, ROOT)
    return {"list": cmd_list, "question": cmd_question, "create": cmd_create, "score": cmd_score}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
