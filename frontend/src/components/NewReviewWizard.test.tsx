import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import type { CallPrices, SearchEstimate, SearchStrategy } from "../lib/api";
import { forgetKeyAccess, primeKeyAccess } from "../lib/access";
import { forgetCallPrices } from "../lib/costs";
import { durationText, LARGE_VOLUME, WIDE_FROM, parseYear, questionIsUsable, readingPlan, reviewCostUsd } from "../lib/newReview";
import { NewReviewWizard } from "./NewReviewWizard";

// Lot B of the walk-through (9 December 2026): a review is created in three screens, the
// question and the strategy LiteRev proposes for it, the criteria, then a summary with the
// expected volume, duration and cost before « Lancer ». The cost to the master key only: LiteRev
// is free for a user key (10 December 2026).

const { fetchSearchStrategy, estimateSearch, fetchWidestTerms } = vi.hoisted(() => ({
  fetchWidestTerms: vi.fn(),
  fetchSearchStrategy: vi.fn(),
  estimateSearch: vi.fn(),
}));
vi.mock("../lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/api")>()),
  fetchSearchStrategy,
  estimateSearch,
  fetchWidestTerms,
}));

const N = en.newReview;
const QUESTION = "Does measles vaccination reduce child hospitalisations?";
const STRATEGY: SearchStrategy = {
  general: '("measles vaccine" OR MMR) AND (hospitalization OR hospitalisation) AND child*',
  pubmed: '("Measles Vaccine"[Mesh] OR MMR[tiab]) AND hospitali*[tiab]',
  explanation: "Vaccine, outcome and population.",
  synonyms: [],
  input_kind: "natural",
};
const ESTIMATE: SearchEstimate = {
  pubmed: 1200, pubmed_error: null, per_source: 2000, budget_s: 600,
  relevant: { low: 280, high: 1200, complete: true }, read_per_minute: 14, auto_read_max: 1500,
};
const PRICES: CallPrices = {
  provider: "openai", window_days: 60,
  kinds: {
    pico: { usd: 0.001, basis: "measured", calls_measured: 5000, model: "m", role: "bulk" },
    concepts: { usd: 0.004, basis: "measured", calls_measured: 500, model: "m", role: "bulk" },
    cluster_summary: { usd: 0.01, basis: "measured", calls_measured: 50, model: "m", role: "write" },
    brief: { usd: 0.2, basis: "typical", calls_measured: 3, model: "m", role: "write" },
    variables: { usd: 0.05, basis: "typical", calls_measured: 3, model: "m", role: "write" },
    actions: { usd: 0.02, basis: "measured", calls_measured: 80, model: "m", role: "write" },
  },
};

function wrap(ui: React.ReactNode) {
  localStorage.setItem("literev-lang", "en");
  return render(<LanguageProvider>{ui}</LanguageProvider>);
}

async function toStrategy() {
  fireEvent.change(screen.getByLabelText(N.questionLabel), { target: { value: QUESTION } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.propose })); });
  await screen.findByLabelText(N.strategyLabel);
}

beforeEach(() => {
  fetchSearchStrategy.mockReset();
  estimateSearch.mockReset();
  fetchWidestTerms.mockReset();
  fetchWidestTerms.mockResolvedValue({ total: null, terms: [], skipped: false, failed: false });
  forgetCallPrices(PRICES);
  localStorage.clear();
  primeKeyAccess("master");
});
afterEach(() => { forgetCallPrices(); forgetKeyAccess(); });

