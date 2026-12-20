"""The Python versions are frozen once, in constraints.txt, and every install reads them.

requirements.txt carries floors only, and pip leaves an already-satisfied requirement alone:
the server kept whatever version it happened to install first, and CI installed the newest
release of its own package list. Two machines, two sets of versions, and a test run that
said nothing about the code production runs. constraints.txt is frozen from the server's
venv; CI (the dry run, the test environment, the demo workflow) and deploy.sh all install
with `-c constraints.txt`, so a version moves only when its pin does, and CI has tested it.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONSTRAINTS = ROOT / "constraints.txt"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.\-]*)==([A-Za-z0-9_.+!\-]+)$")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _lines(path: Path) -> list[str]:
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split(" #", 1)[0].strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def _pins() -> dict[str, str]:
    return {_norm(m[1]): m[2] for m in (PIN.match(line) for line in _lines(CONSTRAINTS)) if m}


def _requirements(path: Path) -> list[str]:
    return [line for line in _lines(path) if not line.startswith("-")]


def test_every_constraint_is_one_exact_pin():
    seen: dict[str, str] = {}
    for line in _lines(CONSTRAINTS):
        m = PIN.match(line)
        assert m, f"constraints.txt pins exact versions only: {line!r}"
        name = _norm(m[1])
        assert name not in seen, f"{m[1]} is pinned twice"
        seen[name] = m[2]
    assert "pip" not in seen and "setuptools" not in seen, "the installer is not pinned here"
    # The core of the API is there, frozen.
    for name in ("fastapi", "uvicorn", "sqlalchemy", "psycopg", "openai", "anthropic", "numpy"):
        assert name in seen, name


@pytest.mark.parametrize("req_file", ["requirements.txt", "requirements-dev.txt"])
def test_every_requirement_is_pinned_and_its_pin_meets_the_floor(req_file):
    packaging = pytest.importorskip("packaging.requirements")
    pins = _pins()
    for line in _requirements(ROOT / req_file):
        req = packaging.Requirement(line)
        name = _norm(req.name)
        assert name in pins, f"{req.name} ({req_file}) has no pin in constraints.txt"
        assert req.specifier.contains(pins[name], prereleases=True), (
            f"{req.name}: the pin {pins[name]} does not meet {req.specifier} ({req_file}); "
            "move the pin with the floor")
    # psycopg loads the libpq of psycopg-binary only when both carry the same version.
    assert pins["psycopg-binary"] == pins["psycopg"]


def test_the_dev_requirements_start_from_production():
    lines = _lines(ROOT / "requirements-dev.txt")
    assert lines[0] == "-r requirements.txt", "CI tests what production installs, then adds its tools"
    prod = {_norm(re.split(r"[\[<>=!~; ]", line, maxsplit=1)[0]) for line in _requirements(ROOT / "requirements.txt")}
    dev = {_norm(re.split(r"[\[<>=!~; ]", line, maxsplit=1)[0]) for line in _requirements(ROOT / "requirements-dev.txt")}
    assert not prod & dev, f"declared in both files: {sorted(prod & dev)}"


def test_the_deploy_installs_with_the_constraints():
    sh = (ROOT / "deploy.sh").read_text(encoding="utf-8")
    # The rollback reinstalls the commit before, which may predate the lock: it passes the
    # constraints when that commit has them (tests/test_the_deploy_installs_the_tested_commit...).
    rollback = sh[sh.index("# >>> deploy_rollback"):sh.index("# <<< deploy_rollback")]
    sh = sh.replace(rollback, "")
    installs = [line for line in sh.splitlines() if "pip" in line.lower() and " install" in line
                and not line.lstrip().startswith("#")]
    assert installs, "deploy.sh installs the backend dependencies"
    for line in installs:
        assert '-c "$REPO_DIR/constraints.txt"' in line, line
    assert '"$VENV_PIP" install -q -r "$REPO_DIR/requirements.txt" -c "$REPO_DIR/constraints.txt"' in sh


def test_every_workflow_install_reads_the_constraints():
    found = 0
    for wf in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for line in wf.read_text(encoding="utf-8").splitlines():
            if re.search(r"\bpip install\b", line) and not line.lstrip().startswith("#"):
                found += 1
                assert "-c constraints.txt" in line, f"{wf.name}: {line.strip()}"
    assert found >= 4
    ci = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    assert "pip install --dry-run -r requirements.txt -c constraints.txt" in ci
    assert "pip install -r requirements-dev.txt -c constraints.txt" in ci
    # The CI Python is the server's (docs/INFRASTRUCTURE.md): the pins were frozen on it.
    assert re.search(r'python-version:\s*"3\.10"', ci)
    # Dependabot resolves under the Python `.python-version` names: the server's, or it proposes
    # pins that cannot install there (its first grouped run, 5 November 2026).
    assert (ROOT / ".python-version").read_text(encoding="utf-8").strip() == "3.10"


def test_the_server_scripts_install_nothing_unpinned_nor_pull_main():
    """The scripts at the root and in scripts/ that run on the server (fix_502.sh, the
    diagnostic) installed packages without the constraints and told the operator to `git pull`
    outside deploy.sh. A pip install there reads the constraints, and none pulls main."""
    scripts = sorted(ROOT.glob("*.sh")) + sorted((ROOT / "scripts").glob("*.sh"))
    assert any(p.name == "fix_502.sh" for p in scripts)
    for path in scripts:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#"):
                continue
            if re.search(r"\bpip3?\"? install\b", line):
                assert "constraints.txt" in line, f"{path.name}: {line.strip()}"
            assert "git pull" not in line, f"{path.name}: {line.strip()}"


def test_the_diagnostic_reads_the_api_s_venv_and_its_env_file():
    """The system python3 has none of the API's packages: the diagnostic announced fastapi
    missing whatever the venv held, and DB_URL unset, the command's shell not having it."""
    sh = (ROOT / "diagnose_502.sh").read_text(encoding="utf-8")
    code = [line for line in sh.splitlines() if not line.lstrip().startswith(("#", "echo"))]
    assert not [line for line in code if re.search(r"(^|[\s(])python3 ", line)], "the system python3"
    assert 'VENV_PY="$API_DIR/.venv/bin/python"' in sh
    assert "env_files.load_env()" in sh
    assert "deploy.sh --rollback" in sh and "bash /opt/literev-api/deploy.sh" in sh
    fix = (ROOT / "fix_502.sh").read_text(encoding="utf-8")
    assert 'bash "$API_DIR/deploy.sh"' in fix and '"--yes"' in fix
    assert "systemctl restart" not in fix
