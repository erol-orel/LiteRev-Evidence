import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { LanguageProvider } from "./i18n/LanguageProvider";
import { en } from "./i18n/locales/en";
import { forgetKeyAccess, primeKeyAccess } from "./lib/access";
import { fetchActivity } from "./lib/api";
import { pollJob } from "./lib/poll";

// Every poll of the shell goes through `pollJob` (WP-23): the real one, watched.
vi.mock("./lib/poll", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./lib/poll")>();
  return { ...actual, pollJob: vi.fn(actual.pollJob) };
});

// The application shell (WP-21, WP-22): a delete asks first and names what goes, a write
// on a card answers on the card, the scenario list names the read that failed, two Enters
// start one search, and the URL says where one is, no more.

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

const SCENARIO = {
  id: "usr-flu-0001", name: "Avian flu in poultry workers", query: "avian flu AND poultry",
  mode: "boolean", article_count: 1234, result_count: 1234, pinned: true, filters: {},
  created_at: "2026-10-01T00:00:00Z", folder_id: null as string | null, kind: "review",
};

/** The search box, by its placeholder as the page shows it (runs of spaces read as one). */
const QUERY_PLACEHOLDER = en.search.queryPlaceholder.replace(/\s+/g, " ").trim();

type Route = (url: string, init?: RequestInit) => Response | undefined | Promise<Response | undefined>;

