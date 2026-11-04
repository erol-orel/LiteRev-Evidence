"""The sources of the scenario page, for the tests that read what it shows.

The page was one file of 11,600 lines (audit A0-09, A9-22). Since WP-37 it is a shell,
`frontend/src/components/ScenarioDetailPage.tsx`, and its tabs, sections, shared groups and
palettes under `frontend/src/components/scenario/`. A test that asks whether the scenario page
shows something reads all of these files, as it read the one file before: the same scope, no
wider and no narrower.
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
