import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useEmbeddingStatus, useScoresStatus } from "./useEmbeddingStatus";
import { EMBEDDING_STATUS_POLL_MS, indexingPending } from "../lib/embeddingStatus";

// The embedding status took 5 to 10 s and was read on every scenario page, then every 4 s
// by the Assistant tab (audit A0-05, A4-23). A panel now reads it only while it is on
// screen, and again every 15 s only while work is pending.

class FakeObserver {
  static instances: FakeObserver[] = [];
  callback: IntersectionObserverCallback;
  constructor(cb: IntersectionObserverCallback) { this.callback = cb; FakeObserver.instances.push(this); }
  observe() {}
  disconnect() {}
  unobserve() {}
  takeRecords() { return []; }
  show(isIntersecting: boolean) {
    this.callback([{ isIntersecting } as IntersectionObserverEntry], this as unknown as IntersectionObserver);
  }
}

function answer(body: unknown) {
  return { ok: true, status: 200, json: async () => body } as unknown as Response;
}

function Panel() {
  const { status, anchorRef } = useEmbeddingStatus("usr-abc", indexingPending);
  return <div ref={anchorRef} data-testid="anchor">{status ? `pending ${status.total_pending_chunks}` : "none"}</div>;
}

/** The scores card of the corpus tab, as CorpusSection holds it: `running` is the corpus
 *  answer's `rerank_running`. */
function ScoresCard({ running }: { running: boolean }) {
  const { status, anchorRef } = useScoresStatus("usr-abc", running, "0.0");
  return <div ref={anchorRef} data-testid="scores">{status ? `scored ${status.ranking?.scored}` : "none"}</div>;
}

beforeEach(() => {
  FakeObserver.instances = [];
  vi.stubGlobal("IntersectionObserver", FakeObserver);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  // The page's visibility, stubbed by one test on the document itself: back to jsdom's.
  delete (document as unknown as { visibilityState?: string }).visibilityState;
});

/** The browser tab goes to the background ("hidden") or comes back ("visible"). */
function setPage(state: "hidden" | "visible") {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  act(() => { document.dispatchEvent(new Event("visibilitychange")); });
}

