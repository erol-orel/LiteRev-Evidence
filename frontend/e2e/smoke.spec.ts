// Browser smoke test of the search page and the scenario page, driven by
// scripts/smoke_e2e.py (repository root): it boots the API on a throwaway database,
// seeds one synthetic scenario and serves the built frontend. Nothing here reaches a
// live source: the search runs on the local corpus only and the LLM generators are
// off (no OpenAI key), so the test is deterministic and works offline.
import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { en } from "../src/i18n/locales/en";
import { fr } from "../src/i18n/locales/fr";

const SCENARIO_NAME = process.env.E2E_SCENARIO_NAME ?? "Smoke corpus";
const SCENARIO_QUERY = process.env.E2E_SCENARIO_QUERY ?? "influenza AND surveillance";
const ARTICLES = Number(process.env.E2E_ARTICLES ?? 40);
const API_KEY = process.env.E2E_API_KEY ?? "smoke-key";

/** Any uncaught page error or 5xx answer from the API fails the test at the end. */
function watchBrowser(page: Page): () => void {
  const problems: string[] = [];
  page.on("pageerror", (e) => problems.push(`page error: ${e.message}`));
  page.on("response", (r) => {
    if (r.status() >= 500) problems.push(`HTTP ${r.status()} on ${r.url()}`);
  });
  return () => expect(problems, "errors seen by the browser").toEqual([]);
}

/** Open the app with the interface language and the access key already chosen. Every API
 *  route needs a key since 31 October 2026 (one per user): without one, the app asks for it.
 *  The key is the master key, which tries the seven-step review (lib/preview.ts): the tests of
 *  the review page's tabs ask for the classic view, `steps` keeps the steps. */
async function openApp(page: Page, opts: { lang?: "fr" | "en"; withKey?: boolean; steps?: boolean } = {}) {
  await page.addInitScript(({ lang, key, steps }) => {
    if (lang) localStorage.setItem("literev-lang", lang);
    if (key) localStorage.setItem("api_key", key);
    if (!steps) localStorage.setItem("literev.preview.review_steps", "classic");
  }, { lang: opts.lang, key: opts.withKey === false ? "" : API_KEY, steps: !!opts.steps });
  await page.goto("/");
}

test("asks for the access key, and opens once it is given", async ({ page }) => {
  await openApp(page, { lang: "en", withKey: false });
  await expect(page.getByRole("heading", { name: en.accessKey.title })).toBeVisible();
  await page.getByLabel(en.accessKey.placeholder).fill(API_KEY);
  await page.getByRole("button", { name: en.accessKey.submit }).click();
  await nav(page, en.nav.scenarios).click();
  await expect(seededCard(page)).toBeVisible();
});

// The pages, the sections of a scenario and their sub-sections are tabs (WP-24).
const nav = (page: Page, label: string) => page.getByRole("tab", { name: label, exact: true }).first();
const seededCard = (page: Page) => page.getByTestId("scenario-card").filter({ hasText: SCENARIO_NAME }).first();

test("lists the seeded scenario and keeps the chosen language across reloads", async ({ page }) => {
  const check = watchBrowser(page);
  await openApp(page);                                   // fr-FR browser → French interface
  await nav(page, fr.nav.scenarios).click();
  await expect(seededCard(page)).toBeVisible();
  await expect(seededCard(page)).toContainText(`${fr.scenarios.savedSearchPrefix}${SCENARIO_QUERY}`);
  await expect(seededCard(page)).toContainText(`${ARTICLES} ${fr.scenarios.articles}`);

  await page.getByRole("button", { name: "EN", exact: true }).click();
  await expect(nav(page, en.nav.scenarios)).toBeVisible();
  await expect(seededCard(page)).toContainText(`${en.scenarios.savedSearchPrefix}${SCENARIO_QUERY}`);

  await page.reload();
  await expect(nav(page, en.nav.search)).toBeVisible();  // the choice is persisted
  await expect(nav(page, en.nav.scenarios)).toBeVisible();
  check();
});