/** The API as the shell reads it, with `route` answering first when it has something to say. */
function stubApi(route: Route = () => undefined, scenarios = [SCENARIO], folders: unknown[] = []) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const own = await route(url, init);
    if (own) return own;
    if (url.includes("/activity")) return answer({ running: [], count: 0, checked_at: "" });
    if (url.includes("/search/limits")) return answer({ per_source: 20000, ranked_per_source: 2000, budget_s: 2700 });
    if (url.includes("/corpus/year-bounds")) return answer({ year_min: 2000, year_max: 2026 });
    if (url.includes("/user-scenario-folders")) return answer(folders);
    if (url.endsWith("/user-scenarios")) return answer(scenarios);
    return answer({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const calls = (fetchMock: ReturnType<typeof vi.fn>, method: string, part: string) =>
  fetchMock.mock.calls.filter((c) =>
    ((c[1] as RequestInit | undefined)?.method ?? "GET") === method && String(c[0]).includes(part));

function showApp() {
  return render(<LanguageProvider><App /></LanguageProvider>);
}

// The pages are tabs (WP-24): a screen reader hears which one is open.
const tab = (label: string) => screen.getByRole("tab", { name: label });

beforeEach(() => {
  localStorage.setItem("literev-lang", "en");
  localStorage.setItem("api_key", "a-key-for-the-tests");
  window.history.replaceState({}, "", "/");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  window.history.replaceState({}, "", "/");
});

describe("deleting a scenario asks first", () => {
  it("names the scenario and its articles, and deletes nothing when the answer is no", async () => {
    const fetchMock = stubApi();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    showApp();
    fireEvent.click(tab(en.nav.scenarios));
    await screen.findByText(SCENARIO.name);
    fireEvent.click(screen.getByTitle(en.scenarios.deleteTooltip));
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(confirm.mock.calls[0][0]).toBe(en.scenarios.deleteScenarioConfirm
      .replace("{name}", SCENARIO.name).replace("{n}", (1234).toLocaleString()));
    expect(calls(fetchMock, "DELETE", "/user-scenarios/")).toHaveLength(0);
    expect(screen.getByText(SCENARIO.name)).toBeInTheDocument();
  });

  it("deletes on yes, and says on the card why a refused delete did not happen", async () => {
    let refuse = true;
    const fetchMock = stubApi((_url, init) => init?.method === "DELETE"
      ? (refuse ? answer({ detail: "Scénario verrouillé par un pipeline" }, 409) : answer({ deleted: true, id: SCENARIO.id }))
      : undefined);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    showApp();
    fireEvent.click(tab(en.nav.scenarios));
    await screen.findByText(SCENARIO.name);
    fireEvent.click(screen.getByTitle(en.scenarios.deleteTooltip));
    expect(await screen.findByRole("alert")).toHaveTextContent("Scénario verrouillé par un pipeline");
    expect(screen.getByText(SCENARIO.name)).toBeInTheDocument();
    refuse = false;
    fireEvent.click(screen.getByTitle(en.scenarios.deleteTooltip));
    await waitFor(() => expect(screen.queryByText(SCENARIO.name)).not.toBeInTheDocument());
    expect(calls(fetchMock, "DELETE", `/user-scenarios/${SCENARIO.id}`)).toHaveLength(2);
  });

  it("asks before deleting a folder, naming it and how many scenarios it holds", async () => {
    const folder = { id: "fld-1", name: "Zoonoses", color: "#6366f1", sort_order: 0 };
    const fetchMock = stubApi(undefined, [{ ...SCENARIO, folder_id: folder.id }], [folder]);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    showApp();
    fireEvent.click(tab(en.nav.scenarios));
    await screen.findByText(SCENARIO.name);
    // The folder's own button comes first, in its header, before its cards.
    fireEvent.click(screen.getAllByTitle(en.scenarios.deleteTooltip)[0]);
    expect(confirm.mock.calls[0][0]).toBe(en.scenarios.deleteFolderConfirm
      .replace("{name}", folder.name).replace("{n}", "1"));
    expect(calls(fetchMock, "DELETE", "/user-scenario-folders/")).toHaveLength(0);
  });
});

describe("the scenario list", () => {
  it("names the read that failed, with its route", async () => {
    stubApi((url) => (url.includes("/user-scenario-folders") ? answer({}, 404) : undefined));
    showApp();
    fireEvent.click(tab(en.nav.scenarios));
    expect(await screen.findByText(en.scenarios.loadFailedLine
      .replace("{what}", en.scenarios.loadWhatFolders).replace("{reason}", en.errors.notFound))).toBeInTheDocument();
    expect(screen.getByText("/api/user-scenario-folders")).toBeInTheDocument();
  });

  it("says on the card that a rebuild could not start, after the server answered", async () => {
    let release!: (r: Response) => void;
    const launch = new Promise<Response>((r) => { release = r; });
    stubApi((url, init) => (init?.method === "POST" && url.includes("/pipeline") ? launch : undefined));
    showApp();
    fireEvent.click(tab(en.nav.scenarios));
    await screen.findByText(SCENARIO.name);
    const rebuild = screen.getByTitle(en.scenarios.ingestArticlesTooltip);
    // It searches again and pays for every step: asked first, and nothing leaves on a "no".
    const ask = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    fireEvent.click(rebuild);
    expect(ask).toHaveBeenCalledWith(en.scenarios.ingestArticlesConfirm);
    expect(rebuild).toBeEnabled();
    fireEvent.click(rebuild);
    // Busy until the server answers, not for the instant before the request left.
    await waitFor(() => expect(rebuild).toBeDisabled());
    await act(async () => { release(answer({ detail: "Budget LLM du jour épuisé" }, 409)); });
    expect(await screen.findByRole("alert")).toHaveTextContent("Budget LLM du jour épuisé");
    expect(rebuild).toBeEnabled();
    ask.mockRestore();
  });
});

describe("a search starts once", () => {
  it("makes one scenario of two Enters while the first is still being created", async () => {
    const pending = new Promise<Response>(() => {});
    const fetchMock = stubApi((url, init) => {
      if (url.includes("/search-strategy")) return answer({ general: "avian flu AND poultry", pubmed: "avian flu AND poultry" });
      if (init?.method === "POST" && url.includes("/user-scenarios?")) return pending;
      return undefined;
    });
    showApp();
    const input = await screen.findByPlaceholderText(QUERY_PLACEHOLDER);
    fireEvent.change(input, { target: { value: "avian flu AND poultry" } });
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(calls(fetchMock, "POST", "/user-scenarios?")).toHaveLength(1));
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.keyDown(input, { key: "Enter" });
    await new Promise((r) => setTimeout(r, 50));
    expect(calls(fetchMock, "POST", "/user-scenarios?")).toHaveLength(1);
    expect(calls(fetchMock, "POST", "/search-strategy")).toHaveLength(1);
  });
});

describe("the URL says where one is", () => {
  it("drops the scenario when another tab is opened, so a reload opens that tab", async () => {
    stubApi();
    window.history.replaceState({}, "", `/?scenario=${SCENARIO.id}`);
    const first = showApp();
    // The scenario's page is open (here on its error, the detail read answering 404). The whole
    // shell renders first and the page is loaded lazily: the default second is short for it.
    await screen.findByText(en.scenarioDetail.page.backToScenarios, {}, { timeout: 5000 });
    expect(new URLSearchParams(window.location.search).get("scenario")).toBe(SCENARIO.id);
    fireEvent.click(tab(en.nav.search));
    await waitFor(() => expect(new URLSearchParams(window.location.search).get("scenario")).toBeNull());
    first.unmount();
    // The reload.
    showApp();
    expect(await screen.findByPlaceholderText(QUERY_PLACEHOLDER)).toBeInTheDocument();
    expect(screen.queryByText(en.scenarioDetail.page.backToScenarios)).not.toBeInTheDocument();
  });
});

describe("the shell polls by the rules of pollJob (WP-23)", () => {
  beforeEach(() => { vi.mocked(pollJob).mockClear(); });

  it("follows the activity of the header with pollJob, paused while the tab is hidden", async () => {
    const fetchMock = stubApi();
    showApp();
    await waitFor(() => expect(calls(fetchMock, "GET", "/activity").length).toBeGreaterThan(0));
    const activity = vi.mocked(pollJob).mock.calls.map((c) => c[0]).find((o) => o.read === fetchActivity);
    expect(activity).toBeDefined();
    expect(activity?.pauseWhileHidden).toBe(true);
    // Every 5 s while something runs, every 30 s otherwise, and after a failed read.
    expect(activity?.delayAfter?.({ running: [{ scenario_id: "usr-x" }] } as never)).toBe(5000);
    expect(activity?.delayAfter?.({ running: [] } as never)).toBe(30_000);
    expect(activity?.delayAfter?.(null)).toBe(30_000);
  });

  it("follows a pipeline already running when the list is read, with pollJob", async () => {
    const fetchMock = stubApi((url) => (url.includes("/pipeline/status")
      ? answer({ scenario_id: SCENARIO.id, overall_status: "running", current_step: "embed", steps: {} })
      : undefined), [{ ...SCENARIO, pipeline_status: "running" } as typeof SCENARIO]);
    showApp();
    fireEvent.click(tab(en.nav.scenarios));
    await screen.findByText(SCENARIO.name);
    const pipelineReads = () => calls(fetchMock, "GET", "/pipeline/status").length;
    let follow: Parameters<typeof pollJob>[0] | undefined;
    for (const [o] of vi.mocked(pollJob).mock.calls) {
      if (o.read === fetchActivity) continue;
      const n = pipelineReads();
      await o.read().catch(() => undefined);
      if (pipelineReads() > n) follow = o;
    }
    expect(follow).toBeDefined();
    expect(follow?.running({ overall_status: "running" } as never)).toBe(true);
    expect(follow?.running({ overall_status: "done" } as never)).toBe(false);
  });
});

describe("the poll of a pipeline stops when its scenario is gone", () => {
  beforeEach(() => { vi.mocked(pollJob).mockClear(); });

  /** The pollJob handle that reads this scenario's pipeline status. */
  async function pipelinePoll(fetchMock: ReturnType<typeof vi.fn>) {
    const reads = () => calls(fetchMock, "GET", "/pipeline/status").length;
    const all = vi.mocked(pollJob).mock;
    for (let i = 0; i < all.calls.length; i += 1) {
      const o = all.calls[i][0];
      if (o.read === fetchActivity) continue;
      const n = reads();
      await o.read().catch(() => undefined);
      if (reads() > n) return { options: o, handle: all.results[i].value as ReturnType<typeof pollJob> };
    }
    return undefined;
  }

  it("ends on a 404: a deleted scenario will not come back", async () => {
    const fetchMock = stubApi((url) => (url.includes("/pipeline/status") ? answer({ detail: "not found" }, 404) : undefined),
      [{ ...SCENARIO, pipeline_status: "running" } as typeof SCENARIO]);
    showApp();
    fireEvent.click(tab(en.nav.scenarios));
    await screen.findByText(SCENARIO.name);
    await waitFor(() => expect(vi.mocked(pollJob).mock.calls.length).toBeGreaterThan(1));
    const poll = await pipelinePoll(fetchMock);
    expect(poll).toBeDefined();
    await expect(poll!.handle.promise).resolves.toEqual({ kind: "cancelled" });
  });

  it("is cancelled when the scenario is deleted from its card", async () => {
    const fetchMock = stubApi((url, init) => {
      if (init?.method === "DELETE") return answer({ deleted: true, id: SCENARIO.id });
      if (url.includes("/pipeline/status")) {
        return answer({ scenario_id: SCENARIO.id, overall_status: "running", current_step: "embed", steps: {} });
      }
      return undefined;
    }, [{ ...SCENARIO, pipeline_status: "running" } as typeof SCENARIO]);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    showApp();
    fireEvent.click(tab(en.nav.scenarios));
    await screen.findByText(SCENARIO.name);
    await waitFor(() => expect(vi.mocked(pollJob).mock.calls.length).toBeGreaterThan(1));
    const poll = await pipelinePoll(fetchMock);
    expect(poll).toBeDefined();
    fireEvent.click(screen.getByTitle(en.scenarios.deleteTooltip));
    await waitFor(() => expect(screen.queryByText(SCENARIO.name)).not.toBeInTheDocument());
    await expect(poll!.handle.promise).resolves.toEqual({ kind: "cancelled" });
  });
});

describe("the scoring question of the search page (WP-23)", () => {
  const BASE = "(influenza OR \"avian flu\") AND (poultry OR backyard) AND (worker* OR farmer*) "
    + "AND (seroprevalence OR antibod* OR exposure) AND (\"risk factor\" OR occupational) "
    + "NOT (vaccine trial) AND (H5N1 OR H7N9 OR H9N2) AND (Asia OR Africa OR Europe) AND human*";
  /** A 300-character strategy. */
  const STRATEGY = `${BASE} AND (${BASE})`.slice(0, 299) + "x";

  it("is asked once for a 300-character strategy: when the field is left, not while it is typed", async () => {
    const fetchMock = stubApi((url) => {
      if (url.includes("/scoring-question")) return answer({ question: "Q?", chars: 2, strategy_chars: 300, input_kind: "boolean" });
      if (url.includes("/source-query-plan")) return answer({ body: [], parts: {}, reduced: [] });
      return undefined;
    });
    showApp();
    const input = await screen.findByPlaceholderText(QUERY_PLACEHOLDER);
    for (let i = 1; i <= STRATEGY.length; i++) fireEvent.change(input, { target: { value: STRATEGY.slice(0, i) } });
    // Past the plan's 700 ms: the plan is asked, the question is not.
    await waitFor(() => expect(calls(fetchMock, "POST", "/source-query-plan")).toHaveLength(1), { timeout: 2000 });
    expect(calls(fetchMock, "POST", "/scoring-question")).toHaveLength(0);
    fireEvent.blur(input);
    await waitFor(() => expect(calls(fetchMock, "POST", "/scoring-question")).toHaveLength(1));
    expect(await screen.findByText("Q?")).toBeInTheDocument();
    // Left again, unchanged: nothing more is asked.
    fireEvent.focus(input);
    fireEvent.blur(input);
    await new Promise((r) => setTimeout(r, 50));
    expect(calls(fetchMock, "POST", "/scoring-question")).toHaveLength(1);
  });
});

// The Terrain tab is the owner's choice (decision 5 of the audit, WP-25), made on the server
// with TERRAIN_TAB and read in /search/limits: shown under its banner, or not shown at all.
describe("the Terrain tab follows the server's switch", () => {
  const limits = (terrain_tab?: string) => (url: string) =>
    url.includes("/search/limits")
      ? answer({ per_source: 20000, ranked_per_source: 2000, budget_s: 2700, ...(terrain_tab ? { terrain_tab } : {}) })
      : undefined;

  it("shows the tab, and its banner, by default", async () => {
    stubApi(limits("banner"));
    showApp();
    fireEvent.click(await screen.findByRole("tab", { name: en.nav.terrain }));
    expect(await screen.findByTestId("terrain-banner")).toHaveTextContent(en.terrain.banner.title);
  });

  it("shows it with its banner when the server does not say (an older API)", async () => {
    stubApi(limits());
    showApp();
    expect(await screen.findByRole("tab", { name: en.nav.terrain })).toBeInTheDocument();
  });

  it("takes the tab out when the server hides it, and a link to it opens the search page", async () => {
    window.history.replaceState({}, "", "/?tab=terrain");
    const fetchMock = stubApi(limits("hidden"));
    showApp();
    expect(await screen.findByPlaceholderText(QUERY_PLACEHOLDER)).toBeInTheDocument();
    await waitFor(() => expect(calls(fetchMock, "GET", "/search/limits").length).toBeGreaterThan(0));
    expect(screen.queryByRole("tab", { name: en.nav.terrain })).not.toBeInTheDocument();
    expect(screen.queryByTestId("terrain-banner")).not.toBeInTheDocument();
    expect(calls(fetchMock, "GET", "/terrain/")).toHaveLength(0);
    expect(tab(en.nav.search)).toHaveAttribute("aria-selected", "true");
  });
});

// The application's rendering model (WP-26).
describe("a page that throws while rendering (A9-17)", () => {
  it("is replaced by a message and a retry, and the tab bar stays to leave it", async () => {
    // A malformed payload: the Library page reads `relevant.relevant` and finds nothing there.
    stubApi((url) => (/\/library\/overview$/.test(url) ? answer({}) : undefined));
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    primeKeyAccess("master");
    showApp();
    fireEvent.click(await screen.findByRole("tab", { name: en.nav.stats }));
    expect(await screen.findByText(
      `${en.errorBoundary.title} ${en.errorBoundary.ofSection} « ${en.nav.stats} ».`)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: en.errorBoundary.retry })).toBeInTheDocument();
    expect(consoleError).toHaveBeenCalled();
    // The tab bar is there, and leads out of the broken page.
    fireEvent.click(tab(en.nav.search));
    expect(await screen.findByPlaceholderText(QUERY_PLACEHOLDER)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: en.errorBoundary.retry })).not.toBeInTheDocument();
  });
});

