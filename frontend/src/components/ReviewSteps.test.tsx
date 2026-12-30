import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { forgetKeyAccess, hasPreviewIn, loadKeyAccess, previewsOf } from "../lib/access";
import { forgetPreviewChoices, PREVIEW_REVIEW_STEPS } from "../lib/preview";
import { forgetExpertChoice } from "../lib/expertMode";
import { setAdminKey, clearAdminKey } from "../lib/adminMonitor";
import { ScenarioDetailPage } from "./ScenarioDetailPage";
import { AdminUsers } from "./AdminUsers";
import { placeOfSection, STEPS, toolsFor } from "./scenario/steps/places";
import { ArticleRow } from "./scenario/review/ArticleRow";
import { ScreeningModeContext } from "../lib/screeningMode";
import type { CorpusArticle } from "../lib/api";

// Delivery 2 (11 November 2026): the review page as the poster's seven steps, tried by the keys
// that have the preview `review_steps` while every other key keeps the tabs. The master key has
// every preview; the admin panel switches it on for a user key. Whoever has it can go back to the
// tabs, and the choice is kept in that browser.

const SID = "usr-steps-0001";
const T = en.scenarioDetail.steps;

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

function stubServer(previews: string[] | undefined, capabilities: string[] = [],
                    more: (url: string, init?: RequestInit) => Response | null = () => null,
                    role: "master" | "user" | "read_only" = "user") {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const extra = more(url, init);
    if (extra) return extra;
    if (url.includes("/access/me")) {
      return answer({ role, kind: role === "master" ? "master" : "user", read_only: role === "read_only", name: "Uma",
        ...(previews === undefined ? {} : { previews }) });
    }
    if (url.includes("/detail")) {
      return answer({
        id: SID, title: "Mpox review", kind: "review", description: "", cluster: "user", query: "mpox",
        capabilities, recommended_actions: [], boolean_queries: [], nl_queries: [],
        evidence_extraction_prompt: "", keywords: [],
        corpus_stats: { total: 3, with_fulltext: 0, years_covered: 1, journals_count: 0 },
      });
    }
    return answer({ detail: "not here" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function page() {
  return render(<LanguageProvider><ScenarioDetailPage scenarioId={SID} onBack={() => {}} /></LanguageProvider>);
}

beforeEach(() => {
  localStorage.setItem("literev-lang", "en");
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  forgetKeyAccess();
  forgetPreviewChoices();
  forgetExpertChoice();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  forgetPreviewChoices();
  clearAdminKey();
});

describe("the previews a key has", () => {
  it("are read from /access/me, none from a server older than them", async () => {
    expect(previewsOf({ previews: ["review_steps"] })).toEqual(["review_steps"]);
    expect(previewsOf({})).toEqual([]);
    expect(previewsOf({ previews: "review_steps" as unknown as string[] })).toEqual([]);
    expect(hasPreviewIn({ status: "pending", role: null }, PREVIEW_REVIEW_STEPS)).toBe(false);
    expect(hasPreviewIn({ status: "failed", role: null }, PREVIEW_REVIEW_STEPS)).toBe(false);
    stubServer(["review_steps"]);
    expect(hasPreviewIn(await loadKeyAccess(), PREVIEW_REVIEW_STEPS)).toBe(true);
    forgetKeyAccess();
    stubServer(undefined);
    expect(hasPreviewIn(await loadKeyAccess(), PREVIEW_REVIEW_STEPS)).toBe(false);
  });
});

describe("the review page of a key without the preview", () => {
  it("keeps its tabs and offers no switch", async () => {
    // The read-only demo key: its tour films the tabs.
    stubServer([], [], () => null, "read_only");
    page();
    expect(await screen.findByRole("tablist", { name: en.a11y.scenarioSections })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("button", { name: T.previewOn })).not.toBeInTheDocument());
    expect(screen.queryByRole("navigation", { name: T.railLabel })).not.toBeInTheDocument();
  });
});

describe("the review page of a user key", () => {
  it("has the seven steps alone, without the preview and without a way back to the tabs", async () => {
    stubServer([]);
    page();
    expect(await screen.findByRole("navigation", { name: T.railLabel })).toBeInTheDocument();
    expect(screen.queryByRole("tablist", { name: en.a11y.scenarioSections })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: T.previewOff })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: T.previewOn })).not.toBeInTheDocument();
  });

  it("ignores a choice of the tabs this browser remembers from another key", async () => {
    localStorage.setItem("literev.preview.review_steps", "classic");
    stubServer([]);
    page();
    expect(await screen.findByRole("navigation", { name: T.railLabel })).toBeInTheDocument();
    expect(screen.queryByRole("tablist", { name: en.a11y.scenarioSections })).not.toBeInTheDocument();
  });
});