test("opens the scenario page: header, corpus, PRISMA flow and clustering", async ({ page }) => {
  const check = watchBrowser(page);
  await openApp(page, { lang: "en" });
  await nav(page, en.nav.scenarios).click();
  await seededCard(page).getByRole("button", { name: en.scenarios.detailPage, exact: true }).click();

  // Header: title and corpus size. The query is NOT here: a review strategy runs to
  // thousands of characters and used to push the page below the fold, so the header says
  // how long it is and where it lives, and the Strategy tab holds the query itself.
  await expect(page.getByRole("heading", { level: 2, name: SCENARIO_NAME })).toBeVisible();
  await expect(page.getByText(`${ARTICLES} ${en.scenarioDetail.page.articles}`, { exact: true })).toBeVisible();
  await expect(page.getByText(`${en.scenarios.savedSearchPrefix}${SCENARIO_QUERY}`)).toHaveCount(0);
  await expect(page.getByText(
    en.scenarioDetail.page.queryInStrategy.replace("{chars}", String(SCENARIO_QUERY.length)),
  )).toBeVisible();

  // Corpus & Review → Corpus: the article list with the seeded titles.
  await expect(page.getByText(/Benchmark article \d+/).first()).toBeVisible();
  await expect(page.getByText(`${en.scenarioDetail.corpus.corpusTitlePrefix} (${ARTICLES} ${en.scenarioDetail.corpus.corpusTitleArticles})`)).toBeVisible();

  // PRISMA: the flow is computed and its first stage shows the corpus size.
  await nav(page, en.scenarioDetail.review.subPrisma).click();
  await expect(page.getByText(en.scenarioDetail.prisma.title)).toBeVisible();
  await expect(page.getByText(en.scenarioDetail.prisma.stage1)).toBeVisible();
  await expect(page.getByText(en.scenarioDetail.prisma.duplicatesRemoved)).toBeVisible();
  await expect(page.getByText(en.scenarioDetail.prisma.stage2)).toBeVisible();

  // Strategy: the query the header no longer carries, with its length, and the plan of
  // what each database will receive of it.
  await nav(page, en.scenarioDetail.page.sections.queries).click();
  await expect(page.getByText(en.scenarioDetail.queries.scenarioQuery, { exact: true })).toBeVisible();
  await expect(page.getByText(SCENARIO_QUERY, { exact: true }).first()).toBeVisible();
  // `exact` matters: the header sentence names the same length, so a substring match
  // would find two elements and say nothing about where the query itself is.
  await expect(page.getByText(
    en.scenarioDetail.queries.queryChars.replace("{chars}", String(SCENARIO_QUERY.length)),
    { exact: true },
  )).toBeVisible();

  // Visualization: the cached clustering is rendered in the interface language.
  await nav(page, en.scenarioDetail.page.sections.viz).click();
  await expect(page.getByText("Cluster 1", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("Synthetic summary.").first()).toBeVisible();

  // Knowledge graph: the evidence gap map is the default mode of a user scenario and answers
  // without an LLM (its axes, or an explicit empty state, never an error); the concept map
  // ("Map") answers the same way, and the similarity network stays.
  await nav(page, en.scenarioDetail.vizTab.subKnowledgeGraph).click();
  const gm = en.scenarioDetail.knowledgeGraph.gapMap;
  await expect(page.getByText(gm.noAxes)
    .or(page.getByText(gm.rowAxis, { exact: true })).first()).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(gm.failed.split("{error}")[0].trim())).toHaveCount(0);
  await page.getByRole("button", { name: en.scenarioDetail.knowledgeGraph.modeConcepts, exact: true }).click();
  await expect(page.getByText(en.scenarioDetail.knowledgeGraph.conceptTitle)
    .or(page.getByText(en.scenarioDetail.knowledgeGraph.noConcepts)).first()).toBeVisible({ timeout: 15_000 });
  // The concept map is composed by the user: removing a category takes it out of the
  // graph and the subtitle says the map is filtered; reset brings it back.
  const kg = en.scenarioDetail.knowledgeGraph;
  const chip = page.getByRole("button", { name: new RegExp(`^${kg.conceptTypes.topic}`) });
  if (await chip.count()) {
    await chip.first().click();
    await expect(page.getByText(new RegExp(kg.filtered.replace("{total}", "\\d+")))).toBeVisible();
    await page.getByRole("button", { name: kg.resetFilters }).click();
    await expect(page.getByText(new RegExp(kg.filtered.replace("{total}", "\\d+")))).toHaveCount(0);
  }

  await page.getByRole("button", { name: en.scenarioDetail.knowledgeGraph.modeArticles, exact: true }).click();
  await expect(page.getByText(en.scenarioDetail.knowledgeGraph.title)
    .or(page.getByText(en.scenarioDetail.knowledgeGraph.noArticleEmbeddings)).first()).toBeVisible({ timeout: 15_000 });
  check();
});

