import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../../i18n/LanguageProvider";
import { en } from "../../i18n/locales/en";
import { fr } from "../../i18n/locales/fr";
import { forgetKeyAccess, primeKeyAccess } from "../../lib/access";
import type { Run, ServiceForecast } from "../../lib/forecasts";
import { answerSummary, formatCount, worstLevel } from "../../lib/forecasts";
import { axisTicks, chartScales, fanOf, pastForecastPaths, runErrors, seasonBeforeShown } from "../../lib/forecastView";
import { KNOWN_PREVIEWS, PREVIEW_FORECAST } from "../../lib/preview";
import { DecisionsScreen } from "./DecisionsScreen";
import { invitationTokenFromHash } from "../../lib/api";
import { EvidenceScreen } from "./EvidenceScreen";
import { ForecastChart } from "./ForecastChart";
import { SharingScreen } from "./SharingScreen";
import { TodayScreen } from "./TodayScreen";

// The forecast workspace (forecast phase F2): Today reads a stored run and nothing else, the
// chart draws its fan against the thresholds, the Season screen scores each past forecast on
// what was observed since, and the decision log ties an entry to the run it answered.

const FLU: ServiceForecast = {
  label: "Lab-confirmed influenza cases, canton of Geneva",
  unit: "cases per week",
  state: "done",
  step_days: 7,
  last_observed: { date: "2026-11-02", value: 4 },
  dates: ["2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"],
  quantiles: {
    "0.1": [3, 3, 4, 5], "0.25": [6, 7, 8, 9], "0.5": [10, 12, 16, 17], "0.75": [12, 20, 31, 40], "0.9": [14, 29, 54, 95],
  },
  observed: [{ date: "2026-10-19", value: 2 }, { date: "2026-10-26", value: 7 }, { date: "2026-11-02", value: 4 }],
  thresholds: { strained: 91, critical: 230, source: "history", seasons: [2021, 2025] },
  level_now: "normal",
  level_expected: "normal",
  level_high_end: "strained",
  strained_from: "2026-11-30",
  phase: { phase: 2, name: "rise" },
  model: { candidate: "boosted_quantiles_target_only", asked: "auto", backtest_id: 3, trained_rows: 2804,
    trained_from: "2012-12-31", trained_to: "2026-11-02", n_steps: 4, horizon_days: 14, target_lag_days: 8, features: [] },
  lineage: {
    target: { feed: "flu_cases", column: "flu_cases", version_id: 41, last_date: "2026-11-02", lag_days: 8 },
    predictors: [{ feed: "wastewater", column: "flu_a_load", version_id: 42, last_date: "2026-11-02", lag_days: 14 },
      { feed: "weather", column: "temp_mean", missing: true }],
  },
};

const RUN: Run = {
  forecast_id: "fc-1",
  run_id: 7,
  run_day: "2026-11-16",
  made_at: "2026-11-16T04:40:00Z",
  triggered_by: "worker",
  state: "done",
  level: "normal",
  inputs: {},
  changes: [{ kind: "new_data", feed: "flu_cases", last_date: "2026-11-02" },
    { kind: "level_changed", service: "flu_cases", level: "level_high_end", from: "normal", to: "strained" }],
  services: {
    flu_cases: FLU,
    calls_144: { label: "Calls to 144", unit: "calls per day", state: "awaiting_data",
      note: "Awaits the data agreement with the services: aggregated daily counts only." },
  },
};

function wrap(ui: React.ReactNode) {
  localStorage.setItem("literev-lang", "en");
  return render(<LanguageProvider>{ui}</LanguageProvider>);
}

function keys(o: unknown, prefix = ""): string[] {
  return Object.entries(o as Record<string, unknown>).flatMap(([k, v]) =>
    typeof v === "object" && v !== null ? keys(v, `${prefix}${k}.`) : [`${prefix}${k}`]);
}

beforeEach(() => { forgetKeyAccess(); localStorage.clear(); });
afterEach(() => { vi.unstubAllGlobals(); });

