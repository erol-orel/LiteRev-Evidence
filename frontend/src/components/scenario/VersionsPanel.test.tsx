// The frozen versions of a living review in step 7 (audit reporting_living-6): the owner freezes
// the review as it is, the list says when, by whom and what it held; a reviewer only reads it.
// And the daily watch says what it searches (PubMed nightly, the full search weekly), and its owner
// can put the review in it without an e-mail address (lot 8b).
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../../i18n/LanguageProvider";
import { en } from "../../i18n/locales/en";
import { clearApiKey } from "../../lib/api";
import { ScenarioRoleContext, forgetKeyAccess, primeKeyAccess } from "../../lib/access";
import { DailyWatchPanel, VersionsPanel } from "./AlertsSection";

const AL = en.scenarioDetail.alerts;
const SID = "usr-versions";

function answer(body: unknown, status = 200) {
  return { ok: status < 400, status, json: async () => body } as unknown as Response;
}

const V1 = {
  id: 3, scenario_id: SID, created_at: "2026-12-01T10:00:00", created_by: "u1",
  created_by_name: "Uma", label: "Published v1", threshold: 0.42, n_included: 12, n_relevant: 140,
  has_brief: true,
};

afterEach(() => {
  clearApiKey();
  forgetKeyAccess();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the versions of a living review", () => {
  it("lists what each frozen version held", async () => {
    localStorage.setItem("literev-lang", "en");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(answer({ scenario_id: SID, versions: [V1] })));
    render(<LanguageProvider><VersionsPanel scenarioId={SID} /></LanguageProvider>);
    const panel = await screen.findByTestId("review-versions");
    await waitFor(() => expect(panel.textContent).toContain("Published v1"));
    expect(panel.textContent).toContain("140 relevant · 12 included · threshold 0.42");
    expect(panel.textContent).toContain(AL.versionBrief);
    expect(panel.textContent).toContain("by Uma");
  });

  it("shows the update since a version as the server draws it, with its files", async () => {
    primeKeyAccess("user");
    localStorage.setItem("literev-lang", "en");
    const line = (text: string, n: number | null, level = 0) => ({ text, n, level, bold: level === 0 });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(answer({ scenario_id: SID, versions: [V1] }))
      .mockResolvedValueOnce(answer({ flow: { title: "The update", notes: ["A note."], stages: [
        { label: "Previous", main: [line("Studies before", 12)], side: [line("No longer included", 2), line("Excluded since", 2, 1)] },
        { label: "Total", main: [line("Total studies", 1310)], side: [] }] } }));
    vi.stubGlobal("fetch", fetchMock);
    render(<LanguageProvider><VersionsPanel scenarioId={SID} /></LanguageProvider>);
    fireEvent.click(await screen.findByRole("button", { name: AL.versionCompare }));
    const flow = await screen.findByTestId("prisma-update");
    expect(fetchMock.mock.calls[1][0]).toBe(`/api/user-scenarios/${SID}/versions/3/prisma-update?lang=en`);
    expect(flow.textContent).toContain("Studies before12");
    expect(flow.textContent).toContain("Excluded since2");
    expect(flow.textContent).toContain("1,310");
    expect(flow.textContent).toContain("A note.");
    fireEvent.click(screen.getByRole("button", { name: AL.versionCompareHide }));
    expect(screen.queryByTestId("prisma-update")).toBeNull();
  });

  it("says why a version cannot be compared", async () => {
    primeKeyAccess("user");
    localStorage.setItem("literev-lang", "en");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(answer({ scenario_id: SID, versions: [V1] }))
      .mockResolvedValueOnce(answer({ detail: "Freeze a new version." }, 409)));
    render(<LanguageProvider><VersionsPanel scenarioId={SID} /></LanguageProvider>);
    fireEvent.click(await screen.findByRole("button", { name: AL.versionCompare }));
    expect(await screen.findByText(/Freeze a new version/)).toBeInTheDocument();
  });

  it("lets the owner freeze one, and puts it first", async () => {
    localStorage.setItem("literev-lang", "en");
    primeKeyAccess("user");
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(answer({ scenario_id: SID, versions: [] }))
      .mockResolvedValueOnce(answer({ ...V1, id: 4, label: "Update 1" }));
    vi.stubGlobal("fetch", fetchMock);
    render(<LanguageProvider><VersionsPanel scenarioId={SID} /></LanguageProvider>);
    expect(await screen.findByText(AL.versionNone)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(AL.versionLabel), { target: { value: "Update 1" } });
    fireEvent.click(screen.getByRole("button", { name: AL.versionFreeze }));
    await waitFor(() => expect(screen.getByTestId("review-versions").textContent).toContain("Update 1"));
    const [url, init] = fetchMock.mock.calls[1];
    expect(url).toBe(`/api/user-scenarios/${SID}/versions`);
    expect((init as RequestInit).method).toBe("POST");
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ label: "Update 1" });
  });

  it("offers a reviewer no freeze", async () => {
    primeKeyAccess("user");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(answer({ scenario_id: SID, versions: [] })));
    render(<LanguageProvider><ScenarioRoleContext.Provider value="reviewer">
      <VersionsPanel scenarioId={SID} />
    </ScenarioRoleContext.Provider></LanguageProvider>);
    expect(await screen.findByText(AL.versionNone)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: AL.versionFreeze })).toBeNull();
  });
});

