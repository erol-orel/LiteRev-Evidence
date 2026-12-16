import type { ReactNode } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LimitsSection, SettingRow } from "./AdminLimits";
import { AdminMonitor } from "./AdminMonitor";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";
import { choiceLabel, clearAdminKey, providerCost, setAdminKey, type LimitSetting, type LimitsContext,
  type LimitsPayload } from "../lib/adminMonitor";

const L = en.admin.limits;

const PROVIDER: LimitSetting = {
  name: "LLM_PROVIDER", kind: "choice", value: "openai", source: "default", updated_at: null,
  fallback: { value: "openai", source: "default" }, default: "openai", min: null, max: null,
  choices: ["openai", "anthropic"], unit: "", applies: "next_call", effect: "",
};

const MODELS = {
  bulk: { openai: "gpt-5.6-luna", anthropic: "claude-haiku-5-5" },
  write: { openai: "gpt-5.6-luna", anthropic: "claude-opus-5-5" },
  chat: { openai: "gpt-5.6-luna", anthropic: "claude-sonnet-5-5" },
  embedding: { openai: "text-embedding-3-small", anthropic: null },
};

const PRICES = {
  bulk: { openai: { input: 0.2, output: 1.2 },
          anthropic: { input: 0.1, output: 0.5, long_input: 0.5, long_output: 2.5, long_above_tokens: 100000 } },
  write: { openai: { input: 0.2, output: 1.2 }, anthropic: { input: 4, output: 20 } },
  chat: { openai: { input: 0.2, output: 1.2 }, anthropic: { input: 2, output: 10 } },
  embedding: { openai: { input: 0.02, output: 0 }, anthropic: null },
};

function ctx(over: Partial<NonNullable<LimitsContext["provider"]>> = {}): LimitsContext {
  return {
    cost_today_usd: 1, daily_cost_budget_usd: 10, budget_resets_at: "", ceiling_refusing: false, brake_on: false,
    provider: { current: "openai", anthropic_key: true, anthropic_sdk: true, models: MODELS, ...over },
  };
}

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