describe("the arithmetic of the summary", () => {
  it("wants a sentence and a plausible year", () => {
    expect(questionIsUsable("measles")).toBe(false);
    expect(questionIsUsable("measles vaccine")).toBe(false);
    expect(questionIsUsable(QUESTION)).toBe(true);
    expect(parseYear("")).toBeNull();
    expect(parseYear("15")).toBeNull();
    expect(parseYear("1700")).toBeNull();
    expect(parseYear(" 2015 ")).toBe(2015);
    expect(parseYear(String(new Date().getFullYear() + 2))).toBeNull();
  });

  it("reads by itself up to the server's ceiling, and waits for a threshold above it", () => {
    const with_ = (low: number, high: number) => readingPlan({ ...ESTIMATE, relevant: { low, high, complete: true } });
    expect(readingPlan(null)).toBeNull();
    expect(readingPlan({ ...ESTIMATE, relevant: null })).toBeNull();
    expect(with_(280, 1200)).toEqual({ low: 280, high: 1200, capped: false, waits: false });
    expect(with_(280, 9000)).toEqual({ low: 280, high: 1500, capped: true, waits: false });
    expect(with_(1600, 9000)?.waits).toBe(true);
    expect(readingPlan({ ...ESTIMATE, auto_read_max: 0 })?.waits).toBe(true);
  });

  it("says a duration in minutes, then in hours", () => {
    expect(durationText(0.2, "en")).toBe("1 min");
    expect(durationText(20, "en")).toBe("20 min");
    expect(durationText(107, "en")).toBe("2 h");
    expect(durationText(150, "fr")).toBe("2,5 h");
  });

  it("prices one reading per article, the concepts in batches of eight, and the syntheses", () => {
    // 1200 x 0.001 + 150 x 0.004 + 10 x 0.01 + 0.2 + 0.05 + 0.02
    expect(reviewCostUsd(PRICES, 1200)).toBeCloseTo(1.2 + 0.6 + 0.1 + 0.27, 6);
    expect(reviewCostUsd(PRICES, 0)).toBeNull();
    expect(reviewCostUsd({ ...PRICES, kinds: { ...PRICES.kinds, pico: { ...PRICES.kinds.pico!, usd: null } } }, 10)).toBeNull();
  });
});

