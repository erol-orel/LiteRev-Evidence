// The daily jobs on screen (delivery 1): the Alerts tab shows the daily watch's last run, the
// next, the new papers and any error; the model tab shows ONE status card, dated by the stored
// computation, with its history and a "Run now" for a key that may write.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { clearApiKey, setApiKey } from "../lib/api";
import { forgetKeyAccess, keyMayWrite } from "../lib/access";
import { DailyWatchPanel } from "./scenario/AlertsSection";
import { ModelMonitorSection } from "./scenario/model/ModelMonitorSection";

const AL = en.scenarioDetail.alerts;
const D = en.scenarioDetail.model.dashboard;
const SID = "usr-watch";

function answer(body: unknown, status = 200) {
  return { ok: status < 400, status, json: async () => body } as unknown as Response;
}

afterEach(() => {
  clearApiKey();
  forgetKeyAccess();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const RUN = {
  id: 7, job: "living_review", scenario_id: SID, run_day: "2026-11-06", scheduled: true,
  triggered_by: "worker", state: "partial", started_at: "2026-11-05T23:00:02+00:00",
  finished_at: "2026-11-05T23:01:10+00:00", new_papers: 12, linked: 9,
  error: "esearch: HTTPError: 429", attempts: 1,
};

function watchStatus(over: Record<string, unknown> = {}) {
  return {
    scenario_id: SID, covered: true, reason: null, reason_text: null,
    schedule: { job: "living_review", at: "00:00", timezone: "Europe/Zurich", enabled: true, days: 7 },
    next_run_at: "2999-11-06T23:00:00+00:00", last_run: RUN,
    runs: [RUN, { ...RUN, id: 6, state: "done", error: null, new_papers: 3 }],
    alerts: { schedule: { job: "alert_digests", at: "07:10", timezone: "Europe/Zurich", enabled: true },
              last_run: null, next_run_at: null },
    ...over,
  };
}

describe("the daily watch in the Alerts tab", () => {
  it("shows the last run, what it found, its error and the next run", async () => {
    localStorage.setItem("literev-lang", "en");
    const fetchMock = vi.fn().mockResolvedValue(answer(watchStatus()));
    vi.stubGlobal("fetch", fetchMock);
    render(<LanguageProvider><DailyWatchPanel scenarioId={SID} /></LanguageProvider>);
    const last = await screen.findByTestId("daily-watch-last");
    expect(fetchMock.mock.calls[0][0]).toBe(`/api/user-scenarios/${SID}/living-review/status?lang=en`);
    expect(last.textContent).toContain(AL.watchStates.partial);
    expect(last.textContent).toContain(AL.watchBy.worker);
    expect(last.textContent).toContain("12 new papers");
    expect(last.textContent).toContain("9 linked to this scenario");
    expect(last.textContent).toContain("Error: esearch: HTTPError: 429");
    expect(screen.getByTestId("daily-watch-next").textContent).toContain("2999");
    expect(screen.getByTestId("daily-watch").textContent).toContain(
      AL.watchSchedule.replace("{time}", "00:00").replace("{days}", "7"));
    expect(screen.getByTestId("daily-watch").textContent).toContain(AL.watchDigestsNever);
    expect(screen.queryByTestId("daily-watch-not-covered")).toBeNull();
  });

  it("says why a scenario is left out, and that nothing has run", async () => {
    localStorage.setItem("literev-lang", "en");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(answer(watchStatus({
      covered: false, reason: "no_owner", reason_text: "subscribe an address to add it",
      next_run_at: null, last_run: null, runs: [],
      schedule: { job: "living_review", at: "00:00", timezone: "Europe/Zurich", enabled: false, days: 7 },
    }))));
    render(<LanguageProvider><DailyWatchPanel scenarioId={SID} /></LanguageProvider>);
    expect((await screen.findByTestId("daily-watch-not-covered")).textContent).toBe("subscribe an address to add it");
    expect(screen.getByTestId("daily-watch-last").textContent).toContain(AL.watchNever);
    expect(screen.getByTestId("daily-watch").textContent).toContain(AL.watchOff);
  });

  it("says when the status cannot be read", async () => {
    localStorage.setItem("literev-lang", "en");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(answer({ detail: "Scenario not found" }, 404)));
    render(<LanguageProvider><DailyWatchPanel scenarioId={SID} /></LanguageProvider>);
    await waitFor(() => expect(screen.getByTestId("daily-watch").textContent)
      .toContain(AL.watchUnreadable.split("{error}")[0]));
  });
});