// Delivery 2 (11 November 2026): the master key tries the review page as seven steps; each
// step opens the screens the tabs had, and the classic view brings the tabs back.
test("shows the review in seven steps to a key with the preview, and the tabs on request", async ({ page }) => {
  const check = watchBrowser(page);
  const S = en.scenarioDetail.steps;
  await openApp(page, { lang: "en", steps: true });
  await nav(page, en.nav.scenarios).click();
  await seededCard(page).getByRole("button", { name: en.scenarios.detailPage, exact: true }).click();
  const rail = page.getByRole("navigation", { name: S.railLabel });
  await expect(rail).toBeVisible();
  await expect(page.getByRole("tablist", { name: en.a11y.scenarioSections })).toHaveCount(0);
  // What to do next heads the steps (Lot C); the master key is in expert mode by default.
  await expect(page.getByTestId("next-action")).toBeVisible();
  await expect(page.getByRole("switch", { name: en.scenarioDetail.next.expert })).toHaveAttribute("aria-checked", "true");
  await expect(page.getByText(
    S.queryInStep.replace("{chars}", String(SCENARIO_QUERY.length)),
  )).toBeVisible();

  // 2 Records, open first: the corpus list, read only; its decisions are step 3's.
  await expect(page.getByText(/Benchmark article \d+/).first()).toBeVisible();
  await expect(page.getByTestId("decisions-in-screening")).toBeVisible();
  // The step sets the threshold and says what it moves; its list reads 25 records at a time
  // (Lot C).
  await expect(page.getByTestId("threshold-edge-head")).toBeVisible();
  const CS = en.scenarioDetail.corpus;
  const range = page.getByTestId("corpus-range");
  await expect(range).toHaveText(CS.showingRange.replace("{from}", "1").replace("{to}", "25").replace("{total}", String(ARTICLES)));
  await page.getByRole("button", { name: CS.pageN.replace("{n}", "2"), exact: true }).click();
  await expect(range).toHaveText(CS.showingRange.replace("{from}", "26").replace("{to}", String(ARTICLES)).replace("{total}", String(ARTICLES)));
  await page.getByRole("button", { name: CS.pageN.replace("{n}", "1"), exact: true }).click();
  await expect(range).toHaveText(CS.showingRange.replace("{from}", "1").replace("{to}", "25").replace("{total}", String(ARTICLES)));
  await expect(rail.getByRole("button", { name: new RegExp(`^${S.search}`) })).toContainText(S.state.done);
  // 3 Screening, from the note: the same list with its decisions, then the PRISMA flow.
  await page.getByRole("button", { name: S.goToScreening, exact: true }).click();
  await expect(rail.getByRole("button", { name: new RegExp(`^${S.screening}`) })).toHaveAttribute("aria-current", "step");
  await expect(page.getByRole("tab", { name: S.titleAbstract, exact: true })).toHaveAttribute("aria-selected", "true");
  // Step 3 opens on the queue, one record at a time (Lot C): I includes it and moves on, Z
  // undoes it, so that the seeded review stays as it was for the tests after this one.
  const screeningStep = page.locator('[data-section="screening"]');
  const queue = screeningStep.getByTestId("screening-queue");
  const first = await queue.getByTestId("queue-article").getByRole("heading").textContent();
  await page.keyboard.press("i");
  await expect(queue.getByTestId("queue-last")).toBeVisible();
  await expect(queue.getByTestId("queue-article").getByRole("heading")).not.toHaveText(first ?? "");
  await page.keyboard.press("z");
  await expect(queue.getByTestId("queue-article").getByRole("heading")).toHaveText(first ?? "");
  await page.getByRole("button", { name: en.scenarioDetail.queue.viewList, exact: true }).click();
  // Step 2's list stays mounted, hidden: read the one step 3 shows.
  await expect(screeningStep.getByText(/Benchmark article \d+/).first()).toBeVisible();
  await expect(screeningStep.getByTestId("decisions-in-screening")).toHaveCount(0);
  await page.getByRole("tab", { name: S.prismaFlow, exact: true }).click();
  await expect(page.getByText(en.scenarioDetail.prisma.stage1)).toBeVisible();
  // 1 Question and search: the query itself.
  await rail.getByRole("button", { name: new RegExp(`^${S.search}`) }).click();
  await expect(page.getByText(SCENARIO_QUERY, { exact: true }).first()).toBeVisible();
  // Map the field: the clustering.
  await rail.getByRole("button", { name: new RegExp(`^${S.map}`) }).click();
  await expect(page.getByText("Cluster 1", { exact: true }).first()).toBeVisible();

  // On a phone the rail scrolls inside itself, and the page stays as wide as the screen: the
  // words of each step's state for a screen reader stretched it to 1046 px at 390.
  await page.setViewportSize({ width: 390, height: 900 });
  await rail.getByRole("button", { name: new RegExp(`^${S.records}`) }).click();
  await expect(page.getByText(/Benchmark article \d+/).first()).toBeVisible();
  await expectWalkClean(page, "the seven steps (dark, 390)");
  await page.setViewportSize({ width: 1280, height: 900 });

  // The classic view: the tabs again.
  await page.getByRole("button", { name: S.previewOff, exact: true }).click();
  await expect(page.getByRole("tablist", { name: en.a11y.scenarioSections })).toBeVisible();
  await expect(rail).toHaveCount(0);
  check();
});

