import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { forgetKeyAccess, primeKeyAccess } from "../lib/access";
import type { CallPrices } from "../lib/api";
import { estimateUsd, forgetCallPrices, formatUsdEstimate } from "../lib/costs";
import { forgetExpertChoice, setExpertMode } from "../lib/expertMode";
import { CostHint } from "./CostHint";

// Nothing paid without its cost first (delivery 2, 13 November 2026): beside each button that
// calls a model, the calls it makes times what one such call costs on the model in force,
// measured over 30 days (api/costs.py). For a key that tries delivery 2, like the seven steps,
// in the expert mode: outside it the review says its cost once (Lot D, 10 December 2026). To the
// master key only, the same day: LiteRev is free for a user key.

const PRICES: CallPrices = {
  provider: "openai", window_days: 30,
  kinds: {
    extraction: { usd: 0.0061, basis: "measured", calls_measured: 862, model: "gpt-5.6-luna", role: "bulk" },
    brief: { usd: 0.21, basis: "typical", calls_measured: 3, model: "gpt-5.6-luna", role: "write" },
    actions: { usd: 0.02, basis: "measured", calls_measured: 86, model: "gpt-5.6-luna", role: "write" },
    variables: { usd: null, basis: "typical", calls_measured: 0, model: "mystery-model", role: "write" },
  },
};

function wrap(ui: React.ReactNode) {
  localStorage.setItem("literev-lang", "en");
  return render(<LanguageProvider>{ui}</LanguageProvider>);
}

beforeEach(() => {
  forgetKeyAccess();
  forgetCallPrices(PRICES);
  localStorage.clear();
  forgetExpertChoice();
});
afterEach(() => {
  forgetCallPrices();
  vi.unstubAllGlobals();
});

describe("the estimate", () => {
  it("is the calls times the price of one, with no false precision", () => {
    expect(estimateUsd(PRICES, "extraction", 380)).toBeCloseTo(2.318, 3);
    expect(estimateUsd(PRICES, "extraction", 0)).toBeNull();
    expect(estimateUsd(PRICES, "variables", 1)).toBeNull();
    expect(estimateUsd(PRICES, "concepts", 4)).toBeNull();
    expect(estimateUsd(null, "extraction", 4)).toBeNull();
    expect(formatUsdEstimate(0.004)).toBe("< $0.01");
    expect(formatUsdEstimate(2.318)).toBe("$2.32");
    expect(formatUsdEstimate(42.26)).toBe("$42.3");
    expect(formatUsdEstimate(1234.5)).toBe("$1,235");
  });
});

describe("CostHint", () => {
  it("shows the cost beside the button for a key that tries delivery 2, and says how it was priced", () => {
    act(() => primeKeyAccess("master", ["review_steps"]));
    wrap(<CostHint kind="extraction" calls={380} />);
    const hint = screen.getByTestId("cost-hint");
    expect(hint.textContent).toBe(en.costs.about.replace("{usd}", "$2.32"));
    expect(hint.getAttribute("title")).toBe(en.costs.titleMeasured
      .replace("{calls}", "380").replace("{each}", "< $0.01").replace("{model}", "gpt-5.6-luna").replace("{days}", "30"));
  });

  it("adds the calls of several kinds, and says typical when one of them was not measured", () => {
    act(() => primeKeyAccess("master", ["review_steps"]));
    wrap(<CostHint parts={[{ kind: "brief", calls: 1 }, { kind: "actions", calls: 1 }]} />);
    const hint = screen.getByTestId("cost-hint");
    expect(hint.textContent).toBe(en.costs.about.replace("{usd}", "$0.23"));
    expect(hint.getAttribute("title")).toContain("typical call");
  });

  it("shows nothing when nothing would be called, a price is unknown, or the key has no seven steps", () => {
    act(() => primeKeyAccess("master", ["review_steps"]));
    const { rerender } = wrap(<CostHint kind="extraction" calls={0} />);
    expect(screen.queryByTestId("cost-hint")).toBeNull();
    rerender(<LanguageProvider><CostHint parts={[{ kind: "brief", calls: 1 }, { kind: "variables", calls: 1 }]} /></LanguageProvider>);
    expect(screen.queryByTestId("cost-hint")).toBeNull();
    act(() => primeKeyAccess("read_only"));
    rerender(<LanguageProvider><CostHint kind="extraction" calls={10} /></LanguageProvider>);
    expect(screen.queryByTestId("cost-hint")).toBeNull();
  });

  it("shows the price to the master key in the expert mode only: outside it the review says its cost once", async () => {
    act(() => primeKeyAccess("master", ["review_steps"]));
    act(() => setExpertMode(false));
    const { rerender } = wrap(<CostHint kind="extraction" calls={10} />);
    expect(screen.queryByTestId("cost-hint")).toBeNull();
    act(() => setExpertMode(true));
    rerender(<LanguageProvider><CostHint kind="extraction" calls={10} /></LanguageProvider>);
    expect(await screen.findByTestId("cost-hint")).toBeTruthy();
  });

  it("never shows a price to a user key, expert mode or not: LiteRev is free for it", () => {
    act(() => primeKeyAccess("user"));
    act(() => setExpertMode(true));
    wrap(<CostHint kind="extraction" calls={10} />);
    expect(screen.queryByTestId("cost-hint")).toBeNull();
  });

  it("asks the server for the prices only for a key that sees them", async () => {
    forgetCallPrices();
    const fetchMock = vi.fn(async () => ({ ok: true, status: 200, json: async () => PRICES,
                                          text: async () => "", headers: new Headers() }) as unknown as Response);
    vi.stubGlobal("fetch", fetchMock);
    act(() => primeKeyAccess("read_only"));
    const { rerender } = wrap(<CostHint kind="extraction" calls={10} />);
    expect(fetchMock).not.toHaveBeenCalled();
    act(() => primeKeyAccess("master", ["review_steps"]));
    rerender(<LanguageProvider><CostHint kind="extraction" calls={10} /></LanguageProvider>);
    expect(await screen.findByTestId("cost-hint")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String((fetchMock.mock.calls[0] as unknown[])[0])).toMatch(/\/costs\/per-call$/);
  });
});
