import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ReviewTab } from "./scenario/review/ReviewTab";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { pollJob, type PollOptions, type PollOutcome } from "../lib/poll";

// The pollers of the scenario page follow the rules of `pollJob` (WP-23). The corpus list
// followed a scoring pass by downloading the pages shown every 4 s, whatever the pass had
// done, and died on the first failed read (audit A8-10).

vi.mock("../lib/poll", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/poll")>();
  return { ...actual, pollJob: vi.fn() };
});

const SID = "usr-pollers-0001";

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

const ARTICLE = {
  id: 7, title: "Seroprevalence among backyard poultry keepers", abstract: "A survey.", year: 2021,
  source: "pubmed", url: null, authors: null, doi: null, journal: null, keywords: null,
  language: null, study_design: null, sample_size: null, country: null, citation_count: null,
  open_access: null, has_fulltext: false, similarity_score: 0.5, rerank_score: null,
  screening_status: "pending",
};
const CORPUS = {
  scenario_id: SID, total: 1, above_threshold: 1, relevant: 1, below_threshold: 0, unscored: 0,
  offset: 0, limit: 200, articles: [ARTICLE], rerank_running: true,
  year_distribution: [{ year: 2021, count: 1 }], source_distribution: [{ source: "pubmed", count: 1 }],
};

/** The calls of `pollJob`, each with a way to end it as the server would. */
type Call = { o: PollOptions<unknown>; end: (v: PollOutcome<unknown>) => void; cancel: ReturnType<typeof vi.fn> };
let polls: Call[] = [];

beforeEach(() => {
  polls = [];
  vi.mocked(pollJob).mockImplementation(((o: PollOptions<unknown>) => {
    let end!: (v: PollOutcome<unknown>) => void;
    const promise = new Promise<PollOutcome<unknown>>((r) => { end = r; });
    const cancel = vi.fn(() => end({ kind: "cancelled" }));
    polls.push({ o, end, cancel });
    return { promise, cancel };
  }) as typeof pollJob);
  localStorage.setItem("literev-lang", "en");
  localStorage.setItem("api_key", "a-key-for-the-tests");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the corpus list during a scoring pass", () => {
  it("reads the pass's light status, and the list again only when scores were written", async () => {
    const corpusReads = () => fetchMock.mock.calls.filter((c) => String(c[0]).includes("/corpus")).length;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/rerank/status")) return answer({ status: "idle", scorable: 1, missing: 0, unscorable: 0 });
      if (url.includes("/corpus")) return answer(CORPUS);
      if (url.includes("/settings")) return answer({ scenario_id: SID, similarity_threshold: 0.45, threshold_chosen: true });
      return answer({});
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<LanguageProvider><ReviewTab scenarioId={SID} /></LanguageProvider>);
    await screen.findByText(ARTICLE.title);

    // The list's poll: the pass's status, every 4 s, under the rules of every poll.
    await waitFor(() => expect(polls.some((p) => p.o.intervalMs === 4000)).toBe(true));
    const poll = polls.find((p) => p.o.intervalMs === 4000)!;
    fetchMock.mockClear();
    await poll.o.read();
    expect(String(fetchMock.mock.calls[0][0])).toContain(`/scenarios/${SID}/rerank/status`);
    expect(poll.o.running({ status: "running" })).toBe(true);
    expect(poll.o.running({ status: "done" })).toBe(false);

    // Nothing written between two reads of the status: the list is not downloaded again.
    fetchMock.mockClear();
    const status = (reranked: number) => ({ status: "running", updated: 1, reranked, unscored: 0, missing: 1 - reranked });
    act(() => { poll.o.onStatus?.(status(0)); });
    act(() => { poll.o.onStatus?.(status(0)); });
    act(() => { poll.o.onStatus?.(status(0)); });
    expect(corpusReads()).toBe(0);
    // A score was written: the pages shown are read once.
    act(() => { poll.o.onStatus?.(status(1)); });
    await waitFor(() => expect(corpusReads()).toBe(1));
  });

  it("reads the list once more when the pass ends, and not at all when no pass runs", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/rerank/status")) return answer({ status: "idle", scorable: 1, missing: 0, unscorable: 0 });
      if (url.includes("/corpus")) return answer(CORPUS);
      return answer({});
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<LanguageProvider><ReviewTab scenarioId={SID} /></LanguageProvider>);
    await screen.findByText(ARTICLE.title);
    await waitFor(() => expect(polls.some((p) => p.o.intervalMs === 4000)).toBe(true));
    const poll = polls.find((p) => p.o.intervalMs === 4000)!;
    fetchMock.mockImplementation(async (input: RequestInfo | URL) =>
      answer(String(input).includes("/corpus") ? { ...CORPUS, rerank_running: false } : {}));
    fetchMock.mockClear();
    await act(async () => { poll.end({ kind: "done", status: { status: "done" } }); });
    await waitFor(() => expect(fetchMock.mock.calls.filter((c) => String(c[0]).includes("/corpus"))).toHaveLength(1));
    // The pass is over: no poll of the list is left running.
    await waitFor(() => expect(polls.filter((p) => p.o.intervalMs === 4000)).toHaveLength(1));
  });
});