// WP-26 (audit A8-13): every visit of a tab read everything again, and the sub-tabs of one tab
// read the same resources on their own. The requests the browser sends over a round trip of
// the scenario page's tabs, counted.
test("reads the corpus page, the model spec and the connectors once over a tab round trip", async ({ page }) => {
  const check = watchBrowser(page);
  const asked: string[] = [];
  page.on("request", (r) => {
    const url = new URL(r.url());
    if (r.method() === "GET" && url.pathname.startsWith("/api/")) asked.push(`${url.pathname}${url.search}`);
  });
  const count = (re: RegExp) => asked.filter((u) => re.test(u)).length;
  const CORPUS_PAGE = /\/corpus\?/;
  const SPEC = /\/model\/spec\?/;
  const CONNECTORS = /\/model\/connectors/;
  const settle = () => page.waitForLoadState("networkidle");

  await openApp(page, { lang: "en" });
  await nav(page, en.nav.scenarios).click();
  await seededCard(page).getByRole("button", { name: en.scenarios.detailPage, exact: true }).click();
  await expect(page.getByText(/Benchmark article \d+/).first()).toBeVisible();
  await settle();
  expect(count(CORPUS_PAGE)).toBe(1);

  // Variables & Model: its three sub-tabs show the spec, read once; SEIR reads the connectors.
  const VM = en.scenarioDetail.variablesModelTab;
  await nav(page, en.scenarioDetail.page.sections.variables).click();
  await nav(page, VM.subSeir).click();
  await nav(page, VM.subModel).click();
  await settle();
  expect(count(SPEC)).toBe(1);
  expect(count(CONNECTORS)).toBe(1);

  // Back to the corpus (kept on the page) and to Variables & Model again (kept in the cache).
  await nav(page, en.scenarioDetail.page.sections.review).click();
  await expect(page.getByText(/Benchmark article \d+/).first()).toBeVisible();
  await nav(page, en.scenarioDetail.page.sections.variables).click();
  await nav(page, VM.subSeir).click();
  await nav(page, VM.subData).click();
  await settle();
  expect(count(CORPUS_PAGE)).toBe(1);
  expect(count(SPEC)).toBe(1);
  expect(count(CONNECTORS)).toBe(1);
  check();
});

