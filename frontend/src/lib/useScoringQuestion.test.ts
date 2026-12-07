import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { QUESTION_MIN_CHARS, useScoringQuestion } from "./useScoringQuestion";

// The scoring question of the search page (WP-23): asked on leaving the field or at launch,
// once per text, never without a key, and a request for an older text aborted.

const BASE = "(influenza OR \"avian flu\") AND (poultry OR backyard) AND (worker* OR farmer*) "
  + "AND (seroprevalence OR antibod* OR exposure) AND (\"risk factor\" OR occupational) "
  + "NOT (vaccine trial) AND (H5N1 OR H7N9 OR H9N2) AND (Asia OR Africa OR Europe) AND human*";
/** A 300-character strategy. */
const STRATEGY = `${BASE} AND (${BASE})`.slice(0, 299) + "x";

/** /scoring-question, answering after `delayMs`, or never when aborted first. */
function stubQuestion(delayMs = 0) {
  const signals: AbortSignal[] = [];
  const fetchMock = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => new Promise<Response>((resolve, reject) => {
    const signal = init?.signal ?? undefined;
    if (signal) signals.push(signal);
    const body = JSON.parse(String(init?.body ?? "{}")) as { query: string };
    const timer = setTimeout(() => resolve({
      ok: true, status: 200, headers: new Headers(),
      json: async () => ({ question: `Q(${body.query.length})`, chars: 1, strategy_chars: 1, input_kind: "boolean" }),
      text: async () => "",
    } as unknown as Response), delayMs);
    signal?.addEventListener("abort", () => {
      clearTimeout(timer);
      reject(Object.assign(new Error("aborted"), { name: "AbortError" }));
    });
  }));
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, signals };
}

beforeEach(() => {
  localStorage.setItem("api_key", "a-key-for-the-tests");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("the scoring question of a new search", () => {
  it("is not asked while the strategy is typed, and once when the field is left", async () => {
    vi.useFakeTimers();
    const { fetchMock } = stubQuestion();
    const { result } = renderHook(() => useScoringQuestion());
    // 300 characters, with a pause of a second after every tenth: the field used to ask
    // 700 ms after each pause.
    for (let i = 1; i <= STRATEGY.length; i++) {
      act(() => result.current.queryChanged(STRATEGY.slice(0, i)));
      if (i % 10 === 0) await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    }
    expect(fetchMock).not.toHaveBeenCalled();
    await act(async () => { void result.current.ask(STRATEGY); });
    await act(async () => { void result.current.ask(STRATEGY); });     // left again, unchanged
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(result.current.question).toBe("Q(300)");
    // The launch reads the same answer: no second request.
    let launched: unknown;
    await act(async () => { launched = await result.current.forLaunch(STRATEGY); });
    expect(launched).toEqual({ question: "Q(300)", by: "model" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("is asked at launch when the field was never left, and only once", async () => {
    const { fetchMock } = stubQuestion();
    const { result } = renderHook(() => useScoringQuestion());
    act(() => result.current.queryChanged(STRATEGY));
    let launched: unknown;
    await act(async () => { launched = await result.current.forLaunch(STRATEGY); });
    expect(launched).toEqual({ question: "Q(300)", by: "model" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("aborts the request of a text that has changed since", async () => {
    vi.useFakeTimers();
    const { fetchMock, signals } = stubQuestion(5000);
    const { result } = renderHook(() => useScoringQuestion());
    const first = STRATEGY.slice(0, 200);
    await act(async () => { void result.current.ask(first); });
    expect(result.current.loading).toBe(true);
    // The reviewer goes back to the field and types on: the answer for `first` is not wanted.
    act(() => result.current.queryChanged(STRATEGY));
    expect(signals[0].aborted).toBe(true);
    expect(result.current.loading).toBe(false);
    await act(async () => { void result.current.ask(STRATEGY); });
    // A newer ask aborts the one before it too.
    await act(async () => { void result.current.ask(`${STRATEGY} AND child*`, true); });
    expect(signals[1].aborted).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(result.current.question).toBe(`Q(${STRATEGY.length + " AND child*".length})`);
  });

  it("asks nothing without a key, nor for a query too short to plan", async () => {
    const { fetchMock } = stubQuestion();
    const { result } = renderHook(() => useScoringQuestion());
    let launched: unknown = "unset";
    await act(async () => { launched = await result.current.forLaunch(STRATEGY.slice(0, QUESTION_MIN_CHARS - 1)); });
    expect(launched).toBeNull();
    localStorage.clear();
    await act(async () => { launched = await result.current.forLaunch(STRATEGY); });
    expect(launched).toBeNull();
    await act(async () => { void result.current.ask(STRATEGY); });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("carries the reviewer's own sentence, and asks the model again only when told to", async () => {
    const { fetchMock } = stubQuestion();
    const { result } = renderHook(() => useScoringQuestion());
    act(() => result.current.keep("Does occupational exposure to poultry raise seroprevalence?"));
    expect(result.current.byReviewer).toBe(true);
    let launched: unknown;
    await act(async () => { launched = await result.current.forLaunch(STRATEGY); });
    expect(launched).toEqual({ question: "Does occupational exposure to poultry raise seroprevalence?", by: "reviewer" });
    await act(async () => { void result.current.ask(STRATEGY); });
    expect(fetchMock).not.toHaveBeenCalled();
    await act(async () => { await result.current.ask(STRATEGY, true); });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(result.current.byReviewer).toBe(false);
    expect(result.current.question).toBe("Q(300)");
  });
});
