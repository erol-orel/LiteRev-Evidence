"""The documentation counts what the code holds, and says only what exists (WP-35).

The 28 October audit found the three reference documents describing a backend that was no
longer there: `docs/ARCHITECTURE.md` gave 157 routes and 32 modules for a package of 261
routes and 53 modules, a primary key in the wrong order and a route retired months before;
`docs/ADMIN_API.md` gave 136 routes, two routes under the wrong authentication flag and a
rerank presented as running while it is off; the runbook sent a reader to a route that does
not exist (audit A10-32 to A10-35). Nobody lied: each figure was true the day it was written,
and nothing told anyone when it stopped being true.

So every figure these documents state about the code is recomputed here from the code, and
the test fails, naming the line to change, the day one drifts:

- the routes (`main.app.routes`, one per method and path), in ARCHITECTURE and ADMIN_API;
- the modules of `api.MODULES`, their count and the module table of ARCHITECTURE section 5;
- the line counts, stated as "about N lines" (within ten per cent: they move with every
  change, and an order of magnitude is what a reader takes from them);
- the tables the code creates, listed in ARCHITECTURE section 3 and counted in
  INFRASTRUCTURE;
- every route of the ADMIN_API tables exists, under the authentication its own dependency
  asks for, and every `METHOD /path` the reference documents name exists, or is one of the
  retired routes they name as retired, which must stay gone;
- every helper of ARCHITECTURE's "Written once" list exists where it says;
- `.env.example` names every environment variable the application reads (audit A10-38),
  and nothing it does not read; the few deliberately left out are listed below, each with
  its reason.

A failure here is not a bug in the code: it is a sentence of the documentation to update,
and the message says which and to what.
"""
from __future__ import annotations

import ast
import importlib
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"