test("runs a two-facet search on the local corpus and names the scenario with the AND", async ({ page }) => {
  const check = watchBrowser(page);
  await openApp(page, { lang: "en", withKey: true });

  const query = page.getByPlaceholder(en.search.queryPlaceholder);
  await query.fill("influenza AND surveillance");
  // The kind of the main query is detected from its syntax.
  await expect(page.getByRole("button", { name: new RegExp(`^${en.search.subQueryKindBoolean}`) })).toBeVisible();

  // Second facet, intersected with the first.
  await page.getByRole("button", { name: `+ ${en.search.addSubQuery}` }).click();
  await page.getByPlaceholder(en.search.subQueryPlaceholder).fill("wastewater");
  await page.getByRole("button", { name: en.search.combinatorIntersection, exact: true }).click();

  // Live sources are searched by default (since 5 November 2026: unticked, a new search read
  // only LiteRev's library, without a word). This run is offline, so it unticks them: local
  // corpus only. The preprint exclusion is off by default: a search keeps preprints unless asked.
  const live = page.getByRole("checkbox", { name: en.search.includeLive });
  await expect(live).toBeChecked();
  await live.uncheck();
  await expect(live).not.toBeChecked();
  await expect(page.getByRole("checkbox", { name: en.search.excludePreprints })).not.toBeChecked();
  await page.locator("#search-btn").click();             // the nav tab is also named "Search"

  // The corpus is built server-side, then its first articles are shown. The count is the
  // whole corpus, no longer called "relevant": the relevant ones have their own line.
  await expect(page.getByText(new RegExp(`\\d+ ${en.search.documents} · `)).first())
    .toBeVisible({ timeout: 60_000 });
  await expect(page.getByText(/Benchmark article \d+/).first()).toBeVisible();

  // The saved search carries the whole expression, AND included.
  const combined = "(influenza AND surveillance) AND (wastewater)";
  await nav(page, en.nav.scenarios).click();
  const card = page.getByTestId("scenario-card").filter({ hasText: combined }).first();
  await expect(card).toBeVisible();
  await expect(card).toContainText(`${en.scenarios.savedSearchPrefix}${combined}`);
  check();
});

test("keeps its place across a reload, and opens a scenario from a shared link", async ({ page }) => {
  // The app went back to the Search tab on every refresh, and the ?scenario= deep link
  // the alert emails carry was deliberately wiped on load, so it could not be reused and
  // did nothing at all unless the Scenarios tab already happened to be open.
  const check = watchBrowser(page);
  await openApp(page, { lang: "en" });

  // A tab survives the refresh.
  await nav(page, en.nav.scenarios).click();
  await expect(page).toHaveURL(/[?&]tab=scenarios/);
  await page.reload();
  await expect(seededCard(page)).toBeVisible();

  // So does an open scenario, and the address bar is the one you would send a colleague.
  await seededCard(page).getByRole("button", { name: en.scenarios.detailPage, exact: true }).click();
  await expect(page.getByRole("heading", { level: 2, name: SCENARIO_NAME })).toBeVisible();
  await expect(page).toHaveURL(/[?&]scenario=/);
  const shared = page.url();
  await page.reload();
  await expect(page.getByRole("heading", { level: 2, name: SCENARIO_NAME })).toBeVisible();

  // That link opens the scenario from a cold start, whatever tab you were last on.
  await page.goto("/");
  await expect(nav(page, en.nav.search)).toBeVisible();
  await page.goto(shared);
  await expect(page.getByRole("heading", { level: 2, name: SCENARIO_NAME })).toBeVisible();

  // Leaving the scenario drops it from the URL: the address never claims more than what
  // is on screen.
  await page.getByRole("button", { name: en.scenarioDetail.page.back, exact: true }).first().click();
  await expect(page).not.toHaveURL(/[?&]scenario=/);

  // So does leaving it for another tab (WP-22): the parameter stayed, and a reload on the
  // Search tab reopened the scenario on the Scenarios tab.
  await page.goto(shared);
  await expect(page.getByRole("heading", { level: 2, name: SCENARIO_NAME })).toBeVisible();
  await nav(page, en.nav.search).click();
  await expect(page).not.toHaveURL(/[?&]scenario=/);
  await page.reload();
  await expect(page.getByPlaceholder(en.search.queryPlaceholder)).toBeVisible();
  await expect(page.getByRole("heading", { level: 2, name: SCENARIO_NAME })).toHaveCount(0);
  check();
});

// ── Accessibility and phone width (WP-24) ──────────────────────────────────────────────
// The audit's browser walk counted 200 unnamed buttons on a scenario page, fields named by a
// placeholder or by nothing, and a page that scrolled sideways at 390 px. These pin the fix:
// the same walk, and an axe run that fails on any serious or critical violation.

/** Fails on any serious or critical violation axe finds on the page as it stands. Contrast is
 *  among its rules, but the page's background is a gradient, which axe cannot measure under
 *  text: the contrast of the secondary inks is computed from the theme instead
 *  (tests/test_secondary_ink_reads_in_both_themes.py). */
