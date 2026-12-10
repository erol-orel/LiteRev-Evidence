import { act, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { NextAction } from "../components/scenario/steps/NextAction";
import { forgetKeyAccess, primeKeyAccess } from "./access";
import type { CallPrices } from "./api";
import { forgetCallPrices } from "./costs";
import { useSpendConfirm } from "./spendConfirm";

// Lot D (10 December 2026): a paid action asks before it starts only from one dollar up, with
// its estimated cost in its question; below, it runs at once. The review says its own cost once,
// under its next action. The same day: to the master key only, LiteRev being free for a user key.

const PRICES = {
  window_days: 30,
  kinds: {
    extraction: { usd: 0.01, model: "m", basis: "measured" },
    epi_parameters: { usd: 0.02, model: "m", basis: "measured" },
  },
} as unknown as CallPrices;

const wrapper = ({ children }: { children: React.ReactNode }) => <LanguageProvider>{children}</LanguageProvider>;

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("literev-lang", "en");
  forgetKeyAccess();
  forgetCallPrices(PRICES);
});
afterEach(() => {
  forgetCallPrices();
  vi.restoreAllMocks();
});

describe("useSpendConfirm", () => {
  it("runs a cheap action at once, its question unasked", () => {
    act(() => primeKeyAccess("user"));
    const ask = vi.spyOn(window, "confirm").mockReturnValue(false);
    const { result } = renderHook(() => useSpendConfirm(), { wrapper });
    expect(result.current([{ kind: "extraction", calls: 40 }], "Read 40 papers?")).toBe(true);
    expect(result.current([{ kind: "epi_parameters", calls: 12 }])).toBe(true);
    expect(ask).not.toHaveBeenCalled();
  });

  it("asks from one dollar up, with the cost after the action's own question", () => {
    act(() => primeKeyAccess("master"));
    const ask = vi.spyOn(window, "confirm").mockReturnValue(false);
    const { result } = renderHook(() => useSpendConfirm(), { wrapper });
    expect(result.current([{ kind: "extraction", calls: 380 }], "Read 380 papers?")).toBe(false);
    expect(ask).toHaveBeenLastCalledWith(`Read 380 papers?\n\n${en.costs.confirmAbout.replace("{usd}", "$3.80")}`);
    ask.mockReturnValue(true);
    expect(result.current([{ kind: "epi_parameters", calls: 60 }])).toBe(true);
    expect(ask).toHaveBeenLastCalledWith(en.costs.confirmGeneric.replace("{usd}", "$1.20"));
  });

  it("takes an amount the server estimated", () => {
    act(() => primeKeyAccess("master"));
    const ask = vi.spyOn(window, "confirm").mockReturnValue(true);
    const { result } = renderHook(() => useSpendConfirm(), { wrapper });
    expect(result.current(0.3, "Read again?")).toBe(true);
    expect(ask).not.toHaveBeenCalled();
    expect(result.current(2.5, "Read again?")).toBe(true);
    expect(ask).toHaveBeenCalledTimes(1);
  });

  it("never asks a user key, whatever the action costs: LiteRev is free for it", () => {
    act(() => primeKeyAccess("user"));
    const ask = vi.spyOn(window, "confirm").mockReturnValue(false);
    const { result } = renderHook(() => useSpendConfirm(), { wrapper });
    expect(result.current([{ kind: "extraction", calls: 380 }], "Read 380 papers?")).toBe(true);
    expect(result.current(25, "Read again?")).toBe(true);
    expect(result.current(null, "Read again?")).toBe(true);
    expect(ask).not.toHaveBeenCalled();
  });

  it("asks the question of an action that asked, as before, when no price is known", () => {
    forgetCallPrices();
    act(() => primeKeyAccess("master"));
    const ask = vi.spyOn(window, "confirm").mockReturnValue(true);
    const { result } = renderHook(() => useSpendConfirm(), { wrapper });
    expect(result.current([{ kind: "extraction", calls: 4 }], "Read 4 papers?")).toBe(true);
    expect(ask).toHaveBeenLastCalledWith("Read 4 papers?");
    expect(result.current([{ kind: "epi_parameters", calls: 4 }])).toBe(true);
    expect(ask).toHaveBeenCalledTimes(1);
  });
});

describe("the review's cost under its next action", () => {
  it("says the whole and what is left, and when confirmation is asked", () => {
    render(<LanguageProvider><NextAction todos={[]} onPlace={() => undefined} cost={{ total: 2.37, left: 1.55 }} /></LanguageProvider>);
    const line = screen.getByTestId("review-cost");
    expect(line.textContent).toBe(en.scenarioDetail.next.cost.left.replace("{total}", "$2.37").replace("{left}", "$1.55"));
    expect(line.getAttribute("title")).toBe(en.scenarioDetail.next.cost.hint.replace("{limit}", "$1.00"));
  });

  it("says one figure when nothing is spent yet, or everything", () => {
    const { rerender } = render(<LanguageProvider><NextAction todos={[]} onPlace={() => undefined} cost={{ total: 2.37, left: 2.37 }} /></LanguageProvider>);
    expect(screen.getByTestId("review-cost").textContent).toBe(en.scenarioDetail.next.cost.total.replace("{total}", "$2.37"));
    rerender(<LanguageProvider><NextAction todos={[]} onPlace={() => undefined} cost={{ total: 2.37, left: 0 }} /></LanguageProvider>);
    expect(screen.getByTestId("review-cost").textContent).toBe(en.scenarioDetail.next.cost.spent.replace("{total}", "$2.37"));
    rerender(<LanguageProvider><NextAction todos={[]} onPlace={() => undefined} cost={null} /></LanguageProvider>);
    expect(screen.queryByTestId("review-cost")).toBeNull();
  });
});
