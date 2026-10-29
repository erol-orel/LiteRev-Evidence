import type { ReactNode } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SettingRow, LimitsSection } from "./AdminLimits";
import { AdminMonitor } from "./AdminMonitor";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { CONFIRM_BUTTON, clearAdminKey, setAdminKey, switchTone, type LimitSetting, type LimitsPayload } from "../lib/adminMonitor";

const L = en.admin.limits;

const BUDGET: LimitSetting = {
  name: "LLM_DAILY_COST_BUDGET_USD", kind: "usd", value: 10, source: "override", updated_at: null,
  fallback: { value: 10, source: "default" }, default: 10, min: 0, max: 500, choices: [], unit: "USD",
  applies: "immediate", effect: "",
};
const BRAKE: LimitSetting = {
  ...BUDGET, name: "OPENAI_PAUSED", kind: "bool", value: false, source: "default",
  fallback: { value: false, source: "default" }, default: false, min: null, max: null, unit: "",
};
const CTX = { cost_today_usd: 10.02, daily_cost_budget_usd: 10, budget_resets_at: "", ceiling_refusing: true, brake_on: false };

function withLang(node: ReactNode) {
  localStorage.setItem("literev-lang", "en");
  return render(<LanguageProvider>{node}</LanguageProvider>);
}

afterEach(() => {
  clearAdminKey();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.location.hash = "";
});

