"""A GESICA alias carries the guards and the bounds of the route it delegates to.

The `/gesica/scenarios/{id}/...` routes call the `/user-scenarios/{id}/...` handlers as
plain functions. A dependency declared on the twin (`Depends(require_api_key_if_forced)`)
or a bound declared on one of its parameters (`Query(400, ge=10, le=...)`) is then never
evaluated: FastAPI resolves them for the route it serves itself, nobody resolves them for
a direct call. That is how a forced clustering recompute lost its key check and how the
knowledge graph lost its cache and its bounds behind the alias (audit, A7-08, A7-09,
A11-03, A11-09). This test walks the route table so the next alias cannot drift.

A route that answers 307 delegates nothing: the client sends its whole request to the route
that remains, which evaluates its own guards and bounds (`REDIRECTED_ALIASES`, WP-16).
"""
import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402

GESICA = "/gesica/scenarios/{scenario_id}"
USER = "/user-scenarios/{scenario_id}"
# Aliases whose twin has another name.
TWIN_NAME = {
    f"{GESICA}/upload-dataset": "/scenarios/{scenario_id}/model/data",
}


def _routes() -> dict[tuple[str, str], APIRoute]:
    out: dict[tuple[str, str], APIRoute] = {}
    for r in main.app.routes:
        if isinstance(r, APIRoute):
            for m in r.methods:
                out[(m, r.path)] = r
    return out


def _guards(route: APIRoute) -> set[str]:
    names: set[str] = set()

    def walk(dep):
        for d in dep.dependencies:
            names.add(getattr(d.call, "__name__", str(d.call)))
            walk(d)
    walk(route.dependant)
    return {n for n in names if n.startswith("require_api_key")}


def _bounds(route: APIRoute) -> dict[str, tuple]:
    """(ge, le) per query parameter, read from the pydantic field metadata."""
    out: dict[str, tuple] = {}
    for p in route.dependant.query_params:
        fi = p.field_info
        ge = getattr(fi, "ge", None)
        le = getattr(fi, "le", None)
        for m in getattr(fi, "metadata", ()) or ():
            ge = getattr(m, "ge", ge)
            le = getattr(m, "le", le)
        out[p.name] = (ge, le)
    return out


def _pairs():
    routes = _routes()
    pairs = []
    for (method, path), route in routes.items():
        if not path.startswith(GESICA) or route.response_class is RedirectResponse:
            continue
        twin_path = TWIN_NAME.get(path, USER + path[len(GESICA):])
        twin = routes.get((method, twin_path))
        if twin is None:
            continue                     # no twin: nothing delegated
        pairs.append((method, path, route, twin_path, twin))
    assert pairs, "no GESICA alias found: the route table changed shape"
    return pairs


def test_every_alias_has_the_guards_of_its_twin():
    missing = []
    for method, path, route, twin_path, twin in _pairs():
        if _guards(route) != _guards(twin):
            missing.append(f"{method} {path}: {sorted(_guards(route))} vs twin {sorted(_guards(twin))}")
    assert not missing, "\n".join(missing)


def test_every_alias_has_the_bounds_of_its_twin():
    drift = []
    for method, path, route, twin_path, twin in _pairs():
        mine, theirs = _bounds(route), _bounds(twin)
        for name in mine.keys() & theirs.keys():
            if mine[name] != theirs[name]:
                drift.append(f"{method} {path} ?{name}: {mine[name]} vs twin {theirs[name]}")
    assert not drift, "\n".join(drift)


def test_the_four_aliases_the_audit_named_are_paired():
    routes = _routes()
    for path in (f"{GESICA}/clustering", f"{GESICA}/knowledge-graph",
                 f"{GESICA}/concept-graph", f"{GESICA}/corpus"):
        assert ("GET", path) in routes
        assert ("GET", USER + path[len(GESICA):]) in routes


#: Parameters a twin takes and its alias drops, known before this test was written. Each
#: is a request the alias silently answers differently (a GESICA corpus page ignores its
#: sort and its search box). They are listed so that none is added unseen; shrink the
#: list, never grow it.
_KNOWN_DROPPED = {
    ("GET", f"{GESICA}/corpus"): {"abstract_chars", "no_abstract", "q", "relevant_only", "sort"},
    ("POST", f"{GESICA}/upload-dataset"): {"auto_train", "lang"},
    ("GET", f"{GESICA}/pico-bulk"): {"scope"},
}


def test_no_alias_drops_a_parameter_of_its_twin():
    """The Recount button of the portrait sent `?refresh=true`; the GESICA alias had no
    such parameter, FastAPI dropped it, and the alias served the cached portrait (review
    of WP-13). A parameter the twin takes is a parameter the alias passes."""
    drift = []
    for method, path, route, twin_path, twin in _pairs():
        mine = {p.name for p in route.dependant.query_params}
        theirs = {p.name for p in twin.dependant.query_params}
        dropped = theirs - mine - _KNOWN_DROPPED.get((method, path), set())
        if dropped:
            drift.append(f"{method} {path} drops {sorted(dropped)} (twin {twin_path})")
    assert not drift, "\n".join(drift)