describe("the pieces", () => {
  it("is a preview a key can be given, in both languages", () => {
    expect(KNOWN_PREVIEWS).toContain(PREVIEW_FORECAST);
    expect(keys(en.forecast).sort()).toEqual(keys(fr.forecast).sort());
  });

  it("draws the fan from the stored quantiles, and reads numbers without false precision", () => {
    const fan = fanOf(FLU);
    expect(fan).toHaveLength(4);
    expect(fan[3]).toEqual({ date: "2026-11-30", q10: 5, q25: 9, q50: 17, q75: 40, q90: 95 });
    expect(formatCount(1234.4)).toBe("1,234");
    expect(formatCount(12.6)).toBe("13");
    expect(formatCount(4.04)).toBe("4.0");
    expect(formatCount(null)).toBe("-");
    expect(worstLevel(["normal", null, "critical", "strained"])).toBe("critical");
    const s = chartScales(["2026-11-02", "2026-11-30"], [10, 95]);
    expect(s.x("2026-11-02")).toBeLessThan(s.x("2026-11-30"));
    expect(s.y(0)).toBeGreaterThan(s.y(95));
  });

  it("scores each past forecast on the weeks observed since", () => {
    const errors = runErrors({
      observed: [{ date: "2026-11-09", value: 12 }, { date: "2026-11-16", value: null }],
      runs: [
        { run_day: "2026-11-03", dates: ["2026-11-09", "2026-11-16"], q10: null, q50: [10, 20], q90: null,
          level_now: null, level_high_end: null, phase: null, model: null },
        { run_day: "2026-11-10", dates: ["2026-11-16"], q10: null, q50: [15], q90: null,
          level_now: null, level_high_end: null, phase: null, model: null },
      ],
    });
    expect(errors).toEqual([2, null]);
  });

  it("draws one earlier forecast per week of data, each leaving the observed curve where it was made", () => {
    const run = (run_day: string, dates: string[], q50: number[]) => ({ run_day, dates, q10: null, q50, q90: null,
      level_now: null, level_high_end: null, phase: null, model: null });
    const paths = pastForecastPaths({
      step_days: 7,
      observed: [{ date: "2026-11-16", value: 41 }, { date: "2026-11-23", value: 31 }, { date: "2026-11-30", value: 28 }],
      runs: [
        run("2026-12-03", ["2026-11-30", "2026-12-07"], [47, 55]),
        run("2026-12-04", ["2026-11-30", "2026-12-07"], [46, 56]),
        run("2026-12-10", ["2026-12-07", "2026-12-14"], [56, 56]),
        run("2026-12-11", ["2026-12-07", "2026-12-14"], [55, 55]),
      ],
    });
    // The first run of the week of 30 November, from the value of 23 November; the current
    // week's runs are the fan itself and are left out.
    expect(paths).toEqual([[{ date: "2026-11-23", value: 31 }, { date: "2026-11-30", value: 47 },
      { date: "2026-12-07", value: 55 }]]);
  });

  it("draws the season before only six weeks past what it shows of this season", () => {
    const shown = seasonBeforeShown({
      observed: [{ date: "2026-11-30", value: 28 }],
      runs: [{ run_day: "2026-12-14", dates: ["2026-12-07", "2026-12-28"], q10: null, q50: [1, 2], q90: null,
        level_now: null, level_high_end: null, phase: null, model: null }],
      previous_season: [{ date: "2026-12-28", value: 1 }, { date: "2027-02-08", value: 2 }, { date: "2027-02-15", value: 3 }],
    });
    expect(shown.map((p) => p.date)).toEqual(["2026-12-28", "2027-02-08"]);
  });

  it("names the months of the time axis, through its real end", () => {
    const day = (iso: string) => Math.round(Date.parse(`${iso}T00:00:00Z`) / 86_400_000);
    const ticks = axisTicks(day("2026-07-06"), day("2027-06-28"), "en");
    expect(ticks[0]).toEqual({ date: "2026-08-01", text: "Aug 2026" });
    expect(ticks.map((t) => t.date)).toContain("2027-01-01");
    expect(ticks[ticks.length - 1].date).toBe("2027-06-01");
    // Under a month inside, the two ends as dates.
    expect(axisTicks(day("2026-12-02"), day("2026-12-20"), "en").map((t) => t.text)).toEqual(["2026-12-02", "2026-12-20"]);
  });

  it("draws the thresholds and a band, in the interface's words", () => {
    const { container } = wrap(
      <ForecastChart observed={FLU.observed ?? []} fan={fanOf(FLU)} thresholds={FLU.thresholds} label="chart"
        words={{ strained: "strained", critical: "critical", capacity: "capacity" }} />,
    );
    expect(screen.getByRole("img", { name: "chart" })).toBeTruthy();
    expect(container.querySelectorAll("path").length).toBeGreaterThanOrEqual(4);
    expect(screen.getByText("strained")).toBeTruthy();
    expect(screen.getByText("critical")).toBeTruthy();
  });
});

