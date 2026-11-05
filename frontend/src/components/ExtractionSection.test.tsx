import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { clearApiKey, setApiKey } from "../lib/api";
import type { ExtractionArticlesResponse, ExtractionDigest, ExtractionStatus } from "../lib/api";
import { ExtractionSection } from "./ExtractionSection";

// The panel reads its three answers through these; every other call fails (the panels under the
// coverage say so in their own boxes, which is not what these tests look at).
const { fetchExtractionStatus, fetchExtractionDigest, fetchAllExtractionArticles, stopExtraction, startExtraction } =
  vi.hoisted(() => ({
    fetchExtractionStatus: vi.fn(), fetchExtractionDigest: vi.fn(), fetchAllExtractionArticles: vi.fn(),
    stopExtraction: vi.fn(), startExtraction: vi.fn(),
  }));
vi.mock("../lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/api")>()),
  fetchExtractionStatus, fetchExtractionDigest, fetchAllExtractionArticles, stopExtraction, startExtraction,
}));

const E = en.scenarioDetail.extraction;

const STATUS: ExtractionStatus = {
  scenario_id: "s", n_relevant: 414, n_extracted: 0, n_from_fulltext: 0, n_from_abstract: 0,
  n_pending: 390, n_observations: 0, n_given_up: 4, n_waiting_fulltext: 20, n_failing: 6,
  failure_kinds: { timeout: 2, declined: 8 }, n_given_up_unrecorded: 0, running: false, job: null, version: 1,
  request: null,
};
const DIGEST = { n_relevant: 414, n_extracted: 0, n_fulltext: 0, n_abstract: 0, n_unread: 414, coverage: {},
  coverage_fulltext: {}, by_sheet: [], top_groups: [], crude_counts: [] } as ExtractionDigest;
const LIST: ExtractionArticlesResponse = {
  scenario_id: "s", total: 2, extracted: 0, offset: 0, limit: 5000, returned: 2, truncated: false, next_offset: null,
  articles: [
    { id: 1, title: "A paper the model declined", year: 2025, doi: null, journal: null, has_extraction: false, source: null,
      text_truncated: false, coverage: null, n_observations: 0, n_quote_found: 0, attempts: 3, n_reviewed: 0,
      n_rejected: 0, n_conflict: 0, error_kind: "declined", error: "declined: Claude declined the request" },
    { id: 2, title: "A paper still queued", year: 2024, doi: null, journal: null, has_extraction: false, source: null,
      text_truncated: false, coverage: null, n_observations: 0, n_quote_found: 0, attempts: 0, n_reviewed: 0,
      n_rejected: 0, n_conflict: 0 },
  ],
};

function show(status: Partial<ExtractionStatus>) {
  fetchExtractionStatus.mockResolvedValue({ ...STATUS, ...status });
  return render(<LanguageProvider><ExtractionSection scenarioId="s" /></LanguageProvider>);
}

beforeEach(() => {
  localStorage.setItem("literev-lang", "en");
  fetchExtractionDigest.mockResolvedValue(DIGEST);
  fetchAllExtractionArticles.mockResolvedValue(LIST);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 500, json: async () => ({}) }));
});

afterEach(() => {
  clearApiKey();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  vi.useRealTimers();
});

describe("ExtractionSection progress", () => {
  it("says how many relevant articles are extracted, queued, waiting and failed, and why they failed", async () => {
    show({});
    const tally = await screen.findByTestId("extraction-tally");
    expect(tally.textContent).toBe(
      "0 of 414 relevant articles extracted · 384 queued · 20 waiting for their full text · 10 failed");
    expect(screen.getByTestId("extraction-failures").textContent).toBe(
      E.failureReasons.replace("{list}", "2 timed out, 8 declined by the model")
      + " " + E.failingRetry.replace("{n}", "6"));
    // The failed paper is listed with its reason, the provider's words on hover.
    const chip = screen.getByText(E.failureShort.declined);
    expect(chip.getAttribute("title")).toBe("declined: Claude declined the request");
    fireEvent.click(screen.getByRole("button", { name: E.filter.failed }));
    expect(screen.queryByText("A paper still queued")).toBeNull();
    expect(screen.getByText("A paper the model declined")).toBeInTheDocument();
  });

  it("says that it runs while it runs", async () => {
    show({ running: true, n_extracted: 127, n_pending: 263, job: { total: 300, done: 127, failed: 2, phase: "extraction" } });
    expect((await screen.findByTestId("extraction-tally")).textContent)
      .toMatch(/^Running: 127 of 414 relevant articles extracted · 257 queued/);
    expect(screen.getByText(E.runningLabel.replace("{done}", "129").replace("{total}", "300"))).toBeInTheDocument();
  });

  it("says when a run the daily budget stopped resumes by itself, instead of asking to start it again", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-11-05T15:00:00Z"));
    const paused = "calls refused: daily LLM cost budget reached ($20.04 of $20.00 today); calls resume at midnight Geneva time";
    show({
      job: { total: 300, done: 120, failed: 0, paused },
      interrupted: false,
      request: { requested_at: "2026-11-05T09:00:00Z", stop: "ceiling", reason: paused,
        resume_at: "2026-11-05T23:00:00+00:00", remaining: 390, resumes: 0, max_resumes: 5, gave_up: false },
    });
    const said = (await screen.findByTestId("extraction-request")).textContent ?? "";
    expect(said).toContain("Paused: the daily LLM budget is spent ($20.04 of $20.00 today).");
    expect(said).toContain("resumes on its own at");
    expect(said).toContain("390 articles left");
    expect(said).not.toContain("OpenAI");
    // The sentence that asked to start it again after midnight is not shown beside it.
    expect(screen.queryByText(/start it again after midnight/)).toBeNull();
  });

  it("reads the status again after the resume time, so a page left open sees the run start", async () => {
    const timers = vi.spyOn(window, "setTimeout");
    show({ request: { requested_at: null, stop: "failures", reason: null, resume_at: null, remaining: 10,
      resumes: 1, max_resumes: 5, gave_up: false } });
    await screen.findByTestId("extraction-request");
    const look = timers.mock.calls.find(([, ms]) => ms === 75_000);
    expect(look).toBeTruthy();
    fetchExtractionStatus.mockResolvedValue({ ...STATUS, running: true, request: null,
      job: { total: 390, done: 1, failed: 0, phase: "extraction" } });
    await act(async () => { (look![0] as () => void)(); });
    expect(await screen.findByText(E.runningLabel.replace("{done}", "1").replace("{total}", "390"))).toBeInTheDocument();
  });

  it("stops a request carried to its end on demand", async () => {
    setApiKey("secret");
    vi.spyOn(window, "confirm").mockReturnValue(true);
    stopExtraction.mockResolvedValue({ status: "stopped" });
    show({ request: { requested_at: null, stop: "failures", reason: null, resume_at: null, remaining: 10,
      resumes: 1, max_resumes: 5, gave_up: false } });
    fireEvent.click(await screen.findByRole("button", { name: E.stop }));
    await waitFor(() => expect(stopExtraction).toHaveBeenCalledWith("s"));
    expect(await screen.findByText(E.stopped)).toBeInTheDocument();
  });
});
