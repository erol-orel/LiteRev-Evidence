import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ADMIN_KEY_STORAGE,
  ADMIN_POLL_CLOSED_MS,
  ADMIN_POLL_OPEN_MS,
  AdminKeyRefused,
  AdminNotConfigured,
  AdminRequestError,
  TONE_BAR,
  adminHashRequested,
  barPercent,
  ceilingHint,
  clearAdminKey,
  confirmationText,
  createAdminPoller,
  fetchAdminMonitor,
  formatAge,
  formatClock,
  formatDay,
  formatUsd,
  getAdminKey,
  groupRolePauses,
  isRateLimited,
  papersDueAgain,
  parseSettingInput,
  putAdminLimits,
  resetConfirmationText,
  setAdminKey,
  shareTone,
  sourceBadgeKey,
  spendLabel,
  type LimitSetting,
} from "./adminMonitor";
import { getApiKey, setApiKey } from "./api";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  clearAdminKey();
});

/** A translator of a locale file, for the pure functions. */
function translator(locale: unknown): (path: string) => string {
  return (path) => {
    const v = path.split(".").reduce<unknown>((o, k) => (o && typeof o === "object" ? (o as Record<string, unknown>)[k] : undefined), locale);
    return typeof v === "string" ? v : path;
  };
}

/** The English one. */
const t = translator(en);

describe("the admin key", () => {
  it("lives in its own localStorage entry, apart from the write key", () => {
    setApiKey("write-key-value");
    setAdminKey("  admin-key-value  ");
    expect(localStorage.getItem(ADMIN_KEY_STORAGE)).toBe("admin-key-value");
    expect(getAdminKey()).toBe("admin-key-value");
    expect(getApiKey()).toBe("write-key-value");
    clearAdminKey();
    expect(getAdminKey()).toBe("");
    expect(getApiKey()).toBe("write-key-value");               // forgetting one keeps the other
  });

  it("is asked for only when the page is opened with #admin", () => {
    expect(adminHashRequested("#admin")).toBe(true);
    expect(adminHashRequested("#ADMIN")).toBe(true);
    expect(adminHashRequested("")).toBe(false);
    expect(adminHashRequested("#administration-of-something")).toBe(false);
    expect(adminHashRequested("#search")).toBe(false);
  });

  it("is sent as X-Admin-Key, and 401 and 404 are told apart", async () => {
    setAdminKey("k".repeat(64));
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({ detail: "Invalid admin key" }) })
      .mockResolvedValueOnce({ ok: false, status: 404, json: async () => ({ detail: "Not Found" }) })
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ settings: [] }) });
    vi.stubGlobal("fetch", fetchMock);
    await expect(fetchAdminMonitor()).rejects.toBeInstanceOf(AdminKeyRefused);
    await expect(fetchAdminMonitor()).rejects.toBeInstanceOf(AdminNotConfigured);
    await putAdminLimits({ LLM_DAILY_COST_BUDGET_USD: 12.5 });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/admin/monitor");
    expect((init as RequestInit).headers).toEqual({ "X-Admin-Key": "k".repeat(64), "X-LiteRev-Lang": "en" });
    const [putUrl, putInit] = fetchMock.mock.calls[2];
    expect(putUrl).toBe("/api/admin/limits");
    expect((putInit as RequestInit).method).toBe("PUT");
    expect(JSON.parse(String((putInit as RequestInit).body))).toEqual({ LLM_DAILY_COST_BUDGET_USD: 12.5 });
    expect(((putInit as RequestInit).headers as Record<string, string>)["X-API-Key"]).toBeUndefined();
  });

  it("tells a 429 (too many refused keys from this address) from any other failure", async () => {
    setAdminKey("k".repeat(64));
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: false, status: 429, json: async () => ({ detail: "Too many refused admin keys" }) })
      .mockResolvedValueOnce({ ok: false, status: 500, json: async () => ({}) }));
    const limited = await fetchAdminMonitor().catch((e: unknown) => e);
    expect(limited).toBeInstanceOf(AdminRequestError);
    expect(isRateLimited(limited)).toBe(true);
    expect(isRateLimited(await fetchAdminMonitor().catch((e: unknown) => e))).toBe(false);
    expect(isRateLimited(new AdminKeyRefused())).toBe(false);
  });
});