describe("Today", () => {
  it("says the levels, what moved, the services that wait, and why each number", () => {
    wrap(<TodayScreen run={RUN} />);
    expect(screen.getByText(/Run of 2026-11-16/)).toBeTruthy();
    expect(screen.getByText("New data in flu_cases, up to 2026-11-02.")).toBeTruthy();
    expect(screen.getByText(/the high end went from normal to strained/)).toBeTruthy();
    expect(screen.getByText(/The high end reaches the strained level from 2026-11-30/)).toBeTruthy();
    expect(screen.getByText(/phase 2: rise/)).toBeTruthy();
    expect(screen.getByText("Awaits its data: the agreement with the services.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Why this number/ }));
    expect(screen.getByText(/version 41, last value 2026-11-02/)).toBeTruthy();
    expect(screen.getByText(/Predictor weather · temp_mean: no data, left out/)).toBeTruthy();
    expect(screen.getByText(/Chosen as the best of the scores on past seasons no. 3/)).toBeTruthy();
    expect(screen.getByText(/Thresholds from history/)).toBeTruthy();
  });

  it("says there is no run yet", () => {
    wrap(<TodayScreen run={null} />);
    expect(screen.getByText(/No run yet/)).toBeTruthy();
  });
});

describe("Decisions", () => {
  it("records an entry about the run shown, and lists the log", async () => {
    primeKeyAccess("master");
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const log = [{ id: 1, run_id: 7, run_day: "2026-11-16", service: "flu_cases", level_now: "normal",
      level_high_end: "strained", action: "staff", note: "Two nurses added.", by: "master", created_at: "2026-11-16T08:00:00Z" }];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      const body = String(url).endsWith("/decisions") && init?.method === "POST"
        ? { decision_id: 2, run_day: "2026-11-16" }
        : { actions: [], decisions: log };
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    wrap(<DecisionsScreen forecastId="fc-1" run={RUN} canWrite />);
    await waitFor(() => expect(screen.getByText("Two nurses added.")).toBeTruthy());
    expect(screen.getByText(/the administrator/)).toBeTruthy();
    fireEvent.change(screen.getByRole("combobox", { name: "What was done" }), { target: { value: "beds" } });
    fireEvent.change(screen.getByRole("textbox", { name: "Note" }), { target: { value: "Ten beds opened." } });
    fireEvent.click(screen.getByRole("button", { name: "Record" }));
    await waitFor(() => expect(calls.some((c) => c.init?.method === "POST")).toBe(true));
    const post = calls.find((c) => c.init?.method === "POST");
    expect(JSON.parse(String(post?.init?.body))).toEqual(
      { service: "flu_cases", action: "beds", note: "Ten beds opened.", run_day: "2026-11-16" });
  });
});

describe("Evidence L1 to L6", () => {
  const answer = (version: number, names: string[]) => ({
    version, state: version === 1 ? "in_use" : "proposed", scenario_id: "usr-1", made_at: "2026-11-16T05:40:00Z",
    made_by: "master", decided_at: null, decided_by: null,
    answer: { question: "L1", scenario_id: "usr-1", scenario_name: "Predictors review", part: "predictors",
      body: names.map((n) => ({ name: n, machine_name: n })), cited_papers: [11, 12], relevant_papers: 42,
      last_paper_at: "2026-11-15T10:00:00Z", design_generated_at: null, design_validated: false, empty: false },
  });
  const QS = ["L1", "L2", "L3", "L4", "L5", "L6"].map((q) => ({
    question: q, title: q, part: q === "L1" ? "predictors" : "papers",
    scenario: q === "L1" ? { id: "usr-1", name: "Predictors review" } : null,
    in_use: q === "L1" ? answer(1, ["Influenza A in wastewater"]) : null,
    proposal: q === "L1" ? answer(2, ["Influenza A in wastewater", "Temperature"]) : null,
    versions: q === "L1" ? 2 : 0,
  }));

  it("says what each answer holds", () => {
    expect(answerSummary(answer(2, ["A", "B"]).answer as never)).toEqual(["A", "B"]);
    expect(answerSummary({ part: "parameters", body: { params: { R0: { value: 1.3 } } } } as never)).toEqual(["R0 = 1.3"]);
  });

  it("shows the answer in use and the proposal, and accepts it on request", async () => {
    primeKeyAccess("master");
    const posts: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") posts.push(String(url));
      const body = String(url).includes("/user-scenarios") ? [] : { questions: QS };
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    wrap(<EvidenceScreen forecastId="fc-1" canWrite />);
    await waitFor(() => expect(screen.getByText(/Version 1 of Nov 16, 2026, from Predictors review/)).toBeTruthy());
    expect(screen.getByText("A changed answer is proposed:")).toBeTruthy();
    expect(screen.getByText("Influenza A in wastewater · Temperature")).toBeTruthy();
    expect(screen.getAllByText(/42 relevant papers, 2 cited by this answer/).length).toBe(2);
    expect(screen.getAllByText("Not answered yet: choose the review that answers it.").length).toBe(5);
    fireEvent.click(screen.getByRole("button", { name: "Use it" }));
    await waitFor(() => expect(posts.some((u) => u.endsWith("/forecasts/fc-1/questions/L1/proposal"))).toBe(true));
  });
});

describe("Sharing", () => {
  const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  const SUBS = { forecast_id: "fc-1", mine: [], others: [], others_count: 2,
    delivery: { smtp_configured: false, unsubscribe_link: true } };

  it("reads a forecast's invitation link as well as a review's", () => {
    expect(invitationTokenFromHash("#invite=lrf_abc-DEF_1")).toBe("lrf_abc-DEF_1");
    expect(invitationTokenFromHash("#invite=lri_abc")).toBe("lri_abc");
    expect(invitationTokenFromHash("#invite=xyz")).toBeNull();
  });

  it("lets its owner invite a decider by a link shown once, and anyone ask for the emails", async () => {
    primeKeyAccess("master");
    const sent: Array<{ url: string; method: string; body: unknown }> = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      const method = init?.method ?? "GET";
      if (method !== "GET") sent.push({ url: u, method, body: init?.body ? JSON.parse(String(init.body)) : null });
      if (u.endsWith("/members")) {
        return json({ forecast_id: "fc-1", my_role: "owner", owner: { id: null, name: null, master: true },
          members: [{ user_id: "usk-1", name: "Night nurse", role: "viewer", guest: true, revoked: false,
            added_at: null, added_by_name: null }], invitations: [], roles: ["decider", "viewer"] });
      }
      if (u.endsWith("/invitations")) {
        return json({ token: "lrf_tok", invitation: { id: 3, role: "decider", label: null, created_at: null,
          expires_at: "2026-12-04T00:00:00Z", created_by_name: "master", state: "open" } });
      }
      if (u.endsWith("/subscriptions") && method === "POST") {
        return json({ ...SUBS, mine: [{ id: 9, email: "duty@example.org", lang: "en", mine: true, by: null,
          created_at: null, last_sent_at: null }] });
      }
      return json(SUBS);
    }));
    wrap(<SharingScreen forecastId="fc-1" forecastName="Geneva" canWrite onLeft={() => undefined} />);
    await waitFor(() => expect(screen.getByText("Night nurse")).toBeTruthy());
    expect(screen.getByText("The administrator")).toBeTruthy();
    expect(screen.getByText(/This server sends no email yet/)).toBeTruthy();
    expect(screen.getByText("and 2 other addresses")).toBeTruthy();
    fireEvent.change(screen.getByRole("combobox", { name: "As" }), { target: { value: "decider" } });
    fireEvent.submit(screen.getByRole("combobox", { name: "As" }).closest("form") as HTMLFormElement);
    await waitFor(() => expect(screen.getByTestId("forecast-invitation-link")).toBeTruthy());
    expect((screen.getByTestId("forecast-invitation-link").querySelector("input") as HTMLInputElement).value)
      .toMatch(/#invite=lrf_tok$/);
    expect(sent.find((c) => c.url.endsWith("/invitations"))?.body).toEqual({ role: "decider" });
    fireEvent.change(screen.getByRole("textbox", { name: "Address" }), { target: { value: "duty@example.org" } });
    fireEvent.click(screen.getByRole("button", { name: "Send me these emails" }));
    await waitFor(() => expect(screen.getByText(/duty@example.org/)).toBeTruthy());
    expect(sent.find((c) => c.url.endsWith("/subscriptions"))?.body).toEqual({ email: "duty@example.org", lang: "en" });
  });

  it("shows a member who else shares it, and lets them leave", async () => {
    primeKeyAccess("user");
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (String(url).endsWith("/members")) {
        return json({ forecast_id: "fc-1", my_role: "viewer", owner: { id: "usk-o", name: "Olga", master: false },
          members: [], invitations: [], roles: ["decider", "viewer"] });
      }
      return json(SUBS);
    }));
    wrap(<SharingScreen forecastId="fc-1" forecastName="Geneva" canWrite onLeft={() => undefined} />);
    await waitFor(() => expect(screen.getByText("Olga")).toBeTruthy());
    expect(screen.queryByText("Invite someone")).toBeNull();
    expect(screen.getByRole("button", { name: /Leave this forecast/ })).toBeTruthy();
  });
});