describe("the review page of a key with the preview", () => {
  it("shows the seven steps and the tools instead of the tabs", async () => {
    stubServer(["review_steps"]);
    page();
    const rail = await screen.findByRole("navigation", { name: T.railLabel });
    const steps = within(rail).getAllByRole("listitem").slice(0, 7);
    expect(steps.map((li) => li.textContent)).toEqual([
      `1${T.search}${T.searchHint}`, `2${T.records}${T.recordsHint}`, `3${T.screening}${T.screeningHint}`,
      `4${T.extraction}${T.extractionHint}`, `5${T.analysis}${T.analysisHint}`,
      `6${T.synthesis}${T.synthesisHint}`, `7${T.updates}${T.updatesHint}`,
    ]);
    expect(within(rail).getByRole("button", { name: T.ask })).toBeInTheDocument();
    expect(within(rail).getByRole("button", { name: T.map })).toBeInTheDocument();
    expect(within(rail).getByRole("button", { name: T.reports })).toBeInTheDocument();
    // A literature review has no forecast.
    expect(within(rail).queryByRole("button", { name: new RegExp(T.forecast) })).not.toBeInTheDocument();
    expect(screen.queryByRole("tablist", { name: en.a11y.scenarioSections })).not.toBeInTheDocument();
    // It opens on the records, as the tabs opened on the corpus.
    expect(within(rail).getByRole("button", { name: new RegExp(T.records) })).toHaveAttribute("aria-current", "step");
    fireEvent.click(within(rail).getByRole("button", { name: new RegExp(T.screening) }));
    expect(within(rail).getByRole("button", { name: new RegExp(T.screening) })).toHaveAttribute("aria-current", "step");
    expect(screen.getByRole("tab", { name: T.prismaFlow })).toBeInTheDocument();
  });

  it("goes back to the tabs, and the browser remembers it", async () => {
    // The master key keeps the switch; a user key has the steps alone.
    stubServer(["review_steps"], [], () => null, "master");
    const first = page();
    fireEvent.click(await screen.findByRole("button", { name: T.previewOff }));
    expect(await screen.findByRole("tablist", { name: en.a11y.scenarioSections })).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: T.railLabel })).not.toBeInTheDocument();
    expect(localStorage.getItem("literev.preview.review_steps")).toBe("classic");
    first.unmount();
    forgetPreviewChoices();          // a new page load: only the browser's storage remains
    localStorage.setItem("literev.preview.review_steps", "classic");
    page();
    expect(await screen.findByRole("tablist", { name: en.a11y.scenarioSections })).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: T.previewOn }));
    expect(await screen.findByRole("navigation", { name: T.railLabel })).toBeInTheDocument();
    expect(localStorage.getItem("literev.preview.review_steps")).toBeNull();
  });
});

