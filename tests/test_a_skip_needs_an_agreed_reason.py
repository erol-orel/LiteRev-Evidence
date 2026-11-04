"""CI fails on a skipped test whose reason nobody agreed to (WP-27, scripts/check_skips.py).

The pytest step printed dots: a test that skipped because its database, an extension or a
package was missing looked like one that passed, and nothing said what the run had not tested.
CI now writes a JUnit report and checks every skip reason against tests/skip_reasons.txt, where
each accepted reason says why it is acceptable.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_skips", ROOT / "scripts" / "check_skips.py")
check_skips = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_skips)

REPORT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="3" skipped="2">
  <testcase classname="tests.test_x" name="test_ran" time="0.1"/>
  <testcase classname="tests.test_x" name="test_db" time="0.0">
    <skipped type="pytest.skip" message="no database">tests/test_x.py:9: no database</skipped>
  </testcase>
  <testcase classname="tests.test_y" name="test_mod" time="0.0">
    <skipped type="pytest.skip" message="{reason}">tests/test_y.py:3: {reason}</skipped>
  </testcase>
</testsuite></testsuites>
"""


def _run(tmp_path, reason: str, allowed: str) -> int:
    (tmp_path / "r.xml").write_text(REPORT.format(reason=reason), encoding="utf-8")
    (tmp_path / "a.txt").write_text(allowed, encoding="utf-8")
    return check_skips.main([str(tmp_path / "r.xml"), str(tmp_path / "a.txt")])


def test_an_agreed_reason_passes_and_any_other_fails(tmp_path, capsys):
    allowed = "# Why the database may be absent.\nno database\n\n# Why X may be missing.\ncould not import 'x'.*\n"
    assert _run(tmp_path, "could not import 'x': No module named 'x'", allowed) == 0
    assert "2 skip(s), every one for an agreed reason" in capsys.readouterr().out
    assert _run(tmp_path, "pgvector is not available on this database", allowed) == 1
    out = capsys.readouterr().out
    assert "tests.test_y::test_mod: pgvector is not available on this database" in out


def test_a_reason_is_matched_whole(tmp_path):
    """`no database` must not let `no database with pgvector` through."""
    allowed = "# Why.\nno database\n"
    assert _run(tmp_path, "no database with pgvector", allowed) == 1


def test_an_accepted_reason_says_why(tmp_path):
    with pytest.raises(SystemExit, match="has no comment above it"):
        _run(tmp_path, "no database", "no database\n")


def test_the_list_ci_reads_is_valid_and_the_job_reads_it():
    # Valid: every pattern compiles and says why. Empty since WP-36, which is the aim: no test
    # skips in CI, and a new skip fails the job until its reason is agreed here.
    patterns = check_skips.allowed_patterns(ROOT / "tests" / "skip_reasons.txt")
    assert isinstance(patterns, list)
    ci = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    assert re.search(r"pytest -q -rs --durations=25 --junitxml=pytest-report\.xml", ci)
    assert "python scripts/check_skips.py pytest-report.xml tests/skip_reasons.txt" in ci
