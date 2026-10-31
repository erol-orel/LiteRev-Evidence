#!/usr/bin/env python3
"""Build the reference sets of the search recall benchmark from the CLEF eHealth TAR collection.

A recall figure needs a list of studies that a search should find, made by someone else than
the tool being measured. The CLEF eHealth Technology Assisted Review track (2017 to 2019)
published, for Cochrane systematic reviews, the review's own Boolean search, the PMIDs it
returned, and which of them the review kept: at title and abstract screening (`abs` qrels)
and in the final review (`content` qrels). The collection is under the MIT licence
(https://github.com/CLEF-TAR/tar).

This script reads a local clone of that repository and writes one JSON file per review into
`benchmarks/recall/`, with the studies' DOI, title and year resolved through NCBI E-utilities
(`esummary`), so that `scripts/recall_benchmark.py` can find a study whichever source brought
it in: by PMID, by DOI, or by normalised title. Nothing is invented: every identifier comes
from the qrels, every title and DOI from PubMed, and each file says where it came from.

  git clone --depth 1 https://github.com/CLEF-TAR/tar.git /tmp/clef-tar
  python3 scripts/build_recall_references.py --clef /tmp/clef-tar --out benchmarks/recall

`--no-resolve` skips the NCBI calls (the files then carry PMIDs only).
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date

#: The reviews of the benchmark: those of the collection on infections, vaccination and
#: diagnosis in endemic settings, the closest to what LiteRev is used for. Four designs
#: (intervention, diagnostic accuracy, qualitative), so that a figure is not one design's.
DEFAULT_TOPICS = (
    "CD001261",  # Vaccines for preventing typhoid fever (intervention)
    "CD009069",  # Prophylactic HPV vaccination (intervention)
    "CD010038",  # Face-to-face interventions for parents about early childhood vaccination (intervention)
    "CD011787",  # Parents' views on communication about childhood vaccination (qualitative)
    "CD008122",  # Rapid diagnostic tests for uncomplicated P. falciparum malaria (DTA)
    "CD009593",  # Xpert MTB/RIF for pulmonary tuberculosis (DTA)
    "CD011420",  # Urine LAM for active tuberculosis in HIV-positive adults (DTA)
    "CD011926",  # Molecular assays for neonatal sepsis (DTA)
)

ESUMMARY = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
CLEF_URL = "https://github.com/CLEF-TAR/tar"


def parse_topic(text: str) -> dict:
    """The parts of a CLEF TAR topic file: id, title, the review's query, the PMIDs it returned."""
    def field(name: str, until: str | None) -> str:
        m = re.search(rf"^{name}:\s*(.*?)\s*(?=^{until}:|\Z)" if until else rf"^{name}:\s*(.*)$",
                      text, re.S | re.M)
        return m.group(1).strip() if m else ""
    pids_part = text.split("Pids:", 1)[1] if "Pids:" in text else ""
    return {
        "id": field("Topic", "Title").split()[0] if field("Topic", "Title") else "",
        "title": " ".join(field("Title", "Query").split()),
        "query": field("Query", "Pids"),
        "pids": re.findall(r"^\s*(\d+)\s*$", pids_part, re.M),
    }


def parse_qrels(text: str, topic: str) -> list[str]:
    """The PMIDs a qrels file marks relevant (fourth column 1) for one topic, in file order."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] == topic and parts[3] == "1" and parts[2] not in out:
            out.append(parts[2])
    return out


def search_window(query: str) -> dict:
    """The date limits the review's query states, when it states them in a form read here:
    PubMed `1940/01/01:2015/02/28[crdt]`, or Ovid `limit N to ed=19480101-20170630`."""
    m = re.search(r"(\d{4})/(\d{2})/(\d{2})\s*:\s*(\d{4})/(\d{2})/(\d{2})\s*\[(\w+)\]", query)
    if m:
        g = m.groups()
        return {"start": f"{g[0]}-{g[1]}-{g[2]}", "end": f"{g[3]}-{g[4]}-{g[5]}", "field": g[6]}
    m = re.search(r"\b(ed|dd|yr|da)\s*=\s*\"?(\d{8})\s*-\s*(\d{8})", query, re.I)
    if m:
        s, e = m.group(2), m.group(3)
        return {"start": f"{s[:4]}-{s[4:6]}-{s[6:]}", "end": f"{e[:4]}-{e[4:6]}-{e[6:]}",
                "field": m.group(1).lower()}
    # Ovid `limit N to yr="2007 -Current"`: a start year, the end being the day of the search.
    m = re.search(r"\byr\s*=\s*\"?(\d{4})\s*-\s*current", query, re.I)
    if m:
        return {"start": f"{m.group(1)}-01-01", "end": None, "field": "yr"}
    return {}


def query_syntax(query: str) -> str:
    return "pubmed" if re.search(r"\[(tiab|mesh|mh|pt|crdt|tw|ti)\b", query, re.I) else "ovid"


def parse_protocol(xml_text: str) -> dict:
    """The objective and the study eligibility of a DTA protocol file, when there is one."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    out = {}
    for tag, key in (("objective", "objective"), ("type_of_study", "eligibility")):
        node = root.find(tag)
        if node is not None and (node.text or "").strip():
            out[key] = " ".join(node.text.split())
    return out