describe("the scenario list read again (A9-20)", () => {
  it("stays on screen, with a mark beside its count, while it is read again", async () => {
    let gate: Promise<void> | null = null;
    let release!: () => void;
    stubApi(async (url) => {
      if (url.endsWith("/user-scenarios") && gate) await gate;
      return undefined;
    });
    showApp();
    fireEvent.click(tab(en.nav.scenarios));
    await screen.findByText(SCENARIO.name);
    const refreshing = () => screen.queryByRole("img", { name: en.scenarios.loading });
    expect(refreshing()).not.toBeInTheDocument();

    // Away and back, with the next read held: the list stays, the spinner does not replace it.
    gate = new Promise<void>((r) => { release = r; });
    fireEvent.click(tab(en.nav.search));
    fireEvent.click(tab(en.nav.scenarios));
    expect(await screen.findByRole("img", { name: en.scenarios.loading })).toBeInTheDocument();
    expect(screen.getByText(SCENARIO.name)).toBeInTheDocument();
    expect(screen.queryByText(en.scenarios.loading)).not.toBeInTheDocument();

    release();
    await waitFor(() => expect(refreshing()).not.toBeInTheDocument());
    expect(screen.getByText(SCENARIO.name)).toBeInTheDocument();
  });
});

// Lot B of the walk-through (9 December 2026): a user key comes for its reviews. It lands on
// « My reviews », where « New review » opens the creation in three screens, and the review it
// launches is created pinned, with its criteria, the question as the one the scores judge on.
describe("a user key lands on its reviews and creates one there", () => {
  const STRATEGY = {
    general: '("measles vaccine" OR MMR) AND hospitali*', pubmed: '"Measles Vaccine"[Mesh] AND hospitali*[tiab]',
    explanation: "", synonyms: [], input_kind: "natural",
  };
  const QUESTION = "Does measles vaccination reduce child hospitalisations?";

  afterEach(() => forgetKeyAccess());

  it("opens on « My reviews », and a link that names a tab keeps it", async () => {
    primeKeyAccess("user");
    stubApi(() => undefined, []);
    showApp();
    await waitFor(() => expect(tab(en.nav.myReviews)).toHaveAttribute("aria-selected", "true"));
    expect(screen.queryByRole("tab", { name: en.nav.scenarios })).not.toBeInTheDocument();
    expect(await screen.findByText(en.newReview.homeEmpty)).toBeInTheDocument();
  });

  // A link to the library, the one page a user key had besides its reviews and the search, used
  // to keep it there: the library is the owner's since 10 December 2026.
  it("is not shown the library, the owner's page, even by a link", async () => {
    window.history.replaceState({}, "", "/?tab=stats");
    primeKeyAccess("user");
    const fetchMock = stubApi(() => undefined, []);
    showApp();
    await waitFor(() => expect(tab(en.nav.myReviews)).toHaveAttribute("aria-selected", "true"));
    expect(screen.queryByRole("tab", { name: en.nav.stats })).not.toBeInTheDocument();
    expect(calls(fetchMock, "GET", "/corpus/fulltext-stats")).toHaveLength(0);
  });

  it("a master key keeps the search page, and no wizard of its own on an empty list", async () => {
    primeKeyAccess("master");
    stubApi(() => undefined, []);
    showApp();
    expect(await screen.findByPlaceholderText(QUERY_PLACEHOLDER)).toBeInTheDocument();
    expect(tab(en.nav.search)).toHaveAttribute("aria-selected", "true");
    expect(tab(en.nav.scenarios)).toBeInTheDocument();
    expect(tab(en.nav.stats)).toBeInTheDocument();
  });

  it("creates the review pinned, with its criteria and its question, and opens it", async () => {
    primeKeyAccess("user");
    const fetchMock = stubApi((url, init) => {
      if (url.includes("/search-strategy")) return answer(STRATEGY);
      if (url.includes("/search/estimate")) {
        return answer({ pubmed: 420, pubmed_error: null, per_source: 2000, budget_s: 600, relevant: { low: 200, high: 1400, complete: true }, read_per_minute: 14, auto_read_max: 1500 });
      }
      if (/\/user-scenarios\?/.test(url) && init?.method === "POST") {
        return answer({ ...SCENARIO, id: "usr-new-0001", name: QUESTION, query: QUESTION, article_count: 0 }, 201);
      }
      return undefined;
    }, []);
    showApp();
    fireEvent.click(await screen.findByRole("button", { name: en.newReview.button }));
    fireEvent.change(screen.getByLabelText(en.newReview.questionLabel), { target: { value: QUESTION } });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: en.newReview.propose })); });
    await screen.findByLabelText(en.newReview.strategyLabel);
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: en.newReview.next })); });
    fireEvent.change(screen.getByLabelText(en.newReview.yearFrom), { target: { value: "2010" } });
    fireEvent.click(screen.getByLabelText(en.newReview.designs.cohort));
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: en.newReview.next })); });
    await screen.findByText(en.newReview.volumePubmed.replace("{n}", "420"));
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: en.newReview.launch })); });

    const posts = calls(fetchMock, "POST", "/user-scenarios?");
    expect(posts).toHaveLength(1);
    const body = JSON.parse(String((posts[0][1] as RequestInit).body));
    expect(body).toMatchObject({
      query: QUESTION, mode: "boolean", pinned: true, kind: "review",
      search_strategy: STRATEGY, scoring_question: QUESTION, scoring_question_by: "reviewer",
      filters: { year_min: 2010 },
      eligibility: { year_min: 2010, year_max: null, languages: [], study_designs: ["cohort"] },
    });
    // The server starts the pipeline of a pinned review: the page follows it, starts none.
    expect(calls(fetchMock, "POST", "/pipeline")).toHaveLength(0);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
});