describe("the rail says where each step stands", () => {
  it("marks each step done, under way or to do, and the one next", async () => {
    const counts = {
      counts: { threshold: 0.45, total: 1200, above_threshold: 400, below_threshold: 700, unscored: 100,
        scored: 1100, reranked: 0, relevant: 380, above_excluded: 20, above_rerank_cut: 0, included_below: 5,
        included: 105, excluded: 30, pending: 1065, with_fulltext: 40, chunkless: 0 },
      in_progress: false, consistent: true, mismatches: [], corpus_links: 1200,
    };
    const output = (key: string, state: string, extra: object = {}) => ({
      key, name: key, shape: "artefact", state, n: null, of: null, n_done: null, generated_at: null, why: null,
      cost: "free", stage: "x", tab: "x", needs: null, rebuild: null, ...extra });
    stubServer(["review_steps"], [], (url) => {
      if (url.includes("/outputs")) {
        return answer({ scenario_id: SID, kind: "review", n_corpus: 1200, n_relevant: 380, corpus_touched_at: null,
          tally: {}, todo: [], complete: false, cost_of_todo: {}, outputs: [
            output("scores", "ready", { shape: "coverage" }),
            output("pico", "partial", { shape: "coverage", n: 190, of: 380, n_done: 190 }),
            output("brief_portrait", "ready"), output("brief_report", "ready"),
            output("epi_params", "missing", { shape: "coverage" }),
          ] });
      }
      if (url.includes("/counts")) return answer(counts);
      return null;
    });
    page();
    const rail = await screen.findByRole("navigation", { name: T.railLabel });
    const step = (name: string) => within(rail).getByRole("button", { name: new RegExp(`^${name}`) });
    await waitFor(() => expect(step(T.records)).toHaveTextContent(T.state.done));
    expect(step(T.search)).toHaveTextContent(T.state.done);
    // 120 of the 400 records above the threshold are decided.
    expect(step(T.screening)).toHaveTextContent(T.state.partial.replace("{n}", "120").replace("{of}", "400"));
    expect(step(T.screening)).toHaveTextContent("30%");
    expect(step(T.extraction)).toHaveTextContent(T.state.partial.replace("{n}", "190").replace("{of}", "380"));
    expect(step(T.synthesis)).toHaveTextContent(T.state.done);
    expect(step(T.analysis)).toHaveTextContent(T.state.todo);
    // The first step not finished, in the order of the review.
    expect(within(rail).getByTestId("next-step").closest("button")).toBe(step(T.screening));
  });
});