const MODEL_RUN = {
  run_id: 3, status: "ready", family: "linear_regression", task_type: "regression", metric: "rmse",
  metrics: { rmse: 4.1 }, created_at: "2026-11-01T10:00:00+00:00", summary: {}, feature_importances: [],
  best_params: {},
};

function monitor(over: Record<string, unknown> = {}) {
  return {
    status: "ready", status_color: "orange", status_label: "Watch", value: 142.5, kind: "value",
    unit: "calls", bands: { orange: 130, red: 160 }, n_scored: 7, window: 7,
    model: { run_id: 3, family: "linear_regression", task_type: "regression", metric: "rmse", metrics: { rmse: 4.1 } },
    computed_at: "2026-11-06T05:00:04+00:00", generated_at: "2026-11-06T05:00:04+00:00", stored: true,
    monitor_run_id: 21, triggered_by: "worker",
    history: [
      { id: 19, computed_at: "2026-11-04T05:00:00+00:00", status: "ready", status_color: "green", value: 120, model_run_id: 3, triggered_by: "worker" },
      { id: 20, computed_at: "2026-11-05T05:00:00+00:00", status: "ready", status_color: "green", value: 128, model_run_id: 3, triggered_by: "worker" },
      { id: 21, computed_at: "2026-11-06T05:00:04+00:00", status: "ready", status_color: "orange", value: 142.5, model_run_id: 3, triggered_by: "worker" },
    ],
    next_run_at: "2026-11-07T05:00:00+00:00",
    ...over,
  };
}

function modelFetch(readOnly: boolean, posted: string[]) {
  return vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.includes("/access/me")) return answer({ kind: "user", read_only: readOnly, name: "R" });
    if (u.includes("/model/monitor/run")) {
      posted.push(`${init?.method} ${u}`);
      return answer(monitor({ triggered_by: "manual", computed_at: "2026-11-06T09:30:00+00:00", monitor_run_id: 22 }));
    }
    if (u.includes("/model/monitor")) return answer(monitor());
    if (u.includes("/model/run")) return answer(MODEL_RUN);
    if (u.includes("/model/train/status")) return answer({ status: "done" });
    if (u.includes("/model/spec/proposal")) return answer({ status: "none" });
    if (u.includes("/model/spec")) return answer({ outcome: { name: "Calls", unit: "calls" }, features: [] });
    return answer({});
  });
}

describe("the model's status card", () => {
  it("is one card, dated by the stored computation, with its history and Run now for a writer", async () => {
    localStorage.setItem("literev-lang", "en");
    setApiKey("lrk_writer");
    const posted: string[] = [];
    vi.stubGlobal("fetch", modelFetch(false, posted));
    const view = render(<LanguageProvider><ModelMonitorSection scenarioId={SID} /></LanguageProvider>);
    const computed = await screen.findByTestId("monitor-computed");
    expect(computed.textContent).toContain("2026");
    expect(computed.textContent).toContain(D.computedBy.worker);
    expect(view.container.textContent).not.toContain("Live Status");
    expect(screen.getAllByText("Watch")).toHaveLength(1);
    expect(screen.getByTestId("monitor-sparkline")).toBeTruthy();
    expect(view.container.textContent).toContain(D.history.replace("{n}", "3"));

    fireEvent.click(await screen.findByTestId("monitor-run-now"));
    await waitFor(() => expect(posted).toEqual([`POST /api/scenarios/${SID}/model/monitor/run?lang=en`]));
    await waitFor(() => expect(screen.getByTestId("monitor-computed").textContent).toContain(D.computedBy.manual));
  });

  it("offers no Run now to a read-only key", async () => {
    localStorage.setItem("literev-lang", "en");
    setApiKey("lrk_reader");
    const posted: string[] = [];
    const fetchMock = modelFetch(true, posted);
    vi.stubGlobal("fetch", fetchMock);
    render(<LanguageProvider><ModelMonitorSection scenarioId={SID} /></LanguageProvider>);
    await screen.findByTestId("monitor-computed");
    // The button is hidden until /access/me answers, for any key: its absence says nothing
    // before the role is known. Wait for that answer (the promise the card itself awaits),
    // and let the card render with it, then look.
    await act(async () => {
      expect(await keyMayWrite()).toBe(false);
    });
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/access/me"))).toBe(true);
    expect(screen.getByTestId("monitor-computed")).toBeTruthy();
    expect(screen.queryByTestId("monitor-run-now")).toBeNull();
    expect(posted).toEqual([]);
  });
});