describe("a limit's row", () => {
  it("shows where the value comes from", () => {
    const { rerender } = withLang(
      <SettingRow setting={BUDGET} context={CTX} busy={false} error={null} onSave={vi.fn()} onReset={vi.fn()} />);
    expect(screen.getByTestId("source-badge")).toHaveTextContent(L.sourceOverride);
    rerender(<LanguageProvider><SettingRow setting={{ ...BUDGET, source: "env" }} context={CTX} busy={false} error={null}
      onSave={vi.fn()} onReset={vi.fn()} /></LanguageProvider>);
    expect(screen.getByTestId("source-badge")).toHaveTextContent(L.sourceEnv);
    rerender(<LanguageProvider><SettingRow setting={{ ...BUDGET, source: "default" }} context={CTX} busy={false} error={null}
      onSave={vi.fn()} onReset={vi.fn()} /></LanguageProvider>);
    expect(screen.getByTestId("source-badge")).toHaveTextContent(L.sourceDefault);
  });

  it("saves nothing before the inline confirmation, which says what the change will do", async () => {
    const onSave = vi.fn();
    const confirmSpy = vi.spyOn(window, "confirm");
    withLang(<SettingRow setting={BUDGET} context={CTX} busy={false} error={null} onSave={onSave} onReset={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(L.settings.LLM_DAILY_COST_BUDGET_USD.label), { target: { value: "15" } });
    fireEvent.click(screen.getByRole("button", { name: L.save }));
    const box = screen.getByTestId("limit-confirmation");
    expect(box).toHaveTextContent("$10.02");
    expect(box).toHaveTextContent("$15.00");
    expect(box).toHaveTextContent(L.budgetResumes);
    expect(onSave).not.toHaveBeenCalled();
    expect(confirmSpy).not.toHaveBeenCalled();                    // never window.confirm

    fireEvent.click(screen.getByRole("button", { name: L.cancel }));
    expect(screen.queryByTestId("limit-confirmation")).toBeNull();
    expect(onSave).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: L.save }));
    fireEvent.click(screen.getByRole("button", { name: L.confirm }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith("LLM_DAILY_COST_BUDGET_USD", 15));
  });

  it("refuses an out-of-bounds value before anything is sent", () => {
    withLang(<SettingRow setting={BUDGET} context={CTX} busy={false} error={null} onSave={vi.fn()} onReset={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(L.settings.LLM_DAILY_COST_BUDGET_USD.label), { target: { value: "900" } });
    expect(screen.getByText(L.invalid)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: L.save })).toBeDisabled();
  });

  it("goes back to the server value through the same confirmation", async () => {
    const onReset = vi.fn();
    withLang(<SettingRow setting={{ ...BUDGET, value: 25 }} context={CTX} busy={false} error={null} onSave={vi.fn()} onReset={onReset} />);
    fireEvent.click(screen.getByRole("button", { name: L.backToServer.replace("{value}", "$10.00") }));
    expect(screen.getByTestId("limit-confirmation")).toHaveTextContent("$25.00");
    expect(onReset).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: L.confirm }));
    await waitFor(() => expect(onReset).toHaveBeenCalledWith("LLM_DAILY_COST_BUDGET_USD"));
  });

  it("says what the brake stops before it is pulled", async () => {
    const onSave = vi.fn();
    withLang(<SettingRow setting={BRAKE} context={CTX} busy={false} error={null} onSave={onSave} onReset={vi.fn()} emphasis />);
    fireEvent.click(screen.getByRole("switch"));
    expect(screen.getByTestId("limit-confirmation")).toHaveTextContent(L.confirmBrakeOn);
    expect(onSave).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: L.confirm }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith("OPENAI_PAUSED", true));
  });

  it("closes its confirmation once a reset went through, even when the value stays the same", async () => {
    // The brake pulled then released: an override "off" over a server value "off".
    const released = { ...BRAKE, source: "override" as const };
    const onReset = vi.fn().mockResolvedValue(true);
    const { rerender } = withLang(<SettingRow setting={released} context={CTX} busy={false} error={null}
      onSave={vi.fn()} onReset={onReset} emphasis />);
    fireEvent.click(screen.getByRole("button", { name: L.backToServer.replace("{value}", L.off) }));
    const box = screen.getByTestId("limit-confirmation");
    expect(box).toHaveTextContent(L.confirmResetSame.replace("{value}", L.off));
    expect(box).not.toHaveTextContent(L.confirmBrakeOff);               // the brake is already off
    fireEvent.click(screen.getByRole("button", { name: L.confirm }));
    await waitFor(() => expect(onReset).toHaveBeenCalledWith("OPENAI_PAUSED"));
    // The server answers the same value from another source: nothing left to confirm.
    rerender(<LanguageProvider><SettingRow setting={{ ...released, source: "default" }} context={CTX} busy={false}
      error={null} onSave={vi.fn()} onReset={onReset} emphasis /></LanguageProvider>);
    await waitFor(() => expect(screen.queryByTestId("limit-confirmation")).toBeNull());
    expect(screen.queryByRole("button", { name: L.confirm })).toBeNull();
  });

  it("keeps its confirmation open when the server refused the change", async () => {
    const onSave = vi.fn().mockResolvedValue(false);
    withLang(<SettingRow setting={BUDGET} context={CTX} busy={false} error="expected a value from 0 to 500"
      onSave={onSave} onReset={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(L.settings.LLM_DAILY_COST_BUDGET_USD.label), { target: { value: "15" } });
    fireEvent.click(screen.getByRole("button", { name: L.save }));
    fireEvent.click(screen.getByRole("button", { name: L.confirm }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(screen.getByTestId("limit-confirmation")).toBeInTheDocument();
  });

  it("draws only the pulled brake in the alarm hue, and moves the knob of a switch that is on", () => {
    const pico: LimitSetting = { ...BRAKE, name: "PICO_AUTOEXTRACT_ENABLED", value: true, default: true,
                                 fallback: { value: true, source: "default" } };
    const { rerender } = withLang(<SettingRow setting={pico} context={CTX} busy={false} error={null}
      onSave={vi.fn()} onReset={vi.fn()} />);
    const track = () => screen.getByTestId("switch-track").className;
    const knob = () => screen.getByTestId("switch-knob").className;
    expect(track()).toContain("emerald");
    expect(track()).not.toContain("rose");
    expect(knob()).toContain("translate-x-3");
    rerender(<LanguageProvider><SettingRow setting={{ ...pico, value: false }} context={CTX} busy={false} error={null}
      onSave={vi.fn()} onReset={vi.fn()} /></LanguageProvider>);
    expect(knob()).toContain("translate-x-0");
    expect(track()).not.toContain("emerald");
    rerender(<LanguageProvider><SettingRow setting={{ ...BRAKE, value: true }} context={CTX} busy={false} error={null}
      onSave={vi.fn()} onReset={vi.fn()} emphasis /></LanguageProvider>);
    expect(track()).toContain("rose");
    expect(knob()).toContain("translate-x-3");
    // Every switch but the brake is calm when on.
    for (const name of ["PICO_AUTOEXTRACT_ENABLED", "AUTO_PIPELINE_AFTER_SEARCH"]) {
      expect(switchTone(name, true).track).not.toContain("rose");
    }
    expect(switchTone("OPENAI_PAUSED", true).track).toContain("rose");
  });

  it("confirms with text that reads in both themes, not white on a solid amber-500", async () => {
    withLang(<SettingRow setting={BRAKE} context={CTX} busy={false} error={null} onSave={vi.fn()} onReset={vi.fn()} emphasis />);
    fireEvent.click(screen.getByRole("switch"));
    const confirm = screen.getByTestId("limit-confirm");
    expect(confirm.className).toContain(CONFIRM_BUTTON);
    expect(confirm.className).not.toContain("text-onsolid");
    expect(confirm.className).not.toMatch(/(^|\s)bg-amber-500(\s|$)/);
  });

  it("shows the server's error in place", () => {
    withLang(<SettingRow setting={BUDGET} context={CTX} busy={false} error="expected a value from 0 to 500"
      onSave={vi.fn()} onReset={vi.fn()} />);
    expect(screen.getByText("expected a value from 0 to 500")).toBeInTheDocument();
  });
});

describe("the limits section", () => {
  it("lists every limit but the brake, and keeps the history collapsed", () => {
    const data: LimitsPayload = {
      settings: [BUDGET, BRAKE], context: CTX,
      changes: [{ name: "LLM_DAILY_COST_BUDGET_USD", action: "set", old: 10, new: 15, changed_at: "2026-10-29T10:00:00+00:00" }],
    };
    withLang(<LimitsSection data={data} context={CTX} busyName={null} errors={{}} generalError={null}
      onSave={vi.fn()} onReset={vi.fn()} />);
    expect(screen.getByTestId("setting-LLM_DAILY_COST_BUDGET_USD")).toBeInTheDocument();
    expect(screen.queryByTestId("setting-OPENAI_PAUSED")).toBeNull();
    const details = screen.getByText(L.history).closest("details");
    expect(details).not.toHaveAttribute("open");
  });
});

describe("the admin monitor", () => {
  it("renders nothing, and asks nothing of the server, without a stored admin key", () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { container } = withLang(<AdminMonitor />);
    expect(container.textContent).toBe("");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("offers the key prompt when the app is opened with #admin", () => {
    window.location.hash = "#admin";
    withLang(<AdminMonitor />);
    expect(screen.getByRole("dialog", { name: en.admin.promptTitle })).toBeInTheDocument();
  });

  it("hides itself on a 404 and says a refused key on a 401", async () => {
    setAdminKey("a".repeat(64));
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 404, json: async () => ({}) }));
    const first = withLang(<AdminMonitor />);
    await waitFor(() => expect(first.container.textContent).toBe(""));
    first.unmount();

    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 401, json: async () => ({}) }));
    withLang(<AdminMonitor />);
    expect(await screen.findByText(en.admin.refused)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: en.admin.reenter })).toBeInTheDocument();
  });

  it("says in the key prompt that the address is refused for a while, instead of loading forever", async () => {
    window.location.hash = "#admin";
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 429,
      json: async () => ({ detail: "Too many refused admin keys; try again later." }) }));
    withLang(<AdminMonitor />);
    fireEvent.change(screen.getByPlaceholderText(en.admin.promptPlaceholder), { target: { value: "b".repeat(64) } });
    fireEvent.click(screen.getByRole("button", { name: en.admin.promptSave }));
    expect(await screen.findByText(en.admin.tooManyRefused)).toBeInTheDocument();
    expect(screen.queryByText(en.admin.loading)).toBeNull();
    expect(screen.getByRole("dialog", { name: en.admin.promptTitle })).toBeInTheDocument();
  });

  it("says any other failure in the key prompt too", async () => {
    window.location.hash = "#admin";
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("network down")));
    withLang(<AdminMonitor />);
    fireEvent.change(screen.getByPlaceholderText(en.admin.promptPlaceholder), { target: { value: "b".repeat(64) } });
    fireEvent.click(screen.getByRole("button", { name: en.admin.promptSave }));
    expect(await screen.findByText(en.admin.readError.replace("{error}", "network down"))).toBeInTheDocument();
    expect(screen.queryByText(en.admin.loading)).toBeNull();
  });

  it("says why the ceiling has no projected time, and keeps the running cycle apart from the last one", async () => {
    setAdminKey("a".repeat(64));
    window.location.hash = "#admin";
    const payload = {
      generated_at: "2026-10-29T10:00:00+00:00",
      spend: { cost_today_usd: 10.02, daily_cost_budget_usd: 10, budget_source: "env", share_used: 1.002,
               budget_resets_at: "2026-10-29T23:00:00+00:00", budget_timezone: "Europe/Zurich",
               cost_last_15m_usd: 0.1, cost_last_hour_usd: 0.4, hourly_rate_usd: 0.4, ceiling_reached_at: null,
               calls_last_5m: 3, by_purpose: [] },
      pauses: { openai_pause: null, ceiling_refusing: true, brake_on: false, calls_allowed: false, refusal: null },
      processes: { count: 0, items: [], budget_waiting: [], interrupted: [],
                   worker: { running: true, phase: "pico", cycle_started_at: "2026-10-29T10:05:00+00:00",
                             last_cycle_started_at: "2026-10-29T10:00:00+00:00",
                             last_cycle_ended_at: "2026-10-29T10:04:00+00:00", cycles: 3, last_cycle: null,
                             pause: null, pico_enabled: true } },
      system: {},
    };
    vi.stubGlobal("fetch", vi.fn((url: string) => Promise.resolve(url.endsWith("/admin/monitor")
      ? { ok: true, status: 200, json: async () => payload }
      : { ok: false, status: 503, json: async () => ({ detail: "later" }) })));
    withLang(<AdminMonitor />);
    expect(await screen.findByText(en.admin.spend.alreadyReached)).toBeInTheDocument();
    expect(screen.queryByText(en.admin.spend.notBeforeReset)).toBeNull();
    const clock = (iso: string) => new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
    expect(screen.getByText(en.admin.processes.currentCycle.replace("{time}", clock("2026-10-29T10:05:00+00:00"))))
      .toBeInTheDocument();
    expect(screen.getByText(en.admin.processes.lastCycle.replace("{start}", clock("2026-10-29T10:00:00+00:00"))
      .replace("{end}", clock("2026-10-29T10:04:00+00:00")))).toBeInTheDocument();
  });

  it("says the recent spend is unknown when it cannot be read, instead of zeros", async () => {
    setAdminKey("a".repeat(64));
    window.location.hash = "#admin";
    const payload = {
      generated_at: "2026-10-29T10:00:00+00:00",
      spend: { cost_today_usd: 6.5, daily_cost_budget_usd: 10, budget_source: "env", share_used: 0.65,
               budget_resets_at: "2026-10-29T23:00:00+00:00", budget_timezone: "Europe/Zurich",
               cost_last_15m_usd: 0, cost_last_hour_usd: 0, hourly_rate_usd: 0, ceiling_reached_at: null,
               calls_last_5m: 0, by_purpose: [], error: "OperationalError: statement timeout" },
      pauses: { openai_pause: null, ceiling_refusing: false, brake_on: false, calls_allowed: true, refusal: null },
      processes: { count: 0, items: [], worker: null, interrupted: [],
                   budget_waiting: [{ scenario_id: "s1", scenario_name: "Braked one", paused_at: null,
                                      resumes_alone: true, by: "brake" }] },
      system: {},
    };
    vi.stubGlobal("fetch", vi.fn((url: string) => Promise.resolve(url.endsWith("/admin/monitor")
      ? { ok: true, status: 200, json: async () => payload }
      : { ok: false, status: 503, json: async () => ({ detail: "later" }) })));
    withLang(<AdminMonitor />);
    expect(await screen.findByTestId("spend-unavailable"))
      .toHaveTextContent(en.admin.spend.unavailable.replace("{error}", "OperationalError: statement timeout"));
    expect(screen.queryByText(en.admin.spend.nothingLastHour)).toBeNull();
    expect(screen.queryByText(en.admin.spend.none)).toBeNull();
    expect(screen.getByText(en.admin.spend.byPurposeUnavailable)).toBeInTheDocument();
    expect(screen.queryByText("$0.00")).toBeNull();
    // The reset at midnight in Geneva, whatever the browser's zone.
    const resets = screen.getByText(en.admin.spend.resetsAt).parentElement as HTMLElement;
    expect(resets).toHaveTextContent("00:00");
    expect(resets).toHaveTextContent("Europe/Zurich");
    // A pipeline the brake stopped waits, and says so.
    expect(screen.getByText(/Braked one/).textContent).toContain(en.admin.processes.waitingBrakeAuto);
  });

  it("shows today's spend against the ceiling and a distinct state while the brake is on", async () => {
    setAdminKey("a".repeat(64));
    const payload = {
      generated_at: "2026-10-29T10:00:00+00:00",
      spend: { cost_today_usd: 4.2, daily_cost_budget_usd: 10, budget_source: "env", share_used: 0.42,
               budget_resets_at: "2026-10-29T23:00:00+00:00", budget_timezone: "Europe/Zurich",
               cost_last_15m_usd: 0.1, cost_last_hour_usd: 0.4, hourly_rate_usd: 0.4, ceiling_reached_at: null,
               calls_last_5m: 3, by_purpose: [] },
      pauses: { openai_pause: null, ceiling_refusing: false, brake_on: true, calls_allowed: false, refusal: "x" },
      processes: { count: 2, items: [], worker: null, budget_waiting: [], interrupted: [] },
      system: {},
    };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload }));
    withLang(<AdminMonitor />);
    const corner = await screen.findByTestId("admin-corner");
    await waitFor(() => expect(corner).toHaveTextContent("$4.20 / $10.00"));
    expect(corner).toHaveTextContent(en.admin.running.replace("{n}", "2"));
    expect(corner).toHaveTextContent(en.admin.paused);
  });
});
