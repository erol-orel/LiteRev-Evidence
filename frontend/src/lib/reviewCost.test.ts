import { describe, expect, it } from "vitest";
import type { CallPrices, ScenarioOutput } from "./api";
import { asksBeforeSpending, CONFIRM_ABOVE_USD, sumUsd } from "./costs";
import { reviewCost } from "./reviewCost";

const price = (usd: number | null) => ({ usd, model: "m", basis: "measured" });
const PRICES = {
  window_days: 30,
  kinds: {
    pico: price(0.001), extraction: price(0.01), concepts: price(0.004), brief: price(0.05),
    cluster_summary: price(0.002), variables: price(0.03), actions: price(0.02), template_extraction: price(0.02),
  },
} as unknown as CallPrices;

const out = (key: string, o: Partial<ScenarioOutput>): ScenarioOutput =>
  ({ key, name: key, shape: "coverage", state: "partial", n: null, of: null, n_done: null, generated_at: null,
     why: null, cost: "one_pass", stage: "", tab: "", needs: null, rebuild: null, ...o }) as ScenarioOutput;

describe("the confirmation of a paid action", () => {
  it("asks from one dollar up, and runs at once below", () => {
    expect(asksBeforeSpending(0.42, true)).toBe(false);
    expect(asksBeforeSpending(CONFIRM_ABOVE_USD - 0.01, true)).toBe(false);
    expect(asksBeforeSpending(CONFIRM_ABOVE_USD, false)).toBe(true);
    expect(asksBeforeSpending(12, false)).toBe(true);
  });

  it("keeps the question of an action that asked when its cost is unknown, and adds none", () => {
    expect(asksBeforeSpending(null, true)).toBe(true);
    expect(asksBeforeSpending(null, false)).toBe(false);
  });

  it("sums the calls of several kinds, and knows no sum with a price missing", () => {
    expect(sumUsd(PRICES, [{ kind: "extraction", calls: 100 }, { kind: "brief", calls: 1 }])).toBeCloseTo(1.05);
    expect(sumUsd(PRICES, [{ kind: "extraction", calls: 0 }])).toBe(0);
    expect(sumUsd(PRICES, [{ kind: "assistant", calls: 1 }])).toBeNull();
    expect(sumUsd(null, [{ kind: "extraction", calls: 1 }])).toBeNull();
  });
});

describe("the cost of a review, said once", () => {
  const outputs = [
    out("pico", { of: 200, n: 200, n_done: 200, state: "ready" }),
    out("extraction", { of: 200, n: 50, n_done: 50 }),
    out("concepts", { of: 200, n: 200, n_done: 200, state: "ready" }),
    out("fulltext", { of: 200, n: 120, cost: "free" }),
    out("epi_params", { of: 200, n: 0 }),
    out("brief_report", { shape: "artefact", state: "missing", cost: "one_call" }),
    out("clustering", { shape: "artefact", state: "ready", cost: "one_call" }),
    out("variables", { shape: "artefact", state: "not_applicable", cost: "one_call" }),
  ];

  it("prices every paid output from nothing, and what is left: the papers unread and the brief", () => {
    const c = reviewCost(outputs, PRICES)!;
    // 200 cards 0.20, 200 extractions 2.00, 25 concept calls 0.10, the brief 0.05, ten summaries 0.02.
    expect(c.total).toBeCloseTo(2.37);
    // 150 extractions 1.50 and the brief 0.05.
    expect(c.left).toBeCloseTo(1.55);
  });

  it("leaves out the free outputs, those that do not apply and the parameters read on demand", () => {
    const c = reviewCost([out("fulltext", { of: 10, n: 0, cost: "free" }), out("epi_params", { of: 10, n: 0 }),
      out("variables", { shape: "artefact", state: "not_applicable" })], PRICES);
    expect(c).toBeNull();
  });

  it("says nothing rather than a wrong figure when a price is unknown", () => {
    const missing = { ...PRICES, kinds: { ...PRICES.kinds, extraction: price(null) } } as unknown as CallPrices;
    expect(reviewCost(outputs, missing)).toBeNull();
    expect(reviewCost(outputs, null)).toBeNull();
  });
});