describe("the next action of a user key", () => {
  const N = en.scenarioDetail.next;
  const reviewServer = (chosen: boolean, decided = true, byThreshold = false) => {
    let declared = byThreshold;
    const counts = {
      counts: { threshold: 0.45, total: 1200, above_threshold: 400, below_threshold: 700, unscored: 100,
        scored: 1100, reranked: 0, relevant: 380, above_excluded: decided ? 20 : 0, above_rerank_cut: 0,
        included_below: decided ? 5 : 0, included: decided ? 105 : 0, excluded: decided ? 30 : 0,
        pending: 1065, with_fulltext: 40, chunkless: 0 },
      in_progress: false, consistent: true, mismatches: [], corpus_links: 1200,
    };
    const output = (key: string, state: string, extra: object = {}) => ({
      key, name: key, shape: "artefact", state, n: null, of: null, n_done: null, generated_at: null, why: null,
      cost: "free", stage: "x", tab: "x", needs: null, rebuild: null, ...extra });
    return stubServer([], [], (url, init) => {
      if (url.includes("/outputs")) {
        return answer({ scenario_id: SID, kind: "review", n_corpus: 1200, n_relevant: 380, corpus_touched_at: null,
          tally: {}, todo: ["pico"], complete: false, cost_of_todo: {}, outputs: [
            output("scores", "ready", { shape: "coverage" }),
            output("pico", "partial", { shape: "coverage", n: 190, of: 380, n_done: 190 }),
            output("brief_portrait", "ready"), output("brief_report", "missing"),
          ] });
      }
      if (url.includes("/settings")) {
        if (init?.method === "PATCH") declared = JSON.parse(String(init.body)).screening_by_threshold;
        return answer({ scenario_id: SID, similarity_threshold: 0.45, threshold_chosen: chosen,
          screening_by_threshold: declared, screening_by_threshold_at: declared ? "2026-12-10T10:00:00" : null });
      }
      if (url.includes("/corpus") && url.includes("to_screen=true")) {
        return answer({ scenario_id: SID, total: 1200, filtered_total: 280, year_distribution: [], source_distribution: [],
          articles: [{ id: 77, title: "Mpox vaccine uptake among contacts", abstract: "A cohort of contacts.", year: 2024,
            source: "pubmed", url: null, authors: "Doe J", doi: null, journal: null, keywords: null, language: "en",
            study_design: null, sample_size: null, country: null, citation_count: null, open_access: null,
            has_fulltext: false, similarity_score: 0.7, screening_status: "pending" }] });
      }
      if (url.includes("/counts")) return answer(counts);
      return null;
    });
  };

  it("opens the page on what to do next, with its button, and what comes after it", async () => {
    reviewServer(true);
    page();
    const head = await screen.findByTestId("next-action");
    // 120 of the 400 records above the threshold are decided: 280 are left.
    await waitFor(() => expect(within(head).getByTestId("next-action-text"))
      .toHaveTextContent(N.todo.screen.replace("{n}", "280")));
    expect(within(head).getByText(N.todo.read.replace("{n}", "190").replace("{of}", "380"))).toBeInTheDocument();
    // The brief is not proposed yet: it would count the 280 records nobody screened as kept.
    expect(within(head).queryByText(N.todo.brief)).not.toBeInTheDocument();
    // The rail marks the same step.
    const rail = screen.getByRole("navigation", { name: T.railLabel });
    expect(within(rail).getByTestId("next-step").closest("button")).toHaveAttribute("data-place", "screening");
    fireEvent.click(within(head).getByTestId("next-action-go"));
    await waitFor(() => expect(within(rail).getByRole("button", { name: new RegExp(`^${T.screening}`) }))
      .toHaveAttribute("aria-current", "step"));
    // Step 3 opens on the queue, one record at a time; the list is one click away.
    const queue = await screen.findByTestId("screening-queue");
    expect(await within(queue).findByText("Mpox vaccine uptake among contacts")).toBeInTheDocument();
    expect(within(queue).getByTestId("queue-left")).toHaveTextContent(
      en.scenarioDetail.queue.leftMany.replace("{n}", "280"));
    fireEvent.click(screen.getByRole("button", { name: en.scenarioDetail.queue.viewList }));
    await waitFor(() => expect(screen.queryByTestId("screening-queue")).not.toBeInTheDocument());
  });

  it("on the step it names, brings the queue back instead of doing nothing", async () => {
    reviewServer(true);
    page();
    const head = await screen.findByTestId("next-action");
    await waitFor(() => expect(within(head).getByTestId("next-action-go")).toHaveTextContent(N.go.screening));
    fireEvent.click(within(head).getByTestId("next-action-go"));
    await screen.findByTestId("screening-queue");
    // Now on step 3: the button says the work is below, and brings back the queue from the list.
    expect(within(head).getByTestId("next-action-go")).toHaveTextContent(N.goHere.screening);
    fireEvent.click(screen.getByRole("button", { name: en.scenarioDetail.queue.viewList }));
    await waitFor(() => expect(screen.queryByTestId("screening-queue")).not.toBeInTheDocument());
    fireEvent.click(within(head).getByTestId("next-action-go"));
    expect(await screen.findByTestId("screening-queue")).toBeInTheDocument();
  });

  it("lets the threshold be the screening, and then sends to the reading", async () => {
    const fetchMock = reviewServer(true);
    page();
    const rail = await screen.findByRole("navigation", { name: T.railLabel });
    fireEvent.click(within(rail).getByRole("button", { name: new RegExp(`^${T.screening}`) }));
    const offer = await screen.findByTestId("threshold-screening");
    expect(offer).toHaveAttribute("data-declared", "false");
    expect(offer).toHaveTextContent(en.scenarioDetail.thresholdScreening.offer
      .replace("{n}", "380").replace("{threshold}", "0.45"));
    fireEvent.click(within(offer).getByTestId("threshold-screening-declare"));
    await waitFor(() => expect(screen.getByTestId("threshold-screening")).toHaveAttribute("data-declared", "true"));
    const patch = fetchMock.mock.calls.find(([u, i]) => String(u).includes("/settings") && i?.method === "PATCH");
    expect(JSON.parse(String(patch?.[1]?.body))).toEqual({ screening_by_threshold: true });
    fireEvent.click(screen.getByTestId("threshold-screening-next"));
    await waitFor(() => expect(within(rail).getByRole("button", { name: new RegExp(`^${T.extraction}`) }))
      .toHaveAttribute("aria-current", "step"));
  });

  it("asks nothing more of the screening once the threshold is the screening", async () => {
    reviewServer(true, false, true);
    page();
    const head = await screen.findByTestId("next-action");
    await waitFor(() => expect(within(head).getByTestId("next-action-text"))
      .toHaveTextContent(N.todo.read.replace("{n}", "190").replace("{of}", "380")));
    expect(within(head).queryByText(N.todo.screen.replace("{n}", "400"))).not.toBeInTheDocument();
    const rail = screen.getByRole("navigation", { name: T.railLabel });
    const step3 = within(rail).getByRole("button", { name: new RegExp(`^${T.screening}`) });
    expect(step3.querySelector("[data-state]")).toHaveAttribute("data-state", "done");
    expect(step3).toHaveTextContent(T.state.screenedByThreshold);
  });

  it("asks for the threshold first while nobody chose it and nothing is decided", async () => {
    reviewServer(false, false);
    page();
    const head = await screen.findByTestId("next-action");
    await waitFor(() => expect(within(head).getByTestId("next-action-text")).toHaveTextContent(N.todo.thresholdStart.replace("{threshold}", "0.45")));
    // The page opens on step 2, where the threshold is set: the button says it is below.
    expect(within(head).getByTestId("next-action-go")).toHaveTextContent(N.goHere.threshold);
    expect(within(head).getByText(N.todo.screen.replace("{n}", "400"))).toBeInTheDocument();
  });

  it("keeps the completeness strip for the expert mode, off by default, and remembers the switch", async () => {
    reviewServer(true);
    page();
    await screen.findByTestId("next-action");
    const expert = await screen.findByRole("switch", { name: N.expert });
    expect(expert).toHaveAttribute("aria-checked", "false");
    expect(screen.queryByText(en.scenarioDetail.readiness.title)).not.toBeInTheDocument();
    fireEvent.click(expert);
    expect(expert).toHaveAttribute("aria-checked", "true");
    expect(await screen.findByText(en.scenarioDetail.readiness.title)).toBeInTheDocument();
    expect(localStorage.getItem("literev.expert")).toBe("on");
  });
});