async function expectNoSeriousViolation(page: Page, where: string) {
  const { violations } = await new AxeBuilder({ page }).analyze();
  const serious = violations
    .filter((v) => v.impact === "serious" || v.impact === "critical")
    .map((v) => `${v.id} (${v.impact}, ${v.nodes.length} nodes): `
      + v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | "));
  expect(serious, `axe on ${where}`).toEqual([]);
}

/** The walk of the audit: a visible button without a name, a visible field without a label
 *  (a placeholder is not one), and a page wider than the screen. */
async function walk(page: Page) {
  return page.evaluate(() => {
    const shown = (el: Element) => {
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none";
    };
    const named = (el: Element) =>
      !!(el.getAttribute("aria-label")?.trim() || el.getAttribute("aria-labelledby")
        || el.textContent?.trim() || el.getAttribute("title")?.trim()
        || el.querySelector("img[alt]:not([alt=''])"));
    const labelled = (el: Element) => {
      if (el.getAttribute("aria-label")?.trim() || el.getAttribute("aria-labelledby")) return true;
      if (el.closest("label")) return true;
      const id = el.getAttribute("id");
      return !!(id && document.querySelector(`label[for="${CSS.escape(id)}"]`));
    };
    const outline = (el: Element) => el.outerHTML.slice(0, 160);
    return {
      unnamedButtons: [...document.querySelectorAll("button, [role=button], [role=tab]")]
        .filter(shown).filter((b) => !named(b)).map(outline),
      unlabeledFields: [...document.querySelectorAll("input, select, textarea")]
        .filter((f) => (f as HTMLInputElement).type !== "hidden").filter(shown)
        .filter((f) => !labelled(f)).map(outline),
      sideways: document.documentElement.scrollWidth > window.innerWidth,
    };
  });
}

async function expectWalkClean(page: Page, where: string) {
  const w = await walk(page);
  expect(w.unnamedButtons, `unnamed buttons on ${where}`).toEqual([]);
  expect(w.unlabeledFields, `unlabeled fields on ${where}`).toEqual([]);
  expect(w.sideways, `horizontal scroll on ${where}`).toBe(false);
}

for (const [theme, width] of [["dark", 1440], ["light", 1440], ["dark", 390]] as const) {
  test(`names every control and fits the screen, ${theme} theme at ${width} px`, async ({ page }) => {
    const check = watchBrowser(page);
    await page.setViewportSize({ width, height: 900 });
    await page.addInitScript((t) => localStorage.setItem("literev-theme", t), theme);
    await openApp(page, { lang: "en" });
    await expect(page.getByPlaceholder(en.search.queryPlaceholder)).toBeVisible();
    await expect(page.getByLabel(en.a11y.yearFrom)).toBeVisible();     // the filters have loaded
    await expectWalkClean(page, `the search page (${theme}, ${width})`);
    await expectNoSeriousViolation(page, `the search page (${theme}, ${width})`);

    await nav(page, en.nav.scenarios).click();
    await expect(seededCard(page)).toBeVisible();
    await expectWalkClean(page, `the scenario list (${theme}, ${width})`);
    await expectNoSeriousViolation(page, `the scenario list (${theme}, ${width})`);

    await seededCard(page).getByRole("button", { name: en.scenarios.detailPage, exact: true }).click();
    await expect(page.getByText(/Benchmark article \d+/).first()).toBeVisible();
    // One row open: its decision, its fields and its PICO block are on the page too.
    const opener = (key: "expandArticle" | "collapseArticle") =>
      page.getByRole("button", { name: new RegExp(`^${en.a11y[key].replace("{title}", "")}`) }).first();
    await opener("expandArticle").click();
    await expect(opener("collapseArticle"))
      .toHaveAttribute("aria-expanded", "true");
    await expectWalkClean(page, `the scenario page (${theme}, ${width})`);
    await expectNoSeriousViolation(page, `the scenario page (${theme}, ${width})`);
    check();
  });
}

test("moves along the tabs with the arrow keys, and closes a dialog with Escape", async ({ page }) => {
  const check = watchBrowser(page);
  await openApp(page, { lang: "en" });
  const search = nav(page, en.nav.search);
  await expect(search).toHaveAttribute("aria-selected", "true");
  await search.focus();
  await page.keyboard.press("ArrowRight");
  await expect(nav(page, en.nav.scenarios)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(nav(page, en.nav.scenarios)).toHaveAttribute("aria-selected", "true");
  await expect(seededCard(page)).toBeVisible();

  await page.getByRole("button", { name: en.header.demoVideo, exact: true }).click();
  const dialog = page.getByRole("dialog", { name: en.header.demoVideoTitleShort });
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  check();
});