def resolve(pmids: list[str], pause: float = 0.4) -> dict[str, dict]:
    """Title, DOI and year of each PMID, from NCBI esummary, by batches of 200."""
    import requests
    key = os.environ.get("NCBI_API_KEY", "")
    out: dict[str, dict] = {}
    for i in range(0, len(pmids), 200):
        batch = pmids[i:i + 200]
        params = {"db": "pubmed", "id": ",".join(batch), "retmode": "json"}
        if key:
            params["api_key"] = key
        for attempt in range(4):
            r = requests.post(ESUMMARY, data=params, timeout=60)
            if r.status_code == 429:
                time.sleep(2 ** attempt)
                continue
            r.raise_for_status()
            break
        result = r.json().get("result", {})
        for pmid in batch:
            rec = result.get(pmid) or {}
            if not rec or rec.get("error"):
                out[pmid] = {"pmid": pmid, "doi": None, "title": None, "year": None}
                continue
            doi = next((a.get("value") for a in rec.get("articleids", []) if a.get("idtype") == "doi"), None)
            year = re.match(r"(\d{4})", rec.get("pubdate") or rec.get("sortpubdate") or "")
            out[pmid] = {"pmid": pmid, "doi": doi.lower().strip() if doi else None,
                         "title": (rec.get("title") or "").strip() or None,
                         "year": int(year.group(1)) if year else None}
        time.sleep(pause)
    return out


def build(clef: str, topic: str, do_resolve: bool = True) -> dict:
    task2 = os.path.join(clef, "2019-TAR", "Task2")
    found = glob.glob(os.path.join(task2, "*", "*", "topics", topic))
    if not found:
        raise SystemExit(f"{topic}: no topic file under {task2}")
    topic_file = found[0]
    kind_dir = os.path.dirname(os.path.dirname(topic_file))
    kind = os.path.basename(kind_dir)
    split = os.path.basename(os.path.dirname(kind_dir))
    with open(topic_file, encoding="utf-8", errors="replace") as fh:
        t = parse_topic(fh.read())

    def qrels(level: str) -> tuple[str, list[str]]:
        path = next(p for p in sorted(glob.glob(os.path.join(kind_dir, "qrels", "*")))
                    if f".{level}." in os.path.basename(p))
        with open(path, encoding="utf-8") as fh:
            return path, parse_qrels(fh.read(), topic)

    abs_path, screened = qrels("abs")
    content_path, included = qrels("content")
    protocol = {}
    proto_path = os.path.join(clef, "2019-TAR", "Task1", split, kind, "protocols", topic)
    if os.path.isfile(proto_path):
        with open(proto_path, encoding="utf-8", errors="replace") as fh:
            protocol = parse_protocol(fh.read())

    meta = resolve(screened) if do_resolve else {}
    blank = {"doi": None, "title": None, "year": None}

    def records(ids: list[str]) -> list[dict]:
        return [meta.get(p) or {"pmid": p, **blank} for p in ids]

    try:
        commit = subprocess.run(["git", "-C", clef, "rev-parse", "HEAD"], capture_output=True,
                                text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = None
    rel = lambda p: os.path.relpath(p, clef)  # noqa: E731
    files = [rel(topic_file), rel(abs_path), rel(content_path)]
    if protocol:
        files.append(rel(proto_path))
    return {
        "id": topic,
        "title": t["title"],
        "kind": kind,
        **protocol,
        "reference_query": t["query"],
        "reference_query_syntax": query_syntax(t["query"]),
        "search_window": search_window(t["query"]),
        "candidates": len(t["pids"]),
        "included": records(included),
        "screened_in": records(screened),
        "provenance": {
            "collection": f"CLEF eHealth 2019 TAR, Task 2, {split.lower()} set, {kind}",
            "source": CLEF_URL,
            "commit": commit,
            "files": files,
            "licence": "MIT (Copyright (c) 2017 Leif Azzopardi)",
            "included_means": "kept in the final review (content-level qrels)",
            "screened_in_means": "kept at title and abstract screening (abstract-level qrels)",
            "metadata": (f"NCBI E-utilities esummary, {date.today().isoformat()}"
                         if do_resolve else "none: PMIDs only"),
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--clef", required=True, help="a local clone of github.com/CLEF-TAR/tar")
    ap.add_argument("--out", default="benchmarks/recall")
    ap.add_argument("--topics", nargs="*", default=list(DEFAULT_TOPICS))
    ap.add_argument("--no-resolve", action="store_true", help="PMIDs only, no NCBI call")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    for topic in args.topics:
        ref = build(args.clef, topic, do_resolve=not args.no_resolve)
        path = os.path.join(args.out, f"{topic}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(ref, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
        missing = sum(1 for r in ref["included"] if not r["title"])
        print(f"{topic} {ref['kind']:<12} included {len(ref['included']):>3}  screened in "
              f"{len(ref['screened_in']):>4}  candidates {ref['candidates']:>6}"
              f"{f'  ({missing} unresolved)' if missing else ''}  {ref['title'][:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
