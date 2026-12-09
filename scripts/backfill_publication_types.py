#!/usr/bin/env python3
"""
backfill_publication_types.py - The publication types of the PubMed records already stored
===========================================================================================
PubMed's publication types ("Randomized Controlled Trial", "Systematic Review"...) are the
design NLM's indexers read in the full text, and `study_design.raw_design_sql` reads them before
the design a model wrote from the abstract. The search stores them since 9 December 2026; the
records stored before never get them on their own (the populate downloads only the PMIDs the
library does not hold). This script asks efetch for them, 200 PMIDs a call, spaced by the NCBI
throttle: free, no LLM.

A dry run (the default) counts what it would write; `--apply` writes each type where the row
has none, never replacing one. It prints counts only.

Usage (on the server, with the API's environment):
    python3 scripts/backfill_publication_types.py             # dry run, the first page
    python3 scripts/backfill_publication_types.py --apply --all
    python3 scripts/backfill_publication_types.py --page 1000  # records per page (default 2000)
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--apply", action="store_true", help="write the types (default: dry run)")
    parser.add_argument("--all", action="store_true", help="every page, not the first one only")
    parser.add_argument("--page", type=int, default=2000, help="records per page")
    args = parser.parse_args(argv)

    from api.sources import backfill_publication_types

    total = {"dry_run": not args.apply, "records": 0, "typed": 0, "written": 0,
             "not_returned": 0, "errors": 0, "curated": {}}
    after = 0
    while True:
        page = backfill_publication_types(apply=args.apply, after_id=after, limit=args.page)
        for k in ("records", "typed", "written", "not_returned", "errors"):
            total[k] += page[k]
        for design, n in page["curated"].items():
            total["curated"][design] = total["curated"].get(design, 0) + n
        print(f"== page after {after}: {page['records']} records, {page['typed']} typed, "
              f"{page['written']} written", flush=True)
        after = page["next_after_id"]
        if not args.all or after is None:
            break
    print("== total " + json.dumps(total, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
