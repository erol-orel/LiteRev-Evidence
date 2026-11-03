import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { LanguageProvider } from "./i18n/LanguageProvider";
import { en } from "./i18n/locales/en";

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

type Route = (url: string, init?: RequestInit) => Response | Promise<Response> | undefined;

/** The API as the shell reads it, with `route` answering first when it has something to say. */
function stubApi(route: Route = () => undefined, scenarios = [SCENARIO], folders: unknown[] = []) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const own = await route(url, init);
    if (own) return own;
    if (url.includes("/activity")) return answer({ running: [], count: 0, checked_at: "" });
    if (url.includes("/search/limits")) return answer({ per_source: 20000, ranked_per_source: 2000, budget_s: 2700 });
    if (url.includes("/corpus/year-bounds")) return answer({ year_min: 2000, year_max: 2026 });
    if (url.includes("/gesica/scenarios")) return answer([]);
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

const tab = (label: string) =>
  screen.getAllByRole("button", { name: label }).find((b) => b.id !== "search-btn")!;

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
    fireEvent.click(rebuild);
    // Busy until the server answers, not for the instant before the request left.
    await waitFor(() => expect(rebuild).toBeDisabled());
    await act(async () => { release(answer({ detail: "Budget LLM du jour épuisé" }, 409)); });
    expect(await screen.findByRole("alert")).toHaveTextContent("Budget LLM du jour épuisé");
    expect(rebuild).toBeEnabled();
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
    // The scenario's page is open (here on its error, the detail read answering 404).
    await screen.findByText(en.scenarioDetail.page.backToScenarios);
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