describe("the provider of the chat calls", () => {
  it("shows each role's model under each provider, and that embeddings stay on OpenAI", () => {
    const context = ctx({ current: "anthropic" });
    const data: LimitsPayload = { settings: [{ ...PROVIDER, value: "anthropic" }], changes: [], context };
    withLang(<LimitsSection data={data} context={context} busyName={null} errors={{}} generalError={null}
      onSave={vi.fn()} onReset={vi.fn()} />);
    const table = screen.getByTestId("provider-models");
    expect(table).toHaveTextContent(L.provider.title);
    const write = within(screen.getByTestId("provider-role-write"));
    expect(write.getByText("claude-opus-5-5").closest("td")).toHaveClass("font-medium");       // in use
    expect(write.getByText("gpt-5.6-luna").closest("td")).not.toHaveClass("font-medium");
    const embedding = within(screen.getByTestId("provider-role-embedding"));
    expect(embedding.getByText("text-embedding-3-small").closest("td")).toHaveClass("font-medium");
    expect(embedding.getByText(L.provider.embeddingsStay)).toBeInTheDocument();
    expect(table).toHaveTextContent(`${L.provider.anthropic} · ${L.provider.inUse}`);
    // No warning when the server can switch.
    expect(screen.queryByText(L.provider.noKey)).toBeNull();
  });

  it("shows the university server: its host, each role's model, the roles it answers, and its fallback", () => {
    const local = { configured: true, host: "llm.example.org", has_key: true, fallback: false, down: true,
                    models: { bulk: "local/gpt-oss-120b", write: null, chat: "local/gpt-oss-120b" }, roles: ["bulk"] };
    const context = ctx({ local });
    const data: LimitsPayload = { settings: [PROVIDER], changes: [], context };
    withLang(<LimitsSection data={data} context={context} busyName={null} errors={{}} generalError={null}
      onSave={vi.fn()} onReset={vi.fn()} />);
    const row = screen.getByTestId("provider-local");
    expect(row).toHaveTextContent(L.provider.localTitle);
    expect(row).toHaveTextContent("llm.example.org");
    expect(row).toHaveTextContent("local/gpt-oss-120b");
    expect(row).toHaveTextContent(L.provider.localNoFallback);
    expect(row).toHaveTextContent(L.provider.localDown);
    expect(row).not.toHaveTextContent(L.provider.localNoKey);
  });

  it("says when no university server is set", () => {
    const local = { configured: false, host: "", has_key: false, fallback: true, down: false,
                    models: { bulk: null, write: null, chat: null }, roles: [] };
    const context = ctx({ local });
    const data: LimitsPayload = { settings: [PROVIDER], changes: [], context };
    withLang(<LimitsSection data={data} context={context} busyName={null} errors={{}} generalError={null}
      onSave={vi.fn()} onReset={vi.fn()} />);
    expect(screen.getByTestId("provider-local")).toHaveTextContent(L.provider.localNone);
  });

  it("names the choices in the interface's words and says what a switch does before it is sent", async () => {
    const onSave = vi.fn();
    withLang(<SettingRow setting={PROVIDER} context={ctx()} busy={false} error={null} onSave={onSave} onReset={vi.fn()} />);
    const select = screen.getByLabelText(L.settings.LLM_PROVIDER.label);
    expect(within(select).getByRole("option", { name: L.choices.LLM_PROVIDER.anthropic })).toBeInTheDocument();
    fireEvent.change(select, { target: { value: "anthropic" } });
    fireEvent.click(screen.getByRole("button", { name: L.save }));
    expect(screen.getByTestId("limit-confirmation"))
      .toHaveTextContent(L.confirmProvider.replace("{provider}", L.choices.LLM_PROVIDER.anthropic));
    expect(onSave).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: L.confirm }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith("LLM_PROVIDER", "anthropic"));
  });

  it("shows each model's price and says what a switch costs before it is sent", () => {
    const context = ctx({ prices: PRICES });
    const data: LimitsPayload = { settings: [PROVIDER], changes: [], context };
    withLang(<LimitsSection data={data} context={context} busyName={null} errors={{}} generalError={null}
      onSave={vi.fn()} onReset={vi.fn()} />);
    const write = within(screen.getByTestId("provider-role-write"));
    expect(write.getByText("$4.00 / $20.00")).toBeInTheDocument();
    expect(write.getByText("$0.20 / $1.20")).toBeInTheDocument();
    expect(within(screen.getByTestId("provider-role-embedding")).getAllByTestId("provider-price")).toHaveLength(1);
    expect(screen.getByText(L.provider.pricesNote)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(L.settings.LLM_PROVIDER.label), { target: { value: "anthropic" } });
    fireEvent.click(screen.getByRole("button", { name: L.save }));
    const role = (r: string, old: string, next: string) => L.confirmProviderPrice
      .replace("{role}", en.admin.pauses.roles[r as keyof typeof en.admin.pauses.roles])
      .replace("{old}", old).replace("{new}", next);
    // Haiku's long-prompt card is said too: a long extraction prompt is billed five times more.
    const haiku = `$0.10 / $0.50, ${L.provider.longPrompt.replace("{price}", "$0.50 / $2.50").replace("{n}", "100")}`;
    expect(within(screen.getByTestId("provider-role-bulk")).getByText(haiku)).toBeInTheDocument();
    const expected = `${L.confirmProvider.replace("{provider}", L.choices.LLM_PROVIDER.anthropic)} `
      + L.confirmProviderPrices.replace("{changes}", [
        role("bulk", "$0.20 / $1.20", haiku),
        role("write", "$0.20 / $1.20", "$4.00 / $20.00"),
        role("chat", "$0.20 / $1.20", "$2.00 / $10.00"),
      ].join("; "));
    expect(screen.getByTestId("limit-confirmation")).toHaveTextContent(expected);
  });

  it("shows the effort and thinking of each Claude model, and that the reasoning effort is OpenAI's", () => {
    const claude_settings = {
      bulk: { effort: "medium", thinking: "off", fallback: false },
      write: { effort: "medium", thinking: "adaptive", fallback: true },
      chat: { effort: "low", thinking: "adaptive", fallback: true },
    };
    const context = ctx({ current: "anthropic", claude_settings });
    const data: LimitsPayload = { settings: [{ ...PROVIDER, value: "anthropic" }], changes: [], context };
    withLang(<LimitsSection data={data} context={context} busyName={null} errors={{}} generalError={null}
      onSave={vi.fn()} onReset={vi.fn()} />);
    const said = (role: string) => within(screen.getByTestId(`provider-role-${role}`)).getByTestId("provider-claude-settings");
    expect(said("bulk")).toHaveTextContent(`${L.provider.claudeEffort.replace("{effort}", "medium")}, ${L.provider.thinkingOff}`);
    expect(said("write")).toHaveTextContent(`${L.provider.claudeEffort.replace("{effort}", "medium")}, ${L.provider.thinkingAdaptive}`);
    expect(said("chat")).toHaveTextContent(`${L.provider.claudeEffort.replace("{effort}", "low")}, ${L.provider.thinkingAdaptive}`);
    expect(within(screen.getByTestId("provider-role-embedding")).queryByTestId("provider-claude-settings")).toBeNull();
    expect(screen.getByTestId("provider-effort-note")).toHaveTextContent(L.provider.effortNote);
    // The row of the reasoning effort says, in both languages, what it does to each provider.
    expect(L.settings.LLM_REASONING_EFFORT.effect).toMatch(/OpenAI: above none/);
    expect(L.settings.LLM_REASONING_EFFORT.effect).toMatch(/Claude: from low to max/);
    expect(fr.admin.limits.settings.LLM_REASONING_EFFORT.effect).toMatch(/OpenAI : au-delà de none/);
    expect(fr.admin.limits.settings.LLM_REASONING_EFFORT.effect).toMatch(/Claude : de low à max/);
  });

  it("says what a change of the reasoning effort does to Claude while it answers", () => {
    const effort: LimitSetting = { ...PROVIDER, name: "LLM_REASONING_EFFORT", value: "none",
      fallback: { value: "none", source: "default" }, default: "none",
      choices: ["none", "low", "medium", "high", "xhigh", "max", "default"] };
    const save = (context: LimitsContext) => {
      const view = withLang(<SettingRow setting={effort} context={context} busy={false} error={null}
        onSave={vi.fn()} onReset={vi.fn()} />);
      fireEvent.change(screen.getByLabelText(L.settings.LLM_REASONING_EFFORT.label), { target: { value: "high" } });
      fireEvent.click(screen.getByRole("button", { name: L.save }));
      const text = screen.getByTestId("limit-confirmation").textContent ?? "";
      view.unmount();
      return text;
    };
    expect(save(ctx({ current: "anthropic" }))).toContain(L.confirmEffortClaude);
    expect(save(ctx({ current: "openai" }))).not.toContain(L.confirmEffortClaude);
  });

  it("names the provider in the interface's words in the history, the reset button and its confirmation", () => {
    const set: LimitSetting = { ...PROVIDER, value: "anthropic", source: "override" };
    const data: LimitsPayload = {
      settings: [set], context: ctx(),
      changes: [{ name: "LLM_PROVIDER", action: "set", old: "openai", new: "anthropic", changed_at: "2026-10-29T10:00:00+00:00" }],
    };
    withLang(<LimitsSection data={data} context={ctx()} busyName={null} errors={{}} generalError={null}
      onSave={vi.fn()} onReset={vi.fn()} />);
    const back = screen.getByRole("button", { name: L.backToServer.replace("{value}", L.choices.LLM_PROVIDER.openai) });
    expect(screen.getByText(L.historySet.replace("{name}", L.settings.LLM_PROVIDER.label)
      .replace("{old}", L.choices.LLM_PROVIDER.openai).replace("{new}", L.choices.LLM_PROVIDER.anthropic))).toBeInTheDocument();
    fireEvent.click(back);
    expect(screen.getByTestId("limit-confirmation")).toHaveTextContent(L.confirmProvider.replace("{provider}", L.choices.LLM_PROVIDER.openai));
  });

  it("says a reset that changes only the source in the same words", () => {
    // The server value is the one in force: the reset changes only the source.
    const set: LimitSetting = { ...PROVIDER, value: "openai", source: "override" };
    withLang(<SettingRow setting={set} context={ctx()} busy={false} error={null} onSave={vi.fn()} onReset={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: L.backToServer.replace("{value}", L.choices.LLM_PROVIDER.openai) }));
    expect(screen.getByTestId("limit-confirmation"))
      .toHaveTextContent(L.confirmResetSame.replace("{value}", L.choices.LLM_PROVIDER.openai));
  });

  it("shows the server's refusal in place, and says why Claude cannot be chosen", () => {
    const context = ctx({ anthropic_key: false });
    const data: LimitsPayload = { settings: [PROVIDER], changes: [], context };
    withLang(<LimitsSection data={data} context={context} busyName={null}
      errors={{ LLM_PROVIDER: "ANTHROPIC_API_KEY is not set on the server" }} generalError={null}
      onSave={vi.fn()} onReset={vi.fn()} />);
    const row = screen.getByTestId("setting-LLM_PROVIDER");
    expect(within(row).getByText("ANTHROPIC_API_KEY is not set on the server")).toBeInTheDocument();
    expect(screen.getByText(L.provider.noKey)).toBeInTheDocument();
  });

  it("says the missing package when the key is there", () => {
    const context = ctx({ anthropic_sdk: false });
    withLang(<LimitsSection data={{ settings: [PROVIDER], changes: [], context }} context={context} busyName={null}
      errors={{}} generalError={null} onSave={vi.fn()} onReset={vi.fn()} />);
    expect(screen.getByText(L.provider.noSdk)).toBeInTheDocument();
    expect(screen.queryByText(L.provider.noKey)).toBeNull();
  });

  it("labels a choice the locales do not name by its value, in both languages", () => {
    const t = (k: string) => k;                                    // a translator that knows nothing
    expect(choiceLabel("LLM_REASONING_EFFORT", "high", t)).toBe("high");
    expect(fr.admin.limits.choices.LLM_PROVIDER.anthropic).toBe(en.admin.limits.choices.LLM_PROVIDER.anthropic);
    expect(fr.admin.spend.byProvider.includes("{openai}") && fr.admin.spend.byProvider.includes("{anthropic}")).toBe(true);
  });
});

