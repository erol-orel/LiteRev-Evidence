#!/usr/bin/env python3
"""
flag_landing_page_fulltexts.py - The landing pages stored as full texts, counted, then flagged
===============================================================================================
The full-text fetch stored pages that were not the paper (a publisher's landing page, a login
or cookie wall, an abstract page, another paper) as `fulltext_section` chunks, and the
extraction paid full-text price to read them. New downloads are checked before they are stored
(api/fulltext_check.py); this one-off script checks the texts stored before that.

It never deletes anything. A dry run (the default) counts what would be flagged, by source and
reason, with sample article ids and how many were already extracted from that text. `--apply`
relabels the chunks of each refused text `fulltext_refused` (their former type and the reason in
`metadata_json`, the embedding cleared, the content kept) and records the article's outcome as
`refused`; its extraction then reads the abstract, once, if it is read again. To restore one
article: UPDATE document_chunk SET chunk_type = metadata_json->>'chunk_type_before'
WHERE document_id = <id> AND chunk_type = 'fulltext_refused'; then re-embed (Force index).

Usage (on the server, with the API's environment):
    python3 scripts/flag_landing_page_fulltexts.py              # dry run: counts only
    python3 scripts/flag_landing_page_fulltexts.py --apply      # flag what the dry run counted
    python3 scripts/flag_landing_page_fulltexts.py --page 200   # articles per page (default 500)

The admin route POST /admin/fulltext/flag-refused?dry_run=true does one page per call.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--apply", action="store_true", help="relabel the refused texts (default: dry run)")
    parser.add_argument("--page", type=int, default=500, help="articles checked per page")
    args = parser.parse_args(argv)

    from api.fulltext_check import flag_refused_fulltexts

    total = {"dry_run": not args.apply, "checked": 0, "refused": 0, "refused_extracted_from_text": 0,
             "applied": 0, "by_source": {}, "by_reason": {}, "samples": []}
    after = 0
    while True:
        page = flag_refused_fulltexts(dry_run=not args.apply, after_id=after, limit=args.page)
        for k in ("checked", "refused", "refused_extracted_from_text", "applied"):
            total[k] += page[k]
        for reason, n in page["by_reason"].items():
            total["by_reason"][reason] = total["by_reason"].get(reason, 0) + n
        for source, reasons in page["by_source"].items():
            into = total["by_source"].setdefault(source, {})
            for reason, n in reasons.items():
                into[reason] = into.get(reason, 0) + n
        total["samples"] = (total["samples"] + page["samples"])[:20]
        print(f"checked up to article {page['next_after_id'] or 'the end'}: "
              f"{total['refused']} refused of {total['checked']}", file=sys.stderr)
        if page["next_after_id"] is None:
            break
        after = page["next_after_id"]
    print(json.dumps(total, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
