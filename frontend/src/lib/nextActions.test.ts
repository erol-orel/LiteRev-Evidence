import { describe, expect, it } from "vitest";
import type { CorpusCounts } from "./api";
import { MAX_TODOS, reviewTodos } from "./nextActions";
import { extractionState } from "./stepStates";

// What a reviewer has to do next, in plain words (Lot C): the first thing with its button,
// at most three in all, in the order of a review.

const counts = (over: Partial<CorpusCounts> = {}): CorpusCounts => ({
  threshold: 0.45, total: 1200, above_threshold: 48, below_threshold: 1100, unscored: 52, scored: 1148,
  reranked: 0, relevant: 48, above_excluded: 0, above_rerank_cut: 0, included_below: 0, included: 0,
  excluded: 0, pending: 1200, with_fulltext: 0, chunkless: 0, newly_fetched: 1200, from_local: 0,
  years_covered: 10, journals_count: 300, year_min: 2015, year_max: 2025, ...over,
});

const keys = (todos: ReturnType<typeof reviewTodos>) => todos.map((x) => x.key);

describe("the next action of a review", () => {
  it("is to screen the records above the threshold, with their number", () => {
    const todos = reviewTodos({ states: { records: { state: "done" } }, counts: counts(), thresholdChosen: true });
    expect(todos[0]).toMatchObject({ key: "screen", vars: { n: 48 }, place: "screening", go: "screening" });
    expect(todos[0].waiting).toBeFalsy();
  });

  it("counts only the records left to decide, and says one record in the singular", () => {
    // 30 excluded above the threshold, 17 included: one left.
    const todos = reviewTodos({ states: {}, counts: counts({ above_excluded: 30, included: 17 }), thresholdChosen: true });
    expect(todos[0]).toMatchObject({ key: "screenOne", vars: { n: 1 } });
  });

  it("asks for the full texts once the titles and abstracts are screened, before the reading", () => {
    const screened = counts({ above_excluded: 33, included: 15, pending: 0, relevant: 15 });
    const todos = reviewTodos({ states: { extraction: { state: "todo" } }, counts: screened, thresholdChosen: true, fullTextLeft: 15 });
    expect(todos[0]).toMatchObject({ key: "fullText", vars: { n: 15 }, place: "screening", go: "fullText" });
    expect(keys(todos)).toEqual(["fullText", "readStart"]);
    expect(keys(reviewTodos({ states: {}, counts: screened, thresholdChosen: true, fullTextLeft: 1 }))).toEqual(["fullTextOne"]);
    expect(keys(reviewTodos({ states: {}, counts: screened, thresholdChosen: true, fullTextLeft: 0 }))).toEqual([]);
    // Not while records are left to screen.
    expect(keys(reviewTodos({ states: {}, counts: counts(), thresholdChosen: true, fullTextLeft: 3 }))).toEqual(["screen"]);
  });

  it("says what only a person can do: the disagreements to settle, the values to check", () => {
    const human = { open_conflicts: 2, observations: 41, checked: 1 };
    const read = extractionState(human);
    const settle = (arbitrates: boolean) =>
      reviewTodos({ states: { extraction: read }, counts: counts({ above_excluded: 40 }), thresholdChosen: true, human, arbitrates });
    expect(settle(true)[0]).toMatchObject({ key: "conflicts", vars: { n: 2 }, place: "screening", go: "doubleBlind" });
    expect(settle(true).at(-1)).toMatchObject({ key: "check", vars: { n: 40 }, place: "extraction", go: "check" });
    // The disagreements are the owner's to settle.
    expect(keys(settle(false))).not.toContain("conflicts");
  });

  it("does not propose the brief while records are left to screen", () => {
    const states = { synthesis: { state: "todo" as const } };
    expect(keys(reviewTodos({ states, counts: counts(), thresholdChosen: true }))).toEqual(["screen"]);
    expect(keys(reviewTodos({ states, counts: counts({ above_excluded: 48 }), thresholdChosen: true }))).toEqual(["brief"]);
    expect(keys(reviewTodos({ states, counts: counts(), thresholdChosen: true, screeningByThreshold: true }))).toEqual(["brief"]);
  });

  it("asks for no screening once the threshold was declared the screening", () => {
    const todos = reviewTodos({ states: { records: { state: "done" }, extraction: { state: "todo" } }, counts: counts(),
                                thresholdChosen: true, screeningByThreshold: true });
    expect(keys(todos)).toEqual(["readStart"]);
  });

  it("asks for the threshold first while nobody chose it and nothing is decided", () => {
    const todos = reviewTodos({ states: {}, counts: counts(), thresholdChosen: false });
    expect(keys(todos)).toEqual(["threshold", "screen"]);
    expect(todos[0]).toMatchObject({ place: "records", go: "threshold" });
  });

  it("says the starting threshold the work began with, when it is known", () => {
    const todos = reviewTodos({ states: {}, counts: counts(), thresholdChosen: false, threshold: 0.45 });
    expect(todos[0]).toMatchObject({ key: "thresholdStart", vars: { threshold: 0.45 }, go: "threshold" });
  });

  it("no longer asks for the threshold once the screening has begun, nor while it is not known", () => {
    expect(keys(reviewTodos({ states: {}, counts: counts({ above_excluded: 3 }), thresholdChosen: false })))
      .toEqual(["screen"]);
    expect(keys(reviewTodos({ states: {}, counts: counts(), thresholdChosen: null }))).toEqual(["screen"]);
  });

  it("says the search under way, and nothing else, while the corpus is empty", () => {
    const running = reviewTodos({ states: {}, counts: counts({ total: 0, above_threshold: 0 }), inProgress: true });
    expect(running).toEqual([{ key: "searching", place: "search", go: "search", waiting: true }]);
    const empty = reviewTodos({ states: {}, counts: counts({ total: 0, above_threshold: 0 }) });
    expect(keys(empty)).toEqual(["searchEmpty"]);
    expect(empty[0].waiting).toBeFalsy();
  });

  it("says the ranking under way without a call to act", () => {
    const todos = reviewTodos({ states: { records: { state: "partial", n: 300, of: 1200 } }, counts: counts(),
                                thresholdChosen: true });
    expect(todos[0]).toMatchObject({ key: "ranking", vars: { n: 300, of: 1200 }, waiting: true });
    expect(todos[1]).toMatchObject({ key: "screen" });
  });

  it("follows the order of a review and stops at three", () => {
    const todos = reviewTodos({
      states: {
        records: { state: "done" },
        extraction: { state: "partial", n: 10, of: 48 },
        synthesis: { state: "todo" },
        analysis: { state: "partial", n: 2, of: 48 },
      },
      counts: counts(), thresholdChosen: false,
    });
    expect(todos).toHaveLength(MAX_TODOS);
    expect(keys(todos)).toEqual(["threshold", "screen", "read"]);
  });

  it("puts the analysis before the brief, written last over it", () => {
    const todos = reviewTodos({
      states: { extraction: { state: "done" }, synthesis: { state: "todo" }, analysis: { state: "partial", n: 2, of: 48 } },
      counts: counts({ above_excluded: 20, included: 28 }), thresholdChosen: true,
    });
    expect(keys(todos)).toEqual(["params", "brief"]);
    expect(todos[0]).toMatchObject({ place: "analysis", go: "analysis" });
    expect(todos[1]).toMatchObject({ place: "synthesis", go: "synthesis" });
  });

  it("reads, then writes the brief, once the screening is done", () => {
    const todos = reviewTodos({
      states: { extraction: { state: "partial", n: 10, of: 48 }, synthesis: { state: "stale" } },
      counts: counts({ above_excluded: 20, included: 28 }), thresholdChosen: true,
    });
    expect(keys(todos)).toEqual(["read", "briefStale"]);
    expect(todos[0]).toMatchObject({ vars: { n: 10, of: 48 }, place: "extraction" });
  });

  it("never asks for parameters nobody asked for, nor for a tool, nor for a state not measured", () => {
    const todos = reviewTodos({
      states: { analysis: { state: "todo" }, map: { state: "todo" }, synthesis: { state: "unknown" } },
      counts: counts({ above_excluded: 48 }), thresholdChosen: true,
    });
    expect(todos).toEqual([]);
  });

  it("says a failed living update, and not one that cannot run", () => {
    const failed = reviewTodos({ states: { updates: { state: "todo", words: { key: "updatesFailed" } } },
                                 counts: counts({ above_excluded: 48 }) });
    expect(keys(failed)).toEqual(["updatesFailed"]);
    const off = reviewTodos({ states: { updates: { state: "todo", words: { key: "updatesOff", vars: { why: "x" } } } },
                              counts: counts({ above_excluded: 48 }) });
    expect(off).toEqual([]);
  });
});
