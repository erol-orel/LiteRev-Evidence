import type { ReactNode } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SettingRow, LimitsSection } from "./AdminLimits";
import { AdminMonitor } from "./AdminMonitor";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { clearAdminKey, setAdminKey, type LimitSetting, type LimitsPayload } from "../lib/adminMonitor";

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
