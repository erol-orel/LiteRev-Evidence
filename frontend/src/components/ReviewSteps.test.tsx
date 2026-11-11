import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { forgetKeyAccess, hasPreviewIn, loadKeyAccess, previewsOf } from "../lib/access";
import { forgetPreviewChoices, PREVIEW_REVIEW_STEPS } from "../lib/preview";
import { setAdminKey, clearAdminKey } from "../lib/adminMonitor";
import { ScenarioDetailPage } from "./ScenarioDetailPage";
import { AdminUsers } from "./AdminUsers";
import { placeOfSection, STEPS, toolsFor } from "./scenario/steps/places";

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

function stubServer(previews: string[] | undefined, capabilities: string[] = []) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/access/me")) {
      return answer({ role: "user", kind: "user", read_only: false, name: "Uma",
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
    stubServer([]);
    page();
    expect(await screen.findByRole("tablist", { name: en.a11y.scenarioSections })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("button", { name: T.previewOn })).not.toBeInTheDocument());
    expect(screen.queryByRole("navigation", { name: T.railLabel })).not.toBeInTheDocument();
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
      `4${T.extraction}${T.extractionHint}`, `5${T.synthesis}${T.synthesisHint}`,
      `6${T.parameters}${T.parametersHint}`, `7${T.updates}${T.updatesHint}`,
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
    stubServer(["review_steps"]);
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

describe("the steps", () => {
  it("are seven, and every tab of the classic page leads to one of them or to a tool", () => {
    expect(STEPS.map((s) => s.key)).toEqual(
      ["search", "records", "screening", "extraction", "synthesis", "parameters", "updates"]);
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
  it("switches the preview on for one key", async () => {
    setAdminKey("k".repeat(40));
    const user = { id: "usk-1", name: "Uma", email: null, key_prefix: "lrk_abcdef", read_only: false, previews: [],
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
});