describe("NewReviewWizard", () => {
  it("asks for a sentence before proposing anything", async () => {
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={async () => {}} />);
    fireEvent.change(screen.getByLabelText(N.questionLabel), { target: { value: "measles" } });
    fireEvent.click(screen.getByRole("button", { name: N.propose }));
    expect(screen.getByRole("alert").textContent).toBe(N.questionTooShort);
    expect(fetchSearchStrategy).not.toHaveBeenCalled();
  });

  it("goes from the question to the summary and hands over the question, the strategy and the criteria", async () => {
    fetchSearchStrategy.mockResolvedValue(STRATEGY);
    estimateSearch.mockResolvedValue(ESTIMATE);
    const onLaunch = vi.fn(async () => {});
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={onLaunch} />);
    expect(screen.getByRole("dialog").textContent).toContain(N.stepOf.replace("{n}", "1"));
    await toStrategy();
    expect((screen.getByLabelText(N.strategyLabel) as HTMLTextAreaElement).value).toBe(STRATEGY.general);
    expect(fetchSearchStrategy).toHaveBeenCalledWith(QUESTION);

    // The strategy kept as proposed: no second call.
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    expect(fetchSearchStrategy).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("dialog").textContent).toContain(N.stepOf.replace("{n}", "2"));

    fireEvent.change(screen.getByLabelText(N.yearFrom), { target: { value: "2020" } });
    fireEvent.change(screen.getByLabelText(N.yearTo), { target: { value: "2015" } });
    fireEvent.click(screen.getByLabelText(N.languages.fr));
    fireEvent.click(screen.getByLabelText(N.languages.en));
    fireEvent.click(screen.getByLabelText(N.designs.rct));
    fireEvent.click(screen.getByLabelText(N.excludePreprints));
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });

    // The bounds typed upside down are read the right way round, for the count as for the review.
    await screen.findByText(N.volumePubmed.replace("{n}", "1,200"));
    expect(estimateSearch).toHaveBeenCalledWith(expect.objectContaining({
      general: STRATEGY.general, pubmed: STRATEGY.pubmed, input_kind: "natural",
      year_min: 2015, year_max: 2020, exclude_preprints: true,
    }), expect.anything());
    expect(screen.getByText(N.durationSearch.replace("{minutes}", "10"))).toBeTruthy();
    expect(screen.getByText(N.volumeRelevant.replace("{low}", "280").replace("{high}", "1,200"))).toBeTruthy();
    expect(screen.getByText(N.durationReading.replace("{low}", "20 min").replace("{high}", "86 min"))).toBeTruthy();
    // 280 x 0.001 + 35 x 0.004 + 0.37, then 1200 articles.
    expect(screen.getByText(N.costLine.replace("{low}", "$0.79").replace("{high}", "$2.17"))).toBeTruthy();
    // The criteria are said in a line, in the order of the lists.
    expect(screen.getByText(`${N.periodBetween.replace("{from}", "2015").replace("{to}", "2020")} · ${N.languages.en}, ${N.languages.fr} · ${N.designs.rct}`)).toBeTruthy();

    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.launch })); });
    expect(onLaunch).toHaveBeenCalledWith({
      question: QUESTION,
      strategy: STRATEGY,
      eligibility: { year_min: 2015, year_max: 2020, languages: ["en", "fr"], study_designs: ["rct"] },
      excludePreprints: true, includeLibrary: false, epmcFullText: false,
    });
  });

  it("offers the library and the full texts, unticked, and hands over the choice", async () => {
    fetchSearchStrategy.mockResolvedValue(STRATEGY);
    estimateSearch.mockResolvedValue(ESTIMATE);
    const onLaunch = vi.fn(async () => {});
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={onLaunch} />);
    await toStrategy();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    const library = screen.getByLabelText(N.includeLibrary) as HTMLInputElement;
    const fullText = screen.getByLabelText(N.epmcFullText) as HTMLInputElement;
    expect([library.checked, fullText.checked]).toEqual([false, false]);
    expect(screen.getByText(N.includeLibraryHint)).toBeTruthy();
    fireEvent.click(library);
    fireEvent.click(fullText);
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    expect(estimateSearch).toHaveBeenCalledWith(expect.objectContaining({ europepmc_full_text: true }), expect.anything());
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.launch })); });
    expect(onLaunch).toHaveBeenCalledWith(expect.objectContaining({ includeLibrary: true, epmcFullText: true }));
  });

  it("shows each database's total, and names the terms that widen a large search", async () => {
    fetchSearchStrategy.mockResolvedValue(STRATEGY);
    estimateSearch.mockResolvedValue({
      ...ESTIMATE,
      others: [
        { source: "EuropePMC", count: WIDE_FROM + 1, reason: null },
        { source: "Preprints", count: null, reason: "failed" },
        { source: "OpenAlex", count: null, reason: "parts" },
      ],
    });
    fetchWidestTerms.mockResolvedValue({ total: 9000, terms: [{ term: "child*", only: 7000 }], skipped: false, failed: false });
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={async () => {}} />);
    await toStrategy();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await screen.findByText(N.widestTitle);
    const totals = screen.getByRole("list", { name: N.volumeBySource }).textContent ?? "";
    expect(totals).toContain((WIDE_FROM + 1).toLocaleString("en"));
    expect(totals).toContain(N.volumeNoAnswer);
    expect(totals).toContain(N.volumeInParts);
    expect(screen.getByText("child*")).toBeTruthy();
  });

  it("says a strategy was rewritten because it found almost nothing", async () => {
    fetchSearchStrategy.mockResolvedValue({ ...STRATEGY, broadened: { before: 0, after: 640 } });
    estimateSearch.mockResolvedValue(ESTIMATE);
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={async () => {}} />);
    await toStrategy();
    expect(await screen.findByText(N.broadened.replace("{before}", "0").replace("{after}", "640"))).toBeTruthy();
  });

  it("does not ask what widens a small search", async () => {
    fetchSearchStrategy.mockResolvedValue(STRATEGY);
    estimateSearch.mockResolvedValue(ESTIMATE);
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={async () => {}} />);
    await toStrategy();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await screen.findByText(N.volumePubmed.replace("{n}", "1,200"));
    expect(fetchWidestTerms).not.toHaveBeenCalled();
  });

  it("checks a strategy the reviewer edited, and proposes a correction rather than applying it", async () => {
    const edited = '("measles vaccine" OR MMR AND hospitali*';
    fetchSearchStrategy.mockResolvedValueOnce(STRATEGY).mockResolvedValueOnce({
      general: edited, pubmed: edited, explanation: "", synonyms: [], input_kind: "boolean",
      entered_query: edited, proposed_query: '("measles vaccine" OR MMR) AND hospitali*',
      proposal_reason: "An opening parenthesis is not closed.",
    });
    estimateSearch.mockResolvedValue(ESTIMATE);
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={async () => {}} />);
    await toStrategy();
    fireEvent.change(screen.getByLabelText(N.strategyLabel), { target: { value: edited } });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    expect(fetchSearchStrategy).toHaveBeenLastCalledWith(edited);
    expect(screen.getByText(N.proposalTitle.replace("{reason}", "An opening parenthesis is not closed."))).toBeTruthy();
    expect(screen.getByRole("dialog").textContent).toContain(N.stepOf.replace("{n}", "1"));
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.proposalAccept })); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await waitFor(() => expect(estimateSearch).toHaveBeenCalledWith(expect.objectContaining({
      general: '("measles vaccine" OR MMR) AND hospitali*', input_kind: "boolean",
    }), expect.anything()));
  });

  it("sends the PubMed variant the reviewer wrote, and says it is theirs", async () => {
    fetchSearchStrategy.mockResolvedValue(STRATEGY);
    estimateSearch.mockResolvedValue(ESTIMATE);
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={async () => {}} />);
    await toStrategy();
    expect((screen.getByLabelText(N.pubmedLabel) as HTMLTextAreaElement).value).toBe(STRATEGY.pubmed);
    fireEvent.change(screen.getByLabelText(N.pubmedLabel), { target: { value: "measles[mh]" } });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await waitFor(() => expect(estimateSearch).toHaveBeenCalledWith(expect.objectContaining({
      general: STRATEGY.general, pubmed: "measles[mh]", pubmed_by: "reviewer",
    }), expect.anything()));
  });

  it("drops the proposed PubMed variant when the strategy it said is changed", async () => {
    fetchSearchStrategy.mockResolvedValue(STRATEGY);
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={async () => {}} />);
    await toStrategy();
    fireEvent.change(screen.getByLabelText(N.strategyLabel), { target: { value: "rubella AND child*" } });
    expect((screen.getByLabelText(N.pubmedLabel) as HTMLTextAreaElement).value).toBe("");
    fireEvent.change(screen.getByLabelText(N.strategyLabel), { target: { value: STRATEGY.general } });
    expect((screen.getByLabelText(N.pubmedLabel) as HTMLTextAreaElement).value).toBe(STRATEGY.pubmed);
  });

  it("says a question is too large, or finds nothing, before launching", async () => {
    fetchSearchStrategy.mockResolvedValue(STRATEGY);
    estimateSearch.mockResolvedValueOnce({
      ...ESTIMATE, pubmed: LARGE_VOLUME + 1, relevant: { low: 1600, high: 9000, complete: false },
    });
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={async () => {}} />);
    await toStrategy();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await screen.findByText(N.volumeLarge);
    // Too many to be read without asking: no duration, and what reading the ceiling costs.
    expect(screen.getByText(N.readingWaits.replace("{max}", "1,500"))).toBeTruthy();
    expect(screen.getByText(N.costWaits.replace("{max}", "1,500").replace("{usd}", "$2.62"))).toBeTruthy();
    expect(screen.getByText(N.volumeRelevantPartial)).toBeTruthy();
    estimateSearch.mockResolvedValueOnce({ ...ESTIMATE, pubmed: 0, relevant: null });
    fireEvent.click(screen.getByRole("button", { name: N.back }));
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await screen.findByText(N.volumeNone);
    expect(screen.getByText(N.costUnknown)).toBeTruthy();
  });

  it("shows a user key the volume and the duration, never a cost: LiteRev is free for it", async () => {
    act(() => primeKeyAccess("user"));
    fetchSearchStrategy.mockResolvedValue(STRATEGY);
    estimateSearch.mockResolvedValue(ESTIMATE);
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={async () => {}} />);
    await toStrategy();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await screen.findByText(N.volumePubmed.replace("{n}", "1,200"));
    expect(screen.getByText(N.durationSearch.replace("{minutes}", "10"))).toBeTruthy();
    expect(screen.queryByText(N.costTitle)).toBeNull();
    expect(screen.queryByTestId("new-review-cost")).toBeNull();
  });

  it("goes on with the question as typed when no strategy could be written", async () => {
    fetchSearchStrategy.mockRejectedValue(new Error("model unavailable"));
    estimateSearch.mockResolvedValue({ ...ESTIMATE, pubmed: null, pubmed_error: "PubMed did not answer.", relevant: null });
    const onLaunch = vi.fn(async () => {});
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={onLaunch} />);
    await toStrategy();
    expect(screen.getByText(N.strategyFailed.replace("{reason}", "model unavailable"))).toBeTruthy();
    expect((screen.getByLabelText(N.strategyLabel) as HTMLTextAreaElement).value).toBe(QUESTION);
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await screen.findByText("PubMed did not answer.");
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.launch })); });
    expect(onLaunch).toHaveBeenCalledWith(expect.objectContaining({ question: QUESTION, strategy: null }));
  });

  it("keeps the dialog open with the reason when the creation is refused", async () => {
    fetchSearchStrategy.mockResolvedValue(STRATEGY);
    estimateSearch.mockResolvedValue(ESTIMATE);
    wrap(<NewReviewWizard onClose={() => {}} onLaunch={async () => { throw new Error("quota reached"); }} />);
    await toStrategy();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.next })); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: N.launch })); });
    expect(screen.getByText(N.launchFailed.replace("{reason}", "quota reached"))).toBeTruthy();
  });

  it("closes with Escape", () => {
    const onClose = vi.fn();
    wrap(<NewReviewWizard onClose={onClose} onLaunch={async () => {}} />);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });
});
