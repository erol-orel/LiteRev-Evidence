"""Fail when a test was skipped for a reason nobody agreed to (the "Build & checks" job of CI).

    python scripts/check_skips.py pytest-report.xml [tests/skip_reasons.txt]

Reads the JUnit report pytest writes (`--junitxml`) and the allow-list, one regular expression
per line, matched against the whole skip reason, each under a comment saying why that skip is
acceptable in CI. A test that skips for any other reason fails the job: the integration tests
used to skip in silence when their database or an extension was missing, and the run stayed
green while testing less than it said. Prints how many tests each agreed reason skipped.
"""
from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

DEFAULT_ALLOWED = Path(__file__).resolve().parents[1] / "tests" / "skip_reasons.txt"


def allowed_patterns(path: Path) -> list[re.Pattern]:
    """The patterns of the allow-list; a pattern without a comment above it is refused."""
    patterns: list[re.Pattern] = []
    explained = False
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line:
            explained = False
            continue
        if line.startswith("#"):
            explained = True
            continue
        if not explained:
            raise SystemExit(f"{path}:{n}: {line!r} has no comment above it saying why it is acceptable")
        patterns.append(re.compile(line, re.DOTALL))
    return patterns


def skip_reasons(report: Path) -> list[tuple[str, str]]:
    """(test id, reason) of every skipped test of the report."""
    out = []
    for case in ET.parse(report).getroot().iter("testcase"):
        for sk in case.findall("skipped"):
            reason = sk.get("message") or (sk.text or "").strip()
            # pytest prefixes the message of an explicit skip with "Skipped: ".
            reason = re.sub(r"^Skipped: ", "", reason)
            out.append((f"{case.get('classname')}::{case.get('name')}", reason))
    return out


def main(argv: list[str]) -> int:
    if not argv or len(argv) > 2:
        print(__doc__)
        return 2
    report = Path(argv[0])
    patterns = allowed_patterns(Path(argv[1]) if len(argv) > 1 else DEFAULT_ALLOWED)
    agreed: Counter[str] = Counter()
    unexpected: list[tuple[str, str]] = []
    for test, reason in skip_reasons(report):
        hit = next((p.pattern for p in patterns if p.fullmatch(reason)), None)
        if hit is None:
            unexpected.append((test, reason))
        else:
            agreed[hit] += 1
    for pattern, n in agreed.most_common():
        print(f"{n:5d} skipped: {pattern}")
    if unexpected:
        print(f"\n{len(unexpected)} test(s) skipped for a reason the allow-list does not hold:")
        for test, reason in unexpected:
            print(f"  {test}: {reason}")
        print("\nMake the test run here, or add the reason to the allow-list with why it is acceptable.")
        return 1
    print(f"\n{sum(agreed.values())} skip(s), every one for an agreed reason.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
