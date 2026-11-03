"""requirements.txt declares what the API imports, and imports what it declares (WP-27).

The production file had drifted both ways: `python-dotenv` was installed on every deploy and
imported nowhere, while `pypdf`, the reader api/additions.py falls back on when pdftotext is
missing, was imported and declared nowhere, so the server never had it. Two directions, two
tests, read from the code itself:

- every package of requirements.txt is imported by the code it serves (the `api` package, the
  modules at the root of the repository, the Alembic migrations), or is used without an import
  for a reason written below and checked in the file that shows it;
- every third-party module the `api` package and the root modules import is declared, or is
  listed below as optional or as provided by a declared package, with the reason.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: The distributions whose import name is not their own name, lowercased with `_` for `-`.
IMPORT_NAME = {
    "scikit-learn": "sklearn",
    "umap-learn": "umap",
    "pillow": "PIL",
    "python-dotenv": "dotenv",
    "python-multipart": "python_multipart",
    "psycopg-binary": "psycopg",
}

#: Declared and used, but never imported by our code: (why, file, text that shows the use).
USED_WITHOUT_IMPORT = {
    "uvicorn": ("serves the API: the systemd unit runs `uvicorn main:app`",
                "deploy.sh", "uvicorn main:app"),
    "psycopg": ("SQLAlchemy's PostgreSQL driver, named by the URL scheme `postgresql+psycopg`",
                "living_review_scheduler.py", "postgresql+psycopg://"),
    "python-multipart": ("FastAPI parses the uploaded files (`UploadFile`, `File`) with it",
                         "api/additions.py", "UploadFile"),
}

#: Imported, and rightly not declared: (why, the module that imports it).
NOT_DECLARED = {
    # Only when SENTRY_DSN is set, inside a try that logs and goes on without it: the server
    # does not install it, and the API must not need it to boot.
    "sentry_sdk": ("optional, loaded only when SENTRY_DSN is set", "api/core.py"),
    # FastAPI is built on it and pins the range it supports: a floor of our own could only
    # disagree with FastAPI's.
    "starlette": ("installed and bounded by fastapi", "api/core.py"),
}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared(path: Path) -> list[str]:
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split(" #", 1)[0].strip()
        if line and not line.startswith(("#", "-")):
            out.append(_norm(re.split(r"[\[<>=!~; ]", line, maxsplit=1)[0]))
    return out


def _import_name(dist: str) -> str:
    return IMPORT_NAME.get(dist, dist.replace("-", "_"))


def _served_files() -> list[Path]:
    """The code requirements.txt is installed for: the API, the root modules, the migrations."""
    files = sorted(ROOT.glob("*.py")) + sorted((ROOT / "api").rglob("*.py"))
    files += sorted((ROOT / "alembic").rglob("*.py"))
    return files


def _top_level_imports(path: Path) -> set[str]:
    """Every absolute import of the file, at any depth (a lazy import inside a function counts)."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def _local_modules() -> set[str]:
    return {p.stem for p in ROOT.glob("*.py")} | {"api"}


def _imports_by_module() -> dict[str, set[Path]]:
    found: dict[str, set[Path]] = {}
    for f in _served_files():
        for name in _top_level_imports(f):
            found.setdefault(name, set()).add(f)
    return found


def test_every_declared_package_is_used():
    imported = _imports_by_module()
    unused = []
    for dist in _declared(ROOT / "requirements.txt"):
        if _import_name(dist) in imported:
            continue
        if dist in USED_WITHOUT_IMPORT:
            why, where, shows = USED_WITHOUT_IMPORT[dist]
            assert shows in (ROOT / where).read_text(encoding="utf-8"), (
                f"{dist} is kept because it {why}, but {where} no longer shows it ({shows!r})")
            continue
        unused.append(dist)
    assert not unused, (
        f"requirements.txt installs {unused} on the server and nothing imports them: remove the "
        "line, or say in USED_WITHOUT_IMPORT why the package is needed without an import")


def test_every_third_party_import_is_declared():
    declared = {_import_name(d) for d in _declared(ROOT / "requirements.txt")}
    stdlib = set(sys.stdlib_module_names)
    local = _local_modules()
    missing = {}
    for name, files in sorted(_imports_by_module().items()):
        if name in stdlib or name in local or name in declared or name == "__future__":
            continue
        if name in NOT_DECLARED:
            continue
        missing[name] = sorted(str(f.relative_to(ROOT)) for f in files)
    assert not missing, (
        f"imported by the API or a root module but declared in no requirements file: {missing}. "
        "Declare it in requirements.txt (with its pin in constraints.txt), or say in NOT_DECLARED "
        "why it is optional")


def test_the_exceptions_are_still_true():
    """An exception that no longer describes the code goes, so the lists cannot rot."""
    imported = _imports_by_module()
    declared = set(_declared(ROOT / "requirements.txt"))
    for dist in USED_WITHOUT_IMPORT:
        assert dist in declared, f"{dist} is no longer declared: drop it from USED_WITHOUT_IMPORT"
        assert _import_name(dist) not in imported, f"{dist} is imported now: drop it from USED_WITHOUT_IMPORT"
    for name, (_why, where) in NOT_DECLARED.items():
        assert ROOT / where in imported.get(name, set()), f"{where} no longer imports {name}"
        assert name not in {_import_name(d) for d in declared}, f"{name} is declared now"


def test_the_pdf_fallback_reader_is_installed_where_it_runs():
    """api/additions.py reads a PDF with pypdf when pdftotext is missing: the server has it."""
    assert "pypdf" in _declared(ROOT / "requirements.txt")
    assert "from pypdf import" in (ROOT / "api" / "additions.py").read_text(encoding="utf-8")
