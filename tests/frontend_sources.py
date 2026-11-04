"""The sources of the scenario page and of the search page, for the tests that read them.

The scenario page was one file of 11,600 lines (audit A0-09, A9-22). Since WP-37 it is a
shell, `frontend/src/components/ScenarioDetailPage.tsx`, and its tabs, sections, shared groups
and palettes under `frontend/src/components/scenario/`. The search page is App.tsx and the
parts of it cut into `frontend/src/components/search/`. A test that asks whether a page shows
something, or no longer does, reads all of that page's files, as it read the one file before:
the same scope, no wider and no narrower.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENTS = ROOT / "frontend" / "src" / "components"
SCENARIO_PAGE = COMPONENTS / "ScenarioDetailPage.tsx"
SCENARIO_MODULES = COMPONENTS / "scenario"


def scenario_page_files() -> list[Path]:
    """The shell first, then every module of the page, test files left out."""
    modules = sorted(p for p in SCENARIO_MODULES.rglob("*") if p.suffix in (".ts", ".tsx")
                     and ".test." not in p.name)
    assert modules, f"no module under {SCENARIO_MODULES}: the page was moved again"
    return [SCENARIO_PAGE, *modules]


def scenario_page_source() -> str:
    """The whole scenario page as text, its files joined in the order above."""
    return "\n".join(p.read_text(encoding="utf-8") for p in scenario_page_files())


SEARCH_MODULES = COMPONENTS / "search"


def search_page_source() -> str:
    """The whole search page as text: App.tsx, then the components cut from it."""
    modules = sorted(p for p in SEARCH_MODULES.glob("*.tsx") if ".test." not in p.name)
    assert modules, f"no module under {SEARCH_MODULES}: the page was moved again"
    return "\n".join(p.read_text(encoding="utf-8")
                     for p in [ROOT / "frontend" / "src" / "App.tsx", *modules])