const STATUS = {
  scenario_id: SID, covered: true, reason: null, reason_text: null,
  schedule: { job: "living_review", at: "00:00", timezone: "Europe/Zurich", enabled: true, days: 7,
              full_search_day: "sun" as string | null },
  next_run_at: null, last_run: null, runs: [],
  alerts: { schedule: { job: "alert_digests", at: "07:10", timezone: "Europe/Zurich", enabled: true },
            last_run: null, next_run_at: null },
  living_watch: false, email_subscribed: false, last_full_search_at: null, full_search_due: false,
};

describe("the daily watch says what it searches", () => {
  it("names PubMed every night and the full search once a week (lot 8b)", async () => {
    localStorage.setItem("literev-lang", "en");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(answer({ ...STATUS, full_search_due: true })));
    render(<LanguageProvider><DailyWatchPanel scenarioId={SID} /></LanguageProvider>);
    expect((await screen.findByTestId("daily-watch-scope")).textContent)
      .toBe(AL.watchScope.replace("{day}", AL.weekdays.sun));
    expect(screen.getByTestId("daily-watch-full-due").textContent).toBe(AL.watchFullDue);
  });

  it("names PubMed as its only source when the weekly search is off", async () => {
    localStorage.setItem("literev-lang", "en");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(answer({
      ...STATUS, schedule: { ...STATUS.schedule, full_search_day: null } })));
    render(<LanguageProvider><DailyWatchPanel scenarioId={SID} /></LanguageProvider>);
    expect((await screen.findByTestId("daily-watch-scope")).textContent).toBe(AL.watchScopePubmedOnly);
  });
});

describe("the owner's switch", () => {
  it("puts the review in the watch without an e-mail address", async () => {
    localStorage.setItem("literev-lang", "en");
    primeKeyAccess("user");
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(answer({ ...STATUS, covered: false, reason: "no_owner", reason_text: "Not watched." }))
      .mockResolvedValueOnce(answer({ ...STATUS, living_watch: true }));
    vi.stubGlobal("fetch", fetchMock);
    render(<LanguageProvider><DailyWatchPanel scenarioId={SID} /></LanguageProvider>);
    const sw = await screen.findByRole("switch", { name: AL.watchSwitch });
    expect(sw).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("daily-watch-not-covered").textContent).toBe("Not watched.");
    fireEvent.click(sw);
    await waitFor(() => expect(screen.getByRole("switch", { name: AL.watchSwitch }))
      .toHaveAttribute("aria-checked", "true"));
    expect(screen.queryByTestId("daily-watch-not-covered")).toBeNull();
    const [url, init] = fetchMock.mock.calls[1];
    expect(url).toBe(`/api/user-scenarios/${SID}/living-watch?lang=en`);
    expect((init as RequestInit).method).toBe("PUT");
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ enabled: true });
  });

  it("says an address keeps the review watched when the switch is off", async () => {
    localStorage.setItem("literev-lang", "en");
    primeKeyAccess("user");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(answer({ ...STATUS, email_subscribed: true })));
    render(<LanguageProvider><DailyWatchPanel scenarioId={SID} /></LanguageProvider>);
    expect((await screen.findByTestId("living-watch-by-email")).textContent).toBe(AL.watchByEmail);
  });

  it("offers a reviewer no switch", async () => {
    primeKeyAccess("user");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(answer(STATUS)));
    render(<LanguageProvider><ScenarioRoleContext.Provider value="reviewer">
      <DailyWatchPanel scenarioId={SID} />
    </ScenarioRoleContext.Provider></LanguageProvider>);
    expect(await screen.findByTestId("daily-watch-scope")).toBeInTheDocument();
    expect(screen.queryByRole("switch")).toBeNull();
  });
});
