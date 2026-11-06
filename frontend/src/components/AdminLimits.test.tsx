import type { ReactNode } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SettingRow, LimitsSection } from "./AdminLimits";
import { AdminMonitor } from "./AdminMonitor";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";
import { CONFIRM_BUTTON, SAVE_KEY_BUTTON, clearAdminKey, ripeLookupUrl, setAdminKey, switchTone,
  type LimitSetting, type LimitsPayload } from "../lib/adminMonitor";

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

  it("says that going back to a server value of no ceiling, while the ceiling refuses, relaunches the waiting pipelines", async () => {
    // $10.20 spent over an override of $10, the server file saying 0 (no ceiling), the brake
    // off, three pipelines of new scenarios waiting: the reset lets calls through and the server
    // relaunches all three at once.
    const onReset = vi.fn();
    const refusing = { ...CTX, cost_today_usd: 10.2, relaunchable: 3 };
    withLang(<SettingRow setting={{ ...BUDGET, fallback: { value: 0, source: "env" } }} context={refusing} busy={false}
      error={null} onSave={vi.fn()} onReset={onReset} />);
    fireEvent.click(screen.getByRole("button", { name: L.backToServer.replace("{value}", "$0.00") }));
    const box = screen.getByTestId("limit-confirmation");
    expect(box).toHaveTextContent(en.admin.noCeiling);
    expect(box).toHaveTextContent(L.budgetNoCeilingResumes);
    expect(box).toHaveTextContent(L.confirmRelaunch.replace("{n}", "3"));
    expect(box).not.toHaveTextContent(L.budgetNoCeiling);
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

  it("says a number field's unit in the interface's language", () => {
    const workers: LimitSetting = { ...BUDGET, name: "EXTRACTION_WORKERS", kind: "int", value: 4, unit: "workers",
                                    min: 1, max: 16, applies: "next_run" };
    localStorage.setItem("literev-lang", "fr");
    const { unmount } = render(<LanguageProvider><SettingRow setting={workers} context={CTX} busy={false} error={null}
      onSave={vi.fn()} onReset={vi.fn()} /></LanguageProvider>);
    expect(screen.getByTestId("setting-EXTRACTION_WORKERS")).toHaveTextContent(fr.admin.limits.units.workers);
    expect(screen.queryByText("workers")).toBeNull();
    unmount();
    // A unit the locales do not know: the server's word.
    withLang(<SettingRow setting={{ ...workers, unit: "parsecs" }} context={CTX} busy={false} error={null}
      onSave={vi.fn()} onReset={vi.fn()} />);
    expect(screen.getByText("parsecs")).toBeInTheDocument();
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

  it("writes the history's times in the zone it is given", () => {
    const data: LimitsPayload = {
      settings: [BUDGET, BRAKE], context: CTX,
      changes: [{ name: "LLM_DAILY_COST_BUDGET_USD", action: "set", old: 10, new: 15, changed_at: "2026-10-29T23:30:00+00:00" }],
    };
    withLang(<LimitsSection data={data} context={CTX} busyName={null} errors={{}} generalError={null}
      onSave={vi.fn()} onReset={vi.fn()} timeZone="Europe/Zurich" />);
    // Half past midnight on the 30th in Geneva, whatever the browser's zone.
    expect(screen.getByText(/30\/10\/2026 00:30/)).toBeInTheDocument();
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
    // Every time of the panel in the budget's zone (Geneva, UTC+1 on that day), which the
    // header names once, whatever the browser's zone.
    expect(screen.getByText(en.admin.processes.currentCycle.replace("{time}", "11:05"))).toBeInTheDocument();
    expect(screen.getByText(en.admin.processes.lastCycle.replace("{start}", "11:00").replace("{end}", "11:04")))
      .toBeInTheDocument();
    expect(screen.getByText(new RegExp(en.admin.timesIn.replace("{zone}", "Europe/Zurich")))).toBeInTheDocument();
    expect(screen.getByText(new RegExp(en.admin.updatedAt.replace("{time}", "11:00")))).toBeInTheDocument();
  });

  const BASE = {
    generated_at: "2026-10-29T10:00:00+00:00",
    spend: { cost_today_usd: 4.2, daily_cost_budget_usd: 10, budget_source: "env", share_used: 0.42,
             budget_resets_at: "2026-10-29T23:00:00+00:00", budget_timezone: "Europe/Zurich",
             cost_last_15m_usd: 0.1, cost_last_hour_usd: 0.4, hourly_rate_usd: 0.4, ceiling_reached_at: null,
             calls_last_5m: 3, by_purpose: [] },
    pauses: { openai_pause: null, role_pauses: [], ceiling_refusing: false, brake_on: false, calls_allowed: true,
              refusal: null },
    processes: { count: 0, items: [], worker: null, budget_waiting: [], interrupted: [], relaunchable: 0 },
    system: {},
  };
  const serve = (payload: unknown, limits: { status: number; body: unknown } = { status: 503, body: { detail: "later" } }) =>
    vi.fn((url: string) => Promise.resolve(url.endsWith("/admin/monitor")
      ? { ok: true, status: 200, json: async () => payload }
      : { ok: limits.status < 300, status: limits.status, json: async () => limits.body }));

  it("says a model role's own pause, and no deadline for the brake's pause", async () => {
    setAdminKey("a".repeat(64));
    window.location.hash = "#admin";
    const payload = { ...BASE, pauses: { ...BASE.pauses, brake_on: true, calls_allowed: false, refusal: "x",
      openai_pause: { reason: "calls refused: OpenAI calls paused from the admin panel; calls resume when the brake is released",
                      until: "2026-10-29T23:00:00+00:00" },
      role_pauses: [{ role: "embedding", reason: "calls refused by the provider (configuration): 404 model",
                      until: "2026-10-29T10:01:00+00:00" }] } };
    vi.stubGlobal("fetch", serve(payload));
    withLang(<AdminMonitor />);
    const box = await screen.findByTestId("admin-pauses");
    await waitFor(() => expect(box).toHaveTextContent(en.admin.pauses.brakeOn));
    expect(box).not.toHaveTextContent(en.admin.pauses.until.replace("{time}", "00:00"));
    expect(box).not.toHaveTextContent(en.admin.pauses.none);
    expect(screen.getByTestId("admin-role-pause")).toHaveTextContent(
      en.admin.pauses.role.replace("{role}", en.admin.pauses.roles.embedding)
        .replace("{reason}", "calls refused by the provider (configuration): 404 model"));
    expect(screen.getByTestId("admin-role-pause")).toHaveTextContent(en.admin.pauses.until.replace("{time}", "11:01"));
  });

  it("shows the embeddings beside the bar as not capped, the chat rate, and the ceiling's pause of the chat roles on one line", async () => {
    // The owner's decision of 29 October 2026: the ceiling counts the chat models only. The bar
    // is the chat spend; the embeddings of the day are said beside it; the ceiling's refusal
    // pauses the three chat roles at once, one line naming them, and the embeddings go through.
    setAdminKey("a".repeat(64));
    window.location.hash = "#admin";
    const ceiling = "calls refused: daily OpenAI budget reached ($10.02 of $10.00 today); calls resume at midnight Geneva time";
    const until = "2026-10-29T23:00:00+00:00";
    const payload = { ...BASE,
      spend: { ...BASE.spend, cost_today_usd: 10.02, share_used: 1.002, embedding_cost_today_usd: 1.5 },
      pauses: { ...BASE.pauses, ceiling_refusing: true, calls_allowed: false, embeddings_allowed: true,
        refusal: "daily OpenAI budget reached ($10.02 of $10.00 today); calls resume at midnight Geneva time",
        role_pauses: [{ role: "bulk", reason: ceiling, until }, { role: "chat", reason: ceiling, until },
                      { role: "write", reason: ceiling, until }] } };
    vi.stubGlobal("fetch", serve(payload));
    withLang(<AdminMonitor />);
    const line = await screen.findByTestId("spend-embedding");
    expect(line).toHaveTextContent(en.admin.spend.embeddingNotCapped.replace("{usd}", "$1.50"));
    expect(screen.getByText(en.admin.spend.rateChat)).toBeInTheDocument();
    const [held] = screen.getAllByTestId("admin-role-pause");
    expect(screen.getAllByTestId("admin-role-pause")).toHaveLength(1);
    const R = en.admin.pauses.roles;
    expect(held).toHaveTextContent(`${R.bulk} · ${R.chat} · ${R.write}`);
    expect(held).not.toHaveTextContent(R.embedding);
    expect(screen.getByTestId("admin-refusal")).toHaveTextContent(en.admin.pauses.refusingChat.split("{reason}")[0].trim());
    expect(screen.getByTestId("admin-refusal")).toHaveTextContent("The embeddings go through.");
  });

  it("never says the embeddings go through while a pause of the embedding role holds them", async () => {
    // The ceiling refuses chat and a 404 pauses the embedding role: the server sends
    // `embeddings_allowed: false`, and the refusal reads in the general words, beside the pause.
    setAdminKey("a".repeat(64));
    window.location.hash = "#admin";
    const payload = { ...BASE,
      spend: { ...BASE.spend, cost_today_usd: 10.5, share_used: 1.05 },
      pauses: { ...BASE.pauses, ceiling_refusing: true, calls_allowed: false, embeddings_allowed: false,
        refusal: "daily OpenAI budget reached ($10.50 of $10.00 today); calls resume at midnight Geneva time",
        role_pauses: [{ role: "embedding", reason: "calls refused by the provider (configuration): 404 model",
                        until: "2026-10-29T10:01:00+00:00" }] } };
    vi.stubGlobal("fetch", serve(payload));
    withLang(<AdminMonitor />);
    const refusal = await screen.findByTestId("admin-refusal");
    expect(refusal).toHaveTextContent(en.admin.pauses.refusing.split("{reason}")[0].trim());
    expect(refusal).not.toHaveTextContent("The embeddings go through.");
    expect(screen.getByTestId("admin-role-pause")).toHaveTextContent(en.admin.pauses.roles.embedding);
  });

  it("says there was no chat spend, never nothing spent, when the last hour was embeddings alone", async () => {
    // $50 of embeddings in the last minutes and no chat call: the last 15 minutes and the last
    // hour count every call ($50.00), the rate and the projection the chat models only ($0.00).
    // The projection's hint must not say nothing was spent beside a last hour of $50.00.
    setAdminKey("a".repeat(64));
    window.location.hash = "#admin";
    const payload = { ...BASE,
      spend: { ...BASE.spend, cost_today_usd: 0, share_used: 0, embedding_cost_today_usd: 50,
               cost_last_15m_usd: 50, cost_last_hour_usd: 50, hourly_rate_usd: 0, ceiling_reached_at: null } };
    vi.stubGlobal("fetch", serve(payload));
    withLang(<AdminMonitor />);
    const reached = (await screen.findByText(en.admin.spend.reachedAt)).parentElement as HTMLElement;
    expect(reached).toHaveTextContent(en.admin.spend.noChatLastHour);
    expect(screen.queryByText(en.admin.spend.nothingLastHour)).toBeNull();
    const lastHour = screen.getByText(en.admin.spend.lastHour).parentElement as HTMLElement;
    expect(lastHour).toHaveTextContent("$50.00");
  });

  it("shows a scoring sweep's last error muted, not as a pause, and names the epidemiological extraction", async () => {
    setAdminKey("a".repeat(64));
    window.location.hash = "#admin";
    const item = { scenario_id: "s1", scenario_name: "Flu", step: null, started_at: null, age_s: 60, heartbeat: null };
    const payload = { ...BASE, processes: { ...BASE.processes, count: 2, items: [
      { ...item, kind: "scoring", progress: { done: 200, total: 900 }, paused: null,
        detail: { scored: 900, batches_failed: 1, last_error: "Cohere: 429 Too Many Requests" } },
      { ...item, kind: "epi_parameters", progress: { done: 4, total: 12 }, paused: null, detail: null }] } };
    vi.stubGlobal("fetch", serve(payload));
    withLang(<AdminMonitor />);
    const err = await screen.findByTestId("process-last-error");
    expect(err).toHaveTextContent(en.admin.processes.lastError.replace("{error}", "Cohere: 429 Too Many Requests"));
    expect(err.className).not.toContain("amber");
    expect(screen.queryByText(new RegExp(en.admin.processes.pausedBy.replace("{reason}", "")))).toBeNull();
    expect(screen.getByText(en.admin.processes.kinds.epi_parameters)).toBeInTheDocument();
  });

  it("shows the creator's address on a process row, linked to its RIPE lookup, and nothing when unknown", async () => {
    setAdminKey("a".repeat(64));
    window.location.hash = "#admin";
    const item = { kind: "pipeline", step: "pico", progress: null, started_at: null, age_s: 60, heartbeat: null,
                   paused: null, detail: null };
    const payload = { ...BASE, processes: { ...BASE.processes, count: 2, items: [
      { ...item, scenario_id: "s1", scenario_name: "Known origin", created_ip: "198.51.100.77" },
      { ...item, scenario_id: "s2", scenario_name: "Unknown origin", created_ip: null }] } };
    vi.stubGlobal("fetch", serve(payload));
    withLang(<AdminMonitor />);
    const known = (await screen.findByText("Known origin")).closest("li") as HTMLElement;
    const address = within(known).getByTestId("creator-address");
    expect(address).toHaveTextContent(en.admin.processes.createdFrom.replace("{ip}", "198.51.100.77"));
    const link = within(known).getByRole("link", { name: "198.51.100.77" });
    expect(link).toHaveAttribute("href", "https://apps.db.ripe.net/db-web-ui/query?searchtext=198.51.100.77");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(link).toHaveAttribute("title", en.admin.processes.ripeLookup);
    // Nothing at all for a scenario whose address was not recorded: no label, no empty link.
    const unknown = screen.getByText("Unknown origin").closest("li") as HTMLElement;
    expect(within(unknown).queryByTestId("creator-address")).toBeNull();
    expect(within(unknown).queryByRole("link")).toBeNull();
    expect(unknown).not.toHaveTextContent(en.admin.processes.createdFrom.replace(" {ip}", ""));
    // An IPv6 address goes into the lookup encoded.
    expect(ripeLookupUrl("2001:db8::1")).toBe("https://apps.db.ripe.net/db-web-ui/query?searchtext=2001%3Adb8%3A%3A1");
  });

  it("says the limits could not be read in the interface's words, a 429 included", async () => {
    setAdminKey("a".repeat(64));
    window.location.hash = "#admin";
    vi.stubGlobal("fetch", serve(BASE, { status: 429, body: { detail: "Too many refused admin keys; try again later." } }));
    withLang(<AdminMonitor />);
    expect((await screen.findAllByText(en.admin.tooManyRefused)).length).toBeGreaterThan(0);
    expect(screen.queryByText("Too many refused admin keys; try again later.")).toBeNull();
  });

  it("never says 0 running before it knows, and marks figures it cannot refresh", async () => {
    setAdminKey("a".repeat(64));
    let fail = false;
    let calls = 0;
    vi.stubGlobal("fetch", vi.fn(() => {
      calls += 1;
      if (fail) return Promise.reject(new Error("network down"));
      return new Promise((resolve) => setTimeout(() => resolve(
        { ok: true, status: 200, json: async () => ({ ...BASE, processes: { ...BASE.processes, count: 3 } }) }), 20));
    }));
    withLang(<AdminMonitor />);
    const corner = await screen.findByTestId("admin-corner");
    expect(corner).toHaveTextContent(en.admin.running.replace("{n}", "…"));
    expect(corner).not.toHaveTextContent(en.admin.running.replace("{n}", "0"));
    await waitFor(() => expect(corner).toHaveTextContent(en.admin.running.replace("{n}", "3")));
    expect(screen.queryByTestId("admin-corner-stale")).toBeNull();
    fail = true;
    fireEvent.click(screen.getByRole("button", { name: en.admin.open }));   // opening reads at once
    await waitFor(() => expect(calls).toBeGreaterThan(1));
    expect(await screen.findByTestId("admin-corner-stale")).toHaveTextContent(en.admin.cornerReadError);
    expect(corner).toHaveTextContent(en.admin.running.replace("{n}", "3"));  // the last figures, marked
  });

  it("draws the key prompt's Save in the shade both themes keep", () => {
    window.location.hash = "#admin";
    withLang(<AdminMonitor />);
    const save = screen.getByTestId("admin-key-save");
    expect(save.className).toContain(SAVE_KEY_BUTTON);
    expect(save.className).toContain("text-onsolid");
    expect(save.className).not.toMatch(/bg-brand-(600|700|400)/);
    expect(save.className).not.toMatch(/hover:bg-brand-(400|600)/);
    // Named apart from the header's access key (X-API-Key), which opens the app.
    expect(screen.getByRole("dialog", { name: en.admin.promptTitle })).toHaveTextContent(en.admin.promptBody);
    expect(en.admin.promptTitle).not.toBe(en.header.adminKeyActive);
    expect(en.admin.promptBody).not.toContain("Admin key");
    expect(en.admin.promptBody.toLowerCase()).toContain(en.header.adminKeyActive.toLowerCase());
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