describe("the monitor's spend per provider", () => {
  it("sums nothing it was not given", () => {
    expect(providerCost({ by_provider: [{ provider: "anthropic", cost_today_usd: 0.3, calls: 2 }] }, "openai")).toBe(0);
    expect(providerCost({}, "anthropic")).toBe(0);
  });

  it("shows today's spend of each provider under the one ceiling", async () => {
    setAdminKey("a".repeat(64));
    const payload = {
      generated_at: "2026-10-29T10:00:00+00:00",
      spend: { cost_today_usd: 1.5, daily_cost_budget_usd: 10, budget_source: "env", share_used: 0.15,
               budget_resets_at: "2026-10-29T23:00:00+00:00", budget_timezone: "Europe/Zurich",
               cost_last_15m_usd: 0.1, cost_last_hour_usd: 0.4, hourly_rate_usd: 0.4, ceiling_reached_at: null,
               calls_last_5m: 3, by_purpose: [], provider: "anthropic",
               by_provider: [{ provider: "openai", cost_today_usd: 1.2, calls: 40 },
                             { provider: "anthropic", cost_today_usd: 0.3, calls: 5 }] },
      pauses: { openai_pause: null, ceiling_refusing: false, brake_on: false, calls_allowed: true, refusal: null },
      processes: { count: 0, items: [], worker: null, budget_waiting: [], interrupted: [] },
      system: {},
    };
    window.location.hash = "#admin";
    vi.stubGlobal("fetch", vi.fn((url: string) => Promise.resolve(url.endsWith("/admin/monitor")
      ? { ok: true, status: 200, json: async () => payload }
      : { ok: false, status: 503, json: async () => ({ detail: "later" }) })));
    withLang(<AdminMonitor />);
    expect(await screen.findByTestId("spend-by-provider"))
      .toHaveTextContent(en.admin.spend.byProvider.replace("{openai}", "$1.20").replace("{anthropic}", "$0.30"));
  });
});