describe("the decisions on the records", () => {
  const ARTICLE = {
    id: 51, title: "Mpox in sexual networks", abstract: "A cohort.", year: 2023, source: "pubmed", url: null,
    authors: "Doe J", doi: null, journal: null, keywords: null, language: null, study_design: null,
    sample_size: null, country: null, citation_count: null, open_access: null, has_fulltext: false,
    similarity_score: 0.61, rerank_score: null, screening_status: "pending",
  } as unknown as CorpusArticle;
  const row = (mode: "all" | "records" | "screening") => render(
    <LanguageProvider>
      <ScreeningModeContext.Provider value={{ mode }}>
        <ArticleRow article={ARTICLE} scenarioId={SID} threshold={0.45} isExpanded onToggle={() => {}} />
      </ScreeningModeContext.Provider>
    </LanguageProvider>);

  it("are taken in step 3 and in the classic tab, never in step 2", async () => {
    stubServer(["review_steps"]);
    const label = en.scenarioDetail.articleRow.exclusionReasonLabel;
    const first = row("records");
    // The key's role is asked first: wait for it before saying the decision is absent.
    await waitFor(() => expect(screen.getByText(ARTICLE.title)).toBeInTheDocument());
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByLabelText(label)).not.toBeInTheDocument();
    first.unmount();
    const second = row("screening");
    expect(await screen.findByLabelText(label)).toBeInTheDocument();
    second.unmount();
    row("all");
    expect(await screen.findByLabelText(label)).toBeInTheDocument();
  });
});