def _read(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


def _norm(path: str) -> str:
    """A route path without its query string, every `{parameter}` folded to `{}`, and
    without the public `/api` prefix nginx adds."""
    path = path.split("?")[0].rstrip(".,;:)")
    if path.startswith("/api/"):
        path = path[4:]
    return re.sub(r"\{[^}]*\}", "{}", path)


def _number(text: str) -> int:
    return int(text.replace(",", ""))


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _lines(path: pathlib.Path) -> int:
    with path.open(encoding="utf-8") as f:
        return sum(1 for _ in f)


@pytest.fixture(scope="module")
def routes() -> dict[tuple[str, str], set[str]]:
    """(method, normalised path) -> the names of the route's dependencies, for every route
    of the application, the OpenAPI schema and documentation pages included."""
    import main
    from fastapi.routing import APIRoute

    out: dict[tuple[str, str], set[str]] = {}
    for r in main.app.routes:
        methods = getattr(r, "methods", None) or set()
        deps: set[str] = set()
        if isinstance(r, APIRoute):
            deps = {getattr(d.call, "__name__", "") for d in r.dependant.dependencies}
        for m in methods:
            if m == "HEAD" and not isinstance(r, APIRoute):
                continue                                     # Starlette's implicit HEAD
            out[(m, _norm(r.path))] = deps
    return out


@pytest.fixture(scope="module")
def route_count() -> int:
    """The application's routes, one per method and path. Counted as distinct pairs of the
    `api` package's handlers: a test that reloads a module registers its routes a second
    time, and a test may add a route of its own to the app."""
    import main
    from fastapi.routing import APIRoute

    return len({(m, r.path) for r in main.app.routes
                if isinstance(r, APIRoute) and r.endpoint.__module__.startswith("api.")
                for m in r.methods})


# ── Routes ───────────────────────────────────────────────────────────────────

_ROUTE_COUNT = re.compile(r"\b(\d[\d,]*)[ -]routes?\b")


@pytest.mark.parametrize("doc", ["ARCHITECTURE.md", "ADMIN_API.md"])
def test_the_route_count_is_the_code_s(doc, route_count):
    text = _read(doc)
    found = list(_ROUTE_COUNT.finditer(text))
    assert found, f"docs/{doc} no longer states how many routes the API has"
    for m in found:
        assert _number(m.group(1)) == route_count, (
            f"docs/{doc}:{_line_of(text, m.start())} says {m.group(0)!r}; the API has "
            f"{route_count} routes (one per method and path of main.app.routes)")


# ── Modules ──────────────────────────────────────────────────────────────────

def test_the_module_count_and_the_module_table_are_api_modules():
    import api

    text = _read("ARCHITECTURE.md")
    m = re.search(r"(\d+) modules \(`api\.MODULES`", text)
    assert m, "docs/ARCHITECTURE.md no longer says how many modules api.MODULES holds"
    assert int(m.group(1)) == len(api.MODULES), (
        f"docs/ARCHITECTURE.md:{_line_of(text, m.start())} says {m.group(1)} modules; "
        f"api.MODULES holds {len(api.MODULES)}")
    start = text.index("| Module | What it holds |")
    block = text[start:text.index("\n\n", start)]
    rows = re.findall(r"^\| `(\w+)` \|", block, re.M)
    assert rows == list(api.MODULES), (
        "the module table of docs/ARCHITECTURE.md, section 5, is not api.MODULES in its order:"
        f"\n  missing: {[n for n in api.MODULES if n not in rows]}"
        f"\n  not a module: {[n for n in rows if n not in api.MODULES]}")


# ── Line counts ──────────────────────────────────────────────────────────────

def _close(stated: int, actual: int) -> bool:
    return abs(stated - actual) <= 0.1 * actual


def test_the_line_counts_are_the_right_order():
    text = _read("ARCHITECTURE.md")
    m = re.search(r"about\s+([\d,]+)\s+lines of Python in the\s+`api` package", text)
    assert m, "docs/ARCHITECTURE.md no longer says how large the api package is"
    actual = sum(_lines(p) for p in (ROOT / "api").glob("*.py"))
    assert _close(_number(m.group(1)), actual), (
        f"docs/ARCHITECTURE.md:{_line_of(text, m.start())} says about {m.group(1)} lines; "
        f"api/*.py holds {actual}")
    files = list(re.finditer(r"`([\w./-]+\.\w+)`\s+\(about\s+([\d,]+)\s+lines\)", text))
    assert files, "the frontend's large files are no longer measured"
    for f in files:
        actual = _lines(ROOT / f.group(1))
        assert _close(_number(f.group(2)), actual), (
            f"docs/ARCHITECTURE.md:{_line_of(text, f.start())} gives {f.group(1)} about "
            f"{f.group(2)} lines; it has {actual}")


# ── Tables ───────────────────────────────────────────────────────────────────

def _created_tables() -> set[str]:
    """Every table a file of the application creates: schema.sql, the root modules, the
    api package and the Alembic migrations (the scan of
    tests/test_a_deleted_scenario_leaves_nothing.py)."""
    files = [ROOT / "schema.sql", *ROOT.glob("*.py"), *(ROOT / "api").glob("*.py"),
             *(ROOT / "alembic" / "versions").glob("*.py")]
    pattern = re.compile(r"CREATE TABLE(?: IF NOT EXISTS)?\s+([a-z_][a-z0-9_]*)\s*\(", re.I)
    out: set[str] = set()
    for path in files:
        out.update(pattern.findall(path.read_text(encoding="utf-8")))
    return out


def test_the_tables_listed_are_the_tables_created():
    created = _created_tables()
    text = _read("ARCHITECTURE.md")
    listed = set(re.findall(r"^> \| `(\w+)` \|", text, re.M))
    assert listed == created, (
        "the table list of docs/ARCHITECTURE.md, section 3, is not what the code creates:"
        f"\n  created, not listed: {sorted(created - listed)}"
        f"\n  listed, created by nothing: {sorted(listed - created)}")
    for doc, pattern in (("ARCHITECTURE.md", r"the code creates (\d+) tables"),
                         ("INFRASTRUCTURE.md", r"Le code crée (\d+) tables")):
        body = _read(doc)
        m = re.search(pattern, body)
        assert m, f"docs/{doc} no longer counts the tables"
        assert int(m.group(1)) == len(created), (
            f"docs/{doc}:{_line_of(body, m.start())} says {m.group(1)} tables; the code "
            f"creates {len(created)}")


# ── The routes the documents name ────────────────────────────────────────────

def _admin_rows():
    """(line, method, path, auth) for every route row of the ADMIN_API tables."""
    text = _read("ADMIN_API.md")
    for n, line in enumerate(text.splitlines(), start=1):
        if not re.match(r"^\| (GET|POST|PUT|PATCH|DELETE) \|", line):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        for path in re.findall(r"`(/[^`]*)`", cells[1]):
            yield n, cells[0], path, cells[2]


def test_every_admin_api_route_exists_under_the_flag_it_carries(routes):
    rows = list(_admin_rows())
    assert len(rows) > 30, f"only {len(rows)} rows read from docs/ADMIN_API.md: the parse broke"
    keyed = {"require_api_key"}
    admin = {"require_admin_key"}
    wrong: list[str] = []
    for n, method, path, auth in rows:
        deps = routes.get((method, _norm(path)))
        where = f"docs/ADMIN_API.md:{n}: {method} {path}"
        if deps is None:
            wrong.append(f"{where}: no such route")
            continue
        flag = auth.lower()
        if flag.startswith("admin"):
            ok = bool(admin & deps)
        elif flag.startswith("✅") or flag.startswith("key"):
            ok = bool(keyed & deps)
        elif flag.startswith("open"):
            ok = not ((keyed | admin) & deps)
        else:
            wrong.append(f"{where}: unknown flag {auth!r} (admin, key, ✅ or open)")
            continue
        if not ok:
            wrong.append(f"{where}: flagged {auth!r}, the route depends on {sorted(deps) or 'nothing'}")
    assert not wrong, "\n  ".join(["the ADMIN_API tables disagree with the routes:"] + wrong)


#: Routes the documents name AS retired. Named there on purpose, so they must stay gone.
RETIRED = {("POST", "/search")}

_DOCUMENTED = ("ARCHITECTURE.md", "ADMIN_API.md", "INFRASTRUCTURE.md", "ops-runbook.md")


def test_every_route_the_documents_name_exists(routes):
    for key in RETIRED:
        assert key not in routes, f"{key} is named as retired but exists again"
    pattern = re.compile(r"`(GET|POST|PUT|PATCH|DELETE) +(/[^`\s]*)")
    missing: list[str] = []
    for doc in _DOCUMENTED:
        for n, line in enumerate(_read(doc).splitlines(), start=1):
            for m in pattern.finditer(line):
                path = m.group(2)
                if "…" in path or "..." in path:
                    continue                                 # an elided path, by design
                key = (m.group(1), _norm(path))
                if key not in routes and key not in RETIRED:
                    missing.append(f"docs/{doc}:{n}: {m.group(1)} {path}")
    assert not missing, "a document names a route the API does not have:\n  " + "\n  ".join(missing)


# ── Written once ─────────────────────────────────────────────────────────────

def _written_once() -> list[tuple[str, str]]:
    """(module, name) for every helper the "Written once" list of ARCHITECTURE names: the
    first backticked name of a bullet is its module (or `module.name`), the others are
    names of that module."""
    text = _read("ARCHITECTURE.md")
    start = text.index("**Written once.**")
    block = text[start:text.index("\n\n", text.index("\n- ", start))]
    out: list[tuple[str, str]] = []
    for bullet in re.split(r"\n- ", block)[1:]:
        names = re.findall(r"`([A-Za-z_][\w.]*)`", bullet)
        head, rest = names[0], names[1:]
        try:
            importlib.import_module(head)
            module = head
        except ImportError:
            module, attr = head.rsplit(".", 1)
            out.append((module, attr))
        out.extend((module, n) for n in rest)
    return out


def test_every_written_once_helper_exists():
    import main  # noqa: F401  (loads the api package in its order)

    helpers = _written_once()
    assert len(helpers) > 20, f"only {len(helpers)} helpers read: the parse broke"
    absent = [f"{m}.{n}" for m, n in helpers if not hasattr(importlib.import_module(m), n)]
    assert not absent, ("docs/ARCHITECTURE.md, \"Written once\", names helpers that do not "
                        f"exist: {absent}")


# ── .env.example ─────────────────────────────────────────────────────────────

#: Names the code reads that `.env.example` leaves out on purpose, each with its reason.
NOT_IN_ENV_EXAMPLE = {
    "API_BASE": "read by ingest_pubmed.py alone, a standalone script aimed at the retired "
                "POST /search (audit A7-40), not by the API",
    "DATABASE_URL": "an alias of DB_URL that two standalone scripts accept "
                    "(embed_corpus.py, living_review_scheduler.py); the API reads DB_URL only",
}

#: The helpers whose first argument is the name of an environment variable.
_ENV_HELPERS = {"getenv", "_env_int", "_flag", "_env_flag", "_env_choice", "_startup_flag"}


def _names_the_code_reads() -> set[str]:
    """Every environment variable the application reads by a literal name: `os.getenv`,
    `os.environ.get` / `[...]` / `setdefault` / `pop` and the module helpers that wrap them,
    in the root modules and the api package; plus the per-role model variables, read
    through a table (`llm_usage`)."""
    names: set[str] = set()
    for path in sorted(ROOT.glob("*.py")) + sorted((ROOT / "api").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            arg = None
            if isinstance(node, ast.Call):
                f = node.func
                fname = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
                on_environ = isinstance(f, ast.Attribute) and (
                    getattr(f.value, "attr", None) == "environ" or getattr(f.value, "id", None) == "environ")
                if (fname in _ENV_HELPERS or (on_environ and fname in ("get", "setdefault", "pop"))) and node.args:
                    arg = node.args[0]
            elif isinstance(node, ast.Subscript):
                v = node.value
                if getattr(v, "attr", None) == "environ" or getattr(v, "id", None) == "environ":
                    arg = node.slice
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                    and re.fullmatch(r"[A-Z][A-Z0-9_]*", arg.value):
                names.add(arg.value)
    import llm_usage
    for table in (llm_usage._MODEL_ROLES, llm_usage._CLAUDE_MODEL_ROLES):
        names.update(var for var, _default in table.values())
    return names


def _names_in_env_example() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]*)=", text, re.M))


def test_env_example_names_every_variable_the_code_reads():
    read = _names_the_code_reads()
    assert len(read) > 80, f"only {len(read)} names found: the scan broke"
    documented = _names_in_env_example()
    missing = sorted(read - documented - set(NOT_IN_ENV_EXAMPLE))
    assert not missing, (".env.example does not name these variables the code reads; add each "
                         "with its default (or to NOT_IN_ENV_EXAMPLE with a reason):\n  "
                         + "\n  ".join(missing))
    dead = sorted(documented - read)
    assert not dead, f".env.example names variables no code reads: {dead}"
    stale = sorted(set(NOT_IN_ENV_EXAMPLE) - read)
    assert not stale, f"NOT_IN_ENV_EXAMPLE lists names the code no longer reads: {stale}"
    both = sorted(set(NOT_IN_ENV_EXAMPLE) & documented)
    assert not both, f"documented in .env.example AND listed as left out: {both}"