describe("useEmbeddingStatus", () => {
  it("reads nothing while the panel is off screen, and reads once it comes into view", async () => {
    const fetchMock = vi.fn().mockResolvedValue(answer({ total_pending_chunks: 0, chunkless: 0 }));
    vi.stubGlobal("fetch", fetchMock);
    render(<Panel />);
    expect(screen.getByTestId("anchor")).toHaveTextContent("none");
    expect(fetchMock).not.toHaveBeenCalled();

    act(() => FakeObserver.instances[0].show(true));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/user-scenarios/usr-abc/embedding-status");
    expect(await screen.findByText("pending 0")).toBeInTheDocument();

    // Nothing pending: leaving and coming back does not read it again.
    act(() => FakeObserver.instances[0].show(false));
    act(() => FakeObserver.instances[0].show(true));
    await new Promise((r) => setTimeout(r, 20));
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("reads again every 15 s while work is pending, and stops when it is done", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("IntersectionObserver", undefined);             // taken to be on screen
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(answer({ total_pending_chunks: 5, chunkless: 0 }))
      .mockResolvedValueOnce(answer({ total_pending_chunks: 2, chunkless: 0 }))
      .mockResolvedValue(answer({ total_pending_chunks: 0, chunkless: 0 }));
    vi.stubGlobal("fetch", fetchMock);
    render(<Panel />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("anchor")).toHaveTextContent("pending 5");

    await act(async () => { await vi.advanceTimersByTimeAsync(EMBEDDING_STATUS_POLL_MS - 1000); });
    expect(fetchMock).toHaveBeenCalledTimes(1);                    // not every 4 s any more
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("anchor")).toHaveTextContent("pending 2");

    await act(async () => { await vi.advanceTimersByTimeAsync(EMBEDDING_STATUS_POLL_MS); });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(screen.getByTestId("anchor")).toHaveTextContent("pending 0");
    await act(async () => { await vi.advanceTimersByTimeAsync(5 * EMBEDDING_STATUS_POLL_MS); });
    expect(fetchMock).toHaveBeenCalledTimes(3);                    // done: no more reads
  });

  it("stops reading when only documents the chunker will never cut are left", async () => {
    // A scenario holding 'Erratum.' with no abstract: no chunk, ever. The card read the
    // status every 15 s for as long as it stayed on screen.
    vi.useFakeTimers();
    vi.stubGlobal("IntersectionObserver", undefined);             // taken to be on screen
    const fetchMock = vi.fn().mockResolvedValue(answer({
      total_pending_chunks: 0, chunkless: 1, chunkless_pending: 0, chunkless_uncuttable: 1 }));
    vi.stubGlobal("fetch", fetchMock);
    render(<Panel />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(5 * EMBEDDING_STATUS_POLL_MS); });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("reads nothing while the tab is in the background, and keeps the pace when it comes back", async () => {
    // An IntersectionObserver sends nothing when the tab is hidden: the panel stayed "in
    // view" and a tab left open on a corpus being indexed read the status for nobody.
    vi.useFakeTimers();
    vi.stubGlobal("IntersectionObserver", undefined);             // taken to be on screen
    const fetchMock = vi.fn().mockResolvedValue(answer({ total_pending_chunks: 5, chunkless: 0 }));
    vi.stubGlobal("fetch", fetchMock);
    render(<Panel />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Hidden 5 s after the read, for an hour: not one read.
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    setPage("hidden");
    await act(async () => { await vi.advanceTimersByTimeAsync(3_600_000); });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Shown again with work pending: read at once, the pace being long past.
    setPage("visible");
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(fetchMock).toHaveBeenCalledTimes(2);

    // Hidden 5 s after that read and shown 5 s later: the next read waits out the
    // 15 s from the last one, it is not hurried.
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    setPage("hidden");
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    setPage("visible");
    await act(async () => { await vi.advanceTimersByTimeAsync(EMBEDDING_STATUS_POLL_MS - 10_000 - 1); });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("polls the scores card only while a scoring pass runs", async () => {
    // The daily ceiling reached, or a scenario budget-paused: 3 000 articles stay unscored
    // and not failed, and no pass runs. The card read the status every 15 s until
    // midnight, 0.4 to 2 s of database time a read.
    vi.useFakeTimers();
    vi.stubGlobal("IntersectionObserver", undefined);             // taken to be on screen
    const ranking = { total: 40000, scored: 37000, reranked: 0, complete: false, failed: 0 };
    const fetchMock = vi.fn().mockResolvedValue(answer({ total_pending_chunks: 0, ranking }));
    vi.stubGlobal("fetch", fetchMock);
    const view = render(<ScoresCard running={false} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("scores")).toHaveTextContent("scored 37000");
    await act(async () => { await vi.advanceTimersByTimeAsync(3_600_000); });
    expect(fetchMock).toHaveBeenCalledTimes(1);                    // not one read in an hour

    // A pass starts: read at once, then every 15 s while it runs.
    view.rerender(<ScoresCard running={true} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(2 * EMBEDDING_STATUS_POLL_MS); });
    expect(fetchMock).toHaveBeenCalledTimes(4);

    // It ends (done, or paused by a quota with articles left): one read at once for the
    // final figures, then none.
    fetchMock.mockResolvedValue(answer({ total_pending_chunks: 0, ranking: { ...ranking, scored: 39000 } }));
    view.rerender(<ScoresCard running={false} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(fetchMock).toHaveBeenCalledTimes(5);
    expect(screen.getByTestId("scores")).toHaveTextContent("scored 39000");
    await act(async () => { await vi.advanceTimersByTimeAsync(3_600_000); });
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });

  it("does not read on a page opened in the background", async () => {
    vi.stubGlobal("IntersectionObserver", undefined);
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
    const fetchMock = vi.fn().mockResolvedValue(answer({ total_pending_chunks: 0, chunkless: 0 }));
    vi.stubGlobal("fetch", fetchMock);
    render(<Panel />);
    await new Promise((r) => setTimeout(r, 20));
    expect(fetchMock).not.toHaveBeenCalled();
    setPage("visible");
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
  });
});