describe("the steps", () => {
  it("are seven, and every tab of the classic page leads to one of them or to a tool", () => {
    expect(STEPS.map((s) => s.key)).toEqual(
      ["search", "records", "screening", "extraction", "analysis", "synthesis", "updates"]);
    for (const tab of ["review", "evidence", "reports", "assistant", "viz", "variables", "queries", "enrichment", "alerts"]) {
      expect(placeOfSection(tab), tab).not.toBeNull();
    }
    expect(placeOfSection("nothing")).toBeNull();
    expect(toolsFor([]).map((x) => x.key)).toEqual(["ask", "map", "reports"]);
    expect(toolsFor(["model_spec"]).map((x) => x.key)).toEqual(["ask", "map", "reports", "forecast"]);
    expect(toolsFor(null).map((x) => x.key)).toContain("forecast");
  });
});

describe("the admin panel", () => {
  it("issues a new key for a user, to copy, since the old one cannot be shown again", async () => {
    setAdminKey("k".repeat(40));
    const user = { id: "usk-3", name: "Noa", email: null, key_prefix: "lrk_old000", read_only: false, previews: [],
      created_at: null, last_used_at: null, revoked_at: null, scenarios: 1 };
    const fresh = "lrk_new" + "x".repeat(40);
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/admin/users")) return answer({ users: [user], known_previews: [] });
      if (url.endsWith("/admin/scenario-owners")) return answer({ scenarios: [] });
      if (url.endsWith("/admin/users/usk-3/new-key") && init?.method === "POST") {
        return answer({ user: { ...user, key_prefix: fresh.slice(0, 10) }, key: fresh });
      }
      return answer({ detail: "not here" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<LanguageProvider><AdminUsers /></LanguageProvider>);
    fireEvent.click(await screen.findByRole("button", { name: en.admin.users.newKey }));
    const shown = await screen.findByTestId("issued-key");
    expect(shown).toHaveTextContent(fresh);
    expect(shown).toHaveTextContent(en.admin.users.newKeyOnce.replace("{name}", "Noa"));
    expect(within(shown).getByRole("button", { name: en.admin.users.copy })).toBeInTheDocument();
  });

  it("switches the preview on for one key", async () => {
    setAdminKey("k".repeat(40));
    // The switch is offered to the read-only key alone: a writing user key has the steps anyway.
    const user = { id: "usk-1", name: "Uma", email: null, key_prefix: "lrk_abcdef", read_only: true, previews: [],
      created_at: null, last_used_at: null, revoked_at: null, scenarios: 2 };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/admin/users")) return answer({ users: [user], known_previews: ["review_steps"] });
      if (url.endsWith("/admin/scenario-owners")) return answer({ scenarios: [] });
      if (url.endsWith("/admin/users/usk-1/previews") && init?.method === "PUT") {
        return answer({ user: { ...user, previews: JSON.parse(String(init.body)).previews } });
      }
      return answer({ detail: "not here" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<LanguageProvider><AdminUsers /></LanguageProvider>);
    const box = await screen.findByRole("checkbox", { name: en.admin.users.previewSteps });
    expect(box).not.toBeChecked();
    fireEvent.click(box);
    await waitFor(() => expect(screen.getByRole("checkbox", { name: en.admin.users.previewSteps })).toBeChecked());
    const put = fetchMock.mock.calls.find(([, i]) => (i as RequestInit | undefined)?.method === "PUT");
    expect(JSON.parse(String((put?.[1] as RequestInit).body))).toEqual({ previews: ["review_steps"] });
  });

  it("gives a writing key the One Health template, and switches one review's profile", async () => {
    setAdminKey("k".repeat(40));
    const user = { id: "usk-2", name: "Ida", email: null, key_prefix: "lrk_ghijkl", read_only: false, previews: [],
      created_at: null, last_used_at: null, revoked_at: null, scenarios: 1 };
    const review = { id: "usr-1", name: "Ida's review", owner_user_id: "usk-2", extraction_profile: "generic" };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/admin/users")) {
        return answer({ users: [user], known_previews: ["review_steps", "forecast", "one_health"] });
      }
      if (url.endsWith("/admin/scenario-owners")) return answer({ scenarios: [review] });
      if (url.endsWith("/admin/users/usk-2/previews") && init?.method === "PUT") {
        return answer({ user: { ...user, previews: JSON.parse(String(init.body)).previews } });
      }
      if (url.endsWith("/admin/scenario-profiles/usr-1") && init?.method === "PUT") {
        return answer({ scenario_id: "usr-1", extraction_profile: JSON.parse(String(init.body)).profile });
      }
      return answer({ detail: "not here" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<LanguageProvider><AdminUsers /></LanguageProvider>);
    const box = await screen.findByRole("checkbox", { name: en.admin.users.oneHealth });
    // A writing key has the seven steps anyway: no switch for them.
    expect(screen.queryByRole("checkbox", { name: en.admin.users.previewSteps })).not.toBeInTheDocument();
    fireEvent.click(box);
    await waitFor(() => expect(screen.getByRole("checkbox", { name: en.admin.users.oneHealth })).toBeChecked());
    const profile = screen.getByRole("combobox", { name: en.admin.users.profileOf.replace("{name}", review.name) });
    expect(profile).toHaveValue("generic");
    fireEvent.change(profile, { target: { value: "one_health" } });
    await waitFor(() => expect(profile).toHaveValue("one_health"));
    const sent = fetchMock.mock.calls.filter(([, i]) => (i as RequestInit | undefined)?.method === "PUT")
      .map(([u, i]) => [String(u).replace(/^.*\/admin/, "/admin"), JSON.parse(String((i as RequestInit).body))]);
    expect(sent).toEqual([
      ["/admin/users/usk-2/previews", { previews: ["one_health"] }],
      ["/admin/scenario-profiles/usr-1", { profile: "one_health" }],
    ]);
  });
});

describe("steps 4 to 6: the extraction, the analysis over it, the brief written last", () => {
  const openStep = async (name: string) => {
    const rail = await screen.findByRole("navigation", { name: T.railLabel });
    fireEvent.click(within(rail).getByRole("button", { name: new RegExp(`^${name}`) }));
  };
  const called = (fetchMock: ReturnType<typeof stubServer>, part: string) =>
    fetchMock.mock.calls.some(([u]) => String(u).includes(part));

  it("opens the extraction on the reading cards, and says what a card and an observation are", async () => {
    stubServer(["review_steps"]);
    page();
    await openStep(T.extraction);
    expect(await screen.findByTestId("extraction-intro")).toHaveTextContent(T.extractionIntro);
    const tabs = screen.getByRole("tablist", { name: T.extraction });
    expect(within(tabs).getAllByRole("tab").map((tab) => tab.textContent)).toEqual(
      [T.readingCards, T.codebookObservations, T.riskOfBias, en.scenarioDetail.evidenceTab.subRegister,
       T.automaticExtraction]);
    expect(within(tabs).getByRole("tab", { name: T.readingCards })).toHaveAttribute("aria-selected", "true");
  });

  it("pools a One Health review's observations in the analysis, its parameters one tab away", async () => {
    const fetchMock = stubServer(["review_steps"]);
    page();
    await openStep(T.analysis);
    const step = await screen.findByTestId("analysis-step");
    expect(step).toHaveTextContent(T.analysisIntro);
    await waitFor(() => expect(called(fetchMock, "/extraction/pooled?")).toBe(true));
    fireEvent.click(within(step).getByRole("tab", { name: T.epiParameters }));
    await waitFor(() => expect(called(fetchMock, "/epidemic-parameters/candidates")).toBe(true));
  });

  const GENERIC = (url: string) => (url.includes("/detail") ? answer({
    id: SID, title: "Emicizumab review", kind: "review", description: "", cluster: "user", query: "emicizumab",
    capabilities: [], recommended_actions: [], boolean_queries: [], nl_queries: [],
    evidence_extraction_prompt: "", keywords: [], extraction_profile: "generic",
    corpus_stats: { total: 3, with_fulltext: 0, years_covered: 1, journals_count: 0 },
  }) : null);
  const COLUMN = { sheet: "S1", sheet_name: "Studies", one_row: true, quote_not_found: 0, numbers: null, categories: null };

  it("gives a review of another question its own grid, and its parameters below", async () => {
    const fetchMock = stubServer(["review_steps"], [], (url) => GENERIC(url) ?? (
      url.includes("/extraction-template/summary/values") ? answer({ total: 1, values: [{ id: 7, ref: "LR7", title: "A trial",
        year: 2021, value: "85", quote: "85 participants were enrolled", quote_found: true, where: null }] })
      : url.includes("/extraction-template/summary") ? answer({ template: { id: 1, name: "Grid" }, relevant: 17, read: 15, stale: 0,
        columns: [
          { ...COLUMN, col: "C", label: "Participants", papers: 15, values: 15,
            numbers: { papers: 10, median: 62.5, min: 1, max: 389, unit: null } },
          { ...COLUMN, col: "D", label: "Half-life", papers: 6, values: 6, quote_not_found: 1,
            numbers: { papers: 4, median: 28, min: 26, max: 30, unit: "day" } },
          { ...COLUMN, col: "E", label: "Bleeding rate", papers: 10, values: 10 },
        ] }) : null));
    page();
    await openStep(T.analysis);
    const step = await screen.findByTestId("analysis-step");
    expect(within(step).queryByRole("tablist")).not.toBeInTheDocument();
    const participants = await within(step).findByTestId("grid-column-S1-C");
    expect(participants).toHaveTextContent("Median 62.5, from 1 to 389 (10 articles of 15 give a single number)");
    expect(within(step).getByTestId("grid-column-S1-D")).toHaveTextContent("Median 28 days, from 26 to 30 days");
    expect(within(step).getByTestId("grid-column-S1-D")).toHaveTextContent("1 values of 6: quote not found");
    expect(within(step).getByTestId("grid-column-S1-E")).toHaveTextContent(en.scenarioDetail.gridSummary.sideBySide);
    expect(step).toHaveTextContent(en.scenarioDetail.gridSummary.notPooled);
    fireEvent.click(within(participants).getByRole("button"));
    expect(await within(participants).findByText(/85 participants were enrolled/)).toBeInTheDocument();
    await waitFor(() => expect(called(fetchMock, "/epidemic-parameters/candidates")).toBe(true));
    expect(called(fetchMock, "/extraction/pooled?")).toBe(false);
  });

  it("sends a review without a grid to the step where one is added", async () => {
    stubServer(["review_steps"], [], (url) => GENERIC(url) ?? (url.includes("/extraction-template/summary")
      ? answer({ template: null, relevant: 0, read: 0, stale: 0, columns: [] }) : null));
    page();
    await openStep(T.analysis);
    fireEvent.click(await screen.findByRole("button", { name: en.scenarioDetail.gridSummary.goExtraction }));
    await waitFor(() => expect(screen.queryByTestId("analysis-step")).not.toBeInTheDocument());
  });
});