describe("formatting", () => {
  it("writes dollars to the cent, and the spend against the ceiling", () => {
    expect(formatUsd(4.2)).toBe("$4.20");
    expect(formatUsd(0)).toBe("$0.00");
    expect(formatUsd(0.004)).toBe("<$0.01");
    expect(formatUsd(null)).toBe("-");
    expect(spendLabel(4.2, 10)).toBe("$4.20 / $10.00");
    expect(spendLabel(4.2, 0)).toBe("$4.20");                    // no ceiling
  });

  it("writes an age in seconds, minutes, hours and days", () => {
    expect(formatAge(45)).toBe("45 s");
    expect(formatAge(12 * 60 + 5)).toBe("12 min");
    expect(formatAge(3 * 3600 + 5 * 60)).toBe("3 h 05");
    expect(formatAge(2 * 86400 + 4 * 3600, "en")).toBe("2 d 4 h");
    expect(formatAge(2 * 86400 + 4 * 3600, "fr")).toBe("2 j 4 h");
    expect(formatAge(null)).toBe("-");
  });

  it("colours the share calm, then warning, then danger, with theme hues only", () => {
    expect(shareTone(null)).toBe("none");
    expect(shareTone(0)).toBe("calm");
    expect(shareTone(0.59)).toBe("calm");
    expect(shareTone(0.6)).toBe("warning");
    expect(shareTone(0.84)).toBe("warning");
    expect(shareTone(0.85)).toBe("danger");
    expect(shareTone(1.3)).toBe("danger");
    expect(TONE_BAR.calm).toBe("bg-emerald-400");
    expect(TONE_BAR.warning).toBe("bg-amber-400");
    expect(TONE_BAR.danger).toBe("bg-rose-500");
    for (const cls of Object.values(TONE_BAR)) expect(cls).not.toMatch(/#[0-9a-f]{3,8}/i);
    expect(barPercent(0.42)).toBe(42);
    expect(barPercent(1.7)).toBe(100);
    expect(barPercent(null)).toBe(0);
  });

  it("says why the ceiling has no projected time, from the figures", () => {
    const base = { ceiling_reached_at: null, daily_cost_budget_usd: 10, cost_today_usd: 4, hourly_rate_usd: 0.5,
                   cost_last_hour_usd: 0.5 };
    expect(ceilingHint({ ...base, ceiling_reached_at: "2026-10-29T15:00:00+00:00" })).toBeNull();
    expect(ceilingHint({ ...base, daily_cost_budget_usd: 0 })).toBe("noCeiling");
    expect(ceilingHint({ ...base, cost_today_usd: 10.02 })).toBe("spend.alreadyReached");
    expect(ceilingHint({ ...base, cost_today_usd: 10 })).toBe("spend.alreadyReached");
    expect(ceilingHint({ ...base, hourly_rate_usd: 0, cost_last_hour_usd: 0 })).toBe("spend.nothingLastHour");
    expect(ceilingHint(base)).toBe("spend.notBeforeReset");
    // Each hint is a string of the locale, under admin, in both languages.
    for (const key of ["noCeiling", "spend.alreadyReached", "spend.nothingLastHour", "spend.noChatLastHour",
                       "spend.notBeforeReset"]) {
      expect(t(`admin.${key}`)).not.toBe(`admin.${key}`);
    }
    expect(fr.admin.spend.noChatLastHour).toMatch(/chat/);
  });

  it("never says nothing was spent in the last hour when the embeddings alone were", () => {
    // The rate is the chat models' (the ceiling counts them only), while the last hour's tile
    // beside it counts every call: $50 of embeddings and no chat call leave the rate at zero,
    // and the hint says there was no CHAT spend, true next to a last hour of $50.00.
    const embeddingsOnly = { ceiling_reached_at: null, daily_cost_budget_usd: 10, cost_today_usd: 0,
                             hourly_rate_usd: 0, cost_last_hour_usd: 50 };
    expect(ceilingHint(embeddingsOnly)).toBe("spend.noChatLastHour");
    expect(en.admin.spend.noChatLastHour).toBe("no chat spend in the last hour");
    expect(en.admin.spend.noChatLastHour).not.toBe(en.admin.spend.nothingLastHour);
    // The other reasons come first, as before.
    expect(ceilingHint({ ...embeddingsOnly, daily_cost_budget_usd: 0 })).toBe("noCeiling");
    expect(ceilingHint({ ...embeddingsOnly, cost_today_usd: 10 })).toBe("spend.alreadyReached");
    expect(ceilingHint({ ...embeddingsOnly, hourly_rate_usd: 0.2 })).toBe("spend.notBeforeReset");
  });

  it("reads a typed number as the server will take it", () => {
    const usd = { kind: "usd" as const, min: 0, max: 500 };
    expect(parseSettingInput(usd, "12,345")).toBe(12.35);
    expect(parseSettingInput(usd, "501")).toBeNull();
    expect(parseSettingInput(usd, "abc")).toBeNull();
    const int = { kind: "int" as const, min: 1, max: 16 };
    expect(parseSettingInput(int, "4")).toBe(4);
    expect(parseSettingInput(int, "4.5")).toBeNull();
    expect(parseSettingInput(int, "0")).toBeNull();
  });

  it("refuses a positive amount that would round to no ceiling, as the server does", () => {
    const usd = { kind: "usd" as const, min: 0, max: 500 };
    expect(parseSettingInput(usd, "0.004")).toBeNull();
    expect(parseSettingInput(usd, "-0.004")).toBeNull();
    expect(parseSettingInput(usd, "500.004")).toBeNull();
    expect(parseSettingInput(usd, "0.006")).toBe(0.01);
    expect(Object.is(parseSettingInput(usd, "-0"), 0)).toBe(true);
    expect(parseSettingInput(usd, "0")).toBe(0);
  });

  it("writes the budget's times in the budget's zone, whatever the browser's", () => {
    // Midnight in Geneva on 30 October 2026 (CET, UTC+1), the ceiling's reset.
    const reset = "2026-10-29T23:00:00+00:00";
    expect(formatClock(reset, "en", "Europe/Zurich")).toBe("00:00");
    expect(formatClock(reset, "en", "America/New_York")).toBe("19:00");
    // A zone the browser does not know: its own zone, never an error.
    const own = new Date(reset).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
    expect(formatClock(reset, "en", "Not/AZone")).toBe(own);
    expect(formatClock(reset, "en")).toBe(own);
    expect(formatClock(null, "en", "Europe/Zurich")).toBe("-");
    // The date too: 23:30 UTC on the 29th is already the 30th in Geneva.
    expect(formatDay("2026-10-29T23:30:00+00:00", "en", "Europe/Zurich")).toBe("30/10/2026");
    expect(formatDay("2026-10-29T23:30:00+00:00", "en", "America/New_York")).toBe("29/10/2026");
    expect(formatDay(null, "en", "Europe/Zurich")).toBe("");
  });
});

describe("polling", () => {
  function fakeDoc() {
    const listeners = new Set<() => void>();
    const doc = {
      hidden: false,
      addEventListener: (_: string, f: () => void) => listeners.add(f),
      removeEventListener: (_: string, f: () => void) => listeners.delete(f),
      fire() { listeners.forEach((f) => f()); },
    };
    return doc;
  }

  it("reads every 5 s while open, every 30 s while collapsed", async () => {
    vi.useFakeTimers();
    let open = false;
    const read = vi.fn().mockResolvedValue(undefined);
    const doc = fakeDoc();
    const poller = createAdminPoller({ read, isOpen: () => open, doc: doc as unknown as Document });
    poller.start();
    await vi.advanceTimersByTimeAsync(0);
    expect(read).toHaveBeenCalledTimes(1);                        // at once
    await vi.advanceTimersByTimeAsync(ADMIN_POLL_OPEN_MS);
    expect(read).toHaveBeenCalledTimes(1);                        // collapsed: not after 5 s
    await vi.advanceTimersByTimeAsync(ADMIN_POLL_CLOSED_MS - ADMIN_POLL_OPEN_MS);
    expect(read).toHaveBeenCalledTimes(2);                        // but after 30 s
    open = true;
    poller.poke();                                                // the panel opens: now, then every 5 s
    await vi.advanceTimersByTimeAsync(0);
    expect(read).toHaveBeenCalledTimes(3);
    await vi.advanceTimersByTimeAsync(ADMIN_POLL_OPEN_MS);
    expect(read).toHaveBeenCalledTimes(4);
    poller.stop();
  });

  it("does not read at all while the browser tab is hidden, and reads at once when it shows again", async () => {
    vi.useFakeTimers();
    const read = vi.fn().mockResolvedValue(undefined);
    const doc = fakeDoc();
    const poller = createAdminPoller({ read, isOpen: () => true, doc: doc as unknown as Document });
    poller.start();
    await vi.advanceTimersByTimeAsync(0);
    expect(read).toHaveBeenCalledTimes(1);
    doc.hidden = true;
    doc.fire();
    await vi.advanceTimersByTimeAsync(10 * ADMIN_POLL_CLOSED_MS);
    expect(read).toHaveBeenCalledTimes(1);                        // nothing while hidden
    doc.hidden = false;
    doc.fire();
    await vi.advanceTimersByTimeAsync(0);
    expect(read).toHaveBeenCalledTimes(2);                        // at once on return
    await vi.advanceTimersByTimeAsync(ADMIN_POLL_OPEN_MS);
    expect(read).toHaveBeenCalledTimes(3);
    poller.stop();
    await vi.advanceTimersByTimeAsync(10 * ADMIN_POLL_CLOSED_MS);
    expect(read).toHaveBeenCalledTimes(3);                        // stopped is stopped
  });

  it("keeps its pace after a failed read", async () => {
    vi.useFakeTimers();
    const read = vi.fn().mockRejectedValue(new Error("down"));
    const poller = createAdminPoller({ read, isOpen: () => true, doc: fakeDoc() as unknown as Document });
    poller.start();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(ADMIN_POLL_OPEN_MS);
    expect(read).toHaveBeenCalledTimes(2);
    poller.stop();
  });
});

describe("the confirmation of a change", () => {
  const budget: LimitSetting = {
    name: "LLM_DAILY_COST_BUDGET_USD", kind: "usd", value: 10, source: "env", updated_at: null,
    fallback: { value: 10, source: "env" }, default: 10, min: 0, max: 500, choices: [], unit: "USD",
    applies: "immediate", effect: "",
  };
  const ctx = { cost_today_usd: 10.02, daily_cost_budget_usd: 10, budget_resets_at: "", ceiling_refusing: true, brake_on: false };

  it("says today's spend, the old and new ceiling, and whether calls resume now", () => {
    const up = confirmationText(budget, 15, ctx, t);
    expect(up).toContain("$10.02");
    expect(up).toContain("$10.00");
    expect(up).toContain("$15.00");
    expect(up).toContain(en.admin.limits.budgetResumes);
    expect(confirmationText(budget, 8, ctx, t)).toContain(en.admin.limits.budgetRefuses);
    expect(confirmationText(budget, 0, { ...ctx, ceiling_refusing: false, cost_today_usd: 2 }, t))
      .toBe(`Today's chat spend $2.00. Ceiling of the chat models $10.00 → ${en.admin.noCeiling} (the embeddings are never capped). ${en.admin.limits.budgetNoCeiling}`);
    expect(confirmationText(budget, 15, { ...ctx, cost_today_usd: 2, ceiling_refusing: false }, t))
      .toContain(en.admin.limits.budgetAllows);
  });

  it("says that a ceiling raised or removed while it refuses lets calls through, and relaunches how many", () => {
    // $10.20 of $10 spent, the brake off, three pipelines of new scenarios waiting: the server
    // lifts the refusal and relaunches all three (`_after_budget_change`), for a higher ceiling
    // as for none at all.
    const refusing = { ...ctx, cost_today_usd: 10.2, relaunchable: 3 };
    const three = en.admin.limits.confirmRelaunch.replace("{n}", "3");
    const raised = confirmationText(budget, 20, refusing, t);
    expect(raised).toBe(`Today's chat spend $10.20. Ceiling of the chat models $10.00 → $20.00 (the embeddings are never capped). ${en.admin.limits.budgetResumes} ${three}`);
    const removed = confirmationText(budget, 0, refusing, t);
    expect(removed).toBe(`Today's chat spend $10.20. Ceiling of the chat models $10.00 → ${en.admin.noCeiling} (the embeddings are never capped). `
      + `${en.admin.limits.budgetNoCeilingResumes} ${three}`);
    expect(removed).not.toContain(en.admin.limits.budgetNoCeiling);
    // The count unknown: the relaunch said without it; nothing waiting: not said.
    for (const next of [20, 0]) {
      expect(confirmationText(budget, next, { ...refusing, relaunchable: null }, t))
        .toContain(en.admin.limits.confirmRelaunchUnknown);
      const none = confirmationText(budget, next, { ...refusing, relaunchable: 0 }, t);
      expect(none).not.toContain(en.admin.limits.confirmRelaunchUnknown);
      expect(none).not.toContain("relaunched");
    }
    // In French as well.
    const removedFr = confirmationText(budget, 0, refusing, translator(fr));
    expect(removedFr).toContain(fr.admin.limits.budgetNoCeilingResumes);
    expect(removedFr).toContain(fr.admin.limits.confirmRelaunch.replace("{n}", "3"));
    // Going back to a server value of 0 says it too.
    const override = { ...budget, value: 10, source: "override" as const, fallback: { value: 0, source: "env" as const } };
    expect(resetConfirmationText(override, refusing, t)).toBe(removed);
    // Still refused (the new ceiling under the spend): nothing resumes, nothing is relaunched.
    expect(confirmationText(budget, 8, refusing, t)).not.toContain(three);
  });

  it("says a change of the ceiling that leaves calls allowed relaunches the pipelines waiting, when it knows some", () => {
    // The ceiling not refusing, the brake off: the server relaunches what waits all the same.
    const open = { ...ctx, cost_today_usd: 2, ceiling_refusing: false };
    const two = en.admin.limits.confirmRelaunch.replace("{n}", "2");
    expect(confirmationText(budget, 15, { ...open, relaunchable: 2 }, t))
      .toContain(`${en.admin.limits.budgetAllows} ${two}`);
    expect(confirmationText(budget, 0, { ...open, relaunchable: 2 }, t))
      .toContain(`${en.admin.limits.budgetNoCeiling} ${two}`);
    // Unknown or none: the plain sentence, no alarm over pipelines that are likely not there.
    for (const relaunchable of [null, 0]) {
      expect(confirmationText(budget, 15, { ...open, relaunchable }, t))
        .toBe(`Today's chat spend $2.00. Ceiling of the chat models $10.00 → $15.00 (the embeddings are never capped). ${en.admin.limits.budgetAllows}`);
    }
  });

  it("says the brake still holds the calls when the ceiling is raised under it", () => {
    const braked = { ...ctx, brake_on: true, relaunchable: 3 };
    expect(confirmationText(budget, 15, braked, t)).toContain(en.admin.limits.budgetBrakeHolds);
    expect(confirmationText(budget, 15, braked, t)).not.toContain(en.admin.limits.budgetAllows);
    expect(confirmationText(budget, 0, braked, t)).toContain(en.admin.limits.budgetBrakeHolds);
    // Relaunched at the release, not now.
    expect(confirmationText(budget, 0, braked, t)).not.toContain(en.admin.limits.confirmRelaunch.replace("{n}", "3"));
    expect(confirmationText(budget, 8, braked, t)).toContain(en.admin.limits.budgetRefuses);
  });

  it("says that a switch of provider relaunches the waiting pipelines, when calls are allowed", () => {
    const provider: LimitSetting = { ...budget, name: "LLM_PROVIDER", kind: "choice", value: "openai", unit: "",
                                     choices: ["openai", "anthropic"], min: null, max: null,
                                     fallback: { value: "openai", source: "default" } };
    const allowed = { ...ctx, ceiling_refusing: false, cost_today_usd: 2, relaunchable: 3 };
    const relaunch = en.admin.limits.confirmRelaunch.replace("{n}", "3");
    expect(confirmationText(provider, "anthropic", allowed, t)).toContain(relaunch);
    // Under the ceiling reached, or the brake: nothing is relaunched, nothing said.
    expect(confirmationText(provider, "anthropic", { ...allowed, ceiling_refusing: true }, t)).not.toContain(relaunch);
    expect(confirmationText(provider, "anthropic", { ...allowed, brake_on: true }, t)).not.toContain(relaunch);
    // None waiting, or a count the server could not make: no sentence.
    expect(confirmationText(provider, "anthropic", { ...allowed, relaunchable: 0 }, t))
      .not.toContain(en.admin.limits.confirmRelaunchUnknown);
    expect(confirmationText(provider, "anthropic", { ...allowed, relaunchable: null }, t))
      .not.toContain(en.admin.limits.confirmRelaunchUnknown);
  });

  it("says a reset to a server value equal to the override changes nothing", () => {
    const brake: LimitSetting = { ...budget, name: "OPENAI_PAUSED", kind: "bool", value: false, unit: "",
                                  source: "override", fallback: { value: false, source: "default" }, min: null, max: null };
    const same = resetConfirmationText(brake, ctx, t);
    expect(same).toBe(en.admin.limits.confirmResetSame.replace("{value}", en.admin.limits.off));
    expect(same).not.toContain(en.admin.limits.confirmBrakeOff);
    // A reset that does change the value says what the change does.
    expect(resetConfirmationText({ ...brake, value: true }, { ...ctx, ceiling_refusing: false, relaunchable: 0 }, t))
      .toBe(en.admin.limits.confirmBrakeOff);
    expect(resetConfirmationText({ ...budget, value: 25, source: "override" }, ctx, t)).toContain("$25.00");
  });

  it("says what the brake stops, and that releasing it lets calls through", () => {
    const brake: LimitSetting = { ...budget, name: "OPENAI_PAUSED", kind: "bool", value: false, unit: "",
                                  fallback: { value: false, source: "default" }, min: null, max: null };
    expect(confirmationText(brake, true, ctx, t)).toBe(en.admin.limits.confirmBrakeOn);
    expect(confirmationText({ ...brake, value: true }, false, { ...ctx, ceiling_refusing: false, relaunchable: 0 }, t))
      .toBe(en.admin.limits.confirmBrakeOff);
  });

  it("says the ceiling still holds the calls when the brake is released under it", () => {
    // $10.20 of $10 spent with the brake on: released, the brake lets nothing through, and the
    // confirmation must not promise that calls resume.
    const pulled: LimitSetting = { ...budget, name: "OPENAI_PAUSED", kind: "bool", value: true, unit: "",
                                   fallback: { value: false, source: "default" }, min: null, max: null };
    const held = { ...ctx, cost_today_usd: 10.2, ceiling_refusing: true, brake_on: true, relaunchable: 3 };
    const text = confirmationText(pulled, false, held, t);
    expect(text).toBe(en.admin.limits.confirmBrakeOffCeilingHolds);
    expect(text).not.toContain(en.admin.limits.confirmBrakeOff);
    expect(text).not.toContain(en.admin.limits.confirmRelaunch.replace("{n}", "3"));
    expect(text).toContain("midnight");
    // The reset of an override "on" to a server value "off" says it too.
    expect(resetConfirmationText({ ...pulled, source: "override" }, held, t))
      .toBe(en.admin.limits.confirmBrakeOffCeilingHolds);
    // In French as well: the embeddings resume (the ceiling never caps them), with no promise
    // that the chat calls do.
    expect(fr.admin.limits.confirmBrakeOffCeilingHolds).toContain("les embeddings reprennent immédiatement");
    expect(fr.admin.limits.confirmBrakeOffCeilingHolds).not.toContain("appels de chat reprennent");
    expect(text).toContain("embeddings resume at once");
    expect(text).not.toContain("chat calls resume");
  });

  it("says how many waiting pipelines a release of the brake relaunches, each with its paid steps", () => {
    const pulled: LimitSetting = { ...budget, name: "OPENAI_PAUSED", kind: "bool", value: true, unit: "",
                                   fallback: { value: false, source: "default" }, min: null, max: null };
    const open = { ...ctx, ceiling_refusing: false, brake_on: true };
    const five = confirmationText(pulled, false, { ...open, relaunchable: 5 }, t);
    expect(five).toContain(en.admin.limits.confirmBrakeOff);
    expect(five).toContain(en.admin.limits.confirmRelaunch.replace("{n}", "5"));
    // Nothing waits: the plain sentence; the count unknown: said without it.
    expect(confirmationText(pulled, false, { ...open, relaunchable: 0 }, t)).toBe(en.admin.limits.confirmBrakeOff);
    expect(confirmationText(pulled, false, { ...open, relaunchable: null }, t))
      .toContain(en.admin.limits.confirmRelaunchUnknown);
    // The ceiling still refuses: the release relaunches nothing, and lets no call through.
    expect(confirmationText(pulled, false, { ...open, ceiling_refusing: true, relaunchable: 5 }, t))
      .toBe(en.admin.limits.confirmBrakeOffCeilingHolds);
    // The reset of an override "on" to a server value "off" says it too.
    expect(resetConfirmationText({ ...pulled, source: "override" }, { ...open, relaunchable: 2 }, t))
      .toContain(en.admin.limits.confirmRelaunch.replace("{n}", "2"));
  });

  it("names the setting, the old and new values and when it applies, for the others", () => {
    const workers: LimitSetting = { ...budget, name: "EXTRACTION_WORKERS", kind: "int", value: 4, unit: "workers",
                                    min: 1, max: 16, applies: "next_run" };
    const text = confirmationText(workers, 8, ctx, t);
    expect(text).toContain(en.admin.limits.settings.EXTRACTION_WORKERS.label);
    expect(text).toContain("4 → 8");
    expect(text).toContain(en.admin.limits.applies.next_run);
  });

  it("says that a higher text limit reads again, and pays for, the papers cut below it", () => {
    const maxChars: LimitSetting = { ...budget, name: "EXTRACTION_MAX_CHARS", kind: "int", value: 300000,
                                     unit: "characters", min: 4000, max: 1000000, applies: "next_call" };
    const cut = { ...ctx, extraction_cut: [{ max_chars: 60000, papers: 5 }, { max_chars: 300000, papers: 12 },
                                           { max_chars: 450000, papers: 2 }, { max_chars: 600000, papers: 7 }] };
    // Raised to 600,000: those cut at 300,000 and 450,000 are due again; those cut at 60,000
    // were due already, those at 600,000 are not.
    expect(papersDueAgain(cut, 300000, 600000)).toBe(14);
    const up = confirmationText(maxChars, 600000, cut, t);
    expect(up).toContain("300 000 → 600 000");
    expect(up).toContain(en.admin.limits.confirmMaxCharsReread.replace("{n}", "14").replace("{new}", "600 000"));
    // The count unknown: said without it.
    expect(confirmationText(maxChars, 600000, { ...ctx, extraction_cut: null }, t))
      .toContain(en.admin.limits.confirmMaxCharsRereadUnknown.replace("{new}", "600 000"));
    // No paper cut in between, or the limit lowered: the plain sentence.
    expect(confirmationText(maxChars, 400000, { ...ctx, extraction_cut: [{ max_chars: 60000, papers: 5 }] }, t))
      .not.toContain("paid for");
    expect(papersDueAgain(cut, 300000, 100000)).toBe(0);
    expect(confirmationText(maxChars, 100000, cut, t)).not.toContain("paid for");
  });

  it("names each source of a value", () => {
    expect(t(sourceBadgeKey("override"))).toBe("set here");
    expect(t(sourceBadgeKey("env"))).toBe("server file");
    expect(t(sourceBadgeKey("default"))).toBe("default");
  });
});

describe("the ceiling counts the chat models only (29 October 2026)", () => {
  it("groups the chat roles a ceiling's refusal pauses together, and keeps another pause apart", () => {
    const ceiling = "calls refused: daily OpenAI budget reached ($10.02 of $10.00 today); calls resume at midnight Geneva time";
    const groups = groupRolePauses([
      { role: "bulk", reason: ceiling, until: "2026-10-29T23:00:00+00:00" },
      { role: "chat", reason: ceiling, until: "2026-10-29T23:00:00+00:00" },
      { role: "embedding", reason: "calls refused by the provider (configuration): 404", until: "2026-10-29T10:01:00+00:00" },
      { role: "write", reason: ceiling, until: "2026-10-29T23:00:00+00:00" },
    ]);
    expect(groups.map((g) => g.roles)).toEqual([["bulk", "chat", "write"], ["embedding"]]);
    expect(groups[0].reason).toBe(ceiling);
    // The same reason with another deadline (a longer pause was kept on one role) stays apart.
    expect(groupRolePauses([{ role: "bulk", reason: ceiling, until: "a" }, { role: "chat", reason: ceiling, until: "b" }])
      .map((g) => g.roles)).toEqual([["bulk"], ["chat"]]);
    expect(groupRolePauses(undefined)).toEqual([]);
  });

  it("says in both languages that the ceiling covers the chat models and never the embeddings", () => {
    for (const locale of [en, fr]) {
      const L = locale.admin;
      for (const text of [L.limits.settings.LLM_DAILY_COST_BUDGET_USD.effect, L.limits.confirmBudget,
                          L.spend.embeddingNotCapped, L.pauses.refusingChat]) {
        expect(text).toMatch(/chat/);
        expect(text).toMatch(/embedding/i);
      }
      expect(L.spend.embeddingNotCapped).toContain("{usd}");
      expect(L.spend.rateChat).toMatch(/chat/);
    }
  });
});
